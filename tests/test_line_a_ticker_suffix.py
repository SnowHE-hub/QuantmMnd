"""quantmind.line_a.ticker_suffix：不带后缀的股票代码补交易所后缀（T-056 事后改动 1 及其补充）."""
from __future__ import annotations

import json

import pandas as pd
import pytest
from test_line_a_claude_brain import ISO, _rep, _root

from quantmind.line_a import brain
from quantmind.line_a import ticker_suffix as ts
from quantmind.line_a.harness.loop import RunRecord
from quantmind.line_a.ticker_suffix import add_suffix, suffix_memo, whitelist

# 最坏情况：反例里出现的 6 位数全都在当天的白名单里（真实运行时多数不在）
WORST = whitelist(["600519.SH", "300750.SZ", "600000.SH", "300001.SZ", "600520.SH", "000688.SZ", "000016.SZ", "000510.SZ", "000906.SZ",
                   "000001.SZ", "002594.SZ", "601318.SH", "000858.SZ", "430047.BJ"])

# Judge 复核的 46 个应保持原样的反例（judge_sb/out/counter.txt），一字不改
JUDGE_KEEP = [
    "2019-2026 年复合增速", "2025–2026 年度", "报告期 202509 至 202512", "20261113 收盘", "2026-11-13 公告", "联系电话 0755-300750",
    "电话：600519 转 8", "电话 (0755) 300750", "证监许可〔2025〕300001号", "公告编号：2025-600519", "第 600000 号决定书", "约 600000 元",
    "约600000", "超 600000，创新高", "合计 300750", "成交量 300750", "净流入 600000", "市值为 600519", "成本约 600519", "资金达 600000",
    "持股 600000 股", "减持不超过600000股", "股价 600519", "营业收入：600519", "成交额 = 600000", "600519 %", "600519.5 元", "1,600,519",
    "1600519", "６００５１９", "600519.sh", "600519.Sz", "600519.SS", "600519.XSHG", "SH600519", "sh600519", "600519 SH",
    "/data/600519/x.parquet", "ev_600519_a2", "#600519", "科创50 000688 走弱", "上证50 000016 下跌", "中证A500 000510", "中证800 000906 成分股",
    "上证指数 000001", "600519-600520 区间",
]
JUDGE_FIX = [
    ("持仓 600519 贵州茅台", "持仓 600519.SH 贵州茅台"), ("宁德时代（300750）", "宁德时代（300750.SZ）"),
    ("比亚迪 002594、中国平安 601318", "比亚迪 002594.SZ、中国平安 601318.SH"), ("600519。", "600519.SH。"), ("股票代码600519", "股票代码600519.SH"),
    ("关注 000858\n五粮液", "关注 000858.SZ\n五粮液"),
]


def test_judge_list_has_46_keep_and_6_fix():
    assert len(JUDGE_KEEP) == 46 and len(JUDGE_FIX) == 6


@pytest.mark.parametrize("text", JUDGE_KEEP)
def test_judge_counterexamples_stay_unchanged_even_if_whitelisted(text):
    out, ch = add_suffix(text, WORST)
    assert out == text and ch == []


@pytest.mark.parametrize(("text", "want"), JUDGE_FIX)
def test_judge_positive_examples_get_their_suffix(text, want):
    assert add_suffix(text, WORST)[0] == want


@pytest.mark.parametrize("text", ["科创50 000688 走弱", "上证50 000016 下跌", "中证A500 000510", "约600000", "合计 300750", "电话：600519 转 8",
                                  "证监许可〔2025〕300001号", "600519.SS"])
def test_c_a1_codes_not_in_the_day_whitelist_are_never_touched(text):
    """C-A1：白名单只来自当天的结构化 ticker。撞号的指数代码、金额通常根本不在白名单里。"""
    day = whitelist(["600001.SH", "300002.SZ"])
    assert add_suffix(text, day) == (text, [])


def test_whitelist_keeps_only_well_formed_unique_codes():
    got = whitelist(["600519.SH", "000001.SZ", "000001.SH", "bad", None, 600000, "300750.SZ", "300750.SZ", "932000.CSI", "430047.BJ", "600519"])
    assert got == {"600519": "600519.SH", "300750": "300750.SZ", "932000": "932000.CSI", "430047": "430047.BJ"}       # 000001 对应两个：不收
    assert whitelist(None) == {} and whitelist([]) == {}


@pytest.mark.parametrize("text", ["123456 不在白名单", "贵州茅台 600519.SH", "600519.SZ 写错了交易所也不改", "600000元", "上涨 300750 点", "x600519",
                                  "600519x", "6005190"])
def test_more_untouched_cases(text):
    assert add_suffix(text, WORST) == (text, [])


def test_idempotent_and_empty_inputs():
    once, _ = add_suffix("贵州茅台 600519、宁德时代 300750.SZ", WORST)
    assert once == "贵州茅台 600519.SH、宁德时代 300750.SZ"
    assert add_suffix(once, WORST) == (once, [])
    assert add_suffix("", WORST) == ("", []) and add_suffix("600519", {}) == ("600519", []) and add_suffix(None, WORST) == (None, [])


def test_long_text_is_linear_enough():
    """只看前面 16 个字判断前缀：长文字不再按全文切片（Judge P3 的 O(n²)）。"""
    import time
    text = "贵州茅台 600519，" * 8000
    t0 = time.perf_counter()
    out, ch = add_suffix(text, WORST)
    assert len(ch) == 8000 and time.perf_counter() - t0 < 2.0


def test_suffix_memo_touches_only_text_fields():
    memo = {"as_of": ISO, "summary": "关注 600519", "market_view": "300750 走弱", "questions_for_user": ["要不要看 300750？"],
            "flags": [{"ticker": "600519", "action": "caution", "reason": "600519 跌停", "evidence_ids": ["bypass:x:600519"]}],
            "research_requests": [{"ticker": "300750", "roles": ["A2"], "reason": "300750 公告"}]}
    out, log = suffix_memo(memo, WORST)
    assert out["summary"] == "关注 600519.SH" and out["market_view"] == "300750.SZ 走弱" and out["questions_for_user"] == ["要不要看 300750.SZ？"]
    assert out["flags"][0] == {"ticker": "600519", "action": "caution", "reason": "600519.SH 跌停", "evidence_ids": ["bypass:x:600519"]}
    assert out["research_requests"][0]["ticker"] == "300750" and out["research_requests"][0]["reason"] == "300750.SZ 公告"
    assert [x["field"] for x in log] == ["summary", "market_view", "questions_for_user[0]", "flags[0].reason", "research_requests[0].reason"]
    assert memo["summary"] == "关注 600519"
    assert suffix_memo({}, WORST) == ({}, [])


def _fake(monkeypatch, memo, evidence):
    monkeypatch.setattr(brain, "run_role", lambda llm, role, task, meta=None: RunRecord("A0", "ok", memo, evidence=evidence))


def test_brain_run_suffixes_only_day_tickers_after_the_check(tmp_path, monkeypatch):
    """后处理在核对之后，只补当天结构化 ticker 里的代码：正式计划（600000.SH、600001.SH）、F4 候选、备忘的标记和研究请求。"""
    out = _root(tmp_path)
    f4 = tmp_path / "f4.parquet"
    pd.DataFrame({"ticker": ["002594.SZ", "000688.SZ"]}).to_parquet(f4)
    (out / "runs" / ISO / "day_x.json").write_text(json.dumps({"outputs": {"f4": str(f4)}}))
    memo = {"as_of": ISO, "summary": "浦发银行 600000、比亚迪 002594 和宁德时代 300750 需要留意；科创50 000688 走弱；市值 600001 不动",
            "flags": [{"ticker": "600000.SH", "action": "caution", "reason": "浦发银行 600000 一年内涨停 25 次", "evidence_ids": ["e"]},
                      {"ticker": "600001.SH", "action": "caution", "reason": "一年内涨停 25 次", "evidence_ids": ["e"]}],
            "research_requests": [{"ticker": "600000.SH", "roles": ["A2"], "reason": "看 600000 的公告"}]}
    _fake(monkeypatch, memo, {"e": {"evidence_id": "e", "n": 25}})
    res = brain.run(tmp_path, out, ISO, _rep())
    assert [f["ticker"] for f in res["dropped_flags"]] == ["600000.SH"]                    # 原文里的 600000 是没有出处的数：照旧剔除
    assert res["dropped_flags"][0]["reason"] == "浦发银行 600000 一年内涨停 25 次"
    m = json.loads((out / "research/daily" / ISO / "brain_memo.json").read_text(encoding="utf-8"))
    assert m["summary"] == "浦发银行 600000.SH、比亚迪 002594.SZ 和宁德时代 300750 需要留意；科创50 000688 走弱；市值 600001 不动"   # 300750 不在当天的结构化字段里
    assert m["research_requests"][0]["reason"] == "看 600000.SH 的公告"
    rows = [json.loads(x) for x in (out / "brain/flags_ledger.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["ticker"] for r in rows] == ["600001.SH"] and all(r["prompt_rev"] == brain.PROMPT_REV for r in rows)
    assert rows[0]["would_drop_pre_rev"] is False
    run = json.loads((out / "research/daily" / ISO / "brain_run.json").read_text(encoding="utf-8"))
    assert run["prompt_rev"] == brain.PROMPT_REV and {x["to"] for x in run["suffixed"]} == {"600000.SH", "002594.SZ"} and "suffix_error" not in run


def test_would_drop_pre_rev_counts_suffixed_codes_as_numbers(tmp_path, monkeypatch):
    out = _root(tmp_path)
    memo = {"as_of": ISO, "summary": "s",
            "flags": [{"ticker": "600000.SH", "action": "caution", "reason": "浦发银行 600000.SH 一年内涨停 25 次", "evidence_ids": ["e"]},
                      {"ticker": "600001.SH", "action": "caution", "reason": "一年内涨停 25 次", "evidence_ids": ["e"]}]}
    _fake(monkeypatch, memo, {"e": {"evidence_id": "e", "n": 25}})
    res = brain.run(tmp_path, out, ISO, _rep())
    assert res["dropped_flags"] == []                                                        # 核对口径不变：带后缀的代码去掉，两条都保留
    assert [f["would_drop_pre_rev"] for f in res["memo"]["flags"]] == [True, False]         # 按改动前的口径，第一条会被剔除
    assert brain._sourced_share("600000.SH 涨停 25 次", [{"n": 25}]) == 1.0
    assert brain._sourced_share("932000.CSI 涨停 25 次", [{"n": 25}]) == 0.5           # .CSI 不去掉：反方向的副作用（说明里写了）


def test_suffix_failure_keeps_the_unsuffixed_memo_and_records_the_error(tmp_path, monkeypatch):
    """P3：补后缀出任何异常，大脑照常落盘，不失败。"""
    out = _root(tmp_path)
    memo = {"as_of": ISO, "summary": "浦发银行 600000", "flags": [{"ticker": "600000.SH", "action": "caution", "reason": "留意", "evidence_ids": ["e"]}]}
    _fake(monkeypatch, memo, {"e": {"evidence_id": "e"}})

    def boom(*a, **k):
        raise NotImplementedError("pyarrow said no")
    monkeypatch.setattr(ts, "suffix_memo", boom)
    res = brain.run(tmp_path, out, ISO, _rep())
    assert res["status"] == "ok" and res["suffix_error"] == "NotImplementedError" and res["suffixed"] == []
    m = json.loads((out / "research/daily" / ISO / "brain_memo.json").read_text(encoding="utf-8"))
    assert m["summary"] == "浦发银行 600000" and len(m["flags"]) == 1
    assert json.loads((out / "research/daily" / ISO / "brain_run.json").read_text(encoding="utf-8"))["suffix_error"] == "NotImplementedError"
    assert (out / "brain/flags_ledger.jsonl").read_text(encoding="utf-8").count("\n") == 1


def test_brain_prompt_has_the_rule():
    s = brain.BRAIN_SYSTEM
    assert "名称 + 带交易所后缀的代码" in s and "600519.SH" in s and "399006.SZ" in s and "持仓、仓位、市值、成本" in s
    assert "股票、ETF、指数" in s


def test_formal_report_shows_the_suffixed_memo(tmp_path, monkeypatch):
    """日报读的是落盘后的备忘：日报里“大脑的意见”一节是补过后缀的文字（行为测试：真的调 formal.render）。"""
    from quantmind.line_a import formal
    out = _root(tmp_path)
    memo = {"as_of": ISO, "summary": "浦发银行 600000 需要留意",
            "flags": [{"ticker": "600000.SH", "action": "caution", "reason": "浦发银行 600000 留意", "evidence_ids": ["e"]}]}
    _fake(monkeypatch, memo, {"e": {"evidence_id": "e", "symbol": 600000}})      # 证据里有 600000：理由过 70% 规则，标记保留
    rep = _rep() | {"approval": {"research_report_approved": True, "capital_gate": "x", "approved_on": "2026-10-01", "evidence_at_approval": "e"},
                    "kill_switch": False}
    brain.run(tmp_path, out, ISO, rep)
    md = formal.render(rep, out)
    i = md.index("Agent 大脑的意见")
    sec = md[i:md.index("\n## ", i)]
    assert "浦发银行 600000.SH 需要留意" in sec and "600000.SH · caution：浦发银行 600000.SH 留意" in sec
