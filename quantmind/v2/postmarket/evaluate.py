"""quantmind.v2.postmarket.evaluate — 昨日建议对错、各维 / 各 Agent 命中率（描述性、样本小、不作策略判定，不据此改任何规则）.

事后收益一律用 quantmind.line_a.api_analytics.forward（/api/forward 同一个函数）：T 日收盘出建议 → T+1 开盘复权买入 →
第 h 个交易日收盘；入场日停牌或开盘涨停记为无法成交、不评价；超额 = 个股 − 研究池等权。"对"的口径登记在 postmarket.yaml。
样本数小于 min_n 时只给计数、不给比率。
"""
from __future__ import annotations

import pandas as pd

SELL = ("分批止盈", "止损卖出", "逻辑证伪清仓")
KEEP = ("坚定持有", "弱转强加仓")
DISCLAIMER = "描述性统计，样本小，不作策略判定，不据此调整任何规则"


def _excess(fw: dict, t: str, h: int) -> tuple[float | None, str]:
    r = next((x for x in fw["rows"] if x["ticker"] == t), None)
    if r is None:
        return None, "无事后收益"
    v = r.get(f"excess_pool_{h}")
    return v, r["status"] if v is None else "ok"


def rate(hits: int, n: int, min_n: int) -> dict:
    return {"n": n, "hits": hits, "rate": (hits / n) if n >= min_n and n else None,
            "note": None if n >= min_n else f"样本 {n} < {min_n}，只给计数"}


def judge_action(action: str, ex: float | None, ex_cand: float | None = None) -> bool | None:
    if ex is None:
        return None
    if action in SELL:
        return ex < 0
    if action in KEEP:
        return ex >= 0
    if action == "换股调仓":
        return None if ex_cand is None else (ex_cand - ex) > 0
    return None


def evaluate_actions(items: list[dict], fw: dict, h: int, min_n: int, source: str) -> dict:
    """items：[{ticker, action, candidate?}]；fw：forward(全部相关代码, 决策日, (h,))。"""
    rows, hits, n = [], 0, 0
    for it in items:
        ex, st = _excess(fw, it["ticker"], h)
        exc = _excess(fw, it["candidate"], h)[0] if it.get("candidate") else None
        ok = judge_action(it["action"], ex, exc)
        rows.append({"ticker": it["ticker"], "action": it["action"], "candidate": it.get("candidate"),
                     "excess_pool": ex, "candidate_excess_pool": exc, "status": st, "correct": ok})
        if ok is not None:
            n += 1
            hits += int(ok)
    return {"source": source, "horizon_td": h, "decided": fw["meta"]["as_of"], "entry_date": fw["meta"].get("entry_date"),
            "exit_date": (fw.get("benchmarks", {}).get(str(h)) or {}).get("exit_date"), "rows": rows,
            "summary": rate(hits, n, min_n), "convention": fw["meta"].get("convention"), "disclaimer": DISCLAIMER}


def evaluate_orders(orders: list[dict], fw: dict, h: int, min_n: int) -> dict:
    items = [{"ticker": o["ticker"], "action": "分批止盈" if o["side"] == "sell" else "坚定持有", "side": o["side"]} for o in orders]
    out = evaluate_actions(items, fw, h, min_n, "正式日报委托")
    for r, o in zip(out["rows"], orders, strict=True):
        r["action"] = o["side"]
        r["correct"] = None if r["excess_pool"] is None else (r["excess_pool"] > 0 if o["side"] == "buy" else r["excess_pool"] < 0)
    hits = [r["correct"] for r in out["rows"] if r["correct"] is not None]
    out["summary"] = rate(sum(hits), len(hits), min_n)
    return out


def pillar_hits(scores: pd.DataFrame, fw: dict, h: int, top: int, min_n: int) -> list[dict]:
    """各维前 1/top 的股票：事后超额 > 0 的比例，和研究池全体的基准比例比较。"""
    ex = {r["ticker"]: r.get(f"excess_pool_{h}") for r in fw["rows"] if r.get(f"excess_pool_{h}") is not None}
    pool = scores[scores["in_pool"]] if "in_pool" in scores else scores
    pool = pool[pool.index.isin(list(ex))]
    base_hits = sum(1 for t in pool.index if ex[t] > 0)
    base = rate(base_hits, len(pool), min_n)
    out = []
    from quantmind.v2.pillars.spec import PILLAR_CN, PILLARS
    for col, name in [("composite_eqw", "综合（等权）")] + [(f"score_{p}", PILLAR_CN[p]) for p in PILLARS]:
        if col not in pool:
            continue
        s = pool[col].dropna()
        k = max(1, len(s) // top)
        sel = s.sort_values(ascending=False).head(k).index
        hits = sum(1 for t in sel if ex[t] > 0)
        r = rate(hits, len(sel), min_n)
        r.update(pillar=name, column=col, base_rate=base["rate"], base_n=base["n"],
                 lift=(r["rate"] - base["rate"]) if r["rate"] is not None and base["rate"] is not None else None)
        out.append(r)
    return out


def f7_rates(claims: pd.DataFrame | None, min_n: int) -> list[dict] | dict:
    """各研究角色（A1–A6）声明的代码核验通过率（verified / minor_mismatch）。"""
    if claims is None or claims.empty:
        return {"status": "missing", "reason": "当天没有 F7 声明记录"}
    role = claims["ref"].astype(str).str.split(":").str[0]
    out = []
    for r, g in claims.groupby(role):
        ok = int(g["check"].isin(["verified", "minor_mismatch"]).sum())
        out.append({"role": r, **rate(ok, len(g), min_n), "by_check": {k: int(v) for k, v in g["check"].value_counts().items()}})
    return out
