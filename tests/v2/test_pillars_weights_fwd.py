"""前瞻验证骨架（V2-A5-fwd）与 Judge P1.2-A5 建议的修复：冻结哈希、阶段门槛、只追加账本、未知态势报错、小样本区间、/api/forward 窗口外。"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quantmind.v2.pillars import weights as wt
from quantmind.v2.pillars import weights_fwd as fw
from quantmind.v2.pillars.common import LAKE


def test_stage_thresholds():
    assert fw.stage(0) == "none" and fw.stage(51) == "none"
    assert fw.stage(52) == "interim" and fw.stage(103) == "interim" and fw.stage(104) == "verdict"


def test_released_days_are_out_of_primary_and_in_sensitivity(tmp_path):
    (tmp_path / "2026-11-13").mkdir()
    (tmp_path / "2026-11-13/production_status_1.json").write_text('{"released_by": "2026-11-16"}', encoding="utf-8")
    (tmp_path / "2026-11-20").mkdir()
    (tmp_path / "2026-11-20/production_status_1.json").write_text('{"production_status": "FAILED"}', encoding="utf-8")
    rel = fw.released_days(tmp_path)
    assert rel == {pd.Timestamp("2026-11-13"): "2026-11-16"}
    g = list(pd.to_datetime(["2026-11-06", "2026-11-13", "2026-11-20"]))
    primary, sens = fw.split_released(g, rel)
    assert primary == [g[0], g[2]] and sens == g


def test_eligible_dates_only_after_freeze_and_matured():
    g = pd.to_datetime(["2026-10-16", "2026-10-23", "2026-10-30", "2026-11-06"])
    ex = {g[2]: pd.Timestamp("2026-11-27"), g[3]: None, g[0]: pd.Timestamp("2026-11-13")}
    assert fw.eligible_dates(list(g), ex) == [g[2]]


def test_ledger_append_only(tmp_path, monkeypatch):
    monkeypatch.setattr(fw, "out_dir", lambda: tmp_path)
    r1 = pd.DataFrame({"as_of": pd.to_datetime(["2026-10-30"]), "d1": [0.1], "d2": [0.0], "d3": [0.0]})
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
