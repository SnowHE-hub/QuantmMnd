"""V2 D2 盘后复盘（后端）：归因恒等式、建议评价口径、各部分（注入的合成数据源）、明日观察、接口、隐私。离线、临时库."""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path

import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from quantmind.v2.api import include
from quantmind.v2.api import postmarket as papi
from quantmind.v2.holdings.prices import WidePrices
from quantmind.v2.holdings.store import HoldingsStore
from quantmind.v2.postmarket import evaluate as ev
from quantmind.v2.postmarket import review as rv
from quantmind.v2.postmarket.attribution import day_attribution, pillar_grouper, style_grouper

ROOT = Path(__file__).resolve().parents[2]
D, PREV = pd.Timestamp("2026-10-23"), pd.Timestamp("2026-10-22")
A, B = "600000.SH", "300750.SZ"
DAYS = pd.bdate_range("2026-01-05", "2026-10-23")


def close(t, d):
    i = DAYS.get_loc(pd.Timestamp(d))
    return (10.0 + 0.02 * i) if t == A else (50.0 + 0.1 * i)


@pytest.fixture
def px():
    rows = [{"ts_code": t, "trade_date": d, "open": close(t, d), "high": close(t, d) * 1.01, "low": close(t, d) * 0.99,
             "close": close(t, d), "pre_close": close(t, d), "vol": 1000.0, "adj_factor": 1.0} for t in (A, B) for d in DAYS]
    return WidePrices.from_long(pd.DataFrame(rows))


@pytest.fixture
def ref(make_ref):
    dv = pd.DataFrame([{"ts_code": A, "ex_date": D, "cash_div_tax": 0.1, "stk_div": 0.0, "evidence_id": "dividend:test"}])
    return make_ref(dv)


@pytest.fixture
def store(tmp_path, ref):
    s = HoldingsStore(tmp_path / "pm.sqlite", refdata=ref)
    s.create_account("复盘账户", "均衡", capital=200000)
    s.add_lot("复盘账户", ticker=A, buy_date="2026-10-19", shares=1000, price=10.0, fees=5.0)
    s.add_lot("复盘账户", ticker=B, buy_date="2026-10-21", shares=200, price=60.0, fees=5.0)
    s.add_transaction("复盘账户", type="sell", ticker=B, trade_date="2026-10-23", shares=100, price=72.0, fees=6.5)
    return s


# ---------------------------------------------------------------------------- 归因
def test_day_attribution_matches_hand_computation_and_identities(store, px, ref):
    groupers = {"by_board": lambda t: "主板" if t == A else "创业板", "by_odd": lambda t: "x"}
    out = day_attribution(store.txns_by_ticker("复盘账户"), D, PREV, px, ref, groupers=groupers)
    rows = {r["ticker"]: r for r in out["rows"]}
    exp_a = 1000 * (close(A, D) - close(A, PREV)) + 1000 * 0.1                         # 持有全天 + 除息日现金红利
    exp_b = 100 * 72.0 - 6.5 + 100 * close(B, D) - 200 * close(B, PREV)                # 当天卖出一半（含费用）
    assert rows[A]["day_pnl"] == pytest.approx(exp_a) and rows[A]["d_dividends"] == pytest.approx(100.0)
    assert rows[B]["day_pnl"] == pytest.approx(exp_b)
    assert out["total_day_pnl"] == pytest.approx(exp_a + exp_b)
    assert out["checks"]["passed"] and all(abs(v) < 1e-6 for k, v in out["checks"].items() if k.endswith("_minus_total"))
    assert {g["group"] for g in out["groups"]["by_board"]} == {"主板", "创业板"}
    assert sum(g["day_pnl"] for g in out["groups"]["by_odd"]) == pytest.approx(out["total_day_pnl"])


def test_missing_price_is_reported_not_invented(store, ref):
    rows = [{"ts_code": A, "trade_date": d, "open": 10.0, "high": 10.0, "low": 10.0, "close": 10.0, "pre_close": 10.0,
             "vol": 1.0, "adj_factor": 1.0} for d in DAYS]
    out = day_attribution(store.txns_by_ticker("复盘账户"), D, PREV, WidePrices.from_long(pd.DataFrame(rows)), ref,
                          groupers={"g": lambda t: "x"})
    assert out["missing"] == [B] and next(r for r in out["rows"] if r["ticker"] == B)["day_pnl"] is None
    assert out["note"] and out["checks"]["passed"]


def test_groupers():
    sc = pd.DataFrame({"composite_eqw": [0.1, 0.5, 0.9, 0.3, 0.7], "in_pool": True}, index=[A, "1", "2", "3", "4"])
    g = pillar_grouper(sc, 5, "2026-10-22")
    assert g(A).startswith("综合分 Q1/5") and g("2").startswith("综合分 Q5/5") and g(B) == "—（不在研究池评分里）"
    assert pillar_grouper(None, 5, None)(A).startswith("—")
    s = style_grouper(pd.Series({A: 0.2, B: 0.9}), (0.3, 0.6))
    assert s(A) == "稳健（低波动）" and s(B) == "激进（高波动）" and s("x").startswith("—")


# ---------------------------------------------------------------------------- 评价口径
def fw(rows: dict, h: int, as_of="2026-10-22"):
    return {"meta": {"as_of": as_of, "entry_date": "2026-10-23", "convention": "T+1 开盘复权"},
            "rows": [{"ticker": t, "status": "filled" if v is not None else "suspended_at_entry", f"excess_pool_{h}": v}
                     for t, v in rows.items()], "benchmarks": {str(h): {"exit_date": "2026-10-23"}}}


def test_action_rules_and_small_sample():
    items = [{"ticker": A, "action": "止损卖出"}, {"ticker": B, "action": "坚定持有"},
             {"ticker": "000001.SZ", "action": "换股调仓", "candidate": "000002.SZ"}, {"ticker": "000003.SZ", "action": "止损卖出"}]
    out = ev.evaluate_actions(items, fw({A: -0.02, B: -0.01, "000001.SZ": -0.01, "000002.SZ": 0.03, "000003.SZ": None}, 1), 1, 20, "t")
    c = {r["ticker"]: r["correct"] for r in out["rows"]}
    assert c == {A: True, B: False, "000001.SZ": True, "000003.SZ": None}
    assert out["summary"] == {"n": 3, "hits": 2, "rate": None, "note": "样本 3 < 20，只给计数"}
    assert ev.rate(15, 20, 20)["rate"] == 0.75 and "不作策略判定" in out["disclaimer"]


def test_formal_orders_rules():
    out = ev.evaluate_orders([{"side": "buy", "ticker": A}, {"side": "sell", "ticker": B}], fw({A: 0.01, B: 0.02}, 5), 5, 1)
    assert [r["correct"] for r in out["rows"]] == [True, False] and out["summary"]["rate"] == 0.5


def test_pillar_hits_vs_base_rate():
    idx = [f"{i:06d}.SZ" for i in range(10)]
    sc = pd.DataFrame({"composite_eqw": range(10), "score_fundamental": range(10)[::-1], "in_pool": True}, index=idx)
    ex = {t: (0.01 if i >= 5 else -0.01) for i, t in enumerate(idx)}
    rows = {r["column"]: r for r in ev.pillar_hits(sc, fw(ex, 5), 5, 5, 1)}
    assert rows["composite_eqw"]["rate"] == 1.0 and rows["score_fundamental"]["rate"] == 0.0
    assert rows["composite_eqw"]["base_rate"] == 0.5 and rows["composite_eqw"]["lift"] == 0.5


def test_f7_rates():
    cl = pd.DataFrame({"ticker": "x", "ref": ["A1:c1", "A1:c2", "A2:c1"], "check": ["verified", "mismatch", "verified"]})
    out = {r["role"]: r for r in ev.f7_rates(cl, 1)}
    assert out["A1"]["rate"] == 0.5 and out["A2"]["by_check"] == {"verified": 1}
    assert ev.f7_rates(None, 1)["status"] == "missing"


# ---------------------------------------------------------------------------- 各部分（注入数据源）
def diag(store, account, d):
    return {"holdings": [{"ticker": A, "action": "止损卖出", "triggered_rules": ["R1_atr_stop"], "swap": None,
                          "position": {"close": close(A, d)}, "price_levels": {"stop": close(A, d) * 1.01}},
                         {"ticker": B, "action": "坚定持有", "triggered_rules": [], "swap": None,
                          "position": {"close": close(B, d)}, "price_levels": {"stop": close(B, d) * 0.98}}]}


@pytest.fixture
def deps(store, px, ref, tmp_path):
    calls = []

    def forward_fn(tickers, d, horizons, pool):
        calls.append((tuple(tickers), d, horizons))
        h = horizons[0]
        return fw({t: (-0.01 if t == A else 0.02) for t in tickers}, h, d)
    ic = {"000300.SH": pd.Series([4000.0, 4040.0], index=[PREV, D])}
    sc = pd.DataFrame({"composite_eqw": [0.9, 0.1], "score_fundamental": [0.5, 0.4], "in_pool": True}, index=[A, "000001.SZ"])
    dps = rv.PMDeps(cfg=rv.load_cfg(), ref=ref, forward_fn=forward_fn, index_closes_fn=lambda codes: ic,
                    m_market_fn=lambda d: {"breadth": {"n": 5000, "up_share": 0.6, "above_ma20_share": 0.4, "above_ma60_share": 0.3,
                                                       "new_high_20d": 10, "new_low_20d": 20}, "margin": {"chg_5d": 0.01}},
                    f1_fn=lambda d: pd.DataFrame({"limit_up_close": [True, False], "limit_down_close": [False, False],
                                                  "suspended": [False, True]}),
                    regime_fn=lambda d: {"evidence_id": "calc:regime:test", "state": "neutral"},
                    scores_fn=lambda d: (sc, str(pd.Timestamp(d).date())), arena_fn=lambda: {"rows": [], "note": "test"},
                    redteam_fn=lambda d, s, h: {"by_rule": {"brain_caution": {"n": 3, "mean": -0.01, "share_below_0": 2 / 3}},
                                                "missing_inputs": []},
                    f7_fn=lambda d: None, formal_fn=lambda d: {"tiers": {"x": {"orders_next_open": [{"side": "buy", "ticker": B}]}}},
                    premarket_fn=lambda d: None, store_fn=lambda: store, diagnose_fn=diag, prices_fn=lambda: px,
                    lake=tmp_path / "lake")
    dps.calls = calls
    return dps


def test_market_section(deps):
    m = rv.market_section(deps, D)
    hs = next(x for x in m["indices"] if x["code"] == "000300.SH")
    assert hs["ret_1d"] == pytest.approx(1.0) and hs["evidence_id"] == "tushare:index_daily:000300.SH:20261023"
    assert next(x for x in m["indices"] if x["code"] == "000001.SH")["close"] is None      # 没有数据：— 和原因
    assert m["breadth"]["up_share_pct"] == pytest.approx(60.0) and m["limits"]["limit_up_close"] == 1


def test_suggestions_section_uses_forward_at_decision_dates(deps):
    s = rv.suggestions_section(deps, "复盘账户", D)
    h1 = s["by_horizon"][0]
    assert h1["decided"] == "2026-10-22" and h1["holdings"]["summary"]["hits"] == 2 and h1["holdings"]["local_only"]
    assert h1["formal"]["rows"][0]["correct"] is True and h1["premarket"]["status"] == "missing"
    assert h1["holdings"]["recomputed"] and "不是当时页面上实际展示的那一版" in h1["holdings"]["recomputed_note"]
    assert h1["premarket"]["recomputed"]
    assert {c[1] for c in deps.calls} == {"2026-10-22", "2026-10-16"}                     # 1 日、5 日之前的决策日


def test_d1_plan_is_recomputed_and_only_candidates_are_evaluated(deps):
    """D1 不落盘：按当时数据调用 D1 生成器（这里注入）；结构用 D1 实际返回的 candidates.rows，持仓清单不重复计数。"""
    seen = []

    def plan(d):
        seen.append(str(pd.Timestamp(d).date()))
        return {"version": "premarket-test", "candidates": {"rows": [{"rank": 1, "ticker": B}, {"rank": 2, "ticker": A}]},
                "holdings": {"rows": [{"ticker": A, "action": "止损卖出"}]}}
    deps.premarket_fn = plan
    pm = rv.suggestions_section(deps, None, D)["by_horizon"][0]["premarket"]
    assert seen == ["2026-10-22", "2026-10-16"] and pm["recomputed"] and "D1" in pm["source"]
    assert [(r["ticker"], r["action"], r["correct"]) for r in pm["rows"]] == [(B, "buy", True), (A, "buy", False)]
    assert pm["summary"]["n"] == 2                                                          # 持仓清单不计入
    deps.premarket_fn = lambda d: {"_missing": "D1 输入不全：测试"}
    pm = rv.suggestions_section(deps, None, D)["by_horizon"][0]["premarket"]
    assert pm["status"] == "missing" and pm["reason"] == "D1 输入不全：测试" and pm["recomputed"]
    deps.premarket_fn = lambda d: {"version": "x", "candidates": {"rows": [], "reason": "没有 as_of 的四维评分"}}
    assert "没有 as_of 的四维评分" in rv.suggestions_section(deps, None, D)["by_horizon"][0]["premarket"]["reason"]


def test_attribution_and_watch_and_full(deps, tmp_path):
    a = rv.attribution_section(deps, "复盘账户", D)
    assert a["checks"]["passed"] and a["local_only"] and {"by_pillar", "by_style", "by_board"} <= set(a["groups"])
    ev_dir = tmp_path / "lake" / "events"
    ev_dir.mkdir(parents=True)
    pd.DataFrame([{"ts_code": A, "ann_date": "20261001", "float_date": "20261027", "float_ratio": 3.0}]).to_parquet(
        ev_dir / "share_float_20261023.parquet")
    pd.DataFrame([{"ts_code": B, "end_date": "20251231", "ann_date": "20261020", "div_proc": "实施", "ex_date": "20261028",
                   "cash_div_tax": 0.5, "stk_div": 0.0}]).to_parquet(ev_dir / "dividend_20261023.parquet")
    pd.DataFrame([{"ts_code": A, "ann_date": "20260901", "end_date": "20260930", "pre_date": "20261029", "actual_date": None}]
                 ).to_parquet(ev_dir / "disclosure_date_20261023.parquet")
    w = rv.watch_section(deps, "复盘账户", D)
    kinds = {(i["ticker"], i["kind"]) for i in w["holdings"]["items"]}
    assert {(A, "action"), (A, "below_stop"), (A, "unlock"), (B, "ex_dividend"), (A, "disclosure")} <= kinds
    assert (B, "near_stop") in kinds and (B, "below_stop") not in kinds and w["next_session"] == "2026-10-26"
    full = rv.full_review(deps, "2026-10-25", "复盘账户")                                   # 周日 → 最近交易日
    assert full["date"] == "2026-10-23" and full["attribution"]["checks"]["passed"]
    pub = rv.full_review(deps, D, None)
    assert pub["attribution"]["status"] == "missing" and pub["watch"]["holdings"]["status"] == "missing"


def test_hitrates_section(deps):
    h = rv.hitrates_section(deps, D)
    assert h["decided"] == "2026-10-16" and h["pillars"]["rows"][0]["n"] == 1
    assert h["agents"]["rules"]["brain_caution"]["hits"] == 2 and h["agents"]["rules"]["brain_caution"]["rate"] is None


def test_pillar_hits_missing_score_file_reason(deps):
    sc = deps.scores_fn(D)[0]
    deps.scores_fn = lambda d: (sc, "2026-10-09")                                           # 决策日 10-16 当天没有评分文件
    p = rv.hitrates_section(deps, D)["pillars"]
    assert p["status"] == "missing" and "不往前找" in p["reason"] and p["nearest_earlier_score_date"] == "2026-10-09"


# ---------------------------------------------------------------------------- 接口与隐私
@pytest.fixture
def client(deps):
    app = FastAPI()
    include(app, papi.router)
    app.dependency_overrides[papi.get_deps] = lambda: deps
    return TestClient(app)


def test_api(client):
    r = client.get("/api/v2/postmarket/2026-10-23", params={"account": "复盘账户"})
    assert r.status_code == 200 and r.json()["attribution"]["checks"]["passed"]
    assert client.get("/api/v2/postmarket/2026-13-45").status_code == 422
    assert client.get("/api/v2/postmarket/2027-01-04").status_code == 422
    assert client.get("/api/v2/postmarket/latest/market").json()["date"] == "2026-10-23"
    assert client.get("/api/v2/postmarket/2026-10-23/attribution").status_code == 422             # 归因需要 account
    assert client.get("/api/v2/postmarket/arena").json()["leaderboard"]["note"] == "test"
    assert client.post("/api/v2/postmarket/2026-10-23", headers={"X-QM-Local": "1"}).status_code == 405
    assert TestClient(client.app, client=("10.0.0.2", 1)).get("/api/v2/postmarket/2026-10-23/market").status_code == 403


@pytest.mark.parametrize("path", ["/api/v2/postmarket/2026-10-23", "/api/v2/postmarket/2026-10-23/attribution",
                                  "/api/v2/postmarket/2026-10-23/suggestions", "/api/v2/postmarket/2026-10-23/watch"])
def test_account_responses_are_no_store(client, path):
    """U14（Judge P4.3-F4 §8.1）：带 account 的响应 Cache-Control: no-store（与 premarket 一致）。"""
    r = client.get(path, params={"account": "复盘账户"})
    assert r.status_code == 200 and r.headers.get("cache-control") == "no-store"
    if not path.endswith("/attribution"):                                   # 归因必须带 account
        r0 = client.get(path)
        assert r0.status_code == 200 and "no-store" not in (r0.headers.get("cache-control") or "")


@pytest.mark.parametrize("day", ["2026-13-45", "not-a-date", "2027-01-04"])                  # 日期不合法、不是日期、晚于今天
@pytest.mark.parametrize("tail", ["", "/attribution", "/suggestions", "/watch"])
def test_account_error_responses_are_no_store(client, day, tail):
    """U14（Judge P6.1-U14 N2）：错误响应同样 no-store；不带 account 的公开请求，响应头不变。"""
    path = f"/api/v2/postmarket/{day}{tail}"
    r = client.get(path, params={"account": "复盘账户"})
    assert r.status_code == 422 and r.headers.get("cache-control") == "no-store"
    assert r.json()["detail"]["errors"][0]["field"] == "date"
    if tail != "/attribution":
        r0 = client.get(path)
        assert r0.status_code == 422 and r0.content == r.content and "cache-control" not in r0.headers


def test_account_query_validation_error_is_no_store(client):
    r = client.get("/api/v2/postmarket/2026-10-23", params={"account": "x" * 65})             # 校验失败的 422 回显了 account
    assert r.status_code == 422 and r.headers.get("cache-control") == "no-store"


def test_full_page_cache_hits_are_byte_identical_and_keyed(client, deps, monkeypatch):
    """U14：整页按 (交易日, 账户, 输入文件指纹) 缓存；命中时不重算、逐字节相同；换账户 / 日期 / 指纹 / 过期都重算。"""
    from quantmind.v2.postmarket.cache import PageCache
    now = [0.0]
    monkeypatch.setattr(papi, "_PAGE", PageCache(4, 600, clock=lambda: now[0]))
    fp = [("v1",)]
    deps.fingerprint_fn = lambda: fp[0]
    n = [0]
    real = deps.index_closes_fn

    def counted(codes):
        n[0] += 1
        return real(codes)
    deps.index_closes_fn = counted
    get = lambda p=None, d="2026-10-23": client.get(f"/api/v2/postmarket/{d}", params=p)  # noqa: E731
    a1, a2 = get({"account": "复盘账户"}), get({"account": "复盘账户"})
    assert (a1.headers["x-qm-page-cache"], a2.headers["x-qm-page-cache"]) == ("miss", "hit") and n[0] == 1
    assert a1.content == a2.content and a2.headers.get("cache-control") == "no-store"       # 命中的个人结果同样 no-store
    assert get().headers["x-qm-page-cache"] == "miss" and n[0] == 2                          # 不带账户是另一个键
    assert get(d="latest").headers["x-qm-page-cache"] == "hit" and n[0] == 2                 # latest → 10-23：同一个交易日键
    assert get(d="2026-10-22").headers["x-qm-page-cache"] == "miss" and n[0] == 3            # 另一个交易日
    fp[0] = ("v2",)                                                                          # 数据文件变了：全部作废
    a3 = get({"account": "复盘账户"})
    assert a3.headers["x-qm-page-cache"] == "miss" and a3.content == a1.content
    now[0] = 601.0                                                                           # 过期
    assert get({"account": "复盘账户"}).headers["x-qm-page-cache"] == "miss"
    deps.fingerprint_fn = None                                                               # 注入数据源、没有指纹：不缓存
    assert "x-qm-page-cache" not in get({"account": "复盘账户"}).headers


def test_page_cache_lru_and_fingerprint_change_drop_entries():
    from quantmind.v2.postmarket.cache import PageCache
    c = PageCache(2, 600, clock=lambda: 0.0)
    calls = []
    f = lambda k: lambda: calls.append(k) or {"k": k}  # noqa: E731
    for k in ("a", "b", "a", "c", "b"):                                      # a 用过之后 b 最久没用：c 进来时丢 b
        c.get_or_compute("2026-10-23", k, ("fp",), f(k))
    assert calls == ["a", "b", "c", "b"] and c.hits == 1
    c.get_or_compute("2026-10-23", "a", ("fp2",), f("a"))
    assert calls[-1] == "a" and len(c._d) == 1                              # 指纹变了：旧条目（含旧的个人结果）全部丢掉


def test_input_stamp_tracks_inputs(tmp_path):
    from quantmind.v2.postmarket.cache import input_stamp
    data, repo, db = tmp_path / "data", tmp_path / "repo", tmp_path / "h.sqlite"
    (data / "lake" / "events").mkdir(parents=True)
    (data / "line_a_v2" / "runs" / "2026-10-23").mkdir(parents=True)
    (repo / "configs" / "v2").mkdir(parents=True)
    (data / "line_a_v2" / "runs" / "2026-10-23" / "day_1.json").write_text("{}")
    db.write_bytes(b"x")
    fp = lambda: input_stamp(db, data, repo)  # noqa: E731
    f0 = fp()
    assert fp() == f0                                                         # 没变就相同
    (data / "line_a_v2" / "runs" / "2026-10-23" / "f7.parquet").write_bytes(b"12")
    f1 = fp()
    assert f1 != f0                                                           # 深层目录里新文件
    with db.open("ab") as fh:
        fh.write(b"y")
    f2 = fp()
    assert f2 != f1                                                           # 持仓库写入
    (data / "lake" / "events" / "dividend_20261023.parquet").write_bytes(b"1")
    f3 = fp()
    assert f3 != f2
    (repo / "configs" / "v2" / "exits.yaml").write_text("a: 1")
    f4 = fp()
    assert f4 != f3
    parts = data / "lake" / "text" / "cninfo" / "_parts"                      # 巨潮公告（Judge P6.1-U14 B1）：事后补写的是已有的按日文件
    parts.mkdir(parents=True)
    (parts / "20261023.parquet").write_bytes(b"12")
    f5 = fp()
    assert f5 != f4                                                           # 新增一天
    (parts / "20261023.parquet").write_bytes(b"34")                           # 同字节数重写
    os.utime(parts / "20261023.parquet", ns=(2_000_000_000_000_000_000, 2_000_000_000_000_000_000))
    f6 = fp()
    assert f6 != f5
    (parts / "20261023.parquet").write_bytes(b"12345")                        # 改内容（字节数变）
    assert fp() != f6
    assert input_stamp(None, data, repo)[0] == ("holdings", ())


def test_cninfo_part_rewrite_misses_cached_page(client, deps, monkeypatch, tmp_path):
    """Judge P6.1-U14 B1 的复现：整页缓存住之后替换一个巨潮公告文件，下一次必须重算，不能等 TTL。"""
    from quantmind.v2.postmarket.cache import PageCache, input_stamp
    monkeypatch.setattr(papi, "_PAGE", PageCache(4, 600, clock=lambda: 0.0))
    part = tmp_path / "data" / "lake" / "text" / "cninfo" / "_parts" / "20261023.parquet"
    part.parent.mkdir(parents=True)
    part.write_bytes(b"1")
    deps.fingerprint_fn = lambda: input_stamp(None, tmp_path / "data", tmp_path / "repo")
    get = lambda: client.get("/api/v2/postmarket/2026-10-23", params={"account": "复盘账户"})  # noqa: E731
    a1, a2 = get(), get()
    assert (a1.headers["x-qm-page-cache"], a2.headers["x-qm-page-cache"]) == ("miss", "hit")
    part.write_bytes(b"22")
    a3 = get()
    assert a3.headers["x-qm-page-cache"] == "miss" and a3.content == a1.content      # deps 不读这个文件：内容不变，只验证重算


def test_access_log_redacts_postmarket_queries():
    from quantmind.v2.api.holdings import redact_path
    assert redact_path("/api/v2/postmarket/2026-10-23?account=%E5%A4%8D") == "/api/v2/postmarket/2026-10-23?***"


SCOPE = sorted((ROOT / "quantmind/v2/postmarket").glob("*.py")) + [ROOT / "quantmind/v2/api/postmarket.py"]


@pytest.mark.parametrize("path", SCOPE, ids=lambda p: p.name)
def test_no_llm_network_or_logging(path):
    src = path.read_text(encoding="utf-8")
    mods = set()
    for n in ast.walk(ast.parse(src)):
        if isinstance(n, ast.Import):
            mods |= {a.name for a in n.names}
        elif isinstance(n, ast.ImportFrom) and n.module:
            mods.add(n.module)
    bad = {m for m in mods if m.startswith(("quantmind.line_a.harness", "quantmind.v2.assistant.engine", "httpx", "requests",
                                             "urllib", "openai", "socket"))}
    assert not bad and "import logging" not in src and "print(" not in src and "write_text" not in src and "to_parquet" not in src


def test_config_is_json_serializable():
    json.dumps(rv.load_cfg(), ensure_ascii=False)


# ---------------------------------------------------------------------------- D1 事后改动 17：研究产物在 Claude 根
def _claims(root, ds, ticker="600000.SH"):
    p = root / "research/daily" / ds / "f7_claims.parquet"
    p.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"ticker": [ticker], "ref": ["A1:c1"], "check": ["verified"], "extra": [1]}).to_parquet(p)


def test_default_f7_reads_claude_root_from_effective_date(tmp_path, monkeypatch):
    """回归：11-09 起研究产物写在 line_a_v2_claude 下，复盘只找 line_a_v2，读不到 f7_claims。"""
    out, claude = tmp_path / "line_a_v2", tmp_path / "line_a_v2_claude"
    monkeypatch.setattr(rv, "OUT", out)
    _claims(claude, "2026-11-11")
    f7 = rv.default_f7(pd.Timestamp("2026-11-11"))
    assert f7 is not None and list(f7.columns) == ["ticker", "ref", "check"] and f7.attrs["root"] == "line_a_v2_claude"
    _claims(claude, "2026-11-10")                                          # 生效日之前：不读 Claude 根
    assert rv.default_f7("2026-11-10") is None
    _claims(out, "2026-11-11", ticker="000001.SZ")                         # 两个根都有：取主根，不带 root
    f7 = rv.default_f7("2026-11-11")
    assert list(f7["ticker"]) == ["000001.SZ"] and "root" not in f7.attrs
    assert rv.default_f7("2026-11-12") is None


def test_hitrates_marks_claude_root(deps):
    f7 = pd.DataFrame({"ticker": [A], "ref": ["A1:c1"], "check": ["verified"]})
    deps.f7_fn = lambda d: f7
    assert "f7_root" not in rv.hitrates_section(deps, D)
    f7.attrs["root"] = "line_a_v2_claude"
    h = rv.hitrates_section(deps, D)
    assert h["f7_root"] == "line_a_v2_claude" and h["f7_by_role"][0]["role"] == "A1"


def test_input_stamp_tracks_claude_research(tmp_path):
    from quantmind.v2.postmarket.cache import input_stamp
    data, repo = tmp_path / "data", tmp_path / "repo"
    f0 = input_stamp(None, data, repo)
    _claims(data / "line_a_v2_claude", "2026-11-11")
    assert input_stamp(None, data, repo) != f0
