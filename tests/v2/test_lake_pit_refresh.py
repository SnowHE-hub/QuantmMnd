"""V2 U15：lake_pit 刷新（只写新快照、全部取完才发布、限速、TLS 就停）与"当前快照"指针（符号链接，路径不变则输出逐字节不变）.

全部用临时目录与替身接口，不访问网络、不读 token 文件以外的东西（token 文件是临时目录里的假文件）。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import ssl
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from quantmind.data.tushare_provider import DataProviderError  # noqa: E402
from scripts.v2 import lake_pit_pointer as ptr  # noqa: E402
from scripts.v2 import refresh_lake_pit as rl  # noqa: E402

TICKERS = ["000001.SZ", "000002.SZ", "600000.SH"]


def fake_root(tmp_path: Path, with_current: bool = True) -> Path:
    root = tmp_path / "qm"
    lake = root / "data/lake"
    lake.mkdir(parents=True)
    for t in ("income", "balancesheet", "cashflow", "fina_indicator_full", "stock_basic_full"):
        pd.DataFrame({"ts_code": TICKERS}).to_parquet(lake / f"{t}.parquet")
    (root / "api_key.txt").write_text("TUSHARE_TOKEN：fake-token-for-tests\n", encoding="utf-8")
    if with_current:
        cur = root / "data/lake_pit"
        cur.mkdir()
        (cur / "income.parquet").write_bytes(b"old-income")
        (cur / "manifest.json").write_text(json.dumps({"built": "2026-10-22T12:53:29", "tables": {
            api: {"rows": 3, "tickers": 3, "sha256": "x"} for api in rl.ffv.SPEC}}), encoding="utf-8")
    return root


def rows_for(api: str, ts: str) -> pd.DataFrame:
    cols = rl.ffv.SPEC[api].split(",")
    r = dict.fromkeys(cols, None)
    r.update(ts_code=ts, ann_date="20261028", end_date="20260930")
    for c in cols:
        if c not in ("ts_code", "ann_date", "f_ann_date", "end_date", "report_type", "comp_type", "end_type", "update_flag"):
            r[c] = 1.0
    if "f_ann_date" in r:
        r.update(f_ann_date="20261028", report_type="1", update_flag="1")
    return pd.DataFrame([r])


@pytest.fixture
def provider(monkeypatch):
    """替身 tushare_provider._call：记录每次调用；behaviour(api, ts) 返回 DataFrame 或抛异常。"""
    from quantmind.data import tushare_provider as tp
    monkeypatch.setattr(tp, "_MIN_INTERVAL", tp._MIN_INTERVAL)       # 结束后还原
    monkeypatch.setenv("TUSHARE_TOKEN", "restore-me")
    monkeypatch.delenv("TUSHARE_HI_URL", raising=False)
    calls = []
    state = {"behaviour": lambda api, ts: rows_for(api, ts)}

    def fake(api_name, max_attempts=4, **kw):
        calls.append((api_name, kw["ts_code"], max_attempts))
        return state["behaviour"](api_name, kw["ts_code"])
    monkeypatch.setattr(tp, "_call", fake)
    return tp, calls, state


def run(root, *extra):
    # 端到端测试不受禁跑时段影响（否则在禁跑时段里跑测试会真的 sleep）；禁跑时段另有测试
    return rl.main(["--data-root", str(root), "--date", "20261101", "--retry-wait", "0", "--blackout", "none", *extra])


def test_blackout_windows_default_and_wait():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("Australia/Sydney")
    w = rl.parse_blackout(rl.BLACKOUT_DEFAULT)
    assert w == [(15, 210), (260, 330), (440, 495), (575, 605), (620, 660), (700, 750)]
    assert rl.parse_blackout("none") == []
    at = lambda h, m, s=0: datetime(2026, 11, 2, h, m, s, tzinfo=tz)            # noqa: E731
    assert rl.blackout_wait(at(0, 14, 59), w) == 0
    assert rl.blackout_wait(at(0, 15), w) == (210 - 15) * 60                      # 00:15 → 03:30
    assert rl.blackout_wait(at(3, 29), w) == 60
    assert rl.blackout_wait(at(3, 30), w) == 0 and rl.blackout_wait(at(12, 30), w) == 0
    assert rl.blackout_wait(at(10, 30), w) == 30 * 60                             # v4 premarket 10:30 落在 10:20–11:00
    # 跨午夜、相邻时段连着等
    w2 = rl.parse_blackout("23:00-01:00,01:00-01:30")
    assert rl.blackout_wait(at(23, 30), w2) == (30 + 60 + 30) * 60
    with pytest.raises(ValueError):
        rl.parse_blackout("25:00-26:00")


def test_gate_pauses_before_a_call_and_lets_the_current_call_finish(tmp_path):
    """每次调用之前检查：落在禁跑时段就 sleep 到时段结束；已经开始的调用不被打断（检查只在调用之前）。"""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("Australia/Sydney")
    clock = {"t": datetime(2026, 11, 2, 0, 14, 55, tzinfo=tz)}
    slept = []

    def sleep(s):
        slept.append(s)
        clock["t"] += timedelta(seconds=s)
    gate = rl.Gate(rl.parse_blackout(rl.BLACKOUT_DEFAULT), clock=lambda: clock["t"], sleep=sleep, log=lambda *a: None)
    times = []

    def call(api, **kw):
        times.append(clock["t"])
        clock["t"] += timedelta(seconds=10)                                       # 一次调用 10 秒：第一次从 00:14:55 做到 00:15:05
        return rows_for(api, kw["ts_code"])
    has = {api: set() for api in rl.ffv.SPEC}
    f = rl.Fetcher(tmp_path, call, has, "20190101", "20261231", retries=0, retry_wait=0, sleep=sleep, log=lambda *a: None, gate=gate)
    assert f.run(["000001.SZ"]) == []
    assert times[0].strftime("%H:%M:%S") == "00:14:55"                            # 时段开始前发起的那一次照常做完
    assert all(t.strftime("%H:%M") >= "03:30" for t in times[1:])                 # 之后的调用都等到 03:30
    assert gate.pauses == 1 and slept[0] == pytest.approx((3 * 60 + 30) * 60 - (15 * 60 + 5))


def test_progress_lines_are_flushed_at_once(tmp_path, monkeypatch):
    """输出重定向到文件时 print 块缓冲（11-07 那次运行，进度行积到块满或进程结束才进日志）：进度行和禁跑暂停行都要立即写出。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    class Stream:
        def __init__(self):
            self.pending, self.flushed = "", ""

        def write(self, s):
            self.pending += s
            return len(s)

        def flush(self):
            self.flushed, self.pending = self.flushed + self.pending, ""

    out = Stream()
    monkeypatch.setattr(sys, "stdout", out)
    at = datetime(2026, 11, 2, 1, 0, tzinfo=ZoneInfo("Australia/Sydney"))
    paused = []

    def gate_sleep(s):                                    # 暂停的那一刻：禁跑行必须已经写出（Fetcher 之后的 flush 不能替它兜底）
        assert out.pending == "" and "进入禁跑时段" in out.flushed
        paused.append(s)
    gate = rl.Gate(rl.parse_blackout(rl.BLACKOUT_DEFAULT), clock=lambda: at, sleep=gate_sleep)
    has = {api: set() for api in rl.ffv.SPEC}

    def call(api, **kw):                                  # 每次调用开始时，之前的行都已写出
        assert out.pending == ""
        return rows_for(api, kw["ts_code"])
    f = rl.Fetcher(tmp_path, call, has, "20190101", "20261231", retries=0, retry_wait=0, sleep=lambda s: None, gate=gate)
    assert f.run(["000001.SZ"]) == []
    assert paused and out.pending == ""
    assert "[pass0] 1/1" in out.flushed


def test_stop_file_stops_after_the_current_ticker_and_resume_continues(tmp_path, provider):
    _, calls, state = provider
    root = fake_root(tmp_path)
    stage = root / "data/lake_pit_snapshots/.staging_20261101"

    def after_first(api, ts):
        if ts == "000001.SZ" and api == "fina_indicator":
            stage.mkdir(parents=True, exist_ok=True)
            (stage / "STOP").touch()                                              # 第一只取到最后一个接口时请求停止
        return rows_for(api, ts)
    state["behaviour"] = after_first
    assert run(root) == 7
    assert {t for _, t, _ in calls} == {"000001.SZ"} and len(calls) == len(rl.ffv.SPEC)     # 第一只取完才停
    runs = json.loads((stage / "_runs.json").read_text(encoding="utf-8"))["runs"]
    assert "stopped_by_request" in runs[-1] and not (root / "data/lake_pit_snapshots/20261101").exists()
    state["behaviour"] = lambda api, ts: rows_for(api, ts)
    assert run(root, "--note", "中途停过一次：加禁跑时段") == 0                     # 续拉：只补剩下的两只
    assert len(calls) == len(TICKERS) * len(rl.ffv.SPEC)
    prov = json.loads((root / "data/lake_pit_snapshots/20261101/_provenance.json").read_text(encoding="utf-8"))
    assert prov["runs"][-1]["note"] == "中途停过一次：加禁跑时段" and prov["runs"][-1]["stop_file_cleared_at_start"] is True
    assert prov["runs"][-1]["resumed_with_existing_raw_files"] == len(rl.ffv.SPEC)


def test_full_refresh_publishes_a_new_snapshot_and_leaves_current_untouched(tmp_path, provider):
    tp, calls, _ = provider
    root = fake_root(tmp_path)
    before = (root / "data/lake_pit/income.parquet").read_bytes()
    assert run(root) == 0
    snap = root / "data/lake_pit_snapshots/20261101"
    man = json.loads((snap / "manifest.json").read_text(encoding="utf-8"))
    assert {k: v["rows"] for k, v in man["tables"].items()} == dict.fromkeys(rl.ffv.SPEC, 3)
    prov = json.loads((snap / "_provenance.json").read_text(encoding="utf-8"))
    assert prov["snapshot_date"] == "20261101" and prov["runs"][-1]["params"]["rate_per_min"] == 12.0
    assert not (root / "data/lake_pit_snapshots/.staging_20261101").exists()
    assert (root / "data/lake_pit/income.parquet").read_bytes() == before                # 当前快照没动
    assert not (root / "data/lake_pit").is_symlink()
    # 限速：provider 全局最小间隔 = 60 / 12 = 5 秒；每次调用只尝试一次（重试由脚本做，先判 TLS）
    assert tp._MIN_INTERVAL >= 5.0 and {m for *_, m in calls} == {1}
    assert len(calls) == len(TICKERS) * len(rl.ffv.SPEC)
    assert "fake-token" not in json.dumps(prov)
    # 不覆盖：同一天再跑一次直接退出
    assert run(root) == 2


def test_rate_above_12_per_minute_is_refused(tmp_path, provider):
    with pytest.raises(SystemExit):
        run(fake_root(tmp_path), "--rate-per-min", "13")


def test_tls_error_stops_at_once_and_publishes_nothing(tmp_path, provider):
    _, calls, state = provider
    root = fake_root(tmp_path)

    def bad(api, ts):
        if ts == "000002.SZ":
            raise DataProviderError(
                "tushare income failed: HTTPSConnectionPool: Max retries exceeded (Caused by SSLError(SSLCertVerificationError("
                "1, '[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed')))")
        return rows_for(api, ts)
    state["behaviour"] = bad
    assert run(root) == 4
    assert not (root / "data/lake_pit_snapshots/20261101").exists()
    assert calls[-1][1] == "000002.SZ" and not any(t == "600000.SH" for _, t, _ in calls)      # 停在第一次 TLS 错误，后面不再调用
    runs = json.loads((root / "data/lake_pit_snapshots/.staging_20261101/_runs.json").read_text(encoding="utf-8"))["runs"]
    assert "tls_stop" in runs[-1]


def test_incomplete_fetch_is_not_published_and_can_resume(tmp_path, provider):
    _, calls, state = provider
    root = fake_root(tmp_path)

    def flaky(api, ts):
        if ts == "600000.SH" and api == "cashflow":
            raise RuntimeError("read timed out")
        return rows_for(api, ts)
    state["behaviour"] = flaky
    assert run(root) == 3
    assert not (root / "data/lake_pit_snapshots/20261101").exists()                     # 一条都不进快照目录
    n_first = len(calls)
    state["behaviour"] = lambda api, ts: rows_for(api, ts)
    assert run(root) == 0                                                                # 续跑：只补缺的那一份
    assert len(calls) - n_first == 1 and calls[-1][:2] == ("cashflow", "600000.SH")


def test_trial_run_never_publishes(tmp_path, provider):
    root = fake_root(tmp_path)
    with pytest.raises(SystemExit):
        run(root, "--max-tickers", "1")                                                  # 试跑必须 --no-publish
    assert run(root, "--max-tickers", "1", "--no-publish") == 6
    assert not (root / "data/lake_pit_snapshots/20261101").exists()


def test_completeness_gate_against_current_snapshot():
    prev = {"tables": {api: {"rows": 1000, "tickers": 100} for api in rl.ffv.SPEC}}
    ok = {"tables": {api: {"rows": 1010, "tickers": 100} for api in rl.ffv.SPEC}}
    assert rl.check_complete(ok, prev) == []
    shrunk = {"tables": {**ok["tables"], "income": {"rows": 500, "tickers": 60}}}
    assert len(rl.check_complete(shrunk, prev)) == 2


def test_tls_detection():
    assert rl.is_tls_error(ssl.SSLCertVerificationError("certificate verify failed"))
    try:
        try:
            raise ssl.SSLError("bad handshake")
        except ssl.SSLError as e:
            raise RuntimeError("tushare income failed") from e
    except RuntimeError as wrapped:
        assert rl.is_tls_error(wrapped)
    assert not rl.is_tls_error(TimeoutError("read timed out")) and not rl.is_tls_error(RuntimeError("抱歉，您每分钟最多访问该接口"))


# ---------------------------------------------------------------------------- 指针
def snapshot(root: Path, date: str, payload: bytes) -> Path:
    d = root / "data/lake_pit_snapshots" / date
    d.mkdir(parents=True)
    (d / "income.parquet").write_bytes(payload)
    (d / "manifest.json").write_text(json.dumps({"built": "x", "tables": {}}), encoding="utf-8")
    (d / "_provenance.json").write_text(json.dumps({"snapshot_date": date}), encoding="utf-8")
    return d


def sw(root, date, **kw):
    """读取方检查与 heavy 锁换成"没人在读"（真实检查另有测试）。"""
    return ptr.switch(root, date, log=lambda *a: None, check=lambda r: [], heavy_lock=None, **kw)


def test_pointer_defaults_to_1022_and_switch_is_reversible(tmp_path):
    root = fake_root(tmp_path)
    cur = root / "data/lake_pit"
    st0 = ptr.status(root)
    assert st0["current_snapshot"] == "20261022" and not st0["is_symlink"]
    m0 = os.stat(cur / "income.parquet").st_mtime_ns
    snapshot(root, "20261101", b"new-income")
    sw(root, "20261101", dry_run=True)
    assert not cur.is_symlink() and (cur / "income.parquet").read_bytes() == b"old-income"       # 试运行不动
    sw(root, "20261101")
    assert cur.is_symlink() and os.readlink(cur) == os.path.join("lake_pit_snapshots", "20261101")
    assert (cur / "income.parquet").read_bytes() == b"new-income"
    old = root / "data/lake_pit_snapshots/20261022"
    assert (old / "income.parquet").read_bytes() == b"old-income" and os.stat(old / "income.parquet").st_mtime_ns == m0   # rename：字节与 mtime 不变
    sw(root, "20261022")                                                                          # 回退
    assert (cur / "income.parquet").read_bytes() == b"old-income" and ptr.status(root)["current_snapshot"] == "20261022"
    log = (root / "data/lake_pit_snapshots/_pointer_log.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(x)["to"] for x in log] == ["20261101", "20261022"]
    with pytest.raises(SystemExit):
        sw(root, "20991231")


def test_unpublished_staging_cannot_be_switched_to(tmp_path):
    root = fake_root(tmp_path)
    (root / "data/lake_pit_snapshots/.staging_20261101").mkdir(parents=True)
    with pytest.raises(SystemExit):
        sw(root, ".staging_20261101")
    assert not (root / "data/lake_pit").is_symlink()


def test_switch_refuses_while_something_may_read_and_force_is_logged(tmp_path):
    """U15 Judge 跟进 1：可能有人在读就拒绝（真实目录原样不动）；--force-busy 才切，原因和检查结果写进日志。"""
    root = fake_root(tmp_path)
    cur = root / "data/lake_pit"
    snapshot(root, "20261101", b"new-income")
    busy = ["systemd 单元 qm-u16-t054ext.service 在运行"]
    rec = ptr.switch(root, "20261101", dry_run=True, log=lambda *a: None, check=lambda r: busy, heavy_lock=None)
    assert rec["busy"] == busy and not cur.is_symlink()                                          # 试运行报告读取方
    with pytest.raises(SystemExit, match="可能有人在读"):
        ptr.switch(root, "20261101", log=lambda *a: None, check=lambda r: busy, heavy_lock=None)
    assert not cur.is_symlink() and (cur / "income.parquet").read_bytes() == b"old-income"
    assert not (root / "data/lake_pit_snapshots/20261022").exists()
    ptr.switch(root, "20261101", log=lambda *a: None, check=lambda r: busy, heavy_lock=None, force="用户确认 U16 已停")
    assert cur.is_symlink() and (cur / "income.parquet").read_bytes() == b"new-income"
    rec = json.loads((root / "data/lake_pit_snapshots/_pointer_log.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert rec["forced"] == "用户确认 U16 已停" and rec["busy"] == busy


def test_switch_refuses_while_heavy_lock_is_held_and_holds_it_while_switching(tmp_path):
    import fcntl
    root = fake_root(tmp_path)
    snapshot(root, "20261101", b"new-income")
    lockf = tmp_path / "heavy.lock"
    with open(lockf, "a") as other:
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)                                        # 有重任务拿着锁
        with pytest.raises(SystemExit, match="heavy_run"):
            ptr.switch(root, "20261101", log=lambda *a: None, check=lambda r: [], heavy_lock=lockf, lock_wait_s=0)
        with pytest.raises(SystemExit, match="不越过这把锁"):                                    # --force-busy 越不过锁（Judge E）
            ptr.switch(root, "20261101", log=lambda *a: None, check=lambda r: [], heavy_lock=lockf, lock_wait_s=0,
                       force="想强切")
        rec = ptr.switch(root, "20261101", dry_run=True, log=lambda *a: None, check=lambda r: [], heavy_lock=lockf)
        assert "heavy_run" in rec["heavy_lock"]                                                  # 试运行不等锁，只报告
    assert not (root / "data/lake_pit").is_symlink()
    held = []

    def check(r):                                                                                 # 检查时锁在切换方手里
        with open(lockf, "a") as probe:
            try:
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                held.append(False)
            except OSError:
                held.append(True)
        return []
    ptr.switch(root, "20261101", log=lambda *a: None, check=check, heavy_lock=lockf)
    assert held == [True] and (root / "data/lake_pit").is_symlink()
    with open(lockf, "a") as after:                                                              # 切完就放
        fcntl.flock(after, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_heavy_lock_is_waited_for_until_free_or_timeout(tmp_path):
    """Judge E：heavy 锁平时几乎总有人拿着，切换像 flock -w 那样等它空出来；等到超时才拒绝。"""
    import fcntl
    lockf = tmp_path / "heavy.lock"
    other = open(lockf, "a")                                                                     # noqa: SIM115
    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
    t = {"now": 0.0, "sleeps": 0}

    def sleep(s):
        t["now"] += s
        t["sleeps"] += 1
        if t["sleeps"] == 3:
            other.close()                                                                       # 第 3 秒重任务结束、放锁
    f, why = ptr.take_heavy_lock(lockf, 60, sleep=sleep, clock=lambda: t["now"])
    assert why is None and f is not None and t["sleeps"] == 3
    f.close()
    held = open(lockf, "a")                                                                      # noqa: SIM115
    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    t.update(now=0.0, sleeps=0)
    f, why = ptr.take_heavy_lock(lockf, 5, sleep=lambda s: t.__setitem__("now", t["now"] + s), clock=lambda: t["now"])
    assert f is None and "5 秒" in why
    held.close()


def test_failed_exchange_leaves_no_orphan_link(tmp_path, monkeypatch):
    """Judge C1：renameat2 对调失败时，临时链接 data/.lake_pit.link.<pid> 要删掉，data/lake_pit 原样。"""
    root = fake_root(tmp_path)
    snapshot(root, "20261101", b"new-income")

    def boom(a, b):
        raise OSError(22, "exchange not supported")
    monkeypatch.setattr(ptr, "exchange", boom)
    with pytest.raises(OSError, match="exchange not supported"):
        sw(root, "20261101")
    cur = root / "data/lake_pit"
    assert not cur.is_symlink() and (cur / "income.parquet").read_bytes() == b"old-income"
    assert not [p for p in (root / "data").iterdir() if p.name.startswith(".lake_pit.link.")]
    assert not (root / "data/lake_pit_snapshots/20261022").exists()


def test_failed_rename_after_exchange_is_rolled_back(tmp_path, monkeypatch):
    """Judge C2：对调成功、改名到 lake_pit_snapshots/20261022 失败 → 对调回去（data/lake_pit 回到真实目录），删临时链接，抛出。"""
    root = fake_root(tmp_path)
    snapshot(root, "20261101", b"new-income")

    def boom(a, b):
        raise OSError(5, "rename failed")
    monkeypatch.setattr(ptr, "rename_noreplace", boom)
    with pytest.raises(OSError, match="rename failed"):
        sw(root, "20261101")
    cur = root / "data/lake_pit"
    assert not cur.is_symlink() and (cur / "income.parquet").read_bytes() == b"old-income"
    assert not [p for p in (root / "data").iterdir() if p.name.startswith(".lake_pit.link.")]
    assert not (root / "data/lake_pit_snapshots/20261022").exists()


def test_failed_rollback_logs_where_the_real_dir_is(tmp_path, monkeypatch):
    """Judge C2：改名失败、连对调回去也失败 → 真实目录还在临时路径下：把这个路径和两次的错误写进 _pointer_log.jsonl，SystemExit。"""
    root = fake_root(tmp_path)
    snapshot(root, "20261101", b"new-income")
    real_exchange, n = ptr.exchange, {"x": 0}

    def exchange_once(a, b):
        n["x"] += 1
        if n["x"] > 1:
            raise OSError(5, "exchange back failed")
        real_exchange(a, b)
    monkeypatch.setattr(ptr, "exchange", exchange_once)
    monkeypatch.setattr(ptr, "rename_noreplace", lambda a, b: (_ for _ in ()).throw(OSError(5, "rename failed")))
    with pytest.raises(SystemExit, match="要人工处理"):
        sw(root, "20261101")
    rec = json.loads((root / "data/lake_pit_snapshots/_pointer_log.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    hidden = Path(rec["hidden_real_dir"])
    assert hidden.name.startswith(".lake_pit.link.") and (hidden / "income.parquet").read_bytes() == b"old-income"
    assert "rename failed" in rec["error"] and "exchange back failed" in rec["error"] and rec["pointer_now"] == "lake_pit_snapshots/20261101"


def test_home_appearing_after_the_first_check_is_not_overwritten(tmp_path, monkeypatch):
    """Judge C2 TOCTOU：锁外检查之后 lake_pit_snapshots/20261022 才出现 → 锁内再查一次拒绝；对调之后才出现 → 不覆盖（RENAME_NOREPLACE），回滚。"""
    root = fake_root(tmp_path)
    snapshot(root, "20261101", b"new-income")
    home = root / "data/lake_pit_snapshots/20261022"
    cur = root / "data/lake_pit"

    def check(r):                                                                                 # 在锁内检查读取方时 home 出现了
        home.mkdir()
        return []
    with pytest.raises(SystemExit, match="已存在"):
        ptr.switch(root, "20261101", log=lambda *a: None, check=check, heavy_lock=None)
    assert not cur.is_symlink() and not list(home.iterdir())
    home.rmdir()
    real_exchange = ptr.exchange

    def exchange_then_appear(a, b):                                                              # 对调之后、改名之前 home 出现（空目录）
        real_exchange(a, b)
        if not home.exists():
            home.mkdir()
    monkeypatch.setattr(ptr, "exchange", exchange_then_appear)
    with pytest.raises(OSError):
        sw(root, "20261101")
    assert not cur.is_symlink() and (cur / "income.parquet").read_bytes() == b"old-income"      # 回滚
    assert home.is_dir() and not list(home.iterdir())                                           # 那个空目录没被覆盖
    assert not [p for p in (root / "data").iterdir() if p.name.startswith(".lake_pit.link.")]


def test_first_switch_never_leaves_lake_pit_missing(tmp_path, monkeypatch):
    """第一次切换：每一步之后 data/lake_pit 都存在（不再有 rename 与建链接之间的空档）。"""
    root = fake_root(tmp_path)
    cur = root / "data/lake_pit"
    snapshot(root, "20261101", b"new-income")
    seen = []

    def spy(name, fn):
        def wrapped(*a, **k):
            assert os.path.lexists(cur), f"{name} 之前 data/lake_pit 不存在"
            r = fn(*a, **k)
            seen.append((name, os.path.lexists(cur), cur.is_symlink()))
            return r
        return wrapped
    monkeypatch.setattr(ptr, "exchange", spy("exchange", ptr.exchange))
    monkeypatch.setattr(ptr.os, "rename", spy("rename", os.rename))
    monkeypatch.setattr(ptr.os, "replace", spy("replace", os.replace))
    sw(root, "20261101")
    assert seen and all(exists for _, exists, _ in seen)
    assert seen[0] == ("exchange", True, True)                                                   # 第一步就是原子对调成链接
    assert (cur / "income.parquet").read_bytes() == b"new-income"
    assert (root / "data/lake_pit_snapshots/20261022/income.parquet").read_bytes() == b"old-income"
    assert not list((root / "data").glob(".lake_pit.link.*"))


def test_switch_to_own_date_on_first_switch_is_a_noop(tmp_path):
    root = fake_root(tmp_path)
    rec = sw(root, "20261022")
    assert rec["noop"] and not (root / "data/lake_pit").is_symlink()


def test_busy_units_matches_reader_units_and_treats_unknown_as_busy():
    class R:
        def __init__(self, rc, out):
            self.returncode, self.stdout = rc, out
    execs = {"qm-u16-t054ext.service": "argv[]=/bin/bash -c python scripts/v2/t054_ext.py run",
             "qm-misc.service": "argv[]=/bin/bash -c sleep 100",
             "qm-pillars-backfill.service": "argv[]=/bin/bash -c true"}

    def run(cmd, **kw):
        if "list-units" in cmd:
            return R(0, "".join(f"{u} loaded active running x\n" for u in execs))
        return R(0, execs[cmd[3]])
    got = ptr.busy_units(run=run)
    assert len(got) == 2 and any("qm-u16-t054ext" in x for x in got) and any("qm-pillars-backfill" in x for x in got)
    assert ptr.busy_units(run=lambda cmd, **kw: R(1, "")) and ptr.busy_units(run=lambda *a, **k: (_ for _ in ()).throw(OSError()))


def test_busy_processes_finds_open_handles_and_reader_command_lines(tmp_path):
    import subprocess
    import time
    lp = tmp_path / "data/lake_pit"
    lp.mkdir(parents=True)
    (lp / "income.parquet").write_bytes(b"x")
    holder = subprocess.Popen([sys.executable, "-c", "import sys,time; f=open(sys.argv[1],'rb'); print('ok', flush=True); time.sleep(60)",
                               str(lp / "income.parquet")], stdout=subprocess.PIPE, text=True)
    reader = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "scripts/v2/t054_ext.py"])
    try:
        assert holder.stdout.readline().strip() == "ok"
        time.sleep(0.2)
        got = ptr.busy_processes(lp)
        assert any(x.startswith(f"进程 {holder.pid} 在 lake_pit 下有打开的文件") for x in got)
        assert any(x.startswith(f"进程 {reader.pid}：") for x in got)
        assert not any(x.startswith(f"进程 {os.getpid()}") for x in got)                         # 自己不算
    finally:
        holder.kill()
        reader.kill()
        holder.wait()
        reader.wait()


# ---------------------------------------------------------------------------- 快照差异
def test_snapshot_diff_classifies_new_versions():
    from scripts.v2.lake_pit_diff import diff_table
    base = {"report_type": "1", "update_flag": "1", "n_income_attr_p": 1.0, "_row": 0, "_fetched_at": "t0"}
    old = pd.DataFrame([{"ts_code": "A", "end_date": "20251231", "ann_date": "20260420", "f_ann_date": "20260420", **base},
                        {"ts_code": "B", "end_date": "20260630", "ann_date": "20260820", "f_ann_date": "20260820", **base}])
    new = pd.DataFrame([
        {"ts_code": "A", "end_date": "20251231", "ann_date": "20260420", "f_ann_date": "20260420", **{**base, "_row": 5, "_fetched_at": "t1"}},
        {"ts_code": "A", "end_date": "20251231", "ann_date": "20260420", "f_ann_date": "20261028", **{**base, "n_income_attr_p": 2.0}},
        {"ts_code": "B", "end_date": "20260630", "ann_date": "20261029", "f_ann_date": "20261029", **{**base, "n_income_attr_p": 3.0}},
        {"ts_code": "C", "end_date": "20260930", "ann_date": "20261030", "f_ann_date": "20261030", **base}])
    r = diff_table(old, new, "income")
    assert r["by_kind"] == {"restated_same_ann": 1, "new_ann": 1, "new_period": 1}       # 只差 _row / _fetched_at 的不算新版本
    assert r["correction_versions"] == 2 and r["groups_affected_by_corrections"] == 2 and r["groups_restated_same_ann"] == 1
    assert r["removed_versions"] == 1 and r["groups_with_removed_versions"] == 1              # B 的原版本在新快照里没了
    assert r["corrections_effective_after_old_max_f_ann"] == 2


def test_snapshot_diff_splits_corrections_by_old_cutoff():
    """U15 Judge 跟进 3：更正版本按生效日 <= / > 旧快照截止日拆开（报表看 f_ann_date，财务指标看 ann_date），行数与组数都给。"""
    from scripts.v2.lake_pit_diff import diff_table
    base = {"report_type": "1", "update_flag": "1", "n_income_attr_p": 1.0, "_row": 0, "_fetched_at": "t0"}
    old = pd.DataFrame([{"ts_code": "A", "end_date": "20251231", "ann_date": "20260420", "f_ann_date": "20260420", **base},
                        {"ts_code": "B", "end_date": "20250630", "ann_date": "20250820", "f_ann_date": "20261022", **base}])
    new = pd.DataFrame([
        *old.to_dict("records"),
        {"ts_code": "A", "end_date": "20251231", "ann_date": "20260419", "f_ann_date": "20260419", **base},          # 回填：挂在历史日期
        {"ts_code": "A", "end_date": "20251231", "ann_date": "20260420", "f_ann_date": "20261022", **{**base, "n_income_attr_p": 5.0}},  # 等于截止日
        {"ts_code": "B", "end_date": "20250630", "ann_date": "20250820", "f_ann_date": "20261028", **{**base, "n_income_attr_p": 2.0}},  # 之后的更正
        {"ts_code": "C", "end_date": "20260930", "ann_date": "20261030", "f_ann_date": "20261030", **base}])         # 新报告期不算更正
    r = diff_table(old, new, "income")
    assert r["old_cutoff_effective_date"] == "20261022" and r["correction_versions"] == 3
    assert r["correction_versions_effective_le_old_cutoff"] == 2 and r["groups_corrections_effective_le_old_cutoff"] == 1
    assert r["correction_versions_effective_gt_old_cutoff"] == 1 and r["groups_corrections_effective_gt_old_cutoff"] == 1
    fo = pd.DataFrame([{"ts_code": "A", "end_date": "20251231", "ann_date": "20261022", "update_flag": "1", "roe": 1.0, "_row": 0, "_fetched_at": "t"}])
    fn = pd.DataFrame([*fo.to_dict("records"),
                       {"ts_code": "A", "end_date": "20251231", "ann_date": "20261022", "update_flag": "1", "roe": 2.0, "_row": 1, "_fetched_at": "t"},
                       {"ts_code": "A", "end_date": "20251231", "ann_date": "20261023", "update_flag": "1", "roe": 3.0, "_row": 2, "_fetched_at": "t"}])
    f = diff_table(fo, fn, "fina_indicator")
    assert (f["correction_versions_effective_le_old_cutoff"], f["correction_versions_effective_gt_old_cutoff"]) == (1, 1)


# ---------------------------------------------------------------------------- 只换快照路径、数据相同 → 助手 / DataTools 逐字节不变
REAL = Path("/home/lenovo/projects/quantmind/data")
real = pytest.mark.skipif(not (REAL / "lake_pit/manifest.json").exists(), reason="没有真实 lake_pit")


def sandbox(tmp_path: Path, layout: str) -> Path:
    """data/ 下除 lake_pit 外都链接到真实目录；lake_pit 在两个布局下是同一个路径字符串：
    A = 链接到真实的 10-22 目录（现状）；B = 链接到 lake_pit_snapshots/20261022（copy2 复制，字节与 mtime 相同，模拟切换后）。"""
    s = tmp_path / "sb" / "data"
    s.mkdir(parents=True, exist_ok=True)
    for name in ("lake",):
        if not (s / name).exists():
            os.symlink(REAL / name, s / name)
    if layout == "A":
        os.symlink(REAL / "lake_pit", s / "lake_pit")
    else:
        snap = s / "lake_pit_snapshots/20261022"
        snap.mkdir(parents=True)
        for f in (REAL / "lake_pit").iterdir():
            if f.is_file():
                shutil.copy2(f, snap / f.name)
        os.symlink("lake_pit_snapshots/20261022", s / "lake_pit")
    return s


def digest_assistant_and_datatools(data: Path) -> str:
    from quantmind.line_a.harness.tools_data import DataTools
    from quantmind.v2.assistant.versions import Versions, version_financials, version_forecasts
    h = hashlib.sha256()
    for tk, as_of in (("000928.SZ", "20260506"), ("000637.SZ", "20250830"), ("688981.SH", "20261030"), ("002089.SZ", "20190430")):
        vs = Versions(lake=data / "lake", lake_pit=data / "lake_pit", frozen_fina=data / "lake/_backup_20261019/fina_indicator_full.parquet")
        dt = DataTools(lake=data / "lake", as_of=as_of)
        d = f"{as_of[:4]}-{as_of[4:6]}-{as_of[6:]}"
        for x in (version_financials(dt.financial_snapshot(tk, periods=4), tk, d, vs),
                  version_forecasts(dt.forecasts_and_express(tk), tk, d, vs),
                  DataTools(lake=data / "lake", as_of=as_of, pit_versions=True).financial_snapshot(tk, periods=4)):
            h.update(json.dumps(x, ensure_ascii=False, default=str).encode())
    return h.hexdigest()


@real
def test_switching_path_with_identical_data_keeps_assistant_and_datatools_byte_identical(tmp_path):
    a = digest_assistant_and_datatools(sandbox(tmp_path / "a", "A"))
    b = digest_assistant_and_datatools(sandbox(tmp_path / "b", "B"))
    # 两个沙盒的 data 路径不同（tmp/a/sb vs tmp/b/sb），结果里若带路径会不同；这里的输出不含路径，直接比
    assert a == b
