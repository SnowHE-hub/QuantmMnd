"""账本指标（规则版本 dl-metrics-v2，口径见预登记第 8 节和文末事后改动）.

这是规则表现账本，不是用户决策账本：回答不了用户屏幕上当时看到什么，也回答不了照做是否更好。

主指标是少犯错：被否决或建议卖出的标的之后的超额（P1）、照做与否的差（P2）。次要指标是超额（S1）与最大不利波动（S2）。
一格样本不足 30 笔只给计数，不给任何均值、比率或胜率。默认只用 backfilled=false 的记录。
"""
from __future__ import annotations

import statistics
from collections import Counter

from quantmind.v2.decision_ledger.timing import Calendar

RULE = "dl-metrics-v2"
MIN_N = 30
DEDUP_TD = 20
BENCH = {"hs300": "ex_hs300", "pool": "ex_pool", "industry": "ex_industry"}
UNRECORDED = "未记录"
CONFLICT = "冲突"
# 这些段页面只给计数，不是逐条展示。写在这里而不是只靠记录的字段：链上旧记录（主链 seq 7）不能改
SUMMARY_ONLY = frozenset({"veto"})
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
                items[it["item_id"]] = it | {"backfilled": r["backfilled"], "frozen_at": r["frozen_at"],
                                             "shown_to_user": bool(r.get("shown_to_user")) and r["section"] not in SUMMARY_ONLY}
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


def did_valid(item_id: str, acts: dict) -> str:
    """决策日后 1 个交易日收盘之前的最后一条记录；只有之后才记的算 late；没记过是未记录。"""
    a = acts.get(item_id)
    if not a:
        return UNRECORDED
    ok = [x for x in a if not x["late"]]
    return ok[-1]["did"] if ok else "late"


def merged_did(ids: list[str], acts: dict) -> str:
    """跨段合并后的一条：同一 (决策日, 代码) 的所有段都看。有效记录一致就用它，互相矛盾记冲突，不进任何一组，不猜。"""
    st = {did_valid(i, acts) for i in ids}
    real = st & set(DID)
    if len(real) > 1:
        return CONFLICT
    if real:
        return real.pop()
    return "late" if "late" in st else UNRECORDED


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


def _pool_sell(rows: list[dict], ids_by_day: dict, items: dict) -> list[dict]:
    """跨段合并：同一 (决策日, 代码, h) 只算一笔，但带上这只票当天全部卖出类决策，查用户动作和是否展示时都看全部。

    ids_by_day 不按状态和新事件过滤：涨跌停挡住的那段上的用户动作也算数。
    """
    seen, out = set(), []
    for r in rows:
        k = (r["decision_date"], r["ticker"], r["h"])
        if k not in seen:
            seen.add(k)
            ids = ids_by_day[(r["decision_date"], r["ticker"])]
            out.append(r | {"item_ids": ids, "shown": any(items[i]["shown_to_user"] for i in ids)})
    return out


def _p2(rows: list[dict], acts: dict) -> dict:
    groups: dict = {}
    for r in rows:
        groups.setdefault(merged_did(r["item_ids"], acts), []).append(r)
    out: dict = {"counts": {k: len(groups.get(k, [])) for k in (*DID, "late", CONFLICT, UNRECORDED)}}
    for b, k in BENCH.items():
        a, c = cell(groups.get("照做", []), k), cell(groups.get("不照做", []), k)
        cur = {"followed": a, "not_followed": c, "partial": cell(groups.get("部分照做", []), k)}
        cur["diff"] = round(a["mean"] - c["mean"], 6) if "mean" in a and "mean" in c else None
        if cur["diff"] is None:
            cur["diff_note"] = "照做、不照做两组都要 ≥ 30 笔才给差"
        out[b] = cur
    return out


def metrics(events: list[dict], cal: Calendar, *, include_backfilled: bool = False, dedupe: bool = True, acts: dict | None = None) -> dict:
    """acts 不给：用户动作取自 events 自己（与原来逐字相同）。给了：用它（某一个用户按增补 W17.2 合并好的动作）。"""
    items, scored, own = load(events)
    acts = own if acts is None else acts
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
                 "notes": ["样本不足 30 笔的格子只给计数", "持有期重叠、同日同向，样本不独立，不做显著性结论",
                           "这是规则表现账本，不是用户决策账本：回答不了用户当时看到什么、照做是否更好",
                           "P1 的 shown 指任一段逐条展示过；veto 页面只给计数，paper_diagnosis 没有展示过",
                           "P2 只用决策日后 1 个交易日收盘前的记录，其余算 late 只计数；h=1 要打折，记录可以写在盘中"]}
    sell_ids: dict = {}
    for k, v in use.items():
        if v["side_class"] == "sell":
            sell_ids.setdefault((v["decision_date"], v["ticker"]), []).append(k)
    sell_ids = {k: sorted(v) for k, v in sell_ids.items()}
    sections = sorted({r["section"] for r in rows if r["side_class"] == "sell"})
    buys = sorted({r["section"] for r in rows if r["side_class"] == "buy"})
    for h in (1, 5, 20):
        hr = [r for r in rows if r["h"] == h]
        sell, buy = [r for r in hr if r["side_class"] == "sell"], [r for r in hr if r["side_class"] == "buy"]
        pooled = _pool_sell(sell, sell_ids, use)
        res["primary"][str(h)] = {
            "P1_sell_excess": {"pooled": _bench_cells(pooled), "shown": _bench_cells([r for r in pooled if r["shown"]]),
                               "not_shown": _bench_cells([r for r in pooled if not r["shown"]]),
                               "by_section": {s: _bench_cells([r for r in sell if r["section"] == s]) for s in sections}},
            "P2_followed_diff": _p2(pooled, acts)}
        res["secondary"][str(h)] = {
            "S1_buy_excess": {"all": _bench_cells(buy), "by_section": {s: _bench_cells([r for r in buy if r["section"] == s]) for s in buys}},
            "S2_mae": {"buy": cell(buy, "mae"), "sell": cell(pooled, "mae")},
            "risk_flags": _bench_cells([r for r in hr if r["side_class"] == "risk"]),
            "hold": _bench_cells([r for r in hr if r["side_class"] == "hold"])}
    return res


P2_NOT_COMPUTED = "这个用户的链校验没有通过，不出照做差"
NO_CROSS_USER = "照做差按用户各算各的，门槛各算各的；不给跨用户的任何合计、平均或排名"


def metrics_with_users(main_rows: list[dict], view_rows: list[dict], cal: Calendar, root, *, include_backfilled: bool = False) -> dict:
    """账本指标，P2 按用户分别算（增补 W10、W17）。

    没有 users/ 目录时就是 metrics(main_rows)，一个键都不多（W17.3）。有的时候：顶层的 P2 和 user_action 计数是站长的，
    另加 by_user（每人只有自己的 P2）和 user_chains。P1、S1、S2 与用户无关，只有一份。
    """
    from quantmind.v2.decision_ledger import users as us
    uids = us.list_uids(root)
    if not uids:
        return metrics(main_rows, cal, include_backfilled=include_backfilled)
    ver = us.verify_all(root, cal, main_rows=main_rows, view_rows=view_rows)

    def one(uid: str) -> tuple[dict, list[dict]]:
        rows = us.user_chain(root, uid).read() if uid in ver else []
        # 主链里的用户动作一律算站长的；成员只有自己的链。pv: 动作没有代码，打不了分，不进来（W17.2）
        acts = us.merged_actions(main_rows if uid == us.OWNER else [], [], rows)
        return metrics(main_rows, cal, include_backfilled=include_backfilled, acts=acts), rows

    owner_ok = ver.get(us.OWNER, {"ok": True})["ok"]
    if owner_ok:
        res, _ = one(us.OWNER)
    else:                                             # 站长的链不过：顶层的 P2 不出，其余照出（W17.4）
        res = metrics(main_rows, cal, include_backfilled=include_backfilled, acts={})
        res["counts"]["user_action"] = {"status": "not_computed", "reason": P2_NOT_COMPUTED}
        for h in res["primary"]:
            res["primary"][h]["P2_followed_diff"] = {"status": "not_computed", "reason": P2_NOT_COMPUTED}
    by_user: dict = {}
    for uid in uids:
        v = ver[uid]
        if not v["ok"]:
            by_user[uid] = {"verify_ok": False, "reason": P2_NOT_COMPUTED, "n_events": v["n"]}
            continue
        m, rows = one(uid)
        by_user[uid] = {"verify_ok": True, "n_events": v["n"], "n_void": v.get("n_void", 0),
                        "n_pv_actions": sum(r.get("kind") == "user_action" and str(r.get("item_id", "")).startswith("pv:") for r in rows),
                        "user_action": m["counts"]["user_action"],
                        "P2_followed_diff": {h: m["primary"][h]["P2_followed_diff"] for h in m["primary"]}}
    res["by_user"] = by_user
    res["user_chains"] = {uid: {"n": ver[uid]["n"], "verify_ok": ver[uid]["ok"]} for uid in uids}
    res["notes"] = [*res["notes"], "有按用户的链：顶层的照做差和用户动作计数是站长的（主链里的动作加他自己的链，按时间合并）", NO_CROSS_USER]
    return res
