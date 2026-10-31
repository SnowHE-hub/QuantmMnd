"""U7 事后改进（U7Q8n）：把 A1 适配器合进“nf4 反量化后的底座”，而不是 bf16 原始底座.

原因（U7Q8 判定后的诊断）：D2 是 QLoRA，训练时底座是 4-bit nf4，D2R2 推理也是 nf4 底座 + LoRA。
U7Q8 把适配器合进了 bf16 原始底座，等于换了一个底座：首轮输出的校验失败明显多于 D2R2（修复轮 22/40 vs 3/40）。
这里先按 x4_cloud.load_model 的同一套 BitsAndBytesConfig（nf4、double quant、bf16 计算）量化底座，
把每个 Linear4bit 的权重反量化成 bf16（就是 D2R2 前向时实际用到的权重），写回 bf16 模型，再合并 LoRA。
其余（嵌入层、norm、线性注意力的 A_log / dt_bias / conv1d 等未量化的参数）与 nf4 加载时相同，本来就是 bf16。
"""
import json
import shutil
import sys
import time
from pathlib import Path

import bitsandbytes as bnb
import torch
import transformers
from peft import PeftModel

BASE = Path("/mnt/d/RAGScope_Runtime/models/Qwen3.5-2B/15852e8c16360a2fea060d615a32b45270f8a8fc")
ADAPTER = Path("/home/lenovo/projects/quantmind/data/line_a_v2/p4/t054_d2/adapter_a1")
OUT = Path(sys.argv[1])

t0 = time.time()
OUT.mkdir(parents=True, exist_ok=True)
cfg = transformers.AutoConfig.from_pretrained(BASE)
loader = getattr(transformers, cfg.architectures[0])
q4 = loader.from_pretrained(BASE, dtype=torch.bfloat16, device_map={"": 0}, quantization_config=transformers.BitsAndBytesConfig(
    load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_use_double_quant=True, bnb_4bit_compute_dtype=torch.bfloat16))
print("nf4 loaded", f"{torch.cuda.memory_allocated() / 2**30:.2f} GiB", flush=True)
model = loader.from_pretrained(BASE, dtype=torch.bfloat16, device_map={"": 0})
print("bf16 loaded", f"{torch.cuda.memory_allocated() / 2**30:.2f} GiB", flush=True)
mods = dict(model.named_modules())
n = 0
maxdiff = 0.0
with torch.no_grad():
    for name, m in q4.named_modules():
        if isinstance(m, bnb.nn.Linear4bit):
            w = bnb.functional.dequantize_4bit(m.weight.data, m.weight.quant_state).to(torch.bfloat16)
            tgt = mods[name]
            assert tgt.weight.shape == w.shape, (name, tgt.weight.shape, w.shape)
            maxdiff = max(maxdiff, float((tgt.weight.float() - w.float()).abs().max()))
            tgt.weight.copy_(w)
            n += 1
del q4
torch.cuda.empty_cache()
print("dequantized linears", n, "max |bf16 - nf4|", maxdiff, flush=True)
pm = PeftModel.from_pretrained(model, str(ADAPTER), adapter_name="a1")
n_lora = sum(1 for k, _ in pm.named_modules() if k.endswith(".lora_A"))
merged = pm.merge_and_unload()
merged.eval()
merged.save_pretrained(OUT, max_shard_size="1GB", safe_serialization=True)
for f in ("tokenizer.json", "tokenizer_config.json", "vocab.json", "merges.txt", "chat_template.jinja",
          "preprocessor_config.json", "video_preprocessor_config.json", "LICENSE"):
    if (BASE / f).exists():
        shutil.copy2(BASE / f, OUT / f)
info = {"base": str(BASE), "base_weights": "nf4 (double quant) dequantized to bf16 for every Linear4bit", "n_dequantized": n,
        "adapter": str(ADAPTER), "lora_modules": n_lora, "secs": round(time.time() - t0, 1),
        "peak_gpu_gib": round(torch.cuda.max_memory_allocated() / 2**30, 2), "transformers": transformers.__version__,
        "bitsandbytes": bnb.__version__, "max_abs_diff_bf16_vs_nf4_dequant": maxdiff}
(OUT / "u7_merge_info.json").write_text(json.dumps(info, indent=1))
print("done", info, flush=True)
