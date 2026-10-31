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


TEST_EXPIRES_ON = "2026-12-31"          # 测试用的资源包到期日（真实 yaml 里是 null = 未登记，见 test_shipped_glm_packs_unregistered_refuse）


def _cfg(tmp_path, expires_on: str | None = TEST_EXPIRES_ON) -> dict:
    cfg = yaml.safe_load((ROOT / "configs/v2/llm_budget.yaml").read_text(encoding="utf-8"))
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


# 预算边界：剩余额度够一次最坏、不够两次最坏；一次结算（按实际用量）后剩余额度又够一次最坏
EDGE = {"claude": {"prefill": {"cost_usd": 79.5}, "max_tokens": 40_000},          # 最坏 ≈ 0.40 美元/次，剩 0.5
        "glm": {"prefill": {"tokens": 15_000_000 - 4_000}, "max_tokens": 2_000}}  # 最坏 ≈ 2,400 tokens/次，剩 4,000


def _prefill(tmp_path, provider):
    (tmp_path / "ledger").mkdir(exist_ok=True)
    (tmp_path / "ledger" / "old.jsonl").write_text(_ledger_row(provider, MODEL[provider], **EDGE[provider]["prefill"]),
                                                   encoding="utf-8")


def _rows(tmp_path):
    out = []
    for p in sorted((tmp_path / "ledger").glob("*.jsonl")):
        out += [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
    return out


@pytest.mark.parametrize("provider", ["glm", "claude"])
def test_n1_two_threads_at_budget_edge_at_most_one_passes(provider, tmp_path, offline):
    import threading
    _prefill(tmp_path, provider)
    net = offline(SlowNet(provider))
    mt = EDGE[provider]["max_tokens"]
    # 单独一次的最坏在额度内，两次合计超出
    g = hl.ProviderBudget(_cfg(tmp_path), today=lambda: "2026-11-01")
    one = g.check(provider, MODEL[provider], len(hl.canonical(_llm(provider, tmp_path)._body(PUBLIC, None, False, mt)).encode()) + 16, mt)
    assert one
    barrier, out = threading.Barrier(2), []

    def run(i):
        llm = _llm(provider, tmp_path)
        barrier.wait()
        try:
            llm.chat(PUBLIC + [{"role": "user", "content": f"并发 {i}"}], max_tokens=mt)
            out.append("ok")
        except hl.BudgetExceededError:
            out.append("refused")
    ts = [threading.Thread(target=run, args=(i,)) for i in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    assert sorted(out) == ["ok", "refused"] and len(net.calls) == 1
    rows = _rows(tmp_path)
    res = [r for r in rows if r.get("kind") == "reserve"]
    assert len(res) == 1                                                           # 被拒的那次连占额都没有写
    call = [r for r in rows if r.get("kind", "call") == "call" and r.get("reservation")]
    assert len(call) == 1 and call[0]["reservation"] == res[0]["reservation"]      # 结算
    # 结算后按实际用量计（不再按最坏）：再来一次最坏仍在额度内，放行
    _llm(provider, tmp_path).chat(PUBLIC + [{"role": "user", "content": "结算之后"}], max_tokens=mt)
    assert len(net.calls) == 2


def _proc_call(ledger_root, provider, i, barrier, q):
    tmp_path = Path(ledger_root)
    llm = _llm(provider, tmp_path)
    barrier.wait()
    try:
        llm.chat(PUBLIC + [{"role": "user", "content": f"多进程 {i}"}], max_tokens=EDGE[provider]["max_tokens"])
        q.put("ok")
    except hl.BudgetExceededError:
        q.put("refused")
    except Exception as e:  # noqa: BLE001
        q.put(f"error {type(e).__name__}")


@pytest.mark.parametrize("provider", ["glm", "claude"])
def test_n1_two_processes_at_budget_edge_at_most_one_passes(provider, tmp_path, offline):
    """两个进程（fork，各有自己的进程内锁）同时调用：只有账本目录的 fcntl.flock 能串起来。"""
    import multiprocessing as mp
    _prefill(tmp_path, provider)
    offline(SlowNet(provider))                       # fork 后子进程继承替身网络与禁网
    ctx = mp.get_context("fork")
    barrier, q = ctx.Barrier(2), ctx.Queue()
    ps = [ctx.Process(target=_proc_call, args=(str(tmp_path), provider, i, barrier, q)) for i in range(2)]
    for p in ps:
        p.start()
    for p in ps:
        p.join(60)
    out = sorted(q.get(timeout=5) for _ in ps)
    assert out == ["ok", "refused"], out
    rows = _rows(tmp_path)
    assert len([r for r in rows if r.get("kind") == "reserve"]) == 1
    assert len([r for r in rows if r.get("kind", "call") == "call" and r.get("status") == 200 and r.get("reservation")]) == 1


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
}


# Claude 计费行缺 utc / 缺 cost_usd 只在算 Claude 已用时拒绝（GLM 按 tokens 计，不看这两项），其余对两个提供方都拒绝
N2_CASES = [(p, b) for b in sorted(BAD_ROWS) for p in ("glm", "claude")
            if not (p == "glm" and b in ("utc_missing", "cost_missing"))]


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


def test_n3_shipped_glm_packs_unregistered_refuse(tmp_path, offline):
    """仓库里的 llm_budget.yaml：资源包到期日未登记（null）→ 一律拒绝，提示去智谱后台确认。"""
    raw = yaml.safe_load((ROOT / "configs/v2/llm_budget.yaml").read_text(encoding="utf-8"))
    assert set(raw["glm"]["packs"]) == {"glm-5.3-flash", "glm-5.3-flashx"}
    assert all(p == {"tokens": p["tokens"], "expires_on": None} for p in raw["glm"]["packs"].values())
    net = offline(Net("glm"))
    for model in raw["glm"]["packs"]:
        g = hl.ProviderBudget(_cfg(tmp_path, expires_on=None), today=lambda: "2026-11-01")
        llm = _llm("glm", tmp_path, guard=g)
        llm.model = model
        with pytest.raises(hl.BudgetExceededError, match="请在智谱后台确认资源包到期日并登记"):
            llm.chat(PUBLIC, max_tokens=64)
    assert net.calls == []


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
