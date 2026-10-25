"""A5 态势 → 四维权重：拟合规则（正部、归一、向等权收缩）、Holm、块自助检验的拒绝率、逐日评估、目标变量与 api_analytics.forward 同口径。"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quantmind.v2.pillars import weights as wt
from quantmind.v2.pillars.common import LAKE

SC = wt.SCORE_COLS


def _ic_frame(n, m, seed=0):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2021-01-01", periods=n, freq="W-FRI")
    return pd.DataFrame(rng.normal(0, 0.01, size=(n, 4)) + np.asarray(m), index=idx, columns=SC)


def test_fit_positive_part_normalize_and_shrink():
    ic = _ic_frame(52, [0.05, -0.05, -0.05, -0.05])
    states = pd.Series("offense", index=ic.index)
    w = wt.fit_weights(ic, states, n0=52)
    o = w["offense"]
    assert o["n"] == 52 and o["raw"] == pytest.approx([1, 0, 0, 0])
    assert o["weights"] == pytest.approx([0.625, 0.125, 0.125, 0.125])        # λ = 52 / (52 + 52)
    assert w["liquidity_crisis"]["weights"] == pytest.approx([0.25] * 4) and w["liquidity_crisis"]["n"] == 0
    for s in wt.STATES:
        assert min(w[s]["weights"]) >= 0 and sum(w[s]["weights"]) == pytest.approx(1)


def test_fit_all_negative_is_equal():
    ic = _ic_frame(30, [-0.05] * 4)
    w = wt.fit_weights(ic, pd.Series("range_rotation", index=ic.index), n0=52)
    assert w["range_rotation"]["weights"] == pytest.approx([0.25] * 4)


def test_holm():
    assert wt.holm([0.01, 0.04], 0.05) == [True, True]
    assert wt.holm([0.04, 0.01], 0.05) == [True, True]
    assert wt.holm([0.03, 0.04], 0.05) == [False, False]
    assert wt.holm([0.02, None], 0.05) == [True, False]
    assert wt.holm([0.026, 0.001], 0.05) == [True, True]                  # 0.001 ≤ 0.025，0.026 ≤ 0.05


def test_holm_second_step_threshold():
    assert wt.holm([0.001, 0.049], 0.05) == [True, True]
    assert wt.holm([0.001, 0.051], 0.05) == [True, False]


def test_boot_test_rejection_rates():
    rng = np.random.default_rng(1)
    rej0 = rej1 = 0
    for _ in range(100):
        e = rng.normal(size=150)
        x = np.convolve(e, np.ones(4) / 2, mode="same")              # 重叠持有期那样的短程相关
        rej0 += wt.boot_test(x, 8, 999, 0)["p_one_sided"] <= 0.05
        rej1 += wt.boot_test(x + 0.8, 8, 999, 0)["p_one_sided"] <= 0.05
    assert rej0 <= 15 and rej1 >= 90


def test_politis_white_larger_for_persistent_series():
    rng = np.random.default_rng(2)
    iid = rng.normal(size=300)
    ar = np.zeros(300)
    for t in range(1, 300):
        ar[t] = 0.8 * ar[t - 1] + rng.normal()
    assert wt.politis_white(ar) > wt.politis_white(iid) >= 1


def _panel(n_dates=40, n=400, seed=3):
    rng = np.random.default_rng(seed)
    rows = []
    for d in pd.date_range("2024-01-05", periods=n_dates, freq="W-FRI"):
        s = rng.uniform(0, 100, size=(n, 4))
        y = 0.002 * (s[:, 0] - 50) + rng.normal(0, 0.1, size=n)
        rows.append(pd.DataFrame({"as_of": d, "ticker": [f"{i:06d}.SZ" for i in range(n)], **{c: s[:, k] for k, c in enumerate(SC)},
                                  "y": y - y.mean()}))
    return pd.concat(rows, ignore_index=True)


def test_eval_daily_prefers_informative_pillar():
    p = _panel()
    states = pd.Series("offense", index=p["as_of"].unique())
    w = {s: {"weights": [0.25] * 4} for s in wt.STATES} | {"global": {"weights": [0.25] * 4}}
    w["offense"] = {"weights": [0.7, 0.1, 0.1, 0.1]}
    e = wt.eval_daily(p, states, w, 0.2)
    assert len(e) == 40 and (e["n"] == 400).all()
    assert e["d1"].mean() > 0 and e["d2"].mean() > 0
    assert e["d1_glob"].abs().max() == 0                               # 全局 = 等权时差为 0
    assert e["turn_reg"].isna().iloc[0] and e["turn_reg"].iloc[1:].between(0, 1).all()


def test_top_set_deterministic():
    g = pd.DataFrame({"ticker": list("abcde"), "c": [1, 3, 3, 2, 0]})
    assert list(wt.top_set(g, "c", 0.4)) == ["b", "c"]
    assert len(wt.top_set(g, "c", 0.01)) == 1


def test_build_panel_filters_and_demeans():
    d = pd.Timestamp("2024-01-05")
    sc = pd.DataFrame({"as_of": d, "ticker": ["a", "b", "c", "d"], "in_pool": [True, True, True, False],
                       "veto": [False, True, False, False], **{c: [1.0, 2.0, np.nan if c == SC[0] else 3.0, 4.0] for c in SC}})
    sc.loc[2, SC[0]] = 5.0
    fwd = pd.DataFrame({"as_of": d, "ticker": ["a", "b", "c", "d"], "ret": [0.1, 0.2, 0.3, np.nan]})
    p = wt.build_panel(sc, fwd)
    assert list(p["ticker"]) == ["a", "c"] and p["y"].tolist() == pytest.approx([-0.1, 0.1])


@pytest.mark.timeout(300)           # 读价格面板与涨跌停表（约 20 秒），机器忙时更慢
@pytest.mark.skipif(not (LAKE / "daily_basic.parquet").exists(), reason="no data lake")
def test_forward_matches_api_analytics_forward():
    """目标变量与 /api/forward 同口径：T+1 开盘复权入场、第 20 个交易日收盘、开盘涨停 / 停牌不可成交。"""
    from quantmind.line_a.api_analytics import forward
    from quantmind.v2.pillars.common import research_pool
    d = "2026-08-04"
    tk = research_pool(d)[0][:60]
    mine = wt.forward_excess_raw([d], tk, 20).set_index("ticker")
    ref = pd.DataFrame(forward(tk, d, horizons=(20,), pool=tk)["rows"]).set_index("ticker")
    ok = ref["status"] == "filled"
    assert mine.loc[ok[~ok].index, "ret"].isna().all()
    pd.testing.assert_series_equal(mine.loc[ok[ok].index, "ret"].astype(float), ref.loc[ok, "ret_20"].astype(float),
                                   check_names=False, rtol=1e-9)
