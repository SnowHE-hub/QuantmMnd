"""quantmind.v2.holdings — 个人持仓账本与估值（Beta，V2 P2.1）.

- store.py：本机 SQLite 账本（账户 / 持仓批次 / 交易流水 / 关注与模拟持仓），带版本迁移、输入校验、CSV 导入导出；
- refdata.py：校验用的参考数据（股票代码表、交易日历、分红送转事件），可注入（测试用合成数据）；
- valuation.py：按交易流水重放 + 除权除息调整（与 sim_account / ledger 同口径）→ 股数、成本、浮盈、T+1 可卖、权重。

隐私：持仓、成本、股数、账户规模只在本机计算和存放；这个包不导入、不调用任何 LLM 层（quantmind.line_a.harness），
有测试强制检查（tests/v2/test_holdings_privacy.py）。
"""
