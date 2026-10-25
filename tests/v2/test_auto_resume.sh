#!/bin/bash
# 续跑守护进程的干跑测试（假 claude 程序，不消耗额度）：
#  A. 第 1 次额度用完（epoch 重置）→ 第 2 次干活并通过任务级验收 → 全部完成后退出；第 2 次在重置时刻之后才启动；
#     续跑指令前面带“无人值守会话”说明
#  B. 会话有进展但输出里有 Tushare 限流字样 → 不能当成额度用完（Judge P0.1 S1）
#  C. 交互式主控活跃时只等待、不起会话
#  D. 两个守护进程：第二个拿不到锁（真实并发）
#  E. CLI 不存在时报错退出，不空转（Judge P0.1 M2）
#  F. 额度重置后让位期内桌面会话有新记录 → 不接手（Judge P0.1 r2 M4）
#  G. 让位期内桌面没有恢复 → 过了让位期照常接手
#  H. --stop-session 只停会话（连同子进程），守护留着；标记写明谁停的
#  I. 守护被 TERM 时停掉正在跑的会话、关闭接管标记（Judge P0.1 r2 M4）
set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
T=$(mktemp -d)
trap 'kill $(jobs -p) 2>/dev/null; [ "${KEEP_T:-0}" = 1 ] && echo "kept $T" || rm -rf "$T"' EXIT
fail=0
mkdir -p "$T/state" "$T/scripts/v2" "$T/docs"
cp "$HERE/scripts/v2/checkpoint.py" "$T/scripts/v2/"
sed 's/math.ceil(t - now + BUFFER_S)/math.ceil(t - now)/; s/^BUFFER_S = 120/BUFFER_S = 0/' "$HERE/scripts/v2/limit_parse.py" > "$T/scripts/v2/limit_parse.py"
cp "$HERE/scripts/auto_resume_daemon.sh" "$T/scripts/auto_resume_daemon.sh"
echo "judge ok" > "$T/docs/judge.md"
mkck() {
python3 - "$T/state/refactor_checkpoint.json" <<'PY'
import json, sys
ck = {"version": 1, "updated_at": "t0", "resume_prompt": "RESUME-MARKER 请读取状态机继续",
      "epics": [{"id": "E", "title": "e", "phases": [{"id": "P", "title": "p", "judge": None, "tasks": [
          {"id": "X1", "title": "x", "status": "pending", "assigned_subagent": "a", "acceptance_criteria": [], "git_commit": None,
           "resume_context": "", "depends_on": []}]}]}]}
json.dump(ck, open(sys.argv[1], "w"))
PY
rm -f "$T/state/daemon.takeover.json" "$T/state/.daemon_woke" "$T/claude_pid"
}
# 假 claude：MODE=limit_then_work（A/F/G）/ work_with_tushare_text（B）/ hang（H/I：一直跑，带一个子进程）
cat > "$T/fake_claude" <<EOF
#!/bin/bash
n=\$(cat "$T/calls" 2>/dev/null || echo 0); n=\$((n+1)); echo \$n > "$T/calls"
echo "\$(date +%s) \$(printf '%s' "\$*" | tr '\n' ' ')" >> "$T/argv"
finish() {
python3 - "$T/state/refactor_checkpoint.json" "$T/docs/judge.md" <<'PY'
import json, sys
p, rep = sys.argv[1:3]; d = json.load(open(p))
t = d["epics"][0]["phases"][0]["tasks"][0]
t["judge"] = {"verdict": "pass", "report": rep}; t["status"] = "completed"; d["updated_at"] = "t1"
json.dump(d, open(p, "w"))
PY
}
if [ "\${MODE:-limit_then_work}" = "hang" ]; then
  echo \$\$ > "$T/claude_pid"; sleep 120 & echo \$! > "$T/claude_child"; wait; exit 0
fi
if [ "\${MODE:-limit_then_work}" = "work_with_tushare_text" ]; then
  finish; echo "tushare rate limit hit, quota exceeded, resets at 23:59"; exit 0
fi
if [ \$n -eq 1 ]; then
  r=\$(( \$(date +%s) + 3 )); echo \$r > "$T/reset_at"
  echo "Claude AI usage limit reached|\$r"; exit 1
fi
finish; echo "did work"
EOF
chmod +x "$T/fake_claude"
run() { CLAUDE_BIN="$T/fake_claude" QM_V2_PROJECT="$T" QM_V2_CHECKPOINT="$T/state/refactor_checkpoint.json" POLL_SECONDS=2 PROGRESS_NAP=1 "$@"; }
marker() { python3 -c "import json,sys; d=json.load(open(sys.argv[1])); print(d.get(sys.argv[2]))" "$T/state/daemon.takeover.json" "$1" 2>/dev/null; }
wait_active() { for _ in $(seq 100); do [ "$(marker active)" = "True" ] && [ -f "$T/claude_pid" ] && return 0; sleep 0.1; done; return 1; }

# A
mkck; echo 0 > "$T/calls"; : > "$T/argv"
SKIP_ACTIVE_CHECK=1 run timeout 120 bash "$T/scripts/auto_resume_daemon.sh" > "$T/outA.txt" 2>&1; rc=$?
[ "$(cat "$T/calls")" -eq 2 ] || { echo "FAIL A: expected 2 sessions, got $(cat "$T/calls")"; fail=1; }
t2=$(sed -n 2p "$T/argv" | cut -d' ' -f1); ra=$(cat "$T/reset_at")
# 整秒记录，容差 1 s（Judge P0.1 r2：并行负载下 1 次误报）
[ "$t2" -ge $(( ra - 1 )) ] || { echo "FAIL A: second session at $t2 before reset $ra"; fail=1; }
grep -q "RESUME-MARKER" "$T/argv" || { echo "FAIL A: resume prompt not passed"; fail=1; }
grep -q "无人值守会话" "$T/argv" || { echo "FAIL A: unattended-session header not passed"; fail=1; }
grep -q "全部任务已完成" "$T/outA.txt" || { echo "FAIL A: did not stop on completion"; fail=1; }
[ $rc -eq 0 ] || { echo "FAIL A: rc=$rc"; fail=1; }
[ "$(marker active)" = "False" ] || { echo "FAIL A: takeover marker not written/closed"; fail=1; }

# B
mkck; echo 0 > "$T/calls"
MODE=work_with_tushare_text SKIP_ACTIVE_CHECK=1 run timeout 60 bash "$T/scripts/auto_resume_daemon.sh" > "$T/outB.txt" 2>&1
grep -q "额度用完" "$T/outB.txt" && { echo "FAIL B: tushare text was taken as a Claude limit"; fail=1; }
grep -q "状态机已更新" "$T/outB.txt" || { echo "FAIL B: progress not recognised"; fail=1; }

# C
mkck; echo 0 > "$T/calls"; mkdir -p "$T/active" && touch "$T/active/session.jsonl"
ACTIVE_GLOB="$T/active" ACTIVE_WAIT=1 run timeout 5 bash "$T/scripts/auto_resume_daemon.sh" > "$T/outC.txt" 2>&1
[ "$(cat "$T/calls")" -eq 0 ] || { echo "FAIL C: launched while interactive orchestrator active"; fail=1; }
grep -q "交互式主控仍在工作" "$T/outC.txt" || { echo "FAIL C: no wait message"; fail=1; }

# D：第一个守护等待中（活跃检查），第二个应因锁退出码 2
mkck
ACTIVE_GLOB="$T/active" ACTIVE_WAIT=1 run timeout 8 bash "$T/scripts/auto_resume_daemon.sh" > "$T/outD1.txt" 2>&1 &
sleep 2
ACTIVE_GLOB="$T/active" ACTIVE_WAIT=1 run timeout 5 bash "$T/scripts/auto_resume_daemon.sh" > "$T/outD2.txt" 2>&1; rc2=$?
wait
[ $rc2 -eq 2 ] && grep -q "another daemon" "$T/outD2.txt" || { echo "FAIL D: second daemon not blocked (rc=$rc2)"; fail=1; }

# E
mkck
CLAUDE_BIN=/nonexistent/claude HOME="$T/nohome" QM_V2_PROJECT="$T" QM_V2_CHECKPOINT="$T/state/refactor_checkpoint.json" \
  timeout 10 bash "$T/scripts/auto_resume_daemon.sh" > "$T/outE.txt" 2>&1; rcE=$?
[ $rcE -eq 4 ] || { echo "FAIL E: missing CLI should exit 4, got $rcE"; fail=1; }

# F：桌面会话 2 小时没动 → 接手 → 额度用完 → 重置后让位期内桌面写了新记录 → 不再起第 2 个会话
mkck; echo 0 > "$T/calls"; rm -rf "$T/stale"; mkdir -p "$T/stale"; touch -d '2 hours ago' "$T/stale/old.jsonl"
( for _ in $(seq 200); do [ -f "$T/state/.daemon_woke" ] && break; sleep 0.1; done; sleep 1; touch "$T/stale/new.jsonl" ) &
ACTIVE_GLOB="$T/stale" ACTIVE_WAIT=1 RESET_GRACE_S=6 YIELD_POLL=1 run timeout 16 bash "$T/scripts/auto_resume_daemon.sh" > "$T/outF.txt" 2>&1
wait
[ "$(cat "$T/calls")" -eq 1 ] || { echo "FAIL F: took over again after reset although desktop resumed (calls=$(cat "$T/calls"))"; fail=1; }
grep -q "桌面会话已恢复" "$T/outF.txt" || { echo "FAIL F: no yield message"; fail=1; }

# G：让位期内桌面没有恢复 → 让位期过后照常接手并完成
mkck; echo 0 > "$T/calls"; rm -rf "$T/stale"; mkdir -p "$T/stale"; touch -d '2 hours ago' "$T/stale/old.jsonl"
ACTIVE_GLOB="$T/stale" ACTIVE_WAIT=1 RESET_GRACE_S=3 YIELD_POLL=1 run timeout 30 bash "$T/scripts/auto_resume_daemon.sh" > "$T/outG.txt" 2>&1
[ "$(cat "$T/calls")" -eq 2 ] && grep -q "先让位" "$T/outG.txt" && grep -q "全部任务已完成" "$T/outG.txt" \
  || { echo "FAIL G: did not take over after the grace period (calls=$(cat "$T/calls"))"; fail=1; }

# H：--stop-session 停掉会话和它的子进程，守护继续运行
mkck; echo 0 > "$T/calls"
MODE=hang SKIP_ACTIVE_CHECK=1 run timeout 40 bash "$T/scripts/auto_resume_daemon.sh" > "$T/outH.txt" 2>&1 &
dpid=$!
if wait_active; then
  cp=$(cat "$T/claude_pid"); ch=$(cat "$T/claude_child")
  [ "$(marker claude_pid)" = "$cp" ] || { echo "FAIL H: marker claude_pid $(marker claude_pid) != $cp"; fail=1; }
  dmn=$(cat "$T/state/daemon.lock.pid")     # 守护本身的进程号（$! 是外面那层子 shell）
  QM_V2_PROJECT="$T" QM_V2_CHECKPOINT="$T/state/refactor_checkpoint.json" bash "$T/scripts/auto_resume_daemon.sh" --stop-session > "$T/outH2.txt" 2>&1
  sleep 0.5
  kill -0 "$cp" 2>/dev/null && { echo "FAIL H: claude still alive"; fail=1; }
  kill -0 "$ch" 2>/dev/null && { echo "FAIL H: claude child still alive"; fail=1; }
  [ "$(marker active)" = "False" ] && marker stopped_by | grep -q "stop-session" || { echo "FAIL H: marker not closed by stop-session"; fail=1; }
  kill -0 "$dmn" 2>/dev/null || { echo "FAIL H: daemon died with the session"; fail=1; }
  kill -TERM "$dmn" 2>/dev/null
  for _ in $(seq 50); do kill -0 "$dmn" 2>/dev/null || break; sleep 0.1; done
  kill -0 "$dmn" 2>/dev/null && { echo "FAIL H: daemon ignored TERM while idle"; fail=1; }
else
  echo "FAIL H: session never became active"; fail=1
fi
wait "$dpid" 2>/dev/null

# I：守护被 TERM 时停掉正在跑的会话并关闭标记
mkck; echo 0 > "$T/calls"
MODE=hang SKIP_ACTIVE_CHECK=1 run timeout 40 bash "$T/scripts/auto_resume_daemon.sh" > "$T/outI.txt" 2>&1 &
dpid=$!
if wait_active; then
  cp=$(cat "$T/claude_pid"); ch=$(cat "$T/claude_child")
  kill -TERM "$(cat "$T/state/daemon.lock.pid")"
  for _ in $(seq 50); do kill -0 "$cp" 2>/dev/null || break; sleep 0.1; done
  wait "$dpid" 2>/dev/null
  kill -0 "$cp" 2>/dev/null && { echo "FAIL I: claude survived daemon TERM"; fail=1; }
  kill -0 "$ch" 2>/dev/null && { echo "FAIL I: claude child survived daemon TERM"; fail=1; }
  [ "$(marker active)" = "False" ] && marker ended_by | grep -q "守护进程退出" || { echo "FAIL I: marker not closed on TERM ($(marker ended_by))"; fail=1; }
  [ -f "$T/state/daemon.lock.pid" ] && { echo "FAIL I: pid file left behind"; fail=1; }
else
  echo "FAIL I: session never became active"; fail=1
fi

# J：守护被强杀后留下 active 的陈旧标记、pid 已被无关进程复用 → --status 提示陈旧，--stop-session 不发信号、只关闭标记
mkck
setsid sleep 300 & other=$!
sleep 0.3
python3 - "$T/state/daemon.takeover.json" "$other" <<'PY'
import json, sys
json.dump({"active": True, "started_at": "2026-10-25T06:21:05+1100", "session_log": "x", "daemon_pid": 1,
           "claude_pid": int(sys.argv[2]), "claude_starttime": "1"}, open(sys.argv[1], "w"))
PY
rm -f "$T/state/daemon.lock.pid"
QM_V2_PROJECT="$T" QM_V2_CHECKPOINT="$T/state/refactor_checkpoint.json" bash "$T/scripts/auto_resume_daemon.sh" --status > "$T/outJ1.txt" 2>&1
grep -q "陈旧标记" "$T/outJ1.txt" || { echo "FAIL J: --status did not flag the stale marker"; fail=1; }
QM_V2_PROJECT="$T" QM_V2_CHECKPOINT="$T/state/refactor_checkpoint.json" bash "$T/scripts/auto_resume_daemon.sh" --stop-session > "$T/outJ2.txt" 2>&1
sleep 0.3
kill -0 "$other" 2>/dev/null || { echo "FAIL J: --stop-session killed an unrelated process that reused the pid"; fail=1; }
grep -q "不发信号" "$T/outJ2.txt" "$T/state/daemon.log" || { echo "FAIL J: no pid-reuse message"; fail=1; }
[ "$(marker active)" = "False" ] || { echo "FAIL J: stale marker not closed"; fail=1; }
kill "$other" 2>/dev/null

# K：守护写 ended 与 --stop-session 写 stopped 并发 100 次，标记不能被抹空（Judge T0.2 r3 N5：修复前 300 次里 14 次变成 {}）
sed -n "/^takeover_mark()/,/^}/p" "$T/scripts/auto_resume_daemon.sh" | sed -n "/<<'PY'/,/^PY$/p" | sed '1d;$d' > "$T/tm.py"
M="$T/state/daemon.takeover.json"; wiped=0
for _ in $(seq 100); do
  printf '%s' '{"active": true, "started_at": "2026-10-25T12:00:00+1100", "session_log": "/x/s.log", "daemon_pid": 1, "claude_pid": 2, "claude_starttime": "3"}' > "$M"
  python3 "$T/tm.py" "$M" ended "/x/s.log" "会话结束 rc=143" 1 "" &
  python3 "$T/tm.py" "$M" stopped "" "交互式主控 --stop-session" 1 "" &
  wait
  grep -q '"session_log"' "$M" || wiped=$((wiped+1))
done
[ "$wiped" -eq 0 ] || { echo "FAIL K: marker wiped $wiped/100 times under concurrent writers"; fail=1; }

[ $fail -eq 0 ] && echo "PASS auto_resume_daemon: A limit→resume→done, B no false limit, C waits while active, D lock, E missing CLI, F yield after reset, G take over after grace, H stop-session, I TERM closes marker, J stale marker / pid reuse, K concurrent marker writes"
exit $fail
