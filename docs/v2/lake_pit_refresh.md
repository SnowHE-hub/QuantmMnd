# lake_pit：快照、刷新、"当前快照"指针（V2 U15）

## 1. 现状（只读摸清）
- **生成**：`scripts/data_pipeline/fetch_fin_versions.py`（T-039；qm-t035 与本仓库同一份，本任务不改它）。
  - Tushare 公开接口 `income`、`balancesheet`、`cashflow`、`fina_indicator`，每只股票每个接口调一次：`ts_code`、`start_date=20190101`、`end_date=20261231`（按公告日过滤）；
  - 字段是 `fetch_fin_versions.SPEC`，三张报表带 `f_ann_date`、`report_type`、`update_flag`，财务指标没有 `f_ann_date`；
  - 接口返回的每一行原样保存，不去重。
  - 10-22 那次：2026-10-22 01:04–12:51，21,036 次调用，2 秒间隔、3 线程；300 只从 T-039 抽样种子复制。
- **目录** `data/lake_pit/`：
  - `raw/<api>/<代码>.parquet`：每个接口 5,559 个文件，含 `_row` 与 `_fetched_at`；
  - 合成表 `income.parquet`（225,486 行）、`balancesheet.parquet`（214,781）、`cashflow.parquet`（240,357）、`fina_indicator.parquet`（253,018）；
  - `manifest.json`（built 2026-10-22T12:53:29，各表行数、股票数、sha256）、`universe.json`（5,559 只）、`_provenance.json`。
- **读取方**（都按固定路径 `data/lake_pit/<表>.parquet` 读，有的写成绝对路径，有的从数据根拼出来）：

| 读取方 | 路径写法 | 读什么 |
|---|---|---|
| 四维 `quantmind/v2/pillars/sources.py` | `common.DATA / "lake_pit"` | 三张报表（`Sources.fin`），财务指标经 `pit_fundamentals`；输入签名记路径、大小、mtime |
| `quantmind/v2/pit_fundamentals.py`（四维与竞技场共用） | `root / "data/lake_pit"` | fina_indicator、income、balancesheet，manifest.json 的 sha256 |
| 竞技场 `arena/daily.py`、`arena/report.py` | `ROOT / "data/lake_pit/manifest.json"` | 只记 manifest 的 sha256 |
| `pillars/audit.py` | `LAKE.parent / "lake_pit"` | A1 审计统计 |
| 助手 `quantmind/v2/pit_versions.py`（`assistant/versions.py` re-export） | `LAKE_PIT` 绝对路径 | 三张报表与财务指标的版本 |
| Line A `tools_data.DataTools(pit_versions=True)` | `lake.parent / "lake_pit"` | 同上（默认关闭） |
| T-039 `docs/work/evidence/T-039/build_fnd_pit.py` | `root / "data/lake_pit"` | 研究脚本 |
| **v4**（`quantmind/v2/regime_v4/`） | **不读** | 没有任何对 lake_pit、`pillars.sources`、`pit_fundamentals`、`pit_versions` 的引用（见 §4 的运行检查） |

## 2. 刷新：`scripts/v2/refresh_lake_pit.py`
- 接口、字段、日期参数、空返回处理、合成方式与 10-22 相同：直接复用 `fetch_fin_versions` 的 `SPEC`、`universe`、`lake_has_rows`、`consolidate`。
  `end_date` 取快照日期那一年的 12-31。
- **只写新快照目录** `data/lake_pit_snapshots/<YYYYMMDD>/`；目录已存在就退出（rc 2）；从不写 `data/lake_pit/`，也不动指针。
- **全部取完才发布**：
  - 先拉到隐藏的暂存目录 `data/lake_pit_snapshots/.staging_<日期>/`，任何读取方都不读它；
  - 全部股票、全部接口都拿到、合成、并通过完整性检查之后，才一次 `rename` 成 `<日期>/`；
  - 完整性检查：每张表的股票数、行数都 ≥ 当前快照的 98%；
  - 缺任何一份就不发布（rc 3）。暂存目录保留，同一日期再运行会续拉缺的部分。
  - 全程约 31 小时，所以要能续跑；中途被打断时不会产生半份快照。
- **限速** ≤ 12 次/分钟：provider 的全局最小间隔设为 5 秒，单线程；每次只尝试一次（`max_attempts=1`），重试也计在内。
- **TLS 错误就停**：异常链里有 `ssl.SSLError` / `SSLError`，或消息里有证书失败字样，就立即停止（rc 4），不重试、不发布，不关证书校验。
  provider 的 `_call` 会把含 "connection" 的错误当作网络抖动重试，可能吞掉 TLS 错误，所以重试由本脚本做，先判断是不是 TLS 错误。
- token：`scripts.backfill_tushare._load_token_into_env()` 从 `api_key.txt` 注入环境变量，不打印；运行记录里没有 token。
- **禁跑时段（给生产让路，11-01 加）**：
  - 本机网络只扛得住约 12～15 次/分钟的 Tushare 调用，刷新单独就占 12 次/分钟，要避开这些生产任务（均为 AEDT）：
    - 00:30～03:00 生产影子 `cron_daily_shadow`（10-26 那次就是 connection reset 失败）；
    - 04:30、07:30 的 V2 每日增量；
    - 07:45、09:45 的 v4 close 取数；
    - 10:30 的 v4 premarket 取数；
    - 11:50 的早盘公告。
  - `--blackout` 默认 `00:15-03:30,04:20-05:30,07:20-08:15,09:35-10:05,10:20-11:00,11:40-12:30`，时区 `--blackout-tz Australia/Sydney`，按当地时间（含夏令时）计；
  - 每次调用之前检查：已经开始的那一次照常做完，进入时段就 sleep 到时段结束再继续。暂存与续拉逻辑不变；
  - 每天禁跑合计 7 小时 20 分钟，可用 16 小时 40 分钟；运行记录里记暂停次数与总时长；`--blackout none` 关闭。
- **停止**：在暂存目录里放一个 `STOP` 文件，当前股票取完之后停（rc 7），暂存保留；同一日期再运行即续拉（开始时删掉 STOP）。
  `--note` 把说明写进这次的运行记录。
- 退出码：0 已发布、2 已存在、3 没取完、4 TLS、5 完整性检查不过、6 试跑、7 按请求停止。
- 用时：全市场 5,559 只 × 4 个接口 ≈ 22,240 次调用，12 次/分钟时纯拉取约 31 小时；加上禁跑时段约 **45 小时**，再加重试轮。

## 3. "当前快照"指针：`scripts/v2/lake_pit_pointer.py`
- 指针就是路径 `data/lake_pit` 本身，**读取代码一行不改**。
- **默认**：`data/lake_pit` 仍是 10-22 的真实目录，当前快照 = 20261022。本任务没有切换。
- **切换**（人工或主控决定）：`python scripts/v2/lake_pit_pointer.py --data-root /home/lenovo/projects/quantmind switch <日期>`
  - 第一次切换时，把原真实目录整体 `rename` 到 `data/lake_pit_snapshots/20261022/`（同一文件系统，不复制不删除，字节和 mtime 不变）；
  - 然后把 `data/lake_pit` 原子替换为指向 `lake_pit_snapshots/<日期>` 的符号链接；
  - 每次切换记一行到 `data/lake_pit_snapshots/_pointer_log.jsonl`；
  - `--dry-run` 只打印要做的操作；`status` 查看当前指向。
- **回退**：`switch 20261022`。
- **为什么用符号链接而不是配置项**：
  - 四维的输入签名（`sources._pit_fina` 的 `inputs_sig`）和产物清单记录了路径字符串、大小与 mtime；
  - 符号链接让路径字符串不变，rename 让大小和 mtime 不变，所以在数据相同时读取方的输出逐字节不变；
  - 换成配置项的话，要改七处读取代码，路径字符串也会变。
- **切换前**：确认没有正在读 lake_pit 的任务（每日运行、四维回填）。
  切到新快照之后，四维、v4、助手只对**之后计算**的日期用新快照；已写出的历史产物不重写（`write_or_compare` 会对已有文件报差异），需要重算历史要另行决定。

## 4. 只换快照路径、数据相同时逐字节不变（对照）
**对照结果（2026-11-01，as_of 2026-10-30，`heavy_run` 4G，峰值 2.4 GB，2 分 10 秒）：全部逐字节相同。**
报告 `docs/v2/lake_pit_switch_check_20261030.json`。

| 对象 | A（指向真实 10-22 目录） vs B（指向 lake_pit_snapshots/20261022 副本） |
|---|---|
| 四维：pillars-v4 features（1,471 行）、scores、veto（201 只否决）parquet | 逐字节相同；清单去掉时间戳后相同。输入签名里 lake_pit 四个文件的路径、大小、mtime、sha256 两边相同 |
| `pit_fundamentals`（253,085 行） | parquet 字节 sha256 相同（65415871…），info 相同 |
| v4：`regime_v4.build.run_day(2026-10-30)` | 产物逐字节相同；运行 v4 的进程**没有 import** `pillars.sources`、`pit_fundamentals`、`pit_versions`、`assistant.versions` |
| 助手 `version_financials` / `version_forecasts` + `DataTools(pit_versions=True)`，7 组（股票, as_of） | JSON 逐字节相同 |
| 产物目录里全部 36 个文件 | 相同 |

- 参考（不是对照的一部分）：沙盒算出的四维 10-30 features / scores / veto 与生产目录里的文件逐字节相同，说明沙盒复现了生产计算。
- v4 的 10-30 文件与生产不同：v4 不读 lake_pit，A、B 两边相同，差异与 lake_pit 无关。可能是生产那份写出之后行情或外盘数据又更新过，这次没有追查。
- `scripts/v2/lake_pit_switch_check.py`：在固定沙盒路径下跑两次，只改 `data/lake_pit` 指向哪里。
  - A：指向真实的 10-22 目录；
  - B：指向 `lake_pit_snapshots/20261022/`，里面是真实文件的 `copy2` 副本，字节、大小、mtime 相同，inode 不同，与第一次 switch 之后的布局相同；
  - 对比四维（as_of 当天的 features / scores / veto 与清单）、`pit_fundamentals`、v4（`regime_v4.build.run_day`）、助手与 DataTools 的输出。
- `tests/v2/test_lake_pit_refresh.py`：
  - 助手与 DataTools 的同类对照（真实数据，轻量）；
  - 刷新脚本的不覆盖、未取完不发布、续拉、限速、TLS 就停；
  - 指针的切换与回退（字节和 mtime 不变）；
  - 快照差异的分类。

## 5. 刷新频率与触发（建议；**没有装 cron**，由主控问用户）
- 更正主要出现在：
  - 定期报告披露截止之后：4 月底（年报、一季报）、8 月底（半年报）、10 月底（三季报）；
  - 下一年年报附带的追溯调整（Judge P6.1-U2：更正版的生效窗口中位数约 8–11 个月）。
- 建议：**每月一次**，并在每个披露截止日之后一周内各加一次（约 5 月上旬、9 月上旬、11 月上旬）。
  一次全量约 31 小时，所以不宜更密。
- 触发方式：人工或主控运行
  `bash /home/lenovo/c3_scratch/capped.sh lakepit-<日期> 1800M "cd <仓库> && PYTHONPATH=. python scripts/v2/refresh_lake_pit.py --data-root /home/lenovo/projects/quantmind --date <日期>"`
  （内存峰值在合成那一步，不到 2 GB）。
- 发布之后：
  1. 跑 `scripts/v2/lake_pit_diff.py --old data/lake_pit --new data/lake_pit_snapshots/<日期>` 看新增了哪些更正版本；
  2. 由主控决定是否 `switch`。
  - 切换会改变之后计算的四维 / 助手结果，属于数据口径变化。
  - 正在进行的预登记评估（例如 T-054 下一轮）要在预登记里写明所用快照日期（T-054.md 已知偏差一节的条件 2）。
- 如果要装 cron（用户批准后），建议的一行：每月 1 日 02:00（`0 2 1 * *`）运行上面的命令，日期取当天。
  每日运行在交易日收盘后，31 小时的拉取会跨过一次，但它只占 Tushare 的少量额度（12 次/分钟），不读写每日运行的文件。

## 6. 本次刷新（20261101）
- 第一次运行 11-01 17:53 起，代码 fc4f7f7，还没有禁跑时段。
  - 18:09:40 在一只股票（000047.SZ）取完之后，用 `systemctl --user stop` 停下，原因是加禁跑时段给生产让路；
  - 停的时候已有 168 个 raw 文件，没有残留的 `.tmp`；
  - 被直接停掉的进程不会写运行记录，所以停止的经过写在续跑那次的 `--note` 里。
- 18:09:43 用同一日期 20261101 续跑，代码 63934e6，带禁跑时段，单元仍叫 `qm-beta2-lakepit`。
  - 这不算重跑：暂存目录本来就设计成可续拉，已有的 raw 文件照用；
  - 运行记录 `.staging_20261101/_runs.json` 的 `note` 写明了中途停过一次和原因。
- 预计主轮取完约 **2026-11-03 15:30 AEDT**：剩余约 22,075 次调用 × 5 秒，跳过每天的禁跑时段；
  之后是重试轮（每轮先等 120 秒）、合成与完整性检查，再原子发布 `data/lake_pit_snapshots/20261101/`。
  发布之后不会切换指针。
- 完成后补：新快照比 10-22 多出的更正版本、受影响的 (代码, 报告期) 组数（`scripts/v2/lake_pit_diff.py`）。
