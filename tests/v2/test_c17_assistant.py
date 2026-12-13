"""C17 助手“问证据”：网关 POST /m/v1/assistant/ask（预登记 docs/v2/prereg/C17_assistant_ask.md；D1 事后改动 34）.

模型一律是替身：网关层用假引擎（记下调用），端到端用真实引擎加 conftest 的脚本化假模型（ScriptedTransport，不联网，不需要密钥）。
"""
from __future__ import annotations

import json
import threading

import pytest
from test_assistant_engine import CLOSE, T, good_script
from test_mobile_gateway import Env

from quantmind.v2.assistant import engine as en
from quantmind.v2.mobile_gw import ask as gwask

URL = "/m/v1/assistant/ask"
Q = "浦发银行最近一期利润和股价怎么样？"
BODY = {"question": Q, "code": T, "date": "2026-10-23", "client": "a1.0.0"}
EV1, EV2 = "tushare:income:600000.SH:20250930:20251030", "calc:market:600000.SH:2026-10-23"


def engine_result(**kw) -> dict:
    """引擎结果的样子（只是测试输入，合成数据）。"""
    return {"request_id": "abc", "status": "ok", "error": None, "as_of": "2026-10-23", "tickers": [T],
            "answer": "示例回答。", "claims": [{"local_id": "c1", "text": "示例声明一", "evidence_ids": [EV2, EV1], "status": "verified"}],
            "removed": [{"local_id": "c2", "claim_type": "reported_fact", "text": "示例声明二", "evidence_ids": [EV1], "status": "mismatch"},
                        {"local_id": None, "claim_type": "answer_sentence", "text": "示例被删的句子。", "status": "unsourced_number"}],
            "verification": {"n_claims": 2}, "local_sections": [], "tools_used": ["financials", "market_snapshot"],
            "cost_rmb": 0.03, "budget": {"daily_rmb": 3.0, "remaining_rmb": 2.4, "spent_rmb": 0.6}, "model": "m", "latency_s": 1.0,
            "evidence_versions": {"superseded": [], "withheld": [{"id": "tushare:forecast:x", "ann_date": "20251020"}], "note": "n"},
            "disclaimer": "研究辅助，不构成投资建议", "_sent": {"system": "S", "user": "U", "tools": list(gwask.PUBLIC_TOOLS)}} | kw


class FakeAsker:
    def __init__(self, result=None, exc=None):
        self.calls, self.result, self.exc = [], result or engine_result(), exc

    def __call__(self, question, code, as_of):
        self.calls.append((question, code, as_of))
        if self.exc is not None:
            raise self.exc
        return self.result


@pytest.fixture
def fake():
    return FakeAsker()


@pytest.fixture
def env(tmp_path, fake):
    return Env(tmp_path, assistant=fake)


# ---------------------------------------------------------------------------- 1. 权限
def test_1_owner_only_and_off_by_default(tmp_path, env, fake):
    r = env.call("POST", URL, BODY)
    assert r.status == 200 and r.json["status"] == "ok" and r.json["data"]["format"] == "as-1"
    assert fake.calls == [(Q, T, "2026-10-23")]
    for dev in (env.add_user("u02", False), env.add_user("u03", True)):
        r = env.call("POST", URL, BODY, dev)
        assert r.status == 403 and r.json["code"] == "forbidden"
    assert env.call("POST", URL, BODY, None).status == 401
    assert env.call("GET", URL).status == 404
    assert len(fake.calls) == 1
    (tmp_path / "off").mkdir()
    off = Env(tmp_path / "off")
    r = off.call("POST", URL, BODY)
    assert r.status == 503 and r.json["code"] == "assistant_off"


# ---------------------------------------------------------------------------- 2. 请求体
@pytest.mark.parametrize("extra,code", [
    ({"holdings": [{"ticker": T}]}, "fields"), ({"account": "甲"}, "fields"), ({"tickers": [T]}, "fields"),
    ({"code": "600000"}, "bad_input"), ({"code": "600000.SH\n"}, "bad_input"), ({"date": "2026-13-01"}, "bad_input"),
    ({"date": "20261023"}, "bad_input"), ({"question": "  "}, "bad_input"), ({"question": "问" * 501}, "bad_input"),
    ({"question": 5}, "bad_input"), ({"client": "bad client"}, "bad_input"),
])
def test_2_body_has_exactly_four_keys(env, fake, extra, code):
    r = env.call("POST", URL, BODY | extra)
    assert r.status == 422 and r.json["code"] == code
    assert fake.calls == []


# ---------------------------------------------------------------------------- 3. 隐私
@pytest.mark.parametrize("q", ["我买了 1000 股浦发银行，还能拿吗", "我的持仓里浦发银行怎么样", "成本 10.5 的话浦发银行还要拿吗",
                               "浦发银行 3000 股现在什么情况"])
def test_3_privacy_screen_before_the_engine(env, fake, q):
    r = env.call("POST", URL, BODY | {"question": q})
    assert r.status == 422 and r.json["code"] == "privacy" and "不会发给外部模型" in r.json["reason"]
    assert fake.calls == []
    assert q not in r.body.decode()


def test_3b_the_requested_code_alone_is_not_a_number(env, fake):
    r = env.call("POST", URL, BODY | {"question": "我想看 600000 最近的公告"})
    assert r.status == 200 and len(fake.calls) == 1


# ---------------------------------------------------------------------------- 4. 整形
def test_4_reply_shape_badges_shares_and_nothing_else(env):
    d = env.call("POST", URL, BODY).json["data"]
    assert set(d) == {"format", "state", "answer", "claims", "removed_count", "removed", "tools_used", "evidence_ids", "withheld",
                      "budget", "sent", "code", "as_of", "disclaimer"}
    assert d["state"] == "answered" and d["answer"] == "示例回答。"
    assert d["claims"] == [{"text": "示例声明一", "badge": "已核实", "evidence_ids": [EV2, EV1]},
                           {"text": "示例声明二", "badge": "与证据不符", "evidence_ids": [EV1]},
                           {"text": "示例被删的句子。", "badge": "已删除", "evidence_ids": []}]
    assert d["removed_count"] == 1 and d["removed"] == ["示例被删的句子。"]
    assert d["evidence_ids"] == sorted([EV1, EV2]) and d["tools_used"] == ["financials", "market_snapshot"]
    assert d["withheld"] == ["tushare:forecast:x"]
    assert d["budget"] == {"this_ask_share": 0.01, "remaining_share": 0.8}
    assert d["sent"] == {"system": "S", "user": "U", "tools": list(gwask.PUBLIC_TOOLS)} and d["code"] == T and d["as_of"] == "2026-10-23"
    text = json.dumps(d, ensure_ascii=False)
    for k in ("rmb", "local_sections", "latency", "request_id", "model"):
        assert k not in text, k


@pytest.mark.parametrize("status,state", [("ok", "answered"), ("abstain", "abstain"), ("budget", "budget"), ("network_error", "unreachable"),
                                          ("privacy_refused", "privacy"), ("max_steps", "failed")])
def test_4b_states(status, state):
    assert gwask.shape(engine_result(status=status))["state"] == state


def test_4c_shares_are_none_without_a_daily_limit():
    assert gwask.shape(engine_result(budget={"daily_rmb": 0}))["budget"] == {"this_ask_share": None, "remaining_share": None}


# ---------------------------------------------------------------------------- 5. 引擎的拒绝和错误
@pytest.mark.parametrize("exc,status,code", [(gwask.AskFailed(429, "budget", "今天的助手预算已用完，明天再问"), 429, "budget"),
                                             (gwask.AskFailed(503, "unreachable", "没有配置模型密钥"), 503, "unreachable"),
                                             (gwask.AskFailed(422, "bad_input", "不在股票代码表里"), 422, "bad_input")])
def test_5_engine_failures_map_to_codes(tmp_path, exc, status, code):
    e = Env(tmp_path, assistant=FakeAsker(exc=exc))
    r = e.call("POST", URL, BODY)
    assert r.status == status and r.json["code"] == code and r.json["data"] is None


@pytest.mark.parametrize("exc,status", [(RuntimeError("DEEPSEEK_API_KEY is not set"), 503), (RuntimeError("boom"), 502),
                                        (ConnectionError("down"), 502), (en.AskRefusedError(429, ["x"]), 429),
                                        (en.AskRefusedError(422, ["600000.SH 不在股票代码表里"]), 422)])
def test_5b_engine_asker_maps_engine_errors(monkeypatch, exc, status):
    def boom(*a, **k):
        raise exc
    monkeypatch.setattr(en, "ask", boom)
    a = gwask.EngineAsker(deps_fn=lambda: en.AskDeps(cfg={}, ref=None))
    with pytest.raises(gwask.AskFailed) as e:
        a(Q, T, "2026-10-23")
    assert e.value.status == status and "DEEPSEEK" not in e.value.reason


def test_5c_from_env(monkeypatch):
    monkeypatch.delenv(gwask.OFF_ENV, raising=False)
    assert gwask.from_env() is None
    monkeypatch.setenv(gwask.OFF_ENV, "1")
    a = gwask.from_env()
    assert isinstance(a, gwask.EngineAsker) and a._deps is None          # 第一次提问才建 deps


# ---------------------------------------------------------------------------- 6. 日志
def test_6_audit_has_no_question_or_answer(env):
    env.call("POST", URL, BODY)
    env.call("POST", URL, BODY | {"question": "我买了 1000 股浦发银行，还能拿吗"})
    audit = env.state.rows("audit.jsonl")
    mine = [a for a in audit if a["route"] == "assistant/ask"]
    assert [a["status"] for a in mine] == [200, 422] and all(set(a) == {"at", "device", "uid", "route", "method", "status", "bytes"} for a in mine)
    blob = b"".join(p.read_bytes() for p in env.state.root.rglob("*") if p.is_file()).decode("utf-8", "replace")
    for s in ("浦发银行", "示例回答", "示例声明", "1000 股"):
        assert s not in blob, s


# ---------------------------------------------------------------------------- 7. 端到端：真实引擎 + 假模型
class Boom:
    def __init__(self):
        self.n = 0

    def __call__(self):
        self.n += 1
        raise AssertionError("不该打开持仓库")


@pytest.fixture
def real(tmp_path, make_ref, assistant_sources, scripted, make_tool_call):
    def make(tr=None):
        tr = tr or good_script(scripted, make_tool_call)
        boom = Boom()
        asker = gwask.EngineAsker(deps_fn=lambda: en.AskDeps(cfg=en.load_cfg(), ref=make_ref(), sources_fn=assistant_sources, transport=tr,
                                                             store_fn=boom, base_dir=tmp_path / "assistant"))
        return Env(tmp_path, assistant=asker), tr, boom
    return make


def _msg(body: dict, role: str) -> str:
    return next(m["content"] for m in body["messages"] if m["role"] == role)


def test_7_end_to_end_sent_is_what_the_model_got(real):
    e, tr, boom = real()
    r = e.call("POST", URL, BODY)
    assert r.status == 200, r.body[:300]
    d = r.json["data"]
    assert boom.n == 0 and len(tr.bodies) == 2
    first = tr.bodies[0]
    assert d["sent"]["system"] == _msg(first, "system") and d["sent"]["user"] == _msg(first, "user")
    assert d["sent"]["system"].startswith(en.SYSTEM + gwask.EVIDENCE_RULE) and "反方证据" in d["sent"]["system"]
    assert {t["function"]["name"] for t in first["tools"]} == set(gwask.PUBLIC_TOOLS) == set(d["sent"]["tools"])
    assert d["state"] == "answered" and d["tools_used"] == ["financials", "market_snapshot"]
    badges = [c["badge"] for c in d["claims"]]
    assert badges.count("已核实") == 2 and badges.count("与证据不符") == 2 and badges.count("已删除") == 1
    assert d["removed_count"] == 1 and "77" in d["removed"][0] and str(CLOSE) in d["answer"]
    assert EV1 in d["evidence_ids"] and EV2 in d["evidence_ids"]
    assert set(d["budget"]) == {"this_ask_share", "remaining_share"} and 0 < d["budget"]["this_ask_share"] <= 1
    assert "rmb" not in r.body.decode()


def test_7b_daily_budget_used_up_refuses_before_the_model(real):
    e, tr, _ = real()
    d = e.gw.cfg.assistant.deps().base_dir / "ledger"
    d.mkdir(parents=True)
    (d / f"{en.bj_today()}.jsonl").write_text(json.dumps({"cost_rmb": en.load_cfg()["budget"]["daily_rmb"]}) + "\n", encoding="utf-8")
    r = e.call("POST", URL, BODY)
    assert r.status == 429 and r.json["code"] == "budget" and tr.bodies == []


# ---------------------------------------------------------------------------- 8. 桌面不受影响
def test_8_desktop_system_prompt_unchanged(tmp_path, make_ref, assistant_sources, scripted, make_tool_call):
    tr = good_script(scripted, make_tool_call)
    en.ask(Q, en.AskDeps(cfg=en.load_cfg(), ref=make_ref(), sources_fn=assistant_sources, transport=tr, base_dir=tmp_path / "a"))
    assert _msg(tr.bodies[0], "system").split(gwask.LOOP_TAIL)[0] == en.SYSTEM and gwask.EVIDENCE_RULE not in _msg(tr.bodies[0], "system")


# ---------------------------------------------------------------------------- 9. 写锁
def test_9_ask_does_not_hold_the_write_lock(tmp_path):
    seen = []

    class Probe(FakeAsker):
        def __call__(self, question, code, as_of):
            def other():
                ok = e.gw.write_lock.acquire(blocking=False)
                seen.append(ok)
                if ok:
                    e.gw.write_lock.release()
            t = threading.Thread(target=other)
            t.start()
            t.join()
            return super().__call__(question, code, as_of)
    e = Env(tmp_path, assistant=Probe())
    assert e.call("POST", URL, BODY).status == 200 and seen == [True]


def test_10_judge_p3_9_mismatched_evidence_ids_not_in_top_level(tmp_path):
    """Judge P3-9：与证据不符（BADGE_BAD）声明里可能伪造的证据编号不混入顶层 evidence_ids。"""
    res = engine_result()
    res["removed"][0]["evidence_ids"] = ["fake:fabricated:999"]
    e = Env(tmp_path, assistant=FakeAsker(result=res))
    d = e.call("POST", URL, BODY).json["data"]
    assert "fake:fabricated:999" not in d["evidence_ids"]
    assert d["evidence_ids"] == sorted([EV1, EV2])


def test_11_judge_j17_1_other_six_digit_number_with_first_person_refused(env, fake):
    """Judge P3-11 (J17-1)：问题里含第一人称 + 非当前请求的 6 位数（疑似金额/股数）必须触发 422 privacy；当前代码本身不误拦。"""
    r = env.call("POST", URL, BODY | {"question": "我的 500000 怎么看"})
    assert r.status == 422 and r.json["code"] == "privacy" and fake.calls == []
    r_ok = env.call("POST", URL, BODY | {"question": f"帮我看下 {T[:6]} 最近一期的财务证据"})
    assert r_ok.status == 200


def test_12_upgrade_input_control_chars_and_padding_refused(env, fake):
    """C17 事后改动 3：控制字符、行分隔符与超长空白填充均 422 bad_input，不触碰引擎。"""
    for bad_q in ("利润\x00怎么样", "利润\u2028怎么样", "利润\u2029怎么样", " " * 1001 + "利润"):
        r = env.call("POST", URL, BODY | {"question": bad_q})
        assert r.status == 422 and r.json["code"] == "bad_input"
    assert fake.calls == []


def test_13_upgrade_shape_defensive_sanitization_and_disclaimer_gate(tmp_path):
    """C17 事后改动 3：shape 容忍异常非字典项、过滤空白证据编号，并屏蔽触发隐私闸的 disclaimer。"""
    res = engine_result()
    res["claims"] = [res["claims"][0] | {"evidence_ids": [EV1, "", "  ", EV2]}, "bad-item"]
    res["removed"] = [res["removed"][0], None, res["removed"][1]]
    res["disclaimer"] = "仅供参考，勿投入 500000 元"
    e = Env(tmp_path, assistant=FakeAsker(result=res))
    d = e.call("POST", URL, BODY).json["data"]
    assert d["disclaimer"] is None
    assert d["evidence_ids"] == sorted([EV1, EV2])
    assert len(d["claims"]) == 3


def test_14_judge_r3_non_string_and_blank_disclaimer_and_bad_ev_ids(tmp_path):
    """Judge P3-R3-1/2 (杀掉 J17R3-7)：非字符串/纯空白 disclaimer 归 None；裸字符串或非可迭代 evidence_ids 安全返回空。"""
    for bad_disc in (123, ["a"], "   ", "\t\n"):
        res = engine_result(disclaimer=bad_disc)
        assert gwask.shape(res)["disclaimer"] is None
    assert gwask._ev_ids("EV1") == [] and gwask._ev_ids(123) == []
    res = engine_result()
    res["claims"] = [res["claims"][0] | {"evidence_ids": "EV1"}, res["claims"][0] | {"evidence_ids": 123}]
    e = Env(tmp_path, assistant=FakeAsker(result=res))
    d = e.call("POST", URL, BODY).json["data"]
    assert d["evidence_ids"] == [] and all(c["evidence_ids"] == [] for c in d["claims"] if c["badge"] == "已核实")
