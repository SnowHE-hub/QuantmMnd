"""涨跌停判断的三种口径（T-064）。官方引擎 ``nav_engine.py`` 不改，这里只换引擎用的价格仓库。

- ``official``（``FastPriceStore``）：官方引擎现状。``PriceStore`` 把价格存成 float32，再与两位小数的涨跌停价比较
  （容差 1e-9），例如最高价 6.08 存成 6.0799999，小于涨停价 6.08，于是漏掉约四成触板日（T-052 首次发现）。
- ``exact``（``ExactLimitPriceStore``）：引擎文档写的规则，按"分"精确实现——当日最高价触及涨停则不能买，
  当日最低价触及跌停则不能卖。
- ``open``（``OpenLimitPriceStore``）：只看开盘价是否已在涨跌停价上。引擎按开盘价成交，盘中后来才触板在开盘时并不知道，
  所以 ``exact`` 偏严、这一种更接近实际。

涨跌停价按交易所规则：昨收 × (1 ± 幅度)，四舍五入到分。其余行为与 ``PriceStore`` 完全相同；
``last_price_upto`` 换成数组下标查询，返回值逐位相同，只为提速。
"""
from __future__ import annotations

import pandas as pd

from quantmind.backtest.wf_costs import price_limit_pct
from quantmind.execution.nav_engine import (
    R_LIMIT_DOWN,
    R_LIMIT_UP,
    R_ONE_LINE,
    R_SUSPENDED,
    PriceStore,
)


def limit_cents(pre_close: float, pct: float) -> tuple[int, int]:
    """(跌停价, 涨停价)，单位：分。整数运算，半分进位。``pct`` 如 0.1 / 0.2 / 0.05。"""
    c, k = round(pre_close * 100), round(pct * 100)
    return (c * (100 - k) + 50) // 100, (c * (100 + k) + 50) // 100


class FastPriceStore(PriceStore):
    """与 ``PriceStore`` 逐位相同，只把逐格查价换成数组下标（引擎每天对每只持仓要查多次）。"""

    def __init__(self, prices: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp):
        super().__init__(prices, start, end)
        self._last = self.adj_close_ffill.to_numpy()
        self._row = {t: i for i, t in enumerate(self.calendar)}
        self._col = {t: j for j, t in enumerate(self.adj_close_ffill.columns)}

    def last_price_upto(self, d: pd.Timestamp, ticker: str) -> float | None:
        i, j = self._row.get(d), self._col.get(ticker)
        if j is None:
            return None
        if i is None:
            return super().last_price_upto(d, ticker)
        v = float(self._last[i, j])
        return None if v != v else v


class ExactLimitPriceStore(FastPriceStore):
    """涨跌停按分精确判断。"""

    @classmethod
    def from_store(cls, store: FastPriceStore) -> ExactLimitPriceStore:
        """与 ``store`` 共用同一批宽表（只读），省去再透视一次。"""
        new = cls.__new__(cls)
        new.__dict__.update(store.__dict__)
        return new

    #: 判断买入 / 卖出受限时看哪一列价格
    buy_col, sell_col = "high_raw", "low_raw"

    def _cents(self, col: str, d: pd.Timestamp, ticker: str) -> int:
        return round(float(getattr(self, col).at[d, ticker]) * 100)

    def _limits(self, d: pd.Timestamp, ticker: str) -> tuple[int, int, int] | None:
        """(跌停, 昨收, 涨停)，单位分；没有昨收（面板里第一天）返回 None，与官方引擎一样不拦。"""
        pre = float(self.pre_close_raw.at[d, ticker])
        if pre != pre:
            return None
        dn, up = limit_cents(pre, price_limit_pct(ticker, d))
        return dn, round(pre * 100), up

    def buy_blocked(self, d: pd.Timestamp, ticker: str) -> str | None:
        if not self.has_bar(d, ticker):
            return R_SUSPENDED
        if (lim := self._limits(d, ticker)) is None:
            return None
        if self._cents(self.buy_col, d, ticker) >= lim[2]:
            return R_LIMIT_UP
        hi, lo = self._cents("high_raw", d, ticker), self._cents("low_raw", d, ticker)
        return R_ONE_LINE if hi == lo and hi > lim[1] else None

    def sell_blocked(self, d: pd.Timestamp, ticker: str) -> str | None:
        if not self.has_bar(d, ticker):
            return R_SUSPENDED
        if (lim := self._limits(d, ticker)) is None:
            return None
        if self._cents(self.sell_col, d, ticker) <= lim[0]:
            return R_LIMIT_DOWN
        hi, lo = self._cents("high_raw", d, ticker), self._cents("low_raw", d, ticker)
        return R_ONE_LINE if hi == lo and hi < lim[1] else None


class OpenLimitPriceStore(ExactLimitPriceStore):
    """只看开盘价是否已在涨跌停价上。"""

    buy_col, sell_col = "open_raw", "open_raw"


def stores(prices: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp) -> dict[str, FastPriceStore]:
    """三种口径，共用同一批宽表。"""
    base = FastPriceStore(prices, start, end)
    return {"exact": ExactLimitPriceStore.from_store(base), "official": base, "open": OpenLimitPriceStore.from_store(base)}


__all__ = ["ExactLimitPriceStore", "FastPriceStore", "OpenLimitPriceStore", "limit_cents", "stores"]
