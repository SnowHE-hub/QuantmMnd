#!/bin/bash
# T-054 D3：留出集 9 的 R9（DeepSeek 参照臂），随后记当天的证据指纹快照。由 transient systemd 用户单元 qm-t054-d3-r9 运行。
# 开跑条件（每 5 分钟查一次，最多等 7 天）：
#   1. api.deepseek.com 的证书能正常校验（校园网会解密 HTTPS；不关校验、不装第三方根证书，等换到手机热点等正常网络）；
#   2. 接下来 110 分钟不碰悉尼 00:30–05:00、11:15–12:35（每日生产窗口），也不碰 DeepSeek 的高峰时段
#      （harness.llm.is_peak：北京时间工作日 9–12、14–18；高峰价翻倍，会让约 ¥5 的预算顶到 ¥8 的硬上限）。
# 只自动开跑一次：results.jsonl 已存在但不满 120 案时不自动续跑（续跑会重新给一份 ¥8 的上限），退出等人处理。
# 密钥由 harness 运行时读取，不打印、不落盘。只发公开数据（assert_public）。
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); REPO=$(cd "$HERE/../../.." && pwd)
PY=/home/lenovo/miniforge3/envs/qm-gpu/bin/python
LAKE=/home/lenovo/projects/quantmind/data/lake
EVAL=/home/lenovo/projects/quantmind/data/line_a_v2/eval
OUT=$EVAL/t054_R_holdout9
cd "$REPO"
n_done() { if [ -f "$OUT/results.jsonl" ]; then grep -c . "$OUT/results.jsonl" || true; else echo 0; fi; }
echo "$(date '+%F %T') unit start, code $(git rev-parse --short HEAD), results so far $(n_done)"
if [ "$(n_done)" -gt 0 ] && [ "$(n_done)" -lt 120 ]; then echo "STOP: partial results exist ($(n_done)/120); not resuming automatically"; exit 5; fi
if [ "$(n_done)" -eq 0 ]; then
  t0=$(date +%s)
  while :; do
    [ $(( $(date +%s) - t0 )) -gt 604800 ] && { echo "STOP: waited 7 days"; exit 75; }
    if ! curl -sS -o /dev/null --max-time 20 https://api.deepseek.com/ 2>/dev/null; then
      echo "$(date '+%F %T') deepseek TLS not ok (campus network decrypting HTTPS?), waiting"; sleep 300; continue
    fi
    if PYTHONPATH=. $PY - <<'EOF'
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from quantmind.line_a.harness.llm import is_peak
now = datetime.now(ZoneInfo("Australia/Sydney"))
for k in range(0, 111):
    t = now + timedelta(minutes=k)
    m = t.hour * 60 + t.minute
    if 30 <= m < 300 or 675 <= m < 755 or is_peak(t):
        sys.exit(1)
sys.exit(0)
EOF
    then break; fi
    echo "$(date '+%F %T') TLS ok, waiting for a 110-minute window clear of production windows and DeepSeek peak hours"; sleep 300
  done
  echo "$(date '+%F %T') R9 start"
  PYTHONPATH=. $PY -u scripts/line_a/run_t054.py --arm R --set holdout9 --lake $LAKE --out $OUT
  echo "$(date '+%F %T') R9 rc=$? results $(n_done)/120"
fi
[ "$(n_done)" -eq 120 ] || { echo "STOP: R9 incomplete ($(n_done)/120)"; exit 6; }
if [ ! -f "$EVAL/t054_holdout9/evidence_fp_r9day.json" ]; then
  PYTHONPATH=. $PY scripts/line_a/t054_d3/d3_evidence_fp.py --lake $LAKE --out $EVAL/t054_holdout9/evidence_fp_r9day.json | tail -2
fi
echo "$(date '+%F %T') done"
