"""M1：11-25 决策材料的止损历史影响（只读研究期，as_of ≤ 2026-10-09）.

规则与正式纸面账户相同（ENS20、周频网格每 4 期、2N 缓冲、次日开盘、formal.yaml 费用、T-052 模拟器），只多一层止损。
止损用子类和日终钩子实现，不改 sim_account。结果是探索性的：方案多、样本是看过的研究期，不是确认性结论。

用法：PYTHONPATH=. python scripts/v2/m1_stop_study.py            # 相位 0（与纸面账户同相位），写 M1_stop_study.json
      PYTHONPATH=. python scripts/v2/m1_stop_study.py --phases   # 全部 4 个调仓相位，写 M1_stop_study_phases.json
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
OUT_PHASES = REPO / "docs/v2/prereg/M1_stop_study_phases.json"
EVENT = ("2024-01-01", "2024-03-31")                     # 找 2024 年 2 月所在的调仓段
TIERS = {"10 万档规则（N=10，主板+创业板）": (1e5, 10, ("MAIN", "CHINEXT")),
         "100 万档规则（N=30，全板块）": (1e6, 30, ("MAIN", "CHINEXT", "STAR", "BSE")),
         "1000 万档规则（N=100，全板块）": (1e7, 100, ("MAIN", "CHINEXT", "STAR", "BSE"))}
OPTIONS = {"无止损（现规则）": {}, "个股 −10%": {"stock": 0.10}, "个股 −15%": {"stock": 0.15}, "个股 −20%": {"stock": 0.20},
           "组合 −10%": {"port": 0.10}, "组合 −15%": {"port": 0.15}, "组合 −20%": {"port": 0.20}}


LOAD_INFO: dict = {}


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
    LOAD_INFO["rows_label_missing_with_score"] = int((_meta["y"].isna() & ens.notna()).sum())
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


def _cfg(ex: dict, aum: float, n: int, boards: tuple) -> SimConfig:
    return SimConfig(aum=aum, top_n=n, rebalance_step=4, buffer_mult=2.0, exec_price=ex["price"], commission_rate=ex["commission_rate"],
                     min_commission=ex["min_commission"], transfer_rate=ex["transfer_rate"], participation=ex["participation"],
                     boards=frozenset(boards))


def _decompose(eq: pd.Series, base: pd.Series, reb: list[pd.Timestamp]) -> dict:
    """调仓段上的对数差分解：2024 年 2 月事件所在的段 vs 其余时段。"""
    ix = [d for d in reb if d in eq.index] + [eq.index[-1]]
    rows = []
    for a, b in zip(ix[:-1], ix[1:], strict=True):
        rows.append({"start": a, "end": b, "d": float(np.log(eq[b] / eq[a]) - np.log(base[b] / base[a]))})
    t = pd.DataFrame(rows)
    feb0, feb1 = pd.Timestamp("2024-02-01"), pd.Timestamp("2024-02-29")
    ev = (t["start"] <= feb1) & (t["end"] >= feb0)
    tot, e = float(t["d"].sum()), float(t.loc[ev, "d"].sum())
    rest = t.loc[~ev, "d"]
    yrs = (eq.index[-1] - eq.index[0]).days / 365.25
    return {"event_segments": [(str(x.start.date()), str(x.end.date())) for x in t[ev].itertuples()], "event_log_diff": e, "total_log_diff": tot,
            "event_share": e / tot if tot else None, "rest_log_diff_per_year": float(rest.sum() / yrs),
            "rest_neg": int((rest < -1e-9).sum()), "rest_pos": int((rest > 1e-9).sum())}


def main_phases() -> None:
    ex = yaml.safe_load((REPO / "configs/line_a_v2/formal.yaml").read_text(encoding="utf-8"))["execution"]
    s, market, amihud, dv, st, start, end = _load()
    grid = sorted(pd.to_datetime(s["as_of"].unique()))
    res: dict = {"note": "探索性：研究期已看过，方案多，只描述。相位 = 周频网格每 4 期调仓时的起点偏移；相位 0 与纸面账户同相位是 go_live 日期的巧合。",
                 "end": str(end.date()), "load_info": LOAD_INFO, "phases": {}}
    print(LOAD_INFO, flush=True)
    detail = None
    for ph in range(4):
        sp = s[s["as_of"] >= grid[ph]]
        res["phases"][str(ph)] = {}
        for tname, (aum, n, boards) in TIERS.items():
            base_eq = None
            cell = {}
            for oname, opt in OPTIONS.items():
                sim = StopSim(sp, market, _cfg(ex, aum, n, boards), start=grid[ph], end=end, amihud=amihud, dividends=dv, st_intervals=st, **opt)
                r = sim.run()
                m = _metrics(r)
                m.pop("_ret")
                eq = r["nav"]["equity"]
                m |= {"n_stock_stops": sim.n_stock_stops, "n_port_stops": sim.n_port_stops,
                      "triggered": bool(sim.n_stock_stops or sim.n_port_stops)}
                if base_eq is None:
                    base_eq = eq
                else:
                    m["ann_diff_vs_none"] = m["ann_return"] - cell["无止损（现规则）"]["ann_return"]
                    m["max_dd_diff_vs_none"] = m["max_drawdown"] - cell["无止损（现规则）"]["max_drawdown"]
                    if ph == 0:
                        m["decomposition"] = _decompose(eq, base_eq, list(sim.rebal))
                if ph == 0 and tname.startswith("100 万") and oname == "组合 −15%":
                    t = r["trades"].assign(date=lambda x: pd.to_datetime(x["date"]))
                    t = t[(t["side"] == "sell") & (t["date"] >= pd.Timestamp("2024-02-01")) & (t["date"] <= pd.Timestamp("2024-02-29"))]
                    rj = r["rejects"].assign(date=lambda x: pd.to_datetime(x["date"]))
                    rj = rj[(rj["side"] == "sell") & (rj["date"] >= pd.Timestamp("2024-02-01")) & (rj["date"] <= pd.Timestamp("2024-02-29"))]
                    nav = r["nav"]
                    seg0 = max(d for d in sim.rebal if d < pd.Timestamp("2024-02-06"))
                    w = nav.loc[seg0:pd.Timestamp("2024-02-06"), "equity"]
                    detail = {"segment_start": str(seg0.date()), "dd_at_trigger_close": float(w.loc[:pd.Timestamp("2024-02-05")].iloc[-1] / w.loc[:pd.Timestamp("2024-02-05")].cummax().iloc[-1] - 1),
                              "sell_days": {str(k.date()): int(v) for k, v in t.groupby("date").size().items()},
                              "sell_rejects": {str(k.date()): int(v) for k, v in rj.groupby("date").size().items()}}
                cell[oname] = m
            res["phases"][str(ph)][tname] = cell
            print(ph, tname, {k: round(v["ann_return"] * 100, 1) for k, v in cell.items()}, flush=True)
    cells = [(p, t, o, m) for p, x in res["phases"].items() for t, y in x.items() for o, m in y.items() if o != "无止损（现规则）"]
    trig = [c for c in cells if c[3]["triggered"]]
    p123 = [c for c in cells if c[0] != "0"]
    res["summary"] = {"n_cells": len(cells), "n_triggered": len(trig), "n_triggered_worse": sum(c[3]["ann_diff_vs_none"] < 0 for c in trig),
                      "n_triggered_better": sum(c[3]["ann_diff_vs_none"] > 0 for c in trig),
                      "p123_cells": len(p123), "p123_better": sum(c[3]["ann_diff_vs_none"] > 1e-12 for c in p123),
                      "p123_dd_smaller": sum(c[3]["max_dd_diff_vs_none"] > 1e-12 for c in p123),
                      "better_list": [f"{c[0]}|{c[1][:6]}|{c[2]}" for c in trig if c[3]["ann_diff_vs_none"] > 0],
                      "by_tier_no_stop": {t: {k: [min(res["phases"][p][t]["无止损（现规则）"][k] for p in res["phases"]),
                                                  max(res["phases"][p][t]["无止损（现规则）"][k] for p in res["phases"])]
                                              for k in ("ann_return", "max_drawdown", "worst_20d")} for t in TIERS},
                      "phase0_port15_n30_detail": detail}
    OUT_PHASES.write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str) + "\n", encoding="utf-8")
    print(json.dumps(res["summary"], ensure_ascii=False, default=str), flush=True)


def main() -> None:
    import sys
    if "--phases" in sys.argv:
        main_phases()
        return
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
