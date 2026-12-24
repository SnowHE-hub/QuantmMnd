"""T-064 独立核对：不调用项目引擎，按同样的交易规则用矩阵另写一遍，检查 run_nav.py 的结果。

规则取自 nav_engine.py / nav_turnover.py / nav_stratified.py 的说明与代码，但这里没有复用其中任何计算：
收盘决策、次日开盘成交；当日最高价触及涨停不买、最低价触及跌停不卖、无成交记录不能交易；先卖后买，买单按名次用现金；
没成交的买单逐日重试到下一决策日，卖单重试到卖出为止；滑点按 amihud 在"目标 ∪ 持仓"内的分位取 5 / 15 / 30 bp。

用法：PYTHONPATH=. python docs/work/evidence/T-064/independent_sim.py --prices P --csi300 C --inputs DIR --run <run_nav 的输出目录>
          [--limits exact,official,open] [--placebo] [--variants v1,v1_beta] [--out compare.json]
"""
from __future__ import annotations

import argparse
import json
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path

import numpy as np
import pandas as pd
import run_nav as rn
from scipy.stats import rankdata

from quantmind.research.a1min import market as mk
from quantmind.research.a1min import signals as sg
from quantmind.research.a1min import staggered as st

M: dict = {}


def limit_touch(op: np.ndarray, hi: np.ndarray, lo: np.ndarray, pre: np.ndarray, lim: np.ndarray, limits: str) -> tuple:
    """（买入受限, 卖出受限）。

    ``exact``：当日最高触及涨停 / 最低触及跌停；``open``：开盘价已在涨停 / 跌停价上。两者都换成"分"的整数再比较。
    ``official``：照搬引擎现状，价格先存成 float32 再和两位小数比较，约四成的触板会漏掉。
    """
    if limits == "open":
        hi, lo = op, op
    if limits != "official":
        c = [np.rint(np.nan_to_num(x) * 100) for x in (hi, lo, pre)]
        up, dn = np.floor(c[2] * (1 + lim) + 0.5 + 1e-6), np.floor(c[2] * (1 - lim) + 0.5 + 1e-6)
        ok = np.isfinite(pre)
        return ok & (c[0] >= up), ok & (c[1] <= dn)
    hi, lo, pre = (x.astype("float32").astype("float64") for x in (hi, lo, pre))
    up, dn = np.round(pre * (1 + lim), 2), np.round(pre * (1 - lim), 2)
    for x, y, sign in ((up, hi, 1), (dn, lo, -1)):                         # 只在临界处改用十进制 round，与引擎逐位一致
        i = np.nonzero(np.abs(y - x) < 0.011)
        x[i] = [round(v, 2) for v in (pre[i] * (1 + sign * lim[i])).tolist()]
    return hi >= up - 1e-9, lo <= dn + 1e-9


def matrices(d: sg.Daily, prices: pd.DataFrame, limits: list[str]) -> dict:
    op, hi, lo, pre = (mk.wide(prices, c).to_numpy() for c in ("open", "high", "low", "pre_close"))
    code = d.tickers.str.slice(0, 3)
    day = d.dates.to_numpy()[:, None]
    lim = np.where(code == "688", 0.20, 0.10) * np.ones((len(day), 1))
    lim = np.where(code.str.startswith("30") & (day >= np.datetime64("2020-08-24")), 0.20, lim)
    bar = d.close.notna().to_numpy()
    buyable, sellable = {}, {}
    for k in limits:
        up, dn = limit_touch(op, hi, lo, pre, lim, k)
        buyable[k] = bar & ~(up | ((hi == lo) & (hi > pre)))                                   # 一字板兜底，与引擎一致
        sellable[k] = bar & ~(dn | ((hi == lo) & (hi < pre)))
    seen = np.where(bar, np.arange(len(day))[:, None], -1)
    return {"bar": bar, "buyable": buyable, "sellable": sellable, "open": d.adj_open.to_numpy(),
            "last": d.adj_close.ffill().to_numpy(), "ret": d.ret.to_numpy(), "pool": sg.pool_mask(d).to_numpy(),
            "last_bar": np.maximum.accumulate(seen, axis=0), "final_bar": seen.max(axis=0),
            "stamp": np.where(d.dates >= pd.Timestamp("2023-08-28"), 5e-4, 1e-3), "dates": d.dates}


def pick(score: np.ndarray, cand: np.ndarray, expo: np.ndarray | None, n: int = 300) -> np.ndarray:
    """候选里分数最高的 n 只（并列按代码顺序）；给了 expo 就先按它五等分，名额按各组候选数分配。"""
    k = np.flatnonzero(cand & np.isfinite(score))
    k = k[np.argsort(-score[k], kind="stable")]
    if expo is None or len(k) <= n:
        return k[:n]
    e = expo[k]
    ok = np.isfinite(e)
    g = np.full(len(k), 5)
    g[ok] = np.minimum((rankdata(e[ok], method="ordinal") - 1) * 5 // ok.sum(), 4)
    cnt = np.bincount(g.astype(int), minlength=6)
    raw = cnt * n / cnt.sum()
    quota = np.floor(raw).astype(int)
    # 引擎按组名排序处理并列：缺失组 "NA" 排在 "q0" 之前
    order = sorted(range(6), key=lambda i: (-(raw[i] - quota[i]), -1 if i == 5 else i))
    quota[order[:n - quota.sum()]] += 1
    keep = np.concatenate([np.flatnonzero(g == i)[:quota[i]] for i in range(6)])
    return k[np.sort(keep)]


def simulate(limits: str, offset: int, name: str) -> pd.DataFrame:
    src, dims, cfg = rn.VARIANTS[name]
    m, dates = M["m"], rn.PLAN.dates(M["m"]["dates"], offset)
    dec = set(m["dates"].get_indexer(dates))
    score, ami = M["score"][src], M["amihud"]
    expo = M["expo"][dims[0]] if dims else None
    bp = np.array([cfg.tiers.large_bp, cfg.tiers.mid_bp, cfg.tiers.small_bp])
    n_t, n_s = m["bar"].shape
    buyable, sellable = m["buyable"][limits], m["sellable"][limits]
    sh, buy, sell = np.zeros(n_s), np.zeros(n_s), np.zeros(n_s)
    slip, rank, cash, members = np.full(n_s, 30.0), np.zeros(n_s), 1.0, None
    nav, bench = np.ones(n_t), np.ones(n_t)
    i0 = min(dec)
    for d in range(i0, n_t):
        px = m["open"][d]
        x = np.flatnonzero((sell > 0) & (sh > 0) & sellable[d])
        if len(x):
            v = np.minimum(sell[x], sh[x] * px[x])
            cash += (v * (1 - (slip[x] + 3.2) / 1e4 - m["stamp"][d])).sum()
            sh[x] = np.where(np.isinf(sell[x]), 0.0, sh[x] - v / px[x])
            sell[x] = 0.0
        y = np.flatnonzero((buy > 0) & buyable[d]) if d not in dec else np.array([], int)
        if len(y):
            y = y[np.argsort(rank[y])]
            v = buy[y]
            spend = np.clip(cash - (np.cumsum(v) - v), 0, v)
            sh[y] += spend / (px[y] * (1 + (slip[y] + 3.2) / 1e4))
            cash -= spend.sum()
            buy[y[spend > 0]] = 0.0
        gone = np.flatnonzero((sh > 0) & (m["final_bar"] < d) & (d - m["final_bar"] >= 20))       # 退市：按末价清仓
        if len(gone):
            v = sh[gone] * m["last"][d, gone]
            cash += (v * (1 - (30.0 + 3.2) / 1e4 - m["stamp"][d])).sum()
            sh[gone] = 0.0
        held = np.nan_to_num(m["last"][d]) * sh
        total = cash + held.sum()
        if members is not None:
            bench[d] = 1 + np.nanmean(m["ret"][d, members])
        if d in dec:
            pool = m["pool"][d]
            if d == i0:
                bench[d] = 1.0
            else:
                bench[d] = 1 + np.nanmean(m["ret"][d, pool])                                   # 引擎：决策当日即换成分
            t = pick(score[d], pool & (d - m["last_bar"][d] < cfg.min_recent_bar_td), None if expo is None else expo[d])
            want = np.zeros(n_s)
            want[t] = total / len(t)
            delta = want - held
            delta[np.abs(delta) < total * 1e-6] = 0
            buy, sell = np.where(delta > 0, delta, 0.0), np.where(delta < 0, -delta, 0.0)
            sell[(sh > 0) & (want == 0)] = np.inf
            rank[t] = np.arange(len(t))
            traded = np.flatnonzero((want > 0) | (sh > 0))
            a = ami[d, traded]
            q = np.full(len(traded), 1.0)
            q[np.isfinite(a)] = rankdata(a[np.isfinite(a)]) / np.isfinite(a).sum()
            slip[traded] = bp[np.where(q < 1 / 3, 0, np.where(q >= 2 / 3, 2, 1))]
            members = pool
        nav[d] = total
    r = pd.DataFrame({"net": nav[i0:], "bench": np.cumprod(bench[i0:])}, index=m["dates"][i0:]).pct_change()
    return r[(r.index >= rn.PLAN.eval_start) & (r.index <= rn.PLAN.eval_end)]


def _job(a: tuple[str, int, str]) -> tuple[tuple[str, int, str], pd.DataFrame]:
    return a, simulate(*a)


def dense(f: pd.DataFrame, col: str, d: sg.Daily) -> np.ndarray:
    out = np.full((len(d.dates), len(d.tickers)), np.nan)
    f = f[f["ticker"].isin(d.tickers)]
    out[d.dates.get_indexer(f["as_of"]), d.tickers.get_indexer(f["ticker"])] = f[col].to_numpy()
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prices", type=Path, required=True)
    ap.add_argument("--csi300", type=Path, required=True)
    ap.add_argument("--inputs", type=Path, required=True)
    ap.add_argument("--run", type=Path, required=True)
    ap.add_argument("--variants", default="v1,v1_beta")
    ap.add_argument("--placebo", action="store_true")
    ap.add_argument("--limits", default="exact,official,open")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()
    prices = mk.load_panel(a.prices, "2019-01-01", rn.PLAN.eval_end)
    d = sg.Daily(prices)
    dates = pd.DatetimeIndex(sorted({x for o in rn.PLAN.offsets for x in rn.PLAN.dates(d.dates, o)}))
    csi = pd.read_parquet(a.csi300)["close"].reindex(d.dates).pct_change(fill_method=None)
    table, _ = rn.build_scores(a.inputs, d, dates, a.placebo)
    M.update(m=matrices(d, prices, a.limits.split(",")), score={k: dense(v, "score", d) for k, v in table.items()},
             amihud=dense(sg.amihud_v6(d, dates).reset_index(), "amihud_illiquidity", d),
             expo={rn.BETA: dense(sg.rolling_beta(d, sg.pool_return(d), dates, 60, 40, "b").reset_index(), "b", d),
                   rn.BETA_T027: dense(sg.rolling_beta(d, csi, dates, 252, 50, "b").reset_index(), "b", d)})
    names, limits, res = a.variants.split(","), a.limits.split(","), {}
    with ProcessPoolExecutor(4, mp_context=get_context("fork")) as ex:
        runs = dict(ex.map(_job, [(k, o, n) for k in limits for n in names for o in rn.PLAN.offsets]))
    for k in limits:
        eng, res[k] = pd.read_csv(a.run / f"composite_daily_{k}.csv", index_col=0, parse_dates=True), {}
        for n in names:
            mine = st.composite([runs[(k, o, n)] for o in rn.PLAN.offsets])
            e = eng[[f"{n}_net", f"{n}_bench"]].set_axis(["net", "bench"], axis=1)
            x, y = st.gate_metrics(e), st.gate_metrics(mine)
            diff = x["ann_net_excess"] - y["ann_net_excess"]
            corr = float((e["net"] - e["bench"]).corr(mine["net"] - mine["bench"]))
            res[k][n] = {"engine_ann_net_excess": x["ann_net_excess"], "independent_ann_net_excess": y["ann_net_excess"],
                         "ann_net_excess_diff": diff, "daily_excess_corr": corr, "engine_ir": x["information_ratio"],
                         "independent_ir": y["information_ratio"], "consistent": bool(abs(diff) <= 0.001 and corr >= 0.999)}
            print(f"{k:9s}{n:10s} 引擎 {x['ann_net_excess']:+.2%}  独立实现 {y['ann_net_excess']:+.2%}  "
                  f"差 {diff * 100:+.3f} 个百分点  日超额相关 {corr:.5f}  {'一致' if res[k][n]['consistent'] else '不一致'}")
    if a.out:
        a.out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
