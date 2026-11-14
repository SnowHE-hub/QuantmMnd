# 更早的冻结：验证报告和建议的 crontab 行（主控裁决 D5）

2026-11-14。**没有改 crontab，没有装任何东西。** crontab 只有站长能改；这里只有验证结果和一行建议。

## 1. 要验证的三件事和结论

| # | 问题 | 结论 | 怎么验证的 |
|---|---|---|---|
| 1 | 周六早上运行，冻结的是不是周五这个决策日 | 是。5 段全部 `ok`，都不是补建 | 在真实账本的副本上、用假时钟跑真的冻结（第 2 节） |
| 2 | 周一到周五 08:30 运行时，当天的生产还没有 `done`，会不会起单元 | **现有的 `decision_ledger_daily.sh` 会起**：它不看生产完成没有。所以新加了一个包装脚本 `scripts/v2/decision_ledger_early.sh`，生产没 `done` 就直接退出，不起任何单元 | 读脚本；包装脚本和就绪检查有测试（第 3 节） |
| 3 | 内存峰值 | 冻结 822 MB，打分 664 MB，校验 128 MB | 同第 1 条那次运行，量的是每一步进程自己的 `VmHWM`（第 2 节） |

## 2. 在账本副本上跑的那一次

- **时间**：悉尼 2026-11-14（周六）06:05，夜间生产 03:54 写下 `done 2026-11-13` 之后。经 `heavy_run.sh`（上限 4G）排队运行，开跑前确认没有 `daily_shadow` 和 `qm-daily-*`。
- **做法**：把生产账本的 `chain.jsonl`、`head.json`、`status.json` 只读复制到 `~/c3_scratch/app_b1/d5/led/`。冻结用的是账本自己的 `freeze_auto`，账本目录换成这个副本，时钟换成假的“悉尼周六 08:30”。数据源是生产产物，只读。生产账本、生产单元、crontab 都没有碰。脚本是 `~/c3_scratch/app_b1/b4_d5.py`，输出在同目录的 `d5/*.out`。
- **副本的起点**：39 条，最后一个冻结过的决策日是 2026-11-12（周四）。周五的还没有冻结：现有的三行 crontab 只在周一到周五跑，周五的产物周六凌晨才出来，要等到周一。

| 步骤 | 结果 | 峰值常驻内存 |
|---|---|---|
| 冻结 | 决策日 **2026-11-13（周五）**。新增 5 条冻结事件：`paper_orders` 0 条、`veto` 207 条、`brain` 2 条、`premarket` 10 条、`paper_diagnosis` 101 条。全部 `ok`，`backfilled = false`。结果可见时刻 2026-11-16（周一）北京 09:25 | 822 MB |
| 打分 | 写了 7 条打分事件，没有挂起的 | 664 MB |
| 校验 | 通过，共 51 条 | 128 MB |

读这三个数要知道的：

- 只有这一次的样本。冻结的 822 MB 与 B1 时从运行记录里看到的采样峰值 889 MB（11 次运行的最大值）是一个量级。打分和校验的数以前没有量到过（运行记录里的采样值是 5 MB，那是因为它们跑得比采样间隔短）。
- 打分的内存随到期的格子多少变化。这一次到期的不多（7 条）。脚本给打分的上限是 3G。
- 顺带核对了一件事：`brain` 段这次冻结到了 2 条。11-09 那天它是 `missing`（找错了数据根），那个问题在 `8e27022` 里修过，这里看到的是修过之后的行为。

## 3. 生产没完成时不起单元

现有的 `decision_ledger_daily.sh` 一上来就起冻结的单元（上限 2G，不排重任务锁）。08:30 时夜间生产有时还没完成：`cron.log` 里最近几个完成的夜晚，完成时刻有 12:15、12:19 这样的（B1 时看到的），11-14 这一夜是 00:39 失败、03:54 重试成功。生产没完成时源文件不齐，冻结冻不到有用的内容，还会在生产占着内存的时候再占 0.8 GB。

所以加了两样东西，都在仓库里，都没有装：

- `quantmind/v2/decision_ledger/ready.py`：算出“现在已经收盘的最近一个交易日”，看 `cron.log` 里有没有它的 `done`。`FAILED`、`HELD`、`STALE` 都不算完成。退出码 0 是完成了，3 是还没有。
- `scripts/v2/decision_ledger_early.sh`：先跑上面的检查。没完成就退出（退出码 0，日志里一行 `production not done yet, no unit started`），不起单元、不拿锁、不写账本。完成了才原样调用 `decision_ledger_daily.sh`。

它不改 `decision_ledger_daily.sh`，现有的三行 crontab 照旧直接调那个脚本。

测试（`tests/v2/test_decision_users.py`）：

- `test_ready_check_picks_friday_on_saturday_and_needs_done`：假时钟。周六、周日、周一早上（开盘前）都指向周五；周二早上指向周一；只有 `done` 算完成。
- `test_early_script_starts_nothing_when_production_is_not_done`：检查返回“没完成”时每日脚本没有被调用；返回“完成”时被调用，退出码原样传回；判断不了时退出码 2，也不调用。

**没有验证的**：包装脚本没有在真实的工作日 08:30 跑过。上面是用假时钟和替身测的逻辑，加上周六那一次真的冻结。

## 4. 建议的 crontab 行

主控裁决 D5：先只加 08:30 一行，不加 06:30。

```
30 8 * * 2-6 XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus QM_HEAVY_LOCK=/home/lenovo/c3_scratch/heavy.lock bash /home/lenovo/projects/qmv2-integration/scripts/v2/decision_ledger_early.sh >> /home/lenovo/t030_scratch/logs/daily/decision_ledger.log 2>&1
```

- 时间是悉尼本地时间，对应北京 05:30（夏令时）。结果可见是北京 09:25，所以冻结比现在早大约三小时。
- 星期写 `2-6`（周二到周六）：每个 A 股交易日的产物都在悉尼的第二天凌晨出来，周五的在周六。周一早上不需要：周五的已经在周六冻结过了，而且现有的周一 11:20 那一行还在。写成 `1-6` 也无害，周一那次只会发现没有新东西可冻结。
- 环境变量的写法照抄《执行计划》里给的现有三行。**装之前请对一下现有那三行的实际写法**，以它们为准。我看 crontab 时只看了时间和脚本名。
- 调用的是包装脚本，不是 `decision_ledger_daily.sh`。
- 路径是 `qmv2-integration` 检出。包装脚本和 `ready.py` 要先合进那个检出，这一行才有东西可跑。
- 现有的三行（周一到周五 11:20、12:21、12:24）不动。它们是兜底：08:30 时生产没完成的日子，仍然靠它们。

## 5. 装之前和装之后

- 装之前：B4 过 Judge；代码合进 `qmv2-integration`；手工跑一次 `bash scripts/v2/decision_ledger_early.sh`，看日志里那一行是“not done”还是“production done”，与当时的实际情况对得上。
- 装之后第一个交易日早上：`python -m quantmind.v2.decision_ledger status` 里冻结时刻早于悉尼 09:00；`verify` 退出码 0。
- 更早冻结的代价是可能赶上产物不完整。账本已有两道保护（D1 事后改动 3、4）：缺态势时记 `missing` 不记 `ok`，下次再试；截止前重算，和冻结版不同就追加 `drift`。包装脚本加了第三道：生产没 `done` 不冻结。
- 回滚：从 crontab 里删掉这一行。已经写进账本的冻结事件不受影响。
- 观察一周：`decision_ledger.log` 里 08:30 那一次每天是哪种情况；夜间生产的完成时刻有没有变晚（裁决里的 A9：变差不超过 5 分钟）。06:30 那一行等观察之后再定。
