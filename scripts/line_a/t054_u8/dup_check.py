"""Judge P6.3-U8 N5 核查：留出集 7 里 (ticker, as_of) 是否唯一；ledger 的 repair 调用按 (ticker, as_of) 与按 case_id 计数是否一致。"""
import json
from collections import Counter

for a in ("U8noMTP", "U8", "S5ctl"):
    d = f"/home/lenovo/c3_scratch/u8/eval/t054_{a}_holdout7"
    R = [json.loads(x) for x in open(d + "/results.jsonl")]
    key2cid = {}
    for r in R:
        key2cid.setdefault((r["ticker"], r["as_of"].replace("-", "")), []).append(r["case_id"])
    dups = {k: v for k, v in key2cid.items() if len(v) > 1}
    L = [json.loads(x) for x in open(d + "/llm_ledger.jsonl") if x.strip()]
    rep = [x["meta"] for x in L if x["meta"].get("mode") == "repair"]
    by_key = {(m["ticker"], m["as_of"]) for m in rep}
    by_cid = {c for m in rep for c in key2cid[(m["ticker"], m["as_of"])]}
    print(a, "cases", len(R), "dup (ticker,as_of)", dups, "tickers dup", [t for t, n in Counter(r["ticker"] for r in R).items() if n > 1],
          "repair calls", len(rep), "triggered by key", len(by_key), "by case_id", len(by_cid))
