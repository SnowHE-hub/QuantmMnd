"""M1：预登记冻结之后才算的已知量。结果不能反过来改预登记.

子命令：
  ic5    ENS20 5 日 IC 的正式口径，并把红队近似口径逐步换回来，说明差异从哪来；写 docs/v2/prereg/M1_5d_ic_check.json
  attrib 100 万档纸面账户 7 日回撤的归因和数据核对（--end 2026-11-05 固定窗口）；写 docs/v2/prereg/M1_paper_1e6_attribution.json

只读。不算任何 20 日、63 日前瞻标签。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from quantmind.v2.forward import ens_eval as E

ROOT = E.DEFAULT_ROOT
REPO = Path(__file__).resolve().parents[2]
OUT = REPO / "docs/v2/prereg"
LEDGER = ROOT / "data/line_a_v2/ledger"


def _pct_rank(x: float, a: np.ndarray) -> float:
    return float((a <= x).mean())


def cmd_ic5() -> None:
    from quantmind.line_a import api_analytics as A
    cal = E.load_calendar(ROOT)
    end = pd.Timestamp("2026-11-05")                       # 与红队同一截止日；11-06 另算
    grid = [d for d in E.forward_grid(cal, "2026-10-14")[:8] if E.due(d, 5, cal) <= E.panel_end(ROOT)]
    runs = sorted(pd.Timestamp(p.name) for p in (ROOT / "data/line_a_v2/runs").iterdir() if p.is_dir() and p.name[:2] == "20")
    days = [d for d in runs if d in cal and E.due(d, 5, cal) <= E.panel_end(ROOT)]
    labels = E.forward_labels(ROOT, days, 5, cal)
    rows = []
    for d in days:
        day = E.read_day(ROOT, d, "ens_20d", "ridge_20d")
        s = E.week_stats(day, labels[d]) if day is not None else None
        if s:
            rows.append({"as_of": d, "due": E.due(d, 5, cal), "weekly": d in grid, "ic_ens": s["ic_ens"], "ic_ridge": s["ic_ridge"], "n": s["n"]})
    t = pd.DataFrame(rows).set_index("as_of")
    api = pd.DataFrame(A.forward_ic(5, "ens_20d")["rows"])
    api = api[api["ic"].notna()].assign(as_of=lambda x: pd.to_datetime(x["as_of"])).set_index("as_of")
    weekly_set = set(grid)
    to = t[t["due"] <= end]                                 # 截止 11-05，和红队可比
    ap = api[pd.to_datetime(api["exit_date"]) <= end]
    v = {"红队口径复现：运行日、T+1 开盘入场、研究池、可成交": (float(ap["ic"].mean()), len(ap)),
         "换入场：运行日、信号日收盘 → 第 5 日收盘、top1500（T-030 标签和行定义）": (float(to["ic_ens"].mean()), len(to)),
         "换频率：周频点、T+1 开盘入场": (float(ap.loc[ap.index.isin(weekly_set), "ic"].mean()), int(ap.index.isin(weekly_set).sum())),
         "正式口径：周频点、T-030 标签和行定义": (float(to.loc[to["weekly"], "ic_ens"].mean()), int(to["weekly"].sum()))}
    hist = pd.read_csv(OUT / "M1_history_20d.csv", parse_dates=["as_of"]).set_index("as_of")
    h5 = hist["ic_ens_5d"].dropna().to_numpy()
    wk = to[to["weekly"]]
    n = len(wk)
    roll = np.convolve(h5, np.ones(n) / n, "valid")
    formal = float(wk["ic_ens"].mean())
    res = {"note": "冻结之后才计算；只报告，不进入判定", "cut_off": str(end.date()),
           "variants": {k: {"mean_ic": a, "n_dates": b} for k, (a, b) in v.items()},
           "formal_rows": [{"as_of": str(i.date()), "ic_ens": float(r.ic_ens), "ic_ridge": float(r.ic_ridge), "n": int(r.n)} for i, r in wk.iterrows()],
           "formal_ridge_mean": float(wk["ic_ridge"].mean()),
           "research_5d": {"mean": float(h5.mean()), "sd_week": float(h5.std(ddof=1)), "acf1": float(pd.Series(h5).autocorr(1)),
                           "n_weeks": len(h5), "rolling_n": n, "rolling_mean_sd": float(roll.std(ddof=1)),
                           "rolling_q01": float(np.quantile(roll, .01)), "rolling_q05": float(np.quantile(roll, .05)),
                           "rolling_min": float(roll.min()), "share_rolling_le_formal": _pct_rank(formal, roll)},
           "research_20d_mean_not_comparable": float(hist["ic_ens"].mean()),
           "with_data_to_panel_end": {"panel_end": str(E.panel_end(ROOT).date()), "daily_mean": float(t["ic_ens"].mean()), "daily_n": len(t),
                                      "api_daily_mean": float(api["ic"].mean()), "api_daily_n": len(api)}}
    (OUT / "M1_5d_ic_check.json").write_text(json.dumps(res, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=1))


def cmd_attrib(end: str | None = None) -> None:
    import pyarrow.dataset as pds
    d = LEDGER / "formal_aum_1e6"
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    daily = pd.read_parquet(d / "daily.parquet")
    daily["date"] = pd.to_datetime(daily["date"])
    pos = pd.read_parquet(d / "positions.parquet")
    pos["date"] = pd.to_datetime(pos["date"])
    trades = pd.read_parquet(d / "trades.parquet")
    trades["date"] = pd.to_datetime(trades["date"])
    rej = pd.read_parquet(d / "rejects.parquet")
    if end:                                             # 账本每天更新；归因固定在 11-05 窗口，才能复现材料里的数
        daily = daily[daily["date"] <= pd.Timestamp(end)].reset_index(drop=True)
        pos, trades = pos[pos["date"] <= pd.Timestamp(end)], trades[trades["date"] <= pd.Timestamp(end)]
        meta["summary"] |= {"total_ret": float(daily["equity"].iloc[-1] / meta["aum"] - 1), "max_drawdown": float(daily["drawdown"].min())}
    start, stop = daily["date"].min(), daily["date"].max()
    tick = sorted(pos["ticker"].unique())
    panel = E.panel_path(ROOT)
    t = pds.dataset(panel).to_table(columns=["ts_code", "trade_date", "open", "high", "low", "close", "pre_close", "pct_chg", "vol", "amount", "adj_factor", "adj_close"],
                                    filter=(pds.field("trade_date") >= start - pd.Timedelta(days=40)) & (pds.field("trade_date") <= stop)).to_pandas()
    t["trade_date"] = pd.to_datetime(t["trade_date"]).dt.normalize()
    close = t.pivot(index="trade_date", columns="ts_code", values="close")
    adjc = t.pivot(index="trade_date", columns="ts_code", values="adj_close")
    ret = adjc.pct_change(fill_method=None)
    # 账本数据核对：持仓价 = 面板收盘；面板日收益 = 官方涨跌幅；复权因子窗口内是否变化
    px_col = "close" if "close" in pos else ("price" if "price" in pos else None)
    chk = {}
    if px_col:
        m = pos.merge(t[["trade_date", "ts_code", "close"]].rename(columns={"trade_date": "date", "ts_code": "ticker", "close": "px"}), on=["date", "ticker"], how="left")
        chk["position_price_vs_panel_max_abs"] = float((m[px_col] - m["px"]).abs().max())
        chk["position_rows_without_panel_price"] = int(m["px"].isna().sum())
    h = t[t["ts_code"].isin(tick) & (t["trade_date"] >= start)].copy()
    h["r"] = h["close"] / h["pre_close"] - 1
    chk["close_over_preclose_vs_pct_chg_max_abs_pct"] = float((h["r"] * 100 - h["pct_chg"]).abs().max())
    h = h.sort_values(["ts_code", "trade_date"])
    chk["adj_factor_changes_in_window"] = h.groupby("ts_code")["adj_factor"].nunique().gt(1).pipe(lambda s: sorted(s[s].index))
    chk["held_names_max_abs_daily_move"] = float(h["r"].abs().max())
    # 等权池核对：10-28 的 top1500，等权，日度再平衡近似
    day0 = E.read_day(ROOT, start, "ens_20d", "ridge_20d")
    pool = day0.index[day0["top1500"]]
    rp = ret[ret.columns.intersection(pool)].loc[start:]
    rows = []
    for x in daily.itertuples():
        r = rp.loc[x.date] if x.date in rp.index else None
        rows.append({"date": str(x.date.date()), "equity": float(x.equity), "cash": float(x.cash), "n_pos": int(x.n_pos), "ret": float(x.daily_ret),
                     "drawdown": float(x.drawdown), "bench_pool_cum": float(x.bench_pool_ew), "hs300_cum": float(x.bench_hs300),
                     "pool_mean_today": None if r is None else float(r.mean()), "pool_median_today": None if r is None else float(r.median())})
    # 个股贡献
    pos = pos.sort_values(["ticker", "date"])
    val = pos.pivot(index="date", columns="ticker", values="value").fillna(0.0)
    eq = daily.set_index("date")["equity"]
    first = trades.groupby("ticker").agg(cost=("gross", "sum"), buy_date=("date", "min"), buy_px=("price", "mean"))
    last = pos[pos["date"] == stop].set_index("ticker")
    trough = daily.loc[daily["drawdown"].idxmin(), "date"]
    sb_fs = sorted((ROOT / "data/lake").glob("stock_basic_full_merged_2*.parquet"))
    sb = pd.read_parquet(sb_fs[-1])
    sb = sb.drop_duplicates("ts_code", keep="last").set_index("ts_code")
    ind_col = "industry" if "industry" in sb else None
    rows2 = []
    for k in first.index:
        cost = float(first.at[k, "cost"])
        v_t = float(val.at[trough, k]) if k in val and trough in val.index else 0.0
        v_e = float(last.at[k, "value"]) if k in last.index else 0.0
        rows2.append({"ticker": k, "name": str(sb.at[k, "name"]) if k in sb.index else "", "industry": str(sb.at[k, ind_col]) if ind_col and k in sb.index else "",
                      "board": "CHINEXT" if k.startswith(("300", "301")) else "STAR" if k.startswith("688") else "BSE" if k.endswith(".BJ") else "MAIN",
                      "cost": cost, "weight": cost / 1e6, "pnl_to_trough": v_t - cost, "pnl_to_end": v_e - cost, "ret_to_trough": v_t / cost - 1, "ret_to_end": v_e / cost - 1})
    p = pd.DataFrame(rows2).sort_values("pnl_to_trough")
    by_ind = p.groupby("industry").agg(n=("ticker", "size"), weight=("weight", "sum"), pnl_to_trough=("pnl_to_trough", "sum"), pnl_to_end=("pnl_to_end", "sum")).sort_values("pnl_to_trough")
    by_board = p.groupby("board").agg(n=("ticker", "size"), weight=("weight", "sum"), pnl_to_trough=("pnl_to_trough", "sum"), pnl_to_end=("pnl_to_end", "sum"))
    # 持仓相对池的风格：市值、过去 20 日涨幅
    all_mv = pd.read_parquet(ROOT / "data/lake/daily_basic.parquet", columns=["ts_code", "trade_date", "circ_mv"],
                             filters=[("trade_date", "==", start)])
    mc = {}
    if len(all_mv):
        sm = all_mv.set_index("ts_code")["circ_mv"]
        mc = {"held_median_circ_mv_yi": float(sm.reindex(tick).median() / 1e4), "pool_median_circ_mv_yi": float(sm.reindex(pool).median() / 1e4)}
    pre = adjc.loc[:start]
    mom = (pre.iloc[-1] / pre.iloc[-21] - 1) if len(pre) > 20 else pd.Series(dtype=float)
    style = {"held_mean_ret_20d_before": float(mom.reindex(tick).mean()), "pool_mean_ret_20d_before": float(mom.reindex(pool).mean())}
    w_ret = ret.loc[start:].iloc[1:]
    cum_h = (1 + w_ret[w_ret.columns.intersection(tick)]).prod() - 1
    # 暴露：对等权池的 beta（持仓部分，日收益）；进场跳空；行业配置与选股
    held_day = (pos.groupby("date")["day_pnl"].sum() / pos.groupby("date")["value"].sum().shift(1)).dropna()   # 成交日之后的 5 个日收益
    x = rp.mean(axis=1).reindex(held_day.index)
    y = held_day
    beta = float(np.polyfit(x, y, 1)[0]) if len(x) > 2 else None
    d1 = daily["date"].iloc[1]
    op = t[t["trade_date"] == d1].set_index("ts_code")
    gap = (op["open"] / op["pre_close"] - 1)
    intraday = (op["close"] / op["open"] - 1)
    entry = {"date": str(d1.date()), "held_gap": float(gap.reindex(tick).mean()), "pool_gap": float(gap.reindex(pool).mean()),
             "held_open_to_close": float(intraday.reindex(tick).mean()), "pool_open_to_close": float(intraday.reindex(pool).mean())}
    px_win = t[t["trade_date"].isin([d1, trough, stop])]
    o1 = px_win[px_win["trade_date"] == d1].set_index("ts_code")
    def wret(when):
        c = px_win[px_win["trade_date"] == when].set_index("ts_code")
        return (c["adj_close"] / (o1["open"] * o1["adj_close"] / o1["close"])).dropna() - 1
    inds = sb[ind_col] if ind_col else pd.Series(dtype=str)
    w_port = p.set_index("ticker")["weight"]
    invested = float(w_port.sum())
    br = {}
    for tag, when in (("to_trough", trough), ("to_end", stop)):
        r = wret(when)
        rpool = r.reindex(pool).dropna()
        g = pd.DataFrame({"r": rpool, "ind": inds.reindex(rpool.index)}).dropna()
        ind_ret, ind_w = g.groupby("ind")["r"].mean(), g.groupby("ind").size() / len(g)
        pw = (w_port / invested).groupby(inds.reindex(w_port.index)).sum()
        port_ind = (r.reindex(w_port.index) * w_port / invested).groupby(inds.reindex(w_port.index)).sum() / pw
        all_ind = ind_w.index.union(pw.index)
        alloc = ((pw.reindex(all_ind).fillna(0) - ind_w.reindex(all_ind).fillna(0)) * (ind_ret.reindex(all_ind).fillna(0) - g["r"].mean())).sum()
        sel = (pw * (port_ind - ind_ret.reindex(pw.index).fillna(g["r"].mean()))).sum()
        br[tag] = {"pool_ret_from_entry_open": float(g["r"].mean()), "held_ret_from_entry_open": float((r.reindex(w_port.index) * w_port / invested).sum()),
                   "allocation": float(alloc), "selection": float(sel)}
    tech = ["元器件", "半导体", "通信设备", "IT设备"]
    r_full = wret(trough)
    g0 = pd.DataFrame({"r": r_full.reindex(pool), "ind": inds.reindex(pool)}).dropna()
    exposure = {"pool_weight_tech_cluster": float(g0["ind"].isin(tech).mean()), "held_weight_tech_cluster_of_invested": float(p.loc[p["industry"].isin(tech), "weight"].sum() / invested),
                "pool_tech_ret_to_trough": float(g0.loc[g0["ind"].isin(tech), "r"].mean()), "pool_other_ret_to_trough": float(g0.loc[~g0["ind"].isin(tech), "r"].mean())}
    raw = t.pivot(index="trade_date", columns="ts_code", values="close").loc[:start]
    chk["held_prior20_from_raw_close"] = float((raw.iloc[-1] / raw.iloc[-21] - 1).reindex(tick).mean())
    chk["prior20_window"] = [str(raw.index[-21].date()), str(raw.index[-1].date())]
    pdc = t[(t["trade_date"] > raw.index[-21]) & (t["trade_date"] <= start)]
    chk["held_prior20_from_pct_chg"] = float(pdc[pdc["ts_code"].isin(tick)].groupby("ts_code")["pct_chg"].apply(lambda v: (1 + v / 100).prod() - 1).mean())
    res = {"beta_vs_pool_held_daily": beta, "beta_n_daily_returns": len(x), "entry_day": entry, "brinson": br, "tech_cluster": exposure, "meta": {"account": meta["account"], "start": str(start.date()), "end": str(stop.date()), "total_ret": meta["summary"]["total_ret"],
                    "max_drawdown": meta["summary"]["max_drawdown"], "trough": str(trough.date()), "n_trades": meta["summary"]["n_trades"], "n_rejects": meta["summary"]["n_rejects"]},
           "data_checks": chk, "daily": rows, "worst": p.head(10).round(4).to_dict("records"), "best": p.tail(5).round(4).to_dict("records"),
           "by_industry": by_ind.round(4).reset_index().to_dict("records"), "by_board": by_board.round(4).reset_index().to_dict("records"),
           "concentration": {"n": len(p), "top5_weight": float(p["weight"].nlargest(5).sum()), "top3_industry_weight": float(by_ind["weight"].nlargest(3).sum()),
                             "share_of_trough_pnl_by_worst5": float(p["pnl_to_trough"].nsmallest(5).sum() / p["pnl_to_trough"].sum())},
           "style": style | mc, "held_mean_ret_window": float(cum_h.mean()), "pool_mean_ret_window": float(((1 + rp.iloc[1:]).prod() - 1).mean()),
           "rejects": rej.head(5).astype(str).to_dict("records")}
    (OUT / "M1_paper_1e6_attribution.json").write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str) + "\n", encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=0, default=str)[:7000])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["ic5", "attrib"])
    ap.add_argument("--end", default=None, help="attrib：把账本截到这一天")
    a = ap.parse_args()
    cmd_ic5() if a.cmd == "ic5" else cmd_attrib(a.end)


if __name__ == "__main__":
    main()
