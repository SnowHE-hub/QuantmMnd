"""V2 U14：助手与持仓接口的响应一律 Cache-Control: no-store（含错误响应）；/ask 的 evidence_versions 摘要（只有编号、公告日、
superseded_by、原因，不带数值）。离线：替身 LLM、合成数据源、临时库。"""
from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from quantmind.v2.api import assistant as aapi
from quantmind.v2.api import holdings as hapi
from quantmind.v2.api import include
from quantmind.v2.assistant import engine as en

LOCAL = {"X-QM-Local": "1"}
T = "600000.SH"
OLD, NEW = f"tushare:income:{T}:20250930:20251030", f"tushare:income:{T}:20250930:20251115"


def final(answer, claims):
    return {"content": json.dumps({"as_of": "2026-10-23", "tickers": [T], "answer": answer, "claims": claims}, ensure_ascii=False)}


class TwoVersionTools:
    """同一期利润表两个公告日（10-30 首发、11-15 更正）：版本化后只给更正版，首发版进 superseded（不带数值）。"""

    def financial_snapshot(self, ticker, periods=4):
        rec = lambda eid, ann, v: {"evidence_id": eid, "end_date": "20250930", "ann_date": ann, "n_income_attr_p": v,  # noqa: E731
                                   "_units": {"n_income_attr_p": "元"}}
        return {"ticker": ticker, "tables": {"income": [rec(OLD, "20251030", 12340000000.0), rec(NEW, "20251115", 12350000000.0)]}}

    def forecasts_and_express(self, ticker):
        return {"ticker": ticker, "forecasts": [], "express": []}


class DroppedFilterStore:
    """账户过滤被丢的持仓库：list_lots 不管账户，返回全库的行（U5 断言应拒绝提问，500）。"""

    def list_accounts(self):
        return [{"id": 1, "name": "甲账户"}, {"id": 2, "name": "乙账户"}]

    def list_lots(self, account):
        return [{"id": 1, "account_id": 1, "ticker": T, "shares": 100, "price": 10.0},
                {"id": 2, "account_id": 2, "ticker": "300750.SZ", "shares": 100, "price": 200.0}]


@pytest.fixture
def make_client(tmp_path, make_ref, assistant_sources, scripted, monkeypatch):
    monkeypatch.setenv(en.ENV_DIR, str(tmp_path / "assistant"))

    def make(replies, sources=None, store_fn=None):
        tr = scripted(replies)
        app = FastAPI()
        include(app, aapi.router)
        app.dependency_overrides[aapi.get_deps] = lambda: en.AskDeps(
            cfg=en.load_cfg(), ref=make_ref(), sources_fn=sources or assistant_sources, transport=tr,
            base_dir=tmp_path / "assistant", store_fn=store_fn)
        return TestClient(app), tr
    return make


def _no_store(r) -> bool:
    return r.headers.get("cache-control") == "no-store"


def test_assistant_responses_are_no_store_including_errors(make_client):
    ok = final("数据里没有更多信息。", [])
    c, tr = make_client([ok])
    r200 = c.post("/api/v2/assistant/ask", json={"question": "600000.SH 怎么样"}, headers=LOCAL)
    r422p = c.post("/api/v2/assistant/ask", json={"question": "我持有 600000.SH 1000 股成本 9.8 元"}, headers=LOCAL)   # 隐私拦截
    r422v = c.post("/api/v2/assistant/ask", json=["不是对象"], headers=LOCAL)                                    # 请求体校验
    r422f = c.post("/api/v2/assistant/ask", json={"question": 1}, headers=LOCAL)                                # 字段校验
    r403 = c.post("/api/v2/assistant/ask", json={"question": "x"})                                               # 集中写防护
    r415 = c.post("/api/v2/assistant/ask", content="question=x", headers=LOCAL | {"Content-Type": "text/plain"})
    rb = c.get("/api/v2/assistant/budget")
    got = {"200": r200, "422 隐私": r422p, "422 校验": r422v, "422 字段": r422f, "403": r403, "415": r415, "budget": rb}
    assert [r.status_code for r in got.values()] == [200, 422, 422, 422, 403, 415, 200]
    assert {k: r.headers.get("cache-control") for k, r in got.items() if not _no_store(r)} == {}
    assert len(tr.bodies) == 1


def test_assistant_500_filter_not_applied_is_no_store(make_client):
    c, tr = make_client([], store_fn=DroppedFilterStore)
    r = c.post("/api/v2/assistant/ask", json={"question": "大盘怎么样"}, headers=LOCAL)
    assert r.status_code == 500 and "过滤" in json.dumps(r.json(), ensure_ascii=False) and _no_store(r) and tr.bodies == []


def test_holdings_responses_are_no_store(tmp_path, monkeypatch):
    monkeypatch.setenv("QM_V2_HOLDINGS_DB", str(tmp_path / "h.sqlite"))
    app = FastAPI()
    include(app, hapi.router)
    c = TestClient(app)
    r_empty = c.get("/api/v2/holdings/accounts")                                      # 库还不存在：空列表
    r_new = c.post("/api/v2/holdings/accounts", headers=LOCAL, json={"name": "测试账户", "style_preference": "均衡", "capital": 123456})
    r_list = c.get("/api/v2/holdings/accounts")                                       # 带本金
    r_404 = c.get("/api/v2/holdings/lots", params={"account": 99})
    r_bad = c.post("/api/v2/holdings/accounts", headers=LOCAL, json=["x"])
    assert r_new.status_code in (200, 201) and r_list.json()[0]["capital"] == 123456
    rs = [r_empty, r_new, r_list, r_404, r_bad]
    assert all(_no_store(r) for r in rs), [(r.status_code, r.headers.get("cache-control")) for r in rs]
    assert r_404.status_code == 404 and r_bad.status_code == 422


def test_evidence_versions_summary_lists_superseded_without_values(make_client, make_tool_call):
    from quantmind.v2.assistant.tools import Sources
    claim = {"local_id": "c1", "claim_type": "reported_fact", "text": "2025 年三季报归母净利润 123.5 亿元", "value": 12350000000.0,
             "unit": "元", "evidence": [{"evidence_id": NEW, "field": "n_income_attr_p"}]}
    c, tr = make_client([{"tool_calls": [make_tool_call("financials", 1, ticker=T)]}, final("归母净利润 123.5 亿元。", [claim])],
                        sources=lambda d: Sources(as_of=d, data_tools=TwoVersionTools()))
    r = c.post("/api/v2/assistant/ask", json={"question": "600000.SH 三季报利润"}, headers=LOCAL).json()
    ev = r["evidence_versions"]
    assert [x["id"] for x in ev["superseded"]] == [OLD] and ev["superseded"][0]["superseded_by"] == NEW
    assert set(ev["superseded"][0]) <= set(en.VERSION_KEYS) and ev["superseded"][0]["ann_date"] and ev["superseded"][0]["reason"]
    assert ev["withheld"] == [] and ev["note"]
    blob = json.dumps(ev, ensure_ascii=False)
    assert "12340000000" not in blob and "123.4" not in blob                         # 不带被取代版本的数值
    assert [x["local_id"] for x in r["claims"]] == ["c1"]                            # 现值照常核对通过
    tool_msg = [m["content"] for m in tr.bodies[1]["messages"] if m["role"] == "tool"][0]
    assert '"superseded"' in tool_msg                                                # 工具结果原样交给模型（旁听不改结果）


def test_version_summary_keeps_only_whitelisted_fields_and_dedups():
    acc = {"superseded": [{"id": "a", "ann_date": "20251030", "superseded_by": "b", "reason": "更正", "n_income": 1.0},
                          {"id": "a", "ann_date": "20251030", "superseded_by": "b", "reason": "更正"}],
           "withheld": [{"id": "w", "end_date": "20250930", "ann_date": "20251101", "reason": "as_of 时还没有已生效版本", "value": 3.5}]}
    s = en.version_summary(acc)
    assert s["superseded"] == [{"id": "a", "ann_date": "20251030", "superseded_by": "b", "reason": "更正"}]
    assert s["withheld"] == [{"id": "w", "ann_date": "20251101", "reason": "as_of 时还没有已生效版本"}]
    assert "3.5" not in json.dumps(s) and "n_income" not in json.dumps(s)
