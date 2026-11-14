> 代录说明：本文是独立 Judge（D1-V 第三轮复核）报告原文的副本，由主控从 ~/c3_scratch/J_D1V_r3.md 复制入库。前两轮见 ~/c3_scratch/J_D1V_r2.md。

# Judge 复核 r3：D1 增补 V 返修（v2/d1-hmac `e1ecbf7`）

- 日期：2026-11-14。被验收：`abf08f7`（文档）、`8f117d5`（R1 修复、`.gitignore`、用例）、`e1ecbf7`（结果文档）；基线 integration `8e27022`（是 `e1ecbf7` 的祖先）。
- 全部在 `/home/lenovo/c3_scratch/judge_views/` 的私有共享克隆上复现（`r4`=e1ecbf7，`r3`=a0a9c14，`base3`=8e27022，`mut4`，`grok`=t/005-grok）。

## 结论：通过

R1 已修好，r2 的 C1–C5 都已处理，开关关闭时与 `8e27022` 逐字节相同。下面 3 条不阻塞合并，建议顺手处理。

## 不阻塞的跟进

1. **V14 的标题“写代码之前提交”不属实**（`docs/v2/prereg/D1_decision_ledger.md`，V14 一节标题）。`abf08f7` 06:01:43，代码 `8f117d5` 06:03:44，相差 2 分钟，代码改动 154 行加 106 行测试。同一个提交里刚如实写了 V12、V13 是补登记，V14 是同一种情况，标题应改成同样的说法。
2. **`tests/v2/test_decision_views.py:210-216` 的 `test_no_content_reaches_disk` 是概率性失败**。我的全量里它失败了一次：断言 `'1234' not in raw`，而 `raw` 是 `views/` 下的链文件，里面的随机十六进制（digest、hash、prev_hash）碰巧含 `1234`。单独重跑 40 次 0 失败。这个用例从第一版就有，不是本次改动引入的；估计每次全量有 1–2% 的概率撞上。把 `SECRET` 里的 `1234`、`200000` 换成不可能出现在十六进制里的串（或先去掉 64 位十六进制字段再比）。
3. **V14 的“删掉部分键文件查不出”说窄了**。实测还有两种同类情形：键文件全删但两位前缀的空子目录还在（`index/` 非空）；有人把 `index.json` 的 `n_keys` 改成 0 并清空 `index/`。两种都让旧键再写一次，`verify` 都报重复键。属于有意篡改，行为可以接受，文档补一句即可。

## 逐项核对

### 1. R1（`s_index.py`，在 `r4` 上）
| 情形 | 旧键再写 | 链上重复 | 新键 | verify |
|---|---|---|---|---|
| 删掉 `index/`（`index.json` 还在） | 5 个全被拒 | 无 | 可写 | ok |
| `index/` 清空 | 全被拒 | 无 | 可写 | ok |
| **`index/` 换成普通文件** | 全被拒，并重建成目录 | 无 | 可写 | ok |
| `index/` 是悬空符号链接 | 全被拒 | 无 | 可写 | ok |
| `index/` 是指向空目录的符号链接 | 全被拒 | 无 | 可写 | ok |

- 没有 `index.old.*`、`index.rebuild.*` 残留。
- `n_keys` 缺失 / 字符串 / 布尔 / 负数 / 浮点 / null（且 `index/` 里只剩空子目录）：6 种都重建，旧键被拒。
- `n_keys` 计数：无键事件不加，被拒的重复不加，写入后 `n_keys` 等于键文件数。
- r2 的整张表在 `r4` 上重跑：除一条我自己脚本的误报外全部通过（那条是路径里含 `index` 字样被我的钩子误计；用精确路径复查，`verify`、`read` 打开索引 0 次，索引全毁时结果相同）。
- 残余情形见上面跟进第 3 条。

### 2. `abf08f7` 与 V12–V14
- `abf08f7` 只改了 `docs/v2/prereg/D1_decision_ledger.md`（+13/−0）。
- V12、V13 的补登记写得如实：时间、行数、“同一个脚本写进工作树”都与提交记录一致，并明说“不能当作事先登记来读”。
- V14 的口径与代码一致（`chain.py` 的 `_index_ok`）：`index.json` 与链尾对得上、`n_keys` 是非负整数、`index/` 是目录、`n_keys > 0` 时目录非空；旧版 `index.json` 没有 `n_keys` 会重建一次；不精确数键文件。只有标题的时序说法不对（跟进第 1 条）。

### 3. `.gitignore`
在两个真实 git 仓库里用真实 `Chain` 和 `stamp` 建账本后跑 `git add -A --dry-run`：一个是空的 `git init`，一个是 **t/005-grok 的克隆（主检出所在分支，顶层 `.gitignore` 没有新规则）**。没有对主检出执行任何 git 写操作。两个仓库结果相同：

- 被忽略：`decision_ledger/index/`、`index.json`、`replay_t052/index/`、`replay_t052/index.json`、`views/`（整个）。
- 仍会被加入：`.gitignore`、`.lock`、`chain.jsonl`、`head.json`，以及 `replay_t052/` 下的同名四个。这与 V14 写的“`chain.jsonl` 进不进 git 由用户定”一致；账本目录里那份 `.gitignore` 自己也会被加入。
- `views/` 链先建、盐后建的顺序下，`views/.gitignore` 最终是 `*`。
- 有 `.gitignore` 时链照常读，`verify` ok。

### 4. 变异（`mutate4.py`，`heavy_run.sh jv4-mut 3G`，基线 458 passed）
18 个，杀死 14，存活 4。
- **X09（回链只核对 key）、X13（重建后 meta 写成 0）：现在都被杀。**
- 针对 `n_keys` 和目录检查的 10 个：杀 9 个（不查 `index/` 是目录、不查目录为空、不要求 `n_keys`、`n_keys` 不累加、重建时写 0、接受布尔、接受负数、无键事件也加、`is_dir` 改 `exists`）。存活 1 个：N9“`n_keys` 为 0 时也查目录空”，只是多重建一次，等价。
- `.gitignore` 的 3 个全杀（不写账本目录的 `.gitignore`、规则里去掉 `index.json`、`views/` 不改成 `*`）。
- 另外存活的 X08、X12、X16 是 r2 就判为近似等价的三个，没有要求补。
- 开发者自报的 9 个变异没有复跑。

### 5. 开关关闭
9 个请求在 `8e27022` 与 `e1ecbf7` 上状态码、响应头、响应体逐字节相同，环境变量取 UNSET、`0`、`true` 都相同，不建账本目录。正式账本目录前后一致：`chain.jsonl` sha 不变，目录里只有 `.lock chain.jsonl head.json replay_t052 reports status.json`，没有 `views/`、`index/`、`.gitignore`。

### 6. 全量与压测
- `tests/v2`（`-m 'not integration'`，`jv4-full`）：**2371 passed，2 failed**。一个是已知的 `test_m1_forward.py::test_f3_alerts_on_change_and_missing`；另一个是上面跟进第 2 条的概率性失败，重跑 40 次不再出现。开发者自报的 2372 passed、1 failed 与此相符。
- 其余测试（`-m 'not integration'`，`jv4-rest`）：3 failed，1448 passed，15 skipped，74 deselected，失败集合与干净 integration 逐条相同。自报属实。
- 压测 B 场景三种链长都是 0 漏记。这次机器有别的负载（`load average 4.8`，U16 在跑），p95 是 121–165 ms，比 r2 的 65–86 ms 高。为排除回归，把 `a0a9c14` 和 `e1ecbf7` 背靠背各跑两次（预置 2000）：p95 分别是 107、95 和 91、96 ms，没有差别。**提醒**：负载高时 p95 离 200 ms 预算已经不远，机器更忙时会开始漏记，方向仍是只晚不早。

## 没有验证的内容
- 真实浏览器、真实账户页面、真实 API 进程。
- 开发者自报的 9 个变异。
- 跨进程竞争没有重测，沿用 r2 的数字；结果文档已把它和“API 只能单进程部署”写进去了。

## 硬规矩自查
- 主检出、`qmv2-d1hmac`（结束时 `git status` 干净，HEAD `e1ecbf7`）、integration、正式账本只读；写入只在 `judge_views/`、`fv_s0*.sh` 和本文件。git 探针只在自己的临时仓库和私有克隆里做，做完 `git reset` 并删掉探针数据。
- 没有合并、提交、`checkpoint.py`、子代理、改 crontab；开关只在我的进程里对 scratch 账本打开；没有打开个人目录；零模型、零 Tushare；压测只连本机自己起的 uvicorn。
- 重任务经 `heavy_run.sh 3G`（`jv4-mut`、`jv4-full`、`jv4-rest`）；其余小检查在前台直接跑。

## 证据位置
`/home/lenovo/c3_scratch/judge_views/`：`s_index.py`、`r_index.py`、`r_index2.py`、`mutate4.py`、`v_off.py`；汇总输出 `out/s02.log`；单元日志 `/home/lenovo/t030_scratch/logs/capped/jv4-*.log`；脚本 `/home/lenovo/c3_scratch/fv_s01..03.sh`。
