"""U7：汇总某一组的 llm_ledger 与 results 的耗时、token 数（描述用）。用法：python ledger_stats.py <eval_dir>"""
import json
import statistics as s
import sys
from collections import Counter
from pathlib import Path

d = Path(sys.argv[1])
L = [json.loads(x) for x in open(d / "llm_ledger.jsonl") if x.strip()]
L = [x for x in L if not x.get("cached")]
pt = [x["usage"].get("prompt_tokens", 0) for x in L]
ct = [x["usage"].get("completion_tokens", 0) for x in L]
lat = [x["latency_s"] for x in L]
R = [json.loads(x) for x in open(d / "results.jsonl") if x.strip()]
sec = [r["secs"] for r in R]
print(json.dumps({
    "calls": len(L), "prompt_tok_median": s.median(pt), "prompt_tok_max": max(pt),
    "completion_tok_median": s.median(ct), "completion_tok_max": max(ct),
    "call_latency_median": s.median(lat), "gen_tok_per_s_overall": sum(ct) / max(1e-9, sum(lat)),
    "finish": dict(Counter(x["finish_reason"] for x in L)),
    "cases": len(R), "case_secs_median": s.median(sec), "case_secs_mean": s.mean(sec),
    "case_secs_min": min(sec), "case_secs_max": max(sec),
}, ensure_ascii=False, indent=1))
