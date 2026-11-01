"""V2 U20：pass^k 一致性框架（scripts/line_a/passk.py）——全部用替身，0 次真实调用.

- 缓存绕过：同一请求在独立缓存目录里各调一次（重复之间不共用缓存），同一目录里只调一次（生产行为不变）；
- 运行器：按案例为主序、每案 k 次、可续跑、总费用上限停、TLS 停；没有 --confirm-real-calls 拒绝运行；
- 指标：pass^k / pass@k / 单次通过率 / 翻转、案内标准差、重复两两差、内容哈希一致率、G7 严格口径（field 为空不算命中）；
- replay-check：缓存全部命中且评分与参照相同才通过；有一次要联网就不通过。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from quantmind.line_a.harness.llm import LLM, TLSInterceptionError  # noqa: E402
from scripts.line_a import passk  # noqa: E402

MSG = [{"role": "user", "content": "A1 600000.SH 20260506"}]


def fake_transport(calls: list):
    def t(url, headers, body):
        calls.append(body)
        return 200, {"choices": [{"message": {"content": f"answer-{len(calls)}"}, "finish_reason": "stop"}],
                     "usage": {"prompt_tokens": 10, "completion_tokens": 5}, "model": "deepseek-flash"}
    return t


def test_independent_cache_dirs_bypass_the_cache_without_changing_the_request(tmp_path):
    calls = []
    a = LLM(cache_dir=tmp_path / "rep1/_llm_cache", ledger=tmp_path / "rep1/l.jsonl", transport=fake_transport(calls))
    b = LLM(cache_dir=tmp_path / "rep2/_llm_cache", ledger=tmp_path / "rep2/l.jsonl", transport=fake_transport(calls))
    r1, r2 = a.chat(MSG), b.chat(MSG)
    assert len(calls) == 2 and calls[0] == calls[1]                       # 两次重复都真的发出，请求体逐字节相同（没有 nonce）
    assert r1.request_hash == r2.request_hash and r1.content != r2.content
    again = a.chat(MSG)                                                   # 同一缓存目录：照旧命中（生产与已判定结果的回放不变）
    assert again.cached and again.content == r1.content and len(calls) == 2


def rec(case_id, rep, recall=1.0, problem=0.0, abstained=False, missed=(), strict=None, empty=0, n_claims=20):
    return {"case_id": case_id, "rep": rep, "status": "abstain" if abstained else "ok", "abstained": abstained,
            "recall": recall, "recall_strict": recall if strict is None else strict, "problem_share": problem,
            "n_claims": n_claims, "n_hit": int(recall * 4), "missed": list(missed), "hits_only_via_empty_field": empty,
            "cost_rmb": 0.04}


def write_reps(out: Path, rows: list[dict], ledgers: dict[int, list[dict]] | None = None):
    for r in rows:
        p = out / f"rep{r['rep']}" / "results.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(r) + "\n")
    for i, rs in (ledgers or {}).items():
        p = out / f"rep{i}" / "llm_ledger.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("".join(json.dumps(x) + "\n" for x in rs), encoding="utf-8")


def test_report_metrics(tmp_path):
    k = 3
    rows = []
    for i in range(1, k + 1):
        rows.append(rec("A", i))                                                       # 3 次都严格通过
        rows.append(rec("B", i, recall=1.0 if i < 3 else 0.75, missed=() if i < 3 else ("income.revenue.latest",)))  # 第 3 次漏一个
        rows.append(rec("C", i, problem=0.05 if i == 2 else 0.0))                       # 第 2 次有一条核不上
        rows.append(rec("D", i, recall=1.0, strict=0.5, empty=2))                       # 默认口径全中，严格口径（field 为空不算）只有一半
    led = {i: [{"request_hash": "h_" + c, "content_sha256": ("same" if c == "A" else f"x{i}"), "cost_rmb": 0.04, "cached": False}
               for c in "ABCD"] for i in range(1, k + 1)}
    write_reps(tmp_path, rows, led)
    r = passk.report(tmp_path, k)
    assert r["n_cases_complete"] == 4
    f7 = r["pass_f7"]
    assert f7["pass_hat_k"] == 0.75 and f7["pass_at_k"] == 1.0 and f7["single_run_rate"] == pytest.approx(11 / 12)
    assert f7["cases_unstable"] == 1 and f7["mean_flips"] == pytest.approx(2 / 4)
    st = r["pass_strict"]
    assert st["pass_hat_k"] == 0.5 and st["cases_unstable"] == 2                        # B 漏一次、C 核不上一次
    assert r["pass_strict_g7"]["pass_hat_k"] == 0.25                                    # D 在严格口径下召回 0.5，不算严格通过
    assert r["within_case"]["recall"]["cases_with_any_spread"] == 1
    assert r["facts_unstable_across_reps"] == {"income.revenue.latest": 1}
    assert len(r["rep_pair_diffs"]["mean_recall"]) == 3 and r["rep_pair_abs_max"]["mean_recall"] == pytest.approx(0.0625)
    assert r["content_identical_pair_rate"] == pytest.approx(3 / 12)                    # 只有 A 的 3 对内容相同
    assert r["per_rep"][1]["hits_only_via_empty_field"] == 2


def test_strict_scoring_does_not_count_empty_field():
    gold = [{"fact_id": "income.revenue.latest", "metric": "revenue", "evidence_id": "e1"},
            {"fact_id": "income.n_income_attr_p.latest", "metric": "n_income_attr_p", "evidence_id": "e1"}]
    out = {"claims": [{"local_id": "c1", "evidence": [{"evidence_id": "e1", "field": "revenue"}]},
                      {"local_id": "c2", "evidence": [{"evidence_id": "e1"}]},                     # field 为空
                      {"local_id": "c3", "evidence": [{"evidence_id": "e1", "field": "n_income_attr_p"}]}]}
    checks = [{"local_id": "c1", "status": "verified"}, {"local_id": "c2", "status": "verified"}, {"local_id": "c3", "status": "mismatch"}]
    from quantmind.line_a.harness.evalset import score_a1
    assert score_a1(out, checks, gold, "ok")["recall"] == 1.0                      # 默认口径（不改）：c2 的空 field 两个都算命中
    s = passk.score_strict(out, checks, gold, "ok")
    assert s["recall_strict"] == 0.5 and s["hits_only_via_empty_field"] == 1


def fake_case_runner(script: dict):
    """script[(case_id, rep_index_called)] → 记录；按每个 LLM 对象（= 一次重复）调用次数区分。"""
    def run_case(llm, lake, case, runs_dir):
        llm.n = getattr(llm, "n", 0) + 1
        x = script.get((case["case_id"], llm.rep))
        if isinstance(x, Exception):
            raise x
        llm.spent += 1.0
        led = runs_dir.parent / "llm_ledger.jsonl"
        with led.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"request_hash": case["case_id"], "content_sha256": "c", "cost_rmb": 1.0, "cached": False}) + "\n")
        return {"case_id": case["case_id"], "status": "ok", "abstained": False, "recall": 1.0, "problem_share": 0.0}
    return run_case


class FakeLLM:
    def __init__(self, rep: Path, budget: float):
        self.rep, self.budget, self.spent = int(rep.name[3:]), budget, 0.0


CASES = [{"case_id": c, "as_of": "20240222", "ticker": "600000.SH"} for c in ("a", "b", "c")]


def test_runner_is_case_major_resumable_and_stops_at_total_budget(tmp_path):
    order = []
    run_case = fake_case_runner({})

    def logged(llm, lake, case, runs_dir):
        order.append((case["case_id"], llm.rep))
        return run_case(llm, lake, case, runs_dir)
    r = passk.run(CASES, 2, tmp_path, tmp_path, FakeLLM, budget_total=100, budget_per_rep=50, run_case=logged, log=lambda *a: None)
    assert r["stopped"] is None and order == [("a", 1), ("a", 2), ("b", 1), ("b", 2), ("c", 1), ("c", 2)]
    assert [x["rep"] for x in passk._rows(tmp_path / "rep2" / "results.jsonl")] == [2, 2, 2]
    order.clear()
    passk.run(CASES, 2, tmp_path, tmp_path, FakeLLM, 100, 50, run_case=logged, log=lambda *a: None)
    assert order == []                                                              # 续跑：都已有结果，不再调用
    out2 = tmp_path / "b2"
    r = passk.run(CASES, 2, out2, tmp_path, FakeLLM, budget_total=3.0, budget_per_rep=50, run_case=logged, log=lambda *a: None)
    assert r["stopped"] and "上限" in r["stopped"] and r["spent_rmb"] == 3.0          # 每次调用前读全部账本合计，到 3 元停


def test_runner_stops_on_tls_error(tmp_path):
    run_case = fake_case_runner({("b", 1): TLSInterceptionError("certificate verify failed")})
    r = passk.run(CASES, 2, tmp_path, tmp_path, FakeLLM, 100, 50, run_case=run_case, log=lambda *a: None)
    assert r["stopped"].startswith("TLSInterceptionError")
    assert {x["case_id"] for x in passk._rows(tmp_path / "rep1" / "results.jsonl")} == {"a"}


def test_run_refuses_without_explicit_confirmation(tmp_path):
    with pytest.raises(SystemExit, match="confirm-real-calls"):
        passk.main(["run", "--lake", str(tmp_path), "--out", str(tmp_path / "o")])


def ref_dir(tmp_path: Path) -> Path:
    ref = tmp_path / "ref"
    (ref / "_llm_cache").mkdir(parents=True)
    (ref / "results.jsonl").write_text("".join(json.dumps({"case_id": c["case_id"], "status": "ok", "abstained": False, "recall": 1.0,
                                                           "n_hit": 4, "n_gold": 4, "n_claims": 20, "verified_share": 1.0,
                                                           "problem_share": 0.0, "missed": []}) + "\n" for c in CASES), encoding="utf-8")
    return ref


def replay_runner(miss: str | None = None, recall_b: float = 1.0):
    def run_case(llm, lake, case, runs_dir):
        if case["case_id"] == miss:
            llm.transport("u", {}, {})                                                  # 缓存没命中：替身拒绝联网
        llm._log(type("R", (), {"model": "m", "model_version": "m", "request_hash": case["case_id"], "cached": True, "usage": {},
                                "cost_rmb": 0.0, "latency_s": 0, "finish_reason": "stop", "content": "", "tool_calls": []})(), {}, 200)
        return {"case_id": case["case_id"], "status": "ok", "abstained": False, "recall": recall_b if case["case_id"] == "b" else 1.0,
                "n_hit": 4, "n_gold": 4, "n_claims": 20, "verified_share": 1.0, "problem_share": 0.0, "missed": []}
    return run_case


def test_replay_check_passes_only_with_full_cache_hits_and_identical_scores(tmp_path):
    ref = ref_dir(tmp_path)
    ok = passk.replay_check(CASES, ref, tmp_path, tmp_path / "s1", run_case=replay_runner())
    assert ok["passed"] and ok["n_cached"] == 3 and ok["network_attempts"] == 0
    miss = passk.replay_check(CASES, ref, tmp_path, tmp_path / "s2", run_case=replay_runner(miss="c"))
    assert not miss["passed"] and miss["network_attempts"] == 1
    diff = passk.replay_check(CASES, ref, tmp_path, tmp_path / "s3", run_case=replay_runner(recall_b=0.75))
    assert not diff["passed"] and diff["diffs"][0]["case_id"] == "b"
