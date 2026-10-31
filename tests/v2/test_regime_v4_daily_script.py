"""U4 每日接入脚本 scripts/v2/regime_v4_daily.sh 的离线测试.

假运行器（QM_RUN_UNIT）只记录单元名与命令、按 FAKE_FAIL 返回 rc，不起真实单元；产物目录（QM_V2_OUT）、交易日历（QM_V2_TRADE_DAYS）、
生产日志（QM_PROD_LOG_DIR）、"现在"（QM_NOW_BJ）都指向临时目录 / 固定值。覆盖：缺口补齐、已建跳过、单实例、取数失败不建标签且返回非 0、
建标签中途失败即停、盘前时间窗、D 的标签未建、叠加层 rc 3 透传、dry-run 不起单元、运行清单只新建。
"""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
from pathlib import Path

import pandas as pd
import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/v2/regime_v4_daily.sh"
RV = "regime-v4-2026-10-31"

FAKE_RUN_UNIT = r"""#!/bin/bash
name=""
while [ $# -gt 0 ]; do
  case "$1" in
    --mem|--mem-wait-sec|--lock-wait-sec|--timeout-sec|--cwd|--need-mb) shift 2;;
    --no-lock) shift;;
    --) shift; break;;
    *) name=$1; shift;;
  esac
done
echo "$name|$*" >> "$FAKE_DIR/units"
mkdir -p "$QM_UNIT_LOG_DIR"
echo "fake log $name" > "$QM_UNIT_LOG_DIR/$name.log"
rc=0
if [ -n "${FAKE_FAIL:-}" ] && [[ "$name" == *"$FAKE_FAIL"* ]]; then rc=${FAKE_FAIL_RC:-1}; fi
printf 'rc=%s\nreason=fake rc %s\n' "$rc" "$rc" > "$QM_UNIT_LOG_DIR/$name.result"
exit $rc
"""


@pytest.fixture
def env(tmp_path):
    fake = tmp_path / "fake"
    fake.mkdir()
    ru = fake / "run_unit.sh"
    ru.write_text(FAKE_RUN_UNIT, encoding="utf-8")
    ru.chmod(0o755)
    days = pd.bdate_range("2026-10-01", "2026-11-30")
    (tmp_path / "days.txt").write_text("\n".join(str(d.date()) for d in days), encoding="utf-8")
    out = tmp_path / "out"
    rd = out / "regime" / RV
    rd.mkdir(parents=True)
    (rd / "regime_v4_2026-10-27.parquet").write_bytes(b"")
    (rd / "regime_v4_2026-10-28.conflict-20261101T070000.parquet").write_bytes(b"")   # 不能被当成"已建 10-28"
    prod = tmp_path / "prod"
    prod.mkdir()
    (prod / "cron.log").write_text("".join(f"2026-10-31 05:00:00 done {d}\n" for d in ("2026-10-27", "2026-10-28", "2026-10-29", "2026-10-30")),
                                   encoding="utf-8")
    e = {**os.environ, "FAKE_DIR": str(fake), "QM_RUN_UNIT": str(ru), "QM_V2_OUT": str(out), "QM_V2_TRADE_DAYS": str(tmp_path / "days.txt"),
         "QM_PROD_LOG_DIR": str(prod), "QM_LOCK_DIR": str(tmp_path / "locks"), "QM_UNIT_LOG_DIR": str(tmp_path / "unitlogs"),
         "QM_RUN_TS": "20261101T074500", "QM_NOW_BJ": "2026-10-31T04:45:00+08:00"}
    return e, fake, rd


def _run(e, *args, timeout=120):
    p = subprocess.run(["bash", str(SCRIPT), *args], env=e, capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout + p.stderr


def _units(fake):
    f = fake / "units"
    return [line.split("|", 1) for line in f.read_text().splitlines()] if f.exists() else []


def test_close_fills_gap_in_order_after_one_fetch(env):
    e, fake, rd = env
    rc, out = _run(e, "close")
    assert rc == 0, out
    u = _units(fake)
    assert u[0][0] == "regime-v4-fetch-close-20261101T074500"
    assert "--series index_daily repo_daily shibor new_share" in u[0][1] and "--start 2026-10-08 --end 2026-10-31" in u[0][1]
    assert [x[0] for x in u[1:]] == [f"regime-v4-202610{d}-20261101T074500" for d in ("28", "29", "30")]
    assert all("quantmind.v2.regime_v4.build --as-of" in x[1] for x in u[1:])
    man = json.loads((rd / "_runs" / "daily_close_20261101T074500.json").read_text(encoding="utf-8"))
    assert man["rc"] == 0 and [s["step"] for s in man["steps"]] == ["fetch", "build 2026-10-28", "build 2026-10-29", "build 2026-10-30"]
    rc2, _ = _run(e, "close")                                            # 同一时间戳再跑：清单加序号，不覆盖
    assert rc2 == 0 and (rd / "_runs" / "daily_close_20261101T074500-1.json").exists()


def test_close_up_to_date_and_already_built_skip(env):
    e, fake, rd = env
    for d in ("28", "29", "30"):
        (rd / f"regime_v4_2026-10-{d}.parquet").write_bytes(b"")
    rc, out = _run(e, "close")
    assert rc == 0 and "up to date" in out and not _units(fake)
    rc, out = _run(e, "close", "--as-of", "2026-10-29")
    assert rc == 0 and "already built" in out and not _units(fake)


def test_close_day_not_done_is_not_ready(env):
    e, fake, _ = env
    rc, out = _run(e, "close", "--as-of", "2026-11-02")
    assert rc == 3 and "production run not done" in out and not _units(fake)


def test_fetch_failure_builds_nothing_and_returns_nonzero(env):
    e, fake, rd = env
    rc, out = _run({**e, "FAKE_FAIL": "fetch-close", "FAKE_FAIL_RC": "2"}, "close")
    assert rc == 2, out
    assert [x[0] for x in _units(fake)] == ["regime-v4-fetch-close-20261101T074500"]
    man = json.loads((rd / "_runs" / "daily_close_20261101T074500.json").read_text(encoding="utf-8"))
    assert man["rc"] == 2 and len(man["steps"]) == 1
    assert sorted(p.name for p in rd.glob("regime_v4_*.parquet")) == ["regime_v4_2026-10-27.parquet",
                                                                     "regime_v4_2026-10-28.conflict-20261101T070000.parquet"]


def test_build_failure_stops_at_that_day(env):
    e, fake, _ = env
    rc, out = _run({**e, "FAKE_FAIL": "20261029"}, "close")
    assert rc == 1
    assert [x[0] for x in _units(fake)][1:] == ["regime-v4-20261028-20261101T074500", "regime-v4-20261029-20261101T074500"]
    assert "later days not run" in out


def test_single_instance(env, tmp_path):
    e, fake, _ = env
    lock = Path(e["QM_LOCK_DIR"])
    lock.mkdir(parents=True, exist_ok=True)
    with open(lock / "regime_v4_daily.lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rc, out = _run(e, "close")
    assert rc == 75 and "another regime_v4_daily.sh instance" in out and not _units(fake)


def test_dry_run_starts_nothing(env):
    e, fake, rd = env
    rc, out = _run(e, "close", "--dry-run")
    assert rc == 0 and "dry run" in out and "plan: build labels for 2026-10-28" in out
    assert not _units(fake) and not (rd / "_runs").exists()


def test_premarket_time_window_and_labels(env):
    e, fake, rd = env
    for d in ("28", "29", "30"):
        (rd / f"regime_v4_2026-10-{d}.parquet").write_bytes(b"")
    rc, out = _run({**e, "QM_NOW_BJ": "2026-11-02T05:10:00+08:00"}, "premarket")
    assert rc == 3 and "outside" in out and not _units(fake)
    rc, out = _run({**e, "QM_NOW_BJ": "2026-11-02T09:20:00+08:00"}, "premarket")
    assert rc == 3 and not _units(fake)
    rc, out = _run({**e, "QM_NOW_BJ": "2026-11-01T06:30:00+08:00"}, "premarket")    # 周日
    assert rc == 0 and "not a trading day" in out and not _units(fake)
    rc, out = _run({**e, "QM_NOW_BJ": "2026-11-02T06:30:00+08:00"}, "premarket")
    assert rc == 0, out
    u = _units(fake)
    assert [x[0] for x in u] == ["regime-v4-fetch-premarket-20261101T074500", "regime-v4-overlay-20261102-20261101T074500"]
    assert "--series index_global fx_daily" in u[0][1] and "--overlay-for 2026-11-02" in u[1][1]


def test_premarket_needs_labels_for_d_and_passes_overlay_rc3(env):
    e, fake, rd = env
    rc, out = _run({**e, "QM_NOW_BJ": "2026-11-02T06:30:00+08:00"}, "premarket")
    assert rc == 3 and "not built yet" in out and not _units(fake)        # D = 10-30 的标签还没建
    (rd / "regime_v4_2026-10-30.parquet").write_bytes(b"")
    rc, out = _run({**e, "QM_NOW_BJ": "2026-11-02T06:30:00+08:00", "FAKE_FAIL": "overlay", "FAKE_FAIL_RC": "3"}, "premarket")
    assert rc == 3
    rc, out = _run({**e, "QM_NOW_BJ": "2026-11-02T06:30:00+08:00", "FAKE_FAIL": "fetch-premarket", "FAKE_FAIL_RC": "3"}, "premarket")
    assert rc == 3 and "no overlay built" in out
    (rd / "overlay_v4_2026-11-02.parquet").write_bytes(b"")
    rc, out = _run({**e, "QM_NOW_BJ": "2026-11-02T06:30:00+08:00"}, "premarket")
    assert rc == 0 and "already written" in out


def test_usage_errors(env):
    e, _, _ = env
    assert _run(e)[0] == 2
    assert _run(e, "close", "--for", "2026-11-02")[0] == 2
    assert _run(e, "premarket", "--as-of", "2026-11-02")[0] == 2
    assert _run(e, "close", "--as-of", "2026-11-2")[0] == 2
