"""V2 U10：DataTools 按 lake_pit 生效日取 as_of 可见版本（pit_versions，默认关闭）.

1. 默认关闭时与改动前的代码（ab81865 的 tools_data.py）逐字节相同——T-054 各臂的证据不变；
2. 生产（as_of 晚于全部生效日）打开 pit_versions 时输出也逐字节不变；
3. 历史 as_of 的时点注入：更正生效之前给首发版、不写出未来的数或日期；首发版为空的字段置空；同日重复不算更正；全部版本都在之后的记录不给数。
"""
from __future__ import annotations

import json
import subprocess
import sys
import types
from pathlib import Path

import pandas as pd
import pytest

from quantmind.line_a.harness.tools_data import FIN_FIELDS, DataTools

ROOT = Path(__file__).resolve().parents[2]
LAKE = Path("/home/lenovo/projects/quantmind/data/lake")
real = pytest.mark.skipif(not (LAKE.parent / "lake_pit" / "income.parquet").exists(), reason="没有真实数据湖 / lake_pit")
T = "600000.SH"


def dump(x) -> bytes:
    return json.dumps(x, ensure_ascii=False, sort_keys=False, default=str).encode("utf-8")


def old_tools_data():
    """改动前的 tools_data.py（U10 之前的最后一个版本 ab81865）。"""
    try:
        src = subprocess.run(["git", "show", "ab81865:quantmind/line_a/harness/tools_data.py"], cwd=ROOT, capture_output=True,
                             text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("取不到 ab81865 的 tools_data.py（不在 git 仓库里）")
    name = "tools_data_ab81865"
    if name not in sys.modules:
        m = types.ModuleType(name)
        sys.modules[name] = m                       # @dataclass 要在 sys.modules 里找到所在模块
        exec(compile(src, f"{name}.py", "exec"), m.__dict__)
    return sys.modules[name]


# ---------------------------------------------------------------------------- 合成数据湖
def lake_with(tmp_path: Path, income_lake: dict, income_pit: list[dict], cash_lake: dict | None = None, cash_pit: list[dict] | None = None):
    lake, pit = tmp_path / "lake", tmp_path / "lake_pit"
    lake.mkdir()
    pit.mkdir()
    base = {"ts_code": T, "end_date": "20260331", "ann_date": "20260428"}
    for table, fields in FIN_FIELDS.items():
        row = {**base, **dict.fromkeys(fields, 1.0)}
        if table == "income":
            row.update(income_lake)
        if table == "cashflow" and cash_lake:
            row.update(cash_lake)
        pd.DataFrame([row]).to_parquet(lake / f"{table}.parquet")
    for table, rows in (("income", income_pit), ("cashflow", cash_pit or [])):
        if rows:
            fields = FIN_FIELDS[table]
            pd.DataFrame([{**base, **dict.fromkeys(fields, 1.0), "report_type": "1", **r} for r in rows]).to_parquet(pit / f"{table}.parquet")
    return lake


def inc_vals(np_):
    return {"n_income_attr_p": np_}


def test_historical_as_of_gets_the_version_effective_then(tmp_path):
    # 000928.SZ 2026Q1 的形态：首发 199100742.14（f_ann 0428），更正 184563912.14（f_ann 0509），数据湖挂在 ann 0428 下的是更正版
    lake = lake_with(tmp_path, inc_vals(184563912.14),
                     [{"f_ann_date": "20260428", "update_flag": "1", "_row": 1, **inc_vals(199100742.14)},
                      {"f_ann_date": "20260509", "update_flag": "1", "_row": 2, **inc_vals(184563912.14)}])
    before = DataTools(lake=lake, as_of="20260506", pit_versions=True).financial_snapshot(T)
    r = before["tables"]["income"][0]
    assert r["n_income_attr_p"] == 199100742.14 and r["_version"] == {
        "ann_date": "20260428", "effective_from": "20260428", "source": "lake_pit", "supersedes": [], "pit_corrected": True}
    assert "20260509" not in dump(before).decode() and "184563912" not in dump(before).decode()
    off = DataTools(lake=lake, as_of="20260506").financial_snapshot(T)
    assert off["tables"]["income"][0]["n_income_attr_p"] == 184563912.14              # 默认关闭：原行为（前视）不变
    # 更正生效之后：打开与关闭逐字节相同
    assert dump(DataTools(lake=lake, as_of="20260511", pit_versions=True).financial_snapshot(T)) == dump(
        DataTools(lake=lake, as_of="20260511").financial_snapshot(T))


def test_empty_field_in_effective_version_is_not_filled_and_same_day_rows_are_one_version(tmp_path):
    cf = {"n_cashflow_act": 13312216.53, "free_cashflow": 225529633.36}
    lake = lake_with(tmp_path, inc_vals(5.0),
                     # 同日 update_flag 0 / 1 两行只差 n_income（派生字段式的差异），数据湖等于其中 update_flag 0 那行
                     [{"f_ann_date": "20260428", "update_flag": "1", "_row": 1, **inc_vals(5.0), "n_income": 2.0},
                      {"f_ann_date": "20260428", "update_flag": "0", "_row": 2, **inc_vals(5.0), "n_income": 1.0},
                      {"f_ann_date": "20261001", "update_flag": "1", "_row": 3, **inc_vals(5.0), "n_income": 1.0}],
                     cash_lake=cf,
                     cash_pit=[{"f_ann_date": "20260428", "update_flag": "0", "_row": 1, "n_cashflow_act": 13312216.53, "free_cashflow": None},
                               {"f_ann_date": "20260806", "update_flag": "1", "_row": 2, "n_cashflow_act": -95436391.72,
                                "free_cashflow": 222768370.04}])
    out = DataTools(lake=lake, as_of="20260430", pit_versions=True).financial_snapshot(T)
    inc = out["tables"]["income"][0]
    assert "_version" not in inc and inc["n_income"] == 1.0                           # 同日重复：数据湖等于其中一行，不算更正
    c = out["tables"]["cashflow"][0]
    assert c["free_cashflow"] is None and c["n_cashflow_act"] == 13312216.53 and c["_version"]["pit_corrected"] is True
    assert "225529633" not in dump(out).decode() and "20260806" not in dump(out).decode()


def test_record_with_only_later_versions_is_withheld(tmp_path):
    lake = lake_with(tmp_path, inc_vals(7.0), [{"f_ann_date": "20260901", "update_flag": "1", "_row": 1, **inc_vals(7.0)}])
    out = DataTools(lake=lake, as_of="20260501", pit_versions=True).financial_snapshot(T)
    assert out["tables"]["income"] == []
    assert out["withheld"] == [{"id": f"tushare:income:{T}:20260331:20260428", "end_date": "20260331", "ann_date": "20260428",
                                "reason": out["withheld"][0]["reason"]}]
    assert "20260901" not in dump(out).decode()
    from quantmind.v2.assistant.guards import pit_violations
    assert pit_violations(out, "2026-05-01") == []


def test_version_shape_matches_the_assistant_layer(tmp_path):
    """打开开关后被换版的记录，_version 与助手层（assistant.versions.as_of_view）逐键相同（Judge P6.1-U10 §4 建议 2）。"""
    from quantmind.v2.assistant.versions import Versions, as_of_view
    # 三版：0428 首发、0505 更正、0601 再更正；as_of 0510 → 当时生效 0505 版，supersedes 0428 版；数据湖是 0601 版（前视）
    lake = lake_with(tmp_path, inc_vals(3.0),
                     [{"f_ann_date": "20260428", "update_flag": "1", "_row": 1, **inc_vals(1.0)},
                      {"f_ann_date": "20260505", "update_flag": "1", "_row": 2, **inc_vals(2.0)},
                      {"f_ann_date": "20260601", "update_flag": "1", "_row": 3, **inc_vals(3.0)}])
    dt = DataTools(lake=lake, as_of="20260510", pit_versions=True).financial_snapshot(T)["tables"]["income"][0]
    raw = DataTools(lake=lake, as_of="20260510").financial_snapshot(T)["tables"]["income"][0]
    vs = Versions(lake=lake, lake_pit=lake.parent / "lake_pit", frozen_fina=tmp_path / "none.parquet")
    av = as_of_view(raw, "income", T, "2026-05-10", vs)
    assert dt["_version"] == av["_version"] == {"ann_date": "20260428", "effective_from": "20260505", "source": "lake_pit",
                                                "supersedes": [f"tushare:income:{T}:20260331:20260428@20260428"], "pit_corrected": True}
    assert dt["n_income_attr_p"] == av["n_income_attr_p"] == 2.0


def test_line_a_does_not_import_the_assistant_module():
    """Line A harness 不反向依赖 V2 助手：版本认定从中立模块 quantmind.v2.pit_versions 取（Judge P6.1-U10 §4 建议 1）。"""
    src = (ROOT / "quantmind/line_a/harness/tools_data.py").read_text(encoding="utf-8")
    assert "quantmind.v2.assistant" not in src and "from quantmind.v2.pit_versions import" in src
    from quantmind.v2 import pit_versions as pv
    from quantmind.v2.assistant import versions as av
    assert av.Versions is pv.Versions and av.pit_versions is pv.pit_versions and av.tol_of is pv.tol_of   # 助手层用的是同一份实现


def test_display_amounts_follow_the_corrected_value(tmp_path):
    lake = lake_with(tmp_path, inc_vals(184563912.14),
                     [{"f_ann_date": "20260428", "update_flag": "1", "_row": 1, **inc_vals(199100742.14)},
                      {"f_ann_date": "20260509", "update_flag": "1", "_row": 2, **inc_vals(184563912.14)}])
    r = DataTools(lake=lake, as_of="20260506", pit_versions=True, display_amounts=True).financial_snapshot(T)["tables"]["income"][0]
    assert r["_display"]["n_income_attr_p"] == "1.99亿元"


# ---------------------------------------------------------------------------- 真实数据
CASES = ["000928.SZ", "000637.SZ", "688981.SH", "002245.SZ", "688669.SH", "603398.SH", "600519.SH"]


@real
@pytest.mark.parametrize("ticker", CASES)
def test_default_off_is_byte_identical_to_previous_code(ticker):
    """默认关闭：与 ab81865 的 DataTools 逐字节相同（历史与当前 as_of、带不带 _display）。T-054 各臂重跑的证据因此不变。"""
    old = old_tools_data()
    for as_of in ("20230425", "20250830", "20260506", "20261030"):
        for disp in (False, True):
            a = old.DataTools(lake=LAKE, as_of=as_of, display_amounts=disp).financial_snapshot(ticker, periods=8)
            b = DataTools(lake=LAKE, as_of=as_of, display_amounts=disp).financial_snapshot(ticker, periods=8)
            assert dump(a) == dump(b), (ticker, as_of, disp)


@real
@pytest.mark.parametrize("ticker", CASES)
def test_production_as_of_is_byte_identical_with_pit_versions_on(ticker):
    """生产：as_of = 当日（晚于 lake_pit 全部生效日）时打开 pit_versions 输出逐字节不变。"""
    for as_of in ("20261030", pd.Timestamp.now(tz="Asia/Shanghai").strftime("%Y%m%d")):
        for disp in (False, True):
            a = DataTools(lake=LAKE, as_of=as_of, display_amounts=disp).financial_snapshot(ticker, periods=8)
            b = DataTools(lake=LAKE, as_of=as_of, display_amounts=disp, pit_versions=True).financial_snapshot(ticker, periods=8)
            assert dump(a) == dump(b), (ticker, as_of, disp)


@real
def test_real_data_historical_as_of_injection():
    out = DataTools(lake=LAKE, as_of="20260506", pit_versions=True).financial_snapshot("000928.SZ", periods=2)
    r = next(x for x in out["tables"]["income"] if x["evidence_id"].endswith(":20260331:20260428"))
    assert r["n_income_attr_p"] == 199100742.14 and r["_version"]["effective_from"] == "20260428"
    assert "184563912" not in dump(out).decode() and "20260509" not in dump(out).decode()
    out2 = DataTools(lake=LAKE, as_of="20250830", pit_versions=True).financial_snapshot("000637.SZ", periods=1)
    c = next(x for x in out2["tables"]["cashflow"] if x["evidence_id"].endswith(":20250630:20250830"))
    assert c["free_cashflow"] is None
    raw = DataTools(lake=LAKE, as_of="20250830").financial_snapshot("000637.SZ", periods=1)
    assert next(x for x in raw["tables"]["cashflow"] if x["evidence_id"].endswith(":20250630:20250830"))["free_cashflow"] is not None
