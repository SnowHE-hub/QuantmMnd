"""决策账本的隐私闸：文字脱敏 + 写盘前总检查.

用户定的规矩：账本里不存金额、资金规模、持仓股数。提取时只取白名单字段；这里再加两层：
scrub 把文字里的金额片段换掉；assert_clean 在写盘前递归检查键名和全部字符串，命中就抛错，整条不写。
"""
from __future__ import annotations

import hashlib
import re
import unicodedata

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
    rf"|{_NUM}(?:万股|亿股|千股|万手|万元|亿元|千元|百万|千万|个亿|万块|亿块|千块|万圆|亿圆|千圆|万|亿|萬股|億股|萬元|億元|萬塊|億塊|萬圓|億圓|萬|億|美元|港元|人民币|{_CUR}|元|块|圆|圓|塊)"
    rf"|{_NUM}股(?![东票份价本权息])"
    rf"|{_NUM}手(?![续册])"
    rf"|[{_CN}半]+[来多余几]?\s*个?\s*(?:万股|亿股|千股|百股|万手|万元|亿元|千元|百元|万块|亿块|万圆|亿圆|美元|港元|元|块|圆|圓|塊|万|亿)"
    rf"|{_NUM}[千百](?:万|元|块|圆|圓|塊|股|手)?(?!分)"
    rf"|[{_CN}]+[来多余几]?\s*股(?![东票份价本权息])"
    rf"|[{_CN}]+[来多余几]?\s*手(?![续册])",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------- 事后改动 21：加固（检查用归一化之后的文字）
_SYM = "€£₹₩₽₺₫₦₱₴₪₡₲₵₸₭₮₼₾฿¢"
_CODES = "EUR|JPY|GBP|AUD|CAD|CHF|SGD|NZD|KRW|INR|TWD|MOP|THB|RUB|SEK|NOK|DKK|MYR|IDR|PHP|VND|BRL|MXN|ZAR|TRY|AED|SAR"
_CNCUR = ("港币|港幣|港元|港圆|港圓|日元|日圆|日圓|欧元|歐元|英镑|英鎊|美金|美圆|美圓|澳元|澳币|澳幣|新元|新加坡元|韩元|韓元|卢比|盧比"
          "|台币|台幣|臺幣|新台币|新台幣|新臺幣|澳门币|澳門幣|澳门元|澳門元|卢布|盧布")
_ANUM = r"\d[\d,]*(?:\.\d+)?"
_WORDCUR = r"円|yen|dollars?|bucks|euros?|lakhs?|crores?|millions|billions|rupees?|grand"   # 事后改动 22.4、22.7；MM、Rs 区分大小写，另写
EXTRA_RE = re.compile(
    # 货币符号前后、中文货币词在前：把整个数都吃掉，遮完不留尾巴（事后改动 22.2，Judge B7 的 G1）；数字在前时 $ ¥ 也算（22.7）
    rf"[{_SYM}]\s*\d[\d,.]*|\d[\d,.]*\s*[{_SYM}$¥￥＄]"
    rf"|(?<![A-Za-z0-9])(?:{_CODES})\s*\d[\d,.]*(?![A-Za-z0-9])|(?<![A-Za-z0-9.])\d[\d,.]*\s*(?:{_CODES})(?![A-Za-z0-9])"
    rf"|(?:{_ANUM}|[{_CN}]+)\s*(?:{_CNCUR})|(?:{_CNCUR})\s*\d[\d,.]*"
    rf"|{_ANUM}\s*[萬億]|[{_CN}半]+\s*[萬億]"
    rf"|{_ANUM}\s*(?:thousand|million|billion|trillion|mn|bn|{_WORDCUR})(?![A-Za-z])"
    rf"|{_ANUM}\s*(?-i:MM)(?![A-Za-z])"
    r"|(?<![A-Za-z])(?-i:Rs)\.?\s*\d[\d,.]*"
    r"|\d+(?:\.\d+)?\s*[x×*]\s*10\s*(?:\^|\*\*)\s*(?:[4-9]|1\d)(?!\d)"
    r"|(?<![A-Za-z0-9_.])\d+(?:\.\d+)?[eE]\+?(?:[4-9]|1\d)(?![A-Za-z0-9_.])"
    r"|(?<![\d.])\d{1,3}(?:\.\d{3}){2,}(?![\d.])"
    r"|(?<![A-Za-z0-9_.'])\d{1,3}(?:['_]\d{3})+(?![\d_'])",
    re.IGNORECASE,
)
_BIG5 = re.compile(r"(?<![A-Za-z0-9_./])\d{5,}(?:\.\d+)?(?![A-Za-z0-9_])")
_CODE6 = re.compile(r"^(?:00[0-3]|30[012]|60[0135]|68[89]|43\d|8[378]\d|92\d"            # 沪深北 A 股代码的号段；85x、86x、89x 不是；302 见事后改动 25.1
                    r"|399|159|51[0-8]|56[0-3]|58[89]|200|900|93\d)\d{3}$")                  # 指数、ETF、B 股（25.3）；中证指数 93x（27.5）
_EXCHANGE = re.compile(r"\.(SH|SZ|BJ|CSI)(?![A-Za-z0-9])")                                     # 6 位数紧跟交易所后缀是代码（事后改动 25.2）
_EXCHANGE_FIRST = {"SH": ("5", "6", "90"), "SZ": ("0", "1", "2", "3"), "BJ": ("4", "8", "92"), "CSI": ("93",)}   # 开头要和交易所对得上（27.1、27.4）
# 标签和数字之间的间隔：空白、冒号、等号；29.7.7 加上 NFKC 变不成冒号、等号的形近字（只算间隔，不算编号里的冒号）
_GAP_CHARS = r"\s:=\u2236\ua789\u02d0\u02f8\u2982\u05c3\u205a\ua78a"
_LABEL_GAP = re.compile(rf"[{_GAP_CHARS}]*$")
_DATE8 = re.compile(r"^(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])$")
# 裸大数字后面跟计数或单位词：不是金额（事后改动 22.1）。元、块、万、亿、股、手、份、张不在这里
_UNIT_AFTER = re.compile(r"\s*(?:个交易日|交易日|基点|个月|小时|分钟|点|条|只|家|个|次|笔|项|篇|名|位|行|页|字|人|户|天|日|期|周|月|年|秒|倍"
                         r"|(?:bps|bp|pts|pt)(?![A-Za-z]))", re.IGNORECASE)
# 23.2：单位词后面要是边界；这几个“单位词接名词”也算边界（显然不是金额）
_UNIT_COMPOUND = ("条记录", "条公告", "条新闻", "只股票", "家公司", "笔成交", "笔交易", "次交易")
_MONEY_NEXT = re.compile(rf"\s*(?:[元块圆圓塊円万亿萬億股手份张張$¥￥＄{_SYM}]|{_CNCUR}|(?:{_CODES})(?![A-Za-z]))", re.IGNORECASE)
_MONEY_BEFORE = re.compile("市值|本金|资金|余额|净值|名义|账户|户头|持仓|仓位|成本|规模|总资产|净资产|金额|现金|保证金|市价|估值|盈亏|浮盈|浮亏|盈利|亏损"
                           "|年薪|月薪|工资|存款|贷款|负债|融资|投入|本钱")
_SENT_END = "。;!?\n"                                             # 句末（NFKC 之后；全角的；！？也是这些）。逗号不截断（事后改动 24.2）
_MARKET = re.compile("资金面|资金流|北向资金|南向资金|主力资金|融资融券|两融余额")          # 市场用语，不算资金词（事后改动 24.3）
# 英文资金词（事后改动 24.1、26.1）：不收 total、price、count；holding(s) 在号段热修复之后放回，另加缩写 mv、bal
ENG_MONEY = frozenset(["nav", "cash", "pnl", "cost", "costs", "balance", "equity", "capital", "value", "amount", "principal", "aum", "asset", "assets", "fund", "funds", "money", "notional", "salary", "deposit", "loan", "debt", "margin", "profit", "loss", "gain", "worth", "networth", "budget", "position", "holding", "holdings", "mv", "bal", "mktval", "marketvalue", "exposure"])
_ASCII_WORD = re.compile(r"[A-Za-z0-9_]+")
_WORD_PARTS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")
_TIME_UNITS = frozenset({"天", "日", "个交易日", "交易日", "周", "个月", "月", "年", "小时", "分钟", "秒", "期"})
_TIME_SUFFIX = ("以后", "以前", "以内", "之后", "之前", "之内", "后", "前", "内", "里")      # 事后改动 24.4


def eng_money(word: str) -> bool:
    """一个 ASCII 词含英文资金词：整个词小写在表里，或按下划线、数字、大小写切开后有一段在表里（事后改动 24.1）。"""
    return word.lower() in ENG_MONEY or any(x.lower() in ENG_MONEY for x in _WORD_PARTS.findall(word))


MONEY_SPAN = 20                                                  # 资金词要完整落在数字前面 20 个字以内（事后改动 26.2）
_CLAUSE_CUT = ",、:"                                             # 分句（NFKC 之后的逗号、顿号、冒号）
_INDEX_NAME = re.compile("指数|成指|综指|沪指|深指|创业板指|恒指|纳指|道指|标普|日经|沪深300|中证|上证50|上证180|深证100|科创50|北证50")

# ---------------------------------------------------------------------------- 事后改动 29：带后缀的代码前后是金额的写法时照常拦
# 持仓、仓位、position、holding(s) 后面本来就该接代码（“持仓 600519.SH 贵州茅台”、holding:300131.SZ:2026-11-13），不算金额标签（29.1）
_POSITION_CN = ("持仓", "仓位")
_POSITION_EN = frozenset({"position", "holding", "holdings"})
# 29.7.8：只在“带后缀的代码前面紧挨着”这一处多认的标签（不进资金词窗口，也不进 25.4）
_LABEL_MORE_CN = ("资产", "总额", "合计", "收益", "利润", "成交额")
_LABEL_MORE_EN = frozenset({"total", "net"})
_PNL_TAIL = re.compile(r"(?<![A-Za-z0-9_])p&l$", re.IGNORECASE)
_AMOUNT_LABEL_CN = tuple(w for w in _MONEY_BEFORE.pattern.split("|") if w not in _POSITION_CN) + _LABEL_MORE_CN
_AMOUNT_LABEL_EN = (ENG_MONEY - _POSITION_EN) | _LABEL_MORE_EN
# 29.7.7：比标签之前先把这些繁体字逐字换成简体（一对一，长度不变）
_TRAD = str.maketrans(
    "額資餘淨凈義賬帳帐戶頭倉規總產産現證價虧損貸負債錢計潤買賣値幣購減圓塊臺門調贖認紅傭貨營費補滿",
    "额资余净净义账账账户头仓规总产产现证价亏损贷负债钱计润买卖值币购减圆块台门调赎认红佣货营费补满",
)   # 29.10.1 补 買賣値幣購減；35.1 补 圓塊臺門；35.2 补 調贖認紅傭貨營費補滿
_CUR_SYMBOLS = tuple("$¥" + _SYM)
_CUR_WORDS = frozenset(("rmb|cny|usd|hkd|" + _CODES.lower()).split("|"))
# 29.7.2：冒号编号的例外只给 margin:<代码>:<YYYY-MM-DD>（真实数据里的证据编号 tushare:margin:002079.SZ:2026-10-26）
_ID_LABEL = "margin"
_ID_DATE = re.compile(r":(?:19|20)\d{2}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])(?![A-Za-z0-9_])")
# 29.2：代码后面的货币单位。中文单位后面要是边界（结尾、空白、标点或符号，或“左右、以上”这类），不然“000002.SZ 万科A”“元祖股份”会被误伤。
# 29.7.1：加百万元、千万元，从长到短匹配；35.1：补万块/亿块/千块/百块/万圆/亿圆/千圆/百圆与圓/塊
_CN_UNITS = sorted(("万元|亿元|千元|百万元|千万元|百万|千万|个亿|万块|亿块|千块|百块|万圆|亿圆|千圆|百圆|人民币|美元|" + _CNCUR + "|元|块|圆|圓|塊|円|万|亿|萬|億|千|百").split("|"), key=len, reverse=True)   # 29.8.3：千、百
_CODE_UNIT = re.compile(rf"\s*(?:(?P<sym>[$¥{_SYM}])|(?P<cn>{'|'.join(_CN_UNITS)})"
                        rf"|(?P<code>(?i:RMB|CNY|USD|HKD)|{_CODES})(?![A-Za-z0-9_]))")
_UNIT_TAIL = ("左右", "上下", "以上", "以下", "以内", "整", "多", "钱")
# 29.9.1：中文货币单位后面紧跟这些金额用语也算边界（600519.SH 元的仓位、元买入、美元等值、港币计价、人民币现金）；股手份张、英文单位不加
# 29.10.2：扩大为第 3 条全部中文资金词、29.7.8 的 6 个词、几个动词，加原来的 9 个；35.2：补 29 个双字/多字交易、仓位与申赎词
_UNIT_TAIL_AMOUNT_29_9 = ("的", "买", "卖", "等值", "计价", "现金", "仓位", "资金", "市值")
_UNIT_TAIL_VERBS = ("购入", "建仓", "加仓", "减仓", "价值", "面值", "总市值", "之", "计")
_UNIT_TAIL_MORE_35_2 = (
    "头寸", "敞口", "补仓", "调仓", "申购", "赎回", "认购", "定投", "持股", "底仓", "重仓", "满仓",
    "分红", "佣金", "出资", "入金", "货值", "总值", "投资", "营收", "净利", "损失", "费用", "总计",
    "累计", "持有", "本息", "市场价值", "流水", "仓",
)
_UNIT_TAIL_AMOUNT = tuple(sorted(
    set(_UNIT_TAIL_AMOUNT_29_9 + tuple(_MONEY_BEFORE.pattern.split("|")) + _LABEL_MORE_CN + _UNIT_TAIL_VERBS + _UNIT_TAIL_MORE_35_2),
    key=lambda w: (-len(w), w),
))
_UNIT_WINDOW = 16                                                  # 29.10.1：间隔之后取这么多个字繁转简，再认单位和边界
_BARE_SHARE = re.compile(r"[份张張]")                               # 29.10.4：裸数只隔空白时，第 5、13 条管不到的数量单位
# 29.7.3：代码后面的数量单位（股、手、份、张），同样要落在边界上：“600519.SH 股价上涨”“手续费”“张江高科”不算
_SHARE_UNIT = re.compile(r"\s*(?:万股|亿股|千股|百股|万手|萬股|億股|股|手|份|张|張)")
_SHARE_TAIL = ("左右", "上下", "以上", "以下", "以内", "整")
# 29.8.3：英文量级和货币词、第 4 条货币代码的小写和混写（不分大小写）；后面要是边界，“K线”“w底”“EURX”“EUR_1”不算
_WORD_UNIT = re.compile(rf"(?i:millions?|billions?|thousand|dollars?|bucks|yuan|yen|mil|kw|w|k|{_CODES})(?![A-Za-z0-9_])")
# 29.8.2：数字（或后缀）和单位之间除了空白，最多隔 2 个分隔符：连字符、开括号、开引号、逗号句号冒号这类标点，和 = ~ |。
# 闭括号、闭引号不算：“贵州茅台（600519.SH）”后面接什么都不看
_GAP_PUNCT = frozenset({"Pd", "Ps", "Pi", "Po"})
_GAP_PUNCT_MAX = 2
# 29.7.6：后缀的任何写法（配错交易所、小写、别的字母、以 0 开头的数）；29.7.1：脱敏时量级字开头的金额片段前面那个数一起遮
_ANY_SUFFIX = re.compile(r"\.[A-Za-z]{1,6}(?![A-Za-z0-9])")
_MAGNITUDE = "十百千万亿萬億拾佰仟"
_GAP = re.compile(rf"[{_GAP_CHARS}]*")
# 29.9.2：后缀紧贴着数字（600519.SH1 元）：“点 + 字母”后面没有间隔就是数字
_GLUED_SUFFIX = re.compile(r"\.[A-Za-z]{1,6}(?=\d)")


def _eng_amount_label(word: str) -> bool:
    """ASCII 词是金额标签：货币代码，或含英文资金词（切法同 eng_money），position、holding(s) 除外；29.7.8 加 total、net。"""
    return (word.lower() in _CUR_WORDS or word.lower() in _AMOUNT_LABEL_EN
            or any(x.lower() in _AMOUNT_LABEL_EN for x in _WORD_PARTS.findall(word)))


def _amount_label_before_code(t: str, s: int, e: int) -> bool:
    """带后缀的代码 t[s:e] 前面只隔空白、冒号、等号就是金额标签（事后改动 29.1；标签表 29.7.8，繁体 29.7.7）。

    只有一种编号不算（29.7.2）：标签正好是小写的 margin、和代码之间正好一个冒号、代码后面紧跟冒号和 YYYY-MM-DD 日期，
    即 `tushare:margin:002079.SZ:2026-10-26`、`margin:002079.SZ:2026-10-26`。市场用语（主力资金、两融余额）不再例外（29.7.5）。
    """
    head = t[:s].translate(_TRAD)
    head = head[:_LABEL_GAP.search(head).start()]
    if head.endswith(_CUR_SYMBOLS) or head.endswith(_AMOUNT_LABEL_CN) or _PNL_TAIL.search(head):
        return True
    w = re.search(r"[A-Za-z0-9_]+$", head)
    if not w or not _eng_amount_label(w.group(0)):
        return False
    return not (w.group(0) == _ID_LABEL and t[len(head):s] == ":" and _ID_DATE.match(t, e))


def _unit_boundary(t: str, i: int, tails: tuple, alnum: bool = False) -> bool:
    """单位到 i 为止，后面是边界：结尾、空白、标点或符号（Unicode 类别 P、S，29.7.4），或 tails 里的词；alnum 时 ASCII 字母数字也算（29.8.3）。"""
    c = t[i:i + 1]
    return (not c or c.isspace() or unicodedata.category(c)[0] in "PS" or t.startswith(tails, i)
            or (alnum and c.isascii() and c.isalnum()))


def _unit_gap_end(t: str, e: int) -> int:
    """从 e 起跳过数字和单位之间的间隔（29.8.2）：空白不限，分隔符最多 _GAP_PUNCT_MAX 个。返回间隔结束的位置。"""
    i = e
    n = 0
    while i < len(t):
        c = t[i]
        if c.isspace():
            i += 1
        elif n < _GAP_PUNCT_MAX and (unicodedata.category(c) in _GAP_PUNCT or c in "=~|"):
            i += 1
            n += 1
        else:
            break
    return i


def _currency_unit_after_code(t: str, e: int, need_separator: bool = False) -> bool:
    """数字（带后缀的代码、后缀的变体、裸大数字）后面是单位，中间只隔空白和最多 2 个分隔符（29.8.2）：
    货币单位（元、万元、块、CNY、RMB 这类，事后改动 29.2；千、百，29.8.3），数量单位（股、手、份、张，29.7.3），
    英文量级和货币词、小写的货币代码（29.8.3）。"""
    p = _unit_gap_end(t, e)
    w = t[p:p + _UNIT_WINDOW].translate(_TRAD)                    # 单位和用语这一侧也繁转简，一对一，位置不变（29.10.1）
    if need_separator and not t[e:p].strip():                    # 裸数只隔空白接单位：股、手、元、万这些由第 5、13 条整段处理（29.8.4），
        m = _BARE_SHARE.match(w)                                 # 份、张那两条管不到，这里补上（29.10.4）
        return bool(m) and _unit_boundary(w, m.end(), _SHARE_TAIL)
    m = _CODE_UNIT.match(w)
    if m and (m.group("cn") is None or _unit_boundary(w, m.end(), _UNIT_TAIL + _UNIT_TAIL_AMOUNT, alnum=True)):
        return True
    m = _SHARE_UNIT.match(w)
    if m and _unit_boundary(w, m.end(), _SHARE_TAIL):
        return True
    m = _WORD_UNIT.match(w)
    return bool(m) and _unit_boundary(w, m.end(), ())


def _suffixed_code_end(t: str, m: re.Match) -> int | None:
    """m 是 _BIG5 的一次匹配。6 位整数紧跟交易所后缀、开头相符（27.1、27.4）、并且在号段表里（29.3）：返回后缀结束的位置，否则 None。"""
    d = m.group(0)
    x = _EXCHANGE.match(t, m.end()) if len(d) == 6 and d.isdigit() else None
    return x.end() if x and d.startswith(_EXCHANGE_FIRST[x.group(1)]) and _CODE6.match(d) else None


def _any_suffix_end(t: str, m: re.Match) -> int | None:
    """m 是 _BIG5 的一次匹配。6 位 ASCII 整数后面是“点 + 1 到 6 个 ASCII 字母”：返回后缀结束的位置，否则 None（29.7.6）。"""
    d = m.group(0)
    x = _ANY_SUFFIX.match(t, m.end()) if len(d) == 6 and d.isascii() and d.isdigit() else None
    return x.end() if x else None


_LISTED_EXCHANGES = ("SH", "SZ", "BJ")                              # 29.7.10：CSI 是指数，不是股票


def is_listed_code(digits: str, exchange: str) -> bool:
    """公开接口，供导出（mobile_export）调用：digits 是 6 位 ASCII 数字，开头和交易所对得上（27.1、27.4），并且在号段表里（25.1、25.3）。

    exchange 是不带点的大写后缀，只认 SH、SZ、BJ；CSI（932000.CSI 是指数）返回假（29.7.10）。用的是总检查里“带后缀的代码”那一套表
    （_EXCHANGE_FIRST、_CODE6），所以这里返回真的代码，写成 `<digits>.<exchange>` 放在 ticker 字段里一定过闸。反过来不成立：
    返回假的里面，开头相符但不在号段表里的（853492.BJ）总检查会拦；开头不符但在号段表里的（600826.SZ）、以 0 开头的上证指数
    （000001.SH）、中证指数（932000.CSI）总检查照旧放过。
    """
    return (isinstance(digits, str) and isinstance(exchange, str) and len(digits) == 6 and digits.isascii() and digits.isdigit()
            and exchange in _LISTED_EXCHANGES and digits.startswith(_EXCHANGE_FIRST[exchange]) and bool(_CODE6.match(digits)))


def _suffix_verdict(t: str, m: re.Match) -> tuple[bool, int | None]:
    """m 是 _BIG5 的一次匹配。返回（是不是带后缀、在号段表里的代码，要当金额遮到哪里）。

    是代码：前面紧挨金额标签（29.1）或后面紧跟单位（29.2、29.7.3）时遮到后缀结束，否则 None（放过）。
    不是代码、但 6 位数后面有“点 + 字母”的后缀（29.7.6）：后面紧跟单位时遮到后缀结束，否则 None（照其余各条继续判断）。
    """
    s = m.start()
    e = _suffixed_code_end(t, m)
    if e is not None:
        return True, (e if _amount_label_before_code(t, s, e) or _currency_unit_after_code(t, e) else None)
    v = _any_suffix_end(t, m)
    return False, (v if v is not None and _currency_unit_after_code(t, v) else None)


def suffixed_amounts(t: str) -> list[tuple[int, int]]:
    """带后缀的 6 位数里前后是金额写法的（事后改动 29.1、29.2、29.7.3、29.7.6），位置连后缀一起算。"""
    return [(m.start(), end) for m in _BIG5.finditer(t) for end in [_suffix_verdict(t, m)[1]] if end is not None]


def _bare_unit_amounts(t: str) -> list[tuple[int, int]]:
    """只给脱敏用（29.8.4）：不带后缀的大数字后面隔着标点接单位（600519（元）、300750：万元）。要在单位被遮掉之前先找出来。"""
    return [(m.start(), m.end()) for m in _BIG5.finditer(t)
            if _suffix_verdict(t, m) == (False, None) and _currency_unit_after_code(t, m.end(), True)]


def _codes_before_magnitude(t: str) -> list[tuple[int, int]]:
    """只给脱敏用（29.7.1）：带后缀的 6 位数后面只隔空白、冒号、等号，紧接着是量级字开头、被金额规则从这里整段命中的片段
    （600519.SH 百万元、万元人民币、十万、万股）。这个数就是被乘的数，要和后面那一段一起遮。位置连后缀一起算。"""
    out = []
    for m in _BIG5.finditer(t):
        v = _any_suffix_end(t, m)
        if v is None:
            continue
        p = _GAP.match(t, v).end()
        if p < len(t) and t[p] in _MAGNITUDE and (AMOUNT_RE.match(t, p) or EXTRA_RE.match(t, p)):
            out.append((m.start(), v))
    for m in _NODOT.finditer(t):                                 # 不带点的 600519SH 万元人民币（29.10.7 第 1 条）
        p = _GAP.match(t, m.end()).end()
        if p < len(t) and t[p] in _MAGNITUDE and (AMOUNT_RE.match(t, p) or EXTRA_RE.match(t, p)):
            out.append((m.start(), m.end()))
    for m in _PREFIX.finditer(t):                                # 前缀代码 SH600519 万元人民币 / SH600519：万元（35.4）
        p = _GAP.match(t, m.end()).end()
        if p < len(t) and t[p] in _MAGNITUDE and (AMOUNT_RE.match(t, p) or EXTRA_RE.match(t, p)):
            out.append((m.start(), m.end()))
    return out


def _amount_starts_here(t: str, p: int) -> bool:
    """从 p 起是金额：只拿 p 起的那一段单独匹配，不受前面紧贴的后缀字母影响（29.10.7 第 2 条：600519.SH1 EUR）。"""
    seg = t[p:p + 64]
    return bool(AMOUNT_RE.match(seg) or EXTRA_RE.match(seg))


def _codes_glued_to_amount(t: str) -> list[tuple[int, int]]:
    """6 位数 + “点 + 字母”（或不带点的 SH、SZ、BJ）后面紧贴着数字，从这个数字起是金额（600519.SH1 元、600519.SH5万元、600519SH1元）：
    这个数连字母一起遮（29.9.2、29.10.3）。29.10.7 起也进总检查（big_numbers）。"""
    out = []
    for m in _BIG5.finditer(t):
        d = m.group(0)
        x = _GLUED_SUFFIX.match(t, m.end()) if len(d) == 6 and d.isascii() and d.isdigit() else None
        if x and _amount_starts_here(t, x.end()):
            out.append((m.start(), x.end()))
    for m in _NODOT_GLUED.finditer(t):                          # 不带点的 600519SH1元（29.10.3 第 2 条）
        if _amount_starts_here(t, m.end()):
            out.append((m.start(), m.end()))
    return sorted(out)


# 29.10.3 第 2 条：不带点的 600519SH（交易所字母不是十六进制字母，不会撞上哈希）
_NODOT = re.compile(r"(?<![A-Za-z0-9_./])\d{6}(?i:sh|sz|bj)(?![A-Za-z0-9_])")
_NODOT_GLUED = re.compile(r"(?<![A-Za-z0-9_./])\d{6}(?i:sh|sz|bj)(?=\d)")
# 35.4：前缀写法 SH600519、sh.600519（东方财富、baostock 常见写法；交易所字母不是十六进制字母）
_PREFIX = re.compile(r"(?<![A-Za-z0-9_./])(?i:sh|sz|bj)\.?\d{6}(?![A-Za-z0-9_])")


def _nodot_amounts(t: str) -> list[tuple[int, int]]:
    """不带点的 600519SH：前面紧挨金额标签（29.1）或后面紧跟单位（29.2、29.8.2）时照常算金额，位置连字母一起算（29.10.3）。"""
    return [(m.start(), m.end()) for m in _NODOT.finditer(t)
            if _amount_label_before_code(t, m.start(), m.end()) or _currency_unit_after_code(t, m.end())]


def _prefix_amounts(t: str) -> list[tuple[int, int]]:
    """前缀代码 SH600519、sh.600519：前面紧挨金额标签或后面紧跟单位时照常算金额，位置连前缀一起算（35.4）。"""
    return [(m.start(), m.end()) for m in _PREFIX.finditer(t)
            if _amount_label_before_code(t, m.start(), m.end()) or _currency_unit_after_code(t, m.end())]


def _norm_glued_with_map(text: str) -> tuple[str, list[int]]:
    """事后改动 35.3b：NFKD 分解并剥离不可见字符与组合变音记号，同时返回每个输出字符在原文中的索引。"""
    chars: list[str] = []
    pos: list[int] = []
    for i, ch in enumerate(text):
        for c in unicodedata.normalize("NFKD", ch):
            if not _invisible(c):
                chars.append(c)
                pos.append(i)
    return "".join(chars), pos


def _norm_glued(text: str) -> str:
    """事后改动 35.3/35.3b：NFKD 分解并剥离不可见字符与组合变音记号，将 Ś/Š/Ś 等还原为 ASCII。"""
    t = unicodedata.normalize("NFKD", text)
    return "".join(c for c in t if not _invisible(c))


def _money_in_sentence(t: str, start: int, clause_only: bool = False) -> bool:
    """数字前面有资金词（事后改动 23.2 第 3 条、24.2、24.3、26.2）：同一句里、数字前面 MONEY_SPAN 个字以内，逗号不截断；
    clause_only 时只看同一分句（逗号、顿号、冒号截断）。市场用语先在整句上去掉（换成等长的空白），再截窗口；窗口起点落在 ASCII 词中间时跳过这半个词。"""
    cut = max(t.rfind(c, 0, start) for c in _SENT_END) + 1
    if clause_only:
        cut = max(cut, max(t.rfind(c, 0, start) for c in _CLAUSE_CUT) + 1)
    sent = _MARKET.sub(lambda x: " " * len(x.group(0)), t[cut:start])
    w0 = max(0, len(sent) - MONEY_SPAN)
    while 0 < w0 < len(sent) and _ASCII_WORD.match(sent[w0 - 1]) and _ASCII_WORD.match(sent[w0]):
        w0 += 1
    window = sent[w0:]
    return bool(_MONEY_BEFORE.search(window)) or any(eng_money(w) for w in _ASCII_WORD.findall(window))


def _unit_exempt(t: str, start: int, end: int) -> bool:
    """事后改动 22.1、23.2、24：数字后面的计数或单位词，三条都满足才不算金额。"""
    m = _UNIT_AFTER.match(t, end)
    if not m:
        return False
    after = m.end()
    unit = m.group(0).lstrip()
    if unit in _TIME_UNITS:                                      # 时长单位接“后、前、内”：后缀之后再看边界和金额单位（事后改动 24.4）
        after += next((len(x) for x in _TIME_SUFFIX if t.startswith(x, after)), 0)
    nxt = t[after] if after < len(t) else ""
    if not t.startswith(_UNIT_COMPOUND, m.end() - len(unit)):   # 复合词本身就是后面那个词，不看第 2 条（23.7 第 1 条）
        boundary = nxt == "" or nxt.isspace() or unicodedata.category(nxt).startswith("P") or after > m.end()
        if not boundary or _MONEY_NEXT.match(t, after):
            return False
    compound = t.startswith(_UNIT_COMPOUND, m.end() - len(unit))
    clause = t[max(t.rfind(c, 0, start) for c in _SENT_END + _CLAUSE_CUT) + 1:start]
    index_points = unit == "点" and bool(_INDEX_NAME.search(clause))
    return not _money_in_sentence(t, start, clause_only=compound or index_points)     # “只股票”这类复合词、“指数名……点”只看同一分句（26.2）


# 圈号、括号、带点的数字是列表编号：检查前各换成一个空格，不让 NFKC 把它们连成一个数（事后改动 22.1 第 4 条）
_ENCLOSED = re.compile(r"[\u2460-\u24ff\u2776-\u2793\u3251-\u325f\u32b1-\u32bf\U0001F100-\U0001F10C]")
_STRIP = frozenset({"Cf", "Mn", "Me"})                                  # 格式字符、组合记号、包围记号（事后改动 21、22.3）
_FILLERS = frozenset(map(chr, (0x115F, 0x1160, 0x3164, 0xFFA0, 0x2800)))                    # 韩文、盲文的填充字符（事后改动 22.3）


def _invisible(c: str) -> bool:
    return c in _FILLERS or unicodedata.category(c) in _STRIP


_KEYCAP = re.compile(r"[0-9#*]\ufe0f?\u20e3|[0-9]\u20dd")       # 键帽数字、数字加 U+20DD（事后改动 23.4）


def _enclosed_value(c: str) -> str:
    v = unicodedata.numeric(c, None)
    return str(int(v)) if v is not None and v == int(v) else unicodedata.normalize("NFKC", c)


def normalize(text: str, *, user: bool = False) -> str:
    """检查用的文字。只用来检查，不改存下来的文字（事后改动 21、22、23）。

    页面一层（user=False）：圈号数字、键帽先换成空格（它们是列表编号），NFKC，再去掉 Cf、Mn、Me 和填充字符。
    用户文字一层（user=True）：圈号数字、键帽不换，NFKC 把它们变成数字（事后改动 23.3、23.4）。
    """
    if user:                                                    # 有数值的圈号按数值换成数字（23.7 第 2 条）；键帽 NFKC 后自己就是数字
        text = _ENCLOSED.sub(lambda m: _enclosed_value(m.group(0)), text)
    else:
        text = _KEYCAP.sub(" ", _ENCLOSED.sub(" ", text))
    t = unicodedata.normalize("NFKC", text)
    return "".join(c for c in t if not _invisible(c))


def _money_label_before(t: str, s: int) -> bool:
    """数字前面只隔空白、冒号、等号就是资金词（中文表或英文表）：这时号段形状的 6 位数不当代码（事后改动 25.4）。"""
    head = t[:s].translate(_TRAD)                                # 繁体标签（29.7.7）
    head = head[:_LABEL_GAP.search(head).start()]
    if head.endswith(tuple(_MONEY_BEFORE.pattern.split("|"))):
        return True
    w = re.search(r"[A-Za-z0-9_]+$", head)
    return bool(w) and eng_money(w.group(0))


def big_numbers(t: str) -> list[tuple[int, int]]:
    """裸大数字的位置（事后改动 21 第 2 条最后一项）。代码、日期、时刻、编号、百分比、小数部分不算。"""
    out = []
    for m in _BIG5.finditer(t):
        d = m.group(0).split(".")[0]
        s = m.start()
        code, end = _suffix_verdict(t, m)
        if end is not None:                                      # 金额 600519.SH、600519.SH 元：前后是金额的写法，照常算（29.1、29.2）；
            out.append((s, end))                                 # 600519.sz 元、000001.SH 元：后缀的变体后面跟单位也算（29.7.6）
            continue
        if code:                                                 # 302132.SZ、399006.SZ：带交易所后缀、在号段表里的 6 位数是代码（事后改动 25.2、29.3）
            continue
        if _currency_unit_after_code(t, m.end(), True):          # 600519(元)、600519 - 元：隔着标点接单位的裸数照常算（29.8.4）
            out.append((s, m.end()))
            continue
        if len(d) == 6 and _CODE6.match(d) and _money_label_before(t, s):
            out.append((s, m.end()))                             # 市值 302132、余额：600000：资金词紧挨着的号段数照常算（事后改动 25.4）
            continue
        if d[0] == "0" or _DATE8.match(d) or (len(d) == 14 and _DATE8.match(d[:8])) or (len(d) == 6 and _CODE6.match(d)):
            continue
        if re.match(r"\s*[%％]", t[m.end():m.end() + 3]) or _unit_exempt(t, s, m.end()):
            continue                                             # 百分比；点位、条数、天数这类计数和单位（事后改动 22.1、23.2）
        if s >= 2 and t[s - 1] in "-:" and t[s - 2].isascii() and t[s - 2].isalnum():
            w = re.search(r"[A-Za-z0-9_]+$", t[:s - 1])
            if not eng_money(w.group(0)):                        # 冒号或连字符前是英文资金词（NAV:853492、cash-853492）照常算（事后改动 24.1、24.7）
                continue                                         # 编号里的一段：2026-11-06、pillars-v4-12345、localhost:12345（冒号见 23.7 第 3 条）
        out.append((s, m.end()))
    extra = _nodot_amounts(t) + _prefix_amounts(t)               # 不带点的 600519SH（29.10.3）与前缀 SH600519/sh.600519（35.4）
    starts = {s for s, _ in out} | {s for s, _ in extra}
    extra += [x for x in _codes_glued_to_amount(t) if x[0] not in starts]   # 后缀紧贴金额也进总检查（29.10.7 第 2 条）
    ng, pos = _norm_glued_with_map(t)
    if ng != t:
        starts = {s for s, _ in out} | {s for s, _ in extra}
        for fn in (suffixed_amounts, _codes_glued_to_amount, _nodot_amounts, _prefix_amounts):
            for s, e in fn(ng):
                if s < e and e - 1 < len(pos):
                    ms, me = pos[s], pos[e - 1] + 1
                    if ms not in starts:
                        starts.add(ms)
                        extra.append((ms, me))
    return sorted(out + extra) if extra else out


def amount_hit(text: str) -> bool:
    """总检查：原有规则，加上加固的规则，都在归一化之后的文字上查（big_numbers 内部已覆盖 NFKD 去变音，35.3b）。"""
    n = normalize(text)
    return bool(AMOUNT_RE.search(n) or EXTRA_RE.search(n) or big_numbers(n))


# 用户自由文本（--note、--falsify）更严：是账本里唯一由人手写的入口，宁可拒绝
_MONEY_WORD = "(?:持有|持仓|本金|资金|市值|成本|账户|规模|买了|卖了|买入|卖出|加仓|减仓|亏|赚|盈利|浮盈|浮亏)"
_NOT_MONEY = r"(?!\s*(?:个?交易日|日|天|周|个月|月|年|季度|季|次|成|半|段|点|%|％))"     # 时长、比例、分批，不是金额
_USER_WORD_RE = re.compile(rf"[万亿萬億]|thousand|million|billion|trillion|hundred|(?<![A-Za-z])(?:mn|bn)(?![A-Za-z])|\d\s*e\s*\d"
                           rf"|[{_CN}]+[来多余几]?\s*[千百股手元块圆圓塊]|[{_SYM}]|(?<![A-Za-z])(?:{_CODES})(?![A-Za-z])|{_CNCUR}"
                           rf"|円|(?<![A-Za-z])(?:{_WORDCUR})(?![A-Za-z])|(?<![A-Za-z])(?-i:MM|Rs)(?![A-Za-z])|半\s*[萬億]", re.IGNORECASE)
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
    t = _DATE_RE.sub(" ", normalize(text, user=True))                       # 归一化之后再查：全角、不可见字符、组合记号绕不过去（事后改动 21）
    if (AMOUNT_RE.search(t) or EXTRA_RE.search(t) or _USER_WORD_RE.search(t) or _BIG_RE.search(t) or _NEAR_RE.search(t)
            or _NEAR_CN_RE.search(t)):
        raise PrivacyError("用户文字里有金额、股数或资金规模样式的内容")


def _drop_invisible_next_to_digits(text: str) -> str:
    """事后改动 23.5：只删挨着数字的不可见字符（越过别的不可见字符之后，左边或右边第一个可见字符是数字）。别处的组合记号原样留着。"""
    vis = [i for i, c in enumerate(text) if not _invisible(c)]
    keep = []
    j = 0
    for i, c in enumerate(text):
        if not _invisible(c):
            keep.append(c)
            continue
        while j < len(vis) and vis[j] < i:
            j += 1
        left = text[vis[j - 1]] if j > 0 else ""
        right = text[vis[j]] if j < len(vis) else ""
        if not (unicodedata.category(left).startswith("N") if left else False) and not (unicodedata.category(right).startswith("N") if right else False):
            keep.append(c)
    return "".join(keep)


def scrub(text):
    """把文字里的金额、资金档、股数片段换成 MASK。非字符串原样返回。

    事后改动 22.2：归一化之后没有命中就原样返回，一个字节都不动；有命中时先去掉这一段里的不可见字符（Cf、Mn、Me、填充字符）再遮，
    遮的时候把整个数吃掉；遮完之后归一化的文字仍然命中，整段换成 MASK。29.7.1：带后缀的数后面是量级字开头的金额片段时一起遮。
    """
    if not isinstance(text, str) or not amount_hit(text):
        return text
    t = _drop_invisible_next_to_digits(text)
    before_magnitude = _codes_before_magnitude(t)                # 600519.SH 百万元、万元人民币：数字和后面的量级一起遮（29.7.1）
    glued = _codes_glued_to_amount(t)
    nodot = _nodot_amounts(t)
    prefix = _prefix_amounts(t)
    for s, e in sorted(set(suffixed_amounts(t)) | set(before_magnitude) | set(_bare_unit_amounts(t)) | set(glued) | set(nodot) | set(prefix),
                       reverse=True):                            # 先遮带后缀的金额（29）：不然只遮掉“万元”，数字留下；后缀紧贴金额（29.9.2）；不带点（29.10.3）；前缀（35.4）
        t = t[:s] + MASK + t[e:]
    t = EXTRA_RE.sub(MASK, AMOUNT_RE.sub(MASK, t))
    for s, e in reversed(big_numbers(t)):
        t = t[:s] + MASK + t[e:]
    n = normalize(text)
    ng = _norm_glued(text)
    nt = _norm_glued(t)
    # 35.3/35.3b：淘汰个数比较；统一核对全部代码-金额匹配（含后缀、量级前、紧贴、无点、前缀）在 n 与 ng 中命中的 6 位代码是否残留于输出
    protected_codes: set[str] = set()
    for src in (n, ng):
        for fn in (suffixed_amounts, _codes_before_magnitude, _codes_glued_to_amount, _nodot_amounts, _prefix_amounts):
            for s, e in fn(src):
                m6 = re.search(r"(?<!\d)\d{6}(?!\d)", src[s:e])
                if m6:
                    protected_codes.add(m6.group(0))
    if any(code in nt for code in protected_codes):
        return MASK
    return MASK if amount_hit(t) else t


def scrub_tree(x, path: str = "$"):
    """递归脱敏全部字符串值（键名不动：键名由 assert_clean 把关）。标识符位置上形状对的值原样保留（事后改动 23.1）。"""
    if isinstance(x, dict):
        return {k: v if is_identifier(f"{path}.{k}", v) else scrub_tree(v, f"{path}.{k}") for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [scrub_tree(v, f"{path}[{i}]") for i, v in enumerate(x)]
    return scrub(x)


def text_sha256(text: str | None) -> str | None:
    return None if text is None else hashlib.sha256(text.encode("utf-8")).hexdigest()


_SHAPES = {"h64": re.compile(r"^(?=.*[a-f])[0-9a-f]{64}$"), "ver": re.compile(r"^[0-9a-f]{7,12}$"), "ref": re.compile(r"^[0-9a-f]{16}$"),
           "h32": re.compile(r"^[0-9a-f]{32}$"), "h10": re.compile(r"^[0-9a-f]{10}$")}
# 事后改动 23.1：只有这些位置（从根算起，下标当作 [*]，根是列表时 $[*] 当作 $）上形状对的值才是标识符
ID_POSITIONS = {
    "hash": "h64", "prev_hash": "h64", "digest": "h64", "old_sha256": "h64", "new_sha256": "h64", "source.sha256": "h64",
    "items[*].rationale_sha256": "h64", "code_version": "ver", "ref": "ref", "view_ref.ref": "ref", "batch.id": "h32", "batch_id": "h32",
    "data.view_ref.ref": "ref", "data.cards[*].view_ref.ref": "ref", "data.on_lists[*].view_ref.ref": "ref", "data.freeze_hash": "h64",
    "data.head": "h64", "data.days[*].items[*].hash": "h10",
}


def _position(path: str) -> str:
    return re.sub(r"^\$(?:\[\*\])?\.?", "", re.sub(r"\[\d+\]", "[*]", path))


def is_identifier(path: str, value) -> bool:
    shape = ID_POSITIONS.get(_position(path))
    return bool(shape) and isinstance(value, str) and bool(_SHAPES[shape].match(value))


def find_violation(x, path: str = "$") -> str | None:
    """第一处违规的路径；没有违规返回 None。

    事后改动 22.8、23.1：已知位置上形状对的标识符（git 短哈希、哈希、哈希前缀、幂等编号）不做金额检查。
    全是数字的短哈希（例如 3127911）否则会被当成裸大数字，整条冻结事件被拒。
    """
    if isinstance(x, dict):
        for k, v in x.items():
            if str(k).lower() in FORBIDDEN_KEYS:
                return f"{path}.{k}（禁用键名）"
            if amount_hit(str(k)):
                return f"{path}.<键名>（金额样式）"
            if is_identifier(f"{path}.{k}", v):
                continue
            hit = find_violation(v, f"{path}.{k}")
            if hit:
                return hit
    elif isinstance(x, (list, tuple)):
        for i, v in enumerate(x):
            hit = find_violation(v, f"{path}[{i}]")
            if hit:
                return hit
    elif isinstance(x, str) and amount_hit(x):
        return f"{path}（金额样式）"
    return None


def assert_clean(x) -> None:
    hit = find_violation(x)
    if hit:
        raise PrivacyError(f"记录含不允许进账本的内容：{hit}")
