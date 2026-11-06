# D1 结果：决策账本

- 预登记：`docs/v2/prereg/D1_decision_ledger.md`（提交 `270bd31`，早于全部代码）。验收归独立 Judge，本文只记录做了什么、测到什么。
- 代码：`quantmind/v2/decision_ledger/`；每日脚本 `scripts/v2/decision_ledger_daily.sh`；健康检查 `scripts/v2/v2_health.sh` 新增“决策账本”一节；测试 `tests/v2/test_decision_ledger.py`。
- 账本：`data/line_a_v2/v2/decision_ledger/`（链 `chain.jsonl`、`head.json`、派生的 `status.json`、回放 `replay_t052/`）。

## 1. 账本结构
每行一条事件，四种：
| kind | 内容 | 唯一键 |
|---|---|---|
| `freeze` | 一个决策日的一段：`status`、`frozen_at`、`next_session`、`result_visible_at`、`backfilled`、`reconstructed`、`shown_to_user`、`source`（路径或函数、sha256、mtime）、`source_mode`、`code_version`、`items`、`context` | `freeze:<D>:<段>`（只有 ok 记录占键；missing 不占，下次可再写） |
| `drift` | 源文件在冻结后被重写：新旧 sha256。旧记录不动 | `drift:<D>:<段>:<新 sha>` |
| `user_action` | `item_id`、`did`（照做 / 不照做 / 部分照做）、`falsify`、`fraction`、`note`、`recorded_at`。只追加 | 无 |
| `score` | 一段、一个持有期的全部结果：入场日、退出日、沪深 300、等权池、池来源，逐条 `status / ret / ex_hs300 / ex_pool / ex_industry / mae / note` | `score:<D>:<段>:<h>` |

`item`：`item_id`（`<D>:<段>:<代码>:<动作>`）、`action`、`side_class`（buy / sell / risk / hold）、`trade_side`（buy / sell / none）、`rationale`（脱敏后）、`rationale_sha256`（原文）、`confidence`、`evidence_ids`，加各段的比例字段。

## 2. 冻结时点
- 截止 = 下一交易日 09:25 北京时间。本机时区是 Australia/Sydney，全部比较都按绝对时刻。
- `frozen_at`、`recorded_at`、`backfilled`、`reconstructed` 都由 `Chain.append` 在锁内用系统时钟写，调用方传入会被拒绝；命令行没有时间参数。
- `backfilled` 不读源文件的 `mode`。`formal/*/report.json` 写着 `mode: live` 的报告在截止后冻结，测试断言它是 `backfilled=true`。
- `verify` 用日历重算截止，再和 `frozen_at` 比一遍；只改 `backfilled` 并重算整条链也查得出来。

**实测的危险窗口**：生产产物的落地时刻离截止很近。`formal/2026-11-05/report.json` 的 mtime 是北京 11-06 09:19，否决表是 09:23，截止 09:25。

**局限**（有测试 `test_known_limit_full_rewrite_with_consistent_times_passes` 固定下来）：有写权限的人把时间一起改、整条重算，`verify` 查不出。需要外部锚定，本轮没做。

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
建议的 cron（**没有安装**）。悉尼夏令时第一次是北京 08:20，第二次是 09:20，赶在 09:25 之前接住卡点落地的产物：
```
20 11 * * 1-5 XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus QM_HEAVY_LOCK=/home/lenovo/c3_scratch/heavy.lock bash /home/lenovo/projects/qmv2-integration/scripts/v2/decision_ledger_daily.sh >> /home/lenovo/t030_scratch/logs/daily/decision_ledger.log 2>&1
21 12 * * 1-5 XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus QM_HEAVY_LOCK=/home/lenovo/c3_scratch/heavy.lock bash /home/lenovo/projects/qmv2-integration/scripts/v2/decision_ledger_daily.sh >> /home/lenovo/t030_scratch/logs/daily/decision_ledger.log 2>&1
```
- 4 月初夏令时结束后：第一次变成北京 09:20，还来得及；第二次变成 10:20，只会写 `backfilled=true`。到时改成 `20 10` 和 `21 11`。
- 可重复运行：已写的段不重写，缺的段下次再试。
- 冻结不排全局重任务锁（实测峰值约 0.8 GB，约 12 秒），打分排锁。

## 5. 测试
- 全量 `tests/v2`：1913 个，全部通过（`heavy_run.sh d1-full2 3G`，rc 文件 0）。其中 `tests/v2/test_decision_ledger.py` 136 个。
- 手工变异第一轮 48 个：42 个杀死，5 个存活，1 个模式写错没应用。处理：`prev_hash` 与 `seq` 互相掩护（各加独立测试）；`entry_status` 的提前返回是冗余代码（删掉）；入场价复权、20 日去重边界有缺口（补测试）。第二轮 8 个（存活项、写错的那个、加两个涨跌停方向）全部杀死。
- 修复缺陷后的变异 5 个：1 个存活，原因是测试里的 `AssertionError` 被 `except Exception` 吞掉，改成计数后杀死。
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
- 脱敏是正则，宁可多遮，但不保证穷尽；全大写金额、中文数字（如“三百万”）的写法可能漏过。
