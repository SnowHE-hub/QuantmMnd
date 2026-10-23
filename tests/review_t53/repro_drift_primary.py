#!/usr/bin/env python3
"""T-053 repro: measure the effect of SimConfig.drift_band (default 0.5) on the
three T-052 primary configurations.

Reads the same read-only inputs as the T-052 grid (prices panel + dsh_out/t52
signal files) and runs the reviewed simulator twice per AUM: drift_band=0.5
(the production default) and 0.0 (the T-052.md "equal weight" reading / the
setting used by validate_engine.py).  Writes JSON + nav/trades to
data/line_a_v2/dsh_out/t53/.

Run:
  cd ~/projects/qm-dsh
  PYTHONPATH=/home/lenovo/projects/qm-t035 \\
    /home/lenovo/miniforge3/envs/qm-gpu/bin/python tests/review_t53/repro_drift_primary.py
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pandas as pd
import pyarrow.dataset as pds

T035 = Path("/home/lenovo/projects/qm-t035")
sys.path.insert(0, str(T035))
from quantmind.line_a.sim_account import AccountSimulator, Market, SimConfig  # noqa: E402

OUT = Path("/home/lenovo/projects/quantmind/data/line_a_v2/dsh_out/t53")
D52 = Path("/home/lenovo/projects/quantmind/data/line_a_v2/dsh_out/t52")
PANEL = Path("/home/lenovo/projects/quantmind/data/raw/alpha_prices_panel_v6_20261023.parquet")
START, END = pd.Timestamp("2026-04-23"), pd.Timestamp("2026-10-23")
ALL = frozenset({"MAIN", "CHINEXT", "STAR", "BSE"})
SMALL = frozenset({"MAIN", "CHINEXT"})


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    cols = ["ts_code", "trade_date", "open", "high", "low", "close", "pre_close", "vol", "amount", "adj_factor"]
    px = pds.dataset(str(PANEL)).to_table(
        columns=cols, filter=pds.field("trade_date") >= START - pd.Timedelta(days=150)).to_pandas()
    market = Market(px, START, END)
    scores = pd.read_parquet(D52 / "ens20_scores.parquet")
    amihud = pd.read_parquet(D52 / "amihud.parquet").set_index(["as_of", "ticker"])
    dividends = pd.read_parquet(D52 / "dividends.parquet")
    st = pd.read_parquet(D52 / "st_intervals.parquet")

    out: dict[str, dict] = {}
    for aum, n, boards, label in [
        (1e5, 10, SMALL, "10w_n10"),
        (1e6, 30, ALL, "100w_n30"),
        (1e7, 100, ALL, "1000w_n100"),
    ]:
        for band in (0.5, 0.0):
            t0 = time.time()
            cfg = SimConfig(aum=aum, top_n=n, rebalance_step=4, buffer_mult=2.0, exec_price="open",
                            boards=boards, drift_band=band)
            r = AccountSimulator(scores, market, cfg, start=START, end=END, amihud=amihud,
                                 dividends=dividends, st_intervals=st).run()
            s = r["summary"]
            key = f"{label}_band{band}"
            out[key] = {"total_return": s["total_return"], "excess": s["excess_vs_pool"],
                        "maxdd": s["max_drawdown"], "avg_cash": s["avg_cash_share"],
                        "n_trades": s["n_trades"], "cost_total": s["cost_total"],
                        "turnover": s["turnover_x"], "secs": round(time.time() - t0, 1),
                        "rejects": r["rejects"]["reason"].value_counts().to_dict() if len(r["rejects"]) else {}}
            print(key, out[key], flush=True)
            r["nav"][["equity", "cash"]].to_parquet(OUT / f"nav_{key}.parquet")
            r["trades"].to_parquet(OUT / f"trades_{key}.parquet")
    (OUT / "drift_primary_all.json").write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str))


if __name__ == "__main__":
    main()
