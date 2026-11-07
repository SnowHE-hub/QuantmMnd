"""每日运行的分级判定：rel_gate 的规则，以及 daily_shadow.sh / cron_daily_shadow.sh 的执行序列。

用假 python、假 curl、假 systemctl、假 systemd-run、假 flock 跑真实脚本的文本副本：绝对路径全部换到临时目录，换完断言不再有
/home/lenovo 和真实锁文件，不写真实 data/、~/t030_scratch/logs/daily/，不向任何 qm-* 单元发信号，不调接口。
rel_gate 用真实的 Python 运行（只读临时目录里的假检查点）。基线是改动之前的提交 8021dad。
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts/line_a"))
sys.path.insert(0, str(REPO / "docs/work/evidence/REL"))
import rel_gate as gate  # noqa: E402
import rel_replay as replay  # noqa: E402

BASE_COMMIT = "8021dad"
DAILY = "scripts/line_a/daily_shadow.sh"
CRON = "scripts/line_a/cron_daily_shadow.sh"
TS = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}")
EV = ("stk_limit,suspend_d,namechange,forecast,express,disclosure_date,stk_holdernumber,stk_holdertrade,repurchase,share_float,"
      "moneyflow,top_list,top_inst,block_trade,index_weight,pledge_stat")
END, LAST = "2026-11-06", "2026-11-05"
TAG = END.replace("-", "")

# 假 python：FAKE_RC_<片段> 指定匹配到的命令的退出码；FAKE_RCS_<片段> 是逗号分隔的序列，用尽后取最后一个
FAKE_PY = r"""#!/bin/bash
echo "$(basename "$0") $*" >> "$FAKE_LOG"
[ "$1" = "-" ] && { cat > /dev/null; echo "${FAKE_OPEN-1}"; exit 0; }
[ "$1" = "-c" ] && { case "$*" in *trade_cal_sse_future*) echo "${FAKE_OPEN_LOCAL:-1}";; *) echo "${FAKE_DAYS-2026-11-06}";; esac; exit 0; }
pick() {
  local key=$1 seq=FAKE_RCS_$1 rc=FAKE_RC_$1
  if [ -n "${!seq:-}" ]; then
    local f="$FAKE_DIR/n_$key" n; n=$(cat "$f" 2>/dev/null || echo 0); echo $((n + 1)) > "$f"
    IFS=, read -ra a <<< "${!seq}"; [ "$n" -ge "${#a[@]}" ] && n=$((${#a[@]} - 1)); exit "${a[$n]}"
  fi
  exit "${!rc:-0}"
}
case "$*" in
  *update_lake_latest*) pick lake;;
  *download_events.py*--compact*) pick events_cmp;;
  *download_events.py*--apis\ report_rc*) pick report_rc;;
  *download_events.py*) pick events;;
  *stock-basic-only*) pick stock_basic;;
  *queues-since*) pick fin_queues;;
  *download_index_extra*) pick index_extra;;
  *download_cninfo*) pick cninfo;;
  *quantmind.line_a.snapshot*) echo "{\"data_ready\": ${FAKE_DATA_READY:-true}}"; pick snapshot;;
  *build_price_panels*) pick prices;;
  *pipeline\ day*) [ -n "${FAKE_DAY_SKIPPED:-}" ] && echo '{"skipped": ["stk_limit: no rows"]}'; pick day;;
  *pipeline\ books*) pick books;;
  *pipeline\ research*) [ -n "${FAKE_RESEARCH_HANG:-}" ] && /bin/sleep 30; pick research;;
  *quantmind.line_a.formal*) pick formal;;
  *quantmind.line_a.ledger*) pick ledger;;
esac
exit 0
"""
FAKE_CURL = '#!/bin/bash\necho "curl $*" >> "$FAKE_LOG"\nexit "${FAKE_CURL_RC:-0}"\n'
FAKE_SYSTEMCTL = r"""#!/bin/bash
echo "systemctl $*" >> "$FAKE_LOG"
case "$*" in
  *is-active*)
    if [ -f "$FAKE_DIR/unit.pid" ]; then kill -0 "$(cat "$FAKE_DIR/unit.pid")" 2>/dev/null && { echo active; exit 0; }; echo inactive; exit 3; fi
    [ -n "${FAKE_ACTIVE_NO_ANSWER:-}" ] && exit 1
    if [ -n "${FAKE_ACTIVE_SEQ:-}" ]; then
      f="$FAKE_DIR/n_active"; n=$(cat "$f" 2>/dev/null || echo 0); echo $((n + 1)) > "$f"
      IFS=, read -ra a <<< "$FAKE_ACTIVE_SEQ"; [ "$n" -ge "${#a[@]}" ] && n=$((${#a[@]} - 1)); echo "${a[$n]}"; exit 3
    fi
    [ "${FAKE_ACTIVE_RC:-3}" = 0 ] && { echo active; exit 0; }
    echo inactive; exit 3;;
esac
exit 1
"""
FAKE_FLOCK = """#!/bin/bash
[ "$1" = "-n" ] && exit "${FAKE_FLOCK_N_RC:-0}"
echo "flock $*" >> "$FAKE_LOG"
shift 3
exec "$@"
"""
FAKE_SYSTEMD_RUN = """#!/bin/bash
echo "systemd-run $*" >> "$FAKE_LOG"
while [ "$1" != /bin/bash ]; do shift; done
exec "$@"
"""
FAKE_SLEEP = '#!/bin/bash\necho "sleep $*" >> "$FAKE_LOG"\n'


def git_show(path: str) -> str:
    return subprocess.run(["git", "show", f"{BASE_COMMIT}:{path}"], cwd=REPO, capture_output=True, text=True, check=True).stdout


def current(path: str) -> str:
    return (REPO / path).read_text(encoding="utf-8")


class Rig:
    """一个临时世界：假解释器、假日志目录、假数据湖。两个脚本都换成指向这里的副本。"""

    def __init__(self, tmp: Path, daily: str, cron: str | None = None, env: dict | None = None, bus: bool = False):
        self.tmp = tmp
        if bus:                                                  # 假的用户总线：走 systemd-run 分支（相对路径绑定，避开 socket 路径长度上限）
            d = tmp / "run" / str(os.getuid())
            d.mkdir(parents=True)
            cwd = os.getcwd()
            os.chdir(d)
            socket.socket(socket.AF_UNIX).bind("bus")
            os.chdir(cwd)
        self.bin, self.w, self.sc = tmp / "bin", tmp / "W", tmp / "sc"
        self.logs = self.sc / "logs/daily"
        self.events = tmp / "R/data/lake/events"
        for d in (self.bin, self.w / "docs/work/evidence/T-036", self.w / "scripts/line_a", self.logs,
                  self.events / "_checkpoints", self.events / "_parts", tmp / "fr", tmp / "fake"):
            d.mkdir(parents=True, exist_ok=True)
        for name, body in (("py_quantmind", FAKE_PY), ("py_gpu", FAKE_PY), ("py_qlib", FAKE_PY), ("curl", FAKE_CURL),
                           ("systemctl", FAKE_SYSTEMCTL), ("flock", FAKE_FLOCK), ("systemd-run", FAKE_SYSTEMD_RUN), ("sleep", FAKE_SLEEP)):
            (self.bin / name).write_text(body)
            (self.bin / name).chmod(0o755)
        (self.w / "docs/work/evidence/T-036/run_builders_fwd.sh").write_text('echo "builders $*" >> "$FAKE_LOG"\n')
        for f in ("rel_gate.py",):
            (self.w / "scripts/line_a" / f).write_text((REPO / "scripts/line_a" / f).read_text(encoding="utf-8"), encoding="utf-8")
        (self.w / DAILY).write_text(self._rewrite(daily))
        (self.w / CRON).write_text(self._rewrite(cron if cron is not None else current(CRON)))
        self.env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        self.env.update(PATH=f"{self.bin}:{self.env['PATH']}", FAKE_LOG=str(tmp / "exec.log"), FAKE_DIR=str(tmp / "fake"), QM_REL_PY=sys.executable)
        self.env.update(env or {})

    def _rewrite(self, text: str) -> str:
        t = self.tmp
        text = text.replace("/home/lenovo/miniforge3/envs/quantmind/bin/python", f"{self.bin}/py_quantmind") \
            .replace("/home/lenovo/miniforge3/envs/qm-gpu/bin/python", f"{self.bin}/py_gpu") \
            .replace("/home/lenovo/miniforge3/envs/qlib_bakeoff/bin/python", f"{self.bin}/py_qlib") \
            .replace("/home/lenovo/projects/quantmind", str(t / "R")).replace("/home/lenovo/projects/qm-t035", str(self.w)) \
            .replace("/home/lenovo/qm_fwd_root", str(t / "fr")).replace("/home/lenovo/t030_scratch", str(self.sc)) \
            .replace("/tmp/qm_", str(t / "lock_")).replace("/run/user/", str(t / "run") + "/")
        assert "/home/lenovo" not in text and "/tmp/qm_" not in text
        return text

    def daily(self, end: str = END, last: str = LAST, **env) -> dict:
        p = subprocess.run(["bash", str(self.w / DAILY), end, last], env={**self.env, **env}, capture_output=True, text=True, timeout=60)
        return self._res(p, end)

    def cron(self, end: str | None = END, **env) -> dict:
        e = {**self.env, **env}
        if end:
            e["END_OVERRIDE"] = end
        p = subprocess.run(["bash", str(self.w / CRON)], env=e, capture_output=True, text=True, timeout=60)
        return self._res(p, end or END)

    def _res(self, p, end: str) -> dict:
        st = self.logs / end.replace("-", "") / "status"
        root = str(self.tmp)
        ex = self.tmp / "exec.log"
        clog = self.logs / "cron.log"
        return {"rc": p.returncode, "out": (p.stdout + p.stderr).replace(root, "T"),
                "seq": ex.read_text().replace(root, "T").splitlines() if ex.exists() else [],
                "status": TS.sub("TS", st.read_text()).splitlines() if st.exists() else [],
                "cron": TS.sub("TS", clog.read_text()).replace(root, "T").splitlines() if clog.exists() else []}

    def last_end(self) -> str:
        return (self.logs / "last_end").read_text().strip()

    def set_last_end(self, d: str = LAST) -> None:
        (self.logs / "last_end").write_text(d + "\n")

    def ckpt(self, api: str, **chunks) -> None:
        (self.events / "_checkpoints" / f"{api}.json").write_text(json.dumps({"version": 1, "chunks": chunks}), encoding="utf-8")

    def manifest(self, api: str, tag: str, failed: dict | None = None) -> None:
        (self.events / f"{api}_{tag}.manifest.json").write_text(json.dumps({"failed_or_truncated": failed or {}}), encoding="utf-8")

    def world(self, *bad: str, days: tuple[str, ...] = ("20261103", "20261104", "20261105", "20261106")) -> None:
        """每个接口都有一份干净的 11-05 清单；bad 里的接口有一个失败分块，且留有旧分片。"""
        self.ckpt("stk_limit", **{d: {"state": "done"} for d in days})
        for api in EV.split(","):
            self.manifest(api, "20261105")
        for api in bad:
            key = "20261105" if api == "stk_limit" else "202610"
            ok = {d: {"state": "done"} for d in days} if api == "stk_limit" else {}
            self.ckpt(api, **{**ok, key: {"state": "failed", "error": "ReadTimeout: Read timed out"}})
            (self.events / "_parts" / api).mkdir(parents=True, exist_ok=True)
            (self.events / "_parts" / api / f"{key}.parquet").write_text("old part")


def same(a: dict, b: dict, keys=("rc", "out", "seq", "status")) -> None:
    for k in keys:
        assert a[k] == b[k], k


SCENARIOS = [{}, {"FAKE_RC_lake": "1"}, {"FAKE_RC_events": "2"}, {"FAKE_RC_cninfo": "1"}, {"FAKE_RC_books": "3"}, {"FAKE_RC_formal": "1"},
             {"FAKE_CURL_RC": "7"}, {"FAKE_RC_fin_queues": "3"}]


# ---------------------------------------------------------------- 影子模式：执行序列与基线相同
@pytest.mark.parametrize("mode", ["off", "shadow"])
@pytest.mark.parametrize("sc", SCENARIOS)
def test_daily_same_as_baseline(tmp_path, mode, sc):
    a = Rig(tmp_path / "base", git_show(DAILY)).daily(**sc)
    r = Rig(tmp_path / "new", current(DAILY))
    r.world("stk_holdernumber")
    b = r.daily(QM_REL_MODE=mode, **sc)
    if mode == "off":
        same(a, b)
    else:                                        # 影子记录走真实 Python，不进假解释器的序列
        same(a, b, ("rc", "status"))
        assert a["seq"] == [x for x in b["seq"] if "rel_gate" not in x]


@pytest.mark.parametrize("mode", ["off", "shadow"])
@pytest.mark.parametrize("bus", [False, True])
@pytest.mark.parametrize("sc", [{}, {"FAKE_RC_events": "2"}, {"FAKE_OPEN": "0"}, {"FAKE_FLOCK_N_RC": "1"}])
def test_cron_same_as_baseline(tmp_path, mode, sc, bus):
    base = Rig(tmp_path / "base", git_show(DAILY), git_show(CRON), bus=bus)
    new = Rig(tmp_path / "new", current(DAILY), bus=bus)
    new.world("stk_holdernumber")
    for r in (base, new):
        r.set_last_end()
        (r.tmp / "fr").joinpath("20261101").mkdir()
    a, b = base.cron(**sc), new.cron(QM_REL_MODE=mode, **sc)
    same(a, b, ("rc", "out", "status", "cron"))
    assert a["seq"] == [x for x in b["seq"] if "rel_gate" not in x]
    assert base.last_end() == new.last_end()


def test_shadow_records_the_decision_without_acting(tmp_path):
    r = Rig(tmp_path, current(DAILY))
    r.world("stk_holdernumber")
    r.set_last_end()
    b = r.cron(FAKE_RC_events="2", QM_REL_MODE="shadow")
    assert b["status"][-1] == "STOP at events" and any(" FAILED " + END in x for x in b["cron"])
    log = (r.logs / "rel_shadow.log").read_text()
    assert "step=events rc=2 tier=gate would=continue" in log
    assert "decision=stale apis=stk_holdernumber@2026-11-05" in log
    assert re.search(r"result .*\nfailed\tstop=events", log)
    assert not (r.logs / "freshness").exists()                 # 影子不写健康检查读的文件


def test_shadow_failure_cannot_change_the_run(tmp_path):
    """判定脚本坏掉（或根本不存在）时运行照旧。"""
    a = Rig(tmp_path / "base", git_show(DAILY)).daily(FAKE_RC_lake="1")
    r = Rig(tmp_path / "new", current(DAILY))
    (r.w / "scripts/line_a/rel_gate.py").write_text("raise SystemExit(99)\n")
    b = r.daily(FAKE_RC_lake="1", QM_REL_MODE="shadow")
    same(a, b, ("rc", "status"))


def test_mode_file_and_garbage_fall_back_to_shadow(tmp_path):
    r = Rig(tmp_path, current(DAILY))
    (r.logs / "reliability_mode").write_text("off\n")
    log = r.logs / TAG / "events.log"
    r.daily(FAKE_RC_events="2")
    log.write_text("first attempt\n")
    r.daily()                                                    # off：events 重跑，覆盖日志，不留旧文件
    assert not list((r.logs / TAG).glob("*.log.2*")) and log.read_text() == ""
    (r.logs / "reliability_mode").write_text("banana\n")
    (r.logs / TAG / "status").unlink()
    r.daily()
    assert list((r.logs / TAG).glob("snapshot.log.2*"))          # 认不出的值按 shadow


# ---------------------------------------------------------------- 失败日志
@pytest.mark.parametrize("mode", ["shadow", "on"])
def test_rerun_keeps_the_failed_log(tmp_path, mode):
    r = Rig(tmp_path, current(DAILY))
    log = r.logs / TAG / "events.log"
    r.world("namechange")                                        # on 模式下关键接口失败才会停
    p = r.daily(FAKE_RC_events="2", QM_REL_MODE=mode)
    assert p["rc"] == 2
    log.write_text("Read timed out\n")
    r.daily(QM_REL_MODE=mode)
    kept = list((r.logs / TAG).glob("events.log.2*"))
    assert len(kept) == 1 and kept[0].read_text() == "Read timed out\n"
    assert not list((r.logs / TAG).glob("lake.log.2*"))          # lake 已成功，跳过，没有新文件


# ---------------------------------------------------------------- rel_gate 判定
def test_every_daily_step_is_classified():
    names = set(re.findall(r"^\s*(?:POSTCHECK=\S+ |RETRY_WAITS=\"[^\"]*\" )*(?:step|soft_step|tiered) +\"?([a-z_]+)", current(DAILY), re.M))
    names = {"day" if n.startswith("day_") else n for n in names}
    assert names - {"n"} <= set(gate.STEP_TIERS)
    assert {"lake", "events", "books", "prices", "day"} <= names
    assert set(EV.split(",")) == set(gate.API_TIERS)


def test_market_data_scores_and_books_are_hard():
    for n in ("lake", "prices", "snapshot", "builders", "day", "books", "events_cmp"):
        assert gate.STEP_TIERS[n][0] == "hard"


def classify(r: Rig, end: str = END) -> dict:
    return gate.classify_events(r.events, EV.split(","), end)


def test_no_failure_is_ok(tmp_path):
    r = Rig(tmp_path, current(DAILY))
    r.world()
    assert classify(r)["decision"] == "ok"


def test_stale_api_reports_last_clean_end(tmp_path):
    r = Rig(tmp_path, current(DAILY))
    r.world("stk_holdernumber")
    d = classify(r)
    assert d["decision"] == "stale" and not d["hold_v2"] and not d["skip_research"]
    assert d["apis"]["stk_holdernumber"]["stale_through"] == "2026-11-05" and d["apis"]["stk_holdernumber"]["lag_td"] == 1


def test_manifest_with_failures_does_not_count_as_clean(tmp_path):
    r = Rig(tmp_path, current(DAILY))
    r.world("stk_holdernumber")
    r.manifest("stk_holdernumber", "20261104")
    r.manifest("stk_holdernumber", "20261105", {"202610": {"state": "failed"}})
    r.manifest("stk_holdernumber", "20261106")                   # 本次 END 的清单不算
    d = classify(r)["apis"]["stk_holdernumber"]
    assert d["stale_through"] == "2026-11-04" and d["lag_td"] == 2


@pytest.mark.parametrize("api", ["namechange"])
def test_critical_api_stops(tmp_path, api):
    r = Rig(tmp_path, current(DAILY))
    r.world(api)
    assert classify(r)["decision"] == "critical"


def test_coverage_key_is_the_day_for_stk_limit_and_the_month_for_suspend_d(tmp_path):
    """END 分块失败时即使留有旧分片也是关键：stk_limit 按日分块，suspend_d 按月分块。"""
    r = Rig(tmp_path, current(DAILY))
    r.world()
    r.ckpt("stk_limit", **{"20261105": {"state": "done"}, "20261106": {"state": "failed", "error": "x"}})
    (r.events / "_parts/stk_limit").mkdir()
    (r.events / "_parts/stk_limit/20261106.parquet").write_text("old part")
    assert classify(r)["decision"] == "critical"
    r.ckpt("stk_limit", **{"20261105": {"state": "done"}, "20261106": {"state": "done"}})
    r.ckpt("suspend_d", **{"202611": {"state": "failed", "error": "x"}})
    (r.events / "_parts/suspend_d").mkdir()
    (r.events / "_parts/suspend_d/202611.parquet").write_text("old part")
    assert classify(r)["decision"] == "critical"
    r.ckpt("suspend_d", **{"202610": {"state": "failed", "error": "x"}, "202611": {"state": "done"}})
    (r.events / "_parts/suspend_d/202610.parquet").write_text("old part")
    assert classify(r)["decision"] == "stale"


def test_coverage_api_needs_the_end_chunk(tmp_path):
    r = Rig(tmp_path, current(DAILY))
    r.world("stk_limit")                                         # END-1 分块失败、旧分片在：只是陈旧
    assert classify(r)["decision"] == "stale"
    r.ckpt("stk_limit", **{"20261105": {"state": "done"}, "20261106": {"state": "failed", "error": "x"}})
    assert classify(r)["decision"] == "critical"                 # END 分块失败
    r.ckpt("suspend_d", **{"202611": {"state": "failed", "error": "x"}})
    assert "suspend_d" in " ".join(classify(r)["critical"])
    r.ckpt("stk_limit", **{"20261105": {"state": "failed", "error": "x"}, "20261106": {"state": "done"}})
    (r.events / "_parts/stk_limit/20261105.parquet").unlink()
    assert "stk_limit" in " ".join(classify(r)["critical"])      # 没有旧分片


@pytest.mark.parametrize("api", ["stk_holdertrade", "share_float"])
def test_v2_veto_apis_hold_v2(tmp_path, api):
    r = Rig(tmp_path, current(DAILY))
    r.world(api)
    d = classify(r)
    assert d["decision"] == "stale" and d["hold_v2"] and d["skip_research"]


@pytest.mark.parametrize("api,skip", [("forecast", True), ("express", True), ("repurchase", True), ("pledge_stat", True),
                                      ("moneyflow", False), ("top_inst", False), ("block_trade", False), ("disclosure_date", False)])
def test_f6_evidence_stale_skips_research(tmp_path, api, skip):
    r = Rig(tmp_path, current(DAILY))
    r.world(api)
    d = classify(r)
    assert d["decision"] == "stale" and d["skip_research"] is skip and not d["hold_v2"]


def test_lag_over_limit_is_critical(tmp_path):
    days = tuple(f"202610{d:02d}" for d in range(20, 31))
    r = Rig(tmp_path, current(DAILY))
    r.world("moneyflow", days=days)
    (r.events / "moneyflow_20261105.manifest.json").unlink()
    r.manifest("moneyflow", "20261022")
    assert gate.classify_events(r.events, ["moneyflow"], "2026-10-27")["decision"] == "stale"       # 3 个交易日
    d = gate.classify_events(r.events, ["moneyflow"], "2026-10-30")
    assert d["decision"] == "critical" and "超过上限" in d["critical"][0]                             # 8 个交易日


def test_unknown_history_is_critical(tmp_path):
    r = Rig(tmp_path, current(DAILY))
    r.world("moneyflow")
    (r.events / "moneyflow_20261105.manifest.json").unlink()
    assert classify(r)["decision"] == "critical"


def test_unlisted_api_defaults_to_critical(tmp_path):
    r = Rig(tmp_path, current(DAILY))
    r.world()
    r.ckpt("new_api", **{"1": {"state": "failed"}})
    assert gate.classify_events(r.events, ["new_api"], END)["decision"] == "critical"


def test_events_rc_other_than_2_is_critical(tmp_path, capsys):
    r = Rig(tmp_path, current(DAILY))
    r.world()
    for rc, want in ((2, 0), (3, 3), (1, 3), (137, 3)):
        assert gate.main(["events", "--events-dir", str(r.events), "--apis", EV, "--end", END, "--rc", str(rc)]) == want


def test_queues_since(tmp_path):
    r = Rig(tmp_path, current(DAILY))
    r.world()
    q = lambda: gate.queues_since(r.events, r.logs, END, LAST)  # noqa: E731
    assert q() == (LAST, LAST)
    r.manifest("forecast", "20261105", {"20261105": {"state": "failed"}})
    r.manifest("forecast", "20261103")
    assert q() == ("2026-11-03", LAST)                           # 昨天触发源陈旧：触发窗口前移，对账窗口不动
    r.manifest("forecast", "20261105")
    (r.logs / "20261104").mkdir()
    (r.logs / "20261104/status").write_text("fin_queues exit 0 ts\n")
    (r.logs / "20261105").mkdir()
    (r.logs / "20261105/status").write_text("fin_queues exit 3 ts (soft)\n")
    assert q() == ("2026-11-04", "2026-11-04")                   # 昨天三队列失败：两个窗口都从上次成功起


def status(*extra: str) -> str:
    return "\n".join(["fin_queues exit 0 t", "index_extra exit 0 t", "cninfo exit 0 t (soft)", "report_rc exit 0 t (soft)", *extra]) + "\n"


def test_evaluate_kinds():
    tail = ["ALL DONE t", "research start t", "research exit 0 t (soft)", "formal exit 0 t (soft)", "ledger exit 0 t (soft)"]
    assert gate.evaluate(status(*tail), None)["kind"] == "full"
    r = gate.evaluate(status(*tail), {"apis": {"moneyflow": {"stale_through": "2026-11-05"}}})
    assert r["kind"] == "partial" and "stale=moneyflow@2026-11-05" in r["detail"]
    assert gate.evaluate(status("research start t"), None)["kind"] == "failed"
    r = gate.evaluate(status("STOP at books"), None)
    assert r["kind"] == "failed" and r["stop"] == "books"


def test_evaluate_oct27_tail_killed_is_not_full():
    """10-27：ALL DONE 之后 research 被杀，formal、ledger 没跑。"""
    r = gate.evaluate(status("ALL DONE t", "research start t"), None)
    assert r["kind"] == "partial"
    assert r["items"] == ["tail=research:no-exit", "KEY=formal:missing", "KEY=ledger:missing"]


def test_evaluate_research_skipped_by_policy_is_full_with_note():
    r = gate.evaluate(status("ALL DONE t", "research skipped: DeepSeek unreachable (TLS/network) t", "formal exit 0 t (soft)",
                             "ledger exit 0 t (soft)"), None)
    assert r["kind"] == "full" and r["notes"]


def test_evaluate_soft_failures():
    r = gate.evaluate(status("fin_queues exit 3 t (soft)", "cninfo exit 1 t (soft)", "ALL DONE t", "research exit 0 t",
                             "formal exit 1 t (soft)", "ledger exit 0 t"), None)
    assert r["kind"] == "partial" and r["hold_v2"]
    assert r["items"] == ["soft=fin_queues:rc=3", "soft=cninfo:rc=1", "KEY=formal:rc=1"]


def test_cmd_result_writes_freshness_only_when_not_dry(tmp_path, capsys):
    st = tmp_path / "status"
    st.write_text(status("ALL DONE t", "research exit 0 t", "formal exit 0 t", "ledger exit 0 t"))
    args = ["result", "--status", str(st), "--end", END, "--log-dir", str(tmp_path)]
    assert gate.main([*args, "--dry"]) == 0 and not (tmp_path / "freshness").exists()
    assert gate.main(args) == 0
    assert (tmp_path / "freshness").read_text() == f"{END} full\n"


def test_bad_date_is_rejected(capsys):
    assert gate.main(["result", "--status", "x", "--end", "2026-1-1", "--log-dir", "."]) == 2


# ---------------------------------------------------------------- 回放
def test_replay_rules():
    cron = "2026-10-28 04:24:05 done 2026-10-27\n2026-11-06 12:19:19 done 2026-11-05\n"
    fail = status("lake start 2026-11-07 00:30:07", "lake exit 0 2026-11-07 00:36:03", "events start 2026-11-07 00:36:03",
                  "events exit 2 2026-11-07 00:40:46", "STOP at events")
    r = replay.replay_day("2026-11-06", fail, cron)
    assert "救回" in r["no_cron"] and "stk_holdernumber" in r["new_rule"]
    r = replay.replay_day("2026-11-05", status("lake start 2026-11-06 00:30:05"), cron)
    assert "救不回" in r["no_cron"] and "救回" in r["with_cron"]
    r = replay.replay_day("2026-11-03", None, cron)
    assert r["with_cron"] == "救不了"
    r = replay.replay_day("2026-10-27", status("lake start t", "ALL DONE 2026-10-28 03:41:18", "research start t"), cron)
    assert r["new_rule"].startswith("partial") and "KEY=formal:missing" in r["new_rule"]


# ---------------------------------------------------------------- on 模式：V2 读这些行的口径（quantmind/v2/pillars/daily.py、daily_v2.sh）
def production_done(r: Rig, end: str = END) -> bool:
    st = r.logs / end.replace("-", "") / "status"
    if st.exists() and re.search(r"^ALL DONE", st.read_text(), re.M):
        return True
    return any(re.search(rf" done {end}$", ln) for ln in (r.logs / "cron.log").read_text().splitlines())


def cron_done(r: Rig) -> set[str]:
    return set(re.findall(r" done (\d{4}-\d{2}-\d{2})\s*$", (r.logs / "cron.log").read_text(), re.M))


def cron_failed(r: Rig) -> set[str]:
    return set(re.findall(r" FAILED (\d{4}-\d{2}-\d{2})\b", (r.logs / "cron.log").read_text()))


def on_rig(tmp: Path, *bad: str, days: tuple[str, ...] | None = None, bus: bool = False) -> Rig:
    r = Rig(tmp, current(DAILY), env={"QM_REL_MODE": "on"}, bus=bus)
    r.world(*bad, **({"days": days} if days else {}))
    r.set_last_end()
    return r


def waits(seq: list[str]) -> list[str]:
    return [x for x in seq if x.startswith("sleep ")]


def test_on_all_good_keeps_the_exact_lines(tmp_path):
    r = on_rig(tmp_path)
    b = r.cron()
    assert "ALL DONE TS" in b["status"] and b["status"][-1].startswith("RESULT full")
    assert b["cron"][-1] == f"TS done {END}" and r.last_end() == END
    assert (r.logs / "freshness").read_text() == f"{END} full\n"
    assert production_done(r) and cron_done(r) == {END} and not cron_failed(r)


def test_on_nov6_stale_api_runs_through_to_done(tmp_path):
    """11-06 的情形：stk_holdernumber 一个分块读超时。"""
    r = on_rig(tmp_path, "stk_holdernumber")
    b = r.cron(FAKE_RC_events="2")
    assert any(x.startswith("events stale rc=2 TS (decision=stale apis=stk_holdernumber@2026-11-05") for x in b["status"])
    assert "STOP at events" not in b["status"] and "books exit 0 TS" in b["status"]
    assert "ALL DONE TS PARTIAL stale=stk_holdernumber@2026-11-05" in b["status"]
    assert any("pipeline research" in x for x in b["seq"])       # stk_holdernumber 不是 F6 证据，研究照跑
    assert f"TS done {END}" in b["cron"] and b["cron"][-1] == f"TS STALE {END} partial stale=stk_holdernumber@2026-11-05"
    assert production_done(r) and END in cron_done(r) and not cron_failed(r) and r.last_end() == END
    assert (r.logs / "freshness").read_text() == f"{END} partial stale=stk_holdernumber@2026-11-05\n"
    doc = json.loads((r.logs / TAG / "events_stale.json").read_text())
    assert doc["apis"]["stk_holdernumber"]["errors"] == ["ReadTimeout: Read timed out"]
    assert waits(b["seq"]) == ["sleep 600", "sleep 1200"]        # 本次运行里先再试两次


def test_on_stale_line_is_safe_for_health_and_v2(tmp_path):
    r = on_rig(tmp_path, "stk_holdernumber")
    b = r.cron(FAKE_RC_events="2")
    line = b["cron"][-1]
    assert "FAILED" not in line and "Traceback" not in line and not re.search(r" done [0-9-]+$", line)


def test_on_retry_inside_the_run_can_clear_it(tmp_path):
    r = on_rig(tmp_path, "stk_holdernumber")
    b = r.daily(FAKE_RCS_events="2,0")
    assert "events exit 0 TS" in b["status"] and "ALL DONE TS" in b["status"]
    assert waits(b["seq"]) == ["sleep 600"]
    assert "events retry rc=2 wait=600 TS" in b["status"]


def test_on_lake_retried_then_fails_hard(tmp_path):
    r = on_rig(tmp_path)
    b = r.cron(FAKE_RC_lake="1")
    assert waits(b["seq"]) == ["sleep 600", "sleep 1200"] and b["status"][-2:] == ["STOP at lake", "RESULT failed stop=lake TS"]
    assert END in cron_failed(r) and r.last_end() == LAST and not production_done(r)
    assert (r.logs / "freshness").read_text() == f"{END} failed stop=lake\n"
    assert not any("download_events" in x for x in b["seq"])


@pytest.mark.parametrize("api", ["namechange"])
def test_on_critical_api_stops(tmp_path, api):
    r = on_rig(tmp_path, api)
    b = r.cron(FAKE_RC_events="2")
    assert any(x.startswith("events gate: decision=critical") for x in b["status"])
    assert "STOP at events" in b["status"] and END in cron_failed(r) and r.last_end() == LAST
    assert not any("--compact" in x for x in b["seq"])


def test_on_stk_limit_end_chunk_stops(tmp_path):
    r = on_rig(tmp_path)
    r.ckpt("stk_limit", **{"20261105": {"state": "done"}, "20261106": {"state": "failed", "error": "x"}})
    b = r.daily(FAKE_RC_events="2")
    assert b["rc"] == 2 and "STOP at events" in b["status"]


def test_on_gate_crash_is_critical(tmp_path):
    r = on_rig(tmp_path, "stk_holdernumber")
    (r.w / "scripts/line_a/rel_gate.py").write_text("raise SystemExit(99)\n")
    b = r.daily(FAKE_RC_events="2")
    assert b["rc"] == 2 and "STOP at events" in b["status"]


@pytest.mark.parametrize("api", ["stk_holdertrade", "share_float"])
def test_on_veto_data_stale_holds_v2_only(tmp_path, api):
    r = on_rig(tmp_path, api)
    b = r.cron(FAKE_RC_events="2")
    assert any(x.startswith("CORE DONE TS HOLD_V2") for x in b["status"]) and not any(x.startswith("ALL DONE") for x in b["status"])
    assert any("quantmind.line_a.formal" in x for x in b["seq"]) and any("quantmind.line_a.ledger" in x for x in b["seq"])
    assert not any("pipeline research" in x for x in b["seq"])   # F6 证据缺失：不跑
    assert any(x.startswith("research skipped: F6 evidence stale") for x in b["status"])
    assert r.last_end() == END and not production_done(r) and END not in cron_done(r) and END not in cron_failed(r)
    assert any(x.startswith(f"TS HELD {END}") for x in b["cron"]) and b["cron"][-1].startswith(f"TS STALE {END} core_only")


def test_on_claude_research_skipped_when_evidence_stale(tmp_path):
    r = on_rig(tmp_path, "forecast")
    (r.sc / "research_claude.json").write_text("{}")
    b = r.daily(FAKE_RC_events="2", FAKE_CURL_RC="7")
    assert not any("claude_research" in x for x in b["seq"])


def test_on_fin_queues_soft_and_window_recovers(tmp_path):
    r = on_rig(tmp_path)
    (r.logs / "20261105").mkdir()
    (r.logs / "20261105/status").write_text("fin_queues exit 0 t\n")
    b = r.cron(FAKE_RC_fin_queues="3")
    assert "fin_queues exit 3 TS (soft)" in b["status"] and "ALL DONE TS PARTIAL soft=fin_queues:rc=3" in b["status"]
    assert r.last_end() == END and any("--queues-since 2026-11-05" in x for x in b["seq"])
    (r.tmp / "exec.log").unlink()
    r.ckpt("stk_limit", **{d: {"state": "done"} for d in ("20261105", "20261106", "20261109")})
    b = r.cron("2026-11-09", FAKE_DAYS="2026-11-09")
    assert any("--queues-since 2026-11-05" in x for x in b["seq"])     # 不是 LAST=11-06：上次三队列失败
    assert not any("--sweep-since" in x for x in b["seq"])             # 对账同样要从上次成功起，两个窗口相同
    assert any(x.startswith("fin_queues window from 2026-11-05, sweep from 2026-11-05") for x in b["status"])


def test_on_stale_trigger_widens_the_window(tmp_path):
    r = on_rig(tmp_path, "forecast")
    r.manifest("forecast", "20261104")
    r.manifest("forecast", "20261105", {"202610": {"state": "failed"}})
    b = r.daily(FAKE_RC_events="2")
    assert any("--queues-since 2026-11-04 --sweep-since 2026-11-05 --workers 2" in x for x in b["seq"])


def test_on_nov2_sweep_is_not_repeated(tmp_path):
    """Judge B2：11-02 对账当天 forecast 陈旧，11-03 恢复。触发窗口前移到 10-30，但对账只看 11-02，不重复全市场对账。"""
    r = on_rig(tmp_path, days=("20261030", "20261102", "20261103"))
    r.manifest("forecast", "20261102", {"20261101": {"state": "failed"}})
    r.manifest("forecast", "20261030")
    r.manifest("express", "20261102")
    r.manifest("disclosure_date", "20261102")
    b = r.daily("2026-11-03", "2026-11-02", FAKE_DAYS="2026-11-03")
    assert any("--queues-since 2026-10-30 --sweep-since 2026-11-02 --workers 2" in x for x in b["seq"])


def queues(tmp: Path, **kw):
    from quantmind.line_a.fin_queue import build_queues
    (tmp / "events").mkdir(exist_ok=True)
    uni = [f"{i:06d}.SZ" for i in range(1, 41)]
    return build_queues(tmp, kw.pop("since"), kw.pop("end"), uni, run_index=0, buckets=20, **kw), uni


def test_sweep_since_separates_the_sweep_from_the_trigger_window(tmp_path):
    q, uni = queues(tmp_path, since="20261030", end="20261103")
    assert len(q) == len(uni) and q["reasons"].eq("statutory_deadline_sweep").all()     # 缺省行为不变
    q, _ = queues(tmp_path, since="20261030", end="20261103", sweep_since="20261102")
    assert len(q) < len(uni) and not q["reasons"].str.contains("sweep").any()
    q, _ = queues(tmp_path, since="20261102", end="20261103", sweep_since="20261030")
    assert len(q) == len(uni)                                    # 上次三队列失败：对账要补


def test_sweep_since_reaches_build_queues(tmp_path, monkeypatch):
    import argparse

    import pandas as pd

    import scripts.data_pipeline.update_fundamentals_latest as ufl
    pd.DataFrame({"ts_code": ["000001.SZ"], "list_status": ["L"], "delist_date": [None]}).to_parquet(tmp_path / "stock_basic_full_20261103.parquet")
    pd.DataFrame({"cal_date": ["20261103"]}).to_parquet(tmp_path / "trade_cal_sse.parquet")
    (tmp_path / "_checkpoints").mkdir()
    (tmp_path / "events").mkdir()
    monkeypatch.setattr(ufl, "run", lambda *a, **k: 0)
    seen = {}
    import quantmind.line_a.fin_queue as fq
    real = fq.build_queues
    monkeypatch.setattr(fq, "build_queues", lambda *a, **k: seen.update(k) or real(*a, **k))
    a = argparse.Namespace(queues_since="2026-10-30", sweep_since="2026-11-02", recon_buckets=20, workers=1, flush_every=1, empty_retries=0, retry_wait=0)
    assert ufl.run_queues(None, tmp_path, a, "20261103", "20261103") == 0
    assert seen["sweep_since"] == "2026-11-02"


def test_on_index_extra_failure_holds_v2(tmp_path):
    """Judge B1：V2 regime 读这张表，陈旧当天开工会写出坏文件，第二天起态势链一直失败。"""
    r = on_rig(tmp_path)
    b = r.cron(FAKE_RC_index_extra="1")
    assert any(x.startswith("CORE DONE TS HOLD_V2 soft=index_extra:rc=1") for x in b["status"])
    assert not production_done(r) and r.last_end() == END and any(x.startswith(f"TS HELD {END}") for x in b["cron"])


def test_on_cninfo_failure_holds_v2(tmp_path):
    r = on_rig(tmp_path)
    b = r.cron(FAKE_RC_cninfo="1")
    assert any(x.startswith("CORE DONE TS HOLD_V2 soft=cninfo:rc=1") for x in b["status"]) and not production_done(r)


def test_on_report_rc_failure_is_partial_not_hold(tmp_path):
    r = on_rig(tmp_path)
    b = r.cron(FAKE_RC_report_rc="3")
    assert "ALL DONE TS PARTIAL soft=report_rc:rc=3" in b["status"] and production_done(r)


@pytest.mark.parametrize("step,env", [("snapshot", {"FAKE_DATA_READY": "false"}), ("day_2026-11-06", {"FAKE_DAY_SKIPPED": "1"})])
def test_on_silent_exit_0_without_data_is_a_failure(tmp_path, step, env):
    r = on_rig(tmp_path)
    b = r.cron(**env)
    assert f"{step} exit 65 TS" in b["status"] and f"STOP at {step}" in b["status"] and r.last_end() == LAST and END in cron_failed(r)
    assert not any("pipeline books" in x for x in b["seq"])


@pytest.mark.parametrize("step,env", [("prices", "FAKE_RC_prices"), ("day_2026-11-06", "FAKE_RC_day"), ("books", "FAKE_RC_books"), ("events_cmp", "FAKE_RC_events_cmp")])
def test_on_critical_steps_still_fail(tmp_path, step, env):
    r = on_rig(tmp_path)
    b = r.cron(**{env: "1"})
    assert f"STOP at {step}" in b["status"] and END in cron_failed(r) and r.last_end() == LAST


def test_on_day_list_without_end_is_a_failure(tmp_path):
    r = on_rig(tmp_path)
    b = r.cron(FAKE_DAYS="")
    assert "STOP at days" in b["status"] and r.last_end() == LAST


def test_on_key_tail_failure_is_marked(tmp_path):
    r = on_rig(tmp_path)
    b = r.cron(FAKE_RC_formal="1")
    assert production_done(r) and b["cron"][-1] == f"TS STALE {END} partial KEY=formal:rc=1" and r.last_end() == END


@pytest.mark.parametrize("curl_rc", ["0", "7"])              # DeepSeek 通与不通是两条 formal 命令
@pytest.mark.parametrize("step", ["formal", "ledger"])
def test_on_key_tail_gets_one_immediate_retry(tmp_path, step, curl_rc):
    r = on_rig(tmp_path)
    b = r.cron(FAKE_CURL_RC=curl_rc, **{f"FAKE_RCS_{step}": "1,0"})
    assert f"{step} retry rc=1 wait=30 TS" in b["status"] and f"{step} exit 0 TS (soft)" in b["status"]
    assert b["status"][-1].startswith("RESULT full") and waits(b["seq"]) == ["sleep 30"]
    assert sum(f"quantmind.line_a.{step}" in x for x in b["seq"]) == 2


def test_on_key_tail_retries_only_once(tmp_path):
    r = on_rig(tmp_path)
    b = r.cron(FAKE_RC_ledger="1")
    assert sum("quantmind.line_a.ledger" in x for x in b["seq"]) == 2 and b["cron"][-1] == f"TS STALE {END} partial KEY=ledger:rc=1"


def test_on_research_is_not_retried(tmp_path):
    r = on_rig(tmp_path)
    b = r.cron(FAKE_RC_research="1")
    assert sum("pipeline research" in x for x in b["seq"]) == 1


def test_off_key_tail_is_not_retried(tmp_path):
    r = Rig(tmp_path, current(DAILY))
    b = r.daily(FAKE_RC_formal="1", QM_REL_MODE="off")
    assert sum("quantmind.line_a.formal" in x for x in b["seq"]) == 1 and not waits(b["seq"])


def test_on_core_gate_crash_holds_v2(tmp_path):
    """判定脚本失败：不能当成全部成功把没核查的数据交给 V2。"""
    r = on_rig(tmp_path)
    (r.w / "scripts/line_a/rel_gate.py").write_text("raise SystemExit(99)\n")
    b = r.daily()
    assert any(x.startswith("CORE DONE TS HOLD_V2") for x in b["status"]) and not any(x.startswith("ALL DONE") for x in b["status"])
    assert not any("pipeline research" in x for x in b["seq"])


def test_on_moneyflow_lag_three_holds_v2(tmp_path):
    days = ("20261102", "20261103", "20261104", "20261105", "20261106")
    r = on_rig(tmp_path, "moneyflow", days=days)
    assert not classify(r)["hold_v2"]                            # 陈旧 1 天：只是旧
    (r.events / "moneyflow_20261105.manifest.json").unlink()
    r.manifest("moneyflow", "20261104")
    assert not classify(r)["hold_v2"]                            # 2 天
    (r.events / "moneyflow_20261104.manifest.json").unlink()
    r.manifest("moneyflow", "20261103")
    d = classify(r)
    assert d["decision"] == "stale" and d["hold_v2"] and not d["skip_research"]


def test_on_held_day_is_released_by_the_next_clean_run(tmp_path):
    r = on_rig(tmp_path, "share_float", days=("20261105", "20261106", "20261109"))
    r.cron(FAKE_RC_events="2")
    assert not production_done(r)
    r.ckpt("share_float", **{"202610": {"state": "done"}})
    b = r.cron("2026-11-09", FAKE_DAYS="2026-11-09")
    assert (r.logs / TAG / "status").read_text().splitlines()[-1].startswith("ALL DONE") and "RELEASED by 2026-11-09" in (r.logs / TAG / "status").read_text()
    assert production_done(r) and "released 2026-11-06" in b["status"]
    assert any(x.startswith(f"TS RELEASED {END} for V2") for x in b["cron"]) and not cron_failed(r)
    n = sum("RELEASED" in x for x in (r.logs / "cron.log").read_text().splitlines())
    (r.tmp / "exec.log").unlink()
    r.ckpt("stk_limit", **{d: {"state": "done"} for d in ("20261106", "20261109", "20261110")})
    r.cron("2026-11-10", FAKE_DAYS="2026-11-10")
    assert sum("RELEASED" in x for x in (r.logs / "cron.log").read_text().splitlines()) == n     # 只放行一次


def broken_release(r: Rig) -> None:
    """放行崩溃（模拟磁盘满）：只有 release 子命令失败，其余判定照常。"""
    f = r.w / "scripts/line_a/rel_gate.py"
    f.write_text(f.read_text(encoding="utf-8").replace("def cmd_release(a) -> int:\n", "def cmd_release(a) -> int:\n    raise OSError('No space left on device')\n", 1), encoding="utf-8")


def test_on_release_failure_holds_the_run_and_a_later_run_releases_both(tmp_path):
    """Judge R1：放行失败时 END 不能写 ALL DONE，否则 V2 跳过 D，建完 END 后 D 不再被提起。"""
    days = ("20261105", "20261106", "20261109", "20261110")
    r = on_rig(tmp_path, "share_float", days=days)
    r.cron(FAKE_RC_events="2")
    r.ckpt("share_float", **{"202610": {"state": "done"}})
    good = (r.w / "scripts/line_a/rel_gate.py").read_text(encoding="utf-8")
    broken_release(r)
    b = r.cron("2026-11-09", FAKE_DAYS="2026-11-09")
    assert any(x.startswith("CORE DONE TS HOLD_V2 release-failed") for x in b["status"]) and not any(x.startswith("ALL DONE") for x in b["status"])
    assert not production_done(r) and not production_done(r, "2026-11-09") and "2026-11-09" not in cron_done(r)
    assert r.last_end() == "2026-11-09" and b["cron"][-1].startswith("TS STALE 2026-11-09 core_only hold=release-failed")
    assert (r.logs / "freshness").read_text().startswith("2026-11-09 core_only hold=release-failed")
    assert any("formal" in x for x in b["seq"])                  # 线 A 不受影响
    (r.w / "scripts/line_a/rel_gate.py").write_text(good, encoding="utf-8")
    b = r.cron("2026-11-10", FAKE_DAYS="2026-11-10")
    assert production_done(r) and production_done(r, "2026-11-09") and production_done(r, "2026-11-10")
    rel = [x for x in b["status"] if x.startswith("released")]
    assert rel == ["released 2026-11-06", "released 2026-11-09"] and b["status"].index(rel[1]) < b["status"].index("ALL DONE TS")


def test_on_release_timeout_or_missing_script_holds_too(tmp_path):
    r = on_rig(tmp_path, "share_float", days=("20261105", "20261106", "20261109"))
    r.cron(FAKE_RC_events="2")
    r.ckpt("share_float", **{"202610": {"state": "done"}})
    good = (r.w / "scripts/line_a/rel_gate.py").read_text(encoding="utf-8")
    (r.w / "scripts/line_a/rel_gate.py").write_text(good.replace('print(f"released {d}")', 'raise SystemExit(7)'), encoding="utf-8")
    b = r.cron("2026-11-09", FAKE_DAYS="2026-11-09")
    assert any(x.startswith("CORE DONE TS HOLD_V2 release-failed") for x in b["status"])
    assert production_done(r) and not production_done(r, "2026-11-09")     # D 的放行行已写，END 继续等


def test_on_no_held_day_release_is_a_no_op(tmp_path):
    r = on_rig(tmp_path)
    b = r.cron()
    assert "ALL DONE TS" in b["status"] and not any(x.startswith(("released", "manual")) for x in b["status"])


def test_on_manual_day_reaches_cron_result_and_freshness(tmp_path):
    """Judge R3：放行不了的日子不能只留在 END 的 status 里。"""
    r = on_rig(tmp_path, days=("20261030", "20261102", "20261103", "20261104", "20261105", "20261106"))
    d = r.logs / "20261102"
    d.mkdir()
    (d / "status").write_text("CORE DONE 2026-11-03 03:00:00 HOLD_V2 soft=cninfo:rc=1\n")
    b = r.cron()
    assert any(x.startswith("TS MANUAL 2026-11-02") for x in b["cron"]) and "manual 2026-11-02" in b["status"]
    assert b["cron"][-1] == f"TS STALE {END} partial manual=2026-11-02" and any(x.startswith("RESULT partial manual=2026-11-02") for x in b["status"])
    assert (r.logs / "freshness").read_text() == f"{END} partial manual=2026-11-02\n"
    assert production_done(r) and "ALL DONE" not in (d / "status").read_text()
    line = [x for x in b["cron"] if x.startswith("TS MANUAL")][0]
    assert "FAILED" not in line and not re.search(r" done [0-9-]+$", line)


def test_on_gate_error_is_named_in_the_result(tmp_path):
    r = on_rig(tmp_path)
    good = (r.w / "scripts/line_a/rel_gate.py").read_text(encoding="utf-8")
    (r.w / "scripts/line_a/rel_gate.py").write_text(good.replace("def cmd_core(a) -> int:\n", "def cmd_core(a) -> int:\n    raise OSError('x')\n", 1), encoding="utf-8")
    b = r.cron()
    assert "CORE DONE TS HOLD_V2 gate-error" in b["status"] and b["cron"][-1] == f"TS STALE {END} core_only hold=gate-error"


def test_release_comes_before_the_all_done_of_the_run():
    """V2 看到 END 的 ALL DONE 就开工：放行必须在前，否则 HELD 日被跳过后不再提起。"""
    t = current(DAILY)
    assert t.index('"$REL" release') < t.index('partial) echo "ALL DONE')


def test_on_next_held_day_does_not_release(tmp_path):
    r = on_rig(tmp_path, "share_float", days=("20261105", "20261106", "20261109"))
    r.cron(FAKE_RC_events="2")
    b = r.cron("2026-11-09", FAKE_DAYS="2026-11-09", FAKE_RC_events="2")
    assert not production_done(r) and not production_done(r, "2026-11-09")
    assert not any("RELEASED" in x for x in b["cron"])


def test_on_critical_run_does_not_release(tmp_path):
    r = on_rig(tmp_path, "share_float", days=("20261105", "20261106", "20261109"))
    r.cron(FAKE_RC_events="2")
    r.ckpt("share_float", **{"202610": {"state": "done"}})
    r.cron("2026-11-09", FAKE_DAYS="2026-11-09", FAKE_RC_books="1")
    assert not production_done(r)


def test_release_skips_old_cninfo_days(tmp_path, capsys):
    d = tmp_path / "20261102"
    d.mkdir()
    (d / "status").write_text("CORE DONE t HOLD_V2 soft=cninfo:rc=1\n")
    (tmp_path / "cron.log").write_text("")
    base = ["release", "--log-dir", str(tmp_path), "--end", END]
    assert gate.main([*base, "--cn0", "2026-11-03"]) == 0
    assert capsys.readouterr().out == "manual 2026-11-02\n" and "ALL DONE" not in (d / "status").read_text()
    assert gate.main([*base, "--cn0", "2026-11-02"]) == 0        # 人工补过巨潮之后
    assert capsys.readouterr().out == "released 2026-11-02\n" and "ALL DONE" in (d / "status").read_text()


def test_on_killed_in_the_tail_is_not_full(tmp_path):
    """10-27：单元死在 research，formal、ledger 没跑。cron 入口看到 ALL DONE，但最终判定不是 full。"""
    bus = on_rig(tmp_path, bus=True)
    (bus.bin / "systemd-run").write_text(FAKE_SYSTEMD_RUN.replace(
        'exec "$@"', 'setsid "$@" & p=$!; while ! grep -q "^research start" "$STATUS" 2>/dev/null; do /bin/sleep 0.05; done; kill -9 -- -$p; exit 1'))
    b = bus.cron(STATUS=str(bus.logs / TAG / "status"), FAKE_RESEARCH_HANG="1")
    assert any(x.startswith("research start") for x in b["status"])
    assert f"TS done {END}" in b["cron"] and b["cron"][-1].startswith(f"TS STALE {END} partial tail=research:no-exit KEY=formal:missing")


# ---------------------------------------------------------------- 重试与日期
EPOCH = {"aedt_0030": "2026-11-07T00:30:00+11:00", "aedt_0130": "2026-11-07T01:30:00+11:00", "aedt_0259": "2026-11-07T02:59:00+11:00",
         "aedt_0300": "2026-11-07T03:00:00+11:00", "aedt_0330": "2026-11-07T03:30:00+11:00", "bj_1959": "2026-11-07T19:59:00+08:00",
         "bj_2000": "2026-11-07T20:00:00+08:00", "aest_0130": "2027-05-07T01:30:00+10:00", "aest_0200": "2027-05-07T02:00:00+10:00"}
WANT = {"aedt_0030": "2026-11-06", "aedt_0130": "2026-11-06", "aedt_0259": "2026-11-06", "aedt_0300": "2026-11-06", "aedt_0330": "2026-11-06",
        "bj_1959": "2026-11-06", "bj_2000": "2026-11-07", "aest_0130": "2027-05-06", "aest_0200": "2027-05-06"}


@pytest.mark.parametrize("name", sorted(EPOCH))
def test_on_end_never_runs_ahead_of_beijing_close(tmp_path, name):
    from datetime import datetime
    r = on_rig(tmp_path)
    r.set_last_end("2027-12-31")                                 # 只看日期，不运行
    b = r.cron(None, QM_REL_NOW=str(int(datetime.fromisoformat(EPOCH[name]).timestamp())))
    assert any(f"END={WANT[name]} " in x for x in b["cron"])
    assert not (r.logs / WANT[name].replace("-", "")).exists()


def test_baseline_end_jumps_after_beijing_midnight_but_on_does_not(tmp_path):
    """基线在 AEDT 03:30 的日期是下一个北京日；on 模式留在已收盘的那一天。"""
    from datetime import datetime
    now = int(datetime.fromisoformat("2026-11-07T03:30:00+11:00").timestamp())
    day = subprocess.run(["date", "-d", f"@{now}", "+%F"], env={**os.environ, "TZ": "Asia/Shanghai"}, capture_output=True, text=True).stdout.strip()
    assert day == "2026-11-07"
    t = subprocess.run(["date", "-d", f"@{now - 72000}", "+%F"], env={**os.environ, "TZ": "Asia/Shanghai"}, capture_output=True, text=True).stdout.strip()
    assert t == "2026-11-06"


def test_on_retry_after_failure_resumes_at_the_failed_step(tmp_path):
    """重试 cron 的情形：第一次在 lake 之后失败，第二次跳过成功的步骤，LAST 不变。"""
    r = on_rig(tmp_path, "namechange")
    r.cron(FAKE_RC_events="2")
    assert r.last_end() == LAST
    (r.tmp / "exec.log").unlink()
    r.ckpt("namechange", **{"202610": {"state": "done"}})
    b = r.cron()
    assert "lake skip (done)" in b["status"] and "ALL DONE TS" in b["status"]
    assert not any("update_lake_latest" in x for x in b["seq"]) and sum("--refresh-recent 2" in x for x in b["seq"]) == 1
    assert any(f"END={END} LAST={LAST} " in x for x in b["cron"]) and r.last_end() == END
    assert production_done(r)


def test_on_rerun_after_soft_event_does_not_refetch(tmp_path):
    """events 已判陈旧、下游又失败：重跑时 events 跳过，否则 compact 不会重做，陈旧清单却会变空。"""
    r = on_rig(tmp_path, "stk_holdernumber")
    r.cron(FAKE_RC_events="2", FAKE_RC_prices="1")
    (r.tmp / "exec.log").unlink()
    b = r.cron()
    assert "events skip (done)" in b["status"] and not any("--refresh-recent 2" in x for x in b["seq"])
    assert "ALL DONE TS PARTIAL stale=stk_holdernumber@2026-11-05" in b["status"]


def test_on_retry_with_nothing_owed_is_a_no_op(tmp_path):
    """没有失败时重试行什么也不做；有没有这一行，第一次运行的结果都一样。"""
    r = on_rig(tmp_path)
    first = r.cron()
    n = len(first["seq"])
    b = r.cron()
    assert not any("update_lake_latest" in x for x in b["seq"][n:]) and not any("systemd-run" in x for x in b["seq"][n:])
    assert r.last_end() == END and sum(x.endswith(f"done {END}") for x in b["cron"]) == 1


def test_on_retry_during_a_running_day_exits(tmp_path):
    r = on_rig(tmp_path)
    b = r.cron(FAKE_FLOCK_N_RC="1")
    assert b["cron"] == ["TS already running"] and not b["seq"]


def background_unit(r: Rig) -> None:
    """systemd-run 的 --wait 连接断了：立刻以非 0 返回，单元继续跑。"""
    (r.bin / "systemd-run").write_text(FAKE_SYSTEMD_RUN.replace('exec "$@"', '"$@" & echo $! > "$FAKE_DIR/unit.pid"; exit 1'))


def test_on_disconnect_waits_for_the_unit_before_judging(tmp_path):
    """Judge B3：第一次运行 --wait 断连而单元还在跑，等它结束，不写 FAILED，也不写 freshness=failed。"""
    r = on_rig(tmp_path, bus=True)
    background_unit(r)
    b = r.cron()
    assert not cron_failed(r) and f"TS done {END}" in b["cron"] and r.last_end() == END
    assert (r.logs / "freshness").read_text() == f"{END} full\n"


@pytest.mark.parametrize("state", ["deactivating", "activating", "reloading"])
def test_on_transitional_states_count_as_running(tmp_path, state):
    """is-active 对过渡状态也返回非 0，要看输出：deactivating 不算结束。"""
    r = on_rig(tmp_path, bus=True)
    b = r.cron(FAKE_ACTIVE_SEQ=f"inactive,{state},inactive")     # 启动前一次，systemd-run 之后两次
    assert waits(b["seq"]) == ["sleep 60"] and f"TS done {END}" in b["cron"]


@pytest.mark.parametrize("state", ["failed", "inactive"])
def test_on_finished_states_do_not_wait(tmp_path, state):
    r = on_rig(tmp_path, bus=True)
    b = r.cron(FAKE_ACTIVE_SEQ=f"inactive,{state}")
    assert not waits(b["seq"]) and f"TS done {END}" in b["cron"]


def test_on_dead_unit_after_disconnect_is_still_failed(tmp_path):
    r = on_rig(tmp_path, bus=True)
    background_unit(r)
    b = r.cron(FAKE_RC_books="1")
    assert END in cron_failed(r) and r.last_end() == LAST and b["status"][-1].startswith("RESULT failed")


def test_on_unit_state_unknown_is_not_failed(tmp_path):
    r = on_rig(tmp_path, bus=True)
    (r.bin / "systemd-run").write_text(FAKE_SYSTEMD_RUN.replace('exec "$@"', 'touch "$FAKE_DIR/gone"; exit 1'))
    (r.bin / "systemctl").write_text(FAKE_SYSTEMCTL.replace('[ -n "${FAKE_ACTIVE_NO_ANSWER:-}" ] && exit 1', '[ -f "$FAKE_DIR/gone" ] && exit 1'))
    b = r.cron()
    assert not cron_failed(r) and b["cron"][-1] == f"TS UNKNOWN {END} unit state not available (after systemd-run); next run decides"
    assert r.last_end() == LAST and (r.logs / "freshness").read_text().startswith(f"{END} unknown")
    assert not b["status"] or not b["status"][-1].startswith("RESULT")


def test_on_unit_state_unknown_but_status_finished_counts_as_done(tmp_path):
    r = on_rig(tmp_path, bus=True)
    (r.bin / "systemd-run").write_text(FAKE_SYSTEMD_RUN.replace('exec "$@"', '"$@"; touch "$FAKE_DIR/gone"; exit 1'))
    (r.bin / "systemctl").write_text(FAKE_SYSTEMCTL.replace('[ -n "${FAKE_ACTIVE_NO_ANSWER:-}" ] && exit 1', '[ -f "$FAKE_DIR/gone" ] && exit 1'))
    b = r.cron()
    assert f"TS done {END}" in b["cron"] and r.last_end() == END


def test_on_unit_state_unknown_before_start_does_not_start(tmp_path):
    r = on_rig(tmp_path, bus=True)
    b = r.cron(FAKE_ACTIVE_NO_ANSWER="1")
    assert b["cron"][-1].startswith(f"TS UNKNOWN {END}") and not any(x.startswith("systemd-run") for x in b["seq"]) and not cron_failed(r)


def test_on_retry_when_unit_still_running_is_not_failed(tmp_path):
    r = on_rig(tmp_path, bus=True)
    b = r.cron(FAKE_ACTIVE_RC="0")
    assert b["cron"][-1] == f"TS qm-daily-{TAG} still running: nothing to do" and not cron_failed(r)
    assert not any(x.startswith("systemd-run") for x in b["seq"])


@pytest.mark.parametrize("content", [None, "", "garbage\n", "2026-11\n"])
def test_on_unreadable_last_end_does_not_guess(tmp_path, content):
    r = on_rig(tmp_path)
    (r.logs / "last_end").unlink()
    if content is not None:
        (r.logs / "last_end").write_text(content)
    b = r.cron()
    assert b["rc"] == 1 and "last_end unreadable" in b["cron"][-1] and not b["seq"]


def test_on_last_end_write_is_atomic_and_never_goes_back(tmp_path):
    r = on_rig(tmp_path)
    r.cron()
    assert not (r.logs / "last_end.tmp").exists() and r.last_end() == END
    r.cron("2026-11-05")                                         # 更早的 END：不运行、不回退
    assert r.last_end() == END


def test_on_trade_cal_without_answer_uses_local_calendar(tmp_path):
    r = on_rig(tmp_path)
    b = r.cron(FAKE_OPEN="", FAKE_OPEN_LOCAL="1")
    assert any("local calendar says open=1" in x for x in b["cron"]) and any("ALL DONE" in x for x in b["status"])
    r2 = on_rig(tmp_path / "x")
    b = r2.cron(FAKE_OPEN="", FAKE_OPEN_LOCAL="0")
    assert not b["status"] and r2.last_end() == LAST


def test_baseline_treats_missing_open_as_closed(tmp_path):
    r = Rig(tmp_path, git_show(DAILY), git_show(CRON))
    r.set_last_end()
    b = r.cron(FAKE_OPEN="")
    assert not b["status"]


# ---------------------------------------------------------------- 脚本文本
def test_cron_comment_states_the_timezone_constraint():
    t = current(CRON)
    assert "AEDT 03:00" in t and "AEST 02:00" in t and "30 1 * * *" in t


@pytest.mark.parametrize("line", ["CORE DONE 2026-11-06 03:00:00 HOLD_V2 stale=share_float@2026-11-05", "ALL DONE 2026-11-06 03:00:00"])
def test_daily_auto_counts_core_done_for_line_a(tmp_path, line):
    """CORE DONE 对线 A 也是做完了：不重跑这一天，也能当作 LAST。"""
    r = Rig(tmp_path, current(DAILY))
    text = r._rewrite(current("scripts/line_a/daily_auto.sh").replace("/home/lenovo/c3_scratch/capped.sh", str(r.bin / "capped.sh")))
    (r.bin / "capped.sh").write_text('#!/bin/bash\necho "capped $*" >> "$FAKE_LOG"\n')
    today = subprocess.run(["date", "+%F"], env={**os.environ, "TZ": "Asia/Shanghai"}, capture_output=True, text=True).stdout.strip()
    tag = today.replace("-", "")
    s_ = tmp_path / "daily_auto.sh"
    s_.write_text(text)
    (r.logs / tag).mkdir()
    (r.logs / tag / "status").write_text(f"{line}\nformal exit 0 t (soft)\n")
    env = {**r.env, "FAKE_DAYS": "1"}
    p = subprocess.run(["bash", str(s_)], env=env, capture_output=True, text=True, timeout=30)
    assert "already done" in p.stdout
    (r.logs / tag / "status").unlink()
    (r.logs / "20261105").mkdir()
    (r.logs / "20261105/status").write_text(line + "\n")
    p = subprocess.run(["bash", str(s_)], env=env, capture_output=True, text=True, timeout=30)
    assert "LAST=2026-11-05" in p.stdout and "capped" in (tmp_path / "exec.log").read_text()


def test_status_lines_parse_back():
    st = gate.parse_status("events stale rc=2 2026-11-07 00:40:46 (decision=stale)\nevents skip (done)\nRESULT partial x\nALL DONE t PARTIAL y\n")
    assert st["steps"]["events"]["state"] == "stale" and st["all_done"]
    assert gate.parse_status("CORE DONE t HOLD_V2 z\n")["core_done"]
