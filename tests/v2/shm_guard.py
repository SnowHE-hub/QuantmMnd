"""/dev/shm 上的测试夹具目录，测试进程被强杀也会删掉（Judge C12 复核的 S2-6；预登记 W23.3 第 6 条）.

pytest 的超时（timeout_method = "thread"）到点时直接 os._exit，外面的 timeout、变异脚本用的是 SIGKILL：这两种情况下
finally 和夹具的收尾都不会执行，带合成金额的夹具目录就留在内存文件系统上。所以另起一个看守进程：

- 它在自己的会话里（不随测试进程的进程组一起收到信号），忽略 SIGTERM、SIGINT、SIGHUP；
- 测试进程手里拿着一根管道的写端，每建一个夹具目录就写一行登记，正常收尾时写一行注销；
- 测试进程一死（不管怎么死），管道读到 EOF，看守进程删掉还登记着的目录，然后退出。

只删 /dev/shm 下以 qm- 开头、由这里建出来的目录。整个控制组被一起 SIGKILL（systemd 停掉单元）时看守进程也会死，那种情况它挡不住；
目录建好、还没登记就被杀也一样。所以目录名里编进建目录的进程号（<前缀>p<进程号>-<随机>），测试会话开始时和看守进程起来时
各清扫一次：名字里的进程已经不在、属主是自己的夹具目录删掉（Judge C12 复核的 S3-4；预登记 W23.4 第 4 条）。
"""
from __future__ import annotations

import atexit
import contextlib
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = "/dev/shm"
PREFIX = "qm-"
NAME = re.compile(r"^qm-[a-z0-9-]*-p(\d+)-[a-z0-9_]+$")     # mkdtemp 建出来的名字：<前缀>p<进程号>-<随机>
_REAPER = r"""
import os, shutil, signal, sys
for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
    signal.signal(s, signal.SIG_IGN)
root, prefix = sys.argv[1], sys.argv[2]
live = set()
for line in sys.stdin.buffer:
    op, p = line[:1], line[1:].rstrip(b"\n").decode("utf-8", "surrogateescape")
    if op == b"+":
        live.add(p)
    elif op == b"-":
        live.discard(p)
for p in live:
    if os.path.dirname(p) == root and os.path.basename(p).startswith(prefix) and not os.path.islink(p):
        shutil.rmtree(p, ignore_errors=True)
"""
_state: dict = {"proc": None, "pid": None}


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:                                    # 没有权限发信号：进程在，是别人的
        return True
    return True


def sweep(root: str = ROOT) -> list[str]:
    """删掉上一次被强杀的测试留下的夹具目录：名字是 <前缀>p<进程号>-<随机>、属主是自己、那个进程已经不在。返回删掉的名字。

    进程号还活着的不删（可能是另一个正在跑的测试会话；进程号被复用时宁可留着）。名字不符合格式的、不是目录的、别人的都不动。
    """
    removed = []
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return removed
    for name in names:
        m = NAME.match(name)
        if not m:
            continue
        p = os.path.join(root, name)
        try:
            st = os.lstat(p)
        except OSError:
            continue
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or _alive(int(m.group(1))):
            continue
        shutil.rmtree(p, ignore_errors=True)
        removed.append(name)
    return removed


def _reaper() -> subprocess.Popen:
    if _state["proc"] is None or _state["pid"] != os.getpid() or _state["proc"].poll() is not None:
        sweep()
        _state["proc"] = subprocess.Popen([sys.executable, "-I", "-c", _REAPER, ROOT, PREFIX], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                          stderr=subprocess.DEVNULL, start_new_session=True, cwd="/")
        _state["pid"] = os.getpid()
        atexit.register(_close, _state["proc"])
    return _state["proc"]


def _close(proc: subprocess.Popen) -> None:
    with contextlib.suppress(OSError, ValueError, subprocess.TimeoutExpired):
        proc.stdin.close()
        proc.wait(timeout=10)


def _tell(op: str, d: Path) -> None:
    w = _reaper().stdin
    w.write(op.encode() + os.fsencode(str(d)) + b"\n")
    w.flush()


def mkdtemp(prefix: str) -> Path:
    """在 /dev/shm 下建一个临时目录并向看守进程登记。先登记再返回：之后测试进程怎么死，目录都会被删掉。"""
    assert prefix.startswith(PREFIX)
    d = Path(tempfile.mkdtemp(prefix=f"{prefix}p{os.getpid()}-", dir=ROOT))
    try:
        _tell("+", d)
    except BaseException:
        shutil.rmtree(d, ignore_errors=True)
        raise
    return d


def release(d: Path) -> None:
    """正常收尾：删掉目录并注销。"""
    shutil.rmtree(d, ignore_errors=True)
    with contextlib.suppress(OSError, ValueError):
        _tell("-", d)
