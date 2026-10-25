"""quantmind.v2.assistant — 个人 Agent 助手后端（S1，V2 P5.1；原计划 Alpha，10-26 改派 Beta）.

- engine.py：一次提问（输入校验 → 隐私检查 → 预算 → 受约束的工具循环 → F7 校验与拼装 → 本机持仓段落 → 记录）；
- tools.py：给外部模型的只读公开数据工具（财报、预告快报、审计质押、公告、事件链、风险卡、行情、四维评分、市场态势）；
- answer.py：输出结构、F7 校验（quantmind.line_a.harness.verifier）、没通过的声明与句子删掉并列出；
- privacy.py：问题文本发送前的本机隐私检查；local.py：持仓诊断只在本机生成，拼进 local_sections；
- assistant.yaml：模型、预算（单次 / 每日）、超时、输入上限。
隐私：个人持仓、成本、股数、账户规模与账户名不发给任何外部模型（tests/v2/test_assistant_privacy.py 拦截请求体检查）；
密钥只由 quantmind.line_a.harness.llm 读取、不打印；始终校验证书。
"""
