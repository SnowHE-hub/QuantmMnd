import json
from collections import Counter

for a in ("U8noMTP", "U8", "S5ctl"):
    d = f"/home/lenovo/c3_scratch/u8/eval/t054_{a}_holdout7"
    L = [json.loads(x) for x in open(d + "/llm_ledger.jsonl") if x.strip()]
    trig = {(x["meta"]["ticker"], x["meta"]["as_of"]) for x in L if x["meta"].get("mode") == "repair"}
    R = [json.loads(x) for x in open(d + "/results.jsonl")]
    used = sum(bool((r.get("repair") or {}).get("used")) for r in R)
    print(a, Counter(x["meta"].get("mode") for x in L), "cases_triggered", len(trig), "cases_adopted", used)
