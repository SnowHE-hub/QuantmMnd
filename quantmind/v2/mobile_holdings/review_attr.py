"""复盘第四块：持仓盈亏归因的比例版（C14，预登记 docs/v2/prereg/C14_review_page.md 第 4 节，D1 事后改动 31.3）.

调用 postmarket.review.attribution_section（现有的函数），只留比例：同一种分组里每组对当日盈亏的贡献占比
（该组当日盈亏 ÷ 各组当日盈亏绝对值之和，−1 到 1），和恒等式核对通过或未通过。各组盈亏的绝对数、总当日盈亏、
股数、市值、成本、本金、恒等式差了多少，一概不写；它们只在这个进程的内存里用来算比例。
不写事件、不给编号：归因只是看，不是要记录的决定，不进账本。
"""
from __future__ import annotations

import math
import re

from quantmind.v2.decision_ledger.privacy import assert_clean, scrub

FORMAT = "ra-1"                                        # 改字段要升版本号
PAGE_KEYS = ("as_of", "prev_date", "format", "groups", "identity", "n_missing", "basis")
GROUPS = ("by_ticker", "by_pillar", "by_style", "by_board")
ITEM_KEYS = ("group", "contrib")
IDENTITY = ("通过", "未通过")
BASIS = "贡献占比 = 该组当日盈亏 ÷ 各组当日盈亏绝对值之和"
# 风格组的名字换成不带评价的写法（手机的禁用词规则禁“稳”字）；“—（原因）”组照原样
STYLE = {"稳健（低波动）": "低波动", "均衡（中波动）": "中波动", "激进（高波动）": "高波动"}
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\Z")
TICKER_RE = re.compile(r"^\d{6}\.(SH|SZ|BJ)\Z")
MAX_GROUPS, MAX_LABEL = 500, 60
ZERO_NOTE = "当日各组盈亏都是 0，没有占比"
FAILED = "持仓盈亏归因没有算出来，这一版不发；比例版照常"


class ReviewAttrError(ValueError):
    """归因比例版不合规矩。消息是固定的说明，不带任何内容。"""


def contribs(groups: list[tuple[str, float]]) -> list[dict]:
    """[(组名, 当日盈亏)] → [{group, contrib}]。分母是各组绝对值之和；全是 0 时占比为空。"""
    tot = sum(abs(float(v)) for _, v in groups)
    return [{"group": g, "contrib": None if tot <= 0 else round(float(v) / tot, 4)} for g, v in groups]


def _label(r: dict) -> str:
    """按个股的组名：名称（代码.后缀）（裁决 D9）；当天清仓、没有名称的只写代码。"""
    name = scrub(str(r.get("name") or "")).strip()
    return f"{name}（{r['ticker']}）" if name else r["ticker"]


def build_page(attr: dict) -> tuple[dict, list[str]]:
    """attribution_section 的结果 → (页面, 说明)。缺收盘价的股票不进任何一组，只计数。"""
    if attr.get("status") == "missing":
        raise ReviewAttrError("归因没有算出来")
    known = sorted((r for r in attr["rows"] if r.get("day_pnl") is not None), key=lambda r: r["ticker"])
    groups = {"by_ticker": contribs([(_label(r), r["day_pnl"]) for r in known])}
    for g in GROUPS[1:]:
        rows = (attr.get("groups") or {}).get(g) or []
        groups[g] = contribs([(STYLE.get(x["group"], x["group"]) if g == "by_style" else str(x["group"]), x["day_pnl"]) for x in rows])
    page = {"as_of": attr["date"], "prev_date": attr["prev"], "format": FORMAT, "groups": groups,
            "identity": IDENTITY[0] if (attr.get("checks") or {}).get("passed") is True else IDENTITY[1],
            "n_missing": len(attr.get("missing") or []), "basis": BASIS}
    notes = [ZERO_NOTE] if known and all(x["contrib"] is None for x in groups["by_ticker"]) else []
    return page, notes


def check_page(page: dict) -> None:
    """页面的结构检查：键恰好那几个，占比在 −1 到 1，组名短、过隐私闸。有一处不对整页作废。"""
    def bad():
        raise ReviewAttrError("归因比例版的形状不对")
    if not isinstance(page, dict) or tuple(page) != PAGE_KEYS or page["format"] != FORMAT or page["basis"] != BASIS:
        bad()
    if not all(isinstance(page[k], str) and DATE_RE.match(page[k]) for k in ("as_of", "prev_date")) or page["prev_date"] >= page["as_of"]:
        bad()
    if page["identity"] not in IDENTITY or type(page["n_missing"]) is not int or not 0 <= page["n_missing"] <= MAX_GROUPS:
        bad()
    gs = page["groups"]
    if not isinstance(gs, dict) or tuple(gs) != GROUPS:
        bad()
    for lst in gs.values():
        if not isinstance(lst, list) or len(lst) > MAX_GROUPS:
            bad()
        for x in lst:
            if not isinstance(x, dict) or tuple(x) != ITEM_KEYS or not isinstance(x["group"], str) or not 0 < len(x["group"]) <= MAX_LABEL:
                bad()
            c = x["contrib"]
            if c is not None and (isinstance(c, bool) or not isinstance(c, (int, float)) or not math.isfinite(c) or not -1 <= c <= 1):
                bad()
    assert_clean(page)


def default_attribution(store, account: str, d: str) -> dict:
    """真实数据源：现有的 attribution_section，持仓库就是任务已经只读打开的那一个。"""
    from quantmind.v2.holdings.refdata import load_refdata
    from quantmind.v2.postmarket import review as rv
    return rv.attribution_section(rv.PMDeps(cfg=rv.load_cfg(), ref=load_refdata(), store_fn=lambda: store), account, d)
