"""D1 盘前作战（quantmind/v2/premarket/ 与 /api/v2/premarket/*）：离线单元测试.

全部用合成输入（下面 _inputs() 里手写的几只股票，只是测试输入，不是任何真实数据），不读数据湖、不联网、不调用 LLM。
覆盖：申报单位取整（四个板块）、费用、挂单区间不超出涨跌停、仓位 = min(波动目标, 凯利上限, 单票上限) 与剩余额度、
候选过滤与排除原因、每条建议的证据编号、缺数据写 None 与原因、态势 → 风格映射的标注、接口只读 / 只接受本机 / 输入校验。
"""
from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path

import pandas as pd
import pytest

from quantmind.line_a.sim_account import LOT, board_of, limit_pct, limit_price
from quantmind.v2.premarket import build as pb
from quantmind.v2.premarket import sizing as sz

REPO = Path(__file__).resolve().parents[2]
AS_OF = pd.Timestamp("2026-10-23")
NEXT = pd.Timestamp("2026-10-26")
PILLARS = ("fundamental", "events", "flow", "price")


@pytest.fixture(scope="module")
def cfg():
    return pb.load_cfg()


@pytest.fixture(scope="module")
def ecfg():
    from quantmind.v2.exits.config import load_config
    return load_config()


# ---------------------------------------------------------------------------- 合成输入
def _drivers(feature: str, value: float, sub: float, contrib: float) -> str:
    return json.dumps([{"feature": feature, "value": value, "subscore": sub, "direction": 1, "contribution": contrib}])


def _row(comp: float, n_pillars: int = 4, unk: str = "") -> dict:
    r = {"in_pool": True, "industry_sw_l1": "测试行业", "composite_eqw": comp, "composite_label": "等权合成（测试）",
         "veto": False, "veto_rules": "", "veto_unknown": unk}
    for i, p in enumerate(PILLARS):
        on = i < n_pillars
        r[f"score_{p}"] = (comp + i) if on else math.nan
        r[f"coverage_{p}"] = 1.0 if on else 0.0
        r[f"n_{p}"] = 2 if on else 0
        r[f"drivers_{p}"] = _drivers(f"f_{p}_good", 0.12, 0.8, 0.3) if on and i % 2 == 0 else (
            _drivers(f"f_{p}_bad", -0.05, 0.2, -0.2) if on else "[]")
    return r


def _feat(close=10.0, atr=0.4, support=9.8, sigma=0.30, st=0.0, traded=1.0) -> dict:
    return {"p_close": close, "p_atr14": atr, "p_support_20d": support, "p_har_vol20_ann": sigma, "p_beta_252": 1.1,
            "p_gap_p95_250": 0.03, "p_atr14_pct": atr / close if close else math.nan, "p_mdd_60d": -0.12, "e_st": st,
            "p_traded_today": traded, "p_resist_20d": close * 1.05, "p_pivot_s1": close * 0.98, "p_pivot_r1": close * 1.02}


SPEC = {   # ticker: (综合分, 维度数, 特征, ENS 百分位, 备注)
    "600001.SH": (80, 4, _feat(), 95.0),                                          # 主板，正常
    "688001.SH": (78, 4, _feat(close=37.0, atr=1.5, support=36.0, sigma=0.45), 92.0),   # 科创板
    "830001.BJ": (76, 4, _feat(close=12.3, atr=0.6, support=12.0, sigma=0.50), 91.0),   # 北交所
    "300001.SZ": (74, 4, _feat(close=20.0, atr=0.8, support=19.0, sigma=0.40), 93.0),   # 创业板
    "600002.SH": (99, 4, _feat(), 99.0),                                          # 否决命中
    "600003.SH": (98, 4, _feat(st=1.0), 99.0),                                    # ST
    "600004.SH": (97, 4, _feat(), 99.0),                                          # 已持有
    "600005.SH": (96, 4, _feat(close=11.0), 99.0),                                # 收盘封涨停（涨停价 11.00）
    "600006.SH": (95, 4, _feat(), 5.0),                                           # ENS 低分位：μ < 0
    "600007.SH": (94, 4, _feat(traded=0.0), 99.0),                                # 停牌
    "600008.SH": (93, 2, _feat(), 99.0),                                          # 只有 2 个维度
    "600009.SH": (72, 4, _feat(), None),                                          # 不在 ENS 截面
}


def _inputs(**over) -> pb.PlanInputs:
    sc = pd.DataFrame({t: _row(v[0], v[1], unk="R9（测试：数据不足）" if t == "300001.SZ" else "") for t, v in SPEC.items()}).T
    for c in sc.columns:
        if c.startswith(("score_", "coverage_", "composite_eqw")):
            sc[c] = sc[c].astype(float)
    sc["in_pool"] = sc["in_pool"].astype(bool)
    ft = pd.DataFrame({t: v[2] for t, v in SPEC.items()}).T.astype(float)
    ens = pd.DataFrame({"pct": [v[3] for v in SPEC.values() if v[3] is not None]},
                       index=[t for t, v in SPEC.items() if v[3] is not None])
    ens.attrs = {"source": "测试 ENS", "score_date": "2026-10-23", "interim": True, "evidence_id": "f3:ens_20d:2026-10-23"}
    bins = {b: {"mean": (-0.01 if b < 5 else 0.004 + 0.002 * (b - 5)), "se": 0.002, "n": 50,
                "pct_range": [b * 10, (b + 1) * 10]} for b in range(10)}
    expected = {"n_bins": 10, "z": 1.0, "horizon": 20, "n_dates": 57, "evidence_id": "calc:expected_map:test:exit<=2026-10-23",
                "caveats": [], "bins": bins}
    regime = {"state": "high_vol_defense", "state_cn": "高波防御", "raw_state": "high_vol_defense", "raw_state_cn": "高波防御",
              "days_in_state": 4, "warmup": False, "hit_high_vol": True, "hit_crisis": False, "hs300_vs_ma20": -0.02}
    veto = pd.DataFrame({"ticker": ["600002.SH"], "rule": ["V1_test"], "evidence_id": ["pillars:test:2026-10-23:600002.SH:veto:V1_test"]})
    defs = {f"f_{p}_{k}": {"definition": f"测试特征 {p} {k}", "unit": "比例", "direction": 1, "pillar": p}
            for p in PILLARS for k in ("good", "bad")}
    kw = {"as_of": AS_OF, "next_session": NEXT, "regime": regime, "regime_file": "regime_test.parquet", "regime_rule": "regime-test",
          "scores": sc, "veto": veto, "features": ft, "pillars_rule": "pillars-test", "feature_defs": defs, "ens": ens, "expected": expected,
          "limit_up_close": {"600005.SH": 11.0, "600001.SH": 11.0}, "limit_source": "stk_limit_test:20261023",
          "names": {t: f"样本{i}" for i, t in enumerate(SPEC)}, "notes": []}
    kw.update(over)
    return pb.PlanInputs(**kw)


def _diag(mv: float = 30000.0) -> dict:
    return {"account": {"id": "t1", "name": "测试"}, "summary": {"坚定持有": 1}, "interim_notice": "测试：持仓诊断是 interim",
            "config_version": "exits-test",
            "holdings": [{"ticker": "600004.SH", "name": "样本6", "action": "坚定持有", "triggered_rules": [], "reason": "没有规则触发",
                          "suggested_shares": None, "sell_fraction": None, "estimated_sell": None,
                          "price_levels": {"stop": 9.2, "take_profit": None}, "execution": None, "skipped": [],
                          "position": {"shares": 3000, "close": 10.0, "market_value": mv, "unrealized_pct": 0.05},
                          "evidence_ids": ["holding:600004.SH:2026-10-23"]}]}


def _plan(cfg, ecfg, **kw):
    inp = kw.pop("inp", None) or _inputs()
    return pb.build_plan(inp, cfg=cfg, exits_cfg=ecfg, **kw)


# ---------------------------------------------------------------------------- 纯函数
COSTS = {"commission_rate": 0.00025, "min_commission": 5.0, "transfer_rate": 0.00001}


def test_buy_fees_min_commission_transfer_no_stamp():
    f = sz.buy_fees(10000.0, COSTS)
    assert f["commission"] == pytest.approx(5.0) and f["transfer"] == pytest.approx(0.1) and f["stamp"] == 0.0
    f = sz.buy_fees(100000.0, COSTS)
    assert f["commission"] == pytest.approx(25.0) and f["total"] == pytest.approx(26.0)
    assert sz.buy_fees(0.0, COSTS)["total"] == 0.0


def test_sell_stamp_rate_matches_spec():
    """卖出印花税 0.05%（2023-08-28 起）：费用模型来自 exits.costs（持仓诊断的卖出估算用它）。"""
    from quantmind.backtest.wf_costs import stamp_duty_rate
    assert stamp_duty_rate(pd.Timestamp("2026-10-26")) == pytest.approx(0.0005)


@pytest.mark.parametrize("ticker,price", [("600001.SH", 10.0), ("300001.SZ", 20.0), ("688001.SH", 37.0), ("830001.BJ", 12.3)])
@pytest.mark.parametrize("cap", [3000.0, 8000.0, 15000.0, 100000.0])
def test_lot_rounding_by_board(ticker, price, cap, cfg):
    s = sz.size_position(sigma=0.02, mu=0.05, mu_lower=0.04, capital=cap * 10, budget_left=cap, price=price, ticker=ticker,
                        p=cfg["sizing"], costs=COSTS)
    lo, step = LOT[board_of(ticker)]
    n = s["shares"]
    assert n == int(n) and n >= 0
    if n:
        assert n >= lo and (n - lo) % step == 0
        if board_of(ticker) in ("MAIN", "CHINEXT"):
            assert n % 100 == 0
        assert s["cash_needed"] == pytest.approx(n * price + sz.buy_fees(n * price, COSTS)["total"])
        assert s["cash_needed"] <= s["value"] + 1e-6                   # 连费用一起付得起
        nxt = n + step                                                 # 多买一个单位就超出
        assert nxt * price + sz.buy_fees(nxt * price, COSTS)["total"] > s["value"]
    else:
        assert any("买不起一个最小申报单位" in r for r in s["reasons"])


def test_star_board_increments_by_one_share(cfg):
    s = sz.size_position(sigma=0.02, mu=0.05, mu_lower=0.04, capital=1e6, budget_left=10000.0, price=37.0, ticker="688001.SH",
                        p=cfg["sizing"], costs=COSTS)
    # 10000 元：270 股 × 37 = 9990 + 佣金 5 + 过户费 0.10 = 9995.10 ≤ 10000；271 股超出。按 1 股递增，不是 100 股
    assert s["shares"] == 270 and s["lot"] == {"board": "STAR", "min": 200, "step": 1}
    s = sz.size_position(sigma=0.02, mu=0.05, mu_lower=0.04, capital=1e6, budget_left=7000.0, price=37.0, ticker="688001.SH",
                        p=cfg["sizing"], costs=COSTS)
    assert s["shares"] == 0                                             # 不足 200 股不买


def test_sizing_formula_min_of_three(cfg):
    p = cfg["sizing"]
    sigma, mu = 0.30, 0.01
    s = sz.size_position(sigma=sigma, mu=mu, mu_lower=0.005, capital=1e6, budget_left=None, price=10.0, ticker="600001.SH",
                        p=p, costs=COSTS)
    w_vt = p["vol_target_name"] / sigma
    w_k = p["kelly_fraction"] * mu / (sigma ** 2 * p["kelly_horizon_td"] / 252)
    assert s["w_vol_target"] == pytest.approx(w_vt) and s["w_kelly"] == pytest.approx(w_k)
    assert s["weight"] == pytest.approx(min(w_vt, w_k, p["max_weight_name"]))
    assert s["binding"] == {w_vt: "波动目标", w_k: "凯利上限", p["max_weight_name"]: "单票上限"}[min(w_vt, w_k, p["max_weight_name"])]
    assert s["value"] == pytest.approx(s["weight"] * 1e6)
    s = sz.size_position(sigma=0.05, mu=0.2, mu_lower=0.1, capital=1e6, budget_left=None, price=10.0, ticker="600001.SH", p=p, costs=COSTS)
    assert s["binding"] == "单票上限" and s["weight"] == pytest.approx(p["max_weight_name"])


def test_kelly_zero_when_mu_not_positive(cfg):
    for mu in (0.0, -0.01):
        s = sz.size_position(sigma=0.3, mu=mu, mu_lower=mu - 0.01, capital=1e6, budget_left=None, price=10.0, ticker="600001.SH",
                            p=cfg["sizing"], costs=COSTS)
        assert s["w_kelly"] == 0.0 and s["weight"] == 0.0 and s["shares"] == 0
        assert any("凯利上限为 0" in r for r in s["reasons"])


def test_sizing_budget_binds(cfg):
    s = sz.size_position(sigma=0.3, mu=0.02, mu_lower=0.01, capital=1e6, budget_left=5000.0, price=10.0, ticker="600001.SH",
                        p=cfg["sizing"], costs=COSTS)
    assert s["binding"] == "剩余额度" and s["value"] == pytest.approx(5000.0) and s["shares"] == 400
    s = sz.size_position(sigma=0.3, mu=0.02, mu_lower=0.01, capital=1e6, budget_left=0.0, price=10.0, ticker="600001.SH",
                        p=cfg["sizing"], costs=COSTS)
    assert s["shares"] == 0 and any("剩余额度已用完" in r for r in s["reasons"])


def test_sizing_missing_inputs_are_none_with_reason(cfg):
    s = sz.size_position(sigma=None, mu=0.02, mu_lower=0.01, capital=1e6, budget_left=None, price=10.0, ticker="600001.SH",
                        p=cfg["sizing"], costs=COSTS)
    assert s["weight"] is None and s["shares"] is None and s["reasons"]
    s = sz.size_position(sigma=0.3, mu=None, mu_lower=None, capital=1e6, budget_left=None, price=10.0, ticker="600001.SH",
                        p=cfg["sizing"], costs=COSTS)
    assert s["w_kelly"] is None and s["weight"] is None and "凯利上限无法计算" in s["reasons"][0]
    s = sz.size_position(sigma=0.3, mu=0.02, mu_lower=0.01, capital=None, budget_left=None, price=10.0, ticker="600001.SH",
                        p=cfg["sizing"], costs=COSTS)
    assert s["weight"] is not None and s["value"] is None and s["shares"] is None and "没有本金" in s["reasons"][-1]


@pytest.mark.parametrize("ticker,close,atr,support", [
    ("600001.SH", 10.0, 0.4, 9.8), ("600001.SH", 10.0, 2.0, None), ("300001.SZ", 20.0, 6.0, 1.0), ("688001.SH", 37.0, 9.0, 20.0),
    ("830001.BJ", 12.3, 5.0, None), ("600001.SH", 10.0, 0.4, 10.5)])
def test_entry_zone_within_limits(ticker, close, atr, support, cfg):
    lim = sz.next_limits(ticker, close, NEXT, False)
    pct = limit_pct(ticker, NEXT, False)
    assert lim["up"] == limit_price(close, pct, True) and lim["down"] == limit_price(close, pct, False)
    z = sz.entry_zone(ticker, close, atr, support, lim, cfg["entry"])
    assert lim["down"] - 1e-9 <= z["low"] <= z["high"] <= lim["up"] + 1e-9
    assert round(z["low"] * 100) == pytest.approx(z["low"] * 100) and round(z["high"] * 100) == pytest.approx(z["high"] * 100)
    expect_low = max(close - cfg["entry"]["atr_low"] * atr, support if support is not None else -math.inf)
    expect_high = close + cfg["entry"]["atr_high"] * atr
    if expect_low < lim["down"]:
        assert "下沿截到跌停价" in z["clipped"]
    if expect_low <= expect_high and lim["down"] <= expect_low:
        assert z["low"] == pytest.approx(math.ceil(round(expect_low * 100, 6)) / 100)
    assert z["high"] == pytest.approx(min(math.floor(round(expect_high * 100, 6)) / 100, lim["up"]))


def test_entry_zone_missing_atr():
    z = sz.entry_zone("600001.SH", 10.0, None, 9.8, {"up": 11.0, "down": 9.0}, {"atr_low": 1.0, "atr_high": 0.0, "tick": 0.01})
    assert z["low"] is None and z["high"] is None and "ATR14" in z["reason"]


def test_reference_stop_same_as_exits_r1(ecfg):
    r1 = ecfg["rules"]["R1_atr_stop"]
    s = sz.reference_stop(10.0, 0.2, r1)
    a, b = 10.0 - r1["hard_stop_atr_m"] * 0.2, 10.0 * (1 - r1["hard_stop_pct"])
    assert s["stop"] == pytest.approx(round(max(a, b) if r1["hard_stop_combine"] == "tighter" else min(a, b), 2))
    s = sz.reference_stop(10.0, 0.2, r1 | {"hard_stop_min_pct": 0.05})
    assert s["stop"] <= 9.5 + 1e-9
    assert sz.reference_stop(None, 0.2, r1)["stop"] is None


# ---------------------------------------------------------------------------- 计划
def test_candidates_filters_and_reasons(cfg, ecfg):
    p = _plan(cfg, ecfg, diag=_diag(), capital=200000.0)
    c = p["candidates"]
    rows = {r["ticker"] for r in c["rows"]}
    ex = {t: k for k, v in c["excluded"].items() for t in v["examples"]}
    assert rows == {"600001.SH", "688001.SH", "830001.BJ", "300001.SZ"}
    assert "否决" in ex["600002.SH"] and "ST" in ex["600003.SH"] and "已有持仓" in ex["600004.SH"]
    assert "封涨停" in ex["600005.SH"] and "凯利上限为 0" in ex["600006.SH"] and "停牌" in ex["600007.SH"]
    assert "维度少于" in ex["600008.SH"] and "凯利上限为 0" in ex["600009.SH"]
    assert [r["rank"] for r in c["rows"]] == list(range(1, len(c["rows"]) + 1))
    comps = [r["composite"] for r in c["rows"]]
    assert comps == sorted(comps, reverse=True)


def test_boards_filter(cfg, ecfg):
    p = _plan(cfg, ecfg, account={"id": "t1", "style_preference": "稳健", "capital": 200000.0, "boards": ["MAIN"]})
    assert {r["board"] for r in p["candidates"]["rows"]} == {"MAIN"}
    assert any("没开通" in k for k in p["candidates"]["excluded"])


def test_every_suggestion_has_evidence(cfg, ecfg):
    p = _plan(cfg, ecfg, diag=_diag(), capital=200000.0)
    assert p["regime"]["evidence_id"] and p["style"]["evidence_id"]
    for r in p["candidates"]["rows"]:
        assert r["evidence_ids"] and any(e.startswith(f"pillars:pillars-test:2026-10-23:{r['ticker']}") for e in r["evidence_ids"])
        assert "f3:ens_20d:2026-10-23" in r["evidence_ids"] and "calc:expected_map:test:exit<=2026-10-23" in r["evidence_ids"]
        for pl in r["pillars"].values():
            for d in pl["drivers"]:
                assert d["evidence_id"] == f"pillars:pillars-test:2026-10-23:{r['ticker']}:{d['feature']}"
        for x in r["logic"] + r["risks"]:
            assert x["evidence_ids"], x
    for h in p["holdings"]["rows"]:
        assert h["evidence_ids"]


def test_logic_and_risk_texts_trace_to_drivers(cfg, ecfg):
    p = _plan(cfg, ecfg, capital=200000.0)
    r = next(x for x in p["candidates"]["rows"] if x["ticker"] == "600001.SH")
    assert any("f_fundamental_good" in x["text"] for x in r["logic"])
    assert any("f_events_bad" in x["text"] for x in r["risks"])
    r = next(x for x in p["candidates"]["rows"] if x["ticker"] == "300001.SZ")
    assert any(x["kind"] == "veto_unknown" for x in r["risks"])


def test_budget_sequential_and_cap(cfg, ecfg):
    cap = 200000.0
    p = _plan(cfg, ecfg, diag=_diag(mv=30000.0), capital=cap)
    b = p["candidates"]["budget"]
    expo = cfg["style_by_regime"]["high_vol_defense"]["exposure_cap"]
    assert b["cap_amount"] == pytest.approx(cap * expo) and b["available_before"] == pytest.approx(cap * expo - 30000.0)
    used = sum(r["sizing"]["cash_needed"] or 0 for r in p["candidates"]["rows"])
    assert used <= b["available_before"] + 1e-6
    assert b["left_after"] == pytest.approx(b["available_before"] - used)
    for r in p["candidates"]["rows"]:
        s = r["sizing"]
        if s["shares"]:
            assert r["entry"]["low"] <= s["inputs"]["price"] <= r["entry"]["high"]   # 按挂单上沿估金额（保守）


def test_holdings_over_cap_blocks_new_buys(cfg, ecfg):
    p = _plan(cfg, ecfg, diag=_diag(mv=150000.0), capital=200000.0)
    assert p["holdings"]["note"] and "新开仓额度为 0" in p["holdings"]["note"]
    assert all(not r["sizing"]["shares"] for r in p["candidates"]["rows"])


def test_style_mapping_is_labelled_rule(cfg, ecfg):
    from quantmind.v2.regime import load_cfg as rcfg
    states = set(rcfg()["states"])
    assert states <= set(cfg["style_by_regime"])
    assert "现有证据不支持" in cfg["style_label"] and "A5" in cfg["style_label"] and "G3" in cfg["style_label"]
    assert "未经 A5 / G3 验证" not in cfg["style_label"]           # 旧措辞读作“还没检验”，而现有证据其实不支持
    te = ecfg["rules"]["R8_regime_derisk"]["target_exposure"]
    assert cfg["style_by_regime"]["high_vol_defense"]["exposure_cap"] == te["defensive"]
    assert cfg["style_by_regime"]["liquidity_crisis"]["exposure_cap"] == te["crisis"]
    p = _plan(cfg, ecfg, capital=100000.0)
    assert p["style"]["style"] == "稳健" and p["style"]["label"] == cfg["style_label"]
    assert any(x["what"] == "推荐风格与仓位上限" and "现有证据不支持" in x["label"] for x in p["interim"])
    assert any(x["what"] == "凯利上限的 μ" for x in p["interim"])


def test_account_style_note(cfg, ecfg):
    p = _plan(cfg, ecfg, account={"id": "t1", "style_preference": "激进", "capital": 100000.0, "boards": None})
    assert p["style"]["account_style"] == "激进" and "激进" in p["style"]["account_note"]
    assert p["capital"] == 100000.0


def test_missing_regime_and_scores_reported(cfg, ecfg):
    p = _plan(cfg, ecfg, inp=_inputs(regime=None), capital=100000.0)
    assert p["regime"]["state"] is None and p["style"]["style"] is None and p["style"]["reason"]
    assert p["candidates"]["budget"]["cap_amount"] is None                     # 没态势就没有仓位上限，不编数字
    for r in p["candidates"]["rows"]:
        assert r["sizing"]["value"] is not None                                # 单票公式照常，只是没有总额度
    p = _plan(cfg, ecfg, inp=_inputs(scores=None), capital=100000.0)
    assert p["candidates"]["rows"] == [] and p["candidates"]["reason"]


def test_missing_ens_and_limits(cfg, ecfg):
    p = _plan(cfg, ecfg, inp=_inputs(ens=None, limit_up_close=None), capital=100000.0)
    ex = p["candidates"]["excluded"]
    assert any("没有按凯利上限过滤" in k for k in ex) and any("没有排除收盘封涨停" in k for k in ex)
    for r in p["candidates"]["rows"]:
        assert r["ens"]["pct"] is None and r["ens"]["reason"] and r["sizing"]["weight"] is None
    p = _plan(cfg, ecfg, inp=_inputs(next_session=None), capital=100000.0)
    for r in p["candidates"]["rows"]:
        assert r["limits"]["up"] is None and r["entry"]["low"] is not None    # 没有下一交易日：不截涨跌停，照实标 source


def test_no_account_holdings_section(cfg, ecfg):
    p = _plan(cfg, ecfg, capital=100000.0)
    assert p["holdings"]["status"] == "no_account" and p["holdings"]["rows"] == []
    p = _plan(cfg, ecfg, capital=100000.0, holdings_reason="本机持仓库尚未创建")
    assert p["holdings"]["status"] == "unavailable" and p["holdings"]["reason"] == "本机持仓库尚未创建"


def test_plan_json_has_no_nan(cfg, ecfg):
    p = _plan(cfg, ecfg, diag=_diag(), capital=200000.0)
    json.dumps(p, allow_nan=False, ensure_ascii=False)


def test_plan_is_deterministic(cfg, ecfg):
    a = _plan(cfg, ecfg, diag=_diag(), capital=200000.0)
    b = _plan(cfg, ecfg, diag=_diag(), capital=200000.0)
    assert a == b


# ---------------------------------------------------------------------------- 隐私与写入
SRC = [REPO / "quantmind/v2/premarket/build.py", REPO / "quantmind/v2/premarket/sizing.py", REPO / "quantmind/v2/api/premarket.py"]


def test_no_llm_or_network_in_premarket_sources():
    bad = re.compile(r"deepseek|openai|anthropic|requests|httpx|urllib|aiohttp|socket|llm", re.I)
    for f in SRC:
        code = "\n".join(ln for ln in f.read_text(encoding="utf-8").splitlines() if ln.strip().startswith(("import", "from")))
        assert not bad.search(code), f


def test_premarket_sources_do_not_write_files():
    bad = re.compile(r"\.to_parquet\(|\.to_csv\(|write_text\(|open\([^)]*['\"]w|\.mkdir\(")
    for f in SRC:
        assert not bad.search(f.read_text(encoding="utf-8")), f


# ---------------------------------------------------------------------------- 接口
@pytest.fixture
def client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from quantmind.v2.api import include
    from quantmind.v2.api import premarket as pm_api
    app = FastAPI()
    include(app, pm_api.router)
    calls = []

    def loader(d):
        calls.append(d)
        if d == "2026-10-24":
            return _inputs(regime=None, scores=None, notes=["测试：不是交易日"])
        return _inputs()

    def diag_fn(account, as_of):
        if account == "missing":
            return None, None, "账户 missing 不存在"
        return {"id": account, "name": "测试", "style_preference": "稳健", "capital": 200000.0, "boards": None}, _diag(), None

    app.dependency_overrides[pm_api.get_inputs_dep] = lambda: loader
    app.dependency_overrides[pm_api.get_account_diag_dep] = lambda: diag_fn
    c = TestClient(app)
    c.calls = calls
    return c


def test_router_is_get_only():
    from quantmind.v2.api.premarket import router
    for r in router.routes:
        assert r.path.startswith("/api/v2/premarket") and set(r.methods) <= {"GET", "HEAD"}, (r.path, r.methods)


def test_api_plan(client):
    r = client.get("/api/v2/premarket/2026-10-23", headers={"X-QM-Capital": "200000"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["as_of"] == "2026-10-23" and j["capital_source"] == "请求头 X-QM-Capital" and j["holdings"]["status"] == "no_account"
    assert j["capital"] == 200000.0 and r.headers.get("cache-control") == "no-store"     # 本金是个人数据：不缓存
    # 没指定账户：600004.SH 不算“已持有”，照常进候选
    assert {x["ticker"] for x in j["candidates"]["rows"]} == {"600001.SH", "688001.SH", "830001.BJ", "300001.SZ", "600004.SH"}
    r0 = client.get("/api/v2/premarket/2026-10-23")
    assert "cache-control" not in r0.headers and r0.json()["capital"] is None                 # 没有本金、没有账户：公开部分
    r1 = client.get("/api/v2/premarket/2026-10-23?capital=200000")
    assert r1.json()["capital"] is None and r1.json()["capital_source"] is None               # 查询串里的本金不再被读取
    r = client.get("/api/v2/premarket/2026-10-23?account=t1")
    assert r.status_code == 200 and r.headers.get("cache-control") == "no-store"
    j = r.json()
    assert "600004.SH" not in {x["ticker"] for x in j["candidates"]["rows"]}
    assert j["account"]["id"] == "t1" and j["capital_source"] == "账户本金" and j["holdings"]["rows"][0]["ticker"] == "600004.SH"


def test_api_validation(client):
    assert client.get("/api/v2/premarket/2026-13-45").status_code == 400
    assert client.get("/api/v2/premarket/20261023").status_code == 400
    assert client.get("/api/v2/premarket/2099-01-02").status_code == 400
    assert client.get("/api/v2/premarket/2026-10-23", headers={"X-QM-Capital": "-5"}).status_code == 422
    assert client.get("/api/v2/premarket/2026-10-23", headers={"X-QM-Capital": "abc"}).status_code == 422
    assert client.get("/api/v2/premarket/2026-10-23?account=a%20b").status_code == 400
    assert client.get("/api/v2/premarket/2026-10-23?account=missing").status_code == 404
    assert client.get("/api/v2/premarket/2026-10-24").status_code == 404
    assert "2099-01-02" not in client.calls                                    # 先校验，再读输入


@pytest.mark.parametrize("path, code", [("2026-10-23?account=missing", 404),           # 账户不存在
                                        ("2026-10-24?account=t1", 404),                # 这一天没有数据
                                        ("2026-13-45?account=t1", 400),                # 日期非法
                                        ("2026-10-23?account=a%20b", 400)])            # 账户格式
def test_account_error_responses_are_no_store(client, path, code):
    """U14（Judge P6.1-U14 N2）：带账户的错误响应同样 no-store。"""
    r = client.get(f"/api/v2/premarket/{path}")
    assert r.status_code == code and r.headers.get("cache-control") == "no-store"


@pytest.mark.parametrize("day, capital, code", [("2026-10-24", "200000", 404), ("2026-13-45", "200000", 400), ("2026-10-23", "-5", 422)])
def test_capital_error_responses_are_no_store(client, day, capital, code):
    r = client.get(f"/api/v2/premarket/{day}", headers={"X-QM-Capital": capital})      # 422 的响应体会回显本金
    assert r.status_code == code and r.headers.get("cache-control") == "no-store"


@pytest.mark.parametrize("day, code", [("2026-10-24", 404), ("2026-13-45", 400)])
def test_public_error_responses_keep_their_headers(client, day, code):
    r = client.get(f"/api/v2/premarket/{day}")
    assert r.status_code == code and "cache-control" not in r.headers


def test_api_local_only(client):
    assert client.get("/api/v2/premarket/2026-10-23", headers={"X-Forwarded-For": "8.8.8.8"}).status_code == 403
    assert client.get("/api/v2/premarket/meta", headers={"Forwarded": "for=203.0.113.9"}).status_code == 403
    assert client.post("/api/v2/premarket/2026-10-23", headers={"X-QM-Local": "1"}).status_code == 405


def test_api_meta(client):
    j = client.get("/api/v2/premarket/meta").json()
    assert j["version"] and "现有证据不支持" in j["style_label"] and j["source"] == "configs/v2/premarket.yaml"


def test_mounted_in_api_server():
    from fastapi.testclient import TestClient

    from quantmind.line_a.api_server import app
    r = TestClient(app).get("/api/v2/health").json()
    assert r["mounted"].get("premarket") == "ok", r


# ---------------------------------------------------------------------------- 真实数据（有文件才跑；只读）
def _real_dates():
    from quantmind.v2.api.premarket import _dates
    try:
        return _dates()
    except Exception:  # noqa: BLE001
        return []


def _pit_date():
    """真实数据里能做时点检查的决策日：四维评分与态势标注都有这一天，而且态势标注里还有更晚的日子
    （否则"后面已有数据也不会用到"无从检验）。取满足条件的最后一天；找不到返回 (None, 原因)。"""
    ds = _real_dates()
    if not ds:
        return None, "还没有任何一天的四维评分"
    try:
        from quantmind.v2.regime import latest_labels
        lab, _ = latest_labels()
    except FileNotFoundError as e:
        return None, f"没有态势标注：{e}"
    both = [d for d in ds if pd.Timestamp(d) in lab.index and lab.index.max() > pd.Timestamp(d)]
    if not both:
        return None, (f"四维评分（最后 {ds[-1]}）与态势标注（最后 {lab.index.max().date()}）没有一个共同的日子"
                      "之后还有更晚的态势标注，无法检验“后面已有数据也不会用到”")
    return both[-1], None


def test_real_inputs_point_in_time():
    """真实数据（只读）：选一个四维评分与态势都有、且之后还有更晚态势的决策日，用到的态势 / ENS / 历史超额映射都不晚于决策日。
    数据状态不满足时跳过并写明原因（例如四维评分已算到更晚、态势标注还停在评分的最后一天之前）。"""
    d, why = _pit_date()
    if d is None:
        pytest.skip(why)
    from quantmind.v2.regime import latest_labels
    inp = pb.load_inputs(d)
    lab, _ = latest_labels()
    assert lab.index.max() > pd.Timestamp(d)                                   # 确实存在更晚的态势
    assert inp.regime is not None and inp.regime["state"] == lab.loc[pd.Timestamp(d), "state"]
    if inp.ens is not None:
        assert pd.Timestamp(inp.ens.attrs["score_date"]) <= pd.Timestamp(d)
    if inp.expected is not None:
        assert inp.expected["evidence_id"].endswith(f"exit<={d}")
    assert inp.next_session is not None and inp.next_session > pd.Timestamp(d)
    p = pb.build_plan(inp, capital=200000.0)
    json.dumps(p, allow_nan=False, ensure_ascii=False)
    for r in p["candidates"]["rows"]:
        assert r["evidence_ids"] and all(f":{d}:" in e for e in r["evidence_ids"] if e.startswith("pillars:"))


def test_pit_date_selection_skips_when_no_later_regime(monkeypatch):
    """日期选择本身：评分比态势多出几天、或态势停在评分最后一天时，选的是“态势之后还有更晚一天”的共同日期；都没有时给出原因。"""
    import quantmind.v2.regime as rg
    idx = pd.DatetimeIndex(["2026-10-21", "2026-10-22", "2026-10-23"])
    monkeypatch.setattr(rg, "latest_labels", lambda *a, **k: (pd.DataFrame({"state": ["x"] * 3}, index=idx), None))
    monkeypatch.setattr(sys.modules[__name__], "_real_dates", lambda: ["2026-10-22", "2026-10-23", "2026-10-27"])
    assert _pit_date() == ("2026-10-22", None)
    monkeypatch.setattr(sys.modules[__name__], "_real_dates", lambda: ["2026-10-23", "2026-10-27"])
    d, why = _pit_date()
    assert d is None and "没有一个共同的日子" in why


def test_access_log_redacts_account_and_capital():
    import logging

    from quantmind.v2.api.premarket import _RedactAccessLog, redact_path
    assert redact_path("/api/v2/premarket/2026-10-23?account=3&capital=123456") == "/api/v2/premarket/2026-10-23?***"
    assert redact_path("/api/v2/premarket/meta") == "/api/v2/premarket/meta"
    assert redact_path("/api/market/2026-10-23?x=1") == "/api/market/2026-10-23?x=1"
    rec = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                            ("127.0.0.1:5", "GET", "/api/v2/premarket/2026-10-23?account=3&capital=9", "1.1", 200), None)
    assert _RedactAccessLog().filter(rec) and "capital" not in rec.getMessage() and "account" not in rec.getMessage()
    assert any(isinstance(f, _RedactAccessLog) for f in logging.getLogger("uvicorn.access").filters)


def test_premarket_sources_do_not_log_or_print():
    call = re.compile(r"\.(debug|info|warning|warn|error|exception|critical|log)\(")
    for f in SRC:
        src = f.read_text(encoding="utf-8")
        assert not call.search(src), f
        if f.name != "build.py":                    # build.py 的命令行入口只往 stdout 写计划本身（本机）
            assert not re.search(r"(?<![A-Za-z0-9_])print\(", src), f


def test_kelly_filter_is_labelled_with_its_history(cfg, ecfg):
    """require_positive_kelly 是看过 10-23 输出后加的规则：配置注释与计划的 interim 清单都要照实写明，并给出排除只数。"""
    y = (REPO / "configs/v2/premarket.yaml").read_text(encoding="utf-8")
    assert "2026-10-26 看到 2026-10-23 的输出后加的规则" in y and "四维合成与 ENS 不一致" in y
    p = _plan(cfg, ecfg, capital=100000.0)
    it = next(x for x in p["interim"] if x["what"] == "候选过滤：凯利上限 > 0")
    n = p["candidates"]["excluded"][pb.KELLY_RULE]["n"]
    assert "四维合成与 ENS 不一致" in it["label"] and f"排除 {n} 只" in it["label"] and n == 2    # 600006（μ<0）、600009（无 ENS）
    p = _plan(cfg, ecfg, inp=_inputs(ens=None), capital=100000.0)
    assert "没有生效" in next(x for x in p["interim"] if x["what"] == "候选过滤：凯利上限 > 0")["label"]
