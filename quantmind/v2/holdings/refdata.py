"""quantmind.v2.holdings.refdata — 账本校验与估值用的参考数据（只读数据湖；可注入，测试用合成数据）.

- 股票代码表：data/lake 最新的 stock_basic_full_merged_*.parquet（含已退市，带上市 / 退市日期）；
- 交易日历：trade_cal_sse.parquet ∪ trade_cal_sse_future.parquet（只含开市日）；
- 分红送转：data/lake/events 最新的 dividend_*.parquet 快照，与 sim_account 同口径：只取 div_proc = 实施、
  ex_date 非空，按 (ts_code, ex_date) 去重；cash_div_tax（每股税前现金红利）、stk_div（每股送转）缺失记 0。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from pathlib import Path

import pandas as pd

ROOT = Path("/home/lenovo/projects/quantmind")
LAKE = ROOT / "data/lake"
TICKER_RE = re.compile(r"^\d{6}\.(SH|SZ|BJ)$")


def _ts(x) -> pd.Timestamp | None:
    if x is None or (isinstance(x, float) and x != x):
        return None
    s = str(x).strip()
    if not s or s in ("<NA>", "NaT", "nan", "None"):
        return None
    v = pd.to_datetime(s.replace("-", "")[:8], format="%Y%m%d", errors="coerce")
    return None if pd.isna(v) else pd.Timestamp(v)


@dataclass
class RefData:
    stocks: pd.DataFrame                      # index = ts_code；列 name / list_date / delist_date / list_status
    trading_days: pd.DatetimeIndex            # 升序、只含开市日
    today: pd.Timestamp
    dividends: pd.DataFrame | None = None     # ts_code / ex_date / cash_div_tax / stk_div / evidence_id
    source: dict = field(default_factory=dict)

    def __post_init__(self):
        self.trading_days = pd.DatetimeIndex(sorted(pd.to_datetime(self.trading_days).normalize().unique()))
        self.today = pd.Timestamp(self.today).normalize()
        self._div_by: dict[str, pd.DataFrame] = {}
        if self.dividends is not None and len(self.dividends):
            dv = self.dividends.sort_values(["ts_code", "ex_date"])
            self._div_by = {t: g.reset_index(drop=True) for t, g in dv.groupby("ts_code")}

    # ---------------------------------------------------------------- 代码表
    def has_ticker(self, t: str) -> bool:
        return t in self.stocks.index

    def name(self, t: str) -> str:
        return str(self.stocks.at[t, "name"]) if t in self.stocks.index and "name" in self.stocks else ""

    def listed_on(self, t: str, d: pd.Timestamp) -> str | None:
        """d 当天能不能交易这只股票；不能时返回原因。"""
        if t not in self.stocks.index:
            return "代码不在股票代码表（stock_basic_full）里"
        r = self.stocks.loc[t]
        ld, dd = r.get("list_date"), r.get("delist_date")
        if ld is not None and pd.notna(ld) and d < pd.Timestamp(ld):
            return f"{d.date()} 早于上市日 {pd.Timestamp(ld).date()}"
        if dd is not None and pd.notna(dd) and d >= pd.Timestamp(dd):
            return f"{d.date()} 不早于退市日 {pd.Timestamp(dd).date()}"
        return None

    # ---------------------------------------------------------------- 日历
    def is_trading_day(self, d) -> bool:
        return pd.Timestamp(d).normalize() in self.trading_days

    def next_trading_day(self, d) -> pd.Timestamp | None:
        i = self.trading_days.searchsorted(pd.Timestamp(d).normalize(), side="right")
        return self.trading_days[i] if i < len(self.trading_days) else None

    def prev_trading_day(self, d, inclusive: bool = True) -> pd.Timestamp | None:
        i = self.trading_days.searchsorted(pd.Timestamp(d).normalize(), side="right" if inclusive else "left")
        return self.trading_days[i - 1] if i > 0 else None

    def td_between(self, a, b) -> int:
        """(a, b] 之间的交易日个数（a 当天不算、b 当天算）。"""
        td = self.trading_days
        return int(td.searchsorted(pd.Timestamp(b).normalize(), side="right") - td.searchsorted(pd.Timestamp(a).normalize(), side="right"))

    def shift_td(self, d, n: int) -> pd.Timestamp | None:
        """d 之后（n > 0）或之前（n < 0）第 |n| 个交易日；d 不是交易日时以它之前最近的交易日为起点。"""
        td = self.trading_days
        i = td.searchsorted(pd.Timestamp(d).normalize(), side="right") - 1
        j = i + n
        return td[j] if 0 <= j < len(td) else None

    # ---------------------------------------------------------------- 分红送转
    def corporate_actions(self, t: str) -> pd.DataFrame:
        return self._div_by.get(t, pd.DataFrame(columns=["ts_code", "ex_date", "cash_div_tax", "stk_div", "evidence_id"]))


def prepare_dividends(raw: pd.DataFrame) -> pd.DataFrame:
    """dividend 快照 → 已实施的除权除息事件（与 AccountSimulator 同口径：实施、ex_date 非空、按 (ts_code, ex_date) 去重）。"""
    dv = raw[raw["div_proc"].astype(str) == "实施"].drop_duplicates(["ts_code", "ex_date"]).copy()
    dv["ex_date"] = pd.to_datetime(dv["ex_date"].astype(str), format="%Y%m%d", errors="coerce")
    dv = dv[dv["ex_date"].notna()]
    for c in ("cash_div_tax", "stk_div"):
        dv[c] = pd.to_numeric(dv[c], errors="coerce").fillna(0.0).astype(float)
    end = dv["end_date"].astype(str) if "end_date" in dv else pd.Series("", index=dv.index)
    dv["evidence_id"] = ["tushare:dividend:{}:{}:{}".format(t, e, x.strftime("%Y%m%d"))
                         for t, e, x in zip(dv["ts_code"], end, dv["ex_date"], strict=True)]
    return dv[["ts_code", "ex_date", "cash_div_tax", "stk_div", "evidence_id"]].reset_index(drop=True)


def _latest(pattern: str, base: Path) -> Path | None:
    fs = sorted(base.glob(pattern))
    return fs[-1] if fs else None


@lru_cache(maxsize=2)
def _load(lake: str, key: tuple) -> tuple[pd.DataFrame, pd.DatetimeIndex, pd.DataFrame | None, dict]:
    lk = Path(lake)
    sb = _latest("stock_basic_full_merged_2*.parquet", lk) or (lk / "stock_basic_full.parquet")
    s = pd.read_parquet(sb, columns=["ts_code", "name", "list_date", "delist_date", "list_status"])
    s = s.drop_duplicates("ts_code", keep="last").set_index("ts_code")
    s["list_date"] = s["list_date"].map(_ts)
    s["delist_date"] = s["delist_date"].map(_ts)
    days = []
    for f in ("trade_cal_sse.parquet", "trade_cal_sse_future.parquet"):
        p = lk / f
        if p.exists():
            c = pd.read_parquet(p)
            if "is_open" in c:
                c = c[c["is_open"].astype(int) == 1]
            days.append(pd.to_datetime(c["cal_date"].astype(str).str.replace("-", "").str.slice(0, 8), format="%Y%m%d"))
    cal = pd.DatetimeIndex(pd.concat(days).unique()) if days else pd.DatetimeIndex([])
    dp = _latest("dividend_2*.parquet", lk / "events")
    dv = prepare_dividends(pd.read_parquet(dp, columns=["ts_code", "end_date", "div_proc", "ex_date", "cash_div_tax", "stk_div"])) \
        if dp is not None else None
    src = {"stock_basic": sb.name, "trade_cal": "trade_cal_sse ∪ trade_cal_sse_future", "dividend": dp.name if dp else None}
    return s, cal, dv, src


def load_refdata(today=None, lake: Path = LAKE) -> RefData:
    lk = Path(lake)
    key = tuple((p.name, p.stat().st_mtime) for p in sorted(lk.glob("stock_basic_full*.parquet"))
                + sorted(lk.glob("trade_cal_sse*.parquet")) + sorted((lk / "events").glob("dividend_2*.parquet")))
    s, cal, dv, src = _load(str(lk), key)
    return RefData(stocks=s, trading_days=cal, today=pd.Timestamp(today or date.today()), dividends=dv, source=src)
