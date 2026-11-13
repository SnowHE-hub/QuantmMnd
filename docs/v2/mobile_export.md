# 手机快照导出（APP-B1）

2026-11-10。对应《QuantMind 手机 App v1 执行计划》11-11 到 11-13 的后端列里的“夜间导出任务”和“结构化健康摘要”，并按《主控裁决 20261110》执行。代码在 `quantmind/v2/mobile_export/`，测试在 `tests/v2/test_mobile_export.py`。

**现状：没有部署。** 开关默认关，没有装任何定时任务或系统服务，没有改生产脚本，`~/qm_app/` 还不存在。本文件第 6 节的两处改动只是说明，要等 Judge 通过、站长同意之后由主控按既有流程合入。

## 1. 它做什么，不做什么

一次性任务，跑完即退。读生产产物，写出 `judge/`、`research/`、`ops/` 三棵树，每棵带清单和 sha256。

| 做 | 不做 |
|---|---|
| 只读：`data/line_a_v2/` 下的正式日报、V2 当日清单、态势标签、纸面对照、决策账本主链和它的 `status.json`；`data/line_a_v2_claude/research/daily/` 下的研究和大脑状态；夜间生产的 `cron.log` 和当日 `status`；交易日历 | 不读个人持仓库，不打开、列出或创建个人目录；不导入持仓、退出规则、助手、接口这几个包 |
| 只写新路径 `~/qm_app/snapshots/`（可用环境变量改），拒绝写到生产数据目录、任何项目检出或个人目录下 | 对生产目录没有任何写入。读账本链不经过 `Chain.read()`，因为它会以追加模式打开生产目录里的 `.lock` |
| 字段走白名单；纸面资金档用化名 `paper_a/b/c`；每个文件写出前过决策账本的隐私闸 | 不导出金额、股数、资金规模；今日卡片没有 `amounts` 字段（裁决 D3） |
| | `users/` 树、个人持仓、网关、推送都不在这里。导出里没有任何生成或触发推送的逻辑（裁决 D2 由连通与推送那一侧实现） |
| | 不调用外部模型，不联网，不跑 `v2_health.sh`，不读未揭盲结果，不读 `llm_external/ledger/` |

## 2. 用法

```
python -m quantmind.v2.mobile_export run [--date YYYY-MM-DD] [--dry-run]
python -m quantmind.v2.mobile_export verify [--date YYYY-MM-DD]
python -m quantmind.v2.mobile_export status
bash scripts/v2/mobile_export.sh [--date ...] [--dry-run]      # 放进上限 1G 的受限单元里跑，单实例
```

- **开关**：`QM_MOBILE_EXPORT=1`，或 marker 文件 `~/qm_app/export.enabled` 存在。两个都没有时 `run` 不读数据、不写文件，退出码 0。
- **输出目录**：`QM_MOBILE_EXPORT_ROOT`，缺省 `~/qm_app/snapshots`。
- **数据日**：缺省取 `cron.log` 里所有 `done <日期>` 的最大值（不是最后一行）。应到日 = 运行时已经收盘的最近一个交易日。两者不同就是陈旧。
- **退出码**：0 已发布且全部文件 `ok`（或开关没开，或内容没变）；3 已发布，但有文件不是 `ok`；5 已发布，但有文件被隐私闸拦下；4 `verify` 不通过；2 用法或配置错误；1 出错，没有发布。
- 没有任何传入时间的参数。生成时刻只来自系统时钟。
- 实测（2026-11-10，对真实产物只读试跑 `--dry-run`）：峰值常驻内存约 128 MB，耗时 0.33 秒。包装脚本因此不排全局重任务锁，只要求开跑前可用内存不少于 400 MB。

## 3. 目录、清单和原子发布

```
~/qm_app/snapshots/
  _gen/<数据日>/<代>/           每次导出一代，写好之后不再改
    index.json                  三棵树各自 manifest.json 的 sha256
    judge/manifest.json  + 文件
    research/manifest.json + 文件
    ops/manifest.json  + 文件
  <数据日>  →  _gen/<数据日>/<代>     符号链接，原子替换
  latest.json                   最新数据日、哪一代、index.json 的 sha256
  .tmp/  .failed/               没发布成的留在 .failed/，不删
```

- **哈希链**：`latest.json` → `index.json` → 每棵树的 `manifest.json` → 每个文件。`manifest.json` 里每个文件一行 `path, sha256, bytes, status`，另有 `tree_sha256` = 把 `path\tsha256\tbytes` 按路径排序、用换行连起来之后的 sha256。`verify` 逐级复算，清单之外多出来的文件也算错。
- **原子性**：先在 `.tmp/` 里写完整的一代并 fsync，复核通过之后改名进 `_gen/`，再原子替换符号链接，最后原子替换 `latest.json`。任何一步之前失败，已发布的内容一个字节都不变；读的人永远看不到写了一半的一代。
- **去重**：内容（去掉生成时刻）与当前这一代相同就不发新的一代。所以一天里触发多次（生产完成后一次，账本冻结三次之后各一次）不会堆出重复的代。
- **不删除**：旧的一代留着。体量很小（一代约 14 个文件、几十 KB）。清理策略以后另定。
- 目录权限 700，文件 600。

## 4. 每个文件

每个文件的最外层都是《接口与权限契约》第 3 节的通用状态字段：`status, reason, as_of, expected_as_of, generated_at, source, labels, notes, data`。状态由导出任务写好，手机不推断。

| 文件 | 来源 | `data` |
|---|---|---|
| `judge/status.json` | `cron.log` 的完成标记、交易日历 | `data_through, expected_data_date, updated, updated_at, decision_date, next_session, result_visible_at, act_deadline, arrived_after_result_visible`。原因文字不带任务名和路径 |
| `judge/calendar.json` | 含未来的交易日历 | 数据日往前 60 个交易日到日历末尾。手机用它判断“今天应有哪个数据日” |
| `judge/regime.json` | `v2/regime/*/regime_<D>.parquet` 最后一行 | 态势代号和中文名、原始态势、是否预热期、已持续天数、规则版本 |
| `judge/paper_summary.json` | `v2/paper_control/<D>/paper_control.json` | 三档各自的账户收益、对照收益、差、最大回撤、平均仓位、窗口天数。没有持仓代码，没有资金规模 |
| `research/candidates.json` | 主链 `premarket` 段的冻结事件 | 卡片数组和冻结时的上下文 |
| `research/paper_orders.json` | 主链 `paper_orders` 段的冻结事件 | 卡片数组；`card_id = card:<D>:paper_orders`（增补 W13.2 的合并卡） |
| `research/brain.json` | 主链 `brain` 段的冻结事件 | 卡片数组 |
| `research/veto_summary.json` | 主链 `veto` 段的冻结事件 | 只有只数（D1 事后改动 8：否决段不逐条展示） |
| `ops/health.json` | 见第 5 节 | 结构化健康摘要 |
| `ops/ledger.json` | 主链（只读，复核了哈希）、账本 `status.json` | 条数、链头、各类事件数、漂移数、用户动作数、哈希是否对得上 |

卡片字段：`item_id, section, view_ref{ref_kind: freeze, ref}, freeze_state, drift, ticker, name, action, side_class, rationale, evidence_count, labels, result_visible_at, act_deadline, detail`。`ref` 是冻结事件哈希的前 16 位。`my_status`、`recordable` 属于每个用户，放在以后的 `users/` 树里。

三条规矩：

1. **缺就是缺。** 来源不存在、读不了、自称的日期不对，都标 `missing` 或 `failed`，`data` 为空，不放占位，不拿更早一天的数据顶替。原因里可以写“最近一次是哪天”。
2. **陈旧要标。** 内容没问题但数据日早于应到日：`status = stale`，`as_of` 和 `expected_as_of` 不同，原因写明两个日期。
3. **账本链对不上就不渲染。** 主链哈希复核不通过时，`research/` 的四个文件和 `ops/ledger.json` 都是 `failed`。

## 5. 结构化健康摘要（`ops/health.json`）

顶层：`data_date, expected_data_date, stale_trading_days, next_session, result_visible_at, minutes_to_result_visible, overall, not_ok, exempt_not_ok, counts, steps, expected_day`。

`steps` 每个环节一行，字段固定：

| 字段 | 含义 |
|---|---|
| `id, title` | 环节编号和中文名 |
| `status, reason` | `ok / stale / missing / failed / unknown`；原因照录机器上的原话 |
| `as_of, expected_as_of` | 这个环节的产物对应哪天、本该到哪天 |
| `arrived_at` | 产物到达时刻（运行日志里的时刻，或产物文件的修改时间），带时区 |
| `missing, stale` | 缺失和陈旧标记 |
| `arrived_after_result_visible` | 到达时刻是否晚于结果可见时刻（下一交易日北京 09:25） |
| `last_available` | 缺失时，最近一次有产物的日期。只是说明，内容不会被拿来顶替 |
| `labels, detail` | 标签（例如影子运行的“待验证”）和各环节自己的细节 |

环节：`production`（夜间生产，细节里有每一步的开始、结束、退出码）、`formal_report`、`research`（含外部模型额度的已用、上限、到期日）、`brain`、`daily_v2`、`regime`、`regime_v4`（影子）、`paper_control`、`ledger_freeze`（每段的状态和原因、漂移、账本自己的校验结果）、`ledger_chain`（本任务复核的哈希）。

`overall` 的算法：夜间生产失败是“失败”；查不到是“未知”；数据日早于应到日是“部分陈旧”；其余环节有不正常的是“仅核心”；都正常是“完整”。`brain` 和 `regime_v4` 不参与这个结论，单列在 `exempt_not_ok` 里（产品方案 5.9：大脑标记长期缺失不把整体结论拖成失败）。

数据日早于应到日时，`expected_day` 给出应到那一天夜间生产的状态。所以昨夜失败时，手机上既有上一份数据（标陈旧），也有“昨夜失败了”这句话。

这份摘要不是通过运行 `v2_health.sh` 生成的。

## 6. 触发和心跳（只是说明，没有安装，没有改任何生产文件）

需要站长同意、Judge 通过之后才做。秘密（心跳地址）放在仓库外权限 600 的文件里，不进仓库、不进日志、不贴进对话。

**6.1 夜间脚本** `qm-t035/scripts/line_a/cron_daily_shadow.sh`（2026-11-10 只读看过，141 行）。在写 `done` / `FAILED` 的那个 `if ... fi` 结束之后（现在的第 130 行之后）加一行导出触发；在写 `done $END` 的那一行之后加一行心跳：

```diff
   else
     echo "$(date '+%F %T') done $END" >> $D/cron.log
+    [ -r "$HOME/.config/qmm/heartbeat_nightly.url" ] && curl -fsS -m 10 --retry 2 -o /dev/null "$(cat "$HOME/.config/qmm/heartbeat_nightly.url")" 2>/dev/null 9>&- || true   # 心跳：不带正文的 GET，只在完成时发
   fi
 else
   echo "$(date '+%F %T') FAILED $END (see $D/$TAG/status)" >> $D/cron.log
 fi
+( bash /home/lenovo/projects/qmv2-integration/scripts/v2/mobile_export.sh >> $D/mobile_export.log 2>&1 9>&- & )   # 手机快照导出：默认关；后台；另写日志
```

写这两行时要守住的四点：

1. **关掉 9 号文件描述符**（`9>&-`）。夜间脚本用它拿 `flock`；后台子进程不关它就会带着锁活下去，01:30 的重试会看到 `already running`。
2. **不往 `cron.log` 写东西。** 那个文件里的行有约定：不能出现 `FAILED`、`Traceback`，也不能以 ` done <日期>` 结尾，V2 增量和健康检查按它们判断。导出的输出另写 `mobile_export.log`。
3. **导出放在失败分支之外。** 失败的夜里也要导出一次，这样手机上能看到“昨夜失败了”。心跳只在完成时发，失败时不发，外部心跳服务才会报警。
4. 心跳只发不带正文的 GET。心跳服务支持把日志放进请求体，这个用法禁止（独立审查 B1）。

**6.2 账本冻结脚本** `scripts/v2/decision_ledger_daily.sh`（在本仓库里，本分支没有改它）。冻结之后 `research/` 的卡片才有内容，所以冻结后要再导出一次。在 `say "verify rc=$RC_VERIFY"` 之后加一行：

```diff
 say "verify rc=$RC_VERIFY"
+bash "$REPO/scripts/v2/mobile_export.sh" || true      # 冻结后的导出：默认关；内容没变不发新的一代
```

这时两把锁都已经放掉。导出按内容去重，一天三次冻结不会发三代。按裁决 D2，推送是“每个交易日冻结完成后固定发一条”，由推送那一侧按决策日去重，不在导出里做。

**6.3 另一种不改夜间脚本的做法**：单独加一行 crontab 在 03:30 和 06:30 跑导出。没有采用，因为 crontab 只有站长能改，而且生产完成时刻不固定。

## 7. 契约测试 5、10、12 的重写（按“没有 8780 常驻”）

《接口与权限契约》第 7 节的这三条以 8780 常驻为前提，按现在的架构跑不了（独立审查 I4，主控裁决采纳）。重写如下，交 Judge 定稿。标了“本阶段已有”的是导出一侧已经有测试的部分，其余在网关阶段做。

| # | 原来 | 改为 | 通过条件 |
|---|---|---|---|
| 5 | 从非本机地址直连 8780 被拒；伪造转发头到不了白名单之外 | **网关不转发。** (a) 网关进程里没有任何 HTTP 客户端，整套测试期间审计钩子记到的对外连接为 0；(b) 白名单之外的任何路径，包括 `/api/*`、`/api/live_run`、`/api/execute`、`/api/stream/*`、`/api/chat`，一律 404，且不读盘；(c) 带伪造的 `X-Forwarded-For`、`X-QM-Local`、`Host` 的请求，结果与不带时逐字节相同；(d) 8780 没有监听时全部接口照常工作 | 全部成立。8780 被人手动起来的时候，“非本机地址直连持仓接口被拒”作为附加项照旧测 |
| 10 | 关掉 8780、删当日产物、链校验失败、健康文件过期 | 五种情形：① 导出没有跑（开关关或任务失败）：网关给出上一份快照，`latest.json` 的数据日早于应到日；② 删掉当日某个产物：对应文件 `missing`，不拿前一天的顶替（本阶段已有）；③ 主链哈希对不上：`research/` 各文件和 `ops/ledger.json` 为 `failed`（本阶段已有）；④ 健康摘要过期：`as_of` 早于 `expected_as_of`，标 `stale`，并带应到那一天的生产状态（本阶段已有）；⑤ 站长持仓的一次性任务没有跑成（例如电脑重启后内存文件系统是空的）：持仓文件 `missing`，原因写“任务没有跑成” | 每种情形下每个页面用到的文件或接口都给出对应的 `status` 和 `reason`；没有 500；没有旧数据冒充新数据 |
| 12 | 网关不打开个人目录，只有 8780 进程打开 | **网关进程和导出任务都不打开、不列出、不创建个人目录**（文件审计钩子，进程内和子进程各测一遍；导出一侧本阶段已有）。唯一允许打开个人目录的是站长持仓的一次性任务；它的测试用替身目录，并断言它不写快照目录、不写仓库、不产生 `diagnosis` 事件（增补 W13.1） | 网关和导出两个入口的审计事件为 0；两者加载的模块里没有持仓库 |

## 8. 与方案不一致的地方

| # | 方案的说法 | 这里的做法 | 理由 |
|---|---|---|---|
| 1 | 《技术架构方案 v2》：快照树是 `judge/<日期>/`，树在外、日期在内 | `<日期>/judge/`，日期在外 | 三棵树要一起原子切换，一个日期目录换一次链接就够了。权限仍然按树判，网关映射一下路径 |
| 2 | 导出任务“直接导入 `api_server.py` 和 `quantmind/v2/api/*` 的函数来生成” | 不导入任何接口模块，直接读文件和主链 | 接口模块会拉起持仓、FastAPI 和重依赖；裁判层和研究层要的内容文件里都有。公开卡片本来就必须从冻结事件渲染（增补 W9 第 3 条） |
| 3 | 一次性任务“接入同一把重任务锁” | 包装脚本不排全局重任务锁 | 实测约 128 MB、0.33 秒，不是重任务；排锁会被跑几个小时的任务挡住，导致快照晚到。开跑前仍检查可用内存，并放在上限 1G 的单元里 |
| 4 | 新单元叫 `qmm-*` | 包装脚本经现有的 `run_unit.sh` 起单元，名字是 `qm-v2-mobile-export-<时刻>` | `run_unit.sh` 把前缀写死成 `qm-`，本阶段不改它。这是一次性单元，跑完即消失。常驻的网关和隧道以后仍用 `qmm-*` |
| 5 | 《接口与权限契约》4.5：卡片有 `amounts` | 没有 | 主控裁决 D3 |
| 6 | 《接口与权限契约》4.1：`regime/{date}` 含“各规则命中” | 只有态势、原始态势、是否预热、持续天数 | 规则命中要调态势模块重算，本阶段只读已有标签。排到个股详情那一批 |
| 7 | 产品方案 5.9：定时任务一行里有“应在几点完成” | 没有这一列 | 各任务的应完成时刻没有成文的定义，不编。给了到达时刻和“是否晚于结果可见” |
| 8 | 契约 4.1 的 `scoreboard`、`reconcile/system`，4.2 的纸面账户持仓和成交明细、个股详情、复盘 | 没有做 | 执行计划把它们排在 11-16 及之后 |

## 9. 更早的冻结（裁决 D5）：只是评估和建议

没有加任何 crontab 行，没有在临时目录里跑冻结。下面只来自只读的记录。

- **内存**：`~/t030_scratch/logs/capped/v2-dl-*.result` 里最近 11 次运行，冻结一步的采样峰值最大 889 MB（上限 2G）。打分和校验两步记到的采样峰值都是 5 MB，这是因为它们跑得比采样间隔短，**这两个数不能当峰值用**，打分一步的真实峰值没有量到。
- **会不会和夜间生产撞上**：`cron.log` 里最近五个完成的夜晚，完成时刻是 12:15、06:07、12:19、04:06、02:53（悉尼）。也就是五次里有两次在 08:30 时生产还没有完成。那两天 08:30 的冻结会在生产占着内存的时候再加大约 0.9 GB，而且源文件不齐，冻结不到有用的内容。
- **建议**：08:30 这一行可以加，但脚本开头应当先看 `cron.log` 里有没有当天的 `done`，没有就直接退出，不起单元。这样它在生产没完成的日子里不占内存。这个判断要写进 `decision_ledger_daily.sh`，属于另一个任务。
- **周六**：没有验证。执行计划把它排在 11-15，要在临时账本目录里跑，本阶段没有做。
- 夜间生产的单元是否也拿全局重任务锁，我没有核对，所以“打分一步会不会被生产挡住”没有结论。

## 10. 已知限制和没有做的

1. 研究层的卡片要等账本冻结之后才有。夜间生产完成后的第一次导出里，`research/` 多数是 `missing`（原因“这一段还没有冻结”），这是如实的。现在的冻结在悉尼 11:20、12:21、12:24，所以早上看不到卡片，直到更早的冻结装上。
2. 主链 `2026-11-09` 的 `brain` 段是 `missing`：冻结到 `data/line_a_v2/research/daily/` 下找大脑备忘，而它现在落在 `data/line_a_v2_claude/` 下。健康摘要里 `brain` 环节会显示产物到了（并写明在哪个数据根），而 `research/brain.json` 是“没有冻结”。两句都是真的。要不要改冻结的来源不在本阶段。
3. 读账本链不拿锁。追加是一次写入，读到半行的机会很小；读到了就丢掉最后一行并在 `ops/ledger.json` 里记 `partial_tail`。这里只复核哈希和链头，日历复核仍靠账本自己的 `verify`。
4. 到达时刻对文件类产物取修改时间。文件事后被重写的话，这个时刻会变。
5. 隐私闸命中时整份文件换成 `failed`，退出码 5，其余文件照常发布。命中的字段路径只打印在命令输出里，不进快照。
6. `research` 环节的状态只看“当日有没有运行状态文件”。它自称 `partial` 时环节仍是 `ok`，原话照录在 `reason` 和 `detail.state_raw` 里。
7. `cron.log` 的 `HELD`、`STALE` 两种行（可靠性分级打开后才会出现）已经能读，但只有合成数据的测试，没有真实样本。
