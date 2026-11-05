"""scripts/v2/v2_watchdog.sh 的离线测试：假 systemctl / systemd-run / date + 临时目录，不碰真实单元和网络。

假 date 把"现在"固定为 FAKE_NOW，时区照常按 TZ 换算；cron 的本地时区固定 Australia/Sydney（AEDT，比北京早 3 小时）。
"""
import fcntl
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/v2/v2_watchdog.sh"

FAKE_DATE = """#!/bin/bash
exec /bin/date -d "$FAKE_NOW" "$@"
"""
FAKE_SYSTEMCTL = """#!/bin/bash
echo "$*" >> "$FAKE/systemctl.log"
shift
cmd=$1; shift
case "$cmd" in
  show-environment) [ -e "$FAKE/nobus" ] && exit 1; exit 0;;
  is-active) s=$(awk -v u="$1" '$1==u {print $2}' "$FAKE/units.txt"); echo "${s:-inactive}"; [ "$s" = active ];;
  list-units)
    while read -r u s; do
      for p in "$@"; do
        case "$p" in --*) continue;; esac
        case "$u" in $p) echo "$u.service loaded $s running x";; esac
      done
    done < "$FAKE/units.txt";;
esac
exit 0
"""
FAKE_RUN = """#!/bin/bash
[ -e "$FAKE/run_fails" ] && exit 1
echo "$*" >> "$FAKE/systemd_run.log"
"""
FAKE_BATCH = """#!/bin/bash
case "$1" in
  status) echo "unit: inactive"; cat "$FAKE/status.json";;
  full) echo "full $2|$3" >> "$FAKE/batch.log"; [ -e "$FAKE/batch_fails" ] && { echo boom >&2; exit 1; }; echo started;;
esac
"""
FAKE_CAPPED = """#!/bin/bash
echo "$*" >> "$FAKE/capped.log"
"""


def open_days():
    """2026-09 ~ 2026-12 的工作日，扣掉国庆 10-01 ~ 10-08。"""
    d, out = date(2026, 9, 1), []
    while d <= date(2026, 12, 31):
        if d.weekday() < 5 and not date(2026, 10, 1) <= d <= date(2026, 10, 8):
            out.append(d)
        d += timedelta(days=1)
    return out


@contextmanager
def held_like_shell(path):
    """与 cron_daily_shadow.sh / daily_v2.sh 相同的持锁方式：shell 打开 fd，flock(1) 取锁后退出。"""
    p = subprocess.Popen(["bash", "-c", 'exec 9>>"$1"; flock -n 9; echo ready; exec sleep 60', "_", str(path)],
                         stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline().strip() == "ready"
        yield
    finally:
        p.kill()
        p.wait()


def write_cal(p, days):
    pd.DataFrame({"cal_date": pd.to_datetime(days)}).to_parquet(p)


def rule(rel):
    return yaml.safe_load((REPO / rel).read_text(encoding="utf-8"))["rule_version"]


class WD:
    def __init__(self, tmp: Path):
        self.tmp, self.fake = tmp, tmp / "fake"
        self.logs, self.locks, self.capd = tmp / "logs", tmp / "locks", tmp / "capped"
        self.root, self.bin = tmp / "root", tmp / "bin"
        self.out = self.root / "data/line_a_v2/v2"
        self.lake = self.root / "data/lake"
        self.snaps = self.root / "data/lake_pit_snapshots"
        for d in (self.fake, self.logs, self.locks, self.capd, self.bin, self.out / "u16_t054", self.lake, self.snaps):
            d.mkdir(parents=True)
        for name, body in (("date", FAKE_DATE), ("systemctl", FAKE_SYSTEMCTL), ("systemd-run", FAKE_RUN)):
            (self.bin / name).write_text(body, encoding="utf-8")
            (self.bin / name).chmod(0o755)
        (self.tmp / "batch.sh").write_text(FAKE_BATCH, encoding="utf-8")
        (self.tmp / "capped.sh").write_text(FAKE_CAPPED, encoding="utf-8")
        write_cal(self.lake / "trade_cal_sse.parquet", [d for d in open_days() if d <= date(2026, 10, 30)])   # 只到断档前：真实情况
        write_cal(self.lake / "trade_cal_sse_future.parquet", open_days())
        self.units({"qm-u16-t054ext": "active"})        # 缺省：U16 在跑，不干扰其它步骤
        self.prod_lock = self.tmp / "qm_daily_shadow.lock"
        self.prod_lock.touch()

    def units(self, d):
        (self.fake / "units.txt").write_text("".join(f"{k} {v}\n" for k, v in d.items()), encoding="utf-8")

    def last_end(self, d):
        (self.logs / "last_end").write_text(d + "\n", encoding="utf-8")

    def done(self, d, covered=True):
        """生产 d 已完成；covered=True 时 V2 下游也已覆盖。"""
        tag = d.replace("-", "")
        (self.logs / tag).mkdir(exist_ok=True)
        (self.logs / tag / "status").write_text("ALL DONE 2026\n", encoding="utf-8")
        self.last_end(d)
        if covered:
            self.cover_v2(d)
            self.cover_regime(d)

    def cover_v2(self, d):
        pil, reg = rule("configs/v2/pillars.yaml"), rule("configs/v2/regime.yaml")
        for p in (self.out / "pillars/features" / pil / f"{d}.parquet", self.out / "pillars/scores" / pil / f"{d}.parquet",
                  self.out / "regime" / reg / f"regime_{d}.parquet"):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.touch()

    def cover_regime(self, d):
        p = self.out / "regime" / rule("quantmind/v2/regime_v4/config.yaml") / f"regime_v4_{d}.parquet"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.touch()

    def status(self, arms, stop_file=False, state=True):
        """arms：{臂: 停止原因 或 None}；只出现在 runner_state 里的臂（不在 arms 里的不写）。"""
        doc = {"arms": {a: {"done": 1} for a in ("RC", "RG", "RGX")},
               "runner_state": {"mode": "full", "arms": {k: {"done": 1, "ran": 1, "stopped": v} for k, v in arms.items()}} if state else None,
               "stop_file": stop_file}
        (self.fake / "status.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    def staging(self, stop=False):
        d = self.snaps / ".staging_20261101"
        d.mkdir(exist_ok=True)
        if stop:
            (d / "STOP").touch()
        return d

    def run(self, now, *args, check=True):
        env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": str(self.tmp), "FAKE": str(self.fake), "FAKE_NOW": now,
               "TZ": "Australia/Sydney", "XDG_RUNTIME_DIR": "/run/user/1000",
               "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus", "QM_HEAVY_LOCK": "/home/lenovo/c3_scratch/heavy.lock",
               "QM_PY": sys.executable, "QM_PROD_LOG_DIR": str(self.logs), "QM_LOCK_DIR": str(self.locks),
               "WD_CAPPED_LOG_DIR": str(self.capd), "WD_CAPPED": str(self.tmp / "capped.sh"), "WD_DATA_ROOT": str(self.root),
               "WD_U16_BATCH": str(self.tmp / "batch.sh"), "WD_PROD_LOCK": str(self.prod_lock),
               "WD_PROD_SH": "/fake/cron_daily_shadow.sh", "WD_V2_SH": str(self.tmp / "v2.sh"), "WD_REGIME_SH": str(self.tmp / "regime.sh")}
        r = subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=60)
        if check:
            assert r.returncode == 0, r.stderr
        return r

    def read(self, name):
        p = self.fake / name
        return p.read_text(encoding="utf-8") if p.exists() else ""

    @property
    def log(self):
        p = self.logs / "watchdog.log"
        return p.read_text(encoding="utf-8") if p.exists() else ""

    def lines(self, step):
        return [x for x in self.log.splitlines() if f" wd {step} " in x]


@pytest.fixture
def wd(tmp_path):
    return WD(tmp_path)


FRI_NOON = "2026-11-06 12:00:00 +0800"      # 周五，北京 12:00 = 悉尼 15:00；E = 周四 11-05
MON_NOON = "2026-11-09 12:00:00 +0800"      # 周一，cron 没有下游时段；E = 周五 11-06


# ---------------------------------------------------------------- 1 生产补跑：E 的算法
def test_before_2000_uses_previous_trading_day(wd):
    wd.done("2026-11-04")
    wd.run("2026-11-06 19:59:00 +0800")
    run = wd.read("systemd_run.log")
    assert "--setenv=END_OVERRIDE=2026-11-05" in run and "--unit=qm-wd-prod-20261105" in run


def test_before_2000_previous_day_already_done_is_quiet(wd):
    wd.done("2026-11-05")
    wd.run("2026-11-06 19:59:00 +0800")
    assert wd.read("systemd_run.log") == ""
    assert "E=2026-11-05 last_end=2026-11-05" in wd.lines("prod")[0]


def test_from_2000_e_is_today_and_cron_gets_priority(wd):
    wd.done("2026-11-05")
    wd.run("2026-11-06 20:00:00 +0800")             # 悉尼 23:00
    assert wd.read("systemd_run.log") == ""
    line = wd.lines("prod")[0]
    assert " hold " in line and "E=2026-11-06" in line


def test_e_today_starts_after_cron_window_if_cron_missed(wd):
    wd.done("2026-11-05")
    wd.run("2026-11-06 21:50:00 +0800")             # 悉尼 11-07 00:50：cron 没跑（生产不在运行）
    assert "--setenv=END_OVERRIDE=2026-11-06" in wd.read("systemd_run.log")


def test_e_today_starts_late_night_when_machine_was_off_at_cron_time(wd):
    wd.done("2026-11-05")
    wd.run("2026-11-06 23:59:00 +0800")
    assert "--setenv=END_OVERRIDE=2026-11-06" in wd.read("systemd_run.log")


@pytest.mark.parametrize("now", ["2026-11-06 21:25:00 +0800", "2026-11-06 21:30:00 +0800", "2026-11-06 21:49:00 +0800"])
def test_cron_window_holds(wd, now):
    wd.done("2026-11-04")
    wd.run(now)
    assert wd.read("systemd_run.log") == ""
    assert " hold " in wd.lines("prod")[0]


def test_cron_window_holds_even_for_older_e(wd):
    wd.done("2026-11-05")                           # 周六 21:30 北京 = 周日 00:30 悉尼；E = 周五，cron 这时也在起（open=0）
    wd.run("2026-11-07 21:30:00 +0800")
    assert wd.read("systemd_run.log") == ""
    assert "cron window" in wd.lines("prod")[0]


def test_weekend_e_is_friday(wd):
    wd.done("2026-11-05")
    wd.run("2026-11-07 12:00:00 +0800")
    assert "--setenv=END_OVERRIDE=2026-11-06" in wd.read("systemd_run.log")


def test_weekend_nothing_to_do_when_friday_done(wd):
    wd.done("2026-11-06")
    for now in ("2026-11-07 21:00:00 +0800", "2026-11-08 12:00:00 +0800", "2026-11-08 23:00:00 +0800"):
        wd.run(now)
    assert wd.read("systemd_run.log") == ""


def test_sunday_evening_older_e_does_not_wait_for_cron(wd):
    wd.done("2026-11-05")                           # 周日 E != 今天，cron 不会跑它，不用等
    wd.run("2026-11-08 21:00:00 +0800")
    assert "--setenv=END_OVERRIDE=2026-11-06" in wd.read("systemd_run.log")


def test_holiday_e_is_last_day_before_holiday(wd):
    wd.done("2026-09-29")
    wd.run("2026-10-05 21:00:00 +0800")
    assert "--setenv=END_OVERRIDE=2026-09-30" in wd.read("systemd_run.log")


def test_holiday_nothing_to_do_when_covered(wd):
    wd.done("2026-09-30")
    wd.run("2026-10-05 21:00:00 +0800")
    assert wd.read("systemd_run.log") == ""


def test_stale_main_calendar_still_detects_the_gap(wd):
    """回归：生产断档时 trade_cal_sse 停在断档前（默认夹具到 10-30），只读它永远发现不了缺口。"""
    wd.done("2026-10-30")
    wd.run(FRI_NOON)
    assert "--setenv=END_OVERRIDE=2026-11-05" in wd.read("systemd_run.log")


def test_calendar_not_covering_today_alerts(wd):
    write_cal(wd.lake / "trade_cal_sse_future.parquet", [d for d in open_days() if d <= date(2026, 11, 3)])
    wd.done("2026-11-02")
    wd.run(FRI_NOON)
    assert any("ALERT" in x and "日历只到 2026-11-03" in x for x in wd.lines("facts"))


def test_missing_calendar_skips_prod_but_keeps_other_steps(wd):
    (wd.lake / "trade_cal_sse.parquet").unlink()
    (wd.lake / "trade_cal_sse_future.parquet").unlink()
    wd.done("2026-11-04")
    wd.units({})
    wd.status({"RC": None, "RG": None, "RGX": None})
    wd.run(FRI_NOON)
    assert "ALERT" in wd.lines("facts")[0]
    assert wd.read("systemd_run.log") == ""
    assert "full RC,RG,RGX" in wd.read("batch.log")


@pytest.mark.parametrize("content", [None, "garbage\n"])
def test_bad_last_end_alerts_and_does_not_guess(wd, content):
    if content is not None:
        (wd.logs / "last_end").write_text(content, encoding="utf-8")
    wd.run(FRI_NOON)
    assert wd.read("systemd_run.log") == ""
    assert " ALERT " in wd.lines("prod")[0]


def test_prod_unit_command_matches_cron(wd):
    wd.done("2026-11-04")
    wd.run(FRI_NOON)
    run = wd.read("systemd_run.log")
    assert "/bin/bash /fake/cron_daily_shadow.sh" in run
    assert f"StandardOutput=append:{wd.logs}/cron.log" in run and f"StandardError=append:{wd.logs}/cron.log" in run
    assert "--setenv=XDG_RUNTIME_DIR=/run/user/1000" in run


@pytest.mark.parametrize("unit", ["qm-daily-20261105", "qm-prod-catchup", "qm-wd-prod-20261105"])
def test_existing_production_unit_blocks_start(wd, unit):
    wd.done("2026-11-04")
    wd.units({"qm-u16-t054ext": "active", unit: "active"})
    wd.run(FRI_NOON)
    assert wd.read("systemd_run.log") == ""
    assert unit in wd.lines("prod")[0]


def test_failed_production_unit_does_not_block(wd):
    wd.done("2026-11-04")
    wd.units({"qm-u16-t054ext": "active", "qm-daily-20261105": "failed"})
    wd.run(FRI_NOON)
    assert "qm-wd-prod-20261105" in wd.read("systemd_run.log")


def test_cron_wrapper_lock_blocks_start_without_taking_it(wd):
    """cron 入口脚本拿着 flock、还没起单元。持锁方式与真实脚本相同（flock 工具进程已退出，/proc/locks 里看不到）。"""
    wd.done("2026-11-04")
    with held_like_shell(wd.prod_lock):
        assert not any(f":{wd.prod_lock.stat().st_ino} " in x for x in Path("/proc/locks").read_text().splitlines())
        wd.run(FRI_NOON)
        probe = subprocess.run(["flock", "-n", str(wd.prod_lock), "true"])
        assert probe.returncode != 0                # 值班跑完锁还在原主手里
    assert wd.read("systemd_run.log") == ""
    assert "flock" in wd.lines("prod")[0]


def test_prod_lock_file_left_over_from_finished_run_does_not_block(wd):
    wd.done("2026-11-04")
    with held_like_shell(wd.prod_lock):
        pass
    wd.run(FRI_NOON)
    assert "qm-wd-prod-20261105" in wd.read("systemd_run.log")


def test_all_done_but_stale_last_end_alerts_instead_of_rerun(wd):
    wd.done("2026-11-05")
    wd.last_end("2026-11-04")
    wd.run(FRI_NOON)
    assert "qm-wd-prod" not in wd.read("systemd_run.log")
    assert " ALERT " in wd.lines("prod")[0]


def test_retry_limit_and_backoff(wd):
    wd.done("2026-11-04")
    wd.run("2026-11-06 09:00:00 +0800")
    wd.run("2026-11-06 09:15:00 +0800")             # 退避中
    assert wd.read("systemd_run.log").count("cron_daily_shadow") == 1
    assert " hold " in wd.lines("prod")[-1]
    wd.run("2026-11-06 10:01:00 +0800")
    wd.run("2026-11-06 11:02:00 +0800")
    assert wd.read("systemd_run.log").count("cron_daily_shadow") == 3
    assert "try 3/3" in wd.lines("prod")[-1]
    wd.run("2026-11-06 12:03:00 +0800")             # 第 4 次：到上限，只告警
    wd.run("2026-11-06 19:03:00 +0800")
    assert wd.read("systemd_run.log").count("cron_daily_shadow") == 3
    assert " ALERT " in wd.lines("prod")[-1] and "今天已试 3 次" in wd.lines("prod")[-1]


def test_retry_counter_resets_on_next_beijing_day(wd):
    wd.done("2026-11-04")
    for now in ("2026-11-05 21:51:00 +0800", "2026-11-05 22:52:00 +0800", "2026-11-05 23:53:00 +0800"):
        wd.run(now)
    assert wd.read("systemd_run.log").count("cron_daily_shadow") == 3
    wd.run("2026-11-06 00:54:00 +0800")
    assert wd.read("systemd_run.log").count("cron_daily_shadow") == 4


def test_systemd_run_failure_alerts_and_counts_as_a_try(wd):
    wd.done("2026-11-04")
    (wd.fake / "run_fails").touch()
    wd.run(FRI_NOON)
    assert " ALERT " in wd.lines("prod")[-1]
    assert (wd.logs / "watchdog_state/attempts_prod.tsv").read_text().count("2026-11-05") == 1


# ---------------------------------------------------------------- 2 V2 下游
def test_downstream_runs_when_done_not_covered(wd):
    wd.done("2026-11-06", covered=False)
    wd.run(MON_NOON)
    run = wd.read("systemd_run.log")
    assert "--unit=qm-wd-v2-20261106" in run and "--unit=qm-wd-regime-20261106" in run
    assert "--run-step v2 2026-11-06" in run and "--run-step regime 2026-11-06" in run
    for s in ("--setenv=XDG_RUNTIME_DIR=/run/user/1000", "--setenv=DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus",
              "--setenv=QM_HEAVY_LOCK=/home/lenovo/c3_scratch/heavy.lock"):
        assert run.count(s) == 2


def test_downstream_quiet_when_covered(wd):
    wd.done("2026-11-06")
    wd.run(MON_NOON)
    assert wd.read("systemd_run.log") == ""
    assert "covered done=2026-11-06" in wd.lines("v2")[0] and "covered" in wd.lines("regime")[0]


def test_each_downstream_is_checked_separately(wd):
    wd.done("2026-11-06", covered=False)
    wd.cover_v2("2026-11-06")
    wd.run(MON_NOON)
    run = wd.read("systemd_run.log")
    assert "qm-wd-v2" not in run and "qm-wd-regime-20261106" in run


def test_partial_v2_products_do_not_count_as_covered(wd):
    wd.done("2026-11-06")
    (wd.out / "regime" / rule("configs/v2/regime.yaml") / "regime_2026-11-06.parquet").unlink()
    wd.run(MON_NOON)
    assert "qm-wd-v2-20261106" in wd.read("systemd_run.log")


def test_downstream_waits_for_todays_cron_slots(wd):
    wd.done("2026-11-09", covered=False)            # 周二 05:00 悉尼：07:30、07:45 的 cron 还没到
    wd.run("2026-11-10 02:00:00 +0800")
    assert wd.read("systemd_run.log") == ""
    assert " hold " in wd.lines("v2")[0] and " hold " in wd.lines("regime")[0]


def test_downstream_v2_after_0745_regime_after_1000(wd):
    wd.done("2026-11-09", covered=False)
    wd.run("2026-11-10 05:00:00 +0800")             # 周二 08:00 悉尼
    run = wd.read("systemd_run.log")
    assert "qm-wd-v2-20261109" in run and "qm-wd-regime" not in run
    wd.run("2026-11-10 07:00:00 +0800")             # 周二 10:00 悉尼
    assert "qm-wd-regime-20261109" in wd.read("systemd_run.log")


def test_downstream_no_cron_hold_on_sunday(wd):
    wd.done("2026-11-06", covered=False)            # 周日 01:00 悉尼：cron 这天没有下游时段
    wd.run("2026-11-07 22:00:00 +0800")
    assert "qm-wd-v2-20261106" in wd.read("systemd_run.log")


def test_downstream_waits_while_production_runs(wd):
    wd.done("2026-11-06", covered=False)
    wd.units({"qm-u16-t054ext": "active", "qm-daily-20261109": "active"})
    wd.run(MON_NOON)
    assert wd.read("systemd_run.log") == ""
    assert " hold " in wd.lines("v2")[0] and "qm-daily-20261109" in wd.lines("v2")[0]


def test_downstream_waits_when_prod_started_same_round(wd):
    wd.done("2026-11-05", covered=False)
    wd.run(FRI_NOON.replace("11-06", "11-09"))      # E = 11-06 > 11-05：这一轮起生产
    run = wd.read("systemd_run.log")
    assert "qm-wd-prod-20261106" in run and "qm-wd-v2" not in run


def test_downstream_existing_unit_or_lock_blocks(wd):
    wd.done("2026-11-06", covered=False)
    wd.units({"qm-u16-t054ext": "active", "qm-wd-v2-20261106": "active"})
    lock = wd.locks / "regime_v4_daily_close.lock"
    with held_like_shell(lock):
        wd.run(MON_NOON)
    assert wd.read("systemd_run.log") == ""


def test_downstream_retry_limit(wd):
    wd.done("2026-11-06", covered=False)
    for h in ("12", "13", "14", "15"):
        wd.run(f"2026-11-09 {h}:30:00 +0800")
    assert wd.read("systemd_run.log").count("--run-step v2") == 3
    assert " ALERT " in wd.lines("v2")[-1]


@pytest.mark.parametrize("rc,word", [(0, " ok "), (75, " ok "), (4, " ALERT "), (1, " WARN ")])
def test_run_step_logs_return_code(wd, rc, word):
    (wd.tmp / "v2.sh").write_text(f"echo from-v2\nexit {rc}\n", encoding="utf-8")
    r = wd.run(MON_NOON, "--run-step", "v2", "2026-11-06", check=False)
    assert r.returncode == rc
    assert word in wd.lines("v2")[-1]
    assert "from-v2" in (wd.logs / "v2.log").read_text(encoding="utf-8")


def test_run_step_regime_calls_close(wd):
    (wd.tmp / "regime.sh").write_text('echo "args:$*"\n', encoding="utf-8")
    wd.run(MON_NOON, "--run-step", "regime", "2026-11-06")
    assert "args:close" in (wd.logs / "regime_v4.log").read_text(encoding="utf-8")


# ---------------------------------------------------------------- 3 U16
@pytest.fixture
def u16(wd):
    wd.done("2026-11-06")
    wd.units({})
    return wd


def test_u16_running_is_left_alone(wd):
    wd.done("2026-11-06")
    wd.status({"RC": None})
    wd.run(MON_NOON)
    assert wd.read("batch.log") == ""
    assert "unit active" in wd.lines("u16")[0]


def test_u16_deactivating_counts_as_running(u16):
    u16.units({"qm-u16-t054ext": "deactivating"})
    u16.status({"RC": None, "RG": None, "RGX": None})
    u16.run(MON_NOON)
    assert u16.read("batch.log") == ""


def test_u16_killed_without_reason_resumes_all_arms(u16):
    u16.status({"RC": None, "RG": None, "RGX": None})
    u16.run(MON_NOON)
    arms, approval = u16.read("batch.log").strip().split("|")
    assert arms == "full RC,RG,RGX" and approval.startswith("watchdog resume 2026-11-09")


def test_u16_sigterm_stop_without_stop_file_resumes(u16):
    r = "收到停止请求（两案之间退出，没有在途调用）"
    u16.status({"RC": r, "RG": r, "RGX": r})
    u16.run(MON_NOON)
    assert "full RC,RG,RGX" in u16.read("batch.log")


def test_u16_stop_file_blocks(u16):
    (u16.out / "u16_t054/STOP").touch()
    u16.status({"RC": None, "RG": None, "RGX": None})
    u16.run(MON_NOON)
    assert u16.read("batch.log") == ""
    assert " skip " in u16.lines("u16")[0]


@pytest.mark.parametrize("reason", ["软上限：已用 74.9000 + 下一案估计 0.1000 > 75.0", "硬预算拒绝：window closed", "到节奏截止时间",
                                    "案例数上限 1020（预登记区间上界）", "案例池跑完"])
def test_u16_budget_or_deadline_arm_is_not_restarted(u16, reason):
    u16.status({"RC": reason, "RG": None, "RGX": None})
    u16.run(MON_NOON)
    assert u16.read("batch.log").startswith("full RG,RGX|")


def test_u16_all_arms_finished_does_nothing(u16):
    u16.status({"RC": "到节奏截止时间", "RG": "软上限：x", "RGX": "案例池跑完"})
    u16.run(MON_NOON)
    assert u16.read("batch.log") == ""
    assert " ok " in u16.lines("u16")[0]


def test_u16_finished_arm_stays_excluded_after_subset_restart(u16):
    """子集臂启动后 runner_state 没有 RC 了（t054_ext 的行为）：不能当成"没跑完"再把它带上。"""
    u16.status({"RC": "软上限：x", "RG": None, "RGX": None})
    u16.run(MON_NOON)
    u16.status({"RG": None, "RGX": None})
    u16.run("2026-11-09 13:30:00 +0800")
    assert u16.read("batch.log").splitlines()[1].startswith("full RG,RGX|")


def test_u16_arm_unknown_to_both_records_is_not_started(u16):
    u16.status({"RC": None})
    u16.run(MON_NOON)
    assert u16.read("batch.log").startswith("full RC|")


def test_u16_runner_state_wins_over_old_hold(u16):
    """人工重新放开这个臂（runner_state 里又有它、没停止原因）：按 runner_state。"""
    u16.status({"RC": "软上限：x", "RG": None, "RGX": None})
    u16.run(MON_NOON)
    u16.status({"RC": None, "RG": None, "RGX": None})
    u16.run("2026-11-09 13:30:00 +0800")
    assert u16.read("batch.log").splitlines()[1].startswith("full RC,RG,RGX|")


def test_u16_error_arm_restarts_once_then_alerts(u16):
    u16.status({"RC": "软上限：x", "RG": None, "RGX": "连续 3 案出错"})
    u16.run(MON_NOON)
    assert u16.read("batch.log").startswith("full RG,RGX|")
    assert "restart-once" in u16.lines("u16")[-1]
    u16.status({"RG": None, "RGX": "连续 3 案出错"})
    u16.run("2026-11-09 13:30:00 +0800")
    second = u16.read("batch.log").splitlines()[1]
    assert second.startswith("full RG|")
    assert any(" ALERT " in x and "RGX" in x for x in u16.lines("u16"))
    u16.status({"RG": None})                        # 之后 RGX 不在 runner_state：仍然不带上，仍然告警
    u16.run("2026-11-09 14:30:00 +0800")
    third = u16.read("batch.log").splitlines()[2]
    assert third.startswith("full RG|")


def test_u16_failed_restart_does_not_use_up_the_error_restart(u16):
    u16.status({"RC": "连续 3 案出错"})
    (u16.fake / "batch_fails").touch()
    u16.run(MON_NOON)
    assert " ALERT " in u16.lines("u16")[-1]
    (u16.fake / "batch_fails").unlink()
    u16.run("2026-11-09 13:30:00 +0800")
    assert u16.read("batch.log").splitlines()[1].startswith("full RC|")


@pytest.mark.parametrize("reason", ["证书校验失败，全部停止：x", "lake_pit 快照不对，全部停止：y", "试跑 2 案完成", "以后新增的原因"])
def test_u16_tls_snapshot_or_unknown_reason_alerts_without_restart(u16, reason):
    u16.status({"RC": reason, "RG": reason, "RGX": reason})
    u16.run(MON_NOON)
    assert u16.read("batch.log") == ""
    assert any(" ALERT " in x for x in u16.lines("u16"))


def test_u16_no_runner_state_does_not_start(u16):
    u16.status({}, state=False)
    u16.run(MON_NOON)
    assert u16.read("batch.log") == ""


def test_u16_crash_loop_is_capped_per_day(u16):
    u16.status({"RC": None, "RG": None, "RGX": None})
    for h in ("12", "13", "14", "15"):
        u16.run(f"2026-11-09 {h}:30:00 +0800")
    assert len(u16.read("batch.log").splitlines()) == 3
    assert " ALERT " in u16.lines("u16")[-1]


def test_u16_bad_status_alerts(u16):
    (u16.fake / "status.json").write_text("not json", encoding="utf-8")
    u16.run(MON_NOON)
    assert u16.read("batch.log") == ""
    assert " ALERT " in u16.lines("u16")[-1]


# ---------------------------------------------------------------- 4 lake_pit
@pytest.fixture
def lp(wd):
    wd.done("2026-11-06")
    wd.staging()
    return wd


def test_lakepit_resumes_with_documented_command(lp):
    lp.run(MON_NOON)
    cmd = lp.read("capped.log")
    assert cmd.startswith("beta2-lakepit 1800M cd ")
    assert f"scripts/v2/refresh_lake_pit.py --data-root {lp.root} --date 20261101" in cmd
    assert "--note 'watchdog resume" in cmd


def test_lakepit_stop_file_blocks(wd):
    wd.done("2026-11-06")
    wd.staging(stop=True)
    wd.run(MON_NOON)
    assert wd.read("capped.log") == ""
    assert " skip " in wd.lines("lakepit")[0]


def test_lakepit_unit_running_blocks(lp):
    lp.units({"qm-u16-t054ext": "active", "qm-beta2-lakepit": "active"})
    lp.run(MON_NOON)
    assert lp.read("capped.log") == ""


def test_lakepit_published_is_done(lp):
    (lp.snaps / "20261101").mkdir()
    lp.run(MON_NOON)
    assert lp.read("capped.log") == ""
    assert "published" in lp.lines("lakepit")[0]


def test_lakepit_no_staging_does_nothing(wd):
    wd.done("2026-11-06")
    wd.run(MON_NOON)
    assert wd.read("capped.log") == ""


def test_lakepit_waits_for_production_unit(lp):
    lp.units({"qm-u16-t054ext": "active", "qm-daily-20261106": "active"})
    lp.run(MON_NOON)
    assert lp.read("capped.log") == ""
    assert " hold " in lp.lines("lakepit")[0]


def test_lakepit_waits_when_prod_started_same_round(lp):
    lp.last_end("2026-11-05")
    (lp.logs / "20261106/status").write_text("x\n", encoding="utf-8")
    lp.run(MON_NOON)
    assert "qm-wd-prod-20261106" in lp.read("systemd_run.log")
    assert lp.read("capped.log") == ""


@pytest.mark.parametrize("rc", ["4", "5"])
def test_lakepit_tls_or_integrity_rc_alerts(lp, rc):
    (lp.capd / "beta2-lakepit.rc").write_text(rc + "\n", encoding="utf-8")
    lp.run(MON_NOON)
    assert lp.read("capped.log") == ""
    assert " ALERT " in lp.lines("lakepit")[0]


@pytest.mark.parametrize("rc", ["3", "7"])
def test_lakepit_resumable_rc(lp, rc):
    (lp.capd / "beta2-lakepit.rc").write_text(rc + "\n", encoding="utf-8")
    lp.run(MON_NOON)
    assert lp.read("capped.log") != ""


def test_lakepit_keeps_copies_of_log_and_rc(lp):
    """capped.sh 启动时删 rc、覆盖 log：先留副本。"""
    (lp.capd / "beta2-lakepit.rc").write_text("7\n", encoding="utf-8")
    (lp.capd / "beta2-lakepit.log").write_text("old\n", encoding="utf-8")
    lp.run(MON_NOON)
    assert [p.read_text() for p in lp.capd.glob("beta2-lakepit.log.bak_*")] == ["old\n"]
    assert [p.read_text() for p in lp.capd.glob("beta2-lakepit.rc.bak_*")] == ["7\n"]


def test_lakepit_retry_limit(lp):
    for h in ("12", "13", "14", "15"):
        lp.run(f"2026-11-09 {h}:30:00 +0800")
    assert len(lp.read("capped.log").splitlines()) == 3
    assert " ALERT " in lp.lines("lakepit")[-1]


# ---------------------------------------------------------------- 整轮
def everything_due(wd):
    wd.done("2026-11-05", covered=False)
    wd.units({})
    wd.status({"RC": None, "RG": None, "RGX": None})
    wd.staging()


def snapshot(root: Path):
    return sorted((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in root.rglob("*") if p.is_file())


def test_dry_run_prints_plan_and_changes_nothing(wd):
    everything_due(wd)
    before = snapshot(wd.logs), snapshot(wd.capd)
    r = wd.run(MON_NOON, "--dry-run")
    assert (snapshot(wd.logs), snapshot(wd.capd)) == before
    assert not (wd.logs / "watchdog_state").exists() and not (wd.logs / "watchdog.log").exists()
    for f in ("systemd_run.log", "batch.log", "capped.log"):
        assert wd.read(f) == ""
    out = r.stdout
    assert "wd prod WOULD_START" in out and "END_OVERRIDE=2026-11-06" in out
    assert "wd u16 WOULD_START t054_ext_batch.sh full RC,RG,RGX" in out
    assert "wd lakepit hold" in out                  # 计划里生产会起，lake_pit 让路


def test_dry_run_downstream_and_lakepit_plan(wd):
    wd.done("2026-11-06", covered=False)
    wd.units({})
    wd.status({"RC": "软上限：x", "RG": None, "RGX": None})
    wd.staging()
    r = wd.run(MON_NOON, "--dry-run")
    out = r.stdout
    assert "wd v2 WOULD_START" in out and "wd regime WOULD_START" in out
    assert "wd lakepit WOULD_START" in out and "full RG,RGX" in out


def test_each_step_writes_a_line(wd):
    wd.done("2026-11-06")
    wd.run(MON_NOON)
    for step in ("prod", "v2", "regime", "u16", "lakepit"):
        assert len(wd.lines(step)) == 1


def test_rerun_is_idempotent(wd):
    everything_due(wd)
    wd.run(MON_NOON)
    wd.units({"qm-u16-t054ext": "active", "qm-wd-prod-20261106": "active", "qm-beta2-lakepit": "active"})
    first = wd.read("systemd_run.log"), wd.read("batch.log"), wd.read("capped.log")
    wd.run(MON_NOON)
    assert (wd.read("systemd_run.log"), wd.read("batch.log"), wd.read("capped.log")) == first


def test_pause_file_stops_everything(wd):
    everything_due(wd)
    (wd.logs / "watchdog.pause").touch()
    wd.run(MON_NOON)
    for f in ("systemd_run.log", "batch.log", "capped.log"):
        assert wd.read(f) == ""
    assert "paused" in wd.lines("round")[0]


def test_user_bus_down_touches_nothing(wd):
    """连不上用户总线时 is-active 看起来就是"不在运行"：绝不能据此重启。"""
    everything_due(wd)
    (wd.fake / "nobus").touch()
    wd.run(MON_NOON)
    for f in ("systemd_run.log", "batch.log", "capped.log"):
        assert wd.read(f) == ""
    assert " ALERT " in wd.lines("round")[0]


def test_overlapping_round_exits(wd):
    everything_due(wd)
    (wd.logs / "watchdog_state").mkdir()
    with open(wd.logs / "watchdog_state/watchdog.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        wd.run(MON_NOON)
    assert wd.read("batch.log") == ""
    assert "another round" in wd.lines("round")[0]


def test_bad_argument_is_usage_error(wd):
    assert wd.run(MON_NOON, "--bogus", check=False).returncode == 2


def test_script_stays_inside_its_limits():
    """不改 crontab、不删除、不碰 DeepSeek、不关证书校验：脚本里没有这些命令。"""
    code = "\n".join(x for x in SCRIPT.read_text(encoding="utf-8").splitlines() if not x.lstrip().startswith("#"))
    low = code.lower()
    for bad in ("crontab", "deepseek", "verify=false", "--insecure", "rm -", "unlink(", "rmdir", "systemctl --user stop",
                "systemctl --user restart", "systemctl --user kill"):
        assert bad not in low, bad
