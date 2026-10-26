"""quantmind.v2.postmarket.attribution — 当日持仓盈亏归因（个人持仓，只在本机计算，不外发、不写日志）.

口径（与 holdings.valuation / line_a.ledger 一致）：
- 每只股票（含当天已清仓的）的累计盈亏 T = 已实现 + 未实现 + 累计现金红利 = 累计净现金流 + 市值；
- 当日盈亏 = T(d) − T(前一交易日)，等价于 ledger 的"总资产变化"（当天买卖的费用、印花税、红利税、除权日的现金红利都在里面）；
  拆成 Δ未实现、Δ已实现、Δ分红三项；
- 分组：按个股、按四维综合分（前一交易日，研究池五分位）、按风格（60 日年化波动三分位：稳健 / 均衡 / 激进）、按板块；
  没有分组信息的放进"—（原因）"组，所以每种分组的各组之和都等于总当日盈亏（恒等式写进 checks，有测试）。
- 某只股票任何一天缺收盘价时，它的当日盈亏是 None（列进 missing），总数只加有数的，并写明。
"""
from __future__ import annotations

from collections.abc import Callable

import pandas as pd

from quantmind.v2.holdings.valuation import value_account

TOL = 0.01                          # 恒等式容差（元）


def _totals(val: dict) -> dict[str, dict]:
    out = {}
    for r in val["positions"]:
        t = None if r["unrealized_pnl"] is None else r["realized_pnl"] + r["unrealized_pnl"] + r["dividends_total"]
        out[r["ticker"]] = {"T": t, "realized": r["realized_pnl"], "unrealized": r["unrealized_pnl"],
                            "dividends": r["dividends_total"], "market_value": r["market_value"], "shares": r["shares"],
                            "name": r["name"], "board": r["board"]}
    for c in val["closed"]:
        out[c["ticker"]] = {"T": c["realized_pnl"] + c["dividends_total"], "realized": c["realized_pnl"], "unrealized": 0.0,
                            "dividends": c["dividends_total"], "market_value": 0.0, "shares": 0.0, "name": "", "board": ""}
    return out


def day_attribution(txns_by_ticker: dict[str, list[dict]], d, prev, prices, ref, *,
                    groupers: dict[str, Callable[[str], str]] | None = None) -> dict:
    d, prev = pd.Timestamp(d), pd.Timestamp(prev)
    cut = {t: [x for x in tx if pd.Timestamp(x["trade_date"]) <= d] for t, tx in txns_by_ticker.items()}
    cut0 = {t: [x for x in tx if pd.Timestamp(x["trade_date"]) <= prev] for t, tx in txns_by_ticker.items()}
    v1, v0 = value_account({t: x for t, x in cut.items() if x}, d, prices, ref), value_account({t: x for t, x in cut0.items() if x},
                                                                                              prev, prices, ref)
    a1, a0 = _totals(v1), _totals(v0)
    rows, missing = [], []
    for t in sorted(set(a1) | set(a0)):
        x1 = a1.get(t)
        x0 = a0.get(t, {"T": 0.0, "realized": 0.0, "unrealized": 0.0, "dividends": 0.0})
        if x1 is None:
            continue                                   # 前一天之前已清仓、今天没有任何变化
        if x1["T"] is None or x0["T"] is None:
            missing.append(t)
            rows.append({"ticker": t, "name": x1["name"], "day_pnl": None, "reason": "缺收盘价，算不出当日盈亏"})
            continue
        pnl = x1["T"] - x0["T"]
        if abs(pnl) < 1e-12 and x1["shares"] == 0 and t not in {p["ticker"] for p in v1["positions"]}:
            continue
        rows.append({"ticker": t, "name": x1["name"], "board": x1["board"], "shares": x1["shares"],
                     "market_value": x1["market_value"], "day_pnl": pnl,
                     "d_unrealized": x1["unrealized"] - x0["unrealized"], "d_realized": x1["realized"] - x0["realized"],
                     "d_dividends": x1["dividends"] - x0["dividends"],
                     "evidence_ids": [f"holding:{t}:{d.date()}", f"holding:{t}:{prev.date()}"]})
    known = [r for r in rows if r["day_pnl"] is not None]
    total = (_agg(v1) - _agg(v0)) if not missing else sum(r["day_pnl"] for r in known)
    groups, checks = {}, {"by_ticker_sum_minus_total": sum(r["day_pnl"] for r in known) - total}
    for gname, fn in (groupers or {}).items():
        g: dict[str, float] = {}
        for r in known:
            k = fn(r["ticker"])
            r[gname] = k
            g[k] = g.get(k, 0.0) + r["day_pnl"]
        groups[gname] = [{"group": k, "day_pnl": v} for k, v in sorted(g.items())]
        checks[f"{gname}_sum_minus_total"] = sum(g.values()) - total
    checks["passed"] = all(abs(v) <= TOL for k, v in checks.items() if k.endswith("_minus_total"))
    return {"date": str(d.date()), "prev": str(prev.date()), "total_day_pnl": total, "rows": rows, "groups": groups,
            "missing": missing, "checks": checks,
            "note": None if not missing else f"{len(missing)} 只股票缺收盘价，总当日盈亏只加了有数的股票",
            "definition": "当日盈亏 = (已实现 + 未实现 + 累计现金红利) 的当日变化 = 净现金流 + 市值的变化（与 ledger 的总资产变化同口径）"}


def _agg(val: dict) -> float:
    s = val["summary"]
    return s["realized_pnl"] + s["unrealized_pnl"] + s["dividends_total"]


# ---------------------------------------------------------------------------- 分组函数
def bucket_label(rank_pct: float | None, n: int, what: str) -> str:
    if rank_pct is None or rank_pct != rank_pct:
        return f"—（{what}缺失）"
    k = min(int(rank_pct * n), n - 1) + 1
    return f"Q{k}/{n}"


def pillar_grouper(scores: pd.DataFrame | None, n: int, score_date: str | None) -> Callable[[str], str]:
    """四维综合分（score_date 当天，研究池内）的分位；不在评分里的 → —（无评分）。"""
    if scores is None or scores.empty:
        return lambda t: "—（当天没有四维评分）"
    pool = scores[scores["in_pool"]] if "in_pool" in scores else scores
    pct = pool["composite_eqw"].rank(pct=True, method="average")

    def f(t: str) -> str:
        if t not in pct.index:
            return "—（不在研究池评分里）"
        return f"综合分 {bucket_label(float(pct[t]) - 1e-12, n, '综合分')}（{score_date}）"
    return f


def style_grouper(vol: pd.Series, cuts: tuple[float, float] | None) -> Callable[[str], str]:
    names = ("稳健（低波动）", "均衡（中波动）", "激进（高波动）")

    def f(t: str) -> str:
        v = vol.get(t)
        if cuts is None or v is None or v != v:
            return "—（波动数据不足）"
        return names[0 if v < cuts[0] else (1 if v < cuts[1] else 2)]
    return f
