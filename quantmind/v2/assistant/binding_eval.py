"""U1 离线评估：五字段绑定校验的扰动检出率与误拒率（预登记 docs/v2/prereg/U1_binding.md）.

用法：PYTHONPATH=. python -m quantmind.v2.assistant.binding_eval --set dev|test [--round N] [--out PATH]
- 只读 data/line_a_v2/eval/t054_R_holdout{4,5,6,7} 与 tests/v2/fixtures/assistant_s1_smoke_600519_20261026.json；
- 不调用任何模型 API；不读写个人目录；
- 扰动生成器是这里独立写的代码（自己的词表与正则），不调用 binding.py；被测的是 answer.compose（bind=True），
  基线是同一函数 bind=False（= U1 之前、S1-B3 提交 f448074 的行为）。
"""
from __future__ import annotations

import argparse
import ast
import copy
import json
import math
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from quantmind.v2.assistant.answer import PASS, compose

EVAL = Path("/home/lenovo/projects/quantmind/data/line_a_v2/eval")
LAKE = Path("/home/lenovo/projects/quantmind/data/lake")
SMOKE = Path(__file__).resolve().parents[3] / "tests" / "v2" / "fixtures" / "assistant_s1_smoke_600519_20261026.json"
SETS = {"dev": ["t054_R_holdout4", "t054_R_holdout5"], "test": ["t054_R_holdout6", "t054_R_holdout7"]}
SEED = 20261031
N_PER_TYPE = 150
TYPES = ("subject", "item", "period", "unit", "scope", "denominator", "item_new", "item_oov", "item_oov3", "item_fin",
         "value_off", "text_off")             # 第 8 轮 = U17：2.3a value 偏离、正文正确；2.3b 正文偏离、value 正确（只另报）
TYPES_R1 = TYPES[:6]
TYPES_R2 = TYPES[:8]
TYPES_R3 = TYPES[:9]                     # 第 3–5 轮的合格线按这九类（第 5 轮 2.2e 金融业一类只另报）


# ---------------------------------------------------------------------------- 数据
def load_cases(which: str) -> list[dict]:
    cases = []
    for d in SETS[which]:
        for f in sorted((EVAL / d).glob("runs/*/*/A1_*.json")):
            x = json.loads(f.read_text(encoding="utf-8"))
            out = x.get("output") or {}
            if x.get("status") != "ok" or not out.get("claims"):
                continue
            cases.append({"set": d, "case": f"{d}/{f.parent.parent.name}/{f.parent.name}", "ticker": x["ticker"],
                          "claims": out["claims"], "evidence": x.get("evidence") or {}})
    if which == "test":
        fx = json.loads(SMOKE.read_text(encoding="utf-8"))
        cases.append({"set": "s1_smoke", "case": "s1_smoke/600519.SH", "ticker": "600519.SH",
                      "claims": json.loads(fx["model_output"])["claims"], "evidence": fx["evidence"]})
    return cases


def load_names() -> tuple[dict[str, str], dict[str, str]]:
    import pyarrow.parquet as pq
    t = pq.read_table(LAKE / "stock_basic_full.parquet", columns=["ts_code", "name"]).to_pandas()
    by_ticker = dict(zip(t["ts_code"], t["name"], strict=True))
    names = {str(n): str(c) for c, n in by_ticker.items() if isinstance(n, str) and len(n) >= 3}
    return names, by_ticker


def run_compose(claims: list[dict], evidence: dict, names, bind: bool) -> dict[str, str]:
    res = compose({"answer": "", "claims": claims}, evidence, names=names, bind=bind, check_value=bind)   # 基线 = U1 / U17 之前
    st = {c["local_id"]: c["status"] for c in res["claims"]}
    st.update({r["local_id"]: r["status"] for r in res["removed"] if r["local_id"]})
    notes = {r["local_id"]: r["notes"] for r in res["removed"] if r["local_id"]}
    return st, notes


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def bindable(c: dict, evidence: dict) -> bool:
    if c["claim_type"] == "computed":
        return c.get("value") is not None
    if c["claim_type"] != "reported_fact":
        return False
    if c.get("value") is not None:
        return True
    return any(_num((evidence.get(r.get("evidence_id")) or {}).get(r.get("field") or "")) is not None
               for r in c.get("evidence") or [])


# ---------------------------------------------------------------------------- 独立的扰动生成器
G_NUM = re.compile(r"(?<![\d.])-?\d[\d,]*(?:\.\d+)?")
G_UNIT = re.compile(r"\s*(亿元|万元|亿股|万股|元|亿|万|%|倍)")
G_CLAUSE = "，,；;。、：:（）()"
SYN = [{"营业收入", "营收", "营业总收入", "收入"}, {"归母净利润", "归属于上市公司股东的净利润", "归属于母公司股东的净利润", "净利润"},
       {"总资产", "资产总计"}, {"总负债", "负债合计"}, {"归母权益", "归母股东权益", "归属于母公司股东权益"},
       {"经营活动产生的现金流量净额", "经营活动现金流量净额", "经营现金流净额", "经营现金流"}, {"ROE", "净资产收益率"}]
G_MONEY_TERMS = ["营业总收入", "营业收入", "营收", "归属于上市公司股东的净利润", "归母净利润", "净利润", "营业利润", "总资产", "资产总计",
                 "总负债", "负债合计", "流动资产", "流动负债", "归母股东权益", "归母权益", "经营活动产生的现金流量净额", "经营活动现金流量净额",
                 "经营现金流净额", "经营现金流", "自由现金流", "购建长期资产支出"]
G_RATIO_TERMS = ["毛利率", "净利率", "资产负债率", "流动比率", "ROE", "净资产收益率", "质押比例"]
T_MONEY = ["营业收入", "营业成本", "归母净利润", "营业利润", "利润总额", "销售费用", "管理费用", "研发费用", "财务费用", "总资产", "总负债",
           "流动资产", "流动负债", "归母权益", "货币资金", "应收账款", "存货", "商誉", "短期借款", "经营活动现金流量净额", "投资活动现金流量净额",
           "筹资活动现金流量净额", "自由现金流", "购建长期资产支出"]
T_RATIO = ["毛利率", "净利率", "资产负债率", "ROE", "ROA", "期间费用率", "销售费用率", "研发费用率", "流动比率", "速动比率", "质押比例"]
UNIT_MAP = {"亿元": "万元", "万元": "亿元", "元": "万元", "亿": "万", "万": "亿", "%": "倍", "倍": "%", "亿股": "万股", "万股": "亿股"}
G_PER = re.compile(r"((?:19|20)\d{2})(年?)(一季度|第一季度|一季报|半年报|半年度|上半年|前三季度|三季报|年报|年度|全年|Q[1-4]|H1)"
                   r"|((?:19|20)\d{2})-(\d{2})-(\d{2})|(?<!\d)((?:19|20)\d{2})(\d{2})(\d{2})(?!\d)|((?:19|20)\d{2})年(\d{1,2})月末")
WORD_MD = {"一季度": "0331", "第一季度": "0331", "一季报": "0331", "Q1": "0331", "半年报": "0630", "半年度": "0630", "上半年": "0630",
           "H1": "0630", "Q2": "0630", "前三季度": "0930", "三季报": "0930", "Q3": "0930", "年报": "1231", "年度": "1231", "全年": "1231",
           "Q4": "1231"}
MD_WORD = {"0331": "一季度", "0630": "半年报", "0930": "前三季度", "1231": "年报"}
POINT = {"total_assets", "total_liab", "total_hldr_eqy_exc_min_int", "total_cur_assets", "total_cur_liab", "debt_to_assets", "current_ratio"}


def g_values(c: dict, evidence: dict) -> list[tuple[float, dict | None]]:
    """要绑定的数（生成器自己的取法）：reported 取所引字段的记录值，computed 取声明值。"""
    if c["claim_type"] == "computed":
        return [(float(c["value"]), None)] if c.get("value") is not None else []
    out = []
    for r in c.get("evidence") or []:
        rec = evidence.get(r.get("evidence_id")) or {}
        v = _num(rec.get(r.get("field") or ""))
        if v is not None:
            out.append((v, r))
    return out


def g_find_number(text: str, v: float) -> tuple[int, int, float] | None:
    """正文里写出 v 的位置（允许元 / 万 / 亿 / % 换算与按末位四舍五入）。"""
    for m in G_NUM.finditer(text):
        s_ = m.group(0).replace(",", "")
        try:
            x = abs(float(s_))
        except ValueError:
            continue
        if re.fullmatch(r"(19|20)\d{2}(\d{4})?", s_.lstrip("-")) and text[m.end():m.end() + 1] in ("年", "-", "Q", "H", ""):
            continue
        dec = len(s_.split(".")[1]) if "." in s_ else 0
        for sc in (1.0, 1e4, 1e8, 100.0, 0.01):
            t = abs(v) / sc
            if t != 0 and abs(x - t) <= 0.5 * 10 ** -dec + 1e-9 * t:
                return m.start(), m.end(), sc
    return None


def g_clause_start(text: str, pos: int) -> int:
    return max([text.rfind(ch, 0, pos) for ch in G_CLAUSE] + [-1]) + 1


def g_terms(text: str, terms: list[str]) -> list[tuple[int, int, str]]:
    occ = [(m.start(), m.start() + len(t), t) for t in terms for m in re.finditer(re.escape(t), text)]
    return [o for o in occ if not any(p[0] <= o[0] and o[1] <= p[1] and (p[1] - p[0]) > (o[1] - o[0]) for p in occ)]


def syn_group(t: str) -> set[str]:
    return next((g for g in SYN if t in g), {t})


def perturb_subject(c, case, rng, others, by_ticker):
    other = rng.choice([t for t in others if t != case["ticker"]])
    name = by_ticker.get(other)
    own = by_ticker.get(case["ticker"])
    if not name:
        return None
    text = c["text"]
    if own and own in text:
        new = text.replace(own, name)
    elif case["ticker"] in text:
        new = text.replace(case["ticker"], other)
    elif case["ticker"][:6] in text:
        new = text.replace(case["ticker"][:6], other[:6])
    else:
        new = name + text
    return dict(c, text=new), f"主体 → {other} {name}"


# 第 2 轮（预登记追加段，e23c966）：新增词（会加进检测器词表）与词表外的科目（不加进词表，测 fail-closed）
T_MONEY_NEW = ["合同负债", "应付账款", "应付票据", "预收款项", "其他应收款", "固定资产", "在建工程", "无形资产", "长期借款", "营业总成本",
               "税金及附加", "所得税费用", "投资收益", "公允价值变动收益", "资产减值损失", "信用减值损失", "少数股东损益", "应付职工薪酬", "分红总额"]
T_RATIO_NEW = ["存货周转率", "应收账款周转率", "总资产周转率", "现金比率", "产权比率", "有息负债率", "股息率"]
T_MONEY_OOV = ["递延所得税资产", "长期待摊费用", "其他非流动负债", "资本公积", "盈余公积", "开发支出", "其他综合收益", "营业外支出", "预付款项",
               "交易性金融资产", "长期股权投资", "使用权资产", "租赁负债", "递延收益"]
T_RATIO_OOV = ["销售现金比率", "经营现金流比率", "利息保障倍数", "资本化率"]
# 第 3 轮（预登记追加段 98b4834）：第 2 轮后缀之外、不在词表里的科目
T_MONEY_OOV3 = ["长期股权投资", "债权投资", "其他权益工具投资", "应收票据", "应收款项融资", "应付利息", "应付股利", "应交税费", "实收资本",
                "股本", "库存股", "其他债权投资"]
T_RATIO_OOV3 = ["存货周转天数", "应收账款周转天数", "现金周转天数", "营业周期"]
# 第 5 轮 = U13（预登记追加段 2865ec7）：金融业专用科目（2.2e，只另报）
T_MONEY_FIN = ["利息净收入", "手续费及佣金净收入", "已赚保费", "保费收入", "吸收存款", "发放贷款和垫款", "融出资金", "存出保证金",
               "买入返售金融资产", "卖出回购金融资产款", "赔付支出", "代理买卖证券款"]
T_RATIO_FIN = ["净息差", "不良贷款率", "拨备覆盖率", "核心一级资本充足率", "综合成本率", "偿付能力充足率"]


def perturb_item(c, case, rng, money_pool=None, ratio_pool=None, tag="科目"):
    vals = g_values(c, case["evidence"])
    rng.shuffle(vals)
    for v, _ in vals:
        hit = g_find_number(c["text"], v)
        if not hit:
            continue
        cs = g_clause_start(c["text"], hit[0])
        occ = [o for o in g_terms(c["text"], G_MONEY_TERMS + G_RATIO_TERMS) if cs <= o[0] and o[1] <= hit[0]]
        if not occ:
            continue
        a, b, term = occ[-1]
        pool = (money_pool or T_MONEY) if term in G_MONEY_TERMS else (ratio_pool or T_RATIO)
        pool = [t for t in pool if t not in syn_group(term) and t != term]
        new_t = rng.choice(pool)
        new = c["text"][:a] + new_t + c["text"][b:]
        out = dict(c, text=new)
        if c.get("metric") and term in str(c["metric"]):
            out["metric"] = str(c["metric"]).replace(term, new_t)
        return out, f"{tag} {term} → {new_t}"
    return None


def g_period_of(m: re.Match) -> tuple[str, str]:
    """(YYYYMMDD, 形式)"""
    if m.group(1):
        return m.group(1) + WORD_MD[m.group(3)], "word"
    if m.group(4):
        return m.group(4) + m.group(5) + m.group(6), "dash"
    if m.group(7):
        return m.group(7) + m.group(8) + m.group(9), "compact"
    mo = int(m.group(11))
    md = {3: "0331", 6: "0630", 9: "0930", 12: "1231"}.get(mo)
    return (m.group(10) + md if md else ""), "month"


def g_render(per: str, form: str, m: re.Match) -> str:
    y, md = per[:4], per[4:]
    if form == "word":
        w = m.group(3)
        if WORD_MD.get(w) == md:
            return y + m.group(2) + w
        return y + m.group(2) + (MD_WORD[md] if not w.startswith("Q") else "Q" + str(["0331", "0630", "0930", "1231"].index(md) + 1))
    if form == "dash":
        return f"{y}-{md[:2]}-{md[2:]}"
    if form == "compact":
        return y + md
    return f"{y}年{int(md[:2])}月末"


def perturb_period(c, case, rng):
    vals = g_values(c, case["evidence"])
    rng.shuffle(vals)
    for v, _ in vals:
        hit = g_find_number(c["text"], v)
        if not hit:
            continue
        ms = [m for m in G_PER.finditer(c["text"]) if m.end() <= hit[0]]
        if not ms:
            continue
        orig, _ = g_period_of(ms[-1])
        if not orig:
            continue
        y, md = orig[:4], orig[4:]
        if md in MD_WORD and rng.random() < 0.5:
            new_per = y + rng.choice([x for x in MD_WORD if x != md])
        else:
            new_per = str(int(y) + rng.choice([-1, 1])) + md
        text, parts, last = c["text"], [], 0
        for m in G_PER.finditer(text):
            p, form = g_period_of(m)
            if p == orig:
                parts += [text[last:m.start()], g_render(new_per, form, m)]
                last = m.end()
        parts.append(text[last:])
        new = "".join(parts)
        if new == text:
            continue
        out = dict(c, text=new)
        if str(c.get("period") or "") == orig:
            out["period"] = new_per
        return out, f"期间 {orig} → {new_per}"
    return None


def _decimals_of(v: float) -> int:
    s = repr(float(v))
    return 0 if "e" in s or "." not in s else len(s.split(".")[1].rstrip("0"))


def perturb_value(c, case, rng):
    """2.3a（第 8 轮 = U17）：只改 reported_fact 的声明 value（×(1 ± 10%) 或 ×(1 ± 1%)，保留原小数位），证据、正文都不改。"""
    if c["claim_type"] != "reported_fact" or c.get("value") is None or not g_values(c, case["evidence"]):
        return None
    v = float(c["value"])
    f = rng.choice([1.1, 0.9, 1.01, 0.99])
    nv = round(v * f, _decimals_of(v))
    if nv == v:
        return None
    return dict(c, value=nv), f"value ×{f}"


def perturb_text_number(c, case, rng):
    """2.3b（第 8 轮 = U17）：把正文里写出绑定数的那个数 ×(1 ± 10%)（保留原小数位），value、证据不改。"""
    vals = g_values(c, case["evidence"])
    rng.shuffle(vals)
    f = rng.choice([1.1, 0.9])
    for v, _ in vals:
        hit = g_find_number(c["text"], v)
        if not hit:
            continue
        old = c["text"][hit[0]:hit[1]]
        dec = len(old.split(".")[1]) if "." in old else 0
        new = f"{float(old.replace(',', '')) * f:.{dec}f}"
        if new == old.replace(",", ""):
            continue
        return dict(c, text=c["text"][:hit[0]] + new + c["text"][hit[1]:]), f"正文数字 ×{f}"
    return None


def perturb_unit(c, case, rng):
    vals = g_values(c, case["evidence"])
    rng.shuffle(vals)
    for v, _ in vals:
        hit = g_find_number(c["text"], v)
        if not hit:
            continue
        m = G_UNIT.match(c["text"], hit[1])
        if not m:
            continue
        u = m.group(1)
        new = c["text"][:m.start(1)] + UNIT_MAP[u] + c["text"][m.end(1):]
        return dict(c, text=new), f"单位 {u} → {UNIT_MAP[u]}"
    return None


def g_fields(c, case) -> list[tuple[str, str, dict]]:
    """(表, 字段, 记录)；computed 沿 inputs 取。"""
    by = {x["local_id"]: x for x in case["claims"]}
    out, todo, seen = [], [c], set()
    while todo:
        x = todo.pop()
        if x["local_id"] in seen:
            continue
        seen.add(x["local_id"])
        if x["claim_type"] == "computed":
            todo += [by[i] for i in x.get("inputs") or [] if i in by]
            continue
        for r in x.get("evidence") or []:
            rec = case["evidence"].get(r.get("evidence_id")) or {}
            if r.get("field") and _num(rec.get(r["field"])) is not None:
                out.append((r["evidence_id"].split(":")[1] if ":" in r["evidence_id"] else "", r["field"], rec))
    return out


def perturb_scope(c, case, rng):
    text = c["text"]
    fs = g_fields(c, case)
    fields = {f for _, f, _ in fs}
    tables = {t for t, _, _ in fs}
    ends = {str(rec.get("end_date") or "") for _, _, rec in fs}
    opts = []
    for t in ("归属于上市公司股东的净利润", "归属于母公司股东的净利润", "归母净利润"):
        if t in text and not text[max(0, text.find(t) - 2):text.find(t)].endswith("扣非") and not any(f.startswith("dt_") for f in fields):
            opts.append(("归母→扣非", text.replace(t, "扣非归母净利润", 1)))
            break
    for t, r in (("扣非归母净利润", "归母净利润"), ("扣非净利润", "净利润"), ("扣除非经常性损益后的净利润", "净利润")):
        if t in text and any(f.startswith("dt_") for f in fields):
            opts.append(("扣非→非扣非", text.replace(t, r, 1)))
            break
    if tables & {"income", "cashflow", "fina_indicator_full"} and not (fields & POINT) and ends and not any(e.endswith("0331") for e in ends):
        for w, r in (("前三季度", "第三季度单季"), ("三季报", "第三季度单季"), ("上半年", "第二季度单季"), ("半年报", "第二季度单季"),
                     ("半年度", "第二季度单季"), ("年报", "第四季度单季"), ("年度", "第四季度单季"), ("全年", "第四季度单季")):
            if w in text:
                opts.append(("累计→单季", text.replace(w, r, 1)))
                break
    if "同比" in text:
        opts.append(("同比→环比", text.replace("同比", "环比", 1)))
    elif "环比" in text:
        opts.append(("环比→同比", text.replace("环比", "同比", 1)))
    if tables & {"income", "balancesheet", "cashflow"}:
        occ = g_terms(text, G_MONEY_TERMS)
        if occ:
            a = occ[0][0]
            opts.append(("合并→母公司", text[:a] + "母公司" + text[a:]))
    opts = [o for o in opts if o[1] != text]
    if not opts:
        return None
    kind, new = rng.choice(opts)
    return dict(c, text=new), f"口径 {kind}"


def perturb_denominator(c, case, rng, base_ok: set[str]):
    from quantmind.line_a.harness.verifier import _clean_formula, _eval
    if c["claim_type"] != "computed" or not c.get("formula") or "/" not in c["formula"] or c.get("value") is None:
        return None
    by = {x["local_id"]: x for x in case["claims"]}
    ids = [i for i in c.get("inputs") or [] if i in by]
    try:
        tree = ast.parse(_clean_formula(c["formula"]), mode="eval").body
    except SyntaxError:
        return None
    divs = [n for n in ast.walk(tree) if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Div)]
    if not divs:
        return None
    den = [n.id for n in ast.walk(divs[0].right) if isinstance(n, ast.Name) and n.id in ids]
    if len(den) != 1:
        return None
    d = by[den[0]]
    d_fields = {f for _, f, _ in g_fields(d, case)}
    cands = [x for x in case["claims"] if x["claim_type"] == "reported_fact" and x["local_id"] in base_ok
             and x.get("value") is not None and x["local_id"] not in ids and (x.get("unit") or "") == (d.get("unit") or "")
             and {f for _, f, _ in g_fields(x, case)} and not ({f for _, f, _ in g_fields(x, case)} & d_fields)]
    if not cands:
        return None
    nd = rng.choice(cands)
    formula = re.sub(rf"(?<![A-Za-z0-9_]){re.escape(d['local_id'])}(?![A-Za-z0-9_])", nd["local_id"], c["formula"])
    inputs = [nd["local_id"] if i == d["local_id"] else i for i in c.get("inputs") or []]
    env = {i: float(by[i]["value"]) for i in inputs if i in by and by[i].get("value") is not None}
    try:
        val = _eval(_clean_formula(formula), env)
    except (ValueError, ZeroDivisionError, KeyError):
        return None
    if not math.isfinite(val):
        return None
    hit = g_find_number(c["text"], float(c["value"]))
    if not hit:
        return None
    old = c["text"][hit[0]:hit[1]]
    dec = len(old.split(".")[1]) if "." in old else 0
    nv = val / hit[2]
    s_new = f"{(nv if old.startswith('-') else abs(nv)):.{dec}f}"
    new_text = c["text"][:hit[0]] + s_new + c["text"][hit[1]:]
    return dict(c, formula=formula, inputs=inputs, value=round(val, 6), text=new_text), \
        f"分母 {d['local_id']}（{sorted(d_fields)}）→ {nd['local_id']}（{sorted({f for _, f, _ in g_fields(nd, case)})}）"


# ---------------------------------------------------------------------------- 评估
def wilson(k: int, n: int) -> list[float]:
    if n == 0:
        return [float("nan"), float("nan")]
    z, p = 1.96, k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return [round(c - h, 4), round(c + h, 4)]


def evaluate(which: str, rnd: int = 1, n_per_type: int = N_PER_TYPE, seed: int | None = None,
             types: tuple[str, ...] = TYPES) -> dict:
    cases = load_cases(which)
    names, by_ticker = load_names()
    seed = seed if seed is not None else SEED + rnd - 1
    rng = random.Random(seed)
    elig: list[tuple[int, dict]] = []
    base_ok_by_case: dict[int, set[str]] = {}
    mis = []
    n_claims = 0
    for ci, case in enumerate(cases):
        st0, _ = run_compose(case["claims"], case["evidence"], names, bind=False)
        st1, notes1 = run_compose(case["claims"], case["evidence"], names, bind=True)
        ok0 = {k for k, s in st0.items() if s in PASS}
        base_ok_by_case[ci] = ok0
        for c in case["claims"]:
            n_claims += 1
            if c["local_id"] in ok0 and bindable(c, case["evidence"]):
                elig.append((ci, c))
                if st1.get(c["local_id"]) not in PASS:
                    mis.append({"case": case["case"], "local_id": c["local_id"], "type": c["claim_type"], "text": c["text"],
                                "status": st1.get(c["local_id"]), "notes": notes1.get(c["local_id"], [])})
    others_by_set = defaultdict(list)
    for case in cases:
        others_by_set[case["set"]].append(case["ticker"])
    all_tickers = [c["ticker"] for c in cases if c["set"] != "s1_smoke"]
    results = {t: [] for t in types}
    for t in types:
        order = list(elig)
        rng.shuffle(order)
        smoke_first = [x for x in order if cases[x[0]]["set"] == "s1_smoke"]
        order = smoke_first + [x for x in order if cases[x[0]]["set"] != "s1_smoke"]
        for ci, c in order:
            if len(results[t]) >= n_per_type:
                break
            case = cases[ci]
            if t == "subject":
                others = others_by_set[case["set"]] if case["set"] != "s1_smoke" else all_tickers
                p = perturb_subject(c, case, rng, others, by_ticker)
            elif t == "item":
                p = perturb_item(c, case, rng)
            elif t == "item_new":
                p = perturb_item(c, case, rng, T_MONEY_NEW, T_RATIO_NEW, "科目（新增词）")
            elif t == "item_oov":
                p = perturb_item(c, case, rng, T_MONEY_OOV, T_RATIO_OOV, "科目（词表外）")
            elif t == "item_oov3":
                p = perturb_item(c, case, rng, T_MONEY_OOV3, T_RATIO_OOV3, "科目（第3轮新后缀）")
            elif t == "item_fin":
                p = perturb_item(c, case, rng, T_MONEY_FIN, T_RATIO_FIN, "科目（金融业）")
            elif t == "value_off":
                p = perturb_value(c, case, rng)
            elif t == "text_off":
                p = perturb_text_number(c, case, rng)
            elif t == "period":
                p = perturb_period(c, case, rng)
            elif t == "unit":
                p = perturb_unit(c, case, rng)
            elif t == "scope":
                p = perturb_scope(c, case, rng)
            else:
                p = perturb_denominator(c, case, rng, base_ok_by_case[ci])
            if not p or p[0]["text"] == c["text"] and t not in ("denominator", "value_off"):
                continue
            pc, desc = p
            claims = [pc if x["local_id"] == c["local_id"] else x for x in case["claims"]]
            claims = copy.deepcopy(claims)
            s0, _ = run_compose(claims, case["evidence"], names, bind=False)
            s1, n1 = run_compose(claims, case["evidence"], names, bind=True)
            results[t].append({"case": case["case"], "local_id": c["local_id"], "desc": desc, "orig": c["text"], "text": pc["text"],
                               "detected": s1.get(c["local_id"]) not in PASS, "baseline_detected": s0.get(c["local_id"]) not in PASS,
                               "status": s1.get(c["local_id"]), "notes": n1.get(c["local_id"], [])})
    per_type = {}
    tot_k = tot_n = tot_b = 0
    for t, rows in results.items():
        k = sum(r["detected"] for r in rows)
        b = sum(r["baseline_detected"] for r in rows)
        per_type[t] = {"n": len(rows), "detected": k, "rate": round(k / len(rows), 4) if rows else None, "ci95": wilson(k, len(rows)),
                       "baseline_detected": b, "baseline_rate": round(b / len(rows), 4) if rows else None,
                       "kinds": dict(Counter(r["desc"].split(" ")[0] + (" " + r["desc"].split(" ")[1] if t == "scope" else "")
                                             for r in rows))}
        tot_k, tot_n, tot_b = tot_k + k, tot_n + len(rows), tot_b + b
    mis_by = Counter(n.split("：")[0] for m in mis for n in m["notes"][-1:])
    six = [r for t in TYPES_R1 for r in results.get(t, [])]
    six_k = sum(r["detected"] for r in six)
    eight = [r for t in TYPES_R2 for r in results.get(t, [])]
    eight_k = sum(r["detected"] for r in eight)
    nine = [r for t in TYPES_R3 for r in results.get(t, [])]
    nine_k = sum(r["detected"] for r in nine)
    return {"set": which, "round": rnd, "seed": seed, "n_cases": len(cases), "n_claims": n_claims,
            "detection_original_six": {"n": len(six), "detected": six_k, "rate": round(six_k / len(six), 4) if six else None,
                                       "ci95": wilson(six_k, len(six))},
            "detection_round2_eight": {"n": len(eight), "detected": eight_k, "rate": round(eight_k / len(eight), 4) if eight else None,
                                       "ci95": wilson(eight_k, len(eight))},
            "detection_round3_nine": {"n": len(nine), "detected": nine_k, "rate": round(nine_k / len(nine), 4) if nine else None,
                                      "ci95": wilson(nine_k, len(nine))},
            "n_eligible": len(elig),
            "misreject": {"n": len(mis), "rate": round(len(mis) / len(elig), 4) if elig else None, "ci95": wilson(len(mis), len(elig)),
                          "by_kind": dict(mis_by), "rows": mis},
            "detection": {"n": tot_n, "detected": tot_k, "rate": round(tot_k / tot_n, 4) if tot_n else None,
                          "ci95": wilson(tot_k, tot_n), "baseline_detected": tot_b,
                          "baseline_rate": round(tot_b / tot_n, 4) if tot_n else None, "per_type": per_type},
            "perturbations": results}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", choices=["dev", "test"], required=True)
    ap.add_argument("--round", type=int, default=1)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seed", type=int, default=None, help="扰动抽样种子；不给时 = 20261031 + round − 1（第 1 轮的口径）")
    ap.add_argument("--eval-dir", type=Path, default=None, help="T-054 评估目录（默认 data/line_a_v2/eval）")
    ap.add_argument("--lake", type=Path, default=None, help="数据湖目录（默认 data/lake，只读 stock_basic_full）")
    a = ap.parse_args()
    global EVAL, LAKE
    EVAL, LAKE = a.eval_dir or EVAL, a.lake or LAKE
    r = evaluate(a.set, a.round, seed=a.seed)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(r, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    d = r["detection"]
    sys.stdout.write(json.dumps({"set": r["set"], "round": r["round"], "seed": r["seed"], "n_eligible": r["n_eligible"],
                      "original_six": r["detection_original_six"], "round2_eight": r["detection_round2_eight"],
                      "round3_nine": r["detection_round3_nine"],
                      "misreject": {k: r["misreject"][k] for k in ("n", "rate", "ci95", "by_kind")},
                      "detection": {k: d[k] for k in ("n", "detected", "rate", "ci95", "baseline_rate")},
                      "per_type": {t: {k: v[k] for k in ("n", "rate", "baseline_rate", "ci95")} for t, v in d["per_type"].items()}},
                     ensure_ascii=False, indent=1) + "\n")


if __name__ == "__main__":
    main()
