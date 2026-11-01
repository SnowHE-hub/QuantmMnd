# regime-v4 影子版的每日接入（U4 后续）

入口：`scripts/v2/regime_v4_daily.sh`（`close` 收盘后 / `premarket` 盘前）。规则与预登记：`docs/v2/prereg/U4_regime_v4.md`。
v4 只作影子：不进盘前计划、A5、竞技场；接口 `/api/v2/regime-v4/*` 的每个响应都带"待验证"。**crontab 由主控请用户确认后再装，本文件只给建议。**

## 两种模式

| 模式 | 什么时候 | 做什么 | 单元 |
|---|---|---|---|
| `close`（a） | 生产日运行 done 之后（读 `~/t030_scratch/logs/daily/cron.log` 的 `done <D>` 或 `<YYYYMMDD>/status` 的 `ALL DONE`） | ① 拉收盘类数据：`ext_data --series index_daily repo_daily shibor new_share --start <首个待建日 − 20 天> --end <北京时间今天>`；② 逐日 `build --as-of D`；③ 补建迟到的叠加层（见下） | 取数 `qm-regime-v4-fetch-close-<时间>`（1G）；每天 `qm-regime-v4-<YYYYMMDD>-<时间>`（2G，实测峰值 1.06 GB）；叠加层 `qm-regime-v4-overlay-<YYYYMMDD>-<时间>`（2G） |
| `premarket`（b） | 决策日 D′ 北京时间 **05:30 ≤ 现在 < 09:15** | ① 拉外盘 / 汇率：`ext_data --series index_global fx_daily`；② D 的标签已建 → `build --overlay-for D′`；D 还没建 → 拉完外盘后返回 3 | `qm-regime-v4-fetch-premarket-<时间>`（1G）、`qm-regime-v4-overlay-<YYYYMMDD>-<时间>`（2G） |

- **补缺口**：`close` 不带参数时，建"最后一个已建的 v4 标签之后 → 生产最后 done 日期"之间的每个交易日（已建的跳过，不重算）。
  上一份文件到 D 最多相隔 61 个交易日（`config.yaml` 注释），再长 `build` 报错，要走一次 `--backfill`（≥ 2 GB，heavy_run）。
- **生产 done 晚的日子**（10-29 的生产 10-30 12:15 才 done）：
  - 盘前 (b) 时 D 还没建：(b) **照样先把外盘 / 汇率拉下来**（这些记录的 fetched_at 在 D′ 09:15 之前），然后返回 3；
  - 之后某次 (a) 建好 D，且已过 D′ 09:15、D′ 还没有叠加层 → (a) **补建 D′ 的叠加层**。按 §2.4 的 live 规则只用 fetched_at ≤ D′ 09:15 的记录，
    所以用的正是 (b) 拉下来的那批时段，不会用到盘前拿不到的数据；
  - 只补决策日 ≥ `overlay.live_start`（2026-11-02）的；更早的不补（预登记 §11.10）。`premarket` 在 09:15 之后手工运行时也只补建、不再拉取。
- **取数在前、建标签在后**：取数失败（`ext_data` 非 0：1 错误 / 2 TLS / 3 时间门）就停，不建任何标签；`ext_data` 本身"全部或全不"，失败不写快照。
  建标签逐日一个单元，某天失败就停在那天（后面的日子与迟到的叠加层都不跑）；产物都是整文件原子写入。写 D 之前 `build` 还会核对：D 的中证全指 / 沪深 300 收盘有值、
  回购快照覆盖到 D 的资金面观测日，否则报错不写（避免缺数据时标签静默变错）。
- **单实例**：每种模式一把锁（`~/t030_scratch/locks/regime_v4_daily_close.lock` / `_premarket.lock`，`flock -n`），同一模式已有实例在跑时退出码 75；
  两种模式互不阻塞。两者都可能建同一个 D′ 的叠加层（close 补迟到的、premarket 09:15 之后手工补）。
  **「两种模式的单元串行运行」「同一个叠加层第二次建只做比对（write_or_compare：相同 → identical，不同 → 另存 conflict 并报错）」这两点
  都依赖两种模式用同一把 `QM_HEAVY_LOCK`**：两条 cron 都带 `QM_HEAVY_LOCK=/home/lenovo/c3_scratch/heavy.lock`；
  手工运行时也要带同一个值——不带的话 run_unit 用缺省锁 `~/t030_scratch/locks/heavy.lock`，和 cron 起的单元不是同一把锁，
  两个单元可能同时建同一个叠加层（两边都是 tmp → replace 原子写，结果相同，但不再保证「第二次只做比对」）。
- **全局重任务锁**：单元经 `scripts/v2/run_unit.sh` 起，`QM_HEAVY_LOCK` 的约定与 `daily_v2.sh` 相同（cron 行带
  `QM_HEAVY_LOCK=/home/lenovo/c3_scratch/heavy.lock`，与手工 heavy_run 任务、V2 每日增量互相排队）。
- **隔离试跑**：`QM_V2_OUT`（产物根）、`QM_V2_MARKET_EXT`（取数快照根）有值时**会传进单元**（`systemd-run --user` 不继承调用者环境，脚本显式带上；
  有一条用真 `run_unit.sh` 的测试）。`QM_NOW_BJ`、`QM_V2_TRADE_DAYS` 只影响计划步骤，**不进单元**：单元里用的是真实时钟和真实交易日历，只用于测试。
- **运行清单**：每次调用写 `data/line_a_v2/v2/regime/regime-v4-2026-10-31/_runs/daily_<模式>_<时间>.json`（只新建、不覆盖；`--dry-run` 不写；
  记录 `ew_ret_formula`）；取数另有 `data/line_a_v2/v2/market_ext/_runs/fetch_<北京时间>.json`（每次请求的毫秒时刻、限速决策）。
- 退出码：0 成功或无事可做；1 某步失败；2 用法 / 计划错误；3 没准备好（生产未 done、05:30 之前、D 的标签还没建、叠加层还没有合格的外盘时段）；
  75 同一模式已有实例；120 / 121 / 124 / 125 / 128 / 137 同 `run_unit.sh`。
- 其他选项：`close --as-of D`、`close --from D1 --to D2`、`close --fetch-only`（只拉收盘类数据）、`premarket --for D′`、`--dry-run`。

## cron（2026-11-01 用户同意后由主控安装，下面是装上的两行）
时间按悉尼本地时间写。北京时间 = 悉尼夏令时（AEDT，UTC+11）− 3 小时；悉尼标准时（AEST，UTC+10，2027-04-04 起）− 2 小时。
```
# (a) 收盘后，一天两次：AEDT 07:45 / 09:45 = 北京 04:45 / 06:45（排在 V2 每日增量 04:30 / 07:30 之后；第二次应对生产 done 晚）
45 7,9 * * 2-6 XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus QM_HEAVY_LOCK=/home/lenovo/c3_scratch/heavy.lock bash /home/lenovo/projects/qmv2-integration/scripts/v2/regime_v4_daily.sh close >> /home/lenovo/t030_scratch/logs/daily/regime_v4.log 2>&1
# (b) 盘前：AEDT 10:30 = 北京 07:30（北京 07:30～08:00 之间；汇率日线大概率已可得）
30 10 * * 1-5 XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus QM_HEAVY_LOCK=/home/lenovo/c3_scratch/heavy.lock bash /home/lenovo/projects/qmv2-integration/scripts/v2/regime_v4_daily.sh premarket >> /home/lenovo/t030_scratch/logs/daily/regime_v4.log 2>&1
```
- **运维提醒：2027-04-04 起 premarket 那行改为 `30 9 * * 1-5`**（crontab 里已加注释）。
- **4 月夏令时结束后**（2027-04-04 起 AEST）：(a) 不用改（07:45 / 09:45 AEST = 北京 05:45 / 07:45）；
  (b) 改成 `30 9 * * 1-5`（09:30 AEST = 北京 07:30）——不改的话 10:30 AEST = 北京 08:30，离 09:15 截止只剩 45 分钟，还来得及但余量小。
  也可以在 crontab 里设 `CRON_TZ=Asia/Shanghai` 后直接写北京时间（(a) `45 4,6 * * 2-6`、(b) `30 7 * * 1-5`），但要先确认本机 cron 支持 CRON_TZ。
- 为什么 (b) 放在北京 07:30：FXCM 汇率日线收盘是美东 17:00，美国冬令时（11 月 → 3 月）= 北京 06:00，按规则可得时刻 = 06:30；
  10-31 北京 08:55 拉取时 10-30 的日线还没发布，所以越早拉越可能拿不到汇率（叠加层的 `fx_cnh_chg` 为空，ext_shock 只用有值的项）。
  07:30 比 06:30 多 1 小时余量，离 09:15 截止还有 1 小时 45 分钟。叠加层每个 D′ 只写一次（再跑 rc 0 "already written"），不能靠第二次运行补汇率。
- 三条运行的先后：(a) 07:45 → (a) 09:45 → (b) 10:30（AEDT）。生产在 10:30 之后才 done 的日子：(b) 拉完外盘返回 3；第二天 07:45 的 (a) 建好 D 后，
  用前一天 (b) 拉到的时段补建 D′ 的叠加层。(a) 只依赖数据湖与价格面板，不依赖 V2 每日增量的产物。

## 实跑记录
### 2026-11-01 修复：live 叠加层先按截止时刻截取快照、再去重（Judge P6.2 复验三）
之前 live 模式先把所有快照去重（同主键取最晚拉到的）、再按 fetched_at ≤ D′ 09:15 过滤：截止之后的重拉会顶掉截止之前的记录，
随后又被过滤掉，补建出来的叠加层成了空行。现在每个 D′ 用 `load_series(..., as_of_fetch=D′ 09:15)` 先截取再去重；
测试 `test_live_overlay_uses_pre_cutoff_snapshot_when_refetched_after_cutoff`（快照 A 截止前 + 快照 B 截止后 → 用 A）。第一次真实的 premarket 是 11-02 AEDT 10:30，修复在那之前合并。

### 2026-11-01 02:52 AEDT（北京 10-31 23:52），工作树 qmv2-alpha，cron 一样的干净环境（beaa48f 版本）
`env -i XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus QM_HEAVY_LOCK=/home/lenovo/c3_scratch/heavy.lock bash scripts/v2/regime_v4_daily.sh …`
- `close`：last_built 2026-10-30、生产最后 done 2026-10-30 → "up to date"，rc 0，没有起单元。
- `close --fetch-only`：`qm-regime-v4-fetch-close-20261101T025217`（MemoryMax 1G，需求 424 MB，可用 5334 MB），rc 0，15 秒；
  6 次请求（≤ 12 / 61 秒），清单 `market_ext/_runs/fetch_20261031T235218.json` 记录毫秒 `request_at` 与限速决策；写了 4 个快照
  （000985 15 行、repo 45 行、shibor 15 行到 10-30；new_share 6 行，申购日到 10-29）；运行清单 `regime-v4-2026-10-31/_runs/daily_close_20261101T025217.json`。
  token 在清单与单元日志里 0 处出现。
- `premarket --for 2026-11-02 --dry-run`（真实时钟）：北京 10-31 23:52 不在 11-02 05:30～09:15 之内 → rc 3，没有起单元。
- `premarket --dry-run`，`QM_NOW_BJ=2026-11-02T06:30+08:00`：计划 = 拉 index_global / fx_daily（10-13 → 11-02）+ 建 11-02 叠加层，rc 0，没有起单元。
  真实的 (b) 要等 11-02（周一）北京 05:30 之后才有新的外盘时段。
