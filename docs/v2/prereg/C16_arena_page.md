# C16 预登记：擂台页（裁判标签，`judge/arena.json`）

- 日期：2026-12-14。分支 `v2/c16`，接在 `v2/c15` 的末端 `df46c110` 后面。**本文件在写任何 C16 代码之前单独提交**，之后只在文末追加，不改前文。
- 依据：《QuantMind 手机 App C13–C17 开发规格与主控裁定 20261212》的“总原则”“C16”两节和文末“主控裁定”；主控 12-14 的补充指示（结论原文带资金档标签时的处理，见第 2 节）。
- 合同和包边界白名单这一侧另在 `D1_decision_ledger.md` 写“事后改动 33”（同一个提交，只增不改）。账本的 schema 不改：C16 不往账本写任何事件。
- 范围：只做规格写明的最小版本：结论、试验次数、固定说明、曲线、数据截止日。**不做排行榜，不导出近 20 日排名**。规格里没有写的，列在第 8 节“后续项”。
- 写本文件之前看过的：`quantmind/v2/arena/{store,report,matrix}.py` 的写出格式、`kblock.py` 的 `analyze` 和 `decide`（结论文字的拼法）；
  `mobile_export/{build,sources,core}.py` 的结构；`test_mobile_export.py` 的 28.10–28.16 白名单表；`C15_experiments_page.md` 的章节结构。
  **没有打开任何真实的 arena 产物**（`data/line_a_v2/v2/arena/` 下的任何文件都没读），格式全部来自源码。

## 0. arena 产物的实际位置和格式（从源码读出，只读）

- 根目录：`arena.store.OUT = <仓库>/data/line_a_v2/v2/arena`，与导出的 `Paths.data_root`（缺省 `/home/lenovo/projects/quantmind/data/line_a_v2`）下的 `v2/arena` 是同一处。导出只读 `<data_root>/v2/arena/matrix/`。
- 矩阵批次：`matrix/<批次>/`，批次号形如 `20261020T093000`（`store.BATCH_RE`）。每次运行一个子目录 `<key>/`，里面有 `summary.json`（`config`、`window`、`metrics`、`checks` 等）和 `nav.parquet`（日期索引，列 `equity` 是账户权益，**是金额**，还有 `drawdown`）。
- 报告：`report.build_report` 写在 `matrix/<批次>/report_<时间>[-j]/`，里面有 `confirmatory.json`、`leaderboard.json`、`report_meta.json`、`report.md` 和若干 parquet。
  - `confirmatory.json`：`kblock.analyze` 的输出。`tiers` 是 C1–C4 四项确认性检验，每项有 `id`、`tier`（资金档标签，**是金额**）、`aum`（**是金额**）、`status`（四种固定写法之一）、`conclusion`（结论原文，**以“（<资金档标签>）”的形式嵌着资金档**）、`holm` 等。
  - `report_meta.json`：`n_runs`（实际运行数）、`n_registered`（登记的组合数）等。
  - `leaderboard.json`：近 20 日排行榜。**导出不打开这个文件。**
- 运行 key 的拼法（`matrix.ArenaConfig.key`）：`<窗口>_<风格>_<退出>_n<N>_s<调仓步数>_p<相位>_<资金档>_<板块>`。

## 1. 导出的 `judge/arena.json`（格式 `ar-1`）

- 取哪一份：`matrix/` 下名字合 `^[0-9]{8}T[0-9]{6}$` 的批次，从新到旧找第一个**有报告**的批次（报告目录名合 `^report_[0-9]{8}T[0-9]{6}(-[0-9]{1,3})?$`，且 `confirmatory.json` 和 `report_meta.json` 都在），取这个批次里名字排最后的报告。不拿更旧批次的报告顶替较新批次里读坏的报告：最新的有报告批次读坏了就整份 `failed`。
- `data` 的字段：
  - `format`：`"ar-1"`。
  - `conclusions`：C1–C4 按编号排。每条 `{id, tier, status, text, text_note}`：
    - `tier`：中性写法 `档位 A`…`档位 D`（C1→A，C2→B，C3→C，C4→D）。**资金档标签和 `aum` 都不导出。**
    - `status`：原文里的结论词，只认四种固定写法（“检测到正向差异”“未检测到正向差异”“无法进行可靠确认性推断”“检测到正向差异（执行稳健性未完成）”）；别的写法一律写“状态未解析”。
    - `text`：结论原文，把其中资金档标签（该项的 `tier` 字段原样）换成中性写法；换完以后如果还有金额样式（`万`、`亿`、`元`、货币符号、四位以上连续数字），或 `privacy.find_violation` 不为空，`text` 置 `null`，`text_note` 写“结论原文里有资金档或金额写法，这一版只给结论词”。最长 200 字。
  - `trials`：`{registered, runs, confirmatory}`，分别是 `report_meta.json` 的 `n_registered`、`n_runs`（不是非负整数时为 `null`）和确认性检验的项数（`conclusions` 的条数）。
  - `correction_note`：固定文字：确认性检验只有 C1–C4 四项（ENS + X1 对 ENS + X0），单侧检验，四档 Holm step-down 控制族错误率不超过 5%；其余组合是描述性结果，未校正多重比较，不作结论。
  - `fixed_note`：固定文字“曲线最高的那条不代表更好，见结论”。
  - `curves`：五种风格按固定顺序 `ENS, DEF, BAL, AGG, CON`（照抄 `matrix.MATRIX_STYLES`，不导入），**不按收益排**，没有名次字段。每条 `{style, points, note}`：
    - 取法（固定）：A 块、窗口 L、退出 X0、每 4 周调仓、相位 0、第一档资金的主 N（即 key `L_<风格>_X0_n<主 N>_s4_p0_<第一档>_<板块>`，具体值照抄 `matrix.TIERS` 的第一档）。五种风格用同一档，彼此可比；资金档本身不导出。
    - `points`：`[[日期, 数值], …]`。数值 = 当日 `equity` ÷ 首日 `equity`，保留 4 位小数，首点是首日、数值 1。之后每个 ISO 周取最后一个交易日（`%G-%V` 分组）；首日所在周的最后一天也取（与首日同一天时不重复）。最多 600 点，超出从前面截掉（保留首点）。
    - 读不到这一次运行、`summary.json` 的 `checks.passed` 不是 `true`、首日净值不是正的有限数、或任一点不是有限数：`points` 为 `null`，`note` 写原因（“这一批没有这一次运行”“会计核对不通过，不画”“净值读不出，不画”）。
  - `curve_note`：固定文字，写上面的取法（不含资金档数额）。
  - `order_note`：固定文字“风格按固定顺序排，不按收益排；没有名次”。
  - `data_through`：所有画出来的曲线里最后一个日期的最大值；一条都画不出来时用批次号的日期。
- 信封：`as_of` = `data_through`。导出的现有规矩（`with_staleness`）在 `as_of` 早于应到日时把状态标成 `stale` 并加标签“陈旧（截至 …）”——这就是手机上琥珀色日期的来源，手机不自己推断。
- 没有 `matrix/` 目录或没有带报告的批次：`missing`，原因“没有赛马矩阵的报告”。读的过程中出任何异常：`failed`，异常类型名只进导出日志。
- 不导出：排行榜、近 20 日排名、`aum`、资金档标签、`equity` 原值、`drawdown`、指标表、批次号原文、key、`report.md`。

## 2. 资金档标签（主控 12-14 补充指示）

结论原文是 `kblock.decide` 拼的，形如“未检测到正向差异（<资金档>）：…”，资金档就是金额。处理：只导出把资金档换成“档位 A–D”以后的文字；换完仍有金额样式的，只给结论词（第 1 节）。整份文件写出前照旧过 `gate`（`find_violation`）。
测试里造的合成结论原文要带资金档标签，断言导出文件里没有任何金额或资金档写法，并且整份通过 `find_violation`。

## 3. 只读，不改冻结文件

- 导出包不导入 `quantmind.v2.arena` 的任何模块（避免把回测引擎、pandas 之外的依赖带进导出包），格式和常数照抄进 `build.py` 并在注释里写来历。
- 不改 `quantmind/v2/arena/`，不改 T-030 builders、nav_engine、wf_costs、sim_account。
- 读 parquet 只用 `pd.read_parquet(..., columns=["equity"])` 和 `pd.to_datetime`，都在现有表里。

## 4. 手机

- 裁判标签新增“擂台”子页，入口与 C15 的实验页并列。首屏顺序固定：结论（C1–C4 的档位、结论词、原文）→ 试验次数和校正说明 → 固定说明“曲线最高的那条不代表更好，见结论” → 曲线。
- 曲线：一张 SVG，全部同一种中性色（灰），同样粗细，不按收益排序，不标第一名，不在线尾标数值；图例按固定顺序列风格代码。
- 数据截止日：状态是 `stale` 时日期用琥珀色并写“陈旧”。
- `ar-1` 严格解析：字段不对就整份当读不出，不画半截。
- 只做示例模式（合成数据，标“示例”）。`judge/` 树随快照来，`session.ts`、`recorder`、`src/net/`、sensitive 那一行都不改；需要联网的部分列进 C18。

## 5. 包边界白名单

预计不新增任何表项：用到的导入（`find_violation` 的 from 导入已在表里）、内置名、属性名都在现有表里。写代码时如确需新增，先在本文件末尾追加事后改动并单独提交，逐项写来历，再改表。

## 6. 既有测试

导出的既有测试的合成世界里没有 arena 目录，所以 `judge/arena.json` 是 `missing`：文件个数类断言加一，状态计数里 `missing` 加一，`not_ok` 清单多一条 `judge/arena.json:missing`。只改这些数字和清单。

## 7. 测试计划（全部是临时目录里造的合成 arena 产物）

`tests/v2/test_c16_arena.py`：
1. 正常：两个批次（旧的有报告、新的有报告），取新的；结论四条按编号、档位 A–D、结论词、原文已换掉资金档；试验次数；固定说明；五条曲线按固定顺序。
2. 曲线：首点为 1、按周取样（同周只留最后一天）、数值是比值不是原值、没有名次字段。
3. 新批次没有报告时取更早的有报告批次；新批次报告读坏时整份 `failed`，不拿旧的顶替。
4. 结论原文换掉资金档后仍有金额样式 → `text` 为 `null` 加说明；未知结论词 → “状态未解析”。
5. 某风格缺运行、会计核对不通过、净值非正 → 该条 `points` 为 `null` 加原因，其余照画。
6. 隐私：合成产物里放金丝雀（资金档标签、`aum`、`equity` 原值、排行榜文件里的独特字样），整份导出文件里一个都不出现，`find_violation` 为 `None`。
7. 不打开 `leaderboard.json`、`report.md`（审计钩子记 open）。
8. 端到端：合成世界里放一份 arena 产物，导出后 `judge/arena.json` 状态为 `stale`（截止日早于应到日），标签带“陈旧”。
9. 没有 `matrix/` 目录 → `missing`。

### 变异清单（至少 5 个，逐个改坏、确认有测试失败、再恢复）

- M1：不替换资金档标签（原文照出）。
- M2：批次从旧到新找（取到旧批次）。
- M3：曲线不除以首日（导出原值）。
- M4：同周取第一天而不是最后一天。
- M5：未知结论词照原文导出。
- M6：新批次报告读坏时退回更旧的批次。

## 8. 后续项（这次不做）

- 交互筛选（规格后续项）、横屏、点曲线看单条。
- 其他退出规则、其他资金档、各相位的曲线。
- 联网模式（C18）。

## 9. 需要主控裁定的

- 曲线固定取第一档资金的主 N（第 1 节）。如果要换成别的档或几个相位的平均，另立后续项。

## 事后改动
