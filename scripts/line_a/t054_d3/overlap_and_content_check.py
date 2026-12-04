"""scripts/line_a/t054_d3/overlap_and_content_check.py — 上传前检查 T-054 D3 的 Colab 包（只读；有硬命中就以非 0 退出）.

对象：暂存目录 <stage>/pack/{train.jsonl, dev.jsonl, manifest.json} 与 <stage>/code/*（就是要上传的全部文件）。
1. 文件清单与 sha256；train / dev 的 sha256 必须等于预登记的值；
2. 内容：每行只有 case_id / as_of / ticker / messages / target 五个字段；全文扫描持仓、账本、密钥、长十六进制串、本机路径、
   邮箱、外链（硬命中）；“密码”“11 位数字”两类给出上下文（已知是行业名和金额，软项，只报告）；
3. 代码与 manifest：扫描密钥、本机路径和用户名、邮箱、个人目录与 U16 / holdout 路径字样；
4. 与留出集的重叠：train + dev 对留出集 2–9（以及 eval/ 下其它评测集）的 case_id、股票 + 时点、时点重叠，
   最近时点间隔，同股票且相隔 ≤ 120 天的案例数；任何留出集的 case_id 都不得出现在要上传的任何文件里。
留出集只读键（case_id / ticker / as_of）：eval/*/cases.json、holdout8/cases.json、仓库里的 holdout9_cases.json。
不读任何输出、打分、摘要、账本、日志。

用法：PYTHONPATH=. python scripts/line_a/t054_d3/overlap_and_content_check.py --stage <暂存目录>
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import re
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(HERE))
import holdout9 as h9  # noqa: E402

EXPECT = {"train.jsonl": "71953f92ed75760e4f87b130cf13c9e63e3a703a365055c2bf2fdee82c2ce76b",
          "dev.jsonl": "37b7747da86f9b5285d53509e69d6c94910f786037f49d0dee24a3b9511bb957"}
FIELDS = {"case_id", "as_of", "ticker", "messages", "target"}
HARD = {"持仓/仓位": r"持仓|仓位|我的账户|个人账户", "账本/ledger": r"账本|ledger|paper_trading|formal_aum", "成本/买入价": r"成本价|买入价|持有\d+股",
        "密钥": r"api[_-]?key|secret|password|Bearer |sk-[A-Za-z0-9]{16,}|token\s*[=:]", "长十六进制串": r"\b[0-9a-f]{32,}\b",
        "路径/用户名": r"/home/|lenovo|[A-Z]:\\|/mnt/", "邮箱": r"[\w.]+@[\w-]+\.\w+", "URL": r"https?://"}
SOFT = {"密码": r"密码", "11位数字": r"(?<!\d)1[3-9]\d{9}(?!\d)"}
# 代码、notebook、requirements、manifest：不该出现的东西
CODE_HARD = {"密钥": r"sk-[A-Za-z0-9]{16,}|Bearer [A-Za-z0-9]|api[_-]?key\s*[=:]\s*['\"][^'\"]+", "路径/用户名": r"/home/|lenovo|[A-Z]:\\|/mnt/",
             "邮箱": r"[\w.]+@[\w-]+\.\w+", "个人/U16/holdout 路径": r"quantmind/personal|u16_t054|llm_external|holdout\d|coldstore|local_offload|decision_ledger"}


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", type=Path, required=True)
    a = ap.parse_args()
    bad: list[str] = []
    files = sorted(p for p in a.stage.rglob("*") if p.is_file())
    print("== 1. 要上传的文件")
    for p in files:
        print(f"  {p.relative_to(a.stage).as_posix():<34} {p.stat().st_size:>10} B  {sha(p)}")
    names = {p.relative_to(a.stage).as_posix() for p in files}
    want = {"pack/train.jsonl", "pack/dev.jsonl", "pack/manifest.json", "code/d3_cloud.py", "code/requirements_colab.txt",
            "code/t054_d3_colab.ipynb"}
    if names != want:
        bad.append(f"文件清单不对：多 {sorted(names - want)} 少 {sorted(want - names)}")
    print("  合计", sum(p.stat().st_size for p in files), "B")

    print("== 2. train / dev 内容")
    rows = []
    for n in ("train.jsonl", "dev.jsonl"):
        p = a.stage / "pack" / n
        if sha(p) != EXPECT[n]:
            bad.append(f"{n} sha256 与预登记不同")
        rs = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
        rows += rs
        print(f"  {n}: rows {len(rs)} | fields ok {all(set(r) == FIELDS for r in rs)} | roles",
              dict(collections.Counter("+".join(m["role"] for m in r["messages"]) for r in rs)),
              "| as_of", len({r['as_of'] for r in rs}), "| tickers", len({r['ticker'] for r in rs}))
        if not all(set(r) == FIELDS for r in rs):
            bad.append(f"{n} 有多余或缺少的字段")
    print("  dup case_id", len(rows) - len({r["case_id"] for r in rows}), "| dup (ticker, as_of)",
          len(rows) - len({(r["ticker"], r["as_of"]) for r in rows}))
    src = collections.Counter()
    for r in rows:
        src.update(set(re.findall(r"\b([a-z]+:[a-z_]+):[0-9]{6}\.[A-Z]{2}", r["messages"][1]["content"] + r["target"])))
    print("  证据来源（含该前缀的行数）:", dict(src.most_common()))
    if any(not k.startswith("tushare:") for k in src):
        bad.append("出现了 tushare 以外的证据来源")
    for label, pats, hard in (("硬", HARD, True), ("软", SOFT, False)):
        for k, pat in pats.items():
            rx, n, ctx = re.compile(pat, re.I), 0, collections.Counter()
            for r in rows:
                txt = "\n".join(m["content"] for m in r["messages"]) + "\n" + r["target"]
                for m in rx.finditer(txt):
                    n += 1
                    s = txt[max(0, m.start() - 10):m.end() + 10].replace("\n", " ")
                    ctx[re.sub(r"\d", "9", s)] += 1
            print(f"  SCAN[{label}] {k}: hits {n}", ctx.most_common(3) if n else "")
            if hard and n:
                bad.append(f"训练数据命中 {k} × {n}")

    print("== 3. 代码 / notebook / requirements / manifest")
    for p in files:
        if p.name in ("train.jsonl", "dev.jsonl"):
            continue
        txt = p.read_text(encoding="utf-8")
        if p.suffix == ".ipynb":                         # 扫描各格的源码，不扫原始 JSON（其中 "try:\n" 的转义会被当成盘符路径）
            txt = "\n".join("".join(c["source"]) for c in json.loads(txt)["cells"])
        for k, pat in CODE_HARD.items():
            hits = re.findall(pat, txt, re.I)
            print(f"  {p.name:<26} {k}: {len(hits)}", sorted(set(hits))[:5] if hits else "")
            if hits:
                bad.append(f"{p.name} 命中 {k} × {len(hits)}")

    print("== 4. 与留出集的重叠（只比键）")
    prior = h9.prior_keys()
    k9 = REPO / "docs/work/evidence/T-054/d3/holdout9_cases.json"
    if k9.exists():
        prior["holdout9"] = {h9._keys(c) for c in json.loads(k9.read_text(encoding="utf-8"))}
    else:
        bad.append("仓库里还没有留出集 9 的键清单")
    tr = [(r["case_id"], r["ticker"], h9.ymd(r["as_of"])) for r in rows]
    tid, tpair, tdates = {k[0] for k in tr}, {(k[1], k[2]) for k in tr}, {k[2] for k in tr}
    by = collections.defaultdict(list)
    for _, tk, d in tr:
        by[tk].append(datetime.strptime(d, "%Y%m%d"))
    groups: dict[str, set] = collections.defaultdict(set)
    for name, ks in prior.items():
        m = re.search(r"(holdout\d+)", name)
        groups[m.group(1) if m else f"other:{name}"] |= ks
    all_hold_ids = set()
    for g in sorted(groups):
        ks = groups[g]
        all_hold_ids |= {k[0] for k in ks}
        hd = sorted({k[2] for k in ks})
        near = sum(any(abs((datetime.strptime(k[2], "%Y%m%d") - x).days) <= 120 for x in by.get(k[1], [])) for k in ks)
        gap = min(abs((datetime.strptime(x, "%Y%m%d") - datetime.strptime(y, "%Y%m%d")).days) for x in hd for y in tdates)
        o = (len({k[0] for k in ks} & tid), len({(k[1], k[2]) for k in ks} & tpair), len(set(hd) & tdates))
        print(f"  {g:<34} cases {len(ks):>5} dates {len(hd):>3} | case_id∩ {o[0]} | (ticker,as_of)∩ {o[1]} | date∩ {o[2]}"
              f" | min date gap {gap:>3}d | same ticker ≤120d {near}")
        if g.startswith("holdout") and any(o):
            bad.append(f"{g} 与训练数据有重叠 {o}")
        if g == "holdout9" and near:
            bad.append(f"holdout9 有 {near} 个案例的股票在 120 天内出现在训练数据里")
    leak = 0
    for p in files:
        txt = p.read_text(encoding="utf-8")
        ids = set(re.findall(r"\b[0-9a-f]{10}\b", txt))
        if p.name in ("train.jsonl", "dev.jsonl"):
            ids = {json.loads(x)["case_id"] for x in txt.splitlines() if x.strip()}
        n = len(ids & all_hold_ids)
        leak += n
        print(f"  留出集 case_id 出现在 {p.name}: {n}")
    if leak:
        bad.append(f"要上传的文件里出现了留出集 case_id × {leak}")
    print("== 结论:", "通过（硬项全部为 0）" if not bad else "不通过：" + "；".join(bad))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
