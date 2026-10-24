"""quantmind.v2.exits.costs — 双边交易成本与整手取整（与 sim_account.AccountSimulator 的 raw 口径一致）.

- 佣金 = max(成交额 × 2.5bp, 5 元)，双边；过户费 0.001%，双边；印花税只在卖出时收，按成交日取 wf_costs.stamp_duty_rate；
- 冲击成本按 Amihud 流动性截面分位三档（wf_costs.SlippageTiers：5 / 15 / 30bp），缺失按最贵一档；
  Amihud 用价格面板算的代理值：近 N 日 |日收益| / 成交额 的均值，成交额 = 成交量 × 收盘价（面板宽表没有成交额列，这是近似）；
- 卖出时补扣红利税（sim_account.dividend_tax_rate）；
- 买入按板块最小申报单位向下取整（sim_account.lot_shares），并保证连最低佣金一起付得起；买不满一手的钱留作现金。
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from quantmind.backtest.wf_costs import SlippageTiers, amihud_to_quantile, stamp_duty_rate
from quantmind.line_a.sim_account import LOT, board_of, dividend_tax_rate, lot_shares


@dataclass
class CostModel:
    commission_rate: float
    min_commission: float
    transfer_rate: float
    tiers: SlippageTiers

    @classmethod
    def from_config(cls, c: dict) -> CostModel:
        s = c["slippage"]
        return cls(float(c["commission_rate"]), float(c["min_commission"]), float(c["transfer_rate"]),
                   SlippageTiers(large_bp=float(s["large_bp"]), mid_bp=float(s["mid_bp"]), small_bp=float(s["small_bp"]),
                                 q_large=float(s["q_large"]), q_small=float(s["q_small"])))

    def fees(self, gross: float, side: str, d, slip_bp: float) -> dict[str, float]:
        if gross <= 0:
            return {"commission": 0.0, "transfer": 0.0, "slippage": 0.0, "stamp": 0.0}
        return {"commission": max(gross * self.commission_rate, self.min_commission), "transfer": gross * self.transfer_rate,
                "slippage": gross * slip_bp / 1e4, "stamp": gross * stamp_duty_rate(d) if side == "sell" else 0.0}

    def sell(self, shares: float, price: float, d, slip_bp: float, *, div_alloc: float = 0.0, first_buy=None) -> dict:
        gross = shares * price
        f = self.fees(gross, "sell", d, slip_bp)
        tax = div_alloc * dividend_tax_rate(first_buy, d) if div_alloc > 0 and first_buy is not None else 0.0
        tax = min(tax, max(gross - sum(f.values()), 0.0))
        cost = sum(f.values()) + tax
        return {"shares": shares, "price": price, "gross": gross, **f, "dividend_tax": tax, "cost": cost, "net": gross - cost,
                "slip_bp": slip_bp}

    def buy(self, cash: float, price: float, ticker: str, d, slip_bp: float) -> dict:
        """cash 元按 price 能买多少整手（连费用一起付得起），剩余多少现金。"""
        board = board_of(ticker)
        lo, step = LOT.get(board, (100, 100))
        rate = self.commission_rate + self.transfer_rate + slip_bp / 1e4
        qty = lot_shares(cash / (1 + rate), price, board) if price > 0 and cash > 0 else 0.0
        while qty > 0 and qty * price + sum(self.fees(qty * price, "buy", d, slip_bp).values()) > cash + 1e-9:
            qty = qty - step if qty - step >= lo else 0.0
        gross = qty * price
        f = self.fees(gross, "buy", d, slip_bp)
        cost = sum(f.values())
        return {"shares": qty, "price": price, "gross": gross, **f, "cost": cost, "leftover_cash": cash - gross - cost,
                "slip_bp": slip_bp, "lot": {"min": lo, "step": step}}


def round_sell_shares(ticker: str, want: float, held: float) -> tuple[float, str | None]:
    """部分卖出按申报单位取整：主板 / 创业板向下取到 100 股整数倍（不足 100 股按 1 手）；科创板 / 北交所至少 200 / 100 股、
    按 1 股递增；取整后超过持有股数就全部卖出（零股一次卖完）。返回（股数, 说明）。"""
    if held <= 0 or want <= 0:
        return 0.0, None
    if want >= held - 1e-6:
        return float(held), None
    lo, step = LOT.get(board_of(ticker), (100, 100))
    k = float(np.floor(want / step + 1e-9) * step) if lo == step else float(np.floor(want + 1e-9))
    note = None
    if k < lo:
        k, note = float(lo), f"按比例只有 {want:.0f} 股，不足最小申报单位 {lo} 股，按 {lo} 股计"
    if k >= held - 1e-6:
        return float(held), (note + "；即全部卖出") if note else None
    return k, note


def amihud_proxy(m: dict, d, window: int) -> pd.Series:
    """近 window 个交易日（含 d）的 |日收益| / 成交额（元）的均值；只用 d 及以前的数据。"""
    close = m["close"].loc[: pd.Timestamp(d)].tail(window + 1)
    adj = m["adj"].loc[close.index]
    vol = m["vol"].loc[close.index]
    r = (close * adj).pct_change(fill_method=None).abs().iloc[1:]
    amt = (vol * 100.0 * close).iloc[1:].replace(0, np.nan)
    x = (r / amt).mean(skipna=True)
    n = (r / amt).count()
    return x.where(n >= max(5, window // 2))


def slippage_bp(m: dict | None, d, tickers, tiers: SlippageTiers, window: int) -> dict[str, dict]:
    """每只股票的冲击成本档位：{bp, amihud_quantile}；没有数据时按最贵一档（与 wf_costs 相同的保守处理）。"""
    if m is None:
        return {t: {"bp": tiers.small_bp, "amihud_quantile": None} for t in tickers}
    q = amihud_to_quantile(amihud_proxy(m, d, window))
    out = {}
    for t in tickers:
        v = q.get(t, np.nan)
        out[t] = {"bp": tiers.bp_for_quantile(v), "amihud_quantile": None if v != v else float(v)}
    return out
