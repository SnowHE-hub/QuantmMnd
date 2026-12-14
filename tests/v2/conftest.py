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


def pytest_sessionstart(session):
    """测试会话开始时清扫一次 /dev/shm 上被强杀的测试留下的夹具目录（S3-4，预登记 W23.4 第 4 条）。"""
    import shm_guard
    shm_guard.sweep()


@pytest.fixture(autouse=True)
def _c15_empty_prereg_dir(monkeypatch, tmp_path_factory):
    """C15（预登记 C15_experiments_page.md 事后改动 2）：导出的测试不读仓库里真实的预登记目录。
    judge/experiments.json 指到一个空的临时目录，内容和条数不随真实预登记变；要测实验页的测试自己再指到造好的假目录。
    只在导出模块已经加载时改，不替别的测试加载它。"""
    import sys
    b = sys.modules.get("quantmind.v2.mobile_export.build")
    if b is not None:
        d = tmp_path_factory.getbasetemp() / "c15_empty_prereg"
        d.mkdir(exist_ok=True)
        monkeypatch.setattr(b, "PREREG_DIR", d)


@pytest.fixture
def make_ref():
    """返回构造函数（测试里可以传 dividends 造除权事件）。"""
    return _make_ref


# ---------------------------------------------------------------------------- 外部模型预算：固定 harness.llm 的时钟
LLM_CLOCK_DEFAULT = "2026-11-02T04:00:00+00:00"     # 落在测试用到的两个 Claude 窗口里（UTC 与北京时间同一天）


@pytest.fixture
def llm_clock(monkeypatch):
    """把 quantmind.line_a.harness.llm 里的 datetime.now 固定在 LLM_CLOCK_DEFAULT；返回 set_now(iso) 可以改时刻。

    为什么：ProviderBudget 的 today 可以注入，但账本行的 utc 是 llm.py 直接读系统时钟写的，claude_spent() 又按行的
    utc 日期进窗口。测试注入 today="2026-11-01" 而不管时钟的话，系统日期（UTC）一出窗口，刚写下的花费就读成 0。
    只换 llm.py 模块里的名字 datetime，别的模块和 fork 出来的子进程以外的进程不受影响。"""
    from datetime import datetime

    from quantmind.line_a.harness import llm as hl
    state = {"now": datetime.fromisoformat(LLM_CLOCK_DEFAULT)}

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            t = state["now"]
            return t.astimezone(tz) if tz is not None else t.astimezone().replace(tzinfo=None)
    monkeypatch.setattr(hl, "datetime", _Clock)

    def set_now(iso: str) -> None:
        t = datetime.fromisoformat(iso)
        assert t.tzinfo is not None, "要带时区"
        state["now"] = t
    return set_now


# ---------------------------------------------------------------------------- 助手（S1）：替身 LLM 与合成数据源
class ScriptedTransport:
    """harness.llm.LLM 的 transport 替身：按顺序返回预先写好的回复，记下每次请求体（隐私测试检查它）。不访问网络。"""

    def __init__(self, replies, usage=None):
        self.replies, self.bodies, self.urls = list(replies), [], []
        self.usage = usage or {"prompt_tokens": 1000, "completion_tokens": 200}

    def __call__(self, url, headers, body):
        import copy
        self.urls.append(url)
        self.bodies.append(copy.deepcopy(body))
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        msg = {"role": "assistant", "content": r.get("content", ""), "tool_calls": r.get("tool_calls")}
        return 200, {"choices": [{"message": msg, "finish_reason": "tool_calls" if r.get("tool_calls") else "stop"}],
                     "usage": r.get("usage", self.usage), "model": "scripted"}


def tool_call(name, i=1, **args):
    import json
    return {"id": f"call_{i}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


class FakeDataTools:
    """DataTools 的替身：一条合成利润表记录（只是测试输入）。"""

    def financial_snapshot(self, ticker, periods=4):
        return {"ticker": ticker, "tables": {"income": [
            {"evidence_id": f"tushare:income:{ticker}:20250930:20251030", "end_date": "20250930", "ann_date": "20251030",
             "n_income_attr_p": 12340000000.0, "total_revenue": 45670000000.0,
             "_units": {"n_income_attr_p": "元", "total_revenue": "元"}}]}}

    def forecasts_and_express(self, ticker):
        return {"ticker": ticker, "forecasts": [], "express": []}

    def audit_and_pledge(self, ticker):
        return {"ticker": ticker, "audit": [], "pledge": []}

    def list_announcements(self, ticker, **kw):
        return {"ticker": ticker, "announcements": [], "total": 0}

    def event_chains(self, ticker):
        return {"ticker": ticker, "chains": []}


def _synthetic_prices():
    from quantmind.v2.holdings.prices import WidePrices
    days = pd.bdate_range("2025-09-01", "2026-10-23")
    rows = [{"ts_code": t, "trade_date": d, "open": 10.0 + 0.01 * i, "high": 10.1 + 0.01 * i, "low": 9.9 + 0.01 * i,
             "close": 10.0 + 0.01 * i, "pre_close": 10.0 + 0.01 * (i - 1), "vol": 1000.0, "adj_factor": 1.0}
            for t in ("600000.SH", "300750.SZ") for i, d in enumerate(days)]
    return WidePrices.from_long(pd.DataFrame(rows))


@pytest.fixture
def scripted():
    """ScriptedTransport 类：scripted([回复…]) → transport。"""
    return ScriptedTransport


@pytest.fixture
def make_tool_call():
    return tool_call


@pytest.fixture
def assistant_sources():
    """sources_fn(as_of) → 全部用合成数据的 Sources（不读数据湖）。"""
    from quantmind.v2.assistant.tools import Sources
    px = _synthetic_prices()
    cards = pd.DataFrame({"evidence_id": ["calc:risk_card:600000.SH:2026-10-23"], "beta_252": [0.8], "vol_60_ann": [0.25],
                          "mom_20": [0.05], "adv20_yuan": [5e8]}, index=pd.Index(["600000.SH"], name="ticker"))
    return lambda as_of: Sources(as_of=as_of, data_tools=FakeDataTools(), prices_fn=lambda: px,
                                 risk_cards_fn=lambda d: cards,
                                 pillars_fn=lambda t, d: {"ticker": t, "error": "测试里没有四维评分"},
                                 regime_fn=lambda d: {"as_of": d, "error": "测试里没有态势"})
