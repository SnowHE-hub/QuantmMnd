# 每日运行的分级（决策日不缺席）

代码：`scripts/line_a/rel_gate.py`（分级表和理由都在里面）、`daily_shadow.sh`、`cron_daily_shadow.sh`。
回放：`docs/work/evidence/REL/rel_replay.py`。验收：`docs/v2/judge/REL.md`（V2 集成分支）。

## 模式

写在 `~/t030_scratch/logs/daily/reliability_mode`，不用改 crontab，下一次运行生效。文件缺失或内容认不出时是 `shadow`。

| 模式 | 行为 |
|---|---|
| `off` | 与改动前相同，重跑时覆盖步骤日志 |
| `shadow` | 执行序列、status、cron.log 不变；新规则的判定记到 `rel_shadow.log`；重跑保留旧步骤日志 |
| `on` | 按分级运行 |

切 on 的前提见验收报告第 4 节。在没有 `qm-daily-*` 运行时切，不要在 4-30、8-31、10-31 附近第一次切。回退写 `shadow` 或 `off`。

**回退前先看有没有 HELD 日。** 放行只在 on 模式发生。还有 CORE DONE 没放行的日子时回退，`daily_v2.sh` 下一次把它记成 `not_done` 跳过（rc 4），
建完后面的日子后这一天不再被提起，这一天就丢了。查法（`/dev/null` 防止没有 CORE DONE 时 grep 等标准输入，它自己总在 `-L` 的结果里，所以再滤掉）：
`grep -L '^ALL DONE' $(grep -l '^CORE DONE' ~/t030_scratch/logs/daily/2*/status) /dev/null | grep -v '^/dev/null$'`。
有输出时，等一次干净的 on 运行放行之后再回退；等不了就按下面“放行不了的情况”第 3 条补，并接受它是事后补算。

## 一天的结果（on 模式）

| status | cron.log | V2 | 含义 |
|---|---|---|---|
| `ALL DONE <时间>` | ` done <D>` | 开工 | 全部成功 |
| `ALL DONE <时间> PARTIAL <明细>` | ` done <D>`，之后 `STALE <D> partial <明细>` | 开工 | 关键成功，部分陈旧 |
| `CORE DONE <时间> HOLD_V2 <明细>` | `HELD <D>`，之后 `STALE <D> core_only <明细>` | 暂缓 | 线 A 正常，V2 用这些数据会算错，或放行失败 |
| 没有 | ` FAILED <D>` | 不开工 | 关键步骤失败 |
| 没有 | `UNKNOWN <D>` | 不开工 | 查不到单元状态，下一次运行再判定 |

status 最后一行是 `RESULT <判定> <明细>`，`freshness` 文件是健康检查读的同一份结论。明细里 `stale=接口@日期` 是该接口最后一次全部成功的 END，
`soft=步骤:原因` 是失败的软数据步骤，`KEY=formal:...`、`KEY=ledger:...` 是决策日要看的产物没有出来，
`hold=release-failed`、`hold=gate-error` 是放行或判定脚本失败，`manual=<D>` 是要人工处理的 HELD 日。

## HELD 日的补算

选择：**由生产放行，V2 走已有的缺口补齐，不改 V2、不写第二条路径。**

下一次运行如果否决用的数据都干净，在写自己的 ALL DONE 之前，往 HELD 那天的 status 补一行 `ALL DONE <时间> RELEASED by <END>`，
cron.log 记一行 `RELEASED <D> for V2 ...`。之后 `daily_v2.sh` 的缺口模式按日期顺序建 D、D+1，特征、评分、`regime_D` 都建。

放行失败时（例如磁盘满），END 也写 CORE DONE（明细里 `release-failed`），V2 继续等，下一次干净运行把它们一起放行。

为什么这样选：

- `--allow-failed-days` 只补特征和评分，不补 `regime_D`；走人工时这一天的态势就缺了。放行走的是正常的 `daily` 步骤。
- 必须赶在 V2 建 D+1 之前。`daily_v2.sh` 只看最大已建日期，建过 D+1 之后 D 不再被提起，所以写进手册靠人记不可靠。
- V2 不用改。`production_done`、`daily_v2.sh`、`v2_watchdog.sh` 都认 status 里的 `^ALL DONE`。
- 晚建不看后面的日期：V2 按 `avail <= D`、`trade_date <= D` 过滤。

**但晚建不等于当时建。** Judge 用真实代码重算，与当时写出的文件逐列比：

| 比对 | 不同的值 | 否决 | 合成分秩相关 | 前 50 重合 |
|---|---|---|---|---|
| D=11-05，晚 1 个快照 | 4 / 135,240 | 600865.SH 的减持否决消失（上游删了这条记录） | 0.99997 | 50 |
| D=10-30，晚 5 个交易日，跨过全市场对账 | 5,083 / 135,332，含 729 只股票的基本面列 | 同上 1 条 | 0.9964 | 48 |

差异有两个来源：对账之后湖里才有的财报（按过滤规则是 D 之前已公告的，没有逐行核对公告日；当时的系统没有这些数据，属于“当时跑不出来的结果”），
和上游事后删改的记录（当时有效的否决在晚建时消失）。HOLD 落在截止日之前、下一次干净运行正好是对账日时，差异最大。

所以晚建的日子要能认出来。V2 的运行清单和 `daily/<D>/production_status_*.json` 记 `released_by`，这只是来历记录。
A5-fwd 用客观判据：特征清单里的每日事件快照日期不等于 D 就是晚建，主分析排除、敏感性分析纳入（`docs/v2/prereg/A5_fwd_released_days_addendum.md`）。

放行不了的情况：

1. **连续暂缓**：放行等到第一次干净的运行，这段时间 V2 整段都不走。
2. **cninfo 暂缓超过 3 天**：每日只重抓最近 4 天，更早的公告没补。cron.log 每次非暂缓运行写 `MANUAL <D>`，RESULT 和 freshness 带 `manual=<D>`（当晚本身暂缓时不放行，也就没有这条提醒），
   当天算 partial。END 照写 ALL DONE，所以 V2 会把 D 跳过（rc 4），后面的日子照建，这一天要走第 3 条。先手工补巨潮元数据，再运行：
   ```bash
   python scripts/line_a/rel_gate.py release --log-dir ~/t030_scratch/logs/daily --end <D 的下一个交易日> --cn0 <D>
   ```
   `--end` 不能写今天：`release` 会放行 END 之前所有 HELD 日，包括数据还没好的日子。D 之前还有 HELD 日时，从早到晚逐个处理。
3. **V2 已经建过 D 之后的日子**（人工跑过、或放行时已经晚了）：放行后单独补这一天，不要用 `--allow-failed-days`，那样缺 `regime_D`：
   ```bash
   bash scripts/v2/daily_v2.sh --from <D> --to <D>
   ```

第 2、3 条的 `release` 和 `--from` Judge 用真实 `daily_v2.sh` 加替身单元实跑过，“手工补巨潮元数据”这一步没有实跑。第一次用时仍先 `--dry-run`。

## 已知的缺口

- **旁路事件队列会漏一天**。`event_monitor.scan` 只取 `ann_date == as_of` 的行。接口陈旧的那天，当天的结构化事件进不了旁路，数据补齐后也不补，
  因为 last_end 已经前进，D 不再重跑。影响研究优先级和正式日报的持仓提示，不影响评分、账本、否决（V2 否决按窗口取，会在 D+1 看到）。
  量级（2026-09 起）：forecast 的 major 事件日均 1.9 条，1% 以上减持日均 17.7 条。没有补回看：`scan` 的结果进任务键，改它要动每日产物；
  巨潮标题这条路（`scan_cninfo`）多数重大事件会重复命中。看到 `STALE` 行里有 forecast、express、stk_holdertrade、repurchase、share_float、top_list、block_trade
  时，要查当天事件请直接查事件表。
- **formal、ledger 在 ALL DONE 之后**。失败时 30 秒后再试一次，还失败只记 `KEY=`，不算 FAILED，也没有夜间补跑。看到 `KEY=` 要人工：
  `END_OVERRIDE` 不会重跑（END 不大于 LAST），直接跑 `python -m quantmind.line_a.formal --as-of <D> --data-root <根>`。
- **巨潮触发源不在 qsince 里**：cninfo 失败当天的定期报告触发要等轮换对账。改动之前也是这样。
- **`sb_merge`、`qlib_dump`、`fwd_root` 中途被杀**：重跑会拒绝覆盖，当晚重试救不回，要人工清掉半成品。
- **`trade_cal_sse_future.parquet` 到 2027-12-31**：之后接口失败会被当成休市，到时要更新。
