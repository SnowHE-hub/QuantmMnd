"""scripts/line_a/t054_d3/smoke_tiny.py — d3_cloud.py 的本机冒烟测试（不是训练，不产生任何可用的权重）.

本机没有 2B 的 bf16 底座权重，也没有 A100。这里用同一个模型类（Qwen3_5ForConditionalGeneration）、同一个分词器和模板，
但把宽度和层数缩到很小、权重随机初始化，在本机显卡上把 d3_cloud 的整条流程真跑一遍：
分词核对 → 预检（含“不开梯度检查点显存不足 → 自动打开”的分支）→ 训练（每步强制暂停再续训）→ 合并 → 曲线 → 清单。
数据是训练集前 6 条、开发集前 2 条（真实长度，约 1 万 token）。验证的是控制流和接口（core.model / core.lm_head、
LoRA 目标、断点续训、合并与 sha256 核对），不是数值效果。

用法：python smoke_tiny.py <工作目录>
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "colab"))
SNAP = Path("/home/lenovo/.cache/huggingface/hub/models--Qwen--Qwen3.5-2B/snapshots/15852e8c16360a2fea060d615a32b45270f8a8fc")


def tiny_snapshot(dst: Path) -> None:
    import torch
    import transformers
    if (dst / "model.safetensors").exists():
        return
    dst.mkdir(parents=True, exist_ok=True)
    for f in SNAP.iterdir():
        if f.is_file() and not f.name.startswith("model.safetensors") and f.name != "config.json":
            shutil.copy2(f, dst / f.name)
    c = json.loads((SNAP / "config.json").read_text())
    t = c["text_config"]
    t.update(hidden_size=128, intermediate_size=256, num_hidden_layers=4,
             layer_types=["linear_attention", "linear_attention", "linear_attention", "full_attention"],
             num_attention_heads=2, num_key_value_heads=1, linear_num_key_heads=2, linear_num_value_heads=2)
    c["vision_config"].update(depth=1, hidden_size=64, intermediate_size=128, num_heads=4, out_hidden_size=128)
    (dst / "config.json").write_text(json.dumps(c, indent=1))
    cfg = transformers.AutoConfig.from_pretrained(str(dst))
    torch.manual_seed(0)
    m = getattr(transformers, cfg.architectures[0])(cfg).to(torch.bfloat16)
    m.save_pretrained(dst, safe_serialization=True)
    print("tiny model params (M):", round(sum(p.numel() for p in m.parameters()) / 1e6, 1))


def main() -> None:
    import torch
    work = Path(sys.argv[1])
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    snap, pack = work / "tiny_snap", work / "pack"
    tiny_snapshot(snap)
    subprocess.run([sys.executable, str(HERE / "d3_pack.py"), "--out", str(pack), "--copy", "--limit-train", "6", "--limit-dev", "2"],
                   check=True, stdout=subprocess.DEVNULL)
    import d3_cloud as dc
    dc._snapshot = lambda cfg, hf_cache, tokenizer_only=False: snap          # 不联网：底座换成本机的小模型
    dc.ARMS["d3a"] = dict(dc.ARMS["d3a"], accum=2)                           # 6 条 × 2 个 epoch ÷ 2 = 6 步
    res = {}
    dc.env_report(work / "outA")
    # A：正常路径；每一步之后强制暂停，再续训，直到完成
    dc.check_tokens(pack, "d3a", work)
    pf = dc.preflight(pack, "d3a", work, work / "outA")
    calls, stt = 0, None
    while stt != "done":
        stt = dc.train(pack, "d3a", work, work / "outA", max_hours=1e-9, ckpt_every=2)
        calls += 1
        assert calls < 20, "train never finishes"
    dc.merge("d3a", work, work / "outA", tmp=work / "merge_tmp")
    dc.curves("d3a", work / "outA")
    files = dc.finalize("d3a", work / "outA")
    infoA = json.loads((work / "outA/d3a/train_info.json").read_text())
    res["A"] = {"preflight_grad_ckpt": pf["grad_ckpt"], "abs_diff": pf["abs_diff"], "lora_modules": pf["lora_modules"],
                "train_calls": calls, "resumes": infoA["resumes"], "steps": infoA["steps"], "dev_loss": infoA["dev_loss"],
                "files": sorted(files)}
    assert infoA["steps"] == 6 and infoA["resumes"] == calls - 1 and pf["abs_diff"] <= 5e-3
    # B：不中断跑一遍，和 A 的开发集损失比（续训不要求逐位相同，但应当很接近）
    dc.preflight(pack, "d3a", work, work / "outB")
    assert dc.train(pack, "d3a", work, work / "outB", ckpt_every=2) == "done"
    infoB = json.loads((work / "outB/d3a/train_info.json").read_text())
    res["B"] = {"resumes": infoB["resumes"], "dev_loss": infoB["dev_loss"],
                "max_abs_dev_loss_diff_vs_A": max(abs(infoA["dev_loss"][k] - infoB["dev_loss"][k]) for k in infoA["dev_loss"])}
    assert infoB["resumes"] == 0 and res["B"]["max_abs_dev_loss_diff_vs_A"] < 0.02
    # C：预检时“不开梯度检查点”显存不足 → 自动打开梯度检查点；训练中途再模拟一次显存不足的续跑分支
    real_probe = dc._probe

    def fake_probe(pack_, arm, hf, man, gc_on):
        if not gc_on:
            raise torch.OutOfMemoryError("simulated")
        return real_probe(pack_, arm, hf, man, gc_on)
    dc._probe = fake_probe
    pfC = dc.preflight(pack, "d3a", work, work / "outC")
    dc._probe = real_probe
    assert pfC["grad_ckpt"] is True and pfC["tried"][0]["result"] == "OOM"
    assert dc.run_arm(pack, "d3a", work, work / "outC", tmp=work / "merge_tmp") == "done"
    infoC = json.loads((work / "outC/d3a/train_info.json").read_text())
    res["C"] = {"grad_ckpt": infoC["grad_ckpt"], "dev_loss": infoC["dev_loss"],
                "max_abs_dev_loss_diff_vs_B": max(abs(infoC["dev_loss"][k] - infoB["dev_loss"][k]) for k in infoB["dev_loss"])}
    # D：合并后的权重 = 底座 + 适配器？在一条开发样本上比损失
    import transformers
    from peft import PeftModel
    man = dc.verify_pack(pack, quiet=True)
    cfg = dc.ARMS["d3a"]
    base, tok, _ = dc.load_base(cfg, work)
    pm = PeftModel.from_pretrained(base, str(work / "outA/d3a/adapter_best"))
    ids, n = dc._encode_split(tok, pack, "dev.jsonl", man, cfg["max_len"])[0]
    ids, n = ids[-1536:], 1536 - min(512, len(ids) - n)        # 短序列：整段 logits 放不进 8 GB
    pm.eval()
    with torch.no_grad():
        la = float(dc._losses(pm, cfg)[1](ids, n))
    del pm, base
    dc._free()
    mcfg = transformers.AutoConfig.from_pretrained(str(work / "outA/d3a/merged_hf"))
    mm = getattr(transformers, mcfg.architectures[0]).from_pretrained(str(work / "outA/d3a/merged_hf"), dtype=torch.bfloat16,
                                                                       device_map={"": 0})
    mm.eval()
    x = torch.tensor([ids], device=mm.device)
    lab = x.clone()
    lab[0, :n] = -100
    with torch.no_grad(), torch.autocast("cuda", dtype=torch.bfloat16):
        lm = float(mm(input_ids=x, labels=lab).loss.float())
    res["D"] = {"loss_base_plus_adapter": round(la, 5), "loss_merged": round(lm, 5), "abs_diff": round(abs(la - lm), 5)}
    assert abs(la - lm) < 0.05
    dc.status(work / "outA")
    print("SMOKE_OK", json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main()
