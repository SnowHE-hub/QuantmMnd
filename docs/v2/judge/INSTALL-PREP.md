> 代录说明：本文是独立 Judge（装机脚本）报告原文的副本（含复核一节），由主控从 ~/c3_scratch/J_INSTALLPREP.md 复制入库。

**总判定：有条件通过，没有阻断项。** 条件只有一条（S1）：在 Git Bash 下运行 `gen_ca.sh` 时，私钥实际沿用了目录继承下来的 Windows 权限，但脚本照样打印“（600）”，也不给任何提示。修好之前，README 应当只写 WSL 这一种跑法。别的都核对通过：口令和私钥不进日志，不进命令历史，也不进仓库；B2 三处指纹和 B3 签名指纹在一次真实的发布构建里全部对上。

# 装机准备脚本（v2/install-prep，12bb5b4）：独立 Judge 验收（2026-11-15）

**基本情况**
- 被验对象：`deploy/mobile/user/` 下的 `gen_keystore.ps1`、`gen_ca.sh`、`README.md`，以及 `tests/v2/test_install_prep.py`。分支从 `9207263` 开出，提交依次是 `7232956`、`c1ad83d`、`12bb5b4`。
- 我的 worktree：`~/c3_scratch/judge_installprep/wt/head` 和 `wt/mut`，都在 `12bb5b4`。验完都干净。
- 时间：悉尼 2026-11-15（周日）12:36–13:10 AEDT。发布构建也在这段时间里做，避开了 00:30–05:00。

**我生成过的测试私钥，已全部删除。**
- WSL 里的 `tmp/ca1/tls/{ca.key, server.key}`、写到 `/mnt/c` 那次的探测目录，都已删除。
- Windows 草稿目录里，Git Bash 生成的一套 CA，一次性 keystore `t.p12` 和它的口令文件，克隆出来的客户端工程连同构建产物（含用测试 key 签名的 APK），都已删除。
- 变异探针用的临时目录 `/tmp/jb_ip_probe.*` 跑完就删了。
- 删完复查：上面这些位置、`/tmp`、我自己的目录里，都没有剩下的 `*.key`、`*.p12`，也没有含 `PRIVATE KEY` 的文件（我自己的脚本里只有这个字符串用作 grep 的匹配模式）。
- 说明：这些都是普通的 `rm`，NTFS 上不是安全擦除。不过它们都是一次性的测试材料。

---

## 1. 安全（第 1 点）[已核实]

### `gen_ca.sh`

**私钥一生成就是 600。** 我做了一个 `openssl` 的垫片：每当 `genpkey` 写完一个私钥，就立刻记下它的权限。这一刻还在脚本自己执行 `chmod` 之前。调用方的 umask 设成 022 时，`ca.key` 和 `server.key` 一生成就都是 **600**，输出目录是 700。

另外，变异 I01 把脚本里的 `umask 077` 去掉之后，私钥一生成仍然是 600：OpenSSL 3 写私钥时本身就用 0600。所以 umask 这一层是双保险。

**拒绝情形，都返回 rc 2，而且没有建出任何目录：**
- 写进仓库路径；
- 输出路径是指向仓库的符号链接；
- 目录里已经有产物（不覆盖）；
- 通配符、IPv6、`300.1.1.1`、重复的主机名、带 `;rm -rf` 的注入串。

**写到 `/mnt/c` 时**：报“权限设不成 600”，退出码 2，刚生成的两个私钥已删掉。

**私钥内容不出现在任何输出里**：标准输出和标准错误中都没有私钥内容，只有指纹、SAN 和到期日。

**中间文件**：`.gen.*` 里放的是 CSR 和几个配置文件，都没有私钥，退出时由 trap 删掉。

**证书参数**：
- CA：ECDSA P-256、ecdsa-with-SHA256、`CA:TRUE, pathlen:0`（critical），用途是 keyCertSign 和 cRLSign；
- 服务器证书：`CA:FALSE`、digitalSignature、serverAuth，SAN 是 `DNS:qm-gw.lan, IP:192.168.1.20`；
- 证书链能验过；两个证书文件里都没有 `PRIVATE KEY`。

**条件 S1：Git Bash 下的权限。** README 说“Git Bash 也能跑”。我在 Git Bash（OpenSSL 3.2.4）下实测：

- Git Bash 挂载 NTFS 时用的是 `noacl`。在脚本自己的进程里，`chmod 600` 之后 `stat` 显示 **600**，所以 `check_600` 认为没问题。Windows 分支里提示用 `icacls` 的那几行永远走不到。
- 脚本最后照样打印“ca.key CA 私钥（600）”。
- 但在进程外看，文件是 644，NTFS 上的实际权限是**沿用目录继承下来的**。我在草稿目录里看到 `CodexSandboxUsers` 等 6 个组对 `ca.key` 有修改权限。放在 `D:\` 这类数据盘上，通常是“已认证用户”能修改。

修法二选一：
- 在 Windows 上一律对私钥执行 `icacls … /inheritance:r /grant:r %USERNAME%:F`，再用 `icacls` 读回来核对；
- 或者 README 只写 WSL 这一种跑法，Git Bash 下直接拒绝运行。

这条挡的是**站长在 Windows 上用 Git Bash 生成 A2 证书**。README 推荐的 WSL 写法不受影响。

**观察项（不作为条件）：**
1. 写到 `/mnt/c` 时，私钥已经以明文写到了 NTFS 上，然后才被删掉。在普通 NTFS 上删除不是安全擦除。建议先在输出目录里用一个空的探测文件试 `chmod 600`，确认能设成功再生成密钥。
2. `ca.key` 不加口令。它只在重新签发服务器证书时才用，README 要求离线备份后用 `shred -u` 删掉。但在 WSL 的 ext4（vhdx 文件，底下是 SSD）上，`shred` 擦不干净。建议二选一：生成时就给 CA 私钥加口令（`openssl pkey -aes256`）；或者在 README 里注明“`shred` 只是尽力而为，从一开始就别让 ca.key 长期留在电脑上”。

### `gen_keystore.ps1`（PowerShell 5.1、JDK 17）

**口令不经过脚本。** 调用 `keytool` 时直接用 `&`，输出不赋值、不经过管道，命令行上没有 `-storepass`、`-keypass`，脚本里也没有 `Read-Host`。

**我把它的输出和输入都重定向之后实测**（标准输入从文件喂一次性口令，标准输出写进日志）：
- 日志里**没有口令**，只有 keytool 的提示语。
- 但第一次 keytool 调用把管道里的输入一口气全读走了，第二次（导出公钥证书）只读到空口令。keytool 于是打出“密钥库完整性未验证”的警告，又报“别名 qmm 没有证书”，最后**留下一个 0 字节的 `t.p12.cert.pem`**。这时脚本按设计报错，并提示之后可以用 `keytool -list` 查指纹。在真实的交互控制台里不会出现这种情况。

另外几点：
- `-CheckOnly` 正常；上级目录不存在、路径在仓库里（`D:\qm_mobile`）都会被拒绝。
- `icacls` 收紧之后只剩 `DESKTOP-…\lenovo:(F)`。
- 我用脚本自己的算法给导出的证书算指纹，结果与 `keytool -list -v` 的 SHA256 相同。

**建议补进 README（观察项）：**
- 在普通的 PowerShell 控制台窗口里直接运行，不要用 ISE，不要 `| Tee-Object`、`> log`，也不要开 `Start-Transcript`。标准输出被重定向时，Java 拿不到控制台，keytool 会改从标准输入读口令，输入的字符会显示在屏幕上；
- 导出这一步失败时，先把 0 字节的 `.cert.pem` 删掉。
- 云盘目录现在只给警告、不拒绝，而且只认 OneDrive、Dropbox、Google Drive、iCloud 这四个名字。keystore 本身有口令保护，所以只警告可以接受。

**README 里构建前设口令的那段：**
- `PtrToStringBSTR` 之后没有调用 `ZeroFreeBSTR`，属于小事。
- 口令放进环境变量之后，会被 gradle 及其子进程继承。客户端的 `gradle.properties` 已经设了 `org.gradle.daemon=false`；我构建完之后查过，没有残留的 java、gradle 或 kotlin 守护进程。可以接受。

---

## 2. 与客户端构建、网关对齐，一次真实的发布构建（第 2 点）[已核实]

步骤：
1. 用 `gen_ca.sh`（WSL）生成一套 CA，主机是 `qm-gw.lan,192.168.1.20`；
2. 用 `gen_keystore.ps1` 生成一次性 keystore；
3. 从 `D:\qm_mobile` 本地克隆一份到草稿目录（`2c1fa47`），复制 node_modules，再跑 `npm run build` 和 `npx cap sync android`；
4. 发布构建：
   ```
   gradlew :app:assembleClientRelease -PqmGwHost=192.168.1.20 -PqmGwPort=443 -PqmGwCa=<ca.crt> --no-daemon
   ```
   环境变量 `QM_KEYSTORE`、`QM_KEYSTORE_PASS` 只在这个进程里设，构建完删掉。结果 **BUILD SUCCESSFUL**。

**B2 的三处指纹完全一致**，都是 `45:8F:E2:B7:7A:A0:07:A9:56:2A:74:A2:13:CA:F6:15:80:23:46:90:27:98:5C:EA:3C:E2:35:30:7E:B5:F1:1C`：

| 位置 | 内容 |
|---|---|
| ① `build/outputs/qm/gw_ca_sha256.txt` | 第一行是这个指纹，第二行是 `host=192.168.1.20:443` |
| ② 包里那张证书 | 按 README 的写法用 `aapt2 dump resources` 查到实际路径是 `res/vk.pem`，再用 `unzip -p … \| openssl x509 -fingerprint -sha256` 算出 |
| ③ `ca.crt` 本身 | `openssl x509 -fingerprint -sha256` |

包里那张证书中没有 `PRIVATE KEY`。

**B3**：`apksigner verify --print-certs` 显示 `CN=QuantMind Mobile, O=Personal`，SHA-256 是 `ce46d5df…5aabf9`。它与 keystore 的指纹 `CE:46:D5:DF:…:AB:F9` 去掉冒号、统一大小写之后相同。

**网关**：README 方式二里的 `serve --host --port --tls-cert --tls-key --production-ledger` 与 `mobile_gw/__main__.py` 的参数一致。单元文件里有 `EnvironmentFile=%h/.config/qmm/gateway.env`，所以 `${…}` 能在启动时展开。TLS 最低版本是 1.3。开发者的 5 个测试我在 WSL 跑过，全部通过：`serve()` 能加载证书；只信这张 CA 时能完成 TLS 1.3 握手；SAN 不对、CA 不对、只开 TLS 1.2 时都握不上。跑完 `/tmp`、`/dev/shm` 和 worktree 里都没有留下私钥文件。

**两份文档不一致（观察项）**：客户端 `mobile/README.md` 的“发布构建”一节举的例子是 `keytool … qmm-release.jks -keyalg EC -groupname secp256r1`，而装机脚本生成的是 RSA 4096 的 `.p12`。两种都能用，但建议客户端那边改成指向 `gen_keystore.ps1`，免得站长照着两份文档各做一次。

**多主机**：`gen_ca.sh` 的 SAN 可以写多个主机，但构建只认一个 `-PqmGwHost`。README 已经写明三处要一致，没有问题。

---

## 3. 一次性测试私钥有没有进提交（第 3 点）[已核实]

- `git log -p 9207263..12bb5b4` 里**没有任何私钥内容**：没有 `BEGIN … PRIVATE KEY`，也没有新增 `.key`、`.p12`、`.jks`、`.pem` 文件。三个提交改动的只有这 4 个文件。
- 分支的 reflog 只有这 3 个提交，没有 amend，也没有回退。
- `git fsck --unreachable` 找到的不可达 blob 里，没有内容像私钥的。
- 开发者的工作树 `qmv2-app-be`（在 `12bb5b4`）和 `qmv2-integration` 里，没有任何 `*.key`、`*.p12`、`*.pem`，也没有含 `PRIVATE KEY` 的文件。`/tmp` 里也没有残留的 `qm_genca_test_*`。

---

## 4. README（第 4 点）

步骤按 A1 → A2 → A3 → B2/B3 的顺序写，准确，可以照做。我实际照着走了 A2、B2、B3，命令都能用：`aapt2 dump resources`、`openssl x509 -fingerprint`，以及 `apksigner` 输出“小写、不带冒号”这一说明都对。方式二的 systemd 覆盖写法也对。

需要改的地方：
1. **（条件 S1）**“Git Bash 也能跑”这句要删掉，或者改成“Git Bash 下的私钥权限要自己用 icacls 收紧并核对”。
2. 补一句：在普通的 PowerShell 控制台里运行脚本，不要重定向输出，不要用 ISE。
3. `shred -u` 在 SSD 和 vhdx 上不保证擦干净，可以写明，或者改成给 CA 私钥加口令（见第 1 节观察项 2）。
4. 客户端 `mobile/README.md` 里的 keystore 例子与本 README 对齐（见第 2 节）。

---

## 5. 变异（第 5 点）

我做了 12 个（`jmut.py`），都在 `wt/mut` 里改，跑开发者的测试文件，然后用 `git checkout` 复原。

**开发者测试抓住 9 个：**
- 去掉仓库检查；
- CA 去掉 `pathlen:0`；
- 去掉 serverAuth；
- 接受通配符；
- 覆盖已有文件；
- 目录改成 755；
- ps1 在命令行上传 `-storepass`；
- ps1 去掉仓库检查；
- 服务器私钥改成 RSA 1024。

**存活 3 个：**

| # | 变异 | 判断 |
|---|---|---|
| I01 | 去掉 `umask 077` | 我的“生成那一刻的权限”探针显示，私钥仍然一生成就是 600（OpenSSL 3 自己就用 0600），所以是等价变异 |
| I06 | 写到 `/mnt/c` 失败时不删私钥 | 测试缺口：这条路径没有测试 |
| I11 | ps1 去掉 `icacls` 这一步 | 测试缺口：静态检查没有查它 |

建议补两条测试：一条模拟“权限设不成 600”的文件系统，另一条在静态检查里要求出现 `icacls … /inheritance:r`。

---

## 6. 规矩

- 没有碰 personal 目录，没有改任何仓库（`D:\qm_mobile` 我只读，克隆是在草稿目录里做的，验完 `git status` 是干净的），没有 push。
- 只写了这几处：`~/c3_scratch/judge_installprep/`（脚本，以及已经删掉的临时产物）、我自己的两个 worktree、这份报告、Windows 草稿目录（已清空），以及 `judge_priv2/` 里的一个启动脚本 `ips01.sh`。
- 生成过的测试私钥、keystore、口令文件、用测试 key 签名的 APK，全部已删除（见开头）。

---

## 复核（2026-11-15 12:57–13:30 AEDT，v2/install-prep 347797b）

**复核结论：通过。条件 S1 已关闭，没有新的阻断项。**

- 本轮验的是 `12bb5b4` 之后新增的两个提交：`94971a4`、`347797b`。
- 用的 worktree：`~/c3_scratch/judge_installprep/wt/r2`、`wt/mut2`，都在 `347797b`，验完都干净。
- 开发者测试：11 条，全部通过。
- 剩下两个变异没被抓住，都只是测试缺口，不挡合入（见下文第 5 点）。

### 1. ca.key 在任何时刻都不以明文落盘；签发时口令只经过终端 [已核实]

**怎么验的。** 我写了一个伪终端驱动脚本 `ptyrun.py`，只在 openssl 提示要口令时，从伪终端把口令送进去。脚本运行期间，每隔 5 毫秒扫一遍输出目录，记下“哪个文件出现过 `BEGIN PRIVATE KEY` 或 `BEGIN EC PRIVATE KEY` 开头”。

**正常流程：**
- 问了 4 次口令（生成 CA 私钥 2 次，CA 自签 1 次，签发服务器证书 1 次），退出码 0。
- `ca.key` 的开头是 `-----BEGIN ENCRYPTED PRIVATE KEY-----`；`server.key` 是不加密的 `-----BEGIN PRIVATE KEY-----`，这是设计如此。
- 两把私钥都是 600，目录是 700。
- 运行全程，扫描只见过 `server.key` 一个明文私钥文件；`ca.key` 从未以明文出现过。`openssl genpkey -aes256` 是在内存里加密之后才写文件，`req -x509` 和 `x509 -req -CAkey` 都在内存里解密，不落盘。

**命令行上没有口令。** 脚本里没有 `-pass`、`-passin`、`-passout`。口令都是 openssl 通过终端来问的，所以不会出现在任何命令行上。

**测不到的部分。** 5 毫秒一次的扫描测不出“写入后不到 5 毫秒又被覆盖”这种极短的时间窗。这一点我是按 OpenSSL 的实现来判断的：`genpkey -aes256` 只调用一次编码器，写出的直接就是加密后的结果。

### 2. gen_keystore.ps1 的重定向拦截 [已核实，没有生成正式 keystore]

**怎么测的。** 做了一个 sentinel 副本：拦截检查和它之前的代码都和原脚本一字不差，只把调用 keytool 的那一行换成“写一个标记文件，然后退出”。在 PowerShell 5.1 里用 `Start-Process` 起新的控制台窗口去跑。

| 情形 | 结果 |
|---|---|
| 新开一个控制台窗口，什么都不重定向 | **放行**：标记文件里记的是 `host=ConsoleHost in=False out=False err=False` |
| 只重定向标准输入 | 退出码 2，拒绝 |
| 只重定向标准输出 | 退出码 2，拒绝 |
| 只重定向标准错误 | 退出码 2，拒绝 |
| 从输出本来就被重定向的会话里直接运行 | 退出码 2，拒绝 |
| 输出重定向，但加了 `-CheckOnly` | 照常通过 |

**普通控制台不会被误拦。** 每一种情形都没有生成 keystore。

### 3. 用 Git Bash 运行 gen_ca.sh 会被拒绝 [已核实]

- 在 Git Bash 里运行：退出码 2，提示“只支持在 WSL 里运行（这里是 MINGW64_NT-10.0-26200）”，没有建任何目录。
- 去掉 `MSYSTEM` 之后再运行，被 `uname` 那一条拦下，同样退出码 2。
- 在 WSL 里手动设 `MSYSTEM=MINGW64`：退出码 2，也拒绝。

### 4. 清理逻辑 [已核实]

所有失败或中断的情形，跑完之后**磁盘上一个文件都没有留下**，这次运行新建的输出目录也删掉了：

| 情形 | 退出码 |
|---|---|
| 生成私钥时两次输入的口令不一致 | 1 |
| CA 自签时口令输错 | 2 |
| 签发服务器证书时口令输错（这时明文的 `server.key` 已经在盘上，随后被删掉） | 2 |
| 在第 1、3、4 次提示时，对整个进程组发**真的 SIGINT** | 1 / 2 / 2 |
| 在第 1、3、4 次提示时，对整个进程组发 **SIGTERM** | 都是 -15 |
| 往伪终端里送 Ctrl-C 字符 | 1 / 2 / 2 |

另外两种情形：
- **输出目录原本就存在、里面有别的文件时**，口令输错之后，原有文件 `keepme` 和目录都保留，只删掉这次生成的东西。
- **写到 `/mnt/c` 时**：探测文件的权限是 777，退出码 2，提示“没有生成任何私钥”，`.key` 一个字节都没写。

**知情项。**
1. 断电或 SIGKILL 这类没法清理的中断，可能留下已加密的 `ca.key`；如果发生在第 4 次提示之后，还可能留下明文的 `server.key`。这是固有限制。重跑时脚本会提示“已存在”，需要站长手动删除。
2. 输出路径的上级目录如果也是这次新建的，失败后会留成空目录，不影响安全。

### 5. 变异（我自己的 11 个，`jmut2.py`）

**测试抓住 9 个：**
- 去掉 `MSYSTEM` 检查；
- 去掉 `uname` 检查；
- CA 私钥不加密；
- 去掉权限探测；
- 清理时不删 `server.key`；
- 清理时把原有目录也删了；
- 清理逻辑根本不执行；
- ps1 不看标准输入是否重定向；
- ps1 不看宿主名。

**存活 2 个：**

| # | 变异 | 判断 |
|---|---|---|
| K04 | 去掉“ca.key 必须是 ENCRYPTED”这条自检 | 只要 `-aes256` 在，这条自检就是第二道保险，可以接受 |
| K11 | ps1 检测到重定向后只打印警告、不停止 | **测试缺口**：静态检查只看了条件写得对不对，没看命中之后是否 `Stop-WithError`。建议补一条断言 |

### 6. 残留检查 [已核实]

- `/tmp`、`/dev/shm`、两个仓库检出（`qmv2-app-be`、`qmv2-integration`）、我自己的目录：都没有 `*.key`、`*.p12`、`qm_genca*`，也没有任何文件里含 `PRIVATE KEY`。
- **开发者说的那 3 个 `/tmp` 目录已经不存在。**
- 我在 `/mnt/c/Windows/Temp` 下建的探测目录已经删除。这个目录对普通用户不可列出，所以开发者在那里跑过的那一次是否留下东西，我只能确认我自己的路径，没法查他的。
- 分支历史（`git log -p 9207263..347797b`）里，只有测试和脚本把 `BEGIN ENCRYPTED PRIVATE KEY` 当字符串用，没有任何私钥内容。reflog 里只有这 5 个提交。

### 7. 用新版脚本再完整走一遍 A1、A2、构建、B2、B3 [已核实]

- **A2**：用新版 `gen_ca.sh`（WSL，伪终端送口令）生成。CA 指纹是 `C2:C5:07:FC:…:65:C0`。
- **A1**：新版 `gen_keystore.ps1` 会拒绝我这种非交互的会话，而它生成 keystore 的那几行从第一轮以来一行没改。所以这次我直接用和脚本完全相同的 keytool 参数生成一次性 keystore：PKCS12、RSA 4096、SHA256withRSA、别名 qmm、10000 天，口令放在本进程的环境变量里，用 `-storepass:env` 传。权限用 `icacls` 收紧，指纹按脚本的算法计算。指纹是 `37:64:BC:66:…:A0:43`。
- **构建**：在草稿目录里重新克隆客户端（`2c1fa47`），执行 `assembleClientRelease -PqmGwHost=192.168.1.20 -PqmGwPort=443 -PqmGwCa=<新的 ca.crt> --no-daemon`，**BUILD SUCCESSFUL**。
- **B2 的三处指纹**都是 `C2:C5:07:FC:E7:63:DA:63:3B:AA:70:55:38:20:B6:EE:F4:DA:FB:B5:70:6D:B2:69:78:D0:E6:99:E9:38:65:C0`：
  1. `gw_ca_sha256.txt`，第二行是 `host=192.168.1.20:443`；
  2. APK 里的 `res/vk.pem`；
  3. `ca.crt` 本身。
- **B3**：apksigner 显示的签名证书摘要是 `3764bc66…c680a043`，和 A1 的指纹相同。
- **结论**：这次改动没有破坏 A1 到 B3 的任何一步。

### 7a. 测试私钥已全部删除

本轮生成的这些都已删除：
- WSL：`tmp/r2`（含加密的 `ca.key`、`server.key`、口令文件）、`tmp/r3`；
- Windows 草稿目录：一次性 keystore `jb_ks`、`jb_ks2`，两份客户端克隆（含用测试 key 签名的 APK），sentinel 副本。

删除之后复查过：WSL 的 `tmp`、`/tmp`、`/dev/shm`，以及 Windows 草稿目录里，都没有 `*.key`、`*.p12`、`*.apk`、口令文件，也没有含 `PRIVATE KEY` 的文件。`D:\qm_mobile` 的 `git status` 是干净的。删除用的是普通 `rm`，不是安全擦除；这些都是一次性的测试材料。

### 8. README 复核

改动都对：
- 只支持 WSL；
- 必须在普通控制台里运行，列出了 ISE、编辑器终端、重定向、Start-Transcript 这几种不能用的情况；
- CA 口令要另外保管，一共问四次；
- 说明了 `shred` 在 SSD 和 vhdx 上擦不干净；
- 写了“先探测再生成”；
- 常见错误表补了新的提示。

有一处可以写得更准：README 说开着 Start-Transcript 时“transcript 也会把它（口令）记下来”。实际只有在输出被重定向、keytool 改从标准输入读口令的情况下才会这样；在普通控制台里，keytool 不回显口令，transcript 也记不到。这样写偏保守，不影响站长照着做。
