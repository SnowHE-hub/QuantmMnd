# C18：手机端联网接通预登记（2026-12-15，纯文档，早于对应代码）

**依据**：
- 《QuantMind 手机 App：C13–C17 开发规格与主控裁定（2026-12-12）》末尾“主控裁定：C13 交付以后（2026-12-13）”第 1 条：另立 C18“联网接通”，一次接通 C13–C17 里所有需要联网的地方；动 S1/S2 冻结文件之前先写预登记，列明改哪几处、为什么改；确认记录要走发件箱并保存在本机。
- 后端 `v2/integration`（`7787fa5a`，已顺序合入 C13–C17 且通过 5510 条全量回归）及网关契约 `docs/v2/mobile_gateway.md` 第 6.6、6.7、12 节。

写本预登记时手机端 `v2/app-design-r2` 停在 `c7d72d30`；本提交只含本文件，不含任何代码或测试改动。

---

## 1. 需解除冻结的文件清单与改动范围

此前在 `tests/d2.test.tsx` 中按设计分支规则与 `c78aa62` 冻结比对的文件，本项仅对以下 4 处做最小范围改动，其余所有 S1/S2 冻结文件继续与 `c78aa62` 保持逐字节一致：

| 文件 | 改动内容 | 为什么必须改 |
|---|---|---|
| `src/net/client.ts` | 在 `HttpGateway` 上新增 `actActual(req: ActualActionRequest)`（调用 `POST /m/v1/me/actions`）和 `ask(req: AskRequest)`（调用 `POST /m/v1/assistant/ask`） | `HttpGateway` 原只实现 `seen` 与普通 `act`，缺少 C13 持仓行为确认写接口与 C17 问证据接口 |
| `src/app/session.ts` | 新增 C13 `GET /m/v1/me/holdings_actions.json`（加密键 `actions`）与 C14 `GET /m/v1/me/review_attribution.json`（加密键 `review_attr`）的拉取、白名单校验、24 小时 TTL/时钟回拨清除与吊销/清空擦除；新增 C13 发件箱存储 `actualQueue`（`actual_queue`）与已发回执 `actualReceipts`（`actual_receipts`） | 两条均为仅限站长、经签名、带 `X-QM-Sha256`、须独立加密落地 24 小时缓存的敏感路由，且须随 `forget()`/`revoke()` 一并清零 |
| `src/data/recorder.ts` | 新增 `useActualRecorder(gateway, online, opts)` 钩子与 `ActualQueueItem`/`ActualSentRecord` 持久化校验：C13 确认走加密发件箱，固定 32 位十六进制 `idem`，可重试错误（断网/5xx/429/clock）保编号自动重发，网关显式 4xx 拒绝（含 `privacy`/`not_yet`/`version`）标 `rejected` 供修改重提，401 `revoked` 触发清空 | 主控裁定明确要求 C13 确认记录必须走发件箱并加密保存在本机，不丢失、不换幂等号 |
| `src/App.tsx` | 保持 `export function isSensitive(...)` 函数体与 `69040af` **逐字完全一致**；仅在 `Shell` 调用点将 `todayHasPersonal` 扩展为同时覆盖 `todaySub === 'review' && reviewAttr !== null`，并将 `LiveApp` 的 `actions`、`reviewAttr`、`actualQueue`/`actualReceipts` 与 `gateway.ask` 接入 `Shell` | 复盘页第四块“持仓盈亏归因”属站长个人内容，联网显示前必须同时通过 `FLAG_SECURE` 禁截图与生物/锁屏解锁门 |

**继续保持零改动（与 `c78aa62` 逐字一致）的冻结文件**：
- `src/contract/privacy.ts`
- `src/net/sign.ts`、`src/net/sync.ts`
- `src/native/*`、`src/platform/*`
- `src/data/amounts.ts`
- `src/App.tsx` 中 `export function isSensitive(...)` 函数体本身

---

## 2. 各功能联网契约与安全边界

### 2.1 C13 持仓行为确认
- 拉取路径：`GET /m/v1/me/holdings_actions.json`（带设备签名）。校验响应头 `X-QM-Sha256`（仅 `data === null` 且 `status` 为 `missing`/`failed` 时可不带）并通过 `parseActions(raw)` 严格白名单与 `page_raw` 一致性核对；校验不过拒收、不落地。
- 缓存与期限：加密存 `actions` 键，受 `CACHE_TTL_MS`（24h）与 `CLOCK_BACK_MS`（60s 回拨）约束；`boot()` 加载、`checkCache()` 定时/前台清理、`forget()`/`revoke()` 全清。任何异常与快照、持仓比例版、金额版隔离，互不影响。
- 提交与发件箱：确认走 `POST /m/v1/me/actions`（`act_type: '实际执行'`、`derived: '由持仓变化推出'`，本地先过 `findViolation`）。入加密队列 `actual_queue` 落地；网络异常/5xx/429/401 `clock` 保留原 `idem` 标 `queued` 并在联网后自动重发；成功写入 `actual_receipts`（保留 7 天，快照日志已收录后清理）；网关明确 4xx 拒绝（带 `code`）移出队列标 `rejected` 并提示原因；401 `revoked` 立刻停发并清空。

### 2.2 C14 复盘页第四块（持仓盈亏归因比例版）
- 拉取路径：`GET /m/v1/me/review_attribution.json`（带设备签名）。校验 `X-QM-Sha256` 并通过 `parseAttribution(raw)` 严格白名单、恒等式与金额检查；校验不过拒收并清掉旧缓存。
- 缓存与期限：加密存 `review_attr` 键，同样受 24h TTL 与时钟回拨约束，`forget()`/`revoke()` 全清。
- 敏感门控：`Review.tsx` 移除仅示例模式显示第四块的临时限制，改为只要 `attr !== undefined && attr !== null && secure === 'ok'` 即渲染（门未过时不渲染并展示外壳 `gate` 解锁提示）；在 `Shell` 中当 `todaySub === 'review'` 且存在未过期归因数据时，向 `isSensitive` 传入 `todayHasPersonal = true`，确保禁截图与解锁门同时生效；无归因数据时复盘公开四块照旧不弹解锁门。

### 2.3 C15 实验页 & C16 擂台页
- 后端 `judge/experiments.json`（`ex-1`）与 `judge/arena.json`（`ar-1`）已随 `judge/` 树整棵经 `syncSnapshot` 校验哈希链同步；本项补充联网端到端测试，验证 `LiveApp` 在联网模式下同步并正常展示实验与擂台页，且反排行榜与未揭盲红线完好。

### 2.4 C17 助手“问证据”
- 请求路径：`POST /m/v1/assistant/ask`（带设备签名）。请求体严格四键白名单 `{ question, code, date, client }`，**绝不附带持仓、金额或任何本地个人数据**。
- 响应解析：HTTP 200 响应外层过 `vGwResponse`，`data` 过 `vAsk()` 严格白名单校验（结构不对按 `unreachable` 拒收）；非 200 的网关 JSON 拒绝将已知 `code`（`privacy`/`budget`/`unreachable`/`bad_input`/`assistant_off`）映射为 `{ kind: 'refused', code, reason }`，未知错误映射为 `unreachable`；401 `revoked` 由 `GwClient.request()` 触发设备吊销清空。
- 异步交互：`AskEvidence.tsx` 支持 `AskView | Promise<AskView>`，请求进行中按钮显示“提问中…”并防重复提交；组件卸载或切换股票/日期时丢弃过期响应；被隐私检查拦截（`privacy`）的问题原文仍绝不写入 `localStorage` 历史。

---

## 3. 验收标准

1. `tests/d2.test.tsx` 的 S1/S2 守卫按本预登记更新（`isSensitive` 函数体逐字比对不变；未列出的冻结文件继续与 `c78aa62` 零差异）并新增 `tests/c18.test.tsx` 覆盖 C13/C14/C15/C16/C17 联网全链路、24h TTL、加密发件箱重发、禁截图与解锁门、四键请求白名单、401 吊销清空与异步竞态。
2. `npx tsc --noEmit`、`npm run check:words`、`node scripts/check_s12.mjs`、`npx vitest run` 全部通过（S12 正式联网包 0 示例残留、0 第三方 SDK）。
3. 经独立 Judge 复核并执行变异测试，P0–P3 全部清零后方可推送。
