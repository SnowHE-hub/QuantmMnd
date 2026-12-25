"""T-064 滑点实测之后的描述性重算（事后分析，不改变 T-064 的判定）。

实测单边成本 = 开盘后 5 分钟成交均价相对开盘价的不利偏离（买卖平均，按订单权重）+ 半个有效价差（Abdi–Ranaldo 估计）。
不含自己下单造成的冲击。参数与 run_nav.py 相同，只跑 v1 与 exact 口径。
"""
from __future__ import annotations

import dataclasses
import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import run_nav as rn  # noqa: E402

from quantmind.backtest.wf_costs import SlippageTiers  # noqa: E402


def measured() -> dict[float, float]:
    d = pd.read_csv(HERE / "by_side_tier.csv")
    g = d.assign(c=d["cost_bp_5"] + d["spread_bp"] / 2).groupby("tier_bp")["c"].mean()
    return {float(k): round(float(v), 1) for k, v in g.items()}


if __name__ == "__main__":
    m = measured()
    print("实测单边成本（bp）", m)
    rn.VARIANTS["v1_measured"] = ("v1", (), dataclasses.replace(rn.CFG, tiers=SlippageTiers(large_bp=m[5.0], mid_bp=m[15.0], small_bp=m[30.0])))
    rn.main()
