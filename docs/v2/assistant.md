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
