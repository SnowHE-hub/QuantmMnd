"""V2 S1：助手的公开数据工具——只认允许的代码、带证据编号与单位、比例换成 %、F7 的句子数字检查."""
from __future__ import annotations

import pandas as pd
import pytest

from quantmind.v2.assistant.answer import unsourced_in
from quantmind.v2.assistant.tools import build_tools, risk_card


def test_tools_reject_tickers_not_in_the_question(assistant_sources):
    tools = {t.name: t for t in build_tools(assistant_sources("2026-10-23"), ["600000.SH"])}
    assert "error" in tools["financials"].fn(ticker="300750.SZ")
    assert tools["financials"].fn(ticker="600000.sh")["tables"]["income"][0]["evidence_id"].startswith("tushare:income:600000.SH")


def test_market_snapshot_numbers(assistant_sources):
    tools = {t.name: t for t in build_tools(assistant_sources("2026-10-23"), ["600000.SH"])}
    rec = tools["market_snapshot"].fn(ticker="600000.SH")["record"]
    days = pd.bdate_range("2025-09-01", "2026-10-23")
    c = [10.0 + 0.01 * i for i in range(len(days))]
    assert rec["evidence_id"] == "calc:market:600000.SH:2026-10-23" and rec["close"] == pytest.approx(c[-1])
    assert rec["ret_20d"] == pytest.approx((c[-1] / c[-21] - 1) * 100, abs=1e-4) and rec["_units"]["ret_20d"] == "%"
    assert rec["high_250d"] == pytest.approx(c[-1]) and rec["low_250d"] == pytest.approx(c[-250])


def test_risk_card_percent_fields_and_missing():
    cards = pd.DataFrame({"evidence_id": ["calc:risk_card:600000.SH:2026-10-23"], "beta_252": [0.8], "vol_60_ann": [0.2534]},
                         index=pd.Index(["600000.SH"], name="ticker"))
    rec = risk_card(cards, "600000.SH", "2026-10-23")["record"]
    assert rec["vol_60_ann_pct"] == pytest.approx(25.34) and rec["_units"]["vol_60_ann_pct"] == "%" and rec["beta_252"] == 0.8
    assert "error" in risk_card(cards, "300750.SZ", "2026-10-23") and "error" in risk_card(None, "600000.SH", "2026-10-23")


def test_market_snapshot_for_ticker_missing_from_price_panel(assistant_sources):
    """代码表里有、价格面板里没有的股票：返回"没有行情"，不抛 TypeError（Judge P5.1 §7，根因在 prices.history）。"""
    tools = {t.name: t for t in build_tools(assistant_sources("2026-10-23"), ["688981.SH"])}
    out = tools["market_snapshot"].fn(ticker="688981.SH")
    assert "没有这只股票" in out["error"]


MKT = {"evidence_id": "calc:market:600000.SH:2026-10-23", "trade_date": "2026-10-23", "close": 12.99, "ret_20d": 1.56,
       "ret_60d": 4.84, "_units": {"close": "元", "ret_20d": "%", "ret_60d": "%"}}
INC = {"evidence_id": "tushare:income:600000.SH:20250930:20251030", "end_date": "20250930", "ann_date": "20251030",
       "n_income_attr_p": 12340000000.0, "_units": {"n_income_attr_p": "元"}}
EV = {MKT["evidence_id"]: MKT, INC["evidence_id"]: INC}


def _compose(answer, claims):
    from quantmind.v2.assistant.answer import compose
    return compose({"answer": answer, "claims": claims}, EV)


def _fact(i, text, value, eid, field):
    return {"local_id": i, "claim_type": "reported_fact", "text": text, "value": value, "unit": "元",
            "evidence": [{"evidence_id": eid, "field": field}]}


def test_answer_numbers_only_from_cited_fields_not_ids_dates_or_other_fields():
    res = _compose("收盘 12.99 元。每股约 60 元。相当于 2025 元。市盈率 5 倍。成交量放大 2 倍。归母净利润 123.4 亿元。",
                   [_fact("c1", "最近收盘价 12.99 元", 12.99, MKT["evidence_id"], "close"),
                    _fact("c2", "归母净利润 123.4 亿元", 12340000000.0, INC["evidence_id"], "n_income_attr_p")])
    assert res["answer"] == "收盘 12.99 元。归母净利润 123.4 亿元。"
    gone = {r["text"] for r in res["removed"] if r["claim_type"] == "answer_sentence"}
    assert gone == {"每股约 60 元。", "相当于 2025 元。", "市盈率 5 倍。", "成交量放大 2 倍。"}


def test_claim_text_numbers_below_ten_are_checked_too():
    res = _compose("", [_fact("c1", "收盘 12.99 元，市盈率 5 倍", 12.99, MKT["evidence_id"], "close")])
    assert res["claims"] == [] and res["removed"][0]["status"] == "unsourced_number"


def test_reported_fact_with_only_an_evidence_id_is_not_accepted():
    res = _compose("", [{"local_id": "c1", "claim_type": "reported_fact", "text": "审计意见为保留意见，存在退市风险",
                         "evidence": [{"evidence_id": INC["evidence_id"]}]}])
    assert res["claims"] == [] and res["removed"][0]["status"] == "unverifiable"


def test_rounded_answer_numbers_within_one_percent_pass():
    res = _compose("归母净利润约 123 亿元。收盘约 13 元。",
                   [_fact("c2", "归母净利润 123.4 亿元", 12340000000.0, INC["evidence_id"], "n_income_attr_p"),
                    _fact("c1", "最近收盘价 12.99 元", 12.99, MKT["evidence_id"], "close")])
    assert res["answer"] == "归母净利润约 123 亿元。收盘约 13 元。"


@pytest.mark.parametrize("s,allowed,bad", [
    ("净利润 123.4 亿元。", {12340000000.0}, []),
    ("净利润 123.5 亿元。", {12340000000.0}, ["123.5 亿元"]),
    ("涨幅 5.2%。", {5.2}, []),
    ("涨幅 5.3%。", {5.2}, ["5.3%"]),
    ("2025 年 9 月 30 日报告期，600000.SH 与 600000 都是代码。", set(), []),
    ("有 3 条公告。", set(), [])])                        # 小整数计数不当作数量
def test_answer_sentence_number_check(s, allowed, bad):
    assert unsourced_in(s, allowed) == bad
