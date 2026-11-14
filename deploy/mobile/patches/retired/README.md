# 退役的补丁（只留作记录，安装脚本不再用）

这三个补丁原来由 `install.sh --with-patches` 打在 `qmv2-integration` 检出自己身上，打完不提交，生产检出会变脏（Judge B4 的 C4）。
APP-B6 起，它们的内容改成正常提交进了本仓库的脚本，并且默认关：

| 补丁 | 现在在哪里 |
|---|---|
| `daily_v2.patch` | `scripts/v2/daily_v2.sh` 末尾的“手机快照导出”一段 |
| `decision_ledger_daily.patch` | `scripts/v2/decision_ledger_daily.sh` 校验之后的“手机快照导出”一段 |
| `mobile_export_heartbeat.patch` | `scripts/v2/mobile_export.sh` 末尾的导出心跳 |

和补丁的区别：两处触发前先问一次 `mobile_export.sh --enabled-check`，开关没开时不起进程、不写日志。
