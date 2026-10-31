"""Judge N4：把 nf4 反量化合并的信息（含 max |bf16 - nf4|）写成 GGUF 旁边的 merge_info.json.

原来的 u7_merge_info.json 在 _intermediate/merged_hf_nf4deq/ 里，该目录已不在（中间权重已被删除），
所以按 qm-u7mergen 单元的日志重建，放到 GGUF 旁边。"""
import ast
import json
import re

LOG = "/home/lenovo/t030_scratch/logs/capped/u7mergen.log"
OUT = "/mnt/d/LocalLLM/models/t054_u7/t054_d2_a1_nf4deq_q8_0.merge_info.json"
txt = open(LOG, errors="replace").read()
m = re.search(r"dequantized linears (\d+) max \|bf16 - nf4\| ([0-9.eE-]+)", txt)
d = re.search(r"^done (\{.*\})$", txt, re.M)
info = ast.literal_eval(d.group(1))
info["max_abs_diff_bf16_vs_nf4_dequant"] = float(m.group(2))
info["note"] = ("rebuilt from qm-u7mergen log on 2026-11-01 (Judge N4); the original u7_merge_info.json lived in "
                "_intermediate/merged_hf_nf4deq/, which no longer exists")
json.dump(info, open(OUT, "w"), indent=1)
print(json.dumps(info, indent=1))
