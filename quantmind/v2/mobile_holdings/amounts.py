"""金额版 ha-1：站长持仓每行的市值、成本、浮动盈亏和总市值（裁决补充 D3'；预登记 W23；docs/v2/mobile_holdings.md 第 9 节）.

纯函数，只用标准库。输入是诊断结果和已经检查过的比例版页面，输出是另一个文件的 data，与比例版并存：
金额不进比例版页面、不进摘要和行编号的原料、不进账本的任何事件（assert_absent 是写账本之前的边界断言）。

单位：人民币元，到分。写法：定点小数的字符串，恰好两位小数；在十进制上按 ROUND_HALF_UP 舍入；
没有 +、千分位、科学计数法；零写 0.00。异常的消息都是固定的说明，不带任何金额。
"""
from __future__ import annotations

import hashlib
import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

FORMAT = "ha-1"                                       # 改字段、改口径都要升版本号
CURRENCY = "CNY"
SCALE = 2
DATA_KEYS = ("format", "currency", "scale", "as_of", "ratio_page_sha256", "holdings", "total_market_value")
ROW_KEYS = ("ticker", "market_value", "cost", "unrealized_pnl")
AMOUNT_RE = re.compile(r"^-?(0|[1-9][0-9]{0,12})\.[0-9]{2}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
TOKEN_RE = re.compile(r"[0-9]+\.[0-9]+")              # 数字记号：边界断言按它比，不按子串比
CENT = Decimal("0.01")
LIMIT = Decimal(10) ** 13                             # 绝对值上限（不含）：超过整份金额版 failed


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
        pos = r.get("position") if isinstance(r.get("position"), dict) else {}
        mv = to_fen(_dec(pos.get("market_value")))
        if mv is not None and mv <= 0:
            mv = None                                 # 与比例版一致：没有市值或不大于 0 的行，市值为空
        sh, avg = _dec(pos.get("shares")), _dec(pos.get("avg_cost"))
        cost = to_fen(sh * avg) if sh is not None and avg is not None and sh > 0 and avg >= 0 else None
        pnl = to_fen(mv - cost) if mv is not None and cost is not None else None
        if mv is not None:
            total += mv
            any_mv = True
        out.append({"ticker": p["ticker"], "market_value": fmt(mv), "cost": fmt(cost), "unrealized_pnl": fmt(pnl)})
    tot = to_fen(total) if (any_mv or not out) else None
    data = {"format": FORMAT, "currency": CURRENCY, "scale": SCALE, "as_of": page.get("as_of"), "ratio_page_sha256": ratio_sha256(page_raw),
            "holdings": out, "total_market_value": fmt(tot)}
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
    if (data["format"], data["currency"], data["scale"]) != (FORMAT, CURRENCY, SCALE) or isinstance(data["scale"], bool):
        raise AmountsError("金额版的版本、币种或精度不对")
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
        if mv is not None and _parse(mv) <= 0:
            raise AmountsError("金额版里有一行的市值不对")
        want = None if mv is None or cost is None else fmt(to_fen(_parse(mv) - _parse(cost)))
        if pnl != want:
            raise AmountsError("金额版里有一行的浮动盈亏不等于市值减成本")
        if mv is not None:
            total += _parse(mv)
            any_mv = True
    tot = data["total_market_value"]
    if not _ok_amount(tot, signed=False) or tot != (fmt(to_fen(total)) if (any_mv or not rows) else None):
        raise AmountsError("金额版的总市值不等于各行市值之和")


def secrets(data: dict | None) -> set[str]:
    """这一版的全部金额（去掉负号）。边界断言拿它们去比。"""
    if not data:
        return set()
    vals = [data.get("total_market_value")] + [r.get(k) for r in data.get("holdings", []) for k in ROW_KEYS[1:]]
    return {v.lstrip("-") for v in vals if isinstance(v, str)}


def assert_absent(blob, data: dict | None) -> None:
    """边界断言（W23 第 3 条）：blob 里的数字记号一个都不许是这一版的金额。碰上就抛 AmountsError（消息里没有金额）。"""
    s = secrets(data)
    if not s:
        return
    text = blob.decode("utf-8", "replace") if isinstance(blob, (bytes, bytearray)) else str(blob)
    if s & set(TOKEN_RE.findall(text)):
        raise AmountsError("金额出现在不该出现的地方（账本事件或比例版），整次不写")
