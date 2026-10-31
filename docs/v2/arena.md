# 赛马竞技场（Gamma）· 引擎说明

- 代码：`quantmind/v2/arena/`；接口：`quantmind/v2/api/arena.py`；入口：`scripts/v2/run_arena.py`；测试：`tests/v2/test_arena_*.py`。
- 研究方案（矩阵、窗口、指标、确认性比较）：**预登记卡 `docs/work/tasks/V2-G2.md`**，本文只讲引擎怎么工作。
- 性质：历史回放的研究工具，不形成交易指令，不改正式日报的规则。结果只写 `data/line_a_v2/v2/arena/`。
- G3 结果（批次 `20261025T222720`）：卡尾"结果"一节，报告目录 `matrix/20261025T222720/report_20261026T074629/`。
  - K 块确认性检验按登记后改动 5（单侧 + Holm）：`kblock.py` / `inference.py`；执行稳健性另跑在 `robust/20261025T222720/`（`run_arena.py --robust`，`ArenaSimulator(exec_opts=…)` 的钩子，缺省关闭）。

## 1. 一句话
风格选股 × 退出规则 × 资金档 × 持股数，全部跑在 T-052 / 账本用的同一个按股数记账的模拟器上：
- `ArenaSimulator` 是 `LedgerSimulator` 的子类，`LedgerSimulator` = `AccountSimulator` + 记录钩子；
- **不改 `sim_account.py` 的交易逻辑**，只挂钩子。
- 不加退出、风格 = ENS 时，与 T-052 主配置逐日一致：W6 / W3 × 10 万 / 100 万 / 1000 万，总资产、现金最大差 0.000000 元，成交逐笔一致。

## 2. 模块
| 文件 | 内容 |
|---|---|
| `data.py` | `ArenaData`：一次加载、所有模拟共用。包括 `Market`（宽表行情，只建一次）、打分源、滑点分位、分红、ST 区间、指数，以及按时点的风格特征：vol60、beta120、mom60、ATR、20 日换手、时点版财报（`pit_fundamentals`，T-039 PIT 规则 v1a）、按成分区间的申万行业。`load()` 复用 T-052 的取数；`ens_scores` 与 T-052 的 `sim_data.ens_scores` 逐行相同，全历史上快得多。原因有两个：先收窄到决策网格日（原做法对 1,131 个交易日做排名平均，全历史约 10 分钟）；记录信息的集合只建一次（原做法在循环里每个网格日重建一个 110 万元素的集合）。`info["load_secs"]` 记每一步的耗时和内存峰值。 |
| `styles.py` | `StyleSpec`：决策日的打分变换。内置 ENS / DEF 稳健 / BAL 均衡 / AGG 激进 / CON 共识；`blend_style()` 用来接新的打分源。 |
| `exits.py` | 退出规则（`AtrTrail`、`HardStop`、`Giveback`、`TakeProfit`、`TimeStop`、`SignalDecay`）与 `ExitPolicy`（规则组合 + 冷却 + 空位处理）。登记的 X0–X7。 |
| `engine.py` | `ArenaSimulator`；`window_start` / `resolve_window`（长窗口起点由数据决定）；`run_config`（一次运行 + `ledger.assemble` 会计核对）。 |
| `matrix.py` | 登记的矩阵（A / B / C / K 四块，1,272 次）、`ArenaConfig` 与 key 的解析、4 个确认性比较。 |
| `metrics.py` | 指标、市场阶段分段、确认性比较的配对相位差 + 移动块自助、近 20 日排行榜（描述性）。 |
| `phases.py` | 市场阶段划分：中证 1000 趋势 / 回撤、沪深 300 趋势，规则固定、按时点。 |
| `store.py` | 结果读写：`<set>/<批次>/<key>/`，同一批次里已有的 key 不覆盖。 |

## 3. 每个交易日的顺序
沿用 `AccountSimulator.run` 的顺序，竞技场的钩子用【】标出：
1. 除权除息（现金红利入账、送转加股数）；
2. 成交昨天收盘时挂的委托：先卖后买；T+1、涨跌停、停牌、参与率、整数手、最低佣金、印花税、过户费、滑点、红利税都照常。
   【成交钩子：维护复权成本与高点；给每笔成交打标签：调仓 / `exit:<规则>` / 补位 / 清算；退出卖完后释放空位】
   【止盈单：开盘前把"剩余目标股数 × 当天成交价"填成委托金额，父类算出的股数就是剩余目标股数】
   【止盈单核对：卖完 → filled；不足一手被终止 → dropped_below_one_lot】
3. 长期无行情的按末价清算；
4. 调仓日：【先把基础打分换成风格打分，再去掉冷却中和正在退出的股票】，然后交给原有的 `_decide`：池子、2N 缓冲、等权、委托生成都不变。
   - 风格当天缺输入 → 不调仓，记进 `skipped`；持仓不动，上一期没成交的买单照常到期作废；
   - 【父类决定之前，先撤掉还没卖完的止盈单 → cancelled_by_rebalance / partial_then_rebalanced】。原因：父类对已有同向卖单的股票不再下单，不撤的话，跌出目标的持仓只卖掉止盈单剩下的部分，其余要拿到下一次调仓（Judge P3.1 阻塞 1）。撤掉之后，还在目标里的回到等权，不在的清仓。
5. 收盘后记总资产。
   【退出钩子：逐只持仓按复权收盘判断退出规则，触发就撤掉这只股票的其他委托、挂卖单，次日开盘起走第 2 步】
   - 已经挂着清仓卖单的持仓不判断（调仓跌出目标、或之前没卖掉）；停牌当天不判断；
   - 信号衰减只在两次调仓之间的决策网格日判断。
   【补位钩子（只有补位策略）：按最近一个决策日的风格排名下补位买单，到下一调仓日失效】
- 为什么 X0 + ENS 与 T-052 完全一致：
  - 没有退出规则时，退出钩子不做任何事；
  - ENS 风格原样返回基础打分（连顺序都不动）；
  - 冷却和退出名单都是空的，补位不触发；
  - 其余全是父类原有的代码路径。

## 4. 风格（`StyleSpec`）
- `transform(ctx) → pd.Series | None`。`ctx` 里有：
  - 决策日 `d`、`ArenaData`；
  - 基础打分；
  - 与 `_decide` 同样过滤后的候选（近 10 日有成交、账户开通的板块、PIT adv20 前 `universe_size`）。
- 返回 {股票: 分数}，越大越靠前；返回 None 表示缺输入，当天不调仓。
- 只能用 d 收盘时已知的数据：
  - 打分源按 as_of = d；
  - 行情到 d；
  - 财报按**可用日** < d（当天晚上发的不算）。可用日不是 ann_date，见下面"财报的时点"；
  - 行业按 d 的成分区间。
- **财报的时点**（2026-10-25 查清，V2-G2 登记后改动 1）：
  - lake 的 `fina_indicator_full` 不能直接按 ann_date 用。T-039 查明，Tushare 把同一报告期的原始、更正、追溯调整版都挂在原始 ann_date 下，只用 f_ann_date 区分；lake 拉取时没要 f_ann_date，按 (ts_code, end_date, ann_date) 去重，多版本的期里常留下后来的版本。所以按 ann_date 过滤，会提前用上更正后的数。
  - 这里用 `data/lake_pit/` 的带版本表和 T-039 PIT 规则 v1a（`data.pit_fundamentals`，复用 `build_fnd_pit.content_key` / `fina_avail`）：
    - fina 每行的可用日 = 与同期利润表、资产负债表对账对上的报表行里最早的 f_ann_date（不早于本行 ann_date）；对不上的用 ann_date；
    - 同一期按 (ann_date, 整行内容) 取第一行；再取最新一期。
  - 在 228 个决策日上与 lake 比：年化 ROE 不同的占 2.68%；稳健风格用到的"ROE > 0"判断不同的占 0.098%。
    - 这 2.68% 不全是重述。lake 冻结之后没再更新，2026 年 10 月有些最新一期 lake 里根本没有（例如 600798.SH、000616.SZ），也算进了差异。
  - 例子：002657.SZ 2025 年三季报 2026-04-29 被追溯调整，lake 在 2025-12-01 就有调整后的值；时点版在 04-29 之前回退到 2025 年中报。
  - **整期回退**：原始版已被 Tushare 删掉、只剩重述版的报告期，在重述日之前整期不可用，回退到更早一期。
    - 例子：002657.SZ 的 2024 年报在 2025-04-23 ~ 2026-04-28 之间不可用，回退到 2024 三季报；002368.SZ 有三期在 2026-04-30 同时被重述，当天回退到 2025 一季报。
    - 方向是保守的（宁可旧、不前视），代价是稳健风格用到的"最新一期"有时会旧一年。
- 测试：改动 d 之后的数据，特征不变（`test_arena_styles.py`）。
- `universe_size` 可以覆盖选股池大小（激进风格是 3000）。
- **接 Alpha 的四维评分**：`data.add_scores("PILLAR_X", df)`（列 as_of、ticker、score），再 `register_style(blend_style("P1", "四维 + ENS", {"PILLAR_X": 1, "ENS20": 1}))`。不改引擎。
  - 新风格**不会**自动进入已登记的矩阵，要另写预登记。

## 5. 退出规则（`ExitPolicy`）
- 判断全部用复权价（除权缺口不会误触发）：
  - 成本 = 复权平均买入价，不含费用；
  - 高点 = 买入以来复权收盘最高，含买入价；
  - 持有天数从第一次买入算起。
- 规则按顺序判断，第一个"全部卖出"的算原因；止盈阶梯（部分卖出）只在没有全部退出时才看。
- **止盈阶梯按股数**（与登记卡 §3.2"卖当前股数的 1/3"一致，Judge P3.1 阻塞 2 之后）：
  - 卖出股数 = 信号日收盘时的股数 × 比例，向下取整到该板块的卖出申报单位（主板 / 创业板 100 股，科创板 / 北交所 1 股）；记在退出记录的 `target_shares`；
  - 次日开盘跳空不改变股数（以前按信号日市值换算，跳空时会偏离 1/3：3100 股对 3300 股）；
  - 被参与率拦下的部分第二天接着卖，合计仍是目标股数；
  - 目标不足一个申报单位 → 0 股，父类按"不足一手"终止这张单。
  - 到下一次调仓还没卖完 → 调仓前撤掉，按目标重新决定（见第 3 节第 4 步）。
- `cooldown_td`：信号日起若干个交易日内，调仓和补位都不买回。
- `refill`：卖完后空位从风格排名里补（排除持仓、冷却中、没开权限的板块），否则留现金到下一调仓日。
- 退出记录（`exits.parquet`）每行一个信号，字段：
  - 规则、触发时的数值（止损价、ATR、浮盈……）；
  - 首末成交日、卖出股数与金额；
  - 被拦的次数与原因（跌停、停牌、T+1、参与率）；
  - 状态：filled / partial / superseded / partial_then_superseded / cancelled_by_rebalance / partial_then_rebalanced / dropped_below_one_lot / writeoff。

## 6. 资金档、窗口、输出
- 资金档、持股数、板块权限、矩阵块、确认性比较：见 `matrix.py` 与 V2-G2 第 3、5 节。
  - 10 万 / 50 万只开主板 + 创业板，100 万 / 1000 万全部板块。
- 窗口：
  - L = 5 种风格的打分源都有分数的第一个决策日 → 行情最后一天（现在是 2022-08-09 ~ 2026-10-23）；
  - LE = ENS20 的第一个决策日 → 最后一天（2022-02-14 ~ 2026-10-23）；
  - W6 / W3 = T-052 的窗口，只用于等价性检验和冒烟。
- 每次运行的输出目录 `data/line_a_v2/v2/arena/<matrix|smoke>/<批次>/<key>/`：

  | 文件 | 内容 |
  |---|---|
  | `summary.json` | 配置、风格与退出参数、模拟器参数、窗口、全部指标、会计核对、数据来源信息、代码提交号 |
  | `nav.parquet` | 逐日总资产、现金、持仓数、前 1500 等权基准、回撤 |
  | `trades.parquet` | 逐笔成交：佣金、过户费、印花税、滑点、红利税、成交后现金、标签与中文原因、成本与已实现盈亏 |
  | `daily.parquet` | 账本的逐日盈亏结构 |
  | `exits.parquet` | 退出记录 |
  | `rejects.parquet` | 没成交的委托及原因 |
  | `skipped.parquet` | 跳过的决策日 |
  | `refills.parquet` | 补位记录 |

## 7. 接口（只读，挂在 `api_server` 上）
- `GET /api/v2/arena/configs?style=&exit=&aum=&block=&window=`：登记的矩阵、风格与退出参数、确认性比较、市场阶段规则。
- `GET /api/v2/arena/runs?set=matrix|smoke&batch=latest|<批次>&style=&exit=&aum=&n=`：运行列表与指标。全矩阵（G3）跑之前 matrix 是空的，返回 `empty_reason`。
- `GET /api/v2/arena/run/{key}?set=&batch=&trades=false&trades_limit=2000`：单次运行的摘要、净值、退出、跳过的决策日、未成交统计；`trades=true` 时附逐笔成交。
- `GET /api/v2/arena/confirmatory?batch=latest`：矩阵批次最新一份报告里的 C1–C4（结论、θ、95% / 98.75% 区间、各相位数字、失效核对）。
- `GET /api/v2/arena/leaderboard?batch=latest&aum=`：近 20 日排行榜（每档主 N、A 块 40 个组合，4 个相位平均；只作展示，不自动切换任何规则）。
- `GET /api/v2/arena/report?batch=latest&table=agg|style_effect|exit_effect|n_effect|step_effect|segments&aum=&style=&exit=`：描述性报告的表，带多重比较提醒和标注。
  - 报告由 `run_arena.py --analyze <批次>` 生成（`quantmind/v2/arena/report.py`），写 `matrix/<批次>/report_<时间>/`，每次新目录；接口只读最新一份。没有批次或报告时返回空和 `empty_reason`。
- 参数都校验：key 必须能解析成登记格式，不能含 `.` 和 `/`；批次号格式固定；结果集只有 matrix / smoke。

### 7.1 前端需要的字段清单（F3 赛马实验室；字段名以真实返回为准，2026-10-26 从真实批次核对）
**通用约定**（所有接口都适用）：
- 收益、回撤、成本占比、现金比例都是**小数**（0.05 = 5%），页面自己乘 100。
- 日期是 `YYYY-MM-DD` 字符串；时间戳（`built`）是 `YYYY-MM-DDTHH:MM:SS`；金额单位是元。
- `batch` 是 `YYYYMMDDTHHMMSS`；`report` 是报告目录名 `report_<时间>`。
- 没有数据时返回 200 加空列表 / `null`，并给 `empty_reason`（中文原因），页面照原因显示；批次号写错是 404，参数格式错是 422。
- `note` / `warning` 是必须照原文展示的说明（研究性质、描述性、多重比较提醒），不要省略。
- 页面上任何数字都从这些字段取，不写死：资金档名称用 `tier` / `label`，规则用 `rules` / `success`，阈值用 `holm.threshold`。

**`GET /api/v2/arena/runs?set=&batch=&style=&exit=&aum=&n=`**
| 字段 | 含义 | 可能为空 |
|---|---|---|
| `set` / `batch` / `batches` | 结果集（matrix / smoke）、用的批次、所有批次 | 没有批次时 `batch = null`、`batches = []` |
| `n` / `runs[]` | 运行个数与列表 | 可能为 0 |
| `runs[].key` / `config` | 组合 key 与配置：`window`、`style`、`exit`、`aum`（元）、`n`（持股数）、`step`（几个周度决策日调一次仓）、`phase`、`boards` | 否 |
| `runs[].metrics.total_return` / `ann_return` | 区间收益 / 年化收益（小数） | 否 |
| `metrics.max_drawdown` | 最大回撤（负数） | 否 |
| `metrics.vol_ann` / `sharpe` / `calmar` | 年化波动；夏普（无风险利率 0）；卡玛 | `sharpe` 在波动为 0、`calmar` 在没有回撤时为 `null` |
| `metrics.monthly_win_rate` / `monthly_beat_pool_rate` / `n_months` | 月胜率；跑赢池子等权的月份占比；月数 | 否 |
| `metrics.turnover_ann` | 年化换手（倍） | 平均总资产为 0 时 `null` |
| `metrics.costs.{commission, transfer, stamp, slippage, dividend_tax}` / `cost_total` | 各项费用（元，滑点是模拟冲击成本） | 否 |
| `metrics.cost_share_of_aum` / `cost_ann_share_of_equity` | 费用占本金；年化占平均总资产 | 否 |
| `metrics.avg_cash_share` | 日均现金 / 总资产 | 否 |
| `metrics.n_trades` / `trades_by_tag` | 成交笔数；按标签（`rebalance`、`exit:<规则>`、`refill`、`writeoff`）计数 | `trades_by_tag` 可能为 `{}` |
| `metrics.unfillable_by_reason` / `n_unfillable` / `n_cannot_afford_one_lot` | 没成交的委托按原因计数（原因码的中文见 `ledger.REJECT_CN`） | `{}` |
| `metrics.max_participation` | 最大单日参与率（成交股数 / 当日成交量） | 没有成交时 `null` |
| `metrics.bench.{pool_ew, 沪深300, 中证500, 中证1000, 中证2000}.{total_return, ann_return}` | 基准（池子等权；指数不含成本） | 某个指数缺数据时这个键不存在 |
| `metrics.excess_ann_vs_pool` | 年化超额（对池子等权） | 否 |
| `metrics.exits.{n_signals, by_rule, by_status, n_blocked_attempts}` | 退出信号数、按规则 / 状态计数、退出卖单被拦次数 | X0 时为 0 / `{}` |
| `metrics.n_decisions` / `n_skipped_decisions` / `skipped_by_reason` | 实际调仓次数、跳过的决策日（风格缺输入） | `{}` |
| `metrics.segments.<划分>.<阶段>` | 市场阶段分段：`days`、`cum_return`、`ann_return`、`bench_pool_cum`、`mean_daily_excess_ann`；另有 `未标注` 只有 `days` | 阶段天数为 0 时该阶段不出现 |
| `runs[].checks_passed` | 会计核对是否通过 | 否；`false` 的要单独标出 |
| `empty_reason` | 空列表的原因 | 有数据时 `null` |

**`GET /api/v2/arena/run/{key}?set=&batch=&trades=&trades_limit=`**
| 字段 | 含义 | 可能为空 |
|---|---|---|
| `summary.config` / `style` / `exit_policy` / `sim_config` | 配置、风格与退出参数（含中文 `label` / `description`）、模拟器参数 | `style.universe_size` 不覆盖时为 `null`；`sim_config.quota_ext` 为 `null` |
| `summary.window.{start, end, first_decision, n_decisions, n_skipped_decisions}` | 窗口 | 否 |
| `summary.metrics` | 同上面 `/runs` 的 `metrics` | 同上 |
| `summary.checks.{equity_eq_cash_plus_mv_max_abs, pnl_decomposition_max_abs, cash_flow_identity_abs, passed}` | 三项会计恒等式的最大误差（元）与是否通过 | 否 |
| `summary.data_info` / `code_commit` | 数据来源（各打分源起止、缺的日期、加载耗时）与代码提交号 | 冒烟批次也有 |
| `nav[]` | 逐日：`date`、`equity`（总资产，元）、`cash`、`invested`、`n_pos`、`bench_pool_ew`（池子等权净值，从 1 起）、`max_weight`、`drawdown` | 否（真实批次核对过没有空值） |
| `exits[]` | 退出记录：`signal_date`、`ticker`、`board`、`rule`、`full`、`fraction`、`target_shares`（止盈股数）、`detail`（JSON 字符串：止损价 / ATR / 浮盈等）、`shares_at_signal`、`close_at_signal`、`first_fill`、`last_fill`、`shares_sold`、`gross`、`status`、`n_blocked`、`blocked_reasons`（JSON 字符串） | X0 为 `[]`；`first_fill` / `last_fill` 没卖出时 `null`；`target_shares` 全部退出时 `null` |
| `skipped_decisions[]` | 跳过的决策日：`date`、`style`、`reason` | 多数为 `[]` |
| `rejects_by_reason` | 没成交的委托按原因计数 | `{}` |
| `trades[]` / `n_trades_total`（`trades=true` 时） | 逐笔：`date`、`ticker`、`side`、`shares`、`price`、`gross`、五项费用、`fee_total`、`net_cash`、`cash_after`、`tag`、中文 `reason`、`realized_pnl`、`avg_cost`、`name`、`board` | 买入的 `realized_pnl` / `avg_cost` 为 `null` |

**`GET /api/v2/arena/confirmatory?batch=`**（唯一下结论的部分，按登记后改动 5）
| 字段 | 含义 | 可能为空 |
|---|---|---|
| `results[]` | 每档一条：`id`（C1–C4）、`tier`（中文资金档）、`aum`、`keys`（两臂各 4 个相位的组合 key） | 没有报告时 `[]` |
| `results[].status` / `conclusion` | 结论类别（检测到正向差异 / 未检测到正向差异 / 无法进行可靠确认性推断 / 检测到正向差异（执行稳健性未完成））与完整中文结论 | 否。**照原文显示，不要自己改写** |
| `results[].valid` / `invalid_reason` | 是否可以检验；失效原因 | `valid = true` 时没有 `invalid_reason`；`false` 时没有 `main` 以下各项 |
| `results[].main.{theta, p_one_sided, p_mc_se, se_boot, ci95, ci98.75, n_days, block, n_boot, seed}` | θ（年化简单日收益差，小数）、单侧 p 及其 Monte Carlo 误差、自助标准差、双侧区间（**只作展示**）、共同日数、自助设定 | 失效时整项不存在 |
| `results[].holm.{p, rank, threshold, reject}` | Holm 排名、阈值、是否拒绝 H0 | 否 |
| `results[].estimands.{cagr_diff, terminal_wealth_diff, max_drawdown_diff, avg_cash_diff, avg_stock_position_diff, *_by_phase}` | 年化复利差、终值差（每 1 元）、最大回撤差、现金 / 仓位差；`*_by_phase` 为 4 个相位各自的值 | 失效时不存在 |
| `results[].block_sensitivity.{10, 40, 60, politis_white}` | 与 `main` 同结构；`politis_white` 另有 `pw_block_raw` | 失效时不存在 |
| `results[].diagnostics` | `common_start` / `common_end` / `n_days` / `excluded_initial_days`、`autocorr`（滞后 1–5）、`cross_phase_corr`、`by_year`、`halves`、`score_source_switch`、`d_on_csi1000`（`slope`、`intercept_ann`、`r2`）、`beta_csi1000` | `score_source_switch.theta_after` 在切换后没有交易日时为 `null`；`d_on_csi1000.r2` 可能为 `null` |
| `results[].mde` / `power.rejection_rate` | 最小可检测效应（年化，小数）；模拟功效（键是年化效应 `0.00` / `0.01` / `0.02`，内层键是 α） | 失效时不存在 |
| `results[].arms.{X1, X0}.{exit_signals_by_phase, exit_blocked_by_phase}` | 每个相位的退出信号数与被拦次数 | 否 |
| `results[].spec` | 登记的比较设定。**其中 `interval` / `success` 在 G3 存档报告里是旧文字，以 `rules` 为准** | 否 |
| `joint.holm` / `holm_by_block` / `romano_wolf` / `robustness` | 4 档 Holm；各块长下的 Holm；Romano–Wolf（`t`、`rejected`、`steps`）；执行稳健性（每档 5 种情形：`label`、`status`、`test`、`estimands`） | 稳健性没跑时 `status = "未运行"`、没有 `test`；`romano_wolf` 少于 2 档有效时为 `null` |
| `rules` / `positioning` / `note` | 判定规则原文、证据定位（"历史增量检验"）、说明 | 没有报告时不存在 |
| `meta` | 报告元数据：`n_runs`、`prereg_commit`、`code_commits`、`flags`（`accounting_failed`、`skipped_over_10pct`）、`warning` | 没有报告时不存在 |

**`GET /api/v2/arena/leaderboard?batch=&aum=&source=auto|report|daily`**（只作展示）
| 字段 | 含义 | 可能为空 |
|---|---|---|
| `source` / `as_of` | 这份排行榜来自每日增量（`daily`，`as_of` = D）还是 G3 报告（`report`，`as_of = null`、`batch` / `report` 有值） | `source=daily` 但还没有成功的日增量时 `tiers = {}` 加 `empty_reason` |
| `note` / `days` | 必须显示的说明（描述性、只有 20 个交易日、不自动切换规则）；窗口长度（交易日） | 否 |
| `tiers.<aum>.{label, n, n_expected}` | 资金档名称、主 N、应有的组合数（40） | 否 |
| `tiers.<aum>.rows[]` | `rank`、`style`、`exit`、`ret_mean`（4 个相位近 20 日净收益的平均，小数）、`ret_by_phase`、`n_phases`、`from`、`to` | `rows` 可能少于 `n_expected`（会计核对不通过的不进）；并列按风格、退出的字典序 |

**`GET /api/v2/arena/report?batch=&table=&aum=&style=&exit=&limit=`**（描述性，未校正多重比较）
| 表 | 一行是什么 | 主要字段 |
|---|---|---|
| `agg` | 一个组合（不含相位） | 每个指标的 `_median` / `_min` / `_max`、`n_phases`、`max_skipped_share` |
| `style_effect` | A 块、X0 / X1 的一个组合 | 同 `agg` |
| `exit_effect` | 一档 × 一种风格 × 一种退出规则对 X0 | `d_<指标>_median` / `_min` / `_max`（同相位配对差）、`n_phases` |
| `n_effect` | A / B 块、X0 / X1、各 N | 同 `agg` |
| `step_effect` | 一档 × 风格 × 退出 | `step4_*` / `step2_*` / `d_*`（每 2 期减每 4 期） |
| `segments` | 组合 × 划分 × 阶段 | `days_median`、`ann_return_median`、`mean_daily_excess_ann_median`、`n_phases` |
| `segment_conditions` | 同上 | `ann_return`、`avg_cash`、`avg_stock_position`、`beta_csi1000`、`exit_signals`、`cost_share_of_avg_equity`（跨相位中位数） |
| `k_segments` | K 块一档 × 划分 × 阶段 | `d_*`（X1 − X0，4 个相位平均），`id`、`aum` |
- 公共字段：`n`（筛选后的行数）、`rows`、`warning`（多重比较提醒，必须显示）、`flags`。
- 表里的 NaN 在 JSON 里是 `null`。例如阶段太短时 `beta_csi1000` 为 `null`，显示"—"。

## 8. 命令
```
PYTHONPATH=. python scripts/v2/run_arena.py --list      # 矩阵规模与确认性比较
PYTHONPATH=. python scripts/v2/run_arena.py --smoke     # W3 窗口 15 次 + 3 档与 T-052 逐日核对（可复现）
PYTHONPATH=. python scripts/v2/run_arena.py --timing    # L / LE 窗口 3 个组合计时，不算指标、不存
PYTHONPATH=. python scripts/v2/run_arena.py --matrix --shard 1/2 --resume <批次>    # G3；预登记没提交就拒绝
PYTHONPATH=. python scripts/v2/run_arena.py --matrix --shard 2/2 --resume <批次>    # 另一个单元，同一个批次号
PYTHONPATH=. python scripts/v2/run_arena.py --analyze <批次>    # 确认性比较 + 描述性报告 + 近 20 日排行榜
python -m pytest -q -p no:cacheprovider --no-cov tests/v2/test_arena_*.py           # 等价性检验约 2 分钟（数据不在就跳过）
```
- 重任务用 `bash /home/lenovo/c3_scratch/capped.sh <名字> 4G <命令>` 起，只用 CPU。
- 资源（2026-10-25 实测）：
  - 全历史加载的每一步耗时与内存峰值记在 `info["load_secs"]`；
  - 单进程内存峰值约 3.7 GB，出现在建长窗口的 Market（宽表行情）时，离单元 4 GB 上限很近；
  - 所以 G3 不在一个单元里 fork 多个进程，而是两个单元各跑一个分片，每个 1 个进程；
  - 每次运行（模拟 + 会计核对）约 5–13 秒，全矩阵约 3 个 CPU 小时，两个单元约 1.5 小时。

## 8.1 每日增量（软步骤）：近 20 日排行榜每天更新
- 代码：`quantmind/v2/arena/daily.py`；入口 `scripts/v2/arena_daily.sh`（套 `capped.sh` 4G，CPU，单元名带时间戳）；测试 `tests/v2/test_arena_daily.py`（离线、临时目录）。
- **前置**：V2 每日增量 `scripts/v2/daily_v2.sh`（Alpha，见 `docs/v2/daily_v2.md`）在 D 成功，即 `data/line_a_v2/v2/daily/<D>/` 下最新一份 `manifest_*.json` 的 `rc = 0`。
  - 没有或不为 0：退出码 3，什么也不写。
- **输入**（缺任何一项，load 这一步失败并记进清单）：
  - 当天的价格面板 `data/raw/alpha_prices_panel_v6_<D>.parquet`；
  - 前瞻根目录 `~/qm_fwd_root/<D>/main` 的 Amihud 月度面板（只读，与 G3 用的同一来源）；
  - `lake/trade_cal_sse` 必须覆盖 D（决策网格按冻结的 v6_1 周频网格、同一相位延伸到 D）；
  - 每日 F3 打分（`data/line_a_v2/runs/<决策日>/f3_*`）。
  - 其余同 G3：分红、ST 区间、指数、daily_basic、lake_pit、行业快照。
- **做法**：引擎不支持从上一日状态续跑，所以把排行榜涉及的组合从窗口 L 的起点重跑到 D：A 块 4 档 × 40 个"风格 × 退出" × 4 个相位 = 640 次。然后与已有区间逐日比对：
  - 参照 = 最近一个更早、清单 rc = 0 的日增量输出；第一次（没有更早输出）用 G3 矩阵批次 `20261025T222720` 的 nav；
  - 参照的日期必须是新序列的前缀，总资产逐日最大差 < 0.01 元；
  - 不一致：报错（rc 1），新结果只存成 `navs.conflict-<时间>.parquet` / `leaderboard.conflict-<时间>.json`，参照不动，两份都留给人看。
- **输出**（只追加，不覆盖 G3 存档）：`data/line_a_v2/v2/arena/daily/<D>/`
  - `navs.parquet`（640 次运行的逐日总资产 / 现金）、`leaderboard.json`（口径同 G3：每档主 N、A 块 40 个组合、4 相位近 20 日平均）；
  - `manifest_<时间>.json`：前置、输入的 sha256 / 大小 / 修改时间、打分源信息、代码提交、每步 rc 与耗时、比对结果；
  - 同一个 D 再跑：重新计算后逐位比较，相同记 `identical` 跳过；不同另存 `.conflict-<时间>`、该步失败。
- **不做的事**：不重算、不改 K 块的确认性结论；不读写生产目录（`qm-t035`）；不改正式规则。排行榜只作展示。
- **接口**：`/api/v2/arena/leaderboard?source=auto|report|daily`。缺省 `auto` = 最新一天成功的日增量，没有就用 G3 报告；返回 `source` 与 `as_of`。
- **建议的运行时机**（**没有安装**定时任务；crontab / systemd timer 是持久配置，由主控去问用户）：接在 `daily_v2.sh` 之后，例如同一条 cron 行里串起来：
  `bash .../scripts/v2/daily_v2.sh --wait-minutes 240 && bash .../scripts/v2/arena_daily.sh`。
  - `daily_v2.sh` 不成功时 `&&` 不往下走；就算单独调用，本步骤也会因为前置不满足而 rc 3 退出。
  - 两个单元都是 capped，同一时间只跑一个。本步骤约 1–1.5 小时：640 次运行，每次 5–9 秒，加载约 1–2 分钟；内存峰值约 3.7 GB（4G 单元）。
- **已知限制**：
  - 每天从头重跑，耗时随窗口变长缓慢增加；
  - lake_pit 是 10-22 的一次性拉取，之后新发的财报不在里面，稳健风格的财报会越来越旧（与 G3 同口径，没有每日更新）；
  - 依赖生产每天写出当天的价格面板和前瞻根目录；哪天没写，就是 load 失败、只记录。
- **实跑核对（D = 2026-10-23，2026-10-26，代码 `daf1624`）**：
  - 单元 `qm-gamma-arena-daily-20261026T124728` rc 0；加载 60 秒，640 次运行 3,631 秒，内存峰值约 3.7 GB；
  - 与 G3 矩阵批次逐日比对：640 个组合全部一致，最大差 0.0；
  - 生成的排行榜与 G3 报告的排行榜（4 档 × 40 行）完全相同。
  - 当时 10-26 的生产日运行还没完成，没有实跑 10-26。
  - 2026-10-31 起 WSL 只有约 5 GB 内存，本步骤要 4G 单元，只能在内存空闲时跑。

## 8.2 U3 稳健性与描述性附录（2026-10-31；依据 Cross-Bond，arXiv 2610.33453）
- **定位**：只作稳健性与描述，不属于 V2-G2 预登记，**不改写 G3 已揭盲的确认性结论**（C1–C4 仍以 `confirmatory.json` 为准）。G3 的预登记卡与结果文件都不动；附录是新目录 `matrix/<批次>/appendix_u3_<时间>/{appendix.json, appendix.md}`，基线另跑写在 `baseline/<批次>/`。附录里的 p 值都不做多重比较判定。
- 代码：`quantmind/v2/arena/appendix.py`；`inference.hac_se / driscoll_kraay / hac_test / nw_lag`；`styles.REV5`、`ArenaData.reversal`；`data.fwd_root_covering`。测试 `tests/v2/test_arena_appendix.py`（离线、临时目录）。
- **1. 朴素基线 REV5**（A 股 5 日短期反转）：分数 = −(复权收盘 d / 5 个交易日前 − 1)，只用 d 收盘时已知的价格。
  - 与 K 块同一设定另跑 32 次：窗口 LE、各档主 N、每 4 期调仓、4 个相位、X0 / X1；池子、2N 缓冲、执行、费用都一样，只换排序。不进矩阵。
  - 每档报告：ENS − REV5（同退出、同相位配对，d_t 构造与 K 块相同）；REV5 上的同一检验（X1 − X0）；差中差 =（ENS 的 X1 − X0）−（REV5 的 X1 − X0）；各臂的年化水平。检验沿用块自助（块长 20、B = 50,000、种子 0）。
- **2. 目标日聚类的 HAC 标准误**：K 块 4 相位 × 共同日面板上的 Driscoll–Kraay（同一目标日的 4 个相位为一个聚类，日间 Bartlett 核）。
  - 滞后 0（只按日聚类）、Newey–West 自动滞后 ⌊4 (n / 100)^(2/9)⌋、20（与主块长相同）；正态近似单侧 p。
  - 平衡面板下等于对 d_t 做 Newey–West。与确认性的块自助并列，按同样的 Holm 看拒绝 / 不拒绝是否一致（只作对照）。
- **3. 增益集中度**：K 块 ENS 的 32 次重跑（逐日净值必须与矩阵一致，否则不跑基线）与 REV5 的 32 次取完整账本。
  - 每只股票的总盈亏 = Σ 成交净现金（含费用）+ 现金分红 + 期末市值；各股相加 = 期末权益 − 初始资金，每次运行都核对。
  - 每天的盈亏 = 账本的日盈亏。报告前 5 只股票、前 5 个交易日占总增益的比例（总增益 ≤ 0 时不定义），以及占正增益之和的比例。
  - X1 相对 X0 的增量：逐股（4 个相位相加，每 1 元初始资金）与逐日（d_t）同样统计；增量为负时改报前 5 个最大亏损占总亏损的比例。
- **命令**（≥ 2 GB 的任务一律经 `heavy_run.sh`，全局串行）：
  `bash /home/lenovo/c3_scratch/heavy_run.sh <名字> 4G "cd <工作区> && PYTHONPATH=. python -m quantmind.v2.arena.appendix 20261025T222720 --run --build"`
  - `--run` 要全量数据（只加载 ENS20、不加载风格特征）；已有摘要的组合跳过，可以断点续跑。`--build` 只读已存结果。
- **前瞻根目录轮换**：滑点用的 Amihud 月度面板在 `~/qm_fwd_root/<日期>/main`，生产会轮换（2026-10-31 时 G3 用的 20261023 已经不在）。
  - `fwd_root_covering` 先用原目录，不在就取日期 ≥ 窗口终点、月份齐全的最近一份；都没有就报错 / 测试 skip。
  - 换了目录不放宽任何判定：附录要求 ENS 重跑与矩阵逐日一致，`test_t052_equivalence` 仍要求与 T-052 存档逐日一致。
- **结果**（G3 批次 `20261025T222720`，2026-10-31，代码 `6d4e05c`；附录 `matrix/20261025T222720/appendix_u3_20261031T195941/`）：
  - 运行：单元 `qm-gamma-u3`（heavy_run，4G）rc 0，8.5 分钟，内存峰值 3.3 GB。前瞻根目录用的是 `20261028/main`。
    - ENS 的 32 次重跑与矩阵逐日一致，最大差 0.0；64 次全部通过会计核对，逐股盈亏之和 = 期末权益 − 初始资金。
  - **G3 确认性结论不变**：C1–C4 仍是"未检测到正向差异"。
  - HAC：Driscoll–Kraay 的 se 为年化 3.6–4.7pp，与块自助的 3.3–3.6pp 同一量级；单侧 p 为 0.78–0.89。
    - 滞后 0 / NW 自动（6）/ 20 三种下，按同样的 Holm 与确认性的拒绝 / 不拒绝全部一致（都不拒绝）。
  - 朴素基线：这段历史里 REV5 本身大幅亏损，各档年化复利约 −18% ~ −30%。所以 ENS − REV5 很大：同退出下年化 +16 ~ +34pp（描述，不是判定）。
    - REV5 上的 X1 − X0：θ = −1.6 / −0.3 / −3.4 / −5.6pp。
    - 差中差（ENS 减 REV5）：θ = −2.9 / −3.9 / −0.0 / +1.9pp，95% 区间都包含 0。
    - 也就是说，X1 退出规则在朴素基线上同样没有带来正增量，ENS 上的 X1 − X0 和基线上的没有可分辨的差别。
  - 增益集中度：
    - "占总增益"在 ENS 账户上不稳定。ENS 各档的总增益接近 0（年化复利 −5% ~ +0.3%），比例可以到几倍到十几倍，只作记录。
    - 稳定的是"前 5 占正增益之和"：股票 4–14%，交易日约 5%，与 REV5 相近。增益没有集中在少数股票或少数日子上。
    - X1 − X0 的增量在各档都是负的；前 5 个最大亏损股票占总亏损的 20–39%。

## 9. 已知限制
- 退出按收盘价判断、次日开盘成交：跳空低开时实际卖价可能远低于止损价，这是真实的，没有被美化。
- 滑点分档沿用 T-052：在"持仓 ∪ 调仓目标"截面内按 Amihud 分位。退出单用"持仓 ∪ 最近一次调仓目标"，与调仓单同一口径。
- 申万行业来自 2026-10-09 的一份快照，里面带历史成分区间。已退市、快照里没有的股票算"未分类"，按一个行业计上限。
- 财报时点规则（T-039 v1a）有两个剩余的不确定：
  - fina 行与报表对账对不上的，按它自己的 ann_date 算可用日（T-039 抽样里约 0.3% 的版本）；
  - 同一期几个版本都可用时，按 (ann_date, 整行内容) 排序取第一行。这只为确定，不代表哪个版本更早。
  - 稳健风格只用"ROE > 0"的符号，受这两条的影响很小。
- 止盈阶梯卖出的部分，下一次调仓会按等权买回（登记的设定）。
- 补位买单到下一调仓日还没成交，这个空位就留现金到调仓日。
- 信号衰减只对还在候选池里的持仓有排名；跌出选股池的持仓没有排名，不触发，由下一次调仓卖出。
- 共识风格在 RIDGE20 缺分数的 2026-09-22、09-30 不调仓。
- 激进风格的池子基准是前 3000 等权，和其他风格的前 1500 不同。
- 近 20 日排行榜：G3 报告里一份（到 2026-10-23），之后由每日增量（8.1）每天更新；页面在 F3 做。
