"""quantmind.v2.pillars.flow — 资金情绪维：两融、主力资金、龙虎榜 / 机构席位、换手与量比、股东户数、涨跌停、行业热度.

口径与已知缺陷（详见 docs/v2/data_availability.md）：
1. 两融：as_of 只能用前一交易日的两融（规则 3）；数据湖的两融明细在 2019-12 → 2026-05 只覆盖约 1100 只（偏老的大盘股），
   2025 年只有约 300 只——这是下载缺口，不是标的范围真的缩小；缺的股票这些特征为空，评分时按可用子项重新归一；
2. 主力资金 = 大单 + 特大单 买入 − 卖出（moneyflow，万元），除以同期成交额（日线 amount，千元），无量纲；
3. 龙虎榜：未上榜视为当日净买入 0（龙虎榜只披露上榜股票，这是定义，不是兜底）；
4. 行业热度：研究池内同一申万一级行业（按时点成员）的等权复权收益 / 成交额放大倍数，在各行业之间的百分位，同行业股票同值；
5. 北向资金：2024-08-19 起披露口径改变，序列断裂，只审计、不进特征（与 m_market 一致）。
"""
from __future__ import annotations

import warnings

import numpy as np
import pandas as pd

from quantmind.v2.pillars.common import pct_vs_ref, sw_l1_on
from quantmind.v2.pillars.spec import PIT_BAR, PIT_EVT, PIT_MARGIN, Spec

SPECS = [
    Spec("s_margin_chg_5d", "flow", "融资余额 rzye 5 个交易日变化率（两融日 = as_of 前一交易日）", "比例", PIT_MARGIN, "lake/margin", +1),
    Spec("s_margin_chg_20d", "flow", "融资余额 rzye 20 个交易日变化率", "比例", PIT_MARGIN, "lake/margin", +1),
    Spec("s_margin_buy_ratio_5d", "flow", "5 日融资买入额 rzmre 合计 / 同 5 日成交额合计", "比例", PIT_MARGIN,
         "lake/margin + raw 价格面板 amount", +1),
    Spec("s_mf_main_5d", "flow", "5 日主力净流入（大单+特大单 买−卖）/ 5 日成交额", "比例", PIT_BAR, "lake/events/moneyflow", +1),
    Spec("s_mf_main_20d", "flow", "20 日主力净流入 / 20 日成交额", "比例", PIT_BAR, "lake/events/moneyflow", +1),
    Spec("s_toplist_net_20d", "flow", "20 日龙虎榜净买入额合计 / 20 日成交额（未上榜日记 0）", "比例", PIT_BAR, "lake/events/top_list", +1),
    Spec("s_inst_net_20d", "flow", "20 日龙虎榜'机构专用'席位净买入合计 / 20 日成交额（未上榜日记 0）", "比例", PIT_BAR,
         "lake/events/top_inst", +1),
    Spec("s_toplist_days_20d", "flow", "20 日内上龙虎榜的天数", "天", PIT_BAR, "lake/events/top_list"),
    Spec("s_turnover_f_pct1y", "flow", "自由流通换手率 5 日均值在自身近 250 日（同口径）里的分位", "0–1", PIT_BAR, "lake/daily_basic", +1),
    Spec("s_volume_ratio", "flow", "量比（daily_basic.volume_ratio，as_of 当日）", "倍", PIT_BAR, "lake/daily_basic"),
    Spec("s_volume_ratio_pct1y", "flow", "量比在自身近 250 日里的分位（单日噪声大，只展示）", "0–1", PIT_BAR, "lake/daily_basic"),
    Spec("s_holder_num_chg", "flow", "最新一期股东户数 / 上一期 − 1（户数减少 = 筹码集中）", "比例", PIT_EVT,
         "lake/events/stk_holdernumber", -1),
    Spec("s_limit_up_20d", "flow", "20 日内收盘封涨停天数（收盘 >= stk_limit.up_limit）", "天", PIT_BAR, "lake/events/stk_limit", +1),
    Spec("s_limit_down_20d", "flow", "20 日内收盘封跌停天数", "天", PIT_BAR, "lake/events/stk_limit", -1),
    Spec("s_ind_ret_5d_rank", "flow", "所属申万一级行业（研究池内等权）5 日收益在各行业中的百分位", "0–1", PIT_BAR,
         "价格面板 + lake/events/index_member_all", +1),
    Spec("s_ind_ret_20d_rank", "flow", "所属行业 20 日收益在各行业中的百分位", "0–1", PIT_BAR, "价格面板 + index_member_all", +1),
    Spec("s_ind_amt_ratio_rank", "flow", "所属行业成交额放大倍数（5 日均额 / 60 日均额）在各行业中的百分位", "0–1", PIT_BAR,
         "价格面板 + index_member_all", +1),
]


def _sum_min(w: np.ndarray, min_n: int) -> np.ndarray:
    n = np.isfinite(w).sum(0)
    return np.where(n >= min_n, np.nansum(w, axis=0), np.nan)


def _own_pct(w: np.ndarray, min_n: int) -> np.ndarray:
    """窗口最后一行在本列窗口内的分位（<= 的比例），有效值少于 min_n 为空。"""
    last = w[-1]
    v = np.isfinite(w)
    n = v.sum(0)
    le = (np.where(v, w, np.inf) <= last).sum(0)
    return np.where((n >= min_n) & np.isfinite(last), le / np.maximum(n, 1), np.nan)


def _rolling_mean_rows(a: np.ndarray, i: int, w: int, k: int, min_k: int) -> np.ndarray:
    """第 i 行往前 w 行的窗口里，每一行的"近 k 行均值"（返回 w × n）。"""
    lo = max(0, i - w - k + 2)
    seg = pd.DataFrame(a[lo: i + 1]).rolling(k, min_periods=min_k).mean().to_numpy()
    return seg[-w:]


def holder_num_change(ev: pd.DataFrame, d: pd.Timestamp, rows: list[str], max_gap_days: int) -> pd.Series:
    x = ev[(ev["avail"] <= d) & ev["ts_code"].isin(rows)].copy()
    if x.empty:
        return pd.Series(np.nan, index=rows)
    x["end"] = pd.to_datetime(x["end_date"].astype(str), format="%Y%m%d", errors="coerce")
    x = x.dropna(subset=["end", "holder_num"]).sort_values(["ts_code", "end", "avail"])
    x = x.drop_duplicates(["ts_code", "end"], keep="last")
    g = x.groupby("ts_code")
    last, prev = g.nth(-1).set_index("ts_code"), g.nth(-2).set_index("ts_code")
    j = last[["end", "holder_num"]].join(prev[["end", "holder_num"]], rsuffix="_p", how="left")
    ok = (j["end"] - j["end_p"]).dt.days.le(max_gap_days) & (j["holder_num_p"] > 0) & (j["end"] >= d - pd.Timedelta(days=max_gap_days))
    return (j["holder_num"] / j["holder_num_p"] - 1).where(ok).reindex(rows)


def compute(ctx, d: pd.Timestamp) -> pd.DataFrame:
    cfg = ctx.cfg["flow"]
    rows = ctx.rows_for(d)
    cols = [ctx.col[t] for t in rows]
    i = ctx.pos[d]
    out = pd.DataFrame(index=pd.Index(rows, name="ticker"))

    def wnd(a, w, at=i):
        return ctx.win(a, at, w)[:, cols]

    amt_yuan = ctx.amount_yuan
    # 窗口长度（5 / 20 / 250 日）是特征定义的一部分（写在特征名里），不放配置；最少观测数在配置 flow 段
    share = float(cfg["sum_min_share"])
    short_min = int(cfg["short_window_min_obs"])
    # 两融：用 j = i − margin_lag 行（as_of 前一交易日）
    j = i - ctx.margin_lag
    if j >= 20:
        r0 = ctx.rzye[j, cols]
        for k in (5, 20):
            rk = ctx.rzye[j - k, cols]
            out[f"s_margin_chg_{k}d"] = np.where((r0 > 0) & (rk > 0), r0 / rk - 1, np.nan)
        buy = _sum_min(wnd(ctx.rzmre, 5, j), short_min)
        am = _sum_min(wnd(amt_yuan, 5, j), short_min)
        out["s_margin_buy_ratio_5d"] = np.where(am > 0, buy / am, np.nan)
    else:
        for c in ("s_margin_chg_5d", "s_margin_chg_20d", "s_margin_buy_ratio_5d"):
            out[c] = np.nan
    for k in (5, 20):
        mf = _sum_min(wnd(ctx.mf_main, k), int(np.ceil(k * share))) * 1e4
        am = _sum_min(wnd(amt_yuan, k), int(np.ceil(k * share)))
        out[f"s_mf_main_{k}d"] = np.where(am > 0, mf / am, np.nan)
    am20 = _sum_min(wnd(amt_yuan, 20), int(np.ceil(20 * share)))
    tl = wnd(ctx.toplist_net, 20)
    out["s_toplist_net_20d"] = np.where(am20 > 0, np.nansum(tl, axis=0) / am20, np.nan)
    out["s_inst_net_20d"] = np.where(am20 > 0, np.nansum(wnd(ctx.inst_net, 20), axis=0) / am20, np.nan)
    out["s_toplist_days_20d"] = np.isfinite(tl).sum(0).astype(float)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        tf5 = _rolling_mean_rows(ctx.db["turnover_rate_f"], i, 250, 5, short_min)[:, cols]
        out["s_turnover_f_pct1y"] = _own_pct(tf5, int(cfg["own_pct_min_obs"]))
        out["s_volume_ratio"] = ctx.db["volume_ratio"][i, cols]
        out["s_volume_ratio_pct1y"] = _own_pct(wnd(ctx.db["volume_ratio"], 250), int(cfg["own_pct_min_obs"]))
    out["s_holder_num_chg"] = holder_num_change(ctx.ev["stk_holdernumber"], d, rows, int(cfg["holder_num_max_gap_days"])).to_numpy()
    cw, up, dn = wnd(ctx.close, 20), wnd(ctx.up_limit, 20), wnd(ctx.down_limit, 20)
    okc = np.isfinite(cw)
    out["s_limit_up_20d"] = np.where(okc.sum(0) > 0, (okc & np.isfinite(up) & (cw >= up - 1e-6)).sum(0), np.nan)
    out["s_limit_down_20d"] = np.where(okc.sum(0) > 0, (okc & np.isfinite(dn) & (cw <= dn + 1e-6)).sum(0), np.nan)
    # 行业热度（研究池内、按时点申万一级）
    ind = sw_l1_on(ctx.sw, d).reindex(rows)
    pool = pd.Series(pd.Index(rows).isin(ctx.pools[d]), index=rows)
    c = ctx.c_adj_ff[i, cols]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        a5, a60 = np.nanmean(wnd(amt_yuan, 5), axis=0), np.nanmean(wnd(amt_yuan, 60), axis=0)
    df = pd.DataFrame({"ind": ind.to_numpy(), "pool": pool.to_numpy(),
                       "r5": c / ctx.c_adj_ff[i - 5, cols] - 1, "r20": c / ctx.c_adj_ff[i - 20, cols] - 1,
                       "a5": a5, "a60": a60}, index=rows)
    ref = df[df["pool"] & df["ind"].notna()]
    gr = ref.groupby("ind")
    n_ok = gr.size() >= int(cfg["industry_min_members"])
    agg = pd.DataFrame({"r5": gr["r5"].mean(), "r20": gr["r20"].mean(),
                        "amt": gr["a5"].sum() / gr["a60"].sum()})[n_ok]
    for col, name in (("r5", "s_ind_ret_5d_rank"), ("r20", "s_ind_ret_20d_rank"), ("amt", "s_ind_amt_ratio_rank")):
        rk = pct_vs_ref(agg[col], agg[col])
        out[name] = df["ind"].map(rk).astype(float).to_numpy()
    return out
