#!/bin/bash
# QuantMind V2 断点续跑守护进程。
#
# 做什么：只要状态机（state/refactor_checkpoint.json）里还有没完成的任务，就用 Claude CLI 起一个无人值守的会话，
# 带上续跑指令（checkpoint 里的 resume_prompt）。会话因为额度用完而停下时，从输出里解析重置时间，睡到重置之后再起；
# 解析不到就每 POLL_SECONDS 秒重试一次。全部任务 completed 时退出。
#
# 它不能“唤醒”桌面 App 里已经停下的那个对话：额度恢复后起的是一个新的 CLI 会话，靠状态机和总体规划接上进度。
# 交互式主控（桌面 App 的对话及其子代理）还在工作时不接手：
# - 平时：桌面会话记录 ACTIVE_STALE_MIN 分钟没有更新才接手；
# - 额度重置后：守护和桌面用同一份额度，会在同一时刻醒来，所以先让位 RESET_GRACE_S 秒，期间桌面会话记录有任何更新
#   就当交互式主控已经恢复，不接手（Judge P0.1 r2 M4：06:21 守护抢在桌面之前 1 分钟内派出了六个子代理）。
# 接手时写 state/daemon.takeover.json（含 claude 进程号）；交互式主控恢复时用 --stop-session 只停会话、不停守护。
#
# 用法：
#   bash scripts/auto_resume_daemon.sh                 # 前台运行（或作为 systemd 用户单元 qm-v2daemon）
#   bash scripts/auto_resume_daemon.sh --once          # 只跑一轮（调试）
#   bash scripts/auto_resume_daemon.sh --status        # 看守护进程、接管标记和最近的日志
#   bash scripts/auto_resume_daemon.sh --stop-session  # 交互式主控恢复时：停掉正在跑的无人值守会话（守护继续等待）
# 配置（环境变量，或写在 state/daemon.env 里）：
#   CLAUDE_BIN             默认 claude（找不到时再试 ~/.local/bin/claude；都没有就报错退出，不会空转）
#   CLAUDE_PERMISSION_ARGS 无人值守时的权限参数（用户决定；本机 daemon.env 里已按用户 10-25 的授权设置）
#   CLAUDE_EXTRA_ARGS      其他参数，例如 "--model opus"
#   POLL_SECONDS           解析不到重置时间时的重试间隔，默认 900
#   NO_PROGRESS_LIMIT      连续多少个会话状态机都没变化就退避到 POLL_SECONDS，默认 3
#   ACTIVE_STALE_MIN       交互式会话记录多少分钟没更新才算停下，默认 60
#   RESET_GRACE_S          额度重置后让位多少秒，默认 720（12 分钟）；YIELD_POLL 让位期间的检查间隔，默认 30
#   PROGRESS_NAP           会话有进展后隔多少秒起下一个会话，默认 30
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
RESET_GRACE_S="${RESET_GRACE_S:-720}"
YIELD_POLL="${YIELD_POLL:-30}"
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
# sleep 子进程不继承锁（Judge P0.1 r2 低项：崩溃后锁最多多持 300 s）；放后台再 wait，收到 TERM 时立即处理而不是睡完再说
nap() { sleep "$1" 9>&- & wait $!; }

# 进程启动时刻（开机后的时钟滴答，/proc/pid/stat 第 22 字段），pid 被复用时会不同。
# 先去掉 "pid (进程名) "：进程名里可能有空格，直接按空格数第 22 列会错位
starttime() { sed 's/^.*) //' "/proc/$1/stat" 2>/dev/null | awk '{print $20}'; }

takeover_mark() {   # active <会话日志> <claude pid> | ended <会话日志> <结束原因> | stopped "" <谁停的>
  "$PY" - "$TAKEOVER" "$1" "$2" "$3" "$$" "$( [ "$1" = active ] && starttime "$3")" <<'PY'
import fcntl, json, os, shutil, sys, tempfile, time
p, state, out, extra, daemon_pid, st = sys.argv[1:7]
# 读改写全程持锁，写临时文件再原子替换（Judge T0.2 r3 N5：守护写 ended 与 --stop-session 写 stopped 并发时，
# 一方读到写了一半的文件、按 {} 处理再覆盖，标记被抹空）
lk = open(p + ".lock", "w")
fcntl.flock(lk, fcntl.LOCK_EX)
d = {}
if os.path.exists(p):
    try:
        d = json.load(open(p))
    except Exception:  # 真的损坏了：留一份原样备份，不悄悄丢掉
        shutil.copy2(p, p + ".corrupt-" + time.strftime("%Y%m%dT%H%M%S"))
now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
if state == "active":
    d = {"active": True, "started_at": now, "session_log": out, "daemon_pid": int(daemon_pid), "claude_pid": int(extra),
         "claude_starttime": st,
         "note": "守护进程起了无人值守会话；交互式主控恢复时运行 bash scripts/auto_resume_daemon.sh --stop-session，"
                 "再按 docs/v2/agent_brief.md §4 核对各工作树、qm-* 单元和会话日志"}
elif state == "stopped":
    if d.get("active"):
        d.update({"active": False, "ended_at": now, "stopped_by": extra})
elif d.get("active"):
    d.update({"active": False, "ended_at": now, "ended_by": extra})
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(p) or ".", prefix=".takeover_", suffix=".json")
with os.fdopen(fd, "w") as f:
    json.dump(d, f, ensure_ascii=False, indent=1)
os.replace(tmp, p)
PY
}

daemon_running() { [ -f "$LOCK.pid" ] && kill -0 "$(cat "$LOCK.pid")" 2>/dev/null; }
marker_field() { "$PY" -c "import json,sys; d=json.load(open(sys.argv[1])); v=d.get(sys.argv[2]); print('' if v is None else v)" "$TAKEOVER" "$1" 2>/dev/null; }

if [ "${1:-}" = "--status" ]; then
  if daemon_running; then echo "running pid $(cat "$LOCK.pid")"; else echo "not running"; fi
  [ -f "$TAKEOVER" ] && { echo "takeover marker:"; cat "$TAKEOVER"; echo; }
  if [ "$(marker_field active)" = "True" ] && ! daemon_running; then
    echo "注意：标记是 active=true，但守护不在运行——这是上次守护被强杀（kill -9 / OOM / wsl --shutdown / 重启）留下的陈旧标记；用 --stop-session 关闭它（会先核对进程身份）"
  fi
  tail -n 20 "$LOG" 2>/dev/null
  exit 0
fi

if [ "${1:-}" = "--stop-session" ]; then
  # 交互式主控恢复时调用：只停无人值守会话（连同它的进程组），守护进程留着，之后会因为桌面会话活跃而继续等待。
  # 发信号前核对身份：pid 的启动时刻与标记里记录的相同、并且它是自己进程组的组长（setsid 启动）；否则说明 pid 已被复用，
  # 只关闭标记，不发任何信号（Judge T0.2 r3：守护被强杀后标记停在 active，pid 复用时曾误杀无关进程）。
  if [ "$(marker_field active)" != "True" ]; then echo "没有正在运行的无人值守会话（标记不是 active）"; exit 0; fi
  pid=$(marker_field claude_pid); want=$(marker_field claude_starttime); since=$(marker_field started_at); marked=0
  if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
    pg=$(ps -o pgid= -p "$pid" | tr -d ' ')
    if [ -n "$want" ] && [ "$(starttime "$pid")" = "$want" ] && [ "$pg" = "$pid" ]; then
      takeover_mark stopped "" "交互式主控 --stop-session"   # 先写标记：会话一停守护就会写“会话结束”，晚写会丢
      marked=1
      kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid"
      for _ in $(seq 30); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
      kill -0 "$pid" 2>/dev/null && { kill -KILL -- "-$pid" 2>/dev/null || kill -KILL "$pid"; }
      log "交互式主控停掉了无人值守会话（claude pid $pid）"
    else
      log "标记里的 claude pid $pid 现在是别的进程（$(ps -o comm= -p "$pid")，启动时刻或进程组不符），不发信号，只关闭标记"
    fi
  else
    echo "标记里的会话进程已经不在了，只关闭标记"
  fi
  [ "$marked" = 1 ] || takeover_mark stopped "" "交互式主控 --stop-session"
  # 会话里的子代理用 capped.sh 起的 systemd 单元不在守护的 cgroup 里，停会话停不掉它们：列出来，由主控逐个判断
  echo "会话开始（$since）之后启动、仍在运行的 qm-* 单元（停会话不会停它们，请逐个核对）："
  systemctl --user list-units 'qm-*' --type=service --state=running --no-legend 2>/dev/null | awk '{print $1}' | while read -r u; do
    t=$(systemctl --user show -p ActiveEnterTimestamp --value "$u" 2>/dev/null)
    [ -n "$t" ] && [ -n "$since" ] && [ "$(date -d "$t" +%s 2>/dev/null || echo 0)" -ge "$(date -d "$since" +%s 2>/dev/null || echo 0)" ] && echo "  $u（$t）"
  done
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
cpid=""
on_exit() {   # 被 systemctl stop / kill 时：停掉还在跑的会话，关闭接管标记（Judge P0.1 r2 M4）
  if [ -n "$cpid" ]; then
    kill -TERM -- "-$cpid" 2>/dev/null || kill -TERM "$cpid" 2>/dev/null
    takeover_mark ended "" "守护进程退出（信号）"
  fi
  rm -f "$LOCK.pid"
}
trap on_exit EXIT
trap 'exit 143' TERM INT HUP

done_all() { "$PY" "$TOOL" done; }
updated_at() { "$PY" -c "import json,sys; print(json.load(open(sys.argv[1])).get('updated_at'))" "$CK"; }
prompt() { "$PY" -c "import json,sys; print(json.load(open(sys.argv[1]))['resume_prompt'])" "$CK"; }

sleep_until() {   # 按墙钟的绝对截止时刻分段睡（WSL 单调钟会比墙钟快，按累计秒数睡会提前醒），期间状态机全部完成就提前结束
  local end=$(( $(date +%s) + $1 )) left
  while :; do
    left=$(( end - $(date +%s) ))
    [ "$left" -le 0 ] && return 0
    nap $(( left < 300 ? left : 300 ))
    done_all && return 0
  done
}

# 交互式主控是否还在工作：桌面 App 的会话记录（含子代理）最近 ACTIVE_STALE_MIN 分钟内有没有被写过。
# 目录不存在时无法判断，按“仍在工作”处理（宁可不接手，也不要两个主控同时改状态机）。
# 守护拉起的 CLI 会话把记录写在 WSL 的 ~/.claude/projects 下，不在这个目录里，不会把自己当成交互式主控。
ACTIVE_GLOB="${ACTIVE_GLOB:-/mnt/c/Users/lenovo/.claude/projects/D--MCS-26S2----}"
ACTIVE_STALE_MIN="${ACTIVE_STALE_MIN:-60}"
interactive_active() {
  [ -d "$ACTIVE_GLOB" ] || return 0
  [ -n "$(find "$ACTIVE_GLOB" -name '*.jsonl' -mmin "-$ACTIVE_STALE_MIN" -print -quit 2>/dev/null)" ]
}

# 额度重置后先让位：RESET_GRACE_S 秒内桌面会话记录有任何比醒来时刻新的写入，就当交互式主控已恢复（返回 0）
yield_after_reset() {
  [ "${SKIP_ACTIVE_CHECK:-0}" = "1" ] && return 1
  [ -d "$ACTIVE_GLOB" ] || return 0
  local mark="$STATE_DIR/.daemon_woke" end=$(( $(date +%s) + RESET_GRACE_S ))
  touch "$mark"
  log "额度已重置，先让位 ${RESET_GRACE_S}s：期间桌面会话有新记录就不接手"
  while [ "$(date +%s)" -lt "$end" ]; do
    if [ -n "$(find "$ACTIVE_GLOB" -name '*.jsonl' -newer "$mark" -print -quit 2>/dev/null)" ]; then
      log "额度重置后桌面会话已恢复（有新的会话记录），不接手"; return 0
    fi
    nap "$YIELD_POLL"
  done
  return 1
}

# 拼在续跑指令前面：告诉会话它是谁拉起的（Judge P0.1 r2：原来让会话自己读 takeover 标记判断，而标记写的就是它自己）
header() {   # 结尾的空行由调用处补（$(…) 会吃掉结尾换行）
  printf '%s' "【无人值守会话】你是守护进程 qm-v2daemon（pid $$）在 $(date '+%F %T') 拉起的无人值守会话，会话输出写在 $1。桌面 App 里的交互式主控此刻不在（它的会话记录已经 ${ACTIVE_STALE_MIN} 分钟以上没有更新，或者额度重置后让位了 ${RESET_GRACE_S} 秒也没有恢复），你就是当前唯一的主控。state/daemon.takeover.json 里 active=true 的记录就是你自己，不要因此退出。交互式主控随时可能回来并停掉你，所以每完成一步就提交并更新状态机，不要攒着。验收结论不归你记：你可以派 Judge 写报告（docs/v2/judge/），但不能运行 checkpoint.py judge、不能把任务标 completed（checkpoint.py 会拒绝），任务保持 verifying，留给交互式主控复核。"
}

[ -z "$CLAUDE_PERMISSION_ARGS" ] && log "提示：CLAUDE_PERMISSION_ARGS 为空，无人值守会话遇到需要确认的操作会停下"
no_progress=0
after_limit=0
while true; do
  "$PY" "$TOOL" validate >/dev/null || { log "状态机结构检查不通过，停止：$("$PY" "$TOOL" validate | head -3)"; exit 3; }
  if done_all; then log "全部任务已完成，守护进程退出"; break; fi
  if [ "$after_limit" = "1" ]; then
    after_limit=0
    yield_after_reset && continue
  fi
  if [ "${SKIP_ACTIVE_CHECK:-0}" != "1" ] && interactive_active; then
    log "交互式主控仍在工作（${ACTIVE_STALE_MIN} 分钟内有会话记录更新），等待 ${ACTIVE_WAIT:-300}s"
    sleep_until "${ACTIVE_WAIT:-300}"
    continue
  fi
  before="$(updated_at)"
  out="$STATE_DIR/session_$(date +%Y%m%d_%H%M%S).log"
  log "启动续跑会话 → $out"
  case " $CLAUDE_PERMISSION_ARGS " in
    *dangerously-skip-permissions*) log "注意：本会话以 --dangerously-skip-permissions 运行（用户 10-25 授权），不会停下来确认任何操作" ;;
  esac
  # exec 9>&-：不让 claude 进程树继承锁（Judge P0.1 M5）；setsid：会话单独一个进程组，停的时候连子进程一起停
  # QM_V2_UNATTENDED=1：checkpoint.py 据此拒绝无人值守会话记验收结论 / 标 completed（10-26 17:34 事件）
  ( exec 9>&-; cd "$PROJECT" && export QM_V2_UNATTENDED=1 && exec setsid "$CLAUDE_BIN" -p "$(header "$out")"$'\n\n'"$(prompt)" --output-format text $CLAUDE_PERMISSION_ARGS $CLAUDE_EXTRA_ARGS ) > "$out" 2>&1 &
  cpid=$!
  takeover_mark active "$out" "$cpid"
  wait "$cpid"; rc=$?
  cpid=""
  takeover_mark ended "$out" "会话结束 rc=$rc"
  after="$(updated_at)"
  if [ "$before" != "$after" ]; then
    # 状态机变了就算有进展，不管输出里有什么字样（Judge P0.1 S1）
    no_progress=0
    log "会话结束 rc=$rc，状态机已更新（$before → $after），继续"
    nap "${PROGRESS_NAP:-30}"
  else
    res="$("$PY" "$PARSE" "$out")"
    case "$res" in
      "LIMIT ?") log "会话结束 rc=$rc：额度用完（解析不到重置时刻），等待 ${POLL_SECONDS}s"; sleep_until "$POLL_SECONDS"; after_limit=1 ;;
      LIMIT\ *)  w="${res#LIMIT }"; log "会话结束 rc=$rc：额度用完，等待 ${w}s 后重试"; sleep_until "$w"; after_limit=1 ;;
      *)
        no_progress=$(( no_progress + 1 ))
        log "会话结束 rc=$rc，状态机没有变化（连续 $no_progress 次）"
        if [ "$no_progress" -ge "$NO_PROGRESS_LIMIT" ]; then
          log "连续 $no_progress 次没有进展，退避 ${POLL_SECONDS}s"; sleep_until "$POLL_SECONDS"; no_progress=0
        else
          nap 60
        fi ;;
    esac
  fi
  [ "${1:-}" = "--once" ] && break
done
