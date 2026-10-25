"""市场态势分类器的命令行入口（Alpha，A4）.

用法（工作树根目录，PYTHONPATH=.）：
  python scripts/v2/build_regime.py [--end 2026-10-23]     # 2019-01 → end 逐日标注；写 data/line_a_v2/v2/regime/<rule_version>/
  python scripts/v2/build_regime.py --report               # 把最新一份报告（持续天数、切换频率、核对窗口）写进 docs/v2/pillars.md
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
DOC = REPO / "docs/v2/pillars.md"


def _log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def report_markdown(rep: dict, man: dict) -> str:
    L = [f"规则版本 `{man['rule_version']}`，{man['first']} → {man['end']}，共 {man['n_days']} 个交易日；"
         f"热身期（关键指标缺失）{rep['warmup_days']} 天，首个完整日 {rep['first_full_day']}。", ""]
    for col, title in (("state", "标注态势（滞后后）"), ("raw_state", "原始态势（无滞后，对照）")):
        r = rep[col]
        L += [f"**{title}**：{r['n_spells']} 段，切换 {r['switches']} 次；平均每段 {r['mean_spell_days']:.1f} 天、中位 "
              f"{r['median_spell_days']:.0f} 天；≤ 2 天的段 {r['spells_le_2_days']} 个。", "",
              "| 态势 | 段数 | 平均天数 | 中位天数 | 最长 | 天数占比 |", "|---|---|---|---|---|---|"]
        for k, v in r["by_state"].items():
            L.append(f"| {k} | {v['count']:.0f} | {v['mean']:.1f} | {v['median']:.0f} | {v['max']:.0f} | {v['share_days']:.1%} |")
        L += ["", "每年新开始的段数：" + "、".join(f"{y} 年 {n}" for y, n in r["switches_per_year"].items()), ""]
    L += ["**核对窗口**（描述性；先验写在 configs/v2/regime.yaml，不是拟合目标）：", "",
          "| 窗口 | 区间 | 先验 | 标注态势天数 | 原始态势天数 |", "|---|---|---|---|---|"]
    for w in rep["sanity_windows"]:
        f = lambda d: "、".join(f"{k} {v}" for k, v in d.items())  # noqa: E731
        L.append(f"| {w['name']} | {w['start']} → {w['end']} | {w['prior']} | {f(w['state_days'])} | {f(w['raw_state_days'])} |")
    return "\n".join(L)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--end", default=None)
    ap.add_argument("--report", action="store_true")
    a = ap.parse_args(argv)
    from quantmind.v2 import regime
    if a.report:
        import importlib.util
        spec = importlib.util.spec_from_file_location("build_pillars", REPO / "scripts/v2/build_pillars.py")
        bp = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bp)
        replace_section = bp.replace_section
        cfg = regime.load_cfg()
        _, p = regime.latest_labels(cfg)
        rep = json.loads(p.with_name(p.name.replace(".parquet", ".report.json")).read_text(encoding="utf-8"))
        man = json.loads(p.with_name(p.name.replace(".parquet", ".manifest.json")).read_text(encoding="utf-8"))
        DOC.write_text(replace_section(DOC.read_text(encoding="utf-8"), "regime", report_markdown(rep, man)), encoding="utf-8")
        _log(f"[regime] report -> {DOC}")
        return 0
    r = regime.build(a.end, log=_log)
    if "report" in r:
        _log(json.dumps({k: r["report"]["state"][k] for k in ("n_spells", "switches", "mean_spell_days")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
