# 站长本人用的装机准备脚本（装机清单 A1、A2、A3）

2026-11-15。这个目录里的两个脚本**只能由站长本人运行**。它们生成的 keystore 口令、keystore、CA 私钥、服务器私钥，主控和任何代理都看不到，也不经手。脚本本身不读、不打印、不保存任何口令或私钥内容。

| 文件 | 在哪里跑 | 生成什么 | 对应清单 |
|---|---|---|---|
| `gen_keystore.ps1` | 构建 App 的那台 Windows（JDK 17） | 发布签名用的 keystore，和它的公钥证书 | A1、B3 |
| `gen_ca.sh` | 跑网关的 WSL（**只支持 WSL**：在 Git Bash、MSYS、Cygwin 里直接拒绝运行，因为那里私钥的权限由 Windows 决定，设不成 600） | 私有 CA，和网关的服务器证书 | A2、B2 |

所有产物都放在**任何 git 仓库之外**，两个脚本都会拒绝仓库里的路径，也不覆盖已有的文件。

---

## 第 1 步（A1）：生成发布 keystore

**在 Windows 上**，打开一个**普通的 PowerShell 控制台窗口**来运行：

- 不要用 PowerShell ISE，也不要在 VS Code 这类编辑器的内嵌终端里跑；
- 不要重定向输出：不加 `> log`、`| Tee-Object`、`| Out-File`；
- 不要开 `Start-Transcript`。

原因：输出被重定向时，Java 拿不到控制台，keytool 会改从标准输入读口令。这时你输入的口令会**显示在屏幕上**，transcript 也会把它记下来；而且导出公钥证书那一步会失败。

1. 建一个不在任何仓库里、不被云盘同步的目录，例如 `D:\qm_keys`。
2. 先只做检查，不生成：
   ```powershell
   powershell -ExecutionPolicy Bypass -File <仓库>\deploy\mobile\user\gen_keystore.ps1 -KeystorePath D:\qm_keys\qmm-release.p12 -CheckOnly
   ```
   应该看到“检查通过”，以及 `JDK 17`。
3. 正式生成（去掉 `-CheckOnly`）：
   ```powershell
   powershell -ExecutionPolicy Bypass -File <仓库>\deploy\mobile\user\gen_keystore.ps1 -KeystorePath D:\qm_keys\qmm-release.p12
   ```
   - keytool 会问两遍 keystore 口令。这是 PKCS12 格式，密钥口令就是这个口令，不会再单独问。
   - 导出公钥证书时，keytool 会再问一遍口令。
   - 口令只在 keytool 的提示里输入。不要写进任何文件，不截图，不贴进任何对话。
4. **记下**（写在 A3 的那行记录里）：
   - keystore 的位置：`D:\qm_keys\qmm-release.p12`；
   - 别名：`qmm`（构建的 `QM_KEY_ALIAS` 缺省就是它）；
   - 脚本最后打印的“签名证书的 SHA-256 指纹”。B3 要拿它比对；
   - 离线备份放在哪里。
5. **马上离线备份 keystore**，放 U 盘或加密盘，不要放云盘。keystore 丢了或者口令忘了，手机上已装的应用就只能卸载重装。
   - 按 D14，另外再在一个单独的 crypt 远端放一份，口令不落盘，上传后做恢复演练：步骤见 `docs/v2/sensitive_crypt_backup.md` 第 12 节。
6. 旁边多出的 `qmm-release.p12.cert.pem` 里只有公钥，可以留着，B3 比对时用得上。

构建时（B1），在**这一个**终端里设环境变量，构建完就关掉这个终端。口令不要写进 PowerShell 的配置文件：

```powershell
$env:QM_KEYSTORE = 'D:\qm_keys\qmm-release.p12'
$s = Read-Host -AsSecureString 'keystore 口令'
$env:QM_KEYSTORE_PASS = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($s))
Remove-Variable s
```

`Read-Host` 读到的内容不进命令历史。B5 要求**另开一个没有设这两个变量的终端**，验证构建会失败。

---

## 第 2 步（A2）：生成私有 CA 和网关证书

**先定主机名或 IP。** 手机访问网关用哪个地址，构建时的 `-PqmGwHost` 就填哪个，证书的 SAN 里也必须有它，三处要一致：

- 推荐用一个固定的局域网地址：在路由器上给电脑做 DHCP 保留，或者用一个局域网主机名；
- `-PqmGwHost` 只接受字母、数字、点、连字符，所以 IPv6 不行；
- 可以给多个，用逗号分开，例如 `qm-gw.lan,192.168.1.20`。

**在 WSL 里**运行（`<仓库>` 是任意一个检出，脚本只读不写仓库）。终端要是交互式的，不要重定向输出：

```bash
bash <仓库>/deploy/mobile/user/gen_ca.sh ~/.config/qmm/tls qm-gw.lan,192.168.1.20 825
```

- 参数依次是：
  1. 输出目录：必须在仓库外；目录里已有证书就拒绝，不覆盖；
  2. 主机名或 IP 列表；
  3. 服务器证书有效天数，缺省 825；
  4. 可选：CA 有效天数，缺省 3650。
- **CA 私钥加口令。** 口令由 openssl 自己在终端里问，一共问四次：生成 CA 私钥时两遍，CA 自签一遍，签发服务器证书时再一遍。脚本不接收、不打印、不保存这个口令。
  - CA 口令和 keystore 口令一样，**另外保管**：记在你自己的密码管理器或纸上，不写进任何文件、仓库、对话。
  - 这个口令只在这一次生成时用。按 D14，`ca.key` 不备份，走通后就销毁（见下面“生成之后马上做”第 2 步），以后不会再用它签发；到期或地址变了就整套重新生成。
- 中途任何一步失败，例如 CA 口令输错，这一次生成的文件会全部删掉，直接重新运行即可。
- 生成的四个文件：

| 文件 | 权限 | 是什么 |
|---|---|---|
| `ca.crt` | 644 | CA 证书（公钥），构建时 `-PqmGwCa=` 指向它 |
| `ca.key` | 600 | CA 私钥，**用口令加密**（`ENCRYPTED PRIVATE KEY`），只用来签这一次的服务器证书；按 D14 不备份，网关和手机走通后销毁 |
| `server.crt` | 644 | 网关服务器证书 |
| `server.key` | 600 | 网关服务器私钥，**不加口令** |

- 密钥类型：ECDSA P-256，签名 SHA-256。
  - 网关自己带证书（`--tls-cert`、`--tls-key`）和 nginx 都只开 TLS 1.3；TLS 1.3 不限制证书的密钥类型，P-256 在 Python、nginx、Android 上都能用。
  - 服务器私钥不加口令，因为网关和 nginx 启动时要直接读它；靠 600 权限和放在仓库外保护。
- 输出目录要放在 **WSL 自己的文件系统**里，例如 `~/.config/qmm/tls`。
  - 脚本在生成任何私钥之前，先在输出目录里放一个空的探测文件，试着设成 600。
  - 设不成（例如 `/mnt/c` 这类 Windows 盘）就停下，**一个私钥都不生成**，明文私钥不会落到 NTFS 上。

**记下**：脚本打印的“CA 证书的 SHA-256 指纹”，格式是 `sha256 Fingerprint=AB:CD:…`。这就是 A2 要记的值，B2 的三处都要等于它。

**生成之后马上做：**

1. 把 `ca.crt` 复制到构建用的 Windows 上，放在仓库外。它是公钥，可以复制：
   ```bash
   cp ~/.config/qmm/tls/ca.crt /mnt/d/qm_keys/qm_gw_ca.crt
   ```
   B1 用 `-PqmGwCa=D:\qm_keys\qm_gw_ca.crt`。
2. **`ca.key` 不备份，网关和手机都走通后销毁**（主控裁决补充 D14；`docs/v2/sensitive_crypt_backup.md` 第 12.1 节）。等网关装好 `server.crt`、`server.key`，用新的 `ca.crt` 构建的 App 装到手机上、能连上之后，执行 `shred -u ~/.config/qmm/tls/ca.key`。不要复制到 U 盘、云盘或任何别的地方。
   - `shred` 在 SSD 上擦不干净，在 WSL 的虚拟磁盘（vhdx 文件，底下也是 SSD）上同样擦不干净，删掉之后数据仍可能留在盘上，只能算尽力而为。
   - 这正是 CA 私钥要加口令的原因：就算没擦干净，没有口令也用不了。
   - 所以也不要让 `ca.key` 长期留在电脑上，走通了就销毁。
   - 之后服务器证书到期，或者主机名、IP 变了：重新跑 `gen_ca.sh` 生成一整套新的 CA → 用新的 `ca.crt` 按 B1–B3 重新构建 App → 每台手机重装 App（见下面“证书到期”）。
3. `server.crt`、`server.key` 留在原地，给 nginx 或网关用（见下一节）。不要放进任何仓库，也不要复制到手机上。手机上只有打包进 App 的 `ca.crt`。

**证书到期。** 服务器证书到期之前，要重新生成一整套，换到新目录里生成，再按 B1 到 B3 重新构建、装包，因为新的 CA 要打进 App。所以有效期宁可长一些。Android 对私有 CA 签的证书没有 398 天的上限，最长可以给 3650 天。

### 网关怎么用这张证书（属于 A4，主控按 Judge 通过的版本部署；这里写清楚路径）

**方式一：nginx 终止 TLS。** 这是 `deploy/mobile/README.md` 的默认方式，网关只听 `127.0.0.1:8791`。`gateway.env` 里不用加任何东西，证书写在 nginx 的 server 块里：

```nginx
listen 192.168.1.20:443 ssl;
ssl_certificate     /home/lenovo/.config/qmm/tls/server.crt;
ssl_certificate_key /home/lenovo/.config/qmm/tls/server.key;
ssl_protocols       TLSv1.3;
location /m/v1/ { proxy_pass http://127.0.0.1:8791; proxy_cache off; }
```

`docs/v2/mobile_gateway.md` 第 9.2 节的 7 条一条都不能少：`limit_req`、门禁头、关访问日志、不改写路径等。这里只写了证书的部分。

**方式二：局域网直连网关，不经过 nginx。** 网关自己带证书，只收 TLS 1.3。网关程序**不读**环境变量里的证书路径，只认命令行的 `--tls-cert`、`--tls-key`，所以要分两处写：

1. 在 `~/.config/qmm/gateway.env`（权限 600）里加三行：
   ```
   QM_MOBILE_GW_LISTEN=192.168.1.20
   QM_MOBILE_GW_TLS_CERT=/home/lenovo/.config/qmm/tls/server.crt
   QM_MOBILE_GW_TLS_KEY=/home/lenovo/.config/qmm/tls/server.key
   ```
2. 用 `systemctl --user edit qmm-gateway` 加一个覆盖，由 systemd 把这三个变量展开进命令行：
   ```ini
   [Service]
   ExecStart=
   ExecStart=/home/lenovo/miniforge3/envs/quantmind/bin/python -u -m quantmind.v2.mobile_gw serve --host ${QM_MOBILE_GW_LISTEN} --port 8791 --tls-cert ${QM_MOBILE_GW_TLS_CERT} --tls-key ${QM_MOBILE_GW_TLS_KEY} --production-ledger
   ```

这种方式下，构建要用 `-PqmGwPort=8791`。注意 WSL2 缺省是 NAT 网络，手机连不到 WSL 里的地址，要用 mirrored 网络模式或端口转发，这也属于 A4。

---

## 第 3 步（A3）：写下保管方案

写**一行**记录，放在你自己的密码管理器或纸上，**不进任何仓库，不贴进任何对话**。例如：

> keystore 在 D:\qm_keys\qmm-release.p12，离线备份在 U 盘甲和 U 盘乙，另有一份在单独的 crypt 远端 `qmkeys:keystore/<日期>`（恢复演练已通过）；CA 私钥按 D14 不备份，网关和手机走通后已 shred 销毁（SSD 上只能尽力而为）；keystore 口令和 keystore 那个 crypt 远端的两个口令，都记在不属于 Google 账号体系的密码管理器里，另有一份纸质；只有我能读。

（按 D14：CA 私钥不备份，到期或地址变了就重新生成 CA、重新构建 App、每台手机重装。keystore 的 crypt 备份步骤见 `docs/v2/sensitive_crypt_backup.md` 第 12 节。）

---

## 核对：B2 的三处指纹

三处必须完全一致，并且等于 A2 记下的值。比的时候只看冒号分隔的十六进制部分：`sha256 Fingerprint=` 和 `SHA256 Fingerprint=` 是 openssl 不同版本的写法，大小写不算差别。

1. **构建写出的文件**：这次 `clean` 之后构建写出的 `android/app/build/outputs/qm/gw_ca_sha256.txt`。第一行是指纹；第二行是 `host=主机:端口`，要和 B1 的 `-PqmGwHost`、`-PqmGwPort` 一致。
2. **包里那张证书**：发布包会改掉资源名，所以先查到实际路径，再算指纹。在 Git Bash 里：
   ```bash
   aapt2 dump resources <apk> | grep -A1 "raw/qm_gw_ca"
   unzip -p <apk> <上一步查到的路径> | openssl x509 -noout -fingerprint -sha256
   ```
3. **CA 证书本身**：
   ```bash
   openssl x509 -in /mnt/d/qm_keys/qm_gw_ca.crt -noout -fingerprint -sha256
   ```

B2 其余各项（网络安全配置里只有一个 domain、包里没有 `PRIVATE KEY`、权限只有四项等）照清单做。

**B3 的签名指纹**：`apksigner verify --print-certs <apk>` 打印的 `SHA-256 digest` 是小写、不带冒号的；A1 记下的指纹是大写、带冒号的。去掉冒号、统一大小写之后两者要相同。也可以直接比 `keytool -list -v -keystore D:\qm_keys\qmm-release.p12` 里的 `SHA256:` 一行，这时 keytool 会问口令。

---

## 常见错误

| 现象 | 原因和处理 |
|---|---|
| `gen_keystore.ps1：这个位置在 git 仓库里` | 换到仓库外的目录。往上任何一级有 `.git` 都算 |
| `已经存在。不覆盖` | 两个脚本都不覆盖已有文件。keystore：确认旧的已经按第 1 步备份好（两份 U 盘，另有单独的 crypt 远端一份，见 `docs/v2/sensitive_crypt_backup.md` 第 12 节），再自己挪走；CA（`gen_ca.sh`）：旧的 `ca.key` 按 D14 不备份，用 `shred -u` 销毁，其余旧文件挪走。也可以换一个新目录、新文件名 |
| 运行 ps1 时报“禁止运行脚本” | 用 `powershell -ExecutionPolicy Bypass -File …` 运行，不要改系统的执行策略 |
| `找不到 keytool` 或 `JDK 版本是 11` | 装 JDK 17，设 `JAVA_HOME`，或者加 `-JavaHome "C:\Program Files\Java\jdk-17"` |
| 构建报 `keystore 里没有别名 qmm 的密钥` | 生成时改过 `-Alias`。构建时要设同样的 `QM_KEY_ALIAS` |
| 构建报 `给的是私钥，不是证书` | `-PqmGwCa` 指向了 `ca.key`，应该指向 `ca.crt` |
| `gen_ca.sh：…设不成 600（探测文件是 777）…没有生成任何私钥` | 输出目录在 `/mnt/c` 这类 Windows 盘上。换到 WSL 自己的目录 |
| `gen_ca.sh：只支持在 WSL 里运行` | 在 Git Bash、MSYS 或 Cygwin 里运行了。打开 WSL 再运行 |
| `CA 自签失败` 或 `签发服务器证书失败（CA 口令不对？）` | CA 口令输错了。这一次生成的文件已全部删掉，重新运行即可 |
| keytool 问口令时，输入的字符显示在屏幕上；或者导出公钥证书失败 | 输出被重定向了，或者在 ISE、编辑器终端、transcript 里运行。关掉这个窗口，在普通 PowerShell 控制台里重跑；如果口令已经显示过，换一个口令重新生成 |
| `只收 IPv4 地址和主机名` | SAN 不收通配符（`*.lan`）、IPv6、下划线 |
| 手机提示“证书没有通过校验” | 手机用的地址不在 SAN 里；或者 App 是用另一张 CA 构建的；或者网关用的不是这次生成的 `server.crt`。先比对 B2 的指纹，再看 `openssl x509 -in server.crt -noout -ext subjectAltName` |
| 手机提示“连不上” | 网络问题，不是证书问题：地址、端口、防火墙不对，或者 WSL2 的 NAT 挡住了（见方式二） |
| 网关起不来，报 `监听局域网地址必须带 TLS` | 方式二少了 `--tls-cert` 或 `--tls-key`。检查 systemd 覆盖里的变量名，和 `gateway.env` 里的三行是否对得上 |
| `openssl s_client` 报 `alert protocol version` | 客户端只开了 TLS 1.2。网关和 nginx 都只收 TLS 1.3 |

自己核对网关握手：只信任这张 CA，并且主机名要对：

```bash
openssl s_client -connect 192.168.1.20:443 -servername qm-gw.lan -verify_hostname qm-gw.lan -CAfile ~/.config/qmm/tls/ca.crt -tls1_3 -verify_return_error -brief < /dev/null
```

应该看到 `Protocol version: TLSv1.3` 和 `Verification: OK`。

---

## 测试

`tests/v2/test_install_prep.py`：

- 在仓库外的临时目录里真的跑一遍 `gen_ca.sh`，测试结束删掉临时产物；
- CA 口令由测试开的伪终端在 openssl 提示时输入（脚本拿不到口令），口令不出现在输出里，问了四次，`ca.key` 加密、没有口令打不开；
- 生成的证书由网关自己的 `serve()` 加载；
- 只信任这张 CA 的 Python ssl 和 `openssl s_client` 都能完成 TLS 1.3 握手，网关回 401（请求没有签名）；
- SAN 不匹配、换一张 CA、用系统根证书、只开 TLS 1.2，都握不上；
- CA 口令输错时，这一次生成的文件全部删掉，原来就有的文件不动；
- 探测文件设不成 600 时一个私钥都不生成；私钥本身设不成 600 时刚生成的私钥删掉；真的写到 `/mnt/c` 时没有任何 `.key` 落盘；
- Git Bash、MSYS（`uname`、`MSYSTEM`）下拒绝运行；
- 拒绝仓库路径、不覆盖已有文件、拒绝不合法的主机名和天数；
- `gen_keystore.ps1` 只做静态检查：拒绝仓库路径的检查在调用 keytool 之前；脚本里没有任何口令变量，也不读口令、不传口令；生成之后用 `icacls` 收紧 keystore 的权限。
