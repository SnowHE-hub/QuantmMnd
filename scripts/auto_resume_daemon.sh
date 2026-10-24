#!/bin/bash
# QuantMind V2 断点续跑守护进程。
#
# 做什么：只要状态机（state/refactor_checkpoint.json）里还有没完成的任务，就用 Claude CLI 起一个无人值守的会话，
# 带上续跑指令（checkpoint 里的 resume_prompt）。会话因为额度用完而停下时，从输出里解析重置时间，睡到重置之后再起；
# 解析不到就每 POLL_SECONDS 秒重试一次。全部任务 completed 时退出。
#
# 它不能“唤醒”桌面 App 里已经停下的那个对话：额度恢复后起的是一个新的 CLI 会话，靠状态机和总体规划接上进度。
# 交互式主控（桌面 App 的对话及其子代理）还在工作时不接手；接手时写 state/daemon.takeover.json，主控恢复时先看它。
#
# 用法：
#   bash scripts/auto_resume_daemon.sh            # 前台运行（或作为 systemd 用户单元 qm-v2daemon）
#   bash scripts/auto_resume_daemon.sh --once     # 只跑一轮（调试）
#   bash scripts/auto_resume_daemon.sh --status   # 看守护进程、接管标记和最近的日志
# 配置（环境变量，或写在 state/daemon.env 里）：
#   CLAUDE_BIN             默认 claude（找不到时再试 ~/.local/bin/claude；都没有就报错退出，不会空转）
#   CLAUDE_PERMISSION_ARGS 无人值守时的权限参数（用户决定；本机 daemon.env 里已按用户 10-25 的授权设置）
#   CLAUDE_EXTRA_ARGS      其他参数，例如 "--model opus"
#   POLL_SECONDS           解析不到重置时间时的重试间隔，默认 900
#   NO_PROGRESS_LIMIT      连续多少个会话状态机都没变化就退避到 POLL_SECONDS，默认 3
#   ACTIVE_STALE_MIN       交互式会话记录多少分钟没更新才算停下，默认 60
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
TAKEOVER="$STATE_DIR/daemon.takeover.json"
PY="${PYTHON:-python3}"
TOOL="$HERE/scripts/v2/checkpoint.py"
PARSE="$HERE/scripts/v2/limit_parse.py"

log() { echo "$(date '+%F %T') $*" | tee -a "$LOG"; }

if [ "${1:-}" = "--status" ]; then
  if [ -f "$LOCK.pid" ] && kill -0 "$(cat "$LOCK.pid")" 2>/dev/null; then echo "running pid $(cat "$LOCK.pid")"; else echo "not running"; fi
  [ -f "$TAKEOVER" ] && { echo "takeover marker:"; cat "$TAKEOVER"; echo; }
  tail -n 20 "$LOG" 2>/dev/null
  exit 0
fi

# CLI 必须可执行：找不到就退出（Judge P0.1 M2：非登录 shell 的 PATH 里没有 claude，曾无限 rc=127 重试）
if ! command -v "$CLAUDE_BIN" >/dev/null 2>&1; then
  if [ -x "$HOME/.local/bin/claude" ]; then CLAUDE_BIN="$HOME/.local/bin/claude"; else
    log "找不到 Claude CLI（CLAUDE_BIN=$CLAUDE_BIN），守护进程退出"; exit 4
  fi
fi

# 同一时间只有一个守护进程
exec 9>"$LOCK"
if ! flock -n 9; then
  echo "another daemon holds $LOCK"; exit 2
fi
echo $$ > "$LOCK.pid"
trap 'rm -f "$LOCK.pid"' EXIT

done_all() { "$PY" "$TOOL" done; }
updated_at() { "$PY" -c "import json,sys; print(json.load(open(sys.argv[1])).get('updated_at'))" "$CK"; }
prompt() { "$PY" -c "import json,sys; print(json.load(open(sys.argv[1]))['resume_prompt'])" "$CK"; }

sleep_until() {   # 分段睡，期间如果状态机已经全部完成就提前结束
  local left=$1
  while [ "$left" -gt 0 ]; do
    local s=$(( left < 300 ? left : 300 ))
    sleep "$s"; left=$(( left - s ))
    done_all && return 0
  done
}

# 交互式主控是否还在工作：桌面 App 的会话记录（含子代理）最近 ACTIVE_STALE_MIN 分钟内有没有被写过。
# 目录不存在时无法判断，按“仍在工作”处理（宁可不接手，也不要两个主控同时改状态机）。
ACTIVE_GLOB="${ACTIVE_GLOB:-/mnt/c/Users/lenovo/.claude/projects/D--MCS-26S2----}"
ACTIVE_STALE_MIN="${ACTIVE_STALE_MIN:-60}"
interactive_active() {
  [ -d "$ACTIVE_GLOB" ] || return 0
  [ -n "$(find "$ACTIVE_GLOB" -name '*.jsonl' -mmin "-$ACTIVE_STALE_MIN" -print -quit 2>/dev/null)" ]
}

takeover_mark() {   # $1 = active / ended，$2 = 会话日志
  "$PY" - "$TAKEOVER" "$1" "$2" <<'PY'
import json, os, sys, time
p, state, out = sys.argv[1:4]
d = {}
if os.path.exists(p):
    try: d = json.load(open(p))
    except Exception: d = {}
now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
if state == "active":
    d = {"active": True, "started_at": now, "session_log": out, "daemon_pid": os.getppid(),
         "note": "守护进程起了无人值守会话；交互式主控恢复时先等它结束或停掉 qm-v2daemon，再接手"}
else:
    d.update({"active": False, "ended_at": now})
json.dump(d, open(p, "w"), ensure_ascii=False, indent=1)
PY
}

[ -z "$CLAUDE_PERMISSION_ARGS" ] && log "提示：CLAUDE_PERMISSION_ARGS 为空，无人值守会话遇到需要确认的操作会停下"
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
  takeover_mark active "$out"
  # exec 9>&-：不让 claude 进程树继承锁（Judge P0.1 M5）
  ( exec 9>&-; cd "$PROJECT" && "$CLAUDE_BIN" -p "$(prompt)" --output-format text $CLAUDE_PERMISSION_ARGS $CLAUDE_EXTRA_ARGS ) > "$out" 2>&1
  rc=$?
  takeover_mark ended "$out"
  after="$(updated_at)"
  if [ "$before" != "$after" ]; then
    # 状态机变了就算有进展，不管输出里有什么字样（Judge P0.1 S1）
    no_progress=0
    log "会话结束 rc=$rc，状态机已更新（$before → $after），继续"
    sleep 30
  else
    res="$("$PY" "$PARSE" "$out")"
    case "$res" in
      "LIMIT ?") log "会话结束 rc=$rc：额度用完（解析不到重置时刻），等待 ${POLL_SECONDS}s"; sleep_until "$POLL_SECONDS" ;;
      LIMIT\ *)  w="${res#LIMIT }"; log "会话结束 rc=$rc：额度用完，等待 ${w}s 后重试"; sleep_until "$w" ;;
      *)
        no_progress=$(( no_progress + 1 ))
        log "会话结束 rc=$rc，状态机没有变化（连续 $no_progress 次）"
        if [ "$no_progress" -ge "$NO_PROGRESS_LIMIT" ]; then
          log "连续 $no_progress 次没有进展，退避 ${POLL_SECONDS}s"; sleep_until "$POLL_SECONDS"; no_progress=0
        else
          sleep 60
        fi ;;
    esac
  fi
  [ "${1:-}" = "--once" ] && break
done
