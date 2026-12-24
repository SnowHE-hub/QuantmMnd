"""T-064：冻结分数接入净值引擎——读取、门禁、信号的时点正确性、错开起始日的合成与闸门指标（全部合成数据）。"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quantmind.execution import nav_engine
from quantmind.execution.nav_engine import NavConfig, PriceStore
from quantmind.features.technical import amihud_illiquidity
from quantmind.research.a1min import limits as lm
from quantmind.research.a1min import market as mk
from quantmind.research.a1min import scores as sc
from quantmind.research.a1min import signals as sg
from quantmind.research.a1min import staggered as st

DRAFT = Path(__file__).resolve().parents[1] / "docs/work/tasks/T-064-holdout-draft.md"
DATES = pd.bdate_range("2024-01-01", periods=170)


def panel(n: int = 40, seed: int = 0, dates: pd.DatetimeIndex = DATES) -> pd.DataFrame:
    """n 只股票的随机行情：有停牌、有晚上市，含一次 10 送 10（复权因子翻倍、价格减半）。"""
    rng = np.random.default_rng(seed)
    rows = []
    for i in range(n):
        code = f"{600000 + i}.SH" if i % 2 else f"{i:06d}.SZ"
        adj = 10 * np.exp(np.cumsum(rng.normal(0, 0.015, len(dates))))
        fac = np.where((np.arange(len(dates)) >= 90) & (i == 3), 2.0, 1.0)
        start = 100 if i == 5 else 0
        halt = set(rng.choice(np.arange(20, len(dates)), 6, replace=False)) if i % 7 == 2 else set()
        prev = None
        for k in range(start, len(dates)):
            if k in halt:
                continue
            c = round(adj[k] / fac[k], 2)
            o = round(c * (1 + rng.normal(0, 0.004)), 2)
            pre = c if prev is None else round(prev / fac[k], 2)
            rows.append((code, dates[k], o, max(o, c) * 1.002, min(o, c) * 0.998, c, pre, fac[k],
                         float(rng.lognormal(10 + i / n, 0.3))))
            prev = c * fac[k]
    return pd.DataFrame(rows, columns=mk.ENGINE_COLS)


# ---------------------------------------------------------------- 分数文件与门禁
def write_scores(path: Path, codes, dates, score=1) -> str:
    pd.DataFrame({"code": np.array(codes, dtype="int32"), "date": np.array(dates, dtype="int32"),
                  "score": np.full(len(codes), score, dtype="uint8")}).to_parquet(path)
    return sc.sha256_file(path)


@pytest.mark.parametrize(("code", "want"), [(1, "000001.SZ"), (300750, "300750.SZ"), ("600519", "600519.SH"),
                                            (688981, "688981.SH"), (430047, "430047.BJ"), (920002, "920002.BJ")])
def test_ts_code(code, want):
    assert sc.to_ts_code(code) == want


def test_ts_code_rejects_garbage():
    with pytest.raises(ValueError):
        sc.to_ts_code("60051X")


def test_load_scores_filters_and_maps(tmp_path):
    h = write_scores(tmp_path / "a.parquet", [1, 600000, 1], [20250626, 20250627, 20250630])
    d = sc.load_scores(tmp_path, {"a.parquet": h}, "2025-06-27", "2025-06-30")
    assert d["ticker"].tolist() == ["600000.SH", "000001.SZ"]
    assert d["as_of"].tolist() == [pd.Timestamp("2025-06-27"), pd.Timestamp("2025-06-30")]


def test_checksum_and_duplicates(tmp_path):
    write_scores(tmp_path / "a.parquet", [1], [20250630])
    with pytest.raises(sc.ChecksumError):
        sc.load_scores(tmp_path, {"a.parquet": "0" * 64}, "2025-06-01", "2025-06-30")
    write_scores(tmp_path / "b.parquet", [1], [20250630])
    with pytest.raises(ValueError, match="duplicate"):
        sc.load_scores(tmp_path, {"a.parquet": None, "b.parquet": None}, "2025-06-01", "2025-06-30")


def test_holdout_is_refused_everywhere(tmp_path):
    h = write_scores(tmp_path / "a.parquet", [1, 1], [20250630, 20250701])
    with pytest.raises(sc.HoldoutLockedError):                       # 文件里只要有留出期的行就拒绝，哪怕没请求
        sc.load_scores(tmp_path, {"a.parquet": h}, "2025-06-01", "2025-06-30")
    with pytest.raises(sc.HoldoutLockedError):
        sc.load_scores(tmp_path, {}, "2025-06-01", "2025-07-01")
    panel(4).to_parquet(tmp_path / "p.parquet")
    with pytest.raises(sc.HoldoutLockedError):
        mk.load_panel(tmp_path / "p.parquet", "2024-01-01", "2025-07-01")
    with pytest.raises(sc.HoldoutLockedError):
        mk.panel_from_qlib(tmp_path, "2024-01-01", "2025-12-31")


def signed(tmp_path: Path, **kw) -> tuple[Path, dict]:
    write_scores(tmp_path / "s.parquet", [1], [20250701])
    (tmp_path / "p.parquet").write_bytes(b"prices")
    m = {"approved_by": "用户", "approved_on": "2027-01-05", "model_id": "v1", "variant": "v1_beta",
         "window_start": "2025-07-01", "window_end": "2026-10-13",
         "price_sha256": sc.sha256_file(tmp_path / "p.parquet")} | kw
    text = "---\n" + "\n".join(f"{k}: {v}" for k, v in m.items())
    text += f"\nscore_sha256:\n  s.parquet: {sc.sha256_file(tmp_path / 's.parquet')}\n---\n正文\n"
    (tmp_path / "sign.md").write_text(text, encoding="utf-8")
    return tmp_path / "sign.md", {"score_files": [tmp_path / "s.parquet"], "price_file": tmp_path / "p.parquet",
                                  "result_file": tmp_path / "r.json"}


def test_authorisation_accepts_only_a_complete_signature(tmp_path):
    p, kw = signed(tmp_path)
    m = sc.load_authorisation(p, **kw)
    assert m["window_start"] == sc.HOLDOUT_FROM and m["variant"] == "v1_beta"
    kw["result_file"].write_text("{}")                               # 用过一次就不能再用
    with pytest.raises(sc.HoldoutLockedError, match="once"):
        sc.load_authorisation(p, **kw)


@pytest.mark.parametrize("bad", [{"approved_by": ""}, {"variant": ""}, {"price_sha256": "0" * 64},
                                 {"window_start": "2025-06-01"}])
def test_authorisation_refuses_incomplete_or_changed(tmp_path, bad):
    p, kw = signed(tmp_path, **bad)
    with pytest.raises(sc.HoldoutLockedError):
        sc.load_authorisation(p, **kw)


def test_the_committed_draft_is_not_a_signature(tmp_path):
    _, kw = signed(tmp_path)
    with pytest.raises(sc.HoldoutLockedError, match="not signed"):
        sc.load_authorisation(DRAFT, **kw)


def test_rank_average_uses_common_rows_only():
    a = pd.DataFrame({"as_of": DATES[0], "ticker": list("ABC"), "score": [1.0, 2.0, 3.0]})
    b = pd.DataFrame({"as_of": DATES[0], "ticker": list("BCD"), "score": [9.0, 5.0, 1.0]})
    r = sc.rank_average({"a": a, "b": b}).set_index("ticker")["score"]
    assert r.to_dict() == pytest.approx({"B": (2 / 3 + 1) / 2, "C": (1 + 2 / 3) / 2})


# ---------------------------------------------------------------- 公开日线 → 引擎长表
def write_qlib(root: Path, name: str, start: int, **cols) -> None:
    d = root / "features" / name
    d.mkdir(parents=True)
    for f, v in cols.items():
        np.concatenate([[start], v]).astype("<f4").tofile(d / f"{f}.day.bin")


def test_panel_from_qlib(tmp_path):
    cal = pd.bdate_range("2024-03-01", periods=5)
    (tmp_path / "calendars").mkdir()
    (tmp_path / "calendars/day.txt").write_text("\n".join(str(d.date()) for d in cal))
    raw, fac = np.array([10.0, 11.0, 5.6, 5.7]), np.array([1.0, 1.0, 2.0, 2.0])      # 第 3 天 10 送 10
    base = dict.fromkeys(("open", "high", "low", "close"), raw * fac)
    write_qlib(tmp_path, "sh600000", 1, **base, factor=fac, amount=[1, 2, 3, 4], volume=[1, 1, 1, 0])   # 末日停牌
    write_qlib(tmp_path, "bj430047", 0, **base, factor=fac, amount=[1, 2, 3, 4], volume=[1, 1, 1, 1])
    write_qlib(tmp_path, "sh000300", 0, **base, factor=fac, amount=[1, 2, 3, 4], volume=[1, 1, 1, 1])
    p = mk.panel_from_qlib(tmp_path, cal[0], cal[-1])
    assert p["ts_code"].unique().tolist() == ["600000.SH"] and list(p.columns) == mk.ENGINE_COLS
    assert p["trade_date"].tolist() == list(cal[1:4])                     # 上市前与停牌日都没有行
    assert p["close"].tolist() == [10.0, 11.0, 5.6]
    assert np.isnan(p["pre_close"].iloc[0]) and p["pre_close"].tolist()[1:] == [10.0, 5.5]   # 除权参考价 11 / 2


def test_load_panel_drops_bse(tmp_path):
    p = panel(4)
    p.loc[p["ts_code"] == "000000.SZ", "ts_code"] = "430047.BJ"
    p.to_parquet(tmp_path / "p.parquet")
    q = mk.load_panel(tmp_path / "p.parquet", DATES[0], DATES[50])
    assert not q["ts_code"].str.endswith(".BJ").any() and q["trade_date"].max() == DATES[50]


# ---------------------------------------------------------------- 信号
def test_pool_matches_engine():
    p = panel()
    d, px = sg.Daily(p), PriceStore(p, DATES[0], DATES[-1])
    m = sg.pool_mask(d, 15)
    for t in (DATES[30], DATES[105], DATES[-1]):
        assert set(m.columns[m.loc[t]]) == px.universe_topn(t, 15)


def test_amihud_matches_project_definition():
    p = panel()
    t = DATES[120]
    got = sg.amihud_v6(sg.Daily(p), [t]).xs(t, level="as_of")["amihud_illiquidity"]
    snap = {"prices": p[p["trade_date"] <= t].rename(columns={"ts_code": "ticker"})}
    want = amihud_illiquidity(snap, t.date())
    late = "600005.SH"                                                 # 第 100 天才上市，不足 63 天
    assert late not in got.index and late in want.index
    pd.testing.assert_series_equal(got, want.drop(late), check_names=False)


def test_beta_is_the_regression_slope():
    p = panel()
    d = sg.Daily(p)
    mkt, t = sg.pool_return(d, 15), DATES[150]
    b = sg.rolling_beta(d, mkt, [t], 60, 40, "b").xs(t, level="as_of")["b"]
    code = "000002.SZ"                                                 # 有停牌
    y, x = d.ret[code].loc[:t].iloc[-60:], mkt.loc[:t].iloc[-60:]
    k = y.notna()
    assert (~k).sum() > 0 and b[code] == pytest.approx(np.polyfit(x[k], y[k], 1)[0])


def test_naive_four_by_hand():
    p = panel()
    d, t = sg.Daily(p), DATES[140]
    got = sg.naive_four(d, [t], n_pool=20).set_index("ticker")["score"]
    q = p[p["trade_date"] <= t].assign(ac=lambda x: x["close"] * x["adj_factor"], ao=lambda x: x["open"] * x["adj_factor"])
    f = {}
    for c in d.tickers[sg.pool_mask(d, 20).loc[t]]:
        g = q[q["ts_code"] == c].set_index("trade_date").reindex(DATES[t >= DATES])
        prev = g["ac"].ffill().shift(1)
        f[c] = [(g["ao"] / prev - 1).iloc[-20:].mean(), -(g["ac"] / prev - 1).iloc[-20:].std(ddof=0),
                -(g["ac"].ffill().iloc[-1] / g["ac"].ffill().iloc[-6] - 1),
                -g["amount"].iloc[-5:].mean() / g["amount"].iloc[-60:].mean()]
    want = pd.DataFrame(f, index=sg.NAIVE_FACTORS).T.rank(pct=True).mean(axis=1)
    pd.testing.assert_series_equal(got.sort_index(), want.sort_index(), check_names=False)


def test_signals_never_look_ahead():
    p, t = panel(), DATES[130]
    past = p[p["trade_date"] <= t]
    future = p.copy()
    k = future["trade_date"] > t
    future.loc[k, ["open", "close", "amount"]] *= 7.0
    a, b = sg.Daily(past), sg.Daily(future)
    pd.testing.assert_frame_equal(sg.amihud_v6(a, [t]), sg.amihud_v6(b, [t]))
    pd.testing.assert_frame_equal(sg.naive_four(a, [t], 20), sg.naive_four(b, [t], 20))
    pd.testing.assert_frame_equal(sg.rolling_beta(a, sg.pool_return(a, 20), [t], 60, 40, "b"),
                                  sg.rolling_beta(b, sg.pool_return(b, 20), [t], 60, 40, "b"))


# ---------------------------------------------------------------- 错开起始日
PLAN = st.Plan(first_decision=DATES[70], eval_start=DATES[90], eval_end=DATES[-1])
CFG = NavConfig(horizon_td=20, rebalance_step=1, top_n=5, universe_size=20)


def test_plan_dates():
    a, b = PLAN.dates(DATES, 0), PLAN.dates(DATES, 18)
    assert a[0] == DATES[70] and b[0] == DATES[88] and a[1] == DATES[90]
    assert (np.diff(DATES.get_indexer(a)) == 20).all()
    with pytest.raises(ValueError, match="not be invested"):
        PLAN.dates(DATES, 19)
    with pytest.raises(ValueError, match="not a trading day"):
        st.Plan(pd.Timestamp("2024-01-06"), DATES[90], DATES[-1]).dates(DATES, 0)


def sleeve_inputs(p: pd.DataFrame, offset: int = 4):
    d, dates = sg.Daily(p), PLAN.dates(DATES, offset)
    rng = np.random.default_rng(9)
    s = pd.DataFrame([(t, c, rng.random()) for t in dates for c in d.tickers], columns=["as_of", "ticker", "score"])
    return s, dates, {"amihud": sg.amihud_v6(d, dates)}


def test_shared_price_store_changes_nothing():
    p = panel()
    s, dates, kw = sleeve_inputs(p)
    own, real = st.run_sleeve(s, p, dates, CFG, **kw), nav_engine.PriceStore
    store = lm.FastPriceStore(p, DATES[0], DATES[-1])                          # 起点比引擎自己取的早
    with st.shared_price_store(p, store):
        shared = [st.run_sleeve(s, p, dates, CFG, **kw) for _ in range(2)]
    assert nav_engine.PriceStore is real
    for r in shared:
        pd.testing.assert_frame_equal(own["nav_daily"], r["nav_daily"])
        pd.testing.assert_frame_equal(own["trades"], r["trades"])
    x = st.sleeve_returns(own, PLAN)
    assert x.index[0] == DATES[90] and x.index[-1] == DATES[-1]
    with pytest.raises(ValueError, match="no scores"):
        st.run_sleeve(s[s["as_of"] != dates[2]], p, dates, CFG, **kw)


def test_shared_price_store_must_cover_the_window():
    p = panel()
    s, dates, kw = sleeve_inputs(p)
    for store in (lm.FastPriceStore(p, DATES[60], DATES[-1]), lm.FastPriceStore(p, DATES[0], DATES[-5])):
        with st.shared_price_store(p, store), pytest.raises(ValueError, match="does not cover"):
            st.run_sleeve(s, p, dates, CFG, **kw)


# ---------------------------------------------------------------- 涨跌停按分精确判断
def bar_panel(rows) -> pd.DataFrame:
    """rows: (代码, 昨收, 最高, 最低)，各占一行，同一天。"""
    return pd.DataFrame([(c, pd.Timestamp("2024-06-03"), lo, hi, lo, hi, pre, 1.0, 1e5) for c, pre, hi, lo in rows],
                        columns=mk.ENGINE_COLS)


@pytest.mark.parametrize(("pre", "pct", "want"), [(5.53, 0.1, (498, 608)), (10.25, 0.1, (923, 1128)),   # 10.25 × 0.9 = 9.225 → 9.23
                                                  (3.99, 0.1, (359, 439)), (7.77, 0.2, (622, 932))])
def test_limit_cents(pre, pct, want):
    assert lm.limit_cents(pre, pct) == want


def test_exact_limits_catch_what_float32_misses():
    d = pd.Timestamp("2024-06-03")
    rows = [("600121.SH", 5.53, 6.08, 5.50), ("600163.SH", 3.99, 4.39, 3.90), ("600001.SH", 5.53, 6.07, 4.99),
            ("600002.SH", 5.53, 5.60, 4.98), ("300001.SZ", 7.77, 9.32, 7.50), ("688001.SH", 7.77, 9.31, 6.22)]
    px = lm.ExactLimitPriceStore(bar_panel(rows), d, d)
    got = {c: (px.buy_blocked(d, c), px.sell_blocked(d, c)) for c, *_ in rows}
    up, dn = nav_engine.R_LIMIT_UP, nav_engine.R_LIMIT_DOWN
    assert got == {"600121.SH": (up, None), "600163.SH": (up, None), "600001.SH": (None, None),
                   "600002.SH": (None, dn), "300001.SZ": (up, None), "688001.SH": (None, dn)}


def test_exact_limits_agree_with_decimal_rule_on_every_price():
    """逐分枚举昨收 1.00–60.00：最高价恰为涨停价要拦，低一分不拦；跌停同理。"""
    from decimal import ROUND_HALF_UP, Decimal
    for c in range(100, 6001):
        for pct in (Decimal("0.1"), Decimal("0.2")):
            q = [int((Decimal(c) * (1 + s * pct)).quantize(Decimal(1), rounding=ROUND_HALF_UP)) for s in (-1, 1)]
            assert lm.limit_cents(c / 100, float(pct)) == tuple(q)


def test_exact_store_keeps_other_rules():
    d = pd.Timestamp("2024-06-03")
    px = lm.ExactLimitPriceStore(bar_panel([("600001.SH", 5.00, 5.25, 5.25), ("600002.SH", 5.00, 4.75, 4.75),
                                            ("600003.SH", np.nan, 5.10, 5.00)]), d, d)
    assert px.buy_blocked(d, "600001.SH") == nav_engine.R_ONE_LINE            # 一字板兜底（ST 5% 没有标记）
    assert px.sell_blocked(d, "600002.SH") == nav_engine.R_ONE_LINE
    assert px.buy_blocked(d, "600003.SH") is None and px.sell_blocked(d, "600003.SH") is None
    assert px.buy_blocked(d, "600999.SH") == nav_engine.R_SUSPENDED


def test_open_convention_only_looks_at_the_open():
    d = pd.Timestamp("2024-06-03")
    p = bar_panel([("600001.SH", 5.53, 6.08, 5.60), ("600002.SH", 5.53, 6.08, 6.00), ("600003.SH", 5.53, 5.60, 4.98)])
    p["open"] = [5.60, 6.08, 4.98]                                             # 盘中才涨停 / 开盘即涨停 / 开盘即跌停
    s = lm.stores(p, d, d)
    assert [s["open"].buy_blocked(d, c) for c in p["ts_code"]] == [None, nav_engine.R_LIMIT_UP, None]
    assert [s["open"].sell_blocked(d, c) for c in p["ts_code"]] == [None, None, nav_engine.R_LIMIT_DOWN]
    assert s["exact"].buy_blocked(d, "600001.SH") == nav_engine.R_LIMIT_UP
    assert s["official"].open_raw is s["open"].open_raw


def test_fast_store_matches_price_store():
    p = panel(12)
    a, b = PriceStore(p, DATES[0], DATES[-1]), lm.FastPriceStore(p, DATES[0], DATES[-1])
    for d in DATES[::13]:
        for c in [*a.adj_close.columns, "999999.SH"]:
            assert a.last_price_upto(d, c) == b.last_price_upto(d, c)
    e = lm.ExactLimitPriceStore.from_store(b)
    assert isinstance(e, lm.ExactLimitPriceStore) and e.high_raw is b.high_raw


def returns(net, bench, start="2023-12-28") -> pd.DataFrame:
    return pd.DataFrame({"net": net, "bench": bench}, index=pd.bdate_range(start, periods=len(net)))


def test_composite_is_the_average_and_needs_equal_dates():
    a, b = returns([0.01, 0.03], [0.0, 0.01]), returns([0.03, -0.01], [0.02, 0.01])
    assert st.composite([a, b])["net"].tolist() == pytest.approx([0.02, 0.01])
    with pytest.raises(ValueError):
        st.composite([a, returns([0.0, 0.0], [0.0, 0.0], "2024-01-01")])


def test_gate_metrics_match_t030_formula_and_count_every_day():
    rng = np.random.default_rng(3)
    b = rng.normal(0, 0.01, 300)
    r = returns(b + rng.normal(0.0008, 0.003, 300), b)
    m = st.gate_metrics(r)
    nav = (1 + r).cumprod()
    p, bm = nav["net"], nav["bench"]
    assert m["ann_net_excess"] == pytest.approx(p.iloc[-1] ** (252 / 300) - bm.iloc[-1] ** (252 / 300))
    ex = r["net"] - r["bench"]
    assert m["information_ratio"] == pytest.approx(ex.mean() / ex.std() * np.sqrt(252))
    q = pd.concat([pd.Series([1.0]), p / bm])
    assert m["max_relative_wealth_drawdown"] == pytest.approx((1 - q / q.cummax()).max())
    total = np.prod([1 + v for v in m["yearly_net_excess"].values()])          # 各年相乘 = 全程，没有漏掉任何一天
    assert total == pytest.approx(p.iloc[-1] / bm.iloc[-1])
    assert m["capital_gate_status"] == "NOT_APPROVED"


def test_gate_needs_every_year_positive():
    b = np.tile([0.01, -0.01], 130)
    ex = np.r_[np.full(130, 0.002), np.full(130, -0.0001)] + np.tile([1e-4, 1e-4, -1e-4, -1e-4], 65)
    r = returns(b + ex, b, "2023-07-04")
    m = st.gate_metrics(r)
    assert m["gate_v2_checks"] == {"ann_net_excess": True, "max_relative_wealth_drawdown": True,
                                   "information_ratio": True, "every_year_positive": False}
    assert not m["research_gate_v2_pass"]


def test_t027_rule():
    a = {"beta": 1.2, "max_relative_wealth_drawdown": 0.13, "information_ratio": 0.6}
    b = {"beta": 1.05, "max_relative_wealth_drawdown": 0.08, "information_ratio": 0.55}
    assert st.t027_rule(a, b, -0.009)["effective"]
    assert not st.t027_rule(a, b, -0.011)["effective"]
    assert not st.t027_rule(a, b | {"beta": 1.15}, 0.0)["effective"]


def test_paired_and_pass_probability():
    rng = np.random.default_rng(5)
    b = rng.normal(0, 0.01, 600)
    a = returns(b + rng.normal(0.0004, 0.003, 600), b)
    z = returns(b, b)
    q = st.paired(a, z, n_boot=500)
    lo, hi = q["ci95_block20"]
    assert lo < q["ann_mean_diff"] < hi and q["ann_mean_diff"] == pytest.approx((a["net"] - b).mean() * 252)
    ps = [st.pass_probability(a, 300, scale=s, n_boot=300) for s in (0.0, 0.5, 1.0)]
    assert 0 <= ps[0] < ps[1] < ps[2] <= 1
