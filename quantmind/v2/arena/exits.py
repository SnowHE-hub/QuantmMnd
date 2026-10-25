"""quantmind.v2.arena.exits — 退出规则：每天收盘后按收盘数据判断，触发就挂卖单，次日开盘起走原有的委托撮合.

判断只用 d 收盘时已经知道的数据（复权收盘价、复权 ATR、持有天数、d 的风格排名），全部用复权价，避免除权缺口误触发。
"成本" = 持仓的复权平均买入价（加权、不含费用；送转不改变它）；"高点" = 买入以来复权收盘的最高值（含买入价）。
卖单与调仓卖单完全一样走 _execute：T+1、跌停卖不出（第二天接着卖）、停牌、参与率、佣金 / 印花税 / 过户费 / 滑点 / 红利税照常。
规则按列出的顺序判断，第一个触发的算原因；止盈阶梯只在没有全部退出时才看。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

import numpy as np


@dataclass
class ExitView:
    """某只持仓在 d 收盘时的状态（只读）。"""
    close: float          # 复权收盘
    entry: float          # 复权平均买入价
    peak: float           # 买入以来复权收盘最高（含买入价）
    held_td: int          # 第一次买入以来的交易日数
    atr: float            # 复权 ATR（可能是 NaN）
    rank: int | None      # d 是决策网格日时的风格排名（0 起），否则 None；不在排名里也是 None
    top_n: int
    tp_done: frozenset    # 已经触发过的止盈档


@dataclass(frozen=True)
class Signal:
    reason: str
    detail: dict
    fraction: float | None = None      # None = 全部卖出；否则卖出当前股数的这个比例（止盈阶梯）
    level: int | None = None


@dataclass(frozen=True)
class AtrTrail:
    k: float = 3.0
    window: int = 14
    kind: str = "atr_trail"

    def check(self, v: ExitView) -> Signal | None:
        if not np.isfinite(v.atr):
            return None
        stop = v.peak - self.k * v.atr
        if v.close < stop:
            return Signal(self.kind, {"stop": stop, "peak": v.peak, "atr": v.atr, "close": v.close})
        return None


@dataclass(frozen=True)
class HardStop:
    loss: float = 0.12
    kind: str = "hard_stop"

    def check(self, v: ExitView) -> Signal | None:
        r = v.close / v.entry - 1
        if r <= -self.loss:
            return Signal(self.kind, {"ret": r, "entry": v.entry, "close": v.close})
        return None


@dataclass(frozen=True)
class Giveback:
    """浮盈回撤：最高浮盈达到 activate 之后，收盘从高点回落 drop 就全部卖出。"""
    activate: float = 0.15
    drop: float = 0.10
    kind: str = "giveback"

    def check(self, v: ExitView) -> Signal | None:
        if v.peak / v.entry - 1 >= self.activate and v.close <= v.peak * (1 - self.drop):
            return Signal(self.kind, {"peak_gain": v.peak / v.entry - 1, "from_peak": v.close / v.peak - 1})
        return None


@dataclass(frozen=True)
class TakeProfit:
    """止盈阶梯：浮盈达到 levels[j][0] 时卖出当前股数的 levels[j][1]，每档每个持仓回合只触发一次。
    股数 = 信号日收盘时的股数 × 比例，向下取整到卖出申报单位（engine._place_exit；次日跳空不改变股数）。"""
    levels: tuple = ((0.20, 1 / 3), (0.40, 1 / 3))
    kind: str = "take_profit"

    def check(self, v: ExitView) -> Signal | None:
        r = v.close / v.entry - 1
        for j, (g, frac) in enumerate(self.levels):
            if j not in v.tp_done and r >= g:
                return Signal(self.kind, {"ret": r, "level_gain": g}, fraction=float(frac), level=j)
        return None


@dataclass(frozen=True)
class TimeStop:
    """持有满 days 个交易日、且浮盈 < min_ret（None = 不看浮盈）就卖出。"""
    days: int = 40
    min_ret: float | None = 0.0
    kind: str = "time_stop"

    def check(self, v: ExitView) -> Signal | None:
        r = v.close / v.entry - 1
        if v.held_td >= self.days and (self.min_ret is None or r < self.min_ret):
            return Signal(self.kind, {"held_td": v.held_td, "ret": r})
        return None


@dataclass(frozen=True)
class SignalDecay:
    """两次调仓之间的决策网格日：持仓在风格排名里跌出前 rank_mult × N 就卖出（不在排名里 = 没有信息，不动）。"""
    rank_mult: float = 3.0
    kind: str = "signal_decay"

    def check(self, v: ExitView) -> Signal | None:
        if v.rank is None:
            return None
        lim = int(np.ceil(self.rank_mult * v.top_n))
        if v.rank >= lim:
            return Signal(self.kind, {"rank": v.rank + 1, "limit": lim})
        return None


@dataclass(frozen=True)
class ExitPolicy:
    key: str
    label: str
    rules: tuple = ()
    refill: bool = False        # 卖出后的空位：False = 留现金到下一个调仓日；True = 从风格排名里补位
    cooldown_td: int = 0        # 退出信号日起多少个交易日内不买回（调仓和补位都不买）
    description: str = ""
    extra: dict = field(default_factory=dict)

    def to_json(self) -> dict:
        return {"key": self.key, "label": self.label, "refill": self.refill, "cooldown_td": self.cooldown_td,
                "rules": [asdict(r) for r in self.rules], "description": self.description}


EXITS: dict[str, ExitPolicy] = {}


def register_exit(p: ExitPolicy) -> ExitPolicy:
    if p.key in EXITS:
        raise ValueError(f"exit policy {p.key} already registered")
    EXITS[p.key] = p
    return p


register_exit(ExitPolicy("X0", "不加退出（纯定期调仓，= T-052）"))
register_exit(ExitPolicy("X1", "ATR 跟踪止损", (AtrTrail(3.0, 14),), cooldown_td=10,
                         description="复权收盘 < 买入以来最高复权收盘 − 3 × ATR14 → 次日卖出；10 个交易日内不买回；空位留现金"))
register_exit(ExitPolicy("X2", "硬止损 −12%", (HardStop(0.12),), cooldown_td=10,
                         description="复权收盘相对复权平均买入价 ≤ −12% → 次日卖出；10 日冷却；空位留现金"))
register_exit(ExitPolicy("X3", "浮盈回撤", (Giveback(0.15, 0.10),), cooldown_td=5,
                         description="最高浮盈 ≥ 15% 之后，收盘从高点回落 ≥ 10% → 次日卖出；5 日冷却；空位留现金"))
register_exit(ExitPolicy("X4", "止盈阶梯", (TakeProfit(((0.20, 1 / 3), (0.40, 1 / 3))),),
                         description="浮盈 ≥ 20% 卖 1/3，≥ 40% 再卖当前的 1/3；不冷却；下一次调仓照常回到等权"))
register_exit(ExitPolicy("X5", "时间止损", (TimeStop(40, 0.0),), cooldown_td=10,
                         description="持有满 40 个交易日仍没有浮盈 → 次日卖出；10 日冷却；空位留现金"))
register_exit(ExitPolicy("X6", "信号衰减", (SignalDecay(3.0),), cooldown_td=5,
                         description="两次调仓之间的周度决策日，风格排名跌出前 3N → 次日卖出；5 日冷却；空位留现金"))
register_exit(ExitPolicy("X7", "ATR 跟踪止损 + 补位", (AtrTrail(3.0, 14),), refill=True, cooldown_td=10,
                         description="同 X1，但卖出后的空位从最近一个决策日的风格排名里补（补位单到下一调仓日失效）"))
