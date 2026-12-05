<!-- 代录说明：本文件由主控从 外援产出/Judge_8780防转储_20261116.md 原样代录（2026-12-06）。8780 防转储的首轮 Judge 记录，R-1 建议合进 integration，即本次合入。 -->

# Judge：8780 和日任务入口的防转储（t/035-nodump，2026-11-16）

## 被验对象

生产 Line A 仓库 `~/projects/qm-t035` 的分支 `t/035-nodump`，从 `5fbf987` 拉出：

| 提交 | 内容 | 时间 |
|---|---|---|
| 35f6ee0 | 计划文档 | 20:15 |
| 300631f | 代码和测试 | 20:24 |
| d0192e0 | exec 审计记录 | 20:31 |

## 我做了什么、在哪里做的

**工作树。** 我自己的工作树在 `~/c3_scratch/judge_nodump/`：`wt` 在 d0192e0，`base` 在 5fbf987，两个都干净。

**生产检出没有动。** `~/projects/qm-t035` 仍在 `t/035-line-a-v2-p0`，HEAD 是 5fbf987，已跟踪的文件没有改动。13 个未跟踪文件是原来就有的 T-036 证据，不是我留下的。

**时段。**
- 悉尼时间 00:38–01:00：只读代码，做导入层面的 exec 审计。
- 05:10–05:55：回归测试，经过 `heavy_run.sh` 限制在 4G 内存。
- 05:55：崩溃测试。

两个禁跑时段（00:30–05:00、11:15–12:35）都没有碰。

**没做的事。** 没有部署，没有重启，没有动生产 8780（测试期间它没有在监听）。主检出只读，没有改。

**脚本**都在 `~/c3_scratch/judge_nodump/`：`static.sh`、`hosts.sh`、`exec_audit.py`、`exec_audit2.py`、`crash8780.sh`、`crash_wrap.sh`、`tests.sh`。

## 1. 结论：通过

这次只是一行入口改动加一个标准库小模块，做到了它声称的事：
- 5 个入口在 `main()` 的第一行关掉内存转储；
- 我让进程真的崩溃了 6 次，都没有产生转储；
- 冻结文件没有改动；
- 回归没有新增失败。

**没有阻塞项。** 但有一点主控必须知道：**qm-t035 上的 8780 本来就不持有个人持仓**（见 2.6 节）。真正持有个人持仓的，是从 `v2/integration` 启动的 8780。这个分支要合进 `v2/integration` 并在那里重启，才算真正保护到个人持仓（R-1）。

## 2. 核实

### 2.1 入口清单：完整，"不加"的理由成立

**加了的。** `static.sh` 列出了 `quantmind/` 下全部 27 个 `__main__` 入口。加了 `harden` 的正好是会读纸面账户的 5 个：`api_server`、`formal`、`ledger`、`brain`、`claude_brain`。测试用 AST 检查过，`harden` 就是这 5 个 `main()` 里的第一条语句。

**常驻服务。** 只有下面几个：

| 服务 | 端口和启动方式 | 加没加 | 理由 |
|---|---|---|---|
| `api_server`（8780） | 127.0.0.1 | 加了 | 读纸面账户 |
| `local2b_server` | 127.0.0.1 | 没加 | 只有模型权重和公告标题 |
| `mcp_server` | stdio | 没加 | 只读研究工具，不碰持仓 |
| 旧的 `app/api/server.py`（8000） | — | 没加 | 由主检出运行，不在本分支范围 |

**日任务里的 `-m` 入口。** 加了的是 `formal`、`ledger`、`claude_brain`；没加的是 `pipeline`、`claude_research`、`snapshot` 和 `p4.x4_*`。

**`pipeline` 不加，结论成立，但开发者文档里的说法要更正。** 文档写它"没有本金"，这不准确：`pipeline` 的周报里有容量情景，用的是 `f8_books` 的固定规模档 1e5、1e6、1e7。不过这些档位和 `formal` 的"10 万、100 万、1000 万元档"一样，都是写死的情景值，不是用户的真实规模。所以不加的结论成立，只是文档措辞要改（R-4）。

**`scripts/` 下。** 只有一次性的 `u23_dry_run.py` 会读账户，不是生产入口。

**整条 Line A 都没有个人数据。** `formal` 的三个资金档是写死的情景（`formal.py:204`）。所以 Line A 上的进程全都只有纸面账户。这次给它们加防转储，属于纵深防御。

### 2.2 `QM_NODUMP=0` 会不会在生产里被误设：目前不会

**在哪里出现。** 我在以下地方查找 `QM_NODUMP`：
- 分支代码：只在 `nodump.py`、`tests/conftest.py`、`tests/test_nodump.py` 里出现；
- crontab：29 行，没有；
- `~/.config/systemd`、`~/.config/qmm`：没有；
- 两个仓库的 `.claude/launch.json`、`D:\MCS_26S2课程资料\.claude\launch.json`：没有；
- `~/.bashrc`、`~/.profile`：没有。

**conftest 怎么用它。** 用的是 `monkeypatch.setenv`，每个测试结束后自动恢复，只影响 pytest 进程本身，以及测试里起的子进程。

**判断条件。** 只有值恰好是 `"0"` 才跳过关转储。测试核对过：`1`、空串、`off`、`false` 都照常关掉。

**残留风险。**
- 有人为了排障在交互式 shell 里 `export QM_NODUMP=0`，之后又从同一个 shell 重启 8780。这种情况下，每次启动会记一条警告（我实测时日志里有 `warn=1`）。文档第 10 节的重启命令也会去查日志里的这条警告。
- 建议把这个状态放进 `/api/health` 或启动时打出的那一行，便于监控（R-3）。

### 2.3 "prctl 失败只警告、照常运行"：取舍合理

**对 Line A 合理。**
- 进程里只有写死档位的纸面账户；
- 同样的内容本来就以明文放在 `data/line_a_v2/`；
- 8780 和日任务停摆的代价远大于少一份转储的收益。

**警告看得到。** 警告走标准库 `logging`。没有配置日志时，由 Python 的兜底处理器打到标准错误，nohup 会把它写进 8780 的日志。我实测设 `QM_NODUMP=0` 时，日志里正好有一条。

**合进 `v2/integration` 之后要重新评估。** 那时同一个进程会挂上 `/api/v2/holdings`，里面是个人持仓。手机网关的做法是"关不掉转储就不发金额"。主控可以决定 v2 的个人持仓路由要不要照此办理，或者至少在 `/api/v2/meta` 里标出来（R-2）。prctl 在这台机器上实测可用，失败的概率很低。

### 2.4 我亲手让进程崩溃：6 次都没有产生转储

**怎么做的。** `crash8780.sh` 用 qm-gpu 环境，`PYTHONPATH` 指向我的 `wt`，在 127.0.0.1 的随机端口起 `-m quantmind.line_a.api_server`。只请求 `/api/health`，不碰任何账本接口。转储数量是在 WSL 一侧前后比较 `wsl-crashes` 的文件名得出的。

| 情形 | 结果 |
|---|---|
| api_server（端口 37129）：health 200，`/proc/<pid>/status` 属主是 root，`kill -SEGV` | rc 139，**没有转储** |
| api_server（端口 44571）：加 `-X faulthandler`，`kill -ABRT` | rc 134，faulthandler 只打出帧信息，**没有转储** |
| **对照**：api_server（端口 41417）加 `QM_NODUMP=0`，属主是 lenovo，日志里有 1 条警告 | **产生了一个 270 MB 的转储** |
| `formal`、`ledger`、`brain`、`claude_brain`：在 `harden` 之后、解析参数的地方做空指针解引用。崩溃时 `PR_GET_DUMPABLE` 都是 0 | rc 139，**都没有转储** |

前后对比：`wsl-crashes` 原来 1 个文件，测完 2 个，新增的那个正是对照产生的 `wsl-crash-…-qm-gpu_bin_python3.11-11.dmp`（2.7 亿字节）。我已按文件名删除，现在仍是 1 个。原有的那个文件我没有打开。

测试期间生产 8780 没有在监听，结束后也没有遗留的 `api_server` 进程。

这个对照说明：不关转储的话，8780 一次崩溃就会在 Windows 一侧留下约 270 MB 的明文内存镜像。

### 2.5 冻结文件：没有改动

- `git diff --stat 5fbf987 d0192e0 -- quantmind/execution/nav_engine.py quantmind/backtest/wf_costs.py quantmind/line_a/sim_account.py docs/work/evidence/T-030` 的输出为空。
- 分支一共只改了 10 个文件：1 个文档、`quantmind/common/` 下 2 个新文件、5 个入口、`tests/conftest.py`、`tests/test_nodump.py`。

### 2.6 exec 审计，以及 8780 里到底有没有个人持仓

**exec 审计：与开发者的记录一致。** 用 `exec_audit.py` 和 `exec_audit2.py` 加审计钩子跑，不调用任何接口函数：
- 导入 `api_server`、请求 `/api/health`：没有任何 exec。
- 把 `api_server.py` 里提到的全部 `quantmind` 模块（含函数里的延迟导入）都导入一遍，共载入 23 个模块。源码里都没有 `subprocess`、`os.exec*`、`os.system`、`os.fork`、`multiprocessing`。
- 唯一一次 exec 是导入 `quantmind.line_a.ledger` 时，`numpy.testing` 跑了一次 `lscpu`，不带任何数据。
- `uvicorn.run(app, host="127.0.0.1", port=a.port, log_level="info")` 没有开 reload，也没有多个 worker。
- `brain`、`claude_brain` 会 exec `powershell.exe` 读 API 密钥。命令是固定字符串（`harness/llm.py:130`、`claude_llm.py:108`），不带持仓。这个子进程是 Windows 进程，不受 WSL 的 core_pattern 管。

**8780 里有没有 v2 的个人持仓：按现在 launch.json 的配置，没有。**
- `D:\MCS_26S2课程资料\.claude\launch.json` 里 `quantmind-api` 的配置是：`PYTHONPATH=/home/lenovo/projects/qm-t035`、qm-gpu 环境、`-m quantmind.line_a.api_server --port 8780`。
- qm-t035 没有 `quantmind/v2` 目录，`api_server.py` 里没有 `_mount_v2`，37 条路由里没有一条 `/v2`。
- `python -m` 会把当前目录放在 `sys.path` 最前面。这里的当前目录是 `D:\MCS_26S2课程资料`，它下面的 `quantmind` 目录没有 `__init__.py`，只会被当成命名空间包的一部分，最终加载的仍是 qm-t035 里的正式包。
- `quantmind/line_a` 里唯一提到个人目录的，是 `claude_llm.py` 用来拦截个人数据的标记表。

**但要注意（R-1）。**
- 桌面前端 `D:\MCS_26S2课程资料\quantmind\frontend` 没有调用 `/api/v2`；
- 可是 `frontend_v2dev`、`frontend_v2dev_delta` 默认把 `/api/v2/holdings` 代理到 127.0.0.1:8780。

也就是说，只要用户为了 v2 桌面页面从 `qmv2-integration` 起 8780，那个进程里就有全部个人持仓，而它没有这次的防护。开发者文档第 2 节写明了这一点，需要尽快合进 `v2/integration`，并和 `quantmind/v2/nodump.py` 合并成一份。

### 2.7 主检出里用 `--host 0.0.0.0` 的旧脚本（只读核实）

`git grep` 只看已跟踪的文件，开发者说的 4 个脚本都核实到了：

| 文件 | 位置 | 内容 |
|---|---|---|
| `start_all.sh` | 第 30 行 | uvicorn 8000 `--host 0.0.0.0` |
| `start_all.sh` | 第 52 行 | streamlit `--server.address 0.0.0.0` |
| `start_api.sh` | 第 26 行 | uvicorn 8000 `--host 0.0.0.0` |
| `启动QuantMind.bat` | 第 26 行 | API |
| `启动QuantMind.bat` | 第 32 行 | UI |
| `启动QuantMind.ps1` | 第 29、37 行 | uvicorn `--host 0.0.0.0` |
| `启动QuantMind.ps1` | 第 31、42 行 | streamlit `0.0.0.0` |

- `tests/conftest.py:50` 里出现的 `0.0.0.0` 只是本机地址集合里的一项，不算。
- qm-t035 和 qmv2-integration 里也有这 4 个文件的相同副本。
- 现在没有任何进程监听 0.0.0.0。
- `.wslconfig` 没有设 `networkingMode`，用的是默认的 NAT。在 NAT 模式下，WSL 里监听 0.0.0.0 默认只会被转发到 Windows 本机，局域网访问不到。不过一旦改成镜像网络或者加了端口代理，就会暴露出去。
- 建议改成 127.0.0.1（R-5）。按要求我没有改主检出。

### 2.8 回归

我跑的是针对这次改动的那部分测试，不是全量：`tests/test_line_a_*.py` 全部 22 个文件，分支上另加 `tests/test_nodump.py`。

| | 用例数 | 失败 |
|---|---|---|
| 5fbf987 | 700 | 0 |
| d0192e0 | 729（多出的 29 项都来自 `test_nodump`） | 0 |

新增失败 0 个，基线里有、分支上消失的用例 0 个。

开发者说的"基线和分支各有 2 个失败"指的是全量测试，我没有跑全量，所以这一条没有复核。

## 3. 建议项（都不挡合入）

| # | 级别 | 建议 |
|---|---|---|
| R-1 | 尽快 | 把这个分支合进 `v2/integration`，在那里重启 8780，并和 `quantmind/v2/nodump.py` 合并成一份（例如让 v2 版从 `quantmind.common.nodump` 导入）。只有那个 8780 进程里有个人持仓 |
| R-2 | P3 | 合进 v2 之后，由主控决定 `/api/v2/holdings` 一类个人持仓路由在进程可转储时要不要拒绝服务（手机网关是拒绝的），或者至少在接口里标出来 |
| R-3 | P3 | 把 `core_dumps: off/on` 放进 `/api/health` 或启动时打出的那一行，误设 `QM_NODUMP=0` 时监控能看到 |
| R-4 | P3 | 计划文档的入口表里，把 `pipeline` 的"没有本金"改为"只有写死的容量情景档位（1e5、1e6、1e7），没有真实规模" |
| R-5 | P3 | 另开任务，把主检出（以及两个副本）里 4 个旧脚本的 `0.0.0.0` 改成 127.0.0.1 |


---

## 复核（e76337c，第二轮：R-3、R-4、R-5）

被验提交是 `t/035-nodump` 上 d0192e0 之后的三个：

| 提交 | 内容 | 时间 |
|---|---|---|
| 31417b4 | 第二轮计划，文档 | 06:01 |
| fc089a9 | 代码 | 06:03 |
| e76337c | 只改测试 | 10:13 |

**现场。**
- 我的 `wt` 在 e76337c，`base` 在 5fbf987，两个都干净。
- 变异用的临时工作树已移除。
- 生产检出 `qm-t035` 没有动：仍在 `t/035-line-a-v2-p0` 的 5fbf987，已跟踪的文件没有改动。
- 回归和变异在悉尼时间 12:36 之后跑，13:36–13:40 完成。

### 2-1. 结论：通过

### 2-2. 逐项核实

**`/api/health` 的 `core_dumps` 字段：每次请求都现查。**
- 代码是 `"off" if nodump.is_off() else "on"`。原来的三个键都还在。
- 开发者的测试覆盖了四种情形：经 main 启动时是 off；设 `QM_NODUMP=0` 时是 on；prctl 失败时是 on；启动后又改回可转储时是 on。
- 下面三个变异都被杀死，说明这几个测试是真正起作用的：
  - T01：改成读 `attempted()` 而不是现查；
  - T02：写死 off；
  - T10：api_server 不调 harden。

**`nodump.attempted()`。**
- 没调用过 harden 时返回 None；harden 一开始先记 False，成功后才记 True。
- 下面三个变异都被杀死：
  - T03：harden 开头不记 False；
  - T04：`attempted` 永远返回 True；
  - T08：成功时不记 True。
- 在 Line A 这一侧，它只被记录，不参与任何判断。

**4 个启动脚本：9 处 `0.0.0.0` 都改成了 127.0.0.1。**
- 共 9 处：`start_all.sh` 2 处，`start_api.sh` 1 处，`启动QuantMind.bat` 2 处，`启动QuantMind.ps1` 4 处。
- 我分别改回其中三处（T06、T07、T09，`.bat` 和 `.ps1` 保留原来的 CRLF 行尾），每一次都被 `test_legacy_start_scripts_bind_to_loopback_only` 抓到。
- **但这次改动在实际运行时不会生效。** 这 4 个脚本里写的是 `cd /home/lenovo/projects/quantmind`，用户实际运行的是主检出里那几个同名文件，而主检出这次没有改。想真正生效，需要另开任务改主检出（R2-1）。

**`pipeline` 的措辞。** 用第 12 节第 1 条追加更正，原表没有删，属于只增不删。

**测试夹具的修复（e76337c）。** 每个测试开始时，conftest 把 `_attempted` 清回 None。变异 T05 去掉这一步，`test_pytest_process_itself_stays_dumpable` 和"一个测试里的 harden 不泄漏到下一个测试"这两条测试就失败。这次修复是否会掩盖真实问题，我在集成线的报告第 5 节里专门分析了，结论是不会。

### 2-3. 回归和变异

**回归**：22 个 `test_line_a_*` 文件，加 `test_nodump.py`。

| | 用例数 | 失败 |
|---|---|---|
| 5fbf987 | 700 | 0 |
| e76337c | 738 | 0 |

新增失败 0 个。

**变异**：T01 到 T10 共 10 个，全部杀死。

### 2-4. 合并时要注意（R2-2）

- 我在临时工作树里把 `t/035-nodump` 合进 integration 的 1f4f0d5，没有冲突（详见集成线报告第 4 节）。
- 但这样合会一起带进 **61 个提交**，其中 55 个和 nodump 无关（T-054、U23、日常可靠性、T-056 等），都是 `t/035` 这条线上还没进 integration 的东西。
- 另一方面，`v2/nodump-integ` 已经把同样的 nodump 改动，按 integration 的代码基础重新做了一遍。

建议：
- `t/035-nodump` 只快进合并到生产检出 `qm-t035`；
- integration 这一侧只合 `v2/nodump-integ`；
- `t/035` 这条线什么时候进 integration，由主控另外决定，不要借这次 nodump 一起带进去。

### 2-5. 建议项

| # | 建议 |
|---|---|
| R2-1 | 另开任务，把主检出里的 4 个启动脚本也改成只监听 127.0.0.1（P3） |
| R2-2 | 不要把 `t/035-nodump` 合进 integration，原因见 2-4 节（合并流程上的提醒） |
