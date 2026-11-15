#!/usr/bin/env bash
# 决策账本每天备份到 Google Drive（站长 11-15 定）。只读生产账本；先校验链，再上传；上传后核对 sha256；保留最近 30 份。
#
# 用法：
#   bash scripts/v2/backup_ledger_drive.sh [--dest gdrive:quantmind_coldstore/decision_ledger] [--keep 30] [--date YYYY-MM-DD]
#                                          [--ledger-dir <账本目录>] [--code-dir <跑 verify 的检出>]
#                                          [--rclone-config <rclone 配置文件，缺省 ~/.config/rclone/rclone.conf>]
# 缺省：账本目录是生产主链 /home/lenovo/projects/quantmind/data/line_a_v2/v2/decision_ledger，verify 用 ~/projects/qmv2-integration
# 的代码（和定时冻结同一份），日期是悉尼当天。
#
# 备份哪些：chain.jsonl、head.json、status.json、replay_t052/。index/ 不备份（可以重建），.lock、reports/ 不备份。
# 步骤：
#   1. 拿账本的共享锁（flock -s .lock，最多等 60 秒）复制一份快照到临时目录；写入方这时会等，复制只要几毫秒。不改生产的任何文件。
#   2. 在快照的另一份副本上跑 verify（主链和回放链）。verify 会写它所在目录的 status.json，所以不在快照本身、更不在生产目录上跑。
#      不通过：不上传，不动已有的任何备份，退出码 3，日志写明原因。
#   3. 上传之前先读当天目录（--date 指的那个）里已有的 chain.jsonl（第四次复核 P3-A 第一道防线）：当前链不是它的字节延续
#      （它的全部字节就是当前链开头的那些字节）：不撤 OK、不上传，写 HOLD，退出码 6；读不到：不撤 OK、不上传，退出码 4。
#      往历史日期补跑（DAY 早于悉尼的真实今天、当天目录里已有链、Drive 上又有更晚的日期目录）：不撤 OK、不上传，退出码 2。
#      DAY 是今天或以后时，更晚的日期目录只记一条警告（第五次复核 P3-E）。
#      然后撤掉当天目录里旧的 OK 记号（同一天重跑时；撤不掉就不上传，退出码 4），再 rclone copy 快照到 <dest>/<日期>/。
#   4. 核对：rclone check（Drive 用 md5）；再逐个文件比 sha256：Drive 给出的 sha256 和本地快照的 sha256 一一相同；
#      Drive 没给 sha256 的文件，下载回来算。有一个不同：退出码 4，不做清理。
#   5. 核对通过后往当天目录放一个 OK 记号（记着链的 sha256）；只有带 OK、并且 OK 记的 sha256 和目录里的 chain.jsonl 相同的目录
#      才算有效备份（单调性比对、保留名额都只看它们）。没有 OK 的残缺目录不当作上一份；超过 1 天的，只有确认没有 chain.jsonl、
#      或者它的链是当前链的字节前缀时才清掉（第二道防线）；HOLD 在时只清没有链的（第三道防线）；链不是前缀的不删，写 HOLD。
#      带 OK 却对不上的（链被删、被换，OK 里没有 sha256）：不是有效备份，也不删，写 HOLD，退出码 6。全量列表里没有链时，
#      先单独 cat 一次、单独列一次那个目录，确认真的没有才算“链被删”（第四次复核 P3-B）。
#   5b. 单调性：当前链要是最近一份有效备份的延续（行数不少、前缀逐字节相同）。确认不是延续：写 HOLD，退出码 6；
#      读不到：当天退出码 6、不清理、不写 HOLD。
#   6. 保留最近 --keep 份：<dest> 下名字是合法日期（YYYY-MM-DD）的目录，按名字排序，只删最旧的多余几份。别的目录（包括 2026-13-45
#      这种不合法的日期名）不计数、不删。删失败退出码 5（备份本身已经好了）。
# 退出码：0 成功；2 参数或环境不对（包括状态目录不可写、往已有链的历史日期补跑、环境里有 RCLONE_ 变量、rclone 配置文件不存在）；3 链校验没过（没有上传）；
#        4 上传或核对失败（包括撤不掉当天的 OK、读不到当天目录里已有的链）；5 清理旧备份失败；
#        6 单调性不满足、对不上或 HOLD（没有清理有效备份；当天目录已有的链不是当前链的前缀时也没有上传）；
#        7 另一个实例正在运行（单实例锁，状态目录下的 run.lock；什么都没做）。
# 测试钩子（QM_BACKUP_TODAY、QM_BACKUP_VERIFY_CMD、QM_RCLONE、QM_PY、QM_BACKUP_STATE_DIR）只在 QM_BACKUP_TEST=1 时生效；
# 生产里设了任何一个都退出码 2（第六次复核 P3-H）。实际用的“今天”和生效的钩子写进日志和 status.json。
# 环境里有任何 RCLONE_ 开头的变量：退出码 2，日志只写变量名（第七次复核 P3-K；测试模式也一样）。每次调用 rclone 都带
# --config=<--rclone-config 指的文件>，路径写进日志；脚本只检查这个文件存在，不读内容。
#
# 不打印 token：不读、不显示 rclone 的配置；rclone 只用 NOTICE 级别的日志。日志写到 --log（缺省 ~/logs/ledger_drive_backup.log），同时打到标准错误。
set -euo pipefail
umask 077

SYD_TODAY=$(TZ=Australia/Sydney date +%F)     # 悉尼的真实今天：在解析参数之前取，不会被 --date 带偏
RCLONE=/home/lenovo/miniforge3/envs/qm-tools/bin/rclone
PY=/home/lenovo/miniforge3/envs/quantmind/bin/python
DEST=gdrive:quantmind_coldstore/decision_ledger
KEEP=30
DAY=$SYD_TODAY
TODAY=$SYD_TODAY                               # 判断补跑用的“今天”
LEDGER=/home/lenovo/projects/quantmind/data/line_a_v2/v2/decision_ledger
CODE=/home/lenovo/projects/qmv2-integration
LOG=$HOME/logs/ledger_drive_backup.log
RCONF=$HOME/.config/rclone/rclone.conf        # 传给 rclone 的 --config（rclone 在 Linux 上的缺省位置）
LOCK_WAIT=${QM_BACKUP_LOCK_WAIT:-60}          # 等账本共享锁的秒数（生产可调的参数，不是测试钩子）
VERIFY_CMD=""
STATE=$HOME/.local/state/qm-ledger-backup     # HOLD 标记和给健康摘要读的 status.json
# 测试钩子（第六次复核 P3-H）：只有 QM_BACKUP_TEST=1 时才生效。生产里设了任何一个都退出码 2（见下面），什么都不做。
#   QM_BACKUP_TODAY 换掉“今天”；QM_BACKUP_VERIFY_CMD 换掉 verify（参数：副本目录 main|replay）；QM_RCLONE 换掉 rclone；
#   QM_PY 换掉跑 verify 的 Python；QM_BACKUP_STATE_DIR 换掉 HOLD 和 status.json 所在的目录。
TEST_SET=${QM_BACKUP_TEST+set}                # 设了（哪怕是空值）就必须是 1（第七次复核 P3-K）
TEST_MODE=${QM_BACKUP_TEST-}
HOOKS=""
for v in QM_BACKUP_TODAY QM_BACKUP_VERIFY_CMD QM_RCLONE QM_PY QM_BACKUP_STATE_DIR; do
  if [ -n "${!v+x}" ]; then HOOKS="${HOOKS:+$HOOKS }$v"; fi
done
if [ "$TEST_MODE" = 1 ]; then
  RCLONE=${QM_RCLONE:-$RCLONE}
  PY=${QM_PY:-$PY}
  TODAY=${QM_BACKUP_TODAY:-$TODAY}
  VERIFY_CMD=${QM_BACKUP_VERIFY_CMD:-}
  STATE=${QM_BACKUP_STATE_DIR:-$STATE}
fi

while [ $# -gt 0 ]; do
  case $1 in
    --dest) DEST=$2; shift 2 ;;
    --keep) KEEP=$2; shift 2 ;;
    --date) DAY=$2; shift 2 ;;
    --ledger-dir) LEDGER=$2; shift 2 ;;
    --code-dir) CODE=$2; shift 2 ;;
    --log) LOG=$2; shift 2 ;;
    --rclone-config) RCONF=$2; shift 2 ;;
    *) echo "backup_ledger_drive.sh：不认识的参数 $1" >&2; exit 2 ;;
  esac
done

mkdir -p "$(dirname "$LOG")" || { echo "backup_ledger_drive.sh：建不出日志目录 $(dirname "$LOG")" >&2; exit 2; }
log() { local m; m="$(TZ=Australia/Sydney date '+%F %T') [ledger-backup] $*"; echo "$m" >> "$LOG"; echo "$m" >&2; }
fail() { local rc=$1; shift; log "失败（退出码 $rc）：$*"; exit "$rc"; }

# RCLONE_ 开头的环境变量能悄悄改掉 rclone 的行为（把 gdrive: 指到本地、关掉回收站、只演练不删……）：一律拒绝，测试模式也一样。
# 只写变量名，不写值。在建状态目录、拿锁、调用 rclone 之前。
rclone_env=""
while IFS= read -r v; do
  case $v in RCLONE_*) rclone_env="${rclone_env:+$rclone_env }$v" ;; esac
done < <(compgen -e)
[ -z "$rclone_env" ] || fail 2 "环境变量里有 RCLONE_ 开头的变量（$rclone_env）：它们能改掉 rclone 用的配置、远端类型、回收站、演练模式等，拒绝运行，什么都没做，没有碰 Drive；请从 cron 环境里去掉"
if [ -z "$TEST_SET" ]; then
  [ -z "$HOOKS" ] || fail 2 "生产运行不认测试钩子：设了 $HOOKS，但没有 QM_BACKUP_TEST=1。这些变量只给测试用（会换掉 rclone、跳过链校验、改掉“今天”或 HOLD 所在的目录），请从 cron 环境里去掉；什么都没做，没有碰 Drive"
elif [ "$TEST_MODE" != 1 ]; then
  fail 2 "QM_BACKUP_TEST 只能不设，或者设成 1：「$TEST_MODE」；什么都没做，没有碰 Drive"
fi
ACTIVE_HOOKS=""
[ "$TEST_MODE" != 1 ] || ACTIVE_HOOKS=$HOOKS
valid_day() { [[ $1 =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] && [ "$(date -d "$1" +%F 2> /dev/null)" = "$1" ]; }   # 2026-13-45 这种不算日期
valid_day "$DAY" || fail 2 "日期要是合法的 YYYY-MM-DD：$DAY"
valid_day "$TODAY" || fail 2 "QM_BACKUP_TODAY 要是合法的 YYYY-MM-DD：$TODAY"
[[ $KEEP =~ ^[0-9]+$ ]] && [ "$KEEP" -ge 1 ] || fail 2 "--keep 要是正整数：$KEEP"
[[ $LOCK_WAIT =~ ^[0-9]+$ ]] || fail 2 "QM_BACKUP_LOCK_WAIT 要是非负整数：$LOCK_WAIT"
[[ $DEST =~ ^[A-Za-z0-9_-]+:[^[:space:]]+$ ]] || fail 2 "--dest 要是 <remote>:<路径>：$DEST"
case $DEST in */) fail 2 "--dest 不要以 / 结尾：$DEST" ;; esac
dest_path=${DEST#*:}
case "/$dest_path/" in */./*|*/../*|//) fail 2 "--dest 的路径不能是 .、..，也不能含 . 或 .. 这一级：$DEST" ;; esac
[ -x "$RCLONE" ] || fail 2 "找不到 rclone：$RCLONE"
case $RCONF in /*) ;; *) fail 2 "--rclone-config 要是绝对路径：$RCONF" ;; esac
[ -f "$RCONF" ] || fail 2 "rclone 配置文件不存在：$RCONF（用 --rclone-config 指明）；什么都没做，没有碰 Drive"
[ -d "$LEDGER" ] && [ -f "$LEDGER/chain.jsonl" ] || fail 2 "账本目录不对（没有 chain.jsonl）：$LEDGER"
case $(cd "$LEDGER" && pwd -P) in "$HOME"/.local/share/quantmind*) fail 2 "账本目录不能在个人目录下" ;; esac
command -v flock > /dev/null || fail 2 "找不到 flock"
command -v sha256sum > /dev/null || fail 2 "找不到 sha256sum"

rc() { "$RCLONE" --config="$RCONF" --log-level NOTICE "$@"; }   # 不加 -v：rclone 在 DEBUG 级别才可能带出请求头。--config 写成一个参数

mkdir -p "$STATE" || fail 2 "建不出状态目录 $STATE"
# 单实例锁：在任何 rclone 调用之前拿，一直拿到脚本退出（子进程继承这个文件描述符）。两个实例同时跑时，一个的残缺目录清理
# 可能删掉另一个正在上传、还没写 OK 的目录。拿不到锁：退出码 7，不碰 Drive，也不写 status.json（不覆盖正在跑的那个的状态）。
# 状态目录不可写（锁文件打不开）：退出码 2，不碰 Drive，status.json 也写不了（第四次复核 P3-D）。
exec 8>> "$STATE/run.lock" || fail 2 "状态目录不可写，打不开锁文件 $STATE/run.lock；没有碰 Drive"
flock -n 8 || fail 7 "另一个备份实例正在运行（锁 $STATE/run.lock），这次什么都没做，没有碰 Drive"
HOLD=$STATE/HOLD
UPLOADED=""
PRUNED=""
json_str() {   # JSON 字符串转义：反斜杠、引号、制表符、回车、换行；其余控制字符（U+0000–U+001F）删掉
  printf '%s' "$1" | sed -z -e 's/\\/\\\\/g' -e 's/"/\\"/g' -e 's/\t/\\t/g' -e 's/\r/\\r/g' -e 's/\n/\\n/g' | tr -d '\000-\037'
}
write_state() {   # 每次运行结束都写：给以后的健康摘要读（格式见 docs/v2/ledger_drive_backup.md 第 6 节）
  local code=$1 hold=false since="" reason=""
  if [ -f "$HOLD" ]; then
    hold=true
    since=$(sed -n 's/^since=//p' "$HOLD" | head -n 1)
    reason=$(sed -n 's/^reason=//p' "$HOLD" | head -n 1)
  fi
  local hooks_json="" h
  for h in $ACTIVE_HOOKS; do hooks_json="${hooks_json:+$hooks_json, }\"$h\""; done
  printf '{"run_at": "%s", "date": "%s", "today": "%s", "dest": "%s", "exit_code": %s, "uploaded": "%s", "pruned": [%s], "hold": %s, "hold_since": "%s", "hold_reason": "%s", "test_hooks": [%s]}\n' \
    "$(TZ=Australia/Sydney date -Iseconds)" "$DAY" "$TODAY" "$(json_str "$DEST")" "$code" "$(json_str "$UPLOADED")" "$PRUNED" "$hold" "$(json_str "$since")" \
    "$(json_str "$reason")" "$hooks_json" > "$STATE/status.json.tmp" && mv "$STATE/status.json.tmp" "$STATE/status.json"
}
set_hold() {      # 退出码 6 一旦出现就一直生效：站长人工确认后删掉 HOLD 才恢复清理
  if [ ! -f "$HOLD" ]; then
    printf 'since=%s\nreason=%s\n' "$(TZ=Australia/Sydney date -Iseconds)" "$1" > "$HOLD"
  fi
}
TMP=$(mktemp -d "${TMPDIR:-/tmp}/qm_ledger_backup.XXXXXX")
on_exit() { local code=$?; write_state "$code" || true; rm -rf "$TMP"; }
trap on_exit EXIT
SNAP=$TMP/snap
mkdir -p "$SNAP"
log "开始：账本 $LEDGER → $DEST/$DAY（保留 $KEEP 份）；今天（悉尼）=$TODAY；测试钩子：${ACTIVE_HOOKS:-无}；rclone 配置：$RCONF"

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

only_days() { while read -r x; do if valid_day "$x"; then echo "$x"; fi; done; }
probe_chain() {   # $1 = 目录名；返回 0 = 有 chain.jsonl（内容在 $TMP/probe_$1），1 = 确认没有，2 = 读不到（第四次复核 P3-B）
  # 不只看全量列表：先 cat；cat 失败再单独列一次这个目录，列出来确实没有 chain.jsonl（或目录不存在）才算“没有”。
  local d=$1 one r=0
  if rc cat "$DEST/$d/chain.jsonl" > "$TMP/probe_$d" 2> /dev/null; then WHY=""; return 0; fi
  one=$(rc lsf --files-only "$DEST/$d" 2> /dev/null) || r=$?
  if [ $r = 3 ]; then WHY="$d 目录不存在"; return 1; fi                    # rclone：目录不存在
  [ $r = 0 ] || { WHY="读不到 $d 的 chain.jsonl，单独列这个目录也失败（rclone 退出码 $r）"; return 2; }
  if printf '%s\n' "$one" | grep -q -x -F chain.jsonl; then WHY="读不到 $d 的 chain.jsonl（单独列目录时它在）"; return 2; fi
  WHY="$d 里没有 chain.jsonl（读了一次、单独列了一次目录）"
  return 1
}
is_byte_prefix() {   # $1 = 文件；它的全部字节是不是当前链开头的那些字节（只传了一半、截在行中间也算）
  local n m
  n=$(wc -c < "$1")
  m=$(wc -c < "$SNAP/chain.jsonl")
  [ "$n" -le "$m" ] && cmp -s -n "$n" "$1" "$SNAP/chain.jsonl"
}
lines_of() { wc -l < "$1" | tr -d ' '; }

# ---- 3. 上传。
# 3a. 第一道防线（第四次复核 P3-A）：撤 OK 之前，先读当天目录里已有的 chain.jsonl（有没有 OK 都读：没有 OK 的残缺目录也可能是
#     回滚前唯一的一份）。当前链不是它的字节延续：不撤 OK、不上传，当天目录原样保留，写 HOLD，退出码 6。读不到：退出码 4。
#     往历史日期补跑（三条同时成立：DAY 早于悉尼的真实今天、当天目录里已有链、Drive 上有比 DAY 更晚的日期目录）：不覆盖
#     （覆盖之后那一天的快照就没了；补跑失败时 OK 被撤掉，下一次运行还会把它当残缺目录清掉）：退出码 2。
#     DAY 是今天或以后时不算补跑（第五次复核 P3-E）：更晚的日期目录只记一条警告，照常走第一道防线。
TARGET=$DEST/$DAY
r=0
probe_chain "$DAY" || r=$?
if [ $r = 2 ]; then
  fail 4 "$WHY；不撤 OK、没有上传，当天目录没动"
elif [ $r = 0 ]; then
  later=$(rc lsf --dirs-only "$DEST" 2> /dev/null) || fail 4 "列不出 $DEST 下的目录（补跑检查），不撤 OK、没有上传，当天目录没动"
  later=$(printf '%s\n' "$later" | sed 's|/$||' | only_days | awk -v d="$DAY" '$0 > d' | head -n 3 | tr '\n' ' ')
  if [ -n "$later" ] && [[ "$DAY" < "$TODAY" ]]; then
    fail 2 "往历史日期补跑：$DAY 早于今天 $TODAY，$TARGET 里已经有 chain.jsonl，Drive 上还有更晚的日期目录（${later% }）。不覆盖历史日期的备份：不撤 OK、没有上传。补跑只能用在还没有 chain.jsonl 的日期上"
  elif [ -n "$later" ]; then
    log "警告：Drive 上有比 $DAY 更晚的日期目录（${later% }），可能是用过未来的 --date，或者机器时钟快过。$DAY 不早于今天 $TODAY，不算补跑，照常继续"
  fi
  if ! is_byte_prefix "$TMP/probe_$DAY"; then
    why="当天目录 $DAY 里已有的 chain.jsonl（$(lines_of "$TMP/probe_$DAY") 行）不是当前链（$(lines_of "$SNAP/chain.jsonl") 行）的字节前缀；它可能是回滚前唯一的一份，也可能是一次上传损坏（sha256 对不上）留下的"
    set_hold "$why"
    fail 6 "$why。不撤 OK、没有上传，当天目录原样保留；写了 HOLD 标记 $HOLD"
  fi
  log "当天目录 $DAY 里已有的 chain.jsonl 是当前链的字节前缀，可以覆盖"
fi
# 3b. 先撤掉当天旧的 OK：同一天重跑、这次又中途失败时，目录里不能留着上一次的 OK（那样一个拼起来的目录会被当作有效备份）。
#     放在校验之后：校验没过时什么都不传，当天先前那份好备份照样有效。
set +e
rc deletefile "$TARGET/OK" 2> "$TMP/deletefile.err"
r=$?
set -e
case $r in
  0) log "同一天重跑：先撤掉当天旧的 OK 记号 $TARGET/OK" ;;
  3|4) ;;                                                    # rclone：目录或文件不存在，本来就没有 OK
  *) fail 4 "撤不掉当天旧的 OK 记号（rclone 退出码 $r：$(head -c 300 "$TMP/deletefile.err" | tr '\n' ' ')），没有上传，当天已有的备份没动" ;;
esac
rc copy "$SNAP" "$TARGET" || fail 4 "rclone copy 失败"
UPLOADED=$TARGET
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

# ---- 5. 成功记号：sha256 核对通过之后，往当天目录放一个 OK 记号（记着链的行数和 sha256）。单调性比对和清理只看有效备份：
#      带 OK、并且 OK 记的 sha256 和目录里的 chain.jsonl 相同。没有 OK 的是残缺目录（上传或核对没做完），不当作“上一份”、
#      不触发单调性 HOLD；超过 1 天的，按下面清理残缺目录的三条规则决定删不删。带 OK 却对不上的：不是有效备份，不删，写 HOLD（见下面的 ok_matches）。
printf 'sha256_ok %s chain_lines %s chain_sha256 %s\n' "$(TZ=Australia/Sydney date -Iseconds)" "$(wc -l < "$SNAP/chain.jsonl")" \
  "$(awk '$2=="chain.jsonl"{print $1}' "$TMP/local.sha256")" > "$TMP/OK"
rc copyto "$TMP/OK" "$TARGET/OK" || fail 4 "写 OK 记号失败（备份文件已经传上去并核对过，但没有记号，不会被当作有效备份）"
log "已写 OK 记号：$TARGET/OK"

# ---- 6. 单调性和 HOLD。账本只追加：一份“合法但更短”（被回滚或误替换）的链也能过 verify。
#      删任何一份旧备份之前，都要确认当前链是那一份的延续：行数不少，前面那些行逐字节相同。
#      - 拿到了完整的链、比对后确认不是延续：写 HOLD 标记（只要标记还在，以后每天照常上传，但一份有效备份都不删，
#        带 chain.jsonl 的残缺目录也不删（只清没有链的），退出码保持 6）；
#      - 读不到（网络失败、空文件）：只让当天退出码 6、不清理，不写 HOLD（第二天网络好了自动恢复）。
#      - 带 OK 的目录里链确实没有（单独再 cat、再列一次确认过）：在下面的 ok_matches 里按“对不上”处理，写 HOLD。
is_continuation() {   # $1 = 备份目录名；返回 0 = 是延续，1 = 确认不是延续，2 = 读不到
  local f="$TMP/old_$1.jsonl" n_old n_new
  rc cat "$DEST/$1/chain.jsonl" > "$f" 2> /dev/null || { WHY="读不到 $1 的 chain.jsonl"; return 2; }
  [ -s "$f" ] || { WHY="$1 的 chain.jsonl 是空文件"; return 2; }
  n_old=$(wc -l < "$f")
  n_new=$(wc -l < "$SNAP/chain.jsonl")
  [ "$n_new" -ge "$n_old" ] || { WHY="新链 $n_new 行，比 $1 的 $n_old 行短"; return 1; }
  head -n "$n_old" "$SNAP/chain.jsonl" | cmp -s - "$f" || { WHY="新链的前 $n_old 行和 $1 不一致（链头前缀变了）"; return 1; }
  WHY=""
  return 0
}
check_or_stop() {   # $1 = 备份目录名，$2 = 场合说明；不是延续或读不到时退出 6
  local r=0
  is_continuation "$1" || r=$?
  if [ $r = 1 ]; then
    set_hold "$2：$WHY"
    fail 6 "$2：$WHY；写了 HOLD 标记 $HOLD，没有清理"
  elif [ $r = 2 ]; then
    fail 6 "$2：$WHY；这次不清理，也不写 HOLD（读不到不等于不是延续，下一次能读到就自动恢复）"
  fi
}
listing=$(rc lsf --dirs-only "$DEST") || fail 5 "列不出 $DEST 下的备份"
dirs=$(printf '%s\n' "$listing" | sed 's|/$||' | only_days | sort)   # 名字不是合法日期的目录：不计数，不删
future=$(printf '%s\n' "$dirs" | awk -v t="$TODAY" '$0 > t' | head -n 3 | tr '\n' ' ')
if [ -n "$future" ]; then
  log "警告：Drive 上有比今天 $TODAY 还晚的日期目录（${future% }），可能是用过未来的 --date，或者机器时钟快过；请站长看一眼"
fi
all_files=$(rc lsf -R --files-only "$DEST") || fail 5 "列不出 $DEST 下的文件（OK 记号）"
oks=$(printf '%s\n' "$all_files" | grep -E '^[0-9]{4}-[0-9]{2}-[0-9]{2}/OK$' | cut -d/ -f1 | sort || true)
marked=$(printf '%s\n' "$dirs" | grep . | grep -x -F -f <(printf '%s\n' "$oks" | grep . || echo "__none__") || true)
partial=$(printf '%s\n' "$dirs" | grep . | grep -v -x -F -f <(printf '%s\n' "$oks" | grep . || echo "__none__") || true)

# 带 OK 的目录：OK 里记的 chain_sha256 要和目录里实际的 chain.jsonl 相同，才算有效备份（第三次复核 P3-1）。
# Drive 给的 sha256 一次列出来；没给的就下载回来算。hashsum 失败不要紧，全部走下载。
hashes=$(rc hashsum sha256 "$DEST" 2> /dev/null || true)
ok_matches() {   # $1 = 目录名；返回 0 = 对得上，1 = 确认对不上，2 = 读不到
  local d=$1 want got="" pr=0
  rc cat "$DEST/$d/OK" > "$TMP/ok_$d" 2> /dev/null || { WHY="读不到 $d 的 OK 记号"; return 2; }
  want=$(sed -n 's/.*chain_sha256 \([0-9a-f]\{64\}\)$/\1/p' "$TMP/ok_$d" | head -n 1)
  [ -n "$want" ] || { WHY="$d 的 OK 记号里没有 chain_sha256"; return 1; }
  if ! printf '%s\n' "$all_files" | grep -q -x -F "$d/chain.jsonl"; then
    # 第四次复核 P3-B：全量列表偶尔漏掉一个文件。单独再确认一次（cat，再单独列这个目录），确认真的没有才算对不上、写 HOLD
    probe_chain "$d" || pr=$?
    case $pr in
      0) log "全量列表里没有 $d/chain.jsonl，单独读到了，按读到的内容核对 OK 记号"
         got=$(sha256sum < "$TMP/probe_$d" | cut -d' ' -f1) ;;
      1) WHY="$d 有 OK 记号，但目录里没有 chain.jsonl（单独读了一次、列了一次，确认没有）"; return 1 ;;
      *) WHY="$WHY（核对 OK 记号时；全量列表里也没有它）"; return 2 ;;
    esac
  fi
  [ -n "$got" ] || got=$(printf '%s\n' "$hashes" | awk -v p="$d/chain.jsonl" 'NF >= 2 && $NF == p && $1 ~ /^[0-9a-f]{64}$/ {print $1; exit}')
  if [ -z "$got" ]; then
    rc cat "$DEST/$d/chain.jsonl" > "$TMP/okchain_$d" 2> /dev/null || { WHY="读不到 $d 的 chain.jsonl（核对 OK 记号时）"; return 2; }
    got=$(sha256sum < "$TMP/okchain_$d" | cut -d' ' -f1)
  fi
  [ "$got" = "$want" ] || { WHY="$d 的 OK 记号记的 chain.jsonl sha256 是 $want，目录里实际是 $got"; return 1; }
  WHY=""
  return 0
}
complete=""
for d in $marked; do
  r=0
  ok_matches "$d" || r=$?
  if [ $r = 0 ]; then
    complete="$complete$d"$'\n'
  elif [ $r = 1 ]; then
    log "OK 记号和目录里的 chain.jsonl 对不上：$WHY。$DEST/$d 不是有效备份：不当作上一份、不占名额，也不删（等站长看）"
    set_hold "OK 记号和目录里的 chain.jsonl 对不上：$WHY"
  else
    fail 6 "$WHY；这次不清理，也不写 HOLD（读不到不等于对不上，下一次能读到就自动恢复）"
  fi
done
complete=$(printf '%s' "$complete" | grep . || true)
cutoff=$(date -d "$DAY -1 day" +%F)
# 残缺目录（没有 OK）超过 1 天才清，而且（第四次复核 P3-A）：
#   第二道防线：只删确认没有 chain.jsonl 的，或者链是当前链字节前缀的（内容全在今天这份新备份里）；不是前缀的不删，写 HOLD；
#   第三道防线：HOLD 在时，带 chain.jsonl 的一律不删，只删确认没有链的（HOLD 说明出过事，当前链本身不能当判断依据）；
#   读不到：这次不删，退出码 6，不写 HOLD。
for d in $partial; do
  [ "$d" != "$DAY" ] || continue
  if [[ "$d" < "$cutoff" ]]; then
    r=0
    probe_chain "$d" || r=$?
    if [ $r = 2 ]; then
      fail 6 "残缺目录 $d：$WHY；这次不删它、也不清理别的，不写 HOLD（下一次能读到就自动恢复）"
    elif [ $r = 0 ] && [ -f "$HOLD" ]; then
      log "残缺目录 $DEST/$d 里有 chain.jsonl，HOLD 标记在：不删（HOLD 在时只清没有链的残缺目录）"
      continue
    elif [ $r = 0 ] && ! is_byte_prefix "$TMP/probe_$d"; then
      why="残缺目录 $d 的 chain.jsonl（$(lines_of "$TMP/probe_$d") 行）不是当前链（$(lines_of "$SNAP/chain.jsonl") 行）的字节前缀；它可能是回滚前唯一的一份，也可能是一次上传损坏（sha256 对不上）留下的"
      log "$why：不删，写 HOLD"
      set_hold "$why"
      continue
    fi
    rc purge "$DEST/$d" || fail 5 "删残缺目录 $d 失败"
    if [ $r = 1 ]; then how="没有 chain.jsonl"; else how="链是当前链的字节前缀"; fi
    log "删掉残缺目录 $DEST/$d（没有 OK 记号，早于 $cutoff，$how）"
  else
    log "残缺目录 $DEST/$d：没有 OK 记号，不当作上一份；超过 1 天后清掉"
  fi
done
prev=$(printf '%s\n' "$complete" | grep -v -x -F "$DAY" | grep . | tail -n 1 || true)
WHY=""
if [ -n "$prev" ]; then
  check_or_stop "$prev" "单调性不满足（$DAY 对上一份 $prev）"
  log "单调性通过：当前链是上一份 $prev 的延续"
fi
if [ -f "$HOLD" ]; then
  fail 6 "HOLD 标记还在（$HOLD：$(sed -n 's/^reason=//p' "$HOLD" | head -n 1)）：今天照常上传了，但一份有效备份都不删，带 chain.jsonl 的残缺目录也不删（只清没有链的）；站长确认后删掉标记才恢复清理"
fi

# ---- 7. 保留最近 KEEP 份（只数有效备份：合法日期目录、带 OK、OK 和链对得上）；每删一份之前都确认当前链是它的延续
n=$(printf '%s\n' "$complete" | grep -c . || true)
npruned=0
if [ "$n" -gt "$KEEP" ]; then
  for old in $(printf '%s\n' "$complete" | grep . | head -n $((n - KEEP))); do
    [ "$old" != "$DAY" ] || continue
    check_or_stop "$old" "旧备份 $old 不能删"
    rc purge "$DEST/$old" || fail 5 "删旧备份 $old 失败（新备份已经好了）"
    PRUNED="${PRUNED:+$PRUNED, }\"$old\""
    npruned=$((npruned + 1))
    log "删掉旧备份 $DEST/$old（当前链是它的延续）"
  done
fi
log "完成：$TARGET；现在有 $((n - npruned)) 份有效备份"
