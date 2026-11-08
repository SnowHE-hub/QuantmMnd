# Judge U23 大脑改 Claude Haiku

> 代录：Judge 子代理（Fable）不能直接写仓库文件，主控从其交回原文逐字抄录，未改动内容。同一轮多次交回时只保留该轮最后一版。三轮依次是 b3560c6 验收、681d0a6 增量复验、d984c67 最终复验。

# Judge 验收：大脑改 Claude Haiku（qm-t035 `t/035-u23-brain-haiku` b3560c6，基于 82f65e7；qmv2 `v2/u23-brain-prereg` 71cef5b）

**交付说明**：全文在此，没有写任何报告文件。脚本和证据在 `/home/lenovo/c3_scratch/judge_brain/`（`jt/test_judge_brain.py`、`brain_cmp.py`、`shell_cmp2.py`、`real_off.sh`、`judge_dry_brain.py`、`scan_brain.py`、`calls_diff.py`、`queue.sh`），单元日志在 `/home/lenovo/t030_scratch/logs/capped/jb-*.log|.rc`，进度在 `judge_brain/queue.log`。交回时全量 `jb-fullbrain` 在等 heavy 锁，之后 `jb-fullbase`、`jb-q8`、`jb-sim` 排队。

## 结论：conditional，范围限于“合并并保持关闭（标记不加 `brain` 字段）”

- 隐私的结构性边界成立：我构造的绕过里只有一条真的能过（改 `formal.yaml`，C1），其余全部被拦；DeepSeek 路径实跑逐字节相同；隔离成立；真实湖上的两次 dry run（大脑单独、研究+大脑合跑）和请求体独立扫描都通过：0 次联网、DeepSeek 根 8 个子树 mtime 零变化、formal 块恰是白名单、个人标记 0 命中、`\u` 转义 0。
- **验收没有做完**：全量（brain）、基线（82f65e7）、合并树测试、模拟表复现被其他 Judge 的 heavy 任务（`jv-full`、`jv1-events`、`u15_corr2`）挡在 heavy 锁后面，队列在 WSL 里独立继续跑（`setsid`），主控读上面的日志即可；这些跑完之前不能把本结论读成 pass。
- 不是启用许可。启用（写 `brain: true`）之前要先处理 C1、C2。

## 1. 条件项（启用前必须处理；合并不阻塞）

| 编号 | 文件和行号 | 问题 | 证据 | 要求 |
|---|---|---|---|---|
| C1 | `quantmind/line_a/claude_brain.py:73-80`（`assert_paper_formal`）| 核对基准只有 `formal.yaml` 本身，没有写死 T-057 的三档常量。用户同意的是“T-057 三档（1e5/1e6/1e7）”，不是“`formal.yaml` 里的任何档”。改配置多一档、`report.json` 随之多一档，就放行并把该档的 `equity`/`cash`/持仓发出去 | `test_FINDING_editing_formal_yaml_adds_a_tier_that_is_then_sent`：monkeypatch `formal.load_cfg` 加 `aum_real: 8765432`，运行 state ok，第 2 个请求体里有 `aum_real`、`8853086.32`、`876543.2` | 加常量 `PAPER_TIERS = {"aum_1e5": 100000, "aum_1e6": 1000000, "aum_1e7": 10000000}`，`assert_paper_formal` 同时对 yaml 和常量核对（键集相等、aum 相等），三行改动 |
| C2 | `quantmind/line_a/brain.py:193-217`、`claude_brain.py:86-96` | 大脑是整案式：到线 / 比值击穿时 `brain.run` 在写任何产物之前抛异常，`brain_status.json`、`brain_memo.json`、台账都不写，钱已经花了。文档第 9 节“第一天看 `brain_status.json` 的 `usage_a0`”在这种日子看不到任何东西 | `test_FINDING_cap_or_breach_leaves_no_brain_status`；`test_brain_gate_is_0_50_and_includes_research_spend`：研究已花 0.4917 时第 1 步发出、第 2 步占额 0.0084 被挡，0 产物 | 至少在 `claude_brain.run` 里 `except BudgetExceededError` 后写一份带 `state=budget`、`cap_stop`、`usage_a0` 的 `brain_status.json` 再抛；建议再加准入：`0.50 − 已花 < BRAIN_MIN_USD`（投影 0.03 + 最后一步占额 0.012）时直接 exit 3、0 次发送 |

## 2. 隐私（第 1 项）核对结果

全部用替身传输、网络闸门（`socket.connect`/`httpx.post`/`create_connection` 禁止）、`read_claude_key` 打桩，0 次真实调用。

- **`allow_paper` 只有 `claude_brain.py` 传**：AST 扫 `quantmind/`、`scripts/` 全部 `.py`，关键字 `allow_paper` 只出现在 `claude_brain.py:84`（`True`）和 `claude_llm.py:604`（`self.allow_paper`），没有 `ClaudeLLM(**kw)` / `assert_public_body(**kw)` 形式；`claude_research.py`、`daily_shadow.sh` 不含该词；CLI 只暴露 `--as-of --data-root --marker`；生产标记文件没有 `brain` 字段。
- **纸面字段确实只靠 `allow_paper` 放开**：独立扫描（`scan_brain.py`）用研究口径 `assert_public_body(body)` 回扫真实湖 dry run 的 3 个大脑请求体，**3 个全被拦**（第 1 个因工具定义里有 `formal_plan`，后两个还有 `"equity":`、`"cash":`、`aum_1e`）；用 `allow_paper=True` 全放行。
- **研究路径不受影响**：同一输入、同一替身，标记 `brain: true` 与 `false` 两次 `cr.run` 的全部请求体逐字节相同（≥ 5 个）；`status.json` 只差 `brain_reserve_usd`（0.04 / 0.0）。spy `cr.ClaudeLLM`：构造时从不传 `allow_paper`，实例 `allow_paper is False`，喂 `'{"equity": 1}'` 的 tool 消息照旧 `PrivateContentError`。合跑 dry run 里研究 5/5 案、51 个请求，名单 4/5 是纸面持仓（80% 警告如常）。
- **`PERSONAL_MARKERS`、`PRIVATE_PATTERNS` 在大脑路径全拦**：5 个个人标记 + 8 个中文/英文模式，分别放进工具返回（`market_state`）、嵌套三层的列表/字典（`bypass_events`）、system、assistant 内容、tool_call 参数、user、工具描述、工具参数名、工具名 → 全部不发送（第 1 个请求发出后第 2 个被拦，台账不写）。缓存命中不绕过检查（检查在缓存查找之前，`claude_llm.py:601-607`）。真实湖请求体独立扫描：个人标记、中文模式 0 命中。
- **`assert_paper_formal` 矩阵**：多一档、少一档、aum ±1、aum 字符串 `"100000"`、aum 缺失、键大小写、aum 两档互换、`tiers` 是列表、`tiers` 为空 → 全部 `Refused`；`100000.0` 与 `100000` 等价（合理）。nit：Python `True == 1`，只在配置 aum 恰为 0/1 时有意义。
- **白名单**：`BrainTools.formal_plan`（`brain.py:79-90`）输出键集恰为 `{evidence_id, mode, note, next_rebalance, tiers}`，每档 `{top_n, equity, cash, holdings, orders}`。真实湖请求体里的 formal 块经独立解析：键集、三档名完全一致，`equity`/`cash`/`top_n`/持仓列表与 11-06 `report.json` 逐值相等，`costs`、`targets_latest`、`return_since_start`、`pool_ew_since_start`、`boards`、`approval`、持仓的 `name/shares/price/value/weight` 都不出现。注意：核对只锁资金档，不锁持仓内容——`report.json` 若被篡改塞进个人代码会原样发出；持仓完整性靠 `formal.py` 生成。真实请求里 144 个代码，其中 103 个是纸面持仓（三档合计 99 只持仓/委托 + 事件、研究提到的），属于同意范围。
- **双层 JSON**（记录，非阻塞）：工具结果里再嵌一层 `ensure_ascii=True` 的 JSON，`账户规模` 变成 `\uXXXX`，`assert_public_body`（`claude_llm.py:89-95`）查不到；英文 `PERSONAL_MARKERS` 双层仍拦。大脑 7 个工具都经 `fit_tool_body`→`canonical`（`ensure_ascii=False`），真实湖两次 dry run 的请求体 `\u` 转义 0；研究路径同样如此（Judge U23 第 4 节已记）。
- **个人持仓库**：整个 brain 克隆（含 app/、scripts/）里 `share/quantmind`、`.local`、`personal`、`platformdirs/appdirs` 只在 `claude_llm.py:71` 的标记串和测试里出现——这棵代码树没有读 `~/.local/share/quantmind/personal/` 的路径，大脑结构上到不了。dry run 审计钩子唯一命中是 `compile` 事件里 `claude_llm.py` 自己的源码（含该标记串），不是文件访问；写模式 `open` 落在 tmp 之外的只有一个整数 fd（`"11 w"`），没有路径。
- 请求体其他字段：`system`（含 JSON Schema）、`tools`、`output_config`、`max_tokens`、`model` 都在 `canonical(body)` 里一起扫。

## 3. DeepSeek 路径不变（第 2 项）——实跑比对

- **`brain.py`**：`brain_cmp.py` 在 82f65e7 和 b3560c6 两个克隆上用同一假 DeepSeek 传输（3 步：3 工具→3 工具→终答，含应剔除的标记和不在名单的请求）调 `brain.run(data_root, out_root, as_of, formal)`，不传新参数。**全部产物逐字节相同**：`bodies.jsonl`（25,758 B）、`brain_memo.json`、`brain_run.json`、`brain/flags_ledger.jsonl`（无 `model/series` 键）、3 个 `_llm_cache/*.json`、`res.json`；`ledger/_brain.jsonl` 只差 `utc`/`latency_s`。唯一 DIFF 是我自己的夹具 `runs/.../day_1.json`（含不同的 tmp 路径）。`BrainTools` 默认 `research_root=None` 时 `self.research` 仍是 `out_root/research/daily/<as_of>`；新参数全是关键字且默认 None。
- **`daily_shadow.sh` / `cron_daily_shadow.sh`**（`shell_cmp2.py`，假 curl/python/systemctl/flock，路径全换到 `/tmp/jbsh`，184 项）：
  - **开关关闭的零差异**：off / shadow 两种模式 × curl 0/7/60 × 标记不存在/是目录/悬空链接（curl 通时还有“存在”）× formal/ledger/books 失败组合 × daily+cron，**160 项全 PASS**（退出码、stdout、status、调用序列、文件清单、`last_end`、cron.log 全同）。
  - **DeepSeek 不通 + 标记存在（生产现状，无 `brain` 字段）**：与 82f65e7 相比只多 `research_claude`、`brain_claude` 两步，都在 `ALL DONE`、formal、ledger 之后；`brain_claude` rc 1/3/137（挂起、kill -9）、研究 rc 3/挂起、formal/ledger 失败：当天都 `done`，`last_end` 前进，无 FAILED，`formal` 不带 `--with-brain`。我这组 shadow 模式里 9 项标 FAIL 是比对脚本的 `startswith` 太严（cron 末尾的 `rel_gate result --dry` 影子调用排在两步之后）；`calls_diff.py` 证实 calls 差异恰是插入这两行、status 恰多 4 行、cron.log 零差异。另一项“DeepSeek 恢复后 formal 带大脑”FAIL 是我的预期错：重跑时 formal 已 `exit 0` 被 skip，基线行为。books 失败两步都不跑；大脑失败重跑只重试一次再 skip，研究不重跑；多日补跑一个 END 只跑一次；`bash -n` 通过。
  - **真实 `claude_brain` + 生产标记副本（无 `brain`）**：进程内（闸门）和子进程 CLI 都 rc 0，输出“标记文件没有开大脑（brain: true），不运行”，0.34 s，RSS 112 MB，数据根 0 个文件；副本加 `brain: true` 但无 `report.json` → rc 3“没有正式计划”，0 次发送。
  - **要知道的差异**：现在生产标记存在且 DeepSeek 不通，所以合并后每个交易日都会多起一个 `brain_claude` 进程（0.3 s）并在 status 多两行；`rel_gate` 对 exit 0 判 full。研究 `status.json` 多一个 `brain_reserve_usd: 0.0` 键（`claude_research.py:215`）。开发者 `test_line_a_daily_shadow_claude.py:16` 的基线是 4fab3f5，不是 82f65e7；对 82f65e7 的零差异由我这组比对补上。

## 4. 隔离（第 3 项）

- 替身运行后新文件只有 `data/line_a_v2_claude/{brain/flags_ledger.jsonl, research/daily/<as_of>/{brain_memo,brain_run,brain_status}.json, research/_llm_cache/*}`、桶账本目录 3 个文件、U16 目录只多 `.budget.lock`（Judge U23 已记）；DeepSeek 根 `brain/`、`research/daily/<as_of>/` 不创建；DeepSeek 根里预置的 `brain_memo.json` 不改且不触发“已跑过”；`latest_requests(DeepSeek 根)` 和 `formal._research_for` 看不到 Claude 大脑。关闭时数据根不存在也不报错、不创建。
- **真实湖两次 dry run（11-06）**：`data/line_a_v2/{brain, research/daily/2026-11-06, formal/2026-11-06, runs/2026-11-06, books/2026-11-06, v2/llm_external_agent_eval/ledger}`、`data/lake/text/cninfo_pdf`、`data/line_a_v2/` 和 `data/` 顶层清单运行前后 mtime/size **全部 same**；真实 `data/line_a_v2_claude` 不存在；联网尝试 0。台账行带 `model/effort/series=T-056-H`，2 个标记保留（纸面持仓 002484.SZ、300285.SZ）、不在组合的 000001.SZ 被剔除。

## 5. 预算（第 4 项）

- 算术核对：案例阶段闸门 0.445、F9 闸门 0.46、大脑闸门 `m["daily_cap_usd"]` = 0.50，且 `daily_state` 按同一 `TAG`/`as_of` 把研究花费算进去（合跑 dry run：研究 0.1835 → 大脑后累计 0.1910，`day_spent_usd` 含研究）。
- **真实请求大小（真实湖、7 个工具 11 次调用）**：3 步 4,897 / 24,665 / 63,988 字节；占额 0.0083 / 0.0095 / 0.0120 美元（`ceil(字节/2)×0.125/1e6 + 16000×0.5/1e6`，输出项 0.008 是大头）；三步占额合计 0.0298，**最后一步 0.012**。替身 token 按字节估，费用不是证据。`max_tokens` 16000、effort high、每请求 2 个 cache_control 已核对。
- **份额判断**：0.04 = 投影 0.03 + 最后一步占额 0.012 ≈ 0.042，**已经略低于“投影 + 占额”，没有方差余量**。研究通常停在约 0.445–0.451，大脑实际可用 ≈ 0.049 − 0.012 ≈ 0.037；投影是把 DeepSeek 步数乘 U22 A1 的系数外推，Haiku effort high 的思考 tokens 全算在 16000 里，没有实测。按 C2，超出投影的日子是“钱花了、0 标记”，同时还少了第 5 案（66% 时 5 案完成率 95%→50%）。
- **建议**：(1) 先做 C2 的准入和 status 落地；(2) 份额改成 0.05（投影 + 0.012 占额 + 约 25% 余量）或维持 0.04 但明确接受整案作废，跑 3 个交易日后用 `usage_a0` 的实测 p90 重定，公式写成 `p90 实测 + 最后一步占额`；(3) 如果实测步数像 U22 那样第 1 步并行调全部工具（3–4 步），可以把 Claude 路径的大脑 `max_tokens` 降到 8000 使每步占额减半，但要先看 `finish_reason` 有没有 `length`；(4) 不建议为了大脑把研究再降——T-056-H 只作描述，11-30 前得不出判定，第 5 案和大脑的价值都低。模拟表 3.80 案的复现在队列里（`jb-sim`）。

## 6. T-056（第 5 项）

- **不计入、单列 `T-056-H` 只作描述：正确。** 四条理由成立；T-056 原文 `docs/work/tasks/T-056.md` 未改。
- **算术核对**：DeepSeek 台账实测 24 条、3 个交易日（10-23: 5，10-28: 7，10-30: 12），`avoid_new_buy` 2 条；本地 `trade_cal_sse_future.parquet`（未调 Tushare）11-09～11-30 开市 16 天，合计 19 < 40，`T-056-H` 自己最多 16 天。结论成立。
- **不进 `formal --with-brain` 改软步骤：理由成立。** Claude 研究在 ledger 之后（`daily_shadow.sh:193-201`），formal（`:187`）时无研究可读；formal 是 `tail_key`，挂起会把日报和 V2 健康判定一起拖下水；输出在 Claude 根日报本就读不到。
- **`last_end` 再晚 21 分钟的后果**：`last_end` 只在 `daily_shadow.sh` 整体退出后写（`cron_daily_shadow.sh:205-208`），影响保留策略删根和 cron.log `done` 行时间。V2 的 04:30/07:30 `daily_v2.sh:88-93` 和 07:45 `regime_v4_daily.sh:113-118` 把 status 的 `ALL DONE` 也算 done，不等 `last_end`；01:30 的重试 cron 被 `/tmp/qm_daily_shadow.lock` 挡住；`v2_watchdog` 不在 crontab。真实代价是 ALL DONE 后的尾巴从 56 分钟变 77 分钟，和 04:30 daily_v2 的内存重叠窗口更宽（heavy 锁不覆盖 qm-daily）；大脑“关闭态”112 MB / 0.3 s，**“开启态”峰值 1,615 MB、14 s**（含工具加载模型权重）；研究+大脑合跑进程峰值 2,888 MB（研究占主）。`brain_claude` 的 900/1080 s 截止 < 1200 s timeout，`run_role` 的 1800 s 墙钟由闸门先截。

## 7. 测试、基线、合并顺序（第 6 项）——部分完成

| 项目 | 结果 |
|---|---|
| 开发者 4 个测试文件（brain/research/daily_shadow_claude/reliability，qm-gpu，`-p jnet`）| **305 passed**，52 s，闸门 0 命中 |
| 我的对抗测试 `jt/test_judge_brain.py` | **57 passed**（首轮 6 个失败全是我的测试本身；修正后全过）|
| `brain_cmp.py` | 逐字节相同 |
| `shell_cmp2.py` | 184 项，174 PASS，10 个 FAIL 均为比对脚本预期错 |
| `real_off.sh` | 通过 |
| `jb-q6a`（大脑单独）、`jb-q6b`（研究+大脑）dry run | 通过，见第 2、4、5 节 |
| `jb-q7` 请求体独立扫描 | **SCAN PASS**（两份 bodies）|
| 合并顺序 | `git merge-tree --write-tree b3560c6 0c09c12` → 8df3e13，**无冲突**；0c09c12 相对 82f65e7 只改 `docs/line_a/reliability.md` 和 `rel_gate.py` 一行 docstring（`:341`），与大脑改的 `rel_gate.py:88`、`:260-262` 不同块。合并树在 `judge_brain/mrg`（`read-tree`，无 merge、无提交）。建议先合 reliability 再合大脑 |
| **待跑**（队列顺序）| `jb-fullbrain` / `jb-fullbase`（全量，quantmind 环境，`-m "not integration"`，闸门；在等 heavy 锁）、`jb-q8`（合并树 4 个测试文件）、`jb-sim`（`u23_sim.py --n 40 --brain` 复现 3.80）|

## 8. 没有验证的内容

- 第 7 节待跑的：全量与基线（预期与 Judge U23 复验二相同的 3 个既有失败）、合并树测试、模拟表复现。
- 真实 Anthropic 调用、Haiku 跑大脑的步数 / 费用 / 标记质量、`max_tokens=16000` 够不够。
- `on` 可靠性模式下 `REL_SKIP=1` 时“研究跳过、大脑仍跑”的实跑序列（只核对了 `daily_shadow.sh:189-190`）。
- 真实 1200 s `timeout` 时长；timeout 内被杀时 `brain_memo.json` 不存在、手动重跑会再发（cron 路径不会）。

## 9. 硬规矩自查

- 主仓库和工作树只读：qm-t035-brain HEAD 仍是 b3560c6、工作区干净；qmv2-u23b 未动。修改都在 `/home/lenovo/c3_scratch/judge_brain/` 的 `--shared` 克隆里。
- 没合并、没提交（合并树用 `read-tree`，无提交）、没运行 `checkpoint.py`、没开子代理、没改 crontab、没改标记文件（只复制到 scratch）。
- 零真实模型调用（替身 + 闸门 + `-p jnet`，命中 0）；没调 Tushare；没读密钥（`read_claude_key` 打桩；CLI 关闭态在读密钥之前返回）；没打印密钥；没关 TLS。
- 没打开、列出或创建 `~/.local/share/quantmind/personal/`，只在代码里 grep 该字符串；没开 U16 的 `results*`、`summary.json`、日志；`llm_external*/ledger/` 没读内容（替身配置把两个桶目录指到临时目录，只对真实桶目录做 mtime 快照）；没运行 `v2_health.sh`；没向任何 `qm-*` 单元发信号。
- 读取范围：`llm_budget.yaml`、`formal.yaml`、纸面 `formal/*/report.json`（键、三档 aum、扫描时对读 equity/cash/持仓）、`books/<latest>/holdings_latest.parquet` 的代码集合、DeepSeek `brain/flags_ledger.jsonl` 的日期和动作计数、`runs/2026-11-06/day_*.json` 的 outputs 键和列名、生产标记文件、`20261106/status` 尾部、cron.log 尾部；dry run 以只读方式用了真实湖。
- 单元：`jb-q1`～`jb-q7` 已结束；`jb-fullbrain` 在等 heavy 锁；其余排队。修正测试后在 `jb-q6a` 等锁期间直接跑了两次 4 秒的 pytest 和一次 `calls_diff.py`（轻量，当时没有我的单元在执行）。队列会自行跑完；要停就 `systemctl --user stop qm-jb-*` 并 kill `queue.sh`。

---

# Judge 增量复验：C1/C2 修正提交（qm-t035 `t/035-u23-brain-haiku` 681d0a6；qmv2 `v2/u23-brain-prereg` 3418f8c）+ 上一轮队列结果

**交付说明**：全文在此，没有写报告文件。证据在 `/home/lenovo/c3_scratch/judge_brain/`（`queue.log`、`queue2.log`、`queue3.log`；`jt/test_judge_brain.py`、`shell_cmp3.py`、`calls_diff2.py`、`mutant_check.py`、`brain_cmp.py`、`judge_dry_brain.py`、`scan_brain.py`），单元日志 `/home/lenovo/t030_scratch/logs/capped/jb-*.log|.rc`、`jb2-*.log|.rc`。交回时只剩 `jb2-dry`（681d0a6 真实湖 dry run + 扫描，等 heavy 锁）和 queue3 的 `jb2-full`（681d0a6 全量）未出结果；队列独立继续，主控读日志即可。

## 结论

| 范围 | 判定 | 依据 / 条件 |
|---|---|---|
| **合并并保持关闭**（标记不加 `brain: true`）| **pass** | 关闭态与 82f65e7 零差异（第 4 节 160 项）；关闭态不再起 `brain_claude` 进程；DeepSeek 路径逐字节相同；b3560c6 全量 3 failed / 1763 passed 与基线 3 failed / 1710 passed 是同 3 个既有失败；合并树 01bd836（681d0a6 + 0c09c12）无冲突且 4 个测试文件 317 passed。待收尾但不影响判定：`jb2-full`（delta 只碰 `claude_brain.py`、`daily_shadow.sh`、测试、文档，这些文件的测试已在 317 passed 里）|
| **启用 `brain: true`** | **conditional** | C1、C2 已修并经我实跑验证（第 2 节）。条件：(a) 既定的 3 个交易日后按 `usage_a0` 复核份额；(b) 建议 `BRAIN_MIN_USD` 0.03 → 0.04（第 2 节第 2 点，非阻塞）；(c) 真实调用从未发生过，第一天看 `brain_status.json` 的 `usage_a0`、`cap_stop`、`breach` 和账本 `finish_reason`；(d) `jb2-dry`（681d0a6 真实湖 dry run + 扫描）跑完后确认无回归——交回时在等 heavy 锁 |

## 1. 上一轮队列（b3560c6）结果——自己读的日志

- `jb-fullbrain`：**3 failed, 1763 passed, 15 skipped, 74 deselected**；`jb-fullbase`（82f65e7）：**3 failed, 1710 passed, 15 skipped**。失败相同：`test_line_a_evidence.py::test_pdf_parse_and_quote_check`、`test_line_a_harness.py::test_document_tools_scope_and_locate`（`fitz` 缺失）、`test_t030_gpu_research.py::test_checkpoint_resume_and_ledger`——与 Judge U23 复验二记录的 3 个既有失败一致。闸门拦下 1,440 次外连（5 个 18.67.93.x / 2600:9000 地址各 120 × 两轮），与复验二完全相同，既有测试所为。
- `jb-q8`（合并树 8df3e13 上 4 个测试文件）：305 passed。
- `jb-sim`（`u23_sim.py --n 40 --brain`，96 个生产案例、40 天）：**复现文档第 9 节全部 6 行**：66% → 4.50（20/20/0）、52.8% → 4.05（2/38/0）、39.6% → 3.92（0/37/3）、**32.3% → 3.80（0/32/8）**、18.4% → 3.27（0/11/29）、m_o+30% → 3.92。名额 1–3 全部完成。

## 2. 681d0a6 的改动核对（对照代码，不对照描述）

| 项目 | 代码 | 实跑核对 |
|---|---|---|
| C1 | `claude_brain.py:39` `PAPER_TIERS`；`assert_paper_formal` `:46-57` 先比 yaml，再 `set(tiers) == set(PAPER_TIERS)`，再逐档 `aum == PAPER_TIERS[k]` | 我原来的绕过（monkeypatch `load_cfg` 多一档 `aum_real`，report 同步多一档）**现在 `Refused("…不是用户同意的 T-057 三档")`，0 次发送，Claude 根不创建**；再加 6 种“yaml 和 report 一起改”（改名 1e7、aum 两处同改 ±1、两处互换、字符串 aum、布尔 aum、只多一档）全部 Refused；真实 report 的 float `100000.0` 仍通过。我上一轮的 `True == 1` nit 顺带消失（档名不在常量里就拒）|
| C2 状态落地 | `:94-107` `write_status()`；`:109-112` `except BudgetExceededError: write_status("budget", cap_stop=str(e)[:200]); raise` | 到线：`brain_status.json` `state=budget`、`cap_stop` 含“日上限”、`breach=None`、`usage_a0.calls == 实际发送数`、`day_spent_usd ≤ 0.5`，无 `brain_memo.json`、无台账；`cb.main` 返回 3，stdout“拒绝运行…日上限”。击穿：`state=budget`、`breach` 以“占额假设被击穿”开头、`cap_stop == ("本次运行已停止：" + breach)[:200]`、`usage_a0.calls == 1` |
| C2 准入 | `:88-91` `cap − daily_spent < 0.03` → `Refused("…不开跑")`，在 `assert_paper_formal` 之后、构造 `ClaudeLLM` 之前 | 剩 0.0299 → Refused、0 次发送、Claude 根不创建；**到线后同一天重跑：第二次 0 次发送**（剩余已不足 0.03），消除了我上一轮记的“重跑会再发” |
| 开关 | `daily_shadow.sh:189-190`：`[ -f "$CM" ] && CLAUDE_RESEARCH=1`；`grep -Eq '"brain"[[:space:]]*:[[:space:]]*true' "$CM" && CLAUDE_BRAIN=1` | 关闭态不再起 `brain_claude` 进程；14 个写法变体实跑见第 4 节 |
| 文档 | `U23_claude_research.md` 第 9 节三条新增；qmv2 prereg 第 7 节改为“同时等于写死的三档和 yaml” | 与代码一致 |

**第 2 点（`BRAIN_MIN_USD = 0.03`，实跑，投影形状：6 次工具步 + 终答，共 0.03 美元，请求体长到 44 KB，和 dry run 的 64 KB 最后一步同量级）**：

| 当天剩余 | 结果 |
|---|---|
| 0.0299 | 准入拒绝，0 次发送 |
| 0.0301 | 发了 5/7 步，花 0.0214，到线，0 标记 |
| 0.035 | 发了 6/7 步，花 0.0257，到线，0 标记 |
| 0.040 | 7/7 跑完，花 0.0300 |
| 0.045、0.050 | 跑完 |

**0.03 放行的 [0.03, 0.04) 这一段在投影成本下必败**，白花 0.02–0.026。正常日子研究停在 ≤ 0.46（F9 闸门），剩余 ≥ 0.04，投影成本下刚好跑完；剩余落进这一段只在研究进程崩溃留下在途占额（`foreign`）时发生。建议 `BRAIN_MIN_USD = BRAIN_RESERVE_USD = 0.04`，一行改动，非阻塞。**准入拒绝日的可见处**：没有 `brain_status.json`、没有 Claude 根目录；有 `~/t030_scratch/logs/daily/<END>/brain_claude.log`（`soft_step` 把 stdout 重定向到这里：“拒绝运行：当天只剩 x 美元，不足 0.03，不开跑”）、status 的 `brain_claude exit 3 … (soft)`、shadow 模式的 `rel_shadow.log`、on 模式 cron.log 的 STALE。**份额**：修正不改研究的 0.445 / 0.46 闸门和 0.04 预留，没有让份额变差；准入只是不再把注定完不成的钱花掉。

**第 3 点（“status 不带 cap_stop”变异）：实跑三条路径，不等价。** `mutant_check.py` 把 `write_status("budget", cap_stop=str(e)[:200])` 改成 `write_status("budget")`，原版和变异各跑日上限、比值击穿、截止时间：
- 日上限：**相同**（`gate.stop(str(e))` 和 `str(e)[:200]` 同一串）。
- 比值击穿：原版 `cap_stop = "本次运行已停止：占额假设被击穿：…"`，变异 `"占额假设被击穿：…"`，**不同**。
- 截止时间：原版 `"本次运行已停止：到了本次运行的截止时间"`，变异 `"到了本次运行的截止时间"`，**不同**（0 次发送，status 照写）。
三条路径 `gate.stop_reason` 都不为 None（`claude_llm.py:613-623` 每条抛出前都 `gate.stop()`；`cost()` 的模型缺价在 `reserve` 时已被 `window_check` 排除），所以“永远有 cap_stop”这一层成立——这是变异活下来的原因；开发者测试只断言 `"比值" in cap_stop`。要杀它：对击穿 / 截止路径断言 `cap_stop.startswith("本次运行已停止：")`，或统一只写 `gate.stop_reason`（变异版反而更干净）。结论：**不是等价变异，是测试缺口**；两种写法都可接受。

## 3. 我的测试与开发者测试在 681d0a6 上

- 开发者 4 个测试文件（brain / research / daily_shadow_claude / reliability，qm-gpu，`-p jnet`）：**317 passed**（b3560c6 是 305）；合并树 `mrg2`（01bd836，read-tree）上同 4 个文件：**317 passed**。
- `jt/test_judge_brain.py` 73 个：**72 passed，1 failed**，失败的是已过时的 `test_bool_aum_equals_int_nit`；同一文件在 b3560c6 上（`jb2-q2b`）仍全过，测试改动没破坏旧判定。

## 4. DeepSeek 路径、off 路径、shell 比对（都对 681d0a6 重跑）

- **`brain_cmp.py`** base(82f65e7) vs 681d0a6：`bodies.jsonl`（25,758 B）、`brain_memo.json`、`brain_run.json`、`flags_ledger.jsonl`、3 个缓存文件、`res.json` 逐字节相同，`_brain.jsonl` 只差 utc/latency；唯一 DIFF 仍是我的夹具 `day_1.json`（tmp 路径长度 320 vs 326）。
- **`shell_cmp3.py`（`JB_NEW=brain2`，232 项，224 PASS）**：
  - 关闭态零差异 **160 项全 PASS**（off / shadow × curl 0/7/60 × 标记不存在 / 目录 / 悬空 / curl 通时“存在（无 brain）”“存在（brain:true）” × formal / ledger / books 失败组合 × daily + cron）。
  - DeepSeek 不通 + 标记无 brain：**只多 `research_claude` 一步，`brain_claude` 0 次**；标记 `brain: true`：多两步，都在 ALL DONE / formal / ledger 之后，`last_end` 前进、`done`、无 FAILED、无 `--with-brain`；rc 1 / 3 都如此。
  - **8 个 FAIL 全是同一原因**（`calls_diff2.py` 逐谓词核实）：hang / kill -9 场景里 bash 向 cron.log 多写一行 `daily_shadow.sh: line 84: <pid> Killed …`（SIGKILL 子进程的作业控制提示），status 前缀、`last_end`、`done`、调用序列全部相同；这一行不含 FAILED / Traceback，`v2_health` 不会报；研究步在 b3560c6 就有同样行为。
  - 14 个 `"brain"` 写法变体与代码分析一致：`"brain": true` / `:true` / ` : true` / 多空格 / 多行 JSON 起进程；`false`、`"true"`、`True`、`"BRAIN"`、`"not_brain"`、`{}`、非 JSON 不起。两处 shell 与 python 不一致但安全：嵌套 `{"x": {"brain": true}}` 起进程、python 说 off（exit 0）；键与冒号之间换行时 shell 不起进程而 python 会认 true。
  - books 失败两步都不跑；大脑失败重跑只重试一次再 skip；恢复后不再跑；多日补跑一个 END 只跑一次；`bash -n` 通过。
- **`real_off2.sh`**（真实 `claude_brain` 模块 + 生产标记副本）：无 brain → rc 0、“标记文件没有开大脑”、0.02 s / 115 MB、0 个文件；`brain: true` 无 report → rc 3“没有正式计划”，0 次发送。
- **合并树**：`git merge-tree --write-tree 681d0a6 0c09c12` → 01bd836，无冲突，差异仍只有 `docs/line_a/reliability.md` 和 `rel_gate.py` 一行 docstring；`mrg2` 上 4 个测试文件 317 passed。

## 5. 没有验证 / 待队列收尾

- `jb2-dry`（681d0a6 真实湖 dry run + `scan_brain.py`，等 heavy 锁）、`jb2-full`（681d0a6 全量，queue3）——交回时未出结果。
- 真实 Anthropic 调用、Haiku 跑大脑的步数 / 费用 / 标记质量、`max_tokens=16000` 够不够。
- `on` 模式下 `REL_SKIP=1`“研究跳过、大脑仍跑”的实跑序列（只核对了 `daily_shadow.sh:189-191`）。
- 真实 1200 s `timeout` 时长。

## 6. 硬规矩自查（本轮）

- 真实仓库只读：qm-t035-brain、qmv2-u23b `status --short` 为空；681d0a6 / 3418f8c 只读了 diff。修改都在 `judge_brain/` 的 `--shared` 克隆（`brain2`、`mrg2` 用 `read-tree`，无 merge、无提交）。
- 没合并、没提交、没运行 `checkpoint.py`、没开子代理、没改 crontab 和标记文件（只复制到 scratch）。
- 零真实模型调用（替身 + `socket.connect`/`httpx.post` 闸门 + `-p jnet`）；没调 Tushare；没读密钥；没关 TLS；没碰 `~/.local/share/quantmind/personal/`；没开 U16 的 results / summary / 日志；`llm_external*/ledger/` 没读内容；没运行 `v2_health.sh`；没向任何 `qm-*` 单元发信号。
- 单元严格串行（`queue2.sh` → `queue3.sh`，heavy 走 `heavy_run.sh`）；`calls_diff2.py` 是在 `jb2-q7` 运行期间直接跑的 1 分钟轻量脚本（无单元、无模型、只跑假 shell）。

---

# Judge 最终复验：d984c67（qm-t035 `t/035-u23-brain-haiku`）+ qmv2 3418f8c

**交付说明**：全文在此，没有写报告文件。证据在 `/home/lenovo/c3_scratch/judge_brain/`（`queue.log`、`queue2.log`、`queue3.log`、`queue4.log`；`jt/test_judge_brain.py`、`mutant_check.py`、`shell_cmp3.py`、`calls_diff2.py`、`brain_cmp.py`、`judge_dry_brain.py`、`scan_brain.py`），单元日志 `/home/lenovo/t030_scratch/logs/capped/jb-*.log|.rc`、`jb2-*`、`jb3-*`。交回时只剩 **`jb3-full`（d984c67 全量，heavy 3G）在等 heavy 锁**（锁被 4 个其他进程占着）；它会独立跑完，结果在 `jb3-full.log|.rc`，预期仍是 `fitz` ×2 + `test_checkpoint_resume_and_ledger` 这 3 个既有失败。

## 结论

| 范围 | 判定 | 依据 |
|---|---|---|
| **合并并保持关闭**（标记不加 `brain: true`）| **pass** | 关闭态与 82f65e7 零差异（160 项实跑）且不起 `brain_claude` 进程；DeepSeek 路径逐字节相同；`merge-tree d984c67 × 0c09c12` → a95c01b 无冲突，合并树上 4 个测试文件 320 passed；b3560c6 全量 3 failed / 1763 passed 与基线 3 failed / 1710 passed 是同 3 个既有失败；d984c67 相对 681d0a6 只改 `claude_brain.py` 一行常量、测试、文档。唯一未落地：`jb3-full`（d984c67 全量），不影响判定 |
| **启用 `brain: true`** | **pass（带两条运营条件）** | C1、C2 修正均经实跑验证；`BRAIN_MIN_USD = BRAIN_RESERVE_USD = 0.04` 消除了“放行必败区间”；边界测试独立杀掉 0.03 / 0.02 变异；真实湖 dry run SCAN PASS。条件：(a) 既定的 3 个交易日后按 `brain_status.json.usage_a0` 复核份额；(b) 大脑从未真实调用过，第一天看 `usage_a0`、`cap_stop`、`breach` 和账本 `finish_reason`（`max_tokens=16000` 是否够 effort high 的思考 + 终答） |

## 1. d984c67 的改动核对（对照代码，实跑）

| 改动 | 代码 | 结果 |
|---|---|---|
| `BRAIN_MIN_USD = cr.BRAIN_RESERVE_USD`（0.04） | `claude_brain.py:40` | 我的投影形状实测（6 工具步 + 终答共 0.03，请求体长到 44 KB）：剩 0.0299 / 0.0301 / 0.035 → **准入拒绝、0 次发送**；剩 0.041 / 0.045 / 0.05 → 7/7 跑完、花 0.0300。上一轮“剩 0.03–0.04 放行却必败”的区间已消失。正常日子研究 F9 闸门 0.46 保证剩余 ≥ 0.04，所以准入只在研究崩溃留下在途占额时触发——正是该拒绝的日子。nit：剩余**恰好** 0.04 时因浮点（`0.5 − 0.46 = 0.03999…`）会被拒，测度为零，无实际影响 |
| 边界测试 `(0.4599,T) (0.4601,F) (0.465,F) (0.4699,F) (0.495,F)` + 恒等断言 | `tests/test_line_a_claude_brain.py:226-231` | **变异实跑（`mut03` / `mut02` 两个克隆，常量改成 0.03 / 0.02）**：不加 `-x` 时 0.03 变异被 **4 个**用例杀掉（恒等 + 边界 0.4601 / 0.465 / 0.4699），0.02 变异被 **5 个**杀掉（再加 `test_admission_refusal_exits_3`）；加 `-x` 时只显示恒等用例——因为它在文件里排在前面、`-x` 停在第一个失败。**边界用例独立于恒等断言也能杀掉两个变异**，开发者“只被恒等杀掉”的说法是 `-x` 造成的观测偏差 |
| 击穿路径 `cap_stop` 精确断言 `("本次运行已停止：" + breach[:200])[:200]` | `:373` | `mutant_check.py` 在 d984c67 上实跑“`write_status("budget")` 不传 cap_stop”变异三条路径：日上限路径 **相同**（`gate.stop(str(e))` 与 `str(e)` 同串）；比值击穿路径 **不同**（原版带“本次运行已停止：”前缀，变异是裸原因）；截止时间路径 **不同**。该变异**不等价**，d984c67 新加的精确断言覆盖击穿路径、能杀掉它；截止时间路径走同一行代码，不必再加断言 |
| `test_cap_hit_mid_run` 种子 0.465 → 0.459 | `:257` | 剩 0.041 ≥ 0.04 才放行，与新准入一致 |
| 文档第 9 节 | 准入 = 预留、“为什么是 0.04”表（我的实测数字） | 与代码一致，并注明“投影形状，不是 Haiku 实测” |

## 2. d984c67 上的测试

- 开发者 4 个测试文件（brain / research / daily_shadow_claude / reliability，qm-gpu，`-p jnet`）：**320 passed**；合并树 a95c01b（`mrg3`，read-tree）同 4 文件：**320 passed**。
- 我的 `jt/test_judge_brain.py` 73 个：**72 passed，1 failed**——失败的是已记的过时 nit 用例（`aum: True` 对 `aum: 1`，现在因档名不在 `PAPER_TIERS` 直接 Refused）。两个依赖准入阈值的种子已改为相对 `BRAIN_MIN_USD`。
- `jb3-full`（d984c67 全量）：在等 heavy 锁。681d0a6 的 `jb2-full` 在 99% 处被会话中断杀掉（无 `.rc`，到 99% 为止无 FAILED 行），已 `reset-failed` 并改在 d984c67 上重跑。

## 3. 681d0a6 轮已确认、d984c67 沿用的结论（d984c67 没改这些路径）

- **隐私**：`allow_paper` 只有 `claude_brain.py:84` 传（AST 全树扫描）；研究路径请求体与 `brain` 标记无关、`allow_paper` 恒 False；`PERSONAL_MARKERS` / `PRIVATE_PATTERNS` 在工具返回（含三层嵌套）、system、assistant、tool_call 参数、工具名 / 描述 / 参数名里全拦；缓存命中不绕过检查；`assert_paper_formal` 同时锁 `PAPER_TIERS` 与 yaml——“改 yaml 多一档”绕过和 6 种“yaml + report 一起改”全部 Refused、0 次发送；白名单键集与真实 report 对读一致；双层 `ensure_ascii` JSON 可绕过中文模式（真实工具不会产生，记录）；代码树没有读个人持仓库的路径。真实湖 dry run（11-06，7 个工具 11 次调用，3 个请求 4,897 / 24,665 / 63,988 B）：网络 0、`\u` 转义 0、DeepSeek 根 8 个子树 + 顶层清单 10 项 same、真实 Claude 根不存在、峰值 1,616 MB；`scan_brain.py` SCAN PASS（formal 块键集恰是白名单、三档名、研究口径 `assert_public_body` 三个请求全拦、个人标记 0 命中）。
- **DeepSeek 路径**：`brain_cmp.py` 82f65e7 vs 681d0a6 全部产物逐字节相同（`brain.py` 之后未再改）。
- **shell**（`shell_cmp3.py`，232 项 224 PASS）：关闭态 160 项零差异；标记无 brain 时只多 `research_claude`，`brain: true` 时多两步；8 个 FAIL 全是 hang / kill -9 时 bash 向 cron.log 写的 `Killed` 作业提示（研究步早有同样行为，不含 FAILED / Traceback）；14 个 `"brain"` 写法变体与 grep 一致（嵌套对象会起进程但 python 说 off；键与冒号之间换行时 shell 不起进程——都安全）。
- **off 路径实跑**：生产标记副本 → rc 0、0 文件、115 MB；`brain: true` 无 report → rc 3，0 次发送。
- **T-056**：不计入、单列 `T-056-H` 正确；24 条 / 3 日、11-09～11-30 开市 16 天、合计 19 < 40 核对无误；软步骤理由成立；`last_end` +21 分钟不影响 V2。
- **模拟**：`u23_sim.py --brain` 复现文档表全部 6 行（32.3% → 3.80）。
- **份额**：维持 0.04（既定）；d984c67 不改研究闸门 0.445 / 0.46 和 0.04 预留，没有让份额变差；准入 = 预留后，研究崩溃日大脑不再把钱花在跑不完的运行上。

## 4. 没有验证

- `jb3-full`（d984c67 全量）尚未跑完。
- 真实 Anthropic 调用、Haiku 跑大脑的步数 / 费用 / 标记质量、`max_tokens=16000` 够不够。
- `on` 模式下 `REL_SKIP=1`“研究跳过、大脑仍跑”的实跑序列（只核对了 `daily_shadow.sh:189-191`）；真实 1200 s `timeout`。

## 5. 硬规矩自查（本轮）

- 真实仓库只读：qm-t035-brain、qmv2-u23b `status --short` 为空；d984c67 只读 diff。修改都在 `judge_brain/` 的 `--shared` 克隆（`brain3`、`mut03`、`mut02`、`mrg3`；`mrg3` 用 `read-tree`，无 merge、无提交）。
- 没合并、没提交、没运行 `checkpoint.py`、没开子代理、没改 crontab / 标记文件。对自己遗留的 failed 单元 `qm-jb2-full` 做了 `reset-failed`，没向任何生产或他人的 `qm-*` 单元发信号。
- 零真实模型调用（替身 + 闸门 + `-p jnet`）；没调 Tushare；没读密钥；没关 TLS；没碰 `~/.local/share/quantmind/personal/`；没开 U16 的 results / summary / 日志；`llm_external*/ledger/` 没读内容；没运行 `v2_health.sh`。
- 单元串行（`queue4.sh`，全量走 `heavy_run.sh`）；`mutant_check.py` 修正种子后的重跑和我的 Judge 测试重跑是在 `jb3-q4` / `jb3-q5` 之间直接跑的两次几秒钟轻量脚本（无单元、无模型）。
