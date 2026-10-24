"""赛马指标、确认性比较的区间、市场阶段划分（quantmind/v2/arena/metrics.py、phases.py），离线、合成数据：
1. 账户指标按登记口径（年化、最大回撤、夏普、卡玛、月胜率、换手、成本分项、现金闲置、未成交）；
2. 确认性比较：两臂相同 → 均值差 0、"未检测到"；稳定的正差 → "检测到"；种子固定可复现；只用各相位都在运行的日子；
3. 市场阶段：规则按时点（改动 t 之后的指数，t 及之前的标签不变）、去抖（短于 5 天的反转不切换）、收益归到前一天的标签；
4. 近 20 日排行榜只是排序展示。
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quantmind.v2.arena.metrics import (
    account_metrics,
    leaderboard,
    paired_phase_diff,
    segment_metrics,
)
from quantmind.v2.arena.phases import (
    CONFIRM,
    DOWN,
    RANGE,
    UP,
    confirm,
    drawdown_labels,
    label_for_returns,
    market_phases,
    trend_raw,
)

DAYS = pd.bdate_range("2024-01-01", periods=300)


def _nav(r, aum=1e5, cash_share=0.1):
    eq = aum * np.cumprod(1 + np.asarray(r))
    return pd.DataFrame({"equity": eq, "cash": eq * cash_share, "bench_pool_ew": np.linspace(1, 1.1, len(r))},
                        index=DAYS[: len(r)])


def test_account_metrics_definitions():
    r = np.r_[0.0, np.tile([0.01, -0.005], 60)]
    nav = _nav(r)
    tr = pd.DataFrame({"side": ["buy", "sell", "writeoff"], "gross": [5e4, 4e4, 1e3], "commission": [12.5, 10.0, 5.0],
                       "transfer": [0.5, 0.4, 0.0], "stamp": [0.0, 20.0, 0.5], "slippage": [15.0, 12.0, 3.0],
                       "dividend_tax": [0.0, 1.0, 0.0]})
    rej = pd.DataFrame({"reason": ["limit_up_locked", "limit_up_locked", "cannot_afford_one_lot"]})
    m = account_metrics(nav, tr, rej, None, 1e5)
    yrs = (len(nav) - 1) / 252
    tot = nav["equity"].iloc[-1] / 1e5 - 1
    assert m["total_return"] == pytest.approx(tot) and m["ann_return"] == pytest.approx((1 + tot) ** (1 / yrs) - 1)
    eq = nav["equity"]
    mdd = (eq / eq.cummax() - 1).min()
    assert m["max_drawdown"] == pytest.approx(mdd) and m["calmar"] == pytest.approx(m["ann_return"] / abs(mdd))
    dr = eq / eq.shift().fillna(1e5) - 1
    assert m["sharpe"] == pytest.approx(dr.mean() / dr.std() * np.sqrt(252))
    me = eq.groupby(eq.index.to_period("M")).last()
    assert m["monthly_win_rate"] == pytest.approx(((me / me.shift().fillna(1e5) - 1) > 0).mean())
    assert m["turnover_ann"] == pytest.approx(9e4 / 2 / eq.mean() / yrs)            # 清算（writeoff）不算换手
    assert m["costs"]["stamp"] == pytest.approx(20.5) and m["cost_total"] == pytest.approx(79.9)
    assert m["avg_cash_share"] == pytest.approx(0.1)
    assert m["unfillable_by_reason"] == {"limit_up_locked": 2, "cannot_afford_one_lot": 1} and m["n_unfillable"] == 3
    assert m["n_trades"] == 2


def test_paired_phase_diff_null_and_signal():
    rng = np.random.default_rng(3)
    base = [pd.Series(1e5 * np.cumprod(1 + rng.normal(0, 0.01, 250)), index=DAYS[p: p + 250]) for p in range(4)]
    same = paired_phase_diff(base, base, 1e5)
    assert same["ann_mean_diff"] == 0 and same["ci95"] == [0.0, 0.0] and same["decision"] == "未检测到净收益增益"
    noisy = [pd.Series(b.to_numpy() * np.cumprod(1 + rng.normal(0, 0.002, 250)), index=b.index) for b in base]
    a = paired_phase_diff(noisy, base, 1e5)
    assert a["ci95"][0] < 0 < a["ci95"][1] and a["decision"] == "未检测到净收益增益"
    assert a == paired_phase_diff(noisy, base, 1e5)                           # 种子固定，可复现
    edge = [pd.Series(b.to_numpy() * np.cumprod(1 + 0.002 + rng.normal(0, 0.001, 250)), index=b.index) for b in base]
    e = paired_phase_diff(edge, base, 1e5)
    assert e["ci95"][0] > 0 and e["decision"] == "检测到净收益增益"
    assert e["n_days"] == 250 - 3 and e["first"] == str(DAYS[3].date())       # 只用 4 个相位都在运行的日子
    assert e["block"] == 20 and e["n_boot"] == 10_000 and e["seed"] == 0 and "ci98.75" in e
    with pytest.raises(ValueError):
        paired_phase_diff(edge[:3], base, 1e5)


def test_trend_rule_and_debounce():
    up = pd.Series(np.linspace(100, 200, 200), index=DAYS[:200])
    raw = trend_raw(up)
    assert raw.iloc[:139].isna().all() and (raw.iloc[140:] == UP).all()        # MA120 + 20 日斜率之前没有标签
    dn = pd.Series(np.linspace(200, 100, 200), index=DAYS[:200])
    assert (trend_raw(dn).iloc[140:] == DOWN).all()
    s = pd.Series([UP] * 10 + [DOWN] * (CONFIRM - 1) + [UP] * 5 + [DOWN] * CONFIRM + [RANGE] * 2, dtype=object)
    c = confirm(s)
    assert (c.iloc[:10 + CONFIRM - 1 + 5] == UP).all()                           # 短于 5 天的反转不切换
    assert c.iloc[10 + CONFIRM - 1 + 5 + CONFIRM - 1] == DOWN and c.iloc[-1] == DOWN


def test_phase_labels_are_point_in_time():
    rng = np.random.default_rng(0)
    c = pd.Series(1000 * np.cumprod(1 + rng.normal(0, 0.015, 300)), index=DAYS)
    ix = pd.DataFrame({"中证1000": c, "沪深300": c * 0.5})
    t = 260
    c2 = c.copy()
    c2.iloc[t + 1:] *= 0.5
    a, b = market_phases(ix), market_phases(pd.DataFrame({"中证1000": c2, "沪深300": c2 * 0.5}))
    pd.testing.assert_frame_equal(a.iloc[: t + 1], b.iloc[: t + 1])
    assert set(a.columns) == {"trend_csi1000", "drawdown_csi1000", "trend_hs300"}
    assert drawdown_labels(c).iloc[:249].isna().all()
    lab = label_for_returns(a["trend_csi1000"])
    assert lab.iloc[200] == a["trend_csi1000"].iloc[199]


def test_segment_metrics_partition_days():
    r = np.r_[0.0, np.full(149, 0.001)]
    nav = _nav(r)
    labels = pd.DataFrame({"x": [UP] * 50 + [DOWN] * 100}, index=nav.index)
    seg = segment_metrics(nav, 1e5, labels)["x"]
    assert seg[UP]["days"] + seg[DOWN]["days"] + seg["未标注"]["days"] == len(nav)
    assert seg["未标注"]["days"] == 1 and seg[UP]["days"] == 50                  # 第 t 天的收益归到 t − 1 的标签


def test_leaderboard_is_a_plain_sort():
    navs = {k: pd.Series(np.r_[np.ones(10), np.linspace(1, 1 + g, 21)], index=DAYS[:31]) for k, g in
            {"a": 0.05, "b": 0.10, "c": -0.02}.items()}
    lb = leaderboard(navs, days=20)
    assert list(lb["key"]) == ["b", "a", "c"] and lb["ret"].iloc[0] == pytest.approx(0.10)
    assert leaderboard({"short": pd.Series([1.0] * 5, index=DAYS[:5])}).empty
