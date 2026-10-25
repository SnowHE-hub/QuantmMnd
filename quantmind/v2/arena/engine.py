"""quantmind.v2.arena.engine — 赛马模拟器：LedgerSimulator（= AccountSimulator + 记录钩子）上加风格选股、每日退出、补位与冷却.

不改 sim_account 的交易逻辑，只在三个地方挂钩子：
1. _decide（调仓日收盘）：把基础打分（ENS20）换成风格打分，去掉冷却中 / 正在退出的股票，再调用原有的 _decide
   （池子、2N 缓冲、等权、整数手、委托生成都不变）；风格这天缺输入就不调仓，记进 skipped；
2. 每日收盘后（nav_rows 的记录钩子，在当天调仓决策之后）：按退出规则检查每只持仓，触发就撤掉这只股票的其他委托、
   挂一张卖单；次日开盘起由原有的 _execute 成交（T+1、跌停卖不出就第二天接着卖、停牌、参与率、税费都照常）。
   调仓日也是先调仓、后检查退出：退出优先于当天的调仓委托；已经挂着清仓卖单（调仓跌出目标、或之前没卖掉）的持仓不再判断，
   避免把调仓卖出记成退出、也不给它加冷却；信号衰减只在两次调仓之间的决策网格日判断；
3. 成交钩子（trades 的记录钩子）：维护复权成本与高点、给每笔成交打标签（调仓 / 退出原因 / 补位 / 清算），
   退出卖完后按策略释放空位；补位单在空位释放当天收盘按最近一个决策日的风格排名下，与调仓买单一样到下一调仓日失效。
不加退出、风格 = ENS 时，这些钩子都不改变任何状态，结果与 T-052 逐日一致（tests/v2/test_arena_engine.py）。
"""
from __future__ import annotations

import bisect
import dataclasses
import json
import math
import sys
import time
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from quantmind.line_a.ledger import LedgerSimulator, assemble
from quantmind.line_a.sim_account import LOT, SimConfig, board_of
from quantmind.v2.arena.data import T052_DIR, ArenaData
from quantmind.v2.arena.exits import EXITS, AtrTrail, ExitPolicy, ExitView, SignalDecay
from quantmind.v2.arena.matrix import BOARDS, MATRIX_STYLES, SIM_FIXED, ArenaConfig
from quantmind.v2.arena.styles import INHERIT, STYLES, StyleContext, StyleSpec


@dataclass
class _XState:
    u: float = 0.0                 # 复权股数 Σ 股数 / adj（送转、分红不改变）
    cost: float = 0.0              # 对应的成交金额（复权成本 = cost / u）
    peak: float = float("nan")     # 买入以来复权收盘最高（含复权买入价）
    tp_done: set = field(default_factory=set)

    @property
    def entry(self) -> float:
        return self.cost / self.u if self.u > 0 else float("nan")


EXEC_DEFAULT = {"slip_mult": 1.0, "exit_sell_delay": 0, "prev_day_volume": False}


class ArenaSimulator(LedgerSimulator):
    """exec_opts（V2-G2 登记后改动 5.8 的执行稳健性，只用于 K 块另跑；缺省全部关闭，结果与原来逐位相同）：
    - slip_mult：滑点档位乘以这个倍数（1.5、2）；
    - exit_sell_delay：退出卖单晚 k 个交易日才开始成交（调仓卖单不变）；
    - prev_day_volume：参与率上限用前一个交易日的成交量，而不是成交当天的全天量（冻结的 sim_account._cap 用当天全天量，
      开盘时还不知道，是已知的执行时点问题）。"""

    def __init__(self, data: ArenaData, cfg: SimConfig, *, style: StyleSpec, exit_policy: ExitPolicy,
                 start: pd.Timestamp, end: pd.Timestamp, base: str = "ENS20", exec_opts: dict | None = None):
        if cfg.quota_ext is not None:
            raise ValueError("arena does not support quota_ext")
        bad = set(exec_opts or {}) - set(EXEC_DEFAULT)
        if bad:
            raise ValueError(f"unknown exec_opts {sorted(bad)}")
        self.exec_opts = EXEC_DEFAULT | (exec_opts or {})
        super().__init__(data.score_frames[base], data.market, cfg, start=start, end=end, amihud=data.amihud,
                         dividends=data.dividends, st_intervals=data.st)
        self.data, self.style, self.policy = data, style, exit_policy
        self._base = dict(self.scores)                       # 决策网格上的基础打分（不被改写）
        self._grid = sorted(self._base)
        self._ci = {d: i for i, d in enumerate(self.cal)}
        self._col = {t: j for j, t in enumerate(self.close.columns)}
        self._style_cache: dict = {}
        self._elig_cache: dict = {}
        self._x: dict[str, _XState] = {}
        self._exit_open: dict[str, dict] = {}                # 全部退出、还没卖完
        self._tp_open: dict[str, dict] = {}                  # 止盈阶梯的部分卖出
        self._refill_open: dict[str, pd.Timestamp] = {}
        self._cool: dict[str, int] = {}                      # 股票 → 冷却到第几个交易日（含）
        self.free_slots = 0
        self._rebal_set = set(self.rebal)
        self.exit_log: list[dict] = []
        self.skipped: list[dict] = []
        self.refill_log: list[dict] = []
        wins = {r.window for r in exit_policy.rules if isinstance(r, AtrTrail)}
        if len(wins) > 1:
            raise ValueError("one ATR window per policy")
        self._atr = data.atr(wins.pop()) if wins else None
        self._need_rank = any(isinstance(r, SignalDecay) for r in exit_policy.rules)

    # ------------------------------------------------------------------ 风格
    def _eligible(self, d) -> pd.Index:
        """与 AccountSimulator._decide 相同的过滤：近 min_recent_bar_td 日有成交、账户板块、PIT adv20 前 universe_size。"""
        if d not in self._elig_cache:
            c = self.cfg
            i = self._ci[d]
            recent = self.has_bar.iloc[max(0, i - c.min_recent_bar_td + 1): i + 1].any()
            uni = self._universe(d)
            names = [t for t in recent.index[recent.to_numpy()] if t in uni and board_of(t) in c.boards]
            self._elig_cache[d] = pd.Index(sorted(names))
        return self._elig_cache[d]

    def _style_scores(self, d) -> pd.Series | None:
        if d not in self._style_cache:
            base = self._base.get(d)
            self._style_cache[d] = None if base is None else self.style.transform(
                StyleContext(d, self.data, base, self.cfg.top_n, lambda: self._eligible(d)))
        return self._style_cache[d]

    def _masked(self, d) -> set[str]:
        i = self._ci[d]
        return {t for t, until in self._cool.items() if i <= until} | set(self._exit_open)

    def _ranked(self, d, g) -> pd.Series:
        """决策日 g 的风格打分，按 d 的候选过滤（去掉冷却 / 退出中），从高到低。"""
        sc = self._style_scores(g)
        if sc is None:
            return pd.Series(dtype=float)
        elig, masked = set(self._eligible(d)), self._masked(d)
        sc = sc[[t for t in sc.index if t in elig and t not in masked]]
        return sc.sort_values(ascending=False, kind="mergesort")

    def _decide(self, d) -> None:
        sc = self._style_scores(d)
        if sc is None or len(sc) == 0:
            self.skipped.append({"date": d, "style": self.style.key,
                                 "reason": "style_inputs_missing" if sc is None else "style_empty"})
            return
        masked = self._masked(d)
        if masked:
            sc = sc[[t for t in sc.index if t not in masked]]
        self.scores[d] = sc
        self.free_slots = 0
        self._refill_open.clear()
        # 还没卖完的止盈单先撤掉、再交给父类决定（Judge P3.1 阻塞 1）：父类对"已有同向委托"的股票不再下单
        # （sim_account._decide 的 pend 检查），不撤的话，跌出目标的持仓只卖掉止盈单剩下的部分，其余要拿到下一次调仓。
        # 撤掉之后：还在目标里 → 回到等权；不在 → 清仓。只动止盈单，其他委托不碰（X0 没有止盈单，等价性不受影响）。
        tp_orders = {(t, row["signal_date"]) for t, row in self._tp_open.items()}
        if tp_orders:
            self.pending = [o for o in self.pending
                            if not (o["side"] == "sell" and (o["ticker"], o["decided"]) in tp_orders)]
        for row in self._tp_open.values():
            if row["status"] in ("pending", "partial"):
                row["status"] = "cancelled_by_rebalance" if row["status"] == "pending" else "partial_then_rebalanced"
        self._tp_open.clear()
        super()._decide(d)

    # ------------------------------------------------------------------ 每日收盘后：退出、补位
    def _on_day(self, row: dict) -> None:
        super()._on_day(row)
        d = row["date"]
        if self.policy.rules and self.pos:
            self._evaluate_exits(d)
        if self.policy.refill and self.free_slots > 0:
            self._refill(d)

    def _evaluate_exits(self, d) -> None:
        i = self._ci[d]
        ranks = None
        if self._need_rank and d in self._base and d not in self._rebal_set:     # 只在两次调仓之间的决策网格日
            r = self._ranked(d, d)
            ranks = {t: k for k, t in enumerate(r.index)}
        selling = {o["ticker"] for o in self.pending if o["side"] == "sell" and o["sell_all"]}
        for t in sorted(self.pos):
            if t in self._exit_open or t in selling or not bool(self.has_bar.at[d, t]):
                continue                                     # 正在退出 / 调仓清仓中，或者今天没有行情（停牌）：不判断
            xs = self._x.get(t)
            if xs is None or not xs.u > 0:
                continue
            c = float(self.close.at[d, t]) * float(self.adj.at[d, t])
            xs.peak = c if not np.isfinite(xs.peak) else max(xs.peak, c)
            v = ExitView(close=c, entry=xs.entry, peak=xs.peak, held_td=i - self._ci[self.pos[t].first_buy],
                         atr=float(self._atr[i, self._col[t]]) if self._atr is not None else float("nan"),
                         rank=ranks.get(t) if ranks is not None else None, top_n=self.cfg.top_n,
                         tp_done=frozenset(xs.tp_done))
            sig = None
            for rule in self.policy.rules:
                s = rule.check(v)
                if s is None:
                    continue
                if s.fraction is None:
                    sig = s
                    break
                sig = sig or s
            if sig is not None:
                self._place_exit(d, i, t, sig)

    def _place_exit(self, d, i, t, sig) -> None:
        p = self.pos[t]
        px = float(self.close_ffill.at[d, t])
        full = sig.fraction is None
        self.pending = [o for o in self.pending if o["ticker"] != t]          # 退出优先：撤掉这只股票的其他委托
        self._refill_open.pop(t, None)
        old = self._tp_open.get(t)
        if old is not None and old["status"] in ("pending", "partial"):       # 没卖完的止盈单被新的退出信号取代
            old["status"] = "superseded" if old["status"] == "pending" else "partial_then_superseded"
        # 滑点分档与调仓单同一口径：在"持仓 ∪ 最近一次调仓目标"这个截面里按 d 的 amihud 分位
        last_target = self.targets[-1]["targets"] if self.targets else []
        slip = self._slip(d, sorted(set(self.pos) | set(last_target))).get(t, self.cfg.tiers.small_bp)
        order = {"side": "sell", "ticker": t, "decided": d, "value": p.shares * px, "sell_all": full, "slip_bp": slip,
                 "expiry": None, "rank": -1, "exit": True}
        target = None
        if not full:
            # 止盈阶梯按股数（登记卡 §3.2"卖当前股数的 1/3"，Judge P3.1 阻塞 2）：信号日收盘时的股数 × 比例，向下取整到
            # 该板块的卖出申报单位（主板 / 创业板 100 股，科创板 / 北交所 1 股）；不足一个单位 → 0，父类按"不足一手"终止。
            # 父类的部分卖单按金额委托，所以每个成交日开盘前在 _execute 里把金额换成"剩余股数 × 当天成交价"。
            step = LOT.get(board_of(t), (100, 100))[1]
            target = float((math.floor(p.shares * sig.fraction + 1e-9) // step) * step)
            order.update(value=target * px, tp_shares=target)
        self.pending.append(order)
        row = {"signal_date": d, "ticker": t, "board": board_of(t), "rule": sig.reason, "full": full,
               "fraction": sig.fraction, "detail": json.dumps({k: float(v) for k, v in sig.detail.items()}),
               "shares_at_signal": float(p.shares), "target_shares": target, "close_at_signal": px, "first_fill": None,
               "last_fill": None, "shares_sold": 0.0, "gross": 0.0, "status": "pending"}
        self.exit_log.append(row)
        if full:
            self._exit_open[t] = row
            self._cool[t] = i + self.policy.cooldown_td
        else:
            self._tp_open[t] = row
            self._x[t].tp_done.add(sig.level)

    def _refill(self, d) -> None:
        j = bisect.bisect_right(self._grid, d) - 1
        if j < 0:
            return
        g = self._grid[j]
        busy = set(self.pos) | {o["ticker"] for o in self.pending if o["side"] == "buy"}
        r = self._ranked(d, g)
        cands = [t for t in r.index if t not in busy][: self.free_slots]
        if not cands:
            return
        per = self._value(d) / max(self.cfg.top_n, 1)
        later = [x for x in self.rebal if x > d]
        expiry = later[0] if later else None
        slip = self._slip(d, sorted(set(cands) | set(self.pos)))
        pos_in = {t: k for k, t in enumerate(r.index)}
        for k, t in enumerate(cands):
            self.pending.append({"side": "buy", "ticker": t, "decided": d, "value": per, "sell_all": False,
                                 "slip_bp": slip.get(t, self.cfg.tiers.small_bp), "expiry": expiry, "rank": 1000 + k})
            self._refill_open[t] = d
            self.refill_log.append({"date": d, "ticker": t, "grid_date": g, "value": per, "style_rank": pos_in[t] + 1})
        self.free_slots -= len(cands)

    # ------------------------------------------------------------------ 成交钩子
    def _on_trade(self, tr: dict) -> None:
        super()._on_trade(tr)
        row = self.trade_log[-1]
        k, side, d = tr["ticker"], tr["side"], tr["date"]
        tag = "rebalance"
        if side == "buy":
            if self._refill_open.get(k) is not None and tr["decided"] == self._refill_open[k]:
                tag = "refill"
            xs = self._x.setdefault(k, _XState())
            a = float(self.adj.at[d, k])
            xs.u += tr["shares"] / a
            xs.cost += tr["gross"]
            xs.peak = tr["price"] * a if not np.isfinite(xs.peak) else max(xs.peak, tr["price"] * a)
        else:
            p = self.pos.get(k)
            left = float(p.shares) if (p is not None and side == "sell") else 0.0
            before = left + float(tr["shares"])
            xs = self._x.get(k)
            if xs is not None and before > 0:
                f = left / before
                xs.u *= f
                xs.cost *= f
            er, tp = self._exit_open.get(k), self._tp_open.get(k)
            if side == "writeoff":
                tag = "writeoff"
            elif er is not None and tr["decided"] == er["signal_date"]:
                tag = "exit:" + er["rule"]
                _fill(er, tr)
            elif tp is not None and tr["decided"] == tp["signal_date"]:
                tag = "exit:" + tp["rule"]
                _fill(tp, tr)                                 # 卖完与否在 _execute 之后核对
            if left <= 1e-9:
                self._x.pop(k, None)
                self._tp_open.pop(k, None)
                if er is not None:
                    er["status"] = "filled" if side == "sell" else "writeoff"
                    del self._exit_open[k]
                    if self.policy.refill and side == "sell":
                        self.free_slots += 1
        row["tag"] = tag

    # ------------------------------------------------------------------ 执行稳健性钩子（缺省关闭）
    def _slip(self, d, names):
        s = super()._slip(d, names)
        m = self.exec_opts["slip_mult"]
        return s if m == 1.0 else {t: v * m for t, v in s.items()}

    def _cap(self, d, t, shares: float) -> float:
        if not self.exec_opts["prev_day_volume"]:
            return super()._cap(d, t, shares)
        p = self.cfg.participation
        if p is None or self.cfg.mode == "adj":
            return shares
        i = self._ci[d]
        v = self.vol.iat[i - 1, self._col[t]] if i > 0 else np.nan     # 前一个交易日的成交量（停牌 = 没有量 → 当天不成交）
        return min(shares, math.floor(p * float(v))) if pd.notna(v) else 0.0

    def _execute(self, d) -> None:
        k = self.exec_opts["exit_sell_delay"]
        held = []
        if k:                                                # 退出卖单晚 k 个交易日才开始成交
            i = self._ci[d]
            held = [o for o in self.pending if o.get("exit") and i - self._ci[o["decided"]] <= k]
            if held:
                ids = {id(o) for o in held}
                self.pending = [o for o in self.pending if id(o) not in ids]
        self._held = held
        self._execute_inner(d)
        self._held = []
        if held:
            self.pending = held + self.pending

    def _execute_inner(self, d) -> None:
        for o in self.pending:                               # 止盈单：剩余股数 × 当天成交价 → 父类按金额算出的股数 = 剩余股数
            if "tp_shares" in o and o["side"] == "sell":
                row = self._tp_open.get(o["ticker"])
                done = row["shares_sold"] if row is not None and row["signal_date"] == o["decided"] else 0.0
                left = max(o["tp_shares"] - done, 0.0)
                t = o["ticker"]
                if t in self.has_bar.columns and bool(self.has_bar.at[d, t]):
                    price = self._px(self.cfg.exec_price, d, t)
                    if price > 0:
                        o["value"] = left * price * (1 + 1e-9)   # 1e-9：避免浮点把 3300 股算成 3299.999… 再取整成 3200
        super()._execute(d)
        if self._tp_open:                                    # 止盈单：这天之后不在委托里了 = 卖完，或者不足一手被终止
            live = {(o["ticker"], o["decided"]) for o in self.pending + getattr(self, "_held", []) if o["side"] == "sell"}
            for t, row in self._tp_open.items():
                if (t, row["signal_date"]) in live:
                    continue
                if row["status"] == "partial":
                    row["status"] = "filled"
                elif row["status"] == "pending":
                    row["status"] = "dropped_below_one_lot"

    def run(self) -> dict:
        t0 = time.time()
        r = super().run()
        rej = r["rejects"]
        for e in self.exit_log:                              # 退出卖单被拦的次数（跌停、停牌、T+1、参与率）
            if len(rej):
                hi = e["last_fill"] if e["status"] == "filled" and e["last_fill"] is not None else self.cal[-1]
                m = (rej["ticker"] == e["ticker"]) & (rej["side"] == "sell") & (rej["date"] > e["signal_date"]) \
                    & (rej["date"] <= hi)
                e["n_blocked"] = int(m.sum())
                e["blocked_reasons"] = json.dumps(rej.loc[m, "reason"].value_counts().to_dict())
            else:
                e["n_blocked"], e["blocked_reasons"] = 0, "{}"
        r["exits"] = pd.DataFrame(self.exit_log)
        r["skipped"] = pd.DataFrame(self.skipped)
        r["refills"] = pd.DataFrame(self.refill_log)
        r["trade_log"] = pd.DataFrame(self.trade_log)
        r["secs"] = time.time() - t0
        return r


def _fill(row: dict, tr: dict) -> None:
    row["first_fill"] = row["first_fill"] if row["first_fill"] is not None else tr["date"]
    row["last_fill"] = tr["date"]
    row["shares_sold"] += float(tr["shares"])
    row["gross"] += float(tr["gross"])
    if row["status"] == "pending":
        row["status"] = "partial"


# ------------------------------------------------------------------ 单次运行
def t052_windows() -> dict[str, tuple[pd.Timestamp, pd.Timestamp]]:
    """T-052 的 W6 / W3 窗口（直接取 sim_grid 里的定义，不另写日期）。"""
    if str(T052_DIR) not in sys.path:
        sys.path.insert(0, str(T052_DIR))
    import sim_grid as sg  # noqa: E402
    return dict(sg.WINDOWS)


def window_start(window: str, data: ArenaData) -> pd.Timestamp:
    """长窗口的起点（由数据决定，不写死）：
    L = 矩阵里所有风格的打分源都有分数的第一个决策日（所有矩阵组合同一段日子，风格之间可比）；
    LE = ENS20 有分数的第一个决策日（只用于确认性比较的 K 块，ENS 单独用最长的历史）。"""
    keys = {"L": sorted({k for s in MATRIX_STYLES for k in STYLES[s].needs}), "LE": ["ENS20"]}[window]
    missing = [k for k in keys if k not in data.scores]
    if missing:
        raise ValueError(f"window {window} needs score sources {missing}, not loaded")
    s0 = data.first_date(keys)
    if s0 is None:
        raise ValueError(f"no decision date with all of {keys}")
    return s0


def resolve_window(cfg: ArenaConfig, data: ArenaData) -> tuple[pd.Timestamp, pd.Timestamp]:
    """L / LE：见 window_start，终点 = 价格面板的最后一个交易日；W6 / W3：T-052 的窗口（等价性检验与冒烟用）。
    相位 p > 0：起点推后到窗口内第 p 个决策日（之后每 step 个决策日调一次仓）。"""
    end = data.cal[-1]
    if cfg.window in ("L", "LE"):
        s0 = window_start(cfg.window, data)
    else:
        s0, end = t052_windows()[cfg.window]
    if cfg.phase:
        g = [d for d in data.grid() if d >= s0]
        s0 = g[cfg.phase]
    return pd.Timestamp(s0), pd.Timestamp(end)


def sim_config(cfg: ArenaConfig) -> SimConfig:
    style = STYLES[cfg.style]
    c = SimConfig(aum=float(cfg.aum), top_n=cfg.n, rebalance_step=cfg.step, boards=BOARDS[cfg.boards], **SIM_FIXED)
    if style.universe_size != INHERIT:
        c = dataclasses.replace(c, universe_size=style.universe_size)
    return c


def build(cfg: ArenaConfig, data: ArenaData, *, exec_opts: dict | None = None,
          sim_overrides: dict | None = None) -> ArenaSimulator:
    """sim_overrides：只用于执行稳健性另跑（例如 participation = 0.025）；矩阵本身不传。"""
    start, end = resolve_window(cfg, data)
    sc = sim_config(cfg)
    if sim_overrides:
        sc = dataclasses.replace(sc, **sim_overrides)
    return ArenaSimulator(data, sc, style=STYLES[cfg.style], exit_policy=EXITS[cfg.exit], start=start, end=end,
                          exec_opts=exec_opts)


def audit(sim: ArenaSimulator, r: dict, meta: dict) -> dict:
    """复用 ledger.assemble 的会计核对（总资产 = 现金 + Σ 股数 × 收盘价；盈亏分解；现金流恒等式）。
    assemble 只把 pre（昨收）用于持仓的当日盈亏：先把它收窄到出现过的持仓，结果不变、快很多。"""
    held = sorted({x["ticker"] for x in sim.day_pos} | {x["ticker"] for x in sim.trade_log})
    full_pre = sim.pre
    sim.pre = full_pre[[t for t in held if t in full_pre.columns]]
    try:
        return assemble(sim, r, meta)
    finally:
        sim.pre = full_pre


def run_config(cfg: ArenaConfig, data: ArenaData, *, check: bool = True, exec_opts: dict | None = None,
               sim_overrides: dict | None = None) -> dict:
    t0 = time.time()
    sim = build(cfg, data, exec_opts=exec_opts, sim_overrides=sim_overrides)
    r = sim.run()
    out = {"config": cfg.to_json(), "sim": sim, "result": r, "secs_sim": round(time.time() - t0, 2)}
    if check:
        t1 = time.time()
        out["ledger"] = audit(sim, r, {"account": cfg.key, "kind": "arena"})
        out["checks"] = out["ledger"]["meta"]["checks"]
        out["secs_audit"] = round(time.time() - t1, 2)
    return out
