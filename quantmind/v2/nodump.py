"""关掉本进程的内存转储（Judge C12 的 B-1；预登记 W23.1 第 1 条）. 只用标准库；网关和持仓任务共用.

WSL 的 core_pattern 是管道（|/wsl-capture-crash …）：进程崩溃时，内核把整个内存交给管道那头，落到 Windows 的
%TEMP%\\wsl-crashes。管道式的 core_pattern 不看 RLIMIT_CORE，所以 ulimit -c 0、systemd 的 LimitCORE=0 都挡不住。
只有 prctl(PR_SET_DUMPABLE, 0) 让内核根本不为这个进程生成转储。它对 fork 出来的子进程照样有效，execve 之后恢复。

exec 出来的子进程会恢复成可转储（Judge 实测：subprocess 起的 Python 子进程 PR_GET_DUMPABLE 是 1，崩溃时产生了转储；预登记 W23.3 第 5 条）。
所以：不能把金额交给 exec 出来的子进程，命令行参数、环境变量、管道、临时文件都不行；一定要起子进程处理金额，子进程自己的入口要先调用 disable()。
要不要产出金额，在把金额读进内存之前就定下（持仓任务在打开持仓库之前调用 disable() 并看返回值）。
"""
from __future__ import annotations

import ctypes

PR_GET_DUMPABLE, PR_SET_DUMPABLE = 3, 4


def _prctl(option: int, arg: int = 0) -> int:
    return ctypes.CDLL(None, use_errno=True).prctl(option, arg, 0, 0, 0)


def disable() -> bool:
    """关掉内存转储，并核对确实关掉了。调用不了（不是 Linux、没有 prctl）或核对不是 0，返回 False。"""
    try:
        if _prctl(PR_SET_DUMPABLE, 0) != 0:
            return False
    except (OSError, AttributeError):
        return False
    return is_off()


def is_off() -> bool:
    """这个进程现在是不是不可转储。查不了也当作“没有关掉”。"""
    try:
        return _prctl(PR_GET_DUMPABLE) == 0
    except (OSError, AttributeError):
        return False
