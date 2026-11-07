# V2 每日增量软步骤（D3a）

- 代码：`quantmind/v2/pillars/daily.py`（步骤与判定）、`scripts/v2/daily_v2.sh`（入口：计划 + 逐日起受限单元）、
  `scripts/v2/run_unit.sh`（仓库内的受限单元运行器，见 §运行器）；
  测试 `tests/v2/test_pillars_daily.py`（步骤，离线）、`tests/v2/test_daily_v2_scripts.py`（入口脚本与运行器，假的 systemctl / systemd-run，离线）。
- 作用：每个交易日在**生产日运行之后**，把 V2 的前瞻数据往前推一天（产物根目录 `data/line_a_v2/v2/`）：
  1. 公告分类缓存补到 D（`ann_events`，只分类缓存里没有的日子）；
  2. pillars-v4 四维特征（`pillars/features/pillars-v4-2026-10-25/<D>.parquet` + 清单）；
  3. pillars-v4 评分与否决（`pillars/scores/pillars-v4-2026-10-25/<D>.parquet` / `.veto.parquet` + 清单）；
  4. regime-v3 标注延长到 D（`regime/regime-v3-2026-10-25/regime_<D>.parquet` + 清单），并核对 D 之前已有日期的标签与上一份**逐位相同**；
  5. 当日清单 `data/line_a_v2/v2/daily/<D>/manifest_<时间>.json`：每步 rc、耗时、错误与回溯、输入文件 sha256、代码提交号与实际加载代码的 blob 哈希。
- 每次调用 `daily_v2.sh` 另写一份**运行清单** `data/line_a_v2/v2/daily/_runs/run_<时间>.json`：计划了哪些日子、每天的 `production_status`、
  做了什么（`action`）、单元名、rc 与原因；生产没有 done 的日子还在 `daily/<D>/production_status_<时间>.json` 留一条记录（见 §生产失败日）。
- V2-A5-fwd（前瞻验证）和以后的 V2-A5b 依赖这里每天产出的评分与态势。
- 旁路：每次运行结束时写纸面账户的“沪深 300 + 现金”对照 `data/line_a_v2/v2/paper_control/<账本日期>/paper_control.{json,md}`（`scripts/v2/paper_control.py`，只读账本，失败只记一行 `paper_control failed (soft)`，不影响 rc；同内容跳过，不同内容加序号，不覆盖）。计算口径见 `quantmind/v2/forward/paper_control.py`。
- 旁路：同一处写周频 as_of 的 F3 分数留档 `data/line_a_v2/v2/forward_f3/<as_of>.json`（`scripts/v2/f3_manifest.py`，只哈希文件，已有留档不动，失败只记一行 `f3_manifest failed (soft)`）。缺失或变化由健康检查的 ENS 前瞻一节告警。

## 规则（软步骤）
1. **只在生产日运行完成之后跑**：完成标记 = `~/t030_scratch/logs/daily/<YYYYMMDD>/status` 里以 `ALL DONE` 开头的行，或 `cron.log` 里的 `done <D>`
   （生产的 `cron_daily_shadow.sh` 在 ALL DONE 后写这一行；失败时写 `FAILED <D>`）。生产打开可靠性 on 模式后，`ALL DONE` 有三种写法，含义不同，见 §生产的完成标记。
   不读写生产目录（`qm-t035`、`~/qm_fwd_root`），
   只读数据湖、价格面板、每日运行的 F2（研究池）、`cron.log` / `status`。
2. **失败只记录**：每一步单独 try，失败写进当日清单，后续不依赖它的步骤照常跑（评分依赖特征：特征失败时评分记为 skipped）；该日 rc = 1。不影响、不修改生产日运行。
3. **只写新路径、不覆盖**：同日产物已存在时重新计算并逐位比对——相同则记 `identical` 跳过；不同则把新结果另存为 `<名>.conflict-<时间>.parquet`、该步失败，
   两份都保留，由人决定。报错里列出**有差异的列与行数**（见 §重跑旧日期的冲突）。
4. **缺口补齐（缺省模式）**：不带日期参数时，处理"最后已建日期"之后、到"生产最后 done 日期"为止的**每个交易日**，按日期顺序，**每天单独起一个单元**：
   - 最后已建日期 = 特征、评分、`regime_<D>` 三样都在的最大日期（只写了特征 / 评分、态势步骤没跑完的日子不算已建，会重跑；已有的两份判 `identical`）。
     **只看最大值**：缺的日子若夹在两个已建日期中间（例如 10-20、10-22 已建而 10-21 没建，或某天步骤 rc 1 而后面的日子成功），缺省模式**不会**再计划它，
     只在当次的运行清单 / 当日清单和 rc 1 / rc 4 里留痕——发现后用 `--from D --to D` 单独补。这样设计是为了生产失败日（永远没有 `regime_<D>`，见 §生产失败日）
     不会让每天的 cron 都重复报告同一个缺口；
   - 生产最后 done 日期 = `cron.log` 里所有 `done <日期>` 与 `status` 里 `ALL DONE` 的最大日期（不是"最后一行"：生产晚完成的日子不会再被漏掉）；
   - 已经是最新时打印 `up to date` 并 0 退出。
5. **指定日期**：`--as-of D`（可加 `--wait-minutes N`：在起单元之前等生产完成，等待期间不占重任务锁，但**占着 `daily_v2.lock`**，
   这段时间里其它 `daily_v2.sh`（包括 cron）会 rc 75；cron 不用这个参数）；`--from D1 --to D2` 也是每天单独一个单元。
   某天生产还没完成（之后也没有 done 的日子）就停在那一天，rc 3。
6. **单实例**：`flock -n`（锁文件 `~/t030_scratch/locks/daily_v2.lock`，持有者写在 `daily_v2.pid`）。已有实例在跑时立刻以 **rc 75** 退出并写明，什么也不做。
7. **内存**：每个单元 `MemoryMax` 缺省 **4G**（`--mem` 或 `QM_DAILY_MEM` 可改）。3G 不够：10-31 三次 cgroup OOM 都在态势步骤（anon-rss 3.11–3.13 GB，
   特征步骤约 1.9 GB 峰值释放不干净再叠全市场价格面板）；4G 下 10-27～10-30 均跑通，新入口实测采样峰值 3086 MB（见 §实跑记录）。
   开跑前要求 `MemAvailable ≥ 门槛`：缺省 = **上限 − 600 MB**（4G → 3496 MB；`QM_DAILY_NEED_MB` 可改；不用"上限 + 余量"——6 GB 机器上开着别的后端时
   4G 任务会常年等不到，主控 heavy_run.sh 10-31 就这样堵了 8 小时）。不够就放开全局锁排队，最多等 `QM_DAILY_MEM_WAIT_SEC`（3600 s），等不到 rc 121 并写明可用 / 门槛。
8. 任一天遇到运行器失败（OOM 137、超时 124、起不来 125、无 rc 128、锁 / 内存等待超时 120 / 121）就**停在那一天**，后面的日子不跑；
   某天步骤失败（rc 1，例如旧日期冲突）只记录，接着跑后面的日子。

## 用法
```bash
bash scripts/v2/daily_v2.sh                                    # 补缺口（cron 用这个）
bash scripts/v2/daily_v2.sh --dry-run                          # 只打印计划：最后已建 / 生产最后 done / 每天的 production_status
bash scripts/v2/daily_v2.sh --as-of 2026-10-30 --wait-minutes 180
bash scripts/v2/daily_v2.sh --from 2026-10-27 --to 2026-10-30  # 指定范围，每天一个单元
bash scripts/v2/daily_v2.sh --from 2026-10-26 --to 2026-10-26 --allow-failed-days   # 生产失败日事后补算（先读 §生产失败日）
```
退出码：

| rc | 含义 |
|---|---|
| 0 | 全部成功，或无事可做（已是最新 / 非交易日） |
| 1 | 有日期的步骤失败（看当日清单 `daily/<D>/manifest_*.json`）；其余日子照常跑了 |
| 2 | 用法错误，或计划失败（例如还没有任何已建日期：先用 `--from` 跑一次） |
| 3 | 生产日运行还没完成，该日（及之后）没有执行 |
| 4 | 范围里有生产 FAILED / 没完成（而之后已有 done）的日子，被**跳过并报告**；其余日子成功 |
| 75 | 已有 `daily_v2.sh` 实例在跑，本次什么也没做 |
| 120 / 121 / 124 / 125 / 128 / 137 | 运行器：等锁超时 / 等内存超时 / 运行超时 / 单元起不来 / 单元结束但没写 rc / **OOM**（见 §运行器） |

## 运行器 `scripts/v2/run_unit.sh`
仓库内自包含（不依赖 `c3_scratch`）。`bash scripts/v2/run_unit.sh [选项] <名字> -- <命令...>`：
1. 拿全局重任务锁（`flock -w`，锁文件 `QM_HEAVY_LOCK`，缺省 `~/t030_scratch/locks/heavy.lock`）：所有占内存的任务串行；最多等 `--lock-wait-sec`，超时 rc 120；
2. 拿到锁后看 `/proc/meminfo` 的 `MemAvailable`，不到门槛（`--need-mb`，缺省 = 上限 − 600 MB，最少 256 MB；余量 `QM_UNIT_NEED_MARGIN_MB`）就
   **先放锁**，30 s 后重新拿锁再看——不拿着锁等内存，等不到内存的任务不会堵住后面的任务；累计最多等 `--mem-wait-sec`，超时 rc 121
   （写明可用多少、门槛多少、等了多久）；拿锁的累计等待另算，超过 `--lock-wait-sec` rc 120；
3. `systemctl --user reset-failed qm-<名字>`；同名单元在跑就 rc 125；
4. `systemd-run --user --unit=qm-<名字> -p MemoryMax=<mem> -p MemorySwapMax=0 -p OOMScoreAdjust=800`，单元里命令输出写 `<日志目录>/<名字>.log`、退出码写 `.rc`；
   **systemd-run 失败（例如连不上用户总线）立刻 rc 125**，把错误写进输出，不进入等待；
5. 轮询 `systemctl --user is-active`（5 s），总超时 `--timeout-sec`（到时停掉单元，rc 124）；与用户管理器连续失联 12 次 rc 128；顺带采样 `MemoryCurrent` 记峰值；
6. 单元结束后：`Result=oom-kill` → **rc 137，输出写明 OOM 与 MemoryMax**（`.rc` 没写出也一样）；否则用 `.rc` 里命令的 rc；
   `.rc` 没有就 rc 128 并写明 `Result`。结果另存 `<名字>.result`（rc、reason、result、peak_sampled_mb …），然后 `reset-failed`，不留 failed 单元。
7. `XDG_RUNTIME_DIR` / `DBUS_SESSION_BUS_ADDRESS` 没设时按当前用户补上（`/run/user/<uid>`、`unix:path=/run/user/<uid>/bus`）。

真实 systemd 上验证过（10-31，小内存命令）：上限 200M 分配 1 GB → 1 s 内 rc 137 且写明 OOM（journal：`Failed with result 'oom-kill'`）；
总线地址不存在 → 1 s 内 rc 125（`Failed to connect to bus`）；`sleep 60` 加 3 s 超时 → rc 124、单元已停；`exit 3` → rc 3。

**和主控的 `c3_scratch/heavy_run.sh` 共用一把锁**：两者都是"全局 flock + 等内存 + 轮询"（门槛都是上限 − 600 MB；heavy_run 等内存时仍拿着锁、最多 2 小时），但锁文件缺省不同。cron 行里设
`QM_HEAVY_LOCK=/home/lenovo/c3_scratch/heavy.lock` 就和手工的 heavy_run 任务互相排队（见 §定时任务）；以后 heavy_run 改用仓库的锁路径也行。
不要在 heavy_run 的单元里再用同一把锁跑 `daily_v2.sh`（外层占着锁，里层会等到 120）。

## 生产的完成标记
生产的说明在 `docs/line_a/reliability.md`。这里只写 V2 怎么读：

| status 里的行 | cron.log | `production_status` | V2 的处理 |
|---|---|---|---|
| `ALL DONE <时间>` | `done <D>` | `done` | 正常开工 |
| `ALL DONE <时间> PARTIAL <明细>` | `done <D>`，之后 `STALE <D> ...` | `done` | 正常开工，部分输入陈旧（线 A 和 V2 都只是旧） |
| `CORE DONE <时间> HOLD_V2 <明细>` | `HELD <D>` | 还没放行时是 `pending` 或 `not_done` | 不开工：否决用的数据陈旧，或 `regime` 用的指数缺失 |
| `CORE DONE` 之后补一行 `ALL DONE <时间> RELEASED by <END>` | `RELEASED <D> ...` | `done`，运行清单带 `released_by` | 按日期顺序正常建，走当日清单和 `regime_<D>` |

**RELEASED 的日子是事后建的，不是当晚建的。** 这一行由生产下一次干净的运行写入，在它自己的 ALL DONE 之前，所以 D 不会被跳过。
运行清单 `days[]` 带 `released_by` 和 `note`，并写一份 `daily/<D>/production_status_<时间>.json`（正常日没有这个文件），这是持久标记。
当日清单 `manifest_*.json` 的 rc 仍是 0。`released_by` 只是来历记录：运行中途被杀时可能没写。

要判断某天是不是当晚建的，看特征清单 `pillars/features/<规则版本>/<D>.manifest.json`：每日事件快照的文件日期不等于 D 就是晚建（`weights_fwd.late_built_days`）。
这个判据不看生产状态，放行、事后补算、V2 自身迟到都覆盖。V2-A5-fwd 主分析排除晚建日，见 `docs/v2/prereg/A5_fwd_released_days_addendum.md`。
Judge 实测晚建和当时建的差异见 `docs/line_a/reliability.md`。

生产从 on 回退到 shadow / off 时，没放行的 HELD 日会被记成 `not_done` 跳过，处置同下一节。

## 生产失败日（例如 2026-10-26）的处置
生产日运行失败时 `cron.log` 写 `FAILED <D>`；之后生产跑下一天、写 `done <D+1>`，**`done <D>` 永远不会出现**。
- `daily_v2.sh` 遇到这种日子（没有 done、但之后已有 done）**不会静默跳过**：日志里打 `WARNING <D>: production run is FAILED ... SKIPPED`，
  运行清单里记 `production_status: "FAILED"`（没有 FAILED 行、只是没 done 的记 `not_done`）、`action: skipped_production_FAILED`，
  另写 `daily/<D>/production_status_<时间>.json`；整体 rc 4。范围里后面的日子照常跑。
  注意：缺省模式下后面的日子建好以后，"最后已建日期"越过了 D，之后的 cron 不会再提 D——**要看 rc 4 / 运行清单来处理**。
- 处置步骤：
  1. 看失败在哪一步（`~/t030_scratch/logs/daily/<YYYYMMDD>/status` 最后一行、对应步骤日志），判断它是否影响四维输入：
     研究池 F2（`data/line_a_v2/runs/<D>/f2_*`）在不在、数据湖有没有 D 的行情、失败的是否只是财报队列这类"从 lake 补新报告"的步骤；
  2. 决定补还是不补：
     - 补：`bash scripts/v2/daily_v2.sh --from <D> --to <D> --allow-failed-days`——用 `build_pillars.py --as-of <D>` 单独补这一天的公告缓存、特征与评分
       （清单记 git_head 与输入签名，与每日产物同目录、同规则版本）；运行清单里 `action: build_pillars_after_production_failure`、
       `note: "生产当日 FAILED，事后补算"`。**不写当日 `manifest_*.json`、不写 `regime_<D>`**（态势是整段序列重算的，D 的标签在下一份 `regime_<D+1>` 里），
       所以依赖"当日清单 rc = 0"的下游（如 arena 每日）不会把 D 当成正常日；
     - 不补：接受缺口，V2-A5-fwd 按"这一天没有评分"排除；运行清单里已记 `FAILED`、没有补算；
     - 补了的日子有评分，但它是晚建日，V2-A5-fwd 主分析同样排除；
  3. **不要改 `cron.log` 或 `status` 去伪造 `done`。** `RELEASED` 只由生产的放行写入（或按 `docs/line_a/reliability.md` 的手工步骤），它保留 CORE DONE 原行、写明来源，且 V2 记得住。
- 2026-10-26 的实际处置见 §实跑记录。

## 重跑旧日期的冲突（事件快照修订，设计行为）
事件表（增减持、股东户数等）按 `latest()` 取**最新一份每日快照**。Tushare 事后会修订历史记录，所以重算过去某天，可能和当时的产物不同：
10-31 Judge 重跑 2026-10-23，1470 × 92 里有 4 列 5 个值不同（601212.SH 一条 09-19 的减持记录在 10-30 快照里消失；三只股票的股东户数被修订）。
- 这时特征步骤写出 `<D>.conflict-<时间>.parquet`、原文件不动、该步 rc 1、评分记 skipped，**当日 rc 1——这是设计行为，不是代码错误**；
  conflict 文件保留的是**现在的口径**。
- 报错信息列出有差异的列与行数，例如
  `2026-10-23.parquet exists and differs; new result kept as 2026-10-23.conflict-….parquet; differing columns: e_holder_net_pct_90d (1 rows), … (re-running a past date: usually upstream event-snapshot revisions …)`。
- 补跑 / 重跑旧日期之前，可以先对比 features 清单 `inputs` 里事件快照的文件名与 sha256，预判会不会冲突；冲突文件是否清理由用户决定。

## 定时任务
已安装（2026-10-27，用户批准；`crontab -l`）。cron 的环境里没有 `XDG_RUNTIME_DIR` / `DBUS_SESSION_BUS_ADDRESS`，
`systemd-run --user` 会 `Failed to connect to bus`（10-27～10-31 04:30 的 8 次失败就是这个）：**cron 行必须带这两个变量**
（运行器也会在没设时补上，但以 cron 行显式设置为准）。现装的行：
```
30 4 * * 2-6 XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus bash /home/lenovo/projects/qmv2-integration/scripts/v2/daily_v2.sh >> /home/lenovo/t030_scratch/logs/daily/v2.log 2>&1
30 7 * * 2-6 XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus bash /home/lenovo/projects/qmv2-integration/scripts/v2/daily_v2.sh >> /home/lenovo/t030_scratch/logs/daily/v2.log 2>&1
50 11 * * 1-5 XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus bash /home/lenovo/projects/qmv2-integration/scripts/v2/premarket_ann.sh >> /home/lenovo/t030_scratch/logs/daily/premarket_ann.log 2>&1
```
新脚本对这三行不需要改参数就能用（无参数 = 补缺口；两次运行重叠时后一个 rc 75；04:30 没赶上的日子 07:30 或次日补上）。
建议（由主控改 crontab）再加 `QM_HEAVY_LOCK=/home/lenovo/c3_scratch/heavy.lock`，和手工 heavy_run 任务共用一把锁，例如
```
30 4 * * 2-6 XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus QM_HEAVY_LOCK=/home/lenovo/c3_scratch/heavy.lock bash /home/lenovo/projects/qmv2-integration/scripts/v2/daily_v2.sh >> /home/lenovo/t030_scratch/logs/daily/v2.log 2>&1
```
（07:30 与 11:50 两行同样加。）时间说明：生产运行 00:30（悉尼）开始，近几天 03:41～06:07 完成，慢的日子到中午（10-29 的运行 10-30 12:15 才 done）；
缺口模式下这类日子由下一次运行补上。早盘一行：北京时间 08:50 = 悉尼夏令时 11:50；4 月初夏令时结束后改成 `50 10`，或在 crontab 里设 `CRON_TZ=Asia/Shanghai` 后写 `50 8 * * 1-5`。

## 实跑记录
### 2026-10-23（2026-10-26，提交 68fe76d，旧入口、当时 3G 单元）
- `qm-alpha-daily-v2-20261026T123447` rc 0；ann 缓存已全、features / scores / veto / regime 全部 `identical`（与回填逐位相同）。当时数据湖更小、不加载模型，3G 能过；10-31 起不再成立（见规则 7）。

<!-- d3-rework-runs:begin -->
### D3 返工后（2026-10-31）
- **4G 下的旧入口实跑**（主控，`heavy_run.sh ... 4G` 逐日 `--as-of`）：10-27、10-28、10-29、10-30 四份当日清单 rc 全为 0
  （`daily/2026-10-2{7,8,9}/manifest_20261031T1127..1132*.json`、`daily/2026-10-30/manifest_20261031T113817.json`）；同样的日子在 3G 下 OOM。
- **新入口实跑**（Ops，19:31，提交 44924ec）：cron 一样的干净环境（`env -i` + 两个总线变量），外层 `heavy_run.sh ops-e2e-daily 4G` 套着
  `daily_v2.sh --as-of 2026-10-30`；里层 `run_unit.sh` 起 `qm-v2-daily-20261030-20261031T193107`（MemoryMax=4G，门槛 3496 MB，开跑时可用 3639 MB）。
  rc 0；当日清单 `daily/2026-10-30/manifest_20261031T194125.json`：ann 0 天（缓存已全）、features / scores / veto / regime 全部 `identical`、
  regime 前缀 1896 天逐位相同、state high_vol_defense；运行清单 `daily/_runs/run_20261031T193107.json`。
  **采样峰值 `peak_sampled_mb = 3086`**（每 5 s 采 `MemoryCurrent`，真实峰值可能略高；3G 下 anon-rss 3.11–3.13 GB 被杀），4G 留约 1 GB 余量。
  耗时 10 分 24 秒（特征步骤 549 s，正常约 40 s）：当时机器上另有约 2.3 GB 的后端在跑，可用内存紧，换页拖慢；不影响结果。
- 同一环境紧接着：`heavy_run.sh ops-e2e-pre 4G` 套 `premarket_ann.sh --date 2026-10-26`，单元 `qm-v2-premarket-ann-20261031T194234`，rc 0，83 s，
  模型模式（开跑时可用 3846 MB）；1750 条、否决 4 条，`latest_fetch_bj` 2026-10-23 22:51:46，与 10-26 当时的产物一致（只追加一组新文件）。
  再跑一次无参数的 `daily_v2.sh`：`up to date: last built 2026-10-30 >= last production done 2026-10-30`，rc 0，没有起单元。
- **还没在新入口上实跑的路径**：需要补公告缓存（加载 MacBERT）的日子。10-31 时缓存已补到 10-30，下一个这样的日子是 11-02（11-03 04:30 的 cron）；
  届时看 `~/t030_scratch/logs/capped/v2-daily-20261102-*.result` 的 `peak_sampled_mb`，超过约 3700 MB 就该把上限调到 4.5G 或拆步骤。
- **2026-10-26（生产 FAILED，事后补算）**：生产运行 10-27 01:29 在 fin_queues 步骤失败（`cron.log`：`FAILED 2026-10-26`，`status` 停在 `fin_queues start`），
  `done 2026-10-26` 不存在。研究池 F2 与数据湖行情都在，失败的财报队列只影响"lake_pit 覆盖末日之后从 lake 补的新报告"，所以补算：
  19:25 `heavy_run.sh ops-bf-20261026 4G ... scripts/v2/build_pillars.py --as-of 2026-10-26`，rc 0，写出 `features/.../2026-10-26.parquet`（1467 行）+ 清单、
  `scores/.../2026-10-26.parquet` / `.veto.parquet` + 清单。记录：`daily/2026-10-26/production_status_<时间>-ops.json` 与 `daily/_runs/run_<时间>-ops.json`（`production_status: FAILED`、
  `note: 生产当日 FAILED，事后补算`）。第一份记录（`…_20261031T193107.json`）指向的运行清单被同一秒起名的 `daily_v2.sh --as-of 2026-10-30` 清单覆盖了
  （缺陷：清单用普通写入；已改为独占创建、重名加序号，见测试 `test_daily_run_manifest_never_overwrites`），所以另写了一份 `-ops` 记录取代它，`supersedes` 字段写明原因。没有写 10-26 的当日 `manifest_*.json` 与 `regime_2026-10-26`，没有改 `cron.log`。
<!-- d3-rework-runs:end -->

# 早盘公告增量刷新（D3b）

- 代码：`quantmind/v2/pillars/ann_refresh.py`、`scripts/v2/premarket_ann.sh`（`run_unit.sh` 受限单元，缺省上限 4G，CPU）；
  测试 `tests/v2/test_pillars_ann_refresh.py`（离线：假公告分区、假日历、临时目录）、`tests/v2/test_daily_v2_scripts.py`（入口脚本）。
- 作用：交易日 D 开盘前，把"上一交易日收盘后到 D 09:00（北京时间）"新可用的巨潮公告分类，并单独列出事件否决命中，供 D1 盘前作战页面显示"盘前新公告"。
  **D1 的代码没有改**（Delta 的文件域），由 Delta 按下面的字段接入。

## 规则
1. 输入只读巨潮元数据分区 `data/lake/text/cninfo/_parts/<YYYYMMDD>.parquet`（不改抓取脚本），读上一交易日到 D 的每个自然日分区。
2. 时点用平台的 `announcementTime`（毫秒；带时分秒；实测口径、非官方定义，Grok 核查结论），缺失时退回 `publish_ts_bj`。
   窗口 = 按 A1 规则 2（`common.avail_cninfo`，盘中截止 15:00）**首个可用交易日 = D**，且带时分的公告时间 **≤ D 09:00:00**：
   - 上一交易日 15:00:00 之后（15:00:00 本身算盘中，不进）、周末 / 节假日、D 当天 00:00–09:00:00 的带时分公告 → 进；
   - 只有日期（00:00:00）的公告按"次日可用"：日期早于 D → 进；日期就是 D → 次日可用，不进（计入 `date_only_dated_today_deferred`）；
   - D 当天 09:00 之后的带时分公告 → 不进（计入 `timed_after_cutoff`）。
3. 只用 `fetched_at ≤ D 09:00` 的抓取记录（之后才抓到的当时不可知，计入 `fetched_after_cutoff`）；`fetched_at` 缺失的行目前保留并计入 `fetched_at_missing`
   （现有分区里没有缺失值）。同一公告多次抓取按 `announcementId` 去重，保留截止前最后一次，`n_fetches` 记次数。
   **分区会被重写**（见 §数据覆盖），所以"同一天重跑可复现"只在分区没被重写时成立。
4. 分类器：与旁路相同的 MacBERT（`configs/line_a_v2/ann_classifier.json`，全量、不加 pillars 缓存用的预筛）。`--classifier auto`（缺省）时，
   **单元里可用内存 < 2000 MB 就降级为标题规则**；模型加载失败也自动降级。两种情况都在每行 `source` = `rule` 和清单 `classifier.mode / reason` 里标明。
   **在 6 GB 的 WSL 上，08:50 时可用内存常常不到 2000 MB，会是规则模式**（Judge 10-31 复核运行：`MemAvailable 1367 MB < 2000 MB` → rule；
   与模型结果比：event_type 一致 97.0%、importance 97.5%、两个否决列 100%、st_warning 99.9%）。**D1 必须显示 `source` 与 `classifier.reason`。**
   分类器本身抛错时：标题照样输出、分类列为空，清单 `classifier.mode = failed` 加错误，rc 1。
5. 否决判定与 pillars-v4 完全相同（`events.ann_flags`）：`veto_investigation`（类型 investigation 或标题含"立案"，排除结案 / 撤销等）、
   `veto_delisting_risk`（类型 delisting_risk，非"解除"阶段，排除"不触及"等）；另加 `st_warning`（类型 st_change 且非解除，**提示，不是否决**）。
   三者任一命中的行另存 `veto_<时间>.parquet`，清单 `veto_hits` 也列出。
6. 只追加：每次运行新写一组 `premarket_ann/<D>/ann_<时间>.parquet`、`veto_<时间>.parquet`、`manifest_<时间>.json`（时间重复就加序号），从不覆盖；
   D1 取该日目录里时间最新的一组。非交易日直接退出 0。
7. 入口：单实例 `flock -n`（`~/t030_scratch/locks/premarket_ann.lock`，已有实例 rc 75）；`run_unit.sh` 受限单元，上限 `QM_PREMARKET_MEM`（4G），
   开跑前要求 `MemAvailable ≥ QM_PREMARKET_NEED_MB`（1024 MB：规则模式够用；模型模式要单元里 ≥ 2000 MB）。
   盘前有时限，等待上限比每日增量短：锁 / 内存各最多 900 s、运行最多 1200 s，等不到 rc 120 / 121 并写明原因。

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
- 10-17 之后的分区由**生产日运行的 cninfo 步骤**写入：北京时间约 23:40～01:20（生产慢的日子更晚），每次把**最近 4 个分区整体重抓重写**
  （例如 10-27～10-30 四个分区的 `fetched_at` 全是 10-31 01:01～01:19）。
- 所以正常日 08:50 运行能看到上一交易日 15:00 之后、约 01:00 前抓到的公告；**看不到 D 当天约 01:00 之后的早间公告**。产物只覆盖已抓到的部分，`latest_fetch_bj` 如实给出。
- **历史日期不可复现**：分区被后来的运行重写后，`fetched_at` 都晚于当时的 09:00 截止，重跑 `--date` 旧日期会得到很少甚至 0 条（全部 `fetched_after_cutoff`）。
  当时的结果以当时写出的那组 `ann_<时间>.parquet` 为准。
- 要覆盖 D 当天 01:00–09:00 的公告，需要 08:30 前后再抓一次元数据（不在 D3 范围，没有改抓取；需要的话由主控安排）。

## 用法
```bash
bash scripts/v2/premarket_ann.sh                        # D = 今天（北京时间）
bash scripts/v2/premarket_ann.sh --date 2026-10-26 --classifier rule
```
退出码：0 成功（含规则降级）；1 读取或分类失败（看清单）；75 已有实例在跑；120 / 121 / 124 / 125 / 128 / 137 见 §运行器。
定时：交易日北京时间 08:50（cron 行见上面 §定时任务）；非交易日脚本自己退出 0。

## 2026-10-26 早盘实跑（旧入口，3G 单元）
- `premarket_ann.sh --date 2026-10-26` 两次（`20261026T124221`、`20261026T124850`，提交 9fff0c7），rc 0、模型模式（macbert-x4v2.2，当时可用内存 9.8 GB），两次逐位相同、都保留。
- 输入只有 10-23 分区（1765 条，最后抓取 2026-10-23 22:51:46 北京时间）；窗口内 1750 条；在 10-23 研究池里的 535 条。
- 否决命中 4 条，都是 `veto_delisting_risk`：元道退、*ST康佳A（同时 st_warning）、*ST萃华、*ST卓然；立案 0 条。
