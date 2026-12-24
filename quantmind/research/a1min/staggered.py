"""错开起始日的多批组合：每批用原样的 ``StratifiedNavEngine`` 独立运行，合成后按研究闸门 v2 评估。

为什么要错开：T-052 与 T-064 的前期检查都显示，单批组合的结果对调仓日落在哪一天很敏感。
持有 20 个交易日、起始日依次错开 2 个交易日，共 10 批；每批资金相同，合成的日收益 = 各批日收益的平均。

指标口径与 T-030 的 ``nav_metrics`` 相同（252 日几何年化、相对财富回撤、日超额的 IR），只有一处不同：
T-030 的分年超额用"年内首日到末日"的净值比，漏掉每年第一个交易日的收益；这里把全年每一天都算进去。
"""
from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass

import numpy as np
import pandas as pd

from quantmind.execution import nav_engine
from quantmind.execution.nav_engine import NavConfig, PriceStore
from quantmind.execution.nav_stratified import StratifiedNavEngine
from quantmind.research.gpu.metrics import moving_block_bootstrap, two_sided_ci

#: 研究闸门 v2（用户 2026-10 裁定，T-030 使用）；资金闸门始终 NOT_APPROVED
GATE_V2 = {"ann_net_excess_min": 0.05, "max_relative_wealth_drawdown": 0.12, "information_ratio_min": 1.0}
#: T-027 判定分层"有效"的规则，原样沿用
T027_RULE = {"beta_drop_min": 0.10, "ann_net_diff_min": -0.01, "ir_drop_max": 0.10}


@dataclass(frozen=True)
class Plan:
    """评估窗口与各批的决策日。``first_decision`` 是第 0 批的第一个决策日。"""

    first_decision: pd.Timestamp
    eval_start: pd.Timestamp
    eval_end: pd.Timestamp
    horizon: int = 20
    offsets: tuple[int, ...] = tuple(range(0, 20, 2))

    def dates(self, calendar: pd.DatetimeIndex, offset: int) -> pd.DatetimeIndex:
        """第 ``offset`` 批的全部决策日；必须在评估开始前就已建仓（决策日 ≤ 开始日前第 2 个交易日）。"""
        cal = calendar[calendar <= self.eval_end]
        i0, s = cal.get_indexer([self.first_decision])[0], cal.searchsorted(self.eval_start)
        if i0 < 0:
            raise ValueError(f"{self.first_decision.date()} is not a trading day in the price panel")
        if not 0 <= offset < self.horizon:
            raise ValueError("offset must be within one holding period")
        if i0 + offset > s - 2:
            raise ValueError(f"offset {offset} would not be invested before {self.eval_start.date()}")
        return cal[i0 + offset::self.horizon]


@contextmanager
def shared_price_store(prices: pd.DataFrame, store: PriceStore) -> Iterator[None]:
    """引擎对 ``prices`` 新建 ``PriceStore`` 时改用现成的 ``store``（只读、可跨批共用），省去每次几十秒的透视。

    引擎代码不改。``store`` 必须从同一张表建好，且起点不晚于引擎要的起点；多出来的更早行情不影响结果（测试覆盖）。
    """
    real = nav_engine.PriceStore

    def make(p: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp) -> PriceStore:
        if p is not prices:
            return real(p, start, end)
        if store.calendar[0] > start + pd.Timedelta(days=15) or store.calendar[-1] != end:
            raise ValueError("the shared price store does not cover the window this engine needs")
        return store

    nav_engine.PriceStore = make
    try:
        yield
    finally:
        nav_engine.PriceStore = real


def run_sleeve(scores: pd.DataFrame, prices: pd.DataFrame, dates: pd.DatetimeIndex, cfg: NavConfig, *,
               amihud: pd.DataFrame, exposures: pd.DataFrame | None = None, dims: tuple[str, ...] = ()) -> dict:
    """一批：只保留这批决策日的分数，交给引擎。每个决策日都必须有分数。"""
    s = scores[scores["as_of"].isin(dates)]
    missing = dates.difference(pd.DatetimeIndex(s["as_of"].unique()))
    if len(missing):
        raise ValueError(f"no scores on {len(missing)} decision dates, first {missing[0].date()}")
    return StratifiedNavEngine(s, prices, cfg, amihud=amihud, exposures=exposures, dims=dims).run()


def sleeve_returns(result: Mapping, plan: Plan) -> pd.DataFrame:
    """一批在评估窗口内的逐日净收益与基准收益。"""
    n = result["nav_daily"].set_index("date")[["nav_net", "nav_bench"]].pct_change()
    n = n[(n.index >= plan.eval_start) & (n.index <= plan.eval_end)]
    if n.isna().any().any():
        raise ValueError("missing daily returns inside the evaluation window")
    return n.rename(columns={"nav_net": "net", "nav_bench": "bench"})


def composite(sleeves: Sequence[pd.DataFrame]) -> pd.DataFrame:
    """各批等资金合成：逐日收益的简单平均。各批日期必须完全一致。"""
    if any(not s.index.equals(sleeves[0].index) for s in sleeves):
        raise ValueError("sleeves cover different dates")
    return sum(sleeves) / len(sleeves)


def gate_metrics(r: pd.DataFrame) -> dict:
    """``r``：评估窗口的逐日 ``net``、``bench`` 收益。返回研究闸门 v2 的四项指标、是否通过、事后 beta。"""
    years = len(r) / 252.0
    n, b = (1 + r["net"]).cumprod(), (1 + r["bench"]).cumprod()
    ann_n, ann_b = float(n.iloc[-1] ** (1 / years) - 1), float(b.iloc[-1] ** (1 / years) - 1)
    ex = r["net"] - r["bench"]
    q = np.concatenate([[1.0], (n / b).to_numpy()])
    yearly = {str(y): float((1 + g["net"]).prod() / (1 + g["bench"]).prod() - 1) for y, g in r.groupby(r.index.year)}
    m = {"n_days": int(len(r)), "ann_net": ann_n, "ann_bench": ann_b, "ann_net_excess": ann_n - ann_b,
         "information_ratio": float(ex.mean() / ex.std() * np.sqrt(252)) if ex.std() > 0 else 0.0,
         "max_relative_wealth_drawdown": float((1 - q / np.maximum.accumulate(q)).max()),
         "yearly_net_excess": yearly,
         "beta": float(np.cov(r["net"], r["bench"])[0, 1] / r["bench"].var())}
    checks = {"ann_net_excess": m["ann_net_excess"] >= GATE_V2["ann_net_excess_min"],
              "max_relative_wealth_drawdown": m["max_relative_wealth_drawdown"] <= GATE_V2["max_relative_wealth_drawdown"],
              "information_ratio": m["information_ratio"] >= GATE_V2["information_ratio_min"],
              "every_year_positive": all(v > 0 for v in yearly.values())}
    m["gate_v2_checks"] = {k: bool(v) for k, v in checks.items()}
    m["research_gate_v2_pass"] = bool(all(checks.values()))
    m["capital_gate_status"] = "NOT_APPROVED"
    return m


def paired(a: pd.DataFrame, b: pd.DataFrame, blocks: Sequence[int] = (20, 60), n_boot: int = 10_000) -> dict:
    """两个合成组合的日净收益差（同基准），年化 ×252；移动块自助法，种子 0。"""
    d = (a["net"] - b["net"]).to_numpy()
    out: dict = {"ann_mean_diff": float(d.mean() * 252)}
    for k in blocks:
        out[f"ci95_block{k}"] = two_sided_ci(moving_block_bootstrap(d, k, n_boot, 0) * 252, 0.95)
    out["yearly_diff"] = {str(y): float(g.mean() * 252) for y, g in (a["net"] - b["net"]).groupby(a.index.year)}
    return out


def excess_ci(r: pd.DataFrame, blocks: Sequence[int] = (20, 60), n_boot: int = 10_000) -> dict:
    """日净超额的年化均值及区间。"""
    d = (r["net"] - r["bench"]).to_numpy()
    return {"ann_mean": float(d.mean() * 252),
            **{f"ci95_block{k}": two_sided_ci(moving_block_bootstrap(d, k, n_boot, 0) * 252, 0.95) for k in blocks}}


def t027_rule(plain: Mapping, grouped: Mapping, ann_net_diff: float) -> dict:
    """T-027 的"有效"规则：事后 beta 至少低 0.10、相对回撤更浅、年化净收益差 ≥ −1%、IR 降幅 ≤ 0.10，四条都满足。"""
    c = {"beta_drop": plain["beta"] - grouped["beta"] >= T027_RULE["beta_drop_min"],
         "drawdown_shallower": grouped["max_relative_wealth_drawdown"] < plain["max_relative_wealth_drawdown"],
         "ann_net_diff": ann_net_diff >= T027_RULE["ann_net_diff_min"],
         "ir_drop": plain["information_ratio"] - grouped["information_ratio"] <= T027_RULE["ir_drop_max"]}
    return {"checks": {k: bool(v) for k, v in c.items()}, "effective": bool(all(c.values()))}


def pass_probability(r: pd.DataFrame, n_days: int, *, scale: float, block: int = 20, n_boot: int = 4000,
                     seed: int = 0) -> float:
    """长度 ``n_days`` 的新区间里，前三项闸门指标同时过线的概率（移动块自助法）。

    ``scale`` 把日超额的均值乘以该系数：1 = 真实水平等于本样本的估计，0.5 = 打五折，0 = 没有本事。
    不含"每年为正"一条，因为它取决于新区间怎样切年份。
    """
    rng = np.random.default_rng(seed)
    ex, b = (r["net"] - r["bench"]).to_numpy(), r["bench"].to_numpy()
    ex = ex - ex.mean() * (1 - scale)
    k = int(np.ceil(n_days / block))
    idx = (rng.integers(0, len(ex) - block + 1, (n_boot, k))[:, :, None] + np.arange(block)).reshape(n_boot, -1)[:, :n_days]
    e, bb = ex[idx], b[idx]
    n, m = np.cumprod(1 + bb + e, axis=1), np.cumprod(1 + bb, axis=1)
    y = n_days / 252.0
    ann = n[:, -1] ** (1 / y) - m[:, -1] ** (1 / y)
    ir = e.mean(1) / e.std(1, ddof=1) * np.sqrt(252)
    q = np.concatenate([np.ones((n_boot, 1)), n / m], axis=1)
    dd = (1 - q / np.maximum.accumulate(q, axis=1)).max(1)
    ok = ((ann >= GATE_V2["ann_net_excess_min"]) & (ir >= GATE_V2["information_ratio_min"])
          & (dd <= GATE_V2["max_relative_wealth_drawdown"]))
    return float(ok.mean())


__all__ = ["GATE_V2", "T027_RULE", "Plan", "composite", "excess_ci", "gate_metrics", "paired", "pass_probability",
           "run_sleeve", "shared_price_store", "sleeve_returns", "t027_rule"]
