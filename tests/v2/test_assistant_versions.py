"""V2 U2：证据版本化——同一事实的旧值默认不进上下文；按 as_of 用当时生效的版本（不前视）；证据预算."""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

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
    assert res["superseded"] == [{"id": f"tushare:income:{T}:20250630:20250808", "ann_date": "20250808",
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
    # 不静默丢掉：withheld 里告诉模型这一期有公告记录、但当时的数值不可考；不带数值，也不写出未来的生效日
    assert [w["id"] for w in res["withheld"]] == [f"tushare:income:{T}:20260331:20260428"]
    assert res["withheld"][0]["ann_date"] == "20260428" and "不可考" in res["withheld"][0]["reason"]
    s = json.dumps(res["withheld"], ensure_ascii=False)
    assert "20260509" not in s and "n_income_attr_p" not in s and "evidence_id" not in s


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
    why = {s["id"].split(":", 2)[1] + ":" + s["id"].split(":")[-1]: s["reason"] for s in r1["superseded"]}
    assert why == {"forecast:20260715": "同一报告期有更晚生效的版本", "forecast:20260120": "同期正式利润表已公告",
                   "express:20260301": "同期正式利润表已公告"}
    assert "2516.92" not in json.dumps(r1)
    # 年报公告之前：2025 年度的预告被快报取代，快报仍是现值
    r0 = version_forecasts(out, T, "2026-03-05", vs)
    assert [x["evidence_id"].split(":")[-1] for x in r0["express"]] == ["20260301"]
    assert {s["superseded_by"] for s in r0["superseded"] if "20251231" in s["id"]} == {f"tushare:express:{T}:20251231:20260301"}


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


# ---------------------------------------------------------------------------- U2 返工（Judge P6.1-U2：B2、B3、非阻塞项）
CF_FIELDS = ("n_cashflow_act", "c_paid_invest", "c_pay_acq_const_fiolta", "free_cashflow")


def cf(tk, end, ann, vals):
    return {"evidence_id": f"tushare:cashflow:{tk}:{end}:{ann}", "end_date": end, "ann_date": ann, **dict(zip(CF_FIELDS, vals, strict=True)),
            "_units": dict.fromkeys(CF_FIELDS, "元")}


def pit_rows(tk, end, ann, rows, fields):
    """rows：[(f_ann_date, update_flag, _row, 取值…)]，排列与 Versions.stmt 一致（按生效日、_row）。"""
    df = pd.DataFrame([{"ts_code": tk, "end_date": end, "ann_date": ann, "f_ann_date": f, "eff": f, "update_flag": u, "_row": n,
                        **dict(zip(fields, v, strict=True))} for f, u, n, *v in rows])
    return df.sort_values(["eff", "_row"], kind="mergesort").reset_index(drop=True)


NAN = float("nan")
# 000637.SZ 2025H1 现金流量表（lake / lake_pit 实际取值，Judge §3.3）：首发版（生效 20250830）free_cashflow 为空，
# 更正版（生效 20260806）有值；数据湖挂在 ann 20250830 下的这一行 free_cashflow = 225529633.36（两版都不是）
P637 = pit_rows("000637.SZ", "20250630", "20250830",
                [("20250830", "0", 6, 13312216.53, NAN, 27086980.85, NAN),
                 ("20260806", "1", 5, -95436391.72, NAN, 27086980.85, 222768370.04)], CF_FIELDS)
L637 = cf("000637.SZ", "20250630", "20250830", (13312216.53, None, 27086980.85, 225529633.36))


def test_b2_field_empty_in_first_version_is_not_filled_from_lake():
    vs = FakeVersions(stmt={"cashflow": P637})
    out = {"ticker": "000637.SZ", "tables": {"cashflow": [L637]}}
    r = version_financials(out, "000637.SZ", "2025-08-30", vs)["tables"]["cashflow"][0]
    assert r["free_cashflow"] is None                                  # 当时版本没有这个字段 → 置空，不回落到数据湖值
    assert r["n_cashflow_act"] == 13312216.53 and r["_version"]["effective_from"] == "20250830"
    assert r["_version"]["pit_corrected"] is True
    s = json.dumps(r)
    assert "225529633" not in s and "222768370" not in s and "20260806" not in s
    # 更正版生效之后：显示更正版（数据湖值 225529633.36 是更晚的重算，两版都不是，同样不出现）
    r2 = version_financials(out, "000637.SZ", "2026-08-10", vs)["tables"]["cashflow"][0]
    assert r2["free_cashflow"] == 222768370.04 and r2["n_cashflow_act"] == -95436391.72 and r2["_version"]["effective_from"] == "20260806"
    assert "225529633" not in json.dumps(r2)


LAKE_PIT = Path("/home/lenovo/projects/quantmind/data/lake_pit")


@pytest.mark.skipif(not (LAKE_PIT / "cashflow.parquet").exists(), reason="没有 lake_pit（真实数据）")
def test_b2_real_data_000637_as_of_20250830():
    from quantmind.line_a.harness.tools_data import DataTools
    from quantmind.v2.assistant.tools import LAKE
    snap = DataTools(lake=LAKE, as_of="20250830").financial_snapshot("000637.SZ", periods=1)
    out = {"ticker": "000637.SZ", "tables": {"cashflow": snap["tables"]["cashflow"]}}
    raw = next(x for x in out["tables"]["cashflow"] if x["evidence_id"].endswith(":20250630:20250830"))
    assert raw["free_cashflow"] is not None                           # 原始数据湖：有值（前视 / 重算）
    r = version_financials(out, "000637.SZ", "2025-08-30", Versions())["tables"]["cashflow"]
    rec = next(x for x in r if x["evidence_id"] == raw["evidence_id"])
    assert rec["free_cashflow"] is None and rec["_version"]["effective_from"] == "20250830"


# 000976.SZ 2022 年报现金流量表：同一 f_ann_date（20230429）两行，update_flag 1 / 0，只差 free_cashflow（Judge §3.2）
P976 = pit_rows("000976.SZ", "20221231", "20230429",
                [("20230429", "1", 5, -139129596.75, NAN, 1985955.13, -342266370.54),
                 ("20230429", "0", 6, -139129596.75, NAN, 1985955.13, -230624606.47)], CF_FIELDS)


def test_b3_same_day_update_flag_rows_are_one_version():
    vs = FakeVersions(stmt={"cashflow": P976})
    for fcf in (-342266370.54, -230624606.47):                        # 数据湖等于同日任何一行：都不是"另一个版本"
        lake = cf("000976.SZ", "20221231", "20230429", (-139129596.75, None, 1985955.13, fcf))
        r = version_financials({"ticker": "000976.SZ", "tables": {"cashflow": [lake]}}, "000976.SZ", "2023-05-05", vs)["tables"]["cashflow"][0]
        assert r["free_cashflow"] == fcf and "pit_corrected" not in r["_version"]
        assert r["_version"]["effective_from"] == "20230429" and r["_version"]["supersedes"] == []
    # 同日重复 + 之后一次真正的更正：版本只有两个（不是三个）；更正前显示代表行（update_flag = 1）
    p = pit_rows("000976.SZ", "20221231", "20230429",
                 [("20230429", "1", 5, -139129596.75, NAN, 1985955.13, -342266370.54),
                  ("20230429", "0", 6, -139129596.75, NAN, 1985955.13, -230624606.47),
                  ("20240420", "1", 4, -100000000.0, NAN, 1985955.13, -300000000.0)], CF_FIELDS)
    vs2 = FakeVersions(stmt={"cashflow": p})
    lake = cf("000976.SZ", "20221231", "20230429", (-100000000.0, None, 1985955.13, -300000000.0))
    before = version_financials({"ticker": "000976.SZ", "tables": {"cashflow": [lake]}}, "000976.SZ", "2023-05-05", vs2)["tables"]["cashflow"][0]
    assert before["free_cashflow"] == -342266370.54 and before["_version"]["pit_corrected"] is True
    after = version_financials({"ticker": "000976.SZ", "tables": {"cashflow": [lake]}}, "000976.SZ", "2024-05-01", vs2)["tables"]["cashflow"][0]
    assert after["_version"]["supersedes"] == ["tushare:cashflow:000976.SZ:20221231:20230429@20230429"]
    assert "pit_corrected" not in after["_version"] and after["free_cashflow"] == -300000000.0


def test_absolute_tolerance_keeps_versions_that_differ_by_a_few_hundred_yuan():
    # 002245.SZ 2022 年报：两版归母净利润只差 346 元（1e-6 相对容差下会被当成同一版）
    fields = ("n_income_attr_p", "revenue")
    p = pit_rows("002245.SZ", "20221231", "20230425",
                 [("20230425", "0", 21, 378343919.83, 6285116746.33), ("20240403", "1", 20, 378344266.18, 6285116746.33)], fields)
    vs = FakeVersions(stmt={"income": p})
    lake = {"evidence_id": "tushare:income:002245.SZ:20221231:20230425", "end_date": "20221231", "ann_date": "20230425",
            "n_income_attr_p": 378344266.18, "revenue": 6285116746.33, "_units": dict.fromkeys(fields, "元")}
    r = version_financials({"ticker": "002245.SZ", "tables": {"income": [lake]}}, "002245.SZ", "2023-04-25", vs)["tables"]["income"][0]
    assert r["n_income_attr_p"] == 378343919.83 and r["_version"]["pit_corrected"] is True
    r2 = version_financials({"ticker": "002245.SZ", "tables": {"income": [lake]}}, "002245.SZ", "2024-04-03", vs)["tables"]["income"][0]
    assert r2["n_income_attr_p"] == 378344266.18 and "pit_corrected" not in r2["_version"]


def test_eval_has_values_uses_absolute_tolerance():
    from quantmind.v2.assistant.versions_eval import _has_values
    rec = {"evidence_id": "e", "n_income_attr_p": 378343919.83, "roe": 2.2556}
    assert _has_values([rec], "e", ["n_income_attr_p"], {"n_income_attr_p": 378343919.83})
    assert not _has_values([rec], "e", ["n_income_attr_p"], {"n_income_attr_p": 378344266.18})       # 差 346 元：不是同一个值
    assert not _has_values([rec], "e", ["roe"], {"roe": 2.2557}, units={"roe": "%"})
    assert _has_values([rec], "e", ["roe"], {"roe": 2.25560001}, units={"roe": "%"})


def test_express_not_superseded_by_a_withheld_report(tmp_path):
    """第 2 轮评估发现：正式利润表在 as_of 时 withheld（lake_pit 只有更晚生效的版本）时，快报不能被它取代（否则两边的数都看不到）。"""
    lake, pit = tmp_path / "lake", tmp_path / "lake_pit"
    lake.mkdir()
    pit.mkdir()
    tk = "002089.SZ"
    pd.DataFrame({"ts_code": [tk], "end_date": ["20181231"], "ann_date": ["20190430"], "n_income_attr_p": [5.0]}).to_parquet(lake / "income.parquet")
    pd.DataFrame({"ts_code": [tk], "end_date": ["20181231"], "ann_date": ["20190430"], "f_ann_date": ["20200110"], "report_type": ["1"],
                  "update_flag": ["1"], "_row": [1], "n_income_attr_p": [5.0]}).to_parquet(pit / "income.parquet")

    def vs():
        return Versions(lake=lake, lake_pit=pit, frozen_fina=tmp_path / "none.parquet")
    out = {"ticker": tk, "forecast": [], "express": [{"evidence_id": f"tushare:express:{tk}:20181231:20190228", "end_date": "20181231",
                                                     "ann_date": "20190228", "n_income": 4.0, "_units": {"n_income": "元"}}]}
    r = version_forecasts(out, tk, "2019-04-30", vs())
    assert [x["n_income"] for x in r["express"]] == [4.0] and "superseded" not in r          # 报表当时不可考：快报仍是现值
    r2 = version_forecasts(out, tk, "2020-01-10", vs())
    assert r2["express"] == [] and r2["superseded"][0]["superseded_by"] == f"tushare:income:{tk}:20181231:20190430"


def test_eval_r2_field_classification():
    """第 2 轮评估的归类（R2.3）：前视 / 同日重复 / lake 比 lake_pit 新 / withheld 互不混淆。"""
    from quantmind.v2.assistant.versions_eval import classify_field
    # 000637.SZ：首发版 free_cashflow 为空、更正版 2026-08-06 生效；数据湖值两版都不是 → as_of 首发日是前视（存在更晚版本且与当时版本不同）
    k = classify_field(P637, "free_cashflow", 225529633.36, "2025-08-30", "元")
    assert k["m2"] and not (k["m3"] or k["m4"] or k["m5"])
    assert not any(classify_field(P637, "n_cashflow_act", 13312216.53, "2025-08-30", "元").values())    # 与当时版本相同：不归类
    # 000976.SZ：同日 update_flag 重复，引用了非代表行（update_flag 0）的值 → 同日重复，不是前视
    k = classify_field(P976, "free_cashflow", -230624606.47, "2023-05-05", "元")
    assert k["m3"] and not k["m2"]
    assert not any(classify_field(P976, "free_cashflow", -342266370.54, "2023-05-05", "元").values())
    # 与 lake_pit 任何一行都不同、且没有更晚的版本 → lake 比 lake_pit 新
    k = classify_field(P976, "free_cashflow", -1.0, "2023-05-05", "元")
    assert k["m4"] and not k["m2"]
    # as_of 早于任何版本的生效日 → withheld
    assert classify_field(P976, "free_cashflow", -1.0, "2023-04-28", "元")["m5"]


def test_pit_guard_checks_version_effective_from():
    """guards.AVAIL_KEYS 含 effective_from（Judge 变异 M5 去掉它时没有测试失败）。"""
    from quantmind.v2.assistant.guards import pit_checked, pit_violations
    rec = {"evidence_id": f"tushare:income:{T}:20260331:20260428", "ann_date": "20260428", "n_income_attr_p": 1.0,
           "_version": {"ann_date": "20260428", "effective_from": "20260509", "source": "lake_pit", "supersedes": []}}
    res = {"ticker": T, "tables": {"income": [rec]}}
    assert pit_violations(res, "2026-05-01") == [("tables.income[0]._version.effective_from", "20260509")]
    blocked = pit_checked("financials", res, "2026-05-01")
    assert "tables" not in blocked and "effective_from" in blocked["error"] and "20260509" not in blocked["error"]
    assert pit_checked("financials", res, "2026-05-09") is res


def test_wants_superseded_keywords():
    from quantmind.v2.assistant.versions import wants_superseded
    for q in ("业绩预告兑现了吗", "和快报比差多少", "预告修正了多少", "三季报更正前后", "有没有预期差"):
        assert wants_superseded(q), q
    assert not wants_superseded("浦发银行2025年半年报利润多少？")


OLD = f"tushare:income:{T}:20250630:20250808"


def _ask(tmp_path, make_ref, tr, q):
    deps = en.AskDeps(cfg=en.load_cfg(), ref=make_ref(), transport=tr, base_dir=tmp_path / "a",
                      sources_fn=lambda d: Sources(as_of=d, data_tools=TwoVersionDataTools()))
    return en.ask(q, deps)


def _final(claims):
    return {"content": json.dumps({"as_of": "2026-10-23", "tickers": [T], "answer": "", "claims": claims}, ensure_ascii=False)}


OLD_CLAIM = {"local_id": "c1", "claim_type": "reported_fact", "text": "2025年半年报首次披露的归母净利润22.94亿元", "value": 2294488789.2,
             "unit": "元", "subject": T, "period": "20250630", "evidence": [{"evidence_id": OLD, "field": "n_income_attr_p"}]}


def test_question_about_forecast_or_express_includes_superseded_by_default(tmp_path, make_ref, scripted, make_tool_call):
    tr = scripted([{"tool_calls": [make_tool_call("financials", 1, ticker=T)]}, _final([OLD_CLAIM])])
    res = _ask(tmp_path, make_ref, tr, "浦发银行2025年半年报和快报相比修正了多少？")
    sent = json.dumps(tr.bodies, ensure_ascii=False)
    assert "2294488789" in sent and "superseded_by" in sent               # 旧版随第一次调用返回，每条带 superseded_by
    assert [c["local_id"] for c in res["claims"]] == ["c1"]


def test_include_superseded_on_second_call_reaches_the_evidence_pool(tmp_path, make_ref, scripted, make_tool_call):
    """默认调用的 superseded 摘要不能占住旧版的 evidence_id：之后 include_superseded=true 取回的完整旧版要能核对。"""
    tr = scripted([{"tool_calls": [make_tool_call("financials", 1, ticker=T)]},
                   {"tool_calls": [make_tool_call("financials", 2, ticker=T, include_superseded=True)]}, _final([OLD_CLAIM])])
    res = _ask(tmp_path, make_ref, tr, "浦发银行2025年半年报利润多少？")
    assert [c["local_id"] for c in res["claims"]] == ["c1"] and res["claims"][0]["status"] == "verified"
    first = [m["content"] for m in tr.bodies[1]["messages"] if m["role"] == "tool"]
    assert "2294488789" not in "".join(first)                             # 第一次（默认）仍然不带旧值
