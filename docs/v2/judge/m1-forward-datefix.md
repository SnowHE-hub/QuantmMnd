> 代录说明：本文是独立 Judge（m1 forward 测试时钟修复）报告原文的副本，由主控从 ~/c3_scratch/J_M1FIX.md 复制入库。

# J_M1FIX：M1 F3 测试日期修复 独立验收

- 对象：`~/projects/qmv2-m1fix`，分支 `v2/m1-forward-datefix`，提交 `4a733a6`，基于 `8e27022`
- 验收时间：2026-11-14（AEDT），Judge 工作目录 `~/c3_scratch/judge_m1fix/`
- **结论：通过。**
- **另有一处同类隐患必须马上另修（不属于本提交）：`test_llm_providers.py` 和 `test_u19_agent_hardening.py` 共 15 个测试将在 UTC 2026-11-15 00:00（北京 11-15 08:00，本机 AEDT 11-15 11:00）开始失败，12-01 起再多 2 个。详见第 6 项。**

## 1. 改动范围

`git diff 8e27022 4a733a6 --stat`：只有 `tests/v2/test_m1_forward.py`，+65 −9。

原 4 个 F3 测试逐行核对，断言没有改：

| 测试 | 改动 |
|---|---|
| `test_f3_record_never_overwrites_and_check_is_clean` | 加 `no_wall_clock` 参数；两处 `F.record(root)` 加 `now=F3_NOW`（其中一处在 assert 行内，断言内容没变） |
| `test_f3_alerts_on_change_and_missing` | 加 `no_wall_clock` 参数；`F.record(root)` 加 `now=F3_NOW` |
| `test_f3_alerts_when_recorded_after_due_or_no_run` | 加 `no_wall_clock` 参数；删掉函数内的 `from datetime import ...`（挪到文件顶部） |
| `test_f3_never_touches_prices_or_labels` | 加 `no_wall_clock` 参数；`F.record(root)` 加 `now=F3_NOW` |

新增：`CST`、`F3_NOW`、`no_wall_clock` 夹具、`test_f3_late_depends_only_on_record_time`（7 个参数）、`test_f3_record_reads_wall_clock_when_now_not_given`。

## 2. 根因独立复现

用 `git archive` 导出 `8e27022` 到 `x_8e27022/`，跑 `dates.sh ... tests/v2/test_m1_forward.py -k f3`：

| 假时钟 | 8e27022 | 4a733a6 |
|---|---|---|
| 2026-11-08 10:00 | 5 passed | 13 passed |
| 2026-11-11 23:30 | 5 passed | 13 passed |
| 2026-11-12 00:30 | **1 failed**（`test_f3_alerts_on_change_and_missing`） | 13 passed |
| 11-14、11-15、11-16、11-21、12-31、2027-06-01 | 各 1 failed（同一个测试） | 各 13 passed |

真实时钟下 `8e27022` 也是 `assert (5 == 6)`。结果在 11-11 和 11-12 之间翻转，和开发者的根因判断一致：`f3_manifest.py:62` 读系统时钟，第 74 行拿它和 10-14 的到期日 11-11 比。

另外用 4 个时区（UTC、Asia/Shanghai、America/Los_Angeles、Pacific/Kiritimati）跑了修复后的整个文件，都是 56 passed。

## 3. 守卫变异

在 `4a733a6` 的副本上逐个去掉一处 `now=`，每个变异在真实时钟、假时钟 2026-11-08、假时钟 2027-03-01 下各跑一次：

| 变异 | 去掉的位置 | 结果（三个日期一致） |
|---|---|---|
| m1 | 412 行 `w = F.record(root, now=F3_NOW)` | 1 failed，`Failed: F3 测试必须显式传 now` |
| m2 | 419 行 assert 里的 `now=F3_NOW` | 1 failed，同上 |
| m3 | 425 行（原失败的测试） | 1 failed，同上 |
| m4 | 441 行 `now=datetime(2026, 12, 31, ...)` | 1 failed，同上 |
| m5 | 459 行参数化测试的 `now=` | 7 failed，同上 |
| m6 | 494 行 `test_f3_never_touches...` | 1 failed，同上 |
| m7（对照） | 同时去掉守卫和 425 行的 `now=` | 11-08 下 13 passed，真实时钟和 2027-03-01 下 1 failed |

6 个变异全部被杀。m7 说明在到期日之前，只有守卫能拦住漏传 `now`。

守卫的两个小缺口，不影响结论：
- `no_wall_clock` 不是 autouse。以后新加 F3 测试如果忘了写这个参数，就没有保护。
- `test_f3_never_touches_prices_or_labels` 中途调了 `monkeypatch.undo()`，守卫也一起撤了。之后只调 `F.check`（不读时钟），目前没问题。

## 4. 到期日核对

测试的合成日历 `CAL = bdate_range("2026-09-01", "2028-12-29")`，609 天，全是周一到周五，没有缺日。我不调 `E.due` / `forward_grid`，用标准库按工作日数了一遍，再和 `E.due` 对：

| as_of | 20 日到期（手数） | `E.due` |
|---|---|---|
| 2026-10-14 | 2026-11-11 | 一致 |
| 2026-10-21 | 2026-11-18 | 一致 |
| 2026-10-28 | 2026-11-25 | 一致 |
| 2026-11-04 | 2026-12-02 | 一致 |
| 2026-11-11 | 2026-12-09 | 一致 |
| 2026-11-18 | 2026-12-16 | 一致 |

参数化测试的 7 组期望值逐个对过，都对：11-08 和 11-11 无晚留档；11-12、11-14、11-16 只有 10-14；11-22 是 10-14 和 10-21（10-28 的到期日 11-25 还没到）；12-31 是全部 6 个。

## 5. "不改生产代码"是否正确

正确。

- `record()` 的 `before_label_due` 记的是"这条留档是不是在标签到期之前真的写下的"。生产入口 `scripts/v2/f3_manifest.py` 由 `daily_v2.sh:279` 调用，不传 `now`，用真实时钟，这正是它要的：到期之后才补的留档必须被标成"晚"，否则 F3 防的"看过标签再重跑分数"就没有证据了。
- 出问题的是测试：合成数据的日期写死，留档时刻却跟着系统时钟走，测试隐含了"现在早于 2026-11-11"这个前提。
- 如果改生产代码，例如让 `now` 从数据末日推出来，事后补的留档会被标成"按时"，告警就失效了。
- `record()` 本来就有 `now` 参数，测试注入不需要动生产代码。
- 新增的 `test_f3_record_reads_wall_clock_when_now_not_given` 把"不传 now 就读时钟、到期后标晚"固定了下来，生产行为有了测试。

顺带看到的两点，不属于本次修复，供主控决定要不要立项：
- `record()` 用机器本地时区的日期（本机是 AEDT，比北京早 3 小时）和到期日比。在本机上偏保守：到期日当天北京 21:00 之后留档会被标晚。如果机器换成比北京晚的时区（例如 UTC），到期日次日北京 08:00 之前的留档会被算作按时。
- 到期日当天留档算"到期之前"（`<=`），而标签在当天收盘后就到期。这是原有行为，新测试把它固定了。

## 6. 同类隐患扫描

### 6.1 动态：假时钟全量

开跑前每次都查过：`qm-daily-*`、`qm-v2-daily*`、`qm-v2-dl-*` 单元和 `daily_shadow`、`daily_v2`、`decision_ledger_daily` 进程都没在跑。U16 没碰。全部走 `heavy_run.sh` 4G。

开发者的插件 `qm_fakeclock.py` 跑不了全量：换掉 `datetime.date` 之后，`pydantic.v1` 导入时报 metaclass conflict，8 个测试文件收集失败。我在自己的副本 `plug2/` 里加了预导入（pydantic、fastapi 等），之后 2323 个全部收集到。开发者的"9 个日期"只覆盖了 F3 这一个文件。

| 假时钟 | 结果 |
|---|---|
| 2026-12-31 10:00 | **17 failed**，2299 passed，7 skipped |
| 2027-03-01 10:00 | **17 failed**，2299 passed，7 skipped（同样的 17 个） |

17 个失败都不在 F3，全部是同一个原因：

**LLM 预算窗口（必须另修，紧急）**

- 机制：测试给 `ProviderBudget` 注入了 `today=lambda: "2026-11-01"`，但账本行的 `utc` 时间戳在 `quantmind/line_a/harness/llm.py:378/745/753/1048` 用 `datetime.now(UTC)` 写，没有注入口。`claude_spent()`（635 行）只累计 `utc` 日期落在窗口内的行。测试的 `_cfg()` 直接读仓库的 `configs/v2/llm_budget.yaml`，其中 `claude` 桶窗口到 **2026-11-14**，`claude_agent_eval` 桶到 **2026-11-30**。真实 UTC 日期一出窗口，`claude_spent()` 就是 0。
- 我用假时钟在这两个文件上找了翻转点：

| 假时钟（本机 AEDT） | 对应 UTC | 结果 |
|---|---|---|
| 2026-11-14 10:00 | 11-13 23:00 | 250 passed |
| 2026-11-15 10:30 | 11-14 23:30 | 250 passed |
| 2026-11-15 11:30 | 11-15 00:30 | **15 failed** |
| 2026-12-01 10:00 | 11-30 23:00 | 15 failed |
| 2026-12-01 12:00 | 12-01 01:00 | **17 failed** |

- 从 UTC 11-15 00:00 起失败的 15 个：
  - `test_llm_providers.py`：`test_spend_accumulates_from_ledger`、`test_n1_three_threads_at_budget_edge_at_most_one_passes_20_rounds[claude]`、`test_n1_three_processes_at_budget_edge_at_most_one_passes_10_rounds[claude]`、`test_n1_settled_call_counts_actual_not_worst`、`test_n1_reservation_counts_until_settled_and_release_rules`、`test_u16_n1_missing_usage_settles_at_worst_not_zero`（7 个 claude 参数）、`test_u16_n1_non_json_200_claude_settles_at_worst`
  - `test_u19_agent_hardening.py`：`test_b4_golden_request_bytes_identical_to_a94de23`、`test_b2_cache_hit_outside_window_replays_without_spend[claude-...]`
- 从 UTC 12-01 00:00 起再多 2 个：`test_g0_buckets_are_separate_ledgers`、`test_b2_cache_hit_outside_window_replays_without_spend[claude_agent_eval-...]`
- 这些失败在 `8e27022` 上同样存在（两个文件本提交没动），不是本次修复引入的。
- 修法建议（由开发者定）：测试的 `_cfg()` 把窗口改成测试自己的固定值，并给账本时间戳加注入口；或者只在测试里把窗口设成包住真实日期。注意续期 yaml 窗口只能把失败往后推，不算修好。

### 6.2 动态扫描没覆盖到的

假时钟只在 pytest 进程内生效。测试起的子进程（bash 脚本里的 `date`、子进程里的 python）读的还是真实时钟。涉及 14 个测试文件。静态看过：

| 位置 | 时间来源 | 判断 |
|---|---|---|
| `test_v2_watchdog.py`（169 个测试） | PATH 里放了假 `date`，`FAKE_NOW` 固定 | 已注入，风险低 |
| `test_regime_v4_daily_script.py`、`test_daily_v2_scripts.py` | `QM_NOW_BJ`、`QM_RUN_TS` | 已注入，风险低 |
| `v2_health.sh:80` 心跳年龄（watchdog 测试截取这一段） | `date +%s` 减心跳值 | 测试用的是假 `date`，风险低 |
| `decision_ledger_daily.sh`、`mobile_export.sh` 的 `TS=$(date ...)` | 只用作文件名和日志 | 不影响判断，风险低 |
| `test_decision_ledger.py:1586` 子进程里的 `bdate_range('2026-10-01','2027-04-30')` | 日历写死到 2027-04-30，`write_status` 在子进程里读真实时钟 | **没验证**，2027-04 之后可能有问题，建议另查 |

### 6.3 静态：被测代码里读时钟、会影响判断的地方

`quantmind/v2` 和 `scripts/v2` 共 41 个文件读系统时钟，大多数只是写时间戳或计时。会进入判断逻辑的：

| 位置 | 用途 | 测试是否注入 | 风险 |
|---|---|---|---|
| `line_a/harness/llm.py:378/745/753/1048` | 账本 `utc`，决定计不计入窗口 | **没有** | **高，见 6.1** |
| `v2/forward/f3_manifest.py:62` | 留档时刻 | 本提交已全部注入 | 已解决 |
| `v2/api/premarket.py:84` | 拒绝晚于今天的日期 | 没注入；测试用 2099-01-02 当"未来" | 低（2099 年前不会翻） |
| `v2/holdings/refdata.py:144` | `today` 缺省读 `date.today()` | 测试用 `REF_TODAY=2026-10-23` | 低；两次全量下相关测试都过 |
| `v2/postmarket/cache.py:102` | 缓存键含 `date.today()` | 没注入 | 低；只在跨午夜那一刻可能偶发 |
| `v2/assistant/engine.py:94` | 按北京日期记额度 | 没注入 | 低；同上，跨北京午夜偶发 |
| `v2/pillars/ann_refresh.py:260`、`v2/regime_v4/ext_data.py:109` | "今天" | 有 `clock` / 参数注入口 | 低 |
| `tests/v2/test_decision_ledger.py:1544`、`test_decision_views.py:581` | 测试自己用 `datetime.now(CST)` 造相对时间 | 相对值，不和写死日期比 | 低；两次全量都过 |
| `tests/v2/test_llm_providers.py:687` | 断言缺省 `today_bj` 等于当前北京日期 | 两边各读一次时钟 | 低；跨午夜那一瞬间偶发 |

### 6.4 哪些要另修

1. **必须马上修**：LLM 预算窗口那 15+2 个测试（6.1）。不修的话，UTC 11-15 起 tests/v2 全量会红，所有后续验收都会被它挡住。
2. **建议查**：`test_decision_ledger.py::test_status_writers_do_not_collide` 的日历写死到 2027-04-30（6.2）。
3. **可选**：`no_wall_clock` 改成对 F3 测试 autouse；`f3_manifest.record` 的时区（第 5 项）。
4. 其余列为低风险，不需要动。

动态扫描只覆盖了 2026-12-31 和 2027-03-01 两个日期，加 LLM 两个文件的 6 个日期。更远的日期（例如 2027-05 之后、2029 年合成日历结束之后）没有跑。

## 7. 全量重跑

在 `x_4a733a6/`（`git archive` 导出）上，真实时钟，`heavy_run` 4G：

`2316 passed, 7 skipped, 54 warnings in 461.03s`，rc=0。

7 个跳过都在 `test_datatools_versions.py`，原因是导出目录不是 git 仓库，取不到 `ab81865` 的旧文件。我另做了一个 `git clone --shared` 的副本（`clone/`，不改原仓库），在里面跑这个文件加 `test_m1_forward.py`：77 passed，无跳过。合起来和开发者的 2323 passed 对得上。

跑全量时设了 `QM_V2_HOLDINGS_DB` 和 `QM_DECISION_LEDGER_DIR` 指向我自己的 `guard/` 目录，跑完目录是空的，没有测试去碰缺省的个人库路径。

## 规矩遵守情况

- 工作树只读：验收后 `git status` 干净，HEAD 仍是 `4a733a6`。没有提交、push、合并、stash（`git stash list` 里原有 1 条，不是我建的）。
- 没有打开、列出或创建 `~/.local/share/quantmind/personal/`。
- 没读 U16 的结果和日志、holdout8、`llm_external/ledger/`、真实 `forward_f3` 留档。
- 没动生产单元和 crontab，没下载任何包。
- 读过开发者的测试日志 `~/t030_scratch/logs/capped/m1fix.log` 的最后一行（用时和通过数）。

## 文件

- 报告：`/home/lenovo/c3_scratch/J_M1FIX.md`
- Judge 目录：`/home/lenovo/c3_scratch/judge_m1fix/`（`x_8e27022/`、`x_4a733a6/`、`clone/`、`mut_m1`～`mut_m7`、`plug2/qm_fakeclock.py`、`run_one.sh`、`precheck.sh`）
- 全量日志：`/home/lenovo/t030_scratch/logs/capped/jm1fix-real.log`、`jm1fix-d1231b.log`、`jm1fix-d0301b.log`（`jm1fix-d1231.log`、`jm1fix-d0301.log` 是插件收集失败的那次）
