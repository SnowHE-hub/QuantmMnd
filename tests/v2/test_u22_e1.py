"""U22：Claude 代替 DeepSeek 做 A1 的实验脚本（预登记 docs/v2/prereg/U22_claude_vs_deepseek.md）. 全部离线：替身、假密钥、临时账本，0 次真实调用。"""
from __future__ import annotations

import copy
import importlib.util
import json
import re
import socket
import sys
from pathlib import Path

import pytest
from llm_budget_testcfg import llm_test_cfg

from quantmind.line_a.harness.llm import (
    BudgetExceededError,
    ExternalLLM,
    ProviderBudget,
    TLSInterceptionError,
)

ROOT = Path(__file__).resolve().parents[2]
CFG = llm_test_cfg()                     # 仓库 yaml 的价格、上限、目录 + 测试自己的 Claude 窗口（yaml 续期不影响这里）
SRC = (ROOT / "scripts" / "v2" / "u22_e1.py").read_text(encoding="utf-8")
PRED = "2026-11-10"
FAKE_KEY = "sk-fake-u22-not-a-key"


def _load():
    spec = importlib.util.spec_from_file_location("u22_e1", ROOT / "scripts" / "v2" / "u22_e1.py")
    m = importlib.util.module_from_spec(spec)
    sys.modules["u22_e1"] = m
    spec.loader.exec_module(m)
    return m


M = _load()


def tmp_cfg(tmp_path: Path) -> dict:
    """账本和缓存全部在临时目录，绝不碰真实目录。"""
    c = copy.deepcopy(CFG)
    c["ledger_dir"] = str(tmp_path / "claude_ledger")
    c["cache_dir"] = str(tmp_path / "claude_cache")
    c[M.BUCKET]["ledger_dir"] = str(tmp_path / "eval_ledger")
    c[M.BUCKET]["cache_dir"] = str(tmp_path / "eval_cache")
    return c


def case(i: int, s: str = "holdout7") -> dict:
    return {"case_id": f"{s}_{i:03d}", "as_of": "20240222", "ticker": f"{i:06d}.SZ", "board": "MAIN", "set": s, "task_sha256": "t", "evidence_sha256": "e",
            "gold_sha256": "g", "replay_ok": True, "replay_reason": None}


def samples() -> dict:
    cases = [case(i, s) for s in M.SETS for i in range(40)]
    return {"cases": cases, "order": M.order_cases(cases), "n_excluded": 0}


def write_samples(out: Path, s: dict | None = None) -> dict:
    s = s or samples()
    out.mkdir(parents=True, exist_ok=True)
    (out / "samples.json").write_text(json.dumps(s), encoding="utf-8")
    return s


def ok_body(content: str = "好") -> dict:
    return {"model": "m", "stop_reason": "end_turn", "content": [{"type": "text", "text": content}], "usage": {"input_tokens": 1000, "output_tokens": 2000}}


def ok_slice(llm, dt, ticker, role, runs, **kw):
    llm.chat([{"role": "system", "content": "s"}, {"role": "user", "content": ticker}], max_tokens=32000)
    return {"output": {"claims": []}, "checks": [], "status": "ok", "cost_rmb": 0.0, "steps": [], "errors": [], "path": "p"}


def run_mock(out: Path, cfg: dict, **kw) -> dict:
    kw.setdefault("transport", lambda u, h, b: (200, ok_body()))
    kw.setdefault("shas_fn", lambda c, lake: {"task_sha256": c["task_sha256"], "evidence_sha256": c["evidence_sha256"], "gold_sha256": c["gold_sha256"]})
    kw.setdefault("slice_fn", ok_slice)
    kw.setdefault("gold_fn", lambda lake, t, a: [])
    return M.run(out, "mock", lake=out, cfg=cfg, today=lambda: PRED, log=lambda s: None, **kw)


# ---------------------------------------------------------------------------- 请求
def test_uncached_body_is_byte_identical_to_external_llm():
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    a = ExternalLLM(model=M.HAIKU, provider="claude", effort="high")._body(msgs, None, False, 32000)
    b = M.U22LLM(model=M.HAIKU, provider="claude", effort="high")._body(msgs, None, False, 32000)
    assert json.dumps(a, sort_keys=False) == json.dumps(b, sort_keys=False)
    assert "cache_control" not in json.dumps(b)


def test_cache_markers_go_on_system_and_last_block_only():
    body = {"model": "m", "max_tokens": 1, "system": "S", "messages": [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": [{"type": "thinking", "thinking": "t", "signature": "x"}, {"type": "tool_use", "id": "1", "name": "n", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "1", "content": "r"}]}]}
    orig = copy.deepcopy(body)
    b = M.add_cache_markers(body)
    assert body == orig                                     # 不改传入的请求
    assert b["system"] == [{"type": "text", "text": "S", "cache_control": M.CC}]
    assert b["messages"][-1]["content"][-1]["cache_control"] == M.CC
    assert json.dumps(b).count("cache_control") == 2
    assert b["messages"][1] == orig["messages"][1]          # 带回的 thinking 块原样


def test_string_last_message_becomes_a_marked_text_block():
    b = M.add_cache_markers({"system": "S", "messages": [{"role": "user", "content": "x"}]})
    assert b["messages"][0]["content"] == [{"type": "text", "text": "x", "cache_control": M.CC}]


def test_cached_prefix_grows_append_only_in_a_tool_loop():
    """第 n 步的前缀（去掉标记后）必须是第 n+1 步请求的前缀，否则缓存读不到。"""
    from pydantic import BaseModel

    from quantmind.line_a.harness.loop import RoleSpec, Tool, run_role

    class Out(BaseModel):
        ok: bool
    seen = []

    def transport(url, h, body):
        seen.append(copy.deepcopy(body))
        if len(seen) < 3:
            blocks = [{"type": "thinking", "thinking": "想", "signature": "sig"},
                      {"type": "tool_use", "id": f"t{len(seen)}", "name": "f", "input": {"a": len(seen)}}]
            return 200, {"model": "m", "stop_reason": "tool_use", "content": blocks, "usage": {"input_tokens": 10, "output_tokens": 5}}
        return 200, ok_body('{"ok": true}')
    llm = M.U22LLM(model=M.HAIKU, provider="claude", effort="high", transport=transport, cache_markers=True)
    spec = RoleSpec("A1", "sys", [Tool("f", "d", {"type": "object", "properties": {"a": {"type": "integer"}}}, lambda a: {"v": a})], Out)
    rec = run_role(llm, spec, "task")
    assert rec.status == "ok"

    def strip(m):
        c = m["content"]
        return [{k: v for k, v in b.items() if k != "cache_control"} for b in ([{"type": "text", "text": c}] if isinstance(c, str) else c)]
    for a, b in zip(seen, seen[1:], strict=False):
        assert a["system"] == b["system"] and a["tools"] == b["tools"]
        assert [strip(m) for m in a["messages"]] == [strip(m) for m in b["messages"][:len(a["messages"])]]
    assert sum("cache_control" in json.dumps(m) for m in seen[-1]["messages"]) == 1


def test_cache_read_is_priced_as_cache_read(tmp_path):
    g = ProviderBudget(tmp_cfg(tmp_path), bucket=M.BUCKET)
    s = M.usage_summary([{"usage": {"input_tokens": 100, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 500, "output_tokens": 10},
                          "cost_usd": 0.0, "finish_reason": "stop"}], g, M.HAIKU)
    assert s["input_tokens"] == 1600 and s["cache_read"] == 1000 and s["step_inputs"] == [1600]
    assert s["cost_priced"] == pytest.approx(round((100 * .1 + 500 * .125 + 1000 * .01 + 10 * .5) / 1e6, 6))


def test_llm_py_has_no_cache_control_and_script_does_not_touch_it():
    llm_src = (ROOT / "quantmind/line_a/harness/llm.py").read_text(encoding="utf-8")
    assert '"cache_control"' not in llm_src
    t054 = (ROOT / "scripts/v2/t054_ext.py").read_text(encoding="utf-8")
    assert "u22" not in t054.lower()


# ---------------------------------------------------------------------------- 边界
def test_script_stays_away_from_u16_holdout8_and_personal_data():
    low = SRC.replace('"/.local/share/quantmind/personal"', "").lower()      # 这个串只出现在隐私扫描的标记里
    for bad in ("u16_t054", "personal", "brain", 'bucket="claude"', "anthropic_api_key", "deepseek_api_key"):
        assert bad not in low
    assert "holdout8" not in M.SETS


def test_sets_match_the_registered_r_arms():
    run_t054 = (ROOT / "scripts/line_a/run_t054.py").read_text(encoding="utf-8")
    for name in ("holdout4", "holdout5", "holdout6"):
        seed, dates = M.SETS[name]
        assert str(seed) in run_t054 and all(d in run_t054 for d in dates)
    pk = M.passk()
    assert pk.SETS["holdout7"] == M.SETS["holdout7"]


def test_other_buckets_are_refused(tmp_path):
    with pytest.raises(ValueError):
        M.make_llm(tmp_cfg(tmp_path), M.ARMS["HH"], 1, key_fn=lambda: "k", bucket="claude")


def test_bucket_sharing_the_u16_ledger_is_refused(tmp_path):
    c = tmp_cfg(tmp_path)
    c[M.BUCKET]["ledger_dir"] = c["ledger_dir"]
    with pytest.raises(BudgetExceededError):
        M.make_llm(c, M.ARMS["HH"], 1, key_fn=lambda: "k")


def test_mock_must_be_offline_and_real_must_use_the_bucket_ledger(tmp_path):
    c = tmp_cfg(tmp_path)
    with pytest.raises(ValueError):
        M.make_llm(c, M.ARMS["HH"], 1, transport=lambda *a: None)
    with pytest.raises(ValueError):
        M.make_llm(c, M.ARMS["HH"], 1, key_fn=lambda: "k", offline_root=tmp_path)


def test_ledger_and_cache_are_per_arm_and_reps_do_not_share_a_cache(tmp_path):
    c = tmp_cfg(tmp_path)
    a = M.make_llm(c, M.ARMS["HH"], 1, key_fn=lambda: "k")
    b = M.make_llm(c, M.ARMS["HH"], 2, key_fn=lambda: "k")
    d = M.make_llm(c, M.ARMS["HM"], 1, key_fn=lambda: "k")
    assert a.ledger == b.ledger and a.ledger.name == "u22_HH.jsonl" and a.ledger.parent == Path(c[M.BUCKET]["ledger_dir"])
    assert len({a.cache_dir, b.cache_dir, d.cache_dir}) == 3
    assert a.effort_policy == "strict" and a.effort == "high" and d.effort == "medium"


def test_arms_match_the_prereg():
    a = M.ARMS
    assert (a["HH"].model, a["HH"].effort, a["HH"].cache, a["HH"].single) == (M.HAIKU, "high", False, True)
    assert (a["HM"].model, a["HM"].effort) == (M.HAIKU, "medium")
    assert (a["SH"].model, a["SH"].effort, a["SH"].n_cases) == (M.SONNET, "high", 40)
    assert a["HC1"].cache and a["HC1"].single and a["HC1"].n_cases == 20
    assert a["HCL"].cache and not a["HCL"].single and a["HCL"].n_cases == 10
    assert not any("opus" in x.model for x in a.values())


# ---------------------------------------------------------------------------- 样本与计划
def test_order_is_deterministic_and_puts_r7_first():
    s = samples()
    assert s["order"] == samples()["order"]
    assert all(i.startswith("holdout7") for i in s["order"][:40]) and not any(i.startswith("holdout7") for i in s["order"][40:])
    assert s["order"][:40] != sorted(s["order"][:40])


def test_plan_sizes_and_order_match_the_prereg():
    items = M.plan(samples())
    n = {}
    for a, r, _ in items:
        n[(a, r)] = n.get((a, r), 0) + 1
    assert n == {("HH", 1): 160, ("HM", 1): 160, ("HC1", 1): 20, ("HCL", 1): 10, ("HH", 2): 10, ("HH", 3): 10, ("SH", 1): 40, ("SH", 2): 5, ("SH", 3): 5}
    seen = list(dict.fromkeys((a, r) for a, r, _ in items))
    assert seen == list(M.RUN_ORDER) and seen[-3:] == [("SH", 1), ("SH", 2), ("SH", 3)]


def test_passk_uses_the_same_cases_as_the_head_of_the_main_run():
    items = M.plan(samples())
    main = [c["case_id"] for a, r, c in items if (a, r) == ("HH", 1)]
    assert [c["case_id"] for a, r, c in items if (a, r) == ("HH", 2)] == main[:10]
    assert [c["case_id"] for a, r, c in items if (a, r) == ("SH", 3)] == main[:5]


def test_trial_is_two_r7_cases_per_arm_with_no_repeats():
    items = M.plan(samples(), limit=2)
    assert len(items) == 10 and {r for _, r, _ in items} == {1}
    assert len({c["case_id"] for _, _, c in items}) == 2 and all(c["set"] == "holdout7" for _, _, c in items)


def test_cases_that_failed_replay_are_never_planned():
    s = samples()
    s["cases"][0]["replay_ok"] = False
    bad = s["cases"][0]["case_id"]
    assert bad not in {c["case_id"] for _, _, c in M.plan(s)}


def test_too_many_excluded_cases_refuse_to_run(tmp_path):
    s = samples()
    s["n_excluded"] = M.MAX_EXCLUDED + 1
    write_samples(tmp_path, s)
    with pytest.raises(SystemExit):
        run_mock(tmp_path, tmp_cfg(tmp_path))


def test_replay_gate_reports_cache_miss_and_score_diff(tmp_path):
    pk = M.passk()
    ev = tmp_path / "eval"
    cases = [case(0), case(1), case(2)]
    for name in M.SETS:
        d = ev / f"t054_R_{name}"
        (d / "_llm_cache").mkdir(parents=True)
        (d / "results.jsonl").write_text("".join(json.dumps({"case_id": c["case_id"], **dict.fromkeys(pk.COMPARE_KEYS, 1)}) + "\n" for c in cases), encoding="utf-8")

    def fake(llm, lake, c, runs):
        if c["case_id"].endswith("000"):
            raise pk.NetworkForbiddenError("x")
        return {k: (2 if c["case_id"].endswith("001") and k == "recall" else 1) for k in pk.COMPARE_KEYS}
    bad = M.replay_gate(cases, tmp_path, tmp_path / "scratch", ev, run_case=fake)
    assert bad == {"holdout7_000": "cache_miss", "holdout7_001": "score_diff:recall"}


# ---------------------------------------------------------------------------- 运行与停止
def test_evidence_change_skips_without_sending(tmp_path):
    write_samples(tmp_path)
    sent = []
    res = run_mock(tmp_path, tmp_cfg(tmp_path), arms=("HH",), limit=1, transport=lambda u, h, b: (sent.append(1), (200, ok_body()))[1],
                   shas_fn=lambda c, lake: {"task_sha256": "changed", "evidence_sha256": "e", "gold_sha256": "g"})
    rows = M._rows(tmp_path / "results_mock.jsonl")
    assert sent == [] and rows[0]["status"] == "skipped_evidence_changed" and rows[0]["changed"] == ["task_sha256"]
    assert res["stopped"] is None


def test_tool_loop_arm_does_not_need_frozen_evidence(tmp_path):
    write_samples(tmp_path)
    def boom(c, lake):
        raise AssertionError("工具循环臂不查单次调用的任务哈希")
    run_mock(tmp_path, tmp_cfg(tmp_path), arms=("HCL",), limit=1, shas_fn=boom)
    assert M._rows(tmp_path / "results_mock.jsonl")[0]["single"] is False


def test_mock_run_resumes_without_rerunning_and_writes_only_offline(tmp_path):
    write_samples(tmp_path)
    c = tmp_cfg(tmp_path)
    res = run_mock(tmp_path, c, arms=("HH",), limit=2)
    assert res["ran"] == {"HH/rep1": 2}
    assert run_mock(tmp_path, c, arms=("HH",), limit=2)["ran"] == {}
    assert not Path(c[M.BUCKET]["ledger_dir"]).exists() and not Path(c[M.BUCKET]["cache_dir"]).exists()
    assert (tmp_path / "offline" / "ledger" / "u22_HH.jsonl").exists()


def test_cached_replay_keeps_usage_for_the_ratios_but_costs_nothing(tmp_path):
    write_samples(tmp_path)
    c = tmp_cfg(tmp_path)
    run_mock(tmp_path, c, arms=("HH",), limit=1)
    (tmp_path / "results_mock.jsonl").unlink()
    run_mock(tmp_path, c, arms=("HH",), limit=1)
    r = M._rows(tmp_path / "results_mock.jsonl")[0]
    assert r["n_cached"] == 1 and r["cost_usd"] == 0 and r["cost_priced"] > 0 and r["output_tokens"] == 2000


def test_three_consecutive_errors_stop_that_arm_only(tmp_path):
    write_samples(tmp_path)

    def bad(llm, *a, **k):
        if llm.model == M.HAIKU and llm.effort == "high":
            raise RuntimeError("HTTP 500")
        return ok_slice(llm, *a, **k)
    res = run_mock(tmp_path, tmp_cfg(tmp_path), arms=("HH", "HM"), limit=None, slice_fn=bad)
    assert res["arm_stopped"] == {"HH": "连续 3 案出错"} and res["ran"]["HH/rep1"] == 3 and res["ran"]["HM/rep1"] == 160


@pytest.mark.parametrize("exc", [TLSInterceptionError("tls"), BudgetExceededError("over")])
def test_tls_and_hard_budget_stop_everything(tmp_path, exc):
    write_samples(tmp_path)

    def bad(*a, **k):
        raise exc
    res = run_mock(tmp_path, tmp_cfg(tmp_path), slice_fn=bad)
    assert type(exc).__name__ in res["stopped"] and res["ran"] == {}


def test_soft_cap_stops_before_the_network_and_releases_the_reservation(tmp_path, monkeypatch):
    import httpx
    write_samples(tmp_path)
    c = tmp_cfg(tmp_path)
    led = Path(c[M.BUCKET]["ledger_dir"])
    led.mkdir(parents=True)
    (led / "u22_HH.jsonl").write_text(json.dumps({"utc": f"{PRED}T00:00:00", "provider": "claude", "status": 200, "model": M.HAIKU,
                                                  "cost_usd": M.SOFT_CAP_USD, "tokens": 1}) + "\n", encoding="utf-8")
    calls = []
    monkeypatch.setattr(httpx, "post", lambda *a, **k: calls.append(1))
    res = M.run(tmp_path, "real", "主控确认", 1, ("HH",), lake=tmp_path, cfg=c, key_fn=lambda: FAKE_KEY, slice_fn=ok_slice, today=lambda: PRED,
                shas_fn=lambda x, lake: {"task_sha256": x["task_sha256"], "evidence_sha256": x["evidence_sha256"], "gold_sha256": x["gold_sha256"]},
                gold_fn=lambda *a: [], log=lambda s: None)
    assert calls == [] and "SoftCapError" in res["stopped"]
    kinds = [r["kind"] for r in M._rows(led / "reservations.jsonl")]
    assert kinds == ["reserve", "release"]


def test_soft_cap_counts_only_u22_ledgers(tmp_path):
    (tmp_path / "u21b_x.jsonl").write_text(json.dumps({"cost_usd": 100.0}) + "\n", encoding="utf-8")
    (tmp_path / "u22_HH.jsonl").write_text(json.dumps({"cost_usd": 1.5}) + "\n", encoding="utf-8")
    assert M.spent_u22(tmp_path) == 1.5


def test_real_mode_needs_approval_and_never_prints_or_stores_the_key(tmp_path, monkeypatch, capsys):
    import httpx

    class R:
        status_code = 200
        text = ""

        @staticmethod
        def json():
            return ok_body()
    seen = {}

    def post(url, json=None, timeout=None, headers=None):
        seen["url"], seen["key"] = url, headers["x-api-key"]
        return R()
    monkeypatch.setattr(httpx, "post", post)
    write_samples(tmp_path)
    c = tmp_cfg(tmp_path)
    args = {"lake": tmp_path, "cfg": c, "key_fn": lambda: FAKE_KEY, "slice_fn": ok_slice, "today": lambda: PRED, "gold_fn": lambda *a: [], "log": print,
            "shas_fn": lambda x, lake: {"task_sha256": x["task_sha256"], "evidence_sha256": x["evidence_sha256"], "gold_sha256": x["gold_sha256"]}}
    with pytest.raises(SystemExit):
        M.run(tmp_path, "real", None, 1, ("HH",), **args)
    M.run(tmp_path, "real", "主控确认", 1, ("HH",), **args)
    assert seen["url"].startswith("https://api.anthropic.com/") and seen["key"] == FAKE_KEY
    blob = capsys.readouterr().out
    for p in [tmp_path, Path(c[M.BUCKET]["ledger_dir"]), Path(c[M.BUCKET]["cache_dir"])]:
        for f in p.rglob("*"):
            if f.is_file():
                blob += f.read_text(encoding="utf-8", errors="ignore")
    assert FAKE_KEY not in blob
    assert (Path(c[M.BUCKET]["ledger_dir"]) / "u22_HH.jsonl").exists()


def test_network_gate_blocks_and_restores():
    import httpx
    saved = httpx.post, socket.socket.connect
    with M.network_gate() as hits:
        with pytest.raises(RuntimeError):
            httpx.post("https://example.com")
        with pytest.raises(RuntimeError):
            socket.create_connection(("127.0.0.1", 9))
    assert hits["httpx.post"] == 1 and hits["create_connection"] == 1
    assert (httpx.post, socket.socket.connect) == saved


def test_mock_calls_every_tool_then_answers_and_scans_escaped_json(tmp_path):
    ev = tmp_path / "eval"
    c = case(1)
    d = ev / "t054_R_holdout7"
    (d / "runs").mkdir(parents=True)
    p = d / "runs" / "A1_x.json"
    p.write_text(json.dumps({"output": {"claims": []}}), encoding="utf-8")
    (d / "results.jsonl").write_text(json.dumps({"case_id": c["case_id"], "path": str(p)}) + chr(10), encoding="utf-8")
    mock = M.Mock([c], ev)
    task = f"研究对象：{c['ticker']}；as_of = {c['as_of']}（只能使用这一天及之前已发布的信息）" + json.dumps({"cash": 1})
    body = {"model": "m", "max_tokens": 1, "tools": [{"name": "a"}, {"name": "b"}], "messages": [{"role": "user", "content": task}]}
    st, r = mock("u", {}, body)
    assert st == 200 and r["stop_reason"] == "tool_use" and r["content"][1]["name"] == "a"
    body["messages"] += [{"role": "assistant", "content": r["content"]}, {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "1", "content": "x"}]}]
    assert mock("u", {}, body)[1]["content"][1]["name"] == "b"
    body["messages"] += [{"role": "assistant", "content": []}, {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "2", "content": "x"}]}]
    st, r = mock("u", {}, body)
    assert r["stop_reason"] == "end_turn" and json.loads(r["content"][1]["text"]) == {"claims": []}
    assert mock.private_hits['"cash":'] == 3


def test_costs_report_has_no_quality_metrics(tmp_path):
    (tmp_path / "results.jsonl").write_text(json.dumps({"arm": "HH", "rep": 1, "status": "ok", "recall": 0.5, "problem_share": 0.1, "n_calls": 1, "input_tokens": 5,
                                                        "output_tokens": 6, "cost_usd": .01, "cost_priced": .01, "secs": 2.0}) + "\n", encoding="utf-8")
    txt = json.dumps(M.costs(tmp_path))
    assert "recall" not in txt and "problem" not in txt and '"cases": 1' in txt


# ---------------------------------------------------------------------------- 逐案
def test_strict_claims_drop_single_reference_to_a_gold_fact():
    gold = [{"evidence_id": "e1", "metric": "revenue"}]
    out = {"claims": [{"claim_type": "reported_fact", "evidence": [{"evidence_id": "e1", "field": "revenue"}]},
                      {"claim_type": "reported_fact", "evidence": [{"evidence_id": "e2", "field": "revenue"}]},
                      {"claim_type": "computed", "evidence": [{"evidence_id": "e1", "field": "revenue"}]}]}
    assert M.strict_model_claims(out, [], gold) == 2


# ---------------------------------------------------------------------------- 门槛
def rows(n: int, **kw) -> dict:
    return {f"c{i}": {"recall": 1.0, "problem_share": 0.0, "n_claims": 20, "n_gold": 4, "strict_model_claims": 10, "status": "ok", **kw} for i in range(n)}


def test_gates_pass_on_identical_results():
    g = M.gates(rows(40), rows(40), 40)
    assert g["passed"] and all(g["q"].values())


def test_q1_uses_the_upper_bound_not_the_point_estimate():
    r, x = rows(40), rows(40)
    for i in range(3):                                      # 均值差 3.75pp，点估计过，区间上界过不了
        x[f"c{i}"]["recall"] = 0.5
    g = M.gates(x, r, 40)
    assert g["point_estimate_q1"] and not g["q"]["Q1"] and not g["passed"]


def test_q2_uses_the_upper_bound():
    x = rows(40)
    x["c0"]["problem_share"] = 0.6
    g = M.gates(x, rows(40), 40)
    assert g["point_estimate_q2"] and not g["q"]["Q2"]


def test_abstentions_count_as_zero_recall_and_fail_q3():
    x = rows(40)
    for i in range(5):
        x[f"c{i}"].update(abstained=True, recall=0.0, strict_model_claims=0)
    assert not M.gates(x, rows(40), 40)["q"]["Q3"]


def test_errors_fail_q4():
    x = rows(40)
    for i in range(3):
        x[f"c{i}"]["status"] = "error: ProviderError"
    assert not M.gates(x, rows(40), 40)["q"]["Q4"]


def test_q5_needs_half_of_r_non_gold_claims():
    assert not M.gates(rows(40, strict_model_claims=7), rows(40), 40)["q"]["Q5"]
    assert M.gates(rows(40, strict_model_claims=8), rows(40), 40)["q"]["Q5"]


def test_under_90_percent_complete_fails_and_skips_do_not_count():
    x = rows(40)
    assert not M.gates(dict(list(x.items())[:35]), rows(40), 40)["passed"]
    for i in range(5):
        x[f"c{i}"]["status"] = "skipped_evidence_changed"
    assert not M.gates(x, rows(40), 40)["passed"]


def test_boot_is_the_same_as_s_verdict():
    import numpy as np
    v = [0.0] * 30 + [0.25] * 10
    a = np.array(v)
    rng = np.random.default_rng(7)
    m = [a[rng.integers(0, len(a), len(a))].mean() for _ in range(10000)]
    assert M.boot(v) == (float(a.mean()), float(np.quantile(m, .025)), float(np.quantile(m, .975)))


# ---------------------------------------------------------------------------- 每日成本与决策
PH, PS = M.prices(CFG, M.HAIKU), M.prices(CFG, M.SONNET)


def test_prices_are_the_budget_yaml_first_tier():
    assert CFG["claude"]["models"][M.HAIKU]["tiers"][0] == PH and PH["input"] == .10 and PH["cache_read"] == .01 and PH["cache_write_5m"] == .125


def test_base_table_reproduces_the_survey_numbers():
    assert M.daily_cost(PH, 1, 1) == pytest.approx(2.414, abs=.002)
    assert M.daily_cost(PH, 1, 1, kappa=1.0) == pytest.approx(1.782, abs=.002)
    assert M.daily_cost(PS, 1, 1) == pytest.approx(48.27, abs=.02)
    assert M.daily_cost(PH, 1, 1, roles=("A1", "F9")) == pytest.approx(.215, abs=.002)
    assert M.daily_cost(PH, 1, 1, n=10, kappa=1.0) == pytest.approx(1.782 * 10 / 37, abs=.002)


def test_lower_kappa_costs_more_and_output_ratio_scales():
    assert M.daily_cost(PH, 1, 1, kappa=.5) > M.daily_cost(PH, 1, 1, kappa=1.0)
    assert M.daily_cost(PH, 1, 2) - M.daily_cost(PH, 1, 1) == pytest.approx(sum(b["ct"] for b in M.BASE.values()) * .5 / 1e6)


def test_n_above_37_scales_at_one():
    assert M.daily_cost(PH, 1, 1, n=40) == M.daily_cost(PH, 1, 1, n=37)


def test_affordable_picks_the_largest_n_and_uses_cache_when_it_helps():
    a = M.affordable(PH, 1, 1, kappa=1.0)
    assert a["n"] == 10 and a["cached"] and a["cost"] <= M.DAILY_CAP_USD and a["a1_f9_ok"]


def test_kappa_below_threshold_forbids_cache_in_the_projection():
    a = M.affordable(PH, 1, 1, kappa=.74)
    assert not a["cached"] and a["n"] == 5
    assert M.affordable(PH, 1, 1, kappa=None)["n"] == 5


def test_outcome_o2_after_blind_pass_and_pending_before():
    c = {"HH": {"passed": True, "m_i": 1, "m_o": 1}, "HM": {"passed": False, "m_i": 1, "m_o": .5}}
    assert M.decide(c, None, 1.0, PH, PS)["outcome"] == "pending_blind"
    d = M.decide(c, None, 1.0, PH, PS, {"HH": "pass"})
    assert d["outcome"] == "O2" and d["winner"] == "HH" and d["scheme"]["n"] == 10


def test_outcome_o1_when_full_load_fits():
    c = {"HH": {"passed": True, "m_i": .1, "m_o": .1}}
    assert M.decide(c, None, None, PH, PS, {"HH": "pass"})["outcome"] == "O1"


def test_cheaper_candidate_wins_on_n_and_ties_go_to_hh():
    c = {"HH": {"passed": True, "m_i": 1, "m_o": 1}, "HM": {"passed": True, "m_i": 1, "m_o": .5}}
    assert M.decide(c, None, 1.0, PH, PS, {"HM": "pass"})["winner"] == "HM"
    c["HM"]["m_o"] = 1
    assert M.decide(c, None, 1.0, PH, PS, {"HH": "pass"})["winner"] == "HH"


def test_veto_moves_to_the_other_candidate():
    c = {"HH": {"passed": True, "m_i": 1, "m_o": 1}, "HM": {"passed": True, "m_i": 1, "m_o": .5}}
    d = M.decide(c, None, 1.0, PH, PS, {"HM": "veto", "HH": "pass"})
    assert d["winner"] == "HH" and d["vetoed"] == ["HM"]


def test_a1_f9_is_the_o2_fallback_when_no_full_role_scheme_fits():
    c = {"HH": {"passed": True, "m_i": 3, "m_o": 1.5}}
    a = M.affordable(PH, 3, 1.5, None)
    assert a["n"] == 0 and a["a1_f9_ok"]
    d = M.decide(c, None, None, PH, PS, {"HH": "pass"})
    assert d["outcome"] == "O2" and d["scheme"]["n"] == 0


def test_haiku_good_but_unaffordable_is_o4_even_if_sonnet_passes():
    c = {"HH": {"passed": True, "m_i": 10, "m_o": 10}}
    assert M.decide(c, {"passed": True, "m_i": 1, "m_o": 1}, None, PH, PS)["outcome"] == "O4"


def test_o3_when_haiku_fails_and_sonnet_a1_fits():
    c = {"HH": {"passed": False, "m_i": 1, "m_o": 1}, "HM": {"passed": False, "m_i": 1, "m_o": 1}}
    d = M.decide(c, {"passed": True, "m_i": 1, "m_o": .6}, None, PH, PS)
    assert d["outcome"] == "O3" and d["scheme"]["n"] >= 5


def test_o3_after_all_haiku_vetoed():
    c = {"HH": {"passed": True, "m_i": 1, "m_o": 1}}
    assert M.decide(c, {"passed": True, "m_i": 1, "m_o": .6}, None, PH, PS, {"HH": "veto"})["outcome"] == "O3"


def test_o4_when_nothing_passes_or_sonnet_cannot_reach_five_cases():
    c = {"HH": {"passed": False, "m_i": 1, "m_o": 1}}
    assert M.decide(c, {"passed": False, "m_i": 1, "m_o": 1}, None, PH, PS)["outcome"] == "O4"
    assert M.decide(c, {"passed": True, "m_i": 1, "m_o": 2}, None, PH, PS)["outcome"] == "O4"


def test_kappa_compares_reads_with_what_could_have_been_read():
    rows_ = [{"step_inputs": [100, 200, 300], "cache_read": 240}, {"step_inputs": [100], "cache_read": 0}]
    assert M.measured_kappa(rows_) == pytest.approx(.8)
    assert M.measured_kappa([{"step_inputs": [100], "cache_read": 0}]) is None
    assert M.measured_kappa([{"step_inputs": [100, 200], "cache_read": 500}]) == 1.0


def test_verdict_computes_ratios_on_the_same_cases(tmp_path):
    ev = tmp_path / "eval"
    s = samples()
    write_samples(tmp_path, s)
    c0 = next(c for c in s["cases"] if c["set"] == "holdout7")
    for name in M.SETS:
        d = ev / f"t054_R_{name}"
        d.mkdir(parents=True)
        rs = [c for c in s["cases"] if c["set"] == name]
        (d / "results.jsonl").write_text("".join(json.dumps({"case_id": c["case_id"], "recall": 1.0, "problem_share": 0.0, "n_claims": 20, "n_gold": 4}) + "\n" for c in rs), encoding="utf-8")
        (d / "llm_ledger.jsonl").write_text("".join(json.dumps({"usage": {"prompt_tokens": 100, "completion_tokens": 50}, "meta": {"ticker": c["ticker"], "as_of": c["as_of"]}}) + "\n"
                                                    for c in rs[:1]), encoding="utf-8")
    (tmp_path / "results_mock.jsonl").write_text(json.dumps({"arm": "HH", "rep": 1, "case_id": c0["case_id"], "status": "ok", "recall": 1.0, "problem_share": 0.0,
                                                             "strict_model_claims": 10, "input_tokens": 120, "output_tokens": 25}) + "\n", encoding="utf-8")
    res = M.verdict(tmp_path, "mock", ev=ev, cfg=CFG)
    # 四个集的同一 ticker、as_of 都是同一对，账本里 4 行都算在内
    assert res["arms"]["HH"]["m_i"] == pytest.approx(120 / 400) and res["arms"]["HH"]["m_o"] == pytest.approx(25 / 200)
    assert res["arms"]["HH"]["passed"] is False and res["decision"]["outcome"] == "O4"


# ---------------------------------------------------------------------------- 盲审
def test_alloc_uses_largest_remainder_and_fills_shortfalls():
    assert M.alloc({"a": 50, "b": 30, "c": 20}, 40) == {"a": 20, "b": 12, "c": 8}
    assert sum(M.alloc({"a": 7, "b": 3, "c": 1}, 5).values()) == 5
    assert M.alloc({"a": 2, "b": 100}, 40)["a"] <= 2


def _run_file(tmp_path, name, text, status="verified"):
    p = tmp_path / f"{name}.json"
    p.write_text(json.dumps({"checks": [{"local_id": "c1", "status": status}, {"local_id": "c2", "status": "verified"}], "evidence": {"e1": {"evidence_id": "e1", "x": 1}},
                             "output": {"claims": [{"local_id": "c1", "claim_type": "reported_fact", "text": text, "value": 1, "unit": "元", "period": "2024", "evidence": [{"evidence_id": "e1", "field": "x"}]},
                                                   {"local_id": "c2", "claim_type": "open_question", "text": "问", "evidence": []}]}}), encoding="utf-8")
    return {"path": str(p), "ticker": "000001.SZ", "as_of": "20240222"}


def test_packet_is_blind_and_only_has_passed_non_questions(tmp_path):
    x = [_run_file(tmp_path, f"x{i}", f"甲{i}") for i in range(3)] + [_run_file(tmp_path, "bad", "未通过", "mismatch")]
    r = [_run_file(tmp_path, f"r{i}", f"乙{i}") for i in range(3)]
    res = M.build_packet(x, r, "HH", tmp_path / "b", n=2)
    txt = (tmp_path / "b" / "packet.jsonl").read_text(encoding="utf-8")
    assert res["n"] == 4 and "未通过" not in txt and "问" not in txt and "source" not in txt
    key = json.loads((tmp_path / "b" / "key.json").read_text(encoding="utf-8"))
    assert sorted(key["key"].values()) == ["HH", "HH", "R", "R"]
    a = (tmp_path / "b" / "packet.jsonl").read_text(encoding="utf-8")
    M.build_packet(x, r, "HH", tmp_path / "b2", n=2)
    assert a == (tmp_path / "b2" / "packet.jsonl").read_text(encoding="utf-8")


def test_packet_carries_formula_and_inputs_with_their_evidence(tmp_path):
    p = tmp_path / "run.json"
    claims = [{"local_id": "c1", "claim_type": "reported_fact", "text": "收入", "value": 2, "evidence": [{"evidence_id": "e1", "field": "x"}]},
              {"local_id": "c2", "claim_type": "reported_fact", "text": "去年", "value": 1, "evidence": [{"evidence_id": "e2", "field": "x"}]},
              {"local_id": "c3", "claim_type": "computed", "text": "增长", "value": 100, "formula": "(c1-c2)/c2*100", "evidence": []},
              {"local_id": "c4", "claim_type": "inference", "text": "判断", "inputs": ["c3"], "evidence": []}]
    p.write_text(json.dumps({"checks": [{"local_id": c["local_id"], "status": "verified"} for c in claims], "evidence": {"e1": {"v": 2}, "e2": {"v": 1}},
                             "output": {"claims": claims}}), encoding="utf-8")
    pool = {c["text"]: c for c in M.claim_pool([{"path": str(p), "ticker": "t", "as_of": "a"}], "R")}
    assert pool["增长"]["formula"] == "(c1-c2)/c2*100"
    assert [i["ref"] for i in pool["增长"]["inputs"]] == ["c1", "c2"] and pool["增长"]["inputs"][0]["evidence"][0]["record"] == {"v": 2}
    assert [i["ref"] for i in pool["判断"]["inputs"]] == ["c3", "c1", "c2"]          # 间接依赖也带上
    assert pool["收入"]["inputs"] == []


def test_packet_refuses_a_model_name_in_the_text(tmp_path):
    with pytest.raises(ValueError):
        M.build_packet([_run_file(tmp_path, "x", "由 Claude 写的")], [_run_file(tmp_path, "r", "乙")], "HH", tmp_path / "b", n=1)


def test_model_name_in_a_public_record_is_kept_and_reported(tmp_path):
    x = _run_file(tmp_path, "x", "甲")
    r = _run_file(tmp_path, "r", "乙")
    d = json.loads(Path(r["path"]).read_text(encoding="utf-8"))
    d["evidence"]["e1"]["change_reason"] = "以 Deepseek 为代表的技术开源"
    Path(r["path"]).write_text(json.dumps(d), encoding="utf-8")
    res = M.build_packet([x], [r], "HH", tmp_path / "b", n=1)
    assert res["words_in_public_records"] == {"deepseek": 1}
    assert "以 Deepseek 为代表" in (tmp_path / "b" / "packet.jsonl").read_text(encoding="utf-8")


def test_unblind_veto_rules():
    key = {"arm": "HH", "key": {f"x{i}": "HH" for i in range(6)} | {f"r{i}": "R" for i in range(6)}}
    v = {f"x{i}": "wrong" for i in range(4)} | {f"x{i}": "correct" for i in range(4, 6)} | {f"r{i}": "correct" for i in range(6)}
    assert M.unblind(key, v)["result"] == "veto"
    v["x3"] = "correct"
    assert M.unblind(key, v)["result"] == "pass"
    v["x3"] = "unsure"                                      # 算成 wrong 会改变结论，按否决
    assert M.unblind(key, v)["result"] == "veto"
    v = dict.fromkeys(key["key"], "correct") | {"x0": "wrong", "r0": "wrong"}
    assert M.unblind(key, v)["gap"] == 0


def test_prereg_and_script_agree_on_the_fixed_numbers():
    pre = (ROOT / "docs/v2/prereg/U22_claude_vs_deepseek.md").read_text(encoding="utf-8")
    for s in ("20261110", "20261111", "20261112", "0.50 美元", "软上限 6 美元", "κ ≥ 0.75"):
        assert s in pre
    assert (M.SEED_R7, M.SEED_REST, M.SEED_BLIND) == (20261110, 20261111, 20261112)
    assert (M.DAILY_CAP_USD, M.SOFT_CAP_USD, M.KAPPA_MIN) == (.50, 6.0, .75)
    for role, b in M.BASE.items():
        row = next(x for x in pre.splitlines() if x.startswith(f"| {role} |") and "," in x)
        nums = [int(n.replace(",", "")) for n in re.findall(r"[\d,]+\d|\b0\b", row.split("|", 2)[2])]
        assert nums == [b["pt"], b["ct"], b["rd"]]
