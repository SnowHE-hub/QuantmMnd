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
- 近 20 日排行榜的函数已经有了（`metrics.leaderboard`），接口和页面在 G3 / F3 做。
