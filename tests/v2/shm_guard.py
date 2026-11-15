"""/dev/shm 上的测试夹具目录，测试进程被强杀也会删掉（Judge C12 复核的 S2-6；预登记 W23.3 第 6 条）.

pytest 的超时（timeout_method = "thread"）到点时直接 os._exit，外面的 timeout、变异脚本用的是 SIGKILL：这两种情况下
finally 和夹具的收尾都不会执行，带合成金额的夹具目录就留在内存文件系统上。所以另起一个看守进程：

- 它在自己的会话里（不随测试进程的进程组一起收到信号），忽略 SIGTERM、SIGINT、SIGHUP；
- 测试进程手里拿着一根管道的写端，每建一个夹具目录就写一行登记，正常收尾时写一行注销；
- 测试进程一死（不管怎么死），管道读到 EOF，看守进程删掉还登记着的目录，然后退出。

只删 /dev/shm 下以 qm- 开头、由这里建出来的目录。整个控制组被一起 SIGKILL（systemd 停掉单元）时看守进程也会死，那种情况挡不住。
"""
from __future__ import annotations

import atexit
import contextlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = "/dev/shm"
PREFIX = "qm-"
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


def _reaper() -> subprocess.Popen:
    if _state["proc"] is None or _state["pid"] != os.getpid() or _state["proc"].poll() is not None:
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
    d = Path(tempfile.mkdtemp(prefix=prefix, dir=ROOT))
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
