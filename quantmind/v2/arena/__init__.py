"""quantmind.v2.arena — 多策略赛马竞技场（Gamma）：风格选股 × 退出规则 × 资金档 × 持股数，同一个按股数记账的模拟器.

- data.py：输入数据（复用 T-052 的取数），一次加载、多次模拟共用；风格要用的按时点特征；
- styles.py：风格（StyleSpec，决策日的打分变换；以后 Alpha 的四维评分可以直接注册成风格，不改引擎）；
- exits.py：退出规则（每日收盘后判断，次日开盘起走原有的委托撮合）；
- engine.py：ArenaSimulator（LedgerSimulator 的子类，不改 sim_account 的交易逻辑）与单次运行、会计核对；
- metrics.py / phases.py：指标、确认性比较的移动块自助区间、市场阶段划分（规则事先固定）；
- matrix.py：登记的组合矩阵与确认性比较（预登记见 docs/work/tasks/V2-G2.md）；
- store.py：结果的读写（只写 data/line_a_v2/v2/arena/）。
说明文档：docs/v2/arena.md。只读研究，不形成交易指令。
"""
