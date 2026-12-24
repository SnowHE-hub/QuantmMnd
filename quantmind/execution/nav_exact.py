"""quantmind.execution.nav_exact — 涨跌停判断修正后的 executable NAV 引擎（T-066；不修改冻结的 nav_engine.py）.

问题：``nav_engine.PriceStore`` 把价格存成 float32，再与两位小数的涨跌停价比较（容差 1e-9）。例如最高价 6.08 存成
6.0799999，小于涨停价 6.08，于是"当日最高触及涨停则不能买、最低触及跌停则不能卖"（设计 2.1）漏掉四成以上的触板日，
漏掉的买单按开盘价成交，净值偏高。T-052 首次发现，T-064 量化：随机组合每年约 1.4 个百分点，实际信号约 0.4–0.8 个。

修正：最高、最低、昨收先还原成整数"分"，涨跌停价按交易所规则计算（昨收 × (1 ± 幅度)，四舍五入到分），整数之间比较。
板块幅度用 ``line_a.sim_account.limit_pct``：在冻结的 ``wf_costs.board_of`` 之上补了 689 开头（科创板 20%）和
92 开头 / .BJ（北交所 30%）。其余行为（选股、成交价、成本、停牌、现金、退市、基准、汇总）全部沿用父类。

用哪个：
- 新的评估与闸门：本模块的三个类，参数与对应的原版完全相同；
- 参考契约（configs/line_a_v2/reference_strategies.json）、M1 前瞻判定、复现旧报告：冻结的原版。契约登记了 nav_engine.py 的
  sha256，M1 登记时写明净超额用冻结引擎计算，中途换算法会使登记失效。
两者的结果不能混在一起比较；修正版的 summary 里有 ``limit_check = "exact"`` 供识别。
"""
from __future__ import annotations

from typing import Any

import pandas as pd

from quantmind.execution.nav_engine import (
    R_LIMIT_DOWN,
    R_LIMIT_UP,
    R_ONE_LINE,
    R_SUSPENDED,
    ExecutableNavEngine,
    PriceStore,
)
from quantmind.execution.nav_stratified import StratifiedNavEngine
from quantmind.execution.nav_turnover import TurnoverControlledNavEngine
from quantmind.line_a.sim_account import limit_pct


def limit_cents(pre_close_cents: int, pct: float) -> tuple[int, int]:
    """(跌停价, 涨停价)，单位分：昨收 × (1 ± pct)，半分进位。全程整数运算。"""
    k = round(pct * 100)
    return (pre_close_cents * (100 - k) + 50) // 100, (pre_close_cents * (100 + k) + 50) // 100


class ExactLimitPriceStore(PriceStore):
    """与 ``base`` 共用同一批宽表，只重写涨跌停判断。"""

    def __init__(self, base: PriceStore) -> None:
        self.__dict__.update(base.__dict__)

    def _bar(self, d: pd.Timestamp, ticker: str) -> tuple[int, int, int, int, int] | None:
        """(最高, 最低, 昨收, 跌停价, 涨停价)，单位分。昨收缺失（面板第一天）返回 None：与原版一样不拦。

        float32 对 16 万元以内的两位小数价格误差远小于半分，四舍五入到分不会错。"""
        hi, lo, pre = (float(x.at[d, ticker]) for x in (self.high_raw, self.low_raw, self.pre_close_raw))
        if hi != hi or lo != lo or pre != pre:
            return None
        c = round(pre * 100)
        return round(hi * 100), round(lo * 100), c, *limit_cents(c, limit_pct(ticker, d, is_st=False))

    def buy_blocked(self, d: pd.Timestamp, ticker: str) -> str | None:
        if not self.has_bar(d, ticker):
            return R_SUSPENDED
        if (b := self._bar(d, ticker)) is None:
            return None
        hi, lo, pre, _, up = b
        if hi >= up:
            return R_LIMIT_UP
        return R_ONE_LINE if hi == lo and hi > pre else None      # 一字涨停兜底（ST ±5% 没有标记）

    def sell_blocked(self, d: pd.Timestamp, ticker: str) -> str | None:
        if not self.has_bar(d, ticker):
            return R_SUSPENDED
        if (b := self._bar(d, ticker)) is None:
            return None
        hi, lo, pre, dn, _ = b
        if lo <= dn:
            return R_LIMIT_DOWN
        return R_ONE_LINE if hi == lo and hi < pre else None


class _ExactLimits:
    """混入：父类建好价格仓库后，换成按分精确判断涨跌停的版本。"""

    px: PriceStore

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.px = ExactLimitPriceStore(self.px)

    def _finalize(self) -> dict[str, Any]:
        out = super()._finalize()
        out["summary"]["limit_check"] = "exact"
        return out


class ExactNavEngine(_ExactLimits, ExecutableNavEngine):
    """``ExecutableNavEngine`` 的修正版。"""


class ExactTurnoverNavEngine(_ExactLimits, TurnoverControlledNavEngine):
    """``TurnoverControlledNavEngine`` 的修正版。"""


class ExactStratifiedNavEngine(_ExactLimits, StratifiedNavEngine):
    """``StratifiedNavEngine`` 的修正版。"""


__all__ = ["ExactLimitPriceStore", "ExactNavEngine", "ExactStratifiedNavEngine", "ExactTurnoverNavEngine", "limit_cents"]
