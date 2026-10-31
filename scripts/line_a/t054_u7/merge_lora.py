"""U7 第 1 步：把 D2 的 A1 适配器（p4/t054_d2/adapter_a1）合进 Qwen3.5-2B 的 bf16 底座，存成 HF 格式，供 convert_hf_to_gguf.py 用.

在显卡上合并（WSL 内存只有约 5 GB）；按 1 GB 分片保存，CPU 侧峰值约一个分片。
注意：D2 训练时底座是 4-bit nf4（QLoRA），D2R2 推理时也是 4-bit 底座 + LoRA。这里合进的是 bf16 原始底座，
数值上与 D2R2 不同（这正是 U7 要量的差异之一），在 T-054 的 U7 预登记里写明。
"""
import json
import shutil
import sys
import time
from pathlib import Path

import torch
import transformers
from peft import PeftModel

BASE = Path("/mnt/d/RAGScope_Runtime/models/Qwen3.5-2B/15852e8c16360a2fea060d615a32b45270f8a8fc")
ADAPTER = Path("/home/lenovo/projects/quantmind/data/line_a_v2/p4/t054_d2/adapter_a1")
OUT = Path(sys.argv[1])

t0 = time.time()
OUT.mkdir(parents=True, exist_ok=True)
print("transformers", transformers.__version__, "torch", torch.__version__, flush=True)
cfg = transformers.AutoConfig.from_pretrained(BASE)
arch = cfg.architectures[0]
loader = getattr(transformers, arch)
model = loader.from_pretrained(BASE, dtype=torch.bfloat16, device_map={"": 0})
print("loaded", type(model).__name__, f"{torch.cuda.max_memory_allocated() / 2**30:.2f} GiB", flush=True)
pm = PeftModel.from_pretrained(model, str(ADAPTER), adapter_name="a1")
n_lora = sum(1 for n, _ in pm.named_modules() if n.endswith(".lora_A"))
print("lora modules", n_lora, flush=True)
merged = pm.merge_and_unload()
merged.eval()
merged.save_pretrained(OUT, max_shard_size="1GB", safe_serialization=True)
for f in ("tokenizer.json", "tokenizer_config.json", "vocab.json", "merges.txt", "chat_template.jinja",
          "preprocessor_config.json", "video_preprocessor_config.json", "LICENSE"):
    if (BASE / f).exists():
        shutil.copy2(BASE / f, OUT / f)
for f in ("generation_config.json",):
    if (BASE / f).exists():
        shutil.copy2(BASE / f, OUT / f)
info = {"base": str(BASE), "adapter": str(ADAPTER), "lora_modules": n_lora, "dtype": "bfloat16",
        "transformers": transformers.__version__, "secs": round(time.time() - t0, 1),
        "peak_gpu_gib": round(torch.cuda.max_memory_allocated() / 2**30, 2)}
(OUT / "u7_merge_info.json").write_text(json.dumps(info, indent=1))
print("done", info, flush=True)
