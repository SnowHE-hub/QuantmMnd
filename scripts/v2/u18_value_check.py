#!/usr/bin/env python
"""scripts/v2/u18_value_check.py — U18 只报告：在已有 Line A 产物上离线跑声明 value 核对（预登记 docs/v2/prereg/U18_value_check.md）.

  python scripts/v2/u18_value_check.py --commit <代码提交号>

- 只读 line_a_v2/eval/**/runs/**.json 与 line_a_v2/research/**.json；0 次模型调用，不读密钥，不联网。
- 排除：路径任何一段含 DENY 里的词就不进入；不打开 U16 目录、留出集 8、个人持仓和账本。
- 输出 line_a_v2/v2/u18_value_check/run_<提交号>/，目录已存在就拒绝运行。不写回任何输入。
- 标签来自 Judge U17 扫描的 loose_ok（sha256 固定，AST 取定义，原样执行），独立于被评估的规则。
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import math
import os
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from quantmind.line_a.harness.value_report import (  # noqa: E402
    CONVENTION_TAGS,
    HARNESS_PASS,
    _decimals,
    check_claim,
)
from quantmind.line_a.harness.verifier import verify  # noqa: E402

DATA = Path("/home/lenovo/projects/quantmind/data/line_a_v2")
JUDGE_SCAN = Path("/home/lenovo/c3_scratch/judge_u17_scan.py")
JUDGE_SCAN_SHA256 = "f2efef24323c8864ced747d716e498323ffa0918fc5bf17e6e2d83354d559485"
LABEL_DEFS = ("U", "NUM", "dec", "close", "loose_ok")
DENY = ("u16_t054", "holdout8", "personal", "llm_external", "assistant", "_llm_cache")
MAX_BYTES = 30_000_000
R_ARMS = {f"eval/t054_R_holdout{i}" for i in (4, 5, 6, 7)}
D2R_ARMS = {"eval/t054_D2R_holdout5", "eval/t054_D2R2_holdout7"}
INJECT_SEED = 20261118
INJECT_DELTAS = (0.10, -0.10, 0.01, -0.01, 0.005, -0.005)
GOLD_PREFIX = ("tushare:income", "tushare:forecast", "tushare:fina_audit", "tushare:pledge")     # 同 judge_u17_recall.py


def denied(rel: str) -> bool:
    return any(w in seg for seg in Path(rel).parts for w in DENY)


def iter_run_files(data: Path) -> list[tuple[str, Path]]:
    """(根名, 文件)，排好序。先剪枝：被排除的目录不进入，文件更不打开。"""
    out = []
    for name in ("eval", "research"):
        root = data / name
        for d, subs, files in os.walk(root):
            rel = os.path.relpath(d, data)
            subs[:] = sorted(s for s in subs if not denied(os.path.join(rel, s)))
            for f in sorted(files):
                r = os.path.join(rel, f)
                if not f.endswith(".json") or denied(r):
                    continue
                if name == "eval" and "runs" not in Path(r).parts:
                    continue
                p = data / r
                if p.stat().st_size <= MAX_BYTES:
                    out.append((name, p))
    return sorted(out, key=lambda x: str(x[1]))


def load_labels(path: Path = JUDGE_SCAN):
    """取出 Judge 的 loose_ok：先核对 sha256，再用 AST 取五个定义原样执行。文件本身不 import（它在模块层就开始扫描）。"""
    src = path.read_bytes()
    got = hashlib.sha256(src).hexdigest()
    if got != JUDGE_SCAN_SHA256:
        raise SystemExit(f"标签来源 {path} 的 sha256 不对：{got}，预登记写的是 {JUDGE_SCAN_SHA256}")
    tree = ast.parse(src)
    keep = []
    for n in tree.body:
        names = [t.id for t in n.targets if isinstance(t, ast.Name)] if isinstance(n, ast.Assign) else [getattr(n, "name", None)]
        if any(x in LABEL_DEFS for x in names):
            keep.append(n)
    found = {t.id for n in keep if isinstance(n, ast.Assign) for t in n.targets} | {n.name for n in keep if isinstance(n, ast.FunctionDef)}
    if found != set(LABEL_DEFS):
        raise SystemExit(f"标签来源缺定义：{sorted(set(LABEL_DEFS) - found)}")
    ns: dict[str, Any] = {"json": json, "re": __import__("re")}
    exec(compile(ast.Module(keep, []), str(path), "exec"), ns)     # noqa: S102  sha256 已核对的只读文件
    return ns["loose_ok"]


def group_of(arm: str) -> str:
    if arm in R_ARMS:
        return "R"
    if arm in D2R_ARMS:
        return "D2R"
    if "aborted" in arm:
        return "aborted"
    return "research" if arm.startswith("research/") else "eval_other"


def wilson(k: int, n: int, z: float = 1.959964) -> list[float] | None:
    if n == 0:
        return None
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return [round((c - h) / d, 4), round((c + h) / d, 4)]


def dependents(claims: list[dict], bad: set[str]) -> set[str]:
    """沿 inputs 传递，直接或间接依赖 bad 的声明。"""
    out: set[str] = set()
    changed = True
    while changed:
        changed = False
        for c in claims:
            cid = c["local_id"]
            if cid not in bad and cid not in out and any(i in bad or i in out for i in c.get("inputs") or []):
                out.add(cid)
                changed = True
    return out


def inject(c: dict, ev: dict, rng: random.Random, stat: dict[str, Counter]) -> None:
    v = float(c["value"])
    d = rng.choice(INJECT_DELTAS)
    k = f"{d:+.3f}"
    nv = round(v * (1 + d), _decimals(v))
    if nv == v:
        stat[k]["skipped_rounding"] += 1
        return
    stat[k]["n"] += 1
    stat[k]["caught"] += check_claim({**c, "value": nv}, ev)["verdict"] == "inconsistent"


def gold_totals(eval_dir: Path) -> tuple[int, int]:
    """results.jsonl 的 n_gold、n_hit 之和（算法同 judge_u17_recall.py）。"""
    p = eval_dir / "results.jsonl"
    n_gold = n_hit = 0
    if not p.exists():
        return 0, 0
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        s = r.get("score") or r
        if isinstance(s, dict) and "n_gold" in s:
            n_gold += s.get("n_gold") or 0
            n_hit += s.get("n_hit") or 0
    return n_gold, n_hit


def recall_lost(x: dict, claims: list[dict], passed: set[str], fired: set[str]) -> int:
    """算法同 judge_u17_recall.py：被触发声明引用、同案其他通过声明不再覆盖的 (evidence_id, field) 个数（上界）。"""
    still = {(e.get("evidence_id"), e.get("field")) for c in claims if c["local_id"] in passed - fired for e in c.get("evidence") or []}
    lost: set = set()
    for c in claims:
        if c["local_id"] in fired:
            lost |= {(e.get("evidence_id"), e.get("field")) for e in c.get("evidence") or []
                     if str(e.get("evidence_id", "")).startswith(GOLD_PREFIX)} - still
    return len(lost)


def scan(data: Path, loose_ok, value_problem) -> dict:
    rows: list[dict] = []
    triggers: list[dict] = []
    arms: dict[str, Counter] = defaultdict(Counter)
    lost: Counter = Counter()
    files: list[dict] = []
    inj: dict[str, Counter] = defaultdict(Counter)
    rng = random.Random(INJECT_SEED)
    for root, p in iter_run_files(data):
        raw = p.read_bytes()
        rel = str(p.relative_to(data))
        try:
            x = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(x, dict):
            continue
        out = x.get("output") or {}
        if not isinstance(out, dict) or not out.get("claims") or not isinstance(x.get("evidence"), dict):
            continue
        files.append({"path": rel, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})
        ev, claims = x["evidence"], out["claims"]
        arm = root + "/" + p.relative_to(data / root).parts[0]
        t = arms[arm]
        try:
            hs = {k.local_id: k.status for k in verify({"claims": claims}, ev)}
        except Exception:  # noqa: BLE001  历史输出里个别写法会让 verify 抛异常，与 Judge 扫描同样计数后跳过
            t["verify_crash"] += 1
            continue
        passed = {i for i, s in hs.items() if s in HARNESS_PASS}
        fired: set[str] = set()
        for c in claims:
            if c.get("claim_type") != "reported_fact" or c.get("value") is None:
                continue
            ck = check_claim(c, ev)
            if ck["verdict"] == "not_applicable":
                t[f"na:{ck['reason']}"] += 1
                continue
            h = c["local_id"] in passed
            ok, ncand = loose_ok(c, ev)
            label = "NONE" if not ncand else "OK" if ok else "OFF"
            u17 = value_problem(c, ev) is not None
            t["rf_with_value"] += 1
            t[f"verdict:{ck['verdict']}"] += 1
            if ck["reason"] != "ok":
                t[f"reason:{ck['reason']}"] += 1
            row = {"arm": arm, "group": group_of(arm), "file": rel, "local_id": c["local_id"], "value": c["value"], "unit": c.get("unit"),
                   "harness_status": hs.get(c["local_id"]), "harness_pass": h, "verdict": ck["verdict"], "tier": ck["tier"],
                   "reason": ck["reason"], "tags": ck["tags"], "matched": ck["matched"], "nearest_rel_err": ck["nearest_rel_err"],
                   "n_candidates": ck["n_candidates"], "label": label, "u17_fires": u17}
            rows.append(row)
            if not h:
                continue
            t["harness_pass"] += 1
            t[f"label:{label}"] += 1
            t["u17_fires"] += u17
            t["rounded_pass"] += ck["tier"] == "rounded"
            if ck["verdict"] == "inconsistent":
                fired.add(c["local_id"])
                triggers.append({**row, "text": c.get("text", "")[:80], "candidates": ck["candidates"],
                                 "refs": [(r.get("field"), r.get("value"), r.get("unit")) for r in c.get("evidence") or []][:3]})
            elif label == "OFF":
                triggers.append({**row, "text": c.get("text", "")[:80], "candidates": ck["candidates"], "silent_off": True,
                                 "refs": [(r.get("field"), r.get("value"), r.get("unit")) for r in c.get("evidence") or []][:3]})
            if group_of(arm) == "R" and ck["verdict"] == "consistent" and (ck["matched"] or {}).get("kind") == "field":
                inject(c, ev, rng, inj)
        t["dependents_if_enforced"] += len(dependents(claims, fired) & passed)
        if root == "eval" and p.name.startswith("A1_") and x.get("status") == "ok" and fired:
            lost[arm] += recall_lost(x, claims, passed, fired)
    return {"rows": rows, "triggers": triggers, "arms": arms, "lost": lost, "files": files, "inject": inj}


def share(rows: list[dict]) -> dict:
    """一组触发里标签 OFF 的比例（无标签不进分母）。"""
    n = sum(r["label"] != "NONE" for r in rows)
    k = sum(r["label"] == "OFF" for r in rows)
    return {"n_triggers": len(rows), "n_labelled": n, "label_off": k, "share": round(k / n, 4) if n else None, "wilson95": wilson(k, n)}


def summarize_rows(rows: list[dict]) -> dict:
    passed = [r for r in rows if r["harness_pass"]]
    trig = [r for r in passed if r["verdict"] == "inconsistent"]
    conv = [r for r in trig if CONVENTION_TAGS & set(r["tags"])]
    both = sum(r["u17_fires"] for r in trig)
    return {"rf_with_value": len(rows), "harness_pass": len(passed), "n_triggers": len(trig),
            "trigger_rate": round(len(trig) / len(passed), 6) if passed else None,
            "tier": dict(Counter(r["tier"] for r in trig)), "reason": dict(Counter(r["reason"] for r in trig)),
            "tags": dict(Counter(t for r in trig for t in r["tags"])),
            "all": share(trig), "off_only": share([r for r in trig if r["tier"] == "off"]),
            "non_convention": share([r for r in trig if r not in conv]), "convention": share(conv),
            "silent_off": sum(r["verdict"] != "inconsistent" and r["label"] == "OFF" for r in passed),
            "silent_off_by_verdict": dict(Counter(r["verdict"] for r in passed if r["verdict"] != "inconsistent" and r["label"] == "OFF")),
            "rounded_pass": sum(r["tier"] == "rounded" for r in passed), "u17": {"both": both, "only_u18": len(trig) - both,
            "only_u17": sum(r["u17_fires"] and r["verdict"] != "inconsistent" for r in passed)},
            "false_trigger_share_of_pass": round(sum(r["label"] == "OK" for r in trig) / len(passed), 6) if passed else None}


def recall_table(data: Path, res: dict) -> dict:
    out = {}
    for arm, n in sorted(res["lost"].items()):
        n_gold, n_hit = gold_totals(data / arm)
        out[arm] = {"n_gold": n_gold, "n_hit": n_hit, "lost_hits_upper": n,
                    "recall": round(n_hit / n_gold, 4) if n_gold else None,
                    "recall_after_lower": round((n_hit - n) / n_gold, 4) if n_gold else None,
                    "drop_pp_upper": round(100 * n / n_gold, 2) if n_gold else None}
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--commit", required=True)
    ap.add_argument("--data", type=Path, default=DATA)
    ap.add_argument("--judge-scan", type=Path, default=JUDGE_SCAN)
    a = ap.parse_args(argv)
    out = a.data / "v2" / "u18_value_check" / f"run_{a.commit}"
    if out.exists():
        raise SystemExit(f"{out} 已存在，不覆盖")
    from quantmind.v2.assistant.answer import value_problem  # 只在这里用作基线对照（预登记 5.1）
    res = scan(a.data, load_labels(a.judge_scan), value_problem)
    rows = res["rows"]
    groups = {g: summarize_rows([r for r in rows if r["group"] == g]) for g in sorted({r["group"] for r in rows})}
    groups["eval_all"] = summarize_rows([r for r in rows if r["arm"].startswith("eval/")])
    groups["all"] = summarize_rows(rows)
    by_arm = {arm: {**dict(res["arms"][arm]), **summarize_rows([r for r in rows if r["arm"] == arm])} for arm in sorted(res["arms"])}
    inj = {k: {**dict(v), "rate": round(v["caught"] / v["n"], 4) if v["n"] else None, "wilson95": wilson(v["caught"], v["n"])}
           for k, v in sorted(res["inject"].items())}
    summary = {"rule_version": "u18-v1", "commit": a.commit, "groups": groups, "by_arm": by_arm, "recall_upper": recall_table(a.data, res),
               "inject": inj, "n_files": len(res["files"])}
    out.mkdir(parents=True)
    (out / "claims.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    (out / "triggers.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in res["triggers"]), encoding="utf-8")
    (out / "by_arm.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    (out / "manifest.json").write_text(json.dumps({"commit": a.commit, "judge_scan_sha256": JUDGE_SCAN_SHA256, "deny": DENY, "inject_seed": INJECT_SEED,
                                                   "files": res["files"]}, ensure_ascii=False, indent=0), encoding="utf-8")
    print(json.dumps({"out": str(out), "n_files": len(res["files"]), "eval": groups["eval_all"], "research": groups.get("research"),
                      "R": groups.get("R")}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
