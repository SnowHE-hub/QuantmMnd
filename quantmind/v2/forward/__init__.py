"""quantmind.v2.forward — 让市场当裁判：ENS 前瞻判定（预登记 docs/v2/prereg/M1_ens_forward_verdict.md）.

- verdict.py：判定规则的纯函数和冻结常数的读取（不读行情）；
- ens_eval.py：按预登记口径读 F3、算已到期标签；只读，不写任何产物；
- paper_control.py：纸面账户的“沪深 300 + 现金”对照账户（只读账本，旁路文件）。
"""
