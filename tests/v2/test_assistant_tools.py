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


@pytest.mark.parametrize("s,allowed,bad", [
    ("净利润 123.4 亿元。", {12340000000.0}, []),
    ("净利润 123.5 亿元。", {12340000000.0}, ["123.5 亿元"]),
    ("涨幅 5.2%。", {5.2}, []),
    ("涨幅 5.3%。", {5.2}, ["5.3%"]),
    ("2025 年 9 月 30 日报告期，600000.SH 与 600000 都是代码。", set(), []),
    ("有 3 条公告。", set(), [])])                        # 小整数计数不当作数量
def test_answer_sentence_number_check(s, allowed, bad):
    assert unsourced_in(s, allowed) == bad
