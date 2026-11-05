#!/bin/bash
# scripts/v2/t054_ext_batch.sh — 在后台起 T-054 外部参照臂批跑（U16）：transient systemd 用户单元，不装 cron。
#
# 用法：
#   bash scripts/v2/t054_ext_batch.sh pilot [ARMS]               # 试跑：每臂固定顺序的前 2 案（默认 ARMS=RC,RG）
#   bash scripts/v2/t054_ext_batch.sh full  [ARMS] "<approval>"  # 放量：主控确认后；按节奏跑到各臂截止（默认 ARMS=RC,RG,RGX）
#   bash scripts/v2/t054_ext_batch.sh status                     # 只读：单元状态 + 各臂进度与费用（不含任何指标）
#   bash scripts/v2/t054_ext_batch.sh stop                       # 优雅停止：写 STOP 文件，当前这一案跑完后退出（不留最坏占额）
#   bash scripts/v2/t054_ext_batch.sh stop-now                   # 先写 STOP 文件，再 systemctl stop：发 SIGTERM，同样等当前这一案跑完（最多 40 分钟）
#                                                                # 要立刻发信号时用；STOP 文件让后台值班不会把它续跑起来。不要裸 systemctl stop
#
# - 单元名 qm-u16-t054ext；同时只能有一个（脚本里还有输出目录的文件锁）。内存上限 3G、不用交换、不用显卡。
# - 日志：~/t030_scratch/logs/u16/t054ext_<模式>_<UTC 时间>.log；退出码写 .rc。逐案日志行只有费用、tokens、耗时。
# - 断点续跑：中断后再起，results.jsonl 里已完成的案例跳过；节奏起点存在 pacing.json，重起不重置。启动时删掉旧的 STOP 文件。
# - approval 经环境变量传进单元（不进命令行拼接）。
set -euo pipefail
REPO=$(cd "$(dirname "$0")/../.." && pwd)
PY=/home/lenovo/miniforge3/envs/qm-gpu/bin/python
UNIT=qm-u16-t054ext
LOGD=/home/lenovo/t030_scratch/logs/u16
OUTD=/home/lenovo/projects/quantmind/data/line_a_v2/v2/u16_t054
mode=${1:-}
case "$mode" in
  status)
    echo "unit: $(systemctl --user is-active "$UNIT" 2>/dev/null || true)"
    cd "$REPO" && PYTHONPATH="$REPO" CUDA_VISIBLE_DEVICES= "$PY" scripts/v2/t054_ext.py status
    exit 0 ;;
  stop)
    touch "$OUTD/STOP"
    echo "已写 $OUTD/STOP：$UNIT 会在当前这一案跑完后退出（用 status 看）"
    exit 0 ;;
  stop-now)
    # 先写 STOP 再停单元：SIGTERM 的停止原因和 Windows 关机相同，没有 STOP 时值班可能把它续跑起来（docs/v2/watchdog.md）。
    # STOP 写不进去也要停：人要停这个花钱的任务，往往是发现了问题
    touch "$OUTD/STOP" || echo "警告：$OUTD/STOP 写不进去，只发 SIGTERM；要确认值班没有续跑" >&2
    systemctl --user stop "$UNIT"
    echo "已写 $OUTD/STOP 并停止 $UNIT；要继续用 full（会删掉 STOP）"
    exit 0 ;;
  pilot) arms=${2:-RC,RG}; approval="" ;;
  full)
    arms=${2:-RC,RG,RGX}; approval=${3:-}
    [ -n "$approval" ] || { echo "full 模式要第三个参数 approval（主控确认后的说明）" >&2; exit 2; } ;;
  *) echo "用法：$0 pilot|full|status|stop|stop-now [ARMS] [approval]" >&2; exit 2 ;;
esac
[[ "$arms" =~ ^(RC|RG|RGX)(,(RC|RG|RGX))*$ ]] || { echo "ARMS 只能是 RC / RG / RGX 的逗号组合" >&2; exit 2; }
if systemctl --user is-active --quiet "$UNIT"; then
  echo "$UNIT 已在运行；先 stop 再起" >&2; exit 1
fi
mkdir -p "$LOGD"
rm -f "$OUTD/STOP"
ts=$(date -u +%Y%m%dT%H%M%SZ)
log="$LOGD/t054ext_${mode}_${ts}.log"
systemctl --user reset-failed "$UNIT" 2>/dev/null || true
# TimeoutStopSec：SIGTERM 之后等在途的一案跑完（GLM 一案约 250 s，最坏两次调用各 900 s 超时）；
# 外层 bash 的 trap 让它在 SIGTERM 时等 python 退出、照常写 .rc
systemd-run --user --unit="$UNIT" -q -p MemoryMax=3G -p MemorySwapMax=0 -p OOMScoreAdjust=800 -p TimeoutStopSec=2400 \
  --working-directory="$REPO" --setenv=PYTHONPATH="$REPO" --setenv=CUDA_VISIBLE_DEVICES= \
  --setenv=U16_ARMS="$arms" --setenv=U16_MODE="$mode" --setenv=U16_APPROVAL="$approval" --setenv=U16_LOG="$log" \
  /bin/bash -c 'trap ":" TERM; "'"$PY"'" scripts/v2/t054_ext.py run --mode "$U16_MODE" --arms "$U16_ARMS" --approval "$U16_APPROVAL" > "$U16_LOG" 2>&1 & pid=$!; while :; do wait $pid; rc=$?; kill -0 $pid 2>/dev/null || break; done; echo $rc > "$U16_LOG.rc"'
echo "started $UNIT mode=$mode arms=$arms log=$log"
