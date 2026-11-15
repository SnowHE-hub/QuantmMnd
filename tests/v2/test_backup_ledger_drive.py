"""scripts/v2/backup_ledger_drive.sh：决策账本备份到 Google Drive。

用一个假的 rclone（把 gdrive:<路径> 映射到临时目录）和假的 verify 测脚本自己的逻辑：只读快照、校验不过不上传、sha256 核对、保留份数、
共享锁。真的 rclone 和真的 verify 在仓库外试跑过一次（见 docs/v2/ledger_drive_backup.md）。不碰生产账本，不碰网络。
"""
from __future__ import annotations

import fcntl
import hashlib
import os
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/v2/backup_ledger_drive.sh"
DAY = "2026-11-16"

FAKE_RCLONE = textwrap.dedent('''\
    #!/usr/bin/env python3
    """假的 rclone：remote:路径 映射到 $FAKE_REMOTE/路径。只实现脚本用到的子命令。"""
    import filecmp, hashlib, os, shutil, sys
    from pathlib import Path
    root = Path(os.environ["FAKE_REMOTE"])
    args = [a for a in sys.argv[1:] if a not in ("--log-level", "NOTICE", "--one-way")]
    with open(os.environ["FAKE_CALLS"], "a") as f:
        f.write(" ".join(sys.argv[1:]) + "\\n")
    def p(x):
        return root / x.split(":", 1)[1] if ":" in x and not x.startswith("/") else Path(x)
    def files(d):
        return sorted(str(q.relative_to(d)) for q in d.rglob("*") if q.is_file())
    cmd = args[0]
    if cmd == "copy":
        src, dst = p(args[1]), p(args[2])
        if os.environ.get("FAKE_COPY_FAIL"):
            sys.exit(1)
        for r in files(src):
            (dst / r).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src / r, dst / r)
            if os.environ.get("FAKE_CORRUPT") and r == "chain.jsonl" and str(dst).startswith(str(root)):
                (dst / r).chmod(0o644)
                (dst / r).write_bytes((dst / r).read_bytes() + b"x")
    elif cmd == "check":
        src, dst = p(args[1]), p(args[2])
        ok = all((dst / r).is_file() and filecmp.cmp(src / r, dst / r, shallow=False) for r in files(src))
        sys.exit(0 if ok or os.environ.get("FAKE_CHECK_LIES") else 1)
    elif cmd == "hashsum":
        d = p(args[2])
        if not os.environ.get("FAKE_NO_SHA"):
            for r in files(d):
                print(hashlib.sha256((d / r).read_bytes()).hexdigest() + "  " + r)
    elif cmd == "lsf":
        d = p(args[-1])
        for q in sorted(d.iterdir()) if d.is_dir() else []:
            if q.is_dir():
                print(q.name + "/")
    elif cmd == "purge":
        shutil.rmtree(p(args[1]))
    else:
        sys.exit(9)
''')


@pytest.fixture
def world(tmp_path):
    led = tmp_path / "ledger"
    (led / "replay_t052").mkdir(parents=True)
    (led / "index").mkdir()
    (led / "reports").mkdir()
    (led / "chain.jsonl").write_text('{"seq": 1}\n{"seq": 2}\n')
    (led / "chain.jsonl").chmod(0o444)
    (led / "head.json").write_text('{"seq": 2}')
    (led / "status.json").write_text('{"ok": true}')
    (led / "replay_t052/chain.jsonl").write_text('{"seq": 1}\n')
    (led / "index/k.json").write_text("{}")
    (led / "reports/m.json").write_text("{}")
    (led / ".lock").write_text("")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "rclone").write_text(FAKE_RCLONE)
    (bin_ / "rclone").chmod(0o755)
    (bin_ / "verify").write_text('#!/bin/bash\n[ -f "$1/chain.jsonl" ] || exit 7\necho "{\\"ok\\": true, \\"which\\": \\"$2\\"}"\n'
                                 'case "$2:$FAKE_VERIFY_FAIL" in main:main|replay:replay) echo "{\\"ok\\": false, \\"why\\": \\"hash mismatch at seq 2\\"}"; exit 4;; esac\n'
                                 'touch "$1/status.json"\n')                         # verify 会写所在目录：只能是副本
    (bin_ / "verify").chmod(0o755)
    remote = tmp_path / "remote"
    remote.mkdir()
    return tmp_path, led, remote


def _snap(led: Path) -> dict:
    return {str(p.relative_to(led)): (p.read_bytes(), p.stat().st_mtime_ns) for p in sorted(led.rglob("*")) if p.is_file()}


def _run(world, *args, **env) -> subprocess.CompletedProcess:
    tmp, led, remote = world
    e = {"PATH": os.environ["PATH"], "HOME": str(tmp / "home"), "QM_RCLONE": str(tmp / "bin/rclone"), "QM_BACKUP_VERIFY_CMD": str(tmp / "bin/verify"),
         "FAKE_REMOTE": str(remote), "FAKE_CALLS": str(tmp / "calls.txt"), "TMPDIR": str(tmp), **env}
    return subprocess.run(["bash", str(SCRIPT), "--ledger-dir", str(led), "--date", DAY, "--dest", "gdrive:cold/decision_ledger",
                           "--log", str(tmp / "backup.log"), *args], capture_output=True, text=True, env=e, timeout=120)


def _remote_files(remote: Path, day: str = DAY) -> dict:
    d = remote / "cold/decision_ledger" / day
    return {str(p.relative_to(d)): p.read_bytes() for p in sorted(d.rglob("*")) if p.is_file()}


def test_backup_copies_the_four_items_read_only_and_checks_sha256(world):
    tmp, led, remote = world
    before = _snap(led)
    r = _run(world)
    assert r.returncode == 0, r.stderr
    got = _remote_files(remote)
    assert sorted(got) == ["chain.jsonl", "head.json", "replay_t052/chain.jsonl", "status.json"]          # index/、reports/、.lock 不备份
    for k, v in got.items():
        assert v == (led / k).read_bytes()
    assert _snap(led) == before                                                              # 生产目录一个字节、一个时间戳都没变
    assert "sha256 核对通过：4 个文件" in r.stderr and hashlib.sha256((led / "chain.jsonl").read_bytes()).hexdigest() in r.stderr
    assert not list(tmp.glob("qm_ledger_backup.*"))                                         # 临时目录删掉了
    log = (tmp / "backup.log").read_text(encoding="utf-8")
    assert "完成：gdrive:cold/decision_ledger/2026-11-16" in log


@pytest.mark.parametrize("which", ["main", "replay"])
def test_verify_failure_uploads_nothing_and_keeps_old_backups(world, which):
    tmp, led, remote = world
    old = remote / "cold/decision_ledger/2026-11-13"
    old.mkdir(parents=True)
    (old / "chain.jsonl").write_text("old")
    r = _run(world, FAKE_VERIFY_FAIL=which)
    assert r.returncode == 3
    assert "链校验没过" in r.stderr and "hash mismatch at seq 2" in (tmp / "backup.log").read_text(encoding="utf-8")       # 日志写明原因
    assert not (remote / "cold/decision_ledger" / DAY).exists()
    assert (old / "chain.jsonl").read_text() == "old"
    assert "copy" not in (tmp / "calls.txt").read_text() if (tmp / "calls.txt").exists() else True


def test_sha256_mismatch_fails_and_does_not_prune(world):
    tmp, led, remote = world
    for d in ("2026-11-01", "2026-11-02"):
        (remote / "cold/decision_ledger" / d).mkdir(parents=True)
    r = _run(world, "--keep", "1", FAKE_CORRUPT="1", FAKE_CHECK_LIES="1")
    assert r.returncode == 4 and "sha256 对不上" in r.stderr
    assert (remote / "cold/decision_ledger/2026-11-01").exists() and (remote / "cold/decision_ledger/2026-11-02").exists()


def test_rclone_check_failure_is_exit_4(world):
    r = _run(world, FAKE_CORRUPT="1")
    assert r.returncode == 4 and "rclone check" in r.stderr


def test_missing_remote_sha256_falls_back_to_downloading(world):
    r = _run(world, FAKE_NO_SHA="1")
    assert r.returncode == 0 and "下载回来比对" in r.stderr


def test_keeps_only_the_newest_dated_backups(world):
    tmp, led, remote = world
    base = remote / "cold/decision_ledger"
    for d in ("2026-11-09", "2026-11-10", "2026-11-11", "2026-11-12", "2026-11-13"):
        (base / d).mkdir(parents=True)
        (base / d / "chain.jsonl").write_text(d)
    (base / "notes").mkdir()
    r = _run(world, "--keep", "3")
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in base.iterdir()) == ["2026-11-12", "2026-11-13", DAY, "notes"]          # 只删日期目录里最旧的
    assert "删掉旧备份 gdrive:cold/decision_ledger/2026-11-09" in r.stderr


def test_waits_for_the_ledger_lock_and_gives_up_without_uploading(world):
    tmp, led, remote = world
    with open(led / ".lock", "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)                                                         # 写入方正拿着锁
        r = _run(world, QM_BACKUP_LOCK_WAIT="1")
    assert r.returncode == 4 and "共享锁" in r.stderr
    assert not (remote / "cold/decision_ledger" / DAY).exists()


@pytest.mark.parametrize("args", [("--date", "16-11-2026"), ("--keep", "0"), ("--dest", "gdrive:cold/"), ("--dest", "nocolon"), ("--bogus", "x")])
def test_bad_arguments_exit_2(world, args):
    r = _run(world, *args)
    assert r.returncode == 2


def test_missing_rclone_or_ledger_exit_2(world):
    tmp, led, remote = world
    assert _run(world, QM_RCLONE=str(tmp / "nope")).returncode == 2
    shutil.rmtree(led)
    led.mkdir()
    assert _run(world).returncode == 2


def test_script_never_shows_rclone_config_or_debug_output():
    s = SCRIPT.read_text(encoding="utf-8")
    code = "\n".join(ln for ln in s.splitlines() if not ln.lstrip().startswith("#"))
    for bad in ("config show", "config dump", "rclone.conf", "--dump", " -vv", "--log-level DEBUG", "--log-level INFO", "set -x"):
        assert bad not in code, bad
    assert '"$RCLONE" --log-level NOTICE "$@"' in code
