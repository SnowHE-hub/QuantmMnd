"""quantmind.v2.postmarket — 盘后复盘后端（D2，Beta；前端 F4 由 Delta 接）.

- review.py：各部分与整页（市场回顾、持仓盈亏归因、昨日建议对错、赛马排名、各维 / 各 Agent 命中率、明日观察），依赖可注入；
- attribution.py：当日持仓盈亏归因（与 ledger 同口径；按个股 / 四维分位 / 风格 / 板块，各组之和等于总数，恒等式写进 checks）；
- evaluate.py：建议与信号的事后评价（api_analytics.forward，与 /api/forward 同口径），样本不足只给计数；
- market.py：市场回顾的公开数据；postmarket.yaml：口径与参数。
只用当天收盘及以前可得的数据；全部描述性，不据此改任何规则；个人持仓只在本机，不调用外部模型，不写日志、不落盘。
"""
