"""持仓行为（C13，预登记 docs/v2/prereg/C13_holdings_actions.md，D1 事后改动 30）：由持仓库 d-1 → d 的股数变化推出昨天的实际动作.

动作只有三种：买入（新建或加仓）、卖出（清仓或减仓）、未动。文件里只写方向：没有股数、金额、成本、价格、变化幅度，
也不分新建、加仓、清仓、减仓。未动的不出条目，只计数。股数只在这个进程的内存里用来比大小。

d 是比例版页面的 as_of；d-1 取持仓库带的交易日历。重放用持仓库自己的规则（含除权送转），
并扣掉 d 当天非交易造成的股数变化（送转、adjust 流水），所以只发生送转的票算未动。
"""
from __future__ import annotations

import re

from quantmind.v2.decision_ledger.privacy import assert_clean, scrub

FORMAT = "act-1"                                       # 改字段要升版本号：版本号在页面里，进摘要
PAGE = "holdings_actions"                              # 页面事件的页面名（D1 事后改动 30.1）
BUY, SELL, HOLD = "买入", "卖出", "未动"
ROW_ACTIONS = (BUY, SELL)                              # 未动的不出条目
PAGE_KEYS = ("as_of", "prev_date", "format", "actions", "unchanged")
ROW_KEYS = ("ticker", "name", "action", "decision_date", "basis")
TICKER_RE = re.compile(r"^[0-9]{6}\.(SH|SZ|BJ)\Z")
DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
MAX_ROWS = 500
EPS = 1e-6
NO_PREV = "还没有前一天的持仓，明天开始自动推出"
FAILED = "持仓行为没有推出来，这一版不发；比例版照常"


class ActionsError(ValueError):
    """持仓行为不合规矩。消息是固定的说明，不带任何内容。"""


class NoPrevDayError(Exception):
    """持仓库没有 d-1 的数据：这一版是 no_prev。"""


def basis(prev: str, d: str) -> str:
    return f"持仓库 {prev} → {d} 的股数变化方向"


def _ca_delta(st, d) -> float:
    """d 当天非交易造成的股数变化：除权送转、adjust 流水（之后 − 之前）。分红不改股数。"""
    import pandas as pd
    day = pd.Timestamp(d).normalize()
    out = 0.0
    for a in st.actions:
        if pd.Timestamp(a["date"]).normalize() == day:
            out += float(a["shares_after"]) - float(a["shares_before"])
    return out


def direction(prev: float, cur: float, ca: float) -> str | None:
    """None：两天都没有持仓，不算这只票。"""
    if prev <= EPS and cur <= EPS:
        return None
    trade = cur - prev - ca
    if trade > EPS:
        return BUY
    if trade < -EPS:
        return SELL
    return HOLD


def derive(txns_by_ticker: dict, ref, d: str, prev: str) -> list[tuple[str, str]]:
    """[(代码, 动作)]，按代码排序，含未动。txns_by_ticker 要已经截到 d（含）为止。"""
    from quantmind.v2.holdings.valuation import replay
    out = []
    for t, tx in sorted(txns_by_ticker.items()):
        cas = ref.corporate_actions(t) if ref is not None else None
        a = replay(t, tx, cas, until=prev)
        b = replay(t, tx, cas, until=d)
        if a.errors or b.errors:
            raise ActionsError("持仓库的流水重放出了矛盾")
        act = direction(a.shares, b.shares, _ca_delta(b, d))
        if act is not None:
            out.append((t, act))
    return out


def build_page(store, account: str, d: str) -> dict:
    """持仓库 + 决策日 → 页面。持仓库没有 d-1 的数据抛 NoPrevDayError。"""
    import pandas as pd
    if not isinstance(d, str) or not DATE_RE.match(d):
        raise ActionsError("决策日的写法不对")
    ref = store.ref
    p = ref.prev_trading_day(d, inclusive=False)
    if p is None:
        raise NoPrevDayError
    prev = str(pd.Timestamp(p).date())
    txns = store.txns_by_ticker(account, until=d)
    dates = [str(x["trade_date"])[:10] for tx in txns.values() for x in tx]
    if dates and not any(x <= prev for x in dates):
        raise NoPrevDayError                                   # 账户在 d 当天才有流水：没有前一天的持仓
    rows, unchanged = [], 0
    for t, act in derive(txns, ref, d, prev):
        if act == HOLD:
            unchanged += 1
            continue
        name = ref.name(t)
        rows.append({"ticker": t, "name": scrub(name) if isinstance(name, str) else "", "action": act, "decision_date": d, "basis": basis(prev, d)})
    page = {"as_of": d, "prev_date": prev, "format": FORMAT, "actions": rows, "unchanged": unchanged}
    check_page(page)
    return page


def check_page(page: dict) -> None:
    """发布前的总检查：键恰好是白名单、每个值的形状都对、过账本的隐私闸。有一处不对就整版不发。"""
    if not isinstance(page, dict) or tuple(page) != PAGE_KEYS:
        raise ActionsError("持仓行为页面的字段不是白名单里的那几个")
    d, prev = page["as_of"], page["prev_date"]
    if not (isinstance(d, str) and DATE_RE.match(d) and isinstance(prev, str) and DATE_RE.match(prev) and prev < d):
        raise ActionsError("持仓行为页面的日期不对")
    if page["format"] != FORMAT:
        raise ActionsError("持仓行为页面的版本号不对")
    n = page["unchanged"]
    if isinstance(n, bool) or not isinstance(n, int) or not 0 <= n <= MAX_ROWS:
        raise ActionsError("未动的只数不对")
    rows = page["actions"]
    if not isinstance(rows, list) or len(rows) > MAX_ROWS:
        raise ActionsError("持仓行为的条数不对")
    seen = set()
    for r in rows:
        if not isinstance(r, dict) or tuple(r) != ROW_KEYS:
            raise ActionsError("持仓行为条目的字段不是白名单里的那几个")
        t, name, act, dd, b = (r[k] for k in ROW_KEYS)
        if not isinstance(t, str) or not TICKER_RE.match(t) or t in seen:
            raise ActionsError("持仓行为里有一条的代码不对或重复")
        seen.add(t)
        if not isinstance(name, str) or len(name) > 40:
            raise ActionsError("持仓行为里有一条的名称不对")
        if act not in ROW_ACTIONS:
            raise ActionsError("持仓行为的动作只能是买入或卖出")
        if dd != d or b != basis(prev, d):
            raise ActionsError("持仓行为里有一条的决策日或依据不对")
    if [r["ticker"] for r in rows] != sorted(r["ticker"] for r in rows):
        raise ActionsError("持仓行为的条目没有按代码排序")
    try:
        assert_clean(page)
    except ValueError as e:
        raise ActionsError("持仓行为没有通过账本的隐私闸") from e
