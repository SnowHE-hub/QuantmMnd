> 代录说明：本文是独立 Judge（LLM 预算测试窗口解耦）报告原文的副本，由主控从 ~/c3_scratch/J_LLMDECOUPLE.md 复制入库。

# J_LLMDECOUPLE：LLM 预算测试与仓库 yaml 窗口解耦 验收报告

对象：~/projects/qmv2-llmdecouple，分支 v2/llm-budget-decouple，46e880f（基于 1e03aa9）。只读；全部验证在 ~/c3_scratch/judge_llmdc/ 的 git archive 副本里做。

## 结论：通过

上一份报告提的两条条件都满足，主控裁决的 (a)(b) 两点技术上没有副作用。

## 逐项

1. diff 范围：`git diff 1e03aa9 46e880f --stat` 共 6 个文件，全在 tests/v2（新增 llm_budget_testcfg.py，改 test_llm_providers / test_t054_ext / test_u19_agent_hardening / test_u21_semantic_review / test_u22_e1）。被删的行里没有任何 assert 或 raises，原有断言没有放宽。test_u19 里把 loop 的 import 展开成多行，只是排版。
2. 续期模拟（副本里只改 yaml 的两个窗口，跑 tests/v2 全量，`-m 'not integration'`）：
   - 基线（原样）：2379 passed，7 skipped（合计 2386，与开发者一致）。副本不是 git 仓库，至少 test_datatools_versions 里有一条因此跳过；另外几条我没有逐条核对原因，但基线和两次续期的跳过数都是 7，没有变化。
   - 续期 A（claude 2026-11-15 至 11-29，agent 2026-11-15 至 12-14）：3 failed，2376 passed，7 skipped。
   - 续期 B（两桶都从 2027-01-05 起，claude 到 01-19，agent 到 02-03）：同样 3 failed，2376 passed。
   - 两次失败的都是同样 3 个，且都带"续期钉子"注释：test_g0_shipped_buckets_and_u16_bucket_unchanged、test_g0_agent_cap_20_and_window_30、test_r4_shipped_and_valid_caps_pass。没有别的失败。
   - 第 4 个钉子（test_t054_ext::test_arm_config_matches_budget_plan）在这两个区间里通过，因为它只要求 RC 的 deadline（11-28）不晚于 yaml 窗口末日，两个区间的末日都比 11-28 晚。把窗口末日改到 11-28 之前它会失败。与开发者所说一致。
   - 对比：上一轮是 5 个文件 50 个失败，现在 3 个。条件 1 满足。
3. 对调 514/516：注意把这两行的文本互换位置在功能上是空操作（第 516 行带 `today or`），所以我是把两行里的时区对调（today 取北京日期，today_bj 取 UTC 日期，其余不变）。跨日测试 test_default_today_is_utc_date_and_today_bj_is_beijing_date 3 个用例里 2 个失败（北京已是第二天、北京零点这两个）；第三个用例（UTC 与北京同一天）对调后本来就相同，所以通过。与开发者所说一致。条件 2 满足。
   - 另做一个只改 today_bj 去掉"跟随注入的 today"（`today_bj or today or` 改成 `today_bj or`）：跨日测试 3 个用例全部失败，另外 3 个 GLM 到期测试也失败（test_n3 两个、test_n5 一个）。
4. test_t054_ext 的 llm_clock 与 `assert used_before > 0`：在副本的 conftest 里加了一个自动夹具，把系统时钟定在 2026-12-15（窗口之后）来模拟"窗口过期"：
   - 原样（有 llm_clock、有 assert）：36 passed。
   - 去掉 llm_clock、保留 assert：失败 1 个（test_b2_runner_outside_window...[RC-2026-11-15]，`assert 0.0 > 0`）。
   - 去掉 llm_clock 和 assert：36 passed，这条测试变成恒真（两边都是 0）。
   - 说明这两处修改是起作用的：时钟负责让账本有花费，assert 负责在花费为 0 时让测试失败。只有 RC 那个参数受影响，GLM 两个参数不依赖 Claude 窗口。
5. u19 golden：tests/v2/fixtures/u19_golden/scenarios.py 不在 diff 里（diff 中与 golden 相关的文件数为 0）。test_b4_golden_request_bytes_identical_to_a94de23 在基线和两次续期里都通过；它靠在测试里 monkeypatch `sc._cfg` 来换窗口，而不改场景文件。
6. 自己做的变异（都在副本里，续期 A 的 yaml 上，除 m_const 外）：
   - m_pin：pin_test_windows 变成空操作。5 个文件里 49 个失败。说明钉子确实在起作用，且解耦是真的。
   - m_const：把测试窗口常量改到 2026-12-20 至 12-30（yaml 原样）。36 个失败。说明测试确实依赖这里的常量，不是碰巧通过。
   - m_golden：去掉 test_b4 里对 `sc._cfg` 的替换。除 3 个钉子外，test_b4_golden 失败，说明那处替换是必需的。
   - m_bj、m_cross 见第 3 项。
   - 以上变异都被抓到，没有漏网。

## 对主控裁决的核实

- (a) 函数放独立模块 llm_budget_testcfg.py：模块名不以 test_ 开头，不会被收集；全量里各文件都能按模块名导入，没有因导入路径出问题（基线 2379 passed）。无副作用。
- (b) 续期后钉子测试失败是有意的：4 个钉子都带"续期钉子"注释，grep 能全部找到。续期后失败的恰好是这几个，不多不少。可接受。

## 说明与限制

- git archive 副本不是 git 仓库，有测试因此跳过，基线与续期的跳过数一致（7），不影响结论。
- 变异只跑了 5 个相关文件（或 test_t054_ext），没有跑全量；续期模拟和基线是全量。
- 运行时间：夜间窗口（悉尼 00:30 至 04:30）内没有跑任何测试，全部在 04:48 以后。我的守卫脚本一度把别的 Judge 命令行里的 qm-daily 字样当成生产在跑，白等了约十分钟，改成只认 qm-daily-* 单元和 daily_shadow 的 python 进程后重跑，当时没有真实的生产任务。
- 没有碰仓库、personal 目录、U16 的结果、holdout8 或 ledger；没有碰 qm-u16-t054ext（它在运行，我没有动）。