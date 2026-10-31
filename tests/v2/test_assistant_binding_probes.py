"""U11（U1 第 4 轮）：Judge P6.1-U1 复验三的 42 条边界探针作为固定回归集（预登记 docs/v2/prereg/U1_binding.md 第 4 轮追加段）.

探针原样取自 Judge 的 `c3_scratch/judge_u1_r3_boundary.py`（sha256 b0364e980afecb4efdbc03c50bf3cb09a2ca5331915b72bea98734bdfea9884e）：
同一冒烟夹具 + 同一份合成资产负债表记录、同一正文、同一 names。合格线：
- 20 条误拒探针（正确声明）全部放行；
- 22 条漏检探针（科目写错）的检出数不低于第 3 轮代码（42d4fc6）的 14 条，且第 3 轮检出的 14 条仍全部检出。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from quantmind.v2.assistant.answer import compose
from quantmind.v2.assistant.binding import STATEMENT_ITEMS, TERMS

FX = json.loads((Path(__file__).with_name("fixtures") / "assistant_s1_smoke_600519_20261026.json").read_text(encoding="utf-8"))
OUT = json.loads(FX["model_output"])
EV = dict(FX["evidence"])
NAMES = {"贵州茅台": "600519.SH", "五粮液": "000858.SZ"}
BS = "tushare:balancesheet:600519.SH:20260630:20260815"
EV[BS] = {"evidence_id": BS, "end_date": "20260630", "ann_date": "20260815", "total_hldr_eqy_exc_min_int": 3.71e8,
          "total_cur_assets": 9.97e8, "total_cur_liab": 4.22e8, "_units": dict.fromkeys(("total_hldr_eqy_exc_min_int", "total_cur_assets", "total_cur_liab"), "元")}
BASE = OUT["claims"] + [
    {"local_id": "e1", "claim_type": "reported_fact", "text": "2026年6月末归母股东权益3.71亿元。", "value": 3.71e8, "unit": "元",
     "evidence": [{"evidence_id": BS, "field": "total_hldr_eqy_exc_min_int"}]},
    {"local_id": "a1", "claim_type": "reported_fact", "text": "2026年6月末流动资产9.97亿元。", "value": 9.97e8, "unit": "元",
     "evidence": [{"evidence_id": BS, "field": "total_cur_assets"}]},
    {"local_id": "l1", "claim_type": "reported_fact", "text": "2026年6月末流动负债4.22亿元。", "value": 4.22e8, "unit": "元",
     "evidence": [{"evidence_id": BS, "field": "total_cur_liab"}]},
]


def run(cid, text, **kw):
    claims = [dict(c, text=text, **kw) if c["local_id"] == cid else c for c in BASE]
    r = compose({"answer": "", "claims": claims}, EV, names=NAMES)
    st = {c["local_id"]: ("verified", []) for c in r["claims"]}
    st.update({x["local_id"]: (x["status"], x["notes"]) for x in r["removed"] if x["local_id"]})
    return st[cid]


def run_new(claim):
    r = compose({"answer": "", "claims": BASE + [claim]}, EV, names=NAMES)
    st = {c["local_id"]: ("verified", []) for c in r["claims"]}
    st.update({x["local_id"]: (x["status"], x["notes"]) for x in r["removed"] if x["local_id"]})
    return st[claim["local_id"]]


# A. 正确的声明——必须保留（误拒探针）。c1 = revenue 907.03亿；c6 = 营收增速 computed；e1 = 归母权益；a1/l1 = 流动资产 / 负债
KEEP = [
    ("c1", "2026年半年报营业收入为907.03亿元。", "对照：原文"),
    ("e1", "2026年6月末归属于上市公司股东的权益3.71亿元。", "「股东」里的「股」（Beta 已报的误拒机制）"),
    ("e1", "2026年6月末股东权益3.71亿元。", "股东权益（词表 equity）"),
    ("e1", "2026年6月末归属于母公司股东权益合计3.71亿元。", "…股东权益合计"),
    ("c1", "控股股东增持后，2026年半年报营业收入为907.03亿元。", "reported：数字前有已知科目词，「控股股东」在它之前"),
    ("c6", "控股股东承诺不减持，2026年半年报营业收入同比增长约1.47%。", "computed：整句里有「控股股东」"),
    ("c6", "股东大会审议后，2026年半年报营业收入同比增长约1.47%。", "computed：「股东大会」"),
    ("c6", "完成债务融资后，2026年半年报营业收入同比增长约1.47%。", "computed：「债务融资」（融资后缀）"),
    ("c6", "行业周期下行，2026年半年报营业收入同比增长约1.47%。", "computed：「行业周期」（周期后缀）"),
    ("c6", "员工持股计划实施后，2026年半年报营业收入同比增长约1.47%。", "computed：「员工持股」（股后缀）"),
    ("c6", "公司A股2026年半年报营业收入同比增长约1.47%。", "computed：「A股」"),
    ("c6", "扣除利息后，2026年半年报营业收入同比增长约1.47%。", "computed：「扣除利息」（利息后缀）"),
    ("c6", "受投资者关注，2026年半年报营业收入同比增长约1.47%。", "computed：「投资者」（投资后缀但后面还有字）"),
    ("c6", "2026年半年报营业收入同比增长约1.47%，高于同期资本开支增速。", "computed：「资本开支」在数字后"),
    ("c1", "2026年半年报营业收入（含税费）为907.03亿元。", "reported：括号里的「税费」"),
    ("c1", "贵州茅台股份有限公司2026年半年报营业收入为907.03亿元。", "reported：「股份有限公司」"),
    ("c6", "贵州茅台股份有限公司2026年半年报营业收入同比增长约1.47%。", "computed：「股份有限公司」（股后缀）"),
]
# 营运资本 = 流动资产 − 流动负债（正确的派生 computed）
WC = [
    {"local_id": "w1", "claim_type": "computed", "text": "2026年6月末净营运资本为5.75亿元。", "value": 5.75e8, "unit": "元", "formula": "a1-l1", "inputs": ["a1", "l1"]},
    {"local_id": "w2", "claim_type": "computed", "text": "2026年6月末营运资金为5.75亿元。", "value": 5.75e8, "unit": "元", "formula": "a1-l1", "inputs": ["a1", "l1"]},
    {"local_id": "w3", "claim_type": "computed", "text": "2026年6月末流动资产减流动负债为5.75亿元。", "value": 5.75e8, "unit": "元", "formula": "a1-l1", "inputs": ["a1", "l1"]},
]
# B. 科目错——必须检出（漏检探针）：数字是 revenue / n_income_attr_p / 归母权益，正文写成别的科目
DETECT = [
    ("c1", "2026年半年报长期股权投资为907.03亿元。", "新后缀 投资（贪婪：不再截成「长期股」）"),
    ("c1", "2026年半年报股本为907.03亿元。", "BARE_ITEMS 股本"),
    ("c1", "2026年半年报应付股利为907.03亿元。", "股利"),
    ("c1", "2026年半年报资本公积为907.03亿元。", "公积"),
    ("c1", "2026年半年报库存股为907.03亿元。", "股"),
    ("c2", "2026年半年报应交税费为445.17亿元。", "税费"),
    ("c2", "2026年半年报应收票据为445.17亿元。", "票据"),
    ("c2", "2026年半年报其他权益工具投资为445.17亿元。", "投资"),
    ("c9", "工具披露2026年半年报存货周转天数or_yoy为1.4699%。", "天数 + 字段名"),
    ("c9", "工具披露2026年半年报营业周期or_yoy为1.4699%。", "周期 + 字段名"),
    ("c9", "工具披露2026年半年报自由现金流同比增速or_yoy为1.4699%。", "冒烟 c9 原漏检用例"),
    ("c10", "工具披露2026年半年报销售费用同比增速netprofit_yoy为-1.9516%。", "冒烟 c10 原漏检用例"),
    ("c1", "2026年半年报投资性房地产为907.03亿元。", "边界：后缀「投资」在词中间（投资|性房地产）"),
    ("c1", "2026年半年报应付债券为907.03亿元。", "边界：无后缀「债券」"),
    ("c1", "2026年半年报专项储备为907.03亿元。", "边界：「储备」≠「准备」"),
    ("c1", "2026年半年报政府补助为907.03亿元。", "边界：无后缀「补助」"),
    ("c1", "2026年半年报递延所得税为907.03亿元。", "边界：「所得税」无后缀（词表只有所得税费用）"),
    ("c1", "2026年半年报销售商品收到的现金为907.03亿元。", "边界：以「现金」结尾"),
    ("c1", "2026年半年报股本溢价为907.03亿元。", "边界：「股本」+ 溢价"),
    ("c1", "2026年半年报分配股利支付的现金为907.03亿元。", "边界：股利在词中间"),
    ("e1", "2026年6月末少数股东权益3.71亿元。", "归母权益写成少数股东权益（词表 股东权益 → equity 族，预计放行）"),
    ("c1", "2026年半年报其他业务收入为907.03亿元。", "边界：「收入」是 revenue 族的词（预计放行）"),
]
# 第 3 轮代码（42d4fc6）检出的 14 条（Judge 复验三 R3.4；Beta3 开工时在 0ba492a 上复跑一致）：DETECT 的前 12 条 + 股本溢价、分配股利支付的现金
ROUND3_DETECTED = {t for _, t, _ in DETECT[:12]} | {DETECT[18][1], DETECT[19][1]}
ROUND3_N_DETECTED = 14


def test_probe_set_is_the_judges_42():
    assert len(KEEP) + len(WC) == 20 and len(DETECT) == 22 and len(ROUND3_DETECTED) == ROUND3_N_DETECTED


@pytest.mark.parametrize("cid,text,why", KEEP)
def test_false_reject_probes_are_kept(cid, text, why):
    st, notes = run(cid, text)
    assert st == "verified", (why, notes)


@pytest.mark.parametrize("claim", WC, ids=[w["local_id"] for w in WC])
def test_working_capital_probes_are_kept(claim):
    st, notes = run_new(claim)
    assert st == "verified", notes


def test_miss_probes_do_not_regress():
    detected = {text for cid, text, _ in DETECT if run(cid, text)[0] != "verified"}
    assert detected >= ROUND3_DETECTED, sorted(ROUND3_DETECTED - detected)
    assert len(detected) >= ROUND3_N_DETECTED


def test_statement_item_list_maps_each_word_to_one_family():
    seen: dict[str, str] = {}
    for fam, words in TERMS.items():
        for w in words:
            assert w not in seen or seen[w] == fam, (w, seen.get(w), fam)
            seen[w] = fam
    assert all(w in TERMS[f] for f, ws in STATEMENT_ITEMS.items() for w in ws)
    from quantmind.v2.assistant.binding import _ITEM_CONFLICTS
    assert _ITEM_CONFLICTS == []
