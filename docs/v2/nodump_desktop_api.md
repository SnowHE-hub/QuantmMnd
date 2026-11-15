# 桌面接口 8780（V2 版）和读个人持仓的命令行入口关掉内存转储（分支 `v2/nodump-integ`）

日期：2026-11-16。基线：`v2/integration` 的 `df2ff1b`。本文先于代码提交；提交本文时下面各条的代码和测试都还没有写。
来由：《Judge_8780防转储_20261116》的 R-1、R-2、R-5。Line A 一侧的做法和背景见 `docs/work/nodump_core_dumps.md`（与 `t/035-nodump` 上的同名文件逐字节相同，一并带过来）。

## 1. 为什么这一侧要单独做

`v2/integration` 上的 `quantmind/line_a/api_server.py` 末尾挂了 `quantmind/v2/api/`。用它启动的 8780 进程里有**个人持仓库的全部内容**：账户名、本金、每一笔买入和成交、
估值和诊断。Judge 实测，不关转储时这个进程崩溃一次，会在 Windows 的 `%TEMP%\wsl-crashes` 留下约 270 MB 的明文内存镜像。`t/035-nodump` 只保护 Line A 的工作树，保护不到这里。

## 2. 代码怎样只留一份

- `quantmind/common/nodump.py`（`disable`、`is_off`、`harden`、`attempted`）是唯一的实现。本分支加进来的这个文件与 `t/035-nodump` 上的**逐字节相同**。
- `quantmind/v2/nodump.py` 在 `df2ff1b` 上还不存在，它在 `v2/app-amounts` 上。**本分支不建这个文件**；`v2/app-amounts` 那边把它改成只从 `quantmind.common.nodump`
  取 `disable`、`is_off` 的转发模块，并带上同一份 `quantmind/common/`（预登记 W23.4）。这样三条线（`t/035-nodump`、`v2/app-amounts`、本分支）无论按什么次序合进
  `v2/integration`：`quantmind/common/` 两个文件三边内容相同，git 直接合并；`quantmind/v2/nodump.py` 只有一边有，不冲突。
- `tests/test_nodump.py`、`tests/conftest.py` 末尾的夹具、四个启动脚本、`api_server.py` 里的三处改动（导入、`main()` 第一行、`/api/health`）都与 `t/035-nodump` 上的写法相同，
  以后 Line A 那条线合过来时这些位置两边一样。`formal.py`、`ledger.py`、`brain.py` 在两条线上内容不同，但加的是同样的两行。

## 3. 入口

| 入口 | 手里有什么 | 加不加 | 关不掉时 |
|---|---|---|---|
| `quantmind/line_a/api_server.py` `main()`（8780，常驻） | 个人持仓库的全部内容（经 `/api/v2/holdings`、助手、盘前、盘后） | 加 | **个人持仓路由回 503，其他路由照常**（第 4 节） |
| `quantmind/line_a/formal.py`、`ledger.py`、`brain.py` 的 `main()` | 纸面账户（写死的资金档） | 加（与 Line A 相同） | 只警告 |
| `quantmind/v2/exits/diagnose.py` `main()` | 打开个人持仓库做诊断，结果打印到终端 | 加 | 只警告 |
| `quantmind/v2/postmarket/review.py` `main()` | 带 `--account` 时读个人持仓 | 加 | 只警告 |
| `quantmind/v2/premarket/build.py` `main()` | 带 `--account`、`--capital` 时读个人持仓和本金 | 加 | 只警告 |
| `quantmind/v2/mobile_gw`、`quantmind/v2/mobile_holdings` | 金额版 | 不在本分支 | 已在 `v2/app-amounts` 上处理（关不掉就不发金额） |
| `quantmind/v2/decision_ledger`（每天的冻结、打分） | 决策账本，按设计没有金额；冻结用的是纸面账本 | 不加 | — |
| `quantmind/v2/pillars`、`regime_v4`、`arena`、`scripts/v2/*`（日任务） | 公开数据、模型产物 | 不加 | — |
| `quantmind/v2/assistant/*_eval.py`、`exits/expected.py`、`exits/sanity.py` | 评测和自检，用合成或公开数据 | 不加 | — |
| `frontend/scripts/assistant_mock_backend.py`（导入 `app`，持仓用测试库） | 测试库 | 不加 | 不经过 `main()`，见第 4 节末 |

三个命令行入口关不掉时只警告的理由：它们是用户在本机终端里手动运行的一次性命令，结果本来就打印给用户；没有“路由”可以拒绝，拒绝就等于命令不能用。

## 4. 8780 关不掉转储时：个人持仓路由回 503（R-2 的取舍）

Line A 上“只警告、照常运行”的理由有两条：进程里只有写死档位的纸面账户；停摆的代价大于少一份转储的收益。到了这一侧，第一条不成立（是真实持仓和本金），
第二条只对公开数据的路由成立。所以分开处理：

- **个人持仓路由**：进程经入口启动（调用过 `harden`）而现在仍可转储时，回 **503**，响应带 `Cache-Control: no-store`，正文是一句固定的话，不带任何数据。与手机网关“关不掉转储就不发金额”一致。
- **其他路由**（Line A 的全部 `/api/*`，V2 的四维评分、态势、竞技场，以及不带账户的盘前、盘后）：照常。桌面前端的公开页面不受影响。
- 代价：这台机器上 `prctl` 实测可用，失败的概率很低；真失败了，用户看到的是个人持仓页面明确报“暂不提供”，而不是页面照常、背后多一个转储风险。排障时设 `QM_NODUMP=0` 同样会让个人持仓路由回 503，这是有意的：要调试就不带个人持仓。

**哪些请求算个人持仓路由**（判断放在 V2 路由统一注入依赖的地方，各模块不用改）：

1. 路径在 `/api/v2/holdings` 之下的全部请求，`/api/v2/holdings/meta` 除外（它不打开账本，前端靠它知道接口在不在）；
2. 任何 V2 请求，只要查询参数里有 `account` 或者请求头里有 `X-QM-Capital`（盘前、盘后带账户或本金的那种；与现有 `AccountNoStoreRoute` 判断“这是个人响应”的条件相同）；
3. `POST /api/v2/assistant/ask`，请求体里 `include_holdings` 为真或带了 `account`。请求体读不出来按带持仓算。

**什么时候算“关不掉”**：`nodump.attempted()` 不是 `None`（这个进程的入口调用过 `harden`）而且 `nodump.is_off()` 是假。每次请求现查，不用启动时记下的值。

**已知的口子**：没有经过 `main()` 的进程（测试里直接用 `app`、`frontend/scripts/assistant_mock_backend.py`、或者有人用 `uvicorn quantmind.line_a.api_server:app` 启动）
`attempted()` 是 `None`，这道闸不起作用，进程可转储而个人持仓路由照常。这样选是因为现有上百个接口测试都是在 pytest 进程里直接用 `app` 的，不能让它们全部变成 503，
也不能让 pytest 进程自己变成不可转储。弥补：`/api/health` 的 `core_dumps` 现查，这种启动方式下是 `"on"`；启动方式只认文档里的 `python -m quantmind.line_a.api_server`。

## 5. 旧启动脚本（R-5）

本分支里的 `start_all.sh`、`start_api.sh`、`启动QuantMind.bat`、`启动QuantMind.ps1` 把 `0.0.0.0` 改成 `127.0.0.1`，与 `t/035-nodump` 上的改法相同。主检出不动。

## 6. 测试计划

- `tests/test_nodump.py`（与 Line A 同一份）：入口在子进程里跑过 `main()` 之后 `PR_GET_DUMPABLE` 是 0，`/api/health` 的 `core_dumps`，失败只警告，脚本只监听本机。
- 新增 `tests/v2/test_nodump_gate.py`：
  - 判断函数：上面三类请求算个人，公开路由、`/holdings/meta`、不带账户的盘前盘后、不带持仓的助手提问不算；
  - 用真的 `app` 和测试客户端，持仓库用夹具现造的假库（合成数据）：没有调用过 `harden` 时全部照常；调用过而仍可转储时，三类请求回 503、带 `no-store`、正文里没有任何持仓内容，公开路由仍是 200；
    调用过而且不可转储时全部照常（`is_off` 用替身，测试进程不改）；
  - 子进程里经真的 `main()` 启动、`prctl` 换成失败的替身：个人持仓路由 503，`/api/health` 200 且 `core_dumps` 是 `on`；
  - 三个命令行入口在子进程里跑过 `main()` 之后 `PR_GET_DUMPABLE` 是 0，`harden` 是 `main()` 的第一条语句。
- 回归：`tests/v2` 里的接口测试（holdings、assistant、premarket、postmarket、arena、pillars、regime_v4）和 Line A 的相关测试，与 `df2ff1b` 逐条比对。变异。
- 与 `t/035-nodump`、`v2/app-amounts` 各做一次试合并（临时工作树里 `git merge --no-commit`，看完就放弃），确认冲突情况写进报告。

## 7. 部署（由用户决定时间；本分支不部署、不重启）

合进 `v2/integration` 之后，从那个工作树按 `docs/work/nodump_core_dumps.md` 第 10 节的命令重启 8780（把 `W` 换成 integration 的工作树）。
通过的样子：`/api/health` 里 `core_dumps` 是 `off`，`/api/v2/holdings/accounts` 不是 503。

## 8. 实现记录（随代码提交追加）

- 第 4 节第 3 条写“请求体读不出来按带持仓算”。实际上 `POST /api/v2/assistant/ask` 的请求体不是合法 JSON 时，框架在这道闸之前就回 422，处理函数不会运行，持仓不会被读；
  闸里“读不出来按带持仓算”的分支留着兜底，测试核对的是 422 且处理函数没有被调用。
- `/api/v2/holdings/meta` 不拦。它不打开账本，但会按路径看一眼库文件在不在、读 `PRAGMA user_version`；返回里没有任何持仓内容。
- 闸放在 `quantmind/v2/api/__init__.py` 的 `include()`（`mount` 和测试共用的那条路径）。`tests/v2` 里自己用 `app.include_router(...)` 搭应用的测试不经过它，行为不变。
- 判断函数和状态在 `quantmind/v2/nodump_gate.py`，只导入 `quantmind.common.nodump`。
