"""财报、业绩预告、快报特征，以及"相对一致预期的超预期"。全部从公告日之后第一个交易日起可用。"""
from __future__ import annotations

import numpy as np
import pandas as pd

from quantmind.research.a1min.lake_nonprice import FUND_DEFS, fundamental_table, to_ymd
from quantmind.research.info.analyst import for_year
from quantmind.research.info.panel import Panel

FUND_AGE, FORECAST_AGE, SURPRISE_AGE = 160, 80, 60          # 有效期（交易日）
UP, DOWN = ("预增", "扭亏", "续盈", "略增"), ("预减", "首亏", "续亏", "略减")
EVENT_FEATURES: dict[str, str] = {
    "fc_type": "最近一次业绩预告的方向（+1 / 0 / −1）",
    "fc_mid": "最近一次业绩预告的变动幅度中值（%）",
    "ex_g": "最近一次业绩快报的净利同比（截断到 ±500%）",
    "sur": "最近一次年度业绩（预告、快报或年报）相对公告前一致预期的偏离，截断到 ±100%（至少 2 家机构）",
}


def latest_index(p: Panel, s: np.ndarray, a: np.ndarray, rows: np.ndarray, max_age: int) -> np.ndarray:
    """[日 × 股票]：到该日收盘为止最近一个事件的下标，超过 ``max_age`` 个交易日或没有则为 −1。事件须按 a 升序。"""
    m = np.full((len(p.dates), len(p.codes)), -1, "int32")
    k = (s >= 0) & (a < len(p.dates))
    m[a[k], s[k]] = np.flatnonzero(k)
    m = np.maximum.accumulate(m, axis=0)[rows]
    return np.where((m >= 0) & (rows[:, None] - a[m] <= max_age), m, -1)


def _spread(ix: np.ndarray, v: np.ndarray) -> np.ndarray:
    return np.where(ix >= 0, np.asarray(v, "float32")[ix], np.nan).astype("float32")


def statement_features(tables: dict[str, pd.DataFrame], p: Panel, rows: np.ndarray) -> dict[str, np.ndarray]:
    f = fundamental_table(tables["income"], tables["balancesheet"], tables["cashflow"], p.dates, tables.get("fina_indicator"))
    f = f.sort_values(["avail_date", "code"], kind="mergesort")
    ix = latest_index(p, p.cols(f["code"].astype(int).to_numpy()), p.rows(f["avail_date"].to_numpy()), rows, FUND_AGE)
    return {c: _spread(ix, f[c].to_numpy()) for c in FUND_DEFS if f[c].notna().any()}


def _events(t: pd.DataFrame, p: Panel) -> pd.DataFrame:
    t = t.assign(code=pd.to_numeric(t["ts_code"].astype("string").str.slice(0, 6), errors="coerce"), ann=to_ymd(t["ann_date"]), end=to_ymd(t["end_date"]))
    t = t[t["code"].notna() & (t["ann"] > 0)]
    t = t.assign(s=p.cols(t["code"].astype(int).to_numpy()), a=p.next_row(t["ann"].to_numpy()))
    return t[(t["s"] >= 0) & (t["a"] < len(p.dates))].sort_values(["a", "s", "end"], kind="mergesort").reset_index(drop=True)


def surprise(ev: pd.DataFrame, rep: dict[str, np.ndarray], window: int = 120) -> np.ndarray:
    """事件（s, a, fy, actual 万元）相对公告可用日之前一致预期的偏离。只用严格更早可用的研报。"""
    order = np.lexsort((rep["org"], rep["a"], rep["s"]))
    s, a, org = rep["s"][order], rep["a"][order], rep["org"][order]
    out = np.full(len(ev), np.nan)
    begin, end = np.searchsorted(s, ev["s"].to_numpy()), np.searchsorted(s, ev["s"].to_numpy(), side="right")
    for i, (b, e, t, fy, actual) in enumerate(zip(begin, end, ev["a"], ev["fy"], ev["actual"], strict=True)):
        lo, hi = b + np.searchsorted(a[b:e], t - window, side="right"), b + np.searchsorted(a[b:e], t, side="left")
        if hi - lo < 2 or not np.isfinite(actual):
            continue
        last = hi - 1 - np.unique(org[lo:hi][::-1], return_index=True)[1]
        x = for_year(rep, order[last], int(fy))
        x = x[np.isfinite(x)]
        if len(x) >= 2 and (c := np.median(x)) != 0:
            out[i] = np.clip((actual - c) / abs(c), -1, 1)
    return out


def event_features(tables: dict[str, pd.DataFrame], rep: dict[str, np.ndarray], p: Panel, rows: np.ndarray) -> dict[str, np.ndarray]:
    fc, ex, inc = (_events(tables[k], p) for k in ("forecast", "express", "income"))
    num = {k: (lambda c, t=t: pd.to_numeric(t[c], errors="coerce")) for k, t in (("fc", fc), ("ex", ex), ("inc", inc))}
    kind = fc["type"].astype(str)
    ix = latest_index(p, fc["s"].to_numpy(), fc["a"].to_numpy(), rows, FORECAST_AGE)
    base = num["ex"]("yoy_net_profit")                         # Tushare 的字段名有误导：这是去年同期净利润（元），不是增速
    out = {"fc_type": _spread(ix, np.where(kind.isin(UP), 1.0, np.where(kind.isin(DOWN), -1.0, 0.0))),
           "fc_mid": _spread(ix, ((num["fc"]("p_change_min") + num["fc"]("p_change_max")) / 2).clip(-500, 500)),
           "ex_g": _spread(latest_index(p, ex["s"].to_numpy(), ex["a"].to_numpy(), rows, FORECAST_AGE),
                           ((num["ex"]("n_income") - base) / base.abs().where(base != 0)).clip(-5, 5))}
    actual = [(fc, (num["fc"]("net_profit_min") + num["fc"]("net_profit_max")) / 2), (ex, num["ex"]("n_income") / 1e4),
              (inc, num["inc"]("n_income_attr_p") / 1e4)]
    ev = pd.concat([t[["s", "a", "end"]].assign(actual=v) for t, v in actual], ignore_index=True)
    ev = ev[ev["end"] % 10000 == 1231].assign(fy=lambda x: x["end"] // 10000).drop_duplicates(["s", "a", "fy"])
    ev = ev.sort_values(["a", "s"], kind="mergesort").reset_index(drop=True)
    ev["sur"] = surprise(ev, rep)
    ev = ev[ev["sur"].notna()].reset_index(drop=True)
    out["sur"] = _spread(latest_index(p, ev["s"].to_numpy(), ev["a"].to_numpy(), rows, SURPRISE_AGE), ev["sur"].to_numpy())
    return out


__all__ = ["EVENT_FEATURES", "event_features", "latest_index", "statement_features", "surprise"]
