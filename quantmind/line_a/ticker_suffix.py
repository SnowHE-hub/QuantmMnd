"""quantmind.line_a.ticker_suffix — 给模型写的文字里不带后缀的股票代码补上交易所后缀（T-056 事后改动 1，2026-11-15）.

站长要求：股票一律写成“名称 + 带交易所后缀的代码”。大脑的提示里写了这条规则，但不能只靠提示：
备忘落盘之前，用这里的确定性后处理把**不带后缀、但在 lake 代码表里唯一对应一个代码**的 6 位数补上后缀。

不动的：
- 代码表里没有的 6 位数；对应多个代码的（例如 000001 既是 000001.SZ 平安银行，又是 000001.SH 上证指数）；
- 已经带后缀的（600519.SH）、前后紧挨字母数字或 . , : / - _ # @ $ ¥ 的（编号、路径、小数、金额）；
- 后面跟着单位（元、万、亿、股、手、份、%、点、个、只、家、天……）的，那是数量不是代码；
- 前面只隔空白、冒号、等号就是金额类的词（市值、成本、金额、本金、资金、余额、净值、现金、资产、盈亏、价格……）的：可能是金额，
  把金额改成代码会改掉意思，宁可不动；
- 日期（8 位）、更长的数字。
只改文字，不加名称、不改别的字。
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

CODE_TABLES = ("stock_basic_full.parquet", "stock_basic.parquet", "index_daily.parquet", "index_daily_extra.parquet")
_FULL = re.compile(r"^(\d{6})\.(SH|SZ|BJ|CSI)$")
_UNITS = ("元", "块", "万", "亿", "股", "手", "份", "%", "％", "点", "个", "只", "家", "笔", "条", "天", "日", "年", "月", "周", "倍", "人", "户", "次",
          "吨", "张", "bp", "BP", "bps")
_MONEY = ("市值", "成本", "金额", "本金", "资金", "余额", "净值", "现金", "资产", "盈亏", "价格", "市价", "股价", "收入", "营收", "利润", "规模", "估值",
          "总额", "价", "额")
_BARE = re.compile(r"(?<![0-9A-Za-z_.,:/#@$¥￥\-])(\d{6})(?![0-9A-Za-z_])(?!\.\d)(?!\.(?i:sh|sz|bj|csi)(?![A-Za-z]))")   # 已有后缀（大小写都算）不再加
_LABEL_GAP = re.compile(r"[\s:：=]*$")


@lru_cache(maxsize=4)
def load_codes(lake: str) -> dict[str, str]:
    """6 位数 → 唯一的带后缀代码。只读 lake 的代码表；读不到的表跳过。对应多个代码的 6 位数不收。"""
    import pyarrow.parquet as pq
    root = Path(lake)
    files = [root / f for f in CODE_TABLES] + sorted((root / "bse").glob("*.parquet")) if root.is_dir() else []
    seen: dict[str, set[str]] = {}
    for f in files:
        try:
            if "ts_code" not in pq.read_schema(f).names:
                continue
            col = pq.read_table(f, columns=["ts_code"]).column("ts_code").to_pylist()
        except (OSError, ValueError):
            continue
        for c in set(map(str, col)):
            m = _FULL.match(c)
            if m:
                seen.setdefault(m.group(1), set()).add(c)
    return {k: next(iter(v)) for k, v in seen.items() if len(v) == 1}


def add_suffix(text: str, codes: dict[str, str]) -> tuple[str, list[tuple[str, str]]]:
    """返回 (改过的文字, [(原来的 6 位数, 补成的代码), ...])。"""
    if not isinstance(text, str) or not text or not codes:
        return text, []
    changes: list[tuple[str, str]] = []

    def fix(m: re.Match) -> str:
        d = m.group(1)
        full = codes.get(d)
        if full is None:
            return d
        rest = text[m.end():].lstrip()
        if rest.startswith(_UNITS):
            return d
        head = text[:m.start()]
        head = head[:_LABEL_GAP.search(head).start()]
        if head.endswith(_MONEY):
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
