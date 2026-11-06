"""决策账本的时间口径.

本机时区是 Australia/Sydney（有夏令时），A 股按北京时间，所以这里所有比较都用带时区的绝对时刻。
结果可见时刻 = 下一交易日 09:25 北京时间（集合竞价撮合，开盘价产生）。
backfilled 只由 frozen_at 与这个时刻决定，不看任何源文件自称的 mode。
"""
from __future__ import annotations

import bisect
from collections.abc import Iterable
from datetime import date, datetime, time, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

CST = ZoneInfo("Asia/Shanghai")
OPEN_AUCTION = time(9, 25)
CLOSE = time(15, 0)
LAKE = Path("/home/lenovo/projects/quantmind/data/lake")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_ts(s: str) -> datetime:
    t = datetime.fromisoformat(s)
    if t.tzinfo is None:
        raise ValueError(f"时间没有时区：{s}")
    return t


def iso(t: datetime) -> str:
    """统一存成北京时间、带偏移、到微秒。"""
    if t.tzinfo is None:
        raise ValueError("时间没有时区")
    return t.astimezone(CST).isoformat(timespec="microseconds")


class Calendar:
    """交易日历（含未来）。日期一律用 YYYY-MM-DD 字符串。"""

    def __init__(self, days: Iterable[str]):
        self.days = sorted({str(d)[:10] for d in days})
        if not self.days:
            raise ValueError("交易日历是空的")

    @classmethod
    def load(cls, lake: Path = LAKE) -> Calendar:
        import pandas as pd
        p = lake / "trade_cal_sse_future.parquet"
        if not p.exists():
            raise FileNotFoundError(f"{p} 不存在：没有含未来的交易日历，无法确定下一交易日")
        s = pd.to_datetime(pd.read_parquet(p)["cal_date"].astype(str))
        return cls(s.dt.strftime("%Y-%m-%d").tolist())

    def is_trading(self, d: str) -> bool:
        i = bisect.bisect_left(self.days, d)
        return i < len(self.days) and self.days[i] == d

    def nth_after(self, d: str, n: int) -> str:
        """d 之后第 n 个交易日（n ≥ 1）。日历不够长就报错，不猜。"""
        i = bisect.bisect_right(self.days, d) + n - 1
        if i >= len(self.days):
            raise LookupError(f"交易日历到 {self.days[-1]} 为止，算不出 {d} 之后第 {n} 个交易日")
        return self.days[i]

    def next_session(self, d: str) -> str:
        return self.nth_after(d, 1)

    def between(self, a: str, b: str) -> list[str]:
        """a < 交易日 ≤ b。"""
        return self.days[bisect.bisect_right(self.days, a):bisect.bisect_right(self.days, b)]

    def index(self, d: str) -> int:
        i = bisect.bisect_left(self.days, d)
        if i >= len(self.days) or self.days[i] != d:
            raise LookupError(f"{d} 不是交易日")
        return i

    def result_visible_at(self, d: str) -> datetime:
        return datetime.combine(date.fromisoformat(self.next_session(d)), OPEN_AUCTION, tzinfo=CST)

    def latest_closed(self, now: datetime) -> str:
        """now 时已经收盘的最近一个交易日（15:00 北京时间之后才算）。"""
        cst = now.astimezone(CST)
        d = cst.date().isoformat()
        i = bisect.bisect_right(self.days, d) - 1
        if i >= 0 and self.days[i] == d and cst.time() < CLOSE:
            i -= 1
        if i < 0:
            raise LookupError(f"{d} 早于交易日历起点")
        return self.days[i]


def close_of(d: str) -> datetime:
    """d 收盘时刻（第 h 日结果在这之后才可见）。"""
    return datetime.combine(date.fromisoformat(d), CLOSE, tzinfo=CST)
