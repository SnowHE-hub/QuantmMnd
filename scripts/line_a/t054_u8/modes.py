"""U8：各组每次调用的 mode 计数，以及触发修复轮 / 采用修复结果的案例数.

按 case_id 去重（Judge P6.3-U8 N5）。ledger 的 meta 里没有 case_id，用 results.jsonl 的 (ticker, as_of) → case_id
映射换算；同一 (ticker, as_of) 对应多个 case_id 时直接报错，不静默合并。
"""
import json
from collections import Counter

for a in ("U8noMTP", "U8", "S5ctl"):
    d = f"/home/lenovo/c3_scratch/u8/eval/t054_{a}_holdout7"
    R = [json.loads(x) for x in open(d + "/results.jsonl")]
    key2cid = {}
    for r in R:
        k = (r["ticker"], r["as_of"].replace("-", ""))
        if k in key2cid:
            raise SystemExit(f"{a}: (ticker, as_of) {k} maps to more than one case_id")
        key2cid[k] = r["case_id"]
    L = [json.loads(x) for x in open(d + "/llm_ledger.jsonl") if x.strip()]
    trig = {key2cid[(x["meta"]["ticker"], x["meta"]["as_of"])] for x in L if x["meta"].get("mode") == "repair"}
    used = len({r["case_id"] for r in R if (r.get("repair") or {}).get("used")})
    print(a, Counter(x["meta"].get("mode") for x in L), "cases_triggered", len(trig), "cases_adopted", used)
