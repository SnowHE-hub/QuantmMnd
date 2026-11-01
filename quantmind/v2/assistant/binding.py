"""quantmind.v2.assistant.binding — F7 数字声明的五字段绑定校验（U1；预登记 docs/v2/prereg/U1_binding.md）.

现有 F7 只核对"数值与所引字段一致"。这里再核对：正文把这个数说成了**哪家公司（主体）、哪个科目、哪一期、什么单位、什么口径**，
是否与证据记录的元数据一致（NumTrace，arXiv 2610.34887：数字对、科目错是主要失败类型）。

做法（全部由代码完成，不调用模型）：
1. 槽位：声明里每个要绑定的数——reported_fact 的每条证据所引字段的记录值（多值声明逐条），computed 的声明值；
   在正文里找到写出这个数的位置（按数字与万 / 亿 / % 换算对齐，不看单位，单位单独查）。
2. 证据元数据：主体 = 记录 / 证据编号里的股票代码；科目 = 所引字段（映射到科目族）；期间 = 记录的 end_date（以及公告日、交易日等日期）；
   单位 = 记录的 `_units`（个别字段按已知口径更正，例如流动比率不是 %）；口径 = 字段自带的属性（归母 / 合并含少数、扣非、累计 / 时点、同比）。
   computed 沿 inputs 追到叶子声明：比值、增速**分别绑定分子与分母**（公式语法树里除号左边 / 右边），增速要求分子分母是同一科目，
   "同比 / 环比"要求分母的期间是上年同期 / 上一季度；比率科目（流动比率、资产负债率…）要求分子分母是它定义里的两个科目。
3. 正文一侧：数字前面最近的主体写法（简称或代码）、科目词、期间写法（"2023年一季度""2023Q1""2023-03-31""上年同期"…），
   数字后面的单位，数字所在分句里的口径词（扣非、归母、含少数股东、母公司、单季、同比、环比）；"A、B 分别为 x、y"按顺序对应。
4. 只在**正文明确写出、且与证据冲突**时判不通过（status = binding_mismatch，逐条写原因）；正文没写某一项不算错（例如不写公司名）。
   模型在声明里另填的 subject / period / scope（可选，见 answer.AssistantClaim）也逐项与证据比对。

范围：只查 reported_fact 与 computed；inference / counter_evidence / open_question 与 answer 正文的句子不做绑定校验（answer 句子仍走 answer.unsourced_in 的出处检查）。
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field

from quantmind.v2.assistant.statement_fields import (
    FINANCIAL_ITEMS,
    JOIN,
    MANUAL_ITEMS,
    TUSHARE_FIELDS,
    normalize_label,
)

# ---------------------------------------------------------------------------- 科目：正文词 → 科目族；字段 → 科目族
TERMS: dict[str, list[str]] = {
    # 第 5 轮 = U13（Judge P6.1-U11 N1）：泛词"收入"不再是 revenue 的词条，见 _generic_income_terms
    "revenue": ["营业总收入", "营业收入", "主营业务收入", "主营收入", "销售收入", "总营收", "营收",
                "total_revenue", "revenue", "or_yoy", "yoy_sales"],
    "nonop_income": ["营业外收入"],
    "net_profit": ["归属于上市公司股东的扣除非经常性损益的净利润", "扣除非经常性损益后归属于母公司股东的净利润",
                   "扣除非经常性损益后的净利润", "扣除非经常性损益后归母净利润", "扣非后归母净利润", "扣非归母净利润", "扣非净利润",
                   "归属于上市公司股东的净利润", "归属于母公司股东的净利润", "归属于母公司所有者的净利润", "归属母公司股东的净利润",
                   "归母净利润", "归母净利", "合并净利润", "净利润", "净利", "n_income_attr_p", "n_income", "dt_netprofit_yoy",
                   "netprofit_yoy", "yoy_net_profit", "net_profit_min", "net_profit_max"],
    "op_profit": ["营业利润", "operate_profit"],
    "total_profit": ["利润总额"],
    "cost": ["营业成本"], "sell_exp": ["销售费用"], "admin_exp": ["管理费用"], "rd_exp": ["研发费用", "研发投入"], "fin_exp": ["财务费用"],
    "total_assets": ["总资产", "资产总计", "资产总额", "total_assets"],
    "total_liab": ["总负债", "负债合计", "负债总额", "total_liab"],
    "equity": ["归属于母公司股东权益", "归属于母公司所有者权益", "归属于上市公司股东的净资产", "归母股东权益", "归母所有者权益", "归母权益",
               "归母净资产", "股东权益", "所有者权益", "total_hldr_eqy_exc_min_int"],
    "noncur_assets": ["非流动资产"], "noncur_liab": ["非流动负债"],
    "cur_assets": ["流动资产", "total_cur_assets"], "cur_liab": ["流动负债", "total_cur_liab"],
    "cash": ["货币资金"], "ar": ["应收账款"], "inventory": ["存货"], "goodwill": ["商誉"], "st_debt": ["短期借款"],
    "cfo": ["经营活动产生的现金流量净额", "经营活动现金流量净额", "经营活动现金流净额", "经营活动净现金流", "经营活动现金流",
            "经营性现金流净额", "经营性现金流", "经营现金流量净额", "经营现金流净额", "经营现金流", "经营净现金流", "n_cashflow_act"],
    "cfi": ["投资活动产生的现金流量净额", "投资活动现金流量净额", "投资活动现金流"],
    "cff": ["筹资活动产生的现金流量净额", "筹资活动现金流量净额", "筹资活动现金流"],
    "fcf": ["自由现金流", "free_cashflow"],
    "capex": ["购建固定资产、无形资产和其他长期资产支付的现金", "购建长期资产支付的现金", "购建长期资产支付现金", "购建长期资产支出",
              "购建长期资产", "购建固定资产", "资本开支", "资本支出", "c_pay_acq_const_fiolta"],
    "invest_paid": ["投资活动支付的现金", "投资活动支付现金", "投资支付的现金", "投资支付现金", "投资支付", "c_paid_invest"],
    "gross_margin": ["销售毛利率", "毛利率", "grossprofit_margin"],
    "net_margin": ["销售净利率", "净利润率", "净利率", "netprofit_margin"],
    "debt_ratio": ["资产负债率", "debt_to_assets"],
    "current_ratio": ["流动比率", "current_ratio"], "quick_ratio": ["速动比率"],
    "roe": ["加权平均净资产收益率", "加权净资产收益率", "净资产收益率", "ROE", "roe", "diluted_roe"],
    "roa": ["总资产收益率", "总资产报酬率", "ROA", "roa"],
    "exp_ratio": ["期间费用率"], "sell_exp_ratio": ["销售费用率"], "rd_ratio": ["研发费用率"],
    "pledge_ratio": ["质押比例", "质押率", "pledge_ratio"], "pledge_count": ["质押笔数", "pledge_count"], "pledge": ["质押"],
    "price": ["最高收盘价", "最低收盘价", "收盘价", "最高价", "最低价", "股价", "close", "high_250d", "low_250d"],
    "return": ["涨跌幅", "涨幅", "跌幅", "ret_5d", "ret_20d", "ret_60d", "ret_250d"],
    "eps": ["每股收益", "EPS"], "pe": ["市盈率"], "pb": ["市净率"], "mv": ["总市值", "流通市值", "市值"],
    "turnover": ["成交额", "adv20_yuan"], "volume_ratio": ["量比", "volume_ratio_20d"],
    # U1 第 2 轮（Judge P6.1-U1 B1）：常见报表科目——工具不提供这些字段，正文写了它们就与任何所引字段不符
    "contract_liab": ["合同负债"], "ap": ["应付账款"], "np_bill": ["应付票据"], "adv_recv": ["预收款项", "预收账款"],
    "other_recv": ["其他应收款"], "fixed_assets": ["固定资产"], "cip": ["在建工程"], "intangibles": ["无形资产"],
    "lt_debt": ["长期借款"], "total_cost": ["营业总成本"], "biz_tax": ["税金及附加"], "income_tax": ["所得税费用"],
    "invest_income": ["投资收益"], "fv_gain": ["公允价值变动收益"], "asset_impair": ["资产减值损失"], "credit_impair": ["信用减值损失"],
    "minority": ["少数股东损益"], "payroll": ["应付职工薪酬"], "dividend": ["分红总额", "现金分红", "股息"],
    "inv_turn": ["存货周转率"], "ar_turn": ["应收账款周转率"], "asset_turn": ["总资产周转率"], "cash_ratio": ["现金比率"],
    "equity_ratio": ["产权比率"], "int_debt_ratio": ["有息负债率"], "div_yield": ["股息率"], "turnover_rate": ["换手率"],
}
TERMS["total_assets"].append("资产合计")
TERMS["return"].append("收益率")
TERMS["capex"] += ["购建固定资产、无形资产等支付的现金", "购建固定资产、无形资产等长期资产支付的现金", "购建固定资产、无形资产等",
                   # 第 3 轮（Judge 复验二 N2）：缩写写法
                   "购建固定、无形等长期资产支付的现金", "购建固定、无形等长期资产支付现金", "购建固定、无形等长期资产支出",
                   "购建固定、无形等长期资产"]
# 第 4 轮 = U11（Judge 复验三 N3）：营运资本 = 流动资产 − 流动负债（派生科目，见 DIFF_DEF）；归母权益的其他写法
TERMS["working_capital"] = ["净营运资本", "营运资本", "净营运资金", "营运资金", "working_capital"]
TERMS["equity"] += ["归属于上市公司股东的所有者权益", "归属于上市公司股东的权益", "归属于母公司股东的权益", "归属于母公司所有者的权益"]
TERMS["eps"] += ["基本每股收益", "稀释每股收益"]
TERMS["rd_exp"].append("研发支出")
TERMS["total_assets"] += ["负债和所有者权益总计", "负债和股东权益总计", "负债及所有者权益总计"]
TERMS["cur_assets"].append("流动资产合计")
TERMS["cur_liab"].append("流动负债合计")
TERMS["noncur_assets"].append("非流动资产合计")
TERMS["noncur_liab"].append("非流动负债合计")
TERMS["net_profit"].append("持续经营净利润")
TERMS["invest_income"].append("对联营企业和合营企业的投资收益")
# 报表科目名单（第 4 轮 = U11，Judge 复验三 N4；第 5 轮 = U13 改为自动生成，Judge P6.1-U11 N1 / N5）：
# 由 statement_fields.TUSHARE_FIELDS（tushare 三张报表的字段 → 中文名）生成——中文名已在词表里的并入原有科目族，字段名进入"字段 → 科目族"映射，
# 其余字段各成一族（族名 = 字段名）；再并入手工补充的 MANUAL_ITEMS（简称、指标）与 FINANCIAL_ITEMS（金融业写法与 KPI）。
# 名单里的词直接作为科目词匹配；工具没有的科目与任何所引字段都不相容；后缀规则（ITEM_SUFFIX）只对名单之外的词兜底。
_ITEM_CONFLICTS: list[tuple[str, str, str]] = []      # (词, 已有族, 想并入的族)：一个词只属于一个族，冲突的不并入（测试要求为空）


def _build_statement_items() -> dict[str, list[str]]:
    known = {t: f for f, ts in TERMS.items() for t in ts}
    out: dict[str, list[str]] = {}

    def put(fam: str, w: str) -> None:
        if known.get(w, fam) != fam:
            _ITEM_CONFLICTS.append((w, known[w], fam))
            return
        known[w] = fam
        if w not in out.setdefault(fam, []):
            out[fam].append(w)
    for fields in TUSHARE_FIELDS.values():
        for code, label in fields.items():
            word = normalize_label(label)
            fam = JOIN.get(code) or known.get(code) or known.get(word) or code
            put(fam, code)
            if len(word) >= 2:
                put(fam, word)
    for table in (MANUAL_ITEMS, FINANCIAL_ITEMS):
        for fam, words in table.items():
            for w in words:
                put(fam, w)
    return out


STATEMENT_ITEMS = _build_statement_items()
for _f, _ws in STATEMENT_ITEMS.items():
    TERMS.setdefault(_f, [])
    TERMS[_f] += [w for w in _ws if w not in TERMS[_f]]

# 第 6 轮 = U13 后续（Judge P6.1-U13 N1）：名单一侧的同义写法——"净收益 / 净收入 / 净损失"的"净"可省（前面至少 2 个字），
# "及 ↔ 和"、"其他 ↔ 其它"互换，词尾"款项 ↔ 款"互换。生成的写法已是别的词条（"手续费及佣金收入"、"利息收入"是另外的字段）或
# 由两个不同科目族生成同一写法时都不加入，保持严格口径。正文一侧不做任何改写。
_DROP_JING = (("净收益", "收益"), ("净收入", "收入"), ("净损失", "损失"))
_SWAPS = (("及", "和"), ("和", "及"), ("其他", "其它"), ("其它", "其他"))


def _synonym_variants(w: str) -> set[str]:
    seen, todo = {w}, [w]
    while todo and len(seen) < 64:
        v = todo.pop()
        nxt = set()
        for a, b in _DROP_JING:
            i = v.find(a)
            if i >= 2:
                nxt.add(v[:i] + b + v[i + len(a):])
        for a, b in _SWAPS:
            if a in v:
                nxt.add(v.replace(a, b))
        if v.endswith("款项"):
            nxt.add(v[:-1])
        elif v.endswith("款"):
            nxt.add(v + "项")
        for x in nxt - seen:
            seen.add(x)
            todo.append(x)
    return seen - {w}


def _build_synonyms() -> dict[str, str]:
    known = {t: f for f, ts in TERMS.items() for t in ts}
    cand: dict[str, set[str]] = {}
    for fam, words in STATEMENT_ITEMS.items():
        for w in words:
            if re.fullmatch(r"[a-z][a-z0-9_]*", w):
                continue
            for v in _synonym_variants(w):
                cand.setdefault(v, set()).add(fam)
    return {v: next(iter(fs)) for v, fs in sorted(cand.items()) if v not in known and len(fs) == 1}


SYNONYM_VARIANTS = _build_synonyms()                 # 同义写法 → 科目族
for _v, _f in SYNONYM_VARIANTS.items():
    TERMS[_f].append(_v)
_TERM_FAMILY = {t: f for f, ts in TERMS.items() for t in ts}
# 第 3 轮（Judge 复验二 N3）：字段名（or_yoy、netprofit_yoy…）只用来把所引字段映射到科目族，不当作正文里的科目词
_IS_FIELD_NAME = re.compile(r"[a-z][a-z0-9_]*")
_TERM_RE = re.compile("|".join(re.escape(t) for t in sorted(_TERM_FAMILY, key=len, reverse=True) if not _IS_FIELD_NAME.fullmatch(t)))
# 所引字段 → 科目族（未列出的字段不做科目核对）
FIELD_FAMILY = {t: f for f, ts in TERMS.items() for t in ts if re.fullmatch(r"[a-z_0-9]+", t)}
FIELD_FAMILY.update({"p_change_min": "net_profit", "p_change_max": "net_profit", "beta_252": "beta",
                     "vol_60_ann_pct": "volatility", "mom_20_pct": "return", "mom_60_pct": "return", "mom_250_pct": "return"})
# 泛称：正文写"质押 3 笔""质押比例"都可能，泛称"质押"与两个字段都相容
COMPAT = {"pledge": {"pledge_ratio", "pledge_count"}}
# 合并列报项目 vs 子项（第 7 轮 = U13 返工，Judge P6.1-U13 复验二；替换第 6 轮无条件的 k12 相容）：
# 正文科目是子项、所引字段是它的合并项目时，看同一条记录里那个子项字段——缺失 / None → 相容（只披露了合并数，无法区分）；
# 有数值且等于合并值 → 相容；有数值且不等于合并值 → 不相容（记录本身证明正文科目不是这个数）。反方向、子项之间都不相容。
MERGED_FIELDS = {"depos_ib_deposits": ("depos", "depos_oth_bfi"),          # 吸收存款及同业存放 = 吸收存款 + 同业和其它金融机构存放款项
                 "accounts_receiv_bill": ("accounts_receiv", "notes_receiv"),  # 应收票据及应收账款
                 "accounts_pay": ("acct_payable", "notes_payable")}           # 应付票据及应付账款
MERGED = {m: {FIELD_FAMILY[c]: c for c in comps} for m, comps in MERGED_FIELDS.items()}
# 派生科目 = 分子字段 − 分母字段（第 3 轮，Judge 复验二 N2；第 4 轮 = U11 加营运资本，Judge 复验三 N3）
DIFF_DEF = {"minority": ({"n_income"}, {"n_income_attr_p"}),
            "working_capital": ({"total_cur_assets"}, {"total_cur_liab"})}
# 比率科目 = 分子科目 / 分母科目
RATIO_DEF = {"current_ratio": ("cur_assets", "cur_liab"), "debt_ratio": ("total_liab", "total_assets"),
             "net_margin": ("net_profit", "revenue"), "roe": ("net_profit", "equity"), "roa": ("net_profit", "total_assets"),
             "sell_exp_ratio": ("sell_exp", "revenue"), "rd_ratio": ("rd_exp", "revenue")}

# ---------------------------------------------------------------------------- 口径
DEDUCT_FIELDS = {"dt_netprofit_yoy"}
PARENT_FIELDS = {"n_income_attr_p", "netprofit_yoy", "dt_netprofit_yoy", "total_hldr_eqy_exc_min_int", "net_profit_min",
                 "net_profit_max", "p_change_min", "p_change_max"}
ALL_ATTR_FIELDS = {"n_income"}                         # 利润表的 n_income：合并净利润（含少数股东损益）
YOY_FIELDS = {"or_yoy", "netprofit_yoy", "dt_netprofit_yoy", "yoy_sales", "yoy_net_profit", "p_change_min", "p_change_max"}
STATEMENT_TABLES = {"income", "balancesheet", "cashflow", "fina_indicator_full", "fina_indicator", "express"}
FLOW_TABLES = {"income", "cashflow", "fina_indicator_full", "fina_indicator", "express", "forecast"}
POINT_FIELDS = {"total_assets", "total_liab", "total_hldr_eqy_exc_min_int", "total_cur_assets", "total_cur_liab",
                "debt_to_assets", "current_ratio"}
M_DEDUCT = re.compile(r"扣非|扣除非经常性损益|dt_netprofit")
M_PARENT = re.compile(r"归母|归属于(?:上市公司|母公司)|归属母公司")
M_ALLATTR = re.compile(r"含少数股东|包括少数股东|合并净利润")
M_PARENTCO = re.compile(r"(?<!归属于)(?<!归属)母公司(?!股东|所有者)")
M_SINGLE = re.compile(r"单季")
M_YOY = re.compile(r"同比|上年同期|去年同期|较上年|比上年")
M_QOQ = re.compile(r"环比|上一?季度|较上季")

# ---------------------------------------------------------------------------- 单位
MONEY = {"元": 1.0, "千元": 1e3, "万元": 1e4, "亿元": 1e8, "万": 1e4, "亿": 1e8}
SHARE = {"股": 1.0, "万股": 1e4, "亿股": 1e8}
PCT = {"%", "％", "个百分点"}
MULT = {"倍"}
FIELD_UNIT_FIX = {"current_ratio": "倍", "quick_ratio": "倍", "beta_252": "倍", "volume_ratio_20d": "倍", "pledge_count": "笔"}
_UNIT = r"亿元|万元|千元|元|亿股|万股|股|亿|万|%|％|个百分点|倍|次|笔|家|分"
_NUMTOK = re.compile(r"(?<![\d.])([-+−]?\d[\d,，]*(?:\.\d+)?)\s*(" + _UNIT + r")?")

# ---------------------------------------------------------------------------- 期间
_CN_Q = {"一": 1, "二": 2, "三": 3, "四": 4, "1": 1, "2": 2, "3": 3, "4": 4}
QEND = {1: "0331", 2: "0630", 3: "0930", 4: "1231"}
_P_DATE = re.compile(r"(?<![\d.])((?:19|20)\d{2})[-/年]\s*(\d{1,2})[-/月]\s*(\d{1,2})日?(?![\d.])"
                     r"|(?<![\d.])((?:19|20)\d{2})(\d{2})(\d{2})(?![\d.])")
_P_MONTH_END = re.compile(r"((?:19|20)\d{2})\s*年\s*(\d{1,2})\s*月(?:末|底|份末)?(?!\s*\d{1,2}\s*日)")
_P_REPORT = re.compile(
    r"((?:19|20)\d{2})\s*(?:年\s*)?(?:"
    r"(?P<q1>第?一季度|一季报|1季度|[Qq]1)|(?P<h1>半年报|半年度|上半年|中报|中期|[Hh]1)|(?P<q3>前三季度|三季报|三季度|第三季度|[Qq]3)"
    r"|(?P<q2>第二季度|二季度|[Qq]2)|(?P<q4>第四季度|四季度|[Qq]4)|(?P<fy>年报|年度|全年|年末|年底))")
_P_YEAR = re.compile(r"((?:19|20)\d{2})\s*年(?![\d月])")
_P_REL = re.compile(r"上年同期|去年同期|上年末|上年年末")


@dataclass
class Mention:
    start: int
    end: int
    kind: str                  # report / date / year / rel
    value: str                 # YYYYMMDD（report / date）或 YYYY（year）或 rel 的写法
    text: str


def period_mentions(text: str) -> list[Mention]:
    out: list[Mention] = []
    taken: list[tuple[int, int]] = []

    def free(a, b):
        return all(b <= x or a >= y for x, y in taken)

    for m in _P_DATE.finditer(text):
        if m.group(1):
            y, mo, d = m.group(1), int(m.group(2)), int(m.group(3))
        else:
            y, mo, d = m.group(4), int(m.group(5)), int(m.group(6))
        if not (1 <= mo <= 12 and 1 <= d <= 31):
            continue
        out.append(Mention(m.start(), m.end(), "date", f"{y}{mo:02d}{d:02d}", m.group(0)))
        taken.append((m.start(), m.end()))
    for m in _P_REPORT.finditer(text):
        if not free(m.start(), m.end()):
            continue
        y = m.group(1)
        q = next(k for k in ("q1", "h1", "q3", "q2", "q4", "fy") if m.group(k))
        md = {"q1": "0331", "h1": "0630", "q2": "0630", "q3": "0930", "q4": "1231", "fy": "1231"}[q]
        out.append(Mention(m.start(), m.end(), "report", y + md, m.group(0)))
        taken.append((m.start(), m.end()))
    for m in _P_MONTH_END.finditer(text):
        if not free(m.start(), m.end()):
            continue
        y, mo = int(m.group(1)), int(m.group(2))
        if mo in (3, 6, 9, 12):
            out.append(Mention(m.start(), m.end(), "report", f"{y}{QEND[mo // 3]}", m.group(0)))
            taken.append((m.start(), m.end()))
    for m in _P_YEAR.finditer(text):
        if free(m.start(), m.end()):
            out.append(Mention(m.start(), m.end(), "year", m.group(1), m.group(0)))
            taken.append((m.start(), m.end()))
    for m in _P_REL.finditer(text):
        if free(m.start(), m.end()):
            out.append(Mention(m.start(), m.end(), "rel", m.group(0), m.group(0)))
            taken.append((m.start(), m.end()))
    return sorted(out, key=lambda x: x.start)


def _minus_year(p: str) -> str:
    return f"{int(p[:4]) - 1}{p[4:]}"


def _prev_quarter(p: str) -> str:
    y, md = int(p[:4]), p[4:]
    order = ["0331", "0630", "0930", "1231"]
    if md not in order:
        return ""
    i = order.index(md)
    return f"{y - 1}1231" if i == 0 else f"{y}{order[i - 1]}"


# ---------------------------------------------------------------------------- 证据元数据
_TICK = re.compile(r"\d{6}\.(?:SH|SZ|BJ)")
_DATE_KEYS = ("end_date", "ann_date", "f_ann_date", "trade_date", "date", "score_date", "actual_date", "pre_date",
              "modify_date", "ex_date", "record_date", "pay_date", "float_date", "as_of")


def _ymd(v) -> str | None:
    if v is None:
        return None
    s = re.sub(r"[^\d]", "", str(v))[:8]
    return s if len(s) == 8 and s[:2] in ("19", "20") else None


@dataclass
class Slot:
    """一个要绑定的数：真值、来自哪些记录 / 字段、在正文里的位置。"""
    truth: float                          # 记录（或 computed 声明）的值，按 unit 计
    unit: str | None                      # 记录单位
    fields: list[str]                     # 所引字段（computed：叶子字段）
    subjects: set[str]
    periods: set[str]                     # 记录的报告期 end_date（computed：分子一侧）
    dates: set[str]                       # 记录里的全部日期
    tables: set[str]
    kind: str = "reported"                # reported / computed
    num_fields: list[str] = field(default_factory=list)   # computed：分子叶子字段
    den_fields: list[str] = field(default_factory=list)   # computed：分母叶子字段
    den_periods: set[str] = field(default_factory=set)
    formula_kind: str | None = None       # growth / ratio / diff / other
    partial: bool = False                 # computed：公式里有对不上任何证据的数，叶子不全（不做科目核对）
    label: str = ""
    recs: dict[str, list[dict]] = field(default_factory=dict)   # 所引字段 → 它所在的记录（合并项目 vs 子项的记录级判断用）


def _table(eid: str) -> str:
    p = eid.split(":")
    return p[1] if len(p) > 1 else ""


def _rec_meta(eid: str, rec: dict) -> tuple[set[str], set[str], set[str]]:
    subj = {s for s in (rec.get("ticker"), rec.get("ts_code")) if isinstance(s, str) and _TICK.fullmatch(s)}
    subj |= set(_TICK.findall(eid))
    per = {p for p in [_ymd(rec.get("end_date"))] if p}
    dates = {d for k in _DATE_KEYS if (d := _ymd(rec.get(k)))}
    dates |= {d for x in re.findall(r"(?<!\d)(?:19|20)\d{6}(?!\d)|(?:19|20)\d{2}-\d{2}-\d{2}", eid) if (d := _ymd(x))}
    return subj, per, dates


def _field_unit(f: str, rec: dict, ref_unit: str | None) -> str | None:
    if f in FIELD_UNIT_FIX:
        return FIELD_UNIT_FIX[f]
    u = (rec.get("_units") or {}).get(f)
    return u if u is not None else ref_unit


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


_TRIVIAL = (1.0, 100.0, 0.01, 1000.0, 0.0, 2.0)


def _formula_parts(formula: str, inputs: list[str], lits: dict[str, float]) -> tuple[str, list[str], list[str], bool]:
    """公式 → (类型, 分子一侧的原子, 分母一侧的原子, 有没有对不上证据的数)。
    原子是输入声明的编号，或公式里直接写出的、等于某条输入证据字段值的数（"204819773.93/113265377.68*100"，绑定到那条记录）。
    growth：(a-b)/b、(a-b)/abs(b)、a/b-1；ratio：a/b；diff：a-b。"""
    from quantmind.line_a.harness.verifier import _clean_formula
    try:
        tree = ast.parse(_clean_formula(formula), mode="eval").body
    except SyntaxError:
        return "other", [], [], True
    ids = set(inputs)
    unmatched = False

    def lit(v: float) -> str | None:
        return next((k for k, x in lits.items() if abs(v - x) <= 1e-6 * max(1.0, abs(x))), None)

    def is_const(n) -> bool:
        return isinstance(n, ast.Constant) and isinstance(n.value, (int, float)) and lit(float(n.value)) is None

    def atoms(n) -> list[str]:
        nonlocal unmatched
        out = []
        for x in ast.walk(n):
            if isinstance(x, ast.Name) and x.id in ids:
                out.append(x.id)
            elif isinstance(x, ast.Constant) and isinstance(x.value, (int, float)) and not isinstance(x.value, bool):
                k = lit(float(x.value))
                if k:
                    out.append(k)
                elif float(x.value) not in _TRIVIAL:
                    unmatched = True
        return out

    def strip(n):                          # 去掉 *100、abs()
        while True:
            if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Mult):
                if is_const(n.right):
                    n = n.left
                    continue
                if is_const(n.left):
                    n = n.right
                    continue
            if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "abs" and len(n.args) == 1:
                n = n.args[0]
                continue
            return n
    t = strip(tree)
    kind, num, den = "other", None, None
    if isinstance(t, ast.BinOp) and isinstance(t.op, ast.Sub) and is_const(strip(t.right)):
        t2 = strip(t.left)                 # a/b - 1
        if isinstance(t2, ast.BinOp) and isinstance(t2.op, ast.Div):
            kind, num, den = "growth", atoms(t2.left), atoms(t2.right)
    if kind == "other" and isinstance(t, ast.BinOp) and isinstance(t.op, ast.Div):
        left, right = strip(t.left), strip(t.right)
        if isinstance(left, ast.BinOp) and isinstance(left.op, ast.Sub) and atoms(left.right) and \
                set(atoms(right)) == set(atoms(left.right)):
            kind, num, den = "growth", atoms(left.left), atoms(right)
        else:
            kind, num, den = "ratio", atoms(left), atoms(right)
    elif kind == "other" and isinstance(t, ast.BinOp) and isinstance(t.op, ast.Sub):
        kind, num, den = "diff", atoms(t.left), atoms(t.right)
    if kind == "other":
        num, den = atoms(t), []
    atoms(tree)                            # 记下有没有对不上证据的数
    return kind, num, den, unmatched


def _ref_leaves(c: dict, evidence: dict) -> list[tuple[str, dict, str]]:
    out = []
    for r in c.get("evidence") or []:
        rec = evidence.get(r.get("evidence_id"))
        f = r.get("field")
        if rec is not None and f and _num(rec.get(f)) is not None:
            out.append((f, rec, r["evidence_id"]))
    return out


def _leaves(cid: str, claims: dict, evidence: dict, depth: int = 0) -> list[tuple[str, dict, str]]:
    """一条声明追到叶子：[(字段, 记录, 证据编号)]。"""
    c = claims.get(cid)
    if c is None or depth > 6:
        return []
    if c["claim_type"] == "computed":
        return [x for i in c.get("inputs") or [] for x in _leaves(i, claims, evidence, depth + 1)]
    out = _ref_leaves(c, evidence)
    if len(out) > 1 and c.get("value") is not None:      # 多值声明作输入：公式用的是声明值，只取与声明值一致的那条
        v = float(c["value"])
        hit = [x for x in out if any(abs(float(x[1][x[0]]) / s - v) <= 1e-6 * max(1.0, abs(v)) for s in (1.0, 1e4, 1e8))]
        out = hit or out
    return out


def slots_of(c: dict, claims: dict, evidence: dict) -> list[Slot]:
    out: list[Slot] = []
    if c["claim_type"] == "reported_fact":
        for f, rec, eid in _ref_leaves(c, evidence):
            r = next(x for x in c.get("evidence") or [] if x.get("evidence_id") == eid and x.get("field") == f)
            s, p, d = _rec_meta(eid, rec)
            out.append(Slot(float(rec[f]), _field_unit(f, rec, r.get("unit") or c.get("unit")), [f], s, p, d, {_table(eid)},
                            label=f"{f}@{eid}", recs={f: [rec]}))
    elif c["claim_type"] == "computed" and c.get("value") is not None:
        inputs = list(c.get("inputs") or [])
        lits, lit_leaf = {}, {}
        for i in inputs:
            ci = claims.get(i)
            if ci is None or ci["claim_type"] == "computed":
                continue
            for k, (f, rec, eid) in enumerate(_ref_leaves(ci, evidence)):
                key = f"lit:{i}:{k}"
                lits[key], lit_leaf[key] = float(rec[f]), (f, rec, eid)
        fk, num_a, den_a, unmatched = _formula_parts(c.get("formula") or "", inputs, lits)

        def leaves(atom_list):
            return [x for a in atom_list for x in ([lit_leaf[a]] if a in lit_leaf else _leaves(a, claims, evidence))]
        num, den = leaves(num_a), leaves(den_a)
        allv = num + den if fk in ("growth", "diff", "ratio") else leaves(num_a)
        if not allv:
            allv = [x for i in inputs for x in _leaves(i, claims, evidence)]
        cur = num if num else allv
        subj, per, dates, tabs = set(), set(), set(), set()
        for _f, rec, eid in allv:
            s, p, d = _rec_meta(eid, rec)
            subj |= s
            dates |= d | p                     # 正文可以写分母那一期（"较 2021 年""较上年同期"），日期认全部叶子
            tabs.add(_table(eid))
        for _f, rec, eid in cur:
            per |= _rec_meta(eid, rec)[1]
        den_per = {p for _f, rec, eid in den for p in _rec_meta(eid, rec)[1]}
        recs: dict[str, list[dict]] = {}
        for f, rec, _eid in allv:
            recs.setdefault(f, []).append(rec)
        out.append(Slot(float(c["value"]), c.get("unit"), list(dict.fromkeys(f for f, _, _ in allv)), subj, per, dates, tabs,
                        kind="computed", num_fields=[f for f, _, _ in num], den_fields=[f for f, _, _ in den],
                        den_periods=den_per, formula_kind=fk, partial=unmatched or not allv,
                        label=f"computed {c.get('formula')}", recs=recs))
    return out


# ---------------------------------------------------------------------------- 正文一侧
_IDENT = re.compile(r"[A-Za-z]+_[A-Za-z_\d]*\d[A-Za-z_\d]*|(?<![A-Za-z])[QqHh][1-4](?!\d)")


def _mask(text: str) -> str:
    """把期间 / 日期 / 窗口 / 代码 / 字段名里的数字换成同样长度的占位，位置不变。"""
    from quantmind.v2.assistant.answer import PERIOD
    t = text
    for pat in (_P_DATE, _P_REPORT, _P_MONTH_END, _P_YEAR, PERIOD, _TICK, _IDENT):
        t = pat.sub(lambda m: "#" * len(m.group(0)), t)
    return t


@dataclass
class Tok:
    start: int
    end: int
    num: str
    unit: str | None


def number_tokens(text: str) -> list[Tok]:
    masked = _mask(text)
    out = []
    for m in _NUMTOK.finditer(masked):
        raw = m.group(1).replace("，", ",").replace("−", "-")
        num = raw.replace(",", "").lstrip("+")
        if num in ("", "-") or num.count(".") > 1:
            continue
        out.append(Tok(m.start(1), m.end(), num, m.group(2)))
    return out


def _dec(x: str) -> int:
    return len(x.split(".")[1]) if "." in x else 0


def _scales(unit: str | None) -> tuple[float, ...]:
    """按记录单位允许的换算倍数：金额 / 股数只在万、亿之间换，比率只在 % 与小数之间换。"""
    if unit in MONEY or unit in SHARE:
        return (1.0, 1e4, 1e8, 1e3, 1e-4, 1e-8)
    if unit in PCT:
        return (1.0, 100.0, 0.01)
    if unit in MULT or unit == "":
        return (1.0, 0.01)
    return (1.0, 1e4, 1e8, 1e-4, 1e-8, 100.0, 0.01)


def _aligns(tok: Tok, truth: float, unit: str | None) -> tuple[float, float] | None:
    """正文数字能否对上真值（不看单位与符号）：返回 (换算倍数 s, 相对差)；对不上返回 None。"""
    x = abs(float(tok.num))
    half = 0.5 * 10 ** -_dec(tok.num)
    best = None
    for s in _scales(unit):
        t = abs(truth) / s
        if t == 0:
            if x == 0 and truth == 0:
                return s, 0.0
            continue
        if abs(x - t) <= half + 1e-9 * max(1.0, t):
            d = abs(x - t) / t
            if best is None or d < best[1]:
                best = (s, d)
    return best


_SENT_END = "。；;！？!?\n"
_CLAUSE = "，,、：:；;。！？!?\n"
_STOP = re.compile(r"[为是约达仅只共计合与和及较比由至降升增减了的在中上下其同期分别其中当期本期末初累计合计实际预计披露显示公告"
                   r"截止截至最新一期记录统计数据工具给出口径按照计算后前后同比环比单季度年月日元万亿股倍笔次家个%％\s#（）()\-+—~、，,.；;：:“”\"']")


def _sentence_bounds(text: str, pos: int) -> tuple[int, int]:
    a = max([text.rfind(ch, 0, pos) for ch in _SENT_END] + [-1]) + 1
    bs = [i for ch in _SENT_END if (i := text.find(ch, pos)) >= 0]
    return a, (min(bs) if bs else len(text))


def _clause_start(text: str, pos: int) -> int:
    return max([text.rfind(ch, 0, pos) for ch in _CLAUSE] + [-1]) + 1


def _closed_parens(text: str) -> list[tuple[int, int]]:
    out, stack = [], []
    for i, ch in enumerate(text):
        if ch in "（(":
            stack.append(i)
        elif ch in "）)" and stack:
            out.append((stack.pop(), i + 1))
    return out


def item_terms(text: str, masks=()) -> list[tuple[int, int, str, str]]:
    out = [(m.start(), m.end(), m.group(0), _TERM_FAMILY[m.group(0)]) for m in _TERM_RE.finditer(text)]
    out += _generic_income_terms(text, out, masks)
    return sorted(out)


# 第 5 轮 = U13（Judge P6.1-U11 N1）：泛词"收入"。营业收入 / 主营业务收入 / 销售收入…是独立词条；单独的"收入"前面没有名词修饰
# （句首、标点、期间写法、公司名之后，或只隔着这些虚词）时按营业收入理解；被别的名词修饰的"X收入"（经纪业务收入、茅台酒收入…）
# 不再归 revenue 族——名单里的 X收入 已作为独立词条匹配，名单外的作为未知科目（族名以 ? 开头，与任何字段都不相容）。
_INCOME_FILLER = re.compile(r"(?:实现了?|取得了?|录得|获得|创造|带来|贡献|公司|集团|本公司|该公司|上半年|下半年|全年|年度|当年|今年|去年|上年|"
                            r"当期|本期|同期|前三季度|单季度?|第?[一二三四]季度|实际|总|其|共|合计|累计|整体|全部|均|仅)$")
# "收入"前面紧挨着介词 / 动词 / 虚词（"快于收入""增速低于收入""并非来自收入""形成收入""公司的收入"）：收入是独立的名词，按营业收入理解
_INCOME_BOUNDARY = re.compile(r"(?:于|自|成|为|比|较|对|占|是|在|按|从|以|即|含|有|及|和|与|的|了|将|使|让|把|被|致|"
                              r"带动|拉动|驱动|推动|影响|确认|形成)$")


def _generic_income_terms(text: str, terms, masks=()) -> list[tuple[int, int, str, str]]:
    out = []
    for m in re.finditer("收入", text):
        a = m.start()
        if any(t[0] <= a < t[1] for t in terms):
            continue                                       # 已是某个词条（营业收入、利息净收入…）的一部分
        blocked = [(t[0], t[1]) for t in terms] + [(p.start, p.end) for p in period_mentions(text)] + list(masks) + \
                  [(x.start(), x.end()) for x in _TICK.finditer(text)]
        i = a
        while i > 0 and "一" <= text[i - 1] <= "鿿" and not any(x0 < i <= x1 for x0, x1 in blocked) and a - i < 10:
            i -= 1
        pre = text[i:a]
        while pre:
            s2 = _INCOME_FILLER.sub("", pre)
            if s2 == pre:
                break
            pre = s2
        if not pre or _INCOME_BOUNDARY.search(pre):
            out.append((a, a + 2, "收入", "revenue"))
        else:
            w = pre[-8:] + "收入"
            out.append((a - len(pre[-8:]), a + 2, w, "?" + w))
    return out


_FIELD_TOKEN = re.compile(r"(?<![A-Za-z0-9_])(" + "|".join(re.escape(t) for t in sorted(FIELD_FAMILY, key=len, reverse=True))
                          + r")(?![A-Za-z0-9_])")


def field_terms(text: str) -> list[tuple[int, int, str, str]]:
    """正文里写出的字段名（or_yoy…）：只在本分句没有中文科目词时才当作科目线索（第 3 轮 N3）。"""
    return [(m.start(), m.end(), m.group(1), FIELD_FAMILY[m.group(1)]) for m in _FIELD_TOKEN.finditer(text)]


def subject_mentions(text: str, names: dict[str, str] | None) -> list[tuple[int, int, str]]:
    """主体写法：带后缀的代码；简称（≥ 3 个字）出现在句首 / 分句开头，或后面 16 个字以内跟着期间写法或科目词
    （"五粮液2026年半年报营业收入"）。句子中间顺带提到的公司（"含登康口腔公允价值收益"）不算主体。"""
    out = [(m.start(), m.end(), m.group(0)) for m in _TICK.finditer(text)]
    if names:
        n = len(text)
        i = 0
        while i < n:
            hit = None
            for L in range(10, 2, -1):
                w = text[i:i + L]
                if len(w) == L and w in names:
                    hit = (i, i + L, names[w])
                    break
            if hit:
                tail = text[hit[1]:hit[1] + 16]
                lead = i == 0 or text[i - 1] in _CLAUSE + "（(“\"「 "
                if lead or _P_REPORT.search(tail) or _P_DATE.search(tail) or _P_YEAR.search(tail) or _P_REL.search(tail) \
                        or _TERM_RE.search(tail):
                    out.append(hit)
                i = hit[1]
            else:
                i += 1
    return sorted(out)


def names_of(stocks) -> dict[str, str]:
    """代码表（index = 代码，列 name）→ {简称: 代码}，只取 ≥ 3 个字的简称（2 个字的太容易撞上普通词）。"""
    if stocks is None or "name" not in getattr(stocks, "columns", []):
        return {}
    return {str(n): str(t) for t, n in stocks["name"].items() if isinstance(n, str) and len(n) >= 3}


# ---------------------------------------------------------------------------- 逐槽位核对
@dataclass
class Problem:
    kind: str          # subject / item / period / unit / scope
    msg: str


def _list_mapping(text: str, tok: Tok, toks: list[Tok], terms, periods):
    """"A、B 分别为 x、y"与"A x、B y 同比 +a%、+b%"一类的并列：返回 (科目词, 期间写法, 是否并列但对不上个数)。"""
    a, b = _sentence_bounds(text, tok.start)
    k = text.rfind("分别", a, tok.start)
    group: list[Tok] = []
    if k >= 0:
        group = [t for t in toks if k < t.start < b]
        anchor = k
    else:                                      # 无"分别"的并列：中间只隔着 、 / 和 / 与 / 及 / 至 / 符号的连续数字
        sent = [t for t in toks if a <= t.start < b]
        i = sent.index(tok) if tok in sent else -1
        if i < 0:
            return None, None, False
        lo = hi = i
        sep = re.compile(r"^[\s、和与及,，+\-−]*$")
        while lo > 0 and sep.match(text[sent[lo - 1].end:sent[lo].start]):
            lo -= 1
        while hi < len(sent) - 1 and sep.match(text[sent[hi].end:sent[hi + 1].start]):
            hi += 1
        group = sent[lo:hi + 1]
        anchor = group[0].start
        if len(group) < 2 or any(a2 for a2 in item_terms(text[group[0].start:group[-1].end])):
            return None, None, False
    if tok not in group or len(group) < 2:
        return None, None, False
    idx, n = group.index(tok), len(group)
    tb = [t for t in terms if a <= t[0] and t[1] <= anchor]
    pb = [p for p in periods if a <= p.start and p.end <= anchor and p.kind in ("report", "date")]
    term = tb[-n:][idx] if len(tb) >= n and len({x[3] for x in tb[-n:]}) > 1 else None
    per = pb[-n:][idx] if len(pb) >= n and len({x.value for x in pb[-n:]}) > 1 else None
    ambiguous = (len({x[3] for x in tb}) > 1 and term is None) or (len({x.value for x in pb}) > 1 and per is None)
    return term, per, ambiguous


def _resolve_rel(m: Mention, periods: list[Mention]) -> str | None:
    prev = [p for p in periods if p.start < m.start and p.kind == "report"]
    if not prev:
        return None
    if m.value in ("上年末", "上年年末"):
        return f"{int(prev[-1].value[:4]) - 1}1231"
    return _minus_year(prev[-1].value)


_COMPARATOR = re.compile(r"(较|比|相比|对比|相较|由|低于|高于|快于|慢于|超过|不及)\s*(?:于)?\s*$")


def _period_ok(m: Mention, slot: Slot, periods: list[Mention], text: str = "") -> bool | None:
    """computed：前面带"较 / 比 / 由 / 低于…"的期间是分母（基期），可以是分子或分母的期间；其余期间写法必须是分子那一期。"""
    cur = slot.periods
    if slot.kind == "computed" and slot.den_periods:
        comparative = m.kind == "rel" or bool(_COMPARATOR.search(text[max(0, m.start - 4):m.start]))
        pers = cur | slot.den_periods if comparative else cur
    else:
        pers = cur
    if m.kind == "rel":
        v = _resolve_rel(m, periods)
        if v is None or not pers:
            return None
        if v in pers:
            return True
        # "2025年半年报（上年同期）""同期净利率"：作标签用，前面最近的明确期间（分子那一期）对上就算对
        prev = [p for p in periods if p.start < m.start and p.kind == "report"]
        return bool(prev) and prev[-1].value in cur
    if m.kind == "date":
        return (m.value in slot.dates or m.value in pers) if (slot.dates or pers) else None
    if m.kind == "report":
        return (m.value in pers) if pers else None
    if m.kind == "year":
        ys = {p[:4] for p in pers} or {d[:4] for d in slot.dates}
        return (m.value in ys) if ys else None
    return None


def _unit_problem(tok: Tok, s: float, slot: Slot) -> str | None:
    u, ru = tok.unit, slot.unit
    if u is None or u in ("次", "笔", "家", "分"):
        return None
    rdim = "money" if ru in MONEY else "share" if ru in SHARE else "pct" if ru in PCT else "mult" if ru in MULT or ru == "" else None
    if rdim is None:
        return None
    if u in MONEY:
        if rdim == "share" and u in ("万", "亿"):
            return None if abs(SHARE[ru] * s - MONEY[u]) <= 1e-9 * MONEY[u] else f"{tok.num}{u} 与记录 {slot.truth:g}{ru} 数量级不符"
        if rdim != "money":
            return f"正文单位 {u} 与证据单位 {ru or '倍'}（{rdim}）不是同一类"
        return None if abs(MONEY[ru] * s - MONEY[u]) <= 1e-9 * MONEY[u] else f"{tok.num}{u} 与记录 {slot.truth:g}{ru} 数量级不符"
    if u in SHARE:
        if rdim != "share":
            return f"正文单位 {u} 与证据单位 {ru} 不是同一类"
        return None if abs(SHARE[ru] * s - SHARE[u]) <= 1e-9 * SHARE[u] else f"{tok.num}{u} 与记录 {slot.truth:g}{ru} 数量级不符"
    if u in PCT:
        if rdim == "pct":
            return None if s == 1.0 else f"{tok.num}{u} 与记录 {slot.truth:g}% 数量级不符"
        return f"正文写成 {u}，证据单位是 {ru or '倍'}"
    if u in MULT:
        if rdim == "mult":
            return None if s == 1.0 else f"{tok.num}倍 与记录 {slot.truth:g} 数量级不符"
        if rdim == "pct" and s == 100.0:                 # "增长 1.5 倍" = 150%
            return None
        return f"正文写成 倍，证据单位是 {ru}"
    return None


_CUMUL_WORD = re.compile(r"前三季度|三季报|上半年|半年报|半年度|中报|年报|年度|全年|累计")


def _scope_problems(local: str, wide: str, slot: Slot, period: str | None, per_text: str | None = None) -> list[str]:
    """local：所对应科目词附近 + 本分句（扣非、归母、含少数这类修饰科目的词）；wide：本句到这个数为止（单季、同比、环比）。"""
    fs = set(slot.fields)
    out = []
    # 单季 → 累计（Judge P6.1-U1 N1）：两期累计数相减得到的是单季数，正文却用累计写法、也没写"单季"
    if slot.kind == "computed" and slot.formula_kind == "diff" and slot.periods and not M_SINGLE.search(wide):
        cur = sorted(slot.periods)[-1]
        pq_ = _prev_quarter(cur)
        if pq_ in slot.den_periods and cur[:4] == pq_[:4] and per_text and _CUMUL_WORD.search(per_text):
            out.append(f"计算的是 {cur} 与 {pq_} 两期累计数之差（单季数），正文写成累计期「{per_text}」")
    np_fields = {f for f in fs if FIELD_FAMILY.get(f) == "net_profit"}
    if M_DEDUCT.search(local):
        if np_fields and not (np_fields & DEDUCT_FIELDS):
            out.append("正文写扣非口径，证据字段不是扣非口径（" + "、".join(sorted(np_fields)) + "）")
    elif np_fields and np_fields <= DEDUCT_FIELDS:
        out.append("证据字段是扣非口径（dt_netprofit_yoy），正文没有写扣非")
    if M_PARENT.search(local) and np_fields and np_fields <= ALL_ATTR_FIELDS:
        out.append("正文写归母口径，证据字段是合并净利润（含少数股东损益）")
    if M_ALLATTR.search(local) and np_fields and np_fields <= PARENT_FIELDS:
        out.append("正文写含少数股东的合并口径，证据字段是归母口径")
    if M_SINGLE.search(wide) and slot.tables & FLOW_TABLES:
        per = period or (sorted(slot.periods)[-1] if slot.periods else None)
        if slot.kind == "reported":
            if fs & POINT_FIELDS:
                out.append("正文写单季，证据字段是时点数")
            elif per and per[4:] != "0331":
                out.append(f"正文写单季，证据是 {per} 的年初至今累计数")
        elif slot.periods and not (fs & POINT_FIELDS):
            cur = sorted(slot.periods)[-1]
            derived = slot.formula_kind == "diff" and _prev_quarter(cur) in slot.den_periods and cur[:4] == _prev_quarter(cur)[:4]
            if cur[4:] != "0331" and not derived:
                out.append(f"正文写单季，计算用的是 {cur} 的年初至今累计数（不是两期累计数相减）")
    yoy, qoq = bool(M_YOY.search(wide)), bool(M_QOQ.search(wide))
    if slot.kind == "reported":
        if qoq and not yoy and fs & YOY_FIELDS:
            out.append("正文写环比，证据字段是同比口径")
    elif slot.formula_kind == "growth" and slot.periods and slot.den_periods:
        cur = sorted(slot.periods)[-1]
        if yoy and not qoq and _minus_year(cur) not in slot.den_periods:
            out.append(f"正文写同比，分母期间 {sorted(slot.den_periods)} 不是上年同期 {_minus_year(cur)}")
        if qoq and not yoy and _prev_quarter(cur) not in slot.den_periods:
            out.append(f"正文写环比，分母期间 {sorted(slot.den_periods)} 不是上一季度 {_prev_quarter(cur)}")
    return out


def _merged_ok(fam: str, slot: Slot | None) -> bool:
    """正文科目是子项、所引字段是它的合并项目：同一条记录里子项字段缺失 / None / 等于合并值时相容（第 7 轮）。"""
    if slot is None:
        return False
    for f in slot.fields:
        comp = MERGED.get(f, {}).get(fam)
        if comp is None:
            continue
        recs = slot.recs.get(f) or []
        if recs and all(_num(r.get(comp)) is None or
                        abs(_num(r.get(comp)) - float(r[f])) <= 1e-6 * max(1.0, abs(float(r[f]))) for r in recs):
            return True
    return False


def _fam_ok(fam: str, fams: set[str], slot: Slot | None = None) -> bool:
    return fam in fams or bool(COMPAT.get(fam, set()) & fams) or _merged_ok(fam, slot)


def _item_problem(fam: str, slot: Slot) -> str | None:
    fams = {FIELD_FAMILY.get(f) for f in slot.fields} - {None}
    if not fams:
        return None
    if fam.startswith("?"):                            # 名单外的"X收入"（第 5 轮）：与任何字段都不相容
        return f"正文科目「{fam[1:]}」不在名单里，无法与所引字段 {'、'.join(slot.fields)}（{'、'.join(sorted(fams))}）对应"
    if slot.kind == "reported":
        if _fam_ok(fam, fams, slot):
            return None
        why = "（同一条记录里这个子项另有数值）" if any(fam in MERGED.get(f, {}) for f in slot.fields) else ""
        return f"正文科目「{fam}」与所引字段 {'、'.join(slot.fields)}（{'、'.join(sorted(fams))}）不符{why}"
    if _fam_ok(fam, fams, slot):
        return None
    if fam in DIFF_DEF and slot.formula_kind in ("diff", "growth"):
        want_n, want_d = DIFF_DEF[fam]                 # 字段级：少数股东损益 = n_income − n_income_attr_p
        if slot.formula_kind == "diff" and set(slot.num_fields) == want_n and set(slot.den_fields) == want_d:
            return None
        # 派生科目两期之间的变动 / 增速（"营运资金较上年同期减少…" = (流动资产 − 流动负债) − (上年流动资产 − 上年流动负债)）
        if set(slot.num_fields) == set(slot.den_fields) == want_n | want_d:
            return None
        return f"正文科目「{fam}」= {sorted(want_n)} − {sorted(want_d)}，公式是 {slot.num_fields} − {slot.den_fields}"
    if fam in RATIO_DEF:
        nf = {FIELD_FAMILY.get(f) for f in slot.num_fields} - {None}
        df = {FIELD_FAMILY.get(f) for f in slot.den_fields} - {None}
        want_n, want_d = RATIO_DEF[fam]
        if (not nf or want_n in nf) and (not df or want_d in df):
            return None
        return f"正文比率「{fam}」= {want_n}/{want_d}，公式的分子 / 分母是 {sorted(nf)}/{sorted(df)}"
    return f"正文科目「{fam}」不在计算的输入科目 {sorted(fams)} 里"


def _formula_problem(slot: Slot) -> str | None:
    if slot.formula_kind == "growth":
        nf = {FIELD_FAMILY.get(f) for f in slot.num_fields} - {None}
        df = {FIELD_FAMILY.get(f) for f in slot.den_fields} - {None}
        if nf and df and not (nf & df):
            return f"增速的分子科目 {sorted(nf)} 与分母科目 {sorted(df)} 不同"
    return None


def _assign(slots: list[Slot], toks: list[Tok]) -> list[list[tuple[Tok, float]]]:
    """每个数字只分给对得最准的那个槽位；一个槽位若有精确写出的数字（相对差 ≤ 1e-3），忽略只是四舍五入撞上的数字。"""
    cand: dict[int, tuple[int, float, float]] = {}
    for ti, t in enumerate(toks):
        for si, s in enumerate(slots):
            a = _aligns(t, s.truth, s.unit)
            if a and (ti not in cand or a[1] < cand[ti][2]):
                cand[ti] = (si, a[0], a[1])
    out: list[list[tuple[Tok, float]]] = [[] for _ in slots]
    for ti, (si, sc, d) in cand.items():
        out[si].append((toks[ti], sc, d))
    res = []
    for rows in out:
        if any(d <= 1e-3 for _, _, d in rows):
            rows = [r for r in rows if r[2] <= 1e-3]
        res.append([(t, sc) for t, sc, _ in rows])
    return res


def _unknown_item_in_clause(text: str, cs: int, pos: int, terms, periods) -> bool:
    """本分句在这个数前面有不认识的名词（≥ 3 个汉字，去掉期间写法、停用词后）且没有科目词：不往前一句借科目词。"""
    seg = list(text[cs:pos])
    for p in periods:
        for i in range(max(p.start, cs), min(p.end, pos)):
            seg[i - cs] = " "
    s = _STOP.sub("", "".join(seg))
    return len(re.findall(r"[一-鿿]", s)) >= 3 and not any(cs <= t[0] < pos for t in terms)


# 未知科目 fail-closed（U1 第 2 轮，Judge P6.1-U1 B1）：数字紧前面的名词以这些科目后缀结尾、又不是词表里的科目 → 无法与所引字段对应
ITEM_SUFFIX = (r"款项|款|费用|收益|损失|损益|资产|负债|成本|利润|总额|净额|比率|率|薪酬|工程|借款|附加|支出|公积|准备|倍数"
               # 第 3 轮（Judge 复验二 N1）：投资 / 融资 / 票据 / 股利 / 利息 / 税费 / 资本 / 股本 / 天数 / 周期
               # 第 4 轮 = U11（Judge 复验三 N2）：单字后缀"股"去掉（股东 / 股份 / 股权 / 持股 / A股 都不是科目），只认整词 库存股 / 优先股
               r"|投资|融资|票据|股利|利息|税费|资本|股本|库存股|优先股|天数|周期")


# 一段连续汉字里取到最后一个科目后缀为止（第 3 轮改为贪婪）；"按利润表计算"的"利润表"不是科目；
# 第 4 轮：后缀后面紧跟 者 / 人 / 方（投资者、融资方）或 后 / 前 / 时 / 下行 / 上行（"完成债务融资后""行业周期下行"）的不是科目名词
_NOUN_ANY = re.compile(r"[一-鿿]{0,12}(?P<suf>" + ITEM_SUFFIX + r")(?!表|者|人|方|后|前|时|下行|上行)")
# 只有后缀本身（"负债与流动性指标"里的"负债"）不算一个科目名词；这几个本身就是报表科目
BARE_ITEMS = {"股本", "股利", "利息", "库存股", "优先股"}
# 第 4 轮：后缀"利息"只在整词等于这几个时成立（"扣除利息"不是科目）
_WHOLE_WORD_SUFFIX = {"利息": {"利息", "应付利息", "应收利息"}}
# 第 4 轮：公司全称（"贵州茅台股份有限公司"）在找未知名词之前遮蔽掉
_COMPANY = re.compile(r"[一-鿿]{2,12}?(?:集团)?(?:股份有限公司|有限责任公司|有限公司)")
# 第 4 轮：以这些词开头的分句承接前一分句的主语（"盈余公积为 1 亿元，为归母净利润的 74%"）
_CONTINUATION = re.compile(r"^[#\s]*(?:约|仅|大约)?(?:为|占|是|相当于|即|系)")
_LEAD = re.compile(r"^[的对与和及按等为占较比]+")
# 跟在已知科目后面的通用度量词（"营收增长率""流动资产对流动负债的覆盖倍数"）与"购建固定资产等支出"这类续写不是另一个科目
GENERIC_METRIC = re.compile(r"^(?:同比|环比)?(?:增长率|下降率|变动率|变化率|增长|下降|完成率|占比|比率|比例|覆盖倍数|倍数|覆盖率)$")


def _masked(text: str, a: int, b: int, terms, periods, parens=(), masks=()) -> str:
    """text[a:b]，已知科目词、期间写法、已闭合的括号、公司名换成 #（位置不变）。"""
    seg = list(text[a:b])
    for spans in ([(t[0], t[1]) for t in terms], [(p.start, p.end) for p in periods],
                  [(p0, p1) for p0, p1 in parens if p1 <= b], list(masks)):
        for x0, x1 in spans:
            for i in range(max(x0, a), min(x1, b)):
                seg[i - a] = "#"
    return "".join(seg)


def _unknown_nouns(text: str, a: int, b: int, terms, periods, parens=(), masks=()) -> list[str]:
    """[a, b) 里以科目后缀结尾、又不是词表科目的名词（不与已知科目词、期间写法、公司名重叠；不在已闭合的解释括号里；
    紧跟在已知科目词后面的通用度量词不算）。"""
    if b <= a:
        return []
    s = _masked(text, a, b, terms, periods, parens, masks)
    out = []
    for m in _NOUN_ANY.finditer(s):
        st = a + m.start()
        word = m.group(0)
        prev_term_end = max([t[1] for t in terms if t[1] <= st] + [-10])
        if st - prev_term_end <= 1 and word.startswith("等"):         # 紧跟已知科目的"等…"是同一科目的续写
            continue
        core = _LEAD.sub("", word)
        if len(core) < 2 or (len(core) <= len(m.group("suf")) and core not in BARE_ITEMS) or \
                (st - prev_term_end <= 3 and GENERIC_METRIC.match(core)):
            continue
        whole = _WHOLE_WORD_SUFFIX.get(m.group("suf"))
        if whole is not None and core not in whole:
            continue
        out.append(core)
    return out


def _unknown_suffix_item(text: str, cs: int, pos: int, terms, periods, parens=(), *, start: int | None = None,
                         masks=()) -> str | None:
    """数字前面（默认从本分句里最后一个已知科目词之后算起）有以科目后缀结尾的未知名词：返回它（fail-closed 用），否则 None。"""
    known = [t for t in terms if cs <= t[0] and t[1] <= pos]
    a = start if start is not None else (known[-1][1] if known else cs)
    found = _unknown_nouns(text, a, pos, terms, periods, parens, masks)
    return found[-1] if found else None


def name_spans(text: str, names: dict[str, str] | None) -> list[tuple[int, int]]:
    """公司名的位置：names 里的简称（≥ 3 个字）与"…股份有限公司 / 有限责任公司 / 有限公司"一类全称（第 4 轮 = U11，Judge 复验三 N2）。"""
    out = [(m.start(), m.end()) for m in _COMPANY.finditer(text)]
    if names:
        n, i = len(text), 0
        while i < n:
            L = next((L for L in range(10, 2, -1) if i + L <= n and text[i:i + L] in names), 0)
            if L:
                out.append((i, i + L))
                i += L
            else:
                i += 1
    return sorted(out)


def _governing_start(text: str, sa: int, pos: int, terms, periods, parens=(), masks=()) -> int:
    """computed 的科目范围从哪里算起（第 4 轮 = U11，Judge 复验三 N1）：从数字所在分句往前，停在最近一个含科目
    （已知科目词或以科目后缀结尾的未知名词）的分句；那个分句以"为 / 占 / 是 / 相当于 / 即"承接前文时再往前带一个含科目的分句。
    前置分句里的铺垫语（"控股股东承诺不减持，""完成债务融资后，"）不进入范围。一句里都没有科目时返回句首。"""
    starts = [sa] + [i + 1 for i in range(sa, pos) if text[i] in _CLAUSE]
    for k in range(len(starts) - 1, -1, -1):
        a = starts[k]
        b = starts[k + 1] - 1 if k + 1 < len(starts) else pos
        has_item = any(a <= t[0] and t[1] <= b for t in terms) or bool(_unknown_nouns(text, a, b, terms, periods, parens, masks))
        if has_item and not _CONTINUATION.match(_masked(text, a, b, (), periods, (), ())):
            return a
    return sa


def check_claim(c: dict, claims: dict, evidence: dict, names: dict[str, str] | None = None) -> tuple[list[Problem], list[dict]]:
    """返回 (问题列表, 每个槽位的绑定结果)。只在正文明确写出且与证据冲突时记问题。"""
    if c["claim_type"] not in ("reported_fact", "computed"):
        return [], []
    text = c.get("text") or ""
    slots = slots_of(c, claims, evidence)
    toks = number_tokens(text)
    periods = period_mentions(text)
    masks = name_spans(text, names)
    terms = item_terms(text, masks)
    fields_txt = field_terms(text)
    parens = _closed_parens(text)
    subjects = subject_mentions(text, names)
    problems: list[Problem] = []
    bound: list[dict] = []
    claim_dates = set().union(*(s.periods | s.dates | s.den_periods for s in slots)) if slots else set()
    for slot, hits in zip(slots, _assign(slots, toks), strict=True):
        if slot.kind == "computed":
            fp = _formula_problem(slot)
            if fp:
                problems.append(Problem("item", fp))
        for tok, s in hits:
            row = {"text": text[tok.start:tok.end], "fields": slot.fields, "subject": sorted(slot.subjects),
                   "period": sorted(slot.periods), "unit": slot.unit}
            up = _unit_problem(tok, s, slot)
            if up:
                problems.append(Problem("unit", up))
            pre = [x for x in subjects if x[1] <= tok.start]
            if pre and slot.subjects and pre[-1][2] not in slot.subjects:
                problems.append(Problem("subject", f"正文主体 {text[pre[-1][0]:pre[-1][1]]}（{pre[-1][2]}）与证据主体 "
                                                   f"{'、'.join(sorted(slot.subjects))} 不符"))
            sa, _ = _sentence_bounds(text, tok.start)
            cs = _clause_start(text, tok.start)
            rterm, rper, ambiguous = _list_mapping(text, tok, toks, terms, periods)
            # 数字前面已经闭合的括号里的科目词（"净利润率（净利润/营业收入）49.15%"）是解释，不算这个数的科目
            before = [x for x in terms if x[1] <= tok.start]
            visible = [x for x in before if not any(p0 <= x[0] and x[1] <= p1 <= tok.start for p0, p1 in parens)] or before
            # ——科目——
            # 计算类的科目范围：数字所在分句往前到最近一个含科目的分句（第 4 轮 = U11；第 3 轮是整句，前置分句的铺垫语会误拒）
            ga = _governing_start(text, sa, tok.start, terms, periods, parens, masks) if slot.kind == "computed" else cs
            if rterm is not None:
                unk = None
            elif slot.kind == "computed":       # 计算类：范围里这个数前面任何一个未知科目都不行（"盈余公积为归母净利润的 74%"）
                unk = _unknown_suffix_item(text, ga, tok.start, terms, periods, parens, start=ga, masks=masks)
            else:
                unk = _unknown_suffix_item(text, cs, tok.start, terms, periods, parens, masks=masks)
                # 第 5 轮 = U13（Judge P6.1-U11 N2）：本分句没有任何科目线索（已知科目词、字段名、未知名词）时，
                # 与 computed 一样往前找最近一个含科目的分句（"合同履约成本显著增加，公司称与渠道建设有关，达 907.03 亿元"）
                if unk is None and not any(cs <= t[0] < tok.start for t in terms) and \
                        not any(cs <= x[0] < tok.start for x in fields_txt):
                    g = _governing_start(text, sa, tok.start, terms, periods, parens, masks)
                    if g < cs:
                        unk = _unknown_suffix_item(text, g, tok.start, terms, periods, parens, masks=masks)
            if unk and not (slot.kind == "computed" and slot.partial):
                problems.append(Problem("item", f"正文科目「{unk}」不在词表里，无法与所引字段 {'、'.join(slot.fields) or '—'} 对应"))
            if slot.kind == "computed":
                sent_terms = [t for t in terms if ga <= t[0] and t[1] <= tok.start]
                # 第 5 轮 = U13（Judge P6.1-U11 N3）：已闭合括号里的科目词是解释（"归母净利润（含政府补助）同比下降"），与 reported 的 visible 同样过滤
                sent_terms = [t for t in sent_terms if not any(p0 <= t[0] and t[1] <= p1 <= tok.start for p0, p1 in parens)] or sent_terms
                if not slot.partial:
                    # 计算类：本句里这个数前面的每个科目词都要与分子 / 分母的某个科目相容（"货币资金为归母净利润的 1.62 倍"）
                    for x in sent_terms:
                        ip = _item_problem(x[3], slot)
                        if ip:
                            problems.append(Problem("item", f"{x[2]}：{ip}"))
                    rp = _ratio_pair_problem(text, tok, sent_terms, slot)
                    if rp:
                        problems.append(Problem("item", rp))
                term = rterm or next((x for x in reversed(visible)), None)
            else:
                # 本分句没有中文科目词、但写了字段名（"同期 free_cashflow 为 …"）：字段名当科目线索（第 3 轮 N3）
                fterm = None if any(cs <= t[0] < tok.start for t in terms) else \
                    next((x for x in reversed(fields_txt) if cs <= x[0] and x[1] <= tok.start), None)
                if rterm is not None:
                    term = rterm
                elif fterm is not None and not unk:
                    term = fterm
                elif unk or _unknown_item_in_clause(text, cs, tok.start, terms, periods):
                    term = None
                else:
                    term = next((x for x in reversed(visible)), None)
                if term is not None:
                    if ambiguous and rterm is None:
                        fams = {x[3] for x in terms if sa <= x[0] < tok.start} or {term[3]}
                        if not any(_item_problem(f, slot) is None for f in fams):
                            problems.append(Problem("item", f"{term[2]}：{_item_problem(term[3], slot)}"))
                    else:
                        ip = _item_problem(term[3], slot)
                        if ip:
                            problems.append(Problem("item", f"{term[2]}：{ip}"))
            if term is not None:
                row["item_text"] = term[2]
            # ——期间——
            per = rper or next((p for p in reversed(periods) if p.end <= tok.start), None)
            if per is not None:
                ok = _period_ok(per, slot, periods, text)
                if ok is False and per.kind == "date" and per.value in claim_dates:
                    ok = True                    # 披露日 / 公告日写在同一条声明引用的另一条记录上
                if ok is False and ambiguous:
                    ok = any(_period_ok(p, slot, periods, text) for p in periods if p.kind != "rel")
                if ok is False:
                    problems.append(Problem("period", f"正文期间「{per.text}」与证据期间 "
                                                      f"{'、'.join(sorted(slot.periods)) or '、'.join(sorted(slot.dates))} 不符"))
                row["period_text"] = per.text
            # ——口径——
            prev_end = max([t.end for t in toks if t.end <= tok.start] + [cs])     # 从上一个数之后算起，不借上一个数的修饰词
            lo = max(cs, prev_end)
            local = text[lo:tok.start]
            if term is not None and term[0] < lo:
                local = text[max(term[0] - 8, sa):term[1]] + local
            wide = text[sa:tok.start]
            if per is not None and per.start < sa:
                wide = text[per.start:per.end] + wide
            for sp in _scope_problems(local, wide, slot, per.value if per is not None and per.kind == "report" else None,
                                      per.text if per is not None else None):
                problems.append(Problem("scope", sp))
            bound.append(row)
    if slots:
        problems += _claim_level(c, text, slots, periods, claim_dates, toks)
    seen, uniq = set(), []
    for p in problems:
        if (p.kind, p.msg) not in seen:
            seen.add((p.kind, p.msg))
            uniq.append(p)
    return uniq, bound


def _governs(m: Mention, text: str, periods: list[Mention], toks: list[Tok]) -> bool:
    """这个期间写法后面、同一分句里、下一个期间写法之前有数字：它是在给数字定期间（"与 2025 年 12 月各周持平"不算）。"""
    ends = [i for ch in _CLAUSE if (i := text.find(ch, m.end)) >= 0]
    stop = min(ends + [len(text)] + [p.start for p in periods if p.start >= m.end])
    return any(m.end <= t.start < stop for t in toks)


def _ratio_pair_problem(text: str, tok: Tok, sent_terms, slot: Slot) -> str | None:
    """"A 为 B 的 x 倍 / x%""A 与 B 之比"：A 绑定分子、B 绑定分母。"""
    if slot.formula_kind != "ratio" or len(sent_terms) < 2:
        return None
    t1, t2 = sent_terms[-2], sent_terms[-1]
    if not re.search(r"(为|是|相当于|与|占|对)", text[t1[1]:t2[0]]) or t2[0] - t1[1] > 10:
        return None
    if not re.match(r"^[\s\d.,，亿万元约（）()]*(的|之比|比值|覆盖|倍数|比例|比)", text[t2[1]:tok.start]):
        return None
    nf = {FIELD_FAMILY.get(f) for f in slot.num_fields} - {None}
    df = {FIELD_FAMILY.get(f) for f in slot.den_fields} - {None}
    if nf and not _fam_ok(t1[3], nf):
        return f"「{t1[2]}…{t2[2]}」：分子应是 {t1[3]}，公式分子是 {sorted(nf)}"
    if df and not _fam_ok(t2[3], df):
        return f"「{t1[2]}…{t2[2]}」：分母应是 {t2[3]}，公式分母是 {sorted(df)}"
    return None


def _claim_level(c: dict, text: str, slots: list[Slot], periods: list[Mention], claim_dates: set[str],
                 toks: list[Tok]) -> list[Problem]:
    out: list[Problem] = []
    all_subj = set().union(*(s.subjects for s in slots))
    tables = set().union(*(s.tables for s in slots))
    # 正文里给数字定期间的每个报告期 / 日期，都要能在这条声明引用的记录里找到
    # （"截至 / as_of"后面的查询日期、"20250101-20250930"区间的起点除外）
    if claim_dates:
        for m in periods:
            if m.kind not in ("report", "date") or not _governs(m, text, periods, toks):
                continue
            if re.search(r"(截至|截止|as_of|as of)\s*[（(]?\s*$", text[max(0, m.start - 8):m.start]):
                continue
            if m.kind == "date" and m.value[4:] == "0101":
                continue
            if m.value not in claim_dates:
                out.append(Problem("period", f"正文期间「{m.text}」在引用的记录里找不到"))
    if M_PARENTCO.search(text) and tables & STATEMENT_TABLES:
        out.append(Problem("scope", "正文写母公司报表口径，证据是合并报表"))
    # 多期比较的同比 / 环比：引用的几期之间的间隔要对得上
    pers = sorted(set().union(*(s.periods for s in slots)))
    if len(pers) >= 2 and all(s.kind == "reported" for s in slots):
        yoy, qoq = bool(M_YOY.search(text)), bool(M_QOQ.search(text))
        pairs = [(a, b) for i, a in enumerate(pers) for b in pers[i + 1:]]
        has_y = any(_minus_year(b) == a for a, b in pairs)
        has_q = any(_prev_quarter(b) == a for a, b in pairs)
        if qoq and not yoy and has_y and not has_q:
            out.append(Problem("scope", f"正文写环比，引用的两期 {pers} 相隔一年（同比）"))
        if yoy and not qoq and has_q and not has_y:
            out.append(Problem("scope", f"正文写同比，引用的两期 {pers} 是相邻季度（环比）"))
    if c.get("subject") and all_subj and str(c["subject"]).strip().upper() not in all_subj:
        out.append(Problem("subject", f"声明的 subject {c['subject']} 与证据主体 {'、'.join(sorted(all_subj))} 不符"))
    dp = _ymd(c.get("period"))
    if c.get("period") and dp and claim_dates and dp not in claim_dates:
        out.append(Problem("period", f"声明的 period {c['period']} 与证据日期不符"))
    if c.get("scope"):
        for sp in _scope_problems(str(c["scope"]), str(c["scope"]), slots[0], None):
            out.append(Problem("scope", "声明的 scope：" + sp))
    return out
