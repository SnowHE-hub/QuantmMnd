<!-- 代录说明：本文件由主控从 外援产出/QuantMind手机App_Judge_nodump集成_20261116.md 原样代录（2026-12-06）。结论：258074e 通过（复核 N.1）；合入前最终确认 S.1 通过，按 Q-1/Q-2/N-1 合入。 -->

# Judge：V2 桌面接口防转储和个人持仓 503 闸（v2/nodump-integ，2026-11-16）

## 被验对象

`v2/nodump-integ` 分支，从 df2ff1b 拉出，开发工作树在 `~/projects/qmv2-nodump-be`。

| 提交 | 内容 | 时间 |
|---|---|---|
| ea70607 | 计划文档 | 06:07 |
| a18bc53 | 代码 | 06:11 |
| 4817d85 | 测试夹具 | 10:13 |

依据是主控的裁定：在 integration 一侧，prctl 失败时个人持仓路由回 503，其他路由照常。

## 我在哪里做的、做了什么

- **工作树**：都在 `~/c3_scratch/judge_integ/`。`wt` 在 4817d85，`base` 在 df2ff1b，两个都干净。
- **临时工作树**：探针用的 `pw`、试合并用的 `mergetest`、变异用的 `mut` 都已移除。
- **开发工作树**：在 4817d85，状态干净。
- **时段**：
  - 10:19–10:55 只读代码、跑轻量探针，用的是进程内 TestClient 和合成假库。
  - 回归、变异、合并后的测试从 12:36 开始，13:30 完成。
  - 崩溃测试 13:40 完成。
  - 11:15–12:35 什么都没跑。
- **约束**：没有部署、重启、push。生产 8780 全程没有监听。持仓库只用合成假库，我的服务进程装了审计钩子，一旦打开个人目录就立即退出，实际没有触发过。

脚本：`test_judge_gate_probe.py`、`probe.sh`、`merge_check.sh`、`crash_integ.sh`、`crash_wrap.sh`、`tests.sh`、`../judge_mut_three.py`。结果文件：`gate.jsonl`、`pytest_{base,wt,merged}.log`、`mut.log`。

## 1. 结论：不通过

阻塞项只有一条，修起来很简单。

| # | 级别 | 问题 | 怎么改 |
|---|---|---|---|
| I-1 | **P2** | **普通的助手提问绕得过 503 闸，而且照样把全部账户的持仓加载进内存。** 闸只在请求体带 `include_holdings: true` 或 `account` 时才把 `/api/v2/assistant/ask` 算作个人请求。可是 `assistant/engine.py` 的 `ask()` 对**每一次**合法提问，在隐私检查之前都会做三件事：打开持仓库；读出全部账户名（`list_accounts`）；读出全部账户的股数、成交价、成本金额、本金（`private_values_of`）和全部持仓批次（`all_lots`）。所以进程仍可转储时，一句普通的"今天大盘怎么样"就能把全部持仓读进一个可转储的进程。主控裁定 503 闸，要防的正是这件事 | 进程处在"拦截"状态时，把**全部** `POST /api/v2/assistant/ask` 都当作个人请求回 503。另一种做法是让 `ask()` 在拦截状态下不打开持仓库，但隐私检查本身需要这些私有数值，这样改更麻烦。所以建议前一种。同时把测试里 `PUBLIC` 列表中的两条普通 ask 移到 `PERSONAL`，并用真的 `engine.ask` 走一遍（我的探针就是这么做的） |

**I-1 的复现**（`test_judge_gate_probe.py::test_probe_assistant_plain_question_loads_holdings_while_blocked`）：
- 准备：用真的 `api_server.app`、真的闸、真的 `engine.ask`，合成假库里有一个账户，名字是"示例账户"，本金 88888。把状态设成"入口调用过 harden、但进程仍可转储"。我把 `screen_question` 换成了截停函数，确保不会调用任何外部模型。
- 下表前三种请求体，闸都没有拦，引擎都打开了一次持仓库，读出了账户名 `["示例账户"]` 和 7 个私有数值。返回 502，是我截停造成的。

| 请求体 | 结果 |
|---|---|
| `{"question": "…"}` | 没拦，持仓已读进内存 |
| `{"question": "…", "include_holdings": false}` | 没拦，持仓已读进内存 |
| `{"question": "…", "account": null}` | 没拦，持仓已读进内存 |
| `{"question": "…", "include_holdings": true, "account": "示例账户"}` | 503，持仓库没有打开 |

还有一条建议修、但不阻塞：用 `uvicorn 模块:app` 直接启动时，闸不起作用（第 3 节，I-2，P3）。

除此之外，其余几项都通过：
- 经 `main()` 启动的进程崩溃时不产生转储；
- prctl 失败时，持仓路由和带 account 的请求都回 503；
- 三条分支依次合进 1f4f0d5 没有冲突，三份 `common/nodump.py` 逐字节相同；
- 夹具修复是对的，不会掩盖真实问题；
- 回归没有新增失败；
- 13 个变异杀死 12 个，剩下的 1 个实际上是等价变异。

## 2. 会读个人持仓的路由，逐条核对是否被闸覆盖

**闸挂在哪里。** 闸挂在 `quantmind/v2/api/__init__.py` 的 `include()` 上。`mount()` 挂载的 7 个 V2 路由模块全部经过它：holdings、assistant、premarket、postmarket、arena、pillars、regime_v4。

**闸在什么时候执行。** 我用一个替身依赖记录持仓库有没有被打开：拦截状态下请求 `/holdings/accounts`，返回 503，而打开持仓库的依赖 `get_store_ro` 一次都没有被调用。也就是说，闸先于持仓库被打开就执行了。

**Line A 自己的 `/api/*`。** 这些接口里没有任何地方读个人持仓。`api_server.py` 唯一和 v2 有关的就是 `_mount_v2`。

| 路由 | 什么时候读个人持仓 | 闸有没有覆盖 |
|---|---|---|
| `/api/v2/holdings/*`（除 `/meta`） | 全部 | 覆盖。我实测 `/holdings/accounts` 回 503，`/holdings/../holdings/accounts` 回 503，结尾带斜杠的回 307 重定向且不带内容 |
| `/api/v2/holdings/meta` | 不读内容，只看库文件在不在、读 `PRAGMA user_version` | 按设计不拦，带 `?account=` 也不拦。返回里没有持仓内容，可以接受 |
| `/api/v2/premarket/{date}` | 带 `account` 时读诊断；带 `X-QM-Capital` 时用本金 | 覆盖。请求头大小写不同也拦。查询参数写成 `Account=`（大小写不同）时，接口本身就不认这个参数，不会读持仓，返回的只是公开页 |
| `/api/v2/postmarket/{date}`、`/watch`、`/suggestions` | 带 `account` 时才读（`store_fn() if … and account`） | 覆盖。`?account=`（空值）也回 503 |
| `/api/v2/postmarket/{date}/attribution` | 必须带 `account` | 覆盖，实测 503 |
| `/api/v2/postmarket/arena`、`/market`、`/hitrates` | 不读 | 不拦，正确 |
| **`POST /api/v2/assistant/ask`** | **每一次合法提问都读全部账户的持仓**（engine.py 第 247–251 行） | **只在请求体带 `include_holdings` 或 `account` 时拦：I-1** |
| `/api/v2/assistant/budget` | 不读 | 不拦，正确 |
| arena、pillars、regime_v4、regime | 不读（公开数据） | 不拦，正确 |
| `/api/v2/health` | 不读 | 不经过闸，正确 |

## 3. 用 `uvicorn 模块:app` 直接启动时闸不起作用（I-2，建议修，P3）

**风险有多大。**
- 闸的条件是 `attempted() is not None and not is_off()`。不经过 `main()` 启动，`attempted()` 就是 None，闸不生效，进程可转储，个人持仓路由照常返回。
- 我查了仓库里不经过 `main()` 用到 `app` 的地方，共三处，生产都不走这条路：
  - `frontend/live_runner.ts` 的健康审计：只读行情；
  - `frontend/scripts/assistant_mock_backend.py`：用测试库；
  - `CommandGenerator.tsx` 生成的 `python -c` 命令。
- launch.json、文档里的重启命令、`delta.json` 里的开发后端，用的都是 `-m quantmind.line_a.api_server`，也就是经过 `main()`。
- 所以发生的可能性低。但一旦有人习惯性地敲 `uvicorn quantmind.line_a.api_server:app`，就会在没有任何报错的情况下暴露个人持仓，只有 `/api/health` 的 `core_dumps: on` 能看出来。

**建议修，而且很便宜，可以和 I-1 一起做。** 把闸改成默认关闭：

1. `blocked()` 改成"进程可转储就拦"。除非显式放行，否则不论入口有没有调用过 harden，都拦个人路由。也就是去掉 `attempted() is not None` 这个前提，改成 `not is_off() and not _ALLOW_DUMPABLE`。
2. `_ALLOW_DUMPABLE` 只有两处会设：`tests/conftest.py` 的自动夹具（每个测试开始时设、结束时恢复），以及 `assistant_mock_backend.py`。这两处都用合成库或测试库。
3. 这样 uvicorn 直接启动、`python -c` 导入 `app` 时，个人路由都回 503，同时提示"请用 `python -m … api_server` 启动"；测试照常。
4. `attempted()` 仍然保留，用来在提示里区分两种情况："没有经入口启动"和"经入口启动、但没能关掉转储"。

另一种做法是在 FastAPI 的 startup 或 lifespan 里调用 harden，这样能覆盖 uvicorn 直接启动的情况。但这会让测试进程里用 `with TestClient(app)` 的地方也调用 harden，需要另外的夹具去处理，不如上面的做法简单。

## 4. 亲手验证：经 `main()` 启动、崩溃、prctl 失败

**做法。** `crash_integ.sh` 先用 `tests/v2/conftest._make_ref` 造一个合成假库（一个账户"示例账户"，本金 88888，一笔 600000.SH 的买入），把 `QM_V2_HOLDINGS_DB` 指向它。服务进程经真的 `api_server.main()` 起在 127.0.0.1 的随机端口，并装了审计钩子：一旦打开个人目录就立即以 97 退出。实际没有触发过。

| 模式 | 结果 |
|---|---|
| 正常（prctl 可用） | `/proc/<pid>/status` 属主是 root。带中文 account 的盘前请求回 400，这是接口自己的 account 格式校验，说明没有被闸拦。`/holdings/meta`、`/arena/configs` 都是 200。`kill -SEGV` 之后 rc 139，**`%TEMP%\wsl-crashes` 前后都是 1 个文件，没有产生转储** |
| prctl 失败（端口 52139，把 `nodump._prctl` 换成返回 -1 的替身） | `/api/health` 的 `core_dumps` 是 `on`；**`/holdings/accounts` 回 503，响应里没有合成数据**；带 account 的盘前请求回 503；`/holdings/meta`、`/arena/configs` 都是 200；`/proc` 属主是 lenovo，即进程仍可转储 |

说明一点：正常模式那一行日志的开头（`core_dumps` 字段和账户列表的状态码）在输出时被截掉了，日志里看不到。但 `/proc` 属主是 root、崩溃没有产生转储，这两条结论不受影响。开发者自己的测试 `test_real_main_serves_personal_routes_only_when_core_dumps_are_off` 在子进程里已经核对过正常模式下是 `off` 和 200。按要求不重复跑。

## 5. 三条分支依次合进 1f4f0d5

**做法。** 在临时工作树里，从 1f4f0d5（detached）开始，依次合并 `v2/app-amounts`、`v2/nodump-integ`、`t/035-nodump`。

**结果。**
- **三次合并都没有冲突。** `api_server.py`、`brain.py`、`formal.py`、`harness/slices.py` 是 git 自动合并的。合并后检查：`api_server.py` 里只有一行 harden、一个 `core_dumps` 字段、一处 `from quantmind.common import nodump`；`quantmind/v2/nodump.py` 是转发。
- **三份 `quantmind/common/nodump.py` 逐字节相同**，sha256 是 `bb8a0f1532d09843…`，三份 `__init__.py` 也相同。
- **合并后的代码树跑同一套回归，577 项全部通过。**

**合并时要注意。** `t/035-nodump` 合进 integration 会一起带进 61 个提交，其中 55 个和 nodump 无关（T-054、U23、日常可靠性、T-056 等）。integration 这一侧的 nodump 改动已经由本分支做好了。所以建议：integration 只合 `v2/nodump-integ`；`t/035-nodump` 只快进合并到 qm-t035。详见 8780 报告第二轮的 2-4 节。

## 6. 第一次回归多出的 37 个失败，以及夹具的修复

**原因是对的。**
- `harden()` 把结果记在模块级变量 `_attempted` 里。
- conftest 给测试进程设了 `QM_NODUMP=0`。所以任何一个在进程里调用过入口 `main()` 的测试，都会把 `_attempted` 记成 False。
- 之后的测试里 `blocked()` 就成立了，个人持仓路由于是全部回 503。

**我复现了这个泄漏。** 变异 G13 去掉 conftest 里的清零，在我选的 8 个文件上有 **34 个失败**。开发者是在更大的范围上量的，报的是 37 个，量级一致。

**修复是对的：每个测试开始时用 `monkeypatch.setattr(nodump, "_attempted", None)` 清零，结束时自动恢复。**

**它会不会掩盖真实问题：不会。** 能被它掩盖的，只可能是"生产代码在模块导入时就调用了 harden"这类错误。而这类错误另有三条测试守着，不依赖这次的清零：
- 导入时调用 harden 会发生在测试收集阶段，那时夹具还没生效、`QM_NODUMP` 也还没设，pytest 进程会真的变成不可转储，`test_pytest_process_itself_stays_dumpable` 会失败；
- `test_importing_an_entry_module_does_not_call_prctl` 在子进程里核对，只导入模块不调用 `main()` 时仍然可转储；
- `test_real_main_serves_personal_routes_only_when_core_dumps_are_off` 在独立的子进程里经真的 `main()` 跑，不受这个夹具影响。

## 7. 回归和变异

**回归。** 选了与改动相关的 19 个测试文件，含全部 V2 接口、助手、诊断、持仓、nodump、手机金额和网关的测试。

| 代码树 | 用例数 | 失败 |
|---|---|---|
| df2ff1b（基线） | 489 | 0 |
| 4817d85 | 538 | 0 |
| 三条分支合并之后 | 577 | 0 |

4817d85 新增失败 0 个，多出的 49 项都来自 nodump 的测试。

**变异：13 个，杀死 12 个。**

| 结果 | 变异 |
|---|---|
| 杀死 | G01：`blocked` 不看 `attempted` |
| 杀死 | G02：`blocked` 不看 `is_off` |
| 杀死 | G03：`/meta` 也拦 |
| 杀死 | G04：不看 `account` 参数 |
| 杀死 | G05：不看本金请求头 |
| 杀死 | G06：助手只看 `include_holdings` |
| 杀死 | G08：`include()` 不注入闸 |
| 杀死 | G09：`api_server` 不调 harden |
| 杀死 | G10：用 403 代替 503 |
| 杀死 | G11：拒绝时不带 `no-store` |
| 杀死 | G12：diagnose 命令行不调 harden |
| 杀死 | G13：conftest 不清记录，34 个失败 |
| 存活 | G07：请求体读不出来时按"不带持仓"算 |

G07 存活不是测试漏了：FastAPI 在执行依赖之前就会解析请求体，JSON 不合法时直接回 422，根本走不到闸。所以"读不出来"这个分支在实际运行中不会被执行，属于等价变异。开发者在实现记录里也写明了这一点。

## 8. 建议项

| # | 级别 | 建议 |
|---|---|---|
| I-1 | **P2（阻塞）** | 进程处在拦截状态时，全部 `POST /api/v2/assistant/ask` 都回 503；测试改用真的 `engine.ask` 断言"拦截时持仓库一次都没有打开" |
| I-2 | P3（建议本轮一起修） | 闸改成默认关闭：进程可转储就拦个人路由，只有测试夹具和 mock 后端显式放行。这样能堵住 uvicorn 直接启动的口子 |
| I-3 | P3 | 删掉 `gate()` 里"请求体读不出来按带持仓算"这段永远走不到的分支，或者在注释里写明它是兜底；按 I-1 修完之后，这段代码本身就不需要了 |
| I-4 | 流程 | integration 只合 `v2/nodump-integ`，不要合 `t/035-nodump`（见第 5 节） |


---

## 复核（fb7dfcd / 1064f14）

**被验对象**：`v2/nodump-integ` 上 4817d85 之后的三个提交。

| 提交 | 内容 | 时间 |
|---|---|---|
| ee65c65 | 设计记录第 9 节 | 17:20 |
| 311c2ad | 代码、测试，以及文档第 10 节 | 17:34 |
| fb7dfcd | 纯文档 | 20:32 |

**时段。**
- 探针、回归、试合并、变异都在悉尼时间 11-16 的 20:36–21:46 完成，没有碰 00:30–05:00。
- 额度恢复之后（11-17 01:31 起）只做了比对 junit 文件、写报告这两件轻量的事。

**现场。**
- 我的 `wt` 在 fb7dfcd，状态干净。
- 临时工作树 `pw`、`mergetest`、`mut` 都已移除。
- 开发工作树在 fb7dfcd，状态干净。
- `/dev/shm`、`/tmp` 都没有残留。`wsl-crashes` 里仍只有原来的 1 个文件。

**脚本**：`test_judge_gate_probe2.py`、`uvicorn_check.sh`、`../judge_fx_probe.sh`、`../judge_fx_heavy.sh`、`../judge_mut_fx.py`。结果文件：`gate2.jsonl`、`pytest_fx*.log`、`junit_fx*.xml`、`mut_fx.log`。

### F.1 结论：通过

上一轮的两条问题都已修好：I-1（P2）和 I-2（P3）。没有新的阻塞项。

### F.2 I-1：助手提问已经全部拦下，而且持仓库一次都没打开

**怎么测的。** 用真的 `api_server.app`、真的闸、真的 `engine.ask`，接上合成假库（账户名"示例账户"，本金 88888）。为了确认持仓库到底开没开，我把 `HoldingsStore.open_existing` 包了一层计数，所以不论从哪个地方打开持仓库都会被记下。再把 `screen_question` 换成截停函数，保证不会调用任何外部模型。

**进程处在拦截状态时。** 我试了两种拦截状态，四种请求体都返回 **503**，打开次数为 **0**，响应里也没有账户名和本金：

- 两种状态：
  - 入口调用过 harden，但进程仍可转储；
  - 没有经过入口（uvicorn 直接起服务就是这种状态），也没有放行。
- 四种请求体：
  - 只有 question；
  - 带 `include_holdings:false`；
  - 带 `account:null`；
  - 带 `include_holdings:true` 和 `account`。

另外几条路由的结果：

| 请求 | 结果 |
|---|---|
| `/holdings/accounts` | 503，打开次数为 0；拒绝文字按进程状态区分（`REFUSED` 或 `REFUSED_NO_ENTRY`） |
| `/api/v2/assistant/ask/`（末尾多一个斜杠） | 307 重定向，不带数据 |
| `/assistant/budget`、`/holdings/meta`、`/arena/configs` | 照常 200 |

**两个对照组。** 一种是"没有经过入口、但已放行"，即测试和 mock 后端所处的状态；另一种是"入口已关掉转储"。这两种状态下，助手提问照常进入引擎，持仓库打开 1 次，读出账户名和 7 个私有数值。这正是放行时应有的表现，也说明我的计数器本身没有失灵。

开发者自己的测试同样用的是真的 `engine.ask`。有一个测试（`test_every_assistant_question_is_refused_before_the_holdings_store_is_opened`）专门检查这一点：只要把闸改成"拒绝之前先打开持仓库读账户"，它就会失败——我做的变异 A4 就是这样被杀死的。

### F.3 I-2：用 uvicorn 直接启动，闸照样生效

我用 `python -m uvicorn quantmind.line_a.api_server:app` 直接起服务，没有经过 `main()`：127.0.0.1 随机端口，合成假库，`HOME` 指向一个临时目录。这样即使有代码去找个人目录的默认位置，找到的也只是临时目录。

| 请求 | 结果 |
|---|---|
| `/proc/<pid>/status` 的属主 | lenovo（进程可转储） |
| `/api/health` | `core_dumps: on` |
| `GET /api/v2/holdings/accounts` | **503**，返回"不是经入口启动"的拒绝文字，响应里没有合成数据 |
| `GET /api/v2/premarket/latest?account=…` | **503** |
| `POST /api/v2/assistant/ask`（只有 question） | **503** |
| `/holdings/meta`、`/arena/configs`、`/assistant/budget` | 200 |
| 临时 HOME 下的 `.local` | 一个文件都没有被创建 |

### F.4 放行开关：没有任何生产路径能打开它

我用 `git grep --untracked` 扫了整个工作树（文档除外），找 `_ALLOW_DUMPABLE` 和 `allow_dumpable`。除了 `nodump_gate.py` 自己的定义，只出现在两个地方：

- `tests/conftest.py` 的自动夹具：用 monkeypatch 设置，每个测试结束后恢复；
- `frontend/scripts/assistant_mock_backend.py` 的 `main()`：调用顺序是先 `check_env()`，再放行，最后 `uvicorn.run`。

除此之外：
- 没有环境变量、命令行参数或配置项能改这个开关；
- `quantmind/`、`scripts/`、`app/` 下的生产代码里，`nodump_gate` 只在 `v2/api/__init__.py` 挂闸时被引用；
- 入口一旦调用过 harden，`blocked()` 就不再看这个开关。

开发者的测试会扫描整个工作树，看还有哪里出现这个开关的名字。我做的三个"在生产路径上放行"的变异——B5（导入 api_server 时放行）、J1（在助手接口的 `get_deps` 里放行）、B9（用环境变量打开）——都被这条测试杀死了。

### F.5 回归

12-36 跑的是同一组 19 个测试文件。

| 被测 | 用例数 | 失败 | 对比基线 |
|---|---|---|---|
| fb7dfcd | 553 | 0 | df2ff1b 489 项、4817d85 538 项，都没有新增失败。比 4817d85 多出的 15 项都来自 `test_nodump_gate` |
| 三条分支合并后 | 593 | 0 | 上一轮合并后 577 项，没有新增失败 |

两个数和开发者报的 553、593 一致。

### F.6 试合并到 1f4f0d5

在临时工作树里，依次合并 `v2/app-amounts`（1064f14）、`v2/nodump-integ`（fb7dfcd）、`t/035-nodump`（e76337c），**都没有冲突**。合并后：

- 三份 `common/nodump.py` 仍然逐字节相同，sha256 是 `bb8a0f15…`；
- 闸里有"助手提问一律拦"这一条；
- 593 项测试全部通过。

上一轮第 5 节提醒过的流程问题仍然成立：integration 只合 `v2/nodump-integ`，不要合 `t/035-nodump`。

### F.7 变异：9 个，全部杀死

| 编号 | 改动 | 被哪个测试杀死 |
|---|---|---|
| A3 | （复现开发的）助手提问不算个人请求 | 11 个失败 |
| A4 | （复现开发的同类）闸在拒绝之前先打开持仓库读账户 | `…refused_before_the_holdings_store_is_opened` |
| B3 | （复现开发的）入口调用过 harden 之后放行开关仍然有效 | 7 个失败 |
| B5 | （复现开发的）导入 api_server 时就放行 | 扫描测试，以及"只导入不经过 main 时拒绝"的测试 |
| B9 | （复现开发的）可以用环境变量打开开关 | 扫描测试 |
| J1 | （新）在助手接口的 `get_deps` 里放行 | 扫描测试 |
| J2 | （新）是否可转储改成相信 harden 的结果，不再每次现查 | 9 个失败 |
| J3 | （新）本金请求头按原样的大小写比，而 Starlette 的键都是小写 | 5 个失败 |
| J4 | （新）放行时顺手把 harden 的记录清掉，让放行能盖过入口 | `test_the_allow_switch_does_nothing_once_an_entry_point_called_harden` |

主控已经裁定可以保留 403 和 422 两种情形：请求到不了处理函数、持仓库打开次数为 0。我没有单独再测。

### F.8 建议项（P3，不阻塞）

| # | 建议 |
|---|---|
| F-1 | `assistant_mock_backend.py` 的 `check_env()` 只拒绝"指向个人目录下"的路径。如果有人把真实持仓库复制到别的目录，再拿 mock 后端去读，就会在一个可转储的进程里放行个人持仓路由。这是开发用的脚本，风险低。可以考虑再加一条检查：库里的账户名要带测试标记，或者库文件必须在临时目录里 |


---

## 复核（873e544 / c1185eb）

**被验对象**：`v2/nodump-integ`，fb7dfcd..873e544。

| 提交 | 内容 |
|---|---|
| d5f09df | 预登记 |
| 50e7520 | F-1 的代码和测试 |
| c3b159b、a36f914 | 结果文档 |
| 873e544 | 只改注释 |

**时段。**
- 11-17：探针和本分支的回归在 15:04–15:20 完成。
- 后面的任务在 15:19 被中断。11-20 改为 05:02 之后再跑，06:19 跑完：试合并、合并后的测试、变异都在这段时间。
- 00:30–05:00 和 11:15–12:35 两个时段都没有跑任何东西。

**现场。**
- 我的 `wt` 在 873e544，状态干净；临时工作树 `mergetest`、`mut` 已移除。
- 开发者工作树在 873e544，状态干净。
- `/dev/shm`、`/tmp` 都没有残留。`wsl-crashes` 里仍是原来那 1 个文件。

**脚本**：`../judge_last_probe.py`、`../judge_last_heavy.sh`、`../judge_last_resume.sh`、`../judge_mut_last.py`。**结果文件**：`pytest_last*.log`、`junit_last*.xml`、`mut_last.log`。

### L.1 结论：通过（这是合入前的最后一轮）

F-1 已修好，没有阻塞项，只剩几条 P3 建议，见 L.5。

### L.2 只读 100 字节库头，算不算"不打开那个库"

我用审计钩子在临时目录里实测（`judge_last_probe.py`），读的是一个没有标记的库，里面放了合成行"示例 9300"：

- **`is_marked()` 做了什么。** 只对那个文件做了一次只读的 `open`（`"r"` 模式），**没有调用 `sqlite3.connect`**。
- **这 100 字节里能看到什么。** 库头里能看到 SQLite 魔数、页大小（4096）、页数（2）、修改计数（2）。合成行的内容不在里面（`contains_row_text = False`）。所以如果有人把一个真实库复制到临时目录，这里最多能知道库有多大、改过几次，拿不到任何持仓。
- **检查的先后顺序。** 先查位置，位置不对就直接退出，文件一次都不碰；变异 K5 和开发者的 F12 都是被这一条测试杀死的。只有位置在临时目录下，才会去读库头。
- **结论。** 只读 100 字节符合"不打开那个库"的本意：不建 sqlite 连接，读不到任何表里的内容。要说"打开"，只是在操作系统层面打开这个文件读了 100 字节。我认为可以接受。

**还剩三处小风险，都只影响替身后端，都是 P3：**

1. **临时目录里的 FIFO 会让程序卡住。** 如果 `QM_V2_HOLDINGS_DB` 指向临时目录里的一个 FIFO，`open(…, "rb")` 会一直阻塞，我实测 5 秒后还卡着。结果只是替身后端起不来，不会泄露数据。建议先用 `os.open(…, O_RDONLY | O_NONBLOCK)` 打开，再 `fstat` 确认是普通文件，才去读。
2. **临时目录的位置跟着环境变量 `TMPDIR` 走。** 实测把 `TMPDIR` 设成家目录后，"临时目录"就变成了 `/home/lenovo`。不过还有两道检查兜底：一是库必须带标记，二是另有一条单独的检查拦个人目录。所以要有人故意在家目录下放一个带标记的库才会被接受，风险很低。
3. **"只读 100 字节"这一点没有测试守着。** 变异 K9 把它改成"读整个文件再截前 100 字节"，测试照样全过。读出来的结论一样，但会把整个库读进内存。建议加一个测试，断言实际只读了 100 字节，例如把 `open` 包一层、记录 `read` 的参数。

### L.3 回归和试合并

| 对象 | 用例数 | 失败 | 和谁比 |
|---|---|---|---|
| 873e544 | 557 | 0 | df2ff1b 是 489 项，fb7dfcd 是 553 项，都没有新增失败 |
| 1f4f0d5 上依次合并 app-amounts（c1185eb）、nodump-integ（873e544）、t/035-nodump（e76337c） | 598 | 0 | 上一轮合并后是 593 项，没有新增失败，多出 5 项 |

- 比 fb7dfcd 多出的 4 项：2 项是 `test_nodump_gate` 的新测试；另外 2 项是 `test_holdings_privacy` 原有的"不导入网络模块、不打印持仓"检查，现在也会扫描新加的 `synthetic.py`。
- 三次合并都**没有冲突**。合并后三份 `common/nodump.py` 逐字节相同（sha256 `bb8a0f15…`）。
- 557 和 598 这两个数与开发者自报的一致。

### L.4 变异

| 编号 | 内容 | 结果 |
|---|---|---|
| F12 | （复现开发者的）先建 sqlite 连接，再读标记 | **杀死** |
| K5 | 位置检查形同虚设，任何路径都算在临时目录下 | **杀死** |
| K6 | 临时目录本身也算在临时目录下 | **杀死** |
| K7 | 读标记时不检查 SQLite 魔数 | **杀死** |
| K8 | `create()` 可以给已经存在的库补标记 | **杀死** |
| K9 | 读整个文件，再截前 100 字节 | **存活**，见 L.2 第 3 点 |

### L.5 建议项（都是 P3，不阻塞）

| # | 建议 |
|---|---|
| L-1 | `is_marked()` 改为先用 `O_NONBLOCK` 打开、再 `fstat` 确认是普通文件，然后才读，避免碰到 FIFO 卡住 |
| L-2 | 补一个测试，断言 `is_marked()` 实际只读了 100 字节（对应存活的 K9） |
| L-3 | 文档里写明：临时目录的位置取决于 `TMPDIR` |

## 复核（258074e，L-1..L-3 轻复核，11-20）

**对象**：v2/nodump-integ 873e544→258074e（db5c661 预登记 11.7；258074e 改 `synthetic.is_marked()`，新增 4 条测试，文档 11.8 补 TMPDIR）。
**时段**：重测试在 08:30–09:13 跑完；11:15–12:35 只做了只读检查（读结果、`git merge-tree`、对比 junit）。三方解冲突后的合并测试排在 12:36 之后（见 N.4）。

### N.1 结论：258074e 通过；三分支合并按 N.4 的解法解冲突后全过

L-1、L-2、L-3 都已修好，开发者自报的数字（回归 561 项、0 新增失败、0 消失；K9/K9b/L1a/L1b 全杀）我都独立复现了。没有新的阻塞项。
GW-D7（8eab43c）和 app-amounts（c1185eb）在 `quantmind/v2/mobile_gw/__main__.py` 的 `serve()` 处**冲突**。这个冲突和 nodump-integ 无关，但不能简单取 GW-D7 一侧：
- **按 N.4 的并集解法：** 三分支合并后 22 个测试文件、671 项全过。
- **误取 GW-D7 一侧：** 会被 `test_c12_server_error_output_has_type_only` 抓住。

### N.2 新的 `is_marked()`：有没有新的竞态或绕过

我用 `judge_l_probe.py` 在临时目录里实测：

| 情形 | 结果 |
|---|---|
| FIFO（没有写端，或者有写端） | 立刻返回 False，不阻塞 |
| 指向 FIFO 的符号链接 | 立刻返回 False（`os.open` 跟随链接，打开的是 FIFO 本身，`fstat` 看到的不是普通文件） |
| 指向 `/dev/zero` 的符号链接 | False |
| 目录 | False（`os.open` 只读打开目录能成功，但 `S_ISREG` 不成立） |
| 临时目录里指向一个带标记库的符号链接 | True。`check_env` 先 `resolve()` 再判断位置，所以链接指向临时目录外的话，在位置检查那一步就被拒了 |
| 连调 400 次 | 没有 fd 泄漏 |

- **类型检查和读取之间没有竞态。** `fstat` 和 `read` 用的是同一个 fd，路径在 `fstat` 之前或之后被换掉都没有影响：检查的和读到的是同一个文件。
- **`O_NONBLOCK` 对普通文件的读没有影响。** Linux 对普通文件不理会这个标志，`read` 照常返回 100 字节。
- **剩下的同用户竞态（P3，不阻塞）。** `check_env` 检查完以后，`HoldingsStore` 会按路径再打开一次。在这两步之间，同一个用户可以把路径换成别的文件。但能做这件事的人本来就能直接读那个文件，所以不算新的暴露面，而且只影响替身后端。
- **fd 没带 `O_CLOEXEC`（极小）。** Python 的 `os.open` 默认就是不可继承的（PEP 446），fd 也随即关掉了，实际上没有影响。

### N.3 rchar 的测法稳不稳

`test_is_marked_reads_only_the_100_byte_header` 的做法如下：
- 在子进程里连续读三次 `/proc/self/io`：先读 a，再读 b，然后调 `is_marked`，再读 c。
- 用 `(c−b)−(b−a)` 减掉读 `/proc` 本身的开销，再断言结果在 100–120 字节之间。

我认为这个测法是稳健的：
- **我单独连跑了 30 次，0 次失败。**
- 子进程是单线程的，量的这一段只做 `os.open`、`os.fstat`、`os.read` 这几个系统调用，中间不会 import 任何东西，也不会有别的读入。
- 两种错误实现都会被抓住：缓冲读（`open(…,"rb").read(100)` 一次至少读 4096 字节）和"读整个文件再截"，差值都远超 120。下表的变异 K9b、K9′ 也证实了这一点。
- 唯一的前提是 `/proc/self/io` 可用：Linux 上一定有，而且整份测试本来就只在 Linux 上跑。

### N.4 回归、变异和试合并

**回归（只在 258074e 上跑）。**

| 对象 | 用例数 | 失败 | 对比 |
|---|---|---|---|
| 258074e | 561 | 0 | 873e544 是 557 项：逐条对比，0 项消失，0 项状态变化，新增 4 项，即 `test_nodump_gate` 的 4 条新测试 |

**变异（`mut_l.log`；跑完后工作树干净）。**

| 编号 | 内容 | 结果 |
|---|---|---|
| K9′ | 读 16 MB，再截前 100 字节 | **杀死**（rchar 测试） |
| K9b | 带缓冲地读 100 字节 | **杀死**（rchar 测试） |
| L1a | 打开时不带 `O_NONBLOCK` | **杀死**（FIFO 的 2 条测试） |
| L1b | 不检查是不是普通文件 | **杀死** |
| J7 | 只拒绝目录（FIFO 和设备照读） | **杀死** |
| J6 | 按路径 `stat`，不按 fd 做 `fstat` | 存活。只有在检查和读取之间被人换掉文件时，它和原实现的行为才不同，测试很难稳定地造出这个情形。不要求补测试 |

**试合并（基于 1f4f0d5；app-amounts 还没修 M-1/M-2，按要求用 c1185eb）。**

| 合并 | 结果 |
|---|---|
| 258074e | 无冲突 |
| c1185eb | 无冲突 |
| 8eab43c（GW-D7） | **冲突**：`quantmind/v2/mobile_gw/__main__.py` |

**只合前两个分支时的测试**：624 项，0 失败（`junit_merge3.xml`）。拿上一轮合并结果（598 项）逐条对比：
- 少的 2 项：`test_nodump` 的 `[claude_brain]` 参数。这些参数只在 `quantmind/line_a/claude_brain.py` 存在时才生成，而那个文件只在 t/035-nodump 上。上一轮合并了 t/035-nodump，这一轮的范围不含它，所以不是回归。
- 多的 28 项：4 条新的 nodump 测试，加上这次纳入的 `test_mobile_deploy` 和 `test_install_prep`（24 项）。
- 算式对得上：598 − 2 + 28 = 624。没有新增失败。

**冲突的性质。** 在 df2ff1b 之后，两边都改了 `serve()`：
- app-amounts 一侧（+19/−2）：
  - 新增 `error_line()`。
  - 新增 `class Server(ThreadingHTTPServer)`，只覆盖 `handle_error`，回溯只留类型、errno 和位置，不带异常消息，因为消息里可能有金额。
  - `serve()` 里把 `ThreadingHTTPServer` 换成 `Server`。
  - `main()` 开头调 `harden()`，启动行里加 `core_dumps`。
- GW-D7 一侧（+37/−14）：
  - `serve()` 改成带 `allow_lan` 和 `limits` 参数。
  - 先加载证书，再绑定端口。
  - 监听套接字不再包 TLS，改为 `ConnectionGuard(ctx, limits).attach(srv)`。
- `git merge-tree` 显示 `mobile_gateway.md`、`app.py`、`test_mobile_gateway.py` 两边也都改过，但能自动合并。

**正确的解法是两边取并集。** 用 GW-D7 版的 `serve()`，只把其中的 `ThreadingHTTPServer((host, port), …)` 换成 `Server((host, port), …)`，再保留 app-amounts 的 `error_line`、`Server`、`harden` 和 `core_dumps`：
- **为什么这样能叠在一起。** `transport.py` 的文档写明 `ConnectionGuard` 不要求特定的服务器子类，可以和"只改 `handle_error` 的子类"叠用。`GuardedHandler` 只吞握手和读写超时这几类异常，其它异常仍会走到 `srv.handle_error`。
- **不能直接取 GW-D7 一侧。** 那样会悄悄丢掉 `Server.handle_error`，回溯里的异常消息（可能带金额）会进系统日志。`test_mobile_gateway.py` 第 2162–2181 行用 `serve()` 起实例，并断言标准错误里的 `gateway_error` 行，这一错误解法预计会被它抓住。
- **我的脚本。** `judge_integ/resolve_main.py` 以 8eab43c 版为底，叠上 c1185eb 的改动，每个锚点都断言恰好匹配一处。在副本上干跑的结果：能解析；与 c1185eb 的差异全部属于 GW-D7，与 8eab43c 的差异全部属于 app-amounts。

**三方解冲突后的合并测试（12:36–12:42，`judge_l_m4.sh`，走 heavy_run）：全过。**
- **合并过程。** 在 1f4f0d5 上依次合入：
  - 258074e：无冲突。
  - c1185eb：无冲突。
  - 8eab43c：只在 `__main__.py` 冲突。我按上面的解法解开，解完后的合并提交是 c83b5a6（只存在于临时工作树里）。
- **解完的 `serve()`。** 用 `Server((host, port), make_handler(gw))` 建服务器，再 `return ConnectionGuard(ctx, limits).attach(srv)`。全树没有残留的冲突标记。
- **测试结果。** 22 个测试文件，**671 项全过**（`junit_m4.xml`）。
- **和只合两个分支时的 624 项（`junit_merge3.xml`）逐条比。**
  - 0 项消失，0 项状态变化。
  - 新增 47 项：
    - `test_mobile_gw_transport` 42 项；
    - `test_install_prep` 3 项、`test_mobile_deploy` 2 项，都是 GW-D7 分支给这两个已有文件新加的用例。
  - 自动合并的 `app.py`、`test_mobile_gateway.py`、`mobile_gateway.md` 没有引出任何失败。
- **错误解法被抓住了。** 同一棵树上，把 `serve()` 换回 GW-D7 原样（`ThreadingHTTPServer`，不用 `Server`）、其余改动不变，再只跑 `test_mobile_gateway.py`：1 失败，104 过（`pytest_m4wrong.log`）。
  - 失败的那条是 **`tests/v2/test_mobile_gateway.py::test_c12_server_error_output_has_type_only`**。
  - 这条测试通过 `serve()` 起实例，处理请求时制造异常，再断言标准错误里只有 `gateway_error`/`errno`/`where` 这一行。
  - 所以误取 GW-D7 一侧会被这条测试挡住。
- **收尾。** 跑完后网关源文件已还原到解好的版本，临时工作树 `m4` 已移除。

### N.5 建议项

| # | 级别 | 建议 |
|---|---|---|
| N-1 | 合并须知 | GW-D7 和 app-amounts 后合入的那条，要按 N.4 手工解 `__main__.py` 的冲突：取 GW-D7 的 `serve()`，用 `Server(...)` 代替 `ThreadingHTTPServer(...)`，保留 `error_line`、`Server`、`harden`、`core_dumps`。解完后必须跑 `test_mobile_gateway.py` 和 `test_mobile_gw_transport.py`。等 app-amounts 修完 M-1/M-2 后的新头出来，要再试合并一次 |
| N-2 | P3 | `check_env` 检查过后，`HoldingsStore` 按路径再打开一次，中间有同用户可利用的窗口（只影响替身后端）。如果以后要收紧：在 `is_marked` 拿到的 fd 上比对 `st_dev`/`st_ino`，store 打开后再比一次 |

**现场**：`judge_integ/wt` 在 258074e，状态干净；临时工作树 `mut`、`mergetest`、`m4` 已移除；`/dev/shm` 里没有我的东西（只有 PostgreSQL 的共享内存段）；`/tmp` 干净；开发者工作树和各分支都没有动过。
**结果文件**：`pytest_l.log`/`junit_l.xml`、`mut_l.log`、`pytest_merge3.log`/`junit_merge3.xml`、`m4_run.log`、`pytest_m4.log`/`junit_m4.xml`、`pytest_m4wrong.log`。
**脚本**：`../judge_l_probe.py`、`../judge_l_heavy.sh`、`../judge_mut_l.py`、`../judge_l_conflict.sh`、`../judge_l_cmp.py`、`../judge_l_m4.sh`、`resolve_main.py`、`tests_m4.sh`。

## 用最终头重做三方试合并（258074e + 8d17d09 + 8eab43c，11-20）

**对象。** 三条分支都用最终头：
- nodump-integ：258074e
- app-amounts：8d17d09（M-1/M-2 修完的头；复核见 C12 报告的"复核（8d17d09）"一节，结论是通过）
- GW-D7：8eab43c

在两个基点上各合一次：
- **A**：1f4f0d5，即之前的基点；
- **B**：b31ffe5，即 integration 的新头，已含 D8。

**时段。**
- 第一次在 18:22 启动，19:26 前后 WSL 重启把 A 打断在测试中途。半截的临时工作树 `mA` 已清掉，两次合并都整个重做了，时间是 19:30–20:18。
- 00:30–05:00 和 11:15–12:35 两个时段都没有跑。

### Q.1 结论：两个基点都合并通过

| 基点 | 冲突 | 结果 |
|---|---|---|
| A：1f4f0d5 | 只有 `__main__.py` | 671 项全过 |
| B：b31ffe5 | `__main__.py`、`README.md`、`test_install_prep.py` | 815 项全过 |

- 在两棵树上，`serve()` 原样取 GW-D7 这个错误解法，都会被 `test_c12_server_error_output_has_type_only` 抓住。
- B 上 D8 和 GW-D7 新出的两处冲突，有一处要合并的人**有意识地选边**，因为选错了测试抓不到。见 Q.3 和 Q-1。

### Q.2 A：1f4f0d5 + 258074e + 8d17d09 + 8eab43c

- **合并。** 258074e、8d17d09 都无冲突。8eab43c 只在 `__main__.py` 冲突，用 `resolve_main.py`（N.4 那种并集解法）解开，提交是 a078a35，只存在于临时工作树里。
- **测试。** 22 个文件，**671 项全过**（`junit_mA.xml`）。
- **和上一次三方合并逐条比**（c1185eb 头，671 项，`junit_m4.xml`）：
  - 消失 1 项、新增 1 项，就是 W23.7 里那条测试改名；
  - 0 项状态变化。
- **错误解法。** 把 `serve()` 换回 GW-D7 原样（用 `ThreadingHTTPServer`，不用 `Server`），只跑 `test_mobile_gateway.py`：
  - 1 失败、104 过（`pytest_mAwrong.log`）；
  - 失败的是 `tests/v2/test_mobile_gateway.py::test_c12_server_error_output_has_type_only`。

### Q.3 B：b31ffe5（含 D8）+ 258074e + 8d17d09 + 8eab43c

**合并。** 258074e、8d17d09 都无冲突。8eab43c 冲突 3 个文件，解开后的提交是 33db20a：

1. **`quantmind/v2/mobile_gw/__main__.py`。** 和 A 相同，用 `resolve_main.py` 解。
2. **`tests/v2/test_install_prep.py`，6 处，两边语义互斥。** D8 和 GW-D7 各自给伪终端驱动加了"等回显关掉再输入口令"的逻辑，口径相反：
   - **D8：** 回显没有稳定关掉，就杀掉子进程、判失败；配套的测试 `test_pty_driver_fails_whenever_the_program_does_not_keep_echo_off` 期望 on/flicker 两种情形抛 AssertionError。
   - **GW-D7：** 等不到也照样写口令，靠口令被回显出来让后面的断言失败；配套的测试 `test_pty_driver_sees_the_passphrase_whenever_the_program_reads_it_with_echo_on` 期望 on/flicker 时口令出现在输出里。
   - 两种驱动不能共存。我的解法：**整份取 D8 一侧**，即 integration 上已有的版本。这样解完的文件和 b31ffe5 上的逐字节相同。理由有三条：
     - D8 的做法更严，等不到就不写口令；
     - integration 上已经是它；
     - GW-D7 对这个文件的改动全部在这 6 处里面，没有别的东西会丢。
3. **`deploy/mobile/user/README.md`，1 处。**
   - D8 一侧：D14 的写法，`ca.key` 不备份，网关和手机都走通后销毁；
   - GW-D7 一侧：旧写法"备份完就删"，第 3 条去掉了 nginx。
   - 解法（`resolve_b.py`）：取 D8 的写法，第 3 条用 GW-D7 的"给网关用"。
   - 解完我查了 `ca.key` 和 nginx 相关的各行：`ca.key` 一律按 D14 写；nginx 只在"方式一不采用"的说明里出现。没有自相矛盾的地方。
   - 没有测试会读这份 README。

**测试。** 22 个文件，加上 D8 的 `test_backup_sensitive_crypt.py`，**815 项全过**（`junit_mB.xml`）。和 A 的 671 项逐条比：
- 0 项状态变化；
- 新增 144 项：`test_backup_sensitive_crypt`；
- 换掉 3 项：GW-D7 的驱动测试（3 个参数）换成了 D8 的驱动测试（3 个参数），这正是上面选边的结果；
- 其余用例逐条相同。

**错误解法 1。** `serve()` 原样取 GW-D7：1 失败、104 过（`pytest_mBwrong.log`），抓住它的同样是 `test_c12_server_error_output_has_type_only`。

**错误解法 2：`test_install_prep.py` 整份取 GW-D7 一侧。** 结果是 **14 项全过**（`pytest_mBprep_theirs.log`），**没有任何测试抓得到**。
- 原因是 GW-D7 的驱动和它自己的测试是自洽的。这样选，会悄悄丢掉 D8 更严的驱动和 D8 的测试。
- 如果只取一半，比如 D8 的驱动配 GW-D7 的测试，就一定会失败；所以真正的风险是"整份取 GW-D7"。

### Q.4 建议项

| # | 级别 | 建议 |
|---|---|---|
| Q-1 | 合并须知（重要） | 在 b31ffe5 或之后的 integration 上合入 GW-D7 时，`tests/v2/test_install_prep.py` **整份保留 integration（D8）一侧**，丢掉 GW-D7 的 `test_pty_driver_sees_the_passphrase…`。选错了测试抓不到（Q.3 的错误解法 2）。合并后请核对：`grep -c "test_pty_driver_fails_whenever" tests/v2/test_install_prep.py` 应为 1，`grep -c "sees_the_passphrase"` 应为 0。另外建议 GW-D7 的设计文档补一句：伪终端驱动以 D8 的严格做法为准 |
| Q-2 | 合并须知 | `deploy/mobile/user/README.md` 按 Q.3 解：取 D14 的写法，第 3 条用"给网关用" |
| N-1 | 合并须知（沿用） | `__main__.py` 的并集解法不变，两个基点都已验证 |

**现场。**
- 临时工作树 `mA`、`mB` 都已移除。被打断的那次留下的 `mA` 在重跑前就清掉了。
- `judge_integ/wt` 在 258074e，`judge_c12/wt` 在 8d17d09，状态都干净。
- `/dev/shm`、`/tmp` 里没有残留。
- 开发者工作树、各条分支和 integration 都没有动过；试合并的提交只存在于临时工作树里，已随工作树一起删掉。

**结果文件。**
- A：`pytest_mA.log`/`junit_mA.xml`、`pytest_mAwrong.log`；
- B：`pytest_mB.log`/`junit_mB.xml`、`pytest_mBwrong.log`、`pytest_mBprep_theirs.log`；
- 运行日志：`../judge_m_resume.log`。

**脚本**：`../judge_m_resume.sh`、`tests_mx.sh`、`resolve_main.py`、`resolve_b.py`。

## 合入前最终确认：b31ffe5 + 258074e + d9be0aa + 8eab43c（11-21）

**对象。** app-amounts 换成 d9be0aa，这是 P-1/P-2 修完的头，复核见 C12 报告的"复核（d9be0aa）"一节，结论是通过。另外两条分支不变：nodump-integ 258074e，GW-D7 8eab43c。基点仍是 b31ffe5，即 integration 的当前头，已含 D8。

**时段。** 05:05–07:42。其中 05:47–07:23 是在等重任务锁。00:30–05:00 和 11:15–12:35 两个时段都没有跑。

### S.1 结论：通过，可以按 Q-1/Q-2/N-1 合入

**合并过程。**
- 258074e、d9be0aa 都无冲突。
- 8eab43c 和上一轮一样，冲突 3 个文件。
- 解法与上一轮相同：
  - `__main__.py` 用 N-1 的并集解法；
  - `test_install_prep.py` 按 Q-1 整份保留 D8 一侧，解完和 b31ffe5 上的逐字节相同；
  - README 按 Q-2 解。
- 解完的合并提交是 9d8da47，只存在于临时工作树里。
- 全树没有残留的冲突标记。

**合并后核对。**
- Q-1：`test_pty_driver_fails_whenever` 出现 1 次，`sees_the_passphrase` 出现 0 次。
- N-1：`serve()` 里用的是 `Server((host, port), …)`，并通过 `ConnectionGuard(ctx, limits).attach(srv)` 返回。

**测试。** 22 个文件，加上 `test_backup_sensitive_crypt.py`，**816 项全过**（`junit_mB2.xml`）。
- 和上一轮 B 的 815 项（8d17d09 头）逐条比：只新增 1 项，就是 d9be0aa 的新测试；0 项消失，0 项状态变化。

**错误解法。**
- **`serve()` 原样取 GW-D7：** 1 失败、104 过。抓住它的仍是 `tests/v2/test_mobile_gateway.py::test_c12_server_error_output_has_type_only`（`pytest_mB2wrong.log`）。
- **`test_install_prep.py` 整份取 GW-D7：** 14 项全过，测试照样抓不到（`pytest_mB2prep_theirs.log`）。所以 Q-1 那两条 grep 核对仍然必须做。

**现场。**
- 临时工作树 `mB2` 已移除。
- `judge_c12/wt` 在 d9be0aa，`judge_integ/wt` 在 258074e，状态都干净。
- 开发者工作树、各条分支和 integration 都没有动过。
- `/tmp` 里有一组 `judge_dev3_*` 文件，是 11-21 05:50 由别的会话建的，不是我的脚本产生的（我的脚本里没有这个前缀），我没有碰。

**结果文件。**
- 合并：`pytest_mB2.log`/`junit_mB2.xml`、`pytest_mB2wrong.log`、`pytest_mB2prep_theirs.log`；
- 运行日志：`../judge_r_heavy.log`。

**脚本**：`../judge_r_heavy.sh`、`tests_mx.sh`、`resolve_main.py`、`resolve_b.py`。
