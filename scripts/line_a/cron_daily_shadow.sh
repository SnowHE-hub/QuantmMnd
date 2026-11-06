#!/bin/bash
# 主线 A v2 每日影子运行的 cron 入口（用户 2026-10-21 批准：每天 00:30 悉尼时间运行；影子数据根只保留最近 3 个）。
# - END = 北京时间的今天（00:30 悉尼 = 前一日 21:30 北京，当天行情已经入库）；不是交易日就只记录、不运行；
#   时区约束：END 由启动时刻决定。悉尼夏令时 AEDT = UTC+11，冬令时 AEST = UTC+10，北京 = UTC+8，所以北京零点 = AEDT 03:00 = AEST 02:00。
#   不带 END_OVERRIDE 的启动（包括可能装上的 30 1 * * * 重试）必须早于北京零点，否则 END 会变成下一个北京日期（当天还没收盘）。
#   01:30 在两种时令下都早于北京零点。重试行有没有都成立：没有时失败的日子由下一次 00:30 的 (LAST, END] 补上。
#   on 模式下 END = 北京时间减 20 小时的日期（北京 20:00 之前不算当天，与 v2_watchdog 的 E 同一口径）：
#   再晚的重试也只会算回上一个日期，不会错推；00:30、01:30 的结果和原来相同（AEDT 21:30 / 22:30、AEST 22:30 / 23:30 北京）。
#   重试时 LAST 不变（last_end 只在 ALL DONE / CORE DONE 之后前进），所以 status 里已成功的步骤跳过，从停的那一步续跑；END 不大于 LAST 就直接退出。
# - LAST = 上一次 ALL DONE 的 END（~/t030_scratch/logs/daily/last_end）；
# - 整个流程在一个 MemoryMax=6G 的 systemd 用户单元里运行；flock 防止重叠；
# - ALL DONE（on 模式还有 CORE DONE）之后更新 last_end，并按保留策略删除最旧的影子数据根（~/qm_fwd_root/<日期>，可由数据湖与冻结脚本重新生成）。
#   价格面板、qlib 前瞻目录、事件表等数据产品不在删除范围内。
set -u
W=/home/lenovo/projects/qm-t035
D=/home/lenovo/t030_scratch/logs/daily; mkdir -p $D
P=/home/lenovo/miniforge3/envs/quantmind/bin/python
KEEP=3
REL=$W/scripts/line_a/rel_gate.py; REL_PY=${QM_REL_PY:-$P}; RL=$D/rel_shadow.log    # 可靠性模式的说明见 daily_shadow.sh
REL_MODE=${QM_REL_MODE:-$(cat "$D/reliability_mode" 2>/dev/null || echo shadow)}
case "$REL_MODE" in off|shadow|on) ;; *) REL_MODE=shadow;; esac
rel_shadow() {  # 只记录，永远不影响运行
  [ "$REL_MODE" = shadow ] || return 0
  { echo "$(date '+%F %T') $END $*"; timeout 60 "$REL_PY" "$REL" "$@"; } >> "$RL" 2>&1 || true
}
unit_state() {  # qm-daily-<TAG> 的状态：running / ended / unknown。总线断开时 is-active 没有输出，等 2 分钟还没答案就是 unknown
  local st i
  for i in 1 2 3 4 5 6; do
    st=$(timeout 30 systemctl --user is-active "qm-daily-$TAG" 2>/dev/null)
    case "$st" in
      active|activating|deactivating|reloading) echo running; return;;
      inactive|failed) echo ended; return;;
    esac
    sleep 20
  done
  echo unknown
}
state_unknown() {  # 不知道单元是否还活着：不写 FAILED，下一次运行再判定
  echo "$(date '+%F %T') UNKNOWN $END unit state not available ($1); next run decides" >> $D/cron.log
  echo "$END unknown unit state ($1)" > $D/freshness.tmp && mv $D/freshness.tmp $D/freshness
  exit 0
}
exec 9> /tmp/qm_daily_shadow.lock
flock -n 9 || { echo "$(date '+%F %T') already running" >> $D/cron.log; exit 0; }
END=${END_OVERRIDE:-$(TZ=Asia/Shanghai date +%F)}   # END_OVERRIDE：手动补跑某一天（例如被 OOM 杀掉之后）
[ "$REL_MODE" = on ] && END=${END_OVERRIDE:-$(TZ=Asia/Shanghai date -d "@$(( ${QM_REL_NOW:-$(date +%s)} - 72000 ))" +%F)}
LAST=$(cat $D/last_end 2>/dev/null || echo 2026-10-20)
if [ "$REL_MODE" = on ] && { [ ! -s $D/last_end ] || ! [[ $LAST =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]]; }; then
  echo "$(date '+%F %T') last_end unreadable ('$LAST'): not running, needs a person" >> $D/cron.log     # 错的 LAST 会让日任务范围和财报窗口都错
  exit 1
fi
if [ "$REL_MODE" = shadow ] && [ -z "${END_OVERRIDE:-}" ]; then
  # 新规则：北京时间 20:00 之前不算当天（与 v2_watchdog 的 E 同一口径），晚启动的重试不会把 END 推到还没收盘的日子
  NEW_END=$(TZ=Asia/Shanghai date -d "@$(( $(date +%s) - 72000 ))" +%F)
  [ "$NEW_END" = "$END" ] || echo "$(date '+%F %T') $END would_use_end=$NEW_END" >> "$RL"
fi
cd $W || exit 1
OPEN=$(PYTHONPATH=. $P - <<PY 2>>$D/cron.log
import sys
sys.path.insert(0, ".")
import scripts.backfill_tushare as bf
bf.REPO_ROOT = "/home/lenovo/projects/quantmind"
bf._load_token_into_env()
from quantmind.data import tushare_provider as tp
try:
    from loguru import logger as _lg
    _lg.remove()
except Exception:
    pass
d = "$END".replace("-", "")
df = tp._call("trade_cal", exchange="SSE", start_date=d, end_date=d)
print(int(df["is_open"].iloc[0]) if df is not None and len(df) else -1)
PY
)
if [ "$REL_MODE" = on ] && [ "$OPEN" != 0 ] && [ "$OPEN" != 1 ]; then
  # 交易日历接口没答案：baseline 会把这一天当非交易日静默跳过。退回本地的未来日历（只读，不调接口）
  OPEN=$($P -c "
import pandas as pd
c = pd.read_parquet('/home/lenovo/projects/quantmind/data/lake/trade_cal_sse_future.parquet')
if 'is_open' in c:
    c = c[c['is_open'].astype(int) == 1]
print(int(pd.Timestamp('$END') in set(pd.to_datetime(c['cal_date'].astype(str)))))" 2>>$D/cron.log)
  echo "$(date '+%F %T') trade_cal call gave no answer; local calendar says open=$OPEN" >> $D/cron.log
fi
echo "$(date '+%F %T') END=$END LAST=$LAST open=$OPEN" >> $D/cron.log
[ "$OPEN" = "1" ] || exit 0
[ "$END" \> "$LAST" ] || exit 0
TAG=${END//-/}
# cron 环境里没有用户会话的总线变量：补上；用户管理器不在时退回直接运行（WSL 总内存已限 8 GB）
export XDG_RUNTIME_DIR=/run/user/$(id -u)
export DBUS_SESSION_BUS_ADDRESS=unix:path=$XDG_RUNTIME_DIR/bus
if [ -S "$XDG_RUNTIME_DIR/bus" ]; then
  if [ "$REL_MODE" = on ]; then
    case "$(unit_state)" in
      running) echo "$(date '+%F %T') qm-daily-$TAG still running: nothing to do" >> $D/cron.log; exit 0;;
      unknown) state_unknown "before start";;
    esac
  fi
  systemctl --user reset-failed "qm-daily-$TAG" 2>/dev/null
  # DAILY_MEM / DAILY_SWAP（2026-10-22）：WSL 从 12 GB 改成 8 GB 之后，价格面板和冻结构建器装不下；
  # WSL 有 8 GB 交换（D:\WSL\swap.vhdx），允许本任务用到 6 GB 交换，宁可慢也不被杀
  systemd-run --user --wait --collect --unit="qm-daily-$TAG" -q -p MemoryMax=${DAILY_MEM:-7G} -p MemorySwapMax=${DAILY_SWAP:-6G} \
    --working-directory=$W /bin/bash $W/scripts/line_a/daily_shadow.sh "$END" "$LAST" >> $D/cron.log 2>&1
  if [ "$REL_MODE" = on ]; then
    # --wait 的连接可能先断（10-26、10-27）。单元还活着时等它结束再判定，这段时间一直占着 flock，重试会直接退出
    UNIT=$(unit_state)
    while [ "$UNIT" = running ]; do sleep 60; UNIT=$(unit_state); done
    [ "$UNIT" = unknown ] && ! grep -qE '^(ALL|CORE) DONE' "$D/$TAG/status" 2>/dev/null && state_unknown "after systemd-run"
  fi
else
  echo "$(date '+%F %T') no user bus; running without cgroup cap" >> $D/cron.log
  nice -n 5 /bin/bash $W/scripts/line_a/daily_shadow.sh "$END" "$LAST" >> $D/cron.log 2>&1
fi
DONE_RE='^ALL DONE'; [ "$REL_MODE" = on ] && DONE_RE='^(ALL|CORE) DONE'
if grep -qE "$DONE_RE" "$D/$TAG/status" 2>/dev/null; then
  if [ "$REL_MODE" = on ]; then echo "$END" > $D/last_end.tmp && mv $D/last_end.tmp $D/last_end; else
  echo "$END" > $D/last_end
  fi
  ls -d /home/lenovo/qm_fwd_root/2[0-9]* 2>/dev/null | sort | head -n -$KEEP | while read -r old; do
    echo "$(date '+%F %T') retention: remove $old" >> $D/cron.log
    rm -rf -- "$old"
  done
  if [ "$REL_MODE" = on ] && ! grep -q "^ALL DONE" "$D/$TAG/status"; then
    echo "$(date '+%F %T') HELD $END (line A finished; V2 waits, see status)" >> $D/cron.log       # 不能写成 " done <日期>"：V2 按它开工
  else
    echo "$(date '+%F %T') done $END" >> $D/cron.log
  fi
else
  echo "$(date '+%F %T') FAILED $END (see $D/$TAG/status)" >> $D/cron.log
fi
rel_shadow result --dry --status "$D/$TAG/status" --end "$END" --log-dir "$D"
if [ "$REL_MODE" = on ]; then
  # 最后才判定：单元可能死在 ALL DONE 之后的尾部步骤（10-27），只有这里看得到。STALE 这一行在 done 之后，v2_health 的"最近一行"就是它。
  # 这一行不能含 FAILED、Traceback（v2_health 按它们报错），也不能以 " done <日期>" 结尾。
  IFS=$'\t' read -r KIND DETAIL < <(timeout 60 "$REL_PY" "$REL" result --status "$D/$TAG/status" --end "$END" --log-dir "$D" \
                                     --stale-json "$D/$TAG/events_stale.json" 2>/dev/null)
  echo "RESULT ${KIND:-unknown} ${DETAIL:-} $(date '+%F %T')" >> "$D/$TAG/status"
  case "${KIND:-}" in
    partial|core_only) echo "$(date '+%F %T') STALE $END $KIND ${DETAIL:-}" >> $D/cron.log;;
  esac
fi
