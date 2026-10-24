# V2 Beta · 个人持仓账本与卖出 / 调仓诊断（B1–B4）

- 代码：`quantmind/v2/holdings/`（账本、估值）、`quantmind/v2/exits/`（规则、诊断）、`quantmind/v2/api/holdings.py`（接口）；参数 `configs/v2/exits.yaml`。
- 状态：**待验证的研究臂**。全部阈值是启发式的，没有经过前瞻验证；评分（F3 ENS 20 日 / T-030 样本外 ENS20）和市场态势（m_market 临时规则）都是**临时提供者**，四维评分（Alpha A3）与态势模块交付后替换。效果评估属于 Gamma 的预登记赛马，这里只有正确性测试和描述性冒烟。
- 隐私：持仓、成本、股数、账户规模只在本机计算和存放；持仓 / 规则 / 接口模块不导入 LLM 层与网络库（静态 + 子进程 + 拦截 socket 三种测试，`tests/v2/test_holdings_privacy.py`）。

## 1. B1 持仓账本（`holdings/store.py`）
**存储**：本机 SQLite，默认 `~/.local/share/quantmind/personal/holdings.sqlite`（在所有 git 仓库之外，Judge P0.1 L7），环境变量 `QM_V2_HOLDINGS_DB` 覆盖；目录 700、文件 600；测试进程拒绝打开默认路径（测试一律用临时库）。代码不写日志、不打印持仓。

**表**（版本记在 `PRAGMA user_version` 与 `schema_migrations`，迁移逐版本在事务里执行，只增不删）：
| 表 | 字段 |
|---|---|
| accounts | name（唯一）、style_preference（稳健 / 均衡 / 激进 / 共识）、capital（可空）、boards（已开通板块，v2 新增，默认 MAIN,CHINEXT）、note |
| lots（持仓批次） | ticker、buy_date、shares、price、fees、origin（buy / corporate_action）、rationale（买入逻辑）、tags、note |
| transactions | ticker、type（buy / sell / dividend / adjust）、trade_date、price、shares、fees、lot_id（买入流水与批次一一对应，同一事务里同步）、note |
| watchlist | ticker、kind（focus 关注 / simulated 模拟持仓）、sim_shares / sim_price / sim_date、rationale、tags |

持仓不单独存，由流水重放得到（股数、成本只以流水为准）。

**校验**（一次请求的错误全部返回）：代码 `^\d{6}\.(SH|SZ|BJ)$` 且在 stock_basic_full（含退市）里、日期在上市期间；日期是交易日且不晚于今天（早于交易日历起点 2019-01-02 的只检查工作日并给出提示）；价格为正、费用非负（没填费用按 0 记并提示）；买入股数按申报单位（`sim_account.LOT / board_of`：主板 / 创业板 100 股整数倍，科创板 ≥ 200 股按 1 股递增，北交所 ≥ 100 股按 1 股递增）；送转等公司行为的零股用 `origin = corporate_action` / `adjust` 记录（必须写备注）；卖出不超过当天可卖（T+1），部分卖出按申报单位、零股一次卖完。任何增删改后重放该股票全部流水，出现矛盾（例如删掉买入后卖出变成超卖）整体回滚。

**CSV**：lots / transactions / watchlist 导出、导入；导入整批校验，任一行出错全部回滚并给出行号；支持 dry_run。

**接口**（`/api/v2/holdings/*`）：
| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/meta` | schema 版本、风格取值、规则版本 |
| GET / POST | `/accounts` | 列表 / 新建 |
| GET / PUT / DELETE | `/accounts/{account}` | 删除需 `confirm=true`（连带批次、流水、关注） |
| GET / POST | `/lots?account=` | 批次 |
| GET / PUT / DELETE | `/lots/{id}` | |
| GET / POST | `/transactions?account=&ticker=` | 流水 |
| PUT / DELETE | `/transactions/{id}` | 买入流水通过批次接口改 |
| GET / POST | `/watchlist?account=` | 关注 / 模拟持仓 |
| PUT / DELETE | `/watchlist/{id}` | |
| GET | `/valuation?account=&date=` | 估值（B2） |
| GET | `/export?account=&kind=` | CSV 导出 |
| POST | `/import?account=&kind=&dry_run=` | body `{"csv": "..."}` |
| GET | `/diagnosis?account=&date=` | 每只持仓一个动作（B4，列表页只带规则摘要） |
| GET | `/diagnosis/{ticker}?account=&date=` | 单只持仓的全部规则数值与证据 |

防护两层：① `quantmind/v2/api/__init__.py` 的集中写防护（主控维护）：非 GET 必须带 `X-QM-Local: 1`、Origin 只允许本机前端端口、客户端必须是本机，Host 由 api_server 的 TrustedHost 限制；② 本模块：读也只接受本机客户端（个人数据），转发头里出现非本机地址就拒绝，写接口只收 `application/json`，未知字段拒绝。

## 2. B2 估值（`holdings/valuation.py`、`prices.py`）
- 行情：最新未复权收盘（`api_analytics.market()`；历史日期或建仓早于宽表起点时按日期 / 代码过滤读同一个价格面板）。停牌或没更新时用之前最近的收盘并标注；没有行情就市值、浮盈显示为空并说明，不编造价格。
- 分红送转：数据湖 `events/dividend_*.parquet` 最新快照，与 `sim_account` 同口径（`div_proc == "实施"`、`ex_date` 非空、按 (代码, 除权日) 去重；`cash_div_tax` 每股税前现金、`stk_div` 每股送转）。除权日开盘前处理：现金 = 除权前股数 × 每股税前红利；送转后股数 × (1 + stk_div)、总成本不变。用户自己记了同日分红 / 调整流水时跳过数据湖事件的对应部分（不重复）。
- 成本：移动加权平均（含买入费用），卖出按平均成本移出；红利税卖出时按持有期补扣（≤ 30 天 20%、≤ 365 天 10%）。输出股数、平均成本、摊薄成本（扣归属现金红利）、市值、浮盈（元、%）、含分红总收益、已实现盈亏、持有天数（自然日 / 交易日）、as_of 当天可卖（T+1）与下一交易日可卖、权重（占持仓市值、占本金）、除权记录（带证据编号）。
- 会计核对（每只、含已清仓）：累计净现金流 + 市值 = 已实现 + 未实现 + 累计现金红利，写进 `checks`。
- 与 `line_a.ledger` 同口径的证据：
  - 离线测试 `test_same_basis_as_ledger_simulator`：合成行情 + 一次除权除息（0.5 元 + 每股送 0.2）+ 多次部分卖出，跑 `LedgerSimulator + assemble`，用它自己的成交流水重放，逐日逐只比较股数、成本、建仓以来分红、T+1 可卖、市值、已实现盈亏，全部相等；
  - 真实数据（`python -m quantmind.v2.exits.sanity`）：T-052 W6 10 万账户的 88 笔成交重放，对 ledger positions.parquet 的 117 天 × 1001 行：股数、分红、可卖差 0，成本最大差 1.8e-12 元，已实现盈亏差 0，期间 6 次除权。
- 与 ledger 的一处差异（如实说明）：ledger 的摊薄成本在部分卖出后仍扣掉全部历史红利；这里按卖出比例把红利从剩余股数上移走（与 sim_account 的 `div_received` 同口径）。

## 3. B3 规则库（`exits/rules.py`）
每条规则是纯函数 `rule(ctx, p) -> RuleResult`（`rule_id, status, severity, suggested_action, sell_fraction, price_levels{stop, take_profit, sell_zone_low, sell_zone_high}, evidence{numbers, evidence_ids}, explanation（中文）, execution`）。通用约定：价格用按 as_of 复权因子前复权的日线（价位可直接和当天报价比较）；建仓参考价 = 摊薄成本；价位类"收盘 ≤ 止损价 / ≥ 止盈价"等于也触发，比例类达到阈值（≥）触发，均线破位是严格低于均线，持有时间是"超过 N 天"；缺数据返回 `insufficient_data`、说明以"数据不足"开头、不触发。卖出类结果附可执行性：as_of 当天可卖股数（T+1）、下一交易日可卖股数、停牌、收盘封跌停 / 一字跌停（交易所 `stk_limit` 价，没有时按 `sim_account.limit_price` 计算并注明）。

| 规则 | 触发 | 动作 | 主要参数（默认） |
|---|---|---|---|
| R1 ATR 吊灯 + 硬止损 | 收盘 ≤ 硬止损 = max(参考价 − 2×建仓日 ATR14, 参考价×(1−8%))；或 ≤ 吊灯 = 建仓以来最高收盘 − 3×ATR14 | 硬止损 → 止损卖出（全部，不受确认条数限制）；吊灯：浮盈 → 分批止盈 50%，浮亏 → 止损卖出 | atr_window 14、chandelier_k 3、hard_stop_atr_m 2、hard_stop_pct 8%、tighter |
| R2 均线破位 | 连续 confirm_days 天收盘 < MA20 / MA60，建仓以来曾站上该均线，破位当天量比 ≥ 1.2 | MA20：浮盈分批止盈 50% / 浮亏止损 50%；MA60：止损卖出全部 | windows [20,60]、mode break_since_open |
| R3 高点回撤止盈 | 建仓以来最高浮盈 ≥ 15%，且回吐 ≥ 40% | 分批止盈 50%，价位 trailing_take_profit | min_peak_gain、giveback |
| R3b 分批止盈阶梯 | 浮盈 ≥ +20% / +40% 且该档未执行（建仓以来已卖比例 ≥ 累计比例 − 本档一半视为已执行） | 分批止盈该档比例 | ladder |
| R4 乖离 + 放量滞涨 | 收盘 / MA20 − 1 ≥ 15%、量比 ≥ 1.5、当日涨跌 ≤ ±2% | 分批止盈 33%，过热区 [MA20×1.15, 当日最高] | bias_min、volume_ratio_min、max_abs_ret |
| R5 时间止损 | 持有 > 40 个交易日，且（both）没到 +5%、也没跑赢沪深 300 同期 | 浮盈分批 50% / 浮亏止损 | max_holding_td、min_return、condition |
| R6 事件否决 | 公告日在 [max(建仓日, as_of−20 交易日), as_of]：非标审计（保留 / 无法表示 / 否定）、巨潮立案 / 处罚 / 退市风险 / 风险警示（解除、撤回、终止阶段除外）、简称新增 ST / 退 → 清仓；预告首亏 / 预减 / 续亏 / 略减、快报同比 ≤ −50%、强调事项段、单个股东减持 ≥ 1%、未来 20 个交易日解禁 ≥ 5%、大脑 avoid_new_buy / review_holding、旁路 major（其余来源没覆盖到的证据）→ 降仓 | 逻辑证伪清仓（不受确认条数限制）/ 降仓 50% | 见 yaml |
| R7 Alpha 衰减换股 | 持仓评分百分位 < 40；候选同波动档、同 beta 档（防御 / 危机态势允许 beta 更低一档）、百分位高 ≥ 30 个点、可买；预期净增益下界 ≥ max(0.5%×市值, 50 元) | 换股调仓（配对：最优候选） | 见第 4 节 |
| R8 态势降仓 | 态势防御 / 危机：仓位（持仓市值 / 本金）超过目标 60% / 30% 的部分，从 beta 最高的持仓开始减；没设本金时高 beta（≥ 1.3）持仓减 30% / 50% | 浮盈分批止盈 / 浮亏止损 | target_exposure、high_beta_min |
| R9 弱转强加仓 | 今天收盘站回 MA20（昨天在下方）、量比 ≥ 1.3、评分百分位 ≥ 70、浮亏不超过 5%、态势不是防御 / 危机、板块已开通 | 弱转强加仓，≤ 现有股数 50%，受"本金 − 持仓市值"限制；MA20 为取消价 | 见 yaml |

账户风格偏好覆盖参数（`styles`）：稳健收紧止损、激进放宽；"共识"要求止损 / 止盈类动作至少 2 条规则同时触发。

**事件来源**（`exits/events.py`，按时点）：数据湖 fina_audit / forecast / express / stk_holdertrade / namechange / share_float 最新快照（公告日 ≤ as_of）；巨潮公告元数据按发布日、标题用 `ann_types` 规则分类（每日旁路对 14 类另用 MacBERT，这里统一用规则，历史日期也能复现）；每日运行的 bypass 与 brain_memo（2026-10-12 起才有，之前如实标"缺失"）。证据编号沿用 event_monitor 格式。

## 4. 换股的成本与预期收益（`exits/costs.py`、`exits/expected.py`）
- 成本（与 sim_account 同口径，测试核对 SimConfig 默认值）：卖出佣金 max(2.5bp, 5 元)、过户费 0.001%、印花税按成交日（2023-08-28 起 0.05%）、冲击成本按 Amihud 代理的截面分位 5 / 15 / 30bp（缺数据按 30bp）、红利税；买入佣金、过户费、冲击成本；买入按申报单位向下取整并保证付得起最低佣金，剩余现金单列。
- 预期超额（透明的估计）：评分百分位 → 历史 20 日超额的十分位映射。分数 ≤ 2026-10-09 用 T-030 样本外四族排名平均（= T-052 ENS20），之后用每日运行 F3；收益口径同 `api_analytics.forward`（T+1 开盘复权买入、第 20 日收盘，停牌 / 开盘涨停不计），超额 = 个股 − 同期等权；每 20 个交易日一个样本日，持有期不重叠；决策日只用出场日 ≤ as_of 的期。产物 `data/line_a_v2/v2/exits/expected_map_d98abaae3485.parquet`（57 期，2022-02-09 ～ 2026-09-17）。as_of 2026-10-23 的十分位平均 20 日超额（标准误）：

| 十分位 | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 |
|---|---|---|---|---|---|---|---|---|---|---|
| 平均 % | −1.77 | −0.35 | −0.28 | −0.14 | −0.01 | +0.12 | +0.28 | +0.52 | +0.75 | +0.84 |
| 标准误 % | 0.75 | 0.41 | 0.24 | 0.14 | 0.12 | 0.17 | 0.22 | 0.28 | 0.34 | 0.44 |

- 净增益下界 = B × (e_c − e_h)下界 − (V − B) × max(e_h, 0) − 卖出成本 − 买入成本（V 持仓市值、B 候选买入金额；下界 = 配对差均值 − 1.645 × 配对标准误）。例：持仓百分位 15 → 候选 95，差 +1.19%、标准误 0.84%、下界 −0.19%（不换）；25 → 95 下界 +0.02%；35 → 95 下界 +0.09%。所以按当前证据**换股极少会被建议**，这是有意的保守。
- 偏差（写进每次估计的 caveats）：ENS 是看过这段样本外结果之后选定的（模型选择偏差）；冻结之后前瞻 IC 未检测到为正；开盘涨停判断不区分 ST。没有映射或已到期期数 < 12 时，R7 返回"数据不足……按验收口径不建议换股"，不退回到只看排名差。

## 5. B4 诊断（`exits/diagnose.py`、`context.py`、`providers.py`）
- 动作只取六个值：坚定持有 / 分批止盈 / 止损卖出 / 逻辑证伪清仓 / 弱转强加仓 / 换股调仓。
- 优先级：**逻辑证伪清仓 > 止损卖出 > 分批止盈 > 换股调仓 > 弱转强加仓 > 坚定持有**。同一动作多条规则时卖出比例取最大；止损 / 止盈要求至少 `min_confirming_rules` 条规则（共识风格 2 条），硬止损与事件否决不受限，不满足时降到下一个动作并写进 `skipped`；有任何卖出类规则触发（即使没确认）就不建议加仓。
- 每只持仓输出：动作、触发规则与说明、全部规则的数值与证据、价位（止损 = R1 有效止损，止盈 = R3b 下一档，过热区 = R4，另有回撤止盈价与 MA20 / MA60）、建议股数（按申报单位取整）、按 as_of 收盘估算的卖出到手金额（含全部费用）、可执行性（T+1、停牌、跌停）、换股配对（候选、两边成本、剩余现金、净增益下界与门槛）、证据编号。
- ScoreProvider / RegimeProvider 是 Protocol；临时实现 `InterimEns20Provider`（每日运行 F3 ENS 20 日，最多早 5 个交易日；没有运行日时用 T-030 样本外 ENS20）与 `MMarketRegimeProvider`（m_market JSON，没有运行日时用 `m_market.market_state` 按时点重算；四个宽基指数 ≥ 75% 同时低于 MA20 与 MA60 → 防御，再加沪深 300 20 日波动三年分位 ≥ 90% → 危机，≥ 75% 同时高于两条均线 → 进攻）。风险分档：本地按时点的 60 日年化波动与 250 日 beta（≥ 120 个观测），候选池截面三分位；f5c 风险卡有的附上证据编号，R8 优先用风险卡的 beta。
- 候选池：研究池（F2 research_pool）或没有运行日时的价格面板 20 日成交额前 1500；可买 = 账户已开通板块、非 ST、as_of 有 K 线、收盘没封涨停、上市满 60 个交易日、不是已有持仓、窗口内没有降仓级以上事件；每个（波动档, beta 档）格子取评分最高 8 只。
- 命令行（只在本机）：`PYTHONPATH=. python -m quantmind.v2.exits.diagnose --account 名称 --date 2026-10-23 [--json]`。一次诊断（6 只持仓、72 个候选、全部事件来源）约 7 秒、0.7 GB。

## 6. T-052 W6 10 万账户的描述性冒烟（只描述，不评估效果）
`PYTHONPATH=. python -m quantmind.v2.exits.sanity --dates 2026-06-30,2026-08-25,2026-09-22,2026-10-23`（结果在 `data/line_a_v2/v2/exits/sanity_t052/`；账户本金取 ledger 当天总资产，板块主板 + 创业板，均衡风格）。事后收益**没有看**：效果比较需要先预登记（Gamma）。

| 日期 | 持仓 | 态势（临时） | 评分来源 | 动作 | 触发的规则 |
|---|---|---|---|---|---|
| 06-30 | 10 | 进攻 | T-030 样本外 | 止损 7、持有 3 | R1 ×7（6 硬止损 + 1 吊灯）、R2 ×3 |
| 08-25 | 10 | 中性 | T-030 样本外 | 分批止盈 6、持有 4 | R3 ×3、R3b ×3、R6 ×1（20 个交易日内解禁） |
| 09-22 | 5 | 中性 | T-030 样本外 | 分批止盈 1、持有 4 | R3b ×1（浮盈 +97%，+40% 档） |
| 10-23 | 6 | 防御 | 每日 F3 | 止损 6 | R1 ×6（浮亏 −23% ～ −37%）、R2 ×1 |

观察（描述）：
- 换股从没被建议。持仓多是评分前列；评分偏低的，例如 06-30 百分位 13 的综艺股份（中波动 / 中 beta 档），同档可买候选里最高只有百分位 54（候选池限于成交额前 1500，而 ENS 的高分多在池外：当天池内最高约 80，在低波动 / 低 beta 档），三个精算候选的净增益下界都在 −100 元左右，低于 52 元门槛；
- R8 在 10-23 没触发：持仓市值占总资产 42%，低于防御目标 60%；
- 06-30 之前没有每日运行，旁路与大脑来源如实标"缺失"；
- 08-25 的 R6 是威尔高未来 20 个交易日内的限售股解禁（解禁安排 2023 年就已公告），属于降仓级事件。

## 7. 已知弱点与失败模式
1. 阈值全是启发式的，没有任何验证；T-052 的 06-30 有 7/10 只被止损，说明默认止损偏紧（尤其是低波动股：2×ATR 硬止损可能只有 2%～3%，例如北京银行 −2.3%）。`tighter` 组合方式让硬止损取 ATR 止损与 8% 中更近的那个，这是有意的，但对银行类股容易被日常波动触发。
2. 预期超额映射有模型选择偏差，且冻结之后前瞻 IC 未检测到为正；标准误按 57 期计算，没有考虑截面内相关以外的结构性变化（市场风格切换）。
3. R3b 的"某档已执行"靠建仓以来已卖比例推断，为了别的原因卖出也会被当作执行过阶梯。
4. 事件分类：巨潮公告只用标题规则（与每日旁路的 MacBERT 不同），标题含糊的公告会漏；旁路只补充其他来源没有覆盖到的证据编号；事件快照里的修订记录按公告日过滤，不区分更新版本。
5. 冲击成本用 Amihud 代理（成交量 × 收盘价代替成交额），只按截面分位分三档。
6. 涨跌停：优先用交易所 stk_limit；没有时按规则计算，ST 状态来自当天 F1，没有运行日时用 namechange 区间。跌停只能描述"as_of 收盘是否封跌停"，不预测下一交易日。
7. 经本机反向代理转发、且代理不加转发头的请求会被视为本机。
8. 风险分档的切点来自候选池截面，持仓不在池里时按同一切点分档；beta 需要至少 120 个观测，次新股没有 beta 就不能参与换股匹配。
9. 评分百分位按全部有分数的股票（约 5000 只）计算，候选却限于流动性前 1500：池内候选的百分位普遍不高，换股机会因此更少（与 T-052 的选股池一致，是有意的流动性约束）。
10. **集成问题（不在 Beta 文件域，已报主控）**：v2/integration 的 `quantmind/v2/api/__init__.py` 里 `mount()` 注入的 `guard(request: Request)` 在 `from __future__ import annotations` 下是字符串注解，`Request` 只在 `mount()` 内部导入，FastAPI 解析不到，把 `request` 当成必填查询参数，所有挂载的 V2 路由（包括 GET）在真实 api_server 里返回 422。复现与确认：`tests/v2/test_holdings_api.py::test_real_mount_guard_end_to_end`（strict xfail，修好后会 XPASS 提醒删标记）；把 `Request` 放进该模块全局后 GET → 200、无 `X-QM-Local` 的 POST → 403。本模块的其余接口测试按 mount() 的同样方式手工注入 `local_write_guard`。

## 8. 测试
`PYTHONPATH=. python -m pytest -q -p no:cacheprovider --no-cov tests/v2`（全部离线、临时库、合成数据；端口不占用，接口用 TestClient）。覆盖：账本迁移与校验（申报单位、交易日、上市期间、T+1、超卖与回滚、CSV 往返与整批回滚）、估值（除权除息、红利税、与 LedgerSimulator 同口径、会计核对）、接口（无 `X-QM-Local` → 403、外站 Origin、非本机客户端、转发头、Host、非 JSON、未知字段、诊断接口）、隐私、每条规则的触发 / 不触发 / 恰好在阈值 / 缺数据、T+1 当天不可卖、一字跌停卖不出、成本与取整、预期超额映射的时点过滤与配对标准误、事件来源的时点窗口、诊断优先级与共识风格、加入"未来"行情不改变诊断。
