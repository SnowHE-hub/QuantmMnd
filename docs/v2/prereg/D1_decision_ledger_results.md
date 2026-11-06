# D1 结果：决策账本

- 预登记：`docs/v2/prereg/D1_decision_ledger.md`（提交 `270bd31`，早于全部代码）。验收归独立 Judge，本文只记录做了什么、测到什么。
- 代码：`quantmind/v2/decision_ledger/`；每日脚本 `scripts/v2/decision_ledger_daily.sh`；健康检查 `scripts/v2/v2_health.sh` 新增“决策账本”一节；测试 `tests/v2/test_decision_ledger.py`。
- 账本：`data/line_a_v2/v2/decision_ledger/`（链 `chain.jsonl`、`head.json`、派生的 `status.json`、回放 `replay_t052/`）。

## 0. 它能回答什么
**现在它是规则表现账本，不是用户决策账本。** 这是 Judge 的判断，这里采纳，读数和命名都按这个口径。

| 能回答 | 不能回答 |
|---|---|
| 系统规则在不可事后改写的前提下表现如何：否决、纸面委托、公开候选、大脑标记 | 用户屏幕上当时看到了什么 |
| 这些规则“少犯错”了吗（P1，分段看） | 带账户的诊断和计划好不好 |
| 产物在冻结后有没有变（`drift`） | 用户照做是否更好：P2 只覆盖账本里有的动作，还要两组各 ≥ 30 笔，短期几乎不可用 |
| 用户对账本内动作的选择（调仓日、大脑标记） | 对用户的增益、处置效应 |

- 11-06 冻结的 326 条里，逐条展示过的卖出类是 0 条；能算展示过的只有 10 个公开候选。短期主要读 `paper_orders`、`brain`、`premarket` 分段，`veto`、`paper_diagnosis` 只作规则研究。
- 前端默认取第一个账户。只要用户建过账户，看到的就不是 `premarket` 冻结的公开版。
- 个人诊断在账本里没有 `item_id`，用户想记录也记不了。
- **这个缺口要用户决定，不自行读取个人库。** Judge 提过一个不碰金额的办法：接口渲染带账户页面时，在本机写一条只含页面摘要 sha256 的旁路事件。不在 D1 范围内，没做。

## 1. 账本结构
每行一条事件，四种：
| kind | 内容 | 唯一键 |
|---|---|---|
| `freeze` | 一个决策日的一段：`status`、`frozen_at`、`next_session`、`result_visible_at`、`backfilled`、`reconstructed`、`shown_to_user`、`source`（路径或函数、sha256、mtime）、`source_mode`、`code_version`、`items`、`context` | `freeze:<D>:<段>`（只有 ok 记录占键；missing 不占，下次可再写） |
| `drift` | 源文件在冻结后被重写：新旧 sha256。旧记录不动 | `drift:<D>:<段>:<新 sha>` |
| `user_action` | `item_id`、`decision_date`、`did`（照做 / 不照做 / 部分照做）、`falsify`、`fraction`、`note`、`recorded_at`、`act_deadline`、`late`。只追加 | 无 |
| `score` | 一段、一个持有期的全部结果：入场日、退出日、沪深 300、等权池、池来源，逐条 `status / ret / ex_hs300 / ex_pool / ex_industry / mae / note` | `score:<D>:<段>:<h>` |

`item`：`item_id`（`<D>:<段>:<代码>:<动作>`）、`action`、`side_class`（buy / sell / risk / hold）、`trade_side`（buy / sell / none）、`rationale`（脱敏后）、`rationale_sha256`（原文）、`confidence`、`evidence_ids`，加各段的比例字段。

## 2. 冻结时点
- 截止 = 下一交易日 09:25 北京时间。本机时区是 Australia/Sydney，全部比较都按绝对时刻。
- `frozen_at`、`recorded_at`、`backfilled`、`reconstructed` 都由 `Chain.append` 在锁内用系统时钟写，调用方传入会被拒绝；命令行没有时间参数。
- `backfilled` 不读源文件的 `mode`。`formal/*/report.json` 写着 `mode: live` 的报告在截止后冻结，测试断言它是 `backfilled=true`。
- `verify` 用日历重算截止，再和 `frozen_at` 比一遍；只改 `backfilled` 并重算整条链也查得出来。

**实测的危险窗口**：生产产物的落地时刻离截止很近。`formal/2026-11-05/report.json` 的 mtime 是北京 11-06 09:19，否决表是 09:23，截止 09:25。

**局限**：`verify` 通过不等于没被改过。查不出的有三种，都有测试固定下来：
1. 全链连时间一起重算；
2. 截掉尾部再手改 `head.json`，不用算任何哈希；
3. `chain.jsonl`、`head.json` 一起删，得到 `ok=true, n=0`。

`chain.jsonl` 的 0444 只防手滑，同用户可以 `chmod` 或 `rm`。能查出的是改行、删中间、调序、断 `seq`、时间倒退。要防上面三种需要链外记录，本轮没做；Judge 建议的最便宜做法是每次运行把 `seq` 和 `hash` 写进日志。

### 第一次真实冻结：决策日 2026-11-06
- 结果可见时刻：2026-11-09 09:25 北京。冻结在 2026-11-07 01:09（北京），早 56.3 小时，`backfilled=false`。主链 10 条事件，校验通过。
| seq | 段 | 冻结时刻（北京） | 条数 | 备注 |
|---|---|---|---|---|
| 6 | paper_orders | 01:09:19.05 | 0 | 不是调仓日，下一调仓日 11-25；源 mtime 01:05:59 |
| 7 | veto | 01:09:19.83 | 216 | 源 mtime 01:09:02 |
| 8 | premarket | 01:09:20.09 | 10 | **有缺陷，见下** |
| 9 | paper_diagnosis | 01:09:25.03 | 100 | `shown_to_user=false` |
| 3 | brain | 00:52:40 记 missing | 0 | 当天没有 `brain_memo.json`。生产日志写着研究步骤因 DeepSeek 不可达被跳过，最新一份备忘是 10-30 |

冻结之后再读，`paper_orders`、`veto` 的源文件 sha256 仍与记录一致。

**seq 7 的标签不实**：这条 `veto` 写着 `shown_to_user=true`，实际页面只折叠显示只数和几个例子。记录不能改，`report` 按段纠正成未展示；之后的 `veto` 记录写 `false`。

**真实运行发现的缺陷（已修，记录保留）**：seq 8 冻结时评分已落地、态势文件还没落地，所以这条 `premarket` 的 `regime`、`style` 为空，却记成了 ok。修复：没有当日态势就记 missing，下次再试；截止前重算，和冻结版不同就追加 `drift`。这条旧记录按只追加的规矩不改，修复后的运行在 seq 10 追加了 `drift`。对比重算版：10 个候选的理由、权重、风险标记逐字段相同，只差 `regime`、`style`、`notes`。**11-06 这一天不要用冻结版的态势字段。**

**误写一次（如实记录）**：seq 1–5 本想写到临时目录，但 `systemd-run` 不继承环境变量，账本目录没传进单元，写到了正式路径。内容是 5 条 `status=missing`，时间和原因都真实，等同第一次真实运行，所以保留。脚本已改成显式传递，有测试。

### 真实格式补充检查（临时目录，不进主链）
冻结 2026-10-28（真实调仓日）：委托 100 条（三档合并，70 条只在一档、20 条两档、10 条三档）、其中 1 条各档比例都是 0（股数取整为零）；大脑 7 条，caution 6、avoid_new_buy 1。全部 `backfilled=true`，`premarket` 为 `reconstructed=true`。`paper_diagnosis` 记 missing：纸面账本只有最新一天，历史日子重放不出来。

## 3. 回放（T-052 88 笔成交 + 24 条大脑标记）
> T-052 是模拟成交，24 条标记也只有 3 个决策日；样本小，这段行情在选方法时看过，都是事后补建（backfilled=true）。这里只证明账本能把动作、理由和结果接起来，**不证明任何增益**。

结果文件：`decision_ledger/replay_t052/result_20261107T005429593315.json`（`trace` 字段是逐条追踪）。

| 项 | 结果 |
|---|---|
| 进账本 | 112 条（成交 88、标记 24），全部 `backfilled=true` |
| 链校验 | 通过，33 条事件 |
| 打分 | 312 个 (决策, h) 全部 `ok`，0 笔涨跌停或停牌；24 个未到期（标记的 h=20） |
| 买入类对 `forward` | 147 个逐条核对，最大差 5.0e-11（账本存 10 位小数） |
| 用户动作 | 112 条全部“未记录”，没有推断 |
| 脱敏 | 理由里 36 处隐去；`aum_`、`est_shares` 出现 0 次 |
| PGR−PLR | `not_computed`：没有用户成交数据 |

各组笔数（格子不足 30 笔的只计数）：
| 组 | h=1 | h=5 | h=20 |
|---|---|---|---|
| 成交 / 调仓新进 | 45 | 45 | 45 |
| 成交 / 跌出目标 | 39 | 39 | 39 |
| 成交 / 调仓加仓 | 4 | 4 | 4 |
| 标记 / caution | 17 | 17 | 未到期 |
| 标记 / review_holding | 5 | 5 | 未到期 |
| 标记 / avoid_new_buy | 2 | 2 | 未到期 |

只有“调仓新进”和“跌出目标”两组够 30 笔，均值在结果文件里。**这两组的数不作结论**：决策日只有 5 到 6 个，同日样本不独立，也是看过的行情。24 条大脑标记每组都不足 30 笔，只计数。

## 4. 接入
建议的 cron（**没有安装**）。悉尼夏令时分别是北京 08:20、09:21、09:24，赶在 09:25 之前接住卡点落地的产物（`report.json` 09:19、否决表 09:23）：
```
20 11 * * 1-5 XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus QM_HEAVY_LOCK=/home/lenovo/c3_scratch/heavy.lock bash /home/lenovo/projects/qmv2-integration/scripts/v2/decision_ledger_daily.sh >> /home/lenovo/t030_scratch/logs/daily/decision_ledger.log 2>&1
21 12 * * 1-5 XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus QM_HEAVY_LOCK=/home/lenovo/c3_scratch/heavy.lock bash /home/lenovo/projects/qmv2-integration/scripts/v2/decision_ledger_daily.sh >> /home/lenovo/t030_scratch/logs/daily/decision_ledger.log 2>&1
24 12 * * 1-5 XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus QM_HEAVY_LOCK=/home/lenovo/c3_scratch/heavy.lock bash /home/lenovo/projects/qmv2-integration/scripts/v2/decision_ledger_daily.sh >> /home/lenovo/t030_scratch/logs/daily/decision_ledger.log 2>&1
```
- 4 月初夏令时结束后：第一次变成北京 09:20，还来得及；第二、三次变成 10:21、10:24，只会写 `backfilled=true`。到时改成 `20 10`、`21 11`、`24 11`。
- 可重复运行：已写的段不重写，缺的段下次再试。
- 冻结不排全局重任务锁（实测峰值约 0.8 GB，约 12 秒），冻结完就放锁。打分排全局锁、用自己的锁，已在跑就跳过，所以 09:21 那次卡在打分时不挡 09:24 的冻结。

## 5. 测试
- 全量 `tests/v2`：**2018 passed**（`heavy_run.sh d1-full3 3G`，`.rc` 文件为 0，提交 `4794297`）。之后只加了测试和文档，`test_decision_ledger.py` 244 passed（提交 `82ce021`）。
- Judge 的变异表加 B1–B4、C2、锁相关共 86 个，在私有 clone 上跑：85 个杀死，1 个存活（`资金词加中文数字`，测试没有单独走到这条规则），已加用例 `资金二十` 并单独复验。Judge 列的幸存项 S4、S8、S10、S11、S12、S13、C5、C8、C13、C15 都杀死了，S2 也被 pending 文字的断言杀死。
- 第一轮把 `act` 里冗余的 `assert_clean` 删掉了：更严的文字闸在前，`chain.append` 在后，中间这一道是等价变异。
- 真实链在新规则下只读校验：主链 10 条、回放链 33 条都通过，新正则在两条链上零命中。
- 真实冻结 2026-11-05（临时目录）：打开文件审计钩子未见个人目录，没有 SQLite 连接。

## 事后改动
见预登记文末“事后改动”。

## 没有验证的内容
- cron 没装，定时运行没跑过。11-06 的冻结是手动触发脚本，时间是真实时钟，但不是 cron 拉起的。
- 主链还没有任何打分：第一个结果 h=1 要到 11-09 收盘。打分在真实数据上只经回放验证过。
- 主链还没有用户动作。CLI 只在测试里跑过。
- 真实调仓日的实时冻结没发生过，第一次是 11-25；真实委托格式只用 10-28 的补建检查过。
- 用户真正看到的版本没有冻结：个人账户的诊断、带账户的盘前计划。`paper_diagnosis` 没有页面展示过。
- `premarket` 是不带账户的公开版本，和带账户的页面可能不同。
- 外部锚定没做，有写权限的人可以把整条链连时间一起重算。
- `brain` 在 DeepSeek 恢复之前一直缺，每日脚本会一直 rc=3。
- 完整的 `v2_health.sh` 没跑：它会读 U16 结果和 `llm_external/ledger/` 内容，硬规矩不许打开。只跑了新增的决策账本一节和语法检查。
- **隐私闸是正则，不穷尽。实测结果如下。**
  - Judge 实测漏过的 16 种写法（`持有五万元`、`三亿`、`两万股`、`AUM_100000`、`$3000`、`300w`、`3000块`、`1.5个亿`、`50k`、`1,000,000`、`RMB3000`、`1E6`、`壹佰万` 等）和 `持有五万元` 现在全部挡住，有测试。
  - **用户文字闸**再探 30 种写法，还能过的只有比例词（`仓位一半`、`满仓`、`三成仓`，按规定放行）和 `w300`。
  - **冻结文字闸**还能过：`1500`、`3000.00`、`委托 1700`、`五千`、`三百`、`持有五千`、`资金二十`、`买了一千`、`五千多`、`3 thousand`、`1.5 million`、`two hundred`、`1.2e6`、`1e4`。裸数和价位分不开，所以这里不拦；这道闸管的是生产产物里机器写的文字，不是用户输入。两条真实链上零命中，但不代表以后没有。
  - 宁可多遮的代价：`三元股份` 这样的公司名在文字里会被遮，代码还在；`万科` 写进备注会被拒；四位价位写不了。
- `drift` 的边界：文件型来源查最近 10 个交易日；`premarket` 只在截止前重算，只存摘要，不存新版内容；`paper_diagnosis` 不查。就绪条件只看态势，ENS、特征缺失的部分计划仍可能被锁死，靠 `drift` 兜底。
- C2 的 `late` 规则是主控决定的，**待用户事后确认**。
