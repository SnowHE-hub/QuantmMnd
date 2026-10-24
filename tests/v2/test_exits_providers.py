"""V2 Beta B3 / B4：临时提供者——态势分类规则（含边界）、风险截面（波动 / beta）、三分位分档、评分提供者的时效与来源标注."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quantmind.v2.exits import providers as pv
from quantmind.v2.exits.config import load_config
from quantmind.v2.holdings.prices import WidePrices

CFG = load_config()


def _m(below: int, above: int, vol: float | None, n: int = 4) -> dict:
    tr = {}
    for i in range(n):
        if i < below:
            tr[f"i{i}"] = {"vs_ma20": -0.01, "vs_ma60": -0.02}
        elif i < below + above:
            tr[f"i{i}"] = {"vs_ma20": 0.01, "vs_ma60": 0.02}
        else:
            tr[f"i{i}"] = {"vs_ma20": 0.01, "vs_ma60": -0.02}
    return {"trend": tr, "volatility_hs300": {"realized_vol_20d_pct3y": vol}}


@pytest.mark.parametrize("below,above,vol,label", [
    (4, 0, 0.5, "defensive"), (3, 0, 0.5, "defensive"), (2, 0, 0.5, "neutral"), (4, 0, 0.90, "crisis"), (4, 0, 0.8999, "defensive"),
    (0, 3, 0.95, "offensive"), (1, 2, 0.5, "neutral"), (4, 0, None, "defensive")])
def test_classify_market_rule_and_boundaries(below, above, vol, label):
    lab, det = pv.classify_market(_m(below, above, vol), CFG["regime"])
    assert lab == label and det["share_below_both"] == below / 4


def test_classify_market_without_trend_is_unknown():
    assert pv.classify_market({}, CFG["regime"])[0] == "unknown"


def test_regime_on_real_m_market_json_shape():
    m = {"trend": {"沪深300": {"vs_ma20": -0.044, "vs_ma60": -0.087}, "中证500": {"vs_ma20": -0.056, "vs_ma60": -0.101},
                   "中证1000": {"vs_ma20": -0.056, "vs_ma60": -0.089}, "中证2000": {"vs_ma20": -0.059, "vs_ma60": -0.064}},
         "volatility_hs300": {"realized_vol_20d_pct3y": 0.689}}
    assert pv.classify_market(m, CFG["regime"])[0] == "defensive"


def test_risk_cross_section_recovers_beta_and_vol():
    rng = np.random.default_rng(3)
    days = pd.bdate_range("2025-06-02", periods=300)
    rm = rng.normal(0, 0.01, len(days))
    idx = pd.DataFrame({"000300.SH": 1000 * np.cumprod(1 + rm)}, index=days)
    rows = []
    for t, b in (("A", 0.5), ("B", 1.0), ("C", 2.0)):
        c = 10 * np.cumprod(1 + b * rm + rng.normal(0, 0.002, len(days)))
        rows += [{"ts_code": t, "trade_date": d, "open": x, "high": x, "low": x, "close": x, "pre_close": x, "vol": 1.0,
                  "adj_factor": 1.0} for d, x in zip(days, c, strict=True)]
    px = WidePrices.from_long(pd.DataFrame(rows), index_close=idx)
    r = pv.risk_cross_section(px, days[-1], ["A", "B", "C", "missing"], CFG["scores"])
    assert r.loc["A", "beta"] == pytest.approx(0.5, abs=0.05) and r.loc["C", "beta"] == pytest.approx(2.0, abs=0.1)
    assert r.loc["A", "vol"] < r.loc["B", "vol"] < r.loc["C", "vol"] and "missing" not in r.index
    short = pv.risk_cross_section(px, days[60], ["A"], CFG["scores"])          # 不到 120 个观测：beta 缺失而不是乱算
    assert np.isnan(short.loc["A", "beta"]) and not np.isnan(short.loc["A", "vol"])


def test_terciles_and_buckets():
    cuts = pv.tercile_cuts(pd.Series(np.arange(90, dtype=float)))
    assert pv.bucket(0.0, cuts) == 0 and pv.bucket(45.0, cuts) == 1 and pv.bucket(89.0, cuts) == 2
    assert pv.bucket(None, cuts) is None and pv.tercile_cuts(pd.Series([1.0, 2.0])) is None


def test_interim_score_provider_staleness_and_labels(monkeypatch):
    td = pd.bdate_range("2026-09-01", "2026-12-31")
    calls = []

    def fake_oos(dates):
        calls.append(dates)
        d = pd.Timestamp(dates[0])
        return pd.DataFrame({"as_of": d, "ticker": ["A", "B", "C", "D"], "score": [0.1, 0.4, -0.2, 0.9]})
    import quantmind.v2.exits.expected as ex
    monkeypatch.setattr(ex, "oos_ens", fake_oos)
    p = pv.InterimEns20Provider(td, max_staleness_td=5, runs=[])
    f = p.cross_section("2026-10-08")
    assert f.attrs["interim"] and f.attrs["evidence_id"] == "t030:oos_ens20:2026-10-08" and "T-030" in f.attrs["source"]
    assert f.loc["D", "pct"] == 100.0 and f.loc["C", "pct"] == 25.0
    f = p.cross_section("2026-10-14")                        # 冻结日 10-09 之后 3 个交易日：用 10-09 的样本外分数
    assert f.attrs["score_date"] == "2026-10-09"
    assert p.cross_section("2026-10-20") is None             # 超过 5 个交易日：不给过期评分
