"""P0.1 基础设施的单元测试：额度解析、状态机验收闸门与并发、V2 写接口防护（Judge P0.1 的返工项）。"""
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
import limit_parse as lp  # noqa: E402


# ---------------------------------------------------------------- 额度解析
def _at(h, m=0):
    return datetime.now().replace(hour=h, minute=m, second=0, microsecond=0).timestamp()


def test_epoch_message():
    now = time.time()
    kind, w = lp.parse(f"some output\nClaude AI usage limit reached|{int(now) + 600}", now)
    assert kind == "limit" and 600 <= w <= 600 + lp.BUFFER_S + 1


def test_tushare_rate_limit_is_not_claude_limit():
    assert lp.parse("tushare rate limit hit, quota exceeded, resets at 23:59", time.time()) == ("none", None)


def test_hit_your_limit_with_clock_and_tz():
    now = _at(1, 0)
    kind, w = lp.parse("You've hit your limit · resets 3am (Australia/Sydney)", now)
    assert kind == "limit" and 2 * 3600 <= w <= 2 * 3600 + lp.BUFFER_S + 60


def test_just_after_reset_does_not_sleep_a_day():
    now = _at(3, 4)                                     # 03:04 看到 "resets 3am"：已经重置，不要等到明天
    kind, w = lp.parse("5-hour limit reached ∙ resets 3am", now)
    assert kind == "limit" and w <= lp.BUFFER_S


def test_long_past_clock_means_tomorrow():
    now = _at(10, 0)
    kind, w = lp.parse("5-hour limit reached ∙ resets 3am", now)
    assert kind == "limit" and 16 * 3600 <= w <= 17 * 3600 + lp.BUFFER_S


def test_resets_in_and_month_day():
    now = time.time()
    assert lp.parse("Claude usage limit reached. resets in 2h 13m", now)[1] >= 2 * 3600 + 13 * 60
    d = datetime.fromtimestamp(now)
    k, w = lp.parse(f"weekly limit reached · resets {d.strftime('%b')} {d.day} at 11pm", _at(20, 0))
    assert k == "limit" and 2.9 * 3600 <= w <= 3 * 3600 + lp.BUFFER_S + 1


def test_limit_without_time():
    assert lp.parse("Claude AI usage limit reached", time.time()) == ("limit", None)


def test_impossible_month_day_is_ignored_not_raised():
    assert lp.parse("weekly limit reached · resets Feb 30 at 11pm", time.time()) == ("limit", None)


# ---------------------------------------------------------------- 状态机
def _ck(tmp_path):
    d = {"version": 1, "updated_at": None, "resume_prompt": "x",
         "epics": [{"id": "E", "title": "e", "phases": [{"id": "P", "title": "p", "judge": None, "tasks": [
             {"id": f"T{i}", "title": "t", "status": "pending", "assigned_subagent": "a", "acceptance_criteria": [],
              "git_commit": None, "resume_context": "", "depends_on": []} for i in range(3)]}]}]}
    p = tmp_path / "ck.json"
    p.write_text(json.dumps(d), encoding="utf-8")
    return p


def _run(p, *args):
    env = dict(os.environ, QM_V2_CHECKPOINT=str(p), QM_V2_JUDGE_DIR=str(p.parent / "judge"))
    return subprocess.run([sys.executable, str(ROOT / "scripts/v2/checkpoint.py"), *args], env=env, capture_output=True, text=True)


def _report(tmp_path, name="r.md"):
    rep = tmp_path / "judge" / name
    rep.parent.mkdir(exist_ok=True)
    rep.write_text("ok")
    return rep


def test_completed_requires_task_level_judge(tmp_path):
    p = _ck(tmp_path)
    assert _run(p, "set", "T0", "completed").returncode != 0           # 没有验收不能完成
    rep = _report(tmp_path)
    assert _run(p, "set", "T0", "verifying").returncode == 0
    assert _run(p, "judge", "T0", "pass", "--report", str(rep)).returncode == 0
    assert _run(p, "set", "T0", "completed").returncode == 0
    assert _run(p, "set", "T1", "completed").returncode != 0           # 同阶段的其他任务不能借用 T0 的结论
    assert _run(p, "validate").returncode == 0
    _run(p, "set", "T0", "rework")                                        # 退回后结论清除
    assert "judge" not in [t for t in json.loads(p.read_text())["epics"][0]["phases"][0]["tasks"] if t["id"] == "T0"][0]
    d = json.loads(p.read_text())                                         # 手工改成 completed 也会被 validate 抓到
    d["epics"][0]["phases"][0]["tasks"][1]["status"] = "completed"
    p.write_text(json.dumps(d))
    assert _run(p, "validate").returncode == 1


def test_judge_rejects_bad_verdict_and_missing_report(tmp_path):
    p = _ck(tmp_path)
    _run(p, "set", "T0", "verifying")
    assert _run(p, "judge", "T0", "maybe", "--report", "x.md").returncode != 0
    assert _run(p, "judge", "T0", "pass", "--report", str(tmp_path / "judge" / "nope.md")).returncode != 0


def test_judge_only_on_verifying_and_only_reports_in_judge_dir(tmp_path):
    """Judge P0.1 r2 低项：结论只能记在 verifying 任务上；仓库外 / judge 目录外的已有文件不能当报告；verifying 清除旧结论."""
    p = _ck(tmp_path)
    rep = _report(tmp_path)
    outside = tmp_path / "elsewhere.md"
    outside.write_text("x")
    assert _run(p, "judge", "T0", "pass", "--report", str(rep)).returncode != 0          # pending
    _run(p, "set", "T0", "verifying")
    assert _run(p, "judge", "T0", "pass", "--report", str(outside)).returncode != 0      # judge 目录外
    assert _run(p, "judge", "T0", "pass", "--report", str(tmp_path / "judge" / ".." / "elsewhere.md")).returncode != 0
    assert _run(p, "judge", "T0,T1", "pass", "--report", str(rep)).returncode != 0       # T1 不是 verifying：整批拒绝
    assert "judge" not in json.loads(p.read_text())["epics"][0]["phases"][0]["tasks"][0]
    assert _run(p, "judge", "T0", "pass", "--report", str(rep)).returncode == 0
    _run(p, "set", "T0", "verifying")                                                     # 重新进入验收：旧结论清除
    assert "judge" not in json.loads(p.read_text())["epics"][0]["phases"][0]["tasks"][0]
    assert _run(p, "set", "T0", "completed").returncode != 0


def test_validate_cycle_and_missing_id(tmp_path):
    p = _ck(tmp_path)
    d = json.loads(p.read_text())
    ts = d["epics"][0]["phases"][0]["tasks"]
    ts[0]["depends_on"], ts[1]["depends_on"] = ["T1"], ["T0"]
    ts.append({"title": "no id"})
    p.write_text(json.dumps(d))
    out = _run(p, "validate").stdout
    assert "dependency cycle" in out and "task without id" in out


def test_concurrent_sets_do_not_lose_updates(tmp_path):
    p = _ck(tmp_path)
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(lambda i: _run(p, "set", f"T{i % 3}", "in_progress", "--note", f"n{i}"), range(24)))
    d = json.loads(p.read_text())
    n_hist = sum(len(t.get("history", [])) for t in d["epics"][0]["phases"][0]["tasks"])
    assert n_hist == 24


# ---------------------------------------------------------------- V2 写接口防护
@pytest.fixture(scope="module")
def client():
    from fastapi import APIRouter
    from fastapi.testclient import TestClient

    from quantmind.line_a.api_server import app
    from quantmind.v2 import api as v2api
    r = APIRouter()

    @r.post("/api/v2/_probe")
    def probe() -> dict:
        return {"ok": True}

    @r.get("/api/v2/_probe")
    def probe_get() -> dict:
        return {"ok": True}
    v2api.include(app, r)          # 和 mount() 同一条注入路径（10-25 之前测试自己注入，漏掉了 mount 里的 422）
    return TestClient(app)


def test_write_needs_local_header(client):
    assert client.post("/api/v2/_probe").status_code == 403
    assert client.post("/api/v2/_probe", headers={"X-QM-Local": "1"}).status_code == 200
    assert client.get("/api/v2/_probe").status_code == 200


def test_evil_origin_rejected(client):
    r = client.post("/api/v2/_probe", headers={"X-QM-Local": "1", "Origin": "http://evil.example"})
    assert r.status_code == 403
    assert client.post("/api/v2/_probe", headers={"X-QM-Local": "1", "Origin": "http://localhost:5173"}).status_code == 200


def test_foreign_host_rejected(client):
    assert client.get("/api/health", headers={"Host": "attacker.example"}).status_code == 400
    assert client.get("/api/v2/health").status_code == 200


def test_mount_path_on_fresh_app_get_200_and_guarded_post():
    """真实的 include()（mount 用的同一个函数），在新建的 app 上：GET 200（不是 422），写请求受防护."""
    from fastapi import APIRouter, FastAPI
    from fastapi.testclient import TestClient

    from quantmind.v2 import api as v2api
    app, r = FastAPI(), APIRouter()

    @r.get("/api/v2/_p2")
    def g() -> dict:
        return {"ok": True}

    @r.post("/api/v2/_p2")
    def p() -> dict:
        return {"ok": True}
    v2api.include(app, r)
    c = TestClient(app)
    assert c.get("/api/v2/_p2").status_code == 200
    assert c.post("/api/v2/_p2").status_code == 403
    assert c.post("/api/v2/_p2", headers={"X-QM-Local": "1"}).status_code == 200
