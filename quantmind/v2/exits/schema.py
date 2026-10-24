"""quantmind.v2.exits.schema — 规则库的输入输出结构（纯数据，不读文件）.

- RuleContext：一只持仓在 as_of 收盘后的全部输入（估值、前复权日线、评分、候选、事件、态势、成本模型、交易日历）；
- RuleResult：一条规则的输出（是否触发、严重度、建议动作、价位、数值与证据编号、中文说明、可执行性）；
- ScoreInfo / RegimeInfo / EventItem：评分、市场态势、事件的统一表示（提供者在 providers.py / events.py）。
"""
from __future__ import annotations

import contextlib
import math
from dataclasses import asdict, dataclass, field

import pandas as pd

HOLD, TAKE_PROFIT, STOP, VETO, ADD, SWAP = "坚定持有", "分批止盈", "止损卖出", "逻辑证伪清仓", "弱转强加仓", "换股调仓"
ACTIONS = (HOLD, TAKE_PROFIT, STOP, VETO, ADD, SWAP)
SELL_ACTIONS = (TAKE_PROFIT, STOP, VETO, SWAP)
SEVERITIES = ("none", "info", "low", "medium", "high", "critical")
STATUSES = ("triggered", "not_triggered", "insufficient_data", "disabled")
LEVEL_KEYS = ("stop", "take_profit", "sell_zone_low", "sell_zone_high")


def clean(x):
    """转成 JSON 可序列化：Timestamp → 日期字符串，NaN / inf → None，numpy 数 → float。"""
    if isinstance(x, dict):
        return {str(k): clean(v) for k, v in x.items()}
    if isinstance(x, list | tuple):
        return [clean(v) for v in x]
    if isinstance(x, pd.Timestamp):
        return str(x.date()) if x == x.normalize() else x.isoformat()
    if hasattr(x, "item") and not isinstance(x, str):
        with contextlib.suppress(ValueError, AttributeError):
            x = x.item()
    if isinstance(x, float) and not math.isfinite(x):
        return None
    return x


@dataclass
class ScoreInfo:
    ticker: str
    pct: float | None                       # 截面百分位 0–100（越高越看好）
    score: float | None = None              # 原始分数
    score_date: str | None = None
    source: str = ""
    interim: bool = True
    vol: float | None = None                # 60 日年化波动
    beta: float | None = None               # 对沪深 300 的 beta
    vol_bucket: int | None = None           # 候选截面三分位：0 低 / 1 中 / 2 高
    beta_bucket: int | None = None
    board: str = ""
    name: str = ""
    close: float | None = None              # 最近收盘（未复权）
    slip_bp: float | None = None
    eligible: bool = True
    why_not: list[str] = field(default_factory=list)
    evidence_ids: list[str] = field(default_factory=list)


@dataclass
class RegimeInfo:
    label: str                              # offensive / neutral / defensive / crisis / unknown
    source: str
    interim: bool
    details: dict = field(default_factory=dict)
    evidence_ids: list[str] = field(default_factory=list)


@dataclass
class EventItem:
    ticker: str
    date: str                               # 公告日（解禁为公告日，另有 float_date）
    source: str                             # fina_audit / forecast / express / stk_holdertrade / share_float / namechange /
                                            # cninfo / bypass / brain
    kind: str
    evidence_id: str
    summary: str
    attrs: dict = field(default_factory=dict)


@dataclass
class RuleContext:
    ticker: str
    as_of: pd.Timestamp
    position: dict                          # holdings.valuation.value_position 的一行
    bars: pd.DataFrame                      # 前复权日线（≤ as_of），列 open/high/low/close/pre_close/vol + raw_*
    trading_days: pd.DatetimeIndex
    name: str = ""
    board: str = ""
    next_session: pd.Timestamp | None = None
    is_st: bool | None = None
    limit_down: float | None = None         # 最近一根 K 线当天的跌停价（未复权）
    limit_up: float | None = None
    limit_source: str = ""
    benchmark: pd.Series | None = None      # 基准指数收盘
    benchmark_code: str = ""
    score: ScoreInfo | None = None
    candidates: list[ScoreInfo] = field(default_factory=list)
    events: list[EventItem] = field(default_factory=list)
    event_sources: dict = field(default_factory=dict)      # 来源 → "ok" 或缺失原因
    regime: RegimeInfo | None = None
    account: dict = field(default_factory=dict)            # capital / boards / style / total_mv / holdings[]
    costs: object | None = None                            # exits.costs.CostModel
    slip_bp: float | None = None
    expected: object | None = None                         # exits.expected.ExpectedMap
    notes: list[str] = field(default_factory=list)

    @property
    def entry_price(self) -> float | None:
        """建仓参考价 = 摊薄成本（含买入费用、扣掉归属现金红利），与前复权价同口径。"""
        v = self.position.get("diluted_cost")
        return float(v) if v is not None and v == v and v > 0 else None

    @property
    def entry_date(self) -> pd.Timestamp | None:
        v = self.position.get("open_date")
        return pd.Timestamp(v) if v else None


@dataclass
class RuleResult:
    rule_id: str
    name: str
    status: str
    severity: str = "none"
    suggested_action: str | None = None
    sell_fraction: float | None = None
    price_levels: dict = field(default_factory=lambda: dict.fromkeys(LEVEL_KEYS))
    evidence: dict = field(default_factory=lambda: {"numbers": {}, "evidence_ids": []})
    explanation: str = ""
    execution: dict | None = None
    params: dict = field(default_factory=dict)
    bypass_confirmation: bool = False       # 硬止损 / 事件否决：不受"至少几条规则同时触发"限制
    extra: dict = field(default_factory=dict)

    @property
    def triggered(self) -> bool:
        return self.status == "triggered"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["triggered"] = self.triggered
        return clean(d)
