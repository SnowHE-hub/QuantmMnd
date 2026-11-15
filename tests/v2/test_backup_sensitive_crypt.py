"""scripts/v2/backup_sensitive_crypt.sh：盐、用户链、个人映射、持仓库经 rclone crypt 远端加密备份（D8）。

全部用合成的临时目录：HOME、状态目录、日志、快照目录都在 tmp_path 里，四类数据是假的。不打开、不列出、不创建
~/.local/share/quantmind/personal/，不碰生产账本，不联网。假 rclone 认识 listremotes --long，按远端类型存文件：
crypt 类型存的是变换过的字节（模拟加密），所以测试可以断言“Drive 上”看不到明文。
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import textwrap
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/v2/backup_sensitive_crypt.sh"
DAY = "2026-11-16"
DESTP = "quantmind_sensitive"

# 合成数据里的标记：任何一个出现在日志、标准错误、status.json、rclone 调用记录里都算泄露
AMOUNT = "987654.32"
MARKS = [AMOUNT, "HOLDINGMARK", "USERCHAINMARK", "MAPPINGMARK", "SALTMARK"]

FAKE_RCLONE = textwrap.dedent('''\
    #!/usr/bin/env python3
    """假的 rclone。<名字>:<路径> 映射到 $FAKE_ROOT/<名字>/<路径>；远端和类型来自 $FAKE_REMOTES（名字=类型，逗号分隔）。
    crypt 类型的远端存的是每个字节异或 0x5A 之后的内容，读出来时再变回来。"""
    import filecmp, os, shutil, sys, time
    from pathlib import Path
    root = Path(os.environ["FAKE_ROOT"])
    remotes = dict(x.split("=") for x in os.environ.get("FAKE_REMOTES", "gdrivecrypt=crypt,gdrive=drive").split(",") if x)
    env = os.environ.get
    argv = sys.argv[1:]
    with open(os.environ["FAKE_CALLS"], "a") as f:
        f.write(" ".join(argv) + "\\n")
    VALUE = {"--log-level", "--format", "--separator"}
    pos, flags, i = [], {}, 0
    while i < len(argv):
        a = argv[i]
        if a in VALUE:
            flags[a] = argv[i + 1]; i += 2
        elif a.startswith("-"):
            flags[a] = True; i += 1
        else:
            pos.append(a); i += 1
    cmd = pos[0]
    def loc(x):
        if ":" in x and not x.startswith("/"):
            name, p = x.split(":", 1)
            if name not in remotes:
                print("didn't find section in config file", file=sys.stderr); sys.exit(1)
            return remotes[name], root / name / p
        return None, Path(x)
    def enc(b):
        return bytes(c ^ 0x5A for c in b)
    def rd(kind, p):
        b = p.read_bytes()
        return enc(b) if kind == "crypt" else b
    def wr(kind, p, b):
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists():
            p.chmod(0o644)
        p.write_bytes(enc(b) if kind == "crypt" else b)
    def files(d):
        return sorted(str(q.relative_to(d)) for q in d.rglob("*") if q.is_file()) if d.is_dir() else []
    if cmd == "listremotes":
        if env("FAKE_LISTREMOTES_FAIL"):
            sys.exit(1)
        for n, t in remotes.items():
            print(f"{n}: {t}" if "--long" in flags else f"{n}:")
    elif cmd in ("copy", "sync"):
        (sk, src), (dk, dst) = loc(pos[1]), loc(pos[2])
        to_remote = dk is not None
        names = files(src)
        for j, r in enumerate(names):
            if to_remote and j >= 1 and env("FAKE_QUOTA"):
                print("storageQuotaExceeded", file=sys.stderr); sys.exit(7)
            if to_remote and j == 1 and env("FAKE_COPY_SLEEP"):
                time.sleep(float(env("FAKE_COPY_SLEEP")))
            wr(dk, dst / r, rd(sk, src / r))
        if cmd == "sync":
            for r in files(dst):
                if r not in names:
                    (dst / r).unlink()
        if to_remote and env("FAKE_CORRUPT") and names:          # Drive 上的字节被改了一个
            p = dst / names[0]
            b = bytearray(p.read_bytes()); b[0] ^= 1; p.write_bytes(bytes(b))
    elif cmd == "copyto":
        (sk, src), (dk, dst) = loc(pos[1]), loc(pos[2])
        if env("FAKE_COPYTO_FAIL"):
            sys.exit(1)
        wr(dk, dst, rd(sk, src))
    elif cmd == "cryptcheck":
        (sk, src), (dk, dst) = loc(pos[1]), loc(pos[2])
        if dk != "crypt":
            sys.exit(2)
        ok = all((dst / r).is_file() and (dst / r).read_bytes() == enc((src / r).read_bytes()) for r in files(src))
        sys.exit(0 if ok or env("FAKE_CRYPTCHECK_LIES") else 1)
    elif cmd == "cat":
        k, p = loc(pos[1])
        if env("FAKE_CAT_FAIL"):
            sys.exit(1)
        if not p.is_file():
            sys.exit(3)
        sys.stdout.buffer.write(rd(k, p))
    elif cmd == "deletefile":
        k, p = loc(pos[1])
        if env("FAKE_DELETEFILE_FAIL"):
            sys.exit(1)
        if not p.is_file():
            sys.exit(4)
        p.unlink()
    elif cmd == "lsf":
        k, d = loc(pos[-1])
        if "--files-only" in flags:
            drop = env("FAKE_LSF_DROP")                         # 整棵目录的列表漏列这个文件（单独列那个目录时不漏）
            for r in files(d):
                if drop and r == drop:
                    continue
                print(f"{(d / r).stat().st_size};{r}" if flags.get("--format") == "sp" else r)
        else:
            for q in sorted(d.iterdir()) if d.is_dir() else []:
                if q.is_dir():
                    print(q.name + "/")
    elif cmd == "purge":
        shutil.rmtree(loc(pos[1])[1])
    elif cmd == "hashsum":
        sys.exit(1)                                             # crypt 远端没有哈希
    else:
        sys.exit(99)                                            # 包括 config：脚本不该调用
''')


def _mkdb(path: Path, wal: bool = False) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    if wal:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA wal_autocheckpoint=0")
    con.execute("CREATE TABLE positions (ticker TEXT, amount REAL, memo TEXT)")
    con.execute("INSERT INTO positions VALUES ('600519.SH', ?, ?)", (float(AMOUNT), f"HOLDINGMARK 示例 {AMOUNT} 元"))
    con.commit()
    return con


@pytest.fixture
def world(tmp_path):
    src = tmp_path / "src"
    led = src / "ledger"
    (led / "views").mkdir(parents=True)
    (led / "views/.salt").write_bytes(b"SALTMARK" + bytes(range(24)))
    for uid in ("u01", "u02"):
        u = led / "users" / uid
        (u / "index").mkdir(parents=True)
        (u / "torn").mkdir()
        (u / "chain.jsonl").write_text(f'{{"seq": 1, "note": "USERCHAINMARK {uid}"}}\n')
        (u / "head.json").write_text('{"seq": 1}')
        (u / ".lock").write_text("")
        (u / "index/k.json").write_text("{}")
        (u / "torn/half.jsonl").write_text("torn")
    (led / "users/.gitignore").write_text("*\n")
    (led / "users/notauser").mkdir()
    (led / "users/notauser/chain.jsonl").write_text("x\n")
    (src / "mapping.jsonl").write_text('{"pv_id": "pv:1", "ticker": "600519.SH", "note": "MAPPINGMARK"}\n')
    _mkdb(src / "holdings.sqlite").close()
    cfg = tmp_path / "backup.conf"
    cfg.write_text(f"# 合成配置\nremote=gdrivecrypt\ndest_path={DESTP}\nsalt={led}/views/.salt\nusers_dir={led}/users\n"
                   f"mapping = {src}/mapping.jsonl\nholdings_db={src}/holdings.sqlite\n")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "rclone").write_text(FAKE_RCLONE)
    (bin_ / "rclone").chmod(0o755)
    (tmp_path / "fake").mkdir()
    (tmp_path / "shm").mkdir()
    (tmp_path / "home").mkdir()
    return tmp_path


def _env(tmp: Path, **env) -> dict:
    import sys
    return {"PATH": os.environ["PATH"], "HOME": str(tmp / "home"), "QM_RCLONE": str(tmp / "bin/rclone"), "QM_PY": sys.executable,
            "FAKE_ROOT": str(tmp / "fake"), "FAKE_CALLS": str(tmp / "calls.txt"), "QM_CRYPT_TMP": str(tmp / "shm"), "TMPDIR": str(tmp),
            "QM_BACKUP_TODAY": "2026-11-01", **env}                    # 固定“今天”：测试里的日期不会因为哪天跑测试而变成过去的日期


def _argv(tmp: Path, *args) -> list:
    return ["bash", str(SCRIPT), "--config", str(tmp / "backup.conf"), "--date", DAY, "--log", str(tmp / "backup.log"), *args]


def _run(tmp: Path, *args, **env) -> subprocess.CompletedProcess:
    return subprocess.run(_argv(tmp, *args), capture_output=True, text=True, env=_env(tmp, **env), timeout=120)


def _base(tmp: Path, remote: str = "gdrivecrypt") -> Path:
    return tmp / "fake" / remote / DESTP


def _plain(tmp: Path, day: str = DAY, remote: str = "gdrivecrypt") -> dict:
    """“下载并解密”：把假 crypt 远端里的字节变回来。"""
    d = _base(tmp, remote) / day
    return {str(p.relative_to(d)): bytes(c ^ 0x5A for c in p.read_bytes()) for p in sorted(d.rglob("*")) if p.is_file()}


def _calls(tmp: Path) -> list:
    p = tmp / "calls.txt"
    return p.read_text().splitlines() if p.exists() else []


def _state_dir(tmp: Path) -> Path:
    return tmp / "home/.local/state/qm-sensitive-backup"


def _state(tmp: Path) -> dict:
    return json.loads((_state_dir(tmp) / "status.json").read_text(encoding="utf-8"))


def _tree(d: Path) -> dict:
    return {str(p.relative_to(d)): (p.read_bytes(), p.stat().st_mtime_ns) for p in sorted(d.rglob("*")) if p.is_file()}


def _no_leak(tmp: Path, r: subprocess.CompletedProcess) -> None:
    texts = {"stdout": r.stdout, "stderr": r.stderr, "calls": "\n".join(_calls(tmp))}
    for p in (tmp / "backup.log", _state_dir(tmp) / "status.json"):
        if p.exists():
            texts[p.name] = p.read_text(encoding="utf-8")
    salt_hex = (b"SALTMARK" + bytes(range(24))).hex()
    for name, t in texts.items():
        for m in [*MARKS, salt_hex]:
            assert m not in t, (name, m)


def _ok_text(files: dict) -> str:
    lines = [f"{hashlib.sha256(b).hexdigest()} {len(b)} {p}" for p, b in sorted(files.items())]
    return "sha256_ok 2026-11-01T13:30:00+11:00\n" + "".join(x + "\n" for x in lines)


def _prev(tmp: Path, day: str, files: dict | None = None, ok: bool | str = True) -> Path:
    """一份已有的备份（存成“加密”的样子）。ok=False：残缺目录；ok 是字符串：OK 记号就写这段文字。"""
    files = files if files is not None else {"salt/views.salt": b"old-salt"}
    d = _base(tmp) / day
    d.mkdir(parents=True)
    for p, b in files.items():
        (d / p).parent.mkdir(parents=True, exist_ok=True)
        (d / p).write_bytes(bytes(c ^ 0x5A for c in b))
    if ok:
        (d / "OK").write_bytes(bytes(c ^ 0x5A for c in (ok if isinstance(ok, str) else _ok_text(files)).encode()))
    return d


# ---------------------------------------------------------------------------- 正常路径
def test_backs_up_the_four_kinds_encrypted_and_leaves_sources_untouched(world):
    tmp = world
    before = _tree(tmp / "src")
    r = _run(tmp)
    assert r.returncode == 0, r.stderr
    got = _plain(tmp)
    assert sorted(got) == ["OK", "holdings/holdings.sqlite", "mapping/mapping.jsonl", "salt/views.salt",
                           "users/u01/chain.jsonl", "users/u01/head.json", "users/u02/chain.jsonl", "users/u02/head.json"]
    led = tmp / "src/ledger"
    assert got["salt/views.salt"] == (led / "views/.salt").read_bytes()
    assert got["users/u01/chain.jsonl"] == (led / "users/u01/chain.jsonl").read_bytes()
    assert got["mapping/mapping.jsonl"] == (tmp / "src/mapping.jsonl").read_bytes()
    restored = tmp / "restored.sqlite"
    restored.write_bytes(got["holdings/holdings.sqlite"])
    assert sqlite3.connect(restored).execute("SELECT ticker, amount FROM positions").fetchall() == [("600519.SH", float(AMOUNT))]
    raw = b"".join(p.read_bytes() for p in (_base(tmp) / DAY).rglob("*") if p.is_file())     # “Drive 上”存的不是明文
    for m in MARKS:
        assert m.encode() not in raw
    ok = got["OK"].decode().splitlines()
    assert ok[0].startswith("sha256_ok ") and len(ok) == 8
    for line in ok[1:]:
        h, size, path = line.split(" ")
        assert hashlib.sha256(got[path]).hexdigest() == h and int(size) == len(got[path])
    assert _tree(tmp / "src") == before                                                      # 源一个字节、一个时间戳都没变
    assert not list((tmp / "shm").iterdir())                                                  # 明文快照删掉了
    st = _state(tmp)
    assert st["exit_code"] == 0 and st["items"] == ["salt", "users", "mapping", "holdings"] and st["files"] == 7
    assert st["uploaded"] == f"gdrivecrypt:{DESTP}/{DAY}" and st["pruned"] == [] and st["invalid"] == []
    _no_leak(tmp, r)
    calls = _calls(tmp)
    assert any(" cryptcheck " in c for c in calls) and not any(" config" in c for c in calls)
    assert not (tmp / "fake/gdrive").exists()                                                 # 没往不加密的远端放任何东西


def test_only_configured_kinds_are_backed_up(world):
    tmp = world
    (tmp / "backup.conf").write_text(f"salt={tmp}/src/ledger/views/.salt\n")
    r = _run(tmp)
    assert r.returncode == 0, r.stderr
    assert sorted(_plain(tmp)) == ["OK", "salt/views.salt"] and _state(tmp)["items"] == ["salt"]


def test_mapping_as_a_chain_directory(world):
    tmp = world
    m = tmp / "src/mapchain"
    (m / "index").mkdir(parents=True)
    (m / "chain.jsonl").write_text('{"pv_id": "pv:1", "note": "MAPPINGMARK"}\n')
    (m / "head.json").write_text("{}")
    (m / ".lock").write_text("")
    r = _run(tmp, "--mapping", str(m))
    assert r.returncode == 0, r.stderr
    assert {"mapping/chain.jsonl", "mapping/head.json"} <= set(_plain(tmp)) and "mapping/index" not in str(sorted(_plain(tmp)))


def test_user_chains_skip_index_torn_lock_and_non_user_dirs(world):
    tmp = world
    r = _run(tmp)
    assert r.returncode == 0, r.stderr
    names = sorted(_plain(tmp))
    assert "users/u01/chain.jsonl" in names and not any(x for x in names if "index" in x or "torn" in x or ".lock" in x or "notauser" in x or ".gitignore" in x)


def test_custom_remote_name_and_home_relative_paths(world):
    tmp = world
    shutil.copy(tmp / "src/ledger/views/.salt", tmp / "home/salt.bin")
    (tmp / "backup.conf").write_text("remote=mycrypt:\nsalt=~/salt.bin\n")
    r = _run(tmp, FAKE_REMOTES="mycrypt=crypt,gdrive=drive")
    assert r.returncode == 0, r.stderr
    assert sorted(_plain(tmp, remote="mycrypt")) == ["OK", "salt/views.salt"]


# ---------------------------------------------------------------------------- 持仓库：一致快照
def test_holdings_snapshot_includes_committed_rows_still_in_the_wal(world):
    """WAL 模式、连接开着、已提交的行还在 -wal 里：backup API 的快照里有这些行。直接拷库文件会丢掉它们（下面先证实这一点）。"""
    tmp = world
    db = tmp / "src/wal.sqlite"
    con = _mkdb(db, wal=True)
    try:
        con.executemany("INSERT INTO positions VALUES (?, 1.0, 'x')", [(f"{i:06d}.SZ",) for i in range(50)])
        con.commit()
        assert (tmp / "src/wal.sqlite-wal").stat().st_size > 0
        naive = tmp / "naive.sqlite"
        shutil.copy(db, naive)
        with pytest.raises(sqlite3.DatabaseError):                                             # 直接拷：表都没有
            sqlite3.connect(naive).execute("SELECT count(*) FROM positions").fetchone()
        r = _run(tmp, "--holdings-db", str(db))
        assert r.returncode == 0, r.stderr
    finally:
        con.close()
    snap = tmp / "snap.sqlite"
    snap.write_bytes(_plain(tmp)["holdings/holdings.sqlite"])
    c = sqlite3.connect(snap)
    assert c.execute("SELECT count(*) FROM positions").fetchone() == (51,)
    assert c.execute("PRAGMA journal_mode").fetchone() == ("delete",)
    assert "holdings/holdings.sqlite-wal" not in _plain(tmp)


def test_broken_holdings_db_is_exit_3_and_nothing_uploaded(world):
    tmp = world
    (tmp / "src/holdings.sqlite").write_bytes(f"not a database {AMOUNT} HOLDINGMARK".encode() * 50)
    r = _run(tmp)
    assert r.returncode == 3 and "持仓库快照失败（DatabaseError）" in r.stderr
    assert not (_base(tmp) / DAY).exists() and [c for c in _calls(tmp) if "listremotes" not in c] == []
    _no_leak(tmp, r)
    assert _state(tmp)["exit_code"] == 3 and _state(tmp)["uploaded"] == ""


def test_user_chain_lock_held_by_a_writer_is_exit_3(world):
    tmp = world
    with open(tmp / "src/ledger/users/u01/.lock", "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        r = _run(tmp, QM_BACKUP_LOCK_WAIT="1")
    assert r.returncode == 3 and "复制用户链 u01 失败" in r.stderr
    assert not (_base(tmp) / DAY).exists()


# ---------------------------------------------------------------------------- crypt 远端、口令
@pytest.mark.parametrize("remotes", ["gdrive=drive", "gdrivecrypt=drive,gdrive=drive", ""])
def test_missing_or_non_crypt_remote_is_exit_8_and_does_nothing(world, remotes):
    tmp = world
    r = _run(tmp, FAKE_REMOTES=remotes)
    assert r.returncode == 8 and ("不存在" in r.stderr or "不是 crypt" in r.stderr) and "什么都没做" in r.stderr
    assert [c.split()[-2:] for c in _calls(tmp)] == [["listremotes", "--long"]]
    assert not (tmp / "fake").exists() or not any((tmp / "fake").rglob("*"))
    assert _state(tmp)["exit_code"] == 8 and _state(tmp)["uploaded"] == ""


def test_script_never_touches_passwords_or_rclone_config():
    s = SCRIPT.read_text(encoding="utf-8")
    code = "\n".join(ln for ln in s.splitlines() if not ln.lstrip().startswith("#"))
    for bad in ('"$RCLONE" config', "rc config", "config show","config dump", "rclone.conf", "obscure", "RCLONE_CONFIG", "password", "--dump", " -vv",
                "--log-level DEBUG", "--log-level INFO", "set -x", ".local/share/quantmind"):
        assert bad not in code, bad
    assert '"$RCLONE" --log-level NOTICE "$@"' in code


# ---------------------------------------------------------------------------- 单实例锁
def test_second_instance_exits_7_without_any_rclone_call(world):
    tmp = world
    _prev(tmp, "2026-11-01", ok=False)                                                         # 很旧的残缺目录：动了就会被删
    sd = _state_dir(tmp)
    sd.mkdir(parents=True)
    with open(sd / "run.lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        r = _run(tmp)
    assert r.returncode == 7 and "另一个备份实例正在运行" in r.stderr
    assert _calls(tmp) == [] and sorted(p.name for p in _base(tmp).iterdir()) == ["2026-11-01"] and not (sd / "status.json").exists()
    assert _run(tmp).returncode == 0


def test_two_instances_at_once_the_later_one_exits_7(world):
    import time
    tmp = world
    a = subprocess.Popen(_argv(tmp, "--date", "2026-11-15"), env=_env(tmp, FAKE_COPY_SLEEP="4"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.time() + 60
        while not (_base(tmp) / "2026-11-15").exists():
            assert a.poll() is None and time.time() < deadline, "第一个实例没有开始上传"
            time.sleep(0.05)
        r = _run(tmp, "--date", "2026-11-17")
        assert r.returncode == 7
        out, err = a.communicate(timeout=120)
    finally:
        if a.poll() is None:
            a.kill()
    assert a.returncode == 0, err
    assert (_base(tmp) / "2026-11-15/OK").is_file() and not (_base(tmp) / "2026-11-17").exists()


# ---------------------------------------------------------------------------- 先撤 OK、同一天重跑
def test_same_day_rerun_failing_midway_leaves_no_ok(world):
    tmp = world
    assert _run(tmp).returncode == 0
    (tmp / "src/mapping.jsonl").write_text('{"pv_id": "pv:2", "note": "MAPPINGMARK"}\n')
    n = len(_calls(tmp))
    r = _run(tmp, FAKE_QUOTA="1")
    assert r.returncode == 4 and "同一天重跑：先撤掉当天旧的 OK 记号" in r.stderr
    assert "OK" not in _plain(tmp)
    calls = _calls(tmp)[n:]
    i_del = next(i for i, c in enumerate(calls) if " deletefile " in c)
    i_up = next(i for i, c in enumerate(calls) if " sync " in c)
    assert i_del < i_up and calls[i_del].endswith(f"gdrivecrypt:{DESTP}/{DAY}/OK")


def test_ok_that_cannot_be_withdrawn_means_no_upload(world):
    tmp = world
    assert _run(tmp).returncode == 0
    before = _plain(tmp)
    (tmp / "src/mapping.jsonl").write_text("changed\n")
    n = len(_calls(tmp))
    r = _run(tmp, FAKE_DELETEFILE_FAIL="1")
    assert r.returncode == 4 and "撤不掉当天旧的 OK 记号" in r.stderr and _plain(tmp) == before
    assert not any(" sync " in c or " copyto " in c for c in _calls(tmp)[n:])


def test_same_day_rerun_removes_files_that_are_gone_and_rewrites_ok(world):
    tmp = world
    assert _run(tmp).returncode == 0
    shutil.rmtree(tmp / "src/ledger/users/u02")
    r = _run(tmp)
    assert r.returncode == 0, r.stderr
    got = _plain(tmp)
    assert not any(k.startswith("users/u02/") for k in got)
    assert "users/u02" not in got["OK"].decode() and len(got["OK"].decode().splitlines()) == 6


# ---------------------------------------------------------------------------- 核对
def test_corrupted_upload_is_caught_by_cryptcheck(world):
    tmp = world
    r = _run(tmp, FAKE_CORRUPT="1")
    assert r.returncode == 4 and "cryptcheck 不一致" in r.stderr and "OK" not in _plain(tmp)


def test_corrupted_upload_is_caught_by_the_download_check_even_if_cryptcheck_lies(world):
    tmp = world
    r = _run(tmp, FAKE_CORRUPT="1", FAKE_CRYPTCHECK_LIES="1")
    assert r.returncode == 4 and "下载回来的文件和快照的 sha256 对不上" in r.stderr and "OK" not in _plain(tmp)


def test_ok_copyto_failure_is_exit_4_without_ok(world):
    tmp = world
    r = _run(tmp, FAKE_COPYTO_FAIL="1")
    assert r.returncode == 4 and "OK" not in _plain(tmp)


# ---------------------------------------------------------------------------- 分类、保留、残缺目录
def test_keeps_the_newest_valid_backups_and_ignores_bad_names(world):
    tmp = world
    for d in ("2026-11-10", "2026-11-11", "2026-11-12"):
        _prev(tmp, d)
    (_base(tmp) / "2026-13-45").mkdir()
    (_base(tmp) / "notes").mkdir()
    r = _run(tmp, "--keep", "2")
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in _base(tmp).iterdir()) == ["2026-11-12", DAY, "2026-13-45", "notes"]
    assert _state(tmp)["pruned"] == ["2026-11-10", "2026-11-11"]
    assert "现在有 2 份有效备份" in r.stderr


def test_partial_folders_are_never_deleted(world):
    """文档第 9 节第 1 条：残缺目录不当作有效备份、不占名额，一律不自动删，日志和 status.json 列出来。"""
    tmp = world
    _prev(tmp, "2026-11-12")
    _prev(tmp, "2026-10-01", ok=False)                                                         # 很旧的残缺目录
    _prev(tmp, "2026-11-14", ok=False)
    _prev(tmp, "2026-11-15", ok=False)
    r = _run(tmp, "--keep", "1")
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in _base(tmp).iterdir()) == ["2026-10-01", "2026-11-14", "2026-11-15", DAY]   # 11-12 有效但超出名额
    assert f"残缺目录 gdrivecrypt:{DESTP}/2026-10-01：没有 OK 记号，不当作有效备份，不自动删" in r.stderr
    assert _state(tmp)["partial"] == ["2026-10-01", "2026-11-14", "2026-11-15"] and _state(tmp)["pruned"] == ["2026-11-12"]
    assert [c for c in _calls(tmp) if " purge " in c] == [f"--log-level NOTICE purge gdrivecrypt:{DESTP}/2026-11-12"]


def test_judge_s9_withdrawn_ok_and_failed_rerun_never_loses_that_day(world):
    """S9：当天已有有效备份；同一天重跑，撤了 OK 后上传中途失败。这个目录之后一直留着（里面可能有那天唯一一份完整的数据），
    连跑几天、--keep 1 也不删；其他有效备份照常轮换。"""
    tmp = world
    assert _run(tmp).returncode == 0
    first = _plain(tmp)
    (tmp / "src/ledger/views/.salt").write_bytes(b"SALTMARK" + bytes(range(1, 25)))
    r = _run(tmp, FAKE_QUOTA="1")
    assert r.returncode == 4 and "OK" not in _plain(tmp)
    kept = _plain(tmp)
    assert kept["salt/views.salt"] == first["salt/views.salt"]                                 # 传到一半就失败：盐还是那天完整备份里的
    for day in ("2026-11-17", "2026-11-18", "2026-11-25"):
        r = _run(tmp, "--keep", "1", "--date", day)
        assert r.returncode == 0, r.stderr
        assert _plain(tmp) == kept                                                             # DAY 那个目录一个字节都没变
        assert f"残缺目录 gdrivecrypt:{DESTP}/{DAY}：没有 OK 记号" in r.stderr and DAY in _state(tmp)["partial"]
    assert sorted(p.name for p in _base(tmp).iterdir()) == [DAY, "2026-11-25"]
    assert not any(" purge " in c and c.endswith(f"/{DAY}") for c in _calls(tmp))


@pytest.mark.parametrize("past", ["2026-11-16", "2026-11-19"])
def test_judge_s10_past_dates_are_refused_and_touch_nothing(world, past):
    """S10：补跑过去的日期。备份里是现在的数据，不能写到过去日期下面，也不能先撤掉那天有效备份的 OK：退出码 2，没有任何 rclone 调用。"""
    tmp = world
    good = _prev(tmp, past)
    before = _plain(tmp, past)
    r = _run(tmp, "--date", past, QM_BACKUP_TODAY="2026-11-20")
    assert r.returncode == 2 and "不备份过去的日期" in r.stderr
    assert _calls(tmp) == [] and _plain(tmp, past) == before and (good / "OK").is_file()
    assert _run(tmp, "--date", "2026-11-20", QM_BACKUP_TODAY="2026-11-20").returncode == 0  # 今天照常


def test_dropped_listing_is_rechecked_and_not_reported_as_tampering(world):
    """整棵目录的列表漏列了一份有效备份里的一个文件，单独再列那个目录时又有：按“读不到”处理（退出码 6、什么都不删），
    不标成对不上；不再漏列之后照常清理。"""
    tmp = world
    _prev(tmp, "2026-11-10")
    _prev(tmp, "2026-11-13", {"salt/views.salt": b"old-salt", "holdings/holdings.sqlite": b"old-db"})
    r = _run(tmp, "--keep", "1", FAKE_LSF_DROP="2026-11-13/holdings/holdings.sqlite")
    assert r.returncode == 6 and "两次列出来不一样" in r.stderr
    assert _state(tmp)["invalid"] == [] and _state(tmp)["pruned"] == []
    assert sorted(p.name for p in _base(tmp).iterdir()) == ["2026-11-10", "2026-11-13", DAY]
    assert any(c.endswith(f"lsf -R --files-only --format sp gdrivecrypt:{DESTP}/2026-11-13") for c in _calls(tmp))
    r = _run(tmp, "--keep", "1")
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in _base(tmp).iterdir()) == [DAY]


def test_holdings_db_failing_integrity_check_is_exit_3(world):
    """库文件能复制、能打开，但索引和表对不上：快照的 integrity_check 不是 ok，退出码 3，不上传。"""
    tmp = world
    db = tmp / "src/holdings.sqlite"
    db.unlink()
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE t (a INTEGER, b INTEGER)")
    con.executemany("INSERT INTO t VALUES (?, ?)", [(i, 1000 - i) for i in range(200)])
    con.execute("CREATE INDEX ia ON t(a)")
    con.commit()
    con.execute("PRAGMA writable_schema=ON")
    con.execute("UPDATE sqlite_master SET sql='CREATE INDEX ia ON t(b)' WHERE name='ia'")      # 索引的定义换成另一列：内容对不上
    con.commit()
    con.close()
    assert sqlite3.connect(db).execute("PRAGMA integrity_check").fetchall() != [("ok",)]
    r = _run(tmp)
    assert r.returncode == 3 and "持仓库快照失败（IntegrityCheckFailed）" in r.stderr
    assert not (_base(tmp) / DAY).exists()


@pytest.mark.parametrize("how", ["file_missing", "size_differs", "no_manifest", "extra_file"])
def test_ok_that_does_not_match_its_folder_is_kept_and_blocks_pruning(world, how):
    tmp = world
    files = {"salt/views.salt": b"old-salt", "holdings/holdings.sqlite": b"old-db"}
    _prev(tmp, "2026-11-01")                                                                   # 有效，最旧
    _prev(tmp, "2026-11-05", ok=False)                                                         # 很旧的残缺目录
    bad = _prev(tmp, "2026-11-13", files)
    if how == "file_missing":
        (bad / "holdings/holdings.sqlite").unlink()
    elif how == "size_differs":
        (bad / "holdings/holdings.sqlite").write_bytes(b"old-db-longer")
    elif how == "extra_file":
        (bad / "salt/extra").write_bytes(b"x")
    else:
        (bad / "OK").write_bytes(bytes(c ^ 0x5A for c in b"sha256_ok\n"))
    for day in ("2026-11-16", "2026-11-17"):
        r = _run(tmp, "--keep", "1", "--date", day)
        assert r.returncode == 6, r.stderr
        assert "OK 记号和目录对不上" in r.stderr and "2026-11-13 不是有效备份" in r.stderr
        assert (_base(tmp) / "2026-11-01").exists() and bad.exists() and (_base(tmp) / "2026-11-05").exists()   # 残缺目录也不删
        st = _state(tmp)
        assert st["invalid"] == ["2026-11-13"] and st["pruned"] == [] and st["exit_code"] == 6 and st["partial"] == ["2026-11-05"]
        assert ("单独再列一次也一样" in r.stderr) == (how != "no_manifest")                        # 清单本身没有时不用再列
    shutil.rmtree(bad)                                                                         # 站长看过、处理掉之后
    r = _run(tmp, "--keep", "1", "--date", "2026-11-18")
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in _base(tmp).iterdir()) == ["2026-11-05", "2026-11-18"]


def test_deep_check_catches_same_size_content_change(world):
    tmp = world
    bad = _prev(tmp, "2026-11-13", {"salt/views.salt": b"old-salt"})
    (bad / "salt/views.salt").write_bytes(bytes(c ^ 0x5A for c in b"OLD-SALT"))             # 字节数一样，内容不同
    r = _run(tmp, "--keep", "5")
    assert r.returncode == 0, r.stderr                                                        # 每天只比路径和字节数：发现不了（文档写明）
    r = _run(tmp, "--keep", "5", "--deep")
    assert r.returncode == 6 and "--deep" in r.stderr and _state(tmp)["invalid"] == ["2026-11-13"] and bad.exists()


def test_unreadable_ok_is_exit_6_and_deletes_nothing(world):
    tmp = world
    _prev(tmp, "2026-11-01")
    _prev(tmp, "2026-11-02", ok=False)
    r = _run(tmp, "--keep", "1", FAKE_CAT_FAIL="1")
    assert r.returncode == 6 and "读不到" in r.stderr
    assert (_base(tmp) / "2026-11-01").exists() and (_base(tmp) / "2026-11-02").exists()
    assert _run(tmp, "--keep", "1").returncode == 0                                           # 读得到之后照常
    assert sorted(p.name for p in _base(tmp).iterdir()) == ["2026-11-02", DAY]               # 残缺目录不删


# ---------------------------------------------------------------------------- 参数和配置
@pytest.mark.parametrize("conf", ["salt=/nonexistent/salt\n", "# 一类都没配置\nremote=gdrivecrypt\n", "colour=blue\n", "salt=relative/path\n",
                                  "users_dir=/nonexistent\n", "this is not key value\n", "holdings_db=/nonexistent.sqlite\n"])
def test_bad_config_is_exit_2_and_does_nothing(world, conf):
    tmp = world
    (tmp / "backup.conf").write_text(conf)
    r = _run(tmp)
    assert r.returncode == 2
    assert _calls(tmp) == [] and not (_state_dir(tmp) / "status.json").exists()


@pytest.mark.parametrize("args", [("--date", "2026-02-30"), ("--keep", "0"), ("--remote", "bad name"), ("--dest-path", "a/../b"), ("--dest-path", "/abs"),
                                  ("--dest-path", "a//b"), ("--bogus", "x"), ("--keep",), ("--config", "/nonexistent.conf")])
def test_bad_arguments_exit_2(world, args):
    tmp = world
    r = _run(tmp, *args)
    assert r.returncode == 2 and _calls(tmp) == []


def test_command_line_overrides_config(world):
    tmp = world
    for d in ("2026-11-10", "2026-11-11"):
        _prev(tmp, d)
    (tmp / "backup.conf").write_text((tmp / "backup.conf").read_text() + "keep=30\n")
    assert _run(tmp, "--keep", "1").returncode == 0
    assert sorted(p.name for p in _base(tmp).iterdir()) == [DAY]


def test_no_leak_on_failure_paths(world):
    """失败路径的日志也不带内容：核对失败、OK 对不上。"""
    tmp = world
    _no_leak(tmp, _run(tmp, FAKE_CORRUPT="1", FAKE_CRYPTCHECK_LIES="1"))
    bad = _prev(tmp, "2026-11-13", {"salt/views.salt": b"SALTMARK"})
    (bad / "salt/views.salt").unlink()
    _no_leak(tmp, _run(tmp))
