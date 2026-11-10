> 代录说明：本文是独立 Judge（大脑路径修复）报告原文的副本，由主控从 ~/c3_scratch/J_BRAINPATH.md 复制入库。

# Judge 验收：大脑产物路径修复（v2/ledger-brain-path @ 92e9e56）

验收时间：2026-11-11 04:27–06:57 AEDT（中间因额度中断约 2 小时）。Judge 只读被验分支，所有运行都在 `~/c3_scratch/judge_bp/` 下。

## 1. 总判定：通过

没有阻断项。合并有时点要求（第 5 节），另有 7 条不挡合并的问题（第 6 节）。

八项检查的结论：

| 项 | 结论 |
|---|---|
| 提交顺序 | 两个文档提交只动预登记文档，且在对应代码提交之前；d5deb43 上 17 个新测试失败 14 个 |
| 透明性 | 11-11 之前的决策日，新旧代码新增的 5 条记录逐条相同，missing 原因一字不差 |
| 确定性 | 25 种组合全部稳定，选择符合 17.3 |
| exits 关闭 | 真实数据上没有带 root 的事件；开关改成 True 后 2 个新测试失败 |
| drift | 改文件记 1 条且不重复；删除、变目录、不认识的 root 都不记、不报错 |
| 隐私 | 进链的只有 root 和 provider、model、effort、series；两份真实备忘通过 assert_clean |
| tests/v2 复跑 | 2315 passed，与开发者自报一致 |
| 合并时点 | 最晚安全时刻 11-12 11:20 AEDT，见第 5 节 |

没有复跑的：tests/v2 以外的那一段（开发者自报 3 failed / 1448 passed）。同一批日志目录里其他 Judge 在基线上跑出的也是 3 failed / 1448 passed，数字对得上，但我没有逐个核对失败名单。

## 2. 阻断项

无。

## 3. 透明性比对的原始结果

**主链位置**：`~/projects/quantmind/data/line_a_v2/v2/decision_ledger/`（`views.ledger_dir()` 的默认值；cron 行没有设 `QM_DECISION_LEDGER_DIR`）。验收前后 `chain.jsonl` 的 sha256 都是 `9f28f809…fe59a07d`，18 条，没有被写过。

**演练方式**：命令行不接受时间参数，所以没有走 `freeze --auto` 的命令行，而是用 `drv.py` 直接调 `freeze_auto(Chain(副本, clock=固定时刻), cal, Sources())`。输出目录和时钟都指向临时位置，不写 `status.json`。数据源读的是真实生产目录（只读）。每次运行后用 `find -newer` 查过，两个生产根下没有新文件。两边都用 conda 环境 quantmind（cron 用的是 qm-gpu 的 python，这一点与生产不同）。

### 3.1 场景 A：固定时刻 2026-11-11 08:20 北京（即今天 11:20 AEDT 那次 cron）

基线 6851bf3 和新代码 92e9e56 各跑一次，真实两个根（Claude 根里有 11-09、11-10 的备忘）。

- 前 18 行与原链逐字节相同：两边都是。
- 新增都是 5 条（seq 19–23），全部属于决策日 11-10。去掉 `code_version`、`hash`、`prev_hash` 后逐条相同：

| seq | 段 | 状态 | 条目数 | 来源 sha 前 12 位 | 两边一致 |
|---|---|---|---|---|---|
| 19 | paper_orders | ok | 0 | 3c1dcee4ff19 | 是 |
| 20 | veto | ok | 207 | 80a5202fc1d6 | 是 |
| 21 | brain | missing | 0 | 无 | 是 |
| 22 | premarket | ok | 10 | 8b039c5d24bc | 是 |
| 23 | paper_diagnosis | ok | 99 | 9ab8dc0ee012 | 是 |

- seq 21 的原因文字两边都是 `没有 research/daily/2026-11-10/brain_memo.json（大脑当天没有运行）`。
- 11-06、11-09 的 brain 段两边都返回 missing，原因与链上已有的相同，所以没有新增记录。11-09 没有被回补。
- `paper_diagnosis` 的 99 条两边相同，说明 Claude 根里 11-10 的 `review_holding` 标记没有进 B4。
- 链校验两边都通过。

### 3.2 场景 B：决策日 11-11（符合 17.5）

真实生产数据里还没有 11-11 的任何产物，所以用合成的 Claude 根：11-09、11-10 链到真实目录，11-11 放真实 11-10 备忘（只改 `as_of`）加原样的 `brain_status.json`。其余四段因为没有 11-11 数据都是 missing，与本改动无关。

| 场景 | 时刻（AEDT / 北京） | 11-11 brain 段结果 |
|---|---|---|
| B0 新代码 | 11-11 12:24 / 09:24 | 不新增任何记录（最新已收盘日还是 11-10） |
| B1 新代码首次冻结 | 11-12 11:20 / 08:20 | ok，backfilled=false，root=line_a_v2_claude，shown_to_user=false，2 条 |
| B1r 再跑一次 | 11-12 12:21 / 09:21 | already，不新增 |
| B1b 换真实 11-09 备忘 | 11-12 11:20 / 08:20 | ok，4 条（4 个标记全部进来） |
| B2 旧代码先冻结，新代码后跑 | 旧 11:20，新 12:21 / 09:21 | 先一条 missing（旧原因文字），再追加 ok，backfilled=false |
| B3 同上，新代码晚于可见时刻 | 旧 11:20，新 12:30 / 09:30 | 先一条 missing，再追加 ok，backfilled=true |
| B5 旧代码全程（对照） | 11-12 11:20 / 08:20 | missing |

所有场景下 11-06、11-09、11-10 都没有新增记录，链校验都通过。

## 4. 确定性矩阵

在临时根上直接调 `sec_brain`（`matrix.py`）。每格跑三次：原样、把 Claude 根的 mtime 改成更新并设两个环境变量、把 mtime 反过来并换工作目录。25 格三次结果全部相同。

决策日 2026-11-11：

| 主根 | Claude 根 | 新代码 | 基线 |
|---|---|---|---|
| 可用 | 可用 | 取主根，不带 root，shown=true | 相同 |
| 可用 | 没有 | 取主根 | 相同 |
| 可用 | 是目录 | 取主根 | 相同 |
| 没有 | 可用 | 取 Claude 根，shown=false，带 brain_source | missing |
| `{}` | 可用 | 取 Claude 根 | missing（as_of 是 None） |
| JSON 损坏 | 可用 | 取 Claude 根 | missing（JSONDecodeError） |
| JSON 数组 | 可用 | 取 Claude 根 | missing（AttributeError） |
| as_of 不符 | 可用 | 取 Claude 根 | missing（as_of 不符） |
| 是目录 | 可用 | 取 Claude 根 | missing（IsADirectoryError） |
| `{}` | 没有 | missing：`brain_memo 的 as_of 是 None，不是 2026-11-11` | 相同 |
| JSON 损坏 | 没有 | missing（JSONDecodeError） | 相同 |
| JSON 数组 | 没有 | missing（AttributeError） | 相同 |
| 是目录 | 没有 | missing（IsADirectoryError） | 相同 |
| `{}` | as_of 不符 | missing，报主根那份（顺序上第一个存在的） | 相同 |
| 没有 | as_of 不符 | missing：`brain_memo（line_a_v2_claude 根） 的 as_of 是 2026-11-10，不是 2026-11-11` | missing（旧文字） |
| 没有 | `{}` | missing：同上格式，as_of 是 None | missing（旧文字） |
| 没有 | JSON 损坏 | missing（JSONDecodeError） | missing（旧文字） |
| 没有 | 是目录 | missing（IsADirectoryError，原因里带 Claude 根的绝对路径） | missing（旧文字） |
| 没有 | 没有 | missing，旧文字 | 相同 |

决策日 2026-11-10（早于生效日）：只有 Claude 可用、主根 `{}`、主根损坏、主根是目录、两根都可用、两根都没有，共 6 格，新代码与基线逐字相同，Claude 根一律不看。

## 5. 合并时点和检查清单

### 5.1 时点

- **最晚安全时刻：11-12（周四）11:20 AEDT 之前**，即 11-11 决策日的首次冻结之前。建议 11:15 前合完。这样 11-11 的 brain 段第一条记录就是 ok。
- 11:20 之后、12:21 那次 cron 之前合：链上会先有一条旧代码写的 missing，再追加 ok，backfilled 仍是 false（场景 B2）。指标不受影响，但多一条原因不准确的 missing。
- 12:25 AEDT（09:25 北京）之后合：追加的 ok 是 backfilled=true，默认不进第 8 节指标（场景 B3）。
- 今天 11:20 AEDT 那次 cron 冻结的是 11-10。在它之前或之后合，写出的记录只差 `code_version`（场景 A）。
- 不要在这些时段合：decision_ledger 的 11:20、12:21、12:24；daily_v2 的 04:30、07:30（周二到周六，同样从 integration 跑）。

### 5.2 合并前检查清单

1. integration 的 HEAD 仍是 6851bf3，工作区干净；被验分支 HEAD 仍是 92e9e56。HEAD 变了就要重新比对。
2. 没有 `decision_ledger_daily`、`daily_v2`、`daily_shadow`、`qm-daily-*` 在跑。
3. 主链 `verify` 通过，记下合并前的条数和 head。
4. `grep -n '^READ_CLAUDE_BRAIN' quantmind/v2/exits/events.py` 是 `False`；`grep -n '^CLAUDE_FROM' quantmind/v2/research_root.py` 是 `"2026-11-11"`。
5. 合并后 `docs/v2/prereg/D1_decision_ledger.md` 里有事后改动 17 和 17.7。
6. 合并后在 integration 上跑 `tests/v2`，应为 2315 passed（或合并后的对应数字，零失败）。
7. 常驻进程不会自动加载新代码。复盘读 Claude 根的 `f7_claims` 要等服务重启后才生效。我没有核对是哪个进程在提供复盘页，也没有重启任何东西。

### 5.3 合并后第一次 cron 预期在主链上新增什么

- **如果在今天 11:20 AEDT 之前合**：那次 cron 新增决策日 11-10 的 5 条，即 3.1 表里的 seq 19–23，brain 是 missing、旧原因文字，`code_version` 是 integration 合并后的短哈希。11-06、11-09 不新增。退出码应为 3（brain 缺）。打分步骤照常，本改动不涉及。
- **11-12 11:20 AEDT 那次**：新增决策日 11-11 的五段。brain 段的预期取决于届时的文件：
  - Claude 根有 `as_of=2026-11-11` 的备忘、主根没有可用备忘：ok，`source.root="line_a_v2_claude"`，`shown_to_user=false`，backfilled=false，`context.brain_source` 是 root 加四个字段。
  - 主根有可用备忘（DeepSeek 恢复）：ok，不带 root，与改动前的格式相同。
  - 两边都没有：missing，旧原因文字。
- 前两晚 Claude 备忘的落盘时刻是 02:53 和 03:05 AEDT，都早于 11:20。

## 6. 其他问题（都不挡合并）

1. **任务书里"11-10 真实数据 scan 的 brain 来源是 missing"只在窄窗口成立。** 窗口取 [11-09, 11-10] 或 [11-10, 11-10] 时来源是 `missing: 窗口内的运行日没有 Agent 大脑备忘`，brain 事件 0 条。窗口取 [10-20, 11-10] 时来源是 `ok`，有 2 条 brain 事件，日期是 10-23 和 10-30，来自主根的旧备忘。三种窗口下带 root 的事件都是 0。这是原有行为，不是缺陷，但读 B4 的事件来源时不能把 `ok` 理解成"读到了 Haiku 标记"。
2. **回滚有风险。** 链上一旦有带 root 的记录，再退回旧代码时，旧代码会到主根找同名文件比对。主根没有这个文件时不记（场景 D5 验证过）；主根如果有内容不同的备忘，会记一条假的 drift。合并后要回滚，先看链上有没有带 root 的记录。
3. **手机导出的根顺序与账本相反**（先 Claude 根）。17.6 已登记，主控说由后端另行对齐。只在两个根同一天都有备忘时有差别。
4. **原因文字的小毛病。** `brain_memo（line_a_v2_claude 根） 的 as_of…` 中间多一个空格。Claude 根的路径是目录时，原因里会带绝对路径写进链；主根是目录时旧代码也这样。
5. **d5deb43 上 17 个新测试有 3 个是通过的**：`test_brain_missing_in_both_roots_keeps_old_reason`、`test_drift_unknown_root_is_skipped`、`test_old_fixture_memo_without_as_of_still_read_from_primary`。它们钉的是不变的行为，通过是合理的。提交说明写"fails before the fix"不够精确。
6. **`report` 还不按 `brain_source` 分列**（17.4 已登记）。在读 P1 的 brain 一格之前要补。
7. **提交时间戳** d5deb43 和 7c2a39a 都是 03:49:08。先后顺序我按祖先关系认定：1e8bb4f → d5deb43 → 7c2a39a → 98b3252 → 92e9e56，线性。

### 变异检查（Judge 自己做的，只改 `wt/new`，每次改完已还原）

| 变异 | 结果 |
|---|---|
| `READ_CLAUDE_BRAIN = True` | 2 failed：`test_claude_root_brain_memo_is_not_read_by_default`、`test_claude_root_does_not_change_diagnosis_inputs_by_default` |
| `CLAUDE_FROM = "2026-11-09"` | 5 failed |
| 两根顺序反过来 | 5 failed，含 `test_brain_both_roots_primary_wins_and_is_unchanged` |

开关关闭时 freeze 和 postmarket 仍读 Claude 根：`sec_brain("2026-11-11")` 在合成 Claude 根上返回 ok、root=line_a_v2_claude；`default_f7("2026-11-11")` 在只有 Claude 根有文件的临时根上返回 485 行、`attrs={'root': 'line_a_v2_claude'}`，`default_f7("2026-11-10")` 返回 None。

### drift 原始结果（在 B1 的副本上，时刻 11-12 08:30 北京）

| 情况 | 结果 |
|---|---|
| 改 Claude 根的备忘 | 追加 1 条 drift（old af4f16fee83c → new 32c8913ecd60）；再跑一次不重复 |
| 删掉 | 不新增，不报错 |
| 变成目录 | 不新增，不报错 |
| root 名字不认识 | 不新增，不误报 |

### 隐私

- `brain_status.json` 有 20 个键（含 `daily_cap_usd`、`day_spent_usd`、`ledger`、`usage_a0` 等）。进链的 `brain_source` 只有 `root`、`provider`、`model`、`effort`、`series`。在整条记录的 JSON 里搜 `usd`、`cap`、`spent`、`ledger`、`/home`、`usage`、`bucket`、`wall_s`、`temporary_until`，都没有。
- 真实 11-09、11-10 两份备忘各自冻结成功，链校验（含 assert_clean）通过。
- 手机导出 `section_doc` 把 `context` 原样透传，导出前的闸 `gate()` 用的是同一个 `find_violation`。新增内容是根名、模型名和一句说明，可以接受。
- 提交进 git 的密钥：在 6851bf3..92e9e56 的 diff 里按常见模式搜过，没有发现。

### 验收过程中的事

- 全局重任务锁上同时有另一个 Judge（judge_b2）在跑 tests/v2。我自己误排了一个重复的 d5 任务，已经只杀掉我自己的那个进程，没有碰别人的。
- 三个临时 worktree 还留着：`~/c3_scratch/judge_bp/wt/{new,base,d5}`，都干净。不需要复现时可以用 `git -C ~/projects/qmv2-brainpath worktree remove <路径>` 删除。
- qmv2-brainpath 和 qmv2-integration 的 HEAD 和工作区都没有变化。

### 复现命令

脚本都在 `~/c3_scratch/judge_bp/`：

- 提交顺序和 d5：`s1.sh`；日志 `~/t030_scratch/logs/capped/jbp-d5-new.log`
- 透明性：`a1.sh`（场景 A），`python cmp.py A_base A_new`；`b1.sh`（场景 B 和 drift）
- 确定性：`m1.sh`，结果 `matrix_new.json`、`matrix_base.json`
- exits：`ex.py`、`ex2.py`（在 `wt/new` 下，`PYTHONPATH=.`）
- 变异：`t2.sh`、`t3.sh`；日志 `jbp-mut-switch.log`、`jbp-mut-from.log`、`jbp-mut-order.log`
- tests/v2 全量：日志 `jbp-new-v2.log`
