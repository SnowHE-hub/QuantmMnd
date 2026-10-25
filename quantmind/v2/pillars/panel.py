"""quantmind.v2.pillars.panel — 一批决策日共用的数据上下文（宽表 + 预处理过的事件表）.

做法：对一批决策日 targets（例如一年的周频网格），一次性读入 [最早决策日 − 回看窗口, 最晚决策日] 的数据，
股票 = 各决策日研究池的并集 + 额外请求的股票；行情类做成"交易日 × 股票"的 numpy 宽表（行 = 交易日历，不是"有行情的日子"，
窗口一律按交易日计）。各维特征在每个决策日 D 只取宽表第 0..pos(D) 行、事件表只取 avail <= D 的记录，
所以同一批里较晚决策日的数据不会进入较早决策日的特征（测试 test_batch_equals_single 验证）。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from quantmind.v2.pillars.common import (
    Calendar,
    avail_cninfo,
    avail_date_only,
    avail_trade_lag,
    research_pool,
    to_ts,
)
from quantmind.v2.pillars.sources import Sources

DB_COLS = ["pe_ttm", "pb", "ps_ttm", "dv_ttm", "turnover_rate_f", "volume_ratio", "total_mv", "circ_mv", "float_share"]
INST = "机构专用"


def _wide(df: pd.DataFrame, col: str, dates: pd.DatetimeIndex, tickers: list[str]) -> np.ndarray:
    if df.empty:
        return np.full((len(dates), len(tickers)), np.nan)
    w = df.pivot(index="trade_date", columns="ts_code", values=col)
    return w.reindex(index=dates, columns=tickers).to_numpy(dtype="float64")


def ffill_rows(a: np.ndarray, limit: int) -> np.ndarray:
    """沿时间（行）向前填充，最多 limit 行（停牌期间沿用最后一个收盘，超过 limit 行仍为空）。"""
    out = pd.DataFrame(a).ffill(limit=limit).to_numpy()
    return out


class Ctx:
    """targets：交易日列表；extra：额外请求的股票；pools：可选 {D: [研究池]}（测试用），缺省调 common.research_pool。"""

    def __init__(self, src: Sources, targets, extra=(), cfg: dict | None = None, pools: dict | None = None):
        from quantmind.v2.pillars.common import load_cfg
        self.cfg = cfg or load_cfg()
        self.src = src
        self.cal = Calendar.load(src.lake)
        self.targets = sorted({pd.Timestamp(t).normalize() for t in targets})
        bad = [t for t in self.targets if not self.cal.is_open(t)]
        if bad:
            raise ValueError(f"not trading days: {[str(b.date()) for b in bad]}")
        self.extra = sorted(set(extra))
        self.pools, self.pool_src = {}, {}
        for t in self.targets:
            if pools is not None:
                self.pools[t], self.pool_src[t] = sorted(pools[t]), "given"
            else:
                self.pools[t], self.pool_src[t] = research_pool(t)
        self.tickers = sorted(set().union(*[set(v) for v in self.pools.values()]) | set(self.extra))
        P = self.cfg["panel"]
        # 回看不超过交易日历起点（数据湖 2019-01-02 起；2021 年的"三年分位"实际只有约 2 年历史，min_obs 照常要求）
        i0 = int(np.searchsorted(self.cal.days.values, self.targets[0].to_datetime64()))
        lo = self.cal.days[max(0, i0 - int(P["lookback_trading_days"]))]
        hi = self.targets[-1]
        self.lo, self.hi = lo, hi
        self.dates = self.cal.between(lo, hi)
        self.pos = {d: i for i, d in enumerate(self.dates)}
        self.col = {t: j for j, t in enumerate(self.tickers)}
        self._load_bars(lo, hi)
        self._load_events(hi)

    # ------------------------------------------------ 行情类宽表
    def _load_bars(self, lo, hi) -> None:
        src, D, T = self.src, self.dates, self.tickers
        lim = int(self.cfg["panel"]["suspension_ffill_td"])
        px = src.prices(lo, hi, T).drop_duplicates(["trade_date", "ts_code"], keep="last")
        w = {c: _wide(px, c, D, T) for c in ("open", "high", "low", "close", "pre_close", "vol", "amount", "adj_factor")}
        har_lo = self.targets[0] - pd.Timedelta(days=int(self.cfg["price"]["har_calendar_lookback_days"]))
        self.px_long = px.loc[px["trade_date"] >= har_lo, ["ts_code", "trade_date", "close", "adj_factor"]].reset_index(drop=True)
        del px
        adj = ffill_rows(w["adj_factor"], len(D))
        self.traded = np.isfinite(w["close"]) & (np.nan_to_num(w["vol"]) > 0)
        self.close = w["close"]
        self.close_ff = ffill_rows(w["close"], lim)
        self.adj = adj
        self.c_adj = w["close"] * adj                       # 复权收盘（停牌日为空）
        self.c_adj_ff = ffill_rows(self.c_adj, lim)          # 停牌最多沿用 lim 个交易日
        self.h_adj, self.l_adj = w["high"] * adj, w["low"] * adj
        self.open, self.high, self.low, self.pre_close = w["open"], w["high"], w["low"], w["pre_close"]
        self.amount = w["amount"]                            # 千元（Tushare 日线口径）
        self.amount_yuan = w["amount"] * 1000.0
        db = src.daily_basic(lo, hi, T, DB_COLS).drop_duplicates(["trade_date", "ts_code"], keep="last")
        self.db = {c: _wide(db, c, D, T) for c in DB_COLS}
        del db
        lim_t = src.bar_table("stk_limit", ["up_limit", "down_limit"], lo, hi, T).drop_duplicates(["trade_date", "ts_code"])
        self.up_limit, self.down_limit = _wide(lim_t, "up_limit", D, T), _wide(lim_t, "down_limit", D, T)
        mf = src.bar_table("moneyflow", ["buy_lg_amount", "buy_elg_amount", "sell_lg_amount", "sell_elg_amount"], lo, hi, T)
        mf = mf.drop_duplicates(["trade_date", "ts_code"], keep="last")
        mf["main_net"] = mf["buy_lg_amount"] + mf["buy_elg_amount"] - mf["sell_lg_amount"] - mf["sell_elg_amount"]
        self.mf_main = _wide(mf, "main_net", D, T)          # 万元
        self.mf_present = np.isfinite(self.mf_main)
        mg = src.margin(lo, hi, T).drop_duplicates(["trade_date", "ts_code"], keep="last")
        mlim = int(self.cfg["flow"]["margin_ffill_td"])
        self.margin_present = np.isfinite(_wide(mg, "rzye", D, T))
        self.rzye = ffill_rows(_wide(mg, "rzye", D, T), mlim)
        self.rzmre = _wide(mg, "rzmre", D, T)
        self.margin_lag = int(self.cfg["pit"]["margin_lag_trading_days"])
        tl = src.bar_table("top_list", ["net_amount", "l_amount"], lo, hi, T)
        tl = tl.sort_values(["trade_date", "ts_code", "l_amount"]).drop_duplicates(["trade_date", "ts_code"], keep="last")
        self.toplist_net = _wide(tl, "net_amount", D, T)    # 元；同一天多个上榜原因取龙虎榜成交额最大的一条
        ti = src.bar_table("top_inst", ["exalter", "buy", "sell", "net_buy", "reason"], lo, hi, T)
        ti = ti.drop_duplicates(["trade_date", "ts_code", "reason", "exalter", "buy", "sell"])
        ti["tot"] = ti["buy"].fillna(0) + ti["sell"].fillna(0)
        ti["inst_net"] = np.where(ti["exalter"].astype(str) == INST, ti["net_buy"].fillna(0), 0.0)
        g = ti.groupby(["trade_date", "ts_code", "reason"], sort=True)[["tot", "inst_net"]].sum().reset_index()
        g = g.sort_values(["trade_date", "ts_code", "tot", "reason"]).drop_duplicates(["trade_date", "ts_code"], keep="last")
        self.inst_net = _wide(g, "inst_net", D, T)          # 元；同一天多个原因取席位成交合计最大的一组
        del ti, g, tl, mf, mg, lim_t
        ix = src.index_close(lo, hi, [self.cfg["price"]["beta_index"]])
        self.idx_close = ix.reindex(D)[self.cfg["price"]["beta_index"]].to_numpy(dtype="float64") \
            if self.cfg["price"]["beta_index"] in ix.columns else np.full(len(D), np.nan)

    # ------------------------------------------------ 事件类（逐条可用日 avail）
    def _load_events(self, hi) -> None:
        src, cal, T, cfg = self.src, self.cal, self.tickers, self.cfg
        fin = {}
        F = cfg["fundamental"]
        for t, cols in [*F["statements"].items(), ("fina_indicator", F["indicators"])]:
            x = src.fin(t, cols, T, hi)
            rule = "first" if t == "fina_indicator" else "latest"      # 与 Sources.fin 的说明一致（不依赖 attrs，测试注入后也成立）
            x["avail"] = cal.next_after(x["ann"], lag=1)        # 可用日依据之后第一个交易日（规则 1）
            x = x.dropna(subset=["avail", "end"])
            # 排序后"同一期在 avail <= as_of 里取最后一行"就是该表的版本规则（fundamental.versions_at）：
            # latest：可用日依据最晚的一版，并列取 _tie 最小；first：原始 ann_date 最早的一版，并列取 _tie 最小（与 arena 相同）
            if rule == "latest":
                x = x.sort_values(["ts_code", "end", "ann", "_tie"], ascending=[True, True, True, False], kind="mergesort")
            else:
                x = x.sort_values(["ts_code", "end", "ann_date", "_tie"], ascending=[True, True, False, False], kind="mergesort")
            fin[t] = x.reset_index(drop=True)
        self.fin = fin
        ev = {}
        for api, cols in (("forecast", ["end_date", "type", "p_change_min", "p_change_max"]),
                          ("express", ["end_date", "n_income", "yoy_net_profit"]),
                          ("fina_audit", ["end_date", "audit_result"]),
                          ("stk_holdertrade", ["holder_name", "in_de", "change_vol", "change_ratio"]),
                          ("repurchase", ["proc", "exp_date", "amount"]),
                          ("stk_holdernumber", ["end_date", "holder_num"])):
            x = src.events(api, cols, T, "ann_date", None, hi)
            x["avail"] = avail_date_only(x["ann_date"], cal)
            ev[api] = x.dropna(subset=["avail"]).reset_index(drop=True)
        ev["stk_holdertrade"] = ev["stk_holdertrade"].drop_duplicates(
            ["ts_code", "ann_date", "holder_name", "in_de", "change_vol"]).reset_index(drop=True)
        ps = src.events("pledge_stat", ["pledge_ratio"], T, "end_date", None, hi)
        ps["avail"] = avail_trade_lag(ps["end_date"], cal, int(cfg["pit"]["pledge_lag_trading_days"]))
        ev["pledge_stat"] = ps.dropna(subset=["avail"]).reset_index(drop=True)
        sf = src.share_float_agg(T, self.targets[0], hi)
        sf["avail"] = avail_date_only(sf["ann_date"], cal)
        sf["fdate"] = to_ts(sf["float_date"])
        ev["share_float"] = sf.dropna(subset=["avail", "fdate"]).reset_index(drop=True)
        self.ev = ev
        self.st = src.st_intervals()
        self.sw = src.sw_members()
        lo_ann = self.targets[0] - pd.Timedelta(days=int(cfg["events"]["ann_lookback_days"]))
        ann, self.ann_cov = src.ann_events(lo_ann, hi, T)
        day, av = avail_cninfo(ann["publish_ts_bj"], cal, cfg["pit"]["cninfo_intraday_cutoff"])
        ann["ann_day"], ann["avail"] = day, av
        from quantmind.v2.pillars.events import ann_flags
        self.ann = ann_flags(ann.dropna(subset=["avail"]).reset_index(drop=True), cfg)
        self.ann_lo = lo_ann

    # ------------------------------------------------ 取数工具
    def rows_for(self, d: pd.Timestamp) -> list[str]:
        return sorted(set(self.pools[d]) | set(self.extra))

    def win(self, a: np.ndarray, i: int, w: int) -> np.ndarray:
        """宽表第 i 行（含）往前 w 行的窗口。"""
        return a[max(0, i - w + 1): i + 1]
