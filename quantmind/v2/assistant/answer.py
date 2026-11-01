"""quantmind.v2.assistant.answer — 助手的输出结构、F7 校验与回答拼装（代码完成，不由模型兼任；v1.1 按 Judge P5.1 §3.2 收紧）.

模型的最终输出是 AssistantOutput：一段简短回答 answer + 一组声明 claims（与 harness 角色同一种 ClaimDraft）。
校验与拼装：
1. 声明逐条用 quantmind.line_a.harness.verifier.verify 核对（只认本次工具实际返回过的证据记录；harness 不改）；
   助手层另加两条：
   - reported_fact 的每条证据都没有 field / value / quote 时判 unverifiable（harness 在这种情况下放行，助手不放行）；
   - 声明正文里的数量型数字（带单位、带小数或 ≥ 10，含 < 10 的"5 倍""3.2%"）必须来自这条声明的出处（见 3），否则判
     unsourced_number；
   通过 = verified / minor_mismatch 且上面两条都满足；
2. 没通过的声明从回答里删掉，原文和原因列在 removed 里（不静默保留）；
3. "出处"只认：通过的声明自己的 value、证据里逐条给的 value、证据所引字段（field）在记录里的值、已核对引文（quote）里的数；
   计算 / 推断类再加上输入声明的 value。不认记录里的其他字段，也不认证据编号、日期字串里的数字。
   比较按绝对值（"减少 8.86 亿元"对 −886081876.24），允许按句中数字的末位四舍五入（半个单位）；允许元 / 万 / 亿与 % 的换算（×1、×1e4、×1e8、×100）；
4. answer 按句拆开，句子里的数量型数字必须来自通过的声明的出处，找不到的整句删掉，同样列进 removed；
5. 没有工具证据、模型弃答或输出不合格时，如实返回原因，不拼凑回答。
7. 声明 value 与证据一致（U17）：reported_fact 的声明 value 必须与所引证据值在 harness 同一容差内一致（见 value_problem），
   否则判 mismatch（"与证据不一致"）；依赖它的 computed / 推断判 weak_basis（"依据未通过"）。harness 在证据逐条带 value 时不核对声明 value。
6. 五字段绑定（U1，binding.py）：上面都通过的 reported_fact / computed，再核对正文把每个数说成的主体、科目、期间、单位、口径
   与证据元数据是否一致（比值 / 增速分别绑定分子与分母）；冲突判 binding_mismatch，删除并列出原因。kept 的声明带 binding（每个数的绑定结果）。
"""
from __future__ import annotations

import re

from pydantic import BaseModel, Field

from quantmind.line_a.harness.roles import ClaimDraft
from quantmind.line_a.harness.verifier import (
    _DATE,
    _IDTOK,
    MONEY,
    UNIT,
    _is_text_value,
    _matches,
    _value_in_quote,
    verify,
)

PASS = ("verified", "minor_mismatch")
STATUS_CN = {"verified": "已核实", "minor_mismatch": "已核实（舍入差异）", "mismatch": "与证据不一致",
             "missing_evidence": "证据缺失", "unverifiable": "无法核对", "weak_basis": "依据未通过",
             "unsourced_number": "有找不到出处的数字",
             "binding_mismatch": "主体 / 科目 / 期间 / 单位 / 口径与证据不符"}
_SENT = re.compile(r"(?<=[。！？；!?;\n])")
_QNUM = re.compile(r"(-?\d+(?:\.\d+)?)\s*(%|个百分点|亿元|万元|元|亿股|万股|股|亿|万|倍|次|天|个交易日|分)?")
_NUM = re.compile(r"-?\d+(?:\.\d+)?")
SCALES = (1.0, 1e4, 1e8, 100.0, 0.01, 1e-4, 1e-8)
# 期间 / 窗口表达（"20 日涨幅""近 12 个月""250 个交易日""5 日均线"）里的数字不是需要出处的数量（Judge P5.1 复核 B2）
PERIOD = re.compile(r"(?<![\d.])\d+\s*(?:个)?(?:交易日|日|天|个月|月|年|季度|季|周)(?!元|股)")


class AssistantClaim(ClaimDraft):
    """助手的声明：harness 的 ClaimDraft 加两个可选的绑定字段（U1）。旧输出没有这两个字段照样能解析；
    代码不依赖它们——正文与证据元数据的比对总会做，填了就再多比一项。period / metric / unit 沿用 ClaimDraft。"""
    subject: str | None = Field(None, description="这条声明说的是哪只股票（代码，例如 600519.SH）")
    scope: str | None = Field(None, description="口径，例如 归母、扣非、合并、累计、单季、同比、环比；没有特别口径就不填")


class AssistantOutput(BaseModel):
    as_of: str
    tickers: list[str] = Field(default_factory=list)
    answer: str = Field(description="对问题的简短中文回答（不超过 300 字）。里面出现的每个数字都必须来自 claims 里的声明")
    claims: list[AssistantClaim] = Field(default_factory=list)
    abstain: bool = False
    abstain_reason: str | None = None


def claim_sources(c: dict, evidence: dict[str, dict], claims_by_id: dict[str, dict] | None = None) -> set[float]:
    """一条声明的"出处"数字：自己的 value、证据逐条的 value、所引字段的记录值、引文里的数、输入声明的 value。"""
    out: set[float] = set()
    if c.get("value") is not None:
        out.add(float(c["value"]))
    for r in c.get("evidence") or []:
        if r.get("value") is not None:
            out.add(float(r["value"]))
        rec = evidence.get(r.get("evidence_id"))
        if rec is None:
            continue
        f = r.get("field")
        v = rec.get(f) if f else None
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            out.add(float(v))
        if f:                                              # 字段名里的窗口：ret_20d → 20、beta_252 → 252、high_250d → 250
            out.update(float(x) for x in re.findall(r"\d+", str(f)))
        if r.get("quote"):
            q = re.sub(r"(?<=\d)[,，\s](?=\d)", "", str(r["quote"]))
            out.update(float(x) for x in _NUM.findall(_IDTOK.sub(" ", _DATE.sub(" ", q))))
    for i in c.get("inputs") or []:
        if claims_by_id and i in claims_by_id and claims_by_id[i].get("value") is not None:
            out.add(float(claims_by_id[i]["value"]))
    return out


def value_problem(c: dict, evidence: dict[str, dict]) -> str | None:
    """U17（预登记 U1_binding.md 第 8 轮）：reported_fact 的声明 value 必须与所引证据里至少一处一致，否则返回原因。
    harness 在证据逐条带 value 时只核对证据的 value、不核对声明的 value（页面显示的却是声明的 value）。
    可比的数：所引数值字段的记录值（按声明单位与记录 _units 换算，容差同 harness 单值路径：声明 value 末位半个单位或相对 1e-6），
    已核对引文 / 文档正文里的数。所引证据里没有可比的数（只有审计意见这类文字字段）时不查。"""
    if c.get("claim_type") != "reported_fact" or c.get("value") is None:
        return None
    try:
        v = float(c["value"])
    except (TypeError, ValueError):
        return None
    cu = c.get("unit") or ""
    seen, cands = False, []
    for r in c.get("evidence") or []:
        rec = evidence.get(r.get("evidence_id"))
        if rec is None:
            continue
        f = r.get("field")
        raw = rec.get(f) if f else None
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            ru = (rec.get("_units") or {}).get(f, "元" if cu in MONEY else cu)
            seen = True
            cands.append(f"{f}={float(raw):g}{ru}")
            if _matches(v, UNIT.get(cu, 1.0) / UNIT.get(ru, 1.0), float(raw)):
                return None
            continue
        if isinstance(raw, str) and _is_text_value(raw):
            continue                                   # 文字字段：harness 不看 value（常为占位）
        texts = [str(r["quote"])] if r.get("quote") else []
        if f and f not in rec:
            body = "".join(str(x) for x in rec.values() if isinstance(x, str))
            if body:
                texts.append(body)
        for t in texts:
            seen = True
            if _value_in_quote(v, cu, t):
                return None
        if texts:
            cands.append("引文 / 正文")
    if not seen:
        return None
    return f"value_mismatch：声明 value {v:g}{cu} 与所引证据值（{'、'.join(cands)}）都不一致"


def _dependents(claims: list[dict], bad: set[str]) -> dict[str, str]:
    """沿 inputs 传递：依赖 bad 里某条声明（直接或间接）的声明 → 它依赖的那条。"""
    out: dict[str, str] = {}
    changed = True
    while changed:
        changed = False
        for c in claims:
            cid = c["local_id"]
            if cid in bad or cid in out:
                continue
            hit = next((i for i in c.get("inputs") or [] if i in bad or i in out), None)
            if hit is not None:
                out[cid] = hit if hit in bad else out[hit]
                changed = True
    return out


def _dec(x: str) -> int:
    return len(x.split(".")[1]) if "." in x else 0


AMOUNT_UNITS = {"亿元", "万元", "元", "亿股", "万股", "股", "亿", "万"}
AMOUNT_SCALES = (1.0, 1e4, 1e8, 1e-4, 1e-8)     # 金额 / 股数只在元、万、亿之间换算；×100 / ×0.01 只对 %、个百分点、倍、无单位的数有意义


def sourced(num: str, allowed: set[float], unit: str | None = None) -> bool:
    """句中数字（原文字符串）能否对上某个出处：误差 ≤ 句中数字末位的半个单位（"约 1.6%" ← 1.5637、
    "约 5%" ← 4.843、"25%" ← 25.34 都算对上；"123.5 亿" ← 123.4 亿对不上）；原来另有"出处的 1%"一项，合法舍入都已被半个末位单位覆盖，它只起放过小误差的作用，已去掉（0.2% 也仍会放过 123.5 ← 123.4）；允许万 / 亿 / % 的换算。出处只有通过声明的数值与所引字段，所以容差不会撞上别的字段。
    比较绝对值（Judge P5.1 复核三 B3）：中文把负的差额 / 增速写成"减少 8.86 亿元""下降约 1.95%"，句中是正数、出处是负数；
    出处集合只含所引字段与通过声明的值，去掉符号不会让别的数蒙混（仍要与某个出处的绝对值相差不超过半个末位单位）。
    方向词（增 / 减）与符号是否一致不在这里查：声明的数值已由 harness 按记录核对或重算。
    unit：句中数字后面的单位。金额 / 股数类单位不允许 ×100 / ×0.01（Judge P6.1-U1 N3："预计净利润 800000 万元"对 8000 万元不再算对上）。"""
    x = abs(float(num))
    half = 0.5 * 10 ** -_dec(num)
    scales = AMOUNT_SCALES if unit in AMOUNT_UNITS else SCALES
    for a in allowed:
        for s in scales:
            t = abs(a / s)                                # 出处换算到句中数字的单位
            if t == 0 and x == 0:
                return True
            if t != 0 and abs(x - t) <= half:
                return True
            if t != 0 and abs(x - t) <= 1e-9 * max(1.0, t):
                return True
    return False


def unsourced_in(sentence: str, allowed: set[float]) -> list[str]:
    body = PERIOD.sub(" ", _IDTOK.sub(" ", _DATE.sub(" ", sentence)))
    body = re.sub(r"(?<![\d.])\d{6}(?![\d.]|\s*(?:%|元|万|亿|股))", " ", body)       # 不带后缀的股票代码
    body = re.sub(r"(?<=\d)[,，](?=\d{3})", "", body)
    bad = []
    for m in _QNUM.finditer(body):
        num, unit = m.group(1), m.group(2)
        quantity = unit is not None or "." in num or abs(float(num)) >= 10
        if quantity and not sourced(num, allowed, unit):
            bad.append(m.group(0).strip())
    return bad


def compose(output: dict, evidence: dict[str, dict], names: dict[str, str] | None = None, bind: bool = True,
            check_value: bool = True) -> dict:
    """names：股票简称 → 代码（主体绑定用；None 时只认正文里带后缀的代码）。bind=False 关闭五字段绑定（U1 之前的行为，评估用作基线）。
    check_value=False 关闭 U17 的声明 value 核对（只供评估作基线，产品路径总是开着）。"""
    from quantmind.v2.assistant.binding import check_claim
    claims = output.get("claims") or []
    by_id = {c["local_id"]: c for c in claims}
    checks = {c.local_id: c for c in verify({"claims": claims}, evidence)}
    # U17：声明 value 与所引证据不一致的 reported_fact，以及（沿 inputs）依赖它们的声明
    value_bad = {c["local_id"]: p for c in claims if check_value and checks[c["local_id"]].status in PASS
                 for p in [value_problem(c, evidence)] if p}
    value_dep = _dependents(claims, set(value_bad))
    kept, removed = [], []
    for c in claims:
        ck = checks[c["local_id"]]
        # harness 的 unsourced_number 备注（正文 ≥ 10 的数字，把"20 日""250 日"也算进去）不直接采用：由助手层自己判
        status, notes = ck.status, [n for n in ck.notes if not n.startswith("unsourced_number")]
        if c["local_id"] in value_bad:
            status = "mismatch"
            notes.append(value_bad[c["local_id"]])
        elif c["local_id"] in value_dep and status in PASS:
            status = "weak_basis"
            notes.append(f"依据未通过：输入声明 {value_dep[c['local_id']]} 的 value 与所引证据不一致（value_mismatch）")
        refs = c.get("evidence") or []
        if c["claim_type"] == "reported_fact" and status in PASS and \
                not any(r.get("field") or r.get("value") is not None or r.get("quote") for r in refs):
            status = "unverifiable"
            notes.append("reported_fact 的证据没有 field / value / quote，只引用编号无法核对内容")
        if status in PASS:
            bad = unsourced_in(c.get("text", ""), claim_sources(c, evidence, by_id))
            if bad:
                status = "unsourced_number"
                notes.append(f"正文数字找不到出处：{'、'.join(bad)}")
        binding = []
        if bind and status in PASS:
            probs, binding = check_claim(c, by_id, evidence, names)
            if probs:
                status = "binding_mismatch"
                notes += [f"{p.kind}：{p.msg}" for p in probs]
        row = {"local_id": c["local_id"], "claim_type": c["claim_type"], "text": c["text"], "value": c.get("value"),
               "unit": c.get("unit"), "evidence_ids": [r["evidence_id"] for r in refs],
               "status": status, "status_cn": STATUS_CN.get(status, status), "notes": notes, "binding": binding}
        (kept if status in PASS else removed).append(row)
    ok = {k["local_id"] for k in kept}
    allowed: set[float] = set()
    for c in claims:
        if c["local_id"] in ok:
            allowed |= claim_sources(c, evidence, by_id)
    sentences, dropped = [], []
    for s in _SENT.split(output.get("answer") or ""):
        if not s.strip():
            continue
        bad = unsourced_in(s, allowed)
        if bad:
            dropped.append({"text": s.strip(), "reason": "回答里的数字在通过核对的声明的出处里找不到：" + "、".join(bad)})
        else:
            sentences.append(s)
    removed += [{"local_id": None, "claim_type": "answer_sentence", "text": d["text"], "status": "unsourced_number",
                 "status_cn": STATUS_CN["unsourced_number"], "notes": [d["reason"]]} for d in dropped]
    n = len(claims)
    return {"answer": "".join(sentences).strip(), "claims": kept, "removed": removed,
            "verification": {"n_claims": n, "n_passed": len(kept), "n_failed": n - len(kept),
                             "n_answer_sentences_removed": len(dropped),
                             "verifier": "quantmind/line_a/harness/verifier.py（F7，代码校验）+ 助手层的两条收紧（answer.py）"
                                         + (" + 五字段绑定（binding.py）" if bind else "")}}
