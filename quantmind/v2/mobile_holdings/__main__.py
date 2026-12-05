"""命令行：python -m quantmind.v2.mobile_holdings run [--account 名称]

默认不运行：没有 QM_MOBILE_HOLDINGS=1 时打印 disabled，退出码 0，不打开任何东西。
退出码：0 发布了（或开关没开）；2 配置不对（目标不在内存文件系统上、账户不明确）；3 任务失败（只给异常类型）。
进程一开始就关掉内存转储（prctl(PR_SET_DUMPABLE, 0)，W23.1 第 1 条）：这个进程读持仓库、手里有金额，崩溃时不能留下转储。
"""
from __future__ import annotations

import argparse
import json
import sys

from quantmind.v2 import nodump
from quantmind.v2.mobile_holdings import task

harden = nodump.disable                               # 测试里换成假的，免得把测试进程本身改成不可转储


def main(argv=None) -> int:
    harden()                                          # 最先做：之后才解析参数、打开持仓库。失败时金额版由 task.run 拒绝产出
    ap = argparse.ArgumentParser(prog="mobile_holdings", description="站长持仓的比例版：一次性任务")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--account", default=None, help="持仓库里有不止一个账户时指定用哪一个（也可以用环境变量 QM_MOBILE_HOLDINGS_ACCOUNT）")
    a = ap.parse_args(argv)
    rc, st = task.run(account=a.account)
    print(json.dumps(st, ensure_ascii=False, sort_keys=True))
    return rc


if __name__ == "__main__":
    sys.exit(main())
