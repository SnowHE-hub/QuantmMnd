"""前瞻验证骨架（V2-A5-fwd）与 Judge P1.2-A5 建议的修复：冻结哈希、阶段门槛、只追加账本、未知态势报错、小样本区间、/api/forward 窗口外。"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from quantmind.v2.pillars import weights as wt
from quantmind.v2.pillars import weights_fwd as fw
from quantmind.v2.pillars.common import LAKE


def test_stage_thresholds():
    assert fw.stage(0) == "none" and fw.stage(51) == "none"
    assert fw.stage(52) == "interim" and fw.stage(103) == "interim" and fw.stage(104) == "verdict"


def _feat(d, day, tag, built="2026-11-07T03:00:00+1100", **extra):
    (d / f"{day}.parquet").write_bytes(b"x")
    inputs = {a: {"path": f"/lake/events/{a}_{tag}.parquet"} for a in ("stk_limit", "moneyflow", "share_float")}
    inputs |= {"fina_audit": {"path": "/lake/events/fina_audit_20261020.parquet"}, "daily_basic": {"path": "/lake/daily_basic.parquet"}, **extra}
    (d / f"{day}.manifest.json").write_text(json.dumps({"as_of": day, "built_at": built, "inputs": inputs}), encoding="utf-8")


def test_late_built_days_use_the_snapshot_date_not_production_status(tmp_path):
    _feat(tmp_path, "2026-10-23", "20261009")                                   # 回填：窗口之前，不算
    _feat(tmp_path, "2026-10-28", "20261030", built="2026-10-31T11:28:21+1100")  # V2 自身迟到，生产正常
    _feat(tmp_path, "2026-10-30", "20261030")                                   # 当晚：fina_audit 的旧日期不算
    _feat(tmp_path, "2026-11-04", "20261105")                                   # 事后补算
    late = fw.late_built_days(tmp_path)
    assert sorted(late) == [pd.Timestamp("2026-10-28"), pd.Timestamp("2026-11-04")]
    assert late[pd.Timestamp("2026-10-28")] == {"snapshots": ["20261030"], "built_at": "2026-10-31T11:28:21+1100"}


def test_late_built_mixed_or_older_snapshots_are_late(tmp_path):
    _feat(tmp_path, "2026-11-05", "20261105", top_inst={"path": "/lake/events/top_inst_20261104.parquet"})
    _feat(tmp_path, "2026-11-06", "20261105")
    assert sorted(fw.late_built_days(tmp_path)) == [pd.Timestamp("2026-11-05"), pd.Timestamp("2026-11-06")]


def test_late_built_without_evidence_is_late(tmp_path):
    """读不出快照、没有清单：不能进主分析。conflict 文件不是日子。"""
    (tmp_path / "2026-11-05.parquet").write_bytes(b"x")
    (tmp_path / "2026-11-06.parquet").write_bytes(b"x")
    (tmp_path / "2026-11-06.manifest.json").write_text('{"inputs": {"stk_limit": {"path": "/x/stk_limit.parquet"}}}', encoding="utf-8")
    (tmp_path / "2026-11-04.conflict-20261107T000000.parquet").write_bytes(b"x")
    assert sorted(fw.late_built_days(tmp_path)) == [pd.Timestamp("2026-11-05"), pd.Timestamp("2026-11-06")]


def test_late_built_needs_no_run_manifest(tmp_path):
    """Judge A2：运行清单没写（D+1 被杀）时判据照样成立：它只读特征清单。"""
    _feat(tmp_path, "2026-11-09", "20261110")
    assert pd.Timestamp("2026-11-09") in fw.late_built_days(tmp_path)


def test_split_late_built_primary_excludes_sensitivity_keeps():
    g = list(pd.to_datetime(["2026-11-06", "2026-11-13", "2026-11-20"]))
    primary, sens = fw.split_late_built(g, {g[1]: {}})
    assert primary == [g[0], g[2]] and sens == g


def test_compute_new_rows_takes_the_flag_day_by_day(tmp_path):
    _feat(tmp_path, "2026-11-11", "20261111")
    _feat(tmp_path, "2026-11-18", "20261119")
    days = list(pd.to_datetime(["2026-11-11", "2026-11-18"]))
    rows = fw.compute_new_rows(days, lambda d: {"d1": 0.1, "d2": 0.2, "d3": 0.3}, tmp_path)
    assert rows["late_built"].tolist() == [False, True] and rows["as_of"].tolist() == days and rows["d3"].tolist() == [0.3, 0.3]
    assert pd.api.types.is_bool_dtype(rows["late_built"])


def test_compute_new_rows_refuses_a_missing_manifest(tmp_path):
    (tmp_path / "2026-11-11.parquet").write_bytes(b"x")                         # 总览里算晚建，写 ledger 时要报错
    seen = []
    with pytest.raises(FileNotFoundError, match="2026-11-11"):
        fw.compute_new_rows([pd.Timestamp("2026-11-11")], seen.append, tmp_path)
    assert not seen and pd.Timestamp("2026-11-11") in fw.late_built_days(tmp_path)


def test_compute_new_rows_is_still_not_implemented_without_stats(tmp_path):
    _feat(tmp_path, "2026-11-11", "20261111")
    with pytest.raises(NotImplementedError):
        fw.compute_new_rows([pd.Timestamp("2026-11-11")], features=tmp_path)
    with pytest.raises(NotImplementedError):
        fw.compute_new_rows()


@pytest.mark.parametrize("bad", [{}, {"late_built": [None]}, {"late_built": [1]}, {"late_built": ["False"]}, {"late_built": [0.0]},
                                 {"late_built": pd.array([None], dtype="boolean")}])
def test_append_refuses_rows_without_the_late_built_column(tmp_path, monkeypatch, bad):
    monkeypatch.setattr(fw, "out_dir", lambda: tmp_path)
    r = pd.DataFrame({"as_of": [pd.Timestamp("2026-11-11")], "d1": [0.0], "d2": [0.0], "d3": [0.0], **bad})
    with pytest.raises(ValueError, match="late_built"):
        fw.append(r, {"scores/2026-11-11": "a"})
    assert not list(tmp_path.glob("ledger_*"))


def test_append_keeps_late_days_in_the_ledger(tmp_path, monkeypatch):
    monkeypatch.setattr(fw, "out_dir", lambda: tmp_path)
    r = pd.DataFrame({"as_of": pd.to_datetime(["2026-10-28", "2026-11-11"]), "d1": 0.0, "d2": 0.0, "d3": 0.0, "late_built": [True, False]})
    fw.append(r, {"scores/2026-10-28": "a"})
    assert fw.latest_ledger()["late_built"].tolist() == [True, False]


def test_eligible_dates_only_after_freeze_and_matured():
    g = pd.to_datetime(["2026-10-16", "2026-10-23", "2026-10-30", "2026-11-06"])
    ex = {g[2]: pd.Timestamp("2026-11-27"), g[3]: None, g[0]: pd.Timestamp("2026-11-13")}
    assert fw.eligible_dates(list(g), ex) == [g[2]]


def test_ledger_append_only(tmp_path, monkeypatch):
    monkeypatch.setattr(fw, "out_dir", lambda: tmp_path)
    r1 = pd.DataFrame({"as_of": pd.to_datetime(["2026-10-30"]), "d1": [0.1], "d2": [0.0], "d3": [0.0], "late_built": [False]})
    fw.append(r1, {"scores/2026-10-30": "a"})
    with pytest.raises(RuntimeError):
        fw.append(r1, {"scores/2026-10-30": "a"})                       # 已记录的日期不再写
    r2 = r1.assign(as_of=pd.to_datetime(["2026-11-06"]))
    with pytest.raises(RuntimeError):
        fw.append(r2, {"scores/2026-10-30": "CHANGED", "scores/2026-11-06": "b"})   # 已有日期的输入变了 → 停
    import time
    time.sleep(1.1)
    fw.append(r2, {"scores/2026-11-06": "b"})
    led = fw.latest_ledger()
    assert list(led["as_of"]) == list(pd.to_datetime(["2026-10-30", "2026-11-06"]))
    assert len(list(tmp_path.glob("ledger_*.parquet"))) == 2                    # 旧文件不动


def test_frozen_hash_checked():
    p = fw.frozen_dir() / "weights.json"
    if not p.exists():
        pytest.skip("no frozen weights")
    w = fw.load_frozen_weights()
    assert set(w) >= set(wt.STATES) | {"global"}


def test_unknown_state_raises():
    p = pd.DataFrame({"as_of": pd.Timestamp("2024-01-05"), "ticker": ["a", "b", "c"], "y": [0.1, 0.0, -0.1],
                      **{c: [1.0, 2.0, 3.0] for c in wt.SCORE_COLS}})
    w = {s: {"weights": [0.25] * 4} for s in wt.STATES} | {"global": {"weights": [0.25] * 4}}
    with pytest.raises(KeyError):
        wt.eval_daily(p, pd.Series({pd.Timestamp("2024-01-05"): "mystery"}), w, 0.2)


def test_small_sample_cells_point_estimate_only():
    ic = pd.DataFrame(np.random.default_rng(0).normal(0, 0.05, size=(30, 4)), columns=wt.SCORE_COLS,
                      index=pd.date_range("2021-01-01", periods=30, freq="W-FRI"))
    st = pd.Series(["offense"] * 5 + ["range_rotation"] * 25, index=ic.index)
    rows = {(r["state"], r["pillar"]): r for r in wt.state_pillar_ic(ic, st, 8, 499, 0, ci_min_dates=20)}
    assert rows[("offense", "fundamental")]["ci95"] is None and rows[("offense", "fundamental")]["mean_ic"] is not None
    assert rows[("range_rotation", "fundamental")]["ci95"] is not None
    old = {(r["state"], r["pillar"]): r for r in wt.state_pillar_ic(ic, st, 8, 499, 0)}       # v1 行为：都给区间
    assert old[("offense", "fundamental")]["ci95"] is not None


def test_loaded_code_hash_matches_git_blob():
    import subprocess

    from quantmind.v2.pillars.common import REPO
    h = subprocess.run(["git", "-C", str(REPO), "hash-object", "quantmind/v2/pillars/weights.py"], capture_output=True, text=True).stdout.strip()
    assert wt.LOADED_CODE["weights.py"] == h


@pytest.mark.skipif(not (LAKE / "daily_basic.parquet").exists(), reason="no data lake")
def test_api_forward_out_of_window():
    """/api/forward 对行情窗口之前的信号日返回 out_of_window（原来把窗口第一天当入场日并标 filled）；窗口内不变。"""
    from quantmind.line_a.api_analytics import forward, market
    first = market()["dates"][0]
    r = forward(["000001.SZ", "600519.SH"], "2024-06-12", horizons=(20,), pool=["000001.SZ", "600519.SH"])
    assert r["meta"]["status"] == "out_of_window" and r["meta"]["entry_date"] is None
    assert all(x["status"] == "out_of_window" and x["ret_20"] is None for x in r["rows"])
    ok = forward(["000001.SZ"], "2026-08-04", horizons=(20,), pool=["000001.SZ"])
    assert ok["meta"]["entry_date"] > "2026-08-04" and ok["rows"][0]["status"] in ("filled", "suspended_at_entry", "limit_up_at_open")
    assert pd.Timestamp(ok["meta"]["first_bar"]) == first
