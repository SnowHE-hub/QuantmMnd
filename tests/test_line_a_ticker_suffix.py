"""quantmind.line_a.ticker_suffix：不带后缀的股票代码补交易所后缀（T-056 事后改动 1）."""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest
from test_line_a_claude_brain import ISO, _rep, _root

from quantmind.line_a import brain
from quantmind.line_a.harness.loop import RunRecord
from quantmind.line_a.ticker_suffix import add_suffix, load_codes, suffix_memo

CODES = {"600519": "600519.SH", "300750": "300750.SZ", "399006": "399006.SZ", "600000": "600000.SH", "430047": "430047.BJ", "932000": "932000.CSI"}


@pytest.mark.parametrize(("text", "want"), [
    ("贵州茅台 600519 继续走强", "贵州茅台 600519.SH 继续走强"),
    ("宁德时代(300750)、创业板指399006", "宁德时代(300750.SZ)、创业板指399006.SZ"),
    ("持仓 600519 贵州茅台", "持仓 600519.SH 贵州茅台"),                  # 持仓、仓位后面的代码补上后缀（提示里要求不要这样写，写了也补）
    ("北交所 430047，中证2000 932000", "北交所 430047.BJ，中证2000 932000.CSI"),
    ("600519\n300750", "600519.SH\n300750.SZ"),
])
def test_known_codes_get_their_suffix(text, want):
    out, ch = add_suffix(text, CODES)
    assert out == want
    assert len(ch) == want.count(".S") + want.count(".BJ") + want.count(".CSI") - text.count(".S")


@pytest.mark.parametrize("text", [
    "123456 不在代码表里", "贵州茅台 600519.SH", "600519.SZ 写错了交易所也不改", "600519.sh",       # 未知、已有后缀（含大小写不同）
    "2026-11-13 收盘", "20261113 的数据", "2026年11月13日",                                       # 日期
    "600000元", "600000 元", "600000万", "600000股", "600000 只", "上涨 300750 点",                 # 金额、数量
    "市值 600000", "成本：600000", "余额=600000", "金额 600519", "股价 600519",                        # 金额类的词后面
    "¥600000", "$600000", "-600000", "600000.5", "0.600000", "1,600000",                            # 符号、小数、千分位
    "bypass:2026-11-13:600519", "x600519", "600519x", "/a/600519/b", "id_600519", "#600519", "6005190",  # 编号、路径、更长的数
])
def test_unknown_numbers_dates_amounts_and_ids_are_untouched(text):
    out, ch = add_suffix(text, CODES)
    assert out == text and ch == []


def test_idempotent_and_no_double_suffix():
    once, _ = add_suffix("贵州茅台 600519、宁德时代 300750.SZ", CODES)
    assert once == "贵州茅台 600519.SH、宁德时代 300750.SZ"
    twice, ch = add_suffix(once, CODES)
    assert twice == once and ch == []


def test_empty_inputs():
    assert add_suffix("", CODES) == ("", [])
    assert add_suffix("600519", {}) == ("600519", [])
    assert add_suffix(None, CODES) == (None, [])


def test_load_codes_reads_lake_tables_and_drops_ambiguous_codes(tmp_path):
    lake = tmp_path / "data/lake"
    (lake / "bse").mkdir(parents=True)
    pd.DataFrame({"ts_code": ["600519.SH", "000001.SZ", "300750.SZ", "bad", "600519.SH"]}).to_parquet(lake / "stock_basic_full.parquet")
    pd.DataFrame({"ts_code": ["000001.SH", "399006.SZ", "932000.CSI", "HSI.HI"], "close": [1.0, 2.0, 3.0, 4.0]}).to_parquet(lake / "index_daily.parquet")
    pd.DataFrame({"ts_code": ["430047.BJ"]}).to_parquet(lake / "bse/income.parquet")
    pd.DataFrame({"x": [1]}).to_parquet(lake / "bse/other.parquet")                      # 没有 ts_code 列：跳过
    (lake / "stock_basic.parquet").write_text("not parquet")                              # 坏文件：跳过
    load_codes.cache_clear()
    got = load_codes(str(lake))
    assert got == {"600519": "600519.SH", "300750": "300750.SZ", "399006": "399006.SZ", "932000": "932000.CSI", "430047": "430047.BJ"}
    assert "000001" not in got                                                              # 000001.SZ 和 000001.SH：对不上唯一一个，不补
    assert load_codes(str(tmp_path / "nowhere")) == {}


def test_suffix_memo_touches_only_text_fields():
    memo = {"as_of": ISO, "summary": "关注 600519", "market_view": "399006 走弱", "questions_for_user": ["要不要看 300750？"],
            "flags": [{"ticker": "600519", "action": "caution", "reason": "600519 跌停", "evidence_ids": ["bypass:x:600519"]}],
            "research_requests": [{"ticker": "300750", "roles": ["A2"], "reason": "300750 公告"}]}
    out, log = suffix_memo(memo, CODES)
    assert out["summary"] == "关注 600519.SH" and out["market_view"] == "399006.SZ 走弱" and out["questions_for_user"] == ["要不要看 300750.SZ？"]
    assert out["flags"][0] == {"ticker": "600519", "action": "caution", "reason": "600519.SH 跌停", "evidence_ids": ["bypass:x:600519"]}
    assert out["research_requests"][0]["ticker"] == "300750" and out["research_requests"][0]["reason"] == "300750.SZ 公告"
    assert [x["field"] for x in log] == ["summary", "market_view", "questions_for_user[0]", "flags[0].reason", "research_requests[0].reason"]
    assert memo["summary"] == "关注 600519"                                                 # 原对象不改
    assert suffix_memo({}, CODES) == ({}, [])


def test_brain_run_suffixes_after_the_check_and_marks_prompt_rev(tmp_path, monkeypatch):
    """后处理在核对之后：理由里不带后缀的代码在核对时仍算一个没有出处的数（标记照旧剔除）；写进备忘和台账的文字补上后缀。"""
    out = _root(tmp_path)
    lake = tmp_path / "data/lake"
    lake.mkdir(parents=True)
    pd.DataFrame({"ts_code": ["600000.SH", "600001.SH", "300750.SZ"]}).to_parquet(lake / "stock_basic_full.parquet")
    load_codes.cache_clear()
    memo = {"as_of": ISO, "summary": "浦发银行 600000 和宁德时代 300750 需要留意，市值 600001 不动",
            "flags": [{"ticker": "600000.SH", "action": "caution", "reason": "浦发银行 600000 一年内涨停 25 次", "evidence_ids": ["e"]},
                      {"ticker": "600001.SH", "action": "caution", "reason": "一年内涨停 25 次", "evidence_ids": ["e"]}],
            "research_requests": [{"ticker": "600000.SH", "roles": ["A2"], "reason": "看 600000 的公告"}]}
    monkeypatch.setattr(brain, "run_role", lambda llm, role, task, meta=None: RunRecord("A0", "ok", memo, evidence={"e": {"evidence_id": "e", "n": 25}}))
    res = brain.run(tmp_path, out, ISO, _rep())
    assert [f["ticker"] for f in res["dropped_flags"]] == ["600000.SH"]                    # 原文里的 600000 是没有出处的数：照旧剔除
    assert res["dropped_flags"][0]["reason"] == "浦发银行 600000 一年内涨停 25 次"               # 剔除的标记记的是原文
    m = json.loads((out / "research/daily" / ISO / "brain_memo.json").read_text(encoding="utf-8"))
    assert m["summary"] == "浦发银行 600000.SH 和宁德时代 300750.SZ 需要留意，市值 600001 不动"
    assert m["research_requests"][0]["reason"] == "看 600000.SH 的公告"
    rows = [json.loads(x) for x in (out / "brain/flags_ledger.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["ticker"] for r in rows] == ["600001.SH"] and all(r["prompt_rev"] == brain.PROMPT_REV for r in rows)
    run = json.loads((out / "research/daily" / ISO / "brain_run.json").read_text(encoding="utf-8"))
    assert run["prompt_rev"] == brain.PROMPT_REV and {x["to"] for x in run["suffixed"]} == {"600000.SH", "300750.SZ"}
    load_codes.cache_clear()


def test_brain_prompt_has_the_rule():
    s = brain.BRAIN_SYSTEM
    assert "名称 + 带交易所后缀的代码" in s and "600519.SH" in s and "399006.SZ" in s and "持仓、仓位、市值、成本" in s


def test_formal_report_shows_the_suffixed_memo(tmp_path):
    """日报读的是落盘后的备忘：日报里的大脑意见也是补过后缀的文字。"""
    p = Path(__file__).resolve().parents[1] / "quantmind/line_a/formal.py"
    assert 'out_root / "research/daily" / as_of / "brain_memo.json"' in p.read_text(encoding="utf-8")
