"""D3a 每日增量软步骤（离线，临时目录）：生产日运行未完成时不执行、同日重复运行幂等、失败不影响其他步骤的记录。"""
from __future__ import annotations

import json

import pandas as pd
import pytest

from quantmind.v2.pillars import daily as dl


def _log(tmp_path, status=None, cron=None):
    d = tmp_path / "logs"
    d.mkdir(exist_ok=True)
    if status:
        (d / "20261026").mkdir(exist_ok=True)
        (d / "20261026" / "status").write_text(status, encoding="utf-8")
    if cron:
        (d / "cron.log").write_text(cron, encoding="utf-8")
    return d


def test_production_done_markers(tmp_path):
    assert not dl.production_done("2026-10-26", _log(tmp_path))
    assert not dl.production_done("2026-10-26", _log(tmp_path, cron="2026-10-27 00:30:04 END=2026-10-26 LAST=2026-10-23 open=1\n"))
    assert not dl.production_done("2026-10-26", _log(tmp_path, status="STEP 3 running\n"))
    assert dl.production_done("2026-10-26", _log(tmp_path, cron="2026-10-27 03:44:55 done 2026-10-26\n"))
    d2 = tmp_path / "b"
    d2.mkdir()
    assert dl.production_done("2026-10-26", _log(d2, status="x\nALL DONE 2026-10-27 03:40\n"))


def test_wait_for_production_polls_then_gives_up(tmp_path):
    d = _log(tmp_path)
    calls = []

    def fake_sleep(s):
        calls.append(s)
        if len(calls) == 2:
            (d / "cron.log").write_text("x done 2026-10-26\n", encoding="utf-8")
    assert dl.wait_for_production("2026-10-26", 10, d, poll=0.01, sleep=fake_sleep) and len(calls) == 2
    assert not dl.wait_for_production("2026-10-27", 0, d, sleep=fake_sleep)


def test_main_does_nothing_when_production_not_done(tmp_path, monkeypatch):
    monkeypatch.setattr(dl, "run_day", lambda d: pytest.fail("must not run"))
    rc = dl.main(["--as-of", "2026-10-23", "--log-dir", str(_log(tmp_path))])
    assert rc == 3


def test_backfill_range_stops_at_first_unfinished_day(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(dl, "run_day", lambda d: seen.append(d) or {"as_of": str(d.date()), "rc": 0, "steps": {}})
    log = _log(tmp_path, cron="a done 2026-10-21\nb done 2026-10-22\n")
    rc = dl.main(["--from", "2026-10-21", "--to", "2026-10-23", "--log-dir", str(log)])
    assert [str(d.date()) for d in seen] == ["2026-10-21", "2026-10-22"] and rc == 3        # 10-23 未完成：停下，不跳过


def test_write_or_compare_idempotent_and_conflict(tmp_path):
    p = tmp_path / "x.parquet"
    df = pd.DataFrame({"a": [1.0, 2.0], "b": ["u", None]}, index=pd.Index(["s1", "s2"], name="ticker"))
    assert dl.write_or_compare(p, df) == "written"
    assert dl.write_or_compare(p, df.copy()) == "identical"
    with pytest.raises(RuntimeError):
        dl.write_or_compare(p, df.assign(a=[1.0, 2.5]))
    assert len(list(tmp_path.glob("x.conflict-*.parquet"))) == 1
    pd.testing.assert_frame_equal(pd.read_parquet(p), dl.roundtrip(df))           # 原文件没被覆盖


def test_run_day_failure_isolated(tmp_path):
    def ok(d):
        return {"n": 1}

    def boom(d):
        raise ValueError("lake not updated")
    r = dl.run_day("2026-10-26", steps=(("ann", ok), ("features", boom), ("scores", ok), ("regime", ok)), out_root=tmp_path)
    assert r["rc"] == 1
    assert r["steps"]["ann"]["rc"] == 0 and r["steps"]["regime"]["rc"] == 0
    assert r["steps"]["features"]["rc"] == 1 and "lake not updated" in r["steps"]["features"]["error"]
    assert r["steps"]["scores"]["rc"] is None and "features failed" in r["steps"]["scores"]["skipped"]
    m = list((tmp_path / "2026-10-26").glob("manifest_*.json"))
    assert len(m) == 1 and json.loads(m[0].read_text(encoding="utf-8"))["rc"] == 1
    r2 = dl.run_day("2026-10-26", steps=(("ann", ok),), out_root=tmp_path)
    assert r2["rc"] == 0


def test_non_trading_day_is_noop():
    assert dl.main(["--as-of", "2026-10-25"]) == 0                                     # 周日
