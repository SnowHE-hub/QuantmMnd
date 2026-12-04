"""d3_cloud.py — T-054 D3：在 A100 上用 bf16 全精度底座重训 A1 适配器（Colab 运行器，自包含）.

与 D2（scripts/line_a/t054_d2_train.py）的关系：
- 数据、消息构造、损失（只对回答 token 计平均交叉熵，分块算 logits）、学习率曲线、梯度裁剪、样本顺序的生成方式都照搬 D2；
- 不同处：底座不做 nf4 量化（bf16 全精度）、不走 prepare_model_for_kbit_training、默认不开梯度检查点（显存不够时自动打开）、
  固定 torch 随机种子、可断点续训、每一步都记日志。臂 d3a 的超参与 D2 逐项相同；d3b / d3c 见 ARMS。
- 自包含：只依赖 torch / transformers / peft / safetensors / huggingface_hub，不 import quantmind。
  题包先核对 sha256；分词结果与本机逐条核对（token 数与 ids 的 sha256）；每一步都可重入，重跑会跳过已完成的部分。

用法（notebook 里）：
    import d3_cloud as dc
    dc.env_report(OUT)                  # 记录环境；版本与钉住的不同就停
    dc.run_arm(PACK, "d3a", HF, OUT)    # 分词核对 → 预检 → 训练（可续训）→ 合并 → 曲线与产物清单
    dc.status(OUT)

每臂产物（OUT/<臂>/）：preflight.json、train_log.jsonl、loss_curve.csv / .png、ckpt/（断点，只留最近 2 个）、
adapter_best/（LoRA 适配器）、train_info.json、merged_hf/（合并后的 bf16 safetensors + 分词器 + merge_info.json）、
FILES.sha256.json（本臂要下载的文件清单与 sha256）。

不做的事：不读任何留出集、不调用任何外部 API、不上传任何东西、不读 OUT / PACK 以外的 Drive 路径；
只从 Hugging Face 下载公开底座（repo 与 revision 写死）。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import random
import shutil
import time
from pathlib import Path

os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")

VERSION = "d3-2026-12-04"
# 钉住的依赖版本（requirements_colab.txt 同一份；对齐本机 qm-gpu 环境）。torch 用 Colab 自带的，只记录。
PINS = {"transformers": "5.8.0", "peft": "0.19.1", "accelerate": "1.13.0", "tokenizers": "0.22.2", "safetensors": "0.7.0"}
# 底座：repo 与 revision 都写死（T-054 D3 预登记）。
BASES = {"q35-2b": ("Qwen/Qwen3.5-2B", "15852e8c16360a2fea060d615a32b45270f8a8fc"),
         "q35-4b": ("Qwen/Qwen3.5-4B", "851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a")}
# D2 的训练超参（t054_d2_train.py 的 CFG；adapter_a1/train_info.json 里同一份）
D2 = {"lr": 1e-4, "r": 16, "alpha": 32, "dropout": 0.05, "epochs": 2, "accum": 8, "max_len": 14000, "seed": 20261033,
      "loss_chunk": 256}
ARMS = {
    "d3a": dict(D2, base="q35-2b"),                               # 只换底座精度：其余与 D2 相同
    "d3b": dict(D2, base="q35-2b", r=32, alpha=64, epochs=4),     # 加容量、加步数；按开发集损失取最好的 epoch
    "d3c": dict(D2, base="q35-4b"),                               # 4B 底座，探索；超参同 D2
}
SKIP = ("vision", "visual", "image", "lm_head", "embed", "merger")   # 与 x4_cloud._lora_targets 相同
VRAM_HEADROOM = 0.90        # 预检：不开梯度检查点时，最长样本的显存峰值超过显存的 90% 就改为打开


# ------------------------------------------------------------------ 工具
def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _ids_sha(ids: list[int]) -> str:
    return hashlib.sha256(b"".join(int(i).to_bytes(4, "little") for i in ids)).hexdigest()


def _utc() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _log(run: Path, rec: dict, echo: bool = True) -> None:
    rec = {"utc": _utc()} | rec
    if echo:
        print(json.dumps(rec, ensure_ascii=False), flush=True)
    with open(run / "train_log.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _write_json(p: Path, obj) -> None:
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def verify_pack(pack: str | Path, quiet: bool = False) -> dict:
    """题包的每个文件按 manifest 核对大小与 sha256；不一致直接停。"""
    pack = Path(pack)
    man = json.loads((pack / "manifest.json").read_text(encoding="utf-8"))
    for name, meta in man["files"].items():
        p = pack / name
        if not p.exists():
            raise SystemExit(f"pack: missing {name}")
        if p.stat().st_size != meta["bytes"] or _sha(p) != meta["sha256"]:
            raise SystemExit(f"pack: {name} does not match the manifest (size or sha256)")
    if not quiet:
        print("pack ok:", {k: v["rows"] for k, v in man["files"].items()}, "| manifest sha256", _sha(pack / "manifest.json"))
    return man


def _rows(pack: Path, name: str) -> list[dict]:
    return [json.loads(x) for x in (pack / name).read_text(encoding="utf-8").splitlines() if x.strip()]


def env_report(out: str | Path, strict: bool = True) -> dict:
    """记录环境。strict：钉住的包版本不符、fla 没装上、没有显卡，都直接停（不换版本继续）。"""
    import importlib.metadata as md

    import torch
    d: dict = {"runner": VERSION, "torch": torch.__version__, "cuda": torch.version.cuda}
    for k in (*PINS, "einops", "flash-linear-attention", "fla-core", "huggingface_hub", "numpy"):
        try:
            d[k] = md.version(k)
        except md.PackageNotFoundError:
            d[k] = "MISSING"
    ok = torch.cuda.is_available()
    d["gpu"] = torch.cuda.get_device_name(0) if ok else None
    d["gpu_gib"] = round(torch.cuda.get_device_properties(0).total_memory / 2**30, 1) if ok else None
    Path(out).mkdir(parents=True, exist_ok=True)
    _write_json(Path(out) / "env.json", d)
    print(d)
    bad = [f"{k}: 需要 {v}，实际 {d[k]}" for k, v in PINS.items() if d[k] != v]
    bad += [f"{k} 没装上" for k in ("flash-linear-attention", "fla-core", "einops") if d[k] == "MISSING"]
    if not ok:
        bad.append("没有显卡（运行时类型要选 A100）")
    if bad and strict:
        raise SystemExit("环境与钉住的版本不符，停下来报告，不要换版本继续：\n  " + "\n  ".join(bad))
    return d


# ------------------------------------------------------------------ 模型与数据
def _snapshot(cfg: dict, hf_cache: str | Path, tokenizer_only: bool = False) -> Path:
    """把底座（或只把分词器）按写死的 revision 下载到 hf_cache，返回快照目录。"""
    from huggingface_hub import snapshot_download
    repo, rev = BASES[cfg["base"]]
    pats = ["tokenizer*", "vocab.json", "merges.txt", "chat_template*", "config.json"] if tokenizer_only else None
    return Path(snapshot_download(repo, revision=rev, cache_dir=str(hf_cache), allow_patterns=pats))


def _base_files(snap: Path) -> dict:
    return {p.name: {"bytes": p.stat().st_size, "sha256": _sha(p)} for p in sorted(snap.iterdir())
            if p.is_file() and p.suffix in (".safetensors", ".json", ".jinja", ".txt")}


def load_base(cfg: dict, hf_cache: str | Path):
    import torch
    import transformers
    repo, rev = BASES[cfg["base"]]
    snap = _snapshot(cfg, hf_cache)
    tok = transformers.AutoTokenizer.from_pretrained(str(snap))
    c = transformers.AutoConfig.from_pretrained(str(snap))
    arch = (c.architectures or ["AutoModelForCausalLM"])[0]
    loader = getattr(transformers, arch, None) or transformers.AutoModelForCausalLM
    model = None
    for attn in ("sdpa", "eager"):
        try:
            model = loader.from_pretrained(str(snap), dtype=torch.bfloat16, device_map={"": 0}, attn_implementation=attn)
            break
        except Exception as e:  # noqa: BLE001
            if attn == "eager" or "out of memory" in str(e).lower():
                raise
    return model, tok, {"repo": repo, "revision": rev, "arch": arch, "snapshot": str(snap)}


def encode(tok, msgs: list[dict], tgt: str) -> tuple[list[int], int]:
    """与 t054_d2_train.encode 相同。"""
    kw = {"tokenize": False, "enable_thinking": False}
    prompt = tok.apply_chat_template(msgs, add_generation_prompt=True, **kw)
    full = tok.apply_chat_template(msgs + [{"role": "assistant", "content": tgt}], add_generation_prompt=False, **kw)
    return tok.encode(full, add_special_tokens=False), len(tok.encode(prompt, add_special_tokens=False))


def _encode_split(tok, pack: Path, name: str, man: dict, max_len: int) -> list[tuple[list[int], int]]:
    """渲染 + 分词，并与本机 manifest 逐条核对（token 数、提示 token 数、ids 的 sha256）。有一条不同就停。
    manifest 是用 2B 的分词器建的；4B 臂（d3c）用 4B 自带的分词器，同样必须逐条相同，否则这个臂不训练。"""
    ref = man["tokens"][name]
    out, bad = [], []
    for r in _rows(pack, name):
        ids, n = encode(tok, r["messages"], r["target"])
        m = ref[r["case_id"]]
        if (len(ids), n, _ids_sha(ids)) != (m["n_full"], m["n_prompt"], m["ids_sha256"]):
            bad.append(r["case_id"])
        if len(ids) <= max_len:
            out.append((ids, n))
    if bad:
        raise SystemExit(f"{name}: {len(bad)} 条的分词结果与本机不同（模板或分词器不一致），例如 {bad[:3]}；这个臂不训练")
    return out


def check_tokens(pack: str | Path, arm: str, hf_cache: str | Path) -> None:
    """只下载分词器，核对云端渲染 + 分词与本机 manifest 逐条相同。"""
    import transformers
    pack, cfg = Path(pack), ARMS[arm]
    man = verify_pack(pack, quiet=True)
    tok = transformers.AutoTokenizer.from_pretrained(str(_snapshot(cfg, hf_cache, tokenizer_only=True)))
    for name in ("train.jsonl", "dev.jsonl"):
        enc = _encode_split(tok, pack, name, man, cfg["max_len"])
        print(arm, name, "tokens ok:", len(enc), "rows, max tokens", max(len(e[0]) for e in enc))


def _lora_targets(model) -> list[str]:
    import torch
    names = [n for n, m in model.named_modules()
             if isinstance(m, torch.nn.Linear) and not any(k in n.lower() for k in SKIP)]
    if not names:
        raise SystemExit("no Linear modules found for LoRA")
    return sorted(names)


def _build(arm: str, hf_cache, grad_ckpt: bool):
    import torch
    from peft import LoraConfig, get_peft_model
    cfg = ARMS[arm]
    torch.manual_seed(cfg["seed"])                      # D2 没有固定 torch 种子（LoRA 初始化与 dropout）；D3 固定
    model, tok, base = load_base(cfg, hf_cache)
    for p in model.parameters():
        p.requires_grad_(False)
    model = get_peft_model(model, LoraConfig(r=cfg["r"], lora_alpha=cfg["alpha"], lora_dropout=cfg["dropout"],
                                             target_modules=_lora_targets(model), bias="none", task_type="CAUSAL_LM"))
    for p in model.parameters():                        # LoRA 权重与优化器状态用 fp32（与 D2 相同）；底座保持 bf16
        if p.requires_grad and p.dtype != torch.float32:
            p.data = p.data.float()
    model.config.use_cache = False
    if grad_ckpt:
        model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": True})
        model.enable_input_require_grads()
    return model, tok, base


def _losses(model, cfg: dict):
    """loss_of：与 D2 相同的分块损失；loss_ref：HF 自带损失（预检对拍用）。"""
    import torch
    from torch.nn.functional import cross_entropy
    from torch.utils.checkpoint import checkpoint
    core = model.get_base_model()
    amp = {"device_type": "cuda" if torch.cuda.is_available() else "cpu", "dtype": torch.bfloat16}

    def _ce(h, y):
        with torch.autocast(**amp):
            z = core.lm_head(h)
        return cross_entropy(z.float(), y, reduction="sum")

    def loss_of(ids, n_prompt):
        x = torch.tensor([ids], device=model.device)
        with torch.autocast(**amp):
            h = core.model(input_ids=x).last_hidden_state[0, n_prompt - 1:-1]   # 第 t 个位置预测第 t+1 个 token
        y = x[0, n_prompt:]
        k = cfg["loss_chunk"]
        return sum(checkpoint(_ce, h[s:s + k], y[s:s + k], use_reentrant=False) for s in range(0, len(y), k)) / len(y)

    def loss_ref(ids, n_prompt):
        x = torch.tensor([ids], device=model.device)
        labels = x.clone()
        labels[0, :n_prompt] = -100
        with torch.autocast(**amp):
            return model(input_ids=x, labels=labels).loss.float()

    return loss_of, loss_ref


def _free() -> None:
    import gc

    import torch
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def _peak_gib() -> float:
    import torch
    return round(torch.cuda.max_memory_allocated() / 2**30, 2) if torch.cuda.is_available() else 0.0


# ------------------------------------------------------------------ 预检
def _probe(pack: Path, arm: str, hf_cache, man: dict, grad_ckpt: bool) -> dict:
    import torch
    cfg = ARMS[arm]
    model, tok, base = _build(arm, hf_cache, grad_ckpt)
    enc = _encode_split(tok, pack, "train.jsonl", man, cfg["max_len"])
    dev = _encode_split(tok, pack, "dev.jsonl", man, cfg["max_len"])
    loss_of, loss_ref = _losses(model, cfg)
    ids, n = enc[0]
    short, n_s = ids[-1536:], 1536 - min(512, len(ids) - n)
    model.eval()
    with torch.no_grad():
        a, b = float(loss_of(short, n_s)), float(loss_ref(short, n_s))
    model.train()
    longest = max(enc, key=lambda e: len(e[0]))
    if torch.cuda.is_available():
        torch.cuda.reset_peak_memory_stats()
    t0 = time.time()
    loss_of(*longest).backward()
    if torch.cuda.is_available():
        torch.cuda.synchronize()
    secs = time.time() - t0
    n_pass = (len(enc) + len(dev)) * cfg["epochs"]
    total = torch.cuda.get_device_properties(0).total_memory / 2**30 if torch.cuda.is_available() else 0.0
    return {"arm": arm, "base": base, "grad_ckpt": grad_ckpt, "loss_chunked": round(a, 5), "loss_hf": round(b, 5),
            "abs_diff": round(abs(a - b), 6), "longest_tokens": len(longest[0]), "peak_gib": _peak_gib(),
            "gpu_gib": round(total, 1), "secs_longest": round(secs, 2), "eta_hours_upper": round(n_pass * secs / 3600, 2),
            "n_train": len(enc), "n_dev": len(dev),
            "trainable_params": sum(p.numel() for p in model.parameters() if p.requires_grad),
            "lora_modules": sum(1 for nm, _ in model.named_modules() if nm.endswith(".lora_A"))}


def preflight(pack: str | Path, arm: str, hf_cache: str | Path, out: str | Path) -> dict:
    """1) 短序列上分块损失与 HF 损失对拍（差 > 0.005 就停）；2) 最长样本一次前向 + 反向：显存峰值、耗时、全程时间上限。
    先试不开梯度检查点；显存不够（OOM）或峰值超过显存的 90%，就改为打开再测一次。结果写 preflight.json，train() 按它决定。"""
    import torch
    pack, run = Path(pack), Path(out) / arm
    run.mkdir(parents=True, exist_ok=True)
    if (run / "preflight.json").exists():
        res = json.loads((run / "preflight.json").read_text(encoding="utf-8"))
        print("PREFLIGHT (已有)", json.dumps(res, ensure_ascii=False))
        return res
    man = verify_pack(pack, quiet=True)
    res, tried = None, []
    for gc_on in (False, True):
        _free()
        r = None
        try:
            r = _probe(pack, arm, hf_cache, man, gc_on)
        except torch.OutOfMemoryError:
            pass
        _free()                                          # 在 except 块之外释放：块内异常还引用着模型所在的栈帧
        if r is None:
            tried.append({"grad_ckpt": gc_on, "result": "OOM"})
            print(f"preflight: OOM with grad_ckpt={gc_on}", flush=True)
            if gc_on:
                raise SystemExit("预检：打开梯度检查点后最长样本仍然显存不足，停下来报告")
            continue
        tried.append({"grad_ckpt": gc_on, "result": "ok", "peak_gib": r["peak_gib"], "secs_longest": r["secs_longest"]})
        if not gc_on and r["gpu_gib"] and r["peak_gib"] > VRAM_HEADROOM * r["gpu_gib"]:
            print(f"preflight: peak {r['peak_gib']} GiB > {VRAM_HEADROOM:.0%} of {r['gpu_gib']} GiB, retry with grad_ckpt", flush=True)
            continue
        res = r
        break
    res["tried"] = tried
    _write_json(run / "preflight.json", res)
    print("PREFLIGHT", json.dumps(res, ensure_ascii=False))
    if res["abs_diff"] > 5e-3:
        (run / "preflight.json").rename(run / "preflight.failed.json")
        raise SystemExit("preflight: chunked loss differs from the HF loss")
    return res


# ------------------------------------------------------------------ 断点
def _ckpts(run: Path) -> list[Path]:
    return sorted(d for d in (run / "ckpt").glob("step_*") if (d / "state.json").exists())


def _save_ckpt(run: Path, model, opt, sched, state: dict, keep: int = 2) -> None:
    import torch
    from peft import get_peft_model_state_dict
    from safetensors.torch import save_file
    d = run / "ckpt" / f"step_{state['step']:05d}"
    d.mkdir(parents=True, exist_ok=True)
    save_file({k: v.detach().cpu().contiguous() for k, v in get_peft_model_state_dict(model).items()}, str(d / "adapter.safetensors"))
    rng = {"torch_rng": torch.get_rng_state()}
    if torch.cuda.is_available():
        rng["cuda_rng"] = torch.cuda.get_rng_state_all()
    torch.save({"opt": opt.state_dict(), "sched": sched.state_dict(), **rng}, d / "optim.pt")
    _write_json(d / "state.json", state)                 # 最后写：有 state.json 才算完整的断点
    for old in _ckpts(run)[:-keep]:
        shutil.rmtree(old, ignore_errors=True)


def _load_ckpt(d: Path, model, opt, sched) -> dict:
    import torch
    from peft import set_peft_model_state_dict
    from safetensors.torch import load_file
    set_peft_model_state_dict(model, load_file(str(d / "adapter.safetensors")))
    s = torch.load(d / "optim.pt", map_location="cpu", weights_only=False)   # 只加载本次运行自己写的文件
    opt.load_state_dict(s["opt"])
    sched.load_state_dict(s["sched"])
    torch.set_rng_state(s["torch_rng"])
    if "cuda_rng" in s and torch.cuda.is_available():
        torch.cuda.set_rng_state_all(s["cuda_rng"])
    return json.loads((d / "state.json").read_text(encoding="utf-8"))


# ------------------------------------------------------------------ 训练
def train(pack: str | Path, arm: str, hf_cache: str | Path, out: str | Path, max_hours: float = 18.0, ckpt_every: int = 10) -> str:
    """可重入：已完成就直接返回 "done"；有断点就续训。
    - 到 max_hours：存断点后返回 "paused"，下次原样调用继续；
    - 训练中显存不足（预检没测到的情况）：把 preflight.json 改成打开梯度检查点，返回 "oom_retry"，原样重跑即从最近断点继续。
    续训不保证与不中断的运行逐位相同（CUDA 非确定性），train_info.json 记中断次数。"""
    import torch
    pack, cfg, run = Path(pack), ARMS[arm], Path(out) / arm
    run.mkdir(parents=True, exist_ok=True)
    if (run / "train_info.json").exists():
        print(arm, "already finished")
        return "done"
    man = verify_pack(pack, quiet=True)
    if not (run / "preflight.json").exists():
        raise SystemExit("先跑 preflight()")
    pf = json.loads((run / "preflight.json").read_text(encoding="utf-8"))
    model, tok, base = _build(arm, hf_cache, pf["grad_ckpt"])
    enc = _encode_split(tok, pack, "train.jsonl", man, cfg["max_len"])
    dev = _encode_split(tok, pack, "dev.jsonl", man, cfg["max_len"])
    loss_of, _ = _losses(model, cfg)
    params = [p for p in model.parameters() if p.requires_grad]
    opt = torch.optim.AdamW(params, lr=cfg["lr"])
    total = math.ceil(len(enc) * cfg["epochs"] / cfg["accum"])
    warm = max(1, total // 20)
    sched = torch.optim.lr_scheduler.LambdaLR(opt, lambda s: (s + 1) / warm if s < warm else max(0.05, (total - s) / (total - warm)))
    rng = random.Random(cfg["seed"])                    # 与 D2 相同：同一个 rng 逐 epoch 洗牌
    plan = []
    for ep in range(cfg["epochs"]):
        order = list(range(len(enc)))
        rng.shuffle(order)
        plan += [(ep, j) for j in order]
    state = {"step": 0, "cursor": 0, "best": 1e9, "best_epoch": None, "dev": {}, "resumes": 0, "secs": 0.0, "oom_retries": 0}
    ck = _ckpts(run) if (run / "ckpt").exists() else []
    if ck:
        state = _load_ckpt(ck[-1], model, opt, sched)
        state["resumes"] += 1
        _log(run, {"event": "resume", "from": ck[-1].name, "cursor": state["cursor"]})
    _log(run, {"event": "start", "arm": arm, "cfg": cfg, "base": base, "n_train": len(enc), "n_dev": len(dev), "total_steps": total,
               "grad_ckpt": pf["grad_ckpt"], "pack_manifest_sha256": _sha(pack / "manifest.json"), "runner": VERSION})

    def dev_loss() -> float:
        model.eval()
        with torch.no_grad():
            v = [float(loss_of(i, n)) for i, n in dev]
        model.train()
        return sum(v) / max(1, len(v))

    t0, base_secs = time.time(), state["secs"]
    model.train()
    opt.zero_grad()
    if torch.cuda.is_available():
        torch.cuda.reset_peak_memory_stats()
    i, acc = state["cursor"], []
    try:
        while i < len(plan):
            ep, j = plan[i]
            loss = loss_of(*enc[j]) / cfg["accum"]
            loss.backward()
            acc.append(float(loss.detach()) * cfg["accum"])
            i += 1
            stepped = i % cfg["accum"] == 0             # 与 D2 相同：攒满 accum 才更新；末尾不足 accum 的余数丢弃
            if stepped:
                gn = float(torch.nn.utils.clip_grad_norm_(params, 1.0))
                opt.step()
                sched.step()
                opt.zero_grad()
                state["step"] += 1
                _log(run, {"event": "step", "ep": ep, "step": state["step"], "loss": round(sum(acc) / len(acc), 5),
                           "loss_last": round(acc[-1], 5), "lr": sched.get_last_lr()[0], "grad_norm": round(gn, 4),
                           "peak_gib": _peak_gib(), "elapsed_s": round(base_secs + time.time() - t0, 1)},
                     echo=state["step"] % 5 == 0)
                acc = []
            if i == len(plan) or plan[i][0] != ep:      # 一个 epoch 结束：算开发集损失，变好就存 adapter_best
                dl = dev_loss()
                state["dev"][str(ep)] = dl
                _log(run, {"event": "epoch", "ep": ep, "step": state["step"], "dev_loss": round(dl, 6)})
                if dl < state["best"]:
                    state["best"], state["best_epoch"] = dl, ep
                    model.save_pretrained(run / "adapter_best")
            state["cursor"], state["secs"] = i, base_secs + time.time() - t0
            if stepped and (state["step"] % ckpt_every == 0 or i == len(plan)):
                _save_ckpt(run, model, opt, sched, state)
            if stepped and time.time() - t0 > max_hours * 3600 and i < len(plan):
                _save_ckpt(run, model, opt, sched, state)
                _log(run, {"event": "paused", "step": state["step"]})
                return "paused"
    except torch.OutOfMemoryError:
        if pf["grad_ckpt"]:
            raise SystemExit("训练中显存不足，而且梯度检查点已经打开；停下来报告") from None
        pf["grad_ckpt"], pf["switched_after_oom_at_step"] = True, state["step"]
        _write_json(run / "preflight.json", pf)
        _log(run, {"event": "oom", "step": state["step"], "action": "grad_ckpt on; rerun to resume from the last checkpoint"})
        return "oom_retry"
    info = {"arm": arm, "cfg": cfg, "base": base, "base_files": _base_files(Path(base["snapshot"])),
            "n_train": len(enc), "n_dev": len(dev), "dev_loss": state["dev"],
            "best_epoch": state["best_epoch"], "best_dev_loss": state["best"], "steps": state["step"], "resumes": state["resumes"],
            "train_secs": round(state["secs"], 1), "peak_gib": _peak_gib(),
            "grad_ckpt": pf["grad_ckpt"], "pack_manifest_sha256": _sha(pack / "manifest.json"),
            "pack_files": {k: v["sha256"] for k, v in man["files"].items()}, "env": env_report(out, strict=False),
            "runner": VERSION, "finished_utc": _utc(),
            "adapter_sha256": _sha(run / "adapter_best" / "adapter_model.safetensors")}
    _log(run, {"event": "done", "best_epoch": state["best_epoch"], "best_dev_loss": state["best"]})
    _write_json(run / "train_info.json", info)
    return "done"


# ------------------------------------------------------------------ 合并、曲线、清单
def merge(arm: str, hf_cache: str | Path, out: str | Path, tmp: str | Path = "/content/d3_merge_tmp") -> None:
    """把 adapter_best 合进同一个 bf16 底座（训练时的底座就是它），存 HF safetensors。照 t054_u7/merge_lora.py。
    先写到本地盘，逐文件算 sha256，再复制到 OUT 并读回核对（Drive 上写大文件偶尔会坏）。
    GGUF 转换在本机做：用 U7 同一套 llama.cpp-prism 9a9394a 的 convert_hf_to_gguf.py（--outtype q8_0 --no-mtp）。"""
    from peft import PeftModel
    cfg, run = ARMS[arm], Path(out) / arm
    dst = run / "merged_hf"
    if (dst / "merge_info.json").exists():
        print(arm, "already merged")
        return
    if not (run / "train_info.json").exists():
        raise SystemExit("训练还没有完成")
    model, tok, base = load_base(cfg, hf_cache)
    pm = PeftModel.from_pretrained(model, str(run / "adapter_best"), adapter_name="a1")
    n_lora = sum(1 for n, _ in pm.named_modules() if n.endswith(".lora_A"))
    merged = pm.merge_and_unload()
    merged.eval()
    loc = Path(tmp) / arm
    shutil.rmtree(loc, ignore_errors=True)
    loc.mkdir(parents=True)
    merged.save_pretrained(loc, max_shard_size="1GB", safe_serialization=True)
    tok.save_pretrained(loc)
    snap = Path(base["snapshot"])
    for f in ("vocab.json", "merges.txt", "chat_template.jinja", "preprocessor_config.json", "video_preprocessor_config.json",
              "generation_config.json", "LICENSE"):
        if (snap / f).exists() and not (loc / f).exists():
            shutil.copy2(snap / f, loc / f)
    files = {p.name: {"bytes": p.stat().st_size, "sha256": _sha(p)} for p in sorted(loc.iterdir()) if p.is_file()}
    dst.mkdir(parents=True, exist_ok=True)
    for name, meta in files.items():
        shutil.copy2(loc / name, dst / name)
        if (dst / name).stat().st_size != meta["bytes"] or _sha(dst / name) != meta["sha256"]:
            raise SystemExit(f"merge: {name} 复制到输出目录后 sha256 不一致，重跑这一步")
    _write_json(dst / "merge_info.json", {"arm": arm, "base": base, "dtype": "bf16", "lora_modules": n_lora,
                                          "adapter_sha256": _sha(run / "adapter_best" / "adapter_model.safetensors"),
                                          "runner": VERSION, "utc": _utc(), "files": files})
    shutil.rmtree(loc, ignore_errors=True)
    del merged, pm, model
    _free()
    print("merged", arm, "| lora modules", n_lora, "| files", len(files),
          "| GiB", round(sum(v["bytes"] for v in files.values()) / 2**30, 2))


def curves(arm: str, out: str | Path) -> None:
    """train_log.jsonl → loss_curve.csv（每一步的训练损失、学习率；每个 epoch 的开发集损失）和 loss_curve.png。"""
    run = Path(out) / arm
    recs = [json.loads(x) for x in (run / "train_log.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    steps = {r["step"]: r for r in recs if r.get("event") == "step"}       # 续训时同一步可能记两次，取最后一次
    eps = {r["ep"]: r for r in recs if r.get("event") == "epoch"}
    lines = ["kind,step,epoch,loss,lr,grad_norm"]
    lines += [f"train,{s},{r['ep']},{r['loss']},{r['lr']},{r['grad_norm']}" for s, r in sorted(steps.items())]
    lines += [f"dev,{r['step']},{e},{r['dev_loss']},," for e, r in sorted(eps.items())]
    (run / "loss_curve.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, ax = plt.subplots(figsize=(8, 4.5))
        xs = sorted(steps)
        ax.plot(xs, [steps[s]["loss"] for s in xs], lw=1, label="train loss (mean over each optimizer step)")
        ax.plot([eps[e]["step"] for e in sorted(eps)], [eps[e]["dev_loss"] for e in sorted(eps)], "o-", label="dev loss (per epoch)")
        ax.set_xlabel("optimizer step")
        ax.set_ylabel("answer-token cross entropy")
        ax.set_title(f"T-054 D3 {arm}")
        ax.grid(alpha=0.3)
        ax.legend()
        fig.tight_layout()
        fig.savefig(run / "loss_curve.png", dpi=130)
        plt.close(fig)
    except Exception as e:  # noqa: BLE001
        print("loss_curve.png 没画成（csv 已写）：", type(e).__name__, e)


def finalize(arm: str, out: str | Path) -> dict:
    """写 FILES.sha256.json：本臂需要下载回本机的文件（不含断点）及其大小、sha256。"""
    run = Path(out) / arm
    want = [p for p in sorted(run.rglob("*")) if p.is_file() and "ckpt" not in p.relative_to(run).parts
            and p.name != "FILES.sha256.json" and not p.name.endswith(".tmp")]
    mi = json.loads((run / "merged_hf" / "merge_info.json").read_text(encoding="utf-8"))["files"]
    files = {}
    for p in want:
        rel = p.relative_to(run).as_posix()
        known = mi.get(p.name) if rel.startswith("merged_hf/") else None     # 合并权重在 merge() 里已读回核对过，不再重读
        files[rel] = known or {"bytes": p.stat().st_size, "sha256": _sha(p)}
    _write_json(run / "FILES.sha256.json", {"arm": arm, "runner": VERSION, "utc": _utc(), "files": files})
    print(arm, "files", len(files), "| GiB", round(sum(v["bytes"] for v in files.values()) / 2**30, 2))
    return files


def run_arm(pack: str | Path, arm: str, hf_cache: str | Path, out: str | Path, max_hours: float = 18.0,
            eta_limit_hours: float = 12.0, tmp: str | Path = "/content/d3_merge_tmp") -> str:
    """一个臂从头到尾；每一步都可重入。返回 done / paused / oom_retry。"""
    check_tokens(pack, arm, hf_cache)
    pf = preflight(pack, arm, hf_cache, out)
    if pf["eta_hours_upper"] > eta_limit_hours:
        raise SystemExit(f"{arm}: 预检给出的时间上限 {pf['eta_hours_upper']} 小时超过 {eta_limit_hours} 小时，停下来报告")
    st = train(pack, arm, hf_cache, out, max_hours=max_hours)
    if st == "oom_retry":
        _free()
        st = train(pack, arm, hf_cache, out, max_hours=max_hours)
    if st != "done":
        return st
    _free()
    merge(arm, hf_cache, out, tmp=tmp)
    curves(arm, out)
    finalize(arm, out)
    return "done"


def status(out: str | Path) -> None:
    for arm in ARMS:
        run = Path(out) / arm
        if not run.exists():
            print(arm, "| 还没开始")
            continue
        info = run / "train_info.json"
        ck = _ckpts(run) if (run / "ckpt").exists() else []
        print(arm, "| preflight", (run / "preflight.json").exists(), "| ckpt", ck[-1].name if ck else None,
              "| trained", info.exists(), "| merged", (run / "merged_hf" / "merge_info.json").exists(),
              "| complete", (run / "FILES.sha256.json").exists())
        if info.exists():
            j = json.loads(info.read_text(encoding="utf-8"))
            print("   dev_loss", j["dev_loss"], "| best_epoch", j["best_epoch"], "| train_secs", j["train_secs"],
                  "| peak_gib", j["peak_gib"], "| grad_ckpt", j["grad_ckpt"], "| resumes", j["resumes"])
