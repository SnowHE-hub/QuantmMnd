"""T-064：官方引擎的涨跌停判断漏掉多少触板日。只看行情，不涉及任何模型分数。

用法：PYTHONPATH=. python docs/work/evidence/T-064/limit_check.py <引擎长表.parquet> [起始日 结束日]
"""
from __future__ import annotations

import sys

import numpy as np
import pandas as pd

from quantmind.backtest.wf_costs import price_limit_pct
from quantmind.execution.nav_engine import PriceStore
from quantmind.research.a1min import market as mk
from quantmind.research.a1min.limits import limit_cents


def main(path: str, start: str = "2021-02-01", end: str = "2021-02-10") -> None:
    p = mk.load_panel(path, pd.Timestamp(start) - pd.Timedelta(days=30), end)
    px = PriceStore(p, p["trade_date"].min(), p["trade_date"].max())
    q = p[(p["trade_date"] >= start) & p["pre_close"].notna()]
    lim = [limit_cents(c, price_limit_pct(t, d)) for c, t, d in zip(q["pre_close"], q["ts_code"], q["trade_date"], strict=True)]
    dn, up = np.array(lim).T
    hi, lo = np.rint(q["high"].to_numpy() * 100), np.rint(q["low"].to_numpy() * 100)
    keys = list(zip(q["trade_date"], q["ts_code"], strict=True))
    buy = np.array([px.buy_blocked(d, t) is not None for d, t in keys])
    sell = np.array([px.sell_blocked(d, t) is not None for d, t in keys])
    intraday = (q["close"] / q["open"] - 1).to_numpy()
    print(f"{start} 至 {end}，{len(q)} 条记录")
    for name, touch, blocked in (("最高价触及涨停", hi >= up, buy), ("最低价触及跌停", lo <= dn, sell)):
        miss = touch & ~blocked
        print(f"{name} {touch.sum()} 条，官方引擎漏掉 {miss.sum()} 条（{miss.sum() / touch.sum():.0%}）；漏掉的当天开盘到收盘平均 {intraday[miss].mean():+.2%}")
    print(f"全部记录当天开盘到收盘平均 {intraday.mean():+.2%}")


if __name__ == "__main__":
    main(*sys.argv[1:])
