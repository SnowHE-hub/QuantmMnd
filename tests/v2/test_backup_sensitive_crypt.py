"""scripts/v2/backup_sensitive_crypt.sh：盐、用户链（含视图链）、个人映射、持仓库经 rclone crypt 远端加密备份（D8）。

全部用合成的临时目录：HOME、状态目录、日志、快照目录都在 tmp_path 里，数据是假的。不打开、不列出、不创建
~/.local/share/quantmind/personal/，不碰生产账本，不联网。假 rclone 认识 listremotes --long，按远端类型存文件：
crypt 类型存的是变换过的字节（模拟加密），所以测试可以断言“Drive 上”看不到明文；crypt-nodata 类型模拟配置了
no_data_encryption 的 crypt 远端：不带 --crypt-no-data-encryption=false 时存明文。
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/v2/backup_sensitive_crypt.sh"
DAY = "2026-11-16"
DESTP = "quantmind_sensitive"
FORCE = "--crypt-no-data-encryption=false"

# 合成数据里的标记：任何一个出现在日志、标准错误、status.json、rclone 调用记录里都算泄露
AMOUNT = "987654.32"
MARKS = [AMOUNT, "HOLDINGMARK", "USERCHAINMARK", "VIEWCHAINMARK", "MAPPINGMARK", "SALTMARK"]

FAKE_RCLONE = textwrap.dedent('''\
    #!/usr/bin/env python3
    """假的 rclone。<名字>:<路径> 映射到 $FAKE_ROOT/<名字>/<路径>；远端和类型来自 $FAKE_REMOTES（名字=类型，逗号分隔）。
    crypt 类型存的是每个字节异或 0x5A 之后的内容。crypt-nodata 在 listremotes 里也显示 crypt，但只有带了
    --crypt-no-data-encryption=false 才加密；crypt 类型在环境变量 RCLONE_CRYPT_NO_DATA_ENCRYPTION=true 而没带参数时也存明文。"""
    import os, shutil, sys, time
    from pathlib import Path
    root = Path(os.environ["FAKE_ROOT"])
    remotes = dict(x.split("=") for x in os.environ.get("FAKE_REMOTES", "gdrivecrypt=crypt,gdrive=drive").split(",") if x)
    env = os.environ.get
    argv = sys.argv[1:]
    with open(os.environ["FAKE_CALLS"], "a") as f:
        f.write(" ".join(argv) + "\\n")
    VALUE = {"--log-level", "--format", "--separator", "--config"}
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
    forced = "--crypt-no-data-encryption=false" in flags
    def kind(name):
        t = remotes[name]
        if t not in ("crypt", "crypt-nodata"):
            return t
        if forced:
            return "crypt"
        if env("RCLONE_CRYPT_NO_DATA_ENCRYPTION") == "true" or t == "crypt-nodata":
            return "plain"
        return "crypt"
    def loc(x):
        if ":" in x and not x.startswith("/"):
            name, p = x.split(":", 1)
            if name not in remotes:
                print("didn't find section in config file", file=sys.stderr); sys.exit(1)
            return kind(name), root / name / p
        return None, Path(x)
    def enc(b):
        return bytes(c ^ 0x5A for c in b)
    def rd(k, p):
        b = p.read_bytes()
        return enc(b) if k == "crypt" else b
    def wr(k, p, b):
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists():
            p.chmod(0o644)
        p.write_bytes(enc(b) if k == "crypt" else b)
    def files(d):
        return sorted(str(q.relative_to(d)) for q in d.rglob("*") if q.is_file()) if d.is_dir() else []
    if cmd == "listremotes":
        for n, t in remotes.items():
            t = "crypt" if t == "crypt-nodata" else t
            print(f"{n}:  {t}" if "--long" in flags else f"{n}:")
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
    elif cmd == "lsf":
        k, d = loc(pos[-1])
        if env("FAKE_LSF_FAIL"):
            sys.exit(1)
        if not d.is_dir():
            print("directory not found", file=sys.stderr); sys.exit(3)   # 和真 rclone 一样：目录不存在是退出码 3
        if "--files-only" in flags:
            drop = env("FAKE_LSF_DROP")                         # 整棵目录的列表漏列这个文件（单独列那个目录时不漏）
            names = files(d) if "-R" in flags else sorted(q.name for q in d.iterdir() if q.is_file())
            for r in names:
                if drop and r == drop:
                    continue
                print(f"{(d / r).stat().st_size};{r}" if flags.get("--format") == "sp" else r)
        else:
            for q in sorted(d.iterdir()):
                if q.is_dir():
                    print(q.name + "/")
    elif cmd == "purge":
        shutil.rmtree(loc(pos[1])[1])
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


def _chain_dir(d: Path, text: str) -> None:
    (d / "index").mkdir(parents=True)
    (d / "chain.jsonl").write_text(text)
    (d / "head.json").write_text('{"seq": 1}')
    (d / ".lock").write_text("")
    (d / "index/k.json").write_text("{}")


@pytest.fixture
def world(tmp_path):
    src = tmp_path / "src"
    led = src / "ledger"
    _chain_dir(led / "views", '{"seq": 1, "kind": "view", "note": "VIEWCHAINMARK"}\n')
    (led / "views/.salt").write_bytes(b"SALTMARK" + bytes(range(24)))
    for uid in ("u01", "u02"):
        u = led / "users" / uid
        _chain_dir(u, f'{{"seq": 1, "note": "USERCHAINMARK {uid}"}}\n')
        (u / "torn").mkdir()
        (u / "torn/half.jsonl").write_text("torn")
    (led / "users/.gitignore").write_text("*\n")
    (led / "users/notauser").mkdir()
    (led / "users/notauser/chain.jsonl").write_text("x\n")
    (src / "mapping.jsonl").write_text('{"pv_id": "pv:1", "ticker": "600519.SH", "note": "MAPPINGMARK"}\n')
    _mkdb(src / "holdings.sqlite").close()
    cfg = tmp_path / "backup.conf"
    cfg.write_text(f"# 合成配置\nremote=gdrivecrypt\ndest_path={DESTP}\nsalt={led}/views/.salt\nusers_dir={led}/users\nviews_dir={led}/views\n"
                   f"mapping = {src}/mapping.jsonl\nholdings_db={src}/holdings.sqlite\n")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "rclone").write_text(FAKE_RCLONE)
    (bin_ / "rclone").chmod(0o755)
    (tmp_path / "fake").mkdir()
    (tmp_path / "shm").mkdir()
    (tmp_path / "home/.config/rclone").mkdir(parents=True)
    (tmp_path / "home/.config/rclone/rclone.conf").write_text("")                         # 站长的 rclone 配置在缺省位置（假的，空的）
    return tmp_path


def _env(tmp: Path, **env) -> dict:
    return {"PATH": os.environ["PATH"], "HOME": str(tmp / "home"), "QM_RCLONE": str(tmp / "bin/rclone"), "QM_PY": sys.executable,
            "FAKE_ROOT": str(tmp / "fake"), "FAKE_CALLS": str(tmp / "calls.txt"), "QM_CRYPT_TMP": str(tmp / "shm"), "TMPDIR": str(tmp),
            "QM_BACKUP_TODAY": DAY, "QM_BACKUP_TEST": "1", **env}                 # 测试钩子只在 QM_BACKUP_TEST=1 时生效（第 13.2 节 P3-6）


def _bfile(tmp: Path, dest: str = f"gdrivecrypt:{DESTP}") -> Path:
    """基线文件按目的地区分：baseline.<sha256(dest) 前 16 位>。"""
    return _state_dir(tmp) / f"baseline.{hashlib.sha256(dest.encode()).hexdigest()[:16]}"


def _no_baseline(tmp: Path) -> bool:
    return not list(_state_dir(tmp).glob("baseline*")) if _state_dir(tmp).exists() else True


def _argv(tmp: Path, *args) -> list:
    return ["bash", str(SCRIPT), "--config", str(tmp / "backup.conf"), "--log", str(tmp / "backup.log"), *args]


def _run(tmp: Path, *args, **env) -> subprocess.CompletedProcess:
    """--date 给出时，“今天”默认就是那一天（脚本只接受今天）。"""
    args = list(args)
    if "--date" in args and "QM_BACKUP_TODAY" not in env:
        env["QM_BACKUP_TODAY"] = args[args.index("--date") + 1]
    return subprocess.run(_argv(tmp, *args), capture_output=True, text=True, env=_env(tmp, **env), timeout=120, stdin=subprocess.DEVNULL)


def _run_tty(tmp: Path, *args, answer: str = "yes\n", **env) -> subprocess.CompletedProcess:
    """在伪终端里跑（标准输入是终端），给 --accept-reset 的提示输入 answer。"""
    args = list(args)
    if "--date" in args and "QM_BACKUP_TODAY" not in env:
        env["QM_BACKUP_TODAY"] = args[args.index("--date") + 1]
    m, s = os.openpty()
    p = subprocess.Popen(_argv(tmp, *args), stdin=s, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=_env(tmp, **env))
    os.close(s)
    try:
        os.write(m, answer.encode())
        out, err = p.communicate(timeout=120)
    finally:
        os.close(m)
    return subprocess.CompletedProcess(p.args, p.returncode, out, err)


def _base(tmp: Path, remote: str = "gdrivecrypt") -> Path:
    return tmp / "fake" / remote / DESTP


def _days(tmp: Path) -> list:
    return sorted(p.name for p in _base(tmp).iterdir()) if _base(tmp).exists() else []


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
    """日志、标准输出和错误、status.json、rclone 调用记录里：没有合成标记、盐的字节，也没有任何源文件或备份文件的
    sha256（完整的和前 16 位）和 4 位以上的字节数（文档 0.1 的承诺；Judge M23）。"""
    texts = {"stdout": r.stdout, "stderr": r.stderr, "calls": "\n".join(_calls(tmp))}
    for p in (tmp / "backup.log", _state_dir(tmp) / "status.json"):
        if p.exists():
            texts[p.name] = p.read_text(encoding="utf-8")
    blobs = [p.read_bytes() for p in (tmp / "src").rglob("*") if p.is_file()]
    needles = [*MARKS, (b"SALTMARK" + bytes(range(24))).hex()]
    if _base(tmp).exists():
        for d in _base(tmp).iterdir():
            got = _plain(tmp, d.name)
            blobs += [b for k, b in got.items() if k != "OK"]
            for line in got.get("OK", b"").decode(errors="replace").splitlines():   # 持仓库的出生标记只能在加密的 OK 里
                parts = line.split()
                if parts[:2] == ["meta", "holdings_birth"] and parts[2] != "none":
                    needles += [parts[2], parts[2][:16]]
    sizes = set()
    for b in blobs:
        h = hashlib.sha256(b).hexdigest()
        needles += [h, h[:16]]
        if len(b) >= 1000:
            sizes.add(str(len(b)))
    for name, t in texts.items():
        for m in needles:
            assert m not in t, (name, m)
        for s in sizes:
            assert not re.search(rf"(?<!\d){s}(?!\d)", t), (name, "size", s)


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


def _copy_backup(tmp: Path, src_day: str, dst_day: str) -> None:
    """把一份有效备份原样复制成另一个日期（内容和清单都相同）。"""
    shutil.copytree(_base(tmp) / src_day, _base(tmp) / dst_day)


ALL = ["OK", "holdings/holdings.sqlite", "mapping/mapping.jsonl", "salt/views.salt", "users/u01/chain.jsonl", "users/u01/head.json",
       "users/u02/chain.jsonl", "users/u02/head.json", "views/chain.jsonl", "views/head.json"]


# ---------------------------------------------------------------------------- 正常路径
def test_backs_up_all_kinds_encrypted_and_leaves_sources_untouched(world):
    tmp = world
    before = _tree(tmp / "src")
    r = _run(tmp)
    assert r.returncode == 0, r.stderr
    got = _plain(tmp)
    assert sorted(got) == ALL
    led = tmp / "src/ledger"
    assert got["salt/views.salt"] == (led / "views/.salt").read_bytes()
    assert got["users/u01/chain.jsonl"] == (led / "users/u01/chain.jsonl").read_bytes()
    assert got["views/chain.jsonl"] == (led / "views/chain.jsonl").read_bytes() and got["views/head.json"] == (led / "views/head.json").read_bytes()
    assert got["mapping/mapping.jsonl"] == (tmp / "src/mapping.jsonl").read_bytes()
    restored = tmp / "restored.sqlite"
    restored.write_bytes(got["holdings/holdings.sqlite"])
    assert sqlite3.connect(restored).execute("SELECT ticker, amount FROM positions").fetchall() == [("600519.SH", float(AMOUNT))]
    raw = b"".join(p.read_bytes() for p in (_base(tmp) / DAY).rglob("*") if p.is_file())     # “Drive 上”存的不是明文
    for m in MARKS:
        assert m.encode() not in raw
    ok = got["OK"].decode().splitlines()
    files = [x for x in ok[1:] if not x.startswith("meta ")]
    assert ok[0].startswith("sha256_ok ") and len(files) == len(ALL) - 1
    for line in files:
        h, size, path = line.split(" ")
        assert hashlib.sha256(got[path]).hexdigest() == h and int(size) == len(got[path])
    assert [x for x in ok if x.startswith("meta ")] == ["meta holdings_rows 1", "meta holdings_birth none"]   # 合成库没有迁移表和自增
    assert _tree(tmp / "src") == before                                                      # 源一个字节、一个时间戳都没变，也没多出文件
    assert not list((tmp / "shm").iterdir())                                                  # 明文快照删掉了
    st = _state(tmp)
    assert st["exit_code"] == 0 and st["items"] == ["salt", "users", "views", "mapping", "holdings"] and st["files"] == 9
    assert st["counts"] == {"salt": 1, "users": 4, "views": 2, "mapping": 1, "holdings": 1}
    assert st["uploaded"] == f"gdrivecrypt:{DESTP}/{DAY}" and st["pruned"] == st["invalid"] == st["reset"] == st["skipped"] == []
    _no_leak(tmp, r)
    calls = _calls(tmp)
    assert calls and all(FORCE in c for c in calls)                                          # B3：每一次调用都强制加密内容
    assert all(c.startswith(f"--config {tmp}/home/.config/rclone/rclone.conf ") for c in calls)   # R2：明确用哪一份 rclone 配置
    assert f"rclone 配置文件：{tmp}/home/.config/rclone/rclone.conf" in r.stderr
    assert any(" cryptcheck " in c for c in calls) and not any(" config" in c or " deletefile " in c for c in calls)
    assert not (tmp / "fake/gdrive").exists()


def test_log_and_status_files_are_private(world):
    """Judge M12：umask 077。日志、status.json 是 600，状态目录 700。"""
    tmp = world
    assert _run(tmp).returncode == 0
    assert (tmp / "backup.log").stat().st_mode & 0o777 == 0o600
    assert (_state_dir(tmp) / "status.json").stat().st_mode & 0o777 == 0o600
    assert _state_dir(tmp).stat().st_mode & 0o777 == 0o700


def test_only_configured_kinds_are_backed_up_and_the_rest_are_logged(world):
    tmp = world
    (tmp / "backup.conf").write_text(f"salt={tmp}/src/ledger/views/.salt\n")
    r = _run(tmp)
    assert r.returncode == 0, r.stderr
    assert sorted(_plain(tmp)) == ["OK", "salt/views.salt"] and _state(tmp)["items"] == ["salt"]
    assert "没配置：users_dir views_dir mapping holdings_db" in r.stderr                    # S8


def test_mapping_as_a_chain_directory(world):
    tmp = world
    m = tmp / "src/mapchain"
    _chain_dir(m, '{"pv_id": "pv:1", "note": "MAPPINGMARK"}\n')
    r = _run(tmp, "--mapping", str(m))
    assert r.returncode == 0, r.stderr
    names = sorted(_plain(tmp))
    assert {"mapping/chain.jsonl", "mapping/head.json"} <= set(names) and not any("index" in x for x in names)


def test_user_chains_skip_index_torn_lock_and_non_user_dirs(world):
    tmp = world
    r = _run(tmp)
    assert r.returncode == 0, r.stderr
    names = sorted(_plain(tmp))
    assert "users/u01/chain.jsonl" in names and not any(
        x for x in names if "index" in x or "torn" in x or ".lock" in x or "notauser" in x or ".gitignore" in x)


def test_symlinked_user_dir_is_not_followed(world):
    """Judge M18：users/ 下的符号链接目录不跟随、不复制，status 的 skipped 列出来。"""
    tmp = world
    elsewhere = tmp / "elsewhere/u03"
    _chain_dir(elsewhere, '{"seq": 1, "note": "USERCHAINMARK u03"}\n')
    (tmp / "src/ledger/users/u03").symlink_to(elsewhere)
    r = _run(tmp)
    assert r.returncode == 0, r.stderr
    assert not any(k.startswith("users/u03") for k in _plain(tmp))
    assert _state(tmp)["skipped"] == ["users/u03"] and "users/u03 是符号链接" in r.stderr


@pytest.mark.parametrize("which", ["users/u02", "views"])
def test_chain_dir_without_lock_is_not_copied_and_is_recorded(world, which):
    """S7：链目录里没有 .lock 就不复制它，日志写明，status 的 skipped 列出来。"""
    tmp = world
    (tmp / "src/ledger" / which / ".lock").unlink()
    r = _run(tmp)
    assert r.returncode == 0, r.stderr
    assert not any(k.startswith(which + "/") for k in _plain(tmp))
    assert _state(tmp)["skipped"] == [which] and f"{which} 没有 .lock，没有复制" in r.stderr


def test_empty_snapshot_is_exit_3(world):
    """Judge M17：配置的目录里什么都没有（用户链开关还没开）时不传一份空备份。"""
    tmp = world
    empty = tmp / "src/empty_users"
    empty.mkdir()
    (tmp / "backup.conf").write_text(f"users_dir={empty}\n")
    r = _run(tmp)
    assert r.returncode == 3 and "一个文件都没有" in r.stderr and not _base(tmp).exists()


def test_custom_remote_name_and_home_relative_paths(world):
    tmp = world
    shutil.copy(tmp / "src/ledger/views/.salt", tmp / "home/salt.bin")
    (tmp / "backup.conf").write_text("remote=mycrypt:\nsalt=~/salt.bin\n")
    r = _run(tmp, FAKE_REMOTES="mycrypt=crypt,gdrive=drive")
    assert r.returncode == 0, r.stderr
    assert sorted(_plain(tmp, remote="mycrypt")) == ["OK", "salt/views.salt"]


# ---------------------------------------------------------------------------- B1 视图链：恢复演练
def test_restore_drill_with_real_chains_passes_verify_user(world):
    """B1：用真的 Chain、users、views 代码建合成的视图链、u01 用户链（一条指向视图 pv: 编号的动作）和盐，备份，
    用假 rclone 下载，按文档第 6 节 sha256sum -c，放回一个新的账本根目录：verify_user 和视图链自身的 verify 都要 ok。"""
    from quantmind.v2.decision_ledger import users as us
    from quantmind.v2.decision_ledger import views as vw
    from quantmind.v2.decision_ledger.chain import Chain
    tmp = world
    root = tmp / "ledger2"
    salt = secrets.token_bytes(32)
    (root / "views").mkdir(parents=True)
    (root / "views/.salt").write_bytes(salt)
    (root / "views/.salt").chmod(0o600)
    digest = hashlib.sha256(b"synthetic-page").hexdigest()
    Chain(root / "views").append({"kind": "view", "key": f"view:diagnosis:2026-11-13:{digest}", "page": "diagnosis",
                                  "decision_date": "2026-11-13", "digest": digest})
    Chain(root / "users/u01", kinds=us.USER_KINDS).append(
        {"kind": "user_action", "item_id": f"pv:{digest[:16]}:{'0' * 16}", "decision_date": "2026-11-13", "did": "照做", "falsify": None,
         "fraction": None, "note": None, "act_deadline": "2026-11-14T07:00:00Z"})
    assert us.verify_user(root, "u01", None, main_rows=[], view_rows=Chain(root / "views").read())["ok"]
    db = tmp / "h2/holdings.sqlite"
    _real_store(db, 3)
    (tmp / "backup.conf").write_text(f"salt={root}/views/.salt\nusers_dir={root}/users\nviews_dir={root}/views\nholdings_db={db}\n")
    r = _run(tmp)
    assert r.returncode == 0, r.stderr
    R = tmp / "restore"
    subprocess.run(["install", "-d", "-m", "700", str(R)], check=True)
    env = _env(tmp)
    dl = subprocess.run([env["QM_RCLONE"], FORCE, "copy", f"gdrivecrypt:{DESTP}/{DAY}", str(R)], env=env, capture_output=True, text=True)
    assert dl.returncode == 0, dl.stderr
    assert any(x.startswith("meta holdings_seq ") for x in (R / "OK").read_text().splitlines())   # OK 里有持仓库的元数据行
    chk = subprocess.run(["bash", "-c", "cd \"$1\" && awk 'NR > 1 && $1 ~ /^[0-9a-f]{64}$/ {print $1 \"  \" $3}' OK | sha256sum -c", "_", str(R)],
                         capture_output=True, text=True)                                        # 文档第 6 节第 2 步（第 11.1 节改过）
    assert chk.returncode == 0 and chk.stdout.count(": OK") == 6, chk.stdout + chk.stderr
    old = subprocess.run(["bash", "-c", "cd \"$1\" && awk 'NR > 1 {print $1 \"  \" $3}' OK | sha256sum -c --strict", "_", str(R)],
                         capture_output=True, text=True)
    assert old.returncode != 0                                                                  # 原来的 awk 会把 meta 行当成文件行
    rdb = tmp / "restored.sqlite"
    subprocess.run(["install", "-m", "600", str(R / "holdings/holdings.sqlite"), str(rdb)], check=True)
    con = sqlite3.connect(rdb)
    assert con.execute("PRAGMA integrity_check").fetchone() == ("ok",) and con.execute("SELECT count(*) FROM lots").fetchone() == (3,)
    con.close()
    rest = tmp / "restored_root"
    for sub in ("views", "users/u01"):
        (rest / sub).mkdir(parents=True)
    subprocess.run(["install", "-m", "600", str(R / "salt/views.salt"), str(rest / "views/.salt")], check=True)
    for sub in ("views", "users/u01"):
        for f in ("chain.jsonl", "head.json"):
            subprocess.run(["install", "-m", "600", str(R / sub / f), str(rest / sub / f)], check=True)
    assert vw.load_salt(rest) == salt
    views = Chain(rest / "views")
    assert views.verify(None)["ok"]
    res = us.verify_user(rest, "u01", None, main_rows=[], view_rows=views.read())
    assert res["ok"], res["errors"]
    assert not us.verify_user(rest, "u01", None, main_rows=[], view_rows=[])["ok"]           # 没有视图链就过不了：所以要备份它


# ---------------------------------------------------------------------------- 持仓库：一致快照
def test_holdings_snapshot_includes_committed_rows_still_in_the_wal(world):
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


def test_source_db_is_opened_read_only_after_a_crashed_wal_writer(world):
    """Judge M20：写入方崩溃，已提交的行还在 -wal 里。源库只读打开：不 checkpoint，库文件和 -wal 都不变；快照里有这些行。"""
    tmp = world
    db = tmp / "src/crashed.sqlite"
    code = ("import os, sqlite3, sys\n"
            "c = sqlite3.connect(sys.argv[1]); c.execute('PRAGMA journal_mode=WAL'); c.execute('PRAGMA wal_autocheckpoint=0')\n"
            "c.execute('CREATE TABLE positions (ticker TEXT, amount REAL)')\n"
            "c.executemany('INSERT INTO positions VALUES (?, 1.0)', [(str(i),) for i in range(30)]); c.commit()\n"
            "os._exit(0)\n")
    subprocess.run([sys.executable, "-c", code, str(db)], check=True)
    wal = tmp / "src/crashed.sqlite-wal"
    before = (db.read_bytes(), db.stat().st_mtime_ns, wal.read_bytes())
    assert len(before[2]) > 0
    r = _run(tmp, "--holdings-db", str(db))
    assert r.returncode == 0, r.stderr
    assert (db.read_bytes(), db.stat().st_mtime_ns, wal.read_bytes()) == before
    snap = tmp / "snap.sqlite"
    snap.write_bytes(_plain(tmp)["holdings/holdings.sqlite"])
    assert sqlite3.connect(snap).execute("SELECT count(*) FROM positions").fetchone() == (30,)


def test_broken_holdings_db_is_exit_3_and_nothing_uploaded(world):
    tmp = world
    (tmp / "src/holdings.sqlite").write_bytes(f"not a database {AMOUNT} HOLDINGMARK".encode() * 50)
    r = _run(tmp)
    assert r.returncode == 3 and "持仓库快照失败（DatabaseError）" in r.stderr
    assert not (_base(tmp) / DAY).exists() and [c for c in _calls(tmp) if "listremotes" not in c] == []
    _no_leak(tmp, r)
    assert _state(tmp)["exit_code"] == 3 and _state(tmp)["uploaded"] == ""


def test_holdings_db_failing_integrity_check_is_exit_3(world):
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


# ---------------------------------------------------------------------------- S2 等源的锁有截止时间
def test_user_chain_lock_held_by_a_writer_times_out_with_exit_11(world):
    tmp = world
    with open(tmp / "src/ledger/users/u01/.lock", "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        r = _run(tmp, QM_BACKUP_LOCK_WAIT="1")
    assert r.returncode == 11 and "等 users/u01 的共享锁超过 1 秒" in r.stderr
    assert not (_base(tmp) / DAY).exists()


def test_holdings_writer_holding_the_lock_times_out_with_exit_11(world):
    """Judge J9c：写入方一直拿着 EXCLUSIVE 锁。原来 backup 会无限重试；现在 QM_BACKUP_LOCK_WAIT 秒后退出码 11。"""
    tmp = world
    db = tmp / "src/holdings.sqlite"
    c = sqlite3.connect(db, isolation_level=None, check_same_thread=False)
    c.execute("BEGIN EXCLUSIVE")
    c.execute("INSERT INTO positions VALUES ('x', 1, 'y')")
    release = threading.Timer(12, lambda: (c.execute("ROLLBACK"), c.close()))
    release.start()
    try:
        t0 = time.monotonic()
        r = _run(tmp, QM_BACKUP_LOCK_WAIT="2")
        dt = time.monotonic() - t0
    finally:
        release.join()
    assert r.returncode == 11 and "等持仓库的锁超过 2 秒" in r.stderr, r.stderr
    assert dt < 10 and not (_base(tmp) / DAY).exists()


# ---------------------------------------------------------------------------- crypt 远端、口令（B3）
@pytest.mark.parametrize("remotes", ["gdrive=drive", "gdrivecrypt=drive,gdrive=drive", ""])
def test_missing_or_non_crypt_remote_is_exit_8_and_does_nothing(world, remotes):
    tmp = world
    r = _run(tmp, FAKE_REMOTES=remotes)
    assert r.returncode == 8 and ("不存在" in r.stderr or "不是 crypt" in r.stderr) and "什么都没做" in r.stderr
    assert [c.split()[-2:] for c in _calls(tmp)] == [["listremotes", "--long"]]
    assert not any((tmp / "fake").rglob("*"))
    assert _state(tmp)["exit_code"] == 8 and _state(tmp)["uploaded"] == ""


@pytest.mark.parametrize("var", ["RCLONE_CRYPT_NO_DATA_ENCRYPTION", "RCLONE_CRYPT_FILENAME_ENCRYPTION", "RCLONE_CRYPT_PASSWORD",
                                 "RCLONE_NO_DATA_ENCRYPTION", "RCLONE_CONFIG_GDRIVECRYPT_NO_DATA_ENCRYPTION",
                                 # Judge J15 里原来没拦住的 7 个
                                 "RCLONE_CONFIG_GDRIVECRYPT_PASSWORD", "RCLONE_CONFIG_GDRIVECRYPT_PASSWORD2", "RCLONE_CONFIG_GDRIVECRYPT_REMOTE",
                                 "RCLONE_CONFIG_GDRIVECRYPT_FILENAME_ENCRYPTION", "RCLONE_CONFIG_GDRIVECRYPT_TYPE", "RCLONE_CONFIG", "RCLONE_CONFIG_PASS",
                                 # 别的 RCLONE_ 变量也一样
                                 "RCLONE_TRANSFERS"])
def test_every_rclone_env_var_is_refused_without_showing_its_value(world, var):
    """R2：环境里有任何 RCLONE_ 开头的变量都拒绝运行，退出码 8，不调用 rclone；日志只写变量名，不写值。"""
    tmp = world
    value = "SECRETVALUE-" + secrets.token_hex(6)
    r = _run(tmp, **{var: value})
    assert r.returncode == 8 and var in r.stderr and "拒绝运行" in r.stderr
    assert _calls(tmp) == [] and not any((tmp / "fake").rglob("*"))
    assert value not in r.stderr + r.stdout + (tmp / "backup.log").read_text(encoding="utf-8") + (_state_dir(tmp) / "status.json").read_text()


def test_missing_rclone_config_is_exit_8_without_any_call(world):
    tmp = world
    (tmp / "home/.config/rclone/rclone.conf").unlink()
    r = _run(tmp)
    assert r.returncode == 8 and f"rclone 配置文件不存在：{tmp}/home/.config/rclone/rclone.conf" in r.stderr
    assert _calls(tmp) == []


def test_rclone_config_can_be_named_explicitly_and_is_logged(world):
    tmp = world
    other = tmp / "owner_rclone.conf"
    other.write_text("")
    (tmp / "backup.conf").write_text((tmp / "backup.conf").read_text() + f"rclone_config={other}\n")
    r = _run(tmp, XDG_CONFIG_HOME=str(tmp / "elsewhere"))
    assert r.returncode == 0, r.stderr
    assert f"rclone 配置文件：{other}" in (tmp / "backup.log").read_text(encoding="utf-8")
    assert all(c.startswith(f"--config {other} ") for c in _calls(tmp))
    assert _run(tmp, "--rclone-config", "relative.conf").returncode == 2


def test_crypt_remote_configured_without_data_encryption_still_gets_ciphertext(world):
    """Judge B3：crypt 远端配置了 no_data_encryption（listremotes 里照样显示 crypt）。每次调用都带
    --crypt-no-data-encryption=false，底层存的仍是密文。"""
    tmp = world
    r = _run(tmp, FAKE_REMOTES="gdrivecrypt=crypt-nodata,gdrive=drive")
    assert r.returncode == 0, r.stderr
    raw = b"".join(p.read_bytes() for p in (_base(tmp) / DAY).rglob("*") if p.is_file())
    for m in MARKS:
        assert m.encode() not in raw
    assert sorted(_plain(tmp)) == ALL


def test_script_never_touches_passwords_or_rclone_config():
    s = SCRIPT.read_text(encoding="utf-8")
    code = "\n".join(ln for ln in s.splitlines() if not ln.lstrip().startswith("#"))
    for bad in ('"$RCLONE" config', "rc config", "config show", "config dump", "obscure", "RCLONE_CONFIG", "password", "--dump", " -vv",
                "--log-level DEBUG", "--log-level INFO", "set -x", ".local/share/quantmind", "immutable=1"):
        assert bad not in code, bad
    assert f'"$RCLONE" --config "$RCONF" --log-level NOTICE {FORCE} "$@"' in code
    # rclone 配置文件只检查存在、只传给 rclone、只写路径进日志，从不读内容
    uses = sorted({m.group(0) for m in re.finditer(r'.{0,12}\$RCONF.{0,3}', code)})
    for u in uses:
        assert not re.search(r"(cat|grep|sed|awk|source|head|tail|<)\s+\"?\$RCONF", u), u
    assert len(re.findall(r'"\$RCLONE" (?!\])', code)) == 1                                   # 只有 rc() 一个调用入口（另一处是 [ -x ] 检查）


# ---------------------------------------------------------------------------- 单实例锁、快照残留、信号
def test_second_instance_exits_7_without_any_rclone_call(world):
    tmp = world
    _prev(tmp, "2026-11-01", ok=False)
    sd = _state_dir(tmp)
    sd.mkdir(parents=True)
    with open(sd / "run.lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        r = _run(tmp)
    assert r.returncode == 7 and "另一个备份实例正在运行" in r.stderr
    assert _calls(tmp) == [] and _days(tmp) == ["2026-11-01"] and not (sd / "status.json").exists()
    assert _run(tmp).returncode == 0


def test_two_instances_at_once_the_later_one_exits_7(world):
    tmp = world
    a = subprocess.Popen(_argv(tmp, "--date", "2026-11-15"), env=_env(tmp, FAKE_COPY_SLEEP="4", QM_BACKUP_TODAY="2026-11-15"),
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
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


def test_stale_plaintext_snapshots_from_killed_runs_are_removed(world):
    """S1：kill -9 留下的明文快照，下一次运行（拿到锁之后）删掉：本脚本前缀、属于本用户、进程号已经不在的。"""
    tmp = world
    dead = subprocess.Popen(["true"])
    dead.wait()
    stale = tmp / f"shm/qm_sensitive_backup.{dead.pid}.abc123"
    (stale / "snap/holdings").mkdir(parents=True)
    (stale / "snap/holdings/holdings.sqlite").write_text(f"HOLDINGMARK {AMOUNT}")
    alive = tmp / f"shm/qm_sensitive_backup.{os.getpid()}.def456"                               # 进程还在：不动
    alive.mkdir()
    other = tmp / "shm/something_else.1"
    other.mkdir()
    r = _run(tmp)
    assert r.returncode == 0, r.stderr
    assert not stale.exists() and alive.exists() and other.exists()
    assert f"删掉上次留下的快照目录 {stale}" in r.stderr


def test_sigterm_mid_upload_still_removes_the_snapshot(world):
    tmp = world
    p = subprocess.Popen(_argv(tmp), env=_env(tmp, FAKE_COPY_SLEEP="3"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    deadline = time.time() + 60
    while not (_base(tmp) / DAY).exists():
        assert p.poll() is None and time.time() < deadline
        time.sleep(0.05)
    assert any((tmp / "shm").iterdir())
    p.send_signal(signal.SIGTERM)
    p.communicate(timeout=60)
    assert p.returncode == 143 and not any((tmp / "shm").iterdir())


# ---------------------------------------------------------------------------- 日期（S4、S6）、当天已有备份（S5）
@pytest.mark.parametrize(("date", "today"), [("2026-11-16", "2026-11-20"), ("2026-11-19", "2026-11-20"), ("2026-11-17", "2026-11-16"),
                                             ("2099-01-01", "2026-11-16")])
def test_only_today_is_accepted(world, date, today):
    """S10（过去）和 S4（将来）：只备份今天。退出码 2，没有任何 rclone 调用，那天已有的备份原样。"""
    tmp = world
    good = _prev(tmp, date)
    before = _plain(tmp, date)
    r = _run(tmp, "--date", date, QM_BACKUP_TODAY=today)
    assert r.returncode == 2 and "只备份今天" in r.stderr
    assert _calls(tmp) == [] and _plain(tmp, date) == before and (good / "OK").is_file()


def test_date_defaults_to_today(world):
    tmp = world
    r = subprocess.run(["bash", str(SCRIPT), "--config", str(tmp / "backup.conf"), "--log", str(tmp / "backup.log")], capture_output=True,
                       text=True, env=_env(tmp, QM_BACKUP_TODAY="2026-11-18"), timeout=120)
    assert r.returncode == 0, r.stderr
    assert _days(tmp) == ["2026-11-18"]


def test_same_day_rerun_never_touches_a_valid_backup(world):
    """S5 / P3-A：当天已经有带 OK 的备份：退出码 10，什么都不传；那份原样。"""
    tmp = world
    assert _run(tmp).returncode == 0
    before = _plain(tmp)
    (tmp / "src/mapping.jsonl").write_text('{"pv_id": "pv:2", "note": "MAPPINGMARK"}\n')
    n = len(_calls(tmp))
    r = _run(tmp)
    assert r.returncode == 10 and "已经有一份带 OK 记号的备份" in r.stderr
    assert _plain(tmp) == before
    assert not any(" sync " in c or " copyto " in c or " purge " in c for c in _calls(tmp)[n:])
    assert _state(tmp)["exit_code"] == 10 and _state(tmp)["uploaded"] == ""


def test_same_day_rerun_over_an_invalid_backup_is_also_refused(world):
    tmp = world
    bad = _prev(tmp, DAY, {"salt/views.salt": b"x"})
    (bad / "salt/views.salt").unlink()
    r = _run(tmp)
    assert r.returncode == 10 and not (bad / "salt/views.salt").exists()


def test_failed_first_attempt_is_completed_by_a_rerun(world):
    """当天目录是之前一次失败留下的（从来没有 OK）：重跑时 sync 过去，多出来的旧文件被去掉。"""
    tmp = world
    r = _run(tmp, FAKE_QUOTA="1")
    assert r.returncode == 4 and "OK" not in _plain(tmp)
    stale = _base(tmp) / DAY / "users/u09/chain.jsonl"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"\x00")
    r = _run(tmp)
    assert r.returncode == 0, r.stderr
    assert "残缺目录（从来没有 OK），这次覆盖它" in r.stderr
    assert sorted(_plain(tmp)) == ALL


def test_unknown_state_of_todays_folder_means_no_upload(world):
    tmp = world
    r = _run(tmp, FAKE_LSF_FAIL="1")
    assert r.returncode == 4 and "确认不了当天目录" in r.stderr
    assert not any(" sync " in c for c in _calls(tmp))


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
def _seed(tmp: Path, *days: str) -> None:
    """先按今天的数据做一份真正的备份（日期取第一个），再原样复制成其余日期：内容和清单都和现在的源一致。"""
    assert _run(tmp, "--date", days[0]).returncode == 0
    for d in days[1:]:
        _copy_backup(tmp, days[0], d)


def test_keeps_the_newest_valid_backups_and_ignores_bad_names(world):
    tmp = world
    _seed(tmp, "2026-11-10", "2026-11-11", "2026-11-12")
    (_base(tmp) / "2026-13-45").mkdir()
    (_base(tmp) / "notes").mkdir()
    r = _run(tmp, "--keep", "2")
    assert r.returncode == 0, r.stderr
    assert _days(tmp) == ["2026-11-12", DAY, "2026-13-45", "notes"]
    assert _state(tmp)["pruned"] == ["2026-11-10", "2026-11-11"]
    assert "现在有 2 份有效备份" in r.stderr


def test_partial_folders_are_never_deleted(world):
    tmp = world
    _seed(tmp, "2026-11-12")
    _prev(tmp, "2026-10-01", ok=False)
    _prev(tmp, "2026-11-14", ok=False)
    r = _run(tmp, "--keep", "1")
    assert r.returncode == 0, r.stderr
    assert _days(tmp) == ["2026-10-01", "2026-11-14", DAY]
    assert f"残缺目录 gdrivecrypt:{DESTP}/2026-10-01：没有 OK 记号，不当作有效备份，不自动删" in r.stderr
    assert _state(tmp)["partial"] == ["2026-10-01", "2026-11-14"] and _state(tmp)["pruned"] == ["2026-11-12"]
    assert [c.split(f"{FORCE} ", 1)[1] for c in _calls(tmp) if " purge " in c] == [f"purge gdrivecrypt:{DESTP}/2026-11-12"]


def test_a_newer_valid_backup_never_gets_todays_backup_rotated_out(world):
    """Judge M16：有比今天还新的有效备份（以前时钟错过），--keep 1：今天的那份不删，日志提示。"""
    tmp = world
    _seed(tmp, "2026-11-20")
    r = _run(tmp, "--keep", "1")
    assert r.returncode == 0, r.stderr
    assert _days(tmp) == [DAY, "2026-11-20"] and _state(tmp)["pruned"] == []
    assert "有比今天还新的有效备份 2026-11-20" in r.stderr


@pytest.mark.parametrize("how", ["file_missing", "size_differs", "no_manifest", "extra_file"])
def test_ok_that_does_not_match_its_folder_is_kept_and_blocks_pruning(world, how):
    tmp = world
    _seed(tmp, "2026-11-01")
    _prev(tmp, "2026-11-05", ok=False)
    bad = _prev(tmp, "2026-11-13", {"salt/views.salt": b"old-salt", "holdings/holdings.sqlite": b"old-db"})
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
        assert ("单独再列一次也一样" in r.stderr) == (how != "no_manifest")
        assert (_base(tmp) / "2026-11-01").exists() and bad.exists() and (_base(tmp) / "2026-11-05").exists()
        st = _state(tmp)
        assert st["invalid"] == ["2026-11-13"] and st["pruned"] == [] and st["exit_code"] == 6 and st["partial"] == ["2026-11-05"]
    shutil.rmtree(bad)
    r = _run(tmp, "--keep", "1", "--date", "2026-11-18")
    assert r.returncode == 0, r.stderr
    assert _days(tmp) == ["2026-11-05", "2026-11-18"]


def test_deep_check_catches_same_size_content_change(world):
    tmp = world
    _seed(tmp, "2026-11-13")
    r = _run(tmp, "--keep", "5", "--deep", "--date", "2026-11-14")                           # 没被动过：--deep 也通过（OK 里的 meta 行不算文件）
    assert r.returncode == 0, r.stderr
    p = _base(tmp) / "2026-11-13/mapping/mapping.jsonl"
    b = bytearray(p.read_bytes())
    b[-2] ^= 0x01                                                                               # 字节数不变、内容变了
    p.write_bytes(bytes(b))
    r = _run(tmp, "--keep", "5")
    assert r.returncode == 0, r.stderr                                                        # 每天只比路径和字节数：发现不了（文档写明）
    r = _run(tmp, "--keep", "5", "--deep", "--date", "2026-11-17")
    assert r.returncode == 6 and "--deep" in r.stderr and _state(tmp)["invalid"] == ["2026-11-13"]


def test_unreadable_ok_is_exit_6_and_deletes_nothing(world):
    tmp = world
    _seed(tmp, "2026-11-01")
    _prev(tmp, "2026-11-02", ok=False)
    r = _run(tmp, "--keep", "1", FAKE_CAT_FAIL="1")
    assert r.returncode == 6 and "读不到" in r.stderr
    assert _days(tmp) == ["2026-11-01", "2026-11-02", DAY]
    assert _run(tmp, "--keep", "1", "--date", "2026-11-17").returncode == 0
    assert _days(tmp) == ["2026-11-02", "2026-11-17"]


def test_dropped_listing_is_rechecked_and_not_reported_as_tampering(world):
    tmp = world
    _seed(tmp, "2026-11-10", "2026-11-13")
    r = _run(tmp, "--keep", "1", FAKE_LSF_DROP="2026-11-13/holdings/holdings.sqlite")
    assert r.returncode == 6 and "两次列出来不一样" in r.stderr
    assert _state(tmp)["invalid"] == [] and _state(tmp)["pruned"] == []
    assert _days(tmp) == ["2026-11-10", "2026-11-13", DAY]
    assert any(c.endswith(f"lsf -R --files-only --format sp gdrivecrypt:{DESTP}/2026-11-13") for c in _calls(tmp))
    r = _run(tmp, "--keep", "1", "--date", "2026-11-17")
    assert r.returncode == 0, r.stderr
    assert _days(tmp) == ["2026-11-17"]


# ---------------------------------------------------------------------------- B2 源头像被重置：不轮换（退出码 9）
def test_normal_growth_is_not_a_reset_and_rotation_goes_on(world):
    """对照：用户链、视图链追加了，持仓库多了行：不是重置，照常轮换。"""
    tmp = world
    assert _run(tmp, "--date", "2026-11-15").returncode == 0
    led = tmp / "src/ledger"
    for p in (led / "users/u01/chain.jsonl", led / "views/chain.jsonl", tmp / "src/mapping.jsonl"):
        p.write_text(p.read_text() + '{"seq": 2}\n')
    con = sqlite3.connect(tmp / "src/holdings.sqlite")
    con.execute("INSERT INTO positions VALUES ('000001.SZ', 1.0, 'x')")
    con.commit()
    con.close()
    r = _run(tmp, "--keep", "1")
    assert r.returncode == 0, r.stderr
    assert _days(tmp) == [DAY] and _state(tmp)["reset"] == []


def test_judge_j1_replaced_salt_never_rotates_out_the_original(world):
    """J1：盐被换掉。之后连跑几天、--keep 2：原盐那份一直在（每天退出码 9）；站长挪走它之后轮换恢复。"""
    tmp = world
    assert _run(tmp, "--date", "2026-11-16").returncode == 0
    (tmp / "src/ledger/views/.salt").write_bytes(secrets.token_bytes(32))
    r = _run(tmp, "--keep", "2", "--date", "2026-11-17")
    assert r.returncode == 9 and "盐和 2026-11-16 那份的不一样" in r.stderr and _state(tmp)["reset"] == ["salt_changed"]
    for day in ("2026-11-18", "2026-11-19"):
        r = _run(tmp, "--keep", "2", "--date", day)
        assert r.returncode == 9 and "重置迹象（和 2026-11-16 那份比）" in r.stderr, r.stderr
        assert "2026-11-16" in _days(tmp) and _state(tmp)["pruned"] == []
    _no_leak(tmp, r)
    shutil.rmtree(_base(tmp) / "2026-11-16")                                                   # 站长确认之后手动挪走
    r = _run(tmp, "--keep", "2", "--date", "2026-11-20")
    assert r.returncode == 0, r.stderr
    assert _days(tmp) == ["2026-11-19", "2026-11-20"]


def test_judge_j2_truncated_user_chain_and_missing_head(world):
    tmp = world
    assert _run(tmp, "--date", "2026-11-15").returncode == 0
    u = tmp / "src/ledger/users/u01"
    (u / "chain.jsonl").write_text("")
    (u / "head.json").unlink()
    r = _run(tmp, "--keep", "1")
    assert r.returncode == 9
    assert sorted(_state(tmp)["reset"]) == ["missing:users/u01/head.json", "not_continued:users/u01/chain.jsonl"]
    assert "users/u01/chain.jsonl 不是 2026-11-15 那份的延续" in r.stderr and "少了 users/u01/head.json" in r.stderr
    assert _days(tmp) == ["2026-11-15", DAY]


def test_rewritten_view_chain_is_not_a_continuation(world):
    tmp = world
    assert _run(tmp, "--date", "2026-11-15").returncode == 0
    (tmp / "src/ledger/views/chain.jsonl").write_text('{"seq": 1, "kind": "view", "note": "REWRITTEN"}\n{"seq": 2}\n')
    r = _run(tmp, "--keep", "1")
    assert r.returncode == 9 and _state(tmp)["reset"] == ["not_continued:views/chain.jsonl"]
    assert _days(tmp) == ["2026-11-15", DAY]


def test_judge_j3_holdings_replaced_by_an_empty_db(world):
    tmp = world
    assert _run(tmp, "--date", "2026-11-15").returncode == 0
    db = tmp / "src/holdings.sqlite"
    db.unlink()
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE positions (ticker TEXT, amount REAL, memo TEXT)")
    con.commit()
    con.close()
    r = _run(tmp, "--keep", "1")
    assert r.returncode == 9 and _state(tmp)["reset"] == ["holdings_emptied"] and "持仓库的业务表变空了" in r.stderr
    assert _days(tmp) == ["2026-11-15", DAY]
    _no_leak(tmp, r)


def test_holdings_that_shrank_by_more_than_half(world):
    tmp = world
    db = tmp / "src/holdings.sqlite"
    con = sqlite3.connect(db)
    con.executemany("INSERT INTO positions VALUES (?, 1.0, ?)", [(str(i), "x" * 200) for i in range(400)])
    con.commit()
    con.close()
    assert _run(tmp, "--date", "2026-11-15").returncode == 0
    db.unlink()
    _mkdb(db).close()                                                                           # 一行，比原来小得多，但不是空的
    r = _run(tmp, "--keep", "1")
    assert r.returncode == 9 and _state(tmp)["reset"] == ["holdings_shrunk"] and "小了一半以上" in r.stderr
    assert _days(tmp) == ["2026-11-15", DAY]


def test_judge_j13_users_dir_emptied(world):
    tmp = world
    assert _run(tmp, "--date", "2026-11-15").returncode == 0
    for u in ("u01", "u02"):
        shutil.move(str(tmp / "src/ledger/users" / u), str(tmp / f"moved_{u}"))
    r = _run(tmp, "--keep", "1")
    assert r.returncode == 9
    st = _state(tmp)
    assert sorted(st["reset"]) == sorted(f"missing:users/{u}/{f}" for u in ("u01", "u02") for f in ("chain.jsonl", "head.json"))
    assert st["items"] == ["salt", "users", "views", "mapping", "holdings"] and st["counts"]["users"] == 0
    assert _days(tmp) == ["2026-11-15", DAY]


def test_a_kind_that_is_no_longer_configured_counts_as_missing(world):
    tmp = world
    assert _run(tmp, "--date", "2026-11-15").returncode == 0
    conf = tmp / "backup.conf"
    conf.write_text("\n".join(ln for ln in conf.read_text().splitlines() if not ln.startswith("views_dir")) + "\n")
    r = _run(tmp, "--keep", "1")
    assert r.returncode == 9 and sorted(_state(tmp)["reset"]) == ["missing:views/chain.jsonl", "missing:views/head.json"]


# ---------------------------------------------------------------------------- 参数和配置
@pytest.mark.parametrize("conf", ["salt=/nonexistent/salt\n", "# 一类都没配置\nremote=gdrivecrypt\n", "colour=blue\n", "salt=relative/path\n",
                                  "users_dir=/nonexistent\n", "this is not key value\n", "holdings_db=/nonexistent.sqlite\n",
                                  "views_dir=/nonexistent\n"])
def test_bad_config_is_exit_2_and_does_nothing(world, conf):
    tmp = world
    (tmp / "backup.conf").write_text(conf)
    r = _run(tmp)
    assert r.returncode == 2
    assert _calls(tmp) == [] and not (_state_dir(tmp) / "status.json").exists()


@pytest.mark.parametrize("args", [("--date", "2026-02-30"), ("--keep", "0"), ("--remote", "bad name"), ("--dest-path", "a/../b"), ("--dest-path", "/abs"),
                                  ("--dest-path", "a//b"), ("--bogus", "x"), ("--keep",), ("--config", "/nonexistent.conf"), ("--remote", "a,b")])
def test_bad_arguments_exit_2(world, args):
    tmp = world
    r = _run(tmp, *args)
    assert r.returncode == 2 and _calls(tmp) == []


def test_command_line_overrides_config(world):
    tmp = world
    _seed(tmp, "2026-11-10", "2026-11-11")
    (tmp / "backup.conf").write_text((tmp / "backup.conf").read_text() + "keep=30\n")
    assert _run(tmp, "--keep", "1").returncode == 0
    assert _days(tmp) == [DAY]


def test_no_leak_on_failure_paths(world):
    tmp = world
    _no_leak(tmp, _run(tmp, FAKE_CORRUPT="1", FAKE_CRYPTCHECK_LIES="1"))
    shutil.rmtree(_base(tmp) / DAY)
    bad = _prev(tmp, "2026-11-13", {"salt/views.salt": b"SALTMARK"})
    (bad / "salt/views.salt").unlink()
    _no_leak(tmp, _run(tmp))


# ---------------------------------------------------------------------------- R1 持仓库被真实路径重建或替换（第 11.1 节）
def _real_store(db: Path, n_txn: int, start: int = 0) -> None:
    """用真的 HoldingsStore 建库（或打开已有的），再写 1 个账户和 n_txn 组 lots、transactions（金额是合成的）。"""
    from quantmind.v2.holdings.store import HoldingsStore
    db.parent.mkdir(parents=True, exist_ok=True)
    HoldingsStore(db)
    c = sqlite3.connect(db)
    now = "2026-11-10T10:00:00"
    if start == 0:
        cols = {r[1] for r in c.execute("PRAGMA table_info(accounts)")}
        if "boards" in cols:
            c.execute("INSERT INTO accounts(name, style_preference, capital, boards, note, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
                      ("示例账户", "稳健", float(AMOUNT), "MAIN", None, now, now))
        else:
            c.execute("INSERT INTO accounts(name, style_preference, capital, note, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                      ("示例账户", "稳健", float(AMOUNT), None, now, now))
    for i in range(start, start + n_txn):
        cur = c.execute("INSERT INTO lots(account_id, ticker, buy_date, shares, price, fees, origin, rationale, tags, note, created_at, updated_at) "
                        "VALUES (1, '600519.SH', '2026-11-10', 100, 1500.5, 5, 'buy', NULL, '[]', '示例', ?, ?)", (now, now))
        c.execute("INSERT INTO transactions(account_id, ticker, type, trade_date, price, shares, fees, lot_id, note, created_at) "
                  "VALUES (1, '600519.SH', 'buy', '2026-11-10', 1500.5, 100, 5, ?, '示例', ?)", (cur.lastrowid, now))
    c.commit()
    c.close()


def _holdings_only(tmp: Path, db: Path) -> None:
    (tmp / "backup.conf").write_text(f"holdings_db={db}\n")


def _set_birth(db: Path, when: str) -> None:
    c = sqlite3.connect(db)
    c.execute("UPDATE schema_migrations SET applied_at = ?", (when,))
    c.commit()
    c.close()


@pytest.mark.parametrize("n_txn", [3, 40])
def test_judge_j3b_holdingsstore_recreates_an_empty_db(world, n_txn):
    """J3b：删掉库，HoldingsStore 发现库不在就新建一个（只有 schema_migrations 有行，大小和原来一样）：退出码 9，好备份保留。"""
    tmp = world
    db = tmp / "h/holdings.sqlite"
    _real_store(db, n_txn)
    _holdings_only(tmp, db)
    assert _run(tmp, "--date", "2026-11-16", "--keep", "1").returncode == 0
    db.unlink()
    from quantmind.v2.holdings.store import HoldingsStore
    HoldingsStore(db)
    r = _run(tmp, "--date", "2026-11-17", "--keep", "1")
    assert r.returncode == 9, r.stderr
    assert {"holdings_emptied", "holdings_seq_regressed"} <= set(_state(tmp)["reset"])
    assert _days(tmp) == ["2026-11-16", "2026-11-17"]
    _no_leak(tmp, r)


def test_judge_j3c_replaced_by_another_nonempty_db_of_similar_size(world):
    tmp = world
    db = tmp / "h/holdings.sqlite"
    _real_store(db, 10)
    _holdings_only(tmp, db)
    assert _run(tmp, "--date", "2026-11-16", "--keep", "1").returncode == 0
    db.unlink()
    _real_store(db, 8)
    r = _run(tmp, "--date", "2026-11-17", "--keep", "1")
    assert r.returncode == 9 and "holdings_seq_regressed" in _state(tmp)["reset"] and "holdings_emptied" not in _state(tmp)["reset"]
    assert _days(tmp) == ["2026-11-16", "2026-11-17"]


def test_all_business_rows_deleted_in_place_is_emptied(world):
    """只有“业务表变空”能发现：同一个库（出生标记、水位都没变），行被删光。schema_migrations 不算业务表。"""
    tmp = world
    db = tmp / "h/holdings.sqlite"
    _real_store(db, 5)
    _holdings_only(tmp, db)
    assert _run(tmp, "--date", "2026-11-16", "--keep", "1").returncode == 0
    c = sqlite3.connect(db)
    for t in ("transactions", "lots", "accounts"):
        c.execute(f"DELETE FROM {t}")
    c.commit()
    c.close()
    r = _run(tmp, "--date", "2026-11-17", "--keep", "1")
    assert r.returncode == 9 and _state(tmp)["reset"] == ["holdings_emptied"]


def test_replaced_by_a_bigger_other_db_is_caught_by_the_birth_marker(world):
    """只有出生标记能发现：换成另一个库，行更多、水位更高、更大，但第一次迁移的时刻不同。"""
    tmp = world
    db = tmp / "h/holdings.sqlite"
    _real_store(db, 5)
    _set_birth(db, "2026-01-01T09:00:00")
    _holdings_only(tmp, db)
    assert _run(tmp, "--date", "2026-11-16", "--keep", "1").returncode == 0
    db.unlink()
    _real_store(db, 20)
    _set_birth(db, "2026-11-17T09:00:00")
    r = _run(tmp, "--date", "2026-11-17", "--keep", "1")
    assert r.returncode == 9 and _state(tmp)["reset"] == ["holdings_replaced"] and "出生标记" in r.stderr
    assert _days(tmp) == ["2026-11-16", "2026-11-17"]
    for text in (r.stderr, (tmp / "backup.log").read_text(encoding="utf-8"), json.dumps(_state(tmp))):
        assert "2026-01-01T09:00:00" not in text and hashlib.sha256(b"2026-01-01T09:00:00").hexdigest()[:16] not in text
    ok = _plain(tmp, "2026-11-16")["OK"].decode()
    assert f"meta holdings_birth {hashlib.sha256(b'2026-01-01T09:00:00').hexdigest()}" in ok   # 只在加密的 OK 里，而且是哈希


def test_old_copy_of_the_same_db_is_caught_by_the_watermark(world):
    """只有水位能发现：换回同一个库的旧拷贝（出生标记相同、不是空的、大小相同），自增水位回退了。"""
    tmp = world
    db = tmp / "h/holdings.sqlite"
    _real_store(db, 5)
    shutil.copy(db, tmp / "old_copy.sqlite")
    _real_store(db, 5, start=5)
    _holdings_only(tmp, db)
    assert _run(tmp, "--date", "2026-11-16", "--keep", "1").returncode == 0
    shutil.copy(tmp / "old_copy.sqlite", db)
    r = _run(tmp, "--date", "2026-11-17", "--keep", "1")
    assert r.returncode == 9 and _state(tmp)["reset"] == ["holdings_seq_regressed"] and "lots 表的自增水位" in r.stderr


def test_legacy_ok_without_meta_falls_back_to_counting_the_old_db(world):
    """旧格式的 OK（没有 meta 行）：这次 0 行时，下载那份库来数业务表的行数。"""
    tmp = world
    old = tmp / "old.sqlite"
    _mkdb(old).close()
    _prev(tmp, "2026-11-15", {"holdings/holdings.sqlite": old.read_bytes()})                   # _ok_text 不写 meta 行
    db = tmp / "src/holdings.sqlite"
    db.unlink()
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE positions (ticker TEXT, amount REAL, memo TEXT)")
    c.commit()
    c.close()
    _holdings_only(tmp, db)
    r = _run(tmp, "--keep", "1")
    assert r.returncode == 9 and _state(tmp)["reset"] == ["holdings_emptied"]
    assert any(c.endswith(f"cat gdrivecrypt:{DESTP}/2026-11-15/holdings/holdings.sqlite") for c in _calls(tmp))


def test_normal_holdings_growth_with_the_real_store_is_not_a_reset(world):
    tmp = world
    db = tmp / "h/holdings.sqlite"
    _real_store(db, 5)
    _holdings_only(tmp, db)
    assert _run(tmp, "--date", "2026-11-16", "--keep", "1").returncode == 0
    _real_store(db, 3, start=5)
    c = sqlite3.connect(db)
    c.execute("DELETE FROM transactions WHERE id = 1")                                          # 删一条也不算：水位不回退、不是空的
    c.commit()
    c.execute("VACUUM")
    c.close()
    r = _run(tmp, "--date", "2026-11-17", "--keep", "1")
    assert r.returncode == 0, r.stderr
    assert _days(tmp) == ["2026-11-17"]


# ---------------------------------------------------------------------------- P3-a、P3-c
def test_todays_ok_missing_from_the_listing_is_confirmed_by_cat(world):
    """P3-a：当天目录的列表漏了 OK，覆盖之前再 cat 一次，读到了 → 退出码 10，什么都不传。"""
    tmp = world
    assert _run(tmp).returncode == 0
    before = _plain(tmp)
    n = len(_calls(tmp))
    r = _run(tmp, FAKE_LSF_DROP="OK")
    assert r.returncode == 10 and "单独再读一次读到了" in r.stderr
    assert _plain(tmp) == before and not any(" sync " in c or " copyto " in c for c in _calls(tmp)[n:])


def test_user_chains_are_copied_before_the_views_chain(world):
    """P3-c：先用户链、后视图链（第 10.1 节）。用垫片记下 cp 的顺序。"""
    tmp = world
    shim = tmp / "shim"
    shim.mkdir()
    (shim / "cp").write_text('#!/bin/bash\necho "$*" >> "$CP_LOG"\nexec /bin/cp "$@"\n')
    (shim / "cp").chmod(0o755)
    env = _env(tmp, CP_LOG=str(tmp / "cp.log"))
    env["PATH"] = f"{shim}:{env['PATH']}"
    r = subprocess.run(_argv(tmp), env=env, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stderr
    order = ["views" if "/views/chain.jsonl" in ln else "users" for ln in (tmp / "cp.log").read_text().splitlines() if "chain.jsonl" in ln]
    assert order == ["users", "users", "views"]


# ---------------------------------------------------------------------------- P3-b --accept-reset（第 11.3 节）
def _salt_reset(tmp: Path) -> None:
    """J1 的开头：11-16 正常备份；换掉盐；11-17 报退出码 9。"""
    assert _run(tmp, "--date", "2026-11-16").returncode == 0
    (tmp / "src/ledger/views/.salt").write_bytes(secrets.token_bytes(32))
    assert _run(tmp, "--date", "2026-11-17", "--keep", "1").returncode == 9


def test_accept_reset_makes_today_the_baseline_and_rotation_resumes(world):
    tmp = world
    _salt_reset(tmp)
    n = len(_calls(tmp))
    r = _run_tty(tmp, "--accept-reset", "--date", "2026-11-17", "--keep", "1")
    assert r.returncode == 0, r.stderr
    assert "salt_changed" in r.stderr and "输入 yes" in r.stderr and "站长确认了这些变化" in r.stderr
    assert re.search(r"^输入 yes 之后会马上删掉这些备份（删了不能恢复）：2026-11-16$", r.stderr, re.M)   # P3-1；整行匹配（N3 / X02）
    assert not any(" sync " in c or " copyto " in c for c in _calls(tmp)[n:])                 # 不上传新东西
    assert _days(tmp) == ["2026-11-17"] and _state(tmp)["pruned"] == ["2026-11-16"] and _state(tmp)["baseline"] == "2026-11-17"
    assert _no_baseline(tmp) and "基线文件没有用了，已删掉" in r.stderr                             # 基线之前的都删光了：基线文件用完就删
    r = _run(tmp, "--date", "2026-11-18", "--keep", "1")                                         # 之后的 cron 照常
    assert r.returncode == 0, r.stderr
    assert _days(tmp) == ["2026-11-18"]


def test_accept_reset_needs_the_word_yes(world):
    tmp = world
    _salt_reset(tmp)
    r = _run_tty(tmp, "--accept-reset", "--date", "2026-11-17", "--keep", "1", answer="y\n")
    assert r.returncode == 9 and "没有输入 yes" in r.stderr
    assert _no_baseline(tmp) and _days(tmp) == ["2026-11-16", "2026-11-17"]


def test_accept_reset_cannot_run_without_a_terminal(world):
    """cron 和管道的标准输入不是终端：退出码 2，一次 rclone 都不调用。"""
    tmp = world
    _salt_reset(tmp)
    n = len(_calls(tmp))
    r = subprocess.run(_argv(tmp, "--accept-reset", "--date", "2026-11-17"), capture_output=True, text=True, timeout=120,
                       env=_env(tmp, QM_BACKUP_TODAY="2026-11-17"), input="yes\n")
    assert r.returncode == 2 and "只能由站长在终端里交互运行" in r.stderr
    assert _calls(tmp)[n:] == [] and _no_baseline(tmp)


def test_accept_reset_needs_a_valid_backup_today(world):
    tmp = world
    _salt_reset(tmp)
    r = _run_tty(tmp, "--accept-reset", "--date", "2026-11-18")
    assert r.returncode == 2 and "还没有带 OK 的备份" in r.stderr and _no_baseline(tmp)


def test_accept_reset_with_nothing_to_accept_changes_nothing(world):
    tmp = world
    assert _run(tmp, "--date", "2026-11-16").returncode == 0
    r = _run_tty(tmp, "--accept-reset", "--date", "2026-11-16")
    assert r.returncode == 0 and "不需要确认" in r.stderr and _no_baseline(tmp)


def test_baseline_lets_a_later_cron_run_rotate_out_older_backups(world):
    """--keep 2：确认那天还不用轮换；第二天 cron 轮换到基线之前的那份（原盐）时不再比对，照常删掉。没有基线就会一直退出码 9。"""
    tmp = world
    assert _run(tmp, "--date", "2026-11-16", "--keep", "2").returncode == 0
    (tmp / "src/ledger/views/.salt").write_bytes(secrets.token_bytes(32))
    assert _run(tmp, "--date", "2026-11-17", "--keep", "2").returncode == 9
    r = _run_tty(tmp, "--accept-reset", "--date", "2026-11-17", "--keep", "2")
    assert r.returncode == 0, r.stderr
    assert re.search(r"^输入 yes 之后不会删任何备份（还没到 keep 的份数）；但确认之后，早于基线 2026-11-17 的备份"     # P3-1、N5
                     r"以后轮换时会不经比对就删掉$", r.stderr, re.M), r.stderr
    assert _days(tmp) == ["2026-11-16", "2026-11-17"] and _state(tmp)["pruned"] == []
    lines = _bfile(tmp).read_text().splitlines()                                                # P3-2：记写入时间和目的地
    assert lines[0] == "baseline=2026-11-17" and lines[1].startswith("written_at=2") and lines[2] == f"dest=gdrivecrypt:{DESTP}"
    assert lines[3] == "reasons=salt_changed" and _bfile(tmp).stat().st_mode & 0o777 == 0o600
    assert lines[4] == f"ok_sha256={_ok_sha(tmp, '2026-11-17')}"                               # 第 15.1 节：绑定到那一份备份的 OK
    r = _run(tmp, "--date", "2026-11-18", "--keep", "2")
    assert r.returncode == 0, r.stderr
    assert _days(tmp) == ["2026-11-17", "2026-11-18"] and _state(tmp)["pruned"] == ["2026-11-16"]
    assert _no_baseline(tmp)                                                                    # 基线之前的都删光了：基线文件用完就删


def test_baseline_only_covers_backups_older_than_it(world):
    """基线之后再出现的重置迹象照样报 9：基线只让更早的备份不再比对。"""
    tmp = world
    _salt_reset(tmp)
    assert _run_tty(tmp, "--accept-reset", "--date", "2026-11-17", "--keep", "1").returncode == 0
    (tmp / "src/ledger/users/u01/chain.jsonl").write_text("")
    r = _run(tmp, "--date", "2026-11-18", "--keep", "1")
    assert r.returncode == 9 and "not_continued:users/u01/chain.jsonl" in _state(tmp)["reset"]
    assert _days(tmp) == ["2026-11-17", "2026-11-18"]


# ---------------------------------------------------------------------------- 第 13.2 节：N15、P19、基线校验、按目的地、测试钩子
def test_normal_run_in_a_terminal_never_offers_to_accept(world):
    """N15：普通运行（不带 --accept-reset），哪怕在终端里、哪怕输入了 yes，有重置迹象就是退出码 9：不提示、不写基线、不删。"""
    tmp = world
    assert _run(tmp, "--date", "2026-11-16").returncode == 0
    (tmp / "src/ledger/views/.salt").write_bytes(secrets.token_bytes(32))
    r = _run_tty(tmp, "--date", "2026-11-17", "--keep", "1", answer="yes\n")
    assert r.returncode == 9 and "输入 yes" not in r.stderr
    assert _no_baseline(tmp) and _days(tmp) == ["2026-11-16", "2026-11-17"] and _state(tmp)["pruned"] == []


def test_accept_reset_lists_every_sign_and_every_date_it_will_delete(world):
    """P19：迹象分别来自上一份（链被截短）和更早的一份（盐不同、链被截短）时，提示里全部列出来；P3-1：列出要删的日期。"""
    tmp = world
    assert _run(tmp, "--date", "2026-11-15", "--keep", "1").returncode == 0
    (tmp / "src/ledger/views/.salt").write_bytes(secrets.token_bytes(32))
    assert _run(tmp, "--date", "2026-11-16", "--keep", "1").returncode == 9
    (tmp / "src/ledger/users/u01/chain.jsonl").write_text("")
    assert _run(tmp, "--date", "2026-11-17", "--keep", "1").returncode == 9
    r = _run_tty(tmp, "--accept-reset", "--date", "2026-11-17", "--keep", "1", answer="no\n")
    assert r.returncode == 9
    prompt = r.stderr.split("现在的数据有下面这些变化", 1)[1]
    assert "salt_changed" in prompt and "not_continued:users/u01/chain.jsonl" in prompt           # 盐的变化只有和 11-15 比才看得出来
    assert re.search(r"^输入 yes 之后会马上删掉这些备份（删了不能恢复）：2026-11-15 2026-11-16$", prompt, re.M)   # 整行匹配（X02）
    assert _days(tmp) == ["2026-11-15", "2026-11-16", "2026-11-17"] and _no_baseline(tmp)


def _write_bfile(tmp: Path, content: str) -> None:
    _state_dir(tmp).mkdir(parents=True, exist_ok=True)
    _bfile(tmp).write_text(content)


@pytest.mark.parametrize(("content", "why"), [
    ("baseline=2026-11-30\nwritten_at=x\ndest=gdrivecrypt:quantmind_sensitive\n", "晚于今天"),
    ("baseline=2026-13-01\nwritten_at=x\ndest=gdrivecrypt:quantmind_sensitive\n", "格式不对"),
    ("baseline=2026-11-01\nwritten_at=x\ndest=gdrivecrypt:quantmind_sensitive\n", "早于最早一份有效备份"),
    ("baseline=2026-11-16\nwritten_at=x\ndest=gdrivecrypt:other_trial\n", "目的地不是这次的"),
    ("baseline=2026-11-16\n", "目的地不是这次的"),                                                # 没有 dest= 行（N3 / X01）
    ("garbage\n", "格式不对")])
def test_a_bad_baseline_file_is_refused_with_exit_9(world, content, why):
    """P3-2（J19）：基线日期晚于今天、早于最早一份有效备份、格式不对、记的目的地不同：不用它，退出码 9，什么都不删。"""
    tmp = world
    _seed(tmp, "2026-11-15", "2026-11-16")
    _write_bfile(tmp, content)
    r = _run(tmp, "--date", "2026-11-17", "--keep", "1")
    assert r.returncode == 9 and "baseline_invalid" in _state(tmp)["reset"] and why in r.stderr, r.stderr
    assert _days(tmp) == ["2026-11-15", "2026-11-16", "2026-11-17"] and _state(tmp)["pruned"] == []


def test_baselines_are_kept_per_destination(world):
    """P3-3：对一个目的地确认的基线，不会被另一个目的地（例如试验目录）拿去用。"""
    tmp = world
    trial = "quantmind_trial"
    for dp in (DESTP, trial):
        assert _run(tmp, "--date", "2026-11-16", "--keep", "2", "--dest-path", dp).returncode == 0
    (tmp / "src/ledger/views/.salt").write_bytes(secrets.token_bytes(32))
    for dp in (DESTP, trial):
        assert _run(tmp, "--date", "2026-11-17", "--keep", "2", "--dest-path", dp).returncode == 9
    assert _run_tty(tmp, "--accept-reset", "--date", "2026-11-17", "--keep", "2").returncode == 0
    assert [p.name for p in _state_dir(tmp).glob("baseline*")] == [_bfile(tmp).name]
    r = _run(tmp, "--date", "2026-11-18", "--keep", "2", "--dest-path", trial)               # 试验目录没有确认过：照样 9，原盐那份不删
    assert r.returncode == 9 and "salt_changed" in _state(tmp)["reset"]
    assert sorted(p.name for p in (tmp / "fake/gdrivecrypt" / trial).iterdir()) == ["2026-11-16", "2026-11-17", "2026-11-18"]
    r = _run(tmp, "--date", "2026-11-18", "--keep", "2")                                       # 主目录确认过：照常轮换
    assert r.returncode == 0, r.stderr
    assert _days(tmp) == ["2026-11-17", "2026-11-18"]


@pytest.mark.parametrize("hook", ["QM_RCLONE", "QM_PY", "QM_CRYPT_BACKUP_STATE_DIR", "QM_BACKUP_TODAY", "QM_CRYPT_TMP"])
def test_test_hooks_are_refused_in_production(world, hook):
    """P3-6：没有 QM_BACKUP_TEST=1 时设了测试钩子：退出码 2，日志写变量名，什么都不做（rclone 配置故意指到不存在的文件，
    万一走过了这一关也会在调用 rclone 之前停下）。"""
    tmp = world
    values = {"QM_RCLONE": str(tmp / "bin/rclone"), "QM_PY": sys.executable, "QM_CRYPT_BACKUP_STATE_DIR": str(tmp / "state2"),
              "QM_BACKUP_TODAY": DAY, "QM_CRYPT_TMP": str(tmp / "shm")}
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp / "home"), "FAKE_ROOT": str(tmp / "fake"), "FAKE_CALLS": str(tmp / "calls.txt"),
           "TMPDIR": str(tmp), hook: values[hook]}
    r = subprocess.run(_argv(tmp, "--rclone-config", str(tmp / "nonexistent.conf")), capture_output=True, text=True, env=env, timeout=120,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 2 and "正式运行不认测试钩子" in r.stderr and hook in r.stderr
    assert _calls(tmp) == [] and not _base(tmp).exists() and not (_state_dir(tmp) / "status.json").exists()


@pytest.mark.parametrize("value", ["0", "", "yes", "11", "1x"])                                   # 11、1x：N3 / X04
def test_qm_backup_test_must_be_exactly_1(world, value):
    tmp = world
    r = _run(tmp, "--rclone-config", str(tmp / "nonexistent.conf"), QM_BACKUP_TEST=value)     # 万一过了这一关，也会在调用 rclone 之前停下
    assert r.returncode == 2 and "QM_BACKUP_TEST 只能不设，或者设成 1" in r.stderr and _calls(tmp) == []


def test_log_and_status_record_today_and_active_hooks(world):
    tmp = world
    r = _run(tmp)
    assert r.returncode == 0, r.stderr
    st = _state(tmp)
    assert st["today"] == DAY and st["test_hooks"] == ["QM_RCLONE", "QM_PY", "QM_BACKUP_TODAY", "QM_CRYPT_TMP"]
    assert f"今天（悉尼）={DAY}；测试钩子：QM_RCLONE QM_PY QM_BACKUP_TODAY QM_CRYPT_TMP" in (tmp / "backup.log").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------- 第 14 节：N1、N5、N6
def _salted_pair(tmp: Path) -> None:
    """Judge K4 的准备：11-15、11-16 两份原盐备份，然后换盐。"""
    _seed(tmp, "2026-11-15", "2026-11-16")
    (tmp / "src/ledger/views/.salt").write_bytes(secrets.token_bytes(32))


@pytest.mark.parametrize(("baseline", "today"), [("2026-11-17", "2026-11-17"),                # K4a：基线写成今天
                                                 ("2026-11-17", "2026-11-18")])               # K4b：基线写成上一份之后的空档日
def test_judge_k4_forged_baseline_today_or_in_a_gap_does_not_rotate_out_the_old_salt(world, baseline, today):
    """N1：手写的基线写成今天，或写成上一份备份之后、没有备份的那一天：不用它（baseline_invalid），退出码 9，原盐备份一份不删。"""
    tmp = world
    _salted_pair(tmp)
    _write_bfile(tmp, f"baseline={baseline}\nwritten_at=x\ndest=gdrivecrypt:{DESTP}\n")
    r = _run(tmp, "--date", today, "--keep", "1")
    assert r.returncode == 9, r.stderr
    st = _state(tmp)
    assert "baseline_invalid" in st["reset"] and "salt_changed" in st["reset"] and st["pruned"] == []
    assert {"2026-11-15", "2026-11-16"} <= set(_days(tmp))


def test_a_baseline_whose_backup_was_deleted_by_hand_explains_the_way_out(world):
    """N5（Judge K6）：确认之后，站长手动删掉了基线当天的备份：之后每天退出码 9、不轮换；日志说清怎么回事，以及用 --accept-reset 恢复。
    再确认一次之后恢复正常。"""
    tmp = world
    _seed(tmp, "2026-11-12", "2026-11-13")
    (tmp / "src/ledger/views/.salt").write_bytes(secrets.token_bytes(32))
    assert _run(tmp, "--date", "2026-11-14", "--keep", "5").returncode == 9
    assert _run_tty(tmp, "--accept-reset", "--date", "2026-11-14", "--keep", "5").returncode == 0
    assert _bfile(tmp).read_text().startswith("baseline=2026-11-14\n")
    shutil.rmtree(_base(tmp) / "2026-11-14")                                                      # 站长手动删掉了基线当天的备份
    r = _run(tmp, "--date", "2026-11-15", "--keep", "5")
    assert r.returncode == 9 and "baseline_invalid" in _state(tmp)["reset"]
    line = next(ln for ln in r.stderr.splitlines() if "不是任何一份现存有效备份的日期" in ln)   # 说明要写在这一行里（Z06）
    assert "手动删掉了基线当天的备份" in line and "--accept-reset" in line, line
    assert _run_tty(tmp, "--accept-reset", "--date", "2026-11-15", "--keep", "5").returncode == 0
    assert _run(tmp, "--date", "2026-11-16", "--keep", "5").returncode == 0


def test_the_legacy_baseline_file_is_mentioned_in_the_log(world):
    """N6：078faf0 那一版写的旧文件名 baseline 不按目的地区分，不再使用；但不能悄悄忽略，日志写一行。"""
    tmp = world
    _state_dir(tmp).mkdir(parents=True)
    (_state_dir(tmp) / "baseline").write_text("baseline=2026-11-10\naccepted_at=x\nreasons=salt_changed\n")
    r = _run(tmp)
    assert r.returncode == 0, r.stderr
    assert f"旧格式的基线文件 {_state_dir(tmp)}/baseline" in (tmp / "backup.log").read_text(encoding="utf-8")


def test_reset_codes_are_not_repeated(world):
    """N6：和两份旧备份各比出一次 salt_changed，status.json 的 reset 里只出现一次。"""
    tmp = world
    _salted_pair(tmp)
    r = _run(tmp, "--date", "2026-11-17", "--keep", "1")
    assert r.returncode == 9
    assert _state(tmp)["reset"] == ["salt_changed"]
    assert r.stderr.count("重置迹象（和 2026-11-1") == 2                                          # 日志里两份各记一次


# ---------------------------------------------------------------------------- 第 15 节：N7、N8、N9
def _ok_sha(tmp: Path, day: str) -> str:
    """那一份备份的 OK 记号（解密后）的 sha256：--accept-reset 写进基线文件的 ok_sha256。"""
    return hashlib.sha256(_plain(tmp, day)["OK"]).hexdigest()


def test_judge_f1_forged_baseline_today_cannot_skip_the_comparison_in_accept_reset(world):
    """N7 F1：伪造的基线写成今天，站长照日志提示跑 --accept-reset、准备回答 no：必须弹提示、列出 salt_changed，
    回答 no 就退出码 9，一份不删（原来不弹提示就删掉了 11-15、11-16）。"""
    tmp = world
    _salted_pair(tmp)
    _write_bfile(tmp, f"baseline=2026-11-17\nwritten_at=x\ndest=gdrivecrypt:{DESTP}\n")
    assert _run(tmp, "--date", "2026-11-17", "--keep", "1").returncode == 9
    r = _run_tty(tmp, "--accept-reset", "--date", "2026-11-17", "--keep", "1", answer="no\n")
    assert r.returncode == 9, r.stderr
    prompt = r.stderr.split("现在的数据有下面这些变化", 1)[1]
    assert "salt_changed" in prompt and "2026-11-15 2026-11-16" in prompt
    assert _days(tmp) == ["2026-11-15", "2026-11-16", "2026-11-17"] and _state(tmp)["pruned"] == []


def test_judge_g2_forged_baseline_today_is_replaced_by_a_real_one_only_after_yes(world):
    """N7 G2：同样的伪造，keep 9：--accept-reset 也要弹提示；站长回答 yes 之后，基线文件是新写的，带今天那份的 ok_sha256。"""
    tmp = world
    _salted_pair(tmp)
    _write_bfile(tmp, f"baseline=2026-11-17\nwritten_at=x\ndest=gdrivecrypt:{DESTP}\n")
    assert _run(tmp, "--date", "2026-11-17", "--keep", "9").returncode == 9
    r = _run_tty(tmp, "--accept-reset", "--date", "2026-11-17", "--keep", "9")
    assert r.returncode == 0, r.stderr
    assert "salt_changed" in r.stderr.split("现在的数据有下面这些变化", 1)[1]
    assert f"ok_sha256={_ok_sha(tmp, '2026-11-17')}" in _bfile(tmp).read_text().splitlines()


@pytest.mark.parametrize("ok_line", ["", "ok_sha256=" + "0" * 64 + "\n"])
def test_judge_f2_forged_baseline_on_the_first_new_salt_backup_is_refused(world, ok_line):
    """N7 F2：换盐那天退出码 9 拦下了，但新盐备份已经传上去；第二天伪造基线写成那一天。没有 ok_sha256，或者写错：
    baseline_invalid，退出码 9，一份不删（原来能过所有检查，11-15、11-16、11-17 全被删）。"""
    tmp = world
    _salted_pair(tmp)
    assert _run(tmp, "--date", "2026-11-17", "--keep", "1").returncode == 9
    _write_bfile(tmp, f"baseline=2026-11-17\nwritten_at=x\ndest=gdrivecrypt:{DESTP}\n{ok_line}")
    r = _run(tmp, "--date", "2026-11-18", "--keep", "1")
    assert r.returncode == 9, r.stderr
    assert "baseline_invalid" in _state(tmp)["reset"] and _state(tmp)["pruned"] == []
    assert "标识" in r.stderr
    assert _days(tmp) == ["2026-11-15", "2026-11-16", "2026-11-17", "2026-11-18"]


def test_judge_j1_a_new_reset_after_the_baseline_is_still_caught(world):
    """N8 J1：确认（keep 2，基线 11-17）之后，11-18 又换了一次盐：上一份就是基线当天那份，必须照样比对：退出码 9，11-16、11-17 都不删。"""
    tmp = world
    assert _run(tmp, "--date", "2026-11-16", "--keep", "2").returncode == 0
    (tmp / "src/ledger/views/.salt").write_bytes(secrets.token_bytes(32))
    assert _run(tmp, "--date", "2026-11-17", "--keep", "2").returncode == 9
    assert _run_tty(tmp, "--accept-reset", "--date", "2026-11-17", "--keep", "2").returncode == 0
    (tmp / "src/ledger/views/.salt").write_bytes(secrets.token_bytes(32))
    r = _run(tmp, "--date", "2026-11-18", "--keep", "2")
    assert r.returncode == 9 and "salt_changed" in _state(tmp)["reset"], r.stderr
    assert _days(tmp) == ["2026-11-16", "2026-11-17", "2026-11-18"] and _state(tmp)["pruned"] == []


def test_judge_y2_a_partial_folder_cannot_be_the_baseline(world):
    """N8 Y2（F3）：基线写成一个残缺目录（没有 OK）的日期：baseline_invalid，退出码 9，一份不删。"""
    tmp = world
    _salted_pair(tmp)
    _prev(tmp, "2026-11-17", ok=False)
    _write_bfile(tmp, f"baseline=2026-11-17\nwritten_at=x\ndest=gdrivecrypt:{DESTP}\nok_sha256={'1' * 64}\n")
    r = _run(tmp, "--date", "2026-11-18", "--keep", "1")
    assert r.returncode == 9 and "baseline_invalid" in _state(tmp)["reset"]
    assert {"2026-11-15", "2026-11-16", "2026-11-17"} <= set(_days(tmp)) and _state(tmp)["pruned"] == []


def test_judge_y2_an_invalid_backup_cannot_be_the_baseline_even_with_its_ok_hash(world):
    """N8 Y2（F4）：基线写成一份无效备份（OK 和目录对不上）的日期，ok_sha256 就填那份 OK 的 sha256：
    有无效备份时优先报退出码 6，但 reset 里必须有 baseline_invalid，一份不删。"""
    tmp = world
    _salted_pair(tmp)
    bad = _prev(tmp, "2026-11-17", {"salt/views.salt": b"x", "holdings/holdings.sqlite": b"y"})
    (bad / "holdings/holdings.sqlite").unlink()
    _write_bfile(tmp, f"baseline=2026-11-17\nwritten_at=x\ndest=gdrivecrypt:{DESTP}\nok_sha256={_ok_sha(tmp, '2026-11-17')}\n")
    r = _run(tmp, "--date", "2026-11-18", "--keep", "1")
    assert r.returncode == 6, r.stderr
    st = _state(tmp)
    assert "baseline_invalid" in st["reset"] and st["invalid"] == ["2026-11-17"] and st["pruned"] == []


def test_a_second_accept_reset_on_the_same_day_asks_again_without_calling_the_real_baseline_invalid(world):
    """N7 第 1 条的代价（Judge 的 Y1 方向）：同一天第二次 --accept-reset 不借用刚写的基线，要再答一次 yes；
    但那份基线是真的（带对得上的 ok_sha256），提示里只能有 salt_changed，不能把它说成 baseline_invalid。"""
    tmp = world
    assert _run(tmp, "--date", "2026-11-16", "--keep", "2").returncode == 0
    (tmp / "src/ledger/views/.salt").write_bytes(secrets.token_bytes(32))
    assert _run(tmp, "--date", "2026-11-17", "--keep", "2").returncode == 9
    assert _run_tty(tmp, "--accept-reset", "--date", "2026-11-17", "--keep", "2").returncode == 0
    r = _run_tty(tmp, "--accept-reset", "--date", "2026-11-17", "--keep", "2", answer="no\n")
    assert r.returncode == 9, r.stderr
    listed = [ln.strip() for ln in r.stderr.split("现在的数据有下面这些变化", 1)[1].splitlines()[1:] if ln.startswith("  ")]
    assert listed == ["salt_changed"], listed
    assert "已有的基线 2026-11-17 不用来跳过比对" in r.stderr


def test_judge_g1_the_will_delete_prompt_also_names_older_backups_left_for_later(world):
    """N9 G1：keep 2，11-14、11-15、11-16 三份旧备份，换盐后确认：提示里“会马上删掉”那一行也要说剩下的 11-16 以后会不经比对就删掉。"""
    tmp = world
    _seed(tmp, "2026-11-14", "2026-11-15", "2026-11-16")
    (tmp / "src/ledger/views/.salt").write_bytes(secrets.token_bytes(32))
    assert _run(tmp, "--date", "2026-11-17", "--keep", "2").returncode == 9
    r = _run_tty(tmp, "--accept-reset", "--date", "2026-11-17", "--keep", "2", answer="no\n")
    assert r.returncode == 9
    assert re.search(r"^输入 yes 之后会马上删掉这些备份（删了不能恢复）：2026-11-14 2026-11-15；"
                     r"另外 2026-11-16 以后轮换时会不经比对就删掉$", r.stderr, re.M), r.stderr


# ---------------------------------------------------------------------------- 第 16 节：N11
@pytest.mark.parametrize("case", ["older_baseline", "baseline_is_prev"])
def test_judge_h4_accept_reset_compares_backups_before_an_older_valid_baseline(world, case):
    """N11（Judge 探针 H4，杀变异 K2）：已有的基线是更早的一份有效备份（11-17，不是今天）时，--accept-reset 也不借用它：
    基线之前的 11-15、11-16，以及基线当天的 11-17，都照样比对，迹象都列出来；回答 no 就退出码 9，一份不删。
    N12（杀变异 L2）：baseline_is_prev——11-17 确认之后 11-18 直接换盐、当天确认，上一份就是基线 11-17，也一样不借用。"""
    tmp = world
    _seed(tmp, "2026-11-15", "2026-11-16")
    (tmp / "src/ledger/views/.salt").write_bytes(secrets.token_bytes(32))
    assert _run(tmp, "--date", "2026-11-17", "--keep", "9").returncode == 9
    assert _run_tty(tmp, "--accept-reset", "--date", "2026-11-17", "--keep", "9").returncode == 0
    assert _bfile(tmp).read_text().startswith("baseline=2026-11-17\n")
    if case == "older_baseline":
        assert _run(tmp, "--date", "2026-11-18", "--keep", "9").returncode == 0
        today, compared = "2026-11-19", ("2026-11-15", "2026-11-16", "2026-11-17", "2026-11-18")
    else:
        today, compared = "2026-11-18", ("2026-11-15", "2026-11-16", "2026-11-17")
    (tmp / "src/ledger/views/.salt").write_bytes(secrets.token_bytes(32))
    assert _run(tmp, "--date", today, "--keep", "9").returncode == 9
    r = _run_tty(tmp, "--accept-reset", "--date", today, "--keep", "1", answer="no\n")
    assert r.returncode == 9, r.stderr
    assert "已有的基线 2026-11-17 不用来跳过比对" in r.stderr
    for d in compared:                                                                          # 基线之前、基线当天、之后：都比了
        assert f"重置迹象（和 {d} 那份比）：盐和 {d} 那份的不一样" in r.stderr, d
    assert re.search(rf"^输入 yes 之后会马上删掉这些备份（删了不能恢复）：{' '.join(compared)}$", r.stderr, re.M), r.stderr
    assert _days(tmp) == [*compared, today] and _state(tmp)["pruned"] == []
