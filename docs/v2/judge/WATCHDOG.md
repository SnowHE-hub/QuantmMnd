# Judge 验收：值班脚本 v2_watchdog.sh（提交 3e36660）

- 被验收：`scripts/v2/v2_watchdog.sh`、`tests/v2/test_v2_watchdog.py`、`docs/v2/watchdog.md`；开发者 Ops2。
- 验收时 integration HEAD = e79bd68；3e36660 之后这三个文件没有改动。
- 验收日期：2026-11-06（AEDT 03:45–04:50）。

## 结论

**verdict：rework。不可以装进 cron。** 修完下面 B1–B4 并复验后可以装。

最关键的两类风险没有问题：
- END 算错：22 个难点日期、2112 轮模拟，0 违规。
- 重复启动生产和 U16：有多层互相独立的保护。

阻塞的是这四件事：
- 生产和 lake_pit 会撞车（用户点名的最坏情况 4）；
- 重试闸门在写失败时放行；
- 人工 `stop-now` 会被自动推翻；
- 一处失败路径的日志和实际行为相反。

## 阻塞项（必须修）

### B1 生产和 lake_pit 抢 Tushare，闸门只挡了一半
- 位置：`scripts/v2/v2_watchdog.sh:382`（lake_pit 只看生产是否正在运行）；`:224-257`（`prod_step` 完全不看 lake_pit）。
- 复现 1：生产失败、退避中（E > last_end，单元不在跑），这一轮 lake_pit 被启动，下一次生产重试直接和它撞车。见 `test_lakepit_not_started_while_production_is_owed_in_backoff`：`生产退避中起了 lake_pit`。
- 复现 2：lake_pit 在跑时生产直接起，日志没有任何提示。`watchdog.md:106` 写的处理方法是“要避开就先放 STOP”，但值班的场景是没有人在场。
- 为什么是真风险：
  - `refresh_lake_pit.py:16` 写明“本机网络只扛得住约 12～15 次/分钟的 Tushare 调用”，lake_pit 单独就占 12 次；
  - `lake_pit_refresh.md:42` 记录 10-26 生产 connection reset 失败；
  - 今天 03:25 主控手工补跑生产时，同一分钟放了 lake_pit 的 STOP（STOP mtime 03:25，单元启动 03:25:22）。人工操作就是这样避让的。
- 后果：生产连续失败、当天 3 次额度用完，白天的补跑落空。步骤失败是干净的，不会写入半截数据，所以是可用性损失，不是数据污染。
- 修法：
  1. `lakepit_step` 增加“生产欠账”判断：E > last_end 时 hold，不管生产是否在运行。当天生产额度用完后可以放开，以免 lake_pit 被长期压住。
  2. `prod_step` 发现 `qm-beta2-lakepit` 在跑时至少写 ALERT。更好的做法是值班放 STOP 并留一个自己的标记，生产结束后续拉。

### B2 重试闸门在状态写不进去时放行（死循环）
- 位置：`:134` `record_try` 的返回值在 `:249`、`:277`、`:365`、`:393` 都没有检查；`:127-131` 读不到文件时按 0 次算。
- 复现：把 `attempts_prod.tsv` 换成目录，模拟写入失败（真实场景是磁盘满或权限错，我没有真的写满磁盘）。结果 `状态写不进去时 1 小时内起了 4 次生产`；U16 同样 `1 小时内起了 4 次`。每 15 分钟一次，闸门完全失效。
- 修法：`record_try` 失败就写 ALERT 并放弃这次启动；`gate` 在文件存在但不可读时返回“不可起”。

### B3 `stop-now` 和裸 `systemctl stop` 会在一小时内被自动推翻
见下面“已知问题评估”。最小修法是一行：`t054_ext_batch.sh` 的 `stop-now` 先 `touch "$OUTD/STOP"` 再 `systemctl stop`，并同步 `llm_providers.md:126`。

### B4 facts 半途失败时，日志说跳过，实际照起下游
- 位置：`:210-213` 只清空 `E`，没有清空 `LATEST_DONE`。
- 复现：把 `configs/v2/regime.yaml` 改坏。Python 打印 `LATEST_DONE` 之后才出错，日志写“步骤 1、2 跳过”，但 `V2_COVERED=0`，v2 和 regime 都被启动（`test_facts_partial_failure_really_skips_downstream`）。
- 危害有界（每天 3 次，下游幂等），但失败路径的行为和日志相反。
- 修法：在 `:212` 加 `LATEST_DONE=""`。

## 最坏情况逐条结论

| # | 最坏情况 | 结论 | 证据 |
|---|---|---|---|
| 1 | 未收盘日期起生产 | **PASS** | 独立模拟 2112 轮，违规 0。覆盖周末、国庆、元旦、春节、2027-04-04 和 2027-10-03 夏令时切换、真实日历 |
| 1 | 与 00:30 cron 撞车 | **PASS** | 让路规则模拟通过；真实锁探测命中 `/proc/26825/fd/9`；入口脚本的 flock 是最后一道保护（`cron_daily_shadow.sh:13-14`） |
| 1 | 日历错误 | **PASS** | 假开市日会被入口脚本的 Tushare `open` 检查挡住（`:36`）；缺日期时 E 偏旧，只是保守；日历损坏写 ALERT；两表重叠部分零差异已核实 |
| 2 | 两个 runner 同时跑 | **PASS** | 三层保护：`is_running`、同名单元、`.runner.lock` |
| 2 | STOP 存在时启动 | **PASS**，有微小窗口 | 见 N3 |
| 2 | 预算或截止之后 | **PASS** | 用真实 `Runner` 验证：截止后和软上限处重启，`run_case` 调用 0 次；9 种真实停止原因端到端分类全对 |
| 3 | 死循环 | **FAIL** | 正常路径闸门有效；写失败时放行（B2） |
| 4 | 覆盖 lake_pit | **PASS** | 值班检查正式目录；脚本自身 rc 2 不覆盖；发布是原子 rename |
| 4 | 生产和 lake_pit 抢 Tushare | **FAIL** | B1 |
| 5 | cron 环境 | **PASS** | `env -i` 加原样 cron 行：真实 dry-run 正常；无 LANG 时中文分类正常；`qm-wd-*` 同款参数的真实 `systemd-run` 和 `--run-step` 用无害脚本跑通 |
| 5 | 出错不留痕 | **部分 FAIL** | 普通错误有 ALERT；B4；N1（失败报 START）；N4（挂死只写 skip） |
| 6 | schtasks 命令 | **PASS** | 见下 |
| 7 | stop-now | **FAIL** | B3 |

## 已知问题评估：stop-now 与 Windows 关机分不清

- 不能简单改成“收到停止请求就不续跑”。日志证明 Windows 重启确实两种都有：
  - `t054ext_full_20261104T112716Z.log` 收到信号 15，正常退出，rc=0；
  - `t054ext_full_20261105T132311Z.log` 没有信号也没有 `.rc`，属于被直接杀掉。
- 钱的风险可以接受：节奏不变，软上限和硬预算都还在，不会超支。
- 操作语义不可接受：
  - 人停下一个花钱任务，往往是因为发现了问题（模型不对、单价异常、证据口径有疑问）。此时 15 分钟到 1 小时内它会自己回来，继续往预登记的留出集写结果。
  - 警告只写在 `watchdog.md`。`llm_providers.md:126` 和 `t054_ext_batch.sh:9` 仍把 `stop-now` 列为普通选项。
- 要求：至少做 B3 的一行修法。
- 建议再加 boot_id 判断，这样裸 `systemctl --user stop` 也能识别：单元在跑时记下 `/proc/sys/kernel/random/boot_id`；停止原因是“收到停止请求”且 boot_id 没变，说明不是重启，不续跑并写 ALERT。

## watchdog.md 的 Windows 命令（未执行，只核对）

- 正确：`schtasks` 参数、`New-ScheduledTaskSettingsSet` 的两个参数名、`Set-ScheduledTask` 的参数都存在；`wsl.exe` 在 System32。
- 依赖成立：`Linger=yes`、cron 已 enabled、`instanceIdleTimeout=-1`。所以 `wsl -- true` 退出后实例不会被回收，用户总线也在。
- 权限合理：只有创建时要管理员；任务本身默认 LIMITED，以当前用户运行。`lenovo` 在 Administrators 组（未提权时是 deny-only），可以提权创建，WSL 实例也属于这个用户。**不要改成 SYSTEM**，SYSTEM 看不到这个用户的发行版。
- 副作用（都可接受）：
  - 登录时控制台窗口闪一下；
  - 触发条件是任何用户登录，这台机器只有一个用户；
  - `Set-ScheduledTask -Settings` 会把其它设置换成默认值，这个任务不受影响；
  - `/F` 会覆盖同名任务。

## 非阻塞建议

- **N1** `:396` 的失败分支走不到：`capped.sh:9` 的 `echo` 使退出码永远是 0。systemd-run 失败时日志仍写 `lakepit START`（`test_real_capped_failure_is_reported`）。闸门仍会计数，3 次后有 ALERT。建议启动后查一次 `is-active`。
- **N2** `:99` 把 is-active 无答案（`unknown`）当成不在运行，`:101` 把 list-units 失败当成没有生产。这和“连不上就不动”的设计不一致。靠总线前置检查、同名单元和 flock 兜底，没有造成重复运行；我构造的场景里 `full`、`capped`、生产都被调用了。建议 `unknown` 按“在运行”处理，list-units 失败时跳过。
- **N3** STOP 竞争：status 之后写的 STOP 不会再被检查，而 `full` 会 `rm -f STOP`。窗口约 100 毫秒。建议在 `:366` 前再查一次。
- **N4** 没有任何超时：Python 或 status 挂死时，后续每轮只写 `round skip`，永远没有 ALERT。建议加 `timeout 120`；锁被占超过 1 小时写 ALERT。
- **N5** 没有心跳：crontab 没装或 cron 没跑时，`v2_health.sh` 的 ALERT 一节是空的，看起来很健康。建议显示 `watchdog.log` 最后一行的时间。
- **N6** 持续型 ALERT 每 15 分钟一条，`tail -5` 会把一次性的 `v2 rc=4` 挤掉。建议同内容每天只写一条。另外 U16 单元在跑时，被排除的臂不再重复告警，那条 ALERT 只出现一轮。
- **N7** 文档：
  - `watchdog.md:107`“v2_health 还没有读它”已过期（健康检查 `v2_health.sh:46` 已读）；
  - “不碰 DeepSeek”只说了脚本本身，它启动的生产在网络可达时会跑 research，约 ¥13–14 每次；
  - 白天补跑会 `stop qm-llama9b` 并占用显卡（`daily_shadow.sh:41`），用户应该知道；
  - “ALL DONE 但 last_end 没更新”的处理没有提醒：research、formal、ledger 那一天可能没跑完。
- **N8** lake_pit 没有单实例锁，值班只认单元名 `qm-beta2-lakepit`。换名手工起的进程发现不了，会双写暂存并让速率翻倍。
- **N9** 开机后网络没好就续跑 U16，可能连错 3 案。这些案例会记成完成，还会用掉每个臂一生一次的重启额度。有界，只提醒。

## 测试与变异

- 开发者测试：`capped.sh judge-wd 1200M`，**91 passed**（56 秒）。断言都落在真实输出和调用参数上，不是假测试。
- 我的独立检查 `c3_scratch/judge_wd/test_judge_wd.py`：26 个，15 过，11 败。11 个失败全部对应上面的 B1、B2、B4、N1–N4，属于发现的问题，不是环境错误。真实 `Runner` 那组全过。
- 独立模拟 `c3_scratch/judge_wd/sim_e.py`：2112 轮，违规 0。第一次跑报 334 条，是我的预言机没有考虑 E ≤ last_end，修正后重跑，脚本没有改。
- 变异：29 个，只改副本，杀死 24 个，副本已还原。

| 幸存 | 说明 |
|---|---|
| M06 让路阈值 1200 改 2300 | **真实缺口**：测试只有 AEDT，没有 AEST。代码本身正确（模拟已覆盖）。要补测试 |
| M26 周六不算让路日 | **真实缺口**：没有周六用例。要补测试 |
| M13 去掉 status 里的 stop_file | 第二道保护没有独立测试 |
| M15 硬预算拒绝不算终止 | 落到 block，同样不重启，只是多一条 ALERT；安全方向 |
| M19 hold_arm 不记录 | `absent` 也不启动，这份记录只影响后续告警；测试名称比实际覆盖的强 |

## 限制

- 没有安装 cron，没有真的跑过 cron 触发，所以 cron 和值班同一分钟抢锁只做了推理（flock 决定谁赢，败者退出）。
- 没有执行 schtasks 和 PowerShell 的配置命令，没有真实 Windows 重启。
- 磁盘满用目录占位代替。
- `run_step` 只用假下游验证过。

## 约束遵守

- 未改 crontab，未提交，未起真实生产或 U16。
- 用了两个无害的探针单元 `qm-judge-wd-probe` 和 `qm-judge-wd-probe2`，已结束。
- 运行中的 `qm-daily-20261105`、`qm-prod-catchup`、`qm-u16-t054ext` 全程未动，验收结束时都在。
- 未打开 U16 的 results、summary 文件。真实 dry-run 时 U16 单元在跑，`status` 没有被调用。
- 未打开个人持仓库，未调用外部 API，未运行 `checkpoint.py judge`。

# 复验二

- 被验收：v2/delta HEAD d360d2a（返工提交 1c13763），未合并。验收日期 2026-11-06（AEDT 07:40–09:30）。
- 所有测试都在 `c3_scratch/judge_wd2/` 的 `git archive` 副本里跑，夹具有假 curl、假 systemctl、假 systemd-run，状态目录隔离。

## 结论

**verdict：conditional。现在不能把 cron 行交给用户批准；做完下面两项后可以交，不需要再做一轮完整复验。**

- B1–B4 全部解决，N1–N9 基本落实。
- END 算错、重复启动两类风险没有退化。
- 新增的开机判断可用。`stop` 和 `stop-now` 之后绝不自动回来，跨 Windows 重启和 WSL 重启都成立。
- 全量 `tests/v2` 通过。

## 必须做的两项

### C1 被打断的 pilot 会被值班放量成 full（新发现，代码）
- 位置：`scripts/v2/v2_watchdog.sh:448-455`、`:470-473`。分类只看 `stopped`，不看 `runner_state.mode`。
- 复现（真实 `Runner`，mode=pilot，假 `run_case`，`judge_wd2/pilot_real.py`）：pilot 收到 SIGTERM，加上开机标识变化，值班执行 `full RC,RG "watchdog resume ..."`。
- `t054_ext_batch.sh:6` 写明 full 要主控确认后才能放量。这里等于值班替主控批准了花钱，还往预登记留出集写结果。
- 发生概率低：U16 已在 full 阶段，只有人工再跑 pilot 时才会遇到。但修法只有一行：`mode != "full"` 时这些臂按 block 处理，再加一个测试。
- 这个问题上一轮就存在，不是返工引入的。修完只需核对这处 diff 和测试。

### C2 先合入 integration，再装 cron
- cron 行指向 `qmv2-integration` 的脚本。integration 现在是 4f8977f，里面还是旧脚本（`u16_boot` 出现 0 次，1c13763 不在其中）。
- 现在装，跑的就是带 B1–B4 的旧版本。

## B1–B4

| 项 | 结论 | 我的场景 |
|---|---|---|
| B1 生产和 lake_pit | **解决** | 退避中、额度用完、等 cron 时都不起 lake_pit（`:551-552`）。lake_pit 单元、换名进程在跑时，生产照起并写 ALERT（`:342`）。E 未知、`last_end` 坏都按欠账算 |
| B2 闸门写失败 | **解决** | 5 个目标逐个用目录占位，都不起。另用 `unshare` 私有 tmpfs 真实写满：`:` 能过，`record_try` 失败，生产和 U16 都放弃启动，ALERT 退到 stderr |
| B3 stop-now | **解决** | 副本上跑真实 `stop-now`：STOP 先于 `systemctl stop` 写入（`t054_ext_batch.sh:35-36`）。之后同次开机、Windows 重启、WSL 重启各一轮，都不起，STOP 还在。单元未加载时 STOP 也留下。单元在跑时 `full` 不删 STOP |
| B4 facts 半途失败 | **解决** | 上一轮的检查 `test_facts_partial_failure_really_skips_downstream` 通过（`:294`） |

**开发者说的两个失败**：我同意，都不是代码缺陷。
- `test_prod_start_while_lakepit...`：这个用例断言旧缺陷（prod 行里不能有 lake），末尾还有无条件的 `pytest.fail`。现在 ALERT 有了，所以第一个断言就失败。我的替代用例通过。
- `test_hung_round...`：假时钟只隔 15 分钟，而 ALERT 阈值是 60 分钟。我改成 15 分钟写 skip、60 分钟写 ALERT、再下一轮写 repeat，通过。

上一轮 26 个检查的结果：24 过，2 败，就是这两个。

## U16 开机判断

| 场景 | 结果 |
|---|---|
| Windows 重启 / `wsl --shutdown`（`boot_id` 变） | 续跑，SIGTERM 和被杀两种原因都续跑 |
| `wsl --terminate`（只有 pid 1 变） | 续跑 |
| 同次开机崩溃、OOM（单元 `failed`） | 不续跑，记 `held`，写 ALERT |
| 值班刚续跑又崩 | `started` 记录生效，判成 `held`，不循环 |
| 重启后断网 | 只 skip，不占额度，网通后续跑 |
| 重启后 `full` 失败 | 不丢重启判断，隔一小时重试 |
| 文件缺失、空、垃圾、残行、NUL、不认识的事件、目录、悬空链接、不可读 | 全部不起 |
| `boot_id` 或 stat 读不到、目录只读 | 不起 |
| 损坏后人工 `full` | 恢复正常（残行也能恢复） |
| `held` 跨 3 次重启 | 不解除；人工 `full` 后下一轮解除，再重启能续跑 |
| 人工 `full` 在下一轮之前就结束 | `held` 不解除，是安全方向，不算卡死 |

- 随机模型（`judge_wd2/model_u16.py`）：300 组事件序列，含 339 次 Windows 重启、308 次 WSL 重启、123 次裸 stop、258 次 STOP 类停止、116 次崩溃、221 次人工 full。违规 0。
- 模型的预言机有效：`held` 不跨重启的变异报 13 组，`started` 不算的变异报 7 组。
- 真实 `/proc` 解析正确（当前 pid 1 是 systemd，字段值 195）；`comm` 带括号也能解析。

**人工停止和重启恢复的边界**
- `stop`、`stop-now`：绝对不回来，边界清楚。
- 裸 `systemctl stop`：只有值班看到过才不回来。这个空窗消不掉，因为 SIGTERM 的停止原因和 Windows 关机相同。我接受，文档也写了“不要裸 stop”。
- 文档写的“15 分钟空窗”说轻了（D1）。
- 已有的 `running` 记录是旧开机的、人工在新开机里 `full` 后 15 分钟内裸 stop，属于同一个空窗。
- `held` 写失败有 ALERT，之后写权限恢复再重启时，人工停的会被续跑（必须先磁盘满或权限错，再修好）。可接受。

## 超时、flock、心跳、ALERT 去重

- **不会误杀**：值班只 `timeout` 自己的子进程。U16、生产都在 systemd 单元里，超时杀不到。
- **不会判死**：`is-active`、`list-units` 超时或无答案都按“不知道”处理。`activating`、`deactivating`、`reloading` 都按在跑。
- **flock 不留在单元里**：真实探针单元 `qm-judge-wd2-probe` 里没有这个 fd，父 shell 退出后锁立刻释放，当时单元还在跑。
- **并发**：6 个轮次同时启动，重复 5 次，每次生产 1 次、U16 1 次，其余 5 轮 skip。
- **锁路径**：`t030_scratch` 下没有符号链接，`lock_held` 的 `-lname` 比较有效。
- **去重没有吞重要信息**：
  - 第一次必写，`repeat` 保留全文，日期按北京时间滚动，不同内容不合并；
  - `rc=4` 不去重；
  - `try N` 使每次失败内容不同。
  - 同一天修好又复发时只写 `repeat`，`grep ALERT` 看不到复发时刻（N-A）。
- **`:229` `show-environment` 没有套 `timeout`**，`find`、`pgrep`、`cp` 也没有。挂死时下一轮的锁 ALERT 能兜住，已测（D3）。

## N9 网络探测

- 根路径 HEAD，无密钥，不关 TLS，`-q` 在第一位。真实结果（`env -i` + cron PATH）：`api.anthropic.com` 404，`open.bigmodel.cn` 200，rc 都是 0，证书校验通过。
- **404 算可达是合理的**：TLS 握手过了证书校验、对端给了 HTTP 响应，就证明网络通。主机和 `llm.py:408,410` 一致。如果改成 `-f`，Claude 这条就永远不可达，RC 永远不续跑。
- 探测不证明接口可用，这一点有界：出错会落到“连错 3 案”，只重启一次。
- TLS 拦截（curl rc=60）：只 skip，不占额度。
- **DeepSeek 不影响 U16**：脚本里没有 DeepSeek 主机，把它设成 rc=60 后 U16 照常续跑，curl 日志里也没有它。

## 差异项判断

| 项 | 判断 |
|---|---|
| 额度用完后不放开 lake_pit | **接受**。上一轮这是可选项；不放开更保守，生产有 ALERT，lake_pit 只是晚一点 |
| lake_pit 在跑时生产写 ALERT 照起 | **接受**。等 45 小时不现实，00:30 的 cron 本来也不看 lake_pit；生产失败是干净的 |
| 同次开机崩溃不自动续跑 | **接受**。分不清崩溃和人工 kill，代价不对称，有 ALERT |
| 任一接口不可达整轮跳过 | **接受**，但持续不可达没有 ALERT（N-B） |
| `u16_error_restarts.tsv` 只写不读时放行 | **接受**。要手工改权限才会发生；实测一天封顶 3 次，硬预算仍在。建议以后顺手修 |

## END 和重复启动

- `sim_e.py` 对 d360d2a：**2112 轮，违规 0**（WOULD_START 2010，hold 102）。E 的算法和让路规则在 3e36660 之后没有改动，只给 facts 加了 timeout。
- 预言机有效：把 20:00 改成 15:00 的副本报 180 条违规。

## 变异

自选 76 个，只针对新逻辑，全部应用成功：开发者测试杀死 66 个，只有 Judge 检查能杀 5 个，**幸存 5 个**。上一轮 5 个幸存（M06、M13、M15、M19、M26）现在全部被开发者测试杀死。

| 幸存 | 说明 |
|---|---|
| P03 探测加 `-f` | 假 curl 看不出来，但真实后果是 RC 永远不续跑。**应补测试** |
| E01 额度前缀匹配 | RG 的记录挡住 RGX。代码正确，**应补测试** |
| U08、U10 去掉 capped、start_unit 的超时 | 没有挂死用例，代码正确 |
| A02 去重不看步骤 | 各步文案本来不同，影响小 |

只被 Judge 检查杀死的 5 个（B04 comm 带括号、B07 空文件、U02 `failed` 单元、U07 full 超时、A04 run-step 去重）说明开发者测试有这些缺口。其中 U02 最值得补：真实 OOM 时单元就是 `failed`。

## cron、schtasks、文档

- cron 行：5 个字段正确，无 `%`。原样行只换脚本路径和输出，`env -i` 下跑假环境 dry-run，rc=0，假状态目录哈希不变，没有 curl、batch、capped、systemd-run 调用。cron PATH 下工具齐全。
- schtasks：未执行。两个 `Settings` 参数和 `Set-ScheduledTask` 的参数用 `Get-Command` 核对存在；`instanceIdleTimeout=-1` 还在。
- `stop-now` 警告：`watchdog.md:60,64-65`、`llm_providers.md:126-127`、`t054_ext_batch.sh:9-10` 都写清了，其它文档没有再建议裸 stop。

文档小改（不阻塞）：
- **D1** `watchdog.md:65,156`：空窗不止 15 分钟。`watchdog.pause` 期间或 cron 没运行时，裸 stop 之后再重启同样会续跑（`test_gap_paused_watchdog_extends_window`）。
- **D2** §2 加一句：`wsl --shutdown`、`wsl --terminate` 算重启，不能用来让 U16 停下。
- **D3** `v2_watchdog.sh:40`、`watchdog.md:138` 写“每步有超时”，但 `:229` 等没有。给 `:229` 加 `timeout` 最简单。

## 非阻塞建议

- **N-A** 同一天复发只写 `repeat`。`v2_health` 可以补一行最新的 repeat 时间。
- **N-B** 网络持续不可达时全天只有 `skip`，`v2_health` 的告警段看不到。RC 11-13 截止，窗口短。建议当天第一次不可达也写一条 ALERT（去重后每天一条）。U16 单元状态在 health 里能看到，所以不阻塞。
- **N-C** 上一轮 N6 后半没做：被排除的臂在单元运行期间不再告警。ALERT 去重后不容易被挤掉，可接受。

## 测试

- 开发者 `test_v2_watchdog.py`：193 passed。
- 全量 `tests/v2`（`heavy_run`）：**1504 passed，7 skipped**。第一次跑 15 failed、12 errors，是我的副本少了 `docs/work/evidence`；补全后重跑通过，代码没动。
- Judge 新检查 `judge_wd2/test_j2.py`：74 个，73 过，失败的 1 个就是 C1。

## 没有验证的内容

- 没有真实 Windows 重启、`wsl --shutdown`、`wsl --terminate`。开机判断只用假文件模拟，`wsl --terminate` 后 pid 1 启动时刻会变是推理。**第一次真实重启后要看一眼日志有没有 `boot-changed`。**
- 没有真实 cron 触发，没有执行 schtasks 和 PowerShell 配置命令。
- 没有跑真实 `t054_ext_batch.sh status`、`v2_health.sh`（会碰 U16 文件）；`v2_health` 的值班段只跑了开发者截取测试。
- 真实写满只用了小 tmpfs。

## 硬规矩自查

- 主仓库和工作树未改：delta 干净，HEAD d360d2a。integration 只有这份未跟踪报告（它的 HEAD 在验收期间由别人推进到 4f8977f）。未合并，未提交，未运行 `checkpoint.py`，未开子代理。
- 未装 crontab（`crontab -l` 只读，没有值班行），未运行 schtasks。
- 未向 `qm-daily-*`、`qm-prod-catchup`、`qm-u16-t054ext`、`qm-llama9b` 发信号。验收前后前三类单元都在运行。
- `last_end` 的 mtime 和大小不变，`watchdog_state` 不存在，U16 无 STOP，lake_pit 的 STOP 未动（只 `stat`）。
- 只起过无害单元：`qm-judge-wd2-probe`（`sleep`，已结束）和 `capped.sh` 的 `qm-jwd2-*`。
- 未打开 U16 的 results、summary、日志，未打开个人持仓库。
- 对两个 API 根路径各做过一次不带密钥的 HEAD，未调用付费接口，未关 TLS，未打印密钥。
- pytest 全程串行。

## 是否可以把 cron 行交给用户批准

**现在不可以。** C1 修完并合入 integration（C2）后可以交，不需要再做一轮完整复验。交的时候告诉用户三件事：
- 在 U16 还在运行时装，这样才有开机记录；
- 装好后 15 分钟内确认心跳和 `u16_boot.tsv` 有 `running`；
- 第一次真实重启后看一眼日志。

# 复核

- 范围：只看 `git diff e59229b..6b3f537`（`v2_watchdog.sh`、`test_v2_watchdog.py`、`docs/v2/watchdog.md`）。验收日期 2026-11-06（AEDT 10:00–10:30）。
- 在 `judge_wd2/repo2` 的 `git archive` 副本上跑，脚本哈希和 6b3f537 一致。

## 结论

**pass。不需要再改。** 合入 integration 后可以把 cron 行交给用户批准。复验二的 C1 已解决，C2 还要做：integration 现在是 88680ad，里面还是旧脚本（`u16_boot` 出现 0 次）。

## 逐项

**C1 被打断的 pilot：解决。**
- `pilot_real.py` 在副本上重跑：`batch.log` 为空，写 `ALERT ... RC(mode=pilot：...)`。修之前这里会执行 `full RC,RG`。
- `mode` 缺失或异常值都不起：缺字段、`None`、`""`、`pilot`、`PILOT`、`FULL`、`Full`、`"full "`、`" full"`、`"full\n"`、`ful`、`0`、`1`、`true`、`false`、`["full"]`、`{"mode":"full"}`，共 17 种，每种配 SIGTERM、被杀、连续出错 3 种原因，51 个用例全过。
- 每个用例都确认：没有调用 `full`，没有探测，不占重试和重启额度，只写一条单行 ALERT。
- 判断是严格的 `mode != "full"`，大小写、空格都不放行。
- 终止类和 block 类的臂不受影响，保持原来的分类。dry-run 不计划启动，也不写记录。

**full 模式的正常路径：没有被破坏。**
- 真实 `Runner` + 真实 `progress()`，mode=full：收到停止请求和被杀两种，Windows 重启和 WSL 重启都续跑，并记 `started`。同次开机停的照旧记 `held`。
- 真实 `runner_state.json` 的 `mode` 是 `'full'`（只读了这一个字段）。这个字段从 d972fa2（11-01）起就有，所以现在运行的批跑不会被挡。
- 开发者测试 215 passed；我的 `test_j2.py` + `test_j3.py` 154 passed（`test_pilot_interrupted...` 现在通过）；随机模型 150 组，违规 0。

副作用：pilot 被挡时会写一条 block 记录。之后人工 `full` 全部臂时 `runner_state` 优先，不受影响，已测。人工只 `full` 一部分臂时，其余的臂继续被挡并告警。这是安全方向，不静默，可以接受。

**新网络 ALERT：去重合理。**
- 内容不含 curl 返回码，rc 在 7、28、6、60 之间变化时，同一天只有 1 条 ALERT，其余 `repeat`；每轮的 `skip` 行保留返回码。
- 北京日期变了再写一条。不同主机不可达是两条，内容不同，不合并，这是对的。
- 只有真要启动时才会触发：STOP、同次开机、没有开机记录、退避中、pilot、dry-run 这 6 种情况都不探测，也不写这条 ALERT。
- 不占额度，网络恢复后自动续跑。
- TLS 拦截（rc=60）也会告警。开机时网络刚好没好，会有一条 ALERT，之后紧跟 `u16 START`。一天最多一条，可以接受。

**开发者说 `test_persistent_unreachable_has_no_alert` 失败是预期内：我同意。** 这个用例记录的是修复前的现状。我把它翻转成“当天一条 ALERT”，通过。

**`:232` `show-environment` 的超时：正确。**（原 `:229`，因新增注释行下移。）
- 用的是 `CTL_TIMEOUT`，定义在前面。挂死时 1 秒收掉，写“连不上”ALERT，这一轮什么也不起，锁释放，下一轮正常。
- `timeout` 不改变正常路径。

**P03、E01、U02：都被开发者测试杀死。** 这是我在 6b3f537 上重新跑的结果。P03 三种写法都杀死了（`-f`、`-fsS`、`--fail`）。假 curl 现在按真实结果模拟 404。

## 变异

22 个：开发者测试杀死 15 个，只有 Judge 检查能杀 3 个，幸存 4 个。

| 结果 | 说明 |
|---|---|
| 只有 Judge 检查能杀：X04 大小写、X06 strip、N03 ALERT 不带主机 | 代码正确，不要求补测试 |
| 幸存 N05 | 等价变异：`PROBE_DOWN` 每轮只探测一次，不清零也是空的 |
| 幸存 U08、U10、A02 | 上一轮就幸存，代码正确，影响小，不阻塞 |

## 文档

- 空窗（`watchdog.pause`、cron 没运行）、`wsl --shutdown`/`--terminate`、超时范围、`mode` 和网络 ALERT 的处理都已写入，和代码一致。
- 复验二的 D1–D3、N-B 全部做完。

## 没有验证的内容

- 全量 `tests/v2` 没有在 6b3f537 上重跑，这次只跑了值班测试。合入 integration 时按常规跑一次全量。
- 真实重启、真实 cron 触发仍然没有验证（见复验二）。

## 硬规矩自查

- 所有修改都在 `judge_wd2/`。delta 干净，HEAD 6b3f537；integration 只有这份未跟踪报告。未合并，未提交，未运行 `checkpoint.py`。
- 未碰真实单元，未装 crontab。`last_end` 的 mtime 和大小不变，`watchdog_state` 不存在，U16 无 STOP，lake_pit 的 STOP 未动。`qm-daily-20261105`、`qm-prod-catchup`、`qm-u16-t054ext` 都还在运行。
- 对真实 `runner_state.json` 只读取了 `mode` 字段，未打开 results、summary、日志。这次没有发任何网络请求。

## 是否可以合入后交 cron 行

**可以。** 合入 integration 并跑过全量后，把 cron 行交给用户批准，同时说明复验二末尾的三件事。
