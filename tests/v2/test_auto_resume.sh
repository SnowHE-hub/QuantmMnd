#!/bin/bash
# 续跑守护进程的干跑测试（假 claude 程序，不消耗额度）：
#  A. 第 1 次额度用完（epoch 重置）→ 第 2 次干活并通过任务级验收 → 全部完成后退出；第 2 次在重置时刻之后才启动
#  B. 会话有进展但输出里有 Tushare 限流字样 → 不能当成额度用完（Judge P0.1 S1）
#  C. 交互式主控活跃时只等待、不起会话
#  D. 两个守护进程：第二个拿不到锁（真实并发）
#  E. CLI 不存在时报错退出，不空转（Judge P0.1 M2）
set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
fail=0
mkdir -p "$T/state" "$T/scripts/v2" "$T/docs"
cp "$HERE/scripts/v2/checkpoint.py" "$HERE/scripts/v2/limit_parse.py" "$T/scripts/v2/"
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
}
# 假 claude：MODE=limit_then_work（A）/ work_with_tushare_text（B）
cat > "$T/fake_claude" <<EOF
#!/bin/bash
n=\$(cat "$T/calls" 2>/dev/null || echo 0); n=\$((n+1)); echo \$n > "$T/calls"
echo "\$(date +%s) \$*" >> "$T/argv"
finish() {
python3 - "$T/state/refactor_checkpoint.json" "$T/docs/judge.md" <<'PY'
import json, sys
p, rep = sys.argv[1:3]; d = json.load(open(p))
t = d["epics"][0]["phases"][0]["tasks"][0]
t["judge"] = {"verdict": "pass", "report": rep}; t["status"] = "completed"; d["updated_at"] = "t1"
json.dump(d, open(p, "w"))
PY
}
if [ "\${MODE:-limit_then_work}" = "work_with_tushare_text" ]; then
  finish; echo "tushare rate limit hit, quota exceeded, resets at 23:59"; exit 0
fi
if [ \$n -eq 1 ]; then
  r=\$(( \$(date +%s) + 4 )); echo \$r > "$T/reset_at"
  echo "Claude AI usage limit reached|\$r"; exit 1
fi
finish; echo "did work"
EOF
chmod +x "$T/fake_claude"
run() { CLAUDE_BIN="$T/fake_claude" QM_V2_PROJECT="$T" QM_V2_CHECKPOINT="$T/state/refactor_checkpoint.json" POLL_SECONDS=2 "$@"; }

# A
mkck; echo 0 > "$T/calls"; : > "$T/argv"
SKIP_ACTIVE_CHECK=1 run timeout 120 bash "$T/scripts/auto_resume_daemon.sh" > "$T/outA.txt" 2>&1; rc=$?
[ "$(cat "$T/calls")" -eq 2 ] || { echo "FAIL A: expected 2 sessions, got $(cat "$T/calls")"; fail=1; }
t2=$(sed -n 2p "$T/argv" | cut -d' ' -f1); ra=$(cat "$T/reset_at")
[ "$t2" -ge "$ra" ] || { echo "FAIL A: second session at $t2 before reset $ra"; fail=1; }
grep -q "RESUME-MARKER" "$T/argv" || { echo "FAIL A: resume prompt not passed"; fail=1; }
grep -q "全部任务已完成" "$T/outA.txt" || { echo "FAIL A: did not stop on completion"; fail=1; }
[ $rc -eq 0 ] || { echo "FAIL A: rc=$rc"; fail=1; }
[ -f "$T/state/daemon.takeover.json" ] && grep -q '"active": false' "$T/state/daemon.takeover.json" || { echo "FAIL A: takeover marker not written/closed"; fail=1; }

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

[ $fail -eq 0 ] && echo "PASS auto_resume_daemon: A limit→resume→done, B no false limit, C waits while active, D lock, E missing CLI"
exit $fail
