#!/bin/bash
# V2 每日增量软步骤（D3a）：pillars-v4 特征 / 评分 + regime-v3 延长 + 当日清单。说明见 docs/v2/daily_v2.md。
# 用法：
#   bash scripts/v2/daily_v2.sh                       # D = 生产日运行最近一次 "done" 的日期（cron.log）
#   bash scripts/v2/daily_v2.sh --as-of 2026-10-26 [--wait-minutes 120]
#   bash scripts/v2/daily_v2.sh --from 2026-10-26 --to 2026-10-30     # 按顺序补跑
# 规则：生产日运行没完成就等（--wait-minutes）或退出（rc 3）；不读写生产目录；在 capped.sh 的 3G 单元里跑（CPU）；
# 单元名带时间戳，日志不同名覆盖；任一步失败只记录（清单 data/line_a_v2/v2/daily/<D>/manifest_*.json）并以非 0 退出。
set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
PY=/home/lenovo/miniforge3/envs/qm-gpu/bin/python
LOG=/home/lenovo/t030_scratch/logs/daily/cron.log
ARGS=("$@")
if [ ${#ARGS[@]} -eq 0 ]; then
  D=$(grep -oE ' done [0-9]{4}-[0-9]{2}-[0-9]{2}$' "$LOG" 2>/dev/null | tail -1 | awk '{print $2}')
  [ -n "$D" ] || { echo "no 'done <date>' in $LOG; nothing to do"; exit 3; }
  ARGS=(--as-of "$D")
fi
U="alpha-daily-v2-$(date +%Y%m%dT%H%M%S)"
L=/home/lenovo/t030_scratch/logs/capped/$U
CMD="cd $REPO && PYTHONPATH=. CUDA_VISIBLE_DEVICES= PYTHONUNBUFFERED=1 PYTHONWARNINGS=ignore::FutureWarning TRANSFORMERS_VERBOSITY=error $PY -u -m quantmind.v2.pillars.daily ${ARGS[*]}"
bash /home/lenovo/c3_scratch/capped.sh "$U" 3G bash -c "'$CMD'"
until [ -f "$L.rc" ]; do sleep 10; done
RC=$(cat "$L.rc")
echo "unit qm-$U rc=$RC log=$L.log"
tail -5 "$L.log"
exit "$RC"
