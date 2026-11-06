"""U18 只报告：声明 value 核对（预登记 docs/v2/prereg/U18_value_check.md）。全部离线，不调模型。"""
import ast
import copy
import hashlib
import importlib.util
import json
import os
import random
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

import pytest

from quantmind.line_a.harness import value_report as vr
from quantmind.line_a.harness.evalset import score_a1
from quantmind.line_a.harness.value_report import check_claim, is_trigger, report, unit_family
from quantmind.line_a.harness.verifier import verify
from quantmind.v2.assistant.answer import value_problem

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("u18_value_check", ROOT / "scripts/v2/u18_value_check.py")
vc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(vc)

INC, FI, AUD, DOC, F2 = "tushare:income:X", "tushare:fina:X", "tushare:audit:X", "doc:123:p1", "tushare:forecast:X"
REV, NI = 90703260964.48, 44516880421.86
EV = {
    INC: {"evidence_id": INC, "revenue": REV, "n_income": NI, "_units": {"revenue": "元", "n_income": "元"}},
    FI: {"evidence_id": FI, "or_yoy": 1.4699, "turnover": 0.0147, "_units": {"or_yoy": "%"}},
    AUD: {"evidence_id": AUD, "audit_result": "标准无保留意见"},
    DOC: {"evidence_id": DOC, "text": "合计派发现金红利30,000,000,000.00元。"},
    F2: {"evidence_id": F2, "net_profit_min": 100.0, "net_profit_max": 200.0, "_units": {"net_profit_min": "万元", "net_profit_max": "万元"}},
    "num:only": {"a": 5.0},
    "empty:rec": {},
    "tx:rate": {"evidence_id": "tx:rate", "dv": 57.085, "_units": {"dv": "%"}},
}


def rf(value, unit, *refs, **kw):
    return {"local_id": kw.pop("lid", "c1"), "claim_type": "reported_fact", "text": "t", "value": value, "unit": unit, "evidence": list(refs), **kw}


def ref(eid=INC, field="revenue", **kw):
    return {"evidence_id": eid, "field": field, **kw}


def own(eid, value, unit=None):
    return {"evidence_id": eid, "value": value, **({"unit": unit} if unit else {})}


# ---------------------------------------------------------------- 2.1 适用范围
@pytest.mark.parametrize("claim,reason", [
    ({"local_id": "a", "claim_type": "computed", "value": 1.0}, "not_reported_fact"),
    ({"local_id": "a", "claim_type": "inference", "value": 1.0}, "not_reported_fact"),
    ({"local_id": "a", "claim_type": "counter_evidence"}, "not_reported_fact"),
    (rf(None, "元", ref()), "value_null"),
    (rf(True, "元", ref()), "value_not_numeric"),
    (rf("abc", "元", ref()), "value_not_numeric"),
    (rf([1], "元", ref()), "value_not_numeric"),
    (rf(float("nan"), "元", ref()), "value_not_finite"),
    (rf(float("inf"), "元", ref()), "value_not_finite"),
])
def test_not_applicable(claim, reason):
    r = check_claim(claim, EV)
    assert (r["verdict"], r["reason"]) == ("not_applicable", reason)
    assert r["rule_version"] == "u18-v1" and r["tier"] is None


def test_record_without_units_defaults_like_harness():
    ev = {"e": {"rev": REV, "n": 12.0}}
    assert check_claim(rf(907.03, "亿元", ref("e", "rev")), ev)["verdict"] == "consistent"         # 金额：记录按元
    assert check_claim(rf(12, "家", ref("e", "n")), ev)["verdict"] == "consistent"                 # 其他：按声明单位


def test_record_not_a_dict_is_treated_as_absent():
    assert check_claim(rf(1.0, "元", ref("e", "x")), {"e": "not-a-dict"})["reason"] == "evidence_absent"


def test_inject_seed_is_the_preregistered_one():
    assert vc.INJECT_SEED == 20261118 and set(vc.INJECT_DELTAS) == {0.10, -0.10, 0.01, -0.01, 0.005, -0.005}


def test_string_number_value_is_applicable():
    assert check_claim(rf("907.03", "亿元", ref()), EV)["verdict"] == "consistent"


# ---------------------------------------------------------------- 2.3 / 2.4 单位与容差
@pytest.mark.parametrize("v,u", [(907.03, "亿元"), (907.0326, "亿元"), (907, "亿元"), (9070326.10, "万元"), (REV, "元"), (90703260964, "元"),
                                 (907.03, "亿"), (9070326, "万"), (90703.26, "百万元"), (90703261, "千元"), (0.0907, "万亿元")])
def test_unit_conversion_consistent(v, u):
    r = check_claim(rf(v, u, ref()), EV)
    assert r["verdict"] == "consistent" and r["tier"] == "exact" and r["matched"]["field"] == "revenue"


@pytest.mark.parametrize("mult", [1.1, 0.9, 1.01, 0.99])
def test_value_error_caught_off(mult):
    r = check_claim(rf(round(907.03 * mult, 2), "亿元", ref(value=REV, unit="元")), EV)
    assert (r["verdict"], r["tier"], r["reason"]) == ("inconsistent", "off", "value_mismatch")


def test_near_tier_is_inconsistent_not_passed():
    r = check_claim(rf(909, "亿元", ref()), EV)
    assert (r["verdict"], r["tier"]) == ("inconsistent", "near") and r["nearest_rel_err"] < 0.005


def test_near_boundary():
    for v, tier in ((911.5, "near"), (912.0, "off")):
        assert check_claim(rf(v, "亿元", ref()), EV)["tier"] == tier


def test_float_margin_half_unit():
    r = check_claim(rf(57.09, "%", ref("tx:rate", "dv")), EV)
    assert (r["verdict"], r["tier"]) == ("consistent", "exact")
    assert check_claim(rf(57.09, "%", ref("tx:rate", "dv")), {"tx:rate": {"dv": 57.0849, "_units": {"dv": "%"}}})["verdict"] == "inconsistent"


@pytest.mark.parametrize("v,tier", [(90703000000, "rounded"), (90700000000, "rounded"), (90703260000, "exact")])
def test_rounded_trailing_zero_yuan(v, tier):
    r = check_claim(rf(v, "元", ref()), EV)
    assert (r["verdict"], r["tier"]) == ("consistent", tier)


def test_rounded_is_capped_at_half_percent():
    ev = {"e": {"x": 1.4e9, "y": 90703260964.0, "z": 1.004e9, "w": 1.006e9, "_units": dict.fromkeys("xyzw", "元")}}
    assert check_claim(rf(1000000000, "元", ref("e", "x")), ev)["verdict"] == "inconsistent"
    assert check_claim(rf(90000000000, "元", ref("e", "y")), ev)["tier"] == "off"          # 差 0.78%，超过上限
    assert check_claim(rf(1000000000, "元", ref("e", "z")), ev)["tier"] == "rounded"       # 差 0.4%，在上限内
    assert check_claim(rf(1000000000, "元", ref("e", "w")), ev)["verdict"] == "inconsistent"   # 差 0.6%，末尾的 0 不能再放宽


def test_rounded_is_also_limited_by_trailing_zero_precision():
    ev = {"e": {"y": 90703260964.0, "_units": {"y": "元"}}}
    r = check_claim(rf(90300000000, "元", ref("e", "y")), ev)                               # 差 0.44%，在 0.5% 内，但超出这种写法的精度（半个 1e8）
    assert (r["verdict"], r["tier"]) == ("inconsistent", "near")


def test_rounded_needs_trailing_zero():
    assert check_claim(rf(90703000001, "元", ref()), EV)["verdict"] == "inconsistent"


def test_percent_fullwidth_and_spaces():
    assert check_claim(rf(1.47, "％", ref(FI, "or_yoy")), EV)["verdict"] == "consistent"
    assert check_claim(rf(1.47, " % ", ref(FI, "or_yoy")), EV)["verdict"] == "consistent"


@pytest.mark.parametrize("u,fam", [("比例", "ratio"), ("小数(1=100%)", "ratio"), ("% (实际为比率)", "ratio"), ("比值（1=100%）", "ratio"), ("%", "percent"),
                                   ("％", "percent"), ("元", "scale"), ("亿", "scale"), (None, "empty"), ("", "empty"), ("无", "empty"), ("N/A", "empty"),
                                   ("元/股", "other"), ("家", "other"), ("%（记录单位）", "percent")])
def test_unit_family(u, fam):
    assert unit_family(u) == fam


def test_ratio_claim_vs_percent_record():
    r = check_claim(rf(0.014699, "比例", ref(FI, "or_yoy")), EV)
    assert r["verdict"] == "consistent" and r["matched"]["scale"] == 100.0
    assert check_claim(rf(1.4699, "比例", ref(FI, "or_yoy")), EV)["verdict"] == "consistent"


def test_percent_claim_decimal_record_needs_ratio_own_unit():
    ok = check_claim(rf(1.47, "%", ref(FI, "turnover", value=0.0147, unit="比例")), EV)
    assert ok["verdict"] == "consistent" and ok["matched"]["scale"] == 0.01
    bad = check_claim(rf(1.47, "%", ref(FI, "turnover", value=0.0147)), EV)
    assert bad["verdict"] == "inconsistent" and "percent_vs_decimal" in bad["tags"]


def test_percent_record_declared_blocks_decimal_conversion():
    r = check_claim(rf(0.014699, "%", ref(FI, "or_yoy", unit="比例")), EV)
    assert r["verdict"] == "inconsistent" and "percent_vs_decimal" in r["tags"]


def test_ratio_claim_without_percent_record_has_no_conversion():
    ev = {"e": {"x": 1.4699}}                                  # 记录没写单位，没有依据做 ×100
    assert check_claim(rf(0.014699, "比例", ref("e", "x")), ev)["verdict"] == "inconsistent"


def test_money_never_uses_ratio_conversion():
    r = check_claim(rf(9070326096448, "元", ref()), EV)        # 差 100 倍
    assert r["verdict"] == "inconsistent" and "percent_vs_decimal" not in r["tags"]


@pytest.mark.parametrize("u", [None, "", "无", "N/A"])
def test_empty_unit_tries_three_scales(u):
    r = check_claim(rf(907.03, u, ref()), EV)
    assert r["verdict"] == "consistent" and r["matched"]["scale"] == 1e8
    bad = check_claim(rf(999.0, u, ref()), EV)
    assert bad["verdict"] == "inconsistent" and "unit_empty" in bad["tags"]


def test_unknown_unit_plain_compare_and_tag():
    bad = check_claim(rf(907.03, "万欧元", ref()), EV)
    assert bad["verdict"] == "inconsistent" and "unit_unparsed" in bad["tags"]
    assert check_claim(rf(5, "家", ref("num:only", "a")), EV)["verdict"] == "consistent"


# ---------------------------------------------------------------- 2.2 证据写法
def test_text_field_not_checked():
    r = check_claim(rf(1.0, "无", ref(AUD, "audit_result")), EV)
    assert (r["verdict"], r["reason"]) == ("no_comparable", "text_only")


def test_mixed_text_and_numeric_catches_and_tags_placeholder():
    r = check_claim(rf(1.0, "元", ref(AUD, "audit_result"), ref()), EV)
    assert r["verdict"] == "inconsistent" and "placeholder_suspect" in r["tags"]
    r2 = check_claim(rf(5.5, "亿元", ref(AUD, "audit_result"), ref()), EV)
    assert r2["verdict"] == "inconsistent" and "placeholder_suspect" not in r2["tags"]


def test_at_least_one_candidate():
    r = check_claim(rf(445.17, "亿元", ref(), ref(INC, "n_income")), EV)
    assert r["verdict"] == "consistent" and r["matched"]["field"] == "n_income" and r["n_candidates"] == 2


def test_quote_and_body():
    q = "合计派发现金红利30,000,000,000.00元"
    assert check_claim(rf(300, "亿元", {"evidence_id": DOC, "quote": q}), EV)["matched"]["kind"] == "quote"
    assert check_claim(rf(330, "亿元", {"evidence_id": DOC, "quote": q}), EV)["verdict"] == "inconsistent"
    assert check_claim(rf(300, "亿元", ref(DOC, "派息总额")), EV)["matched"]["kind"] == "body"
    assert check_claim(rf(330, "亿元", ref(DOC, "派息总额")), EV)["verdict"] == "inconsistent"


def test_no_comparable_reasons():
    assert check_claim(rf(1.0, "元", ref("nope:x")), EV)["reason"] == "evidence_absent"
    assert check_claim(rf(1.0, "元"), EV)["reason"] == "no_field_no_quote"
    assert check_claim(rf(1.0, "元", {"evidence_id": INC}), EV)["reason"] == "no_field_no_quote"
    assert check_claim(rf(1.0, "元", "not-a-dict"), EV)["reason"] == "no_field_no_quote"


# ---------------------------------------------------------------- 2.5 own_only
def test_own_only_ok():
    r = check_claim(rf(907.03, "亿元", own(INC, REV, "元")), EV)
    assert r["verdict"] == "consistent" and r["matched"]["kind"] == "own_only" and r["matched"]["field"] == "revenue"


def test_own_only_claim_differs():
    r = check_claim(rf(997.73, "亿元", own(INC, REV, "元")), EV)
    assert (r["verdict"], r["reason"]) == ("inconsistent", "own_only_claim_ne_own") and "own_only" in r["tags"]


def test_own_only_not_in_record():
    r = check_claim(rf(997.73, "亿元", own(INC, 997.73, "亿元")), EV)
    assert (r["verdict"], r["reason"]) == ("inconsistent", "own_only_not_in_record")


def test_own_only_found_in_record_text():
    r = check_claim(rf(300, "亿元", own(DOC, 300, "亿元")), EV)
    assert r["verdict"] == "consistent"


def test_own_only_empty_record():
    r = check_claim(rf(5, "元", own("empty:rec", 5)), EV)
    assert (r["verdict"], r["reason"]) == ("no_comparable", "own_only_no_record_number")
    assert check_claim(rf(6, "元", own("empty:rec", 5)), EV)["reason"] == "own_only_claim_ne_own"


def test_own_ignored_when_field_present():
    r = check_claim(rf(997.73, "亿元", ref(value=REV, unit="元")), EV)     # 逐条 value 对，声明 value 错
    assert r["verdict"] == "inconsistent" and r["reason"] == "value_mismatch"


# ---------------------------------------------------------------- 2.6 写法标记
def test_sum_and_midpoint_tags_do_not_change_verdict():
    s = check_claim(rf(300, "万元", ref(F2, "net_profit_min"), ref(F2, "net_profit_max")), EV)
    m = check_claim(rf(150, "万元", ref(F2, "net_profit_min"), ref(F2, "net_profit_max")), EV)
    assert s["verdict"] == m["verdict"] == "inconsistent"
    assert "sum_of_cited" in s["tags"] and "midpoint_of_cited" in m["tags"]
    other = check_claim(rf(170, "万元", ref(F2, "net_profit_min"), ref(F2, "net_profit_max")), EV)
    assert not {"sum_of_cited", "midpoint_of_cited"} & set(other["tags"])


def test_sum_uses_claim_units():
    r = check_claim(rf(1352.2, "亿元", ref(), ref(INC, "n_income")), EV)
    assert "sum_of_cited" in r["tags"]


def test_tag_set_is_prereg_convention_set():
    assert {"sum_of_cited", "midpoint_of_cited", "placeholder_suspect", "percent_vs_decimal"} == vr.CONVENTION_TAGS


def test_candidates_capped():
    refs = [ref(INC, "revenue") for _ in range(8)]
    r = check_claim(rf(1.0, "元", *refs), EV)
    assert r["n_candidates"] == 8 and len(r["candidates"]) == 5


# ---------------------------------------------------------------- 与 U17 的关系
@pytest.mark.parametrize("c", [rf(907.03, "亿元", ref()), rf(997.73, "亿元", ref()), rf(909.0, "亿元", ref(value=REV, unit="元")),
                               rf(1.47, "%", ref(FI, "or_yoy")), rf(1.0, "无", ref(AUD, "audit_result")),
                               rf(300, "亿元", ref(DOC, "派息总额")), rf(330, "亿元", ref(DOC, "派息总额"))])
def test_agrees_with_u17_on_plain_cases(c):
    assert (check_claim(c, EV)["verdict"] == "inconsistent") == (value_problem(c, EV) is not None)


def test_fixes_u17_known_false_rejects():
    for c in (rf(90703000000, "元", ref()), rf(57.09, "%", ref("tx:rate", "dv")), rf(907.03, "亿", ref())):
        assert value_problem(c, EV) is not None and check_claim(c, EV)["verdict"] == "consistent"


def test_real_s1_smoke_all_consistent():
    fx = json.loads((ROOT / "tests/v2/fixtures/assistant_s1_smoke_600519_20261026.json").read_text(encoding="utf-8"))
    out = json.loads(fx["model_output"])
    rows = report(out, fx["evidence"], verify(out, fx["evidence"]))
    assert rows["summary"]["n_triggers"] == 0 and rows["summary"]["n_claims"] == len(out["claims"])


# ---------------------------------------------------------------- 只报告：不改任何东西
def _output():
    return {"claims": [rf(997.73, "亿元", ref(value=REV, unit="元"), lid="c1"), rf(907.03, "亿元", ref(), lid="c2")]}


def test_report_only_harness_status_unchanged():
    out, ev = _output(), copy.deepcopy(EV)
    before = [(c.local_id, c.status, c.notes) for c in verify(out, ev)]
    assert {a: b for a, b, _ in before}["c1"] == "verified"                  # harness 放过了错值，这正是 U18 要报告的
    rep = report(out, ev, verify(out, ev))
    assert [(c.local_id, c.status, c.notes) for c in verify(out, ev)] == before
    assert [r["local_id"] for r in rep["claims"] if is_trigger(r)] == ["c1"]


def test_report_does_not_mutate_inputs():
    out, ev = _output(), copy.deepcopy(EV)
    checks = [{"local_id": "c1", "status": "verified"}, {"local_id": "c2", "status": "mismatch"}]
    a, b, k = copy.deepcopy(out), copy.deepcopy(ev), copy.deepcopy(checks)
    rep = report(out, ev, checks)
    assert out == a and ev == b and checks == k
    assert rep["claims"][1]["harness_pass"] is False and rep["summary"]["n_triggers"] == 1


def test_report_without_checks_has_no_harness_fields():
    rep = report(_output(), EV)
    assert "harness_status" not in rep["claims"][0] and "n_triggers" not in rep["summary"]
    assert rep["summary"]["verdict:inconsistent"] == 1 and rep["rule_version"] == "u18-v1"


def test_score_a1_ignores_report():
    out, ev = _output(), copy.deepcopy(EV)
    checks = [{"local_id": c.local_id, "status": c.status} for c in verify(out, ev)]
    gold = [{"fact_id": "f", "evidence_id": INC, "metric": "revenue"}]
    before = score_a1(out, checks, gold, "ok")
    report(out, ev, checks)
    assert score_a1(out, checks, gold, "ok") == before and before["recall"] == 1.0


def test_u16_path_does_not_import_module():
    code = ("import sys; sys.path.insert(0, 'scripts/v2'); import t054_ext; "
            "from quantmind.line_a.harness import slices, evalset, llm, verifier, loop; "
            "bad = [m for m in sys.modules if m.endswith('value_report') or m.startswith('quantmind.v2.assistant')]; "
            "print(bad); sys.exit(1 if bad else 0)")
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=120, env=env)
    assert r.returncode == 0, r.stdout + r.stderr


def test_only_the_script_imports_module():
    hits = [p.relative_to(ROOT).as_posix() for base in ("quantmind", "scripts") for p in (ROOT / base).rglob("*.py")
            if "value_report" in p.read_text(encoding="utf-8", errors="replace")]
    assert sorted(hits) == ["quantmind/line_a/harness/value_report.py", "scripts/v2/u18_value_check.py"]


def test_module_imports_only_verifier_and_stdlib():
    tree = ast.parse((ROOT / "quantmind/line_a/harness/value_report.py").read_text(encoding="utf-8"))
    mods = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    mods |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert mods == {"__future__", "math", "re", "unicodedata", "itertools", "typing", "quantmind.line_a.harness.verifier"}


# ---------------------------------------------------------------- 离线脚本：排除、标签、输出
@pytest.mark.parametrize("rel,bad", [
    ("eval/t054_R_holdout7/runs/x/y/A1_1.json", False), ("research/daily/2026-10-22/a.json", False),
    ("v2/u16_t054/t054_RC_holdout8/results.jsonl", True), ("v2/u16_t054/runs_manifest.jsonl", True),
    ("eval/t054_R_holdout8/runs/a.json", True), ("eval/x_holdout8_y/a.json", True),
    ("v2/personal/a.json", True), ("v2/llm_external/ledger/a.jsonl", True), ("v2/assistant/asks.jsonl", True),
    ("research/_llm_cache/a.json", True), ("eval/a/_llm_cache/b.json", True)])
def test_denied(rel, bad):
    assert vc.denied(rel) is bad


def _run_doc(claims, ev, status="ok"):
    return {"status": status, "output": {"claims": claims}, "evidence": ev}


def _write(p, doc):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


def _data(tmp_path):
    d = tmp_path / "line_a_v2"
    ev = {INC: EV[INC]}
    claims = [rf(997.73, "亿元", ref(value=REV, unit="元"), lid="c1"), rf(907.03, "亿元", ref(), lid="c2"),
              {"local_id": "c3", "claim_type": "inference", "text": "t", "inputs": ["c1"], "evidence": []},
              rf(999.0, "亿元", ref(value=999.0, unit="亿元"), lid="c4")]             # harness 已判 mismatch，不算触发
    _write(d / "eval/t054_R_holdout7/runs/20240222/600000.SH/A1_aa.json", _run_doc(claims, ev))
    _write(d / "eval/x7_local/runs/20240222/600000.SH/A1_bb.json", _run_doc(claims, ev))
    _write(d / "eval/t051_V_aborted/runs/20240222/600000.SH/A1_cc.json", _run_doc(claims, ev))
    _write(d / "research/daily/2026-10-22/runs_A2.json", _run_doc(claims[:2], ev))
    (d / "eval/t054_R_holdout7/results.jsonl").write_text(json.dumps({"n_gold": 10, "n_hit": 9}) + "\n", encoding="utf-8")
    for bad in ("eval/t054_R_holdout8/runs/a/b/A1_x.json", "eval/x/_llm_cache/runs/A1_x.json", "research/_llm_cache/x.json"):
        _write(d / bad, _run_doc(claims, ev))
    _write(d / "eval/t054_R_holdout7/summary.json", {"a": 1})
    return d


def test_iter_run_files_never_enters_denied(tmp_path):
    d = _data(tmp_path)
    got = [p.relative_to(d).as_posix() for _, p in vc.iter_run_files(d)]
    assert len(got) == 4 and not any("holdout8" in g or "_llm_cache" in g or g.endswith("summary.json") for g in got)


def test_iter_run_files_size_limit(tmp_path, monkeypatch):
    d = _data(tmp_path)
    monkeypatch.setattr(vc, "MAX_BYTES", 1)
    assert vc.iter_run_files(d) == []


JUDGE_STUB = '''import json
import re
U = {"元": 1, "亿元": 1e8}
NUM = re.compile(r"-?\\d+")
def dec(v):
    return 0
def close(v, truth, scale):
    return abs(v * scale - truth) <= 0.005 * abs(truth)
def loose_ok(c, ev):
    r = c["evidence"][0]
    return close(float(c["value"]), ev[r["evidence_id"]][r["field"]], U[c["unit"]]), 1
def other():
    return 1
raise SystemExit("模块层代码不应被执行")
'''


def _stub(tmp_path, monkeypatch, text=JUDGE_STUB):
    p = tmp_path / "judge_scan.py"
    p.write_text(text, encoding="utf-8")
    monkeypatch.setattr(vc, "JUDGE_SCAN_SHA256", hashlib.sha256(p.read_bytes()).hexdigest())
    return p


def test_load_labels_refuses_wrong_sha(tmp_path):
    p = tmp_path / "judge_scan.py"
    p.write_text(JUDGE_STUB, encoding="utf-8")
    with pytest.raises(SystemExit, match="sha256"):
        vc.load_labels(p)


def test_load_labels_takes_only_named_defs(tmp_path, monkeypatch):
    fn = vc.load_labels(_stub(tmp_path, monkeypatch))
    assert fn(rf(907.03, "亿元", ref()), EV) == (True, 1)
    assert fn(rf(997.03, "亿元", ref()), EV) == (False, 1)


def test_load_labels_refuses_missing_def(tmp_path, monkeypatch):
    with pytest.raises(SystemExit, match="缺定义"):
        vc.load_labels(_stub(tmp_path, monkeypatch, JUDGE_STUB.replace("def dec(v):", "def dec2(v):")))


def test_main_end_to_end_and_no_overwrite(tmp_path, monkeypatch):
    d = _data(tmp_path)
    before = {p: p.read_bytes() for p in d.rglob("*") if p.is_file()}
    stub = _stub(tmp_path, monkeypatch)
    assert vc.main(["--commit", "abc", "--data", str(d), "--judge-scan", str(stub)]) == 0
    assert all(p.read_bytes() == b for p, b in before.items())
    o = d / "v2/u18_value_check/run_abc"
    s = json.loads((o / "by_arm.json").read_text(encoding="utf-8"))
    assert {p.name for p in o.iterdir()} == {"claims.jsonl", "triggers.jsonl", "by_arm.json", "manifest.json"}
    assert s["groups"]["R"]["n_triggers"] == 1 and s["groups"]["R"]["all"]["label_off"] == 1
    assert s["groups"]["R"]["trigger_rate"] == 0.5
    assert s["by_arm"]["eval/t054_R_holdout7"]["dependents_if_enforced"] == 1
    assert s["groups"]["aborted"]["n_triggers"] == s["groups"]["research"]["n_triggers"] == s["groups"]["eval_other"]["n_triggers"] == 1
    m = json.loads((o / "manifest.json").read_text(encoding="utf-8"))
    assert len(m["files"]) == 4 and not any("holdout8" in f["path"] for f in m["files"])
    tr = [json.loads(x) for x in (o / "triggers.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(tr) == 4 and all(t["local_id"] == "c1" for t in tr)
    rec = s["recall_upper"]["eval/t054_R_holdout7"]
    assert rec == {"n_gold": 10, "n_hit": 9, "lost_hits_upper": 0, "recall": 0.9, "recall_after_lower": 0.9, "drop_pp_upper": 0.0}
    with pytest.raises(SystemExit, match="不覆盖"):
        vc.main(["--commit", "abc", "--data", str(d), "--judge-scan", str(stub)])


@pytest.mark.parametrize("arm,g", [("eval/t054_R_holdout4", "R"), ("eval/t054_R_holdout7", "R"), ("eval/t054_D2R_holdout5", "D2R"), ("eval/t054_D2R2_holdout7", "D2R"),
                                   ("eval/t054_D2_holdout4", "eval_other"), ("eval/t051_V_holdout2_aborted_trunc", "aborted"), ("research/daily", "research")])
def test_group_of(arm, g):
    assert vc.group_of(arm) == g


def test_wilson():
    assert vc.wilson(0, 0) is None
    lo, hi = vc.wilson(38, 42)
    assert 0.77 < lo < 0.79 and 0.96 < hi < 0.98
    assert vc.wilson(0, 23)[0] <= 1e-9


def test_dependents_transitive():
    cl = [{"local_id": "a"}, {"local_id": "b", "inputs": ["a"]}, {"local_id": "c", "inputs": ["b"]}, {"local_id": "d", "inputs": ["x"]}]
    assert vc.dependents(cl, {"a"}) == {"b", "c"}


def test_recall_lost_counts_only_uncovered_gold_pairs():
    e1 = {"evidence_id": "tushare:income:1", "field": "revenue"}
    e2 = {"evidence_id": "tushare:income:1", "field": "n_income"}
    e3 = {"evidence_id": "other:1", "field": "x"}
    cl = [{"local_id": "a", "evidence": [e1, e2, e3]}, {"local_id": "b", "evidence": [e1]}]
    assert vc.recall_lost({}, cl, {"a", "b"}, {"a"}) == 1


def test_gold_totals(tmp_path):
    (tmp_path / "results.jsonl").write_text('{"score":{"n_gold":4,"n_hit":2}}\n{"n_gold":6,"n_hit":6}\nnot json\n{"abstained":true}\n', encoding="utf-8")
    assert vc.gold_totals(tmp_path) == (10, 8)
    assert vc.gold_totals(tmp_path / "none") == (0, 0)


def test_inject_is_seeded_and_catches():
    stat1, stat2 = defaultdict(Counter), defaultdict(Counter)
    c = rf(907.03, "亿元", ref())
    for st in (stat1, stat2):
        rng = random.Random(vc.INJECT_SEED)
        for _ in range(60):
            vc.inject(c, EV, rng, st)
    assert stat1 == stat2 and sum(v["caught"] for v in stat1.values()) == sum(v["n"] for v in stat1.values()) > 0
    assert c["value"] == 907.03


def test_inject_skips_when_rounding_absorbs():
    st = defaultdict(Counter)
    rng = random.Random(1)
    rng.choice = lambda xs: 0.005
    vc.inject(rf(1, "元", ref("num:only", "a")), EV, rng, st)
    assert st["+0.005"]["skipped_rounding"] == 1 and st["+0.005"]["n"] == 0


def test_share_excludes_unlabelled():
    rows = [{"label": "OFF"}, {"label": "OK"}, {"label": "NONE"}]
    s = vc.share(rows)
    assert (s["n_triggers"], s["n_labelled"], s["label_off"], s["share"]) == (3, 2, 1, 0.5)
