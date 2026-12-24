"""逐年走步的 LightGBM、与 v1 的分位融合、IC 与区间。

参数在看到任何结果之前写定，不调。标签是 20 个交易日的截面分位；每年重训一次，只用标签在该年开始前已经走完的样本。
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from quantmind.research.gpu.metrics import moving_block_bootstrap, two_sided_ci
from quantmind.research.info.panel import Panel


@dataclass(frozen=True)
class Config:
    horizon: int = 20
    train_from: int = 2012
    train_step: int = 5                       # 训练只取每第 5 个网格日（网格隔 2 个交易日，即隔 10 日），减少标签重叠
    train_top: int = 3000
    pool: int = 1500
    rounds: int = 300
    seeds: tuple[int, ...] = (0, 1, 2)
    w_info: float = 0.25                      # 融合权重：v1 占 0.75，信息分占 0.25
    params: dict = field(default_factory=lambda: {
        "objective": "l2", "learning_rate": 0.05, "num_leaves": 31, "min_data_in_leaf": 1000, "feature_fraction": 0.7,
        "bagging_fraction": 0.7, "bagging_freq": 1, "lambda_l2": 10.0, "verbosity": -1, "deterministic": True, "force_row_wise": True})


def rank_rows(x: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """每行在 mask 内的平均秩分位 (0, 1]；mask 外或缺失为 NaN。"""
    return pd.DataFrame(np.where(mask, x, np.nan)).rank(axis=1, pct=True).to_numpy("float32")


def walk_forward(feats: Mapping[str, np.ndarray], y: np.ndarray, uni: np.ndarray, p: Panel, rows: np.ndarray, years: Sequence[int],
                 cfg: Config, threads: int = 0) -> tuple[np.ndarray, pd.DataFrame]:
    """返回 [日 × 股票] 的分数（没有任何信息的股票为 NaN）与每年的特征重要性。"""
    import lightgbm as lgb
    known = uni & np.any([np.isfinite(v) for v in feats.values()], axis=0)
    g, s = np.nonzero(known)
    x = np.column_stack([rank_rows(v, uni)[g, s] for v in feats.values()])
    target = rank_rows(y, uni & np.isfinite(y))[g, s] - 0.5
    year, done = p.dates[rows] // 10000, rows + 1 + cfg.horizon           # done：标签用到的最后一行
    out, imp = np.full(uni.shape, np.nan, "float32"), {}
    for yr in years:
        start = np.searchsorted(p.dates, yr * 10000)                      # 该年第一个交易日的行号
        tr = (year >= cfg.train_from) & (done < start) & (np.arange(len(rows)) % cfg.train_step == 0)
        a, b = tr[g] & np.isfinite(target), (year == yr)[g]
        if not a.any() or not b.any():
            continue
        data = lgb.Dataset(x[a], target[a], feature_name=list(feats), free_raw_data=False)
        pred, gain = np.zeros(b.sum()), np.zeros(x.shape[1])
        for seed in cfg.seeds:
            m = lgb.train({**cfg.params, "seed": seed, "num_threads": threads}, data, cfg.rounds)
            pred += m.predict(x[b]) / len(cfg.seeds)
            gain += m.feature_importance("gain")
        out[g[b], s[b]] = pred
        imp[yr] = pd.Series(gain / gain.sum(), index=list(feats))
    return out, pd.DataFrame(imp)


def fuse(v1: np.ndarray, info: np.ndarray, pool: np.ndarray, w: float) -> np.ndarray:
    """选股池内各自取分位后加权；没有信息分的股票按中性 0.5 计；v1 没有分数的股票不给分。"""
    a, b = rank_rows(v1, pool), rank_rows(info, pool)
    return np.where(np.isfinite(a), (1 - w) * a + w * np.where(np.isfinite(b), b, 0.5), np.nan)


def rank_ic(score: np.ndarray, y: np.ndarray, pool: np.ndarray) -> np.ndarray:
    k = pool & np.isfinite(score) & np.isfinite(y)
    n = np.maximum(k.sum(axis=1, keepdims=True), 1)
    a, b = (rank_rows(v, k).astype("float64") for v in (score, y))
    a, b = (v - np.nansum(v, axis=1, keepdims=True) / n for v in (a, b))
    with np.errstate(invalid="ignore"):
        return np.nansum(a * b, axis=1) / np.sqrt(np.nansum(a * a, axis=1) * np.nansum(b * b, axis=1))


def top_excess(score: np.ndarray, y: np.ndarray, pool: np.ndarray, n: int = 300) -> np.ndarray:
    """每日分数最高的 n 只的平均前瞻收益 − 选股池平均（不扣成本）。"""
    k = pool & np.isfinite(y)
    r = pd.DataFrame(np.where(k, score, np.nan)).rank(axis=1, ascending=False, method="first").to_numpy()

    def mean(m: np.ndarray) -> np.ndarray:
        c = m.sum(axis=1)
        return np.where(c > 0, np.where(m, y, 0).sum(axis=1) / np.maximum(c, 1), np.nan)

    return mean(r <= n) - mean(k)


def series_stats(x: np.ndarray, year: np.ndarray, grid_step: int = 2, blocks: Sequence[int] = (20, 60)) -> dict:
    """日序列的均值、区间（块长按交易日给，换算到网格步）与分年均值。"""
    k = np.isfinite(x)
    x, year = x[k], year[k]
    if len(x) < 100:                          # 该段没有足够的日子（如 2016–2017 还没有公告文本），不给统计
        return {"n": int(len(x)), "mean": float("nan"), "yearly": {}, **{f"ci95_block{b}": [float("nan")] * 2 for b in blocks}}
    out = {"n": int(len(x)), "mean": float(x.mean()), "yearly": {str(y): float(x[year == y].mean()) for y in np.unique(year)}}
    for b in blocks:
        out[f"ci95_block{b}"] = two_sided_ci(moving_block_bootstrap(x, max(b // grid_step, 1), 10_000, 0), 0.95)
    return out


__all__ = ["Config", "fuse", "rank_ic", "rank_rows", "series_stats", "top_excess", "walk_forward"]
