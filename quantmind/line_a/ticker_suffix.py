"""quantmind.line_a.ticker_suffix — 给模型写的文字里不带后缀的股票代码补上交易所后缀（T-056 事后改动 1 及其补充，2026-11-15）.

站长要求：股票一律写成“名称 + 带交易所后缀的代码”。大脑的提示里写了这条规则，但不能只靠提示：
备忘落盘之前，用这里的确定性后处理补后缀。

**只补白名单里的代码**（Judge C-A1）：白名单来自当天大脑输入里的结构化 ticker 字段（正式计划的持仓和委托、F4 候选、
备忘里标记和研究请求的 ticker），不用 lake 的全量代码表。全量表里常见的上交所、中证指数代码和深市股票撞号，
“科创50 000688”会被补成国城矿业的 000688.SZ。白名单里同一个 6 位数对应多个代码的，不补。

即使在白名单里，下面这些写法也不补（都是经验规则，不保证覆盖所有非代码的 6 位数）：
- 已有后缀（大小写都算）、别的后缀写法（600519.SS、600519.XSHG、“600519 SH”）、区间（600519-600520）；
- 前后紧挨字母数字或 . , : / - _ # @ $ ¥（编号、路径、小数、千分位）；
- 后面跟单位或“号”（元、万、股、%、点、只、家、号……）；
- 前面是金额、数量类的词（市值、成本、约、超、达、为、合计、量、流入、流出……）、指数名（上证50、中证A500……）、电话或区号、“第”。
日期（8 位）、更长的数字不会匹配。只改文字，不加名称、不改别的字。
"""
from __future__ import annotations

import re
from collections.abc import Iterable

_FULL = re.compile(r"^(\d{6})\.(SH|SZ|BJ|CSI)$")
_UNITS = ("元", "块", "万", "亿", "股", "手", "份", "%", "％", "点", "个", "只", "家", "笔", "条", "天", "日", "年", "月", "周", "倍", "人", "户", "次",
          "吨", "张", "号", "bp", "BP", "bps")
# 前面是这些词（只隔空白、冒号、等号）时不补：可能是金额、数量、编号、电话
_BEFORE = ("市值", "成本", "金额", "本金", "资金", "余额", "净值", "现金", "资产", "盈亏", "价格", "市价", "股价", "收入", "营收", "利润", "规模", "估值",
           "总额", "价", "额", "约", "超", "达", "为", "逾", "近", "合计", "共计", "总计", "量", "流入", "流出", "不足", "超过", "高达", "第",
           "电话", "手机", "传真", "热线")
_INDEX_BEFORE = re.compile(r"(?:指数|成指|综指|指|50|100|180|300|380|500|800|1000|2000|A500|红利|全指|国债|企债)[\s:：=]*$")
_PHONE_BEFORE = re.compile(r"\(\d{3,4}\)\s*$|（\d{3,4}）\s*$")
_BARE = re.compile(r"(?<![0-9A-Za-z_.,:/#@$¥￥\-])(\d{6})(?![0-9A-Za-z_])(?!\.\d)(?!\.[A-Za-z])(?!-\d)(?!\s+(?i:sh|sz|bj|csi)\b)")
_LABEL_GAP = re.compile(r"[\s:：=]*$")
_LOOKBACK = 16                                   # 只看前面 16 个字：判断前缀用不着整段文字


def whitelist(tickers: Iterable) -> dict[str, str]:
    """6 位数 → 唯一的带后缀代码。只收形如 600519.SH 的结构化 ticker；同一个 6 位数对应多个代码的不收。"""
    seen: dict[str, set[str]] = {}
    for t in tickers or ():
        m = _FULL.match(str(t))
        if m:
            seen.setdefault(m.group(1), set()).add(str(t))
    return {k: next(iter(v)) for k, v in seen.items() if len(v) == 1}


def add_suffix(text: str, codes: dict[str, str]) -> tuple[str, list[tuple[str, str]]]:
    """返回 (改过的文字, [(原来的 6 位数, 补成的代码), ...])。codes 是 whitelist() 的结果。"""
    if not isinstance(text, str) or not text or not codes:
        return text, []
    changes: list[tuple[str, str]] = []

    def fix(m: re.Match) -> str:
        d = m.group(1)
        full = codes.get(d)
        if full is None:
            return d
        if text[m.end():m.end() + 8].lstrip().startswith(_UNITS):
            return d
        near = text[max(0, m.start() - _LOOKBACK):m.start()]
        head = near[:_LABEL_GAP.search(near).start()]
        if head.endswith(_BEFORE) or _INDEX_BEFORE.search(near) or _PHONE_BEFORE.search(near):
            return d
        changes.append((d, full))
        return full
    return _BARE.sub(fix, text), changes


MEMO_TEXT_FIELDS = ("summary", "market_view")


def suffix_memo(memo: dict, codes: dict[str, str]) -> tuple[dict, list[dict]]:
    """大脑备忘里给人看的文字字段：summary、market_view、questions_for_user，标记和研究请求的 reason。结构化字段（ticker、evidence_ids、action）不动。"""
    if not memo:
        return memo, []
    out, log = dict(memo), []

    def one(where: str, s):
        new, ch = add_suffix(s, codes)
        log.extend({"field": where, "from": a, "to": b} for a, b in ch)
        return new
    for k in MEMO_TEXT_FIELDS:
        if isinstance(out.get(k), str):
            out[k] = one(k, out[k])
    if isinstance(out.get("questions_for_user"), list):
        out["questions_for_user"] = [one(f"questions_for_user[{i}]", q) for i, q in enumerate(out["questions_for_user"])]
    for key in ("flags", "research_requests"):
        if isinstance(out.get(key), list):
            out[key] = [(r | {"reason": one(f"{key}[{i}].reason", r["reason"])}) if isinstance(r, dict) and isinstance(r.get("reason"), str) else r
                        for i, r in enumerate(out[key])]
    return out, log
