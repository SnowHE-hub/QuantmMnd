"""账本指标（规则版本 dl-metrics-v1，口径见预登记第 8 节）.

主指标是少犯错：被否决或建议卖出的标的之后的超额（P1）、照做与否的差（P2）。次要指标是超额（S1）与最大不利波动（S2）。
一格样本不足 30 笔只给计数，不给任何均值、比率或胜率。默认只用 backfilled=false 的记录。
"""
from __future__ import annotations

import statistics
from collections import Counter

from quantmind.v2.decision_ledger.timing import Calendar, close_of, parse_ts

RULE = "dl-metrics-v1"
MIN_N = 30
DEDUP_TD = 20
BENCH = {"hs300": "ex_hs300", "pool": "ex_pool", "industry": "ex_industry"}
UNRECORDED = "未记录"
DID = ("照做", "不照做", "部分照做")
DID_ALIAS = {"followed": "照做", "not_followed": "不照做", "partial": "部分照做"}
SUPPRESSED = "样本不足 30 笔，只计数"
PGR = {"status": "not_computed", "reason": "PGR−PLR 需要用户成交数据，账本里没有；T-052 是模拟成交，不算用户成交"}


def load(events: list[dict]) -> tuple[dict, list[dict], dict]:
    """items: item_id → 决策（带 backfilled）；scored: 每条 (item, h) 一行；acts: item_id → 用户动作（按时间）。"""
    items: dict = {}
    scored: list = []
    acts: dict = {}
    for r in events:
        if r["kind"] == "freeze" and r["status"] == "ok":
            for it in r.get("items", []):
                items[it["item_id"]] = it | {"backfilled": r["backfilled"], "frozen_at": r["frozen_at"]}
        elif r["kind"] == "user_action":
            acts.setdefault(r["item_id"], []).append(r)
        elif r["kind"] == "score":
            for x in r["rows"]:
                scored.append(x | {"h": r["h"], "exit_date": r["exit_date"], "decision_date": r["decision_date"], "section": r["section"]})
    return items, scored, acts


def new_events(items: dict, cal: Calendar) -> set:
    """同一 (段, 代码, 动作) 之前 20 个交易日内出现过的不算新事件。"""
    groups: dict = {}
    for iid, it in items.items():
        groups.setdefault((it["section"], it["ticker"], it["action"]), []).append((it["decision_date"], iid))
    out = set()
    for g in groups.values():
        last = None
        for d, iid in sorted(g):
            i = cal.index(d)
            if last is None or i - last > DEDUP_TD:
                out.add(iid)
            last = i
    return out


def user_status(item_id: str, acts: dict) -> str:
    a = acts.get(item_id)
    return a[-1]["did"] if a else UNRECORDED


def did_for_horizon(item_id: str, exit_date: str, acts: dict) -> str:
    """h 的结果可见之前的最后一条记录；只有之后才记的算 late；没记过是未记录。"""
    a = acts.get(item_id)
    if not a:
        return UNRECORDED
    cut = close_of(exit_date)
    ok = [x for x in a if parse_ts(x["recorded_at"]) < cut]
    return ok[-1]["did"] if ok else "late"


def cell(rows: list[dict], key: str) -> dict:
    vals = [r[key] for r in rows if r.get(key) is not None]
    days = {r["decision_date"] for r in rows if r.get(key) is not None}
    out: dict = {"n": len(vals), "n_days": len(days)}
    if len(vals) < MIN_N:
        return out | {"note": SUPPRESSED}
    return out | {"mean": round(statistics.fmean(vals), 6), "median": round(statistics.median(vals), 6),
                  "neg_share": round(sum(v < 0 for v in vals) / len(vals), 4)}


def _bench_cells(rows: list[dict]) -> dict:
    return {b: cell(rows, k) for b, k in BENCH.items()}


def _pool_sell(rows: list[dict]) -> list[dict]:
    """跨段合并：同一 (决策日, 代码, h) 只算一次。"""
    seen, out = set(), []
    for r in rows:
        k = (r["decision_date"], r["ticker"], r["h"])
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def _p2(rows: list[dict], acts: dict) -> dict:
    groups: dict = {}
    for r in rows:
        groups.setdefault(did_for_horizon(r["item_id"], r["exit_date"], acts), []).append(r)
    out: dict = {"counts": {k: len(groups.get(k, [])) for k in (*DID, "late", UNRECORDED)}}
    for b, k in BENCH.items():
        a, c = cell(groups.get("照做", []), k), cell(groups.get("不照做", []), k)
        cur = {"followed": a, "not_followed": c, "partial": cell(groups.get("部分照做", []), k)}
        cur["diff"] = round(a["mean"] - c["mean"], 6) if "mean" in a and "mean" in c else None
        if cur["diff"] is None:
            cur["diff_note"] = "照做、不照做两组都要 ≥ 30 笔才给差"
        out[b] = cur
    return out


def metrics(events: list[dict], cal: Calendar, *, include_backfilled: bool = False, dedupe: bool = True) -> dict:
    items, scored, acts = load(events)
    use = {k: v for k, v in items.items() if include_backfilled or not v["backfilled"]}
    new = new_events(use, cal) if dedupe else set(use)
    n_bf = sum(v["backfilled"] for v in items.values())
    status = Counter((r["status"]) for r in scored if r["item_id"] in use)
    rows = [r | {"ticker": use[r["item_id"]]["ticker"], "side_class": use[r["item_id"]]["side_class"]}
            for r in scored if r["item_id"] in use and r["item_id"] in new and r["status"] == "ok"]
    done = {(r["item_id"], r["h"]) for r in scored}
    pending = sum(1 for iid in use for h in (1, 5, 20) if (iid, h) not in done)
    res: dict = {"rule": RULE, "scope": "含补建" if include_backfilled else "只用实时冻结（backfilled=false）",
                 "dedupe": f"同一事件 {DEDUP_TD} 个交易日内只算一次" if dedupe else "不去重",
                 "counts": {"items_total": len(items), "items_backfilled": n_bf, "items_live": len(items) - n_bf, "items_in_scope": len(use),
                            "new_events": len(new), "by_section": dict(Counter(v["section"] for v in use.values())),
                            "by_side": dict(Counter(v["side_class"] for v in use.values())),
                            "user_action": dict(Counter(user_status(k, acts) for k in use)),
                            "score_status": dict(status), "item_horizons_pending": pending},
                 "primary": {}, "secondary": {}, "pgr_plr": PGR,
                 "notes": ["样本不足 30 笔的格子只给计数", "持有期重叠、同日同向，样本不独立，不做显著性结论"]}
    sections = sorted({r["section"] for r in rows if r["side_class"] == "sell"})
    buys = sorted({r["section"] for r in rows if r["side_class"] == "buy"})
    for h in (1, 5, 20):
        hr = [r for r in rows if r["h"] == h]
        sell, buy = [r for r in hr if r["side_class"] == "sell"], [r for r in hr if r["side_class"] == "buy"]
        pooled = _pool_sell(sell)
        res["primary"][str(h)] = {
            "P1_sell_excess": {"pooled": _bench_cells(pooled), "by_section": {s: _bench_cells([r for r in sell if r["section"] == s]) for s in sections}},
            "P2_followed_diff": _p2(pooled, acts)}
        res["secondary"][str(h)] = {
            "S1_buy_excess": {"all": _bench_cells(buy), "by_section": {s: _bench_cells([r for r in buy if r["section"] == s]) for s in buys}},
            "S2_mae": {"buy": cell(buy, "mae"), "sell": cell(pooled, "mae")},
            "risk_flags": _bench_cells([r for r in hr if r["side_class"] == "risk"]),
            "hold": _bench_cells([r for r in hr if r["side_class"] == "hold"])}
    return res
