"""quantmind.v2.pillars.events — 消息事件维（催化 + 否决）：公告分类计数、增减持、解禁、质押、回购、审计意见、业绩预告类型、立案 / 退市风险 / ST.

1. 公告类特征来自 ann_events 缓存（旁路同一个 MacBERT v2.2 分类器，见 ann_events.py）。as_of 所需窗口内只要有一天
   巨潮原始分区存在、缓存却缺失，这些特征就记为空（不当作 0），并在清单里写明缺哪几天；
2. 事件表"没有记录"按定义处理：增减持 / 解禁 / 回购 / 公告计数在窗口内没有记录 = 0（这些表披露的就是全部事件）；
   质押统计、审计意见、业绩预告没有记录 = 空（没有记录不等于"零质押""标准意见""中性预告"）；
3. 否决（A3 单独输出，不进维度平均）：每条带证据编号，格式与旁路一致（cninfo:ann:<id>、tushare:<表>:<主键…>）。
   值为 "" 表示已核查、未命中；为空（None）表示数据不足、无法核查。
"""
from __future__ import annotations

import re

import numpy as np
import pandas as pd

from quantmind.v2.pillars.spec import PIT_ANN, PIT_EVT, PIT_PLEDGE, Spec

NEG_TYPES = ("investigation", "penalty", "regulatory_letter", "litigation", "delisting_risk", "st_change")
POS_TYPES = ("holder_increase", "repurchase", "equity_incentive", "major_contract")
VETO_RULES = ("veto_investigation", "veto_audit_nonstd", "veto_st", "veto_holder_reduction", "veto_unlock", "veto_delisting_risk")
ANN = "ann_events 缓存（巨潮标题 → MacBERT v2.2）"
SPECS = [
    Spec("e_ann_total_30d", "events", "30 日内分类为事件（非 other、非摘要）的公告条数", "条", PIT_ANN, ANN),
    Spec("e_ann_major_30d", "events", "30 日内重要性 major 的公告条数（含利好和利空，只展示）", "条", PIT_ANN, ANN),
    Spec("e_ann_watch_30d", "events", "30 日内重要性 watch 的公告条数", "条", PIT_ANN, ANN),
    Spec("e_days_since_major", "events", "距最近一条 major 公告的自然日（窗口内没有为空）", "天", PIT_ANN, ANN),
    Spec("e_pos_catalyst_90d", "events", "90 日内增持 / 回购 / 股权激励 / 重大合同类公告条数（不含终止、撤回阶段）", "条", PIT_ANN, ANN, +1),
    Spec("e_neg_events_180d", "events", "180 日内立案 / 处罚 / 监管函 / 诉讼 / 退市风险 / 风险警示类公告条数（不含解除阶段）", "条",
         PIT_ANN, ANN, -1),
    Spec("e_investigation_365d", "events", "365 日内立案类公告条数（类型 investigation 或标题含'立案'，排除结案等）", "条", PIT_ANN, ANN),
    Spec("e_holder_net_pct_90d", "events", "90 日内股东增持合计 − 减持合计（占流通股 %）", "%", PIT_EVT, "lake/events/stk_holdertrade", +1),
    Spec("e_holder_dec_max_pct_90d", "events", "90 日内单个股东单次最大减持（占流通股 %）", "%", PIT_EVT, "lake/events/stk_holdertrade"),
    Spec("e_unlock_pct_20td", "events", "未来 20 个交易日解禁股数 / 当前流通股（只计 as_of 已公告的）", "%", PIT_EVT,
         "lake/events/share_float + lake/daily_basic", -1),
    Spec("e_unlock_pct_60td", "events", "未来 60 个交易日解禁股数 / 当前流通股", "%", PIT_EVT, "lake/events/share_float + lake/daily_basic", -1),
    Spec("e_pledge_ratio", "events", "质押比例（最近一期周度统计，35 天内）", "%", PIT_PLEDGE, "lake/events/pledge_stat", -1),
    Spec("e_repurchase_active", "events", "回购进行中：365 日内最新回购记录处于 预案 / 股东大会通过 / 实施 且未过期", "0/1", PIT_EVT,
         "lake/events/repurchase", +1),
    Spec("e_repurchase_amt_pct_mv", "events", "进行中回购的金额 / 总市值", "%", PIT_EVT, "lake/events/repurchase + daily_basic"),
    Spec("e_forecast_sign", "events", "未出正式财报期的最新业绩预告类型：预增 / 略增 / 扭亏 / 续盈 / 减亏 = +1，预减 / 略减 / 首亏 / 续亏 / 增亏 = −1，"
         "不确定 / 其他 = 0；没有预告为空", "−1/0/+1", PIT_EVT, "lake/events/forecast", +1),
    Spec("e_audit_nonstd", "events", "最近一份年报（27 个月内）审计意见不是'标准无保留意见'", "0/1", PIT_EVT, "lake/events/fina_audit", -1),
    Spec("e_st", "events", "as_of 简称含 ST / *ST / 退", "0/1", "namechange 生效区间 start_date <= as_of <= end_date",
         "lake/events/namechange(_full)", -1),
]
FC_SIGN = {"预增": 1, "略增": 1, "扭亏": 1, "续盈": 1, "减亏": 1, "预减": -1, "略减": -1, "首亏": -1, "续亏": -1, "增亏": -1,
           "不确定": 0, "其他": 0}


def _ids(df: pd.DataFrame, rows: list[str], fmt) -> pd.Series:
    """每只股票的证据编号（';' 连接）；没有命中为 ''。"""
    s = pd.Series("", index=rows, dtype=object)
    if len(df):
        t = pd.DataFrame({"ts_code": df["ts_code"].to_numpy(), "id": [fmt(r) for r in df.itertuples()]})
        g = t.groupby("ts_code")["id"].agg(lambda x: ";".join(sorted(set(x))))
        idx = g.index.intersection(rows)
        s.loc[idx] = g.loc[idx]
    return s


def compute(ctx, d: pd.Timestamp, inc_end: pd.Series) -> tuple[pd.DataFrame, dict]:
    cfg, vcfg = ctx.cfg["events"], ctx.cfg["veto"]
    rows = ctx.rows_for(d)
    cols = [ctx.col[t] for t in rows]
    i = ctx.pos[d]
    out = pd.DataFrame(index=pd.Index(rows, name="ticker"))
    ev = ctx.ev
    days = pd.Timedelta(days=1)
    # ------------------------------------------------ ST
    st = ctx.st[(ctx.st["s"] <= d) & (ctx.st["e"] >= d) & ctx.st["ts_code"].isin(rows)]
    out["e_st"] = pd.Index(rows).isin(st["ts_code"]).astype(float)
    out["veto_st"] = _ids(st, rows, lambda r: f"tushare:namechange:{r.ts_code}:{r.start_date}")
    # ------------------------------------------------ 审计意见（最近一份年报）
    au = ev["fina_audit"]
    au = au[(au["avail"] <= d) & au["ts_code"].isin(rows) & au["end_date"].astype(str).str.endswith("1231")].copy()
    au["end"] = pd.to_datetime(au["end_date"].astype(str), format="%Y%m%d", errors="coerce")
    au = au[au["end"] >= d - pd.DateOffset(months=int(cfg["audit_fresh_months"]))]
    au = au.sort_values(["ts_code", "end", "avail"]).drop_duplicates("ts_code", keep="last")
    nonstd = au[au["audit_result"].astype(str).str.strip() != "标准无保留意见"]
    out["e_audit_nonstd"] = pd.Series(np.nan, index=rows)
    out.loc[out.index.isin(au["ts_code"]), "e_audit_nonstd"] = 0.0
    out.loc[out.index.isin(nonstd["ts_code"]), "e_audit_nonstd"] = 1.0
    out["veto_audit_nonstd"] = _ids(nonstd, rows, lambda r: f"tushare:fina_audit:{r.ts_code}:{r.end_date}:{r.ann_date}")
    out.loc[out["e_audit_nonstd"].isna(), "veto_audit_nonstd"] = None
    # ------------------------------------------------ 增减持（90 日）
    ht = ev["stk_holdertrade"]
    ht = ht[(ht["avail"] <= d) & (ht["avail"] > d - int(cfg["holdertrade_days"]) * days) & ht["ts_code"].isin(rows)]
    r = ht["change_ratio"].astype(float).fillna(0.0)
    inc = r.where(ht["in_de"] == "IN", 0.0).groupby(ht["ts_code"]).sum()
    dec = r.where(ht["in_de"] == "DE", 0.0).groupby(ht["ts_code"]).sum()
    out["e_holder_net_pct_90d"] = inc.reindex(rows).fillna(0.0) - dec.reindex(rows).fillna(0.0)
    out["e_holder_dec_max_pct_90d"] = r.where(ht["in_de"] == "DE", 0.0).groupby(ht["ts_code"]).max().reindex(rows).fillna(0.0)
    big = ht[(ht["in_de"] == "DE") & (r >= float(vcfg["holder_reduction_pct_float"]))]
    out["veto_holder_reduction"] = _ids(big, rows, lambda r: f"tushare:stk_holdertrade:{r.ts_code}:{r.ann_date}:{r.holder_name}")
    # ------------------------------------------------ 解禁（未来 20 / 60 个交易日，已公告的）
    sf = ev["share_float"]
    flt = ctx.db["float_share"][i, cols] * 1e4                      # daily_basic.float_share 单位万股
    fl = pd.Series(flt, index=rows)
    for n in (int(cfg["unlock_short_td"]), int(cfg["unlock_long_td"])):
        hi = ctx.cal.shift(d, n)
        x = sf[(sf["avail"] <= d) & (sf["fdate"] > d) & (sf["fdate"] <= hi) & sf["ts_code"].isin(rows)]
        x = x.sort_values(["ts_code", "float_date", "share_type", "avail"]).drop_duplicates(["ts_code", "float_date", "share_type"], keep="last")
        tot = x.groupby("ts_code")["float_share"].sum().reindex(rows).fillna(0.0)
        pct = (tot / fl * 100).where(fl > 0)
        out[f"e_unlock_pct_{n}td"] = pct
        if n == int(cfg["unlock_short_td"]):
            hit = pct[pct >= float(vcfg["unlock_pct_float_20td"])].index
            xs = x[x["ts_code"].isin(hit)]
            v = _ids(xs, rows, lambda r: f"tushare:share_float:{r.ts_code}:{r.float_date}")
            v[pct.isna()] = None
            out["veto_unlock"] = v
    # ------------------------------------------------ 质押
    ps = ev["pledge_stat"]
    ps = ps[(ps["avail"] <= d) & (ps["avail"] > d - int(cfg["pledge_fresh_days"]) * days) & ps["ts_code"].isin(rows)]
    ps = ps.sort_values(["ts_code", "end_date", "avail"]).drop_duplicates("ts_code", keep="last")
    out["e_pledge_ratio"] = ps.set_index("ts_code")["pledge_ratio"].astype(float).reindex(rows)
    # ------------------------------------------------ 回购
    rp = ev["repurchase"]
    rp = rp[(rp["avail"] <= d) & (rp["avail"] > d - int(cfg["repurchase_days"]) * days) & rp["ts_code"].isin(rows)]
    rp = rp.sort_values(["ts_code", "avail"]).drop_duplicates("ts_code", keep="last").set_index("ts_code")
    exp = pd.to_datetime(rp["exp_date"].astype(str), format="%Y%m%d", errors="coerce")
    act = rp["proc"].isin(cfg["repurchase_active_proc"]) & (exp.isna() | (exp >= d))
    out["e_repurchase_active"] = act.astype(bool).reindex(rows, fill_value=False).astype(float)
    mv = pd.Series(ctx.db["total_mv"][i, cols] * 1e4, index=rows)            # total_mv 单位万元
    amt = rp["amount"].astype(float).where(act)
    out["e_repurchase_amt_pct_mv"] = (amt.reindex(rows) / mv * 100).where(out["e_repurchase_active"] > 0)
    # ------------------------------------------------ 业绩预告类型（未出正式财报的报告期）
    fc = ev["forecast"]
    fc = fc[(fc["avail"] <= d) & (fc["avail"] > d - int(ctx.cfg["fundamental"]["preann_days"]) * days) & fc["ts_code"].isin(rows)].copy()
    fc["end"] = pd.to_datetime(fc["end_date"].astype(str), format="%Y%m%d", errors="coerce")
    fc = fc[fc["end"] > fc["ts_code"].map(inc_end).fillna(pd.Timestamp("1900-01-01"))]
    fc = fc.sort_values(["ts_code", "end", "avail"]).drop_duplicates("ts_code", keep="last").set_index("ts_code")
    out["e_forecast_sign"] = fc["type"].map(FC_SIGN).astype(float).reindex(rows)
    # ------------------------------------------------ 巨潮公告分类
    info = _ann_features(ctx, d, rows, out)
    return out, info


def _ann_features(ctx, d: pd.Timestamp, rows: list[str], out: pd.DataFrame) -> dict:
    cfg, vcfg = ctx.cfg["events"], ctx.cfg["veto"]
    need_lo = d - pd.Timedelta(days=max(int(vcfg["investigation_days"]), int(cfg["ann_neg_days"])) + 7)
    cov = ctx.ann_cov
    raw = {x for x in cov["raw_days"] if need_lo.strftime("%Y%m%d") <= x <= d.strftime("%Y%m%d")}
    missing = sorted(raw - set(cov["cached_days"]))
    info = {"ann_tag": cov.get("tag"), "ann_missing_days": missing[:10], "ann_n_missing": len(missing)}
    ann_cols = ["e_ann_total_30d", "e_ann_major_30d", "e_ann_watch_30d", "e_days_since_major", "e_pos_catalyst_90d",
                "e_neg_events_180d", "e_investigation_365d"]
    if missing or ctx.ann_lo > need_lo:
        for c in ann_cols:
            out[c] = np.nan
        out["veto_investigation"] = None
        out["veto_delisting_risk"] = None
        info["ann_status"] = "cache_incomplete"
        return info
    a = ctx.ann[(ctx.ann["avail"] <= d) & ctx.ann["ticker"].isin(rows)].rename(columns={"ticker": "ts_code"})
    age = (d - a["avail"]).dt.days
    is_ev = a["is_ev"]
    w30 = is_ev & (age < int(cfg["ann_short_days"]))
    cnt = lambda m: m.groupby(a["ts_code"]).sum().reindex(rows).fillna(0).astype(float)  # noqa: E731
    out["e_ann_total_30d"] = cnt(w30)
    out["e_ann_major_30d"] = cnt(w30 & (a["importance"] == "major"))
    out["e_ann_watch_30d"] = cnt(w30 & (a["importance"] == "watch"))
    maj = a[is_ev & (a["importance"] == "major") & (age < int(cfg["ann_recency_cap_days"]))]
    out["e_days_since_major"] = (d - maj.groupby("ts_code")["avail"].max()).dt.days.reindex(rows).astype(float)
    pos = a["pos_t"] & (age < int(cfg["ann_pos_days"]))
    neg = a["neg_t"] & (age < int(cfg["ann_neg_days"]))
    out["e_pos_catalyst_90d"] = cnt(pos)
    out["e_neg_events_180d"] = cnt(neg)
    inv = a["inv_t"] & (age < int(vcfg["investigation_days"]))
    out["e_investigation_365d"] = cnt(inv)
    out["veto_investigation"] = _ids(a[inv], rows, lambda r: f"cninfo:ann:{r.announcementId}")
    dl = a["dl_t"] & (age < int(vcfg["delisting_risk_days"]))
    out["veto_delisting_risk"] = _ids(a[dl], rows, lambda r: f"cninfo:ann:{r.announcementId}")
    info["ann_status"] = "ok"
    return info


def ann_flags(ann: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """每条公告的类型标记（每批只算一次）：是否事件、利好催化类、利空类、立案（否决）、退市风险（否决）。"""
    v = cfg["veto"]
    types = ann["types"].fillna("").astype(str).str.split("|")
    title = ann["title"].astype(str)
    stage = ann["stage"].astype(str)
    is_ev = (ann["event_type"] != "other") & ~ann["is_summary_or_meta"].fillna(False).astype(bool)
    ann = ann.copy()
    ann["is_ev"] = is_ev
    ann["pos_t"] = is_ev & types.map(lambda ts: any(t in POS_TYPES for t in ts)) & ~stage.isin(["terminated", "withdrawn"])
    ann["neg_t"] = is_ev & types.map(lambda ts: any(t in NEG_TYPES for t in ts)) & (stage != "lifted")
    ann["inv_t"] = (types.map(lambda ts: "investigation" in ts) | title.str.contains("立案")) & \
        ~title.str.contains(re.compile(v["investigation_exclude"]))
    ann["dl_t"] = types.map(lambda ts: "delisting_risk" in ts) & (stage != "lifted") & \
        ~title.str.contains(re.compile(v["delisting_exclude"]))
    return ann
