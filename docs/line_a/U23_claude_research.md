# U23：DeepSeek 不通时用 Claude 临时跑研究

**这是临时方案，到 2026-11-30 为止。** DeepSeek 恢复后不再走这条路，到期后代码拒绝运行。默认关闭：标记文件不存在时，生产和没有这次改动时完全一样。

依据：`docs/v2/proposals/claude_for_deepseek_20261106.md`（摸底）、`docs/v2/prereg/U22_claude_vs_deepseek_results.md`（U22 结果）、`docs/v2/judge/P6.5-U22.md`（Judge 第 3、7 节）。这三份在 qmv2。

## 1. 做什么

用户选定的方案：`claude-haiku-5-5`、effort high、提示缓存，全角色（A1–A4、A6、F9），每天不超过 5 案，美元日上限 0.50，只走 `claude_agent_eval` 桶。

| 项目 | 做法 | 位置 |
|---|---|---|
| 开关 | `daily_shadow.sh` 的“DeepSeek 不通”分支判断标记文件 `~/t030_scratch/research_claude.json` | `scripts/line_a/daily_shadow.sh` |
| 运行时机 | 排在 ledger 之后，是最后一个软步骤 `research_claude`，总超时 55 分钟 | 同上 |
| 调用层 | 只移植 Claude 这条路，不移植 `ExternalLLM` | `quantmind/line_a/harness/claude_llm.py` |
| 编排 | 读标记、选案、跑研究、写报告 | `quantmind/line_a/claude_research.py` |
| 改动 F6 | `run_research` 多一个 `select_fn=None`，DeepSeek 路径不传 | `quantmind/line_a/f6_research.py` |

大脑不跑，`formal` 不带 `--with-brain`，和现在 DeepSeek 不通时一样。

## 2. 启用、停用、切回

前提：分支已由主控在生产空闲时合并到 `t/035-line-a-v2-p0`（`bash` 边跑边读脚本，不能在运行中改 qm-t035 的文件），用户已批准启用。

**启用**：写标记文件。内容必须是下面的字段，只能收紧，不能放宽。

```bash
cat > ~/t030_scratch/research_claude.json <<'JSON'
{"model": "claude-haiku-5-5", "effort": "high", "cache": true, "max_cases": 5, "daily_cap_usd": 0.5, "expires": "2026-11-30"}
JSON
```

下一次 00:30（悉尼）的运行生效。要 DeepSeek 不通才会跑，不用改 crontab。

**停用**：`rm ~/t030_scratch/research_claude.json`。不需要做别的。当天还没跑到这一步就不会跑；已经开始的不会被中断，要中断只能等它结束或超时。

**切回 DeepSeek**：
1. 网络恢复（或开热点）当天，`curl` 通，脚本自动走原来的 DeepSeek 分支，Claude 不运行。忘了删标记文件也不会花钱。
2. 确认 DeepSeek 连续两天 `research` 正常后删掉标记文件。
3. `research/daily` 从 10-31 起断档，这件事和本方案无关。恢复后历史都超过 10 个交易日，第一天 A1–A4 全跑，受 ¥15 日预算约束。Claude 的结果不会带回去（第 5 节）。

**到期**：标记文件的 `expires`、桶窗口都到 11-30，之后都拒绝，不发送，当天生产不受影响。继续用要用户决定并改 `llm_budget.yaml`（12-01 组织余额重置）。到期后代码和分支可以留着不动，也可以回退这个分支的提交，不影响数据。

**怎么看结果**：`data/line_a_v2_claude/research/daily/<as_of>/f9_research.md`，`status.json` 里有状态、费用、名单比例、按角色的用量。累计用 qmv2 的 `ProviderBudget(cfg, bucket="claude_agent_eval").claude_spent()`。

## 3. 5 案怎么选

`f6_research.py` 的 171、176、206 行在 `max_cases` 之前就选入，名单最多约 27 只，所以只改 `max_cases` 限不住。`claude_research.make_selector` 改了三个上限，再硬截断。

| 优先级 | 类别 | 名额 | 理由 |
|---|---|---|---|
| 1 | 持仓 × 重大事件 | 最多 2 | F6 里优先级最高，对纸面组合最有用。这类每天 10–15 只，不设限就全是它，名单等于纸面持仓的子集 |
| 2 | 其余重大事件 | 最多 1 | 保留 F6 “事件先于排名”的顺序 |
| 3 | 排名靠前 | 剩下的，至少 2 | 先是 20 日、63 日都靠前的，再交替，和 F6 相同 |
| — | 抽查样本 | 0 | 40 案时占 5%，5 案时要占 20%，这份研究只有用户自己读，撑不起这个份额 |

- 名额不流动：持仓类不足 2 只时，空出来的给排名，事件类不多占。
- 大脑请求不用。
- 排名类跳过 10 个交易日内 Claude 研究过的股票。这里的历史只用来轮换，不沿用结果，否则每天是同样几只。
- 持仓类和事件类不看新鲜度，和 F6 一样，同一只可能连着几天被研究。
- **名单里纸面持仓的比例**：排名靠前的股票本身也常是纸面持仓，所以 2 只的限额管不住比例。日志和 `status.json` 的 `list` 写明只数和比例，≥ 80% 时写警告。2026-11-05 的真实名单是 4 / 5。请求里没有持仓标记，比例只写在本地。

## 4. 预算

- **桶**：`claude_agent_eval`，账本文件 `prod_research_claude-haiku-5-5.jsonl`，和实验账本在同一目录，同一把锁。不改 `llm_budget.yaml`，不碰 `claude` 桶（全局合计只读）。上限、窗口、账本目录都从 `qmv2-integration/configs/v2/llm_budget.yaml` 读，读不到就拒绝。
- **日上限**：每次发送之前在预算锁里判断 `已结算 + 别的进程没结算的占额 + 本次占额 ≤ 上限`。本进程的占额挡住时等它们结算，已结算加本次就超线时停止，之后所有线程都不再发送。
- **为什么不用 `claude_worst` 做日上限**：它把字节数当 token 数，请求体过 100 KB 就落到第二档，再取 1 小时写入价。A6 的一步约 150 KB，要占 0.23 美元，几乎是日上限的一半。日上限的占额是 `(字节数 / 2 × 5 分钟写入价 + max_tokens × 输出价)`，同样的请求约 0.025 美元。U22 的 382 次 Haiku 请求里字节 / token 最小 2.31、中位 2.34 [实测，只有 A1]。桶的硬上限仍然按 `claude_worst`，不变。
- **哪些算当天**：`as_of` 相同或 UTC 日期是今天，两者取并集，所以补跑不会多一份上限，跨 UTC 午夜也不会。
- **F9 的份额**：案例阶段停在 0.485，留 0.015 给 F9 要点，5 案的 F9 按投影约 0.006 美元 [推断]。
- **fail-closed**：账本损坏、预算配置读不到、窗口外、到截止时间，都不发送。崩溃或读超时留下的占额按花掉算，桶里一直占着，核对账单后可以人工追加 release 行。

## 5. 数据根

所有产物写到 `data/line_a_v2_claude/`：`research/daily/<as_of>/`、`research/_llm_cache/`。`data/line_a_v2/` 只读 F4、旁路事件、证券名称和纸面持仓（T-057 的账本）。个人持仓库不读。

模型标记：账本文件名和每行、`status.json`、`f6_cases.parquet` 的 `model` 列、`f9_research.md` 开头、角色 JSON 的 `model`。

**不进 10 日沿用**：DeepSeek 的 `history` 只读自己的根，看不到这里。Claude 自己也不沿用：选案之后清掉 `fresh` 和 `last`，每案都是全角色重跑。

**下游核对**（Judge 的报告说这一点还没核实，这里逐一核对过）：

| 读取方 | 根 | 结论 |
|---|---|---|
| `formal.py:156` 等，`brain.py` | `out_root`，默认 `data/line_a_v2`；`daily_shadow.sh` 不传 `--out-root` | 读不到 |
| `ledger.py` | `OUT` 常量；只读 `runs`、`books`，不读研究 | 读不到 |
| `api_server.py`、`api_analytics.py`、`mcp_server.py` | `OUT` 常量 | 读不到 |
| qmv2 的 `postmarket/review.py:31`、`exits/events.py:25` 和 qmv2 的 `api_server.py` 等 | `OUT` 常量 | 读不到 |
| 前端 | 只经 API；`frontend/src/data/catalog.json` 是 10-25 的静态快照 | 读不到 |
| 通配 | 两个仓库里没有 `line_a_v2*` 这类写法，也没有扫描 `data/` 目录的代码 | 无 |

代价：日报和前端看不到 Claude 的研究，要单独看 `f9_research.md`。用户已经知道。

## 6. 失败隔离和隐私

- `research_claude` 是软步骤，排在 ledger 之后，`ALL DONE` 早就写过，所以失败、超时、超预算都不影响 formal、ledger，当天不会记成 FAILED。
- 代价：这一步的时间会推迟 `cron_daily_shadow.sh` 更新 `last_end` 和保留策略，最多 55 分钟。
- 时间线：30 分钟后不开新案例，40 分钟后案例阶段不再发请求，45 分钟后全部不再发请求，55 分钟 `timeout`，再过 60 秒 SIGKILL。
- 请求过 `assert_public`，再对整个请求体过 `assert_public_body`（含工具定义和 system），命中就不发送。
- 账户规模、持仓数量、资金不外发。研究名单本身来自纸面持仓，用户已经知道；`f6_research.py` 只把代码和角色传给模型，`category` 不进请求。
- 密钥只在发送那一刻读，只读 Windows 系统环境变量 `CLAUDE_API_KEY`，不读 `ANTHROPIC_API_KEY`。始终校验证书。

## 7. 费用

按 U22 实测的 m_i = 1.427、m_o = 1.850，N = 5。公式同 `scripts/v2/u22_e1.py` 的 `daily_cost`，算术见 `/home/lenovo/c3_scratch/u23_cost.py`。

| 情形 | 美元 / 天 |
|---|---|
| 判定口径（读取占全部输入 66%，模拟值） | 0.411 |
| HCL 实测读取占比 32.3% | 0.505，超上限 |
| 只算运行内部 18.5% | 0.542 |
| 不缓存 | 0.533 |
| 其他角色的 m_o 比 A1 高 30%（读取按模拟值） | 0.500，正好到线 |

- 17 个交易日：0.411 美元 / 天约 7.0 美元，上限 0.50 时最多 8.5 美元，桶里余额 9.383 美元放得下。
- **破发点**：U22 算的是总费用 ≤ 0.50，要求读取占比不低于 33.9%。实际门槛更紧：案例阶段停在 0.485，最后一步还要 0.02–0.03 美元的占额，所以 **5 案全部完成大约要总费用 ≤ 0.46–0.485，读取占比约 39%–49%**。低于这个数，日上限会截断，案例少于 5，排在后面的（排名类）先丢。
- 读取占比 32.3% 时每案约 0.10 美元，大约完成 4 案。
- 只有 A1 有 U22 证据。A2–A4、A6、F9 在 Claude 上的质量、步数、费用都是外推。`status.json` 的 `usage` 会记录第一批实测，`read_share` 是最要看的数。

## 8. 验证

`tests/test_line_a_claude_research.py`、`tests/test_line_a_daily_shadow_claude.py`；替身 dry run `scripts/line_a/u23_dry_run.py`（真实湖只读，账本和数据根在临时目录，联网 0 次）。

## 9. 没有验证的内容

- 从未真实调用过，所以请求没有被 Anthropic 接受过。缓存臂的请求体和 U22 的 HCL 结构相同，`_body` 与 qmv2 `ExternalLLM` 逐字节比过，但 HCL 只跑过 A1。
- 校园网能不能连上 `api.anthropic.com`：证书校验失败时停止，不发送。
- A2–A6 的字节 / token 比值没有测过，只有 A1 的 2.31。比 2 更小时占额偏小，账本记的仍然是真实费用。
- 持仓类、事件类名单上 Haiku 的研究质量。
- dry run 的替身没有调用带 `ann_id`、`query` 必填参数的工具（`read_document`、`locate_section` 等）。
