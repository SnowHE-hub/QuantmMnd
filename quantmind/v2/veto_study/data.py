"""数据读取：交易日网格、价格宽表、daily_basic 宽表、四维评分产物、事件表、公告缓存.

全部只读本地文件：数据湖最新快照、v6 价格面板、已写出的 pillars-v4 评分。不调任何 API。
宽表的行是交易日（Calendar，含停牌日），列是股票；位置 i / j 由 Market.pos / Market.col 给出。
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.dataset as ds

from quantmind.v2.pillars.common import (
    DATA,
    LAKE,
    OUT,
    Calendar,
    avail_cninfo,
    avail_date_only,
    file_sig,
    latest,
    load_cfg,
    price_panel_path,
    st_intervals,
    to_ts,
)
from quantmind.v2.pillars.score import scores_dir
from quantmind.v2.pillars.sources import CNINFO_PARTS, Sources

STUDY_OUT = OUT / "veto_event_study"
DATE_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}\.parquet$")
GRID_START = pd.Timestamp("2020-01-02")      # 状态矩阵的起点：事件区间 2021 年起，留一年给 365 天回看


def _wide_from_long(df: pd.DataFrame, cols: list[str], days: pd.DatetimeIndex, tickers: list[str]) -> dict[str, np.ndarray]:
    """长表 → 若干 (n_days, n_tickers) float64 宽表（numpy 索引赋值，不走 pandas pivot）。"""
    col = {t: j for j, t in enumerate(tickers)}
    j = df["ts_code"].map(col).to_numpy()
    ok = np.isfinite(j.astype(float))
    i = np.searchsorted(days.values, df["trade_date"].to_numpy(dtype="datetime64[ns]"))
    ok &= (i < len(days))
    ok &= days.values[np.minimum(i, len(days) - 1)] == df["trade_date"].to_numpy(dtype="datetime64[ns]")
    i, j = i[ok], j[ok].astype(int)
    out = {}
    for c in cols:
        a = np.full((len(days), len(tickers)), np.nan)
        a[i, j] = df[c].to_numpy(dtype=float)[ok]
        out[c] = a
    return out


def ffill_rows(a: np.ndarray) -> np.ndarray:
    """沿时间向前填充（不限长度）：退市 / 停牌后沿用最后已知价。"""
    return pd.DataFrame(a).ffill().to_numpy()


@dataclass
class Market:
    """价格与 daily_basic 宽表。"""

    days: pd.DatetimeIndex
    tickers: list[str]
    adj: np.ndarray                 # 复权收盘（无行情为空）
    adj_ff: np.ndarray              # 向前填充后的复权收盘
    close: np.ndarray               # 原始收盘
    traded: np.ndarray              # 当日有成交（vol > 0 且收盘有效）
    total_mv: np.ndarray            # 万元
    float_share: np.ndarray         # 万股
    has_delist: np.ndarray          # 每只股票：最终退市（list_status D 且 delist_date 非空）
    last_trade_idx: np.ndarray      # 每只股票：最后有价交易日的行号（没有为 -1）
    used: dict = field(default_factory=dict)

    def __post_init__(self):
        self.pos = {d: i for i, d in enumerate(self.days)}
        self.col = {t: j for j, t in enumerate(self.tickers)}

    def idx(self, d) -> int:
        """交易日 d 的行号；不是交易日则取其后第一个交易日。"""
        return int(np.searchsorted(self.days.values, pd.Timestamp(d).to_datetime64()))


def load_market(lo=GRID_START, hi=None, log=print) -> Market:
    t0 = time.time()
    cal = Calendar.load()
    p = price_panel_path()
    dset = ds.dataset(str(p), format="parquet")
    hi = pd.Timestamp(hi) if hi is not None else None
    e = ds.field("trade_date") >= pd.Timestamp(lo)
    if hi is not None:
        e = e & (ds.field("trade_date") <= hi)
    px = dset.to_table(columns=["ts_code", "trade_date", "close", "adj_close", "vol"], filter=e).to_pandas()
    px["trade_date"] = to_ts(px["trade_date"])
    end = px["trade_date"].max() if hi is None else min(hi, px["trade_date"].max())
    days = cal.between(lo, end)
    tickers = sorted(px["ts_code"].unique())
    w = _wide_from_long(px, ["close", "adj_close", "vol"], days, tickers)
    del px
    traded = np.isfinite(w["close"]) & (np.nan_to_num(w["vol"]) > 0)
    adj = np.where(np.isfinite(w["close"]), w["adj_close"], np.nan)
    db_p = LAKE / "daily_basic.parquet"
    dbd = ds.dataset(str(db_p), format="parquet")
    e2 = (ds.field("trade_date") >= pd.Timestamp(lo)) & (ds.field("trade_date") <= pd.Timestamp(end))
    db = dbd.to_table(columns=["ts_code", "trade_date", "total_mv", "float_share"], filter=e2).to_pandas()
    db["trade_date"] = to_ts(db["trade_date"])
    db = db[db["ts_code"].isin(set(tickers))]
    wb = _wide_from_long(db, ["total_mv", "float_share"], days, tickers)
    del db
    sb_p = LAKE / "stock_basic_full.parquet"
    sb = pd.read_parquet(sb_p, columns=["ts_code", "list_status", "delist_date"]).drop_duplicates("ts_code", keep="last").set_index("ts_code")
    dl = sb["delist_date"].notna() & (sb["delist_date"].astype(str).str.len() >= 8) & (sb["list_status"].astype(str) == "D")
    has_delist = dl.reindex(tickers).fillna(False).to_numpy(dtype=bool)
    fin = np.isfinite(w["close"])
    last_idx = np.where(fin.any(axis=0), len(days) - 1 - np.argmax(fin[::-1], axis=0), -1)
    m = Market(days=days, tickers=tickers, adj=adj, adj_ff=ffill_rows(adj), close=w["close"], traded=traded,
               total_mv=wb["total_mv"], float_share=wb["float_share"], has_delist=has_delist, last_trade_idx=last_idx,
               used={"price_panel": file_sig(p), "daily_basic": file_sig(db_p), "stock_basic_full": file_sig(sb_p),
                     "trade_cal_sse": file_sig(LAKE / "trade_cal_sse.parquet")})
    log(f"[market] {days[0].date()}..{days[-1].date()} {len(days)} days × {len(tickers)} tickers, {time.time() - t0:.0f}s")
    return m


# ---------------------------------------------------------------- 四维评分产物（研究池 / 行业 / 否决）
SCORE_COLS = ["in_pool", "industry_sw_l1", "veto", "veto_rules", "composite_eqw",
              "score_fundamental", "score_events", "score_flow", "score_price"]


def load_scores_all(rule_version: str | None = None, hi=None, log=print) -> dict[pd.Timestamp, pd.DataFrame]:
    """所有已写出的决策日 → 评分表（只取研究池、行业、否决、合成与四维分）。"""
    od = scores_dir(rule_version)
    out = {}
    for p in sorted(od.glob("2*.parquet")):
        if not DATE_NAME.match(p.name):          # 跳过 .veto / .conflict-* 等
            continue
        d = pd.Timestamp(p.stem)
        if hi is not None and d > pd.Timestamp(hi):
            continue
        x = pd.read_parquet(p, columns=SCORE_COLS)
        x["n_pillars"] = x[["score_fundamental", "score_events", "score_flow", "score_price"]].notna().sum(axis=1)
        out[d] = x
    log(f"[scores] {len(out)} decision days from {od}")
    return out


def weekly_grid(dates: list[pd.Timestamp]) -> list[pd.Timestamp]:
    """评分产物里的周频网格（去掉日频尾段）：从 extended_grid 取；取不到就按 5 个交易日的相位筛。"""
    try:
        from quantmind.line_a.f8_books import extended_grid
        from quantmind.research.gpu.folds import calendar_and_grid
        from quantmind.v2.pillars.common import ROOT
        _, frozen = calendar_and_grid(ROOT)
        full = pd.DatetimeIndex(pd.to_datetime(pd.read_parquet(ROOT / "data/lake/trade_cal_sse.parquet")["cal_date"].astype(str)))
        g = set(extended_grid(full[full <= max(dates)], frozen))
        return sorted(d for d in dates if d in g)
    except Exception:  # noqa: BLE001 - 退路：相位筛
        cal = Calendar.load()
        d0 = min(dates)
        i0 = int(np.searchsorted(cal.days.values, d0.to_datetime64()))
        keep = {cal.days[i] for i in range(i0, len(cal.days), 5)}
        return sorted(d for d in dates if d in keep)


# ---------------------------------------------------------------- 事件表（最新快照）与公告缓存
def load_event_tables(cfg: dict | None = None, hi=None, log=print) -> tuple[dict[str, pd.DataFrame], dict]:
    """六条规则需要的原始记录（带可用日 avail）。不读价格。"""
    cfg = cfg or load_cfg()
    cal = Calendar.load()
    hi = pd.Timestamp(hi) if hi is not None else pd.Timestamp("2100-01-01")
    used = {}
    out = {}
    # ST 生效区间
    used["namechange"] = file_sig(latest("namechange"))
    used["namechange_full"] = file_sig(latest("namechange_full"))
    out["st"] = st_intervals()
    # 审计意见（年报）
    p = latest("fina_audit")
    used["fina_audit"] = file_sig(p)
    au = pd.read_parquet(p, columns=["ts_code", "ann_date", "end_date", "audit_result"])
    au = au[au["end_date"].astype(str).str.endswith("1231")].copy()
    au["avail"] = avail_date_only(au["ann_date"], cal)
    au["end"] = to_ts(au["end_date"])
    au["nonstd"] = au["audit_result"].astype(str).str.strip() != "标准无保留意见"
    out["fina_audit"] = au.dropna(subset=["avail", "end"]).reset_index(drop=True)
    # 减持
    p = latest("stk_holdertrade")
    used["stk_holdertrade"] = file_sig(p)
    ht = pd.read_parquet(p, columns=["ts_code", "ann_date", "holder_name", "in_de", "change_vol", "change_ratio"])
    ht = ht.drop_duplicates(["ts_code", "ann_date", "holder_name", "in_de", "change_vol"])
    ht["avail"] = avail_date_only(ht["ann_date"], cal)
    thr = float(cfg["veto"]["holder_reduction_pct_float"])
    big = ht[(ht["in_de"] == "DE") & (ht["change_ratio"].astype(float).fillna(0.0) >= thr)]
    out["holder_reduction"] = big.dropna(subset=["avail"]).reset_index(drop=True)
    # 解禁（按 (股票, 解禁日, 公告日, 股份类型) 聚合）
    src = Sources()
    sf = src.share_float_agg(_all_tickers(), GRID_START, hi)
    used["share_float"] = file_sig(src.used["share_float"])
    sf["avail"] = avail_date_only(sf["ann_date"], cal)
    sf["fdate"] = to_ts(sf["float_date"])
    out["share_float"] = sf.dropna(subset=["avail", "fdate"]).reset_index(drop=True)
    # 公告缓存：只留立案 / 退市风险候选行
    ann, info = load_ann_flagged(cfg, hi, log=log)
    out["ann"] = ann
    used["ann_events_dir"] = {"path": info["dir"], "n_files": info["n_files"], "first": info["first"], "last": info["last"]}
    return out, used


def event_grid_days(const: dict, extra_td: int = 25) -> pd.DatetimeIndex:
    """状态网格：GRID_START 到事件区间末尾之后 extra_td 个交易日（解禁规则要看未来 20 个交易日，网格要越过事件末尾）。"""
    cal = Calendar.load()
    return cal.between(GRID_START, cal.shift(pd.Timestamp(const["event_last"]), extra_td))


def _all_tickers() -> list[str]:
    p = LAKE / "stock_basic_full.parquet"
    return sorted(pd.read_parquet(p, columns=["ts_code"])["ts_code"].unique())


def load_float_share(days: pd.DatetimeIndex, tickers: list[str]) -> tuple[np.ndarray, dict]:
    """daily_basic.float_share（万股）宽表，解禁规则用；事件提取阶段只读这一列，不读价格面板。"""
    p = LAKE / "daily_basic.parquet"
    dset = ds.dataset(str(p), format="parquet")
    e = (ds.field("trade_date") >= pd.Timestamp(days[0])) & (ds.field("trade_date") <= pd.Timestamp(days[-1]))
    db = dset.to_table(columns=["ts_code", "trade_date", "float_share"], filter=e).to_pandas()
    db["trade_date"] = to_ts(db["trade_date"])
    db = db[db["ts_code"].isin(set(tickers))]
    return _wide_from_long(db, ["float_share"], days, tickers)["float_share"], {"daily_basic": file_sig(p)}


def load_ann_flagged(cfg: dict, hi, log=print) -> tuple[pd.DataFrame, dict]:
    """公告分类缓存全部分区（≤ hi）里与立案 / 退市风险有关的行，加 avail 与 ann_flags 的 inv_t / dl_t。"""
    from quantmind.v2.pillars.events import ann_flags
    src = Sources()
    d = src.ann_dir()
    hi_s = pd.Timestamp(hi).strftime("%Y%m%d")
    fs = [p for p in sorted(d.glob("2*.parquet")) if p.stem <= hi_s]
    cols = ["announcementId", "ticker", "title", "publish_ts_bj", "event_type", "types", "stage", "importance", "is_summary_or_meta"]
    parts = []
    t0 = time.time()
    for p in fs:
        x = pd.read_parquet(p, columns=cols)
        ty = x["types"].fillna("").astype(str)
        keep = ty.str.contains("investigation|delisting_risk", regex=True) | x["title"].astype(str).str.contains("立案")
        if keep.any():
            parts.append(x[keep])
    ann = pd.concat(parts, ignore_index=True).drop_duplicates("announcementId", keep="last").reset_index(drop=True)
    cal = Calendar.load()
    day, av = avail_cninfo(ann["publish_ts_bj"], cal, cfg["pit"]["cninfo_intraday_cutoff"])
    ann["ann_day"], ann["avail"] = day, av
    ann = ann_flags(ann.dropna(subset=["avail"]).reset_index(drop=True), cfg)
    ann = ann.rename(columns={"ticker": "ts_code"})
    log(f"[ann] {len(fs)} partitions, {len(ann)} candidate rows (inv {int(ann['inv_t'].sum())}, dl {int(ann['dl_t'].sum())}), {time.time() - t0:.0f}s")
    raw_days = sorted(p.stem for p in CNINFO_PARTS.glob("2*.parquet") if p.stem <= hi_s)
    cached = {p.stem for p in fs}
    missing = [x for x in raw_days if x not in cached]
    return ann, {"dir": str(d), "n_files": len(fs), "first": fs[0].stem if fs else None, "last": fs[-1].stem if fs else None,
                 "raw_days_missing_in_cache": missing[:20], "n_raw_missing": len(missing)}


def load_limits(dates: list[pd.Timestamp]) -> pd.DataFrame:
    """stk_limit 最新快照里给定交易日的涨跌停价（trade_date 为 YYYYMMDD 字符串）。"""
    p = latest("stk_limit")
    dset = ds.dataset(str(p), format="parquet")
    vals = pa.array(sorted({pd.Timestamp(d).strftime("%Y%m%d") for d in dates}), pa.string())
    t = dset.to_table(columns=["trade_date", "ts_code", "up_limit", "down_limit"], filter=ds.field("trade_date").isin(vals)).to_pandas()
    t["trade_date"] = to_ts(t["trade_date"])
    return t.drop_duplicates(["trade_date", "ts_code"], keep="last"), file_sig(p)


def features_dates(rule_version: str | None = None) -> list[pd.Timestamp]:
    from quantmind.v2.pillars.features import features_dir
    return sorted(pd.Timestamp(p.stem) for p in features_dir(rule_version).glob("2*.parquet") if DATE_NAME.match(p.name))


__all__ = ["DATA", "STUDY_OUT", "GRID_START", "Market", "load_market", "load_scores_all", "weekly_grid",
           "load_event_tables", "load_ann_flagged", "load_limits", "features_dates", "Path"]
