"""V2 S1：助手引擎——替身 LLM（不消耗额度）跑完整的工具循环、F7 校验删掉核不上的声明和句子、单次 / 每日预算、账本、错误."""
from __future__ import annotations

import json

import pandas as pd
import pytest

from quantmind.line_a.harness.llm import TLSInterceptionError
from quantmind.v2.assistant import engine as en

T = "600000.SH"
DAYS = pd.bdate_range("2025-09-01", "2026-10-23")
CLOSE = round(10.0 + 0.01 * (len(DAYS) - 1), 2)
INC = f"tushare:income:{T}:20250930:20251030"
MKT = f"calc:market:{T}:2026-10-23"


def final(answer, claims, **kw):
    return {"content": json.dumps({"as_of": "2026-10-23", "tickers": [T], "answer": answer, "claims": claims, **kw},
                                  ensure_ascii=False)}


def fact(i, text, value, unit, eid, field):
    return {"local_id": i, "claim_type": "reported_fact", "text": text, "value": value, "unit": unit,
            "evidence": [{"evidence_id": eid, "field": field}]}


@pytest.fixture
def deps(tmp_path, make_ref, assistant_sources):
    def make(transport, **kw):
        return en.AskDeps(cfg=en.load_cfg(), ref=make_ref(), sources_fn=assistant_sources, transport=transport,
                          base_dir=tmp_path / "assistant", **kw)
    return make


def good_script(scripted, make_tool_call):
    return scripted([
        {"tool_calls": [make_tool_call("financials", 1, ticker=T), make_tool_call("market_snapshot", 2, ticker=T)]},
        final(f"浦发银行最近一期归母净利润 123.4 亿元。最近收盘价 {CLOSE} 元。估计还能涨到 77 元。",
              [fact("c1", "2025 年三季报归母净利润 123.4 亿元", 12340000000.0, "元", INC, "n_income_attr_p"),
               fact("c2", f"最近收盘价 {CLOSE} 元", CLOSE, "元", MKT, "close"),
               fact("c3", "营业收入 999 亿元", 99900000000.0, "元", INC, "total_revenue"),
               {"local_id": "c4", "claim_type": "reported_fact", "text": "市盈率 15 倍", "value": 15.0, "unit": "倍",
                "evidence": [{"evidence_id": "made:up:1", "field": "pe"}]}])])


def test_tool_loop_and_f7_removes_unverified_claims_and_sentences(deps, scripted, make_tool_call):
    tr = good_script(scripted, make_tool_call)
    res = en.ask("浦发银行最近一期利润和股价怎么样？", deps(tr))
    assert res["status"] == "ok" and res["tickers"] == [T] and res["tools_used"] == ["financials", "market_snapshot"]
    assert [c["local_id"] for c in res["claims"]] == ["c1", "c2"] and all(c["status"] == "verified" for c in res["claims"])
    removed = {(r["local_id"], r["status"]) for r in res["removed"]}
    assert ("c3", "mismatch") in removed and ("c4", "missing_evidence") in removed
    assert any(r["claim_type"] == "answer_sentence" and "77" in r["text"] for r in res["removed"])
    assert "123.4 亿元" in res["answer"] and str(CLOSE) in res["answer"] and "77 元" not in res["answer"]
    v = res["verification"]
    assert v["n_claims"] == 4 and v["n_passed"] == 2 and v["n_answer_sentences_removed"] == 1
    # 发给模型的工具结果里带着证据编号（F7 只认本次工具实际返回过的记录）
    tool_msgs = [m["content"] for m in tr.bodies[1]["messages"] if m["role"] == "tool"]
    assert any(INC in m for m in tool_msgs) and any(MKT in m for m in tool_msgs)


def test_ledger_and_ask_log_written_without_question_text(deps, scripted, make_tool_call, tmp_path):
    res = en.ask("浦发银行最近一期利润和股价怎么样？", deps(good_script(scripted, make_tool_call)))
    base = tmp_path / "assistant"
    led = (base / "ledger" / f"{res['budget']['date_bj']}.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(led) == 2 and all("cost_rmb" in json.loads(x) for x in led)
    log = (base / "asks.jsonl").read_text(encoding="utf-8")
    assert "浦发银行最近一期" not in log and json.loads(log.splitlines()[-1])["question_sha256"]
    assert res["budget"]["n_llm_calls"] == 2 and res["budget"]["spent_rmb"] == pytest.approx(res["cost_rmb"])


def test_disallowed_ticker_tool_call_is_refused(deps, scripted, make_tool_call):
    tr = scripted([{"tool_calls": [make_tool_call("financials", 1, ticker="300750.SZ")]},
                   final("数据里没有。", [], abstain=True, abstain_reason="没有数据")])
    res = en.ask("浦发银行怎么样", deps(tr))
    tool_msgs = [m["content"] for m in tr.bodies[1]["messages"] if m["role"] == "tool"]
    assert "不在本次提问允许的股票里" in tool_msgs[0] and res["status"] == "abstain"


def test_no_holdings_tool_is_offered_to_the_model(deps, scripted):
    tr = scripted([final("数据里没有。", [])])
    en.ask("600000.SH 怎么样", deps(tr))
    names = {t["function"]["name"] for t in tr.bodies[0]["tools"]}
    assert names == {"financials", "forecasts", "audit_pledge", "announcements", "event_chains", "risk_card",
                     "market_snapshot", "pillar_scores", "market_regime"}
    assert not any("hold" in n or "diagnos" in n or "position" in n for n in names)


def test_daily_budget_exhausted_refuses_before_any_call(deps, scripted, tmp_path):
    d = tmp_path / "assistant" / "ledger"
    d.mkdir(parents=True)
    day = en.bj_today()
    (d / f"{day}.jsonl").write_text(json.dumps({"cost_rmb": en.load_cfg()["budget"]["daily_rmb"]}) + "\n", encoding="utf-8")
    tr = scripted([final("x", [])])
    with pytest.raises(en.AskRefusedError) as e:
        en.ask("600000.SH 怎么样", deps(tr))
    assert e.value.code == 429 and "已用完" in e.value.reasons[0] and tr.bodies == []


def test_per_request_budget_stops_the_loop_and_reports_cost(deps, scripted, make_tool_call):
    big = {"prompt_tokens": 1_000_000, "completion_tokens": 0}               # 估算 1～2 元，超过单次上限 0.30
    tr = scripted([{"tool_calls": [make_tool_call("market_snapshot", 1, ticker=T)], "usage": big},
                   final("不会到这里", [])])
    res = en.ask("600000.SH 怎么样", deps(tr))
    assert res["status"] == "budget" and "预算上限" in res["error"] and len(tr.bodies) == 1
    assert res["cost_rmb"] >= 1.0 and res["budget"]["spent_rmb"] >= 1.0 and res["answer"] == ""


def test_config_rejects_model_without_price(tmp_path):
    import yaml
    cfg = en.load_cfg()
    cfg["llm"]["model"] = "deepseek-unknown"
    p = tmp_path / "a.yaml"
    p.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    with pytest.raises(ValueError, match="没有价格"):
        en.load_cfg(p)


def test_daily_cap_reserves_one_worst_case_call(deps, scripted, tmp_path):
    cfg = en.load_cfg()
    w = en.worst_call_rmb(cfg)
    assert 0 < w < cfg["budget"]["per_request_rmb"] * 2
    d = tmp_path / "assistant" / "ledger"
    d.mkdir(parents=True)
    (d / f"{en.bj_today()}.jsonl").write_text(json.dumps({"cost_rmb": cfg["budget"]["daily_rmb"] - w * 0.5}) + "\n",
                                              encoding="utf-8")
    tr = scripted([final("x", [])])
    with pytest.raises(en.AskRefusedError) as e:              # 剩余不够预留一次最坏调用：不调用
        en.ask("600000.SH 怎么样", deps(tr))
    assert e.value.code == 429 and tr.bodies == []
    b = en.budget_status(cfg, tmp_path / "assistant")
    assert b["per_request_max_rmb"] == pytest.approx(cfg["budget"]["per_request_rmb"] + w, abs=1e-6)


@pytest.mark.parametrize("q,code", [("", 422), ("x" * 501, 422)])
def test_input_validation(deps, scripted, q, code):
    with pytest.raises(en.AskRefusedError) as e:
        en.ask(q, deps(scripted([])))
    assert e.value.code == code


def test_ticker_resolution(make_ref):
    ref = make_ref()
    assert sorted(en.resolve_tickers("宁德时代和 600000 怎么样", None, ref, 3)[0]) == ["300750.SZ", "600000.SH"]
    tk, errs = en.resolve_tickers("x", ["600001.SH", "abc"], ref, 3)
    assert tk == [] and len(errs) == 2
    tk, errs = en.resolve_tickers("600000.SH 300750.SZ 688981.SH 830799.BJ", None, ref, 3)
    assert len(tk) == 3 and errs and "最多" in errs[0]
    assert en.resolve_tickers("已退市怎么样", None, ref, 3)[0] == []          # 已退市的简称不自动识别


def test_tls_interception_is_reported_not_retried(deps, scripted):
    tr = scripted([TLSInterceptionError("certificate verification failed")])
    res = en.ask("600000.SH 怎么样", deps(tr))
    assert res["status"] == "network_error" and "certificate" in res["error"] and len(tr.bodies) == 1


def test_llm_http_error_propagates_for_the_api_to_map(deps, scripted):
    with pytest.raises(RuntimeError, match="HTTP 500"):
        en.ask("600000.SH 怎么样", deps(scripted([RuntimeError("LLM request failed: HTTP 500 boom")])))


def test_computed_claim_checked_by_recomputation(deps, scripted, make_tool_call):
    tr = scripted([{"tool_calls": [make_tool_call("financials", 1, ticker=T)]},
                   final("归母净利润约占营业收入的 27.02%。",
                         [fact("c1", "归母净利润 123.4 亿元", 12340000000.0, "元", INC, "n_income_attr_p"),
                          fact("c2", "营业收入 456.7 亿元", 45670000000.0, "元", INC, "total_revenue"),
                          {"local_id": "c3", "claim_type": "computed", "text": "净利润 / 营收 = 27.02%", "value": 27.02,
                           "unit": "%", "formula": "c1/c2*100", "inputs": ["c1", "c2"]},
                          {"local_id": "c4", "claim_type": "computed", "text": "净利润 / 营收 = 35%", "value": 35.0,
                           "unit": "%", "formula": "c1/c2*100", "inputs": ["c1", "c2"]}])])
    res = en.ask("600000.SH 利润率", deps(tr))
    assert {c["local_id"] for c in res["claims"]} == {"c1", "c2", "c3"}
    assert next(r for r in res["removed"] if r["local_id"] == "c4")["status"] == "mismatch"
    assert "27.02%" in res["answer"]
