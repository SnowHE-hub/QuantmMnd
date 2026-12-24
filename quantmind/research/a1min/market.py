"""价格面板：统一成引擎需要的长表。

引擎（``nav_engine.PriceStore``）要不复权的 OHLC、交易所口径的昨收、复权因子和成交额（千元）。两个来源：
- ``load_panel``        项目自己的 ``alpha_prices_panel_v6_*.parquet``（正式来源）；
- ``panel_from_qlib``   公开日线（qlib 目录格式，价格已后复权），反算出不复权价。

两者都去掉北交所：引擎把表里全部股票都当候选池，而模型与基准都不含北交所。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from quantmind.research.a1min.scores import assert_before_holdout, to_ts_code

ENGINE_COLS = ["ts_code", "trade_date", "open", "high", "low", "close", "pre_close", "adj_factor", "amount"]


def is_a_share(name: str) -> bool:
    """qlib 目录名（sh600519 / sz000001 / bj430047 / sh000300）是否沪深 A 股。"""
    return (name[:2] == "sh" and name[2] == "6") or (name[:2] == "sz" and name[2:4] in ("00", "30"))


def read_qlib(qlib_dir: Path | str, names: list[str], fields: list[str], start, end,
              workers: int = 16) -> tuple[pd.DatetimeIndex, dict[str, np.ndarray]]:
    """读 qlib 二进制（首个 float32 是起始下标，其后逐日）→ 每个字段一个 [日 × 股票] 矩阵。"""
    root = Path(qlib_dir)
    cal = pd.DatetimeIndex((root / "calendars/day.txt").read_text().split())
    lo, hi = cal.searchsorted(pd.Timestamp(start)), cal.searchsorted(pd.Timestamp(end), side="right")
    out = {f: np.full((hi - lo, len(names)), np.nan, np.float64) for f in fields}

    def one(j: int) -> None:
        for f in fields:
            p = root / "features" / names[j] / f"{f}.day.bin"
            if not p.exists():
                continue
            a = np.fromfile(p, dtype="<f4")
            s, v = int(a[0]), a[1:]
            g0, g1 = max(s, lo), min(s + len(v), hi)
            if g1 > g0:
                out[f][g0 - lo:g1 - lo, j] = v[g0 - s:g1 - s]

    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(one, range(len(names))))
    return cal[lo:hi], out


def panel_from_qlib(qlib_dir: Path | str, start, end) -> pd.DataFrame:
    """公开日线 → 引擎长表。当日没有成交量、开盘价或收盘价的视为停牌，不出行。

    昨收 = 上一个有成交日的后复权收盘价 / 当日复权因子，四舍五入到分，即除权除息后的参考价。
    """
    assert_before_holdout([end], "price window")
    names = sorted(p.name for p in (Path(qlib_dir) / "features").iterdir() if is_a_share(p.name))
    dates, a = read_qlib(qlib_dir, names, ["open", "high", "low", "close", "volume", "amount", "factor"], start, end)
    fac = a["factor"]
    ok = (a["volume"] > 0) & np.isfinite(a["open"]) & np.isfinite(a["close"]) & np.isfinite(fac) & (fac > 0)
    prev = pd.DataFrame(np.where(ok, a["close"], np.nan)).ffill().shift(1).to_numpy()
    t, s = np.nonzero(ok)
    tick = np.array([to_ts_code(n[2:]) for n in names])

    def raw(x: np.ndarray) -> np.ndarray:
        return np.round(x[t, s] / fac[t, s], 2)

    out = pd.DataFrame({"ts_code": pd.Categorical.from_codes(s, categories=tick), "trade_date": dates[t],
                        "open": raw(a["open"]), "high": raw(a["high"]), "low": raw(a["low"]),
                        "close": raw(a["close"]), "pre_close": raw(prev), "adj_factor": fac[t, s],
                        "amount": a["amount"][t, s]})
    out["ts_code"] = out["ts_code"].astype(str)
    return out[ENGINE_COLS]


def load_panel(path: Path | str, start, end) -> pd.DataFrame:
    """读引擎长表 [start, end]，去掉北交所；窗口触到留出期就拒绝。"""
    assert_before_holdout([end], "price window")
    lo, hi = pd.Timestamp(start), pd.Timestamp(end)
    d = pq.read_table(path, columns=ENGINE_COLS).to_pandas()
    d["trade_date"] = pd.to_datetime(d["trade_date"]).dt.normalize()
    d = d[(d["trade_date"] >= lo) & (d["trade_date"] <= hi) & ~d["ts_code"].astype(str).str.endswith(".BJ")]
    return d.reset_index(drop=True)


def index_close_from_qlib(qlib_dir: Path | str, name: str, start, end) -> pd.Series:
    dates, a = read_qlib(qlib_dir, [name], ["close"], start, end, workers=1)
    return pd.Series(a["close"][:, 0], index=dates, name=name).dropna()


def wide(prices: pd.DataFrame, col: str) -> pd.DataFrame:
    return prices.pivot(index="trade_date", columns="ts_code", values=col).sort_index().sort_index(axis=1).astype("float64")


__all__ = ["ENGINE_COLS", "index_close_from_qlib", "is_a_share", "load_panel", "panel_from_qlib", "read_qlib", "wide"]
