"""quantmind.v2.exits.rules — 卖出 / 调仓规则库（Beta，V2 P2.2）.

每条规则是纯函数 `rule(ctx, p) -> RuleResult`：只读 RuleContext（schema.py），参数 p 来自 configs/v2/exits.yaml 的
rules.<规则编号>；不读文件、不访问网络、不调用任何模型。通用约定：
- 价格是按 as_of 复权因子前复权的日线（as_of 当天 = 未复权价），价位可以直接和当天报价比较；
- 建仓参考价 entry = 摊薄成本（含买入费用、扣掉归属现金红利），浮盈 gain = 收盘 / entry − 1；
- 边界：价位类"收盘 ≤ 止损价 / ≥ 止盈价"等于也触发；比例类"达到阈值"（≥）触发；均线破位是严格低于均线（等于均线不算跌破）；
  持有时间是"超过 N 个交易日"（> N）；
- 缺数据不猜：status = insufficient_data，说明以"数据不足"开头，不触发；
- 卖出类结果附 execution：as_of 当天可卖股数（T+1）、下一交易日可卖股数、最近一根 K 线是否停牌 / 收盘封跌停 / 一字跌停。
规则：R1 ATR 吊灯移动止损 + 硬止损；R2 均线破位（可要求放量）；R3 高点回撤止盈；R3b 分批止盈阶梯；R4 乖离过高 + 放量滞涨；
R5 时间止损；R6 事件否决；R7 Alpha 衰减换股（扣双边成本后的预期净增益下界）；R8 态势降仓；R9 弱转强加仓。
阈值全是启发式研究臂，没有经过前瞻验证（docs/v2/holdings_exits.md）。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from quantmind.line_a.sim_account import limit_pct, limit_price
from quantmind.v2.exits.schema import (
    ADD,
    LEVEL_KEYS,
    STOP,
    SWAP,
    TAKE_PROFIT,
    VETO,
    RuleContext,
    RuleResult,
)

TOL = 1e-9
STATE_CN = {"profit": "浮盈", "loss": "浮亏"}


# ---------------------------------------------------------------------------- 工具
def _levels(**kw) -> dict:
    return dict.fromkeys(LEVEL_KEYS) | {k: (None if v is None else float(v)) for k, v in kw.items()}


def _r(rule_id: str, name: str, status: str, p: dict, explanation: str, *, numbers=None, ids=None, **kw) -> RuleResult:
    return RuleResult(rule_id, name, status, explanation=explanation, params=dict(p),
                      evidence={"numbers": dict(numbers or {}), "evidence_ids": list(ids or [])}, **kw)


def _insufficient(rule_id: str, name: str, p: dict, why: str, numbers=None) -> RuleResult:
    return _r(rule_id, name, "insufficient_data", p, f"数据不足：{why}", numbers=numbers)


def le(a: float, b: float) -> bool:
    return a <= b + TOL * max(1.0, abs(b))


def ge(a: float, b: float) -> bool:
    return a >= b - TOL * max(1.0, abs(b))


def atr(bars: pd.DataFrame, n: int, method: str = "wilder") -> pd.Series:
    """平均真实波幅：TR = max(高 − 低, |高 − 昨收|, |低 − 昨收|)；wilder = RMA（α = 1/n），sma = 简单平均。"""
    pc = bars["close"].shift()
    tr = pd.concat([bars["high"] - bars["low"], (bars["high"] - pc).abs(), (bars["low"] - pc).abs()], axis=1).max(axis=1)
    tr.iloc[0] = bars["high"].iloc[0] - bars["low"].iloc[0]
    if method == "sma":
        return tr.rolling(n, min_periods=n).mean()
    out = pd.Series(np.nan, index=tr.index)
    if len(tr) < n:
        return out
    v = float(tr.iloc[:n].mean())
    out.iloc[n - 1] = v
    for i in range(n, len(tr)):
        v = (v * (n - 1) + float(tr.iloc[i])) / n
        out.iloc[i] = v
    return out


def vol_ratio(bars: pd.DataFrame, i: int, n: int) -> float | None:
    """第 i 根的成交量 ÷ 它之前 n 根的平均成交量（前复权股数口径）；不够 n 根或有缺失返回 None。"""
    if i < n or i >= len(bars):
        return None
    prev = bars["vol"].iloc[i - n: i]
    v = bars["vol"].iloc[i]
    if prev.isna().any() or v != v or prev.mean() <= 0:
        return None
    return float(v / prev.mean())


def gain_state(ctx: RuleContext) -> tuple[float | None, str | None]:
    e = ctx.entry_price
    if e is None or ctx.bars.empty:
        return None, None
    g = float(ctx.bars["close"].iloc[-1]) / e - 1
    return g, ("profit" if g >= 0 else "loss")


def execution(ctx: RuleContext) -> dict:
    """卖出可执行性：T+1、停牌（as_of 没有 K 线）、收盘封跌停 / 一字跌停。只描述 as_of 当天与下一交易日，不预测。"""
    pos, b = ctx.position, ctx.bars
    out = {"sellable_today": float(pos.get("sellable_today") or 0.0),
           "sellable_next_session": float(pos.get("sellable_next_session") or pos.get("shares") or 0.0),
           "next_session": None if ctx.next_session is None else str(ctx.next_session.date()),
           "last_bar": None, "no_bar_today": True, "limit_down_close": False, "one_line_limit_down": False,
           "down_limit": None, "limit_source": ctx.limit_source, "fillable_today": False, "notes": []}
    if b.empty:
        out["notes"].append("没有行情，无法判断能否成交")
        return out
    last = b.index[-1]
    out["last_bar"] = str(last.date())
    out["no_bar_today"] = bool(last < ctx.as_of)
    dl = ctx.limit_down
    if dl is None and "raw_pre_close" in b and b["raw_pre_close"].iloc[-1] == b["raw_pre_close"].iloc[-1]:
        dl = limit_price(float(b["raw_pre_close"].iloc[-1]), limit_pct(ctx.ticker, last, bool(ctx.is_st)), False)
        out["limit_source"] = "computed:sim_account.limit_price" + ("" if ctx.is_st is not None else "（ST 状态未知，按非 ST）")
    out["down_limit"] = dl
    if dl is not None and not out["no_bar_today"]:
        c, h, lo = (float(b[k].iloc[-1]) for k in ("raw_close", "raw_high", "raw_low"))
        out["limit_down_close"] = bool(c <= dl + 1e-9)
        out["one_line_limit_down"] = bool(h <= dl + 1e-9 and lo <= dl + 1e-9)
    if out["sellable_today"] <= 0:
        out["notes"].append(f"T+1：今天买入的 {pos.get('bought_today', 0):g} 股今天不可卖，"
                            f"最早 {out['next_session'] or '下一交易日'} 可卖")
    if out["no_bar_today"]:
        out["notes"].append(f"{ctx.as_of.date()} 没有 K 线（停牌或行情未更新），当天无法卖出")
    if out["one_line_limit_down"]:
        out["notes"].append("一字跌停（全天封在跌停价），当天卖单无法成交；下一交易日若继续跌停仍可能卖不出")
    elif out["limit_down_close"]:
        out["notes"].append("收盘封跌停，按收盘价挂卖单无法成交；下一交易日若继续跌停仍可能卖不出")
    out["fillable_today"] = bool(out["sellable_today"] > 0 and not out["no_bar_today"] and not out["one_line_limit_down"]
                                 and not out["limit_down_close"])
    return out


def _sell(res: RuleResult, ctx: RuleContext) -> RuleResult:
    if res.triggered:
        res.execution = execution(ctx)
        if res.execution["notes"]:
            res.explanation += "（执行提示：" + "；".join(res.execution["notes"]) + "）"
    return res


def _act(p: dict, state: str, key: str = "actions") -> dict:
    a = p[key][state]
    return {"suggested_action": a["action"], "sell_fraction": float(a["fraction"]), "severity": a["severity"]}


def _since_open(ctx: RuleContext) -> pd.DataFrame:
    od = ctx.entry_date
    return ctx.bars if od is None else ctx.bars[ctx.bars.index >= od]


# ---------------------------------------------------------------------------- R1
def r1_atr_stop(ctx: RuleContext, p: dict) -> RuleResult:
    rid, nm = "R1_atr_stop", "ATR 吊灯移动止损 + 硬止损"
    b, n = ctx.bars, int(p["atr_window"])
    entry, od = ctx.entry_price, ctx.entry_date
    if entry is None or od is None:
        return _insufficient(rid, nm, p, "没有建仓参考价或建仓日")
    if len(b) < n + 1:
        return _insufficient(rid, nm, p, f"日线只有 {len(b)} 根，ATR({n}) 至少要 {n + 1} 根")
    a = atr(b, n, p["atr_method"])
    a_now = float(a.iloc[-1])
    since = _since_open(ctx)
    if since.empty or a_now != a_now:
        return _insufficient(rid, nm, p, "建仓以来没有日线")
    close = float(b["close"].iloc[-1])
    peak, peak_d = float(since["close"].max()), since["close"].idxmax()
    chand = peak - float(p["chandelier_k"]) * a_now
    a_entry = a[a.index <= od].dropna()
    hard_atr = entry - float(p["hard_stop_atr_m"]) * float(a_entry.iloc[-1]) if len(a_entry) else None
    hard_pct = entry * (1 - float(p["hard_stop_pct"]))
    cands = [x for x in (hard_atr, hard_pct) if x is not None]
    hard = max(cands) if p["hard_stop_combine"] == "tighter" else min(cands)
    mp = p.get("hard_stop_min_pct")                    # 硬止损离参考价的最小距离（默认 None = 关闭，现行为）
    cap = entry * (1 - float(mp)) if mp is not None else None
    if cap is not None and hard > cap:
        hard = cap
    stop = max(chand, hard)
    g, state = gain_state(ctx)
    nums = {"close": close, "entry": entry, "gain": g, "atr": a_now, "atr_at_entry": float(a_entry.iloc[-1]) if len(a_entry) else None,
            "peak_close_since_open": peak, "peak_date": str(peak_d.date()), "chandelier_stop": chand,
            "hard_stop_atr": hard_atr, "hard_stop_pct": hard_pct, "hard_stop_min_distance_price": cap, "hard_stop": hard,
            "effective_stop": stop}
    note = "" if hard_atr is not None else "（建仓日之前的日线不足以算建仓时 ATR，硬止损只用百分比）"
    lv = _levels(stop=stop)
    if le(close, hard):
        return _sell(_r(rid, nm, "triggered", p, f"收盘 {close:.2f} ≤ 硬止损价 {hard:.2f}（建仓参考价 {entry:.2f}，"
                        f"浮盈 {g:+.1%}）{note}", numbers=nums, suggested_action=STOP, sell_fraction=1.0, severity="high",
                        price_levels=lv, bypass_confirmation=True, extra={"kind": "hard_stop"}), ctx)
    if le(close, chand):
        a_ = _act(p, state, "chandelier_actions")
        return _sell(_r(rid, nm, "triggered", p, f"收盘 {close:.2f} ≤ 吊灯止损价 {chand:.2f}（建仓以来最高收盘 {peak:.2f} − "
                        f"{p['chandelier_k']} × ATR {a_now:.2f}），当前{STATE_CN[state]} {g:+.1%}{note}", numbers=nums,
                        price_levels=lv, extra={"kind": "chandelier"}, **a_), ctx)
    return _r(rid, nm, "not_triggered", p, f"收盘 {close:.2f} 高于有效止损价 {stop:.2f}（吊灯 {chand:.2f}、硬止损 {hard:.2f}），"
              f"距离 {close / stop - 1:+.1%}{note}", numbers=nums, price_levels=lv)


# ---------------------------------------------------------------------------- R2
def r2_ma_break(ctx: RuleContext, p: dict) -> RuleResult:
    rid, nm = "R2_ma_break", "均线破位"
    b = ctx.bars
    c = b["close"]
    k = int(p["confirm_days"])
    hits, nums, lv, missing = [], {}, {}, []
    for w in sorted(int(x) for x in p["windows"]):
        if len(b) < w + k:
            missing.append(f"MA{w} 需要至少 {w + k} 根日线，只有 {len(b)} 根")
            continue
        ma = c.rolling(w, min_periods=w).mean()
        below = (c < ma) & ma.notna()
        streak = 0
        for v in below.iloc[::-1]:
            if not v:
                break
            streak += 1
        lv[f"ma{w}"] = float(ma.iloc[-1])
        nums[f"ma{w}"] = float(ma.iloc[-1])
        nums[f"days_below_ma{w}"] = streak
        if streak < k:
            continue
        start = len(b) - streak
        od = ctx.entry_date
        if p.get("mode", "break_since_open") == "break_since_open":
            before = b.index[:start]
            ok = [i for i, d in enumerate(before) if (od is None or d >= od) and ma.iloc[i] == ma.iloc[i] and c.iloc[i] >= ma.iloc[i]]
            if not ok:
                nums[f"ma{w}_note"] = f"MA{w}：建仓以来收盘从未站上均线，不算破位（由硬止损 / 时间止损处理）"
                continue
        brk = b.index[start]
        nums[f"ma{w}_break_date"] = str(brk.date())
        if p["volume_confirm"]:
            vr = vol_ratio(b, start, int(p["volume_window"]))
            nums[f"ma{w}_break_volume_ratio"] = vr
            if vr is None:
                missing.append(f"MA{w} 破位日 {brk.date()} 之前不足 {p['volume_window']} 天成交量，无法做放量确认")
                continue
            if not ge(vr, float(p["volume_ratio_min"])):
                nums[f"ma{w}_note"] = f"MA{w}：跌破但未放量（量比 {vr:.2f} < {p['volume_ratio_min']}）"
                continue
        hits.append(w)
    g, state = gain_state(ctx)
    nums["gain"] = g
    levels = _levels(stop=lv.get(f"ma{min(hits)}") if hits else None) | lv
    if not hits:
        if missing and not lv:
            return _insufficient(rid, nm, p, "；".join(missing), nums)
        why = "；".join(v for k_, v in nums.items() if k_.endswith("_note")) or "收盘没有连续跌破均线"
        return _r(rid, nm, "not_triggered", p, why + ("（" + "；".join(missing) + "）" if missing else ""), numbers=nums,
                  price_levels=levels)
    w = max(hits)                                     # 长均线破位更严重
    a = p["actions"][str(w)]
    act = a[state]
    return _sell(_r(rid, nm, "triggered", p, f"收盘 {float(c.iloc[-1]):.2f} 连续 {nums[f'days_below_ma{w}']} 天低于 MA{w} "
                    f"{nums[f'ma{w}']:.2f}（{nums[f'ma{w}_break_date']} 跌破"
                    + (f"，量比 {nums[f'ma{w}_break_volume_ratio']:.2f}" if p["volume_confirm"] else "") +
                    f"），当前{STATE_CN[state]} {g:+.1%}", numbers=nums, price_levels=levels, suggested_action=act["action"],
                    sell_fraction=float(act["fraction"]), severity=a["severity"], extra={"windows_hit": hits}), ctx)


# ---------------------------------------------------------------------------- R3 / R3b
def r3_drawdown_tp(ctx: RuleContext, p: dict) -> RuleResult:
    rid, nm = "R3_drawdown_tp", "高点回撤止盈"
    entry = ctx.entry_price
    since = _since_open(ctx)
    if entry is None or since.empty:
        return _insufficient(rid, nm, p, "没有建仓参考价或建仓以来没有日线")
    close = float(ctx.bars["close"].iloc[-1])
    peak = float(since["close"].max())
    pg, cg = peak / entry - 1, close / entry - 1
    nums = {"entry": entry, "close": close, "peak_close_since_open": peak, "peak_gain": pg, "gain": cg}
    if not ge(pg, float(p["min_peak_gain"])):
        return _r(rid, nm, "not_triggered", p, f"建仓以来最高浮盈 {pg:+.1%} 未达到启用门槛 {p['min_peak_gain']:.0%}", numbers=nums)
    gb = (pg - cg) / pg
    trig = entry * (1 + pg * (1 - float(p["giveback"])))
    nums |= {"giveback_ratio": gb, "trigger_price": trig}
    lv = _levels() | {"trailing_take_profit": trig}
    if ge(gb, float(p["giveback"])):
        return _sell(_r(rid, nm, "triggered", p, f"最高浮盈 {pg:+.1%} 已回吐 {gb:.0%}（≥ {p['giveback']:.0%}），当前浮盈 {cg:+.1%}；"
                        f"回撤止盈价 {trig:.2f}", numbers=nums, price_levels=lv, suggested_action=TAKE_PROFIT,
                        sell_fraction=float(p["sell_fraction"]), severity="medium"), ctx)
    return _r(rid, nm, "not_triggered", p, f"最高浮盈 {pg:+.1%}，回吐 {gb:.0%} < {p['giveback']:.0%}；跌到 {trig:.2f} 触发",
              numbers=nums, price_levels=lv)


def r3b_tp_ladder(ctx: RuleContext, p: dict) -> RuleResult:
    """阶梯：浮盈达到第 i 档且该档没执行过就卖出该档比例。某档"已执行"= 建仓以来已卖出比例（相对建仓以来最大股数）
    ≥ 前 i 档累计比例 − 本档比例的一半（给整手取整留余量）。"""
    rid, nm = "R3b_tp_ladder", "分批止盈阶梯"
    entry = ctx.entry_price
    if entry is None or ctx.bars.empty:
        return _insufficient(rid, nm, p, "没有建仓参考价")
    close = float(ctx.bars["close"].iloc[-1])
    g = close / entry - 1
    sold = float(ctx.position.get("sold_fraction_since_open") or 0.0)
    rungs, cum = [], 0.0
    for r in p["ladder"]:
        cum += float(r["fraction"])
        rungs.append({"gain": float(r["gain"]), "fraction": float(r["fraction"]), "cum": cum,
                      "done": sold >= cum - float(r["fraction"]) / 2, "price": entry * (1 + float(r["gain"]))})
    nums = {"entry": entry, "close": close, "gain": g, "sold_fraction_since_open": sold, "rungs": rungs}
    pend = [r for r in rungs if not r["done"]]
    nxt = pend[0]["price"] if pend else None
    hit = [r for r in pend if ge(g, r["gain"])]
    if not hit:
        return _r(rid, nm, "not_triggered", p, f"浮盈 {g:+.1%}；" + (f"下一档 +{pend[0]['gain']:.0%} 在 {nxt:.2f}" if pend
                  else "各档都已执行"), numbers=nums, price_levels=_levels(take_profit=nxt))
    top = hit[-1]
    frac = min(1.0, max(0.0, (top["cum"] - sold) / max(1 - sold, 1e-9)))
    return _sell(_r(rid, nm, "triggered", p, f"浮盈 {g:+.1%} 达到 +{top['gain']:.0%} 档（{top['price']:.2f}），"
                    f"建仓以来已卖出 {sold:.0%}，这次卖出当前持仓的 {frac:.0%}", numbers=nums,
                    price_levels=_levels(take_profit=top["price"]), suggested_action=TAKE_PROFIT, sell_fraction=frac,
                    severity="medium", extra={"rung": top}), ctx)


# ---------------------------------------------------------------------------- R4
def r4_overextension(ctx: RuleContext, p: dict) -> RuleResult:
    rid, nm = "R4_overextension", "乖离过高 + 放量滞涨"
    b, w, n = ctx.bars, int(p["ma_window"]), int(p["volume_window"])
    if len(b) < max(w, n + 1):
        return _insufficient(rid, nm, p, f"日线只有 {len(b)} 根，需要 {max(w, n + 1)} 根")
    close = float(b["close"].iloc[-1])
    ma = float(b["close"].tail(w).mean())
    bias = close / ma - 1
    vr = vol_ratio(b, len(b) - 1, n)
    pc = float(b["pre_close"].iloc[-1])
    if vr is None or pc != pc or pc <= 0:
        return _insufficient(rid, nm, p, "最近成交量或昨收缺失")
    ret = close / pc - 1
    lo = ma * (1 + float(p["bias_min"]))
    nums = {"close": close, f"ma{w}": ma, "bias": bias, "volume_ratio": vr, "day_return": ret, "overextended_from": lo}
    lv = _levels(sell_zone_low=lo, sell_zone_high=max(close, float(b["high"].iloc[-1])))
    ok = [ge(bias, float(p["bias_min"])), ge(vr, float(p["volume_ratio_min"])), le(abs(ret), float(p["max_abs_ret"]))]
    txt = f"乖离 {bias:+.1%}（门槛 {p['bias_min']:.0%}）、量比 {vr:.2f}（门槛 {p['volume_ratio_min']}）、当日涨跌 {ret:+.2%}（滞涨 ≤ {p['max_abs_ret']:.0%}）"
    if all(ok):
        return _sell(_r(rid, nm, "triggered", p, "高位放量滞涨：" + txt + f"；{lo:.2f} 以上为过热区", numbers=nums, price_levels=lv,
                        suggested_action=TAKE_PROFIT, sell_fraction=float(p["sell_fraction"]), severity="medium"), ctx)
    return _r(rid, nm, "not_triggered", p, txt, numbers=nums, price_levels=lv)


# ---------------------------------------------------------------------------- R5
def r5_time_stop(ctx: RuleContext, p: dict) -> RuleResult:
    rid, nm = "R5_time_stop", "时间止损"
    htd = ctx.position.get("holding_trading_days")
    entry, od = ctx.entry_price, ctx.entry_date
    if htd is None or entry is None or od is None or ctx.bars.empty:
        return _insufficient(rid, nm, p, "没有建仓日或持有交易日数")
    g, state = gain_state(ctx)
    nums = {"holding_trading_days": int(htd), "max_holding_td": int(p["max_holding_td"]), "gain": g}
    if int(htd) <= int(p["max_holding_td"]):
        return _r(rid, nm, "not_triggered", p, f"持有 {htd} 个交易日，未超过 {p['max_holding_td']} 个", numbers=nums)
    cond = p["condition"]
    bench = None
    if cond != "return_only":
        s = ctx.benchmark
        if s is None or s.empty:
            return _insufficient(rid, nm, p, f"没有基准 {p['benchmark']} 的收盘", nums)
        s0, s1 = s[s.index <= od], s[s.index <= ctx.as_of]
        if s0.empty or s1.empty:
            return _insufficient(rid, nm, p, f"基准 {p['benchmark']} 在建仓日 {od.date()} 之前没有数据", nums)
        bench = float(s1.iloc[-1] / s0.iloc[-1] - 1)
        nums |= {"benchmark": p["benchmark"], "benchmark_return": bench, "benchmark_from": str(s0.index[-1].date())}
    weak_ret = g < float(p["min_return"])
    weak_bench = bench is not None and g <= bench
    hit = {"both": weak_ret and weak_bench, "either": weak_ret or weak_bench, "return_only": weak_ret,
           "bench_only": weak_bench}[cond]
    txt = f"持有 {htd} 个交易日（> {p['max_holding_td']}），浮盈 {g:+.1%}（目标 +{p['min_return']:.0%}）" + (
        f"，同期 {p['benchmark']} {bench:+.1%}" if bench is not None else "")
    if hit:
        return _sell(_r(rid, nm, "triggered", p, txt + "：资金效率不足", numbers=nums, **_act(p, state)), ctx)
    return _r(rid, nm, "not_triggered", p, txt + f"（条件 {cond} 不满足）", numbers=nums)


# ---------------------------------------------------------------------------- R6
def classify_event(e, p: dict) -> str:
    """事件 → veto / moderate / info（参数在 rules.R6_event_veto）。"""
    a = e.attrs
    if e.kind == "audit":
        r = str(a.get("audit_result") or "")
        if r in p["veto_audit"]:
            return "veto"
        return "moderate" if r in p["moderate_audit"] else "info"
    if e.kind == "cninfo":
        if a.get("stage") in p["cninfo_lifted_stages"]:
            return "info"
        if a.get("event_type") in p["severe_cninfo_types"]:
            return "veto"
        return "moderate" if a.get("event_type") in p["moderate_cninfo_types"] else "info"
    if e.kind == "namechange":
        nm_ = str(a.get("name") or "")
        return "veto" if any(x in nm_ for x in p["veto_name_tokens"]) else "info"
    if e.kind == "forecast":
        return "moderate" if str(a.get("type")) in p["forecast_moderate_types"] else "info"
    if e.kind == "express":
        y = a.get("yoy_net_profit")
        return "moderate" if y is not None and y == y and float(y) <= float(p["express_yoy_max"]) else "info"
    if e.kind == "holder_trade":
        r = a.get("change_ratio")
        big = str(a.get("in_de")) == "DE" and r is not None and r == r and float(r) >= float(p["holder_reduction_min_pct"])
        return "moderate" if big else "info"
    if e.kind == "unlock":
        r = a.get("float_ratio_sum")
        return "moderate" if r is not None and float(r) >= float(p["unlock_min_pct"]) else "info"
    if e.kind == "brain":
        act = str(a.get("action"))
        return "moderate" if act in p["brain_moderate"] else "info"
    if e.kind == "bypass":
        return "moderate" if str(a.get("importance")) == "major" else "info"
    return "info"


def r6_event_veto(ctx: RuleContext, p: dict) -> RuleResult:
    """窗口：公告日在 [max(建仓日, as_of 往前第 lookback_td 个交易日), as_of]；解禁看 (as_of, as_of 之后第 unlock_window_td 个
    交易日] 内的解禁日（公告日 ≤ as_of，不论是否早于建仓）。来源缺失时如实列出。"""
    rid, nm = "R6_event_veto", "事件否决"
    td = ctx.trading_days
    i = td.searchsorted(ctx.as_of, side="right") - 1
    if i < 0:
        return _insufficient(rid, nm, p, "交易日历不覆盖 as_of")
    start = td[max(0, i - int(p["lookback_td"]))]
    od = ctx.entry_date
    if od is not None and od > start:
        start = od
    ok = {k: v for k, v in ctx.event_sources.items() if v == "ok"}
    if not ok:
        return _insufficient(rid, nm, p, "事件来源全部不可用：" + "；".join(f"{k}: {v}" for k, v in ctx.event_sources.items()))
    sel, counted = [], set()
    for e in ctx.events:
        d = pd.Timestamp(e.date)
        if d > ctx.as_of:
            continue                                   # 时点：as_of 之后公告的不用
        if e.kind != "unlock" and d < start:
            continue
        if e.evidence_id in counted:
            continue
        counted.add(e.evidence_id)
        sel.append((classify_event(e, p), e))
    veto = [e for s, e in sel if s == "veto"]
    mod = [e for s, e in sel if s == "moderate"]
    info = [e for s, e in sel if s == "info"]
    missing = {k: v for k, v in ctx.event_sources.items() if v != "ok"}
    nums = {"window_start": str(start.date()), "n_veto": len(veto), "n_moderate": len(mod), "n_info": len(info),
            "sources_missing": missing, "events": [{"severity": s, "date": e.date, "source": e.source, "kind": e.kind,
                                                    "summary": e.summary, "evidence_id": e.evidence_id} for s, e in sel]}
    tail = ("（缺失的来源：" + "；".join(f"{k}: {v}" for k, v in missing.items()) + "）") if missing else ""

    def txt(e) -> str:                                 # 解禁是将来的事：先写解禁日，公告日放在括号里
        return f"{e.summary}（{e.date} 公告）" if e.kind == "unlock" else f"{e.date} {e.summary}"
    if veto:
        ids = [e.evidence_id for e in veto + mod]
        return _sell(_r(rid, nm, "triggered", p, "买入逻辑被证伪：" + "；".join(txt(e) for e in veto[:3]) + tail,
                        numbers=nums, ids=ids, suggested_action=VETO, sell_fraction=1.0, severity="critical",
                        bypass_confirmation=True), ctx)
    g, state = gain_state(ctx)
    if mod:
        a = p["moderate_actions"][state]
        return _sell(_r(rid, nm, "triggered", p, "重大负面事件，建议降仓：" + "；".join(txt(e) for e in mod[:3]) + tail,
                        numbers=nums, ids=[e.evidence_id for e in mod], suggested_action=a, severity="medium",
                        sell_fraction=float(p["moderate_sell_fraction"])), ctx)
    return _r(rid, nm, "not_triggered", p, (f"窗口内只有 {len(info)} 条一般事件" if info else "窗口内没有负面事件") + tail,
              numbers=nums, ids=[e.evidence_id for e in info], severity="info" if info else "none")


# ---------------------------------------------------------------------------- R7
def risk_match(h, c, regime_label: str | None, p: dict) -> bool:
    if h.vol_bucket is None or h.beta_bucket is None or c.vol_bucket is None or c.beta_bucket is None:
        return False
    if c.vol_bucket != h.vol_bucket:
        return False
    if c.beta_bucket == h.beta_bucket:
        return True
    return bool(p["regime_allow_lower_beta"] and regime_label in ("defensive", "crisis") and c.beta_bucket < h.beta_bucket)


def swap_economics(ctx: RuleContext, c, est: dict, p: dict) -> dict:
    """卖出持仓 → 用净额买候选（整手取整，剩余留现金）。
    预期净增益下界 = B × (e_c − e_h)下界 − (V − B) × max(e_h, 0) − 卖出成本 − 买入成本，
    V = 持仓市值、B = 候选买入金额；(V − B) 是成本与剩余现金：持仓的预期超额为正时，这部分钱少赚的按损失计（保守）。"""
    pos = ctx.position
    shares, close = float(pos["shares"]), float(ctx.bars["raw_close"].iloc[-1])
    d = ctx.next_session or ctx.as_of
    V = shares * close
    s = ctx.costs.sell(shares, close, d, float(ctx.slip_bp if ctx.slip_bp is not None else ctx.costs.tiers.small_bp),
                       div_alloc=float(pos.get("dividends_alloc") or 0.0),
                       first_buy=pd.Timestamp(pos["first_buy"]) if pos.get("first_buy") else None)
    slip_c = c.slip_bp if c.slip_bp is not None else ctx.costs.tiers.small_bp
    bu = ctx.costs.buy(s["net"], float(c.close), c.ticker, d, float(slip_c))
    B = bu["gross"]
    gain = B * est["diff_lower"] - (V - B) * max(est["e_hold"], 0.0) - s["cost"] - bu["cost"]
    hurdle = max(float(p["hurdle_pct"]) * V, float(p["hurdle_yuan"]))
    return {"candidate": c.ticker, "candidate_name": c.name, "candidate_pct": c.pct, "hold_pct": ctx.score.pct,
            "vol_bucket": c.vol_bucket, "beta_bucket": c.beta_bucket, "expected": est, "market_value": V,
            "sell": s, "buy": bu, "round_trip_cost": s["cost"] + bu["cost"], "leftover_cash": bu["leftover_cash"],
            "net_gain_lower": gain, "net_gain_point": B * est["diff"] - (V - B) * max(est["e_hold"], 0.0) - s["cost"] - bu["cost"],
            "hurdle": hurdle, "passes": bool(bu["shares"] > 0 and gain >= hurdle),
            "evidence_ids": list(c.evidence_ids)}


def r7_alpha_swap(ctx: RuleContext, p: dict) -> RuleResult:
    rid, nm = "R7_alpha_swap", "Alpha 衰减换股"
    h = ctx.score
    if h is None or h.pct is None:
        return _insufficient(rid, nm, p, "持仓没有评分（不在评分截面里或评分过期）")
    nums = {"hold_pct": h.pct, "hold_score_date": h.score_date, "score_source": h.source, "hold_vol_bucket": h.vol_bucket,
            "hold_beta_bucket": h.beta_bucket}
    ids = list(h.evidence_ids)
    if not h.pct < float(p["hold_pct_max"]):
        return _r(rid, nm, "not_triggered", p, f"评分百分位 {h.pct:.0f} 不低于 {p['hold_pct_max']:.0f}", numbers=nums, ids=ids)
    if h.vol_bucket is None or h.beta_bucket is None:
        return _insufficient(rid, nm, p, "持仓的波动 / beta 分档缺失，无法匹配同风险候选", nums)
    label = ctx.regime.label if ctx.regime else None
    pool = [c for c in ctx.candidates if c.eligible and c.pct is not None and c.close and c.ticker != ctx.ticker
            and c.pct >= h.pct + float(p["min_rank_gap"]) and risk_match(h, c, label, p)]
    pool.sort(key=lambda c: -c.pct)
    nums["n_candidates_considered"] = len(ctx.candidates)
    nums["n_candidates_matched"] = len(pool)
    if not pool:
        return _r(rid, nm, "not_triggered", p, f"评分百分位 {h.pct:.0f} 偏低，但没有同风险档、排名高出 {p['min_rank_gap']:.0f} 个"
                  "百分点以上的可买候选", numbers=nums, ids=ids)
    em = ctx.expected
    if em is None or ctx.costs is None:
        return _insufficient(rid, nm, p, f"没有可用的评分 → 历史超额映射（{p['horizon']}），只看到排名差 "
                             f"{pool[0].pct - h.pct:.0f} 个百分点；无法量化预期净增益，按验收口径不建议换股", nums)
    evals = []
    for c in pool[: int(p["max_candidates"])]:
        est = em.estimate(h.pct, c.pct)
        if est is None:
            continue
        evals.append(swap_economics(ctx, c, est, p))
    if not evals:
        return _insufficient(rid, nm, p, "历史映射里这两个分位的已到期样本不足", nums)
    best = max(evals, key=lambda x: x["net_gain_lower"])
    nums |= {"evaluated": [{k: e[k] for k in ("candidate", "candidate_pct", "net_gain_lower", "net_gain_point", "hurdle",
                                               "round_trip_cost", "passes")} for e in evals]}
    ids += best["evidence_ids"] + [em.evidence_id]
    est = best["expected"]
    txt = (f"评分百分位 {h.pct:.0f} → 候选 {best['candidate']}（{best['candidate_name']}）{best['candidate_pct']:.0f}；"
           f"历史 {est['horizon']} 超额估计 持仓 {est['e_hold']:+.2%} / 候选 {est['e_cand']:+.2%}，差 {est['diff']:+.2%}"
           f"（标准误 {est['diff_se']:.2%}，{est['n_dates']} 期，下界 {est['diff_lower']:+.2%}）；双边成本 {best['round_trip_cost']:.0f} 元，"
           f"整手剩余现金 {best['leftover_cash']:.0f} 元；预期净增益下界 {best['net_gain_lower']:+.0f} 元 vs 门槛 {best['hurdle']:.0f} 元"
           "（估计值，不是承诺）")
    if best["passes"]:
        return _sell(_r(rid, nm, "triggered", p, txt, numbers=nums, ids=ids, suggested_action=SWAP, sell_fraction=1.0,
                        severity="medium", extra={"swap": best}), ctx)
    return _r(rid, nm, "not_triggered", p, txt + "：未过门槛，不换", numbers=nums, ids=ids, extra={"swap": best})


# ---------------------------------------------------------------------------- R8
def derisk_plan(holdings: list[dict], capital: float | None, label: str, p: dict) -> dict:
    """账户级降仓计划：仓位 = 持仓市值 / 本金，超出目标的部分从高 beta 持仓开始减（beta 降序）。
    返回 {代码: 卖出比例}；没设本金时只对高 beta 持仓给默认比例。"""
    hb = float(p["high_beta_min"])

    def high(h):
        if h.get("beta") is not None:
            return h["beta"] >= hb
        return h.get("beta_bucket") == 2
    mv = sum(h["market_value"] or 0.0 for h in holdings)
    out = {}
    if capital:
        excess = mv - float(capital) * float(p["target_exposure"][label])
        order = sorted(holdings, key=lambda h: (not high(h), -(h.get("beta") if h.get("beta") is not None else -1e9)))
        for h in order:
            if excess <= 0:
                break
            v = h["market_value"] or 0.0
            cut = min(v, excess)
            if v > 0:
                out[h["ticker"]] = cut / v
            excess -= cut
        return out
    return {h["ticker"]: float(p["default_sell_fraction"][label]) for h in holdings if high(h)}


def r8_regime_derisk(ctx: RuleContext, p: dict) -> RuleResult:
    rid, nm = "R8_regime_derisk", "态势降仓"
    rg = ctx.regime
    if rg is None or rg.label == "unknown":
        return _insufficient(rid, nm, p, "没有市场态势" + (f"（{rg.details.get('reason')}）" if rg and rg.details.get("reason") else ""))
    nums = {"regime": rg.label, "regime_source": rg.source, "interim": rg.interim}
    ids = list(rg.evidence_ids)
    if rg.label not in ("defensive", "crisis"):
        return _r(rid, nm, "not_triggered", p, f"市场态势 {rg.label}，不降仓", numbers=nums, ids=ids)
    acc = ctx.account
    hold = acc.get("holdings") or []
    cap = acc.get("capital")
    if any(h.get("market_value") is None for h in hold):
        return _insufficient(rid, nm, p, "有持仓缺市值，算不出账户仓位", nums)
    plan = derisk_plan(hold, cap, rg.label, p)
    mv = sum(h["market_value"] for h in hold)
    me = next((h for h in hold if h["ticker"] == ctx.ticker), {})
    nums |= {"exposure": mv / cap if cap else None, "target_exposure": float(p["target_exposure"][rg.label]) if cap else None,
             "beta": me.get("beta"), "beta_bucket": me.get("beta_bucket"), "plan": plan}
    frac = plan.get(ctx.ticker, 0.0)
    if frac <= 0:
        why = (f"仓位 {mv / cap:.0%} 已不高于目标 {p['target_exposure'][rg.label]:.0%}" if cap and mv <= cap * p["target_exposure"][rg.label]
               else "降仓额度由更高 beta 的持仓承担" if cap else f"beta 低于 {p['high_beta_min']}（账户没设本金，只减高 beta 持仓）")
        return _r(rid, nm, "not_triggered", p, f"态势 {rg.label}：{why}", numbers=nums, ids=ids)
    g, state = gain_state(ctx)
    a = p["actions"][state]
    txt = (f"态势 {rg.label}（临时规则）" if rg.interim else f"态势 {rg.label}") + (
        f"：仓位 {mv / cap:.0%} > 目标 {p['target_exposure'][rg.label]:.0%}，按 beta 从高到低降仓，这只减 {frac:.0%}" if cap
        else f"：账户没设本金，高 beta（{me.get('beta')}）持仓减 {frac:.0%}")
    return _sell(_r(rid, nm, "triggered", p, txt, numbers=nums, ids=ids, suggested_action=a, sell_fraction=min(1.0, frac),
                    severity=p["severity"][rg.label]), ctx)


# ---------------------------------------------------------------------------- R9
def r9_weak_to_strong(ctx: RuleContext, p: dict) -> RuleResult:
    rid, nm = "R9_weak_to_strong", "弱转强加仓"
    b, w, n = ctx.bars, int(p["ma_window"]), int(p["volume_window"])
    if len(b) < max(w + 1, n + 1):
        return _insufficient(rid, nm, p, f"日线只有 {len(b)} 根")
    if ctx.score is None or ctx.score.pct is None:
        return _insufficient(rid, nm, p, "没有评分")
    if ctx.regime is None or ctx.regime.label == "unknown":
        return _insufficient(rid, nm, p, "没有市场态势（加仓需要排除防御 / 危机态势）")
    c = b["close"]
    ma = c.rolling(w, min_periods=w).mean()
    reclaim = bool(c.iloc[-2] < ma.iloc[-2] and ge(float(c.iloc[-1]), float(ma.iloc[-1])))
    vr = vol_ratio(b, len(b) - 1, n)
    g, _ = gain_state(ctx)
    nums = {"close": float(c.iloc[-1]), f"ma{w}": float(ma.iloc[-1]), "reclaim_today": reclaim, "volume_ratio": vr,
            "score_pct": ctx.score.pct, "gain": g, "regime": ctx.regime.label}
    conds = {"站回均线": reclaim, "放量": vr is not None and ge(vr, float(p["volume_ratio_min"])),
             "评分靠前": ctx.score.pct >= float(p["min_score_pct"]), "浮亏可控": g is not None and g >= float(p["min_return"]),
             "态势允许": ctx.regime.label not in p["block_regimes"],
             "板块权限": ctx.board in (ctx.account.get("boards") or [ctx.board])}
    nums["conditions"] = conds
    lv = _levels(stop=float(ma.iloc[-1]))
    if all(conds.values()):
        ex = {"add_fraction": float(p["add_fraction"])}
        if ctx.limit_up is not None and float(b["raw_close"].iloc[-1]) >= ctx.limit_up - 1e-9:
            ex["note"] = "收盘封涨停，下一交易日可能买不进"
        return _r(rid, nm, "triggered", p, f"收盘站回 MA{w}（{ma.iloc[-1]:.2f}）且量比 {vr:.2f}、评分百分位 {ctx.score.pct:.0f}；"
                  f"加仓不超过现有股数的 {p['add_fraction']:.0%}，跌回 MA{w} 下方取消", numbers=nums, price_levels=lv,
                  suggested_action=ADD, severity="low", extra=ex)
    miss = [k for k, v in conds.items() if not v]
    return _r(rid, nm, "not_triggered", p, "不满足：" + "、".join(miss), numbers=nums, price_levels=lv)


RULES = {"R1_atr_stop": r1_atr_stop, "R2_ma_break": r2_ma_break, "R3_drawdown_tp": r3_drawdown_tp, "R3b_tp_ladder": r3b_tp_ladder,
         "R4_overextension": r4_overextension, "R5_time_stop": r5_time_stop, "R6_event_veto": r6_event_veto,
         "R7_alpha_swap": r7_alpha_swap, "R8_regime_derisk": r8_regime_derisk, "R9_weak_to_strong": r9_weak_to_strong}
RULE_NAMES = {"R1_atr_stop": "ATR 吊灯移动止损 + 硬止损", "R2_ma_break": "均线破位", "R3_drawdown_tp": "高点回撤止盈",
              "R3b_tp_ladder": "分批止盈阶梯", "R4_overextension": "乖离过高 + 放量滞涨", "R5_time_stop": "时间止损",
              "R6_event_veto": "事件否决", "R7_alpha_swap": "Alpha 衰减换股", "R8_regime_derisk": "态势降仓",
              "R9_weak_to_strong": "弱转强加仓"}


def run_rule(rule_id: str, ctx: RuleContext, p: dict) -> RuleResult:
    if not p.get("enabled", True):
        return RuleResult(rule_id, RULE_NAMES[rule_id], "disabled", explanation="配置里关闭", params=dict(p))
    return RULES[rule_id](ctx, p)


