#!/usr/bin/env bash
# 敏感数据加密备份（D8）：盐、用户链（含视图链）、个人映射、持仓库，经 rclone crypt 远端传到 Google Drive。
# 设计见 docs/v2/sensitive_crypt_backup.md（第 0 节，第 9、10 节的预登记补充优先）。
#
# 用法：
#   bash scripts/v2/backup_sensitive_crypt.sh [--config <文件>] [--remote gdrivecrypt] [--dest-path quantmind_sensitive] [--keep 30]
#        [--salt <文件>] [--users-dir <目录>] [--views-dir <目录>] [--mapping <文件或目录>] [--holdings-db <文件>] [--log <文件>] [--deep]
# 数据路径只从参数或配置文件（缺省 ~/.config/qm-sensitive-backup.conf，每行 键=值）来，脚本里没有缺省路径。
# 只备份今天（悉尼日期）：--date 只能等于今天，否则退出码 2。
#
# 口令：crypt 远端和它的两个口令由站长本人用 rclone config 建。本脚本不生成、不读、不打印口令，不读 rclone.conf，
# 不调用 rclone 的配置命令；判断远端在不在只用 rclone listremotes --long（只输出名字、类型、描述）。每次 rclone 调用都带
# --crypt-no-data-encryption=false（命令行参数优先于配置文件和环境变量）；环境里有削弱 crypt 的变量时拒绝运行。
# 日志和 status.json 里只有类别名、路径名、文件个数、目录名和退出码：没有文件内容、金额、口令，也没有敏感文件的大小和哈希。
#
# 步骤：单实例锁 → 清掉上次被杀留下的明文快照 → 查环境和 crypt 远端 → 快照（先用户链后视图链；持仓库用 SQLite backup API，
#       有截止时间）→ 当天已有带 OK 的备份就不传 → rclone sync 到 <远端>:<dest-path>/<日期>/ → cryptcheck，再下载回来比 sha256 →
#       写 OK（文件清单：sha256、字节数、路径）→ 分类（OK 清单和目录对得上才是有效备份；对不上时先单独再列一次）→
#       残缺目录只列出、一律不自动删 → 和上一份比有没有重置迹象 → 轮换（删每一份之前都再比一次）。
# 退出码：0 成功；2 参数、配置或环境不对（不调用 rclone）；3 快照没拿到；4 上传或核对失败，或确认不了当天目录；5 删旧备份失败；
#        6 有 OK 对不上的备份或读不到 OK；7 另一个实例正在运行；8 crypt 远端不存在、不是 crypt，或环境里有削弱 crypt 的变量；
#        9 源头像被重置（新备份已好，不轮换）；10 当天已有带 OK 的备份（什么都没传）；11 等源的锁超时（没有上传）。
set -euo pipefail
umask 077

RCLONE=${QM_RCLONE:-/home/lenovo/miniforge3/envs/qm-tools/bin/rclone}
PY=${QM_PY:-/home/lenovo/miniforge3/envs/quantmind/bin/python}
LOCK_WAIT=${QM_BACKUP_LOCK_WAIT:-60}                                          # 等源的锁（链的 .lock、持仓库）的秒数
STATE=${QM_CRYPT_BACKUP_STATE_DIR:-$HOME/.local/state/qm-sensitive-backup}   # run.lock 和 status.json
TODAY=${QM_BACKUP_TODAY:-$(TZ=Australia/Sydney date +%F)}                    # “今天”只算这一次；QM_BACKUP_TODAY 只给测试用
CONFIG=""
DAY=""
DEEP=0
declare -A CLI=() CFG=()
KEYS="remote dest_path keep salt users_dir views_dir mapping holdings_db log"

early() { echo "backup_sensitive_crypt.sh：$*" >&2; exit 2; }
while [ $# -gt 0 ]; do
  case $1 in
    --deep) DEEP=1; shift; continue ;;
  esac
  [ $# -ge 2 ] || early "参数 $1 后面要跟一个值"
  case $1 in
    --config) CONFIG=$2 ;;
    --date) DAY=$2 ;;
    --remote) CLI[remote]=$2 ;;
    --dest-path) CLI[dest_path]=$2 ;;
    --keep) CLI[keep]=$2 ;;
    --salt) CLI[salt]=$2 ;;
    --users-dir) CLI[users_dir]=$2 ;;
    --views-dir) CLI[views_dir]=$2 ;;
    --mapping) CLI[mapping]=$2 ;;
    --holdings-db) CLI[holdings_db]=$2 ;;
    --log) CLI[log]=$2 ;;
    *) early "不认识的参数 $1" ;;
  esac
  shift 2
done

# ---- 配置文件：每行 键=值；# 开头是注释；不认识的键报错。命令行优先。
cfgfile=${CONFIG:-$HOME/.config/qm-sensitive-backup.conf}
[ -z "$CONFIG" ] || [ -f "$CONFIG" ] || early "配置文件不存在：$CONFIG"
if [ -f "$cfgfile" ]; then
  ln_no=0
  while IFS= read -r line || [ -n "$line" ]; do
    ln_no=$((ln_no + 1))
    line=${line%$'\r'}
    [[ $line =~ ^[[:space:]]*(#.*)?$ ]] && continue
    [[ $line =~ ^[[:space:]]*([a-z_]+)[[:space:]]*=(.*)$ ]] || early "配置文件第 $ln_no 行不是 键=值 的格式：$cfgfile"
    k=${BASH_REMATCH[1]}
    v=${BASH_REMATCH[2]}
    v="${v#"${v%%[![:space:]]*}"}"
    v="${v%"${v##*[![:space:]]}"}"
    case " $KEYS " in *" $k "*) CFG[$k]=$v ;; *) early "配置文件第 $ln_no 行：不认识的键 $k" ;; esac
  done < "$cfgfile"
fi
get() { if [ -n "${CLI[$1]+x}" ]; then printf '%s' "${CLI[$1]}"; else printf '%s' "${CFG[$1]-}"; fi; }
expand() { case $1 in "~/"*) printf '%s/%s' "$HOME" "${1#\~/}" ;; *) printf '%s' "$1" ;; esac; }

REMOTE=$(get remote); REMOTE=${REMOTE:-gdrivecrypt}; REMOTE=${REMOTE%:}
DEST_PATH=$(get dest_path); DEST_PATH=${DEST_PATH:-quantmind_sensitive}
KEEP=$(get keep); KEEP=${KEEP:-30}
LOG=$(get log); LOG=$(expand "${LOG:-$HOME/logs/sensitive_crypt_backup.log}")
SALT=$(expand "$(get salt)")
USERS=$(expand "$(get users_dir)")
VIEWS=$(expand "$(get views_dir)")
MAPPING=$(expand "$(get mapping)")
HOLDINGS=$(expand "$(get holdings_db)")

mkdir -p "$(dirname "$LOG")"
log() { local m; m="$(TZ=Australia/Sydney date '+%F %T') [sensitive-backup] $*"; echo "$m" >> "$LOG"; echo "$m" >&2; }
fail() { local rc=$1; shift; log "失败（退出码 $rc）：$*"; exit "$rc"; }

valid_day() { [[ $1 =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] && [ "$(date -d "$1" +%F 2> /dev/null)" = "$1" ]; }
valid_day "$TODAY" || fail 2 "QM_BACKUP_TODAY 要是合法的 YYYY-MM-DD：$TODAY"
DAY=${DAY:-$TODAY}
valid_day "$DAY" || fail 2 "日期要是合法的 YYYY-MM-DD：$DAY"
# 只备份今天（文档第 9 节、第 10.4 节 S4）：备份里是现在的数据。过去的日期会冒充那天的备份；将来的日期永远轮换不掉、占名额。
[ "$DAY" = "$TODAY" ] || fail 2 "只备份今天（$TODAY），不接受 $DAY：备份里是现在的数据，不能写到别的日期下面；什么都没做"
[[ $KEEP =~ ^[0-9]+$ ]] && [ "$KEEP" -ge 1 ] || fail 2 "keep 要是正整数：$KEEP"
[[ $LOCK_WAIT =~ ^[0-9]+$ ]] || fail 2 "QM_BACKUP_LOCK_WAIT 要是非负整数：$LOCK_WAIT"
[[ $REMOTE =~ ^[A-Za-z0-9_-]+$ ]] || fail 2 "remote 只能是字母、数字、_ 和 -：$REMOTE"
[[ $DEST_PATH =~ ^[A-Za-z0-9_][A-Za-z0-9_./-]*$ ]] || fail 2 "dest_path 的格式不对：$DEST_PATH"
case "/$DEST_PATH/" in */./*|*/../*|*//*) fail 2 "dest_path 不能含 .、.. 这一级或空的一级：$DEST_PATH" ;; esac
DEST=$REMOTE:$DEST_PATH

ITEMS=()
NOTCONF=()
need_path() {   # $1 = 配置键，$2 = 路径，$3 = file | dir | any
  case $2 in /*) ;; *) fail 2 "$1 的路径要是绝对路径：$2" ;; esac
  [ ! -L "$2" ] || fail 2 "$1 的路径不能是符号链接：$2"
  case $3 in
    file) [ -f "$2" ] || fail 2 "配置了 $1，但文件不存在：$2" ;;
    dir) [ -d "$2" ] || fail 2 "配置了 $1，但目录不存在：$2" ;;
    any) [ -f "$2" ] || [ -d "$2" ] || fail 2 "配置了 $1，但不存在：$2" ;;
  esac
}
if [ -n "$SALT" ]; then need_path salt "$SALT" file; ITEMS+=(salt); else NOTCONF+=(salt); fi
if [ -n "$USERS" ]; then need_path users_dir "$USERS" dir; ITEMS+=(users); else NOTCONF+=(users_dir); fi
if [ -n "$VIEWS" ]; then need_path views_dir "$VIEWS" dir; ITEMS+=(views); else NOTCONF+=(views_dir); fi
if [ -n "$MAPPING" ]; then need_path mapping "$MAPPING" any; ITEMS+=(mapping); else NOTCONF+=(mapping); fi
if [ -n "$HOLDINGS" ]; then need_path holdings_db "$HOLDINGS" file; ITEMS+=(holdings); else NOTCONF+=(holdings_db); fi
[ ${#ITEMS[@]} -gt 0 ] || fail 2 "一类都没配置（salt、users_dir、views_dir、mapping、holdings_db）；见 docs/v2/sensitive_crypt_backup.md 第 1 节"
if [ -f "$MAPPING" ]; then
  [[ $(basename "$MAPPING") =~ ^[A-Za-z0-9._-]+$ ]] || fail 2 "个人映射的文件名只能用字母、数字、.、_、-：$(basename "$MAPPING")"
fi
[ -x "$RCLONE" ] || fail 2 "找不到 rclone：$RCLONE"
[ -z "$HOLDINGS" ] || [ -x "$PY" ] || fail 2 "找不到 python（拿持仓库快照要用）：$PY"
for c in flock sha256sum find stat head; do command -v "$c" > /dev/null || fail 2 "找不到 $c"; done

# 每次调用都强制加密内容：命令行参数优先于配置文件里的 no_data_encryption 和环境变量。不加 -v（DEBUG 级别可能带出请求头）。
rc() { "$RCLONE" --log-level NOTICE --crypt-no-data-encryption=false "$@"; }

# ---- 1. 单实例锁：任何 rclone 调用之前拿，拿到退出为止。拿不到：退出码 7，什么都不做，不写 status.json。
mkdir -p "$STATE"
exec 8>> "$STATE/run.lock"
flock -n 8 || fail 7 "另一个备份实例正在运行（锁 $STATE/run.lock），这次什么都没做"

UPLOADED=""
PRUNED=()
INVALID=()
PARTIAL=()
RESET=()
SKIPPED=()
NFILES=0
COUNTS="{}"
json_str() { printf '%s' "$1" | sed -z -e 's/\\/\\\\/g' -e 's/"/\\"/g' -e 's/\t/\\t/g' -e 's/\r/\\r/g' -e 's/\n/\\n/g' | tr -d '\000-\037'; }
json_arr() { local out="" x; for x in "$@"; do out="${out:+$out, }\"$(json_str "$x")\""; done; printf '[%s]' "$out"; }
arr() { local -n a=$1; json_arr ${a[@]+"${a[@]}"}; }
write_state() {   # 不含文件内容、大小、哈希、金额（格式见文档第 7 节）
  printf '{"run_at": "%s", "date": "%s", "dest": "%s", "exit_code": %s, "uploaded": "%s", "items": %s, "files": %s, "counts": %s, "pruned": %s, "invalid": %s, "partial": %s, "reset": %s, "skipped": %s}\n' \
    "$(TZ=Australia/Sydney date -Iseconds)" "$DAY" "$(json_str "$DEST")" "$1" "$(json_str "$UPLOADED")" "$(arr ITEMS)" "$NFILES" "$COUNTS" \
    "$(arr PRUNED)" "$(arr INVALID)" "$(arr PARTIAL)" "$(arr RESET)" "$(arr SKIPPED)" > "$STATE/status.json.tmp" && mv "$STATE/status.json.tmp" "$STATE/status.json"
}

# ---- 2. 明文快照目录：只放内存文件系统。先清掉上次被 kill -9 留下的（本脚本前缀、属于本用户、名字里的进程号已经不在）。
if [ -n "${QM_CRYPT_TMP:-}" ]; then tbase=$QM_CRYPT_TMP
elif [ -d /dev/shm ] && [ -w /dev/shm ]; then tbase=/dev/shm
else tbase=${TMPDIR:-/tmp}; fi
for old in "$tbase"/qm_sensitive_backup.*; do
  [ -d "$old" ] && [ ! -L "$old" ] && [ -O "$old" ] || continue
  opid=${old##*/qm_sensitive_backup.}
  opid=${opid%%.*}
  [[ $opid =~ ^[0-9]+$ ]] || continue
  ! kill -0 "$opid" 2> /dev/null || continue
  rm -rf "$old"
  log "删掉上次留下的快照目录 $old（进程 $opid 已经不在）"
done
TMP=$(mktemp -d "$tbase/qm_sensitive_backup.$$.XXXXXX")
on_exit() { local code=$?; write_state "$code" || true; rm -rf "$TMP"; }
trap on_exit EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
log "开始：类别 ${ITEMS[*]} → $DEST/$DAY（保留 $KEEP 份）"
[ ${#NOTCONF[@]} -eq 0 ] || log "没配置：${NOTCONF[*]}（这几类不备份）"

# ---- 3. 环境和 crypt 远端。环境里有削弱 crypt 的变量：拒绝运行。远端只看 listremotes --long 的名字和类型。
weak=()
for v in $(compgen -e); do
  case $v in RCLONE_CRYPT_*|*NO_DATA_ENCRYPTION*) weak+=("$v") ;; esac
done
[ ${#weak[@]} -eq 0 ] || fail 8 "环境变量里有会改 crypt 行为的设置（${weak[*]}）：拒绝运行，什么都没做；请去掉这些变量"
remotes=$(rc listremotes --long 2> /dev/null) || fail 8 "rclone listremotes 失败，确认不了 crypt 远端 $REMOTE: 在不在；什么都没做"
rtype=$(printf '%s\n' "$remotes" | awk -v n="$REMOTE:" '$1 == n {print $2; exit}')
[ -n "$rtype" ] || fail 8 "crypt 远端 $REMOTE: 不存在：请站长先按 docs/v2/sensitive_crypt_backup.md 第 3 节用 rclone config 建好；什么都没做"
[ "$rtype" = crypt ] || fail 8 "远端 $REMOTE: 的类型是 $rtype，不是 crypt：敏感数据不往没加密的远端传；什么都没做"

# ---- 4. 快照（只读源；明文只在 $TMP 里，退出时删掉）
SNAP=$TMP/snap
mkdir -p "$SNAP"
copy_chain() {   # $1 = 链目录，$2 = 快照里的目录。0 = 好了，1 = 复制出错，2 = 等锁超时，3 = 没有 .lock（没复制）
  local src=$1 dst=$2 f
  [ -f "$src/.lock" ] && [ ! -L "$src/.lock" ] || return 3
  exec 9< "$src/.lock" || return 1
  if ! flock -s -w "$LOCK_WAIT" 9; then exec 9<&-; return 2; fi
  mkdir -p "$dst" || { exec 9<&-; return 1; }
  for f in chain.jsonl head.json; do                         # index（可重建）、torn（只留本机）、.lock 不备份
    if [ -f "$src/$f" ] && [ ! -L "$src/$f" ]; then cp -p "$src/$f" "$dst/" || { exec 9<&-; return 1; }; fi
  done
  exec 9<&-
  return 0
}
take_chain() {   # $1 = 显示名，$2 = 源目录，$3 = 快照里的目录
  local r=0
  copy_chain "$2" "$3" || r=$?
  case $r in
    0) ;;
    2) fail 11 "等 $1 的共享锁超过 $LOCK_WAIT 秒（写入方一直占着），没有上传" ;;
    3) SKIPPED+=("$1"); log "$1 没有 .lock，没有复制（写入方建链之前会先建锁；有目录没锁说明它是手动放的）" ;;
    *) fail 3 "复制 $1 失败，没有上传" ;;
  esac
}
if [ -n "$SALT" ]; then
  mkdir -p "$SNAP/salt"
  cp -p "$SALT" "$SNAP/salt/views.salt" || fail 3 "复制盐失败，没有上传"
fi
# 先用户链、后视图链（文档第 10.1 节）：用户动作只会指向比它早的视图事件，这样备份里被指到的视图事件一定都在。
if [ -n "$USERS" ]; then
  for d in "$USERS"/*/; do
    d=${d%/}
    u=${d##*/}
    [[ $u =~ ^u[0-9]{2}$ ]] || continue
    if [ -L "$d" ]; then
      SKIPPED+=("users/$u")
      log "users/$u 是符号链接，不跟随，没有复制"
      continue
    fi
    take_chain "users/$u" "$d" "$SNAP/users/$u"
  done
fi
[ -z "$VIEWS" ] || take_chain views "$VIEWS" "$SNAP/views"
if [ -n "$MAPPING" ]; then
  if [ -d "$MAPPING" ]; then
    take_chain mapping "$MAPPING" "$SNAP/mapping"
  else
    mkdir -p "$SNAP/mapping"
    cp -p "$MAPPING" "$SNAP/mapping/" || fail 3 "复制个人映射失败，没有上传"
  fi
fi

# SQLite：snap 模式拿一致快照（backup API；源库只读打开，不 checkpoint；progress 回调检查截止时间），转成普通日志模式，
# 跑 integrity_check，数所有表的行数（只写进临时文件，不进日志）；count 模式只数行数。出错时只输出异常类名。
read -r -d '' PYPROG << 'PYEOF' || true
import sqlite3
import sys
import time
from pathlib import Path


class LockTimeout(Exception):
    pass


def rows(con):
    n = 0
    for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'").fetchall():
        n += con.execute('SELECT count(*) FROM "%s"' % t.replace('"', '""')).fetchone()[0]
    return n


mode = sys.argv[1]
try:
    if mode == "count":
        c = sqlite3.connect(Path(sys.argv[2]).resolve().as_uri() + "?mode=ro", uri=True)
        print(rows(c))
        c.close()
        sys.exit(0)
    deadline = time.monotonic() + float(sys.argv[4])

    def progress(status, remaining, total):
        if time.monotonic() > deadline:
            raise LockTimeout()

    src = sqlite3.connect(Path(sys.argv[2]).resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
    dst = sqlite3.connect(sys.argv[3])
    src.backup(dst, pages=-1, progress=progress)
    src.close()
    dst.execute("PRAGMA journal_mode=DELETE").fetchall()
    res = dst.execute("PRAGMA integrity_check").fetchall()
    if res != [("ok",)]:
        print("IntegrityCheckFailed", file=sys.stderr)
        sys.exit(4)
    with open(sys.argv[5], "w") as f:
        f.write(str(rows(dst)))
    dst.close()
except LockTimeout:
    print("LockTimeout", file=sys.stderr)
    sys.exit(5)
except Exception as e:  # noqa: BLE001
    print(type(e).__name__, file=sys.stderr)
    sys.exit(3)
PYEOF
SNAP_ROWS=""
if [ -n "$HOLDINGS" ]; then
  mkdir -p "$SNAP/holdings"
  r=0
  "$PY" -I -c "$PYPROG" snap "$HOLDINGS" "$SNAP/holdings/holdings.sqlite" "$LOCK_WAIT" "$TMP/rows" 2> "$TMP/sqlite.err" || r=$?
  case $r in
    0) SNAP_ROWS=$(cat "$TMP/rows") ;;
    5) fail 11 "等持仓库的锁超过 $LOCK_WAIT 秒（写入方一直占着），没有上传" ;;
    *) fail 3 "持仓库快照失败（$(head -c 80 "$TMP/sqlite.err" | tr -cd 'A-Za-z_')），没有上传" ;;
  esac
fi
NFILES=$(find "$SNAP" -type f | wc -l)
COUNTS="{$(for i in "${ITEMS[@]}"; do printf '"%s": %s, ' "$i" "$(find "$SNAP/$i" -type f 2> /dev/null | wc -l)"; done | sed 's/, $//')}"
[ "$NFILES" -gt 0 ] || fail 3 "快照里一个文件都没有（配置的目录是空的？），没有上传"
log "快照：类别 ${ITEMS[*]}，共 $NFILES 个文件"

manifest() {   # $1 = 目录：每个文件一行 <sha256> <字节数> <相对路径>，按路径排序；不含 OK 本身
  (cd "$1" && find . -type f ! -path ./OK | sed 's|^\./||' | LC_ALL=C sort | while IFS= read -r f; do
    printf '%s %s %s\n' "$(sha256sum < "$f" | cut -d' ' -f1)" "$(stat -c %s "$f")" "$f"
  done)
}

# ---- 5. 当天已经有带 OK 的备份：不覆盖（文档第 10.4 节 S5）。目录不存在（rclone 退出码 3）或只是残缺目录：照常上传。
TARGET=$DEST/$DAY
set +e
today=$(rc lsf -R --files-only "$TARGET" 2> /dev/null)
r=$?
set -e
case $r in
  0) if printf '%s\n' "$today" | grep -qx OK; then
       fail 10 "当天 $TARGET 已经有一份带 OK 记号的备份：不覆盖，什么都没传；要重做，请站长先手动挪走它"
     fi
     [ -z "$today" ] || log "当天目录 $TARGET 是之前一次没完成的残缺目录（从来没有 OK），这次覆盖它" ;;
  3) ;;
  *) fail 4 "确认不了当天目录 $TARGET 的状态（rclone 退出码 $r），没有上传" ;;
esac

# ---- 6. 上传：sync 让当天目录和这次的快照完全一致（只作用在当天目录里）
rc sync "$SNAP" "$TARGET" || fail 4 "rclone sync 失败"
UPLOADED=$TARGET
log "已上传到 $TARGET"

# ---- 7. 核对：cryptcheck（底层校验和），再下载回来（经 crypt 解密）比 sha256
rc cryptcheck "$SNAP" "$TARGET" --one-way || fail 4 "rclone cryptcheck 不一致（不写 OK，不轮换）"
manifest "$SNAP" > "$TMP/local.manifest"
rc copy "$TARGET" "$TMP/back" || fail 4 "下载回来核对失败（不写 OK，不轮换）"
manifest "$TMP/back" > "$TMP/back.manifest"
rm -rf "$TMP/back"
cmp -s "$TMP/local.manifest" "$TMP/back.manifest" || fail 4 "下载回来的文件和快照的 sha256 对不上（不写 OK，不轮换）"
log "核对通过：cryptcheck 和下载回来的 sha256 都对上了，$NFILES 个文件"

# ---- 8. OK 记号：文件清单（经 crypt 加密上传）
{ printf 'sha256_ok %s\n' "$(TZ=Australia/Sydney date -Iseconds)"; cat "$TMP/local.manifest"; } > "$TMP/OK"
rc copyto "$TMP/OK" "$TARGET/OK" || fail 4 "写 OK 记号失败（文件已传上去并核对过，但没有记号，不会被当作有效备份）"
log "已写 OK 记号：$TARGET/OK"

# ---- 9. 分类：OK 清单（路径和字节数）和目录对得上才是有效备份；--deep 时下载回来比 sha256
listing=$(rc lsf --dirs-only "$DEST") || fail 5 "列不出 $DEST 下的备份"
only_days() { while read -r x; do if valid_day "$x"; then echo "$x"; fi; done; }
dirs=$(printf '%s\n' "$listing" | sed 's|/$||' | only_days | LC_ALL=C sort)   # 名字不是合法日期的目录：不计数，不删
all_files=$(rc lsf -R --files-only --format sp "$DEST") || fail 5 "列不出 $DEST 下的文件"
has_ok() { printf '%s\n' "$all_files" | awk -F';' -v p="$1/OK" '$2 == p {f = 1} END {exit !f}'; }
ok_matches() {   # $1 = 目录名；0 = 对得上，1 = 确认对不上，2 = 读不到
  local d=$1 want got again
  rc cat "$DEST/$d/OK" > "$TMP/ok_$d" 2> /dev/null || { WHY="读不到 $d 的 OK 记号"; return 2; }
  want=$(awk 'NR > 1 && NF == 3 && $1 ~ /^[0-9a-f]{64}$/ {print $2 " " $3}' "$TMP/ok_$d" | LC_ALL=C sort)
  [ -n "$want" ] || { WHY="$d 的 OK 记号里没有文件清单"; return 1; }
  got=$(printf '%s\n' "$all_files" | awk -F';' -v p="$d/" 'index($2, p) == 1 && $2 != p "OK" {print $1 " " substr($2, length(p) + 1)}' | LC_ALL=C sort)
  if [ "$got" != "$want" ]; then
    # 先单独再列一次这个目录（文档第 9 节第 3 条）：整棵目录的列表漏列一个文件，不能当成篡改
    again=$(rc lsf -R --files-only --format sp "$DEST/$d" 2> /dev/null) || { WHY="整棵列表里 $d 和 OK 清单对不上，单独再列 $d 时失败"; return 2; }
    got=$(printf '%s\n' "$again" | awk -F';' 'NF >= 2 && $2 != "OK" {print $1 " " $2}' | LC_ALL=C sort)
    [ "$got" != "$want" ] || { WHY="整棵列表里 $d 和 OK 清单对不上，单独再列一次又对上了（两次列出来不一样）"; return 2; }
    WHY="$d 里的文件（路径和字节数）和 OK 记号的清单不一样（单独再列一次也一样）"
    return 1
  fi
  if [ "$DEEP" = 1 ]; then
    rm -rf "$TMP/deep"
    rc copy "$DEST/$d" "$TMP/deep" 2> /dev/null || { rm -rf "$TMP/deep"; WHY="下载 $d 失败（--deep）"; return 2; }
    [ "$(manifest "$TMP/deep")" = "$(awk 'NR > 1 && NF == 3' "$TMP/ok_$d")" ] || { rm -rf "$TMP/deep"; WHY="$d 下载回来的 sha256 和 OK 记号的清单不一样（--deep）"; return 1; }
    rm -rf "$TMP/deep"
  fi
  return 0
}
complete=()
partial=()
for d in $dirs; do
  if ! has_ok "$d"; then
    partial+=("$d")
    continue
  fi
  r=0
  ok_matches "$d" || r=$?
  if [ $r = 0 ]; then
    complete+=("$d")
  elif [ $r = 1 ]; then
    INVALID+=("$d")
    log "OK 记号和目录对不上：$WHY。$DEST/$d 不是有效备份：不占名额，也不删（等站长看）"
  else
    fail 6 "$WHY；这次什么都不轮换（下一次能读到就自动恢复）"
  fi
done
[ "$DEEP" = 0 ] || log "--deep：${#complete[@]} 份有效备份都下载回来比过 sha256"

# ---- 10. 残缺目录（没有 OK）：不当作有效备份、不占名额，一律不自动删（文档第 9 节第 1 条）
for d in ${partial[@]+"${partial[@]}"}; do
  PARTIAL+=("$d")
  log "残缺目录 $DEST/$d：没有 OK 记号，不当作有效备份，不自动删；确认不要了请站长手动 rclone purge"
done

# ---- 11. 重置迹象（文档第 10.2 节）：拿这次的快照和某一份有效备份的 OK 清单比。只写类别和路径，不写哈希和大小。
reset_check() {   # $1 = 有效备份的目录名；迹象写到 $TMP/reset_$1（每行 代码|说明）。0 = 没有，1 = 有，2 = 读不到
  local d=$1 out="$TMP/reset_$1" h s p f sz prev_rows
  : > "$out"
  while read -r h s p; do
    f="$SNAP/$p"
    if [ ! -f "$f" ]; then
      echo "missing:$p|少了 $p（$d 那份里有）" >> "$out"
      continue
    fi
    case $p in
      salt/*)
        [ "$(sha256sum < "$f" | cut -d' ' -f1)" = "$h" ] || echo "salt_changed|盐和 $d 那份的不一样" >> "$out" ;;
      *.jsonl)
        sz=$(stat -c %s "$f")
        if [ "$sz" -lt "$s" ] || [ "$(head -c "$s" "$f" | sha256sum | cut -d' ' -f1)" != "$h" ]; then
          echo "not_continued:$p|$p 不是 $d 那份的延续" >> "$out"
        fi ;;
      holdings/holdings.sqlite)
        sz=$(stat -c %s "$f")
        [ $((sz * 2)) -ge "$s" ] || echo "holdings_shrunk|持仓库比 $d 那份小了一半以上" >> "$out"
        if [ "$SNAP_ROWS" = 0 ]; then
          rc cat "$DEST/$d/$p" > "$TMP/prevdb" 2> /dev/null || { rm -f "$TMP/prevdb"; WHY="读不到 $d 的持仓库（核对是否变空）"; return 2; }
          prev_rows=$("$PY" -I -c "$PYPROG" count "$TMP/prevdb" 2> /dev/null) || { rm -f "$TMP/prevdb"; WHY="数不了 $d 那份持仓库的行数"; return 2; }
          rm -f "$TMP/prevdb"
          [ "$prev_rows" = 0 ] || echo "holdings_emptied|持仓库变空了（$d 那份不是空的）" >> "$out"
        fi ;;
    esac
  done < <(awk 'NR > 1 && NF == 3 && $1 ~ /^[0-9a-f]{64}$/' "$TMP/ok_$d")
  if [ -s "$out" ]; then return 1; fi
  return 0
}
note_reset() {   # $1 = 目录名，$2 = 场合
  local code msg
  while IFS='|' read -r code msg; do
    RESET+=("$code")
    log "重置迹象（$2 $1）：$msg"
  done < "$TMP/reset_$1"
}
for d in ${complete[@]+"${complete[@]}"}; do
  if [[ "$d" > "$DAY" ]]; then log "有比今天还新的有效备份 $d（时钟可能被调过）；今天这份不会被轮换掉"; fi
done
prev=""
for d in ${complete[@]+"${complete[@]}"}; do [ "$d" = "$DAY" ] || prev=$d; done
if [ -n "$prev" ]; then
  r=0
  reset_check "$prev" || r=$?
  [ $r != 2 ] || fail 6 "$WHY；这次不轮换（下一次能读到就自动恢复）"
  [ $r != 1 ] || note_reset "$prev" "对上一份"
fi
if [ ${#INVALID[@]} -gt 0 ]; then
  fail 6 "有 OK 和目录对不上的备份（${INVALID[*]}）：今天的备份已经好了，但这次不轮换；站长看过、处理掉那些目录后自动恢复"
fi
if [ ${#RESET[@]} -gt 0 ]; then
  fail 9 "源头像被重置（${RESET[*]}）：今天的备份已经好了，但这次不轮换；站长确认之后，手动挪走不要的旧备份"
fi

# ---- 12. 保留最近 KEEP 份有效备份。删每一份之前，都拿这次的快照和那一份再比一次：有重置迹象就不删、停止轮换。
n=${#complete[@]}
if [ "$n" -gt "$KEEP" ]; then
  for old in "${complete[@]:0:$((n - KEEP))}"; do
    [ "$old" != "$DAY" ] || continue
    r=0
    reset_check "$old" || r=$?
    [ $r != 2 ] || fail 6 "$WHY；这次不再轮换（下一次能读到就自动恢复）"
    if [ $r = 1 ]; then
      note_reset "$old" "旧备份"
      fail 9 "旧备份 $old 和这次的快照比有重置迹象：不删它，停止轮换；站长确认之后手动挪走"
    fi
    rc purge "$DEST/$old" || fail 5 "删旧备份 $old 失败（新备份已经好了）"
    PRUNED+=("$old")
    log "删掉旧备份 $DEST/$old"
  done
fi
log "完成：$TARGET；现在有 $((n - ${#PRUNED[@]})) 份有效备份"
