"""T-029 第四轮修订后的确认：用 recheck.json 已存的数值（不重跑引擎），经修订后的 evaluate_gate 重新判定完整 / 共同区间.

用法：PYTHONPATH=. python regate_r4.py <recheck.json> <out.json>
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from quantmind.execution.nav_gate import evaluate_gate, research_gate_v2

src, out = Path(sys.argv[1]), Path(sys.argv[2])
r = json.loads(src.read_text(encoding="utf-8"))
res = {}
for name, v in r["strategies"].items():
    full = {"nav": dict(v["full_engine"]), "turnover": {"annualized_twoway": 0.0}}
    cw = {"nav": {k: v["common_window"][k] for k in ("ann_net_excess", "information_ratio", "max_drawdown_net",
                                                     "max_relative_wealth_drawdown", "yearly_net_excess")},
          "turnover": {"annualized_twoway": 0.0}}
    gf, gc = evaluate_gate(full, research_gate_v2()), evaluate_gate(cw, research_gate_v2())
    res[name] = {"full": {"research_gate_passed": gf["research_gate_passed"], "capital": gf["capital_gate_status"],
                          "same_as_recheck": gf["research_gate_passed"] == v["gate_v2_full"]["research_gate_passed"]},
                 "common": {"research_gate_passed": gc["research_gate_passed"], "capital": gc["capital_gate_status"],
                            "same_as_recheck": gc["research_gate_passed"] == v["common_window"]["gate_v2"]["research_gate_passed"]}}
out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
print(json.dumps(res, ensure_ascii=False))
