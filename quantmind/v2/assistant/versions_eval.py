"""U2 离线评估：证据版本化（预登记 docs/v2/prereg/U2_versioning.md）.

用法：PYTHONPATH=. python -m quantmind.v2.assistant.versions_eval --part replay|exposure --out PATH
- replay：T-054 R 臂 holdout4–7 的真实模型输出（只读），基线证据池 vs 版本化证据池配对重放 compose，过时值选择率；
- exposure：数据湖（只读）里的多版本事实样本，用助手的取数路径比较版本化前后的过时值暴露、前视暴露、现值保留。
不调用任何模型 API，不读写个人目录。
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from quantmind.v2.assistant.answer import compose
from quantmind.v2.assistant.versions import (
    OLD_LABEL,
    Versions,
    table_of,
    tol_of,
    version_financials,
    version_forecasts,
    version_pool,
)

EVAL = Path("/home/lenovo/projects/quantmind/data/line_a_v2/eval")
LAKE = Path("/home/lenovo/projects/quantmind/data/lake")
LAKE_PIT = Path("/home/lenovo/projects/quantmind/data/lake_pit")
SETS = ["t054_R_holdout4", "t054_R_holdout5", "t054_R_holdout6", "t054_R_holdout7"]
SEED = 20261101


def _d(s: str) -> str:
    s = str(s)
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}"


def _same_val(a, b, unit: str | None = None) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return abs(float(a) - float(b)) <= tol_of(unit)


# ---------------------------------------------------------------------------- 2.1 配对重放
def replay(n_boot: int = 10000, max_chars_per_call: int = 60000, max_chars_per_ask: int = 200000) -> dict:
    vs = Versions()
    rows, cases, sizes = [], 0, []
    for d in SETS:
        for f in sorted((EVAL / d).glob("runs/*/*/A1_*.json")):
            x = json.loads(f.read_text(encoding="utf-8"))
            out = x.get("output") or {}
            if x.get("status") != "ok" or not out.get("claims"):
                continue
            cases += 1
            ev, t, as_of = x.get("evidence") or {}, x["ticker"], _d(x["as_of"])
            # 证据预算：这次运行的工具结果（按证据记录序列化的字数估算）
            per_tool = [len(json.dumps(s, ensure_ascii=False, default=str)) for s in x.get("steps") or [] if isinstance(s, dict)]
            sizes.append({"case": f"{d}/{f.parent.parent.name}/{f.parent.name}",
                          "evidence_chars": len(json.dumps(ev, ensure_ascii=False, default=str)), "max_step_chars": max(per_tool or [0])})
            new, sup = version_pool(ev, t, as_of, vs)
            corrected = {k for k, r in new.items() if (r.get("_version") or {}).get("pit_corrected")}
            group = set(sup) | set(sup.values()) | corrected | {k for k, r in new.items() if (r.get("_version") or {}).get("supersedes")}
            base = compose({"answer": "", "claims": out["claims"]}, ev)
            post = compose({"answer": "", "claims": out["claims"]}, new)
            kept0 = {c["local_id"] for c in base["claims"]}
            kept1 = {c["local_id"] for c in post["claims"]}
            for c in out["claims"]:
                if c["claim_type"] != "reported_fact" or c["local_id"] not in kept0:
                    continue
                ids = {r.get("evidence_id") for r in c.get("evidence") or []}
                if not ids & group:
                    continue
                labeled = bool(OLD_LABEL.search(c.get("text") or ""))
                old_ids = ids & set(sup)
                look = ids & corrected
                stale0 = bool(old_ids or look) and not labeled
                # 版本化之后：仍被保留、并且显示的仍是旧版 / 前视值（旧版不在池里、前视记录已换成当时的值，正常应为 0）
                stale1 = c["local_id"] in kept1 and bool(old_ids & set(new)) and not labeled
                # 字段级（事后加的细化口径，见结果文件）：所引字段的值在新旧版本之间确实不同才算
                fstale = False
                for r in c.get("evidence") or []:
                    e, fld = r.get("evidence_id"), r.get("field")
                    if not fld or e not in ev:
                        continue
                    if e in look and not _same_val(ev[e].get(fld), new[e].get(fld)):
                        fstale = True
                    if e in old_ids:
                        cur = new.get(sup[e]) or {}
                        cf = {"n_income": "n_income_attr_p"}.get(fld, fld) if table_of(e) == "express" else fld
                        if table_of(e) == "forecast" or not _same_val(ev[e].get(fld), cur.get(cf)):
                            fstale = True
                rows.append({"case": sizes[-1]["case"], "local_id": c["local_id"], "text": c["text"], "labeled_old": labeled,
                             "cites_superseded": sorted(old_ids), "cites_pit_corrected": sorted(look),
                             "stale_base": stale0, "stale_post": stale1, "stale_base_field": fstale and not labeled,
                             "kept_post": c["local_id"] in kept1})
    df = pd.DataFrame(rows)
    n = len(df)
    r0 = float(df["stale_base"].mean()) if n else float("nan")
    r1 = float(df["stale_post"].mean()) if n else float("nan")
    rng = np.random.default_rng(SEED)
    boots = []
    if n:
        by_case = dict(iter(df.groupby("case")))
        keys = list(by_case)
        for _ in range(n_boot):
            s = pd.concat([by_case[keys[i]] for i in rng.integers(0, len(keys), len(keys))])
            boots.append(float(s["stale_base"].mean() - s["stale_post"].mean()))
    lab = df[df["labeled_old"] & (df["cites_superseded"].map(len) > 0)] if n else df
    over = [s for s in sizes if s["max_step_chars"] > max_chars_per_call or s["evidence_chars"] > max_chars_per_ask]
    return {"cases": cases, "n_claims": n, "stale_rate_base": r0, "stale_rate_post": r1, "drop_pp": (r0 - r1) * 100 if n else None,
            "drop_ci95_pp": [float(np.percentile(boots, 2.5)) * 100, float(np.percentile(boots, 97.5)) * 100] if boots else None,
            "n_stale_base": int(df["stale_base"].sum()) if n else 0,
            "stale_rate_base_field_level": float(df["stale_base_field"].mean()) if n else None,
            "n_stale_base_field_level": int(df["stale_base_field"].sum()) if n else 0,
            "n_stale_base_superseded": int((df["stale_base"] & (df["cites_superseded"].map(len) > 0)).sum()) if n else 0,
            "n_stale_base_lookahead": int((df["stale_base"] & (df["cites_pit_corrected"].map(len) > 0)).sum()) if n else 0,
            "labeled_old_claims": int(len(lab)), "labeled_old_removed_post": int((~lab["kept_post"]).sum()) if len(lab) else 0,
            "budget": {"max_chars_per_call": max_chars_per_call, "max_chars_per_ask": max_chars_per_ask, "cases_over": len(over),
                       "max_evidence_chars": max((s["evidence_chars"] for s in sizes), default=0),
                       "max_step_chars": max((s["max_step_chars"] for s in sizes), default=0)},
            "rows": rows}


# ---------------------------------------------------------------------------- 2.2 暴露率
def _has_values(out, eid: str, fields: list[str], vals: dict, units: dict | None = None) -> bool:
    """结果里有没有编号为 eid、且字段取值等于 vals 的记录。
    取值相同用绝对容差（tol_of：% 字段 1e-4 个百分点，金额 0.01 元；单位取 units，没给就用记录自己的 _units）。
    第 1 轮用的是 1e-6 相对容差，002245.SZ 两版只差 346 元被误判为"同一个值"（Judge P6.1-U2 §3.1）。"""
    hit = False

    def tol(o, f):
        return tol_of((units or {}).get(f) or (o.get("_units") or {}).get(f))

    def walk(o):
        nonlocal hit
        if isinstance(o, dict):
            if "superseded_by" in o and "_version" not in o:     # superseded 摘要（只有编号、公告日，没有数值）不算记录
                return
            if o.get("evidence_id") == eid and all(f in o and o[f] is not None and abs(float(o[f]) - float(vals[f])) <= tol(o, f)
                                                   for f in fields):
                hit = True
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(out)
    return hit


def _samples(rng: random.Random) -> list[dict]:
    from quantmind.line_a.harness.tools_data import FIN_FIELDS, _latest
    out = []
    # (a) 同表同期多公告日且取值不同：全部
    for table, fields in FIN_FIELDS.items():
        df = pq.read_table(LAKE / f"{table}.parquet", columns=["ts_code", "end_date", "ann_date", *fields]).to_pandas()
        df["ann_date"], df["end_date"] = df["ann_date"].astype(str), df["end_date"].astype(str)
        df = df[df["ann_date"] != "None"]
        for (t, e), g in df.groupby(["ts_code", "end_date"]):
            if g["ann_date"].nunique() < 2:
                continue
            g = g.sort_values("ann_date")
            old, new = g.iloc[-2], g.iloc[-1]
            ch = [f for f in fields if pd.notna(old[f]) and pd.notna(new[f]) and abs(old[f] - new[f]) > 1e-6 * max(1, abs(new[f]))]
            if ch:
                out.append({"kind": "multi_ann", "table": table, "ticker": t, "end": e, "as_of": _d(new["ann_date"]),
                            "old_id": f"tushare:{table}:{t}:{e}:{old['ann_date']}", "new_id": f"tushare:{table}:{t}:{e}:{new['ann_date']}",
                            "fields": ch[:2], "old_vals": {f: float(old[f]) for f in ch[:2]}, "new_vals": {f: float(new[f]) for f in ch[:2]}})
    # (b) 快报 vs 同期利润表（相差 > 0.5%）：抽 200
    inc = pq.read_table(LAKE / "income.parquet", columns=["ts_code", "end_date", "ann_date", "n_income_attr_p"]).to_pandas()
    exp = pq.read_table(_latest(LAKE, "express"), columns=["ts_code", "end_date", "ann_date", "n_income"]).to_pandas()
    for d in (inc, exp):
        d["end_date"], d["ann_date"] = d["end_date"].astype(str), d["ann_date"].astype(str)
    m = exp.merge(inc.sort_values("ann_date").groupby(["ts_code", "end_date"]).tail(1), on=["ts_code", "end_date"], suffixes=("_e", "_i"))
    m = m[(m.ann_date_e < m.ann_date_i) & ((m.n_income - m.n_income_attr_p).abs() > 0.005 * m.n_income_attr_p.abs())]
    for r in m.sample(n=min(200, len(m)), random_state=rng.randrange(2**31)).itertuples():
        out.append({"kind": "express_vs_report", "table": "express", "ticker": r.ts_code, "end": r.end_date, "as_of": _d(r.ann_date_i),
                    "old_id": f"tushare:express:{r.ts_code}:{r.end_date}:{r.ann_date_e}", "fields": ["n_income"],
                    "old_vals": {"n_income": float(r.n_income)},
                    "new_id": f"tushare:income:{r.ts_code}:{r.end_date}:{r.ann_date_i}", "new_fields": ["n_income_attr_p"],
                    "new_vals": {"n_income_attr_p": float(r.n_income_attr_p)}})
    # (c) 同期多次预告且数值或类型不同：抽 200（取最后两次）
    fc = pq.read_table(_latest(LAKE, "forecast"), columns=["ts_code", "end_date", "ann_date", "type", "net_profit_min", "net_profit_max"]).to_pandas()
    fc["end_date"], fc["ann_date"] = fc["end_date"].astype(str), fc["ann_date"].astype(str)
    cand = []
    for (t, e), g in fc.groupby(["ts_code", "end_date"]):
        if g["ann_date"].nunique() < 2:
            continue
        g = g.sort_values("ann_date")
        old, new = g.iloc[-2], g.iloc[-1]
        if old["ann_date"] != new["ann_date"] and (old["type"] != new["type"] or not np.isclose(old["net_profit_min"], new["net_profit_min"],
                                                                                               equal_nan=True)):
            cand.append((t, e, old, new))
    for t, e, old, new in rng.sample(cand, min(200, len(cand))):
        f = [x for x in ("net_profit_min",) if pd.notna(old[x])]
        out.append({"kind": "forecast_revision", "table": "forecast", "ticker": t, "end": e, "as_of": _d(new["ann_date"]),
                    "old_id": f"tushare:forecast:{t}:{e}:{old['ann_date']}", "fields": f, "old_vals": {x: float(old[x]) for x in f},
                    "new_id": f"tushare:forecast:{t}:{e}:{new['ann_date']}", "new_fields": [], "new_vals": {}})
    # (d) 同一公告日下的追溯更正，数据湖是更正版：抽 200，as_of = 首发日（更正生效之前）
    cand = []
    for table, f in (("income", "n_income_attr_p"), ("balancesheet", "total_assets"), ("cashflow", "n_cashflow_act")):
        pit = pq.read_table(LAKE_PIT / f"{table}.parquet", columns=["ts_code", "end_date", "ann_date", "f_ann_date", "report_type", f]).to_pandas()
        pit = pit[pit["report_type"].astype(str) == "1"]
        lake = pq.read_table(LAKE / f"{table}.parquet", columns=["ts_code", "end_date", "ann_date", f]).to_pandas()
        for d in (pit, lake):
            d["end_date"], d["ann_date"] = d["end_date"].astype(str), d["ann_date"].astype(str)
        pit["f_ann_date"] = pit["f_ann_date"].astype(str).where(pit["f_ann_date"].notna(), pit["ann_date"])
        mm = pit.merge(lake, on=["ts_code", "end_date", "ann_date"], suffixes=("", "_lake"))
        for (t, e, a), g in mm.groupby(["ts_code", "end_date", "ann_date"]):
            g = g.sort_values("f_ann_date")
            first, lake_v = g.iloc[0], float(g.iloc[0][f + "_lake"])
            later = g[(g["f_ann_date"] > first["f_ann_date"]) & ((g[f] - lake_v).abs() <= 0.01)]
            if abs(first[f] - lake_v) > 0.01 and len(later) and first["f_ann_date"] == a:
                cand.append({"kind": "restatement_lookahead", "table": table, "ticker": t, "end": e, "as_of": _d(a),
                             "old_id": f"tushare:{table}:{t}:{e}:{a}", "fields": [f], "old_vals": {f: lake_v},       # "旧"在这里是前视值
                             "new_id": f"tushare:{table}:{t}:{e}:{a}", "new_fields": [f], "new_vals": {f: float(first[f])}})
    out += rng.sample(cand, min(200, len(cand)))
    return out


def exposure() -> dict:
    from quantmind.line_a.harness.tools_data import DataTools
    rng = random.Random(SEED)
    samples = _samples(rng)
    res = []
    for s in samples:
        dt = DataTools(lake=LAKE, as_of=s["as_of"].replace("-", ""))
        vs = Versions()
        fin_raw = dt.financial_snapshot(s["ticker"], periods=8)
        fc_raw = dt.forecasts_and_express(s["ticker"])
        fin_v = version_financials(fin_raw, s["ticker"], s["as_of"], vs)
        fc_v = version_forecasts(fc_raw, s["ticker"], s["as_of"], vs)
        raw, ver = [fin_raw, fc_raw], [fin_v, fc_v]
        nf = s.get("new_fields", s["fields"])
        row = {k: s[k] for k in ("kind", "table", "ticker", "end", "as_of", "old_id", "new_id")}
        row["stale_base"] = _has_values(raw, s["old_id"], s["fields"], s["old_vals"])
        row["stale_post"] = _has_values(ver, s["old_id"], s["fields"], s["old_vals"])
        if s["kind"] == "forecast_revision":
            sup_by = next((x.get("superseded_by") for o in ver for x in o.get("superseded", []) if x["id"] == s["new_id"]), None)
            row["current_post"] = _has_values(ver, s["new_id"], [], {}) or bool(sup_by and _has_values(ver, sup_by, [], {}))
        else:
            row["current_post"] = _has_values(ver, s["new_id"], nf, s["new_vals"]) if nf else _has_values(ver, s["new_id"], [], {})
            if not row["current_post"]:
                # 现值记录在，但数值被换成了 as_of 时生效的版本（数据湖这一行本身是之后的更正版）：算保留，单独计数
                rec = next((x for o in ver for t in (o.get("tables") or {}).values() for x in t if x.get("evidence_id") == s["new_id"]), None)
                row["current_post_pit_corrected"] = bool(rec and (rec.get("_version") or {}).get("pit_corrected"))
                row["current_post"] = row["current_post_pit_corrected"]
        # 现值保留率的分母（事后细化，见结果文件）：原始工具结果里本来就有这条现值记录（取数窗口 periods=8 之外的不算），
        # 并且 as_of 时有已生效的版本（lake_pit 只有更晚的版本时，这一期 as_of 的数在数据里不存在，版本化后不给数值 = withheld）
        row["current_in_raw"] = _has_values(raw, s["new_id"], [], {})
        sup_ids = {x["id"] for o in ver for x in o.get("superseded", [])}
        row["withheld"] = bool(row["current_in_raw"] and not _has_values(ver, s["new_id"], [], {}) and s["new_id"] not in sup_ids
                               and s["kind"] != "forecast_revision")
        res.append(row)
    df = pd.DataFrame(res)
    elig = df[df["current_in_raw"] & ~df["withheld"]]
    summ = {}
    for k, g in df.groupby("kind"):
        e = g[g["current_in_raw"] & ~g["withheld"]]
        summ[k] = {"n": int(len(g)), "exposed_base": float(g["stale_base"].mean()), "exposed_post": float(g["stale_post"].mean()),
                   "current_retained_post_all": float(g["current_post"].mean()), "n_current_in_raw": int(g["current_in_raw"].sum()),
                   "n_withheld": int(g["withheld"].sum()), "current_retained_post": float(e["current_post"].mean()) if len(e) else None}
    stale = df[df["kind"] != "restatement_lookahead"]
    look = df[df["kind"] == "restatement_lookahead"]
    return {"n": int(len(df)), "by_kind": summ,
            "stale_exposure_base": float(stale["stale_base"].mean()), "stale_exposure_post": float(stale["stale_post"].mean()),
            "lookahead_exposure_base": float(look["stale_base"].mean()) if len(look) else None,
            "lookahead_exposure_post": float(look["stale_post"].mean()) if len(look) else None,
            "current_retained_post_all": float(df["current_post"].mean()),
            "current_retained_post": float(elig["current_post"].mean()) if len(elig) else None,
            "n_withheld": int(df["withheld"].sum()), "rows": res}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--part", choices=["replay", "exposure"], required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    r = replay() if a.part == "replay" else exposure()
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(r, ensure_ascii=False, indent=1, default=str) + "\n", encoding="utf-8")
    sys.stdout.write(json.dumps({k: v for k, v in r.items() if k != "rows"}, ensure_ascii=False, indent=1, default=str) + "\n")


if __name__ == "__main__":
    main()
