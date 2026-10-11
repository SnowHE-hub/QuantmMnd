"""T-029 复核：研究闸门 v2 下，提案表的五个策略在各自完整区间与共同有效区间上是否通过（规则见 docs/work/tasks/T-029.md）.

用法：PYTHONPATH=. python recheck_gate_v2.py <data_root> <out.json>
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from quantmind.execution.nav_engine import ExecutableNavEngine, NavConfig
from quantmind.execution.nav_gate import (
    GateThresholds,
    evaluate_gate,
    relative_wealth_mdd,
    research_gate_v2,
)
from quantmind.execution.nav_turnover import TurnoverControlledNavEngine

root, out = Path(sys.argv[1]), Path(sys.argv[2])
D = root / "data"
P = D / "bakeoff/preds_v6_1"
STRATS = {   # 名称: (预测文件, horizon, step, v1 绝对回撤阈值, 引擎参数)
    "12d_C": ("ridge_12d_v6_1_C.parquet", 12, 3, 0.15, {}),
    "20d_C": ("ridge_20d_v6_1_C.parquet", 20, 4, 0.15, {}),
    "40d_C": ("ridge_40d_v6_1_C.parquet", 40, 8, 0.15, {}),
    "63d_C": ("ridge_63d_v6_1_C.parquet", 63, 13, 0.12, {}),
    "T020_B3": ("ridge_12d_v6_1_C.parquet", 12, 3, 0.15, {"exit_rank": 600, "drift_band": 0.5}),
}
cols = ["ts_code", "trade_date", "open", "high", "low", "close", "pre_close", "adj_factor", "amount"]
prices = pd.read_parquet(D / "raw/alpha_prices_panel_v6_20261009.parquet", columns=cols)
amihud = pd.read_parquet(D / "panel/alpha_panel_weekly_v6_1.parquet", columns=["amihud_illiquidity"])


def window_summary(nav: pd.DataFrame) -> dict:
    """与引擎 _finalize 相同的公式，在给定区间内重算（净值与基准都从区间首日起算）."""
    p, b = nav["nav_net"], nav["nav_bench"]
    years = len(nav) / 252.0
    ann = lambda g: float(g ** (1 / years) - 1)  # noqa: E731
    ann_p, ann_b = ann(p.iloc[-1] / p.iloc[0]), ann(b.iloc[-1] / b.iloc[0])
    ex = (p.pct_change() - b.pct_change()).dropna()
    yearly = {}
    for y, sub in nav.groupby(nav.index.year):
        yearly[str(int(y))] = float((sub["nav_net"].iloc[-1] / sub["nav_bench"].iloc[-1])
                                    / (sub["nav_net"].iloc[0] / sub["nav_bench"].iloc[0]) - 1)
    return {"nav": {"ann_net_excess": ann_p - ann_b, "information_ratio": float(ex.mean() / ex.std() * np.sqrt(252)),
                    "max_drawdown_net": float((p / p.cummax() - 1).min()),
                    "max_relative_wealth_drawdown": relative_wealth_mdd(p, b),
                    "bench_abs_mdd": float((b / b.cummax() - 1).min()), "yearly_net_excess": yearly},
            "turnover": {"annualized_twoway": 0.0},
            "period": {"start": str(nav.index[0].date()), "end": str(nav.index[-1].date()), "n_days": int(len(nav))}}


def brief(g: dict) -> dict:
    return {"research_gate_passed": g["research_gate_passed"], "capital_gate_status": g["capital_gate_status"],
            "failed": [c["criterion"] for c in g["checks"] if not c["passed"]]}


navs, res = {}, {"gate_version": research_gate_v2().version, "strategies": {}}
for name, (f, h, step, mdd_v1, kw) in STRATS.items():
    preds = pd.read_parquet(P / f)
    cfg = NavConfig(horizon_td=h, rebalance_step=step, top_n=300, universe_size=1500)
    eng = TurnoverControlledNavEngine(preds, prices, cfg, amihud=amihud, **kw) if kw else \
        ExecutableNavEngine(preds, prices, cfg, amihud=amihud)
    r = eng.run()
    nav = r["nav_daily"].set_index("date")[["nav_net", "nav_bench"]]
    navs[name] = nav
    s = r["summary"]
    full = window_summary(nav)
    res["strategies"][name] = {
        "full_period": full["period"],
        "full_engine": {k: s["nav"][k] for k in ("ann_net_excess", "information_ratio", "max_drawdown_net",
                                                 "max_relative_wealth_drawdown", "yearly_net_excess")},
        "gate_v1_full": brief(evaluate_gate(s, GateThresholds(max_drawdown=mdd_v1))),
        "gate_v2_full": brief(evaluate_gate(s, research_gate_v2())),
    }
    print(name, json.dumps(res["strategies"][name], ensure_ascii=False, default=str)[:400], flush=True)

start = max(n.index[0] for n in navs.values())
end = min(n.index[-1] for n in navs.values())
res["common_window"] = {"start": str(start.date()), "end": str(end.date()),
                        "rule": "起点 = 最晚的净值首日，终点 = 最早的净值末日；区间内重新从 1 起算"}
for name, nav in navs.items():
    w = nav[(nav.index >= start) & (nav.index <= end)]
    ws = window_summary(w)
    res["strategies"][name]["common_window"] = {**ws["nav"], "period": ws["period"],
                                                "gate_v2": brief(evaluate_gate(ws, research_gate_v2()))}
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
for name, v in res["strategies"].items():
    cw = v["common_window"]
    print(f"{name:8s} full rel {v['full_engine']['max_relative_wealth_drawdown']:.3f} v2={v['gate_v2_full']['research_gate_passed']} | "
          f"common {cw['period']['start']}~{cw['period']['end']} ex {cw['ann_net_excess']:+.4f} IR {cw['information_ratio']:.2f} "
          f"rel {cw['max_relative_wealth_drawdown']:.3f} abs {cw['max_drawdown_net']:+.3f} v2={cw['gate_v2']['research_gate_passed']} "
          f"fail={cw['gate_v2']['failed']}", flush=True)
