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
   include_superseded=true 时旧版也返回，每条带 _version.superseded_by；问题在问预告 / 快报 / 修正 / 兑现时默认 true（wants_superseded）。
每条保留的记录带 _version：ann_date（公告日）、effective_from（生效日）、source、supersedes（被它取代的旧版编号）。
U2 返工（Judge P6.1-U2）：同一生效日的多行（update_flag 0/1 重复）合并成一版（B3）；当时版本为空的字段置 None、不回落到数据湖值（B2）；
取值比较用绝对容差（tol_of）；as_of 时没有已生效版本的记录不给数值，但在结果的 withheld 里列出（不静默丢掉）。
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


def as_of_view(rec: dict, table: str, ticker: str, as_of: str, vs: Versions) -> dict:
    """一条财报类记录在 as_of 时的样子：数值换成当时已生效的版本，带 _version。
    数据湖这一行等于当时生效版本的任何一行（同日重复的任一行）时原样保留；否则全部字段换成当时版本的值——
    当时版本为空的字段置为 None（不回落到数据湖里的更正版 / 重算值，B2）。"""
    out = copy.deepcopy(rec)
    ann = _ymd(rec.get("ann_date")) or (rec["evidence_id"].split(":")[-1] if rec.get("evidence_id") else None)
    end = _ymd(rec.get("end_date"))
    ver = {"ann_date": ann, "effective_from": ann, "source": "single", "supersedes": []}
    if table in FIN:
        df = vs.stmt(table, ticker) if table in STMT else vs.fina(ticker)
        cand = df[(df["end_date"] == end) & (df["ann_date"] == ann)] if len(df) else df
        if not len(cand):
            ver["source"] = "lake_only"
        else:
            # 只比对 lake_pit 里有这一列的字段（没有这一列的字段无从版本化，保持原值）
            fields = [f for f, v in rec.items() if f not in _META and not f.startswith("_") and (v is None or _num(v)) and f in cand.columns]
            units = rec.get("_units") or {}
            tols = {f: tol_of(units.get(f)) for f in fields}
            versions = pit_versions(cand, fields, tols)
            vis = [v for v in versions if v[0] and v[0] <= _cut(as_of)]
            if not vis:                          # 没有一版在 as_of 前生效：当时的数值不可考，不给数值（结果里单列 withheld 告诉模型）
                ver.update(source="lake_pit", effective_from=None, withheld=True)
                out["_version"] = ver
                return out
            eff, rep, rows = vis[-1]
            ver["source"] = "lake_pit"
            ver["effective_from"] = eff
            ver["supersedes"] = [f"{rec['evidence_id']}@{e}" for e, _, _ in vis[:-1]]
            if not any(all(_same(rec.get(f), rv[f], tols[f]) for f in fields) for rv in rows):
                for f in fields:
                    out[f] = rep[f]
                out.pop("_display", None)
                ver["pit_corrected"] = True     # 数据湖这一行与 as_of 时生效的版本不同，已换成当时的版本（不写出别的版本的数）
    out["_version"] = ver
    return out


def resolve(records: list[tuple[str, dict]], ticker: str, as_of: str, vs: Versions,
            withheld: list[dict] | None = None) -> tuple[list[tuple[str, dict]], list[dict]]:
    """records：[(表名, 记录)]，只含财报类、快报、预告。返回 (现值记录, 被取代的记录（带 superseded_by 的完整记录）)。
    withheld：传入列表时，as_of 当时没有已生效版本、因而不给数值的记录追加到这里（调用方单列告诉模型，不静默丢掉）。"""
    viewed = [(t, as_of_view(r, t, ticker, as_of, vs) if t in FIN else _plain(r)) for t, r in records]
    if withheld is not None:
        withheld.extend(r for _, r in viewed if r["_version"].get("withheld"))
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
    """被取代的记录在上下文里的样子：只有编号、公告日、取代它的编号与原因，没有数值。
    编号放在 id 而不是 evidence_id：harness 按 evidence_id 收集证据池（先到先得），摘要占了这个编号的话，
    之后 include_superseded=true 取回的完整旧版进不了证据池，引用旧值的声明会被误删。"""
    return [{"id": r["evidence_id"], "ann_date": r["_version"]["ann_date"], "superseded_by": r["_version"]["superseded_by"],
             "reason": r["_version"]["superseded_reason"]} for r in old]


WITHHELD_REASON = "版本库（lake_pit）里这一期只有 as_of 之后才生效的版本，as_of 当时公布的数值不可考，所以不给数值；不要用别的期次或记忆补这个数"


def withheld_of(rows: list[dict]) -> list[dict]:
    """as_of 当时没有已生效版本的记录：告诉模型"这一期有公告记录、但当时的数值不可考"，不带数值、不写出未来的生效日。"""
    return [{"id": r["evidence_id"], "end_date": _ymd(r.get("end_date")), "ann_date": r["_version"]["ann_date"],
             "reason": WITHHELD_REASON} for r in rows]


NOTE = ("同一事实有多个版本时只给 as_of 当时的现值（_version.effective_from 是生效日）；被更正 / 取代的旧版列在 superseded 里，不带数值。"
        "需要比较预告与实际、更正前后时，用 include_superseded=true 再取一次")

# 问题在问预告 / 快报与实际的对比、修正 / 更正前后时，默认就带上被取代的旧版（每条仍带 superseded_by）；预登记第 2 轮 R2.1
SUPERSEDED_HINT = re.compile(r"预告|快报|修正|更正|兑现|预期差")


def wants_superseded(question: str) -> bool:
    return bool(SUPERSEDED_HINT.search(question or ""))


def version_financials(out: dict, ticker: str, as_of: str, vs: Versions, include_superseded: bool = False) -> dict:
    if not isinstance(out, dict) or "tables" not in out:
        return out
    recs = [(t, r) for t, rows in out["tables"].items() for r in rows if isinstance(r, dict) and r.get("evidence_id")]
    held: list[dict] = []
    cur, old = resolve(recs, ticker, as_of, vs, held)
    res = dict(out)
    res["tables"] = {t: [r for t2, r in cur if t2 == t] + ([r for r in old if table_of(r["evidence_id"]) == t] if include_superseded else [])
                     for t in out["tables"]}
    if old:
        res["superseded"] = summary_of(old)
        res["versioning_note"] = NOTE
    if held:
        res["withheld"] = withheld_of(held)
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
