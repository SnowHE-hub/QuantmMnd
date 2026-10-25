"""quantmind.v2.pillars.spec — 特征说明（名称、所属维度、定义、单位、时点规则、来源、评分方向）.

方向 direction 的含义是"按常规解读，这个值越高该维越强"（+1）/ 越弱（-1）/ 只展示不评分（0），
不是"已经验证的收益预测方向"：各维对收益有没有预测力由 A5 按预登记评估，这里不做任何收益拟合。
scope：评分时的百分位参照组，pool = 当日研究池，industry = 研究池里同一申万一级行业（行业结构差异大的指标用）。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

PILLARS = ("fundamental", "events", "flow", "price")
PILLAR_CN = {"fundamental": "基本面", "events": "消息事件", "flow": "资金情绪", "price": "量价波动"}


@dataclass(frozen=True)
class Spec:
    name: str
    pillar: str
    definition: str
    unit: str
    pit: str
    source: str
    direction: int = 0
    scope: str = "pool"

    def as_dict(self) -> dict:
        return asdict(self)


# 常用的时点规则描述（与 common.py 的规则编号一致）
PIT_BAR = "trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日"
PIT_FIN = ("lake_pit 带版本表：报表按 f_ann_date、财务指标按 T-039 v1a 对账可用日，之后第一个交易日起（规则 1）；"
           "同一期：报表取 as_of 时可得的最新版、财务指标取最早公告版")
PIT_EVT = "ann_date 之后第一个交易日起（规则 1）"
PIT_ANN = "巨潮发布时刻：只有日期 → 次一交易日；带时分且 ≤15:00 且当日交易 → 当日（规则 2）"
PIT_MARGIN = "trade_date 之后第 1 个交易日起（规则 3：as_of 用前一交易日的两融）"
PIT_PLEDGE = "统计截止日 end_date 之后第 2 个交易日起（规则 3）"
