"""scripts/v2/lake_pit_diff.py — 两份 lake_pit 快照的差异：新快照比旧快照多了哪些版本（V2 U15）.

只读两份快照的合成表（<api>.parquet），按"版本"比较：
- 版本键：三张报表 = (ts_code, end_date, ann_date, f_ann_date, report_type, update_flag) + 字段取值；财务指标没有 f_ann_date，
  = (ts_code, end_date, ann_date, update_flag) + 字段取值（取值按绝对容差取整到 0.01 / 1e-4 后比，避免浮点表示差异）；
- 新快照里有、旧快照里没有的版本，分三类：
  1. new_period：这只股票这个报告期在旧快照里完全没有（10-22 之后才公告的新报告，例如三季报）；
  2. new_ann：报告期在旧快照里有，但这是一个新的公告日（又公告了一次：更正公告 / 补充披露）；
  3. restated_same_ann：同一 (代码, 报告期, 公告日) 下多出来的版本（新的 f_ann_date 或新取值）——追溯更正挂在原公告日下，
     正是历史 as_of 下的前视来源（U2 / U10）；
  2 + 3 是"更正版本"；受影响的组按 (代码, 报告期) 去重计数；
- 旧快照里有、新快照里没有的版本（Tushare 删掉或改写的行）单列 removed。
报表只看合并报表（report_type = 1，读取方只用这一类），也给全部 report_type 的数。
用法：python scripts/v2/lake_pit_diff.py --old data/lake_pit --new data/lake_pit_snapshots/20261101 --out diff.json
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

STMT = ("income", "balancesheet", "cashflow")
APIS = (*STMT, "fina_indicator")
KEYS = ("ts_code", "end_date", "ann_date", "f_ann_date", "report_type", "update_flag")
SKIP = {"comp_type", "end_type", "_row", "_fetched_at"}


def _norm(df: pd.DataFrame, api: str) -> pd.DataFrame:
    df = df.copy()
    for c in ("ts_code", "end_date", "ann_date", "f_ann_date", "report_type", "update_flag"):
        if c in df:
            df[c] = df[c].astype(object).where(df[c].notna(), None).map(lambda v: None if v is None else str(v))
    if api in STMT and "f_ann_date" in df:
        df["f_ann_date"] = df["f_ann_date"].where(df["f_ann_date"].notna(), df["ann_date"])
    vals = [c for c in df.columns if c not in KEYS and c not in SKIP]
    tol = 4 if api == "fina_indicator" else 2
    for c in vals:
        df[c] = pd.to_numeric(df[c], errors="coerce").round(tol)
    keys = [k for k in KEYS if k in df.columns]
    df["_vkey"] = pd.util.hash_pandas_object(df[keys + vals], index=False).astype("uint64")
    return df


def diff_table(old: pd.DataFrame, new: pd.DataFrame, api: str) -> dict:
    o, n = _norm(old, api), _norm(new, api)
    added = n[~n["_vkey"].isin(set(o["_vkey"]))]
    removed = o[~o["_vkey"].isin(set(n["_vkey"]))]
    periods = set(zip(o.ts_code, o.end_date, strict=True))
    anns = set(zip(o.ts_code, o.end_date, o.ann_date, strict=True))
    per = [(t, e) in periods for t, e in zip(added.ts_code, added.end_date, strict=True)]
    ann = [(t, e, a) in anns for t, e, a in zip(added.ts_code, added.end_date, added.ann_date, strict=True)]
    added = added.assign(_kind=["restated_same_ann" if a else ("new_ann" if p else "new_period") for p, a in zip(per, ann, strict=True)])
    corr = added[added["_kind"] != "new_period"]
    out = {"rows_old": int(len(o)), "rows_new": int(len(n)), "tickers_old": int(o.ts_code.nunique()), "tickers_new": int(n.ts_code.nunique()),
           "added_versions": int(len(added)), "removed_versions": int(len(removed)),
           "by_kind": {k: int(v) for k, v in added["_kind"].value_counts().items()},
           "correction_versions": int(len(corr)),
           "groups_affected_by_corrections": int(corr[["ts_code", "end_date"]].drop_duplicates().shape[0]),
           "groups_restated_same_ann": int(corr[corr["_kind"] == "restated_same_ann"][["ts_code", "end_date"]].drop_duplicates().shape[0]),
           "groups_new_period": int(added[added["_kind"] == "new_period"][["ts_code", "end_date"]].drop_duplicates().shape[0]),
           "groups_with_removed_versions": int(removed[["ts_code", "end_date"]].drop_duplicates().shape[0]),
           "max_ann_date_old": str(o.ann_date.max()), "max_ann_date_new": str(n.ann_date.max())}
    # 更正按生效日拆开（U15 Judge 跟进 3）：生效日（报表 f_ann_date，缺失用 ann_date；财务指标 ann_date）不晚于旧快照的截止日
    # = 挂在历史日期上、旧快照拉取时就该看到却没有的版本（接口回填 / 改写，改变历史时点）；晚于截止日 = 旧快照之后才公布的更正
    eff = "f_ann_date" if "f_ann_date" in n else "ann_date"
    cut = str(o[eff].dropna().astype(str).max()) if len(o) else ""
    late = corr[eff].astype(str) > cut
    out["old_cutoff_effective_date"] = cut
    for name, part in (("le", corr[~late]), ("gt", corr[late])):
        out[f"correction_versions_effective_{name}_old_cutoff"] = int(len(part))
        out[f"groups_corrections_effective_{name}_old_cutoff"] = int(part[["ts_code", "end_date"]].drop_duplicates().shape[0])
    if "f_ann_date" in n:
        out["max_f_ann_date_new"] = str(n.f_ann_date.max())
        out["corrections_effective_after_old_max_f_ann"] = int((corr["f_ann_date"].astype(str) > str(o.f_ann_date.max())).sum())
    ex = corr.sort_values(["ts_code", "end_date"]).head(10)
    out["examples"] = [{k: (None if pd.isna(v) else v) for k, v in r.items() if k in (*KEYS, "_kind")} for r in ex.to_dict("records")]
    return out


def diff(old_dir: Path, new_dir: Path) -> dict:
    res = {"old": str(old_dir), "new": str(new_dir), "tables": {}}
    for api in APIS:
        o, n = pd.read_parquet(old_dir / f"{api}.parquet"), pd.read_parquet(new_dir / f"{api}.parquet")
        r = {"all_report_types": diff_table(o, n, api)}
        if api in STMT and "report_type" in o:
            r["report_type_1"] = diff_table(o[o.report_type.astype(str) == "1"], n[n.report_type.astype(str) == "1"], api)
        res["tables"][api] = r
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--old", type=Path, required=True)
    ap.add_argument("--new", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    r = diff(a.old, a.new)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(r, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(json.dumps({t: {k: v for k, v in x.get("report_type_1", x["all_report_types"]).items() if k != "examples"}
                      for t, x in r["tables"].items()}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
