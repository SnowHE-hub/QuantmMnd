"""quantmind.common.nodump — 关掉本进程的内存转储（docs/work/nodump_core_dumps.md）. 只用标准库，导入时不做任何事.

WSL 的 core_pattern 是管道（|/wsl-capture-crash …）：进程崩溃时，内核把整个内存交给管道那头，落到 Windows 的
%TEMP%\\wsl-crashes。管道式的 core_pattern 不看 RLIMIT_CORE，所以 ulimit -c 0、systemd 的 LimitCORE=0 都挡不住。
只有 prctl(PR_SET_DUMPABLE, 0) 让内核根本不为这个进程生成转储。

- 对本进程的所有线程和之后 fork 出来的子进程有效；**execve 之后恢复成可转储**。所以不能把持仓、本金交给 exec 出来的子进程
  （命令行参数、环境变量、管道、临时文件都不行）；一定要起子进程处理它们，子进程自己的入口要先调用 harden()。
- 副作用：/proc/<pid>/ 下的文件属主变成 root，同一个用户也读不了它的 fd、cwd、environ，不能用 py-spy、gdb 附着。
  排障时用环境变量 QM_NODUMP=0 启动那一次。

从 v2/app-amounts 的 quantmind/v2/nodump.py 移植（disable、is_off 相同）；多一个给入口用的 harden()：失败只记一条警告，进程照常运行。
"""
from __future__ import annotations

import ctypes
import logging
import os

PR_GET_DUMPABLE, PR_SET_DUMPABLE = 3, 4
ENV_SWITCH = "QM_NODUMP"                              # 设成 0：不调用 prctl（排障时临时用）
log = logging.getLogger("quantmind.nodump")
_attempted: bool | None = None                        # 这个进程里最近一次 harden() 的结果；没有调用过是 None


def _prctl(option: int, arg: int = 0) -> int:
    return ctypes.CDLL(None, use_errno=True).prctl(option, arg, 0, 0, 0)


def disable() -> bool:
    """关掉内存转储，并核对确实关掉了。调用不了（不是 Linux、没有 prctl）或核对不是 0，返回 False。"""
    try:
        if _prctl(PR_SET_DUMPABLE, 0) != 0:
            return False
    except (OSError, AttributeError, TypeError):
        return False
    return is_off()


def is_off() -> bool:
    """这个进程现在是不是不可转储。查不了也当作“没有关掉”。"""
    try:
        return _prctl(PR_GET_DUMPABLE) == 0
    except (OSError, AttributeError, TypeError):
        return False


def attempted() -> bool | None:
    """这个进程的入口有没有调用过 harden()：没有调用过返回 None（被当作库导入、测试里直接用 app），调用过返回最近一次的结果。

    要“经入口启动的进程必须不可转储”的地方用它和 is_off() 一起判断：attempted() 不是 None 而 is_off() 是假，就是入口想关而没关掉。
    """
    return _attempted


def harden(who: str) -> bool:
    """入口的第一行调用：关掉内存转储。关掉了返回 True。

    关不掉（或者 QM_NODUMP=0）只记一条警告、返回 False，**绝不抛异常**：这些进程是生产服务和每天的日任务，
    不能因为一道纵深防御而起不来（docs/work/nodump_core_dumps.md 第 5 节）。警告里只有入口的名字，没有任何数据。
    """
    global _attempted
    _attempted = False
    skipped = os.environ.get(ENV_SWITCH) == "0"
    try:
        if not skipped and disable():
            _attempted = True
            return True
    except Exception:  # noqa: BLE001, S110  任何意外都不许影响入口；下面照样记警告
        pass
    try:
        if skipped:
            log.warning("%s: %s=0，没有关掉内存转储；进程崩溃时可能在 Windows 的 wsl-crashes 留下带账户内容的转储", who, ENV_SWITCH)
        else:
            log.warning("%s: 没能关掉内存转储（prctl 调用失败或核对不是 0）；进程照常运行，崩溃时可能在 Windows 的 wsl-crashes 留下带账户内容的转储", who)
    except Exception:  # noqa: BLE001, S110  记不了警告也不许影响入口
        pass
    return False
