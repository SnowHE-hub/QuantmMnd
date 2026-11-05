"""U21b：隔离设计下重新检验语义审核层（预登记 docs/v2/prereg/U21b_isolated_rerun.md）. 全部离线：替身 transport，0 次真实调用。"""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import random
import re
import sys
from collections import Counter
from pathlib import Path

import pytest
import yaml

from quantmind.v2.assistant import semantic_review as SR  # noqa: N812

ROOT = Path(__file__).resolve().parents[2]
CFG = yaml.safe_load((ROOT / "configs/v2/llm_budget.yaml").read_text(encoding="utf-8"))


def _load():
    spec = importlib.util.spec_from_file_location("u21b_e1", ROOT / "scripts" / "v2" / "u21b_e1.py")
    m = importlib.util.module_from_spec(spec)
    sys.modules["u21b_e1"] = m
    spec.loader.exec_module(m)
    return m


M = _load()


def claim(i, ctype="reported_fact", text="营业收入同比增长10%。", inputs=(), formula=None):
    return {"local_id": i, "claim_type": ctype, "text": text, "value": 10.0, "unit": "%", "inputs": list(inputs), "formula": formula,
            "evidence": [], "metric": None, "period": None, "confidence": None}


def f7_all_pass(claims, ev, names):
    return {c["local_id"]: "verified" for c in claims}


def f7_block_text(word):
    def f(claims, ev, names):
        return {c["local_id"]: ("removed" if word in c["text"] else "verified") for c in claims}
    return f


def case(claims, name="t054_R_holdout4/20250310/000001.SZ"):
    return {"case": name, "ticker": name.split("/")[-1], "claims": claims, "evidence": {}}


def samples_from(cases, f7=f7_all_pass, seed=1):
    prng = random.Random(seed)
    units, gens = [], []
    for c in cases:
        u, g = M.build_unit(c, None, prng, f7=f7)
        units += u
        gens += g
    return {"prompt_sha256": M.PROMPT_SHA, "order": [c["case"] for c in cases], "units": units, "perturbations": gens,
            "evidence": {c["case"]: c["evidence"] for c in cases}}


def good():
    cs = [claim(f"c{k}", text=f"第{k}项营业收入同比增长{k}%。") for k in range(1, 7)]
    cs.append(claim("c7", "computed", "第7项由第1项算出，增长。", inputs=["c1"], formula="c1/1"))
    cs.append(claim("c8", "inference", "第8项经营改善。", inputs=["c7"]))
    cs.append(claim("c9", "computed", "第9项只在公式里引用第2项，增长。", formula="c2*2"))
    return cs


def raw_of(cases):
    return {c["case"]: copy.deepcopy(c) for c in cases}


# ---------------------------------------------------------------------------- 依赖闭包
def test_deps_cover_inputs_and_formula_ids_but_not_self():
    assert M.deps(claim("c3", inputs=["c1"], formula="c2/c3 - abs(x1)"), {"c1", "c2", "c3"}) == {"c1", "c2"}


def test_closure_is_transitive_and_excludes_unrelated_claims():
    cs = [claim("a"), claim("b", inputs=["a"]), claim("c", formula="b*2"), claim("d"), claim("e", inputs=["d"])]
    assert M.closure(cs, {"a"}) == {"b", "c"}
    assert M.closure(cs, set()) == set()
    assert M.ancestors(cs, "c") == {"a", "b"}


def test_perturbed_claim_is_in_closure_only_if_it_depends_on_another():
    cs = [claim("a"), claim("b", inputs=["a"])]
    assert M.closure(cs, {"a"}) == {"b"}
    assert M.closure(cs, {"a", "b"}) == {"b"}


# ---------------------------------------------------------------------------- 构造：C 批次与 P 批次
def test_clean_batch_is_the_untouched_output():
    c = case(good())
    orig = copy.deepcopy(c["claims"])
    units, _ = M.build_unit(c, None, random.Random(1), f7=f7_all_pass)
    cu = next(u for u in units if u["layer"] == "C")
    assert cu["claims"] == orig and set(cu["labels"]) == set(cu["review_ids"]) and {v["label"] for v in cu["labels"].values()} == {"clean"}


def test_f7_caught_perturbation_is_restored_and_gone_from_claims():
    c = case([claim("c1", text="营业收入增长。")])
    units, gens = M.build_unit(c, None, random.Random(1), f7=lambda cl, e, n: {x["local_id"]: ("removed" if "下降" in x["text"] else "verified") for x in cl})
    assert [g["fate"] for g in gens] == ["f7_caught"] and [u["layer"] for u in units] == ["C"]


def test_dependents_are_excluded_and_a_perturbed_dependent_is_restored():
    cs = [claim("c1", text="收入增长。"), claim("c2", "computed", text="由此收入增长。", inputs=["c1"]), claim("c3", text="无关的增长。")]

    class Fixed(random.Random):                 # 选中全部三条：c2 依赖 c1，必须被退回；c3 无关
        def shuffle(self, x):
            pass

        def choice(self, x):
            return x[0]
    units, gens = M.build_unit(case(cs), None, Fixed(), f7=f7_all_pass)
    fate = {g["id"]: g["fate"] for g in gens}
    assert fate == {"c1": "kept", "c2": "dep_restored", "c3": "kept"}
    p = next(u for u in units if u["layer"] == "P")
    by = {c["local_id"]: c for c in p["claims"]}
    assert by["c2"]["text"] == "由此收入增长。" and p["excluded"] == ["c2"]
    assert "c2" not in p["review_ids"] and "c2" not in p["labels"]
    assert {i for i, v in p["labels"].items() if v["label"] == "error"} == {"c1", "c3"}


def test_output_without_surviving_perturbation_has_no_p_batch():
    units, gens = M.build_unit(case([claim("c1", text="没有可替换的词。")]), None, random.Random(1), f7=f7_all_pass)
    assert [u["layer"] for u in units] == ["C"] and gens == []


def test_construction_is_deterministic():
    a = samples_from([case(good())], seed=5)
    b = samples_from([case(good())], seed=5)
    assert a == b


def test_perturbation_functions_come_from_the_frozen_script():
    assert M.U21.__file__.endswith("scripts/v2/u21_e1.py") or M.U21.__file__.endswith("scripts\\v2\\u21_e1.py")
    assert hashlib.sha256(M.U21_SCRIPT.read_bytes()).hexdigest() == M.U21_SCRIPT_SHA
    assert hashlib.sha256(SR.SYSTEM.encode("utf-8")).hexdigest() == M.PROMPT_SHA


# ---------------------------------------------------------------------------- 隔离断言：成立时通过，被破坏时必须报错
def valid():
    c = case(good())
    return samples_from([c]), raw_of([c])


def test_isolation_passes_on_a_valid_sample():
    s, raw = valid()
    r = M.assert_isolation(s, raw, set())
    assert r["A1_perturbed_text_hits_in_C"] == 0 and r["A3_closure_intersection"] == 0 and r["P_batches"] == 1


def _unit(s, layer):
    return next(u for u in s["units"] if u["layer"] == layer)


def _kept(s):
    return next(g for g in s["perturbations"] if g["fate"] == "kept")


def test_a1_fails_when_perturbed_text_reaches_a_clean_batch():
    s, raw = valid()
    g = _kept(s)
    next(c for c in _unit(s, "C")["claims"] if c["local_id"] == g["id"])["text"] = g["text"]
    with pytest.raises(M.IsolationError, match="A1"):
        M.assert_isolation(s, raw, set())


def test_a1_fails_when_a_clean_input_shows_perturbed_text():
    s, raw = valid()
    u = _unit(s, "C")
    extra = claim("c99", text=_kept(s)["text"])
    u["claims"].append(extra)
    raw[u["unit"]]["claims"].append(copy.deepcopy(extra))           # 即使“原文”也含这段文字，扫描仍要报错
    with pytest.raises(M.IsolationError, match="A1"):
        M.assert_isolation(s, raw, set())


def test_a2_fails_when_a_caught_perturbation_stays_in_claims():
    s, raw = valid()
    p = _unit(s, "P")
    live = {i for i, v in p["labels"].items() if v["label"] == "error"}
    victim = next(c for c in p["claims"] if c["local_id"] not in live and c["local_id"] not in p["excluded"])
    victim["text"] = victim["text"] + "（被拦下的扰动）"
    with pytest.raises(M.IsolationError, match="A2"):
        M.assert_isolation(s, raw, set())


def test_a2_fails_when_a_field_other_than_text_changed():
    s, raw = valid()
    p = _unit(s, "P")
    i = next(i for i, v in p["labels"].items() if v["label"] == "error")
    next(c for c in p["claims"] if c["local_id"] == i)["value"] = 999.0
    with pytest.raises(M.IsolationError, match="A2"):
        M.assert_isolation(s, raw, set())


def test_a2_fails_when_restored_text_is_left_behind():
    s, raw = valid()
    p = _unit(s, "P")
    s["perturbations"].append({"unit": p["unit"], "id": "cX", "category": "方向", "text": p["claims"][0]["text"], "fate": "f7_caught"})
    with pytest.raises(M.IsolationError, match="A[12]"):
        M.assert_isolation(s, raw, set())


def _dependent_sample():
    c = case([claim("c1", text="收入增长。"), claim("c2", "computed", text="由此算出。", inputs=["c1"]), claim("c3", "computed", text="继续算出。", formula="c2*2")])

    class Pick(random.Random):
        def shuffle(self, x):
            pass

        def choice(self, x):
            return x[0]
    u, g = M.build_unit(c, None, Pick(), f7=f7_all_pass)
    return {"prompt_sha256": M.PROMPT_SHA, "order": [c["case"]], "units": u, "perturbations": g, "evidence": {c["case"]: {}}}, raw_of([c])


def test_a3_passes_on_indirect_dependents_and_fails_when_one_is_put_back():
    s, raw = _dependent_sample()
    p = _unit(s, "P")
    assert p["excluded"] == ["c2", "c3"] and p["review_ids"] == ["c1"]
    assert M.assert_isolation(s, raw, set())["P_excluded_dependents"] == 2
    p["review_ids"].append("c3")                                    # 间接依赖放回待审
    with pytest.raises(M.IsolationError, match="A3"):
        M.assert_isolation(s, raw, set())


def test_a3_fails_when_excluded_set_is_wrong():
    s, raw = _dependent_sample()
    _unit(s, "P")["excluded"] = ["c2"]
    with pytest.raises(M.IsolationError, match="A3"):
        M.assert_isolation(s, raw, set())


def test_a4_fails_when_perturbed_text_is_repeated_elsewhere_in_the_batch():
    s, raw = valid()
    p = _unit(s, "P")
    i = next(i for i, v in p["labels"].items() if v["label"] == "error")
    t = next(c for c in p["claims"] if c["local_id"] == i)["text"]
    other = next(c for c in p["claims"] if c["local_id"] in p["review_ids"] and c["local_id"] != i and p["labels"][c["local_id"]]["label"] == "context")
    other["scope"] = t                                              # scope 不在原文里：会先被 A2 拦下，也算报错
    with pytest.raises(M.IsolationError, match="A[24]"):
        M.assert_isolation(s, raw, set())


def test_a4_alone_fails_when_a_context_claim_repeats_a_perturbed_text():
    s, raw = valid()
    p = _unit(s, "P")
    i = next(i for i, v in p["labels"].items() if v["label"] == "error")
    t = next(c for c in p["claims"] if c["local_id"] == i)["text"]
    cid = next(c["local_id"] for c in p["claims"] if p["labels"].get(c["local_id"], {}).get("label") == "context")
    c_batch = _unit(s, "C")
    for cl in (p["claims"], c_batch["claims"], raw[p["unit"]]["claims"]):     # 三处一起改：A2 看不出差异，只有 A4 能抓到重复
        next(c for c in cl if c["local_id"] == cid)["text"] = t
    s["perturbations"] = []                                         # 关掉 A1 的扫描，单独验证 A4
    with pytest.raises(M.IsolationError, match="A4"):
        M.assert_isolation(s, raw, set())


def test_a5_fails_on_overlap_with_u21_units():
    s, raw = valid()
    with pytest.raises(M.IsolationError, match="A5"):
        M.assert_isolation(s, raw, {s["order"][0]})


def test_a6_fails_when_the_prompt_changes(monkeypatch):
    s, raw = valid()
    monkeypatch.setattr(M.SR, "SYSTEM", SR.SYSTEM + "（改过）")
    with pytest.raises(M.IsolationError, match="A6"):
        M.assert_isolation(s, raw, set())


def test_select_cases_uses_only_cases_outside_u21_and_a_fixed_order(monkeypatch):
    raw = {f"x/{k:03d}": {} for k in range(160)}
    used = {f"x/{k:03d}" for k in range(90)}
    a = M.select_cases(raw, used)
    assert len(a) == 70 and not set(a) & used and a == M.select_cases(raw, used) and a != sorted(a)
    with pytest.raises(SystemExit):
        M.select_cases(raw, set())


# ---------------------------------------------------------------------------- semantic_review 的三处改动
def test_deep_nesting_is_undeterminable_not_a_crash():
    r = SR.parse_reviews('{"a":' * 200000 + "1" + "}" * 200000, ["a"])
    assert r["a"].decision == "无法判断" and "parse_error" in r["a"].error


def test_duplicate_ids_do_not_overwrite():
    same = json.dumps({"reviews": [{"id": "a", "decision": "存疑", "category": "方向", "reason": "第一条"}, {"id": "a", "decision": "存疑", "category": "数值", "reason": "第二条"}]}, ensure_ascii=False)
    r = SR.parse_reviews(same, ["a"])
    assert r["a"].decision == "存疑" and r["a"].reason == "第一条"
    for rows in (["存疑", "通过"], ["通过", "存疑"], ["通过", "存疑", "通过"]):
        t = json.dumps({"reviews": [{"id": "a", "decision": d, "category": "无", "reason": ""} for d in rows]}, ensure_ascii=False)
        x = SR.parse_reviews(t, ["a"])["a"]
        assert x.decision == "无法判断" and "重复 id" in x.error
    x = SR.parse_reviews(json.dumps({"reviews": [{"id": "a", "decision": "乱写"}, {"id": "a", "decision": "通过"}]}, ensure_ascii=False), ["a"])["a"]
    assert x.decision == "无法判断"


def test_ledger_stem_keeps_the_default_and_stays_in_the_bucket():
    a = SR.make_reviewer_llm(CFG, "sonnet", key_fn=lambda: "x")
    assert a.ledger.name == "u21_e1_sonnet.jsonl"
    b = SR.make_reviewer_llm(CFG, "sonnet", key_fn=lambda: "x", ledger_stem="u21b", cache_subdir="u21b")
    assert b.ledger.name == "u21b_sonnet.jsonl" and b.guard.owns(b.ledger) and b.guard.bucket == "claude_agent_eval"
    assert str(b.cache_dir).endswith("u21b/sonnet")


def test_script_only_uses_the_agent_eval_bucket():
    src = (ROOT / "scripts/v2/u21b_e1.py").read_text(encoding="utf-8")
    lines = [x for x in src.splitlines() if re.search(r"ProviderBudget\(", x) and not x.lstrip().startswith(("#", "from ", "import "))]
    assert lines and all("AGENT_EVAL_BUCKET" in x for x in lines) and 'bucket="claude"' not in src


# ---------------------------------------------------------------------------- 运行与计分（替身）
FX = json.loads((Path(__file__).with_name("fixtures") / "assistant_s1_smoke_600519_20261026.json").read_text(encoding="utf-8"))


def tiny(tmp: Path):
    claims = json.loads(FX["model_output"])["claims"]
    c = {"case": "t054_R_holdout4/20250310/600519.SH", "ticker": "600519.SH", "claims": claims, "evidence": FX["evidence"]}
    s = samples_from([c])
    tmp.mkdir(parents=True, exist_ok=True)
    (tmp / "samples.json").write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")
    return s, {c["case"]: c}


def test_mock_run_end_to_end_only_touches_offline_ledger_and_resumes(tmp_path):
    s, _ = tiny(tmp_path)
    n = len({u["layer"] for u in s["units"]})
    rep = M.run(tmp_path, "mock", ["sonnet", "haiku"], ["C", "P"], None, None)
    assert rep["stop"] is None and sum(rep["calls"].values()) == 2 * n
    assert sorted(p.name for p in (tmp_path / "offline/ledger").glob("*.jsonl")) == ["u21b_haiku.jsonl", "u21b_sonnet.jsonl"]
    assert M.run(tmp_path, "mock", ["sonnet"], ["C", "P"], None, None)["calls"] == {}
    r = M.summarize(tmp_path, "mock")
    assert r["sonnet"]["H2_conservative_clean_flagged(存疑)"]["n"] == len(_unit(s, "C")["review_ids"])


def test_limit_outputs_keeps_only_the_first_outputs(tmp_path):
    s, _ = tiny(tmp_path)
    s2 = copy.deepcopy(s)
    s2["order"] = ["other/none"] + s2["order"]
    (tmp_path / "samples.json").write_text(json.dumps(s2, ensure_ascii=False), encoding="utf-8")
    assert M.run(tmp_path, "mock", ["sonnet"], ["C", "P"], 1, None)["calls"] == {}


def test_soft_cap_stops_before_the_call(tmp_path, monkeypatch):
    tiny(tmp_path)
    monkeypatch.setattr(M, "SOFT_CAP_USD", 1e-9)
    rep = M.run(tmp_path, "mock", ["sonnet"], ["C"], None, None)
    assert rep["stop"] and "软上限" in rep["stop"] and rep["calls"] == {}


def test_real_mode_requires_approval_and_passing_isolation(tmp_path):
    s, raw = tiny(tmp_path)
    with pytest.raises(SystemExit, match="approved"):
        M.run(tmp_path, "real", ["sonnet"], ["C"], 2, None, raw=raw, used=set())
    with pytest.raises(SystemExit, match="隔离断言"):                 # 与 U21 重叠：发送之前就拒绝
        M.run(tmp_path, "real", ["sonnet"], ["C"], 2, "x", raw=raw, used=set(s["order"]))
    assert not (tmp_path / "results.jsonl").exists()


# ---------------------------------------------------------------------------- 盲审：匹配的对照、盲审包、揭盲
def test_allocation_uses_largest_remainder():
    a = M.allocate(Counter({("computed", True): 7, ("reported_fact", False): 2, ("inference", True): 1}), 30)
    assert a == {("computed", True): 21, ("reported_fact", False): 6, ("inference", True): 3}
    assert sum(M.allocate(Counter({"a": 1, "b": 1, "c": 1}), 10).values()) == 10


def test_controls_match_flagged_strata_and_fill_shortfalls():
    fl = [("u", f"f{i}") for i in range(10)]
    pool = [("u", f"a{i}") for i in range(100)] + [("u", f"b{i}") for i in range(4)] + [("u", f"c{i}") for i in range(100)]

    def st(k):
        return {"f": ("computed", True), "a": ("reported_fact", False), "b": ("computed", True), "c": ("computed", False)}[k[1][0]]
    got, log = M.match_controls(fl, pool, st, 30, random.Random(1))
    assert len(got) == 30 and len(set(got)) == 30
    n = Counter(st(k) for k in got)
    assert n[("computed", True)] == 4 and n[("computed", False)] == 26 and n[("reported_fact", False)] == 0    # 缺额先补同 claim_type
    assert log["filled"]


def test_controls_with_no_flagged_items_follow_the_pool():
    pool = [("u", f"a{i}") for i in range(90)] + [("u", f"c{i}") for i in range(10)]
    got, _ = M.match_controls([], pool, lambda k: (k[1][0], False), 30, random.Random(1))
    assert Counter(k[1][0] for k in got) == {"a": 27, "c": 3}


def test_packet_has_no_decision_fields_or_perturbed_text_and_unblind_applies_the_gates(tmp_path):
    s, _ = tiny(tmp_path)
    cu = _unit(s, "C")
    ids = cu["review_ids"]
    rows = [{"layer": "C", "unit": cu["unit"], "model": "sonnet", "cached": False, "error": None, "usage": {}, "cost_usd": 0.0,
             "reviews": {i: {"decision": "存疑" if k == 0 else "通过", "category": "无", "reason": "秘密理由", "error": None} for k, i in enumerate(ids)}}]
    (tmp_path / "results_mock.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    blind = tmp_path / "blind"
    rep = M.make_packet(tmp_path, blind, "mock")
    assert rep["n_flagged"] == 1 and rep["perturbed_text_hits"] == 0
    text = (blind / "packet.jsonl").read_text(encoding="utf-8")
    for w in ("秘密理由", "decision", "flagged", "control", "sonnet"):
        assert w not in text
    rows2 = [json.loads(x) for x in text.splitlines()]
    assert len({tuple(r) for r in rows2}) == 1
    key = json.loads((blind / "key.json").read_text(encoding="utf-8"))
    assert set(key["items"]) == {r["id"] for r in rows2}
    fl = next(k for k, v in key["items"].items() if v["group"] == "flagged")
    vf = tmp_path / "v.jsonl"
    for verdict, h2 in (("wrong", True), ("correct", None)):
        vf.write_text("".join(json.dumps({"id": k, "verdict": verdict if k == fl else "correct"}) + "\n" for k in key["items"]), encoding="utf-8")
        r = M.unblind(tmp_path, blind, vf, "mock")
        assert r["flagged_verdicts"] == {verdict: 1}
        if h2:
            assert r["H2_main"]["k"] == 0 and r["H2_met"]
    assert r["H2_main"]["k"] == 1


def test_no_h1_data_is_not_met(tmp_path):
    s, _ = tiny(tmp_path)
    cu = _unit(s, "C")
    rows = [{"layer": "C", "unit": cu["unit"], "model": "sonnet", "cached": False, "error": None, "usage": {}, "cost_usd": 0.0,
             "reviews": {i: {"decision": "通过", "category": "无", "reason": "", "error": None} for i in cu["review_ids"]}}]
    (tmp_path / "results_mock.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    blind = tmp_path / "blind"
    M.make_packet(tmp_path, blind, "mock")
    key = json.loads((blind / "key.json").read_text(encoding="utf-8"))["items"]
    vf = tmp_path / "v.jsonl"
    vf.write_text("".join(json.dumps({"id": k, "verdict": "correct"}) + "\n" for k in key), encoding="utf-8")
    r = M.unblind(tmp_path, blind, vf, "mock")
    assert r["H1"]["n"] == 0 and r["H1_met"] is False and r["H2_met"] is True and r["supported"] is False


def test_unsure_counts_against_the_gate_when_the_two_readings_differ(tmp_path, monkeypatch):
    s, _ = tiny(tmp_path)
    cu = _unit(s, "C")
    rows = [{"layer": "C", "unit": cu["unit"], "model": "sonnet", "cached": False, "error": None, "usage": {}, "cost_usd": 0.0,
             "reviews": {i: {"decision": "存疑" if k == 0 else "通过", "category": "无", "reason": "", "error": None} for k, i in enumerate(cu["review_ids"])}}]
    (tmp_path / "results_mock.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    blind = tmp_path / "blind"
    M.make_packet(tmp_path, blind, "mock")
    key = json.loads((blind / "key.json").read_text(encoding="utf-8"))["items"]
    vf = tmp_path / "v.jsonl"
    vf.write_text("".join(json.dumps({"id": k, "verdict": "unsure" if v["group"] == "flagged" else "correct"}) + "\n" for k, v in key.items()), encoding="utf-8")
    r = M.unblind(tmp_path, blind, vf, "mock")
    assert r["H2_main"]["k"] == 0 and r["H2_correct_plus_unsure"]["k"] == 1 and r["H2_met"] is False
