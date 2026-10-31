"""U7 预检：llama-server 的聊天模板渲染和分词是否与 HF（local2b_server 的做法）一致。不涉及任何留出集。"""
import json
import subprocess

import transformers

CURL = "/mnt/c/Windows/System32/curl.exe"
BASE = "/mnt/d/RAGScope_Runtime/models/Qwen3.5-2B/15852e8c16360a2fea060d615a32b45270f8a8fc"


def post(path, body):
    p = subprocess.run([CURL, "-sS", "-H", "Content-Type: application/json", "--data-binary", "@-",
                        "http://127.0.0.1:8093" + path], input=json.dumps(body).encode(), capture_output=True)
    return json.loads(p.stdout)


tok = transformers.AutoTokenizer.from_pretrained(BASE)
msgs = [{"role": "system", "content": "你是财务事实抽取助手。只输出 JSON。"},
        {"role": "user", "content": "600519.SH 2024Q1 营业收入 46,484,810,000 元（464.85 亿），同比 +18.0%。写出声明。"}]
hf = tok.apply_chat_template(msgs, tokenize=False, add_generation_prompt=True, enable_thinking=False)
ll = post("/apply-template", {"messages": msgs, "chat_template_kwargs": {"enable_thinking": False}})["prompt"]
print("template equal:", hf == ll)
if hf != ll:
    print(repr(hf[-200:]))
    print(repr(ll[-200:]))
ids_hf = tok(hf, add_special_tokens=False)["input_ids"]
ids_ll = post("/tokenize", {"content": hf, "add_special": False, "parse_special": True})["tokens"]
print("tokens equal:", ids_hf == ids_ll, len(ids_hf), len(ids_ll))
r = post("/v1/chat/completions", {"messages": msgs, "max_tokens": 200, "chat_template_kwargs": {"enable_thinking": False},
                                  "temperature": 0, "repeat_penalty": 1.05, "repeat_last_n": 32768})
print(r["choices"][0]["finish_reason"], repr(r["choices"][0]["message"]["content"][:400]))
print(r.get("timings"))
