#!/bin/bash
# scripts/v2/t054_ext_batch.sh — 在后台起 T-054 外部参照臂批跑（U16）：transient systemd 用户单元，不装 cron。
#
# 用法：
#   bash scripts/v2/t054_ext_batch.sh pilot [ARMS]               # 试跑：每臂固定顺序的前 2 案（默认 ARMS=RC,RG）
#   bash scripts/v2/t054_ext_batch.sh full  [ARMS] "<approval>"  # 放量：主控确认试跑费用后；按节奏跑一周（默认 ARMS=RC,RG,RGX）
#   bash scripts/v2/t054_ext_batch.sh status                     # 只读汇总
#   bash scripts/v2/t054_ext_batch.sh stop                       # 停掉正在跑的单元（已完成的案例都已落盘，重跑会跳过）
#
# - 单元名 qm-u16-t054ext；同时只能有一个（脚本里还有输出目录的文件锁）。内存上限 3G、不用交换、不用显卡。
# - 日志：~/t030_scratch/logs/u16/t054ext_<UTC 时间>.log；退出码写 .rc。
# - 断点续跑：中断后再起，results.jsonl 里已完成的案例跳过；节奏起点存在 pacing.json，重起不重置。
# - approval 经环境变量传进单元（不进命令行拼接）。
set -euo pipefail
REPO=$(cd "$(dirname "$0")/../.." && pwd)
PY=/home/lenovo/miniforge3/envs/qm-gpu/bin/python
UNIT=qm-u16-t054ext
LOGD=/home/lenovo/t030_scratch/logs/u16
mode=${1:-}
case "$mode" in
  status)
    systemctl --user is-active "$UNIT" 2>/dev/null || true
    cd "$REPO" && PYTHONPATH="$REPO" CUDA_VISIBLE_DEVICES= "$PY" scripts/v2/t054_ext.py status
    exit 0 ;;
  stop)
    systemctl --user stop "$UNIT"
    exit 0 ;;
  pilot) arms=${2:-RC,RG}; approval="" ;;
  full)
    arms=${2:-RC,RG,RGX}; approval=${3:-}
    [ -n "$approval" ] || { echo "full 模式要第三个参数 approval（主控确认试跑费用后的说明）" >&2; exit 2; } ;;
  *) echo "用法：$0 pilot|full|status|stop [ARMS] [approval]" >&2; exit 2 ;;
esac
[[ "$arms" =~ ^(RC|RG|RGX)(,(RC|RG|RGX))*$ ]] || { echo "ARMS 只能是 RC / RG / RGX 的逗号组合" >&2; exit 2; }
if systemctl --user is-active --quiet "$UNIT"; then
  echo "$UNIT 已在运行；先 stop 再起" >&2; exit 1
fi
mkdir -p "$LOGD"
ts=$(date -u +%Y%m%dT%H%M%SZ)
log="$LOGD/t054ext_${mode}_${ts}.log"
systemctl --user reset-failed "$UNIT" 2>/dev/null || true
systemd-run --user --unit="$UNIT" -q -p MemoryMax=3G -p MemorySwapMax=0 -p OOMScoreAdjust=800 \
  --working-directory="$REPO" --setenv=PYTHONPATH="$REPO" --setenv=CUDA_VISIBLE_DEVICES= \
  --setenv=U16_ARMS="$arms" --setenv=U16_MODE="$mode" --setenv=U16_APPROVAL="$approval" --setenv=U16_LOG="$log" \
  /bin/bash -c '"'"$PY"'" scripts/v2/t054_ext.py run --mode "$U16_MODE" --arms "$U16_ARMS" --approval "$U16_APPROVAL" > "$U16_LOG" 2>&1; echo $? > "$U16_LOG.rc"'
echo "started $UNIT mode=$mode arms=$arms log=$log"
