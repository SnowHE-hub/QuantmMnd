"""引擎和对照要用的日频量，全部只用 ≤ as_of 的价格与成交额。

- ``pool_mask``      当日 PIT 选股池：近 20 日平均成交额前 1500（与 ``PriceStore.universe_topn`` 同一规则）
- ``amihud_v6``      滑点分档用的 amihud，与 v6_1 面板的 ``amihud_illiquidity`` 同一定义
- ``rolling_beta``   个股日收益对市场日收益的滚动回归斜率，供 beta 分层
- ``naive_four``     固定不变的四因子对照：不拟合、不调参，任何新模型都要和它比
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from quantmind.research.a1min.market import wide

NAIVE_FACTORS = ("overnight_mean_20d(+)", "volatility_20d(-)", "return_5d(-)", "amount_ratio_5_60d(-)")


class Daily:
    """一次性把长表转成宽表，供下面各函数共用。"""

    def __init__(self, prices: pd.DataFrame):
        self.close = wide(prices, "close")
        fac = wide(prices, "adj_factor")
        self.adj_close = self.close * fac
        self.adj_open = wide(prices, "open") * fac
        self.amount = wide(prices, "amount")
        self.dates: pd.DatetimeIndex = self.close.index
        self.tickers: pd.Index = self.close.columns
        self.ret = self.adj_close.pct_change(fill_method=None)      # 任一日停牌则缺失，与引擎基准相同

    def rows(self, as_of) -> np.ndarray:
        i = self.dates.get_indexer(pd.DatetimeIndex(as_of))
        if (i < 0).any():
            raise KeyError("as_of not in the price calendar")
        return i


def pool_mask(d: Daily, n: int = 1500) -> pd.DataFrame:
    adv = d.amount.rolling(20, min_periods=10).mean()
    # 并列按 PriceStore 的 sort_values().head(n) 处理时顺序不定，但成交额并列在实际数据里不出现
    return adv.rank(axis=1, ascending=False, method="first") <= n


def _stack(rows: dict[pd.Timestamp, np.ndarray], tickers: pd.Index, name: str) -> pd.DataFrame:
    f = pd.DataFrame(rows, index=tickers).T
    f.index.name, f.columns.name = "as_of", "ticker"
    return f.stack(future_stack=True).rename(name).to_frame().dropna()


def amihud_v6(d: Daily, as_of, *, window: int = 63, lookback: int = 280) -> pd.DataFrame:
    """mean(|不复权日收益| / 成交额) × 1e9，取末 63 行；近 280 行内有成交的天数 < 63 的不给值（引擎按 30 bp 计）。"""
    r = d.close.pct_change(fill_method=None).abs().to_numpy()
    a = d.amount.where(d.amount > 0).to_numpy()
    x = r / a
    has = d.close.notna().to_numpy()
    out = {}
    for t, i in zip(pd.DatetimeIndex(as_of), d.rows(as_of), strict=True):
        w = x[max(i - window + 1, 0):i + 1]
        k = np.isfinite(w)
        n = k.sum(0)
        v = np.where(n > 0, np.where(k, w, 0).sum(0) / np.maximum(n, 1), np.nan) * 1e9
        v[has[max(i - lookback + 1, 0):i + 1].sum(0) < window] = np.nan
        out[t] = v
    return _stack(out, d.tickers, "amihud_illiquidity")


def pool_return(d: Daily, n: int = 1500) -> pd.Series:
    """选股池等权日收益；t 日的成分用 t−1 日收盘后的选股池。"""
    m = pool_mask(d, n).shift(1, fill_value=False)
    return d.ret.where(m).mean(axis=1).rename("pool")


def rolling_beta(d: Daily, market: pd.Series, as_of, window: int, min_obs: int, name: str) -> pd.DataFrame:
    y_all, x_all = d.ret.to_numpy(), market.reindex(d.dates).to_numpy()
    out = {}
    for t, i in zip(pd.DatetimeIndex(as_of), d.rows(as_of), strict=True):
        y, x = y_all[max(i - window + 1, 0):i + 1], x_all[max(i - window + 1, 0):i + 1]
        k = np.isfinite(y) & np.isfinite(x)[:, None]
        n = np.maximum(k.sum(0), 1)
        xx = np.where(k, np.nan_to_num(x)[:, None], 0.0)
        yy = np.where(k, np.nan_to_num(y), 0.0)
        mx, my = xx.sum(0) / n, yy.sum(0) / n
        cov, var = (xx * yy).sum(0) / n - mx * my, (xx * xx).sum(0) / n - mx * mx
        out[t] = np.where((k.sum(0) >= min_obs) & (var > 1e-18), cov / np.where(var > 0, var, 1), np.nan)
    return _stack(out, d.tickers, name)


def naive_four(d: Daily, as_of, n_pool: int = 1500) -> pd.DataFrame:
    """四个因子在当日选股池内各取分位、等权平均。符号事先写定：
    20 日平均隔夜收益（+）、20 日波动率（−）、5 日收益（−）、5 日 / 60 日平均成交额（−）。
    滚动均值要求窗口内至少 60% 的天数有成交。"""
    prev = d.adj_close.ffill().shift(1)
    on = d.adj_open / prev - 1
    cc = d.adj_close / prev - 1
    amt = d.amount.where(d.adj_close.notna())
    last = d.adj_close.ffill()

    def mean(x: pd.DataFrame, w: int) -> pd.DataFrame:
        return x.rolling(w, min_periods=int(np.ceil(0.6 * w))).mean()

    f = [mean(on, 20), -cc.rolling(20, min_periods=12).std(ddof=0), -(last / last.shift(5) - 1),
         -(mean(amt, 5) / mean(amt, 60))]
    pool = pool_mask(d, n_pool)
    idx = d.dates[d.rows(as_of)]
    ranks = [x.loc[idx].where(pool.loc[idx]).rank(axis=1, pct=True) for x in f]
    n = sum(r.notna().astype(int) for r in ranks)
    s = sum(r.fillna(0.0) for r in ranks) / n.where(n > 0)
    s.index.name, s.columns.name = "as_of", "ticker"
    return s.stack(future_stack=True).rename("score").dropna().reset_index()


__all__ = ["NAIVE_FACTORS", "Daily", "amihud_v6", "naive_four", "pool_mask", "pool_return", "rolling_beta"]
