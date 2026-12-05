"""scripts/line_a/t054_d3/d3_devloss.py — 合并权重的功能核对（T-054 D3 预登记补充 1，Judge P2-2；只作描述，不设门槛）.

在本机 GPU 上用 bf16 算一个模型目录在开发集（40 条）上的平均损失，算法与训练时 dev_loss() 相同：
只对回答计损失，第 t 个位置预测第 t+1 个 token，lm_head 按 loss_chunk 分块，样本超过 max_len 的跳过（与训练相同）。
渲染 + 分词沿用 colab/d3_cloud.py 的 encode 与 _encode_split（逐条与题包 manifest 核对，有一条不同就停）。

用法（qm-gpu 环境）：
    python d3_devloss.py --model <merged_hf 或底座快照目录> --pack <题包目录> --label <名字> --out <json>
题包目录必须能通过 manifest 核对（verify_pack）；manifest 的 sha256 必须等于预登记的值。
不读任何留出集；不调用任何外部服务。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "colab"))
import d3_cloud as dc  # noqa: E402

MANIFEST_SHA = "32aa9f390591a9a28da2747880eed8d67677fc2bdce12306f197fb5ce1ca5960"   # 预登记第 2 节


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", type=Path, required=True)
    ap.add_argument("--pack", type=Path, required=True)
    ap.add_argument("--label", required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    import torch
    import transformers
    from torch.nn.functional import cross_entropy

    man = dc.verify_pack(a.pack, quiet=True)
    got = hashlib.sha256((a.pack / "manifest.json").read_bytes()).hexdigest()
    if got != MANIFEST_SHA:
        raise SystemExit(f"manifest sha256 {got} != pre-registered {MANIFEST_SHA}")
    cfg = dc.D2                                         # max_len 与 loss_chunk 三个臂相同
    tok = transformers.AutoTokenizer.from_pretrained(str(a.model))
    dev = dc._encode_split(tok, a.pack, "dev.jsonl", man, cfg["max_len"])
    c = transformers.AutoConfig.from_pretrained(str(a.model))
    arch = (c.architectures or ["AutoModelForCausalLM"])[0]
    loader = getattr(transformers, arch, None) or transformers.AutoModelForCausalLM
    model = loader.from_pretrained(str(a.model), dtype=torch.bfloat16, device_map={"": 0}, attn_implementation="sdpa")
    model.eval()
    k = cfg["loss_chunk"]
    t0, vals = time.time(), []
    torch.cuda.reset_peak_memory_stats()
    with torch.no_grad():
        for ids, n in dev:
            x = torch.tensor([ids], device=model.device)
            with torch.autocast(device_type="cuda", dtype=torch.bfloat16):
                h = model.model(input_ids=x).last_hidden_state[0, n - 1:-1]
            y = x[0, n:]
            s = 0.0
            for i in range(0, len(y), k):
                with torch.autocast(device_type="cuda", dtype=torch.bfloat16):
                    z = model.lm_head(h[i:i + k])
                s += float(cross_entropy(z.float(), y[i:i + k], reduction="sum"))
            vals.append(s / len(y))
    rec = {"label": a.label, "model_dir": str(a.model), "arch": arch, "utc": datetime.now(UTC).isoformat(timespec="seconds"),
           "n_dev": len(vals), "dev_loss": sum(vals) / len(vals), "per_case": [round(v, 6) for v in vals],
           "secs": round(time.time() - t0, 1), "peak_gib": round(torch.cuda.max_memory_allocated() / 2**30, 2),
           "torch": torch.__version__, "transformers": transformers.__version__, "manifest_sha256": got}
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k2: rec[k2] for k2 in ("label", "n_dev", "dev_loss", "secs", "peak_gib")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
