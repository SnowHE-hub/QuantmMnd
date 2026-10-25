# QuantMind V2 · 个人 AI 量化助手 · 总体规划

- 发起：用户 2026-10-25。机器可读的状态机：[`state/refactor_checkpoint.json`](../state/refactor_checkpoint.json)（`python scripts/v2/checkpoint.py show | next`）。
- 起点：`main` = `5986367`（主线 A v2 已合入：每日自动运行的系统、Agent 研究与代码核验、Agent 大脑、正式荐股纸面账户、T-052 模拟盘、只读接口与模拟账户账本、展示前端）。
- 目标：把系统变成**个人的 AI 量化投研助手与策略实验室**：盘前推荐、个人持仓的去留与调仓诊断、多策略赛马、盘后复盘与市场自适应、可对话的 Agent 助手。**不连券商、不自动下单**。

## 1. 先说清楚的几件事（避免把愿景当成已验证的能力）
1. **到今天为止没有任何选股模型通过研究闸门**；ENS 冻结之后 5 个运行日的事后 IC 平均 −0.02。V2 的推荐、风格和卖出规则都是**待验证的研究臂**：
   - 先在历史上按预登记评估；
   - 再在前瞻纸面账户里累积；
   - 页面上如实标注证据等级，不写"胜率 80%"这类没有出处的话。
2. **"按市场态势调权重"很容易拟合历史**：态势分类和权重用 2019–2023 确定、2024–2026 评估，权重向等权收缩；结论只写"检测到 / 未检测到"。
3. **赛马里组合很多，最好的那个大概率是运气**：每个资金档最多 1 个确认性比较，其余都是描述性结果；"近 20 日跑赢的风格"只作展示，不自动切换实盘规则。
4. **个人持仓是私人数据**：
   - 只存在本机 SQLite，不进 git；
   - 不发给任何外部模型，DeepSeek 只收股票代码和公开数据；
   - 持仓相关的计算（成本、浮盈、换股净增益）全在本机代码里完成。
5. **数据**：所有新产物写到 `data/line_a_v2/v2/`。清理只出方案，删除由用户确认后执行。冻结的 T-030 构建器、`nav_engine`、`wf_costs` 不改。

## 2. 架构
```
数据湖（PIT）──► 四维特征底座（Alpha）
                 基本面：估值分位（daily_basic）、ROE / 现金流质量、增速（fina_indicator，按公告日）
                 消息事件：公告分类（MacBERT v2.2）、预告 / 快报、审计、增减持、解禁、回购、质押、立案
                 资金情绪：两融变化、龙虎榜与机构席位、涨跌停广度、板块热度、股东户数变化
                 量价波动：趋势结构、ATR、HAR 波动、支撑阻力、跳空与尾部、52 周位置
                       │
                       ▼
          四维评分（截面百分位 + 子项拆解 + 事件否决）── 市场态势路由 A0（规则分类 → 四维权重、推荐风格）
                       │                                        │
     ┌─────────────────┼───────────────────┬────────────────────┤
     ▼                 ▼                   ▼                    ▼
 持仓管家（Beta）   赛马竞技场（Gamma）   盘前作战 / 盘后复盘    个人 Agent 助手
 个人持仓账本       风格 × 退出规则 ×     （Delta）             DeepSeek + 工具 + F7 校验
 卖出 / 调仓诊断    资金档，同一个模拟器                         （不发送持仓数据）
     │                 │                   │                    │
     └─────────────────┴──── 只读 / 本机接口（quantmind/v2/api/*）┴──► 前端（frontend/）
```
- 所有账户类计算复用 `AccountSimulator` / `LedgerSimulator`（整手、最低 5 元佣金、过户费、印花税、T+1、涨跌停 / 停牌、分红与红利税、参与率），会计核对沿用 T-059。
- 接口：每个模块一个 `quantmind/v2/api/<模块>.py`（暴露 `router`），由 `quantmind/v2/api/__init__.py` 统一挂载；`/api/v2/health` 看挂载情况。

## 3. 分工与并行（子代理）
| 子代理 | 负责 | 工作树 / 分支 | 文件域（只写这些） |
|---|---|---|---|
| 主控（Orchestrator） | 规划、状态机、集成合并、每日运行、显卡队列 | `qmv2-integration` / `v2/integration` | `state/`、`docs/quantmind_v2_master_plan.md`、`api_server.py`、`daily_shadow.sh` |
| Alpha | 四维特征与评分、市场态势与权重、个人 Agent 助手后端 | `qmv2-alpha` / `v2/alpha` | `quantmind/v2/pillars/`、`regime.py`、`assistant/`、`api/pillars.py`、`api/assistant.py` |
| Beta | 个人持仓账本、卖出与调仓诊断 | `qmv2-beta` / `v2/beta` | `quantmind/v2/holdings/`、`exits/`、`api/holdings.py` |
| Gamma | 赛马竞技场与研究 | `qmv2-gamma` / `v2/gamma` | `quantmind/v2/arena/`、`api/arena.py`、`scripts/v2/run_arena.py` |
| Delta | 前端、盘前作战、盘后复盘 | `qmv2-delta` / `v2/delta` | `frontend/`、`quantmind/v2/daily/`、`api/daily.py` |
| Housekeeper | 存储清理盘点（只读） | — | `docs/v2/storage_cleanup_plan.md` |
| Judge | 每个阶段的独立验收：跑测试、核会计恒等式、查假数据、跑 E2E | 只读 | `docs/v2/judge/<阶段>.md` |

- 子代理只用 CPU（显卡留给 T-054 队列）；测试端口 8790–8799 / 5180–5189；不碰 8780 / 5173、`qm-t035`（每日运行）和 `~/projects/quantmind`（主检出）。
- 子代理之间不直接通信，由主控转达。每个子代理把进度写在 `state/agents/<名字>.json`，主控汇总进状态机。
- 子代理完成后由主控把分支合进 `v2/integration`，再拉新的 Judge 验收；通过才标 completed。合入 `main` 和推送前先问用户。

## 4. 阶段与验收（详见状态机里每个任务的 acceptance_criteria）
| 阶段 | 内容 | 主要验收 |
|---|---|---|
| P0.1 | 状态中枢、续跑守护、工作树、存储盘点 | 守护进程干跑测试；CLI 冒烟；盘点报告 |
| P1.1 | 数据可用性、四维特征底座 | PIT 测试；覆盖率报告 |
| P1.2 | 四维评分、事件否决、态势分类、权重（预登记） | 可解释拆解；态势稳定性；样本外评估 |
| P2.1–2.2 | 持仓账本、估值、卖出规则库、诊断 | 隐私测试；规则边界测试；换股净增益扣双边税费 |
| P3.1–3.2 | 竞技场引擎、预登记、全矩阵、排行榜 | 与 T-052 逐日一致；会计核对；确认性比较的区间 |
| P4.1–4.3 | 前端骨架、盘前作战、盘后复盘、持仓顾问台、赛马实验室 | build 零错误；E2E 数值断言 |
| P5.1 | 个人 Agent 助手 | 隐私测试；回答中的数字逐条核对 |

## 5. 断点续跑
- `scripts/auto_resume_daemon.sh`（Windows 包装：`scripts/auto_resume_daemon.bat`，另有一份 `D:\MCS_26S2课程资料\quantmind\启动V2续跑守护.bat`；本机以 systemd 用户单元 `qm-v2daemon` 运行）：
  - 只要状态机里还有没完成的任务，就用 Claude CLI 起无人值守会话，带上 `resume_prompt`；
  - **只在交互式主控停下之后接手**：桌面 App 的会话记录（含子代理）60 分钟没有更新才算停下；判断不了（目录不存在）就不接手；
  - **额度重置后先让位 12 分钟**：守护和桌面用同一份额度，会在同一时刻醒来（10-25 06:21 守护抢在桌面之前派出了六个子代理）。让位期内桌面会话记录有任何新写入，就当交互式主控已恢复、不接手；过了让位期桌面还没动静才接手；
  - 接手时写 `state/daemon.takeover.json`（active / session_log / claude_pid），续跑指令开头写明“你是守护拉起的无人值守会话”。守护被 `systemctl stop` / TERM / INT / HUP 停止时（EXIT trap）停掉会话并关闭标记；**被 kill -9、OOM、`wsl --shutdown` 或重启杀掉时 trap 不会运行**，标记会停在 active=true，`--status` 会提示它是陈旧标记，`--stop-session` 核对进程身份（启动时刻 + 进程组）后才发信号，pid 已被复用就只关闭标记。会话里子代理用 `capped.sh` 起的 `qm-*` 单元不在守护的 cgroup 里，停会话停不掉，`--stop-session` 会把它们列出来。**主控恢复工作时**按 `docs/v2/agent_brief.md` §4 的四步交接：看标记 → `--stop-session` 只停会话、不停守护 → 核对各工作树 → 读会话输出末尾，避免两个主控同时改状态机、同时合并；
  - 会话结束后：状态机有变化就算有进展、继续；没变化时才解析额度提示（只认 Claude CLI 的固定措辞，见 `scripts/v2/limit_parse.py`），睡到重置后再起；解析不到时刻就每 15 分钟重试；连续 3 次没进展就退避；全部 completed 时退出；
  - CLI 找不到时报错退出，不空转；锁不被 claude 子进程和 sleep 子进程继承。
- 验证：`tests/v2/test_auto_resume.sh`（假 CLI：额度用完 → 恢复 → 完成；Tushare 限流字样不误判；主控活跃时只等待；双守护互斥；CLI 缺失退出；重置后让位期内桌面恢复则不接手、没恢复则照常接手；`--stop-session` 连同子进程停掉会话而守护留着；守护被 TERM 时停掉会话并关闭标记）与 `tests/v2/test_p01_infra.py`（额度解析 8 种措辞含不存在的日期；状态机闸门：只给 verifying 任务记结论、报告必须在 docs/v2/judge/ 下）。WSL 里的 CLI 已登录，10-25 02:12 冒烟调用 `claude -p "只回复两个字母 OK" --max-turns 1` 返回 OK。
- **它不能唤醒桌面 App 里停下的对话**：起的是一个新的 CLI 会话，靠状态机和这份规划接上进度。
- 无人值守权限：用户 10-25 授权跳过权限确认，配置在本机 `state/daemon.env`（不进 git）。

## 6. 运行中的后台任务（不中断）
- `qm-t054h5`：T-054 的 VT 适配器训练 → 蒸馏补齐 → D2 训练与评测 → S4 对照 → D2 + render。
- 每日运行（`qm-t035`）：10-26 go_live，10-28 首次调仓；crontab 待用户安装，没装的话由主控手动启动。
