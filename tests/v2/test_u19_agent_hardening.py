"""U19：agent 工程加固——G0 独立 Claude 预算桶、G3 effort 映射表、G4 可观测性、G5 停止原因与错误类型、G6 工具契约、G8 并发。
全部离线：替身 transport / httpx.post，socket.connect 禁用，假密钥，临时账本。"""
from __future__ import annotations

import json
import logging
import socket
import threading
import time
from pathlib import Path

import httpx
import pytest
import yaml
from pydantic import BaseModel

from quantmind.line_a.harness import llm as hl
from quantmind.line_a.harness.loop import STOP_REASONS, RoleSpec, StopReason, Tool, example_args, run_role

ROOT = Path(__file__).resolve().parents[2]
PUBLIC = [{"role": "system", "content": "你是 A 股投研助手。"}, {"role": "user", "content": "贵州茅台 2025 年报营收是多少？"}]


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def refuse(*a, **k):
        raise OSError("测试里禁止真实联网")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


def _shipped() -> dict:
    return yaml.safe_load((ROOT / "configs/v2/llm_budget.yaml").read_text(encoding="utf-8"))


# ============================================================================ G0 独立预算桶
def _cfg(tmp_path) -> dict:
    cfg = _shipped()
    cfg["ledger_dir"] = str(tmp_path / "u16_ledger")
    cfg["claude_agent_eval"]["ledger_dir"] = str(tmp_path / "agent_ledger")
    return cfg


def _row(cost, utc="2026-11-02T00:00:00+00:00", **kw):
    return json.dumps({"utc": utc, "provider": "claude", "status": 200, "cached": False, "model": "claude-sonnet-5-5",
                       "cost_usd": cost, **kw}) + "\n"


class ClaudeNet:
    def __init__(self):
        self.calls = []

    def __call__(self, url, json=None, timeout=None, headers=None, **kw):
        self.calls.append(json)
        data = {"model": "claude-sonnet-5-5", "stop_reason": "end_turn", "content": [{"type": "text", "text": "{}"}],
                "usage": {"input_tokens": 1000, "output_tokens": 200}}
        return type("R", (), {"status_code": 200, "json": lambda s: data, "text": ""})()


def _agent_llm(tmp_path, guard, **kw):
    return hl.ExternalLLM(model="claude-sonnet-5-5", provider="claude", ledger=guard.ledger_dir / "e.jsonl",
                          cache_dir=tmp_path / "cache", key_fn=lambda: "FAKE-KEY", guard=guard, max_retries=0, effort="low", **kw)


def test_g0_shipped_buckets_and_u16_bucket_unchanged():
    cfg = _shipped()
    assert cfg["claude"]["cap_usd"] == 80.0 and cfg["claude"]["window"] == {"start": "2026-10-31", "end": "2026-11-14"}
    assert cfg["ledger_dir"].endswith("/v2/llm_external/ledger")                       # U16 的账本目录不变
    a = cfg["claude_agent_eval"]
    assert a["cap_usd"] == 20.0 and a["window"] == {"start": "2026-11-01", "end": "2026-11-30"}
    assert Path(a["ledger_dir"]).resolve() != Path(cfg["ledger_dir"]).resolve()
    assert Path(a["cache_dir"]).resolve() != Path(cfg["cache_dir"]).resolve()
    assert cfg["claude_global"] == {"cap_usd": 100.0, "buckets": ["claude", "claude_agent_eval"]}
    assert cfg["claude"]["cap_usd"] + a["cap_usd"] <= cfg["claude_global"]["cap_usd"]
    assert "default_effort" not in cfg["claude"]                                       # G3：没人读的配置删掉


def test_g0_buckets_are_separate_ledgers(tmp_path, monkeypatch):
    net = ClaudeNet()
    monkeypatch.setattr(httpx, "post", net)
    cfg = _cfg(tmp_path)
    agent = hl.ProviderBudget(cfg, bucket="claude_agent_eval", today=lambda: "2026-11-02")
    u16 = hl.ProviderBudget(cfg, today=lambda: "2026-11-02")
    (tmp_path / "u16_ledger").mkdir()
    (tmp_path / "u16_ledger" / "old.jsonl").write_text(_row(5.0), encoding="utf-8")
    _agent_llm(tmp_path, agent).chat(PUBLIC, max_tokens=256)
    assert len(net.calls) == 1
    assert agent.claude_spent() == pytest.approx((1000 * 2 + 200 * 10) / 1e6)
    assert u16.claude_spent() == pytest.approx(5.0)                                    # 默认桶读数不受新桶影响
    assert {p.name for p in (tmp_path / "agent_ledger").glob("*.jsonl")} == {"e.jsonl", hl.RESERVATIONS_NAME}
    assert [p.name for p in (tmp_path / "u16_ledger").glob("*.jsonl")] == ["old.jsonl"]
    res = [json.loads(x) for x in (tmp_path / "agent_ledger" / hl.RESERVATIONS_NAME).read_text().splitlines()]
    call = json.loads((tmp_path / "agent_ledger" / "e.jsonl").read_text().splitlines()[0])
    assert call["pre_check"]["bucket"] == "claude_agent_eval" and call["pre_check"]["global_cap_usd"] == 100.0
    assert call["reservation"] == res[0]["reservation"]


def test_g0_agent_cap_20_and_window_30(tmp_path, monkeypatch):
    net = ClaudeNet()
    monkeypatch.setattr(httpx, "post", net)
    cfg = _cfg(tmp_path)
    (tmp_path / "agent_ledger").mkdir()
    (tmp_path / "agent_ledger" / "old.jsonl").write_text(_row(19.999), encoding="utf-8")
    g = hl.ProviderBudget(cfg, bucket="claude_agent_eval", today=lambda: "2026-11-02")
    with pytest.raises(hl.BudgetExceededError, match="上限 20.0 美元"):
        _agent_llm(tmp_path, g).chat(PUBLIC, max_tokens=256)
    late = hl.ProviderBudget(cfg, bucket="claude_agent_eval", today=lambda: "2026-12-01")
    with pytest.raises(hl.BudgetExceededError, match="窗口"):
        _agent_llm(tmp_path, late).chat(PUBLIC, max_tokens=256)
    assert net.calls == []


def test_g0_global_cap_sums_all_claude_buckets(tmp_path, monkeypatch):
    net = ClaudeNet()
    monkeypatch.setattr(httpx, "post", net)
    cfg = _cfg(tmp_path)
    cfg["claude_global"]["cap_usd"] = 90.0                      # 收紧全局上限，让全局约束先于本桶上限生效
    (tmp_path / "u16_ledger").mkdir()
    (tmp_path / "u16_ledger" / "old.jsonl").write_text(_row(79.0), encoding="utf-8")
    (tmp_path / "agent_ledger").mkdir()
    (tmp_path / "agent_ledger" / "old.jsonl").write_text(_row(10.999), encoding="utf-8")   # 本桶 11.0 < 20，合计 90.0 + 本次最坏 > 90
    g = hl.ProviderBudget(cfg, bucket="claude_agent_eval", today=lambda: "2026-11-02")
    with pytest.raises(hl.BudgetExceededError, match="全局上限 90.0"):
        _agent_llm(tmp_path, g).chat(PUBLIC, max_tokens=256)
    assert net.calls == []
    cfg["claude_global"]["cap_usd"] = 100.0
    g = hl.ProviderBudget(cfg, bucket="claude_agent_eval", today=lambda: "2026-11-02")
    _agent_llm(tmp_path, g).chat(PUBLIC, max_tokens=256)
    assert len(net.calls) == 1
    # U16 的默认桶不读别的桶：新桶账本坏了也不影响 U16（口径不变）
    (tmp_path / "agent_ledger" / "bad.jsonl").write_text("{broken\n", encoding="utf-8")
    assert hl.ProviderBudget(cfg, today=lambda: "2026-11-02").check("claude", "claude-sonnet-5-5", 100, 100)
    with pytest.raises(hl.BudgetExceededError, match="无法解析"):                     # 新桶自己 fail-closed
        g.check("claude", "claude-sonnet-5-5", 100, 100)


def test_g0_misconfigured_bucket_refused(tmp_path):
    cfg = _cfg(tmp_path)
    with pytest.raises(hl.BudgetExceededError, match="没有在 llm_budget.yaml 里登记"):
        hl.ProviderBudget(cfg, bucket="nope")
    bad = _cfg(tmp_path)
    bad["claude_agent_eval"]["ledger_dir"] = bad["ledger_dir"]
    with pytest.raises(hl.BudgetExceededError, match="不能与默认桶相同"):
        hl.ProviderBudget(bad, bucket="claude_agent_eval")
    nog = _cfg(tmp_path)
    nog["claude_global"]["buckets"] = ["claude"]
    with pytest.raises(hl.BudgetExceededError, match="claude_global"):
        hl.ProviderBudget(nog, bucket="claude_agent_eval", today=lambda: "2026-11-02").check("claude", "claude-sonnet-5-5", 10, 10)
    with pytest.raises(hl.BudgetExceededError, match="只用于 Claude"):
        hl.ProviderBudget(cfg, bucket="claude_agent_eval", today=lambda: "2026-11-02").check("glm", "glm-5.3-flash", 10, 10)


# ============================================================================ G3 effort 映射表
@pytest.mark.parametrize(("provider", "model", "level", "body"), [
    ("deepseek", "deepseek-flash", "none", {"thinking": {"type": "disabled"}}),
    ("deepseek", "deepseek-flash", "low", {"thinking": {"type": "enabled"}, "reasoning_effort": "low"}),
    ("deepseek", "deepseek-flash", "high", {"thinking": {"type": "enabled"}, "reasoning_effort": "high"}),
    ("deepseek", "deepseek-v4-pro", "max", {"thinking": {"type": "enabled"}, "reasoning_effort": "max"}),
    ("local", "qwen3.5-9b-q4km", "none", {"chat_template_kwargs": {"enable_thinking": False}}),
    *[("claude", m, lvl, {"output_config": {"effort": lvl}})
      for m in ("claude-sonnet-5-5", "claude-haiku-5-5") for lvl in ("low", "medium", "high", "xhigh", "max")],
])
def test_g3_supported_levels_map_exactly(provider, model, level, body):
    r = hl.resolve_effort(provider, model, level, policy="strict")
    assert r.body == body and r.applied == level and not r.degraded


@pytest.mark.parametrize(("provider", "model", "level", "applied", "body"), [
    ("local", "x", "low", "on", {"chat_template_kwargs": {"enable_thinking": True}}),       # 原来悄悄压成开
    ("local", "x", "high", "on", {"chat_template_kwargs": {"enable_thinking": True}}),
    ("local", "x", "max", "on", {"chat_template_kwargs": {"enable_thinking": True}}),
    ("deepseek", "deepseek-flash", "medium", "high", {"thinking": {"type": "enabled"}, "reasoning_effort": "high"}),
    ("deepseek", "deepseek-flash", "xhigh", "max", {"thinking": {"type": "enabled"}, "reasoning_effort": "max"}),
    ("claude", "claude-sonnet-5-5", "none", "provider_default", {}),                         # Sonnet 5.5 关不掉思考
    ("glm", "glm-5.3-flash", "high", "on", {}),                                              # 原来悄悄丢掉
    ("glm", "glm-5.3-flashx", "none", "on", {}),                                             # GLM 只支持开启思考
])
def test_g3_unexpressible_levels_degrade_with_log_or_raise(provider, model, level, applied, body, caplog):
    caplog.set_level(logging.WARNING, logger="quantmind.harness.effort")
    r = hl.resolve_effort(provider, model, level)
    assert (r.applied, r.body, r.degraded) == (applied, body, True) and level in r.reason
    assert any(level in m and "降级" in m for m in caplog.messages)                         # 不再静默：有日志
    with pytest.raises(hl.UnsupportedEffort, match="表达不了"):
        hl.resolve_effort(provider, model, level, policy="strict")


def test_g3_invalid_level_and_unregistered_model_always_raise():
    for bad in ("auto", "HIGH", "on", "", "1"):
        with pytest.raises(hl.UnsupportedEffort):
            hl.resolve_effort("deepseek", "deepseek-flash", bad)
    with pytest.raises(hl.UnsupportedEffort, match="没有登记 effort 映射"):
        hl.resolve_effort("claude", "claude-opus-5-5", "high")
    with pytest.raises(hl.UnsupportedEffort, match="effort_policy"):
        hl.resolve_effort("local", "x", "high", policy="whatever")


def _ds_tr(bodies, content='{"ok": 1}'):
    def tr(url, headers, body):
        bodies.append(body)
        return 200, {"choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                     "usage": {"prompt_tokens": 10, "completion_tokens": 5}, "model": "m"}
    return tr


def test_g3_local_degrade_is_logged_in_ledger_and_strict_raises(tmp_path):
    bodies = []
    llm = hl.LLM(local=True, model="q", ledger=tmp_path / "l.jsonl", transport=_ds_tr(bodies))
    llm.chat(PUBLIC, thinking="high", meta={"k": 1})
    assert bodies[0]["chat_template_kwargs"] == {"enable_thinking": True}
    row = json.loads((tmp_path / "l.jsonl").read_text().splitlines()[0])
    assert row["meta"]["k"] == 1 and row["meta"]["effort"]["degraded"] is True and row["meta"]["effort"]["applied"] == "on"
    strict = hl.LLM(local=True, model="q", transport=_ds_tr(bodies), effort_policy="strict")
    with pytest.raises(hl.UnsupportedEffort):
        strict.chat(PUBLIC, thinking="high")
    assert len(bodies) == 1                                                            # 报错时没有发送


def test_g3_deepseek_default_ledger_unchanged_when_not_degraded(tmp_path):
    bodies = []
    hl.LLM(ledger=tmp_path / "l.jsonl", transport=_ds_tr(bodies)).chat(PUBLIC, thinking="high", meta={"k": 1})
    row = json.loads((tmp_path / "l.jsonl").read_text().splitlines()[0])
    assert row["meta"] == {"k": 1} and "effort" not in row and "tool_names" not in row
    assert list(bodies[0])[-2:] == ["thinking", "reasoning_effort"]                    # 写进请求体的键顺序不变


def test_g3_external_effort_explicit_wins_thinking_mapped_and_ledger(tmp_path, monkeypatch):
    net = ClaudeNet()
    monkeypatch.setattr(httpx, "post", net)
    cfg = _cfg(tmp_path)
    g = hl.ProviderBudget(cfg, today=lambda: "2026-11-02")
    mk = lambda **kw: hl.ExternalLLM(model="claude-sonnet-5-5", provider="claude", ledger=Path(cfg["ledger_dir"]) / "c.jsonl",  # noqa: E731
                                     key_fn=lambda: "K", guard=g, max_retries=0, **kw)
    mk(effort="high").chat(PUBLIC, thinking="low", max_tokens=64)                      # 显式 effort 优先（U16 的 RC）
    mk().chat(PUBLIC + [{"role": "user", "content": "2"}], thinking="medium", max_tokens=64)   # 原来被忽略
    mk().chat(PUBLIC + [{"role": "user", "content": "3"}], thinking=None, max_tokens=64)       # 关不掉思考：服务端默认
    assert [b.get("output_config") for b in net.calls] == [{"effort": "high"}, {"effort": "medium"}, None]
    rows = [json.loads(x) for x in (Path(cfg["ledger_dir"]) / "c.jsonl").read_text().splitlines()]
    assert [r["effort"]["applied"] for r in rows] == ["high", "medium", "provider_default"]
    assert [r["effort"]["degraded"] for r in rows] == [False, False, True]
    with pytest.raises(hl.UnsupportedEffort):
        mk(effort_policy="strict").chat(PUBLIC + [{"role": "user", "content": "4"}], thinking=None, max_tokens=64)
    assert len(net.calls) == 3


def test_g3_glm_effort_no_longer_silently_dropped(tmp_path):
    seen = []

    def tr(url, headers, body):
        seen.append(body)
        return 200, {"model": "glm-5.3-flash", "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
                     "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}
    led = tmp_path / "g.jsonl"
    hl.ExternalLLM(model="glm-5.3-flash", provider="glm", effort="high", transport=tr, ledger=led).chat(PUBLIC, max_tokens=64)
    assert "output_config" not in seen[0] and "thinking" not in seen[0]                 # 请求体与原来相同
    r = json.loads(led.read_text().splitlines()[0])
    assert r["effort"] == {"requested": "high", "applied": "on", "degraded": True,
                           "reason": "glm / glm-5.3-flash 不支持 high，降级为 on（支持：on）"}
    with pytest.raises(hl.UnsupportedEffort):
        hl.ExternalLLM(model="glm-5.3-flash", provider="glm", effort="high", transport=tr, effort_policy="strict").chat(PUBLIC)


# ============================================================================ G5 错误类型与停止原因
@pytest.mark.parametrize(("status", "msg", "cls"), [
    (400, "This model's maximum context length is 131072 tokens.", hl.ContextTooLong),
    (400, "the request exceeds the available context size, try increasing it", hl.ContextTooLong),
    (400, "prompt is too long: 210000 tokens > 200000 maximum", hl.ContextTooLong),
    (413, "Request too large: input is too long", hl.ContextTooLong),
    (400, "Prompt 超长", hl.ContextTooLong),
    (500, "context deadline exceeded", hl.ProviderError),                 # 不是 400 / 413 / 422：不算超长
    (400, "invalid parameter", hl.ProviderError),
    (429, "rate limited", hl.RateLimited),
])
def test_g5_provider_error_normalized(status, msg, cls):
    e = hl.provider_error(status, msg, f"text {status}")
    assert type(e) is cls and isinstance(e, RuntimeError) and str(e) == f"text {status}" and e.status == status


def test_g5_llm_raises_typed_errors_with_same_text(tmp_path):
    def tr(status, msg):
        return lambda url, h, b: (status, {"error": {"message": msg}})
    with pytest.raises(hl.ContextTooLong) as e:
        hl.LLM(local=True, transport=tr(400, "the request exceeds the available context size"), max_retries=0).chat(PUBLIC)
    assert str(e.value) == "LLM request failed: HTTP 400 the request exceeds the available context size"
    with pytest.raises(hl.RateLimited):
        hl.LLM(transport=tr(429, "slow down"), max_retries=0).chat(PUBLIC)
    with pytest.raises(hl.ContextTooLong):
        hl.ExternalLLM(provider="claude", model="claude-sonnet-5-5", transport=tr(400, "prompt is too long: 9 > 8"),
                       max_retries=0).chat(PUBLIC)


class Out(BaseModel):
    answer: str
    abstain: bool = False


def _role(tools=(), **kw):
    return RoleSpec("R", "系统", list(tools), Out, **{"max_steps": 4, **kw})


def _seq(*replies):
    """按顺序回复的 DeepSeek 替身；回复是字符串（content）、列表（tool_calls）或异常。"""
    q = list(replies)

    def tr(url, h, body):
        r = q.pop(0)
        if isinstance(r, Exception):
            raise r
        if isinstance(r, list):
            return 200, {"choices": [{"message": {"content": "", "tool_calls": r}, "finish_reason": "tool_calls"}],
                         "usage": {}, "model": "m"}
        if isinstance(r, tuple):
            return r
        return 200, {"choices": [{"message": {"content": r}, "finish_reason": "stop"}], "usage": {}, "model": "m"}
    return tr


def test_g5_stop_reasons_are_distinct():
    assert len(set(STOP_REASONS)) == 6
    r = run_role(hl.LLM(transport=_seq('{"answer": "x"}')), _role(), "t")
    assert (r.status, r.stop_reason) == ("ok", StopReason.FINAL)
    r = run_role(hl.LLM(transport=_seq('{"answer": "", "abstain": true}')), _role(), "t")
    assert (r.status, r.stop_reason) == ("ok", StopReason.MODEL_ABSTAIN)                # 模型自己弃答
    r = run_role(hl.LLM(transport=_seq("不是 JSON", "还是不是")), _role(), "t")
    assert (r.status, r.stop_reason) == ("abstain", StopReason.INVALID_OUTPUT)          # 输出两次不合格
    tool = Tool("t", "d", {"type": "object", "properties": {}}, lambda: {"v": 1})
    calls = [[{"id": f"c{i}", "type": "function", "function": {"name": "t", "arguments": json.dumps({"i": i})}}] for i in range(4)]
    r = run_role(hl.LLM(transport=_seq(*calls)), _role([tool], max_tool_calls=99, max_same_call=99), "t")
    assert (r.status, r.stop_reason) == ("abstain", StopReason.MAX_STEPS)               # 步数用完
    r = run_role(hl.LLM(transport=_seq('{"answer": "x"}')), _role(wall_clock_s=-1), "t")
    assert (r.status, r.stop_reason) == ("budget", StopReason.WALL_CLOCK)
    r = run_role(hl.LLM(transport=_seq((400, {"error": {"message": "maximum context length is 8"}})), max_retries=0), _role(), "t")
    assert (r.status, r.stop_reason) == ("budget", StopReason.CONTEXT_OVERFLOW)


def test_g5_context_detected_by_type_not_by_word():
    """异常文字里有 "context" 但不是超长（500）：不再当作超出预算吞掉，照样抛出。"""
    with pytest.raises(hl.ProviderError, match="context"):
        run_role(hl.LLM(transport=_seq((500, {"error": {"message": "context deadline exceeded"}})), max_retries=0), _role(), "t")
    with pytest.raises(RuntimeError, match="boom context"):
        run_role(hl.LLM(transport=_seq(RuntimeError("boom context"))), _role(), "t")


# ============================================================================ G4 可观测性
def test_g4_loop_ledger_has_effort_and_tool_names_and_steps_have_timing(tmp_path):
    tool = Tool("lookup", "d", {"type": "object", "properties": {"x": {"type": "integer"}}, "required": ["x"]},
                lambda x: {"evidence_id": f"e{x}", "v": x})
    tc = [{"id": "a", "type": "function", "function": {"name": "lookup", "arguments": '{"x": 1}'}},
          {"id": "b", "type": "function", "function": {"name": "nope", "arguments": "{}"}}]
    llm = hl.LLM(ledger=tmp_path / "l.jsonl", transport=_seq(tc, '{"answer": "x"}'))
    r = run_role(llm, _role([tool], thinking="low"), "t", meta={"kind": "k"})
    rows = [json.loads(x) for x in (tmp_path / "l.jsonl").read_text().splitlines()]
    assert [x["meta"]["effort"] for x in rows] == ["low", "low"] and rows[0]["tool_names"] == ["lookup", "nope"]
    assert "tool_names" not in rows[1]
    t = r.steps[0]["tool_calls"]
    assert [x["is_error"] for x in t] == [False, True] and all(x["elapsed_s"] >= 0 for x in t)
    r2 = run_role(hl.LLM(ledger=tmp_path / "m.jsonl", transport=_seq('{"answer": "x"}')), _role(thinking=None), "t")
    assert json.loads((tmp_path / "m.jsonl").read_text())["meta"]["effort"] == "none" and r2.status == "ok"


def test_g4_review_bucket_and_cost_split(monkeypatch, tmp_path):
    from quantmind.line_a.harness import slices
    metas = []

    def fake_run_role(llm, spec, task, *, meta=None, evidence=None):
        metas.append(meta)
        from quantmind.line_a.harness.loop import RunRecord
        return RunRecord(spec.name, "ok", None, cost_rmb=0.5 if spec.name == "A6" else 0.25)
    monkeypatch.setattr(slices, "run_role", fake_run_role)
    monkeypatch.setattr(slices, "verify", lambda out, ev: [])

    class DT:
        def __init__(self, *a, **k):
            self.as_of = "20240101"
            self.side_evidence = {}
    monkeypatch.setattr(slices, "ResearchTools", DT)
    monkeypatch.setattr(slices, "role_spec", lambda role, dt, t, **k: RoleSpec(role, "s", [], Out))
    case = slices.run_case(hl.LLM(), tmp_path, "20240101", "600000.SH", ["A2", "A3"])
    assert case["cost_rmb"] == pytest.approx(1.0) and case["cost_rmb_review"] == pytest.approx(0.5)
    assert case["cost_rmb_upstream"] == pytest.approx(0.5)
    assert [m.get("bucket") for m in metas] == [None, None, "review"]


def test_g4_assistant_ask_log_has_removal_distribution(tmp_path, make_ref, assistant_sources, scripted):
    from quantmind.v2.assistant import engine as en
    tr = scripted([{"content": json.dumps({"as_of": "2026-10-23", "answer": "营业收入是 123.45 亿元。没有其他数据。",
                                           "claims": []}, ensure_ascii=False)}])
    deps = en.AskDeps(cfg=en.load_cfg(), ref=make_ref(), sources_fn=assistant_sources, transport=tr, base_dir=tmp_path)
    res = en.ask("浦发银行最近一期利润怎么样？", deps)
    log = json.loads((tmp_path / "asks.jsonl").read_text().splitlines()[-1])
    assert log["removed_by_status"] == {"unsourced_number": 1} and log["stop_reason"] == "final" == res["stop_reason"]
    assert log["steps"] == 1 and log["effort"] == "none" and log["n_tool_errors"] == 0 and log["tool_contract"] is False


# ============================================================================ G6 工具契约（开关打开时）
def _contract_tool(fn=None):
    return Tool("financials", "财报", {"type": "object", "properties": {
        "ticker": {"type": "string"}, "periods": {"type": "integer", "minimum": 1, "maximum": 8},
        "kind": {"type": "string", "enum": ["income", "balance"]}}, "required": ["ticker", "kind"]},
        fn or (lambda ticker, kind, periods=4: {"evidence_id": f"e:{ticker}", "periods": periods}))


def _contract_run(calls, tool=None, **kw):
    sent = []

    def tr(url, h, body):
        sent.append(body)
        r = calls.pop(0)
        if r is None:
            return 200, {"choices": [{"message": {"content": '{"answer": "x"}'}, "finish_reason": "stop"}], "usage": {}, "model": "m"}
        return 200, {"choices": [{"message": {"content": "", "tool_calls": r}, "finish_reason": "tool_calls"}], "usage": {}, "model": "m"}
    rec = run_role(hl.LLM(transport=tr), _role([tool or _contract_tool()], tool_contract=True, max_steps=5, **kw), "t")
    tool_msgs = [m for m in sent[-1]["messages"] if m["role"] == "tool"]
    return rec, [json.loads(m["content"].split("：", 1)[1]) for m in tool_msgs]


def _tc(i, name, args):
    return {"id": f"c{i}", "type": "function", "function": {"name": name, "arguments": args}}


def test_g6_invalid_arguments_get_actionable_envelope():
    rec, outs = _contract_run([[_tc(1, "financials", '{"ticker": "600000.SH", "periods": 0}'),
                               _tc(2, "financials", '{"ticker": "600000.SH", "kind": "income", "periods": "4"}')], None])
    e1, e2 = outs[0], outs[1]
    assert e1["is_error"] is True and e1["error"]["code"] == "invalid_arguments"
    assert "kind" in e1["error"]["message"] and "periods" in e1["error"]["message"]          # 缺必填 + 越界都列出
    assert e1["error"]["example_call"] == {"name": "financials", "arguments": {"ticker": "<ticker>", "kind": "income"}}
    assert e1["error"]["parameters_schema"]["required"] == ["ticker", "kind"]
    assert e2["error"]["code"] == "invalid_arguments" and "integer" in e2["error"]["message"]  # 类型错（原来要等 Python 抛异常）
    assert [t["is_error"] for t in rec.steps[0]["tool_calls"]] == [True, True] and rec.status == "ok"


def test_g6_success_unknown_json_refusal_and_duplicate():
    tool = _contract_tool(lambda ticker, kind, periods=4: {"error": "600001.SH 不在本次提问允许的股票里"}
                          if ticker != "600000.SH" else {"evidence_id": "e1", "v": 1})
    rec, outs = _contract_run([[_tc(1, "financials", '{"ticker": "600000.SH", "kind": "income"}'),
                               _tc(2, "nope", "{}"), _tc(3, "financials", "{bad"),
                               _tc(4, "financials", '{"ticker": "600001.SH", "kind": "income"}')], None], tool=tool)
    ok, unknown, badjson, refused = outs
    assert ok == {"is_error": False, "evidence_id": "e1", "v": 1} and "e1" in rec.evidence
    assert unknown["error"]["code"] == "unknown_tool" and unknown["error"]["available_tools"] == ["financials"]
    assert badjson["error"]["code"] == "invalid_json" and badjson["error"]["example_call"]["name"] == "financials"
    assert refused == {"is_error": True, "error": {"code": "tool_refused", "message": "600001.SH 不在本次提问允许的股票里"}}


def test_g6_timeout_and_wall_clock_before_tool():
    def slow(ticker, kind, periods=4):
        time.sleep(2)
        return {"v": 1}
    t0 = time.time()
    rec, outs = _contract_run([[_tc(1, "financials", '{"ticker": "A", "kind": "income"}')], None],
                              tool=_contract_tool(slow), tool_timeout_s=0.2)
    assert outs[0]["error"]["code"] == "timeout" and time.time() - t0 < 1.5 and rec.status == "ok"
    assert rec.steps[0]["tool_calls"][0]["is_error"] is True


def test_g6_wall_clock_checked_before_each_tool(monkeypatch):
    """契约模式：墙钟在每次工具调用之前也检查（一步里的第二个工具已超时就不执行）。"""
    from quantmind.line_a.harness import loop as lp
    clock = {"t": 1000.0}
    monkeypatch.setattr(lp.time, "time", lambda: clock["t"])
    ran = []

    def fn(ticker, kind, periods=4):
        ran.append(ticker)
        clock["t"] += 100                                    # 第一个工具用了 100 秒
        return {"v": 1}
    rec, outs = _contract_run([[_tc(1, "financials", '{"ticker": "A", "kind": "income"}'),
                               _tc(2, "financials", '{"ticker": "B", "kind": "income"}')], None],
                              tool=_contract_tool(fn), wall_clock_s=50, tool_timeout_s=5)
    assert ran == ["A"] and outs[1]["error"]["code"] == "wall_clock"


def test_g6_example_args():
    assert example_args({"properties": {"a": {"type": "integer", "minimum": 3}, "b": {"type": "string", "enum": ["x", "y"]},
                                        "c": {"type": "boolean"}, "d": {"type": "string"}}, "required": ["a", "b", "c", "d"]}) \
        == {"a": 3, "b": "x", "c": False, "d": "<d>"}


class FakeAnnDT:
    def list_announcements(self, t, lookback_days=180, limit=120, min_importance="routine", event_types=None):
        rows = [{"evidence_id": f"cninfo:ann:{i}", "title": f"公告{i}"} for i in range(95)]
        return {"ticker": t, "announcements": rows[:limit], "total": 95, "truncated": 95 > limit, "note": "x"}


def test_g6_announcements_offset_paging():
    from quantmind.v2.assistant.tools import announcements_page
    p1 = announcements_page(FakeAnnDT(), "600000.SH")
    assert len(p1["announcements"]) == 40 and p1["next_offset"] == 40 and p1["truncated"]
    p3 = announcements_page(FakeAnnDT(), "600000.SH", offset=80)
    assert [a["evidence_id"] for a in p3["announcements"]] == [f"cninfo:ann:{i}" for i in range(80, 95)]
    assert p3["next_offset"] is None and not p3["truncated"] and "最后一页" in p3["note"]


def test_g6_assistant_tools_unchanged_when_contract_off(assistant_sources):
    from quantmind.v2.assistant.tools import build_tools
    off = {t.name: t.spec() for t in build_tools(assistant_sources("2026-10-23"), ["600000.SH"])}
    on = {t.name: t.spec() for t in build_tools(assistant_sources("2026-10-23"), ["600000.SH"], contract=True)}
    assert "offset" not in json.dumps(off["announcements"]) and "offset" in on["announcements"]["function"]["parameters"]["properties"]
    assert {k: v for k, v in off.items() if k != "announcements"} == {k: v for k, v in on.items() if k != "announcements"}


# ============================================================================ G8 并发
def test_g8_cache_tmp_names_unique_under_concurrency(tmp_path):
    def tr(url, h, body):
        time.sleep(0.05)
        return 200, {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}], "usage": {}, "model": "m"}
    errs = []

    def go():
        try:
            hl.LLM(cache_dir=tmp_path / "c", transport=tr).chat(PUBLIC, thinking="high")
        except Exception as e:  # noqa: BLE001
            errs.append(e)
    ts = [threading.Thread(target=go) for _ in range(20)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    files = list((tmp_path / "c").iterdir())
    assert errs == [] and len(files) == 1 and files[0].suffix == ".json"
    json.loads(files[0].read_text())                                                   # 没有写坏


def test_g8_spent_on_tolerates_only_trailing_partial_line(tmp_path):
    from quantmind.v2.assistant import engine as en
    led = tmp_path / "ledger"
    led.mkdir()
    (led / "2026-11-02.jsonl").write_text('{"cost_rmb": 0.1}\n{"cost_rmb": 0.2}\n{"cost_rm', encoding="utf-8")
    assert en.spent_on("2026-11-02", tmp_path) == (pytest.approx(0.3), 2)
    (led / "2026-11-02.jsonl").write_text('{"cost_rmb": 0.1}\n{broken}\n{"cost_rmb": 0.2}\n', encoding="utf-8")
    with pytest.raises(ValueError):
        en.spent_on("2026-11-02", tmp_path)


def test_g8_assistant_daily_budget_reserved_under_lock(tmp_path, make_ref, assistant_sources, scripted, monkeypatch):
    """当日剩余只够一次提问的占额：5 个并发提问最多放行 1 个；结束后占额全部释放。"""
    from quantmind.v2.assistant import engine as en
    cfg = en.load_cfg()
    w = en.worst_call_rmb(cfg)
    cfg["budget"]["daily_rmb"] = float(cfg["budget"]["per_request_rmb"]) + w + 0.5 * w    # 一次占额之后剩余不够再预留一次最坏调用
    reply = {"content": json.dumps({"as_of": "2026-10-23", "answer": "数据里没有。", "claims": []}, ensure_ascii=False)}
    barrier, out = threading.Barrier(5), []

    class Slow:
        def __init__(self):
            self.inner = scripted([reply])

        def __call__(self, url, h, body):
            time.sleep(0.3)
            return self.inner(url, h, body)

    def go():
        deps = en.AskDeps(cfg=cfg, ref=make_ref(), sources_fn=assistant_sources, transport=Slow(), base_dir=tmp_path)
        barrier.wait()
        try:
            en.ask("浦发银行最近一期利润怎么样？", deps)
            out.append("ok")
        except en.AskRefusedError as e:
            out.append(e.code)
    ts = [threading.Thread(target=go) for _ in range(5)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    assert sorted(out, key=str) == sorted(["ok", 429, 429, 429, 429], key=str), out
    day = en.bj_today()
    assert en.reserved_on(day, tmp_path) == 0.0
    rows = [json.loads(x) for x in (tmp_path / "ledger" / f"{day}.reserve").read_text().splitlines()]
    assert [r["kind"] for r in rows] == ["reserve", "release"]
