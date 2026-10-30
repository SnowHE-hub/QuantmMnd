"""无人值守会话（QM_V2_UNATTENDED=1）不能记验收结论、不能标 completed（10-26 17:34 事件）."""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _ck(tmp_path):
    d = {"version": 1, "updated_at": None, "resume_prompt": "x",
         "epics": [{"id": "E", "title": "e", "phases": [{"id": "P", "title": "p", "judge": None, "tasks": [
             {"id": "T0", "title": "t", "status": "verifying", "assigned_subagent": "a", "acceptance_criteria": [],
              "git_commit": None, "resume_context": "", "depends_on": []}]}]}]}
    p = tmp_path / "ck.json"
    p.write_text(json.dumps(d), encoding="utf-8")
    (tmp_path / "judge").mkdir()
    (tmp_path / "judge" / "r.md").write_text("ok")
    return p


def _run(p, unattended, *args):
    env = dict(os.environ, QM_V2_CHECKPOINT=str(p), QM_V2_JUDGE_DIR=str(p.parent / "judge"))
    env.pop("QM_V2_UNATTENDED", None)
    if unattended:
        env["QM_V2_UNATTENDED"] = "1"
    return subprocess.run([sys.executable, str(ROOT / "scripts/v2/checkpoint.py"), *args], env=env, capture_output=True, text=True)


def test_unattended_cannot_judge_or_complete(tmp_path):
    p = _ck(tmp_path)
    rep = str(tmp_path / "judge" / "r.md")
    r = _run(p, True, "judge", "T0", "pass", "--report", rep)
    assert r.returncode != 0 and "unattended" in r.stderr
    assert "judge" not in json.loads(p.read_text())["epics"][0]["phases"][0]["tasks"][0]
    assert _run(p, False, "judge", "T0", "pass", "--report", rep).returncode == 0      # 交互式主控可以
    assert _run(p, True, "set", "T0", "completed").returncode != 0
    assert json.loads(p.read_text())["epics"][0]["phases"][0]["tasks"][0]["status"] == "verifying"
    assert _run(p, True, "set", "T0", "in_progress").returncode == 0                   # 其他状态照常
