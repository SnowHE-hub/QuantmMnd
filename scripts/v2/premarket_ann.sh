#!/bin/bash
# V2 早盘公告增量刷新（D3b）：上一交易日收盘后到当天 09:00（北京时间）新可用的巨潮公告 + 事件否决。说明见 docs/v2/daily_v2.md。
# 用法：
#   bash scripts/v2/premarket_ann.sh                         # D = 今天（北京时间）；非交易日直接退出 0
#   bash scripts/v2/premarket_ann.sh --date 2026-10-26 [--classifier auto|model|rule] [--cutoff 09:00:00]
# 规则：只读巨潮元数据分区（qm-t031 / 每日运行写的），不改抓取；在 capped.sh 的 3G 单元里跑（CPU）；单元名带时间戳；
# 产物只追加：data/line_a_v2/v2/premarket_ann/<D>/{ann,veto,manifest}_<时间>.*；分类器失败只记录并以 rc 1 退出。
set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
PY=/home/lenovo/miniforge3/envs/qm-gpu/bin/python
U="alpha-premarket-ann-$(date +%Y%m%dT%H%M%S)"
L=/home/lenovo/t030_scratch/logs/capped/$U
CMD="cd $REPO && PYTHONPATH=. CUDA_VISIBLE_DEVICES= PYTHONUNBUFFERED=1 PYTHONWARNINGS=ignore::FutureWarning TRANSFORMERS_VERBOSITY=error $PY -u -m quantmind.v2.pillars.ann_refresh $*"
bash /home/lenovo/c3_scratch/capped.sh "$U" 3G bash -c "'$CMD'"
until [ -f "$L.rc" ]; do sleep 5; done
RC=$(cat "$L.rc")
echo "unit qm-$U rc=$RC log=$L.log"
tail -3 "$L.log"
exit "$RC"
