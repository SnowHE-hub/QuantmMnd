"""U16：scripts/v2/t054_ext.py（T-054 外部参照臂批跑）——逐案记录与 run_t054 同口径、留出集 8 抽样规则、节奏 / 停止 / 断点续跑、
真实调用闸门、启动脚本参数校验。全部离线：不联网、不读密钥、不写真实数据目录。"""
from __future__ import annotations

import importlib.util
import json
import socket
import subprocess
import textwrap
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("t054_ext", ROOT / "scripts/v2/t054_ext.py")
tx = importlib.util.module_from_spec(spec)
import sys  # noqa: E402

sys.modules["t054_ext"] = tx                     # dataclass 要在 sys.modules 里找到模块
spec.loader.exec_module(tx)
from quantmind.line_a.harness import llm as hl  # noqa: E402


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*a, **k):
        raise OSError("测试里禁止真实联网")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


# ---------------------------------------------------------------------------- 逐案记录与 run_t054 同口径
def _run_t054_block() -> str:
    src = (ROOT / "scripts/line_a/run_t054.py").read_text(encoding="utf-8").splitlines()
    i = next(k for k, ln in enumerate(src) if ln.strip().startswith("s = score_a1("))
    j = next(k for k, ln in enumerate(src) if '"path": r.get("path")}' in ln)
    return textwrap.dedent("\n".join(src[i:j + 1]))


def test_case_record_identical_to_run_t054():
    from quantmind.line_a.harness import evalset
    gold = [{"fact_id": "income.revenue.latest", "metric": "revenue", "evidence_id": "e1"},
            {"fact_id": "income.n_income_attr_p.latest", "metric": "n_income_attr_p", "evidence_id": "e2"}]
    r = {"output": {"claims": [{"local_id": "c1", "evidence": [{"evidence_id": "e1", "field": "revenue"}]},
                               {"local_id": "c2", "evidence": [{"evidence_id": "e2", "field": "n_income_attr_p"}]},
                               {"local_id": "c3", "evidence": []}]},
         "checks": [{"local_id": "c1", "status": "verified"}, {"local_id": "c2", "status": "mismatch"},
                    {"local_id": "c3", "status": "missing_evidence"}],
         "status": "ok", "cost_rmb": 0.0, "repair": {"used": False}, "render": {"code_owned": ["c1"], "n": 3},
         "errors": ["a", "b", "c", "d"], "path": "/x/A1.json"}
    c = {"case_id": "abc", "as_of": "20240101", "ticker": "600000.SH"}
    ns = {"score_a1": evalset.score_a1, "gold_facts_a1": lambda lake, t, d: gold, "a": SimpleNamespace(lake=Path("/lake")),
          "c": c, "r": r, "t0": 88.0, "time": SimpleNamespace(time=lambda: 100.0)}
    exec(_run_t054_block(), ns)                                                  # run_t054.py 主循环里的原文
    assert tx.case_record(c, r, 12.0, gold) == ns["rec"]
    assert ns["rec"]["n_model_claims"] == 2 and ns["rec"]["recall"] == 0.5


# ---------------------------------------------------------------------------- 留出集 8 的时点
def _days(lo="20221201", hi="20261031"):
    d, out = datetime.strptime(lo, "%Y%m%d"), []
    while d <= datetime.strptime(hi, "%Y%m%d"):
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d += timedelta(days=1)
    return out


def test_choose_dates_rules_and_determinism():
    days = _days()
    sets = {d.replace("-", "") for d in tx.KNOWN_SET_DATES}
    distill = {d for d in days if d[6:] in ("02", "03", "04")}
    a = tx.choose_dates(days, sets, distill)
    assert a == tx.choose_dates(days, sets, distill) and len(a) == tx.N_DATES == len(set(a))
    p = lambda s: datetime.strptime(s, "%Y%m%d")  # noqa: E731
    for d in a:
        assert tx.DATE_LO <= d <= tx.DATE_HI and d not in distill and d not in sets
        assert min(abs((p(d) - p(e)).days) for e in sets) >= tx.MIN_GAP_DAYS
        assert min(abs((p(d) - p(e)).days) for e in a if e != d) >= tx.MIN_GAP_DAYS
    assert tx.choose_dates(days, sets, distill, seed=tx.SEED + 1) != a        # 种子决定
    with pytest.raises(RuntimeError, match="不够"):
        tx.choose_dates(days[:30], set(), set(), lo=days[0], hi=days[29])


def test_holdout8_seed_new_and_dates_cover_all_prior_sets():
    used = {20261021, 20261026, 20261028, 20261029, 20261030, 20261031, 20261101, 20261103, 20261107}
    assert tx.SEED not in used
    src = (ROOT / "scripts/line_a/run_t054.py").read_text(encoding="utf-8")
    for d in ("2023-07-10", "2023-10-18", "2023-11-16"):
        assert d in src and d in tx.KNOWN_SET_DATES


# ---------------------------------------------------------------------------- 调度：节奏、停止、断点续跑
T0 = datetime.fromisoformat("2026-11-02T00:00:00+08:00")


def _arm(name="RC", cap=10.0, est=1.0, hours=10, unit="usd"):
    return tx.Arm(name, "claude" if unit == "usd" else "glm", "m-" + name, "X", unit, cap,
                  (T0 + timedelta(hours=hours)).isoformat(), est)


def _cases(n=50):
    return [{"case_id": f"c{i:03d}", "as_of": "20240101", "ticker": "600000.SH", "order": i} for i in range(n)]


class Fake:
    """假的 used / run_case：每案用掉 cost；可按案例编号注入异常或错误状态。"""
    def __init__(self, cost=1.0, raise_at=None, error_at=(), exc=None, raise_arm=None):
        self.used, self.calls, self.cost = {}, [], cost
        self.raise_at, self.error_at, self.exc, self.raise_arm = raise_at, set(error_at), exc, raise_arm

    def used_fn(self, arm):
        return self.used.get(arm.name, 0.0)

    def run_case(self, arm, c):
        self.calls.append((arm.name, c["case_id"]))
        if self.raise_at is not None and self.raise_arm in (None, arm.name) \
                and len([x for x in self.calls if x[0] == arm.name]) == self.raise_at:
            raise self.exc
        self.used[arm.name] = self.used.get(arm.name, 0.0) + self.cost
        st = "error: ConnectError" if c["case_id"] in self.error_at else "ok"
        return {"case_id": c["case_id"], "status": st, "recall": 1.0, "secs": 1.0,
                "cost_usd": self.cost if arm.unit == "usd" else 0.0, "tokens": int(self.cost) if arm.unit == "tokens" else 0}


class Clock:
    def __init__(self, t=T0):
        self.t, self.sleeps = t, []

    def now(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += timedelta(seconds=s)


def _runner(tmp_path, arms, fake, clock, **kw):
    return tx.Runner(arms, _cases(kw.pop("n", 50)), tmp_path, fake.used_fn, fake.run_case, now_fn=clock.now,
                     sleep_fn=clock.sleep, log=lambda s: None, **kw)


def test_pilot_runs_first_n_cases_in_order_and_rerun_adds_nothing(tmp_path):
    fake, clock = Fake(), Clock()
    res = _runner(tmp_path, [_arm("RC"), _arm("RG", unit="tokens", cap=1e6)], fake, clock, mode="pilot").run()
    assert fake.calls == [("RC", "c000"), ("RG", "c000"), ("RC", "c001"), ("RG", "c001")] and clock.sleeps == []
    assert res["RC"]["done"] == 2 and "试跑" in res["RC"]["stopped"]
    rows = (tmp_path / "t054_RC_holdout8" / "results.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(x)["case_id"] for x in rows] == ["c000", "c001"]
    fake2 = Fake()
    _runner(tmp_path, [_arm("RC"), _arm("RG", unit="tokens", cap=1e6)], fake2, Clock(), mode="pilot").run()
    assert fake2.calls == []                                                   # 断点续跑：已完成跳过，试跑不再多跑


def test_full_resume_skips_done_cases(tmp_path):
    fake = Fake()
    _runner(tmp_path, [_arm("RC", cap=3.0)], fake, Clock(), mode="full", start=T0).run()
    assert [c for _, c in fake.calls] == ["c000", "c001", "c002"]
    fake2 = Fake()
    fake2.used = {"RC": 0.0}
    _runner(tmp_path, [_arm("RC", cap=5.0)], fake2, Clock(), mode="full", start=T0).run()
    assert [c for _, c in fake2.calls][:2] == ["c003", "c004"]


def test_full_paces_linearly_and_stops_at_soft_cap(tmp_path):
    fake, clock = Fake(cost=1.0), Clock()
    res = _runner(tmp_path, [_arm("RC", cap=10.0, est=1.0, hours=10)], fake, clock, mode="full", start=T0).run()
    assert len(fake.calls) == 10 and "软上限" in res["RC"]["stopped"]
    assert fake.used["RC"] <= 10.0
    assert clock.sleeps and clock.t > T0 + timedelta(hours=5)                   # 按节奏摊开，没有一口气跑完
    assert clock.t <= T0 + timedelta(hours=10)


def test_budget_refusal_stops_that_arm_only(tmp_path):
    fake = Fake(raise_at=2, exc=hl.BudgetExceededError("Claude 已用 … > 上限"), raise_arm="RC")
    res = _runner(tmp_path, [_arm("RC", cap=100.0), _arm("RG", unit="tokens", cap=5.0)], fake, Clock(),
                  mode="full", start=T0 - timedelta(hours=20)).run()
    assert "硬预算" in res["RC"]["stopped"] and res["RC"]["done"] == 1
    assert "软上限" in res["RG"]["stopped"] and res["RG"]["done"] == 5


def test_tls_failure_stops_all_arms(tmp_path):
    fake = Fake(raise_at=1, exc=hl.TLSInterceptionError("cert"))
    res = _runner(tmp_path, [_arm("RC", cap=100.0), _arm("RG", unit="tokens", cap=100.0)], fake, Clock(),
                  mode="full", start=T0 - timedelta(hours=20)).run()
    assert all("证书" in v["stopped"] for v in res.values()) and len(fake.calls) == 1


def test_lake_pit_pinned_to_registered_snapshot_across_pointer_switch(tmp_path, monkeypatch):
    """预登记的 lake_pit 是 10-22 快照：指针切换前读 data/lake_pit，切换后（原目录改名到 lake_pit_snapshots/20261022）读那里；
    两处都不是登记的那份就 SnapshotError。"""
    import hashlib
    man = b'{"built": "2026-10-22T12:53:29"}'
    monkeypatch.setattr(tx, "LAKE_PIT_MANIFEST_SHA256", hashlib.sha256(man).hexdigest())
    (tmp_path / "lake_pit").mkdir()
    (tmp_path / "lake_pit" / "manifest.json").write_bytes(man)
    assert tx.pinned_lake_pit(tmp_path) == (tmp_path / "lake_pit").resolve()
    snap = tmp_path / "lake_pit_snapshots"
    snap.mkdir()
    (tmp_path / "lake_pit").rename(snap / "20261022")                          # 切换：原目录改名
    (snap / "20261101").mkdir()
    (snap / "20261101" / "manifest.json").write_bytes(b'{"built": "2026-11-01"}')
    (tmp_path / "lake_pit").symlink_to(snap / "20261101")                    # 指针指向新快照
    assert tx.pinned_lake_pit(tmp_path) == (snap / "20261022").resolve()
    (snap / "20261022" / "manifest.json").write_bytes(b"changed")
    with pytest.raises(tx.SnapshotError):
        tx.pinned_lake_pit(tmp_path)


def test_snapshot_error_stops_all_arms(tmp_path):
    fake = Fake(raise_at=1, exc=tx.SnapshotError("gone"))
    res = _runner(tmp_path, [_arm("RC", cap=100.0), _arm("RG", unit="tokens", cap=100.0)], fake, Clock(),
                  mode="full", start=T0 - timedelta(hours=20)).run()
    assert all("lake_pit" in v["stopped"] for v in res.values()) and len(fake.calls) == 1


@pytest.mark.skipif(not (tx.DATA / "lake_pit" / "manifest.json").exists(), reason="没有真实 lake_pit")
def test_registered_sha_matches_current_lake_pit_snapshot():
    assert tx.pinned_lake_pit().name in ("lake_pit", "20261022")


def test_max_cases_cap_counts_pilot_cases_and_stops(tmp_path):
    """案例数上限按已完成数算（含试跑的前 2 案）：试跑 2 案后放量，总数到上限就停，预算再多也不跑。"""
    arm = _arm("RC", cap=1000.0)
    arm.max_cases = 5
    _runner(tmp_path, [arm], Fake(), Clock(), mode="pilot").run()
    fake = Fake()
    res = _runner(tmp_path, [arm], fake, Clock(), mode="full", start=T0 - timedelta(hours=20)).run()
    assert [c for _, c in fake.calls] == ["c002", "c003", "c004"]
    assert res["RC"]["done"] == 5 and "案例数上限 5" in res["RC"]["stopped"]
    fake2 = Fake()
    _runner(tmp_path, [arm], fake2, Clock(), mode="full", start=T0 - timedelta(hours=20)).run()
    assert fake2.calls == []                                                   # 重起也不超过上限


def test_rc_case_cap_is_preregistered_upper_bound():
    """RC 写死 1,020 案（预登记 RC 区间 420–1,020 的上界，主控 11-01 决定）；GLM 两臂只由预算决定。"""
    assert tx.RC_MAX_CASES == 1020 and tx.ARMS["RC"].max_cases == 1020
    assert tx.ARMS["RG"].max_cases is None and tx.ARMS["RGX"].max_cases is None
    assert tx.RC_MAX_CASES * 0.072 < tx.ARMS["RC"].soft_cap                    # 按试跑单价约 73.4 美元，在软上限之内


def test_three_consecutive_errors_stop_the_arm(tmp_path):
    fake = Fake(error_at={"c001", "c002", "c003"})
    res = _runner(tmp_path, [_arm("RC", cap=100.0)], fake, Clock(), mode="full", start=T0 - timedelta(hours=20)).run()
    assert "连续 3 案出错" in res["RC"]["stopped"] and res["RC"]["done"] == 4


def test_deadline_and_pool_exhaustion(tmp_path):
    fake = Fake()
    res = _runner(tmp_path, [_arm("RC", cap=100.0, hours=1)], fake, Clock(T0 + timedelta(hours=2)), mode="full", start=T0).run()
    assert "截止" in res["RC"]["stopped"] and fake.calls == []
    res = _runner(tmp_path / "b", [_arm("RC", cap=100.0)], Fake(), Clock(), mode="full", start=T0 - timedelta(hours=20), n=3).run()
    assert "案例池跑完" in res["RC"]["stopped"] and res["RC"]["done"] == 3
    with pytest.raises(ValueError, match="start"):
        _runner(tmp_path / "c", [_arm("RC")], Fake(), Clock(), mode="full").run()


def test_arm_config_matches_budget_plan():
    rc, rg, rgx = tx.ARMS["RC"], tx.ARMS["RG"], tx.ARMS["RGX"]
    assert (rc.provider, rc.model, rc.soft_cap, rc.deadline, rc.effort) == ("claude", "claude-sonnet-5-5", 75.0,
                                                                            "2026-11-13T00:00:00+08:00", "high")
    assert (rg.model, rg.soft_cap, rg.deadline) == ("glm-5.3-flash", 14_850_000, "2026-11-28T00:00:00+08:00")
    assert (rgx.model, rgx.soft_cap, rgx.deadline) == ("glm-5.3-flashx", 2_970_000, "2026-11-28T00:00:00+08:00")
    import yaml
    cfg = yaml.safe_load((ROOT / "configs/v2/llm_budget.yaml").read_text(encoding="utf-8"))
    assert rc.soft_cap <= cfg["claude"]["cap_usd"] - 5.0 and rc.deadline[:10] <= cfg["claude"]["window"]["end"]
    for a in (rg, rgx):
        p = cfg["glm"]["packs"][a.model]
        assert a.soft_cap < p["tokens"] and a.deadline[:10] < p["expires_on"]


# ---------------------------------------------------------------------------- 真实调用闸门（不会走到联网）
def _ck(tmp_path, status):
    p = tmp_path / "ck.json"
    p.write_text(json.dumps({"epics": [{"phases": [{"tasks": [{"id": "U12", "status": status}]}]}]}), encoding="utf-8")
    return p


def test_u12_gate_and_full_needs_approval(tmp_path, monkeypatch):
    assert tx.u12_completed(_ck(tmp_path, "completed")) and not tx.u12_completed(_ck(tmp_path, "verifying"))
    (tmp_path / "holdout8").mkdir()
    (tmp_path / "holdout8" / "cases.json").write_text(json.dumps(_cases(3)), encoding="utf-8")
    monkeypatch.setattr(tx, "OUT", tmp_path)
    monkeypatch.setattr(tx, "real_parts", lambda *a, **k: pytest.fail("不该走到真实调用"))
    monkeypatch.setattr(tx, "u12_completed", lambda path=None: False)
    with pytest.raises(SystemExit, match="U12"):
        tx.main(["run", "--mode", "pilot"])
    monkeypatch.setattr(tx, "u12_completed", lambda path=None: True)
    with pytest.raises(SystemExit, match="approval"):
        tx.main(["run", "--mode", "full"])
    assert not (tmp_path / "pacing.json").exists() and not (tmp_path / "runs_manifest.jsonl").exists()


def test_summary_same_fields_as_run_t054_plus_costs():
    rows = [{"recall": 1.0, "verified_share": 1.0, "problem_share": 0.0, "n_claims": 20, "secs": 10, "cost_usd": 0.1,
             "n_withheld": 0}, {"recall": 0.5, "verified_share": 0.9, "problem_share": 0.1, "n_claims": 10, "secs": 20,
                                "cost_usd": 0.2, "n_withheld": 2}, {"abstained": True, "recall": 0.0, "secs": 5, "cost_usd": 0.05}]
    s = tx.summarize(rows, tx.ARMS["RC"])
    src = (ROOT / "scripts/line_a/run_t054.py").read_text(encoding="utf-8")
    for k in ("n_cases", "n_ok", "abstain_rate", "mean_recall", "mean_verified_share", "mean_problem_share", "repair_used",
              "mean_n_claims", "mean_n_model_claims", "mean_model_problem_share", "secs_mean"):
        assert f'"{k}"' in src and k in s
    assert s["n_ok"] == 2 and s["mean_recall"] == 0.75 and s["cost_usd_total"] == pytest.approx(0.35)
    assert s["withheld"] == {"cases": 1, "problem_claims_in_those_cases": 1} and s["pit_versions"] is True


# ---------------------------------------------------------------------------- 启动脚本（只测参数校验，不起单元）
@pytest.mark.parametrize("args", [[], ["bogus"], ["full", "RC"], ["pilot", "RC;rm -rf /"], ["full", "RX", "ok"]])
def test_batch_script_rejects_bad_args_before_starting_anything(args):
    sh = ROOT / "scripts/v2/t054_ext_batch.sh"
    assert subprocess.run(["bash", "-n", str(sh)]).returncode == 0
    r = subprocess.run(["bash", str(sh), *args], capture_output=True, text=True, timeout=30)
    assert r.returncode == 2 and "started" not in r.stdout


def test_batch_script_uses_transient_unit_not_cron():
    src = (ROOT / "scripts/v2/t054_ext_batch.sh").read_text(encoding="utf-8")
    assert "systemd-run --user" in src and "crontab" not in src and "MemoryMax=" in src
    body = "\n".join(ln for ln in src.splitlines() if not ln.lstrip().startswith("#"))
    assert "cron" not in body
    # 不写死工作树：代码位置由脚本自身所在的仓库决定（主控在 qmv2-integration 下放量）
    assert "qmv2-gamma" not in src and "qmv2-integration" not in src and 'REPO=$(cd "$(dirname "$0")/../.." && pwd)' in src
    # 优雅停止（U16 Judge N3）：stop 写 STOP 文件；systemctl stop 时等在途一案；启动时清掉旧 STOP
    assert 'touch "$OUTD/STOP"' in src and "TimeoutStopSec=" in src and 'trap ":" TERM' in src and 'rm -f "$OUTD/STOP"' in src


def test_batch_wrapper_waits_for_child_on_sigterm_and_records_rc(tmp_path):
    """启动脚本里 systemd 单元的外层 bash：收到 SIGTERM 时等子进程跑完，再照常写 .rc（用替身子进程，不起单元）。"""
    src = (ROOT / "scripts/v2/t054_ext_batch.sh").read_text(encoding="utf-8")
    line = next(ln for ln in src.splitlines() if ln.strip().startswith("/bin/bash -c 'trap"))
    body = line.strip()[len("/bin/bash -c '"):-1]
    child = tmp_path / "child.py"
    child.write_text(textwrap.dedent("""
        import signal, sys, time
        got = []
        signal.signal(signal.SIGTERM, lambda *a: got.append(1))
        open(sys.argv[-1], "w").write("started")
        end = time.time() + 2.0
        while time.time() < end:          # "在途的一案"：收到 SIGTERM 也要跑完
            time.sleep(0.05)
        open(sys.argv[-1], "w").write("finished" + ("-after-term" if got else ""))
        sys.exit(0)
    """), encoding="utf-8")
    marker = tmp_path / "marker"
    py = "/home/lenovo/miniforge3/envs/qm-gpu/bin/python"
    body = body.replace('"\'"$PY"\'" scripts/v2/t054_ext.py run --mode "$U16_MODE" --arms "$U16_ARMS" --approval "$U16_APPROVAL"',
                        f'{py} {child} {marker}')
    assert str(child) in body
    log = tmp_path / "w.log"
    import os
    import signal
    import time as _t
    p = subprocess.Popen(["/bin/bash", "-c", body], env={**os.environ, "U16_LOG": str(log)}, start_new_session=True)
    for _ in range(100):
        if marker.exists():
            break
        _t.sleep(0.05)
    os.killpg(p.pid, signal.SIGTERM)                                           # systemd 的做法：整组发 SIGTERM
    p.wait(timeout=20)
    assert marker.read_text() == "finished-after-term"
    assert (tmp_path / "w.log.rc").read_text().strip() == "0"


# ---------------------------------------------------------------------------- U16 Judge 的跟进
def test_n3_stop_request_exits_between_cases_and_records_state(tmp_path):
    """优雅停止：只在两案之间检查；在途的一案跑完、记账后才退出；runner_state.json 记下停止原因（健康检查读）。"""
    fake, flag = Fake(), {"v": False}

    def run_case(arm, c):
        rec = fake.run_case(arm, c)
        flag["v"] = True                                                       # 跑这一案的过程中收到停止请求
        return rec
    r = tx.Runner([_arm("RC", cap=100.0), _arm("RG", unit="tokens", cap=100.0)], _cases(), tmp_path, fake.used_fn, run_case,
                  mode="full", start=T0 - timedelta(hours=20), now_fn=Clock().now, sleep_fn=lambda s: None,
                  log=lambda s: None, stop_fn=lambda: flag["v"])
    res = r.run()
    assert fake.calls == [("RC", "c000")] and res["RC"]["done"] == 1
    assert all("停止请求" in v["stopped"] for v in res.values())
    st = json.loads((tmp_path / "runner_state.json").read_text(encoding="utf-8"))
    assert st["arms"]["RC"]["done"] == 1 and "停止请求" in st["arms"]["RG"]["stopped"]
    assert len((tmp_path / "t054_RC_holdout8" / "results.jsonl").read_text(encoding="utf-8").splitlines()) == 1


def test_n6_case_log_line_has_no_metrics(tmp_path):
    lines = []
    fake = Fake()
    tx.Runner([_arm("RC")], _cases(), tmp_path, fake.used_fn, fake.run_case, mode="pilot", now_fn=Clock().now,
              sleep_fn=lambda s: None, log=lines.append).run()
    case_lines = [json.loads(x) for x in lines if x.startswith("{")]
    assert len(case_lines) == 2
    for x in case_lines:
        assert set(x) == {"arm", "case_id", "cost_usd", "tokens", "secs", "used_after"}


def test_n2_pilot_cases_capped_and_stop_file_blocks_start(tmp_path, monkeypatch):
    (tmp_path / "holdout8").mkdir()
    (tmp_path / "holdout8" / "cases.json").write_text(json.dumps(_cases(3)), encoding="utf-8")
    monkeypatch.setattr(tx, "OUT", tmp_path)
    monkeypatch.setattr(tx, "real_parts", lambda *a, **k: pytest.fail("不该走到真实调用"))
    monkeypatch.setattr(tx, "u12_completed", lambda path=None: True)
    for n in ("6", "1200", "0"):
        with pytest.raises(SystemExit, match="试跑每臂"):
            tx.main(["run", "--mode", "pilot", "--pilot-cases", n])
    (tmp_path / tx.STOP_FILE).write_text("", encoding="utf-8")
    with pytest.raises(SystemExit, match="STOP"):
        tx.main(["run", "--mode", "pilot", "--pilot-cases", "2"])
    assert not (tmp_path / "runs_manifest.jsonl").exists() and not (tmp_path / "pacing.json").exists()


def test_status_progress_has_no_metrics(tmp_path, monkeypatch):
    d = tmp_path / "t054_RC_holdout8"
    d.mkdir(parents=True)
    d.joinpath("results.jsonl").write_text(json.dumps({"case_id": "a", "status": "ok", "recall": 0.9, "cost_usd": 0.07}) + "\n"
                                           + json.dumps({"case_id": "b", "status": "error: X", "recall": 0.0, "cost_usd": 0.0}) + "\n",
                                           encoding="utf-8")
    p = tx.progress(tmp_path)
    assert p["arms"]["RC"] == {"done": 2, "n_error": 1, "cost_usd": 0.07, "tokens": 0, "max_cases": 1020}
    assert "recall" not in json.dumps(p) and p["stop_file"] is False
    monkeypatch.setattr(tx, "OUT", tmp_path)                                  # `t054_ext.py status` 的输出也一样
    import contextlib
    import io
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert tx.main(["status"]) == 0
    out = buf.getvalue()
    assert json.loads(out)["arms"]["RC"]["done"] == 2
    for k in ("recall", "verified", "problem", "abstain", "mean_"):
        assert k not in out


def test_summary_separates_errors_from_abstentions():
    rows = [{"status": "ok", "recall": 1.0, "verified_share": 1, "problem_share": 0, "secs": 1},
            {"status": "abstain", "abstained": True, "recall": 0.0, "secs": 1},
            {"status": "error: ConnectError", "abstained": True, "recall": 0.0, "secs": 1}]
    s = tx.summarize(rows, tx.ARMS["RG"])
    assert (s["n_error"], s["n_abstain"], s["abstain_rate"]) == (1, 1, pytest.approx(2 / 3))      # 主口径与 R7 相同
    assert s["excluding_errors"] == {"n_cases": 2, "abstain_rate": 0.5, "mean_recall": 1.0}


# ---------------------------------------------------------------------------- N12：real_parts（替身 run_slice、临时账本、真 ProviderBudget）
def _registered_pit(pit, monkeypatch, built="2026-10-22"):
    """替身的登记快照：pit/manifest.json，并把登记的 sha256 换成它的（run_case 开始时核对 manifest 与登记值）。"""
    import hashlib
    pit.mkdir(parents=True, exist_ok=True)
    (pit / "manifest.json").write_text(f'{{"built": "{built}"}}', encoding="utf-8")
    monkeypatch.setattr(tx, "LAKE_PIT_MANIFEST_SHA256", hashlib.sha256((pit / "manifest.json").read_bytes()).hexdigest())
    return pit


def _real(tmp_path, monkeypatch, behaviours, pins):
    from quantmind.line_a.harness import evalset, slices
    _registered_pit(tmp_path / "pit", monkeypatch)

    def pin():
        pins.append(1)
        return tmp_path / "pit"
    monkeypatch.setattr(tx, "pinned_lake_pit", pin)
    monkeypatch.setattr(evalset, "gold_facts_a1", lambda lake, t, d: [])

    def fake_run_slice(llm, dt, ticker, role, out_root, **kw):
        assert dt.pit_versions is True and dt.lake_pit == tmp_path / "pit" and role == "A1" and kw["aids"] == frozenset()
        b = behaviours.pop(0)
        if b is not None:
            raise b
        return {"output": None, "checks": [], "status": "abstain", "cost_rmb": 0.0, "errors": [], "steps": [],
                "evidence": {"e1": {"evidence_id": "e1", "v": 1}}, "path": None}
    monkeypatch.setattr(slices, "run_slice", fake_run_slice)
    return tx.real_parts(tmp_path / "lake", tmp_path / "out", ledger_dir=tmp_path / "ledger",
                         key_fn_for=lambda env: (lambda: "FAKE-KEY"))


def test_n12_real_parts_reraises_budget_and_tls_m4c(tmp_path, monkeypatch):
    behaviours, pins = [], []
    used, run_case = _real(tmp_path, monkeypatch, behaviours, pins)
    c = {"case_id": "c1", "as_of": "20240101", "ticker": "600000.SH"}
    for exc in (hl.BudgetExceededError("Claude 已用 … > 上限"), hl.TLSInterceptionError("cert")):
        behaviours.append(exc)
        with pytest.raises(type(exc)):
            run_case(tx.ARMS["RC"], c)                                       # 不能当作"该案出错"吞掉
    for exc in (RuntimeError("boom"), hl.PrivateContentError("marker"), hl.ProviderNotSentError("no key")):
        behaviours.append(exc)
        rec = run_case(tx.ARMS["RG"], c)
        assert rec["status"] == f"error: {type(exc).__name__}"
    behaviours.append(None)
    rec = run_case(tx.ARMS["RC"], c)
    assert rec["status"] == "abstain" and rec["pit_versions"] is True and rec["lake_pit"] == "20261022"
    assert rec["evidence_sha256"] == hl._sha(hl.canonical({"e1": {"evidence_id": "e1", "v": 1}}))
    assert rec["cost_usd"] == 0.0 and used(tx.ARMS["RC"]) == 0.0


def test_n12_real_parts_pins_lake_pit_every_case_m10(tmp_path, monkeypatch):
    behaviours, pins = [None, None, None], []
    _, run_case = _real(tmp_path, monkeypatch, behaviours, pins)
    for i in range(3):
        run_case(tx.ARMS["RG"], {"case_id": f"c{i}", "as_of": "20240101", "ticker": "600000.SH"})
    assert len(pins) == 3                                                      # 每案都核对一次
    monkeypatch.setattr(tx, "pinned_lake_pit", lambda: (_ for _ in ()).throw(tx.SnapshotError("gone")))
    behaviours.append(None)
    with pytest.raises(tx.SnapshotError):
        run_case(tx.ARMS["RG"], {"case_id": "c9", "as_of": "20240101", "ticker": "600000.SH"})
    assert behaviours == [None]                                                # 快照不对：run_slice 一次都没调


@pytest.mark.parametrize("how", ["first_switch", "manifest_changed", "switch_and_back"])
def test_case_is_dropped_and_all_arms_stop_when_lake_pit_moves_mid_case(tmp_path, monkeypatch, how):
    """U15 Judge 跟进 2：案中途切指针（第一次切换：data/lake_pit 原目录改名、变成链接；manifest 变了；切过去又切回来）→
    SnapshotMovedError：这一案不写、不记完成，全部臂停；没切的案照常写。"""
    import json as _json
    data = tmp_path / "data"
    pit = _registered_pit(data / "lake_pit", monkeypatch)
    snaps = data / "lake_pit_snapshots"
    (snaps / "20261101").mkdir(parents=True)
    (snaps / "20261101" / "manifest.json").write_text('{"built": "2026-11-07"}', encoding="utf-8")
    monkeypatch.setattr(tx, "DATA", data)
    from quantmind.line_a.harness import evalset, slices
    monkeypatch.setattr(tx, "pinned_lake_pit", lambda: pit.resolve())                          # 第一次切换前：就是 data/lake_pit 本身
    monkeypatch.setattr(evalset, "gold_facts_a1", lambda lake, t, d: [])
    calls = []

    def fake_run_slice(llm, dt, ticker, role, out_root, **kw):
        calls.append(dt.lake_pit)
        if len(calls) == 2:                                                                      # 第二案进行中切换
            if how == "first_switch":
                pit.rename(snaps / "20261022")
                pit.symlink_to("lake_pit_snapshots/20261101")
            elif how == "manifest_changed":
                (pit / "manifest.json").write_text('{"built": "x"}', encoding="utf-8")
            with (snaps / "_pointer_log.jsonl").open("a", encoding="utf-8") as f:
                f.write(_json.dumps({"to": "20261101"}) + "\n")
        return {"output": None, "checks": [], "status": "abstain", "cost_rmb": 0.0, "errors": [], "steps": [], "evidence": None, "path": None}
    monkeypatch.setattr(slices, "run_slice", fake_run_slice)
    _, run_case = tx.real_parts(tmp_path / "lake", tmp_path / "out", ledger_dir=tmp_path / "ledger",
                                key_fn_for=lambda env: (lambda: "FAKE-KEY"))
    c = {"case_id": "c1", "as_of": "20240101", "ticker": "600000.SH"}
    assert run_case(tx.ARMS["RG"], c)["status"] == "abstain"                                   # 没切：照常
    with pytest.raises(tx.SnapshotMovedError, match="c2"):
        run_case(tx.ARMS["RG"], {**c, "case_id": "c2"})
    # Runner：SnapshotMovedError 是 SnapshotError，这一案不写、不记完成，全部臂停
    fake = Fake(raise_at=1, exc=tx.SnapshotMovedError("c000 moved"))
    (tmp_path / "o2").mkdir()
    res = _runner(tmp_path / "o2", [_arm("RC", cap=100.0), _arm("RG", unit="tokens", cap=100.0)], fake, Clock(),
                  mode="full", start=T0 - timedelta(hours=20)).run()
    assert all("lake_pit" in v["stopped"] for v in res.values()) and all(v["done"] == 0 for v in res.values())
    assert not list((tmp_path / "o2").rglob("results.jsonl"))


def _switch_now(pit, snaps):
    import json as _json
    pit.rename(snaps / "20261022")
    pit.symlink_to("lake_pit_snapshots/20261101")
    with (snaps / "_pointer_log.jsonl").open("a", encoding="utf-8") as f:
        f.write(_json.dumps({"to": "20261101"}) + "\n")


def _moved_setup(tmp_path, monkeypatch):
    data = tmp_path / "data"
    pit = _registered_pit(data / "lake_pit", monkeypatch)
    snaps = data / "lake_pit_snapshots"
    (snaps / "20261101").mkdir(parents=True)
    (snaps / "20261101" / "manifest.json").write_text('{"built": "2026-11-07"}', encoding="utf-8")
    monkeypatch.setattr(tx, "DATA", data)
    from quantmind.line_a.harness import evalset, slices
    monkeypatch.setattr(evalset, "gold_facts_a1", lambda lake, t, d: [])
    return pit, snaps, slices


def test_toctou_switch_between_pin_check_and_state_capture_is_detected(tmp_path, monkeypatch):
    """Judge T1（移植 ~/c3_scratch/judge_u15/test_judge_moved.py 的 TOCTOU 用例，期望反过来）：pinned_lake_pit() 核对完 sha、
    返回 data/lake_pit 之后、取状态之前指针被切走 → 开始与结束的状态都是 20261101，彼此相等；
    现在开始时就和登记的 sha256 比，SnapshotMovedError，run_slice 一次都不调（这一案不花钱）。"""
    pit, snaps, slices = _moved_setup(tmp_path, monkeypatch)
    seen = []

    def pinned():
        p = pit.resolve()                     # 真实 pinned_lake_pit() 在第一次切换前返回的就是它（sha 已核对）
        _switch_now(pit, snaps)               # 切换正好落在核对之后
        return p
    monkeypatch.setattr(tx, "pinned_lake_pit", pinned)
    monkeypatch.setattr(slices, "run_slice", lambda *a, **k: seen.append(1))
    _, run_case = tx.real_parts(tmp_path / "lake", tmp_path / "out", ledger_dir=tmp_path / "ledger",
                                key_fn_for=lambda env: (lambda: "FAKE-KEY"))
    with pytest.raises(tx.SnapshotMovedError, match="开始时"):
        run_case(tx.ARMS["RG"], {"case_id": "c1", "as_of": "20240101", "ticker": "600000.SH"})
    assert seen == []


def test_pointer_log_is_ignored_once_the_pinned_path_is_a_fixed_snapshot_dir(tmp_path, monkeypatch):
    """Judge T2：第一次切换之后 T-054 读 lake_pit_snapshots/20261022 这个真实目录，指针再怎么切都动不了它，
    指针日志变大不算（原来会误报、全部停）；真实路径和 manifest 照样核对。"""
    pit, snaps, slices = _moved_setup(tmp_path, monkeypatch)
    _switch_now(pit, snaps)                                                      # 批跑开始前已经第一次切换
    home = snaps / "20261022"
    monkeypatch.setattr(tx, "pinned_lake_pit", lambda: home.resolve())
    act = {"what": "log"}

    def fake_run_slice(llm, dt, ticker, role, out_root, **kw):
        import json as _json
        if act["what"] == "log":                                                 # 案中途指针来回切：只有日志变
            with (snaps / "_pointer_log.jsonl").open("a", encoding="utf-8") as f:
                f.write(_json.dumps({"to": "20261022"}) + "\n")
        else:                                                                    # 登记快照本身的 manifest 被改
            (home / "manifest.json").write_text('{"built": "x"}', encoding="utf-8")
        return {"output": None, "checks": [], "status": "abstain", "cost_rmb": 0.0, "errors": [], "steps": [], "evidence": None, "path": None}
    monkeypatch.setattr(slices, "run_slice", fake_run_slice)
    _, run_case = tx.real_parts(tmp_path / "lake", tmp_path / "out", ledger_dir=tmp_path / "ledger",
                                key_fn_for=lambda env: (lambda: "FAKE-KEY"))
    c = {"case_id": "c1", "as_of": "20240101", "ticker": "600000.SH"}
    assert run_case(tx.ARMS["RG"], c)["status"] == "abstain"
    assert tx.snapshot_state(home)["pointer_log_bytes"] is None
    act["what"] = "manifest"
    with pytest.raises(tx.SnapshotMovedError):
        run_case(tx.ARMS["RG"], {**c, "case_id": "c2"})


@pytest.mark.parametrize(("arm_name", "outside"), [("RC", "2026-11-15"), ("RG", "2026-11-30"), ("RGX", "2026-11-30")])
def test_b2_runner_outside_window_replays_hits_and_stops_on_first_miss_without_sending(tmp_path, monkeypatch, arm_name, outside):
    """Judge P6.5-U19 B2：缓存命中不查窗口后，t054_ext 不会多发请求。
    真实的 real_parts + Runner + ProviderBudget，只替身 httpx.post 和 run_slice。窗口内发 2 次；窗口外重跑：
    这 2 案命中缓存（0 次发送、0 花费），第 3 案未命中被硬预算拒绝，臂停止，总发送数仍是 2。"""
    import httpx

    from quantmind.line_a.harness import evalset, slices
    day = {"v": "2026-11-05"}
    sends = []
    arm = tx.ARMS[arm_name]

    def post(url, json=None, timeout=None, headers=None, **kw):
        sends.append(json)
        data = ({"model": arm.model, "stop_reason": "end_turn", "content": [{"type": "text", "text": "{}"}],
                 "usage": {"input_tokens": 100, "output_tokens": 20}} if arm.provider == "claude" else
                {"model": arm.model, "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
                 "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}})
        return SimpleNamespace(status_code=200, json=lambda: data, text="")
    monkeypatch.setattr(httpx, "post", post)

    class DayBudget(hl.ProviderBudget):
        def __init__(self, cfg, **kw):
            super().__init__(cfg, today=lambda: day["v"], today_bj=lambda: day["v"], **kw)
    monkeypatch.setattr(hl, "ProviderBudget", DayBudget)
    monkeypatch.setattr(tx, "pinned_lake_pit", lambda: _registered_pit(tmp_path / "pit", monkeypatch))
    monkeypatch.setattr(evalset, "gold_facts_a1", lambda lake, t, d: [])

    def fake_run_slice(llm, dt, ticker, role, out_root, **kw):       # 和 A1 单次调用一样，只调一次 llm.chat
        res = llm.chat([{"role": "user", "content": f"{ticker} {dt.as_of}"}], max_tokens=64, meta={"ticker": ticker})
        return {"output": None, "checks": [], "status": "abstain", "cost_rmb": 0.0, "errors": [], "steps": [],
                "evidence": {"cached": res.cached}, "path": None}
    monkeypatch.setattr(slices, "run_slice", fake_run_slice)
    used, run_case = tx.real_parts(tmp_path / "lake", tmp_path / "out", ledger_dir=tmp_path / "ledger",
                                   key_fn_for=lambda env: (lambda: "FAKE-KEY"))
    cases = [{"case_id": f"c{i}", "as_of": f"2024010{i}", "ticker": "600000.SH", "order": i} for i in range(1, 5)]

    def runner():
        return tx.Runner([arm], cases, tmp_path / "out", used, run_case, log=lambda s: None)
    r = runner()
    st = r.state[arm.name]
    r.step(st)
    r.step(st)
    assert len(sends) == 2 and not st.stopped
    used_before = used(arm)
    (tmp_path / "out" / f"t054_{arm.name}_{tx.SET_NAME}" / "results.jsonl").unlink()     # 模拟结果没写下来：这 2 案要重跑
    day["v"] = outside
    r = runner()
    st = r.state[arm.name]
    r.step(st)
    r.step(st)
    assert not st.stopped and len(sends) == 2                        # 2 案都命中缓存，没有发送
    r.step(st)
    assert "硬预算拒绝" in st.stopped and len(sends) == 2              # 第 3 案未命中：拒绝，0 次发送，这个臂停
    rows = [json.loads(x) for x in (tmp_path / "out" / f"t054_{arm.name}_{tx.SET_NAME}" / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [x["case_id"] for x in rows] == ["c1", "c2"] and all(x["cost_usd"] == 0.0 and x["tokens"] == 0 for x in rows)
    day["v"] = "2026-11-05"
    assert used(arm) == pytest.approx(used_before)                   # 窗口外回放不写花费


def test_v2_health_script_syntax_and_u16_section():
    src = (ROOT / "scripts/v2/v2_health.sh").read_text(encoding="utf-8")
    assert subprocess.run(["bash", "-n", str(ROOT / "scripts/v2/v2_health.sh")]).returncode == 0
    assert "qm-u16-t054ext" in src and "runner_state.json" in src and "recall" not in src
