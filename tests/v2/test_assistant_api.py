"""V2 S1：/api/v2/assistant/*——经 quantmind.v2.api.include 挂载（集中写防护），输入校验，错误如实返回."""
from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from quantmind.line_a.harness.llm import TLSInterceptionError
from quantmind.v2.api import assistant as aapi
from quantmind.v2.api import include
from quantmind.v2.assistant import engine as en

LOCAL = {"X-QM-Local": "1"}
OK = {"content": json.dumps({"as_of": "2026-10-23", "tickers": ["600000.SH"], "answer": "数据里没有更多信息。", "claims": []},
                            ensure_ascii=False)}


@pytest.fixture
def make_client(tmp_path, make_ref, assistant_sources, scripted, monkeypatch):
    monkeypatch.setenv(en.ENV_DIR, str(tmp_path / "assistant"))

    def make(replies):
        tr = scripted(replies)
        app = FastAPI()
        include(app, aapi.router)
        app.dependency_overrides[aapi.get_deps] = lambda: en.AskDeps(
            cfg=en.load_cfg(), ref=make_ref(), sources_fn=assistant_sources, transport=tr, base_dir=tmp_path / "assistant")
        return TestClient(app), tr
    return make


def test_ask_requires_x_qm_local(make_client):
    c, tr = make_client([OK])
    assert c.post("/api/v2/assistant/ask", json={"question": "600000.SH 怎么样"}).status_code == 403
    r = c.post("/api/v2/assistant/ask", json={"question": "600000.SH 怎么样"}, headers=LOCAL)
    assert r.status_code == 200 and r.json()["status"] == "ok" and len(tr.bodies) == 1


@pytest.mark.parametrize("body,field", [({"question": 1}, "question"), ({"question": "x", "tickers": "600000.SH"}, "tickers"),
                                        ({"question": "x", "as_of": "2026-13-45"}, "as_of"),
                                        ({"question": "x", "include_holdings": "yes"}, "include_holdings"),
                                        ({"question": "x", "hack": 1}, "hack")])
def test_input_validation_422(make_client, body, field):
    c, tr = make_client([])
    r = c.post("/api/v2/assistant/ask", json=body, headers=LOCAL)
    assert r.status_code == 422 and r.json()["detail"]["errors"][0]["field"] == field and tr.bodies == []


def test_non_json_and_remote_client_rejected(make_client):
    c, _ = make_client([])
    assert c.post("/api/v2/assistant/ask", content="question=x", headers=LOCAL | {
        "Content-Type": "application/x-www-form-urlencoded"}).status_code == 415
    remote = TestClient(c.app, client=("10.0.0.9", 1234))
    assert remote.get("/api/v2/assistant/budget").status_code == 403


def test_privacy_refusal_and_budget_refusal(make_client, tmp_path):
    c, tr = make_client([])
    r = c.post("/api/v2/assistant/ask", json={"question": "我持有 600000.SH 1000 股成本 9.8 元"}, headers=LOCAL)
    assert r.status_code == 422 and tr.bodies == []
    d = tmp_path / "assistant" / "ledger"
    d.mkdir(parents=True)
    (d / f"{en.bj_today()}.jsonl").write_text(json.dumps({"cost_rmb": 999.0}) + "\n", encoding="utf-8")
    r = c.post("/api/v2/assistant/ask", json={"question": "600000.SH 怎么样"}, headers=LOCAL)
    assert r.status_code == 429 and "已用完" in r.json()["detail"]["errors"][0]["msg"]
    b = c.get("/api/v2/assistant/budget").json()
    assert b["remaining_rmb"] == 0 and b["spent_rmb"] == 999.0


@pytest.mark.parametrize("err,code,text", [(RuntimeError("LLM request failed: HTTP 500 boom"), 502, "HTTP 500"),
                                           (RuntimeError("DEEPSEEK_API_KEY is not set"), 503, "密钥"),
                                           (TLSInterceptionError("TLS certificate verification failed"), 502, "certificate")])
def test_model_errors_are_reported(make_client, err, code, text):
    c, _ = make_client([err])
    r = c.post("/api/v2/assistant/ask", json={"question": "600000.SH 怎么样"}, headers=LOCAL)
    assert r.status_code == code and text in json.dumps(r.json(), ensure_ascii=False)


def test_mounted_by_real_mount(monkeypatch):
    import quantmind.v2.api as v2api
    monkeypatch.setattr(v2api, "_DONE", False)
    monkeypatch.setattr(v2api, "MOUNTED", {})
    app = FastAPI()
    assert v2api.mount(app)["assistant"] == "ok"
    paths = {r.path for r in app.routes}
    assert {"/api/v2/assistant/ask", "/api/v2/assistant/budget"} <= paths
