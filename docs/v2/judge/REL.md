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


---

> 代录说明：本节结论和内容全部出自独立 Judge（a998cd9c6a5aad733）。它的运行规则禁止写报告文件，没有尝试也没有绕过，在交回报告里返回全文。主控从该 Judge 的会话记录里原样提取到这里，没有改动结论、数字或措辞。

# Judge 复验报告：REL 修复 effbd5b（含 HELD 自动放行）

报告没有写成 .md 文件（我的运行规则禁止），全文在这里。

## 结论：conditional

| 问题 | 判定 |
|---|---|
| **可否合并（shadow）** | **pass，可以合并。** 合并树干净，off/shadow 与生产 18bc79a 零差异，全量失败与基线相同。 |
| **可否切 on** | **conditional，现在不能切。** 原 B1 到 B3 已修好并复验通过，但新增的放行有 3 个切 on 前要处理的问题（R1 到 R3）。 |

## 1. 切 on 前要处理的问题

| 编号 | 位置 | 问题 | 证据 | 要求 |
|---|---|---|---|---|
| R1 | `daily_shadow.sh:163` | 放行失败被 `\|\| true` 吞掉，END 照写 ALL DONE。V2 把 D 跳过，建完 END 后 D 不再被提起。这正是放行设计要避免的情况。 | 实跑放行崩溃（模拟磁盘满）：Traceback 只进 END 的 status；cron.log 记 ` done`；`RESULT full`、`freshness full`，没有任何告警。真实 `daily_v2.sh` rc 4，下一次 `up to date`。下一晚放行成功也救不回，要人工 `--from D --to D`。开发者测试没有覆盖这条路径。 | 放行失败时 END 改写 CORE DONE（V2 继续等），下一次干净运行一起放行。 |
| R2 | `rel_gate.py:331`；`reliability.md:42-43` | 放行后的日子在 V2 记录里与正常日无法区分。A5-fwd 无法事后识别这些日子。 | 真实运行清单：`('2026-11-05', 'done', 'daily', None)`，没有任何标记。`daily_v2.md` 写明人工补算会记“事后补算”、不写当日清单，就是为了不把这天当正常日；预登记 §文档写的是“不补 = 这一天没有评分、排除”。放行绕过了这两条。 | 第一份 ledger 之前（第一批持有期约 11 月下旬结束，**现在还没看过任何前瞻结果**）写预登记附记并留下持久标记。建议：RELEASED 的网格日主分析排除、敏感性分析纳入。这项要主控或用户决定。 |
| R3 | `rel_gate.py:331` 起 | `manual <D>` 只写进 END 的 status。 | 实跑：cron.log 没有 manual，`RESULT`、`freshness` 都是 full；V2 rc 4 跳过 11-02，别的日子照建。crontab 里没有 watchdog，没人会看到。 | 写进 cron.log 和 RESULT、freshness。 |

## 2. HELD 放行的逐项回答

**是否伪造了生产完成记录：不算伪造，但语义被重载了。**
- 这一行是追加的，保留原来的 CORE DONE，时间戳是真实的，文字写明 `RELEASED by <END>`；cron.log 写 `RELEASED`，不写 ` done`。
- `evaluate` 仍判 D 为 core_only。
- 但对程序来说，`^ALL DONE` 现在同时表示“当晚完成”和“事后放行”。V2 的 `production_status` 记成 `done`，这就是 R2。`docs/v2/daily_v2.md` 的完成标记定义也要同步更新。

**V2 PIT 是否真的不受影响：日期过滤成立，但“晚建”不等于“当时建”。** 文档说的“同一性质”低估了差异。用真实代码重算，与当时写出的文件逐列比：

| 比对 | 不同的值 | 否决 | 合成分秩相关 | 前 50 重合 |
|---|---|---|---|---|
| D=11-05，晚 1 个快照 | 4 / 135,240 | 600865.SH 的减持否决消失（上游删了这条记录） | 0.99997 | 50 |
| D=10-30，晚 5 个交易日，跨过全市场对账 | 5,083 / 135,332，含 729 只股票的基本面列 | 同上 1 条 | 0.9964 | 48 |

- 第二行的基本面差异，来自对账后湖里才有的财报。按代码过滤规则这些是 D 之前已公告的（我没有逐行核对公告日），所以不是前视。但当时的系统没有这些数据，属于“当时跑不出来的结果”。
- 这种情况真实可能发生：HOLD 落在截止日前，下一次干净运行正好是对账日，fin_queues 又排在放行之前。
- 上游删改记录也属于事后信息：当时有效的否决在晚建时消失。

**`daily_v2.sh` 真实行为：符合设计。**
- D HOLD、下一晚干净：`production_done` 从 False 变 True，plan 里 D 和 D+1 都是 done，单元顺序先 D 后 D+1，rc 0。
- 放行行确实排在 END 的 ALL DONE 之前。
- `regime_v4_daily.sh close --dry-run`（换了足够长的日历）rc 0，计划补建 D、D+1 和迟到叠加层。
- 连续两天 HOLD 第三天干净：三天按序建好。
- 第二天 partial 也放行；重跑不重复放行；中间夹 FAILED 日时只跳过 FAILED 那天。
- `cron.log` 新行不匹配 ` done`、`FAILED`，健康检查不受影响。

**放行失败路径**
- 崩溃：见 R1。
- cninfo 暂缓超过 3 天：见 R3。文档的手工 `release --cn0 D` 加 `--from D --to D` 实跑可用（`--from` 用真实 `daily_v2.sh` 加替身单元）。
- 回退到 shadow 时有 HELD：不放行，V2 rc 4 跳过，这一天丢失。`reliability.md` 的回退说明要补这一条。
- 判定脚本崩溃造成的 HOLD（无明细）：下一晚也会放行，此时不知道当初的原因，可以接受。

**A5-fwd：** 见 R2。第 1 节写明了要在第一份 ledger 之前决定。

**切 on 前该不该改：该改。** R1、R3 是几行的改动，R2 要主控或用户决定。

**可选简化（减少放行的需要）：** V2 的 `avail` 是公告次日才可用，所以减持、解禁接口陈旧 1 天大概率不影响 D。实测 D=11-06 用这两张表的旧一天快照重算：3 行特征不同，**没有漏掉新否决**（唯一的否决差异是已被上游删除的 600865 记录还留在旧快照里），秩相关 0.99997。这只是一天样本，不能下定论。如果积累到足够证据，可以考虑 lag≥2 才暂缓，HELD 和放行都会少很多。

## 3. 其余修复的复验

| 项 | 结果 |
|---|---|
| B1 `index_extra` | 通过。失败时 `CORE DONE HOLD_V2`、`HELD`；`report_rc`、`fin_queues` 仍是 partial。 |
| B2 `--sweep-since` | 通过。上次复现的场景现在发出 `--queues-since 2026-10-30 --sweep-since 2026-11-02`。三队列上次失败时对账窗口跟着前移，这是对的。正常日命令行不带新参数。qsince 坏掉时回到 LAST。 |
| B3 等单元结束 | 通过。断连时等到结束后记 ` done`。没有答案且无 DONE 时写 `UNKNOWN`，不写 FAILED，下一次运行判定。单元确实结束无 DONE 仍记 FAILED。 |
| moneyflow | 通过。lag 1、2 为 partial，3、5 为 CORE DONE，6 为 critical。 |
| formal、ledger 重试 | 通过。on 模式 30 秒后重试一次，off 不重试。重复运行是覆盖写，大脑有缓存和单次预算。 |
| `data_problems` | 通过。`core` 和 `evaluate` 走同一份，B1 复验已覆盖。 |
| 回放 | `rel_replay.py` 移到 `docs/work/evidence/REL/` 后，实跑的表与上次一致。 |
| `v2_health_freshness.patch` | `git apply --check` 通过。 |

## 4. 合并树和测试

- effbd5b 与 18bc79a 合并无冲突，两个方向都得到同一棵树 0333286。
- off/shadow 与 18bc79a 比对 **248 组，0 差异**（31 种故障、有无总线、含重跑）；U23 标记路径一致。
- 合并树全量（`-m "not integration"`，走 `heavy_run.sh`）：**1698 passed，3 failed**。这 3 个与之前基线 8021dad 全量的失败相同：2 个缺 `fitz`，1 个顺序相关。
- 全量期间 `~/t030_scratch/logs/daily/` 无变化；`data/` 只有 U16 批跑自己的 `u16_t054` 目录变动，不是测试写的。
- 变异：新逻辑 24 个，21 个被杀，3 个存活：
  - `含本次END`：实际等价。
  - `deactivating算结束`：测试缺口。
  - `formal不重试`：只改 DeepSeek 不通的分支，该分支没有测试。

## 5. 没验证的内容

- 没有在真实夜间跑过 on 模式；放行全程是替身生产加真实 V2 计划代码，V2 单元是替身。
- 真实的 `build_pillars`、`regime` 没有走完整放行链路；PIT 比对是直接算特征和评分。
- 729 只基本面差异的成因是推断，未逐行核对。
- lag 1 的结论只有 1 天样本。
- event_monitor 漏事件仍是已知缺口，文档已写明，未修。

## 6. 步骤建议

1. 现在可以把 effbd5b 合入 18bc79a，在没有 `qm-daily-*` 运行时操作，缺省 shadow。
2. 开发者修 R1、R3，补 `reliability.md` 的回退说明和“同一性质”的表述，更新 `daily_v2.md`。
3. 主控或用户决定 R2，在第一份 A5-fwd ledger 之前写预登记附记。
4. 只复验 R1 到 R3 后，shadow 跑 5 个交易日以上，再切 on。

## 7. 硬规矩自查

- 主仓库和工作树未修改；合并树只在 `judge_rel` 的克隆里。
- 未提交到真实分支，未运行 `checkpoint.py`，未开子代理，未创建 `reliability_mode`，未改 crontab。
- 零模型调用，未调 Tushare，未打印密钥，未关 TLS。
- 未打开 personal、U16 结果、ledger 内容；未向他人的单元发信号；未动 STOP；未改冻结文件。
- 说明：一直用 200M 的排队壳单元串行任务；`rel_replay` 和少量只读检查没有走单元。这次 V2 真实脚本都用沙箱 `QM_V2_OUT`，PIT 比对只读真实文件，未写产物。


---

> 代录说明：本节结论和内容全部出自独立 Judge（a998cd9c6a5aad733）。它的运行规则禁止写报告文件，没有尝试也没有绕过，在交回报告里返回全文。主控从该 Judge 的会话记录里原样提取到这里，没有改动结论、数字或措辞。

# Judge 第三次复验：R1 到 R3、82f65e7、v2/gamma 8a49773

报告没有写成 .md 文件（我的运行规则禁止），全文在这里。

## 结论：conditional

| 问题 | 判定 |
|---|---|
| **可否合入 qm-t035（82f65e7）** | **pass。** 是 b5ecfdc 的快进，off/shadow 零差异。 |
| **可否合入 integration（8a49773）** | **pass。** 合并无冲突，全量失败与基线相同。代码只增加记录，不改 V2 产物。附记有一处事实错误，见 A1，合入后改也可以，但必须在用户确认附记之前改。 |
| **可否切 on** | **conditional，现在不能切。** R1、R3 已修好。R2 的标记有两个缺口（A1、A2）；除此之外还需要 shadow 跑满和用户确认。 |

## 1. 切 on 前要处理的问题

| 编号 | 位置 | 问题 | 证据 | 要求 |
|---|---|---|---|---|
| A1 | `A5_fwd_released_days_addendum.md` “边界”第 1 条；`weights_fwd.py` `released_days` | 附记说 `--allow-failed-days` 补算的日子“没有评分、排除”。这与真实数据不符：这些日子**有评分**，而且 `split_released` 排除不了。 | 周频网格只有两天在预登记窗口内：**2026-10-28、2026-11-04**。真实文件：**11-04 是网格日**，生产没跑，11-06 12:22 用 `build_pillars` 补算，特征和评分都在，只缺 `regime_D`，`released_by` 为空。**10-28 也是网格日**，生产正常，但 V2 cron 当时坏了，10-31 才建，用的是 20261030 快照，状态上看不出来。附记排除 RELEASED 日的理由同样适用于这两天，而 11-04 按附记本意应排除却排除不了，10-28 根本没被讨论。 | 第一份 ledger 之前，用户决定这两天怎么算，修正附记。建议用客观判据：读特征清单的 `built_at` 和事件快照文件名（快照日期不等于 D 就算晚建），不靠生产状态标记。这样 RELEASED、补算、V2 自身迟到都能覆盖。 |
| A2 | `scripts/v2/daily_v2.sh` 运行清单段 | 标记只在整次运行结束时写。D 已建好、D+1 还在跑时进程被杀，D 永远没有标记，会按正常日进主分析。 | 实跑：放行 D 后，真实 `daily_v2.sh` 在 D+1 单元中被杀。D 和 D+1 的产物都在，`released_days` 返回 `{}`；下一次 `up to date`，不再补。这个窗口约等于 D+1 的构建时长；历史上夜间重启发生过。 | 改用 A1 的客观判据，这个洞也一起解决；或者让 `released_days` 同时读生产 status，或在起单元之前写标记。 |

## 2. R1 到 R3 和 gate-error 复验

**R1 放行失败：通过。**
- 放行崩溃时，END 写 `CORE DONE … HOLD_V2 release-failed`，不写 ALL DONE。
- `RESULT core_only hold=release-failed`，`freshness` 相同，cron.log 有 `HELD`、`STALE`。
- V2 rc 3，不开工，也就不会跳过 D。
- 下一次干净运行放行 D 和 END，V2 按序建三天，标记都在。
- 半途失败（用只读 status 造成真实 PermissionError）：D 已放行、V2 只建 D，END 暂缓，再下一次把剩下的一起放行，顺序正确。

**gate-error：通过。**
- `core` 崩溃：`CORE DONE … gate-error`，`RESULT core_only hold=gate-error`，研究跳过，formal、ledger 照出，下一晚放行。
- 整个脚本损坏：不放行，V2 等待。`RESULT unknown`，`freshness` 不更新，仍显示上一次的内容；cron.log 有 `HELD`，只是健康检查这一行会旧，不阻塞。

**R3 MANUAL：通过，有两点小问题。**
- 每次干净运行都写 cron.log `MANUAL`，`RESULT partial manual=<D>`，`freshness` 带上，cron.log 还有 `STALE`；人工处理后不再提醒。
- 当晚本身是 HOLD 时不放行，所以这一晚没有 MANUAL 提醒。文档写“每次运行”，要改成“每次非暂缓运行”。
- `reliability.md` 第 2 条的手工命令 `--end <今天的 END>` 会把 D 之后所有 HELD 日一起放行，包括数据还没好的日子。实跑：放行 11-02 时连带放行了当晚因 cninfo 暂缓的 11-10。应改成 `--end <D 的下一个交易日>`。

**回退检查命令有错。** 没有 CORE DONE 时，`grep -L` 没有文件参数，会读标准输入：实测输出 `(standard input)`，在终端里会一直等。命令末尾加 `/dev/null`。

**`reliability.md` 差异表：与我的实测一致。** 附记里的表也一致；“提交时没有 ledger”已核实（`weights_fwd` 目录不存在）。第 2、3 条“Judge 实跑过”的说法基本成立，但我跑的是 `release` 和 `--from`，没跑“手工补巨潮元数据”这一步。

## 3. `split_released` 没接进计算，可以接受吗

**现在可以接受，第一份 ledger 之前不行。**
- 现在 `compute_new_rows` 抛 NotImplementedError，ledger 不存在，on 也没开，不可能算出受影响的结果。
- `append` 不检查 `released_by`，所以实现者漏掉时不会报错。附记规则 4 要求 ledger 保留这一列，但没有代码约束。
- 建议加一道硬检查：`append` 要求 rows 有 `released_by` 列（或 A1 的判据列），没有就报错，几行就够，并配一个测试。
- 这项不阻塞切 on，因为 on 本身不产生 ledger，但必须早于第一批持有期结束：10-28 的 20 日持有期大约 11 月下旬到期。

## 4. 合并和测试

| 项 | 结果 |
|---|---|
| 82f65e7 与 qm-t035 | b5ecfdc 的祖先关系成立，可快进 |
| 82f65e7 与 b5ecfdc，off/shadow | **248 组比对，0 差异**；U23 标记路径一致 |
| 82f65e7 全量 | **1710 passed，3 failed**，与开发者一致 |
| 8a49773 与 integration | 落后 24 个提交时无冲突。integration 在复验期间前进到 **eec6547**（D1 决策账本），我以这个为准重做 |
| 合并树（gamma + eec6547）全量，4G | **3612 passed，3 failed**，没有 OOM。c3e6e56 上的合并树是 3286 passed，3 failed |
| 3 个失败 | 与之前基线相同：2 个缺 `fitz`，1 个 `test_checkpoint_resume_and_ledger` 顺序相关 |
| `v2_health_freshness.patch` | 对 eec6547 仍能应用（D1 改过 `v2_health.sh`） |
| 变异 | R1、R3、gamma 共 13 个，**全部被杀** |
| 写入检查 | 最后一次全量期间 `logs/daily/`、`data/` 检查范围内无变化；早先一次只有 U16 批跑自己的目录变动 |

## 5. 没验证的内容

- 没有在真实夜间跑过 on 模式。放行链路是替身生产加真实 `daily_v2.sh`，V2 单元是替身。
- 真实的 `build_pillars`、`regime` 没有走完放行链路。
- 10-28、11-04 的晚建差异没有单独量化，只确认了建造时间和快照。
- 上一轮的 event_monitor 漏事件、lag 1 单日样本两项仍未进一步验证。

## 6. 步骤建议

1. 现在可以快进 qm-t035 到 82f65e7，合入 gamma，在没有 `qm-daily-*` 运行时操作。
2. 修 `reliability.md` 的两处命令（`--end`、`/dev/null`）和 MANUAL 措辞。
3. 用户决定 A1：10-28、11-04 和晚建判据，修正附记并确认。这同时解决 A2。
4. 在第一份 ledger 之前给 `append` 加硬检查。
5. 用户确认后再 shadow 跑满，才切 on。

## 7. 硬规矩自查

- 主仓库和工作树未修改；合并树只在 `judge_rel` 的克隆里。
- 未提交到真实分支，未运行 `checkpoint.py`，未开子代理，未创建 `reliability_mode`，未改 crontab。
- 零模型调用，未调 Tushare，未打印密钥，未关 TLS。
- 未打开 personal、U16 结果、ledger 内容；未向他人的单元发信号；未动 STOP；未改冻结文件。
- 真实 `daily_v2.sh` 都用沙箱 `QM_V2_OUT` 和替身单元；`git apply --check` 不写文件。
- 说明：继续用 200M 的排队壳单元串行任务。


---

> 代录说明：本节结论和内容全部出自独立 Judge（a63083ef01c68b0bc，Fable）。它按派工在交回报告里返回全文，未写文件。主控从该 Judge 的会话记录里原样提取到这里，没有改动结论、数字或措辞。

# Judge 第四次复验：t/035-reliability 0c09c12、v2/gamma b1a38eb

（协调方来信"额度已恢复，从中断处继续"已收到；我这边没有中断，各项都跑完了。报告全文在此，没有写文件。）

## 结论：conditional

| 问题 | 判定 |
|---|---|
| **可否合入 qm-t035（0c09c12）** | **pass。** 82f65e7 的快进，差异只有 `docs/line_a/reliability.md`（+9/−7）和 `scripts/line_a/rel_gate.py:341` 一行 docstring。off/shadow 248 组比对 0 差异，全量与 82f65e7 基线相同。 |
| **可否合入 integration（b1a38eb）** | **conditional：代码可合，现在直接合会冲突。** integration 已前进到 **5bb78a2**（记录用户 11-07 确认），它在同一份附记末尾追加了"用户确认"一节，gamma 重写了整份附记，`git merge` 在 `docs/v2/prereg/A5_fwd_released_days_addendum.md` 报 CONFLICT（gamma 侧第 54–66 行）。其余 5 个文件自动合并，合并树全量 3619 passed / 3 failed（基线相同的 3 个）。开发者先把 5bb78a2 合进 gamma、解决这个文档冲突（见 B1），再合。 |
| **可否切 on** | **还不能。** shadow 跑了 0 天：`~/t030_scratch/logs/daily/rel_shadow.log` 不存在；b5ecfdc 于 11-07 09:11、82f65e7 于 12:59 才进 qm-t035（reflog），都在今晨 04:06 那次运行之后。剩余条件见第 6 节。 |

## 1. A1、A2：晚建判据（weights_fwd.py:56–87）

**独立复算（只读真实清单 `data/line_a_v2/v2/pillars/features/pillars-v4-2026-10-25/`，自己写的脚本，不调 weights_fwd）**：晚建 10-26、10-27、10-28、10-29（都用 20261030 快照）、11-02、11-03、11-04（20261105 快照）；按时 10-30、11-05、11-06。与派工预期和 `late_built_days` 一致。10-23 按时但等于 EVAL_AFTER，被 `<= after` 排除；10-20/21/22 是回填晚建，窗口外。

实测细节：
- 16 个 `DAILY_EVENT_APIS` 里 `suspend_d`、`disclosure_date`、`block_trade`、`index_weight` 从不出现在特征清单 inputs 里，判据实际用 12 个表；`price_panel` 也带日期（按时日与 D 同日）但不在判据里。`fina_audit`(20261020)、`index_member_all`(20261009)、`namechange_full`(20261022) 正确排除——纳入任一个会把全部按时日误判（变异 g9 证实测试会抓）。`DAILY_EVENT_APIS` 与生产 `daily_shadow.sh:21` 的 EV 列表逐字相同。

**边界判断：**
1. 清单缺失（parquet 在、manifest 不在）→ 晚建 ✓；快照读不出 → 晚建 ✓；`.conflict-*` 文件被 fullmatch 过滤 ✓（真实存在 `2026-10-23.conflict-20261031T072128.parquet`）。
2. **漏洞（非阻塞，第一份 ledger 之前要堵）**：特征 parquet 本身不在的日子不进 `late` 字典，`split_late_built`（weights_fwd.py:85–87）是"缺席即按时"。正常流程评分来自特征，不会出现；但 `SCORES_RULE` 升版或文件被移走时会静默进主分析。建议 `compute_new_rows` 逐日取判据，清单找不到就报错，不要用 `d in late_built_days()`。
3. "D 快照已在但 V2 迟建算按时"：真实案例 10-23（生产快照 10-24 00:46，V2 10-25 22:34 才建，中间无新快照）：非日期输入 daily_basic / margin / income / balancesheet / cashflow / fina_indicator_full / price_panel 的 mtime 全在生产 10-23 这次运行内（10-24 00:37–01:56），lake_pit 停在 10-22——输入确与当晚相同，附记"边界"第 3 条成立。**但 `lake_pit/*` 由独立任务 `scripts/v2/refresh_lake_pit.py` 刷新（此刻 `qm-beta2-lakepit` 正在跑 `--date 20261101`），它不产生新快照**；若它落在生产 D 运行之后、V2 迟建之前，判据会把输入已变的日子算按时。可加一条：任一输入 mtime 晚于事件快照 mtime 超过 12 小时也算晚建（真实按时日的最大差是 11-05 的 +7.9h，来自对账）。写进附记边界即可。
4. 生产自身迟到判据看不出来：11-05 生产 11-06 12:19 才完成，快照仍是 20261105，V2 12:23 建，算按时。已知限制，附记可写一句。
5. **A2 已解决**：判据只读特征清单，清单在单元里随特征写（built_at 与文件一致），运行清单没写也不影响（`test_late_built_needs_no_run_manifest`）。`daily_v2.sh:245–247` 的 `released_by` 只剩来历记录。

## 2. 附记 `A5_fwd_released_days_addendum.md` 与真实数据

- 表中事实逐项核对：10-28 `built_at` 2026-10-31T11:28:21 ✓、快照 20261030 ✓、生产 `20261028/status` ALL DONE 2026-10-29 04:10 ✓（生产正常，V2 迟到）。11-04 `built_at` 2026-11-06T12:22:25 ✓、快照 20261105 ✓、生产 11-02..11-04 无 status 目录、cron.log 无 done 行 ✓。
- "缺 `regime_2026-11-04`"：对 `daily_v2.sh` 判定"完整一天"用的 regime-v3 目录成立（`regime-v3-2026-10-25/` 只有 10-27..10-30、11-05、11-06）；但 `regime-v4-2026-10-31/` 有 `regime_v4_2026-11-04.parquet`（11-06 12:24 由 regime_v4_daily 建）。建议写明"regime-v3 的"。
- "窗口内网格日只有两天"：周频网格 = 冻结网格按 5 个交易日延伸，我用 `weekly_grid` 只读算出 …10-21、10-28、11-04；下一个是 **2026-11-11**（周三，`trade_cal_sse_future` 确认是交易日）。
- **影响**：N=52 / 104 按主分析计，两天都排除意味着中期报告和判定各推迟 2 个网格周（约两周），MDE 不变，失效条件（2 年半内 <104）不受威胁。**主分析第一个决策日是 2026-11-11**，前提是 V2 在生产 11-11 这次运行之后、11-12 运行之前建好（11-12 凌晨正常链路）；它的 20 日持有期约 12-09 结束，第一行主分析记录约 12-10。10-28、11-04 持有期约 11-25、12-02 结束，只进敏感性分析。
- **要不要再告诉用户：要，一句话即可，不需要重新决定。** 用户同意的是规则（5bb78a2 记录的"放行日和晚建日主分析排除"覆盖这两天），不知道的是"目前已有的两个网格日全部排除、主分析从 11-11 起算"。附记第 45 行"之后第一个按时建好的网格日"应写成"2026-11-11（若按时建好）"。
- 合并后附记会同时含第 8 行"状态：待用户事后确认"、第 38 行"待用户事后确认"和"用户确认……到此关闭"，自相矛盾，解决冲突时一起改（B1）。

## 3. `weights_fwd.append` 硬检查（weights_fwd.py:98–99）

通过。测试 `test_append_refuses_rows_without_the_late_built_column`（无列、空值两种）和 `test_append_keeps_late_days_in_the_ledger`；变异 g7（去掉检查）、g8（只查列名不查空值）都被杀；拒绝时没有 ledger 文件写出。小缺口：只查 NaN 不查类型，`late_built=["", "unknown"]` 能过，建议限定 bool。非阻塞。

## 4. `reliability.md` 命令实跑（假日志目录 `judge_rel2/fakelog`）

- 第 20 行查法：无 CORE DONE 时输出空、不挂起（旧命令在 stdin=/dev/null 下打印 `(standard input)`，证实修法必要）；三个 HELD 日时正确列出三份 status。
- 第 72 行 `release --end 2026-11-06 --cn0 2026-11-05`：放行 11-04、11-05（END 之前全部 HELD 日，与第 74 行说法一致），11-06 不动，cron.log 两行 RELEASED，之后查法只剩 11-06。
- 文档禁止的 `--end <今天 11-07>`：11-06（数据未好）也被放行——警告成立。日期格式错 rc 2。
- 第 77 行 `daily_v2.sh --from 2026-11-05 --to 2026-11-05 --dry-run`（合并树、沙箱 `QM_V2_OUT`、假 `QM_PROD_LOG_DIR`）：plan 正常、rc 0、不写文件。
- 第 80 行如实写明"手工补巨潮元数据"没实跑，我也没跑。

## 5. 合并和测试（全部在 `/home/lenovo/c3_scratch/judge_rel2/` 副本里）

| 项 | 结果 |
|---|---|
| 0c09c12 vs 82f65e7 | 快进成立；三个生产脚本 md5 只有 rel_gate.py 差一行 docstring |
| off / shadow 比对 | 248 组（2 模式 × bus 有无 × 31 故障场景 × 首跑/重跑），**0 差异**；shadow 的 `rel_shadow.log` 也逐字一致；U23 标记路径 off/shadow 序列与 status 相同 |
| rel 全量 3G（heavy_run） | **1710 passed，3 failed**，15 skipped（fitz×2、`test_checkpoint_resume_and_ledger`，与 82f65e7 基线相同） |
| gamma b1a38eb 合 integration 5bb78a2 | 附记文档冲突；其余 5 文件自动合并 |
| 合并树全量 6G（heavy_run，rel 结束后才排） | **3619 passed，3 failed**（同上 3 个），15 skipped，8 分 16 秒，无 OOM |
| ruff、bash -n | 通过；合并树里无 `released_days` / `split_released` 残留 |
| 变异 | **20 个（gamma 13、rel 7），19 被杀，1 存活**。存活 r5：`held_days` 把 END 自己也算 HELD（rel_gate.py:328 `>=`→`>`）。on 模式 `last_end` 在 CORE DONE 后就前进（cron_daily_shadow.sh:9、114），同晚不会重试 END，没有生产路径，只是测试缺口 |
| 写入检查 | `data/line_a_v2/v2/daily/_runs`、特征目录最新 04:09，`logs/daily` 最新 09:45，都早于复验开始 |

## 6. 阻塞项与剩余条件

- **B1（合入 integration 前）**：`docs/v2/prereg/A5_fwd_released_days_addendum.md` 与 5bb78a2 冲突（gamma 第 54–66 行 vs 5bb78a2 末尾"用户确认"一节）。解决时同步改第 8、38 行的"待用户事后确认"，第 45 行写明 11-11，第 43 行写明"regime-v3 的 regime_2026-11-04"。
- **切 on 前**：(1) shadow 满 5 个交易日——最早是 11-09..11-13 五个 END，11-14 凌晨那次运行之后才能审 `rel_shadow.log`；(2) 用户被告知两天排除与 11-11；(3) B1 合完；(4) 切换时无 `qm-daily-*` 运行，按文档避开月末。
- **第一份 ledger（约 11-25）前**：`compute_new_rows` 的逐日判据报错约束（第 1 节第 2 条）、`late_built` 限 bool、附记补 lake_pit 和生产迟到两条边界。非阻塞。

## 7. 没验证的内容

- 没有在真实夜间跑过 on 模式；放行链路仍是替身。
- 10-28、11-04 的晚建差异未量化。
- lake_pit 独立刷新造成"快照同日、输入不同"只分析了机制，没造真实案例。
- 手工补巨潮元数据步骤。
- 生产自身迟到（11-05 类）对评分的影响。
- 上一轮遗留：event_monitor 漏事件、lag 1 单日样本。

## 8. 硬规矩自查

主仓库和四个工作树只读（最终 `git status` 0 修改，HEAD 分别 0c09c12 / b1a38eb / 5bb78a2 / 82f65e7 不变）；修改只在 `judge_rel2` 副本，变异已全部还原（副本 status 为空）。没合并到真实分支、没提交、没跑 `checkpoint.py`、没开子代理、没写 `reliability_mode`、没碰 `research_claude.json`（它已存在，是用户 11-07 启用 U23 的标记）、crontab 未改（29 行，md5 82483011…）。零模型调用、无 Tushare、无密钥、TLS 未关。未打开 personal、U16 结果和日志、ledger 内容；没跑完整 `v2_health.sh`；没算 ENS 前瞻标签；未向任何 qm-* 单元发信号，等别人的 `qm-u23b-s` 释放 heavy 锁后才轮到我；STOP 文件未动。全量测试经 `heavy_run.sh` 串行，rel 3G 结束后 V2 6G 才排队。`daily_v2.sh` 只跑 dry-run 且用沙箱目录。
