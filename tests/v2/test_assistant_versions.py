"""V2 U2：证据版本化——同一事实的旧值默认不进上下文；按 as_of 用当时生效的版本（不前视）；证据预算."""
from __future__ import annotations

import json

import pandas as pd

from quantmind.v2.assistant import engine as en
from quantmind.v2.assistant.answer import compose
from quantmind.v2.assistant.tools import Sources, build_tools
from quantmind.v2.assistant.versions import (
    NoVersions,
    Versions,
    version_financials,
    version_forecasts,
    version_pool,
)

T = "600000.SH"


def inc(end, ann, np_, rev=1.0e10):
    return {"evidence_id": f"tushare:income:{T}:{end}:{ann}", "end_date": end, "ann_date": ann, "n_income_attr_p": np_,
            "revenue": rev, "_units": {"n_income_attr_p": "元", "revenue": "元"}}


class FakeVersions(Versions):
    """合成的版本数据（不读任何文件）。"""

    def __init__(self, stmt=None, fina=None, reports=None, expresses=None):
        super().__init__()
        self._s, self._f = stmt or {}, fina
        self._r, self._e = reports or {}, expresses or {}

    def stmt(self, table, ticker):
        return self._s.get(table, pd.DataFrame())

    def fina(self, ticker):
        return self._f if self._f is not None else pd.DataFrame()

    def reports(self, ticker, as_of):
        return {e: i for e, (i, ann) in self._r.items() if ann <= as_of.replace("-", "")}

    def expresses(self, ticker, as_of):
        return {e: i for e, (i, ann) in self._e.items() if ann <= as_of.replace("-", "")}


def test_two_announced_versions_only_latest_in_context():
    out = {"ticker": T, "tables": {"income": [inc("20250630", "20250829", 2300866000.0), inc("20250630", "20250808", 2294488789.2)]}}
    res = version_financials(out, T, "2026-10-23", NoVersions())
    assert [r["evidence_id"] for r in res["tables"]["income"]] == [f"tushare:income:{T}:20250630:20250829"]
    assert "2294488789.2" not in json.dumps(res)                              # 旧值不进上下文
    assert res["superseded"] == [{"evidence_id": f"tushare:income:{T}:20250630:20250808", "ann_date": "20250808",
                                  "superseded_by": f"tushare:income:{T}:20250630:20250829", "reason": "同一报告期有更晚生效的版本"}]
    cur = res["tables"]["income"][0]["_version"]
    assert cur["ann_date"] == "20250829" and cur["supersedes"] == [f"tushare:income:{T}:20250630:20250808"]
    both = version_financials(out, T, "2026-10-23", NoVersions(), include_superseded=True)
    old = [r for r in both["tables"]["income"] if r["_version"].get("superseded_by")]
    assert len(both["tables"]["income"]) == 2 and old[0]["n_income_attr_p"] == 2294488789.2
    # as_of 在第二版公告之前：只有第一版（DataTools 本来就按公告日过滤，这里确认不会误判）
    early = version_financials({"ticker": T, "tables": {"income": [inc("20250630", "20250808", 2294488789.2)]}}, T, "2025-08-20", NoVersions())
    assert early["tables"]["income"][0]["n_income_attr_p"] == 2294488789.2 and "superseded" not in early


def test_restatement_under_same_ann_date_uses_version_effective_at_as_of():
    pit = pd.DataFrame({"ts_code": T, "end_date": "20260331", "ann_date": "20260428", "f_ann_date": ["20260428", "20260509"],
                        "eff": ["20260428", "20260509"], "n_income_attr_p": [199100742.14, 184563912.14], "revenue": [2.8794e9, 2.8794e9],
                        "_row": [1, 2]})
    vs = FakeVersions(stmt={"income": pit})
    lake = {"ticker": T, "tables": {"income": [inc("20260331", "20260428", 184563912.14, 2.8794e9)]}}   # 数据湖：更正版挂在原 ann_date 下
    before = version_financials(lake, T, "2026-05-06", vs)["tables"]["income"][0]
    assert before["n_income_attr_p"] == 199100742.14 and before["_version"]["pit_corrected"] is True
    assert before["_version"]["effective_from"] == "20260428" and "20260509" not in json.dumps(before)   # 不写出未来的生效日
    after = version_financials(lake, T, "2026-05-11", vs)["tables"]["income"][0]
    assert after["n_income_attr_p"] == 184563912.14 and after["_version"]["effective_from"] == "20260509"
    assert after["_version"]["supersedes"] == [f"tushare:income:{T}:20260331:20260428@20260428"]


def test_fina_indicator_uses_pit_availability():
    fi = pd.DataFrame({"ts_code": T, "end_date": "20260331", "ann_date": "20260428", "eff": ["20260428", "20260601"],
                       "roe": [2.2556, 2.2761], "_row": [1, 2]})
    rec = {"evidence_id": f"tushare:fina_indicator_full:{T}:20260331:20260428", "end_date": "20260331", "ann_date": "20260428",
           "roe": 2.2761, "_units": {"roe": "%"}}
    vs = FakeVersions(fina=fi)
    out = {"ticker": T, "tables": {"fina_indicator_full": [rec]}}
    assert version_financials(out, T, "2026-05-01", vs)["tables"]["fina_indicator_full"][0]["roe"] == 2.2556
    assert version_financials(out, T, "2026-06-02", vs)["tables"]["fina_indicator_full"][0]["roe"] == 2.2761


def test_not_yet_effective_record_is_withheld():
    pit = pd.DataFrame({"ts_code": T, "end_date": "20260331", "ann_date": "20260428", "f_ann_date": ["20260509"], "eff": ["20260509"],
                        "n_income_attr_p": [1.0], "revenue": [2.0], "_row": [1]})
    res = version_financials({"ticker": T, "tables": {"income": [inc("20260331", "20260428", 1.0, 2.0)]}}, T, "2026-05-01",
                             FakeVersions(stmt={"income": pit}))
    assert res["tables"]["income"] == []


def fc(end, ann, lo, hi, typ="预增"):
    return {"evidence_id": f"tushare:forecast:{T}:{end}:{ann}", "end_date": end, "ann_date": ann, "type": typ,
            "net_profit_min": lo, "net_profit_max": hi, "_units": {"net_profit_min": "万元", "net_profit_max": "万元"}}


def ex(end, ann, n):
    return {"evidence_id": f"tushare:express:{T}:{end}:{ann}", "end_date": end, "ann_date": ann, "n_income": n, "_units": {"n_income": "元"}}


def test_forecast_revision_express_and_report_supersede():
    out = {"ticker": T, "forecast": [fc("20260630", "20260812", 6555.96, 6856.42), fc("20260630", "20260715", 2516.92, 2817.38),
                                     fc("20251231", "20260120", 100.0, 120.0)],
           "express": [ex("20251231", "20260301", 1.1e6)]}
    vs = FakeVersions(reports={"20251231": (f"tushare:income:{T}:20251231:20260428", "20260428")})
    r1 = version_forecasts(out, T, "2026-08-13", vs)
    assert [x["evidence_id"].split(":")[-1] for x in r1["forecast"]] == ["20260812"] and r1["express"] == []
    why = {s["evidence_id"].split(":", 2)[1] + ":" + s["evidence_id"].split(":")[-1]: s["reason"] for s in r1["superseded"]}
    assert why == {"forecast:20260715": "同一报告期有更晚生效的版本", "forecast:20260120": "同期正式利润表已公告",
                   "express:20260301": "同期正式利润表已公告"}
    assert "2516.92" not in json.dumps(r1)
    # 年报公告之前：2025 年度的预告被快报取代，快报仍是现值
    r0 = version_forecasts(out, T, "2026-03-05", vs)
    assert [x["evidence_id"].split(":")[-1] for x in r0["express"]] == ["20260301"]
    assert {s["superseded_by"] for s in r0["superseded"] if "20251231" in s["evidence_id"]} == {f"tushare:express:{T}:20251231:20260301"}


def test_versioned_pool_removes_claims_citing_superseded_values():
    pool = {r["evidence_id"]: r for r in (inc("20250630", "20250829", 2300866000.0), inc("20250630", "20250808", 2294488789.2))}
    new, sup = version_pool(pool, T, "2026-10-23", NoVersions())
    assert set(new) == {f"tushare:income:{T}:20250630:20250829"} and sup == {
        f"tushare:income:{T}:20250630:20250808": f"tushare:income:{T}:20250630:20250829"}
    claim = {"local_id": "c1", "claim_type": "reported_fact", "text": "2025年半年报归母净利润22.94亿元。", "value": 2294488789.2, "unit": "元",
             "evidence": [{"evidence_id": f"tushare:income:{T}:20250630:20250808", "field": "n_income_attr_p"}]}
    assert compose({"answer": "", "claims": [claim]}, pool)["claims"][0]["status"] == "verified"           # 基线：旧值也"已核实"
    assert compose({"answer": "", "claims": [claim]}, new)["removed"][0]["status"] == "missing_evidence"   # 版本化：旧值不在池里


class TwoVersionDataTools:
    def financial_snapshot(self, ticker, periods=4):
        return {"ticker": ticker, "tables": {"income": [inc("20250630", "20250829", 2300866000.0), inc("20250630", "20250808", 2294488789.2)]}}


def test_old_value_never_reaches_the_model(tmp_path, make_ref, scripted, make_tool_call):
    tr = scripted([{"tool_calls": [make_tool_call("financials", 1, ticker=T)]},
                   {"content": json.dumps({"as_of": "2026-10-23", "answer": "", "claims": []}, ensure_ascii=False)}])
    deps = en.AskDeps(cfg=en.load_cfg(), ref=make_ref(), transport=tr, base_dir=tmp_path / "a",
                      sources_fn=lambda d: Sources(as_of=d, data_tools=TwoVersionDataTools()))
    en.ask("浦发银行2025年半年报利润多少？", deps)
    sent = json.dumps(tr.bodies, ensure_ascii=False)
    assert "2300866000" in sent and "2294488789" not in sent and "superseded_by" in sent


def test_evidence_budget_per_call_and_per_ask():
    src = Sources(as_of="2026-10-23", data_tools=TwoVersionDataTools())
    small = {t.name: t for t in build_tools(src, [T], max_chars_per_call=100)}
    assert "超过单次证据上限" in small["financials"].fn(ticker=T)["error"]
    probe = {t.name: t for t in build_tools(Sources(as_of="2026-10-23", data_tools=TwoVersionDataTools()), [T])}
    n = len(json.dumps(probe["financials"].fn(ticker=T), ensure_ascii=False, default=str))
    tools = {t.name: t for t in build_tools(Sources(as_of="2026-10-23", data_tools=TwoVersionDataTools()), [T],
                                             max_chars_per_ask=n + n // 2)}
    assert "tables" in tools["financials"].fn(ticker=T)                       # 第一次放得下
    assert "证据预算" in tools["financials"].fn(ticker=T, periods=2)["error"]   # 第二次超出整次上限
