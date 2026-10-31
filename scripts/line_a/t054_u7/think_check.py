"""Judge N6：各组缓存里是否出现过思考内容（HF 的 content 里有 <think>，或 llama-server 返回了非空 reasoning）。"""
import glob
import json

for name, d in (("D2R2", "/home/lenovo/projects/quantmind/data/line_a_v2/eval/t054_D2R2_holdout7"),
                ("U7Q8", "/home/lenovo/c3_scratch/u7/eval/t054_U7Q8_holdout7"),
                ("U7Q8n", "/home/lenovo/c3_scratch/u7/eval/t054_U7Q8n_holdout7")):
    n = think = reason = 0
    for p in glob.glob(d + "/_llm_cache/*.json"):
        r = json.load(open(p))
        n += 1
        think += "<think>" in r.get("content", "") or "</think>" in r.get("content", "")
        reason += bool(r.get("reasoning"))
    print(name, "calls", n, "content_has_think", think, "nonempty_reasoning", reason)
