# V2 侦察驱动升级计划（2026-10-31，主控整合）

来源：Google Drive「每日报告」下 Grok bot 10-27～10-30 共 33 份日报（ArXiv 5 份、科技 8 份、GitHub 5 份、财经 10 份、一级市场 5 份），由三个只读子代理逐份阅读，并对照原始来源核实。
**Grok 日报有可查实的错误**：人形机器人国标的发布日期写错，同日油价相差 3～4 美元，成交额口径混用。因此日报只当线索，凡是要依赖的事实都以原始来源为准。

## 已排除的担忧
- **DeepSeek 别名漂移**：Line A harness 和 V2 助手请求时都显式指定 `deepseek-flash`。账本里 `model_version`（即应答的 model 字段）也全是 `deepseek-flash`。局限：别名背后的具体版本，API 不会暴露。旧的 `quantmind/agents/llm_client.py` 还在用 `deepseek-chat` 别名，但只服务旧投资 agent，不在 V2 链路上。

## 任务（已登记到 state/refactor_checkpoint.json 的 E6）
| 任务 | 内容 | 依据 | 资源 | 评估方式 |
|---|---|---|---|---|
| U1 | F7 绑定五字段校验 | NumTrace（arXiv 2610.34887）：数字对、科目错占失败声明的 67.5–81.8%，DeepSeek-V4.1-Flash 最差 | CPU，纯代码 | 预登记扰动集检出率 ≥ 90%、误拒 ≤ 5%，离线完成，不调 API |
| U5 | 出境金丝雀回归测试；过滤条件生效断言 | CrewAI 私有记忆泄漏修复、LanceDB 静默丢过滤条件、Cohere 报告 Qwen 出网 | CPU | 工程守护，登记用例清单 |
| U2 | 证据版本化 | arXiv 2610.36308：混入旧版本事实后，7B 准确率 100% → 44.6% | CPU | 先只读排查能否出现新旧并存；如能出现，再预登记配对评估 |
| U3 | 竞技场统计补强 | Cross-Bond（2610.33453） | CPU | 只作稳健性和描述，G3 已揭盲的确认性结论不改写 |
| U4 | 态势：资金面、广度、指数断点、安慰剂 | 央行 11-02 起改为每日隔夜逆回购 1.25%（已核实）；上证系列指数 10-26 修订、长鑫 10-27 计入（已核实）；10-27～10-30 指数与广度背离 | CPU | 先出只读方案和预登记；只用前瞻数据；新口径另起 regime-v4 |
| U7 | T-054 2B 的 GGUF 后端新臂 | llama.cpp 生态；D2R2 每案 332 秒 | 显卡，本机 llama.cpp-prism，不下载 | 在 T-054 预登记等价性后再跑 |

## 用户决定（10-31 11:2x）
- Tushare：沿用当前权限，缺的数据由用户自行采购（采购单另交）。11:3x 实测可用接口有 repo_daily、shibor、eco_cal、index_global、us_daily、index_weight、index_daily、daily_info、moneyflow_hsgt、margin、report_rc、hk_hold、top_list、new_share、cn_m、fx_daily。不可用的有 yc_cb、stk_shock、stk_high_shock、npr、limit_list_d、fund_portfolio、dc_member、ths_member、anns_d、major_news、stk_surv。
- 第 2 条按主控的推荐执行：“流动性危机”必须得到资金价格确认；主参照指数改为中证全指，并用全 A 等权和中位数广度辅助，上证只做展示。
- 下载已获同意：本机 Ollama 的 9B GGUF 带 `mtp.*` 张量，但命名不被 llama.cpp 识别（它要的是 `nextn_predict_layers` 和 `blk.N.nextn.*`），所以下载 unsloth 的 Q4_K_M（sha256 e8dd9481…），新臂记为 U8。
- 外盘隔夜信息和一级市场信号：既展示，也参与判断。参与判断须作为 regime-v4 特征先预登记，经前瞻数据确认后才进入线上决策；确认之前在界面上标“待验证”。
- WSL 内存：由主控决定。`.wslconfig` 改为 8 GB、16 核（备份 .wslconfig.bak_20261031_0735），重启 WSL 后生效。在那之前，占用 ≥ 2 GB 的任务一律经 `c3_scratch/heavy_run.sh` 串行执行。

## 原待决事项（已由上面的决定覆盖）
1. Tushare 权限：`stk_shock` 需要 6000 积分，`npr` 政策库需要单独开通。`repo_daily` 和 `eco_cal` 需要 2000 积分，要先确认本机 token 是否已有权限。
2. “流动性危机”标签是否必须有资金价格确认；regime 的主参照指数要不要改成等权或中证全指口径。
3. 下载：Qwen3.5-9B-MTP-GGUF（5.87 GB，Apache-2.0），以及升级 llama.cpp 以支持 draft-mtp。都需要你同意。
4. 本机推理进程的出站防火墙规则，属于系统安全设置，只能由你配置。
5. 外盘隔夜信息、一级市场信号：只展示，还是参与判断。

## 不做
RD-Agent 因子线（投入和过拟合风险都最高，等 V2 稳定后再议）、向量库或 Agent 框架迁移、Clover/DFlash/SGLang（显存不够）、Qwen3.8/Qwen4（出网行为没有自测，Qwen4 也还只是传闻）、股吧和商业融资库数据、从单次轮动归纳风格规则。

## 调度与资源
- WSL 总内存约 5 GB。子代理跑测试一律用 `scripts/capped.sh`，并设 MemoryMax。同时跑 pytest 的不超过 2 个。
- Beta 按 S1-B3 → U1 → U5 顺序做；Alpha 在 Judge 释放内存后做 U4，再做 U2；Gamma 先完成竞技场每日增量，再做 U3；T-054 的 U7 用显卡。
- 每项完成后由新的 Judge 验收。开发子代理不能自己宣布完成。
