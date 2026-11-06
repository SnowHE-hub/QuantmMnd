"""M1 止损研究的子类：不设止损时与原模拟器完全相同；触发后下一日开盘卖出，钱留到下一调仓日（离线，合成行情）."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quantmind.line_a.sim_account import AccountSimulator, Market, SimConfig

REPO = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("m1_stop_study", REPO / "scripts/v2/m1_stop_study.py")
M = importlib.util.module_from_spec(spec)
spec.loader.exec_module(M)

DAYS = pd.bdate_range("2024-01-02", periods=70)
A, B = "000001.SZ", "000002.SZ"


def _prices(drop_day: int = 35) -> pd.DataFrame:
    rows = []
    for t, base in ((A, 10.0), (B, 20.0)):
        c = base
        for i, d in enumerate(DAYS):
            pre = c
            if t == B and i == drop_day:
                c = pre * 0.91
            rows.append({"ts_code": t, "trade_date": d, "open": c, "high": c, "low": c, "close": c, "pre_close": pre,
                         "vol": 1e9, "amount": 1e9 * c, "adj_factor": 1.0})
    return pd.DataFrame(rows)


def _scores() -> pd.DataFrame:
    return pd.DataFrame([{"as_of": DAYS[i], "ticker": t, "score": s} for i in (25, 45) for t, s in ((A, 2.0), (B, 1.0))])


def _cfg() -> SimConfig:
    return SimConfig(aum=1e6, top_n=2, rebalance_step=1, universe_size=None, buffer_mult=None, participation=None)


def _market(px):
    return Market(px, DAYS[0], DAYS[-1])


def test_no_option_equals_base_simulator():
    px = _prices()
    a = AccountSimulator(_scores(), _market(px), _cfg(), start=DAYS[0], end=DAYS[-1]).run()
    b = M.StopSim(_scores(), _market(px), _cfg(), start=DAYS[0], end=DAYS[-1]).run()
    pd.testing.assert_frame_equal(a["nav"], b["nav"])
    pd.testing.assert_frame_equal(a["trades"], b["trades"])


def test_stock_stop_sells_next_open_and_cash_waits_for_rebalance():
    sim = M.StopSim(_scores(), _market(_prices(35)), _cfg(), start=DAYS[0], end=DAYS[-1], stock=0.05)
    r = sim.run()
    t = r["trades"]
    t = t.assign(date=pd.to_datetime(t["date"]))
    sells = t[(t["ticker"] == B) & (t["side"] == "sell")]
    assert sim.n_stock_stops >= 1 and sells["date"].iloc[0] == DAYS[36]
    assert not ((t["ticker"] == B) & (t["side"] == "buy") & (t["date"] > DAYS[36]) & (t["date"] <= DAYS[45])).any()
    assert ((t["ticker"] == B) & (t["side"] == "buy") & (t["date"] == DAYS[46])).any()     # 下一调仓日之后恢复


def test_stop_not_triggered_above_threshold():
    sim = M.StopSim(_scores(), _market(_prices(35)), _cfg(), start=DAYS[0], end=DAYS[-1], stock=0.20)
    sim.run()
    assert sim.n_stock_stops == 0


def test_portfolio_stop_clears_all_positions_until_rebalance():
    sim = M.StopSim(_scores(), _market(_prices(35)), _cfg(), start=DAYS[0], end=DAYS[-1], port=0.03)
    r = sim.run()
    assert sim.n_port_stops == 1
    nav = r["nav"]
    assert nav.at[DAYS[36], "n_pos"] == 0 and nav.at[DAYS[46], "n_pos"] == 2
    assert np.isclose(nav.at[DAYS[44], "cash"], nav.at[DAYS[44], "equity"])


def test_stop_study_stays_in_research_period_and_writes_no_config():
    src = (REPO / "scripts/v2/m1_stop_study.py").read_text(encoding="utf-8")
    assert "alpha_prices_panel_v6_20261009" in src and 'pd.Timestamp("2026-10-09")' in src
    assert "line_a_v2/runs" not in src and "personal" not in src and "formal.yaml" in src and "yaml.dump" not in src


@pytest.mark.parametrize("name", ["docs/v2/M1_decision_materials_1125.md"])
def test_materials_say_no_verdict_and_no_account_size(name):
    t = (REPO / name).read_text(encoding="utf-8")
    assert "必然是“证据不足”" in t and "这是材料，不是决定" in t and "L ÷ D" in t
    assert ".local/share/quantmind/personal" not in t
