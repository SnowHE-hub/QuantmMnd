"""V2 Beta B3：卖出 / 调仓规则库的单元测试（离线、合成数据）。每条规则覆盖：触发、不触发、恰好在阈值上、缺数据 → 数据不足.
另测卖出可执行性：T+1 当天不可卖、一字跌停卖不出。"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quantmind.line_a.sim_account import limit_price
from quantmind.v2.exits import rules as rl
from quantmind.v2.exits.config import load_config
from quantmind.v2.exits.costs import CostModel
from quantmind.v2.exits.expected import ExpectedMap
from quantmind.v2.exits.schema import (
    ADD,
    STOP,
    SWAP,
    TAKE_PROFIT,
    VETO,
    EventItem,
    RegimeInfo,
    RuleContext,
    ScoreInfo,
)
from quantmind.v2.holdings.prices import qfq

CFG = load_config()
P = CFG["rules"]
T = "600000.SH"


def raw_frame(closes, *, start="2026-03-02", vol=None, rng=0.0, highs=None, lows=None, pre=None) -> pd.DataFrame:
    idx = pd.bdate_range(start, periods=len(closes))
    c = pd.Series(np.asarray(closes, dtype=float), index=idx)
    pc = c.shift().fillna(c.iloc[0]) if pre is None else pd.Series(pre, index=idx, dtype=float)
    h = c + rng if highs is None else pd.Series(highs, index=idx, dtype=float)
    lo = c - rng if lows is None else pd.Series(lows, index=idx, dtype=float)
    v = pd.Series(1000.0 if vol is None else vol, index=idx, dtype=float)
    return pd.DataFrame({"open": c, "high": h, "low": lo, "close": c, "pre_close": pc, "vol": v / 100.0, "adj": 1.0})


def mk_ctx(raw: pd.DataFrame, *, entry=10.0, open_i=0, shares=1000.0, bought_today=0.0, htd=None, sold=0.0,
           score=None, cands=(), events=(), sources=None, regime=None, account=None, expected=None, limit_down=None,
           benchmark=None, ticker=T, board="MAIN") -> RuleContext:
    bars = qfq(raw, raw.index[-1])
    td = pd.bdate_range(raw.index[0] - pd.Timedelta(days=60), raw.index[-1] + pd.Timedelta(days=60))
    od = raw.index[open_i]
    close = float(raw["close"].iloc[-1])
    pos = {"ticker": ticker, "shares": shares, "sellable_today": shares - bought_today, "sellable_next_session": shares,
           "bought_today": bought_today, "diluted_cost": entry, "avg_cost": entry, "open_date": str(od.date()),
           "first_buy": str(od.date()), "holding_trading_days": htd, "sold_fraction_since_open": sold, "dividends_alloc": 0.0,
           "market_value": shares * close, "close": close}
    return RuleContext(ticker=ticker, as_of=raw.index[-1], position=pos, bars=bars, trading_days=td, board=board,
                       next_session=td[td.searchsorted(raw.index[-1], side="right")], is_st=False, limit_down=limit_down,
                       benchmark=benchmark, score=score, candidates=list(cands), events=list(events),
                       event_sources=sources if sources is not None else {"fina_audit": "ok", "forecast": "ok"},
                       regime=regime, account=account or {"boards": ["MAIN", "CHINEXT"], "holdings": []},
                       costs=CostModel.from_config(CFG["costs"]), slip_bp=15.0, expected=expected)


# ---------------------------------------------------------------------------- R1
def _volatile(last_close: float) -> pd.DataFrame:
    base = [10.0, 10.1, 10.0, 10.2, 10.1] * 4                  # 20 根，振幅 ±0.25 → ATR ≈ 0.5
    return raw_frame(base + [last_close], rng=0.25)


def test_r1_hard_stop_exactly_at_threshold_triggers():
    entry = 10.0
    hard = entry * (1 - P["R1_atr_stop"]["hard_stop_pct"])      # 与规则同一个式子
    r = rl.r1_atr_stop(mk_ctx(_volatile(hard), entry=entry, open_i=15), P["R1_atr_stop"])
    n = r.evidence["numbers"]
    assert n["hard_stop"] == pytest.approx(hard) and n["chandelier_stop"] < hard and n["hard_stop_atr"] < hard
    assert r.triggered and r.suggested_action == STOP and r.sell_fraction == 1.0 and r.bypass_confirmation
    assert r.price_levels["stop"] == pytest.approx(hard)
    assert r.execution is not None and r.execution["fillable_today"]


def test_r1_just_above_hard_stop_not_triggered():
    r = rl.r1_atr_stop(mk_ctx(_volatile(9.21), entry=10.0, open_i=15), P["R1_atr_stop"])
    assert r.status == "not_triggered" and r.price_levels["stop"] == pytest.approx(9.2)


def test_r1_chandelier_in_profit_takes_partial_profit():
    up = list(np.linspace(10, 13, 25)) + [13.0] * 5
    raw = raw_frame(up + [12.4], rng=0.05)
    r = rl.r1_atr_stop(mk_ctx(raw, entry=10.0, open_i=0), P["R1_atr_stop"])
    n = r.evidence["numbers"]
    assert n["chandelier_stop"] > n["hard_stop"] and n["chandelier_stop"] >= 12.4
    assert r.triggered and r.suggested_action == TAKE_PROFIT and r.sell_fraction == 0.5 and not r.bypass_confirmation


def test_r1_insufficient_bars():
    r = rl.r1_atr_stop(mk_ctx(raw_frame([10.0] * 10), entry=10.0), P["R1_atr_stop"])
    assert r.status == "insufficient_data" and r.explanation.startswith("数据不足") and not r.triggered


def test_r1_missing_entry_price():
    r = rl.r1_atr_stop(mk_ctx(_volatile(9.0), entry=None), P["R1_atr_stop"])
    assert r.status == "insufficient_data"


def test_r1_hard_stop_min_pct_slot_is_off_by_default_and_widens_low_vol_stop_when_set():
    p = P["R1_atr_stop"]
    assert p["hard_stop_min_pct"] is None                         # 默认关闭 = 现行为（启用要先经 Gamma 预登记评估）
    raw = raw_frame([10.0] * 20 + [9.7], rng=0.05)              # 低波动：2×ATR ≈ 0.2 → ATR 硬止损约 9.8（−2%）
    off = rl.r1_atr_stop(mk_ctx(raw, entry=10.0, open_i=15), p)
    assert off.triggered and off.extra["kind"] == "hard_stop" and off.evidence["numbers"]["hard_stop"] == pytest.approx(9.8, abs=0.02)
    on = rl.r1_atr_stop(mk_ctx(raw, entry=10.0, open_i=15), dict(p) | {"hard_stop_min_pct": 0.04})
    n = on.evidence["numbers"]
    assert n["hard_stop"] == pytest.approx(9.6) and n["hard_stop_min_distance_price"] == pytest.approx(9.6)
    assert on.extra.get("kind") != "hard_stop"


# ---------------------------------------------------------------------------- 执行：T+1 / 跌停
def test_t_plus_1_bought_today_not_sellable_today():
    raw = _volatile(9.0)
    ctx = mk_ctx(raw, entry=10.0, open_i=15, shares=1000, bought_today=1000)
    r = rl.r1_atr_stop(ctx, P["R1_atr_stop"])
    assert r.triggered and r.execution["sellable_today"] == 0 and not r.execution["fillable_today"]
    assert r.execution["sellable_next_session"] == 1000 and "T+1" in r.explanation


def test_one_line_limit_down_not_fillable_computed_limit():
    pre = 10.2
    dl = limit_price(pre, 0.10, False)
    base = [10.0, 10.1, 10.0, 10.2, 10.1] * 4
    raw = raw_frame(base[:-1] + [pre, dl], rng=0.25)
    raw.iloc[-1, raw.columns.get_loc("high")] = dl
    raw.iloc[-1, raw.columns.get_loc("low")] = dl
    raw.iloc[-1, raw.columns.get_loc("pre_close")] = pre
    r = rl.r1_atr_stop(mk_ctx(raw, entry=10.0, open_i=15), P["R1_atr_stop"])
    ex = r.execution
    assert r.triggered and ex["one_line_limit_down"] and ex["limit_down_close"] and not ex["fillable_today"]
    assert ex["down_limit"] == pytest.approx(dl) and ex["limit_source"].startswith("computed")
    assert "跌停" in r.explanation


def test_limit_down_close_with_exchange_limit():
    raw = _volatile(9.0)
    r = rl.r1_atr_stop(mk_ctx(raw, entry=10.0, open_i=15, limit_down=9.0), P["R1_atr_stop"])
    assert r.execution["limit_down_close"] and not r.execution["fillable_today"]


def test_no_bar_today_not_fillable():
    raw = _volatile(9.0)
    ctx = mk_ctx(raw, entry=10.0, open_i=15)
    ctx.as_of = ctx.as_of + pd.offsets.BDay(1)               # as_of 当天没有 K 线（停牌）
    ex = rl.execution(ctx)
    assert ex["no_bar_today"] and not ex["fillable_today"]


# ---------------------------------------------------------------------------- R2
def _ma_series(last: float, last_vol: float) -> pd.DataFrame:
    closes = list(np.linspace(9.0, 12.0, 41)) + [12.0] * 19 + [last]
    vols = [1000.0] * 60 + [last_vol]
    return raw_frame(closes, vol=vols, rng=0.05)


def test_r2_close_exactly_at_ma20_is_not_a_break():
    r = rl.r2_ma_break(mk_ctx(_ma_series(12.0, 5000.0), entry=9.0), P["R2_ma_break"])
    assert r.status == "not_triggered" and r.evidence["numbers"]["ma20"] == pytest.approx(12.0)


def test_r2_break_with_volume_exactly_at_ratio_triggers():
    p = P["R2_ma_break"]
    r = rl.r2_ma_break(mk_ctx(_ma_series(11.99, 1000.0 * p["volume_ratio_min"]), entry=9.0), p)
    assert r.triggered and r.extra["windows_hit"] == [20]
    assert r.suggested_action == TAKE_PROFIT and r.sell_fraction == p["actions"]["20"]["profit"]["fraction"]


def test_r2_break_without_volume_not_triggered():
    r = rl.r2_ma_break(mk_ctx(_ma_series(11.99, 1100.0), entry=9.0), P["R2_ma_break"])
    assert r.status == "not_triggered" and "未放量" in r.explanation


def test_r2_loss_side_action_is_stop():
    r = rl.r2_ma_break(mk_ctx(_ma_series(11.99, 2000.0), entry=12.5), P["R2_ma_break"])
    assert r.triggered and r.suggested_action == STOP


def test_r2_never_above_since_open_not_a_break():
    closes = list(np.linspace(14, 10, 61))
    r = rl.r2_ma_break(mk_ctx(raw_frame(closes, vol=[1000.0] * 60 + [3000.0]), entry=10.5, open_i=40), P["R2_ma_break"])
    assert r.status == "not_triggered" and "从未站上" in r.explanation


def test_r2_insufficient_bars():
    r = rl.r2_ma_break(mk_ctx(raw_frame([10.0] * 15), entry=10.0), P["R2_ma_break"])
    assert r.status == "insufficient_data"


# ---------------------------------------------------------------------------- R3 / R3b
def test_r3_giveback_exactly_at_threshold_triggers():
    p = P["R3_drawdown_tp"]
    entry, peak = 10.0, 12.0
    trig = entry * (1 + (peak / entry - 1) * (1 - p["giveback"]))
    r = rl.r3_drawdown_tp(mk_ctx(raw_frame([10.0, 11.0, peak, 11.5, trig]), entry=entry), p)
    assert r.triggered and r.suggested_action == TAKE_PROFIT and r.price_levels["trailing_take_profit"] == pytest.approx(trig)


def test_r3_just_above_trigger_not_triggered():
    r = rl.r3_drawdown_tp(mk_ctx(raw_frame([10.0, 12.0, 11.25]), entry=10.0), P["R3_drawdown_tp"])
    assert r.status == "not_triggered"


def test_r3_peak_below_activation_not_triggered():
    r = rl.r3_drawdown_tp(mk_ctx(raw_frame([10.0, 11.4, 10.2]), entry=10.0), P["R3_drawdown_tp"])
    assert r.status == "not_triggered" and "未达到" in r.explanation


def test_r3_insufficient():
    r = rl.r3_drawdown_tp(mk_ctx(raw_frame([10.0, 11.0]), entry=None), P["R3_drawdown_tp"])
    assert r.status == "insufficient_data"


def test_r3b_first_rung_exactly_at_gain():
    r = rl.r3b_tp_ladder(mk_ctx(raw_frame([10.0, 11.0, 12.0]), entry=10.0), P["R3b_tp_ladder"])
    assert r.triggered and r.sell_fraction == pytest.approx(0.25) and r.price_levels["take_profit"] == pytest.approx(12.0)


def test_r3b_rung_already_done_after_partial_sale():
    r = rl.r3b_tp_ladder(mk_ctx(raw_frame([10.0, 12.5]), entry=10.0, sold=0.25), P["R3b_tp_ladder"])
    assert r.status == "not_triggered" and r.price_levels["take_profit"] == pytest.approx(14.0)


def test_r3b_both_rungs_at_once():
    r = rl.r3b_tp_ladder(mk_ctx(raw_frame([10.0, 14.5]), entry=10.0), P["R3b_tp_ladder"])
    assert r.triggered and r.sell_fraction == pytest.approx(0.5)


def test_r3b_below_first_rung():
    r = rl.r3b_tp_ladder(mk_ctx(raw_frame([10.0, 11.9]), entry=10.0), P["R3b_tp_ladder"])
    assert r.status == "not_triggered"


# ---------------------------------------------------------------------------- R4
def _hot(last_vol: float, last=11.6) -> pd.DataFrame:
    return raw_frame([9.5] * 19 + [11.6, last], vol=[1000.0] * 20 + [last_vol])


def test_r4_volume_ratio_exactly_at_threshold_triggers():
    p = P["R4_overextension"]
    r = rl.r4_overextension(mk_ctx(_hot(1000.0 * p["volume_ratio_min"]), entry=9.0), p)
    n = r.evidence["numbers"]
    assert n["bias"] >= p["bias_min"] and abs(n["day_return"]) <= p["max_abs_ret"]
    assert r.triggered and r.suggested_action == TAKE_PROFIT and r.price_levels["sell_zone_low"] == pytest.approx(n["ma20"] * 1.15)


def test_r4_low_volume_not_triggered():
    r = rl.r4_overextension(mk_ctx(_hot(1400.0), entry=9.0), P["R4_overextension"])
    assert r.status == "not_triggered"


def test_r4_still_rising_is_not_stagnation():
    r = rl.r4_overextension(mk_ctx(_hot(3000.0, last=12.2), entry=9.0), P["R4_overextension"])
    assert r.status == "not_triggered"


def test_r4_insufficient():
    r = rl.r4_overextension(mk_ctx(raw_frame([10.0] * 10), entry=9.0), P["R4_overextension"])
    assert r.status == "insufficient_data"


# ---------------------------------------------------------------------------- R5
def _bench(raw, ret):
    idx = raw.index
    return pd.Series(np.linspace(1000, 1000 * (1 + ret), len(idx)), index=idx)


def test_r5_exactly_n_days_not_triggered_n_plus_one_triggered():
    p = P["R5_time_stop"]
    raw = raw_frame([10.0, 10.1, 10.3])
    b = _bench(raw, 0.05)
    n = p["max_holding_td"]
    assert rl.r5_time_stop(mk_ctx(raw, entry=10.0, htd=n, benchmark=b), p).status == "not_triggered"
    r = rl.r5_time_stop(mk_ctx(raw, entry=10.0, htd=n + 1, benchmark=b), p)
    assert r.triggered and r.suggested_action == TAKE_PROFIT and r.evidence["numbers"]["benchmark_return"] == pytest.approx(0.05)


def test_r5_reached_target_not_triggered():
    raw = raw_frame([10.0, 10.6])
    r = rl.r5_time_stop(mk_ctx(raw, entry=10.0, htd=60, benchmark=_bench(raw, 0.10)), P["R5_time_stop"])
    assert r.status == "not_triggered"


def test_r5_loss_and_lagging_benchmark_is_stop():
    raw = raw_frame([10.0, 9.5])
    r = rl.r5_time_stop(mk_ctx(raw, entry=10.0, htd=60, benchmark=_bench(raw, 0.0)), P["R5_time_stop"])
    assert r.triggered and r.suggested_action == STOP


def test_r5_missing_benchmark_insufficient():
    raw = raw_frame([10.0, 9.5])
    r = rl.r5_time_stop(mk_ctx(raw, entry=10.0, htd=60, benchmark=None), P["R5_time_stop"])
    assert r.status == "insufficient_data"


def test_r5_missing_holding_days_insufficient():
    r = rl.r5_time_stop(mk_ctx(raw_frame([10.0, 9.5]), entry=10.0, htd=None), P["R5_time_stop"])
    assert r.status == "insufficient_data"


# ---------------------------------------------------------------------------- R6
def _ev(kind, date, source="x", **attrs):
    return EventItem(T, date, source, kind, f"{source}:{kind}:{date}", f"{kind} {attrs}", attrs)


def test_r6_nonstandard_audit_vetoes():
    raw = raw_frame([10.0] * 30)
    d = str(raw.index[-3].date())
    r = rl.r6_event_veto(mk_ctx(raw, open_i=5, events=[_ev("audit", d, "fina_audit", audit_result="保留意见")]),
                        P["R6_event_veto"])
    assert r.triggered and r.suggested_action == VETO and r.severity == "critical" and r.bypass_confirmation
    assert r.evidence["evidence_ids"] == [f"fina_audit:audit:{d}"]


def test_r6_negative_forecast_reduces():
    raw = raw_frame([10.0] * 30)
    r = rl.r6_event_veto(mk_ctx(raw, entry=11.0, open_i=5, events=[_ev("forecast", str(raw.index[-1].date()), type="预减")]),
                        P["R6_event_veto"])
    assert r.triggered and r.suggested_action == STOP and r.sell_fraction == P["R6_event_veto"]["moderate_sell_fraction"]


def test_r6_events_before_open_or_after_as_of_ignored():
    raw = raw_frame([10.0] * 30)
    before_open = str(raw.index[3].date())
    future = str((raw.index[-1] + pd.Timedelta(days=1)).date())
    r = rl.r6_event_veto(mk_ctx(raw, open_i=10, events=[_ev("audit", before_open, audit_result="否定意见"),
                                                       _ev("audit", future, audit_result="否定意见")]), P["R6_event_veto"])
    assert r.status == "not_triggered"


def test_r6_unlock_counts_even_if_announced_before_open():
    raw = raw_frame([10.0] * 30)
    e = _ev("unlock", str(raw.index[2].date()), "share_float", float_ratio_sum=P["R6_event_veto"]["unlock_min_pct"])
    r = rl.r6_event_veto(mk_ctx(raw, open_i=10, events=[e]), P["R6_event_veto"])
    assert r.triggered and r.severity == "medium"
    assert f"（{raw.index[2].date()} 公告）" in r.explanation              # 解禁写成将来的事，公告日放括号里


def test_r6_brain_caution_is_info_only():
    raw = raw_frame([10.0] * 30)
    r = rl.r6_event_veto(mk_ctx(raw, open_i=5, events=[_ev("brain", str(raw.index[-1].date()), "brain", action="caution")]),
                        P["R6_event_veto"])
    assert r.status == "not_triggered" and r.severity == "info"


def test_r6_lifted_st_is_not_negative():
    raw = raw_frame([10.0] * 30)
    e = _ev("cninfo", str(raw.index[-1].date()), "cninfo", event_type="st_change", stage="lifted")
    assert rl.r6_event_veto(mk_ctx(raw, open_i=5, events=[e]), P["R6_event_veto"]).status == "not_triggered"


def test_r6_all_sources_missing_is_insufficient_and_partial_noted():
    raw = raw_frame([10.0] * 30)
    r = rl.r6_event_veto(mk_ctx(raw, sources={"fina_audit": "missing: x"}), P["R6_event_veto"])
    assert r.status == "insufficient_data"
    r = rl.r6_event_veto(mk_ctx(raw, sources={"fina_audit": "ok", "bypass": "missing: 窗口内没有每日运行"}), P["R6_event_veto"])
    assert r.status == "not_triggered" and "bypass" in r.explanation


# ---------------------------------------------------------------------------- R7
def _emap(as_of, diff=0.03, n=30, noise=0.004):
    rng = np.random.default_rng(0)
    days = pd.bdate_range("2023-01-02", periods=n, freq="20B")
    rows = []
    for d in days:
        e = rng.normal(0, noise)
        for b in range(10):
            rows.append({"as_of": d, "exit_date": d + pd.Timedelta(days=28), "bin": b, "mean_excess": (b - 4.5) / 9 * diff + e})
    meta = {"key": "test", "params": {"horizon_td": 20}}
    return ExpectedMap(pd.DataFrame(rows), meta, as_of, z=1.645, min_dates=12, n_bins=10)


def _swap_ctx(shares=10000.0, hold_pct=30.0, cand_pct=95.0, cand_bb=1, regime="neutral", emap=True, close=10.0):
    raw = raw_frame([close] * 30)
    h = ScoreInfo(T, hold_pct, vol_bucket=1, beta_bucket=1, evidence_ids=["f3:test"])
    c = ScoreInfo("000001.SZ", cand_pct, vol_bucket=1, beta_bucket=cand_bb, board="MAIN", name="候选", close=20.0, slip_bp=5.0)
    return mk_ctx(raw, entry=close, shares=shares, score=h, cands=[c], regime=RegimeInfo(regime, "test", True),
                  expected=_emap(raw.index[-1]) if emap else None)


def test_r7_swap_when_net_gain_lower_bound_clears_hurdle():
    p = P["R7_alpha_swap"]
    r = rl.r7_alpha_swap(_swap_ctx(), p)
    s = r.extra["swap"]
    est = s["expected"]
    V, B = s["market_value"], s["buy"]["gross"]
    manual = B * est["diff_lower"] - (V - B) * max(est["e_hold"], 0) - s["sell"]["cost"] - s["buy"]["cost"]
    assert s["net_gain_lower"] == pytest.approx(manual)
    assert s["sell"]["stamp"] == pytest.approx(V * 0.0005) and s["sell"]["commission"] == pytest.approx(max(V * 2.5e-4, 5))
    assert s["buy"]["shares"] % 100 == 0 and s["leftover_cash"] >= 0
    assert r.triggered and r.suggested_action == SWAP and s["net_gain_lower"] >= s["hurdle"]


def test_r7_small_position_fails_hurdle_after_costs():
    r = rl.r7_alpha_swap(_swap_ctx(shares=100.0), P["R7_alpha_swap"])
    assert r.status == "not_triggered" and r.extra["swap"]["net_gain_lower"] < r.extra["swap"]["hurdle"]


def test_r7_without_expected_map_never_swaps():
    r = rl.r7_alpha_swap(_swap_ctx(emap=False), P["R7_alpha_swap"])
    assert r.status == "insufficient_data" and not r.triggered and "不建议换股" in r.explanation


def test_r7_hold_pct_exactly_at_max_not_considered_and_gap_boundary():
    p = P["R7_alpha_swap"]
    assert rl.r7_alpha_swap(_swap_ctx(hold_pct=p["hold_pct_max"]), p).status == "not_triggered"
    r = rl.r7_alpha_swap(_swap_ctx(hold_pct=30.0, cand_pct=30.0 + p["min_rank_gap"]), p)
    assert r.evidence["numbers"]["n_candidates_matched"] == 1


def test_r7_risk_bucket_mismatch_and_regime_exception():
    p = P["R7_alpha_swap"]
    r = rl.r7_alpha_swap(_swap_ctx(cand_bb=0), p)
    assert r.status == "not_triggered" and r.evidence["numbers"]["n_candidates_matched"] == 0
    r = rl.r7_alpha_swap(_swap_ctx(cand_bb=0, regime="defensive"), p)
    assert r.evidence["numbers"]["n_candidates_matched"] == 1


def test_r7_no_score_insufficient():
    ctx = _swap_ctx()
    ctx.score = None
    assert rl.r7_alpha_swap(ctx, P["R7_alpha_swap"]).status == "insufficient_data"


# ---------------------------------------------------------------------------- R8
def _acct(capital):
    return {"capital": capital, "boards": ["MAIN"], "holdings": [
        {"ticker": T, "market_value": 40000.0, "beta": 1.8, "beta_bucket": 2},
        {"ticker": "000001.SZ", "market_value": 40000.0, "beta": 0.6, "beta_bucket": 0}]}


def test_r8_defensive_cuts_high_beta_first():
    p = P["R8_regime_derisk"]
    raw = raw_frame([10.0] * 5)
    r = rl.r8_regime_derisk(mk_ctx(raw, entry=9.0, regime=RegimeInfo("defensive", "t", True), account=_acct(100000.0)), p)
    excess = 80000 - 100000 * p["target_exposure"]["defensive"]
    assert r.triggered and r.sell_fraction == pytest.approx(excess / 40000) and r.suggested_action == TAKE_PROFIT
    low = mk_ctx(raw, entry=9.0, regime=RegimeInfo("defensive", "t", True), account=_acct(100000.0), ticker="000001.SZ")
    assert rl.r8_regime_derisk(low, p).status == "not_triggered"


def test_r8_exposure_exactly_at_target_not_triggered():
    p = P["R8_regime_derisk"]
    cap = 80000 / p["target_exposure"]["defensive"]
    r = rl.r8_regime_derisk(mk_ctx(raw_frame([10.0] * 5), regime=RegimeInfo("defensive", "t", True), account=_acct(cap)), p)
    assert r.status == "not_triggered"


def test_r8_no_capital_uses_default_fraction_for_high_beta():
    p = P["R8_regime_derisk"]
    r = rl.r8_regime_derisk(mk_ctx(raw_frame([10.0] * 5), regime=RegimeInfo("crisis", "t", True), account=_acct(None)), p)
    assert r.triggered and r.sell_fraction == pytest.approx(p["default_sell_fraction"]["crisis"]) and r.severity == "high"


def test_r8_neutral_and_unknown():
    p = P["R8_regime_derisk"]
    raw = raw_frame([10.0] * 5)
    assert rl.r8_regime_derisk(mk_ctx(raw, regime=RegimeInfo("neutral", "t", True), account=_acct(1e5)), p).status == "not_triggered"
    assert rl.r8_regime_derisk(mk_ctx(raw, regime=None), p).status == "insufficient_data"


# ---------------------------------------------------------------------------- R9
def _reclaim(last_vol):
    closes = [10.0] * 20 + [9.5] * 5 + [10.3]
    return raw_frame(closes, vol=[1000.0] * 25 + [last_vol])


def test_r9_reclaim_with_volume_exactly_at_ratio_adds():
    p = P["R9_weak_to_strong"]
    ctx = mk_ctx(_reclaim(1000.0 * p["volume_ratio_min"]), entry=10.0, score=ScoreInfo(T, 80.0),
                 regime=RegimeInfo("neutral", "t", True))
    r = rl.r9_weak_to_strong(ctx, p)
    assert r.triggered and r.suggested_action == ADD and r.price_levels["stop"] == pytest.approx(r.evidence["numbers"]["ma20"])


def test_r9_blocked_in_defensive_regime_and_low_score():
    p = P["R9_weak_to_strong"]
    r = rl.r9_weak_to_strong(mk_ctx(_reclaim(3000.0), entry=10.0, score=ScoreInfo(T, 80.0),
                                   regime=RegimeInfo("defensive", "t", True)), p)
    assert r.status == "not_triggered" and "态势允许" in r.explanation
    r = rl.r9_weak_to_strong(mk_ctx(_reclaim(3000.0), entry=10.0, score=ScoreInfo(T, 50.0),
                                   regime=RegimeInfo("neutral", "t", True)), p)
    assert r.status == "not_triggered" and "评分靠前" in r.explanation


def test_r9_missing_score_insufficient():
    r = rl.r9_weak_to_strong(mk_ctx(_reclaim(3000.0), regime=RegimeInfo("neutral", "t", True)), P["R9_weak_to_strong"])
    assert r.status == "insufficient_data"


# ---------------------------------------------------------------------------- 通用
def test_every_rule_has_config_and_disabled_rule_is_reported():
    assert set(rl.RULES) == set(P)
    p = dict(P["R4_overextension"]) | {"enabled": False}
    r = rl.run_rule("R4_overextension", mk_ctx(_hot(3000.0), entry=9.0), p)
    assert r.status == "disabled" and not r.triggered


def test_rules_are_pure_no_mutation_of_context():
    ctx = _swap_ctx()
    before = (ctx.bars.copy(), dict(ctx.position))
    for rid, fn in rl.RULES.items():
        fn(ctx, P[rid])
    pd.testing.assert_frame_equal(ctx.bars, before[0])
    assert ctx.position == before[1]


def test_atr_wilder_matches_hand_computation():
    raw = raw_frame([10, 11, 10.5, 12, 11.5], rng=0.5)
    b = qfq(raw, raw.index[-1])
    a = rl.atr(b, 3, "wilder")
    tr = [1.0, max(1.0, abs(11.5 - 10), abs(10.5 - 10)), max(1.0, abs(11 - 11), abs(10 - 11)),
          max(1.0, abs(12.5 - 10.5), abs(11.5 - 10.5)), max(1.0, abs(12 - 12), abs(11 - 12))]
    v = np.mean(tr[:3])
    v = (v * 2 + tr[3]) / 3
    v = (v * 2 + tr[4]) / 3
    assert a.iloc[-1] == pytest.approx(v)
