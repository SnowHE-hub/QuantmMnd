"""quantmind.v2.arena.inference — K 块确认性推断（V2-G2 登记后改动 5，外部统计审稿 2026-10-26，揭盲前锁定）.

- 移动块自助：对完整的聚合日差序列 d_t 重采样（不分别重采样两臂）。块起点在 0 … n − b 上均匀抽取，块不跨过序列末尾、
  不循环，拼接后截断到等长 n（与 research/gpu/metrics.moving_block_bootstrap 同一抽样方式）；分块生成，控制内存。
- 单侧检验 H0: θ ≤ 0 对 H1: θ > 0，中心化统计量：p = (1 + #{θ*_b − θ̂ ≥ θ̂}) / (B + 1)；Monte Carlo 误差 √(p(1 − p) / B)。
- Holm step-down（四档，FWER ≤ 5%）为主判定；Romano–Wolf / max-T step-down（同一组块索引、四维同步重采样）为辅助。
- 块长：20 日为主；10 / 40 / 60 日与修正版 Politis–White（Patton, Politis & White 2009 的循环块自助版本）为敏感性。
- 功效：解析 MDE（单侧 α 与 80% 功效）与模拟功效（把中心化的 d_t 按块重采样再加上年化 1pp / 2pp 的常数效应）。
θ 是"年化净简单日收益差"= 252 × mean(d_t)，不是 CAGR 或终值的差。
另有 U3 稳健性附录用的 HAC 标准误（hac_se / driscoll_kraay / hac_test，2026-10-31，不属于登记的判定，不改写 G3 结论）。
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

ANN = 252
B_MAIN, BLOCK_MAIN, SEED = 50_000, 20, 0
BLOCKS_SENS = (10, 40, 60)
CHUNK = 2_000


def block_indices(n: int, block: int, n_boot: int, rng: np.random.Generator) -> np.ndarray:
    """(n_boot, n) 的下标：每行由 ⌈n / b⌉ 个长度 b 的块拼成（起点 ∈ [0, n − b]），截断到 n。"""
    b = int(min(max(block, 1), n))
    k = int(math.ceil(n / b))
    starts = rng.integers(0, n - b + 1, size=(n_boot, k))
    return (starts[:, :, None] + np.arange(b)).reshape(n_boot, -1)[:, :n]


def boot_means(X: np.ndarray, block: int, n_boot: int = B_MAIN, seed: int = SEED) -> np.ndarray:
    """X：(n,) 或 (n, m)。同一组块索引同步重采样各列，返回 (n_boot,) 或 (n_boot, m) 的均值。"""
    X = np.asarray(X, dtype=float)
    two = X.ndim == 2
    Xm = X if two else X[:, None]
    n = len(Xm)
    rng = np.random.default_rng(seed)
    out = np.empty((n_boot, Xm.shape[1]))
    for s in range(0, n_boot, CHUNK):
        m = min(CHUNK, n_boot - s)
        idx = block_indices(n, block, m, rng)
        out[s:s + m] = Xm[idx].mean(axis=1)
    return out if two else out[:, 0]


def one_sided(d, block: int = BLOCK_MAIN, n_boot: int = B_MAIN, seed: int = SEED) -> dict:
    d = np.asarray(d, dtype=float)
    th = float(d.mean() * ANN)
    bt = boot_means(d, block, n_boot, seed) * ANN
    exceed = int(((bt - th) >= th).sum())
    p = (1 + exceed) / (n_boot + 1)
    lo95, hi95 = np.percentile(bt, [2.5, 97.5])
    lo98, hi98 = np.percentile(bt, [0.625, 99.375])
    return {"theta": th, "p_one_sided": float(p), "p_mc_se": float(math.sqrt(p * (1 - p) / n_boot)), "block": int(block),
            "n_boot": int(n_boot), "seed": int(seed), "n_days": int(len(d)), "se_boot": float(bt.std(ddof=1)),
            "ci95": [float(lo95), float(hi95)], "ci98.75": [float(lo98), float(hi98)]}


def holm(pvals: dict, alpha: float = 0.05) -> dict:
    """{名字: p} → {名字: {"reject", "rank", "threshold"}}。从小到大与 α/m、α/(m−1)… 比，第一次不通过就停。"""
    items = sorted(pvals.items(), key=lambda kv: (kv[1], kv[0]))
    m, out, stop = len(items), {}, False
    for i, (k, p) in enumerate(items):
        thr = alpha / (m - i)
        rej = (not stop) and p <= thr
        stop = stop or not rej
        out[k] = {"reject": bool(rej), "rank": i + 1, "threshold": thr, "p": float(p)}
    return out


def romano_wolf(D: pd.DataFrame, block: int = BLOCK_MAIN, n_boot: int = B_MAIN, seed: int = SEED,
                alpha: float = 0.05) -> dict:
    """四维 D_t（列 = 档）同步重采样的 max-T step-down（单侧，学生化）：t_j = θ̂_j / se_j，t*_j = (θ*_j − θ̂_j) / se_j。
    每一步取剩余集合里 max t* 的 1 − α 分位为临界值，拒绝 t_j 超过它的，直到没有新的拒绝。"""
    X = D.to_numpy(dtype=float)
    th = X.mean(axis=0) * ANN
    bt = boot_means(X, block, n_boot, seed) * ANN
    se = bt.std(axis=0, ddof=1)
    t = th / se
    ts = (bt - th) / se
    cols = list(D.columns)
    remaining, rejected, steps = set(range(len(cols))), set(), []
    while remaining:
        r = sorted(remaining)
        crit = float(np.quantile(ts[:, r].max(axis=1), 1 - alpha))
        new = {j for j in r if t[j] > crit}
        steps.append({"remaining": [cols[j] for j in r], "critical_t": crit, "rejected": [cols[j] for j in sorted(new)]})
        if not new:
            break
        rejected |= new
        remaining -= new
    return {"t": {cols[j]: float(t[j]) for j in range(len(cols))}, "rejected": [cols[j] for j in sorted(rejected)],
            "steps": steps, "block": block, "n_boot": n_boot, "seed": seed}


def politis_white_block(x) -> float:
    """修正版 Politis–White 自动块长（Patton, Politis & White 2009，循环块自助的 b_CB）：平顶滞后窗，
    m̂ = 第一个使后续 K_N 个自相关都不显著的滞后（阈值 2√(log10 n / n)），M = 2m̂；b = (2 G² / D_CB)^(1/3) n^(1/3)，
    D_CB = (4/3) ĝ(0)²；上限 min(3√n, n / 3)。
    注意（Judge P3.2 S2）：m̂ 由"自相关是否越过阈值"决定，是不连续的——自相关刚好在阈值附近时，m̂ 从 1 跳到较大的值，
    估计块长会差一个数量级（G3 的 C4 是 3，C1–C3 是 38–49）。所以它只作敏感性之一，不作主方法。"""
    x = np.asarray(x, dtype=float) - np.mean(x)
    n = len(x)
    kn = max(5, int(math.ceil(math.sqrt(math.log10(n)))))
    mmax = int(math.ceil(math.sqrt(n))) + kn
    bmax = math.ceil(min(3 * math.sqrt(n), n / 3))
    c = 2.0 * math.sqrt(math.log10(n) / n)
    acov = np.array([x[: n - k] @ x[k:] / n for k in range(mmax + 1)])
    rho = acov / acov[0]
    mhat = mmax
    for m in range(1, mmax - kn + 1):
        if np.all(np.abs(rho[m + 1: m + kn + 1]) < c):
            mhat = m
            break
    M = min(2 * mhat, mmax)
    ks = np.arange(-M, M + 1)
    lam = np.where(np.abs(ks / M) <= 0.5, 1.0, np.where(np.abs(ks / M) <= 1.0, 2 * (1 - np.abs(ks / M)), 0.0)) \
        if M > 0 else np.array([1.0])
    R = acov[np.abs(ks)]
    G = float(np.sum(lam * np.abs(ks) * R))
    g0 = float(np.sum(lam * R))
    D = 4.0 / 3.0 * g0 ** 2
    b = (2 * G ** 2 / D) ** (1 / 3) * n ** (1 / 3) if D > 0 and G != 0 else 1.0
    return float(min(max(b, 1.0), bmax))


def mde(se_theta: float, alpha: float = 0.05, power: float = 0.8) -> float:
    """解析最小可检测效应（单侧）：(z_{1−α} + z_power) × se(θ̂)。"""
    from statistics import NormalDist
    z = NormalDist()
    return float((z.inv_cdf(1 - alpha) + z.inv_cdf(power)) * se_theta)


def simulated_power(d, effects_ann=(0.01, 0.02), alphas=(0.05, 0.0125), reps: int = 400, n_boot: int = 999,
                    block: int = BLOCK_MAIN, seed: int = SEED) -> dict:
    """功效模拟：把 d_t 去均值，按块重采样出零效应的新序列，再加上每日 effect / 252，跑同一个单侧检验，数拒绝的比例。"""
    d0 = np.asarray(d, dtype=float) - np.mean(d)
    rng = np.random.default_rng(seed + 1)
    out = {}
    for eff in (0.0, *effects_ann):
        rej = dict.fromkeys(alphas, 0)
        for r in range(reps):
            idx = block_indices(len(d0), block, 1, rng)[0]
            x = d0[idx] + eff / ANN
            p = one_sided(x, block, n_boot, seed + 2 + r)["p_one_sided"]
            for a in alphas:
                rej[a] += p <= a
        out[f"{eff:.2f}"] = {str(a): rej[a] / reps for a in alphas}
    return {"reps": reps, "n_boot": n_boot, "block": block, "rejection_rate": out}


# ------------------------------------------------------------------ U3：目标日聚类的 HAC 标准误（只作稳健性）
def nw_lag(n: int) -> int:
    """Newey–West 常用的自动滞后：⌊4 (n / 100)^(2/9)⌋（n = 1,123 时为 6）。"""
    return int(math.floor(4 * (n / 100) ** (2 / 9)))


def _bartlett_lrv(h: np.ndarray, lags: int) -> float:
    """Σ_t h_t 的长期方差 / n：γ0 + 2 Σ_{l=1..L} (1 − l / (L + 1)) γ_l，γ_l = Σ h_t h_{t−l} / n（h 已去均值）。"""
    n = len(h)
    s = float(h @ h) / n
    for lag in range(1, min(int(lags), n - 1) + 1):
        s += 2 * (1 - lag / (lags + 1)) * float(h[lag:] @ h[:-lag]) / n
    return max(s, 0.0)


def hac_se(d, lags: int) -> float:
    """时间序列均值的 Newey–West（Bartlett 核）标准误，日频、未年化；lags = 0 即普通的 √(Σu² / n²)。没有小样本修正。"""
    x = np.asarray(d, dtype=float)
    u = x - x.mean()
    return math.sqrt(_bartlett_lrv(u, lags) / len(x))


def driscoll_kraay(D, lags: int) -> float:
    """面板 D（行 = 目标日，列 = 相位；可以有 NaN）合并均值的 Driscoll–Kraay 标准误：同一目标日的各相位观测作为一个聚类
    （允许相位之间任意相关），聚类和 h_t = Σ_i (x_it − μ̂) 之间再用 Bartlett 核允许 lags 天的序列相关。
    Var(μ̂) = n × LRV(h) / N²（N = 观测总数，n = 日数）。平衡面板下 μ̂ = mean(d_t)，结果与对 d_t 做 hac_se 相同。"""
    X = np.asarray(D, dtype=float)
    if X.ndim == 1:
        X = X[:, None]
    ok = ~np.isnan(X)
    N = int(ok.sum())
    mu = float(np.nansum(X) / N)
    h = np.where(ok, X - mu, 0.0).sum(axis=1)
    h = h[ok.any(axis=1)]
    n = len(h)
    return math.sqrt(n * _bartlett_lrv(h, lags) / N ** 2)


def hac_test(D, lags: int) -> dict:
    """θ = 252 × 合并均值；se 用 Driscoll–Kraay（D 一维时即 Newey–West）；单侧 p = 1 − Φ(θ / se)（正态近似）；双侧 95% 区间。"""
    from statistics import NormalDist
    X = np.asarray(D, dtype=float)
    th = float(np.nanmean(X) * ANN)
    se = driscoll_kraay(X, lags) * ANN
    t = th / se if se > 0 else float("nan")
    z = NormalDist()
    return {"theta": th, "se_ann": float(se), "t": float(t), "lags": int(lags),
            "p_one_sided_normal": float(1 - z.cdf(t)) if se > 0 else None,
            "ci95": [float(th - 1.959963984540054 * se), float(th + 1.959963984540054 * se)]}
