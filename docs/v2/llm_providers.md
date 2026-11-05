# 外部模型提供方：GLM 与 Claude（U9 接入说明 + 用法提案；U12 预算加固；U16 工具循环与 T-054 参照臂批跑）

A1 与个人助手的默认模型不变（仍是 DeepSeek deepseek-flash）。U16 起两个提供方作为 T-054 的 A1 参照臂在留出集 8 上批跑（第 6 节，已在 qm-t035 T-054.md 预登记）。

## 1. 接入了什么

| | 智谱 GLM | Anthropic Claude |
|---|---|---|
| 代码 | `quantmind.line_a.harness.llm.ExternalLLM(provider="glm")` | `ExternalLLM(provider="claude")` |
| 接口 | `https://open.bigmodel.cn/api/paas/v4/chat/completions`（OpenAI 兼容，`Authorization: Bearer`） | `https://api.anthropic.com/v1/messages`（`x-api-key`，`anthropic-version: 2023-06-01`） |
| 模型 | `glm-5.3-flash`（默认）、`glm-5.3-flashx` | `claude-sonnet-5-5`（主力）、`claude-haiku-5-5`（便宜）；不默认用 Opus。effort 由调用方显式给出（U16 的 RC 用 high），按第 7 节的映射表 |
| 计费口径 | 免费资源包，按 tokens（prompt + completion，含思考） | 美元，按官方价格（见 `configs/v2/llm_budget.yaml`） |
| 依据 | docs.bigmodel.cn：OpenAI 兼容页、HTTP API 页、GLM-5.3-Flash/FlashX 页（`thinking.type` 只支持 enabled） | platform.claude.com：pricing、models overview、get-started（2026-11-01 查阅） |

- 接口与 `LLM.chat` 相同、返回 `LLMResult`；`cost_rmb` 记 0，费用在账本里：Claude 是 `cost_usd`，GLM 是 `tokens`。
- 账本与缓存：`data/line_a_v2/v2/llm_external/ledger/<UTC 日期>.jsonl`、`…/llm_cache/`（只追加，不含密钥、请求头、消息正文）。
- **工具循环**（U16）：上层（`harness.loop.run_role`）始终用 OpenAI 形式的消息（assistant.tool_calls + role=tool）。
  - GLM：原样发送，只去掉非标准字段（`reasoning_content` 等）；
  - Claude：转换成 Messages API 的 `tool_use` / `tool_result` 内容块。连续同角色的消息合并，`tool_result` 排在文字之前；
    带工具调用的 assistant 回合原样带回服务端的内容块（含 thinking 块与签名）；空的 assistant 消息不发送；
    `stop_reason` 映射成 stop / length / tool_calls。纯文本消息的请求体与 U9 相同。
  - 工具结果同样要过 `assert_public`，有私密标记就不发下一轮。
- `thinking` 参数在这两个提供方上不改变请求（Sonnet / Haiku 5.5 是自适应思考，强度用 `effort`；GLM-5.3-Flash 只支持开启思考）。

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
     报错写"请在智谱后台确认资源包到期日并登记"。**两个包都已登记 2026-11-29**（用户 11-01 提供，U16；yaml v3），11-30 起拒绝。
   - 没配预算的真实调用一律拒绝。缓存命中与服务端明确报错的请求不计。
   - **并发**（U12）：预检与占额在同一把锁里——进程内锁 + 账本目录下 `.budget.lock` 的 `fcntl.flock`。预检通过后先在
     `ledger/reservations.jsonl` 写一条 `reserve` 行占住最坏额度，再发请求；调用成功由调用行（带同一 `reservation` 编号）结算为实际用量，
     服务端明确报错（非 200）或请求确定没有发出（读不到密钥、连接没建立、TCP 连接超时、证书校验失败）写 `release` 行释放。
     不依赖账本的检查（Claude 窗口与价格表、GLM 资源包登记与到期）在锁外先做，被拒时不在账本目录里建锁文件（U12 Judge N5）。
     结果不明的情况（读超时、连接中途断开、进程崩溃）**不释放**，一直按最坏计；人工核对账单后可以追加一条 `release` 行
     （`{"utc", "provider", "kind": "release", "model", "reservation": <编号>, "reason": "manual"}`）。
     所以并发调用在预算边界上最多放行一个。测试：3 个线程 × 20 轮、3 个进程 × 10 轮，余量 = 最坏 + 半次实际，
     结果不依赖时间交错；"reserve 行写在锁外"这一变异（U12 Judge M10）能抓到。调用账本必须是预算账本目录下的 `*.jsonl`，否则拒绝（花费不会被计入）。
   - **账本损坏一律拒绝**（U12）：任何一行无法解析，或 `cost_usd / tokens / worst_usd / worst_tokens` 是 NaN、无穷、负数、非数字、null，
     或 provider / kind 不认识，或 utc 日期无法解析，或缺必需字段（reserve 行缺编号或最坏额度、release 行缺编号、Claude 调用行缺 cost_usd、
     GLM 调用行缺 tokens），都拒绝调用（硬预算 fail-closed），需人工核对账本。这些检查对所有行做，不论属于哪个提供方（U12 Judge N2）。
     真实路径里算不出价的调用（例如价格表缺某一档）会在账本写 NaN，之后的调用因此被拒绝，而不是把它当 0。
   - `transport` 参数只用于离线测试替身（不查预算、不读密钥），不能用来接代理或真实网络。
   - 局限：预算是按官方价格的**估算**，不是账单；资源包的余量与有效期以智谱后台为准（我们只数自己账本里的用量）。
3. **只发公开材料**：两个提供方都先过 `harness.llm.assert_public`（与 DeepSeek 同一套私密标记），命中就拒绝、不发请求。
4. **证书**：始终校验；校验失败（校园网解密 HTTPS）抛 `TLSInterceptionError`，密钥没有发出，不重试。
5. **DeepSeek 不受影响**：`LLM` 类一字未改，`tests/v2/test_llm_providers.py::test_deepseek_path_byte_identical` 逐字节比对请求体、结果、账本、缓存。

测试：`tests/v2/test_llm_providers.py`（U9 24 条 + U12 41 条 + U16 / U12 跟进 25 条，共 90 条）与 `tests/v2/test_t054_ext.py`（批跑），全部离线：假密钥注入后在账本、缓存、日志、标准输出里 0 命中；预算拒绝时 0 次请求；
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

## 5. 需要用户确认的两件事（GLM 资源包）

Judge P6.4-U9 N3：官方价格页上 `glm-5.3-flash` 是付费模型，"免费"来自账户里的资源包，代理不能登录智谱后台核对。请在智谱后台（资源包 / 费用页面）确认：

用户 11-01 已在后台核对，两件事都成立：

1. **资源包的到期日**：✔ 两个包都在 **2026-11-29 11:11:04**（北京时间）到期，已登记 `expires_on: 2026-11-29`（`configs/v2/llm_budget.yaml` v3）。
   - 代码按日期比较，11-29 当天全天放行，**不拦 11:11 以后的调用**。
   - 所以批跑的 GLM 截止时间定在 **11-28 00:00**（北京时间），早于 11-29 11:11，不会在到期之后发请求。
   - 其他用法如果要在 11-29 当天调用 GLM，必须自己在 11:11 之前停。
2. **资源包是否覆盖 `glm-5.3-flash` 和 `glm-5.3-flashx`**：✔ 覆盖。
   - Flash 包余量 14,952,612，正好少了本地账本记的 47,388 tokens（冒烟 279 + 试跑 47,109）。
   - FlashX 包写明"适用于 glm-5.3-flashx"，余量 3,000,000，未动。
   - Claude 控制台本月支出 US$0.14，与账本的 0.145116 美元一致。

`expires_on: null` 视为未登记，调用一律拒绝（报错"请在智谱后台确认资源包到期日并登记"）。

## 6. T-054 参照臂批跑（U16）

- 预登记：qm-t035 `docs/work/tasks/T-054.md` 的"RC / RG 参照臂预登记"（07eab7b），先于任何留出集 8 结果。
- 臂：RC = `claude-sonnet-5-5`（effort high）、RG = `glm-5.3-flash`、RGX = `glm-5.3-flashx`（只作描述）。
  都是 A1 单次调用、与 R 同一条路径，`pit_versions = True`。
- 留出集 8：种子 20261115，30 个新时点 × 40 = 1,200 个案例，固定顺序；产物在 `data/line_a_v2/v2/u16_t054/`。
- 节奏与上限：

| 臂 | 软上限 | 截止 | 硬上限 |
|---|---|---|---|
| RC | 75 美元 | 11-13 | 80 美元，窗口到 11-14 |
| RG | 1,485 万 tokens | 11-28 00:00 | 1,500 万，11-29 11:11 到期 |
| RGX | 297 万 tokens | 11-28 00:00 | 300 万，11-29 11:11 到期 |

- **RC 的案例数上限 1,020**（含试跑的 2 案）：这是预登记写的 RC 区间上界。试跑实测每案约 0.072 美元，只按预算会跑到约 1,040 案，
  超出预登记范围，所以写死上限（约 73.4 美元，主控 11-01 决定，预登记不改）。RG / RGX 只由预算决定。
- 每跑完一案就记账；超限、到案例数上限、连续 3 案出错或到截止，该臂立即停。
- 启动：`bash scripts/v2/t054_ext_batch.sh pilot`（RC、RG 各前 2 案）→ 主控确认费用 →
  `bash scripts/v2/t054_ext_batch.sh full RC,RG,RGX "<确认说明>"`。
  - 脚本按自己所在的仓库定位代码，在 qmv2-integration 或 qmv2-gamma 下都能跑。
  - 用 transient systemd 用户单元 `qm-u16-t054ext`，不装 cron。
  - `status`：只读，显示单元状态、各臂完成数、出错数、费用 / tokens 和停止原因，**不显示任何指标**。每日健康检查 `scripts/v2/v2_health.sh` 里也有这一项。
  - 断点续跑：已完成的案例跳过，节奏起点存在 `pacing.json`。
- **停止**（U16 Judge N3）：
  - `stop`：写 `u16_t054/STOP`，当前这一案跑完后退出，不留按最坏计的占额。
  - `stop-now`：先写 `u16_t054/STOP`，再 `systemctl stop`。发 SIGTERM，同样等当前这一案跑完，单元最多等 40 分钟。
    **不要裸 `systemctl stop`**：SIGTERM 的停止原因和 Windows 关机相同，没有 STOP 时后台值班只能靠开机记录判断，详见 `docs/v2/watchdog.md`。
  - 再次 `full` 启动时会删掉旧的 STOP 文件。直接调 `t054_ext.py` 时如果 STOP 还在，会拒绝启动。
- 试跑每臂最多 5 案；超过 5 案要带 approval（U16 Judge N2）。
- 逐案日志行只打印费用、tokens 和耗时，不打印指标。逐案记录另存 `evidence_sha256`（两臂证据相同才配对）。
  `runs_manifest.jsonl` 记代码版本（git commit 加文件 sha256）。
- 真实调用前代码检查 U12 已 completed。每案运行前按 manifest 的 sha256 核对 lake_pit 仍是 10-22 快照，不是就全部停。
- 200 但没有完整用量（或返回体不是 JSON）时，这次调用按占额的最坏值结算，不按 0（U16 Judge N1），账本 meta 里标 `usage_missing`。

### 人工释放占额（结果不明的调用）
读超时、连接中途断开、进程被杀（kill -9、断电）时，那次调用的 reserve 行不会结算，会一直按最坏值计（Claude 约 0.43 美元，GLM 约 6 万 tokens），预算里能用的余量会因此变少。确认没有多扣之后，可以人工释放：

1. 停掉批跑（`stop`），等单元结束（`status` 显示 inactive）。确认没有别的进程在写账本目录。
2. 列出还没结算的占额（只读）：
   ```
   cd /home/lenovo/projects/qmv2-integration && PYTHONPATH=. python -c "
   import yaml; from quantmind.line_a.harness.llm import ProviderBudget
   g = ProviderBudget(yaml.safe_load(open('configs/v2/llm_budget.yaml')))
   for p in ('claude', 'glm'):
       for r in g._entries(p)[1]: print(p, r['utc'], r['model'], r['reservation'], r.get('worst_usd', r.get('worst_tokens')))"
   ```
3. 逐条核对账单（Claude 控制台的用量明细、智谱后台的资源包余量）：
   - 看那个时刻有没有对应的计费；
   - 有计费的：**不要释放**，最坏值本来就不少于实际；
   - 能确认没有计费的：才释放。
4. 释放：往 `ledger/reservations.jsonl` 追加一行，**只追加，不改不删**，provider、model、reservation 与 reserve 行相同：
   `{"utc": "<当前 UTC 时间>", "provider": "...", "kind": "release", "model": "...", "reservation": "<编号>", "reason": "manual: <核对依据>"}`
   - 追加前后用第 2 步的命令复核；
   - 账本里任何一行写坏，所有调用都会被拒绝（fail-closed），写坏了就改正那一行。
5. 重新 `full` 启动；断点续跑会跳过已完成的案例。

## 7. U19 agent 工程加固（依据 `docs/v2/proposals/agent_design_gap_20261101.md`）

### G0 独立的 Claude 预算桶（20 美元）
- `configs/v2/llm_budget.yaml` v4 新增桶 `claude_agent_eval`：
  - 上限 20 美元，窗口 2026-11-01～11-30；
  - 自己的账本和缓存目录：`data/line_a_v2/v2/llm_external_agent_eval/{ledger,llm_cache}`；
  - 价格表共用 `claude.models`。
- 调用时显式指定桶：`ProviderBudget(cfg, bucket="claude_agent_eval")`，ExternalLLM 的 `ledger` 要放在这个桶的账本目录下。
- 全局约束 `claude_global`：所有 Claude 桶合计 ≤ 100 美元（同一个组织余额，12-01 重置）。
  - 非默认桶每次预检时，同时读所有桶的账本（读别的桶时拿那个桶的锁）检查合计。
  - 默认桶 `claude`（U16 的 80 美元）只查自己。两个桶各自不超上限时，合计不会超过 80 + 20 = 100。
  - 所以 U16 的**预算口径**不变：它的账本目录、上限、窗口和读数都和改动前一样。核对过：在批跑运行中，用改动前后两版代码读真实账本，`claude_spent`、两个 GLM 包的已用和 `t054_ext status` 三轮都完全相同。
    **不等于 U16 完全不受影响**：逐案的错误分类变了，见本节最后的"U19 对 U16 批跑的影响"。
- 新桶只用于 Claude，GLM 调用会被拒绝；缓存已命中时不拒绝（0 发送、0 花费）。新桶的账本目录不能和默认桶相同。
- `ProviderBudget` 构造时校验本桶和 `claude_global` 的 `cap_usd`：NaN、无穷、负数、非数字一律报 `BudgetExceededError`（默认桶也校验 `claude_global`，配置写坏时一起拒绝）。
- **缓存命中不查窗口和资源包**（与 yaml 开头"缓存命中不计"一致）：
  - 命中：不发送、不占额、不读密钥，账本记一行 `cached: true`、费用 0。窗口过了、资源包到期了，离线回放照样能用；
  - 未命中：`reserve` 先查窗口 / 价格表 / 资源包，再在锁里读账本、检查、占额，任何一步拒绝都是 0 次发送。发送路径上的检查一项也没有少；
  - 档位表达不了时（strict，或型号没有登记）算不出请求体，没有缓存可查，这时窗口 / 价格表的拒绝仍然先于档位报错。
  - U19 刚合并时（2026ff1）这里写反了：检查放在读缓存之前，窗口外的命中也被拒。Judge P6.5-U19 B2 后改成上面这样。

### G3 effort 映射表（厂商 × 型号）
- 统一用这套档位：none / low / medium / high / xhigh / max，其中 none 表示不思考。
  映射表是 `harness.llm.EFFORT_TABLE`，入口是 `resolve_effort(provider, model, requested, policy)`。

| 厂商 / 型号 | 支持的档位 | 请求体 |
|---|---|---|
| DeepSeek（全部型号） | none / low / high / max | `thinking.type` + `reasoning_effort`（与原来逐字节相同） |
| 本机 llama-server | none / on | `chat_template_kwargs.enable_thinking` |
| claude-sonnet-5-5、claude-haiku-5-5 | low / medium / high / xhigh / max，另有"服务端默认" | `output_config.effort`；服务端默认时不带这个字段 |
| glm-5.3-flash / flashx | on | 不带字段（思考只能开） |

- 表达不了的档位：
  - `effort_policy = "strict"`：抛 `UnsupportedEffort`，请求不发出；
  - `"degrade"`（默认）：就近降级，写 warning 日志（logger `quantmind.harness.effort`），并在账本里记 `{requested, applied, degraded, reason}`。
- 原来三处悄悄降级的处理：
  - 本机把 low / high / max 压成"开"：现在降级会记进日志和账本；
  - ExternalLLM 忽略 thinking：现在显式的 `effort` 字段优先（U16 的 RC 不变），没有显式 effort 时用角色的 thinking。
    Claude 的 none 关不掉思考，降级为服务端默认（Sonnet 5.5 默认 high，Haiku 5.5 默认 medium）；
  - GLM 丢掉 effort：现在降级为 on，记进账本。
- 型号或档位没有登记：任何策略下都报错。
- yaml 里没人读的 `default_effort: low` 已删掉。

### G4 可观测性
- 账本：
  - 外部提供方每行记 `effort`；
  - 两种账本在模型要调工具时都记 `tool_names`。没有工具调用时不加这个字段，所以 DeepSeek 的账本行与原来相同；
  - 工具循环每轮的 meta 记 `effort`（角色的 thinking，none 表示关）；
  - 本机后端降级时，meta 里记降级记录。
- RunRecord.steps 里，每次工具调用都记 `elapsed_s` 和 `is_error`。
  `elapsed_s` 每次运行都不一样，所以带工具调用的角色，run 文件不再能逐字节复现，比较时要去掉这个字段。A1 单次调用没有工具调用，不受影响。
- 审核类：A6 的调用在 meta 里标 `bucket: "review"`；`run_case` 的结果另列 `cost_rmb_review` / `cost_rmb_upstream`，`cost_rmb` 仍是合计。
- 助手的 asks.jsonl：`removed_by_status`（按原因的删除分布）、`stop_reason`、`steps`、`effort`、`n_tool_errors`、`tool_contract`。

### G5 停止原因与错误类型
- `RunRecord.stop_reason` 有六种取值：

| 取值 | 含义 | 对应的 status |
|---|---|---|
| final | 正常结束 | ok |
| model_abstain | 模型自己弃答 | ok |
| invalid_output | 输出两次都不合格 | abstain |
| max_steps | 步数用完 | abstain |
| wall_clock | 墙钟超时 | budget |
| context_overflow | 上下文超长 | budget |

  `status` 保持原值，向后兼容。助手的响应里也带 `stop_reason`。
- 服务端非 200 的错误归一化成 `ProviderError`，子类有 `ContextTooLong` 和 `RateLimited`；都继承 RuntimeError，报错文字不变。
  - 判超长只看 400 / 413 / 422 上的超长报错；
  - 循环按类型捕获，**不再在异常文字里找 "context"**。这个改动两个方向都改变了分类，U16 上的对照见本节最后的表：
    - 从"弃答"移到"出错"：500 "context deadline exceeded" 现在会照常抛出，不再被当成预算用完吞掉；
    - 从"出错"移到"弃答"：Claude 的 "prompt is too long"、GLM 的中文超长报错，原来抛异常，现在记 `budget`；
    - 判断比原来窄的地方：400 上的 `context_length_exceeded`、`context limit reached` 原来记 `budget`，现在抛 `ProviderError`（模式里没有这两个词）。本项目真实见过的 llama-server 文案（"exceeds the available context size"）能正确识别，目前是理论风险。
  - 异常类型名变了：`run_t054`、`t054_ext` 等入口把异常记成 `error: <类型名>`，原来的 `error: RuntimeError` 现在是 `error: ProviderError` / `error: RateLimited`。

### G6 工具契约（默认关闭）
- 开关：Line A 用 `RoleSpec.tool_contract`，助手用 assistant.yaml 的 `tool_contract`，不写就是关。打开后的行为：
  - 参数按 JSON Schema 校验（jsonschema）；
  - 结果带 `is_error`；
  - 报错带错误码、说明、参数 schema 和一个合法的示例调用；
  - 每次工具调用设超时（`tool_timeout_s`），超时后线程在后台跑完，结果丢弃；
  - 每次工具调用之前也检查墙钟；
  - 助手的公告工具加 `offset` 分页，每页 40 条，结果带 `next_offset`。
- **打开会改变发给模型的内容**，所以默认关闭：工具报错的文字、工具定义，以及**成功的结果**（dict 结果多一个 `"is_error":false`，非 dict 结果包成 `{"is_error":false,"result":…}`）。
- 关闭时工具执行、回填内容和工具定义与原来逐字节相同（对拍见下）。工具抛 `TimeoutError`（含 `socket.timeout`、errno 为 ETIMEDOUT 的 `OSError`）也一样，回填 `{"error":"TimeoutError: …"}`，只有打开契约才走 `timeout` 信封。
  2026ff1 上这个分支没看开关，Judge P6.5-U19 B1 后修正；含这种错误的工具循环运行，在 2026ff1 上跑出的请求字节和缓存键与其他版本不同。

### G8 并发
- 缓存的临时文件名唯一（`<hash>.<uuid>.tmp`）。两个相同请求并发时，不会写同一个临时文件、把缓存写坏。缓存文件的名字和内容不变。
- 助手的日预算按 ProviderBudget 的做法加锁：
  - 在锁里（进程内锁 + `ledger/.budget.lock`）读账本和未释放的占额，检查后写占额；占额 = 本次上限 + 一次最坏调用；
  - 提问结束（不论成败）写释放；
  - 占额文件是 `ledger/<北京日期>.reserve`；
  - `budget_status` 多一个字段 `reserved_rmb`。
- `spent_on`、`reserved_on` 只容忍最后一行的半行（正在写入），中间行坏了照样报错。

### 逐字节对拍（改动前 a84774b 对改动后）
- **回归测试**：`tests/v2/test_u19_agent_hardening.py::test_b4_golden_request_bytes_identical_to_a94de23` 把当前代码的输出和 `tests/v2/fixtures/u19_golden/a94de23.json` 逐项比较。
  - 金标准是在 U19 之前的 a94de23 导出树上跑出来的（`gen_a94de23.py` 核对加载到的 llm.py、loop.py 的 sha256，对不上就拒绝生成），不是当前代码自己生成的；
  - 覆盖：DeepSeek / 本机请求体、报错文字和重试次数、契约关闭的全部工具回填（含超时类异常）、U16 RC / RG / RGX 的请求体和缓存文件、ExternalLLM 的工具循环、窗口外的缓存命中、助手一次提问；
  - 这个测试失败说明发给模型的内容变了，不要重新生成金标准来让它通过。
- 离线场景，旧代码和新代码各跑一遍：
  - DeepSeek 直接调用：none / low / high / max、json、tools、schema、本机开关，加缓存命中；
  - 契约关闭的工具循环：未知工具、坏 JSON、参数错、重复调用、次数用完；
  - 助手一次提问；
  - U16 的 RC / RG 请求体。
- 结果：
  - **请求体、LLMResult、缓存文件全部逐字节相同**；
  - 账本、steps、助手响应只多了上面 G4 / G5 列出的字段，去掉这些字段后完全相同。
- R 臂生产路径：用 R7 缓存的副本跑 40 案 A1，两版代码都 40 / 40 命中缓存，请求哈希序列相同，40 个 `runs/A1_*.json` 逐字节相同。

### U19 对 U16 批跑的影响（Judge P6.5-U19 B3）
U16 的批跑从 2026-11-04 22:27 AEDT 的续跑起已经在用 U19 的代码（`runs_manifest.jsonl` 的 `code` 字段：959881a 换成 2026ff1）。

**不变的**：RC / RG / RGX 的请求字节和缓存键（断点续跑仍命中）、账本口径（只多 `effort`、`meta.effort` 字段，`cost_usd`、`tokens`、`pre_check` 不变）、预算读数、80 美元上限和窗口。

**变了的**：逐案的错误分类。走 `run_role` 时：

| 服务端返回 | 959881a | 2026ff1 | 影响 |
|---|---|---|---|
| Claude 400 "prompt is too long" | `error: RuntimeError` | `budget` | 从"出错"移到"弃答" |
| GLM 400 "Prompt 超长" / "输入超过最大长度" | `error: RuntimeError` | `budget` | 同上 |
| Claude 500 "context deadline exceeded" | `budget` | `error: ProviderError` | 从"弃答"移到"出错" |
| 422 / 400 "上下文缓存未开启"这类文字（超长误报，N8） | `error: RuntimeError` | `budget` | 从"出错"移到"弃答" |
| 其他 | 见下 | 见下 | 这张表不完整，按 T-054 变更 (h) 的通用规则判定 |

- `score_a1` 在这些情况下都是 `abstained=True, recall=0`，所以**召回不变**；
- 变的是 T-054 预登记变更 (d) 要求分开计的"出错 / 弃答"两个计数，以及 `MAX_CONSEC_ERRORS` 停止规则（超长不再累计连续出错，500 "context deadline exceeded" 开始累计）；
- 分析时必须用 `runs_manifest.jsonl` 按代码版本分组核对，记录在 qm-t035 `docs/work/tasks/T-054.md` 的变更 (g)、(h)、(i)，三者不一致时以后者为准。B1、B2 的修复合并后如果批跑再次重启，会出现第三个代码版本（llm.py 哈希变），同样按 manifest 分组。B1、B2 不改变 RC / RG / RGX 的请求字节。
