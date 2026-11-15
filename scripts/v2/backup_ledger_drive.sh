#!/usr/bin/env bash
# 决策账本每天备份到 Google Drive（站长 11-15 定）。只读生产账本；先校验链，再上传；上传后核对 sha256；保留最近 30 份。
#
# 用法：
#   bash scripts/v2/backup_ledger_drive.sh [--dest gdrive:quantmind_coldstore/decision_ledger] [--keep 30] [--date YYYY-MM-DD]
#                                          [--ledger-dir <账本目录>] [--code-dir <跑 verify 的检出>]
# 缺省：账本目录是生产主链 /home/lenovo/projects/quantmind/data/line_a_v2/v2/decision_ledger，verify 用 ~/projects/qmv2-integration
# 的代码（和定时冻结同一份），日期是悉尼当天。
#
# 备份哪些：chain.jsonl、head.json、status.json、replay_t052/。index/ 不备份（可以重建），.lock、reports/ 不备份。
# 步骤：
#   1. 拿账本的共享锁（flock -s .lock，最多等 60 秒）复制一份快照到临时目录；写入方这时会等，复制只要几毫秒。不改生产的任何文件。
#   2. 在快照的另一份副本上跑 verify（主链和回放链）。verify 会写它所在目录的 status.json，所以不在快照本身、更不在生产目录上跑。
#      不通过：不上传，不动已有的任何备份，退出码 3，日志写明原因。
#   3. rclone copy 快照到 <dest>/<日期>/。
#   4. 核对：rclone check（Drive 用 md5）；再逐个文件比 sha256：Drive 给出的 sha256 和本地快照的 sha256 一一相同；
#      Drive 没给 sha256 的文件，下载回来算。有一个不同：退出码 4，不做清理。
#   5. 单调性：新备份的链不能比最近一份已有备份短，前面那些行要逐字节相同；不满足就不清理，退出码 6。
#   6. 保留最近 --keep 份：<dest> 下名字是合法日期（YYYY-MM-DD）的目录，按名字排序，只删最旧的多余几份。别的目录（包括 2026-13-45
#      这种不合法的日期名）不计数、不删。删失败退出码 5（备份本身已经好了）。
# 退出码：0 成功；2 参数或环境不对；3 链校验没过（没有上传）；4 上传或核对失败；5 清理旧备份失败；6 单调性不满足（新备份已上传，没有清理）。
#
# 不打印 token：不读、不显示 rclone 的配置；rclone 只用 NOTICE 级别的日志。日志写到 --log（缺省 ~/logs/ledger_drive_backup.log），同时打到标准错误。
set -euo pipefail
umask 077

RCLONE=${QM_RCLONE:-/home/lenovo/miniforge3/envs/qm-tools/bin/rclone}
PY=${QM_PY:-/home/lenovo/miniforge3/envs/quantmind/bin/python}
DEST=gdrive:quantmind_coldstore/decision_ledger
KEEP=30
DAY=$(TZ=Australia/Sydney date +%F)
LEDGER=/home/lenovo/projects/quantmind/data/line_a_v2/v2/decision_ledger
CODE=/home/lenovo/projects/qmv2-integration
LOG=$HOME/logs/ledger_drive_backup.log
LOCK_WAIT=${QM_BACKUP_LOCK_WAIT:-60}          # 等账本共享锁的秒数
VERIFY_CMD=${QM_BACKUP_VERIFY_CMD:-}          # 只给测试用：替换 verify（参数：副本目录 main|replay）

while [ $# -gt 0 ]; do
  case $1 in
    --dest) DEST=$2; shift 2 ;;
    --keep) KEEP=$2; shift 2 ;;
    --date) DAY=$2; shift 2 ;;
    --ledger-dir) LEDGER=$2; shift 2 ;;
    --code-dir) CODE=$2; shift 2 ;;
    --log) LOG=$2; shift 2 ;;
    *) echo "backup_ledger_drive.sh：不认识的参数 $1" >&2; exit 2 ;;
  esac
done

mkdir -p "$(dirname "$LOG")"
log() { local m; m="$(TZ=Australia/Sydney date '+%F %T') [ledger-backup] $*"; echo "$m" >> "$LOG"; echo "$m" >&2; }
fail() { local rc=$1; shift; log "失败（退出码 $rc）：$*"; exit "$rc"; }

valid_day() { [[ $1 =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] && [ "$(date -d "$1" +%F 2> /dev/null)" = "$1" ]; }   # 2026-13-45 这种不算日期
valid_day "$DAY" || fail 2 "日期要是合法的 YYYY-MM-DD：$DAY"
[[ $KEEP =~ ^[0-9]+$ ]] && [ "$KEEP" -ge 1 ] || fail 2 "--keep 要是正整数：$KEEP"
[[ $LOCK_WAIT =~ ^[0-9]+$ ]] || fail 2 "QM_BACKUP_LOCK_WAIT 要是非负整数：$LOCK_WAIT"
[[ $DEST =~ ^[A-Za-z0-9_-]+:[^[:space:]]+$ ]] || fail 2 "--dest 要是 <remote>:<路径>：$DEST"
case $DEST in */) fail 2 "--dest 不要以 / 结尾：$DEST" ;; esac
dest_path=${DEST#*:}
case "/$dest_path/" in */./*|*/../*|//) fail 2 "--dest 的路径不能是 .、..，也不能含 . 或 .. 这一级：$DEST" ;; esac
[ -x "$RCLONE" ] || fail 2 "找不到 rclone：$RCLONE"
[ -d "$LEDGER" ] && [ -f "$LEDGER/chain.jsonl" ] || fail 2 "账本目录不对（没有 chain.jsonl）：$LEDGER"
case $(cd "$LEDGER" && pwd -P) in "$HOME"/.local/share/quantmind*) fail 2 "账本目录不能在个人目录下" ;; esac
command -v flock > /dev/null || fail 2 "找不到 flock"
command -v sha256sum > /dev/null || fail 2 "找不到 sha256sum"

rc() { "$RCLONE" --log-level NOTICE "$@"; }          # 不加 -v：rclone 在 DEBUG 级别才可能带出请求头

TMP=$(mktemp -d "${TMPDIR:-/tmp}/qm_ledger_backup.XXXXXX")
trap 'rm -rf "$TMP"' EXIT
SNAP=$TMP/snap
mkdir -p "$SNAP"
log "开始：账本 $LEDGER → $DEST/$DAY（保留 $KEEP 份）"

# ---- 1. 快照（共享锁，只读）
snapshot() {
  cp -p "$LEDGER/chain.jsonl" "$SNAP/"
  for f in head.json status.json; do [ ! -f "$LEDGER/$f" ] || cp -p "$LEDGER/$f" "$SNAP/"; done
  [ ! -d "$LEDGER/replay_t052" ] || cp -rp "$LEDGER/replay_t052" "$SNAP/"
}
if [ -f "$LEDGER/.lock" ]; then
  exec 9< "$LEDGER/.lock"
  flock -s -w "$LOCK_WAIT" 9 || fail 4 "$LOCK_WAIT 秒内拿不到账本的共享锁（有写入在进行），没有上传"
  snapshot
  flock -u 9
  exec 9<&-
else
  snapshot
fi
log "快照：$(cd "$SNAP" && find . -type f | sort | tr '\n' ' ')"

# ---- 2. 校验链（在快照的副本上）
VER=$TMP/verify
cp -rp "$SNAP" "$VER"
run_verify() {   # $1 = main | replay
  if [ -n "$VERIFY_CMD" ]; then
    "$VERIFY_CMD" "$VER" "$1"
  elif [ "$1" = main ]; then
    (cd "$CODE" && env -u QM_DECISION_USER_CHAIN QM_DECISION_LEDGER_DIR="$VER" PYTHONPATH="$CODE" "$PY" -m quantmind.v2.decision_ledger verify)
  else
    (cd "$CODE" && env -u QM_DECISION_USER_CHAIN QM_DECISION_LEDGER_DIR="$VER" PYTHONPATH="$CODE" "$PY" -m quantmind.v2.decision_ledger --replay-chain verify)
  fi
}
for which in main replay; do
  [ "$which" = main ] || [ -d "$VER/replay_t052" ] || continue
  set +e
  out=$(run_verify "$which" 2> "$TMP/verify_$which.err")
  r=$?
  set -e
  if [ $r != 0 ]; then
    why=$(printf '%s' "$out" | head -c 600)
    log "verify（$which）退出码 $r：$why $(head -c 400 "$TMP/verify_$which.err" | tr '\n' ' ')"
    fail 3 "链校验没过（$which，退出码 $r），没有上传，已有备份一个都没动"
  fi
  log "verify（$which）通过"
done

# ---- 3. 上传
TARGET=$DEST/$DAY
rc copy "$SNAP" "$TARGET" || fail 4 "rclone copy 失败"
log "已上传到 $TARGET"

# ---- 4. 核对
rc check "$SNAP" "$TARGET" --one-way || fail 4 "rclone check 不一致"
(cd "$SNAP" && find . -type f | sed 's|^\./||' | sort | xargs -d '\n' sha256sum) | awk '{print $1"  "$2}' | sort -k2 > "$TMP/local.sha256"
rc hashsum sha256 "$TARGET" 2> /dev/null | awk '{print $1"  "$2}' | sort -k2 > "$TMP/remote.sha256" || true
missing=$(awk '$1=="" || length($1)!=64 {print $2}' "$TMP/remote.sha256")
if [ -n "$missing" ] || [ "$(cut -d' ' -f3- "$TMP/local.sha256")" != "$(cut -d' ' -f3- "$TMP/remote.sha256")" ]; then
  log "Drive 没给全 sha256，下载回来比对"
  BACK=$TMP/back
  rc copy "$TARGET" "$BACK" || fail 4 "下载回来失败"
  (cd "$BACK" && find . -type f | sed 's|^\./||' | sort | xargs -d '\n' sha256sum) | awk '{print $1"  "$2}' | sort -k2 > "$TMP/remote.sha256"
fi
if ! diff -q "$TMP/local.sha256" "$TMP/remote.sha256" > /dev/null; then
  diff "$TMP/local.sha256" "$TMP/remote.sha256" | head -20 >> "$LOG" || true
  fail 4 "sha256 对不上：$TARGET 和本地快照不一致（不做清理）"
fi
log "sha256 核对通过：$(wc -l < "$TMP/local.sha256") 个文件；chain.jsonl $(awk '$2=="chain.jsonl"{print $1}' "$TMP/local.sha256")"

# ---- 5. 清理之前：单调性检查。账本只追加：新备份的链不能比最近一份已有备份短，前面那些行要逐字节相同。
#      一份“合法但更短”的链（被回滚或误替换）也能过 verify；不查的话，30 天后好的备份会全部被轮换掉。不满足：不清理，退出码 6。
listing=$(rc lsf --dirs-only "$DEST") || fail 5 "列不出 $DEST 下的备份"
only_days() { while read -r x; do if valid_day "$x"; then echo "$x"; fi; done; }
dirs=$(printf '%s\n' "$listing" | sed 's|/$||' | only_days | sort)   # 名字不是合法日期的目录：不计数，不删
prev=$(printf '%s\n' "$dirs" | grep -v -x -F "$DAY" | grep . | tail -n 1 || true)
if [ -n "$prev" ]; then
  rc cat "$DEST/$prev/chain.jsonl" > "$TMP/prev_chain.jsonl" || fail 6 "读不到上一份备份 $prev 的 chain.jsonl，没有清理"
  n_old=$(wc -l < "$TMP/prev_chain.jsonl")
  n_new=$(wc -l < "$SNAP/chain.jsonl")
  if [ "$n_new" -lt "$n_old" ]; then
    fail 6 "单调性不满足：新链 $n_new 行，比上一份备份 $prev 的 $n_old 行短，没有清理"
  fi
  if ! head -n "$n_old" "$SNAP/chain.jsonl" | cmp -s - "$TMP/prev_chain.jsonl"; then
    fail 6 "单调性不满足：新链的前 $n_old 行和上一份备份 $prev 不一致（链头前缀变了），没有清理"
  fi
  log "单调性通过：上一份 $prev 有 $n_old 行，新链 $n_new 行，前 $n_old 行逐字节相同"
fi

# ---- 6. 保留最近 KEEP 份（只看名字是合法日期的目录）
n=$(printf '%s\n' "$dirs" | grep -c . || true)
if [ "$n" -gt "$KEEP" ]; then
  printf '%s\n' "$dirs" | head -n $((n - KEEP)) | while read -r old; do
    [ "$old" != "$DAY" ] || continue
    rc purge "$DEST/$old" || exit 5
    log "删掉旧备份 $DEST/$old"
  done || fail 5 "删旧备份失败（新备份已经好了）"
fi
log "完成：$TARGET；现在有 $(rc lsf --dirs-only "$DEST" | sed 's|/$||' | only_days | grep -c . || true) 份"
