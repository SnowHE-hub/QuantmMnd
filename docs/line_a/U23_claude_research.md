# U23：DeepSeek 不通时用 Claude 临时跑研究

**这是临时方案，到 2026-11-30 为止。** DeepSeek 恢复后不再走这条路，到期后代码拒绝运行。默认关闭：标记文件不存在时，生产和没有这次改动时完全一样。

**当前决定**：U23 降级，合并但保持关闭，决策账本上线后才启用。

依据：`docs/v2/proposals/claude_for_deepseek_20261106.md`（摸底）、`docs/v2/prereg/U22_claude_vs_deepseek_results.md`（U22 结果）、`docs/v2/judge/P6.5-U22.md`（Judge 第 3、7 节）、`docs/v2/judge/U23.md`（U23 的 Judge，B1、B2）。这些在 qmv2。

## 1. 做什么

用户选定的方案：`claude-haiku-5-5`、effort high、提示缓存，全角色（A1–A4、A6、F9），每天不超过 5 案，美元日上限 0.50，只走 `claude_agent_eval` 桶。

| 项目 | 做法 | 位置 |
|---|---|---|
| 开关 | `daily_shadow.sh` 的“DeepSeek 不通”分支判断标记文件 `~/t030_scratch/research_claude.json` | `scripts/line_a/daily_shadow.sh` |
| 运行时机 | 排在 ledger 之后，是最后一个软步骤 `research_claude`，总超时 55 分钟 | 同上 |
| 调用层 | 只移植 Claude 这条路，不移植 `ExternalLLM` | `quantmind/line_a/harness/claude_llm.py` |
| 编排 | 读标记、选案、串行跑研究、写报告 | `quantmind/line_a/claude_research.py` |
| 改动 F6 | `run_research` 多一个 `select_fn=None`，DeepSeek 路径不传 | `quantmind/line_a/f6_research.py` |

`formal` 不带 `--with-brain`，和现在 DeepSeek 不通时一样。大脑是标记文件里单独的开关，见第 9 节。

## 2. 启用、停用、切回

前提：分支已由主控在生产空闲时合并到 `t/035-line-a-v2-p0`（`bash` 边跑边读脚本，不能在运行中改 qm-t035 的文件），决策账本已上线，用户已批准启用。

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
3. `research/daily` 从 10-31 起断档，这件事和本方案无关。恢复后历史都超过 10 个交易日，第一天 A1–A4 全跑，受 ¥15 日预算约束。Claude 的结果不会带回去（第 6 节）。

**到期**：标记文件的 `expires`、桶窗口都到 11-30，之后都拒绝，不发送，当天生产不受影响。继续用要用户决定并改 `llm_budget.yaml`（12-01 组织余额重置）。11-30 后标记文件忘删不花钱，但每天 cron.log 会写 STALE，所以到期要删。到期后代码和分支可以留着不动，也可以回退这个分支的提交，不影响数据。

**怎么看结果**：`data/line_a_v2_claude/research/daily/<as_of>/f9_research.md`，`status.json` 里有状态、费用、名单比例、按角色的用量、字节 / token 比值。累计用 qmv2 的 `ProviderBudget(cfg, bucket="claude_agent_eval").claude_spent()`。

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

## 4. 串行、截断和时间

**为什么串行**：触线时进行中的案例整案作废，已花的钱没有产出（`f6_research.py` 的 `one()`、`slices.run_case`）。4 线程时几个案例同时作废，持仓类也可能丢（Judge 模拟：读取占比 66% 时 40 天里 14 天不足 5 案，最差 2 案）。所以 `WORKERS = 1`，只有一案在途，排在后面的先丢。

**开新案例之前看剩余额度**（`admit`）：放不下就不开。估计值取当天已完成案例里最贵的一案，第 1 案要求至少剩 0.05 美元。

**模拟**：`scripts/line_a/u23_sim.py`，真的 `ClaudeBudget`、`ClaudeLLM`、`run_research`、`admit`，虚拟时钟，每个场景 40 天，每天从生产 96 个完整案例里抽 5 案，逐步 token 乘 U22 的 m_i、m_o。

| 读取占比 | 5 案 / 4 案 / 3 案（天） | 平均完成 | 第 5 名额完成率 | 平均花费 | 平均白花 | 最长分钟 |
|---|---|---|---|---|---|---|
| 66%（判定口径） | 38 / 2 / 0 | 4.95 | 95% | 0.426 | 0.0019 | 52.1 |
| 52.9% | 23 / 17 / 0 | 4.58 | 57% | 0.438 | 0.0126 | 48.0 |
| 39.6% | 4 / 36 / 0 | 4.10 | 10% | 0.418 | 0.0064 | 45.9 |
| 32.3%（HCL 实测） | 0 / 39 / 1 | 3.98 | 0% | 0.417 | 0.0024 | 42.9 |
| 18.5%（运行内部） | 0 / 36 / 4 | 3.90 | 0% | 0.441 | 0.0056 | 41.3 |
| 66%，m_o 再高 30% | 0 / 40 / 0 | 4.00 | 0% | 0.414 | 0.0078 | 51.7 |

- 上表各场景里，名额 1–3（持仓类、事件类）全部完成，丢的是第 5、第 4 名额。这 6 个场景都没有出现少于 3 案的一天。
- 最后一行的第 5 案主要不是钱不够：40 天里 31 天到 45 分钟没开成。
- **准入规则的比较**（平均完成 / 平均白花）：

| 读取占比 | 取最贵一案（采用） | 取均值 | 不看（只留 0.05 下限） |
|---|---|---|---|
| 66% | 4.95 / 0.0019 | 4.95 / 0.0039 | 4.95 / 0.0039 |
| 52.9% | 4.58 / 0.0126 | 4.60 / 0.0185 | 4.62 / 0.0289 |
| 32.3% | 3.98 / 0.0024 | 4.00 / 0.0044 | 4.00 / 0.0486 |

取最贵一案多放弃约 0.02–0.04 案，白花的钱最少。

**时间**：串行比 4 线程慢得多，所以截止时间按下面的估算重新定过。

- 方法：生产 96 个完整案例的逐步输出 × 1.85，单步耗时用 U22 的 382 步回归（−3.08 秒 + 0.00416 秒 × 输出 tokens，单步最长 108.6 秒），每步再加工具 5 秒（三个生产日反推是 1.8–4.2 秒）。算术见 `/home/lenovo/c3_scratch/u23_time.py`。
- 结果：每案中位 9 分钟，含 17 步。5 案抽 2 万次，中位 45 分钟，90% 48 分钟，99% 51 分钟，最长 55 分钟。第 5 案开始的时间：中位 36 分钟，99% 41 分钟。
- 模拟里（含 F9）判定口径中位 47 分钟，最长 52.1 分钟，40 天没有一天被时间截断。
- **能跑完，但余量不大**：55 分钟放得下 5 案，靠的是步数和延迟都不比估算差。m_o 高 30% 时第 5 案基本开不了。Haiku 在 U22 里第 1 步就并行调全部工具，真实步数可能更少，这一点没有证据。

| 时间 | 动作 |
|---|---|
| 45 分钟 | 不开新案例 |
| 51 分钟 | 案例阶段不再发请求 |
| 53 分钟 | F9 不再发请求 |
| 54 分钟 | 在途请求放弃（读超时取 600 秒和剩余时间的较小值），保证写出 `status.json` |
| 55 分钟 | `timeout` 发 SIGTERM |
| 56 分钟 | SIGKILL |

F9 阶段之前先写一份不用模型的 `f9_research.md`，F9 被杀掉时报告还在。

## 5. 预算

- **桶**：`claude_agent_eval`，账本文件 `prod_research_claude-haiku-5-5.jsonl`，和实验账本在同一目录，同一把锁。不改 `llm_budget.yaml`，不碰 `claude` 桶（全局合计只读）。上限、窗口、账本目录都从 `qmv2-integration/configs/v2/llm_budget.yaml` 读，读不到就拒绝。
- **日上限**：每次发送之前在预算锁里判断 `已结算 + 别的进程没结算的占额 + 本次占额 ≤ 上限`，已结算加本次就超线时停止，之后不再发送。
- **占额**：不用 `claude_worst`。它把字节数当 token 数，请求体过 100 KB 就落到第二档，再取 1 小时写入价，A6 的一步约 150 KB 要占 0.23 美元。日上限的占额是 `(字节数 / 2 × 5 分钟写入价 + max_tokens × 输出价)`，同样的请求约 0.025 美元。桶的硬上限仍然按 `claude_worst`，不变。
- **哪些算当天**：`as_of` 相同或 UTC 日期是今天，两者取并集，所以补跑不会多一份上限。两个 as_of 的运行分在 UTC 午夜两边时，两个 UTC 日各有一份上限，午夜前后最多约 1 美元（Judge 实测 0.495 和 0.211）。
- **F9 的份额**：案例阶段停在 0.485，留 0.015 给 F9 要点，5 案的 F9 按投影约 0.006 美元 [推断]。
- **fail-closed**：账本损坏、预算配置读不到、窗口外、到截止时间，都不发送。崩溃或读超时留下的占额按花掉算，桶里一直占着，核对账单后可以人工追加 release 行。

**字节 / 2 不是上界**（Judge B2）。U22 的 382 次 Haiku 请求里字节 / token 最小 2.31、中位 2.34，只有 A1。A2–A6 没有实测。所以结算时核对：

- `实际提示 tokens > 字节 / 2` 或 `费用 > 占额` 时，这次运行立即停止，写日志，`status.json` 的 `breach` 写明，F9 也不再发。
- 比值记录在账本每行的 `body_bytes`、`prompt_tokens` 和 `status.json` 的 `usage.bytes_per_token`（最小、中位、按角色的最小）。
- **短请求**：工具循环第 1 步几乎全是 system 和工具定义。U22 的 HCL 臂 10 次第 1 步是 7,665 字节、3,138–3,139 tokens，比值 2.44 [实测，只有 A1]。Judge 早先推算的 1.76 是外推，已收回。A2–A6 没有实测。如果某个角色的比值低于 2，这条规则会在第一个这样的请求上停，当天可能 0 案。这是偏安全的，启用后要先看 `breach`。
- **超线上界**：串行时在途只有 1 个请求，所以最多超 1 个请求的 `实际费用 − 占额`。token 数不超过字节数时，请求体 200 KB 以内最多多约 0.18 美元：`(200,000 × 0.625 + 32,000 × 2.5 − 100,000 × 0.125 − 32,000 × 0.5) / 10⁶ ≈ 0.177`。所以单次运行最多约 0.68 美元 [推断]，超线之后同一天不再发送。4 线程时 Judge 观测到 0.81 美元。比值低于 2 时，日上限不再保证累计，这时靠桶的硬上限，那一层按 `claude_worst` 算，不受影响。
- **第二档误停**：请求体超过 200 KB 时，占额按第二档算，约 0.147 美元，可能在余额还够时触发停止。对应 DeepSeek 提示超过约 6.07 万 tokens，生产 1,974 次里有 2 次。这里偏保守，没有放宽。

## 6. 写到哪里

- 研究产物和请求缓存写 `data/line_a_v2_claude/`：`research/daily/<as_of>/`、`research/_llm_cache/`。
- **账本不在这里**：在 `data/line_a_v2/v2/llm_external_agent_eval/ledger/`，这是 `llm_budget.yaml` 登记的桶目录，主控靠它看累计。这个目录也在 `data/line_a_v2/` 下面。
- **PDF 缓存**：A2 读公告全文时写 `data/lake/text/cninfo_pdf`，还会连巨潮，与 DeepSeek 路径相同（`tools_data.py`）。
- `data/line_a_v2/` 其余部分只读：F4、旁路事件、证券名称和纸面持仓（T-057 的账本）。个人持仓库不读。

模型标记：账本文件名和每行、`status.json`、`f6_cases.parquet` 的 `model` 列、`f9_research.md` 开头、角色 JSON 的 `model`。

**不进 10 日沿用**：DeepSeek 的 `history` 只读自己的根，看不到这里。Claude 自己也不沿用：选案之后清掉 `fresh` 和 `last`，每案都是全角色重跑。

**下游核对**：

| 读取方 | 根 | 结论 |
|---|---|---|
| `formal.py:156` 等，`brain.py` | `out_root`，默认 `data/line_a_v2`；`daily_shadow.sh` 不传 `--out-root` | 读不到 |
| `ledger.py` | `OUT` 常量；只读 `runs`、`books`，不读研究 | 读不到 |
| `api_server.py`、`api_analytics.py`、`mcp_server.py` | `OUT` 常量 | 读不到 |
| qmv2 的 `postmarket/review.py:31`、`exits/events.py:25` 和 qmv2 的 `api_server.py` 等 | `OUT` 常量 | 读不到 |
| 前端 | 只经 API；`frontend/src/data/catalog.json` 是 10-25 的静态快照 | 读不到 |
| 通配 | 两个仓库里没有 `line_a_v2*` 这类写法 | 无 |

账本的一处副作用：qmv2 `postmarket/cache.py` 的 `input_stamp` 遍历整个 `data/line_a_v2`，账本写入会改变指纹，运行期间盘后页面的缓存会失效重算。不影响内容 [代码]。

代价：日报和前端看不到 Claude 的研究，要单独看 `f9_research.md`。用户已经知道。

## 7. 失败隔离和隐私

- `research_claude` 是软步骤，排在 ledger 之后，`ALL DONE` 早就写过，所以失败、超时、超预算都不影响 formal、ledger，当天不会记成 FAILED。
- 代价：这一步的时间会推迟 `cron_daily_shadow.sh` 更新 `last_end` 和保留策略，最多 56 分钟（`timeout -k 60 3300`）；开大脑时再加 21 分钟。
- 内存：串行 dry run 峰值 3.08 GB（Judge 的扩展替身，多走了读公告的工具）。`ALL DONE` 晚于约 03:30 的日子，这一步会和 04:30 的 daily_v2 重叠，heavy 锁不覆盖 qm-daily 单元。DeepSeek research 以前也有这个重叠。
- 网络：连接超时 20 秒，读超时 600 秒。
- 请求过 `assert_public`，再对整个请求体过 `assert_public_body`（含工具定义和 system），命中就不发送。这个检查只还原一层转义，字符串里再嵌 JSON 时 `"equity":` 这类标记查不到；真实工具结果是单层的。
- 账户规模、持仓数量、资金不外发。研究名单本身来自纸面持仓，用户已经知道；`f6_research.py` 只把代码和角色传给模型，`category` 不进请求。
- 密钥只在发送那一刻读，只读 Windows 系统环境变量 `CLAUDE_API_KEY`，不读 `ANTHROPIC_API_KEY`。始终校验证书。

## 8. 费用

按 U22 实测的 m_i = 1.427、m_o = 1.850，N = 5。这张表是 5 案全部跑完时的投影，公式同 `scripts/v2/u22_e1.py` 的 `daily_cost`，算术见 `/home/lenovo/c3_scratch/u23_cost.py`。实际完成多少案看第 4 节的模拟。

| 情形 | 美元 / 天 |
|---|---|
| 判定口径（读取占全部输入 66%，模拟值） | 0.411 |
| HCL 实测读取占比 32.3% | 0.505，超上限 |
| 只算运行内部 18.5% | 0.542 |
| 不缓存 | 0.533 |
| 其他角色的 m_o 比 A1 高 30%（读取按模拟值） | 0.500，正好到线 |

- 17 个交易日：0.411 美元 / 天约 7.0 美元，比值 ≥ 2 时最多 8.5 美元，桶里余额 9.383 美元放得下。
- U22 的破发点 33.9% 算的是总费用 ≤ 0.50，不等于能完成 5 案。按模拟，读取占比 66% 时 95% 的日子完成 5 案，52.9% 时 57%，39.6% 时 10%，32.3% 时没有。
- 只有 A1 有 U22 证据。A2–A4、A6、F9 在 Claude 上的质量、步数、费用都是外推。`status.json` 的 `usage` 会记录第一批实测，`read_share` 和 `bytes_per_token.min` 是最要看的两个数。

## 9. 大脑（Haiku，临时）

用户决定 T-057 纸面账户的资金和持仓可以发给 Anthropic（主控 11-07 转达）。个人持仓库和真实账户规模绝不外发。

**开关**：现有标记文件没有 `brain` 字段，大脑不运行，`daily_shadow.sh` 也不起进程。开大脑要在标记文件里加 `"brain": true`。删掉这个字段或写 `false` 就关闭，研究不受影响。

| 项目 | 做法 | 位置 |
|---|---|---|
| 运行 | 软步骤 `brain_claude`，排在 `research_claude` 之后，`timeout -k 60 1200`。研究被 F6 证据陈旧跳过时大脑仍然运行，和 DeepSeek 分支相同 | `daily_shadow.sh` |
| 调用 | `claude_brain.py` 调 `brain.run`，模型和研究相同 | `quantmind/line_a/claude_brain.py` |
| 输入 | 日任务、正式计划读 `data/line_a_v2/`，研究读 Claude 根 | |
| 输出 | Claude 根的 `research/daily/<as_of>/brain_memo.json`、`brain_run.json`、`brain_status.json`，`brain/flags_ledger.jsonl` | |
| 账本 | 和研究同一个文件，每行有 `model`，`meta.role = A0` | |
| 故障判定 | `rel_gate.py` 把 `brain_claude` 算 tail：非 0 退出判 partial，cron.log 写 STALE，不影响 V2 | |

**为什么不在 `formal --with-brain` 里跑**：
- 大脑要读当天研究，而 Claude 研究在 ledger 之后，formal 那时没有研究可读。
- 挂起或被杀不能拖住 formal 和 ledger。formal 的 `report.md` 写在大脑之后，放在一起会被拖累。
- 输出在 Claude 根，日报本来读不到，放进 formal 也不会显示。

**代价**：日报没有大脑一节；研究请求只写进备忘，不进 5 案名单；`last_end` 再晚最多 21 分钟，合计最多 77 分钟。

**预算**：标记开大脑时，研究在日上限里留 0.04 美元（投影 ≤ 0.03，再加最后一步的占额）：案例阶段停在 0.445，F9 停在 0.46，大脑到 0.50。投影是把 6 次 / 天、10.7 万入、0.9 万出乘 U22 在 A1 上的系数 [推断]。

- **份额先维持 0.04**，跑 3 个交易日后看 `brain_status.json` 的 `usage_a0`，按实测再定。
- **准入**：当天剩余不足 `BRAIN_MIN_USD` 就不开跑，0 次发送，退出码 3。`BRAIN_MIN_USD` 就是 `BRAIN_RESERVE_USD`（0.04 美元），不是第二个数。
- **为什么是 0.04**：Judge 按投影的请求形状实测，共 7 步：

| 当天剩余（美元） | 发出的步数 | 花费（美元） | 标记 |
|---|---|---|---|
| 0.0301 | 5 / 7 | 0.0214 | 0 |
| 0.035 | 6 / 7 | 0.0257 | 0 |
| 0.040 | 7 / 7，跑完 | | 有 |

  剩余不足 0.04 的日子，钱花了也跑不完。这是投影的请求形状，不是 Haiku 的实测。
- **途中到线或比值击穿**：写 `state = budget` 的 `brain_status.json`（含 `cap_stop`、`usage_a0`），退出码 3，不写标记，花掉的钱记在账本里。

**这个份额的代价很明显**。开大脑时第 4 节的模拟变成（40 天，不含大脑自己的调用）：

| 读取占比 | 5 案 / 4 案 / 3 案（天） | 平均完成 | 第 5 名额完成率 | 不开大脑时平均完成 |
|---|---|---|---|---|
| 66% | 20 / 20 / 0 | 4.50 | 50% | 4.95 |
| 52.8% | 2 / 38 / 0 | 4.05 | 5% | 4.58 |
| 39.6% | 0 / 37 / 3 | 3.92 | 0% | 4.10 |
| 32.3% | 0 / 32 / 8 | 3.80 | 0% | 3.98 |
| 18.4% | 0 / 11 / 29 | 3.27 | 0% | 3.90 |
| 66%，m_o 再高 30% | 0 / 37 / 3 | 3.92 | 0% | 4.00 |

名额 1–3 仍然全部完成。

**隐私**：
- 只放开纸面账户字段 `PAPER_FIELDS`，只在 `ClaudeLLM.allow_paper = True` 时，只有 `claude_brain.py` 传。研究路径不变。
- 发送前 `assert_paper_formal` 核对资金档和 aum 同时等于代码里写死的 `PAPER_TIERS`（T-057 三档）和 `configs/line_a_v2/formal.yaml`，不同就拒绝。用户同意的是这三档，改 yaml 放不开。
- `formal_plan` 只取白名单字段；`PERSONAL_MARKERS` 和 `PRIVATE_PATTERNS` 在任何路径都拦。
- 大脑代码不读个人持仓库，测试用运行时审计钩子确认。

**T-056**：Haiku 的标记不计入 T-056，单列为 `T-056-H`，只作描述。到 11-30 合起来也到不了 ≥ 40 个交易日。见 qmv2 的 `docs/v2/prereg/T-056_brain_haiku_model_change.md`。

**没有验证**：Haiku 跑大脑的步数、费用、标记质量；0.04 美元的份额够不够。第一天看 `brain_status.json` 的 `usage_a0`。

## 10. 验证

`tests/test_line_a_claude_research.py`、`tests/test_line_a_claude_brain.py`、`tests/test_line_a_daily_shadow_claude.py`；替身 dry run `scripts/line_a/u23_dry_run.py`（真实湖只读，账本和数据根在临时目录，联网 0 次）；模拟 `scripts/line_a/u23_sim.py`。

## 11. 没有验证的内容

- 从未真实调用过，所以请求没有被 Anthropic 接受过。缓存臂的请求体和 U22 的 HCL 结构相同，`_body` 与 qmv2 `ExternalLLM` 逐字节比过，但 HCL 只跑过 A1。
- 校园网能不能连上 `api.anthropic.com`：证书校验失败时停止，不发送。
- A2–A6 的字节 / token 比值、读取占比、步数、延迟。模拟的 m_i、m_o 和延迟都只来自 A1，步数来自 DeepSeek。
- 持仓类、事件类名单上 Haiku 的研究质量。
- dry run 的替身没有调用带 `ann_id`、`query` 必填参数的工具（`read_document`、`locate_section` 等）。
- 55 分钟 `timeout` 的真实时长没有实测，测试里换成了短的。
