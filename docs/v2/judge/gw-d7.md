<!-- 代录说明：本文件由主控从 外援产出/QuantMind手机App_Judge_GW-D7_20261116.md 原样代录（2026-12-06）。合并按 nodump-integ 报告 N-1（__main__.py 取并集）、Q-1（test_install_prep.py 整份保留 D8 一侧；伪终端驱动以 D8 的严格做法为准）、Q-2（README 取 D14 写法，第 3 条用“给网关用”）解冲突。 -->

# QuantMind 手机 App：Judge 复核 GW-D7（网关直连 TLS）

2026-11-16（悉尼），独立 Judge。复核对象：分支 `v2/gw-d7-direct-tls`，`df2ff1b..ed6071d`（69317cf 预登记、5556fa5 代码、e040d45 测试、ed6071d 文档）。
结论以我自己读代码、跑探针、做变异的结果为准；开发者的自述只作参考。

## 结论：不通过

阻塞问题只有一条，P2-1：**新文件 `transport.py` 里的 `import socket` 让基线上通过的 `test_mobile_gateway.py::test_c5_no_forwarding_whitelist_only_and_nothing_read_from_disk` 失败**（网关包里不许导入 `socket`，这是 C5 立下的“进程里没有任何网络客户端”的规则）。和 `v2/app-amounts` 合并后，`test_mobile_amounts.py::test_c12_push_and_heartbeat_carry_no_amounts` 也因为同一行失败。开发者的变异只跑了 `test_mobile_gw_transport.py` 和 `test_mobile_deploy.py`，没有跑 `test_mobile_gateway.py` 全文件，所以没发现。修法只有两行（见 P2-1），修好后可以快速复核。

除此之外，外部评审第 5 节第 6、7 条指出的三件事（服务文件与 D7 不一致、握手在主线程里且无超时、不等 tailscale 就启动）都已解决，我用自己的探针在缺省时限下实测过。下面另列 12 条 P3 建议，其中 4 条是测试缺口（我的 21 个变异里存活 4 个，代码本身行为正确，已给出能杀死它们的探针）。

## 1. 我做了什么（环境与边界）

- 自建工作树：`~/c3_scratch/judge_gwd7/wt`（ed6071d，只读跑测试）、`mut`（ed6071d，变异用，每个变异后 `git checkout` 还原）、`base`（df2ff1b，基线）、`merge`（ed6071d 上试合并 `v2/app-amounts`，跑完 `git merge --abort`）。四个都是 detached HEAD，没有建分支、没有提交。
- 探针都在 `~/c3_scratch/judge_gwd7/probes/`：`probe_gw.py`（并发与超时、TLS、监听地址）、`probe_gaps.py`（存活变异的补充探针）、`fake_ip.sh`（合成 ip 输出测等待脚本）、`ns_probe.sh` + `ns_gw.py`（私有网络命名空间里的真实 ip 和重绑定实验）、`mutate.py`（21 个变异）。
- 遵守的约束：只监听 127.0.0.1 随机端口；网络命名空间实验用 `unshare -rn` 建的私有命名空间、地址用 `100.64.0.1`，不碰宿主网络、没有监听 `100.76.31.31`；证书都在临时目录现造；没有启动真实网关，没有 enable/start 任何单元；没有读 `~/.config/qmm/tls/` 下任何文件内容；没有打开、列出或创建个人目录；没有改 integration、开发者工作树和其他分支，没有 push、没有改 crontab、没有 stash。宿主上唯一的读操作是 `ip -o -4 addr show dev tailscale0`（只看输出格式，报告里把地址打码）。
- 00:30–05:00 只跑了轻量测试和探针（单进程、峰值约 430 MB）；四个含 `test_mobile_gateway.py` 全文件的回归（分支、基线、试合并、修法验证）在 05:00 之后经 `heavy_run.sh` 跑；另有一次误跑见第 8 节末尾。

## 2. 并发和超时（核实项 1）

全部在 127.0.0.1 随机端口、**缺省 Limits**（握手 10 s、请求 20 s、上限 16、单次读写 15 s）下实测，除非注明。复现：`cd ~/c3_scratch/judge_gwd7/probes; python probe_gw.py ~/c3_scratch/judge_gwd7/wt stalls plain slowread cap trickle`（另一组：`thread hosts tls main leak keepalive`，`thread` 要单独跑，它临时改了 `Thread.start`）。

| # | 场景 | 结果 |
|---|---|---|
| 1a | 同时挂 3 个卡住的握手：连上不发、只发 1 字节 `0x16`、只发半个 ClientHello | 正常 HTTPS 请求 5 次全部 200，每次约 0.045 s |
| 1b | 再加 TLS 慢头、TLS 慢体（每 0.5 s 一字节）、握手慢滴（每 0.3 s 一字节） | 进行中正常请求 3 次全部 200，约 0.045 s |
| 1c/1d | 上述卡住的握手、慢滴握手 | 9.5–10.0 s 被关（握手总时限按截止时刻计，慢滴也照样到点） |
| 1e | TLS 慢头、慢体 | 都在 20.0 s 被关，假网关的 handle 没有被调用 |
| 2 | 明文：慢头、慢体；只发 1 字节 `G` 就不动 | 慢头/慢体 20.0 s 被关；1 字节后不动 15.0 s 被关（单次读空闲时限）；期间正常请求 200 |
| 3 | 慢读：请求一个 48 MB 响应、客户端从不读 | 同一服务器上别的请求 0.047 s 拿到 200；写到 15.0 s 超时，名额归还 |
| 5a | 挂 15 个不动的连接，再来一个正常请求 | 200（第 16 个名额，差一正确） |
| 5b | 挂满 16 个后再连 | 原始连接 0.00 s 被关；HTTPS 请求 0.001 s 失败（SSLEOFError），不挂住 |
| 5c | 满载时再连 200 个 | 全部立即被关，工作线程数不涨 |
| 5d | 异常路径各 20 次：垃圾字节、握手中途 RST、处理函数抛异常、握手完成后立刻 RST | 名额全部归还，随后 20 个正常请求全 200 |
| 6 | 握手 0.5 s、请求 0.5 s、上限 2：10 个握手超时 + 6 个读超时 | 名额全部归还，正常请求 200 |
| 7 | 让 `Thread.start` 失败 3 次（模拟“建不了线程”） | socketserver 走 `handle_error` + `shutdown_request`，名额归还 |
| 8 | 保持连接，请求时限 2 s：5 个请求各隔 1.5 s（总 6 s） | 5 个都 200，始终同一连接；之后空闲 2.5 s 被断（空闲算进下一个请求） |
| 8b | 同一保持连接上的第 2 个请求慢发头 | 1.7 s 被断（第 2 个请求同样受时限） |
| 11 | 300 个“连上即 RST”的连接 | 之后主线程照常 accept，正常请求 0.045 s |

主线程上还有没有别的阻塞：读了 Python 3.11 `socketserver._handle_request_noblock` 的路径——`select` → `accept` → `verify_request`（`admit`，只拿一把锁、O(1)）→ `process_request`（建线程）或 `shutdown_request`（被拒时 `shutdown(SHUT_WR)` + `close`，都不阻塞，没有 SO_LINGER）。accept 之后、开线程之前没有任何读写、DNS 或 TLS 调用。`HTTPServer.server_bind` 里的 `socket.getfqdn(host)` 会做一次反向解析，但只在启动时一次，不在每个连接上。结论：**主线程不会再被单个连接卡住**。

开发者自述逐条核对：主线程只 accept（是）；上限 16、满了直接关（是）；工作线程握手 10 s 总时限（是）；读请求总时限 20 s、单次读 15 s（是）；“写每块前重设 15 秒”——准确说法是每次 `write()` 调用前设一次 15 s，然后按 64 KB 分块 `sendall`，每块各自有 15 s 时限（`sendall` 的超时按单次调用计），效果等同。

## 3. TLS（核实项 2）

- `ssl.PROTOCOL_TLS_SERVER` + `minimum_version = TLSv1_3`。实测 1.3 客户端协商到 `TLSv1.3`；最高 1.2 的客户端被拒（`TLSV1_ALERT_PROTOCOL_VERSION`）；不信任这张证书的客户端失败（`CERTIFICATE_VERIFY_FAILED`）。证书在临时目录现造（ECDSA P-256）。
- 证书错误路径（探针 9b）：证书不存在、私钥不存在（FileNotFoundError）、证书和私钥不配对、垃圾内容（SSLError）、证书路径是目录（IsADirectoryError），**都报错且端口不留绑定**（之后同一端口能重新绑定）。命令行里这些都是 `OSError` 子类，`main` 打“起不来”、退出 2。
- 加口令的私钥在没有终端的进程里（`setsid … < /dev/null`，模拟 systemd）0.08 s 就失败，不会卡着等口令（探针 9c）。

## 4. 监听地址检查（核实项 3）

- 顺序：`check_host` 和“非回环必须带 TLS”两道检查都在 `ThreadingHTTPServer(...)`（绑定）之前。我把 `TCPServer.server_bind` 换成抛异常的函数，五种坏地址全部在绑定之前就 `ValueError`（探针 10b）。
- 绕过尝试（探针 10，缺省 / `--allow-lan` 两列）：`"100.76.31.31 "`、`" 100.76.31.31"`、带换行、`100.76.31.31/32`、全角数字、`0x644c1f1f`、`1682710303`、`100.76.31.031`、`0100.76.31.31`、`100.76.8031`、`100.76.31.31%tailscale0`、`localhost`、`tailscale0`、`qm-pc`、空串、`0`：**两列都拒绝**。`::ffff:100.76.31.31`、`::ffff:0.0.0.0`、`::ffff:8.8.8.8`、`0.0.0.0`、`::`、`224.0.0.1`：两列都拒绝。
- 放行的只有回环、`100.64.0.0/10`；`--allow-lan` 额外放行 `is_private` 为真的地址。服务器是 `AF_INET`，IPv6 字面量（`::1`、`fd7a:115c:a1e0::1`、`fe80::1%eth0`）即使通过检查也绑定不上（`gaierror`）。`::ffff:127.0.0.1` 会被当作回环放行，实际绑到 `127.0.0.1`，无害。
- 旧 `check_host` 不放行 `100.76.31.31` 的问题确实存在（Python 3.11.15 里 `100.64.0.0/10` 的 `is_private` 为假），已修。
- 见 P3-5：`--allow-lan` 时会放行几个并不是“局域网”的特殊段。

## 5. wait_tailnet.sh（核实项 4）

- 合成 ip 输出（`fake_ip.sh`，13 种）：真实格式、多行中第二行、peer 写法 → 0；前缀 `100.76.31.3`、更长 `100.76.31.310`、`1100.76.31.31`、点当通配 `100x76x31x31`、目标地址只出现在 `peer`/`brd`/label 位置、空输出、`inet` 在行尾、`inet6` 行 → 1。awk 用 `==` 逐字比较 `inet` 后面那个字段去掉 `/前缀长度` 的部分，**是精确匹配**。
- 真实 ip（私有命名空间，`ns_probe.sh`）：接口不存在 → 2 s 后退出 1 并给出提示；接口上只有 `100.64.0.10`、`100.64.0.11/10` 时等 `100.64.0.1` → 1；3 秒后才加上地址 → 第 3 秒退出 0；地址在别的接口上 → 1；脚本前后 `ip addr`、全部路由表、`ip_nonlocal_bind`/`ip_forward` 完全一样（只读）。
- 上限：参数校验 1–9999 秒，到点退出 1；非法参数退出 2 且不调用 ip（开发者测试已覆盖，我的变异 J17 也被杀）。单次 `ip` 调用本身没有超时（P3-9），由 `TimeoutStartSec=180` 兜底。

## 6. 服务文件和 install.sh（核实项 5）

- `systemd-analyze --user verify`：`qmm-gateway.service`、`qmm-export.service` 都 rc=0、无任何警告（复制到临时目录验证，没有 enable、没有 start；`systemctl --user list-unit-files 'qmm-*'` 为空）。系统模式 verify 也 rc=0。
- 内容核对：`ExecStart` 是 `--host 100.76.31.31 --port 8791 --tls-cert … --tls-key … --production-ledger`；`ExecStartPre=/bin/bash …/wait_tailnet.sh 100.76.31.31 tailscale0 120`，地址与 `--host` 一致；`TimeoutStartSec=180` > 120；`Restart=on-failure`、`RestartSec=10`。`After=/Wants=tailscaled.service` 在用户单元里不起作用，注释写明了，真正的顺序靠 `ExecStartPre`，判断正确。
- `install.sh`（`QMM_*` 指到临时目录、`QMM_SYSTEMCTL=echo`）：私钥 600 → 满足；400、640、644、符号链接 → 不满足、`--apply` 退出 3；没有证书 → 不满足；输出里没有合成文件的内容（只 `stat`/`-f`）。`bash -n` 两个脚本都通过。几处可以更准确，见 P3-8。

## 7. Tailscale 访问规则（核实项 6）

查了 Tailscale 官方文档（只读，未登录）：`tests` 的 `src` 可以是 user、group、tag 或**映射到 IP 的 host 别名**；`accept`/`deny` 里是 `host:port`、单个数字端口，可以用 host 别名，不能用 `*` 和 CIDR；省略 `proto` 时检查 TCP 或 UDP。`acls` 的 `src`/`dst` 可以用 `hosts` 里的别名；省略 `proto` 时规则覆盖 TCP 和 UDP；策略是“缺省拒绝”，只有写出来的才放行。

对 `deploy/mobile/user/README.md` 4.2 节的示例：

- 语法正确（HuJSON，允许注释和尾逗号）。`tests` 里 `"src": "qm-phone"` 是 host 别名，按文档管理台接受。
- 效果：整份替换后只有一条 `qm-phone → qm-pc:8791`，原来的 `{"action":"accept","src":["*"],"dst":["*:*"]}` 或 `grants` 里的全放行都不会留下，`ssh: []` 关掉 Tailscale SSH。**确实只放行手机到 8791**（TCP 和 UDP 的 8791；UDP 上没有服务，无害，但可以收紧到 TCP）。
- 副作用要让站长知道（文档已写一部分）：整份替换会同时删掉原文件里的其他段（`tagOwners`、`nodeAttrs`、`autoApprovers`、出口节点/子网路由的放行等），tailnet 里其他设备之间的互访也一并断掉，不只是“这台电脑”。见 P3-1。

更稳妥的写法（建议写进文档作为“推荐”，原写法保留为“最简”）：给 WSL 这台机器打 tag，手机仍用 host 别名（手机打 tag 会变成“tagged device”，失去用户身份，Android 上也不方便）；用户邮箱写占位符：

```jsonc
{
  "tagOwners": {
    "tag:qm-gw": ["<站长的 Tailscale 登录邮箱>"],   // 只有站长能给机器打这个 tag
  },
  "hosts": {
    "qm-phone": "100.x.y.z",                          // 手机的 tailnet 地址
  },
  "acls": [
    {"action": "accept", "proto": "tcp", "src": ["qm-phone"], "dst": ["tag:qm-gw:8791"]},
    // 站长自己的其他设备如果还要访问别的东西，在这里另写明确的规则；不要写回 "*"
  ],
  "ssh": [],
  "tests": [
    {"src": "qm-phone", "proto": "tcp", "accept": ["tag:qm-gw:8791"],
     "deny": ["tag:qm-gw:22", "tag:qm-gw:443", "tag:qm-gw:5432", "tag:qm-gw:8780", "tag:qm-gw:8799"]},
  ],
}
```

- 在管理台 Machines 页对这台机器“Edit ACL tags…”加上 `tag:qm-gw`。tag 跟着机器走，以后机器重装、地址变了规则仍然对；打了 tag 的机器缺省关闭密钥过期，与评审第 5 节第 2 条“电脑已关闭密钥过期”一致。
- 如果用 grants 语法：`{"src": ["qm-phone"], "dst": ["tag:qm-gw"], "ip": ["tcp:8791"]}`，效果相同。
- 不建议用 `"src": ["<站长邮箱>"]`：那会放行站长名下的所有设备（包括笔记本），比只放手机宽。
- 手机的 host 别名在手机被移除再加入、地址变了时会失效，但失效方向是“连不上”（安全的一边），文档已写要回来改。

## 8. 回归（核实项 7）

05:02 之后经 `heavy_run.sh`（4G）跑，`--no-cov -p no:cacheprovider -rfE`；失败名单逐条比对：

| 树 | 测试文件 | 结果 | 失败 |
|---|---|---|---|
| 基线 df2ff1b（`base`） | gateway、deploy、install_prep | **120 passed** | 无 |
| 分支 ed6071d（`wt`） | 上面三个 + transport | **1 failed, 147 passed** | `test_mobile_gateway.py::test_c5_no_forwarding_whitelist_only_and_nothing_read_from_disk` |
| 试合并 ed6071d + v2/app-amounts（`merge`，按第 11 节解决冲突） | gateway、transport、amounts | **2 failed, 156 passed** | 上面那条，加 `test_mobile_amounts.py::test_c12_push_and_heartbeat_carry_no_amounts` |

两条失败的断言都是 `AssertionError: transport.py` / `('transport.py', 'socket')`，`assert not ['import socket']`：测试逐个读 `quantmind/v2/mobile_gw/*.py` 的 import 行，含 `socket` 就失败。基线没有这个文件，所以基线通过。这是本分支新引入的回归，见 P2-1。

其余：`test_mobile_deploy.py` 13 条、`test_install_prep.py` 11 条、`test_mobile_gw_transport.py` 28 条全部通过；`test_mobile_gw_transport.py` 单独连跑 10 次全部 28/28。

修法验证：在 `mut` 工作树里按 P2-1 的修法 a 改两行（去掉 `import socket`，`shutdown(socket.SHUT_WR)` 改 `shutdown(1)`），经 `heavy_run.sh` 跑 `test_mobile_gateway.py` 全文件 + `test_mobile_gw_transport.py`：**124 passed**（05:54–06:14）。跑完 `git checkout` 还原。

说明一处我自己的失误：05:35 前后我想只跑 `test_mobile_gateway.py` 的前 11 条来验证修法，命令里的测试编号列表为空，pytest 退回到了仓库的缺省测试路径，在 `mut` 工作树（ed6071d 原样）上**跑了一遍全仓库测试**（17 分钟，没有经过 `heavy_run.sh`；结果 13 failed、11 errors、5211 passed，没有基线可比，不作为任何判断依据）。第二遍（带修法）启动后我立刻停掉了，`mut` 工作树已还原、`git status` 为空。时间在 05:00 之后、11:15 之前，不在禁止时段内，但它没有走全局的重任务锁，特此说明。

## 9. 预登记（核实项 8）

- 69317cf（00:22:41）只新增 `docs/v2/mobile_gateway_d7.md` 一个文件，早于代码提交 5556fa5（00:37:00）。
- 之后只有 ed6071d 动过这个文件：在第 9 节之后插入“10. 结果”，原“10. 不做的事”改号为“11.”，内容一字未删。`git diff 69317cf ed6071d -- docs/v2/mobile_gateway_d7.md` 只有新增行和这一行标题改号。符合“只增不删”（标题改号见 P3-12）。
- 预登记的 T1–T10、M1–M14 都落在测试里；偏离（上限缺省 16、T10 放进 `test_mobile_deploy.py`）在第 10 节如实写了。

## 10. 变异（核实项 9）：21 个，17 个被现有测试杀死，4 个存活

每个变异只改一处，跑 `test_mobile_gw_transport.py`、`test_mobile_deploy.py`、`test_install_prep.py` 全部 52 条（J11 另跑 `test_mobile_gateway.py -k "c12 or c13 or tls or TLS or lan"`）。复现：`python ~/c3_scratch/judge_gwd7/probes/mutate.py [J1 …]`（在 `mut` 工作树里改、跑、`git checkout` 还原，最后打印 CLEAN）。

| # | 变异 | 结果 | 杀死它的测试 |
|---|---|---|---|
| J1 | 握手不设时限（`settimeout(None)`） | 杀死 | T2 |
| J2 | 握手只吞 `SSLError`，超时等 `OSError` 抛到 `handle_error` | 杀死 | T2（回溯） |
| J3 | 单次读等待取 `max(空闲, 剩余)` | 杀死 | T3 TLS×2、T6 明文 |
| J4 | 写之前不把超时恢复成空闲时限 | **存活** | —（我的探针能杀，见 P3-2） |
| J5 | `admit` 放行但不记账 | 杀死 | T1、T4、T5 等 |
| J6 | 归还用错键（名额泄漏） | 杀死 | T1、T2、T5 等 |
| J7 | 不装 `verify_request`（无上限） | 杀死 | T1、T4、T5 等 |
| J8 | 握手前就 `alive=True` | 杀死 | T2 |
| J9 | 请求中途的 `ssl.SSLError` 不吞 | **存活** | —（我的探针能杀，见 P3-2） |
| J10 | `finish` 不显式关 TLS 套接字 | **存活** | —（我的探针能杀，见 P3-2） |
| J11 | TLS 最低版本降到 1.2 | 杀死 | `test_install_prep` 的 TLS 1.3 握手、`test_c12_c13_real_process_tls…` |
| J12 | 去掉 `0.0.0.0`/`::` 检查 | 杀死 | T7×2 |
| J13 | TLS 只要给一半（`cert or key`） | 杀死 | T7 |
| J14 | 地址检查挪到绑定之后 | 杀死 | T7（不许绑定） |
| J15 | tailnet 段写成 `/11` | 杀死 | T7 |
| J16 | 等待脚本用不锚定的 awk 正则比地址 | 杀死 | T8 前缀 |
| J17 | 等待脚本不限定接口 | 杀死 | T8、T9 |
| J18 | 服务文件 `Restart=no` | **存活** | —（见 P3-3） |
| J19 | 安装脚本只看私钥有没有权限位 | 杀死 | `test_install_script_apply_refuses…` |
| J20 | `TimeoutStartSec=90`（小于等待上限） | 杀死 | T9 |
| J21 | 上限差一（`>=` 改 `>`） | 杀死 | T5 |

存活的四个都是**测试缺口，不是代码缺陷**：原代码在对应探针下行为正确，变异后探针失败（`probe_gaps.py` 的输出：原代码 J4/J9/J10 三项 PASS；J4 变异只送出 1.9 MB/24 MB；J9 变异把 `ssl.SSLError: record layer failure` 的整段回溯打到标准错误；J10 变异 5 个请求留下 5 个 `unclosed SSLSocket` ResourceWarning——CPython 靠引用计数仍会关掉它，所以现网无害）。

另：第一轮跑 J18 时 `test_install_prep.py::test_gen_ca_outputs_formats_permissions_and_encrypted_ca_key` 失败过一次，单独重跑 J18 和该测试 3 次都通过，判定为该测试的偶发失败，与本次改动无关（见 P3-11）。开发者记录的 T5 竞争（e040d45 的修法）我连跑 `test_mobile_gw_transport.py` 10 次全部 28/28 通过。

## 11. 遗留问题评估（核实项 10）

| 遗留 | 判断 | 理由和做法 |
|---|---|---|
| 与 `v2/app-amounts` 合并冲突 | **不需要在本分支修，合并时按下面的方案解决** | `git merge-tree --write-tree ed6071d v2/app-amounts`：只有 `quantmind/v2/mobile_gw/__main__.py` 一处冲突（`serve()` 开头），`app.py`、`mobile_gateway.md`、`test_mobile_gateway.py` 自动合并。方案：保留 app-amounts 的 `error_line()` 和 `class Server(ThreadingHTTPServer)`（`handle_error` 只打一行），保留 D7 的 `serve()` 签名（`allow_lan`、`limits`）、两道检查和 `try/except` 关端口，把建服务器那一行改成 `srv = Server((host, port), make_handler(gw))`；`main()` 里 app-amounts 的 `harden()` 和 `core_dumps` 字段原样保留。`ConnectionGuard.attach` 只设实例属性、换处理类，与 `Server` 子类叠加没有问题。我在 `merge` 工作树里按这个方案解决后跑了测试（第 8 节）：除了 P2-1 那一行 `import socket` 在两个文件里引起的两条失败，其余 156 条全部通过；P2-1 修好后合并不会再有别的问题。合并后 `GuardedHandler.setup` 里重新抛出的异常和处理函数里的异常都走 `Server.handle_error` 的一行输出，正好去掉了本分支现在还会打整段回溯的那一处（P3-10）。 |
| 没有按来源限速 | **不必现在修** | Tailscale 规则只让手机连 8791；连接数上限和读写时限已经限制了占用。唯一的来源就是手机本身；手机被拿走时应先吊销设备、从 tailnet 移除。可以以后在 `admit` 里加“每个来源 IP 最多 N 个连接”（P3-6）。 |
| tailscaled 重启后网关还能不能工作 | **有了实验证据，上线当天再在真机上做一次即可** | 私有命名空间里：网关绑 `100.64.0.1:18791`，删掉整个 `tailscale0` 接口 → 连接失败；重建接口并加回地址 → **同一个监听套接字**照常 200；只删地址再加回同样恢复。Linux 绑定到具体地址的监听套接字不随接口消失而失效。真实的 tailscaled 重启没有做（约束不允许），A4 4.6 的上线检查保留。 |
| WSL 在 Windows 重启后不自动启动 | **不是本分支的代码问题，但在“依赖手机随时可用”之前必须解决** | 建议在 Windows“任务计划程序”里建一个“用户登录时”触发的任务，运行 `wsl.exe -d Ubuntu --exec /bin/true`（WSL 是按用户的，“系统启动时”触发不可靠）。配合已有的 `instanceIdleTimeout=-1` 和 Linger=yes，登录后网关和定时任务会起来。写进 A4 作为一步（P3-7）。 |

## 12. 阻塞问题（P0–P2）

**P2-1 `transport.py` 的 `import socket` 让 C5 回归测试失败（合并后 C12 的同类测试也失败）。**

- 现象：`quantmind/v2/mobile_gw/transport.py` 第 20 行 `import socket`，只为了第 126 行的 `socket.SHUT_WR` 这个常量。`test_c5_no_forwarding_whitelist_only_and_nothing_read_from_disk`（第 398–403 行）和 app-amounts 的 `test_c12_push_and_heartbeat_carry_no_amounts`（第 692 行）都规定网关包里的任何文件不许导入 `socket`、`http.client` 等，用来保证“进程里没有能往外连的东西”。现在两条都红。
- 为什么是阻塞：基线全绿、分支变红，是本次改动引入的回归；合进 integration 后主控的回归会直接失败。代码本身没有往外连（审计钩子那一半照样通过，我的探针也没看到任何对外连接），所以定为 P2 而不是更高。
- 修法（二选一，我倾向 a，不放宽 Judge 立下的规则）：
  a. 去掉 `import socket`，`self._tls.shutdown(socket.SHUT_WR)` 改成 `self._tls.shutdown(1)` 并注释“1 = SHUT_WR，不导入 socket（C5）”。`ssl` 模块不导出 `SHUT_WR`，所以只能写数字或从 `_socket`/`os` 取，后者同样会被 import 检查拦下。
  b. 改测试，给 `transport.py` 开例外——不建议：这条规则以后就靠人记得例外的范围。
- 另外请把 `test_mobile_gateway.py` 全文件加进以后每次变异和回归的固定清单：这次漏掉正是因为只跑了两个文件。
- 复现：`cd ~/c3_scratch/judge_gwd7/wt && PYTHONPATH=$PWD python -m pytest -q --no-cov tests/v2/test_mobile_gateway.py`（要跑全文件：单独 `-k test_c5` 会因为 cryptography 的延迟导入在审计窗口里打开 `.pyc` 而另外失败，那是测试顺序依赖，与本问题无关）。基线：同样命令在 `~/c3_scratch/judge_gwd7/base` 全部通过。输出存档：`~/c3_scratch/judge_gwd7/regress/{head,base,merge}.txt`。

## 13. 建议（P3）

**P3-1 访问规则：推荐用 tag 写法，并提醒“整份替换”的副作用。**
4.2 节的示例正确，但整份替换会删掉原策略里的其他段，并断开 tailnet 里其他设备之间的所有互访。建议把第 7 节的 tag 写法作为推荐，`proto` 写成 `tcp`；在“整个替换”之前加一句“先看原文件里除了 allow-all 之外还有没有别的段（tagOwners、nodeAttrs、autoApprovers、出口节点），有的话保留它们，只删 allow-all”。
复现：读 `deploy/mobile/user/README.md` 4.2 节；对照 Tailscale 文档 kb/1337（tests 的 src/accept/deny 语法）。

**P3-2 补三条测试，杀死存活变异 J4、J9、J10。**
（a）请求在截止前一刻才读完、紧接着回一个大于套接字缓冲的响应、客户端停 3 s 才读：要完整送达（J4）；（b）TLS 握手后在底层 fd 上写一个坏的 TLS 记录：静默关闭、标准错误里没有 Traceback、名额归还（J9）；（c）在 `warnings.catch_warnings(record=True)` 下做几次请求，不能有 `unclosed SSLSocket` 的 ResourceWarning（J10）。写法可以直接照抄 `probe_gaps.py`。
复现：`python ~/c3_scratch/judge_gwd7/probes/mutate.py J4 J9 J10`（存活）；在 `mut` 工作树里手工做同样的改动后 `python -W ignore ~/c3_scratch/judge_gwd7/probes/probe_gaps.py ~/c3_scratch/judge_gwd7/mut`（FAIL）。

**P3-3 T9 断言 `Restart=on-failure`（变异 J18 存活）。**
等不到 tailnet 地址时“过 10 秒再来”完全依赖 `Restart=on-failure`；改成 `Restart=no` 后网关会永远停在失败状态，现有测试发现不了。T9 加 `assert kv["Restart"] == ["on-failure"]` 和 `RestartSec`。
复现：`python ~/c3_scratch/judge_gwd7/probes/mutate.py J18`。

**P3-4 写响应没有总时限（涓流读）。**
每个 64 KB 块各有 15 s，但整份响应没有上限：客户端每 10 s 读 64 KB，一个 4 MB 的响应 45 s 后仍占着名额（探针 4：`active_after_45s=1`）。只有手机能连，影响小。可以给写也加一个总截止（例如按响应大小算的上限，或固定 60 s）。
复现：`python probe_gw.py ~/c3_scratch/judge_gwd7/wt trickle`。

**P3-5 `--allow-lan` 放行的不只是局域网，文档里 IPv6 的说法不准。**
`--allow-lan` 时 `is_private` 为真的 `255.255.255.255`、`198.18.0.1`（基准测试段）、`192.0.2.1`（文档段）、`169.254.1.1`（链路本地）、`::ffff:192.168.1.20`（会绑到 IPv4 的 192.168.1.20）都放行。缺省（不加开关）全部拒绝，所以不阻塞；可以改成白名单（10/8、172.16/12、192.168/16）。另外 `mobile_gateway_d7.md` 第 4 节的表把 `fd7a:115c:a1e0::/48` 写成“局域网 IPv6 私有地址”，这其实是 Tailscale 自己的 IPv6 段；表里说 `::1` 允许，但服务器是 `AF_INET`，任何 IPv6 地址都绑不上。建议表里写明“只支持 IPv4”。
复现：`python probe_gw.py ~/c3_scratch/judge_gwd7/wt hosts`。

**P3-6 以后可加按来源的并发上限。** 现在 16 个名额是全局的：同一来源挂 16 个不动的连接，可以让别人每 10 s 进不来一轮（探针 5b）。只有手机能连，暂不需要。

**P3-7 A4 加一步“Windows 登录时启动 WSL”。** 见第 11 节。

**P3-8 install.sh 的证书检查可以更准确。**
私钥 400 被判“不是 600”（400 更严，应接受）；私钥是符号链接时 `stat -c %a` 看的是链接本身（777），提示语“权限不是 600”有误导；证书文件不可读（000）仍判“满足”，网关起来时才失败、按 `Restart=` 反复重试。建议：接受 `600|400`；对符号链接给明确提示；用 `[ -r ]` 检查网关用户能读（仍不读内容）；顺便检查属主是当前用户。
复现：`bash ~/c3_scratch/jg_inst.sh`（Windows 侧的 `\\wsl.localhost\Ubuntu\home\lenovo\c3_scratch\jg_inst.sh`）。

**P3-9 wait_tailnet.sh 的单次 ip 调用没有超时。** 假 ip 卡住时脚本也卡住，只能靠 `TimeoutStartSec=180` 兜底。可以写成 `timeout 5 ip …`。
复现：`bash ~/c3_scratch/judge_gwd7/probes/fake_ip.sh ~/c3_scratch/judge_gwd7/wt`（最后一行）。

**P3-10 处理函数里的异常仍打整段回溯。** 本分支的 `ThreadingHTTPServer` 用缺省 `handle_error`（探针 5d 的 `judge boom` 回溯带异常消息）。与 `v2/app-amounts` 合并后由它的 `Server.handle_error` 解决，合并时注意别丢了这个子类。

**P3-11 几处小问题。**
- `test_install_prep.py::test_gen_ca_outputs_formats_permissions_and_encrypted_ca_key` 在约 25 次运行里失败过 1 次，单独重跑都过，原因没有查（不是本次改动引入的）。
- 证书在绑定之后才加载，靠 `try/except` 关端口；把 `SSLContext` 的创建和 `load_cert_chain` 挪到绑定之前更简单。
- 监听队列是 socketserver 缺省的 5（`ss -ltn` 里 Send-Q=5）。主线程很快，影响不大；可以设 `request_queue_size = 32`。
- `deploy/mobile/user/README.md` 4.4 说 `systemd-analyze --user verify` 会“提示找不到 tailscaled.service”，实测没有任何提示，rc=0。
- `mobile_gateway_d7.md` 第 10 节写“各自被哪几条测试杀死见 Judge 报告”：开发者自己的变异与测试的对应关系应记在自己的文档里。

**P3-12 预登记标题改号。** ed6071d 把预登记的“10. 不做的事”改成“11.”。内容没有删，不算违规；以后补记结果建议加在文件末尾，不动已有编号。

## 14. 工作树状态

`wt`、`mut`、`base`、`merge` 四个工作树在结束时 `git status --porcelain` 都为空，变异全部还原，试合并已 `--abort`。开发者工作树 `~/projects/qmv2-gwd7-be` 的内容没有被修改（只是 `git worktree add` 在仓库元数据里登记了这几个工作树）。

---

# 复核（6fe8785）

2026-11-16（悉尼），同一 Judge。对象：`v2/gw-d7-direct-tls` 在 ed6071d 之后的七个提交：4b15b45（预登记第 12 节）、1fa5f4d（代码）、67e9e5c（文档）、945eb07 / e11838f / 5eb49e6 / 6fe8785（P3-11 ①）。复核结束时分支头仍是 6fe8785，`v2/app-amounts` 头是 0d175ed。

## 结论：通过

P2-1 已修好。回归和基线逐条比对，没有新增失败。12 条 P3 都按建议落实，延后的两条（按来源限速、按来源并发上限）理由成立。P3-11 ① 的根因分析成立；修法不会掩盖“openssl 一直不关回显”的真实泄露。还有一个很窄的盲区，列为建议。和 `v2/app-amounts` 合并仍然只有 `serve()` 一处冲突，按下面的方案解决后 215 条测试全部通过。新的变异里有 5 个是测试缺口，代码行为是对的（我的探针能杀死其中 3 个），都列为 P3，不阻塞。

时段：11:15–12:35 之间只读代码、跑轻量探针和轻量变异（单进程，不含 `test_mobile_gateway.py` 全文件）。所有含 `test_mobile_gateway.py` 全文件的运行都在 12:36 之后经 `heavy_run.sh` 跑（12:36–13:25）。

## R1. 回归（核实项 1）

| 树 | 测试文件 | 结果 |
|---|---|---|
| 基线 df2ff1b | gateway、deploy、install_prep | 120 passed（沿用上午同一提交、同一环境的结果，`~/c3_scratch/judge_gwd7/regress/base.txt`） |
| 分支 6fe8785 | gateway 全文件、transport、deploy、install_prep | **155 passed，0 failed**（12:36–12:50） |
| 试合并 6fe8785 + app-amounts 0d175ed（按 R4 的方案解决） | 上面四个，加 amounts、holdings | **215 passed，0 failed**（12:50–13:08） |

基线上的 120 条在分支上全部通过，新增的 35 条也全部通过。上一轮的 `test_c5_no_forwarding_whitelist_only_and_nothing_read_from_disk` 已恢复通过：`transport.py` 不再 `import socket`，改用 `shutdown(1)`，注释写明了 1 就是 SHUT_WR。我的变异 K11（重新加回 `import socket`）被这条测试杀死，说明修法有测试守着。输出存档在 `~/c3_scratch/judge_gwd7/regress2/`。

上一轮的全部探针都在 6fe8785 上重跑过，结果与上一轮一致或更好：

- **卡住的连接不挡正常请求**：握手卡住、slowloris、慢读进行时，正常请求都约 0.045 s 拿到 200。握手 9.5–10.0 s 断开，慢头和慢体 20.0 s 断开，只发 1 字节的明文 15.0 s 断开，不读响应的客户端 15.0 s 后归还名额。
- **连接上限和名额归还**：第 16 个能进；满载后新连接 0.00 s 被关。四类异常路径各 20 次，建线程失败 3 次，名额都归还。
- **保持连接**：每个请求重新计时。
- **TLS**：1.2 客户端被拒；五种证书错误都报错且端口空闲；带口令的私钥 0.1 s 失败。
- **新增的写响应总时限**：涓流读一个 4 MB 的响应，45 s 时还在写，70 s 时已断开（以前一直占着名额）。
- **监听队列**：私有网络命名空间里 `ss -ltn` 的 Send-Q 是 32；接口删掉再建之后，同一个监听套接字照常收连接。
- **wait_tailnet.sh**：13 种合成 ip 输出全对。假 `ip` 卡住时，脚本 5 s 后退出 1，不再跟着卡住。
- **上一轮存活的 J4/J9/J10**：补充探针在新代码上全部 PASS。

## R2. 12 条 P3 的落实（核实项 2）

| 条目 | 落实情况 | 我怎么核实的 |
|---|---|---|
| P3-1 ACL 用 tag 写法 | 已改：`tag:qm-gw` + `tagOwners`，邮箱写占位符，`proto: tcp`，手机用 host 别名。“整份替换”改成“保留别的段、只删全部放行”，并补了打 tag 的步骤和 grants 写法 | 读 `deploy/mobile/user/README.md` 4.2。按 Tailscale 文档，`tests` 的 `src`、`accept` 里可以用 host 别名和 tag，也可以写 `proto` |
| P3-2 J4/J9/J10 的测试 | 补了三条测试 | 我改写后的 J4、J9、J10 都被新测试杀死 |
| P3-3 断言 `Restart=on-failure` | T9 已加 | J18 被杀 |
| P3-4 写响应总时限 | `response_s=60`，每块等待取 min(15 s, 剩余) | 探针 4（70 s 断开）；K2 探针（不读的客户端 15.2 s 断开） |
| P3-5 只认 IPv4、只放 RFC 1918 | 已改 | 34 种写法逐个试，除回环和 tailnet 外，缺省全部拒绝；`--allow-lan` 只多放行 10/8、172.16/12、192.168/16（边界 172.15.255.255、172.32.0.0 都拒绝）；任何 IPv6 写法都报“只支持 IPv4” |
| P3-6 按来源的并发上限 | 延后 | **理由成立**：ACL 只放手机，能连到 8791 的只有一个来源，按来源的上限和现在的全局上限效果一样。`mobile_gateway.md` 第 11 节第 8 条写明了“访问规则放进第二个来源之前必须做”和做法 |
| 限速 | 延后 | 理由同上，成立 |
| P3-7 开机启动 WSL | A4 新增 4.1a（登录时运行 `wsl.exe -d Ubuntu --exec /bin/true` 的计划任务），带验证和回滚 | 只读了文档，没有实际创建任务（约束不允许改系统），见 R7 第 5 条 |
| P3-8 install.sh 的证书检查 | 已改：私钥接受 600/400、拒绝符号链接、检查能否读取、检查属主 | 部署测试覆盖前三项。属主一项我用 PATH 里的假 `id` 验证：原代码“属主不是当前用户”，rc=3。现有测试只做静态检查，见 R5 的 K4 |
| P3-9 等待脚本加 `timeout 5` | 已加 | 假 `ip` 卡住时 5 s 退出 1；K6（改成 50 s）被杀 |
| P3-10 回溯 | 本分支不改，合并时由 app-amounts 的 `Server` 解决，合并说明写在 9.5 节 | 试合并后 app-amounts 的 handle_error 测试通过（215 passed 里包含它） |
| P3-11 ②③④⑤ | 先读证书再绑定、监听队列 32、README 改正、12.1 节补了变异对照 | 探针 9b、ss 的 Send-Q、读文档 |
| P3-12 预登记只加不改 | 已照做 | `git diff ed6071d 6fe8785 -- docs/v2/mobile_gateway_d7.md` 只有一个 `@@ -121,3 +121,157 @@` 新增块，没有删除行 |

预登记的时间顺序：4b15b45（06:17）早于代码 1fa5f4d（06:34）；945eb07（10:16）早于测试修改 e11838f（10:25）。符合要求。

## R3. P3-11 ①：根因和修法（核实项 3）

**根因成立。** OpenSSL 的终端口令读取顺序是：先打印提示，再关回显，再读。测试驱动一看到提示就写口令，可能抢在关回显之前，伪终端就把口令回显出来。我用一个假 openssl 把“打印提示”和“关回显”之间的间隔放大（`stty -echo` 是单独一个进程），结果是确定性的：

| 假 openssl 的行为 | 上一轮的测试（df2ff1b，看到提示立刻写） | 修后的测试（6fe8785，等回显关掉再写） |
|---|---|---|
| `off`：先关回显再读（正确行为） | **失败**（每次都抢在关回显之前） | 通过 |
| `on`：一直不关回显（真实泄露） | 失败 | **失败**（等满 4×5 s 后照写，口令出现在输出里，`PHRASE not in out_text` 抓到了） |
| `flicker`：关回显 0.2 s 后又打开，然后读 | 失败 | **通过**（盲区，见 R7 第 2 条） |

- 用真 openssl 两边各连跑 40 次都是 0 失败，原来的竞争发生率太低，40 次分不出来。统计上的证据用开发者记录的数字：同进程 400 次里，去掉等待 6 次泄露，加上等待 0 次。
- 结论：修法只改了测试，`gen_ca.sh` 没有动。“openssl 一直不关回显”的情况仍然会被抓住，**不会被掩盖**。
- 复现：
  - 假 openssl：`~/c3_scratch/judge_gwd7/probes/fakeossl/openssl`，模式由 `FAKE_ECHO=on|off|flicker` 选。
  - 运行：`FAKE_ECHO=on PATH=~/c3_scratch/judge_gwd7/probes/fakeossl:$PATH python -m pytest --no-cov tests/v2/test_install_prep.py::test_gen_ca_outputs_formats_permissions_and_encrypted_ca_key`

## R4. 和 app-amounts 合并（核实项 4）

- `git merge-tree --write-tree 6fe8785 v2/app-amounts`（0d175ed）：只有 `quantmind/v2/mobile_gw/__main__.py` 一处冲突，冲突标记只有一组，位置在 `serve()` 开头。`app.py`、`mobile_gateway.md`、`test_mobile_gateway.py` 都自动合并。合并结果里 `transport.py` 不导入 `socket`。
- **要注意的地方**：这次冲突块**外面**紧接着一行自动合并进来的 `srv = ThreadingHTTPServer((host, port), make_handler(gw))`。只处理冲突块会漏掉它，`Server` 子类就用不上，处理函数异常时又会打整段回溯。app-amounts 的测试会抓到这个问题（它通过 `serve()` 检查 stderr 只有一行 `gateway_error`），但合并时最好直接改对。
- **最终合并方案**：
  1. 冲突块取 app-amounts 一侧 `def serve(` 之前的部分，即 `error_line()` 和 `class Server(ThreadingHTTPServer)`。
  2. 后面接本分支的 `serve()`：签名带 `allow_lan`、`limits`，`check_host`，TLS 必需的检查，先读证书。
  3. 冲突块外那一行改成 `srv = Server((host, port), make_handler(gw))`。
  4. `main()` 里 app-amounts 的 `harden()` 和 `core_dumps` 字段自动合并，保留。
- 脚本 `~/c3_scratch/judge_gwd7/probes/resolve_merge.py` 就是按这个方案改的，并断言冲突块外那一行恰好出现一次。解决后的 `serve()` 存档在 `regress2/merge_serve.txt`，回归 215 passed。

## R5. 变异（核实项 1、5）

**第一轮 21 个按新代码重写后重跑**（三个轻量文件；J11 另跑 gateway 的 TLS 子集）：杀死 20 个。只有 J12（去掉 `0.0.0.0` 检查）存活，加上 gateway 全文件也存活。它是**等价变异**：`0.0.0.0` 不在回环、tailnet、RFC 1918 里，会落到最后的“公网地址一律拒绝”，照样被拒，只是提示语不同。

**新做 11 个（K1–K11）**：先跑轻量文件；存活的再经 `heavy_run.sh` 跑四个文件（含 gateway 全文件）。

| # | 变异 | 结果 | 说明 |
|---|---|---|---|
| K1 | 写截止不按请求重置（保持连接沿用第一个响应的截止） | **存活** | 测试缺口。我的探针能杀：响应总时限 1 s、保持连接、间隔 1.5 s，变异后第 2 个请求 `RemoteDisconnected`，原代码三个都是 200 |
| K2 | 每块等待不封顶在 15 s（只看总截止） | **存活** | 测试缺口。探针能杀：不读响应的客户端，原代码 15.2 s 断开，变异后 25 s 还没断 |
| K3 | `--allow-lan` 多放行 169.254/16 | 杀死 | T7 |
| K4 | 安装脚本属主不对也放行 | **存活** | 测试缺口：属主只有静态检查。探针能杀：PATH 里放一个 `id -u` 返回 4242 的假 `id`，原代码 rc=3“属主不是当前用户”，变异后 rc=0 |
| K5 | 安装脚本不查符号链接 | 杀死 | `test_gw_d7_install_checks_certificate_files_precisely` |
| K6 | `timeout 5` 改成 50 | 杀死 | 卡住的假 ip 那条测试、T9 |
| K7 | 监听队列写死 32 | 杀死 | `test_gw_d7_listen_backlog_is_raised` |
| K8 | 写过截止不抛 TimeoutError | 存活 | **实际等价**：每块的等待已经封顶在“剩余时间”，到点时 `sendall` 自己抛 TimeoutError，走不到那一行。我的探针在变异下也是静默断开 |
| K9 | `response_s` 缺省改成 6000 | **存活** | 测试缺口：缺省值没有断言 |
| K10 | `max_conns` 缺省改成 1600 | **存活** | 测试缺口：同上 |
| K11 | `transport.py` 重新 `import socket` | 杀死 | gateway 全文件的 `test_c5_…`（只跑轻量文件时存活，正好说明 gateway 全文件必须在固定清单里，开发者已经这样做） |

复现：`cd ~/c3_scratch/judge_gwd7/mut && python ~/c3_scratch/judge_gwd7/probes/mutate2.py [J1 … K11]`（加 `JG_FULL=1` 跑四个文件）；K1、K2、K4、K8 的探针是 `bash ~/c3_scratch/jg_k2.sh`。结果文件：`~/c3_scratch/judge_gwd7/mut2_light.txt`、`regress2/mutfull.txt`。

## R6. 阻塞问题（P0–P2）

无。

## R7. 建议（P3，都不阻塞）

1. **补 4 条测试，杀死 K1、K2、K4、K9/K10。**
   - K1：保持连接上，第二个响应在第一个响应写截止之后仍能送达。
   - K2：不读响应的客户端在约 15 s 被断开，不是 60 s。
   - K4：PATH 里放一个假的 `id`，让属主对不上，`--apply` 退出 3。
   - K9/K10：`Limits()` 的缺省值整体断言：16、10、20、60、32。
   - 写法可以照抄 `~/c3_scratch/judge_gwd7/probes/probe_gaps2.py` 和 `jg_k2.sh`。
2. **P3-11 修法的盲区。** 如果程序关回显后又在读之前打开（`flicker`），修后的测试会通过，上一轮的测试会失败。真 openssl 不会这样做，所以只是盲区。可以在看到 ECHO 关掉后再等 0.1–0.2 s，确认它仍然关着再写。复现见 R3 的表。
3. **`deploy/mobile/wait_tailnet.sh` 的权限位在 1fa5f4d 里从 100755 变成了 100644。** 服务文件用 `/bin/bash` 调它，不影响功能，建议恢复可执行位。复现：`git diff ed6071d 1fa5f4d --summary -- deploy/mobile/wait_tailnet.sh`。
4. **60 s 的响应总时限要和最大响应大小对一下。** 按 100 KB/s 的慢速移动网络算，60 s 只够约 6 MB。建议站长看一眼快照里最大的文件（`find ~/qm_app/snapshots -type f -printf '%s\n' | sort -n | tail -1`）。如果接近这个量级，就把时限按大小放宽，或者改成“最低速率”判断。
5. **4.1a 的计划任务没有实测过。** 文档写的是不用管理员就能注册“登录时”触发器；万一本机报“拒绝访问”，在管理员 PowerShell 里注册，并保持 `-User $env:USERNAME`。建议文档里补一句。
6. **文档前后不一致：** `mobile_gateway_d7.md` 13.4 写着 P3-11 ①“不查，记为遗留”，第 14 节随后查清并修了。按只加不改的规则，在第 14 节开头注明它取代 13.4 的这一句即可。
7. **合并时注意冲突块外的 `ThreadingHTTPServer` 那一行**（R4）。可以写进 `mobile_gateway.md` 9.5 节末尾的合并说明。

## R8. 工作树状态

`wt`、`mut`、`merge` 在 6fe8785，`base` 在 df2ff1b，四个都是 detached HEAD、`git status` 为空、没有进行中的合并。所有变异已还原，试合并已经 `--abort`。

没有改开发者工作树、integration 和其他分支；没有 push，没有改 crontab，没有 stash；没有监听 100.76.31.31，没有装或启动任何单元；没有读 `~/.config/qmm/tls/` 里任何文件的内容；没有碰个人目录。假 openssl 和假 `id` 都只放在测试进程的 PATH 里，在临时目录中运行。

---

# 复核（406d6ac）

2026-11-17（悉尼），轻量复核。对象：6fe8785..406d6ac，共 4 个提交（75fd7e7、1310421、2e75d34、406d6ac）。

## 结论：通过

没有阻塞问题。在 app-amounts 1064f14 上的试合并回归已经跑完：**226 passed，0 failed**。它 05:13 排进 heavy_run，等全局锁一直等到 06:42 才开始，06:46 跑完。

## 1. 响应总时限改成 max(60 s, 字节数 ÷ 32 KiB/s)

**会不会让慢读攻击更容易得手**：大约 1.9 MB 以下的响应和以前完全一样，都是 60 s。按开发者用合成数据测算，生产形状下最大的文件是 71 KB，放大 10 倍是 674 KB，都在 1.9 MB 以内，所以**眼下没有任何变化**。只有更大的响应才会延长：一个名额最长被占 字节数 ÷ 32 KiB 秒，而且没有封顶。能拿到大响应的只有已配对、并且在访问规则里放行的设备（未认证的响应都很小），所以这个风险可以接受。建议加一个封顶，例如 600 s（P3-a）。

**6 MB 要 188 s，空闲每块 15 s，这个组合是否合理**：合理。两道限制各管一件事：
- 15 s 空闲管“停住不读”的客户端：一块 64 KB 在 15 s 内没有进展就断开，探针实测 15.0–15.2 s 断开。
- 总时限管“平均速度太慢”的客户端：平均低于 32 KiB/s 就会在到点时断开。
- 真实手机按 100 KB/s 算，6 MB 约 60 s 就能读完，远在 188 s 之内。

**32 MB 那条测试加参数是否合理**：合理。`response_bps` 设成 64 MiB/s 后，32 MB 只算 0.5 s，起作用的仍然是 1.5 s 的 `response_s`，测试的意图没变。“去掉写总时限”的变异 N1 仍然被它杀死。

**旧探针的预期**：4 MB 涓流读（每 10 s 读 64 KB），120 s 时还在写，140 s 时已经断开，符合按新规则算出的 128 s。

## 2. test_install_prep 盲区的修法（回显要连续关闭 0.5 s）

在 406d6ac 上，用我的假 openssl 跑主测试 `test_gen_ca_outputs_formats_permissions_and_encrypted_ca_key`：

| 假 openssl 的模式 | 结果 |
|---|---|
| `off`（先关回显再读） | 通过，2.6 s |
| `on`（一直不关回显） | 失败，20.4 s |
| `flicker`（关 0.2 s 后又打开再读） | 失败，20.3 s |
| `flicker8`（关 0.8 s 后又打开，我这次新加的） | 通过 |

`flicker8` 通过，就是开发者在 17.2 节如实写下的剩余盲区：关回显超过 0.5 s 之后才又打开的程序看不见。真 openssl 不会这样做，接受。

仓库里新加的三条 `test_pty_driver_…[off/on/flicker]` 在回归中全部通过。

## 3. K1、K2、K4、K9、K10 的新测试

在 406d6ac 上逐个复现这五个变异，都被新测试杀死：

| 变异 | 杀死它的测试 |
|---|---|
| K1 | `test_gw_d7_k1_…`，另外 `…per_response_and_still_cuts…` 也失败 |
| K2 | `test_gw_d7_k2_…` |
| K4 | `test_mobile_deploy.py::test_gw_d7_k4_…` |
| K9、K10 | `test_gw_d7_k9_k10_default_limits_are_pinned` |

我另加了两个变异，也都被杀死：
- `response_bps` 缺省值改成 4 KiB/s：被缺省值那条测试杀死。
- 截止只按“字节数 ÷ 速率”算、去掉 `max(60, …)`：被涓流读那条测试杀死。

`wait_tailnet.sh` 的可执行位已经恢复成 100755。

## 4. R5 被判为等价：大体成立，但严格说不等价

R5 把 `if self.deadline is None:` 改成 `if True:`，也就是每次写都重新起算。

**在生产限值下判断成立**：正常响应是先写响应头、再一次写完响应体，两种起算点只差几十微秒。

**但有一条路径能区分出来**：请求带 `Expect: 100-continue` 时，标准库会先写一行 `100 Continue`。原代码从这一刻开始计算响应时限，客户端上传请求体用掉的时间也被算进了响应时限。我的探针 `probe_r5.py`（`response_s=1`、`request_s=5`、上传请求体 1.5 s）：
- 原代码：连接被关，没有响应。
- R5 变异：200。

按生产限值（请求时限 20 s 小于响应时限 60 s），这只会让大响应少几秒余量，不会造成失败；手机 App 一般也不发 `Expect`。所以不阻塞。建议（P3-b）：要么在 `handle_expect_100` 之后把写截止清零，让响应计时从真正的响应开始，再补一条测试；要么把文档里的“实际等价”改成“在生产限值、且不用 100-continue 时等价”。

## 5. 回归逐条比对

用 `-o addopts=""` 收集用例编号：6fe8785 上 155 条，406d6ac 上 165 条，**6fe8785 的 155 条一条不少**，多出的 10 条都是本轮新加的。

406d6ac 上逐条跑（`-rA`，经 heavy_run，05:02–05:13）：**165 passed，0 failed**；6fe8785 的 155 条全部在 PASSED 名单里。6fe8785 那次是 155 passed、0 failed，所以逐条比对的结论是：新增失败 0，消失的用例 0。

另外核实了预登记：1310421“重做过一次”，查 reflog（只读）是这样的：1847407 提交 13 秒后被 reset，再重新提交成 1310421。两次之间只有 `wait_tailnet.sh` 一个意外的权限位变化，预登记正文完全相同；两次提交都早于 2e75d34 里的代码改动（20:32）。只增不删、先于代码，成立。

## 6. 在 1064f14 上试合并

- `git merge-tree --write-tree 406d6ac 1064f14`：只有 `quantmind/v2/mobile_gw/__main__.py` 一处冲突，冲突标记一组。
- `resolve_merge.py` 原样可用：输出 `resolved`，冲突标记全部清除，`transport.py` 不导入 `socket`；解决后的 `serve()` 存档在 `regress3/merge_serve.txt`。
- 六个文件（gateway 全文件、transport、deploy、install_prep，加 amounts、holdings）的回归：**226 passed，0 failed**（06:42–06:46，经 heavy_run）。跑完已执行 `git merge --abort`，`merge` 工作树已还原到 406d6ac，状态为空。

## 7. 建议（P3，都不阻塞）

- **P3-a**：给“字节数 ÷ 最低速率”加一个封顶（例如 600 s），防止以后出现特别大的文件时，一个名额被占很久。
- **P3-b**：100-continue 路径会把上传请求体的时间算进响应时限（见第 4 节）。
- **P3-c**：回显盲区还剩“关 0.5 s 以上再打开”的情形，已如实记录，接受。

## 8. 工作树状态

- `wt`、`mut` 在 406d6ac，`base` 在 df2ff1b，三个都是干净的，变异全部还原。
- `merge` 工作树也在 406d6ac，干净，没有进行中的合并（试合并跑完已 `--abort`）。
- 本轮所有重测试都在 05:00 之后经 heavy_run 跑，没有进 11:15–12:35 的时段。
- 其余约束照旧遵守。

---

# 复核（8eab43c）

2026-11-17（悉尼），轻量复核。对象：406d6ac..8eab43c，共 3 个提交（d819c00 预登记第 18 节、5d434c1 代码和测试、8eab43c 第 19 节结果）。

- 预登记 d819c00（06:48）早于代码 5d434c1（07:32）。
- 设计文档 `mobile_gateway_d7.md` 只有新增行，没有删除行。

## 结论：通过

没有阻塞问题。P3-a（按大小放宽的时限封顶 600 s）和 P3-b（100-continue 之后重新计时）都已落实，行为正确。

逐条回归在 8eab43c 上跑了 `test_mobile_gateway.py` 全文件、transport、deploy、install_prep 四个文件，经 heavy_run（13:48–13:51）：**167 passed，0 failed**。406d6ac 的 165 条全部通过，新增的 2 条也通过。

## 1. 加了 100-continue 清零之后，R5 是不是真的等价了：是

用我的 `probe_r5.py`（响应时限 1 s、请求时限 5 s、上传请求体停 1.5 s）在 8eab43c 上跑了三种代码：

| 代码 | 结果 |
|---|---|
| 原代码 | `100 Continue` → **200** |
| R5 变异（`if self.deadline is None:` 改成 `if True:`，每次写都重新起算） | `100 Continue` → **200** |
| 我做的变异 C-b：`handle_expect_100` 里先清截止、再写 `100 Continue`（顺序反了） | `100 Continue` → **连接被关、没有响应**；新测试 `test_gw_d7_the_response_deadline_starts_after_100_continue` 失败 |

结论：
- 100-continue 这条路径已经区分不出 R5 了。
- 剩下唯一的差别：R5 每次写都把字节数清零，所以响应头那约 200 字节不计入。按 32 KiB/s 算，截止只相差约 6 ms；起算点只相差两次 `write` 之间的几微秒。
- 目前响应体都是一次写完的（`_send` 一次 `write`）。在这个前提下 R5 **实际等价**，开发者的判断成立，不需要补测试。
- 以后如果改成流式、分多次写响应体，要重新评估（开发者文档已写明）。
- R5 下全部 42 条 transport 测试都通过，与开发者自报一致。

## 2. 封顶 600 s 和 32 KiB/s 在各边界上的行为：正确

单元级探针 `~/c3_scratch/judge_gwd7/probes/probe_cap.py`：
- 直接构造 `_Writer`，固定时钟，先写一个 200 字节的响应头，再写响应体；
- 读出“截止 − 起点”，与 `min(600, max(60, 总字节 ÷ 32768))` 比较；
- 12 个点**全部一致**：

| 总字节 | 截止 |
|---|---|
| 1,966,079（60 s 边界 −1 B） | 60 s |
| 1,966,080（60 s 边界，约 1.875 MiB） | 60 s |
| 1,998,848 | 61 s |
| 6,000,200（6 MB） | 183.1 s |
| 6,291,656（6 MiB） | 192.0 s |
| 19,628,032 | 599 s |
| 19,660,800（600 s 边界，约 18.75 MiB） | 600 s |
| 19,660,801 | 600 s |
| 32 MiB | 600 s |
| 1 GiB | 600 s |

（另外两个点 0 和 1 MiB 都是 60 s。）

- 封顶在**整个响应**上生效：字节数累加到响应体时仍然封在 600 s。我的变异 C-f（只给第一次写封顶）在 32 MiB 上算出 1024 s，被开发者的新测试 `test_gw_d7_the_size_based_deadline_is_capped` 杀死。
- 文档写的“约 18.75 MB 起就是它”，准确地说是 18.75 MiB（19,660,800 字节），说法可以接受。
- 一个小提示（不阻塞）：`response_max_s` 小于 `response_s` 时，封顶说了算。现在缺省是 600 对 60，不会出现这种情况；以后改参数时注意别把封顶设得比基础时限还小。

## 3. 我自己做的变异：4 个，全部被杀死

| # | 变异 | 杀死它的测试 |
|---|---|---|
| C-a | 封顶写成 `max(cap, …)`（每个响应至少 600 s） | 涓流读、按响应计时、封顶，共三条 |
| C-b | `handle_expect_100` 先清截止、再写 `100 Continue` | `test_gw_d7_the_response_deadline_starts_after_100_continue`（`probe_r5.py` 也复现了“连接被关”） |
| C-f | 只给响应头那次写封顶，响应体到了不封顶 | `test_gw_d7_the_size_based_deadline_is_capped`（`probe_cap.py` 在 32 MiB 上算出 1024 s） |
| C-g | 把 `response_s` 当成封顶传进去 | 按大小放宽、按响应计时、封顶，共三条 |

每个变异都只跑 `test_mobile_gw_transport.py`；跑完 `mut` 工作树已还原，`git status` 为空。原代码上这个文件 42 条全部通过。

## 4. 回归和试合并

- 收集到的用例编号：8eab43c 上 167 条。406d6ac 的 165 条一条不少，多出的 2 条正是新加的 `…capped` 和 `…starts_after_100_continue`。
- `git merge-tree 8eab43c v2/app-amounts`（仍是 1064f14）：只有 `__main__.py` 一处冲突，冲突标记一组。在 6 个文件上跑全量的合并测试没有重做，采用开发者自报的 228 passed（比上一轮多出的 2 条正是本轮新增的）。
- 逐条回归：见本节开头。

## 5. 建议（P3）

无新增。

## 6. 工作树状态

- `wt` 在 8eab43c，`mut` 在 8eab43c，`base` 在 df2ff1b，`merge` 在 406d6ac，四个都是干净的。
- 本轮的重测试都在 13:00 之后经 heavy_run 跑，避开了 00:30–05:00；其余约束照旧遵守。
