"""quantmind.v2.exits — 卖出与调仓诊断（Beta，V2 P2.2）.

- schema.py：RuleContext / RuleResult / ScoreInfo / RegimeInfo / EventItem 与固定的动作集合；
- rules.py：规则库，每条规则是纯函数（输入 RuleContext + 配置参数，输出 RuleResult），参数在 configs/v2/exits.yaml；
- costs.py：双边交易成本（佣金最低 5 元、过户费、卖出印花税、冲击成本档位）、整手取整后的剩余现金；
- expected.py：评分百分位 → 历史 20 日超额收益的映射（只用当时已到期的样本），给换股规则估计预期增益与不确定性；
- providers.py：评分（ScoreProvider：临时用 F3 ENS 20 日 + f5c 风险卡）与市场态势（RegimeProvider：临时用 m_market）接口；
- events.py：事件来源（每日运行的旁路重大事件、Agent 大脑标记、数据湖的审计 / 减持 / 解禁 / 业绩预告）；
- context.py：把持仓估值、行情、事件、评分、态势拼成每只持仓的 RuleContext（所有读数据的地方都在这里）；
- diagnose.py：每只持仓合成一个动作（固定集合，优先级 否决 > 止损 > 止盈 > 换股 > 加仓 > 持有），接口与命令行；
- sanity.py：T-052 W6 10 万账户的口径核对与描述性冒烟（docs/v2/holdings_exits.md 第 6 节）。

都是待验证的研究臂：规则阈值是启发式的，正式评估在 Gamma 的预登记赛马里做。
隐私：不导入、不调用 LLM 层（quantmind.line_a.harness），持仓数据只在本机计算（tests/v2/test_holdings_privacy.py）。
"""
