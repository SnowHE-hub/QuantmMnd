"""M1：11-25 决策材料的止损历史影响（只读研究期，as_of ≤ 2026-10-09）.

规则与正式纸面账户相同（ENS20、周频网格每 4 期、2N 缓冲、次日开盘、formal.yaml 费用、T-052 模拟器），只多一层止损。
止损用子类和日终钩子实现，不改 sim_account。结果是探索性的：方案多、样本是看过的研究期，不是确认性结论。

用法：PYTHONPATH=. python scripts/v2/m1_stop_study.py
"""
from __future__ import annotations

import importlib.util
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from quantmind.line_a.sim_account import AccountSimulator, Market, SimConfig
from quantmind.research.gpu.metrics import moving_block_bootstrap, two_sided_ci

REPO = Path(__file__).resolve().parents[2]
ROOT = Path("/home/lenovo/projects/quantmind")
OUT = REPO / "docs/v2/prereg/M1_stop_study.json"
TIERS = {"10 万档规则（N=10，主板+创业板）": (1e5, 10, ("MAIN", "CHINEXT")),
         "100 万档规则（N=30，全板块）": (1e6, 30, ("MAIN", "CHINEXT", "STAR", "BSE")),
         "1000 万档规则（N=100，全板块）": (1e7, 100, ("MAIN", "CHINEXT", "STAR", "BSE"))}
OPTIONS = {"无止损（现规则）": {}, "个股 −10%": {"stock": 0.10}, "个股 −15%": {"stock": 0.15}, "个股 −20%": {"stock": 0.20},
           "组合 −10%": {"port": 0.10}, "组合 −15%": {"port": 0.15}, "组合 −20%": {"port": 0.20}}


class _DayHook(list):
    def __init__(self, on_append):
        super().__init__()
        self._on = on_append

    def append(self, x):
        super().append(x)
        self._on(x)


class StopSim(AccountSimulator):
    """日终检查止损，下一个交易日开盘卖出（走原有的成交逻辑：跌停卖不出就留到下一天）。卖出的钱留作现金，到下一个调仓日才再买。

    stock：收盘相对买入开盘价（复权）跌到 −x，卖这一只。
    port：账户从本调仓段最高点回撤到 −x，全部卖出。
    """

    def __init__(self, *a, stock: float | None = None, port: float | None = None, **k):
        super().__init__(*a, **k)
        self.stock, self.port = stock, port
        self.entry: dict[str, float] = {}
        self.peak: float | None = None
        self.halted = False
        self.n_stock_stops, self.n_port_stops = 0, 0
        self.nav_rows = _DayHook(self._on_day)
        self._rebal_set = set(self.rebal)

    def _sell(self, d, names: list[str]) -> None:
        open_sells = {o["ticker"] for o in self.pending if o["side"] == "sell"}
        slip = self._slip(d, names)
        for t in names:
            self.pending = [o for o in self.pending if not (o["ticker"] == t and o["side"] == "buy")]
            if t not in open_sells:
                self.pending.append({"side": "sell", "ticker": t, "decided": d, "value": 0.0, "sell_all": True,
                                     "slip_bp": slip.get(t, self.cfg.tiers.small_bp), "expiry": None, "rank": -1})

    def _on_day(self, row: dict) -> None:
        d = row["date"]
        for t in list(self.entry):
            if t not in self.pos:
                del self.entry[t]
        for t, p in self.pos.items():
            if t not in self.entry and p.last_buy == d:
                self.entry[t] = float(self.open.at[d, t] * self.adj.at[d, t])
        if d in self._rebal_set:
            self.peak, self.halted = float(row["equity"]), False
            return
        if self.port is not None and self.peak is not None:
            self.peak = max(self.peak, float(row["equity"]))
            if not self.halted and row["equity"] / self.peak - 1 <= -self.port and self.pos:
                self.halted = True
                self.n_port_stops += 1
                self.pending = [o for o in self.pending if o["side"] != "buy"]
                self._sell(d, list(self.pos))
        if self.stock is not None:
            hit = [t for t, ref in self.entry.items() if t in self.pos and ref > 0
                   and float(self.adjc_ffill.at[d, t]) / ref - 1 <= -self.stock]
            if hit:
                self.n_stock_stops += len(hit)
                self._sell(d, hit)
                for t in hit:
                    self.entry[t] = 0.0                 # 已触发，不重复计数


def _load():
    p = REPO / "scripts/v2/ens_forward_history.py"
    spec = importlib.util.spec_from_file_location("efh", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    ep = m._eval_primary()
    _meta, ens, _r = m._scores(ROOT, "20d", ep)
    s = ens.dropna().rename("score").reset_index()
    del _meta, ens, _r
    start, end = pd.Timestamp(s["as_of"].min()), pd.Timestamp("2026-10-09")
    import pyarrow.dataset as pds
    cols = ["ts_code", "trade_date", "open", "high", "low", "close", "pre_close", "vol", "amount", "adj_factor"]
    px = pds.dataset(ROOT / "data/raw/alpha_prices_panel_v6_20261009.parquet").to_table(
        columns=cols, filter=pds.field("trade_date") >= start - pd.Timedelta(days=150)).to_pandas()
    market = Market(px, start, end)
    del px
    amihud = pd.read_parquet(ROOT / "data/panel/alpha_panel_weekly_v6_1.parquet", columns=["amihud_illiquidity"])
    dv = pd.read_parquet(sorted((ROOT / "data/lake/events").glob("dividend_2*.parquet"))[-1],
                         columns=["ts_code", "div_proc", "ex_date", "cash_div_tax", "stk_div"])
    dv = dv[pd.to_datetime(dv["ex_date"].astype(str), errors="coerce") <= end]
    from quantmind.line_a.challengers import _st_names
    st = _st_names(ROOT / "data/lake")
    st = st[st["name"].astype(str).str.contains("ST")][["ts_code", "s", "e"]]
    return s, market, amihud, dv, st, start, end


def _metrics(r: dict) -> dict:
    nav = r["nav"]
    eq = nav["equity"]
    ret = eq.pct_change().dropna()
    roll = lambda n: float((eq / eq.shift(n) - 1).min())   # noqa: E731
    s = r["summary"]
    bench = nav["bench_pool_ew"]
    yr = {str(y): float(g.iloc[-1] / g.iloc[0] - 1) for y, g in eq.groupby(eq.index.year)}
    ybench = {str(y): float(g.iloc[-1] / g.iloc[0] - 1) for y, g in bench.groupby(bench.index.year)}
    return {"ann_return": s["ann_return"], "total_return": s["total_return"], "bench_pool_ew_return": s["bench_pool_ew_return"],
            "max_drawdown": s["max_drawdown"], "max_rel_drawdown": s["max_rel_drawdown"], "vol_ann": s["vol_ann"], "ir_vs_pool": s["ir_vs_pool"],
            "worst_20d": roll(20), "worst_60d": roll(60), "turnover_x": s["turnover_x"], "cost_share_of_aum": s["cost_share_of_aum"],
            "avg_cash_share": s["avg_cash_share"], "by_year": yr, "bench_by_year": ybench, "days": len(eq), "start": str(eq.index[0].date()),
            "end": str(eq.index[-1].date()), "n_cannot_afford": s["n_cannot_afford_one_lot"], "_ret": ret}


def main() -> None:
    ex = yaml.safe_load((REPO / "configs/line_a_v2/formal.yaml").read_text(encoding="utf-8"))["execution"]
    s, market, amihud, dv, st, start, end = _load()
    print("loaded", len(s), start, end, flush=True)
    res: dict = {"note": "探索性：研究期已看过，方案多，只描述。不写入任何配置。", "start": str(start.date()), "end": str(end.date()), "tiers": {}}
    for tname, (aum, n, boards) in TIERS.items():
        base_ret = None
        res["tiers"][tname] = {}
        for oname, opt in OPTIONS.items():
            t0 = time.time()
            cfg = SimConfig(aum=aum, top_n=n, rebalance_step=4, buffer_mult=2.0, exec_price=ex["price"], commission_rate=ex["commission_rate"],
                            min_commission=ex["min_commission"], transfer_rate=ex["transfer_rate"], participation=ex["participation"],
                            boards=frozenset(boards))
            sim = StopSim(s, market, cfg, start=start, end=end, amihud=amihud, dividends=dv, st_intervals=st, **opt)
            m = _metrics(sim.run())
            ret = m.pop("_ret")
            m |= {"n_stock_stops": sim.n_stock_stops, "n_port_stops": sim.n_port_stops}
            if base_ret is None:
                base_ret = ret
            else:
                d = (ret - base_ret.reindex(ret.index)).dropna().to_numpy()
                m["ann_diff_vs_none"] = float(d.mean() * 252)
                m["ann_diff_ci95"] = two_sided_ci(moving_block_bootstrap(d, 20, 2000, 0) * 252, 0.95)
            res["tiers"][tname][oname] = m
            OUT.write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str) + "\n", encoding="utf-8")
            print(tname, oname, round(m["ann_return"], 4), round(m["max_drawdown"], 4), m["n_stock_stops"], m["n_port_stops"],
                  f"{time.time() - t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
