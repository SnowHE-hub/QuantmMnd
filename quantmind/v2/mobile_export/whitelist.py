"""研究层卡片的字段白名单（Judge B1 的 I-1）.

冻结事件里的条目和 context 不再原样透传：每个段点名列出能出去的字段，并且每个字段有类型和取值范围。
清单之外的字段丢掉；清单之内但类型或范围不对的也丢掉（数值金丝雀靠这个拦：隐私闸只看键名和文字，看不见裸数字）。
丢了什么只记字段名和个数，进 ops/，值不记。以后冻结事件加了新字段，默认出不去，要在这里点名。
"""
from __future__ import annotations

import math
import re
from collections.abc import Callable

from quantmind.v2.decision_ledger.privacy import find_violation

DROP = object()                       # 校验函数返回它 = 这个值不许出去
# 校验用的正则一律以 \Z 结尾（$ 会放过末尾的一个换行）、数字写 [0-9]（\d 会认 Unicode 数字）：事后改动 28.2、28.3
ALIAS_RE = re.compile(r"^paper_[a-z]\Z")
DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
TICKER_RE = re.compile(r"^[0-9A-Za-z]{1,8}\.(SH|SZ|BJ)\Z")    # \Z：$ 会放过末尾的一个换行（事后改动 28.2）
SIDES = ("buy", "sell", "risk", "hold")


def num(lo: float, hi: float) -> Callable:
    def f(v):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
            return DROP
        return v
    return f


def integer(lo: int, hi: int) -> Callable:
    def f(v):
        if isinstance(v, float) and v.is_integer():
            v = int(v)
        if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
            return DROP
        return v
    return f


def text(maxlen: int, pattern: re.Pattern | None = None) -> Callable:
    def f(v):
        if not isinstance(v, str) or len(v) > maxlen or (pattern is not None and not pattern.match(v)) or find_violation({"v": v}) is not None:
            return DROP
        return v
    return f


def boolean(v):
    return v if isinstance(v, bool) else DROP


def enum(*values) -> Callable:
    return lambda v: v if isinstance(v, str) and v in values else DROP


def either(*fs: Callable) -> Callable:
    def f(v):
        for g in fs:
            r = g(v)
            if r is not DROP:
                return r
        return DROP
    return f


def listof(item: Callable, maxn: int) -> Callable:
    def f(v):
        if not isinstance(v, list) or len(v) > maxn:
            return DROP
        out = [item(x) if x is not None else None for x in v]
        return DROP if any(x is DROP for x in out) else out
    return f


def mapping(key: Callable, value: Callable, maxn: int = 200) -> Callable:
    def f(v):
        if not isinstance(v, dict) or len(v) > maxn:
            return DROP
        out = {}
        for k, x in v.items():
            if key(k) is DROP:
                return DROP
            r = None if x is None else value(x)
            if r is DROP:
                return DROP
            out[k] = r
        return out
    return f


def record(fields: dict) -> Callable:
    """嵌套对象：里面的字段同样点名；多出来的键丢掉（不整体作废），类型不对的字段置空。"""
    def f(v):
        if not isinstance(v, dict):
            return DROP
        out = {}
        for k, g in fields.items():
            x = v.get(k)
            r = None if x is None else g(x)
            out[k] = None if r is DROP else r
        return out
    return f


PRICE = num(0, 20000)                 # A 股价位。六位以上的数进不来
RATIO = num(0, 1)
CONF = either(num(0, 1), text(20))
SHORT, LONG = text(80), text(400)

# 卡片的公共字段（所有段相同）
CARD = {"ticker": text(12, TICKER_RE), "name": text(40), "action": text(40), "side_class": enum(*SIDES), "rationale": text(4000)}

DETAIL = {
    "premarket": {"rank": integer(1, 10000), "industry": text(40), "composite": num(-1000, 1000), "composite_label": text(200),
                  "weight": RATIO, "weight_binding": SHORT, "entry_low": PRICE, "entry_high": PRICE, "stop": PRICE, "ens_pct": num(0, 100),
                  "risk_flags": listof(record({"kind": text(40), "text": LONG}), 50), "confidence": CONF},
    "paper_orders": {"tiers": mapping(text(10, ALIAS_RE), num(0, 5), 10), "ranks": mapping(text(10, ALIAS_RE), integer(1, 10000), 10),
                     "decided": either(boolean, text(40)), "confidence": CONF},
    "brain": {"confidence": CONF},
    "veto": {"confidence": CONF},
}

CONTEXT = {
    "premarket": {"view": text(40), "version": SHORT,
                  "regime": record({"state": text(40), "state_cn": text(40), "raw_state_cn": text(40), "days_in_state": num(0, 100000),
                                    "evidence_id": text(120)}),
                  "style": record({"style": text(40), "exposure_cap": RATIO, "why": LONG, "reason": LONG}),
                  "excluded": mapping(text(120), integer(0, 100000), 50), "veto_count": integer(0, 100000), "candidates_reason": LONG,
                  "notes": listof(LONG, 50), "ranking": text(200)},
    "paper_orders": {"today_is_rebalance": boolean, "next_rebalance": text(10, DATE_RE), "kill_switch": either(boolean, text(40)),
                     "tiers": listof(text(10, ALIAS_RE), 10), "ratio_note": LONG},
    "veto": {"display_note": LONG},
    "brain": {"summary": text(4000), "market_view": text(4000), "n_questions_for_user": integer(0, 1000), "confidence_note": text(200)},
}


def keep(obj: dict | None, spec: dict, dropped: list, where: str) -> dict:
    """按 spec 留下字段。obj 里多出来的键、类型或范围不对的值，都记进 dropped（只记位置和键名）。"""
    obj = obj if isinstance(obj, dict) else {}
    out = {}
    for k, f in spec.items():
        v = obj.get(k)
        if v is None:
            out[k] = None
            continue
        r = f(v)
        if r is DROP:
            dropped.append(f"{where}.{k}")
            out[k] = None
        else:
            out[k] = r
    dropped.extend(f"{where}.{k}" for k in obj if k not in spec)
    return out
