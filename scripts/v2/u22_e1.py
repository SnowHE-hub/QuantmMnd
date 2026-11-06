#!/usr/bin/env python
"""U22：Claude 能否代替 DeepSeek 做 A1（预登记 docs/v2/prereg/U22_claude_vs_deepseek.md）.

用法（工作树根目录，PYTHONPATH=.）：
  python scripts/v2/u22_e1.py samples --out DIR --scratch DIR2     # 构造样本 + 离线回放门槛（0 次调用）
  python scripts/v2/u22_e1.py estimate --out DIR                   # 按 R 的实际用量估算费用
  python scripts/v2/u22_e1.py run --out DIR [--mode mock]          # 替身跑通（默认；网络闸门打开，0 次真实调用）
  python scripts/v2/u22_e1.py run --out DIR --mode real --approved "<主控确认记录>" [--limit 2]
  python scripts/v2/u22_e1.py costs --out DIR [--mode real]        # 只看费用、tokens、耗时、出错数（试跑用，不算质量指标）
  python scripts/v2/u22_e1.py verdict --out DIR [--mode real] [--blind FILE]      # 第 6、7 节的计算（对照用，判定由 Judge 重算）
  python scripts/v2/u22_e1.py packet --out DIR --arm HH --blind DIR2 [--mode real]   # 生成盲审包与 key
  python scripts/v2/u22_e1.py unblind --blind DIR2 --verdicts FILE                # 揭盲，算第 8 节的否决

- 只用 claude_agent_eval 桶；密钥只在发送那一刻读；每次发送前过 assert_public；不改 harness/llm.py。
- 提示缓存只在本文件的 ExternalLLM 子类里实现（预登记第 4 节），U16 不导入它。
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import random
import re
import shutil
import socket
import sys
import time
from collections import Counter
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
from quantmind.line_a.harness.llm import (  # noqa: E402
    BudgetExceededError,
    ExternalLLM,
    ProviderBudget,
    ProviderNotSentError,
    TLSInterceptionError,
    canonical,
)

DATA = Path("/home/lenovo/projects/quantmind/data")
LAKE = DATA / "lake"
EVAL = DATA / "line_a_v2" / "eval"
BUCKET = "claude_agent_eval"
HAIKU, SONNET = "claude-haiku-5-5", "claude-sonnet-5-5"
# 种子与时点同 R：holdout4–6 见 scripts/line_a/run_t054.py 的 SETS，holdout7 见 scripts/line_a/passk.py 的 SETS
SETS = {"holdout4": (20261029, ["2023-07-10", "2024-07-10", "2025-03-10", "2026-01-12"]),
        "holdout5": (20261101, ["2023-10-18", "2024-12-16", "2025-07-15", "2026-09-21"]),
        "holdout6": (20261103, ["2023-11-16", "2024-10-17", "2025-08-14", "2026-08-18"]),
        "holdout7": (20261107, ["2024-02-22", "2024-06-19", "2025-11-19", "2026-05-21"])}
SEED_R7, SEED_REST, SEED_BLIND = 20261110, 20261111, 20261112
MAX_EXCLUDED = 16                  # 预登记第 5 节：超过 10% 就停
SOFT_CAP_USD = 6.0
DAILY_CAP_USD = 0.50
KAPPA_MIN = 0.75
COMPLETE_MIN = 0.90
MAX_CONSEC_ERRORS = 3
RECALL_GAP, PROBLEM_GAP, ABSTAIN_MAX, ERROR_MAX = 0.05, 0.02, 0.10, 0.05
BOOT_N, BOOT_SEED = 10_000, 7
FULL_NS = (40, 20, 15, 10, 8, 5)
BASE_CASES = 37                    # 三个完整生产日平均每天研究的案例数
# 预登记第 6 节：每天 tokens（三个完整生产日的平均）。实验前固定，不重算
BASE = {"A1": {"pt": 301_408, "ct": 323_566, "rd": 0},
        "A2": {"pt": 3_281_531, "ct": 432_764, "rd": 2_302_039},
        "A3": {"pt": 1_901_988, "ct": 508_440, "rd": 1_025_137},
        "A4": {"pt": 258_250, "ct": 349_077, "rd": 90_663},
        "A6": {"pt": 6_433_679, "ct": 731_722, "rd": 4_743_290},
        "F9": {"pt": 107_649, "ct": 24_608, "rd": 0}}
PASS = ("verified", "minor_mismatch")
CC = {"type": "ephemeral"}         # 5 分钟 TTL
PRIVATE_MARKERS = ("aum_1e", "formal_plan", "next_rebalance", "orders_next_open", '"equity":', '"cash":',
                   "/.local/share/quantmind/personal")


@dataclass(frozen=True)
class Arm:
    name: str
    model: str
    effort: str
    cache: bool
    single: bool
    n_cases: int | None      # None = 全部 160 案；否则 R7 顺序前 n 案


ARMS = {"HH": Arm("HH", HAIKU, "high", False, True, None),
        "HM": Arm("HM", HAIKU, "medium", False, True, None),
        "SH": Arm("SH", SONNET, "high", False, True, 40),
        "HC1": Arm("HC1", HAIKU, "high", True, True, 20),
        "HCL": Arm("HCL", HAIKU, "high", True, False, 10)}
PASSK = {"HH": 10, "SH": 5}        # pass^k：k = 3，这里是案例数
K = 3
# (臂, 重复)；第 1 次是主运行。贵的放最后（预登记第 10 节）
RUN_ORDER = (("HH", 1), ("HM", 1), ("HC1", 1), ("HCL", 1), ("HH", 2), ("HH", 3), ("SH", 1), ("SH", 2), ("SH", 3))


class SoftCapError(ProviderNotSentError):
    """软上限：这次请求没有发出（chat 会释放占额），全部停。"""


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m


def t054():
    return sys.modules.get("u22_t054_ext") or _load("u22_t054_ext", REPO / "scripts" / "v2" / "t054_ext.py")


def passk():
    return sys.modules.get("u22_passk") or _load("u22_passk", REPO / "scripts" / "line_a" / "passk.py")


def _sha(x: Any) -> str:
    return hashlib.sha256((x if isinstance(x, str) else canonical(x)).encode("utf-8")).hexdigest()


def _rows(p: Path) -> list[dict]:
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()] if p.exists() else []


def _ymd(x: Any) -> str:
    return str(x).replace("-", "")


# ============================================================================ 请求：提示缓存只在这里（不改 llm.py）
def add_cache_markers(body: dict) -> dict:
    """system 块和最后一条消息的最后一个内容块各加一个 cache_control。不修改传入的 body（带回的 thinking 块保持原样）。"""
    b = dict(body)
    if isinstance(b.get("system"), str):
        b["system"] = [{"type": "text", "text": b["system"], "cache_control": dict(CC)}]
    msgs = list(b["messages"])
    last = dict(msgs[-1])
    c = last["content"]
    if isinstance(c, str):
        last["content"] = [{"type": "text", "text": c, "cache_control": dict(CC)}]
    else:
        blocks = [dict(x) for x in c]
        blocks[-1]["cache_control"] = dict(CC)
        last["content"] = blocks
    msgs[-1] = last
    b["messages"] = msgs
    return b


@dataclass
class U22LLM(ExternalLLM):
    """ExternalLLM 只加两件事：可选的 cache_control，发送之前的软上限检查。cache_markers = False 时请求体逐字节不变。"""
    cache_markers: bool = False
    soft_check: Any = None

    def _body(self, messages, tools, json_mode, max_tokens, eff=None) -> dict:
        body = super()._body(messages, tools, json_mode, max_tokens, eff)
        return add_cache_markers(body) if self.cache_markers else body

    def _post(self, body: dict) -> tuple[int, dict]:
        if self.soft_check is not None:
            self.soft_check(self.guard, self.model, body)
        return super()._post(body)


def spent_u22(ledger_dir: Path) -> float:
    """U22 账本已记费用（缓存命中记 0）。"""
    return sum(float(r.get("cost_usd") or 0.0) for p in sorted(Path(ledger_dir).glob("u22_*.jsonl")) for r in _rows(p))


def make_soft_check(ledger_dir: Path, cap: float = SOFT_CAP_USD) -> Callable:
    def check(guard: ProviderBudget, model: str, body: dict) -> None:
        worst = guard.claude_worst(model, len(canonical(body).encode("utf-8")), int(body["max_tokens"]))
        spent = spent_u22(ledger_dir)
        if spent + worst > cap:
            raise SoftCapError(f"软上限：已用 {spent:.4f} + 本次最坏 {worst:.4f} > {cap} 美元")
    return check


def make_llm(cfg: dict, arm: Arm, rep: int, *, key_fn=None, transport=None, offline_root: Path | None = None, today=None,
             bucket: str = BUCKET) -> U22LLM:
    if bucket != BUCKET:
        raise ValueError(f"U22 只用 {BUCKET} 桶，拒绝 {bucket}")
    if arm.model not in cfg["claude"]["models"]:
        raise ValueError(f"{arm.model} 不在价格表里")
    if transport is not None and offline_root is None:
        raise ValueError("离线替身必须给 offline_root（替身的回答进了真实缓存，之后的真实运行会命中替身结果）")
    if transport is None and offline_root is not None:
        raise ValueError("真实调用不能改账本目录（花费不会被计入）")
    b = cfg[BUCKET]
    if offline_root is not None:
        guard = ProviderBudget(cfg, ledger_dir=offline_root / "ledger", bucket=BUCKET, today=today)
        cache_root = offline_root / "llm_cache"
    else:
        guard = ProviderBudget(cfg, bucket=BUCKET, today=today)
        cache_root = Path(b["cache_dir"])
    if guard.ledger_dir.resolve() == Path(cfg["ledger_dir"]).resolve():
        raise ValueError(f"{BUCKET} 桶的账本目录与 U16 的 claude 桶相同，拒绝")
    cache = cache_root / "u22" / arm.name / (f"rep{rep}" if rep > 1 else "")
    return U22LLM(model=arm.model, provider="claude", effort=arm.effort, effort_policy="strict",
                  ledger=guard.ledger_dir / f"u22_{arm.name}.jsonl", cache_dir=cache, key_fn=key_fn, guard=guard,
                  transport=transport, timeout_s=900.0, max_retries=4, cache_markers=arm.cache,
                  soft_check=make_soft_check(guard.ledger_dir))


# ============================================================================ 样本
def task_shas(case: dict, lake: Path) -> dict:
    """与 run_slice 单次调用完全相同的任务文本与证据（v3，无代码辅助），加标准事实。只读数据，不调用模型。"""
    from quantmind.line_a.harness import slices
    from quantmind.line_a.harness.evalset import gold_facts_a1
    from quantmind.line_a.harness.tools_more import ResearchTools
    dt = ResearchTools(lake, case["as_of"])
    dt.display_amounts = True
    spec = slices.role_spec("A1", dt, case["ticker"])
    task, ev = slices._single_call_task(spec, case["ticker"], dt.as_of, slices.V3_NOTE)
    return {"task_sha256": _sha(task), "evidence_sha256": _sha(ev),
            "gold_sha256": _sha(gold_facts_a1(lake, case["ticker"], case["as_of"]))}


def load_cases(lake: Path, ev: Path = EVAL) -> list[dict]:
    from quantmind.line_a.harness.evalset import sample_cases
    out = []
    for name, (seed, as_ofs) in SETS.items():
        got = sample_cases(lake, as_ofs, per_date=10, seed=seed).to_dict("records")
        want = [c["case_id"] for c in json.loads((ev / f"t054_R_{name}" / "cases.json").read_text(encoding="utf-8"))]
        if [c["case_id"] for c in got] != want:
            raise SystemExit(f"{name} 抽到的案例与 R 的 cases.json 不同，不跑")
        out += [{"case_id": c["case_id"], "as_of": _ymd(c["as_of"]), "ticker": c["ticker"], "board": c["board"], "set": name} for c in got]
    return out


def order_cases(cases: list[dict]) -> list[str]:
    """R7 打乱排在前面，其余打乱排在后面。"""
    r7 = sorted(c["case_id"] for c in cases if c["set"] == "holdout7")
    rest = sorted(c["case_id"] for c in cases if c["set"] != "holdout7")
    random.Random(SEED_R7).shuffle(r7)
    random.Random(SEED_REST).shuffle(rest)
    return r7 + rest


def replay_gate(cases: list[dict], lake: Path, scratch: Path, ev: Path = EVAL, run_case: Callable | None = None) -> dict:
    """R 的缓存副本 + 联网即报错的替身：每案必须命中缓存，score_a1 逐项与 R 相同。返回 {case_id: 没过的原因}。0 次调用。"""
    from quantmind.line_a.harness.llm import LLM
    pk = passk()
    run_case = run_case or pk.run_case_r
    bad: dict[str, str] = {}
    if scratch.exists():
        shutil.rmtree(scratch)
    for name in SETS:
        ref, sc = ev / f"t054_R_{name}", scratch / name
        sc.mkdir(parents=True)
        shutil.copytree(ref / "_llm_cache", sc / "_llm_cache")
        llm = LLM(ledger=sc / "llm_ledger.jsonl", cache_dir=sc / "_llm_cache", budget_rmb=0.0, transport=pk.forbid_network)
        want = {r["case_id"]: r for r in _rows(ref / "results.jsonl")}
        for c in [x for x in cases if x["set"] == name]:
            try:
                got = run_case(llm, lake, c, sc / "runs")
            except pk.NetworkForbiddenError:
                bad[c["case_id"]] = "cache_miss"
                continue
            w = want.get(c["case_id"])
            diff = [k for k in pk.COMPARE_KEYS if not w or w.get(k) != got.get(k)]
            if diff:
                bad[c["case_id"]] = "score_diff:" + ",".join(diff)
    return bad


def build_samples(out: Path, lake: Path, scratch: Path, ev: Path = EVAL) -> dict:
    cases = load_cases(lake, ev)
    bad = replay_gate(cases, lake, scratch, ev)
    if len(bad) > MAX_EXCLUDED:
        raise SystemExit(f"{len(bad)} 案没过离线回放门槛，超过 {MAX_EXCLUDED}，不开跑：{Counter(v.split(':')[0] for v in bad.values())}")
    rows = []
    for c in cases:
        rows.append({**c, **task_shas(c, lake), "replay_ok": c["case_id"] not in bad, "replay_reason": bad.get(c["case_id"])})
    s = {"prereg": "docs/v2/prereg/U22_claude_vs_deepseek.md", "created_utc": datetime.now(UTC).isoformat(timespec="seconds"),
         "seeds": {"r7": SEED_R7, "rest": SEED_REST}, "cases": rows, "order": order_cases(cases), "n_excluded": len(bad)}
    out.mkdir(parents=True, exist_ok=True)
    (out / "samples.json").write_text(json.dumps(s, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "replay.json").write_text(json.dumps({"n_cases": len(cases), "n_excluded": len(bad), "excluded": bad}, ensure_ascii=False, indent=1),
                                     encoding="utf-8")
    return {"n_cases": len(rows), "n_excluded": len(bad), "reasons": dict(Counter(v.split(":")[0] for v in bad.values()))}


def plan(samples: dict, limit: int | None = None, arms: tuple[str, ...] | None = None) -> list[tuple[str, int, dict]]:
    """[(臂, 重复, 案例)]，按运行顺序。limit：试跑，每臂 R7 顺序前 limit 案，只跑第 1 次。"""
    by = {c["case_id"]: c for c in samples["cases"]}
    ok = [by[i] for i in samples["order"] if by[i]["replay_ok"]]
    r7 = [c for c in ok if c["set"] == "holdout7"]
    items: list[tuple[str, int, dict]] = []
    for name, rep in RUN_ORDER:
        if (arms and name not in arms) or (limit is not None and rep > 1):
            continue
        a = ARMS[name]
        if limit is not None:
            pool = r7[:limit]
        elif rep > 1:
            pool = r7[:PASSK[name]]
        elif a.n_cases is None:
            pool = ok
        else:
            pool = r7[:a.n_cases]
        items += [(name, rep, c) for c in pool]
    return items


# ============================================================================ 逐案记录
def strict_model_claims(output: dict | None, checks: list[dict], gold: list[dict]) -> int:
    """s_verdict.py 的严格口径：模型声明里，去掉只引用一条必须覆盖事实的 reported_fact。"""
    keys = {(g["evidence_id"], g["metric"]) for g in gold}
    n = 0
    for c in (output or {}).get("claims", []):
        refs = c.get("evidence") or []
        if c.get("claim_type") == "reported_fact" and len(refs) == 1 and (refs[0].get("evidence_id"), refs[0].get("field")) in keys:
            continue
        n += 1
    return n


def usage_summary(rows: list[dict], guard: ProviderBudget, model: str) -> dict:
    """账本行汇总。cost_usd 是这次实际计费（缓存命中 0），cost_priced 按用量定价（命中也算，试跑结果在全量里命中缓存时用它）。"""
    inp, out, rd, wr, priced, cost, fin, ver, steps = 0, 0, 0, 0, 0.0, 0.0, Counter(), set(), []
    for r in rows:
        u = r.get("usage") or {}
        i = int(u.get("input_tokens", 0) or 0) + int(u.get("cache_creation_input_tokens", 0) or 0) + int(u.get("cache_read_input_tokens", 0) or 0)
        inp += i
        steps.append(i)
        out += int(u.get("output_tokens", 0) or 0)
        rd += int(u.get("cache_read_input_tokens", 0) or 0)
        wr += int(u.get("cache_creation_input_tokens", 0) or 0)
        priced += guard.claude_cost(model, u)
        cost += float(r.get("cost_usd") or 0.0)
        fin[str(r.get("finish_reason"))] += 1
        if r.get("model_version"):
            ver.add(str(r["model_version"]))
    return {"n_calls": len(rows), "n_cached": sum(bool(r.get("cached")) for r in rows), "input_tokens": inp, "output_tokens": out,
            "cache_read": rd, "cache_write": wr, "step_inputs": steps, "cost_usd": round(cost, 6), "cost_priced": round(priced, 6),
            "finish": dict(fin), "model_version": sorted(ver)}


def run_one(arm: Arm, rep: int, c: dict, llm: U22LLM, lake: Path, runs: Path, *, shas_fn: Callable = task_shas,
            slice_fn: Callable | None = None, gold_fn: Callable | None = None) -> dict:
    from quantmind.line_a.harness import slices
    from quantmind.line_a.harness.evalset import gold_facts_a1
    from quantmind.line_a.harness.tools_more import ResearchTools
    slice_fn = slice_fn or slices.run_slice
    gold_fn = gold_fn or gold_facts_a1
    tag = {"arm": arm.name, "rep": rep, "model": arm.model, "effort": arm.effort, "cache": arm.cache, "single": arm.single, "set": c["set"]}
    if arm.single:                           # 发送之前重算：证据变了就跳过，不发送（预登记第 5 节）
        now = shas_fn(c, lake)
        changed = [k for k in ("task_sha256", "evidence_sha256", "gold_sha256") if now.get(k) != c.get(k)]
        if changed:
            return {"case_id": c["case_id"], "as_of": c["as_of"], "ticker": c["ticker"], "status": "skipped_evidence_changed",
                    "changed": changed, **tag}
    off = llm.ledger.stat().st_size if llm.ledger.exists() else 0
    t0 = time.time()
    try:
        r = slice_fn(llm, ResearchTools(lake, c["as_of"]), c["ticker"], "A1", runs, single=arm.single, v3=True, structured_a1=True,
                     aids=frozenset())
    except (BudgetExceededError, TLSInterceptionError, SoftCapError):
        raise
    except Exception as e:  # noqa: BLE001  其他错误记为该案出错，与 run_t054 相同
        r = {"output": None, "checks": [], "status": f"error: {type(e).__name__}", "cost_rmb": 0.0, "errors": [str(e)[:300]], "steps": []}
    secs = time.time() - t0
    gold = gold_fn(lake, c["ticker"], c["as_of"])
    rec = t054().case_record(c, r, secs, gold)
    rec.update(passk().score_strict(r["output"], r["checks"], gold, r["status"]))
    rec["strict_model_claims"] = strict_model_claims(r["output"], r["checks"], gold) if r["status"] == "ok" else 0
    rec["content_sha"] = [s.get("content_sha") for s in r.get("steps", [])]
    rows = []
    if llm.ledger.exists():
        with llm.ledger.open("rb") as f:
            f.seek(off)
            rows = [json.loads(x) for x in f.read().decode("utf-8").splitlines() if x.strip()]
    rec.update(usage_summary(rows, llm.guard, arm.model))
    rec.update(tag)
    return rec


# ============================================================================ 替身（dry run；0 次真实调用）
class Mock:
    """按 Messages API 的形状回话：单次调用原样返回 R 在这个案例上的输出；工具循环先把工具都调一遍再给同样的输出。
    用 R 的输出作替身，dry run 里每案分数就应该与 R 完全相同，这是对打分路径的检查。记录每个请求体做隐私扫描。"""

    def __init__(self, cases: list[dict], ev: Path = EVAL):
        self.outputs: dict[tuple[str, str], str] = {}
        self.ev = ev
        self.by = {(c["ticker"], c["as_of"]): c for c in cases}
        self.n, self.private_hits, self.bodies_bytes = 0, Counter(), 0
        self.cache: dict[str, dict] = {}

    def _output(self, ticker: str, as_of: str) -> str:
        key = (ticker, as_of)
        if key not in self.outputs:
            c = self.by[key]
            rows = {r["case_id"]: r for r in _rows(self.ev / f"t054_R_{c['set']}" / "results.jsonl")}
            p = Path(rows[c["case_id"]]["path"])
            if not p.exists():
                p = self.ev / f"t054_R_{c['set']}" / "runs" / as_of / ticker / p.name
            self.outputs[key] = json.dumps(json.loads(p.read_text(encoding="utf-8"))["output"], ensure_ascii=False)
        return self.outputs[key]

    def __call__(self, url: str, headers: dict, body: dict) -> tuple[int, dict]:
        self.n += 1
        text = canonical(body)
        self.bodies_bytes += len(text.encode("utf-8"))
        plain = text.replace('\\"', '"')          # 证据是字符串里的 JSON，引号被转义过
        for m in PRIVATE_MARKERS:
            if m in plain:
                self.private_hits[m] += 1
        first = body["messages"][0]["content"]
        first = first if isinstance(first, str) else "".join(b.get("text", "") for b in first)
        ticker = first.split("研究对象：")[1].split("；")[0]
        as_of = first.split("as_of = ")[1][:8]
        prev = len(text.encode("utf-8")) // 4
        cached = '"cache_control"' in text
        marked = len(canonical(body["messages"][:-1]).encode("utf-8")) // 4 if cached and len(body["messages"]) > 1 else 0
        usage = {"input_tokens": prev - marked if not cached else 3, "output_tokens": 800,
                 "cache_read_input_tokens": marked, "cache_creation_input_tokens": prev - marked - 3 if cached else 0}
        tools = body.get("tools") or []
        done = canonical(body["messages"]).count('"tool_result"')
        if tools and done < len(tools):
            t = tools[done]
            blocks = [{"type": "thinking", "thinking": "", "signature": "mock"},
                      {"type": "tool_use", "id": f"toolu_{done}", "name": t["name"], "input": {"ticker": ticker}}]
            return 200, {"model": body["model"], "stop_reason": "tool_use", "content": blocks, "usage": usage}
        blocks = [{"type": "thinking", "thinking": "", "signature": "mock"}, {"type": "text", "text": self._output(ticker, as_of)}]
        return 200, {"model": body["model"], "stop_reason": "end_turn", "content": blocks, "usage": usage}


@contextmanager
def network_gate():
    """打开时任何真实连接都报错并计数（httpx.post、socket.connect、create_connection）。"""
    import httpx
    hits = Counter()

    def block(name):
        def f(*a, **k):
            hits[name] += 1
            raise RuntimeError(f"网络闸门：{name} 被拦下")
        return f
    saved = httpx.post, socket.socket.connect, socket.create_connection
    httpx.post, socket.socket.connect, socket.create_connection = block("httpx.post"), block("socket.connect"), block("create_connection")
    try:
        yield hits
    finally:
        httpx.post, socket.socket.connect, socket.create_connection = saved


# ============================================================================ 运行
def assert_ready(samples: dict) -> None:
    if not samples.get("cases") or len(samples.get("order", [])) != len(samples["cases"]):
        raise SystemExit("samples.json 不完整")
    if samples.get("n_excluded", 0) > MAX_EXCLUDED:
        raise SystemExit("离线回放门槛没过，拒绝运行")


def run(out: Path, mode: str = "mock", approved: str | None = None, limit: int | None = None, arms: tuple[str, ...] | None = None, *,
        lake: Path = LAKE, cfg: dict | None = None, key_fn=None, transport=None, shas_fn: Callable = task_shas, slice_fn: Callable | None = None,
        gold_fn: Callable | None = None, today=None, log: Callable = print) -> dict:
    import yaml
    cfg = cfg or yaml.safe_load((REPO / "configs/v2/llm_budget.yaml").read_text(encoding="utf-8"))
    samples = json.loads((out / "samples.json").read_text(encoding="utf-8"))
    assert_ready(samples)
    offline_root = None
    if mode == "real":
        if not approved:
            raise SystemExit("真实模式必须给 --approved（主控确认记录）")
        if key_fn is None:
            from quantmind.v2 import llm_keys
            key_fn = llm_keys.key_fn("CLAUDE_API_KEY")
    elif mode == "mock":
        offline_root = out / "offline"
        transport = transport or Mock(samples["cases"])
    else:
        raise SystemExit(f"未知模式 {mode}")
    res_path = out / ("results.jsonl" if mode == "real" else "results_mock.jsonl")
    runs_root = out / ("runs" if mode == "real" else "runs_mock")
    done = {(r["arm"], r["rep"], r["case_id"]) for r in _rows(res_path)}
    (out / f"manifest_{mode}_{int(time.time())}.json").write_text(json.dumps({
        "mode": mode, "approved": approved, "limit": limit, "arms": arms, "started_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "bucket": BUCKET, "soft_cap_usd": SOFT_CAP_USD, "samples_sha256": hashlib.sha256((out / "samples.json").read_bytes()).hexdigest()},
        ensure_ascii=False, indent=1), encoding="utf-8")
    llms: dict[tuple[str, int], U22LLM] = {}
    stop, consec, arm_stopped = None, Counter(), {}
    counts: Counter = Counter()
    with res_path.open("a", encoding="utf-8") as fo:
        for name, rep, c in plan(samples, limit, arms):
            if stop:
                break
            if name in arm_stopped or (name, rep, c["case_id"]) in done:
                continue
            arm = ARMS[name]
            llm = llms.get((name, rep)) or make_llm(cfg, arm, rep, key_fn=key_fn, transport=transport, offline_root=offline_root, today=today)
            llms[(name, rep)] = llm
            try:
                rec = run_one(arm, rep, c, llm, lake, runs_root / name / f"rep{rep}", shas_fn=shas_fn, slice_fn=slice_fn, gold_fn=gold_fn)
            except (BudgetExceededError, TLSInterceptionError, SoftCapError) as e:
                stop = f"{type(e).__name__}: {e}"
                break
            fo.write(canonical(rec) + "\n")
            fo.flush()
            counts[(name, rep)] += 1
            log(json.dumps({k: rec.get(k) for k in ("arm", "rep", "case_id", "n_calls", "input_tokens", "output_tokens", "cost_usd", "secs")}, ensure_ascii=False))
            consec[name] = consec[name] + 1 if str(rec.get("status", "")).startswith("error") else 0
            if consec[name] >= MAX_CONSEC_ERRORS:
                arm_stopped[name] = f"连续 {MAX_CONSEC_ERRORS} 案出错"
    res = {"stopped": stop, "arm_stopped": arm_stopped, "ran": {f"{k[0]}/rep{k[1]}": v for k, v in counts.items()}}
    if isinstance(transport, Mock):
        res["mock"] = {"requests": transport.n, "bytes": transport.bodies_bytes, "private_hits": dict(transport.private_hits)}
    return res


def costs(out: Path, mode: str = "real") -> dict:
    """只有费用、tokens、耗时、出错数（试跑时只看这些，不算任何质量指标）。"""
    rows = _rows(out / ("results.jsonl" if mode == "real" else "results_mock.jsonl"))
    res: dict = {}
    for r in rows:
        k = f"{r['arm']}/rep{r['rep']}"
        a = res.setdefault(k, Counter())
        a["cases"] += 1
        a["errors"] += str(r.get("status", "")).startswith("error")
        a["skipped"] += r.get("status") == "skipped_evidence_changed"
        for f in ("n_calls", "input_tokens", "output_tokens", "cache_read", "cache_write"):
            a[f] += int(r.get(f, 0) or 0)
        a["cost_usd"] += float(r.get("cost_usd") or 0.0)
        a["cost_priced"] += float(r.get("cost_priced") or 0.0)
        a["secs"] += float(r.get("secs") or 0.0)
    return {k: {f: round(v, 4) if isinstance(v, float) else v for f, v in a.items()} for k, a in res.items()}


# ============================================================================ 第 6、7 节
def boot(v: list[float], n: int = BOOT_N, seed: int = BOOT_SEED) -> tuple[float, float, float]:
    """与 s_verdict.py 相同的配对 bootstrap。"""
    import numpy as np
    a = np.array(v, dtype=float)
    rng = np.random.default_rng(seed)
    m = [a[rng.integers(0, len(a), len(a))].mean() for _ in range(n)]
    return float(a.mean()), float(np.quantile(m, 0.025)), float(np.quantile(m, 0.975))


def gates(x: dict[str, dict], r: dict[str, dict], planned: int) -> dict:
    """Q1–Q5。x、r：{case_id: 逐案记录}。跳过的案例不算完成。判定看区间上界。"""
    done = {k: v for k, v in x.items() if v.get("status") != "skipped_evidence_changed" and k in r}
    ids = sorted(done)
    res: dict = {"n_pairs": len(ids), "planned": planned, "complete": len(ids) / max(1, planned)}
    if not ids or res["complete"] < COMPLETE_MIN:
        return res | {"passed": False, "why": "完成的案例不足 90%"}
    rec = boot([r[i]["recall"] - done[i]["recall"] for i in ids])
    prob = boot([done[i].get("problem_share", 0) - r[i].get("problem_share", 0) for i in ids])
    abstain = sum(bool(done[i].get("abstained")) for i in ids) / len(ids)
    errors = sum(str(done[i].get("status", "")).startswith("error") for i in ids) / len(ids)
    need = 0.5 * sum(r[i].get("n_claims", 0) - r[i].get("n_gold", 0) for i in ids) / len(ids)
    strict = sum(done[i].get("strict_model_claims", 0) for i in ids) / len(ids)
    q = {"Q1": rec[2] <= RECALL_GAP, "Q2": prob[2] <= PROBLEM_GAP, "Q3": abstain <= ABSTAIN_MAX, "Q4": errors <= ERROR_MAX, "Q5": strict >= need}
    return res | {"recall_gap": rec, "problem_gap": prob, "abstain": abstain, "error": errors, "strict_model_claims": strict, "need": need,
                  "point_estimate_q1": rec[0] <= RECALL_GAP, "point_estimate_q2": prob[0] <= PROBLEM_GAP, "q": q, "passed": all(q.values())}


def prices(cfg: dict, model: str) -> dict:
    m = cfg["claude"]["models"][model]
    return m["tiers"][0] if "tiers" in m else m          # 生产单次输入最大 65,385 tokens，都在 Haiku 的第一档


def daily_cost(p: dict, m_i: float, m_o: float, *, n: int = 40, kappa: float | None = None, roles: tuple[str, ...] = tuple(BASE)) -> float:
    """每日成本投影（预登记第 6 节）。kappa = None 表示不缓存。"""
    total = 0.0
    for r in roles:
        b = BASE[r]
        if kappa is None:
            cost_in = b["pt"] * m_i * p["input"]
        else:
            rd = kappa * b["rd"] * m_i
            cost_in = rd * p["cache_read"] + (b["pt"] * m_i - rd) * p["cache_write_5m"]
        total += cost_in + b["ct"] * m_o * p["output"]
    return total / 1e6 * min(n, BASE_CASES) / BASE_CASES


def affordable(p: dict, m_i: float, m_o: float, kappa: float | None, cap: float = DAILY_CAP_USD) -> dict:
    """能负担的最大全角色 N，以及 A1 + F9（N = 40）的成本。缓存只在 κ ≥ 0.75 时允许。"""
    k = kappa if kappa is not None and kappa >= KAPPA_MIN else None
    best: dict = {"n": 0, "cached": False, "cost": None}
    for n in FULL_NS:
        plain = daily_cost(p, m_i, m_o, n=n)
        cached = daily_cost(p, m_i, m_o, n=n, kappa=k) if k is not None else None
        use_cache = cached is not None and cached < plain
        cost = cached if use_cache else plain
        if cost <= cap:
            best = {"n": n, "cached": use_cache, "cost": cost}
            break
    a1f9 = daily_cost(p, m_i, m_o, n=40, roles=("A1", "F9"))
    return best | {"a1_f9_cost": a1f9, "a1_f9_ok": a1f9 <= cap}


def decide(cands: dict[str, dict], sonnet: dict | None, kappa: float | None, p_haiku: dict, p_sonnet: dict, blind: dict | None = None,
           cap: float = DAILY_CAP_USD) -> dict:
    """第 7 节。cands：{臂: {passed, m_i, m_o}}；blind：{臂: pass / veto}，没有就是还没做盲审。"""
    blind = blind or {}
    aff = {k: affordable(p_haiku, v["m_i"], v["m_o"], kappa, cap) for k, v in cands.items() if v.get("passed")}
    rank = sorted(aff, key=lambda k: (-aff[k]["n"], 0 if k == "HH" else 1))
    vetoed = []
    for k in rank[:2]:
        a = aff[k]
        if a["n"] == 0 and not a["a1_f9_ok"]:
            continue
        v = blind.get(k)
        if v is None:
            return {"outcome": "pending_blind", "candidate": k, "scheme": a, "schemes": aff}
        if v == "veto":
            vetoed.append(k)
            continue
        return {"outcome": "O1" if a["n"] == 40 else "O2", "winner": k, "scheme": a, "schemes": aff, "vetoed": vetoed}
    if aff and len(vetoed) < len(aff):
        return {"outcome": "O4", "why": "Haiku 质量过了，但所有方案都超过每日上限", "schemes": aff, "vetoed": vetoed}
    if sonnet and sonnet.get("passed"):
        per_case = daily_cost(p_sonnet, sonnet["m_i"], sonnet["m_o"], n=BASE_CASES, roles=("A1",)) / BASE_CASES
        n = int(cap // per_case)
        if n >= 5:
            return {"outcome": "O3", "winner": "SH", "scheme": {"roles": ["A1"], "n": n, "per_case": per_case}, "vetoed": vetoed}
    return {"outcome": "O4", "why": "没有可负担的方案", "schemes": aff, "vetoed": vetoed}


def r_usage(ids: set[str], cases: dict[str, dict], ev: Path = EVAL) -> tuple[int, int]:
    """R 在这些案例上的 prompt / completion tokens（R 的账本）。"""
    want = {(cases[i]["ticker"], cases[i]["as_of"]) for i in ids}
    pt = ct = 0
    for name in SETS:
        for r in _rows(ev / f"t054_R_{name}" / "llm_ledger.jsonl"):
            m = r.get("meta") or {}
            if (m.get("ticker"), _ymd(m.get("as_of"))) in want and not r.get("cached"):
                pt += (r.get("usage") or {}).get("prompt_tokens", 0)
                ct += (r.get("usage") or {}).get("completion_tokens", 0)
    return pt, ct


def measured_kappa(rows: list[dict]) -> float | None:
    """HCL：实际 cache_read 合计 / 理论可读合计（s ≥ 1 的步上一步的输入）。"""
    theory = sum(sum(r.get("step_inputs", [])[:-1]) for r in rows)
    if theory <= 0:
        return None
    return min(1.0, max(0.0, sum(r.get("cache_read", 0) for r in rows) / theory))


def r_results(ev: Path = EVAL) -> dict[str, dict]:
    return {r["case_id"]: r for name in SETS for r in _rows(ev / f"t054_R_{name}" / "results.jsonl")}


def verdict(out: Path, mode: str = "real", blind: dict | None = None, ev: Path = EVAL, cfg: dict | None = None) -> dict:
    import yaml
    cfg = cfg or yaml.safe_load((REPO / "configs/v2/llm_budget.yaml").read_text(encoding="utf-8"))
    samples = json.loads((out / "samples.json").read_text(encoding="utf-8"))
    cases = {c["case_id"]: c for c in samples["cases"]}
    rows = _rows(out / ("results.jsonl" if mode == "real" else "results_mock.jsonl"))
    r = r_results(ev)
    by: dict[str, dict] = {}
    for x in rows:
        if x["rep"] == 1:
            by.setdefault(x["arm"], {})[x["case_id"]] = x
    n_ok = sum(c["replay_ok"] for c in samples["cases"])
    n_r7 = sum(c["replay_ok"] and c["set"] == "holdout7" for c in samples["cases"])
    res: dict = {"arms": {}, "r7_only": {}}
    fit: dict[str, dict] = {}
    for name, planned in (("HH", n_ok), ("HM", n_ok), ("SH", min(40, n_r7))):
        x = by.get(name, {})
        g = gates(x, r, planned)
        ids = {i for i in x if x[i].get("status") != "skipped_evidence_changed"}
        pt, ct = r_usage(ids, cases, ev) if ids else (0, 0)
        g["m_i"] = sum(x[i].get("input_tokens", 0) for i in ids) / max(1, pt)
        g["m_o"] = sum(x[i].get("output_tokens", 0) for i in ids) / max(1, ct)
        res["arms"][name] = g
        fit[name] = g
        r7 = {i: v for i, v in x.items() if cases[i]["set"] == "holdout7"}
        res["r7_only"][name] = gates(r7, r, min(40, n_r7))
    kappa = measured_kappa(list(by.get("HCL", {}).values()))
    res["kappa"] = kappa
    p_h, p_s = prices(cfg, HAIKU), prices(cfg, SONNET)
    res["decision"] = decide({k: fit[k] for k in ("HH", "HM")}, fit.get("SH"), kappa, p_h, p_s, blind)
    return res


# ============================================================================ 盲审（第 8 节）
def alloc(sizes: dict[str, int], n: int) -> dict[str, int]:
    """最大余数法：配额按各层大小的比例取整，并列按层名；某层不够时取尽，缺额按层名顺序补。"""
    tot = sum(sizes.values())
    raw = {k: n * v / tot for k, v in sizes.items()}
    got = {k: min(int(raw[k]), sizes[k]) for k in sizes}
    for k in sorted(sizes, key=lambda k: (-(raw[k] - int(raw[k])), k)):
        if sum(got.values()) >= n:
            break
        if got[k] < sizes[k]:
            got[k] += 1
    for k in sorted(sizes):
        while sum(got.values()) < n and got[k] < sizes[k]:
            got[k] += 1
    return got


def _refs(c: dict, ev: dict) -> list[dict]:
    return [{"evidence_id": e.get("evidence_id"), "field": e.get("field"), "record": ev.get(e.get("evidence_id"))} for e in c.get("evidence", [])]


def _inputs(c: dict, by: dict[str, dict], ev: dict) -> list[dict]:
    """声明依据的其他声明（inputs 与 formula 里的 local_id，含间接），带各自的证据。computed / inference 没有这些就无法核对。"""
    seen: list[str] = []

    def walk(x: dict) -> None:
        ids = [str(i) for i in (x.get("inputs") or [])] + re.findall(r"[A-Za-z_][A-Za-z0-9_]*", str(x.get("formula") or ""))
        for i in ids:
            if i in by and i != c["local_id"] and i not in seen:
                seen.append(i)
                walk(by[i])
    walk(c)
    return [{"ref": i, "text": by[i].get("text"), "value": by[i].get("value"), "unit": by[i].get("unit"), "period": by[i].get("period"),
             "evidence": _refs(by[i], ev)} for i in seen]


def claim_pool(rows: list[dict], source: str) -> list[dict]:
    pool = []
    for r in rows:
        if not r.get("path") or not Path(r["path"]).exists():
            continue
        d = json.loads(Path(r["path"]).read_text(encoding="utf-8"))
        st = {c["local_id"]: c["status"] for c in d.get("checks", [])}
        ev = d.get("evidence") or {}
        claims = (d.get("output") or {}).get("claims", [])
        by = {c["local_id"]: c for c in claims}
        for c in claims:
            if st.get(c["local_id"]) in PASS and c.get("claim_type") != "open_question":
                pool.append({"source": source, "ticker": r["ticker"], "as_of": r["as_of"], "claim_type": c["claim_type"], "text": c.get("text"),
                             "value": c.get("value"), "unit": c.get("unit"), "period": c.get("period"), "formula": c.get("formula"),
                             "evidence": _refs(c, ev), "inputs": _inputs(c, by, ev)})
    return pool


def _without_records(x: Any) -> Any:
    if isinstance(x, dict):
        return {k: _without_records(v) for k, v in x.items() if k != "record"}
    if isinstance(x, list):
        return [_without_records(v) for v in x]
    return x


def build_packet(x_rows: list[dict], r_rows: list[dict], arm: str, blind: Path, n: int = 40, seed: int = SEED_BLIND) -> dict:
    px, pr = claim_pool(x_rows, arm), claim_pool(r_rows, "R")
    sizes = Counter(c["claim_type"] for c in px + pr)
    quota = alloc(dict(sizes), n)
    rng = random.Random(seed)
    chosen = []
    for pool in (px, pr):
        for t in sorted(quota):
            g = [c for c in pool if c["claim_type"] == t]
            rng.shuffle(g)
            chosen += g[:quota[t]]
    rng.shuffle(chosen)
    key, packet = {}, []
    for i, c in enumerate(chosen):
        cid = f"c{i:03d}"
        key[cid] = c["source"]
        packet.append({"id": cid, **{k: v for k, v in c.items() if k != "source"}})
    # 模型写的内容和包的结构里不能有模型名、臂名。证据 record 是公开原始记录（例如公司公告提到 DeepSeek），不改不删，只上报
    text = canonical(_without_records(packet)).lower()
    words = ("claude", "haiku", "sonnet", "deepseek", arm)
    for w in words:
        if w.lower() in text:
            raise ValueError(f"盲审包里出现了 {w}")
    full = canonical(packet).lower()
    in_records = {w: full.count(w.lower()) for w in words if w.lower() in full}
    blind.mkdir(parents=True, exist_ok=True)
    (blind / "packet.jsonl").write_text("\n".join(canonical(p) for p in packet) + "\n", encoding="utf-8")
    (blind / "key.json").write_text(json.dumps({"arm": arm, "key": key, "quota": quota}, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"n": len(packet), "quota": quota, "words_in_public_records": in_records}


def unblind(key: dict, verdicts: dict[str, str], min_gap: int = 4) -> dict:
    """verdicts：{id: correct / wrong / unsure}。wrong 差 ≥ 4 否决；只把候选一侧的 unsure 算成 wrong（R 一侧不加，单边读法，f24e3af 冻结）后差 ≥ 4，也按否决。"""
    arm = key["arm"]
    n = Counter()
    for cid, src in key["key"].items():
        v = verdicts.get(cid, "unsure")
        n[(src, v)] += 1
    gap = n[(arm, "wrong")] - n[("R", "wrong")]
    gap_u = n[(arm, "wrong")] + n[(arm, "unsure")] - n[("R", "wrong")]
    veto = gap >= min_gap or gap_u >= min_gap
    return {"arm": arm, "wrong_x": n[(arm, "wrong")], "wrong_r": n[("R", "wrong")], "unsure_x": n[(arm, "unsure")], "unsure_r": n[("R", "unsure")],
            "gap": gap, "gap_with_unsure": gap_u, "result": "veto" if veto else "pass"}


# ============================================================================ 费用估算
def estimate(out: Path, ev: Path = EVAL) -> dict:
    """R 的实际用量 → 各臂费用。输出 = 回答 × 1.2 + 思考（high 5,000、medium 2,500），与 U16 预登记的中值公式相同；Sonnet 每案取 U16 试跑实测。"""
    import yaml
    cfg = yaml.safe_load((REPO / "configs/v2/llm_budget.yaml").read_text(encoding="utf-8"))
    samples = json.loads((out / "samples.json").read_text(encoding="utf-8"))
    items = plan(samples)
    cases = {c["case_id"]: c for c in samples["cases"]}
    pt, ct = r_usage({c["case_id"] for _, _, c in items}, cases, ev)
    n_r = len({c["case_id"] for _, _, c in items})
    mean_in = pt / n_r
    p = prices(cfg, HAIKU)


    def per(effort: str, x: float = 1.0) -> float:
        return (mean_in * 1.2 * p["input"] + (3467 * 1.2 + {"high": 5000, "medium": 2500}[effort]) * x * p["output"]) / 1e6
    usd, stress = Counter(), 0.0
    for name, rep, _ in items:
        arm = ARMS[name]
        usd[f"{name}/rep{rep}"] += 0.072 if arm.model == SONNET else per(arm.effort)
        stress += 0.114 if arm.model == SONNET else per(arm.effort, 1.5)      # 压力：Haiku 输出多一半，Sonnet 取 U16 预登记的中值
    total = sum(usd.values())
    trial = plan(samples, limit=2)
    worst = sum(ProviderBudget(cfg, bucket=BUCKET).claude_worst(ARMS[n].model, int(mean_in * 4.5), 32000) for n, _, _ in trial)
    return {"n_runs": len(items), "by_arm": {k: round(v, 3) for k, v in usd.items()}, "total_usd": round(total, 3), "stress_usd": round(stress, 3),
            "trial_runs": len(trial), "trial_worst_usd": round(worst, 3), "mean_r_input_tokens": round(mean_in)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("samples")
    s.add_argument("--out", type=Path, required=True)
    s.add_argument("--scratch", type=Path, required=True)
    for name in ("estimate", "costs", "verdict", "run", "packet"):
        p = sub.add_parser(name)
        p.add_argument("--out", type=Path, required=True)
        p.add_argument("--mode", default="mock" if name == "run" else "real")
        if name == "run":
            p.add_argument("--approved")
            p.add_argument("--limit", type=int)
            p.add_argument("--arms")
        if name == "verdict":
            p.add_argument("--blind", type=Path, help="unblind 的输出（JSON，{臂: pass / veto}）")
        if name == "packet":
            p.add_argument("--arm", required=True)
            p.add_argument("--blind", type=Path, required=True)
    u = sub.add_parser("unblind")
    u.add_argument("--blind", type=Path, required=True)
    u.add_argument("--verdicts", type=Path, required=True)
    a = ap.parse_args(argv)
    if a.cmd == "samples":
        res = build_samples(a.out, LAKE, a.scratch)
    elif a.cmd == "estimate":
        res = estimate(a.out)
    elif a.cmd == "costs":
        res = costs(a.out, a.mode)
    elif a.cmd == "verdict":
        res = verdict(a.out, a.mode, json.loads(a.blind.read_text(encoding="utf-8")) if a.blind else None)
    elif a.cmd == "run":
        arms = tuple(a.arms.split(",")) if a.arms else None
        if a.mode == "mock":
            with network_gate() as hits:
                res = run(a.out, "mock", a.approved, a.limit, arms)
            res["network_attempts"] = dict(hits)
        else:
            res = run(a.out, a.mode, a.approved, a.limit, arms)
    elif a.cmd == "packet":
        rows = [r for r in _rows(a.out / ("results.jsonl" if a.mode == "real" else "results_mock.jsonl")) if r["arm"] == a.arm and r["rep"] == 1]
        ids = {r["case_id"] for r in rows}
        res = build_packet(rows, [r for i, r in r_results().items() if i in ids], a.arm, a.blind)
    else:
        key = json.loads((a.blind / "key.json").read_text(encoding="utf-8"))
        res = unblind(key, {r["id"]: r["verdict"] for r in _rows(a.verdicts)})
    print(json.dumps(res, ensure_ascii=False, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
