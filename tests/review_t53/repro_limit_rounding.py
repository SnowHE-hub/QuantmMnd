#!/usr/bin/env python3
"""T-053 repro: quantify the price-limit rounding difference.

The reviewed simulator uses Python ``round(pre * (1 +/- pct), 2)``.  The
exchange (and the T-052 independent cross-check) uses half-up (四舍五入).
This script counts the stock-days in the T-052 W6 window where the two
limits differ, and how many of them change the buy/sell block decision.
It also joins the result with the 12 saved T-052 primary runs' trades.

Writes limit_rounding_mismatch.parquet and limit_rounding_summary.json under
data/line_a_v2/dsh_out/t53/.

Run:
  cd ~/projects/qm-dsh
  PYTHONPATH=/home/lenovo/projects/qm-t035 \\
    /home/lenovo/miniforge3/envs/qm-gpu/bin/python tests/review_t53/repro_limit_rounding.py
"""
from __future__ import annotations

import json
import sys
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import pandas as pd
import pyarrow.dataset as pds

T035 = Path("/home/lenovo/projects/qm-t035")
sys.path.insert(0, str(T035))
from quantmind.line_a.sim_account import limit_pct  # noqa: E402

OUT = Path("/home/lenovo/projects/quantmind/data/line_a_v2/dsh_out/t53")
D52 = Path("/home/lenovo/projects/quantmind/data/line_a_v2/dsh_out/t52")
PANEL = Path("/home/lenovo/projects/quantmind/data/raw/alpha_prices_panel_v6_20261023.parquet")
RUNS = Path("/home/lenovo/projects/quantmind/data/line_a_v2/t052_sim/runs")
START, END = pd.Timestamp("2026-04-23"), pd.Timestamp("2026-10-23")


def half_up(pre: float, pct: float) -> float:
    p = Decimal(str(pre)) * (Decimal(1) + Decimal(str(pct)))
    return float(p.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    cols = ["ts_code", "trade_date", "high", "low", "pre_close"]
    d = pds.dataset(str(PANEL)).to_table(
        columns=cols, filter=(pds.field("trade_date") >= START) & (pds.field("trade_date") <= END)).to_pandas()
    st = pd.read_parquet(D52 / "st_intervals.parquet")
    intervals: dict[str, list[tuple[pd.Timestamp, pd.Timestamp]]] = {}
    for code, s, e in zip(st.ts_code, st.s, st.e):
        intervals.setdefault(code, []).append((pd.Timestamp(s), pd.Timestamp(e)))

    def is_st(code: str, date: pd.Timestamp) -> bool:
        return any(s <= date <= e for s, e in intervals.get(code, ()))

    rows = []
    for code, date, hi, lo, pre in zip(d.ts_code, d.trade_date, d.high, d.low, d.pre_close):
        if not (pre and pre > 0 and pd.notna(hi) and pd.notna(lo)):
            continue
        date = pd.Timestamp(date)
        pct = limit_pct(code, date, is_st(code, date))
        up_py = round(float(pre) * (1 + pct), 2)
        dn_py = round(float(pre) * (1 - pct), 2)
        up_true = half_up(float(pre), pct)
        dn_true = half_up(float(pre), -pct)
        rows.append((code, date, pct, pre, hi, lo, up_py, up_true, dn_py, dn_true))
    x = pd.DataFrame(rows, columns=["ticker", "date", "pct", "pre", "hi", "lo",
                                    "up_py", "up_true", "dn_py", "dn_true"])
    x["buy_false_block"] = (x.hi == x.up_py) & (x.up_py < x.up_true)
    x["buy_false_allow"] = (x.hi == x.up_true) & (x.up_py > x.up_true)
    x["sell_false_block"] = (x.lo == x.dn_py) & (x.dn_py > x.dn_true)
    x["sell_false_allow"] = (x.lo == x.dn_true) & (x.dn_py < x.dn_true)
    x.to_parquet(OUT / "limit_rounding_mismatch.parquet")

    res = {"rows": len(x), "up_mismatch": int((x.up_py != x.up_true).sum()),
           "dn_mismatch": int((x.dn_py != x.dn_true).sum()),
           "buy_false_block": int(x.buy_false_block.sum()),
           "buy_false_allow": int(x.buy_false_allow.sum()),
           "sell_false_block": int(x.sell_false_block.sum()),
           "sell_false_allow": int(x.sell_false_allow.sum())}
    allow = x[x.sell_false_allow][["ticker", "date"]]
    block = x[x.buy_false_block][["ticker", "date"]]
    hits = {"sell": 0, "buy": 0}
    for f in sorted(RUNS.rglob("trades.parquet")):
        tr = pd.read_parquet(f)
        tr["date"] = pd.to_datetime(tr["date"])
        hits["sell"] += len(tr[tr.side == "sell"].merge(allow, on=["ticker", "date"], how="inner"))
        hits["buy"] += len(tr[tr.side == "buy"].merge(block, on=["ticker", "date"], how="inner"))
    res["primary_sell_fills_on_false_allow"] = hits["sell"]
    res["primary_buy_fills_on_false_block"] = hits["buy"]
    (OUT / "limit_rounding_summary.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
    print(json.dumps(res, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
