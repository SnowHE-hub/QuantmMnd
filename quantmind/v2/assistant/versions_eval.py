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


# ============================================================================ 第 2 轮（预登记 U2_versioning.md 第 2 轮，提交 eaaa8d4）
SEED2 = 20261102
R160_SETS = SETS
DS_DIRS = ["a1_v1_20261021", "a1_v1prompt_heldout_20261021", "a1_v2_dev_20261021", "a1_v2_heldout_20261021", "t051_B_holdout2",
           "t051_V31_holdout3", "t051_V_holdout2", "t051_V_holdout3", "x7_loop_heldout_20261023", "x8_single_heldout_20261023"]
QWEN_DIRS = ["t051_L31_holdout3", "t051_L_holdout2", "x7_local_v11_heldout_20261023", "x7_local_v12_heldout_20261023",
             "x7b_local_single_heldout_20261023"]
R1_EXPOSURE = Path(__file__).resolve().parents[3] / "docs/v2/prereg/U2_versioning_results_exposure.json"


def _runs(dirs: list[str]) -> list[tuple[str, Path, dict]]:
    """[(目录, 文件, 运行)]：status = ok 且有声明的 A1 运行。"""
    out = []
    for d in dirs:
        for f in sorted((EVAL / d).glob("runs/*/*/A1_*.json")):
            x = json.loads(f.read_text(encoding="utf-8"))
            if x.get("status") == "ok" and (x.get("output") or {}).get("claims"):
                out.append((d, f, x))
    return out


def samples_r2() -> dict[str, list[tuple[str, Path, dict]]]:
    """R2.2：R160 案例键排除；P = DeepSeek 每键一次（目录名字典序第一个）；S = DeepSeek 全部；Q = 本地 qwen。"""
    r160 = set()
    for d in R160_SETS:
        for f in (EVAL / d).glob("runs/*/*/A1_*.json"):
            r160.add((f.parent.name, f.parent.parent.name))           # (ticker, as_of)：案例目录 runs/<as_of>/<ticker>
    key = lambda f: (f.parent.name, f.parent.parent.name)            # noqa: E731
    S = [r for r in _runs(DS_DIRS) if key(r[1]) not in r160]
    P, seen = [], set()
    for r in sorted(S, key=lambda r: (r[0], str(r[1]))):
        if key(r[1]) not in seen:
            seen.add(key(r[1]))
            P.append(r)
    Q = [r for r in _runs(QWEN_DIRS) if key(r[1]) not in r160]
    return {"P": P, "S": S, "Q": Q}


def _pit_cand(vs: Versions, table: str, ticker: str, rec: dict) -> pd.DataFrame:
    from quantmind.v2.assistant.versions import FIN, STMT, _ymd
    if table not in FIN:
        return pd.DataFrame()
    df = vs.stmt(table, ticker) if table in STMT else vs.fina(ticker)
    if not len(df):
        return df
    ann = _ymd(rec.get("ann_date")) or str(rec.get("evidence_id", "")).split(":")[-1]
    return df[(df["end_date"] == _ymd(rec.get("end_date"))) & (df["ann_date"] == ann)]


def _rep(rows: pd.DataFrame):
    from quantmind.v2.assistant.versions import _is_flag1
    k = [(_is_flag1(r.get("update_flag")), r.get("_row") if pd.notna(r.get("_row", np.nan)) else -1, i) for i, r in rows.iterrows()]
    return rows.loc[max(k)[2]]


def _val(x):
    return None if x is None or (isinstance(x, float) and np.isnan(x)) else float(x)


def classify_field(cand: pd.DataFrame, f: str, v, as_of: str, unit: str | None) -> dict:
    """一条所引 (记录, 字段) 的版本类别（R2.3）：m2 前视 / m3 同日重复 / m4 lake 比 lake_pit 新 / m5 withheld / other。"""
    out = {"m2": False, "m3": False, "m4": False, "m5": False, "other": False}
    if not len(cand) or f not in cand.columns or v is None or not isinstance(v, (int, float)):
        return out
    cut = as_of.replace("-", "")
    eff = cand["eff"].where(cand["eff"].map(lambda e: isinstance(e, str) and bool(e)), None)
    vis = eff[eff.map(lambda e: e is not None and e <= cut)]
    if not len(vis):
        out["m5"] = True
        return out
    rows = cand[eff == vis.max()]
    later = cand[eff.map(lambda e: e is not None and e > cut)]
    tol = tol_of(unit)
    same = lambda a, b: (a is None and b is None) or (a is not None and b is not None and abs(a - b) <= tol)   # noqa: E731
    vv = float(v)
    eff_vals = [_val(x) for x in rows[f]]
    differs = not any(same(vv, x) for x in eff_vals)
    if differs and len(later):
        out["m2"] = True
    elif not differs:
        out["m3"] = not same(vv, _val(_rep(rows)[f]))
    elif not any(same(vv, _val(x)) for x in cand[f]):
        out["m4"] = True
    else:
        out["other"] = True
    return out


def _related(e: str, rec: dict, cand: pd.DataFrame, sup: dict, sup_by: set, new: dict, withheld: set) -> bool:
    if e in sup or e in sup_by or e in withheld or ((new.get(e) or {}).get("_version") or {}).get("pit_corrected"):
        return True
    if not len(cand):
        return False
    from quantmind.v2.assistant.versions import _META, _num, pit_versions
    fields = [f for f, v in rec.items() if f not in _META and not f.startswith("_") and (v is None or _num(v)) and f in cand.columns]
    units = rec.get("_units") or {}
    vers = pit_versions(cand, fields, {f: tol_of(units.get(f)) for f in fields})
    if len(vers) >= 2:
        return True
    return any(len({tuple(sorted(r.items(), key=lambda kv: kv[0])) for r in rows}) > 1 for _, _, rows in vers)


def _replay_one(x: dict, case: str, vs: Versions) -> tuple[list[dict], dict]:
    ev, t, as_of = x.get("evidence") or {}, x["ticker"], _d(x["as_of"])
    claims = x["output"]["claims"]
    new, sup = version_pool(ev, t, as_of, vs)
    sup_by = set(sup.values())
    fin_ids = {e for e in ev if table_of(e) in ("income", "balancesheet", "cashflow", "fina_indicator_full")}
    withheld = fin_ids - set(new) - set(sup)
    base = compose({"answer": "", "claims": claims}, ev)
    post = compose({"answer": "", "claims": claims}, new)
    kept0 = {c["local_id"] for c in base["claims"]}
    kept1 = {c["local_id"] for c in post["claims"]}
    cands: dict[str, pd.DataFrame] = {}
    rows = []
    for c in claims:
        if c.get("claim_type") != "reported_fact" or c["local_id"] not in kept0:
            continue
        cites = [(r.get("evidence_id"), r.get("field")) for r in c.get("evidence") or [] if r.get("evidence_id") in ev]
        rel = False
        flags = {"m2": False, "m3": False, "m4": False, "m5": False, "other": False}
        m2_post = False
        m1_field = False
        for e, f in cites:
            if e not in cands:
                cands[e] = _pit_cand(vs, table_of(e) or "", t, ev[e])
            rel |= _related(e, ev[e], cands[e], sup, sup_by, new, withheld)
            if f:
                unit = (ev[e].get("_units") or {}).get(f)
                k = classify_field(cands[e], f, ev[e].get(f), as_of, unit)
                for kk in flags:
                    flags[kk] |= k[kk]
                if k["m2"] and c["local_id"] in kept1 and e in new:
                    # 版本化后仍保留、且池里这条记录该字段仍不等于当时生效版本
                    k2 = classify_field(cands[e], f, new[e].get(f), as_of, unit) if new[e].get(f) is not None else {"m2": False}
                    m2_post |= k2["m2"]
                if e in sup:
                    cur = new.get(sup[e]) or {}
                    cf = {"n_income": "n_income_attr_p"}.get(f, f) if table_of(e) == "express" else f
                    if table_of(e) == "forecast" or not _same_val(ev[e].get(f), cur.get(cf), unit):
                        m1_field = True
        labeled = bool(OLD_LABEL.search(c.get("text") or ""))
        old_ids = {e for e, _ in cites} & set(sup)
        rows.append({"case": case, "local_id": c["local_id"], "text": c.get("text"), "related": rel, "labeled_old": labeled,
                     "cites_superseded": sorted(old_ids), "cites_withheld": sorted({e for e, _ in cites} & withheld),
                     "m1_base": bool(old_ids) and not labeled,
                     "m1_post": c["local_id"] in kept1 and bool(old_ids & set(new)) and not labeled,
                     "m1_base_field": m1_field and not labeled,
                     "m2_base": flags["m2"], "m2_post": m2_post, "m3": flags["m3"], "m4": flags["m4"], "m5": flags["m5"],
                     "other": flags["other"], "kept_post": c["local_id"] in kept1})
    info = {"n_fin_records": len(fin_ids), "n_withheld_records": len(withheld)}
    return rows, info


def _rate_ci(df: pd.DataFrame, b: str, p: str, rng, n_boot: int) -> dict:
    n = len(df)
    nb, np_ = int(df[b].sum()), int(df[p].sum())
    res = {"n": n, "base_events": nb, "post_events": np_, "base_rate": nb / n if n else None, "post_rate": np_ / n if n else None,
           "rel_drop": (nb - np_) / nb if nb else None}
    if n and n_boot:
        groups = [g for _, g in df.groupby("case")]
        rd, pr = [], []
        for _ in range(n_boot):
            s = pd.concat([groups[i] for i in rng.integers(0, len(groups), len(groups))])
            sb, sp = s[b].sum(), s[p].sum()
            pr.append(sp / len(s))
            if sb:
                rd.append((sb - sp) / sb)
        res["post_rate_ci95"] = [float(np.percentile(pr, 2.5)), float(np.percentile(pr, 97.5))]
        res["rel_drop_ci95"] = [float(np.percentile(rd, 2.5)), float(np.percentile(rd, 97.5))] if rd else None
    return res


def _verdict(m: dict) -> str:
    if m["base_events"] < 10:
        return "样本不足，不下结论（基线事件数 < 10，只做描述）"
    ok = m["rel_drop"] is not None and m["rel_drop"] >= 0.90 and m["post_rate"] <= 0.005
    return "合格（检测到：相对下降 ≥ 90% 且残留 ≤ 0.5%）" if ok else "不合格（未检测到）"


def replay2(n_boot: int = 10000, sets: dict | None = None) -> dict:
    """sets：冒烟用（第 1 轮已用过的 R160 跑一遍流程，不碰新样本）；None = 预登记的 P / S / Q。"""
    sets = samples_r2() if sets is None else sets
    res: dict = {"samples": {k: {"runs": len(v), "case_keys": len({(f.parent.name, f.parent.parent.name) for _, f, _ in v}),
                                 "dirs": {str(a): int(b) for a, b in pd.Series([d for d, _, _ in v]).value_counts().items()} if v else {}}
                             for k, v in sets.items()}}
    vs = Versions()
    for name, runs in sets.items():
        allrows, n_fin, n_wh = [], 0, 0
        for d, f, x in runs:
            # 聚类单位 = 案例键（S 里同一键的多次运行属于同一簇）
            rows, info = _replay_one(x, f"{f.parent.parent.name}/{f.parent.name}", vs)
            for r in rows:
                r["run"] = f"{d}/{f.parent.parent.name}/{f.parent.name}"
            allrows += rows
            n_fin += info["n_fin_records"]
            n_wh += info["n_withheld_records"]
        df = pd.DataFrame(allrows)
        rng = np.random.default_rng(SEED2)
        rel = df[df["related"]].copy() if len(df) else df
        if len(rel):
            rel["m0_base"] = rel["m1_base"] | rel["m2_base"]
            rel["m0_post"] = rel["m1_post"] | rel["m2_post"]
        out = {"n_claims_kept_base": int(len(df)), "n_related": int(len(rel))}
        for m in ("m0", "m1", "m2"):
            out[m] = _rate_ci(rel, f"{m}_base", f"{m}_post", rng, n_boot if name == "P" else 0) if len(rel) else None
            if name == "P" and out[m]:
                out[m]["verdict"] = _verdict(out[m])
        if len(rel):
            out["m1_base_field_level"] = int(rel["m1_base_field"].sum())
            for k in ("m3", "m4", "m5", "other"):
                out[f"n_{k}"] = int(rel[k].sum())
        unrel = df[~df["related"]] if len(df) else df
        out["current_retention_unrelated"] = float(unrel["kept_post"].mean()) if len(unrel) else None
        out["n_unrelated"] = int(len(unrel))
        out["C1_withheld_share_fin_records"] = n_wh / n_fin if n_fin else None
        out["C1_n_withheld_records"], out["C1_n_fin_records"] = n_wh, n_fin
        out["C1_claims_citing_withheld_removed"] = int((df["cites_withheld"].map(len).gt(0) & ~df["kept_post"]).sum()) if len(df) else 0
        lab = df[df["labeled_old"] & df["cites_superseded"].map(len).gt(0)] if len(df) else df
        out["C2_labeled_old_claims"] = int(len(lab))
        out["C2_labeled_old_removed"] = int((~lab["kept_post"]).sum()) if len(lab) else 0
        out["C3_removed_share_all_kept"] = float((~df["kept_post"]).mean()) if len(df) else None
        out["rows"] = allrows
        res[name] = out
    return res


def _old_versions_module():
    """第 1 轮代码（ab81865 的 versions.py），只用于 (f) 的对照。"""
    import subprocess
    import types
    root = Path(__file__).resolve().parents[3]
    src = subprocess.run(["git", "show", "ab81865:quantmind/v2/assistant/versions.py"], cwd=root, capture_output=True, text=True, check=True).stdout
    m = types.ModuleType("versions_r1")
    exec(compile(src, "versions_r1.py", "exec"), m.__dict__)
    return m


def same(a, b) -> bool:
    """金额取值相同（绝对容差 0.01 元；两边都空也算相同）。"""
    return bool((pd.isna(a) and pd.isna(b)) or (pd.notna(a) and pd.notna(b) and abs(float(a) - float(b)) <= 0.01))


def _samples2(rng: random.Random) -> list[dict]:
    from quantmind.line_a.harness.tools_data import FIN_FIELDS, _latest
    r1 = {r["old_id"] for r in json.loads(R1_EXPOSURE.read_text(encoding="utf-8"))["rows"]}
    out = []
    # (a) 同表同期多公告日且取值不同：全体（回归）
    for table, fields in FIN_FIELDS.items():
        df = pq.read_table(LAKE / f"{table}.parquet", columns=["ts_code", "end_date", "ann_date", *fields]).to_pandas()
        df["ann_date"], df["end_date"] = df["ann_date"].astype(str), df["end_date"].astype(str)
        df = df[df["ann_date"] != "None"]
        dup = df[df.duplicated(["ts_code", "end_date"], keep=False)]
        unit = "%" if table == "fina_indicator_full" else "元"
        for (t, e), g in dup.groupby(["ts_code", "end_date"]):
            if g["ann_date"].nunique() < 2:
                continue
            g = g.sort_values("ann_date")
            old, new = g.iloc[-2], g.iloc[-1]
            ch = [f for f in fields if pd.notna(old[f]) and pd.notna(new[f]) and abs(old[f] - new[f]) > tol_of(unit)]
            if ch:
                out.append({"kind": "multi_ann", "table": table, "ticker": t, "end": e, "as_of": _d(new["ann_date"]),
                            "old_id": f"tushare:{table}:{t}:{e}:{old['ann_date']}", "new_id": f"tushare:{table}:{t}:{e}:{new['ann_date']}",
                            "fields": ch[:2], "old_vals": {f: float(old[f]) for f in ch[:2]}, "new_vals": {f: float(new[f]) for f in ch[:2]}})
        del df, dup
    # (b) 快报 vs 同期利润表（相差 > 0.5%）：第 1 轮之外抽 200
    inc = pq.read_table(LAKE / "income.parquet", columns=["ts_code", "end_date", "ann_date", "n_income_attr_p"]).to_pandas()
    exp = pq.read_table(_latest(LAKE, "express"), columns=["ts_code", "end_date", "ann_date", "n_income"]).to_pandas()
    for d in (inc, exp):
        d["end_date"], d["ann_date"] = d["end_date"].astype(str), d["ann_date"].astype(str)
    m = exp.merge(inc.sort_values("ann_date").groupby(["ts_code", "end_date"]).tail(1), on=["ts_code", "end_date"], suffixes=("_e", "_i"))
    m = m[(m.ann_date_e < m.ann_date_i) & ((m.n_income - m.n_income_attr_p).abs() > 0.005 * m.n_income_attr_p.abs())]
    m = m[[f"tushare:express:{a}:{b}:{c}" not in r1 for a, b, c in zip(m.ts_code, m.end_date, m.ann_date_e, strict=True)]]
    for r in m.sample(n=min(200, len(m)), random_state=rng.randrange(2**31)).itertuples():
        out.append({"kind": "express_vs_report", "table": "express", "ticker": r.ts_code, "end": r.end_date, "as_of": _d(r.ann_date_i),
                    "old_id": f"tushare:express:{r.ts_code}:{r.end_date}:{r.ann_date_e}", "fields": ["n_income"],
                    "old_vals": {"n_income": float(r.n_income)},
                    "new_id": f"tushare:income:{r.ts_code}:{r.end_date}:{r.ann_date_i}", "new_fields": ["n_income_attr_p"],
                    "new_vals": {"n_income_attr_p": float(r.n_income_attr_p)}})
    del inc, exp, m
    # (c) 同期多次预告且数值或类型不同：第 1 轮之外抽 200
    fc = pq.read_table(_latest(LAKE, "forecast"), columns=["ts_code", "end_date", "ann_date", "type", "net_profit_min", "net_profit_max"]).to_pandas()
    fc["end_date"], fc["ann_date"] = fc["end_date"].astype(str), fc["ann_date"].astype(str)
    cand = []
    for (t, e), g in fc[fc.duplicated(["ts_code", "end_date"], keep=False)].groupby(["ts_code", "end_date"]):
        if g["ann_date"].nunique() < 2:
            continue
        g = g.sort_values("ann_date")
        old, new = g.iloc[-2], g.iloc[-1]
        oid = f"tushare:forecast:{t}:{e}:{old['ann_date']}"
        if oid not in r1 and old["ann_date"] != new["ann_date"] and (
                old["type"] != new["type"] or not np.isclose(old["net_profit_min"], new["net_profit_min"], equal_nan=True)):
            cand.append((t, e, old, new))
    for t, e, old, new in rng.sample(cand, min(200, len(cand))):
        f = [x for x in ("net_profit_min",) if pd.notna(old[x])]
        out.append({"kind": "forecast_revision", "table": "forecast", "ticker": t, "end": e, "as_of": _d(new["ann_date"]),
                    "old_id": f"tushare:forecast:{t}:{e}:{old['ann_date']}", "fields": f, "old_vals": {x: float(old[x]) for x in f},
                    "new_id": f"tushare:forecast:{t}:{e}:{new['ann_date']}", "new_fields": [], "new_vals": {}})
    del fc
    # (d)(e)(f) lake_pit 三张报表
    cand_d, cand_e, cand_f = [], [], []
    for table, f0 in (("income", "n_income_attr_p"), ("balancesheet", "total_assets"), ("cashflow", "n_cashflow_act")):
        fields = FIN_FIELDS[table]
        pit = pq.read_table(LAKE_PIT / f"{table}.parquet",
                            columns=["ts_code", "end_date", "ann_date", "f_ann_date", "report_type", "update_flag", "_row", *fields]).to_pandas()
        pit = pit[pit["report_type"].astype(str) == "1"].drop(columns=["report_type"])
        lake = pq.read_table(LAKE / f"{table}.parquet", columns=["ts_code", "end_date", "ann_date", *fields]).to_pandas()
        for d in (pit, lake):
            d["end_date"], d["ann_date"] = d["end_date"].astype(str), d["ann_date"].astype(str)
        pit["f_ann_date"] = pit["f_ann_date"].astype(str).where(pit["f_ann_date"].notna(), pit["ann_date"])
        pit = pit[pit.duplicated(["ts_code", "end_date", "ann_date"], keep=False)]
        mm = pit.merge(lake, on=["ts_code", "end_date", "ann_date"], suffixes=("", "_lake"))
        del pit, lake
        for (t, e, a), g in mm.groupby(["ts_code", "end_date", "ann_date"]):
            g = g.sort_values(["f_ann_date", "_row"])
            effs = sorted(g["f_ann_date"].unique())
            first = g[g["f_ann_date"] == effs[0]]
            lk = g.iloc[0]
            lake_v = {f: lk[f + "_lake"] for f in fields}
            if len(effs) >= 2 and effs[0] == a:
                fr = first.iloc[0]
                # (d)：首发版主字段 ≠ 数据湖、且更晚的版本 = 数据湖（数据湖是更正版）
                later = g[(g["f_ann_date"] > effs[0])]
                if not first[f0].map(lambda x, lv=lake_v[f0]: same(x, lv)).any() and later[f0].map(lambda x, lv=lake_v[f0]: same(x, lv)).any():
                    diff = [f for f in fields if pd.notna(lake_v[f]) and not first[f].map(lambda x, lv=lake_v[f]: same(x, lv)).any()]
                    cand_d.append({"kind": "restatement_lookahead", "table": table, "ticker": t, "end": e, "as_of": _d(a),
                                   "old_id": f"tushare:{table}:{t}:{e}:{a}", "new_id": f"tushare:{table}:{t}:{e}:{a}",
                                   "check_fields": diff, "lake_vals": {f: float(lake_v[f]) for f in diff},
                                   "new_fields": [f0], "new_vals": {f0: float(fr[f0])}})
                # (e)：首发版某字段为空、数据湖该字段有值
                nul = [f for f in fields if first[f].isna().all() and pd.notna(lake_v[f])]
                if nul:
                    cand_e.append({"kind": "null_field_leak", "table": table, "ticker": t, "end": e, "as_of": _d(a),
                                   "old_id": f"tushare:{table}:{t}:{e}:{a}", "new_id": f"tushare:{table}:{t}:{e}:{a}",
                                   "check_fields": nul, "lake_vals": {f: float(lake_v[f]) for f in nul}})
            if (len(effs) == 1 and len(g) >= 2
                    and any(g[f].map(lambda x: None if pd.isna(x) else round(float(x), 2)).nunique(dropna=False) > 1 for f in fields)
                    and any(all(same(r[f], lake_v[f]) for f in fields) for _, r in g.iterrows())):
                cand_f.append({"kind": "same_day_duplicate", "table": table, "ticker": t, "end": e,
                               "as_of": _d(max(a, effs[0])), "old_id": f"tushare:{table}:{t}:{e}:{a}",
                               "new_id": f"tushare:{table}:{t}:{e}:{a}", "check_fields": list(fields),
                               "lake_vals": {f: (None if pd.isna(lake_v[f]) else float(lake_v[f])) for f in fields}})
        del mm
    cand_d = [s for s in cand_d if s["old_id"] not in r1]
    out += rng.sample(cand_d, min(200, len(cand_d)))
    out += cand_e
    out += rng.sample(cand_f, min(200, len(cand_f)))
    return out


def _find(objs, eid):
    for o in objs:
        for rows in (o.get("tables") or {}).values():
            for x in rows:
                if x.get("evidence_id") == eid:
                    return x
    return None


def exposure2(smoke: int = 0) -> dict:
    """smoke > 0：冒烟，只算 (a) 类（与第 1 轮同一总体）的前 smoke 个样本，其余类只报样本数。"""
    from quantmind.line_a.harness.tools_data import DataTools
    rng = random.Random(SEED2)
    samples = _samples2(rng)
    if smoke:
        sys.stdout.write(json.dumps(dict(pd.Series([s["kind"] for s in samples]).value_counts().astype(int)), default=int) + "\n")
        samples = [s for s in samples if s["kind"] == "multi_ann"][:smoke]
    old_mod = _old_versions_module()
    res = []
    for s in samples:
        dt = DataTools(lake=LAKE, as_of=s["as_of"].replace("-", ""))
        vs = Versions()
        fin_raw = dt.financial_snapshot(s["ticker"], periods=8)
        fc_raw = dt.forecasts_and_express(s["ticker"]) if s["kind"] in ("express_vs_report", "forecast_revision") else {}
        fin_v = version_financials(fin_raw, s["ticker"], s["as_of"], vs)
        fc_v = version_forecasts(fc_raw, s["ticker"], s["as_of"], vs) if fc_raw else {}
        raw, ver = [fin_raw, fc_raw], [fin_v, fc_v]
        row = {k: s[k] for k in ("kind", "table", "ticker", "end", "as_of", "old_id", "new_id")}
        withheld_ids = {w["id"] for o in ver for w in (o.get("withheld") or [])}
        row["withheld"] = s["new_id"] in withheld_ids
        row["current_in_raw"] = _has_values(raw, s["new_id"], [], {})
        if s["kind"] in ("multi_ann", "express_vs_report", "forecast_revision"):
            row["exposed_base"] = _has_values(raw, s["old_id"], s["fields"], s["old_vals"])
            row["exposed_post"] = _has_values(ver, s["old_id"], s["fields"], s["old_vals"])
        else:
            rb, rv = _find(raw, s["old_id"]), _find(ver, s["old_id"])
            if s["kind"] == "null_field_leak":          # 版本化结果里这个字段出现任何非空值都是漏网
                row["exposed_base"] = bool(rb) and any(rb.get(f) is not None for f in s["check_fields"])
                row["exposed_post"] = bool(rv) and any(rv.get(f) is not None for f in s["check_fields"])
            elif s["kind"] == "restatement_lookahead":  # 任一核对字段显示数据湖（更正版）的值
                row["exposed_base"] = bool(rb) and any(_same_val(rb.get(f), s["lake_vals"][f]) for f in s["check_fields"])
                row["exposed_post"] = bool(rv) and any(rv.get(f) is not None and _same_val(rv.get(f), s["lake_vals"][f])
                                                       for f in s["check_fields"])
                row["n_check_fields"] = len(s["check_fields"])
                row["checks_free_cashflow"] = "free_cashflow" in s["check_fields"]
            else:                                       # same_day_duplicate：不该标 pit_corrected、数值不该被换
                vo = version_financials(fin_raw, s["ticker"], s["as_of"], old_mod.Versions())
                ro = _find([vo], s["old_id"])

                def mislabel(r, rb=rb, fields=s["check_fields"]):
                    if not r or not rb:
                        return None
                    changed = any(not _same_val(r.get(f), rb.get(f)) for f in fields if f in rb)
                    return bool((r.get("_version") or {}).get("pit_corrected")) or changed
                row["present"] = bool(rb)
                row["mislabel_post"] = mislabel(rv)
                row["mislabel_r1_code"] = mislabel(ro)
        if s["kind"] in ("multi_ann", "express_vs_report", "restatement_lookahead"):
            nf = s.get("new_fields", s.get("fields"))
            cur = _has_values(ver, s["new_id"], nf, s["new_vals"]) if nf else _has_values(ver, s["new_id"], [], {})
            if not cur:
                rec = _find(ver, s["new_id"])
                cur = bool(rec and (rec.get("_version") or {}).get("pit_corrected"))
            row["current_post"] = cur
        elif s["kind"] == "forecast_revision":
            sup_by = next((x.get("superseded_by") for o in ver for x in o.get("superseded", []) if x["id"] == s["new_id"]), None)
            row["current_post"] = _has_values(ver, s["new_id"], [], {}) or bool(sup_by and _has_values(ver, sup_by, [], {}))
        res.append(row)
    df = pd.DataFrame(res)
    summ = {}
    for k, g in df.groupby("kind"):
        d = {"n": int(len(g)), "n_withheld": int(g["withheld"].sum()), "n_current_in_raw": int(g["current_in_raw"].sum())}
        if "exposed_base" in g and g["exposed_base"].notna().any():
            d["exposed_base"] = float(g["exposed_base"].astype(bool).mean())
            d["exposed_post"] = float(g["exposed_post"].astype(bool).mean())
            d["n_exposed_post"] = int(g["exposed_post"].astype(bool).sum())
        if "current_post" in g and g["current_post"].notna().any():
            e = g[g["current_in_raw"] & ~g["withheld"]]
            d["current_retained_post"] = float(e["current_post"].astype(bool).mean()) if len(e) else None
            d["n_current_eligible"] = int(len(e))
        if k == "same_day_duplicate":
            p = g[g["present"].astype(bool)]
            d["n_present"] = int(len(p))
            d["mislabel_post"] = float(p["mislabel_post"].astype(bool).mean()) if len(p) else None
            d["mislabel_r1_code"] = float(p["mislabel_r1_code"].astype(bool).mean()) if len(p) else None
        if k == "restatement_lookahead":
            d["n_checking_free_cashflow"] = int(g["checks_free_cashflow"].sum())
        summ[k] = d
    stale = df[df["kind"].isin(["multi_ann", "express_vs_report", "forecast_revision"])]
    cur = df[df["kind"].isin(["multi_ann", "express_vs_report", "forecast_revision", "restatement_lookahead"])]
    elig = cur[cur["current_in_raw"] & ~cur["withheld"]]
    return {"n": int(len(df)), "by_kind": summ,
            "stale_exposure_post": float(stale["exposed_post"].astype(bool).mean()),
            "lookahead_exposure_post": summ.get("restatement_lookahead", {}).get("exposed_post"),
            "null_field_leak_post": summ.get("null_field_leak", {}).get("exposed_post"),
            "same_day_mislabel_post": summ.get("same_day_duplicate", {}).get("mislabel_post"),
            "current_retained_post": float(elig["current_post"].astype(bool).mean()) if len(elig) else None,
            "n_current_eligible": int(len(elig)), "n_withheld": int(df["withheld"].sum()),
            "withheld_share": float(df["withheld"].mean()), "rows": res}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--part", choices=["replay", "exposure", "replay2", "exposure2"], required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--smoke", action="store_true", help="冒烟：replay2 用第 1 轮的 R160、exposure2 只算 30 个 (a) 类样本")
    a = ap.parse_args()
    if a.smoke and a.part == "replay2":
        r160 = _runs(R160_SETS)
        r = replay2(n_boot=50, sets={"R160_smoke": r160})
    elif a.smoke and a.part == "exposure2":
        r = exposure2(smoke=30)
    else:
        r = {"replay": replay, "exposure": exposure, "replay2": replay2, "exposure2": exposure2}[a.part]()
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(r, ensure_ascii=False, indent=1, default=str) + "\n", encoding="utf-8")

    def strip(o):
        return {k: strip(v) for k, v in o.items() if k != "rows"} if isinstance(o, dict) else o
    sys.stdout.write(json.dumps(strip(r), ensure_ascii=False, indent=1, default=str) + "\n")


if __name__ == "__main__":
    main()
