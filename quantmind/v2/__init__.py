"""quantmind.v2 — QuantMind V2：个人 AI 量化助手（四维投研、持仓管家、策略赛马、每日作战闭环、个人 Agent 助手）.

总体规划：docs/quantmind_v2_master_plan.md；状态机：state/refactor_checkpoint.json。
每个子模块由一个子代理负责，文件域互不重叠：
- pillars/、regime.py（Alpha：四维特征与评分、市场态势与权重）
- holdings/、exits/（Beta：个人持仓账本、卖出与调仓诊断）
- arena/（Gamma：多策略赛马模拟）
- daily/（Delta 与 Alpha / Beta 协作：盘前作战、盘后复盘）
- assistant/（个人 Agent 助手）
- api/<模块>.py（各自的只读 / 本机写接口，由 api/__init__.py 统一挂载）
原则：所有数字由代码按时点数据计算并可核对；Agent 只做解释，结论带证据编号并经代码校验；个人持仓数据只在本机，不发给任何外部模型。
"""
