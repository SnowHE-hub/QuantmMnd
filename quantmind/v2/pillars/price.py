"""quantmind.v2.pillars.price — 量价波动维：趋势结构、动量、ATR、HAR 波动、支撑阻力、52 周位置、跳空尾部、回撤、beta.

价格口径：
1. 比例类（动量、均线距离、ATR%、回撤、波动）用复权价（close × adj_factor），除权不制造假跳变；
2. 价位类（ATR 元、支撑 / 阻力、枢轴点）换算成 as_of 当日的不复权价位（复权价 ÷ 当日 adj_factor），
   可以直接和当日收盘价、挂单价比较（Beta 的止损价、Delta 的挂单区间用）；
3. 停牌：收盘价最多沿用 suspension_ffill_td 个交易日；p_traded_today 标出 as_of 当天是否有成交。
HAR：直接调用 quantmind.line_a.obs_arms.har_sigma（T-055 冻结系数 configs/line_a_v2/x3_har.json），
输出的是"未来 20 个交易日的年化波动"预测（不是下一日），特征只用 as_of 及以前的价格。
"""
from __future__ import annotations

import warnings

import numpy as np
import pandas as pd

from quantmind.v2.pillars.spec import PIT_BAR, Spec

SRC_PX = "raw/alpha_prices_panel_v6（OHLC 不复权 + adj_factor）"
SPECS = [
    Spec("p_close", "price", "as_of 收盘价（停牌沿用最后收盘）", "元", PIT_BAR, SRC_PX),
    Spec("p_traded_today", "price", "as_of 当天有成交为 1，否则 0", "0/1", PIT_BAR, SRC_PX),
    Spec("p_ma_struct", "price", "多头排列计数：(收盘>MA20)+(MA20>MA60)+(MA60>MA120)，复权价", "0–3", PIT_BAR, SRC_PX, +1),
    Spec("p_dist_ma20", "price", "收盘 / MA20 − 1（复权）", "比例", PIT_BAR, SRC_PX),
    Spec("p_dist_ma60", "price", "收盘 / MA60 − 1（复权）", "比例", PIT_BAR, SRC_PX),
    Spec("p_dist_ma120", "price", "收盘 / MA120 − 1（复权）", "比例", PIT_BAR, SRC_PX),
    Spec("p_mom_20d", "price", "20 个交易日复权收益", "比例", PIT_BAR, SRC_PX, +1),
    Spec("p_mom_60d", "price", "60 个交易日复权收益", "比例", PIT_BAR, SRC_PX, +1),
    Spec("p_mom_250d", "price", "250 个交易日复权收益", "比例", PIT_BAR, SRC_PX, +1),
    Spec("p_atr14_pct", "price", "ATR(14) / 收盘：真实波幅 TR=max(H,前收)−min(L,前收)（复权）的 14 日简单平均", "比例", PIT_BAR, SRC_PX, -1),
    Spec("p_atr14", "price", "ATR(14) 换算成 as_of 不复权价位 = p_atr14_pct × p_close", "元", PIT_BAR, SRC_PX),
    Spec("p_vol_60d", "price", "60 日复权对数收益标准差 × √252", "年化比例", PIT_BAR, SRC_PX),
    Spec("p_har_vol20_ann", "price", "HAR 预测的未来 20 日年化波动（obs_arms.har_sigma，冻结系数）", "年化比例", PIT_BAR,
         SRC_PX + " + configs/line_a_v2/x3_har.json", -1),
    Spec("p_support_20d", "price", "近 20 日最低价（复权后换算成当日价位）", "元", PIT_BAR, SRC_PX),
    Spec("p_resist_20d", "price", "近 20 日最高价（换算成当日价位）", "元", PIT_BAR, SRC_PX),
    Spec("p_support_60d", "price", "近 60 日最低价（换算成当日价位）", "元", PIT_BAR, SRC_PX),
    Spec("p_resist_60d", "price", "近 60 日最高价（换算成当日价位）", "元", PIT_BAR, SRC_PX),
    Spec("p_dist_support_20d", "price", "收盘 / 近 20 日最低 − 1", "比例", PIT_BAR, SRC_PX),
    Spec("p_dist_resist_60d", "price", "收盘 / 近 60 日最高 − 1（≤ 0）", "比例", PIT_BAR, SRC_PX),
    Spec("p_pivot", "price", "经典枢轴点 P=(H+L+C)/3（as_of 当日，不复权；as_of 未成交为空）", "元", PIT_BAR, SRC_PX),
    Spec("p_pivot_r1", "price", "R1 = 2P − L", "元", PIT_BAR, SRC_PX),
    Spec("p_pivot_s1", "price", "S1 = 2P − H", "元", PIT_BAR, SRC_PX),
    Spec("p_pos_52w", "price", "52 周位置 (收盘 − 250 日最低) / (250 日最高 − 250 日最低)，复权", "0–1", PIT_BAR, SRC_PX, +1),
    Spec("p_gap_p95_250", "price", "250 日隔夜跳空 |开盘/前收 − 1| 的 95% 分位（与 F5c 风险卡同口径）", "比例", PIT_BAR, SRC_PX, -1),
    Spec("p_mdd_60d", "price", "近 60 个交易日复权收盘的最大回撤（≤ 0；越接近 0 越好）", "比例", PIT_BAR, SRC_PX, +1),
    Spec("p_beta_252", "price", "252 日日收益对沪深 300 的 beta（至少 120 个有效日）", "无", PIT_BAR,
         SRC_PX + " + lake/index_daily"),
]


def _nanmean_min(w: np.ndarray, min_n: int) -> np.ndarray:
    n = np.isfinite(w).sum(0)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        m = np.nanmean(w, axis=0)
    return np.where(n >= min_n, m, np.nan)


def har_by_target(ctx) -> dict:
    """每个决策日单独调用 har_sigma；返回 {D: Series(ticker → σ̂)}。
    为什么逐日调用：har_sigma 内部从 min(dates) − 150 天起做滚动标准差，pandas 的滚动算法有累积误差，
    一批算和单日算会差 1e-11 量级（v1 实测）；逐日调用让窗口起点只取决于 D 本身，每日增量与回填逐位相同。"""
    from quantmind.line_a.obs_arms import har_sigma
    out = {}
    if ctx.px_long.empty:
        return out
    for d in ctx.targets:
        with np.errstate(divide="ignore", invalid="ignore"):
            s = har_sigma(ctx.px_long[ctx.px_long["trade_date"] <= d], [d])
        # 窗口内价格不变（长期停牌）时 log(0) → 预测为 0 或无穷，这不是"零波动"，记为空
        s = s.where(np.isfinite(s) & (s > 0))
        out[d] = s.droplevel(0)
    return out


def compute(ctx, d: pd.Timestamp, har: dict) -> pd.DataFrame:
    cfg = ctx.cfg["price"]
    rows = ctx.rows_for(d)
    cols = [ctx.col[t] for t in rows]
    i = ctx.pos[d]

    def wnd(a, w):
        return ctx.win(a, i, w)[:, cols]

    c = ctx.c_adj_ff[i, cols]
    out = pd.DataFrame(index=pd.Index(rows, name="ticker"))
    out["p_close"] = ctx.close_ff[i, cols]
    out["p_traded_today"] = ctx.traded[i, cols].astype(float)
    ma = {k: _nanmean_min(wnd(ctx.c_adj_ff, k), int(np.ceil(k * cfg["ma_min_share"]))) for k in (20, 60, 120)}
    for k in (20, 60, 120):
        out[f"p_dist_ma{k}"] = c / ma[k] - 1
    ok = np.isfinite(c) & np.isfinite(ma[20]) & np.isfinite(ma[60]) & np.isfinite(ma[120])
    out["p_ma_struct"] = np.where(ok, (c > ma[20]).astype(float) + (ma[20] > ma[60]) + (ma[60] > ma[120]), np.nan)
    for k in (20, 60, 250):
        prev = ctx.c_adj_ff[i - k, cols] if i - k >= 0 else np.full(len(cols), np.nan)
        out[f"p_mom_{k}d"] = c / prev - 1
    # ATR：复权价的 TR，14 日简单平均
    h, lo_, cprev = wnd(ctx.h_adj, 15)[1:], wnd(ctx.l_adj, 15)[1:], wnd(ctx.c_adj_ff, 15)[:-1]
    tr = np.fmax(h, cprev) - np.fmin(lo_, cprev)
    tr = np.where(np.isfinite(h) & np.isfinite(lo_) & np.isfinite(cprev), tr, np.nan)
    atr = _nanmean_min(tr, int(cfg["atr_min_obs"]))
    out["p_atr14_pct"] = atr / c
    out["p_atr14"] = out["p_atr14_pct"] * out["p_close"]
    lr = np.diff(np.log(wnd(ctx.c_adj, 61)), axis=0)
    n = np.isfinite(lr).sum(0)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        sd = np.nanstd(lr, axis=0, ddof=1)
    out["p_vol_60d"] = np.where(n >= int(cfg["vol_min_obs"]), sd * np.sqrt(252), np.nan)
    out["p_har_vol20_ann"] = har.get(d, pd.Series(dtype=float)).reindex(rows).to_numpy(dtype=float)
    adj_now = ctx.adj[i, cols]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        for k in (20, 60):
            lo_k, hi_k = np.nanmin(wnd(ctx.l_adj, k), axis=0), np.nanmax(wnd(ctx.h_adj, k), axis=0)
            out[f"p_support_{k}d"] = lo_k / adj_now
            out[f"p_resist_{k}d"] = hi_k / adj_now
        out["p_dist_support_20d"] = c / np.nanmin(wnd(ctx.l_adj, 20), axis=0) - 1
        out["p_dist_resist_60d"] = c / np.nanmax(wnd(ctx.h_adj, 60), axis=0) - 1
        traded = ctx.traded[i, cols]
        H, L, C = ctx.high[i, cols], ctx.low[i, cols], ctx.close[i, cols]
        P = np.where(traded, (H + L + C) / 3, np.nan)
        out["p_pivot"], out["p_pivot_r1"], out["p_pivot_s1"] = P, 2 * P - L, 2 * P - H
        hw, lw = wnd(ctx.h_adj, 250), wnd(ctx.l_adj, 250)
        nn = np.isfinite(hw).sum(0)
        hi250, lo250 = np.nanmax(hw, axis=0), np.nanmin(lw, axis=0)
        rng = hi250 - lo250
        out["p_pos_52w"] = np.where((nn >= int(cfg["long_min_obs"])) & (rng > 0), (c - lo250) / rng, np.nan)
        gap = np.abs(wnd(ctx.open, 250) / wnd(ctx.pre_close, 250) - 1)
        ng = np.isfinite(gap).sum(0)
        out["p_gap_p95_250"] = np.where(ng >= int(cfg["long_min_obs"]), np.nanquantile(gap, 0.95, axis=0), np.nan)
        cw = wnd(ctx.c_adj_ff, 60)
        runmax = np.fmax.accumulate(np.where(np.isfinite(cw), cw, -np.inf), axis=0)
        dd = np.where(np.isfinite(cw) & (runmax > 0), cw / runmax - 1, np.nan)
        out["p_mdd_60d"] = np.where(np.isfinite(cw).sum(0) >= int(cfg["vol_min_obs"]), np.nanmin(dd, axis=0), np.nan)
    # beta：个股复权日收益 vs 沪深 300 日收益（同日都有值才计入）
    r = np.diff(wnd(ctx.c_adj, 253), axis=0) / wnd(ctx.c_adj, 253)[:-1]
    mi = ctx.win(ctx.idx_close, i, 253)
    m = (np.diff(mi) / mi[:-1])[:, None]
    v = np.isfinite(r) & np.isfinite(m)
    nb = v.sum(0)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        rr, mm = np.where(v, r, 0.0), np.where(v, m, 0.0)
        mr, mmu = rr.sum(0) / nb, mm.sum(0) / nb
        cov = (np.where(v, (r - mr) * (m - mmu), 0.0)).sum(0) / (nb - 1)
        var = (np.where(v, (m - mmu) ** 2, 0.0)).sum(0) / (nb - 1)
        out["p_beta_252"] = np.where((nb >= int(cfg["beta_min_obs"])) & (var > 0), cov / var, np.nan)
    return out
