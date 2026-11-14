"""更早的冻结（主控裁决 D5）用的就绪检查：最近一个已收盘交易日的夜间生产写下 done 了没有.

  python -m quantmind.v2.decision_ledger.ready [--log <cron.log>]
退出码：0 已经 done，可以冻结；3 还没有（没起任何单元，什么都没写）；2 读不到日志或日历。

只读 cron.log 和交易日历。不读个人目录，不写任何文件。时刻只来自系统时钟，没有传入时间的参数。
它只回答“现在冻结有没有意义”：生产没完成时源文件不齐，冻结只会白占内存，还可能和生产抢。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

from quantmind.v2.decision_ledger.timing import Calendar, iso, utcnow

CRON_LOG = Path("/home/lenovo/t030_scratch/logs/daily/cron.log")
_DONE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} done (\d{4}-\d{2}-\d{2})\s*$")


def done_days(log: Path) -> set[str]:
    """cron.log 里所有 done <日期>。HELD、FAILED、STALE 都不算。"""
    out = set()
    for ln in Path(log).read_text(encoding="utf-8", errors="replace").splitlines():
        m = _DONE.match(ln)
        if m:
            out.add(m.group(1))
    return out


def check(now: datetime, cal: Calendar, log: Path) -> dict:
    """现在该冻结哪个决策日，它的夜间生产完成了没有。决策日 = 现在已经收盘的最近一个交易日（周六早上就是周五）。"""
    d = cal.latest_closed(now)
    return {"now": iso(now), "decision_date": d, "production_done": d in done_days(log), "result_visible_at": iso(cal.result_visible_at(d))}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="decision_ledger.ready", description="最近一个已收盘交易日的夜间生产完成了没有")
    ap.add_argument("--log", default=str(CRON_LOG))
    a = ap.parse_args(argv)
    try:
        res = check(utcnow(), Calendar.load(), Path(a.log))
    except (OSError, LookupError) as e:
        print(f"判断不了：{type(e).__name__}", file=sys.stderr)
        return 2
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res["production_done"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
