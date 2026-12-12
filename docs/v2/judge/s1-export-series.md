<!-- 代录说明：本文件由主控从 外援产出/QuantMind手机App_Judge_S1图表序列_20261116.md 原样代录（2026-12-12）。结论：复核（1cf3244）通过；P3-S/T/U 修于 366ed04（增补 H），合并前为 28.13 改于 4952831（增补 I）；P2-4 的白名单在本合并提交按 D1 28.16 补齐。增补 H、I 和 28.16 由最后一轮统一 Judge 复核。 -->

# QuantMind 手机 App · Judge S1 图表序列复核（2026-11-16）

- 对象：分支 `v2/export-series`，c4bbe4c（预登记）+ 9b064bb（series.py、测试、契约文档），基线 integration df2ff1b
- Judge 工作树：`~/c3_scratch/judge_s1/wt/{head,base,mut,merge}`（都是 detached，没有建分支）；开发者工作树只用 stat 和 git log 读过，没有改动
- 探针和日志：`~/c3_scratch/judge_s1/`（probe_real.py、probe_stock.py、probe_hit.py、mutate.py、regress.sh、run_all.sh、probe_out_*.txt）

## 结论：通过（最终，2026-11-16 06:13）

没有 P0–P2 阻塞项。8 项要求全部由我自己复核：数值正确性、真实数据只读试跑、隐私、契约、不越界、回归、预登记、变异。
- 回归：与 df2ff1b 相比没有新增失败。
- 变异：26 个里 23 个让测试变红。
- 有 3 个没变红：J06、J23 是事先预计的，J16 是意外的。
  - 重判 J16：它暴露的是合成数据测试分辨力不够，代码本身没有错。真实数据上，基准线和我按收盘价独立算的结果逐点相等（最大差 0），证明代码用的确实是收盘价。所以记为 P3，不影响“通过”。
- 三个存活变异都列在 P3-4。

## 八、变异（26 个，经 heavy_run，06:13 完成；复现：`cd ~/c3_scratch/judge_s1/wt/mut && python ../../mutate.py [J编号]`）

每个变异都只改 series.py，跑 test_mobile_export_series.py（带 -x），跑完用 `git checkout` 还原。

| 编号 | 变异 | 结果 | 拦下它的测试 |
|---|---|---|---|
| J01 | 回撤在抽点之后才算 | 变红 | test_long_history_is_capped_at_260_points_and_drawdown_comes_from_the_full_series |
| J02 | 抽点时丢掉第一天 | 变红 | 同上 |
| J03 | 对账容差放宽到 1e-3 | 变红 | test_paper_series_is_withheld…[summary_account] |
| J04 | matured 晚一天到期 | 变红 | test_progress_counts_weekly_points…[2026-11-11-5-1] |
| J05 | due 早一天 | 变红 | test_progress_look_dates_and_the_end_of_the_calendar |
| J06 | next_look 的比较从 `>` 改成 `>=` | **没变红（预计会这样）** | — |
| J07 | 标记不查 status=ok | 变红 | test_stock_marks_come_only_from_ok_freeze_events… |
| J08 | 标记算进否决段 | 变红 | 同上 |
| J09 | 个股用未复权收盘 | 变红 | test_stock_prices_are_percent_change…adjusted_closes |
| J10 | 行情不在数据日截断 | 变红 | 同上 |
| J11 | complete 恒为真 | 变红 | test_stock_prices_stop_at_the_data_day… |
| J12 | 窗口取 61 天 | 变红 | test_stock_prices_are_percent_change… |
| J13 | 只核对账户、不核对对照 | 变红 | test_paper_series_is_withheld…[summary_control] |
| J14 | 去掉 meta.as_of 的检查 | 变红 | test_paper_series_is_withheld…[ledger_older] |
| J15 | 起始规模写进导出 | 变红 | test_no_money_figure_from_the_paper_ledger_leaves_the_process |
| J16 | 基准用开盘价代替收盘价 | **没变红（意外）** | — |
| J17 | 净值范围放宽到 1e12 | 变红 | test_range_guard_refuses_anything_that_is_not_a_ratio |
| J18 | 起点当天 elapsed 算成 0 | 变红 | test_progress_counts…[2026-10-14-1-0] |
| J19 | 原因文字不过隐私闸 | 变红 | test_every_fixed_note_and_the_new_blocks_pass_the_privacy_gate |
| J20 | 去掉块自检 | 变红 | test_a_block_that_fails_the_gate_is_dropped… |
| J21 | attach 去掉兜底的 try | 变红 | test_any_error_in_one_block…[_paper] |
| J22 | 逐只兜底只接 ZeroDivisionError | 变红 | test_any_error_in_one_block…[stock_prices] |
| J23 | 去掉“日序列末日等于数据日”的检查 | **没变红（预计会这样）** | — |
| J24 | 标记窗口没有下界 | 变红 | test_stock_marks_come_only_from_ok_freeze_events… |
| J25 | 回撤用取整后的净值算 | 变红 | test_paper_series_is_a_normalised_index_starting_at_one |
| J26 | 涨跌幅相对最后一天算 | 变红 | test_stock_prices_are_percent_change… |

结束时 `wt/mut` 的 `git status --porcelain` 是空的。四个 Judge 工作树（head 9b064bb、base df2ff1b、merge e16f202、mut 9b064bb）都已用 `git clean -fdX` 清掉测试产生的被忽略文件（.coverage、htmlcov、logs、__pycache__），之后 `git status --porcelain --ignored` 全部为空。

## 一、数值正确性（读代码，并在真实数据上逐点核对）

| 项 | 结果 |
|---|---|
| 归一化：起点 1.0000，四位小数 | 真实账本三档 `account[0]=control[0]=1.0`。账本第一天 10-28 没有成交，首笔成交在 10-29。导出的净值和我独立算的 equity/aum 四舍五入后逐点一致，最大差 0 |
| 回撤先在完整日序列上算再抽点 | 代码第 156 行先算，第 162 行才抽点。真实数据 13 天没有触发抽点；三档 `min(dd_pct)` 和 paper_summary 里的 `account_max_dd×100`、`control_max_dd×100` 两位小数完全相等 |
| 抽点：上限 260 点，首尾都在 | `sample_indices` 读过；测试参数覆盖 n=1…67601。抽点后序列里不一定有回撤最深的那一天，见 P3-2 |
| 末点与 account_ret、control_ret 一致（容差 1e-6），不一致就不给序列 | 真实数据三档差值都是 0.0e+00；对不上时 `series=null` 加原因，测试覆盖了 summary_account、summary_control、meta_base_wrong |
| 对照账户的现算 | 我**不调用 paper_control**，自己重写了资金流镜像（开盘换指数，佣金加最低佣金加 5bp），三档逐日与导出一致（最大差 0）。末点与真实 paper_control.json 的 control_ret 差 0.00e+00。integration 检出里的 formal.yaml、paper_control.py 与工作树逐字节相同 |
| 个股：复权价、停牌没有点、complete | 真实 lake 数据日 2026-11-12 共 11 只票全部比对（`probe_stock.py`）：我用 pyarrow dataset 的 `filters` 读，日历取 000300.SH 的指数日期，和导出用的读法、日历都不同。11 只的 dates、pct 全部逐点相等，其中 6 只窗口内有除权（复权因子变过），不复权算出来会不一样，证明导出用的是复权价。按要求挑的 3 只：000807.SZ、002841.SZ、300493.SZ（都有除权）。这 11 只窗口内都没有停牌，停牌的情形只有合成测试覆盖。`complete` 等于“最后一点是不是数据日” |
| 入选日 marks 只取 status=ok | 链上有 12 条 status=missing 的冻结事件；11 只票的 marks 和我独立按“ok、三段、窗口内”过滤的结果全部相等 |
| 进度的日历算术 | 我在真实日历上独立数网格（first_as_of 起每 5 个交易日一个点，h_td 后到期）：ENS20 elapsed=5、matured=1，due 依次是 2027-03-04、2027-06-29、2027-10-29、null；ENS63 elapsed=5、matured=0，看点在第 52、104 期，due 都是 null。与导出完全一致，也与 M1 预登记第 8 节的表一致。网格和 `f8_books.extended_grid` 的同相位延伸是同一种取法 |

## 二、真实数据只读试跑

- 用 `run_export`（build_trees 加 publish）跑了两天：数据日 2026-11-13（有纸面序列，没有当天的冻结段）和 2026-11-12（有 11 只个股，纸面序列按设计不给）。输出写在 `~/c3_scratch/judge_s1/out/snap`，加了 allow_root；gw_state 指向一个空目录。
- 审计钩子：凡是写到输出目录之外的、碰到 `.local/share/quantmind` 的，一律直接抛错。结果：写到外面 0 次；碰个人目录 0 次；生产账本、决策账本、paper_control 目录的 mtime 和大小前后没有变化；`~/qm_app` 不存在，也没有被创建。
- 11-13 的三档末点与真实 paper_summary 一致：paper_a −4.5826%、paper_b −9.0055%、paper_c −6.8877%，序列末点四舍五入后是 −4.58%、−9.01%、−6.89%。对照序列给出来了，没有被判成“对不上”。
- 11-12：纸面序列给不出，原因写的是“纸面账本停在 2026-11-13，不是 2026-11-12，不给净值序列”，符合设计。11 只个股的 prices 全部给出。
- 体积：纸面序列块 2.6 KB（13 天）；每只票的 prices 1.7–1.9 KB；进度两行合计不到 1.5 KB。series.attach 用时 0.03–0.6 秒；导出进程峰值内存 270 MB。
- **注意**：开发者自述没有在真实账本上核对对照账户（事后改动 3），这一项由本次补上了，结果一致。

## 三、隐私

- 金丝雀（我自己做的）：把真实账本三档的 aum、paper_control 的 aum 和 control_fees，以及 daily、trades、positions、round_trips、actions、rejects 里所有绝对值 ≥1000 的数，按整数、两位小数、一位小数、千分位、repr 五种写法，生成 21563 个 token，在导出的全部文件里按“完整数字”搜索（先去掉 ≥16 位的十六进制串）。
  - 11-13（含纸面序列）：**0 处命中**。
  - 11-12：1 处命中，在 `research/manifest.json` 的 `bytes` 字段：某个文件的字节数恰好等于持仓表 unrealized 列里的一个五位数，是巧合，和 S1 无关。另外 `gross` 出现在候选卡的文字和四维特征名里（比如毛利率特征），是 B5 原有的内容，不是 S1 带出来的。
- 导出里没有起始规模、股数、价位：prices 只有 pct（相对窗口第一天），没有 close 或 adj 字段；pct 和收盘价重合的只有 300493.SZ 一处，是巧合。
- 范围检查有效：LEVEL 0.01–100、DRAWDOWN −100–0、PCT −99.99–5000、COUNT 是整数。金额（≥1e5）过不了 LEVEL，测试和变异 J17 都覆盖到。
- note 文字过闸：`_note` 会把每句原因再过一遍 `find_violation`，测试覆盖了。
- 裸数字不查的风险评估：这三块的数都是比值、百分比或期数，来源是模拟账户和公开行情；归一化漏做时，生产者端的范围检查加上末点对账两道都会拦，属于低风险。**不需要像 C12 那样升级成阻塞项**，建议见 P3-1。

## 四、契约

- `D:\qm_mobile\mobile\src\contract\validate.ts`（v2/app-client f90d8e4）：`vPaperSummary` 和 `paperTier` 是 obj，`vScoreboard` 和 rows 的每一行是 obj，`vStockDoc` 是 obj，其中 `prices: anyValue`、`prices_note: nullable(str)`。`exact` 只用在持仓比例版和金额版。旧客户端不会整份拒收。
- 旧客户端在 `StockDetail.tsx:218` 的“走势”小标题下会原样显示 `prices_note`，显示出来是“相对窗口第一天的涨跌幅（%），按复权因子调整过；不给价位”，而下面没有图，读起来像一张图的说明却没有图。见 P3-3。

## 五、不越界

- series.attach 期间打开的文件（审计钩子记录）：formal.yaml、M1_constants.json、index_daily.parquet、三档的 meta、daily、trades，以及当天的 paper_control.json。没有分数、标签、F3、前瞻产物，没有读链（链在 make_ctx 里读）。lake 的 daily 和 adj_factor 走 pyarrow 的 C++ 读，钩子看不到，但代码里只读这两张表。
- 没有计算 ENS 的 20d、63d 前瞻标签：progress() 只做日历算术。
- 冻结文件：`git diff --name-only df2ff1b 9b064bb` 只有 6 个文件，没有 nav_engine、wf_costs、sim_account、T-030 builders，也没有 paper_control.py、privacy.py、whitelist.py。

## 六、回归（等待中）与合并试算（已完成）

- **回归（05:51 完成，heavy_run 跑的）**：测试范围是 test_mobile_export、gateway、holdings、deploy、decision_views 这五个文件，head 另外加跑 series。
  - head：407 passed、2 skipped（真实 lake 的两条默认跳过）。
  - df2ff1b：313 passed。
  - head 和 df2ff1b 的失败名单逐条对比：两边都是空的，没有新增失败，也没有原来就有的失败。
  - S1 合并 export-d9 的试合并树：300 passed、2 skipped。
  - 开发者那两条真实 lake 的测试（`QM_SERIES_REAL_LAKE=1`）：2 passed。
  - 复现：`bash ~/c3_scratch/judge_s1/regress.sh`。
- `git merge-tree`：9b064bb 分别与 v2/export-d9、v2/app-amounts、v2/gw-d7-direct-tls 合并，都没有冲突。三支依次合并时，`mobile_gw/__main__.py` 有冲突，但这是 app-amounts 和 gw-d7 两支之间原有的冲突（不带 S1 直接合并这两支也冲突），与 S1 无关。export-d9 把 whitelist 的正则改成以 `\Z` 结尾、只认 [0-9]，series 用到的 wl.DATE_RE、TICKER_RE 只会更严，不受影响。S1 加 d9 的合并树上的测试也在后台回归里（merge_d9）。

## 七、预登记

- c4bbe4c（00:44:34）只有这一份文档；9b064bb（01:06:35）。开发者工作树里 series.py 的创建时间是 00:54:58，测试文件是 00:56:06，都晚于预登记的提交。
- 9b064bb 对预登记文件的 diff：只把占位行“（写代码时发现要改的记在这里。）”换成 6 条事后改动，正文一个字都没改。正文本来就规定改动“记在文末，不改上面的正文”。**判为合规**（唯一删掉的是占位行，不算删内容）。
- 6 条的内容：1、2 是披露过的实现偏差；3 坦白没有做到第 8 节承诺的“真实账本核对”，本次已补上并一致；4 是测试开关；5 和 6 是测试方法。都属于如实记录，没有回头改目标或口径。

## 阻塞项（P0–P2）

无（最终）。

## 建议（P3）

- **P3-1 数值边界断言**（对应 C12 的问题）：在测试里加一条只看导出结果的断言，不依赖生产者端的 `_nums`：`series` 里所有净值在 0.01–100，回撤 ≤0，`account[0]==control[0]==benchmark[0]==1.0`，`pct[0]==0.0`。客户端以后画图时，用 `between` 加 `exact` 校验这三块（参照 vDriver 的写法）。
  - 复现：看 `privacy.find_violation({"x":[123456.78]})` 返回 None。
- **P3-2 抽点后回撤最深的那天可能不在图上**：超过 260 天以后，`min(account_dd_pct)` 可能比旁边的 `account_max_dd` 浅。建议抽点时额外保留回撤最深的下标。
  - 复现：600 天的合成账本把最低点放在一个不会被抽到的下标上（例如 597），比较 min(dd) 和 max_dd。
- **P3-3 基准线和旁边的“满仓沪深 300”数字口径不同**：benchmark 是从起点日收盘算、不扣费；paper_summary 里的 `full_hs300_ret` 是从首笔成交日开盘全仓买入、扣费后算的。真实 11-13：基准末点 −1.65%，full_hs300_ret −1.5261%，差 0.12 个百分点，而且两者名字里都带“满仓”。建议二选一：改名（比如叫“沪深 300 指数，起点归一”），或者把 benchmark 改成和 full_hs300_ret 同一口径并加末点对账。同时在契约文档第 8 节写明“基准线末点不等于 full_hs300_ret”。
  - 复现：`probe_out_1113.txt` 的 benchmark 那一行。
- **P3-4 三个没变红的变异（测试缺口，代码没有错）**：
  - J06：next_look 的比较从 `>` 改成 `>=`。matured 恰好等于某个看点的期数时会给错看点，测试没有覆盖这个边界。
  - J23：去掉“日序列末日等于数据日”的检查。meta.as_of 等于数据日、但 daily 停在更早一天的情形没有测试。
  - J16：基准用开盘价也照样通过。原因是合成指数的开盘价恒等于收盘价减 3，两条归一化曲线的差小于 1e-4，四位小数分不出来。
  - 建议补测试：
    - 一条 matured 等于 16 时 next_look 是 K=8；
    - 一个账本 daily 少最后一天、meta 照旧的场景；
    - 合成指数的开盘价和收盘价拉开差距（例如开盘 = 收盘 × 0.97）。
  - 复现：`python mutate.py J06 J16 J23`。
- **P3-5 旧客户端的走势说明**：`prices` 不为空时，旧客户端只显示 PRICES_NOTE，没有图。建议客户端尽快跟进，或者在说明里加一句“新版手机显示走势图”。另外，build.py 里的 `NO_PRICES` 说的是“导出不读行情文件”，现在已经不对了（被跳过的票会保留这句），建议改掉。
- **P3-6 小的一致性问题**：`TIER_KEY_RE` 用的是 `$`，export-d9 已经统一改成 `\Z`，合并后建议跟着改。目前不可利用：带换行的键名对应的路径不存在，会走“没有纸面账本”的分支。
- **P3-7 过程问题（供主控参考）**：开发者工作树里的 pyc 时间显示，00:53 和 00:57 跑过 test_mobile_export、gateway、holdings 等回归测试；lake 的 adj_factor.parquet 在 00:42 被读过（atime）。这些都在 00:30–05:00 时段内，而且没有走 heavy_run（capped 日志里没有对应记录）。另外 9b064bb 在 22 分钟内完成，开发者自述的“30 个变异”无法核实，所以以本次自己做的 J01–J26 为准。

## 清理状态

四个 Judge 工作树的 `git status --porcelain --ignored` 都是空的，变异已全部还原。所有工作树都是 detached；merge 指向 e16f202，是用 commit-tree 生成的试合并提交，不挂在任何分支上。没有建分支，没有用 stash，没有 push，没有动 crontab、export.enabled 和生产目录。试跑的快照留在 `~/c3_scratch/judge_s1/out`，这是临时目录，可以直接删。

---

## 复核（682bf7f）

- 对象：d2af4ef（预登记增补 A）和 682bf7f（P3 修复），父提交依次是 9b064bb → d2af4ef → 682bf7f。Judge 工作树 `~/c3_scratch/judge_s1/wt/fix` 和 `wt/fixmut`，都是 detached 的 682bf7f。
- 我这一轮的运行时间（悉尼时间）：
  - 真实数据试跑 10:15，合成长账本 10:17，这两项都是轻任务，直接跑；
  - 回归 10:16–10:22，heavy_run 单元 qm-js2_regress；
  - 变异 10:22–10:54，heavy_run 单元 qm-js2_mutate。
  - 全部在 11:15 之前跑完。编排脚本 `run_fix.sh` 规定 10:50 之后不再开新任务。

### 结论：通过

没有 P0–P2。主控要求核实的 5 项都成立。新发现 2 个 P3，见文末。

### 1. 真实纸面账本和 lake 只读试跑（`probe_fix.py`，输出 `~/c3_scratch/judge_s1/out2`，结果 `probe_fix_out.txt`）

- run_export 数据日 2026-11-13：11 ok、5 missing（当天没有冻结段，和第一轮一样），blocked 为空。序列给出来了，`series_note` 是正常说明，没有被判成“对不上”。三项新对账都通过：账户回撤、对照回撤、full_index。
- 逐档对账：

| 档 | full_index 末点−1 | full_hs300_ret | 我独立算的末点−1 | 逐点相等 | min(account_dd_pct) / account_max_dd×100 | min(control_dd_pct) / control_max_dd×100 |
|---|---|---|---|---|---|---|
| paper_a | −1.53% | −1.5261% | −1.526086%（差 0） | 是 | −7.83 / −7.8276 | −1.15 / −1.1481 |
| paper_b | −1.53% | −1.5261% | −1.526086%（差 0） | 是 | −15.79 / −15.7934 | −2.12 / −2.1232 |
| paper_c | −1.53% | −1.5261% | −1.526086%（差 0） | 是 | −14.90 / −14.8970 | −2.29 / −2.2855 |

- “我独立算的”是指：不调用 series.py 和 paper_control.py，按首笔成交日 10-29 开盘全部买入，扣佣金（有最低佣金）和 5 bp 滑点，之后跟着每天收盘走。三档费率都是 7.5 bp，所以三档末点相同。
- 三档首笔成交日之前都是 1.0；`extra_points=0`；13 个点。
- 金额金丝雀：4969 个搜索串（起始规模，以及 daily、trades、positions 里绝对值 ≥1 万的数），整数命中 0 处。
- 写到输出目录以外 0 次，碰个人目录 0 次，生产文件前后没有变化，`~/qm_app` 不存在。

### 2. 合成的长账本（`synth_long.py`，用测试文件里的造数函数，但账户净值是带种子的随机游走，最深点不是指定的）

| 天数 | n_points | sampled_every | extra_points | 结构检查 | 图上回撤最小值 = max_dd，full_index 末点 = full_hs300_ret | 每档账户最深那天在图上 |
|---|---|---|---|---|---|---|
| 261 | 134 | 2 | 3 | 通过 | 是 | 是（3 天里有 1 天碰巧在网格上） |
| 300 | 153 | 2 | 2 | 通过 | 是 | 是 |
| 600 | 205 | 3 | 4 | 通过 | 是 | 是（3 天都不在网格上，全靠额外保留） |
| 777 | 199 | 4 | 4 | 通过 | 是 | 是 |
| 960 | 245 | 4 | 4 | 通过 | 是 | 是 |

- 结构检查包括：总点数 ≤260、首尾都在、日期升序不重复。
- 测试文件里另有两条：600 天、6 个指定的最深点；519 天、等间隔已经抽满 260 个的边界。两条都过了，变异 K03、K04、K05、K16 也是被它们拦下的。

### 3. 变异（`mutate2.py`，42 个，结果 `logs_mutate_fix.txt`）

- **第一轮的 26 个全部重做，26 个都变红。** 第一轮没变红的 J06、J16、J23 这次分别被下面三条测试拦下：
  - J06：`test_next_look_is_strictly_after_the_matured_count`
  - J16（改成“满仓线用开盘价”）：`test_paper_series_is_a_normalised_index_starting_at_one`
  - J23：`test_paper_series_is_withheld…[daily_older]`
- **新增 16 个（K01–K16），15 个变红，1 个没变红。**

| 编号 | 变异 | 结果 |
|---|---|---|
| K01 | 去掉 check_block 调用 | 变红 |
| K02 | check_block 不查第一个数 | 变红 |
| K03 | 抽点不保留最深那天 | 变红 |
| K04 | 等间隔预算不给额外的点让出位置（按 260 抽） | 变红 |
| K05 | 最深点误取 argmax | 变红 |
| K06 | 去掉回撤对账 | 变红 |
| K07 | 只对账账户回撤、不对账对照 | 变红 |
| K08 | 满仓线不扣费 | 变红 |
| K09 | 满仓线从账本第一天收盘起算（旧口径） | 变红 |
| K10 | 去掉满仓线对账 | 变红 |
| K11 | 首笔成交日之前不是 1 | 变红 |
| K12 | TIER_KEY_RE 改回 `$` | 变红 |
| K13 | check_block 不查 matured ≤ elapsed | 变红 |
| K14 | check_block 不查个股 pct 范围 | 变红 |
| **K15** | **check_block 不查日期升序、不重复** | **没变红**，见 P3-A |
| K16 | extra_points 恒为 0 | 变红 |

- 每个变异之后都还原，结束时 `wt/fixmut` 的 `git status` 是空的。
- 复现：`cd ~/c3_scratch/judge_s1/wt/fixmut && python ../../mutate2.py [编号前缀]`。

### 4. 回归（经 heavy_run，`logs_regress_fix.txt`）

- 682bf7f 跑了 test_mobile_export、gateway、holdings、deploy、decision_views、series：453 passed、2 skipped，失败名单为空。
- df2ff1b（第一轮同一提交）：313 passed，失败名单为空。逐条比对，**没有新增失败**。
- 真实 lake 的两条测试（`QM_SERIES_REAL_LAKE=1`）：2 passed。
- 改动范围：`git diff --name-only df2ff1b 682bf7f` 只有 S1 的 6 个文件。build.py 相对 9b064bb 只改了 `NO_PRICES` 一行。没有冻结文件，也没有 privacy.py、whitelist.py、paper_control.py。

### 5. 开发者这一轮是否走 heavy_run、是否避开了禁跑时段

- systemd 日志和 capped 日志显示，开发者用了两个 heavy_run 单元：
  - `qm-ser_s1a`：05:57:49 启动，06:17:06 第二次启动，06:17:29 结束；
  - `qm-ser_s1b`：06:19:46 到 06:38:41，跑了回归和 48 个变异，耗 CPU 24 分钟。
  - 两个单元都在 05:00 之后、11:15 之前。
- 开发者工作树里 01:10 之后编译的 .pyc 只有三处时间点：06:17:09、06:19:50、06:38:23，和上面两个单元对得上，没有其他时间点。
  - 局限：.pyc 只在源码变过时才重新编译，所以这只能说明没有找到 heavy_run 之外的运行，不能完全排除。
- 增补 A 的 A7 如实写了第一轮的违规，A6 写明以后只走 heavy_run。
- 预登记：
  - d2af4ef（05:29）对预登记文件纯增加 57 行，早于代码提交 682bf7f（10:13）；
  - 682bf7f 对预登记只增加 A8 的 7 行；
  - 正文、第一轮的事后改动都没有动。**合规。**

### 新的 P3（不阻塞）

- **P3-A K15 没变红：日期升序、不重复的检查没有测试拦。**
  - check_block 的 `_date_list` 确实查升序，增补 A1 也写了这一条，但 `test_check_block_refuses_malformed_blocks` 的用例里没有乱序或重复日期。
  - 建议补两条：series 的 dates 交换相邻两天；prices 的 dates 有一天重复。
  - 复现：`python mutate2.py K15`。
- **P3-B 账本第一天就有成交时，整块序列会消失，而且原因写错。**
  - check_block 要求 account、control、full_index 的第一个数恰好是 1.0。如果哪天账本第一天就成交（有费用），净值第一点会小于 1，整块序列会被拒。
  - 被拒时的原因写的是“序列里有数不在允许的范围里”，并不是实际原因。
  - 现在的三档账本第一天都没有成交，触发不了。建议对这种情形给一句专门的原因，或者在预登记里写明这个前提。
  - 复现：合成账本里把首笔成交放在第一天，并让 `FACTORS[0] < 1`。
- **P3-C 刚超过 260 天时，点数会掉到一半左右（从第一轮继承）。**
  - 261 天只画 134 个点（步长从 1 跳到 2），而 260 天能画 260 个点。
  - 不影响正确性；如果要更平滑，可以让等间隔部分用满 254 个点的预算（例如按下标线性取整），而不是用整数步长。

### 清理

- 六个 Judge 工作树都用 `git clean -fdX` 清过。head、base、mut 是 9b064bb / df2ff1b / 9b064bb，merge 是 e16f202，fix 和 fixmut 是 682bf7f。`git status --porcelain --ignored` 全部为空。
- 没有建分支，没有用 stash，没有 push，没有部署，没有动 crontab、export.enabled、生产目录和开发者工作树。
- `~/c3_scratch/judge_s1/out` 和 `~/c3_scratch/judge_s1/out2` 是试跑的临时输出，可以直接删。

---

## 复核（da5416c）

- 对象：6a1e482（预登记增补 B）和 da5416c（P3-A、P3-B、P3-C 的代码、测试、契约文档，以及增补 B5）。父提交依次是 682bf7f → 6a1e482 → da5416c。
- Judge 工作树：`~/c3_scratch/judge_s1/wt/r3` 和 `wt/r3mut`，都是 detached 的 da5416c。试合并用的 `wt/r3merge` 已经删掉。
- 我这一轮的运行时间（悉尼时间）：
  - 轻任务直接跑：下标穷举、合成账本、真实数据只读试跑，17:39 一分钟内跑完；
  - 回归：heavy_run 单元 qm-js3_regress，17:40 排队，18:37–18:40 运行；
  - 变异：qm-js3_mutate，18:40–18:52；
  - 合并后的测试：qm-js3_merge，18:53 排队，19:07–19:08 运行。
  - 全部在 00:30 之前结束，编排脚本规定 23:30 之后不再开新任务。

### 结论：通过

没有 P0–P2。P3-A、P3-B、P3-C 三条都已关闭。新发现 5 条 P3，都不阻塞，见文末。

### 1. 改动范围和预登记

- `git diff --name-only 682bf7f da5416c` 只有 4 个文件：契约文档、预登记、series.py、series 的测试。没有超出 P3 范围的改动。
- `build.py` 与 682bf7f 逐字节相同。相对 df2ff1b 仍然只有 S1 的 6 个文件，没有冻结文件，也没有 privacy.py、whitelist.py、paper_control.py。
- 预登记只追加：
  - 6a1e482 对预登记纯增加 32 行，删除 0 行，只动这一个文件；
  - da5416c 对预登记纯增加 6 行（B5），删除 0 行；
  - 682bf7f 版本的预登记是 da5416c 版本的逐字节前缀。
- 提交顺序：6a1e482 在 10:56:48，da5416c 在 17:33:44，reflog 的时间一致。预登记先于代码**提交**成立。
- 代码是不是在预登记之后才**写**的，无法确认，见 P3-H。
- 开发者的重测试都走了 heavy_run，也避开了禁跑时段：
  - 单元 `qm-ser_s1c` 在 systemd 日志里有两次：12:55:27–12:55:50，17:12:02–17:33:21；
  - 开发者工作树里 10:13 之后编译的 .pyc 只有 17:12:05 和 17:32:59 两个时间点，和第二次运行对得上；
  - 局限和上一轮一样：.pyc 只在源码变过时才重编，只能说明没有找到 heavy_run 之外的运行。

### 2. P3-A：日期升序、不重复的测试

- 新增 4 个坏例子（纸面序列和个股走势各两个：中间两天对调、中间一天重复，首尾不变），以及一条直接测 `_date_list` 的用例。
- 我复现的两个变异都变红：Q05（不查升序）5 条变红，Q06（允许重复）3 条变红。上一轮没变红的 K15 就是 Q05。
- **关闭。**

### 3. P3-B：账本第一天就有成交

**取舍合理，符合“缺就是缺”。**

- 开发者选“给专门原因、不给序列”，没有选“起点取成交前的状态”。我认同这个选择：
  - 另一种做法要在账本的日序列之前造一个不存在的日期放一个 1.0000 的点，这正是导出规矩禁止的造数据点；
  - `account_max_dd`、`control_max_dd` 从第一天收盘起算，造出来的起点会让回撤带和汇总数对不上；
  - “首点恰为 1.0000”这条成品检查得以保留，变异 N02 仍然变红。
- 现在的真实账本不受影响：数据日 2026-11-13 的只读试跑里序列照常给出，说明文字是正常的那一句，三档首点都是 1.0，末点和回撤对账全部通过（`r3_real.py`，只输出真假，不输出数值）。
- 合成账本上的 7 种情形（`r3_synth.py` 末尾）全部符合预期：

| 情形 | 序列 | 原因 |
|---|---|---|
| 只有最后一档第一天买入 | 不给 | 第一天就有成交 |
| 只有第一档第一天卖出 | 不给 | 第一天就有成交 |
| 第一天买卖相抵，净额为零 | 不给 | 第一天就有成交 |
| 第二天才成交 | 给 | 正常说明 |
| 第一天净值比起始规模高 2e-9 | 不给 | 第一天的净值不等于起始规模 |
| 第一天净值比起始规模高 2e-10 | 给 | 正常说明 |
| 第一天净值是 0.95 | 不给 | 第一天的净值不等于起始规模 |

- 这 7 种情形下 paper_summary 的状态都是 ok，三档汇总数都在，blocked 为空，宿主文件不受连累。
- 附带变化属实：起始规模读错时，原因从“最后一点和汇总数对不上”变成“第一天的净值不等于起始规模”。新的原因更贴近实际，序列照旧不给。
- 变异 Q03、Q04、X06（比较改成严格早于）、X07（容差放宽到 1e-2）全部变红。
- **关闭。** 原因文字的口吻另列为 P3-D。

### 4. P3-C：超过 260 天时按预算均匀取点

**下标运算（`r3_idx.py`，18030 组参数，0 个不符）：**

- 范围：n 从 1 到 3000，另加 5000、67601、10 万、100 万、10 亿；预算取 254、260、258、256、2、3。
- 每组核对：点数等于预算、下标都是整数且在 0 到 n−1 之间、严格递增没有重复、首尾都在、相邻间隔只有两种相邻整数、`sampled_every` 等于实际最大间隔。
- n 不超过 10 万的，与我用分数独立写的公式逐点相等。
- 并入最多 6 个任意下标（含首尾和紧邻首尾的）后，总点数最少 254、最多 260，没有一次超出。

**边界长度的合成账本（`r3_synth.py`，33 个场景，全部通过）：**

| 天数 | 等间隔点数 | sampled_every | 各场景总点数 |
|---|---|---|---|
| 260 | 260（全给） | 1 | 260 |
| 261 | 254 | 2 | 254–260 |
| 262 | 254 | 2 | 254–260 |
| 520 | 254 | 3 | 255–260 |
| 1000 | 254 | 4 | 255–260 |

- 261 天给 254 个点以上，不再是 134 个。
- 场景包括：
  - 三档最深点都在最后一天，对照最深点在倒数第二天；
  - 最深点在第 2、3、4 天，紧邻首日且彼此相邻；
  - 一档单调上涨（最深点是第一天），另两档在倒数第二天和最后一天；
  - 三档最深点在中段连续三天，对照在第四天；
  - 6 个最深点互不相同且都不在网格上（总点数恰好 260）；
  - 两组带种子的随机游走。
- 每个场景的预期都不调用 `paper_series`：网格用分数算，最深的那天用普通循环在原始净值和重放出来的对照净值上找。
- 每个场景核对：日期恰好等于“网格并上最深的那几天”、严格升序、首尾都在、总点数不超过 260、净值和回撤逐点相等、回撤带最小值等于汇总数（两位小数完全相等）、`extra_points` 等于不在网格上的最深点个数、最终序列的最大间隔不超过 `sampled_every`。

**契约文档：**

- 第 3 节的字段表把 `sampled_every` 写成“等间隔那部分相邻两点最多隔几个交易日（1 = 没抽）”，写清楚了。
- 第 3 节和第 8 节都写了“要按 `dates` 画，不能按下标等距推日期”。
- 客户端仓库（`D:\qm_mobile\mobile\src`）里现在没有用到 `sampled_every` 和 `series_note`，含义变更没有兼容问题。
- **关闭。** 一处措辞小问题见 P3-G。

### 5. 回归（`logs_regress_r3.txt`）

| 提交 | 五个文件 | decision_views | 失败 |
|---|---|---|---|
| da5416c | 384 passed、2 skipped | 83 passed | 0 |
| 682bf7f | 370 passed、2 skipped | 83 passed | 0 |

- 开发者自述的“384 通过、2 跳过”属实，是这五个文件的数：test_mobile_export、series、gateway、holdings、deploy。
- 跳过的 2 条是真实 lake 的两条；打开 `QM_SERIES_REAL_LAKE=1` 后 2 passed。
- 用例名单逐条比对（da5416c 469 条，682bf7f 455 条）：
  - **消失的用例 0 条**；
  - 新增 14 条，全部是 P3 的测试：4 个坏例子、1 条 `_date_list`、4 条刚过上限的长度、2 条第一天的情形、3 个预算参数。
- 与 df2ff1b 的失败名单比：两边都是空的，没有新增失败。
- series 专属测试：154 passed、2 skipped。

### 6. 变异（`r3_mutate.py`，20 个，结果 `logs_mutate_r3.txt`）

**复现开发者的 10 个，全部变红**，变红的条数和开发者的结果文件逐个相同：

| 编号 | 变异 | 变红条数 |
|---|---|---|
| Q01 | 抽点改回整数步长 | 22 |
| Q02 | 均匀取点漏掉最后一天 | 25 |
| Q03 | 去掉第一天就有成交的检查 | 1 |
| Q04 | 去掉第一天净值等于起始规模的检查 | 2 |
| Q05 | 日期检查不查升序 | 5 |
| Q06 | 日期检查允许重复 | 3 |
| Q07 | 均匀取点用截断 | 16 |
| N04 | 抽点不保留最深的那天 | 6 |
| N06 | 等间隔那部分不让出位置 | 7 |
| M06 | 去掉 260 点上限 | 7 |

开发者的结果文件里是 55 个、55 个变红，我没有全部重跑，只核对了这 10 个。

**我自己的 10 个，8 个变红，2 个没变红：**

| 编号 | 变异 | 结果 |
|---|---|---|
| X01 | 并入最深点后不去重 | 变红（45 条） |
| X02 | 预算只让出一半位置，可超过 260 | 变红（7 条） |
| **X03** | **成品检查不查 260 上限** | **没变红**，见 P3-E |
| X04 | `sampled_every` 算成最小间隔 | 变红（23 条） |
| **X05** | **并列最深取最晚的一天** | **没变红**，见 P3-F |
| X06 | 第一天成交的比较改成严格早于 | 变红（1 条） |
| X07 | 第一天净值容差放宽到 1e-2 | 变红（1 条） |
| X08 | `extra_points` 数成最深点的个数 | 变红（2 条） |
| X09 | `sampled_every` 用旧公式 | 变红（4 条） |
| X10 | 恰好 260 天也抽点 | 变红（1 条） |

- 每个变异之后都还原，结束时 `wt/r3mut` 的 `git status` 是空的。
- 复现：`cd ~/c3_scratch/judge_s1/wt/r3mut && PYTHONPATH=$PWD python ../../r3_mutate.py [编号前缀]`。

### 7. 试合并（`logs_merge_r3.txt`）

- S1 单独合 `v2/export-d9`（5690f8b）：`git merge-tree` 没有冲突。
- S1 单独合 `v2/app-amounts`（1064f14）：没有冲突。
- 三支一起合（临时 detached 工作树里 `git merge --no-commit`）：有 1 处冲突，在 `docs/v2/prereg/D1_decision_ledger.md`。
  - 这是 export-d9 和 app-amounts 两支之间的冲突：不带 S1 直接合这两支，同一个文件同样冲突；
  - S1 没有改这个文件。详见 P3-I。
- 合并后的树上跑了 test_mobile_amounts、deploy、export、series、gateway、holdings、decision_views：**519 passed、2 skipped**，没有失败。冲突只在那份文档里，不影响代码和测试。
- 做完已 `git merge --abort`，临时工作树已删除，`git worktree list` 里没有 r3merge。没有产生提交。

### 新的 P3（不阻塞）

- **P3-D 两句新原因偏导出程序的口吻。**
  - 原文：“纸面账本第一天就有成交，净值序列的起点不是 1.0000，没有写出”；“纸面账本第一天的净值不等于起始规模，净值序列的起点不是 1.0000，没有写出”。
  - 前半句是人话，没有路径、字段名、异常名。后半句“序列的起点不是 1.0000，没有写出”是从导出程序的角度说的，用户读不出“所以这张图暂时不画”。
  - 契约文档第 8 节要求客户端把 `series_note` 原样显示，所以这句话就是用户看到的。
  - 建议改成例如“纸面账本开账当天就有成交，净值图的起点定不到 1，这张图暂时不画”。旧的几句原因也有“没有写出”，可以一起改。
  - 复现：`r3_synth_out.txt` 的 P3-B 部分。
- **P3-E X03 没变红：成品检查里的 260 上限没有测试拦。**
  - `check_block` 查 `n_points ≤ 260` 和日期个数 ≤ 260。现有的坏例子把 `n_points` 改成 261，但那一条先被“长度对不上”拦下。
  - 建议补一个 261 个点、各条线长度都一致的坏例子。
  - 复现：`python r3_mutate.py X03`。
- **P3-F X05 没变红：并列最深取最早的一天没有测试拦。**
  - 文档写了“并列最深取最早的一天”。取哪一天，图上的最小值都一样，所以不影响正确性，只是文档的这句话没有测试。
  - 建议补一条两天并列最深的用例，或者把文档这句话删掉。
  - 复现：`python r3_mutate.py X05`。
- **P3-G 契约文档第 8 节的一句提示不够准。**
  - “`sampled_every > 1` 时注明‘每 N−1 到 N 个交易日一个点’”：`(n−1)` 恰好被 253 整除时间隔全是 N；多留的最深点会让个别间隔更小。
  - 建议改成“最多每 N 个交易日一个点”。
  - 另外，253 是奇数，“半数进位”实际不会遇到恰好一半的情形，文档里可以不强调。
- **P3-H 过程：无法确认代码是在预登记之后才写的。**
  - 变异脚本 `ser_mut3.py` 的修改时间是 10:58:18，在预登记提交之后 90 秒，里面已经有最终代码的逐字原文（均匀取点那三行、两条第一天的检查）。
  - 所以实现在预登记提交前后就已经成形。提交顺序是对的，增补 B 的内容是设计取舍，不依赖数据结果，风险低。
  - 另外 B5 写的“12:37 第一次运行”，systemd 日志里单元是 12:55:27 才启动；12:37 是过闸排队的时间，两个时间都在 12:35 之后。
- **P3-I 供主控参考：export-d9 和 app-amounts 之间有文档冲突，与 S1 无关。**
  - 文件是 `docs/v2/prereg/D1_decision_ledger.md`，两支各自在文末追加了内容。
  - app-amounts 今天 17:37 又前进到 1064f14。合并时需要手工把两段追加的内容都留下。
  - 复现：`git merge-tree --write-tree --name-only v2/export-d9 v2/app-amounts`。

### 清理

- `wt/r3`、`wt/r3mut` 用 `git clean -fdX` 清过，`git status --porcelain --ignored` 为空，都是 detached 的 da5416c。`wt/r3merge` 已删除。
- 开发者工作树只读过：结束时仍在 `v2/export-series` 的 da5416c，`git status` 为空。
- 没有建分支，没有提交，没有 push，没有用 stash，没有动 crontab、生产工作树和 integration，没有杀进程。没有打开或列出个人目录。
- `~/c3_scratch/judge_s1/out3` 是真实数据试跑的临时输出，可以直接删。

## 复核（b24fde6）

- 对象：c167bdf（预登记增补 C）和 b24fde6（P3-D 到 P3-G 的代码、测试、契约文档，以及增补 C7）。父提交依次是 da5416c → c167bdf → b24fde6。
- 这一轮由两位 Judge 接力完成。前一位做了探针、真实数据只读试跑，并把回归和 10 个变异排进了 heavy_run（`jser4_c.sh` → 单元 qm-js4_all）。他额度用完时任务还在排队。我没有重跑，等它跑完后直接取结果（`r4_out.txt`）。我另外补了措辞探针、9 个变异和两次试合并。
- 工作树：`~/c3_scratch/judge_s1/wt/r4`、`r4mut`（前任的）和 `wt/r5`、`r5mut`（我的），都是 detached 的 b24fde6。试合并用的 `wt/r5merge` 已经删掉。
- 运行时间（悉尼时间），全部避开了 11:15–12:35 和 00:30–05:00：
  - 轻任务直接跑：前任的探针和真实数据试跑在 06:48，我的措辞探针在 07:11；
  - qm-js4_all（前任排的：回归、真实 lake 两条、10 个变异）：06:48 排队，07:22–07:27 运行；
  - qm-js5_all（我的：9 个变异、两次试合并）：07:13 排队，08:00–08:06 运行。内层脚本有时段闸，10:50 以后不开跑，11:00 以后不再开新的合并。

### 结论：有条件通过

没有 P0、P1。有 2 条 P2，都要在合并前改掉，改动都很小：

1. 新加的出错记录会原样显示到站长的手机上；
2. 和 `v2/export-d9` 合并后，有一条测试变红。

P3-D 到 P3-H 这五条都关闭了。另有 4 条新的 P3，不阻塞，见文末。

### 1. 改动范围和预登记

- `da5416c..b24fde6` 只动了 5 个文件：契约文档、预登记、`series.py`、`build.py`、series 的测试。
- `build.py` 只改了 `NO_PRICES` 这一行，和 C1 说的一致。
- 预登记只增不删：
  - c167bdf 只改预登记，加了 84 行，删了 0 行；
  - b24fde6 对预登记加了 11 行（C7），删了 0 行；
  - da5416c 版是 c167bdf 版的逐字节前缀，c167bdf 版又是 b24fde6 版的逐字节前缀。
- 时间都核对过：
  - reflog 记录 c167bdf 在 11-16 20:36:03 提交，b24fde6 在 11-17 06:45:30 提交；
  - 四个代码和文档文件，以及 `ser_mut4.py`，修改时间都是 20:39:25；
  - 20:36 之前 `~/c3_scratch` 里没有本轮的补丁或变异脚本。`ser_f1.sh` 只是提交预登记的命令。

### 2. P3-D：原因文字

我逐句读了 `series.py` 的 19 句原因、6 个常量（`BLOCKED`、`OUT_OF_RANGE`、`FALLBACK`、`PAPER_ERROR`、`PRICES_ERROR`、`PROGRESS_ERROR`）和 `build.py` 的 `NO_PRICES`。清单取自前任的 `r4_probe_out.txt`，我和源码对过。

- 每一句都是“发生了什么，这张图（或进度条）暂时不画”的结构，都以“暂时不画”结尾。
- 没有“写出”“序列”“整块”，没有异常类型名、路径、字段名、文件名。
- 对账不上的三句加了“为免误导”，用户能看懂为什么不画。
- 保留“导出前”的只有“数值检查”“隐私检查”两句。C1 说明了理由，我认可。
- 出别的错时，三块给用户看的只是固定的一句（`PAPER_ERROR`、`PRICES_ERROR`、`PROGRESS_ERROR`），不带类型名。
- 给用户的话里能拼进来的只有两样：
  - 日期：已经过 `DATE_RE` 检查，不合格时换成“别的日子”；
  - 数据日。
- 前任的探针：三块同时抛出带金丝雀的异常时，paper_summary、个股、scoreboard 三棵树里都没有类型名，也没有消息里的数字和路径。
- **关闭。** 我又发现两处不太准的说法，单列为 P3-J、P3-K，不影响关闭。

### 3. 出错记录写进 `ops/health.json`：会原样显示到站长手机上（P2-1）

**代码层面没有问题：**

- `_log_errors` 只拼三样东西：
  - `type(ex).__name__`；
  - 已经过 `TICKER_RE` 检查的股票代码；
  - 已经过 `wl.text(40)` 检查的对象名，不合格时换成“某个对象”。
- 拼好的整句再过一遍隐私闸，不过就不记。最多记 20 处，超出的写“另有 N 处”。
- 前任的探针验证过：
  - 异常消息里放了 `987654.32 元`、`/home/...` 路径、`aum=...`，这些都没有出现在任何导出文件里；
  - 记下来的只有类型名，40 多个字符的长类名也照样记。
- 没有出错时，有序列和没有序列两种情况下 `ops/health.json` 完全相同。
- “缺”的情形不记。在真实数据上试跑，没有一条和图表有关的记录。

**但这句话会原样显示到手机上：**

- **网关会下发。** `quantmind/v2/mobile_gw/app.py:46` 把 `ops` 列为可读的树。第 349 行规定站长可以读 `ops`。按 `docs/v2/mobile_gateway.md` 第 2 节，文件“原始字节”发出，不过滤。
- **`D:\qm_mobile\mobile\src` 会显示：**
  - `pages/Health.tsx:71` 用 `DocView` 渲染 `ops/health.json`，没有传 `skipNote`；
  - `components/layout.tsx:106-110` 把信封里的每一条 `notes` 渲染成一个 `Bar`，直接显示在“系统健康”页上。
- **`D:\qm_mobile_design\mobile\src` 也会显示：**
  - `pages/Health.tsx:62` 同样用 `DocView`；
  - `components/layout.tsx:196、209` 把 `notes` 收进页脚 ⓘ 的“电脑上的原话”弹层，点开就能看到。
- 所以站长会在手机上看到类似“图表数据出错：净值图 ValueError；走势图 600000.SH KeyError”的原文。主控保留这项行为的前提是“不原样显示到手机上”，这个前提不成立。

**这不是隐私问题，**只有站长读得到，内容也只有类型名。问题在于程序口吻和英文类名上了手机，正好违背 C1 自己定的“给人看的话不带异常类型名”。

**建议改法（任选其一，推荐 a）：**

- a. 类型名不进 `out_root` 下的任何文件：
  - `attach` 把 log 返回给 `build`，并入 `run_export` 的结果字典。`__main__.py:105` 会把结果打印到 stdout，也就是电脑上导出任务的日志；
  - `ops/health.json` 的 notes 里最多写一句人话，例如“今天有 3 处图表生成时出了错，暂时不画；详情在电脑上的导出日志里”。不写类型名、代码、对象名；
  - 加一条测试：三块都注入异常后，`out_root` 下所有文件（包括 `ops/`）都不匹配 `[A-Za-z]+(Error|Exception)`，而结果字典里能找到类型名。
- b. 如果坚持记在 `ops/health.json`，就要改两个客户端，让“系统健康”页不显示这一句。这样契约要多一条“这句不显示”的例外，和“原话照录”冲突，不推荐。
- 不管选哪种，都要在契约文档第 2 节、第 3 节和预登记（增补 D）里写明。

**复现：**

- 读上面列出的源码行；
- 运行 `cd ~/c3_scratch/judge_s1/wt/r4 && PYTHONPATH=$PWD python ../../r4_probe.py`，输出的 `health notes` 一行就是手机上会显示的原文。

### 4. P3-E、P3-F：X03、X05 现在都会变红，而且只被对应的新测试抓住

前任排的 qm-js4_all 在 b24fde6 上原样重放了这两个变异：

| 变异 | 结果 | 变红的测试 |
|---|---|---|
| X03 成品检查不查 260 上限 | 变红，1 条 | `test_the_point_cap_alone_stops_an_otherwise_perfect_block` |
| X05 并列最深取最晚的一天 | 变红，1 条 | `test_ties_for_the_deepest_drawdown_keep_the_earliest_day` |

- 和开发者 `ser_mut4_result.json` 里的结果逐条一致。
- 我读过两条新测试：
  - P3-E 那条构造了各条线长度都一致的 261、262、1000 点成品（个股走势是 61、100、261 点），并用 260 点和 60 点做对照，确认被拦下的原因只是上限；
  - P3-F 那条在 600 天账本里放了两天并列最深，两天都不在网格上。
- 开发者在 C7.4 如实写了：P3-E 那条在 da5416c 上也会失败，但原因是它匹配的是新文字。所以有说服力的证据是“现在通过，加上 X03 后只有它一条变红”。这一点我核实属实。
- 复现：`cd ~/c3_scratch/judge_s1/wt/r4mut && PYTHONPATH=$PWD python ../../r4_mutate.py X03 X05`。
- **两条都关闭。**

### 5. P3-G：契约文档措辞

- 第 8 节已改成“最多每 N 个交易日一个点”，和第 3 节字段表里 `sampled_every` 的定义一致。准确：多留的最深点只会让个别间隔变小。
- 第 2 节把“四舍五入”改成“取最近的整数”，不再强调半数进位。
- 原因表、个股的 `prices = null` 一段、`NO_PRICES` 一段，都和代码逐字一致。
- **关闭。** 我发现同一份文档第 5 节还有一句旧话没改，单列为 P3-L。

### 6. P3-H：过程记录是否如实

C5、C7 我逐条核对，都属实：

- C7.1 的时间都对：预登记提交 20:36:03，第一次改文件 20:39:25，间隔 3 分 22 秒。开发者也承认“改法在写增补 C 时就想好了”。C1 的表逐句列出了新文字，这本身就是预登记的内容，我认为没有问题。
- C7.2 的两次运行，systemd 日志里都有：
  - 第一次 11-16 20:49:39–21:20:53，日志里确实有 ruff SIM105；
  - 第二次 11-17 05:13:16–05:43:20。
  - 两次都没有跨进禁跑时段。
  - `ser_h4.sh` 有时段闸，05:03 之后才进 heavy_run。开发者 01:32 改过脚本，只是排队，没有运行。
  - 第一次的日志和变异结果另存在 `ser_r4/run_1116_2049.log` 和 `mut4_result_1116_2053.json`。
- C7.3 属实：`ids.py` 的语法错误在 `ser_s1d.log` 里看得到，日志里“ids new on head: 0”因此不可信。06:45 改用两边的 junit xml 比对，`base.ids` 469 条、`head.ids` 474 条。
- C7.4 的“62 failed、97 passed”和 C7.5 的“75 个全部变红”，和日志、结果文件一致。
- **关闭。** 增补 B 时“预登记先于代码成形不成立”这个历史缺陷，C5 已经如实记下，无法补救，也不需要补。

### 7. 回归（前任排的 qm-js4_all，结果在 `r4_out.txt`）

| 提交 | 五个文件 | decision_views | 失败 |
|---|---|---|---|
| b24fde6 | 389 passed、2 skipped | 83 passed | 0 |
| da5416c（上一轮） | 384 passed、2 skipped | 83 passed | 0 |

- 开发者说的“472 通过、2 跳过”属实（389 + 83）。
- 和 da5416c 的名单逐条比对（`logs/r3_r3.ids`，469 条；b24fde6 是 474 条）：
  - **消失的用例 0 条**；
  - **新增失败 0 条**；
  - 新增 5 条，全部是本轮的新测试。
- 打开 `QM_SERIES_REAL_LAKE=1` 后，真实 lake 的两条通过。
- 前任在真实账本和 lake 上只读试跑了数据日 2026-11-16（`r4_real_out.txt`，只输出真假和计数）：
  - 序列照常给出，三档首点都是 1，末点和回撤对账全部通过；
  - 生产文件改动 0 个，没有触碰个人目录；
  - health 里和图表有关的记录 0 条。

### 8. 变异

**前任的 10 个（`r4_mutate.py`）：8 个变红，2 个没变红。**

| 编号 | 变异 | 结果 |
|---|---|---|
| X03、X05 | 见第 4 节 | 变红（各 1 条） |
| Z01 | 记给站长的走势图那句带出异常消息 | 变红（2 条） |
| Z02 | 那句不过隐私闸 | 变红（1 条） |
| Z03 | 整步出错不记 | 变红（4 条） |
| Z05 | 类型名同时写进 paper_summary 的 notes | 变红（1 条） |
| Z06 | 类型名同时写进个股文件的 notes | 变红（1 条） |
| **Z10** | **进度条的对象名不查就记** | **没变红**，见 P3-M |
| **Z11** | **记日志这一步不兜底** | **没变红**，见 P3-M |
| Z12 | 超过 20 处时不写“另有几处” | 变红（1 条） |

**我自己的 9 个（`j5_mutate.py`）：全部变红。**

| 编号 | 变异 | 变红条数 |
|---|---|---|
| J01 | 净值图出错时，给用户的话带类名（用 `__class__.__qualname__` 绕开测试里对 `__name__` 的静态检查） | 3 |
| J02 | 进度条记给站长的那句带出异常消息 | 1 |
| J03 | 净值图记给站长的那句带出异常消息里的字母（能过隐私闸，也不含金丝雀数字） | 2 |
| J04 | 去掉 20 处上限（全部列出，仍写“另有几处”） | 1 |
| J05 | 上限改成 25 | 1 |
| J06 | `NO_PRICES` 改回程序口吻 | 2 |
| J07 | 一句原因里塞进“导出” | 2 |
| J08 | 替代句改回“没有写出” | 1 |
| J09 | “缺”也记给站长 | 17 |

- 开发者的 75 个我没有全部重跑。他的结果文件和日志里是 75 个全部变红，其中 X03、X05 由前任独立复现。
- 每个变异之后都还原了，结束时 `wt/r4mut`、`wt/r5mut` 的 `git status` 都是空的。
- 复现：`cd ~/c3_scratch/judge_s1/wt/r5mut && PYTHONPATH=$PWD python ../../j5_mutate.py [编号前缀]`。

### 9. 试合并（qm-js5_all，结果在 `logs_r5.txt`）

| 合并对象 | 冲突 | 合并后的测试（test_mobile_*.py 和 decision_views） |
|---|---|---|
| `v2/export-d9`（9531e01，比上一轮的 5690f8b 新） | 没有。`build.py` 自动合并 | **1 failed**、490 passed、2 skipped |
| `v2/app-amounts`（1064f14） | 没有 | 510 passed、2 skipped |

- 两次都是在临时 detached 工作树里 `git merge --no-commit --no-ff`。测试跑完后 `git merge --abort`（rc=0，HEAD 回到 b24fde6，status 为空），再删掉工作树。没有产生提交，开发者工作树仍是 `v2/export-series` 的 b24fde6，status 为空。

**P2-2：和 export-d9 合并后，`test_mobile_gateway.py::test_d9_no_code_first_wording_left_in_the_export` 变红。**

- 这条测试来自 export-d9 的 b24cb93（11-15）。它扫描 `quantmind/v2/mobile_export/*.py`，用正则 `\{[^{}]*ticker[^{}]*\}\s*\{[^{}]*name[^{}]*\}` 禁止“代码在前、名称在后”的拼法。
- b24fde6 新增的 `series.py:350`：`_log(log, f"走势图 {doc['data']['ticker']} {type(ex).__name__}")`。后一个花括号里的 `__name__` 含有 “name”，所以被误判命中。
- 在 da5416c 上这个正则命中 0 处，所以上一轮合并后全绿；这一轮是本轮新代码引起的。
- 开发者的 `ser_g9.sh` 只跑了 `git merge-tree` 检查冲突，没有跑合并后的测试，所以没有发现。
- 改法：
  - 如果按 P2-1 的 a 改，这一行本来就会变；
  - 不然改成先取变量再拼，例如 `code, kind = doc["data"]["ticker"], type(ex).__name__`，再写 `f"走势图 {code} {kind}"`；
  - 不要去改 d9 那边的测试。
  - 改完要在合并 d9 后的树上跑一遍 `test_mobile_*.py`。
- 复现：
  - 直接看：`python3 -c "import re;s=open('quantmind/v2/mobile_export/series.py').read();print(re.findall(r'\{[^{}]*ticker[^{}]*\}\s*\{[^{}]*name[^{}]*\}',s))"`；
  - 或者在临时工作树里合并 `v2/export-d9`，跑这一条测试。

上一轮 P3-I（d9 和 amounts 两支之间 `D1_decision_ledger.md` 的文档冲突）这次没有重测三支一起合，仍然交给主控处理。

### 新的 P3（不阻塞）

- **P3-J：账本日期比数据日晚，或者不是日期时，原因文字自相矛盾。**
  - 代码在 `as_of != ctx.d` 时一律说“账本只更新到 X，还没有到 D”。
  - 补导出旧数据日，或者账本先于导出更新到了下一天时，会出现“纸面账户的账本只更新到 2026-11-09，还没有到 2026-11-06，净值图暂时不画”。
  - `as_of` 不是日期时，会出现“只更新到 别的日子，还没有到 …”。
  - 建议分开写：早于数据日用现在这句；晚于数据日或读不出日期时，改成例如“纸面账户的账本日期和这次的数据日对不上，净值图暂时不画”。
  - 复现：`cd ~/c3_scratch/judge_s1/wt/r5 && PYTHONPATH=$PWD python ../../j5_probe.py`。
- **P3-K：几处措辞不够准，可以顺手改。**
  - 进度条被成品检查、隐私闸或替代句拦下时，用的是 `OUT_OF_RANGE`、`BLOCKED`、`FALLBACK`，说的是“这张图”，而进度条自己的其他原因都说“进度条”。
  - “今天的指数行情还没有到”“今天的行情还没有到”实际对应的是整个行情文件不存在，不只是缺当天。
  - 数据日落后的快照里，“今天”指的是数据日，不是看的那天。
- **P3-L：契约文档第 5 节有一句旧话。**
  - `docs/v2/mobile_export_series.md:168` 仍写着原因“已经改成‘这部分’”、过不了隐私闸就“换成‘没有写出’”。
  - 现在 `BLOCKED` 已经不用“这部分”，替代句是“这张图暂时不画”。
- **P3-M：两段防御代码没有测试守着（前任的 Z10、Z11 没变红）。**
  - Z10：去掉对象名的 `wl.text(40)` 检查，测试照样通过。风险低：整句还要过隐私闸，对象名本来就在成员可读的 scoreboard 里。
  - Z11：去掉 `_log_errors` 外面的 `contextlib.suppress`，测试照样通过。
  - 建议各补一条：对象名不合规时记成“某个对象”；`_log_errors` 抛异常时导出照常发布。
  - 如果按 P2-1 的 a 改，这两处都会变，到时一起补。
  - 复现：`cd ~/c3_scratch/judge_s1/wt/r4mut && PYTHONPATH=$PWD python ../../r4_mutate.py Z10 Z11`。

附带看到一处 S1 范围以外的现象（只记录，不算 S1 的问题）：`build.py:603` 的个股信封 `reason`“这只票的个股详情没有生成出来（KeyError）…”也带异常类型名，同样会显示在手机上。

### 清理

- `wt/r4`、`r4mut`、`r5`、`r5mut` 都用 `git clean -fdX` 清过，`git status --porcelain --ignored` 为空，都是 detached 的 b24fde6。`wt/r3`、`r3mut` 仍是 da5416c，也是干净的。`wt/r5merge` 已删除，`git worktree list` 里没有。
- 开发者工作树只读过：结束时仍在 `v2/export-series` 的 b24fde6，`git status` 为空。
- 没有建分支，没有提交，没有 push，没有 stash，没有动 crontab、生产工作树和 integration，没有杀进程。没有打开或列出个人目录。真实数据只看了前任的只读试跑输出，里面只有真假和计数。
- `~/c3_scratch/judge_s1/out4` 是前任真实数据试跑的临时输出，可以直接删。

## 复核（112cdb1）

- 对象：b24fde6 之后的四个提交：
  - 2f96335：预登记增补 D；
  - 5bb0f75：修 P2-1、P2-2 和 P3-J 到 P3-M；
  - a51b74f：预登记增补 E；
  - 112cdb1：主控的补充修复（另外三处异常类型名，`PillarShapeError`，`export_errors`，`last_run.json`）。
- 工作树：`~/c3_scratch/judge_s1/wt/r6`、`r6mut`，都是 detached 的 112cdb1。试合并用的临时工作树 `wt/r6merge` 已经删掉。
- 运行时间（悉尼时间）：
  - 轻任务直接跑：读代码，以及合成数据探针 `j6_probe.py`，都在 07:16–07:25 之间；
  - 重任务 qm-js6_all（回归、真实 lake 两条、12 个自造变异、重放开发者的 19 个变异、4 次试合并）：07:21 排队，08:28–08:54 运行。
  - 全部避开了 11:15–12:35 和 00:30–05:00。

### 结论：有条件通过

S1 这几个提交本身没有引入 P0、P1、P2。上一轮的 P2-1、P2-2 和 P3-J 到 P3-M 全部关闭。

但有 2 条 P2，要在合并前处理，或者由主控明确接手：

- P2-3：整包还有一条路径，会把异常类型名、异常消息、路径下发到手机。这条路径是以前就有的，不是这几个提交引入的；但增补 E 和契约第 9 节都写了“整包不进”，所以这句声明现在不成立。
- P2-4：和现在的 `v2/export-d9`（9115a26）合并后，有 2 条测试变红。

### ① 整包扫描：还有一条路径能把异常类型名和消息送到手机（P2-3）

**导出包本身已经干净。** 我扫了 `mobile_export` 包里的 `__name__`、`str(ex)`、`{ex}`、`repr`、`traceback` 和全部 `except … as`：

- 类型名只出现在下面几个去处：
  - `_log`、`log.append`、`export_errors.append`：只进 `run_export` 的结果；
  - `ctx.regime_error`：只在进程里用，写到文件里的是固定句子；
  - `__main__` 的 `finish(error=类型名)`：只进 `last_run.json`；
  - stderr。
- `str(ex)` 只有两种：
  - `Unavailable` 的消息，本身就是写给用户的那句；
  - `PillarShapeError` 的消息，只认四维的中文名，不在名单里就写“某”。
- `sources.py`、`core.py` 的错误清单都是固定句子。

**导出日志到不了手机：**

- `mobile_export.sh` 和 `daily_v2.sh` 把导出日志写进 `logs/daily/mobile_export.log`。
- 导出只读同一目录下的 `cron.log` 和 `<日>/status`，而且只用正则取结构化标记，不照抄原文。
- 网关只读快照目录。

**漏掉的路径（以前就有）：**

1. 决策账本冻结某一段出错时，`decision_ledger/freeze.py:415` 写的是 `missing(f"{type(e).__name__}: {e}")`。`scrub` 只遮金额，不管路径和消息。
2. `decision_ledger/__main__.py:66` 把这句原因原样写进 `status.json` 的 `sections.<段>.reason`。
3. 导出的 `build.ledger_step` 再把它原样抄进 `ops/health.json`，有两处：`steps[ledger_freeze].reason`（“3/4 段冻结。brain：…”）和 `detail.sections.<段>.reason`。
4. 网关把 `ops/` 下发给站长；两个客户端都会显示这段原话：
   - `qm_mobile` 的 `Health.tsx:46` 直接显示“原话：…”；
   - `qm_mobile_design` 的 `Health.tsx:71、133` 收在“电脑上的原话”里。

**复现（只用合成数据）：**

- 运行 `cd ~/c3_scratch/judge_s1/wt/r6 && PYTHONPATH=$PWD python ../../j6_probe.py`。
- 探针把一段冻结原因写成冻结任务真实会写的格式：`FileNotFoundError: [Errno 2] … '/home/lenovo/judge_canary/brain_memo.json'`。
- 导出照常发布，`chart_errors`、`export_errors` 都是空的。
- 但 `ops/health.json` 那一步的 reason 原样是“3/4 段冻结。brain：FileNotFoundError: … '/home/lenovo/judge_canary/brain_memo.json'”。隐私闸没有拦。

**为什么现有测试没有发现：**

- 全目录扫描的测试 `test_no_exception_type_name_or_message_in_any_exported_file_whatever_breaks` 用的合成世界里，冻结原因都是中文固定句，所以测不到这条路径。
- 增补 E1 只在导出包里找 `__name__`，没有看从上游原样抄进来的文字。

**建议改法：** 在导出侧改，因为账本链只增不删，旧的行改不了。

- `ledger_step` 里，原因如果以“ASCII 标识符 + `:`”开头，或者匹配 `\w*(Error|Exception)`，就换成固定句子，例如“这一段冻结时出了错，详情见电脑上的账本日志”。`reason` 和 `detail.sections.*.reason` 两处都要换。
- 类型名记进 `export_errors`，写成“账本冻结 <段> <类型>”，只取冒号前的标识符，不带消息。
- 全目录测试补一个情形：冻结原因是带路径的异常文字。
- 冻结任务那边以后最好也只写固定句子，由 D1 的负责人决定。
- 如果主控决定另开任务处理，至少要改契约第 9 节“整包不进”的说法，写明这一处例外。

### ② test_mobile_export.py 的 6 个用例：没有放宽

这 6 个用例是 3 个函数，其中 `test_b7_j23` 按 4 种异常参数化。

| 用例 | 改动前 | 改动后 | 判断 |
|---|---|---|---|
| `test_no_score_file_that_day…` | `pillars_reason.startswith("四维评分文件读不了（")` | 原因逐字等于新的固定句，并且 `export_errors` 正好 1 条、以“四维评分 ”开头 | 更严 |
| `test_b6_c1_any_error_in_one_stock…` | `reason` 逐字等于带 KeyError 的旧句 | `reason` 等于 `STOCK_ERROR`，并且 `export_errors == ["个股详情 600109.SH KeyError"]` | 同等，检查对象换到了导出日志 |
| `test_b7_j23_…`（4 种异常） | `reason` 等于带类型名的旧句 | `reason` 等于 `STOCK_ERROR`，并且整份文件里搜不到类型名 | 同等；小缺口见 P3-N |

series 测试文件里，原来断言“`ops/health.json` 里记着类型名”的地方，都逐条换成了对 `res["chart_errors"]` 的逐字断言，再加全目录扫描。强度没有降。

### ③ 预登记：逐字节前缀成立

- b24fde6 → 2f96335 → 5bb0f75 → a51b74f → 112cdb1，每一步旧版都是新版的逐字节前缀。
- 各步分别只加了 76、17、51、11 行，删了 0 行。
- 这一段没有改别的预登记文件。
- 预登记的提交都早于对应的代码提交：2f96335 在 13:04:39，5bb0f75 在 15:03:04；a51b74f 在 11-17 15:19:25，112cdb1 在 11-20 07:12:28。
- D8、E6 自己承认的几点都和现场一致：
  - 改法在写预登记时已经想好了；
  - 出错清单放在 `Ctx` 的新字段上，不是预登记写的 `build_trees` 参数；
  - 11-20 02:18 在禁跑时段里只生成了变异脚本，没有运行；
  - 几次单进程轻跑没有走 heavy_run，都在白天，规模很小；
  - 重任务单元的时间：qm-ser_s5c 11-17 14:18–15:02，qm-ser_s6a 11-20 05:13–06:10，qm-ser_s6b 07:12–07:15。都在禁跑时段之外。

### ④ 网关不转发 `error`：结论成立

我读了 7 个版本的 `mobile_gw/app.py`：112cdb1、app-amounts 的 1064f14 和 c1185eb、export-d9 的 9115a26、873e544、8eab43c、nodump-integ 的 258074e。

- 每个版本的 `h_latest` 都只把 `finished_at`、`rc`、`published`、`unchanged`、`data_date` 五个键放进 `last_export`，而且只给站长。
- 能读文件的路由只有 `G/index.json` 和 `G/<树>/<文件>.json`：
  - `G` 把日期和代号限定成固定格式；
  - `_gen_dir` 先解析路径，再检查结果在 `_gen` 下面；
  - `_raw` 再检查一次根目录。
  - 所以 `last_run.json`（在快照目录的根上）读不到。
- gw-d7 新加的 `transport.py` 只管 TLS 和限流，不读文件。
- 两个客户端仓库里都没有读 `last_export` 或 `last_run` 的代码。
- 变异 E08（让 `h_latest` 也转发 `error`）我重放过，只有那条“守住现状”的测试变红。

### ⑤ 变异

**我自造的 12 个，针对新代码，全部变红**（每个都跑 series 和 export 两个测试文件）：

| 编号 | 变异 | 变红条数 |
|---|---|---|
| K01 | 健康那句带上处数 | 12 |
| K02 | `export_errors` 不截到 20 条 | 1 |
| K03 | “另有 N 处”少算一处 | 2 |
| K04 | 四维那句照抄异常消息 | 1 |
| K05 | 态势那一步的原因拼上类型名 | 2 |
| K06 | 个股详情的记录带出异常消息 | 4 |
| K07 | 账本日期一律用“对不上”那句 | 1 |
| K08 | 去掉“每日净值晚于数据日”的检查 | 1 |
| K09 | 进度条替代句退回“这张图” | 1 |
| K10 | 进度条只换隐私检查那句 | 1 |
| K11 | 结果里的 `chart_errors` 换成空清单 | 16 |
| K12 | 个股原因带上代码和类名（用中文括号） | 8 |

**重放开发者的 19 个，全部变红：** E01–E11、W01、W04、W07、W08、W19、W21、Z10、Z11。

- 变红条数和开发者的 `s6_out/mut_result_all.json` 一致。
- Z10 只让 `test_odd_object_names_are_not_copied_into_the_export_log` 变红，Z11 只让 `test_failing_to_add_the_health_sentence_does_not_stop_the_export` 变红。上一轮的 P3-M 关闭。
- 重放用的是开发者脚本的副本 `j6_s6mut.py`，结果写在 `judge_s1/j6_s6out/`，不覆盖开发者的文件。

开发者结果文件里是 124 个：122 个变红，1 个不适用，1 个重复。其余的我没有重跑。

**复现：**

- 自造的：`cd ~/c3_scratch/judge_s1/wt/r6mut && PYTHONPATH=$PWD python ../../j6_mutate.py [编号前缀]`；
- 重放的：`PYTHONPATH=$PWD python ../../j6_s6mut.py $PWD E Z10 …`。

### 回归（结果在 `logs_r6.txt`）

- 112cdb1：五个文件 407 passed、2 skipped，decision_views 83 passed，合计 490 passed、2 skipped，失败 0。开发者说的“482 到 490”属实。
- 和 b24fde6 的名单逐条比对（`logs/r4.ids` 474 条，现在 492 条）：
  - **消失 0 条**；
  - **新增失败 0 条**；
  - 新增 18 条，是 D 轮的 10 条加 E 轮的 8 条。
- 真实 lake 的两条通过（只读）。
- 开发者在 5bb0f75 上跑新测试“13 条失败”属实，`ser_s6a.log` 里逐条可见。

### ⑥ 试合并

四次都是在临时 detached 工作树里 `git merge --no-commit --no-ff`。跑完都 `git merge --abort`（rc=0，HEAD 回到 112cdb1，status 为空），再删掉工作树。开发者工作树仍是 `v2/export-series` 的 112cdb1，status 为空。

| 合并对象 | 冲突 | 合并后的测试 |
|---|---|---|
| nodump-integ `873e544` | 没有 | test_mobile_*.py、decision_views、test_nodump、test_nodump_gate：**556 passed**、2 skipped |
| GW-D7 `8eab43c` | 没有 | test_mobile_*.py、decision_views、gw_transport、install_prep：**548 passed**、2 skipped |
| app-amounts `c1185eb`（现在的头） | 没有 | **529 passed**、2 skipped |
| export-d9 `9115a26`（现在的头） | 没有，`test_mobile_export.py` 自动合并 | **2 failed**、509 passed、2 skipped |

两个分支的头已经变了：nodump-integ 现在是 258074e，指定的是 873e544，我按指定的测。export-d9 在 07:17 前进到了 9115a26，而开发者 07:12–07:15 的试合并用的是 9531e01，所以当时是绿的。

**P2-4：和 export-d9 9115a26 合并后，有 2 条测试变红。**

- 变红的是：
  - `test_mobile_export.py::test_package_does_not_import_holdings_or_the_api`；
  - `test_mobile_export.py::test_28_10_whitelists_are_exactly_what_the_package_uses`。
- 原因：d9 的“事后改动 28.10”（9115a26，11-20 07:17）把导出包的边界测试改成了白名单，要求“包里实际用到的导入、属性、名字”和表**完全相等**。这张表是按 d9 自己的包内容列的，没有算进 S1 的 `series.py` 和 S1 在 `build.py`、`__main__.py` 里新加的用法，所以两边合到一起就不相等。
- 这不是 S1 的代码错误，是两支之间的集成问题。但不处理的话，合并后的树就是红的。
- 具体差了哪几项，我还没有拿到断言原文：额度中断时正处在 12:35 前的只读时段。诊断脚本已经写好，`~/c3_scratch/j6_s9.sh`，是一次轻跑，跑完自动 abort 并删掉临时工作树，会打印两条断言的原文。
- 建议：合并时由主控（或 d9 的开发）把 S1 用到的项补进 `PKG_WHITELISTS`。S1 这边不要为了迁就白名单去改写法。补完在合并后的树上重跑 `test_mobile_*.py`。

### 新的 P3（不阻塞）

- **P3-N：** `test_b7_j23` 的 4 个参数化用例改完后，只断言“文件里没有类型名”，没有断言类型名进了 `export_errors`。这一点现在只有 `test_b6_c1` 用 KeyError 测了一种。建议补一句 `assert res["export_errors"] == [f"个股详情 600109.SH {exc.__name__}"]`。
- **P3-O：** 契约第 9 节和 `__main__` 的文档字符串都写“整个导出”的异常都不进下发文件。P2-3 修好之前，这句话不准确。
- 观察，不算问题：冻结的“缺”原因里有相对路径，例如“没有 formal/<日>/report.json”，也会原样显示在站长手机上。这些是固定格式的相对路径，不含个人目录，风险低。

### 补充：P2-4 差的白名单项（11-20 12:36 轻跑 `~/c3_scratch/j6_s9.sh`）

做法：

- 在临时 detached 工作树里合并 112cdb1 和 export-d9 9115a26，没有冲突；
- 用 d9 测试文件自己的 `_usage` 和 `PKG_WHITELISTS` 逐个文件分析（`judge_s1/j6_wl.py`）；
- 再跑那两条测试，看断言原文；
- 跑完 `git merge --abort`，删掉工作树。

结果：

- 两条测试的断言都只报 `imports` 一类。`test_28_10` 遇到第一类不相等就停了，所以 builtins 一类是 `j6_wl.py` 补查出来的。
- `sys`、`os`、`os.path`、双下划线、改名导入、subprocess 这几类都没有超出。
- 第二道禁用规则（`_banned_in` 的其余部分）对每个文件都是空的。
- 白名单里没有用不到的项。

| 类别 | 项 | 用到的地方（合并后的行号） | 是否合理 | 建议 |
|---|---|---|---|---|
| imports | `quantmind.v2.mobile_export.series` | `build.py:869`：`from quantmind.v2.mobile_export import series`，`build_trees` 调用 `attach` | 包内自己的模块，必需 | 加 |
| imports | `contextlib` | `series.py:16`、`446`：`contextlib.suppress(Exception)` 包住往 health 里加那句话的一步 | 标准库，没有 I/O。原来写的 try/except/pass 被 ruff 的 SIM105 报过 | 加 |
| imports | `pyarrow`、`pyarrow.parquet`、`pyarrow.compute` | `series.py:278–291`：`_read_rows` 按行组读 `daily.parquet` 和 `adj_factor.parquet`，用 `pc.is_in` 只留几只票 | pandas（已在白名单里）本来就靠 pyarrow 读 parquet。这样写是为了不把整张日线读进内存 | 加。改成 `pandas.read_parquet(filters=…)` 也能省掉这 3 项，但会改变内存表现，不建议为这个改代码 |
| imports | `quantmind.v2.forward.paper_control` | `series.py:177` 导入为 `pcm`；用到 `pcm.FORMAL`（185 行）、`pcm.net_flows`、`pcm.replay`（206–207 行）、`pcm.SLIP_BP`（235 行） | 合理：对照账户和满仓指数必须和 `paper_control.summarize` 同一口径（预登记 A3），复用共享代码，并且有测试钉住 | 加，写全名 |
| builtins | `AttributeError`、`IndexError`、`TypeError` | `series.py:121`：`check_block` 里的 `except (KeyError, TypeError, IndexError, AttributeError)` | 无害 | 加 |
| builtins | `abs`、`all`、`range`、`zip` | 例如 `series.py:88–117`（日期和线的检查）、`148–150`（均匀取点）、`221–239`（对账）、`286`（逐个行组） | 无害 | 加 |

**没有哪一项是该改代码而不是放宽白名单的。**

我另外看了一下 `paper_control` 的传递导入：它自己只导入 json、pathlib、numpy、pandas、yaml。导入 series 之后 `sys.modules` 里新增的 quantmind 模块只有 decision_ledger、forward、mobile_export、research_root 这几个，没有 holdings、llm、assistant、api。`socket` 会被加载，但单独 `import pandas` 就已经会加载它，和 S1 无关。

d9 的边界测试只查导出包自己的源码，不查传递导入。可以考虑加一条“导入整个包之后 `sys.modules` 里没有禁用模块”的检查，由 d9 决定。

我没有改 `PKG_WHITELISTS` 去验证补完后两条测试是否通过，这一步留给主控在合并提交里做。

### 清理

- `wt/r6`、`wt/r6mut` 已经 `git clean`，status 为空，都是 detached 的 112cdb1。`wt/r6merge` 和 12:36 那次轻跑用的 `wt/r6d9` 都已删除。
- 没有建分支、提交、push 或 stash，没有动 crontab、生产工作树和 integration，没有杀进程。没有打开个人目录，没有读真实账本的数值。真实 lake 只跑了那两条只读测试。

## 复核（d4f2436）

- 对象：
  - 61b524f：预登记增补 F，只增不删，+70/−0；
  - d4f2436：`build.py` 的冻结原因白名单、测试、契约第 9 节，以及增补 F7（预登记 +12/−0）。
- 逐字节前缀链成立：112cdb1 → 61b524f → d4f2436。
- `quantmind/v2/decision_ledger/` 在这一段完全没有改动，`freeze.py` 没改。
- 工作树：`~/c3_scratch/judge_s1/wt/r7`、`r7mut`，都是 detached 的 d4f2436。
- 运行时间（悉尼时间）：
  - 轻任务直接跑：对抗输入探针 `j7_adv.py`、在新代码上重跑 `j6_probe.py`、字面量抽取核对，都在 17:54；
  - 重任务 qm-js7_all：17:54 排队，18:03–18:14 运行，内容是回归、真实 lake 两条、6 个自造变异、重放开发者的 F01–F11。
  - 全部避开了 00:30–05:00 和 11:15–12:35。

### 结论：通过（可以准备合入）

P2-3、P3-N、P3-O 都已关闭，没有新的 P0–P2。另有 3 条 P3，都不阻塞，见文末。

P2-4（合并 d9 后要补的 13 项白名单）仍按主控的安排，在合入 integration 的合并提交里处理。开发者在 d4f2436 上对 export-d9 9115a26 的试合并只红这 2 条，断言原文和我在 12:36 记下的完全一致；对 app-amounts c1185eb 的试合并 532 passed、2 skipped。

### ① 白名单会不会放过带路径、金额、类型名的原因

构造了 21 个对抗输入，直接调用 `build.freeze_reason`（`j7_adv.py`，只用合成数据）。

**判为不认、换成固定句子的（安全）：**

- 原文末尾多一个换行；
- 日期写成全角数字或阿拉伯-印度数字；
- 日期里夹零宽字符；
- `formal` 里的 o 换成西里尔字母；
- 日期位置塞进长串或路径；
- `formal/../../home/x`；
- `as_of` 的位置塞进路径或金额；
- 根名位置塞进路径；
- 态势那句不带冒号；
- “类型名: 消息”的写法；
- 用全角冒号的类型名写法；
- 开头加 RTL 控制字符；
- 原因不是字符串（字典、整数）。

**原样放过的只有一个位置：大脑根名**（`[A-Za-z0-9_-]{1,40}`）。

- `brain_memo（FileNotFoundError 根） 的 as_of 是 None，不是 <日>`、`（98765432 根）`、`（AKIA0123456789ABCDEF 根）` 都会原样显示。
- 实际风险低：这一位是 `freeze.py:249` 的 `pk.root.name`，也就是研究根目录的名字，由配置决定。冻结任务出错时写的“类型名: 消息”进不了这个位置。
- 但它超出了“占位只认日期、None 和根名”的本意，见 P3-P。

**态势那句：**“盘前计划还没有当日态势：<带路径、类型名、金额的备注>”只显示前半句。

**变异结果：**

- 我把根名位置放宽成任意非括号字符（L01），或把日期改用 `\d`（L02），两个都**没变红**。
- 现有测试没有覆盖这两处占位的边界，见 P3-P。
- 当前代码的写法本身是严的：日期只认 ASCII 数字，L02 只是证明没有测试守着。

### ② freeze.py 将来改句子，测试能不能立刻报警

测试用正则 `missing\(f?"([^"]*)"` 抽字面量。现在抽到 10 条：9 条已知句子，加 1 条“类型名: 消息”。用 ast 数，`missing(...)` 一共 12 处调用，另外 2 处是 `missing(str(e))`。

**能报警的情况：**

- 改了已知句子的文字：白名单匹配不上，原样显示的断言变红；
- 用双引号新加一句：`len(known) == 9` 变红；
- 新加一个占位：“`{` 残留”的断言变红；
- 把一句改写成拼接形式：只抽到第一段字面量，原样显示的断言会变红。

**不报警的情况：**

- 用单引号写；
- `missing(` 和引号之间有空格或换行；
- 先存进变量再 `missing(var)`；
- 新加一处 `missing(str(e))`；
- 直接写 `Frozen(status="missing", reason=…)`。

这些写法的结果都是安全的：原因不在白名单里，就显示固定句子，不会泄露，只是丢了原句。契约第 9 节说“`freeze.py` 以后新加一句而这里没跟上时测试变红”，说过头了，见 P3-Q。

### ③ 固定句子和契约第 9 节一致

- 三句话在契约第 9 节都逐字出现：“这一段冻结时出了错，详情见电脑上的日志”“这一段没有冻结，原因见电脑上的日志”“盘前计划还没有当日态势”。
- `export_errors` 的写法“账本冻结 <段> <类型>”也逐字出现。
- 预登记 F1、F2 写的文字和代码一致。
- 第 9 节的表新加了账本冻结这一行，原则里写明“也管从上游原样抄进来的文字”。P3-O 关闭。

### ④ j6 的复现修好后确实干净

在 d4f2436 上重跑 `j6_probe.py`：

- 导出照常发布，`export_errors == ["账本冻结 brain FileNotFoundError"]`；
- `ops/health.json` 的两处原因都是“这一段冻结时出了错，详情见电脑上的日志”；
- 类型名、`Errno`、路径金丝雀都不见了。

新测试 `test_judge_j6_probe_a_freeze_error_with_a_path_never_reaches_ops` 也钉住了这个场景，全目录测试也加了 `ledger` 这个情形。P2-3 关闭。

### ⑤ 变异

我自造了 6 个，结果 4 个变红、2 个没变红：

| 编号 | 变异 | 结果 |
|---|---|---|
| L01 | 根名位置放宽成任意非括号字符 | **没变红** |
| L02 | 日期改用 `\d` | **没变红** |
| L03 | 态势那句照抄备注 | 变红（1 条） |
| L04 | detail 里用原文，reason 里用白名单结果 | 变红（4 条） |
| L05 | `as_of` 位置放宽成任意非空白 | 变红（1 条） |
| L06 | “类型名: 消息”也原样显示 | 变红（4 条） |

重放开发者的 F01–F11（用 `s7_mut.py` 的副本，结果写到 `judge_s1/j7_s7out/`），全部变红，和他的结果一致。开发者的 135 个变异我没有全部重跑。

复现：`cd ~/c3_scratch/judge_s1/wt/r7mut && PYTHONPATH=$PWD python ../../j7_mutate.py [编号前缀]`。

### 回归（`logs_r7.txt`）

- d4f2436：五个文件 410 passed、2 skipped，decision_views 83 passed，合计 493 passed、2 skipped，失败 0。开发者说的“490 到 493”属实。
- 和 112cdb1 的名单逐条比对（`logs/r6.ids` 492 条，现在 495 条）：
  - 消失 0 条；
  - 新增失败 0 条；
  - 新增 3 条：全目录测试的 `ledger` 情形、j6 复现、白名单那一条。
- 真实 lake 的两条通过（只读）。
- P3-N 关闭：`test_b7_j23` 的 4 个用例都补上了 `export_errors == ["个股详情 600109.SH <类名>"]`，变异 E04 已经能抓到它。

### 过程

- 预登记 F 在 12:16:46 提交，落在 11:15–12:35 的禁跑时段内。F7.1 如实写明 12:16–12:37 只写了代码，没有运行任何东西。
- 两次重任务：qm-ser_s7a 12:57–14:11，qm-ser_s7b 17:45–17:49，都在禁跑时段之外。代码在 17:45:31 提交。

### 新的 P3（不阻塞）

- **P3-P：** 大脑根名那一位太宽，可以放进类型名、长数字、token 一类的串；L01、L02 两个变异没被抓到。
  - 建议把这一位改成只认已知的研究根目录名（从 `research_root` 的配置取）。
  - 再补测试：根名位置是 `/home/x` 或 `FileNotFoundError`、日期是全角数字时，都要换成固定句子。这样 L01、L02 都会变红。
- **P3-Q：** 抽字面量的测试只认“`missing(` 后面紧跟双引号”的写法。
  - 建议改用 ast 列出全部 `missing(...)` 调用和 `Frozen(status="missing", …)`，钉住调用的处数（现在是 12）。
  - 契约第 9 节“新加一句……测试变红”的说法要改准。
  - 漏掉的写法结果都是安全的（显示固定句子），所以不阻塞。
- **P3-R（加固，可以不做）：** `ledger_step` 还会把 `status.json` 的几个字段原样抄进 `ops/health.json`：`n_ok`、`n_sections`、`decision_date`、`run_at`，以及各段的 `status`、`at`。这些都是账本代码写的固定类型，风险低，可以加类型检查。

### 清理

- `wt/r7`、`wt/r7mut` 都清过，status 为空，都是 detached 的 d4f2436。
- 开发者工作树仍是 `v2/export-series` 的 d4f2436，status 为空。
- 没有建分支、提交、push 或 stash，没有动 crontab、生产工作树和 integration，没有杀进程，没有打开个人目录。

## 复核（1cf3244）

- 对象（都在 `v2/export-series`，开发者工作树 `~/projects/qmv2-series-be`，HEAD 1cf3244，status 为空，本轮没有动它）：
  - e0ffd7f（11-20 18:21）：预登记增补 G（G1–G6），+56/−0；
  - af3c950（11-20 18:27）：增补 G7（裁定 D26，`td`），+23/−0；
  - 47b670e（11-20 19:31）：增补 G8（禁用词），+12/−0；
  - 1cf3244（12-05 13:58）：实现。只改 4 个文件：`build.py`、`series.py`、契约 `docs/v2/mobile_export_series.md`、`tests/v2/test_mobile_export_series.py`（+310 行）。没有碰预登记，也没有碰 `decision_ledger/`。
- 工作树：`~/c3_scratch/judge_s1g/wt/g`（1cf3244，回归和探针）、`wt/d4`（d4f2436 的代码配 1cf3244 的测试文件，看新测试在旧代码上红不红）、`wt/mut`（1cf3244，变异），都是 detached 的 `git worktree`，用完都删了。
- 运行时间（悉尼时间）：
  - 回归 qm-js1g_reg 14:05–14:07；
  - 探针、d4 对照、主变异 qm-js1g_mut 14:07–14:51；
  - 轻探针 `js1g_probe2.py` 14:07；测试名单比对（只收集，不运行）14:1x；
  - 补跑变异 qm-js1g_mut2 23:42–23:43。
  - 全部避开了 00:30–05:00 和 11:15–12:35。pytest 都经 `heavy_run.sh`。

### 结论：通过（可以合入）

- P3-P、P3-Q、P3-R 都真正关闭了：代码改了，有对应测试，Judge 的 L01、L02 现在都会变红。
- D26 的 `td` 和 G8 的禁用词都按预登记兑现了。
- 没有新的 P0–P2。新增 3 条 P3（P3-S、P3-T、P3-U），都不阻塞，见下。
- P2-4（合入 d9 后要补的白名单）照旧由主控在合并提交里处理。这一轮我没有做试合并。

### 问题清单

- **P3-S：status.json 的字段还有两处原样下发（P3-R 的同类）。** G3 只加固了 `ledger_step`，也就是 `ops/health.json`。`build.py` 里另有两处直接读 `ctx.ledger_status`：
  - `ledger_doc` 原样写 `status_run_at`、`status_verify_ok`、`views_n`，进 `ops/ledger.json`；
  - `users_today` 原样写 `system.frozen_sections`（等于 `n_ok`）和 `system.total_sections`（等于 `n_sections`），进 `users/u01/today.json`。没有卡片时，还会把这两个数拼进空状态句“账本冻结 {n_ok}/{n_sections} 段”。
  - 证据见下文 ⑥。和 P3-R 一样，这些字段是账本代码自己写的固定类型，风险低，所以评 P3。
  - 建议：这两处改用 `ledger_step` 查过的值。可以把查过的结果存在 `ctx` 上，三处共用一份。
- **P3-T：两处测试空白，对应的变异没被抓到。实现本身是严的。**
  - ① 测试世界里，导出配置的 Claude 根名和按主根推出的缺省根名相同，都是 `line_a_v2_claude`。所以 `known_claude_root_names` 去掉任何一个来源（变异 G1f、G1g），测试都还是绿的。建议加一个情形：`claude_root` 配成别的名字，两个名字都要原样放过。
  - ② `td` 的元素允许布尔（变异 T9）时测试不红。原因是用例 `[0,1,2,3,True]` 本来就被“严格递增”拦下了。建议加 `[0, True, 2, 3, 4]` 这样的用例。我用探针直接调 `check_block`，当前代码确实拒收它。
- **P3-U：过程记录。**
  - 预登记 G6“事后记录”仍然只有占位句。G5 要求的几件事在仓库里都查不到结果：重跑前几轮的 135 个变异、新变异 0 存活、两次试合并（export-d9 9115a26、app-amounts 8d17d09）。
  - G5 预期 G2 的 ast 测试在 d4f2436 上会失败。实际是通过的，因为 `freeze.py` 在这一段没改，这条钉子测试本来就不会红。
  - 契约第 9 节说“单引号……都算（测试变红）”。实际只改引号时 ast 完全相同，测试不红（变异 G2a）。这不影响安全，因为语义没变，但说法不准。
  - 建议在 G6 补记实际时间、变异和试合并的结果，再修正上面两处说法。

### ① 预登记顺序：只追加

- `git diff --numstat d4f2436 HEAD -- docs/v2/prereg/S1_export_series.md` 的结果是 `91 0`，删除行为 0。
- 逐字节前缀链成立：d4f2436 → e0ffd7f → af3c950 → 47b670e → 1cf3244。做法是把前一版的字节数取为 n，再用 `cmp` 比较后一版的前 n 个字节，4 次都 OK。
- G、G7、G8 三个文档提交都在 11-20，实现提交在 12-05，顺序成立。1cf3244 本身不改预登记。

### ② G1–G8 逐条

| 条 | 预登记要求 | 实现和证据 |
|---|---|---|
| G1 / P3-P | 根名位只认两个已知名字；日期位只认 ASCII；用对抗测试 | 字符类那一句从 `FREEZE_REASONS` 删了。新的 `_BRAIN_AS_OF` 先整句抽出根名，再要求它属于 `known_claude_root_names(ctx)` = {`paths.research_claude.name`, `research_root.claude_root(data_root).name`}，是集合精确匹配。`research_claude` 在没配置时就是缺省根，所以比预登记写的 `paths.claude_root` 更稳。`freeze.py` 的 `OUT` 与导出的 `data_root` 同为 `.../data/line_a_v2`，冻结的 `claude_out` 默认为空，两边算出的根名一致。新测试覆盖了预登记点名的 7 种坏根名和全角、阿拉伯-印度数字。我另加 11 个对抗输入（零宽字符、前后空格、大写、套路径、根名里换行、末尾换行、两个根名、as_of 塞类型名、as_of 全角、西里尔 o、主根名），全部换成固定句子；已知根名原样放过 |
| G2 / P3-Q | 用 ast 钉住 12 处 `missing(...)`、非 ok 的 `Frozen(...)`、`where` | `test_freeze_py_missing_calls_are_pinned_by_ast` 逐条按顺序比对模板串。改文字、存变量、直接写 `Frozen(status="missing")`、改 `where`、换行新加 `missing(str(...))`，都会变红（G2b–G2f）。只改引号不红（G2a），见 P3-U。契约第 9 节已改成“钉住的是这两种写法；别处组装的原因看不见，但导出照样显示固定句子” |
| G3 / P3-R | 其余字段查类型和形状，不合规写空、记常数错误；三个顶层字段不合规时判 failed | `_shape` 加 `_count_ok`（`type(v) is int`，0–1000）、`_flag_ok`、`_DAY_ONLY`、`_ISO_TIME`、段名检查、`status ∈ {ok, missing}`。17 个参数化用例都在。账本真实写法 `iso()` 是带微秒和 +08:00 的格式，能过 `_ISO_TIME`，不会让每天都报错。范围之外的两处见 P3-S |
| G4 | 测试世界的汇总由 `pcm.summarize` 算 | `write_ledger` 改成直接调用 `summarize`。新断言要求 `account_minus_control == account_ret − control_ret`（容差 1e-12）。把夹具改回常数 −0.048（G4a）就变红 |
| G5 | 新测试在 d4f2436 上要失败；回归逐条比对 | 新测试文件配 d4f2436 的代码：25 个失败、2 个通过。通过的是 G2 的钉子测试（`freeze.py` 没改）和 G4 那条（夹具在测试文件里），都在预料之中，见 P3-U。名单比对见下面“回归” |
| G7 / D26 | `td` | 见 ③ |
| G8 | 禁用词 | 见 ④ |

### ③ `td`（裁定 D26）

- **语义。** `trading_day_offsets(cal, days)` 算的是 `cal.index(d) − cal.index(days[0])`。`timing.Calendar.index` 用 bisect 查找，查不到时抛 `LookupError("… 不是交易日")`，代码接住后返回 `None`，不会去猜。
  - 纸面块：对抽点后的 `picked` 算；
  - 个股块：对实际有行情的 `dates` 算；
  - 所以 `td` 既不是下标，也不是日历日差。
- **检查。** `_td_ok` 要求：空，或者和 `dates` 等长、元素都是整数（`_int`：`type is int`，0–100000）、第一个是 0、严格递增。纸面和个股两块的 `check_block` 都接上了。
- **测试。**
  - 8 天账本 `td == 0..7`；
  - 600 天账本抽点：`td` 等于在完整日历上的序号差，末尾是 599，多留的最深点 `td == 333`，相邻差不全是 1，并且断言了不是下标、也不是日历日；
  - 个股 600000.SH 停牌三天：57 个点，相邻差只有 1 和 4，4 恰好出现 1 次；
  - 跨国庆：日历日差 8，`td` 差 1；
  - 星期六不在日历上：给 `None`；
  - 10 种坏 `td` 被拒收。
- **探针边界。**
  - 空列表返回 `[]`，不崩；
  - 倒序时 `_count` 抛 `Unavailable`，整块按数值检查不给；
  - 重复日期得到 `[0,0,1]`，`check_block` 因为不是严格递增而拒收；
  - `[0,True,2,3,4]`、`[0,1,2,3,4.0]`、`[0,1,2,3,2**70]` 都被拒收。
- **契约。** 第 2、3 节的字段表加了 `td`，第 8 节改成“优先按 `td` 定位”，与 D26、G7 一致。

### ④ G8 禁用词

- **词表来源。** 设计仓库 `D:\qm_mobile_design\mobile\scripts\forbidden_words.json` 和客户端仓库 `D:\qm_mobile\mobile\scripts\forbidden_words.json` 解析后完全相同，只是换行符不同（CRLF 和 LF）。两份都注明出自《产品与页面方案 v2》4.2 节，`check_forbidden_words.mjs` 读的就是它。词是：跑赢、有效、失效、胜率、推荐买入、强烈、必涨、稳。测试里的副本和它一致。客户端 `contract/privacy.ts` 里只有禁用键名，没有另一份词表。
- **包内覆盖。** `test_no_forbidden_word_in_any_fixed_string_of_the_export_package` 用 ast 扫 `mobile_export` 下全部 `*.py` 的字符串常量，包括 f-string 的固定部分，不含文档字符串。
- **导出覆盖。** 探针把测试世界导出 4 次：正常、进度和走势图出错、账本状态坏、账本状态坏加数据过期。扫导出目录下全部 JSON 的**全部**字符串值，不限键名，共 2561、2290、2563、5161 个，禁用词命中都是 0。
- **上游。** 导出会 import 的上游模块（`decision_ledger/*`、`research_root.py`、`forward/paper_control.py`）里，含禁用词的字符串常量共 3 处：
  - `report.py` 的两处是文档字符串；
  - `paper_control.py:134` 在生成 Markdown 的函数里，不写进 `paper_control.json`。
  - 三处都不下发。`freeze.py` 那些原样显示的已知句子不含禁用词。
- **变异。** W1、W2、W3、W3b、W4 全部变红。W5 是对照（往文档字符串里加“稳”），保持绿，符合“文档字符串不下发”的设计。

### ⑤ 变异（`~/c3_scratch/judge_s1g/js1g_mutate.py`、`js1g_mutate2.py`，结果在 `mut_result.json`）

一共 41 个：36 个变红；2 个对照按预期保持绿（G2a、W5）；存活 3 个（G1f、G1g、T9），都记入 P3-T。

| 编号 | 变异 | 结果 |
|---|---|---|
| G1a | 根名位任意（不查已知根名） | 变红 |
| G1b | L01 原样：白名单加回字符类那一句 | 变红 |
| G1c | L02：日期位改用 `\d` | 变红 |
| G1d | 根名按前缀认 | 变红 |
| G1e | `_BRAIN_AS_OF` 的日期位放宽成任意非逗号 | 变红 |
| G1f / G1g | 已知根名只取一个来源（配置的 / 缺省的） | **存活**（测试世界两名相同，P3-T①） |
| G2a | `freeze.py` 一句只改成单引号（语义不变） | 绿（对照，符合预期） |
| G2b–G2f | 改文字（单引号写）、存变量、直接写 `Frozen(status="missing")`、改 `where`、换行新加 `missing(str(..))` | 全部变红 |
| G3a–G3i | 计数接受布尔、顶层不合规不判 failed、不记 `export_errors`、`run_at` 不查、段 `status` 不查、`drift` 不查、`decision_date` 不进 `top_bad`、布尔字段接受任意非空、ISO 时刻放宽 | 全部变红 |
| G4a | 测试夹具的 `account_minus_control` 改回常数 | 变红 |
| T1 | `td` 用下标 | 变红 |
| T2 | `td` 用日历日差 | 变红 |
| T3 | 纸面 `td` 在抽点前算、取前 n 个 | 变红 |
| T4 | `check_block` 不查 `td` | 变红 |
| T5 | 只要求不减 | 变红（补跑） |
| T6 | 不要求从 0 起 | 变红 |
| T7 | 个股 `td` 不跳停牌日 | 变红 |
| T8 | 日期不在日历上时用 bisect 猜 | 变红 |
| T9 | 元素接受布尔 | **存活**（P3-T②） |
| T10 | 元素接受浮点 | 变红 |
| T11 | 个股块的 `check_block` 不查 `td` | 变红 |
| T12 | 长度不查 | 变红 |
| W1 | `PROGRESS_NOTE` 改回“有效段数” | 变红 |
| W2 | `PAPER_NOTE` 末尾加“稳” | 变红 |
| W3 | `LEDGER_STATUS_BAD` 加“有效” | 变红：只跑禁用词两条时也被包内扫描拦下 |
| W3b | `FREEZE_OTHER` 加“稳” | 变红 |
| W4 | f-string 的固定部分加“胜率” | 变红 |
| W5 | 文档字符串加“稳” | 绿（对照，符合预期） |

- 补充说明：
  - 主变异每个用 `pytest -x` 跑系列测试文件，单个 58–90 秒；
  - T5 第一次因为原串出现两次被脚本跳过，补跑时加了上下文；
  - W3 第一次先被 G3 的等式断言拦下，补跑时只选禁用词两条，确认是包内扫描抓到的。
- 复现方法：建一个 detached 工作树，`cd` 进去，运行 `PYTHONPATH=$PWD python ../../js1g_mutate.py [编号前缀]`。

### ⑥ P3-S 的证据（`js1g_probe2.py`，只用合成数据，14:07 轻跑）

在测试世界的 `status.json` 里塞了这些金丝雀：`n_sections="NSEC_CANARY_/home/x"`、`run_at="RUNAT_CANARY_/home/y"`、`views.n="VIEWS_CANARY_AKIA0123456789ABCDEF"`、`chain.verify_ok="VERIFY_CANARY"`、`n_ok="NOK_CANARY_98765432"`。

- 导出照常发布。`export_errors` 正确记下了 `账本状态 n_ok/n_sections/chain.verify_ok/run_at 格式不对`，`ops/health.json` 也是干净的。
- 但下面这些金丝雀原样出现在下发文件里：
  - `ops/ledger.json` 的 `status_run_at`、`status_verify_ok`、`views_n`；
  - `users/u01/today.json` 的 `system.frozen_sections`、`system.total_sections`。

### 回归（qm-js1g_reg，日志 `~/t030_scratch/logs/capped/js1g_reg.log`）

- 1cf3244 上跑 `tests/v2/test_mobile_export_series.py tests/v2/test_mobile_export.py tests/v2/test_decision_views.py`：**387 passed、2 skipped**，用时 136.66 秒，失败 0，和开发者自测一致。两个 skip 是真实 lake 的只读核对，需要显式打开。
- 收集名单比对（`--collect-only -o addopts=`）：d4f2436 有 363 条，1cf3244 有 389 条。消失 0 条；新增 26 条，正好是 G1、G2、G3（17 个参数）、G4、`td`（4 条）、G8（2 条）的新测试。
- 这一轮没有跑另外两个文件、真实 lake 两条，也没有做试合并。

### 清理

- `wt/g`、`wt/d4`、`wt/mut` 都已经 `git worktree remove`。删之前 status 都是空的：变异逐个还原了，d4 的测试文件也 `checkout` 回去了。`git worktree list` 里已经没有 judge_s1g。
- 删掉了临时的 diff、名单文件和 `inner.sh`。只留下脚本和 `mut_result.json`，放在 `~/c3_scratch/judge_s1g/`，供复现。
- 开发者工作树还是 `v2/export-series` 的 1cf3244，status 为空。
- 没有建分支、提交、push 或 stash；没有动 crontab、integration 和任何服务；没有打开个人目录、U16、holdout8、`llm_external/ledger` 和密钥；没有读真实账本。
