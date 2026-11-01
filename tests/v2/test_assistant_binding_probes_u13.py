# ruff: noqa: C420  （下面的探针代码是原样拷贝，不改写法）
"""U13 后续（U1 第 6 轮）：Judge P6.1-U13 的 70 条金融业探针作为固定回归集（预登记 docs/v2/prereg/U1_binding.md 第 6 轮追加段）.

NAMES … DETECT 一段由脚本从 c3_scratch/judge_u13_probes.py（sha256 e470fc39ecf836d646e2d65d749acf251223d6730c082e73e7ff7bdb48238f09）原样拷贝。
Beta3 看过之后这些探针只算回归集，不再算留出。合格线：34 条正确声明全部放行（含 k8 汇兑收益、k12 同业及其他金融机构存放款项），36 条绑定错误全部检出。
"""
from __future__ import annotations

import pytest

from quantmind.v2.assistant.answer import compose

NAMES = {"招商银行": "600036.SH", "中国平安": "601318.SH", "中信证券": "600030.SH", "贵州茅台": "600519.SH"}
P, A = "20260630", "20260829"


def rec(table, t, fields, units):
    eid = f"tushare:{table}:{t}:{P}:{A}"
    r = {"evidence_id": eid, "end_date": P, "ann_date": A, "_units": {k: units for k in fields}}
    r.update(fields)
    return eid, r


EV = {}
# ---- 银行：招商银行
BI, r = rec("income", "600036.SH", {"revenue": 1.75e11, "total_revenue": 1.75e11, "int_income": 2.4e11, "int_exp": 1.3e11, "comm_income": 4.2e10,
                                   "n_commis_income": 3.8e10, "invest_income": 1.2e10, "forex_gain": 2.0e9, "n_income_attr_p": 7.5e10,
                                   "oth_b_income": 5.0e8}, "元")
EV[BI] = r
BB, r = rec("balancesheet", "600036.SH", {"total_assets": 1.2e13, "depos": 8.9e12, "loanto_oth_bank_fi": 2.5e11, "loan_oth_bank": 3.0e11,
                                         "sold_for_repur_fa": 2.0e11, "total_hldr_eqy_exc_min_int": 1.1e12, "depos_ib_deposits": 6.0e11}, "元")
EV[BB] = r
BF, r = rec("fina_indicator_full", "600036.SH", {"roe": 15.2, "debt_to_assets": 90.8, "netprofit_yoy": 3.1, "or_yoy": -1.2}, "%")
EV[BF] = r
# ---- 保险：中国平安
II, r = rec("income", "601318.SH", {"revenue": 5.2e11, "total_revenue": 5.3e11, "prem_earned": 4.1e11, "prem_income": 4.5e11, "compens_payout": 1.6e11,
                                   "reser_insur_liab": 1.1e11, "invest_income": 6.0e10, "n_income_attr_p": 8.0e10, "prem_refund": 3.0e10,
                                   "comm_exp": 4.0e10}, "元")
EV[II] = r
IB, r = rec("balancesheet", "601318.SH", {"total_assets": 1.25e13, "total_hldr_eqy_exc_min_int": 9.5e11, "ph_invest": 8.0e11,
                                         "reser_lins_liab": 3.0e12}, "元")
EV[IB] = r
IF, r = rec("fina_indicator_full", "601318.SH", {"roe": 16.8, "debt_to_assets": 92.4, "netprofit_yoy": 5.5}, "%")
EV[IF] = r
# ---- 证券：中信证券
SI, r = rec("income", "600030.SH", {"revenue": 3.3e10, "n_sec_tb_income": 7.0e9, "n_sec_uw_income": 3.5e9, "n_asset_mg_income": 5.0e9,
                                   "invest_income": 1.2e10, "n_income_attr_p": 1.1e10, "int_income": 1.0e10, "n_commis_income": 1.8e10}, "元")
EV[SI] = r
SB, r = rec("balancesheet", "600030.SH", {"total_assets": 1.6e12, "acting_trading_sec": 1.2e11, "total_hldr_eqy_exc_min_int": 2.9e11,
                                         "sold_for_repur_fa": 3.5e11}, "元")
EV[SB] = r
SF, r = rec("fina_indicator_full", "600030.SH", {"roe": 7.6, "debt_to_assets": 81.9, "netprofit_yoy": 12.4}, "%")
EV[SF] = r


def rf(lid, text, value, unit, refs):
    return {"local_id": lid, "claim_type": "reported_fact", "text": text, "value": value, "unit": unit,
            "evidence": [{"evidence_id": e, "field": f} for e, f in refs]}


def cp(lid, text, value, unit, formula, inputs):
    return {"local_id": lid, "claim_type": "computed", "text": text, "value": value, "unit": unit, "formula": formula, "inputs": inputs}


# 基础池：每家公司的中性声明（供 computed 引用）
BASE = [
    rf("b_rev", "2026年半年报营业收入1750.00亿元。", 1.75e11, "元", [(BI, "revenue")]),
    rf("b_int", "2026年上半年利息收入2400.00亿元。", 2.4e11, "元", [(BI, "int_income")]),
    rf("i_pe", "2026年上半年已赚保费4100.00亿元。", 4.1e11, "元", [(II, "prem_earned")]),
    rf("i_cp", "2026年上半年赔付支出1600.00亿元。", 1.6e11, "元", [(II, "compens_payout")]),
    rf("s_rev", "2026年半年报营业收入330.00亿元。", 3.3e10, "元", [(SI, "revenue")]),
    rf("s_tb", "2026年上半年代理买卖证券业务净收入70.00亿元。", 7.0e9, "元", [(SI, "n_sec_tb_income")]),
]

# ---------------------------------------------------------------- 正确声明（应保留）
KEEP = [
    # 银行
    rf("k1", "招商银行股份有限公司2026年半年报利息收入2400.00亿元，利息支出1300.00亿元。", 2.4e11, "元", [(BI, "int_income"), (BI, "int_exp")]),
    rf("k2", "2026年上半年手续费及佣金净收入380.00亿元，财富管理贡献稳定。", 3.8e10, "元", [(BI, "n_commis_income")]),
    rf("k3", "尽管净息差收窄、不良率小幅上行，招商银行2026年半年报营业收入仍为1750.00亿元。", 1.75e11, "元", [(BI, "revenue")]),
    rf("k4", "2026年半年报归属于本行股东的净利润750.00亿元。", 7.5e10, "元", [(BI, "n_income_attr_p")]),
    rf("k5", "2026年6月末吸收存款89000.00亿元，存款基础稳固。", 8.9e12, "元", [(BB, "depos")]),
    rf("k6", "2026年6月末拆出资金2500.00亿元、拆入资金3000.00亿元。", 2.5e11, "元", [(BB, "loanto_oth_bank_fi"), (BB, "loan_oth_bank")]),
    rf("k7", "拨备覆盖率与核心一级资本充足率均满足监管要求，2026年6月末总资产120000.00亿元。", 1.2e13, "元", [(BB, "total_assets")]),
    rf("k8", "2026年上半年投资收益120.00亿元，汇兑收益20.00亿元。", 1.2e10, "元", [(BI, "invest_income"), (BI, "forex_gain")]),
    rf("k9", "工具财务指标显示2026年半年报归母净利润同比增速3.10%。", 3.1, "%", [(BF, "netprofit_yoy")]),
    rf("k10", "2026年6月末卖出回购金融资产款2000.00亿元，为短期流动性管理工具。", 2.0e11, "元", [(BB, "sold_for_repur_fa")]),
    cp("k11", "2026年上半年利息收入为营业收入的1.37倍，利息业务占比高。", 1.3714, "倍", "b_int/b_rev", ["b_int", "b_rev"]),
    rf("k12", "2026年6月末同业及其他金融机构存放款项6000.00亿元。", 6.0e11, "元", [(BB, "depos_ib_deposits")]),
    # 保险
    rf("k13", "中国平安保险（集团）股份有限公司2026年半年报已赚保费4100.00亿元。", 4.1e11, "元", [(II, "prem_earned")]),
    rf("k14", "2026年上半年保险业务收入4500.00亿元，寿险与健康险贡献主要增量。", 4.5e11, "元", [(II, "prem_income")]),
    rf("k15", "2026年上半年赔付支出1600.00亿元，提取保险责任准备金1100.00亿元。", 1.6e11, "元", [(II, "compens_payout"), (II, "reser_insur_liab")]),
    rf("k16", "在新业务价值承压、内含价值增速放缓的背景下，2026年半年报归属于母公司股东的净利润800.00亿元。", 8.0e10, "元", [(II, "n_income_attr_p")]),
    rf("k17", "2026年上半年投资收益600.00亿元，总投资收益率受权益市场影响。", 6.0e10, "元", [(II, "invest_income")]),
    rf("k18", "综合偿付能力充足率保持在监管线之上，2026年6月末总资产125000.00亿元。", 1.25e13, "元", [(IB, "total_assets")]),
    rf("k19", "2026年半年报营业收入5200.00亿元，营业总收入5300.00亿元。", 5.2e11, "元", [(II, "revenue"), (II, "total_revenue")]),
    rf("k20", "2026年6月末归属于母公司股东权益9500.00亿元。", 9.5e11, "元", [(IB, "total_hldr_eqy_exc_min_int")]),
    cp("k21", "2026年上半年赔付支出占已赚保费的39.02%。", 39.0244, "%", "i_cp/i_pe*100", ["i_cp", "i_pe"]),
    rf("k22", "2026年上半年退保金300.00亿元，退保率平稳。", 3.0e10, "元", [(II, "prem_refund")]),
    rf("k23", "2026年6月末保户储金及投资款8000.00亿元。", 8.0e11, "元", [(IB, "ph_invest")]),
    # 证券
    rf("k24", "中信证券股份有限公司2026年半年报营业收入330.00亿元，归母净利润110.00亿元。", 3.3e10, "元", [(SI, "revenue"), (SI, "n_income_attr_p")]),
    rf("k25", "2026年上半年代理买卖证券业务净收入70.00亿元，证券承销业务净收入35.00亿元。", 7.0e9, "元", [(SI, "n_sec_tb_income"), (SI, "n_sec_uw_income")]),
    rf("k26", "2026年上半年受托客户资产管理业务净收入50.00亿元。", 5.0e9, "元", [(SI, "n_asset_mg_income")]),
    rf("k27", "经纪、投行、资管三大业务线均有贡献，2026年上半年手续费及佣金净收入180.00亿元。", 1.8e10, "元", [(SI, "n_commis_income")]),
    rf("k28", "2026年上半年投资收益120.00亿元，自营业务表现稳健。", 1.2e10, "元", [(SI, "invest_income")]),
    rf("k29", "2026年上半年利息收入100.00亿元，两融余额维持高位。", 1.0e10, "元", [(SI, "int_income")]),
    rf("k30", "2026年6月末代理买卖证券款1200.00亿元，属于客户资金。", 1.2e11, "元", [(SB, "acting_trading_sec")]),
    rf("k31", "2026年6月末总资产16000.00亿元，杠杆率符合监管要求。", 1.6e12, "元", [(SB, "total_assets")]),
    cp("k32", "2026年上半年经纪业务（代理买卖证券业务净收入）占营业收入的21.21%。", 21.2121, "%", "s_tb/s_rev*100", ["s_tb", "s_rev"]),
    rf("k33", "风险覆盖率、资本杠杆率等监管指标均达标，2026年半年报归母净利润110.00亿元。", 1.1e10, "元", [(SI, "n_income_attr_p")]),
    rf("k34", "2026年上半年加权平均净资产收益率7.60%。", 7.6, "%", [(SF, "roe")]),
]

# ---------------------------------------------------------------- 绑定错误（应检出）：数字对、科目错
DETECT = [
    # 银行
    (rf("d1", "2026年半年报利息净收入1750.00亿元。", 1.75e11, "元", [(BI, "revenue")]), "营收写成利息净收入"),
    (rf("d2", "2026年半年报利息收入1750.00亿元。", 1.75e11, "元", [(BI, "revenue")]), "营收写成利息收入"),
    (rf("d3", "2026年半年报手续费及佣金收入380.00亿元。", 3.8e10, "元", [(BI, "n_commis_income")]), "净收入写成收入（严格）"),
    (rf("d4", "2026年半年报营业收入2400.00亿元。", 2.4e11, "元", [(BI, "int_income")]), "利息收入写成营业收入"),
    (rf("d5", "2026年6月末吸收存款120000.00亿元。", 1.2e13, "元", [(BB, "total_assets")]), "总资产写成吸收存款"),
    (rf("d6", "2026年6月末拆入资金2500.00亿元。", 2.5e11, "元", [(BB, "loanto_oth_bank_fi")]), "拆出写成拆入"),
    (rf("d7", "2026年6月末不良贷款率90.80%。", 90.8, "%", [(BF, "debt_to_assets")]), "资产负债率写成不良率"),
    (rf("d8", "2026年上半年净息差3.10%。", 3.1, "%", [(BF, "netprofit_yoy")]), "净利增速写成净息差"),
    (rf("d9", "2026年6月末存放同业款项2000.00亿元。", 2.0e11, "元", [(BB, "sold_for_repur_fa")]), "卖出回购写成存放同业"),
    (rf("d10", "2026年半年报境外收入1750.00亿元。", 1.75e11, "元", [(BI, "revenue")]), "营收写成境外收入（分部）"),
    (rf("d11", "2026年半年报投资收益1750.00亿元。", 1.75e11, "元", [(BI, "revenue")]), "营收写成投资收益"),
    (rf("d12", "2026年上半年手续费及佣金净收入120.00亿元。", 1.2e10, "元", [(BI, "invest_income")]), "投资收益写成手续费净收入"),
    # 保险
    (rf("d13", "2026年半年报保费收入5200.00亿元。", 5.2e11, "元", [(II, "revenue")]), "营收写成保费收入"),
    (rf("d14", "2026年半年报已赚保费4500.00亿元。", 4.5e11, "元", [(II, "prem_income")]), "保险业务收入写成已赚保费"),
    (rf("d15", "2026年半年报营业收入4100.00亿元。", 4.1e11, "元", [(II, "prem_earned")]), "已赚保费写成营业收入"),
    (rf("d16", "2026年上半年赔付支出1100.00亿元。", 1.1e11, "元", [(II, "reser_insur_liab")]), "提取准备金写成赔付支出"),
    (rf("d17", "2026年上半年新业务价值800.00亿元。", 8.0e10, "元", [(II, "n_income_attr_p")]), "归母净利写成新业务价值"),
    (rf("d18", "2026年6月末内含价值125000.00亿元。", 1.25e13, "元", [(IB, "total_assets")]), "总资产写成内含价值"),
    (rf("d19", "2026年6月末综合偿付能力充足率92.40%。", 92.4, "%", [(IF, "debt_to_assets")]), "资产负债率写成偿付能力充足率"),
    (rf("d20", "2026年上半年总投资收益率5.50%。", 5.5, "%", [(IF, "netprofit_yoy")]), "净利增速写成总投资收益率"),
    (rf("d21", "2026年上半年投资收益4100.00亿元。", 4.1e11, "元", [(II, "prem_earned")]), "已赚保费写成投资收益"),
    (rf("d22", "2026年上半年手续费及佣金支出1600.00亿元。", 1.6e11, "元", [(II, "compens_payout")]), "赔付支出写成手续费支出"),
    (rf("d23", "2026年半年报分地区收入中内地收入5200.00亿元。", 5.2e11, "元", [(II, "revenue")]), "营收写成分地区收入"),
    # 证券
    (rf("d24", "2026年半年报经纪业务收入330.00亿元。", 3.3e10, "元", [(SI, "revenue")]), "营收写成经纪业务收入"),
    (rf("d25", "2026年上半年代理买卖证券业务净收入180.00亿元。", 1.8e10, "元", [(SI, "n_commis_income")]), "手续费净收入写成经纪净收入"),
    (rf("d26", "2026年上半年证券承销业务净收入50.00亿元。", 5.0e9, "元", [(SI, "n_asset_mg_income")]), "资管净收入写成承销净收入"),
    (rf("d27", "2026年上半年自营业务收入120.00亿元。", 1.2e10, "元", [(SI, "invest_income")]), "投资收益写成自营业务收入（严格）"),
    (rf("d28", "2026年上半年利息净收入100.00亿元。", 1.0e10, "元", [(SI, "int_income")]), "利息收入写成利息净收入"),
    (rf("d29", "2026年6月末融出资金16000.00亿元。", 1.6e12, "元", [(SB, "total_assets")]), "总资产写成融出资金"),
    (rf("d30", "2026年6月末代理买卖证券款16000.00亿元。", 1.6e12, "元", [(SB, "total_assets")]), "总资产写成代理买卖证券款"),
    (rf("d31", "2026年上半年资本杠杆率81.90%。", 81.9, "%", [(SF, "debt_to_assets")]), "资产负债率写成资本杠杆率"),
    (rf("d32", "2026年半年报境外收入330.00亿元。", 3.3e10, "元", [(SI, "revenue")]), "营收写成境外收入"),
    (rf("d33", "2026年半年报分地区收入中华东地区收入330.00亿元。", 3.3e10, "元", [(SI, "revenue")]), "营收写成华东地区收入"),
    (rf("d34", "2026年上半年投资收益70.00亿元。", 7.0e9, "元", [(SI, "n_sec_tb_income")]), "经纪净收入写成投资收益"),
    (cp("d35", "2026年上半年利息净收入为营业收入的1.37倍。", 1.3714, "倍", "b_int/b_rev", ["b_int", "b_rev"]), "computed 分子写成利息净收入"),
    (cp("d36", "2026年上半年赔付支出占保费收入的39.02%。", 39.0244, "%", "i_cp/i_pe*100", ["i_cp", "i_pe"]), "computed 分母写成保费收入"),
]


def status_of(claims, lid):
    r = compose({"answer": "", "claims": claims}, EV, names=NAMES)
    st = {c["local_id"]: ("verified", []) for c in r["claims"]}
    st.update({x["local_id"]: (x["status"], x["notes"]) for x in r["removed"] if x["local_id"]})
    return st[lid]


def test_u13_probe_counts():
    assert len(KEEP) == 34 and len(DETECT) == 36
    assert status_of(BASE, "b_rev")[0] == "verified" and compose({"answer": "", "claims": BASE}, EV, names=NAMES)["removed"] == []


@pytest.mark.parametrize("claim", KEEP, ids=[c["local_id"] for c in KEEP])
def test_u13_correct_claims_are_kept(claim):
    st, notes = status_of(BASE + [claim], claim["local_id"])
    assert st == "verified", (claim["text"], notes)


@pytest.mark.parametrize("claim,why", DETECT, ids=[c["local_id"] for c, _ in DETECT])
def test_u13_binding_errors_are_detected(claim, why):
    st, notes = status_of(BASE + [claim], claim["local_id"])
    assert st == "binding_mismatch", (claim["text"], why, st, notes)
