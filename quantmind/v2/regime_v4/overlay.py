"""quantmind.v2.regime_v4.overlay — D' 盘前叠加层（外盘、汇率、一级市场；预登记 §2.4）.

D = A 股交易日（收盘标签所在日），D' = D 之后的下一个 A 股交易日。叠加层只影响 D' 的叠加标签，不改 D 的收盘标签。
时点：
- 外盘 / 汇率取交易日在 [D, D' 前一个自然日] 之内的时段；收益 = 窗口内最后一个时段收盘 / 窗口之前最后一个时段收盘 − 1
  （只有一个时段时就是那一天的收益；D' 之前有多个时段时是累计）；窗口里没有时段（外盘休市）→ 空；
- 每个时段的 avail_ts = 当地收盘 + 30 分钟（换成北京时间），必须 ≤ D' 09:15；
- live 模式另要求：拉取时刻 fetched_at ≥ avail_ts、≥ 当日北京时间 05:30、≤ D' 09:15（盘前拿不到的不算）；
- backfilled 模式（历史回填）：fetched_at 是事后时刻，不检查，整行标 backfilled = True，只作描述。
- 一级市场：上市日（issue_date）在 D 及以前 20 个交易日内的新股；new_share 是事先公布的发行日程，live 模式同样要求 fetched_at ≤ D' 09:15。
确认之前，ext_shock / supply_pressure / risk_appetite_low / overlay_state 一律"待验证"，不进任何线上决策。
"""
from __future__ import annotations

from datetime import time as dtime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from quantmind.v2.pillars.common import Calendar, to_ts
from quantmind.v2.regime_v4.ext_data import BJ, EXT_EARLIEST_BJ, load_series

PENDING = "待验证"


def _hm(s: str) -> dtime:
    h, m = (int(x) for x in s.split(":"))
    return dtime(h, m)


def session_avail(trade_date: pd.Series, code: str, cfg: dict) -> pd.Series:
    """每个时段的可得时刻（北京时间）= 当地收盘 + avail_delay_minutes。"""
    oc = cfg["overlay"]
    ct = oc["close_time"][code]
    tz = ZoneInfo(ct["tz"])
    t = _hm(ct["time"])
    delay = pd.Timedelta(minutes=int(oc["avail_delay_minutes"]))
    vals = [pd.Timestamp.combine(d.date(), t).tz_localize(tz).tz_convert(BJ) + delay if pd.notna(d) else pd.NaT
            for d in pd.to_datetime(trade_date)]
    return pd.Series(vals, index=trade_date.index)


def cutoff_bj(d_next: pd.Timestamp, cfg: dict) -> pd.Timestamp:
    return pd.Timestamp.combine(pd.Timestamp(d_next).date(), _hm(cfg["overlay"]["decision_cutoff_bj"])).tz_localize(BJ)


def _live_ok(df: pd.DataFrame, cut: pd.Timestamp) -> pd.Series:
    f = pd.to_datetime(df["fetched_at"], utc=True).dt.tz_convert(BJ)
    earliest = _hm(EXT_EARLIEST_BJ)
    after_0530 = f.map(lambda x: (x.hour, x.minute) >= (earliest.hour, earliest.minute))
    return (f >= df["avail_ts"]) & after_0530 & (f <= cut)


def window_ret(df: pd.DataFrame, value: str, d: pd.Timestamp, d_next: pd.Timestamp, cut: pd.Timestamp, live: bool) -> dict:
    """df：一个代码的时段记录（trade_date, value, avail_ts, fetched_at）。返回窗口收益与用到的时段。"""
    lo, hi = pd.Timestamp(d), pd.Timestamp(d_next) - pd.Timedelta(days=1)
    x = df[df["avail_ts"] <= cut]
    if live:
        x = x[_live_ok(x, cut)]
    x = x.sort_values("trade_date")
    win = x[(x["trade_date"] >= lo) & (x["trade_date"] <= hi)]
    before = x[x["trade_date"] < lo]
    if win.empty or before.empty or not np.isfinite(win[value].iloc[-1]) or not np.isfinite(before[value].iloc[-1]):
        return {"ret": np.nan, "session": None, "avail_ts": None, "n_sessions": int(len(win))}
    return {"ret": float(win[value].iloc[-1] / before[value].iloc[-1] - 1), "session": str(win["trade_date"].iloc[-1].date()),
            "avail_ts": win["avail_ts"].iloc[-1].isoformat(), "n_sessions": int(len(win))}


def prep_global(cfg: dict, ext_root=None, glob: pd.DataFrame | None = None, fx: pd.DataFrame | None = None) -> dict[str, pd.DataFrame]:
    """每个外盘代码 / 汇率：trade_date, value（收盘；汇率取 bid/ask 收盘中间价）, avail_ts, fetched_at。"""
    oc = cfg["overlay"]
    glob = load_series("index_global", ext_root) if glob is None else glob
    fx = load_series("fx_daily", ext_root) if fx is None else fx
    out = {}
    for code in oc["global_codes"].values():
        g = glob[glob["ts_code"] == code].copy() if len(glob) else pd.DataFrame(columns=["trade_date", "close", "fetched_at"])
        g["trade_date"] = to_ts(g["trade_date"])
        g["value"] = g["close"].astype(float)
        g["avail_ts"] = session_avail(g["trade_date"], code, cfg)
        out[code] = g[["trade_date", "value", "avail_ts", "fetched_at"]]
    c = oc["fx_code"]
    f = fx[fx["ts_code"] == c].copy() if len(fx) else pd.DataFrame(columns=["trade_date", "bid_close", "ask_close", "fetched_at"])
    f["trade_date"] = to_ts(f["trade_date"])
    f["value"] = (f["bid_close"].astype(float) + f["ask_close"].astype(float)) / 2
    f["avail_ts"] = session_avail(f["trade_date"], c, cfg)
    out[c] = f[["trade_date", "value", "avail_ts", "fetched_at"]]
    return out


def ipo_features(d: pd.Timestamp, cut: pd.Timestamp, cfg: dict, cal: Calendar, ipo: pd.DataFrame, first_close: pd.Series,
                 amount_yi: pd.Series, live: bool) -> dict:
    """ipo：new_share 记录；first_close：ts_code → 上市首日收盘（价格面板）；amount_yi：交易日 → 全市场成交额（亿）。"""
    oc = cfg["overlay"]
    n = int(oc["ipo_window_td"])
    lo = cal.shift(d, -(n - 1))
    x = ipo.copy()
    if live and len(x):
        x = x[pd.to_datetime(x["fetched_at"], utc=True).dt.tz_convert(BJ) <= cut]
    if len(x):
        x["issue"] = to_ts(x["issue_date"])
        x = x[(x["issue"] >= lo) & (x["issue"] <= d)]
    am = amount_yi.loc[lo:d]
    tot = float(am.sum()) if am.notna().all() and len(am) == n else np.nan
    raise_yi = float(x["funds"].astype(float).sum()) if len(x) else 0.0
    if len(x) and x["funds"].isna().any():
        raise_yi = np.nan
    fd = []
    for _, r in x.iterrows():
        c = first_close.get(r["ts_code"], np.nan)
        p = float(r["price"]) if pd.notna(r["price"]) else np.nan
        fd.append(c / p - 1 if np.isfinite(c) and np.isfinite(p) and p > 0 else np.nan)
    fd = np.array(fd, dtype=float)
    med = float(np.nanmedian(fd)) if np.isfinite(fd).any() else np.nan
    heat = raise_yi / tot if np.isfinite(raise_yi) and np.isfinite(tot) and tot > 0 else np.nan
    return {"ipo_count_20d": int(len(x)), "ipo_raise_20d_yi": raise_yi, "ipo_heat": heat,
            "ipo_first_day_n": int(np.isfinite(fd).sum()), "ipo_first_day_ret_med_20d": med,
            "supply_pressure": float(heat >= float(oc["supply_pressure_heat"])) if np.isfinite(heat) else np.nan,
            "risk_appetite_low": float(med <= float(oc["risk_appetite_low_med"])) if np.isfinite(med) else np.nan}


def overlay_row(d, labels: pd.DataFrame, cfg: dict, cal: Calendar, series: dict[str, pd.DataFrame], ipo: pd.DataFrame,
                first_close: pd.Series, live: bool) -> dict:
    d = pd.Timestamp(d)
    d_next = cal.shift(d, 1)
    cut = cutoff_bj(d_next, cfg)
    oc = cfg["overlay"]
    row = {"as_of": d, "decision_date": d_next, "cutoff_bj": cut.isoformat(), "backfilled": not live}
    for name, code in oc["global_codes"].items():
        w = window_ret(series[code], "value", d, d_next, cut, live)
        row[f"ext_{name}_ret"] = w["ret"]
        row[f"ext_{name}_session"] = w["session"]
        row[f"ext_{name}_avail_ts"] = w["avail_ts"]
    w = window_ret(series[oc["fx_code"]], "value", d, d_next, cut, live)
    row["fx_cnh_chg"], row["fx_cnh_session"], row["fx_cnh_avail_ts"] = w["ret"], w["session"], w["avail_ts"]
    trig = []
    for v, thr, op in ((row["ext_a50_ret"], oc["shock_a50_ret"], "le"), (row["ext_spx_ret"], oc["shock_spx_ret"], "le"),
                       (row["fx_cnh_chg"], oc["shock_cnh_chg"], "ge")):
        if np.isfinite(v):
            trig.append(v <= float(thr) if op == "le" else v >= float(thr))
    row["ext_shock"] = float(any(trig)) if trig else np.nan
    row["ext_shock_n_inputs"] = len(trig)
    row.update(ipo_features(d, cut, cfg, cal, ipo, first_close, labels["amount_yi"], live))
    st = labels.at[d, "state"] if d in labels.index else None
    row["state_d"] = st
    if st is None:
        row["overlay_state"] = None
    elif row["ext_shock"] == 1:
        row["overlay_state"] = oc["step_toward_defense"][st]
    else:
        row["overlay_state"] = st
    row["offense_blocked_by_supply_if_confirmed"] = bool(st == "offense" and row["supply_pressure"] == 1)
    row["ebb_vetoed_by_risk_appetite_if_confirmed"] = bool(st == "ebb_recovery" and row["risk_appetite_low"] == 1)
    row["status"] = PENDING
    return row


def first_day_closes(codes_dates: pd.DataFrame) -> pd.Series:
    """价格面板里新股上市首日（issue_date）的收盘价；codes_dates：ts_code, issue_date。"""
    import pyarrow.dataset as ds

    from quantmind.v2.pillars.common import price_panel_path
    if codes_dates.empty:
        return pd.Series(dtype=float)
    cd = codes_dates.dropna().copy()
    cd["d"] = to_ts(cd["issue_date"])
    dset = ds.dataset(str(price_panel_path()), format="parquet")
    f = ds.field("ts_code").isin(sorted(cd["ts_code"].unique())) & (ds.field("trade_date") >= cd["d"].min())
    t = dset.to_table(columns=["ts_code", "trade_date", "close"], filter=f).to_pandas()
    t["trade_date"] = to_ts(t["trade_date"])
    j = cd.merge(t, left_on=["ts_code", "d"], right_on=["ts_code", "trade_date"], how="inner")
    return j.drop_duplicates("ts_code").set_index("ts_code")["close"].astype(float)


def build_overlay(dates, labels: pd.DataFrame, cfg: dict, cal: Calendar, live: bool, ext_root=None,
                  series=None, ipo: pd.DataFrame | None = None, first_close: pd.Series | None = None) -> pd.DataFrame:
    """live：每个 D' 先按 fetched_at ≤ D' 09:15 截取快照**再**去重（load_series(as_of_fetch=cutoff)）。
    不能先去重再过滤：截止之后的重拉会在去重时顶掉截止之前的同主键记录，随后又被 live 规则滤掉，补建出来的叠加层就成了空行。
    backfilled：用全部快照（同主键取最晚拉到的），整行标 backfilled。"""
    if live and series is None:
        rows = []
        for d in dates:
            cut = cutoff_bj(cal.shift(pd.Timestamp(d), 1), cfg)
            s = prep_global(cfg, ext_root, glob=load_series("index_global", ext_root, as_of_fetch=cut),
                            fx=load_series("fx_daily", ext_root, as_of_fetch=cut))
            ip = load_series("new_share", ext_root, as_of_fetch=cut) if ipo is None else ipo
            fc = first_close if first_close is not None else \
                first_day_closes(ip[["ts_code", "issue_date"]] if len(ip) else pd.DataFrame())
            rows.append(overlay_row(d, labels, cfg, cal, s, ip, fc, live))
        return pd.DataFrame(rows).set_index("decision_date")
    series = series if series is not None else prep_global(cfg, ext_root)
    ipo = load_series("new_share", ext_root) if ipo is None else ipo
    if first_close is None:
        first_close = first_day_closes(ipo[["ts_code", "issue_date"]] if len(ipo) else pd.DataFrame())
    rows = [overlay_row(d, labels, cfg, cal, series, ipo, first_close, live) for d in dates]
    return pd.DataFrame(rows).set_index("decision_date")
