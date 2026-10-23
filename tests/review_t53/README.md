# T-053 代码审查：`quantmind/line_a/sim_account.py`

- 被审文件：`~/projects/qm-t035/quantmind/line_a/sim_account.py`（只读，未改动）
- 规则依据：`~/projects/qm-t035/docs/work/tasks/T-052.md` 第 2、3 节；
  复核口径另参考同一项目的 `C:\Users\lenovo\dsh_worker\tasks\t52_crosscheck.md`（下文简称“t52 复核任务”）。
- 审查测试：本目录 `tests/review_t53/`，只导入 T-035 的模块，不复制、不修改被审代码。
- 运行方式（在 `~/projects/qm-dsh`）：

```bash
/home/lenovo/miniforge3/envs/qm-gpu/bin/python -m pytest tests/review_t53 \
  --confcutdir=tests/review_t53 -o addopts='' -q
# 结果：3 passed, 8 xfailed
```

`xfail(strict=True)` 的断言写的是“按规则应有的行为”；当前失败即缺陷。若以后修好，会变成 XPASS 失败，提醒把用例转成普通回归测试。
测试从 T-035 导入由 `conftest.py` 显式完成（`QM_T035_REPO` 可覆盖路径），不依赖外部 `PYTHONPATH`。
上游自带的 `tests/test_line_a_sim_account.py` 另行运行：7 passed。

---

## 结论先说

- **当前 12 个主配置（3 档资金 × W6/W3 × 主配置/只开主板）没有一笔成交落在下面第 1、2、3、4 条的触发条件上**；这几条是真实的实现错误，但对已保存的主配置结果没有直接 P&L 影响。
- **对结论口径影响最大的是第 7 条**：`drift_band` 默认 0.5，主网格没有显式设置，而 `T-052.md` 第 3 节没有写 50% 容忍带，验证脚本又用的是 0.0。按 T-052.md 验收，主配置不是“每期调平到等权”。这不是 `sim_account.py` 独有的代码错误（t52 复核任务第 32 行明确写了 50%），但规则卡与实现/验证口径不一致，必须在报告结论前处理。
- 第 1 条（板块识别）是**合规性**问题，虽然当前评分池没有触发，但不应留着。

---

## 1. `board_of()` 漏掉 689xxx（科创板 CDR）和 920xxx（北交所）

**位置**
- 根因：`quantmind/backtest/wf_costs.py:47-58`。只判断 `688` / `8` / `4` / `30` / `60` / `00`，`689009.SH`、`920090.BJ` 都落到最后的 `return "MAIN"`。
- 被审文件依赖它：`sim_account.py:25`（`LOT`）、`63-73`（`limit_pct`）、`212`（板块权限过滤）、`299/344/348`（买卖手数）。
- 这不是 `sim_account.py` 自己写的函数，但模拟器的四条规则全部经由它生效，所以按被审行为记录。

**复现（`tests/review_t53/test_sim_account_review.py` 中 4 个 xfail）**

| 代码 | 观察值 | 应有值 |
|---|---|---|
| `board_of("689009.SH")` | `MAIN` | `STAR` |
| `limit_pct("689009.SH", ...)` | `0.10` | `0.20` |
| `lot_shares(10000, 30, board_of("689009.SH"))` | `300` | `333`（科创板买入 ≥200，之后 1 股递增） |
| `board_of("920090.BJ")` | `MAIN` | `BSE` |
| `limit_pct("920090.BJ", ...)` | `0.10` | `0.30` |
| `lot_shares(2000, 15, board_of("920090.BJ"))` | `100` | `133`（北交所 ≥100，1 股递增） |
| 10 万元账户（`boards={MAIN, CHINEXT}`）的 `_decide` 目标 | 同时包含 689009、920090 | 都不应包含（科创板/北交所权限不够） |

**当前影响**
- 689009.SH 确实在 ENS20/ENS63 评分里，但 24 个决策日排名 **2446–4982 / 5155–5184**，从未进入 top 300；920xxx 没有评分。
- 已保存的 12 个主配置的 `trades.parquet` / `targets.parquet` 中都没有 689009/920xxx。
- 因此**当前主配置结果未受影响**；但若评分池扩展到 689/920（或 N 更大、信号不同），会同时错在：10 万元权限、涨跌停幅度、最小申报单位/手数。

**影响方向**：权限错配会让 10 万元账户买到本不该买的科创板/北交所（合规问题，不是单纯的收益方向）；限价按 10% 而非 20%/30% 会更早触发涨跌停拦截，方向偏保守；手数规则也会偏差。综合记为**方向不确定 + 合规风险**。

**严重程度**：中（潜在；当前未触发，但属于硬规则）。

**建议**：`board_of` 增加 `689` → `STAR`，`920` 或后缀 `.BJ` → `BSE`。该函数同时被冻结的 `ExecutableNavEngine` 使用，修完要重跑 T-052 §6.2 的引擎对照和网格。

---

## 2. 涨跌停价用 Python `round()`，不是交易所的四舍五入

**位置**：`sim_account.py:169`（买）和 `171`（卖）：
`round(pre * (1 + pct), 2)` / `round(pre * (1 - pct), 2)`。

Python 的 `round` 不是十进制四舍五入：`round(10.25 * 0.9, 2) == 9.22`，而交易所口径是 **9.23**；`round(9.45 * 1.1, 2) == 10.39`，交易所是 **10.40**。T-052 的独立复核脚本用的就是 `Decimal(...).quantize(..., ROUND_HALF_UP)`（`t52_crosscheck.py` 的 `limit_price`）。

**复现（2 个 xfail）**
- `pre=10.25`、`low=9.23`（真实跌停价 9.23）：`_blocked("sell", ...)` 返回 `None`，应返回 `limit_down_locked`。→ **该卖的没卖，偏乐观**。
- `pre=9.45`、`high=10.39`（真实涨停价 10.40，最高价未到）：`_blocked("buy", ...)` 返回 `limit_up_locked`，应返回 `None`。→ **能买的没买，偏悲观**。

**W6 全市场量化**（`repro_limit_rounding.py`，674,291 个股票日）
- 涨停价不一致 5,849 个股票日；跌停价不一致 16,616 个；
- 会改变拦截结果的：**买入误拦 11 个股票日；卖出误放 268 个股票日**；没有出现“买入误放/卖出误拦”。
- 把 268/11 与 12 个主配置的实际成交按 (ticker, date) 对齐：**0 笔命中**。

**影响方向**：卖出误放 = 偏乐观；买入误拦 = 偏悲观。当前主配置未触发。
**严重程度**：低（当前未触发），但规则层面是真实数值错误。
**建议**：抽一个 `_limit_price()`，用 `Decimal(str(pre)) * (1 ± pct)` + `ROUND_HALF_UP`；引擎同口径改，避免两个实现继续分叉。

---

## 3. 现金不足、且不足一手时，买单被保留并可能次日补买

**位置**：`sim_account.py:346-355`（`_execute` 的买单分支）。

规则说“不够 100 股就不买（记为买不起一手，这个订单直接放弃）”（t52 复核任务第 54 行），`T-052.md` 第 3 节也说“买不起一手的跳过，现金留着”。代码的实际分类是：

- `qty == 0` 且 `budget == value`（不是现金约束）→ `cannot_afford_one_lot` → **不 keep**，正确；
- `qty == 0` 且 `budget < value`（现金约束）→ `insufficient_cash` → **keep**，错误。

**复现（xfail）**：`cash=5000`、订单 `value=11000`、价格 100（一手 10000）。
- 第一天：`qty=0`，`rejects[-1].reason == "insufficient_cash"`，`pending` 仍为 1；
- 把 `cash` 改成 12000 再执行：订单成交 100 股（`gross=10000, cost=35.1`）。

这正是 T-052.md 第 136 行自己写的“现金不够造成的不足额不留到第二天”的反例。

**当前影响**：12 个主配置（`drift_band=0.5`）里 `insufficient_cash` 为 0；`drift_band=0.0` 的 1000 万配置出现 34 次。网格的其它组合（N=300、step=1/2）可能触发。
**影响方向**：不确定（延迟买入可能更好也可能更差）。
**严重程度**：中低（真实逻辑错误，当前主配置未触发）。
**建议**：`capped <= 0 and qty == 0` 一律记 `cannot_afford_one_lot` 并丢弃；只有 `qty > 0` 的参与率/现金剩余才按规则决定是否保留。

---

## 4. 部分卖单取整为 0 后仍永久保留，并误记为 `participation_cap`

**位置**：`sim_account.py:297-305`。

规则是“部分卖出时取整到 100 股”（t52 复核任务第 56 行）。当持仓 150 股、只想卖 50 股时，取整后 `want=0`；代码却把这个订单 `keep` 下去，并登记 `reason="participation_cap"`。它会一直重试；如果价格下跌使 `want` 重新 ≥100 股，还会卖出比原目标更多的股数。

**复现（xfail）**：持仓 150 股、`value=500`、价格 10。
- 观察：`pending` 仍为 1，持仓仍 150 股，`rejects[-1] == participation_cap`；
- 应有：取整为 0 就没有可卖数量，订单应终止（记一个明确的 `below_one_lot`，不要伪装成参与率）。

**当前影响**：主配置（0.5）没有 `participation_cap`；`drift_band=0.0` 的 100 万配置有 111 次、1000 万有 356 次。主要影响是“本应调平的仓位没调”、拒单统计失真，以及潜在的超卖。
**影响方向**：偏保守/不确定（少卖），统计上误导。
**严重程度**：低。

---

## 5. 分红重复行只保留第一条，可能少算分红/送转

**位置**：`sim_account.py:133-136`：`drop_duplicates(["ts_code", "ex_date"])` 默认 `keep="first"`。

W6 内有一个实际差异组：`301039.SZ`，`ex_date=2026-07-06`，两条 `div_proc=实施`，`cash_div_tax` 分别为 **0.14 / 0.21**。模拟器取 0.14；t52 复核脚本按“取最大值”处理成 0.21（其 `NOTES` 也记录了 1393 个重复组、31 个值不同）。

**当前影响**：301039 没有进入 12 个主配置的成交或目标；影响为 0。若命中，是**少算现金分红**，方向偏悲观；若两条其实是两笔不同分红，取 max 也可能不对。
**严重程度**：低（数据口径未定义）。
**建议**：在 T-052 规则里明确重复行的处理（按公告日取最新/取最大/若计划不同则相加），不要留给 `drop_duplicates` 的默认行为。

---

## 6. 输出缺口：没有持仓明细，也没有“最大参与率”

**位置**
- `run()` 返回 `nav/trades/rejects/targets/costs/summary`（`sim_account.py:434-437`），没有 `holdings`；`sim_grid.run_one` 也就无法按 T-052.md 第 7 节保存“持仓”。
- `summarize()`（`440-458`）没有 `max_participation`，尽管 T-052.md 第 5 节把它列为账户层面指标；成交表也没有记录当日成交量，事后无法补算。
- “买不起一手的只数”只散落在 `rejects` 的 reason 计数里，没有独立字段。

**影响**：不改变收益，但交付物不完整，无法复核持仓集中度/参与率。
**严重程度**：低。
**建议**：每日记录 `holdings_rows`（date/ticker/shares/price/value/weight），在 `trades` 里加 `vol` 或 `participation` 字段，summary 加 `max_participation`、`n_cannot_afford_one_lot`、`rejects_by_reason`；主配置保存 holdings。

---

## 7. `drift_band=0.5`：规则卡没写，验证又用 0.0（结论口径问题）

**位置**
- `sim_account.py:35`：`drift_band: float = 0.5`；`252-253`：`abs(delta) <= drift_band * per` 就不调；
- `docs/work/evidence/T-052/sim_grid.py:74-75`：主网格构造 `SimConfig` 时**没有**传 `drift_band`，所以全部 1,900 个组合都用 0.5；
- `docs/work/evidence/T-052/validate_engine.py:35`：引擎对照显式用 `drift_band=0.0`（研究口径，合理），但没有验证 0.5 这条生产路径；
- `T-052.md` 第 3 节只写“等权（按决策时总资产 / N 下单，买不起一手的跳过，现金留着）”，**没有 50% 容忍带**；
- 但 t52 复核任务第 32 行明确写了“当前市值与目标金额相差超过目标的 50% 才调整”。所以代码本身是按 t52 复核任务实现的，**不是代码 bug**；问题在 T-052.md 与验证覆盖。

**实测影响**（`repro_drift_primary.py`，同一输入、同一代码，只改 `drift_band`）

| 主配置 | 0.5（生产默认） | 0.0（T-052.md 等权口径） | 差 |
|---|---|---|---|
| 10 万 / N10 / W6 | 收益 **5.912%**，84 笔，平均现金 23.0% | 5.038%，88 笔，22.2% | **+0.874 pp** |
| 100 万 / N30 / W6 | 收益 **3.850%**，265 笔，8.3% | 1.795%，279 笔，6.6% | **+2.055 pp** |
| 1000 万 / N100 / W6 | 收益 **−9.944%**，776 笔，3.9% | −11.043%，874 笔，1.8% | **+1.099 pp** |

三档都是 0.5 更乐观；100 万档收益几乎翻倍。`drift_band=0.0` 还出现了 111/356 次 `participation_cap`（第 4 条），说明“调平”路径本身没有被验证过。

**结论**：如果 T-052.md 是验收口径，必须补上 50% 容忍带，或把网格显式改成 0.0；并在 T-052.md 的验证节说明“引擎对照用 0.0、生产网格用 0.5”，不要把两者混为一谈。
**严重程度**：中（影响所有网格结论的口径；不是模拟器代码错误）。

---

## 8. 未复现/不确定，单独列出

以下几项没有写进 pytest（证据不足或属于边缘），但审查时看到了：

1. **退市/长期无价清仓不扣红利税**：`sim_account.py:389-403` 的 `_writeoff` 只计卖出费用，没有对 `p.div_received` 补扣税；若持仓在分红后长期无价被清仓，少扣税，方向偏乐观。当前主配置没有触发。
2. **红利税可能把现金扣成负数**：`309-315` 的 `tax = p.div_received * frac * rate` 直接 `self.cash += gross - cost`；若税大于卖出净收入且现金不足，`cash` 可为负，违反“现金不透支”。属于极端高分红/低价边缘，未在主配置复现。
3. **卖单在股票重回目标时被取消**：`239-240` 会撤掉“ticker 在 target 里”的未成交卖单；t52 复核任务第 35 行写的是“卖单一直有效到卖完”。引擎也这么做，且大多数情况下避免卖了又买回，方向不确定；未单独复现。
4. **部分卖出先按 100 股取整、再受 5% 参与率截断**：`298-301` 可能成交 250 股这类非 100 倍数（t52 复核脚本是在 cap 之后再取整到 100）。规则文字只对“买入”明确写“再取整到 100 股”，所以这里算口径歧义，不判为错误。
5. **NAV 从第一个决策日 04-29 开始，不是 04-23**：`run()` 的 `cal` 从 `rebal[0]` 起（`409`）。04-23～04-28 全是现金，收益为 0，但基准区间会差几天；T-052.md 表里 W6 又写成 04-29 起。属于文档口径，不是交易错误。
6. **`has_bar` 用 `open.notna()` 而不是成交量 > 0**：`110`、`164-166`。W6 数据里没有 `vol==0/NaN` 的行，所以当前无影响；若数据源以后保留停牌行，会与“无成交记录”不一致。

---

## 修改建议（按优先级）

1. **先定 `drift_band` 口径**：把 50% 写进 `T-052.md` 第 3 节，或在 `sim_grid.py` 显式传 `drift_band=0.0`；重跑主配置并更新报告。当前 0.5 与 0.0 的三档差异是 +0.87/+2.06/+1.10 pp，不能默认读者知道。
2. **修 `board_of`**：`689` → STAR，`920`/`.BJ` → BSE；重跑 T-052 §6.2 引擎对照（该函数是共享的，冻结引擎也受影响）。
3. **修涨跌停价**：Decimal 半进位，和 t52 复核脚本一致；引擎同改。
4. **修买单现金不足分支**：`qty == 0` 一律丢弃，不要把 `insufficient_cash` 留到次日。
5. **修部分卖单 0 股**：`want <= 0 and not sell_all` 直接终止，不要 `keep` 成 `participation_cap`。
6. **补输出**：holdings、max_participation、cannot_afford 计数、rejects_by_reason。
7. **明确分红重复行规则**，并补 `_writeoff` 的红利税处理（如果确认清仓也属于“卖出”）。

---

## 复现命令与产物

```bash
# 1) pytest（3 passed, 8 xfailed）
cd ~/projects/qm-dsh
/home/lenovo/miniforge3/envs/qm-gpu/bin/python -m pytest tests/review_t53 \
  --confcutdir=tests/review_t53 -o addopts='' -q

# 2) 三档主配置 drift_band 0.5 vs 0.0（约 1 分钟，写 dsh_out/t53/）
PYTHONPATH=/home/lenovo/projects/qm-t035 \
  /home/lenovo/miniforge3/envs/qm-gpu/bin/python tests/review_t53/repro_drift_primary.py

# 3) W6 全市场涨跌停价差异（约 10 秒，写 dsh_out/t53/）
PYTHONPATH=/home/lenovo/projects/qm-t035 \
  /home/lenovo/miniforge3/envs/qm-gpu/bin/python tests/review_t53/repro_limit_rounding.py
```

产物（只写 `data/line_a_v2/dsh_out/t53/`，未改任何输入）：
- `drift_primary_all.json`、`nav_*/trades_*`
- `limit_rounding_mismatch.parquet`、`limit_rounding_summary.json`
- 本目录的 pytest 用例与两个 repro 脚本。

被审代码、`qm-t035`、主 checkout、数据输入均未修改。
