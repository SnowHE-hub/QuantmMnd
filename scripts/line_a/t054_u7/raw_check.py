"""U7 预检：/completion 原始续写（不经聊天解析），看模型自己是否生成了 <think> 块。不涉及任何留出集。"""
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
r = post("/completion", {"prompt": hf, "n_predict": 200, "temperature": 0, "repeat_penalty": 1.05, "repeat_last_n": 32768,
                         "return_tokens": True})
print(repr(r["content"][:300]))
print(r.get("tokens", [])[:8], r.get("stop_type"), r.get("stopping_word"))
for t in ("<think>", "</think>", "<|im_end|>", "<|endoftext|>"):
    print(t, tok.convert_tokens_to_ids(t), t in tok.all_special_tokens)
