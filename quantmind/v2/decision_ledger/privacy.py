"""决策账本的隐私闸：文字脱敏 + 写盘前总检查.

用户定的规矩：账本里不存金额、资金规模、持仓股数。提取时只取白名单字段；这里再加两层：
scrub 把文字里的金额片段换掉；assert_clean 在写盘前递归检查键名和全部字符串，命中就抛错，整条不写。
"""
from __future__ import annotations

import hashlib
import re

MASK = "〔已隐去〕"

# 数字 + 单位：宁可多遮。股东、股票等不是股数；手续费不是手数。不分大小写
# 公司名里的“三元”“一手”这类也会被遮：只丢文字，代码还在，可以接受
_NUM = r"[-+−]?\d[\d,，]*(?:\.\d+)?\s*"
_CN = "零〇一二两三四五六七八九十百千万亿壹贰叁肆伍陆柒捌玖拾佰仟萬億"
_CUR = r"(?<![A-Za-z])(?:RMB|CNY|USD|HKD)(?![A-Za-z])"
AMOUNT_RE = re.compile(
    r"(?<![a-zA-Z])aum(?![a-zA-Z])[_\s:=：-]*[0-9a-zA-Z.]*"
    r"|(?<![0-9a-zA-Z.])1e[5-9](?![0-9a-zA-Z])(?:\s*档)?"
    rf"|(?:[$¥￥＄]|{_CUR})\s*\d[\d,，]*(?:\.\d+)?"
    r"|(?<![A-Za-z0-9_.])\d{1,3}(?:[,， \u00a0\u3000]\d{3})+(?!\d)"
    r"|(?<![A-Za-z0-9_.])\d[\d,，]*(?:\.\d+)?\s*(?:kw|mil|shares?|[wkm])(?![A-Za-z0-9_])"
    rf"|[{_CN}]+\s*(?:kw|[wk])(?![A-Za-z0-9_])"
    rf"|{_NUM}(?:万股|亿股|千股|万手|万元|亿元|千元|百万|千万|个亿|万|亿|美元|港元|人民币|{_CUR}|元|块|圆)"
    rf"|{_NUM}股(?![东票份价本权息])"
    rf"|{_NUM}手(?![续册])"
    rf"|[{_CN}半]+[来多余几]?\s*个?\s*(?:万股|亿股|千股|百股|万手|万元|亿元|千元|百元|美元|港元|元|块|圆|万|亿)"
    rf"|{_NUM}[千百](?:万|元|块|股|手)?(?!分)"
    rf"|[{_CN}]+[来多余几]?\s*股(?![东票份价本权息])"
    rf"|[{_CN}]+[来多余几]?\s*手(?![续册])",
    re.IGNORECASE,
)

# 用户自由文本（--note、--falsify）更严：是账本里唯一由人手写的入口，宁可拒绝
_MONEY_WORD = "(?:持有|持仓|本金|资金|市值|成本|账户|规模|买了|卖了|买入|卖出|加仓|减仓|亏|赚|盈利|浮盈|浮亏)"
_NOT_MONEY = r"(?!\s*(?:个?交易日|日|天|周|个月|月|年|季度|季|次|成|半|段|点|%|％))"     # 时长、比例、分批，不是金额
_USER_WORD_RE = re.compile(rf"[万亿萬億]|thousand|million|billion|hundred|\d\s*e\s*\d|[{_CN}]+[来多余几]?\s*[千百股手元块]", re.IGNORECASE)
_DATE_RE = re.compile(r"\d{4}-\d{1,2}-\d{1,2}|\d{4}年")
_BIG_RE = re.compile(r"(?<![\d.])\d{4,}(?:\.\d+)?(?![\d.]*\s*[%％])")
# 数字两头都要锚住：不然“十二天”退一步只匹配“十”，绕过后面的豁免。周几、星期几、礼拜几是日子，不是金额
_NEAR_RE = re.compile(rf"{_MONEY_WORD}[^，。；;,\n]*?(?<![\d.周])\d[\d,，]*(?:\.\d+)?(?![\d.,，]){_NOT_MONEY}")
_NEAR_CN_RE = re.compile(rf"{_MONEY_WORD}[^，。；;,\n]*?(?<![{_CN}周期拜])[{_CN}]+(?![{_CN}]){_NOT_MONEY}")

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


LINE_SEPARATOR_CHARS = tuple(chr(c) for c in (0x2028, 0x2029, 0x0085))


def assert_user_text(text: str | None) -> None:
    """用户写的文字：金额样式、万亿等量级词（“万一”“万科”也会被拒）、资金词后面跟数字、四位以上的裸数都拒绝。

    比例、持有天数、三位以内的价位放行。
    """
    if not text:
        return
    if any(c in text for c in LINE_SEPARATOR_CHARS):
        raise PrivacyError("用户文字里有行分隔符这类看不见的字符")       # D1 事后改动 18：它们会把账本的一行切成两截
    t = _DATE_RE.sub(" ", text)
    if AMOUNT_RE.search(t) or _USER_WORD_RE.search(t) or _BIG_RE.search(t) or _NEAR_RE.search(t) or _NEAR_CN_RE.search(t):
        raise PrivacyError("用户文字里有金额、股数或资金规模样式的内容")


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
