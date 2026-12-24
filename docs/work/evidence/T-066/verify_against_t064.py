"""T-066：在真实行情上核对修正版引擎。

T-064 已经用一个不调用引擎的独立实现核对过它的 ``exact`` 口径。这里沿用 T-064 的取数、错开起始日和合成流程，
只把引擎类换成本卡的 ``ExactStratifiedNavEngine``、价格仓库换回冻结版，结果应与 T-064 的 ``composite_daily_exact.csv`` 逐日相同。

需要 T-064 分支的代码（``run_nav.py`` 与 ``quantmind/research/a1min``）。在 T-064 的工作树里运行：
  PYTHONPATH=. python <本文件> --nav-exact <本分支的 quantmind/execution/nav_exact.py> --prices P --inputs DIR \
      --reference <composite_daily_exact.csv> --out <输出.json> [--placebo]
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

import pandas as pd


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--nav-exact", type=Path, required=True)
    ap.add_argument("--prices", type=Path, required=True)
    ap.add_argument("--inputs", type=Path, required=True)
    ap.add_argument("--reference", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--placebo", action="store_true")
    a = ap.parse_args()

    sys.path.insert(0, str(Path.cwd() / "docs/work/evidence/T-064"))
    import run_nav as rn
    from quantmind.research.a1min import limits, market, signals, staggered
    spec = importlib.util.spec_from_file_location("nav_exact", a.nav_exact)
    nav_exact = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(nav_exact)

    prices = market.load_panel(a.prices, "2019-01-01", rn.PLAN.eval_end)
    d = signals.Daily(prices)
    dates = pd.DatetimeIndex(sorted({t for o in rn.PLAN.offsets for t in rn.PLAN.dates(d.dates, o)}))
    beta = signals.rolling_beta(d, signals.pool_return(d), dates, 60, 40, rn.BETA)
    scores, _ = rn.build_scores(a.inputs, d, dates, a.placebo)
    px = prices[prices["trade_date"] >= rn.STORE_FROM].reset_index(drop=True)
    frozen = limits.FastPriceStore(px, rn.STORE_FROM, rn.PLAN.eval_end)              # 冻结版的涨跌停判断；修正由引擎类自己加上
    staggered.StratifiedNavEngine = nav_exact.ExactStratifiedNavEngine
    names = ["v1", "v1_beta"]
    rn.G.update(calendar=d.dates, prices=px, scores=scores, amihud=signals.amihud_v6(d, dates), variants=names, exposures=beta,
                export=False, stores={"exact": frozen})
    with rn.ProcessPoolExecutor(4, mp_context=rn.get_context("fork")) as ex:
        runs = {o: out for (_, o), out in ex.map(rn.one_sleeve, [("exact", o) for o in rn.PLAN.offsets])}
    res, daily = rn.summarise(runs, names)
    ref, out = pd.read_csv(a.reference, index_col=0, parse_dates=True), {}
    for n in names:
        cols = [f"{n}_net", f"{n}_bench"]
        out[n] = {"nav_exact": res["variants"][n]["composite"]["ann_net_excess"],
                  "t064_exact": staggered.gate_metrics(ref[cols].set_axis(["net", "bench"], axis=1))["ann_net_excess"],
                  "max_abs_daily_diff": float((daily[cols] - ref[cols]).abs().to_numpy().max())}
        print(n, out[n])
    a.out.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
