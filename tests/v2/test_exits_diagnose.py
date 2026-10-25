"""V2 Beta B4：持仓诊断——动作集合固定、优先级（否决 > 止损 > 止盈 > 换股 > 加仓 > 持有）、共识风格的确认条数、
建议股数按申报单位、执行提示；以及用注入的提供者跑完整的 build_contexts → 诊断（离线），并检查加入"未来"行情不改变结果."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quantmind.v2.exits import diagnose as dg
from quantmind.v2.exits.config import load_config
from quantmind.v2.exits.context import Deps
from quantmind.v2.exits.costs import CostModel
from quantmind.v2.exits.schema import (
    ACTIONS,
    ADD,
    HOLD,
    STOP,
    SWAP,
    TAKE_PROFIT,
    VETO,
    RegimeInfo,
    RuleContext,
    RuleResult,
)
from quantmind.v2.holdings.prices import WidePrices, qfq
from quantmind.v2.holdings.refdata import RefData
from quantmind.v2.holdings.valuation import value_account

CFG = load_config()
T = "600000.SH"


def _ctx(shares=1000.0) -> RuleContext:
    idx = pd.bdate_range("2026-09-01", periods=30)
    raw = pd.DataFrame({"open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0, "pre_close": 10.0, "vol": 10.0, "adj": 1.0}, index=idx)
    pos = {"shares": shares, "sellable_today": shares, "sellable_next_session": shares, "diluted_cost": 10.0, "open_date": "2026-09-01",
           "first_buy": "2026-09-01", "dividends_alloc": 0.0, "market_value": shares * 10}
    return RuleContext(ticker=T, as_of=idx[-1], position=pos, bars=qfq(raw, idx[-1]), trading_days=idx, board="MAIN",
                       next_session=idx[-1] + pd.offsets.BDay(1), costs=CostModel.from_config(CFG["costs"]), slip_bp=15.0,
                       account={"capital": 1e5, "total_mv": shares * 10})


def res(rid, action=None, frac=None, *, status="triggered", bypass=False, extra=None) -> RuleResult:
    return RuleResult(rid, rid, status, severity="medium", suggested_action=action, sell_fraction=frac,
                      bypass_confirmation=bypass, explanation=f"{rid} 说明", evidence={"numbers": {"x": 1}, "evidence_ids": [f"id:{rid}"]},
                      extra=extra or {})


def test_precedence_veto_over_everything():
    out = dg.combine(_ctx(), [res("R7", SWAP, 1.0, extra={"swap": {"candidate": "x"}}), res("R1", STOP, 1.0, bypass=True),
                             res("R3", TAKE_PROFIT, 0.5), res("R6", VETO, 1.0, bypass=True), res("R9", ADD)], CFG)
    assert out["action"] == VETO and out["triggered_rules"] == ["R6"] and out["suggested_shares"] == 1000
    assert "id:R6" in out["evidence_ids"] and out["reason"].startswith("[R6]")


@pytest.mark.parametrize("results,expect", [
    ([res("R3", TAKE_PROFIT, 0.5), res("R2", STOP, 0.5)], STOP),
    ([res("R7", SWAP, 1.0, extra={"swap": {"candidate": "000001.SZ"}}), res("R3b", TAKE_PROFIT, 0.25)], TAKE_PROFIT),
    ([res("R9", ADD, extra={"add_fraction": 0.5}), res("R7", SWAP, 1.0, extra={"swap": {"candidate": "000001.SZ"}})], SWAP),
    ([res("R9", ADD, extra={"add_fraction": 0.5})], ADD),
    ([res("R1", status="not_triggered"), res("R2", status="insufficient_data")], HOLD)])
def test_precedence_order(results, expect):
    out = dg.combine(_ctx(), results, CFG)
    assert out["action"] == expect and out["action"] in ACTIONS
    if expect == SWAP:
        assert out["swap"]["candidate"] == "000001.SZ"
    if expect == HOLD:
        assert "没有规则触发" in out["reason"] and "R2" in out["reason"]


def test_consensus_style_needs_two_rules_except_hard_stop():
    cfg = load_config(style="共识")
    out = dg.combine(_ctx(), [res("R3", TAKE_PROFIT, 0.5)], cfg)
    assert out["action"] == HOLD and out["skipped"][0]["action"] == TAKE_PROFIT
    out = dg.combine(_ctx(), [res("R3", TAKE_PROFIT, 0.5), res("R4", TAKE_PROFIT, 0.33)], cfg)
    assert out["action"] == TAKE_PROFIT and out["sell_fraction"] == 0.5
    out = dg.combine(_ctx(), [res("R1", STOP, 1.0, bypass=True)], cfg)
    assert out["action"] == STOP


def test_add_suppressed_when_any_sell_signal_triggered_even_if_unconfirmed():
    out = dg.combine(_ctx(), [res("R3", TAKE_PROFIT, 0.5), res("R9", ADD, extra={"add_fraction": 0.5})], load_config(style="共识"))
    assert out["action"] == HOLD


def test_add_sizing_is_lot_rounded_and_capped_by_cash():
    c = _ctx(shares=1000)
    out = dg.combine(c, [res("R9", ADD, extra={"add_fraction": 0.5})], CFG)
    assert out["action"] == ADD and out["add"]["shares"] % 100 == 0 and out["add"]["shares"] <= 500
    c.account = {"capital": 10050.0, "total_mv": 10000.0}                    # 只剩 50 元现金：买不起一手 → 持有
    assert dg.combine(c, [res("R9", ADD, extra={"add_fraction": 0.5})], CFG)["action"] == HOLD


def test_sell_shares_rounded_to_lots_and_proceeds_estimated():
    out = dg.combine(_ctx(shares=1000), [res("R3", TAKE_PROFIT, 0.33)], CFG)
    assert out["suggested_shares"] == 300 and out["estimated_sell"]["net"] < 3000
    assert out["estimated_sell"]["commission"] == 5.0


def test_style_overrides_apply():
    assert load_config(style="稳健")["rules"]["R1_atr_stop"]["hard_stop_pct"] == 0.06
    assert load_config(style="激进")["rules"]["R5_time_stop"]["max_holding_td"] == 60
    assert load_config(style="均衡")["rules"]["R1_atr_stop"]["hard_stop_pct"] == 0.08
    with pytest.raises(ValueError):
        load_config(style="保守")


def test_sanity_output_dirs_never_overwrite(tmp_path):
    from quantmind.v2.exits.sanity import out_dir
    a, b = out_dir(tmp_path), out_dir(tmp_path)
    (a / "x.json").write_text("1", encoding="utf-8")
    assert a != b and a.parent == b.parent == tmp_path and (a / "x.json").read_text(encoding="utf-8") == "1"


# ---------------------------------------------------------------------------- 端到端（注入提供者）
class FakeScores:
    name, interim = "fake", True

    def __init__(self, pct):
        self.pct = pct

    def cross_section(self, as_of):
        f = pd.DataFrame({"score": list(self.pct.values())}, index=list(self.pct))
        f["pct"] = pd.Series(self.pct)
        f.attrs = {"score_date": str(pd.Timestamp(as_of).date()), "source": "fake", "interim": True, "evidence_id": "fake:scores"}
        return f


class FakeRegime:
    name = "fake"

    def regime(self, as_of):
        return RegimeInfo("neutral", "fake", True, {}, ["market:fake"])


class FakeEvents:
    def scan(self, tickers, as_of, start, end):
        return {t: [] for t in tickers}, {"fina_audit": "ok"}


def _world(extra_future_days=0):
    rng = np.random.default_rng(1)
    days = pd.bdate_range("2026-01-05", "2026-10-23")
    fut = pd.bdate_range("2026-10-26", periods=extra_future_days)
    n_all = len(days) + 30                                     # 总是抽同样多的随机数，只截取：历史部分与 extra_future_days 无关
    ticks = [f"6000{i:02d}.SH" for i in range(45)]
    idx_full = 1000 * np.cumprod(1 + rng.normal(0, 0.01, n_all))
    idx_close = idx_full[: len(days) + len(fut)]
    rows = []
    for k, t in enumerate(ticks):
        beta = 0.5 + k / 30
        r = beta * np.diff(np.log(idx_full), prepend=np.log(idx_full[0])) + rng.normal(0, 0.005 + k / 3000, n_all)
        c = 10 * np.exp(np.cumsum(r))[: len(days) + len(fut)]
        for i, d in enumerate(days.append(fut)):
            if i >= len(days) and k == 0:
                c[i] = 1.0                                             # 未来暴跌：时点正确的话不影响 as_of 的结果
            rows.append({"ts_code": t, "trade_date": d, "open": c[i], "high": c[i] * 1.01, "low": c[i] * 0.99, "close": c[i],
                         "pre_close": c[i - 1] if i else c[i], "vol": 1e5, "adj_factor": 1.0})
    ic = pd.DataFrame({"000300.SH": idx_close}, index=days.append(fut))
    px = WidePrices.from_long(pd.DataFrame(rows), index_close=ic)
    stocks = pd.DataFrame({"name": ticks, "list_date": pd.Timestamp("2010-01-04"), "delist_date": pd.NaT, "list_status": "L"},
                          index=pd.Index(ticks, name="ts_code"))
    ref = RefData(stocks=stocks, trading_days=pd.bdate_range("2025-01-01", "2027-12-31"), today=pd.Timestamp("2026-10-23"))
    return ticks, px, ref


def _emap(as_of):
    from quantmind.v2.exits.expected import ExpectedMap
    rows = [{"as_of": d, "exit_date": d + pd.Timedelta(days=28), "bin": b, "mean_excess": (b - 4.5) / 9 * 0.03 + 0.002 * (k % 3)}
            for k, d in enumerate(pd.bdate_range("2023-01-02", periods=30, freq="20B")) for b in range(10)]
    return ExpectedMap(pd.DataFrame(rows), {"key": "t", "params": {"horizon_td": 20}}, as_of, z=1.645, min_dates=12, n_bins=10)


def _diag(extra_future_days=0, hold_pct=20.0, with_map=False, cfg=CFG):
    ticks, px, ref = _world(extra_future_days)
    pct = dict.fromkeys(ticks, 50.0) | {ticks[0]: hold_pct}
    for t in ticks[1:]:
        pct[t] = 95.0
    deps = Deps(ref=ref, cfg=cfg, prices_fn=lambda d: px, scores=FakeScores(pct), regime=FakeRegime(), events=FakeEvents(),
                universe_fn=lambda d, sd: (ticks, "fake"), st_fn=lambda d: (set(), "fake"),
                limits_fn=lambda d, t: pd.DataFrame(columns=["up_limit", "down_limit"]), risk_cards_fn=lambda d: None,
                expected_fn=(lambda d: _emap(d)) if with_map else (lambda d: None))
    d = pd.Timestamp("2026-10-23")
    tx = {ticks[0]: [{"id": 1, "type": "buy", "ticker": ticks[0], "trade_date": "2026-06-01", "price": float(px.m["close"].at[
        pd.Timestamp("2026-06-01"), ticks[0]]), "shares": 3000.0, "fees": 5.0, "lot_id": 1}]}
    val = value_account(tx, d, px, ref, capital=1e6)
    acct = {"name": "t", "style_preference": "均衡", "capital": 1e6, "boards": ["MAIN"]}
    return dg.diagnose_valuation(val, acct, d, cfg, deps)


def test_end_to_end_diagnosis_with_injected_providers():
    out = _diag()
    h = out["holdings"][0]
    assert h["action"] in ACTIONS and len(h["rules"]) == 10
    assert all(r["status"] in ("triggered", "not_triggered", "insufficient_data", "disabled") for r in h["rules"])
    r7 = next(r for r in h["rules"] if r["rule_id"] == "R7_alpha_swap")
    assert r7["status"] == "insufficient_data" and "不建议换股" in r7["explanation"]      # 没有注入预期超额映射
    assert out["meta"]["candidates"]["n"] > 0 and out["meta"]["risk_buckets"]["beta_cuts"] is not None
    assert out["summary"][h["action"]] == 1 and out["valuation_checks"]["passed"]


def test_end_to_end_swap_pairing_uses_same_risk_bucket_and_net_costs():
    out = _diag(with_map=True)
    h = out["holdings"][0]
    r7 = next(r for r in h["rules"] if r["rule_id"] == "R7_alpha_swap")
    s = r7["extra"]["swap"]
    assert s["vol_bucket"] == h["score"]["vol_bucket"] and s["beta_bucket"] == h["score"]["beta_bucket"]
    assert s["round_trip_cost"] == pytest.approx(s["sell"]["cost"] + s["buy"]["cost"]) and s["sell"]["stamp"] > 0
    assert (r7["status"] == "triggered") == (s["net_gain_lower"] >= s["hurdle"])
    # 只开 R7：换股就是最终动作，配对、股数、证据都要带上
    import copy
    only7 = copy.deepcopy(CFG)
    for k, v in only7["rules"].items():
        v["enabled"] = k == "R7_alpha_swap"
    h = _diag(with_map=True, cfg=only7)["holdings"][0]
    assert h["action"] == SWAP and h["triggered_rules"] == ["R7_alpha_swap"]
    assert h["swap"]["candidate"] == s["candidate"] and h["suggested_shares"] == h["position"]["shares"]
    assert h["swap"]["net_gain_lower"] >= h["swap"]["hurdle"] and "calc:expected_map:t" in " ".join(h["evidence_ids"])
    assert h["estimated_sell"]["stamp"] > 0 and h["execution"] is not None


def test_future_prices_do_not_change_diagnosis():
    a, b = _diag(0), _diag(30)
    def strip(o):
        return [(h["action"], [(r["rule_id"], r["status"], r["evidence"]) for r in h["rules"]], h["price_levels"])
                           for h in o["holdings"]]
    assert strip(a) == strip(b)
