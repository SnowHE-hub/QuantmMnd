"""quantmind.v2.pillars.fundamental — 基本面维：估值分位（自身三年 / 行业内）、盈利能力与趋势、现金流质量、杠杆、增速、业绩预告 / 快报.

为什么这样取：
1. 估值看分位而不看绝对值：不同行业的 PE / PB 水平差异很大，自身三年分位回答"现在比自己过去贵还是便宜"，
   行业内分位回答"在同行里贵还是便宜"（申万一级、按时点成员，研究池内同行少于 industry_min_peers 只不算）；
2. 财报来自带版本的 data/lake_pit（不用 lake/<表>：数据湖把更正后的数值挂在原始公告日下，是前视，Judge P1.1-P1.2 §3.4）：
   三大报表按 f_ann_date 定可用日、同一期取 as_of 时可得的最新一版；财务指标按 T-039 PIT 规则 v1a（与 arena 共用
   quantmind.v2.pit_fundamentals）定可用日、同一期取原始公告最早的一版。报告期超过 fresh_months 个月的视为过期，特征为空；
3. TTM = 最新累计值 + 上年年报 − 上年同期累计值（三者都要在 as_of 可得）；ROE_TTM = 归母净利润 TTM / 期初期末归母权益均值；
4. 业绩预告 / 快报：只取"尚未出正式财报的报告期"（end_date 晚于最新已披露利润表）的最新一条，快报优先于预告（同一期取最晚公告），
   没有一致预期数据，所以这里是"预告的增速水平"，不是"超预期幅度"（文档里如实写明）。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from quantmind.v2.pillars.common import pct_vs_ref_grouped, sw_l1_on
from quantmind.v2.pillars.spec import PIT_BAR, PIT_EVT, PIT_FIN, Spec

DB = "lake/daily_basic"
SPECS = [
    Spec("f_pe_ttm", "fundamental", "市盈率 TTM（亏损时 Tushare 为空）", "倍", PIT_BAR, DB),
    Spec("f_pb", "fundamental", "市净率", "倍", PIT_BAR, DB),
    Spec("f_ps_ttm", "fundamental", "市销率 TTM", "倍", PIT_BAR, DB),
    Spec("f_dv_ttm", "fundamental", "股息率 TTM（不分红为空）", "%", PIT_BAR, DB),
    Spec("f_pe_pct3y", "fundamental", "PE_TTM 在自身近 750 个交易日里的分位（至少 250 个有效日）", "0–1", PIT_BAR, DB, -1),
    Spec("f_pb_pct3y", "fundamental", "PB 在自身近 750 个交易日里的分位", "0–1", PIT_BAR, DB, -1),
    Spec("f_ps_pct3y", "fundamental", "PS_TTM 在自身近 750 个交易日里的分位", "0–1", PIT_BAR, DB, -1),
    Spec("f_dv_pct3y", "fundamental", "股息率在自身近 750 个交易日里的分位", "0–1", PIT_BAR, DB, +1),
    Spec("f_pe_ind_pct", "fundamental", "PE_TTM 在研究池同行业（申万一级，按时点）里的分位", "0–1", PIT_BAR,
         DB + " + lake/events/index_member_all", -1),
    Spec("f_pb_ind_pct", "fundamental", "PB 在研究池同行业里的分位", "0–1", PIT_BAR, DB + " + index_member_all", -1),
    Spec("f_ps_ind_pct", "fundamental", "PS_TTM 在研究池同行业里的分位", "0–1", PIT_BAR, DB + " + index_member_all", -1),
    Spec("f_report_end", "fundamental", "最新已披露财务指标的报告期", "YYYYMMDD", PIT_FIN, "lake_pit/fina_indicator（T-039 v1a 对账可用日）"),
    Spec("f_roe_ttm", "fundamental", "归母净利润 TTM / 归母权益（本期末与上年同期末均值）", "%", PIT_FIN,
         "lake_pit/income + lake_pit/balancesheet", +1),
    Spec("f_roe_chg_yoy", "fundamental", "ROE（累计，fina_indicator.roe）本期 − 上年同期", "百分点", PIT_FIN, "lake_pit/fina_indicator（T-039 v1a 对账可用日）", +1),
    Spec("f_gross_margin", "fundamental", "毛利率（累计）", "%", PIT_FIN, "lake_pit/fina_indicator（T-039 v1a 对账可用日）", +1, "industry"),
    Spec("f_gm_chg_yoy", "fundamental", "毛利率本期 − 上年同期", "百分点", PIT_FIN, "lake_pit/fina_indicator（T-039 v1a 对账可用日）", +1),
    Spec("f_ocf_to_np_ttm", "fundamental", "经营现金流净额 TTM / 归母净利润 TTM（净利润 <= 0 时为空）", "倍", PIT_FIN,
         "lake_pit/cashflow + lake_pit/income", +1),
    Spec("f_debt_to_assets", "fundamental", "资产负债率", "%", PIT_FIN, "lake_pit/fina_indicator（T-039 v1a 对账可用日）", -1, "industry"),
    Spec("f_rev_yoy", "fundamental", "营业收入同比（累计，or_yoy）", "%", PIT_FIN, "lake_pit/fina_indicator（T-039 v1a 对账可用日）", +1),
    Spec("f_np_yoy", "fundamental", "归母净利润同比（累计，netprofit_yoy）", "%", PIT_FIN, "lake_pit/fina_indicator（T-039 v1a 对账可用日）", +1),
    Spec("f_preann_np_yoy", "fundamental", "未出正式财报的报告期：快报净利润同比，或业绩预告变动幅度中值", "%", PIT_EVT,
         "lake/events/express + lake/events/forecast", +1),
    Spec("f_preann_source", "fundamental", "f_preann_np_yoy 的来源（express / forecast）与报告期", "文本", PIT_EVT, "同上"),
]


def own_pct(a: np.ndarray, i: int, w: int, min_n: int, cols: list[int]) -> np.ndarray:
    win = a[max(0, i - w + 1): i + 1][:, cols]
    last = win[-1]
    v = np.isfinite(win)
    n = v.sum(0)
    le = (np.where(v, win, np.inf) <= last).sum(0)
    return np.where((n >= min_n) & np.isfinite(last), le / np.maximum(n, 1), np.nan)


def versions_at(df: pd.DataFrame, d: pd.Timestamp) -> pd.DataFrame:
    """df 已按版本规则排好序（panel._load_events）：avail <= as_of 的行里，每个报告期取最后一行 =
    三大报表取 as_of 时可得的最新一版，财务指标取原始公告最早的一版（T-039 v1a，与 arena 相同）。"""
    return df[df["avail"] <= d].drop_duplicates(["ts_code", "end"], keep="last")


def _lookup(v: pd.DataFrame, keys: pd.MultiIndex, col: str) -> np.ndarray:
    s = v.set_index(["ts_code", "end"])[col]
    return s.reindex(keys).to_numpy(dtype=float)


def ttm(v: pd.DataFrame, latest: pd.DataFrame, col: str) -> pd.Series:
    """latest：每只股票最新一期（index ts_code，列 end）。返回 TTM 值（缺任何一项为空）。"""
    e = latest["end"]
    cur = _lookup(v, pd.MultiIndex.from_arrays([latest.index, e]), col)
    prev_same = _lookup(v, pd.MultiIndex.from_arrays([latest.index, e - pd.DateOffset(years=1)]), col)
    prev_ann = _lookup(v, pd.MultiIndex.from_arrays([latest.index, pd.to_datetime((e.dt.year - 1).astype(str) + "-12-31")]), col)
    dec = (e.dt.month == 12).to_numpy()
    return pd.Series(np.where(dec, cur, cur + prev_ann - prev_same), index=latest.index)


def _latest(v: pd.DataFrame, d: pd.Timestamp, fresh_months: int) -> pd.DataFrame:
    last = v.drop_duplicates("ts_code", keep="last").set_index("ts_code")
    return last[last["end"] >= d - pd.DateOffset(months=fresh_months)]


def preannouncement(ctx, d: pd.Timestamp, rows: list[str], inc_end: pd.Series) -> pd.DataFrame:
    """未出正式利润表的报告期里最新的一条快报 / 预告。返回 pchg（%）、来源、报告期、公告日、证据编号。"""
    lim = d - pd.Timedelta(days=int(ctx.cfg["fundamental"]["preann_days"]))
    parts = []
    fc = ctx.ev["forecast"]
    fc = fc[(fc["avail"] <= d) & (fc["avail"] > lim) & fc["ts_code"].isin(rows)].copy()
    if len(fc):
        fc["pchg"] = fc[["p_change_min", "p_change_max"]].astype(float).mean(axis=1)
        fc["src"], fc["rank"] = "forecast", 0
        parts.append(fc[["ts_code", "ann_date", "end_date", "avail", "pchg", "src", "rank"]])
    ex = ctx.ev["express"]
    ex = ex[(ex["avail"] <= d) & (ex["avail"] > lim) & ex["ts_code"].isin(rows)].copy()
    if len(ex):
        y = ex["yoy_net_profit"].astype(float)
        ex["pchg"] = np.where(y.abs() > 0, (ex["n_income"].astype(float) - y) / y.abs() * 100, np.nan)
        ex["src"], ex["rank"] = "express", 1
        parts.append(ex[["ts_code", "ann_date", "end_date", "avail", "pchg", "src", "rank"]])
    if not parts:
        return pd.DataFrame(index=pd.Index([], name="ts_code"), columns=["pchg", "src", "end_date", "ann_date"])
    x = pd.concat(parts, ignore_index=True)
    x["end"] = pd.to_datetime(x["end_date"].astype(str), format="%Y%m%d", errors="coerce")
    x = x[x["end"] > x["ts_code"].map(inc_end).fillna(pd.Timestamp("1900-01-01"))]
    x = x.sort_values(["ts_code", "end", "rank", "avail"]).drop_duplicates("ts_code", keep="last")
    return x.set_index("ts_code")


def compute(ctx, d: pd.Timestamp) -> tuple[pd.DataFrame, dict]:
    cfg = ctx.cfg["fundamental"]
    rows = ctx.rows_for(d)
    cols = [ctx.col[t] for t in rows]
    i = ctx.pos[d]
    out = pd.DataFrame(index=pd.Index(rows, name="ticker"))
    db = ctx.db
    for k, c in (("pe", "pe_ttm"), ("pb", "pb"), ("ps", "ps_ttm"), ("dv", "dv_ttm")):
        cur = db[c][i, cols]
        out[f"f_{c}"] = cur
        out[f"f_{k}_pct3y"] = own_pct(db[c], i, int(cfg["val_window_td"]), int(cfg["val_min_obs"]), cols)
    ind = sw_l1_on(ctx.sw, d).reindex(rows)
    in_pool = pd.Series(pd.Index(rows).isin(ctx.pools[d]), index=rows)
    for k in ("pe_ttm", "pb", "ps_ttm"):
        v = out[f"f_{k}"].where(out[f"f_{k}"] > 0)
        out[f"f_{k.split('_')[0]}_ind_pct"] = pct_vs_ref_grouped(v, ind, in_pool, int(cfg["industry_min_peers"]))
    # 财报
    fm = int(cfg["fresh_months"])
    fi = versions_at(ctx.fin["fina_indicator"], d)
    fl = _latest(fi, d, fm)
    pkeys = pd.MultiIndex.from_arrays([fl.index, fl["end"] - pd.DateOffset(years=1)])
    roe_p, gm_p = _lookup(fi, pkeys, "roe"), _lookup(fi, pkeys, "grossprofit_margin")
    F = pd.DataFrame({"f_report_end": fl["end"].dt.strftime("%Y%m%d"),
                      "f_roe_chg_yoy": fl["roe"].astype(float) - roe_p,
                      "f_gross_margin": fl["grossprofit_margin"].astype(float),
                      "f_gm_chg_yoy": fl["grossprofit_margin"].astype(float) - gm_p,
                      "f_debt_to_assets": fl["debt_to_assets"].astype(float),
                      "f_rev_yoy": fl["or_yoy"].astype(float), "f_np_yoy": fl["netprofit_yoy"].astype(float)},
                     index=fl.index)
    inc =versions_at(ctx.fin["income"], d)
    il = _latest(inc, d, fm)
    np_ttm = ttm(inc, il, "n_income_attr_p")
    bs = versions_at(ctx.fin["balancesheet"], d)
    eq_now = _lookup(bs, pd.MultiIndex.from_arrays([il.index, il["end"]]), "total_hldr_eqy_exc_min_int")
    eq_prev = _lookup(bs, pd.MultiIndex.from_arrays([il.index, il["end"] - pd.DateOffset(years=1)]), "total_hldr_eqy_exc_min_int")
    eq = np.where(np.isfinite(eq_prev), (eq_now + eq_prev) / 2, eq_now)
    roe = np.where(eq > 0, np_ttm.to_numpy() / eq * 100, np.nan)
    cf = versions_at(ctx.fin["cashflow"], d)
    ocf_ttm = ttm(cf, il, "n_cashflow_act")
    inc_feats = pd.DataFrame({"f_roe_ttm": roe,
                      "f_ocf_to_np_ttm": np.where(np_ttm.to_numpy() > 0, ocf_ttm.to_numpy() / np_ttm.to_numpy(), np.nan)},
                     index=il.index)
    out = out.join(F).join(inc_feats)
    pre = preannouncement(ctx, d, rows, il["end"])
    out["f_preann_np_yoy"] = pre["pchg"].reindex(rows).astype(float).to_numpy() if len(pre) else np.nan
    out["f_preann_source"] = (pre["src"] + ":" + pre["end_date"].astype(str) + ":" + pre["ann_date"].astype(str)).reindex(rows) \
        if len(pre) else None
    return out, {"inc_end": il["end"]}
