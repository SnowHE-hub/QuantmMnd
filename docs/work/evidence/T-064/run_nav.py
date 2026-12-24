"""T-064：v1 冻结分数在项目净值引擎里的复核（预登记见 docs/work/tasks/T-064-prereg.md）。

引擎、成本、选股池全部用仓库原样代码；本脚本只负责喂数据、错开起始日、合成和出表。
涨跌停判断有三种口径（见 quantmind/research/a1min/limits.py）：``exact`` 主口径，``official`` 官方引擎现状，``open`` 只看开盘价。
四个敏感性方案只跑 ``exact``。
评估窗口写死在 PLAN，任何 ≥ 2025-07-01 的分数或价格都会被拒绝（scores.assert_before_holdout）。

用法（在仓库根目录）：
  PYTHONPATH=. python docs/work/evidence/T-064/run_nav.py --prices <引擎长表.parquet> --csi300 <沪深300收盘.parquet> \
      --inputs <目录：v1/、lstm/、transformer/> --out <新目录> [--placebo] [--workers 4] [--variants v1,v1_beta] [--limits exact,official,open] [--export-orders <仓库外的文件>]

--placebo：把所有模型分数换成随机数，只检查流程；预登记提交之前只允许这样跑。
--export-orders：把 v1（exact 口径）10 批的真实成交导出，供 slippage.py 用分钟线实测；含逐笔持仓信息，不进仓库。
输出：results.json（各口径下各方案的合成与单批指标、配对差、判定）、composite_daily_<口径>.csv（合成的逐日收益）、manifest.json。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from multiprocessing import get_context
from pathlib import Path

import numpy as np
import pandas as pd

from quantmind.backtest.wf_costs import SlippageTiers
from quantmind.execution.nav_engine import NavConfig
from quantmind.research.a1min import market as mk
from quantmind.research.a1min import scores as sc
from quantmind.research.a1min import signals as sg
from quantmind.research.a1min import staggered as st
from quantmind.research.a1min.limits import stores

PLAN = st.Plan(first_decision=pd.Timestamp("2020-12-04"), eval_start=pd.Timestamp("2021-01-04"),
               eval_end=pd.Timestamp("2025-06-30"))
CFG = NavConfig(horizon_td=20, rebalance_step=1, top_n=300, universe_size=1500)
CFG_SLIP2X = replace(CFG, tiers=SlippageTiers(large_bp=10.0, mid_bp=30.0, small_bp=60.0))
SCORE_FROM = pd.Timestamp("2020-12-01")
STORE_FROM = PLAN.first_decision - pd.Timedelta(days=60)      # 引擎的回看长度；更早的行情只用于算 beta 与 amihud
LISTED_MIN_TD = 60
BETA, BETA_T027 = "beta_60d_pool", "beta_252d_csi300"
YEARS = ("2020", "2021", "2022", "2023", "2024", "2025")

#: 名称 → (分数来源, 分层维度, 引擎配置)。名单与预登记一致，不增不减。
VARIANTS: dict[str, tuple[str, tuple[str, ...], NavConfig]] = {
    "v1": ("v1", (), CFG),                              # 主方案
    "v1_beta": ("v1", (BETA,), CFG),                    # beta 五组分层
    "naive4": ("naive4", (), CFG),                      # 固定对照
    "naive4_beta": ("naive4", (BETA,), CFG),
    "dl": ("dl", (), CFG),                              # LSTM + Transformer 分位平均，描述性对照
    "dl_beta": ("dl", (BETA,), CFG),
    "v1_beta252": ("v1", (BETA_T027,), CFG),            # 敏感性：T-027 的 beta 定义
    "v1_listed60": ("v1_listed60", (), CFG),            # 敏感性：候选须上市满 60 个交易日
    "v1_slip2x": ("v1", (), CFG_SLIP2X),                # 敏感性：滑点加倍
    "v1_lag1": ("v1_lag1", (), CFG),                    # 敏感性：分数晚一天
}
SENSITIVITY = ("v1_beta252", "v1_listed60", "v1_slip2x", "v1_lag1")      # 只在 exact 口径下跑
PAIRS = (("v1", "naive4"), ("v1_beta", "naive4_beta"), ("v1", "dl"), ("v1_beta", "v1"))
G: dict = {}


def names_for(limits: str, names: list[str]) -> list[str]:
    return [n for n in names if limits == "exact" or n not in SENSITIVITY]


def build_scores(inputs: Path, d: sg.Daily, dates: pd.DatetimeIndex, placebo: bool) -> tuple[dict, dict]:
    """返回 {来源: 分数表} 与输入文件的 sha256。``dates``：所有批次决策日的并集。"""
    prev = pd.DatetimeIndex(d.dates[d.rows(dates) - 1])
    if placebo:
        rng = np.random.default_rng(20261224)
        base = pd.concat([pd.DataFrame({"as_of": a, "ticker": d.tickers, "score": rng.random(len(d.tickers))})
                          for a in dates.union(prev)], ignore_index=True)
        v1, dl, sha = base, base.assign(score=rng.random(len(base))), {}
    else:
        v1 = sc.load_scores(inputs / "v1", sc.V1_FILES, SCORE_FROM, PLAN.eval_end)
        sha = {f"v1/{k}": v for k, v in sc.V1_FILES.items()}
        members = {}
        for m in ("lstm", "transformer"):
            files = {f"pred_{y}.parquet": None for y in YEARS}
            members[m] = sc.load_scores(inputs / m, files, SCORE_FROM, PLAN.eval_end, column="pred")
            sha |= {f"{m}/{f}": sc.sha256_file(inputs / m / f) for f in files}
        dl = sc.rank_average({m: x[x["as_of"].isin(dates)] for m, x in members.items()})
    lag = v1[v1["as_of"].isin(prev)].copy()
    lag["as_of"] = lag["as_of"].map(dict(zip(prev, dates, strict=True)))
    v1 = v1[v1["as_of"].isin(dates)]
    seen = d.close.notna().cumsum()
    listed = seen.loc[dates].stack(future_stack=True).rename("n").rename_axis(["as_of", "ticker"]).reset_index()
    first_day = d.close.notna().idxmax()                # 面板第一天就有成交的，视为早已上市
    old = set(first_day.index[first_day == d.dates[0]])
    ok = listed[(listed["n"] >= LISTED_MIN_TD) | listed["ticker"].isin(old)][["as_of", "ticker"]]
    return {"v1": v1, "v1_lag1": lag, "v1_listed60": v1.merge(ok, on=["as_of", "ticker"]),
            "naive4": sg.naive_four(d, dates), "dl": dl[dl["as_of"].isin(dates)]}, sha


def one_sleeve(job: tuple[str, int]) -> tuple[tuple[str, int], dict]:
    limits, offset = job
    dates, out = PLAN.dates(G["calendar"], offset), {}
    with st.shared_price_store(G["prices"], G["stores"][limits]):
        for name in names_for(limits, G["variants"]):
            src, dims, cfg = VARIANTS[name]
            r = st.run_sleeve(G["scores"][src], G["prices"], dates, cfg, amihud=G["amihud"],
                              exposures=G["exposures"] if dims else None, dims=dims)
            s, to = r["summary"], r["targets"]
            out[name] = {"returns": st.sleeve_returns(r, PLAN), "first_decision": str(dates[0].date()),
                         "n_rebalances": int(len(dates)), "annualized_oneway_turnover": s["turnover"]["annualized_oneway"],
                         "cost_drag_ann": s["costs"]["cost_drag_ann"], "n_writeoffs": s["execution"]["n_writeoffs"],
                         "min_candidates": int(to["n_candidates"].min()), "min_target": int(to["n_target"].min()),
                         "rejected_orders": s["execution"]["rejection_distinct_order_counts"]}
            if G["export"] and (limits, name) == ("exact", "v1"):
                out[name]["orders"] = orders_of(r)
    return job, out


def orders_of(r: dict) -> pd.DataFrame:
    """引擎的成交记录 → slippage.py 的订单表；权重 = 成交额 / 决策日净值。退市清仓不算订单。"""
    t = r["trades"][r["trades"]["status"] == "filled"]
    nav = r["targets"].set_index("as_of")["nav_at_decision"]
    return pd.DataFrame({"date": t["fill_date"].str.replace("-", "").astype("int32"), "code": t["ticker"].str[:6], "side": t["side"],
                         "tier_bp": t["slippage_bp"].astype("float32"), "weight": (t["gross_value"] / t["decision_asof"].map(nav)).astype("float32")})


def summarise(runs: dict[int, dict], names: list[str]) -> tuple[dict, pd.DataFrame]:
    """一种涨跌停口径下：各方案的合成指标、单批指标、配对差与 T-027 规则。"""
    comp, res = {}, {"variants": {}, "paired": {}}
    for name in names:
        per = [runs[o][name] for o in PLAN.offsets]
        comp[name] = st.composite([p["returns"] for p in per])
        single = [st.gate_metrics(p["returns"]) for p in per]
        res["variants"][name] = {
            "composite": st.gate_metrics(comp[name]), "excess": st.excess_ci(comp[name]),
            "single_starts": [{"offset": o, **{k: v for k, v in p.items() if k not in ("returns", "orders")},
                               **{k: m[k] for k in ("ann_net_excess", "information_ratio", "max_relative_wealth_drawdown",
                                                    "yearly_net_excess", "research_gate_v2_pass")}}
                              for o, p, m in zip(PLAN.offsets, per, single, strict=True)],
            "n_single_starts_pass": int(sum(m["research_gate_v2_pass"] for m in single)),
            "annualized_oneway_turnover": float(np.mean([p["annualized_oneway_turnover"] for p in per])),
            "cost_drag_ann": float(np.mean([p["cost_drag_ann"] for p in per]))}
    for x, y in PAIRS:
        if x in comp and y in comp:
            res["paired"][f"{x}-{y}"] = st.paired(comp[x], comp[y])
    if "v1" in comp and "v1_beta" in comp:
        v = res["variants"]
        res["t027_rule_v1_beta"] = st.t027_rule(v["v1"]["composite"], v["v1_beta"]["composite"],
                                                res["paired"]["v1_beta-v1"]["ann_mean_diff"])
    f = pd.concat(comp, axis=1)
    f.columns = [f"{x}_{y}" for x, y in f.columns]
    return res, f


def git_head() -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prices", type=Path, required=True)
    ap.add_argument("--csi300", type=Path, required=True)
    ap.add_argument("--inputs", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--variants", default=",".join(VARIANTS))
    ap.add_argument("--limits", default="exact,official,open")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--placebo", action="store_true")
    ap.add_argument("--export-orders", type=Path)
    a = ap.parse_args()
    if a.export_orders and Path.cwd() in a.export_orders.resolve().parents:
        raise SystemExit("--export-orders 必须指到仓库外")
    if (a.out / "results.json").exists():
        raise SystemExit(f"{a.out}/results.json 已存在，不覆盖")
    a.out.mkdir(parents=True, exist_ok=True)
    names, limits, t0 = a.variants.split(","), a.limits.split(","), time.time()

    prices = mk.load_panel(a.prices, "2019-01-01", PLAN.eval_end)
    d = sg.Daily(prices)
    dates = pd.DatetimeIndex(sorted({x for o in PLAN.offsets for x in PLAN.dates(d.dates, o)}))
    csi = pd.read_parquet(a.csi300)["close"]
    sc.assert_before_holdout(csi.index, "CSI300 series")
    b60 = sg.rolling_beta(d, sg.pool_return(d), dates, 60, 40, BETA)
    b252 = sg.rolling_beta(d, csi.reindex(d.dates).pct_change(fill_method=None), dates, 252, 50, BETA_T027)
    table, sha = build_scores(a.inputs, d, dates, a.placebo)
    px = prices[prices["trade_date"] >= STORE_FROM].reset_index(drop=True)
    G.update(calendar=d.dates, prices=px, scores=table, amihud=sg.amihud_v6(d, dates), variants=names, export=bool(a.export_orders),
             exposures=pd.concat([b60, b252], axis=1), stores=stores(px, STORE_FROM, PLAN.eval_end))
    del prices, d
    print(f"输入就绪 {time.time() - t0:.0f}s，决策日 {len(dates)} 个，方案 {names}，涨跌停口径 {limits}", flush=True)

    runs: dict[str, dict[int, dict]] = {k: {} for k in limits}
    with ProcessPoolExecutor(a.workers, mp_context=get_context("fork")) as ex:
        for (k, o), out in ex.map(one_sleeve, [(k, o) for k in limits for o in PLAN.offsets]):
            runs[k][o] = out
            print(f"{k} 起始日偏移 {o:2d} 完成 {time.time() - t0:.0f}s", flush=True)

    if a.export_orders:
        o = pd.concat([runs["exact"][k]["v1"]["orders"].assign(offset=k) for k in PLAN.offsets], ignore_index=True)
        o.to_parquet(a.export_orders, index=False)
        print(f"导出 {len(o)} 笔成交 → {a.export_orders}", flush=True)
    res = {"placebo": a.placebo, "window": [str(PLAN.eval_start.date()), str(PLAN.eval_end.date())]}
    for k in limits:
        res[k], f = summarise(runs[k], names_for(k, names))
        f.to_csv(a.out / f"composite_daily_{k}.csv", float_format="%.8f", index_label="date")
    (a.out / "results.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    man = {"git_head": git_head(), "placebo": a.placebo, "price_file": a.prices.name,
           "price_sha256": sc.sha256_file(a.prices), "csi300_sha256": sc.sha256_file(a.csi300), "score_sha256": sha,
           "decision_dates": len(dates), "offsets": list(PLAN.offsets), "seconds": round(time.time() - t0)}
    (a.out / "manifest.json").write_text(json.dumps(man, ensure_ascii=False, indent=1), encoding="utf-8")

    for k in limits:
        print(f"\n涨跌停口径 {k}\n{'方案':12s} 净超额    IR   相对回撤  beta  过线批数 | 分年净超额")
        for name, v in res[k]["variants"].items():
            c = v["composite"]
            print(f"{name:12s} {c['ann_net_excess']:+7.2%} {c['information_ratio']:5.2f} "
                  f"{c['max_relative_wealth_drawdown']:7.1%} {c['beta']:6.2f}  {v['n_single_starts_pass']:2d}/10  | "
                  + " ".join(f"{y}:{x:+.1%}" for y, x in c["yearly_net_excess"].items()))
        for p, v in res[k]["paired"].items():
            print(f"配对差 {p}: {v['ann_mean_diff']:+.1%} [{v['ci95_block20'][0]:+.1%}, {v['ci95_block20'][1]:+.1%}]")
    print(f"用时 {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
