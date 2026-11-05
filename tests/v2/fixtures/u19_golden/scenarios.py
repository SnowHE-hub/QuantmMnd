"""U19 B4：请求字节金标准的场景驱动（全部离线：httpx.post / transport 替身，假密钥，临时目录）。

同一份驱动跑两次：
- 在 U19 之前的 a94de23 导出树上跑一次，生成 a94de23.json（gen_a94de23.py，它会核对加载到的代码确实是 a94de23）；
- 在当前代码上跑一次（test_u19_agent_hardening.py），和 a94de23.json 逐字节比较。

只放 U19 明确不改变的内容：发出去的请求字节、URL、请求头的键、缓存文件名和内容、报错文字和重试次数、发给模型的工具回填。
U19 文档已写明要变的（账本新字段、steps 的 elapsed_s / is_error、stop_reason、表外档位、ExternalLLM 用 thinking）不进金标准。
这里只能用 a94de23 上也存在的接口。改了这个文件就要重新在 a94de23 上生成，不能用当前代码生成。
"""
from __future__ import annotations

import errno
import json
import socket
from pathlib import Path

import httpx
import yaml
from pydantic import BaseModel

from quantmind.line_a.harness import llm as hl
from quantmind.line_a.harness.loop import RoleSpec, Tool, run_role

MSG = [{"role": "system", "content": "你是 A 股投研助手。"}, {"role": "user", "content": "贵州茅台 2025 年报营收是多少？"}]
TOOLS = [{"type": "function", "function": {"name": "fin", "description": "财报", "parameters": {
    "type": "object", "properties": {"ticker": {"type": "string"}}, "required": ["ticker"]}}}]
FAKE_KEY = "fake-key-for-golden"


class Sch(BaseModel):
    answer: str


class Out(BaseModel):
    answer: str
    abstain: bool = False


def _bytes(obj) -> str:
    """与 httpx 的 json= 相同的序列化（保留键顺序）。"""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


class Net:
    """httpx.post 替身：记下真正要发出的字节、URL 和请求头的键。"""

    def __init__(self, reply, status=200):
        self.reply, self.status, self.calls = reply, status, []

    def __call__(self, url, json=None, timeout=None, headers=None, **kw):
        self.calls.append((url, _bytes(json), repr(sorted((headers or {}).keys()))))
        data, st = (self.reply.pop(0) if isinstance(self.reply, list) else self.reply), self.status
        return type("R", (), {"status_code": st, "json": lambda s: data, "text": ""})()


DS_OK = {"model": "deepseek-v4-flash", "choices": [{"message": {"content": '{"answer":"x"}', "reasoning_content": "r"}, "finish_reason": "stop"}],
         "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120, "prompt_cache_hit_tokens": 10, "prompt_cache_miss_tokens": 90}}
DS_TC = {"model": "deepseek-v4-flash", "choices": [{"message": {"content": "", "tool_calls": [
    {"id": "c1", "type": "function", "function": {"name": "fin", "arguments": "{\"ticker\":\"600000.SH\"}"}}]}, "finish_reason": "tool_calls"}],
    "usage": {"prompt_tokens": 100, "completion_tokens": 20}}
DS_CASES = {"plain": {}, "json": {"json_mode": True}, "tools": {"tools": TOOLS}, "schema": {"schema": Sch.model_json_schema()}}

CL_OK = {"model": "claude-sonnet-5-5", "stop_reason": "end_turn", "content": [{"type": "text", "text": '{"answer":"x"}'}],
         "usage": {"input_tokens": 1000, "output_tokens": 200}}
CL_TC = {"model": "claude-sonnet-5-5", "stop_reason": "tool_use", "content": [
    {"type": "thinking", "thinking": "想", "signature": "sig"},
    {"type": "tool_use", "id": "t1", "name": "fin", "input": {"ticker": "A"}}], "usage": {"input_tokens": 1000, "output_tokens": 200}}
GL_OK = {"model": "glm-5.3-flash", "choices": [{"message": {"content": '{"answer":"x"}'}, "finish_reason": "stop"}],
         "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}}
GL_TC = {"model": "glm-5.3-flash", "choices": [{"message": {"content": "", "reasoning_content": "想", "tool_calls": [
    {"id": "t1", "type": "function", "function": {"name": "fin", "arguments": "{\"ticker\":\"A\"}"}}]}, "finish_reason": "tool_calls"}],
    "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}}
ARMS = {"RC": ("claude", "claude-sonnet-5-5", "high", CL_OK, CL_TC), "RG": ("glm", "glm-5.3-flash", None, GL_OK, GL_TC),
        "RGX": ("glm", "glm-5.3-flashx", None, GL_OK, GL_TC)}
FIN_PARAMS = {"type": "object", "properties": {"ticker": {"type": "string"}}, "required": ["ticker"]}


def _no_latency(d: dict) -> str:
    d = dict(d)
    d.pop("latency_s", None)
    return hl.canonical(d)


def _cache_files(cdir: Path, tag: str, out: dict) -> None:
    for p in sorted(cdir.iterdir()):
        out[f"{tag}.cache_{p.name}"] = _no_latency(json.loads(p.read_text(encoding="utf-8")))


def _rec(rec) -> str:
    return json.dumps({"status": rec.status, "output": rec.output, "errors": rec.errors, "cost": rec.cost_rmb,
                       "evidence": rec.evidence}, ensure_ascii=False, sort_keys=True)


def _steps(rec) -> str:
    steps = json.loads(json.dumps(rec.steps))
    for s in steps:
        for t in s.get("tool_calls", []):       # U19 新字段（文档已写）
            t.pop("elapsed_s", None)
            t.pop("is_error", None)
    return json.dumps(steps, ensure_ascii=False, sort_keys=True)


def _cfg(root: Path, tmp: Path) -> dict:
    cfg = yaml.safe_load((root / "configs/v2/llm_budget.yaml").read_text(encoding="utf-8"))
    cfg["ledger_dir"] = str(tmp / "ledger")
    return cfg


# ---------------------------------------------------------------- DeepSeek / 本机直接调用（真实发送路径）
def deepseek(tmp: Path, mp, out: dict) -> None:
    for th in (None, "low", "high", "max"):
        for name, kw in DS_CASES.items():
            d = tmp / f"ds_{th}_{name}"
            net = Net(DS_TC if name == "tools" else DS_OK)
            with mp.context() as m:
                m.setattr(httpx, "post", net)
                m.setenv("DEEPSEEK_API_KEY", FAKE_KEY)
                llm = hl.LLM(model="deepseek-flash", ledger=d / "l.jsonl", cache_dir=d / "c", budget_rmb=5.0)
                r1 = llm.chat(MSG, thinking=th, max_tokens=512, meta={"ticker": "600000.SH"}, **kw)
                r2 = llm.chat(MSG, thinking=th, max_tokens=512, meta={"ticker": "600000.SH"}, **kw)
            assert len(net.calls) == 1 and r2.cached
            tag = f"ds/{th}_{name}"
            out[f"{tag}.url"], out[f"{tag}.body"], out[f"{tag}.hdr"] = net.calls[0]
            out[f"{tag}.r1"], out[f"{tag}.r2"] = _no_latency(r1.to_dict()), _no_latency(r2.to_dict())
            _cache_files(d / "c", tag, out)


def local(tmp: Path, mp, out: dict) -> None:
    for th in (None, "low", "high", "max"):
        net = Net(DS_OK)
        with mp.context() as m:
            m.setattr(httpx, "post", net)
            hl.LLM(model="qwen", local=True, cache_dir=tmp / f"local_{th}").chat(MSG, thinking=th, max_tokens=128)
        out[f"local/{th}.body"] = net.calls[0][1]


def errors(tmp: Path, mp, out: dict) -> None:
    for st, msg in ((400, "This model's maximum context length is 65536 tokens"), (400, "bad param"),
                    (500, "context deadline exceeded"), (429, "slow down"), (401, "bad key")):
        net = Net({"error": {"message": msg}}, st)
        with mp.context() as m:
            m.setattr(httpx, "post", net)
            m.setattr(hl.time, "sleep", lambda s: None)
            m.setenv("DEEPSEEK_API_KEY", FAKE_KEY)
            try:
                hl.LLM(model="deepseek-flash", budget_rmb=5.0, max_retries=1).chat(MSG)
                text = "没有报错"
            except RuntimeError as e:
                text = str(e)
        out[f"err/{st}_{msg[:8]}.text"] = text
        out[f"err/{st}_{msg[:8]}.calls"] = str(len(net.calls))


# ---------------------------------------------------------------- 工具循环（契约关闭）：每一种回填给模型的内容
FINAL = {"choices": [{"message": {"content": '{"answer":"ok"}'}, "finish_reason": "stop"}], "usage": {}, "model": "m"}


def _tcmsg(*tcs):
    return {"choices": [{"message": {"content": "", "tool_calls": list(tcs)}, "finish_reason": "tool_calls"}], "usage": {}, "model": "m"}


def _tc(i, name, args):
    return {"id": f"c{i}", "type": "function", "function": {"name": name, "arguments": args}}


def _loop(tag: str, script: list, fn, d: Path, out: dict, **role_kw) -> None:
    sent = []

    def tr(url, h, body):
        sent.append(_bytes(body))
        return 200, script.pop(0)
    tool = Tool("fin", "财报", FIN_PARAMS, fn)
    kw = {"max_steps": 8, "max_tool_calls": 4, "max_same_call": 1, "max_tokens": 256, "thinking": "high", **role_kw}
    rec = run_role(hl.LLM(transport=tr, cache_dir=d), RoleSpec("A2", "系统提示", [tool], Out, **kw), "任务", meta={"ticker": "600000.SH"})
    for i, b in enumerate(sent):
        out[f"loop/{tag}.req{i}"] = b
    out[f"loop/{tag}.rec"] = _rec(rec)
    out[f"loop/{tag}.steps"] = _steps(rec)


def tool_loop(tmp: Path, out: dict) -> None:
    def fn(ticker):
        if ticker == "BOOM":
            raise ValueError("boom " + "x" * 400)           # 超过 300 字符截断
        return {"evidence_id": f"e:{ticker}", "v": 1}
    _loop("errors", [_tcmsg(_tc(1, "nope", "{}"), _tc(2, "fin", "{bad"), _tc(3, "fin", '{"wrong":1}')),
                     _tcmsg(_tc(4, "fin", '{"ticker":"A"}')), _tcmsg(_tc(5, "fin", '{"ticker":"A"}')),
                     _tcmsg(_tc(6, "fin", '{"ticker":"BOOM"}')),
                     _tcmsg(_tc(7, "fin", '{"ticker":"C"}'), _tc(8, "fin", '{"ticker":"D"}'), _tc(9, "fin", '{"ticker":"E"}')),
                     FINAL, FINAL, FINAL], fn, tmp / "loop_errors", out)
    for tag, exc in (("timeouterror", TimeoutError("db read timed out")), ("sockettimeout", socket.timeout("timed out")),
                     ("etimedout", OSError(errno.ETIMEDOUT, "conn timed out")),
                     ("longtimeout", TimeoutError("t" * 400))):
        def raiser(ticker, _e=exc):
            raise _e
        _loop(tag, [_tcmsg(_tc(1, "fin", '{"ticker":"A"}')), FINAL], raiser, tmp / f"loop_{tag}", out)
    bad = {"choices": [{"message": {"content": "not json"}, "finish_reason": "stop"}], "usage": {}, "model": "m"}
    _loop("invalid", [bad, bad], lambda ticker: {}, tmp / "loop_invalid", out)
    _loop("maxsteps", [_tcmsg(_tc(i, "fin", '{"ticker":"%d"}' % i)) for i in range(3)], lambda ticker: {"evidence_id": "e"},
          tmp / "loop_maxsteps", out, max_steps=3)


# ---------------------------------------------------------------- U16 的 RC / RG / RGX（真实发送路径：guard + 假密钥 + httpx 替身）
def u16(root: Path, tmp: Path, mp, out: dict) -> None:
    for arm, (prov, model, eff, reply, _) in ARMS.items():
        d = tmp / f"u16_{arm}"
        net = Net(reply)
        with mp.context() as m:
            m.setattr(httpx, "post", net)
            g = hl.ProviderBudget(_cfg(root, d), today=lambda: "2026-11-05", today_bj=lambda: "2026-11-05")
            role = RoleSpec("A1", "系统提示", [], Out, max_steps=4, thinking="high", max_tokens=32000, max_tool_calls=0)
            recs = []
            for _ in range(2):                          # 第二次命中缓存（断点续跑）
                llm = hl.ExternalLLM(model=model, provider=prov, effort=eff, ledger=d / "ledger" / f"u16_{arm}.jsonl", cache_dir=d / "c",
                                     key_fn=lambda: FAKE_KEY, guard=g, timeout_s=900.0, max_retries=4)
                recs.append(run_role(llm, role, "任务", meta={"ticker": "600000.SH", "as_of": "20260930", "mode": "single"}))
        assert len(net.calls) == 1
        tag = f"u16/{arm}"
        out[f"{tag}.url"], out[f"{tag}.body"], out[f"{tag}.hdr"] = net.calls[0]
        out[f"{tag}.rec"], out[f"{tag}.rec2"] = _rec(recs[0]), _rec(recs[1])
        out[f"{tag}.spent"] = repr((g.claude_spent(), g.glm_used(model) if prov == "glm" else None))
        _cache_files(d / "c", tag, out)


def external_tool_loop(root: Path, tmp: Path, mp, out: dict) -> None:
    """ExternalLLM 的工具循环（消息转换、tool_result 回填）：U19 没改，字节也应当不变。"""
    for arm, (prov, model, eff, reply, tc_reply) in ARMS.items():
        d = tmp / f"extloop_{arm}"
        net = Net([tc_reply, reply])
        with mp.context() as m:
            m.setattr(httpx, "post", net)
            g = hl.ProviderBudget(_cfg(root, d), today=lambda: "2026-11-05", today_bj=lambda: "2026-11-05")
            llm = hl.ExternalLLM(model=model, provider=prov, effort=eff, ledger=d / "ledger" / "x.jsonl", key_fn=lambda: FAKE_KEY, guard=g)
            tool = Tool("fin", "财报", FIN_PARAMS, lambda ticker: {"evidence_id": f"e:{ticker}", "v": 1})
            rec = run_role(llm, RoleSpec("A1", "系统提示", [tool], Out, max_steps=4, thinking="high", max_tokens=1024), "任务", meta={"x": 1})
        for i, c in enumerate(net.calls):
            out[f"extloop/{arm}.req{i}"] = c[1]
        out[f"extloop/{arm}.rec"] = _rec(rec)


def external_errors(root: Path, tmp: Path, mp, out: dict) -> None:
    for arm, st, msg in (("RC", 400, "bad"), ("RC", 500, "context deadline exceeded"), ("RG", 400, "Prompt 超长"), ("RG", 429, "rate")):
        prov, model, eff, *_ = ARMS[arm]
        d = tmp / f"exterr_{arm}_{st}"
        net = Net({"error": {"message": msg}}, st)
        with mp.context() as m:
            m.setattr(httpx, "post", net)
            m.setattr(hl.time, "sleep", lambda s: None)
            g = hl.ProviderBudget(_cfg(root, d), today=lambda: "2026-11-05", today_bj=lambda: "2026-11-05")
            llm = hl.ExternalLLM(model=model, provider=prov, effort=eff, ledger=d / "ledger" / "x.jsonl", key_fn=lambda: FAKE_KEY, guard=g, max_retries=1)
            try:
                llm.chat(MSG, max_tokens=64)
                text = "没有报错"
            except RuntimeError as e:
                text = str(e)
            spent = g.claude_spent() if prov == "claude" else g.glm_used(model)
        out[f"exterr/{arm}_{st}_{msg[:6]}.text"] = text
        out[f"exterr/{arm}_{st}_{msg[:6]}.calls"] = str(len(net.calls))
        out[f"exterr/{arm}_{st}_{msg[:6]}.spent"] = repr(spent)       # 服务端明确报错：占额释放


def claude_explicit_effort(root: Path, tmp: Path, mp, out: dict) -> None:
    """显式 effort 优先于 thinking（RC 的用法）；两者都没有时不带字段。没有显式 effort、thinking 有值的情况 U19 有意改变，不进金标准。"""
    for eff, th in ((None, None), ("high", "low"), ("low", None)):
        for model in ("claude-sonnet-5-5", "claude-haiku-5-5"):
            d = tmp / f"cl_{model}_{eff}_{th}"
            net = Net(CL_OK)
            with mp.context() as m:
                m.setattr(httpx, "post", net)
                g = hl.ProviderBudget(_cfg(root, d), today=lambda: "2026-11-05", today_bj=lambda: "2026-11-05")
                hl.ExternalLLM(model=model, provider="claude", effort=eff, ledger=d / "ledger" / "x.jsonl", key_fn=lambda: FAKE_KEY,
                               guard=g).chat(MSG, thinking=th, max_tokens=100)
            out[f"claude/{model}_{eff}_{th}.body"] = net.calls[0][1]


def window_cache_hit(root: Path, tmp: Path, mp, out: dict) -> None:
    """窗口 / 资源包到期之后读缓存：a94de23 命中直接返回，不发送（B2）。"""
    for arm, day in (("RC", "2026-12-01"), ("RG", "2026-12-01"), ("RGX", "2026-12-01")):
        prov, model, eff, reply, _ = ARMS[arm]
        d = tmp / f"window_{arm}"
        clock = {"v": "2026-11-05"}
        net = Net(reply)
        with mp.context() as m:
            m.setattr(httpx, "post", net)
            g = hl.ProviderBudget(_cfg(root, d), today=lambda: clock["v"], today_bj=lambda: clock["v"])
            llm = hl.ExternalLLM(model=model, provider=prov, effort=eff, ledger=d / "ledger" / "x.jsonl", cache_dir=d / "c",
                                 key_fn=lambda: FAKE_KEY, guard=g)
            r1 = llm.chat(MSG, max_tokens=100)
            clock["v"] = day
            r2 = llm.chat(MSG, max_tokens=100)
        out[f"window/{arm}.hit"] = repr((r2.cached, r2.content == r1.content, len(net.calls)))


# ---------------------------------------------------------------- 助手一次提问（默认配置，契约关闭）
def assistant(tmp: Path, make_ref, assistant_sources, scripted, out: dict) -> None:
    from quantmind.v2.assistant import engine as en
    tr = scripted([{"tool_calls": [{"id": "c1", "type": "function", "function": {"name": "financials", "arguments": json.dumps({"ticker": "600000.SH"})}}]},
                   {"content": json.dumps({"as_of": "2026-10-23", "answer": "营业收入是 123.45 亿元。没有其他数据。", "claims": []}, ensure_ascii=False)}])
    res = en.ask("浦发银行最近一期利润怎么样？", en.AskDeps(cfg=en.load_cfg(), ref=make_ref(), sources_fn=assistant_sources, transport=tr, base_dir=tmp / "assistant"))
    for i, b in enumerate(tr.bodies):
        out[f"assistant/req{i}"] = _bytes(b)
    # 耗时、编号、日期不稳定；配置版本号本来就会变；stop_reason、budget.reserved_rmb 是 U19 新增
    for k in ("latency_s", "request_id", "config_version", "stop_reason", "budget"):
        res.pop(k, None)
    out["assistant/res"] = json.dumps(res, ensure_ascii=False, sort_keys=True, default=str)


def run_all(root: Path, tmp: Path, mp, make_ref, assistant_sources, scripted) -> dict[str, str]:
    """返回 {场景名: 输出文本}。"""
    out: dict[str, str] = {}
    mp.setattr(hl, "is_peak", lambda now=None: False)   # 估算费用分高峰 / 空闲，结果不能依赖跑测试的时刻
    deepseek(tmp, mp, out)
    local(tmp, mp, out)
    errors(tmp, mp, out)
    tool_loop(tmp, out)
    u16(root, tmp, mp, out)
    external_tool_loop(root, tmp, mp, out)
    external_errors(root, tmp, mp, out)
    claude_explicit_effort(root, tmp, mp, out)
    window_cache_hit(root, tmp, mp, out)
    assistant(tmp, make_ref, assistant_sources, scripted, out)
    return out
