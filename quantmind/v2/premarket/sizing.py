"""quantmind.v2.premarket.sizing — 建议仓位、挂单区间、费用（纯函数，不读文件）.

公式全部显式写出、参数来自 configs/v2/premarket.yaml 与 configs/v2/exits.yaml：
- 波动目标：w_vt = vol_target_name / σ（σ = HAR 预测的未来 20 日年化波动）；
- 凯利上限：w_kelly = kelly_fraction × μ / σ_h²，σ_h² = σ² × h / 252，μ = 历史 h 日超额均值（μ ≤ 0 时为 0：历史证据不支持正期望）；
- 建议权重 = min(w_vt, w_kelly, max_weight_name)，金额 = 权重 × 本金，再受剩余额度（态势仓位上限 × 本金 − 现有持仓市值 − 排在前面的候选已用金额）约束；
- 股数按板块最小申报单位向下取整（sim_account.lot_shares：主板 / 创业板 100 股整数倍，科创板 ≥ 200 股按 1 股递增，北交所 ≥ 100 股按 1 股递增），
  并保证连买入费用（佣金 max(成交额 × 2.5bp, 5 元)、过户费 0.001%）一起付得起；
- 挂单区间：下沿 = max(近 20 日支撑, 收盘 − a × ATR14)，上沿 = 收盘 + b × ATR14，截到下一交易日涨跌停价以内，按 0.01 元取整；
- 参考止损：与 exits.yaml R1 硬止损同口径：max(参考价 − m × ATR14, 参考价 × (1 − x))（tighter）。
"""
from __future__ import annotations

import math
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from quantmind.line_a.sim_account import LOT, board_of, limit_pct, limit_price, lot_shares

TRADING_DAYS = 252


def _num(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def round_tick(x: float, tick: float, up: bool) -> float:
    """价位按 tick 取整：上沿向下取（不超过上限）、下沿向上取（不低于下限）。"""
    q = Decimal(repr(tick))
    v = (Decimal(repr(x)) / q).to_integral_value(rounding=ROUND_FLOOR if not up else ROUND_CEILING) * q
    return float(v)


def next_limits(ticker: str, close: float, next_session, is_st: bool) -> dict:
    """下一交易日的涨跌停价（昨收 = as_of 收盘；除权除息日会不同，见 note）。"""
    pct = limit_pct(ticker, next_session, bool(is_st))
    return {"up": limit_price(close, pct, True), "down": limit_price(close, pct, False), "pct": pct,
            "source": f"sim_account.limit_pct（{board_of(ticker)}{'，ST' if is_st else ''}，{str(next_session)[:10]}）× as_of 收盘",
            "note": "按 as_of 收盘作昨收；下一交易日若除权除息，交易所的涨跌停价会按除权参考价计算"}


def entry_zone(ticker: str, close, atr, support, limits: dict, p: dict) -> dict:
    """买入限价区间。缺收盘 / ATR 时不给区间并说明。"""
    c, a, s = _num(close), _num(atr), _num(support)
    out = {"low": None, "high": None, "formula": f"下沿 = max(近 20 日支撑, 收盘 − {p['atr_low']} × ATR14)；上沿 = 收盘 + {p['atr_high']} × ATR14；截到涨跌停价以内",
           "inputs": {"close": c, "atr14": a, "support_20d": s, "limit_up": limits.get("up"), "limit_down": limits.get("down")},
           "clipped": [], "reason": None}
    if c is None or a is None:
        out["reason"] = "缺 as_of 收盘或 ATR14，无法给出挂单区间"
        return out
    low = c - float(p["atr_low"]) * a
    if s is not None:
        low = max(low, s)
    high = c + float(p["atr_high"]) * a
    up, dn = limits.get("up"), limits.get("down")
    if up is not None and high > up:
        high = up
        out["clipped"].append("上沿截到涨停价")
    if dn is not None and low < dn:
        low = dn
        out["clipped"].append("下沿截到跌停价")
    if low > high:                                   # 支撑在收盘之上（异常数据）或截断后倒挂：只给一个价
        low = high
        out["clipped"].append("下沿高于上沿，区间收成一个价")
    tick = float(p["tick"])
    out["low"], out["high"] = round_tick(low, tick, up=True), round_tick(high, tick, up=False)
    if out["low"] > out["high"]:
        out["low"] = out["high"]
    return out


def reference_stop(entry: float | None, atr, r1: dict) -> dict:
    """与 exits R1 硬止损同口径的参考止损价（建仓参考价 = 挂单区间中点）。"""
    e, a = _num(entry), _num(atr)
    if e is None or a is None:
        return {"stop": None, "reason": "缺建仓参考价或 ATR14"}
    m, x = float(r1["hard_stop_atr_m"]), float(r1["hard_stop_pct"])
    sa, sp = e - m * a, e * (1 - x)
    tighter = r1.get("hard_stop_combine", "tighter") == "tighter"
    stop = max(sa, sp) if tighter else min(sa, sp)
    formula = f"{'max' if tighter else 'min'}(参考价 − {m} × ATR14, 参考价 × (1 − {x}))"
    mn = _num(r1.get("hard_stop_min_pct"))
    if mn is not None:                                # exits.yaml 打开最小距离时同口径：止损离参考价至少 mn
        stop = min(stop, e * (1 - mn))
        formula += f"，且不高于参考价 × (1 − {mn})"
    return {"stop": round(stop, 2), "atr_stop": round(sa, 4), "pct_stop": round(sp, 4), "entry_ref": e,
            "formula": formula, "reason": None}


def buy_fees(gross: float, c: dict) -> dict:
    """买入费用：佣金 max(成交额 × rate, 最低佣金)、过户费；买入不收印花税。"""
    if gross <= 0:
        return {"commission": 0.0, "transfer": 0.0, "stamp": 0.0, "total": 0.0}
    com = max(gross * float(c["commission_rate"]), float(c["min_commission"]))
    tr = gross * float(c["transfer_rate"])
    return {"commission": com, "transfer": tr, "stamp": 0.0, "total": com + tr}


def size_position(*, sigma, mu, mu_lower, capital, budget_left, price, ticker, p: dict, costs: dict) -> dict:
    """一只候选的建议仓位：显式公式 + 每一步的数值。缺输入时对应项为 None 并写原因。"""
    s, m, ml = _num(sigma), _num(mu), _num(mu_lower)
    px, cap = _num(price), _num(capital)
    out = {"w_vol_target": None, "w_kelly": None, "w_max": float(p["max_weight_name"]), "weight": None, "value": None,
           "shares": None, "gross": None, "fees": None, "cash_needed": None, "budget_left_before": budget_left, "binding": None,
           "reasons": [],
           "formula": (f"权重 = min(波动目标 {p['vol_target_name']} / σ, 凯利上限 {p['kelly_fraction']} × μ / (σ² × {p['kelly_horizon_td']}/252), "
                       f"单票上限 {p['max_weight_name']})；金额 = 权重 × 本金，受剩余额度约束；股数按申报单位向下取整"),
           "inputs": {"sigma": s, "mu": m, "mu_lower": ml, "capital": cap, "price": px}}
    if s is None or s <= 0:
        out["reasons"].append("缺 HAR 年化波动 σ，无法按波动目标定仓位")
        return out
    out["w_vol_target"] = float(p["vol_target_name"]) / s
    use = ml if p.get("require_positive_lower") else m
    if use is None:
        out["reasons"].append("没有 ENS 评分或历史超额映射，凯利上限无法计算，不给仓位")
        return out
    sh2 = s * s * float(p["kelly_horizon_td"]) / TRADING_DAYS
    out["w_kelly"] = max(float(p["kelly_fraction"]) * use / sh2, 0.0) if sh2 > 0 else None
    if out["w_kelly"] == 0.0:
        out["reasons"].append("历史超额估计 μ ≤ 0：凯利上限为 0，不建议开仓")
    cands = {"波动目标": out["w_vol_target"], "凯利上限": out["w_kelly"], "单票上限": out["w_max"]}
    k = min(cands, key=lambda x: cands[x] if cands[x] is not None else math.inf)
    out["weight"], out["binding"] = cands[k], k
    if cap is None:
        out["reasons"].append("没有本金（账户未设本金，也没有传 capital），只给权重，不给金额与股数")
        return out
    value = out["weight"] * cap
    if budget_left is not None and value > budget_left:
        value = max(budget_left, 0.0)
        out["binding"] = "剩余额度"
        if value <= 0:
            out["reasons"].append("态势仓位上限的剩余额度已用完")
    out["value"] = value
    if px is None or px <= 0:
        out["reasons"].append("缺参考价")
        return out
    board = board_of(ticker)
    lo, step = LOT.get(board, (100, 100))
    rate = float(costs["commission_rate"]) + float(costs["transfer_rate"])
    n = lot_shares(value / (1 + rate), px, board)
    while n > 0 and n * px + buy_fees(n * px, costs)["total"] > value + 1e-9:
        n = n - step if n - step >= lo else 0.0
    out["shares"] = float(n)
    out["lot"] = {"board": board, "min": lo, "step": step}
    if n <= 0:
        if value > 0:
            out["reasons"].append(f"按公式的金额 {value:.0f} 元买不起一个最小申报单位（{lo} 股 × {px:.2f} 元）")
        return out
    g = n * px
    f = buy_fees(g, costs)
    out["gross"], out["fees"], out["cash_needed"] = g, f, g + f["total"]
    return out
