"""退市感知的前向收益、过去收益（动量 / 公告反应）.

口径（预登记 §4）：d0 收盘 → d0 之后第 h 个交易日收盘，复权收盘；
- 已退市且最后有价日 ≤ 目标日：用最后可交易价（真实亏损进样本，与 p2_build_v6 相同）；
- 停牌未退市、目标日无价：主口径用最后已知价（向前填充），敏感性记缺失；
- 目标日超出面板（未到期）：缺失。
"""
from __future__ import annotations

import numpy as np

from quantmind.v2.veto_study.data import Market


def forward_returns(m: Market, i: np.ndarray, j: np.ndarray, h: int, suspension: str = "ffill") -> tuple[np.ndarray, dict]:
    i = np.asarray(i, dtype=int)
    j = np.asarray(j, dtype=int)
    n = len(m.days)
    base = m.adj[i, j]
    base_ok = m.traded[i, j] & np.isfinite(base) & (base > 0)
    t = i + h
    mature = t < n
    tc = np.minimum(t, n - 1)
    raw = m.adj[tc, j]
    ff = m.adj_ff[tc, j]
    delisted = m.has_delist[j] & (m.last_trade_idx[j] <= tc) & mature
    if suspension == "ffill":
        ex = ff
    elif suspension == "nan":
        ex = np.where(np.isnan(raw) & ~delisted, np.nan, ff)
    else:
        raise ValueError(suspension)
    with np.errstate(invalid="ignore", divide="ignore"):
        ret = np.where(base_ok & mature, ex / base - 1.0, np.nan)
    flags = {"exit_ffilled": np.isnan(raw) & mature & base_ok, "delisted": delisted & base_ok, "mature": mature, "base_ok": base_ok}
    return ret, flags


def past_return(m: Market, i: np.ndarray, j: np.ndarray, n: int) -> np.ndarray:
    """adj(i) / adj_ff(i − n) − 1（动量、公告反应用）。"""
    i = np.asarray(i, dtype=int)
    j = np.asarray(j, dtype=int)
    i0 = i - n
    ok = i0 >= 0
    b = m.adj_ff[np.maximum(i0, 0), j]
    a = m.adj[i, j]
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(ok & np.isfinite(a) & np.isfinite(b) & (b > 0), a / b - 1.0, np.nan)
