"""T-065 开跑前检查：假信息下，判定规则多久会误报一次（预登记第 8 节）。

只用假数据：信息内容随机，特征整列换给上市时间相近的另一只股票后重训 2021–2025（1 个种子），重复若干次。
分别并入真实 v1 和随机 v1，记录 IC 增量及其 95% 区间下界；"误报" = 两个块长的下界都 > 0。

用法：PYTHONPATH=. python docs/work/evidence/T-065/null_distribution.py <含 compact/ 的假数据目录> <qlib_bin> <v1 分数目录> <次数> <输出.json>
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import run_info as ri

from quantmind.research.info import model


def main(fake: str, qlib: str, v1_dir: str, draws: str, out: str) -> None:
    p = ri.load_panel(qlib, *ri.PANEL)
    rows = ri.grid(p)
    year = (p.dates[rows] // 10000).astype(int)
    pool, uni, y, k = p.top(1500)[rows], p.top(3000)[rows], p.forward_return(20)[rows], year >= 2021
    feats = {n: v for g in ri.build_features(Path(fake) / "compact", p, rows, ri.cohort_permutation(p)).values() for n, v in g.items()}
    v1 = {"real_v1": ri.load_v1(Path(v1_dir), p, rows), "random_v1": np.random.default_rng(1).random(pool.shape).astype("float32")}
    base, res = {n: model.rank_ic(v, y, pool)[k] for n, v in v1.items()}, []
    for d in range(int(draws)):
        back = np.argsort(ri.cohort_permutation(p, 100 + d))
        s, _ = model.walk_forward({n: v[:, back] for n, v in feats.items()}, y, uni, p, rows, range(2021, 2026), model.Config(seeds=(d,)))
        r = {"draw": d, "info_ic": float(np.nanmean(model.rank_ic(s, y, pool)[k]))}
        for n, v in v1.items():
            q = model.series_stats(model.rank_ic(model.fuse(v, s, pool, 0.25), y, pool)[k] - base[n], year[k])
            r[n] = {"diff": q["mean"], "lo20": q["ci95_block20"][0], "lo60": q["ci95_block60"][0]}
        res.append(r)
        ri.log(r)
    summary = {n: {"mean": float(np.mean([r[n]["diff"] for r in res])), "sd": float(np.std([r[n]["diff"] for r in res], ddof=1)),
                   "false_alarms": sum(r[n]["lo20"] > 0 and r[n]["lo60"] > 0 for r in res), "draws": len(res)} for n in v1}
    Path(out).write_text(json.dumps({"summary": summary, "draws": res}, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main(*sys.argv[1:])
