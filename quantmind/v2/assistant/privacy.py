"""quantmind.v2.assistant.privacy — 发给外部模型之前的本机隐私检查（Judge P5.1 B1 之后的 v2）.

问题文本会原样进入发给 DeepSeek 的消息，所以在本机先查，命中就拒绝发送并说明（不改写、不猜）：
1. 本地对账（最可靠）：把问题里的每个数（全角、中文数字"一千二百""五十六块七毛八"、千分位、万 / 亿换算后）与本机
   持仓库里所有账户的股数、成交价、费用、成本金额、本金比较，相同（< 1000 的整数要求相等，其余相对误差 ≤ 0.5%）
   就拒绝——不需要第一人称也能挡住"1200 股 56.78""345678 元买宁德时代合适吗"；
2. harness.llm 的私密标记（"我的持仓""账户规模"等，assert_public 同一套）；
3. 账户名：NFKC、大小写、繁简（常用字表）、空白和标点归一之后，任一账户名出现在问题里；
4. 个人持仓的写法：第一人称 / 持仓 / 交易用语（我、持有、仓位、成本、本金、买了、进的、亏了、止损、bought、shares、
   my position……）与数量型数字同时出现；"数字 + 股 / 手"（不含万股、亿股这种公司口径）与"数字 + shares"不论有无第一人称都拒绝。
股票代码只剥真正的代码：带 .SH / .SZ / .BJ 后缀的，或在代码表里、后面不跟金额 / 数量单位的 6 位数（is_ticker 由 engine 传入）；
其他 6 位数（例如本金 500000）照样当数字检查。公开问法（营业成本、总市值、市值 2 万亿、机构持仓、减持公告）不受影响。
持仓诊断请用 include_holdings，在本机生成，不经过模型。
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable

from quantmind.line_a.harness.llm import PrivateContentError, assert_public

PERSONAL = re.compile(
    r"我|本人|俺|咱|自己|持有|持仓|仓位|建仓|加仓|减仓|补仓|满仓|半仓|空仓|清仓|割肉|抄底|成本|买入价|买入均价|摊薄|本金|"
    r"浮盈|浮亏|盈亏|股数|账户|买了|买的|买入了|进的|进了|入的|入了|卖了|卖的|卖出了|止损|止盈|亏了|赔了|赚了|被套|套牢|回本|"
    r"\bmy\b|\bmine\b|\bme\b|\bI\b|\bI'm\b|\bbought\b|\bsold\b|\bshares?\b|\bportfolio\b|P&L|\bPnL\b|\bentry\b|"
    r"\bholdings?\b|cost basis|\bposition\b", re.IGNORECASE)
# 公开财务用语里也有"成本""持仓""账户""持有"：先去掉这些复合词，再查持仓用语
PUBLIC_TERMS = re.compile(r"营业成本|销售成本|融资成本|财务成本|成本费用|成本率|单位成本|总市值|流通市值|自由流通市值|市值管理|"
                          r"募集资金账户|资金账户|专用账户|股东持股|机构持仓|基金持仓|北向持仓|持仓机构|前十大|大股东持有|控股股东持有|"
                          r"持有人|持有至到期|机构持有|基金持有|股东持有|外资持有|北向持有|社保持有|险资持有")
SHARE_QTY = re.compile(r"(\d+(?:\.\d+)?)\s*(万|亿)?\s*(股|手)(?!东|票|价|息|权|本|市|份|指|性|民|评|吧)")
# 分红送转的公开表达（"每 10 股派 5 元""10 股送 3 股转 4 股"）：股数是方案的基数，不是持仓股数，查股数前先去掉
DIVIDEND_EXPR = re.compile(r"每\s*\d+(?:\.\d+)?\s*(?:股|手)|\d+(?:\.\d+)?\s*股\s*(?=派|送|转)"
                           r"|(?:送|转增|转)\s*\d+(?:\.\d+)?\s*股")
EN_SHARES = re.compile(r"\b\d+(?:\.\d+)?\s*shares?\b", re.IGNORECASE)
_SUFFIX_CODE = re.compile(r"(?<!\d)\d{6}\.(?:SH|SZ|BJ)(?![A-Za-z])", re.IGNORECASE)
_BARE6 = re.compile(r"(?<![\d.])(\d{6})(?![\d.])(?!\s*(?:元|万|亿|股|手|%|块|千|百|w|W|k|K))")
_DATE = re.compile(r"(?:19|20)\d{2}\s*[-年/.]\s*\d{1,2}(?:\s*[-月/.]\s*\d{1,2}\s*日?)?|(?:19|20)\d{2}\s*年|\d{1,2}\s*月\s*\d{1,2}\s*日"
                   r"|(?<!\d)(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])(?!\d)")
_NUM = re.compile(r"(\d+(?:\.\d+)?)\s*(万亿|亿|万|千|[kKwW](?![A-Za-z]))?")
_UNIT_AFTER = re.compile(r"\s*(?:%|元|块|股|手|倍|成|万|亿)")

# ---------------------------------------------------------------------------- 中文数字
_CN_D = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_U = {"十": 10, "百": 100, "千": 1000}
_CN_B = {"万": 10 ** 4, "亿": 10 ** 8}
_CN_RUN = re.compile(r"[零〇一二两三四五六七八九十百千万亿]+(?:点[零〇一二三四五六七八九]+)?")


def _cn_int(s: str) -> int:
    total, section, num = 0, 0, 0
    for ch in s:
        if ch in _CN_D:
            num = _CN_D[ch]
        elif ch in _CN_U:
            section += (num or 1) * _CN_U[ch]
            num = 0
        elif ch in _CN_B:
            section += num
            total = (total + section) * _CN_B[ch]
            section, num = 0, 0
    return total + section + num


def _cn_repl(m: re.Match) -> str:
    s = m.group(0)
    nxt = m.string[m.end():m.end() + 1]
    if set(s) <= set("万亿"):
        return s                                          # 单独的"万""亿"（万科、亿纬）不是数字
    if len(s) < 2 and nxt not in ("块", "元", "股", "手", "毛", "角"):
        return s                                          # 单个"一""三"（一只、三季报）不当数字
    whole, _, frac = s.partition("点")
    v = str(_cn_int(whole))
    if frac:
        v += "." + "".join(str(_CN_D[c]) for c in frac)
    return v


def normalize_numbers(text: str) -> str:
    """全角 → 半角（NFKC）、中文数字 → 阿拉伯数字、"56块7毛8" → 56.78元、去掉千分位。"""
    t = unicodedata.normalize("NFKC", text)
    t = _CN_RUN.sub(_cn_repl, t)
    t = re.sub(r"(\d+)\s*[块元]\s*(\d)\s*[毛角](?:\s*(\d)\s*分?)?",
               lambda m: f"{m.group(1)}.{m.group(2)}{m.group(3) or ''}元", t)
    t = re.sub(r"(?<=\d)[,，](?=\d{3}(?!\d))", "", t)
    return t


# ---------------------------------------------------------------------------- 账户名归一（NFKC、大小写、常用繁体字、去空白标点）
_T2S_PAIRS = ("隱隐 賬账 戶户 帳账 號号 碼码 資资 產产 錢钱 貨货 幣币 場场 價价 買买 賣卖 淨净 報报 億亿 萬万 與与 們们 個个 "
              "這这 邊边 長长 間间 題题 問问 東东 車车 開开 關关 門门 為为 來来 時时 會会 學学 實实 現现 發发 後后 過过 還还 "
              "進进 遠远 運运 動动 員员 機机 構构 權权 張张 陳陈 劉刘 楊杨 黃黄 趙赵 吳吴 鄭郑 謝谢 羅罗 許许 鄧邓 馮冯 "
              "蔣蒋 蕭萧 韓韩 龐庞 盧卢 顧顾 聶聂 華华 國国 銀银 貴贵 寶宝 豐丰 興兴 龍龙 鳳凤 樂乐 歲岁 養养 老老 婦妇 兒儿")
_T2S = str.maketrans({p[0]: p[1] for p in _T2S_PAIRS.split()})


def norm_name(s: str) -> str:
    t = unicodedata.normalize("NFKC", s).casefold().translate(_T2S)
    return re.sub(r"[\W_]+", "", t)


# ---------------------------------------------------------------------------- 主函数
def numbers_in(text: str, is_ticker: Callable[[str], bool] | None = None) -> list[tuple[float, bool, str | None]]:
    """问题里的数（已换算万 / 亿）：[(值, 是否数量型, 紧跟的单位字)]。股票代码（带后缀，或在代码表里的 6 位数）、日期、
    期间表达（"5 年""20 日""5 日均线""1200 天""12 个月"）都不算。"""
    t = normalize_numbers(text)
    t = _SUFFIX_CODE.sub(" ", t)
    if is_ticker is not None:
        t = _BARE6.sub(lambda m: " " if is_ticker(m.group(1)) else m.group(0), t)
    t = PERIOD.sub(" ", _DATE.sub(" ", t))
    mults = {"万亿": 1e12, "亿": 1e8, "万": 1e4, "千": 1e3, "k": 1e3, "K": 1e3, "w": 1e4, "W": 1e4}
    out = []
    for m in _NUM.finditer(t):
        raw, mult = m.group(1), m.group(2)
        v = float(raw) * mults.get(mult or "", 1.0)
        u = _UNIT_AFTER.match(t, m.end())
        quantity = mult is not None or "." in raw or abs(v) >= 10 or bool(u)
        out.append((v, quantity, u.group(0).strip() if u else None))
    return out


PERIOD = re.compile(r"(?<![\d.])\d+\s*(?:个)?(?:交易日|日|天|个月|月|年|季度|季|周)(?!元|股)")
RECON_UNITS = ("股", "手", "元", "块")


def _reconcile(nums: list[tuple[float, bool, str | None]], pv: list[float], personal: bool) -> bool:
    """只比较数量型的数；< 1000 的整数（"5""700"）要带 股 / 手 / 元 / 块，或问题里有持仓 / 交易用语，才参与比较
    （否则"前 5 大""700 家机构"会和库里的小数值撞上）。"""
    for x, q, u in nums:
        if not q:
            continue
        if x == int(x) and abs(x) < 1000 and not (u in RECON_UNITS or personal):
            continue
        if any(_same(x, v) for v in pv):
            return True
    return False


def _same(x: float, v: float) -> bool:
    if v == int(v) and abs(v) < 1000:
        return x == v
    return abs(x - v) <= 0.005 * abs(v)


def screen_question(text: str, account_names: Iterable[str] | None = None, *, is_ticker: Callable[[str], bool] | None = None,
                    private_values: Iterable[float] | None = None) -> list[str]:
    """返回拒绝原因（空列表 = 可以发送）。is_ticker(6 位代码) → 是否在代码表里；private_values：本机持仓库里的数值。"""
    why = []
    try:
        assert_public([{"role": "user", "content": text}])
    except PrivateContentError:
        why.append("问题里有私密标记（例如\"我的持仓\"\"账户规模\"）")
    nt = norm_name(text)
    if any(len(norm_name(n)) >= 2 and norm_name(n) in nt for n in account_names or []):
        why.append("问题里出现了本机持仓库的账户名")
    nums = numbers_in(text, is_ticker)
    pv = [float(v) for v in private_values or [] if v is not None and v == v and abs(float(v)) >= 1]
    clean = normalize_numbers(PUBLIC_TERMS.sub(" ", text))
    personal = bool(PERSONAL.search(clean))
    if pv and _reconcile(nums, pv, personal):
        why.append("问题里的数字与本机持仓库里的股数 / 价格 / 金额 / 本金相同")
    if personal and any(q for _, q, _ in nums):
        why.append("问题里同时有第一人称 / 持仓或交易用语和数字，可能是自己的股数、成本或金额")
    if any(m.group(2) is None for m in SHARE_QTY.finditer(DIVIDEND_EXPR.sub(" ", normalize_numbers(text)))) or EN_SHARES.search(text):
        why.append("问题里写了具体的股数（\"… 股 / 手 / shares\"），可能是自己的持仓")
    return list(dict.fromkeys(why))


def private_values_of(store) -> list[float]:
    """本机持仓库里所有账户的股数、成交价、成本金额、本金（只在本机比较，不外发、不记录）。
    费用不参与（最低佣金 5 元这类是行业常数，不是隐私，放进来只会误拦"前 5 大""增长 5%"）。"""
    if store is None:
        return []
    from quantmind.v2.assistant.guards import all_lots, txns_of, watch_of
    vals: list[float] = []
    lots = all_lots(store)                         # 按账户过滤确实生效（U5）
    for a in store.list_accounts():
        if a.get("capital"):
            vals.append(float(a["capital"]))
        per: dict[str, float] = {}
        for lot in lots.get(int(a["id"]), []):
            sh, px, fe = float(lot["shares"]), float(lot["price"] or 0), float(lot["fees"] or 0)
            vals += [sh, px, sh * px + fe]
            per[lot["ticker"]] = per.get(lot["ticker"], 0.0) + sh
        for x in txns_of(store, a["id"]):
            vals += [float(x.get("shares") or 0), float(x.get("price") or 0)]
        vals += list(per.values())
        for w in watch_of(store, a["id"]):
            vals += [float(w.get("sim_shares") or 0), float(w.get("sim_price") or 0)]
    return [v for v in vals if v]
