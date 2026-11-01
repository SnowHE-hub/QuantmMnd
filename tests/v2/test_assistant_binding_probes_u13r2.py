"""U13 返工（U1 第 7 轮）：Judge P6.1-U13 复验二的 26 条用例作为固定回归集（预登记 docs/v2/prereg/U1_binding.md 第 7 轮追加段）.

NAMES … CASES 一段（含 rf / st）由脚本从 c3_scratch/judge_u13r2_probes.py（sha256 3eff4ef769a1c55878264cc63999eb35b08e0596e4a539228c2f173447890193）原样拷贝。Beta3 看过之后只算回归集。
合格线：b1 检出、a2 放行；a1 放行；"keep" 全部放行；"detect" 全部判 binding_mismatch；b7 在 harness 层被拦（不经过绑定），只要求不是 verified。
"""
from __future__ import annotations

import pytest

from quantmind.v2.assistant.answer import compose

NAMES = {"招商银行": "600036.SH"}
P, A, T = "20260630", "20260829", "600036.SH"
BB = f"tushare:balancesheet:{T}:{P}:{A}"
BI = f"tushare:income:{T}:{P}:{A}"
# 记录 1：合并项目与两个子项都在（真实银行报表里 tushare 通常三者都有值）
EV_FULL = {
    BB: {"evidence_id": BB, "end_date": P, "ann_date": A, "depos_ib_deposits": 9.5e12, "depos": 8.9e12, "depos_oth_bfi": 6.0e11,
         "accounts_receiv_bill": 1.2e10, "accounts_receiv": 9.0e9, "notes_receiv": 3.0e9, "total_assets": 1.2e13,
         "_units": dict.fromkeys(("depos_ib_deposits", "depos", "depos_oth_bfi", "accounts_receiv_bill", "accounts_receiv", "notes_receiv", "total_assets"), "元")},
    BI: {"evidence_id": BI, "end_date": P, "ann_date": A, "int_income": 2.4e11, "int_exp": 1.3e11, "comm_income": 4.2e10, "n_commis_income": 3.8e10,
         "invest_income": 1.2e10, "forex_gain": 2.0e9, "revenue": 1.75e11, "compens_payout": 1.6e11, "oth_b_income": 5.0e8,
         "_units": dict.fromkeys(("int_income", "int_exp", "comm_income", "n_commis_income", "invest_income", "forex_gain", "revenue", "compens_payout", "oth_b_income"), "元")},
}
# 记录 2：只有合并项目（子项为空）——k12 规则的本意
EV_MERGED_ONLY = {BB: {"evidence_id": BB, "end_date": P, "ann_date": A, "depos_ib_deposits": 9.5e12, "total_assets": 1.2e13,
                       "_units": {"depos_ib_deposits": "元", "total_assets": "元"}}}


def rf(lid, text, value, field, eid=BB):
    return {"local_id": lid, "claim_type": "reported_fact", "text": text, "value": value, "unit": "元",
            "evidence": [{"evidence_id": eid, "field": field}]}


def st(claim, ev):
    r = compose({"answer": "", "claims": [claim]}, ev, names=NAMES)
    if r["claims"]:
        return "verified", []
    x = r["removed"][0]
    return x["status"], x["notes"]


CASES = [
    # (说明, claim, evidence, 期望: keep / detect)
    ("k12 本意：只有合并项目，正文写吸收存款", rf("a1", "2026年6月末吸收存款95000.00亿元。", 9.5e12, "depos_ib_deposits"), EV_MERGED_ONLY, "keep?"),
    ("k12 本意：只有合并项目，正文写同业存放款项", rf("a2", "2026年6月末同业存放款项95000.00亿元。", 9.5e12, "depos_ib_deposits"), EV_MERGED_ONLY, "keep?"),
    ("正确：合并项目写合并名", rf("a3", "2026年6月末吸收存款及同业存放95000.00亿元。", 9.5e12, "depos_ib_deposits"), EV_FULL, "keep"),
    ("正确：子项写子项名", rf("a4", "2026年6月末吸收存款89000.00亿元。", 8.9e12, "depos"), EV_FULL, "keep"),
    ("正确：同业存放子项", rf("a5", "2026年6月末同业和其他金融机构存放款项6000.00亿元。", 6.0e11, "depos_oth_bfi"), EV_FULL, "keep"),
    ("正确：同业存放子项（及 / 其它 写法）", rf("a6", "2026年6月末同业及其它金融机构存放款项6000.00亿元。", 6.0e11, "depos_oth_bfi"), EV_FULL, "keep"),
    # ---- k12 会不会放过真正的绑定错误
    ("错误 A：记录里有 depos=89000，模型却把合并值 95000 说成吸收存款", rf("b1", "2026年6月末吸收存款95000.00亿元。", 9.5e12, "depos_ib_deposits"), EV_FULL, "detect"),
    ("错误 A'：记录里有 depos_oth_bfi=6000，把合并值说成同业存放款项", rf("b2", "2026年6月末同业存放款项95000.00亿元。", 9.5e12, "depos_ib_deposits"), EV_FULL, "detect"),
    ("错误 B：所引字段只是同业存放，正文说吸收存款", rf("b3", "2026年6月末吸收存款6000.00亿元。", 6.0e11, "depos_oth_bfi"), EV_FULL, "detect"),
    ("错误 C：所引字段是吸收存款，正文说合并名", rf("b4", "2026年6月末吸收存款及同业存放89000.00亿元。", 8.9e12, "depos"), EV_FULL, "detect"),
    ("错误 D：所引字段是同业存放，正文说合并名", rf("b5", "2026年6月末吸收存款及同业存放6000.00亿元。", 6.0e11, "depos_oth_bfi"), EV_FULL, "detect"),
    ("错误 E：所引字段是吸收存款，正文说同业存放", rf("b6", "2026年6月末同业存放款项89000.00亿元。", 8.9e12, "depos"), EV_FULL, "detect"),
    ("错误 F：两个数并列，吸收存款写成合并值", rf("b7", "2026年6月末吸收存款95000.00亿元、同业存放款项6000.00亿元。", 9.5e12, "depos_ib_deposits"),
     {**EV_FULL}, "detect"),
    # 类似的合并项目：应收票据及应收账款
    ("合并项目类比：应收票据及应收账款 写成 应收账款（记录里有 accounts_receiv=90）", rf("c1", "2026年6月末应收账款120.00亿元。", 1.2e10, "accounts_receiv_bill"), EV_FULL, "detect"),
    ("合并项目类比：写合并名", rf("c2", "2026年6月末应收票据及应收账款120.00亿元。", 1.2e10, "accounts_receiv_bill"), EV_FULL, "keep"),
    # ---- 同义归一化有没有制造新漏检
    ("利息收入 ≠ 利息净收入：字段 int_income，正文利息净收入", rf("s1", "2026年上半年利息净收入2400.00亿元。", 2.4e11, "int_income", BI), EV_FULL, "detect"),
    ("手续费及佣金收入 ≠ 净收入：字段 n_commis_income，正文 收入", rf("s2", "2026年上半年手续费及佣金收入380.00亿元。", 3.8e10, "n_commis_income", BI), EV_FULL, "detect"),
    ("字段 comm_income，正文 净收入", rf("s3", "2026年上半年手续费及佣金净收入420.00亿元。", 4.2e10, "comm_income", BI), EV_FULL, "detect"),
    ("字段 comm_income，正文 手续费净收入（简写）", rf("s4", "2026年上半年手续费净收入420.00亿元。", 4.2e10, "comm_income", BI), EV_FULL, "detect"),
    ("其他业务收入 ≠ 其他业务净收益：字段 oth_b_income，正文 其他业务净收益", rf("s5", "2026年上半年其他业务净收益5.00亿元。", 5.0e8, "oth_b_income", BI), EV_FULL, "detect"),
    ("汇兑收益 = 汇兑净收益（同义，应放行）", rf("s6", "2026年上半年汇兑收益20.00亿元。", 2.0e9, "forex_gain", BI), EV_FULL, "keep"),
    ("投资净收益 = 投资收益（同义，应放行）", rf("s7", "2026年上半年投资净收益120.00亿元。", 1.2e10, "invest_income", BI), EV_FULL, "keep"),
    ("赔付支出 = 赔付总支出（应放行）", rf("s8", "2026年上半年赔付支出1600.00亿元。", 1.6e11, "compens_payout", BI), EV_FULL, "keep"),
    ("利息收入 写成 利息支出（应检出）", rf("s9", "2026年上半年利息支出2400.00亿元。", 2.4e11, "int_income", BI), EV_FULL, "detect"),
    ("利息净收入 的数：字段 int_income − int_exp 不是单字段，这里把 int_exp 说成利息净收入（应检出）", rf("s10", "2026年上半年利息净收入1300.00亿元。", 1.3e11, "int_exp", BI), EV_FULL, "detect"),
    ("款项↔款：卖出回购金融资产款 写成 卖出回购金融资产款项（同义，应放行）", rf("s11", "2026年6月末卖出回购金融资产款项2000.00亿元。", 2.0e11, "sold_for_repur_fa"),
     {BB: {**EV_FULL[BB], "sold_for_repur_fa": 2.0e11, "_units": {**EV_FULL[BB]["_units"], "sold_for_repur_fa": "元"}}}, "keep"),
]


@pytest.mark.parametrize("why,claim,ev,want", CASES, ids=[c["local_id"] for _, c, _, _ in CASES])
def test_u13r2_case(why, claim, ev, want):
    s, notes = st(claim, ev)
    if want in ("keep", "keep?"):                       # a1 / a2（只有合并项目）本轮要求放行
        assert s == "verified", (why, notes)
    elif claim["local_id"] == "b7":                     # 并列的 6000 亿没有出处，harness 层先拦下
        assert s != "verified", (why, s)
    else:
        assert s == "binding_mismatch", (why, s, notes)
