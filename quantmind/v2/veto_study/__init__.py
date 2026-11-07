"""quantmind.v2.veto_study — 否决规则的事件研究（预登记 docs/v2/prereg/V1_veto_event_study.md）.

只评估、不改规则：六条否决（ST、审计非标、重大减持、解禁、立案、退市风险）各自的"状态 onset"作为事件，
d0 收盘起 1 / 5 / 20 / 60 个交易日的匹配对照 CAR（行业 + 市值 + 动量）与行业调整 CAR，按事件月聚类自助，Holm 校正。

- constants.py：读预登记常数（docs/v2/prereg/V1_constants.json）并记 sha256；
- data.py：交易日网格、价格宽表（复权收盘 / 成交 / 退市）、daily_basic 宽表、四维评分产物（研究池 / 行业 / 否决）；
- events.py：六条规则的状态矩阵与 onset（只读事件表与公告缓存，不读价格）；
- returns.py：退市感知的前向收益、动量、公告反应；
- car.py：匹配、行业调整、聚类自助、Holm、档位、功效；
- counterfactual.py：四维候选名单"有 / 无否决"的反事实（只描述）。
"""
