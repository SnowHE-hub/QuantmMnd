"""quantmind.v2.regime_v4.placebo — G 的安慰剂检验、叠加层假设的块自助检验、判定门槛（预登记 §4–§7）.

全部是纯计算：输入 cap / 收益 / 触发序列，输出统计量；读数据只在 `pool_next_open_returns` 里。
- G = Σ (cap_v4 − cap_v3)·r_{t+1}；G2 = 两条路由净值最大回撤之差（v4 − v3，回撤为负数，越大越好）；
- 块置换安慰剂：v4 cap 序列随机循环平移后按块长切块、打乱块的顺序（标签的多重集合不变，段结构在块内保留）；
- 随机切换日安慰剂：v3 cap 不动，v4 相对 v3 的每一段改动整体平移 ±[5, 20] 个交易日；
- 判定：两种安慰剂下 G 都高于 95 分位、G2 不低于块置换 G2* 的 50 分位、块长敏感性全部通过 → "检测到"；
  门槛（≥ 250 前瞻日、≥ 12 次切换）没过、或 cap 相同的日子 ≥ 90% → 不下结论。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

DETECTED, NOT_DETECTED, UNRELIABLE, NOT_YET = "检测到", "未检测到", "无法进行可靠推断", "门槛未到，不下结论"


def g_stat(cap4: np.ndarray, cap3: np.ndarray, r: np.ndarray) -> float:
    return float(np.sum((np.asarray(cap4, float) - np.asarray(cap3, float)) * np.asarray(r, float)))


def max_drawdown(cap: np.ndarray, r: np.ndarray) -> float:
    nav = np.cumprod(1 + np.asarray(cap, float) * np.asarray(r, float))
    peak = np.maximum.accumulate(np.concatenate([[1.0], nav]))[1:]
    return float(np.min(nav / peak - 1)) if len(nav) else 0.0


def g2_stat(cap4, cap3, r) -> float:
    return max_drawdown(cap4, r) - max_drawdown(cap3, r)


def block_permute(x: np.ndarray, block: int, rng: np.random.Generator) -> np.ndarray:
    """随机循环平移后切成长度 block 的块（最后一块可能更短），打乱块的顺序再拼接。"""
    x = np.asarray(x)
    n = len(x)
    if n == 0:
        return x.copy()
    b = max(1, min(int(block), n))
    y = np.roll(x, -int(rng.integers(0, n)))
    blocks = [y[i:i + b] for i in range(0, n, b)]
    order = rng.permutation(len(blocks))
    return np.concatenate([blocks[i] for i in order])


def change_runs(cap4: np.ndarray, cap3: np.ndarray) -> list[tuple[int, int]]:
    """cap_v4 ≠ cap_v3 的连续段 [start, end)。"""
    diff = ~np.isclose(np.asarray(cap4, float), np.asarray(cap3, float))
    runs, i, n = [], 0, len(diff)
    while i < n:
        if diff[i]:
            j = i
            while j < n and diff[j]:
                j += 1
            runs.append((i, j))
            i = j
        else:
            i += 1
    return runs


def random_shift(cap4: np.ndarray, cap3: np.ndarray, lo: int, hi: int, rng: np.random.Generator) -> np.ndarray:
    """v3 不动；v4 的每一段改动整体平移 s 天（|s| ~ U{lo..hi}，方向随机），出界部分丢弃，后面的段覆盖前面的段。"""
    cap4, cap3 = np.asarray(cap4, float), np.asarray(cap3, float)
    out = cap3.copy()
    n = len(cap3)
    for a, b in change_runs(cap4, cap3):
        s = int(rng.integers(lo, hi + 1)) * (1 if rng.random() < 0.5 else -1)
        for k in range(a, b):
            j = k + s
            if 0 <= j < n:
                out[j] = cap4[k]
    return out


def placebo_dist(cap4, cap3, r, kind: str, n_boot: int, seed: int, block: int = 13, shift=(5, 20)) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    cap4, cap3, r = (np.asarray(v, float) for v in (cap4, cap3, r))
    G, G2 = np.empty(n_boot), np.empty(n_boot)
    for i in range(n_boot):
        c = block_permute(cap4, block, rng) if kind == "block" else random_shift(cap4, cap3, shift[0], shift[1], rng)
        G[i] = g_stat(c, cap3, r)
        G2[i] = g2_stat(c, cap3, r)
    return G, G2


def n_switches(states: pd.Series) -> int:
    s = pd.Series(states).dropna()
    return int((s != s.shift()).sum() - 1) if len(s) else 0


def gate_status(states_v4: pd.Series, cfg: dict, n_days: int | None = None) -> dict:
    g = cfg["gates"]
    n = int(len(states_v4) if n_days is None else n_days)
    sw = n_switches(states_v4)
    return {"forward_days": n, "switches": sw, "need_days": int(g["min_forward_days"]), "need_switches": int(g["min_switches"]),
            "passed": n >= int(g["min_forward_days"]) and sw >= int(g["min_switches"]),
            "interim_due": n >= int(g["interim_days"])}


def g_test(cap4, cap3, r, states_v4: pd.Series, cfg: dict, blocks: list[int] | None = None) -> dict:
    """G 的唯一一次判定（预登记 §5）。门槛未过时只返回门槛状态，不计算安慰剂。"""
    P = cfg["placebo"]
    cap4, cap3, r = (np.asarray(v, float) for v in (cap4, cap3, r))
    gate = gate_status(states_v4, cfg, len(r))
    res = {"gate": gate}
    same = float(np.isclose(cap4, cap3).mean()) if len(r) else 1.0
    res["identical_share"] = same
    if not gate["passed"]:
        res["verdict"] = NOT_YET
        return res
    if same >= float(P["identical_share_max"]):
        res["verdict"] = UNRELIABLE
        return res
    G, G2 = g_stat(cap4, cap3, r), g2_stat(cap4, cap3, r)
    q, q2 = float(P["quantile"]), float(P["g2_quantile"])
    B, seed = int(P["n_boot"]), int(P["seed"])
    if blocks is None:
        from quantmind.v2.pillars.weights import politis_white
        blocks = [int(P["block"])] + [politis_white(cap4 - cap3) if b == "politis_white" else int(b) for b in P["block_sensitivity"]]
    by_block = {}
    for b in blocks:
        g_, g2_ = placebo_dist(cap4, cap3, r, "block", B, seed, block=b)
        by_block[int(b)] = {"q": float(np.quantile(g_, q)), "p": float((1 + np.sum(g_ >= G)) / (B + 1)),
                            "g2_q50": float(np.quantile(g2_, q2)), "pass": np.quantile(g_, q) < G and np.quantile(g2_, q2) <= G2}
    gs, _ = placebo_dist(cap4, cap3, r, "shift", B, seed, shift=(int(P["shift_min_td"]), int(P["shift_max_td"])))
    shift_pass = np.quantile(gs, q) < G
    main = by_block[int(blocks[0])]
    sens_ok = all(v["pass"] for v in by_block.values())
    p_shift = float((1 + np.sum(gs >= G)) / (B + 1))
    res.update({"G": G, "G2": G2, "block_placebo": by_block, "shift_placebo": {"q": float(np.quantile(gs, q)),
                "p": p_shift, "pass": bool(shift_pass)}})
    # 进 Holm 族（m = 4，预登记 §12）的 G 的 p：两种安慰剂都要过，取两者较大者
    res["p_family"] = max(main["p"], p_shift)
    res["placebo_pass"] = bool(main["pass"] and shift_pass and sens_ok)
    if main["pass"] and shift_pass and sens_ok:
        res["verdict"] = DETECTED
    else:
        res["verdict"] = NOT_DETECTED
        if main["pass"] and shift_pass and not sens_ok:
            res["note"] = "对块长敏感"
    return res


# ---------------------------------------------------------------- 叠加层假设
def group_diff_boot(y: np.ndarray, flag: np.ndarray, block: int, n_boot: int, seed: int) -> dict:
    """θ = mean(y | flag = 0) − mean(y | flag = 1)（假设：触发组更低 → θ > 0）。移动块自助（不循环）对 (y, flag) 成对抽块，
    中心化单侧 p = (1 + #{θ* − θ̂ ≥ θ̂}) / (B + 1)。"""
    y, flag = np.asarray(y, float), np.asarray(flag, float)
    ok = np.isfinite(y) & np.isfinite(flag)
    y, flag = y[ok], flag[ok].astype(bool)
    n = len(y)
    if n < 2 or flag.sum() == 0 or (~flag).sum() == 0:
        return {"n": int(n), "n_trigger": int(flag.sum()), "theta": None, "p_one_sided": None}
    th = float(y[~flag].mean() - y[flag].mean())
    b = max(1, min(int(block), n))
    rng = np.random.default_rng(seed)
    k = int(np.ceil(n / b))
    boots = np.empty(n_boot)
    for i in range(0, n_boot, 1000):
        m = min(1000, n_boot - i)
        idx = (rng.integers(0, n - b + 1, size=(m, k))[:, :, None] + np.arange(b)).reshape(m, -1)[:, :n]
        yy, ff = y[idx], flag[idx]
        n1 = ff.sum(1)
        n0 = n - n1
        s1 = (yy * ff).sum(1)
        s0 = (yy * ~ff).sum(1)
        with np.errstate(invalid="ignore", divide="ignore"):
            boots[i:i + m] = s0 / n0 - s1 / n1
    boots = boots[np.isfinite(boots)]
    p = float((1 + np.sum(boots - th >= th)) / (len(boots) + 1))
    return {"n": int(n), "n_trigger": int(flag.sum()), "block": b, "theta": th, "p_one_sided": p,
            "ci95": [float(np.percentile(boots, 2.5)), float(np.percentile(boots, 97.5))]}


def family_tests(g_res: dict, data: dict[str, tuple[np.ndarray, np.ndarray]], cfg: dict, n_days: int,
                 blocks_extra: dict | None = None) -> dict:
    """确认性判定的唯一入口（预登记 §12 修订：Holm m = 4，族 = G + H_e1 + H_p1 + H_p2，族错误率 ≤ 5%）。
    g_res：g_test 的结果；data：叠加层假设名 → (y, flag)。只在 G 的门槛（≥ 250 前瞻日、≥ 12 次切换）首次通过的那天判定一次；
    门槛未到 / 无法可靠推断 / 触发日不足的成员以 p = 1 留在族里（不从族里拿掉）。
    G "检测到" = 安慰剂条件全部满足（g_test 的 placebo_pass）且在 Holm 族里被拒绝；H 同 §6（块长敏感性另需全部 ≤ α）。"""
    Hc = cfg["hypotheses"]
    m = int(Hc["holm_m"])
    if 1 + len(data) != m:
        raise ValueError(f"Holm family must have {m} members (G + {m - 1} hypotheses), got G + {len(data)}")
    return hypothesis_tests(data, cfg, n_days, blocks_extra, g_res=g_res)


def hypothesis_tests(data: dict[str, tuple[np.ndarray, np.ndarray]], cfg: dict, n_days: int, blocks_extra: dict | None = None,
                     g_res: dict | None = None) -> dict:
    """data：假设名 → (y, flag)。门槛：前瞻日 ≥ 250 且触发日 ≥ 20，否则该假设不下结论（p 按 1 留在族里）。
    g_res 给定时 G 作为族的第一个成员（p = g_res["p_family"]）；确认性判定请用 family_tests（会核对族大小 = holm_m）。"""
    from quantmind.v2.pillars.weights import holm, politis_white
    Hc, g = cfg["hypotheses"], cfg["gates"]
    out, ps = {}, []
    if g_res is not None:
        gp = g_res.get("p_family") if g_res.get("verdict") not in (NOT_YET, UNRELIABLE) else None
        ps.append(gp)
    for name, (y, f) in data.items():
        ntr = int(np.nansum(np.asarray(f, float) == 1))
        ok = n_days >= int(g["min_forward_days"]) and ntr >= int(g["min_trigger_days"])
        r = {"n_trigger": ntr, "gate_passed": ok}
        if ok:
            r["main"] = group_diff_boot(y, f, int(Hc["block"]), int(Hc["n_boot"]), int(Hc["seed"]))
            sens = {}
            bl = [politis_white(np.asarray(y, float)) if b == "politis_white" else int(b) for b in Hc["block_sensitivity"]]
            bl += (blocks_extra or {}).get(name, [])
            for b in bl:
                sens[int(b)] = group_diff_boot(y, f, int(b), int(Hc["n_boot"]), int(Hc["seed"]))["p_one_sided"]
            r["sensitivity_p"] = sens
            ps.append(r["main"]["p_one_sided"])
        else:
            ps.append(None)
        out[name] = r
    rej = holm(ps, float(Hc["alpha"]))
    if g_res is not None:
        gr = dict(g_res)
        gr["holm_rejected"] = bool(rej[0])
        if gr.get("verdict") not in (NOT_YET, UNRELIABLE):
            gr["verdict"] = DETECTED if (gr.get("placebo_pass") and rej[0]) else NOT_DETECTED
            if gr.get("placebo_pass") and not rej[0]:
                gr["note"] = f"安慰剂条件满足，但 Holm（m = {len(ps)}）未拒绝"
        rej = rej[1:]
        out = {"G": gr, **out}
        out["_family"] = {"holm_m": len(ps), "alpha": float(Hc["alpha"]), "p": ps}
    for r, rj in zip([v for k, v in out.items() if k not in ("G", "_family")], rej, strict=True):
        if not r["gate_passed"]:
            r["verdict"] = NOT_YET
        elif rj:
            sens_ok = all(v is not None and v <= float(Hc["alpha"]) for v in r["sensitivity_p"].values())
            r["verdict"] = DETECTED if sens_ok else NOT_DETECTED
            if not sens_ok:
                r["note"] = "对块长敏感"
        else:
            r["verdict"] = NOT_DETECTED
    return out


def mde(sigma: float, n: int, alpha_z: float = 1.645, power_z: float = 0.8416) -> float:
    """单样本均值的最小可检测效应（近似）：(z_α + z_β) · σ / √n。"""
    return float((alpha_z + power_z) * sigma / np.sqrt(n))


# ---------------------------------------------------------------- 收益（只在判定时读数据）
def pool_next_open_returns(dates, pool_fn=None, prices: dict | None = None) -> pd.Series:
    """r_{t+1}：as_of D 的研究池等权、D+1 开盘买入、D+2 开盘卖出的复权收益（D+1 开盘无成交的剔除；D+2 无开盘价的剔除）。
    prices：{'open', 'adj', 'vol'} 宽表（交易日 × 代码）；缺省读 api_analytics.market()。"""
    if pool_fn is None:
        from quantmind.v2.pillars.common import research_pool
        pool_fn = lambda d: research_pool(d)[0]  # noqa: E731
    if prices is None:
        from quantmind.line_a.api_analytics import market
        mk = market()
        prices = {"open": mk["open"], "adj": mk["adj"], "vol": mk["vol"]}
    op, adj, vol = prices["open"], prices["adj"], prices["vol"]
    days = op.index
    out = {}
    for d in pd.to_datetime(dates):
        i = days.searchsorted(d)
        if i >= len(days) or days[i] != d or i + 2 >= len(days):
            out[d] = np.nan
            continue
        e, x = days[i + 1], days[i + 2]
        pool = [t for t in pool_fn(d) if t in op.columns]
        oe = (op.loc[e, pool] * adj.loc[e, pool]).where(vol.loc[e, pool] > 0)
        ox = op.loc[x, pool] * adj.loc[x, pool]
        rr = (ox / oe - 1).replace([np.inf, -np.inf], np.nan).dropna()
        out[d] = float(rr.mean()) if len(rr) else np.nan
    return pd.Series(out)
