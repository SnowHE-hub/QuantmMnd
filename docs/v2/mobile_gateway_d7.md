# 手机网关按 D7 直连 TLS：设计和测试预登记（GW-D7）

2026-11-16（悉尼）。先于代码提交。依据：《主控裁决补充 20261115》D7、《装机记录》“连通方式”一节、《外部评审 Fable 20261115》第 5 节第 6、7 条。

**现状：没有部署。** 本轮只改代码、服务文件和文档，不装、不启动、不 enable 任何单元，不碰 `~/.config/qmm/tls/` 下的文件内容。

## 1. 要解决的三件事，和读代码时多发现的一件

| # | 问题 | 来源 |
|---|---|---|
| 1 | `qmm-gateway.service` 写的是“只监听本机，TLS 在前面的 nginx 上终止”；D7 定的是网关直接监听 tailnet 地址、自己终止 TLS 1.3；仓库里没有任何 nginx 配置 | 评审第 6 条 |
| 2 | 直连 TLS 时 `serve()` 把**监听套接字**整个包成 TLS（`ctx.wrap_socket(srv.socket, server_side=True)`）。`accept()` 返回之前就做握手，而 `accept()` 在 `serve_forever` 的主线程里，接收到的套接字没有超时：一个握手做到一半不动的连接会让主线程一直卡在握手里，后面所有新连接都进不来。评审只读了代码，没有运行验证 | 评审第 6 条 |
| 3 | 服务文件只有 `After=network.target`。tailscaled 没起来、`tailscale0` 上还没有 `100.76.31.31` 时，绑定这个地址会失败（`EADDRNOTAVAIL`） | 评审第 7 条 |
| 4 | **旧的 `check_host` 连 `100.76.31.31` 都不让监听。** 它只放行 `is_loopback or is_private`；`100.64.0.0/10`（CGNAT 段，Tailscale 的地址都在这里）在 Python 里既不是 `is_private` 也不是 `is_global`（本机 Python 3.11.15 实测 `False False`）。也就是说按 D7 写好服务文件，网关会直接起不来（“只能监听本机或局域网地址”） | 本轮读代码 |

## 2. 决定

- **方式二（直连）是唯一的部署方式；方式一（nginx 终止 TLS）不采用。** 文档里 nginx 的部分标为“不采用”，只留作记录，不删（历史和 Judge 记录里引用了它）。
- 原来放在 nginx 上的 7 条（`mobile_gateway.md` 9.2 节）逐条落到别处，见第 5 节的表。

## 3. 连接层（新文件 `quantmind/v2/mobile_gw/transport.py`）

1. **主线程只 `accept`。** 监听套接字是普通 TCP，不包 TLS。`accept()` 不读不写，不会因为对端不动而卡住。
2. **并发连接数有上限**（缺省 16，含正在握手的）。在主线程里、建工作线程之前判断（`verify_request`）；到上限时新连接**立刻关闭**，不建线程、不排队。连接结束（无论正常、握手失败、超时还是线程起不来）都在 `shutdown_request` 里归还名额，每个连接只归还一次。
3. **工作线程里才包 TLS 并握手。** 握手有**总时限**（缺省 10 秒；CPython 的 `do_handshake` 按截止时刻计时，不是每读一次重新计时，测试要证明一字节一字节慢慢发 ClientHello 也会被断开）。握手失败或超时：静默关闭，不往标准错误打回溯（扫描器、半开连接每次都会触发）。
4. **每个请求有读取总时限**（缺省 20 秒）：从等请求行开始，到读完请求体为止。每次 `recv` 的等待时间取“单次空闲时限（处理类原有的 `timeout = 15`）”和“到截止还剩多少”中较小的那个；过了截止直接断开。慢速读（slowloris：每隔几秒发一个字节，单次读永远不超时）因此最多占一个名额 20 秒。保持连接（keep-alive）时每个请求重新计时，两个请求之间的空闲也算在下一个请求的时限里。
5. **写有单块时限。** 每次写之前把超时恢复成单次空闲时限（读的截止时刻不影响写），按 64 KB 分块发，每块最多等 15 秒。
6. **装法。** `ConnectionGuard(ctx, limits).attach(srv)`：设置服务器实例的 `verify_request`、`shutdown_request`，把 `RequestHandlerClass` 换成“连接层 + 原处理类”的子类。这样做而不是新写一个服务器子类，是为了不改 `serve()` 里建服务器的那一行：`v2/app-amounts` 分支把那一行改成了它自己的 `Server` 子类（`handle_error`），连接层要能和任何 `ThreadingHTTPServer` 子类叠在一起，合并时不冲突。
7. 不带 TLS（只在 `127.0.0.1` 联调、测试时）同样走上限和时限，只是不握手。

缺省值放在 `transport.Limits` 里，不开命令行参数（没有需要调它的场景）。

## 4. 监听地址

| 地址 | 缺省 | `--allow-lan` |
|---|---|---|
| 回环（`127.0.0.0/8`、`::1`） | 允许，可以不带 TLS | 允许 |
| tailnet `100.64.0.0/10` | 允许，**必须带 TLS** | 允许，必须带 TLS |
| 局域网私有地址（`10/8`、`172.16/12`、`192.168/16` 等，含 `fd7a:115c:a1e0::/48` 这类 IPv6 私有地址） | **拒绝** | 允许，必须带 TLS |
| `0.0.0.0`、`::`、公网地址 | 拒绝 | 仍然拒绝（没有任何开关放行） |

- 任务书写的是“默认只允许 127.0.0.1 和 100.64.0.0/10”。回环我放行整个回环段和 `::1`：都只能从本机连，暴露面与 `127.0.0.1` 相同。
- `0.0.0.0` 有开关也不放行：它会同时监听 WSL 的 NAT 地址和以后加上的任何接口，而 D7 只要 tailnet 一个地址。比任务书严一些，与原来“`0.0.0.0` 直接拒绝”的行为一致。
- 检查都在绑定端口之前。

## 5. 原来放在 nginx 上的 7 条，现在在哪里

| 9.2 节原条目 | D7 之后 |
|---|---|
| 1 不准把快照目录直接当目录发出 | 没有 nginx，不存在这个风险；网关本来就不是静态文件服务 |
| 2 `proxy_cache off` | 没有代理，没有缓存 |
| 3 TLS 1.3 只在家里电脑终止 | 网关自己终止，只开 TLS 1.3（原有代码），私钥在 `~/.config/qmm/tls/`，600 |
| 4 `limit_req`（未认证请求不限速，每个请求都写一行审计） | **部分替代**：Tailscale 访问规则只放行手机到 8791，tailnet 里别的设备连不上；连接数上限和读取时限限制并发和占用时长。**仍然没有**按来源地址的请求速率限制（见第 8 节遗留） |
| 5 门禁头在 nginx 上查 | 网关本来就支持（`QM_MOBILE_GW_GATE_FILE`），可选。要不要开由主控定，开了 App 要带这个头 |
| 6 关访问日志 | 网关不用标准库的访问日志（`log_message` 是空的），审计日志不记请求行 |
| 7 不改写路径 | 没有代理，路径原样到网关 |

## 6. 服务文件

- `ExecStart` 改成 `serve --host 100.76.31.31 --port 8791 --tls-cert /home/lenovo/.config/qmm/tls/server.crt --tls-key /home/lenovo/.config/qmm/tls/server.key --production-ledger`。只引用路径，不读文件内容。
- `[Unit]` 加 `After=… tailscaled.service` 和 `Wants=tailscaled.service`。**它们在用户单元里不起作用**：tailscaled 是系统级单元（`/usr/lib/systemd/system/tailscaled.service`），用户的 systemd 实例看不到系统单元；对找不到的单元，`Wants=` 只是被忽略。写上是为了以后改装成系统单元时直接生效，注释里写明。
- 真正保证顺序的是 **`ExecStartPre` 等待脚本** `deploy/mobile/wait_tailnet.sh 100.76.31.31 tailscale0 120`：每秒用 `ip -o -4 addr show dev tailscale0` 看一次，地址（逐字相等，不是前缀匹配）出现就退出 0；120 秒还没有就退出 1，systemd 记这次启动失败，`Restart=on-failure` 过 10 秒再来一轮。参数不合法退出 2，不调用 `ip`。只读，不改任何网络设置。`TimeoutStartSec=180`，大于等待上限。
- 考虑过、没有选的办法：`IP_FREEBIND`（或 `net.ipv4.ip_nonlocal_bind=1`）让地址还不存在时也能绑定。它能用，但地址写错（比如少一位）时网关会安静地监听一个永远不会出现的地址，不报错；等待脚本写错地址会失败并在日志里说明。改系统的 sysctl 也超出本轮范围。
- WSL 不空闲关闭：`C:\Users\lenovo\.wslconfig` 的 `[general]` 里有 `instanceIdleTimeout=-1`（本轮只读核对过，WSL 2.6.3）。用户级 systemd 能在没有登录会话时运行：`loginctl show-user lenovo -p Linger` 是 `yes`（只读核对）。
- `install.sh` 前置条件加一条：`~/.config/qmm/tls/server.crt` 存在、`server.key` 存在且权限 600。只用 `stat` 和 `-f`，不读内容。

## 7. 测试计划（全部在 `127.0.0.1` 的随机端口，证书在临时目录现造；不监听 `100.76.31.31`，不启动真的网关服务）

新文件 `tests/v2/test_mobile_gw_transport.py`，用一个只回 200 的假网关对象（不需要合成账本）：

| # | 测什么 | 怎么判 |
|---|---|---|
| T1 | 握手卡到一半的连接不挡新连接 | 两个连接：一个连上就不发、一个只发半个 ClientHello（握手时限设 30 秒，测试期间它们一直挂着）。同时一个正常的 HTTPS 请求 2 秒内拿到 200；那两个连接此时仍然开着（证明服务端确实还在等它们，不是先断了它们） |
| T2 | 握手有总时限 | 握手时限 1 秒：连上不发的连接、每 0.15 秒发一个字节 ClientHello 的连接，都在 3 秒内被服务端关闭；标准错误里没有 `Traceback` |
| T3 | 慢速读有总时限（明文、TLS 各一遍） | 请求时限 1 秒：请求头每 0.2 秒发一行、请求体每 0.2 秒发一个字节，都在 3 秒内被关闭，没有收到响应，假网关的 `handle` 一次都没有被调用 |
| T4 | 保持连接时每个请求重新计时 | 请求时限 1 秒：同一个 TLS 连接上发三个请求，中间各停 0.6 秒（总时长超过 1 秒），三个都是 200 |
| T5 | 连接数满了以后新连接被快速拒绝 | 上限 3：先挂 2 个不动的连接，正常请求仍然 200（正好用满 3 个，测“差一”）；再挂满 3 个，第 4 个连接 1 秒内被关闭、HTTPS 请求 1 秒内失败而不是挂住；再连 20 个，工作线程数不增加；拒绝计数对得上 |
| T6 | 名额会归还 | 关掉挂着的连接之后，活动连接数回到 0，正常请求 200；握手失败（发垃圾字节）的连接同样归还名额 |
| T7 | 监听地址 | 第 4 节的表逐行；`100.63.255.255`、`100.128.0.1` 不在 tailnet 段；`--allow-lan` 从命令行传到 `serve()`；tailnet 地址不带 TLS 在绑定之前就拒绝（用 `100.64.0.1`，本机没有这个地址，变异让检查失效时也绑定不上，不会监听真的 tailnet 地址） |
| T8 | 等待脚本（`PATH` 里放一个假的 `ip`） | 地址在：立刻退出 0；接口不在：等满上限（测试给 2 秒）退出 1 并说明；接口上是 `100.76.31.3`（目标地址的前缀）：退出 1；第 3 次查才出现：退出 0；参数不合法：退出 2，假 `ip` 一次都没被调用 |
| T9 | 服务文件 | `--host 100.76.31.31 --port 8791`、两个证书路径、`--production-ledger`；`After=` 和 `Wants=` 里有 `tailscaled.service`；`ExecStartPre` 等的地址和 `--host` 相同、接口是 `tailscale0`；`TimeoutStartSec` 大于等待上限；非注释行里没有 `nginx`、`--allow-lan`、`0.0.0.0` |
| T10 | 安装脚本 | 没有证书或私钥不是 600：`--apply` 不动手；只用 `stat`/`-f` 碰证书目录 |

已有测试的改动：`test_mobile_gateway.py` 里监听地址的两条（局域网地址现在缺省拒绝）；`test_mobile_deploy.py` 的 `test_unit_files`（`--host 127.0.0.1` 改成 tailnet 地址）和安装脚本前置条件那一条（多建证书文件）。带 TLS 的真进程测试（`test_c12_c13_…`）和 `test_install_prep.py` 的握手测试不改，用来证明证书加载、TLS 1.3、只信这张 CA 都没变。

## 8. 变异（至少 8 个，每个要被至少一条测试杀死）

| # | 变异 | 应该杀死它的测试 |
|---|---|---|
| M1 | 退回旧做法：监听套接字整个包 TLS，握手在 `accept` 里 | T1 |
| M2 | 握手不设时限 | T2 |
| M3 | 去掉请求的读取总时限（只剩单次空闲时限） | T3 |
| M4 | 不查连接数上限 | T5 |
| M5 | 上限差一（`>` 代替 `>=`） | T5 |
| M6 | 连接结束不归还名额 | T6 |
| M7 | tailnet 段不放行（退回旧的 `is_private`） | T7 |
| M8 | 局域网地址不看 `--allow-lan` | T7 |
| M9 | tailnet 段写成 `100.0.0.0/8` | T7 |
| M10 | 等待脚本按前缀匹配地址 | T8 |
| M11 | 等待脚本没有上限 | T8 |
| M12 | 服务文件去掉 `ExecStartPre` | T9 |
| M13 | 握手失败时让异常抛到 `handle_error`（打回溯） | T2 |
| M14 | 读取时限只在连接开始时设一次（保持连接时不重新计时） | T4 |

## 9. 文档

- `docs/v2/mobile_gateway.md`：第 1 节的监听地址一行、9.1 节、9.2 节标“不采用”并指向第 5 节的对照表、新增 9.5 连接层、9.6 Tailscale 访问规则。
- `deploy/mobile/user/README.md`：方式一标“不采用”，方式二改成唯一方式（服务文件已经写好路径，不再需要 `systemctl --user edit` 覆盖）；新增“第 4 步（A4）：部署网关”给站长，含访问规则（ACL）示例、在管理台哪里粘贴、怎么验证生效。
- `deploy/mobile/README.md`：前置条件第 5 条从 nginx 换成证书和访问规则；文件表加 `wait_tailnet.sh`。

## 10. 结果（代码提交之后补记，2026-11-16）

- 评审第 6 条的“握手卡住主线程”用变异 M1（把监听套接字整个包 TLS，就是 D7 之前的写法）实际跑过：T1 里一个连上不发的连接让同时进来的正常 HTTPS 请求等满 5 秒超时，确认属实。
- 变异：计划的 M1 到 M14 之外加了 M15（安装脚本不查私钥权限）、M16（服务文件等的地址和监听的地址不一致），共 16 个，**16 个全部被杀死**。每个变异都跑 `test_mobile_gw_transport.py` 和 `test_mobile_deploy.py` 全部 41 条，跑完恢复原文件，工作树干净。各自被哪几条测试杀死见 Judge 报告。
- 跑变异时 T5 在一个无关的变异（M8）下也失败了一次。查下来是测试自己的竞争：正常请求的客户端关闭之后，服务端那一头的名额是异步归还的，测试紧接着连第三个挂起的连接，偶尔会撞上还没归还的名额（30 次里 10 次）。改法是在那之后先等名额回到 2 再继续（测试改动，不是代码改动）；改后单跑 40 次、整个文件跑 8 次都通过。
- 偏离计划的地方：连接数上限的缺省值写成 16（第 3 节已写）；T10 的安装脚本行为测试放在 `test_mobile_deploy.py` 里（无证书、私钥 640 都不动手，输出里没有合成证书的内容）。

## 11. 不做的事

- 不部署、不 `systemctl enable/start`、不重启任何服务、不改 crontab、不 push。
- 不读 `~/.config/qmm/tls/` 下任何文件的内容；不打开、列出或创建个人目录。
- 不加按来源地址的未认证请求限速（第 5 节第 4 行），列为遗留。
- 不处理 Windows 开机后 WSL 本身怎么自动起来（`instanceIdleTimeout=-1` 只管“起来之后不空闲关闭”），列为遗留。

## 12. Judge GW-D7 之后的修改：预登记（2026-11-16，先于代码提交）

依据《Judge GW-D7 20261116》（结论：不通过）。本节只往文件末尾加，不动上面已有的编号（P3-12）。

### 12.1 第一轮变异与测试的对应（补记；P3-11 最后一条：应记在自己的文档里）

| # | 杀死它的测试（`test_mobile_gw_transport.py`，除非注明） |
|---|---|
| M1 | T1、T2、T5、`test_t6_slots_come_back…` |
| M2 | T2 |
| M3 | T3 四个参数组合、`test_t6_plain_connections…` |
| M4、M5 | T5 |
| M6 | T1、T2、T5、T6 两条 |
| M7 | T7 两条、T9 |
| M8 | T7 两条 |
| M9 | T7 |
| M10 | `test_t8_…whole_address_not_a_prefix` |
| M11 | `test_t8_…gives_up_after_its_limit`、`test_t8_…not_a_prefix` |
| M12、M16 | T9 |
| M13 | T2 |
| M14 | T4 |
| M15 | `test_mobile_deploy.py::test_install_script_apply_refuses_until_prerequisites_are_met` |

当时每个变异只跑了 `test_mobile_gw_transport.py` 和 `test_mobile_deploy.py`，**漏跑了 `test_mobile_gateway.py`**，所以没发现 P2-1。

### 12.2 逐条处理

| Judge 条目 | 处理 | 测试或理由 |
|---|---|---|
| **P2-1** `transport.py` 的 `import socket` 让 C5 测试变红 | 去掉 `import socket`；`shutdown(socket.SHUT_WR)` 改 `shutdown(1)`，注释写明 1 就是 `SHUT_WR`、为什么不导入 socket（C5）。不给 C5 规则开例外 | `test_mobile_gateway.py` 全文件经 `heavy_run.sh` 跑 |
| P3-1 访问规则推荐 tag 写法、提醒整份替换的副作用 | A4 的示例改成 Judge 给的 tag 写法（`tag:qm-gw`，`proto: tcp`，邮箱写占位符），手机仍用 host 别名；原“整份替换”改成“先看原文件里有没有别的段（tagOwners、nodeAttrs、autoApprovers、出口节点、子网路由），有就保留，只删全部放行”；写明怎么给机器打 tag；grants 写法作为另一种 | 文档 |
| P3-2 存活变异 J4、J9、J10 | 补三条测试：(a) 请求在截止前一刻读完，回一个 24 MB 的响应，客户端停 3 秒才读，要完整送达；(b) 握手之后在底层 fd 上写一个坏的 TLS 记录：静默关闭、标准错误里没有 Traceback、名额归还；(c) 记录 ResourceWarning，几次请求之后不能有 `unclosed SSLSocket` | J4、J9、J10 重跑，要被杀死 |
| P3-3 `Restart=on-failure` 没有断言（J18 存活） | T9 断言 `Restart=on-failure`、`RestartSec` 是 1 到 60 的整数 | J18 重跑 |
| P3-4 写响应没有总时限 | **做**。`Limits` 加 `response_s`（缺省 60 秒）：一个响应从第一次写开始，到写完为止的总时限；每块的等待取“空闲 15 秒”和“到截止还剩多久”中较小的那个，过了截止就断开。保持连接时每个请求重新计时 | 新测试：响应总时限 1.5 秒，客户端每 0.5 秒读 64 KB，8 MB 的响应 4 秒内被断开、名额归还；变异“去掉写总时限”要被杀死 |
| P3-5 `--allow-lan` 放行的不只是局域网；IPv6 的说法不准 | **做**。只支持 IPv4（服务器是 `AF_INET`，IPv6 本来就绑不上），任何 IPv6 写法（包括 `::1`、`::ffff:…`）一律拒绝并说明“只支持 IPv4”。`--allow-lan` 只放行 `10/8`、`172.16/12`、`192.168/16` 三段；`255.255.255.255`、`198.18/15`、`192.0.2/24`、`169.254/16` 有开关也拒绝。回环只认 `127.0.0.0/8`。第 4 节的表在本节后面重写一份（不改原表） | T7 加这些地址；变异“开关放行 `is_private`”“接受 IPv6”要被杀死 |
| P3-6 按来源的并发上限 | **延后，不做** | 现在只有手机一个来源能连到 8791（访问规则），按来源的上限和全局上限效果一样，挡不住手机自己。等以后真有第二个来源（成员的手机）再做。写进 `mobile_gateway.md` 已知限制 |
| 限速（原 nginx 的 `limit_req`，遗留第 2 条） | **按 Judge 意见延后** | 理由同上；手机丢了先吊销设备、从 tailnet 移除。写进 `mobile_gateway.md` 已知限制和 9.2 节，写明什么时候要做（有第二个来源时） |
| P3-7 A4 加“Windows 登录时启动 WSL” | 做：A4 加一步，在 Windows 任务计划程序里建“用户登录时”运行 `wsl.exe -d Ubuntu --exec /bin/true` 的任务，写明怎么建、怎么验证 | 文档 |
| P3-8 install.sh 的证书检查 | 做：私钥接受 `600` 或 `400`；私钥或证书是符号链接时明确说“是符号链接”而不是“权限不对”；证书、私钥要当前用户能读（`[ -r ]`，仍不读内容）；私钥属主要是当前用户 | 部署测试加 400 满足、符号链接、证书不可读、私钥属主（属主一项在测试里改不了属主，只做静态检查：脚本里有 `stat -c %u` 与 `id -u` 的比较） |
| P3-9 等待脚本单次 `ip` 没有超时 | 做：`timeout 5 ip …` | T8 加一个卡住的假 `ip`：脚本按上限退出 1，不跟着卡住 |
| P3-10 处理函数里的异常仍打整段回溯 | **本分支不改** | `v2/app-amounts` 的 `Server.handle_error` 已经解决（只打一行），本分支再写一份会让两个分支在同一处各写一个子类，合并时冲突更大。合并说明写进 `mobile_gateway.md` 9.5 节：合并时保留它的 `Server` 子类 |
| P3-11 ① `test_install_prep` 的偶发失败 | **不查** | 不是本分支引入的（Judge 也这么判断），也不在本分支改动的范围；记为遗留，另开任务 |
| P3-11 ② 证书在绑定之后才加载 | 做：先建 `SSLContext` 并 `load_cert_chain`，再绑定端口；去掉 `try/except` | 原测试改成“证书读不了时根本没有绑定” |
| P3-11 ③ 监听队列只有 5 | 做：`attach` 里把监听队列调到 `Limits.backlog`（缺省 32），用 `listen()` 重设，不需要服务器子类 | 测试从 `ss -ltn` 读 Send-Q 是 32 |
| P3-11 ④ README 说 `systemd-analyze` 会提示找不到 tailscaled | 改：Judge 实测 rc=0、没有提示，删掉这句 | 文档 |
| P3-11 ⑤ 变异和测试的对应应记在自己的文档里 | 做：12.1 节 | 文档 |
| P3-12 预登记标题改号 | 照做：本节加在末尾，不改已有编号 | |

### 12.3 第二轮变异（至少 8 个；每个都跑全部相关测试文件）

固定清单：`test_mobile_gateway.py` 全文件、`test_mobile_gw_transport.py`、`test_mobile_deploy.py`、`test_install_prep.py`，经 `heavy_run.sh` 跑。悉尼时间 11:15–12:35 不跑。

| # | 变异 | 应该杀死它的测试 |
|---|---|---|
| J4 | 写之前不把超时恢复成空闲时限 | P3-2 (a) |
| J9 | 请求中途的 `ssl.SSLError` 不吞 | P3-2 (b) |
| J10 | `finish` 不显式关 TLS 套接字 | P3-2 (c) |
| J18 | 服务文件 `Restart=no` | T9 |
| N1 | 去掉写响应的总时限 | P3-4 的新测试 |
| N2 | `--allow-lan` 退回放行所有 `is_private` | T7 |
| N3 | 接受 IPv6 地址 | T7 |
| N4 | 安装脚本不接受 400 的私钥 | 部署测试 |
| N5 | 安装脚本不检查证书能不能读 | 部署测试 |
| N6 | 等待脚本去掉 `timeout 5` | T8 卡住的假 `ip` |
| N7 | 证书在绑定之后才加载 | 证书读不了的测试 |
| N8 | 不调监听队列 | 监听队列测试 |
| N9 | 重新 `import socket`（P2-1 本身） | `test_mobile_gateway.py::test_c5_…` |

## 13. Judge GW-D7 之后的结果（代码提交 1fa5f4d 之后补记）

### 13.1 监听地址（取代第 4 节的表；第 4 节原样保留不改）

| 地址 | 缺省 | `--allow-lan` |
|---|---|---|
| 回环 `127.0.0.0/8` | 允许，可以不带 TLS | 允许 |
| tailnet `100.64.0.0/10` | 允许，**必须带 TLS** | 允许，必须带 TLS |
| RFC 1918：`10/8`、`172.16/12`、`192.168/16` | **拒绝** | 允许，必须带 TLS |
| `0.0.0.0`、`255.255.255.255`、`169.254/16`、`192.0.2/24`、`198.18/15`、组播、tailnet 段外的 `100.x`、公网地址 | 拒绝 | 仍然拒绝 |
| 任何 IPv6 写法（`::1`、`::`、`::ffff:…`、`fd7a:115c:a1e0::/48` 这类 Tailscale 自己的 IPv6 段、`fe80::…`） | 拒绝：只支持 IPv4（监听套接字是 `AF_INET`） | 仍然拒绝 |

第 4 节原表里把 `fd7a:115c:a1e0::/48` 写成“局域网 IPv6 私有地址”是错的：它是 Tailscale 自己的 IPv6 段；而且服务器是 IPv4 的，原表里“`::1` 允许”实际也绑不上。

### 13.2 回归

经 `heavy_run.sh`（4G）在 1fa5f4d 上跑 `test_mobile_gateway.py` 全文件、`test_mobile_gw_transport.py`、`test_mobile_deploy.py`、`test_install_prep.py`：**155 passed，0 failed**（06:40–06:42）。P2-1 那条 `test_c5_no_forwarding_whitelist_only_and_nothing_read_from_disk` 恢复通过。和 `v2/app-amounts` 试合并（`git merge-tree`）仍然只有 `__main__.py` 一处冲突，合并结果里 `transport.py` 不导入 `socket`。

### 13.3 第二轮变异：29 个，全部杀死

每个变异都跑上面四个测试文件（`test_mobile_gateway.py` 全文件在内），经 `heavy_run.sh`，加 `-x`：杀死就停在第一条失败的测试；没被杀死的会把四个文件全部跑完。跑完恢复原文件，工作树里只有本轮未提交的文档改动。

12.3 节计划的 13 个（**13/13 杀死**），表里是第一条失败的测试（`test_mobile_gw_transport.py`，除非注明）：

| # | 变异 | 第一条失败的测试 |
|---|---|---|
| J4 | 写之前不按“空闲时限和响应截止”重设超时 | `test_gw_d7_j4_a_response_after_a_late_request_gets_the_full_write_time` |
| J9 | 请求中途的 `ssl.SSLError` 不吞 | `test_gw_d7_j9_a_bad_tls_record_mid_request_closes_quietly` |
| J10 | `finish` 不显式关 TLS 套接字 | `test_gw_d7_j10_tls_sockets_are_closed_explicitly` |
| J18 | 服务文件 `Restart=no` | T9 |
| N1 | 去掉写响应的总时限 | `test_gw_d7_a_trickling_reader_is_cut_at_the_response_deadline` |
| N2 | `--allow-lan` 退回放行所有 `is_private` | T7 |
| N3 | 接受 IPv6 | T7 |
| N4 | 安装脚本不接受 400 的私钥 | `test_mobile_deploy.py::test_gw_d7_install_checks_certificate_files_precisely` |
| N5 | 安装脚本不检查证书能不能读 | 同上 |
| N6 | 等待脚本去掉 `timeout 5` | `test_gw_d7_wait_script_does_not_hang_on_a_stuck_ip` |
| N7 | 证书在绑定之后才加载 | `test_t7_bad_certificate_leaves_no_bound_port` |
| N8 | 不调监听队列 | `test_gw_d7_listen_backlog_is_raised` |
| N9 | `transport.py` 重新 `import socket`（P2-1 本身） | `test_mobile_gateway.py::test_c5_no_forwarding_whitelist_only_and_nothing_read_from_disk` |

第一轮的 M1–M16 按改过的代码重新写了替换串，同样跑四个文件：**16/16 杀死**，第一条失败的测试与 12.1 节一致（M15 改成“私钥任何权限都放行”）。

### 13.4 偏离 12.2 节的地方

- 没有偏离。P3-6（按来源的并发上限）和限速按计划延后，理由写在 `mobile_gateway.md` 第 11 节第 8 条；P3-10 本分支不改，合并说明写在 `mobile_gateway.md` 9.5 节末尾；P3-11 ① 不查，记为遗留。

## 14. P3-11 ①：`test_install_prep` 的偶发失败（预登记，先于代码提交）

> **本节取代前面的两处说法（2026-11-16 补注；前面的原文按“只加不改”保留）：**
> - 12.2 表里“P3-11 ① `test_install_prep` 的偶发失败”一行的“**不查** …… 记为遗留，另开任务”；
> - 13.4 里的“P3-11 ① 不查，记为遗留”。
>
> 这两处写的时候打算不查。之后主控要求查清楚，本节查出了原因并在本分支修了（只改测试），所以 P3-11 ① **不再是遗留**。12.2、13.4 的其余内容不受影响：P3-6 和限速仍然延后，P3-10 仍然在合并时解决。

主控要求查清楚，不留着。

### 14.1 查到的事实

- **是哪条**：`tests/v2/test_install_prep.py::test_gen_ca_outputs_formats_permissions_and_encrypted_ca_key`。在本分支 1fa5f4d 上单独连跑 60 次，失败 4 次（第 1、33、41、47 次）。
- **失败的断言**：4 次全是第 100 行 `assert PHRASE not in out_text`（“口令不回显、不打印”）。终端输出里出现了口令，位置都在 `Verifying - Enter PEM pass phrase:` 后面。
- **为什么**：用诊断脚本 `~/c3_scratch/gwd7_ipdiag.py` 复现。它和测试的 `_gen_tty` 做法相同，另外在每次回答口令的那一刻，从伪终端主端读一次 `termios` 的 `ECHO` 位。80 次里口令泄露 3 次，**3 次都是回答时 ECHO 还开着**；ECHO 关着时一次都没有泄露。
  - openssl 的做法是：先打印提示，再关回显，再读；两次提示之间（第一遍和“Verifying”之间）会把回显恢复一次。
  - 测试一看到提示文字就立刻写入口令，偶尔抢在 openssl 关回显之前，伪终端就把口令回显到了输出里。
- **结论**：这是测试驱动伪终端的时序竞争，**不是 `gen_ca.sh` 的问题，也和网关无关**。真人看到提示再敲键盘，openssl 早已关掉回显。`gen_ca.sh` 不接收、不打印口令这一点不受影响。

### 14.2 改法（只改测试）

- `_gen_tty` 看到新的口令提示之后，**先等伪终端的 ECHO 位关掉再写口令**：每 10 毫秒读一次 `termios.tcgetattr(主端)`，最多等 5 秒。在 Linux 上，伪终端主端和从端共用一份 termios。
- 5 秒还没关就照样写入。这时如果 openssl 真的没关回显，口令会出现在输出里，`PHRASE not in out_text` 照样会抓到；所以这一改不会掩盖真正的泄露。
- 放在本分支修：它属于手机部署的安装准备（`deploy/mobile/user`），本分支已经在改这一块；只改测试，`gen_ca.sh` 不动。`v2/app-amounts` 没有改这个文件。

### 14.3 验证

- 改后这条测试单独连跑 100 次，要 0 次失败。
- 诊断脚本改成“等 ECHO 关掉再写”后跑 80 次，要 0 次泄露。
- `test_install_prep.py` 全文件跑一遍。悉尼时间 11:15–12:35 不跑重测试；`test_mobile_gateway.py` 全文件的回归放到 12:35 以后，经 `heavy_run.sh` 跑。
- 变异：去掉等待（恢复“看到提示立刻写”）。这是概率性的竞争，单次不一定能杀死；记录的办法是用同样 100 次的连跑，看失败次数回到大于 0。

### 14.4 结果（代码提交 e11838f 之后补记）

- 改后这条测试单独连跑 100 次（每次一个新的 pytest 进程）：**0 次失败**。`test_install_prep.py` 全文件 11 条通过。
- 用测试自己的 `_gen_tty` 在同一个进程里连跑（`~/c3_scratch/gwd7_ipdiag2.py`）：

  | 版本 | 次数 | 口令出现在输出里 |
  |---|---|---|
  | 改后（等回显关掉再写） | 100 + 300 | 0 |
  | 变异：去掉等待（等于改之前） | 100 + 300 | 1 + 5 |

- 变异只能按概率杀死。去掉等待之后，用新 pytest 进程连跑 100 次那一组碰巧 0 次失败，所以变异的证据用上面同进程连跑的数字（共 400 次里 6 次）。改之前的诊断脚本（`gwd7_ipdiag.py`）两轮各 80 次，分别泄露 3 次、2 次，**每一次泄露都发生在回答时 ECHO 还开着**。
- 四个相关测试文件的回归（经 `heavy_run.sh`，`test_mobile_gateway.py` 全文件在内）已排队。悉尼 11:15–12:35 拿到锁也不跑；没跑完的放到 12:35 之后再跑，结果另行报告。
- 回归已跑完：经 `heavy_run.sh` 在 e11838f 上跑四个文件，**155 passed，0 failed**（悉尼 10:54–10:56，在 11:15 之前）。

## 15. Judge 复核（6fe8785，结论：通过）之后剩下的 P3：预登记（2026-11-16，先于代码提交）

依据《Judge GW-D7 20261116》“复核（6fe8785）”R7 的 7 条建议。都不阻塞，按项目规矩全部修完再交 Judge 轻量复核。本节只往文件末尾加。

### 15.1 逐条改法和验证方法

| # | Judge 条目 | 改法 | 怎么验证 |
|---|---|---|---|
| 1a | K1 存活：写截止不按请求重置 | 只加测试，不改代码。响应总时限 1 秒，同一个保持连接上发三个请求，中间各停 1.2 秒：三个都要 200 | 变异 K1（去掉 `handle_one_request` 里两处 `self._writer.deadline = None`）下这条测试失败；原代码通过 |
| 1b | K2 存活：每块等待不封顶在空闲时限 | 只加测试。先断言处理类的空闲时限是 15 秒（生产值），再把这一个服务器实例的处理类的 `timeout` 改成 1 秒，响应总时限设 30 秒；客户端发完请求不读，32 MB 的响应：名额要在 6 秒内归还。这样测的是“每块最多等空闲时限，不是等到总截止”这条逻辑，不用真等 15 秒 | 变异 K2（`settimeout(min(self.idle, left))` 改成 `settimeout(left)`）下失败；原代码通过 |
| 1c | K4 存活：安装脚本私钥属主只有静态检查 | 只加测试。`PATH` 里放一个假的 `id`：`id -u` 返回一个不是当前用户的编号，其余参数转给真的 `id`。`--apply` 要退出 3，输出里有“server.key 的属主不是当前用户”，单元文件一个都不装；换回真的 `id` 退出 0 | 变异 K4（属主不对时 `|| true`）下失败；原代码通过 |
| 1d | K9、K10 存活：`Limits` 的缺省值没有断言 | 只加测试。`Limits()` 的全部字段逐个断言：16、10、20、60、32；`serve()` 不给 `limits` 时装上的就是这组缺省值；处理类的 `timeout` 是 15 | 变异 K9（`response_s` 缺省 6000）、K10（`max_conns` 缺省 1600）、另加 L1（`serve()` 不给 `limits` 时用别的值）下失败；原代码通过。K9、K10 测得到，不需要别的手段兜底 |
| 2 | `test_install_prep` 的盲区：程序关回显之后、读之前又把回显打开（`flicker`），测试照样通过 | 只改测试。`_wait_echo_off` 改成“回显关掉并且**连续 0.5 秒一直关着**才写口令”；中途又打开就重新等，等满上限（缺省 5 秒）照样写，这时口令被回显，`PHRASE not in out_text` 抓得到。另加一组测试，用测试自己写的假 openssl（在临时目录里，自己在 `/dev/tty` 上问口令，再把口令交给真的 openssl）跑 `gen_ca.sh`，三种做法：`off`（先关回显再读）口令不出现在输出里；`on`（一直不关）出现；`flicker`（关 0.2 秒后又打开再读）出现。出现就是主测试那条断言会失败的情形 | 变异 F1（去掉“连续 0.5 秒”，一看到回显关掉就写）下 `flicker` 那条失败；变异 F2（完全不等，看到提示就写）下 `off` 那条失败。另外用 Judge 的假 openssl（`~/c3_scratch/judge_gwd7/probes/fakeossl`，只读）跑主测试：`off` 通过，`on`、`flicker` 失败 |
| 3 | `wait_tailnet.sh` 的可执行位在 1fa5f4d 里丢了 | 恢复成 100755（`git update-index --chmod=+x` 加 `chmod`）。加一条测试：文件有属主的可执行位；在 git 检出里，索引记的模式是 100755 | 变异（去掉可执行位）下测试失败 |
| 4 | 60 秒的响应总时限和最大响应大小没有对过 | 先测算，再按 15.2 的规则决定改不改代码 | 见 15.2 |
| 5 | 4.1a 的计划任务没有实测；万一注册时报“拒绝访问” | 文档：4.1a 补一句“报‘拒绝访问’就在管理员 PowerShell 里注册，`-User $env:USERNAME` 保持不变”。4.1a 整节标为“可选；站长 2026-11-16 暂不采用”，内容不删 | 文档 |
| 6 | 13.4 写“P3-11 ① 不查，记为遗留”，第 14 节随后查清并修了 | 在第 14 节标题下面加一段，注明它取代 13.4 和 12.2 表里的哪几句。只加不删 | 文档 |
| 7 | 合并时冲突块外面还有一行 `ThreadingHTTPServer` | `mobile_gateway.md` 9.5 节的合并说明末尾补一句 | 文档；交回前用 Judge 的 `resolve_merge.py` 试合并一次 |

### 15.2 第 4 条：怎么测算，按什么规则决定

- **不读真实数据。** 不看 `~/qm_app/snapshots`，不看个人目录。只用代码里的上限和合成数据。
- 先从代码列出网关能发出的每一类响应和它有没有大小上限（`app.py` 的路由表）。
- 快照文件没有上限，用导出测试的合成产物（`tests/v2/test_mobile_export.py` 的 `make_world`）在临时目录里真的导出，量每个文件的字节数。三档：
  - 测试夹具原样（3 只票）；
  - 生产的形状：名单上 11 只票（`mobile_export.md` 记的 2026-11-12 实况），每只都有四维拆解；
  - 放大 10 倍：盘前候选 110 只，纸面委托 60 条，大脑标记 30 条，每条理由 400 个汉字、5 条风险提示各 100 个汉字；决策日志 27 个交易日，每天 60 条都有记录。
- 另外按白名单的字段上限算出“一张卡片最多多大”，只作参考，不作判断依据（它要求每个字段都写满上限）。
- **判断规则（先写下，测完不改）**：取“放大 10 倍”那一档里最大的文件和各路由的硬上限，两者中较大的记为 S。
  - S 不超过 600 KB（6 MB 的十分之一）：不改代码，把测算结果、余量、以后什么情况要重新看写进文档。
  - S 超过 600 KB：把响应总时限改成按字节数算（`max(60 秒, 字节数 ÷ 最低速率)`），补测试和变异。
- 测算脚本：`~/c3_scratch/gwd7_resp_size.py`（不进仓库，结果记在本文件）。

### 15.3 回归和试合并

- 回归：`test_mobile_gateway.py` 全文件、`test_mobile_gw_transport.py`、`test_mobile_deploy.py`、`test_install_prep.py`，经 `heavy_run.sh`（4G）。和 6fe8785 的 155 条逐条比对：新增失败 0，消失的用例 0，多出来的只能是本节新加的测试。
- 试合并：临时工作树里把 `v2/app-amounts`（0d175ed）合进来，用 Judge 的 `resolve_merge.py` 解决，确认冲突仍然只有 `serve()` 一处；加跑 amounts、holdings 的测试。跑完 `git merge --abort`，删掉临时工作树。
- 悉尼 00:30–05:00、11:15–12:35 不跑重测试，排队的任务也不拖进这两个窗口。

## 16. 第 4 条的测算结果和由此定下的改法（预登记补充，2026-11-16，先于代码提交）

### 16.1 网关能发出的响应（读 `app.py` 的路由表）

| 响应 | 大小上限 |
|---|---|
| 各接口自己拼的 JSON（`sync/latest`、配对、回执、动作、链头、吊销、各种拒绝） | 很小，几百字节到几 KB；请求体上限 8 KB |
| `me/holdings_ratio.json`（合并 `v2/app-amounts` 之后还有 `me/holdings_amounts.json`） | 代码里写死 512 KB（`MAX_HOLDINGS_BYTES`），超过不发 |
| 快照文件：`sync/g/<数据日>/<代>/index.json`、各树的 `manifest.json` 和 `<文件>.json` | **网关没有上限**，文件多大就发多大。没有按“序列”单独导出的接口：日历（60 个交易日）、对账（20 个交易日）、决策日志（30 个交易日）都是快照里的普通文件 |

### 16.2 合成产物的测算（`~/c3_scratch/gwd7_resp_size.py`，临时目录，没有读任何真实数据；峰值常驻内存 154 MB）

| 档 | 文件数 | 一代合计 | 最大的文件 | 第二大 |
|---|---|---|---|---|
| 测试夹具原样（3 只票） | 24 | 49 KB | `ops/health.json` 7.5 KB | `judge/reconcile_system.json` 6.0 KB |
| 生产的形状（名单 11 只；决策日志 26 天、每天 6 条有记录） | 36 | 245 KB | `users/u01/decisions.json` 71 KB | `research/candidates.json` 22 KB |
| 放大 10 倍（候选 110、委托 60、大脑 30；决策日志 26 天、每天 60 条有记录） | 161 | 2.83 MB | `users/u01/decisions.json` **674 KB** | `research/candidates.json` 444 KB |
| 参考：每个字段都写满白名单上限的一张候选卡 | | | 候选文件里每张卡约 76 KB；这只票的个股文件 143 KB | |

- 决策日志是最大的：每条有记录的决定约 430 字节，随“30 个交易日里记了多少条”线性增长。
- 候选文件随名单长度增长。白名单只限每个字段的长度，不限卡片张数：每张都写满上限的话，约 79 张就到 6 MB。这是理论上限，正常的理由只有一两百字。
- 文件是带缩进的 JSON（`indent=1`），上面的字节数已经包含缩进。

### 16.3 按 15.2 的规则判断

S = max(放大 10 倍的最大文件 674 KB，路由硬上限 512 KB) = **674 KB，超过 600 KB**。按预先写下的规则，**改代码**：响应总时限按字节数放宽。

如实说明余量：生产形状下最大 71 KB，是 6 MB 的 1/84；放大 10 倍后是 1/9。60 秒在今天并不紧。改的理由是这两点加在一起：快照文件在网关这一头没有大小上限，而决策日志和候选文件都随数据线性增长；固定 60 秒对大文件意味着“慢但一直在走的手机”会被切断，而且每次重试都从头开始，永远下不完。

### 16.4 改法

- `Limits` 加 `response_bps`（最低速率，缺省每秒 32 KiB）。一个响应允许的总时长 = `max(response_s, 这个响应的字节数 ÷ response_bps)`。
  - 约 1.9 MB（60 秒 × 32 KiB）以内的响应和现在完全一样，都是 60 秒；所以 16.2 表里所有的档都不受影响。
  - 更大的按最低速率算：6 MB 是 188 秒，15 MB 是 469 秒。
  - 32 KiB/s 的依据：Judge 估算的慢速移动网络是 100 KB/s，取它的三分之一左右，留出抖动的余地；实际速率在 100 KB/s 以上时，这个时限对任何大小的响应都不会先到。
- 响应头和响应体是分两次写的，写响应体的时候才知道有多大：`_Writer.write` 里累计“这个响应已经交给它的字节数”，每次写都按累计值重算截止。保持连接时每个响应重新累计（和截止时刻一起清零）。
- 每块最多等 15 秒的空闲时限不变：完全不读的客户端仍然 15 秒断开。
- 代价：能拿到大响应的只有已配对的设备（未认证的响应都很小）。它故意按最低速率慢慢读，一个 6 MB 的文件能占一个名额 188 秒而不是 60 秒。名额是 16 个，访问规则只放手机一个来源，接受。
- 对已有测试的影响：`test_gw_d7_a_trickling_reader_is_cut_at_the_response_deadline` 用 32 MB 的响应测 1.5 秒的时限；按新规则 32 MB 缺省会放宽到 1024 秒，所以这条测试要显式给一个很高的最低速率（每秒 64 MiB，32 MB 只算 0.5 秒），让起作用的仍然是 1.5 秒。测的东西不变，只多一个参数。Judge 的探针 4（4 MB 涓流读，原来 70 秒时已断开）在新规则下是 128 秒断开，这是有意的变化。

### 16.5 新增的测试和变异

| 测试 | 测什么 |
|---|---|
| `test_gw_d7_a_large_response_gets_more_time_by_its_size` | `response_s` 1 秒，16 MB 按每秒 2 MiB 是 8 秒；客户端停 2.5 秒才读，要完整送达 |
| `test_gw_d7_the_size_based_deadline_is_per_response_and_still_cuts_a_trickling_reader` | `response_s` 0.5 秒，32 MB 按每秒 16 MiB 是 2 秒；同一个保持连接上正常读完三个响应，第四个涓流地读：在 1.2 到 5 秒之间被断开、名额归还 |
| `test_gw_d7_k9_k10_default_limits_are_pinned` | 缺省值里多钉一个 `response_bps = 32768` |

| # | 变异 | 应该杀死它的测试 |
|---|---|---|
| R1 | 不按字节数放宽（截止只用 `response_s`） | 第一条 |
| R2 | 取较小的那个（`max` 写成 `min`） | 第一条、第二条 |
| R3 | 字节数不按响应清零（保持连接上一直累加） | 第二条（第四个响应会变成 8 秒） |
| R4 | 最低速率的缺省值改成每秒 32 字节（等于没有截止） | 缺省值那条 |
| R5 | 每次写都从头起算（起点不固定在第一次写） | 第二条不一定能杀：响应体是一次 `write` 交下来的，起点只在写响应头和写响应体之间挪了一点。跑完如实记录；杀不死就说明原因 |

## 17. 第 15、16 节的结果（代码提交 2e75d34 之后补记，2026-11-17）

所有测试都经 `heavy_run.sh`（4G）跑，三轮分别在悉尼 11-16 的 17:41–17:48、20:43–20:46、21:2x，都不在 00:30–05:00 和 11:15–12:35 里。输出在 `~/c3_scratch/gwd7_p3/`。

### 17.1 变异（独立工作树 `~/c3_scratch/gwd7_p3_mut`，内容和待提交的改动逐字节相同；跑完已还原并删除）

原代码上这 12 条新测试全部通过。每个变异只改一处（K1 两处），跑“应该杀死它的测试”：

| # | 变异 | 结果 | 失败的测试 |
|---|---|---|---|
| K1 | 写截止不按请求重置 | 杀死 | `test_gw_d7_k1_keep_alive_responses_each_get_a_fresh_write_deadline` |
| K2 | 每块等待不封顶在空闲时限 | 杀死 | `test_gw_d7_k2_a_reader_that_stops_is_cut_at_the_idle_limit_not_at_the_response_deadline` |
| K4 | 安装脚本属主不对也放行 | 杀死 | `test_mobile_deploy.py::test_gw_d7_k4_install_refuses_a_private_key_not_owned_by_the_current_user` |
| K9、K10、L1、R4 | `response_s` 缺省 6000；`max_conns` 缺省 1600；`serve()` 不给 `limits` 时用别的值；最低速率缺省每秒 32 字节 | 4 个都杀死 | `test_gw_d7_k9_k10_default_limits_are_pinned` |
| F1 | 伪终端驱动不要求回显连续关着 | 杀死 | `test_pty_driver_…[flicker-True]`（另两个参数通过） |
| F2 | 伪终端驱动完全不等回显关掉 | 杀死 | `test_pty_driver_…[off-False]`（另两个参数通过）。P3-11 ① 的修法以前只能按概率验证，现在有了确定的测试 |
| X1 | `wait_tailnet.sh` 去掉可执行位 | 杀死 | `test_gw_d7_wait_script_keeps_its_executable_bit` |
| R1 | 不按字节数放宽 | 杀死 | `test_gw_d7_a_large_response_gets_more_time_by_its_size`、`…per_response_and_still_cuts_a_trickling_reader` |
| R2 | 取较小的那个 | 杀死 | 同上两条 |
| R3 | 字节数不按响应清零 | 杀死 | `…per_response_and_still_cuts_a_trickling_reader` |
| N1 | 去掉写响应的总时限 | 杀死 | `test_gw_d7_a_trickling_reader_is_cut_at_the_response_deadline`、`…per_response…` |
| J4 | 写之前不重设超时（改了 `_Writer` 之后重跑） | 杀死 | `test_gw_d7_j4_…` |
| R5 | 每次写都从头起算 | **存活**（`test_mobile_gw_transport.py` 全部 40 条通过） | 见下 |

共 16 个，杀死 15 个。**R5 存活，是实际上等价的变异**：处理类把响应头一次写出、紧接着把响应体一次写出，响应体的字节数在那一次 `write` 里就全部知道了；“从响应头开始算”和“从响应体开始算”只差两次调用之间的几十微秒。只有以后把响应体拆成多次 `write`（流式发送）时两者才有区别，那时要补测试。现在没有别的手段兜底，也不需要。

K9、K10 都测得到，不需要别的手段兜底。

### 17.2 `test_install_prep` 的盲区

- Judge 的假 openssl（`~/c3_scratch/judge_gwd7/probes/fakeossl`，只读使用）跑主测试 `test_gen_ca_outputs_formats_permissions_and_encrypted_ca_key`：`off` **通过**（2.4 秒）；`on` **失败**；`flicker` **失败**（各 20 秒：每次提示等满 5 秒后照写，口令被回显）。6fe8785 上 `flicker` 是通过的。
- 仓库里自己的三条测试（`test_pty_driver_…[off/on/flicker]`）用临时目录里的假 openssl 做同样的事，每次提示最多等 1.5 秒，三条合计约 15 秒。
- 代价：每次回答口令前多等 0.5 秒，`test_install_prep.py` 全文件多十几秒。
- 仍然看不见的：回显关掉超过 0.5 秒之后才又打开的程序。靠等待时间没法补全，如实留着。

### 17.3 序列导出（15.2、16.1 的补充）

“序列导出”在另一个分支 `v2/export-series`（还没有合进本分支）。只读了它的代码和文档，没有运行：它不加新的接口，只往已有的快照文件里加可选字段，每一块都有硬上限。纸面净值序列最多 260 个点，整块不到 64 KB（它的测试的上界），加在 `judge/paper_summary.json` 里；个股走势最多 60 个点、60 个标记，每只票的个股文件多约 2 KB；记分牌进度多约 1.2 KB。合进来之后最大的文件仍然是决策日志，16.2 的结论不变。

### 17.4 回归

- 四个文件（`test_mobile_gateway.py` 全文件、transport、deploy、install_prep）：**165 passed，0 failed**（17:46–17:48，146 秒；跑的是待提交的工作树，内容等于 2e75d34）。
- 和 6fe8785 的 155 条比：新增失败 0；消失的用例 0；多出来的 10 条都是本轮新加的（transport 6 条、deploy 1 条、install_prep 3 条）。
- 比对的做法要如实说明：计划是拿基线的用例清单逐条比。基线在 6fe8785 上收集到 155 条，但收集命令的输出里没有逐条的名字（只有总数），逐条的清单没有做出来。改用两个只读的证据：`git diff 6fe8785 2e75d34 -- tests/` 里没有删掉或改掉任何一行 `def test_` 和 `parametrize`，新增的正好是 8 个函数（其中一个带 3 个参数，共 10 条）；现在的 165 条全部通过。
- 改过的已有测试只有一条：`test_gw_d7_a_trickling_reader_is_cut_at_the_response_deadline` 多了一个参数 `response_bps=64 MiB/s`（原因见 16.4）。它在变异 N1 下仍然失败。

### 17.5 和 `v2/app-amounts` 试合并

临时工作树里把 0d175ed 合进 2e75d34（20:43–20:46）：

- 冲突的文件只有 `quantmind/v2/mobile_gw/__main__.py`，冲突标记一组，在 `serve()` 开头。`mobile_gateway.md`、`app.py`、`test_mobile_gateway.py` 自动合并（本轮改了 `mobile_gateway.md` 的 9.5 节和第 11 节，没有引出新的冲突）。
- Judge 的 `resolve_merge.py` 原样能用（`resolved`）：解决后没有冲突标记，建服务器的只有一行 `srv = Server((host, port), make_handler(gw))`，`transport.py` 不导入 `socket`。
- 六个文件（上面四个加 `test_mobile_amounts.py`、`test_mobile_holdings.py`）：**225 passed，0 failed**（Judge 上一轮是 215，多的 10 条就是本轮新加的）。
- 跑完 `git merge --abort`，临时工作树状态为空，已删除。
- `v2/app-amounts` 的分支头在这期间往前走了（b88e47b，之后 1064f14）。按任务书用的是 0d175ed；对 b88e47b 只做了 `git merge-tree`（只读）：同样只有 `__main__.py` 一处冲突。1064f14 没有试。

### 17.6 没做到的地方

- R5 存活（等价变异，见 17.1）。
- 基线的逐条用例清单没有做出来，用别的证据代替（见 17.4）。
- 盲区没有完全补上：只覆盖 0.5 秒以内又打开回显的程序（见 17.2）。
- 4.1a 的计划任务仍然没有实测（约束不允许建计划任务），文档只补了说明。
- 新的最低速率（每秒 32 KiB）没有在真的慢速网络上测过，只在本机回环上测了逻辑。

## 18. Judge 复核（406d6ac，结论：通过）之后的三条 P3：预登记（2026-11-17，先于代码提交）

依据《Judge GW-D7 20261116》“复核（406d6ac）”第 7 节。本节只往文件末尾加。

### 18.1 P3-a：按字节数放宽的时限加一个上限

- 现状：响应允许的总时长 = `max(response_s, 字节数 ÷ response_bps)`，没有封顶。以后出现特别大的文件时，一个名额能被占很久（60 MB 是 31 分钟）。
- 改法：`Limits` 加 `response_max_s`，缺省 600 秒。总时长 = `min(response_max_s, max(response_s, 字节数 ÷ response_bps))`。
  - 约 1.9 MB 以内仍是 60 秒；到约 18.75 MB（600 秒 × 32 KiB）为止按最低速率算；再大一律 600 秒。
  - 600 秒封顶意味着：超过 18.75 MB 的响应，平均速率要高于“字节数 ÷ 600 秒”才下得完（60 MB 要 100 KB/s）。现在最大的文件在放大 10 倍时也只有 674 KB，离这里很远。
- 测试：
  - 新的一条：`response_s` 0.5 秒，32 MB 按每秒 1 MiB 算是 32 秒，上限给 2 秒；客户端涓流地读，要在 1.2 到 5 秒之间被断开、名额归还。
  - `test_gw_d7_k9_k10_default_limits_are_pinned` 里多钉一个 `response_max_s = 600`。
- 变异：C1 去掉上限（不取 `min`）→ 新的那条要失败；C2 上限的缺省值改成 6000 → 缺省值那条要失败。

### 18.2 P3-b：`100 Continue` 之后响应时限重新起算

- 现状（Judge 的 `probe_r5.py`）：请求带 `Expect: 100-continue` 时，标准库先写一行 `100 Continue`。写截止从这一次写开始算，客户端上传请求体用掉的时间被算进了响应的时限。响应时限 1 秒、上传 1.5 秒时，连接被关，没有响应。按生产的限值（请求 20 秒小于响应 60 秒）不会失败，只是大响应少几秒余量。
- 改法：连接层覆盖 `handle_expect_100`：标准库写完 `100 Continue` 之后，把写截止清零。响应时限从真正开始写响应（状态行和响应头）时起算。上传请求体的时间仍然受读请求的总时限管，不会因此多出一段不受限的时间；`100 Continue` 那一行只有几十字节，它自己的写仍然受 60 秒和每块 15 秒管。
- 测试：照 Judge 的场景，响应时限 1 秒、请求时限 5 秒；带 `Expect: 100-continue` 发请求头，收到 `100 Continue` 后停 1.5 秒再发请求体：要拿到 200，假网关被调用一次。
- 变异：E1 去掉清零 → 这条测试要失败。
- R5 的说法（17.1、17.6）相应更正：见 18.4。

### 18.3 P3-c：回显关掉 0.5 秒以后又打开的盲区

按 Judge 的意见接受，不再改测试。Judge 用 `flicker8`（关 0.8 秒后又打开再读）实测：主测试通过，也就是看不见。原因和取舍：驱动只能靠“回显连续关着多久”来判断，等得再久也只是把盲区往后挪，而每次回答口令前的等待都会加到测试时间上；真的 openssl 关掉回显之后一直关到读完，不会这样做。这条盲区以 17.2 和本节为准，记为已知限制。

### 18.4 对 17.1、17.6 里 R5 说法的更正（原文按“只加不改”保留）

17.1 写 R5（每次写都从头起算）“是实际上等价的变异”。**这个说法不准确**：Judge 找到了能区分它的路径，就是 18.2 的 `100-continue`。406d6ac 上原代码在那个场景下没有响应，R5 变异反而是 200。准确的说法是：

- 在 406d6ac 上，R5 只在“生产限值、且客户端不发 `Expect: 100-continue`”时和原代码没有区别；
- 18.2 改完之后，原代码在 `100-continue` 场景下也是 200，和 R5 一致。那时已知的写路径只有三种：`100 Continue` 一行（之后清零）、响应头一次、响应体一次，R5 和原代码只差响应头和响应体两次写之间的几十微秒。R5 预计仍然存活，仍然没有测试能杀死它；以后把响应体拆成多次写时要补测试。

### 18.5 验证的做法

- 新测试先在 406d6ac 上跑一遍，要失败：独立工作树检出 406d6ac，只把新的测试文件拷过去。
- 变异：C1、C2、E1，加上重跑受这次改动影响的 K1、R1、R2、R3、N1、J4；R5 跑 `test_mobile_gw_transport.py` 全文件，如实记录。
- 回归：四个文件，和 406d6ac 的 165 条逐条比对（用 `-o addopts=""` 收集用例名，Judge 的做法），新增失败 0、消失的用例 0。
- 试合并：临时工作树里把 `v2/app-amounts` 1064f14 合进来，用 Judge 的 `resolve_merge.py` 解决，跑六个文件。跑完 `merge --abort`，删掉临时工作树。
- 重测试经 `heavy_run.sh`，悉尼 11:15 之前跑完；拿到锁太晚就不跑，排到 12:35 以后。

## 19. 第 18 节的结果（代码提交 5d434c1 之后补记，2026-11-17）

重测试经 `heavy_run.sh`（4G）跑了一轮：悉尼 07:27:53–07:35:30，不在 00:30–05:00 和 11:15–12:35 里。输出在 `~/c3_scratch/gwd7_q/`。跑的是待提交的工作树，回归全过之后才提交（5d434c1），提交后工作树状态为空，所以 5d434c1 的内容就是被测的内容。预登记 d819c00（06:48）只加了 42 行、没删任何一行，早于代码提交（07:32）。

### 19.1 新测试先在 406d6ac 上失败

独立工作树检出 406d6ac，只把新的测试文件拷过去，跑三条：**3 failed**。

- `test_gw_d7_the_response_deadline_starts_after_100_continue`：断言失败，“连接被关了，没有响应”，就是 Judge 探针看到的现象。
- `test_gw_d7_k9_k10_default_limits_are_pinned`：缺省值里少了 `response_max_s: 600.0`。
- `test_gw_d7_the_size_based_deadline_is_capped`：在 406d6ac 上是构造 `Limits(response_max_s=…)` 时抛 `TypeError`，也就是在“没有这个参数”这一层就失败了，没有走到行为。它能不能区分“有上限 / 没上限”，由变异 C1 证明（19.2）。

Judge 的 `probe_r5.py`（只读使用，跑前后 sha256 相同；2026-11-17 12:59 另跑，轻量，只在 127.0.0.1）：

| 代码 | `100 Continue` 后上传 1.5 秒、响应时限 1 秒 |
|---|---|
| 406d6ac（临时工作树，跑完已删） | 连接关闭，没有响应（`gw.calls = 1`） |
| 5d434c1 | `HTTP/1.1 200 OK`（`gw.calls = 1`） |

### 19.2 变异（独立工作树 `~/c3_scratch/gwd7_q_mut`：d819c00 加待提交的改动，和开发工作树的改动逐字节相同；跑完已还原并删除）

原代码上这些变异要用到的 8 条测试全部通过。每个变异只改一处（K1 两处）：

| # | 变异 | 结果 | 失败的测试 |
|---|---|---|---|
| C1 | 去掉上限（不取 `min`） | 杀死 | `test_gw_d7_the_size_based_deadline_is_capped` |
| C2 | 上限的缺省值改成 6000 | 杀死 | `test_gw_d7_k9_k10_default_limits_are_pinned` |
| E1 | `100 Continue` 之后不清零 | 杀死 | `test_gw_d7_the_response_deadline_starts_after_100_continue` |
| K1 | 写截止不按请求重置 | 杀死 | `test_gw_d7_k1_…`、`…per_response_and_still_cuts_a_trickling_reader` |
| R1 | 不按字节数放宽 | 杀死 | `…a_large_response_gets_more_time_by_its_size`、`…is_capped`、`…per_response…` |
| R2 | 里面取较小的那个 | 杀死 | 同 R1 |
| R3 | 字节数不按响应清零 | 杀死 | `…per_response…` |
| N1 | 去掉写响应的总时限 | 杀死 | `…a_trickling_reader_is_cut_at_the_response_deadline`、`…is_capped`、`…per_response…` |
| J4 | 写之前不重设超时 | 杀死 | `test_gw_d7_j4_…` |
| R5 | 每次写都从头起算 | **存活**（`test_mobile_gw_transport.py` 全部 42 条通过） | 和 18.4 的预计一致 |

共 10 个，杀死 9 个。R5 的说法以 18.4 为准：改完之后 `100-continue` 场景两边都是 200，剩下的区别只是响应头和响应体两次写之间的几十微秒。

### 19.3 回归

- 四个文件（`test_mobile_gateway.py` 全文件、transport、deploy、install_prep）：**167 passed，0 failed**（150 秒）。
- 和 406d6ac 逐条比：基线用 `-o addopts=""` 收集到 165 条，清单和 Judge 的 `ids_406d6ac.txt` 逐字节相同。消失的用例 0；基线里有、现在没通过 0；新增 2 条（`…is_capped`、`…starts_after_100_continue`），都通过。
- 改过的已有测试只有一条：`test_gw_d7_k9_k10_default_limits_are_pinned` 多钉一个 `response_max_s = 600`。

### 19.4 和 `v2/app-amounts` 1064f14 试合并

临时工作树里把 1064f14 合进 5d434c1：

- 冲突的文件只有 `quantmind/v2/mobile_gw/__main__.py`，冲突标记一组，在 `serve()` 开头；`mobile_gateway.md`、`app.py`、`test_mobile_gateway.py` 自动合并。
- Judge 的 `resolve_merge.py` 原样能用（`resolved`）：解决后没有冲突标记，建服务器的只有一行 `srv = Server((host, port), make_handler(gw))`，`transport.py` 不导入 `socket`。
- 六个文件：**228 passed，0 failed**（165 秒）。按文件：gateway 105、transport 42、deploy 15、install_prep 14、amounts 29、holdings 23。Judge 在 406d6ac 上是 226，多的 2 条就是本轮新加的。
- 跑完 `git merge --abort`，临时工作树状态为空，已删除。

### 19.5 P3-c

按 18.3 接受，没有改代码和测试。

### 19.6 没做到的地方

- R5 仍然存活（见 18.4、19.2）。
- 上限那条新测试在 406d6ac 上是在构造参数这一层失败的，行为上的区分靠变异 C1（见 19.1）。
- 600 秒上限和每秒 32 KiB 的最低速率都只在本机回环上测了逻辑，没有在真的慢速网络上测过。
- 回显盲区（关掉 0.5 秒以后又打开）按 P3-c 接受，没有补。
- 4.1a 的计划任务仍然没有实测（约束不允许建计划任务）。
