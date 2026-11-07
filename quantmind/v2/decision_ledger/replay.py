"""回放验证：T-052 W6 10 万账户的 88 笔成交 + 24 条大脑标记（预登记第 9 节）.

写到独立的链 decision_ledger/replay_t052/，不进主链。冻结时刻是真实当前时间，所以每条都是 backfilled=true。
样本小，且这段行情在方法选择时看过：只证明管线能归因，不证明任何增益。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pandas as pd

from quantmind.v2.decision_ledger.chain import Chain
from quantmind.v2.decision_ledger.freeze import BRAIN_SIDE, OUT, code_version, make_item
from quantmind.v2.decision_ledger.report import UNRECORDED, cell, load, metrics, user_status
from quantmind.v2.decision_ledger.score import HORIZONS, ScoreDeps, score_all
from quantmind.v2.decision_ledger.timing import Calendar, iso, utcnow

SECTION_FILLS, SECTION_FLAGS = "t052_fills", "brain_flags"
CAVEAT = ("T-052 是模拟成交，24 条标记也只有 3 个决策日；样本小，这段行情在选方法时看过，都是事后补建（backfilled=true）。"
          "这里只证明账本能把动作、理由和结果接起来，不证明任何增益。")


def _reason_group(r: str) -> str:
    return "调仓新进" if r.startswith("调仓新进") else "调仓加仓" if r.startswith("调仓加仓") else "跌出目标" if r.startswith("跌出目标") else "其他"


def fill_items(trades: pd.DataFrame, daily: pd.DataFrame, cal: Calendar) -> dict:
    """decided → items。每笔成交一条；比例 = 成交额 / 决策日总资产，金额不落盘。"""
    eq = dict(zip(pd.to_datetime(daily["date"]).dt.strftime("%Y-%m-%d"), daily["equity"], strict=True))
    t = trades.copy()
    t["d"] = pd.to_datetime(t["decided"]).dt.strftime("%Y-%m-%d")
    t["f"] = pd.to_datetime(t["date"]).dt.strftime("%Y-%m-%d")
    out: dict = {}
    for r in t.sort_values(["d", "f", "ticker", "side"]).itertuples():
        side = "buy" if r.side == "buy" else "sell"
        e = eq.get(r.d)
        out.setdefault(r.d, []).append(make_item(
            r.d, SECTION_FILLS, r.ticker, side, side, side, name=r.name, rationale=r.reason, evidence_ids=[f"t052:W6:{r.f}:{r.ticker}"],
            suffix=r.f, fill_date=r.f, fill_lag_td=cal.index(r.f) - cal.index(r.d), ratio=None if not e else round(float(r.gross) / float(e), 6),
            reason_group=_reason_group(r.reason)))
    return out


def flag_items(flags: list[dict]) -> dict:
    out: dict = {}
    for i, f in enumerate(flags):
        d = f["as_of"]
        out.setdefault(d, []).append(make_item(d, SECTION_FLAGS, f["ticker"], f["action"], *BRAIN_SIDE[f["action"]], rationale=f.get("reason"),
                                               confidence=f.get("confidence"), evidence_ids=f.get("evidence_ids") or [], suffix=str(i),
                                               reason_group=f["action"]))
    return out


def _freeze(chain: Chain, cal: Calendar, section: str, by_day: dict, source: dict) -> None:
    done = {r["key"] for r in chain.read() if r["kind"] == "freeze"}
    ver = code_version()
    for d in sorted(by_day):
        if f"freeze:{d}:{section}" in done:
            continue
        chain.append({"kind": "freeze", "key": f"freeze:{d}:{section}", "decision_date": d, "section": section, "status": "ok",
                      "next_session": cal.next_session(d), "result_visible_at": iso(cal.result_visible_at(d)), "computed_at_freeze": False,
                      "shown_to_user": False, "code_version": ver, "source_mode": "replay", "source": source, "items": by_day[d], "context": {}})


def forward_check(events: list[dict], deps: ScoreDeps) -> dict:
    """买入类逐条和 api_analytics.forward 核对收益。"""
    items, scored, _ = load(events)
    rows = [r for r in scored if items[r["item_id"]]["trade_side"] == "buy" and r["status"] == "ok"]
    worst, n = 0.0, 0
    for (d, h), g in pd.DataFrame(rows).groupby(["decision_date", "h"]) if rows else []:
        tick = sorted({items[i]["ticker"] for i in g["item_id"]})
        fw = {x["ticker"]: x for x in deps.forward_fn(tick, d, (int(h),), [])["rows"]}
        for r in g.itertuples():
            v = fw[items[r.item_id]["ticker"]].get(f"ret_{h}")
            if v is None:
                continue
            worst, n = max(worst, abs(v - r.ret)), n + 1
    return {"n": n, "max_abs_diff": worst}


def attribution(events: list[dict]) -> dict:
    """按段、理由组、持有期汇总；同样遵守不足 30 笔只计数。"""
    items, scored, acts = load(events)
    tab: dict = {}
    for r in scored:
        it = items[r["item_id"]]
        tab.setdefault(f"{it['section']}/{it['reason_group']}", {}).setdefault(str(r["h"]), []).append(r | {"decision_date": it["decision_date"]})
    out: dict = {}
    for g, by_h in sorted(tab.items()):
        out[g] = {h: {"status": dict(pd.Series([x["status"] for x in rs]).value_counts()),
                      "ex_hs300": cell([x for x in rs if x["status"] == "ok"], "ex_hs300"),
                      "ex_pool": cell([x for x in rs if x["status"] == "ok"], "ex_pool"),
                      "ex_industry": cell([x for x in rs if x["status"] == "ok"], "ex_industry"),
                      "mae": cell([x for x in rs if x["status"] == "ok"], "mae")} for h, rs in sorted(by_h.items(), key=lambda kv: int(kv[0]))}
    return out


def trace_rows(events: list[dict]) -> list[dict]:
    """每条决策一行：动作、理由、三个持有期的状态与结果，到不了就写 pending。"""
    items, scored, acts = load(events)
    by: dict = {}
    for r in scored:
        by.setdefault(r["item_id"], {})[r["h"]] = r
    out = []
    for iid, it in sorted(items.items()):
        row = {"item_id": iid, "action": it["action"], "side_class": it["side_class"], "rationale": it["rationale"], "backfilled": it["backfilled"],
               "user_action": user_status(iid, acts)}
        for h in HORIZONS:
            x = by.get(iid, {}).get(h)
            row[f"h{h}"] = {"status": "pending"} if x is None else {k: x[k] for k in ("status", "ret", "ex_hs300", "ex_pool", "ex_industry", "mae", "note")}
        out.append(row)
    return out


def run(root: Path, *, out: Path = OUT, deps: ScoreDeps | None = None, cal: Calendar | None = None, clock=utcnow) -> dict:
    cal = cal or Calendar.load()
    deps = deps or ScoreDeps()
    led = out / "ledger/t052_W6_100000"
    trades = pd.read_parquet(led / "trades.parquet")
    daily = pd.read_parquet(led / "daily.parquet", columns=["date", "equity"])
    flags = [json.loads(x) for x in (out / "brain/flags_ledger.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    chain = Chain(root, clock)
    sha = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()  # noqa: E731
    _freeze(chain, cal, SECTION_FILLS, fill_items(trades, daily, cal), {"kind": "file", "path": "ledger/t052_W6/trades.parquet", "sha256": sha(led / "trades.parquet")})
    _freeze(chain, cal, SECTION_FLAGS, flag_items(flags), {"kind": "file", "path": "brain/flags_ledger.jsonl", "sha256": sha(out / "brain/flags_ledger.jsonl")})
    sc = score_all(chain, cal, deps)
    ev = chain.read()
    items, scored, acts = load(ev)
    ver = chain.verify(cal)
    res = {"caveat": CAVEAT, "n_fills_input": len(trades), "n_flags_input": len(flags),
           "n_items": len(items), "n_items_fills": sum(v["section"] == SECTION_FILLS for v in items.values()),
           "n_items_flags": sum(v["section"] == SECTION_FLAGS for v in items.values()),
           "all_backfilled": all(v["backfilled"] for v in items.values()), "chain_verify": {k: ver[k] for k in ("ok", "n", "errors", "warnings")},
           "score_run": sc, "forward_check": forward_check(ev, deps),
           "user_action": dict(pd.Series([user_status(k, acts) for k in items]).value_counts()) if items else {UNRECORDED: 0},
           "attribution": attribution(ev), "metrics": metrics(ev, cal, include_backfilled=True, dedupe=False),
           "trace": trace_rows(ev)}
    return json.loads(json.dumps(res, ensure_ascii=False, default=lambda o: o.item() if hasattr(o, "item") else str(o)))
