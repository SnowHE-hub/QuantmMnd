"""scripts/line_a/passk.py — A1 的 pass^k 一致性评测（V2 U20；预登记 qm-t035 docs/work/tasks/T-054.md「pass^k 一致性预登记」）.

T-054 每臂每案只跑过一次，本地请求缓存（llm.py：请求哈希 → 第一次的结果）又让"重跑"的方差恒为 0。这里让同一案例独立重复 k 次：
- **缓存绕过只在评测时**：请求体不变（不加 nonce、不改采样），每次重复用独立的缓存目录 <out>/rep{i}/_llm_cache 与独立账本、结果文件；
  不改 run_t054 / slices / llm 的默认行为，生产与已判定结果的缓存回放不受影响；
- 代码路径与 run_t054 --arm R 相同：slices.run_slice(single=True, v3=True, structured_a1=True, aids=∅)，评分 evalset.score_a1（默认口径不改），
  另算 G7 严格口径（证据 field 为空不算命中）；
- 开跑前的离线门槛 replay-check：用参照运行（R7）自己的缓存副本 + 任何联网都报错的替身，全部案例必须命中缓存、评分逐项与参照相同（0 次调用）；
- 真实调用必须显式 --confirm-real-calls（任何 DeepSeek 调用之前要由主控通知用户切到手机热点）；总费用上限 --budget-total，每次调用前读全部账本合计。

用法：
  python scripts/line_a/passk.py replay-check --lake <lake> --ref <R7 目录> --scratch <临时目录>          # 0 次调用
  python scripts/line_a/passk.py run --lake <lake> --out <目录> --k 5 --confirm-real-calls [--budget-total 12]
  python scripts/line_a/passk.py report --out <目录> --ref <R7 目录> [--md <报告.md>]
"""
from __future__ import annotations

import argparse
import itertools
import json
import shutil
import statistics
import sys
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

# 留出集 7（qm-t035 run_t054.py 的 SETS["holdout7"]，R7 / D2R2 / U7 / U8 判定所用）
SETS = {"holdout7": (20261107, ["2024-02-22", "2024-06-19", "2025-11-19", "2026-05-21"])}
DATA = Path("/home/lenovo/projects/quantmind/data")
REF_DEFAULT = DATA / "line_a_v2/eval/t054_R_holdout7"
OUT_DEFAULT = DATA / "line_a_v2/v2/passk/t054_R_holdout7_k5"
COMPARE_KEYS = ("status", "abstained", "recall", "n_hit", "n_gold", "n_claims", "verified_share", "problem_share", "missed")


class NetworkForbiddenError(RuntimeError):
    """replay-check / 测试里不允许任何联网调用。"""


def forbid_network(url, headers, body):
    raise NetworkForbiddenError("这一步不允许真实调用（缓存没有命中）")


# ---------------------------------------------------------------------------- 评分
def score_strict(output: dict | None, checks: list[dict], gold: list[dict], status: str) -> dict:
    """G7 严格口径：与 evalset.score_a1 相同，只是证据引用的 field 为空不算命中；另数默认口径里只靠 field 为空才命中的事实。"""
    if not output or status != "ok":
        return {"recall_strict": 0.0, "n_hit_strict": 0, "hits_only_via_empty_field": 0}
    st = {c["local_id"]: c["status"] for c in checks}
    loose, strict = set(), set()
    for c in output.get("claims", []):
        if st.get(c["local_id"]) not in ("verified", "minor_mismatch"):
            continue
        for e in c.get("evidence", []):
            for g in gold:
                if e.get("evidence_id") != g["evidence_id"]:
                    continue
                if e.get("field") == g["metric"]:
                    strict.add(g["fact_id"])
                    loose.add(g["fact_id"])
                elif e.get("field") is None:
                    loose.add(g["fact_id"])
    return {"recall_strict": len(strict) / max(1, len(gold)), "n_hit_strict": len(strict),
            "hits_only_via_empty_field": len(loose - strict)}


def run_case_r(llm, lake: Path, case: dict, runs_dir: Path) -> dict:
    """与 run_t054 --arm R 同一路径跑一个案例并评分（默认口径 + 严格口径）。"""
    from quantmind.line_a.harness import slices
    from quantmind.line_a.harness.evalset import gold_facts_a1, score_a1
    from quantmind.line_a.harness.tools_more import ResearchTools
    t0 = time.time()
    try:
        r = slices.run_slice(llm, ResearchTools(lake, case["as_of"]), case["ticker"], "A1", runs_dir, single=True,
                             v3=True, structured_a1=True, aids=frozenset())
    except Exception as e:  # noqa: BLE001
        from quantmind.line_a.harness.llm import BudgetExceededError, TLSInterceptionError
        if isinstance(e, (BudgetExceededError, TLSInterceptionError, NetworkForbiddenError)):
            raise
        r = {"output": None, "checks": [], "status": f"error: {type(e).__name__}", "cost_rmb": 0.0,
             "errors": [str(e)[:300]], "steps": []}
    gold = gold_facts_a1(lake, case["ticker"], case["as_of"])
    s = score_a1(r["output"], r["checks"], gold, r["status"])
    return {"case_id": case["case_id"], "as_of": case["as_of"], "ticker": case["ticker"], "status": r["status"],
            "cost_rmb": r["cost_rmb"], "secs": round(time.time() - t0, 1), **s,
            **score_strict(r["output"], r["checks"], gold, r["status"]),
            "errors": r.get("errors", [])[:3], "path": r.get("path")}


# ---------------------------------------------------------------------------- 案例
def load_cases(lake: Path, set_name: str = "holdout7", ref: Path | None = None) -> list[dict]:
    from quantmind.line_a.harness.evalset import sample_cases
    seed, as_ofs = SETS[set_name]
    cases = sample_cases(lake, as_ofs, per_date=10, seed=seed).to_dict("records")
    if ref is not None and (ref / "cases.json").exists():
        want = [c["case_id"] for c in json.loads((ref / "cases.json").read_text(encoding="utf-8"))]
        got = [c["case_id"] for c in cases]
        if got != want:
            raise SystemExit(f"抽到的案例与参照 {ref}/cases.json 不同（{len(set(got) ^ set(want))} 个不一致），不跑")
    return cases


def _rows(p: Path) -> list[dict]:
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()] if p.exists() else []


def spent_total(out: Path, k: int) -> float:
    """全部重复的账本合计（只算真实调用；缓存命中记 0）。"""
    return sum(float(r.get("cost_rmb") or 0.0) for i in range(1, k + 1) for r in _rows(out / f"rep{i}" / "llm_ledger.jsonl")
               if not r.get("cached"))


# ---------------------------------------------------------------------------- 运行
def run(cases: list[dict], k: int, out: Path, lake: Path, make_llm: Callable[[Path, float], object],
        budget_total: float, budget_per_rep: float, run_case: Callable = run_case_r, log=print) -> dict:
    """按案例为主序：每个案例连续跑 k 次重复（中途停下时，已跑的案例都有完整的 k 次）。可续跑：results 里已有的 (案例, 重复) 跳过。"""
    from quantmind.line_a.harness.llm import BudgetExceededError, TLSInterceptionError, canonical
    llms = {}
    stop = None
    for c in cases:
        for i in range(1, k + 1):
            rep = out / f"rep{i}"
            res_p = rep / "results.jsonl"
            if c["case_id"] in {r["case_id"] for r in _rows(res_p)}:
                continue
            spent = spent_total(out, k)
            if spent >= budget_total:
                stop = f"总费用 {spent:.4f} 元已到上限 {budget_total}"
                break
            if i not in llms:
                rep.mkdir(parents=True, exist_ok=True)
                rep_spent = sum(float(r.get("cost_rmb") or 0) for r in _rows(rep / "llm_ledger.jsonl") if not r.get("cached"))
                llms[i] = make_llm(rep, max(0.0, budget_per_rep - rep_spent))
            try:
                rec = run_case(llms[i], lake, c, rep / "runs")
            except (BudgetExceededError, TLSInterceptionError, NetworkForbiddenError) as e:
                stop = f"{type(e).__name__}: {e}"
                break
            rec["rep"] = i
            with res_p.open("a", encoding="utf-8") as f:
                f.write(canonical(rec) + "\n")
            log(json.dumps({k_: rec.get(k_) for k_ in ("case_id", "rep", "status", "recall", "problem_share")}, ensure_ascii=False))
        if stop:
            break
    if stop:
        log(f"[passk] 停止：{stop}")
    return {"stopped": stop, "spent_rmb": spent_total(out, k)}


def replay_check(cases: list[dict], ref: Path, lake: Path, scratch: Path, run_case: Callable = run_case_r,
                 make_llm: Callable | None = None) -> dict:
    """开跑前的离线门槛（0 次调用）：参照运行的缓存副本 + 联网即报错的替身，全部案例必须命中缓存、评分逐项与参照相同。"""
    from quantmind.line_a.harness.llm import LLM
    if scratch.exists():
        shutil.rmtree(scratch)
    scratch.mkdir(parents=True)
    shutil.copytree(ref / "_llm_cache", scratch / "_llm_cache")
    llm = make_llm(scratch) if make_llm else LLM(ledger=scratch / "llm_ledger.jsonl", cache_dir=scratch / "_llm_cache",
                                                 budget_rmb=0.0, transport=forbid_network)
    want = {r["case_id"]: r for r in _rows(ref / "results.jsonl")}
    diffs, errors = [], []
    for c in cases:
        try:
            got = run_case(llm, lake, c, scratch / "runs")
        except NetworkForbiddenError as e:
            errors.append({"case_id": c["case_id"], "error": str(e)})
            continue
        w = want.get(c["case_id"])
        bad = {k: (w.get(k) if w else None, got.get(k)) for k in COMPARE_KEYS if not w or w.get(k) != got.get(k)}
        if bad:
            diffs.append({"case_id": c["case_id"], "diff": bad})
    led = _rows(scratch / "llm_ledger.jsonl")
    return {"n_cases": len(cases), "n_calls": len(led), "n_cached": sum(bool(r.get("cached")) for r in led),
            "network_attempts": len(errors), "errors": errors[:10], "n_score_diffs": len(diffs), "diffs": diffs[:10],
            "passed": not errors and not diffs and len(led) > 0 and all(r.get("cached") for r in led)}


# ---------------------------------------------------------------------------- 报告
def _passed(r: dict) -> bool:
    """通过 F7：未弃答且有问题声明比例 = 0。"""
    return not r.get("abstained") and float(r.get("problem_share", 1.0)) == 0.0


def _strict(r: dict, field: str = "recall") -> bool:
    """严格通过（G1）：通过 F7 且召回 = 1。"""
    return _passed(r) and float(r.get(field, 0.0)) == 1.0


def _pk(by_case: dict[str, list[dict]], fn) -> dict:
    full = dict(by_case)
    n = len(full)
    allk = sum(all(fn(r) for r in rs) for rs in full.values())
    anyk = sum(any(fn(r) for r in rs) for rs in full.values())
    single = [fn(r) for rs in full.values() for r in rs]
    flips = [sum(fn(a) != fn(b) for a, b in zip(rs, rs[1:], strict=False)) for rs in full.values()]
    return {"n_cases": n, "pass_hat_k": allk / n if n else None, "pass_at_k": anyk / n if n else None,
            "single_run_rate": sum(single) / len(single) if single else None,
            "cases_unstable": sum(0 < sum(map(fn, rs)) < len(rs) for rs in full.values()), "mean_flips": statistics.mean(flips) if flips else None}


def _arm(rows: list[dict]) -> dict:
    ok = [r for r in rows if not r.get("abstained")]
    m = lambda key: sum(float(r.get(key, 0)) for r in ok) / max(1, len(ok))   # noqa: E731
    return {"n": len(rows), "abstain_rate": 1 - len(ok) / max(1, len(rows)), "mean_recall": m("recall"),
            "mean_recall_strict": m("recall_strict"), "mean_problem_share": m("problem_share"), "mean_n_claims": m("n_claims"),
            "hits_only_via_empty_field": sum(int(r.get("hits_only_via_empty_field", 0)) for r in rows),
            "n_hit_total": sum(int(r.get("n_hit", 0)) for r in rows)}


def report(out: Path, k: int, ref: Path | None = None, lake: Path | None = None) -> dict:
    reps = {i: _rows(out / f"rep{i}" / "results.jsonl") for i in range(1, k + 1)}
    by_case: dict[str, list[dict]] = {}
    for i in range(1, k + 1):
        for r in reps[i]:
            by_case.setdefault(r["case_id"], []).append(r)
    complete = {c: sorted(rs, key=lambda r: r["rep"]) for c, rs in by_case.items() if len(rs) == k}
    res: dict = {"k": k, "n_cases_complete": len(complete), "n_cases_partial": len(by_case) - len(complete),
                 "per_rep": {i: _arm(rows) for i, rows in reps.items()}}

    def spread(key):
        sds = [statistics.pstdev([float(r.get(key, 0)) for r in rs]) for rs in complete.values()]
        rng = [max(float(r.get(key, 0)) for r in rs) - min(float(r.get(key, 0)) for r in rs) for rs in complete.values()]
        return {"mean_within_case_sd": statistics.mean(sds) if sds else None, "mean_within_case_range": statistics.mean(rng) if rng else None,
                "cases_with_any_spread": sum(x > 0 for x in rng)}
    res["within_case"] = {key: spread(key) for key in ("recall", "recall_strict", "problem_share", "n_claims")}
    res["recall_histogram"] = dict(sorted(Counter(round(float(r.get("recall", 0)), 2) for rs in complete.values() for r in rs).items()))
    res["pass_f7"] = _pk(complete, _passed)
    res["pass_strict"] = _pk(complete, _strict)
    res["pass_strict_g7"] = _pk(complete, lambda r: _strict(r, "recall_strict"))
    # 单臂噪声：重复两两之间的臂级差（只用完整案例）
    arm = {i: _arm([r for rs in complete.values() for r in rs if r["rep"] == i]) for i in range(1, k + 1)}
    pairs = list(itertools.combinations(range(1, k + 1), 2))
    res["rep_pair_diffs"] = {key: sorted(round(arm[a][key] - arm[b][key], 6) for a, b in pairs)
                             for key in ("mean_recall", "mean_recall_strict", "mean_problem_share", "abstain_rate")}
    res["rep_pair_abs_max"] = {key: max(abs(x) for x in v) if v else None for key, v in res["rep_pair_diffs"].items()}
    # 哪些必须覆盖的事实时有时无（按 fact_id）
    unstable = Counter()
    for rs in complete.values():
        missed = [set(r.get("missed") or []) for r in rs if not r.get("abstained")]
        if missed:
            unstable.update(set().union(*missed) - set.intersection(*missed))
    res["facts_unstable_across_reps"] = dict(unstable.most_common())
    # 服务端是否事实上确定：同一请求哈希在不同重复之间的内容哈希
    led = {i: [x for x in _rows(out / f"rep{i}" / "llm_ledger.jsonl") if not x.get("cached")] for i in range(1, k + 1)}
    by_req: dict[str, list[str]] = {}
    for i in range(1, k + 1):
        for x in led[i]:
            by_req.setdefault(x["request_hash"], []).append(x["content_sha256"])
    same = [a == b for hs in by_req.values() for a, b in itertools.combinations(hs, 2)]
    res["content_identical_pair_rate"] = sum(same) / len(same) if same else None
    res["n_request_hashes_seen_in_all_reps"] = sum(len(hs) == k for hs in by_req.values())
    res["cost_rmb"] = {i: round(sum(float(x.get("cost_rmb") or 0) for x in led[i]), 6) for i in led}
    if ref is not None:
        rr = {r["case_id"]: r for r in _rows(ref / "results.jsonl")}
        res["reference"] = {"path": str(ref), **_arm(list(rr.values()))}
        if lake is not None:
            res["reference"]["strict"] = _reference_strict(ref, lake, rr)
        pos = []
        for c, rs in complete.items():
            if c in rr:
                vals = sorted(float(r.get("recall", 0)) for r in rs)
                x = float(rr[c].get("recall", 0))
                pos.append("below" if x < vals[0] else "above" if x > vals[-1] else "within")
        res["reference_recall_vs_reps"] = dict(Counter(pos))
    return res


def _reference_strict(ref: Path, lake: Path, rr: dict) -> dict:
    """R7 单次结果的 G7 严格口径补算（读 runs/*.json 里保存的输出与核验结果，0 次调用）。"""
    from quantmind.line_a.harness.evalset import gold_facts_a1
    tot, only_empty, rec_strict = 0, 0, []
    for r in rr.values():
        p = r.get("path")
        if not p or not Path(p).exists():
            continue
        x = json.loads(Path(p).read_text(encoding="utf-8"))
        s = score_strict(x.get("output"), x.get("checks") or [], gold_facts_a1(lake, r["ticker"], r["as_of"]), x.get("status", ""))
        tot += 1
        only_empty += s["hits_only_via_empty_field"]
        if not r.get("abstained"):
            rec_strict.append(s["recall_strict"])
    return {"n_cases": tot, "hits_only_via_empty_field": only_empty, "mean_recall_strict": statistics.mean(rec_strict) if rec_strict else None}


# ---------------------------------------------------------------------------- 命令行
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    rc = sub.add_parser("replay-check")
    rc.add_argument("--lake", type=Path, required=True)
    rc.add_argument("--ref", type=Path, default=REF_DEFAULT)
    rc.add_argument("--scratch", type=Path, required=True)
    rr = sub.add_parser("run")
    rr.add_argument("--lake", type=Path, required=True)
    rr.add_argument("--ref", type=Path, default=REF_DEFAULT)
    rr.add_argument("--out", type=Path, default=OUT_DEFAULT)
    rr.add_argument("--k", type=int, default=5)
    rr.add_argument("--budget-total", type=float, default=12.0)
    rr.add_argument("--budget-per-rep", type=float, default=3.0)
    rr.add_argument("--confirm-real-calls", action="store_true", help="真实调用 DeepSeek（之前必须由主控通知用户切到手机热点）")
    rp = sub.add_parser("report")
    rp.add_argument("--out", type=Path, default=OUT_DEFAULT)
    rp.add_argument("--k", type=int, default=5)
    rp.add_argument("--ref", type=Path, default=REF_DEFAULT)
    rp.add_argument("--lake", type=Path)
    rp.add_argument("--json", type=Path)
    a = ap.parse_args(argv)
    if a.cmd == "replay-check":
        cases = load_cases(a.lake, ref=a.ref)
        r = replay_check(cases, a.ref, a.lake, a.scratch)
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return 0 if r["passed"] else 1
    if a.cmd == "run":
        if not a.confirm_real_calls:
            raise SystemExit("run 会真实调用 DeepSeek：必须显式给 --confirm-real-calls（之前由主控通知用户切到手机热点）")
        from quantmind.line_a.harness.llm import LLM
        cases = load_cases(a.lake, ref=a.ref)
        a.out.mkdir(parents=True, exist_ok=True)
        (a.out / "cases.json").write_text(json.dumps(cases, ensure_ascii=False), encoding="utf-8")
        r = run(cases, a.k, a.out, a.lake,
                lambda rep, budget: LLM(ledger=rep / "llm_ledger.jsonl", cache_dir=rep / "_llm_cache", budget_rmb=budget),
                a.budget_total, a.budget_per_rep)
        print(json.dumps(r, ensure_ascii=False))
        return 0 if not r["stopped"] else 3
    r = report(a.out, a.k, a.ref, a.lake)
    text = json.dumps(r, ensure_ascii=False, indent=1, default=str)
    if a.json:
        a.json.write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
