#!/usr/bin/env python
"""U21b：隔离设计下重新检验语义审核层（预登记 docs/v2/prereg/U21b_isolated_rerun.md）.

用法（工作树根目录，PYTHONPATH=.）：
  python scripts/v2/u21b_e1.py samples  --out DIR                  # 构造样本（确定性）并运行隔离断言，写 samples.json、isolation.json
  python scripts/v2/u21b_e1.py isolation --out DIR                 # 只重跑隔离断言
  python scripts/v2/u21b_e1.py estimate --out DIR                  # 按实际上下文估算费用
  python scripts/v2/u21b_e1.py run --out DIR [--mode mock]         # 替身跑通全流程（默认；0 次真实调用）
  python scripts/v2/u21b_e1.py run --out DIR --mode real --approved "<主控确认记录>" [--limit-outputs 2]
  python scripts/v2/u21b_e1.py summary --out DIR [--mode real]     # 保守口径计分
  python scripts/v2/u21b_e1.py packet --out DIR --blind DIR2 [--mode real]            # 生成盲审包与 key
  python scripts/v2/u21b_e1.py unblind --out DIR --blind DIR2 --verdicts FILE [--mode real]  # 揭盲，算 H2 主判定值
- 只用 claude_agent_eval 桶；密钥只在发送那一刻读；每次发送前 assert_public；真实运行发送之前先跑隔离断言，不成立就拒绝。
- 扰动函数 eligible / apply 直接从未修改的 scripts/v2/u21_e1.py 导入。
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.util
import json
import random
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
from quantmind.v2.assistant import semantic_review as SR  # noqa: E402, N812

U21_SCRIPT = REPO / "scripts" / "v2" / "u21_e1.py"
U21_SCRIPT_SHA = "b15dd0853516f94a3300814f81ec92369732ae5c92af365778955dd0de5673e1"     # 与冻结提交 f4cc127 相同
PROMPT_SHA = "d20612a4953a144ac7b80c267ed0ed54cbd2cbbf529a9f090fb4b9e0f97236f1"         # 与 U21 相同
U21_SAMPLES = Path("/home/lenovo/projects/quantmind/data/line_a_v2/v2/u21_e1/e1/samples.json")
OUT_ROOT = Path("/home/lenovo/projects/quantmind/data/line_a_v2/v2/u21b_e1")
SEED_ORDER, SEED_PERTURB, SEED_CONTROL = 20261107, 20261108, 20261109
N_OUTPUTS, PER_OUTPUT, N_CONTROL = 70, 3, 30
SOFT_CAP_USD = 5.0
MAX_CONSEC_ERRORS = 3
STEM = "u21b"
H1_GATE, H2_GATE = 0.60, 0.02


def _load_u21():
    spec = importlib.util.spec_from_file_location("u21_e1_frozen", U21_SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


U21 = _load_u21()
PASS = U21.PASS


class IsolationError(RuntimeError):
    """隔离断言不成立：样本不能用，拒绝运行。"""


# ============================================================================ 依赖
def deps(c: dict, ids: set[str]) -> set[str]:
    """声明 c 直接依赖的声明：inputs，加上 formula 里出现的 local_id。不含自己。"""
    out = {str(i) for i in (c.get("inputs") or []) if str(i) in ids}
    out |= {t for t in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", str(c.get("formula") or "")) if t in ids}
    out.discard(str(c.get("local_id")))
    return out


def closure(claims: list[dict], perturbed: set[str]) -> set[str]:
    """D(P)：直接或间接依赖 P 的全部声明。P 里的声明只有依赖 P 里其他声明时才在内。"""
    ids = {c["local_id"] for c in claims}
    dep = {c["local_id"]: deps(c, ids) for c in claims}
    d: set[str] = set()
    changed = True
    while changed:
        changed = False
        for i, ds in dep.items():
            if i not in d and ds & (perturbed | d):
                d.add(i)
                changed = True
    return d


def ancestors(claims: list[dict], cid: str) -> set[str]:
    """声明 cid 直接或间接依赖的全部声明。"""
    ids = {c["local_id"] for c in claims}
    dep = {c["local_id"]: deps(c, ids) for c in claims}
    seen: set[str] = set()
    todo = list(dep.get(cid, ()))
    while todo:
        x = todo.pop()
        if x not in seen:
            seen.add(x)
            todo += list(dep.get(x, ()))
    return seen


# ============================================================================ 样本
def build_unit(case: dict, names: Any, prng: random.Random, f7: Any = None) -> tuple[list[dict], list[dict]]:
    """一份输出 → C 批次、（有存活扰动时的）P 批次，以及这份输出生成过的全部扰动记录。预登记 §4、§5.2。"""
    f7 = f7 or U21._f7
    claims0 = copy.deepcopy(case["claims"])
    ev = case["evidence"]
    st0 = f7(claims0, ev, names)
    kept0 = [c for c in claims0 if st0.get(c["local_id"]) in PASS]
    cand = [(c, U21.eligible(c)) for c in kept0]
    cand = [(c, e) for c, e in cand if e]
    prng.shuffle(cand)
    chosen = [(c, prng.choice(e)) for c, e in cand[:PER_OUTPUT]]
    pert = {c["local_id"]: {"category": cat, "text": U21.apply(c, cat)["text"], "orig": c["text"]} for c, cat in chosen}
    gens = {i: {"unit": case["case"], "id": i, "category": p["category"], "text": p["text"], "fate": "kept"} for i, p in pert.items()}
    live = dict(pert)
    while True:                                             # 不动点：被拦下、依赖其他扰动的都还原
        claims1 = [dict(c, text=live[c["local_id"]]["text"]) if c["local_id"] in live else copy.deepcopy(c) for c in claims0]
        st1 = f7(claims1, ev, names) if live else st0
        blocked = sorted(i for i in live if st1.get(i) not in PASS)
        if blocked:
            for i in blocked:
                gens[i]["fate"] = "f7_caught"
                del live[i]
            continue
        dep = closure(claims1, set(live))
        back = sorted(set(live) & dep)
        if not back:
            break
        for i in back:
            gens[i]["fate"] = "dep_restored"
            del live[i]
    ids0 = [c["local_id"] for c in claims0 if st0.get(c["local_id"]) in PASS]
    units = [{"layer": "C", "unit": case["case"], "ticker": case["ticker"], "claims": claims0, "review_ids": ids0,
              "labels": {i: {"label": "clean"} for i in ids0}}]
    if live:
        rid = [i for i in ids0 if st1.get(i) in PASS and i not in dep]
        labels = {i: ({"label": "error", "category": live[i]["category"]} if i in live else {"label": "context"}) for i in rid}
        units.append({"layer": "P", "unit": case["case"], "ticker": case["ticker"], "claims": claims1, "review_ids": rid, "labels": labels,
                      "excluded": sorted(dep), "f7_dropped_after": sorted(i for i in ids0 if st1.get(i) not in PASS and i not in live)})
    return units, list(gens.values())


def load_raw() -> dict[str, dict]:
    from quantmind.v2.assistant import binding_eval as E  # noqa: N812
    cases = [c for c in E.load_cases("dev") + E.load_cases("test") if c["set"] != "s1_smoke"]
    return {c["case"]: c for c in sorted(cases, key=lambda c: c["case"])}


def u21_units() -> set[str]:
    return {u["unit"] for u in json.loads(U21_SAMPLES.read_text(encoding="utf-8"))["units"]}


def select_cases(raw: dict[str, dict], used: set[str]) -> list[str]:
    left = sorted(k for k in raw if k not in used)
    if len(left) != N_OUTPUTS:
        raise SystemExit(f"U21 没抽到的输出应为 {N_OUTPUTS} 份，实际 {len(left)} 份")
    random.Random(SEED_ORDER).shuffle(left)
    return left


def build_samples(out: Path) -> dict:
    from quantmind.v2.assistant import binding_eval as E  # noqa: N812
    names, _ = E.load_names()
    raw, used = load_raw(), u21_units()
    order = select_cases(raw, used)
    prng = random.Random(SEED_PERTURB)
    units, gens = [], []
    for k in order:
        us, g = build_unit(raw[k], names, prng)
        units += us
        gens += g
    samples = {"created_utc": datetime.now(UTC).isoformat(timespec="seconds"),
               "seeds": {"order": SEED_ORDER, "perturb": SEED_PERTURB, "control": SEED_CONTROL}, "prompt_sha256": PROMPT_SHA,
               "u21_script_sha256": U21_SCRIPT_SHA, "order": order, "units": units, "perturbations": gens,
               "evidence": {k: raw[k]["evidence"] for k in order}}
    rep = assert_isolation(samples, raw, used)
    out.mkdir(parents=True, exist_ok=True)
    text = json.dumps(samples, ensure_ascii=False, indent=1) + "\n"
    (out / "samples.json").write_text(text, encoding="utf-8")
    rep["samples_sha256"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
    (out / "isolation.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return rep


def unit_items(u: dict, samples: dict) -> list[dict]:
    by = {c["local_id"]: c for c in u["claims"]}
    ev = samples["evidence"][u["unit"]]
    return [SR.claim_view(by[i], by, ev, i) for i in u["review_ids"]]


def _body(u: dict, samples: dict) -> str:
    return json.dumps(SR.build_messages(unit_items(u, samples)), ensure_ascii=False)


def _esc(t: str) -> str:
    return json.dumps(t, ensure_ascii=False)[1:-1]


# ============================================================================ 隔离断言（预登记 §5.3）
def assert_isolation(samples: dict, raw: dict[str, dict], used: set[str]) -> dict:
    """任何一条不成立都抛 IsolationError。返回每条断言的计数。"""
    def fail(tag: str, msg: str) -> None:
        raise IsolationError(f"{tag}: {msg}")
    units = samples["units"]
    cu, pu = [u for u in units if u["layer"] == "C"], [u for u in units if u["layer"] == "P"]
    gens = samples["perturbations"]
    all_texts = sorted({_esc(g["text"]) for g in gens})
    dead = sorted({_esc(g["text"]) for g in gens if g["fate"] != "kept"})
    rep: dict = {"C_batches": len(cu), "P_batches": len(pu), "perturbations_generated": len(gens),
                 "perturbation_fate": dict(Counter(g["fate"] for g in gens)),
                 "by_category_fate": {f"{k[0]}/{k[1]}": v for k, v in sorted(Counter((g["category"], g["fate"]) for g in gens).items())}}
    # A1 干净批次无扰动
    hits = 0
    for u in cu:
        if u["claims"] != raw[u["unit"]]["claims"]:
            fail("A1", f"{u['unit']} 的 C 批次声明与 A1 原文不同")
        blob = _body(u, samples) + json.dumps(u["claims"], ensure_ascii=False)
        hits += sum(blob.count(t) for t in all_texts)
    if hits:
        fail("A1", f"C 批次里出现扰动文本 {hits} 次")
    rep["A1_perturbed_text_hits_in_C"] = hits
    rep["A1_C_batches_equal_raw"] = len(cu)
    # A2 无残留；A3 依赖闭包为空；A4 视图无扰动
    n_kept = n_excl = dep_hits = 0
    for u in pu:
        rawc = {c["local_id"]: c for c in raw[u["unit"]]["claims"]}
        p = {i for i, v in u["labels"].items() if v["label"] == "error"}
        diff = set()
        for c in u["claims"]:
            o = rawc[c["local_id"]]
            changed = [k for k in set(c) | set(o) if c.get(k) != o.get(k)]
            if changed:
                diff.add(c["local_id"])
                if changed != ["text"]:
                    fail("A2", f"{u['unit']}/{c['local_id']} 改动了 text 以外的字段 {changed}")
        if diff != p:
            fail("A2", f"{u['unit']} 与原文不同的声明 {sorted(diff)} 不等于存活扰动 {sorted(p)}")
        body = _body(u, samples)
        blob = body + json.dumps(u["claims"], ensure_ascii=False)
        for t in dead:
            if t in blob:
                fail("A2", f"{u['unit']} 里残留被退回的扰动文本")
        d = closure(u["claims"], p)
        if d != set(u["excluded"]):
            fail("A3", f"{u['unit']} 记录的排除集与重算的 D(P) 不同")
        if d & set(u["review_ids"]):
            fail("A3", f"{u['unit']} 待审条目里有依赖扰动的声明 {sorted(d & set(u['review_ids']))}")
        for i in u["review_ids"]:
            dep_hits += len(ancestors(u["claims"], i) & p)
        by = {c["local_id"]: c for c in u["claims"]}
        for i in sorted(p):
            if body.count(_esc(by[i]["text"])) != 1:
                fail("A4", f"{u['unit']}/{i} 的扰动文本在请求里出现 {body.count(_esc(by[i]['text']))} 次，应为 1 次")
        ptexts = {by[i]["text"] for i in p}
        for it in unit_items(u, samples):
            for row in it.get("inputs", []):
                if row.get("text") in ptexts:
                    fail("A4", f"{u['unit']}/{it['id']} 的 inputs 视图里有扰动文本")
        if not p <= set(u["review_ids"]):
            fail("A4", f"{u['unit']} 有存活扰动不在待审条目里")
        n_kept += len(p)
        n_excl += len(d)
    if dep_hits:
        fail("A3", f"待审条目的依赖里有扰动 {dep_hits} 处")
    rep.update({"A2_P_batches_checked": len(pu), "A2_dead_text_hits": 0, "A3_closure_intersection": 0, "A3_ancestor_hits": 0,
                "A4_views_clean": True, "P_error_items": n_kept, "P_excluded_dependents": n_excl})
    # A5 不相交；A6 冻结
    overlap = {u["unit"] for u in units} & used
    if overlap:
        fail("A5", f"与 U21 的单元重叠 {sorted(overlap)[:3]}")
    rep["A5_overlap_with_u21"] = 0
    if hashlib.sha256(SR.SYSTEM.encode("utf-8")).hexdigest() != PROMPT_SHA or samples.get("prompt_sha256") != PROMPT_SHA:
        fail("A6", "审核提示词与 U21 不同")
    if hashlib.sha256(U21_SCRIPT.read_bytes()).hexdigest() != U21_SCRIPT_SHA:
        fail("A6", "scripts/v2/u21_e1.py 与冻结提交不同")
    rep["A6_prompt_and_perturbation_code_frozen"] = True
    rep["C_review_items"] = sum(len(u["review_ids"]) for u in cu)
    rep["P_review_items"] = sum(len(u["review_ids"]) for u in pu)
    return rep


# ============================================================================ 运行
def my_spent(cfg: dict, offline_root: Path | None) -> float:
    from quantmind.line_a.harness.llm import ProviderBudget
    d = (Path(offline_root) / "ledger") if offline_root else ProviderBudget(cfg, bucket=SR.AGENT_EVAL_BUCKET).ledger_dir
    tot = 0.0
    for p in d.glob(f"{STEM}_*.jsonl"):
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                v = json.loads(line).get("cost_usd")
                if isinstance(v, (int, float)) and v == v:
                    tot += float(v)
    return tot


def run(out: Path, mode: str, models: list[str], layers: list[str], limit_outputs: int | None, approved: str | None, *,
        raw: dict | None = None, used: set[str] | None = None) -> dict:
    import yaml

    from quantmind.line_a.harness.llm import BudgetExceededError, TLSInterceptionError
    cfg = yaml.safe_load((REPO / "configs/v2/llm_budget.yaml").read_text(encoding="utf-8"))
    samples = json.loads((out / "samples.json").read_text(encoding="utf-8"))
    offline_root = None
    if mode == "real":
        if not approved:
            raise SystemExit("真实模式必须给 --approved（主控确认记录）")
        try:
            assert_isolation(samples, raw if raw is not None else load_raw(), used if used is not None else u21_units())
        except IsolationError as e:
            raise SystemExit(f"隔离断言不成立，拒绝运行：{e}") from None
        from quantmind.v2 import llm_keys
        key_fn, transport = llm_keys.key_fn("CLAUDE_API_KEY"), None
    else:
        offline_root, key_fn, transport = out / "offline", None, U21.mock_transport()
    res_path = out / ("results.jsonl" if mode == "real" else "results_mock.jsonl")
    done = set()
    if res_path.exists():
        for line in res_path.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            done.add((r["layer"], r["unit"], r["model"]))
    keep = set(samples["order"][:limit_outputs]) if limit_outputs is not None else set(samples["order"])
    (out / f"manifest_{mode}_{int(time.time())}.json").write_text(json.dumps({
        "mode": mode, "approved": approved, "started_utc": datetime.now(UTC).isoformat(timespec="seconds"), "models": models, "layers": layers,
        "limit_outputs": limit_outputs, "bucket": SR.AGENT_EVAL_BUCKET, "soft_cap_usd": SOFT_CAP_USD, "prompt_sha256": PROMPT_SHA}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    llms = {m: SR.make_reviewer_llm(cfg, m, key_fn=key_fn, cache_subdir=STEM, transport=transport, offline_root=offline_root, ledger_stem=STEM)
            for m in models}
    stop, consec = None, 0
    n_calls: Counter = Counter()
    with res_path.open("a", encoding="utf-8") as fo:
        for layer in layers:
            for m in models:
                for u in [x for x in samples["units"] if x["layer"] == layer and x["unit"] in keep]:
                    if stop:
                        break
                    if (layer, u["unit"], m) in done:
                        continue
                    llm = llms[m]
                    items = unit_items(u, samples)
                    nbytes = len(json.dumps(SR.build_messages(items), ensure_ascii=False).encode("utf-8"))
                    worst = llm.guard.claude_worst(llm.model, nbytes, SR.MAX_TOKENS)
                    spent = my_spent(cfg, offline_root)
                    if spent + worst > SOFT_CAP_USD:
                        stop = f"软上限：已用 {spent:.4f} + 本次最坏 {worst:.4f} > {SOFT_CAP_USD} 美元"
                        break
                    try:
                        br = SR.review_batch(llm, items, meta={"task": "U21b", "layer": layer, "unit": u["unit"], "kind": "semantic_review"})
                    except TLSInterceptionError as e:
                        stop = f"TLS：{e}"
                        break
                    except BudgetExceededError as e:
                        stop = f"预算拒绝：{e}"
                        break
                    consec = consec + 1 if br.error else 0
                    n_calls[(layer, m)] += 1
                    fo.write(json.dumps({"layer": layer, "unit": u["unit"], "model": m, "reviews": {k: v.to_dict() for k, v in br.reviews.items()},
                                         "usage": br.usage, "cost_usd": br.cost_usd, "cached": br.cached, "error": br.error, "request_bytes": br.request_bytes,
                                         "utc": datetime.now(UTC).isoformat(timespec="seconds")}, ensure_ascii=False) + "\n")
                    fo.flush()
                    if consec >= MAX_CONSEC_ERRORS:
                        stop = f"连续 {consec} 次调用出错"
                        break
                if stop:
                    break
            if stop:
                break
    rep = {"mode": mode, "stop": stop, "calls": {f"{k[0]}/{k[1]}": v for k, v in n_calls.items()}, "u21b_spent_usd": round(my_spent(cfg, offline_root), 6)}
    print(json.dumps(rep, ensure_ascii=False, indent=1))
    return rep


# ============================================================================ 计分（盲审之前的保守口径）
def _results(out: Path, mode: str) -> list[dict]:
    p = out / ("results.jsonl" if mode == "real" else "results_mock.jsonl")
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def _decisions(res: list[dict]) -> dict:
    d: dict = defaultdict(dict)
    for r in res:
        for i, v in r["reviews"].items():
            d[(r["layer"], r["model"])][(r["unit"], i)] = v["decision"]
    return d


def summarize(out: Path, mode: str) -> dict:
    samples = json.loads((out / "samples.json").read_text(encoding="utf-8"))
    units = {(u["layer"], u["unit"]): u for u in samples["units"]}
    res = _results(out, mode)
    dec = _decisions(res)
    cost: dict = defaultdict(lambda: {"calls": 0, "usd": 0.0, "in_tokens": 0, "out_tokens": 0, "errors": 0, "cached": 0})
    for r in res:
        c = cost[f"{r['layer']}/{r['model']}"]
        c["calls"] += 1
        c["usd"] += r.get("cost_usd") or 0.0
        c["in_tokens"] += int((r.get("usage") or {}).get("input_tokens", 0) or 0)
        c["out_tokens"] += int((r.get("usage") or {}).get("output_tokens", 0) or 0)
        c["errors"] += bool(r.get("error"))
        c["cached"] += bool(r.get("cached"))
    rep: dict = {"mode": mode, "cost": cost}
    rate = U21.rate
    for m in ("sonnet", "haiku"):
        dc, dp = dec.get(("C", m), {}), dec.get(("P", m), {})
        err = {k: units[("P", k[0])]["labels"][k[1]] for k in dp if units[("P", k[0])]["labels"].get(k[1], {}).get("label") == "error"}
        cln = [k for k in dc if units[("C", k[0])]["labels"].get(k[1], {}).get("label") == "clean"]
        row = {"H1_error_flagged(存疑)": rate(sum(dp[k] == "存疑" for k in err), len(err)),
               "error_flagged_or_unsure": rate(sum(dp[k] != "通过" for k in err), len(err)),
               "H2_conservative_clean_flagged(存疑)": rate(sum(dc[k] == "存疑" for k in cln), len(cln)),
               "clean_unsure": rate(sum(dc[k] == "无法判断" for k in cln), len(cln))}
        cats = defaultdict(list)
        for k, v in err.items():
            cats[v["category"]].append(dp[k] == "存疑")
        row["error_by_category"] = {c: rate(sum(v), len(v)) for c, v in sorted(cats.items())}
        ctx = [k for k in dp if units[("P", k[0])]["labels"].get(k[1], {}).get("label") == "context" and k in dc]
        row["context_same_as_C"] = rate(sum(dp[k] == dc[k] for k in ctx), len(ctx))
        rep[m] = row
    s, h = {}, {}
    for layer in ("C", "P"):
        lab = {("C"): "clean", ("P"): "error"}[layer]
        for k, v in dec.get((layer, "sonnet"), {}).items():
            if units[(layer, k[0])]["labels"].get(k[1], {}).get("label") == lab:
                s[(layer, *k)] = v
        for k, v in dec.get((layer, "haiku"), {}).items():
            if units[(layer, k[0])]["labels"].get(k[1], {}).get("label") == lab:
                h[(layer, *k)] = v
    both = [k for k in s if k in h]
    if both:
        b = sum(s[k] == "存疑" and h[k] != "存疑" for k in both)
        c = sum(h[k] == "存疑" and s[k] != "存疑" for k in both)
        rep["sonnet_vs_haiku"] = {"pairs": len(both), "sonnet_only": b, "haiku_only": c, "mcnemar_p": U21.mcnemar_exact(b, c)}
    (out / f"summary_{mode}.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    return rep


def estimate(out: Path) -> dict:
    """按实际上下文估算：输入 0.3863 tokens / 字节（U21 试跑），输出按 U21 全量 S-a 每条 tokens（Sonnet 40.6、Haiku 85.1）。"""
    import yaml
    cfg = yaml.safe_load((REPO / "configs/v2/llm_budget.yaml").read_text(encoding="utf-8"))
    samples = json.loads((out / "samples.json").read_text(encoding="utf-8"))
    prices = {"sonnet": cfg["claude"]["models"]["claude-sonnet-5-5"], "haiku": cfg["claude"]["models"]["claude-haiku-5-5"]["tiers"][0]}
    per_item = {"sonnet": 40.6, "haiku": 85.1}
    sizes = [(u["layer"], len(json.dumps(SR.build_messages(unit_items(u, samples)), ensure_ascii=False).encode("utf-8")), len(u["review_ids"]))
             for u in samples["units"]]
    est: dict = {"calls_per_model": dict(Counter(x[0] for x in sizes)), "mean_bytes": round(sum(x[1] for x in sizes) / len(sizes))}
    tot = stress = worst = 0.0
    for m, p in prices.items():
        v = sum((0.3863 * nb * p["input"] + per_item[m] * k * p["output"]) / 1e6 for _, nb, k in sizes)
        vs = sum((0.3863 * nb * p["input"] + 2 * per_item[m] * k * p["output"]) / 1e6 for _, nb, k in sizes)
        vw = sum((nb * p["cache_write_1h"] + SR.MAX_TOKENS * p["output"]) / 1e6 for _, nb, _k in sizes)
        est[m] = {"central_usd": round(v, 3), "output_x2_usd": round(vs, 3), "reserve_worst_usd": round(vw, 3)}
        tot, stress, worst = tot + v, stress + vs, worst + vw
    est["total"] = {"central_usd": round(tot, 3), "output_x2_usd": round(stress, 3), "reserve_worst_usd": round(worst, 3), "soft_cap_usd": SOFT_CAP_USD}
    (out / "cost_estimate.json").write_text(json.dumps(est, ensure_ascii=False, indent=1), encoding="utf-8")
    return est


# ============================================================================ 盲审（预登记 §7）
def allocate(flagged_strata: Counter, n: int) -> dict:
    """按比例分配 n 条到各层：最大余数法，并列时按层名排序。"""
    total = sum(flagged_strata.values())
    quota = {k: n * v / total for k, v in flagged_strata.items()}
    alloc = {k: int(q) for k, q in quota.items()}
    rest = n - sum(alloc.values())
    for k in sorted(quota, key=lambda k: (-(quota[k] - alloc[k]), str(k)))[:rest]:
        alloc[k] += 1
    return alloc


def match_controls(flagged: list[tuple], pool: list[tuple], stratum: Any, n: int, rng: random.Random) -> tuple[list[tuple], dict]:
    """从 pool 抽 n 条，层的比例匹配 flagged；某层不够时取尽，缺额先在同 claim_type 的层补，再在全部层按层名顺序补。"""
    by: dict = defaultdict(list)
    for x in pool:
        by[stratum(x)].append(x)
    base = Counter(stratum(x) for x in flagged) or Counter(stratum(x) for x in pool)
    alloc = allocate(base, min(n, len(pool)))
    picked, short = [], 0
    log = {"alloc": {str(k): v for k, v in sorted(alloc.items(), key=str)}, "filled": {}}
    for k in sorted(alloc, key=str):
        take = min(alloc[k], len(by[k]))
        chosen = rng.sample(by[k], take)
        picked += chosen
        by[k] = [x for x in by[k] if x not in chosen]
        if take < alloc[k]:
            short += alloc[k] - take
            for sib in sorted(by, key=str):
                if sib[0] == k[0] and short and by[sib]:
                    t = min(short, len(by[sib]))
                    extra = rng.sample(by[sib], t)
                    picked += extra
                    by[sib] = [x for x in by[sib] if x not in extra]
                    short -= t
                    log["filled"][str(sib)] = log["filled"].get(str(sib), 0) + t
    for k in sorted(by, key=str):
        if not short:
            break
        t = min(short, len(by[k]))
        if t:
            extra = rng.sample(by[k], t)
            picked += extra
            by[k] = [x for x in by[k] if x not in extra]
            short -= t
            log["filled"][str(k)] = log["filled"].get(str(k), 0) + t
    return picked, log


EV_KEYS = (("表", "table"), ("代码", "ticker"), ("报告期", "end_date"), ("公告日", "ann_date"), ("交易日", "trade_date"),
           ("字段", "field"), ("记录值", "record_value"), ("单位", "record_unit"))
ITEM_FIELDS = ("value", "unit", "period", "subject", "scope", "formula")
FORBID = ("decision", "category", "reason", "sonnet", "haiku", "claude", "存疑", "审核器", "无法判断", "扰动", "label", "clean", "control",
          "flagged", "对照", "分组", "模型", "group")


def _ev_rows(c: dict, evidence: dict) -> list[dict]:
    out = []
    for e in c.get("evidence") or []:
        v = SR._evidence_view(e, evidence) or {}
        row = {"evidence_id": str(e.get("evidence_id") or "")}
        row.update({en: v.get(cn) for cn, en in EV_KEYS})
        out.append(row)
    return out


def make_packet(out: Path, blind: Path, mode: str) -> dict:
    samples = json.loads((out / "samples.json").read_text(encoding="utf-8"))
    dec = _decisions(_results(out, mode)).get(("C", "sonnet"), {})
    cu = {u["unit"]: u for u in samples["units"] if u["layer"] == "C"}
    if not dec or len(dec) != sum(len(u["review_ids"]) for u in cu.values()):
        raise SystemExit(f"C 批次的 Sonnet 结果不完整（{len(dec)} 条），不能生成盲审包")
    flagged = sorted(k for k, d in dec.items() if d == "存疑")
    pool = sorted(k for k, d in dec.items() if d != "存疑")

    def stratum(k: tuple) -> tuple:
        c = next(x for x in cu[k[0]]["claims"] if x["local_id"] == k[1])
        return (str(c.get("claim_type")), bool(c.get("inputs")))
    rng = random.Random(SEED_CONTROL)
    ctrl, log = match_controls(flagged, pool, stratum, N_CONTROL, rng)
    mix = [(k, "flagged") for k in flagged] + [(k, "control") for k in ctrl]
    rng.shuffle(mix)
    codes = rng.sample(range(10000, 100000), len(mix))
    rows, key = [], {}
    for ((un, lid), group), code in zip(mix, codes, strict=True):
        u = cu[un]
        by = {c["local_id"]: c for c in u["claims"]}
        ev = samples["evidence"][un]
        c = by[lid]
        aid = f"B{code}"
        evs = _ev_rows(c, ev)
        periods = [e["end_date"] for e in evs if e["end_date"]]
        ins = []
        for i in c.get("inputs") or []:
            ci = by.get(i)
            ie = _ev_rows(ci, ev) if ci else []
            periods += [e["end_date"] for e in ie if e["end_date"]]
            ins.append({"id": i, "claim_type": ci.get("claim_type") if ci else None, "text": ci.get("text") if ci else None,
                        "value": ci.get("value") if ci else None, "unit": ci.get("unit") if ci else None, "evidence": ie})
        row = {"id": aid, "ticker": u["ticker"], "report_period": sorted(set(periods)), "claim_type": c.get("claim_type"), "text": c.get("text")}
        row.update({f: c.get(f) for f in ITEM_FIELDS})
        row["inputs"] = ins
        row["evidence"] = evs
        rows.append(row)
        key[aid] = {"group": group, "layer": "C", "unit": un, "local_id": lid, "stratum": list(stratum((un, lid)))}
    text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    hits = sum(text.count(_esc(g["text"])) for g in samples["perturbations"])
    if hits:
        raise IsolationError(f"盲审包里出现扰动文本 {hits} 次")
    blind.mkdir(parents=True, exist_ok=True)
    (blind / "packet.jsonl").write_text(text, encoding="utf-8")
    meta = {"seed": SEED_CONTROL, "n_flagged": len(flagged), "n_control": len(ctrl), "control_pool": len(pool), "control_allocation": log,
            "perturbed_text_hits": hits, "packet_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}
    (blind / "key.json").write_text(json.dumps({"meta": meta, "items": key}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    forbid = {w: len(re.findall(re.escape(w), text, flags=re.I)) for w in FORBID}
    return {**meta, "rows": len(rows), "forbidden_string_hits": {k: v for k, v in forbid.items() if v}}


def unblind(out: Path, blind: Path, verdicts: Path, mode: str) -> dict:
    """预登记 §6、§7：主判定值只计 correct；correct + unsure 另报，两个口径对 ≤ 2% 的结论不同时按未满足计。"""
    rep = summarize(out, mode)
    s = rep["sonnet"]
    key = json.loads((blind / "key.json").read_text(encoding="utf-8"))["items"]
    v = {}
    for line in verdicts.read_text(encoding="utf-8").splitlines():
        if line.strip():
            o = json.loads(line)
            v[o["id"]] = o["verdict"]
    if set(v) != set(key):
        raise SystemExit(f"判定编号与 key 不一致：判定 {len(v)} 条，key {len(key)} 条")
    fl = [k for k, e in key.items() if e["group"] == "flagged"]
    n = s["H2_conservative_clean_flagged(存疑)"]["n"]
    c = Counter(v[k] for k in fl)
    main, broad = U21.rate(c["correct"], n), U21.rate(c["correct"] + c["unsure"], n)
    h1 = s["H1_error_flagged(存疑)"]
    h1_ok = h1["rate"] is not None and h1["rate"] >= H1_GATE      # 没有数据按未满足计
    h2_ok = main["rate"] is not None and main["rate"] <= H2_GATE and broad["rate"] <= H2_GATE
    r = {"H1": h1, "H1_met": h1_ok, "H2_main": main, "H2_correct_plus_unsure": broad, "H2_met": h2_ok,
         "flagged_verdicts": dict(c), "control_verdicts": dict(Counter(v[k] for k, e in key.items() if e["group"] == "control")),
         "supported": bool(h1_ok and h2_ok)}
    (out / f"unblinded_{mode}.json").write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    return r


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["samples", "isolation", "estimate", "run", "summary", "packet", "unblind"])
    ap.add_argument("--out", type=Path, default=OUT_ROOT / "e1")
    ap.add_argument("--mode", choices=["mock", "real"], default="mock")
    ap.add_argument("--approved", default=None)
    ap.add_argument("--limit-outputs", type=int, default=None)
    ap.add_argument("--models", default="sonnet,haiku")
    ap.add_argument("--layers", default="C,P")
    ap.add_argument("--blind", type=Path, default=Path("/home/lenovo/c3_scratch/u21b_blind"))
    ap.add_argument("--verdicts", type=Path, default=None)
    a = ap.parse_args(argv)
    if a.cmd == "samples":
        print(json.dumps(build_samples(a.out), ensure_ascii=False, indent=1))
    elif a.cmd == "isolation":
        samples = json.loads((a.out / "samples.json").read_text(encoding="utf-8"))
        print(json.dumps(assert_isolation(samples, load_raw(), u21_units()), ensure_ascii=False, indent=1))
    elif a.cmd == "estimate":
        print(json.dumps(estimate(a.out), ensure_ascii=False, indent=1))
    elif a.cmd == "run":
        run(a.out, a.mode, a.models.split(","), a.layers.split(","), a.limit_outputs, a.approved)
    elif a.cmd == "summary":
        print(json.dumps(summarize(a.out, a.mode), ensure_ascii=False, indent=1))
    elif a.cmd == "packet":
        print(json.dumps(make_packet(a.out, a.blind, a.mode), ensure_ascii=False, indent=1))
    else:
        if a.verdicts is None:
            raise SystemExit("unblind 必须给 --verdicts")
        print(json.dumps(unblind(a.out, a.blind, a.verdicts, a.mode), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
