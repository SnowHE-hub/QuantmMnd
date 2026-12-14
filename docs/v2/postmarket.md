# V2 D2 · 盘后复盘（后端与接口）

- 代码：`quantmind/v2/postmarket/`（`review.py` 各部分与整页、`attribution.py` 归因、`evaluate.py` 事后评价、`market.py` 市场回顾、`postmarket.yaml` 口径）；接口 `quantmind/v2/api/postmarket.py`（只 GET，经 `quantmind.v2.api.include` 挂载，只接受本机客户端）。前端 F4 由 Delta 接。
- 全部描述性：样本小，不作策略判定，不据此调整任何规则。只用决策日收盘及以前可得的数据；每个数字带来源字段或证据编号；缺数据写"—"和原因。
- 隐私：个人持仓只在本机使用（只读打开本机持仓库），不调用任何外部模型，不写日志、不落盘；访问日志里 `/api/v2/postmarket` 的查询参数（account=）由 holdings 模块的过滤器换成 `***`。

## 接口
| 路径 | 内容 |
|---|---|
| `GET /api/v2/postmarket/{date}?account=` | 整页；没有 account 时只给公开部分 |
| `GET /api/v2/postmarket/{date}/market` | 指数涨跌、广度（m_market）、涨跌停家数（F1）、市场态势（Alpha） |
| `GET /api/v2/postmarket/{date}/attribution?account=` | 持仓当日盈亏归因（本机） |
| `GET /api/v2/postmarket/{date}/suggestions?account=` | 昨日建议对错（B4 诊断、D1 精选候选、正式日报委托） |
| `GET /api/v2/postmarket/{date}/hitrates` | 四维命中率、红队 / 大脑规则、F7 各角色核验率 |
| `GET /api/v2/postmarket/{date}/watch?account=` | 明日观察 |
| `GET /api/v2/postmarket/arena` | G3 赛马近期排名（只展示，不切换） |

`date` = `YYYY-MM-DD` 或 `latest`；非交易日按之前最近的交易日；非法日期、晚于今天 → 422。

## 口径
- **当日盈亏** = 每只股票（含当天清仓的）"已实现 + 未实现 + 累计现金红利"的当日变化 = 净现金流 + 市值的变化，与 ledger 的总资产变化同口径（当天买卖的费用、印花税、红利税、除息日的现金红利都在里面）。按个股、按四维综合分（前一交易日、研究池五分位）、按风格（60 日年化波动在研究池的三分位）、按板块分组；没有分组信息的进"—（原因）"组，所以每种分组的各组之和都等于总数，恒等式写进 `checks`（有测试）。
- **昨日建议**：决策日 = d 往前第 h 个交易日（h = 1、5）。事后收益用 `quantmind.line_a.api_analytics.forward`（与 `/api/forward` 同一个函数：T+1 开盘复权买入、第 h 日收盘，入场日停牌 / 开盘涨停不评价，超额 = 个股 − 研究池等权）。"算对"的口径登记在 `postmarket.yaml`。样本少于 20 只给计数。
  - **B4 持仓诊断与 D1 盘前计划都不落盘，按决策日当时的数据重算**（`quantmind.v2.exits.diagnose`、`quantmind.v2.premarket.build`；两者都时点正确）。输出里有 `recomputed: true` 与 `recomputed_note`："不是当时页面上实际展示的那一版"——之后改过账本、补过数据时结果会不同。
  - D1 只评价精选候选（当作买入建议）；D1 的持仓操作清单照搬 B4，已在 B4 部分评价，不重复计数。
- **四维命中率**：只用决策日当天的评分文件；那天没有评分文件就返回缺失并写明原因（不往前找最近一份：命中率要和持有期起点对齐），同时给出 `nearest_earlier_score_date` 供参考。

## 设计说明（未实现，后续任务）：持久化每天的诊断，做严格回看
目的：评价"当时实际展示给用户的那一版"，而不是重算版。
- **位置**：本机私密目录 `~/.local/share/quantmind/personal/snapshots/`（与持仓库同一个目录，700 权限，在所有 git 仓库之外）。不写到 `data/line_a_v2/`。
- **内容**：每次用户打开持仓诊断 / 盘前计划时，追加一条快照：`{saved_at, as_of, kind: diagnosis|premarket, account_id, config_version, code_version(git HEAD), inputs_fingerprint, payload, sha256}`。`payload` 只存动作、触发规则、价位、建议股数这些展示内容。
- **只追加**：按月一个 JSONL 文件（`snapshots-YYYY-MM.jsonl`），只追加不改写；每行带本行内容的 sha256 和上一行的 sha256（哈希链），回看时校验链没断、没被改。
- **读取**：D2 的"昨日建议"优先读当天最后一条快照，没有快照再退回重算，并在输出里标明用的是哪一种。
- **隐私**：快照里有持仓，权限 600，不进任何外部调用、不进日志；删除账户时一并删除（需要用户确认）。
- **测试计划**：临时目录；哈希链被改动一行时校验失败；有快照时优先读快照、没有时退回重算；快照文件不出现在 git 工作树里。

## 已知问题
- 真实数据里正式日报只有 10-23 一天、Agent 大脑标记从 10-23 起，所以 1 日 / 5 日的委托评价、大脑规则命中率暂时是"缺失"或计数为 0。
- 重算版受之后的账本修改、数据补录影响（见上面的设计说明）。

## 公开部分落盘（C14）

`quantmind/v2/postmarket/public.py`：把现有各段函数算出的公开部分写成 `<数据根>/v2/postmarket/review/<d>.json`（`pr-1`），供手机导出读（《手机快照导出》12.4 节）。不给持仓库、不给账户；持仓诊断只写 `personal`；逐只股票的事后收益、均值、提升、证据编号、两融余额都不写。写之前过账本隐私闸，原子替换。命令行：`python -m quantmind.v2.postmarket.public [--date d] [--data-root 根]`，标准输出一行 JSON 状态，退出码 0（写了）/ 3（隐私闸命中，没写）。还没有接进夜间生产（待主控裁定）。
