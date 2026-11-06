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

## 一天的结果（on 模式）

| status | cron.log | V2 | 含义 |
|---|---|---|---|
| `ALL DONE <时间>` | ` done <D>` | 开工 | 全部成功 |
| `ALL DONE <时间> PARTIAL <明细>` | ` done <D>`，之后 `STALE <D> partial <明细>` | 开工 | 关键成功，部分陈旧 |
| `CORE DONE <时间> HOLD_V2 <明细>` | `HELD <D>`，之后 `STALE <D> core_only <明细>` | 暂缓 | 线 A 正常，V2 用这些数据会算错 |
| 没有 | ` FAILED <D>` | 不开工 | 关键步骤失败 |
| 没有 | `UNKNOWN <D>` | 不开工 | 查不到单元状态，下一次运行再判定 |

status 最后一行是 `RESULT <判定> <明细>`，`freshness` 文件是健康检查读的同一份结论。明细里 `stale=接口@日期` 是该接口最后一次全部成功的 END，
`soft=步骤:原因` 是失败的软数据步骤，`KEY=formal:...`、`KEY=ledger:...` 是决策日要看的产物没有出来。

## HELD 日的补算

选择：**由生产放行，V2 走已有的缺口补齐，不改 V2、不写第二条路径。**

下一次运行如果否决用的数据都干净，在写自己的 ALL DONE 之前，往 HELD 那天的 status 补一行 `ALL DONE <时间> RELEASED by <END>`，
cron.log 记一行 `RELEASED <D> for V2 ...`。之后 `daily_v2.sh` 的缺口模式按日期顺序建 D、D+1，特征、评分、`regime_D` 都建。

为什么这样选：

- `--allow-failed-days` 只补特征和评分，不补 `regime_D`；走人工时这一天的态势就缺了。放行走的是正常的 `daily` 步骤。
- 必须赶在 V2 建 D+1 之前。`daily_v2.sh` 只看最大已建日期，建过 D+1 之后 D 不再被提起，所以写进手册靠人记不可靠。
- V2 不用改。`production_done`、`daily_v2.sh`、`v2_watchdog.sh` 都认 status 里的 `^ALL DONE`。
- 晚一天建不会看到后面的数据：V2 按 `avail <= D`、`trade_date <= D` 过滤。迟到的修订会进来，和平时的 `--refresh-recent` 同一性质。

放行不了的情况：

1. **连续暂缓**：放行等到第一次干净的运行，这段时间 V2 整段都不走。
2. **cninfo 暂缓超过 3 天**：每日只重抓最近 4 天，更早的公告没补。cron 的放行输出写在 END 的 status（`manual <D>`）。先手工补巨潮元数据，再运行：
   ```bash
   python scripts/line_a/rel_gate.py release --log-dir ~/t030_scratch/logs/daily --end <今天的 END> --cn0 <D>
   ```
3. **V2 已经建过 D 之后的日子**（人工跑过、或放行时已经晚了）：放行后单独补这一天，不要用 `--allow-failed-days`，那样缺 `regime_D`：
   ```bash
   bash scripts/v2/daily_v2.sh --from <D> --to <D>
   ```

第 2、3 条的命令没有实跑过，第一次用时先 `--dry-run`。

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
