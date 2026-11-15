# 常驻进程和读账户的批处理入口关掉内存转储（分支 `t/035-nodump`）

日期：2026-11-15。基线：`t/035-line-a-v2-p0` 的 `5fbf987`。本文先于代码提交；代码提交之后如有出入，以文末“实现记录”一节为准（只追加）。

## 1. 为什么

WSL 的 `core_pattern` 是管道（`|/wsl-capture-crash …`）。进程原生崩溃（SIGSEGV、SIGABRT 等）时，内核把整个进程内存交给管道那头，
以明文落到 Windows 的 `%TEMP%\wsl-crashes`。这个目录不加密、不在备份和清理的范围内。管道式的 `core_pattern` 不看 `RLIMIT_CORE`，
所以 `ulimit -c 0`、systemd 的 `LimitCORE=0` 都挡不住；只有进程自己调用 `prctl(PR_SET_DUMPABLE, 0)`，内核才不为它生成转储。

来由：《QuantMind手机App_Judge_C12后端金额_20261115》复核一节 R.8。手机网关和持仓任务已经在 `v2/app-amounts` 上处理（`quantmind/v2/nodump.py`）；
桌面接口 8780 和每天读账户的批处理入口没有任何防护。8780 加载 pandas、numpy、pyarrow 等大量 C 扩展、常驻时间长，原生崩溃的机会比网关大。
OOM 杀进程用的是 SIGKILL，不产生转储，不在这里讨论。

## 2. 这个分支里各进程手里有什么（先说清楚范围）

`t/035-line-a-v2-p0` 上没有 `quantmind/v2`，也不读个人持仓库。这条线上进程内存里的“账户”是**纸面账户**：
正式荐股跟踪账户（三个资金档的本金、每天的持仓股数、成本、市值、盈亏、明天的委托）和 T-052 模拟账户，来自 `data/line_a_v2/ledger/` 和 `formal`。

**个人持仓库、真实本金、账户名只在 V2 的接口里**（`quantmind/v2/api/holdings.py` 等），它们由 `v2/integration` 上的同一个
`quantmind/line_a/api_server.py` 挂载（文件末尾 `_mount_v2(app)`，`main()` 与本分支相同）。所以：

- 本分支把防护加在 `api_server.main()` 里。**只有用带这次改动的代码启动 8780，才有防护。**
- 如果生产的 8780 是从 `v2/integration` 的工作树启动的（它才有 `/api/v2/holdings`），需要把本分支合进 `v2/integration` 之后再重启；
  只部署 `qm-t035` 不会保护那个进程。合并时 `api_server.py` 的 `main()` 两边改的不是同一行，预期没有冲突。
- `v2/app-amounts` 合入之后，`quantmind/v2/nodump.py` 和这里的 `quantmind/common/nodump.py` 会同时存在。两者实现相同；
  合并之后建议让 `quantmind/v2/nodump.py` 改为从 `quantmind.common.nodump` 取 `disable`、`is_off`（另开任务，不在本分支做）。

2026-11-15 20:2x（悉尼）实测：127.0.0.1:8780 没有监听，没有 `api_server` 进程。所以无法从正在运行的进程确认生产用的是哪个工作树。

## 3. 改动

1. 新增 `quantmind/common/nodump.py`（只用标准库，从 `v2/app-amounts` 的 `quantmind/v2/nodump.py` 移植）：
   - `disable()`：调用 `prctl(PR_SET_DUMPABLE, 0)`，再用 `PR_GET_DUMPABLE` 回读，是 0 才返回 True；
   - `is_off()`：现在是不是不可转储；
   - `harden(who)`：给入口用。成功返回 True；失败**只记一条警告**（标准库 `logging`，没有配置日志时落到标准错误），返回 False，**绝不抛异常**。
     环境变量 `QM_NODUMP=0` 时不调用 `prctl`，记一条警告后返回 False（排障时要用 py-spy、gdb 或确实需要转储时临时用）。
2. 下面第 4 节“加”的入口在 `main()` 的第一行调用 `harden(...)`，在解析参数、读任何文件之前。模块导入时不调用（测试进程导入这些模块不会被改成不可转储）。
3. 不改任何交易、记账、打分逻辑。冻结文件（T-030 builders、`quantmind/execution/nav_engine.py`、`quantmind/backtest/wf_costs.py`、`quantmind/line_a/sim_account.py`）一个字节不动。

## 4. 入口清单

用 `git grep -n -l '__name__ == .__main__.'`、`git grep -n 'uvicorn\|mcp.run\|serve_forever'` 和 `scripts/line_a/daily_shadow.sh` 里的 `-m quantmind.line_a.*` 找出来的。

| 入口 | 常驻 | 手里有什么 | 加不加 | 理由 |
|---|---|---|---|---|
| `quantmind/line_a/api_server.py` `main()`（8780） | 是 | 纸面账户账本（本金档、持仓、成交、盈亏）；在 `v2/integration` 上还有个人持仓库的全部内容 | **加** | 常驻、C 扩展多，是 R.8 点名的进程 |
| `quantmind/line_a/formal.py` `main()` | 否，每天一次 | 三个资金档的纸面账户：本金、持仓、明天的委托；`--with-brain` 时在同一个进程里跑大脑 | **加** | 整个账户在内存里；一行，不影响结果 |
| `quantmind/line_a/ledger.py` `main()` | 否，每天一次 | 纸面账户逐日持仓、逐笔成交、现金 | **加** | 同上 |
| `quantmind/line_a/brain.py` `main()` | 否 | `formal_plan`（纸面账户的本金和持仓）进提示词 | **加** | 同上 |
| `quantmind/line_a/claude_brain.py` `main()` | 否 | 同上（到 2026-11-30 的临时路径） | **加** | 同上 |
| `quantmind/line_a/pipeline.py` `main()`（`day`、`books`、`research`） | 否 | 打分、候选、按权重记的影子账本（没有本金、没有账户） | 不加 | 不接触账户和本金；它是日任务的核心步骤，这次不动 |
| `quantmind/line_a/claude_research.py`、`f6_research` | 否 | 研究材料；研究路径的隐私检查不许带纸面账户字段 | 不加 | 不接触持仓 |
| `quantmind/line_a/mcp_server.py`（stdio，Agent 应用开着时常驻） | 是 | 只读研究工具；文档写明不提供账户、持仓 | 不加 | 不接触持仓 |
| `quantmind/line_a/local2b_server.py`（本机 2B 模型服务） | 是 | 模型权重、公告标题 | 不加 | 不接触持仓；显卡进程的崩溃现场对排障有用 |
| `quantmind/line_a/snapshot.py`、`scripts/data_pipeline/*`、`docs/work/evidence/*` | 否 | 行情、财报、公告 | 不加 | 公开数据 |
| `scripts/line_a/run_*.py`、`u23_sim.py`、`t054_*` | 否 | 一次性的实验和模拟 | 不加 | 不是生产入口 |
| `app/api/server.py`（旧接口 8000）、`quantmind/ui`、`scripts/paper_trading_sim.py`、`scripts/update_sim_strategy.py`、`scripts/track_realized_pnl.py` | 视情况 | 旧的模拟盘 | 不加 | crontab 从主检出 `~/projects/quantmind` 运行它们，本分支的改动到不了那里；主检出不在这次范围内。列在这里是为了不漏报 |
| `frontend/live_runner.ts` 的 `health_audit`（node 用 exec 起 `python -c "from quantmind.line_a.api_server import app …"`） | 否 | 只读行情面板的最后一根 K 线 | 不加 | 不经过 `main()`，不读账本；见第 6 节 |

## 5. prctl 失败时：只警告，进程照常运行

手机网关的金额路由在进程可转储时拒绝服务（回答 `missing`），这里不这样做，理由：

- 8780 是桌面前端唯一的数据来源，日任务的 `formal`、`ledger` 是每天要出的产物。为了一道纵深防御而让它们不可用，代价是生产停摆；
  而它们手里的内容本来就以明文放在本机磁盘上（`data/line_a_v2/`、个人持仓库），用户本人在桌面上也看得到。转储只是多一份副本。
- 手机网关的金额路由是新开的、可选的、通往外网设备的出口，关掉它旧功能一个字节不变，所以那里“关不掉转储就不发”几乎没有代价。
- 所以这里的规则是：能关就关；关不掉记一条警告（运维从日志里能看到），其余照旧。

## 6. exec 出来的子进程

`prctl(PR_SET_DUMPABLE, 0)` 对线程和 fork 出来的子进程有效，**execve 之后恢复成可转储**（Judge 在 C12 复核里实测过）。所以要看这些入口会不会 exec 子进程、交给它什么：

- `api_server`：`uvicorn.run(app, …)` 在本进程里跑，不开 `--reload`、不开 `--workers`，不 exec。它能走到的模块（`api_analytics`、`ledger.accounts`、
  `harness.tools_more`、`harness.verifier`、`sim_account`、`wf_costs`）里没有 `subprocess`、`os.exec*`、`os.system`、`multiprocessing`。**8780 没有通过 exec 启动的子进程。**
- `formal --with-brain`、`brain`、`claude_brain`：`harness/llm.py`、`harness/claude_llm.py` 会 exec `powershell.exe` 读 API 密钥。
  命令行是固定的字符串（只有环境变量名），子进程不接收持仓；它的标准输出是密钥，回到父进程。**不带持仓，但要记住这个子进程是可转储的。**
- `gpu_lease.py` 会 exec `nvidia-smi`、`ollama`：不带持仓。`pipeline.py` 会 exec `git`：不带持仓，而且 `pipeline` 这次没有加。
- `frontend/live_runner.ts` 起的 `python -c` 不经过 `main()`，是可转储的；它不读账本。
- `v2/integration` 上 8780 多出的 V2 模块：只读核对了 `quantmind/v2/api`、`holdings`、`assistant`、`exits`、`decision_ledger`，
  exec 只有 `decision_ledger/freeze.py` 的 `git rev-parse`（不带持仓）和 `assistant/versions_eval.py` 的 `git show`（评测脚本，不在接口路径上）。合并时需要再核对一次。

规则：不能把持仓或本金交给 exec 出来的子进程（命令行参数、环境变量、管道、临时文件都不行）。

## 7. 副作用（部署前要知道）

进程不可转储之后，`/proc/<pid>/` 下的文件属主变成 root：同一个用户也读不了它的 `fd`、`cwd`、`exe`、`environ`、`maps`，也不能用 py-spy、gdb、strace 附着。

- `ss -ltnp`、`ps`、`/proc/<pid>/stat`、`/proc/<pid>/status`、`systemctl` 的内存统计不受影响。
- `v2/integration` 的 `scripts/v2/v2_watchdog.sh` 用 `find /proc/[0-9]*/fd -lname <锁文件>` 判断锁有没有人拿着。日任务的锁是外层 bash 或 `flock(1)` 进程拿的，
  它们仍然可转储、看得见，所以判断不变；但**将来不要让一个调用了 `harden()` 的 Python 进程成为某把锁的唯一持有者**。
- 排障要附着或要转储时：`QM_NODUMP=0` 启动那一次。

## 8. 测试

`tests/test_nodump.py`（不让 pytest 进程自己变成不可转储；真的 `prctl` 都在子进程里）：

- 子进程里 `disable()` 之前 `PR_GET_DUMPABLE` 是 1，之后是 0，`/proc/self/status` 的属主变成 root；
- 五个入口各在子进程里跑到 `main()`（`uvicorn.run` 换成替身、其余用 `--help`），之后 `PR_GET_DUMPABLE` 是 0；只导入模块不调用 `main()` 时仍是 1；
- `prctl` 失败（返回非 0、抛 OSError、没有这个函数、回读不是 0）时 `harden()` 返回 False、恰好记一条警告、不抛异常，入口照常往下走；
- `QM_NODUMP=0` 时不调用 `prctl`；
- fork 出来的子进程仍是 0，exec 出来的子进程恢复成 1（把第 6 节的事实钉在测试里）；
- 冻结文件与 `5fbf987` 逐字节相同。

不在测试里让进程真的崩溃：那会往 Windows 的 `%TEMP%\wsl-crashes` 写文件。

## 9. 部署（由用户决定时间；本分支不部署、不重启）

1. Judge 通过之后，把 `t/035-nodump` 合进生产分支（生产检出 `~/projects/qm-t035` 在 `t/035-line-a-v2-p0`）：
   `cd ~/projects/qm-t035 && git merge --ff-only t/035-nodump`。日任务不在跑的时候做（悉尼 00:30–05:00 之外，且第 10 节的检查通过）。
   `formal`、`ledger`、`brain` 是每天新起的进程，合进去之后下一次日任务自动生效，不用重启任何东西。
2. 8780 要重启才生效，命令见第 10 节。
3. 如果生产 8780 是从 `v2/integration` 起的：先把本分支合进 `v2/integration`（走那边的 Judge 流程），再从那个工作树重启。
4. 回退：`git revert` 代码提交，或者启动时加 `QM_NODUMP=0`。

## 10. 重启 8780 的命令（用户执行）

先检查没有生产任务在跑，通过了才重启。`W` 换成你实际用来起 8780 的工作树（`~/projects/qm-t035`，或带 V2 接口的那个）。

```bash
W=~/projects/qm-t035
PY=/home/lenovo/miniforge3/envs/qm-gpu/bin/python
LOG=~/t030_scratch/logs/api_8780.log
export XDG_RUNTIME_DIR=/run/user/$(id -u) DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$(id -u)/bus
busy=0
systemctl --user list-units 'qm-daily-*' --state=active,activating --no-legend | grep . && busy=1
pgrep -af 'daily_shadow\.sh|daily_v2\.sh|premarket_ann\.sh|decision_ledger_daily\.sh|regime_v4_daily\.sh|quantmind\.line_a\.(pipeline|formal|ledger|brain|claude_brain|claude_research)' && busy=1
git -C "$W" grep -q 'harden("api_server")' -- quantmind/line_a/api_server.py || { echo "$W 里还没有这次改动，先合并"; busy=1; }
if [ "$busy" = 0 ]; then
  old=$(ss -ltnpH 'sport = :8780' | grep -o 'pid=[0-9]*' | cut -d= -f2 | sort -u)
  [ -n "$old" ] && kill $old && sleep 3
  cd "$W" && PYTHONPATH=. nohup "$PY" -m quantmind.line_a.api_server --port 8780 >> "$LOG" 2>&1 &
  sleep 8
  curl -s -m 5 -o /dev/null -w 'health=%{http_code}\n' http://127.0.0.1:8780/api/health
  new=$(ss -ltnpH 'sport = :8780' | grep -o 'pid=[0-9]*' | cut -d= -f2 | sort -u)
  echo "pid=$new status 属主=$(stat -c %U /proc/$new/status)（root 表示已经不可转储）"
  grep -c '没能关掉内存转储' "$LOG"
else
  echo "有生产任务在跑，或代码还没合并：现在不重启"
fi
```

通过的样子：`health=200`，属主是 `root`，日志里没有新的“没能关掉内存转储”。

## 11. 实现记录（随代码提交追加）

- 第 8 节写的“冻结文件与 `5fbf987` 逐字节相同”没有做成测试（把提交号写死在测试里，换一个分支或浅克隆就不成立），改为提交前用
  `git diff --stat 5fbf987 -- quantmind/execution/nav_engine.py quantmind/backtest/wf_costs.py quantmind/line_a/sim_account.py docs/work/evidence/T-030` 核对，输出为空。
- `tests/conftest.py` 加了一个自动夹具，给测试进程设 `QM_NODUMP=0`：别的测试在进程内调用入口的 `main()`（例如 `claude_brain.main(argv)`）时，pytest 进程自己不会被改成不可转储。
  真的 `prctl` 只在 `tests/test_nodump.py` 起的子进程里做（子进程的环境变量是测试自己给的，不带 `QM_NODUMP`）。
- `harden()` 里“关不掉”和“记不了警告”分开兜底：`disable()` 抛任何异常都照样记一条警告；记警告本身出错也不抛。
- 这台机器的 `prctl` 实测可用：五个入口在子进程里跑过 `main()` 之后 `PR_GET_DUMPABLE` 都是 0。
- 对第 6 节的补充（代码提交之后用审计钩子实测，只导入模块、不读任何数据）：8780 能走到的 26 个 `quantmind` 模块的源码里没有
  `subprocess`、`os.exec*`、`os.system`、`os.fork`、`multiprocessing`；`main()` 里的 `uvicorn.run` 不带 `reload`、`workers`。
  但第三方库有一次 exec：第一次用到账本接口时导入 `quantmind.line_a.ledger`，连带导入 `numpy.testing`，它在导入时 exec 一次 `lscpu`
  （`numpy/testing/_private/utils.py` 的 `check_support_sve`）。命令行固定是 `lscpu`，不带任何数据，子进程 exec 之后的内存是 `lscpu` 自己的。
  结论不变：**8780 没有通过 exec 启动、又接触持仓的子进程**；这个 `lscpu` 子进程本身是可转储的，里面没有账户内容。

## 12. 第二轮计划（Judge《Judge_8780防转储_20261116》的 R-3、R-4、R-5；2026-11-16，先于代码提交）

提交本节时下面各条的代码和测试都还没有写。

1. **对第 4 节入口表里 `pipeline` 一行的更正**（R-4）。表里写它“没有本金、没有账户”，不准确：`pipeline` 的周报里有容量情景，用的是 `f8_books` 里写死的规模档
   （1e5、1e6、1e7 元），与 `formal` 的三个资金档一样是固定的情景值，**不是用户的真实规模**。准确的说法是“只有写死的容量情景规模档，没有真实规模、没有账户”。
   不加 `harden` 的结论不变。本文只追加，表里的原文不动，以本条为准。
2. **`/api/health` 带上转储状态**（R-3）。返回值加一项 `core_dumps`：进程现在不可转储是 `"off"`，可转储是 `"on"`（每次请求用 `PR_GET_DUMPABLE` 现查，不是启动时记下的值）。
   误设 `QM_NODUMP=0`、prctl 失败、或者不是经 `main()` 启动（例如 `uvicorn 模块:app`）时，监控和第 10 节的重启检查都能从这里看到 `"on"`。原有的三个键不变。
3. **`nodump` 记下入口有没有调用过 `harden`**。`quantmind/common/nodump.py` 加 `attempted()`：这个进程里没有调用过 `harden()` 返回 `None`，调用过就返回最近一次的结果。
   Line A 这边不用它做判断；它是给 `v2/integration` 上的个人持仓路由用的（进程经入口启动、却仍可转储时拒绝服务；测试里直接导入 `app` 的情形不受影响）。
   加在这里是为了让三条线上的 `quantmind/common/nodump.py` 保持逐字节相同，合并时不冲突。
4. **旧启动脚本只监听本机**（R-5）。本分支里的 `start_all.sh`、`start_api.sh`、`启动QuantMind.bat`、`启动QuantMind.ps1` 把 uvicorn 的 `--host 0.0.0.0`
   和 streamlit 的 `--server.address 0.0.0.0` 都改成 `127.0.0.1`。这四个脚本起的是旧接口（8000）和旧界面（8501），运行目录写的是主检出；
   主检出里的同名文件不在这次范围内，不动。Windows 一侧的浏览器经 WSL 的 localhost 转发访问 `localhost:8000`、`localhost:8501`，监听 127.0.0.1 时照样能用
   （8780 一直就是这样）；要从别的设备看，走 `tailscale serve` 或 SSH 转发，不直接监听所有地址。
5. **测试计划**：`/api/health` 在子进程里经 `main()` 启动后是 `"off"`、`QM_NODUMP=0` 时是 `"on"`、测试进程里直接用 `app` 时是 `"on"`，原有的键还在；
   `attempted()` 在调用前是 `None`，成功、失败、`QM_NODUMP=0` 之后分别是 `True`、`False`、`False`；四个脚本里不再有 `0.0.0.0`，每一处都换成了 `127.0.0.1`；变异。
