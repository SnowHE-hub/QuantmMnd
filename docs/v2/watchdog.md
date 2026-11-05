# 后台值班 `scripts/v2/v2_watchdog.sh`

电脑夜里关机、睡眠或白天重启之后，00:30 的生产影子会被错过，U16 批跑和 lake_pit 刷新也不会自己回来。值班脚本每 15 分钟看一次，把这些任务接回来。

**它不做的事**：不改 crontab，不删除任何东西，不碰 DeepSeek，不关证书校验，不打印密钥，不停止任何单元。

## 1. 安装（由你自己执行）

### 1.1 cron 行
在 WSL 里运行 `crontab -e`，加这一行：

```
*/15 * * * * XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus QM_HEAVY_LOCK=/home/lenovo/c3_scratch/heavy.lock bash /home/lenovo/projects/qmv2-integration/scripts/v2/v2_watchdog.sh >> /home/lenovo/t030_scratch/logs/daily/watchdog.log 2>&1
```

先试一次，只打印计划、什么都不执行：

```
bash /home/lenovo/projects/qmv2-integration/scripts/v2/v2_watchdog.sh --dry-run
```

### 1.2 Windows 重启后自动拉起 WSL
Windows 重启后 WSL 不会自己启动，cron 和值班也就都不会运行。在**以管理员身份打开的 PowerShell** 里运行：

```powershell
schtasks /Create /TN "QuantMind-WSL-Start" /TR "wsl.exe -d Ubuntu -- true" /SC ONLOGON /F
```

schtasks 建的任务默认“只在接通电源时启动”，笔记本用电池开机时就不会运行。接着运行下面两行关掉这个限制：

```powershell
$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Set-ScheduledTask -TaskName "QuantMind-WSL-Start" -Settings $s
```

- 验证：`schtasks /Run /TN "QuantMind-WSL-Start"`，然后 `wsl -l -v` 应显示 Ubuntu 是 Running；
- 查看：`schtasks /Query /TN "QuantMind-WSL-Start" /V /FO LIST`；
- 删除：`schtasks /Delete /TN "QuantMind-WSL-Start" /F`。

这个任务只在**登录时**触发：Windows 更新重启后如果停在登录界面，要等你登录，WSL 才会起来。睡眠时 WSL 也停着，唤醒后最多 15 分钟值班接上。

## 2. 暂停和恢复

| 想做的事 | 操作 |
|---|---|
| 暂停全部值班 | `touch ~/t030_scratch/logs/daily/watchdog.pause` |
| 恢复 | `rm ~/t030_scratch/logs/daily/watchdog.pause` |
| 彻底关掉 | `crontab -e`，在那一行行首加 `#` |
| 只让 U16 停下、别被续跑 | `bash scripts/v2/t054_ext_batch.sh stop`（写 STOP 文件，值班看到就不动） |
| 只让 lake_pit 停下、别被续拉 | `touch /home/lenovo/projects/quantmind/data/lake_pit_snapshots/.staging_20261101/STOP`（下次人工续拉时脚本会清掉它） |

- 暂停只影响值班自己，已经在运行的任务继续运行。
- **不要用 `t054_ext_batch.sh stop-now` 来长期停 U16**：它和 Windows 关机一样，给批跑发 SIGTERM，停止原因都是“收到停止请求”，又没有 STOP 文件，值班分不清，会把它续跑起来。要长期停就用 `stop`。

## 3. 每轮做什么

每一步写一行到 `~/t030_scratch/logs/daily/watchdog.log`：`时间 wd 步骤 动作 细节`。

| 步骤 | 条件 | 动作 |
|---|---|---|
| `prod` 生产补跑 | E > `last_end`，生产不在运行，不在给 cron 让路的时段 | 单元 `qm-wd-prod-<E>`，`END_OVERRIDE=E` 运行 `cron_daily_shadow.sh`，输出接到 `cron.log` |
| `v2` / `regime` 下游 | 最新 done 的日期没被覆盖，今天的 cron 时段已过，生产不在运行 | 单元 `qm-wd-v2-<D>` / `qm-wd-regime-<D>` 各调用一次 `daily_v2.sh` / `regime_v4_daily.sh close`，环境变量与 cron 行相同，输出接到 `v2.log` / `regime_v4.log` |
| `u16` 续跑 | 单元不在运行，没有 STOP，还有能跑的臂 | `t054_ext_batch.sh full <能跑的臂> "watchdog resume <时间>"` |
| `lakepit` 续拉 | 暂存目录在，没有 STOP，单元不在运行，正式目录不存在，生产不在运行 | `capped.sh beta2-lakepit 1800M ...`，先给旧的 `.log` / `.rc` 留副本 `.bak_<时间>` |

动作：`ok` 无事可做；`skip` 条件不满足；`hold` 这一轮先等；`START` 起了任务；`WARN` 下游非 0 退出；`ALERT` 要人看。

### E 怎么算
E = 最新一个已收盘、数据可用的交易日：北京时间 20:00 之前不算当天。

日历用 `trade_cal_sse ∪ trade_cal_sse_future`，与 `Calendar.load()` 相同，不调网络。不能只读 `trade_cal_sse`：它由生产自己更新，生产断档时它也停在断档前，E 就永远追不上 `last_end`（11-06 核实时两表重叠部分零差异）。

### 给 cron 让路
- 生产：E 就是北京今天时，等 00:30 的 cron 自己跑，到本地 00:50 为止；00:50 之后生产还没动，值班才起。本地 00:25–00:50 什么情况下都不起生产。
- 下游：周二至周六，`daily_v2` 到 07:45、`regime close` 到 10:00 之前不调用，这之前 cron 还有机会。其它日子没有 cron 时段，随时可以调用。

## 4. 看到 ALERT 怎么办

查看：`grep ALERT ~/t030_scratch/logs/daily/watchdog.log | tail`

重试闸门：同一目标同一天（北京日期）最多起 3 次，两次之间至少隔 60 分钟，第二天重新计数。记录在 `~/t030_scratch/logs/daily/watchdog_state/`，只追加。

| ALERT | 含义 | 处理 |
|---|---|---|
| `prod ... 今天已试 3 次` | 生产连续失败 | 看 `cron.log` 和 `logs/daily/<E>/status`。修好后第二天自动重试，或手工 `END_OVERRIDE=<E> bash .../cron_daily_shadow.sh` |
| `prod ... 已有 ALL DONE ... last_end 没更新` | 生产做完了，但入口脚本在写 `last_end` 之前被杀 | 确认 ALL DONE 属实后，手工把 E 写进 `last_end`。值班不改这个文件，也不重跑 |
| `v2 ... rc=4` | 多日断档只有最后一天写 `done`，中间的日子被 `daily_v2.sh` 跳过 | 按 `docs/v2/daily_v2.md` §生产失败日，用 `--from D --to D --allow-failed-days` 补算，产物会标“事后补算” |
| `u16 ... 第二次` | 这个臂连续出错停了两次（只自动重启一次） | 查原因（常见是 FlashX 超时或断网），手工 `t054_ext_batch.sh full <臂> "<说明>"`。想让值班再有一次重启额度：把 `watchdog_state/u16_error_restarts.tsv` 改名 |
| `u16 ... 证书 / 快照 / 其它原因` | 臂不是因为预算或截止而停，值班不敢重启 | 看 `~/t030_scratch/logs/u16/`。证书错误要换网络，不关校验 |
| `lakepit ... rc=4 / rc=5` | 证书错误 / 完整性检查不过 | 见 `docs/v2/lake_pit_refresh.md`。人工续拉一次之后 `.rc` 就清掉了，值班恢复正常 |
| `facts ... 日历只到` | `trade_cal_sse_future` 已过期（现有数据到 2027-12-31） | 重新拉未来日历 |
| `round ... 连不上` | systemd 用户总线没起来 | 整轮不动：连不上时分不清单元是不是真的停了。一般下一轮就好；持续出现就按 handover 第 5 节重启 WSL |

### U16 的臂
| 停止原因（`runner_state.json`） | 值班的处理 |
|---|---|
| 软上限、硬预算拒绝、到节奏截止时间、案例数上限、案例池跑完 | 不重启 |
| 连续 N 案出错 | 只重启一次，第二次 ALERT |
| 收到停止请求（且没有 STOP 文件）、没有停止原因（被杀） | 续跑 |
| 证书校验失败、lake_pit 快照不对、试跑完成、不认识的原因 | 不重启，ALERT |

只续跑能跑的臂。`t054_ext.py` 用子集臂启动时，`runner_state.json` 只留这次的臂，被排除的臂的停止原因就没了，所以值班把不重启的臂记在 `watchdog_state/u16_arm_holds.tsv`。臂不在 `runner_state` 里时看这份记录，两边都没有的臂不启动。人工用 `full` 把某个臂带回来之后，它又出现在 `runner_state` 里，以 `runner_state` 为准。

## 5. 已知限制
- **多日断档只有最后一天写 done**：`END_OVERRIDE=E` 会一次补完 `(last_end, E]`，但 `cron_daily_shadow.sh` 只给 E 写 `done`。`daily_v2.sh` 缺省模式会跳过中间的日子，返回 rc 4，值班写一条 ALERT，不自动加 `--allow-failed-days`（这是要人决定的事后补算）。`regime_v4_daily.sh close` 不受影响，会逐日补齐。
- **生产白天补跑时可能和 lake_pit 抢 Tushare**：值班只保证生产运行期间不新起 lake_pit。lake_pit 已在运行时起生产，它的禁跑时段只避开 cron 的钟点。要避开就先放 STOP。
- **ALERT 只写日志**：没有推送。健康检查 `v2_health.sh` 还没有读它，每天看一眼上面的 `grep`。
- **自动重启的额度**：连续出错的臂总共只自动重启一次（改名记录文件才恢复）；生产、下游、U16、lake_pit 每天最多起 3 次。
- 2027-04-04 悉尼夏令时结束后，让路时段仍按本地时间算，cron 也是本地时间，不用改。
