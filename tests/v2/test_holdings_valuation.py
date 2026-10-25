"""V2 Beta B2：持仓估值——分红送转按除权日调整、浮盈、持有天数、T+1 可卖、会计核对。合成数据，离线."""
from __future__ import annotations

import pandas as pd
import pytest

from quantmind.v2.holdings.prices import WidePrices
from quantmind.v2.holdings.store import HoldingsStore

T = "600000.SH"


def prices(close_by_day: dict[str, float]) -> WidePrices:
    rows = [{"ts_code": T, "trade_date": d, "open": c, "high": c, "low": c, "close": c, "pre_close": c, "vol": 100.0,
             "adj_factor": 1.0} for d, c in close_by_day.items()]
    return WidePrices.from_long(pd.DataFrame(rows))


@pytest.fixture
def store(tmp_path, make_ref):
    """store(dividends=None) → 新的临时账本（账户 a，均衡，本金 10 万）。"""
    n = [0]

    def make(dividends=None):
        n[0] += 1
        s = HoldingsStore(tmp_path / f"v{n[0]}.sqlite", refdata=make_ref(dividends))
        s.create_account("a", "均衡", capital=100000)
        return s
    return make


def pos(v):
    return v["positions"][0]


def test_unrealized_pnl_holding_days_and_cost(store):
    s = store()
    s.add_lot("a", ticker=T, buy_date="2026-10-12", shares=1000, price=10.0, fees=5.0)
    v = s.valuation("a", "2026-10-16", prices({"2026-10-16": 11.0}))
    p = pos(v)
    assert p["cost_basis"] == pytest.approx(10005.0) and p["avg_cost"] == pytest.approx(10.005)
    assert p["market_value"] == pytest.approx(11000.0) and p["unrealized_pnl"] == pytest.approx(995.0)
    assert p["unrealized_pct"] == pytest.approx(995.0 / 10005.0)
    assert p["holding_days"] == 4 and p["holding_trading_days"] == 4
    assert v["checks"]["passed"]


def test_t_plus_1_sellable_today(store):
    s = store()
    s.add_lot("a", ticker=T, buy_date="2026-10-16", shares=1000, price=10.0, fees=5.0)
    p = pos(s.valuation("a", "2026-10-16", prices({"2026-10-16": 10.0})))
    assert p["sellable_today"] == 0 and p["sellable_next_session"] == 1000 and p["bought_today"] == 1000
    p = pos(s.valuation("a", "2026-10-19", prices({"2026-10-19": 10.0})))
    assert p["sellable_today"] == 1000


def test_cash_dividend_and_bonus_shares_adjusted_on_ex_date(store):
    dv = pd.DataFrame([{"ts_code": T, "ex_date": pd.Timestamp("2026-10-14"), "cash_div_tax": 0.5, "stk_div": 0.1,
                        "evidence_id": "dividend:test"}])
    s = store(dv)
    s.add_lot("a", ticker=T, buy_date="2026-10-12", shares=1000, price=10.0, fees=0.0)
    before = pos(s.valuation("a", "2026-10-13", prices({"2026-10-13": 10.0})))
    assert before["shares"] == 1000 and before["dividends_since_open"] == 0           # 除权日之前不调整
    after = pos(s.valuation("a", "2026-10-14", prices({"2026-10-14": 9.0})))
    assert after["shares"] == pytest.approx(1100.0)                                  # 送转：股数 x (1 + stk_div)
    assert after["cost_basis"] == pytest.approx(10000.0)                              # 总成本不变
    assert after["dividends_since_open"] == pytest.approx(500.0)                      # 现金红利 = 除权前股数 x 每股税前红利
    assert after["diluted_cost"] == pytest.approx((10000.0 - 500.0) / 1100.0)
    assert after["corporate_actions"][0]["evidence_id"] == "dividend:test"
    # 先卖出再看：卖出日补扣红利税（持有 <= 30 天 20%）
    s.add_transaction("a", type="sell", ticker=T, trade_date="2026-10-15", shares=1100, price=9.0, fees=0.0)
    v = s.valuation("a", "2026-10-15", prices({"2026-10-15": 9.0}))
    assert v["positions"] == [] and v["closed"][0]["dividends_total"] == pytest.approx(500.0)
    assert v["closed"][0]["realized_pnl"] == pytest.approx(1100 * 9.0 - 10000.0 - 500.0 * 0.2)
    assert v["checks"]["passed"]


def test_sell_on_ex_date_uses_post_split_shares_and_pre_split_dividend(store):
    """除权在同日成交之前处理：除权日当天可以卖出送转后的全部股数；现金红利按除权前股数；红利税按持有期补扣。"""
    dv = pd.DataFrame([{"ts_code": T, "ex_date": pd.Timestamp("2026-10-14"), "cash_div_tax": 0.5, "stk_div": 0.1,
                        "evidence_id": "dividend:test"}])
    s = store(dv)
    s.add_lot("a", ticker=T, buy_date="2026-10-12", shares=1000, price=10.0, fees=0.0)
    s.add_transaction("a", type="sell", ticker=T, trade_date="2026-10-14", shares=1100, price=9.0, fees=0.0)
    v = s.valuation("a", "2026-10-14", prices({"2026-10-14": 9.0}))
    c = v["closed"][0]
    assert v["positions"] == [] and c["dividends_total"] == pytest.approx(1000 * 0.5)
    assert c["realized_pnl"] == pytest.approx(1100 * 9.0 - 10000.0 - 500.0 * 0.2) and v["checks"]["passed"]


def test_user_recorded_dividend_not_double_counted_with_lake_event(store):
    dv = pd.DataFrame([{"ts_code": T, "ex_date": pd.Timestamp("2026-10-14"), "cash_div_tax": 0.5, "stk_div": 0.0,
                        "evidence_id": "dividend:test"}])
    s = store(dv)
    s.add_lot("a", ticker=T, buy_date="2026-10-12", shares=1000, price=10.0, fees=0.0)
    s.add_transaction("a", type="dividend", ticker=T, trade_date="2026-10-14", price=0.5)
    p = pos(s.valuation("a", "2026-10-14", prices({"2026-10-14": 10.0})))
    assert p["dividends_since_open"] == pytest.approx(500.0)


def test_missing_price_shows_none_not_invented(store):
    s = store()
    s.add_lot("a", ticker=T, buy_date="2026-10-12", shares=1000, price=10.0, fees=5.0)
    v = s.valuation("a", "2026-10-16", WidePrices.from_long(pd.DataFrame(
        [{"ts_code": "000001.SZ", "trade_date": "2026-10-16", "open": 1, "high": 1, "low": 1, "close": 1, "pre_close": 1,
          "vol": 1, "adj_factor": 1.0}])))
    p = pos(v)
    assert p["market_value"] is None and p["unrealized_pnl"] is None and p["notes"]
    assert v["summary"]["missing_price"] == [T]


def _sim_market():
    """三只股票 40 个交易日；600000.SH 在第 15 天除权除息（每股税前 0.5 元、每股送转 0.2）。"""
    days = pd.bdate_range("2026-03-02", periods=40)
    ex = days[15]
    paths = {"600000.SH": [10 + 0.05 * i for i in range(40)], "000001.SZ": [20 - 0.03 * i for i in range(40)],
             "600036.SH": [15 + 0.4 * ((i % 7) - 3) / 3 for i in range(40)]}
    rows = []
    for t, p in paths.items():
        adj = 1.0
        for i, d in enumerate(days):
            c = p[i]
            pre = p[i - 1] if i else c
            if t == "600000.SH" and d >= ex:
                c = (c - 0.5) / 1.2                       # 除权后的未复权价；昨收按除权参考价
                pre = (p[i - 1] - 0.5) / 1.2
                adj = 1.2 * p[15] / (p[15] - 0.5)
            rows.append({"ts_code": t, "trade_date": d, "open": c, "high": c * 1.01, "low": c * 0.99, "close": c,
                         "pre_close": pre, "vol": 1e6, "amount": 1e6 * c * 100 / 1000, "adj_factor": adj})
    px = pd.DataFrame(rows)
    order = {0: ["600000.SH", "000001.SZ", "600036.SH"], 10: ["600000.SH", "600036.SH", "000001.SZ"],
             20: ["600036.SH", "000001.SZ", "600000.SH"], 30: ["000001.SZ", "600000.SH", "600036.SH"]}
    sc = pd.DataFrame([{"as_of": days[k], "ticker": t, "score": 3 - j} for k, ts in order.items() for j, t in enumerate(ts)])
    dv = pd.DataFrame([{"ts_code": "600000.SH", "end_date": "20251231", "div_proc": "实施", "ex_date": ex.strftime("%Y%m%d"),
                        "cash_div_tax": 0.5, "stk_div": 0.2}])
    return days, px, sc, dv


def test_same_basis_as_ledger_simulator(monkeypatch):
    """B2 验收：分红送转按除权日调整、成本、分红、T+1、已实现盈亏与 line_a.ledger（LedgerSimulator + assemble）同口径。
    用模拟器自己的成交流水重放，逐日逐只比较。"""
    from quantmind.line_a import ledger as lg
    from quantmind.line_a.sim_account import SimConfig
    from quantmind.v2.exits.sanity import ledger_txns
    from quantmind.v2.holdings.refdata import RefData, prepare_dividends
    from quantmind.v2.holdings.valuation import replay, value_account
    days, px, sc, dv = _sim_market()
    monkeypatch.setattr(lg, "_names", lambda: {})
    monkeypatch.setattr(lg, "_index_close", lambda a, b: pd.DataFrame())
    cfg = SimConfig(aum=1e5, top_n=2, rebalance_step=1, universe_size=None, buffer_mult=None, participation=None)
    sim = lg.LedgerSimulator(sc, px, cfg, start=days[0], end=days[-1], dividends=dv)
    led = lg.assemble(sim, sim.run(), {"account": "synthetic"})
    assert led["meta"]["checks"]["passed"]
    trades, positions = led["trades"], led["positions"]
    assert (trades["side"] == "sell").sum() >= 3 and len(led["actions"]) == 1           # 有部分卖出、有一次除权
    stocks = pd.DataFrame({"name": "", "list_date": pd.Timestamp("2000-01-04"), "delist_date": pd.NaT, "list_status": "L"},
                          index=pd.Index(sorted(px["ts_code"].unique()), name="ts_code"))
    ref = RefData(stocks=stocks, trading_days=days, today=days[-1], dividends=prepare_dividends(dv))
    prices = WidePrices.from_long(px)
    txns = ledger_txns(trades)
    n = 0
    for d, g in positions.groupby("date"):
        v = value_account({t: [x for x in tx if pd.Timestamp(x["trade_date"]) <= d] for t, tx in txns.items()}, d, prices, ref)
        mine = {r["ticker"]: r for r in v["positions"]}
        assert set(mine) == set(g["ticker"])
        for r in g.itertuples():
            m = mine[r.ticker]
            assert m["shares"] == pytest.approx(r.shares) and m["cost_basis"] == pytest.approx(r.cost_basis)
            assert m["dividends_since_open"] == pytest.approx(r.dividends) and m["sellable_today"] == pytest.approx(r.available)
            assert m["market_value"] == pytest.approx(r.value)
            n += 1
        assert v["checks"]["passed"]
    assert n > 40
    realized = trades[trades["side"] != "buy"].groupby("ticker")["realized_pnl"].sum()
    for t, tx in txns.items():
        assert replay(t, tx, ref.corporate_actions(t)).realized_pnl == pytest.approx(float(realized.get(t, 0.0)), abs=1e-6)


def test_partial_sell_realized_pnl_and_moving_average_cost(store):
    s = store()
    s.add_lot("a", ticker=T, buy_date="2026-10-12", shares=1000, price=10.0, fees=5.0)
    s.add_transaction("a", type="sell", ticker=T, trade_date="2026-10-14", shares=400, price=12.0, fees=10.0)
    v = s.valuation("a", "2026-10-16", prices({"2026-10-16": 12.0}))
    p = pos(v)
    assert p["shares"] == 600 and p["cost_basis"] == pytest.approx(10005.0 * 0.6)
    assert p["realized_pnl"] == pytest.approx(400 * 12.0 - 10 - 10005.0 * 0.4)
    assert p["sold_fraction_since_open"] == pytest.approx(0.4) and v["checks"]["passed"]
