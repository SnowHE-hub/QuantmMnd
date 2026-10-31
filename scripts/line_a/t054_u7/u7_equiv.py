"""U7 等价性：GGUF 臂对 D2R2（HF + 4-bit）逐案比较（T-054 U7 预登记）.

用法：python u7_equiv.py <D2R2 eval 目录> <U7 eval 目录> [输出 json]
逐案：召回、全部声明有问题比例、模型自己写的声明有问题比例、模型声明数、数字错误率、每案耗时。
数字错误率 = 模型自己写的声明里校验器判 mismatch（数值 / 字段 / 数量级不符）的条数 / 模型自己写的声明数（合并口径另报）。
配对差 = U7 − D2R2，配对 bootstrap 10,000 次（seed 7，与 s_verdict.py 相同）。
"""
import json
import statistics as st
import sys

import numpy as np


def load(d):
    return {json.loads(x)["case_id"]: json.loads(x) for x in open(d + "/results.jsonl") if x.strip()}


def num_err(r):
    if not r.get("path"):
        return 0, 0
    d = json.load(open(r["path"]))
    own = set((d.get("render") or {}).get("code_owned", []))
    mc = [c for c in d["checks"] if c["local_id"] not in own]
    return sum(c["status"] == "mismatch" for c in mc), len(mc)


def boot(v, B=10000, seed=7):
    rng = np.random.default_rng(seed)
    m = [v[rng.integers(0, len(v), len(v))].mean() for _ in range(B)]
    return [float(v.mean()), float(np.quantile(m, 0.025)), float(np.quantile(m, 0.975))]


A, U = load(sys.argv[1]), load(sys.argv[2])
ids = sorted(set(A) & set(U))
rows = []
for i in ids:
    a, u = A[i], U[i]
    ea, na = num_err(a)
    eu, nu = num_err(u)
    rows.append(dict(case_id=i, as_of=a["as_of"], ticker=a["ticker"],
                     recall_a=a["recall"], recall_u=u["recall"],
                     prob_a=a.get("problem_share", 0), prob_u=u.get("problem_share", 0),
                     mprob_a=a.get("model_problem_share", 0), mprob_u=u.get("model_problem_share", 0),
                     nm_a=a.get("n_model_claims", 0), nm_u=u.get("n_model_claims", 0),
                     nerr_a=ea / max(1, na), nerr_u=eu / max(1, nu), nerr_cnt_a=ea, nerr_cnt_u=eu,
                     secs_a=a["secs"], secs_u=u["secs"], status_u=u["status"],
                     repair_u=bool((u.get("repair") or {}).get("used")), repair_a=bool((a.get("repair") or {}).get("used"))))
V = {k: np.array([r[k] for r in rows], dtype=float) for k in rows[0] if k not in ("case_id", "as_of", "ticker", "status_u")}
out = {
    "cases": len(ids), "n_D2R2": len(A), "n_U7": len(U),
    "diff_recall": boot(V["recall_u"] - V["recall_a"]),
    "diff_problem_share": boot(V["prob_u"] - V["prob_a"]),
    "diff_model_problem_share": boot(V["mprob_u"] - V["mprob_a"]),
    "diff_model_claims": boot(V["nm_u"] - V["nm_a"]),
    "diff_number_error_rate": boot(V["nerr_u"] - V["nerr_a"]),
    "number_error_pooled": {"D2R2": float(V["nerr_cnt_a"].sum() / max(1, V["nm_a"].sum())),
                            "U7": float(V["nerr_cnt_u"].sum() / max(1, V["nm_u"].sum()))},
    "means": {k: float(V[k].mean()) for k in V},
    "secs": {"D2R2_median": st.median(V["secs_a"]), "U7_median": st.median(V["secs_u"]),
             "D2R2_mean": float(V["secs_a"].mean()), "U7_mean": float(V["secs_u"].mean()),
             "ratio_median": st.median(V["secs_u"]) / st.median(V["secs_a"]),
             "per_case_ratio_median": float(np.median(V["secs_u"] / V["secs_a"]))},
    "gate_problem_share_abs_le_1pp": abs(float((V["prob_u"] - V["prob_a"]).mean())) <= 0.01,
    "per_case": rows,
}
print(json.dumps({k: v for k, v in out.items() if k != "per_case"}, ensure_ascii=False, indent=1))
print("case_id    as_of    ticker     rec(A/U)   prob%(A/U)    mprob%(A/U)   nm(A/U)  nerr(A/U)  secs(A/U)")
for r in rows:
    print(f"{r['case_id']} {r['as_of']} {r['ticker']:<10} {r['recall_a']:.2f}/{r['recall_u']:.2f}  "
          f"{100*r['prob_a']:5.1f}/{100*r['prob_u']:5.1f}  {100*r['mprob_a']:5.1f}/{100*r['mprob_u']:5.1f}  "
          f"{r['nm_a']:3d}/{r['nm_u']:3d}  {r['nerr_cnt_a']:2d}/{r['nerr_cnt_u']:2d}  {r['secs_a']:6.1f}/{r['secs_u']:6.1f}")
if len(sys.argv) > 3:
    json.dump(out, open(sys.argv[3], "w"), ensure_ascii=False, indent=1)
