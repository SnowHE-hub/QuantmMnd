"""六条否决规则的状态矩阵与事件（onset）.

状态定义逐条照抄 quantmind/v2/pillars/events.py（同一阈值、同一可用日规则），在"交易日 × 股票"的网格上逐日算出：
- ST：生效区间 start_date ≤ d ≤ end_date（namechange_full + namechange）；
- 审计非标：27 个月内最近一份年报审计意见非标准（按可用日取当时最新一期）；
- 重大减持：可用日在 (d − 90 天, d] 内有 DE 且 change_ratio ≥ 1% 的记录；
- 解禁：已公告、解禁日在 (d, d + 20 交易日] 内的股数合计 ≥ 5% 当日流通股（float_share 缺失 → 不可判，沿用前一日状态）；
- 立案 / 退市风险：公告可用日起 365 / 180 天内（ann_flags 的 inv_t / dl_t）。
事件 = 状态从假变真的交易日 d0（网格第一天不算）。只读事件表、公告缓存与 daily_basic，不读价格。
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

RULES = ("veto_st", "veto_audit_nonstd", "veto_holder_reduction", "veto_unlock", "veto_investigation", "veto_delisting_risk")


@dataclass
class Grid:
    days: pd.DatetimeIndex
    tickers: list[str]

    def __post_init__(self):
        self.col = {t: j for j, t in enumerate(self.tickers)}
        self._v = self.days.values

    @property
    def shape(self) -> tuple[int, int]:
        return len(self.days), len(self.tickers)

    def first_on_or_after(self, dates) -> np.ndarray:
        """每个日期 → 第一个 ≥ 它的交易日行号（可能等于 n，表示超出网格）。"""
        return np.searchsorted(self._v, pd.to_datetime(pd.Series(dates)).to_numpy(dtype="datetime64[ns]"), side="left")

    def last_on_or_before(self, dates) -> np.ndarray:
        return np.searchsorted(self._v, pd.to_datetime(pd.Series(dates)).to_numpy(dtype="datetime64[ns]"), side="right") - 1

    def cols(self, ts_codes) -> np.ndarray:
        return pd.Series(ts_codes).map(self.col).to_numpy(dtype=float)


def _accumulate(grid: Grid, a: np.ndarray, b: np.ndarray, j: np.ndarray, w: np.ndarray | None = None) -> np.ndarray:
    """区间 [a, b]（行号，含两端）在列 j 上累加 w（缺省 1），返回 (n_days, n_tickers) 的累计矩阵。"""
    n, m = grid.shape
    a = np.asarray(a, dtype=float)
    b = np.asarray(b, dtype=float)
    ok = np.isfinite(j) & np.isfinite(a) & np.isfinite(b) & (b >= a) & (b >= 0) & (a < n)
    a = np.clip(a[ok], 0, n - 1).astype(int)
    b = np.clip(b[ok], 0, n - 1).astype(int)
    jj = j[ok].astype(int)
    ww = np.ones(len(jj)) if w is None else np.asarray(w, dtype=float)[ok]
    diff = np.zeros((n + 1, m))
    np.add.at(diff, (a, jj), ww)
    np.add.at(diff, (b + 1, jj), -ww)
    return np.cumsum(diff, axis=0)[:n]


def state_from_intervals(grid: Grid, df: pd.DataFrame, s_col: str = "s", e_col: str = "e") -> np.ndarray:
    """日历区间 [s, e]（含）→ 状态矩阵（重叠 / 相邻区间自然并成一段）。"""
    if df.empty:
        return np.zeros(grid.shape, dtype=bool)
    a = grid.first_on_or_after(df[s_col])
    b = grid.last_on_or_before(df[e_col])
    return _accumulate(grid, a, b, grid.cols(df["ts_code"])) > 0


def state_from_records(grid: Grid, df: pd.DataFrame, horizon_days: int, avail_col: str = "avail") -> np.ndarray:
    """记录在可用日 avail 起 horizon_days 个自然日内有效（d ∈ [avail, avail + H)）→ 状态矩阵。"""
    if df.empty:
        return np.zeros(grid.shape, dtype=bool)
    av = pd.to_datetime(df[avail_col])
    a = grid.first_on_or_after(av)
    b = grid.first_on_or_after(av + pd.Timedelta(days=horizon_days)) - 1
    return _accumulate(grid, a, b, grid.cols(df["ts_code"])) > 0


def state_audit(grid: Grid, au: pd.DataFrame, fresh_months: int) -> np.ndarray:
    """审计非标状态：每天取"可用日 ≤ d、报告期在 d − fresh_months 内"的年报里报告期最晚的一份（并列取可用日最晚），看它是否非标。"""
    n, m = grid.shape
    out = np.zeros((n, m), dtype=bool)
    x = au.dropna(subset=["avail", "end"]).copy()
    x = x[x["ts_code"].isin(grid.col)]
    x["a"] = grid.first_on_or_after(x["avail"])
    x["fresh_last"] = grid.last_on_or_before(x["end"] + pd.DateOffset(months=fresh_months))
    for t, g in x.groupby("ts_code"):
        if not g["nonstd"].any():
            continue
        j = grid.col[t]
        recs = g.sort_values(["a", "end"]).itertuples()
        cur = None      # (a, end, fresh_last, nonstd)
        segs = []
        for r in recs:
            if cur is not None and r.end >= cur[1]:
                segs.append((cur[0], min(r.a - 1, cur[2]), cur[3]))
                cur = (r.a, r.end, r.fresh_last, bool(r.nonstd))
            elif cur is None:
                cur = (r.a, r.end, r.fresh_last, bool(r.nonstd))
            # r.end < cur.end：晚到的旧报告期，永远不是"最近一份"
        if cur is not None:
            segs.append((cur[0], cur[2], cur[3]))
        for a, b, ns in segs:
            if ns and b >= a and b >= 0 and a < n:
                out[max(a, 0): min(b, n - 1) + 1, j] = True
    return out


def state_unlock(grid: Grid, sf: pd.DataFrame, float_share: np.ndarray, n_td: int, pct: float) -> tuple[np.ndarray, np.ndarray]:
    """解禁状态：返回 (state, known)。同一 (股票, 解禁日, 股份类型) 多版本按可用日取当时最新一版。
    float_share：daily_basic.float_share 宽表（万股），与 grid 对齐。"""
    n, m = grid.shape
    x = sf[sf["ts_code"].isin(grid.col)].copy()
    x["a"] = grid.first_on_or_after(x["avail"])
    # 解禁日在网格之外的记录：searchsorted 会把它们夹到 n，等于把窗口错放到网格最后 20 天；这里显式推到网格外。
    # 调用方的网格要比事件区间末尾多出至少 n_td 个交易日（data.event_grid_days），否则网格末尾 n_td 天内的状态不完整。
    x["f"] = np.where(x["fdate"] > grid.days[-1], n + 10**6, grid.first_on_or_after(x["fdate"]))
    x = x.sort_values(["ts_code", "fdate", "share_type", "avail"], kind="mergesort").reset_index(drop=True)
    key = x["ts_code"].astype(str) + "|" + x["fdate"].astype(str) + "|" + x["share_type"].astype(str)
    nxt = x["a"].shift(-1)
    same_next = key.shift(-1) == key
    ver_end = np.where(same_next, nxt.fillna(n).to_numpy() - 1, n - 1)         # 版本有效到下一版可用的前一天
    a = np.maximum(x["a"].to_numpy(), x["f"].to_numpy() - n_td)
    b = np.minimum(ver_end, x["f"].to_numpy() - 1)
    shares = _accumulate(grid, a, b, grid.cols(x["ts_code"]), x["float_share"].to_numpy(dtype=float))
    fl = float_share * 1e4
    known = np.isfinite(fl) & (fl > 0)
    with np.errstate(invalid="ignore", divide="ignore"):
        ratio = np.where(known, shares / np.where(known, fl, np.nan) * 100.0, np.nan)
    state = known & (ratio >= pct)
    return state, known


def ffill_state(state: np.ndarray, known: np.ndarray) -> np.ndarray:
    """不可判的日子沿用前一个可判日的状态（避免停牌造成的假 onset）。"""
    s = np.where(known, state.astype(float), np.nan)
    s = pd.DataFrame(s).ffill().fillna(0.0).to_numpy()
    return s > 0.5


def onsets(state: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """状态从假变真的 (行号, 列号)；第 0 行不算。"""
    prev = np.zeros_like(state)
    prev[1:] = state[:-1]
    on = state & ~prev
    on[0] = False
    i, j = np.nonzero(on)
    return i, j


def _events_frame(grid: Grid, rule: str, i: np.ndarray, j: np.ndarray) -> pd.DataFrame:
    return pd.DataFrame({"rule": rule, "ts_code": [grid.tickers[c] for c in j], "d0": grid.days[i], "i_grid": i})


def _record_pairs(df: pd.DataFrame, grid: Grid) -> pd.DataFrame:
    """触发记录按 (股票, 可用日) 合并：条数与首条证据。"""
    if df.empty:
        return pd.DataFrame(columns=["ts_code", "avail", "n_records", "evidence"])
    x = df[df["ts_code"].isin(grid.col)]
    g = x.groupby(["ts_code", "avail"])
    out = g.size().rename("n_records").reset_index()
    out["evidence"] = g["evidence"].first().to_numpy() if "evidence" in x.columns else ""
    return out


def compute_states(grid: Grid, tables: dict, float_share: np.ndarray, cfg: dict, const: dict) -> tuple[dict, dict, dict]:
    """六条规则的状态矩阵（解禁为不可判日沿用前值后的状态）、触发记录表、计数。"""
    v = cfg["veto"]
    sd = const["state_days"]
    states, recs, info = {}, {}, {}
    states["veto_st"] = state_from_intervals(grid, tables["st"])
    info["veto_st"] = {"n_intervals": int(len(tables["st"]))}
    au = tables["fina_audit"]
    states["veto_audit_nonstd"] = state_audit(grid, au, int(cfg["events"]["audit_fresh_months"]))
    ns = au[au["nonstd"]].copy()
    ns["evidence"] = "tushare:fina_audit:" + ns["ts_code"] + ":" + ns["end_date"].astype(str) + ":" + ns["ann_date"].astype(str)
    recs["veto_audit_nonstd"] = ns
    info["veto_audit_nonstd"] = {"n_nonstd_records": int(len(ns))}
    hr = tables["holder_reduction"].copy()
    hr["evidence"] = "tushare:stk_holdertrade:" + hr["ts_code"] + ":" + hr["ann_date"].astype(str) + ":" + hr["holder_name"].astype(str)
    states["veto_holder_reduction"] = state_from_records(grid, hr, int(sd["veto_holder_reduction"]))
    recs["veto_holder_reduction"] = hr
    info["veto_holder_reduction"] = {"n_records": int(len(hr)), "n_record_days": int(len(_record_pairs(hr, grid)))}
    su, known = state_unlock(grid, tables["share_float"], float_share, int(sd["veto_unlock_td"]), float(v["unlock_pct_float_20td"]))
    states["veto_unlock"] = ffill_state(su, known)
    info["veto_unlock"] = {"n_share_float_rows": int(len(tables["share_float"])), "unknown_share_grid": float((~known).mean())}
    ann = tables["ann"]
    for rule, flag, days in (("veto_investigation", "inv_t", int(sd["veto_investigation"])),
                             ("veto_delisting_risk", "dl_t", int(sd["veto_delisting_risk"]))):
        x = ann[ann[flag]].copy()
        x["evidence"] = "cninfo:ann:" + x["announcementId"].astype(str)
        states[rule] = state_from_records(grid, x, days)
        recs[rule] = x
        info[rule] = {"n_announcements": int(len(x)), "n_record_days": int(len(_record_pairs(x, grid)))}
    return states, recs, info


def extract_events(grid: Grid, tables: dict, float_share: np.ndarray, cfg: dict, const: dict) -> tuple[pd.DataFrame, dict]:
    """六条规则的 onset 事件表与"全部触发记录"计数。"""
    states, recs, info = compute_states(grid, tables, float_share, cfg, const)
    frames = []
    for rule in RULES:
        i, j = onsets(states[rule])
        f = _events_frame(grid, rule, i, j)
        if rule in recs:
            f = _attach_records(f, _record_pairs(recs[rule], grid))
        info[rule]["n_onsets_grid"] = int(len(f))
        frames.append(f)
    ev = pd.concat(frames, ignore_index=True)
    ev["n_records"] = ev["n_records"].fillna(0).astype(int) if "n_records" in ev.columns else 0
    ev["evidence"] = ev["evidence"].fillna("") if "evidence" in ev.columns else ""
    lo, hi = pd.Timestamp(const["event_first"]), pd.Timestamp(const["event_last"])
    ev = ev[(ev["d0"] >= lo) & (ev["d0"] <= hi)].sort_values(["rule", "d0", "ts_code"]).reset_index(drop=True)
    # 同一股票同一天命中多条规则
    k = ev.groupby(["ts_code", "d0"])["rule"].transform("size")
    ev["multi_rule"] = k > 1
    return ev, info


def _attach_records(f: pd.DataFrame, pairs: pd.DataFrame) -> pd.DataFrame:
    if f.empty:
        f["n_records"] = pd.Series(dtype=int)
        f["evidence"] = pd.Series(dtype=object)
        return f
    p = pairs.rename(columns={"avail": "d0"})
    p["d0"] = pd.to_datetime(p["d0"])
    out = f.merge(p, on=["ts_code", "d0"], how="left")
    out["n_records"] = out["n_records"].fillna(0).astype(int)
    out["evidence"] = out["evidence"].fillna("")
    return out


def attach_pool(ev: pd.DataFrame, scores: dict, grid: Grid, max_lag_td: int) -> pd.DataFrame:
    """每个事件接上最近一个四维决策日 g（≤ d0、不超过 max_lag_td 个交易日）：研究池、行业、是否已被其它规则否决。"""
    gdates = sorted(scores)
    gi = grid.last_on_or_before(gdates)
    ev = ev.copy()
    pos = np.searchsorted(gi, ev["i_grid"].to_numpy(), side="right") - 1
    has = pos >= 0
    lag = np.where(has, ev["i_grid"].to_numpy() - gi[np.maximum(pos, 0)], 10**6)
    ok = has & (lag <= max_lag_td)
    ev["g"] = pd.NaT
    ev.loc[ok, "g"] = [gdates[p] for p in pos[ok]]
    ev["g_lag_td"] = np.where(ok, lag, np.nan)
    ev["in_pool"] = False
    ev["industry_sw_l1"] = None
    ev["already_vetoed_other"] = False
    ev["vetoed_rules_at_g"] = ""
    for g, idx in ev[ok].groupby("g").groups.items():
        sc = scores[pd.Timestamp(g)]
        sub = ev.loc[idx]
        tk = sub["ts_code"]
        inp = tk.map(sc["in_pool"].astype(bool)).to_numpy(dtype=object)
        ev.loc[idx, "in_pool"] = np.array([bool(x) if x is not None and x == x else False for x in inp], dtype=bool)
        ev.loc[idx, "industry_sw_l1"] = tk.map(sc["industry_sw_l1"]).to_numpy()
        vr = tk.map(sc["veto_rules"]).fillna("").astype(str)
        ev.loc[idx, "vetoed_rules_at_g"] = vr.to_numpy()
        other = [bool(set(filter(None, r.split(","))) - {rule}) for r, rule in zip(vr, sub["rule"], strict=True)]
        ev.loc[idx, "already_vetoed_other"] = other
    return ev


def summarize_events(ev: pd.DataFrame, const: dict) -> dict:
    dev = (ev["d0"] >= pd.Timestamp(const["dev"][0])) & (ev["d0"] <= pd.Timestamp(const["dev"][1]))
    hold = (ev["d0"] >= pd.Timestamp(const["holdout"][0])) & (ev["d0"] <= pd.Timestamp(const["holdout"][1]))
    out = {}
    for r in RULES:
        x = ev[ev["rule"] == r]
        p = x[x["in_pool"]]
        out[r] = {"onsets_all_stocks": int(len(x)), "with_pool_date": int(x["g"].notna().sum()),
                  "in_pool": int(len(p)), "in_pool_dev": int((dev & ev["in_pool"] & (ev["rule"] == r)).sum()),
                  "in_pool_holdout": int((hold & ev["in_pool"] & (ev["rule"] == r)).sum()),
                  "in_pool_already_vetoed_other": int(p["already_vetoed_other"].sum()),
                  "in_pool_multi_rule": int(p["multi_rule"].sum()),
                  "in_pool_months": int(p["d0"].dt.to_period("M").nunique()),
                  "in_pool_by_year": {str(k): int(v) for k, v in p.groupby(p["d0"].dt.year).size().items()}}
    return out
