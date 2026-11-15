"""quantmind.line_a.ticker_suffix — 给模型写的文字里不带后缀的股票代码补上交易所后缀（T-056 事后改动 1 的第二次补充，2026-11-15）.

站长要求：股票写成“名称 + 带交易所后缀的代码”，特别是名称。大脑的提示里写了这条规则；落盘之前再用这里的确定性后处理补后缀。

**包含规则**（取代原来的排除规则）：只有同时满足下面三条才补，其余一律不动。
1. 代码在白名单里：正式计划的持仓和委托、备忘里标记和研究请求的 ticker（不含 F4 候选）；
   和指数撞号的 6 位数（lake 的指数行情表加一份常用指数的静态清单）、对应多个代码的 6 位数，都不在白名单里。
2. 这只股票的名称（lake stock_basic 的简称，允许去掉 *ST、ST 前缀）和代码挨在一起，只有五种写法：
   `名称 代码`、`名称（代码）`、`名称(代码)`、`代码（名称）`、`代码 名称`；中间只能隔空白或括号（`代码 名称` 只许空格、制表符，不跨行）。
3. 代码后面没有紧跟单位（股、元、万、亿、手、份、%、美元、港元）：那是“名称 + 数量”。
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

# 常用的上交所、深交所、中证指数代码（6 位数）：和股票撞号的一律不补。lake 的指数行情表里出现过的也算
INDEX_CODES = frozenset({
    "000001", "000002", "000003", "000009", "000010", "000012", "000013", "000015", "000016", "000300", "000510", "000688", "000698", "000852",
    "000903", "000904", "000905", "000906", "000922", "000985", "399001", "399005", "399006", "399106", "399300", "399303", "399330", "399673",
    "930050", "932000"})
_STOCK = re.compile(r"^(\d{6})\.(SH|SZ|BJ)$")
_ANY = re.compile(r"^(\d{6})\.[A-Z]+$")
_CODE = re.compile(r"(?<![0-9A-Za-z_.])(\d{6})(?![0-9A-Za-z_]|\.[0-9A-Za-z])")
_UNIT = re.compile(r"\s*(?:股|元|万|亿|手|份|%|％|美元|港元)")
_OPEN, _CLOSE = "（(", "）)"
_GAP = re.compile(r"^[ \t　]*")


@lru_cache(maxsize=4)
def load_reference(lake: str) -> tuple[dict[str, str], frozenset[str]]:
    """(股票代码 → 简称, 指数的 6 位数)。只读 lake；读不到的表跳过。"""
    import pyarrow.parquet as pq
    root = Path(lake)
    names: dict[str, str] = {}
    for f in ("stock_basic_full.parquet", "stock_basic.parquet"):
        p = root / f
        if p.is_file():
            t = pq.read_table(p, columns=["ts_code", "name"]).to_pydict()
            names.update({str(c): str(n).strip() for c, n in zip(t["ts_code"], t["name"], strict=True) if c and n})
    index = set(INDEX_CODES)
    for f in ("index_daily.parquet", "index_daily_extra.parquet"):
        p = root / f
        if p.is_file():
            index |= {m.group(1) for c in set(pq.read_table(p, columns=["ts_code"]).column("ts_code").to_pylist()) if (m := _ANY.match(str(c)))}
    return names, frozenset(index)


def _forms(name: str) -> tuple[str, ...]:
    """名称的写法：简称本身；带 *ST、ST 前缀的，另收去掉前缀、换成另一种前缀的写法。"""
    base = re.sub(r"^\*?ST", "", name)
    extra = (base, "ST" + base, "*ST" + base) if base != name else ()
    return tuple(x for x in dict.fromkeys((name, *extra)) if x)


def whitelist(tickers, names: dict[str, str], index: frozenset[str] | set[str] = INDEX_CODES) -> dict[str, tuple[str, tuple[str, ...]]]:
    """6 位数 → (带后缀的代码, 名称的写法)。只收有名称的股票代码；和指数撞号的、对应多个代码的不收。"""
    seen: dict[str, set[str]] = {}
    for t in tickers or ():
        m = _STOCK.match(str(t))
        if m and str(t) in names:
            seen.setdefault(m.group(1), set()).add(str(t))
    return {k: (next(iter(v)), _forms(names[next(iter(v))])) for k, v in seen.items() if len(v) == 1 and k not in index}


def add_suffix(text: str, wl: dict) -> tuple[str, list[tuple[str, str]]]:
    """返回 (改过的文字, [(原来的 6 位数, 补成的代码), ...])。wl 是 whitelist() 的结果。"""
    if not isinstance(text, str) or not text or not wl:
        return text, []
    changes: list[tuple[str, str]] = []

    def fix(m: re.Match) -> str:
        d = m.group(1)
        if d not in wl:
            return d
        code, forms = wl[d]
        before, after = text[max(0, m.start() - 40):m.start()].rstrip(), text[m.end():]
        opened = bool(before) and before[-1] in _OPEN
        if opened:
            before = before[:-1].rstrip()
        if before.endswith(forms):                                                   # 名称 代码 / 名称（代码）
            ok = after.lstrip()[:1] in tuple(_CLOSE) if opened else not _UNIT.match(after)
        else:
            a = after.lstrip()
            if a[:1] in tuple(_OPEN):                                                 # 代码（名称）
                rest = a[1:].lstrip()
                ok = any(rest.startswith(f) and rest[len(f):].lstrip()[:1] in tuple(_CLOSE) for f in forms)
            else:                                                                     # 代码 名称：中间只许空格、制表符（不跨行）
                ok = _GAP.sub("", after, count=1).startswith(forms)
        if not ok:
            return d
        changes.append((d, code))
        return code
    return _CODE.sub(fix, text), changes


MEMO_TEXT_FIELDS = ("summary", "market_view")


def suffix_memo(memo: dict, wl: dict) -> tuple[dict, list[dict]]:
    """大脑备忘里给人看的文字字段：summary、market_view、questions_for_user，标记和研究请求的 reason。结构化字段（ticker、evidence_ids、action）不动。"""
    if not memo:
        return memo, []
    out, log = dict(memo), []

    def one(where: str, s):
        new, ch = add_suffix(s, wl)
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
