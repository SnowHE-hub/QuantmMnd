"""quantmind.v2.api.pillars — 四维评分与市场态势的只读接口（Alpha）.

- GET /api/v2/pillars/{date}?tickers=…&top=…&sort=…   当日评分表（研究池；tickers 过滤）
- GET /api/v2/pillars/{date}/{ticker}                  单只股票：四维分数、驱动子项、全部特征（含定义 / 单位 / 时点规则）、否决与证据编号
- GET /api/v2/regime/history?start=&end=               逐日态势
- GET /api/v2/regime/{date}                            某日态势、原始态势、各条规则是否命中、输入指标
只读：只读 build_pillars.py / build_regime.py 写好的文件，不触发计算、下载或模型调用；缺文件返回 404 并说明原因。
date 可以是 YYYY-MM-DD 或 latest。
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd
from fastapi import APIRouter, HTTPException, Query

router = APIRouter()
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TICKER = re.compile(r"^\d{6}\.(SH|SZ|BJ)$")
SORTS = ("composite_eqw", "fundamental", "events", "flow", "price")
MAX_TICKERS = 300


def _clean(v):
    if isinstance(v, (float, np.floating)):
        return None if not np.isfinite(v) else float(v)
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.bool_,)):
        return bool(v)
    if v is pd.NaT:
        return None
    return v


def _records(df: pd.DataFrame) -> list[dict]:
    return [{k: _clean(v) for k, v in r.items()} for r in df.reset_index().to_dict(orient="records")]


@lru_cache(maxsize=16)
def _read(path: str, mtime: float) -> pd.DataFrame:
    return pd.read_parquet(path)


def _load(p: Path) -> pd.DataFrame:
    if not p.exists():
        raise HTTPException(404, f"not built: {p.name}")
    return _read(str(p), p.stat().st_mtime)


def _scores_dir() -> Path:
    from quantmind.v2.pillars.score import scores_dir
    return scores_dir()


def _resolve(date: str, base: Path, pattern: str = "2*.parquet", strip: str = "") -> str:
    if date == "latest":
        ds = sorted(p.name.replace(".parquet", "").replace(strip, "") for p in base.glob(pattern)
                    if not p.name.endswith(".veto.parquet"))
        if not ds:
            raise HTTPException(404, f"no files under {base}")
        return ds[-1]
    if not DATE.match(date):
        raise HTTPException(400, "date must be YYYY-MM-DD or latest")
    try:
        pd.Timestamp(date)
    except ValueError as e:
        raise HTTPException(400, f"bad date: {date}") from e
    return date


def _tickers(s: str | None) -> list[str]:
    if not s:
        return []
    t = [x.strip().upper() for x in s.split(",") if x.strip()]
    bad = [x for x in t if not TICKER.match(x)]
    if bad:
        raise HTTPException(400, f"bad tickers: {bad[:5]}")
    if len(t) > MAX_TICKERS:
        raise HTTPException(400, f"at most {MAX_TICKERS} tickers")
    return list(dict.fromkeys(t))


def _parse_drivers(v):
    return json.loads(v) if isinstance(v, str) and v else None


@router.get("/api/v2/pillars/{date}")
def pillars_day(date: str, tickers: str | None = None, top: int = Query(0, ge=0, le=5000),
                sort: str = Query("composite_eqw"), pool_only: bool = True) -> dict:
    from quantmind.v2.pillars.score import COMPOSITE_LABEL
    from quantmind.v2.pillars.spec import PILLARS
    if sort not in SORTS:
        raise HTTPException(400, f"sort must be one of {SORTS}")
    tk = _tickers(tickers)                    # 先校验输入，再读文件
    base = _scores_dir()
    d = _resolve(date, base)
    sc = _load(base / f"{d}.parquet")
    missing = []
    if tk:
        missing = [t for t in tk if t not in sc.index]
        sc = sc.loc[[t for t in tk if t in sc.index]]
        if sc.empty:
            raise HTTPException(404, f"none of the tickers are in the stored scores for {d} (stored = research pool); missing: {missing}")
    elif pool_only:
        sc = sc[sc["in_pool"]]
    col = sort if sort == "composite_eqw" else f"score_{sort}"
    sc = sc.sort_values(col, ascending=False, na_position="last")
    if top:
        sc = sc.head(top)
    rows = _records(sc)
    for r in rows:
        for p in PILLARS:
            r[f"drivers_{p}"] = _parse_drivers(r.get(f"drivers_{p}"))
    man = base / f"{d}.manifest.json"
    meta = json.loads(man.read_text(encoding="utf-8")) if man.exists() else {}
    return {"as_of": d, "rule_version": base.name, "composite_label": COMPOSITE_LABEL, "n": len(rows), "missing": missing,
            "sort": col, "manifest": {k: meta.get(k) for k in ("cfg_hash", "git_head", "features_file", "n_pool", "n_veto",
                                                                "pillar_coverage_pool", "built_at")},
            "rows": rows}


@router.get("/api/v2/pillars/{date}/{ticker}")
def pillars_ticker(date: str, ticker: str) -> dict:
    from quantmind.v2.pillars.features import SPECS, VETO_COLS, features_dir
    from quantmind.v2.pillars.score import COMPOSITE_LABEL
    from quantmind.v2.pillars.spec import PILLAR_CN, PILLARS
    t = ticker.strip().upper()
    if not TICKER.match(t):
        raise HTTPException(400, "ticker must look like 000001.SZ")
    base = _scores_dir()
    d = _resolve(date, base)
    sc = _load(base / f"{d}.parquet")
    feat = _load(features_dir() / f"{d}.parquet")
    if t not in sc.index or t not in feat.index:
        raise HTTPException(404, f"{t} not in the stored research-pool scores for {d}")
    sub = _subscores(str(features_dir() / f"{d}.parquet"), (features_dir() / f"{d}.parquet").stat().st_mtime)
    r, f = sc.loc[t], feat.loc[t]
    pillars = {}
    for p in PILLARS:
        feats = []
        for s in SPECS:
            if s.pillar != p:
                continue
            feats.append({"name": s.name, "value": _clean(f[s.name]), "subscore": _clean(sub.at[t, s.name]) if s.name in sub else None,
                          "direction": s.direction, "scope": s.scope, "unit": s.unit, "definition": s.definition, "pit": s.pit,
                          "source": s.source})
        pillars[p] = {"name": PILLAR_CN[p], "score": _clean(r[f"score_{p}"]), "coverage": _clean(r[f"coverage_{p}"]),
                      "n_available": r[f"n_{p}"], "drivers": _parse_drivers(r[f"drivers_{p}"]), "features": feats}
    hits = {c: str(f[c]).split(";") for c in VETO_COLS if isinstance(f[c], str) and f[c]}
    unknown = [c for c in VETO_COLS if f[c] is None or (isinstance(f[c], float) and not np.isfinite(f[c]))]
    return {"as_of": d, "ticker": t, "in_pool": bool(r["in_pool"]), "industry_sw_l1": _clean(f["industry_sw_l1"]),
            "industry_tushare": _clean(f["industry_tushare"]), "composite_eqw": _clean(r["composite_eqw"]),
            "composite_label": COMPOSITE_LABEL, "pillars": pillars, "veto": {"hits": hits, "unknown": unknown},
            "rule_version": base.name}


@lru_cache(maxsize=8)
def _subscores(path: str, mtime: float) -> pd.DataFrame:
    from quantmind.v2.pillars.common import load_cfg
    from quantmind.v2.pillars.score import subscores
    return subscores(pd.read_parquet(path), load_cfg())


# ---------------------------------------------------------------- 态势
def _regime() -> tuple[pd.DataFrame, str]:
    from quantmind.v2.regime import latest_labels, load_cfg
    try:
        lab, p = latest_labels(load_cfg())
    except FileNotFoundError as e:
        raise HTTPException(404, str(e)) from e
    return _read(str(p), p.stat().st_mtime), p.name


def _parse_date(v: str, what: str = "date") -> pd.Timestamp:
    """YYYY-MM-DD 且是合法日期，否则 400（正则放过的 2024-13-45 之类不能变成 500）。"""
    if not DATE.match(v):
        raise HTTPException(400, f"{what} must be YYYY-MM-DD")
    try:
        return pd.Timestamp(v)
    except ValueError as e:
        raise HTTPException(400, f"bad {what}: {v}") from e


@router.get("/api/v2/regime/history")
def regime_history(start: str | None = None, end: str | None = None) -> dict:
    s = _parse_date(start, "start") if start is not None else None
    e = _parse_date(end, "end") if end is not None else None
    lab, name = _regime()
    x = lab.loc[s if s is not None else lab.index[0]: e if e is not None else lab.index[-1]]
    if x.empty:
        raise HTTPException(404, "no labels in range")
    from quantmind.v2.regime import spells
    sp = spells(x)
    rows = [{"date": str(d.date()), "state": r.state, "state_cn": r.state_cn, "raw_state": r.raw_state,
             "days_in_state": int(r.days_in_state), "warmup": bool(r.warmup)} for d, r in x.iterrows()]
    return {"file": name, "start": rows[0]["date"], "end": rows[-1]["date"], "n": len(rows),
            "spells": [{"state": s.state, "start": str(s.start.date()), "end": str(s.end.date()), "days": int(s.days)}
                       for s in sp.itertuples()], "rows": rows}


@router.get("/api/v2/regime/{date}")
def regime_day(date: str) -> dict:
    d = None if date == "latest" else _parse_date(date)
    lab, name = _regime()
    if d is None:
        d = lab.index[-1]
    else:
        if d not in lab.index:
            raise HTTPException(404, f"no regime label for {date} (not a trading day, or after {lab.index[-1].date()})")
    r = lab.loc[d]
    hits = {c[4:]: bool(r[c]) for c in lab.columns if c.startswith("hit_")}
    skip = {"state", "state_cn", "raw_state", "raw_state_cn", "days_in_state", "warmup"} | {c for c in lab.columns if c.startswith("hit_")}
    metrics = {c: _clean(r[c]) if not isinstance(r[c], pd.Timestamp) else str(r[c].date()) for c in lab.columns if c not in skip}
    return {"date": str(d.date()), "file": name, "state": r["state"], "state_cn": r["state_cn"], "raw_state": r["raw_state"],
            "raw_state_cn": r["raw_state_cn"], "days_in_state": int(r["days_in_state"]), "warmup": bool(r["warmup"]),
            "rule_hits": hits, "metrics": metrics}
