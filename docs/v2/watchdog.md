# 后台值班 `scripts/v2/v2_watchdog.sh`

电脑夜里关机、睡眠或白天重启之后，00:30 的生产影子会被错过，U16 批跑和 lake_pit 刷新也不会自己回来。值班脚本每 15 分钟看一次，把这些任务接回来。

**它不做的事**：不改 crontab，不删除任何东西，不关证书校验，不打印密钥，不停止任何单元，不替人放 STOP。

**它起的生产有两个副作用**（脚本本身不碰 DeepSeek，也不碰显卡，但值班起的生产和 00:30 的生产完全一样）：
- **花钱**：网络可达时生产的 research 步骤会调用 DeepSeek，每次约 ¥13–14。一天最多重试 3 次，但 research 只在走到 ALL DONE 之后才跑。
- **占显卡**：`daily_shadow.sh` 开始时会 `stop qm-llama9b`，再用显卡打 ENS 分。夜里没人用，白天补跑时本机 Agent 后端会被停掉、显卡被占，生产跑完后不会自动恢复。不想被打断时先 `touch ~/t030_scratch/logs/daily/watchdog.pause`。

## 1. 安装（由你自己执行）

### 1.1 cron 行
在 WSL 里运行 `crontab -e`，加这一行：

```
*/15 * * * * XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus QM_HEAVY_LOCK=/home/lenovo/c3_scratch/heavy.lock bash /home/lenovo/projects/qmv2-integration/scripts/v2/v2_watchdog.sh >> /home/lenovo/t030_scratch/logs/daily/watchdog.log 2>&1
```

先试一次，只打印计划、什么都不执行（也不做网络探测）：

```
bash /home/lenovo/projects/qmv2-integration/scripts/v2/v2_watchdog.sh --dry-run
```

**最好在 U16 还在运行时装**：值班要看到单元在跑才会记下开机记录。装好后 15 分钟内确认：
- `v2_health.sh` 的“值班心跳”是几分钟前；
- `cat ~/t030_scratch/logs/daily/watchdog_state/u16_boot.tsv` 有一行 `running`。

如果装的时候 U16 已经停了，值班没有开机记录，不会续跑（§4）；手工 `t054_ext_batch.sh full` 起一次之后就正常了。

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
| 只让 U16 停下、别被续跑 | `bash scripts/v2/t054_ext_batch.sh stop`（写 STOP 文件，当前这一案跑完后退出，值班看到就不动） |
| U16 要立刻发信号停 | `bash scripts/v2/t054_ext_batch.sh stop-now`（先写 STOP，再 `systemctl stop`，值班同样不动） |
| 只让 lake_pit 停下、别被续拉 | `touch /home/lenovo/projects/quantmind/data/lake_pit_snapshots/.staging_20261101/STOP`（下次人工续拉时脚本会清掉它） |

- 暂停只影响值班自己，已经在运行的任务继续运行。
- `stop`、`stop-now` 都留 STOP 文件。之后手工 `full` 启动时 STOP 会被删掉，值班恢复接管。
- **不要裸 `systemctl --user stop qm-u16-t054ext`**：它和 Windows 关机一样给批跑发 SIGTERM，停止原因相同，又没有 STOP 文件。值班靠开机记录兜底（§3），但只有值班看到过这次停止才算数。有空窗：停完之后、值班下一次真正跑到 U16 这一步之前机器重启了，值班会把它当成重启续跑。平时空窗最长 15 分钟；`watchdog.pause` 期间或 cron 没运行时，空窗一直持续到值班恢复。
- **`wsl --shutdown`、`wsl --terminate` 算重启，不能用来让 U16 停下**：WSL 起来之后值班会把它续跑。要停就用 `stop` 或 `stop-now`。

## 3. 每轮做什么

每一步写一行到 `~/t030_scratch/logs/daily/watchdog.log`：`时间 wd 步骤 动作 细节`。

| 步骤 | 条件 | 动作 |
|---|---|---|
| `prod` 生产补跑 | E > `last_end`，生产不在运行，不在给 cron 让路的时段 | 单元 `qm-wd-prod-<E>`，`END_OVERRIDE=E` 运行 `cron_daily_shadow.sh`，输出接到 `cron.log` |
| `v2` / `regime` 下游 | 最新 done 的日期没被覆盖，今天的 cron 时段已过，生产不在运行 | 单元 `qm-wd-v2-<D>` / `qm-wd-regime-<D>` 各调用一次 `daily_v2.sh` / `regime_v4_daily.sh close`，环境变量与 cron 行相同，输出接到 `v2.log` / `regime_v4.log` |
| `u16` 续跑 | 单元不在运行，没有 STOP，还有能跑的臂，机器重启过（见下），API 根路径连得上 | `t054_ext_batch.sh full <能跑的臂> "watchdog resume <时间>"` |
| `lakepit` 续拉 | 暂存目录在，没有 STOP，lake_pit 不在运行，正式目录不存在，生产不在运行，生产没有欠账 | `capped.sh beta2-lakepit 1800M ...`，用 flock 包住，先给旧的 `.log` / `.rc` 留副本 `.bak_<时间>` |

动作：`ok` 无事可做；`skip` 条件不满足；`hold` 这一轮先等；`START` 起了任务；`WARN` 下游非 0 退出；`ALERT` 要人看；`repeat` 今天已写过的同一条 ALERT。

每轮开始写心跳 `watchdog_state/heartbeat`，暂停时也写，`v2_health.sh` 显示它。超过 40 分钟没更新时健康检查会写“过期”，说明 cron 没在跑。

没有答案就不起：`is-active`、`list-units` 没有答案（不是“不在运行”）、记录读不出来、步骤超时（120 秒），都写 ALERT 或 skip，这一轮不起。

### E 怎么算
E = 最新一个已收盘、数据可用的交易日：北京时间 20:00 之前不算当天。

日历用 `trade_cal_sse ∪ trade_cal_sse_future`，与 `Calendar.load()` 相同，不调网络。不能只读 `trade_cal_sse`：它由生产自己更新，生产断档时它也停在断档前，E 就永远追不上 `last_end`（11-06 核实时两表重叠部分零差异）。

### U16 什么时候续跑
停止原因分不清 Windows 重启和人工 `systemctl stop`：日志里 Windows 重启两种情况都有，一种收到 SIGTERM 正常退出，一种被直接杀掉。所以看机器有没有重启过。

开机标识 = 内核 `boot_id` + pid 1 的启动时刻，记在 `watchdog_state/u16_boot.tsv`（只追加）。Windows 重启、`wsl --shutdown` 换 `boot_id`；`wsl --terminate` 不换内核，`boot_id` 不变，但 pid 1 是新的，所以 WSL 单独重启也算重启。

单元在跑、或值班刚起了它，就记下当前标识（`running` / `started`）。单元停了、臂的停止原因是“收到停止请求”或没有原因时：

| 最后一条记录 | 判断 | 处理 |
|---|---|---|
| 标识和现在不同 | 重启过 | 续跑 |
| 标识和现在相同 | 这次开机里停的：裸 `systemctl stop`、崩溃或被杀 | 不续跑，写 ALERT，记 `held` |
| `held` | 之前已经判定过 | 不续跑，**之后重启也不续跑** |
| 没有记录 | 分不清 | 不续跑，写 ALERT |
| 读不出来 | 分不清 | 不续跑，写 ALERT |

- **没有记录时默认不续跑**：续跑要花钱，还要往预登记的留出集写结果；不续跑只是晚一点，人工一条命令就能接上。两边的代价不对称。
- **`held` 为什么跨重启**：否则人工停下之后，下次 Windows 更新重启它就自己回来了。解除方法是手工 `full` 起一次，值班看到单元在跑后恢复。
- 只要有一个臂要按这张表判断，这一轮就整个不起，“连续出错、重启一次”的臂也不趁机带上。全部臂都是连续出错这类原因时不看开机记录，还是只重启一次。
- 代价：同一次开机里崩溃或被 OOM 杀掉不再自动接回，要人工 `full`。关机过程中（批跑已退出、WSL 还没停）恰好碰上一轮值班也会记 `held`，同样是不续跑，有 ALERT。

续跑前对这次要起的臂用到的 API 根路径（`api.anthropic.com`、`open.bigmodel.cn`）各做一次不带密钥的 HEAD，有 HTTP 响应就算连得上。连不上就 `skip`，不占重启额度，当天写一条 ALERT（各臂有截止时间，RC 是 11-13）。任一个连不上就整轮跳过：只起一部分臂时 `runner_state.json` 会丢掉其余的臂，它们之后就不会被续跑了。

### 给 cron 让路
- 生产：E 就是北京今天时，等 00:30 的 cron 自己跑，到本地 00:50 为止；00:50 之后生产还没动，值班才起。本地 00:25–00:50 什么情况下都不起生产。
- 下游：周二至周六，`daily_v2` 到 07:45、`regime close` 到 10:00 之前不调用，这之前 cron 还有机会。其它日子没有 cron 时段，随时可以调用。

## 4. 看到 ALERT 怎么办

查看：`grep ALERT ~/t030_scratch/logs/daily/watchdog.log | tail`

重试闸门：同一目标同一天（北京日期）最多起 3 次，两次之间至少隔 60 分钟，第二天重新计数。记录在 `~/t030_scratch/logs/daily/watchdog_state/`，只追加。

同一天同一步同内容的 ALERT 只写一条，之后的写成 `repeat`，所以 `grep ALERT` 不会被持续型告警刷屏。第二天如果问题还在，会再写一条。

| ALERT | 含义 | 处理 |
|---|---|---|
| `prod ... 今天已试 3 次` | 生产连续失败 | 看 `cron.log` 和 `logs/daily/<E>/status`。修好后第二天自动重试，或手工 `END_OVERRIDE=<E> bash .../cron_daily_shadow.sh` |
| `prod ... 已有 ALL DONE ... last_end 没更新` | 生产的量化部分做完了，但入口脚本在写 `last_end` 之前被杀 | **`ALL DONE` 写在 research、formal、ledger 之前**，这三步那一天可能没跑完：看 `logs/daily/<E>/status` 有没有它们的 `exit` 行，缺的要手工补。确认后手工把 E 写进 `last_end`。值班不改这个文件，也不重跑 |
| `prod ... 生产已起，但 lake_pit 在运行` | 生产优先，lake_pit 全程约 45 小时，不能等它；两边抢 Tushare，生产可能失败 | 想保生产就 `touch .../.staging_20261101/STOP`（当前股票取完后停，值班之后自动续拉）。生产失败时看 `cron.log` |
| `... 重试记录读不出来` / `写不进去` | 状态文件损坏、权限错或磁盘满，闸门不可信 | 查 `df -h`、`ls -l watchdog_state/`。修好前这个目标不起 |
| `... is-active 没有答案` / `不知道生产在不在跑` | 单个 systemctl 查询失败或超时，不能当成“不在运行” | 一般下一轮就好；持续出现就按下面 `round ... 连不上` 处理 |
| `v2 ... rc=4` | 多日断档只有最后一天写 `done`，中间的日子被 `daily_v2.sh` 跳过 | 按 `docs/v2/daily_v2.md` §生产失败日，用 `--from D --to D --allow-failed-days` 补算，产物会标“事后补算” |
| `u16 ... 第二次` | 这个臂连续出错停了两次（只自动重启一次） | 查原因（常见是 FlashX 超时或断网），手工 `t054_ext_batch.sh full <臂> "<说明>"`。想让值班再有一次重启额度：把 `watchdog_state/u16_error_restarts.tsv` 改名 |
| `u16 ... 证书 / 快照 / 其它原因` | 臂不是因为预算或截止而停，值班不敢重启 | 看 `~/t030_scratch/logs/u16/`。证书错误要换网络，不关校验 |
| `u16 ... 等着续跑，但 API 根路径连不上` | 重启过、该续跑了，但网络不通（curl 返回码在同一轮的 `skip` 行） | 网络恢复后值班自动续跑，不用手工起。持续不可达就查网络，各臂到截止时间就停了 |
| `u16 ... mode=pilot` | 被打断的是试跑，不是放量。值班只会用 `full` 续跑，那等于替主控批准花钱 | 要接着试跑就手工 `pilot`；要放量由主控确认后手工 `full` |
| `u16 ... 机器没有重启过` | 这次开机里被裸 `systemctl stop`、崩溃或被杀（§3） | 是人工停的就不用管。要继续就手工 `full`，值班看到单元在跑后恢复 |
| `u16 ... 没有开机记录` / `读不出来` | 值班从没见过单元在跑，或记录损坏，分不清是不是重启 | 同上，手工 `full` 一次 |
| `lakepit ... rc=4 / rc=5` | 证书错误 / 完整性检查不过 | 见 `docs/v2/lake_pit_refresh.md`。人工续拉一次之后 `.rc` 就清掉了，值班恢复正常 |
| `facts ... 日历只到` | `trade_cal_sse_future` 已过期（现有数据到 2027-12-31） | 重新拉未来日历 |
| `round ... 连不上` | systemd 用户总线没起来 | 整轮不动：连不上时分不清单元是不是真的停了。一般下一轮就好；持续出现就按 handover 第 5 节重启 WSL |
| `round ... 占着值班锁超过 60 分钟` | 上一轮挂住了（systemctl、Python、status、full、capped 都有超时，`find`、`pgrep`、`cp` 没有，挂在这里时靠这条告警） | `ps aux \| grep v2_watchdog`，必要时人工结束那个进程 |
| `facts ... 超时` | 读日历或完成标记超过 120 秒 | 查磁盘和内存。这一轮生产、下游不起，lake_pit 也不起 |

### U16 的臂
| 停止原因（`runner_state.json`） | 值班的处理 |
|---|---|
| 软上限、硬预算拒绝、到节奏截止时间、案例数上限、案例池跑完 | 不重启 |
| 连续 N 案出错 | 只重启一次，第二次 ALERT |
| 收到停止请求（且没有 STOP 文件）、没有停止原因（被杀） | 机器重启过才续跑（§3） |
| 证书校验失败、lake_pit 快照不对、试跑完成、不认识的原因 | 不重启，ALERT |
| `runner_state.mode` 不是 `full`（被打断的 pilot、缺字段），上面要续跑或重启的臂 | 不起，ALERT |

只续跑能跑的臂。`t054_ext.py` 用子集臂启动时，`runner_state.json` 只留这次的臂，被排除的臂的停止原因就没了，所以值班把不重启的臂记在 `watchdog_state/u16_arm_holds.tsv`。臂不在 `runner_state` 里时看这份记录，两边都没有的臂不启动。人工用 `full` 把某个臂带回来之后，它又出现在 `runner_state` 里，以 `runner_state` 为准。

## 5. 已知限制
- **多日断档只有最后一天写 done**：`END_OVERRIDE=E` 会一次补完 `(last_end, E]`，但 `cron_daily_shadow.sh` 只给 E 写 `done`。`daily_v2.sh` 缺省模式会跳过中间的日子，返回 rc 4，值班写一条 ALERT，不自动加 `--allow-failed-days`（这是要人决定的事后补算）。`regime_v4_daily.sh close` 不受影响，会逐日补齐。
- **生产和 lake_pit 只保证一个方向**：生产欠账（E > `last_end`）时值班不新起 lake_pit，退避期间也一样，当天额度用完后也不放开，要等生产补完（生产长期失败时 lake_pit 就一直等，生产那边有 ALERT）。反过来，lake_pit 已在运行时生产照起：它全程约 45 小时，禁跑时段只避开 cron 的钟点，所以白天补跑可能和它撞车，只写 ALERT，要避开就人工放 STOP。查不清（事实读取失败、`last_end` 读不出）时按欠账算。
- **lake_pit 单实例靠值班这一侧**：值班起的用 `flock` 包住 `refresh_lake_pit.py`（锁文件 `locks/lake_pit_refresh.lock`），脚本本身没有锁。值班查单元名、这个锁、进程命令行（要带绝对路径的 `--data-root`）。手工续拉建议也包一层：`flock -n ~/t030_scratch/locks/lake_pit_refresh.lock python scripts/v2/refresh_lake_pit.py ...`。但手工进程和值班几乎同时起时仍可能重叠。
- **ALERT 只写日志**：没有推送。`v2_health.sh` 显示最近 5 条和心跳，每天看一眼。
- **开机记录的空窗**：裸 `systemctl stop` 之后、值班下一次跑到 U16 这一步之前机器重启了，值班会当成重启续跑。平时最长 15 分钟，`watchdog.pause` 期间或 cron 没运行时更长，一直到值班恢复。旧开机的 `running` 记录还在、人工在新开机里 `full` 后马上裸 stop，也属于这个空窗。用 `stop` / `stop-now` 就没有这个问题。
- **`boot_id` 判断只用假文件测过**：没有真实重启过 Windows 或 WSL。
- **自动重启的额度**：连续出错的臂总共只自动重启一次（改名记录文件才恢复）；生产、下游、U16、lake_pit 每天最多起 3 次。
- 2027-04-04 悉尼夏令时结束后，让路时段仍按本地时间算，cron 也是本地时间，不用改。
