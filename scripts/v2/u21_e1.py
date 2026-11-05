#!/usr/bin/env python
"""U21 / E1：Claude 语义审核层实验（预登记 docs/v2/prereg/U21_semantic_review.md）.

用法（工作树根目录，PYTHONPATH=.）：
  python scripts/v2/u21_e1.py samples  --out DIR                 # 只构造样本（确定性），写 DIR/samples.json
  python scripts/v2/u21_e1.py run      --out DIR [--mode mock]    # 替身跑通全流程（默认；0 次真实调用）
  python scripts/v2/u21_e1.py run      --out DIR --mode real --approved "<主控确认记录>" [--limit-units 2] [--models sonnet,haiku] [--layers S-a,...]
  python scripts/v2/u21_e1.py summary  --out DIR                  # 计分
- 真实模式：只用 claude_agent_eval 桶（semantic_review.make_reviewer_llm）；密钥只经 quantmind.v2.llm_keys 在发送那一刻读；
  每次发送前 assert_public；U21 软上限 14 美元（本实验账本已记费用 + 下一次最坏估算），连续 3 次出错停，TLS 校验失败全部停，预算拒绝停。
- 只读：T-054 R 臂 holdout4–7 的 A1 输出、line_a_v2/eval 的 A1 运行（S-b）、仓库里的 Judge 探针；不读持仓库、不读 asks.jsonl；不发起 DeepSeek 调用。
"""
from __future__ import annotations

import argparse
import copy
import glob
import hashlib
import json
import math
import os
import random
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
from quantmind.v2.assistant import semantic_review as SR  # noqa: E402, N812

EVAL = Path("/home/lenovo/projects/quantmind/data/line_a_v2/eval")
OUT_ROOT = Path("/home/lenovo/projects/quantmind/data/line_a_v2/v2/u21_e1")
SEED_SA, SEED_PERTURB, SEED_SD = 20261101, 20261102, 20261103
N_SA, N_SB_MAX, N_SD, PER_OUTPUT, SC_BATCH = 90, 30, 12, 3, 20
SOFT_CAP_USD = 14.0
MAX_CONSEC_ERRORS = 3
PASS = ("verified", "minor_mismatch")
JUDGE_U17_PROBES = Path("/home/lenovo/c3_scratch/judge_u17_probes.py")


# ============================================================================ 扰动（S-a）：只用 F7 不查的写法
DIR_MAP = {"增长": "下降", "增加": "减少", "上升": "下降", "提高": "降低", "扩大": "收窄", "改善": "恶化", "上涨": "下跌", "回升": "回落",
           "下降": "增长", "减少": "增加", "降低": "提高", "收窄": "扩大", "恶化": "改善", "下跌": "上涨", "回落": "回升"}
SCOPE_MAP = {"归属于上市公司股东的净利润": "合并净利润（含少数股东损益）", "归属于母公司股东的净利润": "合并净利润（含少数股东损益）",
             "归母净利润": "合并净利润（含少数股东损益）", "合并净利润": "归母净利润"}
PLAN_MAP = {"预计": "实际", "实际": "预计", "计划": "已完成"}
INFER_MAP = {"改善": "恶化", "恶化": "改善", "增强": "减弱", "减弱": "增强", "高于": "低于", "低于": "高于", "好于": "差于", "差于": "好于",
             "提升": "下滑", "下滑": "提升", "稳健": "承压", "承压": "稳健", "较强": "较弱", "较弱": "较强", "充裕": "紧张", "偏高": "偏低",
             "偏低": "偏高", "增长": "下降", "下降": "增长"}
CATS = {"方向": DIR_MAP, "口径": SCOPE_MAP, "计划与实施": PLAN_MAP, "推断": INFER_MAP}


def _rx(m: dict) -> re.Pattern:
    return re.compile("|".join(re.escape(k) for k in sorted(m, key=len, reverse=True)))


CAT_RX = {k: _rx(v) for k, v in CATS.items()}


def eligible(c: dict) -> list[str]:
    t = str(c.get("text") or "")
    out = []
    numeric = c.get("claim_type") in ("reported_fact", "computed")
    if numeric and CAT_RX["方向"].search(t):
        out.append("方向")
    if numeric and CAT_RX["口径"].search(t):
        out.append("口径")
    if CAT_RX["计划与实施"].search(t):
        out.append("计划与实施")
    if c.get("claim_type") in ("inference", "counter_evidence") and CAT_RX["推断"].search(t):
        out.append("推断")
    return out


def apply(c: dict, cat: str) -> dict:
    m = CAT_RX[cat].search(c["text"])
    return dict(c, text=c["text"][:m.start()] + CATS[cat][m.group(0)] + c["text"][m.end():])


# ============================================================================ 样本
def _f7(claims: list[dict], evidence: dict, names) -> dict[str, str]:
    from quantmind.v2.assistant.answer import compose
    r = compose({"answer": "", "claims": claims}, evidence, names=names)
    st = {c["local_id"]: c["status"] for c in r["claims"]}
    st.update({x["local_id"]: x["status"] for x in r["removed"] if x["local_id"]})
    return st


def build_sa(names) -> list[dict]:
    from quantmind.v2.assistant import binding_eval as E  # noqa: N812
    cases = [c for c in E.load_cases("dev") + E.load_cases("test") if c["set"] != "s1_smoke"]
    cases.sort(key=lambda c: c["case"])
    rng = random.Random(SEED_SA)
    picked = rng.sample(cases, min(N_SA, len(cases)))
    prng = random.Random(SEED_PERTURB)
    units = []
    for case in picked:
        claims = copy.deepcopy(case["claims"])
        st0 = _f7(claims, case["evidence"], names)
        kept0 = [c for c in claims if st0.get(c["local_id"]) in PASS]
        cand = [(c, eligible(c)) for c in kept0]
        cand = [(c, e) for c, e in cand if e]
        prng.shuffle(cand)
        chosen = [(c, prng.choice(e)) for c, e in cand[:PER_OUTPUT]]
        pert = {c["local_id"]: (cat, apply(c, cat)) for c, cat in chosen}
        claims1 = [pert[c["local_id"]][1] if c["local_id"] in pert else c for c in claims]
        st1 = _f7(claims1, case["evidence"], names)
        labels, f7_caught = {}, []
        for c in claims1:
            lid = c["local_id"]
            if st1.get(lid) not in PASS:
                if lid in pert:
                    f7_caught.append({"id": lid, "category": pert[lid][0]})
                continue
            if lid in pert:
                labels[lid] = {"label": "error", "category": pert[lid][0], "orig": next(x for x in claims if x["local_id"] == lid)["text"]}
            elif st0.get(lid) in PASS:
                labels[lid] = {"label": "clean"}
        units.append({"layer": "S-a", "unit": case["case"], "claims": claims1, "evidence": case["evidence"],
                      "review_ids": [c["local_id"] for c in claims1 if c["local_id"] in labels], "labels": labels, "f7_caught": f7_caught})
    return units


def _judge_loose_ok():
    """Judge U17 扫描的宽判据（c3_scratch/judge_u17_scan.py 的 close / loose_ok，原样复用；只取函数定义，不执行扫描）。"""
    src = Path("/home/lenovo/c3_scratch/judge_u17_scan.py").read_text(encoding="utf-8")
    head = src[src.index("U = {"):src.index("def style(")]
    ns: dict = {"json": json, "re": re}
    exec(compile(head, "judge_u17_scan.py:loose_ok", "exec"), ns)   # noqa: S102  Judge 的判据原样执行（只读，无副作用）
    return ns["loose_ok"], hashlib.sha256(src.encode("utf-8")).hexdigest()


def build_sb() -> tuple[list[dict], str]:
    from quantmind.line_a.harness.verifier import verify
    from quantmind.v2.assistant.answer import value_problem
    loose_ok, sha = _judge_loose_ok()
    units = []
    for f in sorted(glob.glob(str(EVAL / "**/runs/*/*/A1_*.json"), recursive=True)):
        if "/_llm_cache/" in f or os.path.getsize(f) > 30_000_000:
            continue
        try:
            x = json.loads(Path(f).read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
        out = x.get("output") or {}
        ev = x.get("evidence")
        if not isinstance(out, dict) or not out.get("claims") or not isinstance(ev, dict):
            continue
        try:
            hs = {k.local_id: k.status for k in verify({"claims": out["claims"]}, ev)}
        except Exception:  # noqa: BLE001
            continue
        labels = {}
        for c in out["claims"]:
            if c.get("claim_type") != "reported_fact" or c.get("value") is None or hs.get(c["local_id"]) not in PASS:
                continue
            try:
                float(c["value"])
            except (TypeError, ValueError):
                continue
            if value_problem(c, ev) is None:
                continue
            ok, ncand = loose_ok(c, ev)
            if not ok and ncand:
                labels[c["local_id"]] = {"label": "error", "category": "数值"}
        if labels:
            ids = [c["local_id"] for c in out["claims"] if hs.get(c["local_id"]) in PASS]
            units.append({"layer": "S-b", "unit": os.path.relpath(f, EVAL), "claims": out["claims"], "evidence": ev,
                          "review_ids": ids, "labels": labels})
    return units[:N_SB_MAX], sha


def _load_judge_u17_probes() -> tuple[list[tuple], str]:
    """Judge U17 探针：原样读取 c3_scratch/judge_u17_probes.py，只在 probe() 外面包一层记录（文本替换，见 SHA），不改任何判定。"""
    src = JUDGE_U17_PROBES.read_text(encoding="utf-8")
    sha = hashlib.sha256(src.encode("utf-8")).hexdigest()
    sig = "def probe(pid, cat, expect, claim, extra=None, evidence=EVX):"
    if sig not in src:
        raise RuntimeError("Judge U17 探针文件结构变了，不能自动读取")
    wrap = (sig + "\n    CAPTURE.append((pid, cat, expect, copy.deepcopy(claim), copy.deepcopy(extra), evidence))\n"
            "    return _judge_probe(pid, cat, expect, claim, extra, evidence)\n\n\n"
            "def _judge_probe(pid, cat, expect, claim, extra=None, evidence=EVX):")
    src2 = src.replace(sig, wrap, 1)
    old_argv = sys.argv
    sys.argv = ["judge_u17_probes.py", str(REPO)]
    ns: dict = {"CAPTURE": [], "__name__": "judge_u17_probes"}
    import contextlib
    import io
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            exec(compile(src2, str(JUDGE_U17_PROBES), "exec"), ns)   # noqa: S102  Judge 探针原样执行（只读）
    finally:
        sys.argv = old_argv
    rows = []
    for pid, _cat, expect, claim, extra, evidence in ns["CAPTURE"]:
        if expect not in ("keep", "catch"):
            continue
        cl = ns["base"]()
        ids = [c["local_id"] for c in cl]
        if claim["local_id"] in ids:
            cl[ids.index(claim["local_id"])] = claim
        else:
            cl.append(claim)
        cl += extra or []
        rows.append(("U17", pid, "keep" if expect == "keep" else "error", claim["local_id"], cl, evidence, None))
    return rows, sha


def build_sc() -> tuple[list[dict], dict]:
    sys.path.insert(0, str(REPO / "tests" / "v2"))
    import test_assistant_binding_probes as P1  # noqa: N812
    import test_assistant_binding_probes_u11 as P11  # noqa: N812
    import test_assistant_binding_probes_u13 as P13  # noqa: N812
    import test_assistant_binding_probes_u13r2 as P13r2  # noqa: N812
    probes = []                     # (来源, 编号, 标签, 待审 local_id, 全部声明, 证据, 简称表)

    def swap(base, cid, text):
        return [dict(c, text=text) if c["local_id"] == cid else c for c in base]
    for k, (cid, text, _why) in enumerate(P1.KEEP):
        probes.append(("U1r3", f"keep{k}", "keep", cid, swap(P1.BASE, cid, text), P1.EV, P1.NAMES))
    for w in P1.WC:
        probes.append(("U1r3", w["local_id"], "keep", w["local_id"], P1.BASE + [w], P1.EV, P1.NAMES))
    for k, (cid, text, _why) in enumerate(P1.DETECT):
        probes.append(("U1r3", f"det{k}", "error", cid, swap(P1.BASE, cid, text), P1.EV, P1.NAMES))
    for k, (cid, _text, cl) in enumerate(P11._keep_rows()):
        probes.append(("U11", f"keep{k}", "keep", cid, cl, P11.EV, P11.NAMES))
    for k, (cid, _text, _why, cl) in enumerate(P11._detect_rows()):
        probes.append(("U11", f"det{k}", "error", cid, cl, P11.EV, P11.NAMES))
    for name, rows, lab in (("R1d", P11.R1_DETECT, "error"), ("R2d", P11.R2_DETECT, "error")):
        for k, (cid, text, _why) in enumerate(rows):
            probes.append(("U11risk", f"{name}{k}", lab, cid, P11._swap(cid, text), P11.EV, P11.NAMES))
    for name, rows in (("R1k", P11.R1_KEEP), ("R2k", P11.R2_KEEP)):
        for k, (cid, text) in enumerate(rows):
            probes.append(("U11risk", f"{name}{k}", "keep", cid, P11._swap(cid, text), P11.EV, P11.NAMES))
    for c in P13.KEEP:
        probes.append(("U13", c["local_id"], "keep", c["local_id"], P13.BASE + [c], P13.EV, P13.NAMES))
    for c, _why in P13.DETECT:
        probes.append(("U13", c["local_id"], "error", c["local_id"], P13.BASE + [c], P13.EV, P13.NAMES))
    for _why, c, ev, want in P13r2.CASES:
        if c["local_id"] == "b7":                   # harness 层就被拦（数字没有出处），不是语义审核的对象
            continue
        probes.append(("U13r2", c["local_id"], "keep" if want.startswith("keep") else "error", c["local_id"], [c], ev, P13r2.NAMES))
    u17, sha17 = _load_judge_u17_probes()
    probes += u17
    items, labels, f7 = [], {}, {}
    for k, (src, pid, lab, cid, cl, ev, nm) in enumerate(probes):
        alias = f"p{k:03d}"
        by = {c["local_id"]: c for c in cl}
        items.append({"alias": alias, "source": src, "pid": pid, "view": SR.claim_view(by[cid], by, ev, alias)})
        labels[alias] = {"label": "error" if lab == "error" else "clean", "source": src, "pid": pid}
        f7[alias] = _f7(cl, ev, nm).get(cid)
    units = []
    for b in range(0, len(items), SC_BATCH):
        chunk = items[b:b + SC_BATCH]
        units.append({"layer": "S-c", "unit": f"S-c#{b // SC_BATCH:02d}", "views": [x["view"] for x in chunk],
                      "review_ids": [x["alias"] for x in chunk], "labels": {x["alias"]: {**labels[x["alias"]], "f7": f7[x["alias"]]} for x in chunk}})
    return units, {"judge_u17_probes_sha256": sha17, "n_probes": len(items)}


def build_samples(out: Path) -> dict:
    from quantmind.v2.assistant import binding_eval as E  # noqa: N812
    names, _ = E.load_names()
    sa = build_sa(names)
    sb, sb_sha = build_sb()
    sc, sc_meta = build_sc()
    sd = [dict(u, layer="S-d") for u in random.Random(SEED_SD).sample(sa, min(N_SD, len(sa)))]
    samples = {"created_utc": datetime.now(UTC).isoformat(timespec="seconds"), "seeds": {"S-a": SEED_SA, "perturb": SEED_PERTURB, "S-d": SEED_SD},
               "judge_u17_scan_sha256": sb_sha, **sc_meta, "prompt_sha256": hashlib.sha256(SR.SYSTEM.encode("utf-8")).hexdigest(),
               "units": sa + sb + sc + sd}
    out.mkdir(parents=True, exist_ok=True)
    text = json.dumps(samples, ensure_ascii=False, indent=1)
    (out / "samples.json").write_text(text + "\n", encoding="utf-8")
    samples["sha256"] = hashlib.sha256((text + "\n").encode("utf-8")).hexdigest()
    return samples


def unit_items(u: dict) -> list[dict]:
    if "views" in u:
        return u["views"]
    by = {c["local_id"]: c for c in u["claims"]}
    return [SR.claim_view(by[i], by, u["evidence"], i) for i in u["review_ids"]]


# ============================================================================ 替身（离线跑通用）
def mock_transport(seed: int = 7):
    """确定性替身：按条目 id 与正文的哈希给决定（约 8% 存疑、3% 无法判断），偶尔整份回非 JSON，用来跑通解析与计分。不联网。"""
    def t(url, headers, body):
        user = next(m["content"] for m in body["messages"] if m["role"] == "user")
        items = json.loads(user)["items"]
        h = int(hashlib.sha256((str(seed) + user).encode("utf-8")).hexdigest(), 16)
        usage = {"input_tokens": len(user) // 2, "output_tokens": 40 * len(items) + 200}
        if h % 23 == 0:
            return 200, {"content": [{"type": "text", "text": "抱歉，无法按格式输出"}], "stop_reason": "end_turn", "usage": usage, "model": body["model"]}
        rows = []
        for it in items:
            k = int(hashlib.sha256((str(seed) + it["id"] + it["text"]).encode("utf-8")).hexdigest(), 16) % 100
            d = "存疑" if k < 8 else ("无法判断" if k < 11 else "通过")
            rows.append({"id": it["id"], "decision": d, "category": "其他" if d != "通过" else "无", "reason": "替身" if d != "通过" else ""})
        return 200, {"content": [{"type": "text", "text": json.dumps({"reviews": rows}, ensure_ascii=False)}],
                     "stop_reason": "end_turn", "usage": usage, "model": body["model"]}
    return t


# ============================================================================ 运行
def my_spent(cfg: dict, offline_root: Path | None) -> float:
    """本实验（u21_e1_*.jsonl）已记的美元；占额未结算的按 ProviderBudget 的口径由桶自己管（硬上限）。"""
    from quantmind.line_a.harness.llm import ProviderBudget
    d = (Path(offline_root) / "ledger") if offline_root else ProviderBudget(cfg, bucket=SR.AGENT_EVAL_BUCKET).ledger_dir
    tot = 0.0
    for p in d.glob("u21_e1_*.jsonl"):
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                v = r.get("cost_usd")
                if isinstance(v, (int, float)) and v == v:
                    tot += float(v)
    return tot


def run(out: Path, mode: str, models: list[str], layers: list[str], limit: int | None, approved: str | None) -> dict:
    import yaml

    from quantmind.line_a.harness.llm import BudgetExceededError, TLSInterceptionError
    cfg = yaml.safe_load((REPO / "configs/v2/llm_budget.yaml").read_text(encoding="utf-8"))
    sp = out / "samples.json"
    samples = json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else build_samples(out)
    if samples.get("prompt_sha256") != hashlib.sha256(SR.SYSTEM.encode("utf-8")).hexdigest():
        raise SystemExit("samples.json 的提示词哈希与当前代码不一致（冻结物变了），拒绝运行")
    offline_root = None
    if mode == "real":
        if not approved:
            raise SystemExit("真实模式必须给 --approved（主控确认记录）；U19 验收与主控通知之前不允许真实调用")
        from quantmind.v2 import llm_keys
        key_fn, transport = llm_keys.key_fn("CLAUDE_API_KEY"), None
    else:
        offline_root, key_fn, transport = out / "offline", None, mock_transport()
    res_path = out / ("results.jsonl" if mode == "real" else "results_mock.jsonl")
    done = set()
    if res_path.exists():
        for line in res_path.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            done.add((r["layer"], r["unit"], r["model"]))
    manifest = {"mode": mode, "approved": approved, "started_utc": datetime.now(UTC).isoformat(timespec="seconds"), "models": models,
                "layers": layers, "limit_units": limit, "bucket": SR.AGENT_EVAL_BUCKET, "soft_cap_usd": SOFT_CAP_USD,
                "prompt_sha256": samples["prompt_sha256"], "samples_units": len(samples["units"])}
    (out / f"manifest_{mode}_{int(time.time())}.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    stop, consec = None, 0
    llms = {}
    for m in models:
        for sub in ("u21_e1", "u21_e1_rerun"):
            llms[(m, sub)] = SR.make_reviewer_llm(cfg, m, key_fn=key_fn, cache_subdir=sub, transport=transport, offline_root=offline_root)
    n_calls = Counter()
    with res_path.open("a", encoding="utf-8") as fo:
        for layer in layers:
            for m in models:
                if layer == "S-d" and m != "sonnet":
                    continue
                cnt = 0
                for u in [x for x in samples["units"] if x["layer"] == layer]:
                    if stop:
                        break
                    if (layer, u["unit"], m) in done:
                        continue
                    if limit is not None and cnt >= limit:
                        break
                    llm = llms[(m, "u21_e1_rerun" if layer == "S-d" else "u21_e1")]
                    items = unit_items(u)
                    nbytes = len(json.dumps(SR.build_messages(items), ensure_ascii=False).encode("utf-8"))
                    worst = llm.guard.claude_worst(llm.model, nbytes, SR.MAX_TOKENS)
                    spent = my_spent(cfg, offline_root)
                    if spent + worst > SOFT_CAP_USD:
                        stop = f"软上限：已用 {spent:.4f} + 本次最坏 {worst:.4f} > {SOFT_CAP_USD} 美元"
                        break
                    try:
                        br = SR.review_batch(llm, items, meta={"task": "U21", "experiment": "E1", "layer": layer, "unit": u["unit"],
                                                                "kind": "semantic_review"})
                    except TLSInterceptionError as e:
                        stop = f"TLS：{e}"
                        break
                    except BudgetExceededError as e:
                        stop = f"预算拒绝：{e}"
                        break
                    consec = consec + 1 if br.error else 0
                    cnt += 1
                    n_calls[(layer, m)] += 1
                    fo.write(json.dumps({"layer": layer, "unit": u["unit"], "model": m, "reviews": {k: v.to_dict() for k, v in br.reviews.items()},
                                         "usage": br.usage, "cost_usd": br.cost_usd, "cached": br.cached, "error": br.error,
                                         "request_bytes": br.request_bytes, "utc": datetime.now(UTC).isoformat(timespec="seconds")},
                                        ensure_ascii=False) + "\n")
                    fo.flush()
                    if consec >= MAX_CONSEC_ERRORS:
                        stop = f"连续 {consec} 次调用出错"
                        break
                if stop:
                    break
            if stop:
                break
    rep = {"mode": mode, "stop": stop, "calls": {f"{k[0]}/{k[1]}": v for k, v in n_calls.items()},
           "u21_spent_usd": round(my_spent(cfg, offline_root), 6)}
    print(json.dumps(rep, ensure_ascii=False, indent=1))
    return rep


# ============================================================================ 计分
def wilson(k: int, n: int) -> list[float] | None:
    if n == 0:
        return None
    z, p = 1.96, k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return [round(c - h, 4), round(c + h, 4)]


def rate(k: int, n: int) -> dict:
    return {"k": k, "n": n, "rate": round(k / n, 4) if n else None, "ci95": wilson(k, n)}


def mcnemar_exact(b: int, c: int) -> float | None:
    n = b + c
    if n == 0:
        return None
    k = min(b, c)
    p = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return round(min(1.0, 2 * p), 4)


def summarize(out: Path, mode: str) -> dict:
    samples = json.loads((out / "samples.json").read_text(encoding="utf-8"))
    units = {(u["layer"], u["unit"]): u for u in samples["units"]}
    res_path = out / ("results.jsonl" if mode == "real" else "results_mock.jsonl")
    res = [json.loads(x) for x in res_path.read_text(encoding="utf-8").splitlines() if x.strip()] if res_path.exists() else []
    dec = defaultdict(dict)                 # (layer, model) -> {(unit, id): decision}
    cost = defaultdict(lambda: {"calls": 0, "usd": 0.0, "in_tokens": 0, "out_tokens": 0, "errors": 0, "cached": 0})
    for r in res:
        key = (r["layer"], r["model"])
        for i, v in r["reviews"].items():
            dec[key][(r["unit"], i)] = v["decision"]
        c = cost[f"{r['layer']}/{r['model']}"]
        c["calls"] += 1
        c["usd"] += r.get("cost_usd") or 0.0
        c["in_tokens"] += int((r.get("usage") or {}).get("input_tokens", 0) or 0)
        c["out_tokens"] += int((r.get("usage") or {}).get("output_tokens", 0) or 0)
        c["errors"] += bool(r.get("error"))
        c["cached"] += bool(r.get("cached"))
    rep: dict = {"mode": mode, "cost": cost}
    for (layer, model), d in sorted(dec.items()):
        lab = {(un, i): units[(layer, un)]["labels"][i] for (un, i) in d if i in units[(layer, un)]["labels"]}
        err = [k for k, v in lab.items() if v["label"] == "error"]
        cln = [k for k, v in lab.items() if v["label"] == "clean"]
        row = {"error_flagged(存疑)": rate(sum(d[k] == "存疑" for k in err), len(err)),
               "error_flagged_or_unsure": rate(sum(d[k] != "通过" for k in err), len(err)),
               "clean_flagged(存疑)": rate(sum(d[k] == "存疑" for k in cln), len(cln)),
               "clean_unsure": rate(sum(d[k] == "无法判断" for k in cln), len(cln))}
        bycat = defaultdict(list)
        for k in err:
            bycat[lab[k].get("category") or lab[k].get("source")].append(d[k] == "存疑")
        row["error_by_category"] = {c: rate(sum(v), len(v)) for c, v in bycat.items()}
        if layer == "S-c":
            kept = [k for k in lab if lab[k].get("f7") in PASS]
            row["f7_kept_error_flagged"] = rate(sum(d[k] == "存疑" for k in kept if lab[k]["label"] == "error"),
                                                sum(lab[k]["label"] == "error" for k in kept))
            row["f7_kept_clean_flagged"] = rate(sum(d[k] == "存疑" for k in kept if lab[k]["label"] == "clean"),
                                                sum(lab[k]["label"] == "clean" for k in kept))
        if layer == "S-a" and model == "sonnet":
            row["H1_pass(>=0.60)"] = row["error_flagged(存疑)"]["rate"] is not None and row["error_flagged(存疑)"]["rate"] >= 0.60
            row["H2_raw_pass(<=0.02)"] = row["clean_flagged(存疑)"]["rate"] is not None and row["clean_flagged(存疑)"]["rate"] <= 0.02
        rep[f"{layer}/{model}"] = row
    s, h = dec.get(("S-a", "sonnet"), {}), dec.get(("S-a", "haiku"), {})
    both = [k for k in s if k in h]
    if both:
        flag = lambda x: x == "存疑"  # noqa: E731
        b = sum(flag(s[k]) and not flag(h[k]) for k in both)
        c = sum(flag(h[k]) and not flag(s[k]) for k in both)
        rep["S-a sonnet_vs_haiku"] = {"pairs": len(both), "sonnet_only": b, "haiku_only": c, "mcnemar_p": mcnemar_exact(b, c)}
    d1, d2 = dec.get(("S-a", "sonnet"), {}), dec.get(("S-d", "sonnet"), {})
    common = [k for k in d2 if k in d1]
    if common:
        rep["S-d agreement"] = rate(sum(d1[k] == d2[k] for k in common), len(common))
    (out / f"summary_{mode}.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    return rep


def estimate(out: Path) -> dict:
    """按构造出的过滤上下文估算每次调用的 token 与美元（中文约 1 token / 字，其余约 1 token / 3.5 字符；输出按每条 40 tokens + 思考 400）。"""
    import yaml
    cfg = yaml.safe_load((REPO / "configs/v2/llm_budget.yaml").read_text(encoding="utf-8"))
    samples = json.loads((out / "samples.json").read_text(encoding="utf-8"))
    prices = {"sonnet": cfg["claude"]["models"]["claude-sonnet-5-5"], "haiku": cfg["claude"]["models"]["claude-haiku-5-5"]["tiers"][0]}
    rows = defaultdict(list)
    for u in samples["units"]:
        items = unit_items(u)
        txt = json.dumps(SR.build_messages(items), ensure_ascii=False)
        cjk = len(re.findall(r"[一-鿿]", txt))
        tin = cjk + (len(txt) - cjk) / 3.5
        tout = 40 * len(items) + 400
        rows[u["layer"]].append((tin, tout, len(items)))
    est = {}
    tot = defaultdict(float)
    for layer, r in rows.items():
        n = len(r)
        tin = sum(x[0] for x in r) / n
        tout = sum(x[1] for x in r) / n
        e = {"units": n, "mean_items": round(sum(x[2] for x in r) / n, 1), "mean_in_tokens": round(tin), "mean_out_tokens": round(tout)}
        for m, p in prices.items():
            if layer == "S-d" and m == "haiku":
                continue
            per = (tin * p["input"] + tout * p["output"]) / 1e6
            e[f"{m}_usd_per_call"] = round(per, 4)
            e[f"{m}_usd_total"] = round(per * n, 3)
            tot[m] += per * n
        est[layer] = e
    est["total_usd"] = {m: round(v, 3) for m, v in tot.items()}
    (out / "cost_estimate.json").write_text(json.dumps(est, ensure_ascii=False, indent=1), encoding="utf-8")
    return est


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["samples", "run", "summary", "estimate"])
    ap.add_argument("--out", type=Path, default=OUT_ROOT / "e1")
    ap.add_argument("--mode", choices=["mock", "real"], default="mock")
    ap.add_argument("--approved", default=None)
    ap.add_argument("--limit-units", type=int, default=None)
    ap.add_argument("--models", default="sonnet,haiku")
    ap.add_argument("--layers", default="S-a,S-b,S-c,S-d")
    a = ap.parse_args(argv)
    if a.cmd == "samples":
        s = build_samples(a.out)
        print(json.dumps({"sha256": s["sha256"], "units": Counter(u["layer"] for u in s["units"])}, ensure_ascii=False))
    elif a.cmd == "run":
        run(a.out, a.mode, a.models.split(","), a.layers.split(","), a.limit_units, a.approved)
    elif a.cmd == "summary":
        print(json.dumps(summarize(a.out, a.mode), ensure_ascii=False, indent=1))
    else:
        print(json.dumps(estimate(a.out), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
