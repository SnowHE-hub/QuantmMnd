"""quantmind.v2.arena.phases — 市场阶段划分（规则在看任何赛马结果之前固定，见 docs/work/tasks/V2-G2.md §2.2）.

全部按时点：第 t 天的标签只用到 t 及之前的指数收盘；把第 t 天的收益归到第 t − 1 天收盘时已知的标签（label_for_returns）。
1. 趋势（主划分，中证 1000）：MA120 = 近 120 日收盘均值，斜率 = MA120 / 20 日前的 MA120 − 1；
   收盘 > MA120 且斜率 > 0 → 上行；收盘 < MA120 且斜率 < 0 → 下行；其余 → 震荡。
   去抖：新状态要连续 5 个交易日成立才切换（之前沿用旧状态）。历史不够 140 日的为空。
2. 回撤（第二划分，中证 1000）：收盘相对近 250 日最高收盘的回撤 ≤ −20% → 深度回撤，否则 → 常态。
3. 趋势（第三划分，沪深 300），规则同 1，只作描述。
Alpha 的态势标签（A3 / A4）如果到 G3 时已有，只作为额外的描述性划分，不替换以上规则。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

MA, SLOPE_LAG, CONFIRM = 120, 20, 5
DD_LOOKBACK, DD_THRESHOLD = 250, -0.20
UP, DOWN, RANGE = "上行", "下行", "震荡"
DEEP, NORMAL = "深度回撤", "常态"
SEGMENTATIONS = {"trend_csi1000": ("中证1000", "trend"), "drawdown_csi1000": ("中证1000", "drawdown"),
                 "trend_hs300": ("沪深300", "trend")}
RULES = {
    "trend": f"收盘 > MA{MA} 且 MA{MA} 相对 {SLOPE_LAG} 日前上升 → {UP}；收盘 < MA{MA} 且下降 → {DOWN}；其余 → {RANGE}；"
             f"新状态连续 {CONFIRM} 个交易日成立才切换",
    "drawdown": f"收盘相对近 {DD_LOOKBACK} 日最高收盘的回撤 ≤ {DD_THRESHOLD:.0%} → {DEEP}，否则 → {NORMAL}",
    "attribution": "第 t 天的收益归到 t − 1 收盘时已知的标签（只用过去的数据）",
    "segmentations": {k: {"index": v[0], "kind": v[1]} for k, v in SEGMENTATIONS.items()},
    "primary": "trend_csi1000",
}


def trend_raw(close: pd.Series) -> pd.Series:
    c = close.astype(float)
    ma = c.rolling(MA, min_periods=MA).mean()
    slope = ma / ma.shift(SLOPE_LAG) - 1
    out = pd.Series(np.where((c > ma) & (slope > 0), UP, np.where((c < ma) & (slope < 0), DOWN, RANGE)),
                    index=c.index, dtype=object)
    out[ma.isna() | slope.isna()] = None
    return out


def confirm(raw: pd.Series, k: int = CONFIRM) -> pd.Series:
    """去抖：当前状态只有在新原始状态连续 k 天成立后才切换。只看过去，按时点。"""
    out, cur, cand, run = [], None, None, 0
    for v in raw.to_numpy():
        if v is None or (isinstance(v, float) and np.isnan(v)):
            out.append(None)
            cand, run = None, 0
            continue
        if cur is None:
            cur = v
        elif v == cur:
            cand, run = None, 0
        else:
            run = run + 1 if v == cand else 1
            cand = v
            if run >= k:
                cur, cand, run = v, None, 0
        out.append(cur)
    return pd.Series(out, index=raw.index, dtype=object)


def trend_labels(close: pd.Series) -> pd.Series:
    return confirm(trend_raw(close))


def drawdown_labels(close: pd.Series) -> pd.Series:
    c = close.astype(float)
    peak = c.rolling(DD_LOOKBACK, min_periods=DD_LOOKBACK).max()
    dd = c / peak - 1
    out = pd.Series(np.where(dd <= DD_THRESHOLD, DEEP, NORMAL), index=c.index, dtype=object)
    out[peak.isna()] = None
    return out


def market_phases(index_close: pd.DataFrame) -> pd.DataFrame:
    """index_close：列 = 指数中文名（sim_data.indexes 的输出）。返回每天的各划分标签（t 收盘时已知）。"""
    out = {}
    for name, (idx, kind) in SEGMENTATIONS.items():
        if idx not in index_close.columns:
            continue
        c = index_close[idx].dropna()
        out[name] = trend_labels(c) if kind == "trend" else drawdown_labels(c)
    return pd.DataFrame(out)


def label_for_returns(labels: pd.Series) -> pd.Series:
    """第 t 天的收益归到 t − 1 收盘时已知的阶段。"""
    return labels.shift(1)
