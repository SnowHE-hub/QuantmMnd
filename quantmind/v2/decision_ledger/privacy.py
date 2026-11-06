"""决策账本的隐私闸：文字脱敏 + 写盘前总检查.

用户定的规矩：账本里不存金额、资金规模、持仓股数。提取时只取白名单字段；这里再加两层：
scrub 把文字里的金额片段换掉；assert_clean 在写盘前递归检查键名和全部字符串，命中就抛错，整条不写。
"""
from __future__ import annotations

import hashlib
import re

MASK = "〔已隐去〕"

# 数字 + 单位：宁可多遮。股东、股票等不是股数；手续费不是手数
_NUM = r"[-+−]?\d[\d,，]*(?:\.\d+)?\s*"
AMOUNT_RE = re.compile(
    r"aum_[0-9a-zA-Z]+"
    r"|(?<![0-9a-zA-Z.])1e[5-9](?![0-9a-zA-Z])(?:\s*档)?"
    r"|[¥￥]\s*\d[\d,，]*(?:\.\d+)?"
    r"|[十百千]万(?:元|档)?"
    rf"|{_NUM}(?:万股|亿股|千股|万手|万元|亿元|千元|百万|千万|万|亿)"
    rf"|{_NUM}元"
    rf"|{_NUM}股(?![东票份价本权息])"
    rf"|{_NUM}手(?![续册])"
)

# 这些键不管值是什么都不能进账本
FORBIDDEN_KEYS = frozenset({
    "shares", "est_shares", "suggested_shares", "suggested_shares_note", "sellable_today", "sellable_next_session",
    "est_value", "market_value", "equity", "cash", "aum", "capital", "budget", "budget_left_before", "budget_left",
    "gross", "fees", "cost", "cost_basis", "avg_cost", "diluted_cost", "unrealized_pnl", "realized_pnl", "net_cash",
    "cash_needed", "estimated_sell", "position", "holdings_mv", "cap_amount", "cash_after", "fee_total", "commission",
    "slippage", "stamp", "transfer", "amount",
})


class PrivacyError(ValueError):
    """记录里有不该进账本的内容。消息只给路径，不回显内容。"""


def scrub(text):
    """把文字里的金额、资金档、股数片段换成 MASK。非字符串原样返回。"""
    return AMOUNT_RE.sub(MASK, text) if isinstance(text, str) else text


def scrub_tree(x):
    """递归脱敏全部字符串值（键名不动：键名由 assert_clean 把关）。"""
    if isinstance(x, dict):
        return {k: scrub_tree(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [scrub_tree(v) for v in x]
    return scrub(x)


def text_sha256(text: str | None) -> str | None:
    return None if text is None else hashlib.sha256(text.encode("utf-8")).hexdigest()


def find_violation(x, path: str = "$") -> str | None:
    """第一处违规的路径；没有违规返回 None。"""
    if isinstance(x, dict):
        for k, v in x.items():
            if str(k).lower() in FORBIDDEN_KEYS:
                return f"{path}.{k}（禁用键名）"
            if AMOUNT_RE.search(str(k)):
                return f"{path}.<键名>（金额样式）"
            hit = find_violation(v, f"{path}.{k}")
            if hit:
                return hit
    elif isinstance(x, (list, tuple)):
        for i, v in enumerate(x):
            hit = find_violation(v, f"{path}[{i}]")
            if hit:
                return hit
    elif isinstance(x, str) and AMOUNT_RE.search(x):
        return f"{path}（金额样式）"
    return None


def assert_clean(x) -> None:
    hit = find_violation(x)
    if hit:
        raise PrivacyError(f"记录含不允许进账本的内容：{hit}")
