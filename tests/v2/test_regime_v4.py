"""U4 regime-v4 影子版：时点（未来数据不影响 D）、资金面三值、政策利率表、断点表、6 态优先级与滞后、叠加层时点、安慰剂、取数守护。
合成数据为主（离线、不联网）；两个真实数据测试只读本机数据湖（指数口径与 v3 逐位相同、短窗口特征的时点）。"""
from __future__ import annotations

import inspect
import json
import re
import ssl
from datetime import datetime

import numpy as np
import pandas as pd
import pytest

from quantmind.v2.pillars.common import LAKE, Calendar
from quantmind.v2.regime_v4 import classify as cl
from quantmind.v2.regime_v4 import ext_data as xd
from quantmind.v2.regime_v4 import features as ft
from quantmind.v2.regime_v4 import load_cfg
from quantmind.v2.regime_v4 import overlay as ov
from quantmind.v2.regime_v4 import placebo as pl

CFG = load_cfg()
HAVE_LAKE = (LAKE / "index_daily.parquet").exists() and (LAKE / "trade_cal_sse.parquet").exists()
BJ = xd.BJ


def _cal(start="2026-09-01", n=80) -> Calendar:
    return Calendar(pd.bdate_range(start, periods=n))


# ---------------------------------------------------------------- 政策利率表与断点表
def test_policy_table_sources_and_switch():
    t = ft.policy_table()
    assert t["effective"].is_monotonic_increasing
    assert set(t["status"]) <= {"已核实", "未核实"}
    for _, r in t.iterrows():
        assert r["source"].startswith("https://www.pbc.gov.cn/"), r["effective"]
    on = ft.policy_on(pd.to_datetime(["2026-10-30", "2026-11-01", "2026-11-02", "2026-11-03"]), t)
    assert on["policy_anchor"].tolist() == ["7D", "7D", "ON", "ON"]
    assert on["policy_rate"].tolist() == [1.40, 1.40, 1.25, 1.25]
    assert ft.policy_on(pd.to_datetime(["2018-06-01"]), t)["policy_anchor"].isna().all()   # 表起点之前：空，不猜


def test_policy_table_rejects_duplicate_dates(tmp_path):
    p = tmp_path / "p.yaml"
    p.write_text("rows:\n - {effective: '2020-01-01', anchor: 7D, rate: 2.5, status: 已核实, source: x}\n"
                 " - {effective: '2020-01-01', anchor: 7D, rate: 2.4, status: 已核实, source: y}\n", encoding="utf-8")
    with pytest.raises(ValueError):
        ft.policy_table(p)
    q = tmp_path / "q.yaml"                                   # 未加引号的 ON 会被 YAML 读成布尔值：必须报错
    q.write_text("rows:\n - {effective: '2026-11-02', anchor: ON, rate: 1.25, status: 已核实, source: x}\n", encoding="utf-8")
    with pytest.raises(ValueError):
        ft.policy_table(q)


def test_break_flags_table():
    d = pd.to_datetime(["2026-10-23", "2026-10-26", "2026-10-27", "2026-11-02"])
    anchor = pd.Series(["7D", "7D", "7D", "ON"], index=d)
    b = ft.break_flags(pd.DatetimeIndex(d), pd.Series([np.nan, 1.0, 0.0, np.nan], index=d), anchor)
    assert b["idx_break_sse_method"].tolist() == [0, 1, 1, 1]
    assert b["idx_break_sse_member_688825"].tolist() == [0, 0, 1, 1]
    assert b["policy_anchor_break"].tolist() == [0, 0, 0, 1]
    assert b["funding_na"].tolist() == [1, 0, 0, 1]
    assert b["idx_rebalance"].isna().all()               # 没有带来源的调样日表 → 空，不是 0


# ---------------------------------------------------------------- 资金面
def _repo(dates, dr001, dr007=None, gc001=None):
    rows = []
    for i, d in enumerate(dates):
        for code, v in (("DR001.IB", dr001), ("DR007.IB", dr007), ("204001.SH", gc001)):
            val = v[i] if v is not None else 1.5
            rows.append({"ts_code": code, "trade_date": d.strftime("%Y%m%d"), "weight": val})
    return pd.DataFrame(rows)


EMPTY_SHIBOR = pd.DataFrame(columns=["date", "on", "1w"])


def test_funding_uses_previous_trading_day_only():
    """D 当天的回购利率跳升不影响 D 的资金面（D 收盘后才发布），D+1 才看到。"""
    cal = _cal("2026-10-01", 40)
    days = cal.days
    base = [1.40] * len(days)
    spike = list(base)
    k = 20
    spike[k] = 2.40
    f0 = ft.funding_features(days[5:], CFG, cal, repo=_repo(days, base), shibor=EMPTY_SHIBOR)
    f1 = ft.funding_features(days[5:], CFG, cal, repo=_repo(days, spike), shibor=EMPTY_SHIBOR)
    d = days[k]
    assert f0.loc[d].equals(f1.loc[d])
    assert f1.at[days[k + 1], "dr001"] == 2.40 and f1.at[days[k + 1], "funding_J1"] == 1.0
    assert f1.at[days[k + 1], "funding_tight"] == 1.0
    assert f1.at[d, "funding_obs_date"] == days[k - 1]


def test_funding_first_calendar_day_is_empty():
    cal = _cal("2026-10-01", 10)
    f = ft.funding_features(cal.days, CFG, cal, repo=_repo(cal.days, [1.4] * 10), shibor=EMPTY_SHIBOR)
    assert pd.isna(f["funding_obs_date"].iloc[0]) and np.isnan(f["dr001"].iloc[0])
    assert f["funding_obs_date"].iloc[1] == cal.days[0]


def test_funding_future_rows_do_not_change_past():
    cal = _cal("2026-10-01", 40)
    days = cal.days
    rng = np.random.default_rng(1)
    v = list(1.4 + rng.normal(0, 0.2, len(days)))
    full = ft.funding_features(days[5:], CFG, cal, repo=_repo(days, v), shibor=EMPTY_SHIBOR)
    cut = ft.funding_features(days[5:30], CFG, cal, repo=_repo(days[:30], v[:30]), shibor=EMPTY_SHIBOR)
    pd.testing.assert_frame_equal(full.loc[cut.index], cut)


def test_funding_tight_three_valued():
    """11-02 之前：跳升 → 1，否则 NA（不是 0）；11-02 起：S / J1 / J3 都可计算且都不成立 → 0；利差连续 3 日 ≥ 0.5 → 1。"""
    cal = Calendar(pd.bdate_range("2026-10-01", "2026-12-31"))
    days = cal.days
    v = [1.40] * len(days)
    f = ft.funding_features(days[5:], CFG, cal, repo=_repo(days, v), shibor=EMPTY_SHIBOR)
    pre = f[f["funding_obs_date"] < pd.Timestamp("2026-11-02")]
    assert pre["funding_tight"].isna().all() and pre["spread_on"].isna().all()
    post = f[f["funding_obs_date"] >= pd.Timestamp("2026-11-06")]
    assert (post["funding_tight"] == 0).all()            # DR001 1.40 − 1.25 = 0.15 < 0.5
    assert np.allclose(post["spread_on"], 0.15)
    v2 = [1.40 if d < pd.Timestamp("2026-11-16") else 1.80 for d in days]   # 1.80 − 1.25 = 0.55，且 0.40 的单日跳升
    g = ft.funding_features(days[5:], CFG, cal, repo=_repo(days, v2), shibor=EMPTY_SHIBOR)
    by_obs = g.set_index("funding_obs_date")
    assert by_obs.at[pd.Timestamp("2026-11-16"), "funding_J1"] == 1.0
    assert by_obs.at[pd.Timestamp("2026-11-17"), "funding_S"] == 0.0     # 才 2 天
    assert by_obs.at[pd.Timestamp("2026-11-18"), "funding_S"] == 1.0     # 连续 3 天
    assert by_obs.at[pd.Timestamp("2026-11-18"), "funding_tight"] == 1.0


def test_calendar_spike_month_end_and_pre_holiday():
    days = pd.bdate_range("2026-09-01", "2026-10-30")
    days = days[~days.isin(pd.bdate_range("2026-10-01", "2026-10-07"))]
    cal = Calendar(days)
    s = pd.Series(ft.calendar_spike(days, cal, 2, 3), index=days)
    assert s[pd.Timestamp("2026-09-30")] == 1 and s[pd.Timestamp("2026-09-29")] == 1    # 月末 + 节前
    assert s[pd.Timestamp("2026-09-28")] == 0
    assert s[pd.Timestamp("2026-10-29")] == 1 and s[pd.Timestamp("2026-10-15")] == 0


# ---------------------------------------------------------------- 广度
def test_breadth_from_frames_and_collapse():
    d = pd.bdate_range("2026-10-01", periods=6)
    rows = []
    for i, day in enumerate(d):
        down = i in (1, 3, 4)
        for j in range(12):
            pc = 10.0
            c = pc * (0.97 if (down and j < 11) else 1.01 if not down else 1.02)
            rows.append({"ts_code": f"{600000 + j}.SH", "trade_date": day, "close": c, "pre_close": pc, "vol": 1.0, "amount": float(j + 1)})
    px = pd.DataFrame(rows)
    mv = px[["ts_code", "trade_date"]].assign(mv_prev=[float(int(t[:6]) - 599999) for t in px["ts_code"]])
    b = ft.breadth_derived(ft.breadth_from_frames(px, mv, CFG), CFG)
    assert b.at[d[1], "n_down"] == 11 and b.at[d[1], "n_up"] == 1
    assert b.at[d[1], "down_up_ratio"] == 11
    assert b.at[d[1], "breadth_collapse_day"] == 1 and b.at[d[0], "breadth_collapse_day"] == 0
    assert b.at[d[4], "breadth_collapse_3in5"] == 1                     # 第 1、3、4 天 → 5 日里 3 天
    assert np.isnan(b.at[d[3], "breadth_collapse_3in5"])                # 不足 5 日：空
    assert b.at[d[0], "top20_amt_share"] == 1.0
    tot = sum(range(1, 13))
    assert np.isclose(b.at[d[0], "top100_amt_share"], 1.0) and tot == 78
    w = np.arange(1, 13, dtype=float)
    r = np.where(np.arange(12) < 11, -0.03, 0.02)
    assert np.isclose(b.at[d[1], "sh_mvw_ret_1d"], (w * r).sum() / w.sum())
    assert np.isclose(b.at[d[1], "idx_minus_ew_sh"], (w * r).sum() / w.sum() - r.mean())
    assert np.isclose(b.at[d[0], "top10_mv_share_sh"], w[-10:].sum() / w.sum())


# ---------------------------------------------------------------- 6 态与滞后
def _neutral(n: int) -> pd.DataFrame:
    idx = pd.bdate_range("2023-01-02", periods=n)
    base = {"limit_down_hard_share": 0.001, "csi_all_vs_ma20": 0.01, "funding_tight": np.nan, "csi_all_ret_10d": 0.0,
            "above_ma20_share": 0.45, "breadth_collapse_3in5": 0.0, "hs300_vol_pct3y": 0.5, "hs300_vs_ma60": -0.01,
            "csi_all_vs_ma60": -0.01, "csi_all_ret_20d": 0.0, "ew_ret_20d": 0.0, "max_ret_20d_v4": 0.0, "amount_ratio": 0.9}
    used = {c[0] for st in CFG["states"].values() for g in st.get("any", []) for c in g} - {"recent_stress"}
    assert used <= set(base), used - set(base)
    return pd.DataFrame(dict(base), index=idx)


def _set(m, days, vals):
    for k, v in vals.items():
        m.iloc[days, m.columns.get_loc(k)] = v


CAPS = cl.exposure_caps(CFG)


def test_priority_order_and_caps():
    assert CFG["priority"] == ["liquidity_crisis", "structural_stampede", "high_vol_defense", "offense", "ebb_recovery", "range_rotation"]
    assert CAPS["structural_stampede"] == 0.4 and CAPS["liquidity_crisis"] == 0.3 and CAPS["high_vol_defense"] == 0.6
    assert CFG["shadow_routing"]["a5_weight_state"] == {"structural_stampede": "high_vol_defense"}


def test_crisis_requires_funding_confirmation():
    m = _neutral(30)
    _set(m, [10], {"breadth_collapse_3in5": 1.0})                         # 崩塌，资金面 NA
    _set(m, [20], {"limit_down_hard_share": 0.05, "csi_all_vs_ma20": -0.05, "funding_tight": 0.0})   # 崩塌，资金面明确不紧
    lab = cl.classify(m, CFG, CAPS)
    assert lab["raw_state"].iloc[10] == "structural_stampede"
    assert lab["raw_state"].iloc[20] == "structural_stampede"
    assert "liquidity_crisis" not in set(lab["raw_state"])
    m2 = m.copy()
    _set(m2, [10], {"funding_tight": 1.0})
    assert cl.classify(m2, CFG, CAPS)["raw_state"].iloc[10] == "liquidity_crisis"


def test_preempt_between_crisis_and_stampede():
    m = _neutral(51)
    _set(m, [10], {"breadth_collapse_3in5": 1.0})
    _set(m, [11], {"breadth_collapse_3in5": 1.0, "funding_tight": 1.0})
    _set(m, list(range(12, 31)), {"breadth_collapse_3in5": 1.0})
    lab = cl.classify(m, CFG, CAPS)
    s = lab["state"].tolist()
    assert s[:10] == ["range_rotation"] * 10
    assert s[10] == "structural_stampede"                                # 抢占：1 天确认，无视震荡的最短持续
    assert s[11:16] == ["liquidity_crisis"] * 5                          # 更高优先级立即抢占；至少保持 5 天
    assert s[16] == "structural_stampede"                                # 低优先级抢占态要等危机满 5 天
    assert s[31:33] == ["structural_stampede"] * 2 and s[33] == "range_rotation"   # 普通态势 3 天确认
    assert lab["exposure_cap_shadow"].iloc[10] == 0.4 and lab["exposure_cap_shadow"].iloc[12] == 0.3
    assert lab["a5_weight_state"].iloc[10] == "high_vol_defense" and lab["a5_weight_state"].iloc[12] == "liquidity_crisis"


def test_normal_states_confirm_and_hold():
    m = _neutral(40)
    _set(m, [12, 13, 14], {"csi_all_ret_20d": -0.11})
    lab = cl.classify(m, CFG, CAPS)
    s = lab["state"].tolist()
    assert s[13] == "range_rotation" and s[14] == "high_vol_defense"   # 3 天确认（且震荡已满 10 天）
    assert s[23] == "high_vol_defense" and s[24] == "range_rotation"   # 至少 10 天，再 3 天确认
    m2 = _neutral(20)
    _set(m2, [12, 13, 14], {"ew_ret_20d": -0.13})                       # 等权替代路径
    assert cl.classify(m2, CFG, CAPS)["state"].iloc[14] == "high_vol_defense"
    m3 = _neutral(20)
    _set(m3, [3, 4, 5], {"csi_all_ret_20d": -0.11})
    assert cl.classify(m3, CFG, CAPS)["state"].iloc[5] == "range_rotation"   # 普通态势不能无视最短持续


def test_ebb_needs_recent_stress_incl_stampede():
    m = _neutral(60)
    _set(m, [5], {"breadth_collapse_3in5": 1.0})
    _set(m, list(range(20, 30)), {"csi_all_vs_ma20": 0.02, "above_ma20_share": 0.55})
    lab = cl.classify(m, CFG, CAPS)
    assert lab["recent_stress"].iloc[20] == 1
    assert lab["raw_state"].iloc[20] == "ebb_recovery"


def test_labels_only_depend_on_past():
    rng = np.random.default_rng(0)
    m = _neutral(120)
    m["csi_all_ret_20d"] = rng.normal(-0.03, 0.05, len(m))
    m["breadth_collapse_3in5"] = (rng.random(len(m)) < 0.05).astype(float)
    m["funding_tight"] = np.where(rng.random(len(m)) < 0.5, 1.0, np.nan)
    full = cl.classify(m, CFG, CAPS)
    for k in (30, 77, 119):
        part = cl.classify(m.iloc[:k], CFG, CAPS)
        pd.testing.assert_frame_equal(part, full.iloc[:k])


def test_classify_has_no_numeric_literals():
    code = inspect.getsource(cl.hysteresis) + inspect.getsource(cl.classify)
    assert not [x for x in re.findall(r"(?<![\w\[])\d+\.\d+", code) if x != "0.0"]


# ---------------------------------------------------------------- 叠加层（D' 盘前）
def _glob_rows(code, days_vals, fetched):
    return pd.DataFrame([{"ts_code": code, "trade_date": d, "close": v, "fetched_at": fetched} for d, v in days_vals])


def _series(spx_rows, a50_rows=None, fx_rows=None, fetched="2026-10-31T06:00:00+08:00"):
    g = [_glob_rows("SPX", spx_rows, fetched)]
    if a50_rows:
        g.append(_glob_rows("XIN9", a50_rows, fetched))
    glob = pd.concat(g, ignore_index=True)
    fx = pd.DataFrame([{"ts_code": "USDCNH.FXCM", "trade_date": d, "bid_close": v, "ask_close": v, "fetched_at": fetched}
                       for d, v in (fx_rows or [])], columns=["ts_code", "trade_date", "bid_close", "ask_close", "fetched_at"])
    return ov.prep_global(CFG, glob=glob, fx=fx)


def _labels(days, state="range_rotation"):
    return pd.DataFrame({"state": state, "amount_yi": 10000.0}, index=days)


NO_IPO = pd.DataFrame(columns=["ts_code", "issue_date", "funds", "price", "fetched_at"])


def test_overlay_session_window_and_cumulative():
    cal = Calendar(pd.bdate_range("2026-10-01", "2026-11-30"))
    d = pd.Timestamp("2026-10-30")       # 周五 → 下周一
    s = _series([("20261029", 100.0), ("20261030", 97.0), ("20261102", 50.0)], fetched="2026-11-02T06:00:00+08:00")
    row = ov.overlay_row(d, _labels(cal.between("2026-10-01", "2026-10-30")), CFG, cal, s, NO_IPO, pd.Series(dtype=float), live=True)
    assert row["ext_spx_session"] == "2026-10-30"                        # D' 当天（11-02）的美股时段不能用
    assert np.isclose(row["ext_spx_ret"], -0.03)
    assert row["ext_shock"] == 1.0 and row["overlay_state"] == "high_vol_defense" and row["status"] == "待验证"
    assert np.isnan(row["fx_cnh_chg"])


def test_overlay_live_fetch_time_rules():
    cal = Calendar(pd.bdate_range("2026-10-01", "2026-11-30"))
    d = pd.Timestamp("2026-11-05")
    lab = _labels(cal.between("2026-10-01", "2026-11-05"), "offense")
    rows = [("20261104", 100.0), ("20261105", 96.0)]
    for fetched, ok in (("2026-11-06T05:20:00+08:00", False),     # 05:30 之前拉的不算
                        ("2026-11-06T09:30:00+08:00", False),     # 盘前 09:15 之后才拉到 → 不算
                        ("2026-11-06T04:50:00+08:00", False),     # 美股 11-05 收盘（北京 11-06 05:00）+30 分钟之前
                        ("2026-11-06T06:10:00+08:00", True)):
        row = ov.overlay_row(d, lab, CFG, cal, _series(rows, fetched=fetched), NO_IPO, pd.Series(dtype=float), live=True)
        assert (row["ext_shock"] == 1.0) is ok, fetched
        assert row["overlay_state"] == ("range_rotation" if ok else "offense")
    row = ov.overlay_row(d, lab, CFG, cal, _series(rows, fetched="2026-11-20T10:00:00+08:00"), NO_IPO, pd.Series(dtype=float), live=False)
    assert row["ext_shock"] == 1.0 and row["backfilled"] is True            # 回填：不查拉取时刻，但整行标 backfilled


def test_overlay_avail_ts_dst():
    a = ov.session_avail(pd.Series(pd.to_datetime(["2026-10-30", "2026-11-02"])), "SPX", CFG)
    assert a.iloc[0].strftime("%m-%d %H:%M") == "10-31 04:30"            # 夏令时：16:00 EDT = 04:00 北京
    assert a.iloc[1].strftime("%m-%d %H:%M") == "11-03 05:30"            # 冬令时：16:00 EST = 05:00 北京
    f = ov.session_avail(pd.Series(pd.to_datetime(["2026-11-02"])), "USDCNH.FXCM", CFG)
    assert f.iloc[0].strftime("%m-%d %H:%M") == "11-03 06:30"


def test_ipo_features():
    cal = Calendar(pd.bdate_range("2026-09-01", "2026-11-30"))
    d = pd.Timestamp("2026-10-30")
    lab = _labels(cal.between("2026-09-01", "2026-10-30"))
    ipo = pd.DataFrame({"ts_code": ["A", "B", "C"], "issue_date": ["20261020", "20261029", "20260801"], "funds": [30.0, 20.0, 99.0],
                        "price": [10.0, 20.0, 5.0], "fetched_at": "2026-10-30T20:00:00+08:00"})
    r = ov.ipo_features(d, ov.cutoff_bj(pd.Timestamp("2026-11-02"), CFG), CFG, cal, ipo, pd.Series({"A": 12.0, "B": 18.0}),
                       lab["amount_yi"], live=True)
    assert r["ipo_count_20d"] == 2 and r["ipo_raise_20d_yi"] == 50.0
    assert np.isclose(r["ipo_heat"], 50.0 / (20 * 10000.0)) and r["supply_pressure"] == 0.0
    assert np.isclose(r["ipo_first_day_ret_med_20d"], 0.5 * (0.2 + -0.1)) and r["risk_appetite_low"] == 0.0


# ---------------------------------------------------------------- 安慰剂与检验
def test_block_permute_preserves_multiset_and_seed():
    x = np.repeat([0.3, 0.6, 0.8, 0.4], [7, 13, 21, 9])
    a = pl.block_permute(x, 13, np.random.default_rng(0))
    b = pl.block_permute(x, 13, np.random.default_rng(0))
    assert np.array_equal(a, b) and sorted(a) == sorted(x) and len(a) == len(x)


def test_random_shift_keeps_v3_outside_changes():
    cap3 = np.full(100, 0.8)
    cap4 = cap3.copy()
    cap4[40:50] = 0.4
    out = pl.random_shift(cap4, cap3, 5, 20, np.random.default_rng(3))
    runs = pl.change_runs(out, cap3)
    assert len(runs) == 1 and runs[0][1] - runs[0][0] == 10 and 5 <= abs(runs[0][0] - 40) <= 20


def test_g_test_gates_and_detection():
    rng = np.random.default_rng(0)
    n = 300
    r = rng.normal(0, 0.02, n)
    cap3 = np.full(n, 0.8)
    st = pd.Series(np.where((np.arange(n) // 20) % 2 == 0, "a", "b"))
    cap4 = np.where(r < 0, 0.3, 0.8)                               # 完美择时：G 远高于任何安慰剂
    small = {**CFG, "placebo": {**CFG["placebo"], "n_boot": 300}}
    res = pl.g_test(cap4, cap3, r, st, small, blocks=[13, 8])
    assert res["gate"]["passed"] and res["verdict"] == pl.DETECTED
    short = pl.g_test(cap4[:100], cap3[:100], r[:100], st[:100], small, blocks=[13])
    assert short["verdict"] == pl.NOT_YET and "G" not in short     # 门槛未到：不计算、不下结论
    few = pl.g_test(cap4, cap3, r, pd.Series(["a"] * n), small, blocks=[13])
    assert few["verdict"] == pl.NOT_YET                              # 切换 < 12
    same = cap3.copy()
    same[:10] = 0.6
    assert pl.g_test(same, cap3, r, st, small, blocks=[13])["verdict"] == pl.UNRELIABLE


@pytest.mark.timeout(300)
def test_g_test_null_rejection_rate():
    """零假设（cap 改动与收益无关）下的"检测到"比例应接近名义 5%（离线模拟 200 次为 4.5%）；这里 40 次，上限放宽到 15%。"""
    n = 300
    cap3 = np.full(n, 0.8)
    pat = (np.arange(n) // 13) % 3 == 0
    cap4 = np.where(pat, 0.4, 0.8)
    st = pd.Series(np.where(pat, "x", "y"))
    small = {**CFG, "placebo": {**CFG["placebo"], "n_boot": 200}}
    det = [pl.g_test(cap4, cap3, np.random.default_rng(100 + s).normal(0, 0.02, n), st, small, blocks=[13])["verdict"] == pl.DETECTED
           for s in range(40)]
    assert np.mean(det) <= 0.15


def test_group_diff_boot_and_hypothesis_gate():
    rng = np.random.default_rng(1)
    n = 300
    f = (rng.random(n) < 0.15).astype(float)
    y = rng.normal(0, 0.01, n) - 0.02 * f
    r = pl.group_diff_boot(y, f, 8, 2000, 0)
    assert r["theta"] > 0.015 and r["p_one_sided"] < 0.01
    small = {**CFG, "hypotheses": {**CFG["hypotheses"], "n_boot": 500, "block_sensitivity": [4, 13]}}
    out = pl.hypothesis_tests({"H_e1": (y, f), "H_p1": (y, np.zeros(n))}, small, n_days=n)
    assert out["H_e1"]["verdict"] == pl.DETECTED and out["H_p1"]["verdict"] == pl.NOT_YET
    early = pl.hypothesis_tests({"H_e1": (y[:100], f[:100])}, small, n_days=100)
    assert early["H_e1"]["verdict"] == pl.NOT_YET


def test_mde_matches_prereg():
    assert abs(pl.mde(0.02, 250) - 0.00314) < 2e-5                  # 预登记 §7：≈ 0.31 个百分点 / 日


# ---------------------------------------------------------------- 取数守护
def test_rate_limiter_at_most_12_per_minute():
    t = [0.0]
    calls = []
    lim = xd.RateLimiter(12, 60.0, clock=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s))
    for _ in range(40):
        lim.wait()
        calls.append(t[0])
        t[0] += 0.1
    calls = np.array(calls)
    assert max(((calls >= c) & (calls < c + 60)).sum() for c in calls) <= 12


def test_tls_failure_stops_and_is_never_bypassed():
    def bad(api, **kw):
        raise RuntimeError("tushare failed") from ssl.SSLCertVerificationError("certificate verify failed")
    fx = xd.Fetcher(call=bad, limiter=xd.RateLimiter(1000), clock_bj=lambda: datetime(2026, 10, 31, 8, 0, tzinfo=BJ))
    with pytest.raises(xd.TLSFailure):
        fx.call("shibor")
    src = inspect.getsource(xd)
    assert "verify=False" not in src and "CERT_NONE" not in src and "_create_unverified_context" not in src
    assert not re.search(r"print\([^)]*(TOKEN|token)", src)


def test_external_fetch_waits_until_0530_beijing(tmp_path):
    assert not xd.ext_fetch_allowed(datetime(2026, 11, 3, 5, 29, tzinfo=BJ))
    assert xd.ext_fetch_allowed(datetime(2026, 11, 3, 5, 30, tzinfo=BJ))
    fx = xd.Fetcher(call=lambda api, **kw: pd.DataFrame(), limiter=xd.RateLimiter(1000),
                   clock_bj=lambda: datetime(2026, 11, 3, 4, 0, tzinfo=BJ))
    with pytest.raises(xd.EarlyFetch):
        xd.fetch_series("index_global", "2026-11-01", "2026-11-02", CFG, fx)
    res = xd.run(["index_global", "fx_daily"], "2026-11-01", "2026-11-02", CFG, fx, root=tmp_path, log=lambda *a: None)
    assert res["status"] == "early" and res["written"] is False and xd.RC[res["status"]] == 3 and not fx.log
    assert not list(tmp_path.glob("index_global/*")) and not list(tmp_path.glob("fx_daily/*"))


# ---------------------------------------------------------------- Judge P6.2 建议的修订（2026-11-01）
def test_rate_limit_default_constant_and_margin():
    lim = xd.RateLimiter()
    assert xd.MAX_CALLS_PER_MIN == 12 and lim.max_calls == 12
    assert lim.window >= 61.0                                  # 60 秒 + 1 秒余量
    assert xd.Fetcher(call=lambda api, **kw: None).limiter.max_calls == 12


def test_retries_go_through_limiter_and_are_logged_ms():
    t = [0.0]
    waits = []

    class Lim(xd.RateLimiter):
        def wait(self):
            d = super().wait()
            waits.append(d)
            return d
    n = {"k": 0}

    def flaky(api, **kw):
        n["k"] += 1
        if n["k"] < 3:
            raise RuntimeError("read timed out")
        return pd.DataFrame({"x": [1]})
    lim = Lim(12, 61.0, clock=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s))
    fx = xd.Fetcher(call=flaky, limiter=lim, clock_bj=lambda: datetime(2026, 11, 2, 6, 0, 0, 123000, tzinfo=BJ), sleep=lambda s: None)
    df = fx.call("shibor")
    assert len(waits) == 3 and [r["attempt"] for r in fx.log] == [1, 2, 3]
    assert fx.log[0]["request_at"].endswith(".123+08:00") and "error" in fx.log[0] and fx.log[2]["rows"] == 1
    assert df["fetched_at"].iloc[0] == "2026-11-02T06:00:00.123+08:00"
    assert {"monotonic", "limiter_waited_s", "calls_in_window_before"} <= set(fx.log[0])


def test_run_all_or_nothing_and_manifest(tmp_path):
    def call(api, **kw):
        if api == "shibor":
            raise RuntimeError("bad request: no permission")
        return pd.DataFrame({"ts_code": ["000985.CSI"], "trade_date": ["20261030"], "close": [1.0]})
    fx = xd.Fetcher(call=call, limiter=xd.RateLimiter(1000), clock_bj=lambda: datetime(2026, 10, 31, 20, 0, tzinfo=BJ),
                    sleep=lambda s: None)
    res = xd.run(["index_daily", "shibor"], "2026-10-20", "2026-10-31", CFG, fx, root=tmp_path, log=lambda *a: None)
    assert res["status"] == "error" and res["written"] is False and xd.RC["error"] == 1
    assert not list(tmp_path.glob("index_daily/*.parquet"))                # 第一个序列成功了也不写：全部或全不
    man = list((tmp_path / "_runs").glob("fetch_*.json"))
    assert len(man) == 1
    j = json.loads(man[0].read_text(encoding="utf-8"))
    assert j["status"] == "error" and j["rate_limit"]["max_calls"] == 1000 and j["rate_limit"]["window_s"] == 61.0


def test_probe_writes_manifest(tmp_path):
    fx = xd.Fetcher(call=lambda api, **kw: pd.DataFrame({"ts_code": ["A"]}), limiter=xd.RateLimiter(1000),
                    clock_bj=lambda: datetime(2026, 10, 31, 8, 54, tzinfo=BJ))
    xd.probe(CFG, fx, root=tmp_path)
    ms = list((tmp_path / "_runs").glob("probe_*.json"))
    assert len(ms) == 1 and "calls" in json.loads(ms[0].read_text(encoding="utf-8"))


def test_load_series_mixed_second_and_ms_timestamps(tmp_path):
    a = pd.DataFrame({"date": ["20261030"], "on": [1.2], "fetched_at": ["2026-10-31T08:55:51+08:00"]})
    b = pd.DataFrame({"date": ["20261030"], "on": [1.3], "fetched_at": ["2026-11-02T06:00:00.123+08:00"]})
    xd.write_snapshot("shibor", a, "T1", tmp_path)
    xd.write_snapshot("shibor", b, "T2", tmp_path)
    assert xd.load_series("shibor", tmp_path)["on"].tolist() == [1.3]


def test_ew_ret_independent_of_start():
    """ew_ret_10d / 20d = 窗口内 (1 + r) 的乘积 − 1：从更晚的起点算，重叠行逐位相同。"""
    rng = np.random.default_rng(7)
    d = pd.bdate_range("2026-01-01", periods=120)
    b = pd.DataFrame({"n_up": 100, "n_down": 100, "ew_ret_1d": rng.normal(0, 0.02, len(d)), "sh_mvw_ret_1d": 0.0,
                      "sh_ew_ret_1d": 0.0}, index=d)
    full = ft.breadth_derived(b, CFG)
    tail = ft.breadth_derived(b.iloc[37:], CFG)
    for c in ("ew_ret_10d", "ew_ret_20d"):
        assert full[c].iloc[37 + 20:].equals(tail[c].iloc[20:]), c
    assert np.isclose(full["ew_ret_10d"].iloc[50], np.prod(1 + b["ew_ret_1d"].iloc[41:51]) - 1)


def test_label_files_exact_match(tmp_path):
    from quantmind.v2.regime_v4.build import label_date, label_files
    for n in ("regime_v4_2026-10-30.parquet", "regime_v4_2026-10-30.conflict-20261101T070000.parquet",
              "regime_v4_2026-10-29.tmp.parquet", "regime_v4_2026-10-29.parquet"):
        (tmp_path / n).write_bytes(b"")
    fs = label_files(CFG, tmp_path)
    assert [f.name for f in fs] == ["regime_v4_2026-10-29.parquet", "regime_v4_2026-10-30.parquet"]
    assert label_date(fs[-1]) == pd.Timestamp("2026-10-30")


def test_check_inputs_refuses_missing_index_or_stale_repo():
    from quantmind.v2.regime_v4.build import check_inputs
    d = pd.Timestamp("2026-11-03")
    m = pd.DataFrame({"csi_all_vs_ma20": [0.01], "hs300_vs_ma60": [0.01], "funding_obs_date": [pd.Timestamp("2026-11-02")]}, index=[d])
    check_inputs(d, m, CFG, repo_max=pd.Timestamp("2026-11-02"))
    with pytest.raises(RuntimeError, match="repo_daily"):
        check_inputs(d, m, CFG, repo_max=pd.Timestamp("2026-10-30"))
    with pytest.raises(RuntimeError, match="csi_all"):
        check_inputs(d, m.assign(csi_all_vs_ma20=np.nan), CFG, repo_max=pd.Timestamp("2026-11-02"))


def test_holm_family_m4_includes_g():
    rng = np.random.default_rng(1)
    n = 300
    nul = (rng.normal(0, 0.01, n), (rng.random(n) < 0.2).astype(float))
    data = {"H_e1": nul, "H_p1": nul, "H_p2": nul}
    small = {**CFG, "hypotheses": {**CFG["hypotheses"], "n_boot": 300, "block_sensitivity": [4]}}
    assert small["hypotheses"]["holm_m"] == 4
    g = {"verdict": pl.DETECTED, "placebo_pass": True, "p_family": 0.03}
    out = pl.family_tests(g, data, small, n_days=n)
    assert out["_family"]["holm_m"] == 4 and out["G"]["verdict"] == pl.NOT_DETECTED   # 0.03 > 0.05 / 4
    assert out["G"]["holm_rejected"] is False and "Holm" in out["G"]["note"]
    assert pl.family_tests({**g, "p_family": 0.001}, data, small, n_days=n)["G"]["verdict"] == pl.DETECTED
    nogate = pl.family_tests({"verdict": pl.NOT_YET}, data, small, n_days=n)
    assert nogate["G"]["verdict"] == pl.NOT_YET and nogate["_family"]["p"][0] is None
    with pytest.raises(ValueError):
        pl.family_tests(g, {"H_e1": nul}, small, n_days=n)                       # 族大小必须 = 4


def test_snapshots_append_only_and_pit_load(tmp_path):
    a = pd.DataFrame({"ts_code": ["DR001.IB"], "trade_date": ["20261030"], "weight": [1.30], "fetched_at": ["2026-10-31T06:00:00+08:00"]})
    b = a.assign(weight=[1.31], fetched_at=["2026-10-31T10:00:00+08:00"])
    xd.write_snapshot("repo_daily", a, "T1", tmp_path)
    xd.write_snapshot("repo_daily", b, "T2", tmp_path)
    with pytest.raises(FileExistsError):
        xd.write_snapshot("repo_daily", b, "T2", tmp_path)
    assert xd.load_series("repo_daily", tmp_path)["weight"].tolist() == [1.31]
    assert xd.load_series("repo_daily", tmp_path, as_of_fetch="2026-10-31 09:15")["weight"].tolist() == [1.30]


def test_v3_config_untouched():
    from quantmind.v2 import regime as v3
    assert v3.load_cfg()["rule_version"] == "regime-v3-2026-10-25"
    from quantmind.v2.regime_v4.build import out_dir
    assert out_dir(CFG) != v3.out_dir(v3.load_cfg()) and out_dir(CFG).name == "regime-v4-2026-10-31"


# ---------------------------------------------------------------- 真实数据（只读）
@pytest.mark.skipif(not HAVE_LAKE, reason="no local data lake")
def test_index_metrics_bitwise_equal_v3_formula():
    """v4 的指数特征函数对 v3 的三个指数给出与 regime-v3 正式产物逐位相同的值（同一公式、同一输入）。"""
    from quantmind.v2 import regime as v3
    try:
        _, p = v3.latest_labels()
    except FileNotFoundError:
        pytest.skip("no v3 labels")
    old = pd.read_parquet(p)
    src = ft.V4Source(start="2019-01-01", index_start="2019-01-01")
    close = ft.index_close(src, CFG, old.index[-1])
    m = ft.index_metrics(close, CFG).reindex(old.index)
    cols = [c for c in old.columns if c.startswith(("hs300_", "csi1000_", "csi2000_")) and c in m] + ["max_ret_20d"]
    assert len(cols) >= 20
    pd.testing.assert_frame_equal(m[cols], old[cols], check_exact=True, check_freq=False, check_names=False)


@pytest.mark.skipif(not HAVE_LAKE, reason="no local data lake")
@pytest.mark.timeout(600)
def test_short_window_features_pit_real_data():
    """真实数据：同一短窗口起点，算到 D 与算到 D+3 时，D 及以前的 v4 特征逐位相同（未来数据不影响 D）。"""
    cal = Calendar.load()
    end2 = cal.prev_on_or_before(pd.Timestamp("2026-10-30"))
    d = cal.shift(end2, -3)
    start = cal.shift(d, -90)
    a, _ = ft.metrics_v4(d, CFG, ft.V4Source(start=start))
    b, _ = ft.metrics_v4(end2, CFG, ft.V4Source(start=start))
    assert a.index[-1] == d
    pd.testing.assert_frame_equal(a, b.loc[:d], check_exact=True, check_freq=False)


# ---------------------------------------------------------------- Judge P6.2 复验二的变异缺口（2026-11-01）
def test_g_test_p_family_is_max_of_both_placebos():
    """p_family 必须取块置换主块长 p 与随机切换日 p 的较大者（取 min 会放宽判定）；用两者不相等的情形断言。"""
    n = 300
    cap3 = np.full(n, 0.8)
    pat = (np.arange(n) // 13) % 3 == 0
    cap4 = np.where(pat, 0.4, 0.8)
    st = pd.Series(np.where(pat, "x", "y"))
    small = {**CFG, "placebo": {**CFG["placebo"], "n_boot": 300}}
    seen_diff = False
    for s in range(20):
        r = np.random.default_rng(500 + s).normal(0, 0.02, n)
        res = pl.g_test(cap4, cap3, r, st, small, blocks=[13])
        bp, sp = res["block_placebo"][13]["p"], res["shift_placebo"]["p"]
        assert res["p_family"] == max(bp, sp)
        seen_diff |= bp != sp
    assert seen_diff                                                      # 至少有一次两个 p 不相等，min / max 可区分


def _run_day_fixture(tmp_path, monkeypatch, nan_csi=False, repo_max=None):
    from quantmind.v2.regime_v4 import build
    from quantmind.v2.regime_v4 import features as feat_mod
    days = pd.bdate_range("2025-06-02", periods=200)
    cal = Calendar(days)
    feats = _neutral(200)
    feats.index = days
    feats.index.name = "trade_date"
    feats["funding_obs_date"] = [pd.NaT] + list(days[:-1])
    for c in ("dr001", "spread_on", "spread_on_std60", "spread_no_info"):
        feats[c] = np.nan
    d = days[-1]
    prev = tmp_path / f"regime_v4_{days[-2].date()}.parquet"
    cl.classify(feats.iloc[:-1], CFG).to_parquet(prev)
    m_new = feats.copy()
    if nan_csi:
        m_new.loc[d, "csi_all_vs_ma20"] = np.nan

    class _Src:
        used: dict = {}
    monkeypatch.setattr(build, "label_files", lambda cfg, root=None: [prev])
    monkeypatch.setattr(build, "label_path", lambda cfg, x: tmp_path / f"regime_v4_{pd.Timestamp(x).date()}.parquet")
    monkeypatch.setattr(build.Calendar, "load", staticmethod(lambda *a, **k: cal))
    monkeypatch.setattr(build, "metrics_v4", lambda end, cfg, src=None: (m_new, _Src()))
    rs = pd.DataFrame({"dr001": 1.3}, index=[repo_max or days[-2]])
    monkeypatch.setattr(feat_mod, "repo_series", lambda cfg, *a, **k: rs)
    return build, d, tmp_path / f"regime_v4_{d.date()}.parquet"


def test_run_day_refuses_missing_index_close(tmp_path, monkeypatch):
    """run_day 必须在写 D 之前调用 check_inputs：D 的中证全指收盘缺失 → 报错，不写文件（去掉这次调用，测试会失败）。"""
    build, d, out = _run_day_fixture(tmp_path, monkeypatch, nan_csi=True)
    with pytest.raises(RuntimeError, match="index close for D not available"):
        build.run_day(d, log=lambda *a: None)
    assert not out.exists()


def test_run_day_refuses_stale_repo_snapshot(tmp_path, monkeypatch):
    build, d, out = _run_day_fixture(tmp_path, monkeypatch, repo_max=pd.Timestamp("2025-06-02"))
    with pytest.raises(RuntimeError, match="repo_daily snapshots end"):
        build.run_day(d, log=lambda *a: None)
    assert not out.exists()


def test_run_day_positive_control_writes(tmp_path, monkeypatch):
    """同一套合成输入、输入齐全时 run_day 正常写出 D（证明上面两条报错来自 check_inputs，而不是别的地方）。"""
    build, d, out = _run_day_fixture(tmp_path, monkeypatch)
    r = build.run_day(d, log=lambda *a: None)
    assert r["status"] == "written" and out.exists() and r["prefix_identical_days"] == 199
    man = json.loads(out.with_name(out.name.replace(".parquet", ".manifest.json")).read_text(encoding="utf-8"))
    assert man["ew_ret_formula"]["current"] == "window_product" and man["ew_ret_formula"]["first_row_new_formula"] == "2026-11-02"


# ---------------------------------------------------------------- Judge P6.2 复验三（2026-11-01）：live 叠加层先截取再去重
def test_live_overlay_uses_pre_cutoff_snapshot_when_refetched_after_cutoff(tmp_path):
    """快照 A（截止前 06:10 拉到）+ 快照 B（截止后 10:00 重拉，同主键、值不同）：补建 D' 叠加层必须用 A。
    旧写法先去重（B 顶掉 A）再按 fetched_at 过滤（B 被滤掉）→ 空行。"""
    cal = Calendar(pd.bdate_range("2026-10-01", "2026-11-30"))
    d = pd.Timestamp("2026-11-05")                                     # D' = 11-06，截止 11-06 09:15 北京
    lab = _labels(cal.between("2026-10-01", "2026-11-05"), "offense")
    a = pd.DataFrame({"ts_code": "SPX", "trade_date": ["20261104", "20261105"], "close": [100.0, 96.0],
                      "fetched_at": "2026-11-06T06:10:00.000+08:00"})
    b = a.assign(close=[100.0, 90.0], fetched_at="2026-11-06T10:00:00.000+08:00")
    xd.write_snapshot("index_global", a, "A", tmp_path)
    xd.write_snapshot("index_global", b, "B", tmp_path)
    ov_ = ov.build_overlay([d], lab, CFG, cal, live=True, ext_root=tmp_path, first_close=pd.Series(dtype=float))
    row = ov_.iloc[0]
    assert np.isclose(row["ext_spx_ret"], -0.04)                       # A 的 96 / 100 − 1，不是 B 的 −10%，也不是空
    assert row["ext_shock"] == 1.0 and row["overlay_state"] == "range_rotation"
    assert not bool(row["backfilled"])
    back = ov.build_overlay([d], lab, CFG, cal, live=False, ext_root=tmp_path, first_close=pd.Series(dtype=float))
    assert np.isclose(back.iloc[0]["ext_spx_ret"], -0.10)             # 回填（描述性）用最晚拉到的 B，并标 backfilled
    assert bool(back.iloc[0]["backfilled"]) is True
    only_b = tmp_path / "only_b"
    xd.write_snapshot("index_global", b, "B", only_b)                    # 只有截止后的拉取 → live 为空（盘前拿不到）
    assert np.isnan(ov.build_overlay([d], lab, CFG, cal, live=True, ext_root=only_b,
                                     first_close=pd.Series(dtype=float)).iloc[0]["ext_spx_ret"])
