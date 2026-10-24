"""V2 Beta B1：个人持仓账本（SQLite）——迁移、增删改查、校验、T+1 与超卖、CSV 导入导出。全部用临时库和合成参考数据."""
from __future__ import annotations

import os
import sqlite3
import stat
from pathlib import Path

import pandas as pd
import pytest

from quantmind.v2.holdings import store as hs
from quantmind.v2.holdings.refdata import RefData
from quantmind.v2.holdings.store import HoldingsStore, ValidationError, sell_lot_ok

TODAY = pd.Timestamp("2026-10-23")
HOLIDAY = pd.Timestamp("2026-10-01")


def make_ref(dividends: pd.DataFrame | None = None) -> RefData:
    stocks = pd.DataFrame({
        "name": ["浦发银行", "宁德时代", "中芯国际", "北交样本", "已退市"],
        "list_date": pd.to_datetime(["1999-11-10", "2018-06-11", "2020-07-16", "2021-11-15", "1990-12-01"]),
        "delist_date": [pd.NaT, pd.NaT, pd.NaT, pd.NaT, pd.Timestamp("2026-07-14")],
        "list_status": ["L", "L", "L", "L", "D"]},
        index=pd.Index(["600000.SH", "300750.SZ", "688981.SH", "830799.BJ", "000004.SZ"], name="ts_code"))
    days = pd.bdate_range("2019-01-02", "2027-12-31")
    days = days[days != HOLIDAY]
    return RefData(stocks=stocks, trading_days=days, today=TODAY, dividends=dividends)


@pytest.fixture
def ref():
    return make_ref()


@pytest.fixture
def st(tmp_path, ref):
    s = HoldingsStore(tmp_path / "h.sqlite", refdata=ref)
    s.create_account("主账户", "均衡", capital=100000)
    return s


def buy(st, ticker="600000.SH", d="2026-10-12", n=1000, price=10.0, fees=5.0, **kw):
    return st.add_lot("主账户", ticker=ticker, buy_date=d, shares=n, price=price, fees=fees, **kw)


# ---------------------------------------------------------------------------- 迁移与路径
def test_fresh_db_is_at_latest_schema_and_migrations_recorded(tmp_path, ref):
    s = HoldingsStore(tmp_path / "a.sqlite", refdata=ref)
    assert s.version == hs.SCHEMA_VERSION
    con = sqlite3.connect(tmp_path / "a.sqlite")
    assert [r[0] for r in con.execute("SELECT version FROM schema_migrations ORDER BY version")] == [v for v, _ in hs.MIGRATIONS]
    assert con.execute("PRAGMA user_version").fetchone()[0] == hs.SCHEMA_VERSION


def test_upgrade_from_v1_keeps_data(tmp_path, ref):
    p = tmp_path / "old.sqlite"
    con = sqlite3.connect(p, isolation_level=None)
    assert hs.migrate(con, upto=1) == 1
    con.execute("INSERT INTO accounts(name, style_preference, capital, created_at, updated_at) VALUES ('旧','稳健',NULL,'x','x')")
    con.close()
    s = HoldingsStore(p, refdata=ref)
    assert s.version == hs.SCHEMA_VERSION
    a = s.get_account("旧")
    assert a["style_preference"] == "稳健" and a["boards"] == ["MAIN", "CHINEXT"]


def test_default_db_is_outside_git_and_refused_under_pytest(monkeypatch):
    assert not str(hs.DEFAULT_DB).startswith("/home/lenovo/projects/")
    monkeypatch.delenv(hs.ENV_DB, raising=False)
    with pytest.raises(RuntimeError):
        hs.db_path()


def test_env_var_selects_db(monkeypatch, tmp_path, ref):
    monkeypatch.setenv(hs.ENV_DB, str(tmp_path / "env.sqlite"))
    s = HoldingsStore(refdata=ref)
    assert s.path == (tmp_path / "env.sqlite").resolve()


@pytest.mark.skipif(os.name != "posix", reason="POSIX 权限")
def test_new_db_file_is_private(tmp_path, ref):
    HoldingsStore(tmp_path / "sub" / "p.sqlite", refdata=ref)
    assert stat.S_IMODE((tmp_path / "sub" / "p.sqlite").stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "sub").stat().st_mode) == 0o700


# ---------------------------------------------------------------------------- 账户
def test_account_crud_and_validation(st):
    a = st.update_account("主账户", style_preference="激进", capital=None, boards=["STAR", "MAIN"])
    assert a["style_preference"] == "激进" and a["capital"] is None and a["boards"] == ["MAIN", "STAR"]
    with pytest.raises(ValidationError) as e:
        st.create_account("主账户", "保守", capital=-1, boards=["NASDAQ"])
    fields = {x["field"] for x in e.value.errors}
    assert {"style_preference", "capital", "boards"} <= fields
    with pytest.raises(ValidationError):
        st.create_account("123", "均衡")
    st.create_account("第二", "共识")
    assert [x["name"] for x in st.list_accounts()] == ["主账户", "第二"]
    buy(st)
    out = st.delete_account("主账户")
    assert out["cascade"]["lots"] == 1 and out["cascade"]["transactions"] == 1
    assert [x["name"] for x in st.list_accounts()] == ["第二"]


# ---------------------------------------------------------------------------- 买入校验
@pytest.mark.parametrize("ticker,n,ok", [
    ("600000.SH", 100, True), ("600000.SH", 150, False), ("600000.SH", 50, False), ("300750.SZ", 200, True),
    ("688981.SH", 200, True), ("688981.SH", 201, True), ("688981.SH", 150, False),
    ("830799.BJ", 100, True), ("830799.BJ", 101, True), ("830799.BJ", 99, False)])
def test_buy_board_lots(st, ticker, n, ok):
    if ok:
        assert buy(st, ticker=ticker, n=n)["shares"] == n
    else:
        with pytest.raises(ValidationError) as e:
            buy(st, ticker=ticker, n=n)
        assert e.value.errors[0]["field"] == "shares"


def test_corporate_action_odd_lot_allowed_but_needs_note(st):
    with pytest.raises(ValidationError):
        st.add_lot("主账户", ticker="600000.SH", buy_date="2026-10-12", shares=30, origin="corporate_action")
    lot = st.add_lot("主账户", ticker="600000.SH", buy_date="2026-10-12", shares=30, origin="corporate_action", note="送股")
    assert lot["shares"] == 30 and lot["price"] == 0.0


@pytest.mark.parametrize("field,value,msg", [
    ("ticker", "600000", "代码格式"), ("ticker", "600001.SH", "不在股票代码表"), ("buy_date", "2026-10-24", "晚于今天"),
    ("buy_date", "2026-10-03", "不是交易日"), ("buy_date", "2026-10-01", "不是交易日"), ("buy_date", "2026/10/12", "日期格式"),
    ("price", 0, "应大于 0"), ("price", "abc", "数字"), ("fees", -1, "不能为负"), ("shares", 100.5, "整数")])
def test_buy_input_validation(st, field, value, msg):
    f = {"ticker": "600000.SH", "buy_date": "2026-10-12", "shares": 100, "price": 10.0, "fees": 5.0} | {field: value}
    with pytest.raises(ValidationError) as e:
        st.add_lot("主账户", **f)
    assert any(msg in x["msg"] for x in e.value.errors), e.value.errors


def test_listing_window_and_all_errors_returned_together(st):
    with pytest.raises(ValidationError) as e:
        st.add_lot("主账户", ticker="000004.SZ", buy_date="2026-08-03", shares=150, price=-1)
    msgs = " ".join(x["msg"] for x in e.value.errors)
    assert "退市日" in msgs and "应大于 0" in msgs and "100 股的整数倍" in msgs
    with pytest.raises(ValidationError) as e:
        buy(st, ticker="688981.SH", d="2020-07-15", n=200)
    assert "上市日" in e.value.errors[0]["msg"]


def test_date_before_calendar_only_checks_weekday(st):
    st._ref = make_ref()
    st.ref.trading_days = st.ref.trading_days[st.ref.trading_days >= pd.Timestamp("2019-01-02")]
    out = buy(st, d="2018-12-28")
    assert any("早于交易日历起点" in w for w in out["warnings"])
    with pytest.raises(ValidationError):
        buy(st, d="2018-12-29")


def test_missing_fees_warns_not_invented(st):
    out = st.add_lot("主账户", ticker="600000.SH", buy_date="2026-10-12", shares=100, price=10.0)
    assert out["fees"] == 0.0 and any("没有填写买入费用" in w for w in out["warnings"])


# ---------------------------------------------------------------------------- 卖出、T+1、超卖
def test_t_plus_1_same_day_sell_rejected_and_rolled_back(st):
    buy(st, d="2026-10-12")
    with pytest.raises(ValidationError) as e:
        st.add_transaction("主账户", type="sell", ticker="600000.SH", trade_date="2026-10-12", shares=100, price=10.5, fees=5)
    assert "T+1" in e.value.errors[0]["msg"]
    assert len(st.list_transactions("主账户")) == 1


def test_oversell_rejected(st):
    buy(st, n=500)
    with pytest.raises(ValidationError):
        st.add_transaction("主账户", type="sell", ticker="600000.SH", trade_date="2026-10-13", shares=600, price=10.5, fees=5)
    st.add_transaction("主账户", type="sell", ticker="600000.SH", trade_date="2026-10-13", shares=500, price=10.5, fees=5)


def test_partial_sell_lot_rules_with_odd_lot(st):
    buy(st, n=200)
    st.add_lot("主账户", ticker="600000.SH", buy_date="2026-10-13", shares=50, origin="corporate_action", note="送转零股")
    with pytest.raises(ValidationError) as e:
        st.add_transaction("主账户", type="sell", ticker="600000.SH", trade_date="2026-10-14", shares=120, price=11, fees=5)
    assert "零股" in e.value.errors[0]["msg"]
    st.add_transaction("主账户", type="sell", ticker="600000.SH", trade_date="2026-10-14", shares=150, price=11, fees=5)
    st.add_transaction("主账户", type="sell", ticker="600000.SH", trade_date="2026-10-15", shares=100, price=11, fees=5)


def test_sell_lot_ok_star_and_bse():
    assert sell_lot_ok("688981.SH", 150, 350) is not None
    assert sell_lot_ok("688981.SH", 200, 350) is None
    assert sell_lot_ok("688981.SH", 150, 150) is None                 # 余额一次卖完
    assert sell_lot_ok("830799.BJ", 99, 300) is not None and sell_lot_ok("830799.BJ", 101, 300) is None


def test_deleting_buy_that_backs_a_sell_is_rejected(st):
    lot = buy(st, n=500)
    st.add_transaction("主账户", type="sell", ticker="600000.SH", trade_date="2026-10-13", shares=500, price=10.5, fees=5)
    with pytest.raises(ValidationError):
        st.delete_lot(lot["id"])
    assert len(st.list_lots("主账户")) == 1


def test_update_lot_syncs_transaction_and_rejects_ticker_change(st):
    lot = buy(st, n=500)
    st.update_lot(lot["id"], shares=600, rationale="加仓逻辑")
    tx = st.list_transactions("主账户")
    assert tx[0]["shares"] == 600 and st.get_lot(lot["id"])["rationale"] == "加仓逻辑"
    with pytest.raises(ValidationError):
        st.update_lot(lot["id"], ticker="300750.SZ")
    with pytest.raises(ValidationError):
        st.update_lot(lot["id"], shares=650)


def test_dividend_and_adjust_transactions(st):
    buy(st, n=1000)
    with pytest.raises(ValidationError):
        st.add_transaction("主账户", type="adjust", ticker="600000.SH", trade_date="2026-10-13", shares=300)  # 缺备注
    st.add_transaction("主账户", type="adjust", ticker="600000.SH", trade_date="2026-10-13", shares=300, note="10 送 3")
    st.add_transaction("主账户", type="dividend", ticker="600000.SH", trade_date="2026-10-14", price=0.2)
    v = st.valuation("主账户", "2026-10-15", None)
    p = v["positions"][0]
    assert p["shares"] == 1300 and p["dividends_since_open"] == pytest.approx(1300 * 0.2)
    with pytest.raises(ValidationError):
        st.add_transaction("主账户", type="dividend", ticker="600000.SH", trade_date="2026-10-14", price=0.2, shares=100)


def test_tags_and_rationale_attached_to_valuation(st):
    buy(st, rationale="低估值 + 回购", tags="价值;回购")
    v = st.valuation("主账户", "2026-10-15", None)
    r = v["positions"][0]["rationales"][0]
    assert r["rationale"] == "低估值 + 回购" and r["tags"] == ["价值", "回购"]


# ---------------------------------------------------------------------------- 关注 / 模拟
def test_watchlist_focus_and_simulated(st):
    w = st.add_watch("主账户", ticker="300750.SZ", kind="focus", rationale="等回调")
    assert not w["simulated"]
    with pytest.raises(ValidationError):
        st.add_watch("主账户", ticker="300750.SZ", kind="focus")
    with pytest.raises(ValidationError):
        st.add_watch("主账户", ticker="688981.SH", kind="simulated", sim_shares=100, sim_price=50, sim_date="2026-10-12")
    s = st.add_watch("主账户", ticker="688981.SH", kind="simulated", sim_shares=200, sim_price=50, sim_date="2026-10-12")
    assert s["simulated"] and s["sim_shares"] == 200
    with pytest.raises(ValidationError):
        st.add_watch("主账户", ticker="600000.SH", kind="focus", sim_shares=100)
    st.update_watch(s["id"], sim_price=51)
    assert [x["kind"] for x in st.list_watch("主账户")] == ["focus", "simulated"]
    st.delete_watch(w["id"])
    assert len(st.list_watch("主账户")) == 1


# ---------------------------------------------------------------------------- CSV
def test_csv_round_trip(st):
    buy(st, n=1000, rationale="逻辑, 带逗号", tags=["a", "b"])
    st.add_lot("主账户", ticker="600000.SH", buy_date="2026-10-13", shares=30, origin="corporate_action", note="送股")
    st.add_transaction("主账户", type="sell", ticker="600000.SH", trade_date="2026-10-14", shares=500, price=11, fees=5)
    st.add_transaction("主账户", type="dividend", ticker="600000.SH", trade_date="2026-10-15", price=0.1)
    st.add_watch("主账户", ticker="300750.SZ", kind="focus")
    st.create_account("副本", "均衡")
    for kind in ("lots", "transactions", "watchlist"):
        res = st.import_csv("副本", kind, st.export_csv("主账户", kind))
        assert res["committed"] and not res["errors"], res
    a = st.valuation("主账户", "2026-10-16", None)["positions"][0]
    b = st.valuation("副本", "2026-10-16", None)["positions"][0]
    for k in ("shares", "cost_basis", "realized_pnl", "dividends_since_open"):
        assert a[k] == pytest.approx(b[k])
    assert b["rationales"][-1]["rationale"] == "逻辑, 带逗号"


def test_csv_import_is_all_or_nothing_with_line_numbers(st):
    txt = "ticker,buy_date,shares,price,fees\n600000.SH,2026-10-12,100,10,5\n600000.SH,2026-10-12,150,10,5\nBAD,2026-10-12,100,10,5\n"
    res = st.import_csv("主账户", "lots", txt)
    assert not res["committed"] and res["imported"] == 0 and {e["line"] for e in res["errors"]} == {3, 4}
    assert st.list_lots("主账户") == []
    ok = st.import_csv("主账户", "lots", "ticker,buy_date,shares,price\n600000.SH,2026-10-12,100,10\n", dry_run=True)
    assert ok["valid_rows"] == 1 and not ok["committed"] and st.list_lots("主账户") == []
    with pytest.raises(ValidationError):
        st.import_csv("主账户", "lots", "ticker,shares\n600000.SH,100\n")


def test_price_outside_day_range_warns_and_suspended_day_noted(tmp_path, ref):
    from quantmind.v2.holdings.prices import WidePrices
    px = WidePrices.from_long(pd.DataFrame([{"ts_code": "600000.SH", "trade_date": "2026-10-12", "open": 10.0, "high": 10.2,
                                             "low": 9.8, "close": 10.0, "pre_close": 10.0, "vol": 100.0, "adj_factor": 1.0}]))
    s = HoldingsStore(tmp_path / "w.sqlite", refdata=ref, prices=px)
    s.create_account("a", "均衡")
    assert s.add_lot("a", ticker="600000.SH", buy_date="2026-10-12", shares=100, price=10.1, fees=5)["warnings"] == []
    w = s.add_lot("a", ticker="600000.SH", buy_date="2026-10-12", shares=100, price=12.0, fees=5)["warnings"]
    assert any("不在 2026-10-12 的最低 9.8 ～ 最高 10.2 之间" in x for x in w)
    w = s.add_lot("a", ticker="600000.SH", buy_date="2026-10-13", shares=100, price=10.0, fees=5)["warnings"]
    assert any("没有" in x and "行情" in x for x in w)


def test_store_module_has_no_logging_of_holdings():
    src = Path(hs.__file__).read_text(encoding="utf-8")
    assert "import logging" not in src and "print(" not in src
