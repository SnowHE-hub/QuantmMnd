# U10：财报版本化下沉到 Line A DataTools（设计、保证、影响面）

- 任务：state/refactor_checkpoint.json 的 U10（来源 Judge `docs/v2/judge/P6.1-U2.md` §4 / §8）；依赖 U2（版本认定用 U2 返工后的 `quantmind.v2.assistant.versions.pit_versions`）。
- 这不是效果评估，没有门槛；下面是设计、它保证什么、怎样测的、以及什么没有做。

## 1. 只读量化（已登记到 T-054）
T-054 全部 19 个完整臂（760 次运行，含 U7 / U8）里引用财报类记录的 reported_fact 声明 6,516 条：
记录级"引用了当时尚未生效的版本"9 条（0.14%）、字段级前视 7 条（0.11%，只来自 688669.SH h7 与 603398.SH h5 两个案例）、引用 withheld 记录 14 条。
写在 `qm-t035/docs/work/tasks/T-054.md`"已知偏差"一节（qm-t035 提交 6a85dd1，只 add 了这一个文件）；脚本 `c3_scratch/beta2_20261101_1430_t054q.py`。

## 2. 设计
`DataTools(lake, as_of, …, pit_versions=False, lake_pit=None)`：
- **默认关闭**。关闭时 `financial_snapshot` 的代码路径与改动前完全相同（新代码只在 `if self.pit_versions:` 里），T-054 / Line A 的已有运行重跑时证据逐字节不变。
- 打开时，每条利润表 / 资产负债表 / 现金流量表 / 财务指标记录按 lake_pit（财务指标：T-039 可用日）定版本，版本认定与助手同一套（同日 update_flag 重复合并、绝对容差、空字段也是取值）：
  - lake_pit 里**没有 as_of 之后才生效的版本** → 原样不动（包括"数据湖比 lake_pit 新"的行：它比快照新，但不是前视）；
  - 有更晚的版本、且数据湖这一行等于当时生效版本的某一行 → 原样不动；
  - 有更晚的版本、且数据湖这一行不是当时的版本 → 全部工具字段换成当时版本的值（为空的置空），加 `_version = {effective_from, pit_corrected: true}`，不写出未来的数或日期；`_display` 按换过的值生成；
  - 全部版本都在 as_of 之后才生效 → 不给这条记录，在结果的 `withheld` 里列出（`id`、报告期、公告日、原因；不用 `evidence_id` 键，免得无数值的摘要进证据池）。
- 和助手层的区别：助手（`versions.as_of_view`）在数据湖与当时版本不同时**总是**换成 lake_pit 的值；DataTools 只在存在更晚版本时才换。
  原因是生产必须逐字节不变：生产 as_of = 当日，晚于 lake_pit 的全部生效日，按这条规则一定不改动；而"总是换"会在生产上改动"数据湖比 lake_pit 新"的行（变异测试证实：去掉这个条件，4 只股票的生产输出变了）。

## 3. 测试（`tests/v2/test_datatools_versions.py`，19 条）
- 默认关闭与改动前代码（`git show ab81865:quantmind/line_a/harness/tools_data.py`）逐字节相同：7 只股票 × 4 个 as_of（含历史）× 带不带 `_display`；
- 生产逐字节不变：同 7 只股票，as_of = 20261030 与当日，打开 / 关闭 pit_versions 的输出逐字节相同；
- 历史 as_of 时点注入（合成 lake / lake_pit）：000928.SZ 形态（更正前给首发版、不出现未来的数与生效日；更正后打开 / 关闭逐字节相同）、首发版空字段置空、同日重复不算更正、只有更晚版本的记录 withheld 且过 U5 时点断言、`_display` 跟随；
- 真实数据：000928.SZ as_of 2026-05-06 → 199,100,742.14；000637.SZ as_of 2025-08-30 → free_cashflow 为空（关闭时有值）。
- 变异（副本，`c3_scratch/beta2_20261101_1550_mut10.py`）：去掉"有更晚版本才改"→ 生产测试失败；不置空 → 2 条失败；不 withheld → 2 条失败；默认打开 → 7 条失败；对照（不改）19 条全过。

## 4. 没有做的、需要所有者决定的（按任务说明停在这里汇报）
- **没有把默认值改成打开。** 默认打开会改变已判定 T-054 臂重跑时的证据：760 次运行里 21 次的证据包至少有一条财报记录会变（T-054.md 表格最后一列），
  也会改变 A1 提示的字节（缓存键），这些案例重跑会得到不同的模型输入。是否打开、从哪一轮打开，要由 T-054 / Line A 所有者在新一轮预登记里决定。
- 没有改调用方：Line A 每日运行（as_of = 当日）打开与否输出都一样，所以不需要改；助手继续用自己的版本化（Sources 构造的 DataTools 是默认关闭的）。
- lake_pit 是 2026-10-22 的快照，之后的更正查不到；需要例行刷新 lake_pit（Judge §3.4），否则历史 as_of 的版本化随时间退化。
- `pit_fundamentals.py` 没有改（四维不受影响）。

## 5. 验收后的跟进（Judge `docs/v2/judge/P6.1-U10.md` §4，11-01）
- **分层**：`Versions`、`pit_versions`、`tol_of`、`_same`、`version_tag`、`WITHHELD_REASON` 挪到中立模块 `quantmind/v2/pit_versions.py`；
  `tools_data._pit_view` 改为从那里 import，不再 import `quantmind.v2.assistant`。`assistant/versions.py` 从同一模块 re-export，助手层用的是同一份实现，
  快报 / 预告取代与 superseded 摘要仍留在助手模块。代码是原样搬移，没有改逻辑。
  测试 `test_line_a_does_not_import_the_assistant_module` 检查 tools_data 的源码里没有 `quantmind.v2.assistant`，并检查助手层的 `Versions` / `pit_versions` 与中立模块是同一个对象。
- **`_version` 形状统一**：打开开关后被换版的记录，`_version` 与助手层相同：ann_date、effective_from、source = lake_pit、supersedes（同一记录更早生效的版本，"编号@生效日"）、pit_corrected。
  没被改动的记录仍然不加 `_version`，这样生产输出才能逐字节不变。withheld 的说明与助手层用同一段文字。
  测试 `test_version_shape_matches_the_assistant_layer` 用一个三版本的例子，比对两层的 `_version` 与数值逐键相同。
- 回归：默认关闭仍与 ab81865 的代码逐字节相同，生产打开仍逐字节相同，这两组测试照常通过；
  `tests/v2/test_assistant*.py`、`test_datatools_versions.py`、`tests/test_line_a_*.py` 等 407 条全过。
