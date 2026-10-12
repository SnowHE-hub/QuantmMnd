"""T-028 第二阶段评估：EVT（加事件因子）− BASE 的样本外 RankIC 配对差（主判据）与 NAV（描述）.

基线：63d = data/bakeoff/preds_v6_1/ridge_63d_v6_1_C_infnan.parquet（T-026 已验证与修复后的预测器逐值相同）；
      20d = data/bakeoff/preds_v6_1_t028/ridge_20d_v6_1_BASE.parquet。
NAV：ExecutableNavEngine，Top 300 / 选股池 1500，步长 63d 13、20d 4（与 T-018 / T-023 相同）；研究闸门 v2 的判据在本脚本内按 T-029 的定义计算
（相对财富最大回撤为非负损失幅度，≤ 12%；年化净超额 ≥ 5%；IR ≥ 1；每年相对收益 > 0）。
用法：PYTHONPATH=. python eval_event_aug.py <data_root> <seed: 63d|20d> <out.json>
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from quantmind.execution.nav_engine import ExecutableNavEngine, NavConfig

root, seed, out = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
D = root / "data"
CFG = {"63d": ("forward_return_63d", 13, 13, 65), "20d": ("forward_return_20d", 4, 4, 20)}   # 标签, NAV 步长, IC 块长, NAV 块长
label, step, ic_block, nav_block = CFG[seed]
h = int(seed[:-1])
BASE = D / ("bakeoff/preds_v6_1/ridge_63d_v6_1_C_infnan.parquet" if seed == "63d" else "bakeoff/preds_v6_1_t028/ridge_20d_v6_1_BASE.parquet")
EVT = D / f"bakeoff/preds_v6_1_t028/ridge_{seed}_v6_1_EVT.parquet"
N_BOOT = 10_000


def boot(x: np.ndarray, block: int, scale: float = 1.0) -> np.ndarray:
    rng = np.random.default_rng(0)
    T = len(x)
    k = int(np.ceil(T / block))
    idx = (rng.integers(0, T - block + 1, size=(N_BOOT, k))[:, :, None] + np.arange(block)).reshape(N_BOOT, -1)[:, :T]
    return x[idx].mean(axis=1) * scale


def load(p: Path) -> pd.Series:
    df = pd.read_parquet(p)
    df["as_of"] = pd.to_datetime(df["as_of"])
    return df.set_index(["as_of", "ticker"])["score"]


panel = pd.read_parquet(D / "panel/alpha_panel_weekly_v6_1.parquet", columns=["forward_return_63d", "amihud_illiquidity"])
y = (panel["forward_return_63d"] if seed == "63d"
     else pd.read_parquet(D / "panel/labels_extra_v6_1.parquet", columns=[label])[label])
b, e = load(BASE), load(EVT)
d = pd.DataFrame({"b": b, "e": e}).join(y.rename("y")).dropna()
ic = d.groupby(level="as_of").apply(lambda g: pd.Series({"b": g["b"].rank().corr(g["y"].rank()),
                                                         "e": g["e"].rank().corr(g["y"].rank())})).dropna()
diff = (ic["e"] - ic["b"]).sort_index().to_numpy()
bb = boot(diff, ic_block)
res = {"seed": seed, "base": str(BASE), "evt": str(EVT),
       "ic": {"n_dates": int(len(ic)), "ic_base": float(ic["b"].mean()), "ic_evt": float(ic["e"].mean()),
              "mean_diff": float(diff.mean()), "ci95": [float(np.percentile(bb, 2.5)), float(np.percentile(bb, 97.5))],
              "ci_bonf_97_5": [float(np.percentile(bb, 1.25)), float(np.percentile(bb, 98.75))],
              "share_dates_evt_better": float((diff > 0).mean())}}
ci = res["ic"]["ci95"] if seed == "63d" else res["ic"]["ci_bonf_97_5"]
res["ic"]["gain"] = bool(res["ic"]["mean_diff"] > 0 and ci[0] > 0)

cols = ["ts_code", "trade_date", "open", "high", "low", "close", "pre_close", "adj_factor", "amount"]
prices = pd.read_parquet(D / "raw/alpha_prices_panel_v6_20261009.parquet", columns=cols)
navs = {}
for name, s in (("BASE", b), ("EVT", e)):
    r = ExecutableNavEngine(s.reset_index(), prices, NavConfig(horizon_td=h, rebalance_step=step, top_n=300, universe_size=1500),
                            amihud=panel[["amihud_illiquidity"]]).run()
    navs[name] = r["nav_daily"].set_index("date")[["nav_net", "nav_bench"]]
start = max(n.index[0] for n in navs.values())
end = min(n.index[-1] for n in navs.values())
for name, nav in navs.items():
    w = nav[(nav.index >= start) & (nav.index <= end)]
    p, bm = w["nav_net"], w["nav_bench"]
    yrs = len(w) / 252.0
    ann_p, ann_b = float((p.iloc[-1] / p.iloc[0]) ** (1 / yrs) - 1), float((bm.iloc[-1] / bm.iloc[0]) ** (1 / yrs) - 1)
    ex = (p.pct_change() - bm.pct_change()).dropna()
    q = (p / p.iloc[0]) / (bm / bm.iloc[0])
    yearly = {str(int(yr)): float((g["nav_net"].iloc[-1] / g["nav_bench"].iloc[-1]) / (g["nav_net"].iloc[0] / g["nav_bench"].iloc[0]) - 1)
              for yr, g in w.groupby(w.index.year)}
    m = {"ann_net_excess": ann_p - ann_b,
         "information_ratio": float(ex.mean() / ex.std() * np.sqrt(252)),
         "max_relative_wealth_drawdown": float((1 - q / q.cummax()).max()),
         "max_drawdown_net": float((p / p.cummax() - 1).min()), "yearly_net_excess": yearly}
    m["research_gate_v2_pass"] = bool(m["ann_net_excess"] >= 0.05 and m["max_relative_wealth_drawdown"] <= 0.12
                                      and m["information_ratio"] >= 1.0 and all(v > 0 for v in yearly.values()))
    res[f"nav_{name}"] = m
ra = navs["EVT"]["nav_net"].pct_change().dropna()
rb = navs["BASE"]["nav_net"].pct_change().dropna()
ra, rb = ra.align(rb, join="inner")
dd = (ra - rb).to_numpy()
nb = boot(dd, nav_block, 252)
res["nav_paired"] = {"window": [str(start.date()), str(end.date())], "ann_mean_diff": float(dd.mean() * 252),
                     "ci95": [float(np.percentile(nb, 2.5)), float(np.percentile(nb, 97.5))]}
res["adopt"] = bool(res["ic"]["gain"] and res["nav_paired"]["ann_mean_diff"] >= 0)
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
print(json.dumps(res, ensure_ascii=False, indent=1, default=str))
