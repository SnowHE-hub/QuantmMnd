"""T-065：研报 + 财报信息模型，与 v1 融合并评估（预登记见 docs/work/tasks/T-065-prereg.md）。

分三步，每步读上一步的产物，已有产物就跳过，可以断点续跑：
  extract  从冷备份包取出研报、财报、预告、快报、公告标题，压成 ≤ 7 MB 的 parquet  → <out>/compact/
  train    特征 → 逐年走步训练（2016–2025H1）→ 与 v1 融合 → IC 与区间            → <out>/ic.json、scores_v2.parquet、importance.csv
  nav      v1 与 v2 在项目净值引擎里各跑 10 个错开起始日（exact 涨跌停口径）      → <out>/nav.json

用法（仓库根目录）：
  PYTHONPATH=. python docs/work/evidence/T-065/run_info.py all --packs <packs 目录> --v1 <v1 分数目录> --qlib <qlib_bin 目录> --out <目录>
  --placebo：全部信息换给别的股票、v1 换成随机数，只检查流程与耗时；预登记提交之前只允许在假数据上这样跑。

≥ 2025-07-01 的价格和分数一律拒绝读取；研报与财报晚于面板末日的行没有对应交易日，自动丢弃。
"""
from __future__ import annotations

import argparse
import json
import resource
import shutil
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

import numpy as np
import pandas as pd

from quantmind.research.a1min import scores as sc
from quantmind.research.info import analyst, filings, model, packs, text
from quantmind.research.info.panel import Panel, load_panel

PANEL = ("2011-01-04", "2025-06-30")
GRID_ANCHOR = 20201204                     # 与 T-064 的第一个决策日同相位，网格隔 2 个交易日，正好覆盖它的全部决策日
GRID_FROM, TEST_YEARS = 20120101, tuple(range(2016, 2026))
SEGMENTS = {"2021_2025H1": (2021, 2025), "2016_2020": (2016, 2020)}      # 前者是判定区间；后者 v1 在其上选过配置，只作参考
CFG = model.Config()
T0 = time.time()


def log(*x) -> None:
    print(f"[{time.time() - T0:6.0f}s {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e6:4.1f}GB]", *x, flush=True)


# ---------------------------------------------------------------- 1. 取数
def extract(pack_dir: Path, out: Path, check: bool) -> None:
    dst = out / "compact"
    for pack, members in packs.MEMBERS.items():
        todo = {k: v for k, v in members.items() if not list(dst.glob(f"{k}_*of*.parquet"))}
        if not todo:
            log(pack, "已取过，跳过")
            continue
        if check:
            if (got := sc.sha256_file(pack_dir / pack)) != packs.SHA256[pack]:
                raise SystemExit(f"{pack} 的 sha256 与登记不一致：{got}")
            log(pack, "校验值一致")
        with tempfile.TemporaryDirectory() as tmp:
            for name, files in packs.extract(pack_dir / pack, todo, Path(tmp)).items():
                if name == "report_rc":
                    d = packs.compact_reports(pd.read_parquet(files[0], columns=packs.RC_COLS))
                elif name == "report_text":
                    d = text.compact_report_text(pd.read_parquet(files[0], columns=packs.REPORT_TEXT_COLS))
                elif name == "filing_text":
                    d = text.compact_filing_titles(packs.read_columns(files, packs.FILING_COLS))
                else:
                    d = pd.concat([x for x in map(pd.read_parquet, files) if len(x)], ignore_index=True)
                    d = d[[c for c in d.columns if not c.startswith("_") and c not in ("summary", "change_reason", "perf_summary")]]
                parts = packs.write_parts(d, dst, name)
                log(f"{name}: {len(d):,} 行，{len(parts)} 个文件，{sum(p.stat().st_size for p in parts) / 1e6:.1f} MB")


# ---------------------------------------------------------------- 2. 特征、训练、融合
def grid(p: Panel) -> np.ndarray:
    anchor = int(p.rows(np.array([GRID_ANCHOR]))[0])
    rows = np.arange(anchor % 2, len(p.dates), 2)
    return rows[p.dates[rows] >= GRID_FROM]


def load_v1(folder: Path, p: Panel, rows: np.ndarray) -> np.ndarray:
    d = sc.load_scores(folder, sc.V1_FILES, "2016-01-01", PANEL[1])
    ymd = d["as_of"].dt.strftime("%Y%m%d").astype("int64").to_numpy()
    code = d["ticker"].str.slice(0, 6).astype("int32").to_numpy()
    i, j = np.searchsorted(p.dates[rows], ymd), p.cols(code)
    k = (i < len(rows)) & (j >= 0)
    k[k] = p.dates[rows][i[k]] == ymd[k]
    out = np.full((len(rows), len(p.codes)), np.nan, "float32")
    out[i[k], j[k]] = d["score"].to_numpy()[k]
    return out


def cohort_permutation(p: Panel, seed: int = 0, block: int = 250) -> np.ndarray:
    """负对照用的置换：按首个交易日排序，只在相邻 ``block`` 只之间互换，避免把信息换给当时还没上市的股票。"""
    traded, rng = np.isfinite(p.raw_close), np.random.default_rng(seed)
    first = np.where(traded.any(axis=0), traded.argmax(axis=0), len(p.dates))
    order = np.lexsort((rng.random(len(first)), first))
    new = np.arange(len(first))
    for k in range(0, len(order), block):
        new[order[k:k + block]] = rng.permutation(order[k:k + block])
    return new


def permuted(d: pd.DataFrame, p: Panel, new: np.ndarray) -> pd.DataFrame:
    """负对照：把整只股票的信息换给另一只股票（``new[j]`` = 第 j 只换成的列号），时间、数量和内容不变，只是对不上股票。

    EPS 和目标价是每股口径，要按两只股票报告日的股价之比换算；否则除以现价后会变成"低股价"因子，负对照自己就有选股能力。"""
    code = d["code"].to_numpy() if "code" in d else pd.to_numeric(d["ts_code"].astype("string").str.slice(0, 6), errors="coerce").fillna(-1).astype(int).to_numpy()
    j = p.cols(code)
    d, j = d[j >= 0], j[j >= 0]
    if "ts_code" in d:
        return d.assign(ts_code=[f"{c:06d}" for c in p.codes[new[j]]])
    if "eps" in d:
        raw = pd.DataFrame(p.raw_close).ffill().to_numpy()
        b = np.maximum(p.next_row(d["date"].to_numpy()) - 1, 0)
        ratio = raw[b, new[j]] / raw[b, j]
        d, j = d.assign(eps=(d["eps"] * ratio).astype("float32"), tp=(d["tp"] * ratio).astype("float32"))[np.isfinite(ratio)], j[np.isfinite(ratio)]
    return d.assign(code=p.codes[new[j]])


def cached(path: Path, make: Callable[[], tuple[np.ndarray, pd.DataFrame]]) -> tuple[np.ndarray, pd.DataFrame]:
    """训练结果逐个存盘：Colab 中途断开后，重跑时已完成的模型直接读回。"""
    if path.exists():
        z = np.load(path, allow_pickle=False)
        return z["score"], pd.DataFrame(z["gain"], index=z["feature"], columns=z["year"])
    score, imp = make()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp.npz")
    np.savez_compressed(tmp, score=score, gain=imp.to_numpy(float), feature=np.array(imp.index, str), year=np.array(imp.columns, int))
    tmp.replace(path)
    return score, imp


def permutation_test(feats: dict[str, np.ndarray], y: np.ndarray, uni: np.ndarray, pool: np.ndarray, v1: np.ndarray, p: Panel, rows: np.ndarray,
                     years: range, threads: int, draws: int = 19, save: Path | None = None) -> dict:
    """信息特征整列换给同龄股票、重新训练，看真实增量排在第几。

    按时间分块的自助法只管时间上的波动；有些信息长期跟着股票走（如研报多寡），随机的长期差异也会碰巧和收益相关，要靠置换来衡量。
    真实值和每次置换都只用 1 个种子、同样的年份，两边可比。返回 p 值 = (1 + 不低于真实值的次数) / (1 + 置换次数)。``save``：每完成一次就存盘，可续跑。"""
    year = (p.dates[rows] // 10000).astype(int)
    k = (year >= years[0]) & (year <= years[-1])
    base = model.rank_ic(v1, y, pool)[k]

    def gain(x: dict[str, np.ndarray]) -> float:
        s, _ = model.walk_forward(x, y, uni, p, rows, years, model.Config(seeds=(0,)), threads)
        return float(np.nanmean(model.rank_ic(model.fuse(v1, s, pool, CFG.w_info), y, pool)[k] - base))

    done = json.loads(save.read_text()) if save and save.exists() else []
    for d in range(len(done), draws + 1):                                     # 第 0 个是真实值，其后是置换
        if d == 0:
            done.append(gain(feats))
        else:
            back = np.argsort(cohort_permutation(p, seed=d))                  # 第 j 只股票拿到的是第 back[j] 只的信息
            done.append(gain({n: v[:, back] for n, v in feats.items()}))
        if save:
            save.parent.mkdir(parents=True, exist_ok=True)
            save.write_text(json.dumps(done))
    real, null = done[0], done[1:]
    return {"real": real, "null": null, "p_value": (1 + sum(x >= real for x in null)) / (1 + draws)}


def in_universe(d: pd.DataFrame, p: Panel) -> pd.DataFrame:
    """只留可用日当天在训练股票池（成交额前 3000）里的文本：池外的既不训练也不用于选股。"""
    a, s = p.next_row(d["date"].to_numpy()), p.cols(d["code"].to_numpy())
    k = (s >= 0) & (a < len(p.dates))
    k[k] = p.adv_rank[a[k], s[k]] <= CFG.train_top
    return d[k].reset_index(drop=True)


def build_features(folder: Path, p: Panel, rows: np.ndarray, new: np.ndarray | None = None) -> dict[str, dict[str, np.ndarray]]:
    """三组特征。给了 ``new`` 就先按它把信息换到别的股票上（负对照）。"""
    def read(name: str) -> pd.DataFrame:
        d = packs.read_parts(folder, name)
        return d if new is None else permuted(d, p, new)

    rc = read("report_rc")
    rc["org"] = rc["org"].astype(str).astype("category")
    log(f"研报 {len(rc):,} 行，{rc['date'].min()} → {rc['date'].max()}，机构 {rc['org'].nunique()} 家")
    rep = analyst.report_table(rc, p)
    out = {"analyst": analyst.features(rep, p, rows)}
    log(f"研报特征 {len(out['analyst'])} 个")
    t = {k: read(k) for k in ("income", "balancesheet", "cashflow", "fina_indicator", "forecast", "express")}
    out["filings"] = filings.statement_features(t, p, rows) | filings.event_features(t, rep, p, rows)
    log(f"财报与预告特征 {len(out['filings'])} 个：{' '.join(out['filings'])}")
    target = model.rank_rows(p.forward_return(CFG.horizon), p.top(CFG.train_top)) - 0.5
    out["text"] = {}
    for kind in text.WINDOWS:
        d = in_universe(read(f"{kind}_text"), p)
        scored = text.walk_forward_text(d, target, p, range(2013, 2026), CFG.horizon)
        out["text"] |= text.text_features(kind, scored, p, rows)
        log(f"文本 {kind}：{len(d):,} 篇，打分 {len(scored):,} 篇，首个打分日 {p.dates[scored['a'].min()] if len(scored) else '无'}")
    return out


def coverage(feats: dict[str, dict[str, np.ndarray]], pool: np.ndarray, year: np.ndarray) -> dict:
    """各年选股池内每个特征的非空比例。"""
    n = {y: pool[year == y].sum() for y in np.unique(year)}
    return {name: {str(y): round(float(np.isfinite(v[year == y])[pool[year == y]].sum() / n[y]), 3) for y in n}
            for g in feats.values() for name, v in g.items()}


def train(a: argparse.Namespace) -> None:
    if (a.out / "ic.json").exists():
        log("ic.json 已存在，跳过训练")
        return
    p = load_panel(a.qlib, *PANEL)
    rows = grid(p)
    year = (p.dates[rows] // 10000).astype(int)
    uni, pool, y = p.top(CFG.train_top)[rows], p.top(CFG.pool)[rows], p.forward_return(CFG.horizon)[rows]
    log(f"价格面板 {len(p.dates)} 日 × {len(p.codes)} 只，网格 {len(rows)} 日")
    new = cohort_permutation(p)
    feats = build_features(a.out / "compact", p, rows, new if a.placebo else None)
    cov = coverage(feats, pool, year)
    everything = {k: v for g in feats.values() for k, v in g.items()}
    one_seed = model.Config(seeds=(0,))
    tmp = a.out / "cache"

    def fit(name: str, x: dict[str, np.ndarray], cfg: model.Config) -> tuple[np.ndarray, pd.DataFrame]:
        return cached(tmp / f"{name}.npz", lambda: model.walk_forward(x, y, uni, p, rows, TEST_YEARS, cfg, a.threads))

    info, imp = fit("info", everything, CFG)
    log("主模型（全部信息）训练完")
    part = {k: fit(k, v, one_seed)[0] for k, v in feats.items()}
    log("消融：" + "、".join(part) + " 各自单独训练完")
    v1 = np.random.default_rng(1).random(pool.shape).astype("float32") if a.placebo else load_v1(a.v1, p, rows)
    perm = permutation_test(everything, y, uni, pool, v1, p, rows, range(2021, 2026), a.threads, save=tmp / "permutation.json")
    log(f"置换检验：真实增量 {perm['real']:+.4f}，{len(perm['null'])} 次置换 {min(perm['null']):+.4f} ~ {max(perm['null']):+.4f}，p = {perm['p_value']:.2f}")
    del feats, everything

    def null_model() -> tuple[np.ndarray, pd.DataFrame]:
        x = {k: v for g in build_features(a.out / "compact", p, rows, new[new] if a.placebo else new).values() for k, v in g.items()}
        return model.walk_forward(x, y, uni, p, rows, TEST_YEARS, one_seed, a.threads)

    part["null"] = cached(tmp / "null.npz", null_model)[0]
    log("负对照（信息换给别的股票）训练完")
    fused = {"v2": model.fuse(v1, info, pool, CFG.w_info)} | {f"v1+{k}": model.fuse(v1, s, pool, CFG.w_info) for k, s in part.items()}

    res = {"placebo": a.placebo, "config": {**CFG.__dict__, "params": dict(CFG.params)}, "coverage_in_pool": cov, "permutation_test": perm, "segments": {}}
    ic = {k: model.rank_ic(s, y, pool) for k, s in {"v1": v1, "info": info, **part, **fused}.items()}
    top = {k: model.top_excess(np.where(pool, s, np.nan), y, pool) for k, s in {"v1": v1, **fused}.items()}
    for seg, (lo, hi) in SEGMENTS.items():
        k = (year >= lo) & (year <= hi)
        res["segments"][seg] = {
            "rank_ic_20d": {n: model.series_stats(x[k], year[k]) for n, x in ic.items()},
            "ic_minus_v1": {n: model.series_stats((ic[n] - ic["v1"])[k], year[k]) for n in fused},
            "top300_excess_20d": {n: model.series_stats(x[k], year[k]) for n, x in top.items()},
            "top300_minus_v1": {n: model.series_stats((top[n] - top["v1"])[k], year[k]) for n in fused},
            "info_coverage_in_pool": float(np.isfinite(info)[k][pool[k]].mean()),
            "info_v1_rank_corr": float(np.nanmean(model.rank_ic(info, v1, pool)[k]))}
    imp.to_csv(a.out / "importance.csv", float_format="%.4f")
    g, s = np.nonzero(np.isfinite(fused["v2"]) & (p.dates[rows] >= 20201201)[:, None])
    pd.DataFrame({"code": p.codes[s], "date": p.dates[rows][g].astype("int32"), "v1": v1[g, s].astype("float32"),
                  "v2": fused["v2"][g, s].astype("float32")}).to_parquet(a.out / "scores_v2.parquet", index=False)
    (a.out / "ic.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    shutil.rmtree(tmp, ignore_errors=True)                    # 结果已写出，中间文件不再需要
    d = res["segments"]["2021_2025H1"]
    log("2021–2025H1，20 日 RankIC：" + "  ".join(f"{n} {x['mean']:+.4f}" for n, x in d["rank_ic_20d"].items()))
    for n, x in d["ic_minus_v1"].items():
        log(f"  {n} − v1：{x['mean']:+.4f}，95% 区间 [{x['ci95_block20'][0]:+.4f}, {x['ci95_block20'][1]:+.4f}]（块长 20 日）")


# ---------------------------------------------------------------- 3. 引擎
def nav(a: argparse.Namespace) -> None:
    if (a.out / "nav.json").exists():
        log("nav.json 已存在，跳过")
        return
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "T-064"))
    import run_nav as rn

    from quantmind.research.a1min import market as mk
    from quantmind.research.a1min import signals as sg
    from quantmind.research.a1min.limits import stores
    rn.VARIANTS = {"v1": ("v1", (), rn.CFG), "v2": ("v2", (), rn.CFG)}
    rn.PAIRS = (("v2", "v1"),)
    d = pd.read_parquet(a.out / "scores_v2.parquet")
    base = pd.DataFrame({"as_of": pd.to_datetime(d["date"].astype(str)), "ticker": d["code"].map({c: sc.to_ts_code(c) for c in d["code"].unique()})})
    prices = mk.panel_from_qlib(a.qlib, "2019-06-03", PANEL[1])
    x = sg.Daily(prices)
    dates = pd.DatetimeIndex(sorted({t for o in rn.PLAN.offsets for t in rn.PLAN.dates(x.dates, o)}))
    px = prices[prices["trade_date"] >= rn.STORE_FROM].reset_index(drop=True)
    rn.G.update(calendar=x.dates, prices=px, scores={k: base.assign(score=d[k].astype("float64")) for k in ("v1", "v2")}, amihud=sg.amihud_v6(x, dates),
                variants=["v1", "v2"], exposures=None, export=False, stores=stores(px, rn.STORE_FROM, rn.PLAN.eval_end))
    log("引擎输入就绪")
    with rn.ProcessPoolExecutor(a.workers, mp_context=rn.get_context("fork")) as ex:
        runs = {o: out for (_, o), out in ex.map(rn.one_sleeve, [("exact", o) for o in rn.PLAN.offsets])}
    res, daily = rn.summarise(runs, ["v1", "v2"])
    daily.to_csv(a.out / "composite_daily.csv", float_format="%.8f", index_label="date")
    (a.out / "nav.json").write_text(json.dumps({"placebo": a.placebo, "limits": "exact", **res}, ensure_ascii=False, indent=1), encoding="utf-8")
    for n, v in res["variants"].items():
        c = v["composite"]
        log(f"{n}: 年化净超额 {c['ann_net_excess']:+.2%}  IR {c['information_ratio']:.2f}  相对回撤 {c['max_relative_wealth_drawdown']:.1%}  过线 {v['n_single_starts_pass']}/10  "
            + " ".join(f"{t}:{e:+.1%}" for t, e in c["yearly_net_excess"].items()))
    q = res["paired"]["v2-v1"]
    log(f"v2 − v1 日净收益差年化 {q['ann_mean_diff']:+.2%}，95% 区间 [{q['ci95_block20'][0]:+.2%}, {q['ci95_block20'][1]:+.2%}]")


def verdict(out: Path) -> dict:
    """预登记第 5 节。负对照本身有增量 → 流程有问题，不判读；否则 IC 配对差、置换检验、引擎净超额三条都要满足。"""
    r = json.loads((out / "ic.json").read_text(encoding="utf-8"))
    d = r["segments"]["2021_2025H1"]["ic_minus_v1"]
    v = json.loads((out / "nav.json").read_text(encoding="utf-8"))["variants"]
    low = {k: min(d[k][f"ci95_block{b}"][0] for b in (20, 60)) for k in ("v2", "v1+null")}
    c = {"negative_control_clean": low["v1+null"] <= 0, "ic_gain": low["v2"] > 0, "permutation_p05": r["permutation_test"]["p_value"] <= 0.05,
         "nav_not_worse": v["v2"]["composite"]["ann_net_excess"] >= v["v1"]["composite"]["ann_net_excess"]}
    return {**{k: bool(x) for k, x in c.items()}, "gain_detected": bool(all(c.values()))}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("stage", choices=("all", "extract", "train", "nav"))
    ap.add_argument("--packs", type=Path)
    ap.add_argument("--v1", type=Path)
    ap.add_argument("--qlib", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--threads", type=int, default=0)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--placebo", action="store_true")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    if a.stage in ("all", "extract"):
        extract(a.packs, a.out, check=not a.placebo)
    if a.stage in ("all", "train"):
        train(a)
    if a.stage in ("all", "nav"):
        nav(a)
        r = verdict(a.out)
        (a.out / "verdict.json").write_text(json.dumps(r, ensure_ascii=False), encoding="utf-8")
        log("判定：" + ("负对照异常，不判读" if not r["negative_control_clean"] else "检测到增益" if r["gain_detected"] else "未检测到增益"), r)


if __name__ == "__main__":
    main()
