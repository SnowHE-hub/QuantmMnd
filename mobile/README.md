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

依据：《接口与权限契约》；后端的 `docs/v2/mobile_export.md`、`docs/v2/mobile_gateway.md`、`docs/v2/decision_ledger_users.md`（B3，`v2/app-backend-b3` 的 `89ccde2`）；预登记 `D1_decision_ledger.md` 文末的增补 W、W13。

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

传输层有两个实现：测试和本机联调用 `fetch`；装进手机后用原生通道（见下面"传输和配对"）。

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

### 手机上落地的东西，和它们怎么保护

原生薄层在 `android/app/src/main/java/app/qmm/client/QmVaultPlugin.java`，只用系统的 Android Keystore，没有第三方库。应用代码只认 `src/platform/types.ts` 里的四个接口；测试和桌面浏览器里用内存实现顶替（`src/platform/memory.ts`）。

| 东西 | 在哪 | 保护 |
|---|---|---|
| 设备签名密钥（P-256） | Android Keystore | 在 Keystore 里生成，不可导出。应用只拿得到公钥和签名结果。签名由原生一侧做，被签名的串不变 |
| 设备编号 | 应用私有目录 `files/vault/device.bin` | 用 Keystore 里的 AES-256-GCM 密钥加密 |
| 快照缓存 | `files/vault/snapshot.bin` | 同上。只留 24 小时：读的时候超过就删掉，不再显示，并提示。手机时间被往回拨也按过期处理 |
| 待发队列 | `files/vault/queue.bin` | 同上 |
| 配对码 | 不落地 | 只在配对那一次请求里用 |

- 文件名和保存时刻是附加认证数据：换名字、改时刻都会解密失败，失败的文件直接删掉。
- 设备被吊销（网关回 401、代号 `revoked`）时，两把密钥和 `vault/` 下的全部文件一起清掉，应用回到配对页。
- 应用数据不进系统备份（清单里 `allowBackup=false`，备份规则全部排除）；Keystore 里的密钥本来就不随备份走。
- 密钥没有绑定"每次使用都要验指纹"：同步要能在不打扰人的情况下进行。个人内容另有解锁门，见下一节。

### 个人内容的两道门

个人层的页面（我的持仓、决策日志、带个人持仓卡的今日页）要过两道门，任何一道没过都不画内容：

1. 禁止截图已经确认打开（原生 `onCreate` 默认就开，只有列为安全的页面才关）。
2. 系统确认是机主本人：指纹（只认 Class 3，二维人脸不算）或设备凭据（锁屏密码）。一次确认管 5 分钟；切到后台超过 5 分钟回来要重新确认。手机没有设锁屏密码时，这些页面一律不显示，并写明原因。

写操作之前没有再要求一次解锁（架构方案 7.1 写了这一条）。本阶段只按主控的要求做了"涉及持仓的页面"。

### 传输和配对

- 原生传输层在 `QmNetPlugin.java`：只连打包时写进去的那一个网关地址，调用方只能给 `/m/v1/` 下的路径；只走 HTTPS；证书校验用系统默认实现，不自定义信任管理器，不关主机名校验；不跟随重定向；请求体和响应体按原始字节过桥。
- 网关地址和私有 CA 在**构建时**注入，不在仓库里：
  ```
  ./gradlew.bat :app:assembleClientRelease \
    -PqmGwHost=<网关主机名或地址> -PqmGwPort=<端口> -PqmGwCa=<仓库之外的 CA 公钥证书>
  ```
  构建时生成 `network_security_config`：私有 CA 只对这一个主机生效，其余只信任系统证书，不允许明文。给的文件在仓库里、或者是私钥，构建直接失败。不给这三项时，安装包里没有网关地址，应用只看示例数据。
- 配对页：输入电脑上生成的一次性配对码（32 位十六进制）。密钥在 Keystore 里生成，只把公钥交给网关。
- 被网关以 `clock` 拒绝（手机时间与电脑相差超过 5 分钟）：页面顶上提示"手机时间与电脑相差过大"，记录留在待发队列里，时间调准后自动重发。

### 发送失败的记录（后端 Judge B2 的 BL-2；后端 B3 的 mobile_gateway.md 4.2、4.4）

`src/data/recorder.ts`。一条记录由用户确认之后就带着它的幂等编号进待发队列并落地，之后不管发几次都用同一个编号。

- 可重试的失败（连不上、超时、5xx、429、401 `clock`、响应读不懂）：留在队列里，按 5 秒、15 秒、60 秒的间隔原样重发，直到拿到确认。
- 明确的拒绝（其余 4xx，包括退路模式下同一编号内容不同的 409）：标为"没有记录"并写明原因，不再重发。
- 503 且代号是 `calendar`（服务器定不了截止时刻）：不按上面的间隔反复重发。记录留在队列里，卡片上写"服务器暂时无法确定截止时间"，等下一次同步成功之后用原编号再发一次；还是定不了就再停下。同步失败不算。
- 同一个编号、内容不同：退路模式回 409，按明确的拒绝处理；用户链模式返回第一次的结果并标重放，按已确认处理，回执上写"账本里以第一次收到的内容为准"。客户端自己从不拿旧编号发新内容，这两条只是兜底。
- 与后端文档的一处差别：4.4 说"只有 4xx（429 除外）才算被拒"。客户端把 401 `clock` 也算作可重试（时间调准之后自动重发），把 401 `revoked` 单独处理（清空）。其余 4xx 照文档算被拒。
- 网关按重放处理时（同一编号、同样内容），照常当作已确认，并注明是重放。
- 队列按顺序发，队头没有结果后面的不发；回执排在它对应的动作前面，收到确认之后才发动作。回执没有确认，动作留在队列里等；回执被明确拒绝，这张卡这一版的动作不发，标为"没有记录"。
- 合并卡只写进一部分时显示"部分写入：已记 x/y 条"，不显示成已记录，也不显示成照做。两处来源：快照里合并卡的 `my_status` 是 `部分写入`（带 `recorded_items`、`total_items`；条数自己对不上时也按部分写入显示）；动作响应里的 `batch_n`（和 `n`、`items` 的条数取最小）比卡片应有的条数少。快照里的 `my_status` 取值不设死，服务器以后标出的状态原样显示。

### 发布构建

```
export QM_KEYSTORE=<仓库之外的 keystore 路径>
export QM_KEYSTORE_PASS=<口令，只放在这个终端的环境变量里>
export QM_KEY_ALIAS=qmm            # 可不设
JAVA_HOME="/c/Program Files/Java/jdk-17" ./gradlew.bat :app:assembleClientRelease -PqmGwHost=... -PqmGwPort=... -PqmGwCa=...
```

- keystore 由站长本人生成并离线保存，例如：`keytool -genkeypair -keystore <仓库之外>/qmm-release.jks -alias qmm -keyalg EC -groupname secp256r1 -validity 9125`。口令交互输入，不写进任何文件。
- 口令只从环境变量读。没有设环境变量、keystore 在仓库里，构建都会直接失败并说明原因。
- 发布包不可调试（`debuggable=false`），不往系统日志写内容。
- keystore 丢了就只能卸载重装；手机上的缓存会丢，账本不受影响。

### 今日页的字段从哪来

今日页由客户端从几个文件拼出来，见 `src/data/today.ts` 顶部的清单。`me/today.json` 和 `me/decisions.json` 照后端 B3 的字段（`src/contract/types.ts` 的 `UsersToday`、`UsersDecisions`）。决策日志页读的就是同步下来的 `me/decisions.json`，没有示例数据：二乘二表 `summary` 现在恒为空，页面显示服务器写的 `summary_note`，不显示 0；另外写出时间窗、模式（主链加网关日志，或用户链）、没写完的批数、作废的批数，每条记录写明记在哪条链上。

下面这些内容现在没有来源，页面上没有显示，也没有编：

| 内容 | 样机里的样子 | 现状 |
|---|---|---|
| 昨日复盘入口 | "昨日复盘：3 条建议到期" | `review` 恒为空，复盘的导出排在后面 |
| 失败时的处置手册链接 | "处置手册：手工补跑" | `failure.runbook` 恒为空 |
| 个人持仓摘要和个人持仓卡 | "持仓 6 只：坚定持有 5" | 比例版另走内存同步，本阶段不接 |
| 各任务应在几点完成 | 系统健康的一列 | 没有成文的定义，后端没有导出 |
| 纸面账户的持仓、成交、下次调仓 | 纸面账本的后三块 | 后端排在后面 |
| 决策日志的二乘二表和结果栏 | "过程乘结果"四格、每条记录的结果 | 后端没有实现（增补 W6）。四格不显示，显示服务器写的说明；结果栏只写"未到期，或结果还没有导出到手机" |

## 3. 对着后端网关联调

`tests/e2e.gateway.test.ts` 把客户端的签名、配对、同步、读法、回执和动作，对着真的后端网关跑一遍。它平时跳过，设了 `QM_E2E_INFO` 才跑。网关只用临时目录里的合成数据和临时账本，只监听 127.0.0.1，不碰生产主链。

在 WSL 里（不动任何工作树，代码用 `git archive` 导出到临时目录）：

```
S=/tmp/qm_e2e_src_b3; rm -rf "$S"; mkdir -p "$S"
git -C ~/projects/quantmind archive v2/app-backend-b3 quantmind tests/v2 configs | tar -x -C "$S"
cd /tmp && QM_E2E_UC_PORT=18794 QM_E2E_CTL=/tmp/qm_e2e_ctl PYTHONDONTWRITEBYTECODE=1 ~/miniforge3/envs/quantmind/bin/python \
  <本仓库>/mobile/scripts/e2e/gateway_harness.py "$S" 18791 18792 /tmp/qm_e2e_info.json
```

看到 `ready` 之后，在 Windows 一侧的 `mobile/` 下：

```
QM_E2E_INFO=//wsl.localhost/Ubuntu/tmp/qm_e2e_info.json QM_E2E_CTL=//wsl.localhost/Ubuntu/tmp/qm_e2e_ctl npx vitest run tests/e2e.gateway.test.ts
```

账本、快照、网关状态三个目录都由脚本显式指定为临时目录（后端 B3 起没有缺省值），起之前先过后端自己的 `check_config`，账本目录落在生产数据目录下就起不来。`QM_E2E_UC_PORT` 多起一个用户链模式的网关，用来核对"同一个编号内容不同"在两种模式下的两种答复；`QM_E2E_CTL` 是控制文件，测试用它让网关在记录之后重新导出一次，再同步回来核对决策日志里有刚记的那几条。这两项不给，对应的用例跳过。

最后一条用例会吊销这台测试设备，配对码也只能用一次，所以每跑一遍要重起一次网关。联调走的是本机回环上的明文 HTTP；TLS 和私有 CA 那一段由装机验证工具单独验证（`scripts/probe/`）。
