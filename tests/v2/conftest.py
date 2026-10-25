"""tests/v2 共用的测试夹具（Beta：持仓账本的合成参考数据）.

make_ref(dividends=None) → RefData：5 只合成股票（主板 / 创业板 / 科创板 / 北交所 / 一只 2026-07-14 退市），
交易日历 = 2019-01-02 ～ 2027-12-31 的工作日去掉 2026-10-01（模拟节假日），"今天" = 2026-10-23。
只是测试输入，不是任何真实数据。
"""
from __future__ import annotations

import pandas as pd
import pytest

from quantmind.v2.holdings.refdata import RefData

REF_TODAY = pd.Timestamp("2026-10-23")
REF_HOLIDAY = pd.Timestamp("2026-10-01")


def _make_ref(dividends: pd.DataFrame | None = None) -> RefData:
    stocks = pd.DataFrame({
        "name": ["浦发银行", "宁德时代", "中芯国际", "北交样本", "已退市"],
        "list_date": pd.to_datetime(["1999-11-10", "2018-06-11", "2020-07-16", "2021-11-15", "1990-12-01"]),
        "delist_date": [pd.NaT, pd.NaT, pd.NaT, pd.NaT, pd.Timestamp("2026-07-14")],
        "list_status": ["L", "L", "L", "L", "D"]},
        index=pd.Index(["600000.SH", "300750.SZ", "688981.SH", "830799.BJ", "000004.SZ"], name="ts_code"))
    days = pd.bdate_range("2019-01-02", "2027-12-31")
    days = days[days != REF_HOLIDAY]
    return RefData(stocks=stocks, trading_days=days, today=REF_TODAY, dividends=dividends)


@pytest.fixture
def make_ref():
    """返回构造函数（测试里可以传 dividends 造除权事件）。"""
    return _make_ref
