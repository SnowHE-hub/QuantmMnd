"""quantmind.execution.nav_gate — Executable NAV formal gate 判定（设计 §5）.

判定标准（`executable_nav_design.md` §5，阈值为设计文档建议值，全部可配置并写入报告）：
  1. 年化净超额（真实成交后） ≥ +5%
  2. 最大回撤 ≤ 15%（12d）/ ≤ 12%（63d）
  3. 超额信息比率 ≥ 1.0
  4. 换手可承受 —— 设计未定阈值：默认仅报告不阻断（设计缺口，报告中注明）
  5. 分年净超额 > 0（"或可解释"属人工评审，本引擎不允许人工强制通过 → 任一年 ≤0 即 fail）

registry 纪律：
  - **fail → registry 一个字节都不改**（保持 research_candidate_pending_nav）；
  - pass → 仅更新该 model_id 的 metrics（executable_nav 结果 + gate_pass=True）；
    gate_status **不自动升 production**（"签收"是人工决策，见设计 §5/registry 注释）。

研究闸门 v2（T-029，G1 评审 2026-10-12）：
  - 回撤判据可选 ``drawdown_metric="relative_wealth"``：相对财富最大回撤（非负损失幅度），
    Q_t = (P_t/P_0)/(B_t/B_0)，d_t = 1 − Q_t / max_{s≤t} Q_s，MDD_rel = max_t d_t，判据 MDD_rel ≤ θ。
    ``research_gate_v2()`` = 相对财富回撤、各期限统一 12%（暂行研究治理阈值，不是校准过的实盘风险限额）；其余判据不变。
  - 绝对净值回撤继续报告、不阻断研究筛选；资金部署须另行通过独立的绝对风险审批。
  - 判定结果分开两种状态：``research_gate_passed``（研究筛选）与 ``capital_gate_status``（资金层，本函数一律 NOT_APPROVED）。
    ``gate_pass`` 保留为 ``research_gate_passed`` 的旧名，**不表示可部署**。
  - 默认 ``GateThresholds()`` 仍是 v1（绝对回撤），历史结论与旧报告不变；``max_drawdown_net`` 字段语义与符号不变。
"""
from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

GATE_V1 = "nav_gate_v1_absolute_drawdown"
RESEARCH_GATE_V2 = "research_gate_v2_relative_wealth_drawdown@2026-10-12"
CAPITAL_NOT_APPROVED = "NOT_APPROVED"


@dataclass(frozen=True)
class GateThresholds:
    """formal gate 阈值（默认=设计文档 §5 建议值，v1 绝对回撤）。``max_drawdown`` 一律是非负损失幅度。"""
    min_ann_net_excess: float = 0.05
    max_drawdown: float = 0.15           # 12d 默认；63d 调 0.12
    min_information_ratio: float = 1.0
    max_ann_twoway_turnover: float | None = None   # 设计未定阈 → None=仅报告
    require_yearly_positive: bool = True
    drawdown_metric: str = "absolute"    # "absolute"（v1）| "relative_wealth"（研究闸门 v2）
    version: str = GATE_V1

    def __post_init__(self) -> None:
        if self.drawdown_metric not in ("absolute", "relative_wealth"):
            raise ValueError(f"drawdown_metric must be 'absolute' or 'relative_wealth', got {self.drawdown_metric!r}")
        if not (isinstance(self.max_drawdown, (int, float)) and math.isfinite(self.max_drawdown) and self.max_drawdown >= 0):
            raise ValueError("max_drawdown is a non-negative loss magnitude")


def research_gate_v2(**overrides) -> GateThresholds:
    """研究闸门 v2：相对财富最大回撤 ≤ 12%（各持有期限统一，暂行），其余判据同 v1。"""
    kw = {"max_drawdown": 0.12, "drawdown_metric": "relative_wealth", "version": RESEARCH_GATE_V2}
    kw.update(overrides)
    return GateThresholds(**kw)


def relative_wealth_mdd(nav_net: pd.Series, nav_bench: pd.Series) -> float:
    """相对财富最大回撤（非负损失幅度）：Q_t = (P_t/P_0)/(B_t/B_0)，返回 max_t (1 − Q_t / max_{s≤t} Q_s).

    必须从完整的相对财富路径计算：不等于 MDD(P) − MDD(B)，也不能把日度算术超额复利当成净值比。
    输入校验（不静默修正）：两条序列日期完全相同、唯一、严格递增；数值有限且为正；至少 2 个点。"""
    p, b = pd.Series(nav_net, dtype="float64"), pd.Series(nav_bench, dtype="float64")
    if len(p) < 2:
        raise ValueError("need at least 2 points")
    if not p.index.equals(b.index):
        raise ValueError("strategy and benchmark dates differ (no silent intersection)")
    if not p.index.is_unique or not p.index.is_monotonic_increasing:
        raise ValueError("dates must be unique and strictly increasing")
    for s, name in ((p, "strategy"), (b, "benchmark")):
        if not (s.notna().all() and (s.abs() < float("inf")).all() and (s > 0).all()):
            raise ValueError(f"{name} NAV must be finite and positive")
    q = (p / p.iloc[0]) / (b / b.iloc[0])
    return float((1.0 - q / q.cummax()).max())


def _check_loss_magnitude(rel: Any, threshold: float) -> tuple[bool, str]:
    """相对回撤必须是有限、非负的损失幅度（T-029 第四轮验收）。

    NaN → 不通过（引擎在病态路径上记 NaN）；负数、±inf、非数值 → ValueError（指向数据来源的错误，不取绝对值掩盖）。"""
    if isinstance(rel, bool) or not isinstance(rel, (int, float)):
        raise ValueError(f"max_relative_wealth_drawdown must be a number, got {rel!r}")
    if math.isnan(rel):
        return False, "指标为 NaN（净值路径病态），不通过"
    if math.isinf(rel) or rel < 0:
        raise ValueError(f"max_relative_wealth_drawdown must be a finite non-negative loss magnitude, got {rel!r}")
    return rel <= threshold, "非负损失幅度；暂行研究治理阈值，不是实盘风险限额"


def evaluate_gate(summary: dict, thresholds: GateThresholds, nav_daily: pd.DataFrame | None = None) -> dict[str, Any]:
    """对 NAV summary 应用 gate。返回机器可读判定（含逐项依据）。

    ``drawdown_metric="relative_wealth"`` 时用 ``summary["nav"]["max_relative_wealth_drawdown"]``；summary 里没有时
    必须给出 ``nav_daily``（含 date / nav_net / nav_bench 列）现算，否则报错（不退回绝对回撤）。"""
    navm = summary["nav"]
    to = summary["turnover"]
    checks: list[dict] = []

    def check(name: str, actual: float, op: str, threshold, passed: bool, note: str = ""):
        checks.append({"criterion": name, "actual": actual, "op": op,
                       "threshold": threshold, "passed": bool(passed), "note": note})

    check("ann_net_excess", navm["ann_net_excess"], ">=", thresholds.min_ann_net_excess,
          navm["ann_net_excess"] >= thresholds.min_ann_net_excess)
    if thresholds.drawdown_metric == "absolute":
        check("max_drawdown_net", navm["max_drawdown_net"], ">=", -thresholds.max_drawdown,
              navm["max_drawdown_net"] >= -thresholds.max_drawdown)
    else:
        rel = navm.get("max_relative_wealth_drawdown")
        if rel is None:
            if nav_daily is None:
                raise ValueError("relative_wealth gate needs summary['nav']['max_relative_wealth_drawdown'] or nav_daily")
            nd = nav_daily.set_index("date") if "date" in nav_daily.columns else nav_daily
            rel = relative_wealth_mdd(nd["nav_net"], nd["nav_bench"])
        ok, note = _check_loss_magnitude(rel, thresholds.max_drawdown)
        check("max_relative_wealth_drawdown", rel, "<=", thresholds.max_drawdown, ok, note)
        check("max_drawdown_net (report only)", navm["max_drawdown_net"], "report", None, True,
              "绝对净值回撤只披露、不阻断研究筛选；资金部署须另行审批")
    check("information_ratio", navm["information_ratio"], ">=",
          thresholds.min_information_ratio,
          navm["information_ratio"] >= thresholds.min_information_ratio)
    if thresholds.max_ann_twoway_turnover is not None:
        check("ann_twoway_turnover", to["annualized_twoway"], "<=",
              thresholds.max_ann_twoway_turnover,
              to["annualized_twoway"] <= thresholds.max_ann_twoway_turnover)
    else:
        check("ann_twoway_turnover", to["annualized_twoway"], "<=", None, True,
              "设计未定阈值 → 仅报告不阻断（设计缺口）")
    if thresholds.require_yearly_positive:
        yearly = navm["yearly_net_excess"]
        bad = {y: v for y, v in yearly.items() if v <= 0}
        check("yearly_net_excess_all_positive", yearly, "all>0", 0.0, len(bad) == 0,
              f"负年份: {bad}" if bad else "")

    passed = all(c["passed"] for c in checks)
    return {"research_gate_passed": passed,
            "capital_gate_status": CAPITAL_NOT_APPROVED,      # 资金层审批不在本函数；研究通过不推出可部署
            "gate_pass": passed,                              # 旧名，= research_gate_passed，不表示可部署
            "gate_version": thresholds.version,
            "checks": checks,
            "thresholds": asdict(thresholds),
            "evaluated_at": datetime.now().isoformat(timespec="seconds")}


def apply_gate_to_registry(model_id: str, gate_result: dict, nav_summary: dict,
                           *, dry_run: bool = False) -> dict[str, Any]:
    """仅 gate_pass=True 时更新 registry（metrics 附加 executable_nav + gate_pass）。

    fail 或 dry_run → 不触碰 registry 文件。gate_status 一律不自动改（升 production 属人工签收）。
    """
    from quantmind.contracts import model_registry as MR  # noqa: N812

    if not gate_result["gate_pass"] or dry_run:
        return {"registry_updated": False,
                "reason": "dry_run" if dry_run else "gate_failed_keep_pending_nav"}

    rec = MR.get(model_id)
    rec.metrics = dict(rec.metrics)
    rec.metrics["gate_pass"] = True
    rec.metrics["research_gate_passed"] = True
    rec.metrics["capital_gate_status"] = gate_result.get("capital_gate_status", CAPITAL_NOT_APPROVED)
    rec.metrics["gate_version"] = gate_result.get("gate_version", GATE_V1)
    rec.metrics["gate_checks"] = [{k: c[k] for k in ("criterion", "actual", "op", "threshold", "passed")}
                                  for c in gate_result.get("checks", [])]
    rec.metrics["executable_nav"] = {
        "ann_net_excess": nav_summary["nav"]["ann_net_excess"],
        "max_drawdown_net": nav_summary["nav"]["max_drawdown_net"],
        "max_relative_wealth_drawdown": nav_summary["nav"].get("max_relative_wealth_drawdown"),
        "information_ratio": nav_summary["nav"]["information_ratio"],
        "ann_return_net": nav_summary["nav"]["ann_return_net"],
        "annualized_twoway_turnover": nav_summary["turnover"]["annualized_twoway"],
        "total_cost_nav_units": nav_summary["costs"]["total_cost_nav_units"],
        "period": nav_summary["period"],
        "evaluated_at": gate_result["evaluated_at"],
    }
    MR.register(rec)
    return {"registry_updated": True, "model_id": model_id}


def write_gate_reports(out_dir: Path, model_id: str, gate_result: dict,
                       summary: dict) -> None:
    """机器可读 JSON + 人读 Markdown。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = {"model_id": model_id, "gate": gate_result, "nav_summary": summary}
    (out_dir / "gate_report.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    lines = [f"# Executable NAV Gate 报告 — `{model_id}`", "",
             f"- 判定时间：{gate_result['evaluated_at']}",
             f"- 闸门版本：{gate_result.get('gate_version', GATE_V1)}",
             f"- **研究闸门 research_gate_passed = {gate_result.get('research_gate_passed', gate_result['gate_pass'])}**",
             f"- 资金闸门 capital_gate_status = {gate_result.get('capital_gate_status', CAPITAL_NOT_APPROVED)}"
             "（研究通过不等于允许部署）", "",
             "## 逐项判定", "",
             "| 指标 | 实际值 | 条件 | 阈值 | 通过 | 备注 |",
             "|---|---|---|---|---|---|"]
    for c in gate_result["checks"]:
        actual = c["actual"]
        if isinstance(actual, dict):
            actual = "; ".join(f"{k}:{v:+.2%}" for k, v in actual.items())
        elif isinstance(actual, float):
            actual = f"{actual:+.4f}"
        lines.append(f"| {c['criterion']} | {actual} | {c['op']} | {c['threshold']} "
                     f"| {'✅' if c['passed'] else '❌'} | {c.get('note','')} |")
    n = summary["nav"]
    lines += ["", "## NAV 摘要", "",
              f"- 区间：{summary['period']['start']} → {summary['period']['end']}"
              f"（{summary['period']['n_trading_days']} 交易日，{summary['period']['n_rebalances']} 次再平衡）",
              f"- 净年化 {n['ann_return_net']:+.2%} ｜ 毛年化 {n['ann_return_gross']:+.2%}"
              f" ｜ 基准年化 {n['ann_return_bench']:+.2%}",
              f"- **年化净超额 {n['ann_net_excess']:+.2%}** ｜ IR {n['information_ratio']:.2f}"
              f" ｜ 净 MaxDD {n['max_drawdown_net']:.2%}",
              f"- 年化单边换手 {summary['turnover']['annualized_oneway']:.2f}"
              f" ｜ 累计成本 {summary['costs']['total_cost_nav_units']:.4f}（NAV 单位）",
              f"- 拒单事件 {summary['execution']['n_rejection_events']}："
              f"{summary['execution']['rejection_reason_counts']}",
              "", "## 设计缺口（保守实现，见 nav_engine 模块 docstring）", "",
              "- Top-N/基准取研究层同口径（top-quintile of PIT top-1500 / 同池等权）；",
              "- 换手阈值设计未定 → 仅报告不阻断；",
              "- ST 无 PIT 标记 → 板块阈值 + 一字板兜底；",
              "- gate 通过也**不自动升 production**（人工签收）。"]
    (out_dir / "gate_report.md").write_text("\n".join(lines), encoding="utf-8")


__all__ = ["CAPITAL_NOT_APPROVED", "GATE_V1", "RESEARCH_GATE_V2", "GateThresholds", "apply_gate_to_registry",
           "evaluate_gate", "relative_wealth_mdd", "research_gate_v2", "write_gate_reports"]
