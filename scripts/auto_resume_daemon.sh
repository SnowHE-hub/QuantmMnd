#!/bin/bash
# QuantMind V2 断点续跑守护进程。
#
# 做什么：只要状态机（state/refactor_checkpoint.json）里还有没完成的任务，就用 Claude CLI 起一个无人值守的会话，
# 带上续跑指令（checkpoint 里的 resume_prompt）。会话因为 5 小时额度用完而停下时，从输出里解析重置时间，
# 睡到重置之后再起下一个会话；解析不到就每 POLL_SECONDS 秒重试一次。全部任务 completed 时退出。
#
# 它不能“唤醒”桌面 App 里已经停下的那个对话：额度恢复后起的是一个新的 CLI 会话，靠状态机和总体规划接上进度。
#
# 用法：
#   bash scripts/auto_resume_daemon.sh            # 前台运行（建议放在 tmux / screen / 单独的终端里）
#   bash scripts/auto_resume_daemon.sh --once     # 只跑一轮（调试）
#   bash scripts/auto_resume_daemon.sh --status   # 看守护进程和最近的日志
# 配置（环境变量，或写在 state/daemon.env 里）：
#   CLAUDE_BIN             默认 claude
#   CLAUDE_PERMISSION_ARGS 无人值守时的权限参数，例如 "--permission-mode acceptEdits" 或 "--dangerously-skip-permissions"。
#                          默认空：会话遇到需要确认的操作会停下。是否放开由用户决定，脚本不会替你打开。
#   CLAUDE_EXTRA_ARGS      其他参数，例如 "--model opus"
#   POLL_SECONDS           解析不到重置时间时的重试间隔，默认 900
#   NO_PROGRESS_LIMIT      连续多少个会话状态机都没变化就退避到 POLL_SECONDS，默认 3
#   QM_V2_PROJECT          项目目录，默认本脚本所在仓库
set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PROJECT="${QM_V2_PROJECT:-$HERE}"
[ -f "$PROJECT/state/daemon.env" ] && . "$PROJECT/state/daemon.env"
CLAUDE_BIN="${CLAUDE_BIN:-claude}"
CLAUDE_PERMISSION_ARGS="${CLAUDE_PERMISSION_ARGS:-}"
CLAUDE_EXTRA_ARGS="${CLAUDE_EXTRA_ARGS:-}"
POLL_SECONDS="${POLL_SECONDS:-900}"
NO_PROGRESS_LIMIT="${NO_PROGRESS_LIMIT:-3}"
CK="${QM_V2_CHECKPOINT:-$PROJECT/state/refactor_checkpoint.json}"
export QM_V2_CHECKPOINT="$CK"
STATE_DIR="$(dirname "$CK")"
LOG="$STATE_DIR/daemon.log"
LOCK="$STATE_DIR/daemon.lock"
PY="${PYTHON:-python3}"
TOOL="$HERE/scripts/v2/checkpoint.py"

log() { echo "$(date '+%F %T') $*" | tee -a "$LOG"; }

if [ "${1:-}" = "--status" ]; then
  if [ -f "$LOCK.pid" ] && kill -0 "$(cat "$LOCK.pid")" 2>/dev/null; then echo "running pid $(cat "$LOCK.pid")"; else echo "not running"; fi
  tail -n 20 "$LOG" 2>/dev/null
  exit 0
fi

# 同一时间只有一个守护进程
exec 9>"$LOCK"
if ! flock -n 9; then
  echo "another daemon holds $LOCK"; exit 2
fi
echo $$ > "$LOCK.pid"

done_all() { "$PY" "$TOOL" done; }
updated_at() { "$PY" -c "import json,sys; print(json.load(open(sys.argv[1])).get('updated_at'))" "$CK"; }
prompt() { "$PY" -c "import json,sys; print(json.load(open(sys.argv[1]))['resume_prompt'])" "$CK"; }

# 从 CLI 输出里解析额度重置时间，打印需要等待的秒数（解析不到打印空）
reset_wait() {
  "$PY" - "$1" <<'PY'
import re, sys, time
from datetime import datetime, timedelta
t = open(sys.argv[1], encoding="utf-8", errors="ignore").read()[-20000:]
if not re.search(r"usage limit|rate.?limit|limit (reached|exceeded)|quota|resets? (at|in)|try again (at|in)", t, re.I):
    sys.exit(0)
now = time.time()
cands = []
for m in re.finditer(r"\|(\d{10})\b", t):                         # "Claude AI usage limit reached|1761234567"
    cands.append(int(m.group(1)))
for m in re.finditer(r"(?:resets?|try again)\s+in\s+(?:(\d+)\s*h(?:ours?)?)?\s*(?:(\d+)\s*m(?:in(?:utes?)?)?)?", t, re.I):
    h, mi = int(m.group(1) or 0), int(m.group(2) or 0)
    if h or mi:
        cands.append(now + h * 3600 + mi * 60)
for m in re.finditer(r"(?:resets?|try again)\s+(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", t, re.I):
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").lower()
    if ap == "pm" and h < 12: h += 12
    if ap == "am" and h == 12: h = 0
    if h > 23: continue
    d = datetime.now().replace(hour=h, minute=mi, second=0, microsecond=0)
    if d.timestamp() <= now: d += timedelta(days=1)
    cands.append(d.timestamp())
future = [c for c in cands if c > now]
import math
print(math.ceil(min(future) - now + 120) if future else "LIMIT")       # 向上取整：不会早于重置时刻
PY
}

sleep_until() {   # 分段睡，期间如果状态机已经全部完成就提前结束
  local left=$1
  while [ "$left" -gt 0 ]; do
    local s=$(( left < 300 ? left : 300 ))
    sleep "$s"; left=$(( left - s ))
    done_all && return 0
  done
}

# 交互式主控（桌面 App 里的对话及其子代理）还在工作时不接手，避免两个主控同时改状态机、同时合并分支。
# 判断依据：这些会话的记录文件最近 ACTIVE_STALE_MIN 分钟内有没有被写过（额度用完时它们会一起停下）。
ACTIVE_GLOB="${ACTIVE_GLOB:-/mnt/c/Users/lenovo/.claude/projects/D--MCS-26S2----}"
ACTIVE_STALE_MIN="${ACTIVE_STALE_MIN:-30}"
interactive_active() {
  [ -d "$ACTIVE_GLOB" ] || return 1
  [ -n "$(find "$ACTIVE_GLOB" -name '*.jsonl' -mmin "-$ACTIVE_STALE_MIN" -print -quit 2>/dev/null)" ]
}

[ -z "$CLAUDE_PERMISSION_ARGS" ] && log "提示：CLAUDE_PERMISSION_ARGS 为空，无人值守会话遇到需要确认的操作会停下（由用户决定是否放开）"
no_progress=0
while true; do
  "$PY" "$TOOL" validate >/dev/null || { log "状态机结构检查不通过，停止：$("$PY" "$TOOL" validate | head -3)"; exit 3; }
  if done_all; then log "全部任务已完成，守护进程退出"; break; fi
  if [ "${SKIP_ACTIVE_CHECK:-0}" != "1" ] && interactive_active; then
    log "交互式主控仍在工作（${ACTIVE_STALE_MIN} 分钟内有会话记录更新），等待 ${ACTIVE_WAIT:-300}s"
    sleep_until "${ACTIVE_WAIT:-300}"
    continue
  fi
  before="$(updated_at)"
  out="$STATE_DIR/session_$(date +%Y%m%d_%H%M%S).log"
  log "启动续跑会话 → $out"
  ( cd "$PROJECT" && $CLAUDE_BIN -p "$(prompt)" --output-format text $CLAUDE_PERMISSION_ARGS $CLAUDE_EXTRA_ARGS ) > "$out" 2>&1
  rc=$?
  w="$(reset_wait "$out")"
  after="$(updated_at)"
  if [ -n "$w" ]; then
    [ "$w" = "LIMIT" ] && w=$POLL_SECONDS
    log "会话结束 rc=$rc：额度用完，等待 ${w}s 后重试"
    sleep_until "$w"
  elif [ "$before" = "$after" ]; then
    no_progress=$(( no_progress + 1 ))
    log "会话结束 rc=$rc，状态机没有变化（连续 $no_progress 次）"
    if [ "$no_progress" -ge "$NO_PROGRESS_LIMIT" ]; then
      log "连续 $no_progress 次没有进展，退避 ${POLL_SECONDS}s"; sleep_until "$POLL_SECONDS"; no_progress=0
    else
      sleep 60
    fi
  else
    no_progress=0
    log "会话结束 rc=$rc，状态机已更新（$before → $after），继续"
    sleep 30
  fi
  [ "${1:-}" = "--once" ] && break
done
rm -f "$LOCK.pid"
