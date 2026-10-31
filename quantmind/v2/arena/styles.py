"""quantmind.v2.arena.styles — 风格选股：决策日的打分变换（StyleSpec）.

风格只回答"这个决策日按什么顺序排股票"，其余（池子、2N 缓冲、等权、整数手、成交）都交给原有的 AccountSimulator._decide。
transform(ctx) 拿到决策日 d、与 _decide 相同过滤后的候选（近 10 日有成交、账户板块、PIT adv20 前 universe_size），
返回 {股票: 分数}（越大越靠前）；返回 None 表示这天缺输入，不调仓（如实记录，不补）。
只能用 d 收盘时已经知道的数据：打分源按 as_of = d，特征见 data.py（价格到 d、财报 ann_date < d、行业按 d 的成分区间）。

内置五种（参数在这里固定，预登记见 docs/work/tasks/V2-G2.md）：
- ENS（基准）：ENS20 原样，与 T-052 完全一致；
- DEF 稳健：质量过滤（年化 ROE > 0，按公告日）后，按"低波动 + 低 beta"两项百分位的平均留前 50%，再按 ENS20 排；
- BAL 均衡：ENS20，同一申万一级行业最多 max(1, ⌊0.2 N⌋) 只（按 ENS20 顺序贪心，超出的不进候选）；
- AGG 激进：0.5 × ENS20 百分位 + 0.5 × (60 日动量、20 日换手两项百分位的平均)，选股池放宽到 PIT adv20 前 3000；
- CON 共识：ENS20、ENS63、RIDGE20 三个百分位都在前 30% 才入选，按三者平均排；任何一个源这天没有分数就不调仓。
另有一个不进矩阵的朴素基线（U3 稳健性附录用，2026-10-31，不属于 V2-G2 预登记）：
- REV5 5 日短期反转：近 5 个交易日复权涨幅最低的排前面（分数 = −5 日涨幅），池子、N、调仓、执行与 ENS 完全相同。
以后接 Alpha 的四维评分：data.add_scores("PILLAR_X", df) 之后 register_style(blend_style(...))，不改引擎。
"""
from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field

import pandas as pd

INHERIT = "inherit"


@dataclass
class StyleContext:
    d: pd.Timestamp
    data: object                      # ArenaData
    base: pd.Series                   # 引擎的基础打分（ENS20，决策日 d），未过滤、原顺序
    top_n: int
    eligible_fn: Callable[[], pd.Index]   # 与 _decide 相同的过滤（用到才算）

    @property
    def eligible(self) -> pd.Index:
        return self.eligible_fn()

    def score(self, key: str) -> pd.Series | None:
        """打分源 key 在 d 的分数，只留候选；这天没有这个源 → None。"""
        s = self.data.score_on(key, self.d)
        if s is None:
            return None
        return s.reindex(self.eligible).dropna()


@dataclass(frozen=True)
class StyleSpec:
    key: str
    label: str
    needs: tuple[str, ...]                                  # 用到的打分源（决定长窗口的起点）
    transform: Callable[[StyleContext], pd.Series | None]
    universe_size: object = INHERIT                         # 覆盖 SimConfig.universe_size；INHERIT = 不改
    params: dict = field(default_factory=dict)
    description: str = ""

    def to_json(self) -> dict:
        return {"key": self.key, "label": self.label, "needs": list(self.needs), "params": self.params,
                "universe_size": None if self.universe_size == INHERIT else self.universe_size,
                "description": self.description}


def _pct(s: pd.Series) -> pd.Series:
    return s.rank(pct=True)


# ------------------------------------------------------------------ 内置风格
def _ens(ctx: StyleContext) -> pd.Series:
    return ctx.base                                          # 原样（连顺序也不动），保证与 T-052 逐日一致


DEF_KEEP = 0.5
DEF_MIN_ROE = 0.0


def _defensive(ctx: StyleContext) -> pd.Series | None:
    """1. 质量过滤：d 之前已可用的最新一期财报（可用日 < d，T-039 PIT 规则 v1a，见 data.pit_fundamentals）的年化 ROE > 0，
       没有财报的不通过；
    2. 低风险：通过过滤的候选里，vol60、beta120 两项"越低越好"的百分位平均，留前 50%；3. 按 ENS20 排。"""
    e = ctx.score("ENS20")
    if e is None or e.empty:
        return None
    f = ctx.data.fundamentals(ctx.d)
    if not len(f):
        return None
    roe = f["roe_yearly"].reindex(e.index)
    e = e[roe > DEF_MIN_ROE]
    r = ctx.data.risk(ctx.d).reindex(e.index)
    x = r[["vol60", "beta120"]].dropna()
    if x.empty:
        return pd.Series(dtype=float)
    comp = (_pct(-x["vol60"]) + _pct(-x["beta120"])) / 2
    kept = comp[comp >= comp.quantile(1 - DEF_KEEP)].index
    return e.loc[sorted(kept)]


BAL_SHARE = 0.2


def industry_cap(n: int, share: float = BAL_SHARE) -> int:
    return max(1, int(math.floor(share * n)))


def _balanced(ctx: StyleContext) -> pd.Series | None:
    e = ctx.score("ENS20")
    if e is None or e.empty:
        return None
    e = e.sort_index()
    ind = ctx.data.industry(ctx.d).reindex(e.index).fillna("未分类")
    cap = industry_cap(ctx.top_n)
    cnt: dict[str, int] = {}
    keep = []
    for t in e.sort_values(ascending=False, kind="mergesort").index:
        g = ind[t]
        cnt[g] = cnt.get(g, 0) + 1
        if cnt[g] <= cap:
            keep.append(t)
    return e.loc[sorted(keep)]


AGG_W = 0.5
AGG_UNIVERSE = 3000


def _aggressive(ctx: StyleContext) -> pd.Series | None:
    e = ctx.score("ENS20")
    if e is None or e.empty:
        return None
    r = ctx.data.risk(ctx.d)
    x = pd.DataFrame({"e": e, "mom": r["mom60"].reindex(e.index),
                      "to": ctx.data.turnover20(ctx.d).reindex(e.index)}).dropna()
    if x.empty:
        return None
    tilt = (_pct(x["mom"]) + _pct(x["to"])) / 2
    return (AGG_W * _pct(x["e"]) + (1 - AGG_W) * tilt).sort_index()


CON_Q = 0.7
CON_SOURCES = ("ENS20", "ENS63", "RIDGE20")


def _consensus(ctx: StyleContext) -> pd.Series | None:
    parts = {k: ctx.score(k) for k in CON_SOURCES}
    if any(v is None or v.empty for v in parts.values()):
        return None
    x = pd.DataFrame(parts).dropna()
    if x.empty:
        return None
    p = x.rank(pct=True)
    agree = (p >= CON_Q).all(axis=1)
    return p[agree].mean(axis=1).sort_index()


REV_K = 5


def _reversal(ctx: StyleContext) -> pd.Series | None:
    """朴素基线：A 股 5 日短期反转（决策日 d 收盘时已知：复权收盘 d 与 5 个交易日前）。候选里一个分数都没有 → 不调仓。"""
    r = ctx.data.reversal(ctx.d, REV_K).reindex(ctx.eligible).dropna()
    return r.sort_index() if len(r) else None


def blend_style(key: str, label: str, weights: dict[str, float], *, universe_size=INHERIT,
                description: str = "") -> StyleSpec:
    """按若干打分源百分位的加权平均排序（例如四维评分 + ENS）。任何一个源这天没有分数就不调仓。"""
    w = {k: float(v) for k, v in weights.items()}

    def tf(ctx: StyleContext) -> pd.Series | None:
        parts = {k: ctx.score(k) for k in w}
        if any(v is None or v.empty for v in parts.values()):
            return None
        x = pd.DataFrame(parts).dropna()
        if x.empty:
            return None
        p = x.rank(pct=True)
        return (sum(p[k] * v for k, v in w.items()) / sum(w.values())).sort_index()
    return StyleSpec(key, label, tuple(w), tf, universe_size, {"weights": w}, description)


STYLES: dict[str, StyleSpec] = {}


def register_style(spec: StyleSpec) -> StyleSpec:
    if spec.key in STYLES:
        raise ValueError(f"style {spec.key} already registered")
    STYLES[spec.key] = spec
    return spec


register_style(StyleSpec("ENS", "ENS 基准", ("ENS20",), _ens, description="ENS20 原样（T-052 主配置的选股）"))
register_style(StyleSpec("DEF", "稳健", ("ENS20",), _defensive, params={"keep": DEF_KEEP, "min_roe_yearly": DEF_MIN_ROE},
                         description="质量过滤（决策日之前已可用的最新一期财报年化 ROE > 0；财报按 T-039 PIT 规则 v1a，"
                                     "data/lake_pit）→ 低波动（60 日）与低 beta（120 日，对全市场等权）百分位平均留前 50% → 按 ENS20 排"))
register_style(StyleSpec("BAL", "均衡", ("ENS20",), _balanced, params={"industry_share": BAL_SHARE},
                         description="ENS20，同一申万一级行业最多 max(1, ⌊0.2N⌋) 只"))
register_style(StyleSpec("AGG", "激进", ("ENS20",), _aggressive, universe_size=AGG_UNIVERSE,
                         params={"ens_weight": AGG_W, "universe_size": AGG_UNIVERSE},
                         description="0.5 × ENS20 百分位 + 0.5 × (60 日动量、20 日换手百分位平均)；选股池放宽到 adv20 前 3000（允许小盘）"))
register_style(StyleSpec("CON", "共识", CON_SOURCES, _consensus, params={"quantile": CON_Q},
                         description="ENS20、ENS63、RIDGE20 都在前 30% 才入选，按三者百分位平均排；缺任何一个源就不调仓"))
register_style(StyleSpec("REV5", "朴素基线：5 日反转", (), _reversal, params={"lookback_td": REV_K},
                         description="分数 = −(复权收盘 d / 5 个交易日前 − 1)，近 5 日跌得最多的排前面；不用任何模型打分。"
                                     "只用于 U3 稳健性附录（与 K 块同窗口、同池子、同 N、同调仓、同执行），不进矩阵、不属于预登记"))
