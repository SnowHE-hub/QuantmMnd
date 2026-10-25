"""quantmind.v2.holdings.prices — 行情访问（估值与卖出规则共用）.

默认数据源是 `quantmind.line_a.api_analytics.market()`：价格面板的宽表（未复权 OHLC、pre_close、成交量（手）、复权因子，
从 2026-01-01 起）。宽表起点之前的历史（建仓早于 2026 年、或历史日期的诊断）从同一个价格面板文件按代码 / 日期过滤读取：
- `preload(代码列表, 起点)`：一次读出多只股票在宽表起点之前的历史（不逐只扫描面板）；
- `from_panel(起, 止)`：按日期窗口直接从面板建宽表（历史日期的诊断、换股候选的截面波动 / beta 用）。
指数收盘从数据湖 index_daily ∪ index_daily_extra 按代码读全历史（基准对比用）。
测试用 `WidePrices.from_long(合成长表)` 注入，接口相同。只读，不写任何文件。
`market_prices()`：进程内缓存的 from_market()（按价格面板文件名与修改时间失效），接口服务的每个请求共用一份。
"""
from __future__ import annotations

import threading
from pathlib import Path

import numpy as np
import pandas as pd

COLS = ("open", "high", "low", "close", "pre_close", "vol")
LAKE = Path("/home/lenovo/projects/quantmind/data/lake")
HIST_CACHE_MAX = 4096                     # 单只股票日线缓存的条数上限（长驻服务里防止无限增长）
_MARKET: dict = {}
_MARKET_LOCK = threading.Lock()


def market_prices() -> WidePrices:
    """缓存的 WidePrices.from_market()：价格面板文件或其修改时间变了才重建。"""
    from quantmind.line_a import api_analytics as aa
    f = Path(aa._panel_file())
    key = (f.name, f.stat().st_mtime)
    with _MARKET_LOCK:
        if _MARKET.get("key") != key:
            _MARKET.clear()
            _MARKET.update(key=key, prices=WidePrices.from_market())
        return _MARKET["prices"]


class WidePrices:
    """宽表行情：m = {open, high, low, close, pre_close, vol, adj, idx_close}（index = 交易日，columns = 代码）。"""

    def __init__(self, m: dict, *, batch_loader=None, index_loader=None, source: str = ""):
        self.m = m
        self.dates = m["close"].index
        self.batch_loader = batch_loader          # (代码列表, 起, 止) → {代码: 长表}；补宽表起点之前的历史
        self.index_loader = index_loader          # 指数代码 → 收盘序列（全历史）
        self.source = source
        self._older: dict[str, pd.DataFrame] = {}
        self._hist: dict[tuple, pd.DataFrame] = {}
        self._idx: dict[str, pd.Series | None] = {}

    # ---------------------------------------------------------------- 构造
    @classmethod
    def from_market(cls) -> WidePrices:
        from quantmind.line_a import api_analytics as aa
        return cls(aa.market(), batch_loader=_panel_history, index_loader=_lake_index,
                   source=f"{Path(aa._panel_file()).name}（api_analytics.market）")

    @classmethod
    def from_panel(cls, start, end) -> WidePrices:
        """价格面板里 [start, end] 的全部股票（只读这几列、按日期过滤）。"""
        import pyarrow.dataset as pds

        from quantmind.line_a import api_analytics as aa
        cols = ["ts_code", "trade_date", *COLS, "adj_factor"]
        f = (pds.field("trade_date") >= pd.Timestamp(start)) & (pds.field("trade_date") <= pd.Timestamp(end))
        t = pds.dataset(aa._panel_file()).to_table(columns=cols, filter=f).to_pandas()
        w = cls.from_long(t, source=f"{Path(aa._panel_file()).name}（{pd.Timestamp(start).date()}～{pd.Timestamp(end).date()}）")
        w.batch_loader, w.index_loader = _panel_history, _lake_index
        return w

    @classmethod
    def from_long(cls, df: pd.DataFrame, index_close: pd.DataFrame | None = None, source: str = "synthetic") -> WidePrices:
        t = df.copy()
        t["trade_date"] = pd.to_datetime(t["trade_date"]).dt.normalize()
        t = t.drop_duplicates(["trade_date", "ts_code"], keep="last")

        def wide(c):
            return t.pivot(index="trade_date", columns="ts_code", values=c).sort_index().astype("float64")
        m = {c: wide(c) for c in COLS}
        m["adj"] = wide("adj_factor").ffill() if "adj_factor" in t else m["close"] * 0 + 1.0
        m["idx_close"] = index_close if index_close is not None else pd.DataFrame(index=m["close"].index)
        return cls(m, source=source)

    # ---------------------------------------------------------------- 查询
    def has(self, t: str) -> bool:
        return t in self.m["close"].columns

    def last_close(self, t: str, d) -> tuple[float, pd.Timestamp] | None:
        """d 当天及以前最后一根有收盘价的 K 线：（未复权收盘价, 日期）。"""
        if t not in self.m["close"].columns:
            return None
        s = self.m["close"][t].loc[: pd.Timestamp(d)].dropna()
        if s.empty:
            return None
        return float(s.iloc[-1]), pd.Timestamp(s.index[-1])

    def preload(self, tickers, start) -> None:
        first = self.dates[0] if len(self.dates) else None
        need = [t for t in dict.fromkeys(tickers) if t not in self._older]
        if not need or self.batch_loader is None or first is None or pd.Timestamp(start) >= first:
            return
        got = self.batch_loader(need, pd.Timestamp(start), first)
        for t in need:
            self._older[t] = got.get(t, pd.DataFrame(columns=[*COLS, "adj"]))

    def history(self, t: str, start=None, end=None) -> pd.DataFrame:
        """单只股票的日线（未复权 open/high/low/close/pre_close、vol（手）、adj），只含有收盘价的交易日，升序。"""
        key = (t, None if start is None else pd.Timestamp(start), None if end is None else pd.Timestamp(end))
        if key in self._hist:
            return self._hist[key]
        parts = []
        first = self.dates[0] if len(self.dates) else None
        if start is not None and (first is None or pd.Timestamp(start) < first):
            self.preload([t], start)
            older = self._older.get(t)
            if older is not None and len(older):
                parts.append(older)
        if t in self.m["close"].columns:
            parts.append(pd.DataFrame({c: self.m[c][t] for c in COLS} | {"adj": self.m["adj"][t]}))
        # 没有这只股票时返回带 DatetimeIndex 的空表（否则按日期过滤会抛 TypeError，Judge P5.1 §7）
        h = pd.concat(parts) if parts else pd.DataFrame(columns=[*COLS, "adj"], index=pd.DatetimeIndex([], name="trade_date"))
        h = h[~h.index.duplicated(keep="last")].sort_index()
        if start is not None:
            h = h[h.index >= pd.Timestamp(start)]
        if end is not None:
            h = h[h.index <= pd.Timestamp(end)]
        h = h[h["close"].notna()]
        if len(self._hist) >= HIST_CACHE_MAX:
            self._hist.clear()
        self._hist[key] = h
        return h

    def index_close(self, code: str) -> pd.Series | None:
        if code in self._idx:
            return self._idx[code]
        s = None
        if self.index_loader is not None:
            s = self.index_loader(code)
        if s is None or s.empty:
            ic = self.m.get("idx_close")
            s = ic[code].dropna().sort_index() if ic is not None and code in getattr(ic, "columns", []) else None
        self._idx[code] = s
        return s


def qfq(h: pd.DataFrame, as_of) -> pd.DataFrame:
    """按 as_of 的复权因子前复权：价格换算成"今天的股数口径"，止损价等可以直接和今天的报价比较。
    open/high/low/close/pre_close 前复权；raw_* 保留未复权价（涨跌停判断用）；vol 是前复权后的股数口径成交量。"""
    if h is None or h.empty:
        return pd.DataFrame()
    x = h[h.index <= pd.Timestamp(as_of)].copy()
    if x.empty:
        return x
    adj = x["adj"].ffill()
    last = adj.iloc[-1]
    f = pd.Series(1.0, index=x.index) if last != last or last <= 0 else (adj / last).fillna(1.0)
    out = pd.DataFrame(index=x.index)
    for c in ("open", "high", "low", "close", "pre_close"):
        out[f"raw_{c}"] = x[c]
        out[c] = x[c] * f
    # pre_close 是上一交易日未复权收盘；当天除权时，交易所的 pre_close 已是除权后的价格，所以只乘当天因子会偏差，
    # 这里用前一根前复权收盘代替（停牌缺口时保持原值）。
    prev = out["close"].shift()
    out["pre_close"] = np.where(prev.notna(), prev, out["pre_close"])
    out["vol"] = x["vol"] * 100.0 / f.replace(0, np.nan)        # 手 → 股，按前复权口径
    out["adj"] = adj
    return out


def _panel_history(tickers: list[str], start: pd.Timestamp, end: pd.Timestamp | None) -> dict[str, pd.DataFrame]:
    import pyarrow.dataset as pds

    from quantmind.line_a import api_analytics as aa
    f = pds.field("ts_code").isin(list(tickers)) & (pds.field("trade_date") >= start)
    if end is not None:
        f = f & (pds.field("trade_date") < end)
    cols = ["ts_code", "trade_date", *COLS, "adj_factor"]
    x = pds.dataset(aa._panel_file()).to_table(columns=cols, filter=f).to_pandas()
    out = {}
    if x.empty:
        return out
    x["trade_date"] = pd.to_datetime(x["trade_date"]).dt.normalize()
    for t, g in x.groupby("ts_code"):
        g = g.drop_duplicates("trade_date", keep="last").set_index("trade_date").sort_index()
        out[t] = g[list(COLS)].astype("float64").assign(adj=g["adj_factor"].astype("float64").ffill())
    return out


def _lake_index(code: str) -> pd.Series | None:
    parts = []
    for f in ("index_daily.parquet", "index_daily_extra.parquet"):      # 两个文件的日期列类型不同
        p = LAKE / f
        if p.exists():
            x = pd.read_parquet(p, columns=["ts_code", "trade_date", "close"], filters=[("ts_code", "==", code)])
            x["trade_date"] = pd.to_datetime(x["trade_date"].astype(str).str.replace("-", "").str.slice(0, 8), format="%Y%m%d")
            parts.append(x)
    if not parts:
        return None
    i = pd.concat(parts).drop_duplicates("trade_date", keep="last").set_index("trade_date")["close"].sort_index()
    return i.astype("float64").dropna() if len(i) else None
