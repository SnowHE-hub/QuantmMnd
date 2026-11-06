# 校园网下用 Claude 暂代 DeepSeek：摸底（已在隐私问题处停下）

Sub1，2026-11-06。本文件是只读摸底的记录，0 次模型调用。

**状态：停在第一步。** 派工要求是：请求里发现账户规模或持仓就停下报告。Agent 大脑命中了这一条，所以第 3、4 项没有做，U22 预登记、代码和 dry run 都没有开始。第 2 项只有下面的初步算术。

## 1. 隐私：大脑把三档账户的资金和持仓发给模型

- 工具 `formal_plan`（qm-t035 `quantmind/line_a/brain.py:78-88`，注册在 146 行）返回给模型的内容，每一档都有 `equity`、`cash`、`holdings`（股票代码列表）、`orders`（方向、代码、估算股数）。[代码]
- 这三档是 T-057 的纸面账户，配置在 `configs/line_a_v2/formal.yaml`，不是 `~/.local/share/quantmind/personal/` 里的个人持仓库。个人持仓库本次没有打开。[代码]
- `assert_public` 拦不住它：用虚构数值构造同样结构的工具结果，检查直接放行（`/home/lenovo/c3_scratch/s1_i.py`）。标记里没有 equity、cash、holdings 这些词。[实测]
- **已经发生过**：`research/daily/*/brain_run.json` 共 3 份（10-23、10-28、10-30），`formal_plan` 各调用 1 次。`brain.py` 只有 30c603e（10-24）这一个版本，这 3 次都是用它运行的（10-23 是 as_of 日期，文件写于之后）。发送对象是 DeepSeek。这里只数了工具调用次数，没有打开工具返回的内容。[实测]
- 现状：校园网下 `daily_shadow.sh:78` 连不上 DeepSeek，大脑被跳过，不会发送。开着热点时，大脑照常运行并发送。这是生产现状，本次没有改动。[代码]

其他使用点都没有命中：

| 使用点 | 请求里的数据 | 过 `assert_public` | 账户规模或持仓 |
|---|---|---|---|
| research：A1–A4、A6 | 财报、公告、事件等公开数据 | 是（`LLM.chat`） | 无。`f6_research.py:279` 只传代码和角色，`category` 不进请求。`slices`、`roles`、`tools_more`、`tools_data`、`loop`、`rewrite` 里搜不到相关字段 [代码] |
| research：F9 转写 | 已有声明的骨架 | 是 | 无 [代码] |
| 大脑其余工具 | `market_state`、`bypass_events`、`risk_card`、`research_summary`、`announcements`、`event_chains` | 是 | 无。按列名和键名核对过 10-30 的文件，没看行内容 [实测] |
| 助手 | 用户问题和公开工具结果 | 是，另有 `privacy.screen_question` | 持仓诊断只在本机，模型看不到 [代码] |
| `x4_gold` | 公告标题和类别说明 | 是 | 无。一次性离线任务，用量没有查 [代码] |
| U20 pass^k | 与 A1 相同 | 是 | 无。预登记对象是 deepseek-flash，不能换模型 [文档] |

一处间接关联：F6 按“持仓 × 重大事件”选股（`latest_holdings`），被研究的股票名单与纸面持仓相关，但请求里没有说明这一点。[推断]

## 2. 用量（账本 `research/daily/<日>/ledger/`，不含缓存命中）

三个完整的生产日 10-23、10-28、10-30 的平均值。10-22 含开发调用，10-27 缺状态文件和大脑，10-29 被证书校验挡住，都不计入。[实测]

| 环节 | 调用次数 / 天 | 输入 tokens / 天 | 输出 tokens / 天 | DeepSeek 费用 / 天 |
|---|---|---|---|---|
| research | 约 614 | 约 1,218 万 | 约 235 万 | 约 ¥12.81 |
| F9 转写 | 约 38 | 约 10.8 万 | 约 2.5 万 | 约 ¥0.20 |
| 大脑 | 约 6 | 约 10.7 万 | 约 0.9 万 | 约 ¥0.07 |
| 助手 | 账本只有 10-26 一天，3 次 | 共 1.7 万 | 共 0.15 万 | ¥0.014 |

research 的输入里约 73% 是 DeepSeek 的缓存命中，所以 DeepSeek 便宜。`ExternalLLM` 不发 `cache_control`，换成 Claude 后这部分按全价计。[代码]

## 3. 费用（初步算术，未完成）

按上表 token 数和 `llm_budget.yaml` 单价，不计缓存。这里假设 Claude 的 token 数与 DeepSeek 相同，实际会有差异。[推断]

| 模型 | research + 转写 / 天 | 11-06 到 11-30（约 17 个交易日） |
|---|---|---|
| Sonnet 5.5 | 约 48.3 美元 | 约 820 美元 |
| Haiku 5.5 | 约 2.41 美元 | 约 41 美元 |

- `claude_agent_eval` 还剩 14.96 美元，扣掉 U22 的 6 美元后是 8.96 美元。
- 所以 Sonnet 不可行。Haiku 跑满每天 40 案也不够，余额约撑 4 天；要撑到 11-30，每天只能跑约 8–9 案。

## 4. 没有做的部分

- 桶的选项与推荐、开关方案、账本和结果的模型标记、shadow 历史口径：**未做**。
- 已知一个前提：qm-t035 的 `harness/llm.py` 没有 `ExternalLLM`，生产树要先移植才能调 Claude。[代码]
- U22：**未开始**，没有预登记、代码和样本。
