"""赛马模拟器（quantmind/v2/arena/engine.py）：
1. 等价性（必须）：不加退出、风格 = ENS、T-052 主配置参数时，逐日总资产、现金、持仓数、基准与 T-052 存档一致
   （总资产最大绝对差 < 0.01 元），成交逐笔一致；数据用矩阵同样的加载方式（240 日历史、三个打分源、风格特征）；数据不在就跳过；
2. 退出规则（合成价格路径）：触发后次日开盘成交、跌停卖不出第二天接着卖、停牌第二天接着卖、参与率分两天卖完、T+1、冷却、
   ATR 与独立计算一致、时间止损、信号衰减（只在两次调仓之间）、止盈阶梯（按股数 1/3、跳空和分两天成交都不变、不足一手终止、
   没卖完时遇到调仓先撤再按目标决定）、浮盈回撤、补位（不补冷却中、没开权限的板块）、冷却边界 ±1 天、成本不含费用、
   退出单滑点档位；调仓已经在清仓的持仓不再记成退出；退出卖单照常付佣金 / 印花税；
3. 合成数据上 X0 + ENS 与原 AccountSimulator 完全相同；每次运行的 ledger 会计核对通过。
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quantmind.line_a.sim_account import AccountSimulator, Market, SimConfig, _Pos
from quantmind.v2.arena.data import ArenaData
from quantmind.v2.arena.engine import ArenaSimulator, _XState, audit
from quantmind.v2.arena.exits import (
    AtrTrail,
    ExitPolicy,
    ExitView,
    Giveback,
    HardStop,
    SignalDecay,
    TakeProfit,
    TimeStop,
)
from quantmind.v2.arena.styles import STYLES

DAYS = pd.bdate_range("2026-06-01", periods=40)


def _px(rows: dict[str, dict]) -> pd.DataFrame:
    """rows：{ticker: {"close": 价格或列表, "override": {第几天: {列: 值}}, "vol": 手}}；默认 open = close、高低 ±1%。"""
    out = []
    for t, spec in rows.items():
        closes = spec.get("close", 10.0)
        closes = closes if isinstance(closes, list) else [closes] * len(DAYS)
        for i, d in enumerate(DAYS):
            c = closes[i]
            pre = closes[i - 1] if i else c
            r = {"ts_code": t, "trade_date": d, "open": c, "high": c * 1.01, "low": c * 0.99, "close": c,
                 "pre_close": pre, "vol": spec.get("vol", 1e5), "amount": c * spec.get("vol", 1e5) * 100 / 1000,
                 "adj_factor": 1.0}
            r.update(spec.get("override", {}).get(i, {}))
            out.append(r)
    return pd.DataFrame(out)


def _scores(names, day_idx=(0,), vals=None):
    rows = []
    for i in day_idx:
        for k, t in enumerate(names):
            v = (vals or {}).get((i, t), float(len(names) - k))
            rows.append({"as_of": DAYS[i], "ticker": t, "score": v})
    return pd.DataFrame(rows)


def _cfg(**kw):
    base = {"aum": 1e5, "top_n": 1, "rebalance_step": 100, "universe_size": None, "buffer_mult": None,
            "participation": None, "min_recent_bar_td": 1}
    return SimConfig(**(base | kw))


def _sim(px, sc, policy, cfg=None, style="ENS", end=None, **kw):
    data = ArenaData(Market(px, DAYS[0], DAYS[-1]), {"ENS20": sc} | kw.pop("extra_scores", {}), **kw)
    return ArenaSimulator(data, cfg or _cfg(), style=STYLES[style], exit_policy=policy, start=DAYS[0],
                          end=end or DAYS[-1])


def _path(base=10.0, moves=()):
    """从 base 起，moves[i] = 第 i 天相对前一天的涨跌幅。"""
    c = [base]
    for i in range(1, len(DAYS)):
        c.append(round(c[-1] * (1 + (moves[i] if i < len(moves) else 0.0)), 2))
    return c


STOP = ExitPolicy("T_HS", "test hard stop", (HardStop(0.12),))


def test_hard_stop_sells_next_open_with_frictions():
    c = _path(10.0, [0, 0, -0.04, -0.04, -0.03, -0.03, 0, 0])   # 第 5 天收盘 8.60（−14%）首次 ≤ −12%
    c[6] = 8.6
    px = _px({"600001.SH": {"close": c, "override": {6: {"open": 8.55}}}})
    sim = _sim(px, _scores(["600001.SH"]), STOP)
    r = sim.run()
    tr = r["trade_log"]
    buy = tr[tr["side"] == "buy"].iloc[0]
    assert buy["date"] == DAYS[1] and buy["price"] == 10.0
    first_hit = next(i for i in range(len(c)) if c[i] / 10.0 - 1 <= -0.12)
    ex = r["exits"].iloc[0]
    assert ex["signal_date"] == DAYS[first_hit] and ex["rule"] == "hard_stop"
    sell = tr[tr["side"] == "sell"].iloc[0]
    assert sell["date"] == DAYS[first_hit + 1] and sell["price"] == pytest.approx(px.loc[
        (px["ts_code"] == "600001.SH") & (px["trade_date"] == DAYS[first_hit + 1]), "open"].iloc[0])
    assert sell["tag"] == "exit:hard_stop" and sell["shares"] == buy["shares"]
    assert sell["stamp"] == pytest.approx(sell["gross"] * 5e-4) and sell["commission"] >= 5.0
    assert not (tr[tr["side"] == "sell"]["date"] <= DAYS[first_hit]).any()           # 收盘信号，当天不卖
    led = audit(sim, r, {"account": "t"})
    assert led["meta"]["checks"]["passed"]


def test_limit_down_blocks_exit_then_retries():
    c = _path(10.0, [0, 0, -0.05, -0.05, -0.04])                 # 第 4 天收盘 8.66（−13.4%）
    k = next(i for i in range(len(c)) if c[i] / 10.0 - 1 <= -0.12)
    lim = round(c[k] * 0.9, 2)
    c[k + 1] = lim
    c[k + 2] = lim
    ov = {k + 1: {"open": lim, "high": lim, "low": lim, "close": lim}}          # 一字跌停：卖不出
    px = _px({"600001.SH": {"close": c, "override": ov}})
    sim = _sim(px, _scores(["600001.SH"]), STOP)
    r = sim.run()
    rej = r["rejects"]
    assert ((rej["date"] == DAYS[k + 1]) & (rej["reason"] == "limit_down_locked")).any()
    sell = r["trade_log"][r["trade_log"]["side"] == "sell"].iloc[0]
    assert sell["date"] == DAYS[k + 2] and sell["tag"] == "exit:hard_stop"
    ex = r["exits"].iloc[0]
    assert ex["n_blocked"] == 1 and ex["status"] == "filled"


def test_t_plus_1_exit_signal_on_buy_day():
    # 创业板 20% 涨跌幅：买入当天开盘 10、收盘 8.6（−14%）→ 当天收盘就触发，但只能第二天卖
    c = [10.0] + [8.6] * (len(DAYS) - 1)
    px = _px({"300001.SZ": {"close": c, "override": {1: {"open": 10.0, "high": 10.1, "low": 8.55, "pre_close": 10.0}}}})
    sim = _sim(px, _scores(["300001.SZ"]), STOP)
    r = sim.run()
    tr = r["trade_log"]
    assert tr[tr["side"] == "buy"]["date"].iloc[0] == DAYS[1]
    assert r["exits"]["signal_date"].iloc[0] == DAYS[1]
    assert tr[tr["side"] == "sell"]["date"].iloc[0] == DAYS[2]
    # 直接构造：持仓的最后一次买入就是今天，退出卖单当天被 T+1 拦下，第二天成交
    sim2 = _sim(px, _scores(["300001.SZ"]), STOP)
    sim2.pos["300001.SZ"] = _Pos(100.0, DAYS[3], DAYS[3])
    sim2._x["300001.SZ"] = _XState(u=100.0, cost=1000.0, peak=10.0)
    sig = HardStop(0.12).check(ExitView(8.6, 10.0, 10.0, 0, np.nan, None, 1, frozenset()))
    sim2._place_exit(DAYS[3], 3, "300001.SZ", sig)
    sim2._execute(DAYS[3])
    assert sim2.pos["300001.SZ"].shares == 100 and sim2.rejects[-1]["reason"] == "t_plus_1_blocked"
    sim2._execute(DAYS[4])
    assert "300001.SZ" not in sim2.pos


def test_cooldown_blocks_rebuy():
    # 每 2 个交易日一个决策日、每个决策日都调仓（买单到下一决策日失效）；A 永远排第一。
    # A 跌破止损 → 退出，信号日起 3 个交易日内的调仓不买 A，之后的第一个决策日买回；冷却期间第二名顶上
    c = _path(10.0, [0, 0, -0.05, -0.05, -0.04])
    px = _px({"600001.SH": {"close": c}, "600002.SH": {"close": 10.0}})
    grid = list(range(0, len(DAYS), 2))
    sc = _scores(["600001.SH", "600002.SH"], day_idx=grid)
    pol = ExitPolicy("T_CD", "cooldown", (HardStop(0.12),), cooldown_td=3)
    sim = _sim(px, sc, pol, cfg=_cfg(rebalance_step=1))
    r = sim.run()
    ex = r["exits"].iloc[0]
    i_sig = list(DAYS).index(ex["signal_date"])
    tr = r["trade_log"]
    rebuys = tr[(tr["ticker"] == "600001.SH") & (tr["side"] == "buy") & (tr["date"] > ex["signal_date"])]
    assert len(rebuys)
    assert (rebuys["decided"] > DAYS[i_sig + 3]).all()
    assert rebuys["decided"].min() == DAYS[min(g for g in grid if g > i_sig + 3)]
    b_buys = tr[(tr["ticker"] == "600002.SH") & (tr["side"] == "buy")]
    assert len(b_buys) and (b_buys["decided"] > ex["signal_date"]).all()


def test_atr_trailing_matches_independent_calc():
    up = [0] + [0.02] * 14 + [-0.025] * 25
    c = _path(10.0, up)
    px = _px({"600001.SH": {"close": c}})
    pol = ExitPolicy("T_ATR", "atr", (AtrTrail(3.0, 14),))
    sim = _sim(px, _scores(["600001.SH"]), pol)
    r = sim.run()
    # 独立计算：TR = max(高, 昨收) − min(低, 昨收)，14 日均值（≥ 9 个）；高点 = 买入价与之后收盘的最高
    p = px.set_index("trade_date")
    cp = p["close"].shift(1)
    tr_ = np.maximum(p["high"], cp.fillna(p["high"])) - np.minimum(p["low"], cp.fillna(p["low"]))
    atr = tr_.rolling(14, min_periods=9).mean()
    entry_i = 1
    peak = p["open"].iloc[entry_i]
    hit = None
    for i in range(entry_i, len(DAYS)):
        peak = max(peak, p["close"].iloc[i])
        if np.isfinite(atr.iloc[i]) and p["close"].iloc[i] < peak - 3 * atr.iloc[i]:
            hit = i
            break
    assert hit is not None
    ex = r["exits"].iloc[0]
    assert ex["signal_date"] == DAYS[hit] and ex["rule"] == "atr_trail"
    sell = r["trade_log"][r["trade_log"]["side"] == "sell"].iloc[0]
    assert sell["date"] == DAYS[hit + 1]


def test_time_stop():
    c = [10.0, 10.0] + [9.9] * (len(DAYS) - 2)
    px = _px({"600001.SH": {"close": c}})
    pol = ExitPolicy("T_TS", "time", (TimeStop(5, 0.0),))
    r = _sim(px, _scores(["600001.SH"]), pol).run()
    ex = r["exits"].iloc[0]
    assert ex["signal_date"] == DAYS[1 + 5] and ex["rule"] == "time_stop"     # 第 1 天买入，满 5 个交易日
    assert r["trade_log"][r["trade_log"]["side"] == "sell"]["date"].iloc[0] == DAYS[7]


def test_signal_decay_between_rebalances():
    names = ["600001.SH", "600002.SH", "600003.SH", "600004.SH"]
    px = _px({t: {"close": 10.0} for t in names})
    vals = {(i, "600001.SH"): (0.5 if i >= 3 else 10.0) for i in range(len(DAYS))}     # 第 3 天起 A 掉到最后
    sc = _scores(names, day_idx=range(len(DAYS)), vals=vals)
    pol = ExitPolicy("T_SD", "decay", (SignalDecay(2.0),))
    r = _sim(px, sc, pol, cfg=_cfg(rebalance_step=100)).run()
    ex = r["exits"].iloc[0]
    assert ex["signal_date"] == DAYS[3] and ex["rule"] == "signal_decay"
    assert r["trade_log"][r["trade_log"]["side"] == "sell"]["date"].iloc[0] == DAYS[4]


def test_take_profit_ladder_partial_and_once():
    c = _path(10.0, [0, 0, 0.05, 0.05, 0.05, 0.05, 0, 0, 0, 0])       # 第 4 天 12.15（+21.5%）
    px = _px({"600001.SH": {"close": c}})
    pol = ExitPolicy("T_TP", "tp", (TakeProfit(((0.20, 1 / 3), (0.40, 1 / 3))),))
    sim = _sim(px, _scores(["600001.SH"]), pol, cfg=_cfg(aum=1e4))
    r = sim.run()
    tr = r["trade_log"]
    buy = tr[tr["side"] == "buy"].iloc[0]
    sells = tr[tr["side"] == "sell"]
    assert len(sells) == 1 and sells["tag"].iloc[0] == "exit:take_profit"
    assert sells["shares"].iloc[0] == np.floor(buy["shares"] / 3 / 100) * 100
    assert sim.pos["600001.SH"].shares == buy["shares"] - sells["shares"].iloc[0]
    assert len(r["exits"]) == 1 and not r["exits"]["full"].iloc[0]


def test_giveback():
    c = _path(10.0, [0, 0, 0.05, 0.05, 0.05, 0.05, -0.04, -0.04, -0.04, 0])
    px = _px({"600001.SH": {"close": c}})
    pol = ExitPolicy("T_GB", "gb", (Giveback(0.15, 0.10),))
    r = _sim(px, _scores(["600001.SH"]), pol).run()
    peak = max(c[1:6])
    hit = next(i for i in range(6, len(c)) if c[i] <= peak * 0.9)
    assert r["exits"]["signal_date"].iloc[0] == DAYS[hit]


def test_refill_after_exit():
    names = ["600001.SH", "600002.SH", "600003.SH"]
    c = _path(10.0, [0, 0, -0.05, -0.05, -0.04])
    px = _px({"600001.SH": {"close": c}, "600002.SH": {"close": 10.0}, "600003.SH": {"close": 10.0}})
    sc = _scores(names, day_idx=(0,))
    pol = ExitPolicy("T_RF", "refill", (HardStop(0.12),), refill=True, cooldown_td=5)
    sim = _sim(px, sc, pol, cfg=_cfg(top_n=2, aum=1e5))
    r = sim.run()
    tr = r["trade_log"]
    sell = tr[(tr["side"] == "sell") & (tr["ticker"] == "600001.SH")].iloc[0]
    rf = tr[tr["tag"] == "refill"]
    assert len(rf) == 1 and rf["ticker"].iloc[0] == "600003.SH"
    assert rf["decided"].iloc[0] == sell["date"]                           # 卖出成交当天收盘下补位单
    assert rf["date"].iloc[0] == DAYS[list(DAYS).index(sell["date"]) + 1]
    assert audit(sim, r, {"account": "t"})["meta"]["checks"]["passed"]
    # 不补位：空位留现金
    pol2 = ExitPolicy("T_NR", "cash", (HardStop(0.12),), cooldown_td=5)
    r2 = _sim(px, sc, pol2, cfg=_cfg(top_n=2, aum=1e5)).run()
    assert not (r2["trade_log"]["ticker"] == "600003.SH").any()


def test_rebalance_sale_is_not_labelled_as_exit():
    # A 第 4 天收盘跌破 −12%，但第 4 天正好调仓、A 跌出目标（已挂清仓卖单）：卖出算调仓，不记退出、不加冷却
    a = [10.0, 10.0, 10.0, 9.3, 8.6] + [8.6] * (len(DAYS) - 5)
    px = _px({"600001.SH": {"close": a}, "600002.SH": {"close": 10.0}})
    sc = _scores(["600001.SH", "600002.SH"], day_idx=(0, 4), vals={(4, "600001.SH"): 0.5})
    pol = ExitPolicy("T_HS10", "stop + cooldown", (HardStop(0.12),), cooldown_td=10)
    sim = _sim(px, sc, pol, cfg=_cfg(rebalance_step=1))
    r = sim.run()
    assert len(r["exits"]) == 0 and "600001.SH" not in sim._cool
    sell = r["trade_log"][(r["trade_log"]["side"] == "sell")].iloc[0]
    assert sell["ticker"] == "600001.SH" and sell["date"] == DAYS[5] and sell["tag"] == "rebalance"
    # 对照：第 4 天不调仓，同一路径就会触发退出
    r2 = _sim(px, _scores(["600001.SH", "600002.SH"], day_idx=(0,)), pol).run()
    assert len(r2["exits"]) == 1 and r2["exits"]["signal_date"].iloc[0] == DAYS[4]


def test_signal_decay_only_between_rebalances():
    names = ["600001.SH", "600002.SH", "600003.SH", "600004.SH"]
    px = _px({t: {"close": 10.0} for t in names})
    pol = ExitPolicy("T_SD2", "decay", (SignalDecay(2.0),))
    cfg = _cfg(rebalance_step=3)                                   # 每天都是决策网格日，第 0、3、6… 天调仓
    # A 在调仓日（第 3 天）掉到最后：调仓卖出，不是退出
    vals = {(i, "600001.SH"): (0.5 if i >= 3 else 10.0) for i in range(len(DAYS))}
    r = _sim(px, _scores(names, day_idx=range(len(DAYS)), vals=vals), pol, cfg=cfg).run()
    assert len(r["exits"]) == 0
    s = r["trade_log"][r["trade_log"]["ticker"] == "600001.SH"]
    assert (s[s["side"] == "sell"]["tag"] == "rebalance").all() and s[s["side"] == "sell"]["date"].iloc[0] == DAYS[4]
    # A 在两次调仓之间（第 4 天）掉到最后：信号衰减退出，第 5 天开盘卖
    vals = {(i, "600001.SH"): (0.5 if i >= 4 else 10.0) for i in range(len(DAYS))}
    r = _sim(px, _scores(names, day_idx=range(len(DAYS)), vals=vals), pol, cfg=cfg).run()
    ex = r["exits"].iloc[0]
    assert ex["signal_date"] == DAYS[4] and ex["rule"] == "signal_decay"
    sell = r["trade_log"][(r["trade_log"]["ticker"] == "600001.SH") & (r["trade_log"]["side"] == "sell")].iloc[0]
    assert sell["date"] == DAYS[5] and sell["tag"] == "exit:signal_decay"


def _stop_path():
    c = _path(10.0, [0, 0, -0.04, -0.04, -0.03, -0.03, 0, 0])          # 第 5 天收盘 8.67（−13.3%）首次 ≤ −12%
    return c, next(i for i in range(len(c)) if c[i] / 10.0 - 1 <= -0.12)


def test_exit_sell_split_by_participation_cap():
    c, k = _stop_path()
    px = _px({"600001.SH": {"close": c, "override": {k + 1: {"vol": 1000.0}}}})    # 第 k+1 天只成交 10 万股 → 上限 5000 股
    sim = _sim(px, _scores(["600001.SH"]), STOP, cfg=_cfg(participation=0.05))
    r = sim.run()
    tr = r["trade_log"]
    buy = tr[tr["side"] == "buy"].iloc[0]
    sells = tr[tr["side"] == "sell"]
    assert list(sells["date"]) == [DAYS[k + 1], DAYS[k + 2]] and sells["shares"].iloc[0] == 5000
    assert sells["shares"].sum() == buy["shares"] and (sells["tag"] == "exit:hard_stop").all()
    ex = r["exits"].iloc[0]
    assert ex["status"] == "filled" and ex["first_fill"] == DAYS[k + 1] and ex["last_fill"] == DAYS[k + 2]
    assert audit(sim, r, {"account": "t"})["meta"]["checks"]["passed"]


def test_exit_suspended_next_day_then_sells():
    c, k = _stop_path()
    c[k + 1] = c[k]
    px = _px({"600001.SH": {"close": c}, "600002.SH": {"close": 10.0}})                # 第二只只为让交易日留在日历里
    px = px[~((px["ts_code"] == "600001.SH") & (px["trade_date"] == DAYS[k + 1]))]      # 第 k+1 天停牌（没有行情）
    r = _sim(px, _scores(["600001.SH", "600002.SH"]), STOP).run()
    assert ((r["rejects"]["date"] == DAYS[k + 1]) & (r["rejects"]["reason"] == "suspended_no_bar")).any()
    sell = r["trade_log"][r["trade_log"]["side"] == "sell"].iloc[0]
    assert sell["date"] == DAYS[k + 2] and sell["tag"] == "exit:hard_stop"
    assert r["exits"]["n_blocked"].iloc[0] == 1


def test_take_profit_below_one_lot_is_dropped():
    c = _path(10.0, [0, 0, 0.05, 0.05, 0.05, 0.05, 0, 0, 0, 0])
    px = _px({"600001.SH": {"close": c}})
    pol = ExitPolicy("T_TP2", "tp", (TakeProfit(((0.20, 1 / 3),)),))
    sim = _sim(px, _scores(["600001.SH"]), pol, cfg=_cfg(aum=2500.0))                 # 只买得起 200 股：1/3 不足一手
    r = sim.run()
    assert r["trade_log"][r["trade_log"]["side"] == "buy"]["shares"].iloc[0] == 200
    assert not (r["trade_log"]["side"] == "sell").any()
    assert (r["rejects"]["reason"] == "below_one_lot").sum() == 1
    assert r["exits"]["status"].iloc[0] == "dropped_below_one_lot"


def test_refill_skips_cooldown_and_unpermitted_board():
    c = _path(10.0, [0, 0, -0.05, -0.05, -0.04])
    names = ["600001.SH", "600002.SH", "688001.SH", "600003.SH"]                     # 688 = 科创板，10 万档没开权限
    px = _px({"600001.SH": {"close": c}} | {t: {"close": 10.0} for t in names[1:]})
    pol = ExitPolicy("T_RF2", "refill", (HardStop(0.12),), refill=True, cooldown_td=5)
    cfg = _cfg(top_n=2, boards=frozenset({"MAIN", "CHINEXT"}))
    r = _sim(px, _scores(names), pol, cfg=cfg).run()
    rf = r["trade_log"][r["trade_log"]["tag"] == "refill"]
    assert list(rf["ticker"]) == ["600003.SH"]
    assert not (r["trade_log"]["ticker"] == "688001.SH").any()


def _tp_path(move=0.05):
    c = _path(10.0, [0, 0, move, move, move, move] + [0] * (len(DAYS) - 6))
    return c, next(i for i in range(len(c)) if c[i] / 10.0 - 1 >= 0.20)


TP1 = ExitPolicy("T_TP3", "tp", (TakeProfit(((0.20, 1 / 3),)),))


def test_take_profit_sells_one_third_of_shares_even_after_gap():
    # Judge P3.1 阻塞 2：按股数（登记"卖当前股数的 1/3"），不是按信号日市值换算——次日跳空高开 5% 时仍卖 3300 股
    c, k = _tp_path()
    gap = round(c[k] * 1.05, 2)
    px = _px({"600001.SH": {"close": c, "override": {k + 1: {"open": gap, "high": round(gap * 1.01, 2)}}}})
    r = _sim(px, _scores(["600001.SH"]), TP1).run()
    tr = r["trade_log"]
    buy = tr[tr["side"] == "buy"]["shares"].iloc[0]
    sell = tr[tr["side"] == "sell"].iloc[0]
    assert buy == 9900 and sell["date"] == DAYS[k + 1] and sell["price"] == gap
    assert sell["shares"] == 3300                                                  # 市值口径会是 ⌊9900 / 3 / 1.05⌋ → 3100
    ex = r["exits"].iloc[0]
    assert ex["target_shares"] == 3300 and ex["status"] == "filled"


def test_take_profit_split_by_participation_keeps_share_target():
    c, k = _tp_path()
    px = _px({"600001.SH": {"close": c, "override": {k + 1: {"vol": 100.0}}}})       # 第 k+1 天上限 500 股
    sim = _sim(px, _scores(["600001.SH"]), TP1, cfg=_cfg(participation=0.05))
    r = sim.run()
    sells = r["trade_log"][r["trade_log"]["side"] == "sell"]
    assert list(sells["date"]) == [DAYS[k + 1], DAYS[k + 2]] and list(sells["shares"]) == [500, 2800]
    assert (sells["tag"] == "exit:take_profit").all() and r["exits"]["status"].iloc[0] == "filled"
    assert sim.pos["600001.SH"].shares == 9900 - 3300
    assert audit(sim, r, {"account": "t"})["meta"]["checks"]["passed"]


def test_pending_take_profit_does_not_block_rebalance_liquidation():
    # Judge P3.1 阻塞 1（case F）：止盈单被参与率拦下一部分，当天收盘调仓、这只股票跌出目标 → 次日必须清仓
    c = _path(10.0, [0, 0, 0.07, 0.07, 0.07] + [0] * (len(DAYS) - 5))               # 第 4 天收盘 +22.5% → 止盈信号
    assert c[4] / 10 - 1 >= 0.20 > c[3] / 10 - 1
    a, b = "600001.SH", "600002.SH"
    px = _px({a: {"close": c, "override": {5: {"vol": 400.0}}}, b: {"close": 10.0}})  # 第 5 天上限 2000 股
    sc = _scores([a, b], day_idx=(0, 5), vals={(5, a): 0.5})                         # 第 5 天调仓：b 排第一
    cfg = _cfg(rebalance_step=1, participation=0.05)
    sim = _sim(px, sc, TP1, cfg=cfg)
    r = sim.run()
    s = r["trade_log"][(r["trade_log"]["ticker"] == a) & (r["trade_log"]["side"] == "sell")]
    assert list(s["date"]) == [DAYS[5], DAYS[6]] and list(s["shares"]) == [2000, 7900]
    assert list(s["tag"]) == ["exit:take_profit", "rebalance"]
    assert a not in sim.pos and r["exits"]["status"].iloc[0] == "partial_then_rebalanced"
    assert audit(sim, r, {"account": "t"})["meta"]["checks"]["passed"]
    ctrl = _sim(px, sc, ExitPolicy("T_X0", "none"), cfg=cfg)                       # 对照：没有止盈，调仓次日清仓
    ctrl.run()
    assert a not in ctrl.pos


@pytest.mark.parametrize("cooldown,first_rebuy", [(1, 6), (2, 8), (3, 8), (4, 10)])
def test_cooldown_boundary(cooldown, first_rebuy):
    # 冷却 = 决策日序号 ≤ 信号日序号 + cooldown 都不买回；2 日一格的网格能分辨 ±1 天（Judge P3.1 S1）
    c, names = _path(10.0, [0, 0, -0.05, -0.05, -0.04]), ["600001.SH", "600002.SH"]
    px = _px({names[0]: {"close": c}, names[1]: {"close": 10.0}})
    sc = _scores(names, day_idx=range(0, len(DAYS), 2))
    pol = ExitPolicy("T_CDB", "cooldown", (HardStop(0.12),), cooldown_td=cooldown)
    r = _sim(px, sc, pol, cfg=_cfg(rebalance_step=1)).run()
    assert r["exits"]["signal_date"].iloc[0] == DAYS[4]
    tr = r["trade_log"]
    rebuy = tr[(tr["ticker"] == names[0]) & (tr["side"] == "buy") & (tr["decided"] > DAYS[4])]
    assert rebuy["decided"].min() == DAYS[first_rebuy]


def test_exit_cost_basis_excludes_fees():
    c, k = _stop_path()
    r = _sim(_px({"600001.SH": {"close": c}}), _scores(["600001.SH"]), STOP).run()
    buy = r["trade_log"][r["trade_log"]["side"] == "buy"].iloc[0]
    assert buy["commission"] + buy["slippage"] > 0
    assert json.loads(r["exits"]["detail"].iloc[0])["entry"] == buy["price"] == 10.0      # 复权平均买入价，不含费用


def test_exit_order_slippage_tier_uses_rebalance_cross_section():
    # 4 只持仓；600001 的 Amihud 在"持仓 ∪ 最近一次调仓目标"里排第 2（分位 0.5）→ 中盘档 15 bp（不是默认的 30 bp，也不是 5 bp）
    names = ["600001.SH", "600002.SH", "600003.SH", "600004.SH"]
    c, k = _stop_path()
    px = _px({names[0]: {"close": c}} | {t: {"close": 10.0} for t in names[1:]})
    level = {names[0]: 2.0, names[1]: 1.0, names[2]: 3.0, names[3]: 4.0}
    idx = pd.MultiIndex.from_product([DAYS, names], names=["as_of", "ticker"])
    ami = pd.DataFrame({"amihud_illiquidity": [level[t] for _, t in idx]}, index=idx)
    r = _sim(px, _scores(names), STOP, cfg=_cfg(top_n=4), amihud=ami).run()
    sell = r["trade_log"][(r["trade_log"]["side"] == "sell") & (r["trade_log"]["ticker"] == names[0])].iloc[0]
    assert sell["tag"] == "exit:hard_stop"
    assert sell["slippage"] == pytest.approx(sell["gross"] * 15 / 1e4)


def test_exec_opts_robustness_hooks():
    # V2-G2 改动 5.8 的执行稳健性钩子：缺省关闭；滑点倍数、退出卖单延迟、前一日成交量限额各自按定义生效
    c, k = _stop_path()
    px = _px({"600001.SH": {"close": c, "override": {k + 1: {"vol": 1e6}, k: {"vol": 1000.0}}}})
    data = ArenaData(Market(px, DAYS[0], DAYS[-1]), {"ENS20": _scores(["600001.SH"])})

    def mk(**o):
        return ArenaSimulator(data, _cfg(participation=0.05), style=STYLES["ENS"], exit_policy=STOP, start=DAYS[0],
                              end=DAYS[-1], exec_opts=o).run()["trade_log"]
    base = mk()
    s0 = base[base["side"] == "sell"]
    assert list(s0["date"]) == [DAYS[k + 1]] and s0["shares"].iloc[0] == 9900          # 当天全天量 1 亿股，不受限
    sl = mk(slip_mult=2.0)
    assert sl[sl["side"] == "buy"]["slippage"].iloc[0] == pytest.approx(2 * base[base["side"] == "buy"]["slippage"].iloc[0])
    dl = mk(exit_sell_delay=1)
    assert list(dl[dl["side"] == "sell"]["date"]) == [DAYS[k + 2]]                    # 退出卖单晚 1 个交易日
    pv = mk(prev_day_volume=True)
    s = pv[pv["side"] == "sell"]
    assert s["date"].iloc[0] == DAYS[k + 1] and s["shares"].iloc[0] == 5000            # 前一日只有 10 万股 → 5% = 5000 股
    assert s["shares"].sum() == 9900
    with pytest.raises(ValueError):
        ArenaSimulator(data, _cfg(), style=STYLES["ENS"], exit_policy=STOP, start=DAYS[0], end=DAYS[-1],
                       exec_opts={"bogus": 1})


def test_none_equals_account_simulator_on_synthetic():
    rng = np.random.default_rng(1)
    names = [f"6000{k:02d}.SH" for k in range(8)]
    rows = {t: {"close": list(np.round(10 * np.cumprod(1 + rng.normal(0, 0.02, len(DAYS))), 2))} for t in names}
    px = _px(rows)
    sc = pd.DataFrame([{"as_of": DAYS[i], "ticker": t, "score": float(rng.normal())}
                       for i in range(0, len(DAYS), 5) for t in names])
    cfg = _cfg(top_n=3, rebalance_step=2, buffer_mult=2.0, aum=1e5, participation=0.05)
    a = AccountSimulator(sc, px, cfg, start=DAYS[0], end=DAYS[-1]).run()
    b = _sim(px, sc, ExitPolicy("X0", "none"), cfg=cfg).run()
    assert np.array_equal(a["nav"]["equity"].to_numpy(), b["nav"]["equity"].to_numpy())
    assert len(a["trades"]) == len(b["trades"])


# ------------------------------------------------------------------ 等价性：与 T-052 主配置逐日一致
T052 = Path("/home/lenovo/projects/quantmind/data/line_a_v2/t052_sim/runs")
PANEL = Path("/home/lenovo/projects/quantmind/data/raw/alpha_prices_panel_v6_20261023.parquet")
PRIMARY = [("W6", 100_000, 10, "main+chinext"), ("W6", 1_000_000, 30, "all"), ("W6", 10_000_000, 100, "all"),
           ("W3", 100_000, 10, "main+chinext"), ("W3", 1_000_000, 30, "all"), ("W3", 10_000_000, 100, "all")]


def _t052_key(w, aum, n, boards):
    return f"{w}_ENS20_n{n}_s4_b2.0_open_{aum:d}_{boards}"


@pytest.fixture(scope="module")
def t052_data():
    if not (PANEL.exists() and all((T052 / _t052_key(*p) / "nav.parquet").exists() for p in PRIMARY)):
        pytest.skip("T-052 data not available")
    from quantmind.v2.arena.data import SOURCES, fwd_root_covering, load
    from quantmind.v2.arena.engine import t052_windows
    w = t052_windows()
    start = min(s for s, _ in w.values())
    end = max(e for _, e in w.values())
    # 滑点用的 Amihud 月度面板在前瞻根目录里，生产会轮换（20261023 已被清掉）：先用 T-052 原来的目录，不在就用日期 ≥ end 的
    # 最近一份；都没有就 skip。换目录不放宽判定：下面仍要求与 T-052 存档逐日一致（总资产差 < 0.01 元、成交逐笔一致）。
    fwd = fwd_root_covering(start, end)
    if fwd is None:
        pytest.skip(f"no fwd_root under /home/lenovo/qm_fwd_root has all Amihud months for {start.date()}..{end.date()} "
                    "(T-052 used 20261023/main, rotated away by production)")
    # 与矩阵相同的加载方式（Market 往前多留 240 天、三个打分源、风格特征），而不是 T-052 的精简构建：证明矩阵用的数据路径也能复现
    return load(start, end, sources=SOURCES, features=True, fwd_root=fwd)


@pytest.mark.timeout(1200)
@pytest.mark.parametrize("w,aum,n,boards", PRIMARY)
def test_t052_equivalence(t052_data, w, aum, n, boards):
    from quantmind.v2.arena.engine import run_config
    from quantmind.v2.arena.matrix import ArenaConfig
    out = run_config(ArenaConfig(w, "ENS", "X0", aum, n, 4, 0, boards), t052_data)
    nav = out["result"]["nav"]
    d = T052 / _t052_key(w, aum, n, boards)
    ref = pd.read_parquet(d / "nav.parquet")
    ref.index = pd.to_datetime(ref.index)
    assert list(nav.index) == list(ref.index)
    diff = float((nav["equity"] - ref["equity"]).abs().max())
    print(f"{w} {aum} n{n}: days={len(nav)} equity_max_abs_diff={diff:.6f} end={nav['equity'].iloc[-1]:.2f} "
          f"ref_end={ref['equity'].iloc[-1]:.2f}")
    assert diff < 0.01
    assert float((nav["cash"] - ref["cash"]).abs().max()) < 0.01
    assert (nav["n_pos"].to_numpy() == ref["n_pos"].to_numpy()).all()
    assert np.allclose(nav["bench_pool_ew"].to_numpy(), ref["bench_pool_ew"].to_numpy(), rtol=0, atol=1e-12)
    # 成交逐笔一致（日期、股票、方向、股数、价格），费用合计一致
    tr = out["result"]["trade_log"].reset_index(drop=True)
    rt = pd.read_parquet(d / "trades.parquet").reset_index(drop=True)
    assert len(tr) == len(rt)
    for c in ("ticker", "side"):
        assert (tr[c].to_numpy() == rt[c].to_numpy()).all()
    assert (pd.to_datetime(tr["date"]).to_numpy() == pd.to_datetime(rt["date"]).to_numpy()).all()
    assert np.array_equal(tr["shares"].to_numpy(dtype=float), rt["shares"].to_numpy(dtype=float))
    assert np.array_equal(tr["price"].to_numpy(dtype=float), rt["price"].to_numpy(dtype=float))
    assert abs(float(tr["cost"].sum()) - float(rt["cost"].sum())) < 0.01
    assert (tr["tag"].isin(["rebalance", "writeoff"])).all() and len(out["result"]["exits"]) == 0
    assert out["checks"]["passed"], out["checks"]
