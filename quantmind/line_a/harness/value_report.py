"""quantmind.line_a.harness.value_report — reported_fact 声明 value 核对（U18，只报告；规则见 docs/v2/prereg/U18_value_check.md）.

只报告：纯函数，输入不改，结果只作为旁路字段写出，不进 verify、score_a1、请求和账本。
默认关闭：任何运行路径都不导入本模块，唯一入口是 scripts/v2/u18_value_check.py（离线读已有产物）。

语义来自助手层的 answer.value_problem（U17），加上 U17 报告的第五节 a、b 和 N2：
- 单位表补上 亿 / 万 / 百万元 等；比例族（小数 / 比例 / 比率）只在有依据时允许 ×100；
- 只给逐条 value、没有 field / quote 的证据行，核对“声明 = 逐条 value”和“逐条 value 在记录里”；
- 末位半个单位留浮点余量；整数末尾的 0 视为有效精度的下限（rounded 层，上限 0.5%）。
不从 quantmind.v2.assistant 导入：harness 不依赖助手层。
"""
from __future__ import annotations

import math
import re
import unicodedata
from itertools import combinations
from typing import Any

from quantmind.line_a.harness.verifier import (
    _NUM,
    _decimals,
    _is_text_value,
    _matches,
    _value_in_quote,
)

RULE_VERSION = "u18-v1"
HARNESS_PASS = ("verified", "minor_mismatch")
NEAR_REL = 0.005                  # 宽判据上限：rounded 放行的上限，也是 near 与 off 的分界
FLOAT_MARGIN = 1e-12              # 末位半个单位上的浮点余量（57.09 对 57.085）
MAX_CANDIDATES_SHOWN = 5

SCALE = {"元": 1.0, "千元": 1e3, "万元": 1e4, "百万元": 1e6, "亿元": 1e8, "万亿元": 1e12, "亿": 1e8, "万": 1e4,
         "股": 1.0, "万股": 1e4, "亿股": 1e8, "%": 1.0}
MONEY_UNITS = {"元", "千元", "万元", "百万元", "亿元", "万亿元", "亿", "万"}
EMPTY_UNITS = {"", "无", "无单位", "-", "N/A", "0"}
EMPTY_SCALES = (1.0, 1e4, 1e8)
TEXT_SCALES = (1.0, 1e4, 1e8, 1e-4, 1e-8)        # 与 verifier._value_in_quote 相同
_RATIO = re.compile(r"小数|比例|比率|比值|无量纲|1=100%")
CONSISTENT_TIERS = ("exact", "rounded")
CONVENTION_TAGS = frozenset({"sum_of_cited", "midpoint_of_cited", "placeholder_suspect", "percent_vs_decimal"})


def canon_unit(u: Any) -> str:
    if u is None:
        return ""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(u)))


def unit_family(u: Any) -> str:
    """empty / ratio / percent / scale / other。比例族先判：'% (实际为比率)' 算比例族。"""
    t = canon_unit(u)
    if t in EMPTY_UNITS:
        return "empty"
    if _RATIO.search(t):
        return "ratio"
    if t.startswith("%"):
        return "percent"
    return "scale" if t in SCALE else "other"


def _factor(u: str) -> float:
    return SCALE.get(u, 1.0)


def _scales(cu: Any, ru: Any, declared: bool, own_unit: Any) -> tuple[float, ...]:
    """声明 value × 这些系数之一 = 记录值。declared：记录自己写了这个字段的单位。"""
    fc, fr = unit_family(cu), unit_family(ru)
    base = 1.0 / _factor(canon_unit(ru))
    if fc == "empty":
        return tuple(s * base for s in EMPTY_SCALES)
    if fc == "ratio" and fr == "percent":
        return (1.0, 100.0)
    if fc == "percent" and (fr == "ratio" or (not declared and unit_family(own_unit) == "ratio")):
        return (1.0, 0.01)
    return (_factor(canon_unit(cu)) * base,)


def _tier(stated: float, scale: float, truth: float) -> str | None:
    """stated × scale 与 truth 的容差层：exact / rounded；都不满足时返回 None。"""
    if _matches(stated, scale, truth):
        return "exact"
    a = stated * scale
    half = 0.5 * 10 ** (-_decimals(stated)) * scale
    if abs(a - truth) <= half + FLOAT_MARGIN * max(abs(a), abs(truth)):
        return "exact"
    if stated != 0 and float(stated).is_integer():
        s = str(abs(int(stated)))
        k = len(s) - len(s.rstrip("0"))
        if k >= 1 and abs(a - truth) <= min(0.5 * 10 ** k * scale, NEAR_REL * abs(truth)):
            return "rounded"
    return None


def _rel(a: float, truth: float) -> float | None:
    return abs(a - truth) / abs(truth) if truth != 0 else None


def _min_rel(xs) -> float | None:
    vals = [x for x in xs if x is not None]
    return min(vals) if vals else None


def _is_num(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(float(x))


def _text_numbers(t: str) -> list[float]:
    return [float(x) for x in _NUM.findall(re.sub(r"(?<=\d)[,，\s](?=\d)", "", t))]


def _body(rec: dict) -> str:
    return "".join(str(x) for x in rec.values() if isinstance(x, str))


def _record_unit(rec: dict, f: str, cu: Any) -> tuple[Any, bool]:
    units = rec.get("_units") or {}
    if f in units:
        return units[f], True
    return ("元" if canon_unit(cu) in MONEY_UNITS else cu), False


def _own_only(v: float, cu: Any, own: float, ou: Any, rec: dict, eid: Any) -> dict | None:
    """U17 N1：只有逐条 value。返回候选；声明等于逐条 value、记录里却没有任何数可比时返回 None。"""
    cand = {"kind": "own_only", "evidence_id": eid, "field": None, "tier": None, "reason": None, "rel": None, "truths": [own]}
    scales = _scales(cu, ou, True, None)
    tier = next((t for s in scales for t in [_tier(v, s, own)] if t), None)
    if tier is None:
        cand.update(reason="own_only_claim_ne_own", rel=_min_rel(_rel(v * s, own) for s in scales))
        return cand
    nums = [(k, float(x)) for k, x in rec.items() if _is_num(x)]
    body = _body(rec)
    if not nums and not body:
        return None
    rels = []
    for k, x in nums:
        ru, declared = _record_unit(rec, k, ou)
        for s in _scales(ou, ru, declared, None):
            t = _tier(own, s, x)
            if t:
                cand.update(tier=tier if t == "exact" else t, field=k)
                return cand
            rels.append(_rel(own * s, x))
    if body and _value_in_quote(own, ou, body):
        cand.update(tier=tier)
        return cand
    cand.update(reason="own_only_not_in_record", rel=_min_rel(rels))
    return cand


def _tags(v: float, cu: Any, cands: list[dict], has_text: bool) -> list[str]:
    tags = []
    pts = {(c["evidence_id"], c["field"]): c["truths"][0] / c["scale0"] for c in cands if c["kind"] == "field"}
    vals = list(pts.values()) or [c["truths"][0] for c in cands if c["kind"] == "own_only"]
    if len(vals) >= 2:
        if _tier(v, 1.0, sum(vals)) is not None:
            tags.append("sum_of_cited")
        if any(_tier(v, 1.0, (a + b) / 2) is not None for a, b in combinations(vals[:6], 2)):
            tags.append("midpoint_of_cited")
    if has_text and v in (0.0, 1.0):
        tags.append("placeholder_suspect")
    fc = unit_family(cu)
    if fc in ("percent", "ratio") and any(
            c["kind"] == "field" and any(_tier(v, s, c["truths"][0]) is not None for s in (100.0, 0.01)) for c in cands):
        tags.append("percent_vs_decimal")
    if fc == "empty":
        tags.append("unit_empty")
    if fc == "other" and any(c["kind"] == "field" and unit_family(c.get("unit")) in ("scale", "percent") for c in cands):
        tags.append("unit_unparsed")
    if any(c["kind"] == "own_only" for c in cands):
        tags.append("own_only")
    return tags


def _row(c: dict, verdict: str, reason: str, **kw) -> dict:
    row = {"rule_version": RULE_VERSION, "local_id": c.get("local_id"), "verdict": verdict, "reason": reason, "tier": None,
           "matched": None, "nearest_rel_err": None, "n_candidates": 0, "candidates": [], "tags": []}
    row.update(kw)
    return row


def _brief(c: dict) -> dict:
    return {k: c[k] for k in ("kind", "evidence_id", "field", "unit", "truths") if c.get(k) is not None}


def check_claim(c: dict, evidence: dict[str, dict]) -> dict:
    """一条声明的核对结果（字段见预登记第 3 节）。不改 c、evidence。"""
    if c.get("claim_type") != "reported_fact":
        return _row(c, "not_applicable", "not_reported_fact")
    raw_v = c.get("value")
    if raw_v is None:
        return _row(c, "not_applicable", "value_null")
    if isinstance(raw_v, bool):
        return _row(c, "not_applicable", "value_not_numeric")
    try:
        v = float(raw_v)
    except (TypeError, ValueError):
        return _row(c, "not_applicable", "value_not_numeric")
    if not math.isfinite(v):
        return _row(c, "not_applicable", "value_not_finite")
    cu = c.get("unit")
    cands: list[dict] = []
    has_text = absent = own_no_num = False
    for r in c.get("evidence") or []:
        if not isinstance(r, dict):
            continue
        eid = r.get("evidence_id")
        rec = evidence.get(eid)
        if not isinstance(rec, dict):
            absent = True
            continue
        f, q, own = r.get("field"), r.get("quote"), r.get("value")
        raw = rec.get(f) if f else None
        if _is_num(raw):
            ru, declared = _record_unit(rec, f, cu)
            scales = _scales(cu, ru, declared, r.get("unit"))
            truth = float(raw)
            tiers = [(t, s) for s in scales for t in [_tier(v, s, truth)] if t]
            tiers.sort(key=lambda x: CONSISTENT_TIERS.index(x[0]))
            cands.append({"kind": "field", "evidence_id": eid, "field": f, "unit": ru, "truths": [truth], "scale0": scales[0],
                          "tier": tiers[0][0] if tiers else None, "scale": tiers[0][1] if tiers else None,
                          "rel": _min_rel(_rel(v * s, truth) for s in scales), "reason": None})
            continue
        if isinstance(raw, str) and _is_text_value(raw):
            has_text = True
            continue
        texts = [("quote", str(q))] if q else []
        if f and f not in rec:
            body = _body(rec)
            if body:
                texts.append(("body", body))
        for kind, t in texts:
            nums = _text_numbers(t)
            cands.append({"kind": kind, "evidence_id": eid, "field": f, "truths": [], "tier": "exact" if _value_in_quote(v, cu, t) else None,
                          "rel": _min_rel(_rel(v * s, n) for n in nums for s in TEXT_SCALES), "reason": None})
        if not f and not q and _is_num(own):
            oc = _own_only(v, cu, float(own), r.get("unit") or cu, rec, eid)
            if oc is None:
                own_no_num = True
            else:
                cands.append(oc)
    if not cands:
        reason = ("own_only_no_record_number" if own_no_num else "text_only" if has_text
                  else "evidence_absent" if absent else "no_field_no_quote")
        return _row(c, "no_comparable", reason)
    shown = [_brief(x) for x in cands[:MAX_CANDIDATES_SHOWN]]
    near = _min_rel(x["rel"] for x in cands)
    hits = sorted((x for x in cands if x["tier"]), key=lambda x: CONSISTENT_TIERS.index(x["tier"]))
    if hits:
        h = hits[0]
        return _row(c, "consistent", "ok", tier=h["tier"], n_candidates=len(cands), candidates=shown, nearest_rel_err=near,
                    matched={"kind": h["kind"], "field": h["field"], "evidence_id": h["evidence_id"], "scale": h.get("scale")})
    reasons = {x["reason"] for x in cands}
    reason = next(iter(reasons)) if len(reasons) == 1 and None not in reasons else "value_mismatch"
    tier = "near" if near is not None and near <= NEAR_REL else "off"
    return _row(c, "inconsistent", reason, tier=tier, n_candidates=len(cands), candidates=shown, nearest_rel_err=near,
                tags=_tags(v, cu, cands, has_text))


def is_trigger(row: dict) -> bool:
    """T：harness 判通过、本规则判不一致（需要 report 给了 checks）。"""
    return row["verdict"] == "inconsistent" and bool(row.get("harness_pass"))


def report(output: dict, evidence: dict[str, dict], checks: list[dict] | None = None) -> dict:
    """整份输出的核对结果。checks 是 verify 的结果（dict 或带 status 的对象），只读。"""
    st = None
    if checks is not None:
        st = {(x["local_id"] if isinstance(x, dict) else x.local_id): (x["status"] if isinstance(x, dict) else x.status)
              for x in checks}
    rows = []
    for c in output.get("claims") or []:
        row = check_claim(c, evidence)
        if st is not None:
            row["harness_status"] = st.get(c.get("local_id"))
            row["harness_pass"] = row["harness_status"] in HARNESS_PASS
        rows.append(row)
    summary: dict[str, int] = {"n_claims": len(rows)}
    for row in rows:
        k = f"verdict:{row['verdict']}"
        summary[k] = summary.get(k, 0) + 1
    if st is not None:
        summary["n_triggers"] = sum(is_trigger(r) for r in rows)
    return {"rule_version": RULE_VERSION, "claims": rows, "summary": summary}
