"""quantmind.v2.pillars.sources — 四维特征的全部原始数据读取入口.

为什么单独一层：
1. 时点正确要能被测试证明：测试继承 Sources、往返回结果里注入"未来"记录，检查特征不变；
2. 每个读取都带硬截止 hi（按该来源的日期列 <= hi），上层再按逐条的可用日 avail <= as_of 过滤；
3. 只读需要的列、按日期与股票过滤（pyarrow 下推过滤），控制内存（WSL 共享 11G，见 agent_brief）；
4. 记录用到的每一个输入文件，写进产物清单（可复现）。
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.dataset as ds

from quantmind.v2.pillars import common
from quantmind.v2.pillars.common import (
    LAKE,
    latest,
    price_panel_path,
    st_intervals,
    sw_members,
    to_ts,
)

CNINFO_PARTS = LAKE / "text/cninfo/_parts"
LAKE_PIT = common.DATA / "lake_pit"


def _max_str(path: Path, col: str) -> str:
    """一列（YYYYMMDD 字符串）的最大值：lake_pit 的覆盖末日。"""
    t = ds.dataset(str(path), format="parquet").to_table(columns=[col]).column(col)
    return str(pc.max(t.cast(pa.string())).as_py())


def _rank_str(s: pd.Series) -> pd.Series:
    """字符串的字典序名次（0 起，稳定）：整行内容键的并列序。"""
    order = np.argsort(s.astype(str).to_numpy(), kind="stable")
    r = np.empty(len(s), dtype="int64")
    r[order] = np.arange(len(s))
    return pd.Series(r, index=s.index)


def _pit_fina(cols: tuple[str, ...]) -> tuple[pd.DataFrame, dict]:
    """pit_fundamentals 的结果按输入文件签名缓存（回填一次进程里多批共用；它要对账 26 万行，约半分钟）。"""
    from quantmind.v2.pit_fundamentals import t039
    b = t039()
    files = [LAKE_PIT / f"{t}.parquet" for t in ("fina_indicator", "income", "balancesheet")]
    files.append(common.ROOT / b.FROZEN_FIN / "fina_indicator_full.parquet")
    sig = tuple((str(f), f.stat().st_size, f.stat().st_mtime) for f in files)
    return _pit_fina_cached(cols, sig)


@lru_cache(maxsize=2)
def _pit_fina_cached(cols: tuple[str, ...], sig: tuple) -> tuple[pd.DataFrame, dict]:
    from quantmind.v2.pit_fundamentals import pit_fundamentals
    need = tuple(dict.fromkeys([*cols, "netprofit_margin", "debt_to_assets"]))
    fi, info = pit_fundamentals(common.ROOT, need)
    fi = fi.reset_index(drop=True)
    fi["_ord"] = np.arange(len(fi), dtype="int64")          # pit_fundamentals 已按 (代码, 报告期, ann_date, 整行内容) 排好
    strict, n_later = strict_fina_avail(fi)
    fi["avail_date"] = strict
    info = info | {"inputs_sig": [list(s) for s in sig], "pillars_strict_rule": STRICT_RULE,
                   "rows_pushed_later_by_strict_rule": n_later}
    return fi[["ts_code", "ann_date", "end_date", "avail_date", *cols, "_ord"]], info


STRICT_RULE = ("在 T-039 v1a 的可用日之上再取最大：净利率（对 income 的 100·n_income/revenue）与资产负债率（对 balancesheet 的 "
               "100·负债/资产）各自对得上的报表版本里最早的 f_ann_date，两者都要已公布")


def strict_fina_avail(fi: pd.DataFrame) -> tuple[pd.Series, int]:
    """pillars 在 T-039 v1a 之上加的一层保守规则（arena 不用）。为什么：v1a 取"两张表里任一对上的最早日期"，
    一行指标可能净利率对上原始利润表、资产负债率却只对上事后更正的资产负债表（混合行）；按 v1a 它在原始日可用，
    实测 2021-04-29 研究池有 4 只、2023-08-25 有 1 只是这种情况（restatement-check 的 fina_debt_to_assets_matches_only_later）。
    这里要求每张对得上的表各自已有对上的版本公布：可用日 = max(v1a 可用日, 各表对上的版本里最早的 f_ann_date)。"""
    f = fi[["ts_code", "end_date", "netprofit_margin", "debt_to_assets"]].reset_index(names="_i")
    out = fi["avail_date"].astype(str).copy()
    for name, a, b_, col in (("income", "n_income", "revenue", "netprofit_margin"),
                             ("balancesheet", "total_liab", "total_assets", "debt_to_assets")):
        s = pd.read_parquet(LAKE_PIT / f"{name}.parquet", columns=["ts_code", "end_date", "ann_date", "f_ann_date", a, b_])
        s["f_ann_date"] = s["f_ann_date"].where(s["f_ann_date"].notna(), s["ann_date"]).astype(str)
        s["v"] = 100 * s[a] / s[b_]
        m = f[["_i", "ts_code", "end_date", col]].merge(s[["ts_code", "end_date", "f_ann_date", "v"]], on=["ts_code", "end_date"])
        m = m[(m["v"] - m[col]).abs() < 0.01]
        first = m.groupby("_i")["f_ann_date"].min().reindex(fi.index)
        later = first.notna() & (first > out)
        out = out.where(~later, first)
    return out, int((out != fi["avail_date"].astype(str)).sum())


def _val(dset: ds.Dataset, col: str, v):
    """按日期列的物理类型构造过滤值（时间戳 / 整数 YYYYMMDD / 字符串 YYYYMMDD）。"""
    typ = str(dset.schema.field(col).type)
    v = pd.Timestamp(v)
    if typ.startswith(("timestamp", "date")):
        return v
    return int(v.strftime("%Y%m%d")) if typ.startswith("int") else v.strftime("%Y%m%d")


def read(path: Path, cols: list[str], date_col: str | None = None, lo=None, hi=None,
         tickers: list[str] | None = None, ticker_col: str = "ts_code") -> pd.DataFrame:
    dset = ds.dataset(str(path), format="parquet")
    e = None
    conds = []
    if date_col is not None and lo is not None:
        conds.append(ds.field(date_col) >= _val(dset, date_col, lo))
    if date_col is not None and hi is not None:
        conds.append(ds.field(date_col) <= _val(dset, date_col, hi))
    if tickers is not None:
        conds.append(ds.field(ticker_col).isin(pa.array(sorted(set(tickers)), pa.string())))
    for c in conds:
        e = c if e is None else e & c
    return dset.to_table(columns=list(dict.fromkeys(cols)), filter=e).to_pandas()


class Sources:
    """默认实现：数据湖最新快照 + v6 价格面板 + 公告分类缓存。所有方法的 hi 都是硬截止。"""

    def __init__(self, lake: Path = LAKE, ann_tag: str | None = None):
        self.lake = Path(lake)
        self.ann_tag = ann_tag
        self.used: dict[str, str] = {}
        self.fin_info: dict[str, dict] = {}

    def _use(self, key: str, p: Path | None) -> Path:
        if p is None:
            raise FileNotFoundError(key)
        self.used[key] = str(p)
        return p

    # ------------------------------------------------ 行情类（trade_date 当日收盘后可用）
    def prices(self, lo, hi, tickers) -> pd.DataFrame:
        p = self._use("price_panel", price_panel_path())
        df = read(p, ["ts_code", "trade_date", "open", "high", "low", "close", "pre_close", "vol", "amount", "adj_factor"],
                  "trade_date", lo, hi, tickers)
        df["trade_date"] = to_ts(df["trade_date"])
        return df

    def daily_basic(self, lo, hi, tickers, cols) -> pd.DataFrame:
        p = self._use("daily_basic", self.lake / "daily_basic.parquet")
        df = read(p, ["ts_code", "trade_date", *cols], "trade_date", lo, hi, tickers)
        df["trade_date"] = to_ts(df["trade_date"])
        return df

    def bar_table(self, api: str, cols: list[str], lo, hi, tickers) -> pd.DataFrame:
        """事件目录里按交易日的表（stk_limit / moneyflow / top_list / top_inst），取最新快照。"""
        p = self._use(api, latest(api, self.lake))
        df = read(p, ["ts_code", "trade_date", *cols], "trade_date", lo, hi, tickers)
        df["trade_date"] = to_ts(df["trade_date"])
        return df

    def margin(self, lo, hi, tickers) -> pd.DataFrame:
        p = self._use("margin", self.lake / "margin.parquet")
        df = read(p, ["ts_code", "trade_date", "rzye", "rzmre"], "trade_date", lo, hi, tickers)
        df["trade_date"] = to_ts(df["trade_date"])
        return df

    def index_close(self, lo, hi, codes) -> pd.DataFrame:
        out = []
        for f in ("index_daily.parquet", "index_daily_extra.parquet"):
            p = self.lake / f
            if p.exists():
                self._use(f, p)
                x = read(p, ["ts_code", "trade_date", "close"], "trade_date", lo, hi, codes)
                x["trade_date"] = to_ts(x["trade_date"])
                out.append(x)
        x = pd.concat(out, ignore_index=True).drop_duplicates(["ts_code", "trade_date"], keep="last")
        return x.pivot(index="trade_date", columns="ts_code", values="close").sort_index()

    # ------------------------------------------------ 财报（带版本的 lake_pit；hi 截止的是"可用日依据"）
    def fin(self, table: str, cols: list[str], tickers, hi) -> pd.DataFrame:
        """财报的全部版本。返回列：ts_code、ann_date（原始公告日）、end_date、ann（可用日依据，Timestamp）、end、
        _tie（同一期同一日多版本时的并列序，小者优先）和 cols；attrs["version_rule"] 指明同一期取哪个版本。
        为什么不用 lake/<表>：数据湖把更正后的数值挂在原始公告日下（Judge P1.1-P1.2 §3.4），会把事后更正提前用上。
        1. 三大报表（income / balancesheet / cashflow）：data/lake_pit/<表>，可用日依据 = f_ann_date（缺失用 ann_date）；
           同一期取 as_of 时可得的最新一版（f_ann_date 最大），并列按整行内容取第一行（T-039 PIT 规则 v1 的报表口径）；
        2. 财务指标（fina_indicator，Tushare 没有 f_ann_date）：quantmind.v2.pit_fundamentals（T-039 PIT 规则 v1a，与 arena 同一实现），
           可用日依据 = 与同期报表对账得到的 avail_date，再加一层更保守的规则（strict_fina_avail：净利率、资产负债率各自对上的
           报表版本都已公布才算可得；arena 不加这一层）；同一期按 (ann_date, 整行内容) 取第一行（与 arena 相同）；
        3. lake_pit 是 2026-10-22 一次性拉取的：公告日晚于它覆盖末日的新报告（每日增量会遇到）从 lake/<表> 补，
           这些是首次披露的版本，可用日依据 = ann_date；覆盖末日及以前的 lake 行一律不用。"""
        if table == "fina_indicator":
            return self._fina(cols, tickers, hi)
        return self._statement(table, cols, tickers, hi)

    def _statement(self, table: str, cols: list[str], tickers, hi) -> pd.DataFrame:
        from quantmind.v2.pit_fundamentals import t039
        b = t039()
        p = self._use(f"lake_pit/{table}", LAKE_PIT / f"{table}.parquet")
        names = ds.dataset(str(p), format="parquet").schema.names
        d = read(p, names, None, None, None, tickers)
        d["f_ann_date"] = d["f_ann_date"].where(d["f_ann_date"].notna(), d["ann_date"])
        cut = _max_str(p, "ann_date")
        d = d[d["f_ann_date"].astype(str) <= pd.Timestamp(hi).strftime("%Y%m%d")].reset_index(drop=True)
        d["_key"] = b.content_key(d, b._fields(d)) if len(d) else pd.Series(dtype=object)
        lp = self._use(table, self.lake / f"{table}.parquet")
        add = read(lp, ["ts_code", "ann_date", "end_date", *cols], "ann_date", None, hi, tickers)
        add = add[add["ann_date"].astype(str) > cut].copy()
        add["f_ann_date"] = add["ann_date"]
        add["_key"] = b.content_key(add, list(add.columns)) if len(add) else pd.Series(dtype=object)
        x = pd.concat([d[["ts_code", "ann_date", "f_ann_date", "end_date", "_key", *cols]],
                       add[["ts_code", "ann_date", "f_ann_date", "end_date", "_key", *cols]]], ignore_index=True)
        x["_tie"] = _rank_str(x["_key"])
        x["ann"] = to_ts(x["f_ann_date"])
        x["end"] = to_ts(x["end_date"])
        self.fin_info[table] = {"source": f"lake_pit/{table}（f_ann_date）", "pit_rows": int(len(d)),
                                "lake_rows_after_pit_cutoff": int(len(add)), "pit_cutoff_ann_date": cut}
        out = x.drop(columns=["_key", "f_ann_date"])
        out.attrs["version_rule"] = "latest"
        return out

    def _fina(self, cols: list[str], tickers, hi) -> pd.DataFrame:
        fi, info = _pit_fina(tuple(cols))
        self.used["lake_pit/fina_indicator"] = str(LAKE_PIT / "fina_indicator.parquet")
        self.used["lake_pit/income"] = str(LAKE_PIT / "income.parquet")
        self.used["lake_pit/balancesheet"] = str(LAKE_PIT / "balancesheet.parquet")
        tk = set(tickers)
        hs = pd.Timestamp(hi).strftime("%Y%m%d")
        x = fi[fi["ts_code"].isin(tk) & (fi["avail_date"].astype(str) <= hs)].copy()
        cut = _max_str(LAKE_PIT / "fina_indicator.parquet", "ann_date")
        lp = self._use("fina_indicator_full", self.lake / "fina_indicator_full.parquet")
        add = read(lp, ["ts_code", "ann_date", "end_date", *cols], "ann_date", None, hi, tickers)
        add = add[add["ann_date"].astype(str) > cut].copy()
        add["avail_date"] = add["ann_date"]
        add["_ord"] = len(fi) + pd.RangeIndex(len(add))
        x = pd.concat([x, add[x.columns]], ignore_index=True)
        x["_tie"] = x.pop("_ord").astype("int64")
        x["ann"] = to_ts(x.pop("avail_date"))
        x["end"] = to_ts(x["end_date"])
        self.fin_info["fina_indicator"] = info | {"lake_rows_after_pit_cutoff": int(len(add)), "pit_cutoff_ann_date": cut}
        x.attrs["version_rule"] = "first"
        return x

    # ------------------------------------------------ 事件表（最新快照；date_col <= hi）
    def events(self, api: str, cols: list[str], tickers, date_col: str = "ann_date", lo=None, hi=None) -> pd.DataFrame:
        p = self._use(api, latest(api, self.lake))
        return read(p, ["ts_code", date_col, *cols], date_col, lo, hi, tickers)

    def share_float_agg(self, tickers, float_lo, ann_hi) -> pd.DataFrame:
        """解禁：按 (股票, 解禁日, 公告日, 股份类型) 汇总股数（pyarrow 内聚合，原表 670 万行带股东名，不整表进 pandas）。"""
        p = self._use("share_float", latest("share_float", self.lake))
        dset = ds.dataset(str(p), format="parquet")
        e = ((ds.field("float_date") >= _val(dset, "float_date", float_lo)) & (ds.field("ann_date") <= _val(dset, "ann_date", ann_hi))
             & ds.field("ts_code").isin(pa.array(sorted(set(tickers)), pa.string())))
        t = dset.to_table(columns=["ts_code", "ann_date", "float_date", "share_type", "float_share"], filter=e)
        t = t.set_column(t.schema.get_field_index("share_type"), "share_type",
                         pc.fill_null(t.column("share_type").cast(pa.string()), ""))
        g = t.group_by(["ts_code", "float_date", "ann_date", "share_type"]).aggregate([("float_share", "sum")]).to_pandas()
        return g.rename(columns={"float_share_sum": "float_share"})

    def st_intervals(self) -> pd.DataFrame:
        self._use("namechange", latest("namechange", self.lake))
        self._use("namechange_full", latest("namechange_full", self.lake))
        return st_intervals(self.lake)

    def sw_members(self) -> pd.DataFrame:
        self._use("index_member_all", latest("index_member_all", self.lake))
        return sw_members(self.lake)

    # ------------------------------------------------ 巨潮公告分类缓存（按分区日 <= hi）
    def ann_dir(self) -> Path:
        base = common.ANN_BASE
        if self.ann_tag:
            return base / self.ann_tag.replace(":", "_")
        dirs = sorted(p for p in base.iterdir() if p.is_dir()) if base.exists() else []
        if not dirs:
            raise FileNotFoundError(f"no classified announcements under {base}; run scripts/v2/build_pillars.py ann")
        return dirs[-1]

    def ann_events(self, lo, hi, tickers) -> tuple[pd.DataFrame, dict]:
        """读分区日在 [lo, hi] 的已分类公告；同时返回缓存覆盖情况（哪些天有巨潮原始分区但缓存缺失）。"""
        lo_s, hi_s = pd.Timestamp(lo).strftime("%Y%m%d"), pd.Timestamp(hi).strftime("%Y%m%d")
        raw_days = {p.stem for p in CNINFO_PARTS.glob("2*.parquet") if lo_s <= p.stem <= hi_s}
        try:
            d = self.ann_dir()
        except FileNotFoundError as e:
            return pd.DataFrame(columns=["announcementId", "ticker", "title", "publish_ts_bj", "event_type", "types",
                                         "stage", "importance", "is_summary_or_meta"]), \
                {"tag": None, "error": str(e), "raw_days": raw_days, "cached_days": set()}
        self.used["ann_events"] = str(d)
        fs = [p for p in sorted(d.glob("2*.parquet")) if lo_s <= p.stem <= hi_s]
        have = {p.stem for p in fs}
        cov = {"tag": d.name, "raw_days": raw_days, "cached_days": have}
        cols = ["announcementId", "ticker", "title", "publish_ts_bj", "event_type", "types", "stage", "importance",
                "is_summary_or_meta"]
        if not fs:
            return pd.DataFrame(columns=cols), cov
        tk = set(tickers)
        out = []
        for f in fs:
            x = pd.read_parquet(f, columns=cols)
            out.append(x[x["ticker"].isin(tk)])
        df = pd.concat(out, ignore_index=True)
        return df.drop_duplicates("announcementId", keep="last").reset_index(drop=True), cov
