> 代录说明：本文是独立 Judge（APP-B1）报告原文的副本，由主控从 D:\MCS_26S2课程资料\quantmind\外援产出\QuantMind手机App_Judge_B1_20261111.md 复制入库。

# QuantMind 手机 App 后端 APP-B1：独立 Judge 验收报告（2026-11-11）

验收者：独立 Judge。只跑检查、复现、读代码，没有改任何仓库。
被验对象：工作树 `~/projects/qmv2-app-be`，分支 `v2/app-backend`，起点 `fa0e292`，提交 `05fb2e8`（增补 W）、`3f9a9e7`（增补 W13）、`6f19275`（导出代码、测试、脚本、文档）。
依据：《主控裁决 20261110》（最高优先级）、《v2 独立审查》、《接口与权限契约》、《账本增补 W 草案》、《技术架构方案 v2》、《v1 执行计划》。

标注：**[已核实]** 本轮自己跑出来或读到原文；**[推断]** 由已核实内容推出；**[未核实]** 本轮没有验证。

我主动写的地方只有三处：`~/c3_scratch/judge_b1/`（脚本、日志、探针输出、两次只读导出的产物）、两个临时 worktree、本报告。按任务书使用 `heavy_run.sh` 和 `git worktree add` 时，它们各自按设计写了日志和 worktree 登记，全部列在第 8 节。没有打开、列出或创建个人目录；没有读 U16 结果、holdout8 结果、`llm_external/ledger/`；没有跑 `v2_health.sh`；没有调用外部模型；没有 push、stash、改 crontab、动任何生产单元。

---

## 1. 总判定：有条件通过

**APP-B1 的代码可以按既有流程合入，保持默认关闭。** 没有发现阻断 B1 本身的问题：

- 相对基线 `fa0e292` 没有引入任何新的测试失败。两边失败集合完全相同（3 个，都是环境原因），新增的 43 个用例全部通过。
- 对生产零写入属实：我对真实产物导出两次，源目录 100 个条目前后一个都没变。
- 没有碰个人目录，没有导入持仓模块，没有 `amounts` 字段，没有推送逻辑，没有提交进 git 的密钥。
- 预登记是干净的：两个 W 提交只改文档，早于任何 W 代码和 W 事件；审查 B3、裁决 D4 要求的两处都已补上。

**条件分三层，各有各的期限：**

| 期限 | 条件 | 出处 |
|---|---|---|
| 打开开关、安装触发之前 | 满足 7.2 节的 12 条，其中三条是开发者文档没有写到的：非交易日的心跳、V2 增量之后缺一个导出触发点、输出目录的符号链接检查（I-2）| 7.2、3.3 |
| 网关把 `research/` 发给手机之前 | `research/` 卡片的 `detail`、`context` 改成显式白名单，或者把文档里"字段走白名单"改成实情并由主控接受（I-1）；账本自己的校验不通过时研究层要有标记（I-3）| 3.3 |
| 下一阶段（网关和 `users/` 树）开工之前 | 第 2.2 节的 N-1 到 N-5 | 2.2 |

**开发者自报里有两处与事实不符**，都不影响判定，但要更正：

1. "之前已有 1 个 F，在 `tests/test_t030_gpu_research.py`"。开发者自己那份被杀的日志里在被杀之前有 4 个 F（`test_line_a_api_analytics`、`test_line_a_evidence`、`test_line_a_harness`、`test_t030_gpu_research`）。我在基线和被验提交上各跑到的是 3 个，两边相同（第 4 节）。
2. "字段走白名单"。`judge/` 和 `ops/` 是，`research/` 的卡片不是（I-1）。

其余自报我逐项核对属实：`tests/v2` 2296 passed；`test_mobile_export.py` 43 项；全仓 4G 被 OOM 杀（基线同样被杀，是原有问题）；读账本链不走 `Chain.read()` 的理由；零写入。"6 项变异都被抓住"我看了开发者的脚本（`~/c3_scratch/app_b1/t2.sh`），没有重跑它，另做了 13 项不重复的。

---

## 2. 阻断项

### 2.1 阻断 B1 本身的：无

下面是支撑"无"的证据和复现命令。

| 检查 | 结果 | 复现 |
|---|---|---|
| 相对基线有没有新的失败 | 没有。见第 4 节 | `bash ~/c3_scratch/judge_b1/queue.sh`，再 `python3 ~/c3_scratch/judge_b1/cmp.py` |
| `test_mobile_export.py` | 43 passed | `cd ~/c3_scratch/judge_b1/wt/b1 && python -m pytest tests/v2/test_mobile_export.py -q --no-cov -p no:cacheprovider` |
| **生产零写入（ZW）** | 夜间生产完成后 38 秒（悉尼 11-11 03:05:50，确认没有 `qm-daily-*` 和 `daily_shadow`，在跑的 `qm-*` 单元只有 U16）对真实产物导出：第一次发布一代（10 个文件，4 个 `ok`、6 个 `missing`），第二次判定内容没变不发布，`verify` 通过，关掉开关后"没有读任何数据，没有写任何文件"。导出前后给源目录各拍一次快照：账本目录（含 `.lock`、`chain.jsonl`、`head.json`、`status.json`）、当日正式日报、纸面对照、V2 清单、态势、研究和大脑状态、交易日历、`cron.log`、当日分步状态、锁目录，共 100 个条目，其中 18 个文件算了 sha256，其余记权限、修改时间、大小。**前后不同的条目：0。** 审计钩子记到的写类事件（以写方式打开 16 次、建目录 24 次、改名 3 次、建链接 1 次）除两处外全部落在我指定的输出目录 `~/c3_scratch/judge_b1/out/snapshots/` 下，那两处是它的上一级目录 `out/`（建目录）和我自己的审计记录文件；个人目录事件 0；网络连接事件 0；`sys.modules` 里没有持仓、接口、退出规则、助手模块。`~/qm_app/` 导出前后都不存在 | `bash ~/c3_scratch/judge_b1/zw.sh`（脚本开头会确认没有生产在跑）。原始输出 `zw_out.txt`，前后快照 `zw_before.json`、`zw_after.json`，审计记录 `zw_run1.json`、`zw_run2.json` |
| 开发者冒烟产物的旁证 | `~/c3_scratch/app_b1/smoke/` 生成于悉尼 11-10 23:15。生产账本目录里 `.lock` 的修改时间是 11-07 03:52，`chain.jsonl` 和 `head.json` 是 11-10 11:20，`status.json` 是 11-10 12:24，都早于冒烟 | `ls -la --time-style=long-iso ~/projects/quantmind/data/line_a_v2/v2/decision_ledger/` |
| 包装脚本 | 开关关着时什么都不做，退出码 0，不建锁目录。开关打开时起了一个真的受限单元 `qm-v2-mobile-export-20261111T030612`（上限 1G），退出码 3 如实传回，跑完单元消失。锁和单元日志我都指到了自己的临时目录，没有写生产的锁目录 | `bash ~/c3_scratch/judge_b1/s20.sh` |
| 提交顺序、W 的纯净性 | 见第 5 节 | `cd ~/projects/qmv2-app-be && git log --stat fa0e292..6f19275` |
| 隐私、D2、D3 | 见 3.2 | `python ~/c3_scratch/judge_b1/probe.py` |

### 2.2 阻断下一阶段（网关和 `users/` 树）的：5 项

这些都不需要改 B1 的导出代码，但不解决就不该开工对应的部分。

**N-1 导出不跑时，没有任何一方会发现快照陈旧。**

- 证据：快照里的 `expected_as_of` 是导出那一刻用日历算的（`build.py` 的 `make_ctx`：`e = cal.latest_closed(now)`），写进文件后不会再变。客户端 `D:\qm_mobile\mobile\src\contract\viewState.ts` 的 `deriveViewState` 只比较文件里的 `as_of` 和 `expected_as_of`；`src/` 下除契约文件外搜不到任何使用日历或按当前时刻算应到日的代码。
- 后果：电脑关机、导出被内存挡住、开关被误关，这三种情况下手机拿到的都是上一份自称 `ok` 的快照。这正是契约测试 10 要防的"旧数据冒充新数据"。
- 复现：`grep -rn "calendar" /d/qm_mobile/mobile/src --include=*.ts --include=*.tsx`（无结果）；看任意一份快照的 `judge/status.json`，把系统时间往后想三天，文件内容不会变。
- 要定的事：应到日由网关实时算并放进响应，还是手机用 `judge/calendar.json` 算；同时定应到日按收盘算还是按夜间生产应完成的时刻算（I-5）。

**N-2 客户端的 `falsify_code` 取值与预登记 W4 不一致；幂等编号没有限定格式。**

- 证据：`D1_decision_ledger.md` 增补 W4：`below_ma20`、`underperform_pool_20d`、`downgrade_event`、`earnings_miss`，"提交之后再改取值要记为事后改动"。`types.ts` 第 99 行：`['below_ma20', 'lag_pool_20d', 'derisk_event', 'miss_guidance']`；`components/RecordSheet.tsx` 第 12 行在用。W4 还把幂等编号固定为 32 位小写十六进制，`types.ts` 里是不限格式的 `idem: string`。
- 复现：`grep -n "falsify_code" ~/projects/qmv2-app-be/docs/v2/prereg/D1_decision_ledger.md`；`grep -n FALSIFY_CODES /d/qm_mobile/mobile/src/contract/types.ts`。幂等编号的误拒率：`python ~/c3_scratch/judge_b1/wkeys.py`（22 位 URL 安全串 10 万个被隐私闸误拒 117 个，32 位十六进制 0 个）。
- 要做的事：网关接受第一条动作之前统一。客户端改回 W4 的取值最省事；要保留客户端的取值，就得在 D1 文件里记一条事后改动。

**N-3 合并卡怎么记，契约和客户端都没有对应的请求形状。**

- 证据：增补 W13.2："卡片编号是 `card:<D>:<段>`……它不是决策条目，不能作为 `user_action` 的 `item_id`"；点一次由服务器给每个条目各写一条。契约 4.6 和 `types.ts` 的 `ActionRequest` 只有 `item_id`。客户端示例 `fixtures/today.ok.json` 里的合并卡用的是 `"item_id": "2026-11-25:paper_orders:ALL:rebalance"`，这个编号在主链的冻结条目里不存在，按 W5 第 1 条会被拒。导出给的是 `card_id = card:<D>:paper_orders` 加逐条的 `cards`。
- 复现：`grep -n '"item_id"' /d/qm_mobile/mobile/src/fixtures/today.ok.json | head -1`；`python3 -c "import json;d=json.load(open('/home/lenovo/c3_scratch/app_b1/smoke/snapshots/2026-11-09/research/paper_orders.json'))['data'];print(d['card_id'],d['n_items'])"`。
- 要做的事：契约 4.6 加合并卡的请求形状；客户端的卡片模型和示例跟着改；同时定条目数为 0 的合并卡不可记录（W-5）。11-26 的验收卡就是这张合并卡，这一项不能拖。

**N-4 `users/` 树的内容还没有成文的规则。**

- 证据：`types.ts` 的 `Card.my_status`、`Card.recordable`、整个 `TodayData` 都是必填，导出里没有（文档如实写了"放在以后的 `users/` 树里"）。字段怎么从三棵树的材料拼出来、`recordable.can` 何时为假、原因文字由谁写，没有任何文件定义。7.4 的 A8、A18 列了我能对上的和对不上的。
- 另一处要先定：站长持仓的比例版写到哪里。契约第 0 节和 4.4 节说"进 `users/u01/` 快照"，契约第 5 节说"产物只在电脑的内存文件系统里，不写到别处"，开发者重写的测试 12 说持仓任务"不写快照目录"。三句话不能同时成立（7.1 的 ⑥）。
- 要做的事：主控出一页映射表和一句位置裁决，再开工。

**N-5 增补 W 的小口子（6 处里的前 5 处）要在任何 W 代码之前补成文档。**

- 证据和修法见 5.2、5.3：W-1（`diagnosis_ratio` 的决策日来源）、W-2（按需重算）、W-3（`verify` 查整批完整）、W-4（比率显示时并列每格的决策日数）、W-5（空的合并卡）。
- 其中 W-1 最要紧：决策日决定 `late` 和结果可见时刻，留到实现时再定就是事后选择。
- 这一项只阻断 W 的实现和站长持仓的一次性任务，不阻断只读的网关。

---

## 3. 重要问题

### 3.1 我独立做的检查和结果

**重跑 `tests/v2/test_mobile_export.py`（我的 worktree，`6f19275`）**：43 passed，10.98 秒 [已核实]。

**变异检查**。开发者做过的 6 项是：泄露 `cap_stop` 原文、用前一天顶替、缺失报成 `ok`、关掉隐私闸、跳过写后复核、陈旧不标。我另做了 13 项，都不与它们重复：

| # | 变异 | 结果 | 抓住它的测试 |
|---|---|---|---|
| J1 | 白名单多放一个裸数字字段（`control_fees`，值是数值金丝雀）| 抓住 | `test_canary_appears_zero_times_in_any_exported_file` |
| J2 | `verify` 不查清单外多出来的文件 | 抓住 | `test_verify_catches_tamper_missing_and_extra_files` |
| J3 | 读链改走 `Chain.read()`（会以追加模式打开 `.lock`）| 抓住，但是被别的测试顺带抓住的 | `test_half_written_last_line_is_dropped_not_fatal`。`test_source_tree_is_never_written` 没有抓住：`.lock` 已存在时以追加模式打开它不改大小和修改时间 |
| J4 | 补导旧日子时把 `latest.json` 往回拨 | 抓住 | `test_same_second_generations_…_backfill_does_not_move_latest` |
| J5 | 去重失效（内容指纹含生成时刻）| 抓住 | `test_unchanged_content_is_not_republished` |
| J6 | 链校验失败仍渲染卡片 | 抓住 | `test_tampered_chain_fails_closed` |
| J7 | 否决段逐条导出 | 抓住 | `test_cards_render_from_freeze_events` |
| J8 | 开关恒开 | 抓住 | `test_disabled_by_default_…`、`test_marker_file_or_env_enables` |
| J9 | 去掉个人目录的字面拒绝 | 抓住 | `test_out_root_must_be_a_new_path` |
| J10 | 不查 `head.json`（尾部截断发现不了）| **存活** | 没有测试。代码本身是对的：我手工截掉链的最后一行，`read_chain` 报"head 超过链的长度：尾部被截断" |
| J11 | 快照文件权限从 600 放宽到 644 | **存活** | 没有测试。文档写了"目录 700，文件 600" |
| J12 | 卡片的 `view_ref.ref` 少取一位 | 抓住 | `test_cards_render_from_freeze_events` |
| J13 | `missing` 的文件允许带 `data` | **存活** | 没有调用方这样传，所以外层结构里的这道保险没有被测到 |

13 项里 10 项被抓住，3 项存活。存活的三项都是"代码现在是对的，但没有测试守着"，不是现成的缺陷。复现：`python ~/c3_scratch/judge_b1/mut.py`（只改我自己的 worktree，每项跑完用 `git checkout --` 还原），输出在 `~/c3_scratch/judge_b1/mut.out`。

**探针**（全部在临时目录的合成数据上跑，脚本 `probe.py`、`probe2.py`、`wkeys.py`，输出 `probe.out`、`probe2.out`）：结果分别写在下面各条里。

### 3.2 隐私

| 检查 | 结果 |
|---|---|
| 导出代码有没有任何路径会碰个人目录 | 没有 [已核实，读代码]。四个源文件里唯一出现个人目录的地方是 `sources.py` 的常量 `PERSONAL = ".local/share/quantmind"`，只用于拒绝。所有被读的路径都由 `Paths` 的六个字段拼出：`data_root`、`research_roots`、`log_dir`、`lake`、`out_root`、`marker`，缺省值都在 `~/projects/quantmind/data/`、`~/t030_scratch/logs/daily/`、`~/qm_app/` 下 |
| 有没有导入持仓模块 | 没有 [已核实]。导入 `mobile_export` 全部模块和 `decision_ledger.freeze` 之后，`sys.modules` 里没有 `holdings`、`quantmind.v2.api`、`exits`、`assistant`、`fastapi`、`sqlite3`、`requests`、`httpx`、`anthropic`、`openai`（`probe.py` 的 P3）。`freeze.py` 第 119、120 行有两处对 `holdings` 的导入，在函数体内，导出不调用那个函数 |
| 测试代码会不会碰个人目录 | 不会 [已核实，读代码]。测试只在 `tmp_path` 下造数据；出现个人目录字样的两处是在临时目录下拼出来、专门喂给 `check()` 看它拒不拒的路径，`check()` 在字面检查处就抛错，不触盘。测试模块挂了进程级审计钩子，每个测试结束断言没有打开、列出、创建过任何带 `.local/share/quantmind` 的路径 |
| 对真实数据导出时 | 审计钩子记到的个人目录事件为 0（2.1 节）[已核实] |
| `amounts` 字段（裁决 D3）| 没有 [已核实]。全包搜不到 `amounts`；开发者的冒烟产物和我自己的导出产物里都没有；测试有断言 |
| 推送逻辑（裁决 D2）| 没有 [已核实]。包和包装脚本里搜不到 `ntfy`、`push`、`curl`、`http`；对真实数据导出时审计钩子记到的网络连接事件为 0 [已核实]。心跳只出现在说明文件第 6 节的建议里，没有装 |
| 提交进 git 的密钥或凭证 | 没有发现。`fa0e292..6f19275` 新增的行里没有密钥、令牌、地址样式的内容 |

**金丝雀的覆盖面：够用于 B1，但有一个明确的洞。**

埋了的地方：正式日报（`equity`、`est_value`、`shares`、账户名、代码）、纸面对照（`aum`、`control_fees`）、V2 清单（路径）、研究状态（`cost_rmb`、账本路径、`cap_stop` 文字）、大脑备忘和状态、`cron.log`、分步状态文件。测试先断言每个金丝雀确实在会被读到的来源里，再断言导出的全部文件（三次导出，含陈旧和缺失两种形态）和文件名里出现 0 次。变异 J1 证明它能抓住隐私闸看不见的裸数字。

没埋的地方：**决策账本链本身**。链上的冻结条目和 `context` 是导出里唯一不走白名单的来源（I-1），偏偏这里没有金丝雀。

**裸数字只靠白名单守着，能否接受：对 B1 的三棵树可以接受，对下一阶段不可以。**

- 隐私闸 `find_violation` 只看键名和字符串，数值一律不看 [已核实，读 `privacy.py`]。一个值为 987654.32 的数，只要键名不在禁用清单里，闸不会拦。这不是缺陷，是它做不到：价位、比例、分数都是合法的裸数字。
- `judge/` 和 `ops/` 靠显式白名单（`PAPER_FIELDS` 等）。我核对过每一处取数，都是点名取字段。
- B1 的三棵树的来源里本来就没有个人数据：不读个人库，纸面账户是模拟的。最坏的后果是把纸面账户的规模数导出去，而不是个人金额。
- 下一阶段站长持仓的比例版，来源里就有真实的股数和金额。到那时"白名单漏一个字段"的后果完全不同，必须有逐字段白名单、类型检查和埋在每条路径上的数值金丝雀。

### 3.3 问题清单

**I-1 `research/` 的卡片没有走白名单，文档说走了。**

- 证据：`build.py` 第 343 行 `"detail": {k: v for k, v in it.items() if k not in common}`，第 347 行 `"context": ev.get("context") or {}`。这是黑名单加透传。
- 复现（`probe.py` 的 P1）：在合成账本里写一条冻结事件，条目带 `lot_value=987654.32`、`qty=31415926`，`context` 带 `acct_total=987654.32` 和 `owner="金丝雀账户甲"`。`Chain.append` 接受了它（账本自己的隐私闸同样看不见这些），导出后 `research/candidates.json` 状态是 `ok`，`blocked` 为空，数值金丝雀出现 3 次，文字金丝雀出现 1 次。
- 现在的实际风险低：真实主链上 `premarket` 条目透传出去的是 `composite`、`ens_pct`、`entry_high`、`entry_low`、`stop`、`weight`、`risk_flags` 等，`context` 是态势、风格、仓位上限、被排除的只数，都是不带账户的公开计划 [已核实，看了开发者的冒烟产物]。冻结那一侧提取时是点名取字段的。
- 为什么仍要改：(a) 文档第 1 节和代码头部注释都写"字段走白名单"，与实现不符；(b) 以后冻结事件加任何字段都会自动流到手机，没有人会再看一眼；(c) 研究层将来要向成员开放。
- 修法：每个段一份显式的 `detail` 和 `context` 字段清单，清单之外的丢掉并在 `ops/` 里计数；测试在链上埋数值和文字金丝雀。

**I-2 输出目录的检查能被符号链接绕过，禁写名单也比文档说的窄。**

- 复现（`probe.py` 的 P2、P5）：建一个假目录 `…/fakehome/.local/share/quantmind/personal_FAKE`（在我的临时目录里，不是真的个人目录），再建一个名字无害的符号链接指向它，把输出目录设成 `<链接>/snapshots`。`Paths.check()` 放行，导出实际写进了那个假目录。原因：字面检查在 `resolve()` 之前做，`resolve()` 之后没有再查一遍。数据源经符号链接同样放行。
- 另外：输出目录设在 `~/quarantine_20261107/projects/x`、我自己的 worktree 下、`~/t030_scratch/x`，都放行。文档说的是"拒绝写到……任何项目检出……下"。
- 实际风险低：缺省输出目录不是符号链接，要出事得有人故意这样配。但这是防呆的最后一道，值得补严。
- 修法：`resolve()` 之后对全部路径再做一次个人目录检查；禁写名单加上 `git rev-parse --show-toplevel` 能认出的任何检出，或者反过来只允许写在一个白名单前缀下（`~/qm_app/` 和显式指定的临时目录）。

**I-3 账本自己的 `verify` 不通过时，研究层的卡片照常是 `ok`。**

- 复现（`probe2.py`）：把合成账本的 `status.json` 改成 `chain.verify_ok = false`，哈希不动。导出后 `ops/health.json` 的 `ledger_freeze` 是 `failed`，但 `ledger_chain`、`research/candidates.json`、`research/paper_orders.json`、`ops/ledger.json` 都是 `ok`。
- 导出只复核 `seq`、`prev_hash`、`hash`、`head`，文档如实写了"日历复核仍靠账本自己的 `verify`"。但账本的 `verify` 还查 `late`、`backfilled` 的复核、时间不倒退、隐私闸。这些不过而哈希没坏时，手机上的卡片没有任何标记。
- 修法：`status.json` 的 `verify_ok` 为假时，`research/` 各文件至少加一个标签和原因；是否直接判 `failed` 由主控定。契约测试 10 的重写要包含这种情形（7.1 的 ④）。

**I-4 导出不跑时，没有任何一方会发现快照陈旧。** 见 7.1 的 ③ 和 7.4 的 A4。这是下一阶段的阻断项（第 2 节 N-1）。

**I-5 应到日按收盘算，每天傍晚到深夜会全部显示陈旧。** 见 7.4 的 A5。开发者的冒烟产物就是在这个时段生成的，10 个文件里 9 个 `stale`、1 个 `missing`。按现在的触发点（夜间完成后、冻结后）发布出去的快照不会落在这个时段，所以对 B1 不是问题；一旦手机端照同样的规则自己算，就会每天出现。

**I-6 `verify` 不查 `latest.json`。**

- 复现（`probe2.py`）：把 `latest.json` 的 `index_sha256` 改成 64 个 0、`generation` 改成一个不存在的代，`python -m quantmind.v2.mobile_export verify` 退出码 0，`ok = true`。
- 文档第 3 节写的哈希链是从 `latest.json` 起的。`latest.json` 是手机同步的入口，它被改或者与链接指向不一致时，`verify` 应当报错。
- 修法：`verify` 不带 `--date` 时，核对 `latest.json` 的 `index_sha256` 与 `index.json` 的实际哈希、`generation` 与链接指向的目录名。

**I-7 三处没有测试守着**（变异 J10、J11、J13，见 3.1）。另外"源目录一个字节都不改"的测试抓不住"以追加模式打开已有的 `.lock`"（J3），建议在那个测试里加审计钩子，断言源目录下没有任何文件被以写方式打开。我在探针 P4 里这样做过：一次导出里以写方式打开的 15 个路径全部在输出目录下。

**I-8 导出失败没有地方看得见。** 等不到内存（121）、单元起不来（125）、导出出错（1）时，已发布的快照不变，这是对的；但除了 `mobile_export.log`，健康摘要、手机、心跳都不会知道。内容没变而不发新一代时也不留痕迹，所以"导出跑了、没变化"和"导出没跑"在快照里分不出来。建议导出每次运行都原子地写一个很小的 `last_run.json`（时刻、退出码、是否发布），放在输出目录根下，不进哈希链。

**I-9 文字与实现不符的三处**：见 6.3 的 a、b、c。另外 `sources.py` 的注释和文档说读到半行"机会极小"，对将近 10 万字符的行来说偏乐观（6.2）。

**I-10 小事**

- `judge/calendar.json` 在数据日落后时也被标 `stale`（7.4 的 A20）。
- 文档写"目录权限 700"。实测每一代的目录和 `.tmp/` 是 700、文件是 600，但输出根目录 `snapshots/` 和 `_gen/` 是 775（`mkdir(parents=True)` 只给最末一级设了权限）[已核实]。内容仍被每一代的 700 挡住，漏的只是"有哪些日期"。建议根目录和 `_gen/` 也显式设成 700。
- `cron.log` 里不带时区的时刻按悉尼时区读。夏令时结束那一夜（2027-04-04）凌晨有一个小时是重复的，那一夜的到达时刻可能差一小时。影响只在显示。
- 测试模块在导入时挂了一个进程级审计钩子，摘不掉。全仓一起跑时，它之后的所有测试都带着这个钩子。它只在路径里有 `.local/share/quantmind` 时才记一笔，没有副作用。基线对比里两边的失败集合完全相同（第 4 节），说明它没有影响别的测试。
- 开发者那次被杀的全量测试留下了一个 `failed` 状态的单元 `qm-app-b1-full.service`。我没有动它。它不占资源，站长或主控方便时 `systemctl --user reset-failed qm-app-b1-full` 即可。

---

## 4. 基线对比结果（原始数字）

做法：从被验分支建两个 detached worktree，`wt/base` 在 `fa0e292`，`wt/b1` 在 `6f19275`。两边用同一条命令，经 `heavy_run.sh` 以 4G 上限逐个排队跑，没有并行。队列在夜间生产（`qm-daily-20261110`）结束之后才开始：我 01:38 排上队，生产 03:05:12 写 `done`，第一个任务 03:08:02 开跑，03:33:02 全部结束，早于 04:30 的 V2 增量。

命令（`<段>` 为空、`tests/v2` 或 `--ignore=tests/v2`）：

```
conda activate quantmind && cd <worktree> && python -m pytest -m 'not integration' -q -rfE --junitxml=<名字>.xml <段>
```

与开发者的命令相比只多了 `-rfE`（结尾列出失败项）和 `--junitxml`（逐条结果，用来比集合），两边相同。

### 4.1 全仓一次跑完（4G）

| | 基线 `fa0e292` | 被验 `6f19275` |
|---|---|---|
| 收集到 | 3792 项，74 项被标记排除，1 项跳过，选中 3718 | 3835 项，74 项被标记排除，1 项跳过，选中 3761 |
| 结果 | **被 OOM 杀**（`Result=oom-kill`，没有写出 rc）| **被 OOM 杀**（同）|
| 用时 | 03:08:02 到 03:10:25，CPU 2 分 15 秒 | 03:10:25 到 03:12:48 |
| 死在哪里 | `tests/v2/test_arena_data.py` 第 2 个用例，进度 40% | `tests/v2/test_arena_data.py` 第 2 个用例，进度 39% |
| 被杀之前的 F | 3 个：`test_line_a_evidence.py` 第 5 个、`test_line_a_harness.py` 第 7 个、`test_t030_gpu_research.py` 第 13 个 | 3 个，位置相同 |

**结论：全仓在 4G 下跑不完是原有问题，不是 B1 引入的。** 两边死在同一个文件的同一个用例上，它排在新测试文件（`test_mobile_export.py`）之前，新增的用例这时一个都还没有执行（只在收集阶段被导入过）。收集数相差 43，正好是新测试文件的用例数。

开发者那一次死在 `tests/v2/test_arena_engine.py`，比我的晚一个文件，属于同一处。

### 4.2 分两段跑（两边同样的分法，4G）

| 段 | 基线 `fa0e292` | 被验 `6f19275` | 差别 |
|---|---|---|---|
| `tests/v2` | **2253 passed**，54 warnings，484.16 秒，rc=0 | **2296 passed**，54 warnings，487.77 秒，rc=0 | 多 43 项，全部在 `tests.v2.test_mobile_export`，全部通过。同名用例结果不同的：0 |
| 其余（`--ignore=tests/v2`）| **3 failed，1448 passed，15 skipped**，74 deselected，44 warnings，104.73 秒，rc=1 | **3 failed，1448 passed，15 skipped**，74 deselected，44 warnings，99.80 秒，rc=1 | 用例集合相同。同名用例结果不同的：0 |
| 合计 | 3701 passed，3 failed，15 skipped | 3744 passed，3 failed，15 skipped | +43 passed |

失败集合（两边逐条相同，按 junit 的用例名比对）：

| 用例 | 原因（日志原话）| 性质 |
|---|---|---|
| `tests/test_line_a_evidence.py::test_pdf_parse_and_quote_check` | `ModuleNotFoundError: No module named 'fitz'` | `quantmind` 环境没有装 PyMuPDF |
| `tests/test_line_a_harness.py::test_document_tools_scope_and_locate` | `ModuleNotFoundError: No module named 'fitz'` | 同上 |
| `tests/test_t030_gpu_research.py::test_checkpoint_resume_and_ledger` | `RuntimeError: element 0 of tensors does not require grad and does not have a grad_fn` | torch 相关，原有 |

- 只在被验提交上失败的：**0**。只在基线上失败的：0。
- `test_t030_gpu_research` 的失败**原来就有**：基线上同一个用例以同一个错误失败。数量与任务书说的"Line A 生产测试里 3 个已知失败"相符，其中包含 t030；另外两个是不是清单上的那两个，我没有找到清单来对 [未核实]。

### 4.3 与开发者日志的一处出入

开发者的 `app-b1-full.log` 里，被杀之前有 **4 个 F**，比我多一个：`tests/test_line_a_api_analytics.py` 的第 4 个用例（`test_consensus_percentiles`）。我在两个 worktree 上的全仓运行和分段运行里它都通过，又单独各跑了两遍，四遍都是 9 passed。所以它不是 B1 引入的稳定失败；为什么在开发者那一次失败，我没有查到原因 [未核实]。那份日志在打印失败详情之前就被杀了，没有留下错误信息。建议开发者在自己的工作树里单独重跑这个文件一次。

### 4.4 原始文件

- 日志和退出码：`~/t030_scratch/logs/capped/jb1-{base,b1}-{full,v2,rest}.{log,rc}`
- 逐条结果：`~/c3_scratch/judge_b1/jb1-{base,b1}-{v2,rest}.xml`
- 队列日志：`~/c3_scratch/judge_b1/queue.log`；比对脚本 `cmp.py`

---

## 5. 预登记 W 审查

**结论：审查 B3 和裁决 D4 要求的两处都已补上，预登记是干净的。** 另有 6 处小口子（W-1 到 W-6），都不涉及已有事件，建议在写任何 W 代码之前用一次纯文档提交补齐，并记进"事后改动"。

### 5.1 提交顺序和纯净性 [已核实]

| 检查 | 结果 |
|---|---|
| `05fb2e8` 改了什么 | 只有 `docs/v2/prereg/D1_decision_ledger.md`，+185 行。提交时刻 2026-11-10 22:55:21 +1100 |
| `3f9a9e7` 改了什么 | 只有同一个文件，+67 行（W13）。22:58:59 +1100，父提交是 `05fb2e8` |
| `6f19275` 改了什么 | 8 个新文件，全在 `quantmind/v2/mobile_export/`、`scripts/v2/mobile_export.sh`、`tests/v2/test_mobile_export.py`、`docs/v2/mobile_export.md`。23:16:23 +1100 |
| 三个提交是否线性 | 是：`fa0e292 → 05fb2e8 → 3f9a9e7 → 6f19275` |
| `6f19275` 里有没有 W 代码 | 没有。`git diff --stat fa0e292 6f19275 -- quantmind/v2/decision_ledger quantmind/v2/api` 为空；`chain.py` 的 `KINDS` 仍是五种，没有 `seen`；全仓 `.py/.sh` 里搜不到 `seen_seq`、`diagnosis_ratio`、`falsify_code`、`dl-metrics-v3` |
| 其他本地分支有没有 W 代码 | 没有。所有 `refs/heads` 的 `.py` 里都搜不到 `seen_seq`、`diagnosis_ratio` |
| 链上有没有 W 事件 | 没有。主链 18 条：`freeze` 14、`score` 3、`drift` 1、`user_action` 0，没有 `seen`。`chain.jsonl` 最后修改于 11-10 11:20（悉尼），早于两个 W 提交。`decision_ledger/users/` 和 `views/` 两个目录都不存在。我只读了主链的 `kind`、`section`、`status`、时刻、条数，没有读打分数值 |
| 导出代码里与 W 有关的东西 | 只有一处：`build.py` 给 `paper_orders` 段写 `card_id = card:<D>:paper_orders`（W13.2 定的卡片编号）。这是只读侧的标签，不写链，不算 W 代码 |

一处如实记录：`05fb2e8`（W0 到 W12）比 `3f9a9e7`（W13）早 3 分 38 秒。裁决 D4 说的是"提交前补两处"，实际是先提交、再补一个提交。W13 开头自己写明了这个顺序，并写了"本节与 W0 到 W12 冲突的地方，以本节为准"。两个提交都是纯文档、都早于任何 W 代码和 W 事件，所以实质上满足 D4。代价是 W6 正文里的"笔"、W12 第 5 条的"待实测项"仍留在文件里，只读 W6 的人会读到已作废的口径。

### 5.2 W13.1：对增补 V 的 `view` 口径修订

**判定：明文、充分。** 审查 B3 第 1 点要求的五件事逐一对上了：

| B3 的要求 | W13.1 的写法 | 判定 |
|---|---|---|
| 明文修订 V1、V2、V10-C5，不能当实现细节 | 开头一句"这是对增补 V 的口径变更，不是实现细节。W12 第 5 条……那个说法作废"，下面是 V1、V2、V3/V10-B1、V10-C5、V5 五行对照表 | 满足 |
| 比例版起新的页面名，与 8780 的 `diagnosis` 分开 | 第五个页面名 `diagnosis_ratio`；`diagnosis` 仍专指 8780 发出的完整页面 | 满足 |
| 写明事件含义是"夜间任务算好并放进待发目录" | 原话写了，并写明"证明力比'准备发送'更弱：它不说明手机取过，更不说明用户看过" | 满足 |
| 报告里两类事件分开计数 | `before/after_result_visible` 只对 API 页面算，批处理事件只给条数 | 满足 |
| 批处理调 `_diagnose` 加白名单后自己调 `stamp`，不调路由函数 | "实现上的约束"第 1 条，并加了"批处理不得产生 `diagnosis` 事件" | 满足 |

我核对了它依据的代码事实：`quantmind/v2/api/holdings.py:391` 是 `return stamp("diagnosis", res["as_of"], res, res["holdings"])`，对完整页面调用，属实。`views.py:33` 的 `PAGES` 现在只有四个页面名，加第五个要改账本代码，属于 W 的实现，不在 B1 内。

两处没写到（都小）：

- **W-1 `diagnosis_ratio` 的决策日取自哪里没有写。** 增补 V2 的表给每个页面都写了决策日的来源（`diagnosis` 取响应的 `as_of`）。W13.1 加了页面名，没加这一列。决策日决定 `late` 和结果可见时刻，不能留给实现时再定。建议补一句"取比例版页面里的 `as_of`，与 `diagnosis` 相同"。
- **W-2 "夜间"和"恒早于结果可见"说得太满。** 契约第 5 节写了"持仓在桌面改动后按需重算"。白天按需重算的那一次也是批处理进程，它的事件可能晚于结果可见。W13.1 只说了"夜间一次性批处理进程"和"正常情况下恒早于"。建议改成"一次性批处理进程（夜间或按需）"，并写明按需重算的事件照常记录、照常只给条数。

### 5.3 W13.2：合并卡的分析单位

**判定：B3 第 2 点指出的漏洞（四五次点击解锁比率）已经堵上，没有发现能在事后挑结果的空间。** 逐项看：

| 项 | W13.2 的写法 | 有没有后验空间或漏洞 |
|---|---|---|
| 什么是合并卡 | 同一条冻结事件的全部条目一张卡；v1 只有 `paper_orders`；以后别的段要用，记为事后改动 | 没有。范围是封闭的 |
| 卡片编号 | `card:<D>:<段>`，不能作 `user_action` 的 `item_id` | 没有。我实测 `seen:freeze:<16 位十六进制>:card:2026-11-25:paper_orders` 10 万个随机样本过隐私闸，误拒 0 |
| 点一次写几条 | 每个条目一条；条目清单取自服务器上的冻结事件；同一把锁内全写或全不写；每条带 `batch = {id, n, i}` | 见 W-3 |
| 幂等 | 一次点击一个 32 位小写十六进制编号；批量的 `key` 是 `act:<编号>:<三位序号>` | 没有。我实测 `act:<32 位十六进制>` 和 `act:<…>:NNN` 各 10 万个，误拒 0；作为对照，22 位 URL 安全串 10 万个误拒 117 个，与 W12 第 7 条的数量级一致。`batch` 及其子键都不在禁用键里 |
| `seen_seq` | 先找条目级，没有就用卡片级；W5 第 3 条相应放宽 | 没有漏洞，但要知情：卡片级回执证明的是"合并卡显示过"，不是 30 条各自显示过。W3 的"不证明什么"已经涵盖 |
| 独立决定 | 同一用户、同一决策日、同一张卡算一个；合并卡的段一个决策日算一个 | 堵上了 B3 的漏洞。一次调仓点击只算 1 个独立决定 |
| 合并卡的取值 | 全部条目的有效 `did` 一致才取，否则"混合"，不进表、单独计数；`confidence`、过程达标同理 | 没有后验空间：有效 `did` 取截止前最后一条，截止（下一交易日收盘）之后的记录是 `late`，不参与。用户没法在看到结果之后把一张卡改成"混合"来躲开统计 |
| 合并卡的"结果有利" | 每个可评价条目取带方向的超额（买入 `ex_pool`，卖出 `−ex_pool`），等权平均；照做时大于 0 有利，不照做时小于 0 有利 | 没有后验空间：权重固定为等权，持有期固定 5 日，基准固定等权池，可评价与否由 `dl-score-v1` 决定。等权而不按委托比例加权是一个事先的取舍，写明了。单条卡是特例，与 W6 四行表一致，我逐行核对过 |
| 恰好等于 0 | 记"持平"，不进四格，单独计数 | B3 小口子第 1 条，已补 |
| 门槛 | 四格合计不少于 120 个独立决定；每格不少于 30；分布在不少于 20 个不同的决策日；信心每档不少于 30 | 三条同时要求，比 B3 建议的"二选一"更严。见 W-4 |
| 并列给三个数 | 独立决定数、动作条数、不同决策日数 | 读的人能看出聚集程度 |
| 对 P2 的影响 | 只披露、不改：P2 门槛仍按条数，读时要同时看 `n_days` | 处理得对。P2 属于已登记的 `dl-metrics-v2`，W 不该改它 |

小口子：

- **W-3 `verify` 没有规定查整批是否完整。** W13.2 要求"要么全写，要么一条不写"，但 W5 和 W13 都没有让 `verify` 检查同一个 `batch.id` 是否恰好有 `n` 条、`i` 是否从 0 到 `n−1`。链是逐行追加的，写到一半崩溃会留下半批。测试计划（W13.3 第 5 条）只测了写入时的原子性。建议 W5 加第 4 条。
- **W-4 每格不少于 30 没有配决策日数的门槛。** "不少于 20 个决策日"是对四格合计说的。某一格的 30 个可以全部来自同一天（例如某天对 10 只盘前候选都点了不照做，三天就够 30 个）。每格并列给出了决策日数，读的人看得见，所以不算漏洞；但比率一旦显示出来，页面上要同时显示每格的决策日数，这一点应写进 W6 的读法。
- **W-5 空的合并卡没有定义。** 主链上非调仓日的 `paper_orders` 段是 `ok` 且 0 条（seq 6、seq 11 都是）[已核实]。导出现在照样给出 `card_id` 和空的 `cards`。在这样的卡上点一次会写 0 条动作，等于没有记录。建议写明"条目数为 0 的合并卡不可记录、不产生回执"。
- **W-6 合并卡里出现 `risk`、`hold` 类条目时怎么算，没有写。** v1 的 `paper_orders` 只有买和卖，暂时碰不到。以后给别的段用合并卡时本来就要记事后改动，到时一并定。

### 5.4 W13.3：其余补充

| B3 列的小口子 | W13 的处理 | 判定 |
|---|---|---|
| `ex_pool` 恰好为 0 | W13.2"持平" | 已补 |
| 回执门槛在客户端，改门槛算事后改动 | W13.3 第 1 条：门槛值随 `client` 版本号记录，改门槛要升版本号并记事后改动 | 已补 |
| 走退路时 11-25 那批动作永远不进二乘二表，要站长知情 | W13.3 第 2 条，写了"之后不因为样本少而改" | 已补 |
| 主口径是在链上已有 3 条打分事件之后定的，要披露 | W13.3 第 3 条。我核对了：链上确实是 3 条 `score`、0 条 `user_action` | 已补。"核对时只读了字段名，没有读数值"这句我无法验证 |
| 审查 I11：回执要排在动作前面 | W13.3 第 4 条 | 已补 |
| 测试计划跟着加 | W13.3 第 5 条列了 8 项 | 已补 |

### 5.5 一处与预登记不一致的地方（在客户端，不在本分支）

W4 定稿的 `falsify_code` 四个取值是 `below_ma20`、`underperform_pool_20d`、`downgrade_event`、`earnings_miss`，并写了"提交之后再改取值要记为事后改动"。客户端 `D:\qm_mobile\mobile\src\contract\types.ts` 第 99 行写的是 `below_ma20`、`lag_pool_20d`、`derisk_event`、`miss_guidance`，四个里三个不同 [已核实]。现在链上没有任何 W 事件，改哪一边都还来得及，但必须在网关接受第一条动作之前统一：要么客户端改回 W4 的取值，要么在 D1 文件里记一条事后改动。见第 2 节 N-2。

---

## 6. 偏离项判定

### 6.1 开发者自报的偏离（`mobile_export.md` 第 8 节）

| # | 偏离 | 判定 | 理由和附带条件 |
|---|---|---|---|
| 1 | 目录是 `<日期>/judge/`，不是 `judge/<日期>/` | 接受 | 三棵树一次切换。网关按树判权限时要自己映射路径，写进网关任务书 |
| 2 | 不导入任何接口模块，直接读文件和主链 | 接受 | 我核对了导入图：导出进程里没有 `quantmind.v2.holdings`、`api`、`exits`、`assistant`、`fastapi`、`sqlite3`、`requests`、`httpx`（第 3 节 P3）。公开卡片从冻结事件渲染，符合增补 W9 第 3 条 |
| 3 | **包装脚本不排全局重任务锁** | 接受 | 我在真实产物上实测：峰值常驻内存 126,056 KB（约 123 MB），耗时 0.43 秒；经包装脚本起真的受限单元，从开始到结束 5 秒（其中多数是轮询间隔）[已核实]。单元上限 1G、`MemorySwapMax=0`、`OOMScoreAdjust=800`，内存紧张时先死的是它，不是生产。开跑前要求可用内存不少于 400 MB，等不到（最多 600 秒）就以 121 退出、这一轮不导出。排锁的代价更大：crontab 里 V2 各任务和重测试都用 `~/c3_scratch/heavy.lock` [已核实]，一个 4G 任务跑几十分钟，快照就晚几十分钟。附带条件：导出没跑成时，除了 `mobile_export.log` 没有任何地方看得到，下一阶段网关要能说出"上一次导出是什么时候"（见第 7 节） |
| 4 | **单元名 `qm-v2-mobile-export-<时刻>`，不是 `qmm-*`** | 接受 | 它经现有的 `run_unit.sh` 起单元，前缀写死 `qm-`；现有 V2 一次性单元都叫 `qm-v2-*`（例如 `qm-v2-dl-freeze-*`），它与这一族一致。我查了按单元名匹配的脚本：`cron_daily_shadow.sh`、`daily_auto.sh`、`build_x4_final.sh` 只认 `qm-daily-*`，不会误判 [已核实]。附带条件：常驻的网关和隧道必须用 `qmm-*`，这是架构方案定名的本意（避免对常驻服务误操作） |
| 5 | 卡片没有 `amounts` | 接受 | 裁决 D3。全包搜不到 `amounts`；测试断言任何导出文件里没有 `"amounts"` |
| 6 | `regime` 没有"各规则命中" | 接受 | 排到个股详情那一批。客户端 `TodayData.regime` 只要 `text`，不受影响 |
| 7 | 健康摘要没有"应在几点完成" | 接受 | 没有成文定义，不编是对的。产品方案 5.9 的这一列需要主控给出定义后再加 |
| 8 | `scoreboard`、`reconcile/system`、纸面明细、个股详情、复盘没做 | 接受 | 执行计划排在 11-16 及之后 |

### 6.2 任务书点名要判的另外两项

**原子发布用符号链接：接受，有一个条件。**

- 发布顺序是 写 `.tmp/` 并 fsync → 复核 → 改名进 `_gen/` → `os.replace` 换链接 → `os.replace` 换 `latest.json`。我的变异和开发者的测试都确认：复核不过时已发布内容一个字节不变（`test_failed_reexport_leaves_published_snapshot_untouched`），换链接那一刻新的一代已经完整（`test_reexport_swaps_atomically_and_keeps_old_generation`）。
- 输出目录在 WSL 的 ext4 上，符号链接和 `rename` 都是原子的 [推断，文件系统语义]。
- 条件：读的一方（网关）不能每次打开文件都经过 `<日期>` 这个链接。一次同步里先读 `latest.json`，然后一律用 `_gen/<数据日>/<代>/` 这个不变的路径取 `index.json`、清单和文件。否则换链接的瞬间可能拿到旧一代的 `index.json` 和新一代的文件。哈希对不上能发现，但会白白失败一次。
- 一个小缺口：`verify` 命令从 `index.json` 往下查，不查 `latest.json` 里的 `index_sha256` 和 `generation` 是否与链接指向的那一代一致（第 3 节 I-6）。

**读账本不加锁，遇到半行丢弃并记 `partial_tail`：接受。**

- 不走 `Chain.read()` 的理由属实：`chain.py:59` 是 `open(self.lock_path, "a+")`，以追加模式打开生产目录里的 `.lock` [已核实]。
- "读到半行的机会很小"说得偏乐观：主链单行最长约 9.8 万字符（否决段 200 多条），一次 `os.write` 写这么长的行，并发读的人是可能读到一半的 [推断]。但处理是对的：最后一行不是合法 JSON 且文件不以换行结尾 → 丢掉这一行、记 `partial_tail`、其余照常；中间行坏了或哈希对不上 → 整条链判失败，`research/` 四个文件和 `ops/ledger.json` 都是 `failed`，不渲染。`head.json` 是原子替换的，落后一条不算错，超前才算。
- 时序上不容易撞，但不是撞不上：冻结后的那次导出排在 `verify` 之后，同一个脚本里顺序执行；夜间那次导出可能与冻结并发。开发者文档第 9 节记的最近五次夜间完成时刻里有两次是 12:15 和 12:19，离 12:21、12:24 的冻结只差几分钟。
- 两个附带建议：(a) 读到半行或 `head.json` 读不了时，隔 200 毫秒重读一次再下结论，避免把一次并发读成 `failed` 发布出去；(b) "尾部被截断"这条检查没有测试（我的变异 J10 存活），补一条。

### 6.3 开发者没有列、但我认为也算偏离的

| # | 文档或方案的说法 | 实际 | 判定 |
|---|---|---|---|
| a | `mobile_export.md` 第 1 节："字段走白名单" | `judge/` 和 `ops/` 是白名单。`research/` 的卡片不是：`detail` 是冻结条目里除 10 个公共字段外的全部字段原样透传，`context` 是冻结事件的 `context` 原样透传 | 文档与代码不符，见第 3 节 I-1 |
| b | 第 1 节："拒绝写到生产数据目录、任何项目检出或个人目录下" | 只拒绝 `~/projects/` 下和四个数据源目录下。`~/quarantine_20261107/projects/`、其他位置的 worktree、`~/t030_scratch/` 都放行；经符号链接指向带 `.local/share/quantmind` 的目录也放行 | 见第 3 节 I-2 |
| c | 第 3 节："`verify` 逐级复算"，哈希链从 `latest.json` 起 | `verify` 从 `index.json` 起 | 见第 3 节 I-6 |

---

## 7. 下一阶段建议

### 7.1 契约测试 5、10、12 的重写（`mobile_export.md` 第 7 节）

**判定：方向对，可以按它验收，定稿前要改 6 处。**

| # | 重写后的内容 | 判定 | 要改的地方 |
|---|---|---|---|
| 5 | 网关不转发：(a) 进程里没有 HTTP 客户端、对外连接为 0；(b) 白名单外一律 404 且不读盘；(c) 伪造头的结果逐字节相同；(d) 8780 不监听时照常工作；8780 被手动起来时原测试作附加项 | 合理 | ① (c) 的"逐字节相同"只对读接口成立，写接口每次的 `seq` 不同，要限定为"读接口逐字节相同，写接口状态码和鉴权结果相同"。② 加一条 (e)：**快照目录不被任何静态文件服务直接暴露**，`ops/` 和以后的 `users/` 只能经网关鉴权后读。新架构下"绕过网关"的路不再是 8780，而是有人图省事让 nginx 直接把快照目录当静态目录发出去 |
| 10 | 五种情形：导出没跑、删当日产物、主链哈希对不上、健康摘要过期、持仓任务没跑成 | 合理，②③④ 导出一侧确有测试 [已核实：`test_missing_product_is_missing_and_older_data_is_not_substituted`、`test_tampered_chain_fails_closed`、`test_stale_when_data_date_is_behind`、`test_expected_day_shows_tonights_failure`] | ③ 情形 ① 要写明**谁来算"现在的应到日"**。快照里的 `expected_as_of` 是生成那一刻算的；导出一旦不跑，旧快照永远自称 `as_of == expected_as_of`、状态 `ok`。必须由网关在响应里给出按日历实时算的应到日，或由手机用 `judge/calendar.json` 自己算。客户端现在的 `deriveViewState` 只比较快照里的两个字段，没有用日历 [已核实]，照现在的代码，电脑关机三天后手机仍显示正常。④ 情形 ③ 只覆盖哈希。账本自己的 `verify` 不通过而哈希没坏时（`status.json` 里 `chain.verify_ok = false`），现在只有 `ops/health.json` 的 `ledger_freeze` 是 `failed`，`research/` 的卡片照常是 `ok`（第 3 节 I-3）。原测试"让链校验失败"的本意包含这种情况，要补上。⑤ 加第六种情形：手机收到的快照清单哈希对不上（传输损坏或被改）→ 拒收，保留上一份并标陈旧 |
| 12 | 网关和导出都不打开、不列出、不创建个人目录；只有站长持仓的一次性任务可以，它"不写快照目录、不写仓库、不产生 `diagnosis` 事件" | 合理，导出一侧确有进程内和子进程两种审计 [已核实] | ⑥ "不写快照目录"与契约第 0 节、第 4.4 节"比例版进 `users/u01/` 快照"字面冲突。要写清：持仓任务不写 `judge/`、`research/`、`ops/` 三棵共享树；比例版写到哪里（内存文件系统，还是磁盘上的 `users/u01/`）由主控先定。这同时决定 `~/qm_app/` 要不要从备份和上传清单里排除 |

审计钩子的一个固有限制要写进测试说明：CPython 不审计 `os.stat`，所以"只 `stat` 不打开"钩子看不见。导出代码里我逐个读过路径的来源，没有任何一处会拼出个人目录下的路径；网关阶段同样要靠读代码补这一块。

### 7.2 夜间脚本的触发和心跳（`mobile_export.md` 第 6 节）：安装前必须满足的条件

我只读核对了 `qm-t035/scripts/line_a/cron_daily_shadow.sh`（141 行）和 `qmv2-integration/scripts/v2/decision_ledger_daily.sh`（70 行）。文档里的行号（第 126 行的 `done`、第 130 行的 `fi`）与现文件一致；`9>&-` 两处都有；导出在失败分支之外；输出不进 `cron.log`。这四点说明是对的。

**安装前必须满足（第 7、8、9 条是建议和知情项，其余缺一不装）：**

1. **本报告的条件已关闭，站长同意，代码已按既有流程合入。** 触发行写死了 `/home/lenovo/projects/qmv2-integration/scripts/v2/mobile_export.sh`，这个检出现在是 `fa0e292`，还没有这个脚本。`cron_daily_shadow.sh` 的两行按裁决 D1 走 qm-t035 的合并流程。
2. **非交易日的心跳要先定。** 脚本在第 86 行对非交易日直接 `exit 0`，走不到心跳那一行。照现在的写法，每个周末和 A 股节假日心跳服务都会报警。两个办法选一个再装：在第 86 行的退出之前也发一次心跳（含义变成"脚本活着"）；或者只在交易日发、在心跳服务上按交易日配宽限。后者做不准 A 股节假日。我建议前者，并把含义写明。
3. **心跳的含义要先定。** 现在只在写 `done` 时发。可靠性模式打开（`on`）之后有两种情况：写 `HELD` 时不发（会报警）；写 `done` 之后第 132 到 140 行才做最后判定，判成 `partial` 或 `core_only` 时心跳已经发出去了。现在模式是 `shadow`（`reliability_mode` 文件不存在）[已核实]，暂时碰不到，但打开 `on` 之前要回来改。
4. **秘密文件就位且不外泄。** `~/.config/qmm/heartbeat_nightly.url` 由站长本人创建，目录 700、文件 600，不在任何仓库、备份和上传清单里；不贴进对话。现在这个目录不存在 [已核实]。`curl` 的地址会出现在本机进程列表里，单用户机器可以接受。只发不带正文的 GET。
5. **开关由站长打开。** `~/qm_app/` 现在不存在 [已核实]。先用 `QM_MOBILE_EXPORT_ROOT` 指到临时目录手工跑一次、`verify` 通过，再建 `~/qm_app/export.enabled`。回滚就是删掉这个文件。
6. **装完当晚验证锁没有被带走。** 导出在后台运行期间执行 `flock -n /tmp/qm_daily_shadow.lock true` 应当成功；01:30 的重试行在 `cron.log` 里不应因为导出而出现 `already running`。
7. **导出触发建议挪到脚本最后一行之后**，不放在第 130 行之后。现在的位置在 `rel_shadow` 和最后判定之前，可靠性模式打开后第一次导出会读不到当晚的 `STALE` 行。挪到末尾不影响失败夜也导出。
8. **6.2 的那一行建议把输出另写日志。** 现在的写法会把 `mobile_export … finished rc=3` 这样的行写进 `decision_ledger.log`。我查了 `v2_health.sh` 和 `v2_watchdog.sh`，它们读的是 `status.json`，不解析这个日志 [已核实]，所以不会误判；但退出码 3 会是常态（任何一个文件不是 `ok` 就是 3），混在账本日志里容易让人误读。建议 `>> mobile_export.log 2>&1 || true`。
9. **6.2 的导出是同步执行的**，最坏情况多占 20 分钟（等内存 600 秒加超时 600 秒）。这时两把冻结锁都已放掉，不挡 12:21 和 12:24 的冻结；后两次触发会因为导出的单实例锁返回 75，被 `|| true` 吞掉。可以接受，要知情。
10. **I-2 修掉**（输出目录的符号链接检查），或者在安装记录里写明输出目录不是符号链接。
11. **缺一个触发点：V2 增量之后没有导出。** 我在今晚夜间生产完成后 38 秒（悉尼 03:05:50）对真实产物做了一次只读导出：`judge/regime.json` 和 `judge/paper_summary.json` 都是 `missing`，健康摘要里 `daily_v2`、`regime`、`paper_control` 也是 `missing` [已核实]。原因是态势和纸面对照由 `daily_v2.sh` 生成，它在 04:30 和 07:30 才跑。文档只设了两个触发点（夜间完成后、账本冻结后），所以从夜间完成到 11:20 第一次冻结之间，手机上的市场态势和纸面对照一直是"缺失"，即使它们在 05:00 前后就已经生成。执行计划 5.3 的观察期指标是"悉尼 07:30 前显示正确数据日"，照现在的触发点，数据日是对的，但裁判层有两个文件是空的。要加第三个触发点：`daily_v2.sh` 结束之后（同样一行、同样默认关、同样按内容去重）。
12. 导出的 Python 是 `envs/quantmind`，冻结脚本用的是 `envs/qm-gpu`。前者能跑导出 [已核实，测试就是在它上面跑的]。以后升级其中一个环境时要记得两边都测。

### 7.3 主链 11-09 的 `brain` 段是 `missing`：核实结果和修法建议

**开发者的说法属实** [已核实，只看了文件名和修改时间，没有读备忘内容]：

- 主链 seq 13：`freeze 2026-11-09 brain missing`，原因"没有 research/daily/2026-11-09/brain_memo.json（大脑当天没有运行）"，冻结时刻北京 11-10 08:20:03。
- `data/line_a_v2/research/daily/2026-11-09/` 不存在；这个根下最后一份大脑备忘是 10-30。
- `data/line_a_v2_claude/research/daily/2026-11-09/brain_memo.json` 存在，5305 字节，修改于悉尼 11-10 02:53，比冻结早 8 个多小时。所以不是时序问题，是找错了根。
- `freeze.py:166` 的 `Sources.memo_path` 是 `self.out / "research/daily" / d / "brain_memo.json"`，`self.out` 是 `data/line_a_v2`。qm-t035 的 `claude_brain.py` 文档明说它写 `data/line_a_v2_claude/`、不写 DeepSeek 的目录。
- 冻结原因里"大脑当天没有运行"这句因此是错的：大脑运行了，只是产物在另一个根。

**同一个问题不止冻结一处** [已核实 grep]：`quantmind/v2/exits/events.py:172` 也是从 `self.out / "research/daily"` 读 `brain_memo.json`，`quantmind/v2/postmarket/review.py:71` 从同一个根读 `f7_claims.parquet`。也就是说，持仓诊断里由大脑标记触发的事件、复盘里的研究结论，自研究和大脑切到 Claude 之后也都读不到新产物。

**修法建议（不要只改 `freeze.py` 一处）：**

1. 做一个共用的"研究产物在哪个根"的解析函数：按顺序找 `line_a_v2_claude`、`line_a_v2`，先找到的算数，返回路径和根名。`freeze.py`、`exits/events.py`、`postmarket/review.py`、`mobile_export` 都用它。导出里现在已经是这个顺序（`sources.py` 的 `research_roots`）。
2. 冻结事件里记下来源的根（现有的 `source` 字段里加一项即可），这样以后能分清一条大脑标记来自哪个模型。Claude 大脑来自 U23 那条线（qm-t035 `f619f42`：DeepSeek 连不上时改用 Claude Haiku），与 DeepSeek 大脑不是同一个模型，混在同一个 `brain` 段里不标来源，以后做 P1 时没法分开。
3. 这是对 D1 第 3 节"来源"一列的改动，属于管线改动、不改打分口径，要在 D1 文件的"事后改动"里记一条，并写明从哪个决策日起生效。
4. **不要回头把 11-09 补成 `ok`。** 按现有规则，缺源的段以后可以再写 `ok`，但现在已过截止，补写出来是 `backfilled=true`，而且那天用户在任何页面上都没见过这些标记。保持 `missing`，在事后改动里说明原因即可。
5. 两个根同一天都有备忘时取哪个，要事先写明，不能留到出现时再定。
6. 改之前由主控和站长定；改动要过 Judge，因为它动的是冻结来源。

### 7.4 导出与客户端 `types.ts` 的对齐清单

对照 `D:\qm_mobile\mobile\src\contract\types.ts`（138 行）、`viewState.ts`、`fixtures/today.ok.json`（只读）。"阻断"指不解决就不该开工网关或 `users/` 树的对应部分。

| # | 项 | 导出 | 客户端 | 是否阻断下一阶段 |
|---|---|---|---|---|
| A1 | 外层九个字段 | 全有，名字和类型一致 | `Envelope<T>`、`isEnvelope` | 不阻断，已对齐 |
| A2 | 六种 `status` | 一致 | `STATUSES` | 不阻断，已对齐 |
| A3 | 陈旧的判定 | 导出写好 `stale`；内容没问题但数据日落后时两个日期不同 | `ok` 且两个日期不同时判陈旧，与导出一致 | 不阻断。但见 A4 |
| A4 | **导出不跑时谁发现陈旧** | 快照里的 `expected_as_of` 是生成时刻算的，不会自己变 | 没有用 `judge/calendar.json`，没有任何按当前时刻算应到日的代码 | **阻断网关**。7.1 的 ③。要先定由网关算还是手机算 |
| A5 | 收盘后到夜间完成前的状态 | 应到日 = 已收盘的最近交易日。北京 15:00 一过应到日就变成当天，而当天的数据要到北京 23:00 以后才到。这段时间导出的任何文件都是 `stale`（开发者的冒烟产物就是这样：北京 11-10 20:15 生成，全部标"应为 11-10，现为 11-09"）| 同一套规则搬到手机上，每个交易日傍晚到深夜都会显示陈旧 | 不阻断，但要在做 A4 时一并定：应到日是按收盘算，还是按"夜间生产应完成的时刻"算 |
| A6 | `Card.frozen_at` | 只在 `data.frozen_at`（整段一个），卡片上没有 | 每张卡一个，可空 | 不阻断。`users/` 树拼"今日"时从段上抄过来 |
| A7 | `Card.counter_count` | 没有 | 可空 | 不阻断。个股详情那一批再给 |
| A8 | `Card.my_status`、`recordable` | 没有，文档写明属于 `users/` 树 | 必填 | **是 `users/` 树的内容本身**。要先写出规则：`recordable.can` 何时为假（过截止、陈旧、链校验失败、条目数为 0）、原因文字由谁写 |
| A9 | `Card.rationale` | 可能是 `null`（冻结条目没有理由时）| `string`，不可空 | 不阻断。客户端改成可空，或导出给空串，二选一 |
| A10 | `Card.detail` | 有，透传 | 没有这个字段，会被忽略 | 不阻断。但见 I-1：透传的内容没有白名单 |
| A11 | `Section` 取值 | `premarket`、`paper_orders`、`brain`，另有 `veto` 汇总文件 | 多了 `personal_diagnosis`、`falsify_hit`，没有 `veto` | 不阻断。`veto` 只进"不需要你做的"摘要行 |
| A12 | **合并卡的编号** | `card_id = card:<D>:paper_orders`（W13.2），卡片数组里是逐条的条目 | 示例里合并卡是一张卡，`item_id = "2026-11-25:paper_orders:ALL:rebalance"`，`side_class = "rebalance"` | **阻断网关**。W13.2 明说卡片编号不能作 `user_action` 的 `item_id`。客户端的 `ActionRequest` 只有 `item_id`，没有"对整张卡记一次"的写法。要先在契约 4.6 里加合并卡的请求形状（例如带 `card_id`、不带 `item_id`），客户端示例跟着改 |
| A13 | **`falsify_code` 取值** | 不涉及导出 | 四个里三个与预登记 W4 不同（5.5 节）| **阻断网关的写接口** |
| A14 | 幂等编号的写法 | 不涉及导出 | `idem: string`，没有限定格式 | 阻断网关的写接口（小）。W4 定了 32 位小写十六进制，其他写法拒绝；客户端生成处要照做，否则约千分之一的记录会被隐私闸挡下 |
| A15 | `ActionRequest` 没有 `falsify`、`note` | 不涉及导出 | 没有这两个自由文字字段 | 不阻断。契约 4.6 里它们是可选的；客户端不提供更安全 |
| A16 | `act_deadline` | 决策日的下一个交易日收盘（11-09 的卡是 11-10 15:00），与 D1 事后改动 10 一致 | 示例里 11-25 的卡写的是 11-27 15:00，晚了一个交易日 | 不阻断，客户端示例要改。服务器给的值是对的 |
| A17 | 时刻的写法 | 微秒六位，例如 `2026-11-10T09:25:00.000000+08:00` | 示例里没有小数秒 | 不阻断。安卓 WebView 的 `Date` 能解析 [推断，未在真机上试]。装机调试时过一眼 |
| A18 | `TodayData` 整体 | 没有这个文件；材料分散在 `judge/status.json`、`judge/regime.json`、`research/*.json`、`ops/health.json` | `decision_date`、`next_trade_date`、`system{artifacts_ready_at, late, frozen_sections, total_sections, freeze_state}`、`sections`、`no_action`、`empty_reasons`、`regime{text}`、`review`、`failure{raw, runbook, last_success}` | **是 `users/` 树的内容本身**。要先写出字段映射。现成能对上的：`next_trade_date` ← `next_session`；`artifacts_ready_at` ← `updated_at`；`late` ← `arrived_after_result_visible`；`frozen_sections/total_sections` ← `ops/health` 里 `ledger_freeze.detail.n_ok/n_sections`。导出里没有的：`regime.text`（只有态势名和天数）、`review`、`failure.runbook`、`failure.last_success`（健康摘要只给了各环节的 `last_available`，夜间生产这一环没有"上一次成功是哪天"）|
| A19 | 同步层 | `latest.json → index.json → manifest.json → 文件` 的哈希链 | 还没有任何读清单、校验哈希的代码 | 是网关和同步器的内容本身。读的一方按 6.2 的条件固定在一代上 |
| A20 | `judge/calendar.json` 的状态 | 数据日落后时它也被标成 `stale` | — | 不阻断。日历本身没有"陈旧"这回事，手机不应因为它是 `stale` 就不用它 |

**阻断下一阶段的共四项：A4、A12、A13（连同 A14）、以及 A8/A18 的规则和映射要先成文。** 前三项是改文字和几行客户端代码，不需要改导出。

### 7.5 其他建议

- 下一阶段（`users/` 树、站长持仓的比例版）才是第一次有真实的个人数据进快照。到那时不能再靠"来源里本来就没有金额"：必须是逐字段的显式白名单加类型检查，测试里要有数值金丝雀埋在**每一条**会被读到的路径上，包括账本链（I-1）。
- 网关任务书里写明：读快照固定在一代上；不让任何静态服务直接发快照目录；响应里给出实时算的应到日和"上一次导出成功的时刻"。
- `~/qm_app/` 进不进备份现在就定。`judge/`、`research/`、`ops/` 是公开或运维内容；`users/` 一旦落在这个目录下，它就和 `views/` 一样要排除。
- 周六冻结的行为、打分一步的真实内存峰值，开发者如实写了"没有验证"和"没有量到"。这两件仍然是裁决 D5 的前置条件，没有因为 B1 而关闭。

---

## 8. 附：我留下的东西（只隔离不删除）

| 东西 | 位置 | 说明 |
|---|---|---|
| 临时 worktree（基线）| `~/c3_scratch/judge_b1/wt/base`，detached 在 `fa0e292` | `git worktree add --detach` 建的，没有新建分支。工作区干净。里面有测试生成的 `htmlcov/`、`.coverage`（被忽略）。登记在主仓库的 `.git/worktrees/` 下 |
| 临时 worktree（被验）| `~/c3_scratch/judge_b1/wt/b1`，detached 在 `6f19275` | 同上。变异检查每项跑完都用 `git checkout --` 还原，结束时 `git status` 为空 |
| 脚本 | `~/c3_scratch/judge_b1/*.sh`、`*.py` | `queue.sh`（重任务队列）、`cmp.py`（比对）、`mut.py`（变异）、`probe.py`、`probe2.py`、`wkeys.py`（探针）、`zw.sh`、`zw_snap.py`、`zw_run.py`（零写入）、`s01.sh` 到 `s26.sh`（只读查询）|
| 输出 | `~/c3_scratch/judge_b1/` 下的 `queue.log`、`mut.out`、`probe.out`、`probe2.out`、`zw_out.txt`、`zw_*.json`、`jb1-*.xml`、`W_committed.md`、`mobile_export.md` | 后两个是从提交里导出来读的副本 |
| 只读导出的产物 | `~/c3_scratch/judge_b1/out/snapshots/`、`out2/snapshots/` | 各一代，数据日 2026-11-10。内容是公开产物和运维状态，没有个人数据 |
| 探针的临时目录 | `~/c3_scratch/judge_b1/jb1_p1_*`、`jb1_p2_*`、`jb1_p3_*` | 合成数据。其中 `jb1_p1_*/fakehome/.local/share/quantmind/personal_FAKE/` 是我为 I-2 造的**假目录**，名字里带那串字是为了触发检查，它在我的临时目录里，与真的个人目录无关 |
| 包装脚本试跑的锁和单元日志 | `~/c3_scratch/judge_b1/locks/`、`unitlogs/` | 特意指到这里，没有写生产的锁目录 |
| `heavy_run.sh` 写的日志 | `~/t030_scratch/logs/capped/jb1-{base,b1}-{full,v2,rest}.{log,rc}` | 这是任务书指定的脚本按设计写的位置 |
| systemd 单元 | 没有留下 | `jb1-queue`（队列）、六个 `qm-jb1-*`（测试）、一个 `qm-v2-mobile-export-20261111T030612`（包装脚本试跑）都已结束。两个被 OOM 杀的 `qm-jb1-*-full` 留下的 `failed` 状态我用 `reset-failed` 清掉了，它们是我自己起的单元 |
| 没有动的 | `qm-app-b1-full.service`（开发者留下的 `failed` 单元）、`qm-u16-t054ext`、`qm-daily-*`、crontab、所有仓库和工作树 | |
| 报告 | `D:\MCS_26S2课程资料\quantmind\外援产出\QuantMind手机App_Judge_B1_20261111.md`，副本 `~/c3_scratch/J_APP_B1.md` | |

提交进 git 的密钥或凭证：**没有发现**，所以没有单列的清单。
