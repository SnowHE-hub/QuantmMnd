"""U23：daily_shadow.sh 的开关。用假 curl、假 python、假 systemctl 跑脚本，比对执行序列。

脚本里的绝对路径全部换到临时目录，换完断言不再有 /home/lenovo：不写真实 data/、~/t030_scratch/logs/daily/，
不向任何 qm-* 单元发信号。基线是改动之前的提交 4fab3f5 里的同一个文件。
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
BASE_COMMIT = "4fab3f5"
SCRIPT = "scripts/line_a/daily_shadow.sh"
TS = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}")
FAKE_PY = """#!/bin/bash
echo "$(basename "$0") $*" >> "$FAKE_LOG"
[ "$1" = "-c" ] && { echo 2026-11-05; exit 0; }
case "$*" in
  *claude_research*) [ -n "${FAKE_CLAUDE_SLEEP:-}" ] && sleep "$FAKE_CLAUDE_SLEEP"; exit "${FAKE_CLAUDE_RC:-0}";;
  *claude_brain*) [ -n "${FAKE_BRAIN_SLEEP:-}" ] && sleep "$FAKE_BRAIN_SLEEP"; exit "${FAKE_BRAIN_RC:-0}";;
  *quantmind.line_a.formal*) exit "${FAKE_FORMAL_RC:-0}";;
esac
exit 0
"""
FAKE_CURL = '#!/bin/bash\necho "curl $*" >> "$FAKE_LOG"\nexit "${FAKE_CURL_RC:-0}"\n'
FAKE_SYSTEMCTL = '#!/bin/bash\necho "systemctl $*" >> "$FAKE_LOG"\nexit 1\n'
FAKE_FLOCK = '#!/bin/bash\necho "flock $*" >> "$FAKE_LOG"\nshift 3\nexec "$@"\n'


def _baseline() -> str:
    return subprocess.run(["git", "show", f"{BASE_COMMIT}:{SCRIPT}"], cwd=REPO, capture_output=True, text=True, check=True).stdout


def _current() -> str:
    return (REPO / SCRIPT).read_text(encoding="utf-8")


def _setup(tmp: Path, text: str, *, marker: bool, sub: tuple[str, str] | None = None) -> tuple[Path, dict]:
    b = tmp / "bin"
    b.mkdir(parents=True)
    for name, body in (("py_quantmind", FAKE_PY), ("py_gpu", FAKE_PY), ("py_qlib", FAKE_PY), ("curl", FAKE_CURL), ("systemctl", FAKE_SYSTEMCTL), ("flock", FAKE_FLOCK)):
        (b / name).write_text(body)
        (b / name).chmod(0o755)
    w = tmp / "W"
    (w / "docs/work/evidence/T-036").mkdir(parents=True)
    (w / "docs/work/evidence/T-036/run_builders_fwd.sh").write_text('echo "builders $*" >> "$FAKE_LOG"\n')
    text = text.replace("/home/lenovo/miniforge3/envs/quantmind/bin/python", f"{b}/py_quantmind") \
        .replace("/home/lenovo/miniforge3/envs/qm-gpu/bin/python", f"{b}/py_gpu") \
        .replace("/home/lenovo/miniforge3/envs/qlib_bakeoff/bin/python", f"{b}/py_qlib") \
        .replace("/home/lenovo/projects/quantmind", str(tmp / "R")).replace("/home/lenovo/projects/qm-t035", str(w)) \
        .replace("/home/lenovo/qm_fwd_root", str(tmp / "fr")).replace("/home/lenovo/t030_scratch", str(tmp / "sc"))
    if sub:
        assert sub[0] in text
        text = text.replace(*sub)
    assert "/home/lenovo" not in text
    (tmp / "sc").mkdir()
    if marker:
        (tmp / "sc/research_claude.json").write_text('{"model": "x", "brain": true}')
    s = tmp / "daily_shadow.sh"
    s.write_text(text)
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH",)}
    env.update(PATH=f"{b}:{env['PATH']}", FAKE_LOG=str(tmp / "exec.log"))
    return s, env


def _go(tmp: Path, text: str, *, marker: bool, curl_rc: int, env_extra: dict | None = None, sub=None) -> dict:
    s, env = _setup(tmp, text, marker=marker, sub=sub)
    env["FAKE_CURL_RC"] = str(curl_rc)
    env.update(env_extra or {})
    p = subprocess.run(["bash", str(s), "2026-11-05", "2026-11-04"], env=env, capture_output=True, text=True, timeout=50)
    st = (tmp / "sc/logs/daily/20261105/status").read_text()
    root = str(tmp)
    return {"rc": p.returncode, "out": p.stdout + p.stderr, "seq": (tmp / "exec.log").read_text().replace(root, "T").splitlines(),
            "status": TS.sub("TS", st).splitlines()}


def _same(a: dict, b: dict) -> None:
    assert a["rc"] == b["rc"] and a["out"] == b["out"]
    assert a["seq"] == b["seq"] and a["status"] == b["status"]


@pytest.mark.parametrize("marker", [False, True])
def test_deepseek_reachable_is_unchanged(tmp_path, marker):
    """DeepSeek 通：标记文件有没有都和改动前逐项相同，Claude 不运行，formal 带大脑。"""
    a = _go(tmp_path / "base", _baseline(), marker=False, curl_rc=0)
    b = _go(tmp_path / "new", _current(), marker=marker, curl_rc=0)
    _same(a, b)
    assert not any("claude_research" in x or "claude_brain" in x for x in b["seq"])
    assert any("quantmind.line_a.pipeline research" in x for x in b["seq"])
    assert any("--with-brain" in x for x in b["seq"])


def test_marker_absent_is_unchanged_when_deepseek_down(tmp_path):
    a = _go(tmp_path / "base", _baseline(), marker=False, curl_rc=7)
    b = _go(tmp_path / "new", _current(), marker=False, curl_rc=7)
    _same(a, b)
    assert not any("claude_research" in x or "claude_brain" in x or "pipeline research" in x for x in b["seq"])


def test_marker_present_only_appends_steps_at_the_end(tmp_path):
    """DeepSeek 不通 + 标记文件：formal、ledger 与现在相同，formal 不带大脑；末尾先研究、后大脑，都排在 ledger 之后。"""
    a = _go(tmp_path / "base", _baseline(), marker=False, curl_rc=7)
    b = _go(tmp_path / "new", _current(), marker=True, curl_rc=7)
    assert b["rc"] == 0 and b["seq"][:-2] == a["seq"]
    assert "quantmind.line_a.claude_research --as-of 2026-11-05 --data-root T/R --marker T/sc/research_claude.json" in b["seq"][-2]
    assert "quantmind.line_a.claude_brain --as-of 2026-11-05 --data-root T/R --marker T/sc/research_claude.json" in b["seq"][-1]
    assert b["seq"][-1].startswith("py_gpu -u -m") and b["seq"][-2].startswith("py_gpu -u -m")
    assert not any("--with-brain" in x or "pipeline research" in x for x in b["seq"])
    assert b["status"][:len(a["status"])] == a["status"]
    assert b["status"][len(a["status"]):] == ["research_claude start TS", "research_claude exit 0 TS (soft)", "brain_claude start TS", "brain_claude exit 0 TS (soft)"]


@pytest.mark.parametrize("rc", [1, 3, 137])
def test_claude_failure_does_not_touch_production(tmp_path, rc):
    a = _go(tmp_path / "base", _baseline(), marker=False, curl_rc=7)
    b = _go(tmp_path / "new", _current(), marker=True, curl_rc=7, env_extra={"FAKE_CLAUDE_RC": str(rc)})
    assert b["rc"] == 0 and b["seq"][:-2] == a["seq"]
    assert f"research_claude exit {rc} TS (soft)" in b["status"] and "brain_claude exit 0 TS (soft)" in b["status"]
    assert "ALL DONE TS" in b["status"] and not any(x.startswith("STOP") for x in b["status"])     # cron 看 ALL DONE 判定 FAILED


def test_claude_timeout_is_bounded_and_soft(tmp_path):
    b = _go(tmp_path, _current(), marker=True, curl_rc=7, env_extra={"FAKE_CLAUDE_SLEEP": "30"}, sub=("timeout -k 60 3300", "timeout -k 1 1"))
    assert b["rc"] == 0 and "research_claude exit 124 TS (soft)" in b["status"]
    assert b["seq"][-3].startswith("py_gpu -u -m quantmind.line_a.ledger build")


@pytest.mark.parametrize("text", ["{}", '{"brain": false}', '{"model": "x"}', 'not json'])
def test_marker_without_brain_true_starts_no_brain_process(tmp_path, text):
    a = _go(tmp_path / "base", _baseline(), marker=False, curl_rc=7)
    b = _go(tmp_path / "new", _current(), marker=True, curl_rc=7, sub=("[ -f \"$CM\" ] && CLAUDE_RESEARCH=1", f"printf '%s' '{text}' > \"$CM\"; [ -f \"$CM\" ] && CLAUDE_RESEARCH=1"))
    assert b["rc"] == 0 and b["seq"][:-1] == a["seq"] and "claude_research" in b["seq"][-1]
    assert not any("claude_brain" in x for x in b["seq"])
    assert not any(x.startswith("brain_claude") for x in b["status"])


@pytest.mark.parametrize("rc", [1, 3, 137])
def test_brain_failure_does_not_touch_production(tmp_path, rc):
    a = _go(tmp_path / "base", _baseline(), marker=False, curl_rc=7)
    b = _go(tmp_path / "new", _current(), marker=True, curl_rc=7, env_extra={"FAKE_BRAIN_RC": str(rc)})
    assert b["rc"] == 0 and b["seq"][:-2] == a["seq"]
    assert f"brain_claude exit {rc} TS (soft)" in b["status"]
    assert "ALL DONE TS" in b["status"] and not any(x.startswith("STOP") for x in b["status"])


def test_brain_timeout_is_bounded_and_soft(tmp_path):
    b = _go(tmp_path, _current(), marker=True, curl_rc=7, env_extra={"FAKE_BRAIN_SLEEP": "30"}, sub=("timeout -k 60 1200", "timeout -k 1 1"))
    assert b["rc"] == 0 and "brain_claude exit 124 TS (soft)" in b["status"]


def test_formal_failure_still_runs_ledger_and_claude(tmp_path):
    b = _go(tmp_path, _current(), marker=True, curl_rc=7, env_extra={"FAKE_FORMAL_RC": "1"})
    assert "formal exit 1 TS (soft)" in b["status"] and "ledger exit 0 TS (soft)" in b["status"] and "research_claude exit 0 TS (soft)" in b["status"]


def test_rerun_skips_finished_claude_step(tmp_path):
    s, env = _setup(tmp_path, _current(), marker=True)
    env["FAKE_CURL_RC"] = "7"
    for _ in range(2):
        subprocess.run(["bash", str(s), "2026-11-05", "2026-11-04"], env=env, capture_output=True, text=True, timeout=50, check=True)
    log = (tmp_path / "exec.log").read_text().splitlines()
    assert sum("claude_research" in x for x in log) == 1 and sum("claude_brain" in x for x in log) == 1
    st = (tmp_path / "sc/logs/daily/20261105/status").read_text()
    assert "research_claude skip (done)" in st and "brain_claude skip (done)" in st


def test_marker_path_lives_under_scratch_and_switch_is_a_file_test():
    t = _current()
    assert "CM=/home/lenovo/t030_scratch/research_claude.json" in t and '[ -f "$CM" ] && CLAUDE_RESEARCH=1' in t
    i = t.index("else\n  echo \"research skipped")
    j = t.index("\nfi\n", i)
    assert '[ -f "$CM" ]' in t[i:j]                              # 只在“不通”分支里判断


def test_only_additions_relative_to_baseline():
    """基线的每一行都按原顺序留着：U23 这次改动（提交 8021dad）只是加行。之后的改动由 test_line_a_reliability.py 比对。"""
    new = subprocess.run(["git", "show", f"8021dad:{SCRIPT}"], cwd=REPO, capture_output=True, text=True, check=True).stdout.splitlines()
    it = iter(new)
    assert all(line in it for line in _baseline().splitlines())
    assert len(new) - len(_baseline().splitlines()) == 7
