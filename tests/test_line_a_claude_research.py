"""U23：DeepSeek 不通时的 Claude 临时研究。不联网、不调用模型，账本、数据根都在临时目录。"""
from __future__ import annotations

import importlib.util
import json
import sys
import threading
import time
from pathlib import Path

import httpx
import pandas as pd
import pytest

from quantmind.line_a import claude_research as cr
from quantmind.line_a import f6_research as f6
from quantmind.line_a.harness import claude_llm as cl
from quantmind.line_a.harness.claude_llm import ClaudeBudget, ClaudeLLM, DailyCapExceeded, RunGate
from quantmind.line_a.harness.llm import BudgetExceededError, PrivateContentError, TLSInterceptionError
from quantmind.line_a.harness.loop import RoleSpec, Tool, run_role
from quantmind.line_a.harness.roles import RoleOutput

QMV2_LLM = Path("/home/lenovo/projects/qmv2-integration/quantmind/line_a/harness/llm.py")
MODEL = cr.MODEL
AS_OF = "20261105"
TODAY = "2026-11-05"
KEY = "sk-test-not-a-real-key-0123456789"


def _cfg(tmp: Path) -> dict:
    """价格与 configs/v2/llm_budget.yaml 相同，目录全在临时目录。"""
    return {"ledger_dir": str(tmp / "u16_ledger"), "cache_dir": str(tmp / "u16_cache"),
            "claude": {"cap_usd": 80.0, "window": {"start": "2026-10-31", "end": "2026-11-14"},
                       "models": {MODEL: {"tiers": [
                           {"max_prompt_tokens": 100000, "input": 0.10, "cache_write_5m": 0.125, "cache_write_1h": 0.20, "cache_read": 0.01, "output": 0.50},
                           {"max_prompt_tokens": None, "input": 0.50, "cache_write_5m": 0.625, "cache_write_1h": 1.0, "cache_read": 0.05, "output": 2.50}]}}},
            cl.BUCKET: {"cap_usd": 20.0, "window": {"start": "2026-11-01", "end": "2026-11-30"},
                        "ledger_dir": str(tmp / "ledger"), "cache_dir": str(tmp / "cache")},
            "claude_global": {"cap_usd": 100.0, "buckets": ["claude", cl.BUCKET]}}


def _budget(tmp: Path, today: str = TODAY, cfg: dict | None = None) -> ClaudeBudget:
    return ClaudeBudget(cfg or _cfg(tmp), today=lambda: today, poll_s=0.005)


def _gate(cap: float = 0.5, as_of: str = AS_OF) -> RunGate:
    return RunGate(as_of, cap, time.time() + 30)


def _llm(budget: ClaudeBudget, gate: RunGate, transport, **kw) -> ClaudeLLM:
    return ClaudeLLM(model=MODEL, budget=budget, gate=gate, transport=transport, **kw)


def _reply(text: str = '{"ok": 1}', *, i: int = 100, o: int = 50, cr_: int = 0, cw: int = 0, stop: str = "end_turn", blocks=None) -> tuple[int, dict]:
    return 200, {"model": MODEL + "-x", "stop_reason": stop, "content": blocks or [{"type": "text", "text": text}],
                 "usage": {"input_tokens": i, "output_tokens": o, "cache_read_input_tokens": cr_, "cache_creation_input_tokens": cw}}


MSGS = [{"role": "system", "content": "系统提示"}, {"role": "user", "content": "研究对象：600000.SH"}]


# ---------------------------------------------------------------------------- 缓存臂请求体
def test_request_body_cache_arm_first_step():
    b = cl.add_cache_markers({"model": MODEL, "max_tokens": 32000, "messages": cl.claude_messages(MSGS), "system": "系统提示",
                              "output_config": {"effort": "high"}})
    assert b["system"] == [{"type": "text", "text": "系统提示", "cache_control": {"type": "ephemeral"}}]
    assert b["messages"] == [{"role": "user", "content": [{"type": "text", "text": "研究对象：600000.SH", "cache_control": {"type": "ephemeral"}}]}]
    assert b["output_config"] == {"effort": "high"} and "stream" not in b and "thinking" not in b


def test_request_body_tool_loop_keeps_thinking_block_and_marks_last(tmp_path):
    """第 2 步：thinking 块和签名原样带回，tool_result 在前，标记只有两个，缓存前缀不变。"""
    seen = []
    blocks = [{"type": "thinking", "thinking": "想一想", "signature": "sig"},
              {"type": "tool_use", "id": "toolu_1", "name": "get", "input": {"ticker": "600000.SH"}}]

    def transport(url, headers, body):
        seen.append(body)
        if len(seen) == 1:
            return _reply(blocks=blocks, stop="tool_use")
        return _reply('{"ticker": "600000.SH", "as_of": "20261105", "claims": []}')
    role = RoleSpec("A9", "系统", [Tool("get", "取数", {"type": "object", "properties": {"ticker": {"type": "string"}}, "required": ["ticker"]},
                                        lambda ticker: {"v": 1})], RoleOutput)
    rec = run_role(_llm(_budget(tmp_path), _gate(), transport), role, "任务")
    assert rec.status == "ok" and len(seen) == 2
    m = seen[1]["messages"]
    assert [x["role"] for x in m] == ["user", "assistant", "user"]
    assert m[1]["content"] == blocks                                    # 原样，含签名，没有 cache_control
    assert m[2]["content"][-1]["type"] == "tool_result" and m[2]["content"][-1]["cache_control"] == {"type": "ephemeral"}
    assert json.dumps(seen[1]).count("cache_control") == 2
    assert seen[1]["system"] == seen[0]["system"] and seen[1]["tools"] == seen[0]["tools"]
    assert seen[0]["tools"][0]["name"] == "get" and "input_schema" in seen[0]["tools"][0]
    assert seen[0]["output_config"] == {"effort": "high"} and seen[0]["model"] == MODEL and seen[0]["max_tokens"] == 8192


def test_json_mode_and_max_tokens_floor(tmp_path):
    seen = []
    llm = _llm(_budget(tmp_path), _gate(), lambda u, h, b: (seen.append(b) or _reply()), min_max_tokens=8000)
    llm.chat(MSGS, schema={"type": "object"}, thinking=None, max_tokens=3000)
    assert seen[0]["max_tokens"] == 8000 and seen[0]["output_config"] == {"effort": "high"}
    assert seen[0]["system"][0]["text"].endswith("只输出一个 JSON 对象，不要输出其他文字。")


# ---------------------------------------------------------------------------- 与 qmv2 对读
@pytest.fixture(scope="module")
def qmv2():
    if not QMV2_LLM.exists():
        pytest.skip("没有 qmv2-integration 工作树，跳过对读")
    spec = importlib.util.spec_from_file_location("u23_qmv2_llm", QMV2_LLM)
    m = importlib.util.module_from_spec(spec)
    sys.modules["u23_qmv2_llm"] = m
    spec.loader.exec_module(m)
    return m


def test_body_matches_qmv2_external_llm(tmp_path, qmv2):
    tc = [{"id": "t1", "type": "function", "function": {"name": "get", "arguments": '{"ticker": "600000.SH"}'}}]
    msgs = [*MSGS, {"role": "assistant", "content": "", "tool_calls": tc}, {"role": "tool", "tool_call_id": "t1", "content": "数据"},
            {"role": "tool", "tool_call_id": "t2", "content": "数据2"}, {"role": "user", "content": "工具预算已用完"}]
    tools = [{"type": "function", "function": {"name": "get", "description": "取数", "parameters": {"type": "object"}}}]
    ext = qmv2.ExternalLLM(model=MODEL, provider="claude", effort="high", effort_policy="strict")
    want = ext._body(msgs, tools, False, 32000, ext._effort(None))
    got = _llm(_budget(tmp_path), _gate(), None, cache_markers=False).body(msgs, tools, False, 32000)
    assert qmv2.canonical(got) == qmv2.canonical(want)
    assert qmv2.canonical(_llm(_budget(tmp_path), _gate(), None, cache_markers=False).body(MSGS, None, True, 4000)) == \
        qmv2.canonical(ext._body(MSGS, None, True, 4000, ext._effort(None)))


def test_ledger_readable_by_qmv2_provider_budget(tmp_path, qmv2):
    """qmv2 ProviderBudget 读我们写的账本：累计相同，占额结算相同，费用和最坏值的算法相同。"""
    cfg = _cfg(tmp_path)
    b = _budget(tmp_path, cfg=cfg)
    pb = qmv2.ProviderBudget(cfg, bucket=cl.BUCKET, today=lambda: TODAY)
    assert pb.ledger_dir == b.ledger_dir
    llm = _llm(b, _gate(), lambda u, h, body: _reply(i=10, o=min(20000, body["max_tokens"]), cr_=30, cw=5))
    llm.chat(MSGS)
    llm.chat([*MSGS, {"role": "user", "content": "第二次"}], max_tokens=100)
    with cl._budget_lock(b.ledger_dir):
        ours = cl._spent(b.ledger_dir, cfg[cl.BUCKET]["window"])
    assert pb.claude_spent() == pytest.approx(ours) and ours > 0
    assert len(pb.rows("claude")) == 2 and pb._entries("claude")[1] == []
    u = {"input_tokens": 7, "output_tokens": 9, "cache_read_input_tokens": 200000, "cache_creation_input_tokens": 5}
    assert b.cost(MODEL, u) == pb.claude_cost(MODEL, u)
    for n in (1000, 99999, 150000):
        assert b.worst(MODEL, n, 32000) == pb.claude_worst(MODEL, n, 32000)
    # 未结算的占额：qmv2 按 worst_usd 计
    r = b.reserve(MODEL, 1000, 32000, b.ledger_path(MODEL), _gate())
    assert pb.claude_spent() == pytest.approx(ours + r["worst_usd"])
    # qmv2 账本里已有的行（U22 的格式）我们也读得下
    pb.reserve("claude", MODEL, 1000, 100, pb.ledger_dir / "u22_HH.jsonl")
    b.check(MODEL, 1000, 100)
    assert pb.owns(b.ledger_path(MODEL)) and b.ledger_path(MODEL).name == f"prod_research_{MODEL}.jsonl"


def test_only_our_bucket_is_written(tmp_path):
    cfg = _cfg(tmp_path)
    (tmp_path / "u16_ledger").mkdir()
    (tmp_path / "u16_ledger/x.jsonl").write_text(json.dumps({"utc": "2026-11-02T00:00:00+00:00", "provider": "claude", "status": 200, "cost_usd": 5.0}) + "\n")
    before = (tmp_path / "u16_ledger/x.jsonl").read_bytes()
    _llm(_budget(tmp_path, cfg=cfg), _gate(), lambda u, h, b: _reply()).chat(MSGS)
    assert (tmp_path / "u16_ledger/x.jsonl").read_bytes() == before
    assert sorted(p.name for p in (tmp_path / "u16_ledger").glob("*.jsonl")) == ["x.jsonl"]
    assert (tmp_path / "ledger" / f"prod_research_{MODEL}.jsonl").exists()


# ---------------------------------------------------------------------------- 美元日上限
def _hammer(llm: ClaudeLLM, n_threads: int, per_thread: int) -> list[str]:
    errs: list[str] = []

    def work(k: int) -> None:
        for i in range(per_thread):
            try:
                llm.chat([*MSGS, {"role": "user", "content": f"线程 {k} 第 {i} 次"}], max_tokens=100000)
            except BudgetExceededError as e:
                errs.append(type(e).__name__)
                return
    ts = [threading.Thread(target=work, args=(k,)) for k in range(n_threads)]
    [t.start() for t in ts]
    [t.join(30) for t in ts]
    assert not any(t.is_alive() for t in ts)
    return errs


def test_daily_cap_not_exceeded_under_four_workers(tmp_path):
    """每次实际花费接近占额：4 个线程同时发，累计永远不超，到线后不再发送。"""
    b = _budget(tmp_path)
    gate = _gate(0.5)
    lock, peak, sends = threading.Lock(), [0.0], [0]

    def transport(url, headers, body):
        with lock:
            sends[0] += 1
        peak[0] = max(peak[0], b.daily_spent(AS_OF))             # 发送的这一刻：已结算 + 全部占额
        time.sleep(0.01)
        return _reply(i=10, o=100000)                            # 0.05 美元
    errs = _hammer(_llm(b, gate, transport), 4, 40)
    settled, foreign, own = b.daily_state(AS_OF)
    assert settled <= 0.5 and foreign == 0 and own == 0
    assert peak[0] <= 0.5 + 1e-9 and sends[0] >= 8
    assert sends[0] == len([r for r in cl._entries(b.ledger_dir)[0]])
    assert errs and set(errs) <= {"DailyCapExceeded", "BudgetExceededError"} and gate.stop_reason
    n = sends[0]
    with pytest.raises(BudgetExceededError):                     # 粘性：之后不再发
        _llm(b, gate, transport).chat([*MSGS, {"role": "user", "content": "再来"}])
    assert sends[0] == n


def test_reservations_wait_instead_of_stopping_early(tmp_path):
    """占额远大于实际花费时，不因为并发占额提前停：等结算后继续，同时在途的占额合计不超线。"""
    b = _budget(tmp_path)
    gate = _gate(0.12)                                           # 每次占额约 0.05，只放得下 2 个在途
    lock, cur, peak = threading.Lock(), [0], [0]

    def transport(url, headers, body):
        with lock:
            cur[0] += 1
            peak[0] = max(peak[0], cur[0])
        time.sleep(0.01)
        with lock:
            cur[0] -= 1
        return _reply(i=10, o=10)
    errs = _hammer(_llm(b, gate, transport), 4, 10)
    assert errs == [] and gate.stop_reason is None and peak[0] <= 2
    assert len(cl._entries(b.ledger_dir)[0]) == 40


def test_daily_worst_is_usable_where_qmv2_worst_is_not(tmp_path):
    b = _budget(tmp_path)
    assert b.worst(MODEL, 150_000, 32000) > 0.20                 # qmv2 口径：字节当 token，落到第二档
    assert b.daily_worst(MODEL, 150_000, 32000) == pytest.approx((75_000 * 0.125 + 32000 * 0.5) / 1e6)


def test_daily_cap_spans_runs_and_counts_crashed_reservations(tmp_path):
    b = _budget(tmp_path)
    _llm(b, _gate(), lambda u, h, body: _reply(i=10, o=400000)).chat(MSGS, max_tokens=500000)   # 0.20 美元
    b2 = _budget(tmp_path)                                       # 新进程，同一天
    r = b2.reserve(MODEL, 100, 400000, b2.ledger_path(MODEL), _gate())   # 崩溃：占额留着
    b3 = _budget(tmp_path)
    assert b3.daily_state(AS_OF)[1] == pytest.approx(r["daily_worst_usd"])
    with pytest.raises(DailyCapExceeded):
        b3.reserve(MODEL, 100, 300000, b3.ledger_path(MODEL), _gate())     # 0.20 + 0.20 + 0.15 > 0.5


def test_daily_cap_as_of_and_utc_day_are_union(tmp_path):
    b = _budget(tmp_path)
    b.append(b.ledger_path(MODEL), {"utc": f"{TODAY}T01:00:00+00:00", "provider": "claude", "status": 200, "cost_usd": 0.4, "tag": cl.TAG, "as_of": "20261104"})
    b.append(b.ledger_path(MODEL), {"utc": "2026-11-04T23:00:00+00:00", "provider": "claude", "status": 200, "cost_usd": 0.05, "tag": cl.TAG, "as_of": AS_OF})
    b.append(b.ledger_path(MODEL), {"utc": "2026-11-04T23:00:00+00:00", "provider": "claude", "status": 200, "cost_usd": 3.0, "tag": cl.TAG, "as_of": "20261103"})
    b.append(b.ledger_path(MODEL), {"utc": f"{TODAY}T02:00:00+00:00", "provider": "claude", "status": 200, "cost_usd": 3.0})   # 实验账本：不算日上限
    assert b.daily_state(AS_OF)[0] == pytest.approx(0.45)


def test_cached_hit_costs_nothing_and_skips_reserve(tmp_path):
    n = [0]

    def t(u, h, b):
        n[0] += 1
        return _reply()
    b = _budget(tmp_path)
    llm = _llm(b, _gate(), t, cache_dir=tmp_path / "c")
    assert not llm.chat(MSGS).cached
    spent = b.daily_spent(AS_OF)
    assert llm.chat(MSGS).cached and n[0] == 1 and b.daily_spent(AS_OF) == spent


# ---------------------------------------------------------------------------- fail-closed
@pytest.mark.parametrize("line", ["not json", '{"provider": "claude", "utc": "2026-11-05T00:00:00", "status": 200, "cost_usd": NaN}',
                                  '{"provider": "x", "utc": "2026-11-05T00:00:00", "cost_usd": 1}',
                                  '{"provider": "claude", "utc": "bad", "cost_usd": 1}',
                                  '{"provider": "claude", "utc": "2026-11-05T00:00:00", "cost_usd": -1}',
                                  '{"provider": "claude", "utc": "2026-11-05T00:00:00", "kind": "reserve"}'])
def test_corrupt_ledger_no_send(tmp_path, line):
    (tmp_path / "ledger").mkdir()
    (tmp_path / "ledger/u22_HH.jsonl").write_text(line + "\n")
    sends = []
    gate = _gate()
    with pytest.raises(BudgetExceededError):
        _llm(_budget(tmp_path), gate, lambda *a: sends.append(1)).chat(MSGS)
    assert sends == [] and gate.stop_reason


def test_window_closed_no_send(tmp_path):
    sends = []
    with pytest.raises(BudgetExceededError, match="窗口"):
        _llm(_budget(tmp_path, today="2026-12-01"), _gate(), lambda *a: sends.append(1)).chat(MSGS)
    assert sends == []


def test_bucket_and_global_caps(tmp_path):
    cfg = _cfg(tmp_path)
    cfg[cl.BUCKET]["cap_usd"] = 0.01
    with pytest.raises(BudgetExceededError, match="上限"):
        _llm(_budget(tmp_path, cfg=cfg), _gate(), lambda *a: pytest.fail("不该发送")).chat(MSGS, max_tokens=100000)
    cfg = _cfg(tmp_path)
    cfg["claude_global"]["cap_usd"] = 0.0
    with pytest.raises(BudgetExceededError, match="全局"):
        _llm(_budget(tmp_path, cfg=cfg), _gate(), lambda *a: pytest.fail("不该发送")).chat(MSGS)
    cfg = _cfg(tmp_path)
    del cfg["claude_global"]
    with pytest.raises(BudgetExceededError):
        _llm(_budget(tmp_path, cfg=cfg), _gate(), lambda *a: pytest.fail("不该发送")).chat(MSGS)


def test_deadline_no_send(tmp_path):
    gate = RunGate(AS_OF, 0.5, time.time() - 1)
    with pytest.raises(BudgetExceededError):
        _llm(_budget(tmp_path), gate, lambda *a: pytest.fail("不该发送")).chat(MSGS)
    assert "截止" in gate.stop_reason


def test_constructor_refuses_missing_budget(tmp_path):
    with pytest.raises(BudgetExceededError):
        ClaudeLLM(model=MODEL)
    cfg = _cfg(tmp_path)
    cfg[cl.BUCKET]["ledger_dir"] = cfg["ledger_dir"]
    with pytest.raises(BudgetExceededError):
        ClaudeBudget(cfg)


def test_http_error_releases_and_timeout_keeps_reservation(tmp_path):
    b = _budget(tmp_path)
    with pytest.raises(RuntimeError, match="HTTP 400"):
        _llm(b, _gate(), lambda *a: (400, {"error": {"message": "bad"}})).chat(MSGS)
    assert b.daily_spent(AS_OF) == 0

    def boom(*a):
        raise RuntimeError("read timeout")
    with pytest.raises(RuntimeError):
        _llm(b, _gate(), boom).chat(MSGS)
    assert b.daily_state(AS_OF)[2] > 0                           # 结果不明：继续按占额计


def test_usage_missing_settles_at_worst(tmp_path):
    b = _budget(tmp_path)
    _llm(b, _gate(), lambda *a: (200, {"content": [{"type": "text", "text": "x"}], "stop_reason": "end_turn"})).chat(MSGS)
    rows = cl._entries(b.ledger_dir)[0]
    assert rows[0]["cost_usd"] == pytest.approx(rows[0]["pre_check"]["worst_usd"]) and rows[0]["meta"]["usage_missing"]


# ---------------------------------------------------------------------------- 隐私、密钥、TLS
@pytest.mark.parametrize("bad", ["账户规模 1000 万", "我的持仓", "formal_plan", '{"equity": 1}', '{"cash": 2}', "aum_1e7",
                                 "next_rebalance", "orders_next_open", "/home/x/.local/share/quantmind/personal/a"])
def test_private_content_never_sent(tmp_path, bad):
    sends = []
    llm = _llm(_budget(tmp_path), _gate(), lambda *a: sends.append(1))
    with pytest.raises(PrivateContentError):
        llm.chat([*MSGS, {"role": "tool", "tool_call_id": "t", "content": "数据：" + bad}])
    with pytest.raises(PrivateContentError):                     # 工具定义里也查，assert_public 看不到这里
        llm.chat(MSGS, tools=[{"type": "function", "function": {"name": "x", "description": bad}}])
    assert sends == [] and not (tmp_path / "ledger/reservations.jsonl").exists()


def test_public_fund_holding_words_are_not_blocked(tmp_path):
    """公开公告里的“基金持仓”这类词不拦（T-048 的误拦教训）。"""
    _llm(_budget(tmp_path), _gate(), lambda *a: _reply()).chat([*MSGS, {"role": "user", "content": "基金持仓市值上升，募集资金账户"}])


class _Resp:
    status_code = 200
    text = ""

    def __init__(self, data):
        self.data = data

    def json(self):
        return self.data


def test_key_only_in_header_and_tls_verified(tmp_path, monkeypatch, capsys):
    calls = []

    def post(url, **kw):
        calls.append((url, kw))
        return _Resp(_reply(f"回显 {KEY}")[1])
    monkeypatch.setattr(httpx, "post", post)
    b = _budget(tmp_path)
    llm = _llm(b, _gate(), None, key_fn=lambda: KEY, cache_dir=tmp_path / "c")
    res = llm.chat(MSGS)
    url, kw = calls[0]
    assert url == cl.CLAUDE_URL and kw["headers"]["x-api-key"] == KEY and kw["headers"]["anthropic-version"] == cl.ANTHROPIC_VERSION
    assert "verify" not in kw                                    # httpx 默认校验证书
    assert isinstance(kw["timeout"], httpx.Timeout) and kw["timeout"].connect == 20 and kw["timeout"].read == 300.0
    assert KEY not in res.content
    for p in tmp_path.rglob("*"):
        if p.is_file():
            assert KEY.encode() not in p.read_bytes()
    assert KEY not in capsys.readouterr().out


def test_tls_interception_stops_without_sending_key(tmp_path, monkeypatch):
    def post(url, **kw):
        raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED]")
    monkeypatch.setattr(httpx, "post", post)
    b = _budget(tmp_path)
    with pytest.raises(TLSInterceptionError):
        _llm(b, _gate(), None, key_fn=lambda: KEY).chat(MSGS)
    assert b.daily_spent(AS_OF) == 0


def test_key_unavailable_is_not_sent(tmp_path, monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda *a, **k: pytest.fail("不该发送"))

    def nokey():
        raise OSError("x")
    b = _budget(tmp_path)
    with pytest.raises(cl.ProviderNotSentError):
        _llm(b, _gate(), None, key_fn=nokey).chat(MSGS)
    assert b.daily_spent(AS_OF) == 0


def test_key_reader_only_reads_machine_claude_key(monkeypatch):
    seen = []

    class R:
        returncode, stdout = 0, KEY + "\n"

    def run(cmd, **kw):
        seen.append(cmd)
        return R()
    cl._key_cache.clear()
    monkeypatch.setattr(cl.subprocess, "run", run)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-be-used")
    assert cl.read_claude_key() == KEY and cl.read_claude_key() == KEY and len(seen) == 1
    assert "'CLAUDE_API_KEY','Machine'" in seen[0][-1]
    cl._key_cache.clear()


# ---------------------------------------------------------------------------- 选 5 案
def _lake(tmp: Path) -> Path:
    lake = tmp / "data/lake"
    lake.mkdir(parents=True)
    cal = pd.date_range("2026-10-01", "2026-11-30", freq="D")
    pd.DataFrame({"cal_date": cal.strftime("%Y%m%d"), "is_open": (cal.weekday < 5).astype(int)}).to_parquet(lake / "trade_cal_sse.parquet")
    return lake


def _f4() -> pd.DataFrame:
    rows = []
    for i in range(30):
        rows.append({"horizon": "20d", "ticker": f"{600100 + i}.SH", "domain": "research_pool", "reasons": "top150_ens20", "ens20": 30 - i, "ridge20": 30 - i, "ens63": None, "ridge63": None})
        rows.append({"horizon": "63d", "ticker": f"{600100 + i}.SH", "domain": "research_pool", "reasons": "top150_ridge63", "ens20": None, "ridge20": None, "ens63": 30 - i, "ridge63": 30 - i})
    for i in range(5):
        rows.append({"horizon": "20d", "ticker": f"{600900 + i}.SH", "domain": "research_pool", "reasons": "stratified_sample", "ens20": None, "ridge20": None, "ens63": None, "ridge63": None})
    return pd.DataFrame(rows)


def _worst_list() -> tuple[pd.DataFrame, set[str]]:
    """摸底里最大的名单：持仓 × 事件 15 只以上，事件 10 只以上，还有大脑请求。"""
    hold = [f"{601000 + i}.SH" for i in range(20)]
    ev = [f"{600100 + i}.SH" for i in range(12)]
    return pd.DataFrame({"ticker": hold + ev, "importance": ["major"] * 32, "n_events": list(range(32, 0, -1))}), set(hold)


NO_HIST = pd.DataFrame(columns=["ticker", "role", "as_of", "path"])


def test_max_cases_hard_cap_on_worst_list(tmp_path):
    days = f6.open_days(_lake(tmp_path))
    f4 = _f4()
    bypass, hold = _worst_list()
    assert len(f6.select("2026-11-05", f4, bypass, hold, NO_HIST, days, f6.CFG | {"max_cases": 5}, brain_requests=["600999.SH"] * 5)) > 5     # 只改 max_cases 限不住
    for n in (5, 4, 3, 2, 1):
        info: dict = {}
        cfg = cr.case_cfg(n)
        got = cr.make_selector(n, info, log=lambda m: None)("2026-11-05", f4, bypass, hold, NO_HIST, days, cfg, brain_requests=["600999.SH"] * 5)
        assert len(got) <= n and info["n"] == len(got)
        assert "brain_request" not in set(got["category"])
    assert list(cr.make_selector(5, {}, log=lambda m: None)("2026-11-05", f4, bypass, hold, NO_HIST, days, cr.case_cfg(5))["category"]) == \
        ["holding_event", "holding_event", "event", "top_both", "top_both"]


def test_quota_slots_do_not_flow_to_events_or_holdings(tmp_path):
    days = f6.open_days(_lake(tmp_path))
    f4 = _f4()
    bypass = pd.DataFrame({"ticker": ["601000.SH"], "importance": ["major"], "n_events": [1]})
    got = cr.make_selector(5, {}, log=lambda m: None)("2026-11-05", f4, bypass, {"601000.SH"}, NO_HIST, days, cr.case_cfg(5))
    assert list(got["category"]).count("holding_event") == 1 and len(got) == 5
    assert "sample" not in set(got["category"])
    assert (got["category"].str.startswith("top")).sum() == 4


def test_list_share_of_paper_holdings_is_logged(tmp_path):
    days = f6.open_days(_lake(tmp_path))
    f4 = _f4()
    bypass, hold = _worst_list()
    logs, info = [], {}
    got = cr.make_selector(5, info, log=logs.append)("2026-11-05", f4, bypass, hold | set(f4["ticker"]), NO_HIST, days, cr.case_cfg(5))
    assert info["n_paper_holdings"] == 5 and info["paper_holdings_share"] == 1.0 and len(got) == 5
    assert "纸面持仓 5 只（100%）" in logs[0] and "几乎全是纸面持仓" in logs[1]
    logs.clear()
    cr.make_selector(5, {}, log=logs.append)("2026-11-05", f4, bypass, {"601000.SH", "601001.SH"} , NO_HIST, days, cr.case_cfg(5))
    assert "纸面持仓 2 只（40%）" in logs[0] and len(logs) == 1


def test_deepseek_selection_and_cfg_unchanged(tmp_path):
    """select_fn 不传时就是 f6.select；Claude 的配置不改 CFG。"""
    snap = dict(f6.CFG)
    cr.case_cfg(5)
    assert f6.CFG == snap and f6.CFG["max_cases"] == 40 and f6.CFG["cap_holding_event"] == 15
    import inspect
    assert inspect.signature(f6.run_research).parameters["select_fn"].default is None


# ---------------------------------------------------------------------------- 运行：数据根、账本、隔离
def _fake_runner(calls: list, llm_calls: bool = False):
    def run(llm, lake, as_of, ticker, roles, out_root, reuse=None):
        calls.append((ticker, tuple(roles), tuple(sorted(reuse or {}))))
        if llm_calls:
            llm.chat([*MSGS, {"role": "user", "content": ticker}], meta={"role": "A1"}, max_tokens=300000)
        d = Path(out_root) / as_of / ticker
        d.mkdir(parents=True, exist_ok=True)
        ups = {}
        for r in roles:
            p = d / f"{r}_x.json"
            p.write_text(json.dumps({"ticker": ticker, "as_of": as_of, "role": r, "status": "ok", "cost_rmb": 0.0, "evidence": {},
                                     "output": {"claims": [{"local_id": "c1", "claim_type": "reported_fact", "text": "营业收入 1 亿元", "value": 1e8, "unit": "元"}],
                                                "risk_flags": ["质押比例较高"] if r == "A3" else []},
                                     "checks": [{"local_id": "c1", "status": "verified"}]}), encoding="utf-8")
            ups[r] = {"status": "ok", "path": str(p), "as_of": as_of, "check_status": {"verified": 1}}
        a6 = d / "A6_x.json"
        a6.write_text(json.dumps({"output": {"judgments": [{"claim_ref": f"{roles[0]}:c1", "verdict": "supported"}]}}), encoding="utf-8")
        case = {"ticker": ticker, "as_of": as_of, "roles": roles, "cost_rmb": 0.0, "upstream": ups, "a6": {"status": "ok", "path": str(a6), "verdicts": {"supported": 1}}}
        (d / "case_x.json").write_text(json.dumps(case), encoding="utf-8")
        case["path"] = str(d / "case_x.json")
        return case
    return run


def _marker(tmp: Path, **kw) -> Path:
    p = tmp / "research_claude.json"
    p.write_text(json.dumps({"model": MODEL, "effort": "high", "cache": True, "max_cases": 5, "daily_cap_usd": 0.5, "expires": "2026-11-30"} | kw))
    return p


def _run(tmp: Path, as_of: str = "2026-11-05", calls: list | None = None, transport=None, runner=None, today: str = TODAY, **kw) -> dict:
    bypass, hold = _worst_list()
    logs: list[str] = []
    st = cr.run(tmp, as_of, marker=kw.pop("marker", None) or _marker(tmp), cfg=kw.pop("cfg", None) or _cfg(tmp / "b"), inputs=(_f4(), bypass, hold, {}),
                transport=transport or (lambda u, h, b: _reply()), key_fn=lambda: pytest.fail("替身不读密钥"),
                case_runner=runner or _fake_runner(calls if calls is not None else []), today=lambda: today, log=logs.append, **kw)
    st["_logs"] = logs
    return st


def _tree(p: Path) -> dict:
    return {str(f.relative_to(p)): f.stat().st_mtime_ns for f in p.rglob("*") if f.is_file()} if p.exists() else {}


def test_run_writes_only_claude_root_and_marks_model(tmp_path):
    _lake(tmp_path)
    ds = tmp_path / "data/line_a_v2/research/daily/2026-10-30"
    ds.mkdir(parents=True)
    (ds / "f9_research.md").write_text("DeepSeek 报告")
    before = _tree(tmp_path / "data/line_a_v2")
    lake = _tree(tmp_path / "data/lake")
    calls: list = []
    st = _run(tmp_path, calls=calls)
    assert _tree(tmp_path / "data/line_a_v2") == before and _tree(tmp_path / "data/lake") == lake
    day = tmp_path / "data/line_a_v2_claude/research/daily/2026-11-05"
    assert st["model"] == MODEL and st["provider"] == "claude" and st["effort"] == "high" and st["prompt_cache"] is True
    assert st["bucket"] == cl.BUCKET and st["n_ok"] == 5 == st["n_selected"] and st["state"] == "ok"
    assert json.loads((day / "status.json").read_text())["model"] == MODEL
    assert set(pd.read_parquet(day / "f6_cases.parquet")["model"]) == {MODEL}
    assert (day / "f9_research.md").read_text(encoding="utf-8").startswith(f"> 由 {MODEL}（effort high，提示缓存）生成")
    assert st["list"]["n_paper_holdings"] == 2 and "纸面持仓 2 只（40%）" in st["_logs"][1]
    assert all(c[1] == ("A1", "A2", "A3", "A4") and c[2] == () for c in calls)    # 全角色


def test_no_ten_day_reuse_even_inside_claude_root(tmp_path):
    """第二天：不沿用 Claude 昨天的角色结果（全部重跑），排名类换人。DeepSeek 的 history 看不到 Claude 的目录。"""
    _lake(tmp_path)
    c1: list = []
    _run(tmp_path, "2026-11-04", calls=c1)
    c2: list = []
    st = _run(tmp_path, "2026-11-05", calls=c2)
    assert st["n_ok"] == 5 and all(c[1] == ("A1", "A2", "A3", "A4") and c[2] == () for c in c2)
    assert st["n_reused_only"] == 0
    rank = lambda cs: {c[0] for c in cs if c[0].startswith("6001") and c[0] != "600100.SH"}     # noqa: E731
    assert rank(c1).isdisjoint(rank(c2))                         # 轮换
    assert len(f6.history(tmp_path / "data/line_a_v2", "2026-11-06")) == 0


def test_claude_root_refused_if_same_as_input_root(tmp_path):
    with pytest.raises(cr.Refused):
        _run(tmp_path, out_root=tmp_path / "data/line_a_v2")


def test_model_failures_do_not_raise_and_are_recorded(tmp_path):
    _lake(tmp_path)

    def boom(*a, **k):
        raise RuntimeError("坏了")
    st = _run(tmp_path, runner=boom)
    assert st["n_ok"] == 0 and st["state"] == "unavailable"
    assert (tmp_path / "data/line_a_v2_claude/research/daily/2026-11-05/status.json").exists()


def test_cap_truncates_cases_and_f9_still_has_reserve(tmp_path):
    """案例阶段到线：已完成的留下，少于 5 案，F9 用上限里留出的那部分。"""
    _lake(tmp_path)
    sends = []

    def t(u, h, body):
        sends.append(body)
        return _reply(i=10, o=body["max_tokens"])                # 服务端输出不会超过 max_tokens；案例每次 0.15 美元
    st = _run(tmp_path, transport=t, runner=_fake_runner([], llm_calls=True), marker=_marker(tmp_path))
    assert st["n_ok"] < 5 and st["state"] == "partial" and st["cap_stop"]
    assert st["day_spent_usd"] <= 0.5
    assert st["usage"]["total"]["cost_usd"] == pytest.approx(st["day_spent_usd"])
    assert st["usage"]["by_role"]["A1"]["calls"] >= 1 and st["usage"]["total"]["read_share"] == 0


def test_rerun_same_day_shares_the_cap_and_resumes(tmp_path):
    _lake(tmp_path)
    c1: list = []
    t = lambda u, h, b: _reply(i=10, o=min(10000, b["max_tokens"]))    # noqa: E731
    cfg = _cfg(tmp_path / "b")
    _run(tmp_path, calls=c1, transport=t, runner=_fake_runner(c1, llm_calls=True), cfg=cfg)
    spent = ClaudeBudget(cfg, today=lambda: TODAY).daily_spent("20261105")
    c2: list = []
    st = _run(tmp_path, transport=t, runner=_fake_runner(c2, llm_calls=True), cfg=cfg)
    assert c2 == [] and st["n_ok"] == 5 and st["day_spent_usd"] == pytest.approx(spent)


@pytest.mark.parametrize("kw,why", [({"expires": "2026-11-2x"}, "expires"), ({"expires": "2026-11-2 "}, "expires"), ({"expires": "2026-13-01"}, "expires"),
                                    ({"model": "claude-sonnet-5-5"}, "model"), ({"effort": "max"}, "model"), ({"cache": False}, "model"), ({"max_cases": 6}, "max_cases"),
                                    ({"max_cases": 0}, "max_cases"), ({"daily_cap_usd": 0.51}, "daily_cap_usd"), ({"expires": "2026-12-01"}, "expires"),
                                    ({"expires": "2026-11-04"}, "到期")])
def test_marker_can_only_tighten(tmp_path, kw, why):
    with pytest.raises(cr.Refused, match=why):
        _run(tmp_path, marker=_marker(tmp_path, **kw), transport=lambda *a: pytest.fail("不该发送"))


def test_marker_missing_or_garbage_refuses(tmp_path):
    with pytest.raises(cr.Refused, match="不存在"):
        cr.read_marker(tmp_path / "none.json", TODAY)
    (tmp_path / "m.json").write_text("")
    with pytest.raises(cr.Refused, match="读不出来"):
        cr.read_marker(tmp_path / "m.json", TODAY)


def test_marker_tightens_cases_and_cap(tmp_path):
    _lake(tmp_path)
    calls: list = []
    st = _run(tmp_path, calls=calls, marker=_marker(tmp_path, max_cases=2, daily_cap_usd=0.2))
    assert st["n_selected"] == 2 and st["daily_cap_usd"] == 0.2 and len(calls) == 2
    calls.clear()
    st = _run(tmp_path, "2026-11-04", calls=calls, max_cases=9)     # --max-cases 只能收紧
    assert st["n_selected"] == 5


def test_expired_window_refuses_before_reading_inputs(tmp_path):
    cfg = _cfg(tmp_path / "b")
    cfg[cl.BUCKET]["window"]["end"] = "2026-11-04"
    with pytest.raises(BudgetExceededError, match="窗口"):             # inputs=None：走到读数据就会因为没有日任务而报别的错
        cr.run(tmp_path, "2026-11-05", marker=_marker(tmp_path), cfg=cfg, inputs=None, transport=lambda *a: pytest.fail("不该发送"), today=lambda: TODAY)
    with pytest.raises(cr.Refused, match="到期"):
        _run(tmp_path, today="2026-12-01", transport=lambda *a: pytest.fail("不该发送"))


def test_main_refusal_exit_code(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(cr, "load_budget_cfg", lambda p=None: _cfg(tmp_path / "b"))
    rc = cr.main(["--as-of", "2026-11-05", "--data-root", str(tmp_path), "--marker", str(tmp_path / "none.json")])
    assert rc == 3 and "0 次发送" in capsys.readouterr().out
    assert cr.main(["--as-of", "2026-11-05", "--data-root", str(tmp_path), "--max-cases", "0"]) == 3


def test_budget_yaml_missing_refuses(tmp_path):
    with pytest.raises(cr.Refused):
        cr.load_budget_cfg(tmp_path / "none.yaml")
    (tmp_path / "bad.yaml").write_text("a: [")
    with pytest.raises(cr.Refused):
        cr.load_budget_cfg(tmp_path / "bad.yaml")


# ---------------------------------------------------------------------------- B1：串行，触线只丢排在后面的
def _priced_runner(n_calls: int, cost_each: float):
    """每案发 n_calls 次，每次花 cost_each 美元，全部成功才算完成。"""
    inner = _fake_runner([])

    def run(llm, lake, as_of, ticker, roles, out_root, reuse=None):
        for i in range(n_calls):
            llm.chat([*MSGS, {"role": "user", "content": f"{ticker} {i}"}], meta={"role": "A1", "ticker": ticker}, max_tokens=int(cost_each / 0.5 * 1e6))
        return inner(llm, lake, as_of, ticker, roles, out_root, reuse=reuse)
    return run


def _statuses(tmp: Path) -> list[str]:
    return list(pd.read_parquet(tmp / "data/line_a_v2_claude/research/daily/2026-11-05/f6_cases.parquet")["status"])


def test_serial_by_default():
    assert cr.WORKERS == 1 and cr.case_cfg(5)["workers"] == 1


def test_cap_cut_loses_only_the_tail_in_priority_order(tmp_path, monkeypatch):
    """不做准入时看日上限本身：串行，只有触线的那一案作废，前面的都留下。"""
    _lake(tmp_path)
    monkeypatch.setattr(cr, "ADMIT_EST", lambda d: 0.0)
    st = _run(tmp_path, transport=lambda u, h, b: _reply(i=10, o=b["max_tokens"]), runner=_priced_runner(3, 0.07))
    assert _statuses(tmp_path) == ["ok", "ok", "budget", "budget", "budget"]
    assert st["n_ok"] == 2 and st["day_spent_usd"] <= 0.5 and "日上限" in st["cap_stop"]


def test_admission_does_not_start_a_case_that_will_not_fit(tmp_path):
    _lake(tmp_path)
    sends = []

    def t(u, h, b):
        sends.append(1)
        return _reply(i=10, o=b["max_tokens"])
    st = _run(tmp_path, transport=t, runner=_priced_runner(3, 0.07))
    assert _statuses(tmp_path) == ["ok", "ok", "budget", "budget", "budget"]
    assert "开新案例" in st["cap_stop"] and len(sends) >= 6
    assert st["usage"]["by_role"]["A1"]["calls"] == 6              # 第 3 案一次都没发


def test_admission_first_case_needs_a_minimum(tmp_path):
    b = _budget(tmp_path)
    gate = _gate(0.04)
    run = cr.admit(lambda *a, **k: pytest.fail("不该开案"), b, gate, log=lambda m: None)
    with pytest.raises(BudgetExceededError):
        run(None, None, AS_OF, "600000.SH", ["A1"], None)
    assert "开新案例" in gate.stop_reason


# ---------------------------------------------------------------------------- B2：结算核对
def test_breach_on_tokens_stops_logs_and_blocks_next_send(tmp_path):
    b = _budget(tmp_path)
    gate, logs, sends = _gate(), [], []

    def t(u, h, body):
        sends.append(1)
        return _reply(i=10_000)                                  # 请求体只有几百字节
    llm = _llm(b, gate, t, log=logs.append)
    llm.chat(MSGS)                                               # 这次已经花了，调用本身正常返回
    assert gate.breach and gate.stop_reason == gate.breach and "比值" in logs[0]
    with pytest.raises(BudgetExceededError):
        llm.chat([*MSGS, {"role": "user", "content": "下一次"}])
    assert len(sends) == 1


def test_breach_on_cost_above_reservation(tmp_path):
    gate = _gate()
    _llm(_budget(tmp_path), gate, lambda u, h, body: _reply(i=10, o=body["max_tokens"] * 3), log=lambda m: None).chat(MSGS)
    assert gate.breach and "费用" in gate.breach


def test_no_breach_at_the_assumed_ratio(tmp_path):
    gate = _gate()
    seen = []

    def t(u, h, body):
        seen.append(len(cl.canonical(body).encode("utf-8")))
        return _reply(i=seen[0] // 2, o=body["max_tokens"])
    _llm(_budget(tmp_path), gate, t, log=lambda m: pytest.fail("不该写日志")).chat(MSGS)
    assert gate.breach is None and gate.stop_reason is None


def test_cached_hit_is_not_audited(tmp_path):
    gate = _gate()
    b = _budget(tmp_path)
    llm = _llm(b, gate, lambda u, h, body: _reply(), cache_dir=tmp_path / "c", log=lambda m: pytest.fail("不该写日志"))
    llm.chat(MSGS)
    llm.chat(MSGS)
    assert gate.breach is None


def test_status_records_measured_ratio(tmp_path):
    _lake(tmp_path)
    st = _run(tmp_path, runner=_priced_runner(1, 0.001), transport=lambda u, h, b: _reply(i=10, o=5))
    r = st["usage"]["bytes_per_token"]
    assert st["breach"] is None and r["assumed_min"] == 2.0 and r["n"] >= 5 and r["min"] > 2.0 and r["median"] >= r["min"] and "A1" in r["min_by_role"]
    rows = cl._entries(tmp_path / "b/ledger")[0]
    assert all(x["body_bytes"] / x["prompt_tokens"] > 2.0 for x in rows)


def test_breach_in_a_run_stops_cases_and_skips_f9(tmp_path):
    _lake(tmp_path)
    sends, logs = [], []

    def t(u, h, b):
        sends.append(1)
        return _reply(i=50_000, o=10)
    bypass, hold = _worst_list()
    st = cr.run(tmp_path, "2026-11-05", marker=_marker(tmp_path), cfg=_cfg(tmp_path / "b"), inputs=(_f4(), bypass, hold, {}), transport=t,
                case_runner=_priced_runner(1, 0.001), today=lambda: TODAY, log=logs.append)
    assert len(sends) == 1 and st["breach"] and "比值" in st["breach"] and any("击穿" in x for x in logs)
    assert st["usage"]["bytes_per_token"]["min"] < 2.0 and st["state"] == "partial"


def test_serial_overrun_is_one_request(tmp_path):
    """比值低于 2 时超线的上限：串行时只有在途的这一次。之后同一天也不再发送。"""
    b = _budget(tmp_path)
    b.append(b.ledger_path(MODEL), {"utc": f"{TODAY}T01:00:00+00:00", "provider": "claude", "status": 200, "cost_usd": 0.47, "tag": cl.TAG, "as_of": AS_OF})
    gate = _gate()
    big = [{"role": "user", "content": "x" * 190_000}]            # 全 ASCII，占额按 9.5 万 tokens，第一档
    sends = []

    def t(u, h, body):
        sends.append(1)
        return _reply(i=150_000, o=body["max_tokens"])            # 实际过了 10 万：第二档
    llm = _llm(b, gate, t, log=lambda m: None)
    llm.chat(big, max_tokens=32000)
    spent = b.daily_state(AS_OF)[0]
    worst_bound = (190_000 * 0.625 + 32000 * 2.5) / 1e6           # token 不超过字节数，全按第二档写入价
    assert 0.5 < spent <= 0.47 + worst_bound and gate.breach
    with pytest.raises(BudgetExceededError):
        _llm(_budget(tmp_path), _gate(), t).chat(MSGS)
    assert len(sends) == 1


# ---------------------------------------------------------------------------- 超时
def test_read_timeout_is_capped_by_read_until(tmp_path):
    gate = RunGate(AS_OF, 0.5, time.time() + 30, time.time() + 100)
    llm = _llm(_budget(tmp_path), gate, None)
    assert 90 < llm._read_timeout() <= 100
    gate.read_until = time.time() - 50
    assert llm._read_timeout() == 5.0
    gate.read_until = None
    assert llm._read_timeout() == llm.timeout_s


def test_no_retry_after_deadline(tmp_path, monkeypatch):
    monkeypatch.setattr(cl.time, "sleep", lambda s: None)
    n = [0]

    def t(u, h, b):
        n[0] += 1
        gate.deadline = 0.0
        return 529, {"error": {"message": "overloaded"}}
    gate = _gate()
    with pytest.raises(RuntimeError, match="HTTP 529"):
        _llm(_budget(tmp_path), gate, t).chat(MSGS)
    assert n[0] == 1


def test_timeline_fits_inside_the_shell_timeout():
    t = (Path(__file__).resolve().parents[1] / "scripts/line_a/daily_shadow.sh").read_text(encoding="utf-8")
    assert "timeout -k 60 3300" in t
    assert cr.MAX_WALL_S < cr.CASE_DEADLINE_S < cr.F9_DEADLINE_S < cr.READ_UNTIL_S < 3300


def test_template_report_is_written_before_f9(tmp_path, monkeypatch):
    _lake(tmp_path)
    seen = []
    real = f6.report

    def spy(res, names=None, rewrite_llm=None):
        seen.append(rewrite_llm)
        return real(res, names, rewrite_llm)
    monkeypatch.setattr(f6, "report", spy)
    _run(tmp_path)
    assert seen[0] is None and isinstance(seen[1], ClaudeLLM)


# ---------------------------------------------------------------------------- Judge 复验二第 5 节：变异测试留下的缺口
def test_cache_marker_lands_on_the_last_of_several_tool_results():
    tc = [{"id": f"t{i}", "type": "function", "function": {"name": "get", "arguments": "{}"}} for i in range(3)]
    msgs = [*MSGS, {"role": "assistant", "content": "", "tool_calls": tc}, *[{"role": "tool", "tool_call_id": f"t{i}", "content": f"数据{i}"} for i in range(3)]]
    plain = cl.claude_messages(msgs)
    b = cl.add_cache_markers({"messages": plain, "system": "s"})
    blocks = b["messages"][-1]["content"]
    assert [x["tool_use_id"] for x in blocks] == ["t0", "t1", "t2"]
    assert ["cache_control" in x for x in blocks] == [False, False, True]
    assert "cache_control" not in plain[-1]["content"][-1]       # 不修改传入的 body
    # 工具预算用完的提示跟在 tool_result 后面时，文字才是最后一块
    b = cl.add_cache_markers({"messages": cl.claude_messages([*msgs, {"role": "user", "content": "工具预算已用完"}]), "system": "s"})
    blocks = b["messages"][-1]["content"]
    assert [x["type"] for x in blocks] == ["tool_result"] * 3 + ["text"]
    assert ["cache_control" in x for x in blocks] == [False, False, False, True]


def test_cli_cannot_loosen_marker_max_cases(tmp_path):
    _lake(tmp_path)
    calls: list = []
    st = _run(tmp_path, calls=calls, marker=_marker(tmp_path, max_cases=2), max_cases=4)
    assert st["n_selected"] == 2 and len(calls) == 2


def _spy_gates(monkeypatch) -> list:
    made: list = []
    real = cr.RunGate

    def spy(*a, **k):
        made.append(real(*a, **k))
        return made[-1]
    monkeypatch.setattr(cr, "RunGate", spy)
    return made


def test_gate_caps_case_phase_and_f9(tmp_path, monkeypatch):
    """案例阶段留出 F9 的份额；F9 闸门在 [案例上限, 日上限] 之内。"""
    _lake(tmp_path)
    made = _spy_gates(monkeypatch)
    _run(tmp_path)
    case, f9 = made
    assert case.cap_usd == pytest.approx(0.485) and f9.cap_usd == pytest.approx(0.5)
    assert 0.485 <= f9.cap_usd <= 0.5


def test_gate_caps_follow_a_tighter_marker(tmp_path, monkeypatch):
    _lake(tmp_path)
    made = _spy_gates(monkeypatch)
    _run(tmp_path, marker=_marker(tmp_path, daily_cap_usd=0.2))
    assert made[0].cap_usd == pytest.approx(0.185) and made[1].cap_usd == pytest.approx(0.2)


@pytest.mark.parametrize("settled,f9_sends", [(0.49, True), (0.497, False)])
def test_f9_uses_the_reserve_but_stops_at_the_daily_cap(tmp_path, settled, f9_sends):
    """当天已用超过案例上限时 F9 还能发；放不下一次 F9 的占额（约 0.004 美元）就不发。"""
    _lake(tmp_path)
    inner = _fake_runner([])
    sends = []

    def runner(llm, lake, as_of, ticker, roles, out_root, reuse=None):
        llm.budget.append(llm.ledger, {"utc": f"{TODAY}T01:00:00+00:00", "provider": "claude", "status": 200, "cost_usd": settled, "tag": cl.TAG, "as_of": "20261105"})
        return inner(llm, lake, as_of, ticker, roles, out_root, reuse=reuse)

    def t(u, h, b):
        sends.append(b["max_tokens"])
        return _reply(i=10, o=10)
    st = _run(tmp_path, transport=t, runner=runner)
    assert st["n_ok"] == 1 and bool(sends) is f9_sends and set(sends) <= {cr.F9_MIN_MAX_TOKENS}
    assert st["day_spent_usd"] <= 0.5


def test_reservation_is_held_across_retries(tmp_path, monkeypatch):
    """重试期间请求可能已被计费，占额不能提前释放；成功后由调用行结算。"""
    monkeypatch.setattr(cl.time, "sleep", lambda s: None)
    b = _budget(tmp_path)
    seen = []

    def t(u, h, body):
        seen.append(b.daily_state(AS_OF)[2])
        return (529, {"error": {"message": "overloaded"}}) if len(seen) < 3 else _reply()
    _llm(b, _gate(), t).chat(MSGS)
    assert len(seen) == 3 and all(x > 0 for x in seen)
    rows = [json.loads(x) for x in (tmp_path / "ledger/reservations.jsonl").read_text().splitlines()]
    assert [r["kind"] for r in rows] == ["reserve"]
    assert b.daily_state(AS_OF)[2] == 0


def test_admit_estimates_from_the_dearest_case(tmp_path):
    """前两案 0.22、0.06：按最贵的估，0.28 + 0.22 放不下；按最便宜的估会开第 3 案。"""
    _lake(tmp_path)
    assert cr.ADMIT_EST is max
    costs = iter([0.22, 0.06, 0.06, 0.06, 0.06])
    inner = _fake_runner([])

    def runner(llm, lake, as_of, ticker, roles, out_root, reuse=None):
        llm.chat([*MSGS, {"role": "user", "content": ticker}], meta={"role": "A1", "ticker": ticker}, max_tokens=int(next(costs) / 0.5 * 1e6))
        return inner(llm, lake, as_of, ticker, roles, out_root, reuse=reuse)
    st = _run(tmp_path, transport=lambda u, h, b: _reply(i=10, o=b["max_tokens"]), runner=runner)
    assert _statuses(tmp_path) == ["ok", "ok", "budget", "budget", "budget"]
    assert "开新案例" in st["cap_stop"] and st["usage"]["by_role"]["A1"]["calls"] == 2


def test_status_records_a_breach_in_the_f9_phase(tmp_path):
    _lake(tmp_path)
    day = tmp_path / "data/line_a_v2_claude/research/daily/2026-11-05"
    st = _run(tmp_path, runner=_priced_runner(1, 0.001), transport=lambda u, h, b: _reply(i=100_000 if b["max_tokens"] == cr.F9_MIN_MAX_TOKENS else 10, o=5))
    assert st["cap_stop"] is None and st["breach"] and "比值" in st["breach"]
    assert json.loads((day / "status.json").read_text(encoding="utf-8"))["breach"] == st["breach"]


# ---------------------------------------------------------------------------- 下游
def test_formal_and_brain_do_not_see_claude_root(tmp_path):
    from quantmind.line_a import brain, formal
    out = tmp_path / "data/line_a_v2"
    (out / "research/daily").mkdir(parents=True)
    d = tmp_path / "data/line_a_v2_claude/research/daily/2026-11-05"
    d.mkdir(parents=True)
    (d / "f9_summaries.json").write_text(json.dumps([{"ticker": "600000.SH", "points": [{"text": "Claude 要点"}]}]))
    pd.DataFrame({"ticker": ["600000.SH"], "role": ["A1"], "role_as_of": ["20261105"], "flag": ["x"]}).to_parquet(d / "f7_risk_flags.parquet")
    (d / "brain_memo.json").write_text("{}")
    assert formal._research_for(out, "2026-11-05", {"600000.SH"}) == ({}, {})
    assert brain.latest_requests(out, "2026-11-06") == []


def test_downstream_roots_are_fixed_to_deepseek_root():
    """下游都用常量 data/line_a_v2（或传入的 out_root），没有通配的写法；Claude 目录只有 claude_research 引用。"""
    repo = Path(__file__).resolve().parents[1]
    for name in ("api_server", "api_analytics", "ledger", "mcp_server"):
        src = (repo / f"quantmind/line_a/{name}.py").read_text(encoding="utf-8")
        assert 'OUT = ROOT / "data/line_a_v2"\n' in src
    hits = [p for p in (repo / "quantmind").rglob("*.py") if "line_a_v2_claude" in p.read_text(encoding="utf-8", errors="ignore")]
    assert sorted(str(p.relative_to(repo)) for p in hits) == ["quantmind/line_a/claude_brain.py", "quantmind/line_a/claude_research.py"]
    for p in [*(repo / "quantmind/line_a").glob("*.py"), *(repo / "scripts/line_a").glob("*")]:
        if p.is_file():
            t = p.read_text(encoding="utf-8", errors="ignore")
            assert 'line_a_v2*' not in t and 'line_a_v2_*' not in t, p
