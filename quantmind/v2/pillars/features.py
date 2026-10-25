"""quantmind.v2.pillars.features — 四维特征注册表、features_for、历史回填、每日增量与覆盖率报告（A2）.

1. 注册表 REGISTRY：每个特征的定义、单位、时点规则、来源、评分方向（spec.py），docs/v2/pillars.md 的特征表由它生成；
2. features_for(as_of, tickers)：研究池 + 额外请求的股票，返回一张表（行 = 股票），只用 as_of 收盘前可得的数据；
3. 回填：v6_1 周频网格（与 T-052 / 每日运行同一相位：folds.calendar_and_grid + f8_books.extended_grid）从 backfill_start 起，
   再加最近 daily_tail_trading_days 个交易日的日频；按年分批（每批一次读数据），结果按 rule_version 分目录，
   已存在的文件不重写（规则变了就换 rule_version，不覆盖旧产物）；
4. 每个产物配一份清单：规则版本、配置哈希、代码版本、研究池来源、输入文件（路径 / 大小 / 修改时间 / sha256）、公告缓存状态。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import pandas as pd

from quantmind.v2.pillars import events, flow, fundamental, price
from quantmind.v2.pillars.common import (
    PILLARS_OUT,
    Calendar,
    cfg_hash,
    file_sig,
    git_head,
    industry_tushare,
    load_cfg,
    sw_l1_on,
    write_json,
    write_new,
)
from quantmind.v2.pillars.panel import Ctx
from quantmind.v2.pillars.sources import Sources
from quantmind.v2.pillars.spec import PILLARS

SPECS = fundamental.SPECS + events.SPECS + flow.SPECS + price.SPECS
REGISTRY = {s.name: s for s in SPECS}
META_COLS = ["as_of", "in_pool", "industry_sw_l1", "industry_tushare"]
VETO_COLS = list(events.VETO_RULES)
assert len(REGISTRY) == len(SPECS), "duplicate feature names"
assert all(s.pillar in PILLARS for s in SPECS)


def feature_columns() -> list[str]:
    return [s.name for s in SPECS]


def features_dir(rule_version: str | None = None) -> Path:
    return PILLARS_OUT / "features" / (rule_version or load_cfg()["rule_version"])


def compute_batch(targets, extra=(), src: Sources | None = None, cfg: dict | None = None, pools: dict | None = None,
                  log=None) -> dict:
    """一批决策日：{D: (特征表, 说明)}。批内各决策日互不影响（只取 <= D 的行 / 记录）。"""
    src = src or Sources()
    cfg = cfg or load_cfg()
    t0 = time.time()
    ctx = Ctx(src, targets, extra, cfg, pools)
    if log:
        log(f"[features] ctx {ctx.targets[0].date()}..{ctx.targets[-1].date()}: {len(ctx.targets)} dates, "
            f"{len(ctx.tickers)} tickers, {len(ctx.dates)} bars, {time.time() - t0:.0f}s")
    har = price.har_by_target(ctx)
    ind_ts = industry_tushare(src.lake)
    order = META_COLS + feature_columns() + VETO_COLS
    res = {}
    for d in ctx.targets:
        rows = ctx.rows_for(d)
        f, x = fundamental.compute(ctx, d)
        e, info = events.compute(ctx, d, x["inc_end"])
        s = flow.compute(ctx, d)
        p = price.compute(ctx, d, har)
        df = pd.concat([f, e, s, p], axis=1)
        df["as_of"] = str(d.date())
        df["in_pool"] = df.index.isin(ctx.pools[d])
        df["industry_sw_l1"] = sw_l1_on(ctx.sw, d).reindex(rows).to_numpy()
        df["industry_tushare"] = ind_ts.reindex(rows).to_numpy()
        df = df[order].sort_index()
        df.index.name = "ticker"
        res[d] = (df, info | {"pool_source": ctx.pool_src[d], "n_pool": len(ctx.pools[d]), "n_rows": len(df)})
    if log:
        log(f"[features] computed {len(res)} dates in {time.time() - t0:.0f}s")
    return res


def features_for(as_of, tickers=None, src: Sources | None = None, cfg: dict | None = None,
                 pools: dict | None = None) -> pd.DataFrame:
    """as_of 当日的四维特征（研究池 + tickers）。"""
    d = pd.Timestamp(as_of).normalize()
    return compute_batch([d], tickers or (), src, cfg, pools)[d][0]


def manifest(d: pd.Timestamp, df: pd.DataFrame, info: dict, src: Sources, cfg: dict, path: Path) -> dict:
    inputs = {k: file_sig(v) if Path(v).is_file() else {"path": v} for k, v in sorted(src.used.items())}
    return {"as_of": str(d.date()), "rule_version": cfg["rule_version"], "cfg_hash": cfg_hash(cfg), "git_head": git_head(),
            "path": str(path), "n_rows": int(len(df)), "n_pool": int(df["in_pool"].sum()), "columns": list(df.columns),
            "pit": "决策时刻 = as_of 收盘后；规则见 configs/v2/pillars.yaml pit 段与 docs/v2/pillars.md",
            "built_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "inputs": inputs, **info}


def write_batch(res: dict, src: Sources, cfg: dict, log=print) -> list[dict]:
    od = features_dir(cfg["rule_version"])
    out = []
    for d, (df, info) in sorted(res.items()):
        p = od / f"{d.date()}.parquet"
        if write_new(p, df):
            m = manifest(d, df, info, src, cfg, p)
            write_json(p.with_suffix(".manifest.json"), m)
            out.append(m)
            log(f"[features] wrote {p} ({len(df)} rows)")
        else:
            log(f"[features] exists, not rewritten: {p}")
    return out


def build_one(as_of: str, tickers: list[str] | None = None, log=print) -> dict:
    """每日增量：as_of 一天。额外请求的股票不写进共享产物（产物只含研究池，结果与请求无关），直接返回。"""
    cfg = load_cfg()
    d = pd.Timestamp(as_of).normalize()
    p = features_dir(cfg["rule_version"]) / f"{d.date()}.parquet"
    if tickers:
        df = features_for(d, tickers)
        return {"as_of": str(d.date()), "n_rows": len(df), "path": None, "frame": df}
    if p.exists():
        log(f"[features] exists: {p}")
        return {"as_of": str(d.date()), "n_rows": len(pd.read_parquet(p, columns=["in_pool"])), "path": str(p)}
    src = Sources()
    res = compute_batch([d], (), src, cfg, log=log)
    write_batch(res, src, cfg, log=log)
    return {"as_of": str(d.date()), "n_rows": len(res[d][0]), "path": str(p)}


def decision_grid(start=None, end=None, cfg: dict | None = None) -> list[pd.Timestamp]:
    """周频网格（v6_1 相位延伸）∩ [start, end] ∪ 最近 N 个交易日。"""
    from quantmind.line_a.f8_books import extended_grid
    from quantmind.research.gpu.folds import calendar_and_grid
    from quantmind.v2.pillars.common import ROOT
    cfg = cfg or load_cfg()
    cal = Calendar.load()
    _, frozen = calendar_and_grid(ROOT)
    full = pd.DatetimeIndex(pd.to_datetime(pd.read_parquet(ROOT / "data/lake/trade_cal_sse.parquet")["cal_date"].astype(str)))
    end = pd.Timestamp(end) if end else full.max()
    start = pd.Timestamp(start or cfg["panel"]["backfill_start"])
    full = full[full <= end].sort_values()
    grid = [d for d in extended_grid(full, frozen) if start <= d <= end]
    tail = list(cal.between(cal.shift(end, -(int(cfg["panel"]["daily_tail_trading_days"]) - 1)), end))
    return sorted(set(grid) | set(tail))


def backfill(start=None, end=None, dates: list[str] | None = None, log=print) -> dict:
    cfg = load_cfg()
    grid = [pd.Timestamp(x) for x in dates] if dates else decision_grid(start, end, cfg)
    od = features_dir(cfg["rule_version"])
    todo = [d for d in grid if not (od / f"{d.date()}.parquet").exists()]
    log(f"[backfill] {len(grid)} grid dates, {len(todo)} to build -> {od}")
    chunk = int(cfg["panel"]["chunk_dates"])
    by_year: dict[int, list] = {}
    for d in todo:
        by_year.setdefault(d.year, []).append(d)
    written = []
    for _, ds in sorted(by_year.items()):
        for k in range(0, len(ds), chunk):
            src = Sources()
            res = compute_batch(ds[k:k + chunk], (), src, cfg, log=log)
            written += write_batch(res, src, cfg, log=log)
            del res
    summary = {"rule_version": cfg["rule_version"], "grid": [str(d.date()) for d in grid], "written": len(written),
               "dir": str(od), "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    write_json(od / f"_backfill_{time.strftime('%Y%m%dT%H%M%S')}.json", summary)
    return summary


# ---------------------------------------------------------------- 覆盖率
def coverage_table(rule_version: str | None = None) -> pd.DataFrame:
    """每个已写出的决策日：研究池内每个特征的非空比例。"""
    od = features_dir(rule_version)
    rows = []
    for p in sorted(od.glob("2*.parquet")):
        df = pd.read_parquet(p)
        pool = df[df["in_pool"]]
        r = {"as_of": p.stem, "n_pool": len(pool)}
        for c in feature_columns() + VETO_COLS:
            r[c] = float(pool[c].notna().mean()) if len(pool) else np.nan
        rows.append(r)
    return pd.DataFrame(rows)


def coverage_report(rule_version: str | None = None, log=print) -> dict:
    cov = coverage_table(rule_version)
    if cov.empty:
        raise FileNotFoundError(f"no feature files under {features_dir(rule_version)}")
    cov["year"] = cov["as_of"].str[:4]
    cols = feature_columns() + VETO_COLS
    by_year = cov.groupby("year")[cols].mean()
    overall = cov[cols].mean()
    od = features_dir(rule_version)
    res = {"rule_version": rule_version or load_cfg()["rule_version"], "n_dates": int(len(cov)),
           "first": cov["as_of"].min(), "last": cov["as_of"].max(), "pool_n_median": float(cov["n_pool"].median()),
           "overall": overall.round(4).to_dict(), "by_year": by_year.round(4).to_dict(orient="index")}
    write_json(od / "_coverage.json", res)
    log(f"[coverage] {len(cov)} dates -> {od / '_coverage.json'}")
    return res


def coverage_markdown(res: dict) -> str:
    years = sorted(res["by_year"])
    head = "| 特征 | 维度 | 方向 | 全部 | " + " | ".join(years) + " |"
    lines = [head, "|" + "---|" * (4 + len(years))]
    for c in feature_columns() + VETO_COLS:
        s = REGISTRY.get(c)
        pil = s.pillar if s else "veto"
        dr = {1: "+", -1: "−", 0: "展示"}[s.direction] if s else "否决"
        vals = " | ".join(f"{res['by_year'][y][c]:.0%}" for y in years)
        lines.append(f"| `{c}` | {pil} | {dr} | {res['overall'][c]:.0%} | {vals} |")
    return "\n".join(lines)


def registry_markdown() -> str:
    lines = ["| 特征 | 维度 | 定义 | 单位 | 时点规则 | 来源 | 方向 | 参照组 |", "|---|---|---|---|---|---|---|---|"]
    for s in SPECS:
        dr = {1: "+1", -1: "−1", 0: "0（展示）"}[s.direction]
        lines.append(f"| `{s.name}` | {s.pillar} | {s.definition} | {s.unit} | {s.pit} | {s.source} | {dr} | "
                     f"{'行业内' if s.scope == 'industry' else '研究池'} |")
    return "\n".join(lines)


def load_features(as_of: str, rule_version: str | None = None) -> pd.DataFrame:
    p = features_dir(rule_version) / f"{pd.Timestamp(as_of).date()}.parquet"
    if not p.exists():
        raise FileNotFoundError(str(p))
    return pd.read_parquet(p)


def load_manifest(as_of: str, rule_version: str | None = None) -> dict:
    p = features_dir(rule_version) / f"{pd.Timestamp(as_of).date()}.manifest.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
