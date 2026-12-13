# C17 预登记：助手“问证据”（网关 `POST /m/v1/assistant/ask`）

- 日期：2026-12-14。分支 `v2/c17`，接在 `v2/c16` 的末端 `47e2ed16` 后面。**本文件在写任何 C17 代码之前单独提交**，之后只在文末追加，不改前文。
- 依据：《QuantMind 手机 App C13–C17 开发规格与主控裁定 20261212》的“总原则”“C17”两节和文末“主控裁定”（联网的事归 C18）。
- 合同和包边界这一侧另在 `D1_decision_ledger.md` 写“事后改动 34”（同一个提交，只增不改）。账本的 schema 不改：C17 不往账本写任何事件。
- 范围：只做规格写明的最小版本。规格里没有写的，列在第 8 节“后续项”。
- 写本文件之前看过的：`quantmind/v2/mobile_gw/app.py`（路由表、`_handle` 的顺序、`_body`、审计行）、`__main__.py` 的 `config_from_env`；
  `quantmind/v2/assistant/engine.py`（`ask`、`AskDeps`、`SYSTEM`、`_task`、预算占额）、`privacy.py` 的 `screen_question`、`answer.py` 的 `compose` 输出、`api/assistant.py`（桌面接口的错误映射）；
  `tests/v2/test_mobile_amounts.py` 的路由集合断言、`tests/v2/test_assistant_engine.py` 和 `conftest.py` 的替身模型。**没有打开任何真实数据**：持仓库、账本、助手的 `data/line_a_v2/v2/assistant/` 都没读。

## 1. 网关路由

- `POST /m/v1/assistant/ask`，路由名 `assistant/ask`，挂在现有 `Gateway.routes` 里，走现有的顺序：门禁头 → 路由白名单 → 设备签名 → 限速（写请求那一档，每设备每分钟 10 次）→ 权限 → 处理。TLS 1.3 照旧由 `transport.py` 终止，不改。
- 权限：**只给站长**（`owner`）。成员的预算是规格写明的后续项，这一版成员一律 403。
- 不进网关的写锁：写锁只为串行化账本写入，这条路由不碰账本，一次提问最长要等模型几分钟，不能挡住确认动作。
- 请求体只认四个键：`question`（1–500 字的字符串）、`code`（`^[0-9]{6}\.(SH|SZ|BJ)$`）、`date`（合法的 `YYYY-MM-DD`）、`client`（可选，同现有 `CLIENT_RE`）。**多一个键就 422 `fields`**：持仓、账户、金额一类字段根本进不来。格式不对 422 `bad_input`。
- 网关没有配助手（缺省）时 503 `assistant_off`。只在环境变量 `QM_MOBILE_ASSISTANT=1` 时才接上真实引擎。

## 2. 处理顺序

1. **隐私**：先在网关里调用 `assistant.privacy.screen_question(问题, [], is_ticker=只认本次请求的那个 6 位代码)`。有拒绝原因就 422 `privacy`，**引擎和模型都不碰**。
2. **引擎**：调用现有的 `assistant.engine.ask(问题, deps, tickers=[code], as_of=date, include_holdings=False)`：
   - `deps.store_fn = None`：**不打开本机持仓库**。引擎里的隐私检查再做一次（同一个函数，账户名和持仓数值都是空的）；`local_sections` 永远是空的。
   - 工具只有 `assistant.tools.build_tools` 现有的公开数据工具（九个：`financials`、`forecasts`、`audit_pledge`、`announcements`、`event_chains`、`risk_card`、`market_snapshot`、`pillar_scores`、`market_regime`），引擎本来就不给模型任何持仓工具。
   - 模型调用照旧只走 `harness.llm.LLM`：密钥在运行时由它读，不打印；证书照旧校验；发送前照旧再做私密标记检查。
3. **预算**：沿用引擎现有的每日预算和占额（`budget_status`、`.reserve`），与桌面助手共用同一个日上限，不另开一份。
4. **系统提示**：在引擎现有 `SYSTEM` 后面追加一条（只对网关这条路由，桌面不变）：
   “7. 用户问该不该买、该不该卖、能不能买、要不要卖时，不回答该不该，改为分两部分列出：有哪些支持的证据、有哪些反方证据，每条都引用证据编号。”
   引擎为此加一个可选参数：`AskDeps.extra["system_extra"]`，缺省为空，桌面接口的行为一个字节都不变。

## 3. 返回（`data`，格式 `as-1`）

- `state`：`answered`（答了）、`abstain`（弃答）、`budget`（本次提问中途到了单次上限）、`unreachable`（证书校验失败等网络问题）、`privacy`（发送前的私密标记检查拦下）、`failed`（别的循环错误，例如步数用完）。
- `answer`：答案正文（引擎 F7 校验之后的）。
- `claims`：每条数字声明 `{text, badge, evidence_ids}`。徽章三种：`已核实`（引擎通过的声明）、`与证据不符`（引擎删掉的声明）、`已删除`（引擎删掉的答案句子，没有证据编号）。
- `removed_count` 和 `removed`：被删掉的句子数和清单（就是徽章为 `已删除` 的那几条的原文）。
- `tools_used`：用到的工具名；`evidence_ids`：所有声明引用过的证据编号，去重后排序。
- `withheld`：引擎 `evidence_versions.withheld` 的证据编号（as_of 当时还没有生效版本、被扣留的证据）。非空时手机显示“证据被扣留”。
- `budget`：**只给比例，不给钱数**：`this_ask_share`（本次估算费用 ÷ 日上限）、`remaining_share`（今日剩余 ÷ 日上限），各保留 3 位小数。元数只留在引擎自己的本机账本里。这样“本次费用和今日剩余预算”都有，而回答里没有任何钱数。
- `sent`：实际发出的请求，供用户核对：`system`（完整系统提示，含第 2 节追加的那条）、`user`（引擎 `_task` 拼出的那段，含 as_of、允许的代码和问题原文）、`tools`（提供给模型的工具名）。
- `code`、`as_of`（引擎实际用的交易日）、`disclaimer`（引擎原文）。
- 不转发引擎结果里的 `local_sections`、`cost_rmb`、`budget` 原值、`model`、`latency_s`、`request_id`。

拒绝（都不调用模型，或在调用之前就停了）：422 `privacy`（第 2 节第 1 步）；429 `budget`（日预算用完）；422 `bad_input`（代码不在代码表、日期晚于今天等，原因原文照给）；503 `unreachable`（没有配置模型密钥）；502 `unreachable`（网络错误）。

## 4. 日志

- 审计行照旧只有时刻、设备、用户、路由名、方法、状态码、字节数。**不记请求体和回答**。
- 引擎自己的 `asks.jsonl` 照旧只记问题的哈希，LLM 账本照旧不含消息内容。网关状态目录里不写任何新文件。

## 5. 不改的东西

- 冻结文件（T-030 builders、`nav_engine`、`wf_costs`、`sim_account`）不碰；`mobile_export` 不碰，**导出包白名单不动**。
- 账本、`views`、`user_action` 一个字节都不改。
- `transport.py`、TLS、签名的写法不改。

## 6. 手机（`D:\qm_mobile_design\mobile`，`v2/app-design-r2`）

- 个股详情底部加“问证据”入口，进入问证据页，自动带上当前代码和日期。
- 回答页按第 3 节各字段显示：正文、每条声明的徽章、删掉的句子数和清单、工具和证据编号、本次费用和今日剩余（比例）、“实际发出的请求”（可展开）。
- 状态照方案 5.10 的表：弃答、预算用完、隐私拦下、模型不可达、证据被扣留。
- 历史记录只存本机，在“我”标签里能看。
- **这一版只做示例模式**（合成数据，页面标“示例”）。联网要改 S1、S2 冻结的 `session.ts`、`recorder`、`src/net/`，归 C18；这几个文件和 sensitive 那一行这次一律不动。
- 回答页的固定文字里不出现钱数；手机端的禁用字照旧不用（`npm run check:words`）。

## 7. 测试计划（全部用替身模型，不联网，不需要真实密钥）

`tests/v2/test_c17_assistant.py`：
1. 权限：站长 200；成员 403；没签名 401；没配助手 503 `assistant_off`。
2. 请求体：多一个键（例如 `holdings`）422 `fields`；代码、日期、问题长度不对 422 `bad_input`；这些情况下替身引擎一次都没被调用。
3. 隐私：问题里有第一人称加数字、有“股数”样式 → 422 `privacy`，替身引擎没被调用。
4. 正常回答的整形：徽章三种、删掉的句子数和清单、证据编号去重排序、工具名、`withheld`、预算只有比例、没有 `cost_rmb` 之类的原值键。
5. 引擎的拒绝和错误：日预算用完 → 429 `budget`；没有密钥 → 503 `unreachable`；网络错误 → 502；输入不合格 → 422 `bad_input`。
6. 日志：审计行里有 `assistant/ask`，没有问题原文、没有回答原文；状态目录里也没有。
7. 端到端（真实引擎加脚本化的假模型）：`sent.system` 和 `sent.user` 与假模型实际收到的系统消息、用户消息逐字相同；系统提示里有第 2 节追加的那条；提供给模型的工具正好是第 2 节那九个；替身持仓库的打开函数一次都没被调用；假模型收到的全部内容里没有金丝雀（合成的账户名、股数）。
8. 桌面不受影响：不给 `system_extra` 时，引擎发出的系统提示与改动前的 `SYSTEM` 逐字相同。
9. 写锁：提问进行中，同一网关的写锁没有被这条路由占住。
10. 既有的 `tests/v2/test_mobile_amounts.py` 路由集合加上 `assistant/ask`（它的正则只认 `me/`、`owner/`、`sync/`、`pair` 开头的名字，要把 `assistant/` 也认进来）。

### 变异清单（至少 5 个，逐个改坏、确认有测试失败、再恢复）

- M1：去掉网关里的隐私检查。
- M2：把 `store_fn` 接成真的持仓库打开函数（不再是 `None`）。
- M3：路由权限从 `owner` 改成 `me`（成员也能问）。
- M4：预算原样转发元数（`cost_rmb`）。
- M5：不追加系统提示那一条。
- M6：被删掉的声明也标“已核实”。
- M7：请求体允许多余的键。

## 8. 后续项（这次不做）

- 附上本机持仓段落、成员预算（规格写明的后续项）。
- 手机联网（C18）：问证据页接网关、超时和重试；网关这一侧一次提问可能要几分钟，C18 要定手机的等待时长。
- 真实 DeepSeek 冒烟：和 D3 的 R9 一起，等用户切到非校园网以后跑。
- 历史记录跨设备同步：不做，只存本机。

## 9. 需要主控裁定的

- 预算只给比例不给元数（第 3 节）：规格写“本次费用和今日剩余预算”，这里按“金额不出现在任何地方”的硬规矩用比例表达。要显示元数另立后续项。
- 成员一律 403（第 1 节）。

## 事后改动

### 事后改动 1（2026-12-14，全量回归 `c17-full` 发现的三条网关旧测试失败）

1. **公开代码表加载移入 `assistant/engine.py` 的 `public_deps`**：`mobile_gw/ask.py` 原先在 `_real_deps` 中导入 `quantmind.v2.holdings.refdata.load_refdata`，触发 `test_c5_no_forwarding_whitelist_only_and_nothing_read_from_disk` 禁止 `mobile_gw/*.py` 导入 `holdings` 与 `assistant` 的静态守卫。改为在 `quantmind/v2/assistant/engine.py` 新增 `public_deps(system_extra="")`（只加载配置和公开代码表，`store_fn` 恒为 `None`），`mobile_gw/` 目录下零 `holdings` 导入；`test_c5` 对其他 `mobile_gw/*.py` 保持原有全部禁止项不变，仅允许 `ask.py` 在函数体内懒加载 `quantmind.v2.assistant`（仍禁止 `ask.py` 顶层导入 `assistant` 以及任何 `holdings` 或 HTTP 客户端模块）。
2. **`app.py` 异常代号兜底与 `mobile_gateway.md` 2.1 节代号表补齐**：`app.py` 捕获 `AskFailed` 时改为 `raise RejectError(e.status, e.reason, e.code or "unreachable") from None`，与 `RefusedError` 写法一致，满足 `test_b6_every_reject_in_the_gateway_source_names_a_code` 的静态枚举；在 `docs/v2/mobile_gateway.md` 第 2.1 节代号表补充 C17 新增的 5 个代号（`bad_input`、`privacy`、`budget`、`assistant_off`、`unreachable`），并在 `test_b6_the_code_table_in_the_gateway_notes_covers_every_code` 中一并核对 `ask.py` 里的 `AskFailed` 代号。

### 事后改动 2（2026-12-14，Judge C13–C17 P3-9 / P3-11 / P3-12）

1. `ask.shape` 的顶层 `evidence_ids` 仅汇总徽章为 `已核实`（`BADGE_OK`）声明的证据编号，不再把 `与证据不符`（`BADGE_BAD`）中被 F7 否定或可能编造的证据编号混入顶层列表。
2. `ask.bad_input` 的代码格式提示改用通用表述“代码要写成 6 位数字加 .SH/.SZ/.BJ”，不出现具体知名股票代码；`docs/v2/mobile_gateway.md` 第 1、2 节路由与说明同步补全 `POST /m/v1/assistant/ask`。
3. `tests/v2/test_c17_assistant.py` 补测“第一人称 + 非当前请求的 6 位数触发 422 `privacy`”（杀掉 Judge 变异 J17-1）及顶层 `evidence_ids` 过滤伪造编号。

### 事后改动 3（2026-12-14，C13–C17 质量与健壮性升级）

1. `ask.bad_input` 增加控制字符 / 行分隔符拒绝（`\x00`、`\u2028`、`\u2029`，与网关 BL-6 一致），并限制原始字符串长度不超过 `MAX_QUESTION * 2`，防止超长空白填充绕过 `strip()` 长度校验。
2. `ask.shape` 增加防御性清洗：忽略 `claims`/`removed` 中的非字典异常项、剔除空白证据编号，并对 `disclaimer` 追加 `find_violation` 检查（命中则置 `None`），确保任何意外金额样式文本不透出。
