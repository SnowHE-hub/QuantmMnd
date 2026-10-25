"""T-060 / T-061 / T-062：V2 重构时 Alpha 报告的三个域外问题的回归测试（快报同比、两融覆盖跳变、HAR 零波动）。"""
from __future__ import annotations

import numpy as np
import pandas as pd

from quantmind.line_a.event_monitor import express_np_yoy, scan
from quantmind.line_a.m_market import _margin
from quantmind.line_a.obs_arms import har_sigma, inv_vol_weights


def _cal(lake, start="2026-09-01", end="2026-10-31"):
    cal = pd.date_range(start, end, freq="D")
    pd.DataFrame({"cal_date": cal.strftime("%Y%m%d"), "is_open": (cal.weekday < 5).astype(int)}).to_parquet(
        lake / "trade_cal_sse.parquet")


def test_express_np_yoy_is_computed_from_prior_year_amount():
    assert express_np_yoy(2e8, 1e8) == 100
    assert express_np_yoy(4e7, 1e8) == -60
    assert express_np_yoy(-2e8, -1e8) == -100          # 亏损扩大
    assert express_np_yoy(1e8, -1e8) == 200            # 扭亏
    assert express_np_yoy(1e8, 0) is None
    assert express_np_yoy(None, 1e8) is None
    assert express_np_yoy(1e8, float("nan")) is None


def test_e03_uses_growth_not_prior_year_amount(tmp_path):
    lake = tmp_path / "data/lake"
    (lake / "events").mkdir(parents=True)
    _cal(lake)
    # 真实行的形状：yoy_net_profit 是去年同期净利润（元）；旧规则把"去年同期亏损"当成"同比 ≤ −50%"
    pd.DataFrame({"ts_code": ["000001.SZ", "688362.SH", "002108.SZ", "000004.SZ"],
                  "ann_date": ["20261021"] * 4, "end_date": ["20260930"] * 4,
                  "n_income": [4.0e7, 6.708711e7, 1.961373e8, 5.0e7],
                  "yoy_net_profit": [1.0e8, -9.338789e7, 1.397676e8, 0.0]}).to_parquet(
        lake / "events/express_20261023.parquet")
    ev = {e.ticker: e for e in scan(tmp_path, "2026-10-21")}
    assert (ev["000001.SZ"].rule, ev["000001.SZ"].importance) == ("E03", "major")
    assert "-60.0%" in ev["000001.SZ"].summary
    assert (ev["688362.SH"].rule, ev["688362.SH"].importance) == ("E04", "watch")      # 扭亏，旧规则误报 E03
    assert "+171.8%" in ev["688362.SH"].summary
    assert (ev["002108.SZ"].rule, ev["000004.SZ"].rule) == ("E04", "E04")
    assert "无法计算" in ev["000004.SZ"].summary


def _margin_lake(tmp_path):
    """X、Y、Z 每天都涨 1%；Z（大票）第 10 天缺一天（类似 2026-10-09），W 第 20 天起才进入明细（类似 2026-06-01）。"""
    lake = tmp_path / "lake"
    lake.mkdir()
    days = pd.bdate_range("2026-01-05", periods=30)
    rows = []
    for t, d in enumerate(days):
        g = 1.01 ** t
        rows += [(d, "X", 100 * g), (d, "Y", 200 * g)]
        if t != 10:
            rows.append((d, "Z", 10_000 * g))
        if t >= 20:
            rows.append((d, "W", 50_000 * g))
    pd.DataFrame(rows, columns=["trade_date", "ts_code", "rzrqye"]).to_parquet(lake / "margin.parquet")
    return lake, days


def test_margin_changes_ignore_coverage_jumps(tmp_path):
    lake, days = _margin_lake(tmp_path)
    for t in (12, 14, 24, 29):                                   # 5 日窗口跨过缺一天和新成员进入
        r = _margin(lake, days[t])
        assert np.isclose(r["chg_5d"], 1.01 ** 5 - 1), (t, r)
        assert not r["partial_coverage"]
    r = _margin(lake, days[29])
    assert np.isclose(r["chg_20d"], 1.01 ** 20 - 1)              # 跨过第 10 天和第 20 天
    assert r["pct3y"] == 1.0 and r["n_stocks"] == 4
    assert np.isclose(r["balance_yuan"], (100 + 200 + 10_000 + 50_000) * 1.01 ** 29)


def test_margin_flags_partial_day(tmp_path):
    lake, days = _margin_lake(tmp_path)
    r = _margin(lake, days[10])
    assert r["partial_coverage"] and r["n_stocks"] == 2
    assert np.isclose(r["chg_5d"], 1.01 ** 5 - 1)                # 直接求和会是 −97%
    assert r["pct3y"] == 1.0                                     # 直接求和会是最低


def test_margin_source_absent(tmp_path):
    lake, days = _margin_lake(tmp_path)
    assert _margin(lake, days[0] - pd.Timedelta(days=1)) == {"status": "source_absent"}


def test_har_sigma_flat_window_is_nan_and_weights_stay_finite():
    rng = np.random.default_rng(0)
    days = pd.bdate_range("2026-03-02", periods=120)
    walk = 10 * np.exp(np.cumsum(rng.normal(0, 0.02, len(days))))
    tail_flat = walk.copy()
    tail_flat[-6:] = tail_flat[-7]                                # 最近 5 个收益为 0（只有 5 日窗口零波动）
    px = pd.concat([pd.DataFrame({"ts_code": t, "trade_date": days, "close": c, "adj_factor": 1.0})
                    for t, c in (("A", walk), ("B", np.full(len(days), 8.0)), ("C", tail_flat))], ignore_index=True)
    d = days[-1]
    s = har_sigma(px, [d])
    assert np.isfinite(s[(d, "A")]) and s[(d, "A")] > 0
    for t in ("B", "C"):                                          # 旧实现：log(0) → σ̂ = 0
        assert not np.isfinite(s.get((d, t), np.nan))
    w = inv_vol_weights(s)(d, ["A", "B", "C"])
    v = np.array(list(w.values()))
    assert np.isfinite(v).all() and np.isclose(v.sum(), 1.0)
