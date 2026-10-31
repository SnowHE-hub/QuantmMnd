"""quantmind.v2.assistant.versions — 证据版本化（U2；预登记 docs/v2/prereg/U2_versioning.md）.

只读排查发现（预登记第 0 节）：助手的证据包里会同时出现同一事实的旧值与新值——
同期财报的多个公告日版本、业绩快报与正式财报、预告与修正预告 / 快报 / 正式财报；
另外数据湖（lake/*.parquet，没有 f_ann_date）把同一公告日下的追溯更正版挂在原始 ann_date 下，as_of 早于更正生效日时是前视。

这里按 as_of 给每条财报类证据定"当时的现值"：
1. 生效期：利润表 / 资产负债表 / 现金流量表用 data/lake_pit 里同一 (代码, 报告期, ann_date) 的全部版本及其 f_ann_date，
   财务指标用 T-039 PIT 规则 v1a 的可用日（quantmind.v2.pit_fundamentals.t039().fina_avail，与四维、竞技场同一规则，本模块不改它）；
   显示 as_of 时已生效的最新一版（早于更正生效日时显示首发版）；数值换成那一版，证据编号不变。
2. 取代：同表同期多个公告日 → 最新生效的一版是现值；快报 → 同期正式利润表公告后被取代，同期多份快报取最新；
   预告 → 同期更晚的预告（修正）、快报或正式利润表公告后被取代。
3. 被取代的旧值默认不进上下文：工具结果只留现值；被取代的只列编号、公告日、superseded_by（不带数值）。
   include_superseded=true 时旧版也返回，每条带 _version.superseded_by。
每条保留的记录带 _version：ann_date（公告日）、effective_from（生效日）、source、supersedes（被它取代的旧版编号）。
局限：lake_pit 是 2026-10-22 的快照，之后才出现的追溯更正查不到（source = lake_only，生效日按公告日）。
"""
from __future__ import annotations

import copy
import math
import re
from pathlib import Path

import pandas as pd

LAKE = Path("/home/lenovo/projects/quantmind/data/lake")
LAKE_PIT = Path("/home/lenovo/projects/quantmind/data/lake_pit")
FROZEN_FINA = LAKE / "_backup_20261019" / "fina_indicator_full.parquet"
STMT = ("income", "balancesheet", "cashflow")
FIN = (*STMT, "fina_indicator_full")
PRELIM = ("express", "forecast")
_META = {"evidence_id", "end_date", "ann_date", "_units", "_display", "_version", "ts_code", "ticker", "type", "summary",
         "change_reason", "first_ann_date", "update_flag", "perf_summary"}
# 正文明确在说旧版本（评估用：不算"过时选择"）
OLD_LABEL = re.compile(r"快报|预告|预计|初步|修正前|更正前|原披露|首次披露|首发")


def _ymd(v) -> str | None:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    s = re.sub(r"[^\d]", "", str(v))[:8]
    return s if len(s) == 8 else None


def _cut(as_of: str) -> str:
    return _ymd(as_of) or ""


def table_of(eid: str) -> str | None:
    p = str(eid).split(":")
    return p[1] if len(p) > 3 and p[0] == "tushare" else None


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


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
        """as_of 时已公告的正式利润表：{报告期: 证据编号（最新公告日那一版）}（数据湖，按公告日）。"""
        k = ("rep", ticker)
        if k not in self._c:
            self._c[k] = self._read(self.lake / "income.parquet", ticker, ["ts_code", "end_date", "ann_date"])
        df = self._c[k]
        out: dict[str, str] = {}
        if len(df):
            for r in df[df["ann_date"] <= _cut(as_of)].sort_values("ann_date").itertuples():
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


class NoVersions(Versions):
    """没有版本数据（测试 / 合成数据源）：只按证据包内部的公告日分组取代。"""

    def __init__(self):
        super().__init__()

    def stmt(self, table, ticker):
        return pd.DataFrame()

    def fina(self, ticker):
        return pd.DataFrame()

    def reports(self, ticker, as_of):
        return {}

    def expresses(self, ticker, as_of):
        return {}


def _same(a, b) -> bool:
    if a is None or b is None or (isinstance(b, float) and math.isnan(b)):
        return a is None and (b is None or (isinstance(b, float) and math.isnan(b)))
    return abs(float(a) - float(b)) <= 1e-6 * max(1.0, abs(float(a)), abs(float(b)))


def as_of_view(rec: dict, table: str, ticker: str, as_of: str, vs: Versions) -> dict:
    """一条财报类记录在 as_of 时的样子：数值换成当时已生效的版本，带 _version。"""
    out = copy.deepcopy(rec)
    ann = _ymd(rec.get("ann_date")) or (rec["evidence_id"].split(":")[-1] if rec.get("evidence_id") else None)
    end = _ymd(rec.get("end_date"))
    ver = {"ann_date": ann, "effective_from": ann, "source": "single", "supersedes": []}
    if table in FIN:
        df = vs.stmt(table, ticker) if table in STMT else vs.fina(ticker)
        fields = [f for f, v in rec.items() if f not in _META and not f.startswith("_") and (v is None or _num(v))]
        cand = df[(df["end_date"] == end) & (df["ann_date"] == ann)] if len(df) else df
        if not len(cand):
            ver["source"] = "lake_only"
        else:
            # 去重：取值相同的版本只算一版（取最早生效的那一行）
            versions = []
            for _, r in cand.iterrows():
                vals = {f: (None if f not in r or pd.isna(r[f]) else float(r[f])) for f in fields}
                if not versions or any(not _same(vals[f], versions[-1][1][f]) for f in fields):
                    versions.append((r["eff"], vals))
            vis = [v for v in versions if v[0] and v[0] <= _cut(as_of)]
            if not vis:                          # 没有一版在 as_of 前生效：这条记录当时还看不到，不给数值
                ver.update(source="lake_pit", effective_from=None, withheld=True)
                out["_version"] = ver
                return out
            eff, vals = vis[-1]
            lake_vals = {f: rec.get(f) for f in fields}
            ver["source"] = "lake_pit"
            ver["effective_from"] = eff
            ver["supersedes"] = [f"{rec['evidence_id']}@{e}" for e, _ in vis[:-1]]
            if any(not _same(lake_vals[f], vals[f]) for f in fields if vals[f] is not None):
                for f in fields:
                    if vals[f] is not None:
                        out[f] = vals[f]
                out.pop("_display", None)
                ver["pit_corrected"] = True     # 数据湖这一行与 as_of 时生效的版本不同，已换成当时的版本（不写出别的版本的数）
    out["_version"] = ver
    return out


def resolve(records: list[tuple[str, dict]], ticker: str, as_of: str, vs: Versions) -> tuple[list[tuple[str, dict]], list[dict]]:
    """records：[(表名, 记录)]，只含财报类、快报、预告。返回 (现值记录, 被取代的记录（带 superseded_by 的完整记录）)。"""
    viewed = [(t, as_of_view(r, t, ticker, as_of, vs) if t in FIN else _plain(r)) for t, r in records]
    viewed = [(t, r) for t, r in viewed if not r["_version"].get("withheld")]
    sup: dict[str, tuple[str, str]] = {}          # 被取代的编号 → (取代它的编号, 原因)
    groups: dict[tuple[str, str], list[tuple[str, dict]]] = {}
    for t, r in viewed:
        groups.setdefault((t, _ymd(r.get("end_date")) or ""), []).append((t, r))
    cur_of: dict[tuple[str, str], str] = {}
    for key, rows in groups.items():
        rows = sorted(rows, key=lambda x: (x[1]["_version"]["effective_from"] or "", x[1]["_version"]["ann_date"] or ""))
        cur = rows[-1][1]["evidence_id"]
        cur_of[key] = cur
        for _, r in rows[:-1]:
            sup[r["evidence_id"]] = (cur, "同一报告期有更晚生效的版本")
    reps, exps = vs.reports(ticker, as_of), vs.expresses(ticker, as_of)
    for (t, end), cur in cur_of.items():
        if t == "express":
            inc = cur_of.get(("income", end)) or reps.get(end)
            if inc:
                sup[cur] = (inc, "同期正式利润表已公告")
        elif t == "forecast":
            inc = cur_of.get(("income", end)) or reps.get(end)
            exp = cur_of.get(("express", end)) or exps.get(end)
            if inc:
                sup[cur] = (inc, "同期正式利润表已公告")
            elif exp:
                sup[cur] = (exp, "同期业绩快报已公告")
    current, old = [], []
    for t, r in viewed:
        if r["evidence_id"] in sup:
            by, why = sup[r["evidence_id"]]
            r["_version"]["superseded_by"] = by
            r["_version"]["superseded_reason"] = why
            old.append((t, r))
        else:
            r["_version"]["supersedes"] = r["_version"]["supersedes"] + sorted(k for k, (b, _) in sup.items() if b == r["evidence_id"])
            current.append((t, r))
    return current, [r for _, r in old]


def _plain(r: dict) -> dict:
    out = copy.deepcopy(r)
    ann = _ymd(r.get("ann_date"))
    out["_version"] = {"ann_date": ann, "effective_from": ann, "source": "single", "supersedes": []}
    return out


def summary_of(old: list[dict]) -> list[dict]:
    """被取代的记录在上下文里的样子：只有编号、公告日、取代它的编号与原因，没有数值。"""
    return [{"evidence_id": r["evidence_id"], "ann_date": r["_version"]["ann_date"], "superseded_by": r["_version"]["superseded_by"],
             "reason": r["_version"]["superseded_reason"]} for r in old]


NOTE = ("同一事实有多个版本时只给 as_of 当时的现值（_version.effective_from 是生效日）；被更正 / 取代的旧版列在 superseded 里，不带数值。"
        "需要比较预告与实际、更正前后时，用 include_superseded=true 再取一次")


def version_financials(out: dict, ticker: str, as_of: str, vs: Versions, include_superseded: bool = False) -> dict:
    if not isinstance(out, dict) or "tables" not in out:
        return out
    recs = [(t, r) for t, rows in out["tables"].items() for r in rows if isinstance(r, dict) and r.get("evidence_id")]
    cur, old = resolve(recs, ticker, as_of, vs)
    res = dict(out)
    res["tables"] = {t: [r for t2, r in cur if t2 == t] + ([r for r in old if table_of(r["evidence_id"]) == t] if include_superseded else [])
                     for t in out["tables"]}
    if old:
        res["superseded"] = summary_of(old)
        res["versioning_note"] = NOTE
    return res


def version_forecasts(out: dict, ticker: str, as_of: str, vs: Versions, include_superseded: bool = False) -> dict:
    if not isinstance(out, dict):
        return out
    recs = [(api, r) for api in PRELIM for r in (out.get(api) if isinstance(out.get(api), list) else []) if r.get("evidence_id")]
    cur, old = resolve(recs, ticker, as_of, vs)
    res = dict(out)
    for api in PRELIM:
        if isinstance(out.get(api), list):
            res[api] = [r for t, r in cur if t == api] + ([r for r in old if table_of(r["evidence_id"]) == api] if include_superseded else [])
    if old:
        res["superseded"] = summary_of(old)
        res["versioning_note"] = NOTE
    return res


def version_pool(evidence: dict[str, dict], ticker: str, as_of: str, vs: Versions) -> tuple[dict[str, dict], dict[str, str]]:
    """证据池（evidence_id → 记录）的版本化视图：被取代的记录移出，财报类换成 as_of 时的版本。返回 (新池, {旧编号: 取代它的编号})。"""
    recs = [(t, r) for eid, r in evidence.items() if (t := table_of(eid)) in FIN + PRELIM]
    cur, old = resolve(recs, ticker, as_of, vs)
    pool = {eid: r for eid, r in evidence.items() if table_of(eid) not in FIN + PRELIM}
    pool.update({r["evidence_id"]: r for _, r in cur})
    return pool, {r["evidence_id"]: r["_version"]["superseded_by"] for r in old}
