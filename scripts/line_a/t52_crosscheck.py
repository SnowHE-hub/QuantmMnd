#!/usr/bin/env python3
"""T-052 independent cross-check of the A-share share-counting simulated account.

This script is an *independent* re-implementation of the configuration written
in ``C:\\Users\\lenovo\\dsh_worker\\tasks\\t52_crosscheck.md``.  It deliberately
does not import or read the production engine (``quantmind/line_a/sim_account.py``)
or its evidence/tests.

Inputs (read-only)
------------------
``data/line_a_v2/dsh_out/t52/``
    ens20_scores.parquet, amihud.parquet, dividends.parquet, st_intervals.parquet
``data/raw/alpha_prices_panel_v6_20261023.parquet``
    only rows with ``trade_date >= 2025-11-01`` are read (pyarrow filter).

Outputs (written to ``data/line_a_v2/dsh_out/t52/`` by default)
---------------------------------------------------------------
dsh_trades.parquet, dsh_nav.parquet, dsh_summary.json

Rules implemented literally from the task text; the few points where the text
is ambiguous are listed in ``NOTES`` below and in the summary JSON.

Usage
-----
    PYTHONPATH=. /home/lenovo/miniforge3/envs/qm-gpu/bin/python \
        scripts/line_a/t52_crosscheck.py
"""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

# ---------------------------------------------------------------------------
# configuration (from the task text)
# ---------------------------------------------------------------------------
INITIAL_CASH = 100_000.0
N_POSITIONS = 10
BUFFER_TOP = 20
REBALANCE_STEP = 4          # take decision indices 0, 4, 8, ...
TOP_ADV = 1500
SIM_START = pd.Timestamp("2026-04-23")
SIM_END = pd.Timestamp("2026-10-23")
PANEL_START = datetime(2025, 11, 1)

# fees / slippage
COMMISSION_RATE = 0.00025
COMMISSION_MIN = 5.0
TRANSFER_RATE = 0.00001
STAMP_RATE = 0.0005
SLIP_LOW = 0.0005
SLIP_MID = 0.0015
SLIP_HIGH = 0.0030
SLIP_MISSING = 0.0030

# ST limit regime switch for main-board names
ST_MAIN_SWITCH = pd.Timestamp("2026-07-06")

DEFAULT_DATA_DIR = Path("/home/lenovo/projects/quantmind/data/line_a_v2/dsh_out/t52")
DEFAULT_PANEL = Path(
    "/home/lenovo/projects/quantmind/data/raw/alpha_prices_panel_v6_20261023.parquet"
)

NOTES = [
    "adv20 top-1500 is ranked market-wide (all stocks with >=10 valid amount "
    "days), following the project's PIT universe convention; the board filter "
    "is applied afterwards, so fewer than 1500 names remain eligible.",
    "The 'one-line limit' clause is applied literally: buy blocked when "
    "high == low > pre_close, sell blocked when high == low < pre_close, in "
    "addition to the high >= limit-up / low <= limit-down tests.",
    "Duplicate (ts_code, ex_date) dividend rows are collapsed keeping the "
    "largest cash and the largest stock dividend; the raw file has 1393 such "
    "groups (most are exact duplicates, 31 differ in value).",
    "Bonus shares are applied literally as shares * (1 + stk_div); a "
    "fractional lot is therefore possible and is sold as an odd lot when the "
    "position is closed.",
    "The amihud percentile is an average-rank percentile computed inside the "
    "set target union holdings on the decision day; missing amihud -> 30bp.",
    "Trade 'cost' is the all-in cash cost of that fill: commission + transfer "
    "fee + stamp tax + slippage + dividend tax (sell only).",
    "Buy orders unfilled at the next decision day are counted in "
    "rejected['buy_expired_unfilled'] and discarded.",
    "Nav is reported for every trading day from 2026-04-23 (all cash) through "
    "2026-10-23, although the first decision is 2026-04-29.",
]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def limit_price(pre_close: float, pct: float) -> float:
    """China A-share price limit: round half up to 0.01."""
    p = Decimal(str(pre_close)) * (Decimal(1) + Decimal(str(pct)))
    return float(p.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def board_ok(ticker: str) -> bool:
    """Only main board (60/00) and ChiNext (30); no STAR (68) or BSE (92/4/8)."""
    return ticker.startswith(("60", "00", "30"))


def is_chinext(ticker: str) -> bool:
    return ticker.startswith("30")


def load_intervals(path: Path) -> dict[str, list[tuple[pd.Timestamp, pd.Timestamp]]]:
    df = pd.read_parquet(path, columns=["ts_code", "s", "e"])
    out: dict[str, list[tuple[pd.Timestamp, pd.Timestamp]]] = {}
    for code, s, e in zip(df["ts_code"], df["s"], df["e"]):
        out.setdefault(str(code), []).append((pd.Timestamp(s), pd.Timestamp(e)))
    return out


def is_st(
    intervals: dict[str, list[tuple[pd.Timestamp, pd.Timestamp]]],
    ticker: str,
    date: pd.Timestamp,
) -> bool:
    for s, e in intervals.get(ticker, ()):
        if s <= date <= e:
            return True
    return False


def load_dividends(path: Path) -> dict[tuple[str, pd.Timestamp], tuple[float, float]]:
    """(ticker, ex_date) -> (cash per share pre-tax, stock dividend per share)."""
    df = pd.read_parquet(path, columns=["ts_code", "ex_date", "cash_div_tax", "stk_div"])
    df = df[df["ex_date"].notna()].copy()
    df["cash"] = pd.to_numeric(df["cash_div_tax"], errors="coerce").fillna(0.0)
    df["stk"] = pd.to_numeric(df["stk_div"], errors="coerce").fillna(0.0)
    # Collapse duplicated rows.  Exact duplicates dominate; for the handful of
    # conflicting groups use the maximum component (see NOTES).
    g = df.groupby(["ts_code", "ex_date"], sort=False)[["cash", "stk"]].max()
    out: dict[tuple[str, pd.Timestamp], tuple[float, float]] = {}
    for (code, ex), row in g.iterrows():
        out[(str(code), pd.Timestamp(str(ex)))] = (float(row["cash"]), float(row["stk"]))
    return out


def load_scores(path: Path) -> dict[pd.Timestamp, pd.Series]:
    df = pd.read_parquet(path, columns=["as_of", "ticker", "score"])
    out = {}
    for d, g in df.groupby("as_of", sort=True):
        out[pd.Timestamp(d)] = g.set_index("ticker")["score"].astype(float)
    return out


def load_amihud(path: Path, dates: set[pd.Timestamp]) -> dict[pd.Timestamp, pd.Series]:
    df = pd.read_parquet(path, columns=["as_of", "ticker", "amihud_illiquidity"])
    df = df[df["as_of"].isin(dates)]
    out = {}
    for d, g in df.groupby("as_of", sort=True):
        out[pd.Timestamp(d)] = g.set_index("ticker")["amihud_illiquidity"].astype(float)
    return out


def prepare_daily(panel: pd.DataFrame, start: pd.Timestamp) -> dict[pd.Timestamp, dict]:
    """date -> {ticker: (open, high, low, close, pre_close, vol)}."""
    sub = panel[panel["trade_date"] >= start]
    daily: dict[pd.Timestamp, dict] = {}
    for d, g in sub.groupby("trade_date", sort=True):
        rows = {}
        for tk, o, h, low, c, pc, v in g[
            ["ts_code", "open", "high", "low", "close", "pre_close", "vol"]
        ].itertuples(index=False, name=None):
            rows[str(tk)] = (float(o), float(h), float(low), float(c), float(pc), float(v))
        daily[pd.Timestamp(d)] = rows
    return daily


def build_candidates(
    panel_amt: pd.DataFrame,
    scores: dict[pd.Timestamp, pd.Series],
    decision_dates: list[pd.Timestamp],
) -> dict[pd.Timestamp, pd.Series]:
    """Per decision day: score Series sorted desc, already filtered."""
    cal = np.array(sorted(panel_amt["trade_date"].unique()))
    out: dict[pd.Timestamp, pd.Series] = {}
    for d in decision_dates:
        i = int(np.searchsorted(cal, np.datetime64(d)))
        w20 = cal[max(0, i - 19) : i + 1]
        w10 = cal[max(0, i - 9) : i + 1]
        sub = panel_amt[panel_amt["trade_date"].isin(w20)]
        g = sub.groupby("ts_code")["amount"].agg(["size", "mean"])
        n10 = (
            panel_amt[panel_amt["trade_date"].isin(w10)]
            .groupby("ts_code")
            .size()
        )
        eligible = g[g["size"] >= 10].sort_values("mean", ascending=False, kind="mergesort")
        top = set(eligible.index[:TOP_ADV])
        sc = scores[d]
        n10 = n10.reindex(sc.index).fillna(0)
        mask = (
            (n10 >= 1).to_numpy()
            & np.array([board_ok(t) for t in sc.index], dtype=bool)
            & sc.index.isin(top)
        )
        cand = sc[mask].sort_values(ascending=False, kind="mergesort")
        out[d] = cand
    return out


# ---------------------------------------------------------------------------
# simulation
# ---------------------------------------------------------------------------
@dataclass
class Position:
    shares: float
    first_buy: pd.Timestamp
    untaxed_div: float = 0.0


class Simulator:
    def __init__(
        self,
        daily: dict[pd.Timestamp, dict],
        cal: pd.DatetimeIndex,
        decisions: list[pd.Timestamp],
        candidates: dict[pd.Timestamp, pd.Series],
        amihud: dict[pd.Timestamp, pd.Series],
        dividends: dict[tuple[str, pd.Timestamp], tuple[float, float]],
        st_intervals: dict[str, list[tuple[pd.Timestamp, pd.Timestamp]]],
        verbose: bool = False,
    ) -> None:
        self.daily = daily
        self.cal = cal
        self.decisions = decisions
        self.decision_set = set(decisions)
        self.candidates = candidates
        self.amihud = amihud
        self.dividends = dividends
        self.st_intervals = st_intervals
        self.verbose = verbose

        self.cash = INITIAL_CASH
        self.positions: dict[str, Position] = {}
        self.last_close: dict[str, float] = {}
        self.buys: list[dict] = []
        self.sells: list[dict] = []

        self.trades: list[dict] = []
        self.nav: list[dict] = []
        self.fees = {
            "commission": 0.0,
            "transfer_fee": 0.0,
            "stamp_tax": 0.0,
            "slippage": 0.0,
            "dividend_tax": 0.0,
        }
        self.rejects = {
            "buy_no_trade_record": 0,
            "sell_no_trade_record": 0,
            "buy_limit_up": 0,
            "sell_limit_down": 0,
            "buy_lot_too_small": 0,
            "buy_remainder_below_lot": 0,
            "buy_participation_below_lot": 0,
            "buy_insufficient_cash": 0,
            "buy_expired_unfilled": 0,
            "sell_participation_below_lot": 0,
        }

    # -- valuation ----------------------------------------------------------
    def market_value(self) -> float:
        mv = self.cash
        for t, p in self.positions.items():
            mv += p.shares * self.last_close.get(t, 0.0)
        return mv

    # -- dividends ----------------------------------------------------------
    def apply_dividends(self, d: pd.Timestamp) -> None:
        for t, p in self.positions.items():
            ev = self.dividends.get((t, d))
            if ev is None:
                continue
            cash_div, stk_div = ev
            if cash_div:
                amount = p.shares * cash_div
                self.cash += amount
                p.untaxed_div += amount
            if stk_div:
                p.shares *= 1.0 + stk_div

    # -- limit rules --------------------------------------------------------
    def limit_pct(self, ticker: str, d: pd.Timestamp) -> float:
        if is_chinext(ticker):
            return 0.20
        if is_st(self.st_intervals, ticker, d) and d < ST_MAIN_SWITCH:
            return 0.05
        return 0.10

    # -- execution ----------------------------------------------------------
    def execute_sells(self, d: pd.Timestamp) -> None:
        rows = self.daily.get(d, {})
        for o in sorted(self.sells, key=lambda x: x["ticker"]):
            t = o["ticker"]
            p = self.positions.get(t)
            if p is None or p.shares <= 1e-9:
                o["remaining"] = 0.0
                o["all"] = False
                continue
            row = rows.get(t)
            if row is None:
                self.rejects["sell_no_trade_record"] += 1
                continue
            opn, high, low, _close, pre_close, vol = row
            pct = self.limit_pct(t, d)
            limit_dn = limit_price(pre_close, -pct)
            if low <= limit_dn + 1e-9 or (high == low and low < pre_close):
                self.rejects["sell_limit_down"] += 1
                continue

            avail = p.shares
            desired = avail if o["all"] else min(o["remaining"], avail)
            cap = math.floor(0.05 * vol * 100.0)
            qty = math.floor(min(desired, float(cap)))
            if not o["all"]:
                qty = math.floor(qty / 100.0) * 100.0
            if qty <= 0:
                if not o["all"]:
                    self.rejects["sell_participation_below_lot"] += 1
                continue

            price = opn
            gross = qty * price
            commission = max(COMMISSION_MIN, gross * COMMISSION_RATE)
            transfer = gross * TRANSFER_RATE
            stamp = gross * STAMP_RATE
            slip = gross * o["slip"]

            # dividend tax, proportional to the shares sold
            div_tax = 0.0
            if p.untaxed_div > 1e-12:
                days = (d - p.first_buy).days
                rate = 0.20 if days <= 30 else (0.10 if days <= 365 else 0.0)
                if rate > 0:
                    if qty >= p.shares - 1e-9:
                        div_tax = p.untaxed_div * rate
                        p.untaxed_div = 0.0
                    else:
                        frac = qty / p.shares
                        div_tax = p.untaxed_div * frac * rate
                        p.untaxed_div *= 1.0 - frac

            cost = commission + transfer + stamp + slip + div_tax
            self.cash += gross - cost
            p.shares -= qty
            if o["all"]:
                o["remaining"] = 0.0
            else:
                o["remaining"] -= qty
            self.fees["commission"] += commission
            self.fees["transfer_fee"] += transfer
            self.fees["stamp_tax"] += stamp
            self.fees["slippage"] += slip
            self.fees["dividend_tax"] += div_tax

            self.trades.append(
                {
                    "date": d,
                    "ticker": t,
                    "side": "sell",
                    "shares": qty,
                    "price": price,
                    "gross": gross,
                    "cost": cost,
                }
            )

            if p.shares <= 1e-9:
                # odd/fractional remainder is ignored going forward
                p.shares = 0.0
                p.untaxed_div = 0.0
                self.positions.pop(t, None)
                o["remaining"] = 0.0
            elif o["all"] and p.shares < 1.0:
                # a sub-one-share odd lot cannot be sold
                p.shares = 0.0
                p.untaxed_div = 0.0
                self.positions.pop(t, None)
                o["remaining"] = 0.0

    def execute_buys(self, d: pd.Timestamp) -> None:
        rows = self.daily.get(d, {})
        for o in sorted(self.buys, key=lambda x: x["rank"]):
            if o["remaining"] <= 1e-9:
                continue
            t = o["ticker"]
            row = rows.get(t)
            if row is None:
                self.rejects["buy_no_trade_record"] += 1
                continue
            opn, high, low, _close, pre_close, vol = row
            pct = self.limit_pct(t, d)
            limit_up = limit_price(pre_close, pct)
            if high >= limit_up - 1e-9 or (high == low and high > pre_close):
                self.rejects["buy_limit_up"] += 1
                continue

            budget = min(o["remaining"], self.cash)
            if budget <= 0:
                continue
            rate = COMMISSION_RATE + TRANSFER_RATE + o["slip"]
            raw = budget / (1.0 + rate) / opn
            qty = math.floor(raw / 100.0) * 100.0
            if qty < 100.0:
                key = (
                    "buy_lot_too_small"
                    if o.get("filled", 0.0) <= 0.0
                    else "buy_remainder_below_lot"
                )
                self.rejects[key] += 1
                o["remaining"] = 0.0
                continue

            cap = math.floor(0.05 * vol * 100.0 / 100.0) * 100.0
            if cap < 100.0:
                self.rejects["buy_participation_below_lot"] += 1
                continue
            qty = min(qty, cap)

            # cash check including the minimum commission; walk down by lots
            while qty >= 100.0:
                gross = qty * opn
                commission = max(COMMISSION_MIN, gross * COMMISSION_RATE)
                transfer = gross * TRANSFER_RATE
                slip = gross * o["slip"]
                total = gross + commission + transfer + slip
                if total <= self.cash + 1e-9:
                    break
                qty -= 100.0
            if qty < 100.0:
                self.rejects["buy_insufficient_cash"] += 1
                o["remaining"] = 0.0
                continue

            gross = qty * opn
            commission = max(COMMISSION_MIN, gross * COMMISSION_RATE)
            transfer = gross * TRANSFER_RATE
            slip = gross * o["slip"]
            cost = commission + transfer + slip
            self.cash -= gross + cost
            p = self.positions.get(t)
            if p is None:
                p = Position(shares=0.0, first_buy=d)
                self.positions[t] = p
            p.shares += qty
            o["remaining"] -= gross
            o["filled"] = o.get("filled", 0.0) + gross
            self.fees["commission"] += commission
            self.fees["transfer_fee"] += transfer
            self.fees["slippage"] += slip
            self.trades.append(
                {
                    "date": d,
                    "ticker": t,
                    "side": "buy",
                    "shares": qty,
                    "price": opn,
                    "gross": gross,
                    "cost": cost,
                }
            )
        self.buys = [o for o in self.buys if o["remaining"] > 1e-9]

    # -- decision -----------------------------------------------------------
    def on_decision(self, d: pd.Timestamp) -> None:
        equity = self.market_value()
        target_amt = equity / float(N_POSITIONS)
        cand = self.candidates[d]
        rank = {t: i for i, t in enumerate(cand.index)}
        held = [t for t, p in self.positions.items() if p.shares > 1e-9]

        top20 = list(cand.index[:BUFFER_TOP])
        target = [t for t in top20 if t in held]
        for t in cand.index:
            if len(target) >= N_POSITIONS:
                break
            if t not in target:
                target.append(t)
        target_set = set(target)

        # slippage buckets on the decision-day amihud cross-section,
        # computed inside target union holdings
        universe = list(dict.fromkeys(list(target) + held))
        am = self.amihud.get(d, pd.Series(dtype=float))
        vals = am.reindex(universe)
        valid = vals.dropna()
        pct = valid.rank(pct=True, method="average") if len(valid) else pd.Series(dtype=float)
        slip = {}
        for t in universe:
            if t not in pct.index:
                slip[t] = SLIP_MISSING
            elif pct[t] < 1.0 / 3.0:
                slip[t] = SLIP_LOW
            elif pct[t] >= 2.0 / 3.0:
                slip[t] = SLIP_HIGH
            else:
                slip[t] = SLIP_MID

        # new sells replace any pending ones; buy orders were already cleared
        self.sells = []
        for t in held:
            if t not in target_set:
                self.sells.append(
                    {"ticker": t, "all": True, "remaining": 0.0, "slip": slip[t]}
                )

        for t in target:
            close = self.last_close.get(t)
            if close is None or close <= 0:
                continue
            p = self.positions.get(t)
            if p is None or p.shares <= 1e-9:
                self.buys.append(
                    {
                        "ticker": t,
                        "remaining": target_amt,
                        "rank": rank.get(t, 10**6),
                        "slip": slip[t],
                        "filled": 0.0,
                    }
                )
                continue
            value = p.shares * close
            diff = value - target_amt
            if abs(diff) <= 0.5 * target_amt:
                continue
            if diff > 0:
                qty = math.floor(diff / close / 100.0) * 100.0
                if qty >= 100.0:
                    self.sells.append(
                        {
                            "ticker": t,
                            "all": False,
                            "remaining": min(qty, p.shares),
                            "slip": slip[t],
                        }
                    )
            else:
                self.buys.append(
                    {
                        "ticker": t,
                        "remaining": -diff,
                        "rank": rank.get(t, 10**6),
                        "slip": slip[t],
                        "filled": 0.0,
                    }
                )

        if self.verbose:
            print(
                f"[decision {d.date()}] equity={equity:,.2f} "
                f"cand={len(cand)} target={len(target)} held={len(held)} "
                f"sells={len(self.sells)} buys={len(self.buys)}"
            )
            print("  target:", " ".join(f"{t}({rank.get(t)})" for t in target))

    # -- main loop ----------------------------------------------------------
    def run(self) -> None:
        days = [d for d in self.cal if SIM_START <= d <= SIM_END]
        for d in days:
            # buy orders die on the next decision day (before that day's open)
            if d in self.decision_set and self.buys:
                self.rejects["buy_expired_unfilled"] += sum(
                    1 for o in self.buys if o["remaining"] > 1e-9
                )
                self.buys = []

            self.apply_dividends(d)

            rows = self.daily.get(d, {})
            for t, row in rows.items():
                self.last_close[t] = row[3]

            self.execute_sells(d)
            self.execute_buys(d)

            equity = self.market_value()
            self.nav.append({"date": d, "equity": equity, "cash": self.cash})

            if d in self.decision_set:
                self.on_decision(d)

    # -- output -------------------------------------------------------------
    def summary(self) -> dict:
        final_equity = self.nav[-1]["equity"] if self.nav else INITIAL_CASH
        n_buy = sum(1 for t in self.trades if t["side"] == "buy")
        n_sell = len(self.trades) - n_buy
        total_cost = sum(self.fees.values())
        return {
            "task": "t52",
            "period": {
                "start": str(self.nav[0]["date"].date()) if self.nav else None,
                "end": str(self.nav[-1]["date"].date()) if self.nav else None,
                "first_decision": str(self.decisions[0].date()),
                "last_decision": str(self.decisions[-1].date()),
                "n_decisions": len(self.decisions),
                "n_trading_days": len(self.nav),
            },
            "initial_cash": INITIAL_CASH,
            "final_equity": round(final_equity, 2),
            "total_pnl": round(final_equity - INITIAL_CASH, 2),
            "total_return": (final_equity - INITIAL_CASH) / INITIAL_CASH,
            "total_return_pct": round(
                (final_equity - INITIAL_CASH) / INITIAL_CASH * 100.0, 4
            ),
            "n_trades": len(self.trades),
            "n_buy_trades": n_buy,
            "n_sell_trades": n_sell,
            "commission": round(self.fees["commission"], 2),
            "transfer_fee": round(self.fees["transfer_fee"], 2),
            "stamp_tax": round(self.fees["stamp_tax"], 2),
            "slippage": round(self.fees["slippage"], 2),
            "dividend_tax": round(self.fees["dividend_tax"], 2),
            "total_cost": round(total_cost, 2),
            "cash_end": round(self.cash, 2),
            "n_positions_end": sum(
                1 for p in self.positions.values() if p.shares > 1e-9
            ),
            "rejected": dict(self.rejects),
            "notes": NOTES,
        }


# ---------------------------------------------------------------------------
def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    ap.add_argument("--panel", type=Path, default=DEFAULT_PANEL)
    ap.add_argument("--out-dir", type=Path, default=None)
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    data_dir = args.data_dir
    out_dir = args.out_dir or data_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    scores = load_scores(data_dir / "ens20_scores.parquet")
    all_dates = sorted(scores)
    decision_dates = all_dates[::REBALANCE_STEP]
    print(f"decision dates ({len(decision_dates)}):", [str(d.date()) for d in decision_dates])

    st_intervals = load_intervals(data_dir / "st_intervals.parquet")
    dividends = load_dividends(data_dir / "dividends.parquet")
    amihud = load_amihud(data_dir / "amihud.parquet", set(decision_dates))

    print(f"reading panel with pyarrow filter trade_date >= {PANEL_START.date()} ...")
    panel = pq.read_table(
        args.panel,
        columns=[
            "ts_code",
            "trade_date",
            "open",
            "high",
            "low",
            "close",
            "pre_close",
            "vol",
            "amount",
        ],
        filters=[("trade_date", ">=", PANEL_START)],
    ).to_pandas()
    panel["trade_date"] = pd.to_datetime(panel["trade_date"])
    print(f"panel rows: {len(panel):,}  dates: {panel['trade_date'].nunique()}")

    daily = prepare_daily(panel, SIM_START)
    cal = pd.DatetimeIndex(sorted(daily))
    print(f"simulation trading days: {len(cal)}  ({cal[0].date()} .. {cal[-1].date()})")

    candidates = build_candidates(panel[["trade_date", "ts_code", "amount"]], scores, decision_dates)
    for d in decision_dates:
        print(f"  candidates {d.date()}: {len(candidates[d])}")

    sim = Simulator(
        daily=daily,
        cal=cal,
        decisions=decision_dates,
        candidates=candidates,
        amihud=amihud,
        dividends=dividends,
        st_intervals=st_intervals,
        verbose=args.verbose,
    )
    sim.run()

    trades = pd.DataFrame(sim.trades)
    nav = pd.DataFrame(sim.nav)
    summary = sim.summary()

    if trades.empty:
        trades = pd.DataFrame(
            columns=["date", "ticker", "side", "shares", "price", "gross", "cost"]
        )
    trades.to_parquet(out_dir / "dsh_trades.parquet", index=False)
    nav.to_parquet(out_dir / "dsh_nav.parquet", index=False)
    with open(out_dir / "dsh_summary.json", "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    # basic sanity checks
    assert (nav["cash"] >= -1e-6).all(), "negative cash encountered"
    assert (nav["equity"] > 0).all(), "non-positive equity"
    assert (trades["gross"] > 0).all(), "non-positive gross"
    print("\nwrote:", out_dir / "dsh_trades.parquet", out_dir / "dsh_nav.parquet", out_dir / "dsh_summary.json")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
