"""U17（预登记 docs/v2/prereg/U1_binding.md 第 8 轮）：reported_fact 的声明 value 必须与所引证据值一致.

harness 在证据逐条带 value（S1 冒烟真实输出的写法）时只核对证据的 value，声明的 value——页面显示的那个数——不参与核对。
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from quantmind.v2.assistant.answer import compose, value_problem

FX = json.loads((Path(__file__).with_name("fixtures") / "assistant_s1_smoke_600519_20261026.json").read_text(encoding="utf-8"))
OUT = json.loads(FX["model_output"])
EV = FX["evidence"]


def _claims():
    return copy.deepcopy(OUT["claims"])


def _st(claims, cid):
    r = compose({"answer": "", "claims": claims}, EV)
    st = {c["local_id"]: (c["status"], c["notes"]) for c in r["claims"]}
    st.update({x["local_id"]: (x["status"], x["notes"]) for x in r["removed"] if x["local_id"]})
    return st[cid]


def test_real_smoke_output_carries_per_evidence_values_and_is_unchanged():
    assert all(r.get("value") is not None for c in OUT["claims"] if c["claim_type"] == "reported_fact" for r in c["evidence"])
    r = compose({"answer": OUT["answer"], "claims": OUT["claims"]}, EV)
    assert [c["local_id"] for c in r["claims"]] == [f"c{i}" for i in range(1, 11)] and r["removed"] == []
    assert all(value_problem(c, EV) is None for c in OUT["claims"])


@pytest.mark.parametrize("cid,factor", [("c1", 1.1), ("c1", 0.99), ("c4", 0.9), ("c9", 1.1), ("c10", 1.01)])
def test_claim_value_off_with_correct_evidence_value_is_mismatch(cid, factor):
    cl = _claims()
    c = next(x for x in cl if x["local_id"] == cid)
    c["value"] = round(c["value"] * factor, 4)          # 证据逐条的 value 与正文都不改
    st, notes = _st(cl, cid)
    assert st == "mismatch" and any(n.startswith("value_mismatch") for n in notes), notes


def test_text_also_written_with_the_wrong_number_is_still_caught():
    cl = _claims()
    c = cl[0]
    c["value"] = round(c["value"] * 1.1, 2)
    c["text"] = c["text"].replace("907.03", f"{c['value'] / 1e8:.2f}")
    assert _st(cl, "c1")[0] == "mismatch"


def test_dependents_computed_consistently_from_a_wrong_value_are_weak_basis():
    cl = _claims()
    by = {c["local_id"]: c for c in cl}
    by["c4"]["value"] = round(by["c4"]["value"] * 0.9, 2)
    by["c7"]["value"] = by["c2"]["value"] - by["c4"]["value"]                         # 模型用错的 c4 前后一致地算
    by["c8"]["value"] = round((by["c2"]["value"] - by["c4"]["value"]) / by["c4"]["value"] * 100, 4)
    by["c7"]["text"] = f"2026年半年报归母净利润同比增加约{by['c7']['value'] / 1e8:.2f}亿元。"
    by["c8"]["text"] = f"2026年半年报归母净利润同比增长约{by['c8']['value']:.2f}%。"
    assert _st(cl, "c4")[0] == "mismatch"
    for cid in ("c7", "c8"):
        st, notes = _st(cl, cid)
        assert st == "weak_basis" and any("c4" in n and "value_mismatch" in n for n in notes), (cid, st, notes)
    r = compose({"answer": "", "claims": cl}, EV, check_value=False)                  # 关闭本规则 = U17 之前：全部放行
    assert {c["local_id"] for c in r["claims"]} >= {"c4", "c7", "c8"}


def test_tolerance_is_half_a_unit_of_the_stated_value_with_unit_conversion():
    eid = "tushare:income:600000.SH:20260630:20260815"
    ev = {eid: {"evidence_id": eid, "end_date": "20260630", "ann_date": "20260815", "revenue": 90703260964.48, "_units": {"revenue": "元"}}}

    def vp(value, unit):
        return value_problem({"claim_type": "reported_fact", "value": value, "unit": unit,
                              "evidence": [{"evidence_id": eid, "field": "revenue", "value": 90703260964.48, "unit": "元"}]}, ev)
    assert vp(907.03, "亿元") is None and vp(9070326.10, "万元") is None and vp(90703260964.48, "元") is None
    assert vp(907.04, "亿元") is not None and vp(916.10, "亿元") is not None


def test_text_fields_and_quotes():
    eid = "tushare:fina_audit:600000.SH:20251231:20260420"
    ev = {eid: {"evidence_id": eid, "audit_result": "标准无保留意见", "ann_date": "20260420"}}
    c = {"claim_type": "reported_fact", "value": 1.0, "unit": None, "text": "2025年报审计意见为标准无保留意见。",
         "evidence": [{"evidence_id": eid, "field": "audit_result"}]}
    assert value_problem(c, ev) is None                                   # 文字字段：value 是占位，不查
    did = "doc:12345:p3"
    ev2 = {did: {"evidence_id": did, "text": "公司拟每10股派发现金红利25.88元（含税）。"}}
    q = {"claim_type": "reported_fact", "unit": "元", "evidence": [{"evidence_id": did, "quote": "每10股派发现金红利25.88元"}]}
    assert value_problem(dict(q, value=25.88), ev2) is None
    assert value_problem(dict(q, value=28.47), ev2) is not None
