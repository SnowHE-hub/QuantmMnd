# V2 每日增量软步骤（D3a）

- 代码：`quantmind/v2/pillars/daily.py`（步骤与判定）、`scripts/v2/daily_v2.sh`（入口：套 `capped.sh` 3G，CPU）；测试 `tests/v2/test_pillars_daily.py`（离线、临时目录）。
- 作用：每个交易日在**生产日运行之后**，把 V2 的前瞻数据往前推一天（产物根目录 `data/line_a_v2/v2/`）：
  1. 公告分类缓存补到 D（`ann_events`，只分类缓存里没有的日子）；
  2. pillars-v4 四维特征（`pillars/features/pillars-v4-2026-10-25/<D>.parquet` + 清单）；
  3. pillars-v4 评分与否决（`pillars/scores/pillars-v4-2026-10-25/<D>.parquet` / `.veto.parquet` + 清单）；
  4. regime-v3 标注延长到 D（`regime/regime-v3-2026-10-25/regime_<D>.parquet` + 清单），并核对 D 之前已有日期的标签与上一份**逐位相同**；
  5. 当日清单 `data/line_a_v2/v2/daily/<D>/manifest_<时间>.json`：每步 rc、耗时、错误与回溯、输入文件 sha256、代码提交号与实际加载代码的 blob 哈希。
- V2-A5-fwd（前瞻验证）和以后的 V2-A5b 依赖这里每天产出的评分与态势。

## 规则（软步骤）
1. **只在生产日运行完成之后跑**：完成标记 = `~/t030_scratch/logs/daily/<YYYYMMDD>/status` 里的 `ALL DONE`，或 `cron.log` 里的 `done <D>`
   （`qm-t035/scripts/line_a/cron_daily_shadow.sh` 在 ALL DONE 后写这一行）。没完成：`--wait-minutes N` 内每分钟看一次，到时仍没完成就退出（rc 3），什么也不写。
   不读写生产目录（`qm-t035`、`~/qm_fwd_root`），只读数据湖、价格面板、每日运行的 F2（研究池）。
2. **失败只记录**：每一步单独 try，失败写进清单，后续不依赖它的步骤照常跑（评分依赖特征：特征失败时评分记为 skipped）；最后整体 rc = 1。不影响、不修改生产日运行。
3. **只写新路径、不覆盖**：同日产物已存在时重新计算并逐位比对——相同则记 `identical` 跳过；不同则把新结果另存为 `<名>.conflict-<时间>.parquet`、该步失败，两份都保留，由人决定。
4. **补跑**：`--from D1 --to D2` 按交易日顺序补；遇到某天生产运行还没完成就停在那一天（后面的不跑，不跳天）。
5. 内存：`capped.sh` 3G 单元，单元名带时间戳（`qm-alpha-daily-v2-<时间>`），日志 `~/t030_scratch/logs/capped/<单元>.log` 不同名覆盖。实测单日约 70 秒（10-23：公告 4.5 s、特征 40 s、评分 0.5 s、态势 24 s），在 3G 上限内完成。

## 用法
```bash
bash scripts/v2/daily_v2.sh                                   # D = cron.log 里最近一次 "done" 的日期
bash scripts/v2/daily_v2.sh --as-of 2026-10-26 --wait-minutes 180
bash scripts/v2/daily_v2.sh --from 2026-10-26 --to 2026-10-30  # 补跑
```
退出码：0 全部成功（或非交易日）；1 有步骤失败（看当日清单）；3 生产日运行未完成、没有执行。

## 建议的定时方式（**没有安装**；crontab / systemd timer 是持久配置，需要用户同意，由主控去问）
- 方案 A（推荐）：独立的 cron 行，在生产日运行通常完成之后：
  `30 4 * * 2-6 bash /home/lenovo/projects/qm-t035/scripts/v2/daily_v2.sh --wait-minutes 240 >> /home/lenovo/t030_scratch/logs/daily/v2.log 2>&1`
  （生产运行 00:30 开始、近几天 02:51–06:36 完成；04:30 起最多再等 4 小时；周二到周六处理前一个交易日。路径以合进 main / qm-t035 之后的位置为准。）
- 方案 B：挂在 `cron_daily_shadow.sh` 写出 `done <D>` 之后调用（要改生产脚本，属于主控的文件域）。
- 两种方式都只会读取生产产物；生产运行失败或没跑时，本步骤 rc 3 退出、不写任何东西。

## 2026-10-23 实跑核对（2026-10-26，提交 68fe76d）
- 命令：`bash scripts/v2/daily_v2.sh --as-of 2026-10-23`；单元 `qm-alpha-daily-v2-20261026T123447`，rc 0。
- 清单 `data/line_a_v2/v2/daily/2026-10-23/manifest_20261026T123557.json`：ann rc 0（缓存已全，新写 0 天）；features rc 0 `identical`（1470 行，29 个输入签名）；
  scores rc 0 `identical`、veto `identical`（201 只否决）；regime rc 0 `identical`（态势 liquidity_crisis；目录里没有更早的 regime-v3 文件，前缀核对这次没有触发）。
- 全部产物目录里没有 `conflict` 文件 → 每日脚本的结果与回填产物逐位相同。
- 2026-10-26 是第一个前瞻交易日：生产日运行写出 `done 2026-10-26` 之后执行（届时前缀核对会对 regime_2026-10-23 逐位比较）。
