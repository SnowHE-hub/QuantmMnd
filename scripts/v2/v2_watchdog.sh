#!/bin/bash
# scripts/v2/v2_watchdog.sh — 后台值班：电脑关机 / 睡眠 / 重启之后，把错过的任务接回来。说明见 docs/v2/watchdog.md。
#
# 用法：
#   bash scripts/v2/v2_watchdog.sh              # 值班一轮（cron 每 15 分钟一次；cron 由用户安装，本脚本不碰 crontab）
#   bash scripts/v2/v2_watchdog.sh --dry-run    # 只打印计划：不起单元、不写日志和状态文件
#   bash scripts/v2/v2_watchdog.sh --run-step v2|regime <D>   # 内部用：在瞬态单元里跑下游一步，把返回码记进值班日志
#
# 每轮按顺序看四件事，每件事写一行日志到 <日志目录>/watchdog.log（格式：时间 wd 步骤 动作 细节）：
#   动作 = ok（无事可做）/ skip（条件不满足，比如有 STOP 文件）/ hold（这一轮先不动）/ START（起了任务）/ WOULD_START（dry-run）/
#          WARN（下游非 0 退出）/ ALERT（要人看）。查问题：grep ALERT watchdog.log
#   1 prod    生产补跑：E > last_end 就用 END_OVERRIDE=E 起 cron_daily_shadow.sh（qm-wd-prod-<E>）
#   2 v2 / regime  生产下游：最新 done 的日期还没被覆盖、cron 时段已错过，就各调用一次 daily_v2.sh / regime_v4_daily.sh close
#   3 u16     U16 批跑续跑：单元不在运行、没有 STOP、还有臂能跑
#   4 lakepit lake_pit 刷新续拉：暂存在、没有 STOP、单元不在运行、正式目录不存在、生产不在运行
#
# 规则：
# - E = 最新一个已收盘、数据可用的交易日：北京时间 20:00 之前不算当天；日历 = trade_cal_sse ∪ trade_cal_sse_future（不调网络）。
#   只读 trade_cal_sse 不行：它由生产自己更新，生产断档时它也停着，E 永远追不上 last_end（2026-11-06 核实：两表重叠部分零差异）。
# - 给 cron 让路：E 就是北京今天时，等 00:30 的 cron 自己跑（到本地 00:50 为止）；本地 00:25–00:50 不起生产。
#   下游：周二至周六 cron 时段没过完之前不调用（daily_v2 到 07:45，regime close 到 10:00）。
# - 重试：同一目标同一天（按北京日期）最多起 3 次，两次之间至少隔 60 分钟；到上限只写 ALERT。u16、lakepit、下游共用这个闸门。
#   尝试记录在 <日志目录>/watchdog_state/，只追加。
# - U16 的臂：预算 / 截止 / 案例上限 / 案例池跑完 = 不重启；连续出错 = 只重启一次，第二次 ALERT；证书 / 快照 / 其它未知原因 = 不重启，ALERT；
#   收到停止请求且没有 STOP 文件（Windows 关机的 SIGTERM 也是这个原因）或没有停止原因（被杀）= 续跑。
#   t054_ext 用子集臂启动时 runner_state.json 只留这次的臂，所以不重启的臂记在 watchdog_state/u16_arm_holds.tsv，
#   臂不在 runner_state 里时按这份记录判断；两边都没有的臂不启动。
# - systemctl --user 连不上时整轮不动：连不上和“单元不在运行”分不清，宁可等下一轮。
# - 不删除任何东西（只追加、覆盖前留副本）；不改 crontab；不做任何 DeepSeek 相关的事；不关证书校验；不打印密钥。
# 暂停：touch <日志目录>/watchdog.pause（删掉恢复）。
# 只给测试用的环境变量：WD_*、QM_PROD_LOG_DIR、QM_LOCK_DIR、QM_PY。
set -u
REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
SELF=$REPO/scripts/v2/v2_watchdog.sh
export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}
export DBUS_SESSION_BUS_ADDRESS=${DBUS_SESSION_BUS_ADDRESS:-unix:path=$XDG_RUNTIME_DIR/bus}
export QM_HEAVY_LOCK=${QM_HEAVY_LOCK:-/home/lenovo/c3_scratch/heavy.lock}

PY=${QM_PY:-/home/lenovo/miniforge3/envs/qm-gpu/bin/python}
LOGD=${QM_PROD_LOG_DIR:-/home/lenovo/t030_scratch/logs/daily}
LOCK_DIR=${QM_LOCK_DIR:-/home/lenovo/t030_scratch/locks}
CAPD=${WD_CAPPED_LOG_DIR:-/home/lenovo/t030_scratch/logs/capped}
CAPPED=${WD_CAPPED:-/home/lenovo/c3_scratch/capped.sh}
DATA_ROOT=${WD_DATA_ROOT:-/home/lenovo/projects/quantmind}
V2_OUT=${WD_V2_OUT:-$DATA_ROOT/data/line_a_v2/v2}
PROD_SH=${WD_PROD_SH:-/home/lenovo/projects/qm-t035/scripts/line_a/cron_daily_shadow.sh}
PROD_LOCK=${WD_PROD_LOCK:-/tmp/qm_daily_shadow.lock}
V2_SH=${WD_V2_SH:-$REPO/scripts/v2/daily_v2.sh}
REGIME_SH=${WD_REGIME_SH:-$REPO/scripts/v2/regime_v4_daily.sh}
U16_BATCH=${WD_U16_BATCH:-$REPO/scripts/v2/t054_ext_batch.sh}
U16_UNIT=qm-u16-t054ext
U16_OUT=$V2_OUT/u16_t054
LP_DATE=${WD_LAKEPIT_DATE:-20261101}
LP_NAME=beta2-lakepit                 # capped.sh 的名字：单元 qm-beta2-lakepit，日志与 rc 在 $CAPD
LP_MEM=1800M
MAX_TRIES=${WD_MAX_TRIES:-3}          # 同一目标同一天最多起几次
RETRY_GAP_MIN=${WD_RETRY_GAP_MIN:-60} # 两次之间至少隔多少分钟
CRON_HOLD_FROM=0025                   # 本地时间：cron 00:30 前后不起生产
CRON_HOLD_TO=0050
V2_CRON_LAST=0745                     # 本地时间：周二至周六 daily_v2 最后一个 cron 时段（07:30）之后
REGIME_CRON_LAST=1000                 # 本地时间：周二至周六 regime close 最后一个 cron 时段（09:45）之后
STATE=$LOGD/watchdog_state
LOG=$LOGD/watchdog.log
PAUSE=$LOGD/watchdog.pause

DRY=0
say() {   # say <步骤> <动作> <细节>：一行日志
  local line
  line="$(date '+%F %T') wd $1 $2 ${3:-}"
  if [ "$DRY" = 1 ]; then echo "$line"; else echo "$line" >> "$LOG"; fi
}

# ---- 内部入口：单元里跑下游一步。输出接到各自原来的日志（与 cron 行相同），返回码记进值班日志
run_step() {
  local name=$1 d=$2 rc
  case "$name" in
    v2) bash "$V2_SH" >> "$LOGD/v2.log" 2>&1; rc=$?;;
    regime) bash "$REGIME_SH" close >> "$LOGD/regime_v4.log" 2>&1; rc=$?;;
    *) echo "unknown step $name" >&2; exit 2;;
  esac
  case "$rc" in
    0) say "$name" ok "finished rc=0 (done=$d)";;
    75) say "$name" ok "another instance is running (rc=75, done=$d)";;
    4) say "$name" ALERT "rc=4: 范围里有没 done 的日子被跳过（多日断档只有最后一天写 done），要人工补算，见 v2.log 与 docs/v2/daily_v2.md §生产失败日";;
    *) say "$name" WARN "finished rc=$rc (done=$d)";;
  esac
  exit "$rc"
}

case "${1:-}" in
  "") ;;
  --dry-run) DRY=1;;
  --run-step) [ $# -eq 3 ] || { echo "用法：$0 --run-step v2|regime <D>" >&2; exit 2; }; run_step "$2" "$3";;
  -h|--help) sed -n '2,33p' "$0" | sed 's/^# \{0,1\}//'; exit 0;;
  *) echo "用法：$0 [--dry-run]" >&2; exit 2;;
esac

# ---- 小工具
unit_state() { local s; s=$(systemctl --user is-active "$1" 2>/dev/null); echo "${s:-unknown}"; }
is_running() { case "$1" in active|activating|deactivating|reloading) return 0;; *) return 1;; esac; }
active_units() { systemctl --user list-units "$@" --no-legend --plain 2>/dev/null | awk '$3 ~ /^(active|activating|deactivating|reloading)$/ {print $1}'; }
# 单实例锁在不在：看有没有进程打开着锁文件（各入口脚本 exec N> 打开、整个运行期间连同子进程都持有）。
# - 不试探性地 flock：cron 和值班都在整点 / 半点启动，拿一下就可能让 cron 那边判成“已在运行”而错过这一天；
# - 不看 /proc/locks：锁是 flock(1) 取的，这个工具进程退出后 /proc/locks 不再列出（2026-11-06 实测），只有 fdinfo 还有。
lock_held() { find /proc/[0-9]*/fd -maxdepth 1 -lname "$1" -print -quit 2>/dev/null | grep -q .; }

PROD_STARTED=0; PROD_WHO=""
prod_busy() {   # 生产是否在运行：单元，或 cron 入口脚本持有的 flock（入口脚本起单元之前的几秒）
  [ "$PROD_STARTED" = 1 ] && { PROD_WHO="started this round"; return 0; }
  PROD_WHO=$(active_units 'qm-daily-*' 'qm-prod-catchup*' 'qm-wd-prod-*' | tr '\n' ' ')
  [ -n "$PROD_WHO" ] && return 0
  if lock_held "$PROD_LOCK"; then PROD_WHO="flock $PROD_LOCK"; return 0; fi
  return 1
}

start_unit() {  # start_unit <单元> <systemd-run 的其余参数...>
  local u=$1; shift
  systemctl --user reset-failed "$u" 2>/dev/null
  systemd-run --user --unit="$u" --collect -q \
    --setenv=XDG_RUNTIME_DIR="$XDG_RUNTIME_DIR" --setenv=DBUS_SESSION_BUS_ADDRESS="$DBUS_SESSION_BUS_ADDRESS" \
    --setenv=QM_HEAVY_LOCK="$QM_HEAVY_LOCK" --setenv=PATH=/usr/local/bin:/usr/bin:/bin "$@"
}

GATE_N=0
gate() {   # gate <键> <目标>：0 可以起；1 到当天上限；2 离上一次太近。设置 GATE_N = 当天已起次数
  local f=$STATE/attempts_$1.tsv last
  GATE_N=$(awk -F'\t' -v d="$TODAY_BJ" -v t="$2" '$1==d && $2==t {n++} END {print n+0}' "$f" 2>/dev/null)
  GATE_N=${GATE_N:-0}
  [ "$GATE_N" -ge "$MAX_TRIES" ] && return 1
  last=$(awk -F'\t' -v t="$2" '$2==t {e=$3} END {print e+0}' "$f" 2>/dev/null)
  [ $((EPOCH - ${last:-0})) -lt $((RETRY_GAP_MIN * 60)) ] && return 2
  return 0
}
record_try() { printf '%s\t%s\t%s\n' "$TODAY_BJ" "$2" "$EPOCH" >> "$STATE/attempts_$1.tsv"; }

# ---- 一轮的前置检查
if [ "$DRY" = 0 ]; then
  mkdir -p "$STATE" || { echo "cannot create $STATE" >&2; exit 2; }
  exec 8>>"$STATE/watchdog.lock"
  flock -n 8 || { say round skip "another round is running"; exit 0; }
fi
if [ -e "$PAUSE" ]; then say round skip "paused ($PAUSE)"; exit 0; fi
if ! systemctl --user show-environment >/dev/null 2>&1; then
  say round ALERT "systemctl --user 连不上（XDG_RUNTIME_DIR=$XDG_RUNTIME_DIR）：这一轮什么也不动"
  exit 0
fi

EPOCH=$(date +%s)
read -r TODAY_BJ HM_BJ <<< "$(TZ=Asia/Shanghai date '+%F %H%M')"
HHMM_LOCAL=$(date +%H%M)
DOW=$(date +%u)

# ---- 事实（小进程：只读日历、cron.log / status、产物文件名）
E=""; CAL_MAX=""; LATEST_DONE=""; E_DONE=0; V2_COVERED=0; REGIME_COVERED=0
FACTS=$(TODAY_BJ=$TODAY_BJ HM_BJ=$HM_BJ LOGD=$LOGD REPO=$REPO V2_OUT=$V2_OUT LAKE=$DATA_ROOT/data/lake "$PY" - 2>&1 <<'EOF'
import os, re
from pathlib import Path
import pyarrow.parquet as pq
import yaml

e = os.environ
today, hm = e["TODAY_BJ"], e["HM_BJ"]
repo, out, logd, lake = Path(e["REPO"]), Path(e["V2_OUT"]), Path(e["LOGD"]), Path(e["LAKE"])

def iso(x):
    s = str(x)[:10].replace("-", "")
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}"

days = set()
for name in ("trade_cal_sse.parquet", "trade_cal_sse_future.parquet"):      # 只含开市日；有 is_open 列时再过滤一次
    p = lake / name
    if p.exists():
        cols = pq.read_schema(p).names
        t = pq.read_table(p, columns=[c for c in ("cal_date", "is_open") if c in cols]).to_pydict()
        keep = t.get("is_open") or [1] * len(t["cal_date"])
        days |= {iso(d) for d, k in zip(t["cal_date"], keep) if int(k) == 1}
if not days:
    raise SystemExit(f"no trading calendar under {lake}")
closed = [d for d in days if d < today or (d == today and hm >= "2000")]
if not closed:
    raise SystemExit(f"calendar has no trading day on or before {today}")
print("E=" + max(closed))
print("CAL_MAX=" + max(days))

cron = (logd / "cron.log").read_text(encoding="utf-8", errors="ignore") if (logd / "cron.log").exists() else ""
done = set(re.findall(r" done (\d{4}-\d{2}-\d{2})\s*$", cron, re.M))
for st in logd.glob("[0-9]" * 8 + "/status"):
    if re.search(r"^ALL DONE", st.read_text(encoding="utf-8", errors="ignore"), re.M):
        done.add(iso(st.parent.name))
print("E_DONE=" + str(int(max(closed) in done)))
if done:
    d = max(done)
    print("LATEST_DONE=" + d)
    rule = lambda p: yaml.safe_load((repo / p).read_text(encoding="utf-8"))["rule_version"]
    pil, reg = rule("configs/v2/pillars.yaml"), rule("configs/v2/regime.yaml")
    v4 = rule("quantmind/v2/regime_v4/config.yaml")
    v2 = [out / "pillars/features" / pil / f"{d}.parquet", out / "pillars/scores" / pil / f"{d}.parquet",
          out / "regime" / reg / f"regime_{d}.parquet"]          # 与 daily_v2.sh 的“已建”同一口径
    print("V2_COVERED=" + str(int(all(p.exists() for p in v2))))
    print("REGIME_COVERED=" + str(int((out / "regime" / v4 / f"regime_v4_{d}.parquet").exists())))
EOF
)
FACTS_RC=$?
while IFS='=' read -r k v; do
  case "$k" in
    E) E=$v;; CAL_MAX) CAL_MAX=$v;; LATEST_DONE) LATEST_DONE=$v;; E_DONE) E_DONE=$v;;
    V2_COVERED) V2_COVERED=$v;; REGIME_COVERED) REGIME_COVERED=$v;;
  esac
done <<< "$FACTS"
if [ "$FACTS_RC" -ne 0 ] || [ -z "$E" ]; then
  say facts ALERT "读日历或完成标记失败，步骤 1、2 跳过：$(printf '%s' "$FACTS" | tail -1 | cut -c1-200)"
  E=""
fi
[ -n "$CAL_MAX" ] && [ "$CAL_MAX" \< "$TODAY_BJ" ] && say facts ALERT "日历只到 $CAL_MAX，没有覆盖今天 $TODAY_BJ：E 可能偏旧，要更新 trade_cal_sse_future"

# ---- 1 生产补跑
prod_cron_hold() {   # 输出让路原因；没有原因时输出空
  local t=$((10#$HHMM_LOCAL))
  if [ "$t" -ge $((10#$CRON_HOLD_FROM)) ] && [ "$t" -lt $((10#$CRON_HOLD_TO)) ]; then echo "cron window $CRON_HOLD_FROM-$CRON_HOLD_TO"
  elif [ "$E" = "$TODAY_BJ" ] && { [ "$t" -lt $((10#$CRON_HOLD_FROM)) ] || [ "$t" -ge 1200 ]; }; then echo "E is today (Beijing): cron 00:30 will run it"
  fi
}

prod_step() {
  [ -n "$E" ] || return 0
  local last hold tag rc
  last=$(cat "$LOGD/last_end" 2>/dev/null)
  if ! [[ "$last" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]]; then
    say prod ALERT "last_end 读不出日期（'$last'）：不补跑，要人看"
    return 0
  fi
  if ! [ "$E" \> "$last" ]; then say prod ok "E=$E last_end=$last"; return 0; fi
  if prod_busy; then say prod ok "E=$E last_end=$last running: $PROD_WHO"; return 0; fi
  if [ "$E_DONE" = 1 ]; then
    say prod ALERT "E=$E 已有 ALL DONE / done，但 last_end=$last 没更新：不重跑，要人看"
    return 0
  fi
  hold=$(prod_cron_hold)
  if [ -n "$hold" ]; then say prod hold "E=$E last_end=$last $hold"; return 0; fi
  gate prod "$E"; rc=$?
  if [ "$rc" = 1 ]; then say prod ALERT "E=$E 今天已试 $GATE_N 次（上限 $MAX_TRIES）：不再重试，看 cron.log 与 $E 的 status"; return 0; fi
  if [ "$rc" = 2 ]; then say prod hold "E=$E 第 $GATE_N 次之后退避中（至少隔 $RETRY_GAP_MIN 分钟）"; return 0; fi
  tag=${E//-/}
  if [ "$DRY" = 1 ]; then
    say prod WOULD_START "unit qm-wd-prod-$tag END_OVERRIDE=$E last_end=$last try $((GATE_N + 1))/$MAX_TRIES: $PROD_SH"
    PROD_STARTED=1
    return 0
  fi
  record_try prod "$E"
  if start_unit "qm-wd-prod-$tag" --setenv=END_OVERRIDE="$E" \
       -p StandardOutput=append:"$LOGD/cron.log" -p StandardError=append:"$LOGD/cron.log" /bin/bash "$PROD_SH"; then
    PROD_STARTED=1
    say prod START "unit qm-wd-prod-$tag END_OVERRIDE=$E last_end=$last try $((GATE_N + 1))/$MAX_TRIES"
  else
    say prod ALERT "systemd-run 失败：unit qm-wd-prod-$tag，try $((GATE_N + 1))/$MAX_TRIES"
  fi
}

# ---- 2 V2 下游
down_step() {  # down_step <步骤> <已覆盖 0/1> <单实例锁文件> <周二至周六的 cron 让路截止 HHMM>
  local name=$1 cov=$2 lockf=$3 until=$4 d=$LATEST_DONE unit rc t
  [ -n "$d" ] || { [ -z "$E" ] || say "$name" skip "no production done marker"; return 0; }
  if [ "$cov" = 1 ]; then say "$name" ok "covered done=$d"; return 0; fi
  unit=qm-wd-$name-${d//-/}
  if is_running "$(unit_state "$unit")"; then say "$name" ok "running: $unit"; return 0; fi
  if lock_held "$lockf"; then say "$name" ok "another instance holds $(basename "$lockf")"; return 0; fi
  if prod_busy; then say "$name" hold "done=$d not covered; production running: $PROD_WHO"; return 0; fi
  t=$((10#$HHMM_LOCAL))
  if [ "$DOW" -ge 2 ] && [ "$DOW" -le 6 ] && [ "$t" -lt $((10#$until)) ]; then
    say "$name" hold "done=$d not covered; cron slots today are not over until $until"
    return 0
  fi
  gate "$name" "$d"; rc=$?
  if [ "$rc" = 1 ]; then say "$name" ALERT "done=$d 今天已试 $GATE_N 次（上限 $MAX_TRIES）：不再重试"; return 0; fi
  if [ "$rc" = 2 ]; then say "$name" hold "done=$d 第 $GATE_N 次之后退避中（至少隔 $RETRY_GAP_MIN 分钟）"; return 0; fi
  if [ "$DRY" = 1 ]; then say "$name" WOULD_START "unit $unit done=$d try $((GATE_N + 1))/$MAX_TRIES"; return 0; fi
  record_try "$name" "$d"
  if start_unit "$unit" /bin/bash "$SELF" --run-step "$name" "$d"; then
    say "$name" START "unit $unit done=$d try $((GATE_N + 1))/$MAX_TRIES"
  else
    say "$name" ALERT "systemd-run 失败：unit $unit"
  fi
}

# ---- 3 U16 续跑
hold_arm() {  # hold_arm <臂> <类别 term|block> <原因>：只追加；与这个臂最近一条相同时不重复写
  [ "$DRY" = 1 ] && return 0
  local f=$STATE/u16_arm_holds.tsv cur
  cur=$(awk -F'\t' -v a="$1" '$1==a {l=$2 "\t" $4} END {print l}' "$f" 2>/dev/null)
  [ "$cur" = "$2	$3" ] || printf '%s\t%s\t%s\t%s\n' "$1" "$2" "$EPOCH" "$3" >> "$f"
}

u16_step() {
  local st status rows rc arms="" notes="" alerts="" arm cls why fresh="" out approval a
  st=$(unit_state "$U16_UNIT")
  if is_running "$st"; then say u16 ok "unit $st"; return 0; fi
  if [ -e "$U16_OUT/STOP" ]; then say u16 skip "STOP file: $U16_OUT/STOP"; return 0; fi
  if ! status=$(bash "$U16_BATCH" status 2>/dev/null); then say u16 ALERT "t054_ext_batch.sh status 失败"; return 0; fi
  rows=$(STATUS=$status HOLDS=$STATE/u16_arm_holds.tsv "$PY" - 2>&1 <<'EOF'
import json, os, re
from pathlib import Path

TERMINAL = ("案例数上限", "案例池跑完", "软上限", "硬预算拒绝", "到节奏截止时间")     # t054_ext.py 里的停止原因：不能重启

def classify(r):
    if r is None or r.startswith("收到停止请求"):      # 被杀没留原因，或 SIGTERM（STOP 文件已在外层排除）
        return "resume"
    if r.startswith(TERMINAL):
        return "term"
    if r.startswith("连续") and "出错" in r:
        return "error"
    return "block"                                     # 证书校验失败、lake_pit 快照不对、试跑完成、以后新增的未知原因

s = os.environ["STATUS"]
doc = json.loads(s[s.index("{"):])
if doc.get("stop_file"):
    print("STOPFILE")
    raise SystemExit(0)
state = (doc.get("runner_state") or {}).get("arms") or {}
holds = {}
p = Path(os.environ["HOLDS"])
if p.exists():
    for line in p.read_text(encoding="utf-8").splitlines():
        f = line.split("\t")
        if len(f) >= 4:
            holds[f[0]] = (f[1], f[3])
for arm in doc.get("arms") or {}:
    if arm in state:
        why = state[arm].get("stopped")
        cls = classify(why)
    elif arm in holds:                                 # 上一次用子集臂启动，runner_state 没有这个臂：用值班自己的记录
        cls, why = holds[arm]
        cls = cls if cls in ("term", "block") else "block"
    else:
        cls, why = "absent", "not in runner_state"
    print("\t".join([arm, cls, re.sub(r"\s+", " ", why or "-")[:120]]))
EOF
)
  rc=$?
  if [ "$rc" -ne 0 ]; then say u16 ALERT "解析 status 失败：$(printf '%s' "$rows" | tail -1 | cut -c1-200)"; return 0; fi
  if [ "$rows" = STOPFILE ]; then say u16 skip "stop_file in status"; return 0; fi
  while IFS=$'\t' read -r arm cls why; do
    [ -n "$arm" ] || continue
    case "$cls" in
      resume) arms+=",$arm";;
      term) hold_arm "$arm" term "$why"; notes+=" $arm=finished($why)";;
      block) hold_arm "$arm" block "$why"; alerts+=" $arm($why)";;
      absent) notes+=" $arm=absent";;
      error)
        if grep -q "^$arm	" "$STATE/u16_error_restarts.tsv" 2>/dev/null; then
          hold_arm "$arm" block "$why"; alerts+=" $arm(第二次：$why)"
        else
          arms+=",$arm"; fresh+=" $arm"; notes+=" $arm=restart-once($why)"
        fi;;
    esac
  done <<< "$rows"
  arms=${arms#,}
  [ -z "$alerts" ] || say u16 ALERT "这些臂不重启，要人看:$alerts"
  if [ -z "$arms" ]; then say u16 ok "nothing to resume:$notes"; return 0; fi
  gate u16 resume; rc=$?
  if [ "$rc" = 1 ]; then say u16 ALERT "$arms 今天已起 $GATE_N 次（上限 $MAX_TRIES）：不再重试，看 ~/t030_scratch/logs/u16/"; return 0; fi
  if [ "$rc" = 2 ]; then say u16 hold "$arms 第 $GATE_N 次之后退避中（至少隔 $RETRY_GAP_MIN 分钟）"; return 0; fi
  approval="watchdog resume $(date '+%F %T')"
  if [ "$DRY" = 1 ]; then say u16 WOULD_START "t054_ext_batch.sh full $arms \"$approval\"$notes"; return 0; fi
  record_try u16 resume
  if out=$(bash "$U16_BATCH" full "$arms" "$approval" 2>&1); then
    for a in $fresh; do printf '%s\t%s\n' "$a" "$EPOCH" >> "$STATE/u16_error_restarts.tsv"; done
    say u16 START "full $arms try $((GATE_N + 1))/$MAX_TRIES$notes"
  else
    say u16 ALERT "t054_ext_batch.sh full $arms 失败：$(printf '%s' "$out" | tail -1 | cut -c1-200)"
  fi
}

# ---- 4 lake_pit 续拉
lakepit_step() {
  local snaps=$DATA_ROOT/data/lake_pit_snapshots staging formal rcf lprc cmd stamp rc f
  staging=$snaps/.staging_$LP_DATE; formal=$snaps/$LP_DATE; rcf=$CAPD/$LP_NAME.rc
  if [ -d "$formal" ]; then say lakepit ok "published: $formal"; return 0; fi
  if ! [ -d "$staging" ]; then say lakepit skip "no staging dir $staging"; return 0; fi
  if [ -e "$staging/STOP" ]; then say lakepit skip "STOP file: $staging/STOP"; return 0; fi
  if is_running "$(unit_state "qm-$LP_NAME")"; then say lakepit ok "unit running"; return 0; fi
  if prod_busy; then say lakepit hold "production running: $PROD_WHO"; return 0; fi
  lprc=$(cat "$rcf" 2>/dev/null)
  case "$lprc" in     # 4 TLS / 证书错误，5 完整性检查不过：重拉也一样，要人看（见 docs/v2/lake_pit_refresh.md）
    4|5) say lakepit ALERT "上次 rc=$lprc（4 证书、5 完整性检查）：不自动续拉，要人看"; return 0;;
  esac
  gate lakepit "$LP_DATE"; rc=$?
  if [ "$rc" = 1 ]; then say lakepit ALERT "今天已起 $GATE_N 次（上限 $MAX_TRIES）：不再重试，看 $CAPD/$LP_NAME.log"; return 0; fi
  if [ "$rc" = 2 ]; then say lakepit hold "第 $GATE_N 次之后退避中（至少隔 $RETRY_GAP_MIN 分钟）"; return 0; fi
  stamp=$(date +%Y%m%dT%H%M%S)
  cmd="cd $REPO && PYTHONPATH=. $PY scripts/v2/refresh_lake_pit.py --data-root $DATA_ROOT --date $LP_DATE --note 'watchdog resume $stamp'"
  if [ "$DRY" = 1 ]; then say lakepit WOULD_START "capped.sh $LP_NAME $LP_MEM (last rc=${lprc:-none}) try $((GATE_N + 1))/$MAX_TRIES: $cmd"; return 0; fi
  record_try lakepit "$LP_DATE"
  # capped.sh 启动时删 .rc、覆盖 .log：先留副本
  for f in "$rcf" "$CAPD/$LP_NAME.log"; do [ -e "$f" ] && cp -p "$f" "$f.bak_$stamp"; done
  if bash "$CAPPED" "$LP_NAME" "$LP_MEM" "$cmd" >/dev/null 2>&1; then
    say lakepit START "capped.sh $LP_NAME $LP_MEM (last rc=${lprc:-none}) try $((GATE_N + 1))/$MAX_TRIES"
  else
    say lakepit ALERT "capped.sh 失败"
  fi
}

prod_step
down_step v2 "$V2_COVERED" "$LOCK_DIR/daily_v2.lock" "$V2_CRON_LAST"
down_step regime "$REGIME_COVERED" "$LOCK_DIR/regime_v4_daily_close.lock" "$REGIME_CRON_LAST"
u16_step
lakepit_step
exit 0
