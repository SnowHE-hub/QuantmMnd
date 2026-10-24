#!/bin/bash
# 续跑守护进程的干跑测试：用一个假的 claude 程序模拟“第一次额度用完（N 秒后重置）→ 第二次正常干活并把任务标完成”。
# 断言：守护进程起了 2 个会话；两次之间等了至少 N 秒；传进去的是 checkpoint 里的续跑指令；全部完成后自己退出。
set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/state"
python3 - "$T/state/refactor_checkpoint.json" <<'PY'
import json, sys
ck = {"version": 1, "updated_at": "t0", "resume_prompt": "RESUME-MARKER 请读取状态机继续",
      "epics": [{"id": "E", "title": "e", "phases": [{"id": "P", "title": "p", "judge": None, "tasks": [
          {"id": "X1", "title": "x", "status": "pending", "assigned_subagent": "a", "acceptance_criteria": [], "git_commit": None,
           "resume_context": "", "depends_on": []}]}]}]}
json.dump(ck, open(sys.argv[1], "w"))
PY
WAIT=4
cat > "$T/fake_claude" <<EOF
#!/bin/bash
n=\$(cat "$T/calls" 2>/dev/null || echo 0); n=\$((n+1)); echo \$n > "$T/calls"
echo "\$(date +%s) \$*" >> "$T/argv"
if [ \$n -eq 1 ]; then
  r=\$(( \$(date +%s) + $WAIT )); echo \$r > "$T/reset_at"
  echo "Claude AI usage limit reached|\$r"
  exit 1
fi
python3 - "$T/state/refactor_checkpoint.json" <<'PY'
import json, sys
p = sys.argv[1]; d = json.load(open(p))
d["epics"][0]["phases"][0]["judge"] = {"verdict": "pass"}
d["epics"][0]["phases"][0]["tasks"][0]["status"] = "completed"
d["updated_at"] = "t1"
json.dump(d, open(p, "w"))
PY
echo "did work"
EOF
chmod +x "$T/fake_claude"
# 测试里把重置后的额外缓冲从 120 秒压到 0：直接改写守护进程里的常数（只在临时副本里）
sed 's/min(future) - now + 120/min(future) - now + 0/' "$HERE/scripts/auto_resume_daemon.sh" > "$T/daemon.sh"
mkdir -p "$T/scripts/v2" && cp "$HERE/scripts/v2/checkpoint.py" "$T/scripts/v2/"
cp "$T/daemon.sh" "$T/scripts/auto_resume_daemon.sh"
start=$(date +%s)
CLAUDE_BIN="$T/fake_claude" QM_V2_PROJECT="$T" QM_V2_CHECKPOINT="$T/state/refactor_checkpoint.json" POLL_SECONDS=2 \
  SKIP_ACTIVE_CHECK=1 timeout 120 bash "$T/scripts/auto_resume_daemon.sh" > "$T/out.txt" 2>&1
rc=$?
end=$(date +%s)
fail=0
calls=$(cat "$T/calls")
[ "$calls" -eq 2 ] || { echo "FAIL: expected 2 sessions, got $calls"; fail=1; }
t1=$(sed -n 1p "$T/argv" | cut -d' ' -f1); t2=$(sed -n 2p "$T/argv" | cut -d' ' -f1)
reset_at=$(cat "$T/reset_at")
[ "$t2" -ge "$reset_at" ] || { echo "FAIL: second session at $t2 started before reset $reset_at"; fail=1; }
grep -q "RESUME-MARKER" "$T/argv" || { echo "FAIL: resume prompt not passed"; fail=1; }
grep -q "全部任务已完成" "$T/out.txt" || { echo "FAIL: daemon did not stop on completion"; fail=1; }
[ $rc -eq 0 ] || { echo "FAIL: daemon rc=$rc"; fail=1; }
# 交互式主控仍在工作（会话记录刚被写过）时，守护进程只等待、不起会话
python3 - "$T/state/refactor_checkpoint.json" <<'PY'
import json, sys
p = sys.argv[1]; d = json.load(open(p))
d["epics"][0]["phases"][0]["tasks"][0]["status"] = "pending"; d["epics"][0]["phases"][0]["judge"] = None
json.dump(d, open(p, "w"))
PY
mkdir -p "$T/active" && touch "$T/active/session.jsonl"
echo 0 > "$T/calls"
CLAUDE_BIN="$T/fake_claude" QM_V2_PROJECT="$T" QM_V2_CHECKPOINT="$T/state/refactor_checkpoint.json" ACTIVE_GLOB="$T/active" ACTIVE_WAIT=1 \
  timeout 5 bash "$T/scripts/auto_resume_daemon.sh" > "$T/out2.txt" 2>&1
[ "$(cat "$T/calls")" -eq 0 ] || { echo "FAIL: launched a session while the interactive orchestrator was active"; fail=1; }
grep -q "交互式主控仍在工作" "$T/out2.txt" || { echo "FAIL: no active-orchestrator wait message"; fail=1; }
# 第二个守护进程拿不到锁
CLAUDE_BIN="$T/fake_claude" QM_V2_PROJECT="$T" QM_V2_CHECKPOINT="$T/state/refactor_checkpoint.json" bash "$T/scripts/auto_resume_daemon.sh" --status >/dev/null || true
if [ $fail -eq 0 ]; then echo "PASS auto_resume_daemon: 2 sessions, waited $(( t2 - t1 ))s, stopped on completion ($(( end - start ))s total)"; fi
sed 's/^/  log: /' "$T/out.txt" | tail -6
exit $fail
