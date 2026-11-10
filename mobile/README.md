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
npm test                       # 单元测试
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

依据：《接口与权限契约》、后端的 `docs/v2/mobile_export.md`、预登记 `D1_decision_ledger.md` 文末的增补 W 和 W13。

### 快照怎么读

- 入口是 `latest.json`，文件路径是 `<数据日>/<树>/<文件>`。
- 每个文件的原始字节原样保存，用来以后在电脑上复算哈希和摘要。解析只用于显示，任何地方都不重新序列化再存。
- 每个文件过三道检查：是不是合法的 JSON；外层九个字段合不合契约；内层 `data` 合不合这个文件的结构（`src/contract/validate.ts`，手写，没有引入依赖）。任何一道不过，这个文件按失败显示并写明是哪个字段，不去猜内容。页面外面另有错误边界，渲染出错时显示失败态，不白屏。
- **本阶段没有复算哈希链**（`latest.json` → `index.json` → `manifest.json` → 文件）。接真网关时要补。

### 陈旧怎么判

手机用自己的时钟和随快照下发的交易日历（`judge/calendar.json`）算出"现在已经收盘的最近一个交易日"，口径与后端的 `latest_closed` 相同：北京时间 15:00 之后当天才算收盘。然后：

| 情形 | 显示 |
|---|---|
| 数据日早于"服务器写的应到日"和"手机算的应到日"中较晚的那个 | 陈旧，按钮置灰 |
| `status` 是 `ok`，但 `as_of` 或 `expected_as_of` 为空 | 未知，不显示内容 |
| 手机上没有日历，或日历已经过了最后一天 | 未知，不显示内容 |
| 数据日晚于手机算的应到日（手机时间多半不对） | 未知，不显示内容 |

所以家里电脑关机几天，手机上那份两个日期相等的旧快照会显示为陈旧。

### 陈旧页上的记录（主控裁决）

- 已过截止的卡（`recordable.can = false`）：可以点"仍要记为 late"。
- 陈旧页上还没过截止的卡（`can = true`）：按钮置灰，提示"数据未更新，等更新后再记"，没有别的入口。
- 任何一次提交，都先对这张卡当前显示的这一版发"显示"回执并等到确认，再发动作。回执没发成不挡记录。

### 合并卡

`research/paper_orders.json` 的 `data.card_id`（`card:<D>:<段>`）就是合并卡的编号。客户端把它显示成一张卡，"显示"回执和动作请求的 `item_id` 都用这个编号，由服务器展开成逐条动作。客户端不把它当普通条目：不逐条列出，不带代码，回执显示"第 N 到 M 条（共 n 条）"。

### 冻结状态

`freeze_state` 按段给，取值只有"实时冻结、补建、重算版"。"未冻结"在快照里是该段 `status = missing` 加标签"未冻结"，客户端照这个映射显示。系统级的冻结状态取各段中最差的一个。

### 证伪条件和幂等编号

- `falsify_code` 以增补 W4 为准：`below_ma20`、`underperform_pool_20d`、`downgrade_event`、`earnings_miss`。
- 幂等编号固定为 32 位小写十六进制。

### v1 有意不做：自由文字

v1 的记录弹层没有任何文字输入框。证伪条件只有四个预制短语，对应上面四个代码；没有 `falsify`（自由文字）和 `note` 两个字段，请求体里不带它们，所以客户端也没有文字闸。这是有意的范围决定，不是遗漏。

### 快照和待发队列只放内存

本阶段二选一选的是"只放内存，不写入手机存储"。理由：

- 加密落地要一把放在安卓 Keystore 里的密钥，这需要一个原生插件。按上面 JDK 那一节的规矩，现在不加第三方插件；自己写 Keystore 薄层要和设备配对、指纹解锁一起设计，不该零散地先做一半。
- 不加密就落地是不行的：快照里有个人持仓的代码和比例。
- 只放内存不会留下任何可被读走的东西，是两者里出错代价小的那个。

代价要说清：应用被系统关掉之后再打开，手机上没有任何内容，要联网重新同步，飞行模式下冷启动看不到上一份快照；离线时记下的待发记录也只在内存里，关掉应用就没了。界面上在离线提示和待发回执里都写了这一点。验收里"飞行模式下所有页面可打开"要等加密落地做完才成立。

### 今日页的字段从哪来

后端目前没有"今日"这个文件（属于 `users/` 树，下一阶段做）。今日页由客户端从现有文件拼出来，见 `src/data/today.ts` 顶部的清单。`users/u01/today.json` 和 `users/u01/decisions.json` 的结构是客户端的提议（`src/contract/types.ts` 的 `UsersToday`、`UsersDecisions`），等后端定稿后对齐。

下面这些内容现在没有来源，页面上没有显示，也没有编：

| 内容 | 样机里的样子 | 缺什么 |
|---|---|---|
| 不需要你做的事里的个人持仓摘要 | "持仓 6 只：坚定持有 5" | `users/` 树 |
| 空状态的原因清单 | "持仓 6 只都是坚定持有""没有被触发的证伪条件" | 现在只能写出"不是调仓日"（来自 `paper_orders.json` 的 `context`）和个人层有没有待决定行 |
| 昨日复盘入口 | "昨日复盘：3 条建议到期" | 复盘的导出 |
| 失败时的处置手册链接 | "处置手册：手工补跑" | 健康摘要里没有这个字段 |
| 产物是否"晚到" | 顶栏的"晚到"标记 | 后端只给了"是否晚于结果可见"。页面如实写到齐时刻和到齐时离结果可见还有多久，不自己判断算不算晚 |
| 各任务应在几点完成 | 系统健康的一列 | 没有成文的定义，后端没有导出 |
| 纸面账户的持仓、成交、下次调仓 | 纸面账本的后三块 | 后端排在后面 |
| 决策日志的结果栏 | 1、5、20 日超额等 | 打分结果的导出 |
