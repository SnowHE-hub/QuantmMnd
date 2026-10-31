"""U8 判定（T-054 U8 预登记 b549094）：主指标（每案耗时中位数之比）与守门指标（U8 − U8-noMTP 配对差）.

用法：python u8_analyze.py <A=U8 目录> <B=对照目录> [输出 json]
守门：verified_share 差 ≥ −1pp；全部声明有问题比例差 ≤ +1pp；召回差 ≥ −2pp；模型声明数差 ≥ −1.0；
严格口径补充声明数差 ≥ −1.0（s_verdict.py 第 5 条口径）；弃答 A ≤ B + 1。配对 bootstrap 10,000 次，seed 7。
"""
import json
import statistics as st
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, "/home/lenovo/projects/qm-t035")
from quantmind.line_a.harness.evalset import gold_facts_a1  # noqa: E402

L = "/home/lenovo/projects/quantmind/data/lake"


def load(d):
    return {json.loads(x)["case_id"]: json.loads(x) for x in open(d + "/results.jsonl") if x.strip()}


def strict_model_claims(r):
    """与 c3_scratch/s_verdict.py 相同：模型自己写的声明里，去掉引用必须覆盖事实（同一证据编号 + 字段）的那几条。"""
    if not r.get("path"):
        return 0
    d = json.load(open(r["path"]))
    gold = {(g["evidence_id"], g["metric"]) for g in gold_facts_a1(Path(L), r["ticker"], r["as_of"].replace("-", ""))}
    own = set((d.get("render") or {}).get("code_owned", []))
    n = 0
    for c in (d["output"] or {}).get("claims", []):
        if c["local_id"] in own:
            continue
        refs = c.get("evidence") or []
        if c.get("claim_type") == "reported_fact" and len(refs) == 1 and (refs[0].get("evidence_id"), refs[0].get("field")) in gold:
            continue
        n += 1
    return n


def timings(d):
    p = Path(d) / "u8_timings.jsonl"
    if not p.exists():
        return {}
    T = [json.loads(x) for x in open(p) if x.strip()]
    T = [t for t in T if t.get("timings")]
    pn = sum(t["timings"].get("predicted_n", 0) for t in T)
    pm = sum(t["timings"].get("predicted_ms", 0) for t in T)
    dn = sum(t["timings"].get("draft_n", 0) or 0 for t in T)
    da = sum(t["timings"].get("draft_n_accepted", 0) or 0 for t in T)
    return {"calls": len(T), "gen_tok_per_s": pn / max(1e-9, pm / 1000), "draft_n": dn, "draft_accepted": da,
            "accept_rate": da / dn if dn else None,
            "finish_length": sum(1 for t in T if t.get("finish") == "length")}


def boot(v, B=10000, seed=7):
    rng = np.random.default_rng(seed)
    m = [v[rng.integers(0, len(v), len(v))].mean() for _ in range(B)]
    return [float(v.mean()), float(np.quantile(m, 0.025)), float(np.quantile(m, 0.975))]


A, B = sys.argv[1], sys.argv[2]
ra, rb = load(A), load(B)
ids = sorted(set(ra) & set(rb))
V = {k: [] for k in ("ver_a", "ver_b", "prob_a", "prob_b", "rec_a", "rec_b", "nm_a", "nm_b", "st_a", "st_b", "s_a", "s_b",
                     "ab_a", "ab_b", "rep_a", "rep_b")}
for i in ids:
    a, b = ra[i], rb[i]
    V["ver_a"].append(a.get("verified_share", 0)); V["ver_b"].append(b.get("verified_share", 0))
    V["prob_a"].append(a.get("problem_share", 0)); V["prob_b"].append(b.get("problem_share", 0))
    V["rec_a"].append(a["recall"]); V["rec_b"].append(b["recall"])
    V["nm_a"].append(a.get("n_model_claims", 0)); V["nm_b"].append(b.get("n_model_claims", 0))
    V["st_a"].append(strict_model_claims(a)); V["st_b"].append(strict_model_claims(b))
    V["s_a"].append(a["secs"]); V["s_b"].append(b["secs"])
    V["ab_a"].append(bool(a.get("abstained"))); V["ab_b"].append(bool(b.get("abstained")))
    V["rep_a"].append(bool((a.get("repair") or {}).get("used"))); V["rep_b"].append(bool((b.get("repair") or {}).get("used")))
V = {k: np.array(v, dtype=float) for k, v in V.items()}
d_ver = boot(V["ver_a"] - V["ver_b"])
d_prob = boot(V["prob_a"] - V["prob_b"])
d_rec = boot(V["rec_a"] - V["rec_b"])
d_nm = boot(V["nm_a"] - V["nm_b"])
d_st = boot(V["st_a"] - V["st_b"])
med_a, med_b = st.median(V["s_a"]), st.median(V["s_b"])
out = {
    "A": A.rstrip("/").split("/")[-1], "B": B.rstrip("/").split("/")[-1], "cases": len(ids),
    "means": {k: float(v.mean()) for k, v in V.items()},
    "secs": {"median_A": med_a, "median_B": med_b, "speedup_B_over_A": med_b / med_a,
             "mean_A": float(V["s_a"].mean()), "mean_B": float(V["s_b"].mean()),
             "per_case_speedup_median": float(np.median(V["s_b"] / V["s_a"]))},
    "main_speedup_ge_1.3": med_b / med_a >= 1.3,
    "guard_verified_share_ge_-1pp": [d_ver, d_ver[0] >= -0.01],
    "guard_problem_share_le_+1pp": [d_prob, d_prob[0] <= 0.01],
    "guard_recall_ge_-2pp": [d_rec, d_rec[0] >= -0.02],
    "guard_model_claims_ge_-1": [d_nm, d_nm[0] >= -1.0],
    "guard_strict_claims_ge_-1": [d_st, d_st[0] >= -1.0],
    "guard_abstain_A_le_B_plus_1": [int(V["ab_a"].sum()), int(V["ab_b"].sum()), V["ab_a"].sum() <= V["ab_b"].sum() + 1],
    "timings_A": timings(A), "timings_B": timings(B),
}
guards = [out[k][-1] for k in out if k.startswith("guard_")]
out["all_guards_pass"] = bool(all(guards))
out["pass"] = bool(out["main_speedup_ge_1.3"] and all(guards))
print(json.dumps(out, ensure_ascii=False, indent=1, default=float))
if len(sys.argv) > 3:
    json.dump(out, open(sys.argv[3], "w"), ensure_ascii=False, indent=1, default=float)
