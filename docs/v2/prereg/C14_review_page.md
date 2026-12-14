# C14 预登记：复盘页（`research/review.json` 真正导出，手机按方案 5.4 画出来）

- 日期：2026-12-13。分支 `v2/c14`，接在 `v2/c13` 的末端 `85c94d5` 后面。**本文件在写任何 C14 代码之前单独提交**，之后只在文末追加，不改前文。
- 依据：《QuantMind 手机 App C13–C17 开发规格与主控裁定 20261212》的“总原则”“C14”两节和文末“主控裁定：C13 交付以后”；《产品与页面方案 v2》4.2（通用状态和措辞）、5.4（复盘页的区块顺序和状态表）；《主控裁决补充》D3'（金额不进账本、推送、日志、截图、文档）。
- 合同和包边界白名单的增补另在 `D1_decision_ledger.md` 写“事后改动 31”（同一个提交，只增不改）。账本的 schema 不改：C14 不往账本写任何新事件。
- 范围：只做规格写明的最小版本。规格里没有写的，列在第 10 节“后续项”，这次不做。
- 写本文件之前看过的：`quantmind/v2/postmarket/{review,evaluate,market,attribution}.py`、`postmarket.yaml`；`mobile_export` 的 `build.py`（`review_doc` 恒给 missing 的地方，原因常数 `NO_REVIEW`）、`core.py`、`sources.py`、`whitelist.py`；`tests/v2/test_mobile_export.py` 的包边界白名单（`PKG_ALLOWED_*`，D1 28.10–28.16）；`mobile_holdings/task.py`、`actions.py`；`decision_ledger/privacy.py`；网关 C13 加路由的那一处；手机端 `pages/Review.tsx`、`App.tsx`、`fixtures/b5.ts` 和断言“今日页没有复盘子页”的几条测试。**没有**打开、列出或创建 `~/.local/share/quantmind/personal/`，没有碰任何真实的持仓库、账本或评分文件，没有读 U16 的任何产物，没有打开 holdout8 和 `llm_external/ledger`。

## 0. 为什么要分两步（导出包不能直接导入复盘模块）

规格说“导出时调用 `postmarket.review` 现有的函数”。导出包受包边界约束（D1 28.5–28.16）：`review.py` 在模块顶层导入 `postmarket.attribution`（它导入 `holdings.valuation`）和 `exits.schema`，取默认数据源时还会导入 `api_analytics`、`assistant`、`exits.providers`。这几个前缀都在 `PKG_BANNED` / `PKG_RUN_PREFIXES` 里，28.11 的传递导入检查和“跑完之后 `sys.modules` 全表”的检查都会红；放宽它们等于拆掉包边界。

所以分两步，导出包本身**不导入**复盘的任何模块：

1. **生成（新模块 `quantmind/v2/postmarket/public.py`）**：调用 `review.py` 现有的四个函数，只算公开部分（不传账户、不给持仓库），把结果压成第 2 节的 `pr-1` 产物，写到 `<数据根>/v2/postmarket/review/<d>.json`。这是一个单独的一次性命令 `python -m quantmind.v2.postmarket.public --date <d>`。
2. **导出（`mobile_export/build.py` 的 `review_doc`）**：只读这份产物（和读别的生产产物一样），逐个字段过类型、范围和形状检查，补上固定文字，写成 `research/review.json`（第 3 节）。

第四块（持仓盈亏归因）是个人内容，不进共享的研究层：放在站长持仓的一次性任务（`mobile_holdings`，已经只读地打开持仓库）里，写成内存文件系统上的 `users/u01/review_attribution.json`，网关新路由只给站长（第 4 节）。

“生成”这一步什么时候跑：本轮**不改 crontab、不接进夜间脚本**，文档里写清命令和先后（先生成，再导出）。由谁、何时接进夜间流程是要主控裁定的事（第 11 节）。没有产物的那一天，导出照实写缺失（第 3.3 节）。

## 1. 四个公开部分各取哪个函数、哪个字段

`deps` 由 `public.default_deps()` 构造：`PMDeps(cfg=load_cfg(), ref=load_refdata(), store_fn=None)`，其余数据源用 `review.py` 的缺省值。**不给 `store_fn`、不传账户**：`suggestions_section`、`watch_section` 在没有账户时不碰持仓库（`review.py` 第 210、293 行的条件），`attribution_section` 根本不调用。决策日 `d`：命令行给的日期经 `review._trading_day` 落到最近的交易日（非交易日往前落），产物里同时记 `requested` 和 `date`。

| 区块 | 函数 | 取的字段（其余一概不取） |
|---|---|---|
| 一、昨日建议的事后对错 | `suggestions_section(deps, None, d)` | `by_horizon[i]` 的 `horizon_td`、`decided`、`status`（交易日历不够时 missing）；`premarket` 的 `status` 和 `summary.n`、`summary.hits`；`formal` 的 `status` 和 `summary.n`、`summary.hits`。持仓诊断块（`holdings`）在没有账户时不算，固定写成 `personal`（第 2 节）。逐只股票的 `rows`、超额收益、代码一概不取 |
| 二、信号命中 | `hitrates_section(deps, d)` | `decided`、`horizon_td`；`pillars` 的 `status`、`nearest_earlier_score_date`、`rows[]` 的 `pillar`、`n`、`hits`、`base_n`、`base_rate`；`agents` 的 `status`、`rules` 每个键的 `n`、`hits`；`f7_by_role`（是列表时）每项的 `role`、`n`、`hits`，是 `{status: missing}` 时只取状态。不取 `mean_excess`、`lift`、`definition`、`missing_inputs`、`f7_root`、`by_check` |
| 三、市场回顾 | `market_section(deps, d)` | `indices[]` 的 `code`、`name`、`close`、`ret_1d`、`ret_<lookback>d`；`breadth` 的 `status`、`n`、`up_share_pct`、`above_ma20_share_pct`、`above_ma60_share_pct`、`new_high_20d`、`new_low_20d`（**不取** `margin_chg_5d_pct`）；`limits` 的 `status`、`limit_up_close`、`limit_down_close`、`suspended`、`n`；`regime` 的 `state`、`state_cn`、`days_in_state`（没有 `state` 时当作缺失） |
| 五、明日观察（公开部分） | `watch_section(deps, None, d)` | `next_session`、`window_end`、`regime`（同上三个字段）。没有账户时它的条目只有“没有指定本机账户”，不取 |
| 四、持仓盈亏归因（只给站长） | `attribution_section(deps, account, d)`，在 `mobile_holdings` 任务里调 | `groups` 每种分组每组的 `group`、`day_pnl`（**只用来算占比，本身不写出**）；`rows[]` 的 `ticker`、`name`（只给“按个股”分组拼标签）；`checks.passed`；`missing`（只取个数）；`prev` |

门槛取自 `postmarket.yaml`：一用 `suggestions.min_n_for_rate`（20），二用 `hitrates.min_n_for_rate`（30）。三的近 N 日用 `market.lookback_td`（20）。

## 2. 生成的产物 `pr-1`（`<数据根>/v2/postmarket/review/<d>.json`）

```
{
  "format": "pr-1",
  "date": "<d>",                       // 落到的交易日
  "requested": "<命令行给的日期>",
  "config_version": "<postmarket.yaml 的 version>",
  "thresholds": {"suggestions": 20, "signals": 30, "lookback_td": 20},
  "suggestions": [ { "horizon_td": 1, "decided": "<日期>" | null, "state": "ok" | "missing",
                     "blocks": { "diagnosis": {"state": "personal"},
                                 "premarket": {"state": "counted" | "missing", "n": 整数 | null, "hits": 整数 | null},
                                 "formal":    {"state": "counted" | "empty",   "n": 整数 | null, "hits": 整数 | null} } } ],
  "signals": { "decided": "<日期>" | null, "horizon_td": 5,
               "pillars": {"state": "counted" | "missing", "nearest_score_date": "<日期>" | null,
                           "rows": [{"name": "综合（等权）", "n", "hits", "base_n", "base_rate"}]},
               "rules":   {"state": "counted" | "missing", "rows": [{"rule": "brain_caution", "n", "hits"}]},
               "roles":   {"state": "counted" | "missing", "rows": [{"role": "A1", "n", "hits"}]} },
  "market": { "indices": [{"code", "name", "close", "ret_1d", "ret_nd"}],
              "breadth": {"state": "ok" | "missing", "n", "up_pct", "above_ma20_pct", "above_ma60_pct", "new_high_20d", "new_low_20d"},
              "limits":  {"state": "ok" | "missing", "limit_up", "limit_down", "suspended", "n"},
              "regime":  {"state": "ok" | "missing", "code", "name", "days_in_state"} },
  "watch": { "next_session": "<日期>" | null, "window_end": "<日期>" | null, "regime": { 同上 } }
}
```

- `formal` 的缺失（“这一天没有正式日报委托”或“这一天没有正式日报”）一律记成 `empty`：方案 5.4 的“委托评价为空”，现状如此。
- 产物里**没有任何自由文字的原因**：只有状态码、日期、整数、比例和名字。原因的句子由导出按状态补（第 3 节），所以生产侧的异常消息、路径、任务名不可能经它流到手机。
- 写法：先写同目录的临时文件再换名；写之前整份过 `privacy.find_violation`，命中就不写、退出码非 0（标准输出只有状态、日期和命中的位置，没有内容）。
- 命令行只打印一行状态：`{"status", "date", "path_written"}`，不打印内容。

## 3. 导出的 `research/review.json`（格式 `rv-1`）

外层是导出的通用结构（`ctx.env`）。来源写“盘后复盘的公开部分（夜间单独生成的产物，重算版）”，`labels` 恒有 `重算版`。

### 3.1 `data` 的形状

```
{
  "format": "rv-1",
  "date": "<d>",
  "suggestions": {
    "note": "重算版，不是当时展示的那一版",          // 固定写，一字不改
    "min_n": 20,
    "horizons": [ { "horizon_td": 1, "decided": "<日期>" | null, "state": "ok" | "missing", "reason": null | "<固定句>",
                    "blocks": [ {"key": "diagnosis", "title": "持仓诊断", "state": "personal",      "hits": null, "n": null, "rate": null, "reason": "<固定句>"},
                                {"key": "premarket", "title": "精选候选", "state": "ok" | "insufficient" | "missing", "hits", "n", "rate", "reason"},
                                {"key": "formal",    "title": "纸面委托", "state": "ok" | "insufficient" | "empty",   "hits", "n", "rate", "reason"} ] } ]
  },
  "signals": {
    "decided": "<日期>" | null, "horizon_td": 5, "min_n": 30,
    "pillars": {"state": "ok" | "missing", "reason": null | "缺失：<decided> 没有评分文件", "nearest_score_date": "<日期>" | null,
                "rows": [{"name", "n", "hits", "rate", "base_n", "base_rate"}]},
    "rules":   {"state": "ok" | "missing", "reason", "rows": [{"rule", "n", "hits", "rate"}]},
    "roles":   {"state": "ok" | "missing", "reason", "rows": [{"role", "n", "hits", "rate"}]}
  },
  "market": { "lookback_td": 20, "indices": [...], "breadth": {...,"reason"}, "limits": {...,"reason"}, "regime": {...} },
  "watch":  { "next_session", "window_end", "regime": {...}, "note": "<固定句：和持仓有关的观察只在本机>" }
}
```

### 3.2 规则

- **比率只由计数算**：`rate = hits / n`，只在 `n ≥ min_n` 时给；否则 `rate = null`、`state = insufficient`（只给计数，手机显示“—”并写样本数和门槛）。产物里即使带了比率也不用。`hits > n`、负数、非整数、超过 100000：整份 `failed`。
- `base_rate`（研究池基准）同样只在 `base_n ≥ min_n` 时给，并要在 0 到 1 之间。
- 名字：`name`（四维、指数、态势中文名）不超过 20 字、过隐私闸；`rule` 只许 `^[a-z0-9_]{1,40}\Z`；`role` 只许 `^[A-Z][0-9]{1,2}\Z`；指数 `code` 只许 `^[0-9]{6}\.(SH|SZ|CSI)\Z`；态势 `code` 只许 `^[a-z_]{1,40}\Z`；日期只许 `^[0-9]{4}-[0-9]{2}-[0-9]{2}\Z`。
- 数值范围：`close` 0–1e6（指数点位）；`ret_1d`、`ret_nd` −100 到 1000（百分数）；百分比字段 0–100；家数、只数 0–100000 的整数；`days_in_state` 0–100000 的整数。
- 产物里多出来的键一律不出去（导出只按第 1 节点名取）；条目数上限：`horizons` 4、`rows` 40、`indices` 20。
- 原因全是固定句（导出代码里的常数），按状态补：
  - 持仓诊断：“持仓诊断按你本人的持仓算，不进共享的研究层”；
  - 精选候选缺失：“那天的盘前候选重算不出来，这一项没有评价”；
  - 委托为空：“正式日报只有少数几天，这一项暂时是 0 条”；
  - 交易日历不够：“交易日历不够，这一期还评价不了”；
  - 四维评分缺失：“缺失：<decided> 没有评分文件”，另给 `nearest_score_date`（最近一份的日期，只供参考，**不往前找、不拿它顶替**）；
  - 红队规则缺失：“那天没有每日运行，规则命中算不出来”；研究角色缺失：“那天没有研究角色的声明记录”；
  - 广度、涨跌停缺失：“当天没有每日运行的产物”；
  - 明日观察的说明：“和持仓有关的观察（止损距离、解禁、除权、定期报告）只在本机，不进共享的研究层”。

### 3.3 状态

| `status` | 什么时候 | `reason` |
|---|---|---|
| `ok` | 当天的产物在，格式、日期、形状都对 | 空 |
| `stale` | 同 ok，但数据日落后于应到日（通用规则） | 通用句 |
| `missing` | 没有 `<d>.json`。**不拿更早一天的产物顶替** | “没有 <d> 的复盘产物：盘后复盘的公开部分这一天没有生成” |
| `failed` | 产物读不了、`format` 不是 `pr-1`、`date` 不是 `d`、任何一个字段形状不对 | “复盘产物的格式不对，这一页暂时不显示，详情见电脑上的导出日志”（异常类型名只进导出日志 `export_errors`） |

导出的隐私闸（`core.gate`）照旧在最后一道。

## 4. 第四块：持仓盈亏归因的比例版 `review_attribution.json`（`ra-1`）

位置：与比例版同一个内存文件系统目录，`<QM_MOBILE_HOLDINGS_DIR>/users/u01/review_attribution.json`，目录 700、文件 600。手机经网关 `GET /m/v1/me/review_attribution.json` 取（只给站长，原样读出，与比例版同一套文件属性检查）。

```
{
  "schema_version": 1,
  "status": "ok" | "missing" | "failed",
  "reason": null | "<固定的一句>",
  "as_of": "<d>" | null,
  "generated_at": "<任务时刻>",
  "source": "站长持仓的一次性任务（复盘归因，ra-1）",
  "data": null | {
    "page": {
      "as_of": "<d>", "prev_date": "<d-1>", "format": "ra-1",
      "groups": { "by_ticker": [{"group": "名称（代码）", "contrib": -1…1 | null}],
                  "by_pillar": [...], "by_style": [...], "by_board": [...] },
      "identity": "通过" | "未通过",
      "n_missing": <缺收盘价的只数，整数>,
      "basis": "贡献占比 = 该组当日盈亏 ÷ 各组当日盈亏绝对值之和"
    },
    "notes": [ … ]
  }
}
```

- **贡献占比**：同一种分组里，`contrib_g = pnl_g / Σ_g |pnl_g|`，保留 4 位小数，落在 −1 到 1，各组绝对值之和为 1（舍入误差内）。选绝对值之和作分母，是为了总盈亏接近 0 时比例不会爆开，也不会因为分母的正负把方向说反。各组盈亏都是 0（Σ = 0）时全部 `contrib = null`，`notes` 写“当日各组盈亏都是 0，没有占比”。
- **恒等式**：取 `attribution_section` 的 `checks.passed`（各种分组之和等于总当日盈亏，容差 0.01 元），只写“通过”或“未通过”，不写差了多少。
- 风格组的名字换成不带评价的写法：“稳健（低波动）”→“低波动”、“均衡（中波动）”→“中波动”、“激进（高波动）”→“高波动”（手机的禁用词规则禁“稳”字）。“—（原因）”组照原样。
- “按个股”的组名照 D9 写“名称（代码.后缀）”；当天清仓、没有名称的只写代码。
- 页面的键恰好是 `as_of, prev_date, format, groups, identity, n_missing, basis`；`groups` 的键恰好是那四个；每组的键恰好是 `group, contrib`。组名不超过 60 字；每种分组不超过 500 组。整页过账本隐私闸 `assert_clean`。有一处不对，这一版整份 `failed`，比例版照常。
- **不写事件、不给编号**：归因只是看，不是要记录的决定，不进账本。

### 4.1 开关、顺序、状态

- 新开关 `QM_MOBILE_HOLDINGS_REVIEW=1`，默认关闭，只在 `QM_MOBILE_HOLDINGS=1` 时有意义。不是 `1` 时，任务每次运行先删掉上一次留下的 `review_attribution.json`。开关关着时，任务的产物、事件、状态行与 C14 之前逐字节相同。
- 顺序：比例版 → 金额版 → 持仓行为 → **归因**。归因这一步出任何错，`review_attribution.json` 写成 `failed`，前面三样不受影响。决策日取比例版页面的 `as_of`。
- 状态行（标准输出、`last_run.json`）多一个 `review`（状态）；失败时另有 `review_error`（只有异常类型）。

| `status` | 什么时候 | `reason` |
|---|---|---|
| `ok` | 正常 | 空 |
| `missing` | 持仓库没有建，或里面没有账户 | 同比例版那一句 |
| `failed` | 归因算不出来、检查不过 | “持仓盈亏归因没有算出来，这一版不发；比例版照常” |

## 5. 手机

- **今日页加回“复盘”入口**：顶栏标题从“待办 / 候选”变成“待办 / 候选 / 复盘”（`sub-review`）。设计规格原则 5 说“做出来再加”，现在做出来了。断言“没有复盘子页”的三条旧测试（`d2.test.tsx` W4、`live.test.tsx`、`c101.test.tsx`）照新规格改：改为断言有这个入口；c5 里“恒为缺失”那条改为用缺失的快照核对缺失态。
- **复盘页**按方案 5.4 表格的顺序自上而下：一、昨日建议的事后对错 → 二、信号命中 → 三、市场回顾 → 四、持仓盈亏归因（只给站长，默认折叠）→ 五、明日观察。
  - 一：每个持有期一组，三块各一行“算对 x / n”；块头固定写“重算版，不是当时展示的那一版”。
  - 二：四维（含综合）各一行：样本、命中、命中率、研究池基准；红队规则各一行；研究角色各一行。
  - 三：指数（当日、近 20 日涨跌，%）、广度、涨跌停家数、态势。
  - 四：默认折叠（`<details>`，不带 `open`），只有站长、只有手上有这份文件时才画；展开后是四种分组的贡献占比（带正负号的百分数）和“恒等式核对：通过 / 未通过”。**没有任何金额**。有这一块时这一页算个人内容：门没过（禁截图没打开、没解锁）时这一块不画；今日标签在复盘子页上、有这一块时算敏感页（禁截图、要解锁）。
  - 五：下一交易日、观察窗口、态势，加固定的说明句。
- **状态表**（方案 5.4，每一行都做出来）：

| 情况 | 页面怎么显示 |
|---|---|
| 那天没有评分文件 | 信号命中区写“缺失：<decided> 没有评分文件”，另起一句“最近一份是 <日期>，只供参考，不拿它顶替”（没有就不写这句），不往前找 |
| 样本不足 | 命中率显示“—”，写明“样本 n，门槛 m” |
| 非交易日 | 手机按 `judge/calendar.json` 判断今天（北京时间）不是交易日时，页头写“今天不是交易日，下面是之前最近的交易日 <d> 的复盘” |
| 委托评价为空 | 纸面委托那一行写“正式日报只有少数几天，这一项暂时是 0 条” |
| 整份缺失、失败、陈旧 | 沿用全 app 通用的 `DocView`（缺失写原因、失败写原因、陈旧带标签） |

- 解析：`research/review.json` 的 `data` 按第 3.1 节严格核对（多一个键、少一个键、`format` 不是 `rv-1`、`note` 不是那句原文、`rate` 和计数对不上、出现金额样式的文字，整份拒收，按“格式不对”显示）。归因文件按第 4 节严格核对（同样整份拒收）。
- **示例模式**：示例快照的 `research/review.json` 换成合成的 `rv-1` 内容（指数名写“示例指数甲”一类，数字是编的，页脚照旧“示例数据”）。新场景“复盘（含归因示例）”带一份合成的 `ra-1`，组名用示例股票。
- **联网模式**：`research/review.json` 在快照里，现有的同步已经会取到，公开部分联网就能显示。归因文件要经网关新路由取，取它要改 S1 冻结的 `session.ts` / `src/net`，本轮不改：联网模式下第四块不画（不占位），列进 C18。

## 6. 不出现的字段（逐项有测试断言）

`research/review.json`、`pr-1` 产物、`review_attribution.json`、网关日志、截图、文档里都**没有**：金额（盈亏金额、市值、成本、价格以外的任何“元”）、股数、本金、账户名、逐只股票的事后收益、各组盈亏的绝对数、恒等式差了多少。

- `pr-1` 和 `rv-1` 里唯一的数是：计数、比率、百分数（指数涨跌、广度）、指数点位、天数。
- `ra-1` 里唯一的数是：`contrib`（−1 到 1 的比例）和 `n_missing`（只数）。
- 测试用金丝雀：合成数据源里埋认得出的金额、股数、本金、账户名，断言它们在上述每一处出现 0 次。

## 7. 包边界白名单要新加的项和来历

`review_doc` 只用导出包里已经有的东西读产物、查形状：`src.read_json`、`wl.integer`、`wl.num`、`wl.text`、`wl.DROP`、`re.compile`、`ctx.env`、`ctx.export_errors`、内置的 `isinstance`、`dict`、`list`、`len`、`int`、`round` 等，全都已经在 28.10–28.16 的表里。**预计不新增任何导入、内置名、模块属性或全局属性名**，`test_28_10_whitelists_are_exactly_what_the_package_uses` 的相等检查原样通过。登记在 D1 事后改动 31.4。

写代码时如果发现确实要新的项，先在 D1 31.4 之后追加一小节逐项写来历，单独提交，再改表；每一项配一个“删掉它测试就红”的变异检查。

导出包**不导入** `quantmind.v2.postmarket` 的任何模块（新加一条测试断言这一点，并断言整包导入、跑完一次导出之后 `sys.modules` 里没有 `quantmind.v2.postmarket`）。

## 8. 测试计划（全部是临时目录里的合成数据）

后端新文件 `tests/v2/test_c14_review.py`。沿用导出测试的文件审计钩子，每个测试结束确认没有碰个人目录。

1. **生成：取的字段**。注入的合成数据源（照 `test_postmarket.py` 的 `deps` 造法）：精选候选 24 只算对 15（`counted`，导出给比率）、纸面委托 3 只（导出给 `insufficient`）、纸面委托为空（`empty`）、精选候选缺失（`missing`）；四维有、四维缺（带最近一份日期）；红队规则、研究角色；指数、广度、涨跌停、态势；明日观察。断言 `pr-1` 的每个字段，断言没有 `rows` 里的逐只超额、`margin_chg_5d_pct`、`mean_excess`。
2. **生成：不碰个人内容**。`store_fn`、`diagnose_fn` 换成一调用就抛错的函数，生成照样成功；审计钩子没有个人目录。
3. **生成：非交易日**。周日的日期落到周五，`requested` 是周日。
4. **生成：写盘**。产物写到 `<根>/v2/postmarket/review/<d>.json`，没有残留临时文件；命令行只打印一行状态；产物里有金额样式的文字时不写、退出码非 0。
5. **导出：正常**。临时数据根里放一份 `pr-1`，导出后 `research/review.json` 是 `ok`、`rv-1`，`note` 恰好是那句原文，`labels` 有“重算版”；`n ≥ 门槛` 才有比率，`n < 门槛` 是 `insufficient`、比率为空；四维缺失的原因和最近一份日期；委托为空的固定句；持仓诊断是 `personal`。
6. **导出：缺失不顶替**。当天没有产物、前一天有：`missing`，原因写当天日期，内容里没有前一天的任何数。
7. **导出：形状不对**。`format` 错、`date` 错、`hits > n`、计数是小数、指数代码不合规、多出来的键里埋金丝雀、名字里写金额：前四种整份 `failed`（类型名只进导出日志），后两种多出来的键不出去、名字整份 `failed`；金丝雀出现 0 次；`research/` 里没有路径、任务名。
8. **导出：不出现的字段**。整棵导出树里没有 `amount`、`shares`、`capital`、`principal`、`market_value`、`pnl` 一类键，金丝雀出现 0 次。
9. **归因：比例**。假持仓库（照 `test_mobile_holdings_actions.py` 造法，股数、价格、本金、账户名都是金丝雀），开关打开：`review_attribution.json` 是 `ok`；四种分组都有；每种分组 `Σ|contrib| = 1`（舍入内）、手算的一组占比对得上；恒等式“通过”；风格组名没有“稳健”“激进”；文件、标准输出、`last_run.json` 里金丝雀 0 次，`contrib` 以外没有别的数（`n_missing` 除外）。
10. **归因：恒等式未通过、全为 0、页面检查**。注入的归因函数返回 `checks.passed = false` → “未通过”；各组都是 0 → `contrib` 全空并有说明；页面多一个 `day_pnl` 键、`contrib` 超出 −1 到 1、组名带金额、`identity` 写别的，`check_page` 都拒绝。
11. **归因：开关和失败隔离**。开关关着：没有这个文件，状态行与之前相同；打开后又关掉，旧文件被删；归因抛异常（消息里带金丝雀）→ `failed`，状态行只有异常类型，比例版照常；没有持仓库 → `missing`。
12. **网关**：`GET /m/v1/me/review_attribution.json` 只给站长、原样发出；文件不在时是 200 加 `missing`；审计日志里没有金丝雀。网关路由表测试加这一条。
13. **包边界**：导出包不导入 `quantmind.v2.postmarket`；现有 28.x 测试原样通过。

手机（`tests/c14.test.tsx`）：解析（多一个键、`note` 改一个字、`rate` 与计数不符、`format` 不对，整份拒收）；五个区块的顺序；第四块默认折叠、不给就不画、门没过不画；状态表四行的文字；样本不足显示“—”和门槛；今日页有“复盘”入口；有第四块时今日标签在复盘子页上算敏感页；示例数据里没有金额样式的文字。

## 9. 变异清单（至少 5 个，逐个手工改坏，确认有测试失败，再恢复）

| 编号 | 改坏什么 | 应该杀死它的测试 |
|---|---|---|
| M1 | 导出在 `n < 门槛` 时也给比率 | 第 5 条 |
| M2 | 导出的 `note` 改掉（不写“重算版，不是当时展示的那一版”） | 第 5 条 |
| M3 | 当天没有产物时拿前一天的顶替 | 第 6 条 |
| M4 | 导出把产物里的名字不过检查直接写出 | 第 7 条 |
| M5 | 生成时把持仓库传进去（`store_fn` 和账户） | 第 2 条 |
| M6 | 归因占比的分母换成总盈亏（不取绝对值之和） | 第 9 条 |
| M7 | 归因页面检查不拒多出来的键 | 第 10 条 |
| M8 | 恒等式恒写“通过” | 第 10 条 |
| M9 | 网关新路由不限站长 | 第 12 条 |
| M10（手机） | 样本不足时也显示命中率 | 手机样本不足测试 |
| M11（手机） | 第四块默认展开 | 手机第四块测试 |
| M12（手机） | 解析不查多出来的键 | 手机解析测试 |

## 10. 后续项（这次不做）

- “当时展示版”快照（规格的后续项；设计说明里的个人快照目录）。有快照时块头换成“当时展示版”。
- 持仓诊断的事后对错（一的第一块）：要在持仓任务里按账户重算诊断和事后收益，个人内容，本轮只写“不进共享的研究层”。
- 明日观察里和持仓有关的条目（止损距离、解禁、除权、定期报告）。
- 逐只股票的事后对错明细、四维命中的提升（lift）、红队规则的平均超额。
- 赛马排名（`arena_section`）。
- 复盘页往前翻看别的日子。
- 生成命令接进夜间流程（第 0 节、第 11 节）。
- 联网模式取归因文件（C18）。

## 11. 需要主控裁定的

1. 第 0 节的两步做法（生成与导出分开，导出包不导入复盘模块）是否认可；生成命令由谁、何时接进夜间流程。
2. 一的“持仓诊断”块在共享的研究层里固定写“不进共享的研究层”，是否认可（还是本轮就要在持仓任务里算出个人的 x / n）。
3. 区块顺序按方案 5.4 表格的“一、二、三、四、五自上而下”；任务说明里“先信号，再建议，最后才是钱”与表格的一、二顺序不同，本轮按表格做。
4. 贡献占比的分母用各组绝对值之和（第 4 节），是否认可。

### 事后改动 1（2026-12-14，Judge C13–C17 P3-12 补记）

- 手机端外壳里决定禁截图和解锁门的 `isSensitive` 行受 S2 测试冻结，复盘子页本轮无法进入解锁门；因此第四块持仓盈亏归因在手机端仅于示例模式且 `secure === 'ok'` 时渲染，联网模式不画、归因联网拉取与敏感门接入归入 C18。
- 非导出包 `mobile_holdings/review_attr.py` 的正则统一改为 `[0-9]` 并删除未使用的 `TICKER_RE`（P3-10）；`tests/v2/test_c14_review.py` 补测 `base_n < min_n` 时 `base_rate` 置空（杀掉 Judge 变异 J14-2，P3-11）。
