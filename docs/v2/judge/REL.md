> 代录说明：本节结论和内容全部出自独立 Judge（a998cd9c6a5aad733）。它的运行规则禁止写报告文件，没有尝试也没有绕过，在交回报告里返回全文。主控从该 Judge 的会话记录里原样提取到这里，没有改动结论、数字或措辞。

# Judge 验收报告：QuantMind “决策日不缺席”（t/035-reliability）

**REL.md 没有写。** 我的运行规则禁止写报告类 .md 文件，所以没有写入 `docs/v2/judge/REL.md`，也没有绕过，全文就在这里，请主控代录。

被验收：`t/035-reliability`，ba250fb、a7318ef、d075a08。基线 8021dad，生产 4fab3f5。

## 结论：conditional

- **可以合并**：缺省 shadow，行为不变已实跑证实。
- **不能切 on**：3 个阻塞项修完并复验之后才能切。
- B1 是实证问题：一次 `index_extra` 失败就会让 V2 态势链永久停住，基线不会这样。

## 1. 阻塞项（切 on 前必须修，不阻塞合并）

| 编号 | 位置 | 问题 | 证据 | 要求 |
|---|---|---|---|---|
| B1 | `rel_gate.py:69`、`:235`、`:280`；`daily_shadow.sh:110` | `index_extra` 被判为纯软步骤，理由写“只给 M 层和账户基准”。但 V2 `regime.py:63` 读这张表，000852、932000 只在这张表里。陈旧当天 V2 照常开工，写出带空值的 `regime_D`（`csi1000_*` 为空，warmup=True）。第二天指数补齐，前缀比对报 `labels up to D changed`。`regime_D+1` 写不出来，之后每天都和同一份坏文件比，一直失败。`last_built` 停住，要人工处理。 | 真实 `step_regime` 跑在沙箱：对照组两天都通过；陈旧组 11-05 写入成功，11-06 失败。线 A 不受影响，`market_state` 陈旧时正常。 | 把 `index_extra` 改成 V2 暂缓，与 cninfo 同级。我在副本试过，改 2 行后得到 `CORE DONE … HOLD_V2`、`HELD`。 |
| B2 | `rel_gate.py:298-301`、`daily_shadow.sh:105`；相关 `fin_queue.py:82-83` | qsince 把窗口前移后，如果跨过截止日次日，就再做一次全市场对账。 | 实跑：11-02 对账当天 forecast 陈旧，11-03 恢复，真实脚本发出 `--queues-since 2026-10-30`。`build_queues` 在 (1030,1103] 判为 sweep，共 5000 只；(1102,1103] 只有 252 只。真实耗时：11-05 那次 fin_queues 用了 7h44m（03:42 到 11:26）。这一天的 V2 会错过 04:30、07:30 两档。 | 把对账判定和触发窗口分开：对账只看 LAST 和三队列最后成功日，不看触发源陈旧；缺省行为保持不变。 |
| B3 | `cron_daily_shadow.sh:83-84`、`:104`、`:110-112` | “单元还在跑时不记 FAILED”只覆盖重试入口。第一次运行时如果 `systemd-run --wait` 断连而单元还在跑，仍然写 `FAILED`，并写 `freshness=failed`。 | 替身 S13：第一次 cron 记 FAILED 并写 freshness=failed。第二次看到单元活着，正确退出。单元跑完后第三次 cron 才记 done。说明：历史上两次断连单元都死了，这条路径目前没有真实发生过。 | on 模式下 `systemd-run` 返回后，先等 `is-active` 结束再判定。查询失败时写“状态未知”，不写 FAILED。 |

## 2. 逐项结果

### 1）off、shadow 行为不变：通过

- 8021dad、4fab3f5 各比一遍，覆盖 off/shadow、有无总线、31 种故障，每种还跑一轮重试，共 **496 组比对，0 差异**。比对内容：执行序列、status、cron.log、last_end、退出码、保留的根。
- U23 标记路径单独比对，一致。
- 保留旧日志：只有 shadow 产生 `events.log.<时间>`，off 没有。现在整个日志目录 1.2 MB，文件名不冲突，没发现读 `*.log.*` 的代码，磁盘和路径没有问题。
- `reliability_mode`：只有精确的 `on`、`off`、`shadow` 生效。`ON`、`on `、CRLF、空文件、二进制、多行、目录、不可读文件都回到 shadow（文件缺失时也是 shadow）。二进制内容只多一行 bash 警告。

### 2）分级：表基本正确，1 处错（B1），2 处理由不完整

- **V2 否决**：共 6 条。ST 对应 namechange（critical）；减持、解禁对应 hold_v2；立案、退市风险对应 cninfo；审计用的 fina_audit 不在每日接口内。分级正确。cninfo 缺分区时 `raw_days` 不含这一天，会被记成“已核查未命中”，所以 cninfo 判 hold 是对的。cninfo 和 report_rc 在现有 8 次运行里都没失败过。
- **stk_limit、suspend_d**：END 分块失败时判 critical；F0 还有 `data_ready` 兜底（`rel_ready`，真实输出格式已核对）。覆盖判定正确。
- **moneyflow，`MAX_LAG_TD=5`**：
  - 线 A 安全：实测 lag≥7 才变空。
  - `rel_gate.py:50` 的“缺日不进分子分母”对 V2 不成立：V2 分子缺日、分母不缺。5 日特征 lag=1 缩小 20%，lag=2 缩小 40%，lag≥3 全截面变空；20 日特征每缺一天缩小 5%。截面百分位受影响不大，但 lag 3 到 5 时特征缺失。不阻塞，建议 lag≥3 判 hold_v2，并改注释。
- **event_monitor 漏事件（读代码确认，未实跑）**：`scan` 只取 `ann_date == as_of`（`event_monitor.py:83` 等）。on 模式下 last_end 前进，D 不再重跑，陈旧接口当天的事件永久进不了旁路。基线 FAILED 后会重跑这一天，所以不漏。量级：2026-09 起 forecast 的 major 事件日均 1.9 条，最多 7 条；≥1% 减持日均 17.7 条。影响研究优先级和正式日报的持仓提示，不影响评分。不阻塞，但要记录或补一次回看。
- **fin_queues 的 qsince**：能补回触发。遗漏是巨潮触发源不在 qsince 内（cninfo 失败当天的定期报告触发要等轮换对账），基线也有这个问题。

### 3）状态语义：真实代码已跑，匹配正确；V2 确实会永久缺一天

- `ALL DONE … PARTIAL`：`production_done` 为真，V2 开工。
- `CORE DONE`、`HELD`：`production_done` 为假。真实 `daily_v2.sh` 当晚 rc 3；下一天 rc 4，该日标 `not_done` 跳过；之后 `up to date`，**这一天不再被提起**。
- `regime_v4_daily.sh` 不看 HELD，下一次 close 会补建 D 的标签。
- `--allow-failed-days` 只补特征和评分，不补 `regime_D`。
- `docs/v2/daily_v2.md` 写明 V2-A5-fwd 依赖每天的产出，而 crontab 里没有 watchdog，rc 4 只留在 v2.log。需要用户决定：接受人工补算（并写进运行手册）或自动补算。
- 保留策略：CORE DONE 的根是完整的，保留逻辑没问题。
- formal、ledger 的判断：可以接受，因为基线也是软步骤，现在至少标明了 `KEY=`。但这是“决策日不缺席”的真实缺口：last_end 已前进，01:30 不会重试（S14 实测）。建议加一次即时重试。
- `v2_health_freshness.patch`：`git apply --check` 通过。

### 4）日期：通过

- 一年网格（每 10 分钟，共 52,560 点）：on 模式 END 未过北京 20:00 的次数 0；基线 43,800。
- 21 个实跑时点全部正确：00:30、01:30、白天手工、23:00 边界、AEST 2027-04-04 之后、周末、节假日。
- on 模式 `last_end` 原子写。替身 S15：last_end 损坏、空或缺失时拒绝运行。
- 本地日历回退：真实语句已跑，日历到 2027-12-31。接口和本地日历都没有答案时，这一夜静默跳过，只留一行 cron.log；有 `days exit 66` 兜底，下一晚 (LAST, END] 补上，风险低。日历过期后（2028 起）每次接口失败都会被当成休市，到时要更新。

### 5）重试：通过（B3 除外）

- 01:30 碰 flock 写 `already running`，不记 FAILED。
- 续跑跳过成功步骤，`stale` 也算已完成。
- lake、events 的 10、20 分钟等待在单元内，01:30 碰 flock 退出，或在上一轮失败后接续。
- 估算最坏情况 ALL DONE 约 06:30，早于 07:30 兜底。04:30 本来就常常赶不上（10-30 那天 05:10 才完成），V2 没 done 时什么也不做，不算撞车。
- 限制（读代码）：`sb_merge`、`qlib_dump`、`fwd_root` 中途被杀后重跑会拒绝覆盖，当晚重试救不回。

### 6）回放：表成立，有两点说明

- 自己跑了 `rel_replay.py`，10-21 到 11-06 与开发者的表一致。
- 10-26：独立证据是新闻 cron 在北京 22:30:02（悉尼 01:30）确实触发，“靠重试救回”成立。
- 11-05：重启时间与 journal 一致，能救回，但这天是全市场对账，只能比实际早约 2 小时，仍赶不上 07:30。
- 11-02 到 11-04“机器不在线”：新闻日志佐证成立。
- 11-06：**接口无法独立核实**。检查点已被 02:18 重跑覆盖，现在全是 done，`Read timed out` 只有主控记录。该行判定完全依赖这条记录；如果当晚失败的是 namechange，结论就变成 FAILED。

### 7）代码量（不阻塞）

- `rel_replay.py` 和 FACTS 是一次性分析，建议移到证据目录。
- shadow 结束后删 `rel_shadow`、`cmd_step`、`--dry`、`STEP_TIERS`。
- `cmd_core` 和 `evaluate` 重复判定，建议合并；B1 要改两处就是这个原因。
- 三种模式最终留 off 和 on。
- 预计 `rel_gate.py` 从 360 行减到约 220 行。测试保留。

### 8）变异和全量

- 41 个变异，35 个被杀，6 个存活：
  - `core失败当all`、`daily_auto不认CORE`、`覆盖键恒为月`、`off也留日志`：测试缺口。其中第 1 个和第 3 个场景我已实跑确认代码正确，`daily_auto` 这条只读了代码。`off也留日志` 对应的测试是空转的。
  - `last_end非原子`：测试观察不到。
  - `去days保护`：我这个变异偏弱，只删了日志行。
- 全量（`-m "not integration"`，走 `heavy_run.sh`）：d075a08 为 1649 passed、3 failed；基线 8021dad 为 1533 passed，失败的是**同样 3 个**。其中 2 个缺 `fitz`；`test_checkpoint_resume_and_ledger` 单独跑通过，只在全量里失败，两边相同，判定为既有的顺序相关问题。
- 全量期间，`~/t030_scratch/logs/daily/` 只有 cron 写的 `regime_v4.log` 变化；`data/` 检查范围内没有变化（lake/events、runs、books，以及 data 下 3 层）。

## 3. 没验证的内容

- 没有在真实夜间跑过 on 模式，全部是替身加真实下游代码。
- 11-06 失败的接口。
- event_monitor 漏事件只读了代码。
- `qlib_dump` 等步骤被杀后的重跑只读了代码。
- `regime_v4` 用真实脚本 `--dry-run` 跑到列出 D 和 D+1 的计划后，因我的短日历夹具报 rc 2；补建标签这个结论来自计划输出。真实的延迟叠加层没有实跑，也没有实跑标签构建。
- V2 exits 在接口陈旧时仍标 `ok`：只读了代码，它不在 cron 里。
- U23 的 9153673 是否已验收，我没有判断。

## 4. 合并和切 on 步骤

**合并顺序**
- 两个分支互不冲突，`git merge-tree` 两个方向都得到同一棵树 f5be00e。
- 在副本合并后，reliability、U23 相关 3 个测试文件 209 passed。
- 建议先合 U23 的 9153673（需其 Judge 通过），再合 t/035。
- t/035 含旧的 8021dad，先合会把未修复的 U23 代码带进生产。现在标记文件不存在，这段代码不会执行，所以 U23 迟迟不过时也可以先合。
- 合并必须在没有 `qm-daily-*` 运行时做，建议 13:00 到 23:00：bash 边跑边读脚本。

**切 on**
1. 开发者修 B1 到 B3，补上述测试，Judge 复验。
2. 合入 V2 health patch。
3. shadow 跑 5 个交易日以上，看 `rel_shadow.log`。
4. 用户决定 HELD 日的补算方式，写进运行手册。
5. 在非运行时段执行 `echo on > ~/t030_scratch/logs/daily/reliability_mode`。不要在 4-30、8-31、10-31 附近首次切换。
6. 回退：写入 `shadow` 或 `off`，已验证无需改 crontab。

## 5. 硬规矩自查

- 主仓库、工作树未修改；改动都在 `/home/lenovo/c3_scratch/judge_rel/` 的共享克隆和副本里。
- 未合并到真实分支，未提交，未运行 `checkpoint.py`，未开子代理，未创建 `reliability_mode`，未改 crontab。
- 零模型调用，未调 Tushare，未打印密钥，未关 TLS。
- 未打开 personal、U16 结果，未读 ledger 内容；未向他人的 `qm-*` 单元发信号，未动 STOP，未改冻结文件。
- 两处需要说明：
  - 少量只读小脚本没有走单元（真实检查点上的 `rel_gate`、回放、读日历）。
  - `jr-seq`、`jr-seq2` 是 200M 的排队壳单元，运行时内层各有一个任务单元。此外 `jr-e`、`jr-mg` 是在 `jr-full` 排队等锁期间跑的，没有和它的运行重叠。
