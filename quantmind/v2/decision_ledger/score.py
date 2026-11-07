"""到期打分（规则版本 dl-score-v1，口径见预登记第 7 节）.

收益口径与 api_analytics.forward 相同：T+1 开盘复权入场，第 h 日复权收盘退出，持有期内停牌沿用最后收盘。
沪深 300 与等权池的数直接取 forward 的 benchmarks，不另算一份。
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from quantmind.line_a.sim_account import limit_pct, limit_price
from quantmind.v2.decision_ledger.chain import Chain
from quantmind.v2.decision_ledger.timing import Calendar, close_of

HORIZONS = (1, 5, 20)
RULE = "dl-score-v1"
MIN_INDUSTRY = 5


def default_market() -> dict:
    from quantmind.line_a.api_analytics import market
    return market()


def default_forward(tickers, d, horizons, pool) -> dict:
    from quantmind.line_a.api_analytics import forward
    return forward(tickers, d, horizons=horizons, pool=pool)


def default_st(d: str) -> set:
    from quantmind.line_a.api_analytics import _is_st
    return _is_st(d)


def default_pool(d: str) -> tuple[list, str]:
    """研究池：当日 F2 → 当日四维 in_pool → 价格面板 20 日成交额前 1500。"""
    from quantmind.line_a.api_analytics import day_outputs, research_pool
    try:
        day_outputs(d)
        return research_pool(d), f"F2 研究池（{d}）"
    except (FileNotFoundError, KeyError):
        pass
    from quantmind.v2.pillars.score import scores_dir
    p: Path = scores_dir() / f"{d}.parquet"
    if p.exists():
        s = pd.read_parquet(p, columns=["in_pool"])
        return sorted(s.index[s["in_pool"].astype(bool)]), f"四维评分 in_pool（{d}）"
    from quantmind.v2.exits.providers import candidate_universe
    return candidate_universe(d, None)


def default_industry(d: str) -> pd.Series:
    from quantmind.v2.pillars.common import sw_l1_on, sw_members
    return sw_l1_on(sw_members(), d)


@dataclass
class ScoreDeps:
    market_fn: Callable = default_market
    forward_fn: Callable = default_forward
    pool_fn: Callable = default_pool
    industry_fn: Callable = default_industry
    st_fn: Callable = default_st


def _r(x):
    return None if x is None or not np.isfinite(x) else round(float(x), 10)


class Px:
    """复权宽表（只算一次）。"""

    def __init__(self, m: dict):
        self.m = m
        adj = m["adj"]
        self.o = m["open"] * adj
        self.c = (m["close"] * adj).ffill()
        self.h = m["high"] * adj
        self.lo = m["low"] * adj


def entry_status(m: dict, e, t: str, trade_side: str, st: set) -> str:
    if t not in m["open"].columns or not (m["vol"].at[e, t] > 0) or not np.isfinite(m["open"].at[e, t]):
        return "suspended_at_entry"
    pre = m["pre_close"].at[e, t]
    if not np.isfinite(pre):
        return "ok"
    pct = limit_pct(t, e, t in st)
    op = m["open"].at[e, t]
    if trade_side == "buy" and op >= limit_price(pre, pct, True) - 1e-9:
        return "blocked_limit_up"
    if trade_side == "sell" and op <= limit_price(pre, pct, False) + 1e-9:
        return "blocked_limit_down"
    return "ok"


def outcome(px: Px, t: str, e, x, side_class: str) -> tuple[float | None, float | None]:
    """(收益, 最大不利波动)。不利波动用正数：买入类看跌多少，卖出类看卖了之后涨多少。"""
    a = px.o.at[e, t]
    b = px.c.at[x, t]
    if not (np.isfinite(a) and np.isfinite(b) and a > 0):
        return None, None
    if side_class == "sell":
        hi = px.h.loc[e:x, t].max()
        mae = hi / a - 1 if np.isfinite(hi) else None
    else:
        lo = px.lo.loc[e:x, t].min()
        mae = 1 - lo / a if np.isfinite(lo) else None
    return float(b / a - 1), None if mae is None else max(float(mae), 0.0)


def score_rows(m: dict, px: Px, e, x, items: list[dict], st: set, hs300: float, pool_ew: float, pool_rets: dict, ind: pd.Series) -> list[dict]:
    by_ind: dict = {}
    for t, r in pool_rets.items():
        if r is not None and t in ind.index:
            by_ind.setdefault(ind.at[t], {})[t] = r
    rows = []
    for it in items:
        t = it["ticker"]
        status = entry_status(m, e, t, it["trade_side"], st)
        row = {"item_id": it["item_id"], "status": status, "ret": None, "ex_hs300": None, "ex_pool": None, "ex_industry": None,
               "mae": None, "industry": None, "note": None}
        if status != "suspended_at_entry":
            ret, mae = outcome(px, t, e, x, it["side_class"])
            if ret is None:
                row["status"] = "no_price"
            else:
                row |= {"ret": _r(ret), "mae": _r(mae), "ex_hs300": _r(ret - hs300), "ex_pool": _r(ret - pool_ew)}
                if t not in ind.index:
                    row["note"] = "industry_missing"
                else:
                    name = ind.at[t]
                    peers = [r for k, r in by_ind.get(name, {}).items() if k != t]
                    row["industry"] = name
                    if len(peers) < MIN_INDUSTRY:
                        row["note"] = "industry_thin"
                    else:
                        row["ex_industry"] = _r(ret - float(np.mean(peers)))
        rows.append(row)
    return rows


def _todo(rows: list[dict], cal: Calendar, now) -> dict:
    done = {r["key"] for r in rows if r["kind"] == "score"}
    todo: dict = {}
    for r in rows:
        if r["kind"] != "freeze" or r["status"] != "ok" or not r.get("items"):
            continue
        d, sec = r["decision_date"], r["section"]
        for h in HORIZONS:
            if f"score:{d}:{sec}:{h}" in done:
                continue
            try:
                ex = cal.nth_after(d, h)
            except LookupError:
                continue
            if close_of(ex) < now:
                todo.setdefault(d, {}).setdefault(h, []).append(r)
    return todo


def score_all(chain: Chain, cal: Calendar, deps: ScoreDeps | None = None) -> dict:
    """给所有已到期、还没打分的 (决策日, 段, h) 打分。缺基准的留到下次。"""
    deps = deps or ScoreDeps()
    now = chain.clock()
    todo = _todo(chain.read(), cal, now)
    res = {"written": 0, "pending": []}
    if not todo:
        return res
    m = deps.market_fn()
    px = Px(m)
    dates = m["dates"]
    last = str(dates[-1].date())
    for d in sorted(todo):
        hs = [h for h in sorted(todo[d]) if cal.nth_after(d, h) <= last]
        res["pending"] += [f"{d}:h{h}（行情到 {last}）" for h in todo[d] if h not in hs]
        if not hs:
            continue
        pool, pool_src = deps.pool_fn(d)
        fw = deps.forward_fn(list(pool), d, tuple(hs), list(pool))
        e = fw["meta"].get("entry_date")
        if e != cal.next_session(d):
            res["pending"].append(f"{d}：行情的入场日 {e} 与日历 {cal.next_session(d)} 不符")
            continue
        ind = deps.industry_fn(d)
        st = deps.st_fn(d)
        for h in hs:
            b = fw["benchmarks"][str(h)]
            if b.get("exit_date") != cal.nth_after(d, h):
                res["pending"].append(f"{d}:h{h}：行情的退出日与日历不符")
                continue
            if _r(b.get("hs300")) is None or _r(b.get("pool_ew")) is None:     # 指数缺当天时 forward 给 NaN，不是 None
                res["pending"].append(f"{d}:h{h}：缺沪深 300 或等权池")
                continue
            pool_rets = {r["ticker"]: r.get(f"ret_{h}") for r in fw["rows"]}
            for rec in todo[d][h]:
                rows = score_rows(m, px, pd.Timestamp(e), pd.Timestamp(b["exit_date"]), rec["items"], st, b["hs300"], b["pool_ew"], pool_rets, ind)
                chain.append({"kind": "score", "key": f"score:{d}:{rec['section']}:{h}", "rule": RULE, "decision_date": d,
                              "section": rec["section"], "h": h, "entry_date": e, "exit_date": b["exit_date"], "hs300": _r(b["hs300"]),
                              "pool_ew": _r(b["pool_ew"]), "pool_source": pool_src, "pool_n": len(pool), "panel_last_bar": last, "rows": rows})
                res["written"] += 1
    return res
