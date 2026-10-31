#!/bin/bash
# T-054 U8（预登记 b549094）：一组的客户端，留出集 7，S5 的代码辅助。用法：run_arm.sh <arm> <transport> <url> <model label>
set -uo pipefail
cd /home/lenovo/projects/qm-t035
L=/home/lenovo/projects/quantmind/data/lake
O=/home/lenovo/c3_scratch/u8/eval/t054_$1_holdout7
echo "$(date '+%F %T') $1 holdout7"
U8_TRANSPORT=$2 PYTHONPATH=. /home/lenovo/miniforge3/envs/qm-gpu/bin/python -u /home/lenovo/c3_scratch/u8/u8_run.py --arm $1 --set holdout7 \
  --lake $L --out $O --model $4 --url $3 --aids compact,repair,render
rc=$?
echo "$(date '+%F %T') $1 holdout7 rc=$rc"
exit $rc
