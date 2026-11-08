#!/bin/bash
# 主线 A v2 每日影子运行（T-036；03_final_plan_v2 第 13 节 P1）。只读研究与影子，不发正式日报，不形成交易指令。
# 用法：bash scripts/line_a/daily_shadow.sh <END YYYY-MM-DD> <LAST_END YYYY-MM-DD>
#   END：这次数据补到的交易日；LAST_END：上一次成功运行的 END（决定补跑哪些交易日、财报触发窗口的起点）。
# 步骤（off / shadow 模式任何一步失败就停，on 模式按 rel_gate.py 的分级；状态写在 ~/t030_scratch/logs/daily/<END>/status）：
#   1 数据：行情序列 → 事件表（最近 2 个分块强制重拉，处理迟到与修订）→ 合并 → 股票基础表 → 财报三队列 → 指数补充 → F0 快照
#   2 影子数据根：价格面板 → 股票基础表合并 → qlib 前瞻目录 → 链接冻结月份 → 原样运行冻结的构建器
#   3 日任务：(LAST_END, END] 内每个交易日跑 M、F0–F5c、F9（已成功的任务键直接复用）
#   4 账本：截至 END 的前瞻账本与容量情景
#   5 影子研究（T-040）：END 当天的 F6 研究、F7 验收、F9 研究报告
#   6 正式荐股日报（T-057）：三档纸面账户的持仓与明日委托、Agent 大脑的提示（T-056）
# 巨潮公告（第 1 步里）和影子研究（第 5 步）是软步骤：失败只记录，不阻断量化部分，也不影响 ALL DONE。
# 不删除任何旧的影子数据根（保留策略需要用户批准）；每个重任务都在 MemoryMax 受限的 systemd 用户单元里由调用方运行。
set -u
END=$1; LAST=$2; TAG=${END//-/}
R=/home/lenovo/projects/quantmind; W=/home/lenovo/projects/qm-t035; FR=/home/lenovo/qm_fwd_root/$TAG
L=/home/lenovo/t030_scratch/logs/daily/$TAG; mkdir -p "$L"; S=$L/status
P=/home/lenovo/miniforge3/envs/quantmind/bin/python
G=/home/lenovo/miniforge3/envs/qm-gpu/bin/python
Q=/home/lenovo/miniforge3/envs/qlib_bakeoff/bin/python
EV=stk_limit,suspend_d,namechange,forecast,express,disclosure_date,stk_holdernumber,stk_holdertrade,repurchase,share_float,moneyflow,top_list,top_inst,block_trade,index_weight,pledge_stat
cd "$W" || exit 1
# 可靠性模式（QM_REL_MODE，缺省读 <日志目录>/reliability_mode，再缺省 shadow）：
#   off    与改动前完全相同（含重跑时覆盖步骤日志）；
#   shadow 判定和执行序列不变，只把新规则会怎么判记到 <日志目录>/rel_shadow.log，重跑时保留旧的步骤日志；
#   on     按新规则运行：
#     - 行情、价格面板、评分、账本失败才算 FAILED（理由见 rel_gate.py 的 STEP_TIERS）；lake、events 失败先在本次运行里等 10、20 分钟各再试一次
#       （重试 cron 有没有都成立；有的话它碰到 flock 直接退出）；
#     - events rc=2 时逐个接口判定：陈旧的接口继续，写 events stale 和 events_stale.json；关键接口失败才停。陈旧的接口下一次运行自动重取；
#     - 财报三队列和指数补充失败只记录，下次窗口从上次成功起（qsince）；snapshot 的 data_ready=false、day 被跳过都算失败（退出码 65）；
#     - ALL DONE 行：全部成功写 ALL DONE <时间>；有陈旧写 ALL DONE <时间> PARTIAL <明细>；V2 否决用的数据陈旧写 CORE DONE <时间> HOLD_V2 <明细>。
#       CORE DONE 不匹配 ^ALL DONE，V2 这一天不开工，线 A 的日报和账本照出；下一次干净的运行在写自己的 ALL DONE 之前把它放行（rel_gate.py release），
#       V2 下一次缺口补齐按日期顺序补上这一天；放行不了的情况见 docs/line_a/reliability.md；
#     - F6 的证据表陈旧时当天不跑研究（数据补齐后 _changed 会重新触发）；formal、ledger 失败时 30 秒后再试一次。
# 判定在 scripts/line_a/rel_gate.py。影子记录失败不影响运行（timeout + 忽略退出码）；on 模式下判定脚本失败按关键失败处理。
# 切换不用改 crontab：echo on > <日志目录>/reliability_mode（下一次运行生效）；回退写 shadow 或 off。systemd-run 不传环境变量，真实运行只看这个文件。
RD=${L%/*}; RL=$RD/rel_shadow.log; REL=$W/scripts/line_a/rel_gate.py; REL_PY=${QM_REL_PY:-$P}
REL_MODE=${QM_REL_MODE:-$(cat "$RD/reliability_mode" 2>/dev/null || echo shadow)}
case "$REL_MODE" in off|shadow|on) ;; *) REL_MODE=shadow;; esac
keep_log() {  # 重跑不覆盖失败日志：旧文件改名，带上它最后写入的时间
  [ "$REL_MODE" = off ] && return 0
  [ -s "$L/$1.log" ] || return 0
  mv -n "$L/$1.log" "$L/$1.log.$(date -r "$L/$1.log" +%Y%m%dT%H%M%S)"
}
rel_shadow() {  # 影子记录：追加一行到 rel_shadow.log，永远不影响调用方
  [ "$REL_MODE" = shadow ] || return 0
  { echo "$(date '+%F %T') $END $*"; timeout 60 "$REL_PY" "$REL" "$@"; } >> "$RL" 2>&1 || true
}
rel_ready() { grep -q '"data_ready": true' "$L/$1.log"; }
rel_scored() { ! grep -q '"skipped"' "$L/$1.log"; }
step() {  # name, command...  调用时可带 RETRY_WAITS="秒 秒"、POSTCHECK=函数（只在 on 模式生效）
  local n=$1; shift
  if grep -qE "^$n (exit 0|stale )" "$S" 2>/dev/null; then echo "$n skip (done)" >> "$S"; return 0; fi
  echo "$n start $(date '+%F %T')" >> "$S"
  keep_log "$n"
  PYTHONPATH=. WRITE_MODE=parquet_only "$@" > "$L/$n.log" 2>&1
  local rc=$?
  if [ "$REL_MODE" = on ]; then
    local w v
    for w in ${RETRY_WAITS:-}; do
      [ $rc -ne 0 ] || break
      echo "$n retry rc=$rc wait=$w $(date '+%F %T')" >> "$S"
      sleep "$w"
      PYTHONPATH=. WRITE_MODE=parquet_only "$@" >> "$L/$n.log" 2>&1
      rc=$?
    done
    [ $rc -eq 0 ] && [ -n "${POSTCHECK:-}" ] && { "$POSTCHECK" "$n" || rc=65; }
    if [ "$n" = events ] && [ $rc -eq 2 ]; then
      if v=$(timeout 120 "$REL_PY" "$REL" events --events-dir "$R/data/lake/events" --apis "$EV" --end "$END" --rc "$rc" \
             --out "$L/events_stale.json" 2>&1); then
        echo "$n stale rc=$rc $(date '+%F %T') ($v)" >> "$S"
        return 0
      fi
      echo "$n gate: $v" >> "$S"
    fi
  fi
  echo "$n exit $rc $(date '+%F %T')" >> "$S"
  if [ $rc -ne 0 ]; then
    rel_shadow step --name "$n" --rc "$rc"
    [ "$n" = events ] && rel_shadow events --events-dir "$R/data/lake/events" --apis "$EV" --end "$END" --rc "$rc"
    echo "STOP at $n" >> "$S"; exit $rc
  fi
}
soft_step() {  # 同 step，但失败只记录、继续往下走
  local n=$1; shift
  if grep -q "^$n exit 0" "$S" 2>/dev/null; then echo "$n skip (done)" >> "$S"; return 0; fi
  echo "$n start $(date '+%F %T')" >> "$S"
  keep_log "$n"
  PYTHONPATH=. WRITE_MODE=parquet_only "$@" > "$L/$n.log" 2>&1
  local rc=$? w
  if [ "$REL_MODE" = on ]; then
    for w in ${RETRY_WAITS:-}; do
      [ $rc -ne 0 ] || break
      echo "$n retry rc=$rc wait=$w $(date '+%F %T')" >> "$S"
      sleep "$w"
      PYTHONPATH=. WRITE_MODE=parquet_only "$@" >> "$L/$n.log" 2>&1
      rc=$?
    done
  fi
  echo "$n exit $rc $(date '+%F %T') (soft)" >> "$S"
}
tiered() {  # 可陈旧的数据步骤：on 模式失败只记录，其余模式同 step
  if [ "$REL_MODE" = on ]; then soft_step "$@"; else step "$@"; fi
}
CN0=$(date -d "$END -3 day" +%F)
# 本机 Agent 后端（llama-server，T-048）常驻时占约 6 GB 显存；每日运行的 ENS 打分要用显卡，开始前先让它退出
systemctl --user stop qm-llama9b 2>/dev/null && echo "stopped qm-llama9b $(date '+%F %T')" >> "$S"
# 1 数据
RETRY_WAITS="600 1200" step lake $P -u scripts/data_pipeline/update_lake_latest.py --end "$END" --data-root "$R"
RETRY_WAITS="600 1200" step events $P -u scripts/data_pipeline/download_events.py --data-root "$R" --apis $EV --start 2018-01-01 --end "$END" --refresh-recent 2
step events_cmp  $P -u scripts/data_pipeline/download_events.py --data-root "$R" --apis $EV --end "$END" --compact
step stock_basic $P -u scripts/data_pipeline/update_fundamentals_latest.py --data-root "$R" --end "$END" --stock-basic-only
# 财报三队列的窗口：触发事件或三队列本身陈旧时，从上次成功起，否则窗口外的触发永远看不到（要等约一个月的对账）。
# 全市场对账的判断单独用 SW，不跟着触发窗口前移（qsince 的说明）。
QS=$LAST; SW=$LAST; SWEEP=()
if [ "$REL_MODE" = on ]; then
  read -r QS SW < <(timeout 120 "$REL_PY" "$REL" qsince --events-dir "$R/data/lake/events" --log-dir "$RD" --end "$END" --last "$LAST" 2>/dev/null)
  [[ ${QS:-} =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] && [[ ${SW:-} =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || { QS=$LAST; SW=$LAST; }
  [ "$QS" = "$LAST" ] || echo "fin_queues window from $QS, sweep from $SW (LAST=$LAST) $(date '+%F %T')" >> "$S"
  [ "$SW" = "$QS" ] || SWEEP=(--sweep-since "$SW")
fi
tiered fin_queues $P -u scripts/data_pipeline/update_fundamentals_latest.py --data-root "$R" --end "$END" --queues-since "$QS" "${SWEEP[@]}" --workers 2
tiered index_extra $P -u scripts/data_pipeline/download_index_extra.py --data-root "$R" --end "$END"
# 巨潮公告元数据：最近 4 天强制重抓并合并（补迟到的公告）；拿巨潮下载的文件锁，最多等 30 分钟
soft_step cninfo flock -w 1800 /tmp/qm_cninfo_meta.lock $P -u scripts/data_pipeline/download_cninfo.py --data-root "$R" \
     --start "$CN0" --end "$END" --refresh-recent 4 --interval 1.5
# 卖方盈利预测（report_rc）每日增量：一个 [END − 3, END] 窗口，最多 2 次调用（2000 积分档每 24 小时 10 次；T-040）
soft_step report_rc $P -u scripts/data_pipeline/download_events.py --data-root "$R" --apis report_rc \
     --start "$CN0" --end "$END" --max-calls 2
POSTCHECK=rel_ready step snapshot $P -m quantmind.line_a.snapshot --data-root "$R" --as-of "$END"
# 2 影子数据根
step prices      $P -u scripts/data_pipeline/build_price_panels.py --end "$END" --data-root "$R"
step sb_merge    $P docs/work/evidence/T-036/merge_stock_basic_fwd.py "$R" "$TAG" "$TAG"
step qlib_dump   $Q docs/work/evidence/T-036/dump_qlib_fwd.py "$W" "$R" "$TAG"
step fwd_root    $P docs/work/evidence/T-036/make_fwd_root.py "$R" "$TAG" "$FR"
step builders    bash docs/work/evidence/T-036/run_builders_fwd.sh "$FR"
# 3 日任务（交易日历来自湖里的 trade_cal_sse）
DAYS=$($P -c "
import pandas as pd
c = pd.to_datetime(pd.read_parquet('$R/data/lake/trade_cal_sse.parquet')['cal_date'].astype(str))
print(' '.join(str(d.date()) for d in sorted(c) if pd.Timestamp('$LAST') < d <= pd.Timestamp('$END')))")
if [ "$REL_MODE" = on ]; then
  case " $DAYS " in
    *" $END "*) ;;
    *) echo "days exit 66 $(date '+%F %T') (trading days have no $END: '$DAYS')" >> "$S"; echo "STOP at days" >> "$S"; exit 66;;
  esac
fi
for d in $DAYS; do
  POSTCHECK=rel_scored step "day_$d" $G -u -m quantmind.line_a.pipeline day --as-of "$d" --data-root "$R" --model-root "$FR/main" \
       --bundle20 "$R/data/gpu_v1/forward_models/20d_fold18" --bundle63 "$R/data/gpu_v1/forward_models/63d_fold8"
done
# 4 账本
step books $G -u -m quantmind.line_a.pipeline books --as-of "$END" --data-root "$R" --model-root "$FR/main" \
     --prices "$R/data/raw/alpha_prices_panel_v6_$TAG.parquet"
REL_KIND=all; REL_SKIP=0; REL_DETAIL=
if [ "$REL_MODE" = on ]; then
  REL_KIND=; REL_SKIP=
  IFS=$'\t' read -r REL_KIND REL_SKIP REL_DETAIL < <(timeout 60 "$REL_PY" "$REL" core --status "$S" --stale-json "$L/events_stale.json" 2>/dev/null)
  # 判定脚本失败：宁可 V2 这一天不开工，也不把没核查的数据交出去
  [ -n "$REL_KIND" ] || { REL_KIND=hold; REL_SKIP=1; REL_DETAIL=gate-error; }
fi
# 放行在写 ALL DONE 之前：V2 看到 END 的 ALL DONE 就会开工，HELD 的日子必须已经是 done，否则被跳过后不再提起。
# 放行失败时 END 也不能写 ALL DONE，一起暂缓，下一次干净运行一起放行（CORE DONE 的日子都在 held_days 里）。
if [ "$REL_MODE" = on ] && [ "$REL_KIND" != hold ]; then
  if ! timeout 60 "$REL_PY" "$REL" release --log-dir "$RD" --end "$END" --cn0 "$CN0" >> "$S" 2>&1; then
    REL_KIND=hold; REL_DETAIL="release-failed $REL_DETAIL"
  fi
fi
case "$REL_KIND" in
  hold) echo "CORE DONE $(date '+%F %T') HOLD_V2 $REL_DETAIL" >> "$S";;
  partial) echo "ALL DONE $(date '+%F %T') PARTIAL $REL_DETAIL" >> "$S";;
  *) echo "ALL DONE $(date '+%F %T')" >> "$S";;
esac
# 5 影子研究 + 6 正式荐股日报（用户 2026-10-24 批准）。研究和日报里的 Agent 大脑都要用 DeepSeek，
# 校园网会解密 HTTPS、证书校验失败。用户 2026-11-02 决定：只查一次网络，不通就跳过研究和大脑，
# 正式日报（不含大脑部分）和账本照常按时出；不再最多等 8 小时拖住后面的步骤。
CM=/home/lenovo/t030_scratch/research_claude.json; CLAUDE_RESEARCH=0; CLAUDE_BRAIN=0
if curl -s -o /dev/null --max-time 20 https://api.deepseek.com/; then
  if [ "$REL_SKIP" = 1 ]; then
    echo "research skipped: F6 evidence stale ($REL_DETAIL) $(date '+%F %T')" >> "$S"
  else
    soft_step research $G -u -m quantmind.line_a.pipeline research --as-of "$END" --data-root "$R"
  fi
  RETRY_WAITS=30 soft_step formal $G -u -m quantmind.line_a.formal --as-of "$END" --data-root "$R" --with-brain
else
  echo "research skipped: DeepSeek unreachable (TLS/network) $(date '+%F %T')" >> "$S"
  RETRY_WAITS=30 soft_step formal $G -u -m quantmind.line_a.formal --as-of "$END" --data-root "$R"
  # U23（临时，到 2026-11-30）：DeepSeek 不通且标记文件存在时，账本之后跑 Claude 研究，见 docs/line_a/U23_claude_research.md
  [ -f "$CM" ] && CLAUDE_RESEARCH=1
  grep -Eq '"brain"[[:space:]]*:[[:space:]]*true' "$CM" 2>/dev/null && CLAUDE_BRAIN=1
  [ "$REL_SKIP" = 1 ] && CLAUDE_RESEARCH=0
fi
# 7 模拟账户账本（正式三档 + L9 影子账本，给前端；T-052 的账户是固定历史，不每天重跑）
RETRY_WAITS=30 soft_step ledger $G -u -m quantmind.line_a.ledger build --formal --shadow --as-of "$END"
# 8 Claude 临时研究（U23）：放在最后，失败、超时、超预算都不影响上面的步骤；ALL DONE 已经写过，当天不会记成 FAILED
if [ "$CLAUDE_RESEARCH" = 1 ]; then
  soft_step research_claude timeout -k 60 3300 $G -u -m quantmind.line_a.claude_research --as-of "$END" --data-root "$R" --marker "$CM"
fi
# 9 Claude 临时大脑：标记文件写了 brain: true 才运行（字段的校验在 claude_brain.py）；放在研究之后读当天研究，输出在 Claude 根，日报看不到
if [ "$CLAUDE_BRAIN" = 1 ]; then
  soft_step brain_claude timeout -k 60 1200 $G -u -m quantmind.line_a.claude_brain --as-of "$END" --data-root "$R" --marker "$CM"
fi
