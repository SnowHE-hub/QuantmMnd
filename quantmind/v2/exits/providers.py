"""quantmind.v2.exits.providers — 评分与市场态势的提供者接口（Protocol）+ 临时实现（明确标注 interim）.

ScoreProvider.cross_section(as_of) → DataFrame | None：index = ticker，列 score / pct（0–100，越高越看好）；
  attrs：score_date / source / interim / evidence_id。
  临时实现 InterimEns20Provider：
  - as_of 当天或之前最近一个运行日（最多早 max_staleness_td 个交易日）的 F3 ENS 20 日（api_analytics.day_outputs(d)['ens_20d']）；
  - 没有可用运行日时，研究期冻结日（FREEZE）及之前的日期用 T-030 样本外四族排名平均（与 T-052 的 ENS20 相同），
    as_of 离冻结日不超过 max_staleness_td 个交易日也可以用冻结日的分数；
  - 风险分档用本地按时点计算的 60 日波动 / 250 日 beta（见 risk_cross_section）；f5c 风险卡有这只股票时把它的
    beta_252 / vol_60_ann 和证据编号附上（R8 的高 beta 判断优先用风险卡的 beta）。
  Alpha 的四维评分交付后实现同一个接口替换（configs/v2/exits.yaml 的 scores.provider）。
RegimeProvider.regime(as_of) → RegimeInfo。临时实现 MMarketRegimeProvider：读每日运行的 m_market JSON（day_outputs(d)['m']）；
  没有运行日时用同一个函数 quantmind.line_a.m_market.market_state 按时点重算。分类规则见 classify_market（临时规则，未验证）。
  Alpha 的 quantmind.v2.regime 交付后实现同一个接口替换。
其他按时点的辅助读取：候选池（研究池 / 成交额前 1500）、ST 名单、涨跌停价。全部只读。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Protocol

import numpy as np
import pandas as pd

from quantmind.v2.exits.schema import RegimeInfo

ROOT = Path("/home/lenovo/projects/quantmind")
OUT = ROOT / "data/line_a_v2"
LAKE = ROOT / "data/lake"
FREEZE = pd.Timestamp("2026-10-09")     # = quantmind.line_a.f8_books.FREEZE（T-030 / T-034 研究期冻结日；不导入 f8_books 以免
                                        # 连带导入 nav_engine）；tests/v2/test_exits_expected.py 核对两者相等


class ScoreProvider(Protocol):
    name: str
    interim: bool

    def cross_section(self, as_of) -> pd.DataFrame | None: ...


class RegimeProvider(Protocol):
    name: str

    def regime(self, as_of) -> RegimeInfo: ...


def run_dates(out: Path = OUT) -> list[pd.Timestamp]:
    base = out / "runs"
    return sorted(pd.Timestamp(p.name) for p in base.iterdir() if p.is_dir() and p.name[:2] == "20"
                  and any(p.glob("day_*.json"))) if base.exists() else []


def day_outputs(d) -> dict | None:
    from quantmind.line_a import api_analytics as aa
    try:
        return aa.day_outputs(str(pd.Timestamp(d).date()))
    except FileNotFoundError:
        return None


# ---------------------------------------------------------------------------- 评分
class InterimEns20Provider:
    name = "interim_ens20"
    interim = True

    def __init__(self, trading_days: pd.DatetimeIndex, max_staleness_td: int = 5, *, runs: list | None = None):
        self.td = trading_days
        self.max_stale = int(max_staleness_td)
        self.runs = run_dates() if runs is None else runs
        self._cache: dict = {}

    def _stale(self, a, b) -> int:
        return int(self.td.searchsorted(b, side="right") - self.td.searchsorted(a, side="right"))

    def cross_section(self, as_of) -> pd.DataFrame | None:
        d = pd.Timestamp(as_of).normalize()
        if d in self._cache:
            return self._cache[d]
        out = None
        prev = [r for r in self.runs if r <= d]
        if prev and self._stale(prev[-1], d) <= self.max_stale:
            o = day_outputs(prev[-1]) or {}
            if "ens_20d" in o:
                s = pd.read_parquet(o["ens_20d"], columns=["ticker", "ENS"]).set_index("ticker")["ENS"].dropna()
                out = self._frame(s, prev[-1], "F3 ENS 20 日（每日运行，冻结模型包）", f"f3:ens_20d:{prev[-1].date()}",
                                  Path(o["ens_20d"]).name)
        # 样本外分数只到研究期冻结日 FREEZE：as_of 离 FREEZE 不超过 scores.max_staleness_td 个交易日才用（不另设天数）
        if out is None and self._stale(min(d, FREEZE), d) <= self.max_stale:
            from quantmind.v2.exits.expected import oos_ens
            i = self.td.searchsorted(min(d, FREEZE), side="right") - 1
            for k in range(self.max_stale + 1):
                if i - k < 0:
                    break
                day = self.td[i - k]
                if self._stale(day, d) > self.max_stale:
                    break
                s = oos_ens([day])
                if len(s):
                    out = self._frame(s.set_index("ticker")["score"], day, "T-030 样本外四族排名平均（= T-052 ENS20）",
                                      f"t030:oos_ens20:{day.date()}", "data/gpu_v1/preds/{xgb,cat,tabm,seqfusion}_20d")
                    break
        self._cache[d] = out
        return out

    def _frame(self, s: pd.Series, day, source: str, eid: str, file: str) -> pd.DataFrame:
        f = pd.DataFrame({"score": s.astype(float)})
        f["pct"] = f["score"].rank(pct=True) * 100
        f.attrs = {"score_date": str(pd.Timestamp(day).date()), "source": source, "interim": True, "evidence_id": eid,
                   "file": file, "n": int(len(f))}
        return f


def risk_cards(as_of) -> pd.DataFrame | None:
    """as_of 当天运行的 f5c 风险卡（index = ticker）；没有就 None。"""
    o = day_outputs(as_of) or {}
    if "f5c" not in o:
        return None
    return pd.read_parquet(o["f5c"], columns=["ticker", "evidence_id", "beta_252", "vol_60_ann"]).set_index("ticker")


def risk_cross_section(prices, as_of, tickers, p: dict) -> pd.DataFrame:
    """60 日年化波动、250 日 beta（对 beta_index 的日收益，复权价），只用 as_of 及以前的数据。"""
    d = pd.Timestamp(as_of)
    close, adj = prices.m["close"].loc[:d], prices.m["adj"].loc[:d]
    cols = [t for t in dict.fromkeys(tickers) if t in close.columns]
    bw, vw = int(p["beta_window"]), int(p["vol_window"])
    px = (close[cols] * adj[cols]).tail(max(bw, vw) + 1)
    r = px.pct_change(fill_method=None).iloc[1:]
    rv = r.tail(vw)
    vol = rv.std() * np.sqrt(252)
    vol = vol.where(rv.count() >= int(p["vol_min_obs"]))
    idx = prices.index_close(p["beta_index"])
    beta = pd.Series(np.nan, index=cols)
    if idx is not None and len(r):
        rm = idx.reindex(px.index).pct_change(fill_method=None).iloc[1:].tail(bw).to_numpy()
        R = r.tail(bw).to_numpy()
        M = np.broadcast_to(rm[:, None], R.shape)
        mask = ~np.isnan(R) & ~np.isnan(M)
        n = mask.sum(0)
        with np.errstate(invalid="ignore", divide="ignore"):
            mr = np.where(mask, R, 0).sum(0) / n
            mm = np.where(mask, M, 0).sum(0) / n
            cov = np.where(mask, (R - mr) * (M - mm), 0).sum(0) / (n - 1)
            var = np.where(mask, (M - mm) ** 2, 0).sum(0) / (n - 1)
            b = cov / var
        beta = pd.Series(np.where(n >= int(p["beta_min_obs"]), b, np.nan), index=cols)
    return pd.DataFrame({"vol": vol.reindex(cols), "beta": beta})


def tercile_cuts(x: pd.Series) -> tuple[float, float] | None:
    v = x.dropna()
    if len(v) < 30:
        return None
    return float(v.quantile(1 / 3)), float(v.quantile(2 / 3))


def bucket(v, cuts) -> int | None:
    if cuts is None or v is None or v != v:
        return None
    return 0 if v < cuts[0] else (1 if v < cuts[1] else 2)


def candidate_universe(as_of, score_date: str | None) -> tuple[list[str], str]:
    """候选池：评分那天运行的研究池（F2 research_pool，PIT 成交额前 1500）；没有运行日时按价格面板 20 日平均成交额前 1500。"""
    for d in [x for x in (score_date, str(pd.Timestamp(as_of).date())) if x]:
        o = day_outputs(d) or {}
        if "f2" in o:
            f2 = pd.read_parquet(o["f2"])
            return sorted(f2.index[f2["domain"] == "research_pool"]), f"F2 研究池（{d}）"
    import pyarrow.dataset as pds

    from quantmind.line_a import api_analytics as aa
    d = pd.Timestamp(as_of)
    f = (pds.field("trade_date") > d - pd.Timedelta(days=45)) & (pds.field("trade_date") <= d)
    x = pds.dataset(aa._panel_file()).to_table(columns=["ts_code", "trade_date", "amount"], filter=f).to_pandas()
    last = sorted(x["trade_date"].unique())[-20:]
    adv = x[x["trade_date"].isin(last)].groupby("ts_code")["amount"].mean()
    return sorted(adv.sort_values(ascending=False).head(1500).index), "价格面板 20 日平均成交额前 1500（按时点）"


def st_on(as_of) -> tuple[set[str] | None, str]:
    """as_of 当天名称含 ST 的股票：有当天运行就用 F1 的 is_st，否则用 namechange 的区间（challengers._st_names，按生效日）。"""
    o = day_outputs(as_of) or {}
    if "f1" in o:
        f1 = pd.read_parquet(o["f1"], columns=["is_st"])
        return set(f1.index[f1["is_st"].astype(bool)]), f"F1（{pd.Timestamp(as_of).date()}）"
    try:
        from quantmind.line_a.challengers import _st_names
        n = _st_names(LAKE)
        n = n[n["name"].astype(str).str.contains("ST")]
        d = pd.Timestamp(as_of)
        return set(n.loc[(n["s"] <= d) & (n["e"] >= d), "ts_code"]), "namechange 区间（按生效日）"
    except (FileNotFoundError, IndexError, KeyError) as e:
        return None, f"ST 名单不可用：{type(e).__name__}"


def limits_on(as_of, tickers) -> pd.DataFrame:
    """交易所公布的当日涨跌停价（events/stk_limit 最新快照）；没有的股票不返回（调用方按规则计算并注明）。"""
    fs = sorted((LAKE / "events").glob("stk_limit_2*.parquet"))
    if not fs or not tickers:
        return pd.DataFrame(columns=["up_limit", "down_limit"])
    ymd = pd.Timestamp(as_of).strftime("%Y%m%d")
    x = pd.read_parquet(fs[-1], columns=["ts_code", "trade_date", "up_limit", "down_limit"],
                        filters=[("trade_date", "==", ymd), ("ts_code", "in", list(tickers))])
    x = x.drop_duplicates("ts_code", keep="last").set_index("ts_code")[["up_limit", "down_limit"]]
    x.attrs["source"] = f"{fs[-1].name}:{ymd}"
    return x


# ---------------------------------------------------------------------------- 态势
def classify_market(m: dict, p: dict) -> tuple[str, dict]:
    """临时态势规则：四个宽基指数里同时低于 MA20、MA60 的比例 ≥ min_share_below → 防御（再加沪深 300 的 20 日已实现波动
    三年分位 ≥ crisis_vol_pct3y → 危机）；同时高于两条均线的比例 ≥ min_share_above → 进攻；其余中性。"""
    tr = {k: v for k, v in (m.get("trend") or {}).items() if isinstance(v, dict) and "vs_ma20" in v and "vs_ma60" in v}
    if not tr:
        return "unknown", {"reason": "m_market 没有指数趋势"}
    below = [k for k, v in tr.items() if v["vs_ma20"] < 0 and v["vs_ma60"] < 0]
    above = [k for k, v in tr.items() if v["vs_ma20"] > 0 and v["vs_ma60"] > 0]
    vp = (m.get("volatility_hs300") or {}).get("realized_vol_20d_pct3y")
    det = {"indices": {k: {"vs_ma20": v["vs_ma20"], "vs_ma60": v["vs_ma60"]} for k, v in tr.items()},
           "share_below_both": len(below) / len(tr), "share_above_both": len(above) / len(tr), "hs300_vol20_pct3y": vp,
           "rule": {k: p[k] for k in ("min_share_below", "crisis_vol_pct3y", "min_share_above")}}
    if len(below) / len(tr) >= float(p["min_share_below"]):
        lab = "crisis" if vp is not None and vp >= float(p["crisis_vol_pct3y"]) else "defensive"
    elif len(above) / len(tr) >= float(p["min_share_above"]):
        lab = "offensive"
    else:
        lab = "neutral"
    return lab, det


class MMarketRegimeProvider:
    name = "m_market_fallback"

    def __init__(self, p: dict):
        self.p = p
        self._cache: dict = {}

    def regime(self, as_of) -> RegimeInfo:
        d = pd.Timestamp(as_of).normalize()
        if d in self._cache:
            return self._cache[d]
        o = day_outputs(d) or {}
        try:
            if "m" in o:
                m = json.loads(Path(o["m"]).read_text(encoding="utf-8"))
                src = f"每日运行 m_market（{Path(o['m']).name}）"
            else:
                from quantmind.line_a.m_market import market_state
                m = market_state(ROOT, d)
                src = "quantmind.line_a.m_market.market_state 按时点重算（当天没有每日运行）"
        except (FileNotFoundError, KeyError, ValueError, IndexError) as e:
            r = RegimeInfo("unknown", "m_market", True, {"reason": f"{type(e).__name__}: {e}"})
            self._cache[d] = r
            return r
        lab, det = classify_market(m, self.p)
        r = RegimeInfo(lab, src, True, det | {"as_of": m.get("as_of")}, [f"market:{d.date()}"])
        self._cache[d] = r
        return r
