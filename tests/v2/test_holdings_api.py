"""V2 Beta B1 / B4：/api/v2/holdings/* 接口（TestClient，不占端口）。
挂载方式与 quantmind/v2/api/__init__.py 的 mount() 相同：每个路由注入集中写防护 local_write_guard，外加 TrustedHost。"""
from __future__ import annotations

import logging

import pandas as pd
import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.testclient import TestClient
from test_holdings_store import make_ref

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
def client(tmp_path):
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
@pytest.mark.xfail(strict=True, reason=(
    "v2/integration 的 quantmind/v2/api/__init__.py（主控文件，Beta 不改）：mount() 里的 guard(request: Request) 在 "
    "from __future__ import annotations 下是字符串注解，而 Request 只在 mount() 内部导入，FastAPI 解析不到，把 request "
    "当成必填查询参数 → 所有挂载的 V2 路由（含 GET）返回 422。修好后这条会 XPASS（strict → 失败），届时删掉 xfail 标记。"))
def test_real_mount_guard_end_to_end(tmp_path, monkeypatch):
    import quantmind.v2.api as v2api
    monkeypatch.setattr(v2api, "_DONE", False)
    monkeypatch.setattr(v2api, "MOUNTED", {})
    store = HoldingsStore(tmp_path / "m.sqlite", refdata=make_ref())
    app = FastAPI()
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
    v2api.mount(app)
    app.dependency_overrides[hapi.get_store] = lambda: store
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
