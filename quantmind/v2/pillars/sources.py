"""quantmind.v2.pillars.sources — 四维特征的全部原始数据读取入口.

为什么单独一层：
1. 时点正确要能被测试证明：测试继承 Sources、往返回结果里注入"未来"记录，检查特征不变；
2. 每个读取都带硬截止 hi（按该来源的日期列 <= hi），上层再按逐条的可用日 avail <= as_of 过滤；
3. 只读需要的列、按日期与股票过滤（pyarrow 下推过滤），控制内存（WSL 共享 11G，见 agent_brief）；
4. 记录用到的每一个输入文件，写进产物清单（可复现）。
"""
from __future__ import annotations

from pathlib import Path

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

    # ------------------------------------------------ 财报（按 ann_date；hi 截止的是 ann_date）
    def fin(self, table: str, cols: list[str], tickers, hi) -> pd.DataFrame:
        p = self._use(table, self.lake / f"{table}.parquet")
        df = read(p, ["ts_code", "ann_date", "end_date", *cols], "ann_date", None, hi, tickers)
        df["ann"] = to_ts(df["ann_date"])
        df["end"] = to_ts(df["end_date"])
        return df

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
