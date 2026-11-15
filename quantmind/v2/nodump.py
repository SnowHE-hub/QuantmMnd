"""关掉本进程的内存转储（Judge C12 的 B-1；预登记 W23.1 第 1 条、W23.4 第 5 条）. 网关和持仓任务共用.

实现只有一份，在 quantmind/common/nodump.py（桌面接口和 Line A 的入口也用它）；这里只是转发，免得两份代码各改各的。
网关和持仓任务用的是 disable()、is_off()：关不掉转储就不发金额，不用那边“只警告”的 harden()。

要点（细节见那个模块的说明）：WSL 的 core_pattern 是管道，进程崩溃时整个内存明文落到 Windows 的 %TEMP%\\wsl-crashes，
ulimit -c 0 和 LimitCORE=0 都挡不住，只有 prctl(PR_SET_DUMPABLE, 0)。它对 fork 出来的子进程有效，execve 之后恢复成可转储
（Judge 实测；预登记 W23.3 第 5 条）：不能把金额交给 exec 出来的子进程，命令行参数、环境变量、管道、临时文件都不行。
要不要产出金额，在把金额读进内存之前就定下（持仓任务在打开持仓库之前调用 disable() 并看返回值）。
"""
from __future__ import annotations

from quantmind.common.nodump import PR_GET_DUMPABLE, PR_SET_DUMPABLE, disable, is_off

__all__ = ["PR_GET_DUMPABLE", "PR_SET_DUMPABLE", "disable", "is_off"]
