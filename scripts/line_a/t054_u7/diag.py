"""U7 判定后的描述性诊断：弃答案例、写满 8192 的调用、修复轮使用、首轮输出的校验情况（U7Q8 vs D2R2）。"""
import json
import sys
from collections import Counter

A = "/home/lenovo/projects/quantmind/data/line_a_v2/eval/t054_D2R2_holdout7"
U = sys.argv[1] if len(sys.argv) > 1 else "/home/lenovo/c3_scratch/u7/eval/t054_U7Q8_holdout7"


def rows(d):
    return {json.loads(x)["case_id"]: json.loads(x) for x in open(d + "/results.jsonl")}


def ledger(d):
    return [json.loads(x) for x in open(d + "/llm_ledger.jsonl") if x.strip()]


ra, ru = rows(A), rows(U)
for name, d, R in (("D2R2", A, ra), ("U7", U, ru)):
    L = ledger(d)
    print(name, "calls", len(L), "modes", Counter(x["meta"].get("mode") for x in L), "finish", Counter(x["finish_reason"] for x in L))
    for x in L:
        if x["finish_reason"] == "length":
            print("  LENGTH", x["meta"], x["usage"])
    print(name, "status", Counter(r["status"] for r in R.values()))
    print(name, "repair before/after (fails, claims) where used:")
    for cid, r in R.items():
        rp = r.get("repair") or {}
        if rp.get("used") or rp.get("before", [0])[0]:
            print("  ", cid, r["ticker"], rp, r["status"])
for cid, r in ru.items():
    if r.get("abstained") or r["status"] != "ok":
        print("ABSTAIN/NOT OK", cid, r["ticker"], r["status"], r.get("errors"))
