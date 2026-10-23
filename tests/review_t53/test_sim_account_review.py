"""T-053 review tests: ``qm-t035/quantmind/line_a/sim_account.py`` (read-only).

Run from ``~/projects/qm-dsh`` with the T-035 checkout on ``sys.path``; the
local conftest makes that explicit.  Tests marked ``xfail(strict=True)`` assert
the *rule-correct* behaviour; they currently fail because of the finding, so
the suite stays green while the defect is pinned.  If the simulator is fixed,
the corresponding test becomes an XPASS failure and should be promoted to a
normal regression test.
"""
from __future__ import annotations

import pandas as pd
import pytest

from quantmind.backtest.wf_costs import board_of
from quantmind.line_a.sim_account import AccountSimulator, SimConfig, _Pos, limit_pct, lot_shares

DAYS = pd.bdate_range("2026-06-01", periods=40)


def _prices(spec: dict[str, dict]) -> pd.DataFrame:
    """Build a long price frame, one row per ticker/day.

    ``spec[ticker]['close']`` is a scalar or a per-day list; ``spec[ticker]
    ['ov']`` overrides individual OHLCV fields by day index.
    """
    rows: list[dict] = []
    for ticker, s in spec.items():
        closes = s.get("close", 10.0)
        if not isinstance(closes, (list, tuple)):
            closes = [closes] * len(DAYS)
        for i, d in enumerate(DAYS):
            c = float(closes[i])
            pre = float(closes[i - 1]) if i else c
            row = {"ts_code": ticker, "trade_date": d, "open": c, "high": c * 1.01, "low": c * 0.99,
                   "close": c, "pre_close": pre, "vol": 1e6, "amount": c * 1e6 * 100 / 1000,
                   "adj_factor": 1.0}
            row.update(s.get("ov", {}).get(i, {}))
            rows.append(row)
    return pd.DataFrame(rows)


def _scores(names: list[str], idx: tuple[int, ...] = (0,)) -> pd.DataFrame:
    return pd.DataFrame([{"as_of": DAYS[i], "ticker": t, "score": float(len(names) - k)}
                         for i in idx for k, t in enumerate(names)])


def _cfg(**kw) -> SimConfig:
    base = dict(aum=1e5, top_n=2, rebalance_step=1, universe_size=None, buffer_mult=None,
                participation=None, min_recent_bar_td=1)
    return SimConfig(**(base | kw))


# ---------------------------------------------------------------------------
# Environment / baseline sanity: these must pass; they prove the tests import
# the reviewed T-035 file and that the ordinary rules work.
# ---------------------------------------------------------------------------
def test_reviewed_module_comes_from_t035() -> None:
    import os
    from pathlib import Path
    import quantmind.line_a.sim_account as sa
    root = Path(os.environ.get("QM_T035_REPO", "/home/lenovo/projects/qm-t035")).resolve()
    assert Path(sa.__file__).resolve().is_relative_to(root)


def test_normal_lot_rules() -> None:
    assert lot_shares(10_000, 12.3, "MAIN") == 800
    assert lot_shares(10_000, 30, "STAR") == 333
    assert lot_shares(5_000, 30, "STAR") == 0
    assert lot_shares(2_000, 15, "BSE") == 133


def test_normal_st_limit_switch() -> None:
    assert limit_pct("600001.SH", pd.Timestamp("2026-07-03"), True) == 0.05
    assert limit_pct("600001.SH", pd.Timestamp("2026-07-06"), True) == 0.10
    assert limit_pct("300001.SZ", pd.Timestamp("2026-07-03"), True) == 0.20


# ---------------------------------------------------------------------------
# Finding 1: board_of() misses 689xxx (STAR CDR) and 920xxx (BSE).
# Root cause is the shared quantmind.backtest.wf_costs.board_of, which the
# simulator uses for price limits, lot sizes and board permissions.
# ---------------------------------------------------------------------------
@pytest.mark.xfail(strict=True, reason="board_of misses 689xxx (STAR CDR) and 920xxx (BSE); both fall through to MAIN")
def test_board_of_recognises_star_cdr_and_bse_920() -> None:
    assert board_of("689009.SH") == "STAR"
    assert board_of("920090.BJ") == "BSE"


@pytest.mark.xfail(strict=True, reason="689009.SH is treated as MAIN: 10% limit instead of 20%, 100-lot instead of 200+")
def test_star_cdr_689_uses_star_limit_and_lot() -> None:
    assert limit_pct("689009.SH", DAYS[0], False) == 0.20
    assert lot_shares(10_000, 30, board_of("689009.SH")) == 333


@pytest.mark.xfail(strict=True, reason="920090.BJ is treated as MAIN: 10% limit instead of 30%, 100/100 lot instead of 100/1")
def test_bse_920_uses_bse_limit_and_lot() -> None:
    assert limit_pct("920090.BJ", DAYS[0], False) == 0.30
    assert lot_shares(2_000, 15, board_of("920090.BJ")) == 133


@pytest.mark.xfail(strict=True, reason="the 10万 account (MAIN+CHINEXT) must not be allowed to buy STAR/BSE names")
def test_10w_account_excludes_star_cdr_and_bse_920() -> None:
    px = _prices({"689009.SH": {"close": 10.0}, "920090.BJ": {"close": 10.0}})
    sc = _scores(["689009.SH", "920090.BJ"])
    sim = AccountSimulator(sc, px, _cfg(aum=1e5, top_n=2, boards=frozenset({"MAIN", "CHINEXT"})),
                           start=DAYS[0], end=DAYS[5])
    sim._decide(DAYS[0])
    targets = sim.targets[-1]["targets"]
    assert "689009.SH" not in targets
    assert "920090.BJ" not in targets


# ---------------------------------------------------------------------------
# Finding 2: price limits use Python round(), not exchange half-up.
# Python's round(9.225, 2) == 9.22 while the exchange limit is 9.23.
# ---------------------------------------------------------------------------
@pytest.mark.xfail(strict=True, reason="python round(10.25*0.9,2)=9.22; exchange half-up=9.23; low=9.23 is a limit-down day but is not blocked")
def test_limit_down_uses_exchange_half_up() -> None:
    px = _prices({"600001.SH": {"close": 10.25, "ov": {
        2: {"open": 9.26, "high": 9.30, "low": 9.23, "close": 9.23, "pre_close": 10.25}}}})
    sim = AccountSimulator(_scores(["600001.SH"]), px, _cfg(top_n=1), start=DAYS[0], end=DAYS[5])
    assert sim._blocked("sell", DAYS[2], "600001.SH") == "limit_down_locked"


@pytest.mark.xfail(strict=True, reason="python round(9.45*1.1,2)=10.39; exchange half-up=10.40; high=10.39 is below the limit but is blocked")
def test_limit_up_uses_exchange_half_up() -> None:
    px = _prices({"600001.SH": {"close": 9.45, "ov": {
        2: {"open": 10.30, "high": 10.39, "low": 10.20, "close": 10.39, "pre_close": 9.45}}}})
    sim = AccountSimulator(_scores(["600001.SH"]), px, _cfg(top_n=1), start=DAYS[0], end=DAYS[5])
    assert sim._blocked("buy", DAYS[2], "600001.SH") is None


# ---------------------------------------------------------------------------
# Finding 3: a cash-short buy that cannot afford one lot is kept and retried,
# although the rule says the order is abandoned ("不够100股就不买，这个订单直接放弃").
# ---------------------------------------------------------------------------
@pytest.mark.xfail(strict=True, reason="budget=5000 < value=11000 at price=100: qty=0 is labelled insufficient_cash and the order is kept; it can fill next day after cash arrives")
def test_cash_short_buy_below_one_lot_is_dropped() -> None:
    px = _prices({"600001.SH": {"close": 100.0}})
    sim = AccountSimulator(_scores(["600001.SH"]), px, _cfg(aum=5_000, top_n=1), start=DAYS[0], end=DAYS[5])
    sim.cash = 5_000.0
    sim.pending = [{"side": "buy", "ticker": "600001.SH", "decided": DAYS[0], "value": 11_000.0,
                    "sell_all": False, "slip_bp": 30.0, "expiry": None, "rank": 0}]
    sim._execute(DAYS[1])
    assert sim.pending == []


# ---------------------------------------------------------------------------
# Finding 4: a partial sell whose rounded quantity is 0 is kept forever and
# logged as participation_cap, instead of being treated as complete.
# ---------------------------------------------------------------------------
@pytest.mark.xfail(strict=True, reason="150 shares, trim 50 (value=500 at price=10) rounds to 0 lots; the order stays pending forever and is mislabelled participation_cap")
def test_partial_sell_rounded_to_zero_is_not_kept() -> None:
    px = _prices({"600001.SH": {"close": 10.0}})
    sim = AccountSimulator(_scores(["600001.SH"]), px, _cfg(top_n=1), start=DAYS[0], end=DAYS[5])
    sim.pos["600001.SH"] = _Pos(150.0, DAYS[0], DAYS[0])
    sim.pending = [{"side": "sell", "ticker": "600001.SH", "decided": DAYS[0], "value": 500.0,
                    "sell_all": False, "slip_bp": 30.0, "expiry": None, "rank": -1}]
    sim._execute(DAYS[1])
    assert sim.pending == []
