# 设计第二轮 · 批次 3 预登记（第一部分：触感、返回键、P3-8、S12、设备脚本、D17 检查单）

2026-11-20 起草，只增不删。依据：
- 设计第二轮规格：6.3、6.4、6.5、8.1 的 G13、8.2 的 S12、8.7 的 M1–M9、第 9 节批次 3；
- 主控裁定 D17、D20；
- 批次 1 Judge 报告遗留的 P3-5（底部弹层不接系统返回键）、P3-8（刚在手机上记、还没同步的记录，序号和校验码哪里都看不到）；
- 主控 11-20 的派活：触感反馈、返回键、P3-8、S12、设备脚本、D17 检查单。

规格第 9 节批次 3 里的 3.1–3.4（决策日志时间线、健康页、设置页、动效/骨架/下拉刷新）这次没有列进派活。等主控确认以后另开第二部分，本部分不做。

## 0. 红线和不碰的东西

- `src/contract`、`src/net`、`src/native`、`src/platform`、`src/app/session.ts`、`src/data/recorder.ts`、`src/data/amounts.ts` 仍和客户端 `c78aa62` 一字不差（d2 S1 和 contract20 守着）。
- 触感的包装函数不放进 `src/native`，新建 `src/app/haptics.ts`。
- `App.tsx` 的 `isSensitive` 一行不动。

**安卓目录。** `android/` 现在和 `c78aa62` 零差异。加 `@capacitor/haptics` 以后，`npx cap update android` 会改 `android/capacitor.settings.gradle` 和 `android/app/capacitor.build.gradle`，把插件挂进去。规格 6.3 写明这是清单改动，`VIBRATE` 权限由插件自己的清单在构建时合并进来。

这两份 gradle 文件的 diff 单独提交、单独列给 Judge。主控没有明确同意改 `android/` 之前，先只提交 `package.json`、`package-lock.json` 和网页这一侧，`android/` 留到确认以后。

## 1. 依赖：`@capacitor/haptics` 8.0.2（主控已批）

npm 官方登记的信息（11-20 23:20 用 `npm view` 查）：
- `dist.integrity`：`sha512-c2hZzRR5Fk1tbTvhG1jhh2XBAf3EhnIerMIb2sl7Mt41Gxx1fhBJFDa0/BI1IbY4loVepyyuqNC9820/GZuoWQ==`
- `dist.shasum`：`821d2687b81ff8855327273314d0d146476f069f`
- `dist.tarball`：`https://registry.npmjs.org/@capacitor/haptics/-/haptics-8.0.2.tgz`
- `peerDependencies`：`@capacitor/core >=8.0.0`（现有 8.6.0）；许可 MIT。

装法：`npm install --save-exact @capacitor/haptics@8.0.2`。装完核对 `package-lock.json` 里这个包的 `integrity` 和上面一字不差。

测试（G13 补全）：
- `package.json` 里写的就是 `8.0.2`，前面不带 `^`、`~`；
- lock 里 `version` 是 8.0.2、`integrity` 等于上面这串、`license` 是 MIT；
- 应用代码只在 `src/app/haptics.ts` 里引用这个包。

## 2. 触感（规格 6.3、6.4）

**包装函数** `haptic(kind)`，`kind` 取 `'light' | 'success' | 'warning'`：
- 非原生环境（浏览器、测试，`Capacitor.isNativePlatform()` 为假）什么都不做；
- 调用失败静默忽略，返回值不给调用方用，绝不影响记录流程；
- 用 `Capacitor.isNativePlatform()` 判断原生环境，`Capacitor` 从 `@capacitor/core` 取，不经过 `src/native`；
- 测试里通过一个可注入的实现替身记录调用。

**调用点只限规格 6.3 表里列出的确认动作：**

| 时机 | 调用 |
|---|---|
| 点“记录”展开、点三个选项之一 | light |
| 记录被电脑确认（回执变成 sent） | success；提交那一下不给 |
| 离线时记下（回执变成 queued） | light |
| 被拒绝 | warning |
| 眼睛切换 | light |
| 分段控件（纸面的全部/一档/二档/三档）、顶栏子页切换 | light |

- 开关行的保存成功（规格 4.10）、下拉过阈值（6.2）分别属于设置页和下拉刷新，在批次 3 第二部分里做，这里不加。
- 十字线移动、滚动、普通导航都不给。

**测试（新文件 `tests/haptics3.test.tsx`）：**
- 包装函数：非原生环境不调实现；实现抛错时不往外抛。
- 每个调用点各一条，断言调用序列：
  - 点“记录”展开：light；
  - 点选项：light；
  - 确认：success，并且提交那一下没有 success；
  - 离线：light，没有 success；
  - 被拒：warning；
  - 眼睛：light；
  - 分段：light；
  - 子页切换：light。
- 十字线移动、切底部标签不调。
- 源码断言：应用代码里调 `haptic(` 的文件只有预期那几个，不扩散。

## 3. 系统返回键（P3-5、规格 6.5、M7）

不加依赖，用浏览器历史（`history.pushState` 加 `popstate`）。

在 Capacitor 安卓壳里，系统返回键默认先让 WebView 后退，历史退到头才退出 App。所以：
- 打开弹层或进入二级页（个股详情）时压一层历史；
- 返回键触发 `popstate`，先关最上面的弹层，没有弹层就退出二级页；
- 一级页上历史已经退到头，系统让 App 退到后台。

实现：
- `ui.tsx` 的 `Sheet` 打开时 `pushState({ qmSheet: id })`，收到 `popstate` 时关闭。用别的方式关闭（点遮罩、下拉、“知道了”、Esc）时自己 `history.back()` 消掉那一层，避免历史里留下空层。
- 个股详情同理：进入时压一层，返回键退出详情；用页面上的返回按钮退出时也消掉那一层。
- 多层叠加时只关最上面那层。

测试（jsdom 里用 `window.history.back()` 加派发 `popstate` 模拟）：
- 弹层打开时按返回：弹层关闭，焦点回到原按钮（M7）。
- 用“知道了”关闭以后历史深度回到打开前。
- 个股详情页按返回回到原来的列表页；在详情页上打开弹层再按返回，只关弹层，还停在详情页。
- 一级页上按返回，App 不做任何事（交给系统）。

真机上按返回键退到后台，列进 D17 装机检查单。

## 4. P3-8：刚在手机上记、还没同步的记录，序号和校验码

规格 4.14.1 把序号、哈希从卡片上去掉了。批次 1 的 Judge 指出，结果是刚在手机上记、还没同步的那条，用户在任何页面上都看不到它的序号和校验码，没法和电脑那边对。

补法：
- 决策日志（记录 · 日志）里“刚在手机上记的”那几条，各自可以点开“详情”底部弹层。D21 规定这个弹层写的是用户的话，不带 `data-raw`，要过禁词扫描。
- 弹层里列四项：记录编号（`record_id` 或回执里的序号）、校验码（回执里的 `hash` 前 10 位）、记下的时间、状态（待提交 / 已记录 / 被拒绝）。
- 卡片本身仍然不显示这些（4.14.1 不变）。
- 先读 `Decisions.tsx`、回执的数据结构，确认字段名，再写测试。字段名如果和这里写的不同，以代码为准，在实施补记里写明。

测试：
- 离线记一条以后，决策日志里有这条；
- 点开详情能看到编号和校验码，弹层没有 `data-raw`；
- 卡片和日志列表本身仍然看不到编号和哈希。

## 5. S12：正式构建不含示例数据（D20）

**目标。** `npm run build` 的产物 `dist/` 里搜不到：
- 示例股票名：“示例”加数字；
- 合成代码：fixtures 里 `exCode` 生成的那批代码，以及 `688000.SH`、`300000.SZ`、`000000.SZ` 这三个样例代码；
- 示例金额：示例持仓金额版里的那些金额字符串；
- 文字“示例场景”“示例数据”；
- 样例块里的特征串，例如 `full_index_name` 原文、`paper_s1.json` 的特征数字。

**做法：**
1. 先构建一次，扫一遍，看现在 `dist/` 里有哪些示例内容、从哪里进来的（`fixtures/` 被 `App.tsx` 的示例模式静态引用）。
2. 用构建时的常量把示例模式整个裁掉。
   - 正式构建只有联网模式；`main.tsx` 或 `App.tsx` 的入口按 `import.meta.env.VITE_QM_EXAMPLE`（或 `MODE`）决定渲染示例还是联网。
   - 正式构建时示例分支是死代码，`fixtures/` 不进包。
   - 开发、测试照旧可以用示例。
   - 如果要改 `App.tsx`，只改入口分发那几行，diff 单列给 Judge。
3. 新测试 `tests/s12build.test.ts`：只在 `dist/` 存在、并且是新构建时跑，读 `dist/assets/*.js` 逐项搜上面那些串，一处都不许有。另外核对 `check:sdk` 通过。
   - 这条测试依赖构建产物，放进单独的脚本 `npm run check:s12`：先构建，再扫描。不进 vitest 全量，避免全量依赖构建。

**风险。** 示例模式现在是应用的默认入口（没有配对时显示示例？以代码为准）。裁掉以后，正式包第一次打开会进配对页。先读入口代码，确认现有行为后在实施补记里写明，必要时先停下问主控。

## 6. 设备脚本适配新导航和新判断逻辑（D20）

`scripts/device/check_secure.mjs`、`check_c5.mjs`、`check_live.mjs`、`check_alarm.mjs` 是在批次 1 之前写的，有三处跟不上：
- 用的是旧的标签名和子页名（批次 1 改了导航名）；
- 用的是旧的页面文案；
- D16、D19 改了禁截图的判断。

改法：
- 每个脚本逐条对照现在的导航（今日、持仓、记录、记分、我，以及各自的子页）和判断：禁截图只看屏幕上有没有个人内容；持仓页眼睛不解除禁截图；今日页总市值默认藏着。
- 选择器优先用 `data-testid`，不靠文案。
- 脚本只对 `emulator-` 开头的序列号运行，这一条不变。
- 本机不跑模拟器（规矩：不碰模拟器和真机），脚本改完只做静态检查：`node --check` 语法检查；另写一份测试，断言脚本里用到的 testid 都在 src 里真实存在、用到的标签名都在 `App.tsx` 的导航里。
- 真跑留给 Judge 复核时在模拟器上进行。

## 7. D17 装机检查单（整理；第二轮 2.2 预登记 16.8 的三条并进来，往后追加）

1. 窄带和净值图的宽度跟着屏幕走，转屏后重新量宽（`ResizeObserver`）。
2. 系统高对比度（`forced-colors`）下，回撤面积是 45° 斜线纹理，刻度和线都看得见。
3. 360 宽下回撤窄带两个刻度完整，读数名字换行不截断（P2-3、P3-24 在 WebView 里再看一次）。
4. 触感：HyperOS 上强度可以接受；系统关掉触感后 App 不振动（M9）；记录确认时有成功触感，离线记下只有轻触感（M5）；眼睛切换有轻触感（M6）。
5. 系统返回键：有弹层先关弹层，在个股详情回上一级，在一级页退到后台（M7、6.5）。
6. 禁截图：四个设备脚本在真机上再跑一遍（D19、D16 的判断）。
7. 正式包第一次打开进配对页，没有任何示例内容（S12）。
8. 个股涨跌幅卡、记分牌进度轨道在 360 宽真机上不溢出、刻度不重叠。

## 8. 提交顺序（分小步，每一小步能单独验收）

1. 本预登记。
2. 依赖：`package.json`、`package-lock.json`，加 G13 测试。`android/` 等主控确认。
3. 触感包装函数和调用点，加测试。
4. 返回键（P3-5），加测试。
5. P3-8，加测试。
6. S12：入口分发、构建扫描脚本、测试。
7. 设备脚本，加静态测试。

全量测试和构建只在悉尼 05:00 以后、00:30 以前跑；00:30–05:00 只写预登记、代码和单文件测试。每一小步过了，按“全量（两克隆并发 3 轮）、`tsc`、构建、`check:words`、`check:sdk`”验收。

## 9. 主控裁定 D27（2026-11-21 凌晨，只增不删）

- **安卓目录：** 批准为接入 `@capacitor/haptics` 修改 `android/`。只允许 `npx cap update android` 生成的改动（`capacitor.settings.gradle`、`app/capacitor.build.gradle` 等），以及插件清单合并带来的 `VIBRATE` 权限。单独提交，完整 diff 单列给 Judge，不顺带改别的原生文件。
  - 用 `cap update` 而不是 `cap sync`：只更新插件，不往 `android/app/src/main/assets` 里拷网页产物。
  - 提交前核对 `git diff --stat -- mobile/android`，只能出现 Capacitor 生成的那几份文件。
- **范围：** 批次 3 包含规格 3.1–3.4（决策日志时间线、健康页、设置页、动效/骨架/下拉刷新）。第 0 节开头说“等主控确认以后另开第二部分”，这句作废。
- **顺序：** 返回键（P3-5）→ P3-8 → 3.1–3.4 → S12 → 设备脚本。设备脚本依赖最终界面，放在最后。第 8 节的提交顺序按这个调整。3.1–3.4 动手前另写预登记（第二部分），逐页写验收项。
- **体积：** 批次 3 的预算是相对 `0e4106c`，JS gzip 增量不超过 20 KB。`0e4106c` 的基线现在还没量，下一次构建（悉尼 05:00 以后）时量出来记在这里；`49dfa89` 是 185,096 字节。每一步提交后都量一次；超出预算先报告，并考虑按页拆分加载。

## 10. 实施补记（只增不删）

- **安卓（`06c87fc`）：** `npx cap update android` 第一次失败，因为 `android/app/src/main/assets/` 不存在（这个工作树从没同步过网页产物）。先建了这个目录（被 git 忽略）再跑，就成功了。
  - 被跟踪的改动只有 `capacitor.settings.gradle`（+3 行）和 `app/capacitor.build.gradle`（1 行）。
  - `cap update` 顺带生成的几样都被忽略：`assets/` 下的网页拷贝和两份 json、`res/xml/config.xml`、`capacitor-cordova-android-plugins/`。提交前已删掉，工作树回到原样，构建时 `cap sync` 会重新生成。
  - 插件清单 `node_modules/@capacitor/haptics/android/src/main/AndroidManifest.xml` 只声明了 `android.permission.VIBRATE`。
- **返回键（`ac2f456`）：** 测试里等返回键生效一律按条件等，不用固定毫秒。第一版用固定 40 毫秒，在全量负载下失败过一次。
- **P3-8：**
  - 第 4 节写的“校验码取前 10 位”改成前 8 位：回执类型的注释写的就是“哈希前 8 位”，同步下来的日志详情弹层也是取 8 位，两边对得上。
  - “记录编号”就是回执里的 `seq`。
  - 详情弹层另写状态和“电脑记下的时间”（北京时间）。还没发到电脑的那条，照实写没有序号和校验码。

## 11. 复核（49dfa89）后的 P3-42、P3-43（只增不删；先于测试提交）

- **P3-42：** `haptic()` 吞掉异步失败，要有专门的断言，不靠测试框架对未处理拒绝的检测。做法：让替身返回一个带 `catch` 的对象，`catch` 是间谍函数；断言 `haptic()` 恰好调了一次 `catch`，传进去的是函数，并且调用这个函数不往外抛。去掉 `.catch(...)` 的变异要变红。
- **P3-43：** 把每个文件里 `haptic(` 的调用次数写死：
  - `components/TodayCard.tsx` 5 次：展开、选项、确认、离线、被拒；
  - `components/money.tsx` 1 次；
  - `components/paperchart.tsx` 1 次；
  - `components/ui.tsx` 1 次。
  名单外的文件出现调用，或者名单内的文件多一处、少一处，都要变红。

## 12. 体积基线（D27，只增不删）

`dist/assets/*.js` 的 gzip 总大小，用 node zlib 9 级压缩量：
- `0e4106c`（批次 3 预算的起点）：185,084 字节。
- `3f8d471`：185,625 字节，增加 541 字节。预算是 20 KB（20,480 字节），还剩约 19.9 KB。
