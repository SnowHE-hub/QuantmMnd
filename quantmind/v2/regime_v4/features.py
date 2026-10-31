"""quantmind.v2.regime_v4.features — regime-v4 的收盘后特征（预登记 §2.1–§2.3、§2.5）.

组成：
1. v3 的 `market_metrics`（原样调用，不改 v3 数值路径），输入多一个中证全指 000985.CSI（market_ext/index_daily 快照）；
2. 指数特征 `index_metrics`：与 v3 的指数部分逐式相同，但总是用全部指数历史（每日增量时价格只读短窗口，沪深 300 波动的
   750 日分位仍需要长历史）；另加 `sse_ret_1d`、`max_ret_20d_v4`；
3. 广度辅助与集中度 `breadth_extra`：等权 / 中位数日收益、跌:涨、等权指数 10 / 20 日、崩塌日、成交额前 k 占比、沪市市值加权 − 等权；
4. 资金面 `funding_features`：as_of D 用 D 前一交易日的回购利率；政策利率按观测日查表；funding_tight 三值（1 / 0 / NA）；
5. 断点 `break_flags`。
全部只用 as_of 及以前可得的数据；阈值都从 config.yaml 读。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from quantmind.v2 import regime as v3
from quantmind.v2.pillars.common import LAKE, Calendar, price_panel_path, to_ts
from quantmind.v2.regime_v4 import BREAKS_PATH, POLICY_PATH, load_yaml
from quantmind.v2.regime_v4.ext_data import load_series


# ---------------------------------------------------------------- 数据源
class V4Source(v3.MarketSource):
    """v3 的 MarketSource + 中证全指（market_ext）。index_start：指数读取起点（缺省 = start）；
    每日增量时 start 设为短窗口（价格 / 跌停 / 两融），指数仍从 index_start 读。"""

    def __init__(self, lake=LAKE, start=None, index_start=None, ext_root=None, index_extra: pd.DataFrame | None = None):
        super().__init__(lake, start)
        self.index_start = pd.Timestamp(index_start) if index_start is not None else None
        self.ext_root = ext_root
        self._index_extra = index_extra

    def _ext_index(self) -> pd.DataFrame:
        if self._index_extra is not None:
            return self._index_extra
        x = load_series("index_daily", self.ext_root)
        if x.empty:
            return pd.DataFrame(columns=["ts_code", "trade_date", "close", "amount"])
        self.used["market_ext/index_daily"] = "load_series(index_daily)"
        x = x[["ts_code", "trade_date", "close", "amount"]].copy()
        x["trade_date"] = to_ts(x["trade_date"])
        return x

    def index_daily(self, codes, end) -> pd.DataFrame:
        keep = self.start
        if self.index_start is not None:
            self.start = self.index_start
        try:
            base = super().index_daily(codes, end)
        finally:
            self.start = keep
        lo = self.index_start if self.index_start is not None else (self.start if self.start is not None else pd.Timestamp.min)
        ext = self._ext_index()
        ext = ext[ext["ts_code"].isin(codes) & (ext["trade_date"] <= pd.Timestamp(end)) & (ext["trade_date"] >= lo)]
        out = pd.concat([base, ext], ignore_index=True) if len(ext) else base
        return out.drop_duplicates(["ts_code", "trade_date"], keep="last")


# ---------------------------------------------------------------- 指数特征（全历史）
def index_metrics(close: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """close：交易日 × 指数代码的收盘价。公式与 v3 market_metrics 的指数部分逐式相同。"""
    W = cfg["windows"]
    dates = close.index
    m = pd.DataFrame(index=dates)
    for name, code in cfg["indices"].items():
        c = close[code] if code in close else pd.Series(np.nan, index=dates)
        for k in W["ma"]:
            m[f"{name}_vs_ma{k}"] = c / c.rolling(k, min_periods=k).mean() - 1
        for k in W["ret"]:
            m[f"{name}_ret_{k}d"] = c / c.shift(k) - 1
    m["max_ret_20d"] = m[["hs300_ret_20d", "csi1000_ret_20d"]].max(axis=1, skipna=False)
    r = np.log(close[cfg["indices"]["hs300"]]).diff()
    vol = r.rolling(int(W["vol"]), min_periods=int(W["vol"])).std() * np.sqrt(252)
    m["hs300_vol20_ann"] = vol
    win, mn = int(W["vol_pct_window"]), int(W["vol_pct_min_obs"])
    m["hs300_vol_pct3y"] = vol.rolling(win, min_periods=mn).apply(lambda a: (a <= a[-1]).mean() if np.isfinite(a[-1]) else np.nan, raw=True)
    m["hs300_vol_window_n"] = vol.rolling(win, min_periods=1).count()
    m["max_ret_20d_v4"] = m[["hs300_ret_20d", "csi_all_ret_20d"]].max(axis=1, skipna=False)
    sse = close[cfg["indices"]["sse"]] if cfg["indices"]["sse"] in close else pd.Series(np.nan, index=dates)
    m["sse_ret_1d"] = sse / sse.shift(1) - 1
    return m


def index_close(src: V4Source, cfg: dict, end) -> pd.DataFrame:
    cal = Calendar.load(src.lake)
    ix = src.index_daily(list(cfg["indices"].values()), end)
    dates = cal.between(ix["trade_date"].min(), pd.Timestamp(end))
    return ix.pivot(index="trade_date", columns="ts_code", values="close").reindex(dates)


def index_gaps(close: pd.Series) -> dict:
    """主参照的缺口：首个有值日之后、交易日历上缺失的天数与最长连续缺口（失效条件：> 5 个交易日）。"""
    s = close.loc[close.first_valid_index():] if close.notna().any() else close
    miss = s.isna().to_numpy()
    run = best = 0
    for v in miss:
        run = run + 1 if v else 0
        best = max(best, run)
    return {"first": str(s.index[0].date()) if len(s) else None, "missing_days": int(miss.sum()), "max_gap_td": int(best)}


# ---------------------------------------------------------------- 广度辅助与集中度
def breadth_from_frames(px: pd.DataFrame, mv_prev_sh: pd.DataFrame | None, cfg: dict) -> pd.DataFrame:
    """px：ts_code, trade_date, close, pre_close, vol, amount（一段日期）；mv_prev_sh：ts_code, trade_date, mv_prev（沪市，前一日总市值）。
    返回逐日：n_up, n_down, ew_ret_1d, med_ret_1d, top{k}_amt_share, sh_mvw_ret_1d, sh_ew_ret_1d, top{k}_mv_share_sh。"""
    B = cfg["breadth"]
    x = px[(px["vol"].fillna(0) > 0) & px["close"].notna() & px["pre_close"].notna() & (px["pre_close"] > 0)].copy()
    x["r"] = x["close"] / x["pre_close"] - 1
    x["up"] = (x["close"] > x["pre_close"]).astype(int)
    x["down"] = (x["close"] < x["pre_close"]).astype(int)
    g = x.groupby("trade_date")
    out = pd.DataFrame({"n_up": g["up"].sum(), "n_down": g["down"].sum(), "ew_ret_1d": g["r"].mean(), "med_ret_1d": g["r"].median()})
    amt = x[["trade_date", "amount"]].dropna()
    tot = amt.groupby("trade_date")["amount"].sum()
    srt = amt.sort_values(["trade_date", "amount"], ascending=[True, False], kind="stable")
    for k in B["top_amt"]:
        out[f"top{k}_amt_share"] = srt.groupby("trade_date").head(int(k)).groupby("trade_date")["amount"].sum() / tot
    sh = x[x["ts_code"].str.startswith("6") & x["ts_code"].str.endswith(".SH")]
    out["sh_ew_ret_1d"] = sh.groupby("trade_date")["r"].mean()
    if mv_prev_sh is not None and len(mv_prev_sh):
        j = sh.merge(mv_prev_sh, on=["ts_code", "trade_date"], how="inner")
        j = j[j["mv_prev"] > 0]
        jg = j.assign(w=j["mv_prev"] * j["r"]).groupby("trade_date")
        out["sh_mvw_ret_1d"] = jg["w"].sum() / jg["mv_prev"].sum()
        kk = int(B["top_mv_sh"])
        mv = mv_prev_sh[mv_prev_sh["mv_prev"] > 0]
        ms = mv.sort_values(["trade_date", "mv_prev"], ascending=[True, False], kind="stable")
        out[f"top{kk}_mv_share_sh"] = ms.groupby("trade_date").head(kk).groupby("trade_date")["mv_prev"].sum() / \
            mv.groupby("trade_date")["mv_prev"].sum()
    else:
        out["sh_mvw_ret_1d"] = np.nan
        out[f"top{int(B['top_mv_sh'])}_mv_share_sh"] = np.nan
    return out


def breadth_derived(b: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """从逐日广度派生：跌:涨、等权指数 k 日收益、崩塌日、5 日 3 次、指数掩盖。"""
    B, W = cfg["breadth"], cfg["windows"]
    out = b.copy()
    out["down_up_ratio"] = np.where(b["n_up"] > 0, b["n_down"] / b["n_up"].where(b["n_up"] > 0), np.nan)
    g = 1 + b["ew_ret_1d"]
    for k in W["ew_ret"]:
        # 窗口内 k 个 (1 + r) 的乘积 − 1：只依赖窗口内的值，与读取起点无关（短窗口增量与全量重算逐位相同）；
        # 窗口里有空值 → 空（预登记 §11.12；之前用全程连乘的比值，起点不同时最后一位舍入不同）
        out[f"ew_ret_{k}d"] = g.rolling(int(k), min_periods=int(k)).apply(np.prod, raw=True) - 1
    du, er = out["down_up_ratio"], out["ew_ret_1d"]
    day = (du >= float(B["collapse_down_up_ratio"])) & (er <= float(B["collapse_ew_ret"]))
    out["breadth_collapse_day"] = day.astype(float).where(du.notna() & er.notna())
    n = int(W["collapse_window"])
    cnt = out["breadth_collapse_day"].rolling(n, min_periods=n).sum()
    out["breadth_collapse_3in5"] = (cnt >= int(B["collapse_min_days"])).astype(float).where(cnt.notna())
    out["idx_minus_ew_sh"] = out["sh_mvw_ret_1d"] - out["sh_ew_ret_1d"]
    out["index_masking"] = (out["idx_minus_ew_sh"] >= float(B["index_masking_pp"])).astype(float).where(out["idx_minus_ew_sh"].notna())
    return out


def _db_prev_mv_sh(lake, lo: pd.Timestamp, hi: pd.Timestamp) -> pd.DataFrame:
    """daily_basic 沪市（6 开头 .SH）前一日总市值：每只股票按自己的上一条记录（停牌日不补）。"""
    import pyarrow.dataset as ds
    dset = ds.dataset(str(lake / "daily_basic.parquet"), format="parquet")
    f = (ds.field("trade_date") >= lo - pd.Timedelta(days=20)) & (ds.field("trade_date") <= hi)
    t = dset.to_table(columns=["ts_code", "trade_date", "total_mv"], filter=f).to_pandas()
    t = t[t["ts_code"].str.startswith("6") & t["ts_code"].str.endswith(".SH")]
    t["trade_date"] = to_ts(t["trade_date"])
    t = t.sort_values(["ts_code", "trade_date"]).drop_duplicates(["ts_code", "trade_date"], keep="last")
    t["mv_prev"] = t.groupby("ts_code")["total_mv"].shift(1)
    return t[(t["trade_date"] >= lo) & (t["trade_date"] <= hi)][["ts_code", "trade_date", "mv_prev"]]


def breadth_extra(src: V4Source, dates: pd.DatetimeIndex, cfg: dict, end) -> pd.DataFrame:
    """按年读价格面板（与 v3 同一份面板、同一读取起点）与 daily_basic，逐日汇总。"""
    parts = src._by_year(price_panel_path(), ["ts_code", "trade_date", "close", "pre_close", "vol", "amount"], end, "price_panel")
    src.used["daily_basic"] = str(src.lake / "daily_basic.parquet")
    out = []
    for px in parts:
        if px.empty:
            continue
        lo, hi = px["trade_date"].min(), px["trade_date"].max()
        out.append(breadth_from_frames(px, _db_prev_mv_sh(src.lake, lo, hi), cfg))
    b = pd.concat(out).sort_index() if out else pd.DataFrame()
    b = b[~b.index.duplicated(keep="last")].reindex(dates)
    return breadth_derived(b, cfg)


# ---------------------------------------------------------------- 资金面
def policy_table(path=POLICY_PATH) -> pd.DataFrame:
    rows = load_yaml(path)["rows"]
    t = pd.DataFrame(rows)
    t["effective"] = pd.to_datetime(t["effective"])
    t = t.sort_values("effective").reset_index(drop=True)
    if t["effective"].duplicated().any():
        raise ValueError("policy_rate.yaml: duplicate effective dates")
    bad = [a for a in t["anchor"] if not isinstance(a, str) or a not in ("7D", "ON")]
    if bad:                                     # YAML 1.1 会把未加引号的 ON 读成布尔值
        raise ValueError(f"policy_rate.yaml: anchor must be the string '7D' or 'ON', got {bad[:3]}")
    return t


def policy_on(dates, table: pd.DataFrame) -> pd.DataFrame:
    """每个观测日当天有效的锚与利率（effective ≤ 日期 的最后一行；表起点之前为空）。"""
    d = pd.DatetimeIndex(pd.to_datetime(dates))
    i = np.searchsorted(table["effective"].to_numpy(dtype="datetime64[ns]"), d.to_numpy(dtype="datetime64[ns]"), side="right") - 1
    ok = i >= 0
    anchor = np.where(ok, table["anchor"].to_numpy()[np.maximum(i, 0)], None)
    rate = np.where(ok, table["rate"].to_numpy(dtype=float)[np.maximum(i, 0)], np.nan)
    status = np.where(ok, table["status"].to_numpy()[np.maximum(i, 0)], None)
    return pd.DataFrame({"policy_anchor": anchor, "policy_rate": rate, "policy_status": status}, index=d)


def _consecutive(cond: pd.Series, n: int) -> pd.Series:
    """cond（True/False/NaN）连续 n 个观测都为 True → 1；最近 n 个都可计算但不满足 → 0；否则 NaN。"""
    v = cond.astype(float)
    full = v.rolling(n, min_periods=n).count() == n
    s = v.rolling(n, min_periods=n).sum()
    return pd.Series(np.where(full, (s >= n).astype(float), np.nan), index=cond.index)


def repo_series(cfg: dict, repo: pd.DataFrame | None = None, ext_root=None) -> pd.DataFrame:
    """回购观测日 × {dr001, dr007, gc001}（加权平均利率，%）。"""
    F = cfg["funding"]
    if repo is None:
        repo = load_series("repo_daily", ext_root)
    if repo.empty:
        return pd.DataFrame(columns=list(F["repo_codes"]))
    r = repo.copy()
    r["trade_date"] = to_ts(r["trade_date"])
    inv = {v: k for k, v in F["repo_codes"].items()}
    r = r[r["ts_code"].isin(inv)]
    w = r.pivot_table(index="trade_date", columns="ts_code", values=F["rate_field"], aggfunc="last").rename(columns=inv)
    return w.reindex(columns=list(F["repo_codes"])).sort_index().astype(float)


def funding_obs(rs: pd.DataFrame, cfg: dict, table: pd.DataFrame, cal: Calendar) -> pd.DataFrame:
    """在回购观测日序列上计算利差、跳升、tight / easy（t−k 指前 k 个回购观测日）。"""
    F = cfg["funding"]
    o = rs.copy()
    o = o.join(policy_on(o.index, table))
    is_on = o["policy_anchor"] == "ON"
    o["spread_on"] = (o["dr001"] - o["policy_rate"]).where(is_on)
    o["spread_7d"] = (o["dr007"] - o["policy_rate"]).where(o["policy_anchor"] == "7D")
    o["dr001_jump_1d"] = o["dr001"] - o["dr001"].shift(1)
    o["dr007_jump_3d"] = o["dr007"] - o["dr007"].shift(3)
    o["gc001_minus_dr001"] = o["gc001"] - o["dr001"]
    sp = o["spread_on"]
    s_cond = (sp >= float(F["spread_tight_pp"])).where(sp.notna())
    S = _consecutive(s_cond, int(F["spread_tight_days"]))
    j1 = o["dr001_jump_1d"]
    J1 = (j1 >= float(F["jump_1d_pp"])).astype(float).where(j1.notna())
    j3 = o["dr007_jump_3d"]
    J3 = (j3 >= float(F["jump_3d_pp"])).astype(float).where(j3.notna())
    trio = pd.concat([S, J1, J3], axis=1)
    any1 = (trio == 1).any(axis=1)
    allok = trio.notna().all(axis=1)
    o["funding_S"], o["funding_J1"], o["funding_J3"] = S, J1, J3
    o["funding_tight"] = np.where(any1, 1.0, np.where(allok, 0.0, np.nan))
    e_cond = (sp <= float(F["spread_easy_pp"])).where(sp.notna())
    o["funding_easy"] = _consecutive(e_cond, int(F["spread_easy_days"]))
    n = int(F["variance_floor_window_td"])
    o["spread_on_std60"] = sp.rolling(n, min_periods=n).std()
    o["spread_no_info"] = (o["spread_on_std60"] < float(F["variance_floor_bp"]) / 100).astype(float).where(o["spread_on_std60"].notna())
    o["calendar_spike"] = calendar_spike(o.index, cal, int(F["calendar_spike_last_n"]), int(F["holiday_gap_days"]))
    return o


def calendar_spike(dates, cal: Calendar, last_n: int, gap_days: int) -> np.ndarray:
    """观测日是（SSE 日历上）月末最后 last_n 个交易日，或节前（下一交易日相隔 > gap_days 个自然日）最后 last_n 个交易日 → 1。"""
    days = cal.days
    s = pd.Series(days, index=days)
    nxt = s.shift(-1)
    month_rank = s.groupby([days.year, days.month]).cumcount(ascending=False)       # 0 = 当月最后一个交易日
    pre_hol = ((nxt - s).dt.days > gap_days).to_numpy()
    # 节前最后 last_n 个交易日：本日或之后 last_n−1 个交易日内存在 pre_hol
    ph = pd.Series(pre_hol, index=days)
    near = ph[::-1].rolling(last_n, min_periods=1).max()[::-1].astype(bool)
    flag = (month_rank < last_n) | near
    d = pd.DatetimeIndex(pd.to_datetime(dates))
    return np.where(d.isin(days), flag.astype(float).reindex(d, fill_value=0.0).to_numpy(dtype=float), 0.0)


FUNDING_COLS = ["dr001", "dr007", "gc001", "policy_anchor", "policy_rate", "policy_status", "spread_on", "spread_7d",
                "dr001_jump_1d", "dr007_jump_3d", "gc001_minus_dr001", "funding_S", "funding_J1", "funding_J3",
                "funding_tight", "funding_easy", "spread_on_std60", "spread_no_info", "calendar_spike"]


def funding_features(dates: pd.DatetimeIndex, cfg: dict, cal: Calendar, repo: pd.DataFrame | None = None,
                     table: pd.DataFrame | None = None, ext_root=None, shibor: pd.DataFrame | None = None) -> pd.DataFrame:
    """as_of D 的资金面 = D 前 lag 个交易日（SSE 日历）那天的回购观测；那天没有观测则为空（不向前补）。"""
    table = policy_table() if table is None else table
    rs = repo_series(cfg, repo, ext_root)
    lag = int(cfg["funding"]["lag_trading_days"])
    i = np.searchsorted(cal.days.to_numpy(dtype="datetime64[ns]"), pd.DatetimeIndex(dates).to_numpy(dtype="datetime64[ns]"),
                        side="left") - lag
    obs_day = pd.DatetimeIndex(np.where(i >= 0, cal.days.to_numpy(dtype="datetime64[ns]")[np.maximum(i, 0)],
                                        np.datetime64("NaT")))          # 日历起点之前：空
    out = pd.DataFrame(index=dates)
    out["funding_obs_date"] = obs_day
    if rs.empty:
        for c in FUNDING_COLS:
            out[c] = np.nan
        return out
    o = funding_obs(rs, cfg, table, cal)
    o = o[o.index <= dates.max()]
    take = o.reindex(obs_day)
    for c in FUNDING_COLS:
        out[c] = take[c].to_numpy()
    sh = load_series("shibor", ext_root) if shibor is None else shibor
    if len(sh):
        sh = sh.assign(date=to_ts(sh["date"])).set_index("date").sort_index()
        out["shibor_on"] = sh["on"].reindex(obs_day).to_numpy(dtype=float)
        out["shibor_1w"] = sh["1w"].reindex(obs_day).to_numpy(dtype=float)
    else:
        out["shibor_on"] = out["shibor_1w"] = np.nan
    return out


# ---------------------------------------------------------------- 断点
def break_flags(dates: pd.DatetimeIndex, funding_tight: pd.Series, anchor: pd.Series, path=BREAKS_PATH) -> pd.DataFrame:
    spec = load_yaml(path)
    out = pd.DataFrame(index=dates)
    for f in spec["flags"]:
        out[f["flag"]] = (dates >= pd.Timestamp(f["from"])).astype(int)
    reb = [pd.Timestamp(x["date"] if isinstance(x, dict) else x) for x in (spec.get("rebalance_dates") or [])]
    out["idx_rebalance"] = dates.isin(reb).astype(float) if reb else np.nan
    out["funding_na"] = funding_tight.isna().astype(int).to_numpy()
    out["policy_anchor_break"] = (anchor.astype(str) != anchor.astype(str).shift(1)).astype(int).to_numpy() * anchor.notna().to_numpy()
    if len(out):
        out.iloc[0, out.columns.get_loc("policy_anchor_break")] = 0
    return out


# ---------------------------------------------------------------- 合成
def assemble(m3: pd.DataFrame, idx: pd.DataFrame, br: pd.DataFrame, fund: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """v3 指标（价格类） + 全历史指数指标（覆盖 v3 同名列） + 广度辅助 + 资金面 + 断点。"""
    m = m3.copy()
    idx = idx.reindex(m.index)
    for c in idx.columns:
        m[c] = idx[c]
    for c in br.columns:
        m[c] = br[c].reindex(m.index)
    for c in fund.columns:
        m[c] = fund[c].reindex(m.index)
    bf = break_flags(m.index, m["funding_tight"], m["policy_anchor"])
    for c in bf.columns:
        m[c] = bf[c]
    return m


def metrics_v4(end, cfg: dict, src: V4Source | None = None) -> tuple[pd.DataFrame, V4Source]:
    """配置 data.start（或 src.start）起到 end 的 v4 收盘后特征。"""
    end = pd.Timestamp(end)
    src = src or V4Source(start=cfg["data"]["start"])
    if src.start is None:
        src.start = pd.Timestamp(cfg["data"]["start"])
    cal = Calendar.load(src.lake)
    # v3 的 market_metrics：指数与价格同一读取起点（每日增量时是短窗口，行 = 短窗口的交易日）；
    # 它算出的指数列随后被全历史的 index_metrics 覆盖（沪深 300 波动的 750 日分位需要长历史）
    src.index_start = src.start
    m3 = v3.market_metrics(end, src, cfg)
    src.index_start = pd.Timestamp(cfg["data"]["start"])
    idx = index_metrics(index_close(src, cfg, end), cfg)
    br = breadth_extra(src, m3.index, cfg, end)
    fund = funding_features(m3.index, cfg, cal, ext_root=src.ext_root)
    src.used["market_ext/repo_daily"] = "load_series(repo_daily)"
    return assemble(m3, idx, br, fund, cfg), src
