#!/bin/bash
# V2 早盘公告增量刷新（D3b）：上一交易日收盘后到当天 09:00（北京时间）新可用的巨潮公告 + 事件否决。说明见 docs/v2/daily_v2.md。
# 用法：
#   bash scripts/v2/premarket_ann.sh                         # D = 今天（北京时间）；非交易日直接退出 0
#   bash scripts/v2/premarket_ann.sh --date 2026-10-26 [--classifier auto|model|rule] [--cutoff 09:00:00]
# 规则：只读巨潮元数据分区，不改抓取；在受限单元里跑（scripts/v2/run_unit.sh：全局重任务锁、等可用内存、轮询 is-active、OOM → 137；CPU）；
# 单实例 flock -n（已有实例在跑 → 退出码 75）；产物只追加：data/line_a_v2/v2/premarket_ann/<D>/{ann,veto,manifest}_<时间>.*；
# 分类器失败只记录并以 rc 1 退出。可用内存 < 2000 MB 时（单元里由 ann_refresh 判断）自动降级为标题规则，清单 classifier.reason 写明。
# 环境变量：QM_PREMARKET_MEM（单元上限，4G）、QM_PREMARKET_NEED_MB（开跑前要求的 MemAvailable，1024；规则模式够用，模型模式要 ≥ 2000）、
#   QM_PREMARKET_MEM_WAIT_SEC（900）、QM_PREMARKET_LOCK_WAIT_SEC（900）、QM_PREMARKET_TIMEOUT_SEC（1200）；
#   盘前有时限，所以等待上限比每日增量短：等不到就以 121 / 120 退出并写明原因。
# 退出码：0 成功（含规则降级）；1 读取或分类失败（看清单）；75 已有实例在跑；120 / 121 / 124 / 125 / 128 / 137 见 run_unit.sh。
set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
PY=${QM_PY:-/home/lenovo/miniforge3/envs/qm-gpu/bin/python}
LOCK_DIR=${QM_LOCK_DIR:-/home/lenovo/t030_scratch/locks}
RUN_UNIT=${QM_RUN_UNIT:-$REPO/scripts/v2/run_unit.sh}
UNIT_LOG_DIR=${QM_UNIT_LOG_DIR:-/home/lenovo/t030_scratch/logs/capped}

say() { echo "$(date '+%F %T') premarket_ann $*"; }

mkdir -p "$LOCK_DIR" || { say "cannot create lock dir $LOCK_DIR"; exit 2; }
exec 7>>"$LOCK_DIR/premarket_ann.lock"
if ! flock -n 7; then
  say "another premarket_ann.sh instance is running ($(cat "$LOCK_DIR/premarket_ann.pid" 2>/dev/null || echo 'pid unknown')); exit 75 without doing anything"
  exit 75
fi
echo "pid $$ started $(date '+%F %T') args: $*" > "$LOCK_DIR/premarket_ann.pid"

U="v2-premarket-ann-$(date +%Y%m%dT%H%M%S)"
say "unit qm-$U: quantmind.v2.pillars.ann_refresh $*"
bash "$RUN_UNIT" --mem "${QM_PREMARKET_MEM:-4G}" --need-mb "${QM_PREMARKET_NEED_MB:-1024}" \
  --mem-wait-sec "${QM_PREMARKET_MEM_WAIT_SEC:-900}" --lock-wait-sec "${QM_PREMARKET_LOCK_WAIT_SEC:-900}" \
  --timeout-sec "${QM_PREMARKET_TIMEOUT_SEC:-1200}" --cwd "$REPO" "$U" -- \
  env PYTHONPATH=. CUDA_VISIBLE_DEVICES= PYTHONUNBUFFERED=1 PYTHONWARNINGS=ignore::FutureWarning TRANSFORMERS_VERBOSITY=error \
  "$PY" -u -m quantmind.v2.pillars.ann_refresh "$@"
RC=$?
tail -3 "$UNIT_LOG_DIR/$U.log" 2>/dev/null | sed 's/^/    | /'
say "finished rc=$RC"
exit "$RC"
