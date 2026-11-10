# mobile/：QuantMind 手机客户端

Capacitor 8 + React 19 + Vite 6 + Tailwind 3。安卓工程在 `android/`。本文件只写两件事：怎么构建，以及客户端对契约的几处约定。

## 1. 构建

### JDK：v1 全程用 JDK 17

Capacitor 8 的模板把 Java 语言级别定为 21。v1 不装 JDK 21，全程用 JDK 17 构建（主控 2026-11-11 确认）。做法是 `android/build.gradle` 里的一段覆盖，把所有安卓模块的 `sourceCompatibility` 和 `targetCompatibility` 压到 17。`cap sync` 每次重新生成的 `android/app/capacitor.build.gradle` 仍然写着 21，由这段覆盖盖掉。

这段覆盖存在期间有三条规矩：

1. 不升级 `@capacitor/*`。
2. 不加任何第三方 Capacitor 插件。原生能力只用仓库里自己写的 Java（`android/app/src/main/java/app/qmm/client/`）。
3. 换机器构建后跑一次 `node scripts/check_class_version.mjs`，确认类文件主版本是 61（Java 17）。不是 61 说明覆盖没有生效。

以后要改用 JDK 21：装好之后删掉 `android/build.gradle` 里 `subprojects { afterEvaluate { ... } }` 那一段，再完整构建一次。

### 命令

在 `mobile/` 下，Windows 的 Git Bash：

```
npm ci
npm test                       # 单元测试（对后端网关的联调平时跳过，见第 3 节）
npm run check:words            # 禁用词扫描
npm run build                  # 网页产物到 dist/
npx cap sync android           # 同步进安卓工程

cd android
JAVA_HOME="/c/Program Files/Java/jdk-17" ./gradlew.bat :app:assembleClientDebug
cd ..
node scripts/check_no_analytics.mjs --apk android/app/build/outputs/apk/client/debug/app-client-debug.apk
node scripts/check_class_version.mjs
```

- 正式应用的调试包：`android/app/build/outputs/apk/client/debug/app-client-debug.apk`，包名 `app.qmm.client.dev`。
- 装机验证用的测试应用另加 `:app:assembleProbeDebug -PqmProbeCa=<仓库外的测试 CA 公钥证书>`，包名 `app.qmm.probe.dev`。测试证书用 `scripts/probe/make_test_ca.sh` 生成到仓库之外。
- 构建机内存小：`gradle.properties` 里关了守护进程和并行。不要在夜间生产窗口（悉尼 00:30 到约 05:00）构建。
- 运行时依赖只有 `react`、`react-dom`、`@capacitor/core`、`@capacitor/android` 四个，写死在 `scripts/check_no_analytics.mjs` 的白名单里。加依赖要先改白名单。

## 2. 契约说明（客户端一侧）

依据：《接口与权限契约》；后端的 `docs/v2/mobile_export.md`、`docs/v2/mobile_gateway.md`（B2）；预登记 `D1_decision_ledger.md` 文末的增补 W、W13。

### 签名

写法照 `mobile_gateway.md` 第 3 节，逐字节一致（`src/net/sign.ts`）：

- 被签名的串是六行，用 `\n` 连起来，结尾没有换行，UTF-8：`QM1`、方法（大写）、路径、时间戳（秒）、随机数（十六进制）、请求体的 sha256（小写十六进制）。
- 密钥 P-256，在手机上生成，私钥不可导出。签名是 ECDSA-SHA256 的 `r‖s`（64 字节），base64。公钥是 65 字节未压缩点，base64。
- 四个请求头：`X-QM-Device`、`X-QM-Ts`、`X-QM-Nonce`、`X-QM-Sig`。时间戳只用来防重放，不是记录时刻。
- 固定向量在 `tests/vectors/gateway_signature.json`，由后端 b2 分支的 `canonical()` 和 `sign()` 产出（`scripts/e2e/make_signature_vector.py`），里面只有公钥和签名，没有私钥。`tests/sign.test.ts` 用它核对两边的串逐字节相同、后端的签名这边验得过。

### 同步

`src/net/sync.ts`。先 `GET /m/v1/sync/latest`，再按 `/m/v1/sync/g/<数据日>/<代>/<树>/<文件>` 逐个取；用户树在路径里写 `me`，没有用户参数。

- 全程固定在同一代上。
- 哈希链逐级核对：`latest` 里的 `index_sha256` 对 `index.json`，`index.json` 里的 `manifest_sha256` 对每棵树的 `manifest.json`，清单里的 `sha256` 和 `bytes` 对每个文件，响应头 `X-QM-Sha256` 也要一致。任何一处对不上，整份拒收，手机上原来那份不动。
- 全部核对通过才整份换上，不会半新半旧。
- 文件的原始字节原样保存，不重新序列化。
- 没有权限或不存在的树（403、404）跳过，其余照常。
- 收到 401 且 `code` 是 `revoked`：清掉密钥，清空本地快照和待发队列，不再发任何请求。别的 401（签名不对、时钟不对）不清。

**还没有接的一步**：传输层现在只有 `fetch` 实现，用于测试和本机联调。装进手机后要换成原生通道（CapacitorHttp）并在 `network_security_config` 里按域名信任家里电脑的私有 CA；配对页面也还没有做。所以应用本身现在仍然只读示例数据。

### 每个文件怎么读

每个文件过三道检查：是不是合法的 JSON；外层九个字段合不合契约；内层 `data` 合不合这个文件的结构（`src/contract/validate.ts`，手写，没有引入依赖）。任何一道不过，这个文件按失败显示并写明是哪个字段，不去猜内容。页面外面另有错误边界，渲染出错时显示失败态，不白屏。

### 陈旧怎么判

手机用自己的时钟和随快照下发的交易日历（`judge/calendar.json`）算，口径与后端相同（`src/contract/calendar.ts`）：

- 应到日：北京时间 15:00 之后当天才算收盘（后端的 `latest_closed`）。
- 应到时刻：日历里的 `due_rule`，某个交易日的数据应在悉尼次日 07:30 前到齐。旧日历里没有这个字段时用同样的缺省值。
- 过期 = 数据日落后于应到日，并且要么已经过了应到时刻，要么落后不止一个交易日（与网关 `sync/latest` 的 `overdue` 同一个算法）。

| 情形 | 显示 |
|---|---|
| 不落后 | 正常 |
| 落后一天，还没过应到时刻（每天收盘后到次日早上都是这样） | 不算陈旧。提示"某日的数据还没到，应在几点前到齐" |
| 过期 | 陈旧，按钮置灰 |
| `status` 是 `ok`，但 `as_of` 或 `expected_as_of` 为空 | 未知，不显示内容 |
| 手机上没有日历，或日历已经过了最后一天 | 未知，不显示内容 |
| 数据日晚于手机算的应到日（手机时间多半不对） | 未知，不显示内容 |

所以家里电脑关机几天，手机上那份两个日期相等的旧快照会显示为陈旧；而平常每天傍晚到深夜不会误报。`sync/latest` 响应里服务器算的 `now` 随快照留着作参考，判断以手机自己算的为准，因为离线时只有它。

### 能不能记

- 用户树（`me/today.json`）的 `items` 给出每个待决定项的 `my_status` 和 `recordable`。空的合并卡和盘前候选不在里面，也就不成卡。
- `recordable` 是生成快照那一刻的判断。手机拿卡片上的 `act_deadline` 再比一次：过了就按已过截止处理。
- `recordable.can` 为假不等于服务器会拒绝：晚记的照样收下、标成 late。页面的规则（主控裁决）：
  - 已过截止或已不是最新决策日的卡（`can = false`）：可以点"仍要记为 late"。
  - 陈旧页上还没过截止的卡（`can = true`）：按钮置灰，提示"数据未更新，等更新后再记"，没有别的入口。
- 任何一次提交，都先对这张卡当前显示的这一版发"显示"回执并等到确认，再发动作。回执没发成不挡记录。
- 个人持仓的行（`pv:` 开头）网关本阶段不收。后端 v1 的快照里 `personal_cards` 永远是空数组；页面上留着显示它的代码，但不给任何记录入口。

### 合并卡

`research/paper_orders.json` 的 `data.card_id`（`card:<D>:<段>`）就是合并卡的编号。客户端把它显示成一张卡，"显示"回执和动作请求的 `item_id` 都用这个编号，由服务器展开成逐条动作。客户端不把它当普通条目：不逐条列出，不带代码。动作响应里的 `n` 和 `items` 用来显示"第 N 到 M 条（共 n 条）"；`replay` 为真时注明是重放；`receipt_where` 原样显示回执记在哪里。

### 冻结状态

`freeze_state` 按段给，取值只有"实时冻结、补建、重算版"。"未冻结"在快照里是该段 `status = missing` 加标签"未冻结"，客户端照这个映射显示。系统级的冻结状态取各段中最差的一个；冻结了几段取用户树里的 `system.frozen_sections` 和 `total_sections`。

### 证伪条件和幂等编号

- `falsify_code` 以增补 W4 为准：`below_ma20`、`underperform_pool_20d`、`downgrade_event`、`earnings_miss`。
- 幂等编号固定为 32 位小写十六进制。

### v1 有意不做：自由文字

v1 的记录弹层没有任何文字输入框。证伪条件只有四个预制短语，对应上面四个代码；请求体里不带 `falsify`（自由文字）和 `note`，所以客户端也没有文字闸。服务器照样支持这两个字段。这是有意的范围决定，不是遗漏。

### 快照和待发队列只放内存

本阶段二选一选的是"只放内存，不写入手机存储"。理由：

- 加密落地要一把放在安卓 Keystore 里的密钥，这需要一个原生插件。按上面 JDK 那一节的规矩，现在不加第三方插件；自己写 Keystore 薄层要和设备配对、指纹解锁一起设计，不该零散地先做一半。
- 不加密就落地是不行的。
- 只放内存不会留下任何可被读走的东西，是两者里出错代价小的那个。

代价要说清：应用被系统关掉之后再打开，手机上没有任何内容，要联网重新同步，飞行模式下冷启动看不到上一份快照；离线时记下的待发记录也只在内存里，关掉应用就没了；设备密钥同样只在内存里，重开要重新配对。界面上在离线提示和待发回执里都写了待发记录会丢。验收里"飞行模式下所有页面可打开"要等加密落地做完才成立。

### 今日页的字段从哪来

今日页由客户端从几个文件拼出来，见 `src/data/today.ts` 顶部的清单。`me/today.json` 照后端 B2 的字段；`me/decisions.json` 后端还没有，结构是客户端的提议（`src/contract/types.ts` 的 `UsersDecisions`）。

下面这些内容现在没有来源，页面上没有显示，也没有编：

| 内容 | 样机里的样子 | 现状 |
|---|---|---|
| 昨日复盘入口 | "昨日复盘：3 条建议到期" | `review` 恒为空，复盘的导出排在后面 |
| 失败时的处置手册链接 | "处置手册：手工补跑" | `failure.runbook` 恒为空 |
| 个人持仓摘要和个人持仓卡 | "持仓 6 只：坚定持有 5" | 比例版另走内存同步，本阶段不接 |
| 各任务应在几点完成 | 系统健康的一列 | 没有成文的定义，后端没有导出 |
| 纸面账户的持仓、成交、下次调仓 | 纸面账本的后三块 | 后端排在后面 |
| 决策日志的列表、汇总和结果栏 | 整个决策日志页 | 网关没有这几条路由，页面现在只对示例数据成立 |

## 3. 对着后端网关联调

`tests/e2e.gateway.test.ts` 把客户端的签名、配对、同步、读法、回执和动作，对着真的后端网关跑一遍。它平时跳过，设了 `QM_E2E_INFO` 才跑。网关只用临时目录里的合成数据和临时账本，只监听 127.0.0.1，不碰生产主链。

在 WSL 里（不动任何工作树，代码用 `git archive` 导出到临时目录）：

```
S=/tmp/qm_e2e_src_b2; rm -rf "$S"; mkdir -p "$S"
git -C ~/projects/quantmind archive v2/app-backend-b2 quantmind tests/v2 configs | tar -x -C "$S"
cd /tmp && PYTHONDONTWRITEBYTECODE=1 ~/miniforge3/envs/quantmind/bin/python \
  <本仓库>/mobile/scripts/e2e/gateway_harness.py "$S" 18791 18792 /tmp/qm_e2e_info.json
```

看到 `ready` 之后，在 Windows 一侧的 `mobile/` 下：

```
QM_E2E_INFO=//wsl.localhost/Ubuntu/tmp/qm_e2e_info.json npx vitest run tests/e2e.gateway.test.ts
```

最后一条用例会吊销这台测试设备，配对码也只能用一次，所以每跑一遍要重起一次网关。联调走的是本机回环上的明文 HTTP；TLS 和私有 CA 那一段由装机验证工具单独验证（`scripts/probe/`）。
