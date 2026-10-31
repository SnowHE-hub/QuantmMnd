"""U9：GLM / Claude 两个外部提供方——DeepSeek 路径逐字节不变、密钥只在内存、硬预算、同一套私密检查、金丝雀.

全部离线：httpx.post 换成记录器，socket 连接一律报错；密钥用假值注入。不读任何真实环境变量。"""
from __future__ import annotations

import json
import logging
import socket
from pathlib import Path

import httpx
import pytest
import yaml

from quantmind.line_a.harness import llm as hl
from quantmind.v2 import llm_keys

ROOT = Path(__file__).resolve().parents[2]
FAKE = {"GLM_API_KEY": "glm-FAKE-KEY-7c1d9e2a-not-real", "CLAUDE_API_KEY": "sk-ant-FAKE-KEY-3b8f0a44-not-real"}
ENV = {"glm": "GLM_API_KEY", "claude": "CLAUDE_API_KEY"}
MODEL = {"glm": "glm-5.3-flash", "claude": "claude-sonnet-5-5"}
PUBLIC = [{"role": "system", "content": "你是 A 股投研助手，只用公开数据。"},
          {"role": "user", "content": "贵州茅台 2025 年报营收是多少？"}]


# ---------------------------------------------------------------------------- DeepSeek 路径逐字节不变（改 llm.py 之前记录的金标准）
GOLD_BODY = ('{"max_tokens":123,"messages":[{"content":"你是测试","role":"system"},{"content":"贵州茅台 2025 年报营收是多少？","role":"user"}],'
             '"model":"deepseek-flash","reasoning_effort":"high","response_format":{"type":"json_object"},"stream":false,'
             '"thinking":{"type":"enabled"},"tools":[{"function":{"description":"财报","name":"financials","parameters":'
             '{"properties":{},"type":"object"}},"type":"function"}]}')
GOLD_RESULT = ('{"cached":false,"content":"{\\"ok\\": true}","cost_rmb":0.0001408,"finish_reason":"stop","model":"deepseek-flash",'
               '"model_version":"deepseek-flash","reasoning":"","request_hash":"444c2ec586689965601058526bb507e47f0b25f6ccda35edb8492d71ea50ec12",'
               '"tool_calls":[],"usage":{"completion_tokens":20,"prompt_cache_hit_tokens":40,"prompt_cache_miss_tokens":60,"prompt_tokens":100}}')
GOLD_LEDGER = ('{"cached":false,"content_sha256":"6bc0da1f42f96fc37b8bd7ed20ba57606d2a0da5cda2b135c7854fbdc985b8a3","cost_rmb":0.0001408,'
               '"finish_reason":"stop","meta":{"k":"v"},"model":"deepseek-flash","model_version":"deepseek-flash",'
               '"request_hash":"444c2ec586689965601058526bb507e47f0b25f6ccda35edb8492d71ea50ec12","status":200,'
               '"usage":{"completion_tokens":20,"prompt_cache_hit_tokens":40,"prompt_cache_miss_tokens":60,"prompt_tokens":100}}')


def test_deepseek_path_byte_identical(tmp_path, monkeypatch):
    monkeypatch.setattr(hl, "is_peak", lambda now=None: False)
    seen = []

    def transport(url, headers, body):
        seen.append((url, dict(headers), json.loads(json.dumps(body))))
        return 200, {"choices": [{"message": {"role": "assistant", "content": "{\"ok\": true}", "tool_calls": None},
                                  "finish_reason": "stop"}],
                     "usage": {"prompt_tokens": 100, "completion_tokens": 20, "prompt_cache_hit_tokens": 40,
                               "prompt_cache_miss_tokens": 60}, "model": "deepseek-flash"}
    llm = hl.LLM(model="deepseek-flash", ledger=tmp_path / "ledger.jsonl", cache_dir=tmp_path / "cache", budget_rmb=1.0,
                transport=transport)
    tools = [{"type": "function", "function": {"name": "financials", "description": "财报",
                                               "parameters": {"type": "object", "properties": {}}}}]
    res = llm.chat([{"role": "system", "content": "你是测试"}, {"role": "user", "content": "贵州茅台 2025 年报营收是多少？"}],
                   tools=tools, json_mode=True, thinking="high", max_tokens=123, meta={"k": "v"})
    url, headers, body = seen[0]
    assert url == "https://api.deepseek.com/chat/completions" and headers == {}
    assert hl.canonical(body) == GOLD_BODY
    r = res.to_dict()
    r.pop("latency_s")
    assert hl.canonical(r) == GOLD_RESULT
    led = json.loads((tmp_path / "ledger.jsonl").read_text(encoding="utf-8").splitlines()[0])
    led.pop("utc")
    led.pop("latency_s")
    assert hl.canonical(led) == GOLD_LEDGER
    cache = json.loads(next((tmp_path / "cache").glob("*.json")).read_text(encoding="utf-8"))
    cache.pop("latency_s")
    assert hl.canonical(cache) == GOLD_RESULT


# ---------------------------------------------------------------------------- 密钥
def test_only_two_key_names_and_never_anthropic_api_key():
    calls = []
    for bad in ("ANTHROPIC_API_KEY", "DEEPSEEK_API_KEY", "PATH", "glm_api_key"):
        with pytest.raises(ValueError):
            llm_keys.get_key(bad, reader=lambda n: calls.append(n) or "x")
    assert calls == []                                                         # 一次都没读


def test_key_read_via_interop_without_value_on_command_line(monkeypatch):
    llm_keys.forget()
    seen = []

    class R:
        returncode, stdout, stderr = 0, FAKE["GLM_API_KEY"] + "\r\n", ""

    def fake_run(cmd, **kw):
        seen.append((list(cmd), kw))
        return R()
    monkeypatch.setattr(llm_keys.subprocess, "run", fake_run)
    assert llm_keys.get_key("GLM_API_KEY") == FAKE["GLM_API_KEY"]
    assert llm_keys.get_key("GLM_API_KEY") == FAKE["GLM_API_KEY"] and len(seen) == 1     # 进程内缓存
    cmd, kw = seen[0]
    assert cmd[-1] == "[Environment]::GetEnvironmentVariable('GLM_API_KEY','Machine')" and kw["capture_output"]
    assert not any(FAKE["GLM_API_KEY"] in a for a in cmd)
    llm_keys.forget()


def test_missing_key_error_names_only_the_variable(monkeypatch):
    llm_keys.forget()

    class R:
        returncode, stdout, stderr = 1, "", "some powershell error text"
    monkeypatch.setattr(llm_keys.subprocess, "run", lambda cmd, **kw: R())
    with pytest.raises(llm_keys.KeyUnavailableError) as e:
        llm_keys.get_key("CLAUDE_API_KEY")
    assert "CLAUDE_API_KEY" in str(e.value) and "powershell error text" not in str(e.value)
    llm_keys.forget()


# ---------------------------------------------------------------------------- 网络替身
def _reply(provider: str, text: str = "公开回答：数据里没有。"):
    if provider == "claude":
        return {"model": "claude-sonnet-5-5", "type": "message", "role": "assistant", "stop_reason": "end_turn",
                "content": [{"type": "thinking", "thinking": "想一想"}, {"type": "text", "text": text}],
                "usage": {"input_tokens": 1000, "output_tokens": 200, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}}
    return {"model": "glm-5.3-flash", "choices": [{"message": {"role": "assistant", "content": text, "reasoning_content": "想一想"},
                                                   "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 200, "total_tokens": 1200}}


class Net:
    def __init__(self, provider, status=200, data=None):
        self.provider, self.status, self.data, self.calls = provider, status, data, []

    def __call__(self, url, json=None, timeout=None, headers=None, **kw):
        import copy
        self.calls.append({"url": url, "headers": dict(headers or {}), "body": copy.deepcopy(json), "extra": kw})
        data = self.data if self.data is not None else _reply(self.provider)
        return type("R", (), {"status_code": self.status, "json": lambda self_: data, "text": ""})()


@pytest.fixture
def offline(monkeypatch):
    def refuse(*a, **k):
        raise OSError("测试里禁止真实联网")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    llm_keys.forget()

    def install(net):
        monkeypatch.setattr(httpx, "post", net)
        return net
    yield install
    llm_keys.forget()


def _cfg(tmp_path) -> dict:
    cfg = yaml.safe_load((ROOT / "configs/v2/llm_budget.yaml").read_text(encoding="utf-8"))
    cfg["ledger_dir"] = str(tmp_path / "ledger")
    return cfg


def _llm(provider, tmp_path, guard=None, **kw):
    return hl.ExternalLLM(model=MODEL[provider], provider=provider, ledger=tmp_path / "ledger" / "d.jsonl",
                         cache_dir=tmp_path / "cache", max_retries=0,
                         key_fn=llm_keys.key_fn(ENV[provider], reader=lambda n: FAKE[n]),
                         guard=guard or hl.ProviderBudget(_cfg(tmp_path), today=lambda: "2026-11-01"), **kw)


# ---------------------------------------------------------------------------- 密钥只在请求头、不落地
@pytest.mark.parametrize("provider", ["glm", "claude"])
def test_fake_key_only_in_request_header_never_on_disk_or_logs(provider, tmp_path, offline, capsys, caplog):
    caplog.set_level(logging.DEBUG)
    net = offline(Net(provider))
    res = _llm(provider, tmp_path).chat(PUBLIC, max_tokens=256, meta={"case": "canary"})
    key = FAKE[ENV[provider]]
    assert len(net.calls) == 1 and net.calls[0]["url"] == hl.PROVIDER_URLS[provider]
    hdr = net.calls[0]["headers"]
    assert (hdr.get("x-api-key") == key and hdr.get("anthropic-version") == "2023-06-01") if provider == "claude" else \
        hdr.get("Authorization") == f"Bearer {key}"
    assert key not in json.dumps(net.calls[0]["body"], ensure_ascii=False)
    blobs = [json.dumps(res.to_dict(), ensure_ascii=False), repr(res), capsys.readouterr().out, capsys.readouterr().err, caplog.text]
    blobs += [p.read_text(encoding="utf-8") for p in tmp_path.rglob("*") if p.is_file()]
    assert sum(b.count(key) for b in blobs) == 0
    assert all(key not in repr(x) for x in (_llm(provider, tmp_path),))                     # repr 不含 key_fn 的值
    led = json.loads((tmp_path / "ledger" / "d.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert led["provider"] == provider and led["model_version"] == MODEL[provider] and led["usage"]
    if provider == "claude":
        assert led["cost_usd"] == pytest.approx((1000 * 2.0 + 200 * 10.0) / 1e6) and res.reasoning == "想一想"
    else:
        assert led["tokens"] == 1200 and led["cost_usd"] == 0.0


@pytest.mark.parametrize("provider", ["glm", "claude"])
def test_error_echoing_the_key_is_redacted(provider, tmp_path, offline):
    key = FAKE[ENV[provider]]
    offline(Net(provider, status=401, data={"error": {"message": f"invalid key {key}"}}))
    with pytest.raises(RuntimeError) as e:
        _llm(provider, tmp_path).chat(PUBLIC, max_tokens=64)
    assert key not in str(e.value) and "***" in str(e.value)
    assert all(key not in p.read_text(encoding="utf-8") for p in tmp_path.rglob("*") if p.is_file())


@pytest.mark.parametrize("provider", ["glm", "claude"])
def test_tls_failure_stops_without_retry(provider, tmp_path, offline, monkeypatch):
    n = []

    def boom(*a, **k):
        n.append(1)
        raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")
    monkeypatch.setattr(httpx, "post", boom)
    with pytest.raises(hl.TLSInterceptionError) as e:
        _llm(provider, tmp_path).chat(PUBLIC, max_tokens=64)
    assert n == [1] and FAKE[ENV[provider]] not in str(e.value)


def test_tls_verification_never_disabled():
    src = (ROOT / "quantmind/line_a/harness/llm.py").read_text(encoding="utf-8")
    assert "verify=False" not in src and "verify = False" not in src and "CERT_NONE" not in src
    assert "ANTHROPIC_API_KEY" not in src
    assert "ANTHROPIC_API_KEY" not in (ROOT / "quantmind/v2/llm_keys.py").read_text(encoding="utf-8").replace(
        "不读 `ANTHROPIC_API_KEY`", "")


# ---------------------------------------------------------------------------- 硬预算
def _ledger_row(provider, model, **kw):
    return json.dumps({"utc": kw.pop("utc", "2026-11-01T00:00:00+00:00"), "provider": provider, "status": 200, "cached": False,
                       "model": model, **kw}) + "\n"


def test_claude_cap_refuses_before_sending(tmp_path, offline):
    net = offline(Net("claude"))
    (tmp_path / "ledger").mkdir()
    (tmp_path / "ledger" / "old.jsonl").write_text(_ledger_row("claude", "claude-sonnet-5-5", cost_usd=79.999), encoding="utf-8")
    with pytest.raises(hl.BudgetExceededError, match="上限 80.0 美元"):
        _llm("claude", tmp_path).chat(PUBLIC, max_tokens=1024)
    assert net.calls == []
    # 窗口之外的花费不算；但窗口本身过期就拒绝
    (tmp_path / "ledger" / "old.jsonl").write_text(_ledger_row("claude", "claude-sonnet-5-5", cost_usd=79.999,
                                                               utc="2026-10-01T00:00:00+00:00"), encoding="utf-8")
    _llm("claude", tmp_path).chat(PUBLIC, max_tokens=1024)
    assert len(net.calls) == 1
    late = hl.ProviderBudget(_cfg(tmp_path), today=lambda: "2026-11-15")
    with pytest.raises(hl.BudgetExceededError, match="窗口"):
        _llm("claude", tmp_path, guard=late).chat(PUBLIC + [{"role": "user", "content": "再问一次"}], max_tokens=64)
    assert len(net.calls) == 1


def test_claude_unknown_model_and_haiku_long_prompt_tier(tmp_path, offline):
    net = offline(Net("claude"))
    with pytest.raises(hl.BudgetExceededError, match="不猜价格"):
        hl.ExternalLLM(model="claude-opus-5-5", provider="claude", key_fn=lambda: "k", max_retries=0,
                      guard=hl.ProviderBudget(_cfg(tmp_path), today=lambda: "2026-11-01")).chat(PUBLIC, max_tokens=64)
    assert net.calls == []
    b = hl.ProviderBudget(_cfg(tmp_path))
    assert b.claude_cost("claude-haiku-5-5", {"input_tokens": 100_000, "output_tokens": 1000}) == pytest.approx((1e5 * 0.10 + 1e3 * 0.50) / 1e6)
    assert b.claude_cost("claude-haiku-5-5", {"input_tokens": 100_001, "output_tokens": 1000}) == pytest.approx((100_001 * 0.50 + 1e3 * 2.50) / 1e6)


def test_glm_pack_and_unregistered_model(tmp_path, offline):
    net = offline(Net("glm"))
    (tmp_path / "ledger").mkdir()
    (tmp_path / "ledger" / "old.jsonl").write_text(_ledger_row("glm", "glm-5.3-flash", tokens=15_000_000 - 500), encoding="utf-8")
    with pytest.raises(hl.BudgetExceededError, match="资源包"):
        _llm("glm", tmp_path).chat(PUBLIC, max_tokens=1024)
    with pytest.raises(hl.BudgetExceededError, match="没有登记免费资源包"):
        hl.ExternalLLM(model="glm-5.3", provider="glm", key_fn=lambda: "k", max_retries=0,
                      guard=hl.ProviderBudget(_cfg(tmp_path))).chat(PUBLIC, max_tokens=64)
    assert net.calls == []


def test_real_call_without_budget_is_refused(tmp_path, offline):
    net = offline(Net("glm"))
    with pytest.raises(hl.BudgetExceededError, match="没有配置硬预算"):
        hl.ExternalLLM(model="glm-5.3-flash", provider="glm", key_fn=lambda: "k").chat(PUBLIC, max_tokens=64)
    assert net.calls == []


def test_spend_accumulates_from_ledger(tmp_path, offline):
    offline(Net("claude"))
    llm = _llm("claude", tmp_path)
    llm.chat(PUBLIC, max_tokens=256)
    b = hl.ProviderBudget(_cfg(tmp_path), today=lambda: "2026-11-01")
    assert b.claude_spent() == pytest.approx(0.004)                            # 1000×2 + 200×10，每百万
    llm.chat(PUBLIC, max_tokens=256)                                           # 同一请求：缓存命中，不计费
    assert b.claude_spent() == pytest.approx(0.004)


# ---------------------------------------------------------------------------- 私密检查与金丝雀（U5 扩展到两个提供方）
@pytest.mark.parametrize("provider", ["glm", "claude"])
@pytest.mark.parametrize("text", ["我的持仓里宁德时代怎么样", "账户规模 50 万怎么配", "[PRIVATE] 成本 56.78"])
def test_same_private_marker_check_refuses_before_sending(provider, text, tmp_path, offline):
    net = offline(Net(provider))
    with pytest.raises(hl.PrivateContentError):
        _llm(provider, tmp_path).chat([{"role": "user", "content": text}], max_tokens=64)
    assert net.calls == []


@pytest.mark.parametrize("provider", ["glm", "claude"])
def test_canary_holdings_never_in_provider_payloads(provider, tmp_path, make_ref, assistant_sources, scripted, make_tool_call):
    """用 U5 的金丝雀假持仓库跑一次助手（DeepSeek 替身），把助手实际要发出去的消息原样交给这个提供方，出站载荷里 0 个标记。"""
    import importlib.util
    spec = importlib.util.spec_from_file_location("u5_canary", Path(__file__).with_name("test_assistant_canary.py"))
    u5 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(u5)
    ACCT, canary_diagnosis, leaks = u5.ACCT, u5.canary_diagnosis, u5.leaks
    from quantmind.v2.assistant import engine as en
    from quantmind.v2.holdings.store import HoldingsStore
    s = HoldingsStore(tmp_path / "canary.sqlite", refdata=make_ref())
    s.create_account(ACCT, "均衡", capital=918273.64, note="CANARY-NOTE-a1")
    s.add_lot(ACCT, ticker="300750.SZ", buy_date="2026-09-01", shares=3700, price=31.4159, fees=2.7183,
              rationale="CANARY-RATIONALE-b2", tags=["CANARYTAGc3"])
    tr = scripted([{"tool_calls": [make_tool_call("financials", 1, ticker="600000.SH")]},
                   {"content": json.dumps({"as_of": "2026-10-23", "answer": "", "claims": []}, ensure_ascii=False)}])
    deps = en.AskDeps(cfg=en.load_cfg(), ref=make_ref(), sources_fn=assistant_sources, transport=tr, store_fn=lambda: s,
                      diagnose_fn=canary_diagnosis, base_dir=tmp_path / "a")
    res = en.ask("浦发银行最近一期利润怎么样？", deps, include_holdings=True, account=ACCT)
    assert res["local_sections"][0]["status"] == "ok"
    messages = tr.bodies[0]["messages"]                                        # 第一轮：系统提示 + 任务（纯文本）
    import socket as _s
    net = Net(provider)
    mp = pytest.MonkeyPatch()
    try:
        mp.setattr(_s.socket, "connect", lambda *a, **k: (_ for _ in ()).throw(OSError("offline")))
        mp.setattr(httpx, "post", net)
        llm_keys.forget()
        _llm(provider, tmp_path).chat(messages, max_tokens=256)
    finally:
        mp.undo()
        llm_keys.forget()
    payload = json.dumps({"url": net.calls[0]["url"], "body": net.calls[0]["body"],
                          "headers": {k: v for k, v in net.calls[0]["headers"].items() if k.lower() not in ("authorization", "x-api-key")}},
                         ensure_ascii=False)
    assert leaks(payload) == [] and leaks(json.dumps(net.calls[0]["body"], ensure_ascii=True)) == []
