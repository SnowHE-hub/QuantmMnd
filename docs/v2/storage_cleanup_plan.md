# 存储清理计划（T0.4 Housekeeper）

- 盘点时间：2026-10-25 02:45–06:30（悉尼时间）。**全程只读**：没有删除、移动、改名、覆盖任何数据文件；唯一写入的是 `/home/lenovo/c3_scratch/` 下的盘点脚本、输出，以及本文件。
- 口径：除特别标注外，大小用 **GB = 10^9 字节**（脚本 `find -printf %s` 统计）；`du -h` 的 G 是 GiB（约小 7%）；Windows 侧 PowerShell 的数字是 **GiB**，已标注。
- 本文件**未提交 git**。结论措辞为"建议"，验收由 Judge 做。
- 证据文件（均在 WSL）：`/home/lenovo/c3_scratch/hk2_out/*.txt`（本次重跑的盘点输出）、`/home/lenovo/t030_scratch/logs/capped/hk_evf2.log`（旧快照可重建性检验，rc=0）、`hk_bk.log` / `hk_ev.log`（被重启打断的上一轮 Housekeeper 在 02:24–02:40 产出的日志，**原样复用，本轮未重算**，用到处会标注）。

---

## 0. 被中断作业 `qm-hk_evf` 有没有往数据根写东西？——没有

| 检查 | 结果 |
|---|---|
| 脚本 `/home/lenovo/c3_scratch/housekeeper_events_filter.py` 里有无写操作 | `grep -nE "open\(.*['\"][wa]\|to_parquet\|write_\|mkdir\|remove\|rename\|shutil\|os.system\|subprocess\|unlink\|\.save"` 无命中：只 `pq.ParquetFile(...).iter_batches` 读 parquet、`json.load` 读 manifest、`print` 到 stdout；stdout 由 `capped.sh` 重定向到 `~/t030_scratch/logs/capped/hk_evf.log`（仅 196 字节，1 行：moneyflow 20261009 IDENTICAL） |
| 数据根里比脚本更新的文件（脚本 02:34:59 创建，作业 ~02:35–02:42） | `find data -newer 脚本`（排除 `p4/t054_*`）共 68 条，**全部**属于别的进程：`lake/text/news_fwd/*`（cron 每 10 分钟）、`line_a_v2/eval/t054_S5_holdout5/*`（GPU 评测作业）、`line_a_v2/v2/pillars/*`（qmv2-alpha 的 `build_pillars.py ann`）。`data/lake/events/` 下**没有任何**新 mtime |
| 24 小时内 `data/lake` 下的变动 | 只有 `lake/text/{news_fwd,cninfo,cninfo_pdf}`（daily cron 与 cninfo 下载，与本作业无关） |
| 残留临时文件（`*.tmp *.part *.lock *~`） | 无 |
| 单元 | `qm-hk_evf.service` 在 WSL 重启后已不存在（transient unit）；`hk_evf.rc` 不存在，说明确实被打断 |

结论：**未写入任何东西**。之后我用 `capped.sh hk_evf2 4G nice -n 19`（只读、4G 上限）把检验完整跑完，`hk_evf2.rc=0`。

---

## 1. 现状与增长

| 位置 | 大小 | 说明 |
|---|---|---|
| WSL ext4（`/`） | 1007G 容量，**已用 168G**（GiB） | |
| `D:\WSL\Ubuntu\ext4.vhdx` | **180.31 GiB** | 文件比 ext4 已用多 ≈12 GiB（已释放但未压缩的块） |
| D: 盘 | 已用 513.5 GiB，**剩 139 GiB** | vhdx 和 `D:\WSL\swap.vhdx`（6.05 GiB）都在 D:，所以 WSL 内多占的空间最终都在吃 D: 的 139 GiB |
| C: 盘 | 剩 68.3 GiB | docker-desktop 的 `docker_data.vhdx` 7.88 GiB 在 C: |

`/home/lenovo`（149G）：`projects` 72G（`quantmind` 68G，其中 `data` 64G、`.cache` 3.6G、`logs` 0.33G）、`miniforge3` 37G（envs 28G）、`.cache` 14G（HF 12G、uv 2.1G）、`qm_fwd_root` 11G、`.cursor-server` 8.4G、`.codex` 2.4G、`.vscode-server` 1.7G、`.nvm` 1.2G、`.npm` 0.95G；`/usr/share/ollama` 11G；`/var/log/journal` 495M、`/var/cache/apt` 638M。

`data/`（64G，`du -x`）：**`gpu_v1` 33G**、`lake` 16G、`line_a_v2` 3.2G、`panel` 2.7G、`raw` 2.5G、`bakeoff` 2.4G、`snapshots` 2.0G、`research` 505M、`lake_pit` 396M、`qlib_cn_daily_*` 共 ≈2.6G（含 1 个隔离目录）。`lake`（16G）：`events` 6.5G（其中 `_parts` 1.8G）、`events_purchased` 2.3G、`text` 978M、`_backup_*` 共 ≈4.8G、`_quarantine_20261011` 35M。

**每个交易日的净增量（不做保留策略时）≈ 2.6 GB**：events 全表快照 ≈1.0 GB（最新一代 22 个文件共 1.065 GB，其中单快照表 ≈0.07 GB）+ 备份 ≈0.85 GB + 价格面板（v6 0.351 + v5 0.087）≈0.44 GB + qlib 前瞻目录 0.294 GB；另有每日影子数据根 3.7 GB/个（cron 只留 3 个，稳态 ≈11 GB，不增长）。→ D: 剩余 139 GiB + vhdx 内 12 GiB 空闲，只够 **约 60 个交易日**。需要一个保留策略，而不只是一次性清理（见第 4 节）。

---

## 2. 摘要表

建议取值：**KEEP** 保留；**ARCHIVE** 无损压缩后保留；**QUARANTINE→DELETE** 先移到隔离目录，复核后由用户删除；**DELETE-safe** 缓存类，可直接删；**DEFER** 现在不能动，等条件满足；**USER** 项目数据之外，由用户决定。可回收列只算"本计划建议动手"的部分。

| # | 类别 | 大小 / 数量 | 建议 | 可回收 GB | 风险 |
|---|---|---|---|---|---|
| 1 | `lake/*.parquet` 当前表（daily、daily_basic、adj_factor、margin、income、fina_*、index_daily*、north_bound、hk_hold、stock_basic*、trade_cal*） | 0.861 GB / 27 个 | **KEEP** | 0 | — |
| 2 | `lake/events/<表>_<最新日期>.parquet` 每表最新快照 + 单快照表（dividend、fina_audit、stk_managers、top10_floatholders、index_member_all、namechange_full） | 1.065 GB / 22 个 | **KEEP** | 0 | — |
| 3 | `lake/events/_parts/`（下载分块，compact 的输入；`tools_more.py` 还直接读 `_parts/report_rc`） | 1.746 GB / 37,685 个 | **KEEP** | 0 | 受限速 API 下载，不可替代 |
| 4a | events 旧快照 A 组：日期 20261020（11 张表，不含 `suspend_d`），**可由最新快照按日期列过滤逐行重建**（hk_evf2 IDENTICAL，或字节相同） | 0.989 GB / 11 个 | **QUARANTINE→DELETE**（保留 `.manifest.json`） | 0.989 | 低（见 3.1：被运行 manifest 按 sha256 钉住，但无代码回验） |
| 4a′ | **冻结代** `lake/events/*_20261009.parquet` 与 `suspend_d_20261020.parquet`（Judge T0.4 更正） | 0.974 GB / 12 个（冻结代全部 16 个连同 suspend_d 共 0.982 GB） | **KEEP**：每日运行按文件名读冻结代（`T-036/make_fwd_root.py:29,74-77` 由 `daily_shadow.sh:60` 每日调用；冻结构建器 `T-030/build_daily_events.py:20 EV_END="20261009"`），移走后下一次日运行在 builders 步 FileNotFoundError；`suspend_d_20261020` 被 `T-036/overlap_rootcause/a158_extra_rows_market.py:12` 硬编码 | 0 | 高（原计划把它们列为可动，是错误结论） |
| 4b | events 旧快照 B 组：日期 20261021 / 20261022，同上 | 1.860 GB / 23 个 | **DEFER**（现被 `qm_fwd_root/20261021、20261022` 的符号链接引用，21 个文件；其中 `pledge_stat` 21/22 两个 0.021 GB 无链接，可现在移） | 1.839（+0.021 并入阶段 1） | 低；现在动会留下悬空链接 |
| 4c | events 旧快照 DIFFERS 组：`share_float_20261021`，`stk_holdertrade`/`stk_holdernumber`/`disclosure_date` 全部旧快照，`repurchase` 21/22，`namechange` 09/20 | 0.152 GB / 17 个 | **KEEP** | 0 | 它们是"当日已知内容"的唯一记录（含迟到 / 被修订的行），省不了多少 |
| 5 | `lake/_backup_20261022 / 23 / 24`（最近 3 份） | 2.546 GB | **KEEP** | 0 | — |
| 6 | `lake/_backup_20261010 / 20261019`，`20261020/daily_basic.parquet`，`20261021/{balancesheet,cashflow,fina_indicator_full,income}` | 0.778 + 0.057 + 0.434 + 0.045 GB | **KEEP**（被证据脚本 / 运行 manifest 引用的锚点） | 0 | — |
| 7 | `lake/_backup_20261011`、`_backup_20261021` 的 7 个价格 / 指标文件、`_backup_20261020` 的其余 5 个文件 | 0.056 + 0.793 + 0.353 = 1.202 GB / 17 个 | **QUARANTINE→DELETE** | 1.202 | 低：全部行都在当前表里（0 行缺失）；无代码读 |
| 8 | `lake/_quarantine_20261011`（35M）、`events/_quarantine_20261021_*`（11M） | 0.047 GB | **KEEP**（任务卡 T-015 / T-035 记载的"受损版本"证据，体量小） | 0 | — |
| 9a | `lake/events_purchased/xianyu_20261022/` 派生 parquet + json | 0.895 GB | **KEEP**（闲鱼购买，来源不可再得） | 0 | — |
| 9b | 同目录 `raw/*.csv`（购买的原始 CSV） | 1.571 GB / 2 个 | **ARCHIVE**（zstd，往返 sha256 校验；估计压成 ≈0.40 GB） | ≈1.17 | 低；`D:\MCS_26S2课程资料\quantmind\` 另有 sha256 相同的副本 |
| 10 | `lake/text`（cninfo_pdf 0.741、cninfo 0.272、news_fwd 0.005）、`events_relay` 0.006 | 1.02 GB | **KEEP**（限速下载） | 0 | — |
| 11 | `lake_pit`（0.375）+ `research/pit_audit`（0.524）：T-039 的带版本字段原始财报拉取 | 0.899 GB | **KEEP** | 0 | 不可替代 |
| 12 | `data/snapshots/*`（66 个季末 / 日期快照，2019–2026） | 2.115 GB | **KEEP** | 0 | 当时已知数据，不可重建 |
| 13a | `raw/alpha_prices_panel_v6_20261009`（代码 `folds.py:116` 读）、`v6_20261020`、`v6_20261021/22/23`、未带日期的 4 个面板 | 0.349 + 1.053 + 0.351 + 0.432 = 2.185 GB | **KEEP**（21/22/23 被存活影子根符号链接） | 0 | — |
| 13b | `raw/alpha_prices_panel_20261020/21/22.parquet`（v5 带日期副本，无读者，可由 `build_price_panels.py` 重建） | 0.262 GB / 3 个 | **QUARANTINE→DELETE** | 0.262 | 低 |
| 14a | `qlib_cn_daily_fwd_20261020`（其影子根已被 cron 删掉）+ `_quarantine_20261022_qlib_fwd_g1_selection`（T-036 失败重跑的残留）+ `bakeoff/ticker_qsym_map_fwd_20261020.json` | 0.588 GB | **QUARANTINE→DELETE** | 0.588 | 低 |
| 14b | `qlib_cn_daily_fwd_20261021`（22、23 要等对应影子根轮转出去） | 0.294 GB（22、23 同样各 0.294） | **DEFER** | 0.294（21 号） | 低 |
| 14c | `qlib_cn_daily`、`_v6`、`_v6_1` | 0.073 + 0.272 + 0.293 GB | **KEEP**（v6_1 是影子根 a158 的基础） | 0 | — |
| 15 | `~/qm_fwd_root/{20261021,22,23}`（每个 3.7 GB 实文件，约 700 个符号链接） | 11.07 GB | **KEEP**（cron `KEEP=3` 自动轮转，勿手动删） | 0 | 见 3.7 |
| 16 | `gpu_v1/panel/_a158_parts`（a158 构建检查点：行数 9,133,518 = 最终 a158 月度面板） | 5.873 GB / 24 个 | **QUARANTINE→DELETE，需 owner 点头**（阶段 1 默认不带，要加 `--with-a158-parts`） | 5.873 | 中低：重算要数小时；只比较过行数 |
| 17 | `gpu_v1/` 其余：`panel/{a158 6.49, base 2.06, sh 1.36, fnd 0.93, sector 0.28, event 0.14}`、`model` 4.43、`seq` 0.70、`forward_models` 0.22、`preds` 3.61、`runs` 8.40、`attrib/p0/diag` 0.07 | ≈ 28.7 GB | **KEEP** | 0 | `preds` 的 498 个文件被 T-030 p7 `data_sha256.json` 钉住；`runs` 是 6 天 GPU 队列的产物 |
| 18 | `data/panel`（2.808，含 `_superseded` 0.036）、`bakeoff/alpha158_asof{,_v6,_v6_1}.parquet`（0.289 / 0.971 / 1.038） | 5.11 GB | **KEEP**（日常链路读 `alpha_panel_weekly_v6_1`、`labels_extra_v6_1`、`alpha158_asof_v6_1`；其余是历史评测输入，重算要 qlib 数小时） | 0 | — |
| 19a | `line_a_v2/p4/x4_v2/macbert_multilabel_v1`、`x4_v21/macbert_multilabel_v21`、`x4_v1_draft` | 0.410 + 0.410 + 0.208 = 1.027 GB | **QUARANTINE→DELETE** | 1.027 | 低：配置只引用 v22（现役）和 g2（`previous`）；代码无引用；可重训 |
| 19b | `p4/x4_v22`（现役）、`x4_v2/macbert_multilabel_g2`（回滚）、`t054_vt`、`t054_distill`、`t054_d2`、`line_a_v2/eval/t054_*`、`x4_v1/results_colab`（云端结果 0.545）、`v2/pillars` | — | **KEEP / IN USE** | 0 | 正在被 GPU 作业和 qmv2-alpha 写 / 读 |
| 20 | `~/.cache/uv`（2.148 GB，全部 2026-05-07 一天写入，WSL 内没有 `uv` 可执行文件） | 2.148 GB | **DELETE-safe** | 2.148 | 极低 |
| 21 | conda 包缓存 `miniforge3/pkgs`（`conda clean --all --dry-run`：30 个包、201.9 MB） | 0.202 GB | **DELETE-safe**（用 `conda clean`） | 0.202 | 极低 |
| 22 | 临时 / 草稿：`~/tmp/tmp*`（196 个匿名临时文件，6 月 8–9 日）、`t030_scratch/tiny_qwen` | 0.204 + 0.147 GB | **DELETE-safe** | 0.351 | 极低 |
| 23 | `quantmind/.cache`（diskcache 2.357、embeddings 1.012、chromadb 0.308）、`quantmind/logs` 0.345 | 4.0 GB | **KEEP**，列入 USER 决定（可再生，但要重新调 API / 重算向量） | 0 | — |
| 24 | HF 缓存 12.4 GB、ollama 11 GB | ≈23.7 GB | **KEEP**（`qwen2.5:7b` 是 `core/config.py` 默认模型；bge-m3 等被 `kb/` 引用）；bge-m3 有 4.5 GB 冗余见 USER 列 | 0 | — |
| 25 | `c3_scratch`（0.145）、`t030_scratch` 其余、日志 | 0.3 GB | **KEEP**（在用的守护 / 单元脚本） | 0 | — |

### 2.1 可回收汇总

| 档位 | GB | 内容 |
|---|---|---|
| 阶段 1 · 立即可做（4a + 7 + 13b + 14a + 19a + `pledge_stat` 21/22） | **4.089**（35 项） | `scripts/v2/housekeeper_stage1_quarantine.sh --apply`（默认 A、A2、B、C、D 段；10-25 修正后的 dry-run 见 `docs/v2/storage_stage1_dryrun_20261025.txt`，各段大小与 Judge T0.4 批准清单逐段一致） |
| 阶段 2 · 缓存类直接删 | **2.701** | uv 2.148 + conda 0.202 + `~/tmp` 0.204 + `tiny_qwen` 0.147 |
| 阶段 2 · 购买的 CSV 压缩 | **≈1.17**（估） | 1.571 → ≈0.40 GB |
| **小计（无需额外拍板）** | **≈8.0** | |
| 需 owner 点头：`_a158_parts` | 5.873 | `--with-a158-parts` |
| 延期（影子根轮转后，预计 2026-10-28 前后）：4b + 14b（21 号） | 2.133 | 1.839 + 0.294 |
| **项目数据合计** | **≈15.9 GB**（≈14.8 GiB；原 16.9 GB 扣掉改为 KEEP 的冻结代 0.974 GB） | 占 `data` 64G（GiB）的 ≈23% |
| USER 项（不计入上面，见 3.8 与第 5 节末的可选命令） | ≈15–20 | Cursor 快照 4.7、bge-m3 冗余 4.5、docker ≈2.7、npm / apt / journal ≈2.1、`.codex` 旧版本等 |

vhdx 压缩（第 6 节）：现在不删任何东西就能收回 ≈12 GiB；做完上面各档再压缩，vhdx 预计从 **180.3 GiB → ≈152 GiB**，D: 剩余从 139 GiB → ≈167 GiB。**在 WSL 里删文件本身不会缩小 vhdx，必须压缩**。

---

## 3. 明细与证据

### 3.1 events 旧快照（最大的一类：旧于最新的全表快照共 3.975 GB / 63 个文件，moneyflow 一张表占 2.959 GB）

- **路径**：`data/lake/events/<表>_<YYYYMMDD>.parquet` + 同名 `.manifest.json`。5 个日期：20261009、20261020、21、22、23；16 张表有多份（`pledge_stat` 4 份），6 张表只有 1 份（最新，必须留）。
- **生产者**：`scripts/data_pipeline/download_events.py`。`run_api` 把每个分块写进 `_parts/<api>/<chunk>.parquet`，`compact()`（行 410–460）读 `sorted(_parts/<api>/*.parquet)` 合并成 `<api>_<END>.parquet` 并写 manifest（行数、`date_min/date_max`、sha256）。→ 每天一份**全表**快照，不是增量。
- **最后修改**：20261009 → 2026-10-12；20261020 → 10-21；21 → 10-22；22 → 10-23；23 → 10-24。
- **谁读**：所有读取方都只取最新一份。grep 结果（`quantmind/`）：`harness/tools_data.py:48`、`event_monitor.py:41`、`fin_queue.py:34`、`f6_research.py:92`、`p4/x4_dataset.py:73`、`snapshot.py:57`（`_latest`）、`formal.py:85`、`risk_card.py:56/61/65`、`f1_instruments.py:27`、`p4/x6_retrieval.py:74` 都是 `sorted(glob("<api>_2*.parquet"))[-1]`。**更正（Judge T0.4，10-25）：下面这句"没有任何代码按具体旧日期读 events"不成立**——`qm-t035/docs/work/evidence/T-036/make_fwd_root.py:29,74-77`（`daily_shadow.sh:60` 每日调用）用 `glob("*_20261009.parquet")` 作为事件表清单建影子根链接，冻结构建器 `T-030/build_daily_events.py:20` 按 `<api>_20261009.parquet` 文件名读 10 张表；`T-036/overlap_rootcause/late_rows.py` 成对读 `_20261009` / `_20261020`（隔离后不能原样重跑，需要时从隔离目录还原）；`a158_extra_rows_market.py:12` 硬编码 `suspend_d_20261020`。原 grep 只搜了 `quantmind scripts tests`，漏了 `docs/work/evidence` 下被每日运行调用的脚本。原句保留如下以便对照：没有任何代码、测试按具体旧日期读 events（grep `events/<表>_2026MMDD` 在 `quantmind scripts tests` 里除了 `events_purchased/xianyu_20261022` 的固定路径外无命中；`events/<表>_<日期>` 只在 `docs/handoff/data_catalog.*`、`frontend/src/data/catalog.json` 的清单 / 样例路径里出现，属文档）。
- **被谁引用 / 钉住**：
  1. `data/line_a_v2/snapshots/<as_of>/snapshot_*.json`（每次日运行写一份）按 **路径 + sha256** 记录用到的每个 events 文件。A 组 23 个文件全部被 as_of ∈ {10-12,13,14,15,16,19,20} 的运行钉住，B 组 23/23 被 {10-14,21,22} 钉住。代码里只有 `catchup.py:28` 读这些 manifest（取 `data_ready=True` 和 `as_of`），没有按 sha256 回验输入文件的逻辑（`snapshot.py / catchup.py / pipeline.py` 里 grep `verify|replay|reproduc` 无命中）。**删掉旧 parquet 后，"那天用的是哪个字节的文件"只能靠 manifest 里的 sha256 作证，不能再比对文件**；保留 `.manifest.json`（每个几百字节，含 sha256、行数、日期范围）可以保住这条审计线索。
  2. 存活影子根的符号链接：`make_fwd_root.py` 把 `<root>/main/data/lake/events/<api>_20261009.parquet` 指向 `events/<api>_<该根的 END>.parquet`。三个存活根（20261021 / 22 / 23）共 2,118 个符号链接、732 个不同目标。实测：A 组 **0/23** 是链接目标；B 组 **21/23** 是链接目标（根 21 → 10 个、根 22 → 11 个）。→ A 组现在可以动，B 组要等对应的根被 cron 轮转删除。
- **是否"当日已知内容的唯一记录"**（`hk_evf2.log`：旧快照 vs "最新快照按 `date_max` 过滤"，逐行 hash 比较）：

| 表（日期列） | 20261009 | 20261020 | 20261021 | 20261022 |
|---|---|---|---|---|
| moneyflow(trade_date)、stk_limit、top_inst、top_list、block_trade、forecast(ann_date)、express、suspend_d | IDENTICAL | IDENTICAL | IDENTICAL | IDENTICAL |
| share_float(ann_date) | IDENTICAL | IDENTICAL | **DIFFERS**（最新里多出 10,859 行迟到数据） | IDENTICAL |
| repurchase | IDENTICAL | IDENTICAL | DIFFERS（旧 2 行不在、新 3 行） | DIFFERS |
| namechange | DIFFERS（+1） | DIFFERS（+1） | IDENTICAL | IDENTICAL |
| stk_holdertrade | DIFFERS（旧有 748 行最新里没有、+2,279） | DIFFERS | DIFFERS | DIFFERS |
| stk_holdernumber | DIFFERS（+3） | DIFFERS（+33） | DIFFERS（+36） | DIFFERS（+51） |
| pledge_stat、index_weight | 不在 `DATECOL` 里，改用 `housekeeper_s.py` 的 manifest sha256 比：这两张表的旧快照与最新**字节完全相同** | | | |
| disclosure_date | 未检验（每日有修订，`hk_ev.log` 显示 only_old≈only_new≈数百行） | | | |

  解读：IDENTICAL 的 = 最新快照 + 一个日期过滤就能还原，**不是**当日已知内容的唯一记录 → 可进隔离再删；DIFFERS 的含迟到 / 被修订的行（尤其 `stk_holdertrade` 旧快照里有 748 行后来被改掉或删掉），是"当时知道什么"的仅有记录 → 留着（合计才 0.152 GB，不值得动）。moneyflow 是 append-only：每天只新增 5,577 行（≈0.47 MB 增量），却每天复制 741 MB。
- **能不能压缩代替删除**：不值得。字节级无损压缩对已经 snappy 编码的 parquet 效果差（Python `zstandard`，`hk2_out/x9.txt`）：`share_float_20261021` 117.9 MB → zstd-10 84.0 MB（-29%）、zstd-19 79.5 MB（-33%）；`moneyflow_20261009` 前 150 MB → zstd-10 122.4 MB（-18%）、zstd-19 115.4 MB（-23%）。重编码为 zstd-parquet 省得多（上一轮 `hk_ev.log`：share_float 118.1 → 52.3 MB、moneyflow 741.5 → 551.4 MB、stk_limit -8%、top_inst -18%），但会改变 sha256，等于失去字节级对应关系。所以对可重建的 IDENTICAL 组选择"隔离后删"，对 DIFFERS 组选择"原样保留"。
- **隔离脚本规则**（10-25 按 Judge T0.4 修正）：只动日期 20261020 且属于 IDENTICAL / 字节相同的 11 张表（moneyflow、stk_limit、top_inst、top_list、block_trade、forecast、express、share_float、repurchase、pledge_stat、index_weight），外加与最新字节相同、没有影子根链接的 `pledge_stat` 20261021/22；**冻结代 `*_20261009` 与 `suspend_d_20261020` 在脚本的保护清单里**；永远不动每张表的最新一份（脚本里运行时再算一遍）；不动 manifest。

### 3.2 `lake/_backup_*`（更新前备份）

| 目录 | 大小 / 文件数 | 内含表的 mtime | 被运行 manifest（sha256）钉住 | 被代码 / 证据读取 | 建议 |
|---|---|---|---|---|---|
| `_backup_20261010` | 0.778 GB / 11 | 2026-06-05 … 06-17 | 否 | `verify_lake_update.py` 用法行、`update_fundamentals_latest.py --repair-from-backup`；证据 T-015 `fundamentals_coverage.py`、T-017 `explain_untouched_diffs.py`；任务卡 T-015 验收 | **KEEP**（月内最早，"创世"基线） |
| `_backup_20261011` | 0.056 / 5 | 10-11 | 否 | 无 | QUARANTINE |
| `_backup_20261019` | 0.057 / 5 | 10-11 08:45 | 否 | T-036 `overlap_check.py`、`overlap_rootcause/{cf_fnd,late_rows}.py`；T-039 `build_fnd_pit.py:39 FROZEN_FIN` | **KEEP**（冻结面板构建时的财报） |
| `_backup_20261020` | 0.787 / 6 | 10-10 | 否 | 仅 `daily_basic.parquet`：T-039 `build_fnd_pit.py:40 FROZEN_DB` | 留 `daily_basic.parquet`（0.434），其余 5 个（0.353）QUARANTINE |
| `_backup_20261021` | 0.838 / 11 | 10-20 | 财报 4 表被 7 次运行（10-12…10-20）钉住；价格类 6 表被 10-19 的运行钉住；`fina_indicator` 无 | 无 | 留财报 4 表（0.045），其余 7 个（0.793）QUARANTINE |
| `_backup_20261022 / 23 / 24` | 各 0.848–0.850 | 10-21 / 22 / 23 | 价格类被 10-12…10-20、10-21、10-14/21/22 的运行钉住 | 无 | **KEEP**（最近 3 份） |

- **生产者**：`scripts/data_pipeline/update_lake_latest.py:256`（`_backup_<stamp>`，每个序列首次写入前复制）、`update_fundamentals_latest.py:246`；各自"第一次写入前"备份，所以每个交易日新增一份 ≈0.85 GB。
- **内容是否独有**（`hk_bk.log` B 段，上一轮的行 hash 子集检验，**本轮未重跑**）：8 份备份、全部 71 个表文件，`backup_rows_NOT_in_current=0` 且两侧列集相同 → **每份备份的每一行都在当前表里逐值相同**；备份里没有任何"后来被改掉 / 删掉"的行。→ 备份的独有价值只剩（a）字节级回滚；（b）被运行 manifest 钉住的 sha256 对应关系；（c）证据脚本的硬编码路径。
- **保留策略**（按你给的例子 + 实际依赖）：最近 3 份 + 月内第一份 + 被证据脚本硬编码引用的锚点。稳态 ≈ 3×0.85 + 1.27 = 3.8 GB，而不是每天 +0.85 GB。
- **取舍**：隔离后 10-19 那次运行的价格表字节副本（`_backup_20261021/daily*.parquet` 等）不再存在，只剩 manifest 里的 sha256；其内容按上面的子集检验仍可由当前表按日期还原。

### 3.3 购买数据 `lake/events_purchased/xianyu_20261022/`

- 生产者：`scripts/data_pipeline/import_purchased_rc.py`（常量 `FILES` 里写死两份 CSV 的 sha256）、`splice_report_rc.py`；读者：`harness/tools_more.py:15–17`（`report_rc_clean.parquet`、`report_rc_extended.parquet`）。
- `raw/tushare_report_rc.csv` 0.797 GB（sha256 `53ba1da9…`）、`raw/tushare_research_report.csv` 0.775 GB（`1550b21a…`）；除 `import_purchased_rc.py` 外没有读者；派生 parquet 已包含全部行（2,639,290 / 317,660 行）。
- **三处 sha256 一致**：`_provenance.json`、WSL 里的 raw 副本（`sha256sum`）、`D:\MCS_26S2课程资料\quantmind\tushare_report_rc.csv` 与 `tushare_research_report.csv`（`Get-FileHash`）。
- 因为"闲鱼购买、来源不可再得"，**不删，只压缩**：CSV 对 zstd 很友好（`report_rc.csv` 前 100 MB：zstd-10 → 26.1 MB，-74%；zstd-19 → 21.8 MB，-78%），整体估计 1.571 → ≈0.40 GB。WSL 里**没有 `zstd` 命令**（有 `xz`、`gzip`），脚本用 Python `zstandard`（qm-gpu 环境 0.25.0）。脚本只压缩 + 往返校验，**不自己删原文件**。
- 全库**没有任何外部备份**：`.env` 里没有 `BACKUP_TARGET`，`/mnt/d` 上没有 `quantmind_backup*.tar.zst`（`scripts/backup_to_external.sh` 存在但未配置）。所以对不可再得的数据不要把副本数降到 1 以下。

### 3.4 其余 lake / raw / qlib

- `lake/text/cninfo_pdf`（0.741 GB，828 个，2020–2026 年报季 PDF）、`cninfo`（含 `_parts`，0.272 GB）：cninfo 下载，限速；`events_relay` 0.006 GB：report_rc 中转。**KEEP**。
- `lake_pit`（22,243 个文件）、`research/pit_audit`（1,759 个）：`scripts/data_pipeline/fetch_fin_versions.py`、`docs/work/evidence/T-039/pit_fetch.py` 拉取的"接口返回的全部版本行"，是 T-039 PIT 规则的原始证据，限速拉取。**KEEP**。
- `data/snapshots/`：66 个目录，2019-03 … 2026-10-19，`scripts/build_data_lake.py` 曾"从 snapshots 去重并集建数据湖"，是"当时已知"的存档，且被 `lazy_data_engine.py:719`、`db_migration/*`、`scripts/*/data/snapshots/2024-12-31/universe.parquet` 引用。**KEEP**。
- `data/raw/`：
  - `alpha_prices_panel_v6_20261009.parquet`（0.349 GB）：**代码** `quantmind/research/gpu/folds.py:116` 读它来取日历；T-015…T-055 约 25 个证据脚本硬编码它。**KEEP**。
  - `alpha_prices_panel_v6_20261020`（0.351）：被 `docs/work/evidence/T-036/overlap_rootcause/{late_rows,a158_extra_rows_market}.py` 引用，且 10-20 的 `books_summary.json` 里有其文件名；没有存活的符号链接。保守起见 **KEEP**（可选项，不计入回收）。
  - `v6_20261021/22/23`（各 0.351）：存活影子根 `qm_fwd_root/<d>/main/data/raw/alpha_prices_panel_v6_20261009.parquet` 的符号链接目标；`m_market.py:117`、`risk_card.py:43`、`api_server.py:192`、`api_analytics.py:44`、`tools_more.py:321` 取最新（`sorted(...)[-1]`）。**KEEP**。
  - `alpha_prices_panel_<date>.parquet`（v5 口径，1374 票）：生产者 `scripts/data_pipeline/build_price_panels.py:101`（日运行第 2 步）；**20261009 与 20261023 之外没有任何读者**（代码里读的是不带日期的 `alpha_prices_panel.parquet`）；20261020/21/22 三个 0.262 GB 建议隔离。20261009 被 T-015 证据（`crosscheck_v42.py`、`combine_daily_sources.py`）引用，20261023 是最新，均留。
  - 未带日期的 `alpha_prices_panel.parquet`、`_v6.parquet`、`daily_prices_panel.parquet`、`index_daily_panel.parquet`（0.432 GB，5–6 月）：被 `execution/price_source.py`、`features/weekly_panel.py`、多个 agent 读。**KEEP**。
- `qlib_cn_daily_fwd_<END>`（每个 0.294 GB / ≈46.5k 个文件）：生产者 `docs/work/evidence/T-036/dump_qlib_fwd.py`（`daily_shadow.sh:59`）；影子根的 `a158/data/qlib_cn_daily_v6_1` 链到它。`cron_daily_shadow.sh` 注释写明"价格面板、qlib 前瞻目录、事件表等数据产品不在删除范围内"，所以它们**不随影子根轮转**——20261020 已成孤儿（其根已在 10-24 被 cron 删除，无符号链接）。`_quarantine_20261022_qlib_fwd_g1_selection` 是 T-036 §"G1 自检失败"那次的残留（`T-036.md:263`），代码无引用。

### 3.5 `gpu_v1/`（33G，T-030 冻结构建器 + 训练队列的产物）

- 只有 `gpu_v1/panel/_a158_parts`（5.873 GB）建议动：`docs/work/evidence/T-030/build_daily_a158.py` 阶段 1 每批写 `batch_<k>.parquet`（"已存在跳过 = 断点续跑"），阶段 2 合并成 `panel/a158/<月>.parquet`；**两边行数完全相等：9,133,518 = 9,133,518**（pyarrow 元数据，`hk2_out/r.txt`）；`panel/a158` 里没有符号链接指向它；存活影子根的 `a158/data/gpu_v1/panel/_a158_parts` 是各自新建的空目录再填充（`make_fwd_root.py:124`），**0 个符号链接指向真实的 `_a158_parts`**；T-030 p7 `data_sha256.json` 不含它。只比对了行数，所以标"需 owner 点头"，先隔离、不删。
- 不动的：
  - `panel/{base,sh,fnd,sector,event,a158}`、`model/v1`、`seq`：日运行的 `--model-root $FR/main` 通过符号链接复用早于 CUT（2026-09）的冻结月份（`fwd_root_manifest.json`：frozen_links 每类 92 个月）。
  - `forward_models/`（`scoring.py:5` 读 `20d_fold18`）。
  - `preds/`（3.61 GB，含 N1 对照 2.19 GB / 58 个目录）：T-030 `p7/data_sha256.json` 钉住其中 **498 个文件**（另 13 个是 docs 证据）。
  - `runs/`（8.40 GB / 6,172 个：`.pt` 3.79、`.npy` 2.53、`.ubj` 2.08；N1 对照 0.25）：没有代码读，但这是 2026-10-13…19 约 6 天 GPU 队列的产物，`forward_bundle_fold18.py` / `forward_bundle_63d_fold8.py` 等证据脚本依赖。重算代价最高 → **KEEP**。
- 把这些"搬到 D:"没有意义：vhdx 本身就在 D:，搬出来 D: 的占用不变。要省 D: 空间只能压缩或删除。

### 3.6 `line_a_v2/p4`（3.0G）与进行中的作业

- 当前在用：`ps` 显示 `t054_vt_run.py train`（pid 9569，`/proc/9569/fd` 里能看到它打开 `p4/t054_vt/out/ft__q35-2b/train_log.jsonl`）、`build_pillars.py ann`（qmv2-alpha）、`api_server --port 8780`；脚本 `t054_h5.sh` / `t054_gpu2.sh` 还要写 `p4/t054_distill`、`p4/t054_d2`、`eval/t054_*`。**全部 KEEP**，隔离脚本里写成保护路径。
- `configs/line_a_v2/ann_classifier.json`：`model_dir = p4/x4_v22/macbert_multilabel_v22`（现役 macbert-x4v2.2，T-049 于 10-24 采用），`previous = p4/x4_v2/macbert_multilabel_g2`（回滚）。→ 这两个留。
- 建议隔离：`x4_v2/macbert_multilabel_v1`（0.410，被 g2 → v22 取代）、`x4_v21/macbert_multilabel_v21`（0.410，中间版本）、`x4_v1_draft`（0.208，T-038 写明"只是草稿，只用来验证代码"）。grep `macbert_multilabel_v1|macbert_multilabel_v21|x4_v1_draft`：`quantmind scripts configs` 无命中，仅 `docs/work/tasks/T-038.md`。`t054_vt_pack.py` 读的是 `x4_v2 / x4_v21 / x4_v22` 下的**标注 parquet**，不是这些模型目录（隔离脚本只动模型子目录，不动标注）。
- `x4_v1/results_colab`（0.545 GB）：Colab 云端微调结果（T-038），KEEP。

### 3.7 `~/qm_fwd_root`（11 GB，每日影子数据根）

- 每个根：`main/`（2.1 G：`seq_raw_f32.npy` 0.70 GB 真实文件，其余为链接或每日重算的面板）+ `a158/`（1.4 G，其中 `_a158_parts` 约 23 个 53–59 MB 批文件）+ `fwd_root_manifest.json`；实文件 139 个，3.68–3.71 GB；符号链接约 700 个。
- **保留需求**：`quantmind/line_a/formal.py:78` 读 `/home/lenovo/qm_fwd_root/{tag}/main/data/gpu_v1/panel/base`，其中 `tag = as_of.strftime("%Y%m%d")`（行 70），读的月份来自**同一个根**里的 `as_of` 与调仓月（行 77）；`scripts/line_a/daily_shadow.sh:16,68,72` 令 `FR=/home/lenovo/qm_fwd_root/$TAG`，`--model-root "$FR/main"`；补跑多日时 `day_$d` 也用当天 END 的根。→ **日运行只需要当天这一个根**。
- **已有自动保留**：`scripts/line_a/cron_daily_shadow.sh:12` `KEEP=3`，行 53–56 在 "ALL DONE" 之后 `ls -d …/2[0-9]* | sort | head -n -$KEEP | rm -rf`（日志里 10-24 03:44:54 已删 `20261020`）。`T-036.md:232` 写明"只保留最近 3 个，更早的删除"，用户 2026-10-21 批准。→ **勿手动删**。注意：证据脚本 `T-052/sim_data.py:32` 硬编码 `qm_fwd_root/20261023`，`T-036/overlap_rootcause/*.py` 硬编码的 `20261020` 已被自动删除（这几个脚本已经跑不了，属既有现象）。
- 可选（不计入回收）：把 `KEEP` 从 3 改 2 可省 3.7 GB；每个根跑完后删掉自己的 `a158/data/gpu_v1/panel/_a158_parts` 可再省约 1.3 GB×3。两者都要改 `qm-t035`（我无权改），只作建议。

### 3.8 缓存、项目外目录与 Windows 侧

- `~/.cache/uv`：2.148 GB / 32,584 个文件，mtime 全部是 2026-05-07，`uv` 不在 PATH，`~/.local/bin` 只有 `claude`、`codex` → 孤儿缓存，删了按需重建。
- conda：`conda clean --all --dry-run` → "Will remove 30 (201.9 MB) package(s)"；无 tarball / 索引缓存 / 日志。`~/.cache/pip` 只有 26 MB，不处理。
- docker（Docker Desktop，WSL2 后端）：`docker system df`：镜像 10 个 4.19 GB（可回收 1.68 GB）、容器 10 个（8 个活动）、卷 11 个 605 MB、构建缓存 1.06 GB（`-v` 明细合计 2.2 GB）。里面是 `group11-integration-*`（正在运行）和 `comp5348-store-*`（已退出 12 天）、`cloudpulse-*` 镜像，属于课程项目，**不在本任务范围，不建议代删**；`docker_data.vhdx` 7.88 GiB 在 C:。
- 项目外的 IDE / 工具缓存（USER 决定）：`~/.cursor-server/data/snapshots` 4.72 GB（Cursor 对 `quantmind` 仓库做的快照包，`roots/quantmind-82e0c037` 4.2G，代码不读）、`CachedExtensionVSIXs` 0.49 + 0.40 GB、`~/.codex/packages` 2.2G（两个旧发布目录）、`~/.npm` 0.95G、`/var/cache/apt` 0.64G、`/var/log/journal` 0.5G。
- HF 缓存 12.4 GB：`bge-m3` 6.4 G 里有两个版本——`refs/main` 指向 `5617a9f`（May，含 `pytorch_model.bin` 2.27 GB + `onnx/model.onnx_data` 2.27 GB；代码走 `FlagEmbedding.BGEM3FlagModel`，没有 onnx 引用），另一个 `9a0624b`（10-22，只有 `model.safetensors` 2.27 GB，未被 `refs/main` 指向）。**onnx 和 `9a0624b` 理论上各 2.27 GB 可删，但 `scripts/prefetch_embedding_model.py` 注明镜像对 bge-m3 可能返回 403，删了未必能重下**，所以归 USER。`Erlangshen-Roberta` 与 `Erlangshen-RoBERTa` 两个目录代码里**两种拼写都在用**（`sentiment_agent.py:26`、`text_sentiment.py:50`），不动。`Qwen3.5-2B` 在 HF 缓存里只是 23 MB 的壳，真实底座在 `D:\RAGScope_Runtime\models\Qwen3.5-2B`（`local2b_server.py:23`、`t054_vt_run.py`），**在用**。
- ollama：`qwen2.5:7b`（4.7 GB）是 `core/config.py`、`agents/orchestrator.py` 默认模型；`qwen3.5:9b` / `9b-16k`（6.6 GB，共用一个 blob）是 10-23 新拉的（`c3_scratch/Modelfile.qwen35_9b*`、`start_llama9b.sh`）。KEEP。
- `quantmind/.cache/diskcache`（2.357 GB，`core/cache.py` 的后端；最近写入 10-20）、`embeddings`（1.012 GB / 49,505 个，最后写入 05-28）、`chromadb`（0.308 GB，10-08）、`logs`（0.345 GB，含 `download_tokenb.log` 86 MB）：不确定其内容是否含付费 API 响应，未检查 → 保守 KEEP，归 USER。
- Windows 侧（PowerShell，**GiB**，`/mnt/d` 上看到的文件与之对应）：

| 项 | 大小 | 备注 |
|---|---|---|
| `D:\WSL\Ubuntu\ext4.vhdx` | **180.31 GiB** | ext4 内已用 168 GiB；挂载选项已含 `discard` |
| `D:\WSL\swap.vhdx` | 6.05 GiB | `.wslconfig`：`swap=8GB, swapFile=D:\WSL\swap.vhdx` |
| `C:\Users\lenovo\AppData\Local\Docker\wsl\disk\docker_data.vhdx` / `main\ext4.vhdx` | 7.88 / 0.16 GiB | Docker Desktop |
| `D:\MCS_26S2课程资料\quantmind\frontend\node_modules` | 0.18 GiB / 11,258 个 | 可 `npm ci` 重建 |
| `D:\MCS_26S2课程资料\quantmind\frontend`（合计）/ `frontend_v2dev` | 0.19 / 0.19 GiB | |
| `D:\MCS_26S2课程资料\quantmind_frontend_backup_20261024` | 53 个文件，<0.01 GiB | 体量可忽略 |
| `D:\MCS_26S2课程资料\quantmind\tushare_report_rc.csv` + `tushare_research_report.csv` | 0.74 + 0.72 GiB | 与 WSL `raw/` 副本 sha256 相同；若 WSL 副本被压缩，这是仍保留的原件 |
| `D:\MCS_26S2课程资料\quantmind\qm_x4_outputs` | 0.92 GiB（6 个 Colab 输出 zip） | 可能与 `p4/x4_v1/results_colab` 重复，**未核对** |
| `D:\MCS_26S2课程资料\5703` / `简历资料` / `quantmind`(合计) / `5348` | 29.35 / 2.98 / 2.76 / 1.69 GiB | 课程与个人资料，**与本任务无关，不动** |
| `D:\RAGScope_Runtime`（合计） | 36.60 GiB | `models` 21.96（含 `ollama` 12.28、`Qwen3.5-2B` 4.26 **在用**、`v3_metrics` 1.68、`v3_reranker` 1.12、`bge-reranker-base` 1.06）、`envs` 6.37、`runs` 2.68、`tools` 1.97、`downloads` 1.40、`indexes` 1.39；`models\ollama` 12.28 GiB 可能与 WSL 的 `/usr/share/ollama`（11 GB）重复，**未核对**，归 USER |

---

## 4. 保留策略（让它不再增长）

| 对象 | 建议规则 | 稳态占用 | 现状 |
|---|---|---|---|
| `lake/_backup_*` | 最近 3 份 + 每月第一份 + 被证据脚本硬编码的锚点；写入新备份的脚本（`update_lake_latest.py`、`update_fundamentals_latest.py`）末尾按此裁剪 | ≈3.8 GB | 无，+0.85 GB/日 |
| `lake/events/<表>_<日期>.parquet` | 每表保留最新 3 份（与影子根 `KEEP=3` 对齐，且其他日期的链接目标不动）；**冻结代 `_20261009` 永久保留，不计入"最新 3 份"**（每日运行按文件名读，见 3.1 更正）；更老的先验证"最新快照 + 日期过滤可重建"再移除；`.manifest.json` 永久保留 | ≈4.2 GB | 无，+1.0 GB/日 |
| `qlib_cn_daily_fwd_<END>`、`bakeoff/ticker_qsym_map_fwd_<END>.json`、`raw/alpha_prices_panel_v6_<END>` / `alpha_prices_panel_<END>` | 与 `qm_fwd_root` 保留的日期集合一致，另保留 `v6_20261009`（冻结参照）与最新；`cron_daily_shadow.sh` 的 `rm -rf` 之后一并删对应日期 | ≈1.5 GB | cron 注释明确"不在删除范围内" |
| `qm_fwd_root` | 保持 `KEEP=3` | ≈11 GB | 已自动 |
| `gpu_v1` `_a158_parts`、`runs` | 构建完成并核对后清检查点；训练产物按任务归档 | — | 手动 |
| 备份到外部 | 配置 `BACKUP_TARGET` 并跑 `scripts/backup_to_external.sh`，至少覆盖 `events/_parts`、`events_purchased`、`text/cninfo_pdf`、`lake_pit`、`research/pit_audit`、`snapshots`、`gpu_v1/preds` | — | **目前没有任何外部备份** |

这些规则的实现都在 `qm-t035` / `scripts/data_pipeline`（不在我的文件域），本文只给规则，不改代码。

---

## 5. 命令

> 两个阶段都**没有被我运行**。阶段 1 脚本 10-25 按 Judge T0.4 返工后移进仓库：`scripts/v2/housekeeper_stage1_quarantine.sh`（`/home/lenovo/c3_scratch/housekeeper_stage1_quarantine.sh` 现在只是转到仓库版本的包装，旧版留作 `.v1_judged_rework`，不要再用）；阶段 2 的 CSV 压缩脚本仍在 `/home/lenovo/c3_scratch/`。

### 阶段 0 · 动手前的只读检查（可重复运行）

```bash
# 影子根还是 21/22/23 三个吗？有没有悬空符号链接？
ls /home/lenovo/qm_fwd_root
for r in /home/lenovo/qm_fwd_root/2*; do echo "$r dangling: $(find $r -xtype l | wc -l)"; done
# 有作业在写 data 吗（只列，不动）
systemctl --user list-units 'qm-*' --no-pager --plain
tail -n 5 /home/lenovo/t030_scratch/logs/daily/cron.log
# 隔离目录还不存在
ls -d /home/lenovo/projects/quantmind/data/_quarantine_v2_20261025 2>&1
```

### 阶段 1 · 移入隔离目录（主控可执行；可逆；不释放空间）

脚本：`scripts/v2/housekeeper_stage1_quarantine.sh`。**默认是 dry-run**；`--apply` 才会动。开头先确认 `lsof fuser timeout find python3 du` 都在（缺一个就中止），并对 `projects`、`qm_fwd_root`、`t030_scratch`、`c3_scratch`、`tmp` 做一次全量符号链接扫描（跳过 node_modules / .git / site-packages；`find` 失败就中止，不移动任何东西），每个链接按 realpath 解析。每一项移动前检查：受保护路径清单（含冻结代 `*_20261009` 与 `suspend_d_20261020`）、不是某表的最新 events 快照、没有任何符号链接解析到它或它里面、没有进程打开（`lsof +D` 超时也当作占用）、目标不存在（`mv -n`）。任何 mkdir / mv 失败都计数，汇总行打印失败数并以退出码 1 结束。

```bash
cd /home/lenovo/projects/qmv2-integration
# 1) 预演（不改任何东西；10-25 修正后的输出见 docs/v2/storage_stage1_dryrun_20261025.txt：35 项 / 4.089 GB / 0 跳过 / 0 失败）
bash scripts/v2/housekeeper_stage1_quarantine.sh
# 2) 执行默认 A、A2、B、C、D 段（预计 4.089 GB / 35 项；必须先确认预演输出与批准清单一致）
bash scripts/v2/housekeeper_stage1_quarantine.sh --apply
# 3) 需 owner 点头后，再加上 gpu_v1/panel/_a158_parts（+5.873 GB）
bash scripts/v2/housekeeper_stage1_quarantine.sh --apply --with-a158-parts
# 4) 影子根 20261021/22 被 cron 轮转删除后（预计 2026-10-28 以后），再跑一遍；仍被链接的项会自动跳过
bash scripts/v2/housekeeper_stage1_quarantine.sh --apply --with-deferred
# 5) 反悔：把清单里的东西按原路径移回（不覆盖已有文件）
bash scripts/v2/housekeeper_stage1_quarantine.sh --restore
```

移动清单（均相对 `/home/lenovo/projects/quantmind/data/`，落到 `_quarantine_v2_20261025/<同相对路径>`，清单写入 `_quarantine_v2_20261025/MANIFEST_stage1.tsv`）：

| 段 | 路径 | 大小 GB |
|---|---|---|
| A | `lake/events/{moneyflow,stk_limit,top_inst,top_list,block_trade,forecast,express,share_float,repurchase,pledge_stat,index_weight}_20261020.parquet`（11 个，manifest 不动；冻结代 `_20261009` 与 `suspend_d_20261020` 受保护，不在清单里） | 0.989 |
| A2 | `lake/events/pledge_stat_{20261021,20261022}.parquet`（与最新字节相同，无影子根链接） | 0.021 |
| B | `lake/_backup_20261011/`；`lake/_backup_20261021/{adj_factor,daily,daily_basic,fina_indicator,index_daily,margin,north_bound}.parquet`；`lake/_backup_20261020/{adj_factor,daily,index_daily,margin,north_bound}.parquet` | 1.202 |
| C | `qlib_cn_daily_fwd_20261020/`、`_quarantine_20261022_qlib_fwd_g1_selection/`、`bakeoff/ticker_qsym_map_fwd_20261020.json`、`raw/alpha_prices_panel_{20261020,20261021,20261022}.parquet` | 0.850 |
| D | `line_a_v2/p4/x4_v2/macbert_multilabel_v1/`、`line_a_v2/p4/x4_v21/macbert_multilabel_v21/`、`line_a_v2/p4/x4_v1_draft/` | 1.027 |
| E（`--with-a158-parts`） | `gpu_v1/panel/_a158_parts/` | 5.873 |
| F（`--with-deferred`） | events 20261021/22 各表（`pledge_stat` 已移到 A2）、`qlib_cn_daily_fwd_2026102{1,2}`、`ticker_qsym_map_fwd_2026102{1,2}.json` | 1.839 + 0.588 |

隔离目录在 `data/` 顶层，和已有的 `_quarantine_20261022_qlib_fwd_g1_selection` 一样会在 `git status` 里显示为 untracked（`*.parquet`/`*.bin` 被忽略，其余不被忽略）；不要 `git add`。

移完之后应观察：下一次 `cron_daily_shadow.sh` 运行（`/home/lenovo/t030_scratch/logs/daily/cron.log` 出现 `done <日期>`）、`api_server`（8780）正常、`find /home/lenovo/qm_fwd_root -xtype l | wc -l` 仍为 0。**建议至少两次日运行成功、或 7 天后再进阶段 2。**

### 阶段 2 · 由用户在复核后执行（真正释放空间）

```bash
# 2.0 复核：看清单和体积（前提：阶段 1 用的是修正后的脚本，执行前的预演输出与批准清单一致——见 docs/v2/storage_stage1_dryrun_20261025.txt）
column -t -s $'\t' /home/lenovo/projects/quantmind/data/_quarantine_v2_20261025/MANIFEST_stage1.tsv | less
du -sh /home/lenovo/projects/quantmind/data/_quarantine_v2_20261025
find /home/lenovo/qm_fwd_root -xtype l | wc -l          # 必须是 0
tail -n 5 /home/lenovo/t030_scratch/logs/daily/cron.log  # 隔离后至少两次 "done"

# 2.1 删除隔离目录（不可恢复；想只删一部分就删对应子目录）
rm -rf -- /home/lenovo/projects/quantmind/data/_quarantine_v2_20261025

# 2.2 缓存类（DELETE-safe）
rm -rf -- /home/lenovo/.cache/uv                                  # 2.148 GB
/home/lenovo/miniforge3/bin/conda clean --all --dry-run           # 先看：30 个包 / 201.9 MB
/home/lenovo/miniforge3/bin/conda clean --all -y
find /home/lenovo/tmp -maxdepth 1 -type f -name 'tmp*' -mtime +100 -print | head   # 先看，应是 6 月 8–9 日的 196 个文件
find /home/lenovo/tmp -maxdepth 1 -type f -name 'tmp*' -mtime +100 -delete
rm -rf -- /home/lenovo/t030_scratch/tiny_qwen                     # 0.147 GB，无引用
# 10-21 c3_scratch/inv6.py 的 mkdtemp 残留：3 个目录共 51 个符号链接（其中 48 个指向冻结代 *_20261009），没有实文件；删前先看
find /home/lenovo/t030_scratch/evcf_b3dqguzj /home/lenovo/t030_scratch/evcf_oucvh64u /home/lenovo/t030_scratch/evcf_wlurwspb ! -type l ! -type d | wc -l   # 应为 0
rm -rf -- /home/lenovo/t030_scratch/evcf_b3dqguzj /home/lenovo/t030_scratch/evcf_oucvh64u /home/lenovo/t030_scratch/evcf_wlurwspb

# 2.3 购买的 CSV：无损压缩 + 往返 sha256 校验（脚本不会自己删原件；约几分钟，4 MiB 流式，内存 <100 MB）
nice -n 19 /home/lenovo/miniforge3/envs/qm-gpu/bin/python /home/lenovo/c3_scratch/housekeeper_stage2_archive_csv.py --level 10
# 脚本打印 "OK … round-trip sha256 verified" 后，才执行它提示的 rm（原 CSV；D:\ 上仍有 sha256 相同的副本）
#   rm -- '/home/lenovo/projects/quantmind/data/lake/events_purchased/xianyu_20261022/raw/tushare_report_rc.csv'
#   rm -- '/home/lenovo/projects/quantmind/data/lake/events_purchased/xianyu_20261022/raw/tushare_research_report.csv'
# 还原：python -c "import zstandard,shutil;shutil.copyfileobj(zstandard.ZstdDecompressor().stream_reader(open('X.csv.zst','rb')),open('X.csv','wb'))"
```

可选（项目外，USER 决定，不计入回收；每条都先 dry-run / 先看）：

```bash
# Cursor 对 quantmind 仓库的快照库（4.7 GB；不再用 Cursor 时）
du -sh /home/lenovo/.cursor-server/data/snapshots
# bge-m3 冗余版本（各 2.27 GB；镜像可能 403，删前确认能重下）：onnx 目录与未被 refs/main 指向的 9a0624b…
ls -la /home/lenovo/.cache/huggingface/hub/models--BAAI--bge-m3/snapshots/*/
# docker：只清构建缓存（1.06 GB）；运行中的 group11 容器不受影响
docker builder prune            # 交互确认
# npm / apt / journal（需要 sudo 密码）
npm cache verify ; sudo apt clean ; sudo journalctl --vacuum-size=100M
```

---

## 6. 回收 vhdx（只给流程，**没有执行**）

事实：vhdx 是动态磁盘，WSL 里删文件只会让 ext4 内部腾出空间，**文件本身不缩小**。本机：`D:\WSL\Ubuntu\ext4.vhdx` 180.31 GiB，ext4 已用 168 GiB；Windows 11 **家庭版**（10.0.26200），通常没有 Hyper-V 的 `Optimize-VHD`，用 `diskpart`；WSL 版本 2.6.3.0；ext4 已以 `discard` 挂载（`sudo` 需要密码，我没有 root，`fstrim -av` 也留给你）。

压缩会 `wsl --shutdown`，这会杀掉**所有**发行版里的进程：GPU 训练 `qm-t054h5`、`qm-v2daemon`（`auto_resume_daemon.sh`）、`api_server` 8780、ollama、`docker-desktop`（含 group11 的容器）。所以要选一个空档：避开每天 00:30（悉尼）的 cron 以及它的约 3 小时运行窗口，等 `qm-t054h5` 结束，通知主控停掉守护。

```text
# 1) 在 WSL 里，先做完阶段 1/2 的删除，然后：
sudo fstrim -av                       # 可选；ext4 已 discard 挂载

# 2) 在 Windows 管理员 PowerShell：
wsl --shutdown
wsl -l -v                             # 确认两个发行版都是 Stopped

# 3) 压缩（diskpart；D: 要有几 GiB 空闲，现为 139 GiB）
diskpart
  select vdisk file="D:\WSL\Ubuntu\ext4.vhdx"
  attach vdisk readonly
  compact vdisk
  detach vdisk
  exit

# 若装有 Hyper-V 模块则可以替代 diskpart：
#   Optimize-VHD -Path "D:\WSL\Ubuntu\ext4.vhdx" -Mode Full

# 4) 重启 WSL，核对
wsl -d Ubuntu -- df -h /
Get-Item D:\WSL\Ubuntu\ext4.vhdx | Select Length
```

预期：不做任何清理，只压缩 → 约 168–170 GiB（收回 ≈12 GiB）；做完本计划各档后再压缩 → 约 **152 GiB**（共收回 ≈28 GiB），D: 剩余约 167 GiB。长期可考虑 `wsl --manage Ubuntu --set-sparse true` 让 vhdx 自动回收；较新的 WSL 对该选项带有"不安全"警告（可能要求 `--allow-unsafe`），请先用 `wsl --manage --help` 确认，并先在非生产发行版试，不在本计划内。压缩前建议把 `ext4.vhdx` 的最近备份放到别处或至少确认关键数据已有第二份（见第 4 节"没有外部备份"）。**注意（Judge T0.4）：备份不能放在 D: 上**——vhdx 180 GiB，而 D: 只剩 139 GiB，放不下；需要外置盘，或者只备份第 4 节列出的不可替代目录。

---

## 7. 风险与不确定处

1. **运行 manifest 钉住的 sha256**：A/B 组旧快照和被隔离的备份都在 `data/line_a_v2/snapshots/*/snapshot_*.json` 里按路径 + sha256 登记过。删除之后这些登记变成"无法回验"，不影响任何现有代码（见 3.1），但会弱化"当日运行用的是哪份字节"的审计。已保留 `.manifest.json` 与被钉住的财报备份缓解。
2. **悬空符号链接**：`qm_fwd_root/2026102{1,2}` 里 21 个链接指向 20261021/22 的 events 快照，再加 raw v6 / qlib fwd。**不要在影子根被轮转前移动它们**（脚本已自动跳过）。若有人手动补跑 `END_OVERRIDE`，只会重建新根，不依赖旧链接。
3. **只比较了行数的项**：`_a158_parts` ↔ a158 月度面板（9,133,518 行相等）。因此它放在 `--with-a158-parts`，默认不带。
4. **备份内容"全部行在当前表里"这一结论**来自上一轮日志 `hk_bk.log`（行 hash 子集检验），**我没有重算**；其余数字（大小、数量、符号链接、引用）是本轮重新取的。
5. **`hk_evf2` 覆盖范围**：`DATECOL` 只含 13 张表；`pledge_stat`、`index_weight` 用字节相同判断，`disclosure_date` 未检验（按 DIFFERS 处理）。IDENTICAL 是"逻辑可重建"，不是"字节相同"。
6. **没有用 atime 判断"最后一次读取"**：上一轮的哈希扫描在 02:03–02:32 触碰了所有 events 文件，atime 已失效；"谁在读"全部来自对 `qm-t035` 的 grep 以及 `lsof`，没有覆盖运行时动态拼出的路径。
7. **数字时点**：盘点 02:45–06:30；之后 cron 新增的 `news_fwd` / `cninfo`、00:30 的日运行（周一）会改变数字。脚本运行时再次校验存在性、符号链接、是否被打开、是否最新。
8. **没做的**：没扫描日志 / 缓存里是否含密钥（`logs/download_tokenb.log` 86 MB 未检查，删除或外传前请先看）；没打开 `quantmind/.cache/diskcache` 看内容；`qm_x4_outputs` 与 `results_colab` 是否重复未核对；`RAGScope_Runtime\models\ollama` 与 `/usr/share/ollama` 是否重复未核对；没有评估 `gpu_v1/runs` 的细粒度可删部分。
9. **10-25 Judge T0.4 指出的错误（已修）**：原 A 组把冻结代 `*_20261009` 列为可隔离，隔离后下一次日运行会停在 builders 步；原脚本的符号链接检查只扫 `qm_fwd_root` 与 `projects/qm*/data`（maxdepth 3），漏了 `t030_scratch/evcf_*` 下指向冻结代的 48 个链接；`mv` 失败也以 0 退出；`lsof` 超时当作"未占用"。修正见 3.1、第 5 节和脚本头注释。
10. **需要 owner 处理的后续（不在 T0.4 文件域）**：`qm-t035/docs/work/evidence/T-036/make_fwd_root.py` 用 `*_20261009.parquet` 作事件表清单，冻结代因此永远不能清理；如果以后想清理，要先改成显式的表名清单（属于 qm-t035，需要单独任务）。
11. **我最可能错的地方**：（a）`raw/alpha_prices_panel_<date>.parquet` 的 v5 副本"无读者"是 grep 结论，若有动态拼路径的脚本会漏；（b）把 `x4_v2/macbert_multilabel_v1`、`x4_v21/macbert_multilabel_v21` 当作可重训的低风险项，若 T-049 的复核需要它们重新打分，则需要回滚（隔离目录可逆）；（c）CSV 压缩比是按前 100 MB 估的，实际可能在 0.35–0.45 GB 之间。
