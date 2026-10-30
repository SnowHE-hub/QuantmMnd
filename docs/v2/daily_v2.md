# V2 每日增量软步骤（D3a）

- 代码：`quantmind/v2/pillars/daily.py`（步骤与判定）、`scripts/v2/daily_v2.sh`（入口：套 `capped.sh` 3G，CPU）；测试 `tests/v2/test_pillars_daily.py`（离线、临时目录）。
- 作用：每个交易日在**生产日运行之后**，把 V2 的前瞻数据往前推一天（产物根目录 `data/line_a_v2/v2/`）：
  1. 公告分类缓存补到 D（`ann_events`，只分类缓存里没有的日子）；
  2. pillars-v4 四维特征（`pillars/features/pillars-v4-2026-10-25/<D>.parquet` + 清单）；
  3. pillars-v4 评分与否决（`pillars/scores/pillars-v4-2026-10-25/<D>.parquet` / `.veto.parquet` + 清单）；
  4. regime-v3 标注延长到 D（`regime/regime-v3-2026-10-25/regime_<D>.parquet` + 清单），并核对 D 之前已有日期的标签与上一份**逐位相同**；
  5. 当日清单 `data/line_a_v2/v2/daily/<D>/manifest_<时间>.json`：每步 rc、耗时、错误与回溯、输入文件 sha256、代码提交号与实际加载代码的 blob 哈希。
- V2-A5-fwd（前瞻验证）和以后的 V2-A5b 依赖这里每天产出的评分与态势。

## 规则（软步骤）
1. **只在生产日运行完成之后跑**：完成标记 = `~/t030_scratch/logs/daily/<YYYYMMDD>/status` 里的 `ALL DONE`，或 `cron.log` 里的 `done <D>`
   （`qm-t035/scripts/line_a/cron_daily_shadow.sh` 在 ALL DONE 后写这一行）。没完成：`--wait-minutes N` 内每分钟看一次，到时仍没完成就退出（rc 3），什么也不写。
   不读写生产目录（`qm-t035`、`~/qm_fwd_root`），只读数据湖、价格面板、每日运行的 F2（研究池）。
2. **失败只记录**：每一步单独 try，失败写进清单，后续不依赖它的步骤照常跑（评分依赖特征：特征失败时评分记为 skipped）；最后整体 rc = 1。不影响、不修改生产日运行。
3. **只写新路径、不覆盖**：同日产物已存在时重新计算并逐位比对——相同则记 `identical` 跳过；不同则把新结果另存为 `<名>.conflict-<时间>.parquet`、该步失败，两份都保留，由人决定。
4. **补跑**：`--from D1 --to D2` 按交易日顺序补；遇到某天生产运行还没完成就停在那一天（后面的不跑，不跳天）。
5. 内存：`capped.sh` 3G 单元，单元名带时间戳（`qm-alpha-daily-v2-<时间>`），日志 `~/t030_scratch/logs/capped/<单元>.log` 不同名覆盖。实测单日约 70 秒（10-23：公告 4.5 s、特征 40 s、评分 0.5 s、态势 24 s），在 3G 上限内完成。

## 用法
```bash
bash scripts/v2/daily_v2.sh                                   # D = cron.log 里最近一次 "done" 的日期
bash scripts/v2/daily_v2.sh --as-of 2026-10-26 --wait-minutes 180
bash scripts/v2/daily_v2.sh --from 2026-10-26 --to 2026-10-30  # 补跑
```
退出码：0 全部成功（或非交易日）；1 有步骤失败（看当日清单）；3 生产日运行未完成、没有执行。

## 建议的定时方式（**没有安装**；crontab / systemd timer 是持久配置，需要用户同意，由主控去问）
- 方案 A（推荐）：独立的 cron 行，在生产日运行通常完成之后：
  `30 4 * * 2-6 bash /home/lenovo/projects/qm-t035/scripts/v2/daily_v2.sh --wait-minutes 240 >> /home/lenovo/t030_scratch/logs/daily/v2.log 2>&1`
  （生产运行 00:30 开始、近几天 02:51–06:36 完成；04:30 起最多再等 4 小时；周二到周六处理前一个交易日。路径以合进 main / qm-t035 之后的位置为准。）
- 方案 B：挂在 `cron_daily_shadow.sh` 写出 `done <D>` 之后调用（要改生产脚本，属于主控的文件域）。
- 两种方式都只会读取生产产物；生产运行失败或没跑时，本步骤 rc 3 退出、不写任何东西。

## 2026-10-23 实跑核对（2026-10-26，提交 68fe76d）
- 命令：`bash scripts/v2/daily_v2.sh --as-of 2026-10-23`；单元 `qm-alpha-daily-v2-20261026T123447`，rc 0。
- 清单 `data/line_a_v2/v2/daily/2026-10-23/manifest_20261026T123557.json`：ann rc 0（缓存已全，新写 0 天）；features rc 0 `identical`（1470 行，29 个输入签名）；
  scores rc 0 `identical`、veto `identical`（201 只否决）；regime rc 0 `identical`（态势 liquidity_crisis；目录里没有更早的 regime-v3 文件，前缀核对这次没有触发）。
- 全部产物目录里没有 `conflict` 文件 → 每日脚本的结果与回填产物逐位相同。
- 2026-10-26 是第一个前瞻交易日：生产日运行写出 `done 2026-10-26` 之后执行（届时前缀核对会对 regime_2026-10-23 逐位比较）。

# 早盘公告增量刷新（D3b）

- 代码：`quantmind/v2/pillars/ann_refresh.py`、`scripts/v2/premarket_ann.sh`（套 `capped.sh` 3G，CPU）；测试 `tests/v2/test_pillars_ann_refresh.py`（离线：假公告分区、假日历、临时目录）。
- 作用：交易日 D 开盘前，把"上一交易日收盘后到 D 09:00（北京时间）"新可用的巨潮公告分类，并单独列出事件否决命中，供 D1 盘前作战页面显示"盘前新公告"。
  **D1 的代码没有改**（Delta 的文件域），由 Delta 以后按下面的字段接入。

## 规则
1. 输入只读巨潮元数据分区 `data/lake/text/cninfo/_parts/<YYYYMMDD>.parquet`（qm-t031 的回补和每日运行写入；不改 `run_cninfo_meta.sh`），读上一交易日到 D 的每个自然日分区。
2. 时点用平台的 `announcementTime`（毫秒；带时分秒；实测口径、非官方定义，Grok 核查结论），缺失时退回 `publish_ts_bj`。
   窗口 = 按 A1 规则 2（`common.avail_cninfo`，盘中截止 15:00）**首个可用交易日 = D**，且带时分的公告时间 **≤ D 09:00:00**：
   - 上一交易日 15:00:00 之后（15:00:00 本身算盘中，不进）、周末 / 节假日、D 当天 00:00–09:00:00 的带时分公告 → 进；
   - 只有日期（00:00:00）的公告按"次日可用"：日期早于 D → 进；日期就是 D → 次日可用，不进（计入 `date_only_dated_today_deferred`）；
   - D 当天 09:00 之后的带时分公告 → 不进（计入 `timed_after_cutoff`）。
3. 只用 `fetched_at ≤ D 09:00` 的抓取记录（之后才抓到的当时不可知，计入 `fetched_after_cutoff`），所以同一天重跑结果可复现；
   同一公告多次抓取按 `announcementId` 去重，保留截止前最后一次，`n_fetches` 记次数。
4. 分类器：与旁路相同的 MacBERT（`configs/line_a_v2/ann_classifier.json`，全量、不加 pillars 缓存用的预筛）。`--classifier auto`（缺省）时，
   可用内存 < 2000 MB 就改用标题规则；模型加载失败也自动降级到规则。两种情况都在每行 `source` = `rule` 和清单 `classifier.mode / reason` 里标明。
   分类器本身抛错时：标题照样输出、分类列为空，清单 `classifier.mode = failed` 加错误，rc 1。
5. 否决判定与 pillars-v4 完全相同（`events.ann_flags`）：`veto_investigation`（类型 investigation 或标题含"立案"，排除结案 / 撤销等）、
   `veto_delisting_risk`（类型 delisting_risk，非"解除"阶段，排除"不触及"等）；另加 `st_warning`（类型 st_change 且非解除，**提示，不是否决**）。
   三者任一命中的行另存 `veto_<时间>.parquet`，清单 `veto_hits` 也列出。
6. 只追加：每次运行新写一组 `premarket_ann/<D>/ann_<时间>.parquet`、`veto_<时间>.parquet`、`manifest_<时间>.json`（时间重复就加序号），从不覆盖；
   D1 取该日目录里时间最新的一组。非交易日直接退出 0。

## 产物字段（`ann_*.parquet`；`veto_*.parquet` 是它的子集，字段相同）
| 字段 | 含义 |
|---|---|
| announcementId | 巨潮公告 id（去重键；证据 id 写作 `cninfo:ann:<id>`，与 pillars 否决一致） |
| ticker / sec_code / sec_name | ts_code（如 600001.SH；非 A 股为空）/ 巨潮证券代码 / 抓取时的简称 |
| title | 公告标题 |
| announcement_time_ms | 平台 announcementTime（毫秒） |
| publish_ts_bj | 北京时间（无时区），由 announcement_time_ms 换算 |
| has_time | 是否带时分（False = 只有日期，按次日可用） |
| ann_day / avail | 公告日期 / 首个可用交易日（窗口内恒为 D） |
| fetched_at / n_fetches | 截止前最后一次抓取时间（北京时间）/ 截止前抓到的次数 |
| event_type / types / stage / importance / is_summary_or_meta | 分类结果，与旁路 `AnnClass` 同义（types 用 `\|` 分隔；importance：major / watch / routine） |
| source | `model:<版本>`、`model:<版本>+rule`（14 类以外的类型用规则补）或 `rule`（降级） |
| veto_investigation / veto_delisting_risk | 事件否决命中（与 pillars-v4 同一判定） |
| st_warning | ST / 风险警示类提示（不是否决） |
| in_pool_prev | 是否在上一交易日的研究池里（取不到研究池时为空，清单 `pool.error` 说明） |
| adjunct_url | 巨潮 PDF 相对路径（`http://static.cninfo.com.cn/` + 该值） |

清单 `manifest_*.json` 主要字段：`date`、`prev_trading_day`、`cutoff_bj`、`rc`、`counts`（读入、截止后抓到、去重后、窗口内、延后的只有日期公告、09:00 后公告）、
`latest_fetch_bj`（截止前最后一次抓取，**D1 应显示"数据截至"**）、`classifier`、`pool`、`inputs`（每个分区的 sha256；缺分区为 null）、`outputs`、`veto_hits`、`error`。

## 数据覆盖的现实限制
qm-t031 的定时任务是历史回补（`--end 2026-10-16`）；10-17 之后的分区是另外写入的（从 `fetched_at` 看，每个交易日当晚约 22:50 北京时间抓一次，像是每日运行）。
所以 08:50 运行时，上一交易日约 22:50 之后、周末和 D 当天凌晨的公告**多半还没有抓到**：产物只覆盖已抓到的部分，`latest_fetch_bj` 如实给出。
要覆盖整个窗口，需要在 08:30 前后补一次元数据抓取（不在本任务范围，没有改抓取；需要的话由主控安排）。

## 用法与建议的运行时间（**没有安装**定时任务）
```bash
bash scripts/v2/premarket_ann.sh                        # D = 今天（北京时间）
bash scripts/v2/premarket_ann.sh --date 2026-10-26 --classifier rule
```
退出码：0 成功（含规则降级）；1 读取或分类失败（看清单）。实测（10-26，模型模式）约 75 秒、3G 上限内。
- 建议：交易日北京时间 08:50 运行。本机时区是悉尼（夏令时 +11，比北京快 3 小时），即本地 11:50：
  `50 11 * * 1-5 bash <仓库>/scripts/v2/premarket_ann.sh >> /home/lenovo/t030_scratch/logs/daily/premarket_ann.log 2>&1`
  （悉尼夏令时结束后（4 月初起）北京比悉尼慢 2 小时，要改成 10:50；或者在 crontab 里设 `CRON_TZ=Asia/Shanghai` 后写 `50 8 * * 1-5`。非交易日脚本自己退出 0。）

## 2026-10-26 早盘实跑
- `bash scripts/v2/premarket_ann.sh --date 2026-10-26`：第一次 `20261026T124221`（提交前的代码），第二次 `20261026T124850`（提交 9fff0c7；只改了清单里布尔值的写法）。
  两次都是 rc 0、模型模式（macbert-x4v2.2，可用内存 9.8 GB），`ann_*.parquet` 逐位相同；两组都保留（只追加）。
- 输入：只有 10-23 分区（1765 条，最后抓取 2026-10-23 22:51:46 北京时间）；10-24 至 10-26 没有分区（10-23 约 22:50 之后、周末、10-26 凌晨的公告都还没抓到）。
- 窗口内 1750 条（其中 1615 条只有日期、135 条带时分且在 10-23 15:00 之后；15 条 10-23 盘中公告不进）；在 10-23 研究池里的 535 条。
- 否决命中 4 条，都是 `veto_delisting_risk`：元道退、*ST康佳A（同时 st_warning）、*ST萃华、*ST卓然；立案 0 条。
- 产物：`data/line_a_v2/v2/premarket_ann/2026-10-26/{ann,veto,manifest}_20261026T124850.*`（D1 取最新一组）。
