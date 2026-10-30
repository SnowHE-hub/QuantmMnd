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


# ---------------------------------------------------------------------------- Judge P5.1 复核 B2 / B2'：窗口数字与正常四舍五入
WIN = {"evidence_id": "calc:market:600000.SH:2026-10-23", "close": 12.99, "ret_20d": 1.5637, "ret_60d": 4.843,
       "ret_250d": 25.34, "high_250d": 13.5, "volume_ratio_20d": 0.386,
       "_units": {"close": "元", "ret_20d": "%", "ret_60d": "%", "ret_250d": "%", "high_250d": "元"}}
RC = {"evidence_id": "calc:risk_card:600000.SH:2026-10-23", "beta_252": 0.81, "vol_60_ann_pct": 25.34, "adv20_yuan": 5.2e8,
      "_units": {"beta_252": "", "vol_60_ann_pct": "%", "adv20_yuan": "元"}}


def _wcompose(answer, claims):
    from quantmind.v2.assistant.answer import compose
    return compose({"answer": answer, "claims": claims}, {WIN["evidence_id"]: WIN, RC["evidence_id"]: RC})


def _w(i, text, value, rec, field, unit="%"):
    return {"local_id": i, "claim_type": "reported_fact", "text": text, "value": value, "unit": unit,
            "evidence": [{"evidence_id": rec["evidence_id"], "field": field}]}


def test_claims_and_sentences_with_return_windows_are_kept():
    claims = [_w("c1", "最近 20 日涨幅 1.5637%", 1.5637, WIN, "ret_20d"),
              _w("c2", "60 日涨幅 4.843%", 4.843, WIN, "ret_60d"),
              _w("c3", "近 250 个交易日涨幅 25.34%", 25.34, WIN, "ret_250d"),
              _w("c4", "250 日最高收盘价 13.5 元", 13.5, WIN, "high_250d", "元"),
              _w("c5", "252 日 beta 为 0.81", 0.81, RC, "beta_252", ""),
              _w("c6", "60 日年化波动 25.34%", 25.34, RC, "vol_60_ann_pct"),
              _w("c7", "近 12 个月涨幅 25.34%", 25.34, WIN, "ret_250d"),
              _w("c8", "20 日日均成交额 5.2 亿元", 5.2e8, RC, "adv20_yuan", "元")]
    res = _wcompose("浦发银行最近 20 日涨幅 1.5637%，60 日涨幅 4.843%。最近 20 天涨了约 1.6%，近 250 日最高 13.5 元。", claims)
    assert [c["local_id"] for c in res["claims"]] == [c["local_id"] for c in claims], res["removed"]
    assert res["answer"] == "浦发银行最近 20 日涨幅 1.5637%，60 日涨幅 4.843%。最近 20 天涨了约 1.6%，近 250 日最高 13.5 元。"


@pytest.mark.parametrize("sentence", ["20 日涨了约 1.6%。", "60 日涨幅约 5%。", "量比约 0.4。", "250 日涨幅 25%。", "约 1.56%。"])
def test_normal_rounding_is_not_removed(sentence):
    claims = [_w("c1", "20 日涨幅 1.5637%", 1.5637, WIN, "ret_20d"), _w("c2", "60 日涨幅 4.843%", 4.843, WIN, "ret_60d"),
              _w("c3", "量比 0.386", 0.386, WIN, "volume_ratio_20d", "倍"), _w("c4", "250 日涨幅 25.34%", 25.34, WIN, "ret_250d")]
    assert _wcompose(sentence, claims)["answer"] == sentence


@pytest.mark.parametrize("sentence", ["20 日涨了约 2.6%。", "60 日涨幅约 7%。", "250 日涨幅 30%。"])
def test_wrong_numbers_next_to_windows_still_removed(sentence):
    claims = [_w("c1", "20 日涨幅 1.5637%", 1.5637, WIN, "ret_20d"), _w("c2", "60 日涨幅 4.843%", 4.843, WIN, "ret_60d"),
              _w("c4", "250 日涨幅 25.34%", 25.34, WIN, "ret_250d")]
    assert _wcompose(sentence, claims)["answer"] == ""


@pytest.mark.parametrize("s,allowed,bad", [
    ("净利润 123.4 亿元。", {12340000000.0}, []),
    ("净利润 125 亿元。", {12340000000.0}, ["125 亿元"]),                # 差 1.6 亿 > 半个末位单位 0.5 亿
    ("净利润 123.5 亿元。", {12340000000.0}, ["123.5 亿元"]),            # 差 0.1 亿 > 0.05 亿：已去掉 1% 相对容差
    ("净利润约 123 亿元。", {12340000000.0}, []),                        # 合法舍入
    ("净利润 123.40 亿元。", {12340000000.0}, []),
    ("涨幅 5.2%。", {5.2}, []),
    ("涨幅 5.3%。", {5.2}, ["5.3%"]),
    ("2025 年 9 月 30 日报告期，600000.SH 与 600000 都是代码。", set(), []),
    ("有 3 条公告。", set(), [])])                        # 小整数计数不当作数量
def test_answer_sentence_number_check(s, allowed, bad):
    assert unsourced_in(s, allowed) == bad
