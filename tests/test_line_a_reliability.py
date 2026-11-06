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
FAKE_SYSTEMCTL = '#!/bin/bash\necho "systemctl $*" >> "$FAKE_LOG"\ncase "$*" in *is-active*) exit "${FAKE_ACTIVE_RC:-3}";; esac\nexit 1\n'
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
    r.daily()
    r.daily()                                                    # off：覆盖日志，不留旧文件
    assert not list((r.logs / TAG).glob("*.log.2*"))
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
    assert q() == LAST
    r.manifest("forecast", "20261105", {"20261105": {"state": "failed"}})
    r.manifest("forecast", "20261103")
    assert q() == "2026-11-03"                                   # 昨天触发源陈旧：窗口往前挪
    r.manifest("forecast", "20261105")
    (r.logs / "20261104").mkdir()
    (r.logs / "20261104/status").write_text("fin_queues exit 0 ts\n")
    (r.logs / "20261105").mkdir()
    (r.logs / "20261105/status").write_text("fin_queues exit 3 ts (soft)\n")
    assert q() == "2026-11-04"                                   # 昨天三队列失败：窗口从上次成功起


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


def test_on_held_day_is_followed_by_a_normal_day(tmp_path):
    r = on_rig(tmp_path, "share_float", days=("20261105", "20261106", "20261109"))
    r.cron(FAKE_RC_events="2")
    r.ckpt("share_float", **{"202610": {"state": "done"}})
    r.manifest("share_float", "20261106", {"202610": {"state": "failed"}})
    b = r.cron("2026-11-09", FAKE_DAYS="2026-11-09")
    assert "ALL DONE TS" in b["status"] and r.last_end() == "2026-11-09" and production_done(r, "2026-11-09")
    assert not production_done(r, END)                           # V2 看到 not_done：走已有的 rc 4 路径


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
    assert any(x.startswith("fin_queues window from 2026-11-05") for x in b["status"])


def test_on_stale_trigger_widens_the_window(tmp_path):
    r = on_rig(tmp_path, "forecast")
    r.manifest("forecast", "20261104")
    r.manifest("forecast", "20261105", {"202610": {"state": "failed"}})
    b = r.daily(FAKE_RC_events="2")
    assert any("--queues-since 2026-11-04" in x for x in b["seq"])


def test_on_index_extra_soft(tmp_path):
    r = on_rig(tmp_path)
    b = r.daily(FAKE_RC_index_extra="1")
    assert "ALL DONE TS PARTIAL soft=index_extra:rc=1" in b["status"]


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


def test_status_lines_parse_back():
    st = gate.parse_status("events stale rc=2 2026-11-07 00:40:46 (decision=stale)\nevents skip (done)\nRESULT partial x\nALL DONE t PARTIAL y\n")
    assert st["steps"]["events"]["state"] == "stale" and st["all_done"]
    assert gate.parse_status("CORE DONE t HOLD_V2 z\n")["core_done"]
