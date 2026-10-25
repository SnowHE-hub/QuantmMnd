"""quantmind.v2.exits.sanity — 描述性冒烟：用 T-052 W6 10 万元模拟账户的成交流水当作持仓账本.

1. 口径核对：把 data/line_a_v2/ledger/t052_W6_100000/trades.parquet 转成持仓流水，用 holdings.valuation 重放
   （分红送转从数据湖 dividend 快照自动处理），和 ledger 的 positions.parquet 逐日逐只比较股数、持仓成本、建仓以来分红、
   T+1 可卖股数，和 trades 的已实现盈亏比较；
2. 在几个日期上跑全部规则与诊断，统计动作分布、触发的规则、数据不足的规则，并列出每只持仓的动作与理由。
只是描述规则在真实持仓上的表现，不评估效果（效果评估属于 Gamma 的预登记赛马，不在这里看事后收益）。
结果写到 data/line_a_v2/v2/exits/sanity_t052/<运行时间戳>/（每次一个新子目录，不覆盖以前的结果）。
用法：PYTHONPATH=. python -m quantmind.v2.exits.sanity --dates 2026-07-28,2026-09-22,2026-10-23
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from quantmind.v2.exits.schema import clean

ROOT = Path("/home/lenovo/projects/quantmind")
LEDGER = ROOT / "data/line_a_v2/ledger/t052_W6_100000"
OUT = ROOT / "data/line_a_v2/v2/exits/sanity_t052"


def ledger_txns(trades: pd.DataFrame) -> dict[str, list[dict]]:
    """ledger 的逐笔成交 → 持仓流水。买入费用 = 佣金 + 过户费 + 滑点；卖出费用另加印花税；红利税由重放按持有期补扣（不重复计）。"""
    t = trades.copy()
    t["date"] = pd.to_datetime(t["date"])
    out: dict[str, list[dict]] = {}
    for i, r in enumerate(t.sort_values("date", kind="mergesort").itertuples(), start=1):
        fees = float(r.commission + r.transfer + r.slippage + (r.stamp if r.side != "buy" else 0.0))
        out.setdefault(r.ticker, []).append({"id": i, "type": "buy" if r.side == "buy" else "sell", "ticker": r.ticker,
                                             "trade_date": str(r.date.date()), "price": float(r.price),
                                             "shares": float(r.shares), "fees": fees, "lot_id": None})
    return out


def reconcile(ref, prices, txns: dict, positions: pd.DataFrame, trades: pd.DataFrame) -> dict:
    from quantmind.v2.holdings.valuation import replay, value_account
    pos = positions.copy()
    pos["date"] = pd.to_datetime(pos["date"])
    diffs = []
    for d, g in pos.groupby("date"):
        v = value_account({t: [x for x in tx if pd.Timestamp(x["trade_date"]) <= d] for t, tx in txns.items()}, d, prices, ref)
        mine = {r["ticker"]: r for r in v["positions"]}
        for r in g.itertuples():
            m = mine.get(r.ticker)
            if m is None:
                diffs.append({"date": str(d.date()), "ticker": r.ticker, "missing": True})
                continue
            diffs.append({"date": str(d.date()), "ticker": r.ticker, "shares": m["shares"] - r.shares,
                          "cost_basis": m["cost_basis"] - r.cost_basis, "dividends": m["dividends_since_open"] - r.dividends,
                          "available": m["sellable_today"] - r.available})
        extra = set(mine) - set(g["ticker"])
        diffs += [{"date": str(d.date()), "ticker": t, "extra": True} for t in extra]
    df = pd.DataFrame(diffs)
    real = {}
    tr = trades[trades["side"] != "buy"].groupby("ticker")["realized_pnl"].sum()
    for t, tx in txns.items():
        st = replay(t, tx, ref.corporate_actions(t))
        real[t] = st.realized_pnl - float(tr.get(t, 0.0))
    num = [c for c in ("shares", "cost_basis", "dividends", "available") if c in df]
    return {"n_rows": int(len(df)), "n_dates": int(pos["date"].nunique()),
            "missing": int(df.get("missing", pd.Series(dtype=bool)).fillna(False).sum()) if "missing" in df else 0,
            "extra": int(df.get("extra", pd.Series(dtype=bool)).fillna(False).sum()) if "extra" in df else 0,
            "max_abs": {c: float(df[c].abs().max()) for c in num},
            "realized_pnl_max_abs": float(max((abs(x) for x in real.values()), default=0.0)),
            "n_corporate_actions": int(sum(len(replay(t, tx, ref.corporate_actions(t)).actions) for t, tx in txns.items()))}


def run(dates: list[str]) -> dict:
    from quantmind.v2.exits.config import load_config
    from quantmind.v2.exits.context import Deps
    from quantmind.v2.exits.diagnose import diagnose_valuation
    from quantmind.v2.holdings.prices import WidePrices
    from quantmind.v2.holdings.refdata import load_refdata
    from quantmind.v2.holdings.valuation import value_account
    ref = load_refdata()
    trades = pd.read_parquet(LEDGER / "trades.parquet")
    positions = pd.read_parquet(LEDGER / "positions.parquet")
    daily = pd.read_parquet(LEDGER / "daily.parquet")
    daily["date"] = pd.to_datetime(daily["date"])
    meta = json.loads((LEDGER / "meta.json").read_text(encoding="utf-8"))
    txns = ledger_txns(trades)
    cfg = load_config(style="均衡")
    deps = Deps.default(cfg, ref=ref)
    rec = reconcile(ref, WidePrices.from_market(), txns, positions, trades)
    print("reconcile", json.dumps(rec, ensure_ascii=False), flush=True)
    od = out_dir()
    print("out", od, flush=True)
    out = {"ledger": str(LEDGER), "ledger_checks": meta.get("checks"), "reconcile": rec, "config_version": cfg.get("version"),
           "dates": {}}
    for ds in dates:
        d = pd.Timestamp(ds)
        prices = deps.prices_fn(d)
        v = value_account({t: [x for x in tx if pd.Timestamp(x["trade_date"]) <= d] for t, tx in txns.items()}, d, prices, ref)
        eq = daily.loc[daily["date"] == d, "equity"]
        acct = {"name": meta["account"], "style_preference": "均衡", "boards": ["MAIN", "CHINEXT"],
                "capital": float(eq.iloc[0]) if len(eq) else None}
        res = diagnose_valuation(v, acct, d, cfg, deps)
        (od / f"{ds}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        trig = Counter(r for h in res["holdings"] for r in (x["rule_id"] for x in h["all_triggered"]))
        insuf = Counter(x["rule_id"] for h in res["holdings"] for x in h["rules"] if x["status"] == "insufficient_data")
        out["dates"][ds] = {"n_positions": len(res["holdings"]), "actions": res["summary"], "rules_triggered": dict(trig),
                            "rules_insufficient": dict(insuf), "regime": res["meta"].get("regime"),
                            "scores": {k: res["meta"]["scores"].get(k) for k in ("score_date", "source", "status")},
                            "expected_map": res["meta"].get("expected_map"), "candidates": res["meta"].get("candidates"),
                            "event_sources": res["meta"].get("event_sources"),
                            "rows": [{"ticker": h["ticker"], "name": h["name"], "action": h["action"],
                                      "unrealized_pct": h["position"]["unrealized_pct"],
                                      "holding_td": h["position"]["holding_trading_days"],
                                      "score_pct": (h.get("score") or {}).get("pct"), "rules": h["triggered_rules"],
                                      "reason": h["reason"][:200]} for h in res["holdings"]]}
        print(ds, json.dumps(out["dates"][ds]["actions"], ensure_ascii=False), dict(trig), flush=True)
    (od / "summary.json").write_text(json.dumps(clean(out), ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return out | {"out_dir": str(od)}


def out_dir(base: Path = OUT) -> Path:
    """每次运行一个新的时间戳子目录（sanity_t052/<YYYYmmdd-HHMMSS>/），不覆盖以前的结果；同一秒重复运行加序号。"""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    d, k = base / stamp, 1
    while d.exists():
        d, k = base / f"{stamp}-{k}", k + 1
    d.mkdir(parents=True)
    return d


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dates", required=True)
    a = ap.parse_args()
    np.seterr(all="ignore")
    run([x.strip() for x in a.dates.split(",") if x.strip()])


if __name__ == "__main__":
    main()
