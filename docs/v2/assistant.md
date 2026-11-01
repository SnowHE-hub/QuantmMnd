# V2 个人 Agent 助手（S1 后端）：回答里的数字怎么核对

代码：`quantmind/v2/assistant/`（engine.py 一次提问的流程，tools.py 公开数据工具，answer.py 输出结构与 F7 拼装，binding.py 五字段绑定，privacy.py 问题文本隐私检查，local.py 本机持仓段落）。
接口：`POST /api/v2/assistant/ask`、`GET /api/v2/assistant/budget`（quantmind/v2/api/assistant.py）。

## 1. 模型的输出结构（AssistantOutput）

```
{as_of, tickers, answer, abstain, abstain_reason,
 claims: [{local_id, claim_type, text, value, unit, period, metric, formula, inputs, evidence[], confidence,
           subject?, scope?}]}
```

- `claims` 的每一条是 harness 的 ClaimDraft 加两个**可选**字段（U1 新增，`answer.AssistantClaim`）：
  - `subject`：这条声明说的是哪只股票（代码）；
  - `scope`：口径（归母 / 扣非 / 合并 / 累计 / 单季 / 同比 / 环比）。
- 向后兼容：旧输出（例如 S1 冒烟时的缓存）没有这两个字段，照样解析、照样核对；代码**不依赖**模型填这两个字段，
  正文与证据元数据的比对总会做，模型填了就多比一项（填错同样判不通过）。`period`、`metric`、`unit` 沿用 ClaimDraft 原有字段。
- 系统提示要求模型为每条数字声明填 subject、period、unit，口径特殊时填 scope。改提示会让请求哈希变化，旧的 llm_cache 不再命中（预期行为）。

## 2. 核对顺序（answer.compose）

1. **harness F7**（`quantmind/line_a/harness/verifier.py`，不改）：只认本次工具实际返回的证据；reported_fact 的值对记录字段、computed 按公式重算、inference 依据链。
2. **助手层收紧**：reported_fact 至少要有 field / value / quote 之一；声明正文里的数量型数字必须来自这条声明的出处（比较绝对值、按末位半个单位舍入，S1-B3）。
3. **五字段绑定**（U1，binding.py）：对通过 1、2 的 reported_fact 与 computed，逐个数核对正文把它说成了什么：

| 字段 | 证据一侧 | 正文一侧 | 冲突举例 |
|---|---|---|---|
| 主体 | 记录 / 证据编号里的股票代码 | 数字前面最近的公司简称（≥ 3 字，位于句首 / 分句开头或后面紧跟期间 / 科目）或带后缀的代码 | 证据是 600519.SH，正文写"五粮液…营业收入 907.03 亿元" |
| 科目 | 所引字段 → 科目族（revenue、net_profit、cfo…） | 数字前面最近的科目词；"A、B 分别为 x、y"与并列数字按顺序对应；已闭合括号里的解释词不算 | 所引字段 n_income_attr_p，正文写"营业收入 445.17 亿元" |
| 期间 | 记录 end_date 与各日期字段 | 数字前面最近的期间写法（2023年一季度 / 2023Q1 / 2023-03-31 / 3月末 / 上年同期…）；给数字定期间的每个写法都要能在引用的记录里找到 | 证据是 20250630，正文写"2024年半年报" |
| 单位 | 记录 `_units`（流动比率等按已知口径更正为倍） | 数字后面的单位，连同数量级 | 证据 454.03 亿元，正文写"454.03 万元" |
| 口径 | 字段属性：扣非（dt_*）、归母 / 合并含少数、合并报表、年初至今累计 / 时点、同比字段 | 扣非、归母、含少数股东、母公司、单季、同比、环比 | 证据是半年累计数，正文写"第二季度单季" |

   computed：沿 inputs 追到叶子记录，公式语法树里**除号左边绑定分子、右边绑定分母**（公式里直接写出的数，绑定到它等于的那条输入记录）。
   增速要求分子分母是同一科目；比率科目（流动比率 = 流动资产 / 流动负债，资产负债率 = 总负债 / 总资产，净利率、ROE、ROA…）要求分子分母是定义里的那两个；
   "A 为 B 的 x 倍"要求 A 是分子、B 是分母；"同比 / 环比"要求分母是上年同期 / 上一季度；带"较 / 比 / 由 / 低于…"的期间写法可以是分母那一期。
   只在**正文明确写出且与证据冲突**时判不通过（status = `binding_mismatch`，中文"主体 / 科目 / 期间 / 单位 / 口径与证据不符"），原因逐条写在 notes；正文没写某一项不算错。
   保留下来的声明带 `binding`：每个数对应的字段、主体、期间、单位，以及正文里对应的科目词、期间写法（给前端显示核验徽章用）。
4. **answer 正文**：按句拆开，句中的数量型数字必须来自通过声明的出处，找不到的整句删掉。answer 句子**不做**五字段绑定。
5. 没通过的声明和被删的句子都列在 `removed`，不静默保留。

## 3. 评估

预登记 `docs/v2/prereg/U1_binding.md`，结果 `docs/v2/prereg/U1_binding_results.md`：
测试集（T-054 R 臂 holdout6+7 + S1 冒烟）扰动检出 98.67%（888/900），未扰动已核实声明误拒 0.86%（12/1,401）；U1 之前同一批扰动只拒掉 1.78%。
已知局限见结果文件第 5 节（inference 与 answer 句子不绑定、"净利润"不区分归母与合并、方向词不查等）。

离线复现：`PYTHONPATH=. python -m quantmind.v2.assistant.binding_eval --set test --round 1 --out <json>`（只读评估目录与夹具，不调用 API）。

## 4. 出境金丝雀与"过滤条件确实生效"（U5，guards.py）

依据：CrewAI 私有记忆泄漏、LanceDB 静默丢掉 where 条件（查询照样返回、只是没过滤）。

运行时断言（不改数据，只检查；不通过时拒绝继续，不返回可能有错的结果）：

| 位置 | 断言 | 不通过时 |
|---|---|---|
| tools.build_tools：每个公开工具的结果 | 可得时间字段（ann_date、f_ann_date、trade_date、score_date、date、actual_date、available_at、publish_ts_bj、opened_at、updated_at）全部 ≤ as_of；end_date、pre_date 不查（报告期末、预约披露日可以晚于 as_of） | 整份结果换成错误说明（不带任何记录、也不写出那个未来日期），不进证据池 |
| privacy.private_values_of、engine 的 S2 保险 | `guards.all_lots`：每个账户的持仓行 account_id = 该账户；各账户之间持仓记录编号不重叠（条件被丢时每个账户都会拿到全部行）；流水、自选同样逐行查 account_id | engine 返回 500（AskRefusedError），一次模型调用都不发 |
| local.holdings_section | 诊断结果的账户就是所请求的账户；诊断里的每只股票都在这个账户按 account_id 过滤后的持仓里 | 本机段落 status = error，不显示这次诊断 |

回归用例清单（`tests/v2/test_assistant_canary.py`）：

1. `test_canary_markers_never_in_outbound_payloads`：临时目录里的假持仓库（两个账户；账户名、备注、买入逻辑、标签、模拟自选都带 CANARY 标记；股数 / 成本 / 费用 / 本金用少见数值），
   include_holdings=True 走完整流程；`httpx.post` 换成记录器、socket 连接一律报错、密钥用假值——走的是 harness.llm 的真实发送路径。
   断言每个出站请求的 URL、请求头（除密钥）、请求体（含 \uXXXX 转义形式）里 20 个文字标记 + 10 个数值标记出现 0 次；本机段落里标记确实出现；账本、llm_cache、asks.jsonl 里也没有标记。
2. `test_canary_include_holdings_false_sends_identical_bodies`：带不带持仓，发出去的请求体逐字节相同。
3. `test_pit_violations_only_on_availability_fields`、`test_tool_results_with_future_records_are_withheld`（时点条件被丢的 DataTools：未来记录不进模型、不进证据池，引用它的声明判证据缺失）、
   `test_regime_and_pillar_tools_with_future_dates_are_withheld`。
4. `test_real_store_passes_row_level_filter_checks`（真实库：每个账户只拿到自己的行，行数对）、`test_dropped_account_filter_is_detected`、
   `test_engine_fails_closed_when_holdings_filter_not_applied`（0 次外发）、`test_holdings_section_rejects_diagnosis_of_other_accounts`。

变异检查（`c3_scratch/beta_u5_mut.sh`，改完即还原）：去掉工具时点断言、去掉 account_id 行级检查、把本机对账数值拼进发给模型的任务、去掉诊断子集检查、过滤失效时不拒绝——五处改动都被上述测试抓到。

## 5. 证据版本化与证据预算（U2，versions.py）

只读排查（`docs/v2/prereg/U2_versioning.md` 第 0 节）发现：同期财报的多个公告日版本、业绩快报与正式财报、预告与修正预告会同时进上下文；
数据湖把同一公告日下的追溯更正版挂在原 ann_date 下（前视）。处理：

- financials / forecasts 的结果先按 as_of 定"当时的现值"：利润表 / 资产负债表 / 现金流量表用 `data/lake_pit` 的 f_ann_date 版本，
  财务指标用 T-039 规则 v1a 的可用日（`pit_fundamentals.t039().fina_avail`，没有改 pit_fundamentals.py）；as_of 早于更正生效日时显示首发版。
- 取代：同表同期多个公告日 → 最新生效的一版；快报 → 同期正式利润表公告后被取代；预告 → 同期修正预告、快报或正式利润表公告后被取代。
- 被取代的旧值默认不进上下文，只在 `superseded` 里列编号（`id`）、公告日、`superseded_by`、原因（不带数值）；`include_superseded=true` 时才返回旧版。
  摘要的编号放在 `id` 而不是 `evidence_id`：harness 按 evidence_id 先到先得地收集证据池，摘要占住编号会让之后取回的完整旧版进不了证据池。
- 问题里有 预告 / 快报 / 修正 / 更正 / 兑现 / 预期差 时（`versions.wants_superseded`），这次提问的 include_superseded 默认为 true（模型仍可显式传 false）；
  旧版每条带 `_version.superseded_by`。这是 U2 第 2 轮加的行为，预登记 `U2_versioning.md` 第 2 轮 R2.1。
- 每条保留的记录带 `_version`：ann_date、effective_from、source（lake_pit / lake_only / single）、supersedes；前视被纠正时带 `pit_corrected`（不写出未来版本的数或日期）。
  `effective_from` 也受 U5 时点断言检查（有测试）。
- 版本的认定（U2 返工，Judge P6.1-U2 B2 / B3）：lake_pit 同一生效日的多行（Tushare 同日 update_flag 0 / 1 重复，通常只差 free_cashflow 这类派生字段）
  合并成一版，数据湖等于其中任何一行都不算前视、不标 pit_corrected；需要换成当时版本时，**全部字段**换成当时版本的值，当时版本为空的字段置为空，
  不回落到数据湖里的更正 / 重算值；取值比较用绝对容差（金额 0.01 元、% 字段 1e-4 个百分点）。
- 没有一版在 as_of 前生效的记录不给数值，但在结果的 `withheld` 里列出（编号、报告期、公告日、原因"当时的数值不可考"），不静默丢掉。
- 证据预算（assistant.yaml `evidence`）：单次工具结果 ≤ 60,000 字、一次提问全部工具结果 ≤ 200,000 字，超了返回说明、不返回结果。
- 局限：lake_pit 是 2026-10-22 的快照，之后才出现的追溯更正查不到（source = lake_only）；公告的更正只有标题，没有做取代（助手不读公告正文）。
- 测试：`tests/v2/test_assistant_versions.py`；评估：`quantmind/v2/assistant/versions_eval.py`，结果 `docs/v2/prereg/U2_versioning_results.md`。

## U19 加固（细节见 `docs/v2/llm_providers.md` 第 7 节）
- **日预算加锁**：在锁里读当天账本和未释放的占额，检查通过后写占额（本次上限 + 一次最坏调用）。并发提问不会同时通过检查。
  - 占额文件：`ledger/<北京日期>.reserve`；
  - 提问结束（不论成败）写释放；
  - `budget` 里多一个字段 `reserved_rmb`。
- **停止原因**：响应和 asks.jsonl 里都有 `stop_reason`，取值 final / model_abstain / invalid_output / max_steps / wall_clock / context_overflow。
  循环没跑完时（预算、网络、隐私拒绝）为 null，看 `status`。
- **asks.jsonl 新增字段**：`removed_by_status`（按原因的删除分布，例如 `{unsourced_number: 1}`）、`steps`、`effort`、`n_tool_errors`、`tool_contract`。
- **工具契约 v2**：assistant.yaml 里写 `tool_contract: true` 才打开，默认关闭；打开会改变发给模型的工具定义和报错文字。打开后：
  - 参数按 schema 校验；
  - 报错带错误码、参数 schema 和示例调用；
  - 工具调用有超时；
  - 公告工具支持 `offset` 翻页，每页 40 条，结果带 `next_offset`。
