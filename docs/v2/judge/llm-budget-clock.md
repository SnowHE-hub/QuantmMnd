> 代录说明：本文是独立 Judge（LLM 预算测试时钟修复）报告原文的副本，由主控从 ~/c3_scratch/J_LLMCLOCK.md 复制入库。

# J_LLMCLOCK：LLM 预算测试固定时钟 独立验收

- 对象：`/home/lenovo/projects/qmv2-llmclock`，分支 `v2/llm-budget-clock`，提交 `fda3ae4`，基于 `ba6efce`
- 验收时间：2026-11-14 15:30～16:30 AEDT（UTC 11-14 04:30～05:30），Judge 工作目录 `~/c3_scratch/judge_llmclock/`
- **结论：有条件。**
- 修复本身成立，可以现在合并（UTC 11-15 00:00 之前必须合进去，否则全量变红）。
- 条件有两条，都不要求在这次提交里做，但要在下一次改动里补上：
  1. **续期 yaml 窗口之前必须先解耦。** 我模拟了一次正常续期（只改 `llm_budget.yaml` 的两个窗口），5 个文件里 50 个测试失败。`claude` 桶的窗口今天（11-14）到期，续期就在眼前。
  2. **补一个缺省 `today` / `today_bj` 的跨日测试。** 夹具把时钟固定在 UTC 和北京同一天，原来偶尔能发现的"缺省 today 的 UTC 和北京搞反"现在永远发现不了（第 3 项）。

## 1. diff 范围

`git diff ba6efce fda3ae4 --numstat`：

| 文件 | + | − |
|---|---|---|
| `tests/v2/conftest.py` | 30 | 0 |
| `tests/v2/test_llm_providers.py` | 24 | 0 |
| `tests/v2/test_u19_agent_hardening.py` | 19 | 0 |

合计 +73 −0，纯新增。原有测试一行没动，断言自然没改。`llm.py` 和 `llm_budget.yaml` 没有出现在 diff 里。

新增内容：`conftest.py` 的 `LLM_CLOCK_DEFAULT` 和 `llm_clock` 夹具；两个测试文件各一行 `pytestmark`；两个窗口边界测试 `test_ledger_utc_is_llm_clock_and_spend_counts_by_row_date`、`test_g0_agent_bucket_spend_counts_by_row_utc_date`。

## 2. 翻转点前后复跑

用 `git archive` 导出两个提交，跑 `test_llm_providers.py` 加 `test_u19_agent_hardening.py`。假时钟插件用我上次自己改的那份（和开发者的 `plug3` 只差引号和报头）。

| 时钟（UTC） | `ba6efce` | `fda3ae4` |
|---|---|---|
| 真实时钟（11-14 04:34） | 250 passed | 252 passed |
| 11-14 23:30 | 250 passed | 252 passed |
| 11-15 00:30 | **15 failed** | 252 passed |
| 11-30 23:30 | 15 failed | 252 passed |
| 12-01 00:30 | **17 failed** | 252 passed |
| 2027-02-28 23:00 | 17 failed | 252 passed |
| 11-09 02:00（北京周一 10:00，高峰） | 250 passed | 252 passed |
| 11-09 20:30（北京 11-10 04:30，跨日） | 250 passed | 252 passed |

两个翻转点（11-15、12-01）在未修复的提交上都复现了，修复后都不翻。

`tests/v2` 全量（`fda3ae4` 导出，`heavy_run` 4G，开跑前查过生产任务没在跑）：

| 时钟 | 结果 |
|---|---|
| 真实时钟 | 2318 passed，7 skipped |
| UTC 11-15 00:30 | 2318 passed，7 skipped |
| 2027-03-01 10:00 AEDT | 2318 passed，7 skipped |

7 个跳过都在 `test_datatools_versions.py`，原因和上次一样：导出目录不是 git 仓库。2318 + 7 = 2325，和开发者的数对得上。开发者报的五种时钟我全量只跑了这三种，另两种只在两个 LLM 文件上跑过。

## 3. 夹具会不会掩盖真实缺陷

夹具把 `llm.py` 模块里的名字 `datetime` 换成一个子类，`now()` 返回固定时刻 2026-11-02 04:00 UTC（北京周一 12:00）。`llm.py` 用到 `datetime` 的地方一共 8 处：`is_peak` 缺省、缺省 `today`、缺省 `today_bj`、4 处账本时间戳、1 处 `strptime`。没有 `isinstance(x, datetime)`，换类不会改变判断。

| 关注点 | 结论 | 依据 |
|---|---|---|
| `is_peak` | **不掩盖** | 把固定时刻改到北京周一 10:00（高峰），除了两个写死时间戳的新测试，其余 250 个照过。未修复的提交在假时钟高峰时段也是 250 passed。这两个文件里没有测试依赖缺省的高峰判断；要测高峰的地方都自己打了 `is_peak` 补丁。高峰逻辑本身在 `tests/test_line_a_harness.py` 用注入的 `now` 测。 |
| 缺省 `today` / `today_bj` | **有掩盖** | 见下 |
| 账本时间戳写错时区 | 不掩盖，反而更严 | 把 reserve 行的时间戳改成北京时区，新测试失败 |
| 窗口判断 | 不掩盖，反而更严 | 去掉窗口过滤、把 `<= end` 改成 `< end`，新测试都失败 |
| 子进程 | 不掩盖 | 三进程并发测试用 `fork`，子进程继承了换过的模块；2027 假时钟下通过 |

**缺省 `today` / `today_bj` 的掩盖（已用变异证实）：**

- 变异：把 `llm.py:514` 的 `UTC` 和 `516` 的 `BJ` 对调（缺省 today 用北京日期，缺省 today_bj 用 UTC 日期）。
- 未修复的 `ba6efce`：假时钟在 UTC 20:30（北京次日 04:30）时，`test_n3_glm_expiry_uses_beijing_date` 失败，能发现。真实时钟下每天 UTC 16:00～24:00 这 8 小时能发现。
- 修复后的 `fda3ae4`：任何时钟下都是 252 passed，发现不了。原因是夹具特意选了"UTC 与北京同一天"的时刻，`test_llm_providers.py:711` 的断言两边读的又是同一个固定时钟。
- 影响不大：原来的发现能力本来就看运气。但这是真实的退步，补起来只要一个测试。
- 我验证过的补法（在我的副本里加，原仓库没动）：

```python
def test_default_today_is_utc_and_today_bj_is_beijing(llm_clock):
    llm_clock("2026-11-02T20:00:00+00:00")       # UTC 11-02，北京 11-03
    g = hl.ProviderBudget(cfg, ledger_dir=Path("/nonexistent-ledger-dir"))
    assert g.today() == "2026-11-02" and g.today_bj() == "2026-11-03"
```

  正常代码下通过，对调变异下失败。

另一个小缺口：release 行的时间戳（`llm.py:753`）没有测试断言，写错时区不会被发现。修复前也一样，不算退步。

## 4. 没加夹具的 4 个文件为什么不受影响

| 文件 | 怎么用 `ProviderBudget` | 为什么不受影响 |
|---|---|---|
| `test_u21_semantic_review.py` | 注入 `today="2026-12-01"`，只断言被窗口拒绝 | 不写账本，不读已用额度 |
| `test_u21b_isolated.py` | 只对源码做正则检查 | 不运行预算逻辑 |
| `test_u22_e1.py` | 注入 `today`；一处不注入的只算价格 | 断言不读 `claude_spent()`；自己的已用额度 `spent_u22` 不按日期过滤 |
| `test_t054_ext.py` | 子类注入 `today` 和 `today_bj` | 放行或拒绝只看注入的 today |

这 4 个文件在我上次的 2026-12-31、2027-03-01 全量和这次的全量里都通过。

**但 `test_t054_ext.py` 有一处断言会悄悄变空：** `test_b2_runner_outside_window_replays_hits_and_stops_on_first_miss_without_sending` 的 claude 臂最后一句 `assert used(arm) == pytest.approx(used_before)`。`used` 调的是 `claude_spent()`。真实 UTC 日期出窗口之后，两边都是 0，断言恒真，"窗口外回放不写花费"这一条对 claude 臂就不再有检验力。测试不会红，所以全量看不出来。建议解耦时给这个文件也加上 `llm_clock`。

## 5. 变异

每个变异在副本上做，跑两个 LLM 文件。

| 变异 | 改动 | 真实时钟 | 假时钟 2027-03-01 |
|---|---|---|---|
| T1 | 去掉 `test_llm_providers.py` 的 `pytestmark` | 252 passed | **13 failed** |
| T2 | 去掉 `test_u19_agent_hardening.py` 的 `pytestmark` | 252 passed | **4 failed** |
| T3 | `LLM_CLOCK_DEFAULT` 改到 11-20（出 claude 窗口） | **17 failed** | — |
| T4 | 夹具里去掉 `monkeypatch.setattr`（夹具失效） | **2 failed**（两个新测试） | **19 failed** |
| P1 | `llm.py` `claude_spent` 去掉窗口过滤 | **3 failed** | — |
| P2 | `llm.py` `<= end` 改成 `< end` | **2 failed** | — |
| P3 | `llm.py` reserve 行时间戳改成北京时区 | **1 failed** | — |
| P4 | `llm.py` 缺省 today 的 UTC / 北京对调 | 252 passed（**没杀掉**） | — |

- T1 加 T2 是 17 个，和开发者报的"去掉 pytestmark 后 17 failed"一致。
- T1、T2 在真实时钟下今天还杀不掉，因为窗口今天还没过；T4 说明新测试在任何日期都能发现夹具失效。
- P1～P3 是生产代码变异，全部被新增的边界测试杀掉，说明新测试测的是真实行为。
- P4 没杀掉，就是第 3 项说的掩盖。

## 6. "测试仍然读仓库 yaml 窗口"的耦合

**现状：** 时钟固定之后，测试不再随日期变，但仍随 yaml 变。测试的 `_cfg()` 读仓库的 `configs/v2/llm_budget.yaml`，窗口值（`claude` 10-31～11-14，`claude_agent_eval` 11-01～11-30）同时散落在测试的注入日期、`LLM_CLOCK_DEFAULT` 和参数表里。

**量化：** 我在副本里只改 yaml，把两个窗口续期到 11-15～12-14 和 12-01～12-31，测试不动：

| 文件 | 失败数 |
|---|---|
| `test_llm_providers.py` | 27 |
| `test_u19_agent_hardening.py` | 19 |
| `test_u22_e1.py` | 2 |
| `test_t054_ext.py` | 1 |
| `test_u21_semantic_review.py` | 1 |
| 合计 | **50**（406 个里） |

`claude` 桶窗口今天到期。谁先续期 yaml，谁就会撞上这 50 个失败。所以解耦要排在续期之前，或者和续期同一个提交。

**最小改法建议（不要求这次修）：**

1. 在 `tests/v2/conftest.py` 加一个函数，例如 `llm_test_cfg()`：读仓库 yaml（保留价格表、桶结构），然后把两个窗口覆盖成测试常量 `TEST_CLAUDE_WINDOW`、`TEST_AGENT_WINDOW`（就用现在的值，测试里的日期都不用改）。
2. 这 5 处改成调用它：`test_llm_providers._cfg`、`test_u19_agent_hardening._shipped`、`fixtures/u19_golden/scenarios.py` 的 `_cfg`、`test_u22_e1` 的 `CFG`、`test_u21_semantic_review` 的 `CFG`。`test_t054_ext` 的那个测试经生产代码读 yaml，需要对读配置的函数打补丁。
3. 保留少数几个故意绑定仓库 yaml 的测试，并在名字或注释里标明"续期时要一起改"：`test_g0_agent_cap_20_and_window_30`、`test_g0_shipped_buckets_and_u16_bucket_unchanged`、`test_r4_shipped_and_valid_caps_pass`、`test_t054_ext.py:269`（deadline 不晚于窗口末日）。这些是配置的钉子，耦合是有意的。
4. 顺手做第 3 项的跨日测试，并给 `test_t054_ext.py` 加 `llm_clock`。

我验证了第 1、2 步的效果：在续期后的副本上，只给 `test_llm_providers._cfg` 加两行窗口覆盖，这个文件的 27 个失败全部消失，剩下 23 个都在其他 4 个文件里。说明这个改法够用，改动量是每个文件两三行。

## 规矩遵守情况

- 工作树只读：验收后 `git status` 干净，HEAD 仍是 `fda3ae4`。没有提交、push、合并、stash。
- 所有变异、yaml 续期模拟、补充测试都只在 `~/c3_scratch/judge_llmclock/` 的副本里做，用完即删。
- 没有打开、列出或创建 `~/.local/share/quantmind/personal/`；全量时把 `QM_V2_HOLDINGS_DB`、`QM_DECISION_LEDGER_DIR` 指到我自己的空目录，跑完仍是空的。
- 没读 U16 的结果和日志、holdout8、`llm_external/ledger/`、真实 `forward_f3` 留档。测试的账本都在 pytest 临时目录。
- 没动生产单元和 crontab，没下载包。全量走 `heavy_run` 4G，每次开跑前查过 `qm-daily-*`、`daily_shadow`、`daily_v2`、`decision_ledger_daily` 没在跑。

## 文件

- 报告：`/home/lenovo/c3_scratch/J_LLMCLOCK.md`
- Judge 目录：`/home/lenovo/c3_scratch/judge_llmclock/`（`x_ba6efce/`、`x_fda3ae4/`、`plug/`、`run_one.sh`、`precheck.sh`）
- 全量日志：`/home/lenovo/t030_scratch/logs/capped/jllm-real.log`、`jllm-d1115.log`、`jllm-d0301.log`
