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
from llm_budget_testcfg import llm_test_cfg

from quantmind.line_a.harness import llm as hl
from quantmind.v2 import llm_keys

# 账本行的 utc 由 llm.py 读时钟写；这里所有测试都用固定时钟（conftest 的 llm_clock），结果不随运行日期变
pytestmark = pytest.mark.usefixtures("llm_clock")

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


TEST_EXPIRES_ON = "2026-12-31"          # 测试用的资源包到期日（仓库 yaml 的 2026-11-29 见 test_n3_shipped_glm_packs_registered_2026_11_29）


def _cfg(tmp_path, expires_on: str | None = TEST_EXPIRES_ON) -> dict:
    cfg = llm_test_cfg()                 # 仓库 yaml 的价格与上限 + 测试自己的 Claude 窗口（yaml 续期不影响这里）
    cfg["ledger_dir"] = str(tmp_path / "ledger")
    for pack in cfg["glm"]["packs"].values():
        pack["expires_on"] = expires_on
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


# ============================================================================ U12：预算加固（Judge P6.4-U9 N1/N2/N3/N4/N6、M11/M13）
class SlowNet(Net):
    """替身网络：每次请求先睡一会儿，让两个并发调用的"预检 → 发送 → 记账"在时间上重叠。"""
    def __init__(self, provider, delay=0.5):
        super().__init__(provider)
        self.delay = delay

    def __call__(self, url, json=None, timeout=None, headers=None, **kw):
        import time
        time.sleep(self.delay)
        return super().__call__(url, json=json, timeout=timeout, headers=headers, **kw)


def _rows(tmp_path):
    out = []
    for p in sorted((tmp_path / "ledger").glob("*.jsonl")):
        out += [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
    return out


# 预算边界（U12 Judge N1）：余量 = 单次最坏 + 半次实际用量。于是不论并发调用在时间上怎样交错，最多放行一个：
# 第一个占额之后余量只剩半次实际（< 最坏）；它结算之后余量是"最坏 − 半次实际"（仍 < 最坏）。结果不依赖替身延迟，只取决于锁。
N_CONC, MT_EDGE = 3, 1024
ACTUAL = {"claude": (1000 * 2.0 + 200 * 10.0) / 1e6, "glm": 1200}       # 替身返回的实际用量（_reply）


def _edge_msgs(k):
    return PUBLIC + [{"role": "user", "content": f"并发{k}"}]          # k 是一位数：各请求体字节数相同、最坏相同


def _edge_setup(base, provider):
    g = hl.ProviderBudget(_cfg(base), today=lambda: "2026-11-01")
    nbytes = len(hl.canonical(_llm(provider, base)._body(_edge_msgs(0), None, False, MT_EDGE)).encode("utf-8"))
    assert all(len(hl.canonical(_llm(provider, base)._body(_edge_msgs(k), None, False, MT_EDGE)).encode("utf-8")) == nbytes
               for k in range(N_CONC))
    (base / "ledger").mkdir(parents=True, exist_ok=True)
    if provider == "claude":
        worst = g.claude_worst(MODEL["claude"], nbytes, MT_EDGE)
        pre = {"cost_usd": float(g.cfg["claude"]["cap_usd"]) - worst - ACTUAL["claude"] / 2}
    else:
        worst = nbytes + MT_EDGE
        pre = {"tokens": int(g.glm_pack(MODEL["glm"])["tokens"] - worst - ACTUAL["glm"] // 2)}
    (base / "ledger" / "old.jsonl").write_text(_ledger_row(provider, MODEL[provider], **pre), encoding="utf-8")
    return g, pre


def _edge_assert(base, provider, g, pre, out):
    assert sorted(out) == ["ok"] + ["refused"] * (N_CONC - 1), out
    rows = _rows(base)
    res = [r for r in rows if r.get("kind") == "reserve"]
    calls = [r for r in rows if r.get("kind", "call") == "call" and r.get("reservation")]
    assert len(res) == 1 and len(calls) == 1 and calls[0]["reservation"] == res[0]["reservation"]   # 被拒的连占额都没写
    if provider == "claude":
        assert g.claude_spent() == pytest.approx(pre["cost_usd"] + ACTUAL["claude"])
    else:
        assert g.glm_used(MODEL["glm"]) == pre["tokens"] + ACTUAL["glm"]
    for p in (base / "ledger").glob("*.jsonl"):
        assert p.read_text(encoding="utf-8").endswith("\n")


@pytest.mark.parametrize("provider", ["glm", "claude"])
def test_n1_three_threads_at_budget_edge_at_most_one_passes_20_rounds(provider, tmp_path, offline):
    import threading
    net = offline(SlowNet(provider, delay=0.02))
    for it in range(20):
        base = tmp_path / f"it{it}"
        g, pre = _edge_setup(base, provider)
        n0, barrier, out = len(net.calls), threading.Barrier(N_CONC), []

        def run(k):
            llm = _llm(provider, base)
            barrier.wait()
            try:
                llm.chat(_edge_msgs(k), max_tokens=MT_EDGE)
                out.append("ok")
            except hl.BudgetExceededError:
                out.append("refused")
        ts = [threading.Thread(target=run, args=(k,)) for k in range(N_CONC)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(30)
        assert len(net.calls) - n0 == 1, it
        _edge_assert(base, provider, g, pre, out)


def _proc_call(base, provider, k, barrier, q):
    llm = _llm(provider, Path(base))
    barrier.wait()
    try:
        llm.chat(_edge_msgs(k), max_tokens=MT_EDGE)
        q.put("ok")
    except hl.BudgetExceededError:
        q.put("refused")
    except Exception as e:  # noqa: BLE001
        q.put(f"error {type(e).__name__}")


@pytest.mark.parametrize("provider", ["glm", "claude"])
def test_n1_three_processes_at_budget_edge_at_most_one_passes_10_rounds(provider, tmp_path, offline):
    """三个进程（fork，各有自己的进程内锁）同时调用：只有账本目录的 fcntl.flock 能串起来。"""
    import multiprocessing as mp
    offline(SlowNet(provider, delay=0.02))           # fork 后子进程继承替身网络与禁网
    ctx = mp.get_context("fork")
    for it in range(10):
        base = tmp_path / f"it{it}"
        g, pre = _edge_setup(base, provider)
        barrier, q = ctx.Barrier(N_CONC), ctx.Queue()
        ps = [ctx.Process(target=_proc_call, args=(str(base), provider, k, barrier, q)) for k in range(N_CONC)]
        for p in ps:
            p.start()
        for p in ps:
            p.join(60)
        _edge_assert(base, provider, g, pre, [q.get(timeout=5) for _ in ps])


def test_n1_settled_call_counts_actual_not_worst(tmp_path, offline):
    """结算之后按实际用量计：余量够两次最坏时，先后两次都放行，已用 = 两次实际。"""
    net = offline(Net("claude"))
    (tmp_path / "ledger").mkdir()
    g = hl.ProviderBudget(_cfg(tmp_path), today=lambda: "2026-11-01")
    _llm("claude", tmp_path, guard=g).chat(_edge_msgs(0), max_tokens=MT_EDGE)
    _llm("claude", tmp_path, guard=g).chat(_edge_msgs(1), max_tokens=MT_EDGE)
    assert len(net.calls) == 2 and g.claude_spent() == pytest.approx(2 * ACTUAL["claude"])


def test_ledger_utc_is_llm_clock_and_spend_counts_by_row_date(tmp_path, offline, llm_clock):
    """账本行的 utc 来自 llm.py 的时钟，不是注入的 today；已用按行的 utc 日期进窗口（仓库 yaml：claude 桶到 2026-11-14）。
    时钟过了窗口末日，注入 today 的调用照样放行，但它的占额和花费都不进窗口内读数：
    真实 UTC 2026-11-15 起这个文件里读 claude_spent() 的测试失败，就是这个原因。"""
    net = offline(Net("claude"))
    (tmp_path / "ledger").mkdir()
    g = hl.ProviderBudget(_cfg(tmp_path), today=lambda: "2026-11-01")
    _llm("claude", tmp_path, guard=g).chat(_edge_msgs(0), max_tokens=MT_EDGE)
    rows = _rows(tmp_path)
    assert [r.get("kind", "call") for r in rows] == ["call", "reserve"] and {r["utc"] for r in rows} == {"2026-11-02T04:00:00+00:00"}
    assert g.claude_spent() == pytest.approx(ACTUAL["claude"])
    llm_clock("2026-11-14T23:30:00+00:00")                          # 窗口最后一天
    _llm("claude", tmp_path, guard=g).chat(_edge_msgs(1), max_tokens=MT_EDGE)
    assert g.claude_spent() == pytest.approx(2 * ACTUAL["claude"])
    llm_clock("2026-11-15T00:30:00+00:00")                          # 一小时之后，UTC 日期出了窗口
    _llm("claude", tmp_path, guard=g).chat(_edge_msgs(2), max_tokens=MT_EDGE)
    assert len(net.calls) == 3 and g.claude_spent() == pytest.approx(2 * ACTUAL["claude"])
    late = [r for r in _rows(tmp_path) if r["utc"].startswith("2026-11-15")]
    assert sorted(r.get("kind", "call") for r in late) == ["call", "reserve"] and late[0]["utc"] == "2026-11-15T00:30:00+00:00"


def test_n1_reservation_counts_until_settled_and_release_rules(tmp_path, offline, monkeypatch):
    """占额：服务端明确报错 / 请求没发出 → 释放；读超时（结果不明）、进程崩溃留下的 reserve 行 → 一直按最坏计。"""
    cfg = _cfg(tmp_path)
    g = hl.ProviderBudget(cfg, today=lambda: "2026-11-01")
    mt = 1000
    # 1) 服务端 500：释放
    offline(Net("claude", status=500, data={"error": {"message": "overloaded"}}))
    with pytest.raises(RuntimeError, match="HTTP 500"):
        _llm("claude", tmp_path, guard=g).chat(PUBLIC, max_tokens=mt)
    assert g.claude_spent() == 0.0
    # 2) 读不到密钥：请求没发出，释放
    llm_keys.forget()
    llm = _llm("claude", tmp_path, guard=g)
    llm.key_fn = llm_keys.key_fn("CLAUDE_API_KEY", reader=lambda n: "")
    with pytest.raises(hl.ProviderNotSentError):
        llm.chat(PUBLIC, max_tokens=mt)
    assert g.claude_spent() == 0.0
    # 3) 连接没建立：释放
    def refuse_connect(*a, **k):
        raise httpx.ConnectError("connection refused")
    monkeypatch.setattr(httpx, "post", refuse_connect)
    with pytest.raises(hl.ProviderNotSentError):
        _llm("claude", tmp_path, guard=g).chat(PUBLIC, max_tokens=mt)
    assert g.claude_spent() == 0.0
    # 3b) TCP 连接超时：请求也没发出，释放（U12 Judge N4）
    def connect_timeout(*a, **k):
        raise httpx.ConnectTimeout("connect timed out")
    monkeypatch.setattr(httpx, "post", connect_timeout)
    with pytest.raises(hl.ProviderNotSentError, match="连接超时"):
        _llm("claude", tmp_path, guard=g).chat(PUBLIC, max_tokens=mt)
    assert g.claude_spent() == 0.0
    assert len([r for r in _rows(tmp_path) if r.get("kind") == "release"]) == 4
    # 4) 读超时：服务端可能已经计费，占额不释放，按最坏计
    def read_timeout(*a, **k):
        raise httpx.ReadTimeout("timed out")
    monkeypatch.setattr(httpx, "post", read_timeout)
    with pytest.raises(RuntimeError, match="网络错误"):
        _llm("claude", tmp_path, guard=g).chat(PUBLIC, max_tokens=mt)
    worst = [r for r in _rows(tmp_path) if r.get("kind") == "reserve"][-1]["worst_usd"]
    assert worst > 0 and g.claude_spent() == pytest.approx(worst)
    # 5) 进程崩溃留下的 reserve 行（没有结算、没有释放）同样按最坏计
    with (tmp_path / "ledger" / hl.RESERVATIONS_NAME).open("a", encoding="utf-8") as f:
        f.write(json.dumps({"utc": "2026-11-01T01:00:00+00:00", "provider": "claude", "kind": "reserve",
                            "model": MODEL["claude"], "reservation": "dead0001", "worst_usd": 1.25}) + "\n")
    assert g.claude_spent() == pytest.approx(worst + 1.25)
    with (tmp_path / "ledger" / hl.RESERVATIONS_NAME).open("a", encoding="utf-8") as f:   # 人工核对后释放
        f.write(json.dumps({"utc": "2026-11-01T02:00:00+00:00", "provider": "claude", "kind": "release",
                            "model": MODEL["claude"], "reservation": "dead0001", "reason": "manual"}) + "\n")
    assert g.claude_spent() == pytest.approx(worst)


def test_n1_ledger_must_be_inside_budget_dir(tmp_path, offline):
    """调用账本不在预算目录里（花费不会被计入）或没有账本：拒绝，0 次请求。"""
    net = offline(Net("claude"))
    for bad in (None, tmp_path / "elsewhere" / "d.jsonl", tmp_path / "ledger" / "sub" / "d.jsonl",
                tmp_path / "ledger" / "d.json", tmp_path / "ledger" / hl.RESERVATIONS_NAME):
        llm = _llm("claude", tmp_path)
        llm.ledger = bad
        with pytest.raises(hl.BudgetExceededError, match="账本"):
            llm.chat(PUBLIC, max_tokens=64)
    assert net.calls == []
    assert not (tmp_path / "ledger" / hl.RESERVATIONS_NAME).exists()


BAD_ROWS = {
    "cost_nan": '{"utc":"2026-11-01T00:00:00+00:00","provider":"claude","status":200,"cached":false,"model":"claude-sonnet-5-5","cost_usd":NaN}',
    "cost_inf": '{"utc":"2026-11-01T00:00:00+00:00","provider":"claude","status":200,"cached":false,"model":"claude-sonnet-5-5","cost_usd":Infinity}',
    "cost_neg": '{"utc":"2026-11-01T00:00:00+00:00","provider":"claude","status":200,"cached":false,"model":"claude-sonnet-5-5","cost_usd":-5.0}',
    "cost_str": '{"utc":"2026-11-01T00:00:00+00:00","provider":"claude","status":200,"cached":false,"model":"claude-sonnet-5-5","cost_usd":"0.5"}',
    "cost_null": '{"utc":"2026-11-01T00:00:00+00:00","provider":"claude","status":200,"cached":false,"model":"claude-sonnet-5-5","cost_usd":null}',
    "cost_missing": '{"utc":"2026-11-01T00:00:00+00:00","provider":"claude","status":200,"cached":false,"model":"claude-sonnet-5-5"}',
    "cost_bool": '{"utc":"2026-11-01T00:00:00+00:00","provider":"claude","status":200,"cached":false,"model":"claude-sonnet-5-5","cost_usd":true}',
    "utc_missing": '{"provider":"claude","status":200,"cached":false,"model":"claude-sonnet-5-5","cost_usd":1.0}',
    "glm_tokens_nan": '{"utc":"2026-11-01T00:00:00+00:00","provider":"glm","status":200,"cached":false,"model":"glm-5.3-flash","tokens":NaN}',
    "reserve_nan": '{"utc":"2026-11-01T00:00:00+00:00","provider":"claude","kind":"reserve","model":"claude-sonnet-5-5","reservation":"r1","worst_usd":NaN}',
    "truncated": '{"utc":"2026-11-01T00:00:00+00:00","provider":"claude","status":200,"cost_usd":0.1',
    "not_object": '[1, 2, 3]',
    "unknown_provider": '{"utc":"2026-11-01T00:00:00+00:00","provider":"???","status":200,"cost_usd":1.0}',
    "unknown_kind": '{"utc":"2026-11-01T00:00:00+00:00","provider":"claude","kind":"refund","cost_usd":1.0}',
    # U12 Judge N2：结构检查在 _all_rows 里做，任何一行缺必需字段都拒绝（不论属于哪个提供方）
    "claude_reserve_no_id": '{"utc":"2026-11-01T00:00:00+00:00","provider":"claude","kind":"reserve","model":"claude-sonnet-5-5","worst_usd":0.1}',
    "glm_reserve_no_id": '{"utc":"2026-11-01T00:00:00+00:00","provider":"glm","kind":"reserve","model":"glm-5.3-flash","worst_tokens":10}',
    "glm_reserve_no_worst": '{"utc":"2026-11-01T00:00:00+00:00","provider":"glm","kind":"reserve","model":"glm-5.3-flash","reservation":"r9"}',
    "claude_reserve_no_worst": '{"utc":"2026-11-01T00:00:00+00:00","provider":"claude","kind":"reserve","model":"claude-sonnet-5-5","reservation":"r8"}',
    "release_no_id": '{"utc":"2026-11-01T00:00:00+00:00","provider":"glm","kind":"release","model":"glm-5.3-flash"}',
    "glm_call_no_tokens": '{"utc":"2026-11-01T00:00:00+00:00","provider":"glm","status":200,"cached":false,"model":"glm-5.3-flash","cost_usd":0.0}',
    "glm_utc_bad": '{"utc":"yesterday","provider":"glm","status":200,"cached":false,"model":"glm-5.3-flash","tokens":5}',
}


N2_CASES = [(p, b) for b in sorted(BAD_ROWS) for p in ("glm", "claude")]       # 每一类坏行对两个提供方都拒绝


@pytest.mark.parametrize(("provider", "bad"), N2_CASES)
def test_n2_corrupt_or_non_finite_ledger_refuses(bad, provider, tmp_path, offline):
    """账本里只要有一行 NaN / 非有限 / 无法解析的费用（不论属于哪个提供方），就拒绝调用、0 次请求。"""
    net = offline(Net(provider))
    (tmp_path / "ledger").mkdir()
    (tmp_path / "ledger" / "old.jsonl").write_text(
        _ledger_row("claude", "claude-sonnet-5-5", cost_usd=0.5) + BAD_ROWS[bad] + "\n", encoding="utf-8")
    with pytest.raises(hl.BudgetExceededError, match="拒绝调用"):
        _llm(provider, tmp_path).chat(PUBLIC, max_tokens=64)
    assert net.calls == []


def test_n2_nan_written_by_unpriced_call_blocks_later_calls(tmp_path, offline):
    """真实路径里算不出价（例如 1 小时缓存写入价没登记）时账本写 NaN；之后的调用被拒绝，而不是把 NaN 当 0。"""
    data = _reply("claude")
    data["usage"] = {"input_tokens": 10, "output_tokens": 5, "cache_creation_input_tokens": 100,
                     "cache_creation": {"ephemeral_1h_input_tokens": 100}}
    net = offline(Net("claude", data=data))
    cfg = _cfg(tmp_path)
    cfg["claude"]["models"]["claude-sonnet-5-5"].pop("cache_write_1h")
    g = hl.ProviderBudget(cfg, today=lambda: "2026-11-01")
    _llm("claude", tmp_path, guard=g).chat(PUBLIC, max_tokens=64)
    assert len(net.calls) == 1
    with pytest.raises(hl.BudgetExceededError, match="不是有限的非负数"):
        _llm("claude", tmp_path, guard=g).chat(PUBLIC + [{"role": "user", "content": "再一次"}], max_tokens=64)
    assert len(net.calls) == 1


def test_n6_read_machine_env_whitelist_and_charset(monkeypatch):
    calls = []

    class R:
        returncode, stdout, stderr = 0, "v", ""
    monkeypatch.setattr(llm_keys.subprocess, "run", lambda cmd, **kw: calls.append(cmd) or R())
    injections = ["GLM_API_KEY','Machine'); calc.exe; ('", "GLM_API_KEY'", "GLM-API-KEY", "glm_api_key", "GLM API KEY",
                  "", "GLM_API_KEY\n", "ＧＬＭ_API_KEY", "PATH", "ANTHROPIC_API_KEY", "DEEPSEEK_API_KEY", None, 123]
    for bad in injections:
        with pytest.raises(ValueError):
            llm_keys.read_machine_env(bad)
    assert calls == []                                                         # 一次都没有调 powershell
    for ok in llm_keys.ALLOWED:
        assert llm_keys.read_machine_env(ok) == "v"
    assert [c[-1] for c in calls] == [f"[Environment]::GetEnvironmentVariable('{n}','Machine')" for n in llm_keys.ALLOWED]


def test_n6_bad_name_not_echoed(monkeypatch):
    """误把密钥当名字传进来：报错信息里不回显它。"""
    llm_keys.forget()
    monkeypatch.setattr(llm_keys.subprocess, "run", lambda *a, **k: pytest.fail("不该调用 powershell"))
    for fn in (llm_keys.read_machine_env, llm_keys.get_key):
        for key in FAKE.values():
            with pytest.raises(ValueError) as e:
                fn(key)
            assert key not in str(e.value)


def test_n3_shipped_glm_packs_registered_2026_11_29(tmp_path, offline):
    """仓库里的 llm_budget.yaml：两个资源包都登记到期日 2026-11-29（用户 11-01 提供）→ 当天（北京时间）放行、11-30 起拒绝。
    未登记（null）仍一律拒绝，提示去智谱后台确认。"""
    raw = yaml.safe_load((ROOT / "configs/v2/llm_budget.yaml").read_text(encoding="utf-8"))
    assert set(raw["glm"]["packs"]) == {"glm-5.3-flash", "glm-5.3-flashx"}
    assert {m: p for m, p in raw["glm"]["packs"].items()} == {
        "glm-5.3-flash": {"tokens": 15_000_000, "expires_on": "2026-11-29"},
        "glm-5.3-flashx": {"tokens": 3_000_000, "expires_on": "2026-11-29"}}
    assert raw["version"] in ("llm-budget-v3-2026-11-01", "llm-budget-v4-2026-11-02")    # v4：U19 新增 Claude 桶，GLM 两包不变
    net = offline(Net("glm"))
    shipped = yaml.safe_load((ROOT / "configs/v2/llm_budget.yaml").read_text(encoding="utf-8"))
    shipped["ledger_dir"] = str(tmp_path / "ledger")
    for i, model in enumerate(raw["glm"]["packs"]):
        for day, ok in (("2026-11-01", True), ("2026-11-29", True), ("2026-11-30", False)):
            llm = _llm("glm", tmp_path, guard=hl.ProviderBudget(shipped, today=lambda d=day: d))
            llm.model = model
            msgs = PUBLIC + [{"role": "user", "content": f"{model} {day}"}]
            if ok:
                llm.chat(msgs, max_tokens=64)
            else:
                with pytest.raises(hl.BudgetExceededError, match="已于 2026-11-29 到期"):
                    llm.chat(msgs, max_tokens=64)
        assert len(net.calls) == 2 * (i + 1)
        g = hl.ProviderBudget(_cfg(tmp_path, expires_on=None), today=lambda: "2026-11-01")
        llm = _llm("glm", tmp_path, guard=g)
        llm.model = model
        with pytest.raises(hl.BudgetExceededError, match="请在智谱后台确认资源包到期日并登记"):
            llm.chat(PUBLIC, max_tokens=64)
    assert len(net.calls) == 4


def test_n5_refusals_that_need_no_ledger_do_not_touch_the_ledger_dir(tmp_path, offline):
    """不依赖账本的拒绝（GLM 到期 / 未登记，Claude 窗口外 / 价格表外）在锁外先做：账本目录里不建锁文件、不写任何东西。"""
    net = offline(Net("glm"))
    cases = [("glm", MODEL["glm"], _cfg(tmp_path, expires_on=None), "2026-11-01"),
             ("glm", MODEL["glm"], _cfg(tmp_path), "2027-01-01"),
             ("claude", MODEL["claude"], _cfg(tmp_path), "2026-11-20"),
             ("claude", "claude-opus-5-5", _cfg(tmp_path), "2026-11-01")]
    for provider, model, cfg, day in cases:
        llm = _llm(provider, tmp_path, guard=hl.ProviderBudget(cfg, today=lambda d=day: d))
        llm.model = model
        with pytest.raises(hl.BudgetExceededError):
            llm.chat(PUBLIC, max_tokens=64)
    assert net.calls == [] and not (tmp_path / "ledger").exists()


def test_n3_glm_pack_expiry_window(tmp_path, offline):
    import datetime as dt
    net = offline(Net("glm"))

    def call(today, expires_on, content):
        cfg = _cfg(tmp_path, expires_on=expires_on)
        return _llm("glm", tmp_path, guard=hl.ProviderBudget(cfg, today=lambda: today)).chat(
            PUBLIC + [{"role": "user", "content": content}], max_tokens=64)
    call("2026-12-31", "2026-12-31", "到期当天")                               # 到期当天仍可用
    assert len(net.calls) == 1
    call("2026-11-01", dt.date(2026, 12, 31), "yaml 不加引号的日期")            # yaml 解析成 date 也认
    assert len(net.calls) == 2
    for today, exp, pat in (("2027-01-01", "2026-12-31", "到期"), ("2026-11-01", "2026/12/31", "无法解析"),
                            ("2026-11-01", "2026-02-30", "无法解析"), ("2026-11-01", "下个月", "无法解析")):
        with pytest.raises(hl.BudgetExceededError, match=pat):
            call(today, exp, f"{today} {exp}")
    assert len(net.calls) == 2
    # 旧格式（只有 tokens 数、没有到期日）也拒绝
    cfg = _cfg(tmp_path)
    cfg["glm"]["packs"]["glm-5.3-flash"] = 15_000_000
    with pytest.raises(hl.BudgetExceededError, match="expires_on"):
        _llm("glm", tmp_path, guard=hl.ProviderBudget(cfg, today=lambda: "2026-11-01")).chat(PUBLIC, max_tokens=64)
    assert len(net.calls) == 2


def test_n3_glm_expiry_uses_beijing_date():
    """到期日按北京时间日期比较：UTC 12-31 20:00 = 北京时间 01-01 04:00，已过期。"""
    cfg = yaml.safe_load((ROOT / "configs/v2/llm_budget.yaml").read_text(encoding="utf-8"))
    cfg["glm"]["packs"]["glm-5.3-flash"]["expires_on"] = "2026-12-31"
    g = hl.ProviderBudget(cfg, ledger_dir=Path("/nonexistent-ledger-dir"), today=lambda: "2026-12-31", today_bj=lambda: "2027-01-01")
    with pytest.raises(hl.BudgetExceededError, match="到期"):
        g.check("glm", "glm-5.3-flash", 10, 10)
    g = hl.ProviderBudget(cfg, ledger_dir=Path("/nonexistent-ledger-dir"))
    assert g.today_bj() == hl.datetime.now(hl.BJ).strftime("%Y-%m-%d")


@pytest.mark.parametrize(("iso", "utc_day", "bj_day"), [
    ("2026-11-02T20:00:00+00:00", "2026-11-02", "2026-11-03"),       # 北京已经是第二天
    ("2026-11-03T15:59:59+00:00", "2026-11-03", "2026-11-03"),       # 北京当天最后一秒
    ("2026-11-03T16:00:00+00:00", "2026-11-03", "2026-11-04"),       # 北京零点
])
def test_default_today_is_utc_date_and_today_bj_is_beijing_date(tmp_path, llm_clock, iso, utc_day, bj_day):
    """不注入时：today 取 UTC 日期（Claude 窗口按账本 utc 日期计），today_bj 取北京日期（GLM 资源包到期日）。
    时钟放在两个日期不同的时刻，两者搞反就失败；固定时钟的缺省时刻两个日期相同，发现不了。"""
    llm_clock(iso)
    g = hl.ProviderBudget(_cfg(tmp_path), ledger_dir=Path("/nonexistent-ledger-dir"))
    assert (g.today(), g.today_bj()) == (utc_day, bj_day)
    only = hl.ProviderBudget(_cfg(tmp_path), ledger_dir=Path("/nonexistent-ledger-dir"), today=lambda: "2026-01-01")
    assert (only.today(), only.today_bj()) == ("2026-01-01", "2026-01-01")     # 只注入 today 时两者取同一个


def test_n4_glm_exactly_full_pack_allowed_one_more_refused(tmp_path):
    """M13：已用 + 本次最坏 恰好等于资源包 → 放行；多 1 token → 拒绝（`>` 不是 `>=`）。"""
    cfg = _cfg(tmp_path)
    (tmp_path / "ledger").mkdir()
    for model, pack in (("glm-5.3-flash", 15_000_000), ("glm-5.3-flashx", 3_000_000)):
        (tmp_path / "ledger" / "old.jsonl").write_text(_ledger_row("glm", model, tokens=pack - 1000), encoding="utf-8")
        g = hl.ProviderBudget(cfg, today=lambda: "2026-11-01")
        assert g.check("glm", model, 600, 400)["worst_tokens"] == 1000
        with pytest.raises(hl.BudgetExceededError, match="资源包"):
            g.check("glm", model, 601, 400)


def test_n4_m11_cache_writes_priced_at_cache_write_rates(tmp_path):
    """M11：cache_creation_input_tokens 按缓存写入价（不是普通输入价）；1 小时档按 1 小时写入价。"""
    b = hl.ProviderBudget(_cfg(tmp_path))
    u = {"input_tokens": 1000, "cache_creation_input_tokens": 2000, "cache_read_input_tokens": 3000, "output_tokens": 100}
    assert b.claude_cost("claude-sonnet-5-5", u) == pytest.approx((1000 * 2.0 + 2000 * 2.5 + 3000 * 0.10 + 100 * 10.0) / 1e6)
    assert b.claude_cost("claude-sonnet-5-5", u) != pytest.approx((3000 * 2.0 + 3000 * 0.10 + 100 * 10.0) / 1e6)
    u1h = {**u, "cache_creation": {"ephemeral_5m_input_tokens": 500, "ephemeral_1h_input_tokens": 1500}}
    assert b.claude_cost("claude-sonnet-5-5", u1h) == pytest.approx(
        (1000 * 2.0 + 500 * 2.5 + 1500 * 4.0 + 3000 * 0.10 + 100 * 10.0) / 1e6)
    # Haiku：缓存写入也计入提示词长度来选档；低档 / 高档写入价
    hu = {"input_tokens": 50_000, "cache_creation_input_tokens": 50_000, "output_tokens": 10}
    assert b.claude_cost("claude-haiku-5-5", hu) == pytest.approx((50_000 * 0.10 + 50_000 * 0.125 + 10 * 0.50) / 1e6)
    hu2 = {**hu, "cache_creation_input_tokens": 50_001}
    assert b.claude_cost("claude-haiku-5-5", hu2) == pytest.approx((50_000 * 0.50 + 50_001 * 0.625 + 10 * 2.50) / 1e6)
    # 预检的最坏：输入按各类输入单价里最高的一档（Sonnet 是 1 小时缓存写入 4 美元）
    assert b.claude_worst("claude-sonnet-5-5", 1000, 100) == pytest.approx((1000 * 4.0 + 100 * 10.0) / 1e6)


def test_n4_m11_ledger_cost_of_cached_write_call(tmp_path, offline):
    """真实路径（替身网络）：返回的 usage 带缓存写入时，账本 cost_usd 按写入价。"""
    data = _reply("claude")
    data["usage"] = {"input_tokens": 100, "output_tokens": 50, "cache_creation_input_tokens": 4000, "cache_read_input_tokens": 0}
    offline(Net("claude", data=data))
    _llm("claude", tmp_path).chat(PUBLIC, max_tokens=64)
    led = [r for r in _rows(tmp_path) if r.get("kind", "call") == "call"][0]
    assert led["cost_usd"] == pytest.approx((100 * 2.0 + 4000 * 2.5 + 50 * 10.0) / 1e6)


# ============================================================================ U16：工具循环（Claude tool_use / GLM OpenAI 兼容）
class ScriptNet(Net):
    """按顺序返回预先写好的响应体；记录每次请求。"""
    def __init__(self, provider, replies):
        super().__init__(provider)
        self.replies = list(replies)

    def __call__(self, url, json=None, timeout=None, headers=None, **kw):
        import copy
        self.calls.append({"url": url, "headers": dict(headers or {}), "body": copy.deepcopy(json), "extra": kw})
        data = self.replies.pop(0)
        return type("R", (), {"status_code": 200, "json": lambda self_: data, "text": ""})()


FINAL = '{"answer": "营收 1,741 亿元", "ticker": "600519.SH"}'
CLAUDE_TOOL_TURN = {"model": "claude-sonnet-5-5", "stop_reason": "tool_use",
                    "content": [{"type": "thinking", "thinking": "先查财报", "signature": "sig-abc"},
                                {"type": "text", "text": "我先查一下。"},
                                {"type": "tool_use", "id": "toolu_01", "name": "lookup", "input": {"ticker": "600519.SH", "n": 2}}],
                    "usage": {"input_tokens": 500, "output_tokens": 60}}
CLAUDE_FINAL = {"model": "claude-sonnet-5-5", "stop_reason": "end_turn", "content": [{"type": "text", "text": FINAL}],
                "usage": {"input_tokens": 800, "output_tokens": 40}}
GLM_TOOL_TURN = {"model": "glm-5.3-flash", "usage": {"prompt_tokens": 500, "completion_tokens": 60, "total_tokens": 560},
                 "choices": [{"finish_reason": "tool_calls", "message": {
                     "role": "assistant", "content": "", "reasoning_content": "先查财报",
                     "tool_calls": [{"id": "call_01", "type": "function", "index": 0,
                                     "function": {"name": "lookup", "arguments": '{"ticker": "600519.SH", "n": 2}'}}]}}]}
GLM_FINAL = {"model": "glm-5.3-flash", "usage": {"prompt_tokens": 800, "completion_tokens": 40, "total_tokens": 840},
             "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": FINAL, "reasoning_content": "好"}}]}


def _role():
    from pydantic import BaseModel

    from quantmind.line_a.harness.loop import RoleSpec, Tool

    class Out(BaseModel):
        answer: str
        ticker: str
    seen = []

    def lookup(ticker: str, n: int = 1):
        seen.append((ticker, n))
        return {"evidence_id": "tushare:income:600519.SH:20251231:20260328", "revenue": 1.741e11}
    tool = Tool("lookup", "按代码取财报", {"type": "object", "properties": {"ticker": {"type": "string"}, "n": {"type": "integer"}},
                                         "required": ["ticker"]}, lookup)
    return RoleSpec("A1", "你是 A 股投研助手。", [tool], Out, max_steps=4, thinking="high", max_tokens=2048), seen


@pytest.mark.parametrize("provider", ["glm", "claude"])
def test_u16_tool_loop_runs_through_run_role(provider, tmp_path, offline):
    """harness.loop.run_role 原样跑两轮：模型调工具 → 工具结果回传 → 最终 JSON。每一轮都过预算（占额 + 结算）与私密检查。"""
    from quantmind.line_a.harness.loop import DATA_NOTICE, run_role
    replies = [CLAUDE_TOOL_TURN, CLAUDE_FINAL] if provider == "claude" else [GLM_TOOL_TURN, GLM_FINAL]
    net = offline(ScriptNet(provider, replies))
    role, seen = _role()
    rec = run_role(_llm(provider, tmp_path), role, "贵州茅台 2025 年报营收是多少？", meta={"ticker": "600519.SH"})
    assert rec.status == "ok" and rec.output == {"answer": "营收 1,741 亿元", "ticker": "600519.SH"}
    assert seen == [("600519.SH", 2)] and "tushare:income:600519.SH:20251231:20260328" in rec.evidence
    assert len(net.calls) == 2
    b1, b2 = net.calls[0]["body"], net.calls[1]["body"]
    if provider == "claude":
        assert b1["tools"] == [{"name": "lookup", "description": "按代码取财报", "input_schema": role.tools[0].parameters}]
        assert b1["messages"] == [{"role": "user", "content": "贵州茅台 2025 年报营收是多少？"}] and "JSON Schema" in b1["system"]
        m = b2["messages"]
        assert [x["role"] for x in m] == ["user", "assistant", "user"]
        assert m[1]["content"] == CLAUDE_TOOL_TURN["content"]                 # 原样带回，含 thinking 块与签名
        assert len(m[2]["content"]) == 1 and m[2]["content"][0]["type"] == "tool_result"
        assert m[2]["content"][0]["tool_use_id"] == "toolu_01" and m[2]["content"][0]["content"].startswith(DATA_NOTICE)
        assert hl.CLAUDE_BLOCKS_KEY not in json.dumps(b2["messages"][2], ensure_ascii=False)
    else:
        assert b1["tools"] == [role.tools[0].spec()]
        m = b2["messages"]
        assert [x["role"] for x in m] == ["system", "user", "assistant", "tool"]
        assert m[2] == {"role": "assistant", "content": "", "tool_calls": GLM_TOOL_TURN["choices"][0]["message"]["tool_calls"]}
        assert "reasoning_content" not in json.dumps(m, ensure_ascii=False)          # 非标准字段不发
        assert m[3]["tool_call_id"] == "call_01" and m[3]["content"].startswith(DATA_NOTICE)
    rows = _rows(tmp_path)
    assert len([r for r in rows if r.get("kind") == "reserve"]) == 2
    assert len([r for r in rows if r.get("kind", "call") == "call" and r.get("reservation")]) == 2
    assert [s["finish"] for s in rec.steps] == ["tool_calls", "stop"]


@pytest.mark.parametrize("provider", ["glm", "claude"])
def test_u16_tool_result_with_private_marker_refused(provider, tmp_path, offline):
    """工具结果里出现私密标记：下一轮发送前 assert_public 拒绝（工具循环也只发公开材料）。"""
    from quantmind.line_a.harness.loop import run_role
    replies = [CLAUDE_TOOL_TURN, CLAUDE_FINAL] if provider == "claude" else [GLM_TOOL_TURN, GLM_FINAL]
    net = offline(ScriptNet(provider, replies))
    role, _ = _role()
    role.tools[0].fn = lambda ticker, n=1: {"note": "我的持仓 3700 股"}
    with pytest.raises(hl.PrivateContentError):
        run_role(_llm(provider, tmp_path), role, "贵州茅台 2025 年报营收是多少？")
    assert len(net.calls) == 1


def test_u16_claude_message_conversion_rules():
    msgs = [{"role": "system", "content": "S"},
            {"role": "user", "content": "问题"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "t1", "type": "function", "function": {"name": "a", "arguments": '{"x": 1}'}},
                {"id": "t2", "type": "function", "function": {"name": "b", "arguments": "不是 JSON"}}]},
            {"role": "tool", "tool_call_id": "t1", "content": "r1"},
            {"role": "tool", "tool_call_id": "t2", "content": "r2"},
            {"role": "user", "content": "工具预算已用完"},
            {"role": "assistant", "content": ""},                              # 空回答：不发送
            {"role": "user", "content": "请只输出 JSON"}]
    out = hl._claude_messages(msgs)
    assert out == [
        {"role": "user", "content": "问题"},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "a", "input": {"x": 1}},
                                          {"type": "tool_use", "id": "t2", "name": "b", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "r1"},
                                     {"type": "tool_result", "tool_use_id": "t2", "content": "r2"},
                                     {"type": "text", "text": "工具预算已用完"},
                                     {"type": "text", "text": "请只输出 JSON"}]}]
    # 纯文字多轮（A1 单次调用的补充轮）：字符串内容，与 U9 相同
    plain = [{"role": "system", "content": "S"}, {"role": "user", "content": "q"},
             {"role": "assistant", "content": "{}", "reasoning_content": "想"}, {"role": "user", "content": "补上"}]
    assert hl._claude_messages(plain) == [{"role": "user", "content": "q"}, {"role": "assistant", "content": "{}"},
                                          {"role": "user", "content": "补上"}]
    # 文字在 tool_result 之前进了同一条 user 消息：tool_result 仍排在前面（Messages API 的要求）
    odd = [{"role": "user", "content": "q"},
           {"role": "assistant", "content": "", "tool_calls": [{"id": "t1", "type": "function", "function": {"name": "a", "arguments": "{}"}}]},
           {"role": "user", "content": "提示"}, {"role": "tool", "tool_call_id": "t1", "content": "r1"}]
    assert hl._claude_messages(odd)[2]["content"] == [{"type": "tool_result", "tool_use_id": "t1", "content": "r1"},
                                                      {"type": "text", "text": "提示"}]
    with pytest.raises(NotImplementedError):
        hl._claude_messages([{"role": "function", "content": "x"}])


def test_u16_plain_text_request_bodies_unchanged_from_u9(tmp_path):
    """纯文本消息的请求体与 U9 相同（U9 冒烟与缓存的请求哈希不变）。"""
    for provider in ("glm", "claude"):
        llm = _llm(provider, tmp_path)
        body = llm._body(PUBLIC, None, False, 256)
        if provider == "claude":
            assert body == {"model": MODEL["claude"], "max_tokens": 256, "system": PUBLIC[0]["content"],
                            "messages": [{"role": "user", "content": PUBLIC[1]["content"]}]}
        else:
            assert body == {"model": MODEL["glm"], "messages": PUBLIC, "max_tokens": 256, "stream": False}


def test_u16_claude_finish_reason_mapped(tmp_path, offline):
    """Claude 的 stop_reason 换成上层认得的 finish_reason：max_tokens → length（loop 据此提示缩短输出）。"""
    data = _reply("claude")
    data["stop_reason"] = "max_tokens"
    offline(Net("claude", data=data))
    assert _llm("claude", tmp_path).chat(PUBLIC, max_tokens=64).finish_reason == "length"


@pytest.mark.parametrize("provider", ["claude", "glm"])
@pytest.mark.parametrize("usage", [None, {}, {"input_tokens": 10}, {"output_tokens": "5", "input_tokens": 1},
                                   {"prompt_tokens": 10}, {"total_tokens": -1}, "garbage"])
def test_u16_n1_missing_usage_settles_at_worst_not_zero(provider, usage, tmp_path, offline):
    """U16 Judge N1：200 但没有完整的用量（或返回体不是 JSON）时，这次调用按占额的最坏值结算，不按 0；meta 标 usage_missing。"""
    data = _reply(provider)
    if usage is None:
        data.pop("usage")
    else:
        data["usage"] = usage
    offline(Net(provider, data=data))
    g = hl.ProviderBudget(_cfg(tmp_path), today=lambda: "2026-11-01")
    _llm(provider, tmp_path, guard=g).chat(PUBLIC, max_tokens=256)
    rows = _rows(tmp_path)
    res = [r for r in rows if r.get("kind") == "reserve"]
    call = [r for r in rows if r.get("kind", "call") == "call"][0]
    assert call["meta"].get("usage_missing") is True and call["reservation"] == res[0]["reservation"]
    if provider == "claude":
        assert call["cost_usd"] == pytest.approx(res[0]["worst_usd"]) and g.claude_spent() == pytest.approx(res[0]["worst_usd"])
    else:
        assert call["tokens"] == res[0]["worst_tokens"] and g.glm_used(MODEL["glm"]) == res[0]["worst_tokens"]


def test_u16_n1_non_json_200_claude_settles_at_worst(tmp_path, offline, monkeypatch):
    """返回 200 但正文不是 JSON（_post 包成 error 对象）：Claude 侧没有 usage → 按最坏结算。"""
    class R:
        status_code, text = 200, "<html>gateway</html>"

        def json(self):
            raise ValueError("not json")
    offline(Net("claude"))
    monkeypatch.setattr(httpx, "post", lambda *a, **k: R())
    g = hl.ProviderBudget(_cfg(tmp_path), today=lambda: "2026-11-01")
    _llm("claude", tmp_path, guard=g).chat(PUBLIC, max_tokens=256)
    worst = [r for r in _rows(tmp_path) if r.get("kind") == "reserve"][0]["worst_usd"]
    assert g.claude_spent() == pytest.approx(worst) and worst > 0


def test_u16_n1_complete_usage_still_settles_actual(tmp_path, offline):
    offline(Net("glm"))
    g = hl.ProviderBudget(_cfg(tmp_path), today=lambda: "2026-11-01")
    _llm("glm", tmp_path, guard=g).chat(PUBLIC, max_tokens=256)
    call = [r for r in _rows(tmp_path) if r.get("kind", "call") == "call"][0]
    assert call["tokens"] == 1200 and "usage_missing" not in call["meta"]
