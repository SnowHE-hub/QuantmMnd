"""quantmind.v2.pit_versions — 财报版本的认定（lake_pit 生效日），助手层与 Line A DataTools 共用的中立模块.

从 quantmind.v2.assistant.versions 挪出来（Judge P6.1-U10 §4 建议 1）：Line A harness（tools_data.DataTools.pit_versions）
原来要反向 import 助手模块；现在两边都从这里 import，助手的证据取代规则（快报 / 预告 / superseded 摘要）仍留在 assistant.versions。

- Versions：lake_pit（利润表 / 资产负债表 / 现金流量表，生效日 = f_ann_date，缺失用 ann_date）与财务指标（T-039 PIT 规则 v1a 的可用日，
  quantmind.v2.pit_fundamentals.t039().fina_avail，本模块不改它）的只读查询，按代码缓存；
- pit_versions：同一 (代码, 报告期, ann_date) 的全部行 → 版本列表（同日 update_flag 重复合并成一版，相邻取值相同的版本合并，空字段也是取值）；
- tol_of / _same：取值相同的绝对容差（金额 0.01 元，% 字段 1e-4 个百分点）；
- version_tag：被换成当时版本的记录带的 _version（两层形状一致）；WITHHELD_REASON：as_of 时没有已生效版本时给模型的说明。
"""
from __future__ import annotations

import math
import re
from pathlib import Path

import pandas as pd

LAKE = Path("/home/lenovo/projects/quantmind/data/lake")
LAKE_PIT = Path("/home/lenovo/projects/quantmind/data/lake_pit")
FROZEN_FINA = LAKE / "_backup_20261019" / "fina_indicator_full.parquet"
STMT = ("income", "balancesheet", "cashflow")
FIN = (*STMT, "fina_indicator_full")

WITHHELD_REASON = "版本库（lake_pit）里这一期只有 as_of 之后才生效的版本，as_of 当时公布的数值不可考，所以不给数值；不要用别的期次或记忆补这个数"


def _ymd(v) -> str | None:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    s = re.sub(r"[^\d]", "", str(v))[:8]
    return s if len(s) == 8 else None


def _cut(as_of: str) -> str:
    return _ymd(as_of) or ""


def _isnull(v) -> bool:
    return v is None or (isinstance(v, float) and math.isnan(v))


def tol_of(unit: str | None) -> float:
    """取值相同的绝对容差（Judge P6.1-U2 §5.5）：比率 / 同比（%）1e-4 个百分点，金额 0.01 元（万元同样按 0.01）。
    不用相对容差：大金额下 1e-6 相对容差有几百元，两版只差几百元时会被当成同一版（002245.SZ 2022 年报，差 346 元）。"""
    return 1e-4 if unit == "%" else 0.01


def _same(a, b, tol: float = 0.01) -> bool:
    if _isnull(a) or _isnull(b):
        return _isnull(a) and _isnull(b)
    return abs(float(a) - float(b)) <= tol


def _is_flag1(v) -> bool:
    return not _isnull(v) and str(v).strip() in ("1", "1.0")


def pit_versions(cand: pd.DataFrame, fields: list[str], tols: dict[str, float]) -> list[tuple[str | None, dict, list[dict]]]:
    """同一 (代码, 报告期, ann_date) 在 lake_pit 里的全部行 → 版本列表 [(生效日, 代表值, 这一版的全部行的值)]，按生效日升序。
    1. 同一生效日的多行（Tushare 同日 update_flag 0/1 重复，只差 free_cashflow 之类派生字段）合并成一版（B3）：
       代表行取 update_flag = 1 的，再按 _row 最大；这些行都算"这一版"，数据湖等于其中任何一行都不算前视。
    2. 相邻两版代表值完全相同（绝对容差）只算一版，生效日取较早的。
    字段为空也是取值：首发版为空、更正版有值是两版（B2）。"""
    groups: list[list] = []
    cand = cand.sort_values("eff", kind="mergesort", na_position="last")
    for _, r in cand.iterrows():
        eff = r["eff"] if isinstance(r["eff"], str) and r["eff"] else None
        vals = {f: (None if f not in r or _isnull(r[f]) else float(r[f])) for f in fields}
        flag = _is_flag1(r["update_flag"]) if "update_flag" in r else False
        row_no = r["_row"] if "_row" in r and not _isnull(r["_row"]) else -1
        if groups and groups[-1][0] == eff:
            groups[-1][1].append((flag, row_no, vals))
        else:
            groups.append([eff, [(flag, row_no, vals)]])
    out: list[tuple[str | None, dict, list[dict]]] = []
    for eff, rows in groups:
        rep = max(rows, key=lambda x: (x[0], x[1]))[2]
        allv = [v for _, _, v in rows]
        if out and all(_same(rep[f], out[-1][1][f], tols[f]) for f in fields):
            out[-1][2].extend(allv)
            continue
        out.append((eff, rep, allv))
    return out


def version_tag(evidence_id: str, ann_date: str | None, effective_from: str, earlier: list[str], corrected: bool) -> dict:
    """被版本化的记录带的 _version：ann_date、effective_from、source = lake_pit、supersedes（同一记录更早生效的版本，"编号@生效日"），
    数据湖这一行被换成当时版本时加 pit_corrected。助手层（assistant.versions.as_of_view）与 DataTools（pit_versions=True）形状相同。"""
    v = {"ann_date": ann_date, "effective_from": effective_from, "source": "lake_pit", "supersedes": [f"{evidence_id}@{e}" for e in earlier]}
    if corrected:
        v["pit_corrected"] = True
    return v


class Versions:
    """版本与跨表取代所需的只读查询（按代码缓存）。"""

    def __init__(self, lake: Path = LAKE, lake_pit: Path = LAKE_PIT, frozen_fina: Path = FROZEN_FINA):
        self.lake, self.lake_pit, self.frozen_fina = Path(lake), Path(lake_pit), Path(frozen_fina)
        self._c: dict = {}

    def _read(self, path: Path, ticker: str, columns: list[str] | None = None) -> pd.DataFrame:
        import pyarrow.dataset as ds
        if not path.exists():
            return pd.DataFrame()
        d = ds.dataset(str(path), format="parquet")
        cols = None if columns is None else [c for c in columns if c in d.schema.names]
        df = d.to_table(filter=ds.field("ts_code") == ticker, columns=cols).to_pandas()
        for c in ("end_date", "ann_date", "f_ann_date"):
            if c in df:
                df[c] = df[c].map(_ymd)
        return df

    def stmt(self, table: str, ticker: str) -> pd.DataFrame:
        """lake_pit 里这只股票这张表的全部版本（合并报表），f_ann_date 缺失用 ann_date。"""
        k = ("stmt", table, ticker)
        if k not in self._c:
            df = self._read(self.lake_pit / f"{table}.parquet", ticker)
            if len(df):
                if "report_type" in df:
                    df = df[df["report_type"].astype(str) == "1"]
                df = df[df["ann_date"].notna()].copy()
                df["eff"] = df["f_ann_date"].where(df["f_ann_date"].notna(), df["ann_date"])
                df = df.sort_values(["end_date", "ann_date", "eff", "_row"] if "_row" in df else ["end_date", "ann_date", "eff"],
                                    kind="mergesort")
            self._c[k] = df
        return self._c[k]

    def fina(self, ticker: str) -> pd.DataFrame:
        """财务指标的全部版本与可用日：与 pit_fundamentals() 同一取法（lake_pit + 冻结 lake 的补充行，fina_avail 对账），只取这一只股票。"""
        k = ("fina", ticker)
        if k not in self._c:
            fi = self._read(self.lake_pit / "fina_indicator.parquet", ticker)
            if not len(fi):
                self._c[k] = fi
                return fi
            lk = self._read(self.frozen_fina, ticker)
            if len(lk):
                lk = lk[lk["ann_date"].notna()]
                have = set(zip(fi.ts_code, fi.end_date, fi.ann_date, strict=True))
                add = lk[[x not in have for x in zip(lk.ts_code, lk.end_date, lk.ann_date, strict=True)]].copy()
                if len(add):
                    add["update_flag"], add["_row"], add["_fetched_at"] = None, -1, "lake_backup_20261019"
                    fi = pd.concat([fi, add[[c for c in fi.columns if c in add.columns]]], ignore_index=True)
            fi = fi[fi["ann_date"].notna()].reset_index(drop=True)
            from quantmind.v2.pit_fundamentals import t039
            inc = self.stmt("income", ticker)
            bs = self.stmt("balancesheet", ticker)
            if len(inc) and len(bs):
                i2 = inc.assign(f_ann_date=inc["eff"])[["ts_code", "end_date", "f_ann_date", "n_income", "revenue"]]
                b2 = bs.assign(f_ann_date=bs["eff"])[["ts_code", "end_date", "f_ann_date", "total_liab", "total_assets"]]
                fi["eff"] = t039().fina_avail(fi, i2, b2).map(_ymd)
            else:
                fi["eff"] = fi["ann_date"]
            fi = fi.sort_values(["end_date", "ann_date", "eff", "_row"], kind="mergesort")
            self._c[k] = fi
        return self._c[k]

    def reports(self, ticker: str, as_of: str) -> dict[str, str]:
        """as_of 时已公告、且当时有已生效版本的正式利润表：{报告期: 证据编号（最新公告日那一版）}（数据湖按公告日，lake_pit 按生效日）。
        lake_pit 里这一份只有 as_of 之后才生效的版本（withheld）时不算：否则快报 / 预告会被一份当时数值不可考的报表取代，
        模型两边的数都看不到（U2 第 2 轮评估 (b) 类 6 / 200 发现）。lake_pit 里没有这一份的，按数据湖公告日。"""
        k = ("rep", ticker)
        if k not in self._c:
            self._c[k] = self._read(self.lake / "income.parquet", ticker, ["ts_code", "end_date", "ann_date"])
        df = self._c[k]
        out: dict[str, str] = {}
        if len(df):
            cut = _cut(as_of)
            pit = self.stmt("income", ticker)
            for r in df[df["ann_date"] <= cut].sort_values("ann_date").itertuples():
                if len(pit):
                    c = pit[(pit["end_date"] == r.end_date) & (pit["ann_date"] == r.ann_date)]
                    if len(c) and not any(isinstance(e, str) and e <= cut for e in c["eff"]):
                        continue
                out[r.end_date] = f"tushare:income:{ticker}:{r.end_date}:{r.ann_date}"
        return out

    def expresses(self, ticker: str, as_of: str) -> dict[str, str]:
        k = ("exp", ticker)
        if k not in self._c:
            fs = sorted((self.lake / "events").glob("express_2*.parquet"))
            self._c[k] = self._read(fs[-1], ticker, ["ts_code", "end_date", "ann_date"]) if fs else pd.DataFrame()
        df = self._c[k]
        out: dict[str, str] = {}
        if len(df):
            for r in df[df["ann_date"] <= _cut(as_of)].sort_values("ann_date").itertuples():
                out[r.end_date] = f"tushare:express:{ticker}:{r.end_date}:{r.ann_date}"
        return out
