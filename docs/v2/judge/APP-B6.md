> 代录说明：本文是独立 Judge（APP-B6）报告原文的副本，由主控从 ~/c3_scratch/J_APP_B6.md 复制入库。

# QuantMind 手机 App 后端 APP-B6：独立 Judge 验收报告（2026-11-15）

- 被验对象：`v2/app-backend-b6`，HEAD `dee66b6`（从 B5 的 `2a270a1` 开出，中间合入 integration `5966dad`）。逐个看过的提交：`ab0e842`、`6fb8933`、`cfbda49`、`5bb72f5`、`e2f9f20`、`80f1b95`、`ee13b09`、`6cb2bac`（合并）、`be31943`、`092ed53`、`fc74ecc`、`dee66b6`。
- 我自己的 worktree（都是 detached）：`~/c3_scratch/judge_b6/wt/head` = `dee66b6`，`wt/int` = `5966dad`，`wt/mut` = `dee66b6`（变异用）。验完三个都是干净的。开发者工作树 `~/projects/qmv2-app-be` 只用 `--no-optional-locks` 读过。
- 时间：悉尼 2026-11-15（周日）05:19–06:09 AEDT。今天是周日：`daily_v2`（周二到周六）和 `decision_ledger_daily`（周一到周五）都不跑，下一次生产写主链是周一 11:20。
- 标注：[已核实] 是我自己跑出来的；[读代码] 是只读了代码；[推断] 是没有直接证据。

> **执行中发现 integration 前进了一次。** 05:19 开工时 `qmv2-integration` 在 `5966dad`；05:23 有人把 `0f77dbf`（LLM 预算测试，只改 `tests/` 和 `docs/v2/judge/`，7 个文件）合了进去。生产检出现在是 `0f77dbf`。`5966dad..0f77dbf` 没有碰 `quantmind/` 和 `scripts/` 下的任何文件，所以对生产代码而言 `0f77dbf` ≡ `5966dad`，下面所有“对照 5966dad”的结论对 `0f77dbf` 同样成立。`dee66b6` 与 `0f77dbf` 改动的文件没有交集，`git merge-tree` 三方合并 0 冲突。合入时已经不是快进，要做一次合并提交（见第 7 节）。

---

## 1. 总判定：有条件通过

**`dee66b6` 可以合入 integration。没有阻断项。**

最重要的一条，**开关关着时，合入对生产冻结、打分、校验以及两个夜间脚本的行为影响为零**。我用真实主链的副本在 `5966dad` 和 `dee66b6` 上对照跑了冻结、打分、校验，也跑了两个夜间脚本的完整流程（假时钟、假生产根）。退出码、标准输出和标准错误、归一化之后的日志行，以及 `chain.jsonl`、`head.json`、`status.json`、`index.json` 和全部键文件的内容，**逐字节相同**（第 3 节）。

两版之间只有两处差别：

1. `fsync` 次数多了：冻结 5 次变 26 次，打分 7 次变 35 次。重建索引时多一次 `os.sync()`，实测 13–22 ms；另一个进程留着 2 GB 脏页时是 166 ms。
2. **文件权限位（新发现，不挡合入）**：在 umask 002 下（生产单元就是这个 umask，`head.json` 是 0664 可以作证），新代码写出的 `index.json` 和追加时新建的键文件是 **0644**，旧代码是 **0664**。内容完全相同。原因是 `os.open(..., 0o644)` 换掉了 `write_text`。在 umask 022 下两版没有差别。只有站长一个用户在写，功能上没有影响，但它严格来说超出了“只差 fsync”的范围，所以写在这里。

条件有 2 条。它们都只在主链尾巴已经坏了之后才会碰到，而且都不比现在生产上的行为差，所以不挡合入（第 2 节）。

开发者自报的大部分内容属实，有一条不属实：**“`decision_ledger_daily.sh` 原样报出 rc 5”只在“最后一行少换行符”时成立**。最常见的断电情形是半行，这时夜间脚本报的是 **rc 4（chain verify failed）**，而且 `status.json` 停在旧的“verify_ok: true”。这就是条件 C1。

---

## 2. 阻断项

**没有。** 下面两条是条件。各自挡的是“依赖这条恢复路径”这一步，不挡合入。

| # | 条件 | 挡住什么 | 证据和复现 |
|---|---|---|---|
| C1 | **主链尾部是半行时，夜间脚本报 rc 4，不报 5。** 冻结和打分都正确地返回 5，什么都没写。但接下来的 `verify` 打印 `ok:false` 之后，在 `write_status` 里读整条链，抛 `JSONDecodeError`（rc 1）。脚本先判 `RC_VERIFY`，于是以 `finished rc=4 (chain verify failed)` 结束，rc 5 那一支走不到。`status.json` 没有被改写，**还是上一次的 `verify_ok: true, n: 39`**。只少换行符的情况下，脚本正确地报 rc 5。旧代码（`5966dad`）遇到半行同样报 rc 4，所以这**不是退化**，只是事后改动 19.2 第 2 条“每日脚本把退出码 5 原样报出来”和开发者自报都没有做到 | 健康检查或值班规则按 rc 5 告警之前，也就是在把“rc 5 → 去跑 repair-tail”写进运维说明之前。改法：`case "$RC_FREEZE"` 的 5 那一支挪到 `RC_VERIFY` 判断之前；或者让 `verify` 遇到坏尾巴时不再去写 `status.json`，干净地返回 4。再补一条测试：拿真的坏尾巴跑一遍脚本。现在没有测试守着这一支，变异 J16 存活 | 第 4.2 节；`python ~/c3_scratch/judge_b6/t3.py` 的 B 段，日志 `~/c3_scratch/judge_b6/out/t3_B_half_head.log` |
| C2 | **repair-tail 会卡死。** 触发条件是：断电正好落在“链已经截好、`done` 还没写进登记”之间，而且站长重跑 `repair-tail` 之前，冻结（或网关、用户链写入）又往链上追加了。这时链尾是好的，冻结照常写；之后重跑 `repair-tail` 永远被拒（“登记里有一次没做完的恢复，与现在的链对不上”）；`verify` 永远报 `tail_repairs: {done: 0, unfinished: 1}`。**更严重的是，以后再出现一次真正的半行，这个唯一的恢复入口也被同一条旧 intent 挡住**，所有写入一直停在 rc 5，只能手改 `torn/log.jsonl` 才能恢复。用户链用的是同一段代码（`repair_chain_tail`），同样会卡 | 需要真正依赖 `repair-tail --main` 之前，以及打开用户链开关之前（这是第二次断电叠在人工修复的毫秒级窗口里，概率很低）。改法任选其一：`freeze`、`score`、`act` 和网关发现 `torn/log.jsonl` 里有没做完的 intent 时，同样停下返回 5；或者 `repair_chain_tail` 认出“链在 offset 处已经截过，后面是合法的新事件，`.bin` 完好”，补写 `done` | 第 4.4 节；`python ~/c3_scratch/judge_b6/t3b.py` |

另有若干知情项，不作为条件，列在第 6.4 节。

---

## 3. 生产零影响证明

### 3.1 怎么做的 [已核实]

**沙盒**是 `~/c3_scratch/judge_b6/sb.sh`，做法如下：
- 用 `unshare -rmn` 建新的挂载和网络命名空间。
- 把整个 `/home/lenovo` 重新挂成**只读**，只有 `judge_b6/` 可写，网络不通。
- 把主链副本 bind 挂到生产账本的路径 `/home/lenovo/projects/quantmind/data/line_a_v2/v2/decision_ledger` 上。所以 `QM_DECISION_LEDGER_DIR` 和 crontab 一样**不设**，代码走的是缺省的生产路径。
- 命令在嵌套的 user namespace 里以 uid 1000 运行，exec 时丢掉全部 capability。

这样即使代码想写生产目录的任何地方，都会得到 EROFS。

`daily_v2` 用 overlayfs 叠在 `data/` 和 `t030_scratch/` 上：读到的是真实文件，写进 `judge_b6/` 下的 upper 目录，下层永远不会被写。

**假时钟**是 `fc.py`。它把 `decision_ledger` 各模块里的 `utcnow`（包括函数和类的缺省参数）换成一个固定时刻，同时数 `os.fsync` 和 `os.sync` 的次数，并给 `os.sync` 计时。两版用的是同一个包装器和同一个解释器（生产用的 qm-gpu 环境）。

**`code_version()` 被钉成同一个字符串。** 它取的是 `git rev-parse --short HEAD`，任何两个提交之间都不同，任何一次合并都会改变它，与 B6 无关。不钉的话，从第一条新冻结事件开始，链的字节就无法比较。

**`run_unit.sh` 换成了 `fake_run_unit.sh`。** 后者照样解析参数、进 `--cwd`、执行命令、返回 rc，不起 systemd 单元。`run_unit.sh` 本身在两版之间没有改动：`scripts/` 只改了 `daily_v2.sh`、`decision_ledger_daily.sh`、`mobile_export.sh` 三个文件。

**生产主链前后不变**：`chain.jsonl` 是 `ad455cba…`，`head.json` 是 `dee78613…`，`status.json` 是 `e11fac84…`。inode、mtime、权限都相同，目录条目也相同（`out/prod_before.txt`、`out/prod_after_m1.txt`）。

### 3.2 账本：冻结、打分、校验、夜间脚本 [已核实]

复现：`flock ~/c3_scratch/heavy.lock bash ~/c3_scratch/judge_b6/m1.sh`，结果在 `out/m1.txt` 和 `out/m1/`。

| 场景（umask 002，与生产相同） | 两版 rc | 日志/输出 | `chain.jsonl` `head.json` `status.json` `index.json` | 键文件 |
|---|---|---|---|---|
| N1 夜间脚本，周一 11:20（决策日 11-13 还没冻结；生产链**没有 `index/`**，第一次追加就会重建索引） | 0 / 0 | 相同（冻结 5 段 ok，补 11-11 仍 missing；打分写 7 条；verify 51 条 ok） | 逐字节相同 | 内容相同，**权限 0664 / 0644** |
| N2 在 N1 的结果上，周一 12:21 重跑 | 0 / 0 | 相同（全是 already，没有写） | 相同 | 同上 |
| N3 周五 12:21（11-12 已冻结） | 0 / 0 | 相同 | 相同（链没变） | — |
| 单独跑 `freeze --auto`、`score`、`verify` | 各自相同 | stdout、stderr 逐字节相同 | 相同 | 同上 |
| U 单独跑 `freeze --auto`，umask 022 | 0 / 0 | 相同 | 相同 | **完全相同** |
| `fake run_unit` 收到的单元参数（内存、超时、锁） | — | 相同 | — | — |

`fsync` 计数（每个进程）：

| 步骤 | `5966dad` | `dee66b6` |
|---|---|---|
| 冻结（含第一次重建索引） | 5 | 26，另有 1 次 `os.sync` |
| 打分 | 7 | 35 |
| 校验，以及 N2、N3 的全部步骤 | 0 | 0 |

N1 整个脚本耗时：旧版 10.7 秒，新版 9.2 秒（噪声范围内）。

`os.sync()` 耗时（`sy.py`，在生产链副本上整份重建索引）：

| 系统状态 | 重建总耗时 | 其中 `os.sync` |
|---|---|---|
| 安静 | 37–45 ms | 13–22 ms |
| 另有 512 MB 脏页 | 151 ms | 127 ms |
| 另有 1 GB 脏页 | 160 ms | 135 ms |
| 另有 2 GB 脏页 | 196 ms | 166 ms |

冻结的超时是 600 秒，这点耗时可以忽略。

**合入之后周一 11:20 的那一次一定会重建索引**：生产链现在没有 `index/`，两版都会建。`.gitignore` 两版也一样会写。

### 3.3 `daily_v2.sh` 的完整流程 [已核实]

复现：`flock ~/c3_scratch/heavy.lock bash ~/c3_scratch/judge_b6/m2.sh`，结果在 `out/m2.txt`。

沙盒里叠了 overlay，`QM_V2_OUT` 不设，`DRY=0`，和 cron 的调用完全一样（不带参数，gap 模式）。

| 场景 | 两版 rc | 日志 | 写出的文件 |
|---|---|---|---|
| G1 真实 `cron.log`（已是最新：last_built = last_done = 11-13） | 0 / 0 | 相同（“up to date”，在导出块之前就退出了） | 都没有写 |
| G2 在 overlay 里的 `cron.log` 末尾补一行 `done 2026-11-16`，强制走一天：真的执行了 `pillars.daily --as-of 2026-11-16`（缺研究池，rc 1）、运行清单、`paper_control`、`f3_manifest`，然后是导出块 | 1 / 1 | **归一化时间后相同** | 文件名和大小一样；内容只差 `started_at`、`finished_at`、`git_head`、`seconds` 和 traceback 里的 worktree 路径 |
| G3 同 G2，加 `--dry-run` | 0 / 0 | 相同 | 无 |
| G4（只跑新版，开关打开，用来证明接线是通的）`QM_MOBILE_EXPORT=1` | 1（与关时相同） | 末尾多了一次 `mobile_export.sh` 调用（导出因为根目录不在 `~/qm_app` 下被拒，rc 2，不影响 daily_v2 的 rc） | — |

生产的 `daily/_runs/`、`daily/2026-11-16/`、`cron.log` 都没有变化（overlay 的下层）。

### 3.4 `--enabled-check` 零副作用 [已核实]

这台机器上没有 strace、ltrace、inotify。我用了三样东西代替：PATH 垫片（把每一次外部命令的执行记下来）、`bash -x` 逐行跟踪，以及运行前后对可写区域（`/tmp`、`/dev/shm`、`judge_b6/`）做 `find -newer` 快照。命令在只读沙盒里跑。复现：`bash ~/c3_scratch/judge_b6/e1.sh`，结果在 `out/e1.txt`。

| 情形 | rc | stdout | stderr | 外部进程 | 新文件 |
|---|---|---|---|---|---|
| 什么都不设（生产现状：`~/qm_app` 不存在） | 1 | 0 B | 0 B | 只有 2 次 `dirname`（脚本开头算 `REPO` 和 `MARKER`） | 无 |
| `QM_MOBILE_EXPORT` = `0`、`true`、`yes`、`" 1"`、`"1 "`、`on`、空串 | 1 | 0 | 0 | 同上 | 无 |
| 开关文件路径不存在、是目录、是悬空的符号链接 | 1 | 0 | 0 | 1 次 `dirname` | 无 |
| 开关文件存在；`QM_MOBILE_EXPORT=1` | 0 | 0 | 0 | 同上 | 无 |

`bash -x` 的跟踪显示，关着的时候只执行了赋值，以及 `[ '' = 1 ]`、`[ -f …/export.enabled ]`、`exit 1`。没有 `mkdir`、`flock`、`exec 7>>`，不碰日志，不起 Python。

在两个夜间脚本里，关着的时候这一块就是多起一个 `bash`（加两个 `dirname`），日志里一个字都不多（3.2、3.3 的日志逐字节相同）。

知情：`HOME` 没有设的时候，`set -u` 会让它在第 19 行报 `HOME: unbound variable`，退出码 1，写到 stderr。cron 一定会设 `HOME`，所以碰不到。

---

## 4. 主链尾巴与 repair-tail

复现：`cd ~/c3_scratch/judge_b6 && /home/lenovo/miniforge3/envs/quantmind/bin/python t3.py`。共 91 项，结果在 `out/t3.out`、`out/t3.json`。

全部在只读沙盒里进行，用的是 bind 到生产路径上的主链副本。每一次命令行调用都是一个新进程。**断电**的模拟方法是在选定的位置调 `os._exit(137)`：`finally` 一律不执行，比抛异常更接近真实断电。

### 4.1 坏尾巴：冻结、打分、动作都返回 5，什么都不写 [已核实]

两种坏尾巴：
- **半行**：在副本末尾加 95 字节没写完的冻结事件；
- **少换行**：去掉最后一个换行符。

| 命令 | `dee66b6` | `5966dad`（对照） |
|---|---|---|
| `freeze --auto` | rc 5；stderr 是那段中文说明；stdout 为空；账本目录**字节、权限、mtime 全不变**（包括 `status.json`） | 半行时 rc 1（`JSONDecodeError`），没有写；**少换行时 rc 1，但已经重建了 `index/` 和 `.gitignore`，还把新事件接在了坏行后面**（这正是 B4 的 C3） |
| `score` | rc 5，不变 | rc 1 |
| `act` | rc 5，不变 | rc 1 |
| `act`，`QM_DECISION_USER_CHAIN=1` | rc 5，不变 | rc 1 |

### 4.2 夜间脚本遇到坏尾巴（条件 C1）[已核实]

| 坏尾巴 | `dee66b6` | `5966dad` |
|---|---|---|
| 少换行 | freeze rc 5 → score rc 5 → verify rc 0 → **`finished rc=5 (main chain tail is broken …)`**；只有 `status.json` 被 verify 改写 | rc 4，而且新事件已经接在坏行后面 |
| **半行** | freeze rc 5 → score rc 5 → verify 打印 `{"ok": false …}` 后在 `write_status` 抛 traceback（rc 1）→ **`finished rc=4 (chain verify failed)`**；`status.json` **没变，仍是旧的 `verify_ok: true`** | rc 4，traceback 相同 |

日志里会出现两次“主链：…再运行 repair-tail --main --confirm”的提示，所以人看日志能找到方向。但退出码不是 5，`status.json` 还说链是好的。

### 4.3 `repair-tail --main` 不带 `--confirm` [已核实]

| 情形 | 结果 |
|---|---|
| 半行，或少换行 | rc 5，打印 `{"chain":"main","tail_ok":false,"would":"…加 --confirm 才做"}`，文件（含 mtime）不变 |
| 干净的链 | rc 0，`tail_ok: true`，不变 |
| 干净的链加 `--confirm` | rc 2，“最后一行是完整的，没有要修的”，不变 |
| 只给 `--confirm`；`--main` 和 `--uid` 一起给 | argparse 报用法错误（rc 2） |

唯一的入口：`repair_main_tail` 只有 `__main__.py` 第 235 行这一处调用。网关、冻结、打分、`verify` 都不调它 [读代码，grep]。

### 4.4 各个断电点、重跑 [已核实]

对每个断电点：先断电（rc 137），检查那一截字节还在（要么仍在链尾，要么原样在 `torn/` 的某个文件里）。如果链尾仍是坏的，再确认此时 `freeze` 仍是 rc 5、什么都不写。然后重跑 `repair-tail --main --confirm`，再跑第三次，最后跑 `verify` 和 `freeze`。

| 断电点 | 半行 | 少换行 |
|---|---|---|
| 写 intent 时只写进 0、1、60 字节 | 重跑 rc 0；第三次 rc 2，文件不动；`verify` ok，`tail_repairs = {done 1, unfinished 0}`；恰好 1 个 `.bin`，字节完全对；链 0444；`freeze` 恢复 | 同左（不产生 `.bin`，只补一个换行） |
| intent 写完（`after_intent`） | 同上 | 同上 |
| 临时文件已写、还没 link（`tmp_written`） | 同上。遗留的 `.tmp` **保留不删** | — |
| link 之后、unlink 之前（`linked`） | 同上，`.tmp` 保留 | — |
| `.bin` 落盘之后（`after_bin`） | 同上 | — |
| `chmod 644` 之后、截链之前（`before_truncate`） | 同上，链最后是 0444 | — |
| 链已截、`done` 没写（`after_chain`），然后**直接重跑** | 同上 | 同上 |
| `done` 只写进 1、60 字节 | 同上（半截那一行单独成行保留） | 同上 |
| `done` 整行写完、只缺换行 | 重跑 rc 2（“没有要修的”），但登记已经是 `{done 1, unfinished 0}`，状态是完整的。我的探针把这里的期望写成了 rc 0，是探针写严了 | 同左 |
| 连续两次断电：`after_intent` 之后再 `after_bin` | 只有一条 intent 和一条 done，1 个 `.bin` | — |
| **`after_chain` 或 `done` 只写进 60 字节，然后先跑一次 `freeze`，再重跑 repair** | **`freeze` rc 0 写进去了；repair 永远 rc 2；`unfinished` 永远是 1** | 同左 |
| 接上一行，之后再造一次真正的半行（`t3b.py`） | **`freeze` rc 5；repair rc 2（被旧 intent 挡住）；`freeze` 仍是 5：卡死** | 同左 |

“只隔离不删除”在所有情形下都成立：那一截字节在任何时刻要么在链尾，要么原样在 `torn/` 下。卡死的那一种（条件 C2）也没有丢任何字节。

### 4.5 B4 C1（V15）与 C2（W20）[已核实]

- 键文件 → `fsync` 文件 → `fsync` 所在目录（新建子目录时再 `fsync` 上一级）→ `index.json`（先写临时文件、`fsync`、再改名）。重建索引时，写完全部键文件后先 `os.sync()`，再写 `index.json` [读代码]。变异 J01、J02、J03 都被开发者测试抓住（第 7.1 节）。
- 手工删掉部分键文件仍然查不出来，照旧由 `verify` 报重复键兜底。开发者自己也是这么说的 [读代码]。
- 截链之前对 `torn/` 做两次 `fsync`：intent 之后一次，`.bin` 之后一次 [读代码]。变异 J10、J29 的结果见第 7.1 节。
- 短写：`os.write` 返回的字节数不对，就在写键文件、`index.json`、`head.json` 之前抛 `ChainError`；`chmod 444` 挪进了 `finally`（`probe_b4` 的 A1、A6）。

---

## 5. 工具重跑矩阵

前几轮 Judge 的工具都用的是原版：从 `judge_b3/`、`judge_b4/j2/`、`judge_b5/` 复制到 `~/c3_scratch/judge_b6/tools/{b3,b4,b5}/`，**只把路径里的 `judge_b3`、`judge_b4/j2`、`judge_b5` 换成我的目录**，每个文件 1 到 3 行差别（`s09.sh` 的输出里有 diff）。`wt` 用符号链接指到我的 worktree。开发者在 `~/c3_scratch/app_b5/jprobe/` 的副本没有用。

| 工具 | 结果 | 不通过的项 | 归因 |
|---|---|---|---|
| `probe_b4.py`（JB4_WT = `dee66b6`） | 76 项里 72 通过，4 项不通过，另有 17 条记录 | E2、E3a、E3b ×2 | **全部是工具断言了旧行为，开发者的解释属实。** 为了看清楚，我只放宽了两处 check 的说明文字（`probe_b4_a.py`）。E2：两个 `.bin` 字节都对、权限 444、`n_tail_repairs = 2`、`verify` 通过、索引全对；唯一不符的是“登记 2 行”，现在每次修复记 intent 和 done 两行，共 4 行，这是 W19.1。E3a：同一秒内重跑现在沿用 intent 的文件名，直接**完成**了，只有 1 个 `.bin`；探针原来期望的是“同一秒失败、换一秒再成功、留下 2 个 `.bin`”，所以“换一秒再跑”被拒（已经修好了）。E3b：“链已截、登记没写”这个窗口已经不存在了，因为 intent 先写，B4 的 C2 复现不出来，所以那两条 FAIL 反而说明修好了。记录类里：A1 写失败之后权限回到 0444（修好了）；A6 短写现在抛 `ChainError`；C 段“少换行之后追加”现在是 `TailError`（B3 的 c06 修好了） |
| `ep.py` | 20 项里 16 通过 | E1d'（行业字段是路径时原样输出，B5 的观察项，没变）；E2 dict、number、string | **E2 是探针的假设不同，开发者的说法属实。** 探针要取 `pillars['dims']`，而现在出问题的那只票 `pillars` 是 `None`，探针自己抛了 `TypeError`。我另写了 `e2x.py`，换了 8 种坏格子（dict、number、string、坏 JSON、数字数组、嵌套数组、null、两只票同时坏）：**快照每次都发布**；只有坏的那一只 `pillars = None`，原因写“‘基本面’一维的驱动子项格式不对”；别的票不受影响。和 B5 时比有一处变化：驱动子项是 JSON 字符串（`"abc"`）时，以前只丢掉驱动子项，现在整只票的四维拆解都不给，更保守，可以接受 |
| `gp.py` | `pair` 退出码 2，假生产根下没有建出 `gwstate`（列出来的 `line_a_v2` 是探针自己预先建的） | — | B5 的 C4 关闭 |
| `hp.py` | 32 项里 31 通过 | H6（SQLite 只读模式下 `ATTACH`、`VACUUM INTO` 能建出 0 字节的新文件） | B5 已记的知情项，没变 |
| `test_jb5_repair.py`（B5 的 22 个断电场景） | **22 passed** | — | W20 之后仍然幂等 |
| `chain_equiv.py`（旧 = `5966dad`，新 = `dee66b6`） | 39 项里 35 通过（加不加 `NO_LS=1` 都一样） | c06、c18、c19、E status | c06：旧代码把新行接在后面，新代码抛 `TailError`，这是事后改动 19 本身。c18、c19：`skeleton` 原有的隐患，两版相同。E status：输出只差 `run_at`，是工具没有去掉它。带行分隔符的随机链 D1 两版也**完全相同**（两版都已经有 BL-6 的转义） |
| 差分插件（7 个测试文件，旧 = `5966dad` 的 `chain.py`） | 894 passed；单条追加 2485 次、整批 5 次、`verify` 237 次，覆盖 freeze 1508、drift 442、view 238、user_action 233、score 72 | 不同 10 处 | **全部落在故障注入或有意改动的测试里**：两个崩溃注入（`_write_key`、`_write_meta` 抛错，影子目录里没有这个故障）；两处 `TailError`（事后改动 19）；短写；被杀之后留下的旧索引目录（旧代码失败，这是 B4 3.3 修的）；四处 `ChainBusyError`（测试自己拿着锁，影子目录里没有锁）。**普通的冻结、打分、漂移、动作、view 追加，0 处不同** |

复现：
- `bash ~/c3_scratch/judge_b6/runp_b4.sh head`
- `bash ~/c3_scratch/judge_b6/tools/b5/run_py.sh ep.py`（`e2x.py`、`gp.py`、`hp.py` 同样用法）
- `bash ~/c3_scratch/judge_b6/tools/b5/run_rt.sh --no-cov`
- `bash ~/c3_scratch/judge_b6/run_ceq.sh`
- `bash ~/c3_scratch/judge_b6/run_jdiff.sh`

---

## 6. 4xx、hr-2、install.sh

### 6.1 4xx 都带 code：HTTP 边角情况 [已核实]

真的起了一个 `ThreadingHTTPServer`，只听 127.0.0.1，世界是开发者测试里的合成数据，用原始 socket 发请求。38 种请求里 35 种通过，没通过的 3 种都是 HEAD（见下）。复现：`bash ~/c3_scratch/judge_b6/tools/b5/run_py.sh h4.py`。

| 请求 | 响应 |
|---|---|
| 请求行 70000 字节；单个头 70000 字节；101 个头 | 414 `http_414`；431 `http_431`；431 `http_431` |
| `Content-Length` 是 `abc`、`1e3`、`5, 5`、`-5`、`99999999` | 413 `too_large` |
| 两个 `Content-Length`（2 和 5） | 按第一个读 → 422 `json`，剩下的字节被当成下一个请求 → 400 `http_400` |
| 请求体比 `Content-Length` 短，客户端半关闭 | 422 `json` |
| **分块传输**：正常分块；分块长度是 `zz`；同时带 `Content-Length` | 网关不认 `Transfer-Encoding`，请求体按空算 → 422 `json` 或 `fields`；剩下的分块字节被当成下一个请求 → 400 `http_400`。夹带在后面的第二个请求**没有被执行** |
| 小写 `get`、`FOO`、`OPTIONS` | 501 `http_501` |
| `HTTP/2.0`；`HTTP/1.1.1` | 505 `http_505`；400 `http_400` |
| 两个词的 HTTP/0.9 `POST /x` | 400 `http_400`，带 HTTP/1.1 状态行 |
| 两个词的 HTTP/0.9 `GET /…` | 标准库还在等请求头，没有响应（4 秒超时） |
| 显式 `HTTP/0.9` | 响应**没有状态行和头**，只有 JSON 正文，正文里有 `code: unauthenticated` |
| 绝对形式的地址；`*`；`%00`；带查询串 | 404 `no_route` 或 `query` |
| 空行之后关闭 | 不回应，关闭连接 |
| 只用 LF 换行；用制表符分隔；有多余空格；头里没有冒号；折行；latin-1 字节 | 401 `unauthenticated` |
| `Expect: 100-continue` | 先回 100，再回 422 `pair_format` |
| HEAD（已知路由，或未知路由） | 404 带 `Content-Length`、**不带正文**，后面紧跟的 GET 帧边界正确。HEAD 按协议本来就不能带正文，所以 code 给不出来。手机端不用 HEAD，不算问题 |

结论：**凡是能带正文的 4xx，都带了非空的 code**，包括标准库自己发出的那些错误。开发者自报属实。知情项见 6.4。

### 6.2 hr-2 金丝雀 [已核实]

假持仓库建在 `judge_b6/tmp/`，产物写到 `/dev/shm`，账本放在 `judge_b6/`。审计钩子全程开着，个人目录被访问 **0 次**。复现：`bash ~/c3_scratch/judge_b6/tools/b5/run_py.sh hr2.py`，17 项全部通过。

**A. 假诊断：所有金丝雀放进同一行**

埋进去的内容：
- 规则说明文字：“收盘跌破 ATR 止损价 11.8765（成本 12.3457，浮亏 -3.14%）”
- 价位：`stop`、`take_profit`、`tp_ladder`、`ma20`
- 浮动比例：数值和文字两种
- 成本、股数、本金
- 买入理由和备注

检查方法：在产物、`last_run.json`、`views` 链、状态行里查 24 个金丝雀串。

| 情形 | 结果 |
|---|---|
| A1 合法的规则编号 | 发布；`rules` 原样带出；金丝雀 0 命中；每行恰好是 hr-2 的 6 个键 |
| A2 规则编号的位置放了说明文字；A5 规则是一个字符串而不是数组；A6 编号重复；A7 21 个编号；A8 规则是对象 | 都**不发布**（`RatioError` 或 `TypeError`，rc 3）；`last_run.json` 和状态行里也 0 命中 |
| A9 `triggered_rules` 是 `None` | 发布，`rules: []` |

**B. 真实诊断**

用的是真实的 `diagnose_account`，接法与 hp.py 相同。合成行情先涨后跌 25 天，规则真的触发了：`R1_atr_stop`、`R3b_tp_ladder`，诊断给出了 `stop`、`take_profit`、`sell_zone_*`、`trailing_take_profit`、`unrealized_pct`。

- 产物里的 `rules` 恰好就是触发的那几个编号。
- 诊断结果里有 83 个三位以上小数的数、5 段说明文字，在产物里都是 **0 次**。
- 产物里没有 `price_levels`、`stop`、`take_profit`、`cost`、`pnl`、`unrealized`、`shares`、`sell_zone`、`trailing` 这些字段名。

观察项：`RULE_RE` 允许编号里带数字。像 `R1_atr_stop_11_8765`、`R1_cost_123457` 这样的编号能过白名单，照样发布（A3、A4）。真实的编号来自 `exits/rules.py` 里写死的 R1–R9，不是用户输入，所以现在不是泄漏路径。要更严，可以改成只认 `exits/rules.py` 里登记过的编号。

### 6.3 install.sh [已核实]

复现：`bash ~/c3_scratch/judge_b6/i1.sh`，结果在 `out/i1.txt`。

- **dry-run 零改动**：缺省和 `--with-patches` 两种，都在只读沙盒里跑，PATH 垫片记录外部命令。实际执行的只有 `patch -p1 -F0 --dry-run --silent -d …/qm-t035` 和 `basename`；`mkdir`、`install`、`systemctl`、`patch` 都只是打印出来。前后比较了 `qm-t035` 的 `cron_daily_shadow.sh`（sha256 `e545d72e…`、mtime、inode）、`qm-t035` 和 `qmv2-integration` 的 `git status`、我的 worktree、`~/.config/systemd/user` 的完整列表、`~/.config/qmm` 和 `~/qm_app`（都不存在）、`crontab -l` 的哈希：**完全相同**。
- **`-F0` 没有遗漏**：`install.sh` 里调 `patch` 的地方一共 3 处（检查、反向检查、真打），都带 `-F0`。`deploy/` 和 `scripts/` 下没有别的地方调 `patch`。只剩 qm-t035 这一个补丁，另外三个移到了 `patches/retired/`。
- **模糊匹配被拒**：把副本里的 `KEEP=3` 改成 `KEEP=4`。不带 `-F0` 的 `patch --dry-run` 报 “succeeded with fuzz 2”；`install.sh` 报 **[打不上]**；`--apply --with-patches` 返回 rc 4、“一个都没有打”，副本字节不变。干净的副本报 [能干净打上]；已经打过的报 [已经打过]。
- **假环境里 `--apply --with-patches`**：配置目录 700，`gateway.env` 600，`systemctl` 是假的。实际做了：建单元目录、装两个单元文件（644）、一次 `daemon-reload`、用 `-F0` 打补丁。结果与手工 `patch -F0` 逐字节相同，`bash -n` 通过。再跑一次报 [已经打过]。

### 6.4 知情项（不作为条件）

1. **索引文件的权限位**（第 1 节）：umask 002 下新代码写的是 0644，旧代码是 0664。想做到字节以外也完全不变，可以把 `os.open` 的 mode 改成 `0o666`，交给 umask 决定。
2. **网关不认 `Transfer-Encoding`**：分块请求的正文按空处理，剩下的字节被当成下一个请求解析。前面有 nginx 时 nginx 会先把分块解开，所以不构成走私；直接连网关时，攻击者本来就控制着这条连接。建议遇到 `Transfer-Encoding` 直接回 501 或 411，并带 code。
3. **显式 `HTTP/0.9` 的请求**，正常路由的响应没有状态行（正文里有 code）；两个词的 HTTP/0.9 GET 会一直等请求头，直到 15 秒超时。前面有 nginx 时都碰不到。
4. **`install.sh --apply --with-patches` 遇到补丁打不上时**，单元文件已经装好、`daemon-reload` 已经做了，然后才说“一个补丁都没有打”。补丁检查应该放在装单元之前。单元没有 enable，影响很小。
5. **qm-t035 的补丁**（只有加 `--with-patches` 才打）在夜间脚本末尾直接后台调 `mobile_export.sh`，没有先 `--enabled-check`。开关关着时，每晚仍会起一个进程，并往 `mobile_export.log` 写一行 “disabled”。“开关关闭时零副作用”只对仓库里的两处触发成立。
6. B5 留下的 `ep` E1d'（行业字段是路径样式时原样输出）、`hp` H6（SQLite 能建出 0 字节的新文件）两项都没变。
7. 两个服务器线程在客户端提前关闭时，往 stderr 打了 `BrokenPipeError` 的 traceback（socketserver 的缺省 `handle_error`）。部署后会进 journal，属于噪声。
8. **提交进 git 的密钥：没有发现。** `5966dad..dee66b6` 新增的行按私钥头、`api_key`、`secret`、`password`、`token`、常见令牌前缀、URL 扫过，0 条命中；也没有新增 `.pem`、`.key`、`.env` 一类文件。

---

## 7. 合入时机与检查清单

### 7.1 变异

**我自己的 31 个变异：抓住 25 个，存活 6 个。** 全部在 `wt/mut` 上做：每次改一处，跑相关的开发者测试文件（`-x`），再 `git checkout` 复原；跑完 worktree 是干净的。复现：`/home/lenovo/miniforge3/envs/quantmind/bin/python ~/c3_scratch/judge_b6/jmut.py [J01 …]`，结果在 `out/jmut.out`。

| # | 变异 | 结果 |
|---|---|---|
| J01 | `index.json` 不 `fsync` | 抓住 |
| J02 | 写 `index.json` 之前，不 `fsync` 键文件所在的目录 | 抓住 |
| J03 | 重建索引之后不 `os.sync()` | 抓住 |
| J04 | `Chain.append` 接受少换行的尾巴 | 抓住 |
| J05 | 命令行只在 `freeze` 时查尾巴 | 抓住 |
| J06 | 尾巴坏了返回 1，而不是 5 | 抓住 |
| J07 | `--main` 不带 `--confirm` 也动手修 | 抓住 |
| J08 | `.bin` 覆盖同名的已有文件 | 抓住 |
| J09 | `.bin` 写完不读回核对 | 抓住 |
| J10 | 截链之前不 `fsync` `torn/` | 抓住 |
| J11 | 短写查不出来 | 抓住 |
| J12 | 网关读链之前不查尾巴 | 抓住 |
| J13 | 网关追加时抛的 `ChainError` 不再映射成 503 | **存活**：J12 那道检查在前面先拦住了，这一处是第二道防线 |
| J14 | `--enabled-check` 永远说“开着” | 抓住 |
| J15 | `--enabled-check` 把一个**目录**也当成开关文件 | **存活**（我的 `e1.sh` 里有“开关路径是目录 → 关”这一项，能抓住 [推断]） |
| J16 | 夜间脚本去掉 `5)` 那一支 | **存活：没有任何测试真的拿 freeze 返回 5 去跑 `decision_ledger_daily.sh`**。这和条件 C1 是同一个缺口 |
| J17 | 夜间脚本的触发不经过 `--enabled-check` | 抓住 |
| J18 | `RejectError` 允许不带 code，路由 404 也不带 code | 抓住 |
| J19 | HTTP 层的错误不带 code | 抓住 |
| J20 | HEAD 的响应带正文 | **存活**（我的 `h4.py` 里“HEAD 之后紧跟 GET，帧边界要对”这一项能抓住 [推断]） |
| J21 | `rules` 允许任意文字 | 抓住 |
| J22 | `drivers` 不是数组时不抛 `PillarShapeError` | 抓住 |
| J23 | 兜底的 `except Exception` 收窄成 `KeyError` | **存活**：“任何一只票的任何错误都只拖垮这一只”没有测试，现有测试只造了 `PillarShapeError` 这一种 |
| J24 | 对账里“未知”的下限改回事件日期的最小值 | 抓住 |
| J25 | 记分牌改回按对象名排 | 抓住 |
| J26 | `pair`、`devices`、`revoke` 不查状态目录 | 抓住 |
| J27 | 旧索引目录改回只用 pid 命名 | 抓住 |
| J28 | `torn` 是文件或符号链接时也照常动手 | **存活**：没有测试 |
| J29 | 写完 intent 之后不 `fsync` 目录 | 抓住 |
| J30 | `verify` 去掉 `tail_repairs` | 抓住 |
| J31 | 写失败之后，`chain.jsonl` 停在 644 | 抓住 |

存活的 6 个里，J16、J23、J28 是真正的测试缺口，建议各补一条测试，随 C1、C2 一起做。J13、J15、J20 是冗余的防线，或者我自己的探针能覆盖。

**B5 留下的存活变异**：用 B5 原版的 `mut.py` 在 `dee66b6` 上重跑。
- M05、M12、M15、M16 **现在全部被抓住**，被抓住的分别是新加的 `test_b6_view_chain_that_cannot_be_written…`、`test_b6_c3_finishing_exactly_at_result_visible…`、`test_b6_c3_not_in_pool_and_unknown_veto_rules`。B5 的 C3 关闭。
- M17（与原式等价）、M18（不影响输出）仍然存活，与 B5 时的判断相同。
- 复现：`python ~/c3_scratch/judge_b6/tools/b5/mut.py M05 M10 M12 M15 M16 M17 M18`。

### 7.2 全量 [已核实]

```
bash ~/c3_scratch/heavy_run.sh jb6full 4G 'bash /home/lenovo/c3_scratch/judge_b6/jfull.sh'
```

`jfull.sh`：`conda activate quantmind`，在 `wt/head`，先 unset 全部 `QM_*`，`QM_V2_HOLDINGS_DB` 和 `QM_DECISION_LEDGER_DIR` 指向不存在的空目录，然后 `python -m pytest tests/v2 -m 'not integration' -q -p no:cacheprovider --no-cov`。

- 05:30:52 开跑，**2752 passed，0 failed**，54 个警告，用时 10 分 28 秒。
- 2752 = 开发者的 1315 + 1437。
- 跑完以后，那两个空目录仍然不存在。
- 开跑前确认过没有 `qm-daily-*`、`daily_shadow`、`daily_v2`、`decision_ledger_daily` 在运行。当时只有另一位 Judge 的 `jd_m_cross` pytest（已经跑完）。日志在 `~/t030_scratch/logs/capped/jb6full.log`。

另外，我的 worktree 路径不是 `qmv2-integration`，`test_mobile_deploy.py` 也全部通过。这证明部署测试不依赖检出路径。

### 7.3 合入时机

生产里会读到本次改动的定时任务：

| 时刻（悉尼） | 任务 | 日子 |
|---|---|---|
| 11:20、12:21、12:24 | `decision_ledger_daily.sh`（冻结、打分、校验） | 周一到周五 |
| 04:30、07:30 | `daily_v2.sh` | 周二到周六 |
| 00:30、01:30 | qm-t035 的 `cron_daily_shadow.sh` | 每天（不读本仓库的改动） |

**建议今天（周日 11-15）白天到晚上合入**，任何时刻都可以，最晚在周一 00:30 之前，那时 qm-t035 开始跑、机器开始忙。今天这两个 V2 任务都不跑；合入之后第一次真正用到新代码的是**周一 11:20** 的冻结。

如果错过今天，就选工作日 12:30 到第二天 04:00 之间，避开 12:24 那一次（它通常一分钟之内结束）。周五和周六晚上同样可以。

不要在 11:15–12:35、04:25–04:45、07:25–07:45 之间合入。`git` 换文件用的是新 inode，正在运行的 bash 不会读到半新半旧的脚本 [推断]，但没有必要去赌。

### 7.4 合入时的检查清单

1. 合入之前：
   - `qmv2-integration` 的 `git status --porcelain` 必须为空（我验的时候是空的）；
   - `ps` 确认没有 `decision_ledger_daily`、`daily_v2`、`qm-daily-*`、`daily_shadow`；
   - `ls ~/qm_app/export.enabled` 应当不存在；
   - `env | grep QM_MOBILE_EXPORT` 应当为空。
2. 合入方式：integration 现在在 `0f77dbf`，不能快进，要做一次合并提交。我核对过与 `dee66b6` 没有重叠的文件。合并之后的树里，`quantmind/` 和 `scripts/` 应当与 `dee66b6` 完全相同（`git diff dee66b6 HEAD -- quantmind scripts` 为空）。
3. 合入之后、11:20 之前：
   - 跑一次只读的 `python -m quantmind.v2.decision_ledger repair-tail --main`（不带 `--confirm`，只打印），应当输出 `tail_ok: true`、rc 0；
   - 再按 3.1 节的方法，在沙盒里对主链副本跑一遍 `m1.sh` 的 N1。
   - 不要在生产上跑 `verify`：它会改写 `status.json`。
4. 周一 11:20 之后：
   - `decision_ledger.log` 里应当是 `finished rc=0` 或 `rc=3`；
   - 账本目录里多出 `index/`、`index.json`、`.gitignore`，这是第一次重建索引，两版都会这样，是预期的；
   - 键文件和 `index.json` 是 0644（知情项 1）；
   - 不应出现 `torn/`。
5. 不要做的事：
   - 不建 `~/qm_app/export.enabled`，不设 `QM_MOBILE_EXPORT=1`；
   - 不跑 `install.sh --apply`、`--with-patches`；
   - 不启动网关；
   - 不改 crontab。
   这些各有各的门（B4 到 B6 的条件），合入不等于开门。
6. 条件 C1 处理完之前，值班规则里不要写“rc 5 → 去跑 repair-tail”；半行时脚本报的是 rc 4。C2 处理完之前，真的需要 `repair-tail --main` 时要盯着它一次跑完，跑完之前不要让冻结运行（可以临时注释掉 crontab 里那三行，或者在修复期间手工持有 `decision_ledger.lock`）。

---

## 8. 开发者自报逐项核对

| 自报 | 核对 |
|---|---|
| B4 C1：键文件和目录先 `fsync`，再写 `index.json`；`index.json` 先写临时文件、落盘、再改名；重建之后调 `os.sync()`；手删键文件仍查不出，由 `verify` 兜底 | 属实（4.5，变异 J01、J02、J03） |
| B4 C2：W19 的两阶段已经覆盖；按 W20 截链之前对 `torn/` 做两次 `fsync` | 属实（4.4、probe_b4 E3b、22 passed） |
| B4 C3：`TailError`；`freeze`、`score`、`act` 返回 rc 5，什么都不写，`status.json` 不变；每日脚本原样报 rc 5；网关 503 `ledger`；恢复只有 `repair-tail --main --confirm` 一个入口 | **基本属实，有一处不属实**：半行时每日脚本报的是 rc 4（条件 C1）。其余都核实了（4.1、4.3）；网关见开发者测试和变异 J12、J13 |
| J10、J11：读回核对；用硬链接改名，不覆盖 | 属实（变异 J08、J09） |
| B4 C4、C5：三个补丁变成正常提交；`--enabled-check` 关着时零副作用；`install.sh` 只打 qm-t035 一个补丁，一律带 `-F0` | 属实（3.4、6.3）。知情项 4、5 |
| 4xx 全部带 code | 属实（6.1）；HEAD 按协议本来就不带正文 |
| 部署测试不依赖检出路径 | 属实：在 `judge_b6/wt/head` 路径下全部通过 |
| B5 C1：drivers 不是数组时只降级这一只票；ep.py 的 E2 FAIL 是探针的假设不同 | **属实**（第 5 节 `e2x.py`） |
| B5 C2：“未知”的下限改为 `cron.log` 第一行 | 属实（ep E5d 通过） |
| B5 C3：补了四条测试 | 属实：M05、M12、M15、M16 现在都被抓住（7.1） |
| B5 C4：`pair`、`devices`、`revoke` 也做同样的检查 | 属实（gp.py 通过，变异 J26） |
| 记分牌按前瞻起点日期排序 | 属实 [读代码]，变异 J25 |
| hr-2 只多一个 `rules`；价位、浮动比例、规则说明文字都不补 | 属实（6.2）；观察项：编号允许带数字 |
| 全量 1315 + 1437 = 2752 passed | 属实（7.2） |
| 变异 31 个全部抓住 | 开发者的 31 个没有逐个重跑。我自己的 31 个抓住 25 个，存活的 J16、J23、J28 是测试缺口（7.1） |
| 预登记：`ab0e842`、`be31943` 是纯文档，并且早于代码 | 属实：`ab0e842`（01:37:48）只改 `D1_decision_ledger.md`，+57 −0，它的树里没有 `TailError`，代码提交 `6fb8933` 在 01:46:23；`be31943`（04:49:12）只改同一个文件，+13 −0，它的树里没有 `hr-2`，代码提交 `092ed53` 在 04:56:30。`5966dad..dee66b6` 对这个文件 0 行删除。`092ed53`、`fc74ecc`、`dee66b6` 三个提交的时间戳完全相同（04:56:30），只能核实先后顺序 |

---

## 9. 规矩遵守

- 没有打开、列出或创建 `~/.local/share/quantmind/personal/`。所有探针的审计钩子都是 0 次。
- 只写了以下几处：
  - `~/c3_scratch/judge_b6/`（脚本、探针、副本、输出）；
  - 自建的 worktree `judge_b6/wt/{head,int,mut}`，它们登记在主仓库的 `.git/worktrees/` 下。验完都是干净的：变异用 `git checkout` 复原过，`run_rt.sh` 临时放进去的测试文件已经删掉；
  - 本报告。
- 范围之外的落点，如实写在这里：
  - `heavy_run.sh` 按任务书的要求，把日志写到 `~/t030_scratch/logs/capped/jb6full.{log,rc}`；
  - 探针在 `/dev/shm` 下建过 `jb6-hr2-*` 临时目录，已经删掉；
  - 核对文件重叠时在 `/tmp` 下写过两个用完就删的文件列表。
- 生产只做了只读访问：复制了主链的三个文件（前后哈希、inode、mtime 都相同）；读了 `cron.log`、交易日历、`crontab -l`、`qm-t035` 的脚本。所有会写的命令都在只读沙盒或 overlay 里跑，生产目录在挂载层面就是只读的。
- 没有改任何仓库：没有 commit、push、merge、stash；`git merge-tree` 用的是旧的、不写对象的那种形式。没有改 crontab，没有重启、也没有向任何 qm-* 单元发信号，没有调用外部模型，网关只听过 127.0.0.1。
- 没有碰 `qm-u16-t054ext`，没有读 U16 的结果、汇总和日志，没有读 holdout8 结果，没有读 `llm_external/ledger/`，没有跑 `v2_health.sh`。在 3.3 节的 overlay 里，`ls` 列 `line_a_v2/v2/` 时目录名里出现过 `u16_t054`、`llm_external`，我没有进入这两个目录。
