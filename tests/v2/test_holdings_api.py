"""V2 Beta B1 / B4：/api/v2/holdings/* 接口（TestClient，不占端口）。
挂载方式与 quantmind/v2/api/__init__.py 的 mount() 相同：每个路由注入集中写防护 local_write_guard，外加 TrustedHost。"""
from __future__ import annotations

import logging

import pandas as pd
import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.testclient import TestClient

from quantmind.v2.api import holdings as hapi
from quantmind.v2.api import local_write_guard
from quantmind.v2.exits.context import Deps
from quantmind.v2.holdings.prices import WidePrices
from quantmind.v2.holdings.store import HoldingsStore

LOCAL = {"X-QM-Local": "1"}
T = "600000.SH"


def _prices() -> WidePrices:
    days = pd.bdate_range("2026-01-05", "2026-10-23")
    rows = [{"ts_code": T, "trade_date": d, "open": 10.0 + 0.01 * i, "high": 10.1 + 0.01 * i, "low": 9.9 + 0.01 * i,
             "close": 10.0 + 0.01 * i, "pre_close": 10.0 + 0.01 * (i - 1), "vol": 1000.0, "adj_factor": 1.0}
            for i, d in enumerate(days)]
    return WidePrices.from_long(pd.DataFrame(rows))


@pytest.fixture
def client(tmp_path, make_ref):
    ref = make_ref()
    store = HoldingsStore(tmp_path / "api.sqlite", refdata=ref)
    px = _prices()
    empty = pd.DataFrame(columns=["up_limit", "down_limit"])

    def factory(cfg, ref=None):
        return Deps(ref=ref, cfg=cfg, prices_fn=lambda d: px, scores=None, regime=None, events=None,
                    universe_fn=lambda d, sd: ([], "test"), st_fn=lambda d: (set(), "test"),
                    limits_fn=lambda d, t: empty, risk_cards_fn=lambda d: None)

    def guard(request: Request) -> None:
        local_write_guard(request)

    app = FastAPI()
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
    app.include_router(hapi.router, dependencies=[Depends(guard)])
    app.dependency_overrides[hapi.get_store] = lambda: store
    app.dependency_overrides[hapi.get_store_ro] = lambda: store
    app.dependency_overrides[hapi.get_prices] = lambda: px
    app.dependency_overrides[hapi.get_deps_factory] = lambda: factory
    return TestClient(app)


def seed(c):
    r = c.post("/api/v2/holdings/accounts", json={"name": "主账户", "style_preference": "均衡", "capital": 100000}, headers=LOCAL)
    assert r.status_code == 201, r.text
    r = c.post("/api/v2/holdings/lots", params={"account": "主账户"}, headers=LOCAL,
               json={"ticker": T, "buy_date": "2026-09-01", "shares": 1000, "price": 11.0, "fees": 5.0, "rationale": "测试"})
    assert r.status_code == 201, r.text
    return r.json()


# ---------------------------------------------------------------------------- 防护
def test_real_mount_guard_end_to_end(tmp_path, monkeypatch, make_ref):
    import quantmind.v2.api as v2api
    monkeypatch.setattr(v2api, "_DONE", False)
    monkeypatch.setattr(v2api, "MOUNTED", {})
    store = HoldingsStore(tmp_path / "m.sqlite", refdata=make_ref())
    app = FastAPI()
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
    v2api.mount(app)
    app.dependency_overrides[hapi.get_store] = lambda: store
    app.dependency_overrides[hapi.get_store_ro] = lambda: store
    c = TestClient(app)
    assert c.get("/api/v2/holdings/accounts").status_code == 200
    assert c.post("/api/v2/holdings/accounts", json={"name": "a", "style_preference": "均衡"}).status_code == 403
    assert c.post("/api/v2/holdings/accounts", json={"name": "a", "style_preference": "均衡"}, headers=LOCAL).status_code == 201


def test_write_without_x_qm_local_header_is_403(client):
    r = client.post("/api/v2/holdings/accounts", json={"name": "a", "style_preference": "均衡"})
    assert r.status_code == 403
    assert client.get("/api/v2/holdings/accounts").json() == []


def test_foreign_origin_and_non_json_writes_rejected(client):
    r = client.post("/api/v2/holdings/accounts", json={"name": "a", "style_preference": "均衡"},
                    headers=LOCAL | {"Origin": "http://evil.example"})
    assert r.status_code == 403
    r = client.post("/api/v2/holdings/accounts", content="name=a", headers=LOCAL | {"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 415
    r = client.post("/api/v2/holdings/accounts", json={"name": "a", "style_preference": "均衡"},
                    headers=LOCAL | {"Origin": "http://localhost:5173"})
    assert r.status_code == 201


def test_non_local_client_rejected_for_reads_and_writes(client):
    remote = TestClient(client.app, client=("10.1.2.3", 5555))
    assert remote.get("/api/v2/holdings/accounts").status_code == 403
    assert remote.post("/api/v2/holdings/accounts", json={"name": "a", "style_preference": "均衡"}, headers=LOCAL).status_code == 403
    assert client.get("/api/v2/holdings/accounts", headers={"X-Forwarded-For": "8.8.8.8"}).status_code == 403
    assert client.get("/api/v2/holdings/accounts", headers={"Forwarded": "for=203.0.113.9"}).status_code == 403
    assert client.get("/api/v2/holdings/accounts", headers={"X-Forwarded-For": "127.0.0.1"}).status_code == 200


def test_foreign_host_header_rejected(client):
    assert client.get("/api/v2/holdings/accounts", headers={"Host": "attacker.example:8780"}).status_code == 400


# ---------------------------------------------------------------------------- 增删改查与校验
def test_crud_flow_and_validation(client):
    lot = seed(client)
    assert client.get("/api/v2/holdings/lots", params={"account": "主账户"}).json()[0]["id"] == lot["id"]
    r = client.post("/api/v2/holdings/lots", params={"account": "主账户"}, headers=LOCAL,
                    json={"ticker": "600000", "buy_date": "2026-10-24", "shares": 150, "price": -1})
    assert r.status_code == 422
    fields = {e["field"] for e in r.json()["detail"]["errors"]}
    assert {"ticker", "buy_date", "price"} <= fields
    r = client.post("/api/v2/holdings/lots", params={"account": "主账户"}, headers=LOCAL, json={"ticker": T, "hack": 1})
    assert r.status_code == 422 and r.json()["detail"]["errors"][0]["field"] == "hack"
    r = client.post("/api/v2/holdings/transactions", params={"account": "主账户"}, headers=LOCAL,
                    json={"type": "sell", "ticker": T, "trade_date": "2026-09-02", "shares": 300, "price": 11.5, "fees": 5})
    assert r.status_code == 201
    tid = r.json()["id"]
    assert client.put(f"/api/v2/holdings/transactions/{tid}", headers=LOCAL, json={"shares": 2000}).status_code == 422
    assert client.put(f"/api/v2/holdings/transactions/{tid}", headers=LOCAL, json={"shares": 200}).json()["shares"] == 200
    assert client.delete(f"/api/v2/holdings/transactions/{tid}", headers=LOCAL).status_code == 200
    assert client.put(f"/api/v2/holdings/lots/{lot['id']}", headers=LOCAL, json={"rationale": "新逻辑"}).json()["rationale"] == "新逻辑"
    w = client.post("/api/v2/holdings/watchlist", params={"account": "主账户"}, headers=LOCAL, json={"ticker": "300750.SZ"})
    assert w.status_code == 201 and client.delete(f"/api/v2/holdings/watchlist/{w.json()['id']}", headers=LOCAL).status_code == 200
    assert client.get("/api/v2/holdings/lots/99999").status_code == 404
    assert client.delete("/api/v2/holdings/accounts/主账户", headers=LOCAL).status_code == 422          # 需要 confirm
    assert client.delete("/api/v2/holdings/accounts/主账户", params={"confirm": True}, headers=LOCAL).status_code == 200


def test_valuation_and_csv_endpoints(client):
    seed(client)
    v = client.get("/api/v2/holdings/valuation", params={"account": "主账户", "date": "2026-10-23"}).json()
    p = v["positions"][0]
    assert p["shares"] == 1000 and p["close"] == pytest.approx(10.0 + 0.01 * (len(pd.bdate_range("2026-01-05", "2026-10-23")) - 1))
    assert v["checks"]["passed"]
    csv = client.get("/api/v2/holdings/export", params={"account": "主账户", "kind": "lots"})
    assert csv.status_code == 200 and csv.headers["content-type"].startswith("text/csv") and T in csv.text
    client.post("/api/v2/holdings/accounts", json={"name": "副本", "style_preference": "稳健"}, headers=LOCAL)
    r = client.post("/api/v2/holdings/import", params={"account": "副本", "kind": "lots"}, json={"csv": csv.text}, headers=LOCAL)
    assert r.status_code == 200 and r.json()["imported"] == 1
    bad = "ticker,buy_date,shares,price\n600000.SH,2026-09-01,150,11\n"
    r = client.post("/api/v2/holdings/import", params={"account": "副本", "kind": "lots"}, json={"csv": bad}, headers=LOCAL)
    assert r.status_code == 422 and r.json()["errors"][0]["line"] == 2


def test_diagnosis_view_event_on_real_path(client, tmp_path, monkeypatch):
    """真实账本（临时库）加真实诊断：真实响应里的类型也能算摘要，保存的响应能复算，事件里没有持仓。"""
    import json

    from quantmind.v2.decision_ledger import views
    monkeypatch.setenv("QM_DECISION_VIEW_LOG", "1")
    monkeypatch.setenv("QM_DECISION_LEDGER_DIR", str(tmp_path / "led"))
    seed(client)
    j = client.get("/api/v2/holdings/diagnosis", params={"account": "主账户", "date": "2026-10-23"}).json()
    d = client.get(f"/api/v2/holdings/diagnosis/{T}", params={"account": "主账户", "date": "2026-10-23"}).json()
    assert j["holdings"] and views.ITEM_RE.match(j["holdings"][0]["decision_item_id"]) and views.ITEM_RE.match(d["holding"]["decision_item_id"])
    vc = views.view_chain()
    rows = vc.read()
    assert [r["page"] for r in rows] == ["diagnosis", "diagnosis_ticker"] and all(r["decision_date"] == "2026-10-23" for r in rows)
    assert views.check_page(rows, json.loads(json.dumps(j)))["matches"][0]["page"] == "diagnosis"
    raw = vc.path.read_text(encoding="utf-8")
    assert T not in raw and "主账户" not in raw and j["view"]["digest"] == rows[0]["digest"]


def test_diagnosis_endpoints(client):
    seed(client)
    r = client.get("/api/v2/holdings/diagnosis", params={"account": "主账户", "date": "2026-10-23"})
    assert r.status_code == 200, r.text
    res = r.json()
    h = res["holdings"][0]
    assert h["action"] in res["actions"] and set(res["actions"]) == {"坚定持有", "分批止盈", "止损卖出", "逻辑证伪清仓", "弱转强加仓", "换股调仓"}
    assert h["price_levels"]["stop"] is not None
    assert "临时" in res["interim_notice"] and res["config_version"] and res["precedence"].startswith("逻辑证伪清仓")
    d = client.get(f"/api/v2/holdings/diagnosis/{T}", params={"account": "主账户", "date": "2026-10-23"}).json()
    assert d["holding"]["ticker"] == T and len(d["holding"]["rules"]) == 10 and "evidence" in d["holding"]["rules"][0]
    assert client.get("/api/v2/holdings/diagnosis/300750.SZ", params={"account": "主账户"}).status_code == 404
    assert client.get("/api/v2/holdings/diagnosis", params={"account": "主账户", "date": "2027-01-04"}).status_code == 422


def test_requests_do_not_log_holdings(client, caplog):
    caplog.set_level(logging.DEBUG)
    seed(client)
    client.get("/api/v2/holdings/valuation", params={"account": "主账户"})
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "11.0" not in text and "测试" not in text and "1000" not in text


def test_invalid_date_that_passes_the_pattern_is_422_not_500(client):
    seed(client)
    for path in ("/api/v2/holdings/valuation", "/api/v2/holdings/diagnosis", f"/api/v2/holdings/diagnosis/{T}"):
        for bad in ("2026-13-45", "2026-02-30"):
            r = client.get(path, params={"account": "主账户", "date": bad})
            assert r.status_code == 422, (path, bad, r.text)
            assert r.json()["detail"]["errors"][0]["field"] == "date"


# ---------------------------------------------------------------------------- 只读请求不建库
@pytest.fixture
def bare(tmp_path, monkeypatch):
    """不替换账本依赖：用真实的 get_store / get_store_ro，库路径指向一个还不存在的临时文件。"""
    db = tmp_path / "nodir" / "h.sqlite"
    monkeypatch.setenv("QM_V2_HOLDINGS_DB", str(db))

    def no_prices():
        raise AssertionError("库不存在时不应加载行情")
    monkeypatch.setattr(hapi, "get_prices", no_prices)
    app = FastAPI()
    app.include_router(hapi.router)
    return TestClient(app), db


def test_get_requests_never_create_the_database(bare):
    c, db = bare
    m = c.get("/api/v2/holdings/meta").json()
    assert m["db_exists"] is False and m["db_version"] is None and "尚未创建" in m["note"]
    r = c.get("/api/v2/holdings/accounts")
    assert r.status_code == 200 and r.json() == [] and r.headers["X-QM-Holdings-DB"] == "absent"
    for path in ("/lots", "/transactions", "/watchlist", "/valuation", "/export", "/diagnosis", f"/diagnosis/{T}",
                 "/accounts/主账户", "/lots/1"):
        r = c.get("/api/v2/holdings" + path, params={"account": "主账户"})
        assert r.status_code == 404 and "尚未创建" in r.json()["detail"], (path, r.text)
    assert c.put("/api/v2/holdings/lots/1", json={"rationale": "x"}, headers=LOCAL).status_code == 404
    assert c.delete("/api/v2/holdings/accounts/主账户", params={"confirm": True}, headers=LOCAL).status_code == 404
    assert not db.exists() and not db.parent.exists()


def test_meta_reads_existing_db_version_without_opening_the_ledger(bare, make_ref):
    c, db = bare
    HoldingsStore(db, refdata=make_ref())
    m = c.get("/api/v2/holdings/meta").json()
    assert m["db_exists"] is True and m["db_version"] == m["schema_version"] and m["note"] is None


# ---------------------------------------------------------------------------- 访问日志脱敏
def test_access_log_redaction():
    assert hapi.redact_path("/api/v2/holdings/lots?account=%E4%B8%BB") == "/api/v2/holdings/lots?***"
    assert hapi.redact_path(f"/api/v2/holdings/diagnosis/{T}?account=a&date=2026-10-23") == "/api/v2/holdings/diagnosis/***?***"
    assert hapi.redact_path("/api/v2/holdings/accounts/%E4%B8%BB") == "/api/v2/holdings/accounts/***"
    assert hapi.redact_path("/api/v2/holdings/meta") == "/api/v2/holdings/meta"
    assert hapi.redact_path("/api/runs/latest?x=1") == "/api/runs/latest?x=1"
    rec = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                            ("127.0.0.1:5555", "GET", f"/api/v2/holdings/diagnosis/{T}?account=%E4%B8%BB", "1.1", 200), None)
    assert logging.getLogger("uvicorn.access").filter(rec)
    msg = rec.getMessage()
    assert T not in msg and "account=" not in msg and msg.endswith('"GET /api/v2/holdings/diagnosis/***?*** HTTP/1.1" 200')
