"""U7 预检：D2R2 的 HF 输出结尾（HF 只以 <|endoftext|> 248044 为结束符，<|im_end|> 之后是否还有内容）。"""
import glob
import json
import sys

import transformers

tok = transformers.AutoTokenizer.from_pretrained("/mnt/d/RAGScope_Runtime/models/Qwen3.5-2B/15852e8c16360a2fea060d615a32b45270f8a8fc")
n = 0
odd = 0
diffs = []
for p in glob.glob(sys.argv[1] + "/_llm_cache/*.json"):
    d = json.load(open(p))
    c = d["content"]
    n += 1
    ntok = len(tok(c, add_special_tokens=False)["input_ids"])
    diffs.append(d["usage"]["completion_tokens"] - ntok)
    if not c.rstrip().endswith("}"):
        odd += 1
        print("TAIL", repr(c[-150:]))
print("n", n, "not ending with }", odd)
from collections import Counter
print("completion_tokens - retokenized content:", Counter(diffs).most_common(8))
