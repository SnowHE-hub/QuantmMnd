"""金额版 ha-1：站长持仓每行的市值、成本、浮动盈亏和总市值（裁决补充 D3'；预登记 W23、W23.1；docs/v2/mobile_holdings.md 第 9 节）.

纯函数，只用标准库。输入是诊断结果和已经检查过的比例版页面，输出是另一个文件的 data，与比例版并存：
金额不进比例版页面、不进摘要和行编号的原料、不进账本的任何事件（assert_absent 是写账本之前的边界断言）。

单位：人民币元，到分。写法：定点小数的字符串，恰好两位小数；在十进制上按 ROUND_HALF_UP 舍入；
没有 +、千分位、科学计数法；零写 0.00。成本是移动加权平均口径，含买入费用，不扣分红（cost_basis）。
异常的消息都是固定的说明，不带任何金额。
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation

FORMAT = "ha-1"                                       # 改字段、改口径都要升版本号
CURRENCY = "CNY"
SCALE = 2
COST_BASIS = "moving_weighted_avg_incl_fees"          # 移动加权平均成本，含买入费用，不扣分红（W23.1 第 4 条）
DATA_KEYS = ("format", "currency", "scale", "cost_basis", "as_of", "ratio_page_sha256", "holdings", "total_market_value")
ROW_KEYS = ("ticker", "market_value", "cost", "unrealized_pnl")
AMOUNT_RE = re.compile(r"^-?(0|[1-9][0-9]{0,12})\.[0-9]{2}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
CENT = Decimal("0.01")
LIMIT = Decimal(10) ** 13                             # 绝对值上限（不含）：超过整份金额版 failed
PAD_BASE, PAD_ROW = 1024, 192                         # 定长：文件恰好 1024 + 192 × 行数 字节（W23.1 第 4 条）


class AmountsError(ValueError):
    """金额版不合规矩，或者金额出现在不该出现的地方。消息是固定的说明，不带任何内容。"""


def _dec(x) -> Decimal | None:
    """数 → Decimal。浮点数先取最短十进制写法（repr）再转，不经过二进制展开；不是有限的数返回 None。"""
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    if isinstance(x, float) and (x != x or x in (float("inf"), float("-inf"))):
        return None
    try:
        return Decimal(repr(x)) if isinstance(x, float) else Decimal(x)
    except InvalidOperation:                          # pragma: no cover  repr 总是合法的十进制写法
        return None


def to_fen(d: Decimal | None) -> Decimal | None:
    """舍入到分（ROUND_HALF_UP）。-0.00 归成 0.00。超上限抛 AmountsError。"""
    if d is None:
        return None
    if abs(d) >= LIMIT:
        raise AmountsError("金额超出上限")
    q = d.quantize(CENT, rounding=ROUND_HALF_UP)
    if q == 0:
        q = Decimal("0.00")
    if abs(q) >= LIMIT:
        raise AmountsError("金额超出上限")
    return q


def fmt(d: Decimal | None) -> str | None:
    return None if d is None else format(d, "f")


def amount(x) -> str | None:
    """一个数 → 金额字符串（到分），不是有限的数 → None。"""
    return fmt(to_fen(_dec(x)))


def _parse(s: str | None) -> Decimal | None:
    return None if s is None else Decimal(s)


def ratio_sha256(page_raw: bytes) -> str:
    return hashlib.sha256(page_raw).hexdigest()


def _row_raw(pos: dict) -> tuple[Decimal | None, Decimal | None]:
    """一行的市值原值（大于 0 才算有）和成本原值（均价 × 股数，十进制相乘，不舍入；股数大于 0、均价不为负才算有）。"""
    mv = _dec(pos.get("market_value"))
    sh, avg = _dec(pos.get("shares")), _dec(pos.get("avg_cost"))
    return (mv if mv is not None and mv > 0 else None,
            sh * avg if sh is not None and avg is not None and sh > 0 and avg >= 0 else None)


def build(diag: dict, page: dict, page_raw: bytes) -> dict:
    """诊断结果 + 比例版页面 → 金额版的 data。行与比例版一一对应、次序相同。"""
    rows = diag.get("holdings") if isinstance(diag, dict) else None
    prows = page.get("holdings") if isinstance(page, dict) else None
    if not isinstance(rows, list) or not isinstance(prows, list) or len(rows) != len(prows):
        raise AmountsError("诊断结果和比例版的行对不上")
    out, total, any_mv = [], Decimal("0.00"), False
    for r, p in zip(rows, prows, strict=True):
        if not isinstance(r, dict) or r.get("ticker") != p.get("ticker"):
            raise AmountsError("诊断结果和比例版的行对不上")
        mv_raw, cost_raw = _row_raw(r.get("position") if isinstance(r.get("position"), dict) else {})
        mv = to_fen(mv_raw)                           # 原值大于 0 而不到半分的写 0.00：比例版对这一行给了占比（W23.1 第 4 条）
        cost = to_fen(cost_raw)
        pnl = to_fen(mv - cost) if mv is not None and cost is not None else None      # 只用已经到分的两列相减
        if mv is not None:
            total += mv
            any_mv = True
        out.append({"ticker": p["ticker"], "market_value": fmt(mv), "cost": fmt(cost), "unrealized_pnl": fmt(pnl)})
    tot = to_fen(total) if (any_mv or not out) else None
    data = {"format": FORMAT, "currency": CURRENCY, "scale": SCALE, "cost_basis": COST_BASIS, "as_of": page.get("as_of"),
            "ratio_page_sha256": ratio_sha256(page_raw), "holdings": out, "total_market_value": fmt(tot)}
    check(data, page, page_raw)
    return data


def _ok_amount(v, *, signed: bool) -> bool:
    if v is None:
        return True
    if not isinstance(v, str) or not AMOUNT_RE.match(v) or v == "-0.00":
        return False
    return signed or not v.startswith("-")


def check(data: dict, page: dict, page_raw: bytes) -> None:
    """发布前的总检查：键恰好是这些、写法都对、三列恒等、总数等于各行之和、与比例版逐行对上。有一处不对就整份不发。"""
    if not isinstance(data, dict) or tuple(data) != DATA_KEYS:
        raise AmountsError("金额版的字段不是规定的那几个")
    if (data["format"], data["currency"], data["scale"], data["cost_basis"]) != (FORMAT, CURRENCY, SCALE, COST_BASIS) or isinstance(data["scale"], bool):
        raise AmountsError("金额版的版本、币种、精度或成本口径不对")
    if not isinstance(page, dict) or data["as_of"] != page.get("as_of"):
        raise AmountsError("金额版和比例版的日期不一致")
    if not isinstance(data["ratio_page_sha256"], str) or not SHA_RE.match(data["ratio_page_sha256"]) or data["ratio_page_sha256"] != ratio_sha256(page_raw):
        raise AmountsError("金额版和比例版不是同一版")
    rows, prows = data["holdings"], page.get("holdings")
    if not isinstance(rows, list) or not isinstance(prows, list) or len(rows) != len(prows):
        raise AmountsError("金额版和比例版的行对不上")
    total, any_mv = Decimal("0.00"), False
    for r, p in zip(rows, prows, strict=True):
        if not isinstance(r, dict) or tuple(r) != ROW_KEYS or r["ticker"] != p.get("ticker"):
            raise AmountsError("金额版的行和比例版对不上，或者字段不是规定的那几个")
        mv, cost, pnl = r["market_value"], r["cost"], r["unrealized_pnl"]
        if not (_ok_amount(mv, signed=False) and _ok_amount(cost, signed=False) and _ok_amount(pnl, signed=True)):
            raise AmountsError("金额版里有一个金额的写法不对")
        want = None if mv is None or cost is None else fmt(to_fen(_parse(mv) - _parse(cost)))
        if pnl != want:
            raise AmountsError("金额版里有一行的浮动盈亏不等于市值减成本")
        if mv is not None:
            total += _parse(mv)
            any_mv = True
    tot = data["total_market_value"]
    if not _ok_amount(tot, signed=False) or tot != (fmt(to_fen(total)) if (any_mv or not rows) else None):
        raise AmountsError("金额版的总市值不等于各行市值之和")


def pad(raw: bytes, rows: int) -> bytes:
    """补 ASCII 空格到定长 1024 + 192 × 行数：文件长度只随行数变，不随金额的位数变（W23.1 第 4 条）。"""
    n = PAD_BASE + PAD_ROW * rows
    if len(raw) > n:
        raise AmountsError("金额版比定长还长")
    return raw + b" " * (n - len(raw))


# ---------------------------------------------------------------------------- 边界断言：按数值比（W23.1 第 3 条）
COARSE_MIN = Decimal(1000)                            # 绝对值不小于它的金额，另加整数部分、按元、按角舍入的值
# 按路径豁免（W23.3 第 2、3 条；W23.4 第 1、2 条）：只有白名单路径上、不超过上限的数不比；其他路径上的 JSON 数不论大小一律与全部值比。
# 路径里数组下标记作 "*"；看起来是 JSON 的字符串（page_raw）解析之后路径接着往下走。路径要整条相等。
# “页面在哪里”由调用方用 shape 说明，不靠根路径默认：页面原文（页面在根上）、比例版文件（页面在 data.page、data.page_raw）、其他（没有任何豁免）。
SHAPE_PAGE, SHAPE_FILE, SHAPE_OTHER = "page", "file", "other"
_PAGE_AT = {SHAPE_PAGE: ((),), SHAPE_FILE: (("data", "page"), ("data", "page_raw")), SHAPE_OTHER: ()}
_ROW = ("holdings", "*")
WEIGHT_MAX = 100                                      # 占比：check_page 限定 0–100
DAYS_MAX = 36500                                      # 持有天数：check_page 限定不超过 36500


def _leaf(name: str) -> dict:
    return {shape: frozenset(p + _ROW + (name,) for p in roots) for shape, roots in _PAGE_AT.items()}


_WEIGHT_PATHS, _DAYS_PATHS = _leaf("weight_pct"), _leaf("holding_days")
_NAME_PATHS = _leaf("name")                           # 名称里的文字整数不比（中证1000ETF）；带小数点的照样比
_VERSION_PATH = ("schema_version",)                   # 只在比例版文件的根上，只在恰好等于调用方给的版本号时不比（W23.4 第 2 条）
_IDENT = re.compile(r"^(?:[0-9a-f]{16,64}|pv:[0-9a-f]{16}:[0-9a-f]{16}|view:[a-z_]+:\d{4}-\d{2}-\d{2}:[0-9a-f]{64}|\d{4}-\d{2}-\d{2}|\d{6}\.(?:SH|SZ|BJ)"
                    r"|\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:[+-]\d{2}:\d{2}|Z)?)$")
_SEP = re.compile(r"(?<=\d)[,_'    ](?=\d{3}(?!\d))")
_NUM = re.compile(r"\d+(?:\.\d+)?(?:[eE][-+]?\d{1,3})?(万|亿)?|\.\d+")
_MUL = {"万": Decimal(10) ** 4, "亿": Decimal(10) ** 8}


@dataclass(frozen=True)
class Secrets:
    """这一版要守住的数（都取绝对值，不为 0）。exact：金额本身和未舍入的原值；whole：不小于 1000 的整数部分和按元舍入；jiao：按角舍入。"""
    exact: frozenset = frozenset()
    whole: frozenset = frozenset()
    jiao: frozenset = frozenset()

    def __bool__(self) -> bool:
        return bool(self.exact)


def raw_values(diag: dict | None) -> list[Decimal]:
    """诊断结果里没有舍入的市值和成本原值（漏出去最可能是这个形状）。"""
    out = []
    rows = diag.get("holdings") if isinstance(diag, dict) else None
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, dict) and isinstance(r.get("position"), dict):
            out += [v for v in _row_raw(r["position"]) if v is not None]
    return out


def secrets(data: dict | None, diag: dict | None = None) -> Secrets:
    """金额版 data 里的金额加诊断结果里的原值。金额版没有做成（data 为空）时，原值照样要守。"""
    data = data or {}
    vals = [data.get("total_market_value")] + [r.get(k) for r in data.get("holdings") or [] for k in ROW_KEYS[1:]]
    nums = [Decimal(v) for v in vals if isinstance(v, str)] + raw_values(diag)
    exact, whole, jiao = set(), set(), set()
    for v in nums:
        a = abs(v)
        if a == 0:
            continue
        exact.add(a)
        if a >= COARSE_MIN:
            whole |= {a.to_integral_value(rounding=ROUND_DOWN), a.quantize(Decimal(1), rounding=ROUND_HALF_UP)}
            jiao.add(a.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
    return Secrets(frozenset(exact), frozenset(whole), frozenset(jiao))


def _text_numbers(s: str):
    """一段文字里的数：(值, 是不是整数写法)。先 NFKC（全角转半角），去掉数字之间的千分位，认科学计数法和万、亿。"""
    s = _SEP.sub("", unicodedata.normalize("NFKC", s))
    for m in _NUM.finditer(s):
        tok, unit = m.group(0), m.group(1)
        body = tok[:-1] if unit else tok
        try:
            v = Decimal(body) * _MUL.get(unit, 1)
        except InvalidOperation:
            continue
        yield v, not (unit or "." in body or "e" in body.lower())


def _numbers(x, path: tuple = ()):
    """(值, 种类, 路径)：dec 文字里带小数点（或指数、万、亿）的数；int_str 文字里的整数；float_json JSON 小数；int_json JSON 整数。形状固定的标识符不扫。

    路径是从最外层到这个数的键（数组下标记作 "*"）；对象的键本身算在它所在对象的路径上；JSON 字符串解析之后路径接着往下走。
    """
    if isinstance(x, bool) or x is None:
        return
    if isinstance(x, dict):
        for k, v in x.items():
            yield from _numbers(k, path)
            yield from _numbers(v, path + (k,))
    elif isinstance(x, (list, tuple)):
        for v in x:
            yield from _numbers(v, path + ("*",))
    elif isinstance(x, int):
        yield Decimal(x), "int_json", path
    elif isinstance(x, float):
        if x == x and x not in (float("inf"), float("-inf")):
            yield Decimal(repr(x)), "float_json", path
    elif isinstance(x, str):
        if _IDENT.match(x):
            return
        if x[:1] in "{[":
            try:
                inner = json.loads(x)
            except ValueError:
                inner = None
            if isinstance(inner, (dict, list)):
                yield from _numbers(inner, path)
                return
        for v, is_int in _text_numbers(x):
            yield v, "int_str" if is_int else "dec", path


def _exempt(v: Decimal, kind: str, path: tuple, shape: str, version: int | None) -> bool:
    """这个数在不在这种形状的白名单路径上、而且没超过那条路径的上限（W23.3 第 2、3 条，W23.4 第 1、2 条）。不在白名单上的一律要比。"""
    a = abs(v)
    if kind == "int_str":
        return path in _NAME_PATHS[shape]
    if kind == "int_json":
        return ((path in _DAYS_PATHS[shape] and a <= DAYS_MAX) or (path in _WEIGHT_PATHS[shape] and a <= WEIGHT_MAX)
                or (shape == SHAPE_FILE and version is not None and path == _VERSION_PATH and v == version))
    if kind == "float_json":
        return path in _WEIGHT_PATHS[shape] and a <= WEIGHT_MAX
    return False


def assert_absent(obj, s: Secrets, *, shape: str = SHAPE_OTHER, schema_version: int | None = None) -> None:
    """边界断言：obj（JSON 对象，或 JSON / 文字的字节、字符串）里的数，按数值一个都不许是这一版的金额。碰上就抛 AmountsError（消息里没有金额）。

    shape 由调用方说明 obj 是什么：SHAPE_PAGE 页面原文，SHAPE_FILE 比例版文件，默认 SHAPE_OTHER（事件等）没有任何豁免。
    schema_version 只在 SHAPE_FILE 时有用：根上的 schema_version 恰好等于它时不比。
    """
    if shape not in _PAGE_AT:
        raise ValueError("shape 不是规定的那几种")
    if not s:
        return
    if isinstance(obj, (bytes, bytearray)):
        obj = obj.decode("utf-8", "replace")
    if isinstance(obj, str):
        try:
            obj = json.loads(obj)
        except ValueError:
            pass
    for v, kind, path in _numbers(obj):
        a = abs(v)
        if _exempt(v, kind, path, shape, schema_version):
            continue
        if a in s.whole if kind == "int_str" else a in s.exact or a in s.whole or a in s.jiao:
            raise AmountsError("金额出现在不该出现的地方（账本事件或比例版），整次不写")
