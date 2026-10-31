# 外部模型提供方：GLM 与 Claude（U9 接入说明 + 用法提案）

本轮**只做接入**：A1 与个人助手的默认模型不变（仍是 DeepSeek deepseek-flash）。下面第 3 节的用法都要另行预登记后才做。

## 1. 接入了什么

| | 智谱 GLM | Anthropic Claude |
|---|---|---|
| 代码 | `quantmind.line_a.harness.llm.ExternalLLM(provider="glm")` | `ExternalLLM(provider="claude")` |
| 接口 | `https://open.bigmodel.cn/api/paas/v4/chat/completions`（OpenAI 兼容，`Authorization: Bearer`） | `https://api.anthropic.com/v1/messages`（`x-api-key`，`anthropic-version: 2023-06-01`） |
| 模型 | `glm-5.3-flash`（默认）、`glm-5.3-flashx` | `claude-sonnet-5-5`（主力，默认 effort = low）、`claude-haiku-5-5`（便宜）；不默认用 Opus |
| 计费口径 | 免费资源包，按 tokens（prompt + completion，含思考） | 美元，按官方价格（见 `configs/v2/llm_budget.yaml`） |
| 依据 | docs.bigmodel.cn：OpenAI 兼容页、HTTP API 页、GLM-5.3-Flash/FlashX 页（`thinking.type` 只支持 enabled） | platform.claude.com：pricing、models overview、get-started（2026-11-01 查阅） |

- 接口与 `LLM.chat` 相同、返回 `LLMResult`；`cost_rmb` 记 0，费用在账本里：Claude 是 `cost_usd`，GLM 是 `tokens`。
- 账本与缓存：`data/line_a_v2/v2/llm_external/ledger/<UTC 日期>.jsonl`、`…/llm_cache/`（只追加，不含密钥、请求头、消息正文）。
- 限制：Claude 这一侧本轮只接入纯文本消息与工具定义；工具循环的多轮消息（tool / tool_calls）还没有转换，传进来会拒绝。
  `thinking` 参数在这两个提供方上不改变请求（Sonnet / Haiku 5.5 是自适应思考；GLM-5.3-Flash 只支持开启思考）。

## 2. 安全规则（怎么保证的）

1. **密钥**（`quantmind/v2/llm_keys.py`）：只允许 `GLM_API_KEY`、`CLAUDE_API_KEY`，**不读 `ANTHROPIC_API_KEY`**（读其他名字直接 ValueError，一次都不读）。
   只从 Windows 系统（Machine）环境变量读：WSL 里经 interop 调 `powershell.exe`，命令行里只有变量名，值只经标准输出管道回到本进程、只留在内存；
   `ExternalLLM` 只在发送那一刻调 `key_fn()`，只放进请求头；`LLMResult`、缓存、账本、异常信息都不含密钥（服务端回显密钥的错误信息会被换成 `***`）。
   读失败的错误只写变量名。
   U12：`read_machine_env` 本身也只接受白名单里的名字，且名字只能由 `[A-Z0-9_]` 组成，否则 ValueError、不调 powershell
   （名字不会被拼进 PowerShell 命令）；字符不合格的名字不回显（防止误把密钥当名字传进来时被打印）。
2. **硬预算**（`ProviderBudget` + `configs/v2/llm_budget.yaml`）：每次调用之前读账本，按最坏情况估算——输入 = 请求体的 UTF-8 字节数（token 数不会超过它）
   × 各类输入单价里最高的一档（Claude：普通输入 / 5 分钟缓存写入 / 1 小时缓存写入 / 缓存读取），输出 = max_tokens——会超限就拒绝、不发请求。
   - Claude：窗口 2026-10-31～2026-11-14（按账本 UTC 日期）内累计 ≤ 80 美元；窗口之外一律拒绝，要人工续期；价格表里没有的模型拒绝（不猜价格）。
     实际费用里缓存写入按写入价计（5 分钟 / 1 小时两档），不按普通输入价。
   - GLM：只用登记的免费资源包（glm-5.3-flash 1,500 万、glm-5.3-flashx 300 万 tokens）；没登记的模型（包括"通用推理"包对应的模型，编码未确认）拒绝。
     **每个资源包必须登记到期日 `expires_on`**（按北京时间日期，当天可用、次日起拒绝）；`null` = 未登记，调用一律拒绝，
     报错写"请在智谱后台确认资源包到期日并登记"。**目前两个包都是 `null`，GLM 调用全部会被拒绝**，要等用户确认（见第 5 节）。
   - 没配预算的真实调用一律拒绝。缓存命中与服务端明确报错的请求不计。
   - **并发**（U12）：预检与占额在同一把锁里——进程内锁 + 账本目录下 `.budget.lock` 的 `fcntl.flock`。预检通过后先在
     `ledger/reservations.jsonl` 写一条 `reserve` 行占住最坏额度，再发请求；调用成功由调用行（带同一 `reservation` 编号）结算为实际用量，
     服务端明确报错（非 200）或请求确定没有发出（读不到密钥、连接没建立、证书校验失败）写 `release` 行释放。
     结果不明的情况（读超时、连接中途断开、进程崩溃）**不释放**，一直按最坏计；人工核对账单后可以追加一条 `release` 行
     （`{"utc", "provider", "kind": "release", "model", "reservation": <编号>, "reason": "manual"}`）。
     所以两个并发调用在预算边界上最多放行一个（线程、进程两种测试都有）。调用账本必须是预算账本目录下的 `*.jsonl`，否则拒绝（花费不会被计入）。
   - **账本损坏一律拒绝**（U12）：任何一行无法解析，或 `cost_usd / tokens / worst_usd / worst_tokens` 是 NaN、无穷、负数、非数字、null，
     或 provider / kind 不认识，或 Claude 计费行的 utc 日期无法解析，都拒绝调用（硬预算 fail-closed），需人工核对账本。
     真实路径里算不出价的调用（例如价格表缺某一档）会在账本写 NaN，之后的调用因此被拒绝，而不是把它当 0。
   - `transport` 参数只用于离线测试替身（不查预算、不读密钥），不能用来接代理或真实网络。
   - 局限：预算是按官方价格的**估算**，不是账单；资源包的余量与有效期以智谱后台为准（我们只数自己账本里的用量）。
3. **只发公开材料**：两个提供方都先过 `harness.llm.assert_public`（与 DeepSeek 同一套私密标记），命中就拒绝、不发请求。
4. **证书**：始终校验；校验失败（校园网解密 HTTPS）抛 `TLSInterceptionError`，密钥没有发出，不重试。
5. **DeepSeek 不受影响**：`LLM` 类一字未改，`tests/v2/test_llm_providers.py::test_deepseek_path_byte_identical` 逐字节比对请求体、结果、账本、缓存。

测试：`tests/v2/test_llm_providers.py`（U9 24 条 + U12 41 条，共 65 条，全部离线：假密钥注入后在账本、缓存、日志、标准输出里 0 命中；预算拒绝时 0 次请求；
私密标记拒绝；U5 金丝雀假持仓库跑一次助手，把助手实际要发的消息交给两个提供方，出站载荷 0 个标记；
U12：两个线程 / 两个进程在预算边界同时调用最多放行一个，占额的结算与释放规则，14 类损坏账本行拒绝，`read_machine_env` 名字校验，
资源包到期日未登记 / 过期 / 格式错拒绝，缓存写入计价，GLM 恰好用满的边界）。

## 3. 真实冒烟（2026-11-01 北京时间，各 1 次，问题："贵州茅台 2025 年报营收是多少？"）

| 提供方 | 返回模型 | 用量 | 费用 | 预检（最坏） |
|---|---|---|---|---|
| GLM | `glm-5.3-flash` | prompt 53、completion 226（其中思考 177），合计 279 tokens | 免费包 279 tokens | 2,346 tokens |
| Claude | `claude-sonnet-5-5` | input 72、output 138（思考 0），service_tier standard、inference_geo global | **0.001524 美元** | 0.010842 美元 |

两者都回答"不确定 / 无法确认 2025 年报营收"，没有编造数字（Claude 另给了"2024 年营业总收入约 1741 亿元"，未核实）。
冒烟后核对：账本 + 缓存里两把密钥出现 0 次。除这两次之外没有做任何真实调用。
（表中"预检（最坏）"是 U9 时的公式；U12 起 Claude 输入按最高一档单价估算，同一请求的最坏会更高。U12 没有做任何真实调用。）

## 4. 用法提案（未做，需单独预登记）

1. **GLM 做 A1 数字声明的交叉核对**：对 F7 通过的数字声明，让 glm-5.3-flash 只看同一份证据记录，回答"这句话里的主体 / 科目 / 期间 / 单位 / 口径与这条记录是否一致"。
   作为 U1 绑定校验的第二意见（只报警，不直接删除）；评估：在 U1 的扰动集上测两者合并后的检出率与误拒率，预算按 tokens 记在免费包内
   （每条约 1–2 千 tokens，1,500 万 tokens 约够 7,000–15,000 条）。
2. **Claude 当评估参照组**：在 T-054 留出集上跑 claude-haiku-5-5（便宜）或 claude-sonnet-5-5 作 A1 的参照臂，比较召回与有问题声明比例；
   按 80 美元上限先做费用预估（例如 40 个案例 × 每案约 2 万输入 + 4 千输出 tokens：Sonnet ≈ 40 × 0.08 = 3.2 美元，Haiku ≈ 0.16 美元），预登记后再跑。
3. 两项都要先把 Claude 工具循环的消息转换补上（本轮没做），并在预登记里写清楚：只发公开材料、预算上限、样本与合格线。

## 5. 需要用户确认的两件事（GLM 资源包，确认前 GLM 调用一律拒绝）

Judge P6.4-U9 N3：官方价格页上 `glm-5.3-flash` 是付费模型，"免费"来自账户里的资源包，代理不能登录智谱后台核对。请在智谱后台（资源包 / 费用页面）确认：

1. **资源包的到期日**：把两个包各自的到期日登记到 `configs/v2/llm_budget.yaml` 的 `glm.packs.<模型>.expires_on`（写 `YYYY-MM-DD`，按北京时间；
   如果后台显示的到期时刻不是当天 23:59，登记前一天更稳妥），改完同时改 `version`。
2. **资源包是否覆盖 `glm-5.3-flash` 和 `glm-5.3-flashx`**：资源包的适用模型列表里要有这两个模型编码。不覆盖的那个，请把它从 `packs` 里删掉
   （删掉后该模型的调用会因"没有登记免费资源包"被拒绝），否则会按付费计费而本地预算不知道。

登记之前：`expires_on: null` 视为未登记，所有 GLM 调用都会被拒绝（报错"请在智谱后台确认资源包到期日并登记"）。Claude 不受影响。
