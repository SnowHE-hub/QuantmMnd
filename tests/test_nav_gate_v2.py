"""T-029 研究闸门 v2：相对财富最大回撤（非负损失幅度）与研究 / 资金状态分离（G1 评审 2026-10-12 的测试清单）。"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from quantmind.execution.nav_engine import ExecutableNavEngine, NavConfig
from quantmind.execution.nav_gate import (
    CAPITAL_NOT_APPROVED,
    RESEARCH_GATE_V2,
    GateThresholds,
    evaluate_gate,
    relative_wealth_mdd,
    research_gate_v2,
)

D = pd.bdate_range("2026-01-05", periods=3)


def s(vals, idx=D):
    return pd.Series(vals, index=idx[: len(vals)], dtype="float64")


# ── 指标本身（G1 1.2 / 1.3 的例子）──────────────────────────────────────────
def test_identical_paths_have_zero_relative_drawdown():
    p = s([1.0, 0.9, 1.2])
    assert relative_wealth_mdd(p, p) == 0.0


def test_joint_45pct_fall_is_zero_relative_drawdown():
    assert relative_wealth_mdd(s([1.0, 0.55]), s([1.0, 0.55])) == pytest.approx(0.0)


def test_up_10_vs_bench_up_30_is_15_38pct():
    assert relative_wealth_mdd(s([1.0, 1.10]), s([1.0, 1.30])) == pytest.approx(1 - 1.10 / 1.30)   # 0.153846…


def test_not_the_difference_of_two_max_drawdowns():
    # 峰谷日期不同：MDD(P) − MDD(B) 与相对财富路径的最大回撤不同
    idx = pd.bdate_range("2026-01-05", periods=4)
    p = s([1.0, 1.2, 0.9, 1.0], idx)
    b = s([1.0, 0.8, 1.0, 1.1], idx)
    mdd = lambda x: float((1 - x / x.cummax()).max())  # noqa: E731
    rel = relative_wealth_mdd(p, b)
    assert rel != pytest.approx(mdd(p) - mdd(b))
    q = (p / b)
    assert rel == pytest.approx(float((1 - q / q.cummax()).max()))


def test_daily_arithmetic_excess_compounding_is_not_the_wealth_ratio():
    p, b = s([1.0, 1.10, 1.21]), s([1.0, 1.05, 0.90])
    q = (p / p.iloc[0]) / (b / b.iloc[0])
    wrong = (1 + (p.pct_change() - b.pct_change()).fillna(0)).cumprod()
    assert not np.allclose(q.values, wrong.values)
    exact = (1 + p.pct_change()) / (1 + b.pct_change()) - 1        # = (r_P − r_B)/(1 + r_B)
    assert np.allclose(q.pct_change().dropna().values, exact.dropna().values)


@pytest.mark.parametrize("bad", [
    lambda: (s([1.0, 1.1]), s([1.0, 1.1], pd.bdate_range("2026-02-02", periods=2))),           # 日期不同：不静默取交集
    lambda: (s([1.0, 1.1, 1.2]), s([1.0, 1.1]).reindex(D[:3])),                                # 基准缺一天（NaN）
    lambda: (pd.Series([1.0, 1.1], index=[D[1], D[0]]), pd.Series([1.0, 1.1], index=[D[1], D[0]])),  # 无序
    lambda: (pd.Series([1.0, 1.1], index=[D[0], D[0]]), pd.Series([1.0, 1.1], index=[D[0], D[0]])),  # 重复
    lambda: (s([1.0, 0.0]), s([1.0, 1.0])),                                                     # 非正
    lambda: (s([1.0, math.inf]), s([1.0, 1.0])),                                                # 非有限
    lambda: (s([1.0]), s([1.0])),                                                               # 不足两个点
])
def test_input_validation(bad):
    p, b = bad()
    with pytest.raises(ValueError):
        relative_wealth_mdd(p, b)


# ── 闸门 ────────────────────────────────────────────────────────────────────
def summary(rel: float | None, abs_dd: float = -0.40, excess: float = 0.06, ir: float = 1.2) -> dict:
    nav = {"ann_net_excess": excess, "max_drawdown_net": abs_dd, "information_ratio": ir,
           "yearly_net_excess": {"2024": 0.05, "2025": 0.07}}
    if rel is not None:
        nav["max_relative_wealth_drawdown"] = rel
    return {"nav": nav, "turnover": {"annualized_twoway": 4.0}}


def test_research_gate_v2_uses_positive_magnitude_and_blocks_above_threshold():
    t = research_gate_v2()
    assert t.max_drawdown == 0.12 and t.drawdown_metric == "relative_wealth" and t.version == RESEARCH_GATE_V2
    ok = evaluate_gate(summary(0.11), t)
    bad = evaluate_gate(summary(0.132), t)                      # 表中显示为 −13.2%，比较用 13.2% 的损失幅度
    assert ok["research_gate_passed"] and not bad["research_gate_passed"]
    c = next(x for x in bad["checks"] if x["criterion"] == "max_relative_wealth_drawdown")
    assert c["actual"] == 0.132 and c["op"] == "<=" and c["threshold"] == 0.12 and not c["passed"]


def test_absolute_drawdown_is_reported_not_blocking_and_capital_never_approved():
    g = evaluate_gate(summary(0.05, abs_dd=-0.45), research_gate_v2())
    assert g["research_gate_passed"] and g["gate_pass"]
    assert g["capital_gate_status"] == CAPITAL_NOT_APPROVED          # 研究通过不推出可部署
    rep = next(x for x in g["checks"] if x["criterion"].startswith("max_drawdown_net"))
    assert rep["op"] == "report" and rep["passed"]


def test_v1_default_unchanged():
    g = evaluate_gate(summary(None, abs_dd=-0.10), GateThresholds())
    assert g["gate_pass"] and len(g["checks"]) == 5 and g["gate_version"] == "nav_gate_v1_absolute_drawdown"
    assert not evaluate_gate(summary(None, abs_dd=-0.16), GateThresholds())["gate_pass"]
    assert evaluate_gate(summary(None), GateThresholds())["capital_gate_status"] == CAPITAL_NOT_APPROVED


def test_relative_gate_without_the_metric_refuses_to_fall_back():
    with pytest.raises(ValueError):
        evaluate_gate(summary(None), research_gate_v2())
    nd = pd.DataFrame({"date": D[:2], "nav_net": [1.0, 1.10], "nav_bench": [1.0, 1.30]})
    g = evaluate_gate(summary(None), research_gate_v2(), nav_daily=nd)
    c = next(x for x in g["checks"] if x["criterion"] == "max_relative_wealth_drawdown")
    assert c["actual"] == pytest.approx(1 - 1.1 / 1.3) and not c["passed"]


def test_nan_metric_fails_and_bad_thresholds_rejected():
    g = evaluate_gate(summary(float("nan")), research_gate_v2())
    assert not g["research_gate_passed"] and g["capital_gate_status"] == CAPITAL_NOT_APPROVED
    with pytest.raises(ValueError):
        GateThresholds(drawdown_metric="relative")
    with pytest.raises(ValueError):
        GateThresholds(max_drawdown=-0.12)


# Codex 第四轮反例：summary 里已有的相对回撤若误写为负数或 −inf，v2 第一版会判通过
@pytest.mark.parametrize("invalid", [-0.132, float("-inf"), float("inf"), -1e-12, "0.1", True, None])
def test_invalid_relative_loss_is_rejected_never_passed(invalid):
    s = summary(0.0)
    s["nav"]["max_relative_wealth_drawdown"] = invalid
    if invalid is None:            # 缺字段且没有 nav_daily：拒绝退回绝对回撤
        with pytest.raises(ValueError):
            evaluate_gate(s, research_gate_v2())
        return
    with pytest.raises(ValueError):
        evaluate_gate(s, research_gate_v2())


@pytest.mark.parametrize("rel,passed", [(0.0, True), (0.12, True), (0.1200001, False), (0.5, False)])
def test_threshold_boundaries(rel, passed):
    assert evaluate_gate(summary(rel), research_gate_v2())["research_gate_passed"] is passed


def test_registry_records_relative_metric_and_checks(tmp_path, monkeypatch):
    from quantmind.contracts import model_registry as MR  # noqa: N812
    from quantmind.execution.nav_gate import apply_gate_to_registry
    monkeypatch.setattr(MR, "REGISTRY_PATH", tmp_path / "reg.json")
    MR.register(MR.ModelRecord(model_id="fake_seed", label="forward_return_12d", horizon="short",
                               feature_set="x", data_version="v6", gate_status="research_candidate_pending_nav",
                               metrics={"gate_pass": False}))
    s = summary(0.08)
    s.update({"costs": {"total_cost_nav_units": 0.01}, "period": {"start": "2022-01-01", "end": "2026-01-01"}})
    s["nav"]["ann_return_net"] = 0.1
    g = evaluate_gate(s, research_gate_v2())
    assert apply_gate_to_registry("fake_seed", g, s)["registry_updated"]
    m = MR.get("fake_seed").metrics
    assert m["executable_nav"]["max_relative_wealth_drawdown"] == pytest.approx(0.08)
    rel = next(c for c in m["gate_checks"] if c["criterion"] == "max_relative_wealth_drawdown")
    assert rel["threshold"] == 0.12 and rel["passed"] is True
    assert m["capital_gate_status"] == CAPITAL_NOT_APPROVED and m["gate_version"] == RESEARCH_GATE_V2


# ── 引擎 summary 新字段 ───────────────────────────────────────────────────────
def test_engine_summary_reports_relative_wealth_drawdown():
    dates = pd.bdate_range("2024-01-01", periods=80)
    rows = []
    for i in range(6):
        t, base, prev = f"T{i:03d}.SZ", 10.0 + i, 10.0 + i
        for k, d in enumerate(dates):
            close = base * (1 + 0.002 * (i - 3)) ** k
            rows.append({"ts_code": t, "trade_date": d, "open": close, "high": close * 1.01, "low": close * 0.99,
                         "close": close, "pre_close": prev, "adj_factor": 1.0, "amount": 100.0})
            prev = close
    px = pd.DataFrame(rows)
    preds = pd.DataFrame([{"as_of": a, "ticker": f"T{i:03d}.SZ", "score": float(i)} for a in dates[25:70:10] for i in range(6)])
    r = ExecutableNavEngine(preds, px, NavConfig(horizon_td=10, rebalance_step=1, top_n=2, universe_size=6,
                                                 min_recent_bar_td=5)).run()
    nav = r["nav_daily"].set_index("date")
    got = r["summary"]["nav"]["max_relative_wealth_drawdown"]
    assert got >= 0 and got == pytest.approx(relative_wealth_mdd(nav["nav_net"], nav["nav_bench"]))
    assert r["summary"]["nav"]["max_drawdown_net"] <= 0                # 旧字段语义与符号不变
