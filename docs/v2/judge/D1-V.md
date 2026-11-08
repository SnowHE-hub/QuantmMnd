# Judge D1 增补 V（页面旁路事件）

> 代录：Judge 子代理（Fable）不能直接写仓库文件，主控从其交回原文逐字抄录，未改动内容。第一部分是首轮验收，第二部分是对 v2/d1-hmac c45a272 的复验。

# Judge 验收：D1 增补 V（页面旁路事件）

- 被验收：v2/delta `a90d42a`（`0e244c7` 预登记增补 13:14:43，`2823ee3` 代码 13:19:18，`a90d42a` 文档 13:39:09），基线 integration `5bb78a2`（= merge-base，快进）。
- 全部结论由我在 `/home/lenovo/c3_scratch/judge_views/` 的私有共享克隆（`repo`=a90d42a，`base`=5bb78a2，`mut`=变异副本）上复现，没有采用开发者的文字。

## 结论：conditional

设计的核心成立：事件只有摘要和链字段、默认关闭时逐字节不变、打开后任何注入的失败都不进页面、日志只有异常类型、不碰持仓库、行编号确实要整页原文才能算、全量 2208 passed、合并快进干净。**可以合并。**

但**打开开关（部署）之前**必须修 1 个阻塞项：未加盐摘要在真实数据上 35 次猜测、1.1 秒反推出本金。这违反用户定的"账本不存资金规模"，且前端恰好有本金输入框。另有 5 条条件项，多是文档和测试。

## 阻塞项（部署前）

| # | 位置 | 问题 | 证据 | 修法 |
|---|---|---|---|---|
| B1 | `quantmind/v2/decision_ledger/views.py:57-59`（`page_bytes`）、`:75`（sha256 无盐）、`quantmind/v2/api/premarket.py:159-161`；文档 `docs/v2/prereg/D1_decision_ledger.md:205`（V6.6）、`D1_decision_ledger_results.md:156` | 盘前页只带 `X-QM-Capital`、没有账户（或账户没有持仓）时，页面 = 公开计划 + 本金。公开计划可从 data 目录的文件原样重算（和账本同在 `data/line_a_v2`），私有部分只剩本金，摘要等于把本金用弱混淆存进了账本。文档写成"内容几乎为空的页面可以猜"不准确：这页有 2479 个字段，只有 41 个依赖本金 | 真实数据（as_of 2026-11-06，只读公开文件，`v_real_pm.py` 经 `heavy_run.sh jv-real 3G`）：真实路由带 `X-QM-Capital: 350000` → 200，事件写入、字段白名单、原始字节无本金；用公开输入 + 候选本金重算 `build_plan`，每次 28 ms，整千本金候选 **35 次猜测 1.1 秒命中 350000**；1 万个候选约 4.7 分钟。公开页与本金页只差 140 个字段，全由本金派生。前端 `frontend/src/components/premarket/D1Plan.tsx:30,37,97-110` 有本金输入框，`frontend/src/api/premarket.ts:249-251` 发该头，`useApi` 头一变就重取：用户每试一个本金就多一条可枚举的事件 | 摘要加本机密钥：`views/.salt`（0600，随机 32 字节，不进链）或 HMAC，`view-check`/`stamp` 本机读盐，拷出的链单独枚举不了；或者 `holdings.rows` 为空且带本金时不记事件。V6.6 和结果第 6 节改成"私有部分熵低的页面（只带本金头、账户无持仓）可被枚举"。单只持仓的诊断页估算 ≳1e15 种组合且每次猜测要跑一遍诊断，不可行，可以明说 |

## 条件项

- **C1 文档**（`results.md:142,150`）：`view-check` 只对**原始响应文本**成立。经 JavaScript `JSON.parse/stringify` 保存的页面会把整数值浮点变成整数（真实诊断页有 7 处：`position.shares`、`sellable_today`、`sellable_next_session`、`market_value`、`unrealized_pnl`、`weight`、`valuation_checks.cashflow_identity_max_abs`），摘要对不上，被判成"没发出过"（假阴性）。合成页和真实路径（`rt/test_real_diag.py`）都复现：原始文本匹配、JS 往返不匹配。要么写明"保存原始响应（devtools 的响应正文），不是渲染后的页面也不是经 JS 转存的 JSON"，要么双方规范化时把整数值浮点归一（这是预登记改动）。
- **C2 停顿**（`chain.py:74-75` 阻塞 `LOCK_EX`，在 `views.py:78` 请求线程内）：`views/.lock` 被别的进程占着时 GET 不是跳过而是等：实测锁持 4 s，请求耗时 3.53 s 后才返回（带 view）。"任何失败都不影响页面"没覆盖停顿。改 `LOCK_NB` 冲突即跳过，或写进限制。现在只有 `act`/`verify`/`status` 短暂持这把锁，概率低。
- **C3 测试隐患**（`tests/v2/test_decision_views.py:249-252`）：用真实 HOME 把 `QM_DECISION_LEDGER_DIR` 设成 `~/.local/share/quantmind/x`。守卫一旦退化（我的变异 M08），测试就在真实家目录建 `~/.local/share/quantmind/x/views/`——我在替身 HOME 下跑，观察到 1 failed + 20 errors 且目录被建出来。改成 monkeypatch `vw.PERSONAL`/HOME 到 tmp。
- **C4 测试缺口**：摘要规范化（键排序、不转义中文）和唯一键组成没有测试守着（变异 M16、M17、M23 存活）。加一个固定向量用例（已知载荷 → 已知 sha）。
- **C5 措辞**：（a）"接口在某时刻发出过"更准确是"接口算好并准备发送，事件写在响应发送之前，且只记该版本第一次"；（b）事件没有账户，本金头页和账户页混在一起；（c）同一持仓在列表页和单只页编号不同（原料是各自整页），用户记录时要用对应页的编号——不是泄露，但文档没说。

## 分项核对

### 1. 事件内容与枚举
- 四个页面各一条事件，字段恰为 `{schema, kind, key, page, decision_date, sha256, seq, recorded_at, prev_hash, hash}`；`views/` 目录原始字节扫 11 个秘密串（代码、名称、金额、股数、账户名、价位）零命中；`privacy.find_violation` 为 None；主链文件没被创建；错误页（404/400）不写；公开页不写；真实路径（`test_holdings_api` 的临时库 + 真实诊断）事件里无代码、无账户名。
- 独立实现的规范化摘要（去 `view`/`decision_item_id`、键排序、紧凑、不转义）与链上 sha 逐页相等。
- **行编号不由摘要派生：属实。** 28 种"摘要/摘要前缀 + 代码 + 动作"的 sha256/sha1/md5 组合都不等于编号；`row_id(sha, page_bytes(整页), 代码, 动作)` 等于编号（`views.py:62-65`，原料含整页 body）。
- 摘要本身：见 B1。

### 2. 开关
- 关闭：9 个请求（账户诊断、单只、404、账户盘前、本金头盘前、公开盘前、400、账户盘后、公开盘后）在 base `5bb78a2` 与 repo `a90d42a` 上状态码、响应头、响应体**逐字节相同**；`QM_DECISION_VIEW_LOG` 取 UNSET/`0`/空/`true`/`yes`/` 1`/`1 `/`ON` 八种都相同，账本目录不建，审计钩子零事件。取 `1` 时 5 个带账户/本金页多出 `view` 与编号，公开页与错误页仍相同。
- 打开后注入 9 种失败（账本路径是文件、目录不可写、`PrivacyError` 消息带内容、系统时钟倒退、链半行损坏、NaN 载荷、行缺 `action`、重复键、账本目录指向个人目录的符号链接/`..`/直接路径）：全部 200、无 `view`、无编号、无半截编号；日志 10 条 `decision view event skipped: <类型>`（ChainError、JSONDecodeError、KeyError、NotADirectoryError、PermissionError、PrivacyError、ValueError×4），无 traceback，无秘密串。8 线程同页：响应完全相同，链上 1 条。未捕获的只有 `BaseException`（`ledger_dir` 已改 `ValueError`，现无触发点）。停顿见 C2。
- 日志里出现过 `600519.SH` 一次，来源是 httpx 客户端打印请求 URL 路径（`/diagnosis/600519.SH`），旁路之前就这样，与 V 无关（premarket 的访问日志脱敏不覆盖 holdings 路径，顺带一提）。

### 3. 个人库与 item_id
- 没有新路由。三条 GET 只改了返回行（`holdings.py:391,401`、`premarket.py:159-161`、`postmarket.py:66-71`），`_diagnose`、`diag_fn`、store 调用原样；`views.py` 不引用 store/sqlite；`write_status` 的 `view_chain(root).read()` 目录不存在时不建。所有打开模式运行（合成、真实盘前、真实路径诊断）审计钩子：`sqlite3.connect` 0 次，真实 `.local/share/quantmind` 打开 0 次。
- `item_id = pv:<sha前16>:<行编号16>`：两个哈希前缀，不含持仓信息；行编号需要整页原文（上文）。`verify` 的孤儿检查只认本链 `view` 事件的前缀（`chain.py:150-156`），`act` 的 pv 动作只写 `views/` 链，不进主链（变异 M12 被杀）。

### 4. "能证明 / 不能证明"表
- "照做是否更好对个人持仓仍答不了"：**准确。** `summary()`（`views.py:102-109`）只数 `did`；`score.py`、`report.metrics` 只读主链；我记一条 pv 动作后 `report` 的 `views.personal_actions={'照做':1}`、`note` 含"不能打分"，`P2_followed_diff.counts` 不变（0）。
- 不准确的三处：V6.6 "内容几乎为空"（B1）；"一字不差"只对原始响应文本成立（C1）；"发出过"的时点含义（C5）。其余各格与实现一致："部署之前上面的表一字不变"属实（关闭时无事件、无编号）。
- `before/after_result_visible` 对非交易日 `decision_date` 不崩（`bisect_right` 取下一交易日；`_as_of` 也先归交易日）。

### 5. `ls -ld` 自报
- `/home/lenovo/c3_scratch/d1_v8.sh:28`：`ls -ld ~/.local/share/quantmind/personal 2>/dev/null | wc -l >/dev/null`——只 `lstat` 目录本身（不 `opendir`、不读内容），输出整个丢弃，实际是空操作。另 `d1_s5.sh:11` `ls ~/.local/share/quantmind | head -0` 列的是父目录（不是 `personal/`），输出丢弃。
- 全扫 c3_scratch 的 170 余个 `d1_*`/`dl_*` 开发脚本（personal、.local/share、sqlite、snapshots、HOLDINGS_DB）和 `a90d42a` 的全部跟踪文件：没有别的触碰；跟踪文件里该路径只出现在文档、注释和 `store.py` 既有默认值。三个提交的 git 历史无 `ls -ld`。
- 严重性：**低，不阻塞**。建议从检查脚本删掉这类行，规矩的精神是不碰。历史脚本 `beta_cli.sh`（10-25）、`rec_p2.sh`（10-25）做过 `ls -la .../personal/`，不属于本次交付，供主控知悉。

### 6. 变异、全量、合并
- 变异 27 个（`judge_views/mutate.py`，副本 `mut`，HOME 与账本目录都指替身；每个跑 `test_decision_views.py`+`test_holdings_api.py`，链相关加 `test_decision_ledger.py`；基线 383 passed）：**杀死 24，存活 3**（M16 键不排序、M17 转义中文、M23 唯一键不含 page，均为测试缺口，见 C4）。被杀的包括：开关放宽/恒开、摘要不去编号、行编号用摘要当原料、事件多写字段、只吞 ValueError、日志记消息、不拒个人目录、verify 不认/一律认 pv、find_item 不比前缀、pv 写主链、公开盘前/盘后也记、截止含等号、先写编号再写事件、重复键不吞、status 不数、verify 退出码不看 views、健康检查删行、诊断不给编号、KINDS 去 view、失败仍返回 view、decision_date 用今天。
- 全量 `tests/v2`：**2208 passed**，rc 0，406.7 s（`heavy_run.sh jv-full 3G`，clean clone 在 `a90d42a`，账本目录与持仓库都指 scratch）。与开发者自报一致。
- 合并：`5bb78a2` 是 `a90d42a` 的祖先，快进；`git merge-tree` 在私有克隆里干净。integration 工作树结束时干净（开始时只有 `docs/v2/judge/REL.md` 被改，与 V 无关）。delta 工作树在 18:03 出现别的会话对 `scripts/v2/refresh_lake_pit.py`、`tests/v2/test_lake_pit_refresh.py` 的未提交修改（不是我的，我的脚本不引用它们），V 的提交不碰这两个文件。
- 前端 `tsc --noEmit` 在私有副本退出码 0（node_modules 只读符号链接自 delta 工作树）。

## 没有验证的内容
- 真实 API 服务与浏览器：和开发者一样只用 `TestClient` 跑真实路由；`记录编号` 的前端显示只过了 tsc，没渲染。
- 真实账户的盘后整页（需要持仓库 + 行情）：真实类型能否被 `jsonable_encoder` 序列化、`page_cache` 命中路径下 stamp，都没在真实数据上试；盘前真实页已试（可以）。
- cron / `decision_ledger_daily.sh` 与 views 链的交互只看了代码（`verify` 同时校验两条链，views 被篡改则日报 rc=4）。
- 锁停顿只用合成持锁者测了一次。
- "预登记早于代码"只看提交时间（13:14:43 < 13:19:18，开发者写代码的脚本 `d1_v4.py` 13:17），写作过程核不了。
- 开发者"变异 24 个全部杀死"没有复跑他的清单，只跑了我的。

## 硬规矩自查
- 主仓库、两个工作树、真实账本只读：所有写入在 `/home/lenovo/c3_scratch/judge_views/` 和 `/home/lenovo/c3_scratch/fv_v01..09_*.sh`；真实 `chain.jsonl`/`head.json` sha256 前后相同，`status.json` mtime 不变（07:23），`views/` 不存在。
- 没有合并、提交、`checkpoint.py`、子代理；crontab 只读（3 行 `decision_ledger`，未改）；`QM_DECISION_VIEW_LOG=1` 只在我自己的进程里对私有副本和 scratch 账本生效，没碰任何服务。
- 没有打开、列出、创建 `~/.local/share/quantmind/personal/`：测试用 `judge_views/home/.local/share/quantmind/personal` 替身。需说明：做了一次 `ls -d ~/.local/share/quantmind/x`（stat 一个不存在的路径，在父目录下，不是 `personal/`），为了确认变异没在真实家目录建目录。
- 零模型调用，没调 Tushare，没打印密钥（crontab 行里没有密钥），TLS 未动；没打开 U16 的结果/日志，没读 `llm_external/ledger/`，没跑完整 `v2_health.sh`（只有全量测试里开发者用例跑了那一节的片段）。
- 没向运行中的 `qm-*` 发信号；我自己的单元 `qm-jv-mut`/`qm-jv-full`/`qm-jv-real` 都经 `heavy_run.sh` 3G 排队，均 success。
- 偏差：开关对比、故障注入、真实路径诊断、tsc 这几项内存很小，在前台直接跑；node 取自用户的 nvm。

## 证据位置
`/home/lenovo/c3_scratch/judge_views/`：`jv_fixture.py`（夹具）、`v_off.py`+`v_cmp.py`（逐字节对比）、`v_on.py`（注入/泄露/并发/JS 往返/枚举/个人目录）、`v_real_pm.py`（真实盘前枚举）、`mutate.py`、`rt/test_real_diag.py`；输出 `out/off_*.json`、`out/on/log.txt`、`out/real/real_pm.json`、`out/real_diag.json`、`out/mut_results.json`；单元日志 `/home/lenovo/t030_scratch/logs/capped/jv-{mut,full,real}.log`。

---

# Judge 复验：D1 增补 V 修订（v2/d1-hmac `c45a272`）

- 被验收：`d5fb975` 预登记 V10（18:24:57）、`f18cec5` 代码与测试（18:27:53）、`c45a272` 文档；基线 integration `06a615f`（= merge-base，快进，`git merge-tree` 干净）。
- 全部在 `/home/lenovo/c3_scratch/judge_views/` 的私有共享克隆上复现（`repo2`=c45a272、`base2`=06a615f、`mut2`、`grok`=t/005-grok）。主检出、工作树、真实账本只读。

## 结论

| 范围 | 结论 |
|---|---|
| **合并（开关关闭）** | **pass** |
| **打开开关（部署）** | **conditional**：3 条条件项，都是文档/小修，没有阻塞项 |

B1 的实质已修：真实数据上同一页面，拿到链拷贝但没有盐的攻击者 280 个本金候选零命中（上轮 35 次命中），只带本金头的页面连 `views/` 目录都不再创建。C1–C5 的修法都核实了。打开前要补的是：忙锁跳过对"只记第一次"的削弱必须写进文档（并建议一个 ≤200 ms 的有界重试），盐丢失的后果要写全，诊断/盘后页对"无持仓账户"没有和盘前页一样的门要写明。

## 六项优先级逐项核对

### 1. 攻击复跑（真实数据形态）
`h_real.py` 经 `heavy_run.sh jv2-real 3G`，真实公开盘前输入（as_of 2026-11-06），峰值 285 MB，审计钩子零 sqlite、零个人目录：
- **只带本金头**：200，无 `view`，**`views/` 目录和 `led` 目录都不存在**（`premarket.py:159-161` 门在 `stamp` 之前，连盐都不建）。
- **账户 + 持仓（合成）+ 本金头**：事件写入，字段白名单 `{schema,kind,key,page,decision_date,digest,seq,recorded_at,prev_hash,hash}`，链上无本金/代码/账户名，盐 32 字节 0600。攻击者知道**整页原文**（公开输入 + 合成持仓 + 本金）但没有盐：裸 sha256 不等、HMAC(零盐) 不等；枚举 280 个整数本金 9.7 s **零命中**；拿到盐文件后 **35 次猜测 1.1 s 命中 350000**——盐是唯一的屏障，与文档"能读 `views/.salt` 的本机用户仍可枚举"一致。
- **行编号**：同一盐，`HMAC(盐, "row\0"+原文+"\0"+代码+"\0"+动作)[:16]`，我独立复算与响应相同（合成四页 + 真实盘前）；没盐时即使有整页原文也算不出；穷举 10 万个小整数盐零命中。
- **"只带本金的渲染是否还会留痕"**：
  - 盘前页：无账户、账户无持仓、账户无持仓+本金头 三种都不留（合成 D1/D2/D2b + 真实 D1）。
  - **找到的路径**：账户有本金、**无持仓**时，`diagnosis` 列表页（`holdings.py:391`，无 rows 门）和 `postmarket` 整页（`postmarket.py:71`，`stamp` 不带 rows）**仍写事件**。但真实路径核实（`rt/test_real_diag2.py`，临时库建账户本金 123456、无 lots）：诊断页账户块只有 `id/name/style_preference/boards`，**正文不含本金**；`review.py:158` 的盘后账户块同样四个键。所以留下的那行里，私有内容只有账户名/风格/板块，且前端 `HoldingsAdvisorView.tsx:53` 在 `nPos > 0` 时才取诊断页，UI 走不到这条路径。不是泄露，是"规则不一致"（见条件 C-b）。

### 2. 盐处理
`h_on.py` 全部通过（替身 HOME、替身账本）：
- 权限：0644/0640/0604/0660/0666/0620/0602 → `PermissionError`，无事件、不建链；0600/0400/0700 → 接受。长度 0/16/31/33/64 → `ValueError`，无事件。盐是目录 → `IsADirectoryError`。
- **弱盐**：预置 32 字节全零 0600、或符号链接到别处的 0600 文件 → **接受并用它写事件**（`load_salt` 只查长度与权限，不判内容；`stat` 跟随链接）。需要本机写权限，而有写权限就能直接读真盐，与威胁模型一致；写进"没验证/已知限制"即可。空盐被拒。
- **缺盐**：`view-check` rc 2 且**不新建**；`verify/views/report/status/act/list` 都不新建（grep 全仓只有 `views.py:121` 传 `create=True`）；下一次 `stamp` 新建。
- **竞态**：6 个进程用文件栅栏同时首次 `stamp`（不是只调 `load_salt`）：一个盐、一条事件、无 `.salt.*` 残留、非空摘要全相同（`O_EXCL` 临时文件 + `os.link`，`chain.py`/`views.py:60-77`）。
- 盐不出现在 CLI 输出、`status.json`、`reports/`、链里。

### 3. 忙锁跳过（C2）
- **不损坏链**：`LOCK_EX` 与 `LOCK_SH`（读者）占锁时请求 0.01 s 返回，无 `view`/编号，日志只有 `ChainBusyError`，链字节不变，`verify` ok；锁释放后同版本走 DuplicateKey 路径照常给编号、不多写。并发 20 轮 × 8 线程后链上恰好 20 条，`verify` ok。`flock` 失败发生在读写之前（`chain.py:82-85`），无中间状态。
- **丢了什么（实测）**：同页 8 线程 × 20 轮，**133/160 个响应没有 `view`/编号**；诊断页 + 盘前页同时请求 × 30 轮，**26/60 个页面这次没记**；6 进程首次渲染 5 个被跳过。前端 `HoldingsAdvisorView.tsx:53-54` 同屏同时取 `diagnosis` 和 `diagnosis/{ticker}`，`main.tsx:7` 开着 `React.StrictMode`（开发态效果双触发），所以这不是只在压力测试里出现。
- **文档过度声明**：`results.md` 第 6 节表格仍写"接口在某时刻算好并准备发送这个版本，**只记第一次**"和"这个版本**第一次出现**早于或晚于结果可见时刻"；"其他限制"只说"拿不到锁就跳过这次……下次渲染再记"。实际记录的是**第一次成功写入**的时刻，可能晚于第一次渲染；`before/after_result_visible` 只会往"after"方向错（对用户不利的方向，不会伪造有利证据）。要改措辞（条件 C-a）。

### 4. 变异、全量、tsc
- 变异 **50 个，杀死 50**（`mutate2.py`，`heavy_run.sh jv2-mut 3G`，基线 403 passed）：上轮 27 个（含 M13 三个变体，M16/M17/M23 现在被固定向量杀死）+ 21 个 HMAC/盐/忙锁专用：退回裸 sha256、sha256(盐+原文) 冒充 HMAC、行编号不用盐/用另一把盐、固定盐、盐长 16、不查权限/只查 other/不查长度、`view-check` 会建盐、不写或改写 `.gitignore`、临时盐不删、`link` 改 `replace`、盐 0644、请求线程改回阻塞、LOCK_NB 失败继续写、命令行也不等锁、缺盐返回 0、前缀取 8 位、删顶层 `.gitignore` 行。开发者自报 22 个 HMAC 变异全杀，我的 21 个独立变体一致。
- 全量 `tests/v2`：**2242 passed**，rc 0，425 s（`jv2-full`，clean clone c45a272），与自报一致。
- `tsc`：本修订 `git diff --stat 06a615f c45a272` 没有 `frontend/` 文件，未重跑（上轮 rc 0）。
- 开关关闭逐字节对比重做：9 个请求在 `06a615f` 与 `c45a272` 上状态码/响应头/响应体相同，env 取 UNSET/`0`/空/`true` 都相同，不建账本目录。

### 5. 嵌套 `.gitignore`
- 三个仓库实测（空 `git init`、`base2`@06a615f、**`grok`@t/005-grok = 主检出所在分支**，顶层 `.gitignore` 都没有 `.salt` 行）：`views/` 下放 `.salt`、`.salt.1.ab`、`chain.jsonl`、`head.json`、`.lock`、`.gitignore(*)`，`git add -A --dry-run` **一个都不加**；`git status --ignored` 显示 `!! views/`；`check-ignore -v` 指向 `views/.gitignore:1:*`。分支无关（它是工作树文件，不在库里）。`*` 把 `.gitignore` 自己也忽略掉，所以不会被意外提交。
- 不影响读取：`.gitignore` 存在时 `verify/views/report/status/act` 全部正常（`Chain` 只读 `chain.jsonl`）。
- **仍暴露给主检出 `git add -A` 的账本文件**（主检出实测 `check-ignore` rc=1、`git status` 显示 `??`）：`decision_ledger/.lock`、`chain.jsonl`、`head.json`、`status.json`、`replay_t052/{.lock,chain.jsonl,head.json,result_*.json}`；`reports/` 在 v2 分支和 t/005-grok 上被顶层规则忽略。主链内容经隐私闸无金额，但有代码、脱敏理由、用户 `note/falsify` 文字。
- 两个边界：`git add -f views/.salt` 仍会加入（挡不住）；`git clean -fdx` 在主检出会**删除** `views/`（含盐和链），`-fd` 则删掉整个未跟踪的 `data/line_a_v2`。建议（不由我做）：主检出 `.git/info/exclude` 加 `data/line_a_v2/`，本地生效、不需提交、分支无关。
- 嵌套 `.gitignore` 只在第一次 `stamp` 时创建；此前 `views/` 不存在，没有东西可泄。

### 6. 盐与备份
- `scripts/backup_to_external.sh:22-29` 是显式 `PATHS` 清单（`data/lake data/panel data/raw data/bakeoff/... data/loss_signals_v4 data/registry models docs/... scripts/survivorship`），**没有 `data/line_a_v2`**。开发者的测试只断言脚本文本不含 `line_a_v2`——若将来有人加 `data` 整目录，测试过不掉这一关；建议断言 `PATHS` 没有 `data/line_a_v2` 的前缀。
- 冷存：`c3_scratch/coldstore_roll.sh:50` `NEVER = [..., 'line_a_v2', ...]`（只放行 `line_a_v2/p4/x4_v1/`）；`coldpack_work/lists/*` 里的 `line_a_v2` 路径只有 `p4/x4_v1/_gold_llm_cache` 和 u16 副本；`coldstore_roll/`、`cold_inv/` 零 `decision_ledger`、零 `.salt`；`/mnt/d/quantmind_coldstore` 存在。`docs/handoff/data_catalog.md` 列了 line_a_v2 子目录但不含 decision_ledger（它是目录，不是打包清单）。
- **盐丢了会失去什么（实测 B4）**：旧事件 `view-check` 查不到；`act` 旧编号仍能记（只比前缀）；`verify`/计数不受影响；下一次 `stamp` 新建盐，**同样内容再渲染得到新 digest、新事件**——我保存的旧页面在新盐下 `view-check` **匹配到新事件（seq 3，后来的时刻）**而不是原始 seq 1。即：不只是"旧事件验证不了"，还会把仍在用的版本的"第一次"时间悄悄改成丢盐之后；A→B→A 去重也在边界处失效。文档只写了前半句（条件 C-c）。
- 顺带：`line_a_v2` 整体在 `NEVER` 里、备份清单也没有，所以**主链 `chain.jsonl` 同样没有任何备份**。盐不备份是有意的；主链不备份文档没提，与 V 无关但应知悉。

## 条件项（打开开关之前）
- **C-a 文档**（`docs/v2/prereg/D1_decision_ledger_results.md` 第 6 节表格两行 + "其他限制"）：把"只记第一次 / 第一次出现"改为"第一次**成功写入**的时刻；任何一次失败或忙锁跳过都会把它推后；before/after 只会往 after 方向错"。并给出量级：并发突发里大部分渲染会被跳过。建议小修：`stamp` 里对 `ChainBusyError` 做 ≤3 次、总计 ≤200 ms 的 `LOCK_NB` 重试——页面仍不等锁，但同屏两请求的碰撞基本消失。
- **C-b 文档/一致性**：盘前页对"账户无持仓"不记，诊断列表页和盘后整页对同样的账户仍记（正文无本金，只有账户名/风格/板块）。要么写明这是接受的差异，要么给 `diagnosis`/`postmarket` 同样的门。
- **C-c 文档**："盐丢了"一节补：丢盐后再次渲染的现有版本会得到新事件和新的"第一次"时间，旧保存页会匹配到新事件；A→B→A 去重跨丢盐边界失效。顺带写明 `load_salt` 不判盐的内容，本机写权限者可以种弱盐；`views`/健康检查遇到坏盐会显示"0 条（没部署）"，建议健康检查加一行盐状态（存在/权限/长度，不含内容）。

## 没有验证的内容
- 真实 API 服务与浏览器仍只有 `TestClient`；真实账户的盘后整页（需持仓库 + 行情）仍未在真实数据上试，其账户块只按 `review.py:158` 代码读。
- 忙锁跳过的频率只在测试进程内测得（线程池/6 进程），真实 uvicorn 线程池下的数值没测。
- 预登记早于代码只看提交时间（3 分钟差），写作过程核不了。
- 盐的内容质量只信 `secrets.token_bytes`。

## 硬规矩自查
- 主检出、`qmv2-d1hmac`、`qmv2-integration` 只读（结束时两工作树 `git status` 干净，d1hmac HEAD 仍 `c45a272`）；真实账本 `chain.jsonl`/`head.json` sha 不变，`status.json` mtime 不变（07:23），`views/` 不存在；crontab 3 行未改。
- 没有合并、提交、`checkpoint.py`、子代理；`QM_DECISION_VIEW_LOG=1` 只在我的进程里对私有副本和 scratch 账本生效。
- 没有打开/列出/创建 `~/.local/share/quantmind/personal/`：测试用 `judge_views/home2` 替身；零模型调用、零网络、没打印密钥、TLS 未动；没碰 U16 结果/日志、`llm_external/ledger/`、完整 `v2_health.sh`；没向 `qm-*` 发信号，自己的单元 `qm-jv2-{mut,full,real}` 都经 `heavy_run.sh 3G`。
- 偏差说明：`mutate2.py` 每个变异后 `rm -rf mut2/data`、git 忽略探针后 `rm -rf grok/data`，误删了这两个**私有克隆**里被跟踪的 `data/alpha_universe/*.txt`（显示为 ` D`）；与目标测试无关，全量测试在干净的 `repo2` 上跑，工作树未受影响。小检查（`h_on.py`、`v_off.py`、真实路径 pytest）在前台直接跑，内存很小。

## 证据位置
`/home/lenovo/c3_scratch/judge_views/`：`h_on.py`（盐/竞态/忙锁/并发丢失/路径/攻击/git 探针）、`h_real.py`（真实盘前 HMAC 攻击）、`mutate2.py`、`rt/test_real_diag2.py`、`v_off.py`+`v_cmp.py`；输出 `out/on2/log.txt`、`out/real2/h_real.json`、`out/real_diag2.json`、`out/mut2_results.json`、`out/off_*2*.json`；单元日志 `/home/lenovo/t030_scratch/logs/capped/jv2-{mut,full,real}.log`；脚本 `/home/lenovo/c3_scratch/fv_h01..08_*.sh`。
