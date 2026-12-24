"""日频价格矩阵 [交易日 × 股票]、选股池与前瞻收益。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from quantmind.research.a1min.market import is_a_share, read_qlib
from quantmind.research.a1min.scores import assert_before_holdout


@dataclass
class Panel:
    dates: np.ndarray          # int YYYYMMDD，升序
    codes: np.ndarray          # int32，升序
    raw_close: np.ndarray      # 不复权收盘，停牌为 NaN
    adj_close: np.ndarray      # 后复权收盘，停牌沿用上一次
    adj_open: np.ndarray       # 后复权开盘，停牌为 NaN
    adv_rank: np.ndarray       # 近 20 日平均成交额的名次（1 = 最大），无效为 inf

    def rows(self, ymd) -> np.ndarray:
        """日期 → 行号；必须是交易日。"""
        i = np.searchsorted(self.dates, ymd)
        if (i >= len(self.dates)).any() or (self.dates[i] != ymd).any():
            raise KeyError("not a trading day in the panel")
        return i

    def next_row(self, ymd) -> np.ndarray:
        """严格晚于该日期的第一个交易日的行号（可能等于总行数，表示面板之后）。"""
        return np.searchsorted(self.dates, ymd, side="right")

    def cols(self, code) -> np.ndarray:
        """股票代码 → 列号；不在面板里为 −1。"""
        j = np.searchsorted(self.codes, code)
        j = np.minimum(j, len(self.codes) - 1)
        return np.where(self.codes[j] == code, j, -1)

    def top(self, n: int) -> np.ndarray:
        return self.adv_rank <= n

    def forward_return(self, h: int = 20) -> np.ndarray:
        """t 日收盘后决策：次日开盘买入，再过 h 个交易日开盘卖出。卖出日停牌用最近收盘价；买入日停牌为 NaN。"""
        y = np.full(self.adj_open.shape, np.nan, "float32")
        out = np.where(np.isfinite(self.adj_open), self.adj_open, self.adj_close)
        y[:-1 - h] = out[1 + h:] / self.adj_open[1:-h] - 1
        return y


def load_panel(qlib_dir: Path | str, start, end) -> Panel:
    assert_before_holdout([end], "price window")
    names = sorted((p.name for p in (Path(qlib_dir) / "features").iterdir() if is_a_share(p.name)), key=lambda n: n[2:])
    dates, a = read_qlib(qlib_dir, names, ["open", "close", "factor", "volume", "amount"], start, end)
    ok = (a["volume"] > 0) & np.isfinite(a["open"]) & np.isfinite(a["close"]) & (a["factor"] > 0)
    adv = pd.DataFrame(np.where(ok, a["amount"], np.nan)).rolling(20, min_periods=10).mean()
    return Panel(dates=dates.strftime("%Y%m%d").astype("int64").to_numpy(), codes=np.array([int(n[2:]) for n in names], "int32"),
                 raw_close=np.where(ok, a["close"] / np.where(ok, a["factor"], 1), np.nan).astype("float32"),
                 adj_close=pd.DataFrame(np.where(ok, a["close"], np.nan)).ffill().to_numpy("float32"),
                 adj_open=np.where(ok, a["open"], np.nan).astype("float32"),
                 adv_rank=adv.rank(axis=1, ascending=False, method="first").fillna(np.inf).to_numpy("float32"))


__all__ = ["Panel", "load_panel"]
