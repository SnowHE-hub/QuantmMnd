# 手机 App 后端的部署文件（只写不装）

2026-11-14。这个目录里的东西**一样都没有装**。装不装、什么时候装，由主控和站长定。

## 装在哪里

**`~/projects/qmv2-integration` 这个检出。** 网关在进程内写账本主链，它用的账本代码必须和定时冻结任务是同一份（主控已定）。不从开发工作树（`qmv2-app-be`）跑。单元文件里的 `WorkingDirectory` 和 `PYTHONPATH` 都写死了这个检出。

## 前置条件（缺一条不装）

| # | 条件 | 谁做 | 怎么确认 |
|---|---|---|---|
| 1 | B1 到 B4 的 Judge 都通过，站长同意，代码已按既有流程合进 `qmv2-integration` | 主控、站长 | 站长本人建空文件 `~/.config/qmm/JUDGE_PASSED`；安装脚本看它 |
| 2 | `~/.config/qmm/` 目录 700 | 站长本人 | 安装脚本检查 |
| 3 | `~/.config/qmm/gateway.env`，权限 600，照 `gateway.env.example` 写。三个目录都要有 | 站长本人 | 安装脚本检查 |
| 4 | 要用心跳的话：`~/.config/qmm/heartbeat_nightly.url`、`heartbeat_export.url`，各一行地址，权限 600。**不贴进任何对话、不进仓库、不进日志** | 站长本人 | 安装脚本只看权限，不读内容 |
| 5 | nginx 按 `docs/v2/mobile_gateway.md` 第 9.2 节配好（不准有指向 `~/qm_app/` 的 `root` 或 `alias`；`proxy_cache off`；TLS 1.3；`limit_req`） | 连通与推送 | 用不带签名的请求取 `…/ops/health.json`，要拿不到 |
| 6 | 导出开关 `~/qm_app/export.enabled` | 站长本人，最后一步 | 先手工导出到临时目录并 `verify` 通过，再建它 |

## 文件

| 文件 | 是什么 |
|---|---|
| `qmm-gateway.service` | 网关的 systemd 用户单元。只监听 `127.0.0.1:8791`；`MemoryHigh=120M`、`MemoryMax=160M`；带 `--production-ledger`（它写的是生产主链，这个开关必须显式给） |
| `qmm-export.service` | 导出的一次性单元，只给手工补跑用。平时导出由下面三个补丁触发 |
| `qmm-holdings.service`、`qmm-holdings.timer` | 站长持仓比例版的一次性任务和它的定时器（开机后补一次、每天清晨一次）。**`install.sh` 不装这两个文件**：它们要打开个人持仓库，由站长本人按《站长持仓的比例版》第 7 节的前置条件手工装 |
| `gateway.env.example` | 网关的环境文件样例。三个目录，没有秘密 |
| `patches/qm-t035_cron_daily_shadow.patch` | 夜间脚本：非交易日（`OPEN = 0`）和完成之后各发一次心跳；文件末尾触发导出 |
| `patches/daily_v2.patch` | V2 增量结束后触发导出 |
| `patches/decision_ledger_daily.patch` | 账本冻结、校验之后触发导出 |
| `patches/mobile_export_heartbeat.patch` | 导出跑成之后发心跳 |
| `install.sh` | 安装脚本草稿。**默认只打印，不改任何东西** |

四个补丁都只加不删（夜间脚本那个改了一行：非交易日的退出）。它们是照 2026-11-14 的文件生成的：`cron_daily_shadow.sh` 当时 141 行，sha256 以 `e545d72e` 开头。目标文件变了，补丁会打不上，安装脚本会说出来，那时要重新生成。

夜间脚本的补丁打的是 `qm-t035`，那是生产检出，按主控裁决 D1 走它自己的合并流程，不由安装脚本偷偷改：安装脚本只有加了 `--with-patches` 才打补丁，而且先全部检查，有一个打不上就一个都不打。

## 怎么用安装脚本

```
bash deploy/mobile/install.sh                    # 只打印：前置条件满足了哪些，将要执行什么
bash deploy/mobile/install.sh --apply            # 复制两个单元文件，daemon-reload。不打补丁，不启动任何东西
bash deploy/mobile/install.sh --apply --with-patches   # 再加上打四个补丁
```

它永远不做的事：不改 crontab；不建开关文件和秘密文件；不启动、不 enable 任何单元；不碰任何 `qm-*` 生产单元。这些由站长本人做，脚本最后会把步骤列出来。

## 回滚

| 要撤的东西 | 怎么撤 |
|---|---|
| 导出 | 删掉 `~/qm_app/export.enabled`。三处触发还在，但每次都是“开关没开，什么都不做” |
| 网关 | `systemctl --user disable --now qmm-gateway.service` |
| 补丁 | `patch -R -p1 -d <检出> -i <补丁文件>` |
| 单元文件 | 删掉 `~/.config/systemd/user/qmm-*.service`，`systemctl --user daemon-reload` |
| 按用户分链 | 去掉 `gateway.env` 里的 `QM_DECISION_USER_CHAIN`，重启网关。不要删 `users/`（`docs/v2/decision_ledger_users.md` 4.2） |

已经发布的快照、已经写进账本的动作不受回滚影响，也不需要清理。

## crontab

不在这里。crontab 只有站长能改。更早的冻结那一行和它的验证报告在 `docs/v2/ledger_early_freeze.md`。
