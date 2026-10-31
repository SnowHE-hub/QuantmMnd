"""quantmind.v2.arena.data — 赛马竞技场的输入：一次加载、所有模拟共用（Market 只建一次）.

取数复用 T-052（docs/work/evidence/T-052/sim_data.py）：
- 打分 ENS20 / ENS63：≤ 2026-10-09 用 T-030 各折样本外预测的四族等权排名平均，之后用每日 F3（冻结模型包）；
  与 sim_data.ens_scores 逐行相同，只是先收窄到决策网格日再平均（ens_scores 的说明；全历史加载快得多、内存小得多）；
- 打分 RIDGE20：≤ 10-09 用 T-030 的基线 Ridge 历史预测（只到 2026-09-15，9-16 ~ 10-09 没有），之后用每日 f3_ridge_20d；
- 价格面板（未复权 OHLC + adj_factor）、Amihud 滑点分位、分红、ST 区间、指数日线。
风格要用的特征都按时点计算，只用决策日 d 收盘时已经知道的数据：
- 价格面板：近 60 日波动、近 120 日 beta（对全市场等权日收益）、近 60 日动量、ATR（复权价，行情只到 d）；
- daily_basic：自由流通换手率近 20 日平均（trade_date ≤ d）；
- 财务指标（年化 ROE）：**不用 lake 的 fina_indicator_full**。T-039 查明 lake 拉取时没要 f_ann_date、按
  (ts_code, end_date, ann_date) 去重，同一期的更正 / 追溯调整版挂在原始 ann_date 下（前视）。这里用 data/lake_pit/
  的带版本表与 T-039「PIT 规则 v1a」（共享模块 quantmind/v2/pit_fundamentals.py）：每行的可用日由 build_fnd_pit.fina_avail
  与同期报表对账得出（复用，不重写），
  决策日 d 只用可用日 **严格早于** d 的行（d 当天晚上才发的不算），同一期按 (ann_date, 整行内容) 取第一行，再取最新一期；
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

# 时点版财报（T-039「PIT 规则 v1a」）：2026-10-26 起从共享模块导入，与 pillars 共用。逻辑原样搬过去
# （切换前 tests/v2/test_pit_fundamentals.py 逐位比较两者通过）；arena 继续用 v1a，不引入 pillars 的 strict_fina_avail。
from quantmind.v2.pit_fundamentals import (  # noqa: F401  （对外仍可从 arena.data 取）
    FUND_COLS,
    pit_fundamentals,
    t039,
)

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


FWD_ROOT = Path("/home/lenovo/qm_fwd_root")       # 生产日运行每天写的前瞻根目录 <YYYYMMDD>/main（只读：取 Amihud 滑点分位）


def grid(end: pd.Timestamp | None = None) -> list[pd.Timestamp]:
    """决策网格。end 缺省 = T-052 的 sim_data.grid()（到 2026-10-23）；给了 end 就用同一个算法延长到 end：
    冻结的 v6_1 周频网格 + 按同一相位每 5 个交易日延伸（f8_books.extended_grid），交易日历取 lake/trade_cal_sse。"""
    sd = sim_data()
    if end is None:
        return sd.grid()
    from quantmind.line_a.f8_books import extended_grid
    from quantmind.research.gpu.folds import calendar_and_grid
    _, frozen = calendar_and_grid(ROOT)
    full = pd.DatetimeIndex(pd.to_datetime(pd.read_parquet(LAKE / "trade_cal_sse.parquet")["cal_date"].astype(str)))
    end = pd.Timestamp(end)
    if full.max() < end:
        raise ValueError(f"trade calendar ends {full.max().date()}, before {end.date()}")
    return [d for d in extended_grid(full[full <= end], frozen) if d <= end]


def _prices(start: pd.Timestamp, path: Path) -> pd.DataFrame:
    """与 sim_data.prices 相同的读法（同样的列、同样往前多读 150 天），只是价格面板文件可以指定（每日增量用当天的面板）。"""
    import pyarrow.dataset as pds
    cols = ["ts_code", "trade_date", "open", "high", "low", "close", "pre_close", "vol", "amount", "adj_factor"]
    t = pds.dataset(str(path)).to_table(columns=cols, filter=pds.field("trade_date") >= start - pd.Timedelta(days=150))
    return t.to_pandas()


def _amihud(start: pd.Timestamp, end: pd.Timestamp, fwd: Path) -> pd.DataFrame:
    """与 sim_data.amihud 相同的读法，前瞻根目录与截止月份可以指定。"""
    months = pd.period_range(start - pd.Timedelta(days=31), pd.Timestamp(end).strftime("%Y-%m"), freq="M")
    return pd.concat([pd.read_parquet(fwd / f"data/gpu_v1/panel/base/{m}.parquet", columns=["amihud_illiquidity"])
                      for m in months.astype(str)])


def fwd_root_covering(start: pd.Timestamp, end: pd.Timestamp, prefer: Path | None = None,
                      base: Path = FWD_ROOT) -> Path | None:
    """含 _amihud(start, end) 要读的全部月度文件的前瞻根目录（<base>/<YYYYMMDD>/main）。
    生产会轮换前瞻根目录（2026-10-31 时 20261023 已经不在，只剩 20261028～30），所以：先用 prefer（缺省 = T-052 / G3 用的
    sim_data.FWD）；不在就取日期 ≥ end 的最早一份（离 end 最近；月度文件里 end 之后多出来的日子，按时点取数时用不到）；
    都没有 → None，由调用方如实报告（测试 skip 并写明原因），不换成更早的、缺月份的目录。
    换了目录之后是否仍逐日等价，由调用方的等价 / 重跑核对来判断，这里不假设。"""
    months = pd.period_range(pd.Timestamp(start) - pd.Timedelta(days=31), pd.Timestamp(end).strftime("%Y-%m"), freq="M")

    def ok(root: Path) -> bool:
        return all((root / f"data/gpu_v1/panel/base/{m}.parquet").exists() for m in months.astype(str))
    prefer = Path(prefer) if prefer is not None else sim_data().FWD
    if ok(prefer):
        return prefer
    e = pd.Timestamp(end).strftime("%Y%m%d")
    cands = sorted(p / "main" for p in Path(base).glob("2*") if p.name.isdigit() and p.name >= e)
    return next((c for c in cands if ok(c)), None)


def _family_on_dates(fam: str, h: str, dates: pd.DatetimeIndex) -> pd.Series | None:
    """与 eval_primary.load_family 同一取法（各折 parquet 拼接，index = (as_of, ticker)），但每个折文件读进来就只留 dates。"""
    files = sorted((ROOT / "data/gpu_v1/preds" / f"{fam}_{h}").glob("fold_*.parquet"))
    if not files:
        return None
    parts = []
    for f in files:
        x = pd.read_parquet(f, columns=["as_of", "ticker", "score"])
        x["as_of"] = pd.to_datetime(x["as_of"])
        parts.append(x[x["as_of"].isin(dates)])
    return pd.concat(parts, ignore_index=True).set_index(["as_of", "ticker"])["score"].sort_index()


def ens_scores(h: str, start: pd.Timestamp, grid_end: pd.Timestamp | None = None) -> tuple[pd.DataFrame, dict]:
    """结果与 T-052 的 sim_data.ens_scores(h, start) 逐行相同（测试核对），只是先把各族的逐日预测收窄到决策网格日再做
    rank_average_frames：它的 dropna 按行、gauss-rank 按日分组，所以先筛日期不改变网格日上的分数。
    全历史时各族是 1,131 个交易日的逐日预测、网格只有约 230 天，这样快得多、内存小得多。grid_end：每日增量把网格延长到 D。"""
    sd = sim_data()
    g = [d for d in grid(grid_end) if d >= start]
    hist_dates = pd.DatetimeIndex([d for d in g if d <= sd.FREEZE])
    fams = {m: _family_on_dates(m, h, hist_dates) for m in sd.ENS_MEMBERS}
    hist = sd.rank_average_frames(fams).reset_index()
    fwd, missing = sd._forward(f"f3_ens_{h}", [d for d in g if d > sd.FREEZE])
    df = pd.concat([hist[["as_of", "ticker", "score"]], fwd], ignore_index=True)
    have = set(pd.DatetimeIndex(df["as_of"].unique()))    # 只建一次（sim_data 里在循环里每个网格日重建一次，全历史时要 20 分钟）
    info = {"grid": [str(d.date()) for d in g], "hist_dates": int(hist["as_of"].nunique()),
            "forward_dates": int(fwd["as_of"].nunique()), "forward_missing": missing,
            "dates_without_scores": [str(d.date()) for d in g if d not in have]}
    return df, info


def ridge_scores(h: str, start: pd.Timestamp, grid_end: pd.Timestamp | None = None) -> tuple[pd.DataFrame, dict]:
    """RIDGE 打分：≤ 冻结日用 T-030 基线的历史预测（只取决策网格上的日期），之后用每日 f3_ridge_<h>。"""
    sd = sim_data()
    from quantmind.line_a.f8_books import FREEZE
    g = [d for d in grid(grid_end) if d >= start]
    hist = pd.read_parquet(RIDGE_HIST[h], columns=["as_of", "ticker", "score"])
    hist["as_of"] = pd.to_datetime(hist["as_of"])
    hist = hist[hist["as_of"].isin([d for d in g if d <= FREEZE])]
    fwd, missing = sd._forward(f"f3_ridge_{h}", [d for d in g if d > FREEZE])
    df = pd.concat([hist[["as_of", "ticker", "score"]], fwd], ignore_index=True)
    have = set(pd.DatetimeIndex(df["as_of"].unique()))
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
            # 列：ts_code、ann_date、end_date、[avail_date]、指标。没有 avail_date 时可用日 = ann_date（只用于测试 /
            # 没有版本信息的数据）。按 (ts_code, end_date, ann_date) 稳定排序：pit_fundamentals 已按整行内容排好的并列保持原序
            f = fundamentals.copy()
            if "avail_date" not in f:
                f["avail_date"] = f["ann_date"]
            for c in ("ann_date", "end_date", "avail_date"):
                f[c] = _as_date(f[c])
            f = f[f["avail_date"].notna() & f["end_date"].notna() & f["ann_date"].notna()]
            self._fund = f.sort_values(["ts_code", "end_date", "ann_date"], kind="mergesort").reset_index(drop=True)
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

    def reversal(self, d, k: int = 5) -> pd.Series:
        """短期反转分数 = −(复权收盘 d / k 个交易日前的复权收盘 − 1)：近 k 日跌得越多分数越高。只用第 i 行（d）与第 i − k 行；
        复权收盘按前值填（停牌期间不变，和引擎估值同一口径）；任何一端没有价格就是 NaN。"""
        i = self._i(d)
        if i < k:
            return pd.Series(np.nan, index=self.cols)
        with np.errstate(divide="ignore", invalid="ignore"):
            r = self._adjc[i] / self._adjc[i - k] - 1
        return pd.Series(-r, index=self.cols)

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
        """决策日 d 可用的财务指标，index = ts_code：只看可用日 avail_date **严格早于** d 的行；
        同一报告期按 (ann_date, 整行内容) 取第一行（T-039 PIT 规则 v1a 第 3 条）；每只股票取最新的报告期。"""
        if self._fund is None:
            return pd.DataFrame()
        key = ("fund", pd.Timestamp(d))
        if key not in self._cache:
            f = self._fund[self._fund["avail_date"] < pd.Timestamp(d)]
            f = f.drop_duplicates(["ts_code", "end_date"], keep="first").drop_duplicates("ts_code", keep="last")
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
         history_days: int = 240, features: bool = True, prices_path: Path | None = None, fwd_root: Path | None = None,
         grid_end: pd.Timestamp | None = None) -> ArenaData:
    """加载 [start, end] 的输入。
    start 缺省 = 决策网格的第一天，即"有多少历史打分就用多少"；行情与滑点分位从第一个有打分的决策日往前留 history_days
    个自然日（特征回看用；0 = 与 T-052 sim_grid.load 完全相同的构建方式）。end 缺省 = 价格面板的最后一个交易日。
    每日增量（arena/daily.py）另外指定：prices_path = 当天的价格面板、fwd_root = 当天的前瞻根目录、grid_end = D；
    三个都缺省时与 T-052 / G3 完全相同（价格面板 v6_20261023、前瞻根 20261023、网格到 2026-10-23）。"""
    import resource
    import time
    secs: dict[str, list] = {}                     # 每一步：[秒, 到这一步为止的内存峰值 GB]
    t0 = [time.time()]

    def lap(name: str) -> None:
        secs[name] = [round(time.time() - t0[0], 1),
                      round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024 / 1024, 2)]
        t0[0] = time.time()
    sd = sim_data()
    s_req = pd.Timestamp(start) if start is not None else pd.Timestamp(sd.grid()[0])
    scores, info = {}, {"load_secs": secs, "inputs": {"prices": str(prices_path or sd.PRICES), "fwd_root": str(fwd_root or sd.FWD),
                                                     "grid_end": str(pd.Timestamp(grid_end).date()) if grid_end is not None else None}}
    for k in sources:
        if k == "ENS20":
            scores[k], info[k] = ens_scores("20d", s_req, grid_end)
        elif k == "ENS63":
            scores[k], info[k] = ens_scores("63d", s_req, grid_end)
        elif k == "RIDGE20":
            scores[k], info[k] = ridge_scores("20d", s_req, grid_end)
        else:
            raise ValueError(f"unknown score source {k}; register others with ArenaData.add_scores")
        lap(f"scores_{k}")
        info[k] = {kk: v for kk, v in info[k].items() if kk != "grid"} | {
            "first": str(scores[k]["as_of"].min().date()) if len(scores[k]) else None,
            "last": str(scores[k]["as_of"].max().date()) if len(scores[k]) else None}
    firsts = [pd.Timestamp(df["as_of"].min()) for df in scores.values() if len(df)]
    if not firsts:
        raise ValueError("no scores in the requested range")
    start = s_req if start is not None else min(firsts)        # 显式给了起点就按它（等价性检验）；否则从第一个有打分的日子
    m0 = start - pd.Timedelta(days=history_days)
    px = sd.prices(m0) if prices_path is None else _prices(m0, Path(prices_path))
    end = pd.Timestamp(end) if end is not None else pd.Timestamp(px["trade_date"].max()).normalize()
    market = Market(px, m0, end)
    del px
    lap("prices_market")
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
        lap("turnover")
        fund, info["fundamentals"] = pit_fundamentals()
        lap("fundamentals_pit")
        f_ind = sorted((LAKE / "events").glob("index_member_all_2*.parquet"))
        ind = pd.read_parquet(f_ind[-1], columns=["ts_code", "l1_name", "in_date", "out_date"]) if f_ind else None
        info["industry_snapshot"] = f_ind[-1].name if f_ind else None
    ami = sd.amihud(start) if fwd_root is None else _amihud(start, end, Path(fwd_root))
    dv, st = sd.dividends(), sd.st_intervals()
    ix = sd.indexes(start - pd.Timedelta(days=400), end)
    lap("amihud_dividends_st_index")
    data = ArenaData(market, scores, amihud=ami, dividends=dv, st=st, index=ix, turnover=turnover, fundamentals=fund,
                     industry=ind, info=info | {"start": str(start.date()), "end": str(end.date()),
                                                "history_days": history_days, "market_first": str(market.cal[0].date())})
    lap("arena_data")
    return data
