"""quantmind.v2.pillars.audit — A1 数据可用性统计（覆盖率按研究池、按时点规则计算）.

对每个候选字段，统计 as_of 当天研究池里"按 PIT 规则此刻可用、且非空"的股票数，以及来源表的日期范围。
只读数据湖，结果写 data/line_a_v2/v2/pillars/audit/<as_of>.json，docs/v2/data_availability.md 引用这些数字。
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.compute as pc
import pyarrow.dataset as ds
import pyarrow.parquet as pq

from quantmind.v2.pillars.common import (
    LAKE,
    PILLARS_OUT,
    Calendar,
    avail_date_only,
    latest,
    load_cfg,
    price_panel_path,
    research_pool,
    st_intervals,
    to_ts,
    write_json,
)


def _range(path: Path, cols: list[str]) -> dict:
    out = {"file": str(path).replace(str(LAKE), "lake"), "rows": pq.ParquetFile(path).metadata.num_rows}
    names = pq.ParquetFile(path).schema_arrow.names
    for c in cols:
        if c in names:
            mm = pc.min_max(pq.read_table(path, columns=[c]).column(c))
            out[c] = [str(mm["min"].as_py())[:10], str(mm["max"].as_py())[:10]]
    return out


def _filt(path: Path, col: str, op: str, val) -> ds.Expression:
    typ = str(ds.dataset(str(path)).schema.field(col).type)
    v = pd.Timestamp(val)
    v = v if typ.startswith("timestamp") else (v.strftime("%Y%m%d"))
    f = ds.field(col)
    return {"==": f == v, ">=": f >= v, "<=": f <= v, ">": f > v, "<": f < v}[op]


def _read(path: Path, cols: list[str], *conds) -> pd.DataFrame:
    e = None
    for c in conds:
        e = c if e is None else e & c
    return ds.dataset(str(path)).to_table(columns=cols, filter=e).to_pandas()


def _cov(pool: set[str], s: pd.Series) -> dict:
    """s：以 ts_code 为索引的值。返回研究池内非空的股票数与比例。"""
    s = s[s.index.isin(pool)]
    n = int(s.notna().groupby(level=0).any().sum()) if len(s) else 0
    return {"n": n, "share": round(n / max(1, len(pool)), 4)}


def audit_one(as_of: str) -> dict:
    cfg = load_cfg()
    cal = Calendar.load()
    d = pd.Timestamp(as_of)
    pool_l, pool_src = research_pool(d)
    pool = set(pool_l)
    res: dict = {"as_of": str(d.date()), "pool_n": len(pool), "pool_source": pool_src, "fields": {}, "tables": {}}
    F = res["fields"]
    prev = cal.shift(d, -1)
    # ------------------------------------------------ 行情类
    px = _read(price_panel_path(), ["ts_code", "close", "adj_factor"], _filt(price_panel_path(), "trade_date", "==", d))
    px = px.set_index("ts_code")
    F["price.close"] = _cov(pool, px["close"]) | {"table": "raw/alpha_prices_panel_v6", "pit": "trade_date 当日收盘后"}
    F["price.adj_factor"] = _cov(pool, px["adj_factor"]) | {"table": "raw/alpha_prices_panel_v6", "pit": "trade_date 当日"}
    db = _read(LAKE / "daily_basic.parquet", ["ts_code", "pe_ttm", "pb", "ps_ttm", "dv_ttm", "turnover_rate_f",
                                               "volume_ratio", "total_mv", "circ_mv", "float_share"],
               _filt(LAKE / "daily_basic.parquet", "trade_date", "==", d)).set_index("ts_code")
    for c in db.columns:
        F[f"daily_basic.{c}"] = _cov(pool, db[c]) | {"table": "lake/daily_basic", "pit": "trade_date 当日收盘后"}
    mg = _read(LAKE / "margin.parquet", ["ts_code", "trade_date", "rzye", "rzmre"],
               _filt(LAKE / "margin.parquet", "trade_date", "==", prev)).set_index("ts_code")
    for c in ("rzye", "rzmre"):
        F[f"margin.{c}"] = _cov(pool, mg[c]) | {"table": "lake/margin", "pit": "trade_date 之后第 1 个交易日（用 as_of 前一交易日的值）",
                                                "note": "只有两融标的有值"}
    mfp = latest("moneyflow")
    mf = _read(mfp, ["ts_code", "buy_sm_amount", "buy_md_amount", "buy_lg_amount", "buy_elg_amount", "sell_lg_amount",
                     "sell_elg_amount", "net_mf_amount"], _filt(mfp, "trade_date", "==", d)).set_index("ts_code")
    mf["main_net"] = mf["buy_lg_amount"] + mf["buy_elg_amount"] - mf["sell_lg_amount"] - mf["sell_elg_amount"]
    F["moneyflow.main_net(lg+elg)"] = _cov(pool, mf["main_net"]) | {"table": "lake/events/moneyflow", "pit": "trade_date 当日收盘后"}
    dl = _read(LAKE / "daily.parquet", ["ts_code", "amount"], _filt(LAKE / "daily.parquet", "trade_date", "==", d)).set_index("ts_code")
    j = pd.concat([mf[["buy_sm_amount", "buy_md_amount", "buy_lg_amount", "buy_elg_amount"]].sum(axis=1).rename("buy_wan"),
                   (dl["amount"] / 10).rename("amount_wan")], axis=1).dropna()
    j = j[j.index.isin(pool)]
    res["moneyflow_unit_check"] = {"n": int(len(j)), "median_buy_over_amount": float((j["buy_wan"] / j["amount_wan"]).median()),
                                   "p10": float((j["buy_wan"] / j["amount_wan"]).quantile(0.1)),
                                   "p90": float((j["buy_wan"] / j["amount_wan"]).quantile(0.9)),
                                   "note": "moneyflow 金额单位万元、daily.amount 单位千元；四档买入合计 / 成交额应接近 1"}
    lp = latest("stk_limit")
    lim = _read(lp, ["ts_code", "up_limit", "down_limit"], _filt(lp, "trade_date", "==", d)).set_index("ts_code")
    F["stk_limit.up_limit"] = _cov(pool, lim["up_limit"]) | {"table": "lake/events/stk_limit", "pit": "trade_date 当日（盘前已知）"}
    lo20 = cal.shift(d, -19)
    for api, col in (("top_list", "net_amount"), ("top_inst", "net_buy")):
        p = latest(api)
        x = _read(p, ["ts_code", col], _filt(p, "trade_date", ">=", lo20), _filt(p, "trade_date", "<=", d)).set_index("ts_code")
        F[f"{api}.{col}(20d)"] = _cov(pool, x[col]) | {"table": f"lake/events/{api}", "pit": "trade_date 当日收盘后",
                                                       "note": "事件型，稀疏：只有上榜股票有值"}
    # ------------------------------------------------ 财报（按公告日）
    for t, cols in (("income", ["n_income_attr_p", "total_revenue"]), ("balancesheet", ["total_hldr_eqy_exc_min_int", "total_assets"]),
                    ("cashflow", ["n_cashflow_act"]),
                    ("fina_indicator_full", ["roe", "grossprofit_margin", "debt_to_assets", "or_yoy", "netprofit_yoy"])):
        x = pd.read_parquet(LAKE / f"{t}.parquet", columns=["ts_code", "ann_date", "end_date", *cols])
        x["avail"] = avail_date_only(x["ann_date"], cal)
        x = x[x["avail"] <= d]
        x["end"] = to_ts(x["end_date"])
        fresh = x[x["end"] >= d - pd.DateOffset(months=15)]
        last = fresh.sort_values(["end", "avail"]).groupby("ts_code").last()
        for c in cols:
            F[f"{t}.{c}"] = _cov(pool, last[c]) | {"table": f"lake/{t}", "pit": "ann_date 之后第一个交易日",
                                                   "note": "最近一期且报告期在 15 个月内"}
    # ------------------------------------------------ 事件表（按公告日）
    def ev(api: str, lo_days: int, date_col: str = "ann_date", value: str = "ts_code"):
        p = latest(api)
        x = pd.read_parquet(p, columns=list(dict.fromkeys(["ts_code", date_col, value])))
        x["avail"] = avail_date_only(x[date_col], cal)
        x = x[(x["avail"] <= d) & (x["avail"] > d - pd.Timedelta(days=lo_days))]
        return x.set_index("ts_code")[value] if value != "ts_code" else pd.Series(1, index=x["ts_code"])
    F["forecast(120d)"] = _cov(pool, ev("forecast", 120)) | {"table": "lake/events/forecast", "pit": "ann_date 之后第一个交易日", "note": "事件型"}
    F["express(120d)"] = _cov(pool, ev("express", 120)) | {"table": "lake/events/express", "pit": "ann_date 之后第一个交易日", "note": "事件型"}
    F["stk_holdertrade(90d)"] = _cov(pool, ev("stk_holdertrade", 90)) | {"table": "lake/events/stk_holdertrade", "pit": "ann_date 之后第一个交易日", "note": "事件型"}
    F["repurchase(180d)"] = _cov(pool, ev("repurchase", 180)) | {"table": "lake/events/repurchase", "pit": "ann_date 之后第一个交易日", "note": "事件型"}
    F["stk_holdernumber(120d)"] = _cov(pool, ev("stk_holdernumber", 120, value="holder_num")) | {
        "table": "lake/events/stk_holdernumber", "pit": "ann_date 之后第一个交易日"}
    au = pd.read_parquet(latest("fina_audit"), columns=["ts_code", "ann_date", "end_date", "audit_result"])
    au["avail"] = avail_date_only(au["ann_date"], cal)
    au = au[(au["avail"] <= d) & au["end_date"].astype(str).str.endswith("1231")]
    au = au[to_ts(au["end_date"]) >= d - pd.DateOffset(months=27)]
    F["fina_audit.audit_result(latest annual)"] = _cov(pool, au.set_index("ts_code")["audit_result"]) | {
        "table": "lake/events/fina_audit", "pit": "ann_date 之后第一个交易日", "note": "最近一份年报审计意见（27 个月内）"}
    hi60 = cal.shift(d, int(cfg["events"]["unlock_long_td"]))
    sfp = latest("share_float")
    sf = _read(sfp, ["ts_code", "ann_date", "float_date", "float_share"], _filt(sfp, "float_date", ">", d),
               _filt(sfp, "float_date", "<=", hi60), _filt(sfp, "ann_date", "<=", d))
    sf["avail"] = avail_date_only(sf["ann_date"], cal)
    fd = to_ts(sf["float_date"])
    sf = sf[(sf["avail"] <= d) & (fd > d) & (fd <= hi60)]
    F["share_float(next 60td)"] = _cov(pool, sf.set_index("ts_code")["float_share"]) | {
        "table": "lake/events/share_float", "pit": "ann_date 之后第一个交易日；float_date 在 (as_of, as_of+60 交易日]", "note": "事件型"}
    ps = pd.read_parquet(latest("pledge_stat"), columns=["ts_code", "end_date", "pledge_ratio"])
    ps["avail"] = Calendar.load().next_after(to_ts(ps["end_date"]), lag=int(cfg["pit"]["pledge_lag_trading_days"]))
    ps = ps[(ps["avail"] <= d) & (ps["avail"] > d - pd.Timedelta(days=35))]
    F["pledge_stat.pledge_ratio(5w)"] = _cov(pool, ps.set_index("ts_code")["pledge_ratio"]) | {
        "table": "lake/events/pledge_stat", "pit": "end_date 之后第 2 个交易日", "note": "只有有质押的股票有记录"}
    st = st_intervals()
    stn = set(st.loc[(st["s"] <= d) & (st["e"] >= d), "ts_code"])
    res["st_in_pool"] = len(stn & pool)
    # ------------------------------------------------ 巨潮公告元数据
    lo30 = d - pd.Timedelta(days=30)
    parts = [p for p in sorted((LAKE / "text/cninfo/_parts").glob("*.parquet")) if lo30.strftime("%Y%m%d") < p.stem <= d.strftime("%Y%m%d")]
    from quantmind.line_a.event_monitor import cninfo_ts_code
    c = pd.concat([pd.read_parquet(p, columns=["secCode", "publish_ts_bj"]) for p in parts]) if parts else pd.DataFrame()
    if len(c):
        c["ts_code"] = c["secCode"].map(cninfo_ts_code)
        ts = pd.to_datetime(c["publish_ts_bj"].astype(str).str.slice(0, 19), errors="coerce")
        res["cninfo_30d"] = {"n_ann": int(len(c)), "pool_tickers_with_ann": len(set(c["ts_code"]) & pool),
                             "share_with_time_of_day": float((ts.dt.normalize() != ts).mean())}
    # ------------------------------------------------ 北向（只审计）
    hk = pd.read_parquet(LAKE / "hk_hold.parquet", columns=["ts_code", "trade_date", "hold_ratio"])
    hk = hk[pd.to_datetime(hk["trade_date"]) <= d]
    last_hk = hk["trade_date"].max()
    F["hk_hold.hold_ratio"] = _cov(pool, hk[hk["trade_date"] == last_hk].set_index("ts_code")["hold_ratio"]) | {
        "table": "lake/hk_hold", "pit": "trade_date", "note": f"只审计：最后日期 {str(last_hk)[:10]}；2024-08-19 起披露口径改变"}
    return res


def table_ranges() -> dict:
    out = {}
    for f in ("daily", "daily_basic", "adj_factor", "margin", "income", "balancesheet", "cashflow", "fina_indicator_full",
              "hk_hold", "north_bound", "index_daily", "index_daily_extra", "trade_cal_sse", "trade_cal_sse_future"):
        out[f] = _range(LAKE / f"{f}.parquet", ["trade_date", "ann_date", "end_date", "cal_date"])
    for api in ("forecast", "express", "fina_audit", "dividend", "disclosure_date", "stk_holdertrade", "stk_holdernumber",
                "share_float", "repurchase", "pledge_stat", "namechange", "namechange_full", "top_list", "top_inst",
                "stk_limit", "suspend_d", "moneyflow", "block_trade", "top10_floatholders", "index_member_all"):
        p = latest(api)
        if p is not None:
            out[api] = _range(p, ["trade_date", "ann_date", "end_date", "float_date"])
    parts = sorted((LAKE / "text/cninfo/_parts").glob("*.parquet"))
    out["cninfo_parts"] = {"files": len(parts), "first": parts[0].stem, "last": parts[-1].stem}
    out["price_panel"] = _range(price_panel_path(), ["trade_date"])
    return out


def bypass_summary() -> dict:
    """每日运行的旁路（event_monitor）分类结果：有哪些天、每天多少条、重要性分布、在研究池里的有多少。"""
    from quantmind.line_a.api_analytics import OUT as RUNS_OUT
    from quantmind.line_a.api_analytics import day_outputs
    from quantmind.line_a.api_analytics import research_pool as rp
    rows = []
    for dd in sorted(p.name for p in (RUNS_OUT / "runs").iterdir() if p.is_dir() and p.name[:2] == "20"):
        try:
            o = day_outputs(dd)
        except FileNotFoundError:
            continue
        if "bypass" not in o:
            rows.append({"date": dd, "bypass": None})
            continue
        b = pd.read_parquet(o["bypass"])
        pool = set(rp(dd))
        rows.append({"date": dd, "n_tickers": int(len(b)), "major": int((b["importance"] == "major").sum()),
                     "watch": int((b["importance"] == "watch").sum()), "in_pool": int(b["ticker"].isin(pool).sum()),
                     "rule_version": str(b["rule_version"].iloc[0]) if len(b) else None})
    return {"days": rows}


def margin_gap() -> dict:
    """两融明细的覆盖问题：每日股票数、单日跳变、各段子集的稳定性与构成。用来区分"数据缺口"和"标的范围真的变化"。"""
    m = pd.read_parquet(LAKE / "margin.parquet", columns=["trade_date", "ts_code", "rzye"])
    m["trade_date"] = pd.to_datetime(m["trade_date"])
    n = m.groupby("trade_date")["ts_code"].nunique()
    jumps = n.diff()
    big = jumps[jumps.abs() > 40]
    q = n.groupby(n.index.to_period("Q")).agg(["min", "median", "max"])
    tot = (m.groupby("trade_date")["rzye"].sum() / 1e8).resample("QE").last().round(0)
    sets = {}
    for d in ("2019-11-29", "2020-06-30", "2023-06-30", "2024-12-31", "2025-06-30", "2026-03-31", "2026-10-22"):
        x = set(m.loc[m["trade_date"] == pd.Timestamp(d), "ts_code"])
        if x:
            sets[d] = x
    ref = sets.get("2023-06-30", set())
    comp = {d: {"n": len(x), "jaccard_vs_2023_06_30": round(len(x & ref) / max(1, len(x | ref)), 3),
                "prefix": pd.Series([c[:3] for c in x]).value_counts().head(8).to_dict()} for d, x in sets.items()}
    return {"per_quarter_n": {str(k): v for k, v in q.to_dict(orient="index").items()},
            "jumps_gt40": {str(k.date()): int(v) for k, v in big.items()},
            "rzye_sum_yi_quarter_end": {str(k.date()): float(v) for k, v in tot.items()},
            "subsets": comp}


def sw_coverage(as_ofs: list[str]) -> dict:
    from quantmind.v2.pillars.common import industry_tushare, sw_l1_on, sw_members
    mem, ts = sw_members(), industry_tushare()
    out = {}
    for a in as_ofs:
        pool, _ = research_pool(a)
        s = sw_l1_on(mem, a).reindex(pool)
        out[a] = {"pool_n": len(pool), "sw_l1_pit_share": round(float(s.notna().mean()), 4), "n_industries": int(s.nunique()),
                  "tushare_industry_share": round(float(ts.reindex(pool).notna().mean()), 4)}
    return out


def cninfo_time_share(step: int = 10) -> dict:
    """巨潮 publish_ts_bj 带时分（非 00:00:00）的比例，按年（每 step 个分区抽一个）。"""
    parts = sorted((LAKE / "text/cninfo/_parts").glob("2*.parquet"))[::step]
    rows = []
    for p in parts:
        t = pd.read_parquet(p, columns=["publish_ts_bj"])["publish_ts_bj"].astype(str).str.slice(0, 19)
        ts = pd.to_datetime(t, format="%Y-%m-%dT%H:%M:%S", errors="coerce")
        tod = ts - ts.dt.normalize()
        rows.append({"year": p.stem[:4], "n": len(ts), "with_time": int((tod > pd.Timedelta(0)).sum()),
                     "before_1500": int(((tod > pd.Timedelta(0)) & (tod <= pd.Timedelta("15:00:00"))).sum())})
    df = pd.DataFrame(rows).groupby("year").sum()
    df["share_with_time"] = (df["with_time"] / df["n"]).round(4)
    df["share_intraday_le_1500"] = (df["before_1500"] / df["n"]).round(4)
    return df.to_dict(orient="index")


def ann_cache_summary() -> dict:
    from quantmind.v2.pillars import common
    dirs = sorted(p for p in common.ANN_BASE.iterdir() if p.is_dir()) if common.ANN_BASE.exists() else []
    if not dirs:
        return {"status": "absent"}
    d = dirs[-1]
    fs = sorted(d.glob("2*.parquet"))
    raw = {p.stem for p in (LAKE / "text/cninfo/_parts").glob("2*.parquet") if p.stem >= fs[0].stem}
    by_year: dict = {}
    for f in fs:
        x = pd.read_parquet(f, columns=["importance", "event_type", "source"])
        y = by_year.setdefault(f.stem[:4], {"rows": 0, "major": 0, "watch": 0, "investigation": 0, "rule_source": 0})
        y["rows"] += len(x)
        y["major"] += int((x["importance"] == "major").sum())
        y["watch"] += int((x["importance"] == "watch").sum())
        y["investigation"] += int((x["event_type"] == "investigation").sum())
        y["rule_source"] += int((x["source"] == "rule").sum())
    mans = sorted(d.glob("_manifest_*.json"))
    return {"tag": d.name, "days": len(fs), "first": fs[0].stem, "last": fs[-1].stem,
            "raw_days_missing_in_cache": sorted(raw - {f.stem for f in fs})[:20],
            "by_year": by_year, "manifests": [m.name for m in mans]}


def express_semantics() -> dict:
    """express.yoy_net_profit 是"去年同期净利润（元）"还是"同比 %"：看数量级与 n_income / yoy_net_profit 的分布。"""
    e = pd.read_parquet(latest("express"), columns=["n_income", "yoy_net_profit"]).dropna()
    r = e["n_income"] / e["yoy_net_profit"]
    return {"n": int(len(e)), "median_abs_yoy_net_profit": float(e["yoy_net_profit"].abs().median()),
            "share_abs_lt_1000": float((e["yoy_net_profit"].abs() < 1000).mean()),
            "ratio_n_income_over_yoy_q10_q50_q90": [round(float(x), 3) for x in r.quantile([0.1, 0.5, 0.9])]}


def event_quarterly_counts() -> dict:
    """事件表与财报表按季度的记录数（按公告日 / 交易日），用来找下载缺口。"""
    out = {}
    for api, col in (("forecast", "ann_date"), ("express", "ann_date"), ("stk_holdertrade", "ann_date"), ("repurchase", "ann_date"),
                     ("share_float", "ann_date"), ("stk_holdernumber", "ann_date"), ("pledge_stat", "end_date"),
                     ("top_list", "trade_date"), ("top_inst", "trade_date"), ("fina_audit", "ann_date")):
        c = pq.read_table(latest(api), columns=[col]).column(col)
        if not str(c.type).startswith("timestamp"):                 # 字符串 YYYYMMDD：在 pyarrow 里解析，省内存
            c = pc.strptime(pc.utf8_slice_codeunits(c.cast("string"), 0, 8), format="%Y%m%d", unit="s", error_is_null=True)
        t = pd.Series(c.to_pandas())
        t = t[t >= pd.Timestamp("2019-01-01")]
        out[api] = {str(k): int(v) for k, v in t.dt.to_period("Q").value_counts().sort_index().items()}
    return out


def fin_versions() -> dict:
    """财报版本：lake/<表> 与 data/lake_pit/<表>（带 f_ann_date / update_flag）的对比（Judge P1.1-P1.2 §3.4）。
    lake 的 ann_date 不是"所存数值的首次公布日"：更正过的报告期多数只剩一行，数值是更正后的，日期是原始的。"""
    out = {}
    for t, v in (("income", "n_income_attr_p"), ("balancesheet", "total_assets"), ("cashflow", "n_cashflow_act")):
        lk = pd.read_parquet(LAKE / f"{t}.parquet", columns=["ts_code", "ann_date", "end_date", v])
        pt = pd.read_parquet(LAKE.parent / "lake_pit" / f"{t}.parquet", columns=["ts_code", "ann_date", "f_ann_date", "end_date", v])
        pt["f_ann_date"] = pt["f_ann_date"].where(pt["f_ann_date"].notna(), pt["ann_date"])
        k = ["ts_code", "end_date"]
        lk_n = lk.groupby(k).size()
        nv = pt.groupby(k)["f_ann_date"].nunique()
        multi = nv[nv > 1].index
        single_in_lake = [x for x in multi if lk_n.get(x, 0) == 1]
        last = pt.sort_values([*k, "f_ann_date"], kind="mergesort").drop_duplicates(k, keep="last").set_index(k)
        first_day = pt.groupby(k)["f_ann_date"].min()
        lk1 = lk.drop_duplicates(k).set_index(k)
        n_backdated = 0                                   # lake 唯一一行 = 最新版本的数值、日期 = 第一次公告日
        for x in single_in_lake:
            row = lk1.loc[x]
            if str(row["ann_date"]) == str(first_day[x]) and np.isclose(float(row[v]), float(last.at[x, v]), rtol=0, atol=0.5):
                n_backdated += 1
        out[t] = {"lake_rows": int(len(lk)), "lake_pit_rows": int(len(pt)),
                  "lake_keys_with_multiple_rows": int((lk_n > 1).sum()),
                  "lake_pit_keys_with_multiple_versions": int(len(multi)),
                  "of_which_lake_has_one_row": len(single_in_lake),
                  "of_which_lake_row_is_latest_value_with_first_date": n_backdated,
                  "lake_pit_max_ann_date": str(pt["ann_date"].max())}
    fi = pd.read_parquet(LAKE.parent / "lake_pit" / "fina_indicator.parquet", columns=["ts_code", "ann_date", "end_date"])
    out["fina_indicator"] = {"lake_pit_rows": int(len(fi)), "has_f_ann_date": False,
                             "note": "Tushare fina_indicator 没有 f_ann_date：用 T-039 PIT 规则 v1a（quantmind.v2.pit_fundamentals）与同期报表对账定可用日",
                             "lake_pit_max_ann_date": str(fi["ann_date"].max())}
    return out


def restatement_check(as_ofs: list[str], log=print) -> dict:
    """财报前视核对（Judge P1.1-P1.2 §3.4 同类口径）：as_of 研究池每只股票最新报告期（15 个月内）的归母净利润，
    所用数值在 lake_pit 里"首次公布"（同一 代码 / 报告期 / 数值 最早的 f_ann_date 之后第一个交易日）晚于 as_of、或在 lake_pit 里找不到的股票数。
    old = 旧来源 lake/income（按 ann_date）；current = 当前规则版本实际选用的版本（同一套 Ctx / versions_at）。"""
    from quantmind.v2.pillars import fundamental as fd
    from quantmind.v2.pillars.features import load_features
    from quantmind.v2.pillars.panel import Ctx
    from quantmind.v2.pillars.sources import Sources, read
    cal, cfg = Calendar.load(), load_cfg()
    res = {"rule_version": cfg["rule_version"], "dates": {}}
    for a in as_ofs:
        d = pd.Timestamp(a)
        feat = load_features(a, cfg["rule_version"])
        pool = sorted(feat.index[feat["in_pool"]])
        pit = read(LAKE.parent / "lake_pit/income.parquet", ["ts_code", "ann_date", "f_ann_date", "end_date", "n_income_attr_p"],
                   tickers=pool)
        pit["f_ann_date"] = pit["f_ann_date"].where(pit["f_ann_date"].notna(), pit["ann_date"])
        pit["avail"] = cal.next_after(to_ts(pit["f_ann_date"]), 1)
        pit["end"] = to_ts(pit["end_date"])

        def first_pub(df, pit=pit):
            k = df[["ts_code", "end", "n_income_attr_p"]].merge(pit[["ts_code", "end", "n_income_attr_p", "avail"]],
                                                                on=["ts_code", "end"], how="left", suffixes=("", "_p"))
            k = k[np.isclose(k["n_income_attr_p"], k["n_income_attr_p_p"], rtol=0, atol=0.5)]
            return k.groupby("ts_code")["avail"].min().reindex(df["ts_code"]).to_numpy()

        lk = read(LAKE / "income.parquet", ["ts_code", "ann_date", "end_date", "n_income_attr_p"], tickers=pool)
        lk["avail"] = cal.next_after(to_ts(lk["ann_date"]), 1)
        lk["end"] = to_ts(lk["end_date"])
        lk = lk[(lk["avail"] <= d) & (lk["end"] >= d - pd.DateOffset(months=15))].sort_values(["ts_code", "end", "avail"])
        old = lk.drop_duplicates("ts_code", keep="last").reset_index(drop=True)
        fo = pd.Series(first_pub(old))
        ctx = Ctx(Sources(), [d], (), cfg, pools={d: pool})
        v = fd.versions_at(ctx.fin["income"], d)
        cur = v[v["end"] >= d - pd.DateOffset(months=15)].drop_duplicates("ts_code", keep="last").reset_index(drop=True)
        fc = pd.Series(first_pub(cur))
        fi = fd.versions_at(ctx.fin["fina_indicator"], d)
        # 财务指标的残余风险：所选行的资产负债率只和 as_of 之后才公布的资产负债表版本对得上（与当时可得的版本都对不上）
        bs = read(LAKE.parent / "lake_pit/balancesheet.parquet", ["ts_code", "ann_date", "f_ann_date", "end_date", "total_liab",
                                                                  "total_assets"], tickers=pool)
        bs["f_ann_date"] = bs["f_ann_date"].where(bs["f_ann_date"].notna(), bs["ann_date"])
        bs["avail"] = cal.next_after(to_ts(bs["f_ann_date"]), 1)
        bs["end"] = to_ts(bs["end_date"])
        bs["dta"] = 100 * bs["total_liab"] / bs["total_assets"]
        latest_fi = fi[fi["end"] >= d - pd.DateOffset(months=15)].drop_duplicates("ts_code", keep="last")
        m = latest_fi[["ts_code", "end", "debt_to_assets"]].merge(bs[["ts_code", "end", "dta", "avail"]], on=["ts_code", "end"])
        hit = (m["dta"] - m["debt_to_assets"]).abs() < 0.01
        m["now"], m["later"] = hit & (m["avail"] <= d), hit & (m["avail"] > d)
        g = m.groupby("ts_code")[["now", "later"]].any()
        fina_only_later = int((g["later"] & ~g["now"]).sum())
        bad_old = fo.isna() | (fo > d)
        res["dates"][a] = {"pool": len(pool),
                           "old_lake_value_first_published_after_as_of_or_missing": int(bad_old.sum()),
                           "old_lake_value_first_published_after_as_of": int((fo > d).sum()),
                           "current_value_first_published_after_as_of_or_missing": int((fc.isna() | (fc > d)).sum()),
                           "current_fina_rows_available_after_as_of": int((fi["avail"] > d).sum()),
                           "current_fina_debt_to_assets_matches_only_later_balancesheet": fina_only_later,
                           "current_fina_checked": int(len(g)),
                           "old_examples": [{"ticker": t, "end": str(e.date())} for t, e, b in
                                            zip(old["ts_code"], old["end"], bad_old, strict=True) if b][:8]}
        log(f"[restatement] {a}: {res['dates'][a]}")
    out = PILLARS_OUT / "audit" / f"restatement_check_{cfg['rule_version']}_{'_'.join(pd.Timestamp(x).strftime('%Y%m%d') for x in as_ofs)}.json"
    write_json(out, res)
    log(f"[restatement] -> {out}")
    return res


def north_break() -> dict:
    nb = pd.read_parquet(LAKE / "north_bound.parquet", columns=["trade_date", "north_money"])
    nb["trade_date"] = pd.to_datetime(nb["trade_date"])
    b = nb[nb["trade_date"] < pd.Timestamp("2024-08-19")]["north_money"].astype(float)
    a = nb[nb["trade_date"] >= pd.Timestamp("2024-08-19")]["north_money"].astype(float)
    hk = pd.read_parquet(LAKE / "hk_hold.parquet", columns=["trade_date"])
    c = pd.to_datetime(hk["trade_date"]).value_counts().sort_index()
    return {"north_money_abs_median_before": float(b.abs().median()), "north_money_abs_median_after": float(a.abs().median()),
            "hk_hold_last_date": str(c.index.max().date()), "hk_hold_days_after_2024_08_19": int((c.index >= "2024-08-19").sum()),
            "hk_hold_rows_per_day_median": float(c.median())}


def run_audit(as_ofs: list[str], log=print) -> dict:
    res = {"per_as_of": [audit_one(a) for a in as_ofs], "tables": table_ranges(), "bypass": bypass_summary(),
           "gaps": {"margin": margin_gap(), "sw_industry": sw_coverage(as_ofs), "cninfo_time_of_day": cninfo_time_share(),
                    "ann_cache": ann_cache_summary(), "express_yoy_net_profit": express_semantics(),
                    "event_quarterly_counts": event_quarterly_counts(), "northbound": north_break(),
                    "fin_versions": fin_versions()}}
    out = PILLARS_OUT / "audit" / f"audit_{'_'.join(pd.Timestamp(a).strftime('%Y%m%d') for a in as_ofs)}.json"
    write_json(out, res)
    log(f"[audit] -> {out}")
    log(json.dumps(res, ensure_ascii=False, indent=1, default=str)[:20000])
    return res


def markdown_fields(res: dict) -> str:
    """把各 as_of 的字段覆盖率拼成一张表（docs/v2/data_availability.md 用）。"""
    per = res["per_as_of"]
    keys = list(per[0]["fields"].keys())
    head = "| 字段 | 来源表 | PIT 规则 | " + " | ".join(f"{p['as_of']} 覆盖（池 {p['pool_n']}）" for p in per) + " | 备注 |"
    lines = [head, "|" + "---|" * (4 + len(per))]
    for k in keys:
        f0 = per[0]["fields"][k]
        vals = " | ".join(f"{p['fields'][k]['n']}（{p['fields'][k]['share']:.0%}）" if k in p["fields"] else "—" for p in per)
        lines.append(f"| `{k}` | {f0['table']} | {f0['pit']} | {vals} | {f0.get('note', '')} |")
    return "\n".join(lines)


if __name__ == "__main__":  # pragma: no cover
    import sys
    r = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    print(markdown_fields(r))
    _ = np
