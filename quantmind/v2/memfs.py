"""目标目录在不在内存文件系统上。只用标准库；网关和持仓任务共用。"""
from __future__ import annotations

import os
from pathlib import Path

MEMORY_FS = frozenset({"tmpfs", "ramfs"})
PERSONAL_PREFIX = str(Path.home() / ".local/share/quantmind")


def under_personal(p) -> bool:
    """只比路径的写法，不去碰那个目录。"""
    s = os.path.normpath(os.path.abspath(str(p)))
    return s == PERSONAL_PREFIX or s.startswith(PERSONAL_PREFIX + os.sep)


def _unescape(s: str) -> str:
    return s.replace("\\040", " ").replace("\\011", "\t").replace("\\012", "\n").replace("\\134", "\\")


def fs_type(p: Path, mountinfo: str = "/proc/self/mountinfo") -> str | None:
    """路径（解析符号链接之后）所在挂载点的文件系统类型。读不到挂载表返回 None。"""
    rp = os.path.realpath(str(p))
    best, kind = "", None
    try:
        with open(mountinfo, encoding="utf-8") as f:
            for line in f:
                left, _, right = line.partition(" - ")
                parts, tail = left.split(), right.split()
                if len(parts) < 5 or not tail:
                    continue
                mp = _unescape(parts[4])
                if (rp == mp or rp.startswith(mp.rstrip("/") + "/")) and len(mp) >= len(best):      # 同一个挂载点上后挂的盖住先挂的
                    best, kind = mp, tail[0]
    except OSError:
        return None
    return kind


def on_memory_fs(p: Path) -> bool:
    return fs_type(p) in MEMORY_FS
