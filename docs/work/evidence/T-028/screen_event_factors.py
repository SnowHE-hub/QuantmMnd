"""T-028 第一阶段：样本内单因子筛选（只读 2019-03-01 → 2021-09-30 的截面；规则见 docs/work/tasks/T-028.md）.

用法：python screen_event_factors.py <data_root> <out.json>
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

IS_START, IS_END = pd.Timestamp("2019-03-01"), pd.Timestamp("2021-09-30")
HORIZONS = {"63d": ("forward_return_63d", 13), "20d": ("forward_return_20d", 4)}
MIN_N, N_BOOT, SEED = 100, 10_000, 0


def block_boot_means(x: np.ndarray, block: int) -> np.ndarray:
    rng = np.random.default_rng(SEED)
    T = len(x)
    k = int(np.ceil(T / block))
    idx = (rng.integers(0, T - block + 1, size=(N_BOOT, k))[:, :, None] + np.arange(block)).reshape(N_BOOT, -1)[:, :T]
    return x[idx].mean(axis=1)


def main() -> None:
    root, out = Path(sys.argv[1]), Path(sys.argv[2])
    D = root / "data"
    f = pd.read_parquet(D / "panel/event_factors_v6_1.parquet")
    a = pd.to_datetime(f.index.get_level_values("as_of"))
    f = f[(a >= IS_START) & (a <= IS_END)]                     # 只用样本内截面；2022 年以后一律不读
    labels = pd.concat([
        pd.read_parquet(D / "panel/alpha_panel_weekly_v6_1.parquet", columns=["forward_return_63d"]),
        pd.read_parquet(D / "panel/labels_extra_v6_1.parquet", columns=["forward_return_20d"]),
    ], axis=1).reindex(f.index)
    factors = list(f.columns)
    n_tests = len(factors) * len(HORIZONS)
    alpha = 0.05 / n_tests
    q_lo, q_hi = 100 * alpha / 2, 100 * (1 - alpha / 2)
    res = {"in_sample": [str(IS_START.date()), str(IS_END.date())], "n_tests": n_tests, "bonferroni_alpha": alpha,
           "quantiles": [q_lo, q_hi], "results": {}, "passed": {}}
    for h, (lab, block) in HORIZONS.items():
        y = labels[lab]
        res["results"][h] = {}
        passed = []
        for c in factors:
            d = pd.DataFrame({"x": f[c], "y": y}).dropna()
            ics = []
            for dt, g in d.groupby(level="as_of"):
                if len(g) >= MIN_N and g["x"].nunique() > 1:
                    ics.append((dt, g["x"].rank().corr(g["y"].rank())))
            s = pd.Series(dict(ics)).sort_index().dropna()
            if len(s) < 2 * block:
                res["results"][h][c] = {"n_dates": int(len(s)), "status": "too_few_dates"}
                continue
            boots = block_boot_means(s.to_numpy(), block)
            lo, hi = float(np.percentile(boots, q_lo)), float(np.percentile(boots, q_hi))
            ok = bool(lo > 0 or hi < 0)
            res["results"][h][c] = {"n_dates": int(len(s)), "mean_ic": float(s.mean()), "ic_t_naive": float(s.mean() / s.std() * np.sqrt(len(s))),
                                    "share_positive": float((s > 0).mean()), "ci_bonferroni": [lo, hi],
                                    "ci95": [float(np.percentile(boots, 2.5)), float(np.percentile(boots, 97.5))],
                                    "mean_n_per_date": float(d.groupby(level="as_of").size().mean()), "passed": ok}
            if ok:
                passed.append(c)
        res["passed"][h] = passed
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    for h in HORIZONS:
        for c, r in res["results"][h].items():
            if "mean_ic" in r:
                print(f"{h} {c:24s} IC {r['mean_ic']:+.4f} CI_bonf [{r['ci_bonferroni'][0]:+.4f}, {r['ci_bonferroni'][1]:+.4f}] "
                      f"n_dates {r['n_dates']} n/date {r['mean_n_per_date']:.0f} {'PASS' if r['passed'] else ''}")
    print(json.dumps(res["passed"], ensure_ascii=False))


if __name__ == "__main__":
    main()
