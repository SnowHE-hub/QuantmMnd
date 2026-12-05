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
| 5 | **D7：只走 Tailscale，网关直连 TLS，不用 nginx**（nginx 方案不采用，见 `docs/v2/mobile_gateway_d7.md`）。网关证书 `~/.config/qmm/tls/server.crt`、`server.key`（600 或 400，属主是自己，不是符号链接）已由站长生成；tailscaled 在跑，`tailscale0` 上有 `100.76.31.31`；Tailscale 访问规则只放行手机到这台电脑（`tag:qm-gw`）的 8791（TCP）；Windows 登录时启动 WSL 的计划任务已建 | 站长本人 | 安装脚本只看证书和私钥在不在、是不是真文件、能不能读、私钥的权限和属主（不读内容）；访问规则按 `user/README.md` 第 4 步（A4）验证；网关起来之后用不带签名的请求取 `…/ops/health.json`，要拿不到（401） |
| 6 | 导出开关 `~/qm_app/export.enabled` | 站长本人，最后一步 | 先手工导出到临时目录并 `verify` 通过，再建它 |

## 文件

| 文件 | 是什么 |
|---|---|
| `qmm-gateway.service` | 网关的 systemd 用户单元。D7：只监听 tailnet 地址 `100.76.31.31:8791`，自己终止 TLS 1.3（`--tls-cert`、`--tls-key` 指向 `~/.config/qmm/tls/`）；启动前用 `wait_tailnet.sh` 等 `tailscale0` 上出现这个地址（最多 120 秒）；`MemoryHigh=120M`、`MemoryMax=160M`；带 `--production-ledger`（它写的是生产主链，这个开关必须显式给） |
| `wait_tailnet.sh` | 网关单元的 `ExecStartPre`：等 tailnet 地址出现在接口上。只读，只运行 `ip` 看地址。tailscaled 是系统级单元，用户单元的 `After=`/`Wants=` 管不到它，所以靠这个等 |
| `qmm-export.service` | 导出的一次性单元，只给手工补跑用。平时导出由夜间脚本、V2 增量、账本冻结之后的三处触发（见下） |
| `qmm-holdings.service`、`qmm-holdings.timer` | 站长持仓比例版的一次性任务和它的定时器（开机后补一次、每天清晨一次）。**`install.sh` 不装这两个文件**：它们要打开个人持仓库，由站长本人按《站长持仓的比例版》第 7 节的前置条件手工装 |
| `gateway.env.example` | 网关的环境文件样例。三个目录，没有秘密 |
| `patches/qm-t035_cron_daily_shadow.patch` | 夜间脚本：非交易日（`OPEN = 0`）和完成之后各发一次心跳；文件末尾触发导出 |
| `patches/retired/` | 三个退役的补丁（V2 增量、账本冻结之后触发导出；导出之后发心跳），只留作记录。APP-B6 起它们是本仓库脚本里的正常提交，见下 |
| `install.sh` | 安装脚本草稿。**默认只打印，不改任何东西** |

**本仓库里的三处（APP-B6，Judge B4 的 C4）**：原来是补丁，由安装脚本打在 `qmv2-integration` 检出自己身上、打完不提交，会让生产检出变脏。现在是正常提交，随合并进 integration：

| 脚本 | 加的东西 | 开关没开时 |
|---|---|---|
| `scripts/v2/daily_v2.sh` 末尾 | 触发一次导出 | 只运行一次 `mobile_export.sh --enabled-check`（不打印、不写），不起单元、不写日志 |
| `scripts/v2/decision_ledger_daily.sh` 校验之后 | 触发一次导出；另加退出码 5（主链尾部坏了，事后改动 19）原样报出 | 同上 |
| `scripts/v2/mobile_export.sh` 末尾 | 导出跑成之后发心跳（只发不带正文的 GET） | 脚本在开头就退出了，走不到这里；没有 `heartbeat_export.url` 也不发 |

开关只有一处：`QM_MOBILE_EXPORT=1` 或开关文件 `~/qm_app/export.enabled`（`mobile_export.sh` 里判断）。合入之后、站长建开关文件之前，对生产没有任何影响。

**只剩夜间脚本一个补丁**，它打的是 `qm-t035`（生产检出，按主控裁决 D1 走它自己的合并流程）。它只加不删（改了一行：非交易日的退出），照 2026-11-14 的文件生成：`cron_daily_shadow.sh` 当时 141 行，sha256 以 `e545d72e` 开头。安装脚本检查和打补丁都带 `-F0`（Judge B4 的 C5）：上下文有一行对不上就说“打不上”，不模糊匹配；只有加了 `--with-patches` 才打，打不上就不打。APP-B7 起顺序是“先检查全部补丁 → 再装单元文件 → 再打补丁”：有补丁打不上时，单元文件也不装、不 `daemon-reload`。补丁加的导出触发也先问一次 `mobile_export.sh --enabled-check`，开关关着时不起进程、不写日志，夜间脚本的退出码不受影响（Judge B6 知情项 4、5）。

## 怎么用安装脚本

```
bash deploy/mobile/install.sh                    # 只打印：前置条件满足了哪些，将要执行什么
bash deploy/mobile/install.sh --apply            # 复制两个单元文件，daemon-reload。不打补丁，不启动任何东西
bash deploy/mobile/install.sh --apply --with-patches   # 再加上给 qm-t035 的夜间脚本打补丁（-F0）
```

它永远不做的事：不改 crontab；不建开关文件和秘密文件；不启动、不 enable 任何单元；不碰任何 `qm-*` 生产单元。这些由站长本人做，脚本最后会把步骤列出来。

## 回滚

| 要撤的东西 | 怎么撤 |
|---|---|
| 导出 | 删掉 `~/qm_app/export.enabled`。三处触发还在，但每次都是“开关没开，什么都不做” |
| 网关 | `systemctl --user disable --now qmm-gateway.service` |
| 夜间脚本的补丁 | `patch -R -p1 -F0 -d ~/projects/qm-t035 -i deploy/mobile/patches/qm-t035_cron_daily_shadow.patch` |
| 单元文件 | 删掉 `~/.config/systemd/user/qmm-*.service`，`systemctl --user daemon-reload` |
| 按用户分链 | 去掉 `gateway.env` 里的 `QM_DECISION_USER_CHAIN`，重启网关。不要删 `users/`（`docs/v2/decision_ledger_users.md` 4.2） |

已经发布的快照、已经写进账本的动作不受回滚影响，也不需要清理。

## crontab

不在这里。crontab 只有站长能改。更早的冻结那一行和它的验证报告在 `docs/v2/ledger_early_freeze.md`。
