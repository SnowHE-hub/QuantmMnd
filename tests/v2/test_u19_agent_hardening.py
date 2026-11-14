"""U19：agent 工程加固——G0 独立 Claude 预算桶、G3 effort 映射表、G4 可观测性、G5 停止原因与错误类型、G6 工具契约、G8 并发。
全部离线：替身 transport / httpx.post，socket.connect 禁用，假密钥，临时账本。"""
from __future__ import annotations

import errno
import hashlib
import importlib.util
import json
import logging
import math
import os
import socket
import threading
import time
from pathlib import Path

import httpx
import pytest
from llm_budget_testcfg import llm_test_cfg, pin_test_windows, shipped_cfg
from pydantic import BaseModel

from quantmind.line_a.harness import llm as hl
from quantmind.line_a.harness.loop import (
    DATA_NOTICE,
    STOP_REASONS,
    RoleSpec,
    StopReason,
    Tool,
    example_args,
    run_role,
)

# 账本行的 utc 由 llm.py 读时钟写；这里所有测试都用固定时钟（conftest 的 llm_clock），结果不随运行日期变
pytestmark = pytest.mark.usefixtures("llm_clock")

ROOT = Path(__file__).resolve().parents[2]
PUBLIC = [{"role": "system", "content": "你是 A 股投研助手。"}, {"role": "user", "content": "贵州茅台 2025 年报营收是多少？"}]


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def refuse(*a, **k):
        raise OSError("测试里禁止真实联网")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


def _tmp_ledgers(cfg: dict, tmp_path) -> dict:
    cfg["ledger_dir"] = str(tmp_path / "u16_ledger")
    cfg["claude_agent_eval"]["ledger_dir"] = str(tmp_path / "agent_ledger")
    return cfg


# ============================================================================ G0 独立预算桶
def _cfg(tmp_path) -> dict:
    """仓库 yaml 的价格与上限 + 测试自己的 Claude 窗口（yaml 续期不影响用它的测试）。"""
    return _tmp_ledgers(llm_test_cfg(), tmp_path)


def _shipped_cfg(tmp_path) -> dict:
    """仓库 yaml 原样（含窗口），只换账本目录。只给"续期钉子"用。"""
    return _tmp_ledgers(shipped_cfg(), tmp_path)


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
    # 续期钉子：llm_budget.yaml 的窗口续期时，这里要一起改（两个窗口的起止日）
    cfg = shipped_cfg()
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


def test_g0_agent_bucket_spend_counts_by_row_utc_date(tmp_path, monkeypatch, llm_clock):
    """新桶的窗口到 2026-11-30：账本行的 utc（llm.py 的时钟）在 11-30 当天算已用，12-01 起不算。
    真实 UTC 2026-12-01 起 test_g0_buckets_are_separate_ledgers 等读新桶已用的测试失败，就是这个原因。"""
    net = ClaudeNet()
    monkeypatch.setattr(httpx, "post", net)
    one = (1000 * 2 + 200 * 10) / 1e6
    agent = hl.ProviderBudget(_cfg(tmp_path), bucket="claude_agent_eval", today=lambda: "2026-11-02")
    for n, (iso, want) in enumerate((("2026-11-02T04:00:00+00:00", one), ("2026-11-30T23:30:00+00:00", 2 * one),
                                     ("2026-12-01T00:30:00+00:00", 2 * one)), 1):
        if n > 1:
            llm_clock(iso)
        _agent_llm(tmp_path, agent).chat(PUBLIC + [{"role": "user", "content": f"第{n}次"}], max_tokens=256)
        row = json.loads((tmp_path / "agent_ledger" / "e.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        assert len(net.calls) == n and row["utc"] == iso and agent.claude_spent() == pytest.approx(want)


def test_g0_agent_cap_20_and_window_30(tmp_path, monkeypatch):
    # 续期钉子：llm_budget.yaml 的窗口续期时，这里要一起改（窗口内的 2026-11-02、窗口后的 2026-12-01、账本行的日期）
    net = ClaudeNet()
    monkeypatch.setattr(httpx, "post", net)
    cfg = _shipped_cfg(tmp_path)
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


# ============================================================================ Judge P6.5-U19 rework
# ---------------------------------------------------------------------------- B1 / B4：契约关闭时发给模型的内容（字面值）
def _tool_replies(replies, tool, **kw):
    """跑一遍工具循环，返回 (RunRecord, 最后一次请求里全部 role=tool 消息的内容)。"""
    sent = []
    inner = _seq(*replies)

    def tr(url, h, body):
        sent.append(json.loads(json.dumps(body)))
        return inner(url, h, body)
    rec = run_role(hl.LLM(transport=tr), _role([tool], **{"max_steps": 8, **kw}), "t")
    return rec, [m["content"] for m in sent[-1]["messages"] if m["role"] == "tool"]


def _raising_tool(exc):
    def fn():
        raise exc
    return Tool("t", "d", {"type": "object", "properties": {}}, fn)


class _DbTimeout(TimeoutError):
    pass


TIMEOUTS = [(TimeoutError("db read timed out"), '{"error":"TimeoutError: db read timed out"}'),
            (socket.timeout("timed out"), '{"error":"TimeoutError: timed out"}'),
            (OSError(errno.ETIMEDOUT, "conn timed out"), '{"error":"TimeoutError: [Errno %d] conn timed out"}' % errno.ETIMEDOUT),
            (TimeoutError("t" * 400), '{"error":"TimeoutError: %s"}' % ("t" * 300)),
            (_DbTimeout("x"), '{"error":"_DbTimeout: x"}')]               # 子类写自己的类型名，和其他异常一样


@pytest.mark.parametrize(("exc", "expected"), TIMEOUTS)
def test_b1_timeout_exceptions_contract_off_same_bytes_as_before_u19(exc, expected):
    """内建 TimeoutError 及其别名 / 子类：契约关闭时回填 {"error": "类型: 文字"}，和 a94de23 逐字节相同（金标准见下）。"""
    rec, msgs = _tool_replies([[_tc(1, "t", "{}")], '{"answer": "x"}'], _raising_tool(exc))
    assert msgs == [DATA_NOTICE + expected]
    assert rec.status == "ok" and rec.steps[0]["tool_calls"][0]["is_error"] is True


@pytest.mark.parametrize(("exc", "_expected"), TIMEOUTS[:3])
def test_b1_timeout_exceptions_contract_on_still_get_envelope(exc, _expected):
    rec, msgs = _tool_replies([[_tc(1, "t", "{}")], '{"answer": "x"}'], _raising_tool(exc), tool_contract=True)
    out = json.loads(msgs[0].split("：", 1)[1])
    assert out["is_error"] is True and out["error"]["code"] == "timeout" and "请缩小参数范围" in out["error"]["message"]
    assert rec.steps[0]["tool_calls"][0]["is_error"] is True


def test_b4_contract_off_error_texts_are_pinned_literally():
    """M081–M085：五种报错和正常结果的字面值（RoleSpec 默认关闭契约）。"""
    def fn(ticker):
        if ticker == "BOOM":
            raise ValueError("boom " + "x" * 400)
        return {"v": 1}
    tool = Tool("t", "d", {"type": "object", "properties": {"ticker": {"type": "string"}}, "required": ["ticker"]}, fn)
    rec, msgs = _tool_replies([[_tc(1, "nope", "{}"), _tc(2, "t", "{bad"), _tc(3, "t", '{"ticker": "A"}')],
                               [_tc(4, "t", '{"ticker": "A"}')],
                               [_tc(5, "t", '{"ticker": "BOOM"}')],
                               [_tc(6, "t", '{"ticker": "C"}')],
                               '{"answer": "x"}'], tool, max_tool_calls=2, max_same_call=1)
    assert [m[len(DATA_NOTICE):] for m in msgs] == [
        """{"error":"tool 'nope' is not available to role R"}""",
        '{"error":"arguments are not valid JSON"}',
        '{"v":1}',                                                # 成功结果不加 is_error
        '{"error":"identical call repeated; use the earlier result"}',
        '{"error":"ValueError: boom %s"}' % ("x" * 295),          # 异常文字截到 300 字符
        '{"error":"tool budget exhausted"}']
    assert [t["is_error"] for s in rec.steps[:-1] for t in s["tool_calls"]] == [True, True, False, True, True, True]


def test_b4_role_spec_contract_default_off():
    """M070：不写就是关。"""
    assert RoleSpec("R", "s", [], Out).tool_contract is False


# ---------------------------------------------------------------------------- B4：请求字节金标准（来自 U19 之前的 a94de23，见 fixtures/u19_golden）
GOLDEN_DIR = ROOT / "tests/v2/fixtures/u19_golden"


def test_b4_golden_comes_from_pre_u19_commit():
    """金标准不能用当前代码生成：记录的 commit 和文件哈希是 a94de23 的（生成脚本核对加载到的代码），场景驱动没有在生成之后改过。"""
    meta = json.loads((GOLDEN_DIR / "a94de23.json").read_text(encoding="utf-8"))["meta"]
    assert meta["source_commit"] == "a94de2313ec55daeae02eada2569f22c25f3323f"
    assert meta["llm_py_sha256"].startswith("cf98736fb24cc0aa") and meta["loop_py_sha256"].startswith("2c1aee8f4f5306cc")
    assert meta["scenarios_sha256"] == hashlib.sha256((GOLDEN_DIR / "scenarios.py").read_bytes()).hexdigest()
    gen = (GOLDEN_DIR / "gen_a94de23.py").read_text(encoding="utf-8")
    assert meta["llm_py_sha256"] in gen and meta["loop_py_sha256"] in gen


def test_b4_golden_request_bytes_identical_to_a94de23(tmp_path, monkeypatch, make_ref, assistant_sources, scripted):
    """DeepSeek / 本机请求体、报错文字与重试次数、契约关闭的工具回填、U16 RC / RG / RGX 请求体与缓存文件、助手一次提问。
    不一致就说明发给模型的内容变了：这是硬标准，不要重新生成金标准来让它通过。"""
    gold = json.loads((GOLDEN_DIR / "a94de23.json").read_text(encoding="utf-8"))["outputs"]
    spec = importlib.util.spec_from_file_location("u19_golden_scenarios", GOLDEN_DIR / "scenarios.py")
    sc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sc)
    sc_cfg = sc._cfg                     # 场景文件的哈希记在金标准里，不能改它：在这里把它读到的窗口换成测试窗口
    monkeypatch.setattr(sc, "_cfg", lambda root, tmp: pin_test_windows(sc_cfg(root, tmp)))
    got = sc.run_all(ROOT, tmp_path, monkeypatch, make_ref, assistant_sources, scripted)
    assert sorted(got) == sorted(gold)
    assert {"u16/RC.body", "u16/RG.body", "u16/RGX.body", "loop/timeouterror.req1", "loop/sockettimeout.req1", "loop/etimedout.req1",
            "window/RC.hit", "assistant/req1"} <= set(gold)
    diff = [k for k in sorted(gold) if got[k] != gold[k]]
    assert not diff, f"{len(diff)} 项与 a94de23 不同：{diff[:10]}\n第一项 旧：{gold[diff[0]][:500]}\n第一项 新：{got[diff[0]][:500]}"


# ---------------------------------------------------------------------------- B2：缓存命中不查窗口 / 资源包，未命中照样 fail-closed
_WINDOW_CASES = [("claude", "claude", "claude-sonnet-5-5", "2026-11-05", "2026-11-15", "窗口"),
                 ("claude_agent_eval", "claude", "claude-sonnet-5-5", "2026-11-05", "2026-12-01", "窗口"),
                 ("claude", "glm", "glm-5.3-flash", "2026-11-05", "2026-11-30", "到期"),
                 ("claude", "glm", "glm-5.3-flashx", "2026-11-05", "2026-11-30", "到期")]


class AnyNet:
    def __init__(self, provider):
        self.provider, self.calls = provider, []

    def __call__(self, url, json=None, timeout=None, headers=None, **kw):
        self.calls.append(json)
        data = ({"model": "claude-sonnet-5-5", "stop_reason": "end_turn", "content": [{"type": "text", "text": "{}"}],
                 "usage": {"input_tokens": 1000, "output_tokens": 200}} if self.provider == "claude" else
                {"model": "glm", "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
                 "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}})
        return type("R", (), {"status_code": 200, "json": lambda s: data, "text": ""})()


def _windowed(tmp_path, monkeypatch, bucket, provider, model, day):
    net = AnyNet(provider)
    monkeypatch.setattr(httpx, "post", net)
    keys = []

    def key():
        keys.append(1)
        return "FAKE-KEY"
    g = hl.ProviderBudget(_cfg(tmp_path), bucket=bucket, today=lambda: day["v"], today_bj=lambda: day["v"])
    llm = hl.ExternalLLM(model=model, provider=provider, ledger=g.ledger_dir / "e.jsonl", cache_dir=tmp_path / "cache", key_fn=key, guard=g, max_retries=0)
    return net, keys, g, llm


def _used(g, provider, model):
    return g.claude_spent() if provider == "claude" else g.glm_used(model)


@pytest.mark.parametrize(("bucket", "provider", "model", "inside", "outside", "pat"), _WINDOW_CASES)
def test_b2_cache_hit_outside_window_replays_without_spend(tmp_path, monkeypatch, bucket, provider, model, inside, outside, pat):
    day = {"v": inside}
    net, keys, g, llm = _windowed(tmp_path, monkeypatch, bucket, provider, model, day)
    r1 = llm.chat(PUBLIC, max_tokens=64, meta={"n": 1})
    assert len(net.calls) == 1 and len(keys) == 1 and not r1.cached
    used = _used(g, provider, model)
    assert used > 0
    res_file = g.ledger_dir / hl.RESERVATIONS_NAME
    res_before = res_file.read_bytes()
    day["v"] = outside
    r2 = llm.chat(PUBLIC, max_tokens=64, meta={"n": 2})              # 窗口 / 资源包已过，但命中缓存：可以回放
    assert r2.cached and r2.content == r1.content and r2.request_hash == r1.request_hash
    assert len(net.calls) == 1 and len(keys) == 1                    # 没有发送，也没有读密钥
    assert res_file.read_bytes() == res_before                       # 没有占额
    row = json.loads((g.ledger_dir / "e.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert row["cached"] is True and row["cost_usd"] == 0.0 and row["tokens"] == 0 and row["pre_check"] is None
    day["v"] = inside
    assert _used(g, provider, model) == pytest.approx(used)          # 回放之后，窗口内读数不变


@pytest.mark.parametrize(("bucket", "provider", "model", "inside", "outside", "pat"), _WINDOW_CASES)
def test_b2_cache_miss_outside_window_refused_with_zero_sends(tmp_path, monkeypatch, bucket, provider, model, inside, outside, pat):
    day = {"v": inside}
    net, keys, g, llm = _windowed(tmp_path, monkeypatch, bucket, provider, model, day)
    llm.chat(PUBLIC, max_tokens=64)
    res_file = g.ledger_dir / hl.RESERVATIONS_NAME
    res_before, ledger_before = res_file.read_bytes(), (g.ledger_dir / "e.jsonl").read_bytes()
    day["v"] = outside
    with pytest.raises(hl.BudgetExceededError, match=pat):
        llm.chat(PUBLIC + [{"role": "user", "content": "没有缓存的新问题"}], max_tokens=64)
    assert len(net.calls) == 1 and len(keys) == 1                    # 0 次新发送，没有读密钥
    assert res_file.read_bytes() == res_before and (g.ledger_dir / "e.jsonl").read_bytes() == ledger_before


def test_b2_miss_refusal_without_any_cache_dir_and_before_effort_error(tmp_path, monkeypatch):
    """没有缓存目录时等于永远未命中；窗口 / 价格表的拒绝仍先于档位报错（strict 或未登记型号算不出请求体）。"""
    day = {"v": "2026-12-01"}
    net, keys, g, llm = _windowed(tmp_path, monkeypatch, "claude", "claude", "claude-sonnet-5-5", day)
    llm.cache_dir = None
    with pytest.raises(hl.BudgetExceededError, match="窗口"):
        llm.chat(PUBLIC, max_tokens=64)
    llm.effort_policy = "strict"
    with pytest.raises(hl.BudgetExceededError, match="窗口"):
        llm.chat(PUBLIC, thinking=None, max_tokens=64)                # strict 下表达不了服务端默认：先报窗口
    day["v"] = "2026-11-05"
    with pytest.raises(hl.UnsupportedEffort):                         # 窗口内才轮到档位报错
        llm.chat(PUBLIC, thinking=None, max_tokens=64)
    llm.effort_policy, llm.model = "degrade", "claude-opus-5-5"
    with pytest.raises(hl.BudgetExceededError, match="价格表"):
        llm.chat(PUBLIC, max_tokens=64)
    assert net.calls == [] and keys == [] and not g.ledger_dir.exists()


def test_b2_new_bucket_glm_still_refused_on_miss(tmp_path, monkeypatch):
    day = {"v": "2026-11-05"}
    net, keys, g, llm = _windowed(tmp_path, monkeypatch, "claude_agent_eval", "glm", "glm-5.3-flash", day)
    with pytest.raises(hl.BudgetExceededError, match="只用于 Claude"):
        llm.chat(PUBLIC, max_tokens=64)
    assert net.calls == [] and keys == [] and not g.ledger_dir.exists()


# ---------------------------------------------------------------------------- B3：T-054 变更记录 (g) 与文档第 7 节那张表
@pytest.mark.parametrize(("provider", "model", "status", "msg", "expected"), [
    ("claude", "claude-sonnet-5-5", 400, "prompt is too long: 1200000 tokens > 1000000 maximum", "budget"),
    ("glm", "glm-5.3-flash", 400, "Prompt 超长", "budget"),
    ("glm", "glm-5.3-flashx", 400, "输入超过最大长度", "budget"),
    ("claude", "claude-sonnet-5-5", 500, "context deadline exceeded", hl.ProviderError),
    ("claude", "claude-sonnet-5-5", 400, "bad request", hl.ProviderError),
    ("glm", "glm-5.3-flash", 429, "rate limited", hl.RateLimited),
])
def test_b3_u16_classification_table(provider, model, status, msg, expected):
    def tr(url, h, body):
        return status, {"error": {"message": msg}}
    llm = hl.ExternalLLM(provider=provider, model=model, transport=tr, max_retries=0)
    if expected == "budget":
        rec = run_role(llm, _role(), "t")
        assert (rec.status, rec.stop_reason) == ("budget", StopReason.CONTEXT_OVERFLOW)
    else:
        with pytest.raises(hl.ProviderError) as e:
            run_role(llm, _role(), "t")
        assert type(e.value) is expected


# ---------------------------------------------------------------------------- B4：G4 真实值、G5 超长判断
def test_b4_elapsed_s_is_measured(monkeypatch):
    """M044：elapsed_s 是真实耗时，不是占位的 0。用注入的时钟：真实时钟可能被校时往回调，不能依赖墙钟。"""
    from quantmind.line_a.harness import loop as lp
    clock = {"t": 1000.0}
    monkeypatch.setattr(lp.time, "time", lambda: clock["t"])

    def slow():
        clock["t"] += 2.5
        return {"v": 1}
    rec, _ = _tool_replies([[_tc(1, "t", "{}")], '{"answer": "x"}'], Tool("t", "d", {"type": "object", "properties": {}}, slow))
    assert rec.steps[0]["tool_calls"][0]["elapsed_s"] == 2.5


@pytest.mark.parametrize(("status", "msg", "cls"), [
    (500, "This model's maximum context length is 65536 tokens", hl.ProviderError),
    (502, "prompt is too long", hl.ProviderError),
    (503, "上下文超长", hl.ProviderError),
    (429, "maximum context length", hl.RateLimited),
])
def test_b4_context_wording_on_non_client_status_is_not_context_too_long(status, msg, cls):
    """M051：超长文案只有配 400 / 413 / 422 才算超长；500 带超长文案不算，照常抛出。"""
    assert type(hl.provider_error(status, msg, "text")) is cls
    llm = hl.LLM(transport=_seq((status, {"error": {"message": msg}})), max_retries=0)
    with pytest.raises(cls):
        run_role(llm, _role(), "t")


# ---------------------------------------------------------------------------- B4：G0 读别的桶拿锁、同目录检查 resolve
def test_b4_reading_other_bucket_takes_its_lock(tmp_path):
    """M011：别的桶的锁被占着时，读合计要等（不会读到正在写的半行）。"""
    cfg = _cfg(tmp_path)
    g = hl.ProviderBudget(cfg, bucket="claude_agent_eval", today=lambda: "2026-11-02")
    other = Path(cfg["ledger_dir"])
    other.mkdir()
    (other / "old.jsonl").write_text(_row(5.0), encoding="utf-8")
    done, result = threading.Event(), []

    def read():
        result.append(g.global_other_spent())
        done.set()
    with hl._budget_lock(other):
        t = threading.Thread(target=read)
        t.start()
        assert not done.wait(0.3)                        # 锁还在别人手里：读不到结果
    t.join(10)
    assert done.is_set() and result[0][0] == pytest.approx(5.0)


@pytest.mark.parametrize("variant", ["symlink", "dotdot", "symlink_parent"])
def test_b4_same_ledger_dir_refused_after_resolve(tmp_path, variant):
    """M006：换个写法（符号链接、..）指向默认桶的账本目录，同样拒绝。"""
    cfg = _cfg(tmp_path)
    real = Path(cfg["ledger_dir"])
    real.mkdir()
    if variant == "symlink":
        link = tmp_path / "link_to_u16"
        os.symlink(real, link)
    elif variant == "dotdot":
        link = tmp_path / "x" / ".." / real.name
        (tmp_path / "x").mkdir()
    else:
        os.symlink(tmp_path, tmp_path / "up")
        link = tmp_path / "up" / real.name
    with pytest.raises(hl.BudgetExceededError, match="不能与默认桶相同"):
        hl.ProviderBudget(cfg, ledger_dir=link, bucket="claude_agent_eval")
    bad = _cfg(tmp_path)
    bad["claude_agent_eval"]["ledger_dir"] = str(link)                # 配置里这样写也一样
    with pytest.raises(hl.BudgetExceededError, match="不能与默认桶相同"):
        hl.ProviderBudget(bad, bucket="claude_agent_eval")


# ---------------------------------------------------------------------------- B4：助手（开关接线、n_tool_errors、占额）
def _ask_final():
    return {"content": json.dumps({"as_of": "2026-10-23", "answer": "数据里没有。", "claims": []}, ensure_ascii=False)}


def _ask(tmp_path, make_ref, assistant_sources, cfg, tr):
    from quantmind.v2.assistant import engine as en
    en.ask("浦发银行最近一期利润怎么样？", en.AskDeps(cfg=cfg, ref=make_ref(), sources_fn=assistant_sources, transport=tr, base_dir=tmp_path))
    return json.loads((tmp_path / "asks.jsonl").read_text(encoding="utf-8").splitlines()[-1])


def test_b4_assistant_contract_on_reaches_role_and_tools(tmp_path, make_ref, assistant_sources, scripted, make_tool_call):
    """M073（engine → RoleSpec）、M074（engine → build_tools）、M050（n_tool_errors 真实值）。"""
    from quantmind.v2.assistant import engine as en
    cfg = en.load_cfg()
    cfg["tool_contract"] = True
    tr = scripted([{"tool_calls": [make_tool_call("financials", i=1)]}, _ask_final()])     # 缺必填的 ticker
    log = _ask(tmp_path, make_ref, assistant_sources, cfg, tr)
    specs = {t["function"]["name"]: t["function"] for t in tr.bodies[0]["tools"]}
    assert "offset" in specs["announcements"]["parameters"]["properties"]                  # build_tools 拿到了开关
    out = json.loads([m for m in tr.bodies[1]["messages"] if m["role"] == "tool"][0]["content"].split("：", 1)[1])
    assert out["is_error"] is True and out["error"]["code"] == "invalid_arguments"         # RoleSpec 拿到了开关
    assert log["tool_contract"] is True and log["n_tool_errors"] == 1


def test_b4_assistant_contract_default_off_and_counts_errors(tmp_path, make_ref, assistant_sources, scripted, make_tool_call):
    from quantmind.v2.assistant import engine as en
    cfg = en.load_cfg()
    assert "tool_contract" not in cfg
    tr = scripted([{"tool_calls": [make_tool_call("nope", i=1), make_tool_call("financials", i=2, ticker="600000.SH")]}, _ask_final()])
    log = _ask(tmp_path, make_ref, assistant_sources, cfg, tr)
    specs = {t["function"]["name"]: t["function"] for t in tr.bodies[0]["tools"]}
    assert "offset" not in specs["announcements"]["parameters"]["properties"]
    contents = [m["content"][len(DATA_NOTICE):] for m in tr.bodies[1]["messages"] if m["role"] == "tool"]
    assert contents[0] == """{"error":"tool 'nope' is not available to role assistant"}""" and '"is_error"' not in contents[1]
    assert log["tool_contract"] is False and log["n_tool_errors"] == 1


def test_b4_ask_failure_releases_reservation(tmp_path, make_ref, assistant_sources, scripted):
    """M092：提问中途抛异常，占额也要释放，不能一直占到当天结束。"""
    from quantmind.v2.assistant import engine as en
    cfg = en.load_cfg()
    tr = scripted([RuntimeError("服务端炸了")])
    with pytest.raises(RuntimeError, match="服务端炸了"):
        en.ask("浦发银行最近一期利润怎么样？", en.AskDeps(cfg=cfg, ref=make_ref(), sources_fn=assistant_sources, transport=tr, base_dir=tmp_path))
    day = en.bj_today()
    assert en.reserved_on(day, tmp_path) == 0.0
    rows = [json.loads(x) for x in (tmp_path / "ledger" / f"{day}.reserve").read_text(encoding="utf-8").splitlines()]
    assert [r["kind"] for r in rows] == ["reserve", "release"] and rows[0]["id"] == rows[1]["id"]
    assert en.budget_status(cfg, tmp_path)["reserved_rmb"] == 0.0


def test_b4_reserved_on_half_line(tmp_path):
    """M094 / M096：最后一行没写完（没有换行）容忍，中间行坏了照样报错——和 spent_on 同样的口径。"""
    from quantmind.v2.assistant import engine as en
    led = tmp_path / "ledger"
    led.mkdir()
    p = led / "2026-11-02.reserve"
    p.write_text('{"kind": "reserve", "id": "a", "rmb": 0.5}\n{"kind": "reserve", "id": "b", "rmb": 0.25}\n{"kind": "rel', encoding="utf-8")
    assert en.reserved_on("2026-11-02", tmp_path) == pytest.approx(0.75)
    p.write_text('{"kind": "reserve", "id": "a", "rmb": 0.5}\n{broken}\n{"kind": "reserve", "id": "b", "rmb": 0.25}\n', encoding="utf-8")
    with pytest.raises(ValueError):
        en.reserved_on("2026-11-02", tmp_path)
    p.write_text('{"kind": "reserve", "id": "a", "rmb": 0.5}\n{broken}\n', encoding="utf-8")   # 有换行：不是正在写入的半行
    with pytest.raises(ValueError):
        en.reserved_on("2026-11-02", tmp_path)


# ---------------------------------------------------------------------------- Judge P6.5-U19 复验二 R3：幸存变异
@pytest.mark.parametrize("bucket", ["claude", "claude_agent_eval"])
def test_r3_claude_window_last_day_allowed(tmp_path, bucket):
    """M106：窗口末日当天放行，check 和 static_check 都是；次日才拒绝。日期取自配置，不依赖今天。"""
    cfg = _cfg(tmp_path)
    end = cfg[bucket]["window"]["end"]
    g = hl.ProviderBudget(cfg, bucket=bucket, today=lambda: end)
    g.static_check("claude", "claude-sonnet-5-5", 100, 100)
    assert g.check("claude", "claude-sonnet-5-5", 100, 100)["worst_usd"] > 0
    late = hl.ProviderBudget(cfg, bucket=bucket, today=lambda: "2026-12-01")
    with pytest.raises(hl.BudgetExceededError, match="窗口"):
        late.static_check("claude", "claude-sonnet-5-5", 100, 100)
    with pytest.raises(hl.BudgetExceededError, match="窗口"):
        late.check("claude", "claude-sonnet-5-5", 100, 100)


@pytest.mark.parametrize("msg", ["prompt is too long: 9 > 8", "input is too long", "Prompt 超长"])
def test_r3_422_with_context_wording_is_context_too_long(msg):
    """M110：422 带超长文案算超长，和 400 / 413 一样记 budget，不抛错。"""
    e = hl.provider_error(422, msg, "text")
    assert type(e) is hl.ContextTooLong and e.status == 422

    def tr(url, h, body):
        return 422, {"error": {"message": msg}}
    rec = run_role(hl.ExternalLLM(provider="claude", model="claude-sonnet-5-5", transport=tr, max_retries=0), _role(), "t")
    assert (rec.status, rec.stop_reason) == ("budget", StopReason.CONTEXT_OVERFLOW)


def test_r3_global_cap_exact_total_allowed(tmp_path):
    """M004：合计正好等于全局上限时放行（比较是 >，不是 >=）；上限再小一点就拒绝。"""
    cfg = _cfg(tmp_path)
    for name, cost in (("u16_ledger", 5.0), ("agent_ledger", 1.0)):
        (tmp_path / name).mkdir()
        (tmp_path / name / "old.jsonl").write_text(_row(cost), encoding="utf-8")
    g = hl.ProviderBudget(cfg, bucket="claude_agent_eval", today=lambda: "2026-11-02")
    total = g.claude_spent() + g.global_other_spent()[0] + g.claude_worst("claude-sonnet-5-5", 100, 100)
    cfg["claude_global"]["cap_usd"] = total
    assert g.check("claude", "claude-sonnet-5-5", 100, 100)["global_cap_usd"] == total
    cfg["claude_global"]["cap_usd"] = math.nextafter(total, 0.0)
    with pytest.raises(hl.BudgetExceededError, match="全局上限"):
        g.check("claude", "claude-sonnet-5-5", 100, 100)


def test_r3_reading_other_bucket_passes_today(tmp_path, monkeypatch):
    """M015：读别的桶用同一个 today。现在 claude_spent 只按窗口算、不看 today，所以这条只钉接线：以后读数用到 today 时，不会一个用注入值一个用真实日期。"""
    seen = []
    monkeypatch.setattr(hl.ProviderBudget, "claude_spent", lambda s: seen.append((s.bucket, s.today)) or 0.0)

    def today():
        return "2026-11-02"
    hl.ProviderBudget(_cfg(tmp_path), bucket="claude_agent_eval", today=today).global_other_spent()
    assert seen == [("claude", today)]


def test_r3_cache_write_failure_leaves_no_tmp(tmp_path, monkeypatch):
    """M087：写缓存在 replace 这一步失败时，异常照常抛出，临时文件要清掉，缓存目录里不留东西。"""
    def fail(src, dst):
        raise OSError("disk full")
    monkeypatch.setattr(hl.os, "replace", fail)
    res = type("Res", (), {"to_dict": lambda s: {"content": "x"}})()
    with pytest.raises(OSError, match="disk full"):
        hl._write_cache(tmp_path / "c" / "abc.json", res)
    assert list((tmp_path / "c").iterdir()) == []


# ---------------------------------------------------------------------------- Judge P6.5-U19 复验二 R4：上限构造时校验（N1）
@pytest.mark.parametrize("cap", [float("nan"), float("inf"), float("-inf"), -1.0, -0.01, True, None, "80", 10 ** 400],
                         ids=lambda v: str(v)[:8])
@pytest.mark.parametrize(("section", "bucket"), [("claude", "claude"), ("claude_agent_eval", "claude_agent_eval"),
                                                 ("claude_global", "claude"), ("claude_global", "claude_agent_eval")])
def test_r4_bad_cap_refused_at_construction(tmp_path, section, bucket, cap):
    cfg = _cfg(tmp_path)
    cfg[section]["cap_usd"] = cap
    with pytest.raises(hl.BudgetExceededError, match=f"{section}.cap_usd"):
        hl.ProviderBudget(cfg, bucket=bucket)


def test_r4_nan_cap_of_other_bucket(tmp_path, monkeypatch):
    """默认桶的 cap 是 NaN：新桶读合计时拒绝，0 次发送。新桶的 cap 是 NaN：新桶自己拒绝，默认桶只查自己，不受影响。"""
    net = ClaudeNet()
    monkeypatch.setattr(httpx, "post", net)
    cfg = _cfg(tmp_path)
    cfg["claude"]["cap_usd"] = float("nan")
    g = hl.ProviderBudget(cfg, bucket="claude_agent_eval", today=lambda: "2026-11-02")
    with pytest.raises(hl.BudgetExceededError, match="claude.cap_usd"):
        _agent_llm(tmp_path, g).chat(PUBLIC, max_tokens=256)
    assert net.calls == []
    cfg = _cfg(tmp_path)
    cfg["claude_agent_eval"]["cap_usd"] = float("nan")
    assert hl.ProviderBudget(cfg, today=lambda: "2026-11-02").check("claude", "claude-sonnet-5-5", 100, 100)["cap_usd"] == 80.0


def test_r4_shipped_and_valid_caps_pass(tmp_path):
    """现有 yaml 的所有桶都通过；整数可以；0 也通过，但每次调用都超上限。"""
    # 续期钉子：llm_budget.yaml 的窗口续期时，这里要一起改（窗口内的 2026-11-02）
    cfg = _shipped_cfg(tmp_path)
    assert cfg["claude_global"]["buckets"] == ["claude", "claude_agent_eval"]
    for b in cfg["claude_global"]["buckets"]:
        hl.ProviderBudget(cfg, bucket=b)
    cfg["claude"]["cap_usd"] = 80
    assert hl.ProviderBudget(cfg, today=lambda: "2026-11-02").check("claude", "claude-sonnet-5-5", 100, 100)["cap_usd"] == 80.0
    cfg["claude"]["cap_usd"] = 0.0
    with pytest.raises(hl.BudgetExceededError, match="上限"):
        hl.ProviderBudget(cfg, today=lambda: "2026-11-02").check("claude", "claude-sonnet-5-5", 100, 100)
