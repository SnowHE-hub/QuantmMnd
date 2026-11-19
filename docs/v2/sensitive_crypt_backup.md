# 敏感数据加密备份到 Google Drive（D8）

2026-11-15。依据：主控裁决补充 20261115 的 D8。脚本是 `scripts/v2/backup_sensitive_crypt.sh`，**没有装进 crontab**，由站长本人装（第 5 节）。

D8 把备份分成三档。本脚本只管第二档：

| 类别 | 去向 | 形式 |
|---|---|---|
| 决策账本（chain/head/status/replay） | Drive，明文 | `scripts/v2/backup_ledger_drive.sh`，不在这里 |
| **盐、用户链、个人映射、持仓库** | **Drive，经 rclone crypt 远端** | **加密；crypt 口令由用户本人创建并离线保存，agent 不接触** |
| App 签名 keystore、私有 CA 私钥 | 只放离线 U 盘（两份）。**已由 D14 改**：CA 私钥不备份，走通后 shred 销毁；keystore 除了两份 U 盘，另在单独的 crypt 远端放一份。见第 12 节 | 不在这个脚本里（第 12 节是站长手工的一次性操作） |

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
views_dir=/home/lenovo/projects/quantmind/data/line_a_v2/v2/decision_ledger/views
# mapping=      （W7 个人映射还没实现；实现后填它的路径）
holdings_db=/home/lenovo/.local/share/quantmind/personal/holdings.sqlite
# rclone_config=/home/lenovo/.config/rclone/rclone.conf   （缺省就是这一份；脚本只检查它存在、把路径写进日志，不读内容）
```

- 只配置**已经存在**的类别：配置了但不存在会退出码 2。例如用户链的开关还没打开时 `users/` 不存在，就先不写 `users_dir`；盐在第一次有人看过视图之后才有。
- 配置文件权限设成 600：`chmod 600 ~/.config/qm-sensitive-backup.conf`。
- **W7 个人映射**（第 11.3 节 d）：`mapping` 配成单个 `.jsonl` 文件时，脚本按“只追加”检查它是不是上一份的延续。W7 如果实现成**每次整个重写**这个文件，每次都会报 `not_continued:mapping/<文件名>`、退出码 9。处理办法：W7 实现成一条链（`mapping` 配成链目录，只追加）；或者每次确认是正常重写之后，用 `--accept-reset` 接受（第 7 节）。
- 跑 cron 的环境里不要设任何 `RCLONE_` 开头的环境变量：有就退出码 8（第 11.2 节）。

## 2. 用法

```
bash scripts/v2/backup_sensitive_crypt.sh [--config <文件>] [--remote gdrivecrypt] [--dest-path quantmind_sensitive] [--keep 30]
     [--salt <文件>] [--users-dir <目录>] [--views-dir <目录>] [--mapping <文件或目录>] [--holdings-db <文件>] [--date YYYY-MM-DD] [--log <文件>] [--deep]
     [--rclone-config <文件>] [--accept-reset]
```

- `--accept-reset` 只能在终端里交互运行，见第 7 节“退出码 9 怎么处理”。

- 备份到 `<remote>:<dest_path>/<悉尼日期>/`，例如 `gdrivecrypt:quantmind_sensitive/2026-11-16/`。`--date` 只能是今天或以后，过去的日期退出码 2（第 9 节）。**第 10 节起改成只能是今天**（缺省就是今天），将来的日期也是退出码 2。
- 当天已经有一份带 OK 的备份时退出码 10，什么都不传；要重做，先手动把那份挪走（第 10.4 节 S5）。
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
   - 注意：乱码名字只说明**文件名**加密了，证明不了**内容**加密了（crypt 有 `no_data_encryption` 这个选项）。脚本每次调用 rclone 都带 `--crypt-no-data-encryption=false`，命令行参数优先于配置和环境变量，所以脚本传上去的内容一定加密；环境变量里有 `RCLONE_CRYPT_*` 或名字含 `NO_DATA_ENCRYPTION` 的变量时脚本拒绝运行（退出码 8）。建远端时 `no_data_encryption` 保持缺省（false）。
10. rclone.conf 里存的是混淆过的口令（不是加密），所以这个文件要保持 600：`rclone config file` 显示路径，`chmod 600 <那个路径>`。不建议给 rclone.conf 设配置密码：那样 crontab 每次运行都要提供它，等于把它写进另一个文件。

换电脑或 rclone.conf 丢了：按上面步骤重建一个**同名、同底层位置**的 crypt 远端，两个口令都**输入原来那两个**（选 `y`，不要选 `g`）。

## 4. 站长本人：手动跑一次验证

**第 4、5 节里的路径 `/home/lenovo/projects/qmv2-integration/scripts/v2/backup_sensitive_crypt.sh` 要等这个分支合入 `qmv2-integration` 之后才有**（S10）。合入之前不要照着跑。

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
   rclone copy --config ~/.config/rclone/rclone.conf --crypt-no-data-encryption=false gdrivecrypt:quantmind_sensitive/<日期> /dev/shm/qm_restore
   ```
   `--config` 指明用站长自己的那份配置，`--crypt-no-data-encryption=false` 和脚本一样（第 13.2 节 P3-7）。在没有任何 `RCLONE_` 环境变量的终端里执行。
2. 核对：`cd /dev/shm/qm_restore && awk 'NR > 1 && $1 ~ /^[0-9a-f]{64}$/ {print $1 "  " $3}' OK | sha256sum -c`，每行都应是 `OK`。（第 11.1 节起 OK 里还有以 `meta ` 开头的持仓库元数据行，这个 awk 只取文件行；原来的 `awk 'NR > 1 …'` 会把元数据行也交给 sha256sum。）
3. 持仓库：先停掉用它的服务（api_server、网关），把现在的库改名留着（不删），再 `install -m 600 holdings/holdings.sqlite <配置里的 holdings_db>`，然后 `python -c "import sqlite3; print(sqlite3.connect('<路径>').execute('PRAGMA integrity_check').fetchone())"` 应为 `('ok',)`。
4. 盐：`install -m 600 salt/views.salt <账本>/views/.salt`（只在盐丢了的时候；盐换了，旧的视图事件就验证不了）。
5. 用户链：只在 `users/<uid>/` 丢了或坏了的时候，把现在的目录改名留着，再把 `chain.jsonl`、`head.json` 拷回去，权限 600；然后在一个副本上跑账本的 `verify`。`index/` 不用拷，会重建。
6. 视图链：同用户链，放回 `<账本>/views/chain.jsonl`、`views/head.json`（盐也在这个目录里，见第 4 步）。**用户链的 verify 要用视图链**：只恢复用户链、不恢复视图链，开关打开前记在视图链里的个人动作就找不到，verify 会报“用户动作指向账本里没有的决策”。测试 `test_restore_drill_with_real_chains_passes_verify_user` 按这一节走了一遍。
7. 个人映射：同用户链。
8. 用完 `rm -rf /dev/shm/qm_restore`。

**不在备份里、也不需要备份的**（第 10.1 节核对过）：用户链和视图链的 `index/`、`index.json`（会重建）；`torn/`（verify 只计数）；网关的设备绑定 `~/.local/state/qm-mobile/devices.json`（丢了重新配对）；`~/qm_app/export.enabled`（开关文件，重建）；rclone.conf（用离线保存的两个口令按第 3 节重建）。

## 7. status.json

`~/.local/state/qm-sensitive-backup/status.json`，每次运行结束都覆盖（退出码 2 和 7 不写）。一行 JSON：

| 字段 | 含义 |
|---|---|
| `run_at` | 结束的悉尼时间 |
| `date` | 备份日期（目录名） |
| `dest` | 例如 `gdrivecrypt:quantmind_sensitive` |
| `exit_code` | 退出码（第 10.5 节，第 11.4 节补充） |
| `uploaded` | 这次上传到的目录；没上传是空串 |
| `items` | 这次备份的类别名，例如 `["salt", "users", "holdings"]` |
| `files` | 这次备份的文件个数 |
| `pruned` | 这次删掉的旧备份目录名 |
| `invalid` | OK 和目录对不上、没有删的目录名 |
| `partial` | 没有 OK 的残缺目录名（一律不自动删，第 9 节） |
| `counts` | 每一类的文件个数，例如 `{"salt": 1, "users": 4, "views": 2, "holdings": 1}`（第 10.2 节） |
| `reset` | 重置迹象，例如 `salt_changed`、`not_continued:users/u01/chain.jsonl`、`missing:users/u02/head.json`、`holdings_emptied`、`holdings_shrunk`（第 10.2 节） |
| `skipped` | 没有复制的链目录：没有 `.lock` 的、符号链接的（第 10.4 节 S7） |
| `baseline` | 站长用 `--accept-reset` 确认过的基线日期；没有是空串（第 11.3 节 b） |
| `today` | 这次实际用的“今天”（悉尼日期；测试里可以被 `QM_BACKUP_TODAY` 换掉，第 13.2 节 P3-6） |
| `test_hooks` | 这次生效的测试钩子名；正式运行时是空数组 |

`reset` 里第 13.2 节新增的代码：`baseline_invalid`（基线文件的日期格式不对、晚于今天、早于最早一份有效备份，或者记的目的地不是这次的；这次不用它、不轮换）。

`reset` 里第 11.1 节新增的两个代码：`holdings_replaced`（持仓库的出生标记变了：库被重建或换掉）、`holdings_seq_regressed`（某张表的自增水位变低：换成了旧拷贝或别的库）。`holdings_emptied` 现在只看业务表（不算 `schema_migrations`）。

不含任何文件内容、大小、哈希、金额。健康摘要建议：`exit_code` 不为 0，`partial`、`invalid`、`reset`、`skipped` 不为空，`counts` 里某一类是 0，或者 `run_at` 超过 26 小时没更新，就提示。

**退出码 9 怎么处理（站长本人）**：`reset` 列出的是这次的数据和以前某份备份对不上的地方（盐换了、链被改写或截短、文件不见了、持仓库变空或变小一半）。先弄清楚源为什么变了；必要时按第 6 节从那份旧备份恢复。确认现在的数据是对的之后，把那些旧备份手动挪走或删掉（`rclone purge gdrivecrypt:quantmind_sensitive/<日期>`），轮换才会继续。脚本删每一份旧备份之前都会再比一次，所以就算“上一份”已经是变了之后的那份，变之前的备份也不会被自动删掉。

第 11.3 节 b 起，不用逐份手动删，也可以**确认基线**：
1. 在终端里（不是 cron）运行：`bash /home/lenovo/projects/qmv2-integration/scripts/v2/backup_sensitive_crypt.sh --accept-reset`（合入之后才有这个路径）。
2. 它不上传新东西，要求今天已经有一份有效备份（就是报了退出码 9 的那份）。它下载这份备份、核对完整，再列出和以前备份比有哪些变化（只有类别和路径）。
3. 确认是有意的，就输入 `yes`。脚本在 `~/.local/state/qm-sensitive-backup/baseline` 记下今天的日期，然后照常轮换；以后早于这个日期的备份按 keep 轮换，不再比对。输入别的，什么都不改（退出码 9）。
   - 第 13.2 节起：提示里还会列出**输入 yes 之后马上要删掉的备份日期**（删了不能恢复）；基线文件按目的地分开，名字是 `baseline.<目的地的哈希>`，里面记 `baseline=`、`written_at=`、`dest=`、`reasons=`；基线之前的备份都轮换掉以后，脚本会删掉这个文件。
   - **什么时候会报 `baseline_invalid`**（第 14.1、14.5 节）：
     - 最常见的是**站长手动删了备份**：删掉了基线当天的那份，或者基线当天及更早的全部。基线日期于是不再对应任何一份现存的有效备份。
     - 也可能是基线文件被手工改过：日期格式不对、晚于今天、普通运行时就是今天、记的目的地不对。
     - 表现：之后每天退出码 9，`reset` 里有 `baseline_invalid`，不轮换（只会多留备份，不会多删）；日志写明是哪一种，并提示用 `--accept-reset`。
     - 怎么恢复：确认现在的数据是对的之后，在终端里跑一次 `--accept-reset`，它会以今天这份为新的基线，第二天起恢复正常。
   - 确认时如果提示“输入 yes 之后不会删任何备份”，要知道后半句：**确认之后，早于基线的备份以后轮换时会不经比对就删掉**（提示里也写着）。
   - **基线文件没有防伪**（第 15.1 节）：能写状态目录的人，可以伪造一份基线，让脚本跳过比对、把旧备份轮换掉（例如把基线写成换盐后第一份备份的日期，再填上那份备份的 OK 的 sha256）。这和他能直接用同一份 rclone 配置删掉远端备份是同一级别的风险。脚本对基线的各项检查（格式、目的地、日期、必须对应一份现存有效备份、`ok_sha256` 必须和那份备份的 OK 对得上）只防手误和只写日期的随手伪造，不防有意的同用户攻击。
   - 第 15.1 节起，`--accept-reset` 不借用已有的基线来跳过比对：每次都和上一份、以及每一份要删的备份比，有迹象就要输入 `yes`（同一天第二次确认也要再答一次）。基线文件多记一行 `ok_sha256=`（基线当天那份备份的 OK 记号的 sha256）；更早版本写的、没有这一行的基线文件一律判 `baseline_invalid`，重新确认一次即可。
   - 提示里“会马上删掉”那一支，如果删完还剩早于新基线的旧备份，也会列出它们：它们以后轮换时会不经比对就删掉。
   - 状态目录里如果还有旧文件名 `baseline`（078faf0 那一版写的，不按目的地区分），脚本不再用它，但每次都在日志里提一句；确认不需要就删掉。
4. 标准输入不是终端时（cron、管道），`--accept-reset` 直接退出码 2，什么都不做，所以 cron 不会误触发它。
5. 基线之后再出现的变化照样报退出码 9。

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
- 视图链 `views/chain.jsonl` 不在 D8 的四类里，没有备份（只备份盐）。（第 10.1 节起由主控裁定为“用户链”一类，已经备份，这一条作废。）

### 第 10 节的实现（Judge D8 复核之后）

按第 10 节实现，和预登记相比没有改动。补充的细节：

- 用真 rclone（v1.75.2）在完全隔离的环境里核实过选项行为（`env -i`、临时 HOME、临时 `RCLONE_CONFIG`、两个指向本地目录的 crypt 远端，其中一个配置了 `no_data_encryption = true`；不联网，不读真实配置，不跑备份脚本本身）：
  - 脚本用到的 listremotes、lsf、sync、cryptcheck、copyto、copy、cat、purge 都接受 `--crypt-no-data-encryption=false`；
  - 带着这个参数，配置了 `no_data_encryption = true` 的远端、或者环境里有 `RCLONE_CRYPT_NO_DATA_ENCRYPTION=true`、`RCLONE_CONFIG_<远端>_NO_DATA_ENCRYPTION=true`，底层都是密文（明文文件 0 个）；不带参数时明文 2 个；
  - `lsf` 一个不存在的目录：退出码 3；`lsf -R --files-only --format sp` 输出 `字节数;路径`，字节数是解密后的大小。
  - 探针脚本和输出在仓库外：`~/c3_scratch/cr3_rc_verify.sh`、`cr3_rc_verify.out`。
- 当天目录的检查用 `lsf -R --files-only`：残缺目录的文件可能都在子目录里。
- “持仓库变空”只在这次快照 0 行时才去下载那份旧的持仓库数行数，下载到快照目录里，数完就删。
- 测试里的“今天”：`QM_BACKUP_TODAY` 缺省是测试的 `DAY`，给了 `--date` 时就用那一天。

### 第 11 节的实现（Judge 复核 ada1502 之后）

按第 11 节实现，和预登记相比没有改动。补充的细节：

- 持仓库元数据由快照那一步的同一段 Python 算（快照库上算，不碰源库），写进临时文件，再拼到 OK 末尾；日志、status.json 里没有它们的值。`--accept-reset` 时对下载回来的今天那份库重新算一遍。
- “先查完、再删”：上一份和每一份要删的旧备份去重后逐一比对，全部比完才决定删不删。
- `--accept-reset` 的提示和 `yes` 走标准错误和标准输入（终端）；基线文件写成先写临时文件再改名。
- 用真 rclone（v1.75.2）在完全隔离的环境里复现了 J15 没拦住的 7 个变量（`env -i`、临时 HOME、临时配置、只用本地路径）：换口令、换第二口令之后上传成功，但只用站长的配置读不回来；换底层位置后文件去了别处；关掉文件名加密后底层出现明文文件名；改类型后 `listremotes` 显示 `local`；`RCLONE_CONFIG` 在没有 `--config` 时生效，**有 `--config` 时用的是 `--config` 那一份**；`RCLONE_CONFIG_PASS` 被静默接受。同一个隔离环境里用记录调用的包装程序跑脚本：7 个变量都是退出码 8，rclone 一次都没被调用，日志里有变量名、没有值。探针和输出：`~/c3_scratch/cr4_rc_env.sh`、`cr4_rc_env.out`。

### 第 13 节的实现（Judge 复核 72904ce 之后）

按第 13 节实现，和预登记相比没有改动。补充的细节：
- `gen_ca.sh` 只改了三处文字：文件头 `ca.key` 那一行注释、输出文件已存在时的提示、结尾打印的 `ca.key` 那一行。脚本逻辑没动，`tests/v2/test_install_prep.py` 里 gen_ca 的测试照常通过。
- README 除了 Judge 指出的第 2 步和第 3 步的示例记录，还一起改了两处同样说法的地方：口令说明里“以后重新签发要用到 `ca.key`”、产物表里 `ca.key` 那一行。
- 测试钩子的检查放在读完配置、定义好日志之后，拿锁、建快照目录、调用 rclone 之前。正式运行时（没有 `QM_BACKUP_TEST`）这几个变量一律不用；测试里 `QM_BACKUP_TEST=1`。
- 基线“不早于最早一份有效备份”要等分类之后才查得了；日期格式、目的地、不晚于今天在一开始就查。
- 基线用完就删：轮换之后，只要基线日期不晚于剩下最早的那一份，基线文件就没有用了，脚本把它删掉。所以 `--keep 1` 时，确认的那一次运行里基线就被用完、删掉了；status.json 的 `baseline` 仍然记着这次用的日期。

### 第 14 节的实现（Judge 复核 fb90cb9 之后）

按第 14 节实现，和预登记相比没有改动。补充的细节：
- 基线校验现在是：格式、目的地、不晚于今天、普通运行时不是今天（读文件时查）；不早于最早一份有效备份、等于某一份现存有效备份的日期（分类之后查）。日志里的说明会提示多半是手动删了备份，以及用 `--accept-reset` 恢复。
- **等价变异 X10**（Judge 第四轮）：“基线早于最早一份有效备份时不清空 `BASELINE`”。这时没有任何备份早于基线，比对时跳过不了什么，退出码、轮换、迹象都一样，只差 status.json 的 `baseline` 字段多写一个日期。所以没有测试能抓它，也不需要。
- `reset` 去重在记录迹象时做；日志里每份旧备份比出的迹象仍然各写一行。
- gen_ca 测试的伪终端驱动 `_wait_echo_off` 和网关分支 GW-D7 相同（回显连续关着 0.5 秒才写、最多等 5 秒）；不同的是等不到时这里直接判失败、不写口令。

### 第 15 节的实现（Judge 复核 750b528 之后）

按第 15 节实现，和预登记相比没有改动。补充的细节：
- `ok_sha256` 在 `--accept-reset` 里取自下载回来、已经和清单核对过的今天那份 OK；普通运行里取自分类时读回的那份 OK（两者是同一份字节）。检查顺序：不早于最早一份 → 对应一份现存有效备份 → `ok_sha256` 对得上。
- `--accept-reset` 里已有的基线：如果它不对，照样记 `baseline_invalid`（会出现在提示里）；如果它是对的，日志写一行“不用来跳过比对”，然后清掉，不跳过任何比对。
- Judge 的 Y2：有了 `ok_sha256` 之后，残缺目录（没有 OK）当基线时绑定那一关就过不去；只有“带 OK 但无效”的目录能让绑定对上，这时是“必须对应一份有效备份”那一关在起作用，对应的测试断言 `reset` 里有 `baseline_invalid`。
- `gen_keystore.ps1` 只改了第 163 行的提示文字；文件的 UTF-8 BOM 和 CRLF 行尾不变。

### 第 11 节之后的已知局限

- “换成同一个库的旧拷贝，而且旧拷贝的自增水位不低于上一份”这种情况发现不了（Judge 也认为可以不管）。
- 没有 `schema_migrations` 的库（不是 `HoldingsStore` 建的）出生标记是 `none`，只靠行数、大小、水位。
- 旧格式（第 11 节之前）的 OK 没有元数据行：和它们比时，出生标记和水位比不了，行数在需要时下载那份库来数。
- 基线文件在本机状态目录里；换电脑后要重新确认一次。
- 快照目录名是 `qm_sensitive_backup.<进程号>.<随机>`；拿到单实例锁之后，删掉进程号已经不在、属于本用户的旧目录。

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

## 10. 预登记补充二（2026-11-15，Judge D8 复核不通过之后，先于代码提交）

Judge 报告：`外援产出/QuantMind手机App_Judge_D8加密备份_20261115.md`。主控裁定：**视图链要备份，它属于 D8 的“用户链”一类。** 本节只增不删；和前面冲突的地方以本节为准。

### 10.1 B1 视图链

- 新配置键 `views_dir`（命令行 `--views-dir`），指账本的 `views/` 目录。按用户链的做法：拿 `views/.lock` 的共享锁，只复制 `chain.jsonl`、`head.json`，快照里放在 `views/chain.jsonl`、`views/head.json`。盐仍由 `salt` 键单独给出（它也在 `views/` 下，但不是链）。
- **复制顺序：先用户链，后视图链。** 用户动作只会指向比它早的视图事件。先复制用户链、后复制视图链，备份里每个被用户动作指到的视图事件都一定在；反过来就可能缺。
- **恢复演练测试**：用真的 `Chain`、`users`、`views` 代码建合成的视图链、u01 用户链（一条指向视图里 `pv:` 编号的动作）和盐，备份，用假 rclone 下载，按第 6 节 `sha256sum -c`，放回一个新的账本根目录。之后 `verify_user(…, view_rows=恢复出来的视图链)` 必须 `ok`，视图链自身 verify 也必须 `ok`，`load_salt` 读出的盐和原来逐字节相同。
- **其他恢复必需、但没有备份的东西**（只读代码，没有打开个人目录）：
  - 用户链和视图链的 `index/`、`index.json`：缓存，会从链上整个重建；
  - `torn/`：verify 只用来计数；
  - 网关状态 `~/.local/state/qm-mobile/devices.json`（设备绑定）：丢了就重新配对，不在 D8 范围；
  - `~/qm_app/export.enabled`：一个开关文件，重新建；
  - W7 个人映射：还没实现，实现后配 `mapping`；
  - rclone.conf：不备份，用离线保存的两个口令按第 3 节重建。
  - 没有发现别的。文档第 6 节会写上这些。

### 10.2 B2 源头像被重置时不轮换（新退出码 9）

每次都拿这次的快照和**上一份有效备份**的 OK 清单比（清单在分类时已经读回来，不用下载数据）。出现下面任何一种情况，就记一条“重置迹象”：
1. **盐变了**：`salt/views.salt` 的 sha256 和清单里的不同。
2. **链不是延续**：清单里每个 `.jsonl` 文件（用户链、视图链、个人映射），这次的文件长度不能比清单里记的短，前“清单里记的字节数”那么多字节的 sha256 必须等于清单里记的 sha256。
3. **东西不见了**：清单里有的任何一个文件，这次的快照里没有（某一类没了、某个 uid 没了、`head.json` 没了都算）。
4. **持仓库变空**：这次的快照里所有表加起来 0 行，而上一份的持仓库不是 0 行（这种时候才把上一份的持仓库下载回来数行数，数完就删，不写日志）。
5. **持仓库变小一半以上**：这次快照的字节数小于清单里记的一半。

再想到的同类情形：
- 配置改指到另一个（空的或新的）目录：落在 3 或 1、2 里；
- `load_salt(create=True)` 在盐不见时悄悄新建、`HoldingsStore` 在库不见时新建空库：落在 1、4 里；
- 有比今天还新的有效备份（以前时钟错过）：不算重置，只在日志里提示；轮换时当天的那份照旧不删。

**处理**：
- 新备份照常上传、核对、写 OK（它本身是一份完整的备份）。
- **这次不轮换**，退出码 9，status.json 的 `reset` 字段列出每条迹象（类别和路径，例如 `salt_changed`、`not_continued:users/u01/chain.jsonl`、`missing:users/u02/head.json`、`holdings_emptied`、`holdings_shrunk`），日志写明是哪一类、哪个路径，**不写哈希和大小**。
- **持续保护**：轮换时，删每一份旧备份之前，都拿这次的快照和**那一份**的清单再比一遍；有任何迹象就不删它，停止轮换，退出码 9。所以就算第二天“上一份”已经是被重置之后的那份，重置之前的好备份也不会被轮换掉（Judge 的 J1：盐换了以后连跑几天，原盐那份一直在）。站长确认之后，手动挪走或删掉那些旧备份，轮换才会继续。
- 退出码 6（OK 对不上、读不到）优先于 9；两种都写进 status.json。
- status.json 加 `counts`：每一类的文件个数（J13 那种“用户目录整个不见了、`items` 里还写着 users”就能看出来）。

### 10.3 B3 crypt 不加密内容的绕过

- `rc()` 给**每一次** rclone 调用都加 `--crypt-no-data-encryption=false`。命令行参数的优先级高于配置文件和环境变量（Judge 在隔离环境里用真 rclone 证实过）。远端名和 `dest_path` 本来就不许有逗号和冒号，连接字符串里的参数注入不进来。
- 启动时，环境变量里有任何 `RCLONE_CRYPT_` 开头的，或者名字里含 `NO_DATA_ENCRYPTION` 的（包括 `RCLONE_CONFIG_<远端>_NO_DATA_ENCRYPTION`）：**退出码 8，拒绝运行**，不调用 rclone。
- 测试断言每一次 rclone 调用都带着这个参数；假 rclone 模拟“配置了 no_data_encryption 的 crypt 远端”：不带参数时存明文，带了就加密。
- 再在完全隔离的环境里（`env -i`、临时 HOME、临时 `RCLONE_CONFIG`、只用本地路径）用真 rclone 核实一次：脚本用到的每个子命令都接受这个参数；配置了 `no_data_encryption = true` 的远端加上参数后底层是密文；`lsf` 一个不存在的目录时的退出码；`lsf --format sp` 的输出格式。不用真 rclone 跑整个脚本。
- 第 3 节第 9 步补一句：`rclone lsf gdrive:quantmind_crypt` 看到乱码名字只说明文件名加密了，证明不了内容加密了。

### 10.4 P3

- **S1**：拿到单实例锁之后、建快照目录之前，删掉快照根目录下本脚本前缀、属于本用户、并且名字里记的进程号已经不在的旧目录（kill -9 留下的明文）。快照目录名改成 `qm_sensitive_backup.<pid>.XXXXXX`。另外加 INT、TERM、HUP 的 trap，让这些信号也走退出清理。
- **S2**：等源的锁要有真正的超时。用户链、视图链、链式映射的 `.lock` 用 `flock -w`；持仓库用 backup API 的 `progress` 回调检查截止时间（连接的忙等时间设成 1 秒），超过 `QM_BACKUP_LOCK_WAIT`（缺省 60 秒）就中止。两种超时都用**新的退出码 11**，不上传。
- **S3**：源库保持 `mode=ro`，不用 `immutable=1`（那会关掉锁，写入方并发时读到不一致的数据）。rollback 模式（生产的持仓库就是这种）：源目录不多出任何文件，库文件的字节和 mtime 不变，测试证明。WAL 模式：SQLite 读 WAL 库时必须有 `-shm`，所以源目录里可能多出 `-shm`、`-wal`，这一点写进文档；但 `mode=ro` 不做 checkpoint，库文件本身不改，测试用“写入方崩溃后留下 -wal”的情况证明。
- **S4、S6**：“今天”（悉尼日期）只算一次，`--date` 缺省就是今天；`--date` 早于或晚于今天都是退出码 2，不调用 rclone。测试用 `QM_BACKUP_TODAY` 指定今天。
- **S5**：同一天重跑**不再覆盖当天的有效备份**，也就不再需要“先撤 OK”：
  - 上传之前先列一下当天目录：里面有 OK（不管对得上对不上）→ **新的退出码 10**，什么都不传，当天那份原样；要重做，站长先手动挪走它。
  - 当天目录不存在（rclone 退出码 3）→ 照常上传；
  - 当天目录存在但没有 OK（之前一次失败的残缺目录）→ 照常 sync 过去：它从来没有过 OK，覆盖它不会丢有效备份；
  - 列失败（别的退出码）→ 退出码 4，不上传。
  - 第 0.3 节第 4 步“先撤当天的 OK”由这一条取代。
- **S7**：链目录里没有 `.lock`：**不复制这条链**，日志写“没有 .lock，没有复制”，status.json 的 `skipped` 列出来。写入方第一次写链之前会先建 `.lock`，所以有链没锁说明目录是手动放的。如果上一份备份里有这条链，第 10.2 节第 3 条会报出来。
- **S8**：没配置的类别，日志写“没配置：…”。
- **S9**：Judge 存活的 6 个变异都补测试：
  - M12 umask：日志、status.json 是 600，状态目录 700；
  - M16 轮换时删当天的：有比今天还新的有效备份、`--keep 1` 时当天的那份不删；
  - M17 快照为空：退出码 3；
  - M18 符号链接的用户目录：不跟随、不复制；
  - M20 `mode=ro`：写入方崩溃留下 `-wal` 时库文件不变；
  - M23 日志里出现哈希和大小：泄露检查加上每个源文件和快照文件的 sha256（完整的和前 16 位）以及 4 位以上的字节数。
- **S10**：第 4、5 节的路径是合入 `qmv2-integration` 之后才有的，写明。

### 10.5 退出码（取代 0.4 的表）

| 退出码 | 含义 |
|---|---|
| 0 | 成功 |
| 2 | 参数、配置或环境不对，包括日期不是今天；不调用 rclone |
| 3 | 快照没拿到（复制出错、integrity_check 没过、快照为空）；没有上传 |
| 4 | 上传或核对失败，或者确认不了当天目录的状态；不写 OK、不轮换 |
| 5 | 删旧备份失败（新备份已经好了） |
| 6 | 有 OK 和目录对不上的备份，或读不到 OK：新备份已经好了，没有轮换 |
| 7 | 另一个实例正在运行：什么都没做 |
| 8 | crypt 远端不存在、不是 crypt，或者环境变量里有削弱 crypt 的设置：除了 listremotes 不调用 rclone（环境变量那种连 listremotes 也不调用） |
| 9 | 源头像被重置：新备份已经好了，但这次不轮换（第 10.2 节） |
| 10 | 当天已经有一份带 OK 的备份：什么都没传 |
| 11 | 等源的锁超时（写入方一直占着）：没有上传 |

### 10.6 测试和变异

在上面各条的测试之外：Judge 的 J1（盐被换，连跑几天原盐那份一直在）、J2（链被截空）、J3（换成空库）、J13（用户目录不见）各一条测试；视图链被截短、`head.json` 不见、持仓库变小一半、站长挪走旧备份后轮换恢复；status 的 `counts`。至少新增 10 个变异（去掉 crypt 参数、去掉环境变量检查、去掉盐 / 延续 / 缺文件 / 变空 / 变小各项检查、轮换时不再逐份比对、视图链不备份、不清 shm 残留、持仓库不设截止时间、允许将来的日期、允许覆盖当天的有效备份、没有 .lock 照样复制、不写“没配置”），全部要被测试抓住；之前的变异也重跑一遍。

## 11. 预登记补充三（2026-11-15，Judge 复核 ada1502 不通过之后，先于代码提交）

Judge 报告末尾“复核（ada1502）”一节。本节只增不删；和前面冲突的地方以本节为准。

### 11.1 R1 持仓库被真实路径重建或替换

`HoldingsStore` 发现库不在会新建一个空库（`schema_migrations` 里有版本行，其他表 0 行，大小和原来一样），原来的“变空”“变小一半”都抓不到。改成三条一起做：

1. **只数业务表的行数**：排除 `sqlite_%` 和 `schema_migrations`。
2. **库的出生标记**：`schema_migrations` 里最早版本的 `applied_at`（库第一次迁移的时刻；同一个库永远不变，重建或换库就变）。它是本机的一个时间，只写它的 **sha256**，不写原文。和那份备份的不同 → 迹象 `holdings_replaced`。库里没有 `schema_migrations` 时记 `none`，不比。
3. **自增水位只增不减**：`sqlite_sequence` 里每张表的 `seq`，不能比那份备份的小（这次没有这张表的记录按 0 算）→ 迹象 `holdings_seq_regressed`。只记名字是 `[A-Za-z0-9_]+` 的表。

**这些元数据写在哪**：只写进 OK（OK 本身经 crypt 加密上传），写在文件清单后面，每行以 `meta ` 开头：`meta holdings_rows <业务表行数>`、`meta holdings_birth <sha256 或 none>`、`meta holdings_seq <表名> <seq>`。**日志和 status.json 里不出现这些值**，只出现迹象代码和表名。
- “变空”现在直接用 OK 里的 `holdings_rows` 比；那份备份的 OK 里没有这一行（旧格式）时，照旧下载那份库来数（只数业务表）。
- 所有读 OK 清单的地方都只取第 1 列是 64 位十六进制的行：分类、`--deep` 的比对（原来用 `NF == 3`，会把 `meta holdings_rows 5` 也算进去，要改），以及**文档第 6 节恢复步骤里的 awk**（改成 `awk 'NR > 1 && $1 ~ /^[0-9a-f]{64}$/ {print $1 "  " $3}' OK | sha256sum -c`）。
- 测试：Judge 的 J3b（真的走 `HoldingsStore` 删库重建，3 笔和 40 笔两种）、J3c（换成另一份不空、大小相近的库），结果必须是退出码 9、好备份保留；另外各有一条只靠“业务表变空”“出生标记”“水位回退”才能发现的测试（库里的行被删光、换成更大的另一个库、换回同一个库的旧拷贝），以及旧格式 OK 的下载回退；恢复演练加上 `HoldingsStore` 建的库，按改过的 awk 重跑。

### 11.2 R2 环境变量和 rclone 配置文件

- **拒绝所有 `RCLONE_` 开头的环境变量**：退出码 8，日志只写变量名、不写值，不调用 rclone。cron 不需要它们。
- **明确用哪一份 rclone 配置**：新配置键 `rclone_config`（命令行 `--rclone-config`），缺省是 `~/.config/rclone/rclone.conf`（rclone 在 Linux 上的缺省位置；站长按第 3 节建的就是这一份）。
  - 每次 rclone 调用都带 `--config <这一份>`，不再让 rclone 自己按 `XDG_CONFIG_HOME`、旧的 `~/.rclone.conf` 之类去找。
  - 日志写“rclone 配置文件：<路径>”。脚本只检查这个文件存在（不存在：退出码 8，不调用 rclone），**不读它的内容**。
  - 站长自己的配置文件是正常途径，照常允许。
- 在完全隔离的环境里（`env -i`、临时 HOME、临时配置、只用本地路径）用真 rclone 复现 J15 里没拦住的 7 个变量各自的作用（换口令、换第二口令、换底层位置、关掉文件名加密、改类型、`RCLONE_CONFIG` 指到别的文件、`RCLONE_CONFIG_PASS`）。再在同一个隔离环境里，用一个只记录、再转给真 rclone 的包装程序跑脚本：每个变量都必须退出码 8，并且包装程序没有被调用过一次（不往任何远端传东西）。

### 11.3 P3

- **a**：当天目录列出来没有 OK、准备覆盖之前，再 `rclone cat <当天>/OK` 确认一次：读到了 → 退出码 10；rclone 说不存在（退出码 3、4）→ 照常覆盖；别的错误 → 退出码 4，不上传。
- **b 确认基线**：新选项 `--accept-reset`。
  - **只能在终端里交互运行**：标准输入不是终端时直接退出码 2，什么都不做，所以 cron 不可能触发它；还要站长在提示后输入 `yes`（输入别的就是退出码 9，什么都不改）。
  - 它不上传新东西：要求今天已经有一份有效备份（就是报了退出码 9 的那份；没有就退出码 2，提示先正常跑一次）。下载这份备份（经 crypt 解密），先核对它和自己的 OK 清单一致，再拿它和要比的旧备份比，把迹象（只有代码和路径）列给站长看。
  - 站长输入 `yes`：在状态目录写 `baseline`（内容 `baseline=<今天>`、确认时间、迹象代码），日志写明。之后**早于基线日期的旧备份**删之前不再做重置比对，照常按 keep 轮换；基线日期和以后的备份照旧比对。status.json 加 `baseline` 字段。
  - 迹象检查改成**先查完、再删**：要删的每一份旧备份和上一份都先比完，有任何迹象就一份都不删（原来是删到第一份有迹象的为止）。这样 `--accept-reset` 列给站长的就是全部迹象。
  - 没有任何迹象时运行 `--accept-reset`：日志写“没有需要确认的”，退出码 0，不写基线。
- **c**：测试固定“先用户链、后视图链”的复制顺序（用记录 `cp` 调用顺序的垫片），让“视图链先复制”的变异被抓住。
- **d**：文档写明：W7 个人映射如果是单个 `.jsonl` 文件，脚本按“只追加”查延续；如果实现成每次整个重写，每次都会报 `not_continued:mapping/…`、退出码 9。处理：实现成链目录（配 `mapping` 为目录，按链复制，只追加），或者每次确认后用 `--accept-reset` 接受。
- **e**：第 7 节 `exit_code` 那一行的“（0.4）”改指第 10.5 节（第 7 节不是预登记，代码提交时直接改）。

### 11.4 退出码

第 10.5 节的表不变，补两处含义：
- 2：也包括 `--accept-reset` 不在终端里运行（不调用 rclone），以及 `--accept-reset` 时今天还没有有效备份；
- 8：也包括环境里有任何 `RCLONE_` 开头的变量、rclone 配置文件不存在（都不调用 rclone）。

### 11.5 变异

至少新增 10 个，全部要被测试抓住：行数把 `schema_migrations` 算进去、不比出生标记、不比水位、元数据不写进 OK、`--deep` 不过滤元数据行、环境变量检查只拦原来那几种、不带 `--config`、配置文件不存在也照跑、`--accept-reset` 不要求终端、输入不是 `yes` 也接受、基线不起作用、覆盖前不再 cat 一次、视图链先复制、旧格式 OK 不下载回退。之前各轮的变异也重跑。

## 12. 一次性密钥备份（站长本人手工做，脚本不管）

主控 11-16 对外部评审建议的裁定：
- **CA 私钥不备份**：签完服务器证书就销毁。
- **App 签名 keystore**：除了 D8 说的两份离线 U 盘，再在一个**单独的** crypt 远端上放一份。这个远端的口令**不写进 rclone 配置**，上传时手工输入；这个目录**不参与任何轮换**；上传后马上做一次恢复演练。

这些都是一次性的手工操作，`backup_sensitive_crypt.sh` 不支持、也不碰它们。下面的命令都在 WSL 里执行；`R=/home/lenovo/miniforge3/envs/qm-tools/bin/rclone`。

### 12.1 CA 私钥：签完就销毁

按 D14：**不备份，直接销毁。** `deploy/mobile/user/gen_ca.sh` 的注释和提示、README 第 2 步都已经按这一节改过（第 13.1 节）。
1. 跑完 `gen_ca.sh`，确认 `server.crt`、`server.key` 已经装到网关，用这次的 `ca.crt` 构建的 App 已经装到手机，手机能连上。
2. 销毁 CA 私钥：`shred -u <输出目录>/ca.key`（WSL 自己的 ext4 目录上，`shred` 会先覆写再删除）。不要拷到 U 盘、云盘或任何别的地方。
   - **限定**（第 13.1 节）：在 SSD 上，以及 WSL 的虚拟磁盘（vhdx 文件，底下也是 SSD）上，`shred` 擦不干净，数据仍可能留在盘上，只能算尽力而为。好在 CA 私钥本身用口令加密，没擦干净也用不了。
3. `ls <输出目录>` 确认只剩 `ca.crt`、`server.crt`、`server.key`。
4. 后果：服务器证书到期（D14：2029-02-17）或要改主机名、IP 时，不能再用这把 CA 签。要做三步（第 13.1 节改正；`ca.crt` 是构建时用 `-PqmGwCa=` 打进 App 的，不是在手机上单独装）：
   1. 重新跑 `gen_ca.sh`，生成一整套新的 CA 和服务器证书；
   2. 用新的 `ca.crt` 按装机清单 B1–B3 重新构建 App；
   3. 每台手机重装 App。

### 12.2 keystore 放到单独的 crypt 远端

**为什么用“临时配置”而不用 `--crypt-password`**：`--crypt-password` 的值写在命令行上，同一台机器上谁都能在 `ps` 或 `/proc/<pid>/cmdline` 里看到，敲进去还会进 shell 历史。下面的写法里，这个 crypt 远端只以环境变量的形式存在于**一个终端**里：
- 口令用 `read -rs` 读（不回显、不在命令行上）；
- 再通过管道交给 `rclone obscure -`（从标准输入读口令），不出现在任何命令行里；
- 不写进任何文件，终端一关就没了；
- 这个终端先关掉历史记录。

底层用现有的 `gdrive` 远端（它在 rclone 配置里，只有 Drive 的授权，没有这个 crypt 的口令），放在一个新目录 `gdrive:quantmind_keys_crypt`。它和 `quantmind_sensitive`、`quantmind_coldstore` 都分开，两个备份脚本都不会碰它，所以不会被轮换。

**口令**：另起两个口令（和 `gdrivecrypt` 那两个不同），足够长，**写在纸上和 U 盘放在一起离线保存**。下面要输入两次：上传一次，恢复演练再从纸上抄一次。按 D14，两个口令还要记进一个**不属于 Google 账号体系**的密码管理器，加上这份纸质的。

1. 准备要传的文件（在内存文件系统里，权限 700）：
   ```
   install -d -m 700 /dev/shm/qm_keys
   cp /mnt/d/qm_keys/qmm-release.p12 /mnt/d/qm_keys/qmm-release.p12.cert.pem /dev/shm/qm_keys/   # 换成你实际的 keystore 路径
   (cd /dev/shm/qm_keys && sha256sum * > SHA256SUMS && cat SHA256SUMS)                               # 把这几行 sha256 也抄在纸上
   ```
2. 开一个**新的**终端，只做这件事：
   ```
   set +o history
   umask 077
   R=/home/lenovo/miniforge3/envs/qm-tools/bin/rclone
   read -rsp '密钥备份口令一：' P1; echo
   read -rsp '密钥备份口令二：' P2; echo
   export RCLONE_CONFIG_QMKEYS_TYPE=crypt
   export RCLONE_CONFIG_QMKEYS_REMOTE=gdrive:quantmind_keys_crypt
   export RCLONE_CONFIG_QMKEYS_FILENAME_ENCRYPTION=standard
   export RCLONE_CONFIG_QMKEYS_DIRECTORY_NAME_ENCRYPTION=true
   export RCLONE_CONFIG_QMKEYS_PASSWORD="$(printf '%s' "$P1" | "$R" obscure -)"
   export RCLONE_CONFIG_QMKEYS_PASSWORD2="$(printf '%s' "$P2" | "$R" obscure -)"
   unset P1 P2
   ```
   `printf` 是 shell 自带的命令，口令不会出现在任何进程的命令行里。环境变量只有你自己和 root 能读到（`/proc/<pid>/environ`）。
   **注意（第 13.2 节 P3-5）：`rclone obscure` 不是加密**，只是混淆。同一个用户运行 `rclone reveal <那个值>` 就能还原出口令。所以：这个终端只做这一件事，不在里面跑别的程序；上传和演练一做完就**立刻关掉这个终端**，环境变量随之消失。
3. 上传，按日期放一个目录，以后**不删、不覆盖**：
   ```
   "$R" copy --crypt-no-data-encryption=false /dev/shm/qm_keys qmkeys:keystore/2026-11-16
   "$R" cryptcheck --crypt-no-data-encryption=false /dev/shm/qm_keys qmkeys:keystore/2026-11-16 --one-way
   ```
   `cryptcheck` 应报全部一致。`--crypt-no-data-encryption=false` 保证内容一定加密（第 10.3 节）。
4. 看一眼底层：`"$R" lsf -R gdrive:quantmind_keys_crypt` 应当全是乱码名字。乱码名字只说明文件名加密了；内容加密由第 3 步的参数保证。
5. 关掉这个终端（环境变量随之消失）。

### 12.3 恢复演练（上传后马上做一次）

目的是证明**纸上抄的两个口令**能把它解开，所以要在一个新终端里重新输入，而不是沿用上传时的那个终端。

1. 开一个**新的**终端，重复 12.2 第 2 步，这次照着纸上的口令输入。
2. 下载到另一个内存目录并核对：
   ```
   install -d -m 700 /dev/shm/qm_keys_restore
   "$R" copy --crypt-no-data-encryption=false qmkeys:keystore/2026-11-16 /dev/shm/qm_keys_restore
   cd /dev/shm/qm_keys_restore && sha256sum -c SHA256SUMS                         # 每行都是 OK，并且和纸上抄的 sha256 一致
   cmp /dev/shm/qm_keys_restore/qmm-release.p12 /mnt/d/qm_keys/qmm-release.p12 && echo 和原件逐字节相同
   ```
3. 确认 keystore 口令还能打开它，证书指纹和原来的一样：
   ```
   openssl pkcs12 -in /dev/shm/qm_keys_restore/qmm-release.p12 -nokeys -clcerts | openssl x509 -noout -fingerprint -sha256
   openssl x509 -in /dev/shm/qm_keys_restore/qmm-release.p12.cert.pem -noout -fingerprint -sha256
   ```
   第一条会提示输入 **keystore 口令**（这是 keystore 自己的口令，不是 crypt 的口令；只在提示时输入，不写在命令行上）。两行指纹要相同，也要和 `gen_keystore.ps1` 当时打印的 SHA-256 指纹相同。
4. 清理：`rm -rf /dev/shm/qm_keys /dev/shm/qm_keys_restore`，关掉终端。
5. 在纸上记下：上传日期、远端目录 `qmkeys:keystore/<日期>`、底层位置 `gdrive:quantmind_keys_crypt`、`SHA256SUMS` 的内容、演练通过的日期。

**注意**：
- 这个 crypt 远端只存在于那一个终端里。`backup_sensitive_crypt.sh` 发现环境里有 `RCLONE_` 变量会拒绝运行（第 11.2 节）。所以不要在那个终端里跑备份脚本；cron 也不会继承这些变量。
- 不要把 `RCLONE_CONFIG_QMKEYS_*` 写进 `~/.bashrc`、任何脚本或 rclone 配置。
- 换 keystore（一般不会）时，按日期新建一个目录再传一份，旧的不删。
- 第 12.2、12.3 节依赖的两种 rclone 行为，在完全隔离的环境里（`env -i`、临时 HOME、空的临时配置、只用本地路径）用真 rclone v1.75.2 核实过：
  - `rclone obscure -` 能从标准输入读口令；
  - 只用 `RCLONE_CONFIG_QMKEYS_*` 环境变量定义的 crypt 远端能上传，`cryptcheck` 一致，底层没有明文、也没有明文文件名；
  - 重新输入同样的两个口令能下载回来、逐字节相同；口令不对时什么都列不出来。
  - 探针和输出：`~/c3_scratch/cr5_rc_keys.sh`、`cr5_rc_keys.out`。

## 13. 预登记补充四（2026-11-16，Judge 复核 72904ce 有条件通过之后，先于代码和文档修改提交）

Judge 报告末尾“复核（72904ce）”一节。本节只增不删；和前面冲突的地方以本节为准。

### 13.1 合入条件 C1：CA 私钥按 D14 处理（只改文档和提示文字）

D14：CA 私钥不备份，网关和手机走通后 shred 销毁；到期或地址变了就重建 CA、重装 App。下面这些地方还写着“离线备份”，统一改掉，并引用 D14 和本文第 12.1 节：
- `deploy/mobile/user/gen_ca.sh`：文件头 `ca.key` 那一行注释、结尾打印的“现在就离线备份”提示、输出文件已存在时的提示里“先把旧的离线备份”的说法。**只改注释和提示文字，脚本逻辑不动**；改完跑 `tests/v2/test_install_prep.py` 里 gen_ca 的测试。
- `deploy/mobile/user/README.md`：第 2 步（离线备份再删）、第 3 步的示例记录（“CA 私钥只在 U 盘甲和加密盘乙上”）。同一份 README 里另外两处也一起改：“以后重新签发服务器证书时要用到 `ca.key`”和产物表里 `ca.key` 的说明。
- 改成的意思：不备份；网关和手机都走通后 `shred -u` 销毁；`shred` 在 SSD 和 WSL 的 vhdx 上擦不干净，只能算尽力而为（CA 私钥有口令，没擦干净也用不了）；到期或地址变了：重新生成 CA → 用新的 `ca.crt` 重新构建 App（B1–B3）→ 每台手机重装 App。
- 本文第 12.1 节：第 2 步补上 `shred` 的这个限定；第 4 步改成“重新生成 CA → 用新的 `ca.crt` 重新构建 App → 每台手机重装 App”（`ca.crt` 是构建时用 `-PqmGwCa=` 打进 App 的，不是在手机上单独装）。
- `docs/v2/judge/INSTALL-PREP.md` 是历史复核记录，不改。

### 13.2 P3

- **P3-1**：`--accept-reset` 的提示里，除了迹象，还列出**输入 yes 之后会马上删掉的备份日期**（不可恢复）；没有要删的就写“不会删任何备份”。
- **P3-2 基线的校验**：读基线文件时，下面任何一种都**不用这份基线**，记迹象 `baseline_invalid`，日志写明是哪一种，这次不轮换，退出码 9：
  - 日期格式不对；
  - 基线日期晚于今天；
  - 基线日期早于最早一份现存的有效备份；
  - 文件里记的目的地和这次的不同（见 P3-3）。
  - 基线文件改成记：`baseline=`、`written_at=`（写入时间）、`dest=`（目的地）、`reasons=`。
  - 为了不让正常的基线将来变成“早于最早一份”而一直报 9：轮换之后，如果基线之前的备份都已经删光了（基线日期不晚于剩下最早的那份），这份基线就没有用了，脚本把基线文件删掉，日志写明。
- **P3-3 基线按目的地区分**：基线文件名带上目的地的哈希（`baseline.<sha256(dest) 前 16 位>`），文件里还记着 `dest=`，读的时候核对。不同 `--dest-path`、`--remote` 各用各的基线。
- **P3-5**：第 12.2 节写明：`rclone obscure` 不是加密，同一个用户用 `rclone reveal` 就能还原环境变量里的口令；演练做完立刻关掉那个终端，那个终端里不跑别的程序。顺带按 D14 写明两个口令记在不属于 Google 账号体系的密码管理器里，另加一份纸质。
- **P3-6 测试钩子**：和账本备份（v2/ledger-drive-backup 的 7178cfb、81095c2）一致。`QM_RCLONE`、`QM_PY`、`QM_CRYPT_BACKUP_STATE_DIR`、`QM_BACKUP_TODAY`、`QM_CRYPT_TMP` 只在 `QM_BACKUP_TEST=1` 时生效。
  - 正式运行（没有设 `QM_BACKUP_TEST`）时设了其中任何一个：退出码 2，日志写出变量名，什么都不做；
  - `QM_BACKUP_TEST` 设成别的值（包括空值）：退出码 2；
  - 开始的那行日志和 status.json 写明实际用的“今天”（`today`）和生效的钩子（`test_hooks`）；
  - `QM_BACKUP_LOCK_WAIT` 是正式运行也能调的参数，不算钩子。
  - 退出码 2 的检查在拿锁、建快照目录和任何 rclone 调用之前。
- **P3-7**：第 6 节的恢复命令加上 `--config ~/.config/rclone/rclone.conf` 和 `--crypt-no-data-encryption=false`。
- **补测试**：
  - N15：普通运行（不带 `--accept-reset`）在伪终端里、有重置迹象、输入 `yes`：仍然退出码 9，不写基线，什么都不删；
  - P19：`--accept-reset` 要把所有迹象都列出来：迹象分别来自上一份和更早的一份时，两种都要出现在提示里；
  - 以及 P3-1、P3-2、P3-3、P3-6 各自的测试。
- **变异**：至少新增 8 个，全部要被抓住（普通运行也走确认提示、查到第一处迹象就停、提示里不列要删的日期、不查基线的日期格式 / 晚于今天 / 早于最早一份 / 目的地、基线不按目的地分文件、不删已经没用的基线、测试钩子在正式运行里也生效、`QM_BACKUP_TEST` 不是 1 也照跑、status 里不写 today 和 test_hooks）。之前各轮的变异重跑。重测试和变异不在悉尼时间 00:30–05:00、11:15–12:35 跑。

## 14. 预登记补充五（2026-11-16，Judge 复核 fb90cb9 通过后的 N1–N6，先于代码提交）

Judge 报告：`外援产出/QuantMind手机App_Judge_D8加密备份_复核_20261116.md`。本节只增不删；和前面冲突的地方以本节为准。

### 14.1 N1 基线伪造还剩两种写法

**如实说明**：上一轮 Judge 建议的是“基线日期**不等于任何一份现存有效备份的日期**时不用它”，第 13.2 节 P3-2 却写成了“基线日期**早于最早一份**有效备份时不用它”，代码照第 13.2 节实现。这个替换正是下面第二种写法没被拦住的原因。本节改回 Judge 的原建议，并再加一条。

两种还能绕过的手写基线（Judge 探针 K4a、K4b）：基线日期写成**今天**；或者写成**上一份备份之后的空档日**。比对时会跳过早于基线的所有备份，上一份也被跳过，换盐就看不出来，原盐备份被悄悄轮换掉。

加两条检查，任一不满足就记 `baseline_invalid`、不用这份基线、不轮换、退出码 9：
1. **普通运行（不带 `--accept-reset`）时，基线日期必须早于今天。** 正常的基线只由 `--accept-reset` 写成当天日期；当天再跑普通运行会因为已有 OK 以退出码 10 结束，走不到比对。所以普通运行走到比对时，合法的基线一定早于今天。
2. **基线日期必须等于某一份现存有效备份的日期。** `--accept-reset` 要求当天已有有效备份才写基线，合法的基线一定对应一份备份。

“早于最早一份有效备份”的检查保留（它是第 2 条的特例，留着是为了日志能说清原因）；在它命中时不清空 `BASELINE` 的变异（Judge 的 X10）是等价变异：这时没有任何备份早于基线，跳过不了什么，只差 status.json 的 `baseline` 字段。文档第 8 节注明。

文档写明：基线文件没有防伪，能写状态目录的人就能写它；上面这些检查只是让手写的基线最多写成上一份的日期，而上一份照样会被比对。

测试：K4a（基线等于今天）、K4b（基线是空档日），各一条，结果必须是退出码 9、原盐备份一份不删；先证明它们在 fb90cb9 上失败（退出码 0、备份被删）。

### 14.2 N2 gen_ca 测试的偶发失败（只改测试）

根因（Judge 已复现）：openssl 先打印提示、再关回显；测试的伪终端驱动 `_gen_tty` 一看到提示就写口令，偶尔抢在关回显之前，口令被回显进输出，`PHRASE not in out_text` 失败。

改法和网关分支 GW-D7 的 `test_install_prep`（e11838f 及之后）一致，并且更严：
- 写口令之前，从伪终端主端读 `termios` 的 `ECHO` 位，等回显**连续关着 0.5 秒**（和 GW-D7 相同：只“关了一下”就写，会放过“关了又开再读”的程序）；最多等 5 秒。
- **等不到就判失败**：杀掉子进程，测试失败，说明“回显没有关”。GW-D7 是等不到也照样写、靠回显让断言失败；这里直接失败，不写口令，更严。
- 新增一条测试：用一个假 openssl（PATH 里的垫片，只在测试的临时目录）分三种行为：先关回显再读（正常）、一直不关回显、关 0.2 秒又打开再读。后两种必须让驱动判失败；第一种必须通过、口令不出现在输出里。先证明它在 fb90cb9 的驱动上失败。
- 改完后把 `test_gen_ca_outputs_formats_permissions_and_encrypted_ca_key` 钉在一个核上（`taskset -c 0`）跑 40 次，必须 0 失败。

### 14.3 N3 测试缺口

让 Judge 存活的 3 个变异变红，第 4 个注明是等价变异：
- X01（基线文件没有 `dest=` 行时不查目的地）：坏基线的参数里加一个只有 `baseline=` 一行的文件；
- X02（提示里多列日期）：提示里“会马上删掉这些备份”那一行，断言改成**整行匹配**，不再是子串；
- X04（`QM_BACKUP_TEST` 以 1 开头就放行）：取值里加 `11` 和 `1x`；
- X10：等价变异，见 14.1，写进文档第 8 节。

### 14.4 N4 文档残留

按 D14 改，并指向第 12 节：
- `deploy/mobile/user/README.md` “常见错误”表里“确认旧文件已经离线备份”那一行；
- 本文第 12.1 节开头“`gen_ca.sh` 文件头和 README 里写的是‘离线备份’”那句（已经过时）；
- 本文开头的 D8 表里“私有 CA 私钥：只放离线 U 盘（两份）”：加注“已由 D14 改：CA 私钥不备份；keystore 见第 12 节”。
- 改完全文搜“U 盘”和“离线备份”，确认没有别的和 D14 冲突的残留（keystore 放两份 U 盘仍然是 D14 认可的，不算残留）。

### 14.5 N5 手动删到基线当天以后一直退出码 9

- 文档第 7 节不再叫“基线文件被手工改坏”，改成写清楚**怎么会走到这里**（站长手动删掉了基线当天的备份，或者基线当天及更早的备份；或者基线文件被手工改过）、**表现**（每天退出码 9、`baseline_invalid`、不轮换）、**怎么恢复**（确认现在的数据是对的之后，在终端里跑一次 `--accept-reset`）。
- `--accept-reset` 提示写“输入 yes 之后不会删任何备份”时，补半句：确认之后，基线之前的这些备份以后会在轮换时**不经比对**就删掉。测试断言这半句。

### 14.6 N6 两个小问题

- 状态目录里有旧文件名 `baseline`（078faf0 那一版写的，不按目的地区分）时，日志写一行提示：发现旧格式的基线文件、不再使用、确认不需要后请删掉或重新确认。不再悄悄忽略。测试断言这一行。
- status.json 的 `reset` 去重：同一个代码只出现一次。测试断言。

### 14.7 证据和变异

- 每条新测试先在 fb90cb9 的脚本（N2 是 fb90cb9 的驱动）上跑一次，证明会失败；N3 的三条测试在 fb90cb9 上本来就通过（行为是对的），证据是它们让对应的变异变红。
- 变异：Judge 新做的 10 个（X01–X08、X10、X11），加上自己这一轮的（去掉“早于今天”、去掉“等于某份备份”、去掉旧文件名提示、`reset` 不去重、提示不写“不经比对”的半句），以及第 13 节的 T 系列重跑。重测试和变异经 `~/c3_scratch/heavy_run.sh`，不进悉尼时间 00:30–05:00、11:15–12:35。

## 15. 预登记补充六（2026-11-17，Judge 复核 750b528 通过后的 N7–N10，先于代码提交）

Judge 报告末尾“复核（750b528）”一节。本节只增不删；和前面冲突的地方以本节为准。

### 15.1 N7 还有两种伪造基线的写法

Judge 的 F1/G2 和 F2：
- **F1/G2**：基线写成今天，站长照日志提示跑 `--accept-reset`。“普通运行时基线不能是今天”只在普通运行里查，`--accept-reset` 把它当成合法基线，比对时跳过所有更早的备份：不弹提示就删了原盐备份（keep 1），或者把伪造的基线留下、第二天删（keep 9 → keep 1）。
- **F2**：基线写成换盐后第一份（被退出码 9 拦下、但已经上传的那份新盐备份）的日期。这一天确实有一份有效备份、早于今天，能过所有检查；上一份照样比对，但它本身就是新盐，比不出变化。

改法：
1. **`--accept-reset` 不再借用已有的基线来跳过比对。** 它每次都和上一份、以及每一份要删的备份比，有迹象就列出来，要求输入 `yes`。已有的基线文件（不论对不对）在 `--accept-reset` 里只用来报 `baseline_invalid`（它不对的时候），不用来跳过。代价：同一天第二次确认时要再回答一次 `yes`。
2. **基线绑定到那一份备份本身。** `--accept-reset` 写基线时，多记一行 `ok_sha256=`：今天那份备份的 OK 记号（`--accept-reset` 已经把它下载回来核对过）的 sha256。OK 里有写入时间和整份文件清单，每份备份都不一样。
   - 普通运行读回基线时，分类那一步已经把每份带 OK 的备份的 OK 读回来了；拿基线日期那一份的 OK 算 sha256，和 `ok_sha256` 比。没有这一行、或者对不上：`baseline_invalid`，日志写明“基线文件记的那份备份的标识和它现在的 OK 对不上（不是 `--accept-reset` 写的，或者那份备份被换过）”，退出码 9，不轮换。
   - 这样 F2 那种只写日期的伪造会被拦下。**但这不是防伪**：能写状态目录的同一个用户，也能用同一份 rclone 配置读到那份 OK、算出 sha256，照样伪造。真正的防伪需要一个他拿不到的密钥，这里没有。
   - 078faf0 到 750b528 写的基线文件都没有 `ok_sha256` 行，现在一律判 `baseline_invalid`；脚本没有上线，没有真实的旧文件，影响只是重新确认一次。
3. **文档如实改写**：第 7 节里“只能让手写的基线最多写成上一份备份的日期，而上一份照样会被比对”这句不对（F2 就是反例）。改成：能写状态目录的人，可以伪造基线让脚本跳过比对、把旧备份轮换掉；这和他能直接用同一份 rclone 配置删掉远端备份是同一级别的风险。基线的各项检查（包括 `ok_sha256`）只防手误和随手伪造，不防有意的同用户攻击。
- 测试：F1（伪造基线等于今天，站长跑 `--accept-reset`、回答 no）：必须弹提示、列出 `salt_changed`，退出码 9，一份不删；F1 的 keep 9 变体（G2）回答 yes 之后，基线是新写的、带正确的 `ok_sha256`，原来的伪造不再起作用；F2（伪造基线等于换盐后第一份的日期，没有 `ok_sha256`，以及 `ok_sha256` 写错）：退出码 9，一份不删。先证明它们在 750b528 上失败。

### 15.2 N8 两个存活的变异

- **J1**（基线当天那份也跳过比对）：测试——确认（keep 2，基线 11-17）之后，11-18 又换一次盐：必须退出码 9，11-16、11-17 都不删。
- **Y2**（残缺或无效的目录也能当基线）：两条测试——基线写成一个残缺目录（没有 OK）的日期：退出码 9、一份不删；基线写成一份无效备份（OK 和目录对不上）的日期，`ok_sha256` 就填那份 OK 的 sha256：退出码 6（有无效备份时优先报 6），`reset` 里必须有 `baseline_invalid`，一份不删。第二条是 Y2 能被抓住的那一条：有了 `ok_sha256` 之后，只有“目录带 OK 但无效”时绑定才可能对上。

### 15.3 N9 “会马上删掉”那一支的提示

- 那一支也补半句：如果这次删完之后还剩早于基线的旧备份，提示里列出它们，说明它们以后轮换时会不经比对就删掉，例如“……：2026-11-14 2026-11-15；另外 2026-11-16 以后轮换时会不经比对就删掉”。不剩的时候这一行不变。
- 测试：Judge 的 G1（keep 2，11-14、11-15、11-16 三份旧备份，换盐后确认），整行匹配。

### 15.4 N10 keystore“不放云盘”

- `deploy/mobile/user/README.md` 第 42 行、`deploy/mobile/user/gen_keystore.ps1` 第 163 行的提示：改成“不要把明文放云盘；按 D14 放两份 U 盘，另在单独的 crypt 远端放一份加密副本，见 `docs/v2/sensitive_crypt_backup.md` 第 12 节”。`gen_keystore.ps1` 只改这一处提示文字，逻辑一行不动；改完跑 `tests/v2/test_install_prep.py` 里 ps1 的静态检查。

### 15.5 证据和变异

- 新测试先在 750b528 上跑，证明会失败（F1、F2、G1；J1 和 Y2 那三条在 750b528 上的行为本来是对的，证据是让 J1、Y2 变红）。
- 变异：Judge 的 5 个（J1、J5、Y1、Y2，加上 X02 这一轮的重放；J5 是 Judge 认为不记为问题的前缀匹配，照样跑一遍记结果），加上自己的：`--accept-reset` 仍借用已有基线、不比 `ok_sha256`、`--accept-reset` 不写 `ok_sha256`、“会马上删掉”那一支不写剩下的旧备份。重测试和变异经 `heavy_run.sh`，不进悉尼时间 00:30–05:00、11:15–12:35。

## 16. 预登记补记（2026-11-20，Judge 复核 220c723 通过后的 N11，先于测试提交）

Judge 报告末尾“复核（220c723）”一节。本节只增不删。

- **N11**：Judge 的变异 K2（`--accept-reset` 只在基线**等于今天**时才不借用旧基线；基线更早时照样借用来跳过比对）存活。现在的代码是对的（第 15.1 节第 1 条：`--accept-reset` 每次都比），只是测试只覆盖了“基线等于今天”的情况。
- 只加一条开发测试，照 Judge 的探针 H4 写：11-15、11-16 原盐备份；换盐，11-17 退出码 9，`--accept-reset` 确认（基线 11-17）；11-18 正常；再换盐，11-19 退出码 9；然后 11-19 跑 `--accept-reset`（keep 1，回答 no）。断言：
  - 日志写“已有的基线 2026-11-17 不用来跳过比对”；
  - 和**基线之前**的 11-15、11-16，以及基线当天 11-17 都照样比对了（日志里各有一行“重置迹象（和 <日期> 那份比）”）；
  - 提示里列出要删的四份（11-15 到 11-18）；回答 no：退出码 9，一份不删。
- 不改脚本。证据：新测试在 220c723 的脚本上通过；加上 K2 后变红。测试和 K2 都等悉尼时间 05:00 以后再跑（现在是禁跑时段），专属测试经 `heavy_run.sh`。

## 17. 预登记补记（2026-11-20，Judge 复核 07d9964 通过后的 N12，先于测试提交）

Judge 报告末尾“复核（07d9964，N11）”一节。本节只增不删。

- **N12**：Judge 的变异 L2（`--accept-reset` 只在基线**不是上一份**时才不借用；基线恰好就是上一份备份时照样借用、跳过更早的比对）存活。第 16 节那条测试里，基线（11-17）和上一份（11-18）不是同一天，抓不到它。
- 只改测试：把第 16 节那条测试参数化，加一个场景——11-17 确认基线之后，11-18 直接换盐，当天先跑普通备份（退出码 9，11-18 的备份已上传），再跑 `--accept-reset`（keep 1，回答 no）。这时上一份就是基线 11-17。断言：和 11-15、11-16、11-17 都比对过（日志里各有一行“盐和 <日期> 那份的不一样”），提示整行列出要删的 11-15、11-16、11-17，退出码 9，一份不删。原来的场景保留。
- 不改脚本。证据：新场景在 07d9964 的脚本上通过，加上 L2 后变红；crypt 和 install-prep 回归经 `heavy_run.sh`，在悉尼 11:15 前结束（排不上就等 12:35 以后）。
