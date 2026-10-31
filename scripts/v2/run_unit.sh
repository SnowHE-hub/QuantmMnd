#!/bin/bash
# V2 受限单元运行器（仓库内、自包含）：把一条命令放进 systemd 用户单元（MemoryMax、不用交换）里跑，等它结束并如实返回退出码。
# 说明见 docs/v2/daily_v2.md §运行器。
#
# 用法：
#   bash scripts/v2/run_unit.sh [选项] <名字> -- <命令...>        # 单元名 qm-<名字>；日志 <日志目录>/<名字>.{log,rc,result}
# 选项（括号里是环境变量与缺省值）：
#   --mem 4G               MemoryMax（QM_UNIT_MEM，4G）
#   --need-mb N            开跑前要求的 MemAvailable（MB）（QM_UNIT_NEED_MB，缺省 = 上限 − QM_UNIT_NEED_MARGIN_MB(600)，最少 256；4G → 3496）
#   --mem-wait-sec N       可用内存不够时最多排队等多久（QM_MEM_WAIT_SEC，3600）；等内存期间**不占**全局锁
#   --lock-wait-sec N      全局重任务锁最多等多久（QM_LOCK_WAIT_SEC，3600）
#   --timeout-sec N        单元最长运行时间，超时就停掉单元（QM_UNIT_TIMEOUT_SEC，3600）
#   --cwd DIR              单元的工作目录（当前目录）
#   --no-lock              不拿全局重任务锁（只给测试 / 极小任务用）
# 其它环境变量：QM_HEAVY_LOCK（全局锁文件，/home/lenovo/t030_scratch/locks/heavy.lock）、QM_UNIT_LOG_DIR（/home/lenovo/t030_scratch/logs/capped）、
#   QM_UNIT_POLL_SEC（轮询间隔，5）、QM_MEM_POLL_SEC（等内存的间隔，30）、QM_MEMINFO（/proc/meminfo）、
#   QM_SYSTEMCTL / QM_SYSTEMD_RUN（systemctl / systemd-run，测试时换成假的）。
#   XDG_RUNTIME_DIR / DBUS_SESSION_BUS_ADDRESS 没设时按当前用户补上（cron 环境里没有它们，systemd-run --user 会连不上总线）。
#
# 流程：拿全局锁（flock，串行所有重任务）→ 看 MemAvailable ≥ 需求（不够：放锁、等 30 s、重新拿锁再看）→ reset-failed → systemd-run 起单元
#       → 轮询 systemctl --user is-active（有总超时）→ 按单元 Result 与 rc 文件给出退出码。
# 退出码：单元里命令的 rc（0、1、3 …）；
#   137 被 OOM 杀掉（Result=oom-kill；输出里写明 OOM 与 MemoryMax）；
#   120 等全局锁超时；121 等内存超时（写明 MemAvailable 与需求）；124 运行超时（单元已停掉）；
#   125 单元起不来（systemd-run 失败，例如连不上用户总线；立刻失败，不等待）；
#   128 单元结束了但没写 rc（写明 Result），或与 systemd 用户管理器失联；130 运行器被信号中断（单元已停掉）；2 用法错误。
# 每次结束都写 <日志目录>/<名字>.result（key=value：rc、reason、result、peak_sampled_mb、mem、log）。
set -u

MEM=${QM_UNIT_MEM:-4G}
NEED_MB=${QM_UNIT_NEED_MB:-}
NEED_MARGIN=${QM_UNIT_NEED_MARGIN_MB:-600}
MEM_WAIT=${QM_MEM_WAIT_SEC:-3600}
LOCK_WAIT=${QM_LOCK_WAIT_SEC:-3600}
TIMEOUT=${QM_UNIT_TIMEOUT_SEC:-3600}
POLL=${QM_UNIT_POLL_SEC:-5}
MEM_POLL=${QM_MEM_POLL_SEC:-30}
LOGDIR=${QM_UNIT_LOG_DIR:-/home/lenovo/t030_scratch/logs/capped}
LOCK=${QM_HEAVY_LOCK:-/home/lenovo/t030_scratch/locks/heavy.lock}
MEMINFO=${QM_MEMINFO:-/proc/meminfo}
SYSTEMCTL=${QM_SYSTEMCTL:-systemctl}
SYSTEMD_RUN=${QM_SYSTEMD_RUN:-systemd-run}
CWD=$PWD
NO_LOCK=0
NAME=""

usage() { sed -n '2,26p' "$0" | sed 's/^# \{0,1\}//'; }
die_usage() { echo "run_unit: $*" >&2; exit 2; }
is_uint() { case "$1" in ''|*[!0-9]*) return 1;; *) return 0;; esac; }

while [ $# -gt 0 ]; do
  case "$1" in
    --mem) MEM=${2:-}; shift 2 || die_usage "--mem needs a value";;
    --need-mb) NEED_MB=${2:-}; shift 2 || die_usage "--need-mb needs a value";;
    --mem-wait-sec) MEM_WAIT=${2:-}; shift 2 || die_usage "--mem-wait-sec needs a value";;
    --lock-wait-sec) LOCK_WAIT=${2:-}; shift 2 || die_usage "--lock-wait-sec needs a value";;
    --timeout-sec) TIMEOUT=${2:-}; shift 2 || die_usage "--timeout-sec needs a value";;
    --cwd) CWD=${2:-}; shift 2 || die_usage "--cwd needs a value";;
    --no-lock) NO_LOCK=1; shift;;
    -h|--help) usage; exit 0;;
    --) shift; break;;
    -*) die_usage "unknown option $1";;
    *) [ -z "$NAME" ] || die_usage "unexpected argument $1 (command must follow --)"; NAME=$1; shift;;
  esac
done
[ -n "$NAME" ] || die_usage "missing <name>"
[ $# -gt 0 ] || die_usage "missing command after --"
case "$NAME" in *[!A-Za-z0-9._-]*) die_usage "bad name '$NAME' (allowed: letters, digits, . _ -)";; esac

mem_to_mb() {   # 4G → 4096，1200M → 1200
  local v=$1 n u
  n=${v%[KkMmGg]}; u=${v#"$n"}
  is_uint "$n" || return 1
  case "$u" in G|g) echo $((n * 1024));; M|m) echo "$n";; K|k) echo $((n / 1024));; *) return 1;; esac
}
MEM_MB=$(mem_to_mb "$MEM") || die_usage "bad --mem '$MEM' (use e.g. 4G or 1200M)"
if [ -z "$NEED_MB" ]; then   # 缺省门槛 = 上限 − 余量（实测峰值低于上限；不是"上限 + 余量"，否则 6 GB 机器上 4G 任务常年等不到）
  is_uint "$NEED_MARGIN" || die_usage "QM_UNIT_NEED_MARGIN_MB must be a non-negative integer"
  NEED_MB=$(( MEM_MB > NEED_MARGIN + 256 ? MEM_MB - NEED_MARGIN : 256 ))
fi
for v in NEED_MB MEM_WAIT LOCK_WAIT TIMEOUT; do is_uint "${!v}" || die_usage "$v must be a non-negative integer (got '${!v}')"; done
CWD=$(cd "$CWD" 2>/dev/null && pwd) || die_usage "--cwd is not a directory"

export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}
export DBUS_SESSION_BUS_ADDRESS=${DBUS_SESSION_BUS_ADDRESS:-unix:path=$XDG_RUNTIME_DIR/bus}

UNIT=qm-$NAME
mkdir -p "$LOGDIR"
BASE=$LOGDIR/$NAME
PEAK=0
STARTED=0
RES=""

say() { echo "$(date '+%F %T') run_unit[$NAME] $*"; }
sc() { timeout 30 "$SYSTEMCTL" --user "$@"; }

finish() {   # finish <rc> <reason>
  local rc=$1 reason=$2
  trap - TERM INT HUP
  {
    echo "rc=$rc"
    echo "reason=$reason"
    echo "result=${RES:-}"
    echo "unit=$UNIT"
    echo "mem=$MEM"
    echo "need_mb=$NEED_MB"
    echo "peak_sampled_mb=$PEAK"
    echo "log=$BASE.log"
    echo "finished_at=$(date '+%F %T')"
  } > "$BASE.result"
  say "end rc=$rc reason=$reason log=$BASE.log"
  exit "$rc"
}

on_signal() {
  if [ "$STARTED" = 1 ]; then sc stop "$UNIT" >/dev/null 2>&1; finish 130 "runner interrupted by signal; unit $UNIT stopped"; fi
  finish 130 "runner interrupted by signal before the unit started"
}
trap on_signal TERM INT HUP

# 1)+2) 全局重任务锁（所有占内存的任务串行）与可用内存：拿到锁后看 MemAvailable；不够就**先放锁**再等，
#       不拿着锁等内存（否则一个等不到内存的任务会堵死后面所有任务）。锁、内存两种等待各有总上限。
if [ "$NO_LOCK" = 0 ]; then
  mkdir -p "$(dirname "$LOCK")" || finish 120 "cannot create lock directory for $LOCK"
  exec 9>>"$LOCK" || finish 120 "cannot open lock file $LOCK"
fi
LW=0; MW=0
while :; do
  if [ "$NO_LOCK" = 0 ]; then
    say "waiting for heavy lock $LOCK (waited ${LW}s of ${LOCK_WAIT}s)"
    t1=$(date +%s)
    flock -w "$(( LOCK_WAIT - LW ))" 9 || finish 120 "heavy lock $LOCK still held by another job after $(( LW + $(date +%s) - t1 ))s (max ${LOCK_WAIT}s)"
    LW=$(( LW + $(date +%s) - t1 ))
  fi
  AV=$(awk '/^MemAvailable:/{print int($2/1024); exit}' "$MEMINFO" 2>/dev/null)
  is_uint "$AV" || finish 121 "cannot read MemAvailable from $MEMINFO"
  [ "$AV" -ge "$NEED_MB" ] && break
  [ "$MW" -ge "$MEM_WAIT" ] && finish 121 "not enough memory: MemAvailable ${AV}MB < need ${NEED_MB}MB after waiting ${MW}s (max ${MEM_WAIT}s)"
  [ "$NO_LOCK" = 0 ] && flock -u 9
  say "waiting for memory: MemAvailable ${AV}MB < need ${NEED_MB}MB (waited ${MW}s of ${MEM_WAIT}s; heavy lock released while waiting)"
  t2=$(date +%s); sleep "$MEM_POLL"; MW=$(( MW + $(date +%s) - t2 ))
done
say "MemAvailable ${AV}MB >= need ${NEED_MB}MB; starting $UNIT (MemoryMax=$MEM, timeout ${TIMEOUT}s)"

# 3) 起单元：先 reset-failed（同名的失败单元会让 systemd-run 拒绝），已在运行就失败
sc reset-failed "$UNIT" >/dev/null 2>&1
ST=$(sc is-active "$UNIT" 2>/dev/null)
case "$ST" in active|activating|deactivating|reloading|refreshing) finish 125 "unit $UNIT is already $ST (another run with the same name?)";; esac
rm -f "$BASE.rc" "$BASE.log"
# 单元里：命令输出写日志；结束后把命令的退出码写 .rc（被 OOM 连同外壳一起杀掉时 .rc 不会出现，由 Result 判定）
ERR=$("$SYSTEMD_RUN" --user --unit="$UNIT" --quiet \
      --property=MemoryMax="$MEM" --property=MemorySwapMax=0 --property=OOMScoreAdjust=800 \
      --working-directory="$CWD" \
      /bin/bash -c '"$@" > "$0.log" 2>&1; echo $? > "$0.rc.tmp" && mv -f "$0.rc.tmp" "$0.rc"' "$BASE" "$@" 2>&1 9>&-)
SRC=$?
if [ "$SRC" -ne 0 ]; then
  finish 125 "unit $UNIT did not start: systemd-run rc=$SRC: $(echo "$ERR" | tr '\n' ' ' | cut -c1-400)"
fi
STARTED=1

# 4) 轮询 is-active，有总超时；顺带采样 MemoryCurrent 记峰值
t0=$(date +%s)
BUSERR=0
while :; do
  ST=$(sc is-active "$UNIT" 2>/dev/null)
  case "$ST" in
    active|activating|deactivating|reloading|refreshing) BUSERR=0;;
    inactive|failed) break;;
    *) BUSERR=$((BUSERR + 1))
       [ "$BUSERR" -ge 12 ] && finish 128 "lost contact with the systemd user manager (is-active gave '${ST}' 12 times in a row); unit $UNIT may still be running";;
  esac
  CUR=$(sc show "$UNIT" -p MemoryCurrent --value 2>/dev/null)
  if is_uint "$CUR" && [ ${#CUR} -le 15 ]; then M=$((CUR / 1048576)); [ "$M" -gt "$PEAK" ] && PEAK=$M; fi
  E=$(( $(date +%s) - t0 ))
  if [ "$E" -ge "$TIMEOUT" ]; then
    sc stop "$UNIT" >/dev/null 2>&1
    finish 124 "timeout: unit $UNIT still running after ${E}s (max ${TIMEOUT}s); unit stopped"
  fi
  sleep "$POLL"
done

# 5) 结果：OOM 优先（.rc 可能没写，也可能写了 137）；其次 rc 文件；都没有就按 Result 报 128
RES=$(sc show "$UNIT" -p Result --value 2>/dev/null)
RCF=""
[ -f "$BASE.rc" ] && RCF=$(tr -dc '0-9' < "$BASE.rc")
sc reset-failed "$UNIT" >/dev/null 2>&1   # 结果已记在 .result 里，不留 failed 单元
if [ "$RES" = "oom-kill" ]; then
  finish 137 "OOM: unit $UNIT was killed by the kernel OOM killer (cgroup MemoryMax=$MEM reached; sampled peak ${PEAK}MB); raise --mem or split the job"
fi
if is_uint "$RCF"; then
  [ "$RCF" = 137 ] && finish 137 "killed by SIGKILL (rc 137; Result=${RES:-unknown}; possibly OOM, see journalctl --user -u $UNIT)"
  finish "$RCF" "command exited rc=$RCF (Result=${RES:-unknown})"
fi
finish 128 "unit $UNIT ended without writing rc (Result=${RES:-unknown})"
