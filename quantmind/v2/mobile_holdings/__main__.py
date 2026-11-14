"""命令行：python -m quantmind.v2.mobile_holdings run [--account 名称]

默认不运行：没有 QM_MOBILE_HOLDINGS=1 时打印 disabled，退出码 0，不打开任何东西。
退出码：0 发布了（或开关没开）；2 配置不对（目标不在内存文件系统上、账户不明确）；3 任务失败（只给异常类型）。
"""
from __future__ import annotations

import argparse
import json
import sys

from quantmind.v2.mobile_holdings import task


def main(argv=None) -> int:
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
