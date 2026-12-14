"""V2 D1 决策账本：哈希链、冻结时点、隐私、用户动作、打分口径、指标门槛、回放、隔离。

全部合成数据，零 LLM、零 Tushare、零网络。打分用真实的 api_analytics.forward，只把行情换成手算的小表。
"""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from quantmind.line_a import api_analytics as aa
from quantmind.v2.decision_ledger import replay as rl
from quantmind.v2.decision_ledger import report as rp
from quantmind.v2.decision_ledger import score as sc
from quantmind.v2.decision_ledger.__main__ import main as cli
from quantmind.v2.decision_ledger.chain import Chain, ChainError, DuplicateKeyError, record_hash
from quantmind.v2.decision_ledger.freeze import (
    SECTIONS,
    BackfillRefusedError,
    Sources,
    check_recent_drift,
    freeze_auto,
    freeze_day,
    make_item,
)
from quantmind.v2.decision_ledger.privacy import (
    MASK,
    PrivacyError,
    assert_clean,
    assert_user_text,
    find_violation,
    scrub,
    text_sha256,
)
from quantmind.v2.decision_ledger.timing import CST, Calendar, close_of, iso

REPO = Path(__file__).resolve().parents[2]
SYD = ZoneInfo("Australia/Sydney")
DAYS = [str(d.date()) for d in pd.bdate_range("2026-10-01", "2027-04-30")]


class Clock:
    def __init__(self, t: datetime):
        self.t = t

    def __call__(self) -> datetime:
        return self.t


def cst(s: str) -> datetime:
    return datetime.fromisoformat(s).replace(tzinfo=CST)


@pytest.fixture
def cal():
    return Calendar(DAYS)


@pytest.fixture
def clock():
    return Clock(cst("2026-11-06T20:00:00"))


@pytest.fixture
def chain(tmp_path, clock):
    return Chain(tmp_path / "led", clock)


def writable(c: Chain):
    os.chmod(c.path, 0o644)


def ev(k="a"):
    return {"kind": "drift", "key": k, "decision_date": "2026-11-06", "section": "veto", "old_sha256": "0", "new_sha256": "1"}


# ---------------------------------------------------------------------------- 哈希链
def _three(c):
    for k in "abc":
        c.append(ev(k))


def test_chain_links_and_verifies(chain, cal):
    _three(chain)
    rows = chain.read()
    assert [r["seq"] for r in rows] == [1, 2, 3]
    assert rows[1]["prev_hash"] == rows[0]["hash"] and rows[0]["prev_hash"] == "0" * 64
    assert record_hash(rows[2]["prev_hash"], rows[2]) == rows[2]["hash"]
    assert chain.verify(cal)["ok"]


@pytest.mark.parametrize("how", ["edit", "delete_middle", "swap", "truncate_tail", "insert_copy", "garbage"])
def test_chain_tamper_detected(chain, cal, how):
    _three(chain)
    lines = chain.path.read_text(encoding="utf-8").splitlines()
    if how == "edit":
        lines[1] = lines[1].replace('"section":"veto"', '"section":"brain"')
    elif how == "delete_middle":
        del lines[1]
    elif how == "swap":
        lines[0], lines[1] = lines[1], lines[0]
    elif how == "truncate_tail":
        lines = lines[:-1]
    elif how == "insert_copy":
        lines.insert(1, lines[0])
    else:
        lines[1] = lines[1][:20]
    writable(chain)
    chain.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert not chain.verify(cal)["ok"]


def test_prev_link_checked_on_its_own(chain, cal):
    """删掉第一行、seq 重排、每行 hash 重算但保留原来的 prev_hash：只有链接这一处对不上。"""
    _three(chain)
    rows = chain.read()[1:]
    out = []
    for i, r in enumerate(rows, 1):
        r = r | {"seq": i}
        r["hash"] = record_hash(r["prev_hash"], r)
        out.append(json.dumps(r, ensure_ascii=False))
    writable(chain)
    chain.path.write_text("\n".join(out) + "\n", encoding="utf-8")
    chain.head_path.write_text(json.dumps({"seq": len(out), "hash": r["hash"]}))
    v = chain.verify(cal)
    assert any("prev_hash" in e for e in v["errors"])


def test_seq_checked_on_its_own(chain, cal):
    """链接和 hash 都重算对了，只有 seq 跳号。"""
    _three(chain)
    rows = chain.read()
    prev = "0" * 64
    out = []
    for r in rows:
        r = r | {"seq": r["seq"] * 2, "prev_hash": prev}
        r["hash"] = record_hash(prev, r)
        prev = r["hash"]
        out.append(json.dumps(r, ensure_ascii=False))
    writable(chain)
    chain.path.write_text("\n".join(out) + "\n", encoding="utf-8")
    chain.head_path.write_text(json.dumps({"seq": 3, "hash": prev}))
    assert any("seq" in e for e in chain.verify(cal)["errors"])


def test_chain_refuses_protected_fields(chain):
    for k in ("backfilled", "frozen_at", "recorded_at", "hash", "seq"):
        with pytest.raises(ChainError):
            chain.append(ev() | {k: "x"})


def test_chain_duplicate_key_and_clock_regression(chain, clock):
    chain.append(ev("a"))
    with pytest.raises(DuplicateKeyError):
        chain.append(ev("a"))
    clock.t -= timedelta(seconds=1)
    with pytest.raises(ChainError, match="倒退"):
        chain.append(ev("b"))


def test_chain_file_read_only_between_appends(chain):
    chain.append(ev("a"))
    assert (chain.path.stat().st_mode & 0o777) == 0o444
    chain.append(ev("b"))
    assert (chain.path.stat().st_mode & 0o777) == 0o444


def test_head_behind_is_warning_head_ahead_is_error(chain, cal):
    _three(chain)
    head = json.loads(chain.head_path.read_text())
    rows = chain.read()
    chain.head_path.write_text(json.dumps({"seq": 2, "hash": rows[1]["hash"]}))
    v = chain.verify(cal)
    assert v["ok"] and v["warnings"]
    chain.head_path.write_text(json.dumps(head | {"seq": 9}))
    assert not chain.verify(cal)["ok"]
    chain.head_path.unlink()
    assert not chain.verify(cal)["ok"]


def test_verify_frozen_at_must_equal_recorded_at(chain, cal, clock):
    chain.append(freeze_ev("2026-11-06", cal))
    r = chain.read()[0]
    _rewrite(chain, [r | {"frozen_at": "2026-11-06T19:00:00.000000+08:00"}])
    assert any("frozen_at" in e for e in chain.verify(cal)["errors"])


def test_verify_head_hash_mismatch(chain, cal):
    _three(chain)
    chain.head_path.write_text(json.dumps({"seq": 3, "hash": "f" * 64}))
    assert any("head 的 hash" in e for e in chain.verify(cal)["errors"])


def test_verify_orphan_user_action(chain, cal):
    chain.append({"kind": "user_action", "item_id": "没有这条", "decision_date": "2026-11-06", "did": "照做", "act_deadline": iso(close_of("2026-11-09"))})
    assert any("没有的决策" in e for e in chain.verify(cal)["errors"])


def test_verify_reconstructed_must_match_time(chain, cal, clock):
    clock.t = cst("2026-11-10T10:00:00")
    chain.append(freeze_ev("2026-11-06", cal, computed_at_freeze=True))
    r = chain.read()[0]
    assert r["reconstructed"] is True
    _rewrite(chain, [r | {"reconstructed": False}])
    assert any("reconstructed" in e for e in chain.verify(cal)["errors"])


def act_ev(d="2026-11-06", did="照做", item="i", cal=None):
    return {"kind": "user_action", "item_id": item, "decision_date": d, "did": did, "act_deadline": iso(close_of(cal.next_session(d)))}


@pytest.mark.parametrize(("t", "late"), [("2026-11-09T14:59:59", False), ("2026-11-09T15:00:00", True), ("2026-11-12T10:00:00", True)])
def test_late_is_set_by_clock_at_e_close(chain, cal, clock, t, late):
    """决策日 11-06 周五，下一交易日 11-09 收盘是截止；周末不算。"""
    freeze_items(chain, cal, [make_item("2026-11-06", "veto", "A", "v", "sell", "none", suffix="x") | {"item_id": "i"}], d="2026-11-06")
    clock.t = cst(t)
    assert chain.append(act_ev(cal=cal))["late"] is late
    assert chain.verify(cal)["ok"]


def test_late_cannot_be_passed_in(chain, cal):
    with pytest.raises(ChainError):
        chain.append(act_ev(cal=cal) | {"late": False})


def test_forged_late_and_deadline_fail_verify(chain, cal, clock):
    freeze_items(chain, cal, [make_item("2026-11-06", "veto", "A", "v", "sell", "none") | {"item_id": "i"}], d="2026-11-06")
    clock.t = cst("2026-11-12T10:00:00")
    chain.append(act_ev(cal=cal))
    rows = chain.read()
    _rewrite(chain, [rows[0], rows[1] | {"late": False}])
    assert any("late" in e for e in chain.verify(cal)["errors"])
    _rewrite(chain, [rows[0], rows[1] | {"late": False, "act_deadline": "2026-11-20T15:00:00+08:00"}])
    assert any("act_deadline" in e for e in chain.verify(cal)["errors"])


def test_read_waits_for_writer_lock(chain):
    """read 持共享锁：写入期间不读，不会读到写了一半的行。"""
    import fcntl
    import time
    _three(chain)
    code = ("from pathlib import Path\nfrom quantmind.v2.decision_ledger.chain import Chain\n"
            f"print(len(Chain(Path({str(chain.root)!r})).read()))")
    with open(chain.lock_path, "a+") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        p = subprocess.Popen([sys.executable, "-c", code], cwd=REPO, env={**os.environ, "PYTHONPATH": "."}, stdout=subprocess.PIPE, text=True)
        time.sleep(1.5)
        assert p.poll() is None
        fcntl.flock(lk, fcntl.LOCK_UN)
    assert p.communicate(timeout=30)[0].strip() == "3"


def test_read_on_missing_ledger_creates_nothing(tmp_path):
    assert Chain(tmp_path / "没有").read() == []
    assert not (tmp_path / "没有").exists()


def test_concurrent_writers_and_readers(chain, cal):
    """3 个写进程、2 个读进程并发：不丢、不乱、读不到半行。"""
    chain.root.mkdir(parents=True)
    w = ("import sys\nfrom pathlib import Path\nfrom quantmind.v2.decision_ledger.chain import Chain\nc=Chain(Path(sys.argv[1]))\n"
         "for i in range(30): c.append({'kind':'drift','key':f'{sys.argv[2]}:{i}','decision_date':'2026-11-06','section':'veto','old_sha256':'0','new_sha256':'x'*2000})")
    r = ("import sys\nfrom pathlib import Path\nfrom quantmind.v2.decision_ledger.chain import Chain\nc=Chain(Path(sys.argv[1]))\n"
         "for i in range(60): c.read()\nprint('ok')")
    env = {**os.environ, "PYTHONPATH": "."}
    ps = [subprocess.Popen([sys.executable, "-c", w, str(chain.root), str(i)], cwd=REPO, env=env) for i in range(3)]
    rs = [subprocess.Popen([sys.executable, "-c", r, str(chain.root)], cwd=REPO, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
    assert all(p.wait(timeout=60) == 0 for p in ps)
    for q in rs:
        o, e = q.communicate(timeout=60)
        assert o.strip() == "ok", e[-300:]
    v = chain.verify(cal)
    assert v["ok"] and v["n"] == 90


def test_verify_waits_for_writer_lock(chain, cal):
    """verify 持共享锁：不和写入交错，不会误报 head 超前。"""
    import fcntl
    _three(chain)
    code = ("import sys,time\nfrom pathlib import Path\nfrom quantmind.v2.decision_ledger.chain import Chain\n"
            f"t=time.time();r=Chain(Path({str(chain.root)!r})).verify();print(r['ok'],time.time()-t)")
    with open(chain.lock_path, "a+") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        p = subprocess.Popen([sys.executable, "-c", code], cwd=REPO, env={**os.environ, "PYTHONPATH": "."}, stdout=subprocess.PIPE, text=True)
        import time
        time.sleep(1.5)
        assert p.poll() is None                                       # 还在等锁
        fcntl.flock(lk, fcntl.LOCK_UN)
    out = p.communicate(timeout=30)[0]
    assert out.startswith("True") and float(out.split()[1]) >= 1.0


# ---------------------------------------------------------------------------- 键索引（预登记 V12）
def _count(monkeypatch, name):
    n = []
    real = getattr(Chain, name)

    def wrap(self, *a, **k):
        n.append(1)
        return real(self, *a, **k)
    monkeypatch.setattr(Chain, name, wrap)
    return n


def test_append_does_not_read_whole_chain(chain, monkeypatch):
    """索引对得上时，独占锁里不读整条链：持锁时间不随链长增长。"""
    _three(chain)

    def boom(self):
        raise AssertionError("不该读整条链")
    monkeypatch.setattr(Chain, "_read", boom)
    chain.append(ev("d"))
    with pytest.raises(DuplicateKeyError):
        chain.append(ev("a"))
    chain.append({"kind": "user_action", "item_id": "x", "decision_date": "2026-11-06", "did": "照做", "act_deadline": iso(close_of("2026-11-09"))})


def test_rebuild_only_when_needed(chain, monkeypatch):
    n = _count(monkeypatch, "_rebuild_index")
    _three(chain)
    with pytest.raises(DuplicateKeyError):
        chain.append(ev("b"))
    chain.append(ev("e"))
    assert len(n) == 1                                               # 只有第一次（索引还不存在）


def test_existing_chain_without_index_keeps_uniqueness(chain, cal):
    """升级前写的链没有索引：第一次追加时从链上重建，旧键照样挡住。"""
    _three(chain)
    shutil.rmtree(chain.index_dir)
    chain.index_meta.unlink()
    with pytest.raises(DuplicateKeyError):
        chain.append(ev("b"))
    chain.append(ev("z"))
    assert chain.verify(cal)["ok"] and chain.verify(cal)["n"] == 4


@pytest.mark.parametrize("step", ["_write_key", "_write_meta"])
def test_crash_after_append_before_index_is_detected(chain, cal, monkeypatch, step):
    """追加之后、索引写完之前崩溃：下次 index.json 和链尾对不上，重建后同一个键不能再写。"""
    _three(chain)
    real = getattr(Chain, step)
    hits = []

    def crash(self, *a, **k):
        if not hits:
            hits.append(1)
            raise OSError("崩溃")
        return real(self, *a, **k)
    monkeypatch.setattr(Chain, step, crash)
    with pytest.raises(OSError):
        chain.append(ev("d"))
    assert len(chain.read()) == 4                                     # 那一行已经落盘
    n = _count(monkeypatch, "_rebuild_index")
    with pytest.raises(DuplicateKeyError):
        chain.append(ev("d"))
    assert len(n) == 1
    chain.append(ev("e"))
    v = chain.verify(cal)
    assert v["ok"] and v["n"] == 5


def test_only_index_dir_deleted_triggers_rebuild(chain, cal):
    """R1：只删 index/、index.json 还在，旧键不能再写一次。"""
    _three(chain)
    shutil.rmtree(chain.index_dir)
    assert chain.index_meta.exists()
    with pytest.raises(DuplicateKeyError):
        chain.append(ev("b"))
    chain.append(ev("z"))
    assert chain.verify(cal)["ok"] and chain.verify(cal)["n"] == 4


def test_empty_index_dir_triggers_rebuild(chain, cal):
    """R1：index/ 还在但被清空。"""
    _three(chain)
    for x in chain.index_dir.iterdir():
        shutil.rmtree(x)
    with pytest.raises(DuplicateKeyError):
        chain.append(ev("c"))
    assert chain.verify(cal)["ok"] and chain.verify(cal)["n"] == 3


def test_index_dir_replaced_by_file_triggers_rebuild(chain, cal):
    _three(chain)
    shutil.rmtree(chain.index_dir)
    chain.index_dir.write_text("x")
    with pytest.raises(DuplicateKeyError):
        chain.append(ev("a"))
    assert chain.index_dir.is_dir() and chain.verify(cal)["ok"]


@pytest.mark.parametrize("bad", [{}, {"n_keys": None}, {"n_keys": "3"}, {"n_keys": True}, {"n_keys": -1}])
def test_meta_without_valid_key_count_triggers_rebuild(chain, monkeypatch, bad):
    """旧版本写的 index.json 没有 n_keys，或者 n_keys 不对劲：重建一次。"""
    _three(chain)
    m = {k: v for k, v in json.loads(chain.index_meta.read_text()).items() if k != "n_keys"} | bad
    chain.index_meta.write_text(json.dumps(m))
    n = _count(monkeypatch, "_rebuild_index")
    with pytest.raises(DuplicateKeyError):
        chain.append(ev("a"))
    assert len(n) == 1 and json.loads(chain.index_meta.read_text())["n_keys"] == 3


def test_key_count_tracks_keyed_events_only(chain):
    _three(chain)
    chain.append({"kind": "user_action", "item_id": "x", "decision_date": "2026-11-06", "did": "照做", "act_deadline": iso(close_of("2026-11-09"))})
    chain.append(ev("d"))
    m = json.loads(chain.index_meta.read_text())
    assert m["n_keys"] == 4 and m["seq"] == 5
    shutil.rmtree(chain.index_dir)
    chain.index_meta.unlink()
    chain.append(ev("e"))
    assert json.loads(chain.index_meta.read_text())["n_keys"] == 5


def test_key_file_with_right_key_wrong_seq_is_repaired(chain, monkeypatch):
    """X09：回链要同时核对 key 和 seq。seq 被改的键文件算坏，重建后修好，仍报重复。"""
    _three(chain)
    p = chain._key_path("b")
    seq, off = p.read_text().split()
    p.write_text(f"{int(seq) + 7} {off}")
    n = _count(monkeypatch, "_rebuild_index")
    with pytest.raises(DuplicateKeyError):
        chain.append(ev("b"))
    assert len(n) == 1 and p.read_text().split()[0] == seq


def test_rebuild_writes_meta_matching_tail(chain, monkeypatch):
    """X13：重建后的 index.json 要和链尾对得上，否则之后每次写入都重建。"""
    _three(chain)
    chain.index_meta.unlink()
    n = _count(monkeypatch, "_rebuild_index")
    with pytest.raises(DuplicateKeyError):
        chain.append(ev("a"))
    with pytest.raises(DuplicateKeyError):
        chain.append(ev("b"))
    chain.append(ev("d"))
    tail = chain.read()[-1]
    m = json.loads(chain.index_meta.read_text())
    assert len(n) == 1 and m["seq"] == tail["seq"] and m["hash"] == tail["hash"]


def test_index_files_are_git_ignored(tmp_path, cal):
    """主检出没有忽略 data/line_a_v2/：账本目录自己写 .gitignore，git add -A 不带上索引，链本身照旧可见。"""
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    c = Chain(repo / "data" / "led", Clock(cst("2026-11-06T20:00:00")))
    for k in "ab":
        c.append(ev(k))
    out = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"], capture_output=True, text=True, check=True).stdout
    assert "chain.jsonl" in out and "head.json" in out
    assert "index" not in out.replace(".gitignore", "")


def test_views_dir_stays_fully_ignored_whichever_comes_first(tmp_path):
    """views/ 里盐和链谁先建都行：最后都是忽略全部。"""
    from quantmind.v2.decision_ledger import views as vw
    root = tmp_path / "led"
    Chain(root / "views", Clock(cst("2026-11-06T20:00:00"))).append(ev("a"))
    assert (root / "views" / ".gitignore").read_text(encoding="utf-8") != "*\n"
    vw.load_salt(root, create=True)
    assert (root / "views" / ".gitignore").read_text(encoding="utf-8") == "*\n"
    Chain(root / "views", Clock(cst("2026-11-06T21:00:00"))).append(ev("b"))
    assert (root / "views" / ".gitignore").read_text(encoding="utf-8") == "*\n"


def test_meta_with_wrong_hash_triggers_rebuild(chain, monkeypatch):
    _three(chain)
    m = json.loads(chain.index_meta.read_text())
    chain.index_meta.write_text(json.dumps(m | {"hash": "f" * 64}))
    n = _count(monkeypatch, "_rebuild_index")
    chain.append(ev("d"))
    assert len(n) == 1


def test_meta_with_wrong_seq_triggers_rebuild(chain, monkeypatch):
    _three(chain)
    m = json.loads(chain.index_meta.read_text())
    chain.index_meta.write_text(json.dumps(m | {"seq": 2}))
    n = _count(monkeypatch, "_rebuild_index")
    with pytest.raises(DuplicateKeyError):
        chain.append(ev("c"))
    assert len(n) == 1


def test_stale_index_after_truncation_does_not_block_new_event(chain, cal, monkeypatch):
    """链尾被截掉之后，索引里还留着被截掉那条的键：不能把它当重复吞掉。"""
    _three(chain)
    writable(chain)
    chain.path.write_text("\n".join(chain.path.read_text(encoding="utf-8").splitlines()[:2]) + "\n", encoding="utf-8")
    chain.head_path.unlink()
    chain.append(ev("c"))
    assert [r["key"] for r in chain.read()] == ["a", "b", "c"]


def test_phantom_key_file_does_not_drop_event(chain, cal):
    """伪造或残留的键文件（指向别的行）不能让新事件被当成重复。"""
    _three(chain)
    p = chain._key_path("新的")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("1 0", encoding="utf-8")                           # 指向第一行，那一行的键是 a
    chain.append(ev("新的"))
    assert chain.read()[-1]["key"] == "新的" and chain.verify(cal)["ok"]


@pytest.mark.parametrize("junk", ["", "乱码", "9 99999999", "1 1"])
def test_garbage_key_file_does_not_drop_event(chain, cal, junk):
    _three(chain)
    p = chain._key_path("新的")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(junk, encoding="utf-8")
    chain.append(ev("新的"))
    assert chain.read()[-1]["key"] == "新的" and chain.verify(cal)["ok"]


@pytest.mark.parametrize("junk", ["", "乱码", "2 99999999", "1 0", "2 1"])
def test_corrupt_key_file_of_existing_key_still_blocks_duplicate(chain, cal, junk):
    """已存在的键，它的键文件坏了：重建后照样挡住，不能写第二次。"""
    _three(chain)
    chain._key_path("b").write_text(junk, encoding="utf-8")
    with pytest.raises(DuplicateKeyError):
        chain.append(ev("b"))
    assert chain.verify(cal)["ok"] and chain.verify(cal)["n"] == 3


def test_known_limit_deleted_key_file_allows_duplicate_but_verify_catches(chain, cal):
    """局限：index.json 对得上、但有人删了某个键文件，同一个键会被再写一次。只能是有意篡改，verify 会报。"""
    _three(chain)
    chain._key_path("b").unlink()
    chain.append(ev("b"))
    assert any("重复的唯一键" in e for e in chain.verify(cal)["errors"])


def test_tail_handles_long_last_line(chain, cal):
    chain.append(ev("a") | {"note": "长" * 50000})
    chain.append(ev("b") | {"note": "长" * 70000})
    assert chain._tail()["key"] == "b"
    with pytest.raises(DuplicateKeyError):
        chain.append(ev("a"))
    assert chain.verify(cal)["ok"]


def test_partial_last_line_refuses_append(chain):
    _three(chain)
    writable(chain)
    with open(chain.path, "a", encoding="utf-8") as f:
        f.write('{"seq": 4, "ha')
    with pytest.raises(json.JSONDecodeError):
        chain.append(ev("d"))


def test_chain_deleted_but_index_left_rebuilds(chain, cal):
    _three(chain)
    writable(chain)
    chain.path.unlink()
    chain.head_path.unlink()
    chain.append(ev("a"))
    assert [r["seq"] for r in chain.read()] == [1] and chain.verify(cal)["ok"]


def test_concurrent_writers_unique_keys_under_index(chain, cal):
    """4 个进程抢同一组键：每个键只写一次。"""
    chain.root.mkdir(parents=True)
    w = ("import sys\nfrom pathlib import Path\nfrom quantmind.v2.decision_ledger.chain import Chain, DuplicateKeyError\nc=Chain(Path(sys.argv[1]))\n"
         "for i in range(25):\n    try: c.append({'kind':'drift','key':f'k{i}','decision_date':'2026-11-06','section':'veto','old_sha256':'0','new_sha256':'1'})\n"
         "    except DuplicateKeyError: pass")
    env = {**os.environ, "PYTHONPATH": "."}
    ps = [subprocess.Popen([sys.executable, "-c", w, str(chain.root)], cwd=REPO, env=env) for _ in range(4)]
    assert all(p.wait(timeout=60) == 0 for p in ps)
    v = chain.verify(cal)
    assert v["ok"] and v["n"] == 25


def _rewrite(c: Chain, rows: list[dict]):
    """有写权限的人把整条链重算一遍。"""
    prev = "0" * 64
    out = []
    for i, r in enumerate(rows, 1):
        r = dict(r) | {"seq": i, "prev_hash": prev}
        r["hash"] = record_hash(prev, r)
        prev = r["hash"]
        out.append(json.dumps(r, ensure_ascii=False))
    writable(c)
    c.path.write_text("\n".join(out) + "\n", encoding="utf-8")
    c.head_path.write_text(json.dumps({"seq": len(rows), "hash": prev}))


# ---------------------------------------------------------------------------- 时间
def freeze_ev(d, cal, sec="veto", **kw):
    return {"kind": "freeze", "key": f"freeze:{d}:{sec}", "decision_date": d, "section": sec, "status": "ok", "next_session": cal.next_session(d),
            "result_visible_at": iso(cal.result_visible_at(d)), "computed_at_freeze": False, "shown_to_user": True, "items": [], **kw}


def test_cutoff_is_beijing_0925_not_local():
    cal = Calendar(DAYS)
    v = cal.result_visible_at("2026-11-06")           # 周五 → 周一开盘
    assert v == cst("2026-11-09T09:25:00")
    assert v.astimezone(SYD).strftime("%H:%M") == "12:25"       # 夏令时
    v2 = cal.result_visible_at("2027-04-05")
    assert v2.astimezone(SYD).strftime("%H:%M") == "11:25"      # 冬令时


@pytest.mark.parametrize("zone", [SYD, CST, UTC])
def test_backfilled_boundary_same_instant_any_zone(tmp_path, cal, zone):
    v = cal.result_visible_at("2026-11-06")
    c = Clock((v - timedelta(seconds=1)).astimezone(zone))
    ch = Chain(tmp_path / "x", c)
    r1 = ch.append(freeze_ev("2026-11-06", cal, "veto"))
    assert r1["backfilled"] is False
    c.t = v.astimezone(zone)
    r2 = ch.append(freeze_ev("2026-11-06", cal, "brain"))
    assert r2["backfilled"] is True
    assert ch.verify(cal)["ok"]


def test_latest_closed_uses_beijing_close(cal):
    assert cal.latest_closed(cst("2026-11-06T14:59:59")) == "2026-11-05"
    assert cal.latest_closed(cst("2026-11-06T15:00:00")) == "2026-11-06"
    assert cal.latest_closed(cst("2026-11-07T10:00:00")) == "2026-11-06"       # 周六
    # 悉尼周五 17:30 = 北京 14:30，还没收盘
    assert cal.latest_closed(datetime(2026, 11, 6, 17, 30, tzinfo=SYD)) == "2026-11-05"


def test_forged_backfilled_fails_even_after_full_rehash(chain, cal, clock):
    clock.t = cst("2026-11-10T10:00:00")           # 决策日 11-06 的结果早已可见
    chain.append(freeze_ev("2026-11-06", cal))
    rows = chain.read()
    assert rows[0]["backfilled"] is True
    _rewrite(chain, [rows[0] | {"backfilled": False}])
    v = chain.verify(cal)
    assert not v["ok"] and any("backfilled" in e for e in v["errors"])


def test_forged_visible_time_caught_by_calendar(chain, cal, clock):
    clock.t = cst("2026-11-10T10:00:00")
    chain.append(freeze_ev("2026-11-06", cal))
    r = chain.read()[0]
    _rewrite(chain, [r | {"backfilled": False, "result_visible_at": "2026-11-11T09:25:00.000000+08:00"}])
    assert any("日历" in e for e in chain.verify(cal)["errors"])


def test_known_limit_tail_truncate_plus_head_edit_passes(chain, cal):
    """局限：截掉尾部再手改 head.json，不用算任何哈希，verify 查不出。"""
    _three(chain)
    rows = chain.read()
    writable(chain)
    chain.path.write_text(chain.path.read_text(encoding="utf-8").split("\n", 1)[0] + "\n", encoding="utf-8")
    chain.head_path.write_text(json.dumps({"seq": 1, "hash": rows[0]["hash"]}))
    v = chain.verify(cal)
    assert v["ok"] and v["n"] == 1


def test_known_limit_delete_everything_passes(chain, cal):
    """局限：chain.jsonl、head.json 一起删，verify 返回 ok、n=0。"""
    _three(chain)
    writable(chain)
    chain.path.unlink()
    chain.head_path.unlink()
    v = chain.verify(cal)
    assert v["ok"] and v["n"] == 0


def test_known_limit_full_rewrite_with_consistent_times_passes(chain, cal, clock):
    """局限（预登记第 5 节）：有写权限的人把时间一起改、整条重算，verify 查不出来。需要外部锚定，本轮没做。"""
    clock.t = cst("2026-11-10T10:00:00")
    chain.append(freeze_ev("2026-11-06", cal))
    r = chain.read()[0]
    fake = "2026-11-06T20:00:00.000000+08:00"
    _rewrite(chain, [r | {"backfilled": False, "frozen_at": fake, "recorded_at": fake}])
    assert chain.verify(cal)["ok"]


# ---------------------------------------------------------------------------- 冻结
D = "2026-11-05"
D2 = "2026-11-06"


def report(d=D, mode="live", orders=True):
    o1 = {"side": "buy", "ticker": "300475.SZ", "name": "香农芯创", "board": "创业板", "est_shares": 800.0, "ref_close": 50.0, "est_value": 40000.0,
          "rank_in_target": 2, "decided": d}
    o2 = o1 | {"est_shares": 100.0, "est_value": 5000.0, "rank_in_target": 3}
    o3 = {"side": "sell", "ticker": "600000.SH", "name": "浦发银行", "board": "主板", "est_shares": 300.0, "ref_close": 10.0, "est_value": 3000.0,
          "rank_in_target": None, "decided": d}
    return {"as_of": d, "mode": mode, "approval": {"evidence_at_approval": "10 万 +5.0%"}, "kill_switch": False, "today_is_rebalance": orders,
            "next_rebalance": "2026-11-25",
            "tiers": {"aum_1e5": {"aum": 100000.0, "equity": 100000.0, "boards": ["MAIN"], "orders_next_open": [o2, o3] if orders else [], "holdings": []},
                      "aum_1e7": {"aum": 1e7, "equity": 1e6, "boards": ["MAIN"], "orders_next_open": [o1] if orders else [], "holdings": []}}}


def plan(d):
    return {"version": "v1", "regime": {"state": "x", "state_cn": "高波防御"}, "style": {"style": "稳健", "exposure_cap": 0.6, "why": "仓位上限 60%"},
            "capital": 200000.0, "holdings": {"market_value": 1.0},
            "candidates": {"rows": [{"rank": 1, "ticker": "300613.SZ", "name": "富瀚微", "composite": 61.7,
                                     "logic": [{"text": "基本面 71 分，合同 3.5 亿元", "evidence_ids": []}],
                                     "risks": [{"kind": "metric", "field": "x", "value": 0.5, "text": "ATR14 / 收盘 5%", "evidence_ids": []}],
                                     "sizing": {"weight": 0.05, "binding": "单票上限", "value": 10000.0, "shares": 300.0, "cash_needed": 1.0},
                                     "entry": {"low": 65.5, "high": 71.9, "formula": "f"}, "stop": {"stop": 60.0}, "ens": {"pct": 55.0}, "evidence_ids": ["e1"]}],
                           "excluded": {"A3 否决命中": {"n": 3, "examples": ["000001.SZ"]}}, "veto_count": 3,
                           "budget": {"capital": 200000.0}, "ranking": "r"}, "notes": []}


def diag(d, tiers, out):
    h = {"ticker": "000510.SZ", "name": "新金路", "action": "止损卖出", "triggered_rules": ["R1_atr_stop"], "reason": "[R1] 浮亏 -23%，按收盘卖出到手 12,345.60 元", "sell_fraction": 1.0,
         "suggested_shares": 500, "estimated_sell": {"net": 12345.6}, "price_levels": {"stop": 10.1, "take_profit": None},
         "position": {"shares": 500, "market_value": 12345.6}, "evidence_ids": ["holding:000510.SZ:x"], "score": {"pct": 90.0}}
    return {"paper_a": {"holdings": [h]}, "paper_b": {"holdings": [h]}}, "f" * 64


def memo(d):
    return {"as_of": d, "summary": "三档，1e7 档最大", "market_view": "普跌", "questions_for_user": ["q"],
            "flags": [{"ticker": "301489.SZ", "action": "avoid_new_buy", "evidence_ids": [f"formal:{d}"],
                       "reason": "明日委托中包含该股（1000 股，aum_1e7 档；aum_1e6 档为 400 股），未来 20 日解禁合计 51.07%"},
                      {"ticker": "300475.SZ", "action": "caution", "reason": "beta 3.32", "evidence_ids": []}]}


def build_out(root: Path, d=D, orders=True, mode="live"):
    (root / "formal" / d).mkdir(parents=True, exist_ok=True)
    (root / "formal" / d / "report.json").write_text(json.dumps(report(d, mode, orders), ensure_ascii=False), encoding="utf-8")
    vd = root / "v"
    vd.mkdir(exist_ok=True)
    pd.DataFrame({"as_of": [d] * 3, "ticker": ["000002.SZ", "000002.SZ", "000410.SZ"], "rule": ["veto_audit_nonstd", "veto_audit_nonstd", "veto_unlock"],
                  "evidence_id": ["e1", "e2", "tushare:share_float:000410.SZ:20261110"]}).to_parquet(vd / f"{d}.veto.parquet")
    pd.DataFrame({"in_pool": [True]}).to_parquet(vd / f"{d}.parquet")
    (root / "research/daily" / d).mkdir(parents=True, exist_ok=True)
    (root / "research/daily" / d / "brain_memo.json").write_text(json.dumps(memo(d), ensure_ascii=False), encoding="utf-8")


def sources(root) -> Sources:
    return Sources(out=root, plan_fn=plan, paper_diag_fn=diag, veto_dir_fn=lambda o: o / "v", names_fn=lambda: {"000002.SZ": "万科A"})


@pytest.fixture
def src(tmp_path):
    root = tmp_path / "data"
    build_out(root)
    return sources(root)


def live(clock):
    clock.t = cst("2026-11-05T20:00:00")


def sec(chain, name, d=D):
    return next(r for r in chain.read() if r["kind"] == "freeze" and r["section"] == name and r["decision_date"] == d and r["status"] == "ok")


def test_freeze_all_sections_live(chain, cal, src, clock):
    live(clock)
    res = freeze_day(chain, cal, src, D)
    assert res == dict.fromkeys(SECTIONS, "ok")
    assert all(r["backfilled"] is False and r["reconstructed"] is False for r in chain.read())
    assert chain.verify(cal)["ok"]


def test_paper_orders_merged_as_ratio_without_amounts(chain, cal, src, clock):
    live(clock)
    freeze_day(chain, cal, src, D)
    r = sec(chain, "paper_orders")
    b = next(i for i in r["items"] if i["side_class"] == "buy")
    assert b["tiers"] == {"paper_a": 0.05, "paper_b": 0.04}         # 手算：5000/1e5、40000/1e6
    assert b["ranks"] == {"paper_a": 3, "paper_b": 2} and "第 2 名" in b["rationale"]
    assert len(r["items"]) == 2
    s = next(i for i in r["items"] if i["side_class"] == "sell")
    assert s["trade_side"] == "sell" and s["tiers"] == {"paper_a": 0.03}
    raw = chain.path.read_text(encoding="utf-8")
    assert "aum_" not in raw and "est_shares" not in raw and "40000" not in raw and "1000000" not in raw
    assert "evidence_at_approval" not in raw


def test_live_mode_report_frozen_late_is_backfilled(chain, cal, src, clock):
    """评审发现的错：事后补建标成 live。源文件自称 live 不算数，看时钟。"""
    clock.t = cal.result_visible_at(D) + timedelta(hours=3)
    freeze_day(chain, cal, src, D, allow_backfill=True)
    r = sec(chain, "paper_orders")
    assert r["source_mode"] == "live" and r["backfilled"] is True
    assert sec(chain, "premarket")["reconstructed"] is True
    assert sec(chain, "paper_diagnosis")["reconstructed"] is True
    assert r["reconstructed"] is False                               # 文件是原来的，不是重算


def test_backfill_needs_explicit_flag(chain, cal, src, clock):
    clock.t = cal.result_visible_at(D)
    with pytest.raises(BackfillRefusedError):
        freeze_day(chain, cal, src, D)
    assert chain.read() == []


def test_cannot_freeze_before_close_or_non_trading(chain, cal, src, clock):
    clock.t = close_of(D)
    with pytest.raises(ValueError, match="收盘"):
        freeze_day(chain, cal, src, D)
    clock.t = cst("2026-11-08T10:00:00")
    with pytest.raises(ValueError, match="交易日"):
        freeze_day(chain, cal, src, "2026-11-07", allow_backfill=True)


def test_one_write_per_section(chain, cal, src, clock):
    live(clock)
    freeze_day(chain, cal, src, D)
    n = len(chain.read())
    clock.t += timedelta(minutes=5)
    assert set(freeze_day(chain, cal, src, D).values()) == {"already"}
    assert len(chain.read()) == n


def test_missing_section_recorded_once_then_ok_later(chain, cal, src, clock):
    live(clock)
    p = src.memo_path(D)
    keep = p.read_text(encoding="utf-8")
    p.unlink()
    assert freeze_day(chain, cal, src, D)["brain"] == "missing"
    freeze_day(chain, cal, src, D)
    miss = [r for r in chain.read() if r["section"] == "brain"]
    assert len(miss) == 1 and "brain_memo" in miss[0]["reason"] and "items" not in miss[0]
    p.write_text(keep, encoding="utf-8")
    assert freeze_day(chain, cal, src, D)["brain"] == "ok"
    assert sec(chain, "brain")["key"] == f"freeze:{D}:brain"
    assert chain.verify(cal)["ok"]


def test_source_rewritten_after_freeze_appends_drift(chain, cal, src, clock):
    live(clock)
    freeze_day(chain, cal, src, D)
    before = sec(chain, "paper_orders")
    src.formal_path(D).write_text(json.dumps(report(D, orders=False)), encoding="utf-8")
    freeze_day(chain, cal, src, D)
    freeze_day(chain, cal, src, D)
    dr = [r for r in chain.read() if r["kind"] == "drift"]
    assert len(dr) == 1 and dr[0]["section"] == "paper_orders" and dr[0]["old_sha256"] == before["source"]["sha256"]
    assert sec(chain, "paper_orders")["items"] == before["items"]


def test_brain_reason_scrubbed_with_original_hash(chain, cal, src, clock):
    live(clock)
    freeze_day(chain, cal, src, D)
    r = sec(chain, "brain")
    a = next(i for i in r["items"] if i["action"] == "avoid_new_buy")
    orig = memo(D)["flags"][0]["reason"]
    assert a["rationale_sha256"] == text_sha256(orig) and a["side_class"] == "sell" and a["trade_side"] == "none"
    assert "1000 股" not in a["rationale"] and "aum_" not in a["rationale"] and MASK in a["rationale"]
    assert "51.07%" in a["rationale"]                                # 公开比例留着
    assert a["confidence"] is None                                   # 源里没有，不估算
    assert next(i for i in r["items"] if i["action"] == "caution")["side_class"] == "risk"
    assert "1e7" not in r["context"]["summary"]


def test_premarket_whitelist_no_capital_no_shares(chain, cal, src, clock):
    live(clock)
    freeze_day(chain, cal, src, D)
    r = sec(chain, "premarket")
    it = r["items"][0]
    assert it["weight"] == 0.05 and it["entry_low"] == 65.5 and it["stop"] == 60.0 and r["computed_at_freeze"] is True
    assert r["context"]["view"] == "public_no_account" and r["context"]["excluded"] == {"A3 否决命中": 3}
    assert "3.5 亿元" not in it["rationale"]
    s = json.dumps(r, ensure_ascii=False)
    assert "200000" not in s and "cash_needed" not in s


def plan_no_regime(d):
    return plan(d) | {"regime": {"state": None, "reason": "没有 as_of 的态势标注"}, "notes": ["态势标注里没有当天"]}


def test_premarket_without_regime_is_not_frozen_then_retried(chain, cal, src, clock):
    """真实运行踩到的竞态：评分先落地、态势后落地。缺态势的计划不能记 ok，否则一次写入把它锁死。"""
    live(clock)
    src.plan_fn = plan_no_regime
    assert freeze_day(chain, cal, src, D)["premarket"] == "missing"
    r = next(x for x in chain.read() if x["section"] == "premarket")
    assert "态势" in r["reason"] and "items" not in r
    src.plan_fn = plan
    clock.t += timedelta(minutes=5)
    assert freeze_day(chain, cal, src, D)["premarket"] == "ok"
    assert sec(chain, "premarket")["context"]["regime"]["state"] == "x"
    assert chain.verify(cal)["ok"]


def _all_ok_day(chain, cal, src, clock):
    live(clock)
    assert set(freeze_day(chain, cal, src, D).values()) == {"ok"}
    build_out(src.out, D2)
    clock.t = cst("2026-11-10T10:00:00")                             # 已过 11-05 的截止，最新决策日是 11-09
    build_out(src.out, "2026-11-09")
    freeze_auto(chain, cal, src)
    assert not [r for r in chain.read() if r["kind"] == "drift"]


def test_file_drift_after_day_passed_all_sections_ok(chain, cal, src, clock):
    """五段都 ok 的决策日过去之后，生产补跑改了源文件，也要写 drift。"""
    _all_ok_day(chain, cal, src, clock)
    src.formal_path(D).write_text(json.dumps(report(D, orders=False)), encoding="utf-8")
    clock.t += timedelta(hours=1)
    freeze_auto(chain, cal, src)
    freeze_auto(chain, cal, src)
    dr = [r for r in chain.read() if r["kind"] == "drift"]
    assert [(r["decision_date"], r["section"]) for r in dr] == [(D, "paper_orders")]
    assert chain.verify(cal)["ok"]


def test_file_drift_covers_veto_and_brain_after_day_passed(chain, cal, src, clock):
    _all_ok_day(chain, cal, src, clock)
    src.memo_path(D).write_text(json.dumps(memo(D) | {"summary": "改过"}, ensure_ascii=False), encoding="utf-8")
    pd.DataFrame({"as_of": [D], "ticker": ["000001.SZ"], "rule": ["veto_st"], "evidence_id": ["e"]}).to_parquet(src.veto_path(D))
    clock.t += timedelta(hours=1)
    freeze_auto(chain, cal, src)
    assert {r["section"] for r in chain.read() if r["kind"] == "drift"} == {"veto", "brain"}


def test_auto_survives_source_turned_into_directory(chain, cal, src, clock):
    """源路径变成目录：不崩，其他段照查。"""
    _all_ok_day(chain, cal, src, clock)
    p = src.formal_path(D)
    p.unlink()
    p.mkdir()
    pd.DataFrame({"as_of": [D], "ticker": ["000001.SZ"], "rule": ["veto_st"], "evidence_id": ["e"]}).to_parquet(src.veto_path(D))
    clock.t += timedelta(hours=1)
    freeze_auto(chain, cal, src)
    assert [r["section"] for r in chain.read() if r["kind"] == "drift"] == ["veto"]
    assert chain.verify(cal)["ok"]


def test_auto_survives_deleted_source(chain, cal, src, clock):
    _all_ok_day(chain, cal, src, clock)
    src.formal_path(D).unlink()
    clock.t += timedelta(hours=1)
    freeze_auto(chain, cal, src)
    assert not [r for r in chain.read() if r["kind"] == "drift"]


def test_auto_survives_unreadable_source(chain, cal, src, clock):
    _all_ok_day(chain, cal, src, clock)
    p = src.formal_path(D)
    os.chmod(p, 0o000)
    try:
        clock.t += timedelta(hours=1)
        freeze_auto(chain, cal, src)
    finally:
        os.chmod(p, 0o644)
    assert not [r for r in chain.read() if r["kind"] == "drift"]


def test_recent_drift_is_read_only_no_recompute(chain, cal, src, clock):
    _all_ok_day(chain, cal, src, clock)
    calls = []
    src.plan_fn = lambda d: calls.append(d) or plan(d)
    check_recent_drift(chain, cal, src, "2026-11-09")
    assert calls == []


def test_recent_drift_window_is_catchup_td(chain, cal, src, clock):
    """窗口外的日子不查。"""
    from quantmind.v2.decision_ledger import freeze as fz
    _all_ok_day(chain, cal, src, clock)
    src.formal_path(D).write_text(json.dumps(report(D, orders=False)), encoding="utf-8")
    edge = cal.days[cal.index(D) + fz.CATCHUP_TD - 1]
    clock.t += timedelta(hours=1)
    check_recent_drift(chain, cal, src, edge)
    assert len([r for r in chain.read() if r["kind"] == "drift"]) == 1
    src.formal_path(D).write_text(json.dumps(report(D)) + " ", encoding="utf-8")
    check_recent_drift(chain, cal, src, cal.next_session(edge))
    assert len([r for r in chain.read() if r["kind"] == "drift"]) == 1


def test_plan_change_before_cutoff_appends_drift_once(chain, cal, src, clock):
    live(clock)
    freeze_day(chain, cal, src, D)
    before = sec(chain, "premarket")
    src.plan_fn = lambda d: plan(d) | {"notes": ["晚到的说明"]}
    freeze_day(chain, cal, src, D)
    freeze_day(chain, cal, src, D)
    dr = [r for r in chain.read() if r["kind"] == "drift"]
    assert len(dr) == 1 and dr[0]["section"] == "premarket" and dr[0]["old_sha256"] == before["source"]["sha256"]
    assert sec(chain, "premarket") == before
    assert chain.verify(cal)["ok"]


def test_plan_unchanged_no_drift(chain, cal, src, clock):
    live(clock)
    freeze_day(chain, cal, src, D)
    freeze_day(chain, cal, src, D)
    assert not [r for r in chain.read() if r["kind"] == "drift"]


def test_plan_not_recomputed_after_cutoff(chain, cal, src, clock):
    """截止之后结果已可见，再算没有意义，也不写 drift。"""
    live(clock)
    freeze_day(chain, cal, src, D)
    clock.t = cal.result_visible_at(D)
    calls = []
    src.plan_fn = lambda d: calls.append(d) or plan(d) | {"notes": ["截止后才变"]}
    freeze_day(chain, cal, src, D, allow_backfill=True)
    assert calls == [] and not [r for r in chain.read() if r["kind"] == "drift"]


def test_plan_recompute_crash_does_not_stop_freeze(chain, cal, src, clock):
    live(clock)
    freeze_day(chain, cal, src, D)

    def boom(d):
        raise RuntimeError("坏了")
    src.plan_fn = boom
    assert set(freeze_day(chain, cal, src, D).values()) == {"already"}


def test_paper_diagnosis_not_shown_and_no_position(chain, cal, src, clock):
    live(clock)
    freeze_day(chain, cal, src, D)
    r = sec(chain, "paper_diagnosis")
    assert r["shown_to_user"] is False and "个人账户" in r["context"]["coverage_note"]
    it = r["items"][0]
    assert it["tiers"] == {"paper_a": 1.0, "paper_b": 1.0} and it["side_class"] == "sell" and it["trade_side"] == "sell"
    s = json.dumps(r, ensure_ascii=False)
    assert "12,345" not in s and "suggested_shares" not in s and "market_value" not in s


def test_veto_dedup_and_public_name(chain, cal, src, clock):
    live(clock)
    freeze_day(chain, cal, src, D)
    r = sec(chain, "veto")
    assert [i["item_id"] for i in r["items"]] == [f"{D}:veto:000002.SZ:veto_audit_nonstd", f"{D}:veto:000410.SZ:veto_unlock"]
    assert r["items"][0]["evidence_ids"] == ["e1", "e2"] and r["items"][0]["name"] == "万科A"


def test_veto_is_not_marked_shown(chain, cal, src, clock):
    """页面只折叠显示只数和几个例子，不是逐条展示。"""
    live(clock)
    freeze_day(chain, cal, src, D)
    r = sec(chain, "veto")
    assert r["shown_to_user"] is False and "只数" in r["context"]["display_note"]
    assert sec(chain, "paper_orders")["shown_to_user"] is True and sec(chain, "premarket")["shown_to_user"] is True


def test_unknown_action_is_recorded_as_missing_not_guessed(chain, cal, src, clock, tmp_path):
    live(clock)
    m = memo(D)
    m["flags"][0]["action"] = "yolo"
    src.memo_path(D).write_text(json.dumps(m), encoding="utf-8")
    assert freeze_day(chain, cal, src, D)["brain"] == "missing"


def test_one_section_crash_does_not_stop_the_rest(chain, cal, src, clock):
    live(clock)

    def boom(d):
        raise RuntimeError("坏了")
    src.plan_fn = boom
    res = freeze_day(chain, cal, src, D)
    assert res["premarket"] == "missing" and res["paper_diagnosis"] == "ok" and res["veto"] == "ok"
    assert "RuntimeError" in next(r for r in chain.read() if r["section"] == "premarket")["reason"]


def test_privacy_gate_blocks_section_and_records_why(chain, cal, src, clock):
    """白名单漏了也写不进去：这一段记 missing，其他段照常。"""
    live(clock)
    from quantmind.v2.decision_ledger import freeze as fz

    def leaky(d, s):
        return fz.Frozen(items=[{"item_id": "i", "shares": 100}], source={"kind": "file"})
    old = fz.EXTRACT["veto"]
    fz.EXTRACT["veto"] = leaky
    try:
        res = freeze_day(chain, cal, src, D)
    finally:
        fz.EXTRACT["veto"] = old
    assert res["veto"] == "missing" and res["brain"] == "ok"
    assert '"shares"' not in chain.path.read_text(encoding="utf-8")
    assert chain.verify(cal)["ok"]


def test_report_for_other_date_is_missing(chain, cal, src, clock):
    live(clock)
    src.formal_path(D).write_text(json.dumps(report("2026-11-04")), encoding="utf-8")
    assert freeze_day(chain, cal, src, D)["paper_orders"] == "missing"


def test_auto_catches_up_gap_as_backfilled(chain, cal, src, clock):
    live(clock)
    freeze_day(chain, cal, src, D)
    build_out(src.out, D2)
    build_out(src.out, "2026-11-09")
    clock.t = cst("2026-11-10T08:00:00")                             # 决策日 11-09 还来得及，11-06 已错过
    latest, res = freeze_auto(chain, cal, src)
    assert latest == "2026-11-09" and list(res) == [D2, "2026-11-09"]
    assert sec(chain, "veto", D2)["backfilled"] is True
    assert sec(chain, "veto", "2026-11-09")["backfilled"] is False
    assert chain.verify(cal)["ok"]


def test_auto_empty_ledger_starts_at_latest_only(chain, cal, src, clock):
    build_out(src.out, D2)
    clock.t = cst("2026-11-07T10:00:00")
    latest, res = freeze_auto(chain, cal, src)
    assert latest == D2 and list(res) == [D2]
    assert all(r["backfilled"] is False for r in chain.read())


# ---------------------------------------------------------------------------- 隐私
@pytest.mark.parametrize("t", ["1000 股", "2,709,100股", "3 手", "12.5 元", "-202800.49 万元", "13.29亿元", "aum_1e7 档", "aum_1e5", "1e7 档", "1e6", "10 万", "1000 万",
                               "¥500", "十万档", "千万元", "100 万 / 1000 万"])
def test_scrub_masks_amounts(t):
    assert not re.search(r"\d\s*(股|手|元|万|亿)|aum_|1e\d", scrub(f"前缀{t}后缀").replace("前缀", ""))
    with pytest.raises(PrivacyError):
        assert_clean({"a": [{"b": f"x {t}"}]})


JUDGE_LEAKS = ["持有五万元", "五万元", "两万股", "三亿", "三千股", "五百股", "两手", "1.5个亿", "300w", "300W", "50k", "1,000,000", "$3000", "RMB3000", "rmb 3000",
               "3000块", "AUM_100000", "aum 100000", "1E6", "壹佰万", "三百万", "持有 300 万"]


@pytest.mark.parametrize("t", JUDGE_LEAKS)
def test_judge_measured_leaks_are_blocked(t):
    assert find_violation({"a": f"前缀 {t} 后缀"}) is not None
    assert find_violation({"a": scrub(f"前缀 {t} 后缀")}) is None
    with pytest.raises(PrivacyError):
        assert_user_text(t)


@pytest.mark.parametrize("t", ["跌破 10.5", "止损价 10.07", "20 日内不跌破 10.5", "跌 8% 就证伪", "亏 5% 就走", "亏 50% 就走", "持有 40 个交易日后没跑赢", "买入后 20 日跑输",
                               "持有一周", "2026-11-20 前不涨", "减仓 3 成"])
def test_user_text_allows_ratios_days_prices(t):
    assert_user_text(t)


@pytest.mark.parametrize("t", ["持有 5000", "成本 10.5", "本金 20", "买了 800", "持有五千", "账户 12", "1500", "跌破 1500", "12345", "仓位市值 88", "资金二十"])
def test_user_text_rejects_bare_money_context(t):
    with pytest.raises(PrivacyError):
        assert_user_text(t)


@pytest.mark.parametrize("t", ["五千", "三百", "三十来万", "十多万", "半个亿", "一百来股", "五千多", "1千", "1.5 million", "3 thousand", "two hundred", "1.2e6", "1e4", "万一跌了"])
def test_user_text_rejects_fuzzy_amounts(t):
    with pytest.raises(PrivacyError):
        assert_user_text(t)


@pytest.mark.parametrize("t", ["三十来万", "十多万", "半个亿", "一百来股", "1千", "3千块", "2百股"])
def test_frozen_text_masks_fuzzy_amounts(t):
    assert find_violation({"a": t}) is not None and find_violation({"a": scrub(t)}) is None


@pytest.mark.parametrize("t", ["3 百分点", "涨幅 5 百分位"])
def test_frozen_text_keeps_percentile_words(t):
    assert scrub(t) == t


JUDGE_RECHECK = ["账上 3 000 000", "3 000 000", "1 000", "五十w", "十w", "三十k", "两k", "三kw", "3m", "3M", "3 mil", "3.5kw", "1.2m", "100 shares", "1 share"]


@pytest.mark.parametrize("t", JUDGE_RECHECK)
def test_recheck_forms_blocked_on_both_gates(t):
    assert find_violation({"a": t}) is not None and find_violation({"a": scrub(t)}) is None
    with pytest.raises(PrivacyError):
        assert_user_text(t)


@pytest.mark.parametrize("t", ["按计划执行", "等回调再说", "跌破 12.5", "跌破 12.50 离场", "跌破 20 日线", "站上 5 日线加仓", "周五收盘前看", "持有到下周一", "持有到周三", "持有到周3", "持有到星期三", "持有到礼拜三",
                               "持有两周", "持有 5 天", "持有十二天", "持有二十个交易日", "持有一段时间", "持有至二季度", "持有到三季", "卖出一半", "减仓一半", "减仓三成", "减仓 30%", "卖出 50%",
                               "买入后看量能", "成本线附近止损", "亏 5% 走", "亏损超过 8%", "盈利 20% 了结", "浮亏一点", "沪深 300 破 380", "三季报", "一季报不及预期", "第一次放量", "三日不涨就走",
                               "十日线", "二十日线", "两连板", "第三天", "T+1", "1.5 倍量", "PE 15", "ROE 12%", "跌破 99.5", "放量 2 倍", "分两段卖出", "2026年11月", "2026-11-20 前"])
def test_user_text_natural_phrases_allowed(t):
    assert_user_text(t)


@pytest.mark.parametrize("t", ["成本 12.5", "买入价 12.5", "持有二十", "资金十二", "卖出300", "持有 5 ", "买入十二"])
def test_user_text_anchoring_still_rejects(t):
    with pytest.raises(PrivacyError):
        assert_user_text(t)


@pytest.mark.parametrize("t", ["p_ret_3m", "p_pos_52w", "x_1m = 3", "3 months", "5 min"])
def test_frozen_text_keeps_names_with_unit_letters(t):
    assert scrub(t) == t


def test_user_text_none_is_fine():
    assert_user_text(None)
    assert_user_text("")


def test_scrub_keeps_feature_names_and_hashes():
    assert scrub("p_pos_52w = 0.8") == "p_pos_52w = 0.8"
    h = "1e6" + "a" * 61
    assert_clean({"sha256": h, "x": "a1e7b"})


@pytest.mark.parametrize("t", ["解禁合计 51.07%", "前 10 大股东", "5 股东减持", "10 股票", "2 手续费", "beta 2.14", "止损价 10.07", "2026-10-22 大单", "持有 40 个交易日"])
def test_scrub_keeps_public_ratios(t):
    assert scrub(t) == t
    assert_clean({"a": t})


@pytest.mark.parametrize("k", ["shares", "est_value", "equity", "cash", "aum", "capital", "market_value", "Shares"])
def test_forbidden_keys_blocked_on_append(chain, k):
    with pytest.raises(PrivacyError):
        chain.append(ev() | {"context": {"x": [{k: 1}]}})
    assert not chain.path.exists()


def test_privacy_error_does_not_echo_value():
    with pytest.raises(PrivacyError) as e:
        assert_clean({"note": "买了 12345 股"})
    assert "12345" not in str(e.value)


def test_verify_catches_amount_added_by_rewrite(chain, cal):
    chain.append(ev("a"))
    r = chain.read()[0]
    _rewrite(chain, [r | {"note": "1000 股"}])
    assert any("金额" in e for e in chain.verify(cal)["errors"])


# ---------------------------------------------------------------------------- 用户动作（命令行）
@pytest.fixture
def cli_env(tmp_path, monkeypatch, cal, src, clock):
    led = tmp_path / "cli_led"
    monkeypatch.setenv("QM_DECISION_LEDGER_DIR", str(led))
    monkeypatch.setattr(Calendar, "load", classmethod(lambda c, lake=None: cal))
    live(clock)
    ch = Chain(led, clock)
    freeze_day(ch, cal, src, D)
    return ch


IID = f"{D}:brain:301489.SZ:avoid_new_buy"


def test_cli_act_records_and_list_shows_unrecorded(cli_env, cal, capsys):
    assert cli(["list", "--section", "brain"]) == 0
    assert capsys.readouterr().out.count("用户：未记录") == 2
    assert cli(["act", "--item", IID, "--did", "不照做", "--falsify", "20 日内不跌破 10.5"]) == 0
    capsys.readouterr()
    cli(["list", "--section", "brain"])
    out = capsys.readouterr().out
    assert "用户：不照做" in out and out.count("用户：未记录") == 1
    r = [x for x in cli_env.read() if x["kind"] == "user_action"]
    assert r[0]["falsify"] == "20 日内不跌破 10.5" and "recorded_at" in r[0]
    assert cli(["verify"]) == 0


def test_cli_act_appends_never_edits(cli_env, capsys):
    assert cli(["act", "--item", IID, "--did", "followed"]) == 0
    assert cli(["act", "--item", IID, "--did", "partial", "--fraction", "0.5"]) == 0
    r = [x for x in cli_env.read() if x["kind"] == "user_action"]
    assert [x["did"] for x in r] == ["照做", "部分照做"] and r[1]["fraction"] == 0.5


@pytest.mark.parametrize("args", [["--did", "也许"], ["--did", "未记录"], ["--did", "照做", "--note", "买了 1000 股"],
                                  ["--did", "照做", "--falsify", "亏 5000 元就走"], ["--did", "照做", "--fraction", "0.5"],
                                  ["--did", "部分照做", "--fraction", "1.5"], ["--did", "照做", "--note", "持有五万元"],
                                  ["--did", "照做", "--falsify", "持有 300w"], ["--did", "照做", "--note", "成本 10.5"], ["--did", "照做", "--falsify", "成本 10.5"]])
def test_cli_act_rejects_bad_input(cli_env, args, capsys):
    n = len(cli_env.read())
    assert cli(["act", "--item", IID, *args]) == 2
    assert len(cli_env.read()) == n


def test_cli_act_marks_late_and_says_so(cli_env, capsys):
    """真实时钟晚于决策日 11-05 的下一交易日收盘：记得进去，但标 late。"""
    assert cli(["act", "--item", IID, "--did", "照做"]) == 0
    cap = capsys.readouterr()
    assert json.loads(cap.out.splitlines()[-1])["late"] is True and "late=true" in cap.err
    r = [x for x in cli_env.read() if x["kind"] == "user_action"][0]
    assert r["decision_date"] == D and r["act_deadline"].startswith("2026-11-06T15:00")


def test_cli_act_unknown_item(cli_env):
    assert cli(["act", "--item", "2026-01-01:x:y:z", "--did", "照做"]) == 2


def test_cli_has_no_time_argument():
    src_txt = (REPO / "quantmind/v2/decision_ledger/__main__.py").read_text(encoding="utf-8")
    flags = re.findall(r'add_argument\("(--[a-z-]+)"', src_txt)
    assert flags and not [f for f in flags if re.search(r"time|at$|when|clock|stamp", f)]


def test_cli_refuses_personal_dir(monkeypatch, tmp_path):
    from quantmind.v2.decision_ledger import views as vw
    monkeypatch.setattr(vw, "PERSONAL", str(tmp_path / "假的个人目录"))
    monkeypatch.setenv("QM_DECISION_LEDGER_DIR", vw.PERSONAL + "/x")
    with pytest.raises(SystemExit):
        cli(["verify"])


# ---------------------------------------------------------------------------- 打分：手算的小行情
TK = ["A0001.SZ", "A0002.SZ", "A0003.SZ", "A0004.SZ", "A0005.SZ", "A0006.SZ", "A0007.SZ", "B0001.SZ", "C0001.SZ"]
# 上面的代码不是真实板块前缀，limit_pct 走主板 10%
BAR_DAYS = pd.bdate_range("2026-11-02", "2026-12-04")


def make_market() -> dict:
    idx = BAR_DAYS
    base = dict.fromkeys(TK, 10.0)
    close = pd.DataFrame(base, index=idx)
    op, hi, lo, pre = close.copy(), close.copy(), close.copy(), close.copy()
    vol = pd.DataFrame(1000.0, index=idx, columns=TK)
    adj = pd.DataFrame(1.0, index=idx, columns=TK)
    e = idx[1]                                                       # 决策日 idx[0]，入场日
    x5 = idx[5]
    # A0001：开盘 10，低 9，高 12，收 11（E 当天）；第 5 日收 12
    op.loc[e:, "A0001.SZ"] = 10.0
    close.loc[e:, "A0001.SZ"] = 11.0
    hi.loc[e, "A0001.SZ"], lo.loc[e, "A0001.SZ"] = 12.0, 9.0
    close.loc[x5:, "A0001.SZ"] = 12.0
    hi.loc[x5, "A0001.SZ"] = 13.0
    # 同业 A0002..A0007 全部 +5%（第 5 日 +10%）
    for t in TK[1:7]:
        close.loc[e:, t] = 10.5
        close.loc[x5:, t] = 11.0
    # B0001：入场日开盘涨停；C0001：入场日开盘跌停
    op.loc[e, "B0001.SZ"] = 11.0
    op.loc[e, "C0001.SZ"] = 9.0
    close.loc[e:, "C0001.SZ"] = 9.0
    pre.iloc[1:] = close.shift(1).iloc[1:]
    pre.loc[e, "B0001.SZ"] = 10.0
    m = {"open": op, "high": hi, "low": lo, "close": close, "pre_close": pre, "vol": vol, "adj": adj, "dates": idx}
    m["idx_open"] = pd.DataFrame({"000300.SH": 100.0, "000852.SH": 100.0, "932000.CSI": 100.0}, index=idx)
    m["idx_close"] = pd.DataFrame({"000300.SH": 102.0, "000852.SH": 100.0, "932000.CSI": 100.0}, index=idx)
    return m


D0 = str(BAR_DAYS[0].date())
POOL = TK[:7]


@pytest.fixture
def mkt(monkeypatch):
    m = make_market()
    monkeypatch.setattr(aa, "market", lambda: m)
    monkeypatch.setattr(aa, "_is_st", lambda d: set())
    return m


@pytest.fixture
def deps(mkt):
    ind = pd.Series(dict.fromkeys(TK[:7], "电子") | {"B0001.SZ": "银行"})
    return sc.ScoreDeps(market_fn=lambda: mkt, forward_fn=sc.default_forward, pool_fn=lambda d: (POOL, "测试池"), industry_fn=lambda d: ind, st_fn=lambda d: set())


def it(t, side, trade, sec_="veto", d=D0, act=None):
    return make_item(d, sec_, t, act or f"{side}_{trade}", side, trade)


def freeze_items(chain, cal, items, d=D0, section="veto"):
    return chain.append({"kind": "freeze", "key": f"freeze:{d}:{section}", "decision_date": d, "section": section, "status": "ok", "next_session": cal.next_session(d),
                         "result_visible_at": iso(cal.result_visible_at(d)), "computed_at_freeze": False, "shown_to_user": True, "items": items})


def row(chain, iid, h):
    return next(x for r in chain.read() if r["kind"] == "score" and r["h"] == h for x in r["rows"] if x["item_id"] == iid)


@pytest.fixture
def scored(chain, cal, clock, deps):
    clock.t = cst("2026-11-02T20:00:00")
    items = [it("A0001.SZ", "buy", "buy"), it("A0001.SZ", "sell", "sell", act="s"), it("B0001.SZ", "buy", "buy"), it("C0001.SZ", "sell", "sell"),
             it("B0001.SZ", "sell", "none", act="veto"), it("C0001.SZ", "risk", "none")]
    freeze_items(chain, cal, items)
    clock.t = cst("2026-12-20T20:00:00")
    res = sc.score_all(chain, cal, deps)
    return items, res


def approx(x):
    return pytest.approx(x, abs=1e-9)


def test_score_hand_calc_h1(chain, scored):
    items, res = scored
    assert res["written"] == 3
    r = row(chain, items[0]["item_id"], 1)
    assert r["status"] == "ok" and r["ret"] == approx(0.10)                  # 10 → 11
    assert r["ex_hs300"] == approx(0.10 - 0.02)
    # 等权池：A0001 +10%，A0002..7 +5%，共 7 只
    assert r["ex_pool"] == approx(0.10 - (0.10 + 6 * 0.05) / 7)
    # 同行业不含本股：六只 +5%
    assert r["ex_industry"] == approx(0.05) and r["industry"] == "电子"
    assert r["mae"] == approx(0.10)                                          # 低点 9，1 − 9/10


def test_score_hand_calc_h5_and_sell_mae(chain, scored):
    items, _ = scored
    r = row(chain, items[0]["item_id"], 5)
    assert r["ret"] == approx(0.20) and r["ex_industry"] == approx(0.10) and r["mae"] == approx(0.10)
    s = row(chain, items[1]["item_id"], 5)
    assert s["ret"] == approx(0.20) and s["mae"] == approx(0.30)             # 卖了之后最高 13，13/10 − 1


def test_score_blocked_and_not_a_trade(chain, scored):
    items, _ = scored
    assert row(chain, items[2]["item_id"], 1)["status"] == "blocked_limit_up"
    assert row(chain, items[3]["item_id"], 1)["status"] == "blocked_limit_down"
    assert row(chain, items[4]["item_id"], 1)["status"] == "ok"              # 否决不是交易，涨停不挡
    assert row(chain, items[5]["item_id"], 1)["status"] == "ok"


def test_score_industry_thin_and_missing(chain, scored):
    items, _ = scored
    assert row(chain, items[4]["item_id"], 1)["note"] == "industry_thin"
    assert row(chain, items[3]["item_id"], 1)["note"] == "industry_missing"


def test_score_suspended_and_unknown_ticker(chain, cal, clock, deps, mkt):
    clock.t = cst("2026-11-02T20:00:00")
    mkt["vol"].loc[BAR_DAYS[1], "A0002.SZ"] = 0.0
    a, b = it("A0002.SZ", "buy", "buy"), it("ZZZZZ.SZ", "sell", "none")
    freeze_items(chain, cal, [a, b])
    clock.t = cst("2026-11-04T20:00:00")
    sc.score_all(chain, cal, deps)
    assert row(chain, a["item_id"], 1)["status"] == "suspended_at_entry" and row(chain, a["item_id"], 1)["ret"] is None
    assert row(chain, b["item_id"], 1)["status"] == "suspended_at_entry"


def test_score_uses_adjusted_prices(chain, cal, clock, deps, mkt):
    """持有期内除权：未复权价腰斩，复权收益不变。"""
    clock.t = cst("2026-11-02T20:00:00")
    t = "A0002.SZ"
    x5 = BAR_DAYS[5]
    mkt["open"].loc[x5:, t] /= 2
    mkt["close"].loc[x5:, t] /= 2
    mkt["high"].loc[x5:, t] /= 2
    mkt["low"].loc[x5:, t] /= 2
    mkt["adj"].loc[x5:, t] = 2.0
    a = it(t, "buy", "buy")
    freeze_items(chain, cal, [a])
    clock.t = cst("2026-11-20T20:00:00")
    sc.score_all(chain, cal, deps)
    assert row(chain, a["item_id"], 5)["ret"] == approx(0.10)


def test_score_entry_price_is_adjusted_too(chain, cal, clock, deps, mkt):
    """入场价也要复权：全程复权因子 3，第 5 日起除权变 6、未复权价减半，收益仍是 +10%。"""
    clock.t = cst("2026-11-02T20:00:00")
    t = "A0002.SZ"
    x5 = BAR_DAYS[5]
    for k in ("open", "close", "high", "low"):
        mkt[k].loc[x5:, t] /= 2
    mkt["adj"][t] = 3.0
    mkt["adj"].loc[x5:, t] = 6.0
    a = it(t, "buy", "buy")
    freeze_items(chain, cal, [a])
    clock.t = cst("2026-11-20T20:00:00")
    sc.score_all(chain, cal, deps)
    assert row(chain, a["item_id"], 5)["ret"] == approx(0.10)


def test_score_exit_day_suspended_uses_last_close(chain, cal, clock, deps, mkt):
    """退出日停牌：沿用最后一个收盘，不是空值。"""
    clock.t = cst("2026-11-02T20:00:00")
    t, x5 = "A0002.SZ", BAR_DAYS[5]
    for k in ("open", "close", "high", "low"):
        mkt[k].loc[x5, t] = np.nan
    mkt["vol"].loc[x5, t] = 0.0
    a = it(t, "buy", "buy")
    freeze_items(chain, cal, [a])
    clock.t = cst("2026-11-20T20:00:00")
    sc.score_all(chain, cal, deps)
    r = row(chain, a["item_id"], 5)
    assert r["status"] == "ok" and r["ret"] == approx(0.05)


def test_score_entry_date_must_match_calendar(chain, cal, clock, deps):
    clock.t = cst("2026-11-02T20:00:00")
    freeze_items(chain, cal, [it("A0001.SZ", "buy", "buy")])
    clock.t = cst("2026-12-20T20:00:00")

    def wrong_entry(tk, d, hs, pool):
        f = sc.default_forward(tk, d, hs, pool)
        f["meta"]["entry_date"] = "2026-11-04"
        return f
    deps.forward_fn = wrong_entry
    res = sc.score_all(chain, cal, deps)
    assert res["written"] == 0 and any("入场日" in p for p in res["pending"])


@pytest.mark.parametrize(("names", "note"), [(TK[:5], "industry_thin"), (TK[:6], None)])
def test_score_industry_needs_5_peers(chain, cal, clock, deps, names, note):
    """本股之外 4 只不够，5 只够。"""
    clock.t = cst("2026-11-02T20:00:00")
    deps.industry_fn = lambda d: pd.Series(dict.fromkeys(names, "电子"))
    a = it("A0001.SZ", "buy", "buy")
    freeze_items(chain, cal, [a])
    clock.t = cst("2026-11-04T20:00:00")
    sc.score_all(chain, cal, deps)
    r = row(chain, a["item_id"], 1)
    assert r["note"] == note and (r["ex_industry"] is None) == (note is not None)


def test_score_point_in_time_inputs_use_decision_date(chain, cal, clock, deps):
    """研究池、行业、ST 都按决策日取，不能用入场日（未来函数）。"""
    seen = {"pool": [], "ind": [], "st": []}
    pool, ind, st = deps.pool_fn, deps.industry_fn, deps.st_fn
    deps.pool_fn = lambda d: seen["pool"].append(d) or pool(d)
    deps.industry_fn = lambda d: seen["ind"].append(d) or ind(d)
    deps.st_fn = lambda d: seen["st"].append(d) or st(d)
    clock.t = cst("2026-11-02T20:00:00")
    freeze_items(chain, cal, [it("A0001.SZ", "buy", "buy")])
    clock.t = cst("2026-12-20T20:00:00")
    sc.score_all(chain, cal, deps)
    assert seen == {"pool": [D0], "ind": [D0], "st": [D0]}


def test_score_only_when_matured_and_once(chain, cal, clock, deps):
    clock.t = cst("2026-11-02T20:00:00")
    freeze_items(chain, cal, [it("A0001.SZ", "buy", "buy")])
    assert sc.score_all(chain, cal, deps)["written"] == 0            # 第 1 日 11-03 还没收盘
    clock.t = close_of("2026-11-03") + timedelta(seconds=1)
    assert sc.score_all(chain, cal, deps)["written"] == 1
    clock.t += timedelta(hours=1)
    assert sc.score_all(chain, cal, deps)["written"] == 0
    clock.t = cst("2026-11-10T20:00:00")
    assert sc.score_all(chain, cal, deps)["written"] == 1            # h=5
    assert chain.verify(cal)["ok"]


def test_score_waits_when_panel_or_benchmark_missing(chain, cal, clock, deps, mkt):
    clock.t = cst("2026-11-02T20:00:00")
    freeze_items(chain, cal, [it("A0001.SZ", "buy", "buy")])
    mkt["idx_close"].loc[BAR_DAYS[1], "000300.SH"] = np.nan
    clock.t = cst("2026-12-20T20:00:00")
    res = sc.score_all(chain, cal, deps)
    assert res["written"] == 2 and any("沪深 300" in p for p in res["pending"]) and res["written"]
    assert [r["h"] for r in chain.read() if r["kind"] == "score"] == [5, 20]


def test_score_panel_shorter_than_exit_stays_pending(chain, cal, clock, deps, mkt):
    clock.t = cst("2026-11-02T20:00:00")
    freeze_items(chain, cal, [it("A0001.SZ", "buy", "buy")])
    for k in ("open", "high", "low", "close", "pre_close", "vol", "adj"):
        mkt[k] = mkt[k].iloc[:4]
    mkt["dates"] = mkt["close"].index
    clock.t = cst("2026-12-20T20:00:00")
    res = sc.score_all(chain, cal, deps)
    assert res["written"] == 1 and len(res["pending"]) == 2 and all("行情到" in p for p in res["pending"])


def test_score_matches_forward_for_buys(chain, scored, deps):
    items, _ = scored
    f = aa.forward(["A0001.SZ"], D0, horizons=(1, 5), pool=POOL)
    assert row(chain, items[0]["item_id"], 5)["ret"] == approx(f["rows"][0]["ret_5"])
    assert row(chain, items[0]["item_id"], 5)["ex_pool"] == approx(f["rows"][0]["excess_pool_5"])


def test_score_no_market_load_when_nothing_due(chain, cal, clock):
    def boom():
        raise AssertionError("不该读行情")
    assert sc.score_all(chain, cal, sc.ScoreDeps(market_fn=boom))["written"] == 0


# ---------------------------------------------------------------------------- 指标
def fake_events(cal, n, *, side="sell", section="veto", backfilled=False, ret=-0.01, did=None, late=False, start=0, spacing=1, same_day=False):
    """n 笔不重复的决策（同日不同代码），打好分。"""
    ev_, items = [], []
    d0 = cal.days[cal.index("2026-11-02") + start]
    for i in range(n):
        d = d0 if same_day else cal.days[cal.index(d0) + i * spacing]
        iid = f"{d}:{section}:{i:06d}.SZ:{side}"
        items.append((d, {"item_id": iid, "decision_date": d, "section": section, "ticker": f"{i:06d}.SZ", "action": side, "side_class": side, "trade_side": "none"}))
    for d, x in items:
        ev_.append({"kind": "freeze", "status": "ok", "decision_date": d, "section": section, "backfilled": backfilled, "frozen_at": "x", "items": [x]})
    for d, x in items:
        exit_ = cal.nth_after(d, 1)
        if did:
            ev_.append({"kind": "user_action", "item_id": x["item_id"], "did": did, "late": late})
        ev_.append({"kind": "score", "h": 1, "exit_date": exit_, "decision_date": d, "section": section,
                    "rows": [{"item_id": x["item_id"], "status": "ok", "ex_hs300": ret, "ex_pool": ret, "ex_industry": None, "mae": 0.02}]})
    return ev_


def p1(res, h="1"):
    return res["primary"][h]["P1_sell_excess"]["pooled"]["hs300"]


def test_under_30_counts_only(cal):
    r = rp.metrics(fake_events(cal, 29), cal)
    c = p1(r)
    assert c["n"] == 29 and "mean" not in c and "median" not in c and "neg_share" not in c and "只计数" in c["note"]
    assert "mean" not in r["secondary"]["1"]["S2_mae"]["sell"]


def test_30_reports_rates(cal):
    c = p1(rp.metrics(fake_events(cal, 30), cal))
    assert c["n"] == 30 and c["mean"] == pytest.approx(-0.01) and c["neg_share"] == 1.0


def test_backfilled_excluded_by_default(cal):
    e = fake_events(cal, 30, backfilled=True)
    r = rp.metrics(e, cal)
    assert p1(r)["n"] == 0 and r["counts"]["items_backfilled"] == 30 and r["counts"]["items_live"] == 0
    assert p1(rp.metrics(e, cal, include_backfilled=True))["n"] == 30


def test_dedupe_repeat_within_20td(cal):
    """同一事件连续出现：只算第一次；隔 21 个交易日算新事件。"""
    ds = ["2026-11-02", "2026-11-03", cal.nth_after("2026-11-03", 21)]
    items = {f"{d}:veto:X:v": {"section": "veto", "ticker": "X", "action": "v", "decision_date": d} for d in ds}
    assert rp.new_events(items, cal) == {f"{ds[0]}:veto:X:v", f"{ds[2]}:veto:X:v"}


def test_dedupe_boundary_exactly_20td(cal):
    a, x = "2026-11-02", cal.nth_after("2026-11-02", 20)
    y = cal.nth_after(x, 21)
    ids = {f"{d}:veto:X:v": {"section": "veto", "ticker": "X", "action": "v", "decision_date": d} for d in (a, x, y)}
    assert rp.new_events(ids, cal) == {f"{a}:veto:X:v", f"{y}:veto:X:v"}     # 隔 20 日不算新，隔 21 日算


def test_pooled_sell_one_per_day_ticker(cal):
    a = fake_events(cal, 30, same_day=True)
    b = fake_events(cal, 30, same_day=True, section="brain", ret=-0.5)
    r = rp.metrics(a + b, cal)
    assert p1(r)["n"] == 30
    assert r["primary"]["1"]["P1_sell_excess"]["by_section"]["brain"]["hs300"]["n"] == 30


def test_blocked_not_in_stats_but_counted(cal):
    e = fake_events(cal, 30)
    for r in e:
        if r["kind"] == "score":
            r["rows"][0]["status"] = "blocked_limit_down"
            break
    res = rp.metrics(e, cal)
    assert p1(res)["n"] == 29 and res["counts"]["score_status"]["blocked_limit_down"] == 1


def test_p2_needs_both_groups_30(cal):
    a = fake_events(cal, 30, did="照做", ret=-0.02)
    b = fake_events(cal, 29, did="不照做", ret=0.01, section="brain", same_day=True, start=40)
    r = rp.metrics(a + b, cal)["primary"]["1"]["P2_followed_diff"]
    assert r["counts"]["照做"] == 30 and r["counts"]["不照做"] == 29
    assert r["hs300"]["diff"] is None and "mean" not in r["hs300"]["not_followed"] and r["hs300"]["diff_note"]


def test_p2_diff_when_both_30(cal):
    a = fake_events(cal, 30, did="照做", ret=-0.02)
    b = fake_events(cal, 30, did="不照做", ret=0.01, section="brain", same_day=True, start=40)
    r = rp.metrics(a + b, cal)["primary"]["1"]["P2_followed_diff"]
    assert r["hs300"]["diff"] == pytest.approx(-0.03)


def test_p2_late_records_excluded(cal):
    r = rp.metrics(fake_events(cal, 30, did="照做", late=True), cal)["primary"]["1"]["P2_followed_diff"]
    assert r["counts"]["late"] == 30 and r["counts"]["照做"] == 0


def test_p2_unrecorded_never_guessed(cal):
    r = rp.metrics(fake_events(cal, 30), cal)
    assert r["primary"]["1"]["P2_followed_diff"]["counts"]["未记录"] == 30
    assert r["counts"]["user_action"] == {"未记录": 30}


def test_last_valid_record_wins():
    acts = {"i": [{"did": "照做", "late": False}, {"did": "不照做", "late": False}, {"did": "照做", "late": True}]}
    assert rp.did_valid("i", acts) == "不照做"
    assert rp.did_valid("j", acts) == "未记录"
    assert rp.did_valid("k", {"k": [{"did": "照做", "late": True}]}) == "late"
    assert rp.user_status("i", acts) == "照做" and rp.user_status("j", acts) == "未记录"


def overlap(cal, a_did=None, b_did=None, n=30, late_a=False, late_b=False):
    """同一天 n 只同时在 veto、brain 两段，都卖出类。"""
    return fake_events(cal, n, same_day=True, did=a_did, late=late_a) + fake_events(cal, n, same_day=True, section="brain", did=b_did, late=late_b)


def p2(res):
    return res["primary"]["1"]["P2_followed_diff"]["counts"]


def test_p2_sees_action_recorded_on_merged_away_section(cal):
    """合并只留第一段时，记在另一段上的动作不能变成未记录。两个方向都试：结果不能依赖冻结顺序。"""
    assert p2(rp.metrics(overlap(cal, b_did="照做"), cal))["照做"] == 30
    c = p2(rp.metrics(overlap(cal, a_did="照做"), cal))
    assert c["照做"] == 30 and c["未记录"] == 0


def test_p2_sees_action_on_section_blocked_at_entry(cal):
    """同一只票：veto 段 ok，paper_orders 段开盘跌停被挡。动作记在被挡的那段也算数。"""
    a = fake_events(cal, 30, same_day=True)
    b = fake_events(cal, 30, same_day=True, section="paper_orders", did="照做")
    for r in b:
        if r["kind"] == "score":
            r["rows"][0]["status"] = "blocked_limit_down"
    assert p2(rp.metrics(a + b, cal))["照做"] == 30


def test_p2_conflict_goes_to_neither_group(cal):
    c = p2(rp.metrics(overlap(cal, "照做", "不照做"), cal))
    assert c["冲突"] == 30 and c["照做"] == 0 and c["不照做"] == 0


def test_p2_same_answer_on_both_sections_counts_once(cal):
    assert p2(rp.metrics(overlap(cal, "照做", "照做"), cal))["照做"] == 30


def test_p2_valid_record_beats_late_on_other_section(cal):
    c = p2(rp.metrics(overlap(cal, "照做", "不照做", late_a=True), cal))
    assert c["不照做"] == 30 and c["冲突"] == 0 and c["late"] == 0


def test_p2_all_late_is_late(cal):
    assert p2(rp.metrics(overlap(cal, "照做", "照做", late_a=True, late_b=True), cal))["late"] == 30


def _shown(events, section, val):
    for r in events:
        if r["kind"] == "freeze" and r["section"] == section:
            r["shown_to_user"] = val
    return events


def test_p1_splits_shown_and_not_shown(cal):
    r = rp.metrics(_shown(fake_events(cal, 30, section="brain"), "brain", True) + _shown(fake_events(cal, 30, start=60), "veto", False), cal)
    c = r["primary"]["1"]["P1_sell_excess"]
    assert c["shown"]["hs300"]["n"] == 30 and c["not_shown"]["hs300"]["n"] == 30 and c["pooled"]["hs300"]["n"] == 60


def test_old_veto_record_marked_shown_reads_as_not_shown(cal):
    """主链 seq 7 写的是 shown_to_user=true，不能改；report 按段纠正。"""
    r = rp.metrics(_shown(fake_events(cal, 30), "veto", True), cal)
    c = r["primary"]["1"]["P1_sell_excess"]
    assert c["shown"]["hs300"]["n"] == 0 and c["not_shown"]["hs300"]["n"] == 30


def test_ticker_in_shown_and_unshown_section_counts_as_shown(cal):
    r = rp.metrics(_shown(fake_events(cal, 30, same_day=True), "veto", False) + _shown(fake_events(cal, 30, same_day=True, section="brain"), "brain", True), cal)
    assert r["primary"]["1"]["P1_sell_excess"]["shown"]["hs300"]["n"] == 30


def test_report_says_it_is_a_rule_ledger(cal):
    assert any("规则表现账本" in x for x in rp.metrics([], cal)["notes"])


def test_pgr_not_computed(cal):
    r = rp.metrics([], cal)
    assert r["pgr_plr"]["status"] == "not_computed"


# ---------------------------------------------------------------------------- 回放
def test_replay_small(tmp_path, cal, deps, mkt):
    out = tmp_path / "o"
    led = out / "ledger/t052_W6_100000"
    led.mkdir(parents=True)
    pd.DataFrame({"date": pd.to_datetime([D0, cal.next_session(D0)]), "equity": [100000.0, 100000.0]}).to_parquet(led / "daily.parquet")
    pd.DataFrame({"date": pd.to_datetime([cal.next_session(D0)] * 2), "decided": pd.to_datetime([D0, D0]), "ticker": ["A0001.SZ", "A0002.SZ"],
                  "side": ["buy", "sell"], "name": ["甲", "乙"], "gross": [10000.0, 5000.0], "shares": [1000.0, 500.0],
                  "reason": ["调仓新进目标（第 1 名）", "跌出目标（不在前 2N 缓冲内）清仓"]}).to_parquet(led / "trades.parquet")
    (out / "brain").mkdir()
    (out / "brain/flags_ledger.jsonl").write_text(json.dumps({"as_of": D0, "ticker": "A0003.SZ", "action": "caution", "reason": "（1000 股）风险", "evidence_ids": []}, ensure_ascii=False) + "\n", encoding="utf-8")
    late = Clock(cst("2026-12-20T20:00:00"))
    res = rl.run(tmp_path / "chain", out=out, deps=deps, cal=cal, clock=late)
    assert res["n_items"] == 3 and res["n_items_fills"] == 2 and res["n_items_flags"] == 1
    assert res["all_backfilled"] and res["chain_verify"]["ok"] and res["user_action"] == {"未记录": 3}
    assert res["forward_check"]["n"] == 3 and res["forward_check"]["max_abs_diff"] < 1e-9
    assert "不证明任何增益" in res["caveat"]
    b = next(x for x in res["trace"] if x["item_id"].endswith(f"buy:{cal.next_session(D0)}"))
    assert b["h1"]["ret"] == approx(0.10) and b["user_action"] == "未记录" and "第 1 名" in b["rationale"]
    assert res["attribution"]["t052_fills/调仓新进"]["1"]["ex_hs300"] == {"n": 1, "n_days": 1, "note": rp.SUPPRESSED}
    raw = (tmp_path / "chain/chain.jsonl").read_text(encoding="utf-8")
    assert "1000 股" not in raw and "100000" not in raw
    n = len(Chain(tmp_path / "chain").read())
    rl.run(tmp_path / "chain", out=out, deps=deps, cal=cal, clock=late)      # 再跑不重复写
    assert len(Chain(tmp_path / "chain").read()) == n


# ---------------------------------------------------------------------------- 隔离
PKG = REPO / "quantmind/v2/decision_ledger"


def test_no_personal_store_no_llm_imports_static():
    bad = ("holdings.store", "harness", "llm", "requests", "httpx", "openai", "anthropic", "tushare", "socket", "urllib")
    for p in PKG.glob("*.py"):
        for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            names = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""] if isinstance(n, ast.ImportFrom) else []
            for x in names:
                assert not any(b in x for b in bad), f"{p.name}: {x}"
    txt = "".join(p.read_text(encoding="utf-8") for p in PKG.glob("*.py"))
    assert "HoldingsStore(" not in txt and "QM_V2_HOLDINGS_DB" not in txt


def test_import_does_not_pull_store_or_llm():
    code = ("import sys\nimport quantmind.v2.decision_ledger.__main__, quantmind.v2.decision_ledger.replay\n"
            "bad=[m for m in sys.modules if m.endswith('holdings.store') or 'harness.llm' in m or m=='tushare']\nprint(bad)\nsys.exit(1 if bad else 0)")
    r = subprocess.run([sys.executable, "-c", code], cwd=REPO, env={**os.environ, "PYTHONPATH": "."}, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_default_paper_diag_never_touches_store(monkeypatch, tmp_path):
    """纸面诊断的默认实现只走 value_account + diagnose_valuation；账本停在别的日期时不读行情。"""
    from quantmind.v2.decision_ledger import freeze as fz
    d = tmp_path / "ledger/formal_aum_1e5"
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({"end": "2026-11-04"}))
    with pytest.raises(LookupError, match="paper_a") as e:
        fz.default_paper_diag("2026-11-05", {"aum_1e5": {"boards": ["MAIN"]}}, tmp_path)
    assert "aum_" not in str(e.value)


def test_code_has_no_hardcoded_personal_paths():
    txt = "".join(p.read_text(encoding="utf-8") for p in PKG.glob("*.py") if p.name != "views.py")       # 那里是拒绝这个目录的检查
    assert ".local/share/quantmind" not in txt


# ---------------------------------------------------------------------------- 脚本
def _health_snippet() -> str:
    s = (REPO / "scripts/v2/v2_health.sh").read_text(encoding="utf-8")
    return s[s.index("# --- decision_ledger begin"):s.index("# --- decision_ledger end")]


def run_health(tmp_path, status=None):
    d = tmp_path / "v2"
    (d / "decision_ledger").mkdir(parents=True)
    if status:
        (d / "decision_ledger/status.json").write_text(json.dumps(status, ensure_ascii=False), encoding="utf-8")
    return subprocess.run(["bash", "-c", _health_snippet()], env={**os.environ, "D": str(d)}, capture_output=True, text=True)


def status(**kw):
    now = datetime.now(CST)
    return {"run_at": iso(now), "decision_date": "2026-11-06", "next_session": str((now + timedelta(days=2)).date()), "result_visible_at": "2026-11-09T09:25:00+08:00",
            "all_ok": False, "n_ok": 4, "n_sections": 5, "any_backfilled": False,
            "sections": {"veto": {"status": "ok"}, "brain": {"status": "missing", "reason": "大脑当天没有运行"}},
            "chain": {"n": 9, "head": "x", "verify_ok": True}} | kw


def test_health_no_record(tmp_path):
    assert "还没有运行记录" in run_health(tmp_path).stdout


def test_health_shows_partial_and_reason(tmp_path):
    o = run_health(tmp_path, status()).stdout
    assert "决策日 2026-11-06：冻结 4/5 段，全部实时" in o and "缺 brain：大脑当天没有运行" in o and "校验通过" in o and "过期" not in o


def test_health_flags_backfill_verify_failure_and_stale(tmp_path):
    o = run_health(tmp_path, status(any_backfilled=True, next_session="2026-11-01", chain={"n": 9, "head": "x", "verify_ok": False})).stdout
    assert "有补建" in o and "校验未通过" in o and "过期" in o


def test_health_zero_sections_does_not_say_live(tmp_path):
    o = run_health(tmp_path, status(n_ok=0)).stdout
    assert "冻结 0/5 段，还没有冻结成功的段" in o and "全部实时" not in o


@pytest.mark.parametrize(("salt", "want"), [({"exists": False}, "盐：没有"), ({"exists": True, "mode": "0600", "mode_ok": True, "length_ok": True}, "盐：存在，权限 0600，长度正确"),
                                           ({"exists": True, "mode": "0644", "mode_ok": False, "length_ok": True}, "权限过宽：这时不会写事件")])
def test_health_shows_salt_status(tmp_path, salt, want):
    st = status()
    st["views"] = {"n": 1, "salt": salt}
    assert want in run_health(tmp_path, st).stdout


def test_health_shows_drift(tmp_path):
    assert "drift" in run_health(tmp_path, status(drift=["premarket"])).stdout
    assert "drift" not in run_health(tmp_path / "x", status(drift=[])).stdout


def test_status_lists_drift(cli_env, cal, src, clock, capsys):
    src.plan_fn = lambda d: plan(d) | {"notes": ["晚到"]}
    freeze_day(cli_env, cal, src, D)
    from quantmind.v2.decision_ledger.__main__ import write_status
    assert write_status(cli_env.root, cli_env, cal, D, None)["drift"] == ["premarket"]


def test_status_writers_do_not_collide(cli_env, cal):
    """两个进程同时写 status.json：临时文件带 pid，不互相抢。"""
    code = ("import sys\nfrom pathlib import Path\nfrom quantmind.v2.decision_ledger.chain import Chain\nfrom quantmind.v2.decision_ledger.timing import Calendar\n"
            "from quantmind.v2.decision_ledger.__main__ import write_status\nimport pandas as pd\n"
            "cal=Calendar(str(d.date()) for d in pd.bdate_range('2026-10-01','2027-04-30'))\nc=Chain(Path(sys.argv[1]))\n"
            "for i in range(40): write_status(c.root,c,cal,'2026-11-05',None)\nprint('ok')")
    env = {**os.environ, "PYTHONPATH": "."}
    ps = [subprocess.Popen([sys.executable, "-c", code, str(cli_env.root)], cwd=REPO, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
    for q in ps:
        o, e = q.communicate(timeout=60)
        assert o.strip() == "ok", e[-300:]
    assert json.loads((cli_env.root / "status.json").read_text(encoding="utf-8"))["decision_date"] == D
    assert not list(cli_env.root.glob("*.tmp"))


def test_health_syntax():
    assert subprocess.run(["bash", "-n", str(REPO / "scripts/v2/v2_health.sh")]).returncode == 0


FAKE_UNIT = """#!/bin/bash
# 假 run_unit：吃掉选项，直接跑 -- 之后的命令
while [ "$1" != "--" ]; do shift; done; shift
"$@"
"""


def run_daily(tmp_path, py_body: str):
    fu = tmp_path / "fake_unit.sh"
    fu.write_text(FAKE_UNIT)
    fp = tmp_path / "fake_py.sh"
    fp.write_text("#!/bin/bash\n" + py_body)
    fp.chmod(0o755)
    env = {**os.environ, "QM_RUN_UNIT": str(fu), "QM_PY": str(fp), "QM_LOCK_DIR": str(tmp_path / "locks")}
    return subprocess.run(["bash", str(REPO / "scripts/v2/decision_ledger_daily.sh")], env=env, capture_output=True, text=True)


@pytest.mark.parametrize(("body", "rc"), [
    ("exit 0\n", 0),
    ('case "$*" in *freeze*) exit 3;; esac\nexit 0\n', 3),
    ('case "$*" in *verify*) exit 4;; esac\nexit 0\n', 4),
    ('case "$*" in *freeze*) exit 3;; *verify*) exit 4;; esac\nexit 0\n', 4),
    ('case "$*" in *score*) exit 1;; esac\nexit 0\n', 1),
    ('case "$*" in *freeze*) exit 137;; esac\nexit 0\n', 1),
])
def test_daily_exit_codes(tmp_path, body, rc):
    assert run_daily(tmp_path, body).returncode == rc


def test_daily_runs_in_order(tmp_path):
    log = tmp_path / "calls"
    run_daily(tmp_path, f'echo "$*" >> {log}\nexit 0\n')
    seq = [x.split()[-1] if "--auto" not in x else "freeze" for x in log.read_text().splitlines()]
    assert seq == ["freeze", "score", "verify"]


def test_daily_passes_ledger_dir_into_unit(tmp_path):
    """systemd 单元不继承环境：假 run_unit 清空环境再跑，账本目录仍要传到。真实运行时这里漏过一次，写到了正式路径。"""
    fu = tmp_path / "fake_unit.sh"
    fu.write_text('#!/bin/bash\nwhile [ "$1" != "--" ]; do shift; done; shift\nexec /usr/bin/env -i "$@"\n')
    seen = tmp_path / "seen"
    fp = tmp_path / "fake_py.sh"
    fp.write_text(f'#!/bin/bash\necho "$QM_DECISION_LEDGER_DIR" >> {seen}\nexit 0\n')
    fp.chmod(0o755)
    env = {**os.environ, "QM_RUN_UNIT": str(fu), "QM_PY": str(fp), "QM_LOCK_DIR": str(tmp_path / "locks"), "QM_DECISION_LEDGER_DIR": "/x/y"}
    assert subprocess.run(["bash", str(REPO / "scripts/v2/decision_ledger_daily.sh")], env=env, capture_output=True, text=True).returncode == 0
    assert seen.read_text().split() == ["/x/y"] * 3


def test_daily_score_lock_held_skips_scoring_but_still_freezes(tmp_path):
    """前一次卡在打分时，赶截止的这一次冻结不能被挡住。"""
    import fcntl
    (tmp_path / "locks").mkdir()
    log = tmp_path / "calls"
    with open(tmp_path / "locks/decision_ledger_score.lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        r = run_daily(tmp_path, f'echo "$*" >> {log}\nexit 0\n')
    assert r.returncode == 0 and "score skipped" in r.stdout
    calls = log.read_text()
    assert "freeze" in calls and "verify" in calls and " score" not in calls


def test_daily_freeze_lock_released_before_scoring(tmp_path):
    """打分期间另一个实例能拿到冻结锁。"""
    locks = tmp_path / "locks"
    probe = tmp_path / "probe"
    body = (f'case "$*" in *" score"*) flock -n {locks}/decision_ledger.lock true && echo free > {probe} || echo held > {probe};; esac\nexit 0\n')
    assert run_daily(tmp_path, body).returncode == 0
    assert probe.read_text().strip() == "free"


def test_daily_single_instance(tmp_path):
    (tmp_path / "locks").mkdir()
    lk = tmp_path / "locks/decision_ledger.lock"
    with open(lk, "a") as f:
        import fcntl
        fcntl.flock(f, fcntl.LOCK_EX)
        assert run_daily(tmp_path, "exit 0\n").returncode == 75


# ---------------------------------------------------------------------------- 事后改动 17：研究产物的来源根
D17 = "2026-11-11"                      # 生效日当天
OLD_BRAIN_MISSING = "没有 research/daily/{d}/brain_memo.json（大脑当天没有运行）"      # 改动之前的原因文字，逐字


def claude_root_of(src) -> Path:
    return src.out.with_name(src.out.name + "_claude")


def to_claude(src, d, *, status=True, body=None) -> Path:
    """把 d 的大脑备忘放到 Claude 根（生产上 Haiku 大脑的写法），主根里不留。返回 Claude 根里的备忘路径。"""
    src.memo_path(d).unlink(missing_ok=True)
    day = claude_root_of(src) / "research/daily" / d
    day.mkdir(parents=True, exist_ok=True)
    (day / "brain_memo.json").write_text(json.dumps(memo(d) if body is None else body, ensure_ascii=False), encoding="utf-8")
    if status:
        (day / "brain_status.json").write_text(json.dumps(
            {"as_of": d, "state": "ok", "provider": "claude", "model": "claude-haiku-5-5", "effort": "high", "series": "T-056-H",
             "ledger": "/x/llm_external_agent_eval/ledger/prod.jsonl", "usage_a0": {"cost_usd": 0.017857}, "day_spent_usd": 0.348054,
             "daily_cap_usd": 0.5}), encoding="utf-8")
    return day / "brain_memo.json"


def live17(clock):
    clock.t = cst(f"{D17}T20:00:00")


def brain_rows(chain, d):
    return [r for r in chain.read() if r["kind"] == "freeze" and r["section"] == "brain" and r["decision_date"] == d]


def sha_of(p: Path) -> str:
    import hashlib
    return hashlib.sha256(p.read_bytes()).hexdigest()


def test_brain_memo_under_claude_root_is_frozen(chain, cal, src, clock):
    """回归：11-09 起大脑的产物在 line_a_v2_claude 下，冻结只找 line_a_v2，brain 段成了 missing。"""
    build_out(src.out, D17)
    p = to_claude(src, D17)
    live17(clock)
    assert freeze_day(chain, cal, src, D17)["brain"] == "ok"
    r = sec(chain, "brain", D17)
    assert r["source"]["root"] == claude_root_of(src).name == "data_claude"
    assert r["source"]["path"] == f"research/daily/{D17}/brain_memo.json"
    assert r["source"]["sha256"] == sha_of(p)
    assert r["shown_to_user"] is False and r["backfilled"] is False
    assert r["context"]["brain_source"] == {"root": "data_claude", "provider": "claude", "model": "claude-haiku-5-5", "effort": "high",
                                            "series": "T-056-H"}
    assert [i["action"] for i in r["items"]] == ["avoid_new_buy", "caution"]
    dumped = json.dumps(r, ensure_ascii=False)
    assert "0.017857" not in dumped and "cost_usd" not in dumped and "llm_external" not in dumped      # 状态文件只取四个字段
    assert chain.verify(cal)["ok"]


def test_brain_claude_root_without_status_file(chain, cal, src, clock):
    build_out(src.out, D17)
    to_claude(src, D17, status=False)
    live17(clock)
    assert freeze_day(chain, cal, src, D17)["brain"] == "ok"
    assert sec(chain, "brain", D17)["context"]["brain_source"] == {"root": "data_claude", "provider": None, "model": None, "effort": None,
                                                                   "series": None}


def test_brain_both_roots_primary_wins_and_is_unchanged(chain, cal, src, clock):
    """两个根都有可用备忘：取 line_a_v2，记录格式与改动之前相同；重复算不变。"""
    build_out(src.out, D17)
    keep = src.memo_path(D17).read_text(encoding="utf-8")
    to_claude(src, D17, body=memo(D17) | {"flags": [{"ticker": "600000.SH", "action": "caution", "reason": "另一份", "evidence_ids": []}]})
    src.memo_path(D17).write_text(keep, encoding="utf-8")
    live17(clock)
    picks = {src.memo_pick(D17).path for _ in range(5)}
    assert picks == {src.memo_path(D17)}
    assert freeze_day(chain, cal, src, D17)["brain"] == "ok"
    r = sec(chain, "brain", D17)
    assert "root" not in r["source"] and "brain_source" not in r["context"] and r["shown_to_user"] is True
    assert set(r["source"]) == {"kind", "path", "sha256", "mtime"}
    assert [i["ticker"] for i in r["items"]] == ["301489.SZ", "300475.SZ"]


def test_brain_empty_primary_memo_falls_through_to_claude(chain, cal, src, clock):
    """DeepSeek 大脑没得出备忘时写 {}；这时取 Claude 根里可用的那份。"""
    build_out(src.out, D17)
    to_claude(src, D17)
    src.memo_path(D17).write_text("{}", encoding="utf-8")
    live17(clock)
    assert freeze_day(chain, cal, src, D17)["brain"] == "ok"
    assert sec(chain, "brain", D17)["source"]["root"] == "data_claude"


def test_brain_neither_usable_reports_first_existing(chain, cal, src, clock):
    build_out(src.out, D17)
    to_claude(src, D17, body=memo("2026-11-10"))
    live17(clock)
    assert freeze_day(chain, cal, src, D17)["brain"] == "missing"
    assert "as_of 是 2026-11-10" in brain_rows(chain, D17)[0]["reason"] and "data_claude" in brain_rows(chain, D17)[0]["reason"]
    src.memo_path(D17).write_text("{}", encoding="utf-8")                  # 主根也有一份不可用的：报主根那份，写法同改动之前
    clock.t += timedelta(minutes=1)
    freeze_day(chain, cal, src, D17)
    assert brain_rows(chain, D17)[-1]["reason"] == f"brain_memo 的 as_of 是 None，不是 {D17}"


def test_brain_missing_in_both_roots_keeps_old_reason(chain, cal, src, clock):
    build_out(src.out, D17)
    src.memo_path(D17).unlink()
    live17(clock)
    assert freeze_day(chain, cal, src, D17)["brain"] == "missing"
    assert brain_rows(chain, D17)[0]["reason"] == OLD_BRAIN_MISSING.format(d=D17)


def test_brain_before_effective_date_ignores_claude_root(chain, cal, src, clock):
    """生效日之前的决策日只看 line_a_v2：Claude 根里有备忘也不读，原因文字逐字不变。"""
    for d in (D, "2026-11-09", "2026-11-10"):
        build_out(src.out, d)
        to_claude(src, d)
        assert src.memo_pick(d).path is None
    live(clock)
    assert freeze_day(chain, cal, src, D)["brain"] == "missing"
    assert brain_rows(chain, D)[0]["reason"] == OLD_BRAIN_MISSING.format(d=D)


def test_auto_does_not_backfill_days_before_effective_date(chain, cal, src, clock):
    """生产上的顺序：11-09 已按旧原因记 missing；改动合入后的补缺口不给 11-09、11-10 追加任何 brain 记录。"""
    for d in ("2026-11-09", "2026-11-10", D17):
        build_out(src.out, d)
        to_claude(src, d)
    clock.t = cst("2026-11-10T08:20:00")
    freeze_auto(chain, cal, src)
    clock.t = cst("2026-11-11T08:20:00")
    freeze_auto(chain, cal, src)
    before = [(r["seq"], r["hash"]) for r in chain.read()]
    assert [r["reason"] for r in brain_rows(chain, "2026-11-09")] == [OLD_BRAIN_MISSING.format(d="2026-11-09")]
    assert [r["status"] for r in brain_rows(chain, "2026-11-10")] == ["missing"]
    clock.t = cst("2026-11-12T08:20:00")
    latest, res = freeze_auto(chain, cal, src)
    rows = chain.read()
    assert latest == D17 and res[D17]["brain"] == "ok" and res["2026-11-09"]["brain"] == "missing" and res["2026-11-10"]["brain"] == "missing"
    assert [(r["seq"], r["hash"]) for r in rows[:len(before)]] == before                      # 旧记录原样
    new = rows[len(before):]
    assert {r["decision_date"] for r in new} == {D17} and not [r for r in new if r["kind"] == "drift"]
    assert len(brain_rows(chain, "2026-11-09")) == 1 and len(brain_rows(chain, "2026-11-10")) == 1
    assert sec(chain, "brain", D17)["source"]["root"] == "data_claude"
    assert chain.verify(cal)["ok"]


def test_drift_follows_recorded_root(chain, cal, src, clock):
    """Claude 根里的备忘在冻结后被重写：drift 按记录里的 root 找文件；主根里后来多出一份不算 drift，也不改选择。"""
    build_out(src.out, D17)
    p = to_claude(src, D17)
    live17(clock)
    freeze_day(chain, cal, src, D17)
    build_out(src.out, D17)                                                # 主根后来也有了一份（补跑）
    clock.t += timedelta(minutes=5)
    assert freeze_day(chain, cal, src, D17)["brain"] == "already"
    assert not [r for r in chain.read() if r["kind"] == "drift" and r["section"] == "brain"]
    p.write_text(json.dumps(memo(D17) | {"summary": "改过"}, ensure_ascii=False), encoding="utf-8")
    clock.t += timedelta(minutes=5)
    freeze_day(chain, cal, src, D17)
    freeze_day(chain, cal, src, D17)
    dr = [r for r in chain.read() if r["kind"] == "drift" and r["section"] == "brain"]
    assert len(dr) == 1 and dr[0]["new_sha256"] == sha_of(p)
    assert chain.verify(cal)["ok"]


def test_drift_unknown_root_is_skipped(chain, cal, src, clock):
    from quantmind.v2.decision_ledger.freeze import _check_drift
    n = len(chain.read())
    _check_drift(chain, D17, "brain", {"source": {"kind": "file", "root": "somewhere_else", "path": "x", "sha256": "0" * 64}}, set(), src)
    assert len(chain.read()) == n


def test_research_root_rule_is_deterministic_and_ignores_env_and_mtime(tmp_path, monkeypatch):
    from quantmind.v2 import research_root as rr
    a, b = tmp_path / "line_a_v2", tmp_path / "line_a_v2_claude"
    assert rr.claude_root(a) == b and rr.CLAUDE_FROM == "2026-11-11"
    for root in (a, b):
        (root / "research/daily" / D17).mkdir(parents=True)
        (root / "research/daily" / D17 / "brain_memo.json").write_text(json.dumps({"as_of": D17}), encoding="utf-8")
    os.utime(a / "research/daily" / D17 / "brain_memo.json", (1, 1))        # 主根那份更旧也照取主根
    monkeypatch.setenv("QM_MOBILE_EXPORT_RESEARCH_ROOTS", str(b))
    pk = rr.pick(D17, "brain_memo.json", a, usable=rr.memo_usable)
    assert pk.path == a / "research/daily" / D17 / "brain_memo.json" and pk.is_primary and pk.usable
    (a / "research/daily" / D17 / "brain_memo.json").unlink()
    pk = rr.pick(D17, "brain_memo.json", a, usable=rr.memo_usable)
    assert pk.root == b and not pk.is_primary and pk.usable
    assert rr.pick("2026-11-10", "brain_memo.json", a, usable=rr.memo_usable).path is None
    assert rr.roots_for("2026-11-10", a) == [a] and rr.roots_for(D17, a) == [a, b] and rr.roots_for("2026-12-01", a) == [a, b]
    assert rr.roots_for(D17, a, allow_claude=False) == [a]
    assert rr.pick(D17, "brain_memo.json", a, usable=rr.memo_usable, allow_claude=False).path is None      # 主根那份已删，Claude 根不看
    with pytest.raises(ValueError):
        rr.pick("20261111", "brain_memo.json", a)
    with pytest.raises(ValueError):
        rr.pick(D17, "../x", a)
    src_txt = (REPO / "quantmind/v2/research_root.py").read_text(encoding="utf-8")
    assert "environ" not in src_txt and "getenv" not in src_txt and "st_mtime" not in src_txt and "research_claude.json" not in src_txt


# ============================================================================ APP-B4 与 D1-V 合并之后：批量写入接到键索引上；D1 事后改动 18 在索引那几条路上
B4_SEPS = [" ", " ", "\u0085"]


def test_batch_append_writes_one_offset_per_record_and_counts_keys(chain, cal, monkeypatch):
    from quantmind.v2.decision_ledger.chain import canonical
    _three(chain)
    n = _count(monkeypatch, "_rebuild_index")
    nokey = {k: v for k, v in ev().items() if k != "key"}
    recs = chain.append_many([ev("p"), nokey, ev("q"), ev("r" * 300)])
    assert [r["seq"] for r in recs] == [4, 5, 6, 7] and len({r["recorded_at"] for r in recs}) == 1
    raw = chain.path.read_bytes()
    offs = []
    for r in recs:
        if r.get("key") is None:
            continue
        seq, off = chain._key_path(r["key"]).read_text().split()
        offs.append(int(off))
        assert int(seq) == r["seq"] and raw[int(off):].split(b"\n", 1)[0] == canonical(r).encode("utf-8")      # 偏移指向它自己那一行的开头
        assert chain._key_status(r["key"]) is True
    assert len(set(offs)) == 3 and offs == sorted(offs)
    assert json.loads(chain.index_meta.read_text()) == {"seq": 7, "hash": recs[-1]["hash"], "n_keys": 6}       # 原有 3 个键，加这一批带键的 3 条；没有键的那条不加
    for k in ("p", "q", "r" * 300, "a"):
        with pytest.raises(DuplicateKeyError):
            chain.append(ev(k))
    with pytest.raises(DuplicateKeyError):
        chain.append_many([ev("new1"), ev("q")])                     # 批里有一个旧键：整批不写
    with pytest.raises(DuplicateKeyError):
        chain.append_many([ev("new1"), ev("new1")])
    assert chain._key_status("new1") is False and len(chain.read()) == 7
    chain.append(ev("s"))
    assert len(n) == 0                                               # 偏移算对了：没有一次因为“键文件和链对不上”去重建
    assert chain.verify(cal)["ok"] and chain.verify(cal)["n"] == 8 and json.loads(chain.index_meta.read_text())["n_keys"] == 7
    assert json.loads(chain.head_path.read_text())["seq"] == 8


def test_tail_skips_trailing_blank_lines_and_handles_long_and_torn_last_lines(chain):
    _three(chain)
    writable(chain)
    raw = chain.path.read_bytes()
    for extra in (b"\n\n", b"  \n", b"\n \t\n\n", b""):
        chain.path.write_bytes(raw + extra)
        assert chain._tail()["seq"] == 3 and chain._tail()["key"] == "c"
    chain.path.write_bytes(raw[:-1])                                 # 最后一行没有换行符
    assert chain._tail()["key"] == "c"
    for empty in (b"", b"\n\n", b"  \n"):
        chain.path.write_bytes(empty)
        assert chain._tail() is None
    chain.path.write_bytes(raw + b'{"kind":"dr')                     # 最后是半行：照旧抛错，不猜
    with pytest.raises(json.JSONDecodeError):
        chain._tail()
    chain.path.write_bytes(raw)
    rec = chain.append(ev("big") | {"note": "x" * 300000})          # 跨好几个 64 KB 的块
    assert chain._tail() == rec and chain.append(ev("after"))["prev_hash"] == rec["hash"]


def test_bl6_index_paths_only_split_on_newline(chain, cal, monkeypatch):
    """D1 事后改动 18 在 D1-V 引入的三条路上：取链尾、重建索引、回链核对，都只在换行符处断行。"""
    chain.append(ev("a") | {"note": f"变了{B4_SEPS[0]}再变{B4_SEPS[1]}又变{B4_SEPS[2]}完"})
    chain.append(ev("b"))
    last = chain.append(ev("c") | {"note": f"末行也带{B4_SEPS[0]}"})
    raw = chain.path.read_bytes()
    assert not any(c.encode("utf-8") in raw for c in B4_SEPS) and raw.count(b"\n") == 3
    assert chain._tail() == last
    shutil.rmtree(chain.index_dir)
    chain.index_meta.unlink()
    n = _count(monkeypatch, "_rebuild_index")
    for k in "abc":
        with pytest.raises(DuplicateKeyError):
            chain.append(ev(k))
    assert len(n) == 1 and all(chain._key_status(k) is True for k in "abc") and chain._key_status("zz") is False
    chain.append(ev("d"))
    v = chain.verify(cal)
    assert v["ok"] and v["n"] == 4 and len(n) == 1
    # 假如链上有旧写法写下的行（原样带这三个字符；现在的链上没有）：行的边界照样认得准，偏移按字节算，不被带偏
    rows = chain.read()
    writable(chain)
    chain.path.write_text("".join(json.dumps(r, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n" for r in rows), encoding="utf-8")
    assert all(c in chain.path.read_text(encoding="utf-8") for c in B4_SEPS)
    shutil.rmtree(chain.index_dir)
    assert chain._tail()["key"] == "d"
    with pytest.raises(DuplicateKeyError):
        chain.append(ev("b"))
    assert len(n) == 2 and all(chain._key_status(k) is True for k in "abcd")
    assert chain.append(ev("e"))["seq"] == 5 and len(chain.read()) == 5


def test_parse_top_does_not_depend_on_key_order(chain, cal):
    """Judge B3 3.3 节第 3 条：很长的冻结行，顶层多一个排在 key 和 kind 之间的数组字段。skeleton 靠键的排序，会把 key 一起挖掉；
    重建索引和回链核对用 parse_top，不受影响：重复的冻结键照样被拒。"""
    from quantmind.v2.decision_ledger.chain import BIG_LINE, canonical, parse_top, skeleton
    d = "2026-11-06"
    fz = {"kind": "freeze", "key": f"freeze:{d}:veto", "decision_date": d, "section": "veto", "status": "ok", "next_session": "2026-11-09",
          "result_visible_at": iso(cal.result_visible_at(d)), "context": {}, "source": {"kind": "file"}, "shown_to_user": True, "computed_at_freeze": False,
          "keys": ["a", "b"], "items": [{"item_id": f"{d}:veto:{i:06d}.SH:r1", "pad": "x" * 200, "seq": i} for i in range(2000)]}
    rec = chain.append(fz)
    line = chain.path.read_bytes().rstrip(b"\n")
    assert len(line) > BIG_LINE and line == canonical(rec).encode("utf-8")
    t = parse_top(line)
    assert (t["key"], t["seq"], t["hash"], t["keys"]) == (rec["key"], 1, rec["hash"], ["a", "b"]) and t["items"] == [None] * 2000 and t["context"] is None
    assert set(t) == set(rec)
    sk = skeleton(line)
    assert sk is None or sk.get("key") != rec["key"]                 # skeleton 在这种形状上认不出 key：所以取键不能用它
    with pytest.raises(DuplicateKeyError):
        chain.append(fz)                                             # 索引在：回链核对
    shutil.rmtree(chain.index_dir)
    with pytest.raises(DuplicateKeyError):
        chain.append(fz)                                             # 索引不在：重建之后照样拒
    assert chain.append(ev("after"))["seq"] == 2 and chain.verify(cal)["ok"]
    assert parse_top(b'{"a":{"b":1}}') == {"a": {"b": 1}}             # 顶层认不出来：退回整行解析
    assert parse_top(b'{"seq":1,"prev_hash":"0","x":{"seq":2,"prev_hash":"1","y":{"z":1}},"l":[{"k":1},2]}') == {
        "seq": 1, "prev_hash": "0", "x": {"seq": 2, "prev_hash": "1", "y": None}, "l": [None, 2]}


def test_rebuild_counts_blank_lines_into_offsets(chain, cal, monkeypatch):
    """链文件中间夹了空行（手工动过的文件；读链时空行本来就跳过）：重建索引时偏移照样按字节算，空行后面的键指得准。"""
    _three(chain)
    writable(chain)
    a, b, c = chain.path.read_bytes().splitlines(keepends=True)
    chain.path.write_bytes(a + b"\n  \n" + b + b"\n" + c)
    shutil.rmtree(chain.index_dir)
    n = _count(monkeypatch, "_rebuild_index")
    for k in "abc":
        with pytest.raises(DuplicateKeyError):
            chain.append(ev(k))
    assert len(n) == 1 and all(chain._key_status(k) is True for k in "abc")     # 偏移错了的话，回链核对对不上，每个键都会再重建一次
    assert chain.append(ev("d"))["seq"] == 4 and chain.verify(cal)["ok"]


# ============================================================================ APP-B7：隐私闸加固（D1 事后改动 21）
from quantmind.v2.decision_ledger import privacy as pv  # noqa: E402

# 加固之后必须拦下的写法：总检查（find_violation）、脱敏（scrub）、用户文字（assert_user_text）三处都拦
B7_MUST_BLOCK = [
    "市值853492", "仓位 853492 了", "账户里 1234567", "-853492 的浮亏",                   # 裸大数字
    "€5000", "5000€", "£ 12,000", "₹50000", "₩300", "¢99",                              # 货币符号
    "EUR 5000", "5000EUR", "JPY1,000,000", "gbp 300", "AUD3.5",                        # 货币代码
    "3000港币", "三千港幣", "港元 500", "5000 日元", "两千欧元", "10英镑", "美金300",      # 中文货币词
    "30萬", "三十萬", "2億", "5 億元",                                                  # 繁体量级
    "5 thousand", "1.2 million", "3billion", "2 trillion", "4.5mn", "7 bn",           # 英文量级
    "1.2e5", "3e6", "8E+7", "5e10", "0.5e5",                                                 # 科学计数法
    "853.492.000", "1.234.567",                                                       # 点号千分位
    "８５３４９２", "市值８５３４９２", "５万",                                            # 全角
    "85\u200b3492万", "8\u200d5万", "85\u00ad3492万", "8\u20625万", "8\u03015万", "85\u180e3492万", "8\ufeff5万", "EUR\u200b5000", "5\u2062000\u2062000", "€\u00ad5000",   # 不可见、组合记号
]
# 不能误伤：代码、日期、时刻、哈希、编号、百分比、小数、正常的中文名称和外文名称
B7_MUST_PASS = [
    "600000.SH", "000001.SZ", "688981.SH 中芯国际", "430047.BJ", "600519", "300750 宁德时代", "00700", "00700.HK",
    "2026-11-06", "20261106", "20261107T043104", "20261107043104", "2026年11月6日", "11-06 09:25",
    "8e27022", "52c768914647148c0f8e637b096cd3c931c3fc42561f27e42aa50e7cf51b8cad", "56edc5aa63a18134390520ea438f65f630d80ca6aed49d61cb7d2252a5d8701b",
    "2026-11-06:paper_orders:600000.SH:buy", "formal:2026-11-06", "pillars-v4-2026-10-25", "pv:0123456789abcdef:0123456789abcdef",
    "/home/x/12345678/y", "12345%", "涨幅 12345%", "0.1454340362612", "IC 0.145434036", "研究池 5879 只", "第 3 名", "持有 12 天",
    "中芯国际", "宁德时代", "*ST 某某", "贵州茅台", "Ｃａｆé", "Cafe\u0301", "Ａ股", "R3b_tp_ladder", "R1_atr_stop", "v2.1.3",
    "跌破 20 日线就认错", "1e3", "EURO STOXX", "CADENCE", "aed", "USD 计价",
]


@pytest.mark.parametrize("text", B7_MUST_BLOCK)
def test_b7_gate_blocks_the_new_forms_everywhere(text):
    assert pv.find_violation({"note": text}) is not None, text
    assert pv.MASK in pv.scrub(text) or pv.scrub(text) == pv.MASK, text
    assert pv.find_violation({"note": pv.scrub(text)}) is None, text                     # 脱敏之后过得了总检查
    with pytest.raises(PrivacyError):
        assert_user_text(text)


@pytest.mark.parametrize("text", B7_MUST_PASS)
def test_b7_gate_does_not_touch_codes_dates_hashes_ids_or_names(text):
    assert pv.find_violation({"x": text}) is None, text
    assert pv.scrub(text) == text, text


def test_b7_normalize_drops_cf_and_mn_but_keeps_chinese_and_composed_letters():
    assert pv.normalize("8\u0301\u00ad\u2062\u180e5万") == "85万"
    assert pv.normalize("中芯国际") == "中芯国际" and pv.normalize("贵州茅台") == "贵州茅台"
    assert pv.normalize("Cafe\u0301") == "Café"                                         # 先合成，再去组合记号：é 不会被拆掉
    assert pv.normalize("ＡＢＣ１２３") == "ABC123"
    import unicodedata
    names = ["中芯国际", "宁德时代", "浦发银行", "*ST 某某", "国金证券", "Ａ股", "華潤", "長江電力"]
    for n in names:
        assert not [c for c in n if unicodedata.category(c) == "Mn"] and pv.normalize(n) == unicodedata.normalize("NFKC", n)


def test_b7_stored_text_is_not_rewritten_by_the_normalisation():
    """归一化只用来检查：没有命中的文字原样存下来，中文全角标点不被 NFKC 改掉。"""
    t = "目标第 3 名，下一开盘买入；理由：ＥＮＳ 靠前（研究期）"
    assert pv.scrub(t) == t and pv.find_violation({"r": t}) is None


def test_b7_user_text_is_stricter_for_currency_words():
    for t in ("用港币算", "EUR 计价", "按 € 算", "几个 bn", "ＥＵＲ 计价", "买在 1\u200b234"):           # 后两个只有归一化之后才认得出
        with pytest.raises(PrivacyError):
            assert_user_text(t)
        assert pv.find_violation({"x": t}) is None                                       # 总检查只在挨着数字时才拦


# ============================================================================ APP-B8：隐私闸的豁免、吃整个数、补写法（D1 事后改动 22）
B8_MUST_PASS = [
    "深成指 12345.67 点", "共 12345 条", "共 12345 条记录", "步骤①②③④⑤", "①②③④⑤⑥⑦⑧⑨⑩", "⑴⑵⑶⑷⑸", "⒈⒉⒊⒋⒌", "❶❷❸❹❺",
    "上证指数 3350.12 点", "深成指 12345 点", "上涨 12345 点", "降息 25 bp", "累计 12345 bps", "研究池 12345 只", "全市场 54321 家",
    "成交 12345 笔", "12345 个交易日", "持有 12345 天", "12345 人", "股东户数 23456 户", "放大 12345 倍", "共 98765 次", "第 12345 期",
    "5mm", "MA20", "MMM", "x²", "m³",
]
B8_MUST_BLOCK = [
    "85349", "₹85349", "市值85349", "仓位 85349", "3e4", "1.5e4", "2E4",                        # K18、K19
    "€12345 点", "12345元", "12345万", "12345股", "12345 份", "12345 bpsx", "12345张",           # 豁免只给计数和单位词
    "765円", "765 yen", "765 dollars", "5000 dollar", "300 bucks", "765 euros", "3 lakh", "2 crores", "7.65 millions", "2 billions",
    "7.6MM", "1'234'567", "1_234_567", "5'000",
    "853\u3164492", "853\u115f492", "853\u2800492", "853\uffa0492",
]                                                                                    # 键帽、U+20DD 两条挪到用户文字一层（事后改动 23.4，见 B9）


@pytest.mark.parametrize("text", B8_MUST_PASS)
def test_b8_counts_units_and_circled_numbers_are_not_money(text):
    assert pv.find_violation({"x": text}) is None, text
    assert pv.scrub(text) == text, text


@pytest.mark.parametrize("text", B8_MUST_BLOCK + B7_MUST_BLOCK)
def test_b8_scrub_leaves_no_digit_behind(text):
    """Judge B7 的 G1：遮完之后，归一化的文字里一个数字都不剩，而且过得了总检查。"""
    import re as _re
    assert pv.find_violation({"x": text}) is not None, text
    out = pv.scrub(text)
    assert pv.MASK in out and not _re.search(r"\d", pv.normalize(out)), (text, out)
    assert pv.find_violation({"x": out}) is None, (text, out)


@pytest.mark.parametrize("text", ["€5000", "5000€", "₹85349", "成本 €4321", "港币 4321", "5000 ₽", "¢99"])
def test_b8_g1_judge_examples(text):
    import re as _re
    out = pv.scrub(text)
    assert not _re.search(r"\d", out), (text, out)


def test_b8_user_text_refuses_the_new_words_anywhere():
    for t in ("按円算", "用 yen", "dollars 计价", "几个 lakh", "crore 级", "MM 级别", "765 yen", "3 lakh", "765\u3164" + "4321"):
        with pytest.raises(PrivacyError):
            assert_user_text(t)
    for t in ("均线 MA20", "5mm 的螺丝", "深成指 12345 点"):                                    # MM 区分大小写；最后一个仍被用户层“四位以上的数”拦
        if t.endswith("点"):
            with pytest.raises(PrivacyError):
                assert_user_text(t)
        else:
            assert_user_text(t)


def test_b8_scrub_returns_untouched_text_when_nothing_hits():
    t = "深成指 12345.67 点，共 12345 条；步骤①②③；理由：ＥＮＳ 靠前（研究期）\u200b"
    assert pv.scrub(t) == t


def test_b8_normalize_drops_me_and_fillers_but_keeps_names():
    import unicodedata
    assert pv.normalize("8\u20e35\u20dd3\u31644\u28009\u115f2", user=True) == "853492"      # 用户文字一层：键帽当数字
    assert pv.normalize("8\u20e35\u20dd3\u31644\u28009\u115f2") == "  3492"                 # 页面一层：键帽是列表编号（事后改动 23.4）
    assert pv.normalize("①②③").strip() == "" and pv.normalize("x²") == "x2"
    for n in ("中芯国际", "宁德时代", "Ａ股", "長江電力", "한국전력"):
        assert pv.normalize(n) == unicodedata.normalize("NFKC", n)



# ---------------------------------------------------------------------------- B8：每个货币符号、货币代码的小额样例（客户端 C8 的 Judge；事后改动 22.7）
_SYMS = list(pv._SYM) + ["$", "¥", "￥", "＄"]
_CODES_ALL = pv._CODES.split("|") + ["RMB", "CNY", "USD", "HKD"]
_CNCUR_ALL = pv._CNCUR.split("|")
B8_SMALL = ([f"{s}20" for s in _SYMS] + [f"20{s}" for s in _SYMS] + [f"{s} 3.5" for s in _SYMS]
            + [f"{c} 30" for c in _CODES_ALL] + [f"30 {c}" for c in _CODES_ALL] + [f"{c.lower()}30" for c in _CODES_ALL]
            + [f"30{w}" for w in _CNCUR_ALL] + [f"{w} 30" for w in _CNCUR_ALL])
B8_C8_BLOCK = ["Rs. 5000", "Rs 500", "Rs.20", "5000 rupees", "500 rupee", "5 grand", "半億", "半萬", "5x10^5", "5×10^5", "5*10**5", "3 x 10^4",
               "500 dollars", "20 dollar"]
B8_C8_PASS = ["RSI 70", "Grand Canyon", "grand total", "5x10^3", "10^5 次", "MA5×10", "Rsquared", "大半年", "x10"]


def test_b8_every_symbol_and_code_has_a_small_sample():
    assert len(_SYMS) == 25 and len(_CODES_ALL) == 31 and len(_CNCUR_ALL) == 36


@pytest.mark.parametrize("text", B8_SMALL + B8_C8_BLOCK)
def test_b8_small_amounts_are_blocked_without_the_big_number_rule(text, monkeypatch):
    """小额样例：关掉“裸大数字”这一条之后仍然要拦，所以漏掉哪个符号或代码，这里看得出来。"""
    import re as _re
    monkeypatch.setattr(pv, "big_numbers", lambda t: [])
    assert pv.find_violation({"x": text}) is not None, text
    out = pv.scrub(text)
    assert pv.MASK in out and not _re.search(r"\d", pv.normalize(out)), (text, out)
    with pytest.raises(PrivacyError):
        assert_user_text(text)


@pytest.mark.parametrize("text", B8_C8_PASS)
def test_b8_c8_counterexamples_pass_the_gate(text):
    assert pv.find_violation({"x": text}) is None, text
    assert pv.scrub(text) == text


@pytest.mark.parametrize("ver", ["3127911", "4017872", "1234567", "0000000", "9876543210ab"])
def test_b8_all_digit_git_short_hash_in_code_version_does_not_block_the_freeze_event(ver):
    """事后改动 22.8：integration 的 HEAD 3127911 全是数字。标识符键的十六进制值不做金额检查；同样的值放在别的键下照旧拦。
    事后改动 23.1：64 位哈希至少要有一个字母，所以这里的哈希换成带字母的；code_version 只认 7 到 12 位。"""
    ev = {"kind": "freeze", "code_version": ver, "hash": "1" * 63 + "a", "prev_hash": "2" * 63 + "b",
          "items": [{"rationale_sha256": "3" * 63 + "c"}]}
    assert pv.find_violation(ev) is None
    assert pv.scrub_tree(ev) == ev
    if ver.isdigit() and int(ver) >= 10000 and not ver.startswith("0"):
        assert pv.find_violation({"note": ver}) is not None and pv.find_violation({"rationale": ver}) is not None
    assert pv.find_violation({"code_version": "3127911万"}) is not None                    # 不是十六进制串：照常检查
    assert pv.find_violation({"code_version": "€5000"}) is not None


# ============================================================================ APP-B9：标识符豁免按位置和形状、单位词豁免收紧、圈号键帽分层（D1 事后改动 23）
_REF16 = "1234567890123456"


@pytest.mark.parametrize("tree", [
    {"kind": "seen", "ref": _REF16}, {"kind": "action", "view_ref": {"ref": _REF16}}, {"data": {"view_ref": {"ref": _REF16}}},
    {"data": {"cards": [{"view_ref": {"ref": _REF16}}, {"view_ref": {"ref": "0" * 16}}]}}, {"data": {"on_lists": [{"view_ref": {"ref": _REF16}}]}},
    [{"ref": _REF16}, {"data": {"view_ref": {"ref": _REF16}}}],
    {"batch": {"id": "1" * 32}, "batch_id": "2" * 32}, {"data": {"days": [{"items": [{"hash": "1234567890"}]}]}},
    {"data": {"freeze_hash": "1" * 63 + "f", "head": "2" * 63 + "e"}, "source": {"sha256": "3" * 63 + "d"}, "digest": "4" * 63 + "a",
     "old_sha256": "5" * 63 + "b", "new_sha256": "6" * 63 + "c"},
])
def test_b9_all_digit_identifiers_at_known_positions_pass(tree):
    """H1：冻结哈希的前 16 位（ref）全是数字时，用户链和导出照样能写；其他扫出来的位置也一样。"""
    assert pv.find_violation(tree) is None
    assert pv.scrub_tree(tree) == (list(tree) if isinstance(tree, list) else tree)


@pytest.mark.parametrize("tree", [
    {"data": {"x": {"hash": "7654321"}}}, {"hash": "7654321"}, {"content_key": "1234567"}, {"git_head": "1234567"}, {"head": "1234567"},
    {"hash": "1" * 64}, {"data": {"freeze_hash": "1" * 64}}, {"ref": "1" * 17}, {"ref": "1" * 15}, {"code_version": "1" * 13},
    {"items": [{"hash": "1234567890"}]}, {"data": {"days": [{"items": [{"hash": "12345678901"}]}]}}, {"batch_id": "1" * 31},
    {"data": {"note": {"ref": _REF16}}}, {"data": {"items": [{"code_version": "1234567"}]}}, {"x": [{"view_ref": {"ref": _REF16}}]},
    {"items": [{"rationale_sha256": "1" * 64}]}, {"items": [{"sha256": "1" * 63 + "a"}], "x": {"rationale_sha256": "1234567"}},
])
def test_b9_same_name_keys_elsewhere_or_wrong_shape_are_checked(tree):
    """收紧：只在已知位置、形状对时豁免；同名键放在别处、长度不对、64 位全是数字，都照常检查。"""
    import json as _json
    assert pv.find_violation(tree) is not None, tree
    out = pv.scrub_tree(tree)
    assert pv.find_violation(out) is None and pv.MASK in _json.dumps(out, ensure_ascii=False), out


def test_b9_random_short_hashes_at_known_positions_never_refuse():
    """随机十六进制串（含全是数字的）放在已知位置：一个都不拒。草稿里跑过 40 万条，这里跑 2 万条。"""
    import random
    rnd = random.Random(20261115)
    h = lambda n: "".join(rnd.choice("0123456789abcdef") for _ in range(n))  # noqa: E731
    for _ in range(20000):
        tree = {"code_version": h(rnd.randint(7, 12)), "ref": h(16), "data": {"view_ref": {"ref": h(16)}, "days": [{"items": [{"hash": h(10)}]}]},
                "batch_id": h(32)}
        assert pv.find_violation(tree) is None, tree
    for v in ("1234567", "0000000000000000", "3127911"):                                    # 全是数字的边界值
        assert pv.find_violation({"code_version": v[:12], "ref": (v * 3)[:16]}) is None


B9_UNIT_BLOCK = ["市值 853492 点", "本金 853492 个", "853492 名义本金", "账户 853492 年薪", "12345 bps 元", "853492 pt5",
                 "853492 点\u200b元", "853492 个\u2060元", "853492 点\u00ad元", "持仓市值 853492 点", "资金 853492 条", "853492 点元",
                 "853492 个万", "853492 bp$", "余额：853492 天", "853492 个USD", "853492 名额", "资金 853492 位数",
                 "市值:853492", "余额：853492", "备注:853492", ":853492", "仓位 :85349"]           # 冒号见事后改动 23.7 第 3 条
B9_UNIT_PASS = ["深成指 12345.67 点", "共 12345 条", "共 12345 条记录", "全市场 12345 只股票", "12345 家公司", "累计 12345 笔成交",
                "上证 3456 点，深成指 12345 点。", "12345 bps", "回测 12345 个交易日", "市值靠前；共 12345 条", "持有 12345 天）",
                "价值股 12345 只", "收益排名 12345 名", "localhost:12345", "run:12345", "10:30:12345", "端口 localhost:54321"]


@pytest.mark.parametrize("text", B9_UNIT_BLOCK)
def test_b9_unit_word_exemption_cannot_be_borrowed(text):
    """单位词后面要是边界、后面不是金额单位、同一分句前 12 个字里没有资金词（事后改动 23.2）。"""
    import re as _re
    assert pv.find_violation({"x": text}) is not None, text
    out = pv.scrub(text)
    assert pv.MASK in out and not _re.search(r"\d{5,}", pv.normalize(out)), (text, out)


@pytest.mark.parametrize("text", B9_UNIT_PASS)
def test_b9_unit_word_counterexamples_still_pass(text):
    assert pv.find_violation({"x": text}) is None, text
    assert pv.scrub(text) == text


@pytest.mark.parametrize("text", ["持仓 ⑧⑤③④⑨②", "持仓 ❽❺❸❹❾❷", "持仓 ⑳⑳⑳", "持仓 ➑➎➌➍➒➋", "8\ufe0f\u20e35\ufe0f\u20e33\ufe0f\u20e3492", "85\u20dd3492",
                                  "持仓 8\ufe0f\u20e35\ufe0f\u20e33\ufe0f\u20e34\ufe0f\u20e39\ufe0f\u20e32\ufe0f\u20e3"])
def test_b9_user_text_reads_circled_and_keycap_digits_as_digits(text):
    """圈号回退修好（事后改动 23.3）：用户自己打的字里，圈号和键帽就是数字。"""
    with pytest.raises(PrivacyError):
        assert_user_text(text)


@pytest.mark.parametrize("text", ["1\ufe0f\u20e32\ufe0f\u20e33\ufe0f\u20e34\ufe0f\u20e35\ufe0f\u20e3", "1\u20e32\u20e33\u20e34\u20e35\u20e3 五个要点",
                                  "步骤①②③④⑤", "#\ufe0f\u20e3 1\ufe0f\u20e3 2\ufe0f\u20e3"])
def test_b9_keycap_list_is_not_masked_on_the_page(text):
    """键帽列表误报（事后改动 23.4）：页面一层键帽和圈号一样是列表编号。"""
    assert pv.find_violation({"x": text}) is None
    assert pv.scrub(text) == text


def test_b9_scrub_keeps_invisible_marks_away_from_digits():
    """事后改动 23.5：命中后只删挨着数字的不可见字符；名字里的组合记号、别处的零宽字符原样留着。"""
    import re as _re
    out = pv.scrub("Jose\u0301 和 e\u0300 持有 85\u200b3492 元，备注\u200d完")
    assert out.startswith("Jose\u0301 和 e\u0300 持有 ") and "\u200d完" in out and pv.MASK in out, out
    assert not _re.search(r"\d", pv.normalize(out)), out
    for t in ("8\u200b5\u200b3\u200b4\u200b9\u200b2", "85\u0301\u0302" + "3492", "\u200b853492\u200b"):
        assert pv.MASK in pv.scrub(t) and not _re.search(r"\d", pv.normalize(pv.scrub(t))), t
    out = pv.scrub("备注 Jose\u0301：$\u200b5000")                                   # 左边不是数字、右边是数字的也删，才遮得准
    assert out.startswith("备注 Jose\u0301：") and pv.MASK in out and not _re.search(r"\d", out), out


def test_b9_user_layer_maps_enclosed_digits_by_value():
    assert pv.normalize("⑧⑤③ ❽❺ ⑳ ➑ ⑴", user=True) == "853 85 20 8 1"
    assert pv.normalize("⑧⑤③ ❽❺ ⑳ ➑ ⑴").strip() == ""


# ============================================================================ APP-B10：冒号前的英文资金词、整句窗口、市场用语、时长后缀（D1 事后改动 24）
# 词表在测试里抄一份（不从代码里读），从代码里删掉任何一个词都有测试失败（Judge B9 的 N19）
B10_CN_MONEY = ["市值", "本金", "资金", "余额", "净值", "名义", "账户", "户头", "持仓", "仓位", "成本", "规模", "总资产", "净资产", "金额", "现金", "保证金",
                "市价", "估值", "盈亏", "浮盈", "浮亏", "盈利", "亏损", "年薪", "月薪", "工资", "存款", "贷款", "负债", "融资", "投入", "本钱"]
B10_EN_MONEY = ["nav", "cash", "pnl", "cost", "costs", "balance", "equity", "capital", "value", "amount", "principal", "aum", "asset", "assets", "fund",
                "funds", "money", "notional", "salary", "deposit", "loan", "debt", "margin", "profit", "loss", "gain", "worth", "networth", "budget",
                "position", "holding", "holdings", "mv", "bal", "mktval", "marketvalue", "exposure"]            # 事后改动 26.1：放回 holding(s)，加 mv、bal
B10_MARKET = ["资金面", "资金流", "北向资金", "南向资金", "主力资金", "融资融券", "两融余额"]


def _blocks(text):
    import re as _re
    assert pv.find_violation({"x": text}) is not None, text
    out = pv.scrub(text)
    assert pv.MASK in out and not _re.search(r"\d{5,}", pv.normalize(out)), (text, out)


def _passes(text):
    assert pv.find_violation({"x": text}) is None, text
    assert pv.scrub(text) == text, text


@pytest.mark.parametrize("word", B10_CN_MONEY)
def test_b10_every_chinese_money_word_disables_the_unit_exemption(word):
    _blocks(f"{word} 853492 个")
    _blocks(f"{word}方面的情况，853492 点")                                                # 隔着逗号（事后改动 24.2）


@pytest.mark.parametrize("word", B10_EN_MONEY)
def test_b10_every_english_money_word_blocks_before_a_colon_and_in_the_window(word):
    _blocks(f"{word}:853492")
    _blocks(f"{word.upper()}:853492")
    _blocks(f"{word} 853492 点")
    _blocks(f"total_{word}:853492")
    _blocks(f"total{word.capitalize()}:853492")                                          # 驼峰：AMOUNT_RE 的 aum 规则看不到 totalAum
    _blocks(f"{word}-853492")                                                            # 连字符同冒号（事后改动 24.7）


@pytest.mark.parametrize("text", ["NAV:853492", "cash:853492", "PnL:853492", "cost:853492", "balance:853492", "持仓市值NAV:853492", "totalCash:853492",
                                  "cash_balance:853492", "NAV2:853492", "余额：NAV:853492"])
def test_b10_k1_money_label_before_a_colon_is_not_an_id(text):
    """K1：冒号前面是英文资金词，不给“编号里的一段”豁免。"""
    _blocks(text)


@pytest.mark.parametrize("text", ["localhost:12345", "run:12345", "seq:12345", "pid:54321", "10:30:12345", "navigation:12345", "freeze:1234567890",
                                  "seen:freeze:1234567890123456:2026-11-06:paper_orders:600000.SH:buy", "item 2026-11-06:paper_orders:600000.SH",
                                  "pillars-v4-12345", "run-12345", "2026-11-06", "navigation-12345", "v2-2026-10-25",
                                  "holding:302132.SZ:2026-11-06", "holding:300131.SZ:2026-11-13"])        # 带交易所后缀的代码（事后改动 25.2、26.1）
def test_b10_ids_after_a_colon_still_pass(text):
    _passes(text)


@pytest.mark.parametrize("gap", range(0, 18))
def test_b10_money_word_anywhere_in_the_sentence(gap):
    """同一句里、数字前面 20 个字以内（事后改动 24.2、26.2；Judge B9 的 N01：资金词在 5–12 个字之外也要拦）。"""
    _blocks("资金" + "很" * gap + " 853492 点")
    _blocks("持仓，" + "又" * min(gap, 16) + " 853492 个")


@pytest.mark.parametrize("text", ["资金，853492 点", "资金, 853492 点", "资金、853492 点", "资金：853492 点", "账户里面大概还剩下差不多 853492 个",
                                  "资金" + "这里随便写了十一个字啊" + "853492 点"])
def test_b10_judge_b9_window_bypasses_are_blocked(text):
    _blocks(text)


@pytest.mark.parametrize("text", ["市值靠前。共 12345 条", "资金充裕！深成指 11523 点", "成本？12345 条", "仓位\n共 12345 条", "账户;共 12345 条"])
def test_b10_the_window_stops_at_the_end_of_the_sentence(text):
    _passes(text)


@pytest.mark.parametrize("term", B10_MARKET)
def test_b10_market_terms_are_not_money_words(term):
    """事后改动 24.3：市场用语先去掉再找资金词（Judge B9 4.2 的误伤）。"""
    _passes(f"{term}宽松深成指报 11523.45 点")
    _passes(f"{term}偏弱，恒指 25123 点")


def test_b10_market_terms_do_not_hide_a_real_money_word():
    _blocks("资金面宽松，账户 853492 点")
    _blocks("北向资金流入，持仓 853492 个")


@pytest.mark.parametrize("suffix", ["后", "前", "内", "以后", "以前", "以内", "之后", "之前", "之内", "里"])
@pytest.mark.parametrize("unit", ["天", "日", "个交易日", "交易日", "周", "个月", "月", "年", "小时", "分钟", "秒", "期"])
def test_b10_time_units_followed_by_hou_qian_nei_are_a_boundary(unit, suffix):
    """事后改动 24.4：853492 天后到期 不拦。"""
    _passes(f"{853492} {unit}{suffix}到期")


@pytest.mark.parametrize("text", ["市值 853492 天后", "853492 天后元", "853492 天内万", "853492 个后", "853492 条后", "cash 853492 天后到期"])
def test_b10_time_suffix_does_not_open_new_holes(text):
    _blocks(text)


# ============================================================================ 热修复：号段缺 302；带交易所后缀的 6 位数是代码（D1 事后改动 25）
HF_CODES = ["302132.SZ", "399006.SZ", "510300.SH", "159915.SZ", "588000.SH", "200002.SZ", "900901.SH", "589000.SH", "560050.SH", "518880.SH",
            "302132", "399006", "510300", "159915", "588000", "200002", "900901", "589000", "560050", "518880"]


@pytest.mark.parametrize("code", HF_CODES)
def test_hotfix_codes_pass_as_ticker_field_and_in_text(code):
    """Judge B10 P1：这些代码在 82bd046 上都被当成裸大数字（302132.SZ 就在选股池里）。"""
    for doc in ({"ticker": code}, {"items": [{"ticker": code, "name": "中航成飞"}]}, {"x": f"关注 {code} 的走势"}, {"x": f"创业板指 {code}"},
                {"x": f"中航成飞({code})"}):
        assert pv.find_violation(doc) is None, doc
        assert pv.scrub_tree(doc) == doc, doc


@pytest.mark.parametrize("text", ["市值 302132", "853492", "市值:600000", "市值 600000", "余额：510300", "持仓 302132", "成本=399006", "cash 302132",
                                  "NAV:399006", "Balance 159915", "市值 302132.sz", "853492 元", "市值 853492", "302132 元", "302132万"])
def test_hotfix_money_next_to_a_code_shaped_number_is_still_money(text):
    """事后改动 25.4：资金词紧挨着的号段数照常算；带后缀只认大写的 .SH .SZ .BJ。"""
    import re as _re
    assert pv.find_violation({"x": text}) is not None, text
    out = pv.scrub(text)
    assert pv.MASK in out and not _re.search(r"\d{5,}", pv.normalize(out)), (text, out)


@pytest.mark.parametrize("text", ["600000.SH", "持仓 600000.SH", "300000.SZ 左右"])
def test_hotfix_exchange_suffix_makes_any_six_digits_a_code(text):
    """事后改动 25.2、27.1 的代价（对照表 3.1 已列）：开头和交易所对得上、落在号段里的冒充写法在页面层放过，用户文字层照常拦。
    事后改动 29 之后只剩这些：853492.BJ、312345.SZ（不在号段表里）、市值 600000.SH（前面紧挨金额标签）挪到 test_p29_ 里，都拦。"""
    assert pv.find_violation({"x": text}) is None
    with pytest.raises(PrivacyError):
        assert_user_text(text)


@pytest.mark.parametrize("text", ["8534921.SZ", "85349.SZ", "853492.SZA", "853492.5.SZ", "853492.sz"])
def test_hotfix_suffix_rule_is_only_for_six_digit_integers(text):
    assert pv.find_violation({"x": text}) is not None, text


def test_hotfix_veto_section_with_302132_is_frozen_ok(chain, cal, src, clock, tmp_path):
    """82bd046 上整段记成 missing（“记录含不允许进账本的内容：$.items[1].ticker（金额样式）”）。"""
    vd = tmp_path / "data" / "v"
    pd.DataFrame({"as_of": [D] * 3, "ticker": ["000002.SZ", "302132.SZ", "000410.SZ"], "rule": ["veto_audit_nonstd", "veto_unlock", "veto_unlock"],
                  "evidence_id": ["e1", "tushare:share_float:302132.SZ:20261110", "e3"]}).to_parquet(vd / f"{D}.veto.parquet")
    live(clock)
    freeze_day(chain, cal, src, D)
    r = sec(chain, "veto")
    assert f"{D}:veto:302132.SZ:veto_unlock" in [i["item_id"] for i in r["items"]]
    assert not [x for x in chain.read() if x.get("section") == "veto" and x.get("status") == "missing"]


# ============================================================================ 事后改动 26：放回 holding、加 mv 和 bal；窗口上限 20 字；指数点位和复合计数词只看分句
JUDGE_B10_LONG = [
    "市场估值整体回落，成长风格继续承压，深证成指收于 11523.45 点。",
    "受上游原材料成本上升影响，制造业利润率收窄，全市场 12345 只股票中多数下跌。",
    "盈利改善预期升温，全市场 12345 只股票上涨，涨停家数明显增加。",
    "净值表现稳定，全市场 12345 只股票上涨",
    "从估值和盈利两个维度看，当前板块处于历史低位，回测覆盖 12345 个交易日。",
    "融资余额连续三日回升，市场风险偏好修复，深证成指站上 11500 点，成交 12345 笔。",
    "Value 风格占优，Growth 回撤，深证成指 11523 点。",
    "margin trading 余额回升，深证成指 11523 点。",
]


@pytest.mark.parametrize("text", JUDGE_B10_LONG)
def test_p26_judge_long_sentences_pass(text):
    """Judge B10 条件 C1 的 8 个长句：B10 全拦，这里必须放过、一个字都不遮。"""
    _passes(text)


@pytest.mark.parametrize("gap", [18, 19, 20, 25, 40])
def test_p26_money_word_more_than_20_characters_away_is_not_seen(gap):
    """上限的另一边（对照表已知放过）：资金词没有完整落在数字前 20 个字里。"""
    _passes("资金" + "很" * gap + " 853492 点")


def test_p26_window_boundary_is_exactly_20_characters():
    _blocks("资金" + "很" * 17 + " 853492 点")                                                # 资金词正好是第 19、20 个字
    _passes("资金" + "很" * 18 + " 853492 点")                                                # “资”是第 21 个字


@pytest.mark.parametrize("text", ["北向资金" + "很" * 15 + "，持仓 12345 点", "position_x" + "很" * 6 + " 12345 点", "cash" + "很" * 15 + " 12345 点"])
def test_p26_market_terms_and_ascii_words_inside_the_window(text):
    _blocks(text)


@pytest.mark.parametrize("text", ["北向资金" + "很" * 15 + " 12345 点", "recash" + "很" * 15 + " 12345 点", "xxxcash" + "很" * 14 + " 12345 点"])
def test_p26_window_cut_does_not_create_money_words(text):
    """市场用语先在整句上去掉再截窗口；窗口起点落在 ASCII 词中间时跳过这半个词。"""
    _passes(text)


@pytest.mark.parametrize("text", ["市值，深证成指 853492 点", "账户余额充足，全市场 12345 只股票", "成本，12345 家公司", "净值、沪深300 12345 点"])
def test_p26_index_points_and_compound_counts_look_only_at_the_clause(text):
    """事后改动 26.2 第 2、3 条（和它的代价）：只在分句里找资金词。"""
    _passes(text)


@pytest.mark.parametrize("text", ["市值深证成指 853492 点", "深证成指市值 853492 点", "账户市值 12345 只股票", "全市场成本 12345 家公司", "市值，账户 853492 点",
                                  "余额，深证 853492 点", "账户余额充足，深证成指 12345 个", "深证成指回落，市值下滑，又 12345 点"])
def test_p26_clause_rules_still_block_inside_the_clause(text):
    _blocks(text)


@pytest.mark.parametrize("text", ["mv:853492", "MV:853492", "bal:853492", "CashBal:853492", "cash_bal:853492", "holding:853492", "holdings:853492",
                                  "holdings:302132", "mv 853492 点", "bal 853492 个"])
def test_p26_mv_bal_and_holding_are_money_words(text):
    _blocks(text)


@pytest.mark.parametrize("text", ["global:12345", "mvp:12345", "balloon-12345", "upholding:12345"])
def test_p26_mv_bal_do_not_match_inside_other_words(text):
    _passes(text)


P26_INDEX_NAMES = ["指数", "成指", "综指", "沪指", "深指", "创业板指", "恒指", "纳指", "道指", "标普", "日经", "沪深300", "中证", "上证50", "上证180", "深证100",
                   "科创50", "北证50"]                                                       # 抄一份，删掉任何一个都有测试失败


@pytest.mark.parametrize("name", P26_INDEX_NAMES)
def test_p26_every_index_name_makes_points_look_only_at_the_clause(name):
    _passes(f"账户余额充足，{name} 12345 点")
    _blocks(f"账户余额充足，{name} 12345 个")                                                 # 只有单位是“点”才算指数点位


# ============================================================================ 事后改动 27：交易所后缀要和开头对得上；生成的文字里代码一律带后缀
@pytest.mark.parametrize("text", ["853492.SZ", "123456.SH", "999999.SH", "市值 853492.SH", "123456.BJ", "912345.BJ", "912345.SH", "412345.SZ",
                                  "572345.CSI", "712345.SH", "572345.SZ", "312345.BJ", "992345.BJ"])
def test_p27_suffix_must_match_the_leading_digits(text):
    """Judge HF302：853492.SZ、123456.SH、999999.SH 在 25d0226 上都放过。"""
    _blocks(text)


@pytest.mark.parametrize("code", ["000001.SH", "000300.SH", "600519.SH", "688981.SH", "510300.SH", "900901.SH", "000001.SZ", "159915.SZ", "200002.SZ",
                                  "300750.SZ", "302132.SZ", "399006.SZ", "430047.BJ", "832000.BJ", "920001.BJ", "932000.CSI", "000300.CSI"])
def test_p27_every_exchange_family_still_passes(code):
    """lake 里出现过的每一种开头（仓库外核对了 lake 全部 5930 个代码）。"""
    _passes(code)
    if not (code.startswith("000") and code.endswith((".SH", ".CSI"))):                 # 上证、中证指数 000xxx 靠“以 0 开头”放过，资金词紧挨着时照常拦（25.4）
        _passes(f"持仓 {code} 贵州茅台")
    else:
        _blocks(f"持仓 {code}")


@pytest.mark.parametrize("text", ["持仓 600519 贵州茅台", "仓位 300750", "position 600519", "持仓：600519"])
def test_p27_bare_codes_after_a_money_word_are_still_refused(text):
    """事后改动 27.2：25.4 的误伤保留；生成的文字里股票代码一律带交易所后缀（带后缀的见上一条测试）。"""
    _blocks(text)


@pytest.mark.parametrize("code", ["932000", "930050", "939999"])
def test_p275_bare_csi_index_codes_pass(code):
    """事后改动 27.5：中证指数 93xxxx 不带后缀也放行（lake 里的 932000.CSI）。"""
    _passes(code)
    _passes(f"中证2000 {code} 走强")


@pytest.mark.parametrize("text", ["市值 932000", "市值：930050", "cash 932000"])
def test_p275_money_word_next_to_a_csi_code_is_still_money(text):
    _blocks(text)



# ============================================================================ 事后改动 29：带后缀的代码前后是金额的写法时照常拦；后缀放行只给号段表里的数
# Judge D9 探针表（df2ff1b 上实测）。前 6 个在 df2ff1b 上放过；后 6 个本来就拦，这里一起锁住
P29_JUDGE_BLOCK = ["金额 600519.SH", "市值：600519.SH", "总市值 600519.SH 元", "600519.SH 元", "cash 600519.SH", "市值 853492.BJ",
                   "金额 600519", "金额 600519.12 元", "¥600519.SH", "600519.SH 万元", "CNY 600519.SH", "市值 853492"]
P29_JUDGE_PROBES_BLOCK = ["金额600519.SH", "金额：600519.SH", "金额=600519.SH", "600519.SH元", "成本 600519.SH", "余额 600519.SH", "现金 600519.SH",
                          "市值 000001.SZ", "市值 300750.SZ", "资金 830799.BJ", "金额 920002.BJ", "资金示例（853492.BJ）", "￥ 600519.SH",
                          "账户余额 600519.SH 元", "金额 6005190.SH", "金额 60051.SH", "市值 853492.SZ", "金额 1234567.SH", "市值 12345678.SH",
                          "600519.SH 千万", "金额\n600519.SH", "金额\t600519.SH", "金额 :  600519.SH", "金额＝600519.SH"]


@pytest.mark.parametrize("text", P29_JUDGE_BLOCK + P29_JUDGE_PROBES_BLOCK)
def test_p29_judge_d9_probes_are_blocked(text):
    """Judge D9 的 S-2：给金额补一个交易所后缀不能过闸。三处都要拦：总检查、ticker 以外的任何字段、键名；脱敏后不剩五位以上的数。"""
    _blocks(text)
    assert pv.find_violation({"items": [{"rationale": text}]}) is not None
    assert pv.find_violation({text: 1}) is not None
    with pytest.raises(PrivacyError):
        pv.assert_clean({"context": {"summary": f"今天的情况：{text}。"}})


def _p29_masks_only(text, *, gone, kept):
    """同一段文字里既有正常的代码又有金额写法：拦；脱敏只遮金额那一处，正常的代码原样留着。"""
    assert pv.find_violation({"x": text}) is not None, text
    out = pv.scrub(text)
    assert gone not in out and kept in out and pv.MASK in out, (text, out)
    assert pv.find_violation({"x": out}) is None, (text, out)


P29_NAMES = ["贵州茅台", "平安银行", "东方财富", "比亚迪", "万科A", "*ST示例", "资金", "市值", "现金", "金额", "本金", "余额", "成本", "资产", "净值",
             "中证500ETF", "沪深300", "示例1000", "资金示例", "金额示例", "示例万", "示例元", "现金添益ETF", "红利市值ETF", "货币资金ETF", "国债成本",
             "亿纬锂能", "元祖股份", "万华化学", "张江高科", "元隆雅图", "块示例", "美元债LOF", "人民币示例", "圆通速递"]
P29_CODES = ["000001.SZ", "002594.SZ", "003816.SZ", "300750.SZ", "301269.SZ", "302132.SZ", "200596.SZ", "159915.SZ", "399006.SZ", "600519.SH",
             "601318.SH", "603288.SH", "605499.SH", "688981.SH", "689009.SH", "510300.SH", "588000.SH", "900901.SH", "430047.BJ", "830799.BJ",
             "872808.BJ", "920002.BJ", "932000.CSI"]
P29_ACTS = ["买入", "卖出", "不建议新买入", "复核持仓", "留意风险", "候选", "关注"]


@pytest.mark.parametrize("name", P29_NAMES)
def test_p29_normal_ways_of_writing_a_stock_still_pass(name):
    """名称（代码.后缀）是事后改动 28 的写法；代码在前的是主链上历史事件和旧客户端的写法。名称里带资金、市值、现金，或者以元、万、亿开头的都不能误伤。"""
    for code in P29_CODES:
        for text in (f"{name}（{code}）", f"{name}({code})", f"{code} {name}", f"今天{name}（{code}），见卡片", f"{code}（{name}）"):
            _passes(text)
        for act in P29_ACTS:
            for text in (f"{name}（{code}） · {act}", f"{act} · {name}（{code}）", f"{code} {name} · {act}", f"{act} {code}", f"{code} · {act}",
                         f"{act} {code} {name}"):
                _passes(text)
        assert pv.find_violation({"ticker": code, "name": name, "title": f"{name}（{code}） · 关注"}) is None


@pytest.mark.parametrize("text", ["贵州茅台（600519.SH）", "600519.SH 贵州茅台", "买入 600519.SH", "600519.SH · 卖出", "资金（600519.SH）", "市值（600519.SH）",
                                  "金额（600519.SH）", "现金(511990.SH)", "关注 302132.SZ 的走势", "只有一处交集:301099.SZ 只在这一档里", "股票代码:600429.SH",
                                  "证券代码为:301489.SZ;上市地点", "688981.SH、300750.SZ、000001.SZ", "资金流入 600519.SH", "净买入 600519.SH", "ETF 510300.SH",
                                  "金额约 600519.SH", "金额，600519.SH", "金额是 600519.SH", "金额-600519.SH"])
def test_p29_codes_not_right_next_to_a_money_label_pass(text):
    """只有“只隔空白、冒号、等号”才算紧挨（同 25.4）；括号、逗号、别的字隔开的不算（对照表 3.1 的已知放过）。"""
    _passes(text)


P29_CN_LABELS = ["市值", "本金", "资金", "余额", "净值", "名义", "账户", "户头", "成本", "规模", "总资产", "净资产", "金额", "现金", "保证金", "市价", "估值",
                 "盈亏", "浮盈", "浮亏", "盈利", "亏损", "年薪", "月薪", "工资", "存款", "贷款", "负债", "融资", "投入", "本钱"]    # 抄一份：中文资金词表去掉持仓、仓位


@pytest.mark.parametrize("word", P29_CN_LABELS)
def test_p29_every_chinese_amount_label_blocks_a_suffixed_code(word):
    for gap in (" ", "", ":", "：", "=", ": ", " = ", "\u3000"):
        for code in ("600519.SH", "300750.SZ", "000001.SZ", "830799.BJ", "932000.CSI"):
            _blocks(f"{word}{gap}{code}")
    _blocks(f"总{word} 600519.SH 贵州茅台")
    _passes(f"{word}（600519.SH）")
    _passes(f"{word}示例（600519.SH） · 关注")


P29_EN_LABELS = ["nav", "cash", "pnl", "cost", "costs", "balance", "equity", "capital", "value", "amount", "principal", "asset", "assets", "fund", "funds",
                 "money", "notional", "salary", "deposit", "loan", "debt", "margin", "profit", "loss", "gain", "worth", "networth", "budget", "mv", "bal",
                 "mktval", "marketvalue", "exposure"]            # 抄一份：英文资金词表去掉 position、holding、holdings（aum 另有规则，单独测）


@pytest.mark.parametrize("word", P29_EN_LABELS)
def test_p29_every_english_amount_label_blocks_a_suffixed_code(word):
    for text in (f"{word} 600519.SH", f"{word}:600519.SH", f"{word.upper()}=600519.SH", f"{word.capitalize()}: 300750.SZ", f"total_{word} 600519.SH",
                 f"my{word.capitalize()} = 830799.BJ", f"{word}2:600519.SH", f"账户 {word}:600519.SH"):
        _blocks(text)
    _passes(f"x{word}x 600519.SH")                                                            # 词中间的不算（切法同 24.1）
    _passes(f"{word}（600519.SH）")


def test_p29_aum_before_a_suffixed_code_is_blocked():
    _blocks("aum 600519.SH")
    _blocks("AUM:600519.SH")


@pytest.mark.parametrize("word", ["持仓", "仓位", "position", "holding", "holdings", "Position", "HOLDING"])
def test_p29_position_words_are_not_amount_labels(word):
    """29.1 例外 1：这几个词后面本来就接代码（27.2 的写法约定、holding:<代码>:<日期> 条目编号）。不带后缀的仍按 25.4 拦。"""
    for gap in (" ", ":", "：", "="):
        _passes(f"{word}{gap}600519.SH")
        _passes(f"{word}{gap}300131.SZ 示例")
        _blocks(f"{word}{gap}600519")
    _passes(f"{word}:300131.SZ:2026-11-13")
    _blocks(f"{word} 600519.SH 元")                                                           # 后面是货币单位照常拦（29.2）
    _blocks(f"{word} 853492.BJ")                                                              # 不在号段表里照常拦（29.3）


@pytest.mark.parametrize("term", ["北向资金", "南向资金", "主力资金", "两融余额"])
def test_p29_p3_5_market_terms_before_a_suffixed_code_are_blocked(term):
    """29.7.5（Judge P3-5）：29.1 例外 2 删掉了（真实文本里用到 0 次）。这些词以“资金”“余额”结尾，后面紧挨带后缀的代码照常拦。"""
    _blocks(f"{term} 300750.SZ 净流出")
    _blocks(f"{term}:600519.SH")
    _blocks(f"{term}=600519.SH")
    _blocks(f"我的{term} 600519.SH")
    _blocks(f"账户{term}：600519.SH")
    _blocks(f"{term} 300750")
    _blocks(f"{term} 300750.SZ 元")
    _blocks(f"{term}，资金 300750.SZ")
    _blocks(f"{term}余额 300750.SZ")
    _passes(f"今日贵州茅台（600519.SH）放量上涨，{term}净流入。")                              # 不紧挨代码的照常放过
    _passes(f"{term}宽松深成指报 11523.45 点")                                                # 24.3 的市场用语表还在，单位词豁免的窗口不变


P29_ID_PASS = ["tushare:margin:002079.SZ:2026-10-26", "margin:002079.SZ:2026-10-26", "margin:002079.SZ:2026-10-26:x",
               "holding:000510.SZ:2026-11-06", "tushare:cashflow:002079.SZ:20250630:20250822", "tushare:moneyflow:002079.SZ:20261027",
               "tushare:balancesheet:002079.SZ:20260630:20260826", "2026-11-06:paper_orders:600000.SH", "2026-11-06:veto:000002.SZ:veto_audit_nonstd",
               "chain:301099.SZ:restructuring:1", "calc:risk_card:301099.SZ:2026-11-12", "tushare:stk_managers:002079.SZ:万继云:审计负责人",
               "2026-11-06:paper_diagnosis:000510.SZ:止损卖出", "evidence tushare:margin:603680.SH:2026-10-30 was not returned",
               "tushare:margin:002079.SZ:2026-10-26,tushare:margin:000002.SZ:2026-10-27"]
P29_ID_BLOCK = ["cash:600519.SH", "margin:002079.SZ", "tushare:margin: 002079.SZ:2026-10-26", "tushare:margin 002079.SZ:2026-10-26", "tushare:margin=002079.SZ:1",
                "margin:002079.SZ: 2026", "margin:002079.SZ:", "市值:cash:600519.SH", ":cash:600519.SH", "金额:600519.SH:2026-11-06", "a:金额:600519.SH:1",
                "tushare: margin:002079.SZ", "cash::600519.SH:1", "CNY:600519.SH", "a:CNY:600519.SH 元"]
# 29.7.2（Judge P3-2）：例外只剩 margin:<代码>:<YYYY-MM-DD>。前 5 个是 7e359c1 的测试锁成放过的，其余是 Judge 的探针和日期、大小写的边界
P29_P3_2_BLOCK = ["tushare:margin:002079.SZ", "a_1:cash:600519.SH", "x:fund:510300.SH:1", "cash:600519.SH:buy",
                  "evidence tushare:margin:603680.SH:20261030 was not returned",
                  "cash:600519.SH:x", "cash:600519.SH:元", "CNY:600519.SH:x", "USD:600519.SH:1", "rmb:600519.SH:x", "EUR:600519.SH:x", "NAV:600519.SH:CNY",
                  "a:cash:600519.SH", "1:cash:600519.SH", "_:cash:600519.SH", "x:y:cash:600519.SH", "a:cash:600519.SH,", "cash:600519.SH:.", "cash:600519.SH:,",
                  "cash:600519.SH::", "账户 a:cash:600519.SH", "余额 x:cash:600519.SH", "holding_value:600519.SH:x", "cash：600519.SH：x",
                  "cash:600519.SH:2026-11-13", "fund:510300.SH:2026-11-13", "CNY:600519.SH:2026-11-13", "tushare:nav:600519.SH:2026-11-13",
                  "margin:002079.SZ:20261026", "MARGIN:002079.SZ:2026-10-26", "Margin:002079.SZ:2026-10-26", "total_margin:002079.SZ:2026-10-26",
                  "margin2:002079.SZ:2026-10-26", "margin:002079.SZ:2026-13-26", "margin:002079.SZ:2026-10-32", "margin:002079.SZ:2026-10-2",
                  "margin:002079.SZ:2026-10-26x", "margin:002079.SZ:2026-10-261", "margin:002079.SZ:2026-10-26_1", "margin:002079.SZ:26-10-26",
                  "margin :002079.SZ:2026-10-26", "margin::002079.SZ:2026-10-26", "margin:002079.SZ::2026-10-26", "margin:002079.SZ: 2026-10-26",
                  "margin\u2236002079.SZ:2026-10-26", "margin:002079.SZ\u22362026-10-26", "margin=002079.SZ:2026-10-26", "margin 002079.SZ:2026-10-26"]


@pytest.mark.parametrize("text", P29_ID_PASS)
def test_p29_colon_chained_ids_with_an_english_money_word_pass(text):
    """29.1 例外 3：真实数据里的证据编号 tushare:margin:<代码>:<日期>（会进 evidence_ids）。"""
    _passes(text)
    assert pv.find_violation({"items": [{"evidence_ids": [text], "item_id": text}]}) is None


@pytest.mark.parametrize("text", P29_ID_BLOCK)
def test_p29_id_exception_needs_exactly_one_colon_and_a_chain(text):
    _blocks(text)


P29_CUR_CODES = ["RMB", "CNY", "USD", "HKD", "EUR", "JPY", "GBP", "AUD", "CAD", "CHF", "SGD", "NZD", "KRW", "INR", "TWD", "MOP", "THB", "RUB", "SEK", "NOK",
                 "DKK", "MYR", "IDR", "PHP", "VND", "BRL", "MXN", "ZAR", "TRY", "AED", "SAR"]
P29_CUR_SYMBOLS = list("$¥￥＄€£₹₩₽₺₫₦₱₴₪₡₲₵₸₭₮₼₾฿¢")


@pytest.mark.parametrize("cur", P29_CUR_CODES)
def test_p29_currency_code_before_or_after_a_suffixed_code(cur):
    for text in (f"{cur}:600519.SH", f"{cur}=600519.SH", f"{cur.lower()}: 600519.SH", f"{cur} : 300750.SZ", f"600519.SH {cur}", f"600519.SH\u3000{cur}",
                 f"600519.SH  {cur}。"):
        _blocks(text)
    _p29_masks_only(f"贵州茅台（600519.SH），300750.SZ {cur}", gone="300750", kept="贵州茅台（600519.SH）")
    _passes(f"x{cur}:600519.SH")
    _passes(f"600519.SH {cur}X")
    _passes(f"600519.SH {cur}_1")
    _blocks(f"600519.SH {cur.lower()}")                                                       # 29.8.3 起小写、混写的也认（落在边界上时）
    _blocks(f"600519.SH {cur.capitalize()}。")
    _passes(f"600519.SH {cur.lower()}x")
    _passes(f"600519.SH {cur.lower()}_1")


@pytest.mark.parametrize("sym", P29_CUR_SYMBOLS)
def test_p29_currency_symbol_before_or_after_a_suffixed_code(sym):
    for text in (f"{sym}:600519.SH", f"{sym}=600519.SH", f"{sym} : 600519.SH", f"600519.SH{sym}", f"600519.SH {sym}", f"300750.SZ {sym}起"):
        _blocks(text)


P29_CN_UNITS = ["元", "块", "圆", "円", "万", "亿", "萬", "億", "万元", "亿元", "千元", "百万", "千万", "百万元", "千万元", "个亿", "人民币", "美元", "港币", "港幣", "港元", "日元",
                "日圓", "欧元", "歐元", "英镑", "英鎊", "美金", "美圆", "澳元", "澳币", "澳幣", "新元", "新加坡元", "韩元", "韓元", "卢比", "盧比", "台币", "台幣",
                "新台币", "新台幣", "卢布", "盧布"]
P29_UNIT_TAILS = ["", " ", "。", "，", "）", "、", "\n", "左右", "上下", "以上", "以下", "以内", "整", "多", "钱"]


@pytest.mark.parametrize("unit", P29_CN_UNITS)
def test_p29_every_currency_unit_after_a_suffixed_code_blocks(unit):
    for tail in P29_UNIT_TAILS:
        for gap in ("", " ", "\u3000", "  "):
            _blocks(f"600519.SH{gap}{unit}{tail}")
    _p29_masks_only(f"贵州茅台（600519.SH）买入，300750.SZ {unit}", gone="300750", kept="贵州茅台（600519.SH）买入")
    _blocks(f"持仓 000001.SZ {unit}。")


@pytest.mark.parametrize("text", ["000002.SZ 万科A", "000002.SZ 万科A · 留意风险", "300014.SZ 亿纬锂能", "002878.SZ 元隆雅图", "603886.SH 元祖股份",
                                  "600309.SH 万华化学", "600233.SH 圆通速递", "600519.SH 元祖", "300750.SZ 万向钱潮", "600519.SH 块状", "600519.SH 美元债",
                                  "600519.SH 人民币贬值受益", "600519.SH 股价上涨", "600519.SH 股票", "600519.SH 手续费", "600519.SH 份额", "600519.SH 张数",
                                  "600519.SH USDT", "600519.SH retry again", "600519.SH 的元", "600519.SH · 元器件",
                                  "600519.SH、300750.SZ 等", "600519.SH 点", "600519.SH 天"])
def test_p29_names_and_words_after_a_code_are_not_currency_units(text):
    """29.2：中文单位后面要是边界。29.7.3 起股、手、份、张落在边界上也拦（`600519.SH 股` 挪到 test_p29_p3_3_），不在边界上的照旧放过。"""
    _passes(text)


P29_OUT_OF_RANGE = ["853492.BJ", "312345.SZ", "440000.BJ", "850000.BJ", "890000.BJ", "100000.SZ", "250000.SZ", "350000.SZ", "500000.SH", "520000.SH",
                    "570000.SH", "590000.SH", "610000.SH", "680000.SH", "699999.SH", "909999.SH", "940000.CSI"]


@pytest.mark.parametrize("text", P29_OUT_OF_RANGE)
def test_p29_suffix_exemption_only_inside_the_code_range_table(text):
    """29.3：开头和交易所对得上但不在号段表里的，不按后缀放行。"""
    _blocks(text)
    _blocks(f"市值 {text}")
    _blocks(f"资金示例（{text}）")
    _blocks(f"持仓 {text} 示例")
    assert pv.find_violation({"ticker": text}) is not None
    with pytest.raises(PrivacyError):
        assert_user_text(text)


@pytest.mark.parametrize("text", ["930000.SH", "600000.SZ", "300000.SH"])
def test_p29_wrong_suffix_but_in_range_is_unchanged(text):
    """不变（对照表 3.1）：后缀和开头对不上、数在号段表里的，按不带后缀的代码处理；前面紧挨资金词（含持仓）按 25.4 拦。"""
    _passes(text)
    _blocks(f"市值 {text}")
    _blocks(f"持仓 {text}")


def test_p29_scrub_masks_the_suffix_together_with_the_number():
    assert pv.scrub("金额 600519.SH") == f"金额 {pv.MASK}"
    assert pv.scrub("贵州茅台（600519.SH）成本 300750.SZ，另见 000001.SZ") == f"贵州茅台（600519.SH）成本 {pv.MASK}，另见 000001.SZ"
    assert pv.scrub("600519.SH 元") == f"{pv.MASK} 元"
    assert pv.scrub("600519.SH 万元") == f"{pv.MASK} {pv.MASK}"                             # 先遮带后缀的数：不然只遮掉“万元”，数字留下
    assert pv.scrub("¥:600519.SH") == f"¥:{pv.MASK}"
    assert pv.scrub("cash:600519.SH 和 holding:300131.SZ:2026-11-13") == f"cash:{pv.MASK} 和 holding:300131.SZ:2026-11-13"
    assert pv.scrub_tree({"ticker": "600519.SH", "rationale": "市值=600519.SH"}) == {"ticker": "600519.SH", "rationale": f"市值={pv.MASK}"}


def test_p29_veto_section_keeps_money_looking_evidence_ids_and_masks_amount_text(chain, cal, src, clock, tmp_path):
    """冻结：tushare:margin:<代码>:<日期> 这类证据编号原样进账本，整段不失败；verify 对冻结出来的事件重新过总检查也通过。"""
    vd = tmp_path / "data" / "v"
    ev = "tushare:margin:000410.SZ:2026-11-04"
    pd.DataFrame({"as_of": [D] * 2, "ticker": ["000002.SZ", "000410.SZ"], "rule": ["veto_audit_nonstd", "veto_unlock"],
                  "evidence_id": ["e1", ev]}).to_parquet(vd / f"{D}.veto.parquet")
    live(clock)
    freeze_day(chain, cal, src, D)
    r = sec(chain, "veto")
    assert ev in [e for i in r["items"] for e in i["evidence_ids"]]
    assert pv.MASK not in json.dumps(r, ensure_ascii=False)
    assert chain.verify(cal)["ok"]


def test_p29_ticker_outside_the_range_table_makes_the_section_missing(chain, cal, src, clock, tmp_path):
    """29.3 的代价（预登记写明）：号段表里没有的新号段，带后缀也会让那一段记 missing，要及时补表。"""
    vd = tmp_path / "data" / "v"
    pd.DataFrame({"as_of": [D] * 2, "ticker": ["000002.SZ", "312345.SZ"], "rule": ["veto_audit_nonstd", "veto_unlock"],
                  "evidence_id": ["e1", "e2"]}).to_parquet(vd / f"{D}.veto.parquet")
    live(clock)
    freeze_day(chain, cal, src, D)
    assert [x for x in chain.read() if x.get("section") == "veto" and x.get("status") == "missing"]


def test_p29_old_events_with_code_first_titles_still_verify(chain, cal):
    """verify 对每条旧事件重新过总检查（chain.py）：历史事件里“代码 名称”的写法在新规则下不能变成违规。"""
    texts = ["000002.SZ 万科A · 留意风险", "300014.SZ 亿纬锂能 · 候选", "持仓 600519.SH 贵州茅台", "holding:300131.SZ:2026-11-13",
             "tushare:margin:002079.SZ:2026-10-26", "主力资金净流出（300750.SZ）"]                # “主力资金 300750.SZ 净流出”在 29.7.5 之后要拦
    chain.append(freeze_ev("2026-11-06", cal, context={"notes": texts}))
    res = chain.verify(cal)
    assert res["ok"], res["errors"]


def test_p29_verify_rechecks_old_events_with_the_current_rules(chain, cal, monkeypatch):
    """verify 用现在的规则重查旧事件：写入时合规、现在算金额的旧事件会让 verify 失败。所以改规则前必须在真实主链上先核对（见账本说明 2.12）。"""
    from quantmind.v2.decision_ledger import chain as chain_mod
    monkeypatch.setattr(chain_mod, "assert_clean", lambda ev: None)                           # 模拟旧规则：写入时放过
    chain.append(freeze_ev("2026-11-06", cal, context={"notes": ["金额 600519.SH"]}))
    monkeypatch.undo()
    res = chain.verify(cal)
    assert not res["ok"] and any("金额样式" in e for e in res["errors"]), res


# ---------------------------------------------------------------------------- 公开接口 is_listed_code（供导出调用）
P29_LISTED = [("600519", "SH"), ("601318", "SH"), ("603288", "SH"), ("605499", "SH"), ("688981", "SH"), ("689009", "SH"), ("510300", "SH"),
              ("518880", "SH"), ("560050", "SH"), ("588000", "SH"), ("589000", "SH"), ("900901", "SH"), ("000001", "SZ"), ("001389", "SZ"),
              ("002594", "SZ"), ("003816", "SZ"), ("300750", "SZ"), ("301269", "SZ"), ("302132", "SZ"), ("399006", "SZ"), ("159915", "SZ"),
              ("200002", "SZ"), ("430047", "BJ"), ("830799", "BJ"), ("872808", "BJ"), ("880001", "BJ"), ("920002", "BJ")]
P29_NOT_LISTED = [("600519", "SZ"), ("300750", "SH"), ("000001", "SH"), ("000300", "CSI"), ("000001", "BJ"), ("430047", "SZ"), ("932000", "SH"),
                  ("920002", "SH"), ("900901", "BJ"), ("600519", "CSI"), ("853492", "BJ"), ("312345", "SZ"), ("440000", "BJ"), ("500000", "SH"),
                  ("610000", "SH"), ("100000", "SZ"), ("940000", "CSI"), ("999999", "SH"), ("123456", "SH"), ("60051", "SH"), ("6005190", "SH"),
                  ("", "SH"), ("600519", ""), ("600519", "sh"), ("600519", ".SH"), ("600519", "HK"), ("600519", "SSE"), ("600519\n", "SH"),
                  (" 600519", "SH"), ("60051a", "SH"), ("６００５１９", "SH"), ("60051９", "SH"), ("6００519", "SH"), ("٦٠٠٥١٩", "SH"), ("600519.SH", "SH"), (600519, "SH"),
                  ("600519", None), (None, "SH"), (b"600519", "SH"),
                  ("932000", "CSI"), ("930050", "CSI"), ("939999", "CSI"), ("932000", "csi")]             # 29.7.10（Judge P3-10）：CSI 是指数，返回假


@pytest.mark.parametrize("digits,exchange", P29_LISTED)
def test_p29_is_listed_code_accepts_every_family_in_the_range_table(digits, exchange):
    assert pv.is_listed_code(digits, exchange) is True
    _passes(f"{digits}.{exchange}")                                                           # 和总检查一致：返回真的代码带后缀一定过闸
    assert pv.find_violation({"ticker": f"{digits}.{exchange}", "title": f"示例（{digits}.{exchange}） · 关注"}) is None


@pytest.mark.parametrize("digits,exchange", P29_NOT_LISTED)
def test_p29_is_listed_code_refuses_everything_else(digits, exchange):
    assert pv.is_listed_code(digits, exchange) is False


@pytest.mark.parametrize("digits,exchange", [("853492", "BJ"), ("312345", "SZ"), ("440000", "BJ"), ("500000", "SH"), ("610000", "SH"), ("100000", "SZ"),
                                             ("940000", "CSI"), ("999999", "SH"), ("123456", "SH"), ("853492", "SZ")])
def test_p29_is_listed_code_false_means_the_gate_refuses_the_suffixed_form(digits, exchange):
    """开头相符（或根本对不上）、又不在号段表里的：is_listed_code 假，带后缀写出来总检查也拦。导出先问这个函数，就不会把这种代码写进文件。
    反过来不成立，见 test_p29_p3_9_（Judge P3-9）。"""
    assert pv.is_listed_code(digits, exchange) is False
    assert pv.find_violation({"ticker": f"{digits}.{exchange}"}) is not None


def test_p29_tables_used_by_the_export_keep_their_names_and_shape():
    """分支 v2/export-d9 的 build.py 直接引用了 _EXCHANGE_FIRST 和 _CODE6：名字和结构不改（主控 11-16）。"""
    assert set(pv._EXCHANGE_FIRST) == {"SH", "SZ", "BJ", "CSI"}
    assert all(isinstance(v, tuple) and all(isinstance(x, str) for x in v) for v in pv._EXCHANGE_FIRST.values())
    assert "600519".startswith(pv._EXCHANGE_FIRST["SH"]) and not "000001".startswith(pv._EXCHANGE_FIRST["SH"])
    assert pv._CODE6.match("600519") and not pv._CODE6.match("853492") and not pv._CODE6.match("6005190")


# ============================================================================ 事后改动 29.7：Judge 隐私闸 29 报告的 P3（每条至少一个在 7e359c1 上失败的测试）
def _blocks_code(text):
    """拦；脱敏之后文字里那个 6 位数不在了，脱敏后的文字过得了总检查。"""
    import re as _re
    assert pv.find_violation({"x": text}) is not None, text
    out = pv.scrub(text)
    for d in _re.findall(r"(?<!\d)(\d{6})\.", pv.normalize(text)):
        assert d not in pv.normalize(out), (text, out)
    assert pv.MASK in out and pv.find_violation({"x": out}) is None, (text, out)


# ---------------------------------------------------------------------------- P3-1：脱敏把数字和后面的量级、单位一起遮
P29_P3_1 = ["600519.SH 百万元", "600519.SH 千万元", "600519.SH 十万", "600519.SH 万元人民币", "600519.SH 万元买的", "600519.SH 亿元资金", "600519.SH 亿元规模",
            "持仓 600519.SH 万股", "持仓600519.SH万元市值", "cash:600519.SH:万元", "000001.SH 万元", "持仓 600519.SH 万元人民币", "holding:600519.SH:万元",
            "600519.SH：百万元", "600519.sz 千万元资金", "600519.SH = 亿元", "600519.SH 千万的仓位", "600519.SH 百万人民币", "600519.SH 萬元人民幣",
            "300750.SZ 億元資金", "600519.SH 十几万吧", "600519.SH 千股的仓位", "600519.SH 万手成交", "600519.HK 百万元", "012345.SH 十万块钱"]


@pytest.mark.parametrize("text", P29_P3_1)
def test_p29_p3_1_scrub_takes_the_number_together_with_the_magnitude_unit(text):
    """Judge P3-1：7e359c1 上这些写法脱敏只遮掉单位，数字留下，脱敏后的文字还过得了总检查。"""
    _blocks(text)
    _blocks_code(text)
    tree = pv.scrub_tree({"items": [{"rationale": text, "ticker": "600519.SH"}]})
    pv.assert_clean(tree)
    assert tree["items"][0]["ticker"] == "600519.SH" and not __import__("re").search(r"\d{5,}", tree["items"][0]["rationale"])


def test_p29_p3_1_exact_scrub_results_and_what_stays():
    M = pv.MASK
    assert pv.scrub("600519.SH 百万元") == f"{M} {M}"
    assert pv.scrub("600519.SH 万元人民币") == f"{M} {M}人民币"
    assert pv.scrub("持仓 600519.SH 万股") == f"持仓 {M} {M}"
    assert pv.scrub("贵州茅台（600519.SH）买入，300750.SZ 亿元资金") == f"贵州茅台（600519.SH）买入，{M} {M}资金"
    assert pv.scrub_tree({"items": [{"rationale": "持仓 600519.SH 万元人民币"}]}) == {"items": [{"rationale": f"持仓 {M} {M}人民币"}]}
    # 以别的中文数字开头的片段自己就是完整的数量：只遮那一段，代码留着（和 7e359c1 相同）
    assert pv.scrub("301206.SZ 三元生物") == f"301206.SZ {M}生物"
    assert pv.scrub("688181.SH 八亿时空 · 留意风险") == f"688181.SH {M}时空 · 留意风险"
    assert pv.scrub("600519.SH 两万元") == f"600519.SH {M}"
    for text in ("000002.SZ 万科A", "300014.SZ 亿纬锂能", "600309.SH 万华化学", "600519.SH 万一", "600519.SH 千方百计", "600519.SH 百分之五"):
        _passes(text)


@pytest.mark.parametrize("text", ["600519.SH​万元人民币", "600519.SH ⁠百万元", "６００５１９.ＳＨ 万元人民币", "600519.ＳＨ　千万元", "600519.SHㅤ亿元资金"])
def test_p29_p3_1_invisible_and_fullwidth_forms_leave_no_number(text):
    _blocks(text)


def test_p29_p3_1_unit_table_has_the_compound_units_longest_first():
    assert pv.suffixed_amounts("600519.SH 百万元") == [(0, 9)] and pv.suffixed_amounts("600519.SH 千万元。") == [(0, 9)]
    assert pv.suffixed_amounts("600519.SH 百万") == [(0, 9)] and pv.suffixed_amounts("600519.SH 百万雄师") == []


# ---------------------------------------------------------------------------- P3-2：冒号编号的例外只剩 margin:<代码>:<YYYY-MM-DD>
@pytest.mark.parametrize("text", P29_P3_2_BLOCK)
def test_p29_p3_2_id_exception_is_only_margin_followed_by_a_date(text):
    _blocks_code(text)
    assert pv.find_violation({"items": [{"evidence_ids": [text]}]}) is not None


def test_p29_p3_2_real_evidence_ids_still_pass_through_a_freeze_shaped_tree():
    ids = ["tushare:margin:002079.SZ:2026-10-26", "margin:002079.SZ:2026-10-26", "holding:300131.SZ:2026-11-13"]
    doc = {"items": [{"item_id": "2026-11-13:veto:002079.SZ:veto_unlock", "evidence_ids": ids, "ticker": "002079.SZ"}]}
    assert pv.find_violation(doc) is None and pv.scrub_tree(doc) == doc


# ---------------------------------------------------------------------------- P3-3：带后缀的代码后面是股、手、份、张
P29_P3_3_BLOCK = ["持仓 600519.SH 股", "持仓 600519.SH 手", "持仓 600519.SH 份", "持仓 600519.SH 张", "仓位 600519.SH 万股", "position 600519.SH 股。",
                  "holding:600519.SH 手", "holdings=600519.SH 份，", "600519.SH 股", "600519.SH股", "600519.SH 千股，", "600519.SH 百股", "600519.SH 万手",
                  "600519.SH 亿股", "600519.SH 股左右", "600519.SH 手以上", "600519.SH 份整", "持仓 300750.SZ 張", "600519.SH 萬股", "600519.SH 億股",
                  "600519.SH　股", "600519.SH 股\n", "持仓 830799.BJ 手）", "持仓：600519.SH 股、300750.SZ 手"]
P29_P3_3_PASS = ["600519.SH 股价上涨", "600519.SH 手续费", "600519.SH 份额", "600519.SH 张数", "600895.SH 张江高科", "000001.SZ 股份制银行", "600519.SH 手机",
                 "600519.SH 股多空分歧", "600519.SH 股票", "持仓 600519.SH 股份", "持仓 600519.SH 股东户数", "600519.SH 份量", "持仓 600519.SH 贵州茅台"]


@pytest.mark.parametrize("text", P29_P3_3_BLOCK)
def test_p29_p3_3_share_units_after_a_suffixed_code_block(text):
    """Judge P3-3：“持仓 600519.SH 股”是持仓股数的写法，7e359c1 上放过（偏离 1 叠加“股、手、份、张不算单位”）。"""
    _blocks(text)
    _blocks_code(text)


@pytest.mark.parametrize("text", P29_P3_3_PASS)
def test_p29_p3_3_share_words_not_at_a_boundary_still_pass(text):
    _passes(text)


# ---------------------------------------------------------------------------- P3-4：单位后面的边界认符号
@pytest.mark.parametrize("sym", list("+=~≈|→$<>^×÷±°¥€￥＋＝～"))
def test_p29_p3_4_a_symbol_after_the_unit_is_a_boundary(sym):
    """Judge P3-4：7e359c1 的边界只认 Unicode 的 P 类，“600519.SH 元+”放过。"""
    for unit in ("元", "万", "块", "美元", "人民币", "股", "手"):
        _blocks(f"600519.SH {unit}{sym}")
        _blocks(f"持仓 300750.SZ{unit}{sym}1")
    _passes(f"600519.SH 元祖{sym}")
    _passes(f"000002.SZ 万科A{sym}")


# ---------------------------------------------------------------------------- P3-6：后缀的变体后面跟金额单位
P29_P3_6_BLOCK = ["600519.SZ 元", "600519.BJ 元", "600519.sh 元", "600519.Sh 元", "600519.HK 元", "600519.SS 元", "600519.XSHG 元", "600519.SHA 元", "600519.x 元",
                  "000001.SH 元", "000300.CSI 元", "012345.SH 元", "000001.SH 万", "000001.SH 股", "000001.SH 万元", "600519.SZ 万元。", "300750.SH 块钱",
                  "600519.sz CNY", "600519.sh $", "000300.SH 亿", "600519.SZ元", "000905.SH 手", "600519.BJ 份", "932000.SH 元", "881001.WI 元",
                  "持仓 600519.sh 元", "000001.SH　美元"]
P29_P3_6_PASS = ["000001.SH", "000300.CSI", "000300.SH", "600519.sh", "600519.SZ", "000001.SH 上证指数", "881001.WI 万得全A", "000300.SH 沪深300",
                 "600519.SZ 贵州茅台", "000001.SH 元祖", "000852.SH、000905.SH", "关注 000001.SH 的走势", "600519.sh 股价上涨"]


@pytest.mark.parametrize("text", P29_P3_6_BLOCK)
def test_p29_p3_6_suffix_variants_followed_by_a_unit_block(text):
    """Judge P3-6：配错交易所、小写或别的后缀、以 0 开头的指数代码，后面跟单位时和标准写法一样拦（7e359c1 上放过），脱敏连后缀一起遮。"""
    import re as _re
    _blocks(text)
    _blocks_code(text)
    assert not _re.search(r"\.[A-Za-z]{1,6}(?![A-Za-z0-9])", pv.scrub(text).replace("CNY", "")), pv.scrub(text)


@pytest.mark.parametrize("text", P29_P3_6_PASS)
def test_p29_p3_6_suffix_variants_without_a_unit_are_unchanged(text):
    _passes(text)


# ---------------------------------------------------------------------------- P3-7：冒号形近字、繁体标签
P29_COLON_LOOKALIKES = ["∶", "꞉", "ː", "˸", "⦂", "׃", "⁚", "꞊"]      # 抄一份：NFKC 变不成冒号、等号的
P29_COLON_NFKC = ["：", "﹕", "＝", "︓"]                                                    # 全角冒号、小冒号、全角等号、竖排冒号：NFKC 之后是半角


@pytest.mark.parametrize("ch", P29_COLON_LOOKALIKES + P29_COLON_NFKC)
def test_p29_p3_7_colon_lookalikes_between_a_label_and_a_code_block(ch):
    """Judge P3-7：“金额∶600519.SH”（U+2236）、“金额꞉600519.SH”（U+A789）在 7e359c1 上放过。全角冒号、等号本来就拦，一起锁住。"""
    for text in (f"金额{ch}600519.SH", f"金额 {ch} 600519.SH", f"cash{ch}600519.SH", f"市值{ch}{ch}300750.SZ", f"CNY{ch}600519.SH", f"市值{ch}600000",
                 f"cash{ch} 302132"):
        _blocks(text)
    _passes(f"持仓{ch}600519.SH")


@pytest.mark.parametrize("ch", P29_COLON_LOOKALIKES)
def test_p29_p3_7_lookalikes_are_not_the_colon_of_an_id(ch):
    _blocks_code(f"margin{ch}002079.SZ:2026-10-26")
    _blocks_code(f"tushare:margin:002079.SZ{ch}2026-10-26")
    _blocks(f"run{ch}853492")                                                                   # “编号里的一段”只认半角冒号，不变


P29_TRAD_LABELS = ["金額", "餘額", "現金", "資金", "總資產", "淨資產", "淨值", "賬戶", "帳戶", "戶頭", "市價", "盈虧", "浮虧", "虧損", "貸款", "負債", "融資", "本錢",
                   "保證金", "規模", "名義", "工資", "余額", "金额", "總市值", "賬户", "总資產", "淨資産", "凈值", "帐户", "帳户"]
P29_TRAD_MORE = ["資產", "總額", "合計", "利潤", "成交額", "净利潤", "總收益"]


@pytest.mark.parametrize("word", P29_TRAD_LABELS)
def test_p29_p3_7_traditional_labels_block_like_the_simplified_ones(word):
    """Judge P3-7：“金額 600519.SH”在 7e359c1 上放过；不带后缀的 25.4 一起认（“金額 600519”）。简繁混写也认。"""
    for gap in (" ", "", "：", "="):
        _blocks(f"{word}{gap}600519.SH")
        _blocks(f"{word}{gap}300750")
    _passes(f"{word}（600519.SH）")


@pytest.mark.parametrize("word", P29_TRAD_MORE)
def test_p29_p3_7_traditional_forms_of_the_added_labels(word):
    _blocks(f"{word} 600519.SH")
    _blocks(f"{word}：300750.SZ")


def test_p29_p3_7_traditional_position_words_keep_the_position_exception():
    _passes("持倉 600519.SH 貴州茅台")
    _passes("倉位:300750.SZ")
    _blocks("持倉 600519")
    _blocks("持倉 600519.SH 元")
    _blocks("持倉市值 600519.SH")


# ---------------------------------------------------------------------------- P3-8：标签表加词
P29_MORE_CN = ["资产", "总额", "合计", "收益", "利润", "成交额"]                                    # 抄一份
P29_MORE_EN = ["total", "net"]


@pytest.mark.parametrize("word", P29_MORE_CN)
def test_p29_p3_8_added_chinese_labels_block_a_suffixed_code(word):
    """Judge P3-8：“资产 600519.SH”“合计 600519.SH”这些在 7e359c1 上放过。只加在“带后缀的代码前面紧挨着”这一处。"""
    for gap in (" ", "", ":", "：", "=", ": ", "　"):
        for code in ("600519.SH", "300750.SZ", "830799.BJ"):
            _blocks(f"{word}{gap}{code}")
    _blocks(f"总{word} 600519.SH 贵州茅台")
    _passes(f"{word}（600519.SH）")
    _passes(f"{word}示例（600519.SH） · 关注")
    _passes(f"{word}，600519.SH")
    _passes(f"{word}排名 12345 名")                                                            # 单位词豁免的资金词窗口没有加这些词
    _passes(f"{word} 600519")                                                                 # 不带后缀的 25.4 也没有加（对照表 3.1 的已知放过）


@pytest.mark.parametrize("word", P29_MORE_EN)
def test_p29_p3_8_added_english_labels_block_a_suffixed_code(word):
    for text in (f"{word} 600519.SH", f"{word}:600519.SH", f"{word.upper()}=600519.SH", f"{word.capitalize()}: 300750.SZ", f"sub_{word} 600519.SH",
                 f"my{word.capitalize()} = 830799.BJ", f"{word}2:600519.SH", f"{word}:600519.SH:2026-11-13", f"{word.capitalize()}Holding 600519.SH",
                 f"{word}_position:600519.SH"):
        _blocks(text)
    _passes(f"x{word}x 600519.SH")
    _passes(f"{word}（600519.SH）")
    _passes(f"{word}:853492")                                                                 # “编号里的一段”用的英文资金词表没有加（24.1 不收 total）
    _passes(f"grand {word} 12345 条")


@pytest.mark.parametrize("text", ["P&L 600519.SH", "p&l:600519.SH", "P&L=600519.SH", "P＆L 600519.SH", "净P&L 600519.SH", "P&l： 300750.SZ"])
def test_p29_p3_8_pnl_written_with_an_ampersand_blocks(text):
    _blocks(text)


@pytest.mark.parametrize("text", ["XP&L 600519.SH", "P&L（600519.SH）", "P&Lx 600519.SH", "internet 600519.SH", "subtotal 600519.SH", "network:600519.SH",
                                  "P & L 600519.SH"])
def test_p29_p3_8_words_that_only_look_like_the_added_labels_pass(text):
    _passes(text)


# ---------------------------------------------------------------------------- P3-9、P3-10：is_listed_code
@pytest.mark.parametrize("digits,exchange", [("600826", "SZ"), ("302616", "SH"), ("889658", "SH"), ("200032", "BJ"), ("000001", "SH"), ("000300", "CSI"),
                                             ("932000", "CSI")])
def test_p29_p3_9_is_listed_code_false_does_not_always_mean_the_gate_refuses(digits, exchange):
    """Judge P3-9 的反例：开头和交易所对不上、但 6 位数在号段表里的（600826.SZ），以 0 开头的，中证指数：is_listed_code 假，总检查照旧放过（29.4）。
    对照表原来那句“返回假、又不以 0 开头的，带后缀写出来总检查会拦”不成立，已改。"""
    assert pv.is_listed_code(digits, exchange) is False
    assert pv.find_violation({"ticker": f"{digits}.{exchange}"}) is None


def test_p29_p3_10_csi_is_not_a_listed_stock_but_still_passes_the_gate():
    """Judge P3-10：7e359c1 上 is_listed_code("932000", "CSI") 是真，D9 改调用之后会把指数当股票代码写进标题。"""
    assert pv.is_listed_code("932000", "CSI") is False
    _passes("932000.CSI")
    _passes("中证2000（932000.CSI）走强")
    assert pv.find_violation({"ticker": "932000.CSI"}) is None
    assert set(pv._EXCHANGE_FIRST) == {"SH", "SZ", "BJ", "CSI"}                                 # 表的名字和结构不变（29.6 第 1 条）
    assert all(pv.is_listed_code(d, x) for d, x in P29_LISTED) and {x for _, x in P29_LISTED} == {"SH", "SZ", "BJ"}


# ============================================================================ 事后改动 29.8：主控 11-17 的裁定和第二轮（每类至少一个在 09423f7 上失败的测试）
# ---------------------------------------------------------------------------- 29.8.2：代码和单位之间隔着标点、冒号
P29_R2_PUNCT_BLOCK = ["holding:600519.SH:元", "holding:600519.SH:CNY", "600519.SH-元", "600519.SH(元)", "600519.SH（元）", "600519.SH:元", "600519.SH，元",
                      "600519.SH 。元", "600519.SH.元", "600519.SH：万元", "600519.SH / 元", "600519.SH — 亿", "600519.SH（股）", "持仓 600519.SH：手",
                      "600519.SH=元", "600519.SH ~ 万", "600519.SH|元", "600519.SH，（元）", "600519.SH: $", "holding:600519.SH:万股", "600519.sz（元）",
                      "000001.SH：元", "600519.SH「元」", "600519.SH、块钱", "position:600519.SH:USD", "600519.SH - 人民币"]
P29_R2_PUNCT_PASS = ["holding:300131.SZ:2026-11-13", "tushare:stk_managers:002079.SZ:万继云:审计负责人", "600519.SH，万科A", "600519.SH、元祖股份", "600519.SH · 买入",
                     "600519.SH：手续费", "贵州茅台（600519.SH）元", "贵州茅台（600519.SH）股", "平安银行(000001.SZ)万", "600519.SH，，，元", "600519.SH（（（元）",
                     "600519.SH。元旦后复牌", "600519.SH（万得全A成分）", "2026-11-06:paper_diagnosis:000510.SZ:止损卖出", "600519.SH、300750.SZ 等",
                     "seen:freeze:1234567890123456:2026-11-06:paper_orders:600000.SH:buy", "600519.SH：张江高科同板块", "600519.SH（*ST示例）"]


@pytest.mark.parametrize("text", P29_R2_PUNCT_BLOCK)
def test_p29_r2_unit_after_punctuation_or_a_colon_blocks(text):
    """Judge 探针里 09423f7 仍放过的第一类：用标点、冒号把单位和代码隔开。"""
    _blocks(text)
    _blocks_code(text)


@pytest.mark.parametrize("text", P29_R2_PUNCT_PASS)
def test_p29_r2_punctuation_gap_does_not_reach_names_ids_or_closed_brackets(text):
    """闭括号不算间隔（事后改动 28 的“名称（代码.后缀）”后面接什么都不看）；分隔符最多 2 个；单位照旧要落在边界上。"""
    _passes(text)


# ---------------------------------------------------------------------------- 29.8.3：补充的单位
P29_R2_WORD_UNITS = ["w", "k", "kw", "mil", "million", "millions", "billion", "billions", "thousand", "yuan", "yen", "dollar", "dollars", "bucks"]


@pytest.mark.parametrize("unit", P29_R2_WORD_UNITS)
def test_p29_r2_english_magnitude_and_currency_words_after_a_code_block(unit):
    for text in (f"600519.SH {unit}", f"600519.SH {unit.upper()}", f"持仓 300750.SZ {unit}。", f"600519.SH ({unit})", f"000001.SH {unit}",
                 f"600519.sz {unit.capitalize()}，"):
        _blocks(text)
        _blocks_code(text)
    _passes(f"600519.SH {unit}x")
    _passes(f"600519.SH {unit}_1")
    _passes(f"600519.SH {unit}线")


@pytest.mark.parametrize("text", ["600519.SH 千", "600519.SH 百", "600519.SH 千。", "持仓 600519.SH 百）", "600519.SH 元RMB", "600519.SH 元A", "600519.SH 元1",
                                  "600519.SH 万2", "600519.SH 亿x", "600519.SH eur", "600519.SH Eur", "600519.SH try again", "600519.SH 美元B"])
def test_p29_r2_more_units_and_ascii_after_a_chinese_unit_block(text):
    _blocks(text)
    _blocks_code(text)


@pytest.mark.parametrize("text", ["600519.SH K线", "600519.SH k线图", "600519.SH w底", "600519.SH W底", "600519.SH EURX", "600519.SH EUR_1", "600519.SH USDT",
                                  "600519.SH 千方百计", "600519.SH 百联股份", "600519.SH 千禾味业", "000002.SZ 万科A", "600519.SH 股A", "600519.SH kwh",
                                  "600519.SH milk", "600519.SH yuanbao", "600519.SH week"])
def test_p29_r2_words_that_only_start_like_a_unit_pass(text):
    _passes(text)


# ---------------------------------------------------------------------------- 29.8.4：不带后缀的数后面隔着标点接单位
@pytest.mark.parametrize("text", ["600519(元)", "600519（元）", "600519 。元", "600519 - 元", "600519. 元", "000001（万）", "300750：万元", "20261113（元）",
                                  "600519，股。", "关注 600519 / 元", "600519（k）", "600000 -- 块"])
def test_p29_r2_bare_numbers_with_punctuation_before_the_unit_block(text):
    """老问题（09423f7 和 df2ff1b 上都放过）：号段形状、以 0 开头、日期形状的数，隔着标点接单位。"""
    _blocks(text)


@pytest.mark.parametrize("text", ["600519，000858", "中航成飞(302132)", "关注 302132 的走势", "600519（贵州茅台）", "20261106。元旦前", "600519、万科A", "12345%，同比",
                                  "localhost:12345", "/x/12345678/y", "600519）元", "300750 宁德时代", "pillars-v4-2026-10-25", "600519：手续费"])
def test_p29_r2_bare_codes_dates_and_ids_still_pass(text):
    _passes(text)


# ---------------------------------------------------------------------------- 29.8.1：裁定里不改代码的几项，各钉一条
def test_p29_r2_margin_evidence_id_generator_writes_a_dashed_date(tmp_path):
    """主控 11-17：29.7.2 的编号例外只认 YYYY-MM-DD。生成 margin 证据编号的代码（Line A 的 flow_snapshot）改了日期格式的话，
    这条测试先失败，而不是冻结时那一段悄悄记 missing。"""
    import re as _re
    from types import SimpleNamespace

    from quantmind.line_a.harness.tools_more import ResearchTools
    days = pd.bdate_range("2026-09-21", "2026-10-26")
    pd.DataFrame({"ts_code": ["002079.SZ"] * len(days), "trade_date": [d.strftime("%Y%m%d") for d in days],
                  "rzye": [1.0e8 + i for i in range(len(days))]}).to_parquet(tmp_path / "margin.parquet")
    stub = SimpleNamespace(lake=tmp_path, as_of="20261027", _event_rows=lambda *a, **k: pd.DataFrame())
    ev = ResearchTools.flow_snapshot(stub, "002079.SZ")["margin"]["evidence_id"]
    assert ev == "tushare:margin:002079.SZ:2026-10-26" and _re.fullmatch(r"tushare:margin:\d{6}\.SZ:\d{4}-\d{2}-\d{2}", ev)
    _passes(ev)
    assert pv.find_violation({"items": [{"evidence_ids": [ev]}]}) is None
    _blocks_code("tushare:margin:002079.SZ:20261026")                                          # 8 位日期不在例外里（裁定：不收）


@pytest.mark.parametrize("text", ["合计 600519", "利润 300750", "资产 600519", "净利润：600519", "total 600519", "收益=300750"])
def test_p29_r2_added_labels_stay_out_of_the_bare_code_rule(text):
    """主控 11-17（已知边界）：29.7.8 新加的标签不进 25.4。真实文本里“利润、合计 + 号段形状的 6 位数”是公司的公开财务数据。"""
    _passes(text)


@pytest.mark.parametrize("text", ["资金面 600519.SH", "资金流 600519.SH", "融资融券 600519.SH", "000001.SH", "600519.sh", "600519.SH 共计元", "600519.SHCNY"])
def test_p29_r2_forms_ruled_as_not_amounts_or_left_alone_pass(text):
    """29.8.6：没有金额的写法放过是对的。单位字后面紧跟金额用语的 5 个写法 29.9.1 起挪到 test_p29_r3_amount_words_after_a_currency_unit_block。"""
    _passes(text)


def test_p29_r2_recommended_wording_for_generated_text():
    """主控 11-17：“主力资金 + 代码 + 净流出”会被遮或拒；推荐写法过闸、不被遮。"""
    _blocks("主力资金 300750.SZ 净流出")
    for text in ("主力资金净流出（300750.SZ）", "宁德时代（300750.SZ）主力资金净流出", "北向资金净买入：贵州茅台（600519.SH）"):
        _passes(text)


# ---------------------------------------------------------------------------- 29.8.8：量级规则的间隔（变异 M03 在 2cde443 上存活）
@pytest.mark.parametrize("text", ["600519.SH:万元人民币", "600519.SH=亿元资金", "600519.SH : 十万", "600519.SH∶万元人民币", "600519.SH꞉亿元资金",
                                  "600519.SH＝十万", "600519.SH：亿元资金", "holding:600519.SH:万元人民币", "000001.SH:十万", "300750.SZ = 万元买的"])
def test_p29_r2_magnitude_scrub_after_a_colon_or_equals_takes_the_code(text):
    """29.7.1 的量级规则：代码后面隔着冒号、等号（含形近冒号）接量级字开头的片段时，脱敏连代码一起遮。
    29.8.2 的分隔符规则管不到这些写法（单位后面接中文不是边界，U+2236 不是标点），这里是唯一的保护。"""
    _blocks(text)
    _blocks_code(text)


# ============================================================================ 事后改动 29.9：主控 11-20 的裁定和第三轮
# ---------------------------------------------------------------------------- 29.9.1：中文货币单位后面紧跟金额用语
P29_R3_JUDGE_SIX = ["持仓 600519.SH 元的贵州茅台", "600519.SH 元的仓位", "600519.SH 元买入", "600519.SH 美元等值", "600519.SH 港币计价", "600519.SH 人民币现金"]


@pytest.mark.parametrize("text", P29_R3_JUDGE_SIX + ["600519.SH 万元的仓位", "300750.SZ 亿元资金", "600519.SH 欧元计价", "600519.SH 块钱", "600519.SH 千的市值",
                                                     "600519.sz 元卖出", "000001.SH 万的仓位", "holding:600519.SH:元的", "600519（元的仓位）", "600519，美元等值"])
def test_p29_r3_amount_words_after_a_currency_unit_block(text):
    """Judge 探针里 29.8 仍放过的 6 条，和同类写法（带后缀、后缀变体、隔着分隔符的裸数）。"""
    _blocks(text)
    _blocks_code(text)


@pytest.mark.parametrize("text", ["000002.SZ 万科A", "603886.SH 元祖股份", "600519.SH 美元债", "600519.SH 人民币贬值受益", "600519.SH 千禾味业", "600519.SH 百联股份",
                                  "300750.SZ 万向钱潮", "600519.SH 万达电影", "600519.SH · 元器件", "600519.SH 的元", "600519.SH 股的走势", "600519.SH 手续费",
                                  "600519.SH 张的", "600519.SH yuan的", "贵州茅台（600519.SH）元的", "600519.SH 元宵", "600519.SH 亿纬锂能"])
def test_p29_r3_names_and_other_words_after_a_unit_still_pass(text):
    """金额用语只认那 9 个，只对中文货币单位：名称、股手份张、英文单位、闭括号之后的写法不变。"""
    _passes(text)


def test_p29_r3_amount_word_table():
    """表在测试里抄一份：改表要同时改这里（预登记 29.9.1；29.10.2 扩大；35.2 再扩 29 词）。"""
    nine = ("的", "买", "卖", "等值", "计价", "现金", "仓位", "资金", "市值")
    assert tuple(pv._UNIT_TAIL_AMOUNT_29_9) == nine
    money = ["市值", "本金", "资金", "余额", "净值", "名义", "账户", "户头", "持仓", "仓位", "成本", "规模", "总资产", "净资产", "金额", "现金", "保证金",
             "市价", "估值", "盈亏", "浮盈", "浮亏", "盈利", "亏损", "年薪", "月薪", "工资", "存款", "贷款", "负债", "融资", "投入", "本钱"]
    assert len(money) == 33
    more_35_2 = {
        "头寸", "敞口", "补仓", "调仓", "申购", "赎回", "认购", "定投", "持股", "底仓", "重仓", "满仓",
        "分红", "佣金", "出资", "入金", "货值", "总值", "投资", "营收", "净利", "损失", "费用", "总计",
        "累计", "持有", "本息", "市场价值", "流水", "仓",
    }
    assert len(more_35_2) == 30
    want = set(nine) | set(money) | {"资产", "总额", "合计", "收益", "利润", "成交额"} | {"购入", "建仓", "加仓", "减仓", "价值", "面值", "总市值", "之", "计"} | more_35_2
    assert set(pv._UNIT_TAIL_AMOUNT) == want and len(pv._UNIT_TAIL_AMOUNT) == len(want)
    assert not set(pv._UNIT_TAIL_AMOUNT) & set(pv._SHARE_TAIL)


# ---------------------------------------------------------------------------- 29.9.2：后缀紧贴着数字
@pytest.mark.parametrize("text", ["600519.SH1 元", "600519.SH5万元", "600519.SZ3 亿", "000001.SH20 万股", "持仓 600519.SH2 万元", "600519.sh1块", "600519.SH1 USD"])
def test_p29_r3_code_glued_to_an_amount_is_masked_with_it(text):
    """7e359c1 起总检查就拦（后面的金额命中），但脱敏后 6 位数留下。29.9.2 起连“点 + 字母”一起遮。"""
    _blocks(text)
    _blocks_code(text)


def test_p29_r3_glued_suffix_without_an_amount_is_unchanged():
    M = pv.MASK
    for text in ("600519.SH1", "600519.SH12 点", "600519.SH1x", "abc123.SH1"):
        _passes(text)
    assert pv.scrub("600519.SH12 点，另有 5 万元") == f"600519.SH12 点，另有 {M}"
    assert pv.scrub("600519.SH1 元") == f"{M}{M}"


# ============================================================================ 事后改动 29.10：Judge 对 29.8–29.9 的复核意见（P3-R3-1 到 P3-R3-5）
def _no_six_digits_left(text):
    """拦；脱敏之后原文里的每个 6 位数都不在了（不要求后面有点，给不带点的 600519SH 用）。"""
    import re as _re
    assert pv.find_violation({"x": text}) is not None, text
    out = pv.scrub(text)
    for d in _re.findall(r"(?<!\d)(\d{6})(?!\d)", pv.normalize(text)):
        assert d not in pv.normalize(out), (text, out)
    assert pv.MASK in out and pv.find_violation({"x": out}) is None, (text, out)


# ---------------------------------------------------------------------------- 29.10.1：单位和金额用语这一侧繁转简
@pytest.mark.parametrize("text", ["600519.SH 元買入", "600519.SH 元賣出", "600519.SH 港幣計價", "600519.SH 人民幣現金", "600519.SH 元資金", "600519.SH 元倉位",
                                  "600519.SH 元現金", "600519.SH 元計價", "600519.SH 美元等値", "600519.SH 人民幣", "持仓 600519.SH 元購入", "600519.SH 元減倉",
                                  "600519（人民幣）", "000001.SH 萬元資金"])
def test_p29_r4_traditional_units_and_amount_words_block(text):
    _blocks(text)
    _blocks_code(text)


@pytest.mark.parametrize("text", ["000002.SZ 萬科A", "600519.SH 美元債", "600519.SH 萬華化學", "600519.SH 元祖股份", "600519.SH 億緯鋰能"])
def test_p29_r4_traditional_names_after_a_code_still_pass(text):
    _passes(text)


# ---------------------------------------------------------------------------- 29.10.2：金额用语表扩大
@pytest.mark.parametrize("text", ["600519.SH 元持仓", "600519.SH 元余额", "600519.SH 元金额", "600519.SH 元本金", "600519.SH 元成本", "600519.SH 元净值",
                                  "600519.SH 元资产", "600519.SH 元规模", "600519.SH 元保证金", "600519.SH 元投入", "600519.SH 元价值", "600519.SH 元面值",
                                  "600519.SH 元购入", "600519.SH 元建仓", "600519.SH 元加仓", "600519.SH 元之仓位", "600519.SH 美元计", "600519.SH 元总市值",
                                  "600519.SH 万元减仓", "300750.SZ 元利润", "600519.SH 元盈亏"])
def test_p29_r4_more_amount_words_after_a_currency_unit_block(text):
    _blocks(text)
    _blocks_code(text)


@pytest.mark.parametrize("text", ["600519.SH 美元的走势", "600519.SH 人民币的汇率", "600519.SH 元的概念", "600519.SH 万的位置"])
def test_p29_r4_prose_with_de_after_a_unit_is_blocked_accepted_cost(text):
    """29.10.2 写明接受的代价：带“的”的散文会被拦（Judge 在真实文本里统计到 0 次）。"""
    _blocks(text)


@pytest.mark.parametrize("text", ["600519.SH 元祖股份", "000002.SZ 万科A", "600519.SH 美元债", "600519.SH 元宵", "600519.SH 人民币贬值受益", "600519.SH · 元器件",
                                  "600519.SH 的元", "600519.SH 万华化学", "300014.SZ 亿纬锂能", "600233.SH 圆通速递", "300750.SZ 万向钱潮", "600519.SH 千禾味业",
                                  "600519.SH 百川能源", "600519.SH 元旦后", "贵州茅台（600519.SH）美元的影响", "600519.SH 千方百计", "600519.SH 百联股份"])
def test_p29_r4_names_still_pass_with_the_wider_table(text):
    _passes(text)


# ---------------------------------------------------------------------------- 29.10.3：紧贴后缀的脱敏防绕过；不带点的 600519SH
@pytest.mark.parametrize("text", ["600519.ＳＨ1元", "600519.​SH1元", "600519.S​H1元", "600519.ＳＨ5万元"])
def test_p29_r4_glued_suffix_split_by_fullwidth_or_invisible_characters_leaves_no_code(text):
    _blocks(text)
    _blocks_code(text)


@pytest.mark.parametrize("text", ["600519SH 元", "金额 600519SH", "600519SH1元", "600519SH 万元人民币", "600519sz（元）", "市值：300750SZ", "600519SH 元的仓位",
                                  "cash:600519SH", "600519BJ 股"])
def test_p29_r4_code_without_a_dot_blocks_like_the_dotted_one(text):
    _no_six_digits_left(text)


@pytest.mark.parametrize("text", ["600519SH", "600519SH 贵州茅台", "holding:600519SH:2026-11-13", "600519SH元祖股份", "abc600519SH 元", "600519SHA 元",
                                  "a1b2c3600519sh", "600519SH、300750SZ 等"])
def test_p29_r4_code_without_a_dot_and_without_an_amount_passes(text):
    _passes(text)


# ---------------------------------------------------------------------------- 29.10.4：份、张跟在裸数后面只隔空白
@pytest.mark.parametrize("text", ["600519 份", "600519 张", "300750 张", "600519份", "12345 份。", "600519 张左右", "600519（份）", "600519（张）"])
def test_p29_r4_share_units_after_a_bare_number_block_with_or_without_a_separator(text):
    _blocks(text)


@pytest.mark.parametrize("text", ["600519 份额", "300750 张江高科", "600519 张三", "600519 份额变动"])
def test_p29_r4_share_words_not_at_a_boundary_after_a_bare_number_pass(text):
    _passes(text)


def test_p29_r4_bare_number_and_unit_with_only_whitespace_scrub_as_one_piece():
    """Judge 变异 N15：29.8.4 只对“隔着分隔符”的裸数先遮数字；只隔空白的“数 + 元、万、股”由第 5、13 条整段遮成一个〔已隐去〕。"""
    M = pv.MASK
    assert pv.scrub("持有 600519 元") == f"持有 {M}"
    assert pv.scrub("约 300750 万元") == f"约 {M}"
    assert pv.scrub("600519 股，600519（元）") == f"{M}，{M}（元）"                      # 隔着分隔符的只遮数字（29.8.4）


# ---------------------------------------------------------------------------- 29.10.5：补测试（Judge 变异 N08、N09）
def test_p29_r4_a_space_between_suffix_and_number_keeps_the_code():
    """N08：后缀和数字之间有空格时，是“代码 + 一个独立的金额”，代码留着，只遮金额。"""
    M = pv.MASK
    assert pv.scrub("600519.SH 1 元") == f"600519.SH {M}"
    assert pv.scrub("600519.SH 1 million") == f"600519.SH {M}"


@pytest.mark.parametrize("text", ["600519.SH1", "600519.SH12 点", "000300.CSI300成分股", "510300.SH300ETF", "a1b2c3.d4", "600519SH12 点", "000300CSI300"])
def test_p29_r4_glued_suffix_without_an_amount_still_passes(text):
    """Judge 列的不该遮的写法：紧贴后缀的判断进了总检查（29.10.7）之后，仍然只在后面确实是金额时命中。"""
    _passes(text)


@pytest.mark.parametrize("text", ["600519.SH1 million", "600519.SH1€", "600519.SH1 欧元", "600519.SH2 dollars", "600519.SH1 EUR"])
def test_p29_r4_glued_amounts_found_by_the_hardened_rules_take_the_code(text):
    """N09：后面的金额由 EXTRA_RE（加固规则）命中时，也连代码一起遮。"""
    _blocks(text)
    _blocks_code(text)


# ============================================================================ 事后改动 35：隐私闸第四轮 Judge 遗留项 P3-R4-1..5
# ---------------------------------------------------------------------------- 35.1（P3-R4-1）：繁体单位 圓/塊 与 臺幣/港圓/澳門幣/澳門元
@pytest.mark.parametrize("text", [
    "金額 3000 圓", "賬戶 2000 塊", "8000 塊錢", "500 圓", "600519.SH 圓",
    "600519.SH 萬塊", "600519.SH1 圓", "100 新臺幣", "100 臺幣", "100 港圓", "100 澳門幣", "100 澳門元",
    "600519.SH 新臺幣", "600519.SH 澳門幣", "600519.SH 港圓", "600519.SH 日圓",
])
def test_p35_traditional_yuan_kuai_and_currencies_block(text):
    _blocks(text)
    out = pv.scrub(text)
    assert pv.MASK in out and pv.find_violation({"x": out}) is None


def test_p35_code_plus_space_plus_traditional_yuan_keeps_code():
    assert pv.find_violation({"x": "600519.SH 3000 圓"}) is not None
    assert pv.scrub("600519.SH 3000 圓") == f"600519.SH {pv.MASK}"


@pytest.mark.parametrize("text", ["600519.SH 圓通速遞", "000002.SZ 萬科A", "600519.SH 美元債"])
def test_p35_traditional_names_still_pass(text):
    _passes(text)


# ---------------------------------------------------------------------------- 35.2（P3-R4-2）：金额用语表扩展（含对应繁体）
@pytest.mark.parametrize("text", [
    "600519.SH 元头寸", "600519.SH 元敞口", "600519.SH 元补仓", "600519.SH 元调仓", "600519.SH 元申购",
    "600519.SH 元赎回", "600519.SH 元认购", "600519.SH 元定投", "600519.SH 元持股", "600519.SH 元底仓",
    "600519.SH 元重仓", "600519.SH 元满仓", "600519.SH 元分红", "600519.SH 元佣金", "600519.SH 元出资",
    "600519.SH 元入金", "600519.SH 元货值", "600519.SH 元总值", "600519.SH 元投资", "600519.SH 元营收",
    "600519.SH 元净利", "600519.SH 元损失", "600519.SH 元费用", "600519.SH 元总计", "600519.SH 元累计",
    "600519.SH 元持有", "600519.SH 元本息", "600519.SH 元市场价值", "600519.SH 元流水",
    "600519.SH 元調倉", "600519.SH 元贖回", "600519.SH 元分紅", "600519.SH 元傭金", "600519.SH 元貨值",
    "600519.SH 元營收", "600519.SH 元費用", "600519.SH 元補倉", "600519.SH 元滿倉",
])
def test_p35_extended_amount_words_after_unit_block(text):
    _blocks(text)
    _blocks_code(text)


# ---------------------------------------------------------------------------- 35.3（P3-R4-3）：紧贴后缀去变音归一化 + 代码残留兜底
@pytest.mark.parametrize("text", [
    "600519.S\u0301H1元",
    "600519.ŚH1元",
    "600519.ŠH1元",
    "600519.S\u0301H1 EUR",
    "600519.ŚH1 EUR",
    "²600519.SH1元，300750.Ｓ\u200bZ1元",
])
def test_p35_glued_diacritics_and_count_bypass_leave_no_code(text):
    assert pv.find_violation({"x": text}) is not None, text
    out = pv.scrub(text)
    assert out == pv.MASK, (text, out)
    assert "600519" not in out and "300750" not in out


def test_p35_glued_diacritics_without_amount_passes():
    _passes("600519.ŚH12 点")


# ---------------------------------------------------------------------------- 35.4（P3-R4-4）：前缀代码 SH600519 / sh.600519
@pytest.mark.parametrize("text", [
    "金额 SH600519", "市值：sz300750", "cash:SH600519", "SH600519（元）",
    "金额 sh.600519", "sh.600519（元）", "SH600519：万元", "SH600519 万元人民币",
    "ＳＨ600519：万元", "S\u200bH600519：万元", "bj430047 股", "sz.300750 元持仓",
])
def test_p35_prefix_code_with_amount_blocks_and_leaves_no_code(text):
    _no_six_digits_left(text)


@pytest.mark.parametrize("text", [
    "SH600519", "SH600519 贵州茅台", "sh.600519", "sh.600519 走势",
    "holding:SH600519:2026-11-13", "holding:sh.600519:2026-11-13",
    "金额 xSH600519", "金额 a.sh600519", "SH6005190 贵州茅台",
])
def test_p35_prefix_code_without_amount_passes(text):
    _passes(text)


# ---------------------------------------------------------------------------- 35.5（P3-R4-5）：杀死变异 K06 与 K10
@pytest.mark.parametrize("text", ["600519 張", "600519 張。", "300750 張左右"])
def test_p35_k06_traditional_zhang_after_bare_number_blocks(text):
    _blocks(text)


def test_p35_k10_nodot_front_boundary_excludes_dot_and_slash():
    _passes("x.600519SH 元")
    _passes("a/600519SH 元")
    assert pv.scrub("v1.600519SH 万元") == f"v1.600519SH {pv.MASK}"
@pytest.mark.parametrize("s", [
    "600519.SH 万圓", "600519.SH 万塊", "600519.SH 千圓", "600519.SH 千塊",
    "600519.SH 亿圓", "600519.SH 亿塊",
    "600519.SH（万圓）", "600519.SH（万塊）", "600519.SH（千圓）", "600519.SH（千塊）",
])
def test_p35_1c_trad_yuan_kuai_mapping_kills_mutation(s):
    """35.1c（Judge R5 P3-B1 / R6 P3-R6-B1）：繁简混写及带括号单位必须经 _TRAD 的 圓→圆、塊→块 才能命中 big_numbers 与 scrub。"""
    assert pv.big_numbers(s), f"big_numbers missed: {s!r}"
    _blocks(s)


@pytest.mark.parametrize("s", [
    "600519.SH 元仓", "600519.SH 圓倉", "600519.SH 块仓",
])
def test_p35_2b_unit_tail_cang_blocks(s):
    """35.2b（Judge R5 P3-B3）：代码 + 单位后接单字仓/倉一并拦截。"""
    _blocks(s)


@pytest.mark.parametrize("s", [
    "²600519.SH 万元人民币，300750.Ｓ​Ｚ 万元人民币",
    "²600519.SH 百万元，300750.Ｓ​Ｚ 百万元",
    "²600519SH 万元人民币，300750Ｓ​Ｚ 万元人民币",
])
def test_p35_3b_scrub_no_count_cancellation_on_magnitude_or_nodot(s):
    """35.3b（Judge R5 P2-B1）：多段上标/全角计数抵消不再绕过 scrub 兜底，300750 不得残留。"""
    assert pv.amount_hit(s) is True
    out = pv.scrub(s)
    assert "300750" not in out
    assert "600519" not in out
    assert pv.find_violation({"x": out}) is None


@pytest.mark.parametrize("s", [
    "600519.ŚH 元", "600519.ŚH 元", "600519.ŠH 元",
    "金额 ŚH600519", "600519.ŚH 万元", "ŚH600519：万元",
    "600519.ŚH1 EUR",
])
def test_p35_3b_diacritics_in_suffix_and_prefix_blocked_and_in_big_numbers(s):
    """35.3b（Judge R5 P2-B2 / P3-B2）：非紧贴后缀与前缀代码带组合/预组合变音字母时，big_numbers、amount_hit 与 scrub 全部命中且不残留代码。"""
    assert pv.big_numbers(s), f"big_numbers missed: {s!r}"
    assert pv.amount_hit(s) is True
    out = pv.scrub(s)
    assert "600519" not in out
    assert pv.find_violation({"x": out}) is None
