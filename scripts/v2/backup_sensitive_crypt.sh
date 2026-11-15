#!/usr/bin/env bash
# 敏感数据加密备份（D8）：盐、用户链、个人映射、持仓库，经 rclone crypt 远端传到 Google Drive。设计见 docs/v2/sensitive_crypt_backup.md。
#
# 用法：
#   bash scripts/v2/backup_sensitive_crypt.sh [--config <文件>] [--remote gdrivecrypt] [--dest-path quantmind_sensitive] [--keep 30]
#        [--salt <文件>] [--users-dir <目录>] [--mapping <文件或目录>] [--holdings-db <文件>] [--date YYYY-MM-DD] [--log <文件>] [--deep]
# 四类数据的路径只从参数或配置文件（缺省 ~/.config/qm-sensitive-backup.conf，每行 键=值）来，脚本里没有缺省路径。
#
# 口令：crypt 远端和它的两个口令由站长本人用 rclone config 建。本脚本不生成、不读、不打印口令，不读 rclone.conf，
# 不调用 rclone config；判断远端在不在只用 rclone listremotes --long（只输出名字、类型、描述）。
# 日志和 status.json 里只有类别名、文件个数、目录名和退出码：没有文件内容、金额、口令，也没有敏感文件的大小和哈希。
#
# 步骤：单实例锁 → 查 crypt 远端 → 快照（持仓库用 SQLite backup API 拿一致快照并跑 integrity_check）→ 撤当天旧的 OK →
#       rclone sync 到 <远端>:<dest-path>/<日期>/ → cryptcheck，再下载回来比 sha256 → 写 OK（文件清单：sha256、字节数、路径）→
#       分类（OK 清单和目录对得上才是有效备份；对不上时先单独再列一次）→ 残缺目录只列出、一律不自动删 → 保留最近 --keep 份。
# --date 只能是今天或以后：过去的日期不备份（退出码 2）。
# 退出码：0 成功；2 参数、配置或环境不对（包括过去的日期）；3 快照没拿到（没有上传）；4 撤 OK、上传或核对失败；5 清理失败；
#        6 有 OK 和目录对不上的备份或读不到 OK（新备份已好，没有清理有效备份）；7 另一个实例正在运行；8 crypt 远端不存在或不是 crypt。
set -euo pipefail
umask 077

RCLONE=${QM_RCLONE:-/home/lenovo/miniforge3/envs/qm-tools/bin/rclone}
PY=${QM_PY:-/home/lenovo/miniforge3/envs/quantmind/bin/python}
LOCK_WAIT=${QM_BACKUP_LOCK_WAIT:-60}                                          # 等链的共享锁的秒数
STATE=${QM_CRYPT_BACKUP_STATE_DIR:-$HOME/.local/state/qm-sensitive-backup}   # run.lock 和 status.json
CONFIG=""
DAY=$(TZ=Australia/Sydney date +%F)
DEEP=0
declare -A CLI=() CFG=()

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
    case $k in
      remote|dest_path|keep|salt|users_dir|mapping|holdings_db|log) CFG[$k]=$v ;;
      *) early "配置文件第 $ln_no 行：不认识的键 $k" ;;
    esac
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
MAPPING=$(expand "$(get mapping)")
HOLDINGS=$(expand "$(get holdings_db)")

mkdir -p "$(dirname "$LOG")"
log() { local m; m="$(TZ=Australia/Sydney date '+%F %T') [sensitive-backup] $*"; echo "$m" >> "$LOG"; echo "$m" >&2; }
fail() { local rc=$1; shift; log "失败（退出码 $rc）：$*"; exit "$rc"; }

valid_day() { [[ $1 =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] && [ "$(date -d "$1" +%F 2> /dev/null)" = "$1" ]; }
valid_day "$DAY" || fail 2 "日期要是合法的 YYYY-MM-DD：$DAY"
TODAY=${QM_BACKUP_TODAY:-$(TZ=Australia/Sydney date +%F)}             # QM_BACKUP_TODAY 只给测试用
valid_day "$TODAY" || fail 2 "QM_BACKUP_TODAY 要是合法的 YYYY-MM-DD：$TODAY"
# 过去的日期不备份（文档第 9 节第 2 条）：备份里永远是现在的数据，写到过去的日期下面既冒充那天的备份，又会先撤掉那天有效备份的 OK
if [[ "$DAY" < "$TODAY" ]]; then
  fail 2 "不备份过去的日期（$DAY 早于今天 $TODAY）：备份里是现在的数据，不能写到过去的日期下面；什么都没做"
fi
[[ $KEEP =~ ^[0-9]+$ ]] && [ "$KEEP" -ge 1 ] || fail 2 "keep 要是正整数：$KEEP"
[[ $LOCK_WAIT =~ ^[0-9]+$ ]] || fail 2 "QM_BACKUP_LOCK_WAIT 要是非负整数：$LOCK_WAIT"
[[ $REMOTE =~ ^[A-Za-z0-9_-]+$ ]] || fail 2 "remote 只能是字母、数字、_ 和 -：$REMOTE"
[[ $DEST_PATH =~ ^[A-Za-z0-9_][A-Za-z0-9_./-]*$ ]] || fail 2 "dest_path 的格式不对：$DEST_PATH"
case "/$DEST_PATH/" in */./*|*/../*|*//*) fail 2 "dest_path 不能含 .、.. 这一级或空的一级：$DEST_PATH" ;; esac
DEST=$REMOTE:$DEST_PATH

ITEMS=()
need_path() {   # $1 = 类别，$2 = 路径，$3 = file | dir | any
  case $2 in /*) ;; *) fail 2 "$1 的路径要是绝对路径：$2" ;; esac
  [ ! -L "$2" ] || fail 2 "$1 的路径不能是符号链接：$2"
  case $3 in
    file) [ -f "$2" ] || fail 2 "配置了 $1，但文件不存在：$2" ;;
    dir) [ -d "$2" ] || fail 2 "配置了 $1，但目录不存在：$2" ;;
    any) [ -f "$2" ] || [ -d "$2" ] || fail 2 "配置了 $1，但不存在：$2" ;;
  esac
}
[ -z "$SALT" ] || { need_path salt "$SALT" file; ITEMS+=(salt); }
[ -z "$USERS" ] || { need_path users_dir "$USERS" dir; ITEMS+=(users); }
[ -z "$MAPPING" ] || { need_path mapping "$MAPPING" any; ITEMS+=(mapping); }
[ -z "$HOLDINGS" ] || { need_path holdings_db "$HOLDINGS" file; ITEMS+=(holdings); }
[ ${#ITEMS[@]} -gt 0 ] || fail 2 "四类（salt、users_dir、mapping、holdings_db）一类都没配置；见 docs/v2/sensitive_crypt_backup.md 第 1 节"
if [ -f "$MAPPING" ]; then
  [[ $(basename "$MAPPING") =~ ^[A-Za-z0-9._-]+$ ]] || fail 2 "个人映射的文件名只能用字母、数字、.、_、-：$(basename "$MAPPING")"
fi
[ -x "$RCLONE" ] || fail 2 "找不到 rclone：$RCLONE"
[ -z "$HOLDINGS" ] || [ -x "$PY" ] || fail 2 "找不到 python（拿持仓库快照要用）：$PY"
for c in flock sha256sum find stat; do command -v "$c" > /dev/null || fail 2 "找不到 $c"; done

rc() { "$RCLONE" --log-level NOTICE "$@"; }          # 不加 -v：rclone 在 DEBUG 级别才可能带出请求头

# ---- 1. 单实例锁：任何 rclone 调用之前拿，拿到退出为止。拿不到：退出码 7，什么都不做，不写 status.json。
mkdir -p "$STATE"
exec 8>> "$STATE/run.lock"
flock -n 8 || fail 7 "另一个备份实例正在运行（锁 $STATE/run.lock），这次什么都没做"

UPLOADED=""
PRUNED=()
INVALID=()
PARTIAL=()
NFILES=0
json_str() { printf '%s' "$1" | sed -z -e 's/\\/\\\\/g' -e 's/"/\\"/g' -e 's/\t/\\t/g' -e 's/\r/\\r/g' -e 's/\n/\\n/g' | tr -d '\000-\037'; }
json_arr() { local out="" x; for x in "$@"; do out="${out:+$out, }\"$(json_str "$x")\""; done; printf '[%s]' "$out"; }
write_state() {   # 不含文件内容、大小、哈希、金额（格式见文档第 7 节）
  printf '{"run_at": "%s", "date": "%s", "dest": "%s", "exit_code": %s, "uploaded": "%s", "items": %s, "files": %s, "pruned": %s, "invalid": %s, "partial": %s}\n' \
    "$(TZ=Australia/Sydney date -Iseconds)" "$DAY" "$(json_str "$DEST")" "$1" "$(json_str "$UPLOADED")" "$(json_arr "${ITEMS[@]}")" "$NFILES" \
    "$(json_arr ${PRUNED[@]+"${PRUNED[@]}"})" "$(json_arr ${INVALID[@]+"${INVALID[@]}"})" "$(json_arr ${PARTIAL[@]+"${PARTIAL[@]}"})" \
    > "$STATE/status.json.tmp" && mv "$STATE/status.json.tmp" "$STATE/status.json"
}
if [ -n "${QM_CRYPT_TMP:-}" ]; then tbase=$QM_CRYPT_TMP
elif [ -d /dev/shm ] && [ -w /dev/shm ]; then tbase=/dev/shm          # 明文快照只放内存文件系统
else tbase=${TMPDIR:-/tmp}; fi
TMP=$(mktemp -d "$tbase/qm_sensitive_backup.XXXXXX")
on_exit() { local code=$?; write_state "$code" || true; rm -rf "$TMP"; }
trap on_exit EXIT
log "开始：类别 ${ITEMS[*]} → $DEST/$DAY（保留 $KEEP 份）"

# ---- 2. crypt 远端：只看 listremotes --long 的名字和类型。不在或不是 crypt：退出码 8，什么都不做。
remotes=$(rc listremotes --long 2> /dev/null) || fail 8 "rclone listremotes 失败，确认不了 crypt 远端 $REMOTE: 在不在；什么都没做"
rtype=$(printf '%s\n' "$remotes" | awk -v n="$REMOTE:" '$1 == n {print $2; exit}')
[ -n "$rtype" ] || fail 8 "crypt 远端 $REMOTE: 不存在：请站长先按 docs/v2/sensitive_crypt_backup.md 第 3 节用 rclone config 建好；什么都没做"
[ "$rtype" = crypt ] || fail 8 "远端 $REMOTE: 的类型是 $rtype，不是 crypt：敏感数据不往没加密的远端传；什么都没做"

# ---- 3. 快照（只读源；明文只在 $TMP 里，退出时删掉）
SNAP=$TMP/snap
mkdir -p "$SNAP"
copy_chain() {   # $1 = 链目录，$2 = 快照里的目录。拿链的 .lock 共享锁，只复制 chain.jsonl、head.json（index 可重建，torn 只留本机）
  local src=$1 dst=$2 f
  mkdir -p "$dst" || return 1
  if [ -f "$src/.lock" ]; then
    exec 9< "$src/.lock" || return 1
    flock -s -w "$LOCK_WAIT" 9 || { exec 9<&-; return 1; }
  fi
  for f in chain.jsonl head.json; do
    if [ -f "$src/$f" ] && [ ! -L "$src/$f" ]; then cp -p "$src/$f" "$dst/" || { exec 9<&-; return 1; }; fi
  done
  exec 9<&-
  return 0
}
if [ -n "$SALT" ]; then
  mkdir -p "$SNAP/salt"
  cp -p "$SALT" "$SNAP/salt/views.salt" || fail 3 "复制盐失败，没有上传"
fi
if [ -n "$USERS" ]; then
  for d in "$USERS"/*/; do
    d=${d%/}
    u=${d##*/}
    [[ $u =~ ^u[0-9]{2}$ ]] && [ ! -L "$d" ] || continue
    copy_chain "$d" "$SNAP/users/$u" || fail 3 "复制用户链 $u 失败（$LOCK_WAIT 秒内拿不到共享锁，或复制出错），没有上传"
  done
fi
if [ -n "$MAPPING" ]; then
  if [ -d "$MAPPING" ]; then
    copy_chain "$MAPPING" "$SNAP/mapping" || fail 3 "复制个人映射失败（拿不到共享锁，或复制出错），没有上传"
  else
    mkdir -p "$SNAP/mapping"
    cp -p "$MAPPING" "$SNAP/mapping/" || fail 3 "复制个人映射失败，没有上传"
  fi
fi
if [ -n "$HOLDINGS" ]; then
  mkdir -p "$SNAP/holdings"
  # 一致快照：SQLite backup API，源库只读打开（WAL 里已提交的内容也会带上），快照改成普通日志模式，再跑 integrity_check。
  # 出错时只输出异常的类名，不输出任何内容。
  if ! "$PY" -I - "$HOLDINGS" "$SNAP/holdings/holdings.sqlite" 2> "$TMP/sqlite.err" << 'PYEOF'
import sqlite3
import sys
from pathlib import Path

try:
    src = sqlite3.connect(Path(sys.argv[1]).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    dst = sqlite3.connect(sys.argv[2])
    src.backup(dst)
    src.close()
    dst.execute("PRAGMA journal_mode=DELETE").fetchall()
    res = dst.execute("PRAGMA integrity_check").fetchall()
    dst.close()
except Exception as e:  # noqa: BLE001
    print(type(e).__name__, file=sys.stderr)
    sys.exit(3)
if res != [("ok",)]:
    print("IntegrityCheckFailed", file=sys.stderr)
    sys.exit(4)
PYEOF
  then
    fail 3 "持仓库快照失败（$(head -c 80 "$TMP/sqlite.err" | tr -cd 'A-Za-z_')），没有上传"
  fi
fi
NFILES=$(find "$SNAP" -type f | wc -l)
[ "$NFILES" -gt 0 ] || fail 3 "快照里一个文件都没有（配置的目录是空的？），没有上传"
log "快照：类别 ${ITEMS[*]}，共 $NFILES 个文件"

manifest() {   # $1 = 目录：每个文件一行 <sha256> <字节数> <相对路径>，按路径排序；不含 OK 本身
  (cd "$1" && find . -type f ! -path ./OK | sed 's|^\./||' | LC_ALL=C sort | while IFS= read -r f; do
    printf '%s %s %s\n' "$(sha256sum < "$f" | cut -d' ' -f1)" "$(stat -c %s "$f")" "$f"
  done)
}

# ---- 4. 先撤当天旧的 OK（同一天重跑）；撤不掉就不上传
TARGET=$DEST/$DAY
set +e
rc deletefile "$TARGET/OK" 2> "$TMP/deletefile.err"
r=$?
set -e
case $r in
  0) log "同一天重跑：先撤掉当天旧的 OK 记号 $TARGET/OK" ;;
  3|4) ;;                                                    # rclone：目录或文件不存在
  *) fail 4 "撤不掉当天旧的 OK 记号（rclone 退出码 $r），没有上传，当天已有的备份没动" ;;
esac

# ---- 5. 上传：sync 让当天目录和这次的快照完全一致（只作用在当天目录里）
rc sync "$SNAP" "$TARGET" || fail 4 "rclone sync 失败"
UPLOADED=$TARGET
log "已上传到 $TARGET"

# ---- 6. 核对：cryptcheck（底层校验和），再下载回来（经 crypt 解密）比 sha256
rc cryptcheck "$SNAP" "$TARGET" --one-way || fail 4 "rclone cryptcheck 不一致（不写 OK，不清理）"
manifest "$SNAP" > "$TMP/local.manifest"
rc copy "$TARGET" "$TMP/back" || fail 4 "下载回来核对失败（不写 OK，不清理）"
manifest "$TMP/back" > "$TMP/back.manifest"
cmp -s "$TMP/local.manifest" "$TMP/back.manifest" || fail 4 "下载回来的文件和快照的 sha256 对不上（不写 OK，不清理）"
log "核对通过：cryptcheck 和下载回来的 sha256 都对上了，$NFILES 个文件"

# ---- 7. OK 记号：文件清单（经 crypt 加密上传）
{ printf 'sha256_ok %s\n' "$(TZ=Australia/Sydney date -Iseconds)"; cat "$TMP/local.manifest"; } > "$TMP/OK"
rc copyto "$TMP/OK" "$TARGET/OK" || fail 4 "写 OK 记号失败（文件已传上去并核对过，但没有记号，不会被当作有效备份）"
log "已写 OK 记号：$TARGET/OK"

# ---- 8. 分类：OK 清单（路径和字节数）和目录对得上才是有效备份；--deep 时下载回来比 sha256
listing=$(rc lsf --dirs-only "$DEST") || fail 5 "列不出 $DEST 下的备份"
only_days() { while read -r x; do if valid_day "$x"; then echo "$x"; fi; done; }
dirs=$(printf '%s\n' "$listing" | sed 's|/$||' | only_days | LC_ALL=C sort)   # 名字不是合法日期的目录：不计数，不删
all_files=$(rc lsf -R --files-only --format sp "$DEST") || fail 5 "列不出 $DEST 下的文件"
has_ok() { printf '%s\n' "$all_files" | awk -F';' -v p="$1/OK" '$2 == p {f = 1} END {exit !f}'; }
ok_matches() {   # $1 = 目录名；0 = 对得上，1 = 确认对不上，2 = 读不到
  local d=$1 want got
  rc cat "$DEST/$d/OK" > "$TMP/ok_$d" 2> /dev/null || { WHY="读不到 $d 的 OK 记号"; return 2; }
  want=$(awk 'NR > 1 && NF == 3 && $1 ~ /^[0-9a-f]{64}$/ {print $2 " " $3}' "$TMP/ok_$d" | LC_ALL=C sort)
  [ -n "$want" ] || { WHY="$d 的 OK 记号里没有文件清单"; return 1; }
  got=$(printf '%s\n' "$all_files" | awk -F';' -v p="$d/" 'index($2, p) == 1 && $2 != p "OK" {print $1 " " substr($2, length(p) + 1)}' | LC_ALL=C sort)
  if [ "$got" != "$want" ]; then
    # 先单独再列一次这个目录（文档第 9 节第 3 条）：整棵目录的列表漏列一个文件，不能当成篡改
    local again
    again=$(rc lsf -R --files-only --format sp "$DEST/$d" 2> /dev/null) || { WHY="整棵列表里 $d 和 OK 清单对不上，单独再列 $d 时失败"; return 2; }
    got=$(printf '%s\n' "$again" | awk -F';' 'NF >= 2 && $2 != "OK" {print $1 " " $2}' | LC_ALL=C sort)
    [ "$got" != "$want" ] || { WHY="整棵列表里 $d 和 OK 清单对不上，单独再列一次又对上了（两次列出来不一样）"; return 2; }
    WHY="$d 里的文件（路径和字节数）和 OK 记号的清单不一样（单独再列一次也一样）"
    return 1
  fi
  if [ "$DEEP" = 1 ]; then
    rm -rf "$TMP/deep"
    rc copy "$DEST/$d" "$TMP/deep" 2> /dev/null || { WHY="下载 $d 失败（--deep）"; return 2; }
    [ "$(manifest "$TMP/deep")" = "$(awk 'NR > 1 && NF == 3' "$TMP/ok_$d")" ] || { WHY="$d 下载回来的 sha256 和 OK 记号的清单不一样（--deep）"; return 1; }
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
    fail 6 "$WHY；这次什么都不清理（下一次能读到就自动恢复）"
  fi
done
[ "$DEEP" = 0 ] || log "--deep：${#complete[@]} 份有效备份都下载回来比过 sha256"

# ---- 9. 残缺目录（没有 OK）：不当作有效备份、不占名额，一律不自动删（文档第 9 节第 1 条）。
#      脚本分不清“从来没传完的”和“原本有效、撤了 OK 后重传失败的”；后一种里可能有那天唯一一份完整的数据。
for d in ${partial[@]+"${partial[@]}"}; do
  PARTIAL+=("$d")
  log "残缺目录 $DEST/$d：没有 OK 记号，不当作有效备份，不自动删；确认不要了请站长手动 rclone purge"
done
if [ ${#INVALID[@]} -gt 0 ]; then
  fail 6 "有 OK 和目录对不上的备份（${INVALID[*]}）：今天的备份已经好了，但这次不清理有效备份；站长看过、处理掉那些目录后自动恢复"
fi

# ---- 10. 保留最近 KEEP 份有效备份
n=${#complete[@]}
if [ "$n" -gt "$KEEP" ]; then
  for old in "${complete[@]:0:$((n - KEEP))}"; do
    [ "$old" != "$DAY" ] || continue
    rc purge "$DEST/$old" || fail 5 "删旧备份 $old 失败（新备份已经好了）"
    PRUNED+=("$old")
    log "删掉旧备份 $DEST/$old"
  done
fi
log "完成：$TARGET；现在有 $((n - ${#PRUNED[@]})) 份有效备份"
