"""V2 U1：F7 五字段绑定（主体 / 科目 / 期间 / 单位 / 口径；比值与增速分别绑定分子分母）."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from quantmind.v2.assistant.answer import AssistantOutput, compose

SMOKE = Path(__file__).with_name("fixtures") / "assistant_s1_smoke_600519_20261026.json"
FX = json.loads(SMOKE.read_text(encoding="utf-8"))
OUT = json.loads(FX["model_output"])
EV = FX["evidence"]
NAMES = {"贵州茅台": "600519.SH", "五粮液": "000858.SZ", "宁德时代": "300750.SZ"}


def _run(claims, names=NAMES, answer=""):
    return compose({"answer": answer, "claims": claims}, EV, names=names)


def _swap(cid, **kw):
    return [dict(c, **kw) if c["local_id"] == cid else c for c in OUT["claims"]]


def _status(res, cid):
    return {**{c["local_id"]: c["status"] for c in res["claims"]},
            **{r["local_id"]: r["status"] for r in res["removed"] if r["local_id"]}}[cid]


def test_smoke_output_all_kept_with_binding():
    res = _run(OUT["claims"], answer=OUT["answer"])
    assert [c["local_id"] for c in res["claims"]] == [f"c{i}" for i in range(1, 11)], res["removed"]
    assert res["removed"] == []
    c1 = res["claims"][0]["binding"][0]
    assert c1["fields"] == ["revenue"] and c1["subject"] == ["600519.SH"] and c1["period"] == ["20260630"] and c1["unit"] == "元"


@pytest.mark.parametrize("cid,text,kind", [
    ("c1", "五粮液2026年半年报（公告日2026-08-15）营业收入为907.03亿元。", "subject"),           # 主体
    ("c1", "2026年半年报（公告日2026-08-15）营业成本为907.03亿元。", "item"),                  # 科目：数字对、科目错
    ("c2", "2026年半年报营业收入为445.17亿元。", "item"),                                     # 归母净利润的数写成营业收入
    ("c3", "2024年半年报营业收入为893.89亿元。", "period"),                                   # 期间
    ("c4", "2025年半年报归母净利润为454.03万元。", "unit"),                                   # 单位
    ("c2", "2026年半年报扣非归母净利润为445.17亿元。", "scope"),                              # 口径：归母 → 扣非
    ("c1", "2026年第二季度单季营业收入为907.03亿元。", "scope"),                              # 口径：累计 → 单季
    ("c2", "2026年半年报母公司归母净利润为445.17亿元。", "scope"),                            # 口径：合并 → 母公司
    ("c8", "2026年半年报归母净利润环比下降约1.95%。", "scope"),                                # 同比 → 环比（分母是上年同期）
    ("c10", "工具披露2026年半年报营业收入同比增速为-1.9516%。", "item"),                       # netprofit_yoy 说成营收增速
])
def test_each_binding_error_is_detected(cid, text, kind):
    res = _run(_swap(cid, text=text))
    assert _status(res, cid) == "binding_mismatch", res["claims"]
    notes = next(r["notes"] for r in res["removed"] if r["local_id"] == cid)
    assert any(n.startswith(kind) for n in notes), notes


def test_growth_numerator_and_denominator_bound_separately():
    # c6 = (c1-c3)/c3*100 营收增速；分母换成归母净利润 c4 并按新公式重算：harness 重算通过、正文数字有出处，只有分母科目错
    v = (90703260964.48 - 45402962298.1) / 45402962298.1 * 100
    claims = _swap("c6", formula="(c1-c4)/c4*100", inputs=["c1", "c4"], value=round(v, 4),
                   text=f"2026年半年报营业收入同比增长约{v:.2f}%。")
    res = compose({"answer": "", "claims": claims}, EV, names=NAMES, bind=False)
    assert _status(res, "c6") == "verified"                                   # 基线（U1 之前）放行
    res = _run(claims)
    notes = next(r["notes"] for r in res["removed"] if r["local_id"] == "c6")
    assert any("分子科目" in n and "分母科目" in n for n in notes), notes


def test_ratio_numerator_denominator_and_ratio_definition():
    ev = {"tushare:balancesheet:000001.SZ:20250930:20251030": {
        "evidence_id": "tushare:balancesheet:000001.SZ:20250930:20251030", "end_date": "20250930", "ann_date": "20251030",
        "total_cur_assets": 300.0e8, "total_cur_liab": 150.0e8, "total_liab": 600.0e8, "_units": dict.fromkeys(
            ["total_cur_assets", "total_cur_liab", "total_liab"], "元")}}
    eid = next(iter(ev))
    base = [{"local_id": "a", "claim_type": "reported_fact", "text": "2025年三季度末流动资产300.00亿元", "value": 300.0e8, "unit": "元",
             "evidence": [{"evidence_id": eid, "field": "total_cur_assets"}]},
            {"local_id": "b", "claim_type": "reported_fact", "text": "2025年三季度末流动负债150.00亿元", "value": 150.0e8, "unit": "元",
             "evidence": [{"evidence_id": eid, "field": "total_cur_liab"}]},
            {"local_id": "d", "claim_type": "reported_fact", "text": "2025年三季度末总负债600.00亿元", "value": 600.0e8, "unit": "元",
             "evidence": [{"evidence_id": eid, "field": "total_liab"}]}]
    ok = base + [{"local_id": "r", "claim_type": "computed", "text": "2025年三季度末流动比率为2.00倍", "value": 2.0, "unit": "倍",
                  "formula": "a/b", "inputs": ["a", "b"]}]
    bad = base + [{"local_id": "r", "claim_type": "computed", "text": "2025年三季度末流动比率为0.50倍", "value": 0.5, "unit": "倍",
                   "formula": "a/d", "inputs": ["a", "d"]}]                   # 分母绑到了总负债
    assert [c["local_id"] for c in compose({"answer": "", "claims": ok}, ev)["claims"]] == ["a", "b", "d", "r"]
    res = compose({"answer": "", "claims": bad}, ev)
    assert [r["local_id"] for r in res["removed"]] == ["r"] and res["removed"][0]["status"] == "binding_mismatch"


def test_text_without_subject_or_with_own_subject_is_fine():
    res = _run(_swap("c1", text="贵州茅台2026年半年报营业收入为907.03亿元。"))
    assert _status(res, "c1") == "verified"
    res = _run(_swap("c1", text="600519.SH 2026年半年报营业收入为907.03亿元。"))
    assert _status(res, "c1") == "verified"


def test_declared_subject_period_scope_are_checked_and_optional():
    assert _status(_run(_swap("c1", subject="600519.SH", period="20260630")), "c1") == "verified"
    assert _status(_run(_swap("c1", subject="000858.SZ")), "c1") == "binding_mismatch"
    assert _status(_run(_swap("c1", period="20250630")), "c1") == "binding_mismatch"
    assert _status(_run(_swap("c2", scope="扣非")), "c2") == "binding_mismatch"


def test_output_schema_backward_compatible():
    old = AssistantOutput.model_validate(OUT)                                # 冒烟时的旧输出：没有 subject / scope
    assert old.claims[0].subject is None and old.claims[0].scope is None
    new = dict(OUT, claims=[dict(OUT["claims"][0], subject="600519.SH", scope="累计")])
    assert AssistantOutput.model_validate(new).claims[0].subject == "600519.SH"


def test_comparison_base_period_allowed_only_after_comparator():
    # c7 = c2-c4（2026H1 − 2025H1）："较2025年半年报减少"可以写基期；但把本期写成基期不行
    assert _status(_run(_swap("c7", text="2026年半年报归母净利润较2025年半年报减少约8.86亿元。")), "c7") == "verified"
    assert _status(_run(_swap("c7", text="2025年半年报归母净利润较上年同期减少约8.86亿元。")), "c7") == "binding_mismatch"


def test_bind_false_is_the_pre_u1_behaviour():
    res = compose({"answer": "", "claims": _swap("c2", text="2026年半年报营业收入为445.17亿元。")}, EV, bind=False)
    assert _status(res, "c2") == "verified"


# ---------------------------------------------------------------------------- Judge P6.1-U1 返工：词表外科目 fail-closed、单季→累计、金额 ×100
@pytest.mark.parametrize("cid,text", [
    ("c1", "2026年半年报合同负债为907.03亿元。"),                    # 新增词
    ("c2", "2026年半年报税金及附加为445.17亿元。"),
    ("c2", "2026年半年报投资收益为445.17亿元。"),
    ("c2", "2026年半年报长期待摊费用为445.17亿元。"),                # 词表外、科目后缀 → fail-closed
    ("c2", "2026年半年报其他综合收益445.17亿元。"),
    ("c1", "2026年半年报交易性金融资产同比为907.03亿元。"),
    ("c9", "工具披露2026年半年报资本化率为1.4699%。"),
])
def test_items_outside_the_lexicon_fail_closed(cid, text):
    res = _run(_swap(cid, text=text))
    assert _status(res, cid) == "binding_mismatch", text
    notes = next(r["notes"] for r in res["removed"] if r["local_id"] == cid)
    assert any(n.startswith("item") for n in notes), notes


def test_unknown_numerator_in_ratio_sentence_is_detected():
    # c6 = (c1-c3)/c3*100（营收增速）；正文把主语换成词表外科目
    assert _status(_run(_swap("c6", text="2026年半年报盈余公积同比增长约1.47%。")), "c6") == "binding_mismatch"


def test_generic_metric_words_after_known_items_are_not_unknown_items():
    for t in ("2026年半年报营业收入同比增长约1.47%。", "2026年半年报营收增长率约1.47%。"):
        assert _status(_run(_swap("c6", text=t)), "c6") == "verified", t


def test_single_quarter_from_differencing_written_as_cumulative_is_detected():
    ev = {f"tushare:income:{T}:{e}:{a}": {"evidence_id": f"tushare:income:{T}:{e}:{a}", "end_date": e, "ann_date": a, "revenue": v,
                                          "_units": {"revenue": "元"}}
          for T, e, a, v in (("600000.SH", "20250930", "20251030", 9.0e9), ("600000.SH", "20250630", "20250830", 6.0e9))}
    ids = list(ev)
    base = [{"local_id": "a", "claim_type": "reported_fact", "text": "2025年前三季度营业收入90.00亿元", "value": 9.0e9, "unit": "元",
             "evidence": [{"evidence_id": ids[0], "field": "revenue"}]},
            {"local_id": "b", "claim_type": "reported_fact", "text": "2025年上半年营业收入60.00亿元", "value": 6.0e9, "unit": "元",
             "evidence": [{"evidence_id": ids[1], "field": "revenue"}]}]

    def q(text):
        cl = base + [{"local_id": "q", "claim_type": "computed", "text": text, "value": 3.0e9, "unit": "元", "formula": "a-b",
                      "inputs": ["a", "b"]}]
        r = compose({"answer": "", "claims": cl}, ev)
        return {**{c["local_id"]: c["status"] for c in r["claims"]}, **{x["local_id"]: x["status"] for x in r["removed"] if x["local_id"]}}["q"]
    assert q("2025年第三季度单季营业收入30.00亿元") == "verified"
    assert q("2025年前三季度营业收入30.00亿元") == "binding_mismatch"


def test_amount_numbers_do_not_get_x100_scaling():
    from quantmind.v2.assistant.answer import sourced
    assert sourced("8000", {8000.0}, "万元") and not sourced("800000", {8000.0}, "万元")      # 金额不再 ×100 对上
    assert sourced("25.3", {0.253}, "%")                                                     # 比例 ↔ % 仍可换算


# ---------------------------------------------------------------------------- 第 3 轮（Judge 复验二 N1–N3）
@pytest.mark.parametrize("cid,text", [
    ("c9", "工具披露2026年半年报自由现金流同比增速or_yoy为1.4699%。"),          # 字段名不再当科目词（冒烟 c9）
    ("c10", "工具披露2026年半年报长期待摊费用同比增速netprofit_yoy为-1.9516%。"),  # 冒烟 c10
    ("c2", "2026年半年报应交税费为445.17亿元。"),                               # 新后缀 税费
    ("c2", "2026年半年报股本为445.17亿元。"),                                   # 股本
    ("c1", "2026年半年报长期股权投资为907.03亿元。"),                           # 投资
])
def test_round3_field_names_and_new_suffixes(cid, text):
    assert _status(_run(_swap(cid, text=text)), cid) == "binding_mismatch", text


def test_field_name_alone_still_binds_when_no_chinese_item():
    assert _status(_run(_swap("c9", text="工具披露2026年半年报or_yoy为1.4699%。")), "c9") == "verified"
    assert _status(_run(_swap("c9", text="工具披露2026年半年报netprofit_yoy为1.4699%。")), "c9") == "binding_mismatch"


def _ni_pool():
    eid = "tushare:income:600000.SH:20230930:20231030"
    ev = {eid: {"evidence_id": eid, "end_date": "20230930", "ann_date": "20231030", "n_income": 5.0e8, "n_income_attr_p": 4.0e8,
                "revenue": 9.0e9, "_units": dict.fromkeys(("n_income", "n_income_attr_p", "revenue"), "元")}}
    base = [{"local_id": "a", "claim_type": "reported_fact", "text": "2023年前三季度净利润5.00亿元", "value": 5.0e8, "unit": "元",
             "evidence": [{"evidence_id": eid, "field": "n_income"}]},
            {"local_id": "b", "claim_type": "reported_fact", "text": "2023年前三季度归母净利润4.00亿元", "value": 4.0e8, "unit": "元",
             "evidence": [{"evidence_id": eid, "field": "n_income_attr_p"}]},
            {"local_id": "r", "claim_type": "reported_fact", "text": "2023年前三季度营业收入90.00亿元", "value": 9.0e9, "unit": "元",
             "evidence": [{"evidence_id": eid, "field": "revenue"}]}]
    return ev, base


def test_minority_interest_is_a_derived_item():
    ev, base = _ni_pool()

    def st(formula, inputs, value, text):
        cl = base + [{"local_id": "m", "claim_type": "computed", "text": text, "value": value, "unit": "元", "formula": formula,
                      "inputs": inputs}]
        r = compose({"answer": "", "claims": cl}, ev)
        return {**{c["local_id"]: c["status"] for c in r["claims"]}, **{x["local_id"]: x["status"] for x in r["removed"] if x["local_id"]}}["m"]
    assert st("a-b", ["a", "b"], 1.0e8, "2023年前三季度少数股东损益为1.00亿元，即合并净利润高于归母净利润该金额") == "verified"
    assert st("r-b", ["r", "b"], 8.6e9, "2023年前三季度少数股东损益为86.00亿元") == "binding_mismatch"


def _bs_pool():
    e1, e0 = "tushare:balancesheet:600000.SH:20260630:20260815", "tushare:balancesheet:600000.SH:20250630:20250815"
    ev = {e: {"evidence_id": e, "end_date": d, "ann_date": a, "total_cur_assets": ca, "total_cur_liab": cl,
              "_units": dict.fromkeys(("total_cur_assets", "total_cur_liab"), "元")}
          for e, d, a, ca, cl in ((e1, "20260630", "20260815", 131.93e8, 129.17e8), (e0, "20250630", "20250815", 107.89e8, 89.78e8))}
    base = [{"local_id": i, "claim_type": "reported_fact", "text": t, "value": v, "unit": "元", "evidence": [{"evidence_id": e, "field": f}]}
            for i, t, v, e, f in (("a", "2026年6月末流动资产131.93亿元", 131.93e8, e1, "total_cur_assets"),
                                  ("b", "2026年6月末流动负债129.17亿元", 129.17e8, e1, "total_cur_liab"),
                                  ("c", "2025年6月末流动资产107.89亿元", 107.89e8, e0, "total_cur_assets"),
                                  ("d", "2025年6月末流动负债89.78亿元", 89.78e8, e0, "total_cur_liab"))]

    def st(formula, inputs, value, text):
        cl = base + [{"local_id": "w", "claim_type": "computed", "text": text, "value": value, "unit": "元", "formula": formula,
                      "inputs": inputs}]
        r = compose({"answer": "", "claims": cl}, ev)
        return {**{c["local_id"]: c["status"] for c in r["claims"]}, **{x["local_id"]: x["status"] for x in r["removed"] if x["local_id"]}}["w"]
    return st


# ---------------------------------------------------------------------------- 第 4 轮 = U11（Judge 复验三 N1–N4）
def test_working_capital_is_a_derived_item_including_its_change():
    st = _bs_pool()
    assert st("a-b", ["a", "b"], 2.76e8, "2026年6月末净营运资本为2.76亿元") == "verified"
    assert st("(a-b)-(c-d)", ["a", "b", "c", "d"], -15.35e8, "营运资金较上年同期减少15.35亿元") == "verified"
    assert st("a-c", ["a", "c"], 24.04e8, "2026年6月末营运资本较上年同期增加24.04亿元") == "binding_mismatch"


@pytest.mark.parametrize("cid,text", [
    ("c1", "2026年半年报合同履约成本为907.03亿元。"),      # 名单之外、以后缀结尾：后缀兜底仍然 fail-closed
    ("c2", "2026年半年报应付短期融资款为445.17亿元。"),
    ("c1", "2026年半年报存货跌价准备为907.03亿元。"),
    ("c1", "2026年半年报利息为907.03亿元。"),              # "利息"整词
    ("c6", "2026年半年报合同履约成本，为营业收入同比增长约1.47%。"),   # 承接分句：再往前带一个含科目的分句
    ("c6", "2026年半年报合同履约成本增加，同比增长约1.47%。"),         # 本分句没有科目：往前找最近含科目的分句
])
def test_round4_suffix_fallback_and_clause_scope_still_detect(cid, text):
    assert _status(_run(_swap(cid, text=text)), cid) == "binding_mismatch", text


@pytest.mark.parametrize("cid,text", [
    ("c6", "受营业成本上升影响，2026年半年报营业收入仍同比增长约1.47%。"),   # 前置分句的已知科目词不再参与 computed 的科目核对
    ("c6", "据贵州茅台股份有限公司公告，2026年半年报营业收入同比增长约1.47%。"),
    ("c6", "机构投资者关注度提升，2026年半年报营业收入同比增长约1.47%。"),
    ("c2", "控股股东持股比例未变，2026年半年报归母净利润为445.17亿元。"),
])
def test_round4_preamble_clauses_and_company_names_are_not_items(cid, text):
    assert _status(_run(_swap(cid, text=text)), cid) == "verified", text


# ---------------------------------------------------------------------------- 第 5 轮 = U13（Judge P6.1-U11 N1–N5）
@pytest.mark.parametrize("cid,text,want", [
    ("c1", "2026年半年报实现收入907.03亿元。", "verified"),                    # 单独的"收入"：按营业收入理解
    ("c1", "贵州茅台2026年上半年收入907.03亿元。", "verified"),
    ("c6", "2026年半年报归母净利润增速快于收入，营业收入同比增长约1.47%。", "verified"),   # 比较句里的"收入"
    ("c2", "2026年半年报公司收入445.17亿元。", "binding_mismatch"),            # 收入 ≠ 归母净利润
    ("c1", "2026年半年报茅台酒收入907.03亿元。", "binding_mismatch"),          # 被名词修饰的 X收入 不再归 revenue
    ("c1", "2026年半年报利息净收入907.03亿元。", "binding_mismatch"),          # 金融业名单
    ("c1", "2026年半年报经纪业务收入907.03亿元。", "binding_mismatch"),
    ("c1", "2026年半年报已赚保费907.03亿元。", "binding_mismatch"),
    ("c9", "工具披露2026年半年报净息差为1.4699%。", "binding_mismatch"),
])
def test_round5_generic_income_and_financial_items(cid, text, want):
    assert _status(_run(_swap(cid, text=text)), cid) == want, text


def test_round5_reported_looks_back_and_computed_ignores_paren_items():
    # N2：数字所在分句没有科目线索时往前找含科目的分句
    assert _status(_run(_swap("c1", text="2026年半年报合同履约成本显著增加，公司称与渠道建设有关，达907.03亿元。")), "c1") == "binding_mismatch"
    assert _status(_run(_swap("c1", text="2026年半年报营业收入保持增长，公司称与直销渠道有关，达907.03亿元。")), "c1") == "verified"
    # N3：computed 过滤已闭合括号里的科目词
    assert _status(_run(_swap("c8", text="2026年半年报归母净利润（含政府补助）同比下降约1.95%。")), "c8") == "verified"
    assert _status(_run(_swap("c8", text="2026年半年报政府补助同比下降约1.95%。")), "c8") == "binding_mismatch"


def test_round5_statement_items_generated_from_field_table():
    from quantmind.v2.assistant.binding import _ITEM_CONFLICTS, _TERM_FAMILY, FIELD_FAMILY
    from quantmind.v2.assistant.statement_fields import TUSHARE_FIELDS, normalize_label
    assert _ITEM_CONFLICTS == []
    assert normalize_label("其中:减:非流动资产处置净损失") == "非流动资产处置净损失"
    assert normalize_label("财务费用:利息费用") == "利息费用" and normalize_label("股东权益合计(不含少数股东权益)") == "股东权益合计"
    for fields in TUSHARE_FIELDS.values():                    # 每个字段都进了"字段 → 科目族"，中文名都是科目词
        for code, label in fields.items():
            assert code in FIELD_FAMILY, code
            w = normalize_label(label)
            assert len(w) < 2 or w in _TERM_FAMILY, (code, w)
    # 工具返回的字段沿用原有科目族
    assert FIELD_FAMILY["n_income_attr_p"] == "net_profit" and FIELD_FAMILY["total_cur_assets"] == "cur_assets"
    assert _TERM_FAMILY["归属于少数股东的权益"] == FIELD_FAMILY["minority_int"]          # N4


# ---------------------------------------------------------------------------- 第 6 轮 = U13 后续（Judge P6.1-U13 N1 / N2）
def test_round6_list_side_synonyms_keep_strict_distinctions():
    from quantmind.v2.assistant.binding import _TERM_FAMILY, FIELD_FAMILY, SYNONYM_VARIANTS
    assert SYNONYM_VARIANTS["汇兑收益"] == FIELD_FAMILY["forex_gain"]                         # "净"可省
    assert SYNONYM_VARIANTS["同业及其他金融机构存放款项"] == FIELD_FAMILY["depos_oth_bfi"]    # 及 / 其他
    assert SYNONYM_VARIANTS["其它应收款"] == FIELD_FAMILY["oth_receiv"]                      # 其它
    # 省"净"后是另一个字段的词条：不当同义词
    assert _TERM_FAMILY["手续费及佣金收入"] == FIELD_FAMILY["comm_income"] != FIELD_FAMILY["n_commis_income"]
    assert _TERM_FAMILY["利息收入"] == FIELD_FAMILY["int_income"] != _TERM_FAMILY["利息净收入"]
    assert "净利润" not in SYNONYM_VARIANTS and "利润" not in SYNONYM_VARIANTS


def _merged_status(field, text, value, rec_extra):
    eid = "tushare:balancesheet:600036.SH:20260630:20260829"
    rec = {"evidence_id": eid, "end_date": "20260630", "ann_date": "20260829", field: value, **rec_extra}
    rec["_units"] = dict.fromkeys([k for k in rec if k not in ("evidence_id", "end_date", "ann_date")], "元")
    c = {"local_id": "x", "claim_type": "reported_fact", "text": text, "value": value, "unit": "元",
         "evidence": [{"evidence_id": eid, "field": field}]}
    r = compose({"answer": "", "claims": [c]}, {eid: rec})
    return r["claims"][0]["status"] if r["claims"] else r["removed"][0]["status"]


# 第 7 轮 = U13 返工（Judge P6.1-U13 复验二）：合并列报项目 vs 子项的记录级条件相容，三对同一口径
@pytest.mark.parametrize("merged,comp,text", [
    ("depos_ib_deposits", "depos", "2026年6月末吸收存款95000.00亿元。"),
    ("depos_ib_deposits", "depos_oth_bfi", "2026年6月末同业存放款项95000.00亿元。"),
    ("accounts_receiv_bill", "accounts_receiv", "2026年6月末应收账款95000.00亿元。"),
    ("accounts_receiv_bill", "notes_receiv", "2026年6月末应收票据95000.00亿元。"),
    ("accounts_pay", "acct_payable", "2026年6月末应付账款95000.00亿元。"),
    ("accounts_pay", "notes_payable", "2026年6月末应付票据95000.00亿元。"),
])
def test_round7_component_name_for_merged_field_depends_on_the_record(merged, comp, text):
    v = 9.5e12
    assert _merged_status(merged, text, v, {}) == "verified"                       # 子项缺失：只披露了合并数
    assert _merged_status(merged, text, v, {comp: None}) == "verified"
    assert _merged_status(merged, text, v, {comp: v}) == "verified"                # 子项等于合并值
    assert _merged_status(merged, text, v, {comp: 8.9e12}) == "binding_mismatch"  # 记录证明子项不是这个数


def test_round7_merged_name_for_component_field_is_not_compatible():
    assert _merged_status("depos", "2026年6月末吸收存款及同业存放89000.00亿元。", 8.9e12, {}) == "binding_mismatch"
    assert _merged_status("accounts_receiv", "2026年6月末应收票据及应收账款89000.00亿元。", 8.9e12, {}) == "binding_mismatch"
    assert _merged_status("depos", "2026年6月末同业存放款项89000.00亿元。", 8.9e12, {}) == "binding_mismatch"   # 子项之间


def test_round6_system_prompt_asks_for_explicit_revenue_wording():
    from quantmind.v2.assistant.engine import SYSTEM
    assert "营业收入就写\"营业收入\"" in SYSTEM


def test_capex_abbreviation_is_a_known_item():
    eid = "tushare:cashflow:600000.SH:20260331:20260428"
    ev = {eid: {"evidence_id": eid, "end_date": "20260331", "ann_date": "20260428", "c_pay_acq_const_fiolta": 1674500.0,
                "_units": {"c_pay_acq_const_fiolta": "元"}}}
    c = {"local_id": "k", "claim_type": "reported_fact", "text": "2026年一季度购建固定、无形等长期资产支出167.45万元。", "value": 1674500.0,
         "unit": "元", "evidence": [{"evidence_id": eid, "field": "c_pay_acq_const_fiolta"}]}
    assert compose({"answer": "", "claims": [c]}, ev)["claims"][0]["status"] == "verified"
