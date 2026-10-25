"""V2 Beta B3：双边交易成本、申报单位取整、配置与 sim_account 同口径."""
from __future__ import annotations

import pandas as pd
import pytest

from quantmind.backtest.wf_costs import SlippageTiers
from quantmind.line_a.sim_account import SimConfig
from quantmind.v2.exits.config import load_config
from quantmind.v2.exits.costs import CostModel, round_sell_shares, slippage_bp

CFG = load_config()
D = pd.Timestamp("2026-10-26")


def cm() -> CostModel:
    return CostModel.from_config(CFG["costs"])


def test_config_matches_sim_account_defaults():
    s = SimConfig()
    c = cm()
    assert (c.commission_rate, c.min_commission, c.transfer_rate) == (s.commission_rate, s.min_commission, s.transfer_rate)
    assert c.tiers == SlippageTiers(q_large=c.tiers.q_large, q_small=c.tiers.q_small)
    assert c.tiers.q_large == pytest.approx(1 / 3) and c.tiers.q_small == pytest.approx(2 / 3)


def test_sell_costs_min_commission_stamp_transfer_slippage():
    s = cm().sell(100, 10.0, D, 30.0)                       # 成交额 1000 元：佣金按最低 5 元
    assert s["commission"] == 5.0 and s["stamp"] == pytest.approx(0.5) and s["transfer"] == pytest.approx(0.01)
    assert s["slippage"] == pytest.approx(3.0) and s["net"] == pytest.approx(1000 - 8.51)
    big = cm().sell(10000, 10.0, D, 5.0)
    assert big["commission"] == pytest.approx(100000 * 2.5e-4)
    old = cm().sell(100, 10.0, pd.Timestamp("2023-08-25"), 0.0)
    assert old["stamp"] == pytest.approx(1.0)                # 2023-08-28 之前 0.1%


def test_sell_dividend_tax_by_holding_period():
    s = cm().sell(1000, 10.0, D, 0.0, div_alloc=100.0, first_buy=D - pd.Timedelta(days=20))
    assert s["dividend_tax"] == pytest.approx(20.0)
    s = cm().sell(1000, 10.0, D, 0.0, div_alloc=100.0, first_buy=D - pd.Timedelta(days=400))
    assert s["dividend_tax"] == 0.0


def test_buy_lot_rounding_and_leftover_cash_covers_min_commission():
    b = cm().buy(10000.0, 33.0, "600000.SH", D, 15.0)
    assert b["shares"] == 300 and b["leftover_cash"] == pytest.approx(10000 - 9900 - b["cost"]) and b["leftover_cash"] >= 0
    assert b["stamp"] == 0.0                                   # 印花税只在卖出时收
    assert b["cost"] == pytest.approx(5.0 + 9900 * 1e-5 + 9900 * 15e-4)
    b = cm().buy(3304.0, 33.0, "600000.SH", D, 0.0)            # 100 股要 3300 + 最低佣金 5 元，买不起
    assert b["shares"] == 0 and b["leftover_cash"] == pytest.approx(3304.0)
    b = cm().buy(10000.0, 40.0, "688981.SH", D, 0.0)            # 科创板：至少 200 股，1 股递增
    assert b["shares"] == 249
    assert cm().buy(7000.0, 40.0, "688981.SH", D, 0.0)["shares"] == 0


@pytest.mark.parametrize("t,want,held,exp", [
    ("600000.SH", 250, 1000, 200), ("600000.SH", 50, 1000, 100), ("600000.SH", 960, 1000, 900), ("600000.SH", 120, 150, 100),
    ("600000.SH", 1000, 1000, 1000), ("600000.SH", 80, 100, 100),
    ("688981.SH", 150, 1000, 200), ("688981.SH", 333.7, 1000, 333), ("688981.SH", 150, 250, 200), ("688981.SH", 150, 199, 199),
    ("830799.BJ", 40, 120, 100), ("830799.BJ", 40, 90, 90)])
def test_round_sell_shares(t, want, held, exp):
    assert round_sell_shares(t, want, held)[0] == exp


def test_slippage_missing_liquidity_uses_most_expensive_tier():
    out = slippage_bp(None, D, ["600000.SH"], cm().tiers, 20)
    assert out["600000.SH"]["bp"] == cm().tiers.small_bp and out["600000.SH"]["amihud_quantile"] is None
