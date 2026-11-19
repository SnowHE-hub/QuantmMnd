# 设计第二轮 · 批次 2.1 预登记：图表依赖和图表基础件

日期：2026-11-17。分支 `v2/app-design-r2`，起点 `03f20d6`（批次 1 全部通过）。
依据：《设计第二轮规格（2026-11-16）》第 5 节（5.2 的读数、十字线、表格视图，5.6 通用规定，5.7 图表库）、第 9 节批次 2 的 2.1；8.5 的 G10、G11、G13、G14。
这份预登记在写代码之前提交。验收由独立 Judge 做。

## 1. 范围

只做 2.1：

1. 加两个依赖：`d3-scale` 4.0.3、`d3-shape` 3.2.1（用户已批准）。
2. 图表基础件：坐标（x、y 比例尺和刻度）、常驻读数行（图例即读数）、十字线和触摸读数、"查看数字"表格视图，以及把它们组合在一起的一个折线图外壳。

不做：

- 2.0（契约校验三处）、2.2（纸面图）、2.3（个股涨跌幅）、2.4（记分牌轨道）：等 S1 合入后另行通知。
- 任何页面上都不放图。示例数据要由后端导出代码生成（外部评审 7.3），2.2 接 S1 数据时再放。
- `@capacitor/haptics`：批次 3 再装。
- 第 7 节红线：`isSensitive`、`useSecureScreen`、`useUnlock`，以及 `contract/`、`net/`、`native/`、`platform/`、`app/session.ts`、`data/recorder.ts`、`data/amounts.ts`，一行不改。

## 2. 依赖

- 在 `D:\qm_mobile_design\mobile` 下运行 `npm install --save-exact d3-scale@4.0.3 d3-shape@3.2.1`。项目的 `.npmrc` 已有 `save-exact=true`。
- `package.json` 里两个版本号写死，不带 `^` `~`；`package-lock.json` 里每个新包都有 `integrity`。
- 预计的传递依赖（规格 5.7）：`d3-array`、`d3-color`、`d3-format`、`d3-interpolate`、`d3-path`、`d3-time`、`d3-time-format`、`internmap`。装完对比 lock 文件，把新增的包和版本号全部列进交回。
- 不装 `@types/d3-scale`、`@types/d3-shape`：它们不在批准范围里。改为在 `src/types/d3.d.ts` 手写用到的那几个函数的类型声明（`scaleLinear` 的 `domain`、`range`、`nice`、`ticks`，`line` 的 `x`、`y`、`defined`）。
- `scripts/check_no_analytics.mjs` 的运行时白名单 `ALLOWED_RUNTIME` 加上这两个包名。脚本里写着"加任何一个新依赖都要先改这里"，这一处改动单列给 Judge 看。

## 3. 文件和接口

新文件 `src/components/linechart.tsx`。只用 `scaleLinear`、`line`；React 直接画内联 SVG，颜色全部用令牌类名，深浅两套跟着 CSS 变量走，JS 里不读颜色。

| 件 | 做什么 |
|---|---|
| `xTickIndices(n)` | x 轴刻度的下标：首、尾、两个三等分点，去重（规格 5.2） |
| `yScale(values, top, bottom, opts)` | 一个 y 轴：`scaleLinear().nice()`，4 到 5 条取整刻度；可以强制包含某个值（例如 1.0、0） |
| `nearestIndex(px, n, x)` | 手指的横坐标吸附到最近的日期下标 |
| `LineChart` | 一张图：网格 → 参考线 → 虚线、细线 → 实线 → 线尾圆点 → 十字线（规格 5.2 的画图顺序）。只有一组 y 刻度。实线 2px；虚线 1.5px、`5 4`；细线 1px；线尾圆点半径 4（直径 8），外圈 2px `surface`。空值断线（`defined`）。触摸区域是整个绘图区，`touch-action: pan-y`；不出浮动提示框；没有入场动画 |
| `Readout` | 读数行：日期（`MM-DD 周X`）+"· 最新"或选中的那天；每个系列前面是一小段线（实线、虚线、细线），名字和数值都是 `ink`，表头 `faint`，`t5`、`tabular-nums`。数字不用系列色 |
| `ChartTable` | "查看数字"：文字按钮，默认收起；最新的在上；表头固定；表体最高 240、内部滚动；行数等于数据点数 |
| `SeriesChart` | 把读数、图、表组合起来，共用同一个"选中的那天"。没有触摸时读数是最后一天；按下或滑动时十字线吸附最近的日期，读数跟着变；手指离开后停在那一天，3 秒后回到最新；svg 可以聚焦，左右方向键移动十字线，Esc 回到最新；只有 1 个点时不画图，只显示读数 |

读屏：`<svg role="img">`，`aria-label` 是调用方给的一句话摘要；没给时由各系列最新值拼出，结尾写"逐日数字见下方查看数字"。

## 4. 演示页（开发用，不进正式包）

- 新增 `chart-demo.html` 和 `src/demo/ChartDemo.tsx`。用一个确定的合成数据生成器，造三档账户、同色虚线对照和基准，标"示例（合成数据）"。
- 正式构建只有 `index.html` 一个入口，应用代码也不引用演示页，所以不进 `dist`。用构建后在 `dist` 里搜演示页的标记字串来核对。
- 浏览器截一张演示图，深浅各一张，放在 `D:\MCS_26S2课程资料\quantmind\外援产出\设计第二轮批次2截图\`。

## 5. 测试（新文件 `tests/chart21.test.tsx`，只用合成数据）

| # | 查什么 |
|---|---|
| A1 | 坐标：`xTickIndices` 是首、尾和三等分点；y 刻度 4 到 5 条、等步长、取整，覆盖全部数据；可以强制包含 1.0 |
| A2 | 每张图恰好一组 y 刻度（`[data-axis=y]`），没有画在右侧的第二组 |
| A3 | 线：实线 `stroke-width=2`、虚线 1.5 加 `5 4`、细线 1；颜色类是 `stroke-s1` 到 `stroke-s4` 或 `stroke-s-neutral`；虚线和同一系列的实线同色 |
| A4 | 线尾圆点和十字线上的圆点：半径不小于 4，外圈 2px `stroke-surface` |
| A5（G11） | 图里每个 `text` 和读数行里每个文字元素，颜色类只来自 `ink`、`sub`、`faint`；整张图和读数行里没有 `text-s*`、`fill-s*` 写在文字上 |
| A6 | 读数：默认是最后一天，写"· 最新"，数值等于各系列最后一个数；身份靠线段，线段的颜色类和图里那条线相同 |
| A7 | 触摸：在绘图区按下或移动，吸附到最近的下标；十字线出现；读数换成那一天、不再写"最新"；松手后停在那一天，3 秒后回到最新（假时钟） |
| A8 | 键盘：svg 有 `tabIndex=0`；左右方向键移动一格，到头停住；Esc 回到最新 |
| A9 | 表格：默认收起；行数等于数据点数；最新的在第一行；表头 `sticky`；表体 `max-h-[240px]` 加 `overflow-y-auto`；每一格等于数据（同样的小数位） |
| A10 | 无障碍和交互约束：`role=img`、`aria-label` 非空；绘图区有 `touch-pan-y`；页面上没有 `role=tooltip`；没有 `animate-`、`transition` 类 |
| A11 | 边界：空值断线（路径里有两段 `M`）；只有 1 个点时不画 svg，只有读数 |
| A12（G13） | `package.json`：`d3-scale` 是 `4.0.3`、`d3-shape` 是 `3.2.1`，不带 `^` `~`；没有 `d3`、`recharts`、`echarts`、`chart.js`、`uplot`；这一批还没有 `@capacitor/haptics`；lock 里两个包的版本和 `integrity` 都在 |
| A13 | 深浅两套：用到的颜色令牌（`s1`–`s4`、`s-neutral`、`line`、`axis`、`faint`、`surface`、`ink`）在 `index.css` 的浅色块和深色块里都有定义；源码里没有十六进制颜色（T4 已管） |
| A14 | 演示页不进正式包：应用代码（`src/` 下除 `demo/` 以外的部分）不引用 `demo/`；构建后 `dist` 里搜不到演示页的标记字串（构建时手工核对，结果写进交回） |

每条都先在新代码还没写的时候跑，确认失败（模块不存在），再写实现。

## 6. 改动的原有测试

- `tests/d2.test.tsx` 的 T6：`text-micro` 的白名单加上 `components/linechart.tsx`（图表刻度）。规格 8.1 T6 原文就是"只出现在图表刻度、底部导航、Tag 三个组件里"，批次 1 是因为还没有图表刻度才只列了两个文件。这是唯一一处改动，不放宽别的断言。
- T8（透明度）不改：2.1 不画面积，不用不透明度。

## 7. 验证

- 全量 `vitest`：LF 工作树和 `core.autocrlf=true` 的新克隆各跑一遍。
- 每个提交单独跑 `tsc -b --force`。
- `npm run build`；`check:words`、`check:sdk`。
- 构建体积：应用代码还没引用图表件，打包器会把它们去掉，所以 2.1 的 `dist` 体积应当几乎不变，把数字写进交回。G14 的"增加 ≤ 30 KB"在 2.2 把图接进页面时才真正测得到。
- 红线：`git diff 03f20d6 -- src/contract src/net src/native src/platform src/app/session.ts src/data/recorder.ts src/data/amounts.ts` 为空；`isSensitive` 由 S2 测试守着。

## 8. Judge 复核后的修订（2026-11-20，只增不删）

依据：《设计第二轮批次 2.1 · Judge 验收》（有条件通过）。两条 P2、四条 P3 全部修，每条补测试；每条测试先在 `0bf3e14` 上跑出失败（P2-2 用变异 B6 证明），再修。

| # | 问题 | 改法 | 测试 |
|---|---|---|---|
| P2-1 | 读数行每行一个独立的 grid，列宽各算各的，表头和数值不在一列上 | 整个读数只用一个 grid（列模板 `minmax(0,1fr) repeat(N, auto)`）。日期占满一行（`col-span-full`）；表头和每一行的外层用 `display: contents`，单元格直接放进同一个 grid，所以同一列的宽度一样。不用 `subgrid`（目标 WebView 是 chrome87，不支持） | jsdom：每个表头格、数值格最近的 grid 祖先是同一个元素，行的外层是 `contents`。浏览器 360 宽和 412 宽，深浅两套：表头“账户”“对照”的右边缘和下面各行数值的右边缘相差 ≤ 1px；“基准”的数值落在“账户”列 |
| P2-2 | G2 的测试抓不住不带 `data-axis` 的第二组 y 刻度（变异 B6） | 只改测试。A2 加一条：svg 里每个 `text` 要么在 `[data-axis=x]` 里，要么 `x < PAD.left` | 在当前实现上做变异 B6（右侧加一组不带 `data-axis` 的刻度），A2 变红；去掉变异后通过 |
| P3-1 | 深色下表格纵向滚动时，滚动条盖住最右边表头的一角 | 滚动容器加 `scrollbar-gutter: stable` 和右内边距 `pr-2` | 类名断言；浏览器里量：最右边表头的右边缘离滚动容器内容区右边缘 ≥ 8px |
| P3-2 | 竖向滑动时，按下就选中了某天，浏览器随后发 `pointercancel`，读数停 3 秒 | 触摸笔（`pointerType` 是 `touch` 或 `pen`）按下时只记下起点，不选中；横向移动超过 6px、并且横向位移大于竖向时才开始选中。鼠标照旧按下就选中。`pointercancel` 时立即回到最新，不进 3 秒停留 | 触摸按下：读数不变；竖向移动 20px：读数不变；横向移动 10px：选中。选中之后来一个 `pointercancel`：立即回到“最新”（不等 3 秒）。鼠标按下仍然立即选中（原有 A7 不改） |
| P3-3 | `yScale` 在几种刻度数都凑不出 4–5 条时退回 `fit(4)`，条数可能不在 4–5 之间 | 回退改成手算：从小到大试取整步长（1、2、2.5、5 乘 10 的幂），取第一个刻度数不超过 5 的步长；不足 4 条时往下、往上交替补一格，直到 4 条。刻度值用 `toPrecision(12)` 去掉浮点尾巴 | 极端区间：很窄（1.00001–1.00002）、跨零、全相等（含全是 0）、很宽（0–1e6）、很小的负区间；外加一组按数量级和起点扫过的区间（几千组）。每组都要求 4–5 条、等步长、覆盖数据、刻度在域的两端 |
| P3-4 | Tailwind 扫到 `src/demo/`，演示页的类名进了正式 CSS | `tailwind.config.js` 的 `content` 加 `'!./src/demo/**'` | 配置断言；构建后核对：只在演示页出现的类名在 `dist` 的 CSS 里搜不到 |

验证照旧：每个提交 `tsc -b --force`；全量 `vitest`（LF 工作树和 `autocrlf=true` 新克隆）；`npm run build`；`check:words`、`check:sdk`；红线零改动。
