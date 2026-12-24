"""T-064：数据湖 → v1 非价格数据表。重点是时点正确：任何一行只能用到其可用日之前已公布的版本。"""
from __future__ import annotations

import sys

import numpy as np
import pandas as pd
import pytest

from quantmind.research.a1min import lake_nonprice as ln

CAL = pd.bdate_range("2018-01-01", "2024-12-31").strftime("%Y%m%d").astype(int).to_numpy()
ENDS = [f"{y}{m}" for y in range(2018, 2024) for m in ("0331", "0630", "0930", "1231")]


def test_next_trading_day_is_strictly_later_and_never_early():
    cal = np.array([20240102, 20240103, 20240108])
    got = ln.next_trading_day([20240101, 20240102, 20240104, 20240108, 0], cal)
    assert got.tolist() == [20240102, 20240103, 20240108, 0, 0]          # 日历不够长或没有公告日：0，由调用方丢弃


def test_to_ymd_formats():
    for s in (pd.Series(["20240105", None]), pd.Series(["2024-01-05", ""]), pd.Series([20240105, np.nan]),
              pd.Series([pd.Timestamp("2024-01-05"), pd.NaT])):
        assert ln.to_ymd(s).tolist() == [20240105, 0]


def daily_basic(days, code="600000.SH", **kw) -> pd.DataFrame:
    d = pd.DataFrame({"ts_code": code, "trade_date": [str(x) for x in days], "total_mv": 100.0, "circ_mv": 80.0, "total_share": 10.0,
                      "float_share": 8.0, "free_share": 6.0, "turnover_rate": 1.0, "turnover_rate_f": 1.5, "volume_ratio": 1.1,
                      "pe_ttm": 10.0, "pb": 2.0, "ps_ttm": 5.0, "dv_ttm": 3.0})
    return d.assign(**kw)


def test_daily_basic_lags_accounting_items_one_row_and_uses_todays_value():
    d = daily_basic([20240102, 20240103, 20240104], total_mv=[100.0, 200.0, 50.0], pe_ttm=[10.0, None, 5.0], dv_ttm=[3.0, None, 3.0])
    r = ln.daily_basic_table(d).set_index("avail_date")
    assert r.loc[20240102, ["ep_ttm", "bp", "is_loss_ttm"]].isna().all()                # 第一天没有上一条
    assert r.loc[20240103, "ep_ttm"] == pytest.approx((100 / 10) / 200) and r.loc[20240103, "is_loss_ttm"] == 0
    assert np.isnan(r.loc[20240104, "ep_ttm"]) and r.loc[20240104, "is_loss_ttm"] == 1  # 前一天是亏损
    assert r.loc[20240104, "bp"] == pytest.approx((200 / 2) / 50)
    assert r.loc[20240103, "dp_ttm"] == pytest.approx(100 * 0.03 / 200) and np.isnan(r.loc[20240104, "dp_ttm"])


def test_daily_basic_by_year_chunks_equal_whole(tmp_path):
    days = [x for x in CAL if 20221201 <= x <= 20240201]
    rng = np.random.default_rng(0)
    d = pd.concat([daily_basic(days if c != "000002.SZ" else days[:5] + days[-30:], c, total_mv=rng.uniform(50, 99, len(days if c != "000002.SZ" else days[:35])),
                               pe_ttm=rng.uniform(5, 50, len(days if c != "000002.SZ" else days[:35])))
                   for c in ("600000.SH", "000001.SZ", "000002.SZ")], ignore_index=True)          # 000002 停牌跨年
    d.to_parquet(tmp_path / "db.parquet")
    got = pd.concat(ln.daily_basic_chunks(tmp_path / "db.parquet")).sort_values(["code", "avail_date"]).reset_index(drop=True)
    pd.testing.assert_frame_equal(got, ln.daily_basic_table(d))


def test_moneyflow_shares():
    m = pd.DataFrame({"ts_code": ["600000.SH"], "trade_date": ["20240102"], "buy_sm_amount": 10.0, "buy_md_amount": 20.0, "buy_lg_amount": 30.0,
                      "buy_elg_amount": 40.0, "sell_sm_amount": 25.0, "sell_md_amount": 25.0, "sell_lg_amount": 25.0, "sell_elg_amount": 25.0,
                      "net_mf_amount": 20.0})
    r = ln.moneyflow_table(m).iloc[0]
    assert r["mf_amount"] == 100 and r["net_sm_r"] == pytest.approx(-0.15) and r["net_elg_r"] == pytest.approx(0.15)
    assert sum(r[f"net_{k}_r"] for k in ("sm", "md", "lg", "elg")) == pytest.approx(0)
    assert sum(r[f"shr_{k}"] for k in ("sm", "md", "lg", "elg")) == pytest.approx(1) and r["net_mf_r"] == pytest.approx(0.2)


# ---------------------------------------------------------------- 财务
def statements(seed: int, n: int = 6) -> dict[str, pd.DataFrame]:
    """随机的三大报表：公告日随机、约两成有更正（更正日更晚）、个别期缺失，另有同日两行（原始与更正）。"""
    rng = np.random.default_rng(seed)
    cols = {"income": ln.INCOME[:3], "balancesheet": ln.BALANCE[:3], "cashflow": ln.CASHFLOW}
    out = {}
    for name, cs in cols.items():
        rows = []
        for i in range(n):
            for e in ENDS:
                if rng.random() < 0.04:
                    continue
                ann = pd.Timestamp(e) + pd.Timedelta(days=int(rng.integers(15, 118)))
                base = dict(zip(cs, rng.uniform(1, 9, len(cs)) * (1 + int(e[4:6]) / 3), strict=True))
                rows.append({"ts_code": f"{600000 + i}.SH", "ann_date": f"{ann:%Y%m%d}", "f_ann_date": f"{ann:%Y%m%d}", "end_date": e, "update_flag": "0", **base})
                if rng.random() < 0.2:
                    late = ann + pd.Timedelta(days=int(rng.choice([0, 30, 200, 400])))
                    rows.append({**rows[-1], "f_ann_date": f"{late:%Y%m%d}", "update_flag": "1", **{c: v * rng.uniform(0.5, 1.5) for c, v in base.items()}})
        out[name] = pd.DataFrame(rows).sample(frac=1, random_state=seed)
    return out


def brute_force(s: dict[str, pd.DataFrame], code: str, asof: int) -> dict:
    """另写一遍：asof 当天能看到的版本里，逐期取最新，再按定义算。"""
    seen = {}
    for name, t in s.items():
        t = t[t["ts_code"] == code].assign(av=lambda x: ln.next_trading_day(x["f_ann_date"].astype(int), CAL))
        t = t[(t["av"] > 0) & (t["av"] <= asof)].sort_values(["av", "f_ann_date", "update_flag"], ascending=[True, True, False])
        seen[name] = {e: g.iloc[-1] for e, g in t.groupby("end_date")}
    p = max(seen["income"])
    y, md = int(p[:4]), p[4:]

    def get(name, end, c):
        r = seen[name].get(end)
        return np.nan if r is None else float(r[c])

    def ttm(name, c):
        return get(name, p, c) if md == "1231" else get(name, p, c) + get(name, f"{y - 1}1231", c) - get(name, f"{y - 1}{md}", c)

    def quarter(k, c):
        e = ENDS[ENDS.index(p) - k] if ENDS.index(p) >= k else None
        if e is None:
            return np.nan
        prev = 0.0 if e[4:] == "0331" else get("income", ENDS[ENDS.index(e) - 1], c)
        return get("income", e, c) - prev

    a, ni, rev = get("balancesheet", p, "total_assets"), ttm("income", "n_income_attr_p"), ttm("income", "revenue")
    q0, q4 = quarter(0, "n_income_attr_p"), quarter(4, "n_income_attr_p")
    d = np.array([quarter(j, "n_income_attr_p") - quarter(j + 4, "n_income_attr_p") for j in range(1, 9)])
    d = d[np.isfinite(d)]
    r4 = quarter(4, "revenue")
    return {"report_date": int(p), "rev_q_yoy": quarter(0, "revenue") / r4 - 1 if r4 > 0 else np.nan, "ni_q_yoy": (q0 - q4) / abs(q4),
            "sue_like": (q0 - q4) / d.std(ddof=1) if len(d) >= 4 else np.nan, "roe_ttm": ni / get("balancesheet", p, "total_hldr_eqy_exc_min_int"),
            "roa_ttm": ni / a, "gm_ttm": (rev - ttm("income", "oper_cost")) / rev if rev > 0 else np.nan,
            "ncfo_ttm_a": ttm("cashflow", "n_cashflow_act") / a, "accrual_ttm": (ni - ttm("cashflow", "n_cashflow_act")) / a,
            "capex_ttm_a": ttm("cashflow", "c_pay_acq_const_fiolta") / a, "lev": get("balancesheet", p, "total_liab") / a,
            "asset_growth": a / get("balancesheet", f"{y - 1}{md}", "total_assets") - 1}


@pytest.mark.parametrize("seed", [1, 2])
def test_fundamentals_equal_brute_force(seed):
    s = statements(seed)
    r = ln.fundamental_table(s["income"], s["balancesheet"], s["cashflow"], CAL)
    checked = 0
    for t in r.sample(60, random_state=seed).itertuples():
        want = brute_force(s, f"{t.code}.SH", t.avail_date)
        for k, v in want.items():
            assert getattr(t, k) == pytest.approx(v, rel=1e-9, nan_ok=True), (t.code, t.avail_date, k)
            checked += np.isfinite(v)
    assert checked > 400
    assert r["rd_ttm_a"].isna().all() and r["goodwill_a"].isna().all()                  # 湖里没有的列给空，不报错


def test_fundamentals_never_use_later_versions():
    s, limit = statements(3), 20220613                                                  # 周一；周末公告也在这天可用
    full = ln.fundamental_table(s["income"], s["balancesheet"], s["cashflow"], CAL)
    past = ln.fundamental_table(*(t[t["f_ann_date"].astype(int) < limit] for t in s.values()), CAL)
    assert past["avail_date"].max() <= limit
    pd.testing.assert_frame_equal(full[full["avail_date"] <= limit].reset_index(drop=True), past.reset_index(drop=True))


def test_same_day_correction_uses_the_original():
    s = {k: v[v["ts_code"] == "600000.SH"].iloc[:0] for k, v in statements(1).items()}
    row = {"ts_code": "600000.SH", "ann_date": "20200420", "f_ann_date": "20200420", "end_date": "20191231"}
    inc = pd.DataFrame([{**row, "update_flag": "1", "revenue": 9.0, "n_income_attr_p": 9.0, "oper_cost": 0.0},
                        {**row, "update_flag": "0", "revenue": 5.0, "n_income_attr_p": 2.0, "oper_cost": 1.0}])
    v = ln.statement_versions(inc, ln.INCOME, CAL)
    assert len(v) == 1 and v.loc[0, "revenue"] == 5.0 and v.loc[0, "avail"] == 20200421
    assert ln.fundamental_table(inc, s["balancesheet"], s["cashflow"], CAL).loc[0, "gm_ttm"] == pytest.approx(0.8)


def test_gross_margin_falls_back_to_fina_indicator():
    row = {"ts_code": "600000.SH", "ann_date": "20200420", "f_ann_date": "20200420", "end_date": "20191231", "update_flag": "0"}
    inc = pd.DataFrame([{**row, "revenue": 200.0, "n_income_attr_p": 20.0}])
    bal = pd.DataFrame([{**row, "total_assets": 100.0, "total_liab": 40.0, "total_hldr_eqy_exc_min_int": 50.0}])
    cfs = pd.DataFrame([{**row, "n_cashflow_act": 1.0, "c_pay_acq_const_fiolta": 1.0}])
    fina = pd.DataFrame([{"ts_code": "600000.SH", "ann_date": "20200420", "end_date": "20191231", "update_flag": "0", "grossprofit_margin": 30.0}])
    r = ln.fundamental_table(inc, bal, cfs, CAL, fina).iloc[-1]
    assert r["gm_ttm"] == pytest.approx(0.30) and r["gpa_ttm"] == pytest.approx(0.60) and r["lev"] == pytest.approx(0.4)


# ---------------------------------------------------------------- ST、对照、命令行
def test_st_flags():
    n = pd.DataFrame({"ts_code": ["600000.SH"] * 3 + ["000001.SZ"], "name": ["ST甲", "*ST甲", "甲股份", "乙股份"],
                      "start_date": ["20240102", "20240104", "20240108", "20200101"], "end_date": ["20240103", "20240105", None, None]})
    r = ln.st_flag_table(n, CAL)
    assert set(r["code"]) == {"600000"} and r["avail_date"].tolist() == [20240102, 20240103, 20240104, 20240105]
    assert r["is_star_st"].tolist() == [0, 0, 1, 1] and (r["is_st"] == 1).all()


def test_compare_reports_rank_correlation():
    a = pd.DataFrame({"code": ["1", "2", "3", "4"], "avail_date": 20240102, "x": [1.0, 2.0, 3.0, np.nan]})
    r = ln.compare(a, a.assign(x=[10.0, 20.0, 30.0, 40.0]), ["x"]).loc["x"]
    assert r["n_both"] == 3 and r["rank_corr"] == pytest.approx(1) and r["within_1pct"] == 0 and r["notna_new"] == 1
    old = pd.DataFrame({"code": ["1", "1"], "avail_date": [20240105, 20240110], "x": [1.0, 2.0]})
    new = pd.DataFrame({"code": ["1", "1", "1"], "avail_date": [20240104, 20240109, 20240111], "x": [1.0, 2.0, 9.0]})
    assert ln.compare(old, new, ["x"], asof=True).loc["x", "within_1pct"] == 1                # 向后取最近一行，不会取到 0111


def test_command_line_end_to_end(tmp_path, monkeypatch, capsys):
    root, s = tmp_path / "data", statements(5)
    (root / "lake/events").mkdir(parents=True)
    (root / "lake_pit").mkdir()
    pd.DataFrame({"cal_date": CAL.astype(str), "is_open": 1}).to_parquet(root / "lake/trade_cal_sse.parquet")
    days = [x for x in CAL if 20231201 <= x <= 20240301]
    db = pd.concat([daily_basic(days, f"{600000 + i}.SH", pe_ttm=np.linspace(5, 9 + i, len(days))) for i in range(4)])
    db.to_parquet(root / "lake/daily_basic.parquet")
    mf = db[["ts_code", "trade_date"]].assign(net_mf_amount=1.0, **{f"{a}_{k}_amount": 5.0 for a in ("buy", "sell") for k in ("sm", "md", "lg", "elg")})
    mf.to_parquet(root / "lake/events/moneyflow_20240301.parquet")
    nm = pd.DataFrame({"ts_code": ["600001.SH"], "name": ["*ST甲"], "start_date": ["20240102"], "end_date": [None]})
    for k in ("namechange_full_20240301", "namechange_20240301"):
        nm.to_parquet(root / f"lake/events/{k}.parquet")
    for k, t in s.items():
        t.to_parquet(root / f"lake_pit/{k}.parquet")
    s["income"][["ts_code", "ann_date", "end_date", "update_flag"]].assign(grossprofit_margin=30.0).to_parquet(root / "lake_pit/fina_indicator.parquet")

    def run(out, *extra):
        monkeypatch.setattr(sys, "argv", ["x", "--data-root", str(root), "--out", str(out), *extra])
        ln.main()

    run(tmp_path / "a")
    run(tmp_path / "b", "--compare-with", str(tmp_path / "a"))
    r = pd.read_csv(tmp_path / "b/compare_fundamental.csv", index_col=0)
    assert (r["within_1pct"].dropna() == 1).all() and "rd_ttm_a" not in r.index
    assert '"rd_ttm_a", "goodwill_a", "cash_a"' in capsys.readouterr().out
    with pytest.raises(SystemExit):
        run(tmp_path / "a")                                                              # 不覆盖已有产物
