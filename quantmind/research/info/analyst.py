"""研报特征。每份研报从报告日之后第一个交易日收盘起可用。

窗口按交易日计：20 / 60 / 120 日约等于 1 / 3 / 6 个月。"一致预期"= 近 120 日内每家机构最近一份报告的中位数。

这一组只装"研报说了什么"，不装价格信息：前瞻市盈率倒数和目标价空间都用报告日当天的股价算。若改用现价，
"EPS ÷ 现价"会带上报告日以来的涨跌，等于混进了反转因子——内容随机的假研报都能因此得到 +0.06 的 IC（T-065 负对照）。
现价口径的估值和反转 v1 里已经有了。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from quantmind.research.info.panel import Panel

FEATURES: dict[str, str] = {
    "rev_20": "近 20 日研报的盈利预测修正均值（同一机构、同一预测年度，与其上一次预测相比，截断到 ±100%）",
    "rev_60": "同上，近 60 日",
    "rev_120": "同上，近 120 日",
    "up_60": "近 60 日上调占比 − 下调占比（变动超过 1% 才算）",
    "nrep_20": "近 20 日研报数",
    "nrep_120": "近 120 日研报数",
    "nrep_trend": "近 20 日研报数 / 近 120 日月均研报数",
    "norg_120": "近 120 日覆盖机构数",
    "newcov_60": "近 60 日首次覆盖（该机构此前一年没有写过）的机构数",
    "ep1": "本年度预测 EPS / 报告日股价（各机构中位数）",
    "g12": "一致预期下一年净利 / 本年 − 1",
    "disp": "各机构本年净利预测的标准差 / |均值|（至少 3 家）",
    "cons_chg_60": "本年度一致预期净利，与 60 个交易日前相比的变化",
    "rating_60": "近 60 日评级均值（5 = 买入）",
    "rating_chg": "近 60 日评级均值 − 之前 60 日",
    "tp_up": "目标价 / 报告日股价 − 1（各机构中位数）",
    "age": "距最近一份研报的交易日数",
}
YEAR_DAYS = 365


def report_table(r: pd.DataFrame, p: Panel) -> dict[str, np.ndarray]:
    """盈利预测长表 → 每份研报（股票 × 机构 × 日期）一行，按可用日排序的列数组。"""
    org = r["org"].cat.codes.to_numpy() if isinstance(r["org"].dtype, pd.CategoricalDtype) else pd.factorize(r["org"])[0]
    r = r.assign(org=org.astype("int32"))
    r = r.groupby(["code", "org", "fy", "date"], as_index=False, observed=True)[["np", "eps", "rating", "tp"]].median()
    r = r.sort_values(["code", "org", "fy", "date"], kind="mergesort").reset_index(drop=True)
    day = pd.to_datetime(r["date"].astype(str), format="%Y%m%d")
    g = r.groupby(["code", "org", "fy"])
    recent = (day - day.groupby([r["code"], r["org"], r["fy"]]).shift(1)).dt.days.le(YEAR_DAYS) & (r["fy"] > 0)

    def change(c: str) -> pd.Series:
        prev = g[c].shift(1).where(recent)
        return ((r[c] - prev) / prev.abs().where(prev != 0)).clip(-1, 1)

    r["rev"] = change("np").fillna(change("eps"))
    r["year"] = r["date"] // 10000
    key = ["code", "org", "date"]
    rep = r.groupby(key).agg(rev=("rev", "mean"), rating=("rating", "median"), tp=("tp", "median"), year=("year", "first"))
    for k in range(3):                                                    # f0 / f1 / f2：报告当年、下一年、再下一年
        x = r[r["fy"] == r["year"] + k].set_index(key)
        rep[f"f{k}"], rep[f"e{k}"] = x["np"], x["eps"]
    rep = rep.reset_index()
    prev = rep.groupby(["code", "org"])["date"].shift(1)
    gap = (pd.to_datetime(rep["date"].astype(str)) - pd.to_datetime(prev.astype("Int64").astype("string"), format="%Y%m%d")).dt.days
    rep["first"] = ~gap.le(YEAR_DAYS)
    rep["s"], rep["a"] = p.cols(rep["code"].to_numpy()), p.next_row(rep["date"].to_numpy())
    rep = rep[(rep["s"] >= 0) & (rep["a"] > 0) & (rep["a"] < len(p.dates))]
    rep = rep.sort_values(["a", "s", "org"], kind="mergesort")
    out = {c: rep[c].to_numpy() for c in ("s", "a", "org", "year", "rev", "rating", "tp", "f0", "f1", "f2", "e0", "e1", "e2", "first")}
    out["price"] = pd.DataFrame(p.raw_close).ffill().to_numpy()[out["a"] - 1, out["s"]]        # 报告日（或之前最近交易日）的不复权收盘价
    return out


def _mean(s: np.ndarray, x: np.ndarray, n: int) -> np.ndarray:
    k = np.isfinite(x)
    c = np.bincount(s[k], minlength=n)
    return np.where(c > 0, np.bincount(s[k], x[k], n) / np.maximum(c, 1), np.nan)


def _median(s: np.ndarray, x: np.ndarray, n: int) -> np.ndarray:
    k = np.isfinite(x)
    s, x = s[k], x[k]
    o = np.lexsort((x, s))
    x, c = x[o], np.bincount(s, minlength=n)
    first, out, h = np.cumsum(c) - c, np.full(n, np.nan), c > 0
    out[h] = (x[first[h] + (c[h] - 1) // 2] + x[first[h] + c[h] // 2]) / 2
    return out


def _latest(r: dict[str, np.ndarray], lo: int, hi: int) -> np.ndarray:
    """[lo, hi) 行里每个（股票, 机构）最后一份报告的行号。"""
    key = r["s"][lo:hi].astype("int64") * 100_000 + r["org"][lo:hi]
    return hi - 1 - np.unique(key[::-1], return_index=True)[1]


def for_year(r: dict[str, np.ndarray], ix: np.ndarray, year: int, kind: str = "f") -> np.ndarray:
    """这些报告对 ``year`` 年度的预测；报告当年起第 0–2 年之外的为 NaN。"""
    off = year - r["year"][ix]
    return np.select([off == 0, off == 1, off == 2], [r[f"{kind}{k}"][ix] for k in range(3)], np.nan)


def features(r: dict[str, np.ndarray], p: Panel, rows: np.ndarray) -> dict[str, np.ndarray]:
    """在 ``rows`` 这些交易日收盘时的特征，每个 [日 × 股票]，没有研报覆盖为 NaN。"""
    n = len(p.codes)
    out = {k: np.full((len(rows), n), np.nan, "float32") for k in FEATURES}
    at = {w: np.searchsorted(r["a"], rows - w, side="right") for w in (0, 20, 60, 120, 180, 250)}      # a ∈ (t − w, t]
    up = np.sign(r["rev"]) * (np.abs(r["rev"]) > 0.01)
    for i, t in enumerate(rows):
        hi, year, s = at[0][i], int(p.dates[t] // 10000), r["s"]
        seen = np.bincount(s[at[120][i]:hi], minlength=n)
        have = seen > 0
        f = {}
        for w in (20, 60, 120):
            f[f"rev_{w}"] = _mean(s[at[w][i]:hi], r["rev"][at[w][i]:hi], n)
        x = slice(at[60][i], hi)
        f["up_60"] = _mean(s[x], np.where(np.isfinite(r["rev"][x]), up[x], np.nan), n)
        n20 = np.bincount(s[at[20][i]:hi], minlength=n)
        f |= {"nrep_20": n20, "nrep_120": seen, "nrep_trend": n20 / np.maximum(seen / 6, 1e-9),
              "newcov_60": np.bincount(s[x], r["first"][x], n), "rating_60": _mean(s[x], r["rating"][x], n)}
        x = slice(at[120][i], at[60][i])
        f["rating_chg"] = f["rating_60"] - _mean(s[x], r["rating"][x], n)
        ix = _latest(r, at[120][i], hi)
        si = s[ix]
        f["norg_120"] = np.bincount(si, minlength=n)
        price = r["price"][ix]
        f0, f1 = for_year(r, ix, year), for_year(r, ix, year + 1)
        m0, m1 = _median(si, f0, n), _median(si, f1, n)
        f["ep1"] = _median(si, for_year(r, ix, year, "e") / price, n)
        f["g12"] = np.where(m0 > 0, m1 / np.where(m0 > 0, m0, 1) - 1, np.nan)
        k = np.isfinite(f0)
        c, mu = np.bincount(si[k], minlength=n), _mean(si, f0, n)
        var = np.bincount(si[k], (f0[k] - mu[si[k]]) ** 2, n) / np.maximum(c - 1, 1)
        f["disp"] = np.where((c >= 3) & (mu != 0), np.sqrt(var) / np.abs(np.where(mu != 0, mu, 1)), np.nan)
        old = _latest(r, at[180][i], at[60][i])
        o0 = _median(s[old], for_year(r, old, year), n)
        f["cons_chg_60"] = np.clip((m0 - o0) / np.abs(np.where(o0 != 0, o0, np.nan)), -1, 1)
        tp = r["tp"][ix]
        f["tp_up"] = _median(si, np.where(tp > 0, tp, np.nan) / price - 1, n)
        last = np.full(n, -1)
        np.maximum.at(last, s[at[250][i]:hi], r["a"][at[250][i]:hi])
        f["age"] = np.where(last >= 0, t - last, np.nan)
        for name, v in f.items():
            out[name][i] = np.where(have, v, np.nan)
    return out


__all__ = ["FEATURES", "features", "for_year", "report_table"]
