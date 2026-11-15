"""quantmind.line_a.ticker_suffix：名称和代码挨在一起时才补交易所后缀（T-056 事后改动 1 的第二次补充，包含规则）."""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest
from test_line_a_claude_brain import ISO, _rep, _root

from quantmind.line_a import brain
from quantmind.line_a import ticker_suffix as ts
from quantmind.line_a.harness.loop import RunRecord
from quantmind.line_a.ticker_suffix import add_suffix, suffix_memo, whitelist

NAMES = {"600519.SH": "贵州茅台", "300750.SZ": "宁德时代", "600000.SH": "浦发银行", "002594.SZ": "比亚迪", "601318.SH": "中国平安", "000858.SZ": "五粮液",
         "000688.SZ": "国城矿业", "000016.SZ": "深康佳A", "000510.SZ": "新金路", "000906.SZ": "浙商中拓", "000922.SZ": "佳电股份", "000903.SZ": "云内动力",
         "000001.SZ": "平安银行", "600225.SH": "*ST天津", "300001.SZ": "特锐德", "600520.SH": "文一科技", "688072.SH": "拓荆科技"}
WORST = whitelist(NAMES, NAMES)                    # 最坏情况：用到的代码全在白名单里（第 6 条起不再剔除撞号的）

# Judge 第一轮的 46 条应保持原样（judge_sb/out/counter.txt）
JUDGE_KEEP_1 = [
    "2019-2026 年复合增速", "2025–2026 年度", "报告期 202509 至 202512", "20261113 收盘", "2026-11-13 公告", "联系电话 0755-300750",
    "电话：600519 转 8", "电话 (0755) 300750", "证监许可〔2025〕300001号", "公告编号：2025-600519", "第 600000 号决定书", "约 600000 元",
    "约600000", "超 600000，创新高", "合计 300750", "成交量 300750", "净流入 600000", "市值为 600519", "成本约 600519", "资金达 600000",
    "持股 600000 股", "减持不超过600000股", "股价 600519", "营业收入：600519", "成交额 = 600000", "600519 %", "600519.5 元", "1,600,519",
    "1600519", "６００５１９", "600519.sh", "600519.Sz", "600519.SS", "600519.XSHG", "SH600519", "sh600519", "600519 SH",
    "/data/600519/x.parquet", "ev_600519_a2", "#600519", "科创50 000688 走弱", "上证50 000016 下跌", "中证A500 000510", "中证800 000906 成分股",
    "上证指数 000001", "600519-600520 区间",
]
# Judge 第二轮的 38 条应保持原样（judge_sb/r_a.py）
JUDGE_KEEP_2 = [
    "科创50（000688）走弱", "科创50(000688)", "科创50、000688", "上证50指数（000016）", "中证A500指数代码 000510", "中证红利指数，000922 走强",
    "中证800 成分 000906", "科创 50 000688", "上证50ETF 对应指数 000016", "中证100【000903】", "跟踪科创50指数000688", "上证50(000016.SH 以外的写法) 000016",
    "仓位 600000", "市值是 600519", "金额是 600000", "累计 600000", "增至 600000", "从 600000 降至 500000", "净买入 600000", "成交 300750", "共 600000",
    "600000 美元", "600000 港元", "600000（元）", "600000 人民币", "600000 shares", "大约 600000", "约为 600000", "不超过 600000", "至少 600000",
    "持仓 600000 股中的 300750", "冻结 600000", "600000~600519", "600000 至 600519", "600000–600519", "电话 021－600000", "Tel 600000", "邮编 600000",
]
# 两轮里原来“应补”的 14 条，按新口径（名称和代码挨在一起才补，五种写法）的结果
JUDGE_OLD_FIX = [
    ("持仓 600519 贵州茅台", "持仓 600519.SH 贵州茅台"), ("宁德时代（300750）", "宁德时代（300750.SZ）"), ("比亚迪 002594、中国平安 601318", "比亚迪 002594.SZ、中国平安 601318.SH"),
    ("600519。", None), ("股票代码600519", None), ("关注 000858\n五粮液", None),
    ("持仓 600519 贵州茅台", "持仓 600519.SH 贵州茅台"), ("宁德时代（300750）", "宁德时代（300750.SZ）"), ("比亚迪 002594、中国平安 601318", "比亚迪 002594.SZ、中国平安 601318.SH"),
    ("股票代码600519", None), ("关注 000858\n五粮液", None), ("其中 600000 浦发银行跌 5%", "其中 600000.SH 浦发银行跌 5%"), ("上证50成分股浦发银行 600000", "上证50成分股浦发银行 600000.SH"),
    ("近 20 日 600519 跌 5%", None),
]
# 我自己写的 30 条反例（不照抄 Judge 的）：名称不完整、隔了别的字、单位、撞号、括号不配对、更长的数
MY_KEEP = [
    "浦发银行 600000 股已质押", "浦发银行600000元", "贵州茅台 600519%", "据统计 600519 次", "上证指数 000001 收涨", "科创50（000688）", "中证A500（000510）",
    "浦发银行 600000.SH", "浦发银行（600000.SH）", "600519 号文件", "茅台 600519", "贵州茅台，600519", "贵州茅台：600519", "贵州茅台 和 600519",
    "贵州茅台的代码是 600519", "600519 茅台", "（600519）贵州茅台", "贵州茅台 600519600520", "贵州茅台 6005190", "贵州茅台 600519x",
    "贵州茅台 v600519", "宁德时代 300750 万", "比亚迪(002594", "比亚迪（002594】", "300750（宁德时代", "300750（宁德）", "沪深300 000300",
    "某公司 123456", "中国平安 601318 手", "五粮液 000858 美元",
    # 第五种写法（代码 名称）加进来之后补的反例
    "600000 股", "000688 科创50", "600519\n贵州茅台", "600519 贵州", "600519 宁德时代", "600519，贵州茅台", "600519 的贵州茅台",
    # 第 6 条：宽单位表、所有写法都不跨行
    "贵州茅台 600519 块", "贵州茅台 600519 千元", "贵州茅台 600519 人民币", "贵州茅台 600519 RMB", "贵州茅台 600519 shares", "贵州茅台 600519 点",
    "贵州茅台 600519 张", "宁德时代 300750 号", "贵州茅台\n600519", "贵州茅台（\n600519）", "600519（\n贵州茅台）", "贵州茅台\r\n600519",
    "600519\r\n贵州茅台", "贵州茅台 600519 股东减持", "贵州茅台\n（600519）", "贵州茅台（600519\n）", "600519\n（贵州茅台）", "600519（贵州茅台\n）",
]
MY_FIX = [
    ("贵州茅台 600519 今日上涨", "贵州茅台 600519.SH 今日上涨"), ("宁德时代(300750)", "宁德时代(300750.SZ)"), ("300750（宁德时代）", "300750.SZ（宁德时代）"),
    ("300750(宁德时代)", "300750.SZ(宁德时代)"), ("比亚迪  002594", "比亚迪  002594.SZ"), ("ST天津 600225 停牌", "ST天津 600225.SH 停牌"),
    ("中国平安（601318），五粮液 000858。", "中国平安（601318.SH），五粮液 000858.SZ。"), ("关注浦发银行 600000、平安银行 000001", "关注浦发银行 600000.SH、平安银行 000001.SZ"),
    ("（宁德时代 300750）", "（宁德时代 300750.SZ）"), ("贵州茅台\t600519", "贵州茅台\t600519.SH"),
    # 第五种写法：代码 名称
    ("688072 拓荆科技", "688072.SH 拓荆科技"), ("688072 拓荆科技（重组申请已获受理，波动高）", "688072.SH 拓荆科技（重组申请已获受理，波动高）"),
    ("600519 贵州茅台", "600519.SH 贵州茅台"), ("600225 *ST天津", "600225.SH *ST天津"), ("（600519 贵州茅台）", "（600519.SH 贵州茅台）"),
    # 第 6 条：不再剔除和指数撞号的代码；旁边是这只股票自己的简称就补
    ("平安银行 000001", "平安银行 000001.SZ"), ("国城矿业 000688", "国城矿业 000688.SZ"), ("新金路（000510）", "新金路（000510.SZ）"),
    ("000688 国城矿业", "000688.SZ 国城矿业"), ("深康佳A（000016）", "深康佳A（000016.SZ）"), ("贵州茅台　600519", "贵州茅台　600519.SH"),
]


def test_case_counts():
    assert len(JUDGE_KEEP_1) == 46 and len(JUDGE_KEEP_2) == 38 and len(JUDGE_OLD_FIX) == 14 and len(MY_KEEP) >= 30 and len(MY_FIX) >= 10
    assert not set(MY_KEEP) & set(JUDGE_KEEP_1 + JUDGE_KEEP_2)


@pytest.mark.parametrize("text", JUDGE_KEEP_1 + JUDGE_KEEP_2 + MY_KEEP)
def test_counterexamples_stay_unchanged(text):
    assert add_suffix(text, WORST) == (text, [])


@pytest.mark.parametrize(("text", "want"), JUDGE_OLD_FIX + MY_FIX)
def test_only_name_next_to_code_gets_a_suffix(text, want):
    assert add_suffix(text, WORST)[0] == (want or text)


def test_whitelist_drops_ambiguous_and_nameless_codes_but_keeps_index_collisions():
    wl = whitelist(["600519.SH", "000688.SZ", "000001.SZ", "300750.SZ", "999999.SH", "bad", None, "932000.CSI", "000001.SH"], {**NAMES, "000001.SH": "假股票"})
    assert set(wl) == {"600519", "300750", "000688"}          # 000001 对应 .SZ、.SH 两个；999999 没有名称；CSI 不是股票；000688 撞号但照收（第 6 条）
    assert wl["600519"] == ("600519.SH", ("贵州茅台",)) and whitelist(["600225.SH"], NAMES)["600225"][1] == ("*ST天津", "天津", "ST天津")
    assert whitelist(["000016.SZ"], NAMES) == {"000016": ("000016.SZ", ("深康佳A",))}


def test_worst_case_full_lake_table_never_suffixes_a_lone_code():
    """最坏情况：lake 里全部股票都在白名单里。代码旁边没有名称时一个都不补。"""
    lake = Path("/home/lenovo/projects/quantmind/data/lake")
    if not (lake / "stock_basic_full.parquet").is_file():
        pytest.skip("没有 lake")
    names = ts.load_reference(str(lake))
    wl = whitelist(names, names)
    assert len(wl) > 4000
    for d, (code, forms) in list(wl.items()):
        for t in (f"关注 {d} 走势", f"{d}", f"（{d}）", f"代码 {d}", f"持仓 {d}", f"{d} 股"):
            assert add_suffix(t, wl) == (t, []), t
        assert add_suffix(f"{forms[0]} {d}", wl)[0] == f"{forms[0]} {code}"
        assert add_suffix(f"{d} {forms[0]}", wl)[0] == f"{code} {forms[0]}"
    # 名称和代码对不上：每个代码配上别的股票的名称（“X 名称不符”），一个都不补
    codes = list(wl)
    for i, d in enumerate(codes):
        other = wl[codes[(i + 1) % len(codes)]][1][0]
        if any(other.startswith(f) or f.startswith(other) for f in wl[d][1]):
            continue
        for t in (f"{d} {other}", f"{other} {d}", f"{d}（{other}）", f"{other}（{d}）"):
            assert add_suffix(t, wl) == (t, []), t
    for t in JUDGE_KEEP_1 + JUDGE_KEEP_2 + MY_KEEP:
        assert add_suffix(t, wl) == (t, []), t


def test_load_reference_reads_names(tmp_path):
    lake = tmp_path / "lake"
    lake.mkdir()
    pd.DataFrame({"ts_code": ["600519.SH", "000688.SZ"], "name": ["贵州茅台", "国城矿业"]}).to_parquet(lake / "stock_basic_full.parquet")
    ts.load_reference.cache_clear()
    assert ts.load_reference(str(lake)) == {"600519.SH": "贵州茅台", "000688.SZ": "国城矿业"}
    assert ts.load_reference(str(tmp_path / "nowhere")) == {}
    ts.load_reference.cache_clear()


# 第 6 条：在 lake 的指数表上逐一核实过撞号（~/c3_scratch/app_b5/index_check.out）；这里锁住几只
@pytest.mark.parametrize(("digits", "stock", "index_name"), [("000001", "平安银行", "上证指数"), ("000688", "国城矿业", "科创50"), ("000510", "新金路", "中证A500"),
                                                             ("000016", "深康佳A", "上证50"), ("000906", "浙商中拓", "中证800")])
def test_index_collisions_follow_the_name(digits, stock, index_name):
    code = WORST[digits][0]
    for t in (f"{stock} {digits}", f"{stock}（{digits}）", f"{digits}（{stock}）", f"{digits} {stock}"):
        assert add_suffix(t, WORST)[0] == t.replace(digits, code)
    for t in (f"{index_name} {digits}", f"{index_name}（{digits}）", f"{index_name}({digits})", f"{digits}（{index_name}）", f"{digits} {index_name}"):
        assert add_suffix(t, WORST) == (t, [])


def test_idempotent_and_empty_inputs():
    once, _ = add_suffix("贵州茅台 600519、宁德时代 300750.SZ", WORST)
    assert once == "贵州茅台 600519.SH、宁德时代 300750.SZ" and add_suffix(once, WORST) == (once, [])
    assert add_suffix("", WORST) == ("", []) and add_suffix("贵州茅台 600519", {}) == ("贵州茅台 600519", []) and add_suffix(None, WORST) == (None, [])


def test_suffix_memo_touches_only_text_fields():
    memo = {"as_of": ISO, "summary": "关注贵州茅台 600519", "market_view": "宁德时代（300750）走弱", "questions_for_user": ["要不要看 300750（宁德时代）？"],
            "flags": [{"ticker": "600519", "action": "caution", "reason": "贵州茅台 600519 跌停", "evidence_ids": ["bypass:x:600519"]}],
            "research_requests": [{"ticker": "300750", "roles": ["A2"], "reason": "宁德时代 300750 公告"}]}
    out, log = suffix_memo(memo, WORST)
    assert out["summary"] == "关注贵州茅台 600519.SH" and out["market_view"] == "宁德时代（300750.SZ）走弱"
    assert out["questions_for_user"] == ["要不要看 300750.SZ（宁德时代）？"]
    assert out["flags"][0]["ticker"] == "600519" and out["flags"][0]["evidence_ids"] == ["bypass:x:600519"] and out["flags"][0]["reason"] == "贵州茅台 600519.SH 跌停"
    assert [x["field"] for x in log] == ["summary", "market_view", "questions_for_user[0]", "flags[0].reason", "research_requests[0].reason"]
    assert memo["summary"] == "关注贵州茅台 600519" and suffix_memo({}, WORST) == ({}, [])


def _fake(monkeypatch, memo, evidence):
    monkeypatch.setattr(brain, "run_role", lambda llm, role, task, meta=None: RunRecord("A0", "ok", memo, evidence=evidence))


def _lake(tmp_path):
    lake = tmp_path / "data/lake"
    lake.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"ts_code": list(NAMES) + ["600001.SH"], "name": list(NAMES.values()) + ["邯郸钢铁"]}).to_parquet(lake / "stock_basic_full.parquet")
    ts.load_reference.cache_clear()
    return lake


def test_brain_run_suffixes_plan_and_memo_tickers_next_to_their_names(tmp_path, monkeypatch):
    """白名单只有正式计划（600000.SH、600001.SH）和备忘的 ticker（这里 002594.SZ）；F4 候选不算；名称要挨着代码。"""
    out = _root(tmp_path)
    _lake(tmp_path)
    f4 = tmp_path / "f4.parquet"
    pd.DataFrame({"ticker": ["300750.SZ", "002594.SZ"]}).to_parquet(f4)                # 研究请求要在 F4 里才保留
    (out / "runs" / ISO / "day_x.json").write_text(json.dumps({"outputs": {"f4": str(f4)}}))
    memo = {"as_of": ISO, "summary": "浦发银行 600000、比亚迪（002594）和宁德时代 300750 需要留意；600001 走弱；科创50 000688",
            "flags": [{"ticker": "600000.SH", "action": "caution", "reason": "浦发银行 600000 一年内涨停 25 次", "evidence_ids": ["e"]},
                      {"ticker": "600001.SH", "action": "caution", "reason": "一年内涨停 25 次", "evidence_ids": ["e"]}],
            "research_requests": [{"ticker": "002594.SZ", "roles": ["A2"], "reason": "看比亚迪 002594 的公告"}]}
    _fake(monkeypatch, memo, {"e": {"evidence_id": "e", "n": 25}})
    res = brain.run(tmp_path, out, ISO, _rep())
    assert [f["ticker"] for f in res["dropped_flags"]] == ["600000.SH"]                    # 核对用原文：照旧剔除
    m = json.loads((out / "research/daily" / ISO / "brain_memo.json").read_text(encoding="utf-8"))
    assert m["summary"] == "浦发银行 600000.SH、比亚迪（002594.SZ）和宁德时代 300750 需要留意；600001 走弱；科创50 000688"   # 300750 只是 F4 候选
    assert m["research_requests"][0]["reason"] == "看比亚迪 002594.SZ 的公告"
    rows = [json.loads(x) for x in (out / "brain/flags_ledger.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["ticker"] for r in rows] == ["600001.SH"] and rows[0]["prompt_rev"] == brain.PROMPT_REV and rows[0]["would_drop_pre_rev"] is False
    run = json.loads((out / "research/daily" / ISO / "brain_run.json").read_text(encoding="utf-8"))
    assert {x["to"] for x in run["suffixed"]} == {"600000.SH", "002594.SZ"} and "suffix_error" not in run
    ts.load_reference.cache_clear()


def test_would_drop_pre_rev_counts_suffixed_codes_as_numbers(tmp_path, monkeypatch):
    out = _root(tmp_path)
    memo = {"as_of": ISO, "summary": "s",
            "flags": [{"ticker": "600000.SH", "action": "caution", "reason": "浦发银行 600000.SH 一年内涨停 25 次", "evidence_ids": ["e"]},
                      {"ticker": "600001.SH", "action": "caution", "reason": "一年内涨停 25 次", "evidence_ids": ["e"]}]}
    _fake(monkeypatch, memo, {"e": {"evidence_id": "e", "n": 25}})
    res = brain.run(tmp_path, out, ISO, _rep())
    assert res["dropped_flags"] == [] and [f["would_drop_pre_rev"] for f in res["memo"]["flags"]] == [True, False]
    assert brain._sourced_share("600000.SH 涨停 25 次", [{"n": 25}]) == 1.0
    assert brain._sourced_share("932000.CSI 涨停 25 次", [{"n": 25}]) == 0.5                # .CSI 不去掉：反方向的副作用（说明里写了）


@pytest.mark.parametrize("where", ["load_reference", "suffix_memo"])
def test_suffix_failure_keeps_the_memo_and_the_comparison_field(tmp_path, monkeypatch, where):
    """补后缀出任何异常：大脑照常落盘，would_drop_pre_rev 照样保留（各自一层 try）。"""
    out = _root(tmp_path)
    memo = {"as_of": ISO, "summary": "浦发银行 600000", "flags": [{"ticker": "600000.SH", "action": "caution", "reason": "留意", "evidence_ids": ["e"]}]}
    _fake(monkeypatch, memo, {"e": {"evidence_id": "e"}})

    def boom(*a, **k):
        raise NotImplementedError("pyarrow said no")
    monkeypatch.setattr(ts, where, boom)
    res = brain.run(tmp_path, out, ISO, _rep())
    assert res["status"] == "ok" and res["suffix_error"] == "suffix: NotImplementedError" and res["suffixed"] == []
    m = json.loads((out / "research/daily" / ISO / "brain_memo.json").read_text(encoding="utf-8"))
    assert m["summary"] == "浦发银行 600000" and m["flags"][0]["would_drop_pre_rev"] is False
    assert json.loads((out / "brain/flags_ledger.jsonl").read_text(encoding="utf-8").splitlines()[0])["would_drop_pre_rev"] is False


def test_comparison_field_failure_does_not_block_suffixing(tmp_path, monkeypatch):
    out = _root(tmp_path)
    _lake(tmp_path)
    memo = {"as_of": ISO, "summary": "浦发银行 600000", "flags": [{"ticker": "600000.SH", "action": "caution", "reason": "留意", "evidence_ids": ["e"]}]}
    _fake(monkeypatch, memo, {"e": {"evidence_id": "e"}})

    def boom(*a, **k):
        raise TypeError("x")
    monkeypatch.setattr(brain, "_sourced_share", lambda *a, strip_codes=True: boom() if not strip_codes else 1.0)
    res = brain.run(tmp_path, out, ISO, _rep())
    assert res["suffix_error"] == "would_drop_pre_rev: TypeError" and res["memo"]["summary"] == "浦发银行 600000.SH"
    ts.load_reference.cache_clear()


def test_brain_prompt_has_the_rule():
    s = brain.BRAIN_SYSTEM
    assert "名称 + 带交易所后缀的代码" in s and "600519.SH" in s and "399006.SZ" in s and "持仓、仓位、市值、成本" in s and "股票、ETF、指数" in s


def test_formal_report_shows_the_suffixed_memo(tmp_path, monkeypatch):
    """日报读的是落盘后的备忘：日报里“大脑的意见”一节是补过后缀的文字（行为测试：真的调 formal.render）。"""
    from quantmind.line_a import formal
    out = _root(tmp_path)
    _lake(tmp_path)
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
    ts.load_reference.cache_clear()


# 第 7 条：名称比对两边先做 NFKC；文字本身不改，只在原文代码的位置上插入后缀
NF_NAMES = {**NAMES, "000002.SZ": "万科Ａ", "600999.SH": "招商证券"}
NF_WL = whitelist(["000002.SZ", "000016.SZ", "600225.SH", "600519.SH", "600999.SH"], NF_NAMES)


@pytest.mark.parametrize("text", [
    "万科A 000002", "万科Ａ 000002", "万科A（000002）", "万科Ａ(000002)", "000002（万科A）", "000002（万科Ａ）", "000002 万科A", "000002　万科Ａ",
    "（000002 万科A）", "深康佳Ａ（000016）", "000016 深康佳Ａ", "ＳＴ天津 600225", "600225（＊ＳＴ天津）", "关注万科A 000002、贵州茅台 600519 两只",
    "招商证券 600999", "万科Ａ　000002",
])
def test_full_and_half_width_names_both_get_the_suffix_in_place(text):
    d = "000002" if "000002" in text else ("000016" if "000016" in text else ("600225" if "600225" in text else "600999"))
    want = text.replace(d, NF_WL[d][0]).replace("600519 ", "600519.SH ")
    assert add_suffix(text, NF_WL)[0] == want                          # 除了插入的后缀，全角字母、括号、空格原样保留


@pytest.mark.parametrize("text", [
    "Ａ股指数 000002", "A股指数（000002）", "000002（Ａ股指数）", "000002 Ａ股指数", "万科ＡＢ 000002", "万科Ａ\n000002", "000002\n万科Ａ",
    "万科Ａ 000002 股", "万科Ａ（\n000002）", "000002（万科Ａ\n）", "万科Ａ ０００００２", "０００００２（万科Ａ）", "万科Ａ\u2003000002", "000002\u00a0万科Ａ",
    "000002（万科Ａ\u2003）", "深康佳Ｂ（000016）", "万 科Ａ 000002",
])
def test_full_width_text_in_other_contexts_is_not_suffixed(text):
    assert add_suffix(text, NF_WL) == (text, [])


# 第 7 条：原来就有的全角误补，一并收紧（只往少补的一侧）
@pytest.mark.parametrize("text", [
    "贵州茅台 600519５", "１600519 贵州茅台", "贵州茅台 600519Ａ股", "贵州茅台 600519．SH", "贵州茅台 600519 ＲＭＢ", "贵州茅台 600519ｓｈａｒｅｓ",
    "贵州茅台 600519 ％", "贵州茅台 ６００５１９", "贵州茅台 600519　ｂｐ", "Ａ600519 贵州茅台", "贵州茅台 600519＿1", "贵州茅台（600519ａ）",
])
def test_full_width_letters_and_digits_next_to_a_code_are_not_suffixed(text):
    assert add_suffix(text, WORST) == (text, [])


def test_full_width_punctuation_still_separates():
    assert add_suffix("贵州茅台 600519，宁德时代（300750）。", WORST)[0] == "贵州茅台 600519.SH，宁德时代（300750.SZ）。"
    assert add_suffix("贵州茅台 600519.SH．", WORST) == ("贵州茅台 600519.SH．", [])
