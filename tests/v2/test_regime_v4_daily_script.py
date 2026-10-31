"""U4 每日接入脚本 scripts/v2/regime_v4_daily.sh 的离线测试.

假运行器（QM_RUN_UNIT）只记录单元名与命令、按 FAKE_FAIL 返回 rc，不起真实单元；产物目录（QM_V2_OUT）、交易日历（QM_V2_TRADE_DAYS）、
生产日志（QM_PROD_LOG_DIR）、"现在"（QM_NOW_BJ）都指向临时目录 / 固定值。覆盖：缺口补齐、已建跳过、单实例（每种模式一把锁）、
取数失败不建标签且返回非 0、建标签中途失败即停、盘前时间窗、D 未建时先拉外盘再返回 3、09:15 之后只补建叠加层、close 补建迟到的叠加层、
叠加层 rc 3 透传、dry-run 不起单元、运行清单只新建并记录 ew_ret_formula。
另有一条用**真的 run_unit.sh**（假 systemd-run 像 systemd 一样用 env -i 起命令、不继承调用者环境）的测试：QM_V2_OUT / QM_V2_MARKET_EXT 必须传进单元。
"""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/v2/regime_v4_daily.sh"
RUN_UNIT = REPO / "scripts/v2/run_unit.sh"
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

# 像 systemd-run --user 一样：命令在干净环境里跑（env -i，只留 PATH / HOME），不继承调用者的环境变量
FAKE_SYSTEMD_RUN_ISOLATED = r"""#!/bin/bash
unit=""; wd="$PWD"
while [ $# -gt 0 ]; do
  case "$1" in
    --unit=*) unit=${1#--unit=}; shift;;
    --working-directory=*) wd=${1#*=}; shift;;
    -*) shift;;
    *) break;;
  esac
done
( exec 7>&- 9>&-; cd "$wd" && exec env -i PATH=/usr/bin:/bin HOME="$HOME" "$@" ) >/dev/null 2>&1 &
echo $! > "$FAKE_DIR/$unit.pid"
exit 0
"""

FAKE_SYSTEMCTL = r"""#!/bin/bash
[ "$1" = --user ] && shift
cmd=$1; shift
u=$1
case "$cmd" in
  is-active)
    if [ -f "$FAKE_DIR/$u.pid" ] && kill -0 "$(cat "$FAKE_DIR/$u.pid")" 2>/dev/null; then echo active; exit 0; fi
    echo inactive; exit 3;;
  show)
    case "$3" in Result) echo success;; MemoryCurrent) echo 104857600;; esac;;
esac
exit 0
"""


def _exe(p: Path, text: str) -> Path:
    p.write_text(text, encoding="utf-8")
    p.chmod(0o755)
    return p


@pytest.fixture
def env(tmp_path):
    fake = tmp_path / "fake"
    fake.mkdir()
    ru = _exe(fake / "run_unit.sh", FAKE_RUN_UNIT)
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


def _touch(rd, *names):
    for n in names:
        (rd / n).write_bytes(b"")


def test_close_fills_gap_in_order_after_one_fetch(env):
    e, fake, rd = env
    rc, out = _run(e, "close")
    assert rc == 0, out
    u = _units(fake)
    assert u[0][0] == "regime-v4-fetch-close-20261101T074500"
    assert "--series index_daily repo_daily shibor new_share" in u[0][1] and "--start 2026-10-08 --end 2026-10-31" in u[0][1]
    assert [x[0] for x in u[1:]] == [f"regime-v4-202610{d}-20261101T074500" for d in ("28", "29", "30")]
    assert all("quantmind.v2.regime_v4.build --as-of" in x[1] for x in u[1:])
    assert all(f"QM_V2_OUT={e['QM_V2_OUT']}" in x[1] for x in u)                # 隔离变量进单元的命令行
    man = json.loads((rd / "_runs" / "daily_close_20261101T074500.json").read_text(encoding="utf-8"))
    assert man["rc"] == 0 and [s["step"] for s in man["steps"]] == ["fetch", "build 2026-10-28", "build 2026-10-29", "build 2026-10-30"]
    assert man["ew_ret_formula"]["current"] == "window_product"
    rc2, _ = _run(e, "close")                                            # 同一时间戳再跑：清单加序号，不覆盖
    assert rc2 == 0 and (rd / "_runs" / "daily_close_20261101T074500-1.json").exists()


def test_close_up_to_date_and_already_built_skip(env):
    e, fake, rd = env
    _touch(rd, *(f"regime_v4_2026-10-{d}.parquet" for d in ("28", "29", "30")))
    rc, out = _run(e, "close")
    assert rc == 0 and "up to date" in out and not _units(fake)
    rc, out = _run(e, "close", "--as-of", "2026-10-29")
    assert rc == 0 and "already built" in out and not _units(fake)


def test_close_day_not_done_is_not_ready(env):
    e, fake, _ = env
    rc, out = _run(e, "close", "--as-of", "2026-11-02")
    assert rc == 3 and "production run not done" in out and not _units(fake)


def test_close_builds_late_overlay_after_cutoff(env):
    """生产 done 晚：D = 10-30 在 11-02 09:15 之后才建好 → close 建完 D 后补建 D' = 11-02 的叠加层（只用 09:15 之前拉到的外盘）；
    D' = 11-03 还没到 09:15 → 留给 premarket；live_start（11-02）之前的决策日不补。"""
    e, fake, rd = env
    _touch(rd, "regime_v4_2026-10-28.parquet", "regime_v4_2026-10-29.parquet")
    prod = Path(e["QM_PROD_LOG_DIR"]) / "cron.log"
    prod.write_text(prod.read_text() + "2026-11-02 23:00:00 done 2026-11-02\n", encoding="utf-8")
    rc, out = _run({**e, "QM_NOW_BJ": "2026-11-03T04:45:00+08:00"}, "close")
    assert rc == 0, out
    names = [x[0] for x in _units(fake)]
    assert names == ["regime-v4-fetch-close-20261101T074500", "regime-v4-20261030-20261101T074500", "regime-v4-20261102-20261101T074500",
                     "regime-v4-overlay-20261102-20261101T074500"]
    assert "--overlay-for 2026-11-02" in _units(fake)[-1][1]
    _touch(rd, "regime_v4_2026-10-30.parquet", "regime_v4_2026-11-02.parquet", "overlay_v4_2026-11-02.parquet")
    (fake / "units").unlink()
    rc, out = _run({**e, "QM_NOW_BJ": "2026-11-03T09:30:00+08:00"}, "close")      # 11-03 已过 09:15：补 11-03 的叠加层
    assert rc == 0 and [x[0] for x in _units(fake)] == ["regime-v4-overlay-20261103-20261101T074500"]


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
    assert "later days" in out


def test_single_instance_per_mode(env):
    e, fake, rd = env
    lock = Path(e["QM_LOCK_DIR"])
    lock.mkdir(parents=True, exist_ok=True)
    _touch(rd, *(f"regime_v4_2026-10-{d}.parquet" for d in ("28", "29", "30")))
    with open(lock / "regime_v4_daily_close.lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rc, out = _run(e, "close")
        assert rc == 75 and "another regime_v4_daily.sh close instance" in out
        rc2, out2 = _run({**e, "QM_NOW_BJ": "2026-11-02T07:30:00+08:00"}, "premarket")   # 另一种模式不受这把锁影响
        assert rc2 == 0, out2
    assert [x[0] for x in _units(fake)] == ["regime-v4-fetch-premarket-20261101T074500", "regime-v4-overlay-20261102-20261101T074500"]


def test_dry_run_starts_nothing(env):
    e, fake, rd = env
    rc, out = _run(e, "close", "--dry-run")
    assert rc == 0 and "dry run" in out and "plan: build labels for 2026-10-28" in out
    assert not _units(fake) and not (rd / "_runs").exists()


def test_premarket_time_window_and_labels(env):
    e, fake, rd = env
    _touch(rd, *(f"regime_v4_2026-10-{d}.parquet" for d in ("28", "29", "30")))
    rc, out = _run({**e, "QM_NOW_BJ": "2026-11-02T05:10:00+08:00"}, "premarket")
    assert rc == 3 and "before" in out and not _units(fake)
    rc, out = _run({**e, "QM_NOW_BJ": "2026-11-01T07:30:00+08:00"}, "premarket")    # 周日
    assert rc == 0 and "not a trading day" in out and not _units(fake)
    rc, out = _run({**e, "QM_NOW_BJ": "2026-11-02T07:30:00+08:00"}, "premarket")
    assert rc == 0, out
    u = _units(fake)
    assert [x[0] for x in u] == ["regime-v4-fetch-premarket-20261101T074500", "regime-v4-overlay-20261102-20261101T074500"]
    assert "--series index_global fx_daily" in u[0][1] and "--overlay-for 2026-11-02" in u[1][1]


def test_premarket_after_cutoff_only_builds_overlay(env):
    e, fake, rd = env
    rc, out = _run({**e, "QM_NOW_BJ": "2026-11-02T09:20:00+08:00"}, "premarket")
    assert rc == 3 and "after the cutoff" in out and not _units(fake)           # D 没建：什么都不做
    _touch(rd, "regime_v4_2026-10-30.parquet")
    rc, out = _run({**e, "QM_NOW_BJ": "2026-11-02T09:20:00+08:00"}, "premarket")
    assert rc == 0 and "no fetch" in out
    assert [x[0] for x in _units(fake)] == ["regime-v4-overlay-20261102-20261101T074500"]   # 09:15 之后不拉取，只建叠加层


def test_premarket_fetches_before_returning_3_when_d_missing(env):
    e, fake, rd = env
    rc, out = _run({**e, "QM_NOW_BJ": "2026-11-02T07:30:00+08:00"}, "premarket")
    assert rc == 3 and "not built yet" in out
    assert [x[0] for x in _units(fake)] == ["regime-v4-fetch-premarket-20261101T074500"]     # 先把外盘拉下来，再返回 3
    man = json.loads((rd / "_runs" / "daily_premarket_20261101T074500.json").read_text(encoding="utf-8"))
    assert man["rc"] == 3 and man["not_ready"] and [s["step"] for s in man["steps"]] == ["fetch"]


def test_premarket_overlay_rc3_and_fetch_failure(env):
    e, fake, rd = env
    _touch(rd, "regime_v4_2026-10-30.parquet")
    now = {"QM_NOW_BJ": "2026-11-02T07:30:00+08:00"}
    rc, out = _run({**e, **now, "FAKE_FAIL": "overlay", "FAKE_FAIL_RC": "3"}, "premarket")
    assert rc == 3
    (fake / "units").unlink()
    rc, out = _run({**e, **now, "FAKE_FAIL": "fetch-premarket", "FAKE_FAIL_RC": "1"}, "premarket")
    assert rc == 1 and "no overlay built" in out and [x[0] for x in _units(fake)] == ["regime-v4-fetch-premarket-20261101T074500"]
    _touch(rd, "overlay_v4_2026-11-02.parquet")
    rc, out = _run({**e, **now}, "premarket")
    assert rc == 0 and "already written" in out


def test_usage_errors(env):
    e, _, _ = env
    assert _run(e)[0] == 2
    assert _run(e, "close", "--for", "2026-11-02")[0] == 2
    assert _run(e, "premarket", "--as-of", "2026-11-02")[0] == 2
    assert _run(e, "close", "--as-of", "2026-11-2")[0] == 2


def test_isolation_vars_reach_real_run_unit_units(env, tmp_path):
    """真的 run_unit.sh + 像 systemd 一样不继承环境的假 systemd-run：单元里必须拿到 QM_V2_OUT / QM_V2_MARKET_EXT（Judge 复验二 R3）。
    对照：没有显式传的 QM_V2_TRADE_DAYS 在单元里确实是空的（证明假 systemd-run 真的隔离了环境）。"""
    e, fake, rd = env
    ext = tmp_path / "ext"
    fakepy = _exe(fake / "py", "#!/bin/bash\n"
                  "if [ \"$1\" = -u ]; then echo \"UNIT_ENV QM_V2_OUT=${QM_V2_OUT:-<unset>} QM_V2_MARKET_EXT=${QM_V2_MARKET_EXT:-<unset>} "
                  "QM_V2_TRADE_DAYS=${QM_V2_TRADE_DAYS:-<unset>}\"; exit 0; fi\n"
                  f"exec {sys.executable} \"$@\"\n")
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal: 8000000 kB\nMemAvailable: 8000000 kB\n", encoding="utf-8")
    e2 = {**e, "QM_RUN_UNIT": str(RUN_UNIT), "QM_PY": str(fakepy), "QM_V2_MARKET_EXT": str(ext),
          "QM_SYSTEMD_RUN": str(_exe(fake / "systemd-run", FAKE_SYSTEMD_RUN_ISOLATED)),
          "QM_SYSTEMCTL": str(_exe(fake / "systemctl", FAKE_SYSTEMCTL)), "QM_HEAVY_LOCK": str(tmp_path / "heavy.lock"),
          "QM_MEMINFO": str(meminfo), "QM_UNIT_POLL_SEC": "0.2", "QM_MEM_POLL_SEC": "0.2"}
    rc, out = _run(e2, "close", "--as-of", "2026-10-28", timeout=180)
    assert rc == 0, out
    logs = Path(e["QM_UNIT_LOG_DIR"])
    for u in ("regime-v4-fetch-close-20261101T074500", "regime-v4-20261028-20261101T074500"):
        txt = (logs / f"{u}.log").read_text(encoding="utf-8")
        assert f"QM_V2_OUT={e['QM_V2_OUT']}" in txt and f"QM_V2_MARKET_EXT={ext}" in txt, txt
        assert "QM_V2_TRADE_DAYS=<unset>" in txt, txt
