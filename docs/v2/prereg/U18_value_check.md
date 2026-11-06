# U18 预登记：harness 层声明 value 核对（只报告阶段）

- 执行者 Sub2，分支 v2/delta，基于 integration be65c0b。本文件在写 U18 代码之前单独提交（提交号见 git log）。事后改动只追加在文末“事后改动”一节，不改本节以上内容。
- 依据：`docs/v2/judge/P6.1-U17.md`（下称 U17 报告）第三、五、六节。
- **本轮只做“只报告”。** 核对结果不改变任何声明的状态、任何评分、`score_a1`、请求字节、缓存键和账本。第 8 节的强制门槛只写下来，本轮不执行。

## 1. 知情范围
- 这不是不知情的实验。设计前已看过 U17 报告：评估集 12,117 条带 value 的 reported_fact、92% 走逐条 value、`value_problem` 在 42 条通过声明上触发（约 38 真错）、R 臂 0/2,007、research 46 条及其写法约定、可能误拒约 4 条的分类、召回上界。
- 写本文件之前对评估集只做过一次字符串面调查（`c3_scratch/u18_survey.py`）：文件形状和声明 / 证据 / 记录的单位写法计数。没有运行任何核对规则，没有算触发数。调查结果：记录 `_units` 只有 元、%、万元、股、笔；声明单位另有 比例 / 比率 / 小数 / 比值 及其变体、亿元、元/股、家、次、条、份，以及少量占位写法。
- 所以本轮的离线数字是**样本内描述**，不能当作规则泛化能力的估计。第 8 节要求强制门槛在本轮没用过的新样本上成立。

## 2. 核对规则（规则版本 `u18-v1`）
新模块 `quantmind/line_a/harness/value_report.py`，纯函数，语义来自 U17 的 `answer.value_problem`，加上 U17 报告第五节 a、b 和 N2。不从 `quantmind.v2.assistant` 导入。

### 2.1 适用范围
| 声明 | 处理 |
|---|---|
| reported_fact，value 是有限数值 | 适用 |
| computed / inference / counter_evidence | `not_applicable`（`not_reported_fact`） |
| value 为 null | `not_applicable`（`value_null`） |
| value 不能转成数，或是布尔值 | `not_applicable`（`value_not_numeric`） |
| value 是 NaN / 无穷 | `not_applicable`（`value_not_finite`） |

### 2.2 哪些证据写法提供可比的数
| 证据行 | 可比的数 | 说明 |
|---|---|---|
| `field` 指向记录里的数值字段 | 记录值，种类 `field` | 主路径。整数和浮点都算，布尔不算 |
| `field` 指向短文字字段（审计意见、预告类型，`_is_text_value`） | 无 | value 常是占位，不查。记 `has_text_field` |
| 有 `quote` | 引文里的数，种类 `quote` | 比较用 `_value_in_quote`，不另改 |
| `field` 不在记录里（字段名是模型起的），记录有文字 | 记录全部文字里的数，种类 `body` | 同上 |
| 没有 field、没有 quote，只有逐条 value | 种类 `own_only`，两步核对（2.5） | U17 N1 |
| evidence_id 不在证据里，或记录不是 dict | 无 | harness 已判 missing_evidence |

所有比较都是“至少与一处一致”。U17 N3（value 等于另一条所引字段）不在本轮范围，只把命中的字段写进输出。

### 2.3 单位换算
- 换算系数 = 声明单位系数 / 记录单位系数。系数表：元 1、千元 1e3、万元 1e4、百万元 1e6、亿元 1e8、万亿元 1e12、亿 1e8、万 1e4、股 1、万股 1e4、亿股 1e8、% 与全角 ％ 1。先做 NFKC 并去掉空白。
- 记录单位取 `rec._units[field]`；没有时，声明单位是金额就按元，否则按声明单位（与 harness 单值路径相同）。
- **比例族**：单位串含 小数 / 比例 / 比率 / 比值 / 无量纲 / `1=100%`。只有下面两种情形允许 ×100 换算，两种情形都同时保留 ×1：
  - 声明是比例族，记录单位是 %：声明 × 100 = 记录，或声明 = 记录；
  - 声明是 %，记录没有 `_units`，且这条证据的逐条 unit 是比例族：声明 × 0.01 = 记录，或声明 = 记录。
- 不在上述情形但 ×100 或 ×0.01 能对上时不放过，记标记 `percent_vs_decimal`。
- **占位单位**（空、None、无、无单位、-、N/A、0）：没有声明单位，无从判单位错，试 ×1、×1e4、×1e8，记标记 `unit_empty`。
- **没见过的单位**（元/股、家、次、万欧元等）：按 ×1 比较；记录单位在系数表里而声明单位不在时记标记 `unit_unparsed`。

### 2.4 容差分层（宽判据的定义）
下表由严到宽。`stated` 是声明 value，`a = stated × 换算系数`，`truth` 是记录值。

| 层 | 条件 | 结果 |
|---|---|---|
| `exact` | harness 的 `_matches`（末位半个单位或相对 1e-6），另加 `1e-12 × max(|a|, |truth|)` 的浮点余量 | 一致 |
| `rounded` | `stated` 是整数且末尾有 k ≥ 1 个 0：`|a − truth| ≤ min(0.5 × 10^k × 系数, 0.5% × |truth|)` | 一致（U17 N2） |
| `near` | 不满足上面两层，但与最近的可比数相对误差 ≤ 0.5% | **不一致**，严重度低 |
| `off` | 其他 | 不一致 |

- **宽判据只有 `rounded` 这一层放行**，上限 0.5%，防止“1000000000 对 1.4e9”这种只有一位有效数字的写法蒙混。
- `near` 不放行，只分层：U17 要求 ±0.5% 也拦下，所以它算触发，但单独列出，供第 8 节决定强制时是否豁免。
- 0.5% 这个数与 Judge 宽判据相同，是有意沿用，但两边代码互不引用。`rounded` 用到这个数，所以 `rounded` 层放行的声明在第 5 节单独计数。

### 2.5 own_only 两步核对（U17 第五节 b 的第一种处理）
逐条 value 记为 own：
1. 声明 value 按单位换算后是否等于 own；不等 → 不一致，原因 `own_only_claim_ne_own`。
2. own 是否等于记录里某个数值字段，或记录文字里的数；不等 → 不一致，原因 `own_only_not_in_record`。
3. 声明等于 own，但记录里既没有数值字段也没有文字 → `no_comparable`（`own_only_no_record_number`）。

### 2.6 判定和写法标记
- `verdict`：`consistent` / `inconsistent` / `no_comparable` / `not_applicable`。
- 只对 `inconsistent` 打写法标记，标记不改变判定：
  - `sum_of_cited`：value 等于所引数合计（用 `exact` 或 `rounded`）；
  - `midpoint_of_cited`：value 等于两处所引数的中值；
  - `placeholder_suspect`：引用里有文字字段，且 value 是 0 或 1；
  - `percent_vs_decimal`、`unit_empty`、`unit_unparsed`、`own_only`。
- 前三个加 `percent_vs_decimal` 合称**写法约定类**。

## 3. 只报告阶段的输出字段
`check_claim(c, evidence)` 每条返回：

| 字段 | 含义 |
|---|---|
| `rule_version` | `u18-v1` |
| `local_id` | 声明编号 |
| `verdict`、`reason` | 2.6；`reason` 是固定的代码串 |
| `tier` | `exact` / `rounded` / `near` / `off` / null |
| `matched` | 命中的 `{kind, field, evidence_id, scale}`，没有命中时 null |
| `nearest_rel_err` | 与最近可比数的相对误差，没有时 null |
| `n_candidates` | 可比的数的个数 |
| `candidates` | 最多 5 个候选的简述 |
| `tags` | 2.6 的写法标记 |

`report(output, evidence, checks=None)` 返回 `{rule_version, claims, summary}`；给了 `checks` 时每行加 `harness_status`、`harness_pass`，只读 `checks`，不改。

## 4. 落点与默认行为
- **默认关闭。** 选关闭、不选“默认写附加字段”：任何运行路径都不导入新模块。写附加字段要改 `slices.py` 或运行产物，U16 批跑的 run 文件就会变。
- 不改 `verifier.py`、`slices.py`、`evalset.py`、`llm.py`、`t054_ext.py`。
- 唯一入口是 `scripts/v2/u18_value_check.py`：读已有产物，写旁路文件（sidecar），不写回任何输入。将来要算 U16 次要指标，可以在批跑结束后对 run 文件离线跑这个脚本（需另行预登记追加，本轮不做）。

## 5. 离线评估
- **输入**：`/home/lenovo/projects/quantmind/data/line_a_v2/eval/**/runs/**.json` 和 `research/**.json`，要求有 `output.claims` 和 `evidence`。不看 `_llm_cache`，不读 30MB 以上的文件（与 Judge 扫描相同）。
- **排除**：路径任何一段是或含 `u16_t054`、`holdout8`、`personal`、`llm_external`、`assistant`、`_llm_cache` 的一律不打开。脚本断言，测试覆盖。`formal/`、`runs/` 不在范围内（U17 报告：formal 没有 LLM 声明）。
- **分组**：R = `t054_R_holdout4..7`；D2R = `t054_D2R_holdout5`、`t054_D2R2_holdout7`；aborted = 目录名含 `aborted`；eval_other = 其余 eval；research = research 下全部。
- **零调用**：脚本不构造任何 LLM 客户端，不读密钥，不联网，在网络闸门下运行。
- **输出**：`/home/lenovo/projects/quantmind/data/line_a_v2/v2/u18_value_check/run_<提交号>/`（`claims.jsonl`、`triggers.jsonl`、`by_arm.json`、`manifest.json`），目录已存在就拒绝运行。

### 5.1 基线核对
脚本同时跑 U17 的 `value_problem`（只在评估脚本里导入）和 Judge 的 `loose_ok`。如果 eval 上数不到 12,117 / 11,807 / 42，先停下查原因。

### 5.2 指标
记 T = verdict 为 inconsistent 且 harness 判通过的声明。

| 指标 | 定义 |
|---|---|
| 触发率 | T / 适用且 harness 通过的声明，按臂、按组，另列 `off`、`near` |
| 真错比例 | T 中标签为 OFF 的比例（Wilson 95%），全部 T 和“去掉写法约定类”各算一次 |
| 对通过声明的影响 | 若强制会翻转的通过声明数；沿 inputs 传递的依赖声明数；A1 召回下降上界 |
| 漏报面 | 标签 OFF、harness 通过、规则未触发的条数和分类 |
| 与 U17 对照 | 同时触发 / 只有 U17 / 只有 U18 的条数 |
| 宽判据放行 | `rounded` 层放行的条数 |
| 注入检出率 | 见 5.4 |

召回上界沿用 `judge_u17_recall.py` 的算法：被触发声明引用的 (evidence_id, field) 若不再被同案其他通过声明覆盖就算可能丢失，分母是 `results.jsonl` 的 n_gold 之和。这是上界，不重新计分，不改任何结果文件。

### 5.3 标签来源（独立于本规则）
标签 = Judge U17 扫描 `/home/lenovo/c3_scratch/judge_u17_scan.py` 的 `loose_ok`。复用条件：
1. 文件 sha256 必须是 `f2efef24323c8864ced747d716e498323ffa0918fc5bf17e6e2d83354d559485`，否则脚本拒绝运行。
2. 只用 AST 取出 `U`、`NUM`、`dec`、`close`、`loose_ok` 五个定义，原样执行，不改一个字符，不复制进仓库。不 import 这个文件（它在模块层就开始扫描）。
3. `loose_ok` 返回 `(ok, 候选数)`：候选数 > 0 且 ok 为假 = 标签 OFF（真错）；ok 为真 = 标签 OK；候选数 = 0 = 无标签，不进分母，单独计数。
4. 规则代码不引用标签代码，标签只用于事后计数，不用于选规则参数。

已知局限，结果里要分层报告，不做修正：
- 把逐条 value 也算候选，所以 own_only 写法里声明等于 own 就算 OK，这一类的真错比例偏低；
- 不懂比例换算：合法的 % 对小数会被标 OFF；
- 字段不在记录里时拿整条记录的 JSON 找数，偏宽；
- 容差 0.5%，所以 `near` 层几乎都会被标 OK；
- 标签同样看所引证据，不是人工真值。它只能回答“是否与所引证据差得明显”，回答不了“引用本身是否选对”。

### 5.4 注入检出（漏报的合成测量）
- 集合：R 组中 harness 通过、verdict 为 consistent、命中种类是 `field` 的声明。
- 种子 **20261118**。每条随机取一个偏差 δ ∈ {+10%, −10%, +1%, −1%, +0.5%, −0.5%}，新 value 按原 value 的小数位舍入。舍入后不变的跳过，单独计数。
- 只改声明 value，重跑 `check_claim`，按 δ 报告检出率。这只测规则，不代表真实错误的分布。

## 6. U16 零影响的证明
旧树 = `git archive be65c0b`，新树 = `git archive <代码提交>`，都放在 scratch 副本里运行，不动 worktree。全程假密钥、网络闸门、0 次真实调用。
1. **文件面**：`git diff --stat be65c0b..<代码提交>` 只有新增文件；`import t054_ext` 后的全部 quantmind 模块文件，两树 sha256 相同；`sys.modules` 里没有新模块。
2. **Judge U19 金标准**：`judge_u19r2/tools/golden_test.py` 原样放进两棵树的副本运行，逐字节比较 RC / RG / RGX 请求体、缓存文件、账本（去掉时间类字段）及其他用例。
3. **真实路径回放**：走 `t054_ext.real_parts` + `Runner.step`（真实 slices、证据、ProviderBudget、ExternalLLM），只把 `httpx.post` 换成替身，回复用 `eval/t054_R_holdout7` 里同一案例的已存 A1 输出，这样 `score_a1` 的结果不是平凡的。案例表用 holdout7 的，不用 holdout8。逐案比较：请求字节 sha256、缓存文件名（即缓存键）和内容、`results.jsonl`（含评分）、runs 文件、账本。
4. 不打开 U16 目录的任何文件。

## 7. 测试
- 单元测试：`tests/v2/test_u18_value_report.py`，覆盖 2.1–2.6、输入不被修改、排除路径、标签 sha256 校验、拒绝覆盖输出、U16 路径不导入新模块。
- 变异检查：另开副本，至少覆盖规则失效、容差放宽、去掉 own_only、去掉比例换算条件、`rounded` 不设上限、排除名单失效、sha256 校验失效，每个变异都要有测试失败。
- 全量 `tests/v2`。

## 8. 进入“强制”阶段的门槛（本轮不执行）
全部满足才能开强制的预登记。E1–E4 必须在**本轮没用过的新样本**上成立：本文件提交之后产生的 A1 / research 输出，样本中 harness 通过的声明不少于 2,000 条。

| # | 门槛 |
|---|---|
| E1 | 去掉写法约定类之后，T 的真错比例 ≥ 90%，Wilson 95% 下界 ≥ 75%，T ≥ 30 条；新样本不足 30 条时可并入本轮，但新样本里标签 OK 的触发必须为 0 |
| E2 | 标签 OK 的触发 / harness 通过的声明 ≤ 0.1%，eval 类和 research 类分别成立 |
| E3 | 生产配置（R 臂同口径）标签 OK 的触发为 0，A1 召回下降上界 ≤ 0.5pp |
| E4 | 注入检出率：|δ| ≥ 1% 时 ≥ 95%，|δ| = 0.5% 时 ≥ 90% |
| E5 | 写法约定类已处理：合计数和中值改写成 computed（U17 第五节 c，提示词和规则同时改），比例写法或进单位表，或由新预登记写明豁免；`near` 层是否豁免也在那份预登记里定 |
| E6 | U16：`RC / RG` 的主指标与 R7 同口径不变；若 harness 强制，要说明 RC / RG 是在强制之前跑的，次要指标走预登记追加 |
| E7 | 独立 Judge 验收通过；强制只对新运行生效，历史结论不改，只加脚注 |

任何一条不满足就留在只报告阶段。

## 9. 不做的事
- 不改提示词，不改 N3，不改助手层 `value_problem`。
- 不重算或改写任何历史结论。
- 不读 U16 的 `results*`、`summary.json`、日志，不读 holdout8 结果，不读 `llm_external/ledger/`，不读个人持仓。

## 事后改动
（本节以上内容提交后不再修改；若有改动追加在此，写明时间、原因和是否看过结果。）
