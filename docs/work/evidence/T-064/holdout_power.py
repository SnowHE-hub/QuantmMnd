"""T-064：如果打开留出期，前三项闸门指标同时过线的概率有多大。只用 2021–2025H1 的合成日收益，移动块自助法（块长 20）。

用法：PYTHONPATH=. python docs/work/evidence/T-064/holdout_power.py <run_nav 的输出目录> <留出期交易日数>
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

from quantmind.research.a1min.staggered import pass_probability

SCALES = {"真实水平 = 本次估计": 1.0, "真实水平 = 估计的一半": 0.5, "没有本事": 0.0}


def main(run: str, n_days: str) -> None:
    n, out = int(n_days), {"n_days": int(n_days)}
    for limits in ("exact", "official", "open"):
        f = pd.read_csv(Path(run) / f"composite_daily_{limits}.csv", index_col=0, parse_dates=True)
        out[limits] = {v: {k: round(pass_probability(f[[f"{v}_net", f"{v}_bench"]].set_axis(["net", "bench"], axis=1), n, scale=s), 3)
                           for k, s in SCALES.items()} for v in ("v1", "v1_beta")}
        for v, p in out[limits].items():
            print(f"{limits:9s}{v:9s}" + "  ".join(f"{k}：{x:.0%}" for k, x in p.items()))
    (Path(run) / "holdout_power.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main(*sys.argv[1:])
