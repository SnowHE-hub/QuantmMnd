"""A2 四维特征：时点正确（注入未来记录 → 特征不变；注入当时已可得的记录 → 特征改变，证明注入确实走到了计算）、
批内与单日一致、确定性、注册表完整、时点规则与百分位的单元测试。用真实数据湖（只读）；数据不在就跳过。
为控制内存与时间，真实数据的测试只取研究池里 40 只股票（pools 参数）。"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quantmind.v2.pillars.common import (
    LAKE,
    Calendar,
    avail_cninfo,
    avail_date_only,
    pct_vs_ref,
    pct_vs_ref_grouped,
    to_ts,
)
from quantmind.v2.pillars.spec import PILLARS

HAVE_DATA = (LAKE / "daily_basic.parquet").exists()
need_data = pytest.mark.skipif(not HAVE_DATA, reason="no data lake")
D = pd.Timestamp("2024-06-28")


# ---------------------------------------------------------------- 单元：时点规则与百分位
def _cal():
    days = pd.bdate_range("2024-01-01", "2024-03-29")
    days = days[~days.isin(pd.to_datetime(["2024-02-12", "2024-02-13"]))]       # 两个"节假日"
    return Calendar(days)


def test_date_only_is_next_trading_day():
    cal = _cal()
    s = pd.Series(["20240105", "20240106", "20240209", "20240211", None])
    got = avail_date_only(s, cal)
    exp = pd.to_datetime(["2024-01-08", "2024-01-08", "2024-02-14", "2024-02-14", None])
    assert list(got) == list(exp)


def test_cninfo_intraday_rule():
    cal = _cal()
    s = pd.Series(["2024-01-05T00:00:00+08:00", "2024-01-05T10:30:00+08:00", "2024-01-05T15:00:00+08:00",
                   "2024-01-05T16:10:00+08:00", "2024-01-06T10:00:00+08:00"])
    day, av = avail_cninfo(s, cal, "15:00:00")
    assert list(av) == list(pd.to_datetime(["2024-01-08", "2024-01-05", "2024-01-05", "2024-01-08", "2024-01-08"]))
    assert list(day) == list(pd.to_datetime(["2024-01-05"] * 4 + ["2024-01-06"]))


def test_pct_vs_ref_is_independent_of_extra_rows():
    ref = pd.Series([1.0, 2.0, 3.0, 4.0], index=list("abcd"))
    v = pd.Series([1.0, 2.0, 3.0, 4.0, 100.0, np.nan], index=list("abcdxy"))
    p = pct_vs_ref(v, ref)
    assert p["a"] == pytest.approx(0.125) and p["d"] == pytest.approx(0.875)
    assert p["x"] == 1.0 and np.isnan(p["y"])
    p2 = pct_vs_ref(v.loc[list("abcd")], ref)
    assert (p2 == p.loc[list("abcd")]).all()                     # 额外股票不改变池内股票的百分位


def test_pct_grouped_min_peers():
    v = pd.Series([1, 2, 3, 4, 5, 10, 20], index=list("abcdefg"), dtype=float)
    g = pd.Series(["x"] * 5 + ["y"] * 2, index=v.index)
    ref = pd.Series(True, index=v.index)
    p = pct_vs_ref_grouped(v, g, ref, min_peers=5)
    assert p[list("abcde")].notna().all() and p[["f", "g"]].isna().all()


def test_registry_complete():
    from quantmind.v2.pillars.features import REGISTRY, SPECS
    assert len(REGISTRY) == len(SPECS)
    for s in SPECS:
        assert s.pillar in PILLARS and s.direction in (-1, 0, 1) and s.scope in ("pool", "industry")
        assert s.definition and s.unit and s.pit and s.source, s.name
    for p in PILLARS:
        assert sum(1 for s in SPECS if s.pillar == p and s.direction != 0) >= 5, p


# ---------------------------------------------------------------- 真实数据：注入
def _next(d, n=1):
    return Calendar.load().shift(d, n)


def _ymd(d):
    return pd.Timestamp(d).strftime("%Y%m%d")


@pytest.fixture(scope="module")
def pool():
    """研究池里抽 40 只；第一只（注入对象）选一只 as_of 前一交易日有两融记录的股票（两融数据有缺口，见 data_availability.md）。"""
    from quantmind.v2.pillars.common import research_pool
    from quantmind.v2.pillars.sources import read
    p, _ = research_pool(D)
    m = read(LAKE / "margin.parquet", ["ts_code", "trade_date"], "trade_date", _next(D, -6), _next(D, -1), p)
    has = m.groupby("ts_code")["trade_date"].nunique()
    t0 = sorted(has.index[has >= 6])[0]
    rest = [t for t in sorted(p)[::37] if t != t0][:39]
    return [t0] + rest


def _make_sources(mode: str, tick: list[str]):
    """mode = future：注入 as_of 之后才可得的记录；mode = past：同样的记录但在 as_of 之前已可得（正对照）。"""
    from quantmind.v2.pillars.sources import Sources
    fut = mode == "future"
    t0 = tick[0]
    d1, dm1, dm5 = _next(D, 1), _next(D, -1), _next(D, -5)

    def last_rows(df, key="ts_code"):
        return df.sort_index().groupby(key, as_index=False).tail(1).copy()

    class Inj(Sources):
        def prices(self, lo, hi, tickers):
            df = super().prices(lo, hi, tickers)
            x = last_rows(df)
            x["trade_date"] = d1
            x[["open", "high", "low", "close"]] *= 10
            return pd.concat([df, x], ignore_index=True) if fut else df

        def daily_basic(self, lo, hi, tickers, cols):
            df = super().daily_basic(lo, hi, tickers, cols)
            if not fut:
                return df
            x = last_rows(df)
            x["trade_date"] = d1
            for c in cols:
                x[c] = 1e6
            return pd.concat([df, x], ignore_index=True)

        def bar_table(self, api, cols, lo, hi, tickers):
            df = super().bar_table(api, cols, lo, hi, tickers)
            if not fut or df.empty:
                return df
            x = df.tail(5).copy()
            x["trade_date"] = d1
            x["ts_code"] = t0
            for c in cols:
                if pd.api.types.is_numeric_dtype(x[c]):
                    x[c] = 1e9
            return pd.concat([df, x], ignore_index=True)

        def margin(self, lo, hi, tickers):
            df = super().margin(lo, hi, tickers)
            x = df[df["ts_code"] == t0].tail(1).copy()
            x["trade_date"] = D if fut else dm1      # D 的两融要到 D+1 才公布
            x["rzye"] *= 100
            x["rzmre"] = 1e12
            df = df[~((df["ts_code"] == t0) & (df["trade_date"] == x["trade_date"].iloc[0]))]
            return pd.concat([df, x], ignore_index=True)

        def fin(self, table, cols, tickers, hi):
            df = super().fin(table, cols, tickers, hi)
            x = df[df["ts_code"] == t0].sort_values(["end", "ann"]).tail(1).copy()
            x["ann_date"] = _ymd(D) if fut else _ymd(D - pd.Timedelta(days=10))
            x["ann"] = to_ts(x["ann_date"])
            x["end"] = x["end"] + pd.DateOffset(months=3) + pd.offsets.MonthEnd(0)
            x["end_date"] = x["end"].dt.strftime("%Y%m%d")
            for c in cols:
                x[c] = 12345.0
            return pd.concat([df, x], ignore_index=True)

        def events(self, api, cols, tickers, date_col="ann_date", lo=None, hi=None):
            df = super().events(api, cols, tickers, date_col, lo, hi)
            x = df.tail(1).copy() if len(df) else pd.DataFrame([dict.fromkeys(df.columns)])
            x["ts_code"] = t0
            if api == "pledge_stat":
                x["end_date"] = _ymd(dm1) if fut else _ymd(dm5)
                x["pledge_ratio"] = 88.0
            else:
                x[date_col] = _ymd(D) if fut else _ymd(dm5)
                if "end_date" in x and api != "stk_holdernumber":
                    x["end_date"] = "20240630" if api != "fina_audit" else "20231231"
                fill = {"type": "首亏", "p_change_min": -500.0, "p_change_max": -400.0, "n_income": -1e9, "yoy_net_profit": 1e9,
                        "audit_result": "无法表示意见", "holder_name": "注入股东", "in_de": "DE", "change_vol": 1e9,
                        "change_ratio": 9.0, "proc": "实施", "exp_date": None, "amount": 1e10, "holder_num": 1.0}
                for c, v in fill.items():
                    if c in x:
                        x[c] = v
                if api == "stk_holdernumber":
                    x["end_date"] = _ymd(dm5)
            return pd.concat([df, x], ignore_index=True)

        def share_float_agg(self, tickers, float_lo, ann_hi):
            df = super().share_float_agg(tickers, float_lo, ann_hi)
            x = pd.DataFrame([{"ts_code": t0, "float_date": _ymd(_next(D, 5)), "ann_date": _ymd(D) if fut else _ymd(dm5),
                               "share_type": "注入", "float_share": 1e12}])
            return pd.concat([df, x], ignore_index=True)

        def ann_events(self, lo, hi, tickers):
            df, cov = super().ann_events(lo, hi, tickers)
            ts = [f"{D.date()}T00:00:00+08:00", f"{D.date()}T16:30:00+08:00"] if fut else [f"{D.date()}T10:00:00+08:00"]
            x = pd.DataFrame([{"announcementId": f"inj{k}", "ticker": t0, "title": "关于公司收到中国证监会立案告知书的公告",
                               "publish_ts_bj": t, "event_type": "investigation", "types": "investigation", "stage": "single",
                               "importance": "major", "is_summary_or_meta": False} for k, t in enumerate(ts)])
            return pd.concat([df, x], ignore_index=True), cov

        def st_intervals(self):
            df = super().st_intervals()
            x = pd.DataFrame([{"ts_code": t0, "name": "*ST注入", "start_date": _ymd(d1 if fut else dm5),
                               "s": d1 if fut else dm5, "e": pd.Timestamp("2100-01-01")}])
            return pd.concat([df, x], ignore_index=True)

    return Inj()


@pytest.fixture(scope="module")
def base(pool):
    from quantmind.v2.pillars.features import compute_batch
    from quantmind.v2.pillars.sources import Sources
    return compute_batch([D], (), Sources(), pools={D: pool})[D][0]


@need_data
def test_future_rows_do_not_change_features(base, pool):
    from quantmind.v2.pillars.features import compute_batch
    inj = compute_batch([D], (), _make_sources("future", pool), pools={D: pool})[D][0]
    pd.testing.assert_frame_equal(base, inj, check_exact=False, rtol=1e-12, atol=0)


@need_data
def test_past_rows_do_change_features(base, pool):
    """正对照：同样的注入、但在 as_of 之前已可得 → 相应特征必须变化（否则上面的测试可能是"注入没生效"）。"""
    from quantmind.v2.pillars.features import compute_batch
    t0 = pool[0]
    inj = compute_batch([D], (), _make_sources("past", pool), pools={D: pool})[D][0]
    a, b = base.loc[t0], inj.loc[t0]
    changed = {c for c in base.columns if not (pd.isna(a[c]) and pd.isna(b[c])) and a[c] != b[c]}
    for c in ("s_margin_chg_5d", "s_margin_buy_ratio_5d", "e_investigation_365d", "e_holder_net_pct_90d", "e_unlock_pct_20td",
              "e_pledge_ratio", "e_audit_nonstd", "e_st", "veto_investigation", "veto_holder_reduction", "veto_unlock",
              "veto_st", "veto_audit_nonstd", "s_holder_num_chg", "f_report_end"):
        assert c in changed, f"{c} did not change: {a[c]!r} vs {b[c]!r}"
    others = [t for t in pool if t != t0]
    pd.testing.assert_frame_equal(base.loc[others], inj.loc[others], check_exact=False, rtol=1e-12)


@need_data
def test_batch_equals_single_and_deterministic(base, pool):
    """批内较晚决策日的数据不进入较早决策日的特征；同一输入两次计算结果完全相同。"""
    from quantmind.v2.pillars.common import research_pool
    from quantmind.v2.pillars.features import compute_batch
    from quantmind.v2.pillars.sources import Sources
    d0, d2 = _next(D, -30), _next(D, 5)                         # 批的起点更早、终点更晚：D 的结果仍须逐位相同
    p2 = sorted(set(pool) | set(research_pool(d2)[0][:5]))
    res = compute_batch([d0, D, d2], (), Sources(), pools={d0: pool, D: pool, d2: p2})
    pd.testing.assert_frame_equal(base, res[D][0], check_exact=True)
    again = compute_batch([D], (), Sources(), pools={D: pool})[D][0]
    pd.testing.assert_frame_equal(base, again, check_exact=True)


@need_data
def test_output_contract(base, pool):
    from quantmind.v2.pillars.features import META_COLS, VETO_COLS, feature_columns
    assert list(base.columns) == META_COLS + feature_columns() + VETO_COLS
    assert list(base.index) == sorted(pool) and base["in_pool"].all()
    assert (base["as_of"] == str(D.date())).all()
    # 价位类特征与当日收盘在同一量级（换算成当日不复权价位）
    ok = base["p_close"].notna() & base["p_support_20d"].notna()
    r = (base.loc[ok, "p_support_20d"] / base.loc[ok, "p_close"])
    assert ((r > 0.3) & (r <= 1.0 + 1e-9)).all()
    assert base["p_pos_52w"].dropna().between(0, 1).all()
    assert base["p_mdd_60d"].dropna().le(0).all()


@need_data
def test_extra_tickers_do_not_change_pool_rows(base, pool):
    from quantmind.v2.pillars.features import features_for
    from quantmind.v2.pillars.sources import Sources
    extra = ["600519.SH"] if "600519.SH" not in pool else ["000001.SZ"]
    df = features_for(D, extra, Sources(), pools={D: pool})
    assert extra[0] in df.index and not df.loc[extra[0], "in_pool"]
    pd.testing.assert_frame_equal(base, df.loc[base.index], check_exact=True)
