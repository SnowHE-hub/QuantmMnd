# V2 · 四维特征底座、四维评分与市场态势（Alpha：A2 / A3 / A4）

- 代码：`quantmind/v2/pillars/`（特征、评分）、`quantmind/v2/regime.py`（态势）、`quantmind/v2/api/pillars.py`（只读接口）。
- 配置：`configs/v2/pillars.yaml`、`configs/v2/regime.yaml`——所有窗口、阈值、时点规则都在配置里，代码里不写死数字。
- 数据可用性与缺口：[`docs/v2/data_availability.md`](data_availability.md)（A1）。
- 本文件中 `<!-- …:begin/end -->` 之间的表由脚本生成（`build_pillars.py coverage`、`build_regime.py --report`），不要手改。

## 1. 复现命令（工作树根目录，`PYTHONPATH=.`，CPU；长任务用 `capped.sh`，≤ 4G）

| 步骤 | 命令 | 产物（只写新路径，按规则版本分目录，已有文件不重写） |
|---|---|---|
| 公告分类缓存 | `python scripts/v2/build_pillars.py ann --end 2026-10-23` | `data/line_a_v2/v2/pillars/ann_events/<分类器+预筛版本>/<YYYYMMDD>.parquet` |
| 特征回填 | `python scripts/v2/build_pillars.py backfill --end 2026-10-23` | `…/pillars/features/<rule_version>/<YYYY-MM-DD>.parquet` + `.manifest.json` |
| 评分 | `python scripts/v2/build_pillars.py scores --all` | `…/pillars/scores/<rule_version>/<日期>.parquet`、`.veto.parquet`、`.manifest.json` |
| 每日增量 | `python scripts/v2/build_pillars.py --as-of YYYY-MM-DD` | 补当天公告分类 → 当天特征 → 当天评分 |
| 覆盖率报告 | `python scripts/v2/build_pillars.py coverage` | `…/features/<rule_version>/_coverage.json` + 本文件第 4 节 |
| 态势标注 | `python scripts/v2/build_regime.py --end YYYY-MM-DD`；`--report` 写本文件第 6 节 | `…/v2/regime/<rule_version>/regime_<end>.parquet` + `.report.json` + `.manifest.json` |
| 测试 | `python -m pytest -q -p no:cacheprovider --no-cov tests/v2/test_pillars_features.py tests/v2/test_pillars_score.py tests/v2/test_pillars_api.py tests/v2/test_regime.py` | — |

决策网格：v6_1 周频网格（`folds.calendar_and_grid` + `f8_books.extended_grid`，与 T-052 / 每日运行同一相位）2021-01 起，
再加最近 60 个交易日的日频；研究池 = 当日每日运行的 F2（2026-10-12 起），更早用模型输入 meta 的 top1500 经 `f2f4.support_domains`
（每日运行生成 F2 的同一个函数）。`features_for(as_of, tickers)` 另外接受研究池以外的股票：它们的百分位相对研究池计算，
不改变池内股票的任何数值（测试 `test_extra_tickers_do_not_change_pool_rows`）。

## 2. 时点规则（PIT）

决策时刻 = as_of 收盘后（T 日收盘出信号、T+1 开盘执行，与 T-052 / `api_analytics.forward` 同口径）。每条记录先算"可用日" avail（交易日），
as_of 只用 avail ≤ as_of 的记录：

1. 只有日期的来源（财报、业绩预告 / 快报、审计意见、增减持、解禁公告、回购、股东户数）：公告日之后第一个交易日；
2. 巨潮公告：`publish_ts_bj` 约 85% 只有日期 → 同 1；带时分、≤ 15:00 且当日交易 → 当日（比旁路保守：旁路当天就用 as_of 日期的公告）；
3. 两融：trade_date 之后第 1 个交易日（交易所次日公布）；质押周度统计：end_date 之后第 2 个交易日（保守推定）；
4. 行情类（日线、daily_basic、涨跌停价、资金流、龙虎榜）：当日收盘后；
5. 财报的版本（v3 起，v4 加严）：**不用** `lake/income | balancesheet | cashflow | fina_indicator_full`——数据湖拉取时没要 `f_ann_date`、
   按 (代码, 报告期, ann_date) 去重，更正后的数值挂在原始公告日下（Judge P1.1-P1.2 §3.4：v2 在 2021-04-29 有 17 / 1377 只、
   2023-08-25 有 8 / 1401 只用到了事后才公布的更正值；data_availability.md §5.6）。改读带版本的 `data/lake_pit/`：
   - 三大报表：可用日依据 = `f_ann_date`（缺失用 `ann_date`），同一期取 as_of 时可得的最新一版，并列按整行内容取第一行（T-039 报表口径）；
   - 财务指标（Tushare 没有 `f_ann_date`）：`quantmind.v2.pit_fundamentals`（T-039「PIT 规则 v1a」，与 arena 同一实现）与同期报表对账定可用日，
     同一期按 (ann_date, 整行内容) 取第一行（与 arena 相同）；
   - v4 在 v1a 之上再加一层（只在 pillars，`sources.strict_fina_avail`）：v1a 取"净利率或资产负债率任一对上的最早报表日期"，
     一行指标可能净利率对上原始利润表、资产负债率却只对上事后更正的资产负债表（混合行），按 v1a 在原始日就可用——v3 构建后的核对发现
     2021-04-29 研究池有 4 只、2023-08-25 有 1 只是这种情况。v4 要求两张表各自对得上的版本都已公布：可用日 = max(v1a 可用日, 各表对上的最早 f_ann_date)；
   - lake_pit 是 2026-10-22 一次性拉取的：公告日晚于其覆盖末日的新报告从 `lake/` 补（首次披露版，可用日依据 = ann_date），
     覆盖末日及以前的 lake 行一律不用。代价：有些报告期在 lake_pit 里只剩更正后的版本（原始版本已被接口替换），
     这些期要到更正公布后才算"可得"——偏保守（信息晚到），不是前视。

证明方式（`tests/v2/test_pillars_features.py`，真实数据湖、研究池抽 40 只）：
- **注入未来记录**：as_of 之后的行情 / 估值 / 涨跌停 / 资金流 / 龙虎榜、as_of 当天的两融、ann_date = as_of 的财报与事件、
  end_date = as_of 前一交易日的质押统计、as_of 当天只有日期或 16:30 发布的立案公告、as_of 次日生效的 ST、as_of 当天公告的解禁
  → 全部特征与不注入时**完全相同**；
- **正对照**：同样的记录但在 as_of 之前已可得 → 两融、立案、增减持、解禁、质押、审计、ST、股东户数、报告期等 15 项特征**必须变化**
  （否则上一条可能只是"注入没生效"）；
- **边界**：可用日恰好等于 as_of 的同样记录（公告日 = 前一交易日、质押截止日 = 前两个交易日、ST 当天生效、前一交易日只有日期的立案公告）
  → 同样 15 项必须变化（`avail <= as_of` 写成 `<` 的变异会被抓住，Judge §2.3 M5）；
- **真实的更正例子**：300182.SZ 2020 年报（lake 里 −12.4 亿挂在 2021-04-28，lake_pit 里这一期只在 2022-03-01 可得）→
  2021-04-29 的最新报告期是 2020 三季报，指标等于 lake_pit 里三季报最早公告的一版（`test_restated_financials_not_backdated_300182`）；
- **共享模块一致**：`quantmind.v2.pit_fundamentals` 与 `quantmind.v2.arena.data.pit_fundamentals` 逐位相同（`tests/v2/test_pit_fundamentals.py`）；
- **批内一致**：同一批里再加一个更早和一个更晚的决策日，中间决策日的结果逐位相同；同一输入算两次逐位相同。

## 3. 四维特征（A2）

方向：+1 = 按常规解读越高该维越强，−1 = 越低越强，0 = 只展示不评分。**方向不是已验证的收益预测方向**：各维对收益有没有预测力由 A5 预登记评估。

<!-- registry:begin -->
| 特征 | 维度 | 定义 | 单位 | 时点规则 | 来源 | 方向 | 参照组 |
|---|---|---|---|---|---|---|---|
| `f_pe_ttm` | fundamental | 市盈率 TTM（亏损时 Tushare 为空） | 倍 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | lake/daily_basic | 0（展示） | 研究池 |
| `f_pb` | fundamental | 市净率 | 倍 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | lake/daily_basic | 0（展示） | 研究池 |
| `f_ps_ttm` | fundamental | 市销率 TTM | 倍 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | lake/daily_basic | 0（展示） | 研究池 |
| `f_dv_ttm` | fundamental | 股息率 TTM（不分红为空） | % | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | lake/daily_basic | 0（展示） | 研究池 |
| `f_pe_pct3y` | fundamental | PE_TTM 在自身近 750 个交易日里的分位（至少 250 个有效日） | 0–1 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | lake/daily_basic | −1 | 研究池 |
| `f_pb_pct3y` | fundamental | PB 在自身近 750 个交易日里的分位 | 0–1 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | lake/daily_basic | −1 | 研究池 |
| `f_ps_pct3y` | fundamental | PS_TTM 在自身近 750 个交易日里的分位 | 0–1 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | lake/daily_basic | −1 | 研究池 |
| `f_dv_pct3y` | fundamental | 股息率在自身近 750 个交易日里的分位 | 0–1 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | lake/daily_basic | +1 | 研究池 |
| `f_pe_ind_pct` | fundamental | PE_TTM 在研究池同行业（申万一级，按时点）里的分位 | 0–1 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | lake/daily_basic + lake/events/index_member_all | −1 | 研究池 |
| `f_pb_ind_pct` | fundamental | PB 在研究池同行业里的分位 | 0–1 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | lake/daily_basic + index_member_all | −1 | 研究池 |
| `f_ps_ind_pct` | fundamental | PS_TTM 在研究池同行业里的分位 | 0–1 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | lake/daily_basic + index_member_all | −1 | 研究池 |
| `f_report_end` | fundamental | 最新已披露财务指标的报告期 | YYYYMMDD | lake_pit 带版本表：报表按 f_ann_date、财务指标按 T-039 v1a 对账可用日，之后第一个交易日起（规则 1）；同一期：报表取 as_of 时可得的最新版、财务指标取最早公告版 | lake_pit/fina_indicator（T-039 v1a 对账可用日） | 0（展示） | 研究池 |
| `f_roe_ttm` | fundamental | 归母净利润 TTM / 归母权益（本期末与上年同期末均值） | % | lake_pit 带版本表：报表按 f_ann_date、财务指标按 T-039 v1a 对账可用日，之后第一个交易日起（规则 1）；同一期：报表取 as_of 时可得的最新版、财务指标取最早公告版 | lake_pit/income + lake_pit/balancesheet | +1 | 研究池 |
| `f_roe_chg_yoy` | fundamental | ROE（累计，fina_indicator.roe）本期 − 上年同期 | 百分点 | lake_pit 带版本表：报表按 f_ann_date、财务指标按 T-039 v1a 对账可用日，之后第一个交易日起（规则 1）；同一期：报表取 as_of 时可得的最新版、财务指标取最早公告版 | lake_pit/fina_indicator（T-039 v1a 对账可用日） | +1 | 研究池 |
| `f_gross_margin` | fundamental | 毛利率（累计） | % | lake_pit 带版本表：报表按 f_ann_date、财务指标按 T-039 v1a 对账可用日，之后第一个交易日起（规则 1）；同一期：报表取 as_of 时可得的最新版、财务指标取最早公告版 | lake_pit/fina_indicator（T-039 v1a 对账可用日） | +1 | 行业内 |
| `f_gm_chg_yoy` | fundamental | 毛利率本期 − 上年同期 | 百分点 | lake_pit 带版本表：报表按 f_ann_date、财务指标按 T-039 v1a 对账可用日，之后第一个交易日起（规则 1）；同一期：报表取 as_of 时可得的最新版、财务指标取最早公告版 | lake_pit/fina_indicator（T-039 v1a 对账可用日） | +1 | 研究池 |
| `f_ocf_to_np_ttm` | fundamental | 经营现金流净额 TTM / 归母净利润 TTM（净利润 <= 0 时为空） | 倍 | lake_pit 带版本表：报表按 f_ann_date、财务指标按 T-039 v1a 对账可用日，之后第一个交易日起（规则 1）；同一期：报表取 as_of 时可得的最新版、财务指标取最早公告版 | lake_pit/cashflow + lake_pit/income | +1 | 研究池 |
| `f_debt_to_assets` | fundamental | 资产负债率 | % | lake_pit 带版本表：报表按 f_ann_date、财务指标按 T-039 v1a 对账可用日，之后第一个交易日起（规则 1）；同一期：报表取 as_of 时可得的最新版、财务指标取最早公告版 | lake_pit/fina_indicator（T-039 v1a 对账可用日） | −1 | 行业内 |
| `f_rev_yoy` | fundamental | 营业收入同比（累计，or_yoy） | % | lake_pit 带版本表：报表按 f_ann_date、财务指标按 T-039 v1a 对账可用日，之后第一个交易日起（规则 1）；同一期：报表取 as_of 时可得的最新版、财务指标取最早公告版 | lake_pit/fina_indicator（T-039 v1a 对账可用日） | +1 | 研究池 |
| `f_np_yoy` | fundamental | 归母净利润同比（累计，netprofit_yoy） | % | lake_pit 带版本表：报表按 f_ann_date、财务指标按 T-039 v1a 对账可用日，之后第一个交易日起（规则 1）；同一期：报表取 as_of 时可得的最新版、财务指标取最早公告版 | lake_pit/fina_indicator（T-039 v1a 对账可用日） | +1 | 研究池 |
| `f_preann_np_yoy` | fundamental | 未出正式财报的报告期：快报净利润同比，或业绩预告变动幅度中值 | % | ann_date 之后第一个交易日起（规则 1） | lake/events/express + lake/events/forecast | +1 | 研究池 |
| `f_preann_source` | fundamental | f_preann_np_yoy 的来源（express / forecast）与报告期 | 文本 | ann_date 之后第一个交易日起（规则 1） | 同上 | 0（展示） | 研究池 |
| `e_ann_total_30d` | events | 30 日内分类为事件（非 other、非摘要）的公告条数 | 条 | 巨潮发布时刻：只有日期 → 次一交易日；带时分且 ≤15:00 且当日交易 → 当日（规则 2） | ann_events 缓存（巨潮标题 → MacBERT v2.2） | 0（展示） | 研究池 |
| `e_ann_major_30d` | events | 30 日内重要性 major 的公告条数（含利好和利空，只展示） | 条 | 巨潮发布时刻：只有日期 → 次一交易日；带时分且 ≤15:00 且当日交易 → 当日（规则 2） | ann_events 缓存（巨潮标题 → MacBERT v2.2） | 0（展示） | 研究池 |
| `e_ann_watch_30d` | events | 30 日内重要性 watch 的公告条数 | 条 | 巨潮发布时刻：只有日期 → 次一交易日；带时分且 ≤15:00 且当日交易 → 当日（规则 2） | ann_events 缓存（巨潮标题 → MacBERT v2.2） | 0（展示） | 研究池 |
| `e_days_since_major` | events | 距最近一条 major 公告的自然日（窗口内没有为空） | 天 | 巨潮发布时刻：只有日期 → 次一交易日；带时分且 ≤15:00 且当日交易 → 当日（规则 2） | ann_events 缓存（巨潮标题 → MacBERT v2.2） | 0（展示） | 研究池 |
| `e_pos_catalyst_90d` | events | 90 日内增持 / 回购 / 股权激励 / 重大合同类公告条数（不含终止、撤回阶段） | 条 | 巨潮发布时刻：只有日期 → 次一交易日；带时分且 ≤15:00 且当日交易 → 当日（规则 2） | ann_events 缓存（巨潮标题 → MacBERT v2.2） | +1 | 研究池 |
| `e_neg_events_180d` | events | 180 日内立案 / 处罚 / 监管函 / 诉讼 / 退市风险 / 风险警示类公告条数（不含解除阶段） | 条 | 巨潮发布时刻：只有日期 → 次一交易日；带时分且 ≤15:00 且当日交易 → 当日（规则 2） | ann_events 缓存（巨潮标题 → MacBERT v2.2） | −1 | 研究池 |
| `e_investigation_365d` | events | 365 日内立案类公告条数（类型 investigation 或标题含'立案'，排除结案等） | 条 | 巨潮发布时刻：只有日期 → 次一交易日；带时分且 ≤15:00 且当日交易 → 当日（规则 2） | ann_events 缓存（巨潮标题 → MacBERT v2.2） | 0（展示） | 研究池 |
| `e_holder_net_pct_90d` | events | 90 日内股东增持合计 − 减持合计（占流通股 %） | % | ann_date 之后第一个交易日起（规则 1） | lake/events/stk_holdertrade | +1 | 研究池 |
| `e_holder_dec_max_pct_90d` | events | 90 日内单个股东单次最大减持（占流通股 %） | % | ann_date 之后第一个交易日起（规则 1） | lake/events/stk_holdertrade | 0（展示） | 研究池 |
| `e_unlock_pct_20td` | events | 未来 20 个交易日解禁股数 / 当前流通股（只计 as_of 已公告的） | % | ann_date 之后第一个交易日起（规则 1） | lake/events/share_float + lake/daily_basic | −1 | 研究池 |
| `e_unlock_pct_60td` | events | 未来 60 个交易日解禁股数 / 当前流通股 | % | ann_date 之后第一个交易日起（规则 1） | lake/events/share_float + lake/daily_basic | −1 | 研究池 |
| `e_pledge_ratio` | events | 质押比例（最近一期周度统计，35 天内） | % | 统计截止日 end_date 之后第 2 个交易日起（规则 3） | lake/events/pledge_stat | −1 | 研究池 |
| `e_repurchase_active` | events | 回购进行中：365 日内最新回购记录处于 预案 / 股东大会通过 / 实施 且未过期 | 0/1 | ann_date 之后第一个交易日起（规则 1） | lake/events/repurchase | +1 | 研究池 |
| `e_repurchase_amt_pct_mv` | events | 进行中回购的金额 / 总市值 | % | ann_date 之后第一个交易日起（规则 1） | lake/events/repurchase + daily_basic | 0（展示） | 研究池 |
| `e_forecast_sign` | events | 未出正式财报期的最新业绩预告类型：预增 / 略增 / 扭亏 / 续盈 / 减亏 = +1，预减 / 略减 / 首亏 / 续亏 / 增亏 = −1，不确定 / 其他 = 0；没有预告为空 | −1/0/+1 | ann_date 之后第一个交易日起（规则 1） | lake/events/forecast | +1 | 研究池 |
| `e_audit_nonstd` | events | 最近一份年报（27 个月内）审计意见不是'标准无保留意见' | 0/1 | ann_date 之后第一个交易日起（规则 1） | lake/events/fina_audit | −1 | 研究池 |
| `e_st` | events | as_of 简称含 ST / *ST / 退 | 0/1 | namechange 生效区间 start_date <= as_of <= end_date | lake/events/namechange(_full) | −1 | 研究池 |
| `s_margin_chg_5d` | flow | 融资余额 rzye 5 个交易日变化率（两融日 = as_of 前一交易日） | 比例 | trade_date 之后第 1 个交易日起（规则 3：as_of 用前一交易日的两融） | lake/margin | +1 | 研究池 |
| `s_margin_chg_20d` | flow | 融资余额 rzye 20 个交易日变化率 | 比例 | trade_date 之后第 1 个交易日起（规则 3：as_of 用前一交易日的两融） | lake/margin | +1 | 研究池 |
| `s_margin_buy_ratio_5d` | flow | 5 日融资买入额 rzmre 合计 / 同 5 日成交额合计 | 比例 | trade_date 之后第 1 个交易日起（规则 3：as_of 用前一交易日的两融） | lake/margin + raw 价格面板 amount | +1 | 研究池 |
| `s_mf_main_5d` | flow | 5 日主力净流入（大单+特大单 买−卖）/ 5 日成交额 | 比例 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | lake/events/moneyflow | +1 | 研究池 |
| `s_mf_main_20d` | flow | 20 日主力净流入 / 20 日成交额 | 比例 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | lake/events/moneyflow | +1 | 研究池 |
| `s_toplist_net_20d` | flow | 20 日龙虎榜净买入额合计 / 20 日成交额（未上榜日记 0） | 比例 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | lake/events/top_list | +1 | 研究池 |
| `s_inst_net_20d` | flow | 20 日龙虎榜'机构专用'席位净买入合计 / 20 日成交额（未上榜日记 0） | 比例 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | lake/events/top_inst | +1 | 研究池 |
| `s_toplist_days_20d` | flow | 20 日内上龙虎榜的天数 | 天 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | lake/events/top_list | 0（展示） | 研究池 |
| `s_turnover_f_pct1y` | flow | 自由流通换手率 5 日均值在自身近 250 日（同口径）里的分位 | 0–1 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | lake/daily_basic | +1 | 研究池 |
| `s_volume_ratio` | flow | 量比（daily_basic.volume_ratio，as_of 当日） | 倍 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | lake/daily_basic | 0（展示） | 研究池 |
| `s_volume_ratio_pct1y` | flow | 量比在自身近 250 日里的分位（单日噪声大，只展示） | 0–1 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | lake/daily_basic | 0（展示） | 研究池 |
| `s_holder_num_chg` | flow | 最新一期股东户数 / 上一期 − 1（户数减少 = 筹码集中） | 比例 | ann_date 之后第一个交易日起（规则 1） | lake/events/stk_holdernumber | −1 | 研究池 |
| `s_limit_up_20d` | flow | 20 日内收盘封涨停天数（收盘 >= stk_limit.up_limit） | 天 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | lake/events/stk_limit | +1 | 研究池 |
| `s_limit_down_20d` | flow | 20 日内收盘封跌停天数 | 天 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | lake/events/stk_limit | −1 | 研究池 |
| `s_ind_ret_5d_rank` | flow | 所属申万一级行业（研究池内等权）5 日收益在各行业中的百分位 | 0–1 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | 价格面板 + lake/events/index_member_all | +1 | 研究池 |
| `s_ind_ret_20d_rank` | flow | 所属行业 20 日收益在各行业中的百分位 | 0–1 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | 价格面板 + index_member_all | +1 | 研究池 |
| `s_ind_amt_ratio_rank` | flow | 所属行业成交额放大倍数（5 日均额 / 60 日均额）在各行业中的百分位 | 0–1 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | 价格面板 + index_member_all | +1 | 研究池 |
| `p_close` | price | as_of 收盘价（停牌沿用最后收盘） | 元 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | raw/alpha_prices_panel_v6（OHLC 不复权 + adj_factor） | 0（展示） | 研究池 |
| `p_traded_today` | price | as_of 当天有成交为 1，否则 0 | 0/1 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | raw/alpha_prices_panel_v6（OHLC 不复权 + adj_factor） | 0（展示） | 研究池 |
| `p_ma_struct` | price | 多头排列计数：(收盘>MA20)+(MA20>MA60)+(MA60>MA120)，复权价 | 0–3 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | raw/alpha_prices_panel_v6（OHLC 不复权 + adj_factor） | +1 | 研究池 |
| `p_dist_ma20` | price | 收盘 / MA20 − 1（复权） | 比例 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | raw/alpha_prices_panel_v6（OHLC 不复权 + adj_factor） | 0（展示） | 研究池 |
| `p_dist_ma60` | price | 收盘 / MA60 − 1（复权） | 比例 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | raw/alpha_prices_panel_v6（OHLC 不复权 + adj_factor） | 0（展示） | 研究池 |
| `p_dist_ma120` | price | 收盘 / MA120 − 1（复权） | 比例 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | raw/alpha_prices_panel_v6（OHLC 不复权 + adj_factor） | 0（展示） | 研究池 |
| `p_mom_20d` | price | 20 个交易日复权收益 | 比例 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | raw/alpha_prices_panel_v6（OHLC 不复权 + adj_factor） | +1 | 研究池 |
| `p_mom_60d` | price | 60 个交易日复权收益 | 比例 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | raw/alpha_prices_panel_v6（OHLC 不复权 + adj_factor） | +1 | 研究池 |
| `p_mom_250d` | price | 250 个交易日复权收益 | 比例 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | raw/alpha_prices_panel_v6（OHLC 不复权 + adj_factor） | +1 | 研究池 |
| `p_atr14_pct` | price | ATR(14) / 收盘：真实波幅 TR=max(H,前收)−min(L,前收)（复权）的 14 日简单平均 | 比例 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | raw/alpha_prices_panel_v6（OHLC 不复权 + adj_factor） | −1 | 研究池 |
| `p_atr14` | price | ATR(14) 换算成 as_of 不复权价位 = p_atr14_pct × p_close | 元 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | raw/alpha_prices_panel_v6（OHLC 不复权 + adj_factor） | 0（展示） | 研究池 |
| `p_vol_60d` | price | 60 日复权对数收益标准差 × √252 | 年化比例 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | raw/alpha_prices_panel_v6（OHLC 不复权 + adj_factor） | 0（展示） | 研究池 |
| `p_har_vol20_ann` | price | HAR 预测的未来 20 日年化波动（obs_arms.har_sigma，冻结系数） | 年化比例 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | raw/alpha_prices_panel_v6（OHLC 不复权 + adj_factor） + configs/line_a_v2/x3_har.json | −1 | 研究池 |
| `p_support_20d` | price | 近 20 日最低价（复权后换算成当日价位） | 元 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | raw/alpha_prices_panel_v6（OHLC 不复权 + adj_factor） | 0（展示） | 研究池 |
| `p_resist_20d` | price | 近 20 日最高价（换算成当日价位） | 元 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | raw/alpha_prices_panel_v6（OHLC 不复权 + adj_factor） | 0（展示） | 研究池 |
| `p_support_60d` | price | 近 60 日最低价（换算成当日价位） | 元 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | raw/alpha_prices_panel_v6（OHLC 不复权 + adj_factor） | 0（展示） | 研究池 |
| `p_resist_60d` | price | 近 60 日最高价（换算成当日价位） | 元 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | raw/alpha_prices_panel_v6（OHLC 不复权 + adj_factor） | 0（展示） | 研究池 |
| `p_dist_support_20d` | price | 收盘 / 近 20 日最低 − 1 | 比例 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | raw/alpha_prices_panel_v6（OHLC 不复权 + adj_factor） | 0（展示） | 研究池 |
| `p_dist_resist_60d` | price | 收盘 / 近 60 日最高 − 1（≤ 0） | 比例 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | raw/alpha_prices_panel_v6（OHLC 不复权 + adj_factor） | 0（展示） | 研究池 |
| `p_pivot` | price | 经典枢轴点 P=(H+L+C)/3（as_of 当日，不复权；as_of 未成交为空） | 元 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | raw/alpha_prices_panel_v6（OHLC 不复权 + adj_factor） | 0（展示） | 研究池 |
| `p_pivot_r1` | price | R1 = 2P − L | 元 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | raw/alpha_prices_panel_v6（OHLC 不复权 + adj_factor） | 0（展示） | 研究池 |
| `p_pivot_s1` | price | S1 = 2P − H | 元 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | raw/alpha_prices_panel_v6（OHLC 不复权 + adj_factor） | 0（展示） | 研究池 |
| `p_pos_52w` | price | 52 周位置 (收盘 − 250 日最低) / (250 日最高 − 250 日最低)，复权 | 0–1 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | raw/alpha_prices_panel_v6（OHLC 不复权 + adj_factor） | +1 | 研究池 |
| `p_gap_p95_250` | price | 250 日隔夜跳空 |开盘/前收 − 1| 的 95% 分位（与 F5c 风险卡同口径） | 比例 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | raw/alpha_prices_panel_v6（OHLC 不复权 + adj_factor） | −1 | 研究池 |
| `p_mdd_60d` | price | 近 60 个交易日复权收盘的最大回撤（≤ 0；越接近 0 越好） | 比例 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | raw/alpha_prices_panel_v6（OHLC 不复权 + adj_factor） | +1 | 研究池 |
| `p_beta_252` | price | 252 日日收益对沪深 300 的 beta（至少 120 个有效日） | 无 | trade_date 当日收盘后（规则 4），窗口只含 as_of 及以前的交易日 | raw/alpha_prices_panel_v6（OHLC 不复权 + adj_factor） + lake/index_daily | 0（展示） | 研究池 |
<!-- registry:end -->

设计说明（为什么这样取）：
- **估值**看分位不看绝对值：自身近 750 个交易日的分位（至少 250 个有效日；数据湖从 2019-01 开始，2021 年的"三年分位"实际只有约 2 年历史）
  与研究池同行业分位（申万一级，按 `index_member_all` 的 in/out 日期取时点成员，同行少于 5 只不算）；
- **行业**用申万一级（按时点），没有用任务说明里提到的 `stock_basic_full.industry`：后者是当前快照（有前视）、110 个细类在 1500 只的池里同行太少；
  `industry_tushare` 仍然输出，只用于展示；
- **财报**（v3 起来自 `data/lake_pit`，v4 加严，版本规则见 §2 第 5 条）：ROE_TTM 自己算（归母净利润 TTM / 期初期末归母权益均值），
  TTM = 最新累计 + 上年年报 − 上年同期累计，三项都要 as_of 可得（任一项在 lake_pit 里只有事后更正版、当时不可得时为空，所以 `f_roe_ttm`
  覆盖从 v2 的 100% 降到 97–99%）；
  ROE / 毛利率的"趋势"用同口径累计值与上年同期之差；资产负债率、毛利率在**行业内**比较（银行 90% 的负债率不该和制造业比）；
- **业绩预告 / 快报**：只取"还没出正式利润表"的报告期，快报优先；没有一致预期数据，所以 `f_preann_np_yoy` 是预告的增速水平，不是"超预期幅度"；
  快报的 `yoy_net_profit` 实测是**去年同期净利润（元）**而不是同比百分比（见 data_availability.md），同比 = (n_income − yoy_net_profit) / |yoy_net_profit|；
- **消息事件**：公告计数来自旁路同一个 MacBERT v2.2 分类器（加高召回预筛，见 data_availability.md §4）；"利好催化"与"利空事件"按类型分开计数，
  含义模糊的类型（重组、控制权变更、澄清、异常波动）只计入总数展示、不评分；增减持 / 解禁 / 回购 / 公告计数在窗口内没有记录 = 0（这些表披露的就是全部事件），
  质押、审计意见、业绩预告没有记录 = 空；
- **资金情绪**：两融按"前一交易日"取；主力资金 = 大单 + 特大单净买入 / 成交额；龙虎榜未上榜日记 0；换手率用自身一年分位；
  股东户数减少视为筹码集中（−1）；行业热度为行业之间的百分位；北向资金只审计不入特征；
- **量价波动**：比例类用复权价，价位类（ATR 元、支撑 / 阻力、枢轴点）换算成 as_of 当日不复权价位，可以直接与收盘价、挂单价比较；
  HAR 直接复用 `obs_arms.har_sigma`（冻结系数），输出的是未来 20 日年化波动；窗口内价格完全不变（长期停牌）时 log(0) 的结果记为空。

## 4. 覆盖率（研究池内非空比例）

<!-- coverage:begin -->
规则版本 `pillars-v4-2026-10-25`；329 个决策日（2021-01-06 → 2026-10-23），研究池中位 1464 只；数值 = 研究池内非空比例（按年平均）。

| 特征 | 维度 | 方向 | 全部 | 2021 | 2022 | 2023 | 2024 | 2025 | 2026 |
|---|---|---|---|---|---|---|---|---|---|
| `f_pe_ttm` | fundamental | 展示 | 81% | 89% | 85% | 80% | 80% | 77% | 80% |
| `f_pb` | fundamental | 展示 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `f_ps_ttm` | fundamental | 展示 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `f_dv_ttm` | fundamental | 展示 | 73% | 75% | 72% | 70% | 72% | 72% | 73% |
| `f_pe_pct3y` | fundamental | − | 78% | 83% | 82% | 77% | 77% | 74% | 76% |
| `f_pb_pct3y` | fundamental | − | 98% | 96% | 98% | 97% | 99% | 99% | 99% |
| `f_ps_pct3y` | fundamental | − | 98% | 97% | 98% | 98% | 99% | 100% | 99% |
| `f_dv_pct3y` | fundamental | + | 68% | 68% | 67% | 65% | 68% | 68% | 70% |
| `f_pe_ind_pct` | fundamental | − | 81% | 88% | 85% | 80% | 79% | 76% | 79% |
| `f_pb_ind_pct` | fundamental | − | 99% | 99% | 99% | 99% | 99% | 99% | 99% |
| `f_ps_ind_pct` | fundamental | − | 99% | 99% | 100% | 100% | 100% | 100% | 100% |
| `f_report_end` | fundamental | 展示 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `f_roe_ttm` | fundamental | + | 99% | 98% | 99% | 97% | 98% | 99% | 100% |
| `f_roe_chg_yoy` | fundamental | + | 100% | 99% | 99% | 100% | 100% | 100% | 100% |
| `f_gross_margin` | fundamental | + | 96% | 95% | 96% | 95% | 95% | 95% | 96% |
| `f_gm_chg_yoy` | fundamental | + | 95% | 95% | 96% | 95% | 95% | 95% | 96% |
| `f_ocf_to_np_ttm` | fundamental | + | 81% | 87% | 84% | 79% | 78% | 76% | 80% |
| `f_debt_to_assets` | fundamental | − | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `f_rev_yoy` | fundamental | + | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `f_np_yoy` | fundamental | + | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `f_preann_np_yoy` | fundamental | + | 20% | 23% | 21% | 20% | 18% | 18% | 19% |
| `f_preann_source` | fundamental | 展示 | 20% | 25% | 21% | 20% | 18% | 18% | 19% |
| `e_ann_total_30d` | events | 展示 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `e_ann_major_30d` | events | 展示 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `e_ann_watch_30d` | events | 展示 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `e_days_since_major` | events | 展示 | 25% | 34% | 29% | 24% | 21% | 22% | 22% |
| `e_pos_catalyst_90d` | events | + | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `e_neg_events_180d` | events | − | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `e_investigation_365d` | events | 展示 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `e_holder_net_pct_90d` | events | + | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `e_holder_dec_max_pct_90d` | events | 展示 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `e_unlock_pct_20td` | events | − | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `e_unlock_pct_60td` | events | − | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `e_pledge_ratio` | events | − | 54% | 63% | 59% | 56% | 53% | 52% | 48% |
| `e_repurchase_active` | events | + | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `e_repurchase_amt_pct_mv` | events | 展示 | 8% | 7% | 7% | 7% | 7% | 6% | 10% |
| `e_forecast_sign` | events | + | 19% | 23% | 19% | 19% | 17% | 16% | 18% |
| `e_audit_nonstd` | events | − | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `e_st` | events | − | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `s_margin_chg_5d` | flow | + | 50% | 45% | 42% | 46% | 48% | 18% | 76% |
| `s_margin_chg_20d` | flow | + | 49% | 44% | 42% | 46% | 48% | 18% | 73% |
| `s_margin_buy_ratio_5d` | flow | + | 50% | 44% | 42% | 46% | 48% | 18% | 76% |
| `s_mf_main_5d` | flow | + | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `s_mf_main_20d` | flow | + | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `s_toplist_net_20d` | flow | + | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `s_inst_net_20d` | flow | + | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `s_toplist_days_20d` | flow | 展示 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `s_turnover_f_pct1y` | flow | + | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `s_volume_ratio` | flow | 展示 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `s_volume_ratio_pct1y` | flow | 展示 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `s_holder_num_chg` | flow | − | 97% | 97% | 96% | 98% | 96% | 97% | 96% |
| `s_limit_up_20d` | flow | + | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `s_limit_down_20d` | flow | − | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `s_ind_ret_5d_rank` | flow | + | 100% | 99% | 100% | 100% | 100% | 100% | 100% |
| `s_ind_ret_20d_rank` | flow | + | 100% | 99% | 100% | 100% | 100% | 100% | 100% |
| `s_ind_amt_ratio_rank` | flow | + | 100% | 99% | 100% | 100% | 100% | 100% | 100% |
| `p_close` | price | 展示 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `p_traded_today` | price | 展示 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `p_ma_struct` | price | + | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `p_dist_ma20` | price | 展示 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `p_dist_ma60` | price | 展示 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `p_dist_ma120` | price | 展示 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `p_mom_20d` | price | + | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `p_mom_60d` | price | + | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `p_mom_250d` | price | + | 98% | 97% | 98% | 98% | 99% | 100% | 99% |
| `p_atr14_pct` | price | − | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `p_atr14` | price | 展示 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `p_vol_60d` | price | 展示 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `p_har_vol20_ann` | price | − | 100% | 100% | 100% | 100% | 100% | 99% | 100% |
| `p_support_20d` | price | 展示 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `p_resist_20d` | price | 展示 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `p_support_60d` | price | 展示 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `p_resist_60d` | price | 展示 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `p_dist_support_20d` | price | 展示 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `p_dist_resist_60d` | price | 展示 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `p_pivot` | price | 展示 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `p_pivot_r1` | price | 展示 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `p_pivot_s1` | price | 展示 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `p_pos_52w` | price | + | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `p_gap_p95_250` | price | − | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `p_mdd_60d` | price | + | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `p_beta_252` | price | 展示 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `veto_investigation` | veto | 否决 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `veto_audit_nonstd` | veto | 否决 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `veto_st` | veto | 否决 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `veto_holder_reduction` | veto | 否决 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `veto_unlock` | veto | 否决 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
| `veto_delisting_risk` | veto | 否决 | 100% | 100% | 100% | 100% | 100% | 100% | 100% |
<!-- coverage:end -->

## 5. 四维评分（A3）

`quantmind/v2/pillars/score.py`，规则版本同特征（`configs/v2/pillars.yaml` 的 score 段）：
1. 子项分 = 参照组内的中位秩百分位（参照组 = 当日研究池；`scope = industry` 的子项为研究池同一申万一级行业），先按参照组 1% / 99% 分位缩尾
   （百分位本来就对极值不敏感，缩尾只让最极端的 1% 打平，主要防坏数据）；方向 −1 取 1 − 百分位；
2. 维度分 = 可用子项等权平均 × 100；**缺失子项不按 50 分算**，而是在可用子项上重新归一；可用比例（coverage）< 50% 时该维为空，
   评分表同时给出 `coverage_<维>` 与 `n_<维>`（可用 / 全部）；
3. 驱动子项：贡献 = (子项分 − 0.5) / 可用子项数 × 100，维度分 − 50 = 全部子项贡献之和；每维给 |贡献| 最大的 3 个（名称、原值、子项分、方向、贡献）；
4. 四维合成 `composite_eqw` = 可用维度（≥ 3 个）的等权平均，**明确标为占位**（`composite_label`）：A5 预登记评估之前没有经过验证的维度权重，
   这一批不按任何历史表现调权重；
5. 否决单独输出（`<日期>.veto.parquet`：股票、规则、证据编号），不进任何平均：

| 规则 | 条件（阈值在配置 veto 段） | 证据编号 |
|---|---|---|
| `veto_investigation` | 365 日内分类为 investigation 或标题含"立案"的公告（排除结案 / 撤销立案 / 不予立案 / 终止调查） | `cninfo:ann:<announcementId>` |
| `veto_audit_nonstd` | 最近一份年报（27 个月内）审计意见不是"标准无保留意见" | `tushare:fina_audit:<代码>:<报告期>:<公告日>` |
| `veto_st` | as_of 简称含 ST / *ST / 退 | `tushare:namechange:<代码>:<生效日>` |
| `veto_holder_reduction` | 90 日内单个股东单次减持 ≥ 1% 流通股 | `tushare:stk_holdertrade:<代码>:<公告日>:<股东>` |
| `veto_unlock` | 未来 20 个交易日已公告的解禁 ≥ 5% 当前流通股 | `tushare:share_float:<代码>:<解禁日>` |
| `veto_delisting_risk` | 180 日内退市风险类公告（不含"解除"阶段与"不触及 / 撤销"等措辞） | `cninfo:ann:<announcementId>` |

数据不足、无法核查的规则（例如该日期公告缓存不完整）不算"未命中"，列在 `veto_unknown`。

## 6. 市场态势（A4）

`quantmind/v2/regime.py` + `configs/v2/regime.yaml`。5 个态势按优先级取第一个成立的（原始态势），再滞后：

| 优先级 | 态势 | 成立条件（任一组满足；组内全部满足；指标缺失 = 条件不成立） |
|---|---|---|
| 1 | 流动性危机 | ① 当日"硬跌停"（收盘在跌停价且跌幅 ≤ −9%，排除 ST 的 5% 跌停）占有成交股票 ≥ 3%，且中证 1000 在 20 日线下；② 中证 1000 10 日跌 ≥ 12% 且站上 20 日线的股票 ≤ 15% |
| 2 | 高波防御 | ① 沪深 300 20 日已实现波动在三年 80% 分位以上，且沪深 300 或中证 1000 在 60 日线下；② 中证 1000 20 日跌 ≥ 10%；③ 站上 20 日线 ≤ 15% 且中证 1000 在 60 日线下 |
| 3 | 进攻 | 沪深 300 与中证 1000 都在 60 日线上、二者 20 日收益至少一个为正、站上 20 日线 ≥ 55%、成交额 5 日 / 60 日 ≥ 1 |
| 4 | 退潮修复 | 最近 40 个交易日出现过危机 / 高波防御（原始态势），中证 1000 在 20 日线上、站上 20 日线 ≥ 50% |
| 5 | 震荡轮动 | 其余 |

滞后：新态势连续 3 天成为原始态势才切换、切换后至少保持 10 个交易日；流动性危机当天即可抢占、至少保持 5 天。
指标全部是当日收盘后可得的数据；两融（链式指数，只报告、不进规则）用前一交易日；滞后只依赖过去的原始态势
（测试：截断到 as_of 与多给 35 个交易日的数据，as_of 及以前的指标与标注逐日相同；注入 as_of 当天的两融不改变 as_of 的两融指标）。

**态势规则变更记录**（阈值都是整数位、事先写定，不按收益拟合）：
- v1（提交 `ef38f81`）在第一次标注之前提交。
- v2（提交 `15306a9`）在看过 v1 的开发运行之后修改，**只依据 2019–2023（规则确定期）的诊断**：
  ① 跌停潮 → 危机 加"中证 1000 在 20 日线下"（v1 在 2019–2023 把 5 次上升趋势中的单日跌停潮标成 5 天危机：2019-03-08、2019-03-14、2020-02-28、2020-07-16、2021-05-17）；
  ② 跌停只算跌幅 ≤ −9% 的"硬跌停"（2021-05-17 的 141 只跌停中位跌幅 −5%，是 ST 股集中跌停）；
  ③ 高波防御加"广度崩塌"条件组（v1 在 2019–2023 有 28 个"站上 20 日线 ≤ 15%"的交易日被标成震荡轮动，如 2022-01 下旬、2023-08 下旬、2023-10 下旬）。
  **如实说明**：v1 开发运行时也打印了 2024 年的核对窗口（v1 把 2024-01-17 → 01-30 的小盘股踩踏标成震荡轮动、把 2024-10-09 的单日跌停潮标成 5 天危机），
  v2 的改动恰好也改善了这两处，所以 v2 在 2024–2026 的核对**不是严格的样本外检验**；A5 若用 2024–2026 评估态势路由，应把这一点写进预登记。
- v3（Judge 建议项）：规则与阈值不变，只把 `regime.py` 里写死的数据起点（2019）与两融滞后（1 个交易日）移到配置 `data` 段；
  重算的 `regime-v3-2026-10-25/regime_2026-10-23.parquet` 与 v2 **逐位相同**（`assert_frame_equal(check_exact=True)`，1,892 × 51）。

**热身期必须排除**：2019-01-02 → 2019-07-29 共 139 个交易日的关键指标（60 日线、站上 20 日线、波动三年分位）不全，`warmup = True`。
这些日子仍然有标签（规则对缺失指标一律按"条件不成立"处理），但**不是完整判断**：A5（态势 → 维度权重）、赛马按态势分段等下游
必须按 `warmup == True` 排除这些日子。

<!-- regime:begin -->
规则版本 `regime-v3-2026-10-25`，2019-01-02 → 2026-10-23，共 1892 个交易日；热身期（关键指标缺失）139 天，首个完整日 2019-07-30。

**标注态势（滞后后）**：109 段，切换 108 次；平均每段 17.4 天、中位 13 天；≤ 2 天的段 3 个。

| 态势 | 段数 | 平均天数 | 中位天数 | 最长 | 天数占比 |
|---|---|---|---|---|---|
| 退潮修复 | 19 | 12.0 | 10 | 30 | 12.1% |
| 高波防御 | 19 | 13.9 | 14 | 27 | 14.0% |
| 流动性危机 | 13 | 6.4 | 5 | 13 | 4.4% |
| 进攻 | 18 | 17.6 | 14 | 47 | 16.8% |
| 震荡轮动 | 40 | 25.0 | 20 | 122 | 52.8% |

每年新开始的段数：2019 年 15、2020 年 17、2021 年 12、2022 年 16、2023 年 8、2024 年 19、2025 年 10、2026 年 12

**原始态势（无滞后，对照）**：307 段，切换 306 次；平均每段 6.2 天、中位 3 天；≤ 2 天的段 146 个。

| 态势 | 段数 | 平均天数 | 中位天数 | 最长 | 天数占比 |
|---|---|---|---|---|---|
| 退潮修复 | 67 | 3.8 | 2 | 30 | 13.3% |
| 高波防御 | 57 | 4.3 | 2 | 20 | 12.8% |
| 流动性危机 | 19 | 1.5 | 1 | 4 | 1.5% |
| 进攻 | 45 | 7.2 | 5 | 27 | 17.2% |
| 震荡轮动 | 119 | 8.8 | 4 | 122 | 55.2% |

每年新开始的段数：2019 年 38、2020 年 54、2021 年 27、2022 年 44、2023 年 19、2024 年 54、2025 年 35、2026 年 36

**核对窗口**（描述性；先验写在 configs/v2/regime.yaml，不是拟合目标）：

| 窗口 | 区间 | 先验 | 标注态势天数 | 原始态势天数 |
|---|---|---|---|---|
| 2020-02 疫情开盘暴跌 | 2020-02-03 → 2020-02-07 | 流动性危机 / 高波防御 | 流动性危机 5 | 高波防御 3、流动性危机 2 |
| 2020-03 全球暴跌 | 2020-03-09 → 2020-03-31 | 高波防御 | 流动性危机 8、进攻 4、高波防御 4、震荡轮动 1 | 高波防御 10、震荡轮动 4、流动性危机 2、进攻 1 |
| 2022-04 上海封控下跌 | 2022-04-06 → 2022-04-29 | 高波防御 / 流动性危机 | 高波防御 9、流动性危机 5、震荡轮动 4 | 高波防御 12、震荡轮动 3、流动性危机 3 |
| 2024-01/02 小盘股踩踏 | 2024-01-15 → 2024-02-08 | 高波防御 → 流动性危机 | 高波防御 9、震荡轮动 5、流动性危机 5 | 高波防御 11、震荡轮动 5、流动性危机 3 |
| 2024-02 下旬修复 | 2024-02-19 → 2024-03-15 | 退潮修复 | 高波防御 10、退潮修复 9、流动性危机 1 | 退潮修复 8、高波防御 6、进攻 5、震荡轮动 1 |
| 2024-09-24 政策行情 | 2024-09-24 → 2024-10-15 | 进攻 | 进攻 8、震荡轮动 3 | 进攻 10、高波防御 1 |
<!-- regime:end -->

## 7. 产物（2026-10-25 构建）

| 产物 | 路径（`data/line_a_v2/v2/` 下） | 规模 |
|---|---|---|
| 公告分类缓存 | `pillars/ann_events/macbert-x4v2.2+pf-v1-2026-10-25/` | 2,094 个日文件（2019-12-02 → 2026-10-23），87 MB |
| 四维特征（当前） | `pillars/features/pillars-v4-2026-10-25/` | 329 个决策日（周频 2021-01-06 → 2026-10-23 + 最近 60 个交易日日频），每个约 1,400–1,480 行 × 92 列（4 元数据 + 82 特征 + 6 否决）+ 清单；214 MB |
| 四维评分 / 否决（当前） | `pillars/scores/pillars-v4-2026-10-25/` | 329 × （评分 + 否决 + 清单），147 MB |
| 已被取代的 v1、v2、v3 | `pillars/features|scores/pillars-v1|v2|v3-2026-10-25/` | 各约 370 MB。v1 与 v2 只差 `p_har_vol20_ann` 的 1e-11 量级与 2021-01 初两天的公告特征；**v1 / v2 的财报类特征有前视**（§2 第 5 条）；v3 的财务指标有少量"混合行"前视（v4 修掉）。都不要再用。按规则不删除，可由用户清理 |
| 态势标注（当前） | `regime/regime-v3-2026-10-25/regime_2026-10-23.parquet` + `.report.json` + `.manifest.json` | 1,892 个交易日；与 `regime-v2-2026-10-25` 逐位相同 |
| 数据可用性审计 | `pillars/audit/audit_20261023_20240628_20230630_20210630.json`（含 `gaps.fin_versions`） | — |
| 财报前视核对 | `pillars/audit/restatement_check_pillars-v4-2026-10-25_20210429_20230825.json` | — |

勘误：提交 `a19a89a` 的说明里写的"76 features"是笔误，实际是 82 个特征（注册表 `features.SPECS`；文件 92 列 = 4 元数据 + 82 特征 + 6 否决），以注册表为准，不改写提交历史。
另：提交 `b771251` 的说明称已在本文件注明这一勘误，但当时这处修改没有写进去，实际在其后的下一个提交里补上。

每日增量与回填逐位相同（2026-10-23：`build_pillars.py --as-of 2026-10-23` 写到临时目录后与回填产物 `assert_frame_equal(check_exact=True)`，特征与评分都相同；v2、v3、v4 各核对一次）。

**财报前视核对（返工后，Judge §3.4 同类口径）**：报告季决策日，研究池每只股票最新报告期（15 个月内）的归母净利润，
所用数值在 lake_pit 里"首次公布"（同一代码、报告期、数值最早的 `f_ann_date` 之后第一个交易日）晚于 as_of、或在 lake_pit 里根本找不到的股票数；
以及所用财务指标行的资产负债率只对得上 as_of 之后才公布的资产负债表版本（"混合行"）的股票数：

| 决策日 | 研究池 | 旧来源 lake/income（v2 的取法） | v4 选用的利润表版本 | v4 财务指标行可用日晚于 as_of | 混合行：v3 → v4 |
|---|---|---|---|---|---|
| 2021-04-29 | 1,377 | 21（Judge 报告 17） | **0** | **0** | 4 → **0** |
| 2023-08-25 | 1,401 | 9（Judge 报告 8） | **0** | **0** | 1 → **0** |

（旧来源的数比 Judge 多几只：这里按 ±0.5 元的容差把 lake 的数值匹配到 lake_pit 的版本，Judge 用的是精确相等，匹配上的更多；两种口径下当前版本都是 0。
"混合行"只核对了资产负债率；对不上任何报表版本的财务指标行仍按自己的 ann_date，残余风险见 data_availability.md §5.6。）

v2 → v4：2021-04-29 有 25 只的最新财务指标报告期变了（例如 300182.SZ 从 20201231 回到 20200930）、68 只至少一个基本面特征变了；2023-08-25 分别为 10、77 只。
非基本面列只有 `e_forecast_sign` 在 2021-04-29 变了 4 只（它依赖"最新已披露利润表的报告期"），其余逐位相同。
复现：`python scripts/v2/build_pillars.py restatement-check --as-of 2021-04-29 --as-of 2023-08-25`（只读；用当前规则的 `Ctx` 与 `versions_at` 取实际选用的版本）。
v2 → v4 的逐只差异统计用的是一次性脚本 `/home/lenovo/c3_scratch/alpha_r_leakcheck.py`。

2026-10-23 研究池 1,470 只（v4）：各维分数中位 49–50（截面百分位的平均，设计如此），标准差 基本面 13.0、消息 6.3、资金 11.0、量价 15.8；
维度之间的截面 Spearman 相关：资金–量价 0.44，其余 |ρ| ≤ 0.16。否决 201 只，其中"重大减持"158、立案 24、审计非标 15、解禁 11、ST 5、退市风险 3（一只可命中多条）。
每个决策日研究池内平均否决数（按年）：2021 227、2022 213、2023 191、2024 117、2025 156、2026 156；其中"重大减持"每年平均 46–149 只。

## 8. 已知缺陷与开放问题（严格的验收者最可能指出的）

1. **两融子项在 2025 年以前覆盖低且有偏**（下载缺口，data_availability.md §5.1）：2021–2024 覆盖 42–48%、2025 年 18%，且偏老的大盘股；
   这段时间的资金维主要靠资金流、龙虎榜、换手、涨跌停、行业热度；
2. **"重大减持"否决命中多，规则暂不改**：90 日内单个股东单次减持 ≥ 1% 流通股（阈值沿用旁路 E09）。Judge 统计全部 329 个决策日：
   研究池内平均每天 **7.6%**（最低 1.6%、最高 13.9%；按年 2021 10.6%、2022 9.9%、2023 8.4%、2024 3.1%、2025 6.9%、2026 7.0%）；
   2026-10-23 的 223 条减持证据涉及 158 只，单次比例中位 1.33%、68% 在 2% 以下，股东多为有限合伙 / 投资基金（PE 的常规退出）。
   把这些当"否决"会稀释真正的风险信号，并把研究池砍掉 8–16%（任一否决）。候选方案（**都没有实施**；改规则要换 rule_version 并在 A5 之前预登记，由主控决定）：
   ① 只对控股股东 / 实际控制人 / 董监高的减持否决（`stk_holdertrade.holder_type` 的 G = 高管、P = 个人可直接用；C = 公司里要区分控股股东与财务投资者，
     需要用前十大股东 `top10_floatholders` 或 `stk_managers` 匹配股东名）；② 改为 90 日累计 ≥ 3% 流通股；③ 单次 ≥ 1% 且是第一大股东；
   ④ 保留现规则但降级为"风险提示"（不否决），只把 ①–③ 命中的作为否决。A5 需要知道：按现规则，否决会去掉研究池的 8–16%；
3. **方向是约定，不是证据**：短期动量在 A 股常见反转、股东户数减少的含义有争议、两融增加既是情绪也是拥挤；这里一律按"常规解读"给方向，
   有没有预测力、正负号对不对，由 A5 预登记评估，维度分不能当成"看多 / 看空"信号；
4. **四维合成只是等权占位**；没有按态势调权（A5）；
5. 消息维的公告类型来自标题分类器 + 关键词预筛：预筛有约 0.5% 的召回损失（data_availability.md §4）；"利好 / 利空"按类型划分，不看公告正文；
6. 公告缓存不完整时，公告类特征与立案 / 退市风险否决记为空、否决列入 `veto_unknown`（不当作 0 / 未命中）。v1 的 2021-01-06、01-08 就是这样
   （立案回看 365 天，缓存当时从 2020-01-01 开始）；v2 把缓存补到 2019-12-01 后已全部完整；
7. 估值三年分位在 2021 年只有约 2 年历史；态势的波动分位在 2021-12 之前窗口不满 3 年（2019-07-30 之前为热身期）；
8. 态势 v2 在 2024–2026 的核对不是严格样本外（§6 变更记录）；"退潮修复"在 2024-02 下旬有一半天数被最短持续天数压在"高波防御"；
9. 行业热度、行业内分位都只在研究池内部计算，研究池以外的股票（`features_for` 额外请求）相对研究池同行排名；接口只读已落盘的研究池结果，不即时计算额外股票；
10. 业绩预告"超预期"没有一致预期数据，只能用预告增速水平；
11. 每日增量（`build_pillars.py --as-of`）要求当天的研究池已存在（每日运行的 F2），并会先给当天的新公告分类（CPU，几十秒）；还没有接入每日流程（D3 由主控负责）；
12. **lake_pit 是 2026-10-22 一次性拉取的**：之后的新报告从 lake 补（首次披露版），但 2026-10-22 之后才公布的**更正**不会进来（lake 把它挂在原始日下，
    按规则不用）——不会前视，只是更正信息缺失；长期运行需要每日增量更新 lake_pit（带 f_ann_date），见 data_availability.md §6；
    另外，补进来的行是"拉取那天的 lake 快照"：以后用更新过的 lake 重跑同一天，可能拿到事后更正的数值（清单里记了输入文件的 sha256，可以核对）；
13. lake_pit 里有些报告期只剩更正后的版本（原始版本已被 Tushare 接口替换，例如 300182.SZ 2020 年报），这些期要到更正公布后才算"可得"：
    偏保守（信息晚到、`f_roe_ttm` 覆盖 97–99%），不是前视。
