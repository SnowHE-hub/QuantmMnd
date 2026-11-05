"""scripts/v2/v2_watchdog.sh 的离线测试：假 systemctl / systemd-run / date + 临时目录，不碰真实单元和网络。

假 date 把"现在"固定为 FAKE_NOW，时区照常按 TZ 换算；cron 的本地时区固定 Australia/Sydney（AEDT，比北京早 3 小时）。
"""
import fcntl
import json
import os
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta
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
  show-environment) [ -e "$FAKE/showenv_hangs" ] && exec sleep 20; [ -e "$FAKE/nobus" ] && exit 1; exit 0;;
  is-active)
    [ -e "$FAKE/isactive_hangs" ] && exec sleep 20
    [ -e "$FAKE/isactive_broken" ] && exit 1                 # 真实的总线错误：stdout 没有内容，rc=1
    if [ "$1" = qm-beta2-lakepit ] && [ -e "$FAKE/lp_started" ]; then /bin/rm "$FAKE/lp_started"; echo active; exit 0; fi   # 刚起：这一次 active，下一轮已结束
    s=$(awk -v u="$1" '$1==u {print $2}' "$FAKE/units.txt"); echo "${s:-inactive}"; [ "$s" = active ];;
  list-units)
    [ -e "$FAKE/listunits_broken" ] && exit 1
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
  status)
    [ -e "$FAKE/status_hangs" ] && exec sleep 20
    echo "unit: inactive"; cat "$FAKE/status.json"
    [ -e "$FAKE/stop_during_status" ] && touch "$FAKE_U16_OUT/STOP"
    exit 0;;
  full) echo "full $2|$3" >> "$FAKE/batch.log"; [ -e "$FAKE/batch_fails" ] && { echo boom >&2; exit 1; }; echo started;;
esac
"""
FAKE_CAPPED = """#!/bin/bash
echo "$*" >> "$FAKE/capped.log"
[ -e "$FAKE/capped_silent" ] && exit 0                       # 退出码 0，但单元没起来
[ -e "$FAKE/capped_fails" ] && { echo "started qm-beta2-lakepit rc=1"; exit 0; }   # 真实 capped.sh：退出码恒 0
touch "$FAKE/lp_started"
echo "started qm-beta2-lakepit rc=0"
"""
FAKE_CURL = """#!/bin/bash
echo "$*" >> "$FAKE/curl.log"
[ -e "$FAKE/net_down" ] && exit 7
[ -e "$FAKE/net_rc" ] && exit "$(cat "$FAKE/net_rc")"
# 真实结果：api.anthropic.com 根路径是 404。curl 不带 -f 时 rc=0，带 -f 时 rc=22
for a; do case "$a" in --fail*|-f*|-[a-zA-Z]*f*) for u; do [ "$u" = https://api.anthropic.com/ ] && exit 22; done;; esac; done
for a; do case "$a" in https://*) grep -qxF "$a" "$FAKE/url_down" 2>/dev/null && exit 28;; esac; done
exit 0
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
        for name, body in (("date", FAKE_DATE), ("systemctl", FAKE_SYSTEMCTL), ("systemd-run", FAKE_RUN), ("curl", FAKE_CURL)):
            (self.bin / name).write_text(body, encoding="utf-8")
            (self.bin / name).chmod(0o755)
        (self.tmp / "batch.sh").write_text(FAKE_BATCH, encoding="utf-8")
        (self.tmp / "capped.sh").write_text(FAKE_CAPPED, encoding="utf-8")
        write_cal(self.lake / "trade_cal_sse.parquet", [d for d in open_days() if d <= date(2026, 10, 30)])   # 只到断档前：真实情况
        write_cal(self.lake / "trade_cal_sse_future.parquet", open_days())
        self.units({"qm-u16-t054ext": "active"})        # 缺省：U16 在跑，不干扰其它步骤
        self.prod_lock = self.tmp / "qm_daily_shadow.lock"
        self.prod_lock.touch()
        self.script = SCRIPT
        self.state = self.logs / "watchdog_state"
        self.boot_id, self.init_start = "boot-now", 195
        self.write_boot()

    def write_boot(self):
        (self.fake / "boot_id").write_text(self.boot_id + "\n", encoding="utf-8")
        fields = ["S"] + ["0"] * 18 + [str(self.init_start)] + ["0"] * 5      # 真实 /proc/1/stat 第 22 字段是启动时刻
        (self.fake / "init_stat").write_text("1 (systemd) " + " ".join(fields) + "\n", encoding="utf-8")

    @property
    def boot_key(self):
        return f"{self.boot_id}:{self.init_start}"

    def reboot(self, kind="windows"):
        """windows：Windows 重启或 wsl --shutdown，内核换了；terminate：wsl --terminate，内核不换、boot_id 不变，只有 pid 1 是新的。"""
        if kind == "windows":
            self.boot_id += "x"
        self.init_start += 1000
        self.write_boot()

    def seed_boot(self, key="boot-old:195", event="running"):
        """值班上一次见到单元在跑时记下的开机标识。缺省是别的开机：这一轮看起来是重启之后。"""
        self.state.mkdir(exist_ok=True)
        with open(self.state / "u16_boot.tsv", "a", encoding="utf-8") as f:
            f.write(f"1\t{key}\t{event}\n")

    def boot_events(self):
        p = self.state / "u16_boot.tsv"
        return [x.split("\t")[1:] for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []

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

    def status(self, arms, stop_file=False, state=True, mode="full"):
        """arms：{臂: 停止原因 或 None}；只出现在 runner_state 里的臂（不在 arms 里的不写）。"""
        doc = {"arms": {a: {"done": 1} for a in ("RC", "RG", "RGX")},
               "runner_state": {"mode": mode, "arms": {k: {"done": 1, "ran": 1, "stopped": v} for k, v in arms.items()}} if state else None,
               "stop_file": stop_file}
        (self.fake / "status.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    def staging(self, stop=False):
        d = self.snaps / ".staging_20261101"
        d.mkdir(exist_ok=True)
        if stop:
            (d / "STOP").touch()
        return d

    def run(self, now, *args, check=True, env=None):
        env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": str(self.tmp), "FAKE": str(self.fake), "FAKE_NOW": now,
               "TZ": "Australia/Sydney", "XDG_RUNTIME_DIR": "/run/user/1000",
               "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus", "QM_HEAVY_LOCK": "/home/lenovo/c3_scratch/heavy.lock",
               "QM_PY": sys.executable, "QM_PROD_LOG_DIR": str(self.logs), "QM_LOCK_DIR": str(self.locks),
               "WD_CAPPED_LOG_DIR": str(self.capd), "WD_CAPPED": str(self.tmp / "capped.sh"), "WD_DATA_ROOT": str(self.root),
               "WD_U16_BATCH": str(self.tmp / "batch.sh"), "WD_PROD_LOCK": str(self.prod_lock),
               "WD_PROD_SH": "/fake/cron_daily_shadow.sh", "WD_V2_SH": str(self.tmp / "v2.sh"), "WD_REGIME_SH": str(self.tmp / "regime.sh"),
               "WD_BOOT_ID_FILE": str(self.fake / "boot_id"), "WD_INIT_STAT_FILE": str(self.fake / "init_stat"),
               "FAKE_U16_OUT": str(self.out / "u16_t054"), **(env or {})}
        r = subprocess.run(["bash", str(self.script), *args], env=env, capture_output=True, text=True, timeout=60)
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
    wd.seed_boot()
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
    assert " ALERT " in wd.lines("prod")[-2] and "今天已试 3 次" in wd.lines("prod")[-2]
    assert " repeat " in wd.lines("prod")[-1] and "今天已试 3 次" in wd.lines("prod")[-1]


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
    wd.seed_boot()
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
    assert not any(" ALERT " in x for x in u16.lines("u16"))     # 这些是正常结束，不要人看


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
    u16.reboot()
    u16.run("2026-11-09 13:30:00 +0800")
    assert u16.read("batch.log").splitlines()[1].startswith("full RG,RGX|")
    assert "RC=finished" in u16.lines("u16")[-1]        # 第二轮靠 u16_arm_holds.tsv 才知道 RC 为什么不带上
    assert (u16.state / "u16_arm_holds.tsv").read_text(encoding="utf-8").startswith("RC\tterm\t")


def test_u16_arm_unknown_to_both_records_is_not_started(u16):
    u16.status({"RC": None})
    u16.run(MON_NOON)
    assert u16.read("batch.log").startswith("full RC|")


def test_u16_runner_state_wins_over_old_hold(u16):
    """人工重新放开这个臂（runner_state 里又有它、没停止原因）：按 runner_state。"""
    u16.status({"RC": "软上限：x", "RG": None, "RGX": None})
    u16.run(MON_NOON)
    u16.status({"RC": None, "RG": None, "RGX": None})
    u16.reboot()
    u16.run("2026-11-09 13:30:00 +0800")
    assert u16.read("batch.log").splitlines()[1].startswith("full RC,RG,RGX|")


def test_u16_error_arm_restarts_once_then_alerts(u16):
    u16.status({"RC": "软上限：x", "RG": None, "RGX": "连续 3 案出错"})
    u16.run(MON_NOON)
    assert u16.read("batch.log").startswith("full RG,RGX|")
    assert "restart-once" in u16.lines("u16")[-1]
    u16.status({"RG": None, "RGX": "连续 3 案出错"})
    u16.reboot()
    u16.run("2026-11-09 13:30:00 +0800")
    second = u16.read("batch.log").splitlines()[1]
    assert second.startswith("full RG|")
    assert any(" ALERT " in x and "RGX" in x for x in u16.lines("u16"))
    u16.status({"RG": None})                        # 之后 RGX 不在 runner_state：仍然不带上，仍然告警
    u16.reboot()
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
    for h in ("12", "13", "14", "15"):                  # 每轮之前都重启过：开机判断放行，只剩重试闸门
        u16.run(f"2026-11-09 {h}:30:00 +0800")
        u16.reboot()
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
    wd.seed_boot()


def snapshot(root: Path):
    return sorted((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in root.rglob("*") if p.is_file())


def test_dry_run_prints_plan_and_changes_nothing(wd):
    everything_due(wd)
    before = snapshot(wd.logs), snapshot(wd.capd)
    r = wd.run(MON_NOON, "--dry-run")
    assert (snapshot(wd.logs), snapshot(wd.capd)) == before
    assert not (wd.logs / "watchdog.log").exists()
    assert sorted(p.name for p in wd.state.iterdir()) == ["u16_boot.tsv"]      # 只有夹具放的那一个：没有心跳、尝试记录、去重记录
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
    wd.seed_boot()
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
    wd.state.mkdir(exist_ok=True)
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


# ---------------------------------------------------------------- Judge WATCHDOG.md：覆盖缺口
AEST_TUE_EVENING = "2026-09-15 20:30:00 +0800"      # 周二，悉尼 22:30（AEST，比北京早 2 小时）


def test_aest_e_today_waits_for_cron_at_local_2230(wd):
    """AEST 时北京 20:00 = 悉尼 22:00：让路的起点要早于 23:00。AEDT 的用例测不到这一点。"""
    wd.done("2026-09-14")
    wd.run(AEST_TUE_EVENING)
    assert wd.read("systemd_run.log") == ""
    assert " hold " in wd.lines("prod")[0] and "E is today" in wd.lines("prod")[0]


def test_aest_e_today_starts_after_cron_window_if_cron_missed(wd):
    wd.done("2026-09-14")
    wd.run("2026-09-15 22:50:00 +0800")             # 悉尼 09-16 00:50（AEST）
    assert "--setenv=END_OVERRIDE=2026-09-15" in wd.read("systemd_run.log")


def test_downstream_waits_for_cron_slots_on_saturday(wd):
    wd.done("2026-11-06", covered=False)            # 周六 05:00 悉尼：周五的数据，07:30、07:45 的 cron 还没到
    wd.run("2026-11-07 02:00:00 +0800")
    assert wd.read("systemd_run.log") == ""
    assert " hold " in wd.lines("v2")[0] and " hold " in wd.lines("regime")[0]


def test_u16_stop_file_is_checked_before_anything_else(wd):
    """人工 stop 之后：STOP 是预期状态。不调 status，不写 ALERT，也不能被记成“这次开机里异常停止”。"""
    wd.done("2026-11-06")
    wd.units({})
    wd.seed_boot(wd.boot_key)
    wd.status({"RC": "收到停止请求（两案之间退出，没有在途调用）"})
    (wd.out / "u16_t054/STOP").touch()
    wd.run(MON_NOON)
    assert " skip " in wd.lines("u16")[0] and len(wd.lines("u16")) == 1
    assert wd.boot_events() == [["boot-old:195".replace("boot-old", "boot-now"), "running"]]


def test_u16_stop_file_seen_only_through_status_blocks(u16):
    """第二道保护：文件检查没看到（比如路径不同），status 报 stop_file 也不能起。"""
    u16.status({"RC": None, "RG": None, "RGX": None}, stop_file=True)
    u16.run(MON_NOON)
    assert u16.read("batch.log") == ""
    assert "stop_file in status" in u16.lines("u16")[0]


def test_u16_blocked_arm_stays_alerted_after_subset_restart(u16):
    """hold_arm 的记录：子集启动后 runner_state 没有 RC，靠记录继续告警，不降成 absent。"""
    u16.status({"RC": "证书校验失败，全部停止：x", "RG": None, "RGX": None})
    u16.run(MON_NOON)
    u16.status({"RG": None, "RGX": None})
    u16.reboot()
    u16.run("2026-11-09 13:30:00 +0800")
    assert u16.read("batch.log").splitlines()[1].startswith("full RG,RGX|")
    assert (u16.state / "u16_arm_holds.tsv").read_text(encoding="utf-8").startswith("RC\tblock\t")
    assert not any("RC=absent" in x for x in u16.lines("u16"))
    assert any("RC(" in x and " repeat " in x for x in u16.lines("u16"))


# ---------------------------------------------------------------- B1 生产优先于 lake_pit
def test_lakepit_skips_while_production_owed_in_backoff(lp):
    """复现 Judge 的场景：生产失败退避中（E > last_end，单元不在跑），这时起 lake_pit，下一次重试就撞车。"""
    lp.last_end("2026-11-04")
    (lp.logs / "20261106/status").write_text("x\n", encoding="utf-8")
    lp.run("2026-11-06 12:00:00 +0800")
    assert "qm-wd-prod" in lp.read("systemd_run.log") and lp.read("capped.log") == ""
    lp.run("2026-11-06 12:30:00 +0800")             # 生产已失败退出，退避中
    assert " hold " in lp.lines("prod")[-1]
    assert lp.read("capped.log") == ""
    assert " skip " in lp.lines("lakepit")[-1] and "生产欠账" in lp.lines("lakepit")[-1]


def test_lakepit_skips_while_production_waits_for_cron(lp):
    lp.last_end("2026-11-05")
    (lp.logs / "20261106/status").write_text("x\n", encoding="utf-8")
    lp.run("2026-11-06 20:30:00 +0800")             # E=今天，等 00:30 的 cron：生产不在跑
    assert " hold " in lp.lines("prod")[0]
    assert lp.read("capped.log") == "" and "E=2026-11-06" in lp.lines("lakepit")[0]


def test_lakepit_stays_held_after_production_tries_are_used_up(lp):
    """当天额度用完也不放开：第二天闸门重置，生产还要重试。生产那边有 ALERT。"""
    lp.last_end("2026-11-04")
    (lp.logs / "20261106/status").write_text("x\n", encoding="utf-8")
    for h in ("09", "10", "11", "12"):
        lp.run(f"2026-11-06 {h}:30:00 +0800")
    assert any("今天已试 3 次" in x for x in lp.lines("prod"))
    assert lp.read("capped.log") == ""


@pytest.mark.parametrize("bad", ["last_end", "calendar"])
def test_lakepit_skips_when_it_cannot_tell_whether_production_is_owed(lp, bad):
    if bad == "last_end":
        (lp.logs / "last_end").write_text("garbage\n", encoding="utf-8")
    else:
        (lp.lake / "trade_cal_sse.parquet").unlink()
        (lp.lake / "trade_cal_sse_future.parquet").unlink()
    lp.run(MON_NOON)
    assert lp.read("capped.log") == ""
    assert " skip " in lp.lines("lakepit")[0]


def test_lakepit_not_held_by_all_done_with_stale_last_end(lp):
    """生产做完了，只是 last_end 没更新：prod 不会再起，不算欠账。"""
    lp.last_end("2026-11-05")
    lp.run(MON_NOON)
    assert " ALERT " in lp.lines("prod")[0]
    assert lp.read("capped.log") != ""


def test_prod_start_while_lakepit_unit_runs_alerts(wd):
    wd.done("2026-11-04")
    wd.units({"qm-u16-t054ext": "active", "qm-beta2-lakepit": "active"})
    wd.run(FRI_NOON)
    assert "qm-wd-prod-20261105" in wd.read("systemd_run.log")      # 生产优先，照起
    assert any(" ALERT " in x and "lake_pit 在运行" in x and "qm-beta2-lakepit" in x for x in wd.lines("prod"))


def test_prod_start_while_renamed_lakepit_process_runs_alerts(wd):
    wd.done("2026-11-04")
    with fake_refresh_process(wd.root):
        wd.run(FRI_NOON)
    assert any(" ALERT " in x and "lake_pit 在运行" in x and "process" in x for x in wd.lines("prod"))


def test_prod_start_without_lakepit_has_no_alert(wd):
    wd.done("2026-11-04")
    wd.run(FRI_NOON)
    assert not any(" ALERT " in x for x in wd.lines("prod"))


def test_dry_run_flags_lakepit_too(wd):
    wd.done("2026-11-04")
    wd.units({"qm-u16-t054ext": "active", "qm-beta2-lakepit": "active"})
    r = wd.run(FRI_NOON, "--dry-run")
    assert "wd prod WOULD_START" in r.stdout and "wd prod ALERT" in r.stdout


# ---------------------------------------------------------------- B2 重试闸门：读写失败不放行
def due_for(wd, key):
    """让 key 这一步到了该起的时候；返回判断它有没有起的函数。"""
    wd.done("2026-11-06", covered=False)
    if key == "prod":
        wd.last_end("2026-11-05")
        (wd.logs / "20261106/status").unlink()
        return lambda: wd.read("systemd_run.log").count("qm-wd-prod")
    if key in ("v2", "regime"):
        wd.cover_v2("2026-11-06") if key == "regime" else wd.cover_regime("2026-11-06")
        return lambda: wd.read("systemd_run.log").count(f"qm-wd-{key}-")
    wd.cover_v2("2026-11-06")
    wd.cover_regime("2026-11-06")
    if key == "u16":
        wd.units({})
        wd.status({"RC": None, "RG": None, "RGX": None})
        wd.seed_boot()
        return lambda: len(wd.read("batch.log").splitlines())
    wd.staging()
    return lambda: len(wd.read("capped.log").splitlines())


STEPS = ["prod", "v2", "regime", "u16", "lakepit"]


@pytest.mark.parametrize("key", STEPS)
def test_gate_unreadable_means_no_start(wd, key):
    started = due_for(wd, key)
    wd.state.mkdir(exist_ok=True)
    (wd.state / f"attempts_{key}.tsv").mkdir()      # 换成目录：读写都失败
    for m in ("00", "15", "30", "45"):
        wd.run(f"2026-11-09 12:{m}:00 +0800")
    assert started() == 0
    assert any(" ALERT " in x and "重试记录读不出来" in x for x in wd.lines(key))


@pytest.mark.skipif(os.geteuid() == 0, reason="root 不受文件权限限制")
@pytest.mark.parametrize("key", STEPS)
def test_gate_permission_denied_on_read_means_no_start(wd, key):
    started = due_for(wd, key)
    wd.state.mkdir(exist_ok=True)
    f = wd.state / f"attempts_{key}.tsv"
    f.touch()
    f.chmod(0o000)
    wd.run(MON_NOON)
    f.chmod(0o644)
    assert started() == 0
    assert any(" ALERT " in x and "重试记录读不出来" in x for x in wd.lines(key))


@pytest.mark.skipif(os.geteuid() == 0, reason="root 不受文件权限限制")
@pytest.mark.parametrize("key", STEPS)
def test_gate_write_failure_gives_up_the_start(wd, key):
    """能读、写不进去（磁盘满、权限错）：闸门记不下这一次，起了就会每 15 分钟起一次。"""
    started = due_for(wd, key)
    wd.state.mkdir(exist_ok=True)
    f = wd.state / f"attempts_{key}.tsv"
    f.touch()
    f.chmod(0o444)
    for m in ("00", "15", "30", "45"):
        wd.run(f"2026-11-09 12:{m}:00 +0800")
    f.chmod(0o644)
    assert started() == 0
    assert any(" ALERT " in x and "重试记录写不进去" in x for x in wd.lines(key))


def test_gate_dangling_symlink_is_not_a_clean_slate(wd):
    started = due_for(wd, "prod")
    wd.state.mkdir(exist_ok=True)
    (wd.state / "attempts_prod.tsv").symlink_to(wd.tmp / "gone/attempts.tsv")
    wd.run(MON_NOON)
    assert started() == 0
    assert any(" ALERT " in x and "重试记录读不出来" in x for x in wd.lines("prod"))     # 在闸门就挡住，不是靠后面写失败


# ---------------------------------------------------------------- B3 stop-now 与开机记录
def batch_copy(tmp, out):
    src = (REPO / "scripts/v2/t054_ext_batch.sh").read_text(encoding="utf-8")
    line = "OUTD=/home/lenovo/projects/quantmind/data/line_a_v2/v2/u16_t054"
    assert line in src
    p = tmp / "scripts/v2/batch.sh"
    p.parent.mkdir(parents=True)
    p.write_text(src.replace(line, f"OUTD={out}"), encoding="utf-8")
    b = tmp / "bin"
    b.mkdir()
    (b / "systemctl").write_text(f'''#!/bin/bash
echo "$* stopfile=$([ -e {out}/STOP ] && echo yes || echo no)" >> {tmp}/ctl.log
''', encoding="utf-8")
    (b / "systemctl").chmod(0o755)
    return p, {**os.environ, "PATH": f"{b}:{os.environ['PATH']}"}


def test_stop_now_writes_stop_before_stopping_the_unit(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    p, env = batch_copy(tmp_path, out)
    r = subprocess.run(["bash", str(p), "stop-now"], env=env, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert (out / "STOP").exists()
    assert (tmp_path / "ctl.log").read_text(encoding="utf-8").strip() == "--user stop qm-u16-t054ext stopfile=yes"


def test_stop_now_still_stops_when_stop_file_cannot_be_written(tmp_path):
    out = tmp_path / "missing-dir"
    p, env = batch_copy(tmp_path, out)
    r = subprocess.run(["bash", str(p), "stop-now"], env=env, capture_output=True, text=True, timeout=30)
    assert "stop qm-u16-t054ext" in (tmp_path / "ctl.log").read_text(encoding="utf-8")
    assert "警告" in r.stderr


def test_stop_now_is_followed_by_no_resume(u16):
    """接起来看：stop-now 留下 STOP，下一轮值班不动。"""
    (u16.out / "u16_t054/STOP").touch()
    u16.status({"RC": "收到停止请求（两案之间退出，没有在途调用）"})
    u16.reboot()
    u16.run(MON_NOON)
    assert u16.read("batch.log") == ""


SIGTERM = "收到停止请求（两案之间退出，没有在途调用）"


@pytest.mark.parametrize("reason", [SIGTERM, None])
def test_u16_resumes_after_windows_reboot(wd, reason):
    wd.done("2026-11-06")
    wd.units({})
    wd.status({"RC": reason, "RG": reason, "RGX": reason})
    wd.seed_boot(wd.boot_key)
    wd.reboot()
    wd.run(MON_NOON)
    assert "full RC,RG,RGX" in wd.read("batch.log")
    assert wd.boot_events()[-1] == [wd.boot_key, "started"]


def test_u16_resumes_after_wsl_only_restart_where_boot_id_stays(wd):
    """wsl --terminate：内核不换，boot_id 相同，只有 pid 1 是新的。"""
    wd.done("2026-11-06")
    wd.units({})
    wd.status({"RC": SIGTERM, "RG": SIGTERM, "RGX": SIGTERM})
    wd.seed_boot(wd.boot_key)
    wd.reboot("terminate")
    assert wd.boot_id == "boot-now"
    wd.run(MON_NOON)
    assert "full RC,RG,RGX" in wd.read("batch.log")


@pytest.mark.parametrize("reason", [SIGTERM, None])
def test_u16_same_boot_stop_is_not_resumed(wd, reason):
    """裸 systemctl stop 或被杀：同一次开机，不续跑，写一条要人看的。"""
    wd.done("2026-11-06")
    wd.units({})
    wd.status({"RC": reason, "RG": reason, "RGX": reason})
    wd.seed_boot(wd.boot_key)
    wd.run(MON_NOON)
    assert wd.read("batch.log") == "" and wd.read("curl.log") == ""
    assert any(" ALERT " in x and "机器没有重启过" in x for x in wd.lines("u16"))
    assert wd.boot_events()[-1] == [wd.boot_key, "held"]


def test_u16_same_boot_stop_survives_a_later_reboot(wd):
    """人工停下之后过几天 Windows 更新重启，不能自己回来。"""
    wd.done("2026-11-06")
    wd.units({})
    wd.status({"RC": SIGTERM, "RG": SIGTERM, "RGX": SIGTERM})
    wd.seed_boot(wd.boot_key)
    wd.run(MON_NOON)
    wd.reboot()
    wd.run("2026-11-09 13:30:00 +0800")
    assert wd.read("batch.log") == ""
    assert " ALERT " in wd.lines("u16")[-1] or " repeat " in wd.lines("u16")[-1]


def test_u16_manual_start_clears_the_hold(wd):
    wd.done("2026-11-06")
    wd.units({})
    wd.status({"RC": SIGTERM, "RG": SIGTERM, "RGX": SIGTERM})
    wd.seed_boot(wd.boot_key)
    wd.run(MON_NOON)
    wd.units({"qm-u16-t054ext": "active"})          # 人工 full
    wd.run("2026-11-09 12:15:00 +0800")
    assert wd.boot_events()[-1] == [wd.boot_key, "running"]
    wd.units({})
    wd.reboot()
    wd.run("2026-11-09 13:30:00 +0800")
    assert "full RC,RG,RGX" in wd.read("batch.log")


def test_u16_boot_record_written_when_unit_seen_running(wd):
    wd.done("2026-11-06")
    wd.run(MON_NOON)
    wd.run("2026-11-09 12:15:00 +0800")
    assert wd.boot_events() == [[wd.boot_key, "running"]]   # 只追加，没变化不重复写


def test_u16_boot_id_changes_only_seen_through_recorded_key(wd):
    """重启后单元被人工起来，又在这次开机里被停：标识已更新，不算重启。"""
    wd.done("2026-11-06")
    wd.seed_boot()
    wd.run(MON_NOON)
    wd.units({})
    wd.status({"RC": SIGTERM, "RG": SIGTERM, "RGX": SIGTERM})
    wd.run("2026-11-09 12:15:00 +0800")
    assert wd.read("batch.log") == ""


@pytest.mark.parametrize("reason", [SIGTERM, None])
def test_u16_no_boot_record_defaults_to_not_resuming(wd, reason):
    wd.done("2026-11-06")
    wd.units({})
    wd.status({"RC": reason, "RG": reason, "RGX": reason})
    wd.run(MON_NOON)
    assert wd.read("batch.log") == ""
    assert any(" ALERT " in x and "没有开机记录" in x for x in wd.lines("u16"))


@pytest.mark.parametrize("broken", ["record_dir", "record_garbage", "boot_id_missing", "init_stat_missing"])
def test_u16_unreadable_boot_facts_do_not_resume(wd, broken):
    wd.done("2026-11-06")
    wd.units({})
    wd.status({"RC": SIGTERM, "RG": SIGTERM, "RGX": SIGTERM})
    wd.state.mkdir()
    if broken == "record_dir":
        (wd.state / "u16_boot.tsv").mkdir()
    elif broken == "record_garbage":
        (wd.state / "u16_boot.tsv").write_text("half a line\n", encoding="utf-8")
    else:
        wd.seed_boot()
        (wd.fake / ("boot_id" if broken == "boot_id_missing" else "init_stat")).unlink()
    wd.run(MON_NOON)
    assert wd.read("batch.log") == ""
    assert any(" ALERT " in x and "读不出来" in x for x in wd.lines("u16"))


def test_u16_error_arm_is_not_restarted_alongside_a_same_boot_stop(wd):
    """人工停单元时，早先连续出错停下的臂不能趁机被重启。"""
    wd.done("2026-11-06")
    wd.units({})
    wd.status({"RC": SIGTERM, "RG": "连续 3 案出错", "RGX": SIGTERM})
    wd.seed_boot(wd.boot_key)
    wd.run(MON_NOON)
    assert wd.read("batch.log") == ""
    assert not (wd.state / "u16_error_restarts.tsv").exists()


def test_u16_error_only_arms_do_not_need_a_reboot(wd):
    """全部臂都是连续出错：不是人工停的，还是只重启一次，不看开机记录。"""
    wd.done("2026-11-06")
    wd.units({})
    wd.status({"RC": "连续 3 案出错"})
    wd.seed_boot(wd.boot_key)
    wd.run(MON_NOON)
    assert wd.read("batch.log").startswith("full RC|")


def test_u16_resume_records_this_boot_so_a_bare_stop_right_after_is_caught(wd):
    """值班续跑后、下一轮看到单元在跑之前被裸 stop：记录已经是这次开机，不再续跑。"""
    wd.done("2026-11-06")
    wd.units({})
    wd.status({"RC": SIGTERM, "RG": SIGTERM, "RGX": SIGTERM})
    wd.seed_boot()
    wd.run(MON_NOON)
    wd.run("2026-11-09 13:30:00 +0800")
    assert len(wd.read("batch.log").splitlines()) == 1


def test_u16_failed_resume_does_not_use_up_the_reboot(u16):
    u16.status({"RC": SIGTERM, "RG": SIGTERM, "RGX": SIGTERM})
    (u16.fake / "batch_fails").touch()
    u16.run(MON_NOON)
    (u16.fake / "batch_fails").unlink()
    u16.run("2026-11-09 13:30:00 +0800")
    assert len(u16.read("batch.log").splitlines()) == 2
    assert " START " in u16.lines("u16")[-1]


@pytest.mark.skipif(os.geteuid() == 0, reason="root 不受文件权限限制")
def test_u16_boot_record_not_writable_gives_up_the_start(u16):
    u16.status({"RC": SIGTERM, "RG": SIGTERM, "RGX": SIGTERM})
    f = u16.state / "u16_boot.tsv"
    f.chmod(0o444)
    u16.run(MON_NOON)
    f.chmod(0o644)
    assert u16.read("batch.log") == ""
    assert any(" ALERT " in x and "开机记录写不进去" in x for x in u16.lines("u16"))


@pytest.mark.skipif(os.geteuid() == 0, reason="root 不受文件权限限制")
def test_u16_error_restart_record_not_writable_gives_up_the_start(u16):
    """记不下一生一次的重启额度，就不能用它。"""
    u16.status({"RC": "连续 3 案出错"})
    f = u16.state / "u16_error_restarts.tsv"
    f.touch()
    f.chmod(0o444)
    u16.run(MON_NOON)
    f.chmod(0o644)
    assert u16.read("batch.log") == ""
    assert any(" ALERT " in x and "重启额度记录写不进去" in x for x in u16.lines("u16"))


@pytest.mark.skipif(os.geteuid() == 0, reason="root 不受文件权限限制")
def test_u16_held_mark_not_writable_is_reported(wd):
    wd.done("2026-11-06")
    wd.units({})
    wd.status({"RC": SIGTERM, "RG": SIGTERM, "RGX": SIGTERM})
    wd.seed_boot(wd.boot_key)
    f = wd.state / "u16_boot.tsv"
    f.chmod(0o444)
    wd.run(MON_NOON)
    f.chmod(0o644)
    assert wd.read("batch.log") == ""
    assert any(" ALERT " in x and "held 没记上" in x for x in wd.lines("u16"))


def test_real_boot_files_are_parsed(wd):
    """真实 /proc 的格式：这台机器上 boot_key 能取到（不写任何真实状态）。"""
    env = {"WD_BOOT_ID_FILE": "/proc/sys/kernel/random/boot_id", "WD_INIT_STAT_FILE": "/proc/1/stat"}
    wd.done("2026-11-06")
    wd.run(MON_NOON, env=env)
    key = wd.boot_events()[0][0]
    boot_id, start = key.rsplit(":", 1)
    assert len(boot_id) == 36 and start.isdigit() and int(start) > 0


# ---------------------------------------------------------------- B4 facts 半途失败
def test_facts_partial_failure_really_skips_downstream(tmp_path):
    """Python 打印了 LATEST_DONE 之后才出错：日志说步骤 1、2 跳过，下游就不能起。"""
    r = tmp_path / "r"
    for rel in ("scripts/v2/v2_watchdog.sh", "configs/v2/pillars.yaml", "configs/v2/regime.yaml", "quantmind/v2/regime_v4/config.yaml"):
        (r / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / rel, r / rel)
    (r / "configs/v2/regime.yaml").write_text("no_rule_version: 1\n", encoding="utf-8")
    (tmp_path / "w").mkdir()
    w = WD(tmp_path / "w")
    w.script = r / "scripts/v2/v2_watchdog.sh"
    w.done("2026-11-06", covered=False)
    w.staging()
    w.run(MON_NOON)
    assert any(" ALERT " in x and "步骤 1、2 跳过" in x for x in w.lines("facts"))
    assert "--run-step" not in w.read("systemd_run.log") and w.read("systemd_run.log") == ""
    assert w.read("capped.log") == ""               # E 也丢了：查不清生产欠不欠账，lake_pit 不起


# ---------------------------------------------------------------- N1 capped.sh 的退出码恒 0
def test_capped_systemd_run_failure_is_reported(lp):
    (lp.fake / "capped_fails").touch()
    lp.run(MON_NOON)
    assert " ALERT " in lp.lines("lakepit")[-1] and "systemd-run rc=1" in lp.lines("lakepit")[-1]


def test_capped_returns_but_unit_is_not_there(lp):
    (lp.fake / "capped_silent").touch()
    lp.run(MON_NOON)
    assert " ALERT " in lp.lines("lakepit")[-1] and "不在运行" in lp.lines("lakepit")[-1]


def test_capped_failure_still_counts_as_a_try(lp):
    (lp.fake / "capped_fails").touch()
    lp.run(MON_NOON)
    assert (lp.state / "attempts_lakepit.tsv").read_text().count("20261101") == 1


def test_capped_unit_that_finished_quickly_is_a_start(lp):
    """单元已经结束：is-active 是 inactive，但 .rc 在。"""
    capped = lp.tmp / "capped.sh"
    capped.write_text(f'''#!/bin/bash
echo "$*" >> "$FAKE/capped.log"
echo 3 > {lp.capd}/beta2-lakepit.rc
echo "started qm-beta2-lakepit rc=0"
''', encoding="utf-8")
    lp.run(MON_NOON)
    assert " START " in lp.lines("lakepit")[-1]


@pytest.mark.skipif(not Path("/home/lenovo/c3_scratch/capped.sh").exists(), reason="没有 capped.sh")
def test_real_capped_script_failure_is_reported(lp):
    src = Path("/home/lenovo/c3_scratch/capped.sh").read_text(encoding="utf-8")
    line = "D=/home/lenovo/t030_scratch/logs/capped"
    assert line in src
    (lp.tmp / "capped.sh").write_text(src.replace(line, f"D={lp.capd}"), encoding="utf-8")
    (lp.fake / "run_fails").touch()
    lp.run(MON_NOON)
    assert " ALERT " in lp.lines("lakepit")[-1] and "systemd-run rc=1" in lp.lines("lakepit")[-1]


# ---------------------------------------------------------------- N2 没有答案不等于不在运行
def test_is_active_no_answer_does_not_start_u16(u16):
    u16.status({"RC": None, "RG": None, "RGX": None})
    (u16.fake / "isactive_broken").touch()
    u16.run(MON_NOON)
    assert u16.read("batch.log") == ""
    assert " ALERT " in u16.lines("u16")[0] and "没有答案" in u16.lines("u16")[0]


def test_is_active_no_answer_does_not_start_lakepit(lp):
    (lp.fake / "isactive_broken").touch()
    lp.run(MON_NOON)
    assert lp.read("capped.log") == ""
    assert " skip " in lp.lines("lakepit")[0] and "unknown" in lp.lines("lakepit")[0]


def test_is_active_no_answer_does_not_start_downstream(wd):
    wd.done("2026-11-06", covered=False)
    (wd.fake / "isactive_broken").touch()
    wd.run(MON_NOON)
    assert wd.read("systemd_run.log") == ""
    assert " ALERT " in wd.lines("v2")[0]


def test_is_active_other_state_counts_as_running(u16):
    u16.units({"qm-u16-t054ext": "reloading"})
    u16.status({"RC": None, "RG": None, "RGX": None})
    u16.run(MON_NOON)
    assert u16.read("batch.log") == ""
    assert "unit reloading" in u16.lines("u16")[0]


def test_list_units_no_answer_does_not_start_production(wd):
    wd.done("2026-11-04")
    wd.units({"qm-u16-t054ext": "active", "qm-daily-20261105": "active"})
    (wd.fake / "listunits_broken").touch()
    wd.run(FRI_NOON)
    assert wd.read("systemd_run.log") == ""
    assert " ALERT " in wd.lines("prod")[0] and "不知道生产在不在跑" in wd.lines("prod")[0]


def test_list_units_no_answer_holds_downstream_and_lakepit(lp):
    lp.done("2026-11-06", covered=False)
    (lp.fake / "listunits_broken").touch()
    lp.run(MON_NOON)
    assert lp.read("systemd_run.log") == "" and lp.read("capped.log") == ""


# ---------------------------------------------------------------- N3 STOP 竞争
def test_stop_written_during_status_is_rechecked(u16):
    u16.status({"RC": None, "RG": None, "RGX": None})
    (u16.fake / "stop_during_status").touch()
    u16.run(MON_NOON)
    assert u16.read("batch.log") == ""
    assert " skip " in u16.lines("u16")[-1] and "status 之后才出现" in u16.lines("u16")[-1]
    assert not (u16.state / "attempts_u16.tsv").exists()    # 不占重试额度


# ---------------------------------------------------------------- N4 超时
def slow_python(wd):
    p = wd.tmp / "slowpy"
    p.write_text("#!/bin/bash\nexec sleep 20\n", encoding="utf-8")
    p.chmod(0o755)
    return str(p)


def test_hung_facts_times_out_with_alert(wd):
    wd.done("2026-11-04")
    t0 = time.time()
    wd.run(FRI_NOON, env={"QM_PY": slow_python(wd), "WD_STEP_TIMEOUT": "1"})
    assert time.time() - t0 < 15
    assert " ALERT " in wd.lines("facts")[0] and "超时" in wd.lines("facts")[0]
    assert wd.read("systemd_run.log") == ""


def test_hung_status_times_out_with_alert(u16):
    u16.status({"RC": None})
    (u16.fake / "status_hangs").touch()
    u16.run(MON_NOON, env={"WD_STEP_TIMEOUT": "1"})
    assert u16.read("batch.log") == ""
    assert " ALERT " in u16.lines("u16")[-1] and "rc=124" in u16.lines("u16")[-1]


def test_hung_u16_classifier_times_out_with_alert(u16):
    """分类这一步的 Python 挂住：facts 用真 Python 过了，换成第二次调用才挂的解释器。"""
    u16.status({"RC": None})
    wrapper = u16.tmp / "py2"
    wrapper.write_text(f'''#!/bin/bash
if [ -n "${{STATUS:-}}" ]; then exec sleep 20; fi
exec {sys.executable} "$@"
''', encoding="utf-8")
    wrapper.chmod(0o755)
    u16.run(MON_NOON, env={"QM_PY": str(wrapper), "WD_STEP_TIMEOUT": "3"})
    assert u16.read("batch.log") == ""
    assert " ALERT " in u16.lines("u16")[-1] and "解析 status 失败" in u16.lines("u16")[-1]


def test_hung_systemctl_counts_as_no_answer(u16):
    u16.status({"RC": None, "RG": None, "RGX": None})
    (u16.fake / "isactive_hangs").touch()
    t0 = time.time()
    u16.run(MON_NOON, env={"WD_CTL_TIMEOUT": "1"})
    assert time.time() - t0 < 15                    # 假 systemctl 挂 20 秒：超时生效才会这么快
    assert u16.read("batch.log") == ""
    assert "没有答案" in u16.lines("u16")[0]


def test_round_holding_the_lock_for_an_hour_alerts(wd):
    wd.state.mkdir()
    (wd.state / "heartbeat").write_text("1000\t2026-11-09 10:00:00 +1100\n", encoding="utf-8")
    with open(wd.state / "watchdog.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        wd.run(MON_NOON)
    assert " ALERT " in wd.lines("round")[0] and "占着值班锁" in wd.lines("round")[0]


def test_round_holding_the_lock_briefly_is_only_a_skip(wd):
    wd.run("2026-11-09 11:50:00 +0800")             # 写一次心跳
    with open(wd.state / "watchdog.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        wd.run(MON_NOON)
    assert " skip " in wd.lines("round")[-1]


# ---------------------------------------------------------------- N5 心跳
def health(wd, now):
    src = (REPO / "scripts/v2/v2_health.sh").read_text(encoding="utf-8")
    part = src[src.index("# --- watchdog begin"):src.index("# --- watchdog end")]
    env = {**os.environ, "PATH": f"{wd.bin}:{os.environ['PATH']}", "FAKE_NOW": now}
    return subprocess.run(["bash", "-c", f"L={wd.logs}\n{part}"], env=env, capture_output=True, text=True, timeout=30).stdout


def test_heartbeat_written_each_round_even_when_paused(wd):
    wd.run(MON_NOON)
    first = (wd.state / "heartbeat").read_text(encoding="utf-8")
    (wd.logs / "watchdog.pause").touch()
    wd.run("2026-11-09 12:15:00 +0800")
    second = (wd.state / "heartbeat").read_text(encoding="utf-8")
    assert first != second and int(second.split("\t")[0]) - int(first.split("\t")[0]) == 900


def test_health_shows_fresh_heartbeat(wd):
    wd.run(MON_NOON)
    out = health(wd, "2026-11-09 12:15:00 +0800")
    assert "值班心跳：15 分钟前" in out and "过期" not in out


def test_health_flags_stale_heartbeat(wd):
    wd.run(MON_NOON)
    out = health(wd, "2026-11-09 13:00:00 +0800")
    assert "值班心跳：过期 60 分钟" in out


def test_health_flags_missing_heartbeat(wd):
    assert "值班心跳：没有" in health(wd, MON_NOON)


def test_health_shows_pause(wd):
    wd.run(MON_NOON)
    (wd.logs / "watchdog.pause").touch()
    assert "值班已暂停" in health(wd, "2026-11-09 12:15:00 +0800")


# ---------------------------------------------------------------- N6 ALERT 去重
def test_same_alert_is_written_once_a_day(wd):
    (wd.logs / "last_end").write_text("garbage\n", encoding="utf-8")
    for now in (MON_NOON, "2026-11-09 12:15:00 +0800", "2026-11-09 12:30:00 +0800"):
        wd.run(now)
    a = [x for x in wd.lines("prod") if " ALERT " in x]
    r = [x for x in wd.lines("prod") if " repeat " in x]
    assert len(a) == 1 and len(r) == 2              # 每轮还是有一行，只是 grep ALERT 不再看到
    assert "ALERT" not in r[0]
    wd.run("2026-11-10 12:00:00 +0800")             # 第二天问题还在：再写一条
    assert len([x for x in wd.lines("prod") if " ALERT " in x]) == 2


def test_different_alerts_are_not_merged(wd):
    (wd.logs / "last_end").write_text("garbage\n", encoding="utf-8")
    wd.run(MON_NOON)
    (wd.logs / "last_end").write_text("garbage2\n", encoding="utf-8")
    wd.run("2026-11-09 12:15:00 +0800")
    assert len([x for x in wd.lines("prod") if " ALERT " in x]) == 2


def test_alert_is_still_written_when_dedup_record_is_broken(wd):
    (wd.logs / "last_end").write_text("garbage\n", encoding="utf-8")
    wd.state.mkdir()
    (wd.state / "alerts_seen.tsv").mkdir()
    wd.run(MON_NOON)
    wd.run("2026-11-09 12:15:00 +0800")
    assert len([x for x in wd.lines("prod") if " ALERT " in x]) == 2


def test_one_shot_rc4_alert_survives_persistent_alerts(wd):
    (wd.tmp / "v2.sh").write_text("exit 4\n", encoding="utf-8")
    assert wd.run(MON_NOON, "--run-step", "v2", "2026-11-06", check=False).returncode == 4
    (wd.logs / "last_end").write_text("garbage\n", encoding="utf-8")
    for i in range(30):                             # 持续型告警跑一天半
        wd.run(f"2026-11-{10 + i // 96:02d} {i % 24:02d}:{(i * 15) % 60:02d}:00 +0800")
    tail = subprocess.run(["bash", "-c", f"grep ' ALERT ' {wd.logs}/watchdog.log | tail -5"], capture_output=True, text=True).stdout
    assert "rc=4" in tail
    assert "最近一次 rc=4" in health(wd, "2026-11-10 12:00:00 +0800")


def test_rc4_alert_is_never_deduplicated(wd):
    (wd.tmp / "v2.sh").write_text("exit 4\n", encoding="utf-8")
    for _ in range(2):
        wd.run(MON_NOON, "--run-step", "v2", "2026-11-06", check=False)
    assert len([x for x in wd.lines("v2") if " ALERT " in x]) == 2


# ---------------------------------------------------------------- N7 文档
def test_docs_state_the_side_effects():
    doc = (REPO / "docs/v2/watchdog.md").read_text(encoding="utf-8")
    for want in ("¥13–14", "qm-llama9b", "research、formal、ledger", "stop-now", "没有记录时默认不续跑"):
        assert want in doc, want
    assert "还没有读它" not in doc
    assert "`wsl --shutdown`、`wsl --terminate` 算重启" in doc
    assert "15 分钟的空窗" not in doc and "`watchdog.pause` 期间或 cron 没运行时" in doc
    assert "每步都有超时" not in doc
    assert "stop-now" in (REPO / "scripts/v2/t054_ext_batch.sh").read_text(encoding="utf-8")
    assert "先写 `u16_t054/STOP`" in (REPO / "docs/v2/llm_providers.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------- N8 lake_pit 单实例
@contextmanager
def fake_refresh_process(root):
    """换名手工起的 refresh_lake_pit.py：只有命令行特征。"""
    want = f"refresh_lake_pit.py --data-root {root}"
    p = subprocess.Popen(["bash", "-c", f'exec -a "python scripts/v2/{want} --date 20261101" sleep 60'])
    try:
        for _ in range(200):
            if want in Path(f"/proc/{p.pid}/cmdline").read_bytes().decode(errors="ignore"):
                break
            time.sleep(0.01)
        yield
    finally:
        p.kill()
        p.wait()


def test_lakepit_command_is_wrapped_in_flock(lp):
    lp.run(MON_NOON)
    assert f"flock -n -E 75 {lp.locks}/lake_pit_refresh.lock " in lp.read("capped.log")


def test_lakepit_lock_held_blocks_start(lp):
    with held_like_shell(lp.locks / "lake_pit_refresh.lock"):
        lp.run(MON_NOON)
    assert lp.read("capped.log") == ""
    assert "flock" in lp.lines("lakepit")[0]


def test_lakepit_renamed_process_blocks_start(lp):
    with fake_refresh_process(lp.root):
        lp.run(MON_NOON)
    assert lp.read("capped.log") == ""
    assert "process" in lp.lines("lakepit")[0]


def test_lakepit_unknown_when_pgrep_itself_fails(lp):
    (lp.bin / "pgrep").write_text("#!/bin/bash\nexit 3\n", encoding="utf-8")
    (lp.bin / "pgrep").chmod(0o755)
    lp.run(MON_NOON)
    assert lp.read("capped.log") == ""
    assert " skip " in lp.lines("lakepit")[0] and "pgrep rc=3" in lp.lines("lakepit")[0]


def test_lakepit_process_for_another_data_root_does_not_block(lp):
    with fake_refresh_process(lp.tmp / "other-root"):
        lp.run(MON_NOON)
    assert lp.read("capped.log") != ""


def test_flock_flags_used_for_lakepit_really_refuse_a_second_instance(tmp_path):
    lock = tmp_path / "x.lock"
    with held_like_shell(lock):
        assert subprocess.run(["flock", "-n", "-E", "75", str(lock), "true"]).returncode == 75
    assert subprocess.run(["flock", "-n", "-E", "75", str(lock), "true"]).returncode == 0


# ---------------------------------------------------------------- N9 续跑前探测网络
def test_u16_network_down_skips_without_spending_any_quota(u16):
    u16.status({"RC": "连续 3 案出错", "RG": None, "RGX": None})
    (u16.fake / "net_down").touch()
    u16.run(MON_NOON)
    assert u16.read("batch.log") == ""
    assert any(" skip " in x and "网络不可达" in x for x in u16.lines("u16"))
    assert not (u16.state / "attempts_u16.tsv").exists()
    assert not (u16.state / "u16_error_restarts.tsv").exists()
    (u16.fake / "net_down").unlink()
    u16.run("2026-11-09 12:15:00 +0800")            # 网络好了，下一轮就起，不等退避
    assert u16.read("batch.log").startswith("full RC,RG,RGX|")
    assert "try 1/3" in u16.lines("u16")[-1]


def test_u16_one_provider_down_skips_the_whole_round(u16):
    """只起一部分臂时 runner_state 会丢掉其余的臂，之后它们就不会被续跑。"""
    u16.status({"RC": None, "RG": None, "RGX": None})
    (u16.fake / "url_down").write_text("https://open.bigmodel.cn/\n", encoding="utf-8")
    u16.run(MON_NOON)
    assert u16.read("batch.log") == ""
    assert "open.bigmodel.cn" in u16.lines("u16")[-1] and "rc=28" in u16.lines("u16")[-1]


def test_u16_probe_is_a_keyless_head_on_api_roots(u16):
    u16.status({"RC": None, "RG": None, "RGX": None})
    u16.run(MON_NOON)
    calls = u16.read("curl.log").splitlines()
    assert sorted(x.split()[-1] for x in calls) == ["https://api.anthropic.com/", "https://open.bigmodel.cn/"]
    for c in calls:
        assert " -I " in c and "--max-time" in c
        for bad in ("-H", "header", "Authorization", "x-api-key", "-k", "--insecure", "Bearer"):
            assert bad not in c.split(), bad


@pytest.mark.parametrize("arms,url", [({"RC": None}, "https://api.anthropic.com/"), ({"RG": None}, "https://open.bigmodel.cn/"),
                                      ({"RGX": None}, "https://open.bigmodel.cn/")])
def test_u16_probe_only_covers_the_arms_being_started(u16, arms, url):
    u16.status(arms)
    u16.run(MON_NOON)
    assert [x.split()[-1] for x in u16.read("curl.log").splitlines()] == [url]


def test_dry_run_makes_no_network_call(u16):
    u16.status({"RC": None, "RG": None, "RGX": None})
    r = u16.run(MON_NOON, "--dry-run")
    assert "wd u16 WOULD_START" in r.stdout
    assert u16.read("curl.log") == ""


def test_no_probe_before_the_other_gates(u16):
    """不该起时不探测：同一次开机、STOP、退避都在探测之前。"""
    u16.status({"RC": None, "RG": None, "RGX": None})
    u16.run(MON_NOON)
    n = len(u16.read("curl.log").splitlines())
    u16.reboot()
    u16.run("2026-11-09 12:15:00 +0800")            # 退避中
    assert len(u16.read("curl.log").splitlines()) == n


# ---------------------------------------------------------------- 复验二 C1 被打断的 pilot 不能放量成 full
@pytest.mark.parametrize("mode", ["pilot", None, "something-new"])
@pytest.mark.parametrize("reason", [SIGTERM, None])
def test_u16_interrupted_non_full_run_is_not_promoted_to_full(u16, mode, reason):
    u16.status({"RC": reason, "RG": reason}, mode=mode)
    u16.run(MON_NOON)
    assert u16.read("batch.log") == "" and u16.read("curl.log") == ""
    assert any(" ALERT " in x and f"mode={mode}" in x for x in u16.lines("u16"))
    assert not (u16.state / "attempts_u16.tsv").exists()


def test_u16_pilot_error_arm_is_not_restarted_as_full(u16):
    u16.status({"RC": "连续 3 案出错"}, mode="pilot")
    u16.run(MON_NOON)
    assert u16.read("batch.log") == ""
    assert not (u16.state / "u16_error_restarts.tsv").exists()    # 一生一次的额度也没动


def test_u16_full_run_after_pilot_is_resumed_normally(u16):
    """主控确认放量之后：runner_state 是 full，pilot 留下的记录不挡路。"""
    u16.status({"RC": SIGTERM}, mode="pilot")
    u16.run(MON_NOON)
    u16.status({"RC": SIGTERM, "RG": SIGTERM, "RGX": SIGTERM})
    u16.run("2026-11-09 12:15:00 +0800")
    assert u16.read("batch.log").startswith("full RC,RG,RGX|")


@pytest.mark.parametrize("mode,resumed", [("pilot", False), ("full", True)])
def test_real_runner_stop_request_end_to_end(u16, tmp_path, monkeypatch, mode, resumed):
    """真实 Runner（假 run_case，不调接口）收到停止请求，真实 progress() 的输出喂给值班。full 是对照：字段确实来自 Runner。"""
    monkeypatch.syspath_prepend(str(REPO))
    monkeypatch.syspath_prepend(str(REPO / "scripts/v2"))
    import t054_ext as t
    out = tmp_path / "o"
    out.mkdir()
    cases = [{"case_id": f"c{i}", "order": i} for i in range(3)]
    now = datetime(2026, 11, 6, tzinfo=t.BJ)
    rn = t.Runner([t.ARMS["RC"], t.ARMS["RG"]], cases, out, lambda a: 0.0, lambda a, c: {"status": "ok", "cost_usd": 0.0, "tokens": 0}, mode=mode,
                  start=None if mode == "pilot" else now, now_fn=lambda: now, sleep_fn=lambda s: None, log=lambda s: None, stop_fn=lambda: True)
    rn.run()
    (u16.fake / "status.json").write_text("unit: inactive\n" + json.dumps(t.progress(out), ensure_ascii=False), encoding="utf-8")
    u16.run(MON_NOON)
    if resumed:
        assert u16.read("batch.log").startswith("full RC,RG|")
    else:
        assert u16.read("batch.log") == ""
        assert any(" ALERT " in x and "mode=pilot" in x for x in u16.lines("u16"))


# ---------------------------------------------------------------- 复验二 超时、网络、覆盖缺口
def test_hung_show_environment_counts_as_bus_down(wd):
    everything_due(wd)
    (wd.fake / "showenv_hangs").touch()
    t0 = time.time()
    wd.run(MON_NOON, env={"WD_CTL_TIMEOUT": "1"})
    assert time.time() - t0 < 15
    assert " ALERT " in wd.lines("round")[0] and "连不上" in wd.lines("round")[0]
    for f in ("systemd_run.log", "batch.log", "capped.log"):
        assert wd.read(f) == ""


def test_u16_network_down_alerts_once_a_day(u16):
    """全天只有 skip 时 health 的告警段看不到，RC 的截止时间很近。"""
    u16.status({"RC": None, "RG": None, "RGX": None})
    (u16.fake / "net_down").touch()
    for now in (MON_NOON, "2026-11-09 12:15:00 +0800", "2026-11-09 12:30:00 +0800"):
        u16.run(now)
    alerts = [x for x in u16.lines("u16") if " ALERT " in x]
    assert len(alerts) == 1 and "API 根路径连不上" in alerts[0]
    assert len([x for x in u16.lines("u16") if " skip " in x]) == 3     # 每轮还有一行，带 curl 返回码
    u16.run("2026-11-10 12:00:00 +0800")
    assert len([x for x in u16.lines("u16") if " ALERT " in x]) == 2


def test_u16_network_alert_does_not_change_with_curl_return_code(u16):
    """断网的表现在 rc 7、28 之间变：ALERT 内容不能跟着变，否则去重失效。"""
    u16.status({"RC": None, "RG": None, "RGX": None})
    for now, rc in ((MON_NOON, "7"), ("2026-11-09 12:15:00 +0800", "28")):
        (u16.fake / "net_rc").write_text(rc, encoding="utf-8")
        u16.run(now)
    assert len([x for x in u16.lines("u16") if " ALERT " in x]) == 1
    assert "rc=7" in u16.lines("u16")[1] and "rc=28" in u16.lines("u16")[-1]


def test_u16_no_network_alert_when_reachable(u16):
    u16.status({"RC": None, "RG": None, "RGX": None})
    u16.run(MON_NOON)
    assert not any(" ALERT " in x for x in u16.lines("u16"))


def test_u16_probe_counts_a_404_on_the_root_as_reachable(u16):
    """api.anthropic.com 根路径真实返回 404。探测加 -f 的话 RC 就永远不续跑。"""
    u16.status({"RC": None})
    u16.run(MON_NOON)
    assert u16.read("batch.log").startswith("full RC|")


@pytest.mark.parametrize("recorded,arm", [("RGX", "RG"), ("RG", "RGX")])
def test_u16_error_restart_record_is_per_arm_not_a_prefix(u16, recorded, arm):
    """RG 是 RGX 的前缀：一个臂用掉的额度不能算到另一个臂头上。"""
    (u16.state / "u16_error_restarts.tsv").write_text(f"{recorded}\t1\n", encoding="utf-8")
    u16.status({arm: "连续 3 案出错"})
    u16.run(MON_NOON)
    assert u16.read("batch.log").startswith(f"full {arm}|")


@pytest.mark.parametrize("reason", [SIGTERM, None])
def test_failed_u16_unit_after_reboot_counts_as_stopped(u16, reason):
    """真实 OOM 或被杀时单元是 failed，不是 inactive。"""
    u16.units({"qm-u16-t054ext": "failed"})
    u16.status({"RC": reason, "RG": reason, "RGX": reason})
    u16.run(MON_NOON)
    assert u16.read("batch.log").startswith("full RC,RG,RGX|")


def test_failed_u16_unit_in_the_same_boot_is_held(wd):
    wd.done("2026-11-06")
    wd.units({"qm-u16-t054ext": "failed"})
    wd.status({"RC": None, "RG": None, "RGX": None})
    wd.seed_boot(wd.boot_key)
    wd.run(MON_NOON)
    assert wd.read("batch.log") == ""
    assert wd.boot_events()[-1] == [wd.boot_key, "held"]


def test_failed_lakepit_unit_does_not_block_resume(lp):
    lp.units({"qm-u16-t054ext": "active", "qm-beta2-lakepit": "failed"})
    lp.run(MON_NOON)
    assert lp.read("capped.log") != ""


def test_failed_downstream_unit_does_not_block_retry(wd):
    wd.done("2026-11-06", covered=False)
    wd.units({"qm-u16-t054ext": "active", "qm-wd-v2-20261106": "failed"})
    wd.run(MON_NOON)
    assert "qm-wd-v2-20261106" in wd.read("systemd_run.log")
