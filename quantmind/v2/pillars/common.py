"""quantmind.v2.pillars.common — 四维特征共用的路径、交易日历、时点（PIT）规则、研究池、行业与百分位.

时点规则集中在这里（configs/v2/pillars.yaml 的 pit 段），各维特征只调用这里的函数，避免各写一套：
1. 只有日期的来源（财报、事件表、股东户数……）：公告日之后第一个交易日起可用（公告日当晚不用）；
2. 巨潮公告：多数只有日期（00:00:00），同 1；带时分且不晚于当日 15:00 的，当日（交易日）收盘起可用；
3. 两融：交易所次日才公布，trade_date 之后第 1 个交易日起可用；质押周度统计：end_date 之后第 2 个交易日起可用；
4. 行情类：trade_date 当日收盘后可用。
"可用日" avail 一律是交易日；特征在 as_of 只使用 avail <= as_of 的记录。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

ROOT = Path("/home/lenovo/projects/quantmind")
DATA = ROOT / "data"
LAKE = DATA / "lake"
# 产物根目录；QM_V2_OUT 只用于测试 / 冒烟时改写到临时目录
OUT = Path(os.environ.get("QM_V2_OUT", str(DATA / "line_a_v2" / "v2")))
PILLARS_OUT = OUT / "pillars"
REGIME_OUT = OUT / "regime"
# 公告分类缓存（算一次约 2 小时）：缺省跟随 PILLARS_OUT；冒烟 / 测试时可用 QM_V2_ANN_DIR 指回正式缓存（只读）
ANN_BASE = Path(os.environ.get("QM_V2_ANN_DIR", str(PILLARS_OUT / "ann_events")))
REPO = Path(__file__).resolve().parents[3]
CFG_PATH = REPO / "configs/v2/pillars.yaml"


@lru_cache(maxsize=8)
def _cfg(path: str, mtime: float) -> dict:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def load_cfg(path: Path = CFG_PATH) -> dict:
    return _cfg(str(path), Path(path).stat().st_mtime)


def cfg_hash(cfg: dict) -> str:
    return hashlib.sha256(json.dumps(cfg, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()[:12]


def git_head() -> str | None:
    try:
        return subprocess.run(["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                              timeout=10).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def latest(api: str, lake: Path = LAKE) -> Path | None:
    """事件表的每日快照取最新一份（sorted(glob)[-1]，与 event_monitor / tools_data 一致）。"""
    fs = sorted((lake / "events").glob(f"{api}_2*.parquet"))
    return fs[-1] if fs else None


def price_panel_path() -> Path:
    fs = sorted((DATA / "raw").glob("alpha_prices_panel_v6_2*.parquet"))
    if not fs:
        raise FileNotFoundError("alpha_prices_panel_v6_*.parquet")
    return fs[-1]


def to_ts(s: pd.Series) -> pd.Series:
    """YYYYMMDD 字符串 / 整数 / 时间戳 → 当日 00:00 的 Timestamp；非法值为 NaT。"""
    if pd.api.types.is_datetime64_any_dtype(s):
        return pd.to_datetime(s).dt.normalize()
    x = s.astype("string").str.replace("-", "", regex=False).str.slice(0, 8)
    return pd.to_datetime(x, format="%Y%m%d", errors="coerce")


def file_sig(p: Path | str, sha: bool = True) -> dict:
    """清单里记录输入文件：路径、大小、修改时间、sha256（按 路径+大小+修改时间 缓存，同一进程只算一次）。"""
    p = Path(p)
    st = p.stat()
    out = {"path": str(p), "size": st.st_size, "mtime": st.st_mtime}
    if sha:
        out["sha256"] = _sha(str(p), st.st_size, st.st_mtime)
    return out


@lru_cache(maxsize=512)
def _sha(path: str, size: int, mtime: float) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 22), b""):
            h.update(b)
    return h.hexdigest()


# ---------------------------------------------------------------- 交易日历
class Calendar:
    """交易日历（含未来：trade_cal_sse_future，用于"未来 N 个交易日"的解禁窗口）。"""

    def __init__(self, days: pd.DatetimeIndex):
        self.days = pd.DatetimeIndex(sorted(set(pd.to_datetime(days).normalize())))
        self._v = self.days.values

    @classmethod
    def load(cls, lake: Path = LAKE) -> Calendar:
        fut = lake / "trade_cal_sse_future.parquet"
        past = lake / "trade_cal_sse.parquet"
        return _calendar(str(past), past.stat().st_mtime, str(fut), fut.stat().st_mtime if fut.exists() else 0.0)

    def is_open(self, d) -> bool:
        d = pd.Timestamp(d).normalize().to_datetime64()
        i = np.searchsorted(self._v, d)
        return bool(i < len(self._v) and self._v[i] == d)

    def next_after(self, d, lag: int = 1) -> pd.Series:
        """d 之后第 lag 个交易日（d 本身不算）；lag=0 时为 d 当日（若不是交易日则取下一个交易日）。"""
        s = pd.Series(pd.to_datetime(d)).dt.normalize()
        ok = s.notna().to_numpy()
        out = np.full(len(s), np.datetime64("NaT"), dtype="datetime64[ns]")
        v = s[ok].to_numpy(dtype="datetime64[ns]")
        idx = np.searchsorted(self._v, v, side="right" if lag > 0 else "left") + max(lag - 1, 0)
        valid = idx < len(self._v)
        res = np.full(len(v), np.datetime64("NaT"), dtype="datetime64[ns]")
        res[valid] = self._v[idx[valid]]
        out[ok] = res
        return pd.Series(out, index=s.index)

    def prev_on_or_before(self, d) -> pd.Timestamp:
        i = np.searchsorted(self._v, pd.Timestamp(d).to_datetime64(), side="right") - 1
        if i < 0:
            raise ValueError(f"no trading day on or before {d}")
        return pd.Timestamp(self._v[i])

    def shift(self, d, n: int) -> pd.Timestamp:
        """交易日 d 向前（n<0）或向后（n>0）数 n 个交易日；d 不是交易日时先取其后第一个交易日。"""
        i = np.searchsorted(self._v, pd.Timestamp(d).to_datetime64(), side="left")
        j = i + n
        if not 0 <= j < len(self._v):
            raise ValueError(f"calendar does not cover {d} {n:+d} trading days")
        return pd.Timestamp(self._v[j])

    def between(self, lo, hi) -> pd.DatetimeIndex:
        return self.days[(self.days >= pd.Timestamp(lo)) & (self.days <= pd.Timestamp(hi))]


@lru_cache(maxsize=2)
def _calendar(past: str, m1: float, fut: str, m2: float) -> Calendar:
    days = pd.DatetimeIndex(pd.to_datetime(pd.read_parquet(past)["cal_date"].astype(str)))
    if m2:
        f = pd.DatetimeIndex(pd.to_datetime(pd.read_parquet(fut)["cal_date"].astype(str)))
        days = days.union(f[f > days.max()])
    return Calendar(days)


def avail_date_only(dates: pd.Series, cal: Calendar) -> pd.Series:
    """规则 1：只有日期的记录，公告日之后第一个交易日可用。"""
    return cal.next_after(to_ts(dates), lag=1)


def avail_trade_lag(dates: pd.Series, cal: Calendar, lag: int) -> pd.Series:
    """规则 3 / 4：交易日 trade_date 之后第 lag 个交易日可用（lag=0：当日）。"""
    return cal.next_after(to_ts(dates), lag=lag) if lag > 0 else to_ts(dates)


def avail_cninfo(publish_ts_bj: pd.Series, cal: Calendar, cutoff: str) -> tuple[pd.Series, pd.Series]:
    """规则 2：返回 (公告日期, 可用日)。带时分（非 00:00:00）且 <= cutoff 且当日为交易日 → 当日；否则下一个交易日。"""
    ts = pd.to_datetime(publish_ts_bj.astype(str).str.slice(0, 19), format="%Y-%m-%dT%H:%M:%S", errors="coerce")
    day = ts.dt.normalize()
    tod = ts - day
    cut = pd.Timedelta(cutoff)
    has_time = tod > pd.Timedelta(0)
    nxt = cal.next_after(day, lag=1)
    same = cal.next_after(day, lag=0)
    intraday = (has_time & (tod <= cut) & (same == day)).to_numpy()
    return day, pd.Series(np.where(intraday, day.to_numpy(), nxt.to_numpy()), index=day.index)


# ---------------------------------------------------------------- 研究池（PIT）
def research_pool(as_of) -> tuple[list[str], str]:
    """as_of 的研究池（PIT 入池 ∩ 按时点 adv20 前 1500，去掉数据不足域）。
    优先读当日每日运行的 F2 产物；没有时（2026-10-09 及以前的历史）用模型输入 meta 的 top1500
    + f2f4.support_domains（每日运行生成 F2 用的同一个函数）。两者都没有就报错，不猜。"""
    from quantmind.line_a.api_analytics import research_pool as rp_runs
    from quantmind.line_a.f2f4 import support_domains
    d = pd.Timestamp(as_of)
    try:
        return rp_runs(str(d.date())), "runs_f2"
    except FileNotFoundError:
        pass
    try:
        dom = support_domains(ROOT, d)
    except (FileNotFoundError, ValueError) as e:
        raise FileNotFoundError(f"no research pool for {d.date()}: {e}") from e
    return sorted(dom.index[dom["domain"] == "research_pool"]), "model_meta_support_domains"


def st_intervals(lake: Path = LAKE) -> pd.DataFrame:
    """ST / *ST / 退 的名称生效区间（challengers._st_names：namechange_full + namechange 最新快照）。"""
    from quantmind.line_a.challengers import _st_names
    n = _st_names(lake)
    return n[["ts_code", "name", "start_date", "s", "e"]].reset_index(drop=True)


def sw_members(lake: Path = LAKE) -> pd.DataFrame:
    """申万一级行业的成员区间（index_member_all 最新快照的 in_date / out_date），按时点取行业用。"""
    p = latest("index_member_all", lake)
    if p is None:
        raise FileNotFoundError("index_member_all snapshot")
    m = pd.read_parquet(p, columns=["ts_code", "l1_name", "in_date", "out_date"])
    m["s"] = to_ts(m["in_date"])
    m["e"] = to_ts(m["out_date"])
    return m.dropna(subset=["s"]).reset_index(drop=True)


def sw_l1_on(members: pd.DataFrame, d) -> pd.Series:
    """d 当日生效的申万一级行业（in_date <= d < out_date）。同一只股票同日多条时取 in_date 最晚的一条。"""
    d = pd.Timestamp(d)
    a = members[(members["s"] <= d) & (members["e"].isna() | (members["e"] > d))]
    return a.sort_values(["ts_code", "s"]).drop_duplicates("ts_code", keep="last").set_index("ts_code")["l1_name"]


def industry_tushare(lake: Path = LAKE) -> pd.Series:
    """Tushare 行业（stock_basic_full_merged 最新快照）。是当前快照、不是按时点的历史行业，只用于展示。"""
    fs = sorted(lake.glob("stock_basic_full_merged_2*.parquet"))
    sb = pd.read_parquet(fs[-1], columns=["ts_code", "industry"])
    return sb.drop_duplicates("ts_code", keep="last").set_index("ts_code")["industry"]


# ---------------------------------------------------------------- 相对参照组的百分位
def pct_vs_ref(values: pd.Series, ref: pd.Series) -> pd.Series:
    """values 中每个值在参照组 ref（例如当日研究池）里的中位秩百分位 ∈ [0, 1]：
    (#ref < v + #ref <= v) / (2·n_ref)。参照组固定为研究池，额外请求的股票不改变池内股票的百分位（结果与请求无关）。"""
    r = np.sort(ref.dropna().to_numpy(dtype=float))
    out = pd.Series(np.nan, index=values.index, dtype=float)
    if len(r) == 0:
        return out
    v = values.to_numpy(dtype=float)
    ok = np.isfinite(v)
    lo = np.searchsorted(r, v[ok], side="left")
    hi = np.searchsorted(r, v[ok], side="right")
    out[ok] = (lo + hi) / (2.0 * len(r))
    return out


def pct_vs_ref_grouped(values: pd.Series, groups: pd.Series, ref_mask: pd.Series, min_peers: int) -> pd.Series:
    """按组（行业）计算 pct_vs_ref：参照组 = 同组且 ref_mask 为真的股票；同组参照少于 min_peers 时为空。"""
    out = pd.Series(np.nan, index=values.index, dtype=float)
    g = groups.reindex(values.index)
    rm = ref_mask.reindex(values.index).fillna(False).astype(bool)
    for k, idx in g.groupby(g).groups.items():
        ref = values.loc[idx][rm.loc[idx]].dropna()
        if len(ref) >= min_peers:
            out.loc[idx] = pct_vs_ref(values.loc[idx], ref)
    return out


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    tmp.replace(path)


def write_parquet(path: Path, df: pd.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp.parquet")
    df.to_parquet(tmp)
    tmp.replace(path)


def write_new(path: Path, df: pd.DataFrame) -> bool:
    """只写新文件：已存在就不写（产物按 rule_version 分目录，规则变了换目录，不覆盖旧产物）。返回是否写入。"""
    if path.exists():
        return False
    write_parquet(path, df)
    return True
