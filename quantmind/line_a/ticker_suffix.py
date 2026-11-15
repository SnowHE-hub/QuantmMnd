"""quantmind.line_a.ticker_suffix — 给模型写的文字里不带后缀的股票代码补上交易所后缀（T-056 事后改动 1 的第二次补充，2026-11-15）.

站长要求：股票写成“名称 + 带交易所后缀的代码”，特别是名称。大脑的提示里写了这条规则；落盘之前再用这里的确定性后处理补后缀。

**包含规则**：只有同时满足下面三条才补，其余一律不动。
1. 代码在白名单里：正式计划的持仓和委托、备忘里标记和研究请求的 ticker（不含 F4 候选）；对应多个代码的 6 位数不收。
   不再剔除和指数撞号的代码（第二次补充第 6 条）：第 2 条要求旁边是这只股票自己的简称，指数名不会等于股票简称。
2. 这只股票的名称（lake stock_basic 的简称，允许去掉 *ST、ST 前缀）和代码挨在一起，只有五种写法：
   `名称 代码`、`名称（代码）`、`名称(代码)`、`代码（名称）`、`代码 名称`；中间只能隔空格、制表符、全角空格或括号，**所有写法都不跨行**。
3. 代码后面没有紧跟单位（元、块、千元、万、亿、股、手、份、%、点、个、只、家、笔、条、天、日、年、月、周、倍、人、户、次、吨、张、号、
   bp、bps、人民币、美元、港元、RMB、shares）：那是“名称 + 数量”。

名称比对两边都先做 NFKC（第二次补充第 7 条）：lake 的“万科Ａ”和文字里的“万科A”算同一个名称。文字本身不改，只在原文代码的位置上插入后缀。
全角字母和数字在别的语境里不误补：代码边界把全角字母、数字和半角的一样看待，单位也按 NFKC 后比对（“ＲＭＢ”算单位）。
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from pathlib import Path

_STOCK = re.compile(r"^(\d{6})\.(SH|SZ|BJ)$")
# 代码边界：全角字母、数字、下划线、句点和半角的一样看待；全角数字写的不算代码（第 7 条）
_CODE = re.compile(r"(?<![0-9A-Za-z_.０-９Ａ-Ｚａ-ｚ＿．])([0-9]{6})(?![0-9A-Za-z_０-９Ａ-Ｚａ-ｚ＿]|[.．][0-9A-Za-z０-９Ａ-Ｚａ-ｚ])")
_WS = " \t\u3000"                                   # 空格、制表符、全角空格；不含换行
_UNIT = re.compile(r"[ \t\u3000]*(?:千元|人民币|美元|港元|元|块|万|亿|股|手|份|%|％|点|个|只|家|笔|条|天|日|年|月|周|倍|人|户|次|吨|张|号"
                   r"|(?i:bps|bp|rmb|shares?)(?![A-Za-z]))")
_OPEN, _CLOSE = "（(", "）)"


@lru_cache(maxsize=4)
def load_reference(lake: str) -> dict[str, str]:
    """股票代码 → 简称。只读 lake 的 stock_basic；读不到的表跳过。"""
    import pyarrow.parquet as pq
    root = Path(lake)
    names: dict[str, str] = {}
    for f in ("stock_basic_full.parquet", "stock_basic.parquet"):
        p = root / f
        if p.is_file():
            t = pq.read_table(p, columns=["ts_code", "name"]).to_pydict()
            names.update({str(c): str(n).strip() for c, n in zip(t["ts_code"], t["name"], strict=True) if c and n})
    return names


def _nf(s: str) -> str:
    """只用于比对名称的 NFKC 归一化（全角字母、数字、符号变半角）；文字本身不改。"""
    return unicodedata.normalize("NFKC", s)


def _name_ends(s: str, forms: tuple[str, ...]) -> list[int]:
    """s 开头哪几段（按原文长度）归一化后正好是某个名称写法；原文位置不变，空白也不因归一化而放宽。"""
    return [k for k in range(1, min(len(s), 40) + 1) if _nf(s[:k]) in forms]


def _forms(name: str) -> tuple[str, ...]:
    """名称的写法（NFKC 归一化后）：简称本身；带 *ST、ST 前缀的，另收去掉前缀、换成另一种前缀的写法。"""
    name = _nf(name)
    base = re.sub(r"^\*?ST", "", name)
    extra = (base, "ST" + base, "*ST" + base) if base != name else ()
    return tuple(x for x in dict.fromkeys((name, *extra)) if x)


def whitelist(tickers, names: dict[str, str]) -> dict[str, tuple[str, tuple[str, ...]]]:
    """6 位数 → (带后缀的代码, 名称的写法)。只收有名称的股票代码；对应多个代码的不收。"""
    seen: dict[str, set[str]] = {}
    for t in tickers or ():
        m = _STOCK.match(str(t))
        if m and str(t) in names:
            seen.setdefault(m.group(1), set()).add(str(t))
    return {k: (next(iter(v)), _forms(names[next(iter(v))])) for k, v in seen.items() if len(v) == 1}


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
        before, after = text[max(0, m.start() - 40):m.start()].rstrip(_WS), text[m.end():]        # 只去空格类，不去换行：不跨行
        opened = bool(before) and before[-1] in _OPEN
        if opened:
            before = before[:-1].rstrip(_WS)
        if _nf(before).endswith(forms):                                              # 名称 代码 / 名称（代码）；先去空白再归一化
            ok = after.lstrip(_WS)[:1] in tuple(_CLOSE) if opened else not _UNIT.match(_nf(after[:20]))
        else:
            a = after.lstrip(_WS)
            if a[:1] in tuple(_OPEN):                                                 # 代码（名称）
                rest = a[1:].lstrip(_WS)
                ok = any(rest[k:].lstrip(_WS)[:1] in tuple(_CLOSE) for k in _name_ends(rest, forms))
            else:                                                                     # 代码 名称
                ok = bool(_name_ends(a, forms))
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
