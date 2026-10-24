"""quantmind.v2.holdings.valuation — 持仓估值：交易流水重放 + 除权除息调整 → 股数、成本、浮盈、持有天数、T+1 可卖、权重.

口径（与 sim_account.AccountSimulator / ledger.assemble 相同）：
- 成本 = 移动加权平均，含买入费用；卖出按平均成本移出；送转后总成本不变、股数 × (1 + stk_div)；
- 除权除息日开盘前处理（同一天先除权、再成交）：现金红利 = 除权前一日收盘后的股数 × cash_div_tax（税前）入账；
- 红利税在卖出时按持有期补扣：自首次买入起 ≤ 30 天 20%、≤ 365 天 10%、更长免税（sim_account.dividend_tax_rate）；
- T+1：当天买入的股数当天不可卖。
差异（如实说明）：ledger 的"摊薄成本"在部分卖出后仍扣掉全部历史红利；这里按卖出比例把红利从剩余股数上移走
（与 sim_account 的 div_received 同口径），剩余股数的摊薄成本更准确。
自动除权：用户自己记了同一天的分红（dividend）流水时，跳过数据湖事件的现金部分；记了同一天的调整（adjust）流水时，
跳过送转部分，避免重复。
会计核对（每只股票、含已清仓）：累计净现金流 + 市值 = 已实现盈亏 + 未实现盈亏 + 累计现金红利（写进 summary.checks）。
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from quantmind.line_a.sim_account import board_of, dividend_tax_rate

EPS = 1e-9
TYPE_ORDER = {"dividend": 1, "adjust": 2, "sell": 3, "buy": 4}
BOARD_CN = {"MAIN": "主板", "CHINEXT": "创业板", "STAR": "科创板", "BSE": "北交所"}


@dataclass
class LotState:
    lot_id: int | None
    date: pd.Timestamp
    shares: float


@dataclass
class PositionState:
    ticker: str
    shares: float = 0.0
    cost_basis: float = 0.0              # 剩余股数的总成本（含买入费用）
    div_alloc: float = 0.0               # 归属剩余股数、尚未补扣税的现金红利
    div_since_open: float = 0.0          # 本次建仓以来收到的现金红利合计
    div_total: float = 0.0               # 全部历史的现金红利
    realized_pnl: float = 0.0            # 累计已实现盈亏（卖出净额 − 移出成本 − 补扣红利税）
    div_tax_paid: float = 0.0
    fees_paid: float = 0.0
    first_buy: pd.Timestamp | None = None   # 本次建仓的首次买入日（红利税持有期从这里算，与 sim_account 相同）
    open_date: pd.Timestamp | None = None
    n_sells_since_open: int = 0
    peak_shares: float = 0.0             # 本次建仓以来的最大股数（送转后同比例放大；分批止盈阶梯用）
    cash_flow: float = 0.0               # 全部历史的净现金流（买入 −，卖出 +，现金红利 +）
    lots: list[LotState] = field(default_factory=list)
    bought: dict = field(default_factory=dict)     # 交易日 → 当天买入股数
    sell_checks: list[dict] = field(default_factory=list)   # 每笔卖出：日期、股数、卖出前可卖股数（申报单位校验用）
    actions: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def bought_on(self, d) -> float:
        return float(self.bought.get(pd.Timestamp(d).normalize(), 0.0))


def _fifo_remove(lots: list[LotState], n: float) -> None:
    while n > EPS and lots:
        x = lots[0]
        take = min(x.shares, n)
        x.shares -= take
        n -= take
        if x.shares <= EPS:
            lots.pop(0)


def replay(ticker: str, txns: list[dict], cas: pd.DataFrame | None, until=None) -> PositionState:
    """按时间重放一只股票的流水与除权除息事件（until 当天及以前）。

    txns：dict 列表，键 id / type（buy、sell、dividend、adjust）/ trade_date / price / shares / fees / lot_id。
    cas：refdata.corporate_actions(ticker) 的表（ex_date / cash_div_tax / stk_div / evidence_id）。
    违反规则的流水（卖出超过可卖、调整后为负）记在 errors 里，不应用；store 在写入前用它做一致性检查。"""
    st = PositionState(ticker)
    end = None if until is None else pd.Timestamp(until).normalize()
    ev = []
    user_div = {pd.Timestamp(x["trade_date"]).normalize() for x in txns if x["type"] == "dividend"}
    user_adj = {pd.Timestamp(x["trade_date"]).normalize() for x in txns if x["type"] == "adjust"}
    if cas is not None and len(cas):
        for r in cas.itertuples(index=False):
            ev.append((pd.Timestamp(r.ex_date).normalize(), 0, 0, {"type": "ca", "cash": float(r.cash_div_tax or 0.0),
                                                                    "stk": float(r.stk_div or 0.0), "evidence_id": r.evidence_id}))
    for x in txns:
        ev.append((pd.Timestamp(x["trade_date"]).normalize(), TYPE_ORDER[x["type"]], int(x.get("id") or 0), x))
    ev.sort(key=lambda e: (e[0], e[1], e[2]))
    for d, _, _, x in ev:
        if end is not None and d > end:
            break
        typ = x["type"]
        if typ == "ca":
            if st.shares <= EPS:
                continue
            cash = st.shares * x["cash"] if d not in user_div else 0.0
            stk = x["stk"] if d not in user_adj else 0.0
            if cash <= 0 and stk <= 0:
                continue
            before = st.shares
            if cash > 0:
                st.div_alloc += cash
                st.div_since_open += cash
                st.div_total += cash
                st.cash_flow += cash
            if stk > 0:
                st.shares *= 1 + stk
                st.peak_shares *= 1 + stk
                for lot in st.lots:
                    lot.shares *= 1 + stk
            st.actions.append({"date": d, "cash_dividend": cash, "shares_before": before, "shares_after": st.shares,
                               "cash_per_share": x["cash"], "stk_div": x["stk"], "evidence_id": x["evidence_id"],
                               "source": "data_lake"})
            continue
        n = float(x.get("shares") or 0.0)
        price = x.get("price")
        price = None if price is None or (isinstance(price, float) and price != price) else float(price)
        fees = float(x.get("fees") or 0.0)
        if typ == "buy":
            if st.shares <= EPS:
                st.shares, st.cost_basis, st.div_alloc, st.div_since_open, st.lots = 0.0, 0.0, 0.0, 0.0, []
                st.first_buy = st.open_date = d
                st.n_sells_since_open = 0
                st.peak_shares = 0.0
            st.cost_basis += n * price + fees
            st.cash_flow -= n * price + fees
            st.shares += n
            st.peak_shares = max(st.peak_shares, st.shares)
            st.fees_paid += fees
            st.lots.append(LotState(x.get("lot_id"), d, n))
            st.bought[d] = st.bought.get(d, 0.0) + n
        elif typ == "sell":
            avail = st.shares - st.bought.get(d, 0.0)
            if n > avail + 1e-6:
                st.errors.append(f"{d.date()} 卖出 {n:g} 股超过当天可卖 {max(avail, 0):g} 股（T+1：当天买入的不可卖）")
                continue
            st.sell_checks.append({"date": d, "shares": n, "held": avail, "id": x.get("id")})
            frac = n / st.shares
            removed = st.cost_basis * frac
            tax = st.div_alloc * frac * dividend_tax_rate(st.first_buy, d) if st.first_buy is not None else 0.0
            gross = n * price
            tax = min(tax, max(gross - fees, 0.0))
            st.realized_pnl += gross - fees - tax - removed
            st.cash_flow += gross - fees - tax
            st.div_tax_paid += tax
            st.fees_paid += fees
            st.cost_basis -= removed
            st.div_alloc -= st.div_alloc * frac
            st.shares -= n
            st.n_sells_since_open += 1
            _fifo_remove(st.lots, n)
            if st.shares <= 1e-6:
                st.realized_pnl -= st.cost_basis          # 浮点残差归入已实现
                st.shares, st.cost_basis, st.div_alloc, st.div_since_open, st.lots = 0.0, 0.0, 0.0, 0.0, []
                st.first_buy = st.open_date = None
                st.peak_shares = 0.0
        elif typ == "dividend":
            if st.shares <= EPS:
                st.errors.append(f"{d.date()} 记录了分红但当时没有持仓")
                continue
            cash = st.shares * (price or 0.0)
            st.div_alloc += cash
            st.div_since_open += cash
            st.div_total += cash
            st.cash_flow += cash
            st.actions.append({"date": d, "cash_dividend": cash, "shares_before": st.shares, "shares_after": st.shares,
                               "cash_per_share": price, "stk_div": 0.0, "evidence_id": f"user:txn:{x.get('id')}",
                               "source": "user"})
        elif typ == "adjust":
            if n > 0:
                if st.shares <= EPS:
                    st.first_buy = st.open_date = d
                    st.n_sells_since_open = 0
                    st.div_alloc = st.div_since_open = 0.0
                    st.peak_shares = 0.0
                before = st.shares
                st.shares += n
                st.peak_shares = max(st.peak_shares, st.shares)
                st.cost_basis += n * (price or 0.0)
                st.cash_flow -= n * (price or 0.0)
                st.lots.append(LotState(x.get("lot_id"), d, n))
            elif n < 0:
                if -n >= st.shares - 1e-6:
                    st.errors.append(f"{d.date()} 调整 {n:g} 股后持仓不为正（清仓请记卖出）")
                    continue
                before = st.shares
                st.shares += n
                _fifo_remove(st.lots, -n)
            else:
                continue
            st.actions.append({"date": d, "cash_dividend": 0.0, "shares_before": before, "shares_after": st.shares,
                               "cash_per_share": None, "stk_div": None, "evidence_id": f"user:txn:{x.get('id')}",
                               "source": "user_adjust"})
    return st


def value_position(st: PositionState, as_of, prices, ref, *, name: str = "") -> dict:
    """一只持仓在 as_of 收盘的估值。没有行情时市值等字段为 None 并说明原因（不编造价格）。"""
    d = pd.Timestamp(as_of).normalize()
    lc = prices.last_close(st.ticker, d) if prices is not None else None
    close, close_date = (lc if lc else (None, None))
    mv = st.shares * close if close is not None else None
    cost = st.cost_basis
    out = {
        "ticker": st.ticker, "name": name, "board": BOARD_CN.get(board_of(st.ticker), ""), "board_code": board_of(st.ticker),
        "shares": st.shares,
        "sellable_today": max(st.shares - st.bought_on(d), 0.0),      # as_of 当天能卖的（T+1：当天买入的不能卖）
        "sellable_next_session": st.shares,                           # 下一个交易日全部可卖
        "bought_today": st.bought_on(d),
        "peak_shares_since_open": st.peak_shares,
        "sold_fraction_since_open": (1 - st.shares / st.peak_shares) if st.peak_shares > EPS else 0.0,
        "avg_cost": cost / st.shares if st.shares > EPS else None,
        "diluted_cost": (cost - st.div_alloc) / st.shares if st.shares > EPS else None,
        "cost_basis": cost, "close": close, "close_date": None if close_date is None else str(close_date.date()),
        "stale_price": bool(close_date is not None and close_date < d),
        "market_value": mv,
        "unrealized_pnl": (mv - cost) if mv is not None else None,
        "unrealized_pct": ((mv - cost) / cost) if mv is not None and cost > 0 else None,
        "dividends_since_open": st.div_since_open, "dividends_alloc": st.div_alloc,
        "total_return_incl_div": ((mv + st.div_alloc - cost) / cost) if mv is not None and cost > 0 else None,
        "est_dividend_tax_if_sold": (st.div_alloc * dividend_tax_rate(st.first_buy, d)) if st.first_buy is not None else 0.0,
        "realized_pnl": st.realized_pnl, "dividend_tax_paid": st.div_tax_paid,
        "open_date": None if st.open_date is None else str(st.open_date.date()),
        "first_buy": None if st.first_buy is None else str(st.first_buy.date()),
        "holding_days": int((d - st.open_date).days) if st.open_date is not None else None,
        "holding_trading_days": ref.td_between(st.open_date, d) if st.open_date is not None and ref is not None else None,
        "oldest_lot_date": str(st.lots[0].date.date()) if st.lots else None,
        "n_sells_since_open": st.n_sells_since_open,
        "corporate_actions": [{k: (str(v.date()) if isinstance(v, pd.Timestamp) else v) for k, v in a.items()} for a in st.actions],
        "notes": [],
    }
    if close is None:
        out["notes"].append("没有行情（代码不在价格面板或 as_of 之前没有收盘价），市值与浮盈显示为 —")
    elif out["stale_price"]:
        out["notes"].append(f"最后收盘价日期 {close_date.date()} 早于 {d.date()}（停牌或行情未更新）")
    if out["bought_today"] > 0:
        out["notes"].append(f"今天买入 {out['bought_today']:g} 股，T+1 今天不可卖")
    return out


def value_account(txns_by_ticker: dict[str, list[dict]], as_of, prices, ref, *, capital: float | None = None) -> dict:
    """账户估值：每只股票重放 → 估值 → 权重（占持仓市值；设了本金时另给占本金的比例）。"""
    d = pd.Timestamp(as_of).normalize()
    rows, closed, ident = [], [], []
    for t, tx in sorted(txns_by_ticker.items()):
        st = replay(t, tx, ref.corporate_actions(t) if ref is not None else None, until=d)
        if st.shares <= EPS:
            closed.append({"ticker": t, "realized_pnl": st.realized_pnl, "dividends_total": st.div_total})
            ident.append(st.cash_flow - (st.realized_pnl + st.div_total))
            continue
        r = value_position(st, d, prices, ref, name=ref.name(t) if ref is not None else "")
        r["dividends_total"] = st.div_total
        if r["market_value"] is not None:
            ident.append(st.cash_flow + r["market_value"] - (st.realized_pnl + r["unrealized_pnl"] + st.div_total))
        rows.append(r)
    mv = [r["market_value"] for r in rows if r["market_value"] is not None]
    total_mv = float(np.sum(mv)) if mv else 0.0
    for r in rows:
        r["weight"] = r["market_value"] / total_mv if r["market_value"] is not None and total_mv > 0 else None
        r["weight_of_capital"] = r["market_value"] / capital if r["market_value"] is not None and capital else None
    missing = [r["ticker"] for r in rows if r["market_value"] is None]
    return {"as_of": str(d.date()), "positions": rows, "closed": closed,
            "summary": {"n_positions": len(rows), "market_value": total_mv if rows else 0.0,
                        "cost_basis": float(sum(r["cost_basis"] for r in rows)),
                        "unrealized_pnl": float(sum(r["unrealized_pnl"] for r in rows if r["unrealized_pnl"] is not None)),
                        "realized_pnl": float(sum(r["realized_pnl"] for r in rows) + sum(c["realized_pnl"] for c in closed)),
                        "dividends_since_open": float(sum(r["dividends_since_open"] for r in rows)),
                        "dividends_total": float(sum(r["dividends_total"] for r in rows) + sum(c["dividends_total"] for c in closed)),
                        "capital": capital, "exposure_of_capital": total_mv / capital if capital else None,
                        "missing_price": missing},
            "checks": {"cashflow_identity_max_abs": float(max((abs(x) for x in ident), default=0.0)),
                       "identity": "累计净现金流 + 市值 = 已实现 + 未实现 + 累计现金红利（逐只股票，含已清仓）",
                       "passed": bool(max((abs(x) for x in ident), default=0.0) < 0.01)}}
