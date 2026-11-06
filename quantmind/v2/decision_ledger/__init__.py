"""quantmind.v2.decision_ledger — 决策账本（D1）.

把每个决策日展示给用户的动作和理由冻结下来，记录用户照做与否，到期后用价格面板打分。
口径见 docs/v2/prereg/D1_decision_ledger.md。旁路：只读现有产物，只写 data/line_a_v2/v2/decision_ledger/。
不写个人持仓库，不读个人目录，不存金额、资金规模、持仓股数。不调用任何外部模型。
"""
