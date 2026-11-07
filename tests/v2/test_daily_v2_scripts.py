"""D3 返工：每日流程入口脚本（scripts/v2/run_unit.sh、daily_v2.sh、premarket_ann.sh）的离线测试.

- run_unit.sh：假的 systemctl / systemd-run（放进临时目录，经 QM_SYSTEMCTL / QM_SYSTEMD_RUN 注入）模拟单元正常结束、rc 透传、
  OOM（Result=oom-kill、不写 rc）、起不来（连不上总线）、超时、内存不够排队 / 等不到、全局锁被占、结束但没写 rc；
- daily_v2.sh：临时产物目录（QM_V2_OUT）、假交易日历（QM_V2_TRADE_DAYS）、假生产日志（QM_PROD_LOG_DIR）、假运行器（QM_RUN_UNIT），
  检查缺口补齐、每天单独一个单元、生产 FAILED 日显式报告并写进运行清单、--allow-failed-days、单实例锁、遇 OOM 停下；
- daily.write_or_compare 的冲突报错列出有差异的列。
不起真实单元、不读写真实数据目录。
"""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
import threading
import time
from pathlib import Path

import pandas as pd
import pytest

REPO = Path(__file__).resolve().parents[2]
RUN_UNIT = REPO / "scripts/v2/run_unit.sh"
DAILY = REPO / "scripts/v2/daily_v2.sh"
PREMARKET = REPO / "scripts/v2/premarket_ann.sh"

FAKE_SYSTEMD_RUN = r"""#!/bin/bash
unit=""; wd="$PWD"
while [ $# -gt 0 ]; do
  case "$1" in
    --unit=*) unit=${1#--unit=}; shift;;
    --working-directory=*) wd=${1#*=}; shift;;
    -*) echo "$1" >> "$FAKE_DIR/props"; shift;;
    *) break;;
  esac
done
echo "$unit" >> "$FAKE_DIR/started"
case "${FAKE_MODE:-ok}" in
  nobus) echo "Failed to connect to bus: No medium found" >&2; exit 1;;
  oom)  ( exec 7>&- 9>&-; sleep 1 ) >/dev/null 2>&1 & echo $! > "$FAKE_DIR/$unit.pid"; echo oom-kill > "$FAKE_DIR/$unit.result";;
  norc) ( exec 7>&- 9>&-; sleep 1 ) >/dev/null 2>&1 & echo $! > "$FAKE_DIR/$unit.pid"; echo signal > "$FAKE_DIR/$unit.result";;
  hang) ( exec 7>&- 9>&-; sleep 60 ) >/dev/null 2>&1 & echo $! > "$FAKE_DIR/$unit.pid";;
  *)    ( exec 7>&- 9>&-; cd "$wd" && "$@" ) >/dev/null 2>&1 & echo $! > "$FAKE_DIR/$unit.pid";;
esac
exit 0
"""

FAKE_SYSTEMCTL = r"""#!/bin/bash
[ "$1" = --user ] && shift
cmd=$1; shift
echo "$cmd $*" >> "$FAKE_DIR/calls"
u=$1
case "$cmd" in
  is-active)
    if [ -f "$FAKE_DIR/$u.pid" ] && kill -0 "$(cat "$FAKE_DIR/$u.pid")" 2>/dev/null; then echo active; exit 0; fi
    [ -f "$FAKE_DIR/$u.result" ] && { echo failed; exit 3; }
    echo inactive; exit 3;;
  show)
    case "$3" in
      Result) cat "$FAKE_DIR/$u.result" 2>/dev/null || echo success;;
      MemoryCurrent) echo 1073741824;;
    esac;;
  reset-failed) rm -f "$FAKE_DIR/$u.result";;
  stop) kill "$(cat "$FAKE_DIR/$u.pid")" 2>/dev/null; echo "stopped $u" >> "$FAKE_DIR/stopped";;
esac
exit 0
"""


def _exe(p: Path, text: str) -> Path:
    p.write_text(text, encoding="utf-8")
    p.chmod(0o755)
    return p


def _meminfo(p: Path, avail_mb: int) -> Path:
    p.write_text(f"MemTotal: 6000000 kB\nMemFree: 100 kB\nMemAvailable: {avail_mb * 1024} kB\n", encoding="utf-8")
    return p


@pytest.fixture
def fake(tmp_path):
    d = tmp_path / "fake"
    d.mkdir()
    env = {**os.environ, "FAKE_DIR": str(d),
           "QM_SYSTEMD_RUN": str(_exe(d / "systemd-run", FAKE_SYSTEMD_RUN)),
           "QM_SYSTEMCTL": str(_exe(d / "systemctl", FAKE_SYSTEMCTL)),
           "QM_UNIT_LOG_DIR": str(tmp_path / "unitlogs"), "QM_HEAVY_LOCK": str(tmp_path / "locks" / "heavy.lock"),
           "QM_MEMINFO": str(_meminfo(tmp_path / "meminfo", 8000)), "QM_UNIT_POLL_SEC": "0.2", "QM_MEM_POLL_SEC": "0.3"}
    env.pop("XDG_RUNTIME_DIR", None)
    env.pop("DBUS_SESSION_BUS_ADDRESS", None)
    return d, env


def _run(args, env, timeout=60):
    t0 = time.time()
    p = subprocess.run(["bash", *map(str, args)], env=env, capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout + p.stderr, time.time() - t0


def _result(env, name) -> dict:
    txt = (Path(env["QM_UNIT_LOG_DIR"]) / f"{name}.result").read_text(encoding="utf-8")
    return dict(line.split("=", 1) for line in txt.splitlines() if "=" in line)


# ------------------------------------------------------------------ run_unit.sh
def test_run_unit_ok_passes_rc_mem_cap_and_reset_failed(fake, tmp_path):
    d, env = fake
    rc, out, _ = _run([RUN_UNIT, "t-ok", "--", "bash", "-c", "sleep 0.6; echo hello; exit 0"], env)
    assert rc == 0, out
    logs = Path(env["QM_UNIT_LOG_DIR"])
    assert (logs / "t-ok.log").read_text().strip() == "hello"
    assert (logs / "t-ok.rc").read_text().strip() == "0"
    props = (d / "props").read_text()
    assert "--property=MemoryMax=4G" in props and "--property=MemorySwapMax=0" in props   # 缺省 4G
    calls = (d / "calls").read_text().splitlines()
    assert calls[0] == "reset-failed qm-t-ok"                                              # 起单元前先 reset-failed
    r = _result(env, "t-ok")
    assert r["rc"] == "0" and r["peak_sampled_mb"] == "1024"

    rc, out, _ = _run([RUN_UNIT, "--mem", "1200M", "t-rc3", "--", "bash", "-c", "exit 3"], env)
    assert rc == 3, out                                                                    # 命令的 rc 原样透传
    assert "--property=MemoryMax=1200M" in (d / "props").read_text()


def test_run_unit_oom_returns_137_and_says_oom(fake):
    _, env = fake
    rc, out, dt = _run([RUN_UNIT, "t-oom", "--", "bash", "-c", "true"], {**env, "FAKE_MODE": "oom"})
    assert rc == 137, out
    assert "OOM" in out and "MemoryMax=4G" in out
    assert dt < 20                                                                          # 不死等 .rc
    assert _result(env, "t-oom")["result"] == "oom-kill"


def test_run_unit_start_failure_fails_fast(fake):
    _, env = fake
    rc, out, dt = _run([RUN_UNIT, "t-nobus", "--", "true"], {**env, "FAKE_MODE": "nobus"})
    assert rc == 125, out
    assert "did not start" in out and "Failed to connect to bus" in out
    assert dt < 10


def test_run_unit_ended_without_rc(fake):
    _, env = fake
    rc, out, _ = _run([RUN_UNIT, "t-norc", "--", "true"], {**env, "FAKE_MODE": "norc"})
    assert rc == 128, out
    assert "without writing rc" in out and "Result=signal" in out


def test_run_unit_timeout_stops_unit(fake):
    d, env = fake
    rc, out, dt = _run([RUN_UNIT, "--timeout-sec", "1", "t-hang", "--", "true"], {**env, "FAKE_MODE": "hang"})
    assert rc == 124, out
    assert "timeout" in out and (d / "stopped").read_text().strip() == "stopped qm-t-hang"
    assert dt < 15


def test_run_unit_memory_wait_gives_up_with_reason(fake, tmp_path):
    d, env = fake
    env = {**env, "QM_MEMINFO": str(_meminfo(tmp_path / "mem_low", 1000))}
    rc, out, _ = _run([RUN_UNIT, "--need-mb", "2000", "--mem-wait-sec", "1", "t-mem", "--", "true"], env)
    assert rc == 121, out
    assert "MemAvailable 1000MB < need 2000MB" in out
    assert not (d / "started").exists()                                                    # 没起单元


def test_run_unit_memory_wait_then_runs(fake, tmp_path):
    d, env = fake
    mem = _meminfo(tmp_path / "mem_rise", 1000)
    threading.Timer(1.0, lambda: _meminfo(mem, 5000)).start()
    rc, out, _ = _run([RUN_UNIT, "--mem-wait-sec", "30", "t-memok", "--", "true"], {**env, "QM_MEMINFO": str(mem)})
    assert rc == 0, out
    assert "waiting for memory" in out and "need 3496MB" in out                            # 缺省门槛 = 上限 4G − 600 MB


def test_run_unit_releases_heavy_lock_while_waiting_for_memory(fake, tmp_path):
    """等内存期间不能拿着全局锁（否则一个等不到内存的任务堵死后面所有任务）；锁要能被别人拿到。"""
    d, env = fake
    env = {**env, "QM_MEMINFO": str(_meminfo(tmp_path / "mem_low2", 1000))}
    p = subprocess.Popen(["bash", str(RUN_UNIT), "--mem-wait-sec", "4", "t-relock", "--", "true"], env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    time.sleep(1.5)
    with open(env["QM_HEAVY_LOCK"], "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)                                      # 拿不到会抛 BlockingIOError
        fcntl.flock(f, fcntl.LOCK_UN)
    out, _ = p.communicate(timeout=30)
    assert p.returncode == 121, out
    assert "heavy lock released while waiting" in out and not (d / "started").exists()


def test_run_unit_need_threshold_below_cap(fake, tmp_path):
    _, env = fake
    env = {**env, "QM_MEMINFO": str(_meminfo(tmp_path / "mem_3600", 3600))}                 # 4G 上限、可用 3600 MB：够（门槛 3496）
    rc, out, _ = _run([RUN_UNIT, "--mem-wait-sec", "0", "t-thr", "--", "true"], env)
    assert rc == 0, out
    rc, out, _ = _run([RUN_UNIT, "--mem", "1G", "--mem-wait-sec", "0", "t-thr2", "--", "true"], env)
    assert rc == 0 and "need 424MB" in out, out
    rc, out, _ = _run([RUN_UNIT, "--mem-wait-sec", "0", "t-thr3", "--", "true"],
                      {**env, "QM_MEMINFO": str(_meminfo(tmp_path / "mem_3400", 3400))})
    assert rc == 121 and "need 3496MB" in out, out


def test_run_unit_heavy_lock_timeout(fake):
    d, env = fake
    lock = Path(env["QM_HEAVY_LOCK"])
    lock.parent.mkdir(parents=True)
    with open(lock, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        rc, out, _ = _run([RUN_UNIT, "--lock-wait-sec", "1", "t-lock", "--", "true"], env)
    assert rc == 120, out
    assert "heavy lock" in out and not (d / "started").exists()


def test_run_unit_usage_errors(fake):
    _, env = fake
    assert _run([RUN_UNIT, "t-x"], env)[0] == 2
    assert _run([RUN_UNIT, "--mem", "4.5G", "t-x", "--", "true"], env)[0] == 2
    assert _run([RUN_UNIT, "bad/name", "--", "true"], env)[0] == 2


# ------------------------------------------------------------------ daily_v2.sh
FAKE_RUN_UNIT = r"""#!/bin/bash
# 记录调用；按 --as-of 的日期查 $FAKE_RCS（"日期 rc" 每行一条）给出退出码
name=""; while [ $# -gt 0 ]; do case "$1" in --) shift; break;; --*) shift 2;; *) name=$1; shift;; esac; done
d=""; prev=""; for a in "$@"; do [ "$prev" = --as-of ] && d=$a; prev=$a; done
echo "$name $*" >> "$FAKE_DIR/run_unit.calls"
rc=$(awk -v d="$d" '$1==d{print $2}' "$FAKE_RCS" 2>/dev/null); rc=${rc:-${FAKE_DEFAULT_RC:-0}}
[ -n "${FAKE_SLEEP:-}" ] && sleep "$FAKE_SLEEP"
mkdir -p "$QM_UNIT_LOG_DIR"; echo "reason=fake rc=$rc" > "$QM_UNIT_LOG_DIR/$name.result"; echo "fake log $d" > "$QM_UNIT_LOG_DIR/$name.log"
exit "$rc"
"""

TRADE_DAYS = ["2026-10-20", "2026-10-21", "2026-10-22", "2026-10-23", "2026-10-26", "2026-10-27", "2026-10-28",
              "2026-10-29", "2026-10-30", "2026-11-02", "2026-11-03"]


@pytest.fixture
def daily_env(tmp_path):
    from quantmind.v2 import regime as rg
    from quantmind.v2.pillars.common import load_cfg
    rv, rrv = load_cfg()["rule_version"], rg.load_cfg()["rule_version"]
    out = tmp_path / "v2out"
    dirs = {"f": out / "pillars" / "features" / rv, "s": out / "pillars" / "scores" / rv, "r": out / "regime" / rrv}
    for p in dirs.values():
        p.mkdir(parents=True)
    fd = tmp_path / "fake"
    fd.mkdir()
    (tmp_path / "days.txt").write_text("\n".join(TRADE_DAYS) + "\n", encoding="utf-8")
    logs = tmp_path / "prodlogs"
    logs.mkdir()
    env = {**os.environ, "QM_V2_OUT": str(out), "QM_V2_TRADE_DAYS": str(tmp_path / "days.txt"), "QM_PROD_LOG_DIR": str(logs),
           "QM_LOCK_DIR": str(tmp_path / "locks"), "QM_UNIT_LOG_DIR": str(tmp_path / "unitlogs"), "FAKE_DIR": str(fd),
           "FAKE_RCS": str(fd / "rcs"), "QM_RUN_UNIT": str(_exe(fd / "run_unit.sh", FAKE_RUN_UNIT))}

    def built(*days):
        for d in days:
            for k, name in (("f", f"{d}.parquet"), ("s", f"{d}.parquet"), ("r", f"regime_{d}.parquet")):
                (dirs[k] / name).write_bytes(b"x")

    def cron(text):
        (logs / "cron.log").write_text(text, encoding="utf-8")

    def rcs(**m):
        (fd / "rcs").write_text("".join(f"{k.replace('_', '-')[1:]} {v}\n" for k, v in m.items()), encoding="utf-8")

    def calls():
        p = fd / "run_unit.calls"
        return p.read_text().splitlines() if p.exists() else []

    def manifest():
        runs = sorted((out / "daily" / "_runs").glob("run_*.json"))
        return json.loads(runs[-1].read_text(encoding="utf-8")) if runs else None

    return {"env": env, "built": built, "cron": cron, "rcs": rcs, "calls": calls, "manifest": manifest, "out": out, "dirs": dirs}


CRON_WITH_FAILED = """2026-10-24 03:44:55 done 2026-10-23
2026-10-27 00:30:11 END=2026-10-26 LAST=2026-10-23 open=1
2026-10-27 01:29:49 FAILED 2026-10-26 (see /x/20261026/status)
2026-10-28 04:24:05 done 2026-10-27
2026-10-29 05:02:23 done 2026-10-28
2026-10-30 12:15:53 done 2026-10-29
2026-10-31 06:07:29 done 2026-10-30
"""


def _status(e, day, text):
    d = Path(e["env"]["QM_PROD_LOG_DIR"]) / day.replace("-", "")
    d.mkdir(parents=True, exist_ok=True)
    (d / "status").write_text(text, encoding="utf-8")


def test_daily_released_day_is_built_in_order_and_marked(daily_env):
    """生产 HELD 的日子放行之后：按日期顺序正常建，运行清单和每日标记都能认出来；放行之前跳过。"""
    e = daily_env
    e["built"]("2026-10-27")
    e["cron"]("2026-10-29 05:02:23 HELD 2026-10-28 (line A finished; V2 waits, see status)\n"
              "2026-10-30 03:00:00 RELEASED 2026-10-28 for V2 by the clean run of 2026-10-29\n2026-10-30 04:00:00 done 2026-10-29\n")
    _status(e, "2026-10-28", "CORE DONE 2026-10-29 03:00:00 HOLD_V2 stale=share_float@2026-10-27\nALL DONE 2026-10-30 03:00:00 RELEASED by 2026-10-29\n")
    _status(e, "2026-10-29", "ALL DONE 2026-10-30 03:00:00\n")
    rc, out, _ = _run([DAILY], e["env"])
    assert rc == 0, out
    assert [c.split("--as-of ")[1] for c in e["calls"]()] == ["2026-10-28", "2026-10-29"]
    held, normal = e["manifest"]()["days"]
    assert held["production_status"] == "done" and held["action"] == "daily" and held["released_by"] == "2026-10-29"
    assert "主分析排除" in held["note"] and "released_by" not in normal and "note" not in normal
    marks = list((e["out"] / "daily/2026-10-28").glob("production_status_*.json"))
    assert len(marks) == 1 and json.loads(marks[0].read_text(encoding="utf-8"))["released_by"] == "2026-10-29"
    assert not list((e["out"] / "daily/2026-10-29").glob("production_status_*.json"))
    from quantmind.v2.pillars.weights_fwd import released_days
    assert released_days(e["out"] / "daily") == {pd.Timestamp("2026-10-28"): "2026-10-29"}


def test_daily_held_day_not_released_is_skipped(daily_env):
    e = daily_env
    e["built"]("2026-10-27")
    e["cron"]("2026-10-29 05:02:23 HELD 2026-10-28 (line A finished; V2 waits, see status)\n2026-10-30 04:00:00 done 2026-10-29\n")
    _status(e, "2026-10-28", "CORE DONE 2026-10-29 03:00:00 HOLD_V2 stale=share_float@2026-10-27\n")
    rc, out, _ = _run([DAILY], e["env"])
    assert rc == 4, out
    r = e["manifest"]()["days"][0]
    assert r["production_status"] == "not_done" and "released_by" not in r


def test_daily_partial_day_is_not_marked_released(daily_env):
    e = daily_env
    e["built"]("2026-10-27")
    e["cron"]("2026-10-29 04:00:00 done 2026-10-28\n2026-10-29 04:00:01 STALE 2026-10-28 partial stale=moneyflow@2026-10-27\n")
    _status(e, "2026-10-28", "ALL DONE 2026-10-29 03:00:00 PARTIAL stale=moneyflow@2026-10-27\n")
    rc, out, _ = _run([DAILY], e["env"])
    assert rc == 0, out
    assert "released_by" not in e["manifest"]()["days"][0]


def test_daily_gap_mode_one_unit_per_day_and_failed_day_reported(daily_env):
    e = daily_env
    e["built"]("2026-10-23")
    e["cron"](CRON_WITH_FAILED)
    rc, out, _ = _run([DAILY], e["env"])
    assert rc == 4, out                                                                    # 有生产 FAILED 日被跳过 → 4
    calls = e["calls"]()
    assert [c.split("--as-of ")[1] for c in calls] == ["2026-10-27", "2026-10-28", "2026-10-29", "2026-10-30"]
    assert all("quantmind.v2.pillars.daily --as-of" in c for c in calls)                   # 每天单独一个单元
    assert len({c.split()[0] for c in calls}) == 4
    assert "WARNING 2026-10-26: production run is FAILED" in out
    m = e["manifest"]()
    assert m["rc"] == 4 and m["last_built_before"] == "2026-10-23" and m["last_production_done"] == "2026-10-30"
    st = {r["date"]: (r["production_status"], r["action"], r["rc"]) for r in m["days"]}
    assert st["2026-10-26"] == ("FAILED", "skipped_production_FAILED", 4)
    assert st["2026-10-29"] == ("done", "daily", 0)
    note = json.loads(next((e["out"] / "daily" / "2026-10-26").glob("production_status_*.json")).read_text(encoding="utf-8"))
    assert note["production_status"] == "FAILED" and "没有补算" in note["note"]


def test_daily_allow_failed_days_backfills_with_build_pillars(daily_env):
    e = daily_env
    e["built"]("2026-10-23")
    e["cron"](CRON_WITH_FAILED)
    rc, out, _ = _run([DAILY, "--from", "2026-10-26", "--to", "2026-10-27", "--allow-failed-days"], e["env"])
    assert rc == 0, out
    calls = e["calls"]()
    assert "scripts/v2/build_pillars.py --as-of 2026-10-26" in calls[0]
    assert "quantmind.v2.pillars.daily --as-of 2026-10-27" in calls[1]
    m = e["manifest"]()
    r = next(r for r in m["days"] if r["date"] == "2026-10-26")
    assert r["production_status"] == "FAILED" and r["action"] == "build_pillars_after_production_failure"
    assert r["note"] == "生产当日 FAILED，事后补算"


def test_daily_gap_catches_late_finished_day(daily_env):
    """10-29 的生产运行到 10-30 12:15 才 done：旧版只取最后一个 done，会漏掉；现在补齐整个缺口。"""
    e = daily_env
    e["built"]("2026-10-23", "2026-10-26", "2026-10-27", "2026-10-28")
    e["cron"](CRON_WITH_FAILED)
    rc, out, _ = _run([DAILY], e["env"])
    assert rc == 0, out
    assert [c.split("--as-of ")[1] for c in e["calls"]()] == ["2026-10-29", "2026-10-30"]


def test_daily_up_to_date_does_nothing(daily_env):
    e = daily_env
    e["built"]("2026-10-30")
    e["cron"](CRON_WITH_FAILED)
    rc, out, _ = _run([DAILY], e["env"])
    assert rc == 0, out
    assert "up to date" in out and e["calls"]() == [] and e["manifest"]() is None


def test_daily_no_built_day_is_an_error(daily_env):
    e = daily_env
    e["cron"](CRON_WITH_FAILED)
    rc, out, _ = _run([DAILY], e["env"])
    assert rc == 2 and "no fully built day" in out and e["calls"]() == []


def test_daily_partial_day_counts_as_not_built(daily_env):
    """features / scores 写了但态势步骤被 OOM（10-30 的实况）：这一天不算已建，会重跑。"""
    e = daily_env
    e["built"]("2026-10-29")
    (e["dirs"]["f"] / "2026-10-30.parquet").write_bytes(b"x")
    (e["dirs"]["s"] / "2026-10-30.parquet").write_bytes(b"x")
    e["cron"](CRON_WITH_FAILED)
    rc, out, _ = _run([DAILY, "--dry-run"], e["env"])
    assert rc == 0, out
    assert "plan 2026-10-30 production=done" in out and "last_built=2026-10-29" in out
    assert e["calls"]() == [] and e["manifest"]() is None                                  # dry-run 不起单元、不写清单


def test_daily_range_stops_on_oom_and_continues_on_step_failure(daily_env):
    e = daily_env
    e["built"]("2026-10-23")
    e["cron"](CRON_WITH_FAILED)
    e["rcs"](_2026_10_27=1, _2026_10_28=137)
    rc, out, _ = _run([DAILY, "--from", "2026-10-27", "--to", "2026-10-30"], e["env"])
    assert rc == 137, out                                                                  # OOM 停下，退出码透传
    assert [c.split("--as-of ")[1] for c in e["calls"]()] == ["2026-10-27", "2026-10-28"]  # rc 1 继续，137 停
    m = e["manifest"]()
    assert [(r["date"], r["rc"]) for r in m["days"]] == [("2026-10-27", 1), ("2026-10-28", 137)]

    e["rcs"](_2026_10_29=1)
    rc, out, _ = _run([DAILY, "--from", "2026-10-29", "--to", "2026-10-30"], e["env"])
    assert rc == 1, out


def test_daily_asof_production_not_done(daily_env):
    e = daily_env
    e["built"]("2026-10-30")
    e["cron"](CRON_WITH_FAILED)
    rc, out, _ = _run([DAILY, "--as-of", "2026-11-02"], e["env"])
    assert rc == 3, out
    assert e["calls"]() == [] and "not done yet" in out
    assert e["manifest"]()["days"][0]["production_status"] == "pending"
    rc, out, _ = _run([DAILY, "--as-of", "2026-10-31"], e["env"])                          # 周六
    assert rc == 0 and "not a trading day" in out


def test_daily_single_instance_lock(daily_env):
    e = daily_env
    e["built"]("2026-10-23")
    e["cron"](CRON_WITH_FAILED)
    lock = Path(e["env"]["QM_LOCK_DIR"])
    lock.mkdir()
    with open(lock / "daily_v2.lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        rc, out, _ = _run([DAILY], e["env"])
    assert rc == 75, out
    assert "another daily_v2.sh instance is running" in out and e["calls"]() == []


def test_daily_run_manifest_never_overwrites(daily_env):
    """10-31 19:31:07 实况：同一秒里先有一份手工的运行清单，之后 daily_v2 的清单同名——必须另起名字，不能覆盖。"""
    e = daily_env
    e["built"]("2026-10-23")
    e["cron"](CRON_WITH_FAILED)
    runs = e["out"] / "daily" / "_runs"
    runs.mkdir(parents=True)
    (runs / "run_20261031T193107.json").write_text('{"keep": 1}\n', encoding="utf-8")
    (e["out"] / "daily" / "2026-10-26").mkdir(parents=True)
    (e["out"] / "daily" / "2026-10-26" / "production_status_20261031T193107.json").write_text('{"keep": 2}\n', encoding="utf-8")
    env = {**e["env"], "QM_RUN_TS": "20261031T193107"}
    rc, out, _ = _run([DAILY, "--from", "2026-10-26", "--to", "2026-10-27"], env)
    assert rc == 4, out
    assert json.loads((runs / "run_20261031T193107.json").read_text()) == {"keep": 1}
    assert json.loads((e["out"] / "daily/2026-10-26/production_status_20261031T193107.json").read_text()) == {"keep": 2}
    m = json.loads((runs / "run_20261031T193107-1.json").read_text(encoding="utf-8"))
    assert [r["date"] for r in m["days"]] == ["2026-10-26", "2026-10-27"]
    q = json.loads((e["out"] / "daily/2026-10-26/production_status_20261031T193107-1.json").read_text(encoding="utf-8"))
    assert q["run_manifest"].endswith("run_20261031T193107-1.json")


def test_daily_usage_errors(daily_env):
    env = daily_env["env"]
    assert _run([DAILY, "--as-of", "2026-10-27", "--from", "2026-10-27"], env)[0] == 2
    assert _run([DAILY, "--from", "2026-10-27", "--wait-minutes", "5"], env)[0] == 2
    assert _run([DAILY, "--as-of", "20261027"], env)[0] == 2


# ------------------------------------------------------------------ premarket_ann.sh
def test_premarket_lock_and_runner_args(daily_env):
    e = daily_env
    env = {**e["env"], "QM_PREMARKET_MEM": "4G"}
    rc, out, _ = _run([PREMARKET, "--date", "2026-10-26", "--classifier", "rule"], env)
    assert rc == 0, out
    (call,) = e["calls"]()
    assert call.endswith("quantmind.v2.pillars.ann_refresh --date 2026-10-26 --classifier rule")
    lock = Path(env["QM_LOCK_DIR"]) / "premarket_ann.lock"
    with open(lock, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        rc, out, _ = _run([PREMARKET], env)
    assert rc == 75 and "another premarket_ann.sh instance is running" in out


def test_premarket_passes_runner_failure(daily_env):
    e = daily_env
    rc, out, _ = _run([PREMARKET, "--date", "2026-10-26"], {**e["env"], "FAKE_DEFAULT_RC": "137"})
    assert rc == 137, out


# ------------------------------------------------------------------ 冲突报错列出不同的列
def test_conflict_error_lists_differing_columns(tmp_path):
    from quantmind.v2.pillars import daily as dl
    idx = pd.Index(["000001.SZ", "000002.SZ", "600000.SH"], name="ts_code")
    old = pd.DataFrame({"a": [1.0, 2.0, None], "b": ["x", "y", "z"], "c": [True, False, True]}, index=idx)
    p = tmp_path / "2026-10-23.parquet"
    assert dl.write_or_compare(p, old) == "written"
    new = old.copy()
    new.loc["000002.SZ", "a"] = 2.5
    new.loc["600000.SH", "a"] = 3.0
    new.loc["000001.SZ", "c"] = False
    with pytest.raises(RuntimeError) as ei:
        dl.write_or_compare(p, new)
    msg = str(ei.value)
    assert "differing columns: a (2 rows), c (1 rows)" in msg and "b (" not in msg
    assert "event-snapshot revisions" in msg
    assert len(list(tmp_path.glob("2026-10-23.conflict-*.parquet"))) == 1
    assert dl.diff_summary(old, old.iloc[:2]).startswith("shape (3, 3) -> (2, 3)")
