# 敏感数据加密备份到 Google Drive（D8）

2026-11-15。依据：主控裁决补充 20261115 的 D8。脚本是 `scripts/v2/backup_sensitive_crypt.sh`，**没有装进 crontab**，由站长本人装（第 5 节）。

D8 把备份分成三档。本脚本只管第二档：

| 类别 | 去向 | 形式 |
|---|---|---|
| 决策账本（chain/head/status/replay） | Drive，明文 | `scripts/v2/backup_ledger_drive.sh`，不在这里 |
| **盐、用户链、个人映射、持仓库** | **Drive，经 rclone crypt 远端** | **加密；crypt 口令由用户本人创建并离线保存，agent 不接触** |
| App 签名 keystore、私有 CA 私钥 | 只放离线 U 盘（两份） | 不上云，不在这里 |

D8 改变了早先的一条取舍：增补 W 的 W7 和 W9 第 5 条曾经写“盐和个人映射不进备份”。现在按 D8，它们加密后进备份。

## 0. 预登记（先于代码提交）

这一节在写代码之前提交，后面的代码和测试按它来做；做的时候要是改了设计，就在第 8 节写明改了什么、为什么改。

### 0.1 边界

- **路径全部由参数或配置文件给出**，脚本里不写死四类数据的任何缺省路径。没配置的类别不备份，日志写“没配置”；配置了但不存在，退出码 2，什么都不做。至少要配置一类。
- **开发和测试都不打开、不列出、不创建 `~/.local/share/quantmind/personal/`**。测试一律用合成的临时目录，`HOME` 也指到临时目录。真实运行由站长的 crontab 执行。
- **口令**：crypt 远端和它的两个口令由站长本人用 `rclone config` 创建。脚本不生成、不读取、不打印口令，不读 rclone.conf，也不调用 `rclone config` 的任何子命令。
  - 判断远端在不在，只用 `rclone listremotes --long`。这条命令只输出远端的名字、类型和描述，不输出口令。
  - 远端不存在、或者类型不是 `crypt`：**退出码 8**，日志说明要先按第 3 节建远端，除此之外什么都不做（不建快照、不上传）。
- **日志和 status.json 里绝不出现文件内容、金额或口令**，也不写敏感文件的 sha256 和大小。只写类别名、文件个数、目录名和退出码。sha256 只写在 OK 记号里，而 OK 记号本身也经过 crypt 加密上传。
- 快照放在内存文件系统 `/dev/shm` 下（没有就用 `$TMPDIR` 或 `/tmp`），目录权限 700，退出时删掉。

### 0.2 备份哪些、快照怎么拿

| 类别 | 参数 / 配置键 | 快照里的位置 | 怎么拿 |
|---|---|---|---|
| 盐 | `--salt` / `salt`（例如账本的 `views/.salt`） | `salt/views.salt` | `cp -p`。盐是原子写入的（先写临时文件再 link），不会读到写了一半的 |
| 用户链 | `--users-dir` / `users_dir`（账本的 `users/`） | `users/<uid>/chain.jsonl`、`head.json` | 每个 `u\d\d` 目录各拿自己 `.lock` 的共享锁（最多等 60 秒）再复制。`index/`、`index.json`（可重建）、`torn/`（只留本机）、`.lock` 不备份；符号链接不跟 |
| 个人映射 | `--mapping` / `mapping`（W7 还没实现，实现后再配） | 是文件：`mapping/<文件名>`；是一条链（目录）：`mapping/chain.jsonl`、`head.json` | 文件直接复制；目录按链处理，拿 `.lock` 共享锁 |
| 持仓库 | `--holdings-db` / `holdings_db` | `holdings/holdings.sqlite` | **SQLite 一致快照**：Python `sqlite3` 的 backup API，源库以只读方式打开（`mode=ro`），不直接拷正在写的文件（WAL 里已提交的内容也会带上）。然后对快照跑 `PRAGMA integrity_check`，不是 `ok` 就退出码 3、不上传 |

### 0.3 步骤（沿用账本备份的机制）

1. **单实例锁**：状态目录下的 `run.lock`（`flock -n`），在任何 rclone 调用之前拿，一直拿到退出。拿不到：退出码 7，不碰 rclone，也不写 status.json。
2. **检查 crypt 远端**（见 0.1）：不在或不是 crypt，退出码 8。
3. **快照**（0.2）。失败：退出码 3，不上传。
4. **先撤当天的 OK**：`rclone deletefile <dest>/<当天>/OK`。退出码 0 是删掉了（同一天重跑）；3、4 是本来就没有；别的错误：退出码 4，不上传，当天已有的备份原样保留。
5. **上传**：`rclone sync <快照> <dest>/<当天>`。用 sync 而不是 copy：同一天重跑时，当天目录里上一次有、这一次没有的文件会被去掉，目录内容和这次的快照完全一致。sync 只作用在当天目录里。
6. **核对**：
   - `rclone cryptcheck <快照> <dest>/<当天> --one-way`：用底层 Drive 的校验和核对加密后的文件；
   - 再把当天目录**下载回来**（经 crypt 解密），逐个文件比 sha256。这一步同时证明口令能把它解开。
   - 任何一步不过：退出码 4，不写 OK，不清理。
7. **OK 记号**：核对通过后写 `<dest>/<当天>/OK`，内容是第一行 `sha256_ok <时间>`，之后每个文件一行 `<sha256> <字节数> <相对路径>`。
8. **分类**：列出 `<dest>` 下名字是合法日期的目录。
   - 有 OK，并且 OK 里的文件清单（路径和字节数）和目录里实际的文件一一相同：**有效备份**。crypt 远端拿不到远端的 sha256，所以每天只比路径和字节数；加 `--deep` 时把每一份都下载回来比 sha256（建议每月手动跑一次）。
   - 有 OK、但清单对不上（OK 里没有清单、少了或多了文件、字节数不同；`--deep` 时 sha256 不同）：**不是有效备份，不删**，日志写“OK 记号和目录对不上”，当天不清理任何有效备份，退出码 6。站长看过、处理掉那个目录之后自动恢复。
   - 读不到某个 OK（网络等）：退出码 6，这次什么都不清理。
   - 没有 OK：残缺目录。不占名额；日期早于“当天减一天”的删掉（日志写“删掉残缺目录”），昨天的先留着。
9. **保留最近 N 份**有效备份（`--keep`，缺省 30），删最旧的多余几份，当天的不删。删失败：退出码 5。
10. **status.json**（状态目录下）：每次运行结束都写，字段见第 6 节。

### 0.4 退出码

| 退出码 | 含义 |
|---|---|
| 0 | 成功 |
| 2 | 参数、配置或环境不对（包括配置了却不存在的路径、一类都没配置）；什么都没做 |
| 3 | 快照没拿到，或持仓库快照的 integrity_check 没过；没有上传 |
| 4 | 撤不掉当天旧的 OK、上传失败，或核对不过；不写 OK、不清理 |
| 5 | 清理失败（新备份已经好了） |
| 6 | 有 OK 和目录对不上的备份，或读不到 OK：新备份已经好了，但没有清理有效备份 |
| 7 | 另一个实例正在运行：什么都没做 |
| 8 | crypt 远端不存在或不是 crypt 类型：什么都没做 |

### 0.5 测试计划

全部用测试文件里的假 rclone：它认识 `listremotes --long`，按远端类型存放文件，crypt 类型的远端存的是变换过的字节（模拟加密：测试可以断言 Drive 上看不到明文），支持 `sync`、`cryptcheck`、`deletefile`、`copyto`、`cat`、`lsf`、`purge`。状态目录、日志、`HOME`、`TMPDIR` 都在临时目录。

- 正常备份四类：上传到 crypt 远端、底层存的不是明文、下载回来和源一致、OK 清单对；源目录一个字节都不变；
- 持仓库是 WAL 模式、有连接开着、已提交的行还在 WAL 里：快照里有这些行（直接拷库文件会丢）；坏的库文件：退出码 3，不上传；
- 远端不存在、类型不是 crypt：退出码 8，除了 `listremotes` 没有任何 rclone 调用；
- 日志、标准错误、status.json、rclone 调用记录里找不到合成的金额、盐的字节、链里的文字；脚本代码里没有 `rclone config`、`obscure`、`rclone.conf`、`RCLONE_CONFIG_PASS`；
- 单实例锁：锁被拿着时退出码 7、没有 rclone 调用；
- 同一天重跑：先撤 OK 再上传；第二次中途失败时当天没有 OK；撤 OK 失败时不上传；重跑时当天目录里多出来的旧文件被去掉；
- 核对：上传后被改了一个字节，退出码 4、不写 OK；
- OK 和目录对不上（少文件、字节数不同、OK 没清单，`--deep` 时内容不同）：退出码 6、那个目录和有效备份都不删、残缺目录照常清；
- 保留份数、残缺目录一天后清掉、不合法日期名不计数不删；
- 参数和配置：配置了不存在的路径、一类都没配、未知配置键、坏日期、坏 keep：退出码 2；
- 至少 6 个变异（去掉锁、不撤 OK、直接拷 SQLite 文件、不下载核对、不看 OK 清单、不查远端类型、残缺目录的截止日期改成当天等），每个都要有测试抓住。

## 1. 配置文件

缺省是 `~/.config/qm-sensitive-backup.conf`，也可以用 `--config <路径>` 指定。每行 `键=值`，`#` 开头是注释；`~/` 开头的值展开成家目录；不认识的键报错（退出码 2）。命令行参数优先于配置文件。

```
remote=gdrivecrypt
dest_path=quantmind_sensitive
keep=30
salt=/home/lenovo/projects/quantmind/data/line_a_v2/v2/decision_ledger/views/.salt
users_dir=/home/lenovo/projects/quantmind/data/line_a_v2/v2/decision_ledger/users
# mapping=      （W7 个人映射还没实现；实现后填它的路径）
holdings_db=/home/lenovo/.local/share/quantmind/personal/holdings.sqlite
```

- 只配置**已经存在**的类别：配置了但不存在会退出码 2。例如用户链的开关还没打开时 `users/` 不存在，就先不写 `users_dir`；盐在第一次有人看过视图之后才有。
- 配置文件权限设成 600：`chmod 600 ~/.config/qm-sensitive-backup.conf`。

## 2. 用法

```
bash scripts/v2/backup_sensitive_crypt.sh [--config <文件>] [--remote gdrivecrypt] [--dest-path quantmind_sensitive] [--keep 30]
     [--salt <文件>] [--users-dir <目录>] [--mapping <文件或目录>] [--holdings-db <文件>] [--date YYYY-MM-DD] [--log <文件>] [--deep]
```

- 备份到 `<remote>:<dest_path>/<悉尼日期>/`，例如 `gdrivecrypt:quantmind_sensitive/2026-11-16/`。`--date` 只能是今天或以后，过去的日期退出码 2（第 9 节）。
- 日志缺省写 `~/logs/sensitive_crypt_backup.log`，同时打到标准错误。
- 状态目录缺省 `~/.local/state/qm-sensitive-backup/`（不是个人目录），里面是 `run.lock` 和 `status.json`。

## 3. 站长本人：建 crypt 远端（只做一次）

**两个口令都要离线保存**（例如抄在纸上放进保险柜，或存进离线的密码管理器）。rclone.conf 丢了而口令也没记下，备份就永远解不开了。**不要把口令贴进任何对话、文件或仓库。**

1. 运行 `/home/lenovo/miniforge3/envs/qm-tools/bin/rclone config`。
2. `n`（New remote），名字填 `gdrivecrypt`。
3. 类型（Storage）选 `crypt`。
4. `remote` 填底层位置：`gdrive:quantmind_crypt`（Drive 上一个新目录，里面只放加密后的文件；和明文的 `quantmind_coldstore` 分开）。
5. `filename_encryption` 选 `standard`；`directory_name_encryption` 选 `true`（文件名和目录名也加密）。
6. 第一个口令 `password`：选 `g` 让 rclone 生成（选 1024 位），**把屏幕上显示的口令抄下来离线保存**；也可以选 `y` 自己输入一个足够长的。
7. 第二个口令 `password2`（盐）：同样选 `g` 生成并抄下来离线保存。它和第一个一样重要，缺一个都解不开。
8. 其余问题直接回车，最后 `y` 保存、`q` 退出。
9. 核对：
   - `rclone listremotes --long` 里有一行 `gdrivecrypt:` 类型是 `crypt`；
   - `rclone mkdir gdrivecrypt:quantmind_sensitive`，再 `rclone lsf gdrivecrypt:` 能列出 `quantmind_sensitive/`；
   - `rclone lsf gdrive:quantmind_crypt` 看到的是一串乱码名字（说明确实加密了）。
10. rclone.conf 里存的是混淆过的口令（不是加密），所以这个文件要保持 600：`rclone config file` 显示路径，`chmod 600 <那个路径>`。不建议给 rclone.conf 设配置密码：那样 crontab 每次运行都要提供它，等于把它写进另一个文件。

换电脑或 rclone.conf 丢了：按上面步骤重建一个**同名、同底层位置**的 crypt 远端，两个口令都**输入原来那两个**（选 `y`，不要选 `g`）。

## 4. 站长本人：手动跑一次验证

1. 写好配置文件（第 1 节），`chmod 600`。
2. `bash /home/lenovo/projects/qmv2-integration/scripts/v2/backup_sensitive_crypt.sh; echo $?`，应为 0。
3. `rclone lsf gdrivecrypt:quantmind_sensitive/` 能看到今天的日期目录；`rclone lsf -R gdrivecrypt:quantmind_sensitive/<今天>/` 能看到 `OK` 和配置的那几类。
4. `cat ~/.local/state/qm-sensitive-backup/status.json`：`exit_code` 是 0。
5. 每月跑一次 `--deep`：`bash …/backup_sensitive_crypt.sh --deep; echo $?`，把所有保留的备份都下载回来比一遍 sha256。

## 5. 建议的 crontab 行（站长自己装）

```
30 13 * * * bash /home/lenovo/projects/qmv2-integration/scripts/v2/backup_sensitive_crypt.sh --config /home/lenovo/.config/qm-sensitive-backup.conf >> /home/lenovo/t030_scratch/logs/daily/sensitive_crypt_backup.cron.log 2>&1
```

- 13:30，在 13:00 的账本备份之后。两个脚本各用各的锁，同时跑也不会互相删东西。
- 要合并进 `qmv2-integration` 之后才有这个脚本。装之前先按第 4 节手动跑一次。

## 6. 恢复（站长本人）

1. 下载到内存文件系统里的一个新目录：
   ```
   install -d -m 700 /dev/shm/qm_restore
   rclone copy gdrivecrypt:quantmind_sensitive/<日期> /dev/shm/qm_restore
   ```
2. 核对：`cd /dev/shm/qm_restore && awk 'NR > 1 {print $1 "  " $3}' OK | sha256sum -c`，每行都应是 `OK`。
3. 持仓库：先停掉用它的服务（api_server、网关），把现在的库改名留着（不删），再 `install -m 600 holdings/holdings.sqlite <配置里的 holdings_db>`，然后 `python -c "import sqlite3; print(sqlite3.connect('<路径>').execute('PRAGMA integrity_check').fetchone())"` 应为 `('ok',)`。
4. 盐：`install -m 600 salt/views.salt <账本>/views/.salt`（只在盐丢了的时候；盐换了，旧的视图事件就验证不了）。
5. 用户链：只在 `users/<uid>/` 丢了或坏了的时候，把现在的目录改名留着，再把 `chain.jsonl`、`head.json` 拷回去，权限 600；然后在一个副本上跑账本的 `verify`。`index/` 不用拷，会重建。
6. 个人映射：同用户链。
7. 用完 `rm -rf /dev/shm/qm_restore`。

## 7. status.json

`~/.local/state/qm-sensitive-backup/status.json`，每次运行结束都覆盖（退出码 2 和 7 不写）。一行 JSON：

| 字段 | 含义 |
|---|---|
| `run_at` | 结束的悉尼时间 |
| `date` | 备份日期（目录名） |
| `dest` | 例如 `gdrivecrypt:quantmind_sensitive` |
| `exit_code` | 退出码（0.4） |
| `uploaded` | 这次上传到的目录；没上传是空串 |
| `items` | 这次备份的类别名，例如 `["salt", "users", "holdings"]` |
| `files` | 这次备份的文件个数 |
| `pruned` | 这次删掉的旧备份目录名 |
| `invalid` | OK 和目录对不上、没有删的目录名 |
| `partial` | 没有 OK 的残缺目录名（一律不自动删，第 9 节） |

不含任何文件内容、大小、哈希、金额。健康摘要建议：`exit_code` 不为 0，`partial` 或 `invalid` 不为空，或者 `run_at` 超过 26 小时没更新，就提示。

**残缺目录怎么处理（站长本人）**：`partial` 里的目录是某次上传没有完成留下的。如果它是“当天重跑失败”留下的，里面可能还有那天大部分完整的数据。确认不需要之后再删：`rclone purge gdrivecrypt:quantmind_sensitive/<日期>`。脚本不会自动删它们。

## 8. 实现记录（随代码提交）

按第 0 节和第 9 节实现。实现时定下的细节：

- `rclone listremotes` 本身失败，也按“确认不了远端”处理：退出码 8，什么都不做。
- 退出码 8 会写 status.json（这时已经拿到单实例锁）；退出码 2 和 7 不写。
- 快照目录的位置：先看环境变量 `QM_CRYPT_TMP`（只给测试用），其次 `/dev/shm`，再其次 `$TMPDIR` 或 `/tmp`。
- 快照里一个文件都没有（例如只配了 `users_dir`，里面还没有任何用户）：退出码 3，不上传，避免悄悄传一份空备份。
- 持仓库快照失败时，日志里只有 Python 异常的类名（例如 `DatabaseError`、`IntegrityCheckFailed`）。
- 每天的分类只比 OK 清单里的路径和字节数（crypt 远端拿不到远端的 sha256）。字节数不变、内容被改的情况只有 `--deep` 能发现，测试 `test_deep_check_catches_same_size_content_change` 把这一点固定了下来。
- “今天”用悉尼日期；测试用 `QM_BACKUP_TODAY` 固定成 2026-11-01，测试里的日期就不会因为哪天跑测试而变成过去的日期。

测试：`tests/v2/test_backup_sensitive_crypt.py`，全部用合成的临时目录和测试里的假 rclone。

### 已知局限

- 单实例锁只在同一台机器、同一个状态目录之间有效。
- 每天的分类发现不了字节数不变的篡改，要靠每月一次 `--deep`。
- 残缺目录不自动删，会一直占 Drive 空间，直到站长手动删（只在上传失败之后才会出现）。
- 假 rclone 模拟了 crypt 的类型和“存的不是明文”，但没有模拟真实 crypt 的文件名加密、`cryptcheck` 的底层校验和算法、`deletefile` 和 `lsf --format sp` 的真实输出；这些要在站长建好远端后，按第 4 节手动跑一次来确认。
- 视图链 `views/chain.jsonl` 不在 D8 的四类里，没有备份（只备份盐）。

## 9. 预登记补充（2026-11-15，先于代码提交）：残缺目录一律不自动删，过去的日期不备份

起因：Judge 第四次复核账本备份（6367ecf）时发现一个退化（P3-A）。先撤 OK、然后上传失败，一份原本完好的有效备份就变成了“残缺目录”，之后被当作残缺目录删掉，HOLD 在时也照删。手动补跑过去的日期并失败（S10）会触发同一个问题。本脚本是从 6367ecf 分出来的，第 0.3 节第 8 步“残缺目录早于当天减一天的删掉”会继承这个问题。

账本那边的修法是看“延续”（链是只追加的）。盐和持仓库不是追加型的链，“延续”判断用不上，所以这里改成下面三条，**取代第 0.3 节第 8 步里删残缺目录的那一句**：

1. **残缺目录一律不自动删。** 没有 OK 的日期目录：不当作有效备份、不占名额，日志每次都列出来（“残缺目录 …：没有 OK 记号，不自动删”），status.json 加一个字段 `partial` 列出它们，退出码不变。确认不要了，由站长手动 `rclone purge`。
   - 理由：脚本分不清一个没有 OK 的目录，是“从来没传完的”，还是“原本有效、撤了 OK 后重传失败的”。后一种里可能有当天唯一一份完整的数据（重传时只有部分文件被覆盖）。不删的代价只是 Drive 上多占一点空间，而且只在失败之后才会出现；删错了就是丢备份。
   - 账本那边提的另外两种做法（只删比最近一份有效备份更新的残缺目录；或者判断延续）：前者对“补跑过去日期”无效，后者对持仓库不适用，所以不用。
2. **过去的日期不备份。** `--date` 早于悉尼今天：退出码 2，什么都不做（不调用 rclone）。备份里永远是**现在**的数据，写到过去日期下面既冒充那天的备份，又会先撤掉那天有效备份的 OK（S10）。今天或以后的日期照常（测试用以后的日期模拟“第二天”）。测试用环境变量 `QM_BACKUP_TODAY` 指定“今天”，正式运行不设。
3. **先单独再确认一次，再判定对不上。** 分类时如果整棵目录的列表显示某个带 OK 的目录和清单对不上，先单独把那个目录再列一次：
   - 第二次也对不上：才判为“OK 和目录对不上”（不删、不清理有效备份、退出码 6）；
   - 第二次对上了，或者第二次列失败：按“读不到”处理：退出码 6，这次什么都不清理，不把它标成对不上，下一次自动恢复。
   - 本脚本没有 HOLD 标记（对不上的目录每天重新判定，处理掉就自动恢复），所以这一条防的是“一次列表漏列”被误报成篡改。

退出码表不变；退出码 6 的含义里加上“两次列出来不一样”。

**补充的测试：**
- S9：当天已有有效备份，同一天重跑、撤了 OK 后上传中途失败（退出码 4）。之后连跑几天、`--keep 1`：这个目录一直在、从不被删，日志和 status.json 的 `partial` 都列着它；其他有效备份照常轮换；
- S10：`--date` 早于今天，而那天有一份有效备份：退出码 2，没有任何 rclone 调用，那份备份和它的 OK 原样；
- 很旧的残缺目录也不删；
- 列表漏列：整棵目录的列表漏掉某个有效备份里的一个文件，单独再列时又有：退出码 6、`invalid` 为空、什么都不删；不再漏列之后退出码 0。
- 原来“残缺目录一天后清掉”的测试改成“残缺目录不删”。变异补上：恢复删残缺目录、允许过去的日期、去掉再确认。
