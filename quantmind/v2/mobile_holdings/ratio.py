"""比例版页面：从诊断结果里按字段白名单留下来的那一版（预登记 W13.1、W19.2）.

纯函数，只用标准库和账本的隐私闸。输入是诊断函数的结果（里面有股数、成本、市值），输出恰好是白名单里的字段。
"""
from __future__ import annotations

import re

from quantmind.v2.decision_ledger.privacy import assert_clean, scrub

WHITELIST = "hr-2"                                    # 改字段要升版本号：版本号在页面里，进摘要。hr-2 加了 rules（预登记 W21）
PAGE_KEYS = ("as_of", "whitelist", "holdings")
ROW_KEYS = ("ticker", "name", "weight_pct", "holding_days", "action", "rules")
TICKER_RE = re.compile(r"^\d{6}\.(SH|SZ|BJ)$")
RULE_RE = re.compile(r"^R\db?_[a-z_]{1,40}$")      # 只放触发的规则编号；R 后面只有一位数字，编号里不许再有数字（W22）；说明文字和里面的数不放（W21）
MAX_RULES = 20
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAX_ROWS = 500


class RatioError(ValueError):
    """比例版不合规矩。消息是固定的说明，不带任何内容。"""


def _num(x) -> float | None:
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    x = float(x)
    return x if x == x and x not in (float("inf"), float("-inf")) else None


def build_page(diag: dict) -> dict:
    """诊断结果 → 比例版页面。占比 = 这一行的市值 ÷ 全部持仓行的市值之和 × 100，一位小数；分母不含现金和本金。"""
    if not isinstance(diag, dict):
        raise RatioError("诊断结果的形状不对")
    rows = diag.get("holdings")
    if not isinstance(rows, list) or len(rows) > MAX_ROWS:
        raise RatioError("诊断结果的形状不对")
    mvs = []
    for r in rows:
        pos = r.get("position") if isinstance(r, dict) else None
        mv = _num(pos.get("market_value")) if isinstance(pos, dict) else None
        mvs.append(mv if mv is not None and mv > 0 else None)
    total = sum(m for m in mvs if m is not None)
    out = []
    for r, mv in zip(rows, mvs, strict=True):
        pos = r.get("position") if isinstance(r.get("position"), dict) else {}
        hd = _num(pos.get("holding_days"))
        name = r.get("name")
        rules = r.get("triggered_rules")
        out.append({"ticker": r.get("ticker"), "name": scrub(name) if isinstance(name, str) else "",
                    "weight_pct": round(mv / total * 100, 1) if mv is not None and total > 0 else None,
                    "holding_days": int(hd) if hd is not None and hd >= 0 else None, "action": r.get("action"),
                    "rules": list(rules) if isinstance(rules, (list, tuple)) else ([] if rules is None else rules)})
    page = {"as_of": str(diag.get("as_of"))[:10], "whitelist": WHITELIST, "holdings": out}
    check_page(page)
    return page


def check_page(page: dict, actions: tuple[str, ...] | None = None, rule_ids: frozenset | None = None) -> None:
    """发布前的总检查：键恰好是白名单、每个值的类型和范围都对、过账本的隐私闸。有一处不对就整版不发。"""
    if not isinstance(page, dict) or tuple(page) != PAGE_KEYS:
        raise RatioError("比例版页面的字段不是白名单里的那几个")
    if not isinstance(page["as_of"], str) or not DATE_RE.match(page["as_of"]) or page["whitelist"] != WHITELIST:
        raise RatioError("比例版页面的日期或版本号不对")
    rows = page["holdings"]
    if not isinstance(rows, list) or len(rows) > MAX_ROWS:
        raise RatioError("比例版页面的行数不对")
    seen = set()
    for r in rows:
        if not isinstance(r, dict) or tuple(r) != ROW_KEYS:
            raise RatioError("比例版的行的字段不是白名单里的那几个")
        t, name, w, hd, act, rules = (r[k] for k in ROW_KEYS)
        if not isinstance(t, str) or not TICKER_RE.match(t) or t in seen:
            raise RatioError("比例版里有一行的代码不对或重复")
        seen.add(t)
        if not isinstance(name, str) or len(name) > 40:
            raise RatioError("比例版里有一行的名称不对")
        if w is not None and (isinstance(w, bool) or not isinstance(w, float) or not 0 <= w <= 100 or round(w, 1) != w):
            raise RatioError("比例版里有一行的占比不对")
        if hd is not None and (isinstance(hd, bool) or not isinstance(hd, int) or not 0 <= hd <= 36500):
            raise RatioError("比例版里有一行的持有天数不对")
        if not isinstance(act, str) or not 0 < len(act) <= 20 or (actions is not None and act not in actions):
            raise RatioError("比例版里有一行的动作不在诊断的动作集合里")
        if (not isinstance(rules, list) or len(rules) > MAX_RULES or len(set(rules)) != len(rules)
                or not all(isinstance(x, str) and RULE_RE.match(x) and (rule_ids is None or x in rule_ids) for x in rules)):
            raise RatioError("比例版里有一行的规则编号不对")
    try:
        assert_clean(page)
    except ValueError as e:
        raise RatioError("比例版没有通过账本的隐私闸") from e
