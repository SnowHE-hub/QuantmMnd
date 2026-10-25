"""A4 市场态势：规则与滞后（合成数据，离线）+ 只用当日收盘前数据（真实数据：截断 / 注入对比）。"""
from __future__ import annotations

import re

import numpy as np
import pandas as pd
import pytest

from quantmind.v2 import regime
from quantmind.v2.pillars.common import LAKE

CFG = regime.load_cfg()
HAVE_DATA = (LAKE / "index_daily.parquet").exists()


def _metrics_used(cfg) -> set[str]:
    out = set()
    for st in cfg["states"].values():
        for grp in st.get("any", []):
            out |= {c[0] for c in grp}
    return out


def _neutral(n: int) -> pd.DataFrame:
    """所有规则都不成立的"中性"指标（→ 震荡轮动）。"""
    idx = pd.bdate_range("2023-01-02", periods=n)
    base = {"limit_down_hard_share": 0.001, "csi1000_vs_ma20": 0.01, "csi1000_ret_10d": 0.0, "above_ma20_share": 0.45,
            "hs300_vol_pct3y": 0.5, "hs300_vs_ma60": -0.01, "csi1000_vs_ma60": -0.01, "csi1000_ret_20d": 0.0,
            "max_ret_20d": 0.0, "amount_ratio": 0.9}
    assert _metrics_used(CFG) - {"recent_stress"} <= set(base), "synthetic frame misses a metric used by the rules"
    return pd.DataFrame({k: v for k, v in base.items()}, index=idx)


OFFENSE = {"hs300_vs_ma60": 0.03, "csi1000_vs_ma60": 0.04, "max_ret_20d": 0.05, "above_ma20_share": 0.7, "amount_ratio": 1.2}
CRISIS = {"limit_down_hard_share": 0.05, "csi1000_vs_ma20": -0.06}


def _set(m, days, vals):
    for k, v in vals.items():
        m.iloc[days, m.columns.get_loc(k)] = v


def test_thresholds_live_in_config():
    """分类与滞后代码里没有数值阈值（全部来自 configs/v2/regime.yaml）。"""
    import inspect
    for fn in (regime.rule_hits, regime.classify, regime._cond):
        code = inspect.getsource(fn).split('"""')[-1]
        lits = [x for x in re.findall(r"(?<![\w\[])\d+\.\d+", code) if x != "0.0"]   # 0.0 = recent_stress 的占位初值
        assert not lits, (fn.__name__, lits)


def test_confirm_min_hold_and_preempt():
    m = _neutral(40)
    _set(m, list(range(15, 20)), OFFENSE)
    _set(m, [20], CRISIS)
    _set(m, list(range(21, 40)), OFFENSE)
    lab = regime.classify(m, CFG)
    s = lab["state"].tolist()
    assert s[:17] == ["range_rotation"] * 17                    # 进攻需要连续 3 天
    assert s[17] == "offense"
    assert s[20] == "liquidity_crisis"                           # 危机当天抢占
    assert s[20:25] == ["liquidity_crisis"] * 5                  # 危机至少 5 天
    assert s[25] == "offense"
    assert lab["raw_state"].iloc[21] == "offense"


def test_flip_flop_does_not_switch():
    m = _neutral(40)
    _set(m, list(range(10, 40, 2)), OFFENSE)                     # 隔天进攻、隔天震荡
    lab = regime.classify(m, CFG)
    assert (lab["state"] == "range_rotation").all()
    assert (lab["raw_state"] == "offense").sum() == 15


def test_min_hold_blocks_early_exit():
    m = _neutral(45)
    _set(m, list(range(15, 22)), OFFENSE)                        # 第 17 天切进攻
    lab = regime.classify(m, CFG)
    s = lab["state"].tolist()
    assert s[17] == "offense"
    hold = CFG["hysteresis"]["min_hold_days"]
    # 第 22 天起原始态势回到震荡、第 24 天已连续 3 天，但进攻至少保持 min_hold_days
    first_back = s.index("range_rotation", 18)
    assert first_back - 17 == hold


def test_missing_metric_means_condition_false():
    m = _neutral(30)
    _set(m, list(range(5, 30)), OFFENSE)
    m.loc[m.index[5:], "amount_ratio"] = np.nan
    lab = regime.classify(m, CFG)
    assert (lab["raw_state"] != "offense").all()


def test_ebb_recovery_needs_recent_stress():
    m = _neutral(70)
    rec = {"csi1000_vs_ma20": 0.02, "above_ma20_share": 0.6}
    _set(m, list(range(5, 10)), rec)                             # 没有压力史：不是退潮修复
    _set(m, [20], CRISIS)
    _set(m, list(range(21, 30)), rec)
    lab = regime.classify(m, CFG)
    assert (lab["raw_state"].iloc[5:10] == "range_rotation").all()
    assert (lab["raw_state"].iloc[21:30] == "ebb_recovery").all()
    lb = CFG["windows"]["stress_lookback"]
    _set(m, list(range(20 + lb, 70)), rec)
    lab2 = regime.classify(m, CFG)
    assert lab2["raw_state"].iloc[20 + lb] == "range_rotation"   # 压力出现在 stress_lookback 天以前：不再算


# ---------------------------------------------------------------- 真实数据：只用当日收盘前的数据
class Since2023(regime.MarketSource):
    """只读 2023 年起的数据（测试更快、更省内存）；两次运行用同一个起点，比较结果。"""
    START = pd.Timestamp("2023-01-01")

    def index_daily(self, codes, end):
        x = super().index_daily(codes, end)
        return x[x["trade_date"] >= self.START]

    def _by_year(self, path, cols, end, key):
        return [t for t in super()._by_year(path, cols, end, key) if len(t) and t["trade_date"].min() >= self.START]

    def margin(self, end):
        x = super().margin(end)
        return x[x["trade_date"] >= self.START]


class InjectFuture(Since2023):
    """注入：as_of 当天的两融（次日才公布）+ as_of 之后的指数、行情、涨跌停记录。"""
    D = pd.Timestamp("2024-02-08")

    def index_daily(self, codes, end):
        x = super().index_daily(codes, end)
        y = x[x["trade_date"] == x["trade_date"].max()].copy()
        y["trade_date"] = self.D + pd.Timedelta(days=11)
        y["close"] *= 3
        return pd.concat([x, y], ignore_index=True)

    def margin(self, end):
        x = super().margin(end)
        y = x[x["trade_date"] == x["trade_date"].max()].copy()
        y["trade_date"] = self.D
        y["rzye"] *= 50
        return pd.concat([x[x["trade_date"] != self.D], y], ignore_index=True)


@pytest.fixture(scope="module")
def short_run():
    if not HAVE_DATA:
        pytest.skip("no data lake")
    m = regime.market_metrics("2024-02-08", Since2023(), CFG)
    return m, regime.classify(m, CFG)


@pytest.mark.skipif(not HAVE_DATA, reason="no data lake")
def test_labels_do_not_depend_on_later_data(short_run):
    m1, l1 = short_run
    m2 = regime.market_metrics("2024-03-29", Since2023(), CFG)
    l2 = regime.classify(m2, CFG)
    cut = m1.index
    pd.testing.assert_frame_equal(m1, m2.loc[cut], check_exact=False, rtol=1e-6)
    pd.testing.assert_frame_equal(l1, l2.loc[cut], check_exact=False, rtol=1e-6)
    assert set(_metrics_used(CFG) - {"recent_stress"}) <= set(m1.columns)


@pytest.mark.skipif(not HAVE_DATA, reason="no data lake")
def test_margin_of_as_of_day_not_used(short_run):
    m1, _ = short_run
    m3 = regime.market_metrics("2024-02-08", InjectFuture(), CFG)
    d = pd.Timestamp("2024-02-08")
    assert m3.loc[d, "margin_chg_20d"] == pytest.approx(m1.loc[d, "margin_chg_20d"], rel=1e-9)
    assert m3.index[-1] == d                                     # 未来的指数行不进入
    pd.testing.assert_series_equal(m1["hs300_vs_ma20"], m3["hs300_vs_ma20"])
