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
        to_remote = str(dst).startswith(str(root))
        if os.environ.get("FAKE_COPY_FAIL"):
            sys.exit(1)
        for i, r in enumerate(files(src)):
            if to_remote and i >= 1 and os.environ.get("FAKE_QUOTA"):          # 传了第一个文件之后配额满（Judge B3）
                print("storageQuotaExceeded", file=sys.stderr)
                sys.exit(7)
            if to_remote and i == 1 and os.environ.get("FAKE_COPY_SLEEP"):    # 传到一半停一会儿：给并发测试用
                import time
                time.sleep(float(os.environ["FAKE_COPY_SLEEP"]))
            (dst / r).parent.mkdir(parents=True, exist_ok=True)
            if (dst / r).exists():
                (dst / r).chmod(0o644)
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
        if "-R" in args:
            for r in files(d) if d.is_dir() else []:
                print(r)
        else:
            for q in sorted(d.iterdir()) if d.is_dir() else []:
                if q.is_dir():
                    print(q.name + "/")
    elif cmd == "copyto":
        if os.environ.get("FAKE_COPYTO_FAIL"):
            sys.exit(1)
        dst = p(args[2])
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p(args[1]), dst)
    elif cmd == "cat":
        f = p(args[1])
        if not f.is_file() or os.environ.get("FAKE_CAT_FAIL"):
            sys.exit(3)
        sys.stdout.buffer.write(f.read_bytes())
    elif cmd == "purge":
        shutil.rmtree(p(args[1]))
    elif cmd == "deletefile":                                                   # 真的 rclone：文件不存在是退出码 4
        f = p(args[1])
        if os.environ.get("FAKE_DELETEFILE_FAIL"):
            sys.exit(1)
        if not f.is_file():
            sys.exit(4)
        f.unlink()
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


def _env(world, **env) -> dict:
    tmp, led, remote = world
    return {"PATH": os.environ["PATH"], "HOME": str(tmp / "home"), "QM_RCLONE": str(tmp / "bin/rclone"), "QM_BACKUP_VERIFY_CMD": str(tmp / "bin/verify"),
            "FAKE_REMOTE": str(remote), "FAKE_CALLS": str(tmp / "calls.txt"), "TMPDIR": str(tmp), **env}


def _argv(world, *args) -> list:
    tmp, led, remote = world
    return ["bash", str(SCRIPT), "--ledger-dir", str(led), "--date", DAY, "--dest", "gdrive:cold/decision_ledger", "--log", str(tmp / "backup.log"), *args]


def _run(world, *args, **env) -> subprocess.CompletedProcess:
    return subprocess.run(_argv(world, *args), capture_output=True, text=True, env=_env(world, **env), timeout=120)


def _remote_files(remote: Path, day: str = DAY) -> dict:
    d = remote / "cold/decision_ledger" / day
    return {str(p.relative_to(d)): p.read_bytes() for p in sorted(d.rglob("*")) if p.is_file()}


def test_backup_copies_the_four_items_read_only_and_checks_sha256(world):
    tmp, led, remote = world
    before = _snap(led)
    r = _run(world)
    assert r.returncode == 0, r.stderr
    got = _remote_files(remote)
    assert sorted(got) == ["OK", "chain.jsonl", "head.json", "replay_t052/chain.jsonl", "status.json"]    # index/、reports/、.lock 不备份；OK 是记号
    for k, v in got.items():
        if k != "OK":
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
        (base / d / "chain.jsonl").write_text('{"seq": 1}\n')                                  # 更早的备份：链是现在的前缀
        (base / d / "OK").write_text(_ok_text(b'{"seq": 1}\n'))
    (base / "notes").mkdir()
    (base / "2026-13-45").mkdir()                                                            # 名字不是合法日期：不计数、不删
    (base / "2026-13-45" / "x").write_text("x")
    r = _run(world, "--keep", "3")
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in base.iterdir()) == ["2026-11-12", "2026-11-13", DAY, "2026-13-45", "notes"]   # 只删合法日期目录里最旧的
    assert "删掉旧备份 gdrive:cold/decision_ledger/2026-11-09" in r.stderr


def test_waits_for_the_ledger_lock_and_gives_up_without_uploading(world):
    tmp, led, remote = world
    with open(led / ".lock", "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)                                                         # 写入方正拿着锁
        r = _run(world, QM_BACKUP_LOCK_WAIT="1")
    assert r.returncode == 4 and "共享锁" in r.stderr
    assert not (remote / "cold/decision_ledger" / DAY).exists()


@pytest.mark.parametrize("args", [("--date", "16-11-2026"), ("--date", "2026-02-30"), ("--keep", "0"), ("--dest", "gdrive:cold/"), ("--dest", "nocolon"),
                                  ("--dest", "gdrive:."), ("--dest", "gdrive:./x"), ("--dest", "gdrive:a/../b"), ("--dest", "gdrive:a/.."), ("--bogus", "x")])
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


# ---------------------------------------------------------------------------- Judge 复核之后（P2-1、P2-2、P3）
def _ok_text(content: bytes) -> str:
    """和脚本写的 OK 记号同一个格式：记着链的行数和 sha256。"""
    n = content.count(b"\n")
    return f"sha256_ok 2026-11-01T13:00:00+11:00 chain_lines {n} chain_sha256 {hashlib.sha256(content).hexdigest()}\n"


def _prev(remote: Path, day: str, content: bytes | None, ok: bool = True) -> Path:
    """一份已有备份；ok=False 是没有 OK 记号的残缺目录。content=None 时没有 chain.jsonl（带 OK 时 OK 记的是空链的 sha256）。"""
    d = remote / "cold/decision_ledger" / day
    d.mkdir(parents=True)
    if content is not None:
        (d / "chain.jsonl").write_bytes(content)
    if ok:
        (d / "OK").write_text(_ok_text(content or b""))
    return d


@pytest.mark.parametrize(("content", "why"), [(b'{"seq": 1}\n{"seq": 2}\n{"seq": 3}\n', "短"), (b'{"seq": 9}\n', "前缀")])
def test_monotonic_check_blocks_pruning_when_the_new_chain_is_shorter_or_rewritten(world, content, why):
    """P2-2：一份合法但更短（或前面被改写）的链也能过 verify；这时不清理，退出码 6，好的旧备份都留着。"""
    tmp, led, remote = world
    olds = [_prev(remote, d, b'{"seq": 1}\n') for d in ("2026-11-01", "2026-11-02")]
    _prev(remote, "2026-11-13", content)
    r = _run(world, "--keep", "1")
    assert r.returncode == 6 and "单调性不满足" in r.stderr and why in r.stderr
    assert all(d.exists() for d in olds) and (remote / "cold/decision_ledger/2026-11-13").exists()
    assert "单调性不满足" in (tmp / "backup.log").read_text(encoding="utf-8")
    assert _hold(tmp).is_file() and why in _hold(tmp).read_text(encoding="utf-8")


def test_monotonic_check_passes_for_an_equal_or_longer_chain_with_the_same_prefix(world):
    tmp, led, remote = world
    _prev(remote, "2026-11-12", b'{"seq": 1}\n')
    _prev(remote, "2026-11-13", b'{"seq": 1}\n{"seq": 2}\n')                                   # 和现在一样长
    r = _run(world, "--keep", "2")
    assert r.returncode == 0, r.stderr
    assert "单调性通过：当前链是上一份 2026-11-13 的延续" in r.stderr
    assert sorted(p.name for p in (remote / "cold/decision_ledger").iterdir()) == ["2026-11-13", DAY]


@pytest.mark.parametrize("how", ["network", "empty"])
def test_unreadable_previous_chain_is_exit_6_without_hold_and_recovers(world, how):
    """P2 (a)：读不到（网络、空文件）只让当天退出码 6、不清理，不写 HOLD；读得到之后自动恢复。
    带 OK 但链被删了的目录（原来的 "missing"）第三次复核后改成写 HOLD，见 test_ok_that_does_not_match_its_chain_*。"""
    tmp, led, remote = world
    _prev(remote, "2026-11-01", b'{"seq": 1}\n')
    _prev(remote, "2026-11-13", b"" if how == "empty" else b'{"seq": 1}\n')
    r = _run(world, "--keep", "1", **({"FAKE_CAT_FAIL": "1"} if how == "network" else {}))
    assert r.returncode == 6 and "也不写 HOLD" in r.stderr and not _hold(tmp).exists()
    assert (remote / "cold/decision_ledger/2026-11-01").exists()
    assert _state(tmp)["hold"] is False and _state(tmp)["exit_code"] == 6
    if how == "network":                                                                      # 第二天网络好了：照常清理
        r = _run(world, "--keep", "1", "--date", "2026-11-17")
        assert r.returncode == 0, r.stderr
        assert sorted(p.name for p in (remote / "cold/decision_ledger").iterdir()) == ["2026-11-17"]


def test_verify_runs_on_a_copy_not_on_the_ledger_or_the_snapshot(world):
    """P2-1：用假的 QM_PY 记下 verify 收到的 QM_DECISION_LEDGER_DIR 和工作目录。"""
    tmp, led, remote = world
    rec = tmp / "py_calls.txt"
    (tmp / "bin/py").write_text('#!/bin/bash\necho "dir=$QM_DECISION_LEDGER_DIR cwd=$PWD args=$*" >> ' + str(rec) + '\necho "{}"\n')
    (tmp / "bin/py").chmod(0o755)
    code = tmp / "code"
    code.mkdir()
    r = _run(world, "--code-dir", str(code), QM_BACKUP_VERIFY_CMD="", QM_PY=str(tmp / "bin/py"))
    assert r.returncode == 0, r.stderr
    calls = rec.read_text().splitlines()
    assert len(calls) == 2 and "--replay-chain verify" in calls[1] and calls[0].endswith("-m quantmind.v2.decision_ledger verify")
    for c in calls:
        d = c.split()[0].removeprefix("dir=")
        assert d.endswith("/verify") and d.startswith(str(tmp) + "/qm_ledger_backup.") and str(led) not in d and "/snap" not in d
        assert f"cwd={code}" in c


def test_e2e_real_verify_on_a_production_shaped_ledger_leaves_it_byte_identical(tmp_path):
    """回归：真的 verify（这个检出的代码）、生产形状的临时账本（含 status.json）。生产目录全部文件的字节和 mtime 都不变；
    把 verify 改成在生产目录上跑（变异），status.json 会被重写，这条测试就失败。"""
    if not Path("/home/lenovo/projects/quantmind/data/lake/trade_cal_sse_future.parquet").is_file():
        pytest.skip("verify 读交易日历：这台机器没有 lake")
    from test_mobile_export import make_world
    paths = make_world(tmp_path)
    led = paths.ledger_dir if hasattr(paths, "ledger_dir") else tmp_path / "prod/line_a_v2/v2/decision_ledger"
    assert (led / "chain.jsonl").is_file() and (led / "status.json").is_file()
    (led / ".lock").touch()
    before = _snap(led)
    remote = tmp_path / "remote"
    remote.mkdir()
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "rclone").write_text(FAKE_RCLONE)
    (bin_ / "rclone").chmod(0o755)
    import sys
    e = {"PATH": os.environ["PATH"], "HOME": str(tmp_path / "home"), "QM_RCLONE": str(bin_ / "rclone"), "QM_PY": sys.executable,
         "FAKE_REMOTE": str(remote), "FAKE_CALLS": str(tmp_path / "calls.txt"), "TMPDIR": str(tmp_path)}
    r = subprocess.run(["bash", str(SCRIPT), "--ledger-dir", str(led), "--date", DAY, "--dest", "gdrive:cold/decision_ledger", "--code-dir", str(REPO),
                        "--log", str(tmp_path / "backup.log")], capture_output=True, text=True, env=e, timeout=300)
    assert r.returncode == 0, r.stderr
    assert "verify（main）通过" in r.stderr
    assert _snap(led) == before                                                               # status.json 和全部文件：字节、mtime 都不变
    got = _remote_files(remote)
    assert got["status.json"] == (led / "status.json").read_bytes() and got["chain.jsonl"] == (led / "chain.jsonl").read_bytes()


# ---------------------------------------------------------------------------- Judge 复核 C-B1：HOLD 一直生效、删每一份之前都查延续
def _hold(tmp: Path) -> Path:
    return tmp / "home/.local/state/qm-ledger-backup/HOLD"


def _state(tmp: Path) -> dict:
    import json
    return json.loads((tmp / "home/.local/state/qm-ledger-backup/status.json").read_text(encoding="utf-8"))


def _lines(n: int) -> bytes:
    return b"".join(b'{"seq": %d}\n' % i for i in range(1, n + 1))


def test_judge_b_mono_three_days_of_rollback_lose_no_good_backup(world):
    """Judge 的 b_mono 第 14 项：Drive 上 5 份好备份（61–65 行），生产链被回滚到 30 行，--keep 3，连跑 3 天。
    原来第 2 天拿“已经回滚的那份”当基准，比较通过，删掉 4 份好备份。现在 3 天都退出码 6，一份好备份都不丢，每天照常上传。"""
    tmp, led, remote = world
    base = remote / "cold/decision_ledger"
    good = {f"2026-10-0{d}": _lines(60 + d) for d in range(1, 6)}
    for day, content in good.items():
        _prev(remote, day, content)
    (led / "chain.jsonl").chmod(0o644)
    (led / "chain.jsonl").write_bytes(_lines(30))
    for day in ("2026-11-16", "2026-11-17", "2026-11-18"):
        r = _run(world, "--keep", "3", "--date", day)
        assert r.returncode == 6, (day, r.stderr)
        for g, content in good.items():
            assert (base / g / "chain.jsonl").read_bytes() == content, (day, g)
        assert (base / day / "chain.jsonl").read_bytes() == _lines(30)                       # 照常上传
        st = _state(tmp)
        assert st["exit_code"] == 6 and st["hold"] is True and st["pruned"] == [] and st["uploaded"].endswith(day)
    assert "2026-10-05" in st["hold_reason"] and _hold(tmp).is_file()


def test_hold_persists_until_removed_and_even_then_only_continuations_are_deleted(world):
    tmp, led, remote = world
    base = remote / "cold/decision_ledger"
    _prev(remote, "2026-11-01", _lines(5))                                                   # 好备份：比现在的链（2 行）长
    r = _run(world, "--keep", "1", "--date", "2026-11-14")
    assert r.returncode == 6 and _hold(tmp).is_file()
    r = _run(world, "--keep", "1", "--date", "2026-11-15")                                  # 上一份（11-14）是延续，但 HOLD 还在
    assert r.returncode == 6 and "HOLD 标记还在" in r.stderr
    assert sorted(p.name for p in base.iterdir()) == ["2026-11-01", "2026-11-14", "2026-11-15"]
    _hold(tmp).unlink()                                                                       # 站长确认之后删掉标记
    r = _run(world, "--keep", "1", "--date", "2026-11-16")
    assert r.returncode == 6 and "旧备份 2026-11-01 不能删" in r.stderr and _hold(tmp).is_file()   # 11-01 不是现在这条链的前身：还是不删
    assert (base / "2026-11-01").exists()
    shutil.rmtree(base / "2026-11-01")                                                        # 站长把那份好备份挪走之后
    _hold(tmp).unlink()
    r = _run(world, "--keep", "1", "--date", "2026-11-17")
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in base.iterdir()) == ["2026-11-17"]
    st = _state(tmp)
    assert st["exit_code"] == 0 and st["hold"] is False and st["pruned"] == ["2026-11-14", "2026-11-15", "2026-11-16"]


def test_empty_previous_chain_counts_as_unreadable(world):
    """P3：上一份的链是空文件时按“读不到”处理。"""
    tmp, led, remote = world
    _prev(remote, "2026-11-01", _lines(1))
    _prev(remote, "2026-11-13", b"")
    r = _run(world, "--keep", "1")
    assert r.returncode == 6 and "空文件" in r.stderr and (remote / "cold/decision_ledger/2026-11-01").exists() and not _hold(tmp).exists()


def test_older_backup_that_is_not_a_prefix_is_never_deleted(world):
    """上一份是延续，但更早的某一份和现在的链对不上（例如更早被回滚过）：那一份不删，写 HOLD。"""
    tmp, led, remote = world
    _prev(remote, "2026-11-01", b'{"seq": 7}\n')
    _prev(remote, "2026-11-13", _lines(1))
    r = _run(world, "--keep", "1")
    assert r.returncode == 6 and "旧备份 2026-11-01 不能删" in r.stderr and _hold(tmp).is_file()
    assert (remote / "cold/decision_ledger/2026-11-01").exists()


def test_status_file_for_health_summary(world):
    tmp, led, remote = world
    r = _run(world)
    assert r.returncode == 0
    st = _state(tmp)
    assert set(st) == {"run_at", "date", "dest", "exit_code", "uploaded", "pruned", "hold", "hold_since", "hold_reason"}
    assert st["exit_code"] == 0 and st["hold"] is False and st["date"] == DAY and st["dest"] == "gdrive:cold/decision_ledger"
    r = _run(world, QM_BACKUP_VERIFY_CMD=str(tmp / "nope"))                                 # verify 跑不起来：退出码 3，状态文件也记下
    assert r.returncode == 3 and _state(tmp)["exit_code"] == 3 and _state(tmp)["uploaded"] == ""


# ---------------------------------------------------------------------------- 第二次复核 P2：OK 记号、残缺目录、读不到不写 HOLD、控制字符
def test_ok_marker_is_written_after_sha256_and_only_then(world):
    tmp, led, remote = world
    r = _run(world)
    assert r.returncode == 0
    ok = (remote / "cold/decision_ledger" / DAY / "OK").read_text()
    assert ok.startswith("sha256_ok ") and "chain_lines 2" in ok and hashlib.sha256((led / "chain.jsonl").read_bytes()).hexdigest() in ok
    shutil.rmtree(remote / "cold/decision_ledger" / DAY)
    r = _run(world, FAKE_CORRUPT="1", FAKE_CHECK_LIES="1")                                   # sha256 对不上：不写记号
    assert r.returncode == 4 and not (remote / "cold/decision_ledger" / DAY / "OK").exists()
    shutil.rmtree(remote / "cold/decision_ledger" / DAY)
    r = _run(world, FAKE_COPYTO_FAIL="1")                                                     # 记号写不上：退出码 4，不当作有效备份
    assert r.returncode == 4 and not (remote / "cold/decision_ledger" / DAY / "OK").exists()


def test_partial_dirs_are_not_the_previous_backup_and_are_purged_after_a_day(world):
    """P2 (b)：没有 OK 记号的残缺目录（上传失败、只传了一半）不当作上一份、不触发 HOLD；超过 1 天的清掉并写日志。"""
    tmp, led, remote = world
    base = remote / "cold/decision_ledger"
    _prev(remote, "2026-11-12", b'{"seq": 1}\n')                                              # 有效的上一份
    _prev(remote, "2026-11-13", b'{"seq": 9}\n', ok=False)                                   # 只传了一半：链也对不上
    _prev(remote, "2026-11-14", None, ok=False)                                               # 目录建了、文件没传
    _prev(remote, "2026-11-15", b'{"seq": 1}', ok=False)                                     # 昨天的残缺目录：留着
    r = _run(world, "--keep", "5")
    assert r.returncode == 0, r.stderr
    assert "单调性通过：当前链是上一份 2026-11-12 的延续" in r.stderr and not _hold(tmp).exists()
    assert sorted(p.name for p in base.iterdir()) == ["2026-11-12", "2026-11-15", DAY]
    log = (tmp / "backup.log").read_text(encoding="utf-8")
    assert "删掉残缺目录 gdrive:cold/decision_ledger/2026-11-13" in log and "删掉残缺目录 gdrive:cold/decision_ledger/2026-11-14" in log
    assert "残缺目录 gdrive:cold/decision_ledger/2026-11-15：没有 OK 记号" in log


def test_partial_dirs_do_not_count_toward_keep(world):
    tmp, led, remote = world
    base = remote / "cold/decision_ledger"
    for d in ("2026-11-11", "2026-11-12"):
        _prev(remote, d, b'{"seq": 1}\n')
    _prev(remote, "2026-11-15", b'{"seq": 1}\n', ok=False)
    r = _run(world, "--keep", "2")
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in base.iterdir()) == ["2026-11-12", "2026-11-15", DAY]       # 有效的两份：11-12 和今天；11-15 不占名额


def test_status_json_escapes_control_characters(world):
    """P3：HOLD 的原因里有制表符、换行、引号时，status.json 仍然是合法 JSON，原文保留。"""
    tmp, led, remote = world
    state = tmp / "home/.local/state/qm-ledger-backup"
    state.mkdir(parents=True)
    (state / "HOLD").write_text('since=x\nreason=a\tb "c" \\ d\x01e\n')
    r = _run(world)
    assert r.returncode == 6
    st = _state(tmp)
    assert st["hold"] is True and st["hold_reason"] == 'a\tb "c" \\ de'


# ---------------------------------------------------------------------------- 第三次复核 P3：OK 记号绕过、单实例锁、文档措辞
def _set_chain(led: Path, n: int) -> None:
    (led / "chain.jsonl").chmod(0o644)
    (led / "chain.jsonl").write_bytes(_lines(n))


def _calls(tmp: Path) -> list:
    p = tmp / "calls.txt"
    return p.read_text().splitlines() if p.exists() else []


def _state_dir(tmp: Path) -> Path:
    return tmp / "home/.local/state/qm-ledger-backup"


def test_judge_b3_same_day_rerun_failing_midway_leaves_no_ok_marker(world):
    """P3-1：同一天重跑，第二次传了 chain.jsonl 之后配额满。原来目录里还留着第一次的 OK（链是新的、head.json 是旧的）；
    现在上传前先撤掉当天的 OK，这个拼起来的目录没有 OK：第二天不当作上一份，第三天清掉。"""
    tmp, led, remote = world
    base = remote / "cold/decision_ledger"
    _prev(remote, "2026-11-10", _lines(1))
    r = _run(world)
    assert r.returncode == 0, r.stderr
    assert (base / DAY / "OK").is_file() and "同一天重跑" not in r.stderr                    # 第一次：没有旧 OK，deletefile 报“不存在”
    _set_chain(led, 5)
    (led / "head.json").write_text('{"seq": 5}')
    n_calls = len(_calls(tmp))
    r = _run(world, FAKE_QUOTA="1")
    assert r.returncode == 4, r.stderr
    assert "同一天重跑：先撤掉当天旧的 OK 记号" in r.stderr
    d = base / DAY
    assert not (d / "OK").exists()
    assert (d / "chain.jsonl").read_bytes() == _lines(5) and (d / "head.json").read_text() == '{"seq": 2}'   # 拼起来的目录：没有 OK
    calls = _calls(tmp)[n_calls:]
    i_del = next(i for i, c in enumerate(calls) if " deletefile " in c)
    i_copy = next(i for i, c in enumerate(calls) if " copy " in c)
    assert i_del < i_copy and calls[i_del].endswith(f"gdrive:cold/decision_ledger/{DAY}/OK")
    _set_chain(led, 6)
    r = _run(world, "--date", "2026-11-17")
    assert r.returncode == 0, r.stderr
    assert "单调性通过：当前链是上一份 2026-11-10 的延续" in r.stderr and not _hold(tmp).exists()
    assert f"残缺目录 gdrive:cold/decision_ledger/{DAY}：没有 OK 记号" in r.stderr and d.exists()
    _set_chain(led, 7)
    r = _run(world, "--date", "2026-11-18")
    assert r.returncode == 0, r.stderr
    assert f"删掉残缺目录 gdrive:cold/decision_ledger/{DAY}" in r.stderr and not d.exists()
    assert "单调性通过：当前链是上一份 2026-11-17 的延续" in r.stderr


def test_same_day_rerun_that_succeeds_rewrites_the_ok_marker(world):
    tmp, led, remote = world
    assert _run(world).returncode == 0
    _set_chain(led, 3)
    r = _run(world)
    assert r.returncode == 0, r.stderr
    assert "同一天重跑：先撤掉当天旧的 OK 记号" in r.stderr
    ok = (remote / "cold/decision_ledger" / DAY / "OK").read_text()
    assert ok.endswith(f"chain_sha256 {hashlib.sha256(_lines(3)).hexdigest()}\n") and "chain_lines 3" in ok


def test_ok_marker_that_cannot_be_withdrawn_means_no_upload(world):
    tmp, led, remote = world
    assert _run(world).returncode == 0
    before = _remote_files(remote)
    _set_chain(led, 3)
    n_calls = len(_calls(tmp))
    r = _run(world, FAKE_DELETEFILE_FAIL="1")
    assert r.returncode == 4 and "撤不掉当天旧的 OK 记号" in r.stderr and "没有上传" in r.stderr
    assert _remote_files(remote) == before                                                    # 当天那份旧备份和它的 OK 原样
    assert not any(" copy " in c or " copyto " in c for c in _calls(tmp)[n_calls:])


def test_verify_failure_keeps_the_days_earlier_ok_marker(world):
    """撤 OK 放在校验之后：校验没过时什么都不传、什么都不撤，当天先前那份好备份照样有效。"""
    tmp, led, remote = world
    assert _run(world).returncode == 0
    before = _remote_files(remote)
    n_calls = len(_calls(tmp))
    r = _run(world, FAKE_VERIFY_FAIL="main")
    assert r.returncode == 3
    assert _remote_files(remote) == before and not _calls(tmp)[n_calls:]


@pytest.mark.parametrize("nosha", [False, True], ids=["drive_sha", "download"])
@pytest.mark.parametrize("how", ["sha_differs", "chain_deleted", "no_sha_in_ok"])
def test_ok_that_does_not_match_its_chain_is_not_a_backup_and_holds(world, how, nosha):
    """P3-1：OK 记的 chain_sha256 和目录里实际的链对不上（链被换、被删（Judge B1）、OK 里没有 sha256）：不是有效备份，
    不当作上一份、不占名额、不删；写 HOLD，退出码 6，连跑几天结果一样。HOLD 在时有效备份一份都不删，残缺目录照常清理。
    站长挪走那个目录、删掉 HOLD 之后照常清理。"""
    tmp, led, remote = world
    base = remote / "cold/decision_ledger"
    _prev(remote, "2026-11-01", _lines(1))                                                  # 有效，最旧
    _prev(remote, "2026-11-05", None, ok=False)                                              # 很旧的残缺目录
    bad = _prev(remote, "2026-11-13", _lines(2))                                             # 本来会是“上一份”
    if how == "sha_differs":
        (bad / "chain.jsonl").write_bytes(_lines(1))
    elif how == "chain_deleted":
        (bad / "chain.jsonl").unlink()
    else:
        (bad / "OK").write_text("sha256_ok\n")
    want = {"sha_differs": "目录里实际是", "chain_deleted": "目录里没有 chain.jsonl", "no_sha_in_ok": "没有 chain_sha256"}[how]
    extra = {"FAKE_NO_SHA": "1"} if nosha else {}
    for i, day in enumerate(("2026-11-16", "2026-11-17", "2026-11-18")):
        r = _run(world, "--keep", "1", "--date", day, **extra)
        assert r.returncode == 6, (day, r.stderr)
        assert "OK 记号和目录里的 chain.jsonl 对不上" in r.stderr and want in r.stderr and "2026-11-13 不是有效备份" in r.stderr
        assert "上一份 2026-11-13" not in r.stderr
        assert "单调性通过：当前链是上一份 " + ("2026-11-01" if i == 0 else f"2026-11-{15 + i}") in r.stderr
        assert (base / "2026-11-01").exists() and bad.exists()                               # 有效备份、对不上的目录都不删
        assert "HOLD 标记还在" in r.stderr
        st = _state(tmp)
        assert st["exit_code"] == 6 and st["hold"] is True and st["pruned"] == [] and "2026-11-13" in st["hold_reason"] and want in st["hold_reason"]
        assert not (base / "2026-11-05").exists()                                            # 残缺目录照常清理
    assert "删掉残缺目录 gdrive:cold/decision_ledger/2026-11-05" in (tmp / "backup.log").read_text(encoding="utf-8")
    shutil.rmtree(bad)                                                                        # 站长看过、挪走之后
    _hold(tmp).unlink()
    r = _run(world, "--keep", "1", "--date", "2026-11-19", **extra)
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in base.iterdir()) == ["2026-11-19"]
    assert "现在有 1 份有效备份" in r.stderr


def test_ok_markers_are_checked_by_downloading_when_drive_gives_no_sha256(world):
    tmp, led, remote = world
    for d, n in (("2026-11-12", 1), ("2026-11-13", 2)):
        _prev(remote, d, _lines(n))
    r = _run(world, "--keep", "1", FAKE_NO_SHA="1")
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in (remote / "cold/decision_ledger").iterdir()) == [DAY]
    calls = _calls(tmp)
    assert any(c.endswith("cat gdrive:cold/decision_ledger/2026-11-12/OK") for c in calls)
    assert any(c.endswith("cat gdrive:cold/decision_ledger/2026-11-12/chain.jsonl") for c in calls)


def test_second_instance_exits_7_without_touching_drive(world):
    """P3-2：单实例锁。别人拿着锁：退出码 7、日志写明，没有任何 rclone 调用，Drive 上什么都没变，status.json 不写。"""
    tmp, led, remote = world
    base = remote / "cold/decision_ledger"
    _prev(remote, "2026-11-01", None, ok=False)                                              # 很旧的残缺目录：动了 Drive 就会被删
    sd = _state_dir(tmp)
    sd.mkdir(parents=True)
    with open(sd / "run.lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        r = _run(world)
    assert r.returncode == 7 and "另一个备份实例正在运行" in r.stderr
    assert "另一个备份实例正在运行" in (tmp / "backup.log").read_text(encoding="utf-8")
    assert _calls(tmp) == [] and sorted(p.name for p in base.iterdir()) == ["2026-11-01"]
    assert not (sd / "status.json").exists()
    r = _run(world)                                                                           # 锁放掉之后照常
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in base.iterdir()) == [DAY]


def test_judge_c2_two_instances_at_once_the_later_one_exits_7_and_deletes_nothing(world):
    """Judge C2：一个实例正在上传 2026-11-15（还没写 OK），另一个 --date 2026-11-17 的实例启动。原来后者把前者的目录当残缺目录删掉；
    现在后者拿不到锁，退出码 7，前者正常完成。"""
    import time
    tmp, led, remote = world
    base = remote / "cold/decision_ledger"
    _prev(remote, "2026-11-10", _lines(1))
    a = subprocess.Popen(_argv(world, "--date", "2026-11-15"), env=_env(world, FAKE_COPY_SLEEP="4"),
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.time() + 60
        while not (base / "2026-11-15/chain.jsonl").exists():
            assert a.poll() is None and time.time() < deadline, "第一个实例没有开始上传"
            time.sleep(0.05)
        assert not (base / "2026-11-15/OK").exists()                                         # 正在上传
        r = _run(world, "--date", "2026-11-17")
        assert r.returncode == 7 and "另一个备份实例正在运行" in r.stderr
        assert (base / "2026-11-15").exists() and not (base / "2026-11-17").exists()
        out, err = a.communicate(timeout=120)
    finally:
        if a.poll() is None:
            a.kill()
    assert a.returncode == 0, err
    assert (base / "2026-11-15/OK").is_file()


def test_docs_and_script_say_valid_backups_are_kept_under_hold():
    """P3-3：HOLD 在时一份有效备份都不删（残缺目录照常清理）。"""
    doc = (REPO / "docs/v2/ledger_drive_backup.md").read_text(encoding="utf-8").split("\n## 7. ")[0]   # 第 7 节是预登记，引用了旧措辞
    s = SCRIPT.read_text(encoding="utf-8")
    for text in (doc, s):
        assert "一份旧备份都不删" not in text
        assert "一份有效备份都不删（残缺目录照常清理）" in text

