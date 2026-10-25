"""四维特征底座与评分的命令行入口（Alpha，A1 / A2 / A3）.

用法（工作树根目录，PYTHONPATH=.；长任务用 capped.sh，CPU，<= 4G）：
  python scripts/v2/build_pillars.py --as-of 2026-10-23                       # 每日增量：补公告分类缓存 → 特征 → 评分
  python scripts/v2/build_pillars.py prefilter-check [--model-sample 2000]    # 公告预筛召回
  python scripts/v2/build_pillars.py ann --end 2026-10-23 [--start 2020-01-01] # 公告分类缓存（已有的日文件跳过）
  python scripts/v2/build_pillars.py audit --as-of 2026-10-23 [--as-of 2023-06-30 ...]   # A1 数据可用性统计
  python scripts/v2/build_pillars.py features --as-of 2026-10-23 [--tickers 000001.SZ,...]  # 单日特征（带 tickers 时只打印不落盘）
  python scripts/v2/build_pillars.py backfill [--start 2021-01-01] [--end 2026-10-23]       # 周频网格 + 最近 60 日日频
  python scripts/v2/build_pillars.py scores --as-of 2026-10-23 | --all                       # A3 评分与否决表
  python scripts/v2/build_pillars.py coverage                                                 # 覆盖率报告 → docs/v2/pillars.md
所有产物只写 data/line_a_v2/v2/pillars/（按 rule_version 分目录，已有文件不重写）。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
DOC = REPO / "docs/v2/pillars.md"


def _log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def replace_section(text: str, key: str, body: str) -> str:
    """docs 里 <!-- key:begin --> … <!-- key:end --> 之间的内容由脚本生成。"""
    pat = re.compile(rf"(<!-- {key}:begin -->\n).*?(<!-- {key}:end -->)", re.S)
    if not pat.search(text):
        raise ValueError(f"marker {key} not found in {DOC}")
    return pat.sub(lambda m: m.group(1) + body.rstrip("\n") + "\n" + m.group(2), text)


def daily(as_of: str) -> int:
    from quantmind.v2.pillars.ann_events import build as ann_build
    from quantmind.v2.pillars.common import load_cfg
    from quantmind.v2.pillars.features import build_one
    from quantmind.v2.pillars.score import build_scores
    cfg = load_cfg()
    ann_build(cfg["ann"]["start"], as_of, log=_log)          # 只分类缓存里还没有的日子
    m = build_one(as_of, None, log=_log)
    build_scores(as_of=as_of, log=_log)
    _log(json.dumps({k: m[k] for k in ("as_of", "n_rows", "path")}, ensure_ascii=False))
    return 0


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "--as-of":
        ap = argparse.ArgumentParser()
        ap.add_argument("--as-of", required=True)
        return daily(ap.parse_args(argv).as_of)
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prefilter-check")
    p.add_argument("--model-sample", type=int, default=0)
    p = sub.add_parser("ann")
    p.add_argument("--start", default=None)
    p.add_argument("--end", required=True)
    p = sub.add_parser("audit")
    p.add_argument("--as-of", action="append", required=True)
    p = sub.add_parser("restatement-check")                    # 财报前视核对（Judge P1.1-P1.2 §3.4 同类口径）
    p.add_argument("--as-of", action="append", required=True)
    p = sub.add_parser("features")
    p.add_argument("--as-of", required=True)
    p.add_argument("--tickers", default="")
    p = sub.add_parser("backfill")
    p.add_argument("--start", default=None)
    p.add_argument("--end", default=None)
    p.add_argument("--dates", default="", help="逗号分隔的日期（只回填这些）")
    p = sub.add_parser("scores")
    p.add_argument("--as-of", default=None)
    p.add_argument("--all", action="store_true")
    sub.add_parser("coverage")
    p = sub.add_parser("weights")                               # A5：态势 → 四维权重（预登记 docs/work/tasks/V2-A5.md）
    p.add_argument("--allow-dirty", action="store_true", help="只用于开发冒烟；正式运行要求代码已提交")
    a = ap.parse_args(argv)

    if a.cmd == "weights":
        from quantmind.v2.pillars.weights import run
        run(allow_dirty=a.allow_dirty, log=_log)
        return 0
    if a.cmd == "prefilter-check":
        from quantmind.v2.pillars.ann_events import prefilter_check
        from quantmind.v2.pillars.common import PILLARS_OUT, write_json
        res = prefilter_check(model_sample=a.model_sample, log=_log)
        write_json(PILLARS_OUT / "ann_prefilter_check.json", res)
    elif a.cmd == "ann":
        from quantmind.v2.pillars.ann_events import build
        from quantmind.v2.pillars.common import load_cfg
        build(a.start or load_cfg()["ann"]["start"], a.end, log=_log)
    elif a.cmd == "audit":
        from quantmind.v2.pillars.audit import run_audit
        run_audit(a.as_of, log=_log)
    elif a.cmd == "restatement-check":
        from quantmind.v2.pillars.audit import restatement_check
        restatement_check(a.as_of, log=_log)
    elif a.cmd == "features":
        from quantmind.v2.pillars.features import build_one
        tk = [t for t in a.tickers.split(",") if t]
        m = build_one(a.as_of, tk, log=_log)
        if "frame" in m:
            print(m["frame"].loc[[t for t in tk if t in m["frame"].index]].T.to_string())
        _log(json.dumps({k: m[k] for k in ("as_of", "n_rows", "path")}, ensure_ascii=False))
    elif a.cmd == "backfill":
        from quantmind.v2.pillars.features import backfill
        backfill(start=a.start, end=a.end, dates=[d for d in a.dates.split(",") if d], log=_log)
    elif a.cmd == "scores":
        from quantmind.v2.pillars.score import build_scores
        build_scores(as_of=a.as_of, all_dates=a.all, log=_log)
    elif a.cmd == "coverage":
        from quantmind.v2.pillars.features import (
            coverage_markdown,
            coverage_report,
            registry_markdown,
        )
        res = coverage_report(log=_log)
        text = DOC.read_text(encoding="utf-8")
        text = replace_section(text, "registry", registry_markdown())
        head = (f"规则版本 `{res['rule_version']}`；{res['n_dates']} 个决策日（{res['first']} → {res['last']}），"
                f"研究池中位 {res['pool_n_median']:.0f} 只；数值 = 研究池内非空比例（按年平均）。\n\n")
        text = replace_section(text, "coverage", head + coverage_markdown(res))
        DOC.write_text(text, encoding="utf-8")
        _log(f"[coverage] -> {DOC}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
