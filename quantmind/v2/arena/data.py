"""quantmind.v2.arena.data — 赛马竞技场的输入：一次加载、所有模拟共用（Market 只建一次）.

取数复用 T-052（docs/work/evidence/T-052/sim_data.py，不重写）：
- 打分 ENS20 / ENS63：≤ 2026-10-09 用 T-030 各折样本外预测的四族等权排名平均，之后用每日 F3（冻结模型包）；
- 打分 RIDGE20：≤ 10-09 用 T-030 的基线 Ridge 历史预测（只到 2026-09-15，9-16 ~ 10-09 没有），之后用每日 f3_ridge_20d；
- 价格面板（未复权 OHLC + adj_factor）、Amihud 滑点分位、分红、ST 区间、指数日线。
风格要用的特征都按时点计算，只用决策日 d 收盘时已经知道的数据：
- 价格面板：近 60 日波动、近 120 日 beta（对全市场等权日收益）、近 60 日动量、ATR（复权价，行情只到 d）；
- daily_basic：自由流通换手率近 20 日平均（trade_date ≤ d）；
- fina_indicator_full：公告日 ann_date **严格早于** d 的最新一期（d 当天晚上才发的财报不算）；
- 申万一级行业：index_member_all 的 in_date ≤ d 且（out_date 为空或 > d）。
另外可以用 add_scores 注册别的打分源（例如 Alpha 的四维评分），风格直接引用，不改引擎。
缺数据就是缺：没有分数的日期返回 None，没有特征的股票是 NaN，不补默认值。
"""
from __future__ import annotations

import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

from quantmind.line_a.sim_account import Market

ROOT = Path("/home/lenovo/projects/quantmind")
LAKE = ROOT / "data/lake"
REPO = Path(__file__).resolve().parents[3]
T052_DIR = REPO / "docs/work/evidence/T-052"
RIDGE_HIST = {"20d": ROOT / "data/bakeoff/preds_v6_1_t028/ridge_20d_v6_1_BASE.parquet"}
SOURCES = ("ENS20", "ENS63", "RIDGE20")


def sim_data():
    """T-052 的取数模块（docs/work/evidence/T-052/sim_data.py），与 ledger.build_t052 同样的导入方式。"""
    if str(T052_DIR) not in sys.path:
        sys.path.insert(0, str(T052_DIR))
    import sim_data as sd  # noqa: E402
    return sd


def ridge_scores(h: str, start: pd.Timestamp) -> tuple[pd.DataFrame, dict]:
    """RIDGE 打分：≤ 冻结日用 T-030 基线的历史预测（只取决策网格上的日期），之后用每日 f3_ridge_<h>。"""
    sd = sim_data()
    from quantmind.line_a.f8_books import FREEZE
    g = [d for d in sd.grid() if d >= start]
    hist = pd.read_parquet(RIDGE_HIST[h], columns=["as_of", "ticker", "score"])
    hist["as_of"] = pd.to_datetime(hist["as_of"])
    hist = hist[hist["as_of"].isin([d for d in g if d <= FREEZE])]
    fwd, missing = sd._forward(f"f3_ridge_{h}", [d for d in g if d > FREEZE])
    df = pd.concat([hist[["as_of", "ticker", "score"]], fwd], ignore_index=True)
    have = set(df["as_of"])
    info = {"grid": [str(d.date()) for d in g], "hist_dates": int(hist["as_of"].nunique()),
            "forward_dates": int(fwd["as_of"].nunique()), "forward_missing": missing,
            "dates_without_scores": [str(d.date()) for d in g if d not in have]}
    return df, info


def _as_date(s: pd.Series) -> pd.Series:
    """YYYYMMDD 字符串 / 数字 / 日期 → Timestamp；空值和无法解析的是 NaT。"""
    if pd.api.types.is_datetime64_any_dtype(s):
        return pd.to_datetime(s).dt.normalize()
    return pd.to_datetime(s.astype("string").str.replace(r"\.0$", "", regex=True), format="%Y%m%d", errors="coerce")


class ArenaData:
    """一次加载的全部输入。market 是 sim_account.Market（宽表 float64），所有模拟共用。"""

    def __init__(self, market: Market, scores: dict[str, pd.DataFrame], *, amihud: pd.DataFrame | None = None,
                 dividends: pd.DataFrame | None = None, st: pd.DataFrame | None = None,
                 index: pd.DataFrame | None = None, turnover: pd.DataFrame | None = None,
                 fundamentals: pd.DataFrame | None = None, industry: pd.DataFrame | None = None,
                 info: dict | None = None):
        self.market = market
        self.amihud, self.dividends, self.st, self.index = amihud, dividends, st, index
        self.info = dict(info or {})
        self.score_frames: dict[str, pd.DataFrame] = {}
        self.scores: dict[str, dict[pd.Timestamp, pd.Series]] = {}
        for k, v in scores.items():
            self.add_scores(k, v)
        self.cal = market.cal
        self.cols = market.close.columns
        self._ret = market.ret_adj.to_numpy()
        self._adjc = market.adjc_ffill.to_numpy()
        self._turn = (turnover.reindex(index=self.cal, columns=self.cols).to_numpy(dtype="float64")
                      if turnover is not None else None)
        self._fund = None
        if fundamentals is not None:
            f = fundamentals.copy()
            for c in ("ann_date", "end_date"):
                f[c] = _as_date(f[c])
            self._fund = f[f["ann_date"].notna() & f["end_date"].notna()].sort_values(["ann_date", "ts_code"])
        self._ind = None
        if industry is not None:
            x = industry.copy()
            for c in ("in_date", "out_date"):
                x[c] = _as_date(x[c])
            self._ind = x[x["in_date"].notna()]
        self._cache: dict = {}

    # ------------------------------------------------------------------ 打分源
    def add_scores(self, key: str, df: pd.DataFrame) -> None:
        """注册一个打分源：(as_of, ticker, score)。例如 Alpha 的四维评分：add_scores("PILLAR_FUND", df)。"""
        s = df[["as_of", "ticker", "score"]].copy()
        s["as_of"] = pd.to_datetime(s["as_of"]).dt.normalize()
        self.score_frames[key] = s
        self.scores[key] = {pd.Timestamp(d): g.set_index("ticker")["score"] for d, g in s.groupby("as_of")}

    def score_on(self, key: str, d: pd.Timestamp) -> pd.Series | None:
        return self.scores.get(key, {}).get(pd.Timestamp(d))

    def grid(self, key: str = "ENS20") -> list[pd.Timestamp]:
        return sorted(self.scores.get(key, {}))

    def first_date(self, keys, base: str = "ENS20") -> pd.Timestamp | None:
        """基础网格上第一个所有打分源都有分数的决策日（长窗口的起点按这个定，不写死）。"""
        for d in self.grid(base):
            if all(self.score_on(k, d) is not None for k in keys):
                return d
        return None

    # ------------------------------------------------------------------ 按时点特征（决策日 d 收盘后可得）
    def _i(self, d) -> int:
        return int(self.cal.get_loc(pd.Timestamp(d)))

    def risk(self, d) -> pd.DataFrame:
        """vol60：近 60 日复权日收益标准差（≥ 40 个有效日）；beta120：近 120 日对全市场等权日收益的 beta（≥ 80 日）；
        mom60：复权收盘 d 相对 60 个交易日前的涨幅。只用第 i 行（d）及之前的数据。"""
        key = ("risk", pd.Timestamp(d))
        if key in self._cache:
            return self._cache[key]
        i = self._i(d)
        R = self._ret[max(0, i - 119): i + 1]
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", category=RuntimeWarning)
            mkt = np.nanmean(R, axis=1)
            r60 = R[-60:]
            n60 = (~np.isnan(r60)).sum(axis=0)
            vol = np.nanstd(r60, axis=0, ddof=1)
            vol[n60 < 40] = np.nan
            mask = ~np.isnan(R) & ~np.isnan(mkt)[:, None]
            n = mask.sum(axis=0)
            X = np.where(mask, mkt[:, None], np.nan)
            Y = np.where(mask, R, np.nan)
            xm, ym = np.nanmean(X, axis=0), np.nanmean(Y, axis=0)
            cov = np.nansum((X - xm) * (Y - ym), axis=0) / np.maximum(n - 1, 1)
            var = np.nansum((X - xm) ** 2, axis=0) / np.maximum(n - 1, 1)
            beta = np.where(var > 0, cov / var, np.nan)
            beta[n < 80] = np.nan
            mom = self._adjc[i] / self._adjc[i - 60] - 1 if i >= 60 else np.full(len(self.cols), np.nan)
        out = pd.DataFrame({"vol60": vol, "beta120": beta, "mom60": mom}, index=self.cols)
        self._cache[key] = out
        return out

    def turnover20(self, d) -> pd.Series:
        """自由流通换手率近 20 个交易日平均（≥ 10 日有值）；没有 daily_basic 时返回空。"""
        if self._turn is None:
            return pd.Series(dtype=float)
        key = ("turn", pd.Timestamp(d))
        if key not in self._cache:
            i = self._i(d)
            T = self._turn[max(0, i - 19): i + 1]
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", category=RuntimeWarning)
                v = np.nanmean(T, axis=0)
            v[(~np.isnan(T)).sum(axis=0) < 10] = np.nan
            self._cache[key] = pd.Series(v, index=self.cols)
        return self._cache[key]

    def fundamentals(self, d) -> pd.DataFrame:
        """ann_date < d 的最新一期（按报告期 end_date，其次公告日）。index = ts_code。"""
        if self._fund is None:
            return pd.DataFrame()
        key = ("fund", pd.Timestamp(d))
        if key not in self._cache:
            f = self._fund[self._fund["ann_date"] < pd.Timestamp(d)]
            f = f.sort_values(["ts_code", "end_date", "ann_date"]).groupby("ts_code").tail(1)
            self._cache[key] = f.set_index("ts_code")
        return self._cache[key]

    def industry(self, d) -> pd.Series:
        """申万一级行业（l1_name），按 d 时点的成分区间；同一只股票有重叠区间时取 in_date 最新的一条。"""
        if self._ind is None:
            return pd.Series(dtype=object)
        key = ("ind", pd.Timestamp(d))
        if key not in self._cache:
            d = pd.Timestamp(d)
            x = self._ind[(self._ind["in_date"] <= d) & (self._ind["out_date"].isna() | (self._ind["out_date"] > d))]
            x = x.sort_values(["ts_code", "in_date"]).groupby("ts_code").tail(1)
            self._cache[key] = x.set_index("ts_code")["l1_name"].astype(str)
        return self._cache[key]

    def atr(self, window: int = 14) -> np.ndarray:
        """复权价 ATR：真实波幅 = max(高, 昨收) − min(低, 昨收)，无成交日为空；近 window 行的平均（≥ 2/3 有值）。
        第 i 行只用到第 i 行及之前。返回与 market 同形状的数组。"""
        key = ("atr", int(window))
        if key not in self._cache:
            m = self.market
            hi = (m.high * m.adj).to_numpy()
            lo = (m.low * m.adj).to_numpy()
            cp = m.adjc_ffill.shift(1).to_numpy()
            tr = np.fmax(hi, cp) - np.fmin(lo, cp)
            tr[~m.has_bar.to_numpy()] = np.nan
            self._cache[key] = pd.DataFrame(tr).rolling(window, min_periods=max(2, (2 * window) // 3)).mean().to_numpy()
        return self._cache[key]


def load(start: pd.Timestamp | None = None, end: pd.Timestamp | None = None, *, sources=("ENS20",),
         history_days: int = 240, features: bool = True) -> ArenaData:
    """加载 [start, end] 的输入。
    start 缺省 = 决策网格的第一天，即"有多少历史打分就用多少"；行情与滑点分位从第一个有打分的决策日往前留 history_days
    个自然日（特征回看用；0 = 与 T-052 sim_grid.load 完全相同的构建方式）。end 缺省 = 价格面板的最后一个交易日。"""
    sd = sim_data()
    s_req = pd.Timestamp(start) if start is not None else pd.Timestamp(sd.grid()[0])
    scores, info = {}, {}
    for k in sources:
        if k == "ENS20":
            scores[k], info[k] = sd.ens_scores("20d", s_req)
        elif k == "ENS63":
            scores[k], info[k] = sd.ens_scores("63d", s_req)
        elif k == "RIDGE20":
            scores[k], info[k] = ridge_scores("20d", s_req)
        else:
            raise ValueError(f"unknown score source {k}; register others with ArenaData.add_scores")
        info[k] = {kk: v for kk, v in info[k].items() if kk != "grid"} | {
            "first": str(scores[k]["as_of"].min().date()) if len(scores[k]) else None,
            "last": str(scores[k]["as_of"].max().date()) if len(scores[k]) else None}
    firsts = [pd.Timestamp(df["as_of"].min()) for df in scores.values() if len(df)]
    if not firsts:
        raise ValueError("no scores in the requested range")
    start = s_req if start is not None else min(firsts)        # 显式给了起点就按它（等价性检验）；否则从第一个有打分的日子
    m0 = start - pd.Timedelta(days=history_days)
    px = sd.prices(m0)
    end = pd.Timestamp(end) if end is not None else pd.Timestamp(px["trade_date"].max()).normalize()
    market = Market(px, m0, end)
    del px
    turnover = fund = ind = None
    if features:
        import pyarrow.dataset as pds
        t = pds.dataset(str(LAKE / "daily_basic.parquet")).to_table(
            columns=["ts_code", "trade_date", "turnover_rate_f"],
            filter=(pds.field("trade_date") >= market.cal[0]) & (pds.field("trade_date") <= end)).to_pandas()
        t["trade_date"] = pd.to_datetime(t["trade_date"]).dt.normalize()
        turnover = t.drop_duplicates(["trade_date", "ts_code"], keep="last").pivot(
            index="trade_date", columns="ts_code", values="turnover_rate_f")
        del t
        fund = pd.read_parquet(LAKE / "fina_indicator_full.parquet",
                               columns=["ts_code", "ann_date", "end_date", "roe_yearly", "ocfps", "debt_to_assets"])
        f_ind = sorted((LAKE / "events").glob("index_member_all_2*.parquet"))
        ind = pd.read_parquet(f_ind[-1], columns=["ts_code", "l1_name", "in_date", "out_date"]) if f_ind else None
        info["industry_snapshot"] = f_ind[-1].name if f_ind else None
    data = ArenaData(market, scores, amihud=sd.amihud(start), dividends=sd.dividends(), st=sd.st_intervals(),
                     index=sd.indexes(start - pd.Timedelta(days=400), end), turnover=turnover, fundamentals=fund,
                     industry=ind, info=info | {"start": str(start.date()), "end": str(end.date()),
                                                "history_days": history_days, "market_first": str(market.cal[0].date())})
    return data
