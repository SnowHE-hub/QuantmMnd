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

## 9. Judge 复核（`4817d85`）之后的补充：I-1、I-2、I-3（2026-11-16，先于代码提交）

来由：《QuantMind手机App_Judge_nodump集成_20261116》判不通过，阻塞项 I-1（P2），另有 I-2、I-3（P3）。本节只增不改：前面各节的原文不动，
凡与本节不一致的（第 4 节“哪些请求算个人持仓路由”的第 3 条、“什么时候算关不掉”、“已知的口子”，第 6 节里“不带持仓的助手提问不算”，第 8 节第一条）**以本节为准**。
提交本节时下面各条的代码和测试都还没有写。全程不打开个人持仓目录，测试只用夹具现造的假库；不调用任何外部模型。

### 9.1 I-1：进程仍可转储时，助手提问一律回 503

**问题**（Judge 实测，我核对过代码）：`quantmind/v2/assistant/engine.py` 的 `ask()` 对每一次通过输入校验的提问，在隐私检查之前都会 `deps.store_fn()` 打开持仓库，
读出全部账户名（`list_accounts`）、全部私有数值（`private_values_of`）和全部持仓批次（`all_lots`）——隐私检查本身要拿这些值去比对问题文字，所以这一步省不掉。
而闸只在请求体带 `include_holdings: true` 或 `account` 时才把 `POST /api/v2/assistant/ask` 算作个人请求。于是 `{"question": …}`、`include_holdings: false`、
`account: null` 三种请求体都能在进程可转储时把全部持仓读进内存。

**改法**：`nodump_gate.is_personal()` 里，路径是 `/api/v2/assistant/ask`（以及它之下的任何路径）就算个人请求，**不看请求体**。闸不再读请求体，
`asks_for_holdings()` 和“请求体读不出来按带持仓算”的分支一并删掉（I-3 随之解决）。`/api/v2/assistant/budget` 不读持仓，照旧不拦。
闸仍然是 `include()` 注入的路由级依赖，先于处理函数和处理函数自己的依赖执行。

**拦截时哪些提问不是 503**（都走不到处理函数，持仓库不会被打开）：
- 没带 `X-QM-Local: 1` 的写请求：写防护在闸之前，回 403；
- 请求体不是合法 JSON：框架在执行任何依赖之前就回 422。

**验证方法**（`tests/v2/test_nodump_gate.py` 新增）：
- 用真的 `api_server.app`、真的 `engine.ask`、夹具现造的假库（一个账户、一笔买入、合成本金）。持仓库“有没有被打开”用四处计数：
  `sqlite3.connect`（记路径）、`HoldingsStore.__init__`、注入的 `store_fn`、`engine.private_values_of` / `engine.all_lots`。
- 拦截状态下发 Judge 实测的三种请求体，再加带 `include_holdings` / `account`、带 `tickers` 的各一种：全部 503、`no-store`、正文是固定的一句话、
  不含假库里的任何内容；四处计数全部是 0；模型替身没有收到任何请求。拦截状态取三种：入口试过而没关掉、关掉后又变回可转储、根本没经过入口（9.2）。
- 正常状态（不可转储）下同样的普通提问走通：200、`status = ok`，持仓库被打开过、私有数值被读过（说明计数的地方是对的），发给模型替身的请求里没有假库的内容。
- 外部模型：`AskDeps.transport` 用 `ScriptedTransport`（进程内的替身）；另把 `harness.llm.read_key` 和 `httpx.post` 换成直接报错的截停函数；
  拦截状态的测试里再把 `engine.screen_question` 换成截停函数，走到那里就算失败。
- 新测试先在 `4817d85` 的代码上跑一遍，确认失败（三种请求体没有被拦、持仓库被打开），再提交修复。

### 9.2 I-2：闸默认关闭——进程可转储就拦，不再依赖 `main()`

**问题**：闸的条件是“入口调用过 `harden` 而仍可转储”。不经过 `main()`（`uvicorn quantmind.line_a.api_server:app`、`python -c "from … import app"`）时
`attempted()` 是 `None`，闸不起作用，进程可转储而个人持仓路由照常。

**改法**（`quantmind/v2/nodump_gate.py`；`quantmind/common/nodump.py` 不动，三条线上仍然逐字节相同）：

- `blocked()` 改成：进程不可转储 → 不拦；可转储 → **拦**，唯一的例外是“这个进程没有任何入口调用过 `harden`，并且进程内显式放行过”。
  写成式子：`not is_off() and (attempted() is not None or not _ALLOW_DUMPABLE)`。
- `_ALLOW_DUMPABLE` 是 `nodump_gate` 的模块级变量，默认 `False`。只有两处把它设成真：
  1. `tests/conftest.py` 的一个自动夹具（每个测试开始时设、结束时由 monkeypatch 恢复）——现有上百个接口测试在 pytest 进程里直接用 `app`，pytest 进程自己不能变成不可转储；
  2. `frontend/scripts/assistant_mock_backend.py` 的 `main()`，在 `check_env()` **之后**调用 `nodump_gate.allow_dumpable()`——`check_env()` 已经要求
     `QM_V2_HOLDINGS_DB` 显式设置、且不在个人持仓目录之下，不满足就退出。
- 被拒绝时正文分两种固定的话：没有经入口启动（提示用 `python -m quantmind.line_a.api_server` 启动）；经入口启动而没关掉转储（原来那一句）。都不带任何数据。

**放行开关怎样保证不被生产启动路径误用**：

1. **没有任何进程外的开法**。开关只是进程内的一个 Python 变量：没有环境变量、没有命令行参数、没有配置项、没有请求头或接口能动它。
   `nodump_gate.py` 只导入 `quantmind.common.nodump`（现有测试钉住它的导入清单），连 `os` 都没有，读不到环境变量。
   所以启动命令怎么写、环境里设了什么（包括 `QM_NODUMP=0`），都打不开它。
2. **经过入口就失效**。只要这个进程里有入口调用过 `harden()`（`attempted()` 不是 `None`），`blocked()` 不再看开关：可转储就拦。
   生产启动路径（`python -m quantmind.line_a.api_server` → `main()` → `harden()`）因此不可能被这个开关放行，就算有代码误把它设成了真。
   这也保住了 `4817d85` 上已有的行为：测试里调用过入口 `main()` 的那个测试，个人路由照旧是 503。
3. **生产代码里不许出现这个名字**。测试用 `git grep` 扫整个工作树（文档除外）：`_ALLOW_DUMPABLE`、`allow_dumpable` 只允许出现在
   `quantmind/v2/nodump_gate.py`（定义）、`tests/conftest.py`、`tests/v2/test_nodump_gate.py`、`frontend/scripts/assistant_mock_backend.py`。
   `quantmind/`、`scripts/`、启动脚本里多出一处，这条测试就失败。
4. **替身后端的次序钉住**：测试用 AST 核对 `assistant_mock_backend.main()` 里 `allow_dumpable()` 在 `check_env()` 之后；另在子进程里跑它的 `main()`
   （`uvicorn.run` 换成替身、库路径指向临时目录）确认个人路由可用，不设 `QM_V2_HOLDINGS_DB` 时在放行之前就退出。

**验证方法**（`tests/v2/test_nodump_gate.py` 新增）：
- `blocked()` 的真值表：`attempted` × `is_off` × 开关，共 12 种。
- 子进程里**不经过 `main()`**：用 uvicorn 自己的装载方式 `import_from_string("quantmind.line_a.api_server:app")` 取到 `app`，库路径指向一个有内容的假库。
  个人路由（账户列表、带 `account` 的盘前、普通助手提问）全部 503，正文不含假库内容；`/api/health` 是 200 且 `core_dumps` 是 `on`；
  公开路由和 `/holdings/meta` 不是 503；`attempted()` 是 `None`；库文件没有被这个子进程以外的方式改动。
- 进程内：开关是真、入口调用过 `harden` 而仍可转储 → 503（第 2 条）。
- 上面第 3、4 条的两条测试。
- 新测试先在 `4817d85` 的代码上确认失败，再提交修复。

### 9.3 其他路由有没有同类问题（逐条看代码，结果随代码提交写进第 10 节）

要找的是这一类：读不读个人持仓取决于请求里的某个东西，而闸按另一个东西放行。逐条核对 `quantmind/v2/api/` 下 7 个模块的每一条路由和它们调用的函数里
`store_fn()`、`HoldingsStore(`、`open_existing`、`account_diag` 的每一处调用条件，以及 Line A 的 `/api/*`。

### 9.4 回归、变异、试合并

- 回归：Judge 用的同一组 19 个测试文件，与 Judge 在 `4817d85` 上的 538 项逐条比对：新增失败 0，消失的用例 0（所以现有测试的名字和参数编号都不改，只加新的）。
- 变异：I-1 至少 4 个（闸只看 `include_holdings`、助手提问不算个人请求、闸放在打开持仓库之后而响应不变、挂载时不注入闸等）；
  I-2 至少 4 个（开关默认打开、退回“入口调用过才拦”、经过入口后开关仍然有效、生产模块里设开关、替身后端不放行、conftest 不放行等）。Judge 原来的 13 个里仍然适用的重跑一遍。
- 试合并：临时工作树里从 `1f4f0d5` 起依次合并 `v2/nodump-integ`、`v2/app-amounts`、`t/035-nodump`，确认没有冲突、合并后的树测试全过，然后放弃并删掉临时工作树。
  `tests/conftest.py` 末尾那个夹具与 `t/035-nodump` 上的逐字节相同，新的放行夹具不写在它旁边（写在文件中部），免得两边在同一处各加各的而冲突。

## 10. 第 9 节的实现记录（随代码提交追加）

### 10.1 改了什么

- `quantmind/v2/nodump_gate.py`：`blocked()` 按 9.2 改成默认关闭；加 `_ALLOW_DUMPABLE`（默认假）、`allow_dumpable()`、`refusal()`、`REFUSED_NO_ENTRY`；
  `is_personal()` 去掉“请求体”参数，`/api/v2/assistant/ask` 一律算个人请求；`asks_for_holdings()` 删掉，`gate()` 不再读请求体。仍然只导入 `quantmind.common.nodump`。
- `quantmind/v2/api/__init__.py`：只改了两处说明文字。`quantmind/common/nodump.py`、`api_server.py`、`engine.py` 都没有动。
- `tests/conftest.py`：在文件中部加自动夹具 `_allow_dumpable_test_process`；末尾与 `t/035-nodump` 相同的那个夹具一个字没动。
- `frontend/scripts/assistant_mock_backend.py`：`main()` 里 `check_env()` 之后加两行放行。
- `tests/v2/test_nodump_gate.py`：原有 13 条测试的名字和参数编号都没有变（其中两条的内容按 I-1 改了：普通提问从“公开”挪到“个人”）；新增 15 条。

### 10.2 新测试在修复前失败（`ee65c65`，代码与 `4817d85` 相同）

新测试文件放到修复前的代码上跑：12 条失败、15 条通过。失败的 12 条里：
- I-1：`test_every_assistant_question_is_refused_before_the_holdings_store_is_opened` 的四种状态全部失败在第一种请求体 `{"question": …}`——没有被拦（回的是截停造成的 502），
  持仓库被打开 1 次、私有数值和持仓批次各读了 1 次，与 Judge 的实测一致；`test_which_requests_are_personal`、`test_personal_routes_answer_503_…` 也因为普通提问没被拦而失败。
- I-2：`test_app_imported_without_main_refuses_personal_routes` 子进程里个人路由回的是 `200,200,200,404,200,200,502,502,502`，响应里带着假库的内容；
  `test_app_used_without_an_entry_point_…`、`test_blocked_is_the_default_…`、`test_the_allow_switch_does_nothing_…`、开关名字和替身后端的两条也失败。
- 通过的 15 条是原有的、与这次改动无关的测试，以及“正常状态下提问走通”的四种状态（修复前后都应当通过）。
修复后 28 条全部通过（多出的一条是 10.3 的路由清单测试，修复前后都通过）。

另外用真的 uvicorn 按 `quantmind.line_a.api_server:app` 起了一次服务（127.0.0.1 随机端口、假库、外发入口换成截停函数、不让进程崩溃）：`/api/health` 的 `core_dumps` 是 `on`，
账户列表、带 `account` 的持仓和盘前、三种普通提问全部 503，`/holdings/meta`、`/assistant/budget`、`/arena/configs` 是 200；
同一个假库经 `python -m quantmind.line_a.api_server` 起，`core_dumps` 是 `off`，账户列表 200。

### 10.3 其他路由的排查结果

真的 `app` 上 V2 路由共 49 条（`scratch` 里的清单脚本按 FastAPI 展开后的依赖列出每条路由接收的查询参数、请求头、请求体、cookie；结论钉在
`test_no_other_v2_route_takes_input_the_gate_does_not_look_at` 里）。

| 路由 | 条数 | 读不读个人持仓取决于什么 | 闸按什么拦 | 结论 |
|---|---|---|---|---|
| `/api/v2/holdings/*`（除 `/meta`） | 23 | 全部读 | 路径 | 一致 |
| `POST /api/v2/assistant/ask` | 1 | **每次都读**（`engine.ask` 在隐私检查之前打开持仓库） | 原来按请求体，**现在按路径** | 原来不一致（I-1），已改 |
| `/api/v2/premarket/{date}` | 1 | `if account:` 才调 `account_diag`（里面 `HoldingsStore()`）；本金只来自请求头 `X-QM-Capital` | 查询串里有 `account` 这个键（空值也算），或有这个请求头 | 闸的条件更宽，一致 |
| `/api/v2/postmarket/{date}`、`/suggestions`、`/watch` | 3 | `deps.store_fn() if deps.store_fn and account else None`，不带 `account` 不打开 | 同上 | 闸的条件更宽，一致 |
| `/api/v2/postmarket/{date}/attribution` | 1 | `account` 是必填参数，不带时框架回 422、处理函数不运行 | 同上 | 一致 |
| `/api/v2/holdings/meta` | 1 | 不打开账本；库文件存在时只读 `PRAGMA user_version` | 不拦 | 按设计，返回里没有持仓内容 |
| `/api/v2/assistant/budget` | 1 | 只读助手自己的费用账本 | 不拦 | 不读持仓 |
| `/api/v2/postmarket/arena`、`/market`、`/hitrates`，`/api/v2/premarket/meta` | 4 | 不读 | 不拦 | — |
| `/api/v2/arena/*`、`/pillars/*`、`/regime/*`、`/regime-v4/*` | 13 | 不读（这几个模块里没有任何持仓相关的导入） | 不拦 | — |
| `/api/v2/health` | 1 | 不读 | 不经过闸 | — |
| Line A 的 `/api/*` | 33 | 不读个人持仓（`/api/ledger/{account}` 是写死资金档的纸面账户） | 不经过闸 | — |

同类问题（读不读持仓由 A 决定、闸却按 B 放行）**只有助手提问这一条**。依据：
- 持仓路由之外，带请求体的路由只有助手提问；没有 cookie 参数；请求头参数只有 `X-QM-Capital`；查询参数全集是
  `account、aum、batch、block、end、exit、limit、n、pool_only、set、sort、source、start、style、table、tickers、top、trades、trades_limit、window`，只有 `account` 和持仓有关。
- 闸和处理函数用的是同一套查询串解析（Starlette 的 `QueryParams`），大小写、百分号编码的处理相同；`Account=` 这种写法处理函数不认，不会读持仓。

两点不属于“绕过”、但顺手记下：
- 不带 `account` 的 `/api/v2/postmarket/{date}` 算缓存指纹时会对持仓库文件（连同 `-wal`、`-shm`）做一次 `os.stat`，只取大小和修改时间，不打开、不读内容。和 `/holdings/meta` 一样没有拦。
- 盘后整页缓存按（日期，账户）存在进程内存里。它只会在不拦的状态下被写入；拦的状态下带 `account` 的请求到不了缓存。

### 10.4 拦截状态下，助手提问有两种不是 503 的响应

403（没带 `X-QM-Local: 1`，写防护在闸之前）和 422（请求体不是合法 JSON，框架在执行任何依赖之前返回）。两种都走不到处理函数，测试核对了这两种情况下持仓库的四处计数仍是 0。
没有把它们也改成 503：那要把闸从路由依赖挪成中间件，改动面比这次大，而这两种响应本身不带任何数据。

### 10.5 更正和结果（纯文档，随后单独提交；代码与 `311c2ad` 相同）

**更正 10.2。** 10.2 写“修复前 12 条失败、15 条通过，路由清单测试修复前后都通过”，不对。那是加路由清单测试之前量的。把最终的测试文件（28 条）放到 `4817d85` 的代码和 conftest 上重跑：
**13 条失败、15 条通过**，多出来的那条失败正是 `test_no_other_v2_route_takes_input_the_gate_does_not_look_at`——修复前助手提问不按路径拦，被算进“持仓路由之外”，而它是带请求体的写请求。修复后 28 条全部通过。

**回归**（在 `311c2ad` 的快照工作树里，Judge 的同一组 19 个文件，其中 18 个在本分支上存在；经 `heavy_run.sh`）：553 项全部通过。与 Judge 在 `4817d85` 上的 538 项逐条比对：
消失的用例 0，新增失败 0，状态变化 0，新增 15 项（都在 `tests/v2/test_nodump_gate.py`）。

**变异**（27 个，全部杀死；每个变异跑 `test_nodump_gate.py`、`test_nodump.py`、`test_holdings_api.py`、`test_assistant_api.py`，第一条失败就停，下面是第一条失败的测试）：

| 变异 | 结果 | 第一条失败的测试 |
|---|---|---|
| A1 闸只看请求体的 `include_holdings` | 杀死 | `test_which_requests_are_personal` |
| A2 退回 `4817d85` 的判断（`include_holdings` 为真或带 `account` 才拦） | 杀死 | 同上 |
| A3 助手提问完全不算个人请求 | 杀死 | 同上 |
| A4 闸放在打开持仓库之后（先打开库、读账户，再回同样的 503） | 杀死 | `test_every_assistant_question_is_refused_before_the_holdings_store_is_opened[entry_failed]`（响应相同，只有打开次数的计数能发现） |
| A5 提问的路径比较写错（只认带斜杠的） | 杀死 | `test_which_requests_are_personal` |
| A6 `include()` 不注入闸 | 杀死 | `test_personal_routes_answer_503_while_dumpable_and_public_routes_keep_working` |
| A7 闸不拦 POST 请求 | 杀死 | 同上 |
| A8 提问只在带查询参数 `account` 时拦 | 杀死 | `test_which_requests_are_personal` |
| B1 放行开关默认打开 | 杀死 | `test_app_imported_without_main_refuses_personal_routes` |
| B2 退回“入口调用过 harden 才拦” | 杀死 | `test_blocked_is_the_default_for_a_dumpable_process` |
| B3 入口调用过 harden 之后开关仍然有效 | 杀死 | `test_blocked_only_after_an_entry_point_tried_and_the_process_is_still_dumpable` |
| B4 `blocked` 不看 `is_off` | 杀死 | 同上 |
| B5 生产模块 `api_server` 导入时就放行 | 杀死 | `test_app_imported_without_main_refuses_personal_routes` |
| B6 替身后端不放行 | 杀死 | `test_the_allow_switch_is_named_only_by_the_test_fixture_and_the_mock_backend` |
| B7 替身后端先放行再检查环境 | 杀死 | `test_mock_backend_allows_only_after_its_environment_check` |
| B8 conftest 不放行 | 杀死 | `test_blocked_only_after_an_entry_point_tried_and_the_process_is_still_dumpable` |
| B9 开关可以用环境变量打开 | 杀死 | `test_the_allow_switch_is_named_only_by_the_test_fixture_and_the_mock_backend` |
| B10 拒绝的正文不分两种 | 杀死 | `test_blocked_is_the_default_for_a_dumpable_process` |
| B11 `allow_dumpable()` 什么都不做 | 杀死 | 同上 |
| G03 `/meta` 也拦 | 杀死 | `test_which_requests_are_personal` |
| G04 不看 `account` 参数 | 杀死 | 同上 |
| G05 不看本金请求头 | 杀死 | 同上 |
| G09 `api_server` 不调 harden | 杀死 | `test_real_main_serves_personal_routes_only_when_core_dumps_are_off` |
| G10 拒绝用 403 | 杀死 | `test_personal_routes_answer_503_while_dumpable_and_public_routes_keep_working` |
| G11 拒绝不带 `no-store` | 杀死 | 同上 |
| G12 diagnose 命令行不调 harden | 杀死 | `test_cli_entry_points_that_read_personal_holdings[…exits.diagnose]` |
| G13 conftest 不清 harden 记录 | 杀死 | `tests/test_nodump.py::test_pytest_process_itself_stays_dumpable` |

Judge 原来的 13 个里没有重跑的：G01、G02、G06、G07、G08。G01、G02 改的那一行已经不存在，由 B2、B3、B4 接替；G06 由 A1 接替；G08 就是 A6；G07 改的是已经删掉的“请求体读不出来”分支。

**拦截状态下提问的 403 和 422（10.4）**：主控确认可以接受，不挪成中间件。条件是这两种请求到不了处理函数、持仓库打开次数是 0；
`test_every_assistant_question_is_refused_before_the_holdings_store_is_opened` 在四种拦截状态下都核对了这一点（四处计数仍是 0，模型替身没有收到请求）。

## 11. Judge 复核（`fb7dfcd`）留下的 P3：F-1，替身后端只接受合成库（2026-11-17，先于代码提交）

来由：《QuantMind手机App_Judge_nodump集成_20261116》复核 `fb7dfcd` 判通过，留下 F-1；主控要求修完才能合入。本节只增不改，9.2 里“`check_env()` 已经要求库路径显式设置、且不在个人持仓目录之下”
这一句不够的地方**以本节为准**。提交本节时下面各条的代码和测试都还没有写。全程不打开个人持仓目录，测试只用现造的假库。

### 11.1 问题

`frontend/scripts/assistant_mock_backend.py` 的 `check_env()` 只拒绝“指向个人持仓目录之下”的路径。把真实持仓库复制到别的目录，再让替身后端去读，它就会在一个可转储的进程里放行个人持仓路由
（替身后端是 9.2 里两处放行之一）。

### 11.2 改法

替身后端只接受**合成库**。两个条件都满足才启动，任何一个不满足就退出、不放行：

1. **位置**：库路径（展开 `~`、解析符号链接之后）必须在本进程的临时目录 `tempfile.gettempdir()`（同样解析之后）之下。pytest 的 `tmp_path` 默认就在它下面。原有的“不在个人持仓目录之下”照旧保留。
2. **标记**：库文件必须带合成库标记。标记记在 SQLite 文件头的 `application_id`（文件第 68–71 字节）里，值是一个固定的常数；持仓库的正式代码从不写这个字段，真实库里它是 0。
   选文件头而不是表里的一行，是因为核对它**不需要打开库**：只用普通的文件读取读文件开头的 100 个字节（SQLite 的库头，里面没有任何表的内容），不建 sqlite 连接、不构造 `HoldingsStore`。

次序和“不打开”的含义：
- 先查位置。位置不对：库文件**完全不碰**（不 open、不 stat 以外的任何读取），直接退出。
- 位置对了再查标记。标记不对（包括文件太短、不是 SQLite 文件）：只读过那 100 个字节的库头，没有 sqlite 连接，退出。
- 库文件不存在而位置对：由合成库生成函数现建一个空的合成库（带标记）。原来“给一个临时目录里还不存在的路径，起来之后经接口建账户”的用法因此不变。
- 以上都在 `check_env()` 里，`allow_dumpable()` 仍然在它之后（9.2 第 4 条的次序测试不变）。

**合成库生成函数**：新模块 `quantmind/v2/holdings/synthetic.py`，只有四样东西：标记常数；`in_temp(path)`；`is_marked(path)`（只读库头）；
`create(path, …)`——只在临时目录下、只在路径还不存在时建库（`HoldingsStore`），随后写入标记并读回核对。所以它不能拿来给一个已有的库“补标记”：
把真实库复制进临时目录，它没有标记，替身后端拒绝；想用 `create` 给它打标记，`create` 因为文件已存在而拒绝。这个模块不放行任何东西，和 `_ALLOW_DUMPABLE` 无关。

**现有用法跟着改**：
- `tests/v2/test_nodump_gate.py` 里给替身后端用的假库改由 `synthetic.create` 生成；
- 替身后端的说明和 `frontend/scripts/test_e2e_browser.mjs` 开头的用法说明里，“`<测试库>`”改写成“临时目录下的合成库（不存在时替身后端自己建）”。
  手里已有的、不在临时目录下或没有标记的旧测试库不能再给替身后端用，要在临时目录下重新建。
- 经真的入口 `python -m quantmind.line_a.api_server` 起的开发后端不受影响（它关掉了转储，不靠放行）。

**已知的边界**（不在这次范围内）：`tempfile.gettempdir()` 认环境变量 `TMPDIR`，把 `TMPDIR` 指到别处就等于改了“临时目录”的定义；那时第 2 条（标记）仍然独立把关。
标记防的是拿错库这类失误，不防有人故意往真实库的文件头里写这个常数。

### 11.3 验证方法

`tests/v2/test_nodump_gate.py` 新增（子进程里跑替身后端的 `main()`，`uvicorn.run` 换成替身；子进程装审计钩子，记下对库路径的 `open` 和 `sqlite3.connect` 次数）：
- 合成库在临时目录下：照常启动，个人路由可用。
- **同一个合成库复制到非临时目录**：退出，开关没有动，对那个文件的 `open` 和 `sqlite3.connect` 都是 0 次。两种造法：子进程的 `TMPDIR` 指向一个子目录、副本放在它外面；以及一个根本不在 `/tmp` 下的、不存在的路径（不创建任何东西）。
- **去掉标记**（把合成库的 `application_id` 清零）和**普通方式建的库**（没有标记）放在临时目录下：退出，开关没有动，`sqlite3.connect` 是 0 次。
- 临时目录下的符号链接指向临时目录之外的库：退出。
- 路径不存在：启动后那个文件存在且带标记。
- 生成函数：临时目录之外拒绝、文件已存在拒绝（所以不能给已有的库补标记）；`is_marked` 对空文件、短文件、不是 SQLite 的文件都是假，并且不建 sqlite 连接。
- 新测试先在 `fb7dfcd` 上确认失败：替身后端的代码不动，只把新的生成模块和新测试放进去（生成模块是纯新增，不改变替身后端的行为）——复制到非临时目录的、去掉标记的，修复前都会被照常放行。
- 回归与 `fb7dfcd`（代码同 `311c2ad`）的 553 项逐条比对：新增失败 0，消失的用例 0。变异至少 3 个：不查位置、不查标记、生成函数不写标记、位置检查不解析符号链接、标记读错位置等。

### 11.4 实现记录（随代码提交追加）

- 新增 `quantmind/v2/holdings/synthetic.py`（`APPLICATION_ID`、`temp_root`、`in_temp`、`is_marked`、`create`），内容如 11.2。`store.py` 没有动。
- `frontend/scripts/assistant_mock_backend.py` 的 `check_env()`：先查个人目录，再查位置（不在临时目录下就退出，文件不碰），然后是原有的 `QM_V2_ASSISTANT_DIR` 检查，
  最后路径不存在就用 `synthetic.create` 现建、存在就核对标记（只读库头）。`main()` 里放行的次序没有变。说明文字和 `test_e2e_browser.mjs` 开头的一行用法说明跟着改了。
- `tests/v2/test_nodump_gate.py`：原有 28 条的名字都没变；`test_mock_backend_allows_only_after_its_environment_check` 多核对一条“现建的库带标记”；
  新增 `test_mock_backend_accepts_only_a_synthetic_database_under_the_temp_directory` 和 `test_synthetic_generator_marks_only_new_databases_under_the_temp_directory`。
  替身后端的子进程装了审计钩子，数它对库文件的普通打开和 sqlite 连接次数。
- **修复前**（`fb7dfcd` 的代码，只加进新的生成模块和新测试文件；替身后端没动）：30 条里 2 条失败。
  `test_mock_backend_accepts_only_…` 失败在“合成库复制到非临时目录”那一步——替身后端照常启动并放行（`served`、开关为真、账户列表 200、读到了库里的内容）；
  `test_mock_backend_allows_only_…` 失败在“现建的库带标记”。生成函数自己的那条测试修复前就通过（模块是一起放进去的）。
  去掉标记、普通方式建的库这几步排在同一条测试的后面，修复前走不到；它们各自由变异 F2 证明（不查标记时这条测试失败）。
- **修复后** 30 条全部通过。

### 11.5 回归和变异的结果（纯文档，单独提交；代码与 `50e7520` 相同）

**回归**（`50e7520` 的快照工作树，同一组 19 个文件里本分支有的 18 个，经 `heavy_run.sh`）：557 项全部通过。与 `311c2ad`（代码同 `fb7dfcd`）上的 553 项逐条比对：
消失的用例 0，新增失败 0，状态变化 0，新增 4 项——本节的两条新测试，以及 `tests/v2/test_holdings_privacy.py` 按文件参数化的两条检查自动覆盖到了新文件
（`test_no_llm_or_network_imports[synthetic.py]`、`test_no_logging_or_printing_of_holdings[synthetic.py]`，都通过）。

**变异**（12 个，全部杀死；每个跑 `test_nodump_gate.py` 和 `test_holdings_privacy.py`，第一条失败就停）：

| 变异 | 结果 | 第一条失败的测试 |
|---|---|---|
| F1 替身后端不查位置 | 杀死 | `test_mock_backend_accepts_only_a_synthetic_database_under_the_temp_directory` |
| F2 替身后端不查标记 | 杀死 | 同上 |
| F3 生成函数不写标记（也不核对） | 杀死 | `test_mock_backend_allows_only_after_its_environment_check` |
| F4 位置检查不解析符号链接 | 杀死 | `test_mock_backend_accepts_only_…` |
| F5 标记检查只认是不是 SQLite 文件 | 杀死 | 同上 |
| F6 路径不存在时不用生成函数建 | 杀死 | `test_mock_backend_allows_only_…` |
| F7 生成函数给已有的库补标记 | 杀死 | `test_synthetic_generator_marks_only_new_databases_under_the_temp_directory` |
| F8 生成函数可以建在临时目录之外 | 杀死 | 同上 |
| F9 先读库头再查位置（非临时目录的库被打开过） | 杀死 | `test_mock_backend_accepts_only_…`（只有“打开次数为 0”能发现） |
| F10 位置按字符串前缀比 | 杀死 | `test_synthetic_generator_…` |
| F11 核对标记时建 sqlite 连接 | 杀死 | `test_mock_backend_accepts_only_…`（只有“sqlite 连接次数为 0”能发现） |
| B7 替身后端先放行再检查环境 | 杀死 | `test_mock_backend_allows_only_…` |

### 11.6 补充结果：拆开的修复前对照、变异 F12、试合并（纯文档，单独提交；代码与 `50e7520` 相同）

**修复前对照，按情形拆开。** 11.4 里修复前那次运行在第一条断言（复制到非临时目录）就停了，后面“去掉标记”的情形没有单独报告。这次另写了一个不进仓库的探针，
把三种情形拆成三条独立的测试，复用 `test_nodump_gate.py` 里的 `_mock`、`_mock_env`、`synth`：

| 情形 | `fb7dfcd` 的代码（加上新的生成模块和新测试文件） | `c3b159b` |
|---|---|---|
| 临时目录下的合成库 | 通过（照常服务） | 通过 |
| 合成库复制到非临时目录 | **失败**：替身后端照常服务（`served`），期望是退出且文件没被打开 | 通过 |
| 临时目录下、标记清成 0 | **失败**：替身后端照常服务（`served`），期望是退出、只读过库头、没有 sqlite 连接 | 通过 |

**变异 F12**（追加，杀死）：`check_env()` 一开始先用只读的 sqlite 连接打开库、读 `application_id`，然后才做位置和标记检查（读不了也不报错，行为上看不出来）。
被 `test_mock_backend_accepts_only_a_synthetic_database_under_the_temp_directory` 杀死，靠的是子进程里“sqlite 连接次数为 0”这一项。
加上 11.5 的 12 个，共 13 个变异，全部杀死。主控点名的三类分别是：F1（不查临时目录）、F2（不查标记）、F9 和 F12（先打开库再检查）。

**回归比对**：11.5 的 557 项与 `311c2ad` 上的 553 项逐条比对，消失 0、新增失败 0、状态变化 0、新增 4（复核时重新跑了比对脚本，没有重跑测试）。

**试合并**（临时工作树，从 `1f4f0d5` 的游离 HEAD 起，不动任何分支）：依次合并 `v2/nodump-integ`（`c3b159b`）、`v2/app-amounts`（`1064f14`）、`t/035-nodump`（`e76337c`），
**三次都没有冲突**（第三次 `--no-commit` 停住）。合并后的树跑同一组 19 个文件，经 `heavy_run.sh`：

- 第 1 次：596 通过，1 失败——`test_mobile_holdings.py::test_ratio_file_has_only_whitelisted_fields_and_no_canary`，报的是金丝雀 `9300`。
- 第 2 次（同一棵合并树）：**597 项全部通过**。与 Judge 上一轮合并后的 593 项逐条比：消失 0、新增失败 0、状态变化 0、新增 4（与上面回归的 4 项相同）。
- 第 1 次那条失败与本修复无关，是 `v2/app-amounts` 里这条测试本身的偶发：金丝雀 `9300` 只有 4 个字符，而被检查的产物里有用随机盐算出的十六进制摘要和 `pv:` 编号，
  偶尔会恰好含有 `9300`。在 `1064f14` 的开发工作树（没有任何 F-1 改动）里把这条测试单独跑 80 次，失败 1 次（第 8 次），报的也是 `9300`。
  这条建议另行处理（例如金丝雀改成不会出现在十六进制里的值，或者比对前去掉摘要字段），不在 F-1 的范围内。

合并完 `merge --abort`，临时工作树已删除；integration 检出仍在 `1f4f0d5`、状态干净，三条分支的头没有变。

### 11.7 Judge 终审（`873e544`）留下的 P3：L-1 到 L-3（2026-11-20，纯文档，先于代码）

来由：《QuantMind手机App_Judge_nodump集成_20261116》“复核（873e544 / c1185eb）”一节判通过，L.5 留下三条 P3，主控要求合入前修掉。三条都只涉及替身后端和合成库模块
（`frontend/scripts/assistant_mock_backend.py`、`quantmind/v2/holdings/synthetic.py`），不改闸、不改生产路由。提交本节时代码和测试都还没有写。全程不碰个人持仓目录，测试只用现造的合成库。

1. **L-1：临时目录里的 FIFO 会让 `is_marked()` 永久阻塞**（Judge 实测 5 秒后仍卡住；后果只是替身后端起不来，不泄露）。
   改法：`is_marked()` 不再用 `open(…, "rb")`，改为 `os.open(path, O_RDONLY | O_NONBLOCK)`；打开之后先 `os.fstat`，不是普通文件（`S_ISREG` 为假：FIFO、目录、设备等）就直接判为没有标记，一个字节都不读；
   是普通文件才 `os.read(fd, 100)` 读库头。打开、`fstat`、读取任何一步出 `OSError` 都判为没有标记。替身后端因此对 FIFO 立即退出、不放行。
   测试：
   - 临时目录里建一个没有写端的 FIFO，在子进程里调 `is_marked()`，子进程设 10 秒超时，断言它很快返回 `False`（修复前会超时，测试失败而不是挂住）；
   - 建一个 FIFO，测试进程自己用 `O_RDWR` 占住写端，往里写入一个**带标记**的合成库头，再调 `is_marked()`，断言返回 `False`（只靠非阻塞打开、不看文件类型的写法会读到这 100 字节而误判为有标记）；
   - 替身后端在子进程里以这个 FIFO 为库启动，设 15 秒超时，断言很快退出、开关没动、没有 sqlite 连接。
   为此给测试里的 `run_py` 加一个可选的超时参数（默认仍是 55 秒）。
2. **L-2：“只读 100 字节”没有测试守着**（Judge 变异 K9“读整个文件再截前 100 字节”存活）。
   测试：造一个 4 MB 的文件（前 100 字节是合成库头，带标记和不带标记各一个），在子进程里读 `/proc/self/io` 的 `rchar`（本进程经系统调用实际读入的字节数），
   比较 `is_marked()` 前后的增量，并扣掉读 `/proc/self/io` 本身的开销（先连读两次量出来），断言增量在 100 到 120 字节之间。这个测法不依赖实现用的是 `os.read` 还是文件对象：
   读整个文件、或者用带缓冲的文件对象一次读进 8 KB，都会超出。
3. **L-3：临时目录的位置取决于 `TMPDIR`**。在本节之后的实现记录和替身后端、合成库模块的说明里写明：
   `tempfile.gettempdir()` 依次看 `TMPDIR`、`TEMP`、`TMP` 环境变量，都没有才用 `/tmp`；把 `TMPDIR` 设成家目录，家目录就成了“临时目录”。
   这时仍有两道检查：库必须带合成库标记（只有 `synthetic.create()` 新建的库才有，它不能给已有的库补标记）；个人持仓目录之下的路径无论在不在“临时目录”里都先被拒绝。
   测试：子进程的 `TMPDIR` 设成它的 `HOME`（pytest 的临时目录），个人目录下的路径（只是字符串，不创建）照样被拒绝、文件没被碰；`HOME` 下一个普通方式建的、没有标记的库照样被拒绝。
4. **验证计划**：
   - 新测试在 `873e544` 的代码上（只换测试文件）要失败：FIFO 的三条，以及 100 字节那条；修复后全部通过。`TMPDIR` 那条修复前后都应当通过，因为它只把文档里写的行为钉住。
   - 变异，每个都必须被杀死：
     - K9（Judge 的）：读整个文件再截前 100 字节；
     - K9b：改用带缓冲的文件对象读 100 字节；
     - L1a：去掉 `O_NONBLOCK`；
     - L1b：去掉 `S_ISREG` 检查。
   - 回归：同一组 19 个文件中本分支有的 18 个，经 `heavy_run.sh` 跑，与 `873e544` 上的 557 项逐条比对，新增失败 0，消失的用例 0。

### 11.8 L-1 到 L-3 的实现记录（随代码提交追加）

- `quantmind/v2/holdings/synthetic.py` 的 `is_marked()`：`os.open(path, O_RDONLY | O_NONBLOCK)` → `os.fstat`，不是普通文件就返回 `False`、不读 → 是普通文件才 `os.read(fd, 100)`；
  任何一步出 `OSError` 都返回 `False`，文件描述符在 `finally` 里关掉。判断标记的那一行（长度、魔数、`application_id`）没有变。替身后端的 `check_env()` 没有改：
  FIFO 路径存在、位置在临时目录下，于是走到 `is_marked()`，拿到 `False` 之后按“没有标记”退出。
- **临时目录取决于 `TMPDIR`（L-3）**：替身后端和合成库模块所说的“临时目录”是 `tempfile.gettempdir()`，它依次看环境变量 `TMPDIR`、`TEMP`、`TMP`，都没有才用 `/tmp`
  （WSL 里通常就是 `/tmp`；pytest 的 `tmp_path` 在它下面）。把 `TMPDIR` 设成家目录，家目录就算“临时目录”，位置这一条就挡不住家目录下的文件了。这时还有两道检查：
  库必须带合成库标记，而标记只有 `synthetic.create()` 新建的库才有，`create()` 又不能给已有的库补标记，所以复制来的真实库没有标记；
  个人持仓目录（`~/.local/share/quantmind/personal/`）之下的路径在查位置之前就被拒绝，与 `TMPDIR` 无关。这两点也写进了替身后端和 `synthetic.py` 的模块说明。
- 测试（`tests/v2/test_nodump_gate.py`，4 条新测试）：
  - `test_is_marked_refuses_a_fifo_without_blocking`
  - `test_mock_backend_refuses_a_fifo_quickly`
  - `test_is_marked_reads_only_the_100_byte_header`
  - `test_mock_backend_with_tmpdir_at_home_still_needs_the_marker_and_refuses_the_personal_dir`

  `run_py` 和 `_mock` 加了可选的 `timeout` 参数，默认仍是 55 秒。
