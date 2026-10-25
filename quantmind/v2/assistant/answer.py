"""quantmind.v2.assistant.answer — 助手的输出结构、F7 校验与回答拼装（代码完成，不由模型兼任）.

模型的最终输出是 AssistantOutput：一段简短回答 answer + 一组声明 claims（与 harness 角色同一种 ClaimDraft）。
校验与拼装：
1. 声明逐条用 quantmind.line_a.harness.verifier.verify 核对（只认本次工具实际返回过的证据记录）；
   通过 = verified / minor_mismatch，且正文里没有"找不到出处的数字"（unsourced_number）；
2. 没通过的声明从回答里删掉，原文和原因列在 removed 里（不静默保留）；
3. answer 按句拆开，句子里的数量型数字（带单位、带小数或 ≥ 10；日期与股票代码除外）必须能在通过校验的声明的数值或
   它们引用的证据记录里找到（允许元 / 万元 / 亿元与 % 的换算）；找不到的整句删掉，同样列进 removed；
4. 没有工具证据、模型弃答或输出不合格时，如实返回原因，不拼凑回答。
"""
from __future__ import annotations

import re

from pydantic import BaseModel, Field

from quantmind.line_a.harness.roles import ClaimDraft
from quantmind.line_a.harness.verifier import _DATE, _IDTOK, _record_numbers, verify

PASS = ("verified", "minor_mismatch")
STATUS_CN = {"verified": "已核实", "minor_mismatch": "已核实（舍入差异）", "mismatch": "与证据不一致",
             "missing_evidence": "证据缺失", "unverifiable": "无法核对", "weak_basis": "依据未通过",
             "unsourced_number": "有找不到出处的数字"}
_SENT = re.compile(r"(?<=[。！？；!?;\n])")
_QNUM = re.compile(r"(-?\d+(?:\.\d+)?)\s*(%|个百分点|亿元|万元|元|亿股|万股|股|亿|万|倍|次|天|个交易日|分)?")


class AssistantOutput(BaseModel):
    as_of: str
    tickers: list[str] = Field(default_factory=list)
    answer: str = Field(description="对问题的简短中文回答（不超过 300 字）。里面出现的每个数字都必须来自 claims 里的声明")
    claims: list[ClaimDraft] = Field(default_factory=list)
    abstain: bool = False
    abstain_reason: str | None = None


def _allowed_numbers(claims: list[dict], evidence: dict[str, dict]) -> set[float]:
    out: set[float] = set()
    for c in claims:
        if c.get("value") is not None:
            out.add(float(c["value"]))
        for r in c.get("evidence") or []:
            if r.get("value") is not None:
                out.add(float(r["value"]))
            if r.get("evidence_id") in evidence:
                out.update(_record_numbers(evidence[r["evidence_id"]]))
    return out


def _sourced(x: float, allowed: set[float]) -> bool:
    for a in allowed:
        for s in (1.0, 1e4, 1e8, 1e-4, 1e-8, 100.0, 0.01):
            if abs(x * s - a) <= max(0.5 * 10 ** -_dec(x) * s, 1e-6 * max(1.0, abs(a))):
                return True
    return False


def _dec(x: float) -> int:
    s = repr(float(x))
    return 0 if "." not in s else len(s.split(".")[1].rstrip("0"))


def unsourced_in(sentence: str, allowed: set[float]) -> list[str]:
    body = _IDTOK.sub(" ", _DATE.sub(" ", sentence))
    body = re.sub(r"(?<![\d.])\d{6}(?![\d.]|\s*(?:%|元|万|亿|股))", " ", body)       # 不带后缀的股票代码
    body = re.sub(r"(?<=\d)[,，](?=\d{3})", "", body)
    bad = []
    for m in _QNUM.finditer(body):
        num, unit = m.group(1), m.group(2)
        quantity = unit is not None or "." in num or abs(float(num)) >= 10
        if quantity and not _sourced(float(num), allowed):
            bad.append(m.group(0).strip())
    return bad


def compose(output: dict, evidence: dict[str, dict]) -> dict:
    claims = output.get("claims") or []
    checks = {c.local_id: c for c in verify({"claims": claims}, evidence)}
    kept, removed = [], []
    for c in claims:
        ck = checks[c["local_id"]]
        uns = [n for n in ck.notes if n.startswith("unsourced_number")]
        status = ck.status if not (uns and ck.status in PASS) else "unsourced_number"
        row = {"local_id": c["local_id"], "claim_type": c["claim_type"], "text": c["text"], "value": c.get("value"),
               "unit": c.get("unit"), "evidence_ids": [r["evidence_id"] for r in c.get("evidence") or []],
               "status": status, "status_cn": STATUS_CN.get(status, status), "notes": ck.notes}
        (kept if status in PASS else removed).append(row)
    allowed = _allowed_numbers([c for c in claims if any(k["local_id"] == c["local_id"] for k in kept)], evidence)
    sentences, dropped = [], []
    for s in _SENT.split(output.get("answer") or ""):
        if not s.strip():
            continue
        bad = unsourced_in(s, allowed)
        if bad:
            dropped.append({"text": s.strip(), "reason": "回答里的数字在通过核对的声明和证据里找不到：" + "、".join(bad)})
        else:
            sentences.append(s)
    removed += [{"local_id": None, "claim_type": "answer_sentence", "text": d["text"], "status": "unsourced_number",
                 "status_cn": STATUS_CN["unsourced_number"], "notes": [d["reason"]]} for d in dropped]
    n = len(claims)
    return {"answer": "".join(sentences).strip(), "claims": kept, "removed": removed,
            "verification": {"n_claims": n, "n_passed": len(kept), "n_failed": n - len(kept),
                             "n_answer_sentences_removed": len(dropped),
                             "verifier": "quantmind/line_a/harness/verifier.py（F7，代码校验）"}}
