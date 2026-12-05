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
5. **马上离线备份 keystore**：不要把明文放云盘；按 D14 放两份 U 盘，另在单独的 crypt 远端放一份加密副本（口令不落盘，上传后做恢复演练），步骤见 `docs/v2/sensitive_crypt_backup.md` 第 12 节。keystore 丢了或者口令忘了，手机上已装的应用就只能卸载重装。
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

- **D7 起只走 Tailscale**：地址就是这台电脑（WSL）的 tailnet 地址 `100.76.31.31`。2026-11-15 已按这个地址生成（SAN 是 `IP:100.76.31.31`，见《装机记录》），构建用 `-PqmGwHost=100.76.31.31 -PqmGwPort=8791`；
- `-PqmGwHost` 只接受字母、数字、点、连字符，所以 IPv6 不行；
- 可以给多个，用逗号分开。下面例子里的 `qm-gw.lan,192.168.1.20` 是 D7 之前的写法；现在不用局域网地址（WSL 是 NAT 网络，局域网直连不可用），重新生成时写 `100.76.31.31`。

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
  - 网关自己带证书（`--tls-cert`、`--tls-key`），只开 TLS 1.3；TLS 1.3 不限制证书的密钥类型，P-256 在 Python、Android 上都能用。
  - 服务器私钥不加口令，因为网关启动时要直接读它；靠 600 权限和放在仓库外保护。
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
3. `server.crt`、`server.key` 留在原地，给网关用（见下一节）。不要放进任何仓库，也不要复制到手机上。手机上只有打包进 App 的 `ca.crt`。

**证书到期。** 服务器证书到期之前，要重新生成一整套，换到新目录里生成，再按 B1 到 B3 重新构建、装包，因为新的 CA 要打进 App。所以有效期宁可长一些。Android 对私有 CA 签的证书没有 398 天的上限，最长可以给 3650 天。

### 网关怎么用这张证书

**D7（2026-11-15）起只有一种方式：网关直连，自己终止 TLS 1.3，不经过 nginx。** 网关直接监听 tailnet 地址 `100.76.31.31:8791`，命令行带 `--tls-cert`、`--tls-key`。服务文件 `deploy/mobile/qmm-gateway.service` 里已经写好了这两个路径：

```
--host 100.76.31.31 --port 8791 --tls-cert /home/lenovo/.config/qmm/tls/server.crt --tls-key /home/lenovo/.config/qmm/tls/server.key
```

- `gateway.env` 里**不用**加证书路径，也**不用** `systemctl --user edit` 加覆盖（D7 之前的“方式二”要这样做，现在服务文件自己带了）。
- 证书或私钥换了位置，就要改服务文件的这一行；只换内容（重新签发，同名放回原处）不用改。
- 构建用 `-PqmGwHost=100.76.31.31 -PqmGwPort=8791`。
- 部署步骤见下面第 4 步（A4）。

**方式一（nginx 终止 TLS）不采用。** 那是 D7 之前的缺省做法：网关只听 `127.0.0.1:8791`，nginx 在前面终止 TLS、限速、查门禁头。仓库里从来没有 nginx 的配置。它原来负责的 7 条现在各自落在哪里，见 `docs/v2/mobile_gateway_d7.md` 第 5 节。

---

## 第 3 步（A3）：写下保管方案

写**一行**记录，放在你自己的密码管理器或纸上，**不进任何仓库，不贴进任何对话**。例如：

> keystore 在 D:\qm_keys\qmm-release.p12，离线备份在 U 盘甲和 U 盘乙，另有一份在单独的 crypt 远端 `qmkeys:keystore/<日期>`（恢复演练已通过）；CA 私钥按 D14 不备份，网关和手机走通后已 shred 销毁（SSD 上只能尽力而为）；keystore 口令和 keystore 那个 crypt 远端的两个口令，都记在不属于 Google 账号体系的密码管理器里，另有一份纸质；只有我能读。

（按 D14：CA 私钥不备份，到期或地址变了就重新生成 CA、重新构建 App、每台手机重装。keystore 的 crypt 备份步骤见 `docs/v2/sensitive_crypt_backup.md` 第 12 节。）

---

## 第 4 步（A4）：部署网关（D7：只走 Tailscale，网关直连 TLS）

**什么时候做**：Judge 通过、主控同意之后，由站长本人做。主控和任何代理都不启动、不 enable 网关，不改 Tailscale 管理台。每一步都写了回滚。设计依据见 `docs/v2/mobile_gateway_d7.md`。

### 4.1 先核对（只看，不改）

在 WSL 里：

```bash
systemctl is-active tailscaled                     # active
ip -4 addr show dev tailscale0                      # 有一行 inet 100.76.31.31/32
loginctl show-user "$USER" -p Linger                # Linger=yes：用户级服务不用登录也在跑
ls -l ~/.config/qmm/tls/server.crt ~/.config/qmm/tls/server.key     # server.key 是 -rw-------。只看权限，不要 cat
grep -n instanceIdleTimeout /mnt/c/Users/lenovo/.wslconfig            # instanceIdleTimeout=-1：WSL 不会空闲关闭
ss -ltn | grep -v -e '127\.0\.0\.' -e '\[::1\]'     # 列出所有不在回环地址上的监听，逐个确认都是自己知道的
```

`instanceIdleTimeout=-1` 只管“WSL 起来之后不空闲关闭”。**Windows 重启之后 WSL 不会自己起来**，网关和定时任务都要等有人打开一次 WSL。想让它登录后自己起来，可以做下面的 4.1a（可选）。

### 4.1a Windows 登录时自动启动 WSL（可选；站长 2026-11-16 暂不采用）

**状态：可选。站长 2026-11-16 决定暂不采用，这一节留着备用。** 不做这一步时：Windows 重启之后，要登录 Windows 并打开一次 WSL（任何一个 WSL 终端，或者在 PowerShell 里运行 `wsl -d Ubuntu --exec /bin/true`），网关和定时任务才会起来；在那之前手机连不上。

在 Windows 的“任务计划程序”里建一个**用户登录时**运行的任务（WSL 是按用户的，“系统启动时”触发不可靠）。在**普通的** PowerShell 窗口（不用管理员）里运行：

```powershell
$a = New-ScheduledTaskAction -Execute "$env:WINDIR\System32\wsl.exe" -Argument "-d Ubuntu --exec /bin/true"
$t = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 5)
Register-ScheduledTask -TaskName "QuantMind WSL at logon" -Action $a -Trigger $t -Settings $s
```

- **注册时报“拒绝访问”（Access is denied）**：改在**管理员** PowerShell（右键“以管理员身份运行”）里运行同样的四行，`-User $env:USERNAME` 保持不变：任务仍然是在你这个用户登录时、以你这个用户运行（WSL 是按用户的）。如果提权时输入的是另一个管理员账号，`$env:USERNAME` 会变成那个账号，这时把它换成自己的 Windows 用户名。这一步没有在本机实测过（Judge GW-D7 复核 R7 第 5 条）。
- 它只是在登录时把 WSL 拉起来（运行一次 `/bin/true` 就退出）。WSL 起来之后，因为 `instanceIdleTimeout=-1` 不会空闲关闭，用户级的 systemd（`Linger=yes`）会把网关、定时任务带起来。
- 也可以在图形界面里建：任务计划程序 → 创建任务 → 触发器“登录时”、指定自己的用户 → 操作“启动程序” `C:\Windows\System32\wsl.exe`，参数 `-d Ubuntu --exec /bin/true` → 条件里去掉“只有在计算机使用交流电源时才启动”。
- 验证：`Get-ScheduledTask -TaskName "QuantMind WSL at logon"` 能看到它；下次重启、登录之后，不打开任何 WSL 终端，在 PowerShell 里 `wsl -l -v` 应显示 Ubuntu 是 `Running`，过一两分钟 `wsl -d Ubuntu -e systemctl --user is-active qmm-gateway` 是 `active`（网关装好之后）。
- 回滚：`Unregister-ScheduledTask -TaskName "QuantMind WSL at logon" -Confirm:$false`。
- 只有登录了 Windows 才会起来：电脑重启后停在登录界面时，手机连不上。

### 4.2 Tailscale 访问规则：只放行手机到这台电脑的 8791

Tailscale 缺省让 tailnet 里的任何设备访问任何设备的任何端口。网关有设备签名，但这台电脑上以后可能还有别的服务监听在 tailnet 地址上（比如 8780），所以要在管理台把其余的全部关掉。

写法：**这台电脑打一个 tag（`tag:qm-gw`），手机用地址别名**。tag 跟着机器走，机器重装、地址变了规则仍然对；手机不打 tag（打了 tag 的设备会失去用户身份，Android 上也不方便）。

1. **查手机的 tailnet 地址**：浏览器登录 Tailscale 管理台 <https://login.tailscale.com/admin/machines>（“Machines”页），手机那一行的 `100.x.y.z`；手机上的 Tailscale App 里也能看到。
2. **打开策略文件**：管理台顶部的 **Access controls**（访问控制），地址 <https://login.tailscale.com/admin/acls/file>，选 JSON 编辑（“JSON editor”/“Edit file”）。
3. **先把原来的全文复制下来**，存成电脑上的一个文本文件（例如 `D:\qm_keys\tailscale_policy_before.hujson`）。回滚时原样贴回去。
4. **看原文件里有没有别的段**：`tagOwners`、`groups`、`nodeAttrs`、`autoApprovers`、出口节点或子网路由的放行等。**有就保留**，不要整份替换（整份替换会把它们一起删掉，tailnet 里其他设备之间的互访也会全部断掉）。只做两件事：
   - **删掉缺省的“全部放行”**：`acls` 里的 `{"action": "accept", "src": ["*"], "dst": ["*:*"]}`，或者新建的 tailnet 写在 `grants` 里的 `{"src": ["*"], "dst": ["*"], "ip": ["*"]}`；
   - **把下面这段的内容并进去**：`tagOwners` 里加一行，`hosts` 里加一行，`acls` 里加一条，`tests` 里加一条；原来没有的段就整段加上。原文件只有缺省内容时，可以直接整份换成下面这段。
   - 把 `100.x.y.z` 换成第 1 步查到的手机地址，`<站长的 Tailscale 登录邮箱>` 换成你登录 Tailscale 用的邮箱（只在你自己的管理台里，不要贴进任何对话），点 **Save**。

```jsonc
{
  // QuantMind 手机网关（D7）：只放行“手机 → 这台电脑的 8791（TCP）”。没有写的一律拒绝。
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
  // 保存时 Tailscale 会跑一遍下面的检查，不通过就不让保存
  "tests": [
    {"src": "qm-phone", "proto": "tcp", "accept": ["tag:qm-gw:8791"],
     "deny": ["tag:qm-gw:22", "tag:qm-gw:443", "tag:qm-gw:5432", "tag:qm-gw:8780", "tag:qm-gw:8799"]},
  ],
}
```

5. **给这台电脑打 tag**：Machines 页，这台电脑（WSL 里的 tailscaled 那一台）那一行右边的 “…” → **Edit ACL tags…** → 加上 `tag:qm-gw` → Save。要先保存上面的策略（`tagOwners` 里有这个 tag），这一步才选得到它。打了 tag 的机器缺省关闭密钥过期，与《装机记录》“电脑已关闭 key expiry”一致。

要点：

- 用的是 grants 写法的策略文件时，把 `acls` 那一条换成 `{"src": ["qm-phone"], "dst": ["tag:qm-gw"], "ip": ["tcp:8791"]}`，效果相同。
- 规则只按方向放行：电脑回给手机的应答自动允许，不用另写。
- 不要写成 `"src": ["<站长邮箱>"]`：那会放行站长名下的所有设备（包括笔记本），比只放手机宽。
- `ssh` 留空即关掉 Tailscale SSH。tailnet 里别的设备要访问这台电脑，另写一条明确的规则。
- 手机被移除再加入 tailnet 后地址可能变，要回来改 `qm-phone`。改之前手机连不上（失效方向是安全的一边）。
- 不想打 tag 的最简写法：`hosts` 里再加 `"qm-pc": "100.76.31.31"`，把上面所有 `tag:qm-gw` 换成 `qm-pc`，不要 `tagOwners`。
- 保存时如果提示 `tests` 的写法不对（管理台版本不同），把 `tests` 整段删掉再保存，用下面 4.3 的手工检查代替。

### 4.3 验证访问规则生效

1. **管理台预览**：Access controls 页的 **Preview rules**（预览）里选手机，只应看到 `tag:qm-gw:8791`（TCP）一条；选别的设备，看不到这台电脑的任何端口。
2. **手机上做反例**（最可靠，能证明“别的端口被挡”）：在 WSL 里临时开一个无害的监听，放在 tailnet 地址的另一个端口，目录是空的：
   ```bash
   d=$(mktemp -d); python3 -m http.server 8799 --bind 100.76.31.31 --directory "$d"
   ```
   手机连着 Tailscale（最好关掉 Wi-Fi 用流量），浏览器打开 `http://100.76.31.31:8799/`：
   - **应该一直转圈，最后超时**（包被规则丢掉了）。
   - 如果看到一个空的 “Directory listing” 页，说明规则没生效，回到 4.2 检查。
   - 想确认这个检查本身有效，可以在第 4.2 步保存规则**之前**先做一次：那时应该能看到空目录页。
   - 看完在 WSL 里按 Ctrl+C 停掉，再 `rmdir "$d"`。
3. **正例**要等网关起来之后（4.5 第 5 条）。

### 4.4 安装单元文件

```bash
cd ~/projects/qmv2-integration
bash deploy/mobile/install.sh             # 只打印：前置条件里应该有“server.crt 存在，当前用户能读”“server.key 存在，权限 600”（400 也行）
bash deploy/mobile/install.sh --apply     # 复制两个单元文件，daemon-reload。不启动任何东西
systemd-analyze --user verify ~/.config/systemd/user/qmm-gateway.service    # 可选：检查写法，应该什么都不输出（Judge 实测 rc=0、没有提示）
```

服务文件里的 `After=`/`Wants=tailscaled.service` 在用户单元里不起作用（用户的 systemd 看不到系统级的 tailscaled），写着是为以后改成系统单元准备的。真正保证顺序的是 `ExecStartPre`：每秒看一次 `tailscale0` 上有没有 `100.76.31.31`，最多等 120 秒；等不到这次启动算失败，10 秒后自动再来。

### 4.5 启动和自检

1. 启动：
   ```bash
   systemctl --user enable --now qmm-gateway.service
   journalctl --user -u qmm-gateway -n 20 --no-pager
   ```
   应该看到 `wait_tailnet：100.76.31.31 已在 tailscale0 上`，和一行 `{"listening": "100.76.31.31:8791", "tls": true}`。
2. 只监听了 tailnet 地址：
   ```bash
   ss -ltn | grep 8791                    # 只有 100.76.31.31:8791 一行；不能有 0.0.0.0:8791 或 *:8791
   ```
3. TLS 1.3，证书对：
   ```bash
   openssl s_client -connect 100.76.31.31:8791 -verify_ip 100.76.31.31 -CAfile ~/.config/qmm/tls/ca.crt -tls1_3 -verify_return_error -brief < /dev/null
   ```
   应该看到 `Protocol version: TLSv1.3` 和 `Verification: OK`。`ca.crt` 是公钥，可以用。
4. 请求能到网关（没有签名，应该是 401）：
   ```bash
   curl -sS --cacert ~/.config/qmm/tls/ca.crt https://100.76.31.31:8791/m/v1/sync/latest; echo
   ```
   回一行 JSON，里面有 `"code": "unauthenticated"`。
5. **一个不说话的连接不会挡住别人**（评审第 5 节第 6 条，可选）：
   ```bash
   (exec 3<>/dev/tcp/100.76.31.31/8791; sleep 15) &          # 连上就不动
   time curl -sS -m 5 --cacert ~/.config/qmm/tls/ca.crt https://100.76.31.31:8791/m/v1/sync/latest; echo
   ```
   curl 应该马上回 401，不是等满 5 秒。那个不动的连接 10 秒后被网关断开。
6. 手机：在自己的终端里 `pair` 生成配对码（输出不要贴进任何对话），App 配对、同步；App 的连通自检通过。手机浏览器打开 `https://100.76.31.31:8791/m/v1/sync/latest` 会提示证书不受信任（浏览器不认这张私有 CA），能看到这个提示就说明 8791 连得上。
7. 再做一次 4.3 第 2 条的反例，确认 8791 以外仍然连不上。

### 4.6 重启之后还在不在（建议上线当天做）

- 只重启网关：`systemctl --user restart qmm-gateway`，再做 4.5 第 4 条。
- 重启 tailscaled：`sudo systemctl restart tailscaled`，等 `tailscale status` 正常后再做 4.5 第 4 条。Judge 在私有网络命名空间里做过实验：删掉整个接口再建回、加回地址之后，同一个监听套接字照常收连接；但真实的 tailscaled 重启没有做过。如果连不上，执行 `systemctl --user restart qmm-gateway`，并告诉主控，把它写进上线手册。
- 整个 WSL 重启（`wsl --shutdown` 会停掉 WSL 里所有东西，包括定时任务，**只在没有任务在跑的时候做**）：重新打开 WSL 终端，一两分钟后 `systemctl --user status qmm-gateway` 应该是 active。

### 4.7 回滚

| 要撤的东西 | 怎么撤 |
|---|---|
| 网关 | `systemctl --user disable --now qmm-gateway.service` |
| 访问规则 | 把 4.2 第 3 步存下的原文整个贴回 Access controls，Save；Machines 页去掉这台电脑的 `tag:qm-gw` |
| 登录时启动 WSL 的任务 | `Unregister-ScheduledTask -TaskName "QuantMind WSL at logon" -Confirm:$false` |
| 单元文件 | 删掉 `~/.config/systemd/user/qmm-*.service`，`systemctl --user daemon-reload` |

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
| 手机提示“连不上” | 网络问题，不是证书问题：手机的 Tailscale 没开或没登录；访问规则里 `qm-phone` 的地址不对（4.2）；网关没起来（`journalctl --user -u qmm-gateway`）。WSL 是 NAT 网络，局域网地址本来就连不上，只能走 `100.76.31.31` |
| 网关起不来，报 `不是本机地址就必须带 TLS` | 服务文件的 `ExecStart` 少了 `--tls-cert` 或 `--tls-key`（D7 之前的“方式二”要靠覆盖加，现在服务文件自己带；有旧的覆盖要删掉：`systemctl --user revert qmm-gateway`） |
| 网关起不来，报 `这是局域网地址…加 --allow-lan` | `--host` 写成了局域网地址。D7 只用 `100.76.31.31` |
| 网关起不来，日志里是 `wait_tailnet：等了 120 秒，tailscale0 上还没有 100.76.31.31` | tailscaled 没起来或没登录：`systemctl status tailscaled`、`tailscale status`。好了之后网关 10 秒内自己再试 |
| `openssl s_client` 报 `alert protocol version` | 客户端只开了 TLS 1.2。网关只收 TLS 1.3 |

自己核对网关握手：只信任这张 CA，并且地址要在 SAN 里：

```bash
openssl s_client -connect 100.76.31.31:8791 -verify_ip 100.76.31.31 -CAfile ~/.config/qmm/tls/ca.crt -tls1_3 -verify_return_error -brief < /dev/null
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
