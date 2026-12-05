"""scripts/line_a/t054_d3/d3_verdict.py — T-054 D3 判定（留出集 9；口径在 T-054.md “D3 预登记”里固定，先于任何结果提交）.

对每个新臂 X ∈ {U7Q8n, d3a, d3b, d3c}（以及基线 U7Q8 自己的门槛一，只作描述）：
- 门槛一：对 R9，S5 登记的五条全部通过（第 5 条用严格口径），按点估计。计算与 c3_scratch/s_verdict.py 逐项相同
  （召回差 ≤ 5pp；全部声明有问题比例差 ≤ 2pp；弃答 ≤ 10%；模型自己写的声明有问题比例差 ≤ 2pp；
    严格口径的补充声明数 ≥ R9 非必须覆盖声明数的一半），区间为配对 bootstrap 10,000 次、seed 7、95%。
- 门槛二：对 U7Q8 的配对差（X − U7Q8，全部声明的有问题比例）：点估计 ≤ 0，且配对 bootstrap（10,000 次、seed 7、按案例重抽）
  区间上界 ≤ +1pp。主臂 d3a 用 95% 区间（上界 = 97.5 百分位）；次要臂 U7Q8n、d3b、d3c 按 3 个比较做 Bonferroni，
  用 98.33% 区间（上界 = 99.17 百分位）。配对只用两臂证据指纹相同的案例（两臂都有证据包且指纹不同的才剔除），
  并报告剔除数；剔除后不足 108 个（90%）就不判定门槛二。全部 120 个的结果另报，作敏感性。
- 两条都满足才算通过。其余指标只作描述。
- 每个臂的 results.jsonl 必须恰好是键清单里的 120 个案例，否则该臂“不完整，不判定”。

用法：PYTHONPATH=. python scripts/line_a/t054_d3/d3_verdict.py --eval <eval 根目录> [--arms U7Q8n,d3a,d3b,d3c]
        [--snapshot <d3_evidence_fp.py 的输出>] [--out <json>]
目录约定：<eval>/t054_R_holdout9、<eval>/t054_U7Q8_holdout9、<eval>/t054_<臂>_holdout9。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import statistics as st
import sys
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))
from quantmind.line_a.harness.evalset import gold_facts_a1  # noqa: E402
from quantmind.line_a.harness.llm import canonical  # noqa: E402

KEYS = REPO / "docs/work/evidence/T-054/d3/holdout9_cases.json"
LAKE = Path("/home/lenovo/projects/quantmind/data/lake")
B, SEED = 10000, 7
PRIMARY, SECONDARY = "d3a", ("U7Q8n", "d3b", "d3c")
MIN_PAIRED = 108


def load(d: Path) -> dict:
    p = d / "results.jsonl"
    return {json.loads(x)["case_id"]: json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()} if p.exists() else {}


def run_of(r: dict) -> dict | None:
    return json.loads(Path(r["path"]).read_text(encoding="utf-8")) if r.get("path") else None


def detail(r: dict) -> dict:
    """严格口径的模型声明数（s_verdict.strict_model_claims）、数字错误数（u7_equiv.num_err）、证据指纹。"""
    d = run_of(r)
    if d is None:
        return {"strict_n": 0, "strict_bad": 0, "nerr": 0, "n_mc": 0, "fp": None}
    gold = {(g["evidence_id"], g["metric"]) for g in gold_facts_a1(LAKE, r["ticker"], r["as_of"].replace("-", ""))}
    own = set((d.get("render") or {}).get("code_owned", []))
    stt = {c["local_id"]: c["status"] for c in d["checks"]}
    n = bad = 0
    for c in (d["output"] or {}).get("claims", []):
        if c["local_id"] in own:
            continue
        refs = c.get("evidence") or []
        if c.get("claim_type") == "reported_fact" and len(refs) == 1 and (refs[0].get("evidence_id"), refs[0].get("field")) in gold:
            continue
        n += 1
        bad += stt.get(c["local_id"]) in ("mismatch", "missing_evidence")
    mc = [c for c in d["checks"] if c["local_id"] not in own]
    fp = hashlib.sha256(canonical(d["evidence"]).encode("utf-8")).hexdigest() if d.get("evidence") is not None else None
    return {"strict_n": n, "strict_bad": bad, "nerr": sum(c["status"] == "mismatch" for c in mc), "n_mc": len(mc), "fp": fp}


def boot(v: np.ndarray, hi_q: float = 0.975) -> list[float]:
    rng = np.random.default_rng(SEED)
    m = [v[rng.integers(0, len(v), len(v))].mean() for _ in range(B)]
    return [float(v.mean()), float(np.quantile(m, 1 - hi_q)), float(np.quantile(m, hi_q))]


def five(R: dict, S: dict, D: dict, ids: list[str]) -> dict:
    """s_verdict.py 的五条（S 对 R）。"""
    A = {k: np.array(v, dtype=float) for k, v in {
        "rec_r": [R[i]["recall"] for i in ids], "rec_s": [S[i]["recall"] for i in ids],
        "prob_r": [R[i].get("problem_share", 0) for i in ids], "prob_s": [S[i].get("problem_share", 0) for i in ids],
        "mprob_s": [S[i].get("model_problem_share", S[i].get("problem_share", 0)) for i in ids],
        "ab_s": [bool(S[i].get("abstained")) for i in ids],
        "n_r": [R[i].get("n_claims", 0) for i in ids], "gold": [R[i].get("n_gold", 0) for i in ids],
        "nm_s": [S[i].get("n_model_claims", 0) for i in ids],
        "strict_n": [D[i]["strict_n"] for i in ids], "strict_bad": [D[i]["strict_bad"] for i in ids]}.items()}
    rec_gap, prob_gap, mprob_gap = boot(A["rec_r"] - A["rec_s"]), boot(A["prob_s"] - A["prob_r"]), boot(A["mprob_s"] - A["prob_r"])
    need = float(0.5 * (A["n_r"] - A["gold"]).mean())
    c = {"c1_recall_gap_le_5pp": [rec_gap, rec_gap[0] <= 0.05],
         "c2_problem_gap_le_2pp": [prob_gap, prob_gap[0] <= 0.02],
         "c3_abstain_le_10pct": [float(A["ab_s"].mean()), bool(A["ab_s"].mean() <= 0.10)],
         "c4_model_problem_gap_le_2pp": [mprob_gap, mprob_gap[0] <= 0.02],
         "c5_strict_ge_half_nongold": [float(A["strict_n"].mean()), need, bool(A["strict_n"].mean() >= need)]}
    return {"n": len(ids), "R": {"recall": float(A["rec_r"].mean()), "problem": float(A["prob_r"].mean()), "claims": float(A["n_r"].mean())},
            "S": {"recall": float(A["rec_s"].mean()), "problem": float(A["prob_s"].mean()), "model_problem": float(A["mprob_s"].mean()),
                  "abstain": float(A["ab_s"].mean()), "model_claims": float(A["nm_s"].mean()),
                  "strict_model_claims": float(A["strict_n"].mean()),
                  "strict_model_problem_pooled": float(A["strict_bad"].sum() / max(1, A["strict_n"].sum()))},
            **c, "gate1_pass": all(bool(v[-1]) for v in c.values())}


def paired(U: dict, X: dict, DU: dict, DX: dict, ids: list[str], hi_q: float) -> dict:
    def arr(f):
        return np.array([f(i) for i in ids], dtype=float)
    dp = boot(arr(lambda i: X[i].get("problem_share", 0) - U[i].get("problem_share", 0)), hi_q)
    return {"n": len(ids), "ci_upper_quantile": hi_q, "diff_problem_share": dp,
            "gate2_pass": bool(dp[0] <= 0 and dp[2] <= 0.01),
            "diff_recall": boot(arr(lambda i: X[i]["recall"] - U[i]["recall"]), hi_q),
            "diff_model_problem_share": boot(arr(lambda i: X[i].get("model_problem_share", 0) - U[i].get("model_problem_share", 0)), hi_q),
            "diff_model_claims": boot(arr(lambda i: X[i].get("n_model_claims", 0) - U[i].get("n_model_claims", 0)), hi_q),
            "diff_strict_claims": boot(arr(lambda i: DX[i]["strict_n"] - DU[i]["strict_n"]), hi_q),
            "diff_number_error_rate": boot(arr(lambda i: DX[i]["nerr"] / max(1, DX[i]["n_mc"]) - DU[i]["nerr"] / max(1, DU[i]["n_mc"])), hi_q),
            "diff_repair_triggered": boot(arr(lambda i: float(bool(X[i].get("repair"))) - float(bool(U[i].get("repair")))), hi_q)}


def describe(S: dict, D: dict, ids: list[str], snap: dict | None) -> dict:
    secs = [S[i]["secs"] for i in ids]
    out = {"n": len(ids), "n_error": sum(str(S[i]["status"]).startswith("error") for i in ids),
           "n_abstain": sum(bool(S[i].get("abstained")) for i in ids),
           "repair_triggered": sum(bool(S[i].get("repair")) for i in ids),
           "repair_adopted": sum(bool((S[i].get("repair") or {}).get("used")) for i in ids),
           "secs_median": st.median(secs), "secs_mean": st.mean(secs),
           "number_error_pooled": sum(D[i]["nerr"] for i in ids) / max(1, sum(D[i]["n_mc"] for i in ids)),
           "cost_rmb_total": sum(S[i].get("cost_rmb", 0) for i in ids)}
    if snap:
        out["evidence_differs_from_R9_day_snapshot"] = sum(D[i]["fp"] is not None and D[i]["fp"] != snap[i]["evidence_sha256"] for i in ids)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval", type=Path, required=True)
    ap.add_argument("--arms", default="U7Q8n,d3a,d3b,d3c")
    ap.add_argument("--snapshot", type=Path)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()
    keys = [c["case_id"] for c in json.loads(KEYS.read_text(encoding="utf-8"))]
    if len(keys) != 120 or len(set(keys)) != 120:
        raise SystemExit("键清单不是 120 个不重复的案例")
    snap = json.loads(a.snapshot.read_text(encoding="utf-8"))["cases"] if a.snapshot else None
    res: dict = {"set": "holdout9", "n_keys": len(keys), "keys_sha256": hashlib.sha256(KEYS.read_bytes()).hexdigest(),
                 "bootstrap": {"B": B, "seed": SEED}, "arms": {}}
    data, det = {}, {}
    for name in ["R", "U7Q8", *[x for x in a.arms.split(",") if x]]:
        rows = load(a.eval / f"t054_{name}_holdout9")
        if set(rows) != set(keys) or len(rows) != len(keys):
            res["arms"][name] = {"complete": False, "n_results": len(rows), "missing": len(set(keys) - set(rows)),
                                 "extra": len(set(rows) - set(keys))}
            continue
        data[name], det[name] = rows, {i: detail(rows[i]) for i in keys}
        res["arms"][name] = {"complete": True, "describe": describe(rows, det[name], keys, None if name == "R" else snap)}
    if "R" not in data:
        raise SystemExit("R9 不完整，不能判定：" + json.dumps(res["arms"].get("R"), ensure_ascii=False))
    r_err = [i for i in keys if str(data["R"][i]["status"]).startswith("error")]
    if r_err:                                            # 预登记补充 1：参照臂有“没拿到模型输出”的出错行时拒绝判定
        raise SystemExit(f"R9 有 {len(r_err)} 个出错行（没有模型输出），拒绝判定；按预登记补充 1 处理后再来：{r_err[:5]}")
    for name in [n for n in data if n != "R"]:
        v = res["arms"][name]
        v["vs_R9_five"] = five(data["R"], data[name], det[name], keys)
        if snap:                                         # 敏感性：去掉紧凑证据相对 R9 当天快照变了的案例
            same = [i for i in keys if det[name][i]["fp"] is None or det[name][i]["fp"] == snap[i]["evidence_sha256"]]
            v["vs_R9_five_excluding_drifted"] = five(data["R"], data[name], det[name], same) if same else None
        if name == "U7Q8" or "U7Q8" not in data:
            continue
        hi_q = 0.975 if name == PRIMARY else 1 - 0.025 / len(SECONDARY)
        ids = [i for i in keys if not (det[name][i]["fp"] and det["U7Q8"][i]["fp"] and det[name][i]["fp"] != det["U7Q8"][i]["fp"])]
        v["vs_U7Q8_paired"] = paired(data["U7Q8"], data[name], det["U7Q8"], det[name], ids, hi_q)
        v["vs_U7Q8_paired"]["n_dropped_evidence_differs"] = len(keys) - len(ids)
        v["vs_U7Q8_paired_all_cases_sensitivity"] = paired(data["U7Q8"], data[name], det["U7Q8"], det[name], keys, hi_q)
        g2 = v["vs_U7Q8_paired"]["gate2_pass"] if len(ids) >= MIN_PAIRED else None
        v["role"] = "primary" if name == PRIMARY else "secondary (Bonferroni 3)"
        v["verdict"] = ("not judged: fewer than %d evidence-identical pairs" % MIN_PAIRED) if g2 is None else \
            ("pass" if v["vs_R9_five"]["gate1_pass"] and g2 else "fail")
    print(json.dumps(res, ensure_ascii=False, indent=1, default=float))
    if a.out:
        a.out.write_text(json.dumps(res, ensure_ascii=False, indent=1, default=float), encoding="utf-8")


if __name__ == "__main__":
    main()
