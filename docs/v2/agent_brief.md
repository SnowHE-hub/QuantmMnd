# V2 子代理工作说明（每个子代理开工前必读）

总体规划：`/home/lenovo/projects/qmv2-integration/docs/quantmind_v2_master_plan.md`；状态机：`.../state/refactor_checkpoint.json`（只读，主控才写）。
用户的工作规范：**绕开没有解决的问题不算完成；失败要分析原因、想办法解决、继续执行，直到结果合格**。不降低验收标准。

## 1. 环境（Windows 主机 + WSL Ubuntu）
- 你的 Bash 工具是 Windows 上的 Git Bash。Linux 命令一律这样跑：
  `MSYS_NO_PATHCONV=1 wsl.exe -d Ubuntu -- bash /home/lenovo/c3_scratch/<你的名字>_<用途>.sh`
  - **把命令写进脚本文件再执行**（用 Write 工具写到 `\\wsl.localhost\Ubuntu\home\lenovo\c3_scratch\` 下）。Git Bash 会提前展开命令行里的 `$变量`、反引号和转义，`wsl.exe ... bash -c '...'` 里的 `$x` 经常变成空串。
  - 简单的、不含 `$` 的命令可以直接 `wsl.exe -d Ubuntu -- bash -c '...'`。
- 文件读写：用 Read / Write / Edit 工具，路径写成 `\\wsl.localhost\Ubuntu\home\lenovo\projects\qmv2-<你的工作树>\...`。不要用 PowerShell 写文件（编码问题）。
- Python：`/home/lenovo/miniforge3/envs/qm-gpu/bin/python`，在工作树根目录用 `PYTHONPATH=.`。
  测试：`python -m pytest -q -p no:cacheprovider --no-cov tests/v2/...`。
- 长任务（> 2 分钟或 > 2 GB 内存）：
  `bash /home/lenovo/c3_scratch/capped.sh <唯一名字> 4G <命令...>`
  - 起一个 systemd 用户单元 `qm-<名字>`，日志在 `~/t030_scratch/logs/capped/<名字>.log`，结束时写 `.rc`；
  - 每个任务内存不超过 4G（WSL 一共 11G，显卡训练也在用）；**临时分析脚本也一样**：预计超过 1.5G 的，一律 `capped.sh <名字> 3G ...` 运行，读 parquet 只取需要的列、用 pyarrow filters 按日期 / 股票过滤；同一个子代理同时最多 1 个大任务（10-25 有个直接运行的分析脚本涨到 4.6G，把整机可用内存压到 500MB，被主控结束）；
  - **不用显卡**（设 `CUDA_VISIBLE_DEVICES=`）。
- 端口：8780 / 5173 归主控（正在服务用户），你的测试服务用 8790–8799（后端）/ 5180–5189（前端）。

## 2. 数据与可以复用的代码（都在工作树里，`main` 的最新版本）
- 数据根（**只读**）：`/home/lenovo/projects/quantmind/data`。
  - 数据湖 `data/lake/*.parquet`：daily、daily_basic、adj_factor、income、balancesheet、cashflow、fina_indicator(_full)、margin、hk_hold、north_bound、index_daily(_extra)、stock_basic_full、trade_cal_sse(_future)；
  - `data/lake/events/<表>_<YYYYMMDD>.parquet`：每日快照，取最新一份；有 forecast、express、fina_audit、dividend、pledge、share_float、stk_holdertrade、stk_holdernumber、repurchase、top_list、top_inst、stk_limit、suspend_d 等；
  - 公告元数据 `data/lake/text/cninfo`；
  - 价格面板 `data/raw/alpha_prices_panel_v6_20261023.parquet`（未复权 OHLC + adj_factor）。
- 每日产物：`data/line_a_v2/runs/<YYYY-MM-DD>/day_*.json` 的 `outputs` 指向 f1、f2、ens_20d、ens_63d、ridge_*、f4、f5c、bypass 等文件。用 `quantmind.line_a.api_analytics.day_outputs(d)` 读。
- 复用，不要重写：
  - `quantmind/line_a/api_analytics.py`：`market()` 宽表行情、`forward()` 事后收益、`research_pool(d)`；
  - `quantmind/line_a/sim_account.py`：`AccountSimulator`、`LOT`、`board_of`、`limit_price`、`limit_pct`；
  - `quantmind/line_a/ledger.py`：`LedgerSimulator`、`assemble()` 会计核对；
  - `quantmind/line_a/harness/`：LLM 与工具循环、`verifier.py` 声明核验；`tools_data.py` / `tools_more.py` 是按时点取数的工具（财报、预告、公告、事件链）；
  - `quantmind/line_a/brain.py`（Agent 大脑）、`formal.py`（正式日报）、`obs_arms.py`（HAR 波动）。
- 新产物只写到 `data/line_a_v2/v2/<你的模块>/`。

## 3. 规则（违反任何一条都算失败）
1. **不删除、不覆盖任何已有数据**；只在你的文件域里改代码（见状态机里任务的 `files_domain`）。不改 `quantmind/line_a/api_server.py`、`quantmind/v2/api/__init__.py`、`state/refactor_checkpoint.json`；你的接口写在 `quantmind/v2/api/<模块>.py` 并暴露 `router`。
2. 不碰 `/home/lenovo/projects/qm-t035`（每日运行）和 `/home/lenovo/projects/quantmind`（主检出）。不停止、不重启任何 systemd 单元（尤其 `qm-t054h5` 显卡训练）。
3. 冻结文件不改：T-030 构建器、`quantmind/execution/nav_engine.py`、`quantmind/backtest/wf_costs.py`、`sim_account.py` 的交易逻辑（需要新行为就继承、挂钩子）。
4. **个人持仓、成本、股数、账户规模不发给任何外部模型**；DeepSeek 只收股票代码和公开数据，密钥只通过 `quantmind.line_a.harness.llm` 读取，永远不打印；不关闭 TLS 校验。
5. 时点正确：任何特征、信号只能用决策时刻之前可得的数据（财报按 `ann_date`，行情按收盘后，事件按公告时间）。要有测试证明。
6. **没有假数据**：不写死数字、日期、兜底值；缺数据就如实显示“—”或返回空并说明原因。
7. 预登记：凡是要“评估效果”的，先把评估方案写成任务卡（`docs/work/tasks/V2-*.md`）并提交，再算结果；事后改动如实写在卡里。结论措辞用“检测到 / 未检测到”。
8. Git：只在你自己的分支上提交，`git add` 明确的路径，提交信息不写 AI 署名（不加 Co-Authored-By），**不推送**。
9. 进度写在你工作树里的 `state/agents/<你的名字>.json`：`{"agent", "updated_at", "tasks": {"<id>": {"status", "commits", "notes", "blockers"}}}`。
10. 你不能宣布自己的任务“通过验收”：完成后由独立的 Judge 验收。最终汇报写清楚：
    - 做了什么、测试命令和输出、提交号；
    - 已知问题和没做完的部分；
    - 你自己觉得最可能出错的地方。

## 4. 主控交接（只适用于主控；子代理不用管）
续跑守护 `qm-v2daemon` 在桌面 App 的主控停下后会起无人值守会话（规则见总体规划 §5）。
- **无人值守会话**：续跑指令开头会写明“你是守护进程拉起的无人值守会话”和会话输出路径。`state/daemon.takeover.json` 里 active=true 的记录就是它自己，不要因此退出。每完成一步就提交并更新状态机。
- **交互式主控恢复时，先做这四步，再改任何东西**：
  1. `bash scripts/auto_resume_daemon.sh --status`，看接管标记；
  2. active=true → `bash scripts/auto_resume_daemon.sh --stop-session`：只停会话（连同它的进程组）、不停守护单元。它先核对进程身份（启动时刻 + 进程组），pid 已被复用就只关闭标记、不发信号；`--status` 会提示守护被强杀后留下的陈旧标记；
  3. 核对无人值守会话留下了什么：
     - `--stop-session` 最后列出会话开始之后启动、仍在运行的 `qm-*` 单元——子代理用 `capped.sh` 起的单元不在守护的 cgroup 里，停会话停不掉它们，要逐个判断留还是停（10-25 06:21 的会话被停后，它起的 `qm-gamma_eqv`、`qm-alpha-mg` 还继续跑完，覆盖了真 Gamma 的日志）；
     - 每个工作树（`~/projects/qmv2-*`）的 `git status`、`git log`、`state/agents/*.json`；
     - **不要只用文件修改时间窗口判断**：之后又被改写的文件看不出来（10-25 主控就这样误判过“没有残留”，实际无人值守 Beta 改过 `store.py` 等三个文件）。要读会话记录（WSL 的 `~/.claude/projects/-home-lenovo-projects-qmv2-integration/*.jsonl`）里的 Edit / Write / Bash 调用；
  4. 读会话输出（标记里的 `session_log`）的末尾，弄清它停在哪一步，再接着做。
