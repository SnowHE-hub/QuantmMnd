"""scripts/line_a/t054_d3/d3_pack.py — 在本机生成 T-054 D3 的 Colab 题包（train.jsonl、dev.jsonl、manifest.json）.

只读 D2 的训练数据，不读任何留出集、不读持仓 / 账本 / 密钥，不联网。
manifest 内容：两个数据文件的大小、行数、sha256；每条样本按本机分词器渲染 + 分词后的 token 数与 ids 的 sha256
（云端 d3_cloud._encode_split 逐条核对，保证模板和分词器一致）；敏感内容扫描结果。扫描有命中就不出包。
manifest 里不写本机路径。

用法（WSL，qm-gpu 环境，只用 CPU）：python d3_pack.py --out <pack 目录> [--copy] [--src <目录>] [--limit-train N --limit-dev M]
（--limit-* 只给本机冒烟测试用，正式出包不用。）
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import statistics as st
from pathlib import Path

SRC = Path("/home/lenovo/projects/quantmind/data/line_a_v2/p4/t054_d2")
TOK = Path("/home/lenovo/.cache/huggingface/hub/models--Qwen--Qwen3.5-2B/snapshots/15852e8c16360a2fea060d615a32b45270f8a8fc")
REPO, REV = "Qwen/Qwen3.5-2B", "15852e8c16360a2fea060d615a32b45270f8a8fc"
FIELDS = {"case_id", "as_of", "ticker", "messages", "target"}
EXPECT = {"train.jsonl": "71953f92ed75760e4f87b130cf13c9e63e3a703a365055c2bf2fdee82c2ce76b",
          "dev.jsonl": "37b7747da86f9b5285d53509e69d6c94910f786037f49d0dee24a3b9511bb957"}
# 出包前必须 0 命中的模式（个人持仓、账本、密钥、本机路径、联系方式、外链）
HARD = {"holdings": r"持仓|仓位|个人账户|我的账户|成本价|买入价", "ledger": r"账本|ledger|paper_trading|formal_aum",
        "secret": r"api[_-]?key|secret|password|Bearer |sk-[A-Za-z0-9]{16,}|token\s*[=:]", "hex32": r"\b[0-9a-f]{32,}\b",
        "path": r"/home/|lenovo|[A-Z]:\\|/mnt/", "email": r"[\w.]+@[\w-]+\.\w+", "url": r"https?://"}


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def encode(tok, msgs, tgt):
    kw = {"tokenize": False, "enable_thinking": False}
    prompt = tok.apply_chat_template(msgs, add_generation_prompt=True, **kw)
    full = tok.apply_chat_template(msgs + [{"role": "assistant", "content": tgt}], add_generation_prompt=False, **kw)
    return tok.encode(full, add_special_tokens=False), len(tok.encode(prompt, add_special_tokens=False))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--src", type=Path, default=SRC)
    ap.add_argument("--copy", action="store_true", help="把 train.jsonl / dev.jsonl 写进 --out（真正出包时才用）")
    ap.add_argument("--limit-train", type=int, default=0)
    ap.add_argument("--limit-dev", type=int, default=0)
    a = ap.parse_args()
    import transformers
    tok = transformers.AutoTokenizer.from_pretrained(str(TOK))
    smoke = bool(a.limit_train or a.limit_dev)
    man = {"what": "T-054 D3 Colab pack" + (" (SMOKE SUBSET, not for training)" if smoke else ""),
           "source": "T-054 D2 training data (t054_d2/train.jsonl, dev.jsonl), unchanged",
           "tokenizer": {"repo": REPO, "revision": REV}, "transformers_local": transformers.__version__,
           "files": {}, "tokens": {}, "scan": {}, "stats": {}}
    hits = {k: 0 for k in HARD}
    data = {}
    for name, lim in (("train.jsonl", a.limit_train), ("dev.jsonl", a.limit_dev)):
        b = (a.src / name).read_bytes()
        if not smoke and sha(b) != EXPECT[name]:
            raise SystemExit(f"{name}: sha256 与预登记的不同，不出包")
        if lim:
            b = ("\n".join(b.decode("utf-8").splitlines()[:lim]) + "\n").encode("utf-8")
        data[name] = b
        rows = [json.loads(x) for x in b.decode("utf-8").splitlines() if x.strip()]
        assert all(set(r) == FIELDS for r in rows), f"{name}: unexpected fields"
        assert all([m["role"] for m in r["messages"]] == ["system", "user"] for r in rows), f"{name}: unexpected roles"
        man["files"][name] = {"bytes": len(b), "sha256": sha(b), "rows": len(rows)}
        tk, nf, na = {}, [], []
        for r in rows:
            ids, n = encode(tok, r["messages"], r["target"])
            tk[r["case_id"]] = {"n_full": len(ids), "n_prompt": n,
                                "ids_sha256": sha(b"".join(int(i).to_bytes(4, "little") for i in ids))}
            nf.append(len(ids))
            na.append(len(ids) - n)
            txt = "\n".join(m["content"] for m in r["messages"]) + "\n" + r["target"]
            for k, pat in HARD.items():
                hits[k] += len(re.findall(pat, txt, re.I))
        man["tokens"][name] = tk
        man["stats"][name] = {"as_of": len({r["as_of"] for r in rows}), "tickers": len({r["ticker"] for r in rows}),
                              "tokens_full": {"min": min(nf), "median": int(st.median(nf)), "max": max(nf), "sum": sum(nf)},
                              "tokens_answer": {"min": min(na), "median": int(st.median(na)), "max": max(na), "sum": sum(na)}}
    man["scan"] = hits
    print(json.dumps({"files": man["files"], "stats": man["stats"], "scan": hits}, ensure_ascii=False, indent=1))
    if any(hits.values()):
        raise SystemExit("敏感内容扫描有命中，不出包；逐条查清再说")
    a.out.mkdir(parents=True, exist_ok=True)
    mb = json.dumps(man, ensure_ascii=False, indent=1).encode("utf-8")
    (a.out / "manifest.json").write_bytes(mb)
    if a.copy:
        for name, b in data.items():
            (a.out / name).write_bytes(b)
    print("wrote", a.out / "manifest.json", "sha256", sha(mb), "| copied data:", a.copy)


if __name__ == "__main__":
    main()
