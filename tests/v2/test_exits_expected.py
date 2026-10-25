"""V2 Beta B3：评分百分位 → 历史超额映射（换股规则的预期增益）。合成数据：收益口径、剔除规则、时点过滤、配对标准误."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from quantmind.v2.exits import expected as ex


def test_pct_bin_edges():
    assert [ex.pct_bin(x, 10) for x in (0.01, 10.0, 10.01, 50.0, 99.99, 100.0)] == [0, 0, 1, 4, 9, 9]


def test_freeze_date_matches_f8_books():
    from quantmind.line_a.f8_books import FREEZE
    from quantmind.v2.exits.providers import FREEZE as F2
    assert ex.FREEZE == FREEZE == F2


def _panel(entry, exit_, opens, closes, pre=None, vol=None):
    rows = []
    for t in opens:
        rows.append({"ts_code": t, "trade_date": entry, "open": opens[t], "close": opens[t], "adj_factor": 1.0,
                     "pre_close": (pre or {}).get(t, opens[t]), "vol": (vol or {}).get(t, 100.0)})
        rows.append({"ts_code": t, "trade_date": exit_, "open": closes[t], "close": closes[t], "adj_factor": 1.0,
                     "pre_close": closes[t], "vol": 100.0})
    return pd.DataFrame(rows)


def test_period_stats_returns_excess_and_excludes_untradeable_entries():
    e, x = pd.Timestamp("2024-03-01"), pd.Timestamp("2024-03-28")
    tick = [f"60000{i}.SH" for i in range(10)]
    scores = pd.Series(np.arange(10, dtype=float), index=tick)                 # 第 i 只落在第 i 个十分位
    opens = dict.fromkeys(tick, 10.0)
    closes = {t: 10.0 * (1 + 0.01 * i) for i, t in enumerate(tick)}
    st = ex.period_stats(scores, _panel(e, x, opens, closes), e, x, 10).set_index("bin")
    ret = np.array([0.01 * i for i in range(10)])
    assert st["mean_excess"].to_numpy() == pytest.approx(ret - ret.mean()) and int(st["n_total"].iloc[0]) == 10
    # 入场日停牌（成交量 0）、开盘即涨停（开盘 ≥ 昨收 × 1.1）的不计
    st2 = ex.period_stats(scores, _panel(e, x, opens | {tick[9]: 11.0}, closes, pre={tick[9]: 10.0}, vol={tick[0]: 0.0}),
                         e, x, 10).set_index("bin")
    assert 0 not in st2.index and 9 not in st2.index and int(st2["n_total"].iloc[0]) == 8


def test_period_stats_limit_up_uses_sim_account_rules_by_date():
    """创业板 2020-08-24 之前涨跌幅 10%、之后 20%（sim_account.limit_pct）：开盘 +15% 之前算涨停买不进，之后可以买。"""
    tick = ["300001.SZ", "600000.SH"]
    scores = pd.Series([1.0, 0.0], index=tick)
    for e, x, counted in ((pd.Timestamp("2020-06-01"), pd.Timestamp("2020-06-29"), 1),
                          (pd.Timestamp("2020-09-01"), pd.Timestamp("2020-09-28"), 2)):
        px = _panel(e, x, {tick[0]: 11.5, tick[1]: 10.0}, {tick[0]: 12.0, tick[1]: 10.5}, pre={tick[0]: 10.0, tick[1]: 10.0})
        assert int(ex.period_stats(scores, px, e, x, 10)["n_total"].iloc[0]) == counted


def _table(diff_by_date: list[float], start="2023-01-02"):
    rows = []
    for k, d in enumerate(pd.bdate_range(start, periods=len(diff_by_date), freq="20B")):
        for b in range(10):
            rows.append({"as_of": d, "exit_date": d + pd.Timedelta(days=28), "bin": b, "mean_excess": b * diff_by_date[k]})
    return pd.DataFrame(rows), {"key": "t", "params": {"horizon_td": 20}}


def test_estimate_paired_difference_se_and_lower_bound():
    diffs = [0.001 * (1 + (k % 3)) for k in range(15)]
    tab, meta = _table(diffs)
    em = ex.ExpectedMap(tab, meta, "2030-01-01", z=1.645, min_dates=12, n_bins=10)
    est = em.estimate(15.0, 95.0)                          # 十分位 1 → 9
    d = np.array(diffs) * 8
    assert est["diff"] == pytest.approx(d.mean()) and est["diff_se"] == pytest.approx(d.std(ddof=1) / math.sqrt(15))
    assert est["diff_lower"] == pytest.approx(d.mean() - 1.645 * d.std(ddof=1) / math.sqrt(15))
    assert est["n_dates"] == 15 and est["e_hold"] == pytest.approx(np.mean(diffs)) and est["caveats"]


def test_only_matured_periods_are_used_point_in_time():
    tab, meta = _table([0.001] * 20)
    exits = sorted(tab["exit_date"].unique())
    cut = pd.Timestamp(exits[13])
    em = ex.ExpectedMap(tab, meta, cut, z=1.645, min_dates=12, n_bins=10)
    assert len(em.wide) == 14 and em.wide.index.max() < cut
    # 把"未来"期改成离谱的值，结果不变
    fut = tab.copy()
    fut.loc[fut["exit_date"] > cut, "mean_excess"] = 99.0
    em2 = ex.ExpectedMap(fut, meta, cut, z=1.645, min_dates=12, n_bins=10)
    assert em2.estimate(15, 95) == em.estimate(15, 95)


def test_too_few_matured_periods_gives_no_estimate():
    tab, meta = _table([0.001] * 20)
    cut = pd.Timestamp(sorted(tab["exit_date"].unique())[5])
    assert ex.ExpectedMap(tab, meta, cut, z=1.645, min_dates=12, n_bins=10).estimate(15, 95) is None
    cfg = {"expected": {"z": 1.645, "min_dates": 12, "n_bins": 10}}
    assert ex.ExpectedMap.from_config(cut, cfg, (tab, meta)) is None
    assert ex.ExpectedMap.from_config("2030-01-01", cfg, (tab, meta)) is not None
