# regime-v4 影子版的每日接入（U4 后续）

入口：`scripts/v2/regime_v4_daily.sh`（`close` 收盘后 / `premarket` 盘前）。规则与预登记：`docs/v2/prereg/U4_regime_v4.md`。
v4 只作影子：不进盘前计划、A5、竞技场；接口 `/api/v2/regime-v4/*` 的每个响应都带"待验证"。**crontab 由主控请用户确认后再装，本文件只给建议。**

## 两种模式

| 模式 | 什么时候 | 做什么 | 单元 |
|---|---|---|---|
| `close`（a） | 生产日运行 done 之后（读 `~/t030_scratch/logs/daily/cron.log` 的 `done <D>` 或 `<YYYYMMDD>/status` 的 `ALL DONE`） | ① 拉收盘类数据：`ext_data --series index_daily repo_daily shibor new_share --start <首个待建日 − 20 天> --end <北京时间今天>`；② 逐日 `build --as-of D` | 取数 `qm-regime-v4-fetch-close-<时间>`（1G）；每天 `qm-regime-v4-<YYYYMMDD>-<时间>`（2G，实测峰值 1.06 GB） |
| `premarket`（b） | 决策日 D′ 北京时间 **05:30 ≤ 现在 < 09:15** | ① 拉外盘 / 汇率：`ext_data --series index_global fx_daily`；② `build --overlay-for D′` | `qm-regime-v4-fetch-premarket-<时间>`（1G）、`qm-regime-v4-overlay-<YYYYMMDD>-<时间>`（2G） |

- **补缺口**：`close` 不带参数时，建"最后一个已建的 v4 标签之后 → 生产最后 done 日期"之间的每个交易日（已建的跳过，不重算）。
  上一份文件到 D 最多相隔 61 个交易日（`config.yaml` 注释），再长 `build` 报错，要走一次 `--backfill`（≥ 2 GB，heavy_run）。
- **取数在前、建标签在后**：取数失败（`ext_data` 非 0：1 错误 / 2 TLS / 3 时间门）就停，不建任何标签；`ext_data` 本身"全部或全不"，失败不写快照。
  建标签逐日一个单元，某天失败就停在那天；产物都是整文件原子写入。写 D 之前 `build` 还会核对：D 的中证全指 / 沪深 300 收盘有值、
  回购快照覆盖到 D 的资金面观测日，否则报错不写（避免缺数据时标签静默变错）。
- **单实例**：`flock -n`（两种模式共用一把锁 `~/t030_scratch/locks/regime_v4_daily.lock`），已有实例在跑时退出码 75。
- **全局重任务锁**：单元经 `scripts/v2/run_unit.sh` 起，`QM_HEAVY_LOCK` 的约定与 `daily_v2.sh` 相同（cron 行带
  `QM_HEAVY_LOCK=/home/lenovo/c3_scratch/heavy.lock`，与手工 heavy_run 任务、V2 每日增量互相排队）。
- **运行清单**：每次调用写 `data/line_a_v2/v2/regime/regime-v4-2026-10-31/_runs/daily_<模式>_<时间>.json`（只新建、不覆盖；`--dry-run` 不写）；
  取数另有 `data/line_a_v2/v2/market_ext/_runs/fetch_<北京时间>.json`（每次请求的毫秒时刻、限速决策）。
- 退出码：0 成功或无事可做；1 某步失败；2 用法 / 计划错误；3 没准备好（生产未 done、时间窗外、D 的标签还没建、叠加层还没有合格的外盘时段）；
  75 已有实例；120 / 121 / 124 / 125 / 128 / 137 同 `run_unit.sh`。
- 其他选项：`close --as-of D`、`close --from D1 --to D2`、`close --fetch-only`（只拉收盘类数据）、`premarket --for D′`、`--dry-run`。

## 建议的 cron（主控请用户确认后再装）
时间按悉尼本地时间写。北京时间 = 悉尼夏令时（AEDT，UTC+11）− 3 小时；悉尼标准时（AEST，UTC+10，2027-04-04 起）− 2 小时。
```
# (a) 收盘后：排在 V2 每日增量（04:30 / 07:30）之后；AEDT 07:45 = 北京 04:45
45 7 * * 2-6 XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus QM_HEAVY_LOCK=/home/lenovo/c3_scratch/heavy.lock bash /home/lenovo/projects/qmv2-integration/scripts/v2/regime_v4_daily.sh close >> /home/lenovo/t030_scratch/logs/daily/regime_v4.log 2>&1
# (b) 盘前：AEDT 09:30 = 北京 06:30（在 06:00～08:30 之间）
30 9 * * 1-5 XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus QM_HEAVY_LOCK=/home/lenovo/c3_scratch/heavy.lock bash /home/lenovo/projects/qmv2-integration/scripts/v2/regime_v4_daily.sh premarket >> /home/lenovo/t030_scratch/logs/daily/regime_v4.log 2>&1
```
- **4 月夏令时结束后**（AEST）：(a) 07:45 AEST = 北京 05:45，不用改；(b) 改成 `30 8 * * 1-5`（08:30 AEST = 北京 06:30）。
  不改也行：09:30 AEST = 北京 07:30，仍在 06:00～08:30 之内。也可以在 crontab 里设 `CRON_TZ=Asia/Shanghai` 后写北京时间
  （(a) `45 4 * * 2-6`、(b) `30 6 * * 1-5`），但要先确认本机 cron 支持 CRON_TZ。
- (b) 的时刻要考虑汇率日线：FXCM 日线收盘是美东 17:00，美国冬令时（11 月 → 3 月）= 北京 06:00，可得时刻按规则再加 30 分钟 = **06:30**；
  10-31 那次取数（北京 08:55）时 10-30 的日线还没发布。所以 06:30 这一刻拉，汇率很可能还拿不到（叠加层的 `fx_cnh_chg` 为空，ext_shock 只用有值的项）。
  如果想让汇率更常进叠加层，把 (b) 放晚到 AEDT 10:30（北京 07:30）；叠加层只写一次（已写过的 D′ 再跑是 rc 0 "already written"），所以不能靠第二次运行补。
- (a) 只依赖数据湖与价格面板，不依赖 V2 每日增量的产物；生产慢的日子（中午才 done），当天 07:45 是 rc 0"up to date"，第二天的 07:45 补上；
  这时 D′ 早上的 (b) 会因为 D 的标签还没建而 rc 3（不写叠加层）。

## 实跑记录
### 2026-11-01 02:52 AEDT（北京 10-31 23:52），工作树 qmv2-alpha，cron 一样的干净环境
`env -i XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus QM_HEAVY_LOCK=/home/lenovo/c3_scratch/heavy.lock bash scripts/v2/regime_v4_daily.sh …`
- `close`：last_built 2026-10-30、生产最后 done 2026-10-30 → "up to date"，rc 0，没有起单元。
- `close --fetch-only`：`qm-regime-v4-fetch-close-20261101T025217`（MemoryMax 1G，需求 424 MB，可用 5334 MB），rc 0，15 秒；
  6 次请求（≤ 12 / 61 秒），清单 `market_ext/_runs/fetch_20261031T235218.json` 记录毫秒 `request_at` 与限速决策；写了 4 个快照
  （000985 15 行、repo 45 行、shibor 15 行到 10-30；new_share 6 行，申购日到 10-29）；运行清单 `regime-v4-2026-10-31/_runs/daily_close_20261101T025217.json`。
  token 在清单与单元日志里 0 处出现。
- `premarket --for 2026-11-02 --dry-run`（真实时钟）：北京 10-31 23:52 不在 11-02 05:30～09:15 之内 → rc 3，没有起单元。
- `premarket --dry-run`，`QM_NOW_BJ=2026-11-02T06:30+08:00`：计划 = 拉 index_global / fx_daily（10-13 → 11-02）+ 建 11-02 叠加层，rc 0，没有起单元。
  真实的 (b) 要等 11-02（周一）北京 05:30 之后才有新的外盘时段。
