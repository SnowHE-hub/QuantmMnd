"""quantmind.v2.regime — 市场态势分类器（A4）：透明规则 + 滞后，2019-01 起逐日标注.

为什么用规则而不是模型：态势只用来路由（A5 的维度权重、推荐风格），规则可以逐条审计、阈值写在 configs/v2/regime.yaml，
不按历史收益拟合；A5 再按预登记评估"按态势调权"有没有用。
输入（全部是 as_of 当日收盘后可得的数据）：
1. 指数趋势：沪深 300 / 中证 1000 / 中证 2000 相对 20 / 60 日均线、5 / 10 / 20 / 60 日收益（lake/index_daily(_extra)）；
2. 广度：价格面板全部有成交的股票——上涨占比、站上 20 日均线占比、60 日新高 / 新低占比（复权价）；
3. 波动：沪深 300 20 日已实现波动（年化）在过去 750 个交易日里的分位（不足 750 日用已有历史，至少 120 日）；
4. 流动性：全市场成交额 5 日均值 / 60 日均值；
5. 两融：数据湖的两融明细在 2019-12 → 2026-05 只覆盖部分股票（下载缺口，见 data_availability.md），全市场合计会被
   成分变化污染，所以用"链式指数"：每天只比较前后两天都有记录的股票的融资余额合计，再连乘；as_of 用前一交易日（两融次日公布）。
   现在只报告、不进规则（覆盖太不稳定），A5 之前不用于路由；
6. 跌停 / 涨停：收盘价 <= 跌停价（stk_limit）的股票数与占比。
标注：每天先按 priority 取第一个成立的态势（原始态势），再滞后：新态势连续 confirm_days 天成立才切换，切换后至少
min_hold_days 天；preempt 列表里的态势（流动性危机）当天即可抢占。滞后只用过去的原始态势，因此标注只依赖 as_of 及以前的数据。
"""
from __future__ import annotations

import time
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.dataset as ds
import yaml

from quantmind.v2.pillars.common import (
    LAKE,
    REGIME_OUT,
    REPO,
    Calendar,
    cfg_hash,
    file_sig,
    git_head,
    latest,
    price_panel_path,
    to_ts,
    write_json,
    write_new,
)

CFG_PATH = REPO / "configs/v2/regime.yaml"
OPS = {">=": np.greater_equal, "<=": np.less_equal, ">": np.greater, "<": np.less}


def load_cfg(path: Path = CFG_PATH) -> dict:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


# ---------------------------------------------------------------- 数据
class MarketSource:
    """全市场日频数据的读取（测试可以继承、截断或注入记录）。end 是硬截止；start 是读取起点
    （缺省由 market_metrics 设为配置 data.start；测试可以设得更晚，两次运行用同一个起点比较）。"""

    def __init__(self, lake: Path = LAKE, start=None):
        self.lake = Path(lake)
        self.start = pd.Timestamp(start) if start is not None else None
        self.used: dict[str, str] = {}

    def index_daily(self, codes, end) -> pd.DataFrame:
        out = []
        lo = self.start if self.start is not None else pd.Timestamp.min
        for f in ("index_daily.parquet", "index_daily_extra.parquet"):
            p = self.lake / f
            if p.exists():
                self.used[f] = str(p)
                x = pd.read_parquet(p, columns=["ts_code", "trade_date", "close", "amount"])
                x["trade_date"] = to_ts(x["trade_date"])
                out.append(x[x["ts_code"].isin(codes) & (x["trade_date"] <= pd.Timestamp(end)) & (x["trade_date"] >= lo)])
        return pd.concat(out, ignore_index=True).drop_duplicates(["ts_code", "trade_date"], keep="last")

    def _by_year(self, path: Path, cols: list[str], end, key: str) -> list[pd.DataFrame]:
        self.used[key] = str(path)
        dset = ds.dataset(str(path), format="parquet")
        typ = str(dset.schema.field("trade_date").type)
        end = pd.Timestamp(end)
        start = self.start if self.start is not None else pd.Timestamp(end.year, 1, 1)
        out = []
        for y in range(start.year, end.year + 1):
            lo, hi = max(pd.Timestamp(f"{y}-01-01"), start), min(pd.Timestamp(f"{y}-12-31"), end)
            if typ.startswith(("timestamp", "date")):
                f = (ds.field("trade_date") >= lo) & (ds.field("trade_date") <= hi)
            else:
                f = (ds.field("trade_date") >= lo.strftime("%Y%m%d")) & (ds.field("trade_date") <= hi.strftime("%Y%m%d"))
            t = dset.to_table(columns=cols, filter=f).to_pandas()
            t["trade_date"] = to_ts(t["trade_date"])
            out.append(t)
        return out

    def prices_by_year(self, end) -> list[pd.DataFrame]:
        return self._by_year(price_panel_path(), ["ts_code", "trade_date", "close", "pre_close", "adj_factor", "amount", "vol"],
                             end, "price_panel")

    def limits_by_year(self, end) -> list[pd.DataFrame]:
        return self._by_year(latest("stk_limit", self.lake), ["ts_code", "trade_date", "up_limit", "down_limit"], end, "stk_limit")

    def margin(self, end) -> pd.DataFrame:
        p = self.lake / "margin.parquet"
        self.used["margin"] = str(p)
        flt = [("trade_date", "<=", pd.Timestamp(end))]
        if self.start is not None:
            flt.append(("trade_date", ">=", self.start))
        m = pd.read_parquet(p, columns=["ts_code", "trade_date", "rzye"], filters=flt)
        m["trade_date"] = to_ts(m["trade_date"])
        return m


def _wide(parts: list[pd.DataFrame], col: str, dates: pd.DatetimeIndex, tickers: pd.Index) -> np.ndarray:
    blocks = []
    for t in parts:
        if t.empty:
            continue
        w = t.drop_duplicates(["trade_date", "ts_code"], keep="last").pivot(index="trade_date", columns="ts_code", values=col)
        blocks.append(w.reindex(columns=tickers).astype("float32"))
    return pd.concat(blocks).reindex(dates).to_numpy()


def market_metrics(end, src: MarketSource | None = None, cfg: dict | None = None) -> pd.DataFrame:
    """配置 data.start 起到 end 的逐日市场指标（行 = 交易日）。"""
    cfg = cfg or load_cfg()
    src = src or MarketSource()
    if src.start is None:
        src.start = pd.Timestamp(cfg["data"]["start"])
    W = cfg["windows"]
    cal = Calendar.load(src.lake)
    end = pd.Timestamp(end)
    ix = src.index_daily(list(cfg["indices"].values()), end)
    dates = cal.between(ix["trade_date"].min(), end)
    close = ix.pivot(index="trade_date", columns="ts_code", values="close").reindex(dates)
    m = pd.DataFrame(index=dates)
    m.index.name = "trade_date"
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
    # 全市场广度 / 成交额 / 跌停
    pxs = src.prices_by_year(end)
    tick = pd.Index(sorted(set().union(*[set(p["ts_code"].unique()) for p in pxs])))
    C = _wide(pxs, "close", dates, tick)
    A = _wide(pxs, "adj_factor", dates, tick)
    V = _wide(pxs, "vol", dates, tick)
    AM = _wide(pxs, "amount", dates, tick)
    PC = _wide(pxs, "pre_close", dates, tick)
    del pxs
    A = pd.DataFrame(A).ffill().to_numpy(dtype="float32")
    traded = np.isfinite(C) & (np.nan_to_num(V) > 0)
    CA = pd.DataFrame(np.where(traded, C * A, np.nan))
    n_tr = traded.sum(1)
    m["n_traded"] = n_tr
    up = traded & (C > PC)
    m["up_share"] = np.where(n_tr > 0, up.sum(1) / np.maximum(n_tr, 1), np.nan)
    ma = CA.rolling(int(W["breadth_ma"]), min_periods=int(W["breadth_ma_min_obs"])).mean().to_numpy()
    ok = traded & np.isfinite(ma)
    m["above_ma20_share"] = np.where(ok.sum(1) > 0, (ok & (CA.to_numpy() > ma)).sum(1) / np.maximum(ok.sum(1), 1), np.nan)
    k, mk = int(W["newhl"]), int(W["newhl_min_obs"])
    hi = CA.rolling(k, min_periods=mk).max().to_numpy()
    lo = CA.rolling(k, min_periods=mk).min().to_numpy()
    okh = traded & np.isfinite(hi)
    nh = (okh & (CA.to_numpy() >= hi)).sum(1)
    nl = (okh & (CA.to_numpy() <= lo)).sum(1)
    den = np.maximum(okh.sum(1), 1)
    m["new_high_60d_share"] = np.where(okh.sum(1) > 0, nh / den, np.nan)
    m["new_low_60d_share"] = np.where(okh.sum(1) > 0, nl / den, np.nan)
    tot = pd.Series(np.nansum(np.where(traded, AM, np.nan), axis=1) / 1e5, index=dates)   # 千元 → 亿元
    m["amount_yi"] = tot.where(n_tr > 0)
    m["amount_ratio"] = m["amount_yi"].rolling(int(W["amount_short"])).mean() / m["amount_yi"].rolling(int(W["amount_long"])).mean()
    del CA, ma, hi, lo, AM, V
    lims = src.limits_by_year(end)
    DN = _wide(lims, "down_limit", dates, tick)
    UP = _wide(lims, "up_limit", dates, tick)
    del lims
    ldn = traded & np.isfinite(DN) & (C <= DN + 1e-6)
    lup = traded & np.isfinite(UP) & (C >= UP - 1e-6)
    m["limit_down_n"], m["limit_up_n"] = ldn.sum(1), lup.sum(1)
    m["limit_down_share"] = np.where(n_tr > 0, ldn.sum(1) / np.maximum(n_tr, 1), np.nan)
    with np.errstate(invalid="ignore", divide="ignore"):
        hard = ldn & (float(W["hard_limit_down_chg"]) >= C / PC - 1)          # 排除 ST 的 5% 跌停
    m["limit_down_hard_n"] = hard.sum(1)
    m["limit_down_hard_share"] = np.where(n_tr > 0, hard.sum(1) / np.maximum(n_tr, 1), np.nan)
    m["limit_up_share"] = np.where(n_tr > 0, lup.sum(1) / np.maximum(n_tr, 1), np.nan)
    m["limit_down_share_5d_max"] = m["limit_down_share"].rolling(int(W["limit_down_max_window"]), min_periods=1).max()
    del C, A, DN, UP, PC
    # 两融链式指数（前一交易日）
    mg = src.margin(end)
    mw = mg.drop_duplicates(["trade_date", "ts_code"]).pivot(index="trade_date", columns="ts_code", values="rzye").reindex(dates)
    both = mw.notna() & mw.shift(1).notna()
    num = mw.where(both).sum(1)
    den_m = mw.shift(1).where(both).sum(1)
    link = (num / den_m).where(both.sum(1) > 0)
    idx_m = link.fillna(1.0).cumprod().where(mw.notna().any(axis=1).cummax())
    lag = int(cfg["data"]["margin_lag_trading_days"])
    m["margin_link_n"] = both.sum(1).shift(lag)
    m["margin_chg_20d"] = (idx_m / idx_m.shift(int(W["margin_chg"])) - 1).shift(lag)
    m["margin_last_date"] = pd.Series(dates, index=dates).where(mw.notna().any(axis=1)).ffill().shift(lag)
    return m


# ---------------------------------------------------------------- 分类
def _cond(m: pd.DataFrame, c) -> np.ndarray:
    metric, op, val = c
    x = m[metric].to_numpy(dtype=float)
    return np.where(np.isfinite(x), OPS[op](x, float(val)), False)


def rule_hits(m: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """每个态势每天是否成立（任一条件组全部满足）；条件里的指标缺失 = 该条件不成立。"""
    hits = pd.DataFrame(index=m.index)
    for st in cfg["priority"]:
        spec = cfg["states"][st]
        if spec.get("default"):
            hits[st] = True
            continue
        any_ = np.zeros(len(m), dtype=bool)
        for grp in spec["any"]:
            all_ = np.ones(len(m), dtype=bool)
            for c in grp:
                all_ &= _cond(m, c)
            any_ |= all_
        hits[st] = any_
    return hits


def classify(m: pd.DataFrame, cfg: dict | None = None) -> pd.DataFrame:
    cfg = cfg or load_cfg()
    m = m.copy()
    pri = cfg["priority"]
    stress = list(cfg["stress_states"])
    # recent_stress 依赖危机 / 防御的原始判断（不依赖 ebb 自身），先算这两类
    pre = rule_hits(m.assign(recent_stress=0.0), {**cfg, "priority": [p for p in pri if p in stress]})
    flag = pre[stress].any(axis=1).astype(float)
    m["recent_stress"] = flag.rolling(int(cfg["windows"]["stress_lookback"]), min_periods=1).max()
    hits = rule_hits(m, cfg)
    raw = hits[pri].idxmax(axis=1)                    # 第一个为 True 的（默认态势总是 True）
    warm = m[["hs300_vs_ma60", "csi1000_vs_ma60", "above_ma20_share", "hs300_vol_pct3y"]].isna().any(axis=1)
    H = cfg["hysteresis"]
    conf, hold = int(H["confirm_days"]), int(H["min_hold_days"])
    pre_set, pconf, phold = set(H["preempt"]), int(H["preempt_confirm_days"]), int(H["preempt_min_hold_days"])
    state, days, cand, cand_n = [], [], None, 0
    cur, cur_n = None, 0
    for r in raw.to_numpy():
        if cur is None:
            cur, cur_n = r, 1
            state.append(cur), days.append(cur_n)
            continue
        if r == cur:
            cand, cand_n = None, 0
        else:
            cand_n = cand_n + 1 if r == cand else 1
            cand = r
        need_hold = phold if cur in pre_set else hold
        # 切换条件：抢占型态势确认够天数；或普通态势确认够天数且当前态势已满最短持续
        switch = cand is not None and ((cand in pre_set and cand_n >= pconf) or (cand_n >= conf and cur_n >= need_hold))
        if switch:
            cur, cur_n, cand, cand_n = cand, 1, None, 0
        else:
            cur_n += 1
        state.append(cur), days.append(cur_n)
    names = {k: v["name"] for k, v in cfg["states"].items()}
    out = m.copy()
    out["raw_state"] = raw.to_numpy()
    out["state"] = state
    out["state_cn"] = [names[s] for s in state]
    out["raw_state_cn"] = [names[s] for s in raw]
    out["days_in_state"] = days
    out["warmup"] = warm.to_numpy()
    for st in pri:
        out[f"hit_{st}"] = hits[st].to_numpy()
    return out


# ---------------------------------------------------------------- 报告
def spells(lab: pd.DataFrame, col: str = "state") -> pd.DataFrame:
    s = lab[col]
    g = (s != s.shift()).cumsum()
    sp = lab.groupby(g).agg(state=(col, "first"), start=(col, lambda x: x.index[0]), end=(col, lambda x: x.index[-1]),
                            days=(col, "size"))
    return sp.reset_index(drop=True)


def report(lab: pd.DataFrame, cfg: dict) -> dict:
    names = {k: v["name"] for k, v in cfg["states"].items()}
    out = {}
    for col in ("state", "raw_state"):
        sp = spells(lab, col)
        dur = sp.groupby("state")["days"].agg(["count", "mean", "median", "max", "sum"])
        dur["share_days"] = dur["sum"] / len(lab)
        dur.index = [names[i] for i in dur.index]
        yr = sp.assign(year=pd.to_datetime(sp["start"]).dt.year).groupby("year").size() - 0
        out[col] = {"n_spells": int(len(sp)), "switches": int(len(sp) - 1),
                    "switches_per_year": {int(k): int(v) for k, v in yr.items()},
                    "mean_spell_days": float(sp["days"].mean()), "median_spell_days": float(sp["days"].median()),
                    "spells_le_2_days": int((sp["days"] <= 2).sum()),
                    "by_state": dur.round(3).to_dict(orient="index")}
    sw = []
    for w in cfg["sanity_windows"]:
        x = lab.loc[pd.Timestamp(w["start"]): pd.Timestamp(w["end"])]
        sw.append({**w, "n_days": int(len(x)),
                   "state_days": {names[k]: int(v) for k, v in x["state"].value_counts().items()},
                   "raw_state_days": {names[k]: int(v) for k, v in x["raw_state"].value_counts().items()},
                   "daily": [{"date": str(d.date()), "state": names[r.state], "raw": names[r.raw_state],
                              "limit_down_n": int(r.limit_down_n), "csi1000_ret_10d": _f(r.csi1000_ret_10d),
                              "hs300_vol_pct3y": _f(r.hs300_vol_pct3y), "above_ma20_share": _f(r.above_ma20_share)}
                             for d, r in x.iterrows()]})
    out["sanity_windows"] = sw
    out["warmup_days"] = int(lab["warmup"].sum())
    out["first_full_day"] = str(lab.index[~lab["warmup"].to_numpy()][0].date()) if (~lab["warmup"]).any() else None
    return out


def _f(v):
    return None if v is None or not np.isfinite(v) else round(float(v), 4)


# ---------------------------------------------------------------- 构建
def out_dir(cfg: dict) -> Path:
    return REGIME_OUT / cfg["rule_version"]


def build(end=None, log=print, src: MarketSource | None = None) -> dict:
    """标注 2019-01 → end（缺省 = 交易日历里最后一个有指数行情的日子），写 regime_<end>.parquet + 报告 + 清单（已存在不重写）。"""
    cfg = load_cfg()
    src = src or MarketSource()
    t0 = time.time()
    if end is None:
        ix = src.index_daily([cfg["indices"]["hs300"]], pd.Timestamp("2100-01-01"))
        end = ix["trade_date"].max()
    end = pd.Timestamp(end)
    od = out_dir(cfg)
    p = od / f"regime_{end.date()}.parquet"
    if p.exists():
        log(f"[regime] exists: {p}")
        return {"path": str(p), "skipped": True}
    m = market_metrics(end, src, cfg)
    lab = classify(m, cfg)
    rep = report(lab, cfg)
    write_new(p, lab)
    inputs = {k: file_sig(v) for k, v in sorted(src.used.items())}
    man = {"rule_version": cfg["rule_version"], "cfg_hash": cfg_hash(cfg), "git_head": git_head(), "end": str(end.date()),
           "first": str(lab.index[0].date()), "n_days": int(len(lab)), "path": str(p), "inputs": inputs,
           "built_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "seconds": round(time.time() - t0, 1),
           "pit": "只用当日收盘后可得的数据；两融用前一交易日；滞后只依赖过去的原始态势"}
    write_json(od / f"regime_{end.date()}.manifest.json", man)
    write_json(od / f"regime_{end.date()}.report.json", rep)
    log(f"[regime] {len(lab)} days -> {p} ({time.time() - t0:.0f}s)")
    return {"path": str(p), "manifest": man, "report": rep}


def latest_labels(cfg: dict | None = None) -> tuple[pd.DataFrame, Path]:
    cfg = cfg or load_cfg()
    fs = sorted(out_dir(cfg).glob("regime_2*.parquet"))
    if not fs:
        raise FileNotFoundError(f"no regime labels under {out_dir(cfg)}; run scripts/v2/build_regime.py")
    return pd.read_parquet(fs[-1]), fs[-1]
