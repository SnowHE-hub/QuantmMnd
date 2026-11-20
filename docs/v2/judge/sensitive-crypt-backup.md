<!-- 代录说明：本文件由主控从 外援产出/QuantMind手机App_Judge_D8加密备份_20261115.md 与 QuantMind手机App_Judge_D8加密备份_复核_20261116.md 原样代录（2026-11-20），含首审与全部复核轮次；结论以文末最后一节“复核（84cfeb6，N12）”为准：通过，可以合入。 -->

# Judge 复核：D8 敏感数据加密备份脚本（2026-11-15）

- 复核对象：分支 `v2/sensitive-crypt-backup`，提交 6b50c91、144d4c6（文档预登记）、d9c83be（脚本 + 测试）。
- Judge 工作树：`~/c3_scratch/judge_crypt/wt`（detached 在 d9c83be）。探针、变异脚本都在工作树外：`~/c3_scratch/judge_crypt/probe/test_judge_probe.py`、`~/c3_scratch/judge_crypt/mut.sh`、`~/c3_scratch/judge_crypt/rc_probe*.sh`。
- 依据：主控裁决补充 20261115 的 D8（Read 原文）；账本备份 P3-A 的教训。
- 结论只来自本人读的代码、本人跑的测试和本人做的变异。开发的说明只作索引，不作证据。

## 结论：不通过

开发者自己的 51 个测试全过，我做的 23 个变异里有 17 个被抓住，6 个存活，都是测试缺口，归到 S9。P3-A 本身修好了：残缺目录不会被自动删，过去的日期会被拒绝，判定对不上之前会再列一次，S9、S10 也都复现过。口令、日志、status.json 的处理和锁协议也都没问题。

不通过是因为三个 P2：

1. **B1 视图链没有任何备份**。它不只是盐的配套：现在用户链开关还没开，站长在个人页面上（pv: 编号）记的动作就写在 `views/chain.jsonl` 里；用户链的 verify 也要靠它。明文账本备份不带它，这次的加密备份也不带它。
2. **B2 保留轮换会悄悄删掉唯一一份好备份**。盐被换掉、用户链被截空、持仓库被换成空库、用户目录整个不见了，这些情况脚本都当作正常备份，全程退出码 0；过了 keep 份以后，最后一份好的就被删了。这和 P3-A 是同一类问题，只是走的是“保留份数”这条路。
3. **B3 “不是 crypt 就不传”这道关可以被绕过**。crypt 远端设了 `no_data_encryption = true`，或者环境里有 `RCLONE_CRYPT_NO_DATA_ENCRYPTION=true`，类型照样是 crypt，cryptcheck 照样通过，结果明文传上 Drive。我在隔离环境里用真 rclone 证实了这一点，也证实了一个命令行参数就能堵住。

三项改起来都不大，改完再复核一次就行。

---

## 一、阻塞项（P2）

### B1（P2）D8 覆盖缺口：`views/chain.jsonl`（视图链）没有任何备份

**看了哪些代码：**
- `quantmind/v2/decision_ledger/__main__.py` 第 133–150 行，`cmd_act`：用户链开关（`QM_DECISION_USER_CHAIN`）没开时，`--item pv:…` 的动作写进视图链（`target, d = vchain, …`）。也就是说，开关打开之前，站长在个人页面上记的动作**只存在**视图链里。按内容算，它就是 D8 说的“用户链”。
- `users.py` 第 597–606、629 行，`verify_user`：用户链的 verify 要用视图链里的 view 摘要（`ext_views`）。`chain.py` 第 503–509 行：`pv:` 动作在 `ext_views` 里找不到对应摘要，就报“用户动作指向账本里没有的决策”。
- `views.py`：盐只用来复算视图链里记的 HMAC 摘要。只备份盐、不备份视图链，盐就没有可以核对的对象。
- `scripts/v2/backup_ledger_drive.sh` 第 112–114 行：明文账本备份只带 `chain.jsonl`、`head.json`、`status.json`、`replay_t052/`，不带 `views/`。`users.py` 第 75 行写着 views/ 不进备份（W1）。所以视图链现在两边都不备份。
- 这次的脚本：配置键只认 8 个（第 68 行），没有视图链这一项；写一个新键会被当成“不认识的键”，退出码 2。

**复现（J8）**：用真的 `Chain` 类建一条合成视图链（一个 view 事件）和 u01 用户链（一条指向那个 pv: 编号的 user_action），备份后按文档第 6 节恢复：
- 恢复出来的盐、`chain.jsonl`、`head.json` 和源逐字节一致，`sha256sum -c` 全部 OK，`load_salt` 也能读；
- `verify_user(…, view_rows=原视图链)` → `ok=True`；
- `verify_user(…, view_rows=[])`，也就是整机丢失、视图链没有备份时 → `ok=False`，报“第 1 行：用户动作指向账本里没有的决策”。

**判断**：视图链属于 D8 第二档（用户链）。丢了它，开关打开前站长的个人动作全部丢失，恢复出来的用户链也过不了 verify，盐备份就失去了用处。**应该补上**：加一个键（比如 `views_dir`），按 `copy_chain` 的方式拿 `.lock` 共享锁，复制 `chain.jsonl` 和 `head.json`，补测试和文档。如果主控明确裁定视图链不备份，这一项可以降级，但要在文档里写清这个后果。

### B2（P2）保留轮换会把唯一一份好备份删掉：源被替换或截短时毫无提示

脚本把“OK 清单和目录对得上”当作有效备份的唯一标准，从不拿这次的快照和上一份有效备份比。第 9 节说账本那种“延续”判断不适用于盐和持仓库，但它只讨论了残缺目录，没有讨论保留轮换。实际上：
- 盐**永远不该变**，这是最容易检查的不变量；
- 用户链是只追加的，这次的 `chain.jsonl` 前 N 字节（N 是上一份 OK 清单里记的大小）的 sha256，应该等于上一份 OK 清单里记的 sha256。上一份的 OK 在分类时已经读回 `$TMP/ok_$d` 了，**不用下载数据**就能比；
- 何况 `views.load_salt(create=True)` 在盐不见了的时候会悄悄新建一个，`HoldingsStore.__init__`（`holdings/store.py` 第 298 行）在库不见了的时候也会新建一个空库。这两种“源被换掉”的情况都是代码里本来就有的路径。

**复现（合成目录 + 假 rclone，都是退出码 0）：**
- J1：11-16 用原盐备份，之后把盐换掉，11-17、11-18 各跑一次，`--keep 2` → 原盐所在的 11-16 被删，Drive 上已经找不到原盐；日志里一句和盐有关的提示都没有。
- J2：把 u01 的 `chain.jsonl` 截成空文件、删掉 `head.json`，`--keep 1` → 退出码 0，带完整链的那份被删。
- J3：把持仓库换成只有表结构的空库，`--keep 1` → 退出码 0，旧库被删。
- J13：`users_dir` 下的 u01、u02 都移走 → 退出码 0，status.json 的 `items` 里**还写着** `users`，但备份里一个用户文件都没有，旧备份照删。

**要求**：至少做到这三条。① 盐的 sha256 和上一份有效备份不同；② 某条链不是上一份的延续（按上面说的前缀比较）或者整条消失；③ 某一类，或者某个 `u\d\d`，上一份有、这一份没有。出现任何一种：新备份照传，但**这次不轮换**，status.json 加标记，退出码用 6 或者新开一个，日志说清是哪一类（只写类别名）。持仓库至少在文件变小很多（比如小于上一份的一半，大小从上一份 OK 清单里取，不写进日志）时同样不轮换。另外，status.json 里按类别写文件个数（个数不算敏感），J13 这种情况就能被健康摘要发现。

### B3（P2）类型检查可以被绕过：`no_data_encryption` 让 “crypt” 远端传明文

脚本第 155–158 行只看 `listremotes --long` 里的类型是不是 `crypt`。我在隔离环境里用真 rclone（v1.75.2）核实了下面几点。隔离方式：`env -i`，临时 HOME，临时 `RCLONE_CONFIG`，只用本地路径，不联网，不读真实配置，也不碰 Drive。具体做法见 `~/c3_scratch/judge_crypt/rc_probe.sh` 和 `rc_probe2.sh`。
- `rclone help backend crypt` 列出了 `no_data_encryption`（环境变量 `RCLONE_CRYPT_NO_DATA_ENCRYPTION`），作用是不加密文件内容；
- `no_data_encryption = true` 的 crypt 远端，在 `listremotes --long` 里照样显示 `crypt`，上传后底层目录里能直接 grep 到明文 `PLAINMARK 987654.32`，`cryptcheck` 也返回 0（“1 matching files”）；
- 普通 crypt 远端，只要环境里有 `RCLONE_CRYPT_NO_DATA_ENCRYPTION=true`，上传的也是明文。脚本不清理环境变量；
- **一个参数就能修**：`--crypt-no-data-encryption=false` 在命令行上的优先级高于配置文件和环境变量。实测同样两种情况下底层都是密文（明文文件数为 0）。

alias、union 包着的远端，名字前缀相同的远端，大小写不同的 `Crypt`：脚本一律退出码 8，并且除了 `listremotes` 没有别的调用（J12）。这几种不会漏，绕过只发生在 crypt 自己的这个选项上。

**要求**：`rc()` 给每次调用都加上 `--crypt-no-data-encryption=false`；并在文档第 3 节第 9 步加一条：`rclone lsf gdrive:quantmind_crypt` 只能证明文件名加密了，确认不了内容加密了。最好再加一个测试，断言每一次 rclone 调用都带着这个参数。

---

## 二、建议项（P3）

| 编号 | 问题 | 复现或依据 | 建议 |
|---|---|---|---|
| S1 | 进程被 kill -9 以后，明文快照留在 `/dev/shm`，下一次运行也不清 | J5、J5b：在 sync 中途 `killpg SIGKILL`。残留目录权限 700，里面是盐、链、持仓库（含合成金额 987654.32）的明文，加上 `sqlite.err`、`deletefile.err`；下一次运行退出码 0，残留还在。WSL 不重启，`/dev/shm` 就一直在 | 拿到 `run.lock` 以后（这时不可能有别的实例在跑），先删掉 `$tbase/qm_sensitive_backup.*` 里属于自己的旧目录 |
| S2 | 持仓库快照可能一直卡住：有写入方长时间拿着写锁时，`timeout=30` 不起作用 | J9c：写入方 `BEGIN EXCLUSIVE` 拿着锁 75 秒，备份一直等到锁放开才以退出码 0 结束，并没有在 30 秒时退出码 3。原因是 Python 的 `Connection.backup` 遇到 BUSY 会无限重试；这期间 `run.lock` 一直被占着 | 给 Python 加 `timeout` 包装，或者用 `pages` + `progress` 自己设截止时间，超时就退出码 3 |
| S3 | 源库是 WAL 模式时，`mode=ro` 仍会在源目录里建 `-shm`、`-wal` | J9a：WAL 库干净关闭以后跑一次，源目录多出 `holdings.sqlite-shm`（32768 字节）和 `holdings.sqlite-wal`（0 字节），权限和库文件一样。生产的持仓库用的是 rollback 模式（`store.py` 没设 WAL），所以眼下碰不到 | 文档里“源只读、不改源”改成准确的说法，或者在 WAL 时说明这一点 |
| S4 | 将来的日期被接受，而且永远不会被轮换掉 | J6：`--date 2099-01-01` 之后接着三天 `--keep 2` → 剩下 `2026-11-18`、`2099-01-01`，真正的备份只留了一份 | `--date` 只允许今天（测试照旧用 `QM_BACKUP_TODAY`） |
| S5 | 同一天重跑会直接 sync 到当天目录，失败时当天原来那份有效备份已经被部分覆盖 | 读代码第 236–247 行。P3-A 已经保证这个目录不会被删，但当天原来那份不再完整；前一天的备份还在，所以损失有限 | 先传到 `<日期>.staging-<pid>`，核对通过后在服务器端改名，或者用 `--backup-dir` |
| S6 | “今天”算了两次：第 27 行算 `DAY`，第 91 行算 `TODAY` | 正好在午夜前后启动时会被误判成过去的日期，退出码 2 | 只算一次，`DAY` 默认等于 `TODAY` |
| S7 | 链目录里没有 `.lock` 时，复制不拿锁 | 第 166 行。写入方第一次写的时候才用 `a+` 建 `.lock`，两者之间有一个极小的竞争窗口 | 没有 `.lock` 就跳过这个目录，或者自己用 `>>` 建（建 `.lock` 不改链） |
| S8 | 文档 0.1 写“没配置的类别，日志写‘没配置’”，代码里没有这句 | 读代码 | 补上这句日志，或者改文档 |
| S9 | 测试缺口：存活的变异有 M12（umask）、M16（轮换时可能删当天的）、M17（快照为空）、M18（符号链接的用户目录）、M20（`mode=ro`）、M23（日志里出现哈希和大小） | 见第五节 | 补测试 |
| S10 | 文档第 4、5 节的路径写的是 `qmv2-integration`，要合入以后才有这个文件 | 读文档 | 合入以后再让站长手动跑 |

另外记一笔，不算问题：快照里的文件保留源的权限（链文件 0644），但所在目录是 0700；日志、status.json 都是 0600，状态目录 0700（J7、J10）。

---

## 三、逐项核实

### 1. 口令和配置
- 脚本里没有 `rclone config`、`obscure`、`rclone.conf`、`RCLONE_CONFIG_PASS`。对 rclone 只调用 listremotes、deletefile、sync、cryptcheck、copy、copyto、lsf、cat、purge，日志级别都是 NOTICE。
- 远端缺失、类型是 drive / alias / union / `Crypt`、名字前缀相同：都是退出码 8，调用记录里只有一条 `listremotes --long`（J12、开发测试）。用真 rclone 看过，`listremotes --long` 的输出格式是 `名字:␠␠类型`，awk 取第 2 列没问题。
- `remote` 只能是 `[A-Za-z0-9_-]+`，`dest_path` 里不能有冒号，所以连接字符串（`name,opt=…:`）注入不进来。
- 绕过：见 B3。

### 2. 泄露
- J10：正常跑完以后，标准输出、标准错误、日志、status.json、rclone 调用记录里都找不到盐、持仓库、映射、链的 sha256（完整的和前 16 位都查了），也找不到它们的字节数（3 位以上）。合成标记也都没出现（开发测试 `_no_leak` 和我的 J10）。
- 持仓库快照失败时，日志只有异常类名（`tr -cd 'A-Za-z_'`）。
- kill -9 的残留见 S1。权限：快照目录 0700，日志和 status.json 0600。
- 小缺口：开发测试只检查盐的原始字节，不检查它的 sha256。变异 M23（把盐的 sha256 和库的大小写进日志）存活，见 S9。

### 3. 一致性快照
- SQLite：backup API 加 `mode=ro`。WAL 模式下，提交了但还在 `-wal` 里的行会带上（开发测试 + 变异 M04 被抓住）。WAL 模式、写入方并发提交时（J9b，67 次提交），快照 `integrity_check=ok`，行数在合理范围里。`integrity_check` 的结果确实会检查（M10 被抓住）。超时和 WAL 下多出的文件见 S2、S3。
- 锁协议：`chain.py` 的写入方（`append_many` 第 378–380 行）和 `users.repair_chain_tail`（第 457–458 行）都用 `fcntl.flock(LOCK_EX)` 锁 `<链目录>/.lock`，读者用 `LOCK_SH`。脚本用的 `flock -s` 是 flock(2)，和 Python 的 `fcntl.flock` 是同一种锁，**互相兼容**（Python 用的不是 `lockf` 那种 POSIX 记录锁）。J7 两个方向都验证了：用 PATH 垫片让备份在复制 u03 链时停 4 秒，这期间真实的 `Chain.append(block=False)` 抛出 `ChainBusyError`；备份结束后写入成功，快照里正好是写入前的 1 行，`verify` 通过。反过来，写入方拿着独占锁时，备份等 `LOCK_WAIT` 后退出码 3（开发测试；M01 被抓住）。

### 4. P3-A 这一类
- 残缺目录从不自动删（M07 被抓住），过去的日期会被拒绝（M08 被抓住），判定对不上之前会再列一次（M06 被抓住），OK 和目录对不上时既不删也不轮换（M13），OK 读不到时退出码 6、什么都不删，保留份数的计算（M09 被抓住）。S9、S10、漏列这三个情况，开发测试里有，我也读过代码。
- 新发现的会删掉唯一一份有效备份的路径：B2（保留轮换），以及 S4、S5（覆盖和占名额）。时区：WSL 的系统时区就是 Australia/Sydney，zoneinfo 也在，cron 的 13:30 不受夏令时切换影响；剩下的只有 S6。

### 5. D8 覆盖面
- 视图链：见 B1，**应该补**。`views/head.json` 也要一起备份（verify 要用它）。
- 其他（只读代码，没有打开个人目录）：用户链的 `index/`、`index.json` 都能重建，不用备份；`torn/` 在 verify 里只用来计数，不影响对错。持仓相关的个人数据只有 `holdings.sqlite`（`store.py` 的 `DEFAULT_DB`）；`holdings_ratio.json` 在内存文件系统上，是派生的。网关状态 `~/.local/state/qm-mobile/devices.json`（设备和用户的绑定）丢了重新配对就行，不在 D8 范围内，建议在文档里写一句。W7 个人映射还没实现。rclone.conf 不用备份，按文档第 3 节用离线保存的两个口令重建。

### 6. 恢复演练（J8）
按文档第 3、4、6 节走了一遍（用假 rclone 代替真远端）：备份退出码 0 → `install -d -m 700` → `rclone copy` 下载到恢复目录 → `awk 'NR > 1 {print $1 "  " $3}' OK | sha256sum -c`，四个文件都是 OK → 盐、`chain.jsonl`、`head.json` 和源逐字节一致 → `install -m 600` 放回去以后 `views.load_salt` 能读，`verify_user`（带原视图链）`ok=True` → 持仓库 `integrity_check=('ok',)`，合成行还在，`HoldingsStore` 能打开（version 2）。持仓库和源**不是**逐字节一致，这是预期的：备份的是 backup API 出来的快照，日志模式也改成了 DELETE；它和 OK 清单逐字节一致。没有视图链时 verify 失败，见 B1。文档第 3 节第 9 步的 `rclone mkdir`、`lsf` 没法用假 rclone 实测，只核对了措辞。

### 7. 预登记
- 顺序：6b50c91（18:10，只有文档，182 行新增）→ 144d4c6（18:22，只有文档，24 行新增）→ d9c83be（18:34，脚本 + 测试 + 文档）。先文档后代码，成立。
- 只增不删：前两个提交没有删除行。d9c83be 在文档里改了 2 行（第 2 节的用法说明、第 7 节的健康摘要），都是在原句后面加内容，原意没有删。原来 0.3 第 8 步“残缺目录一天后删”保留着，由第 9 节明确取代。可以接受。
- 文档和代码：除了 S8，退出码、步骤、status 字段、`partial` 和 `invalid` 的语义、“退出码 2 和 7 不写 status”都和代码一致。

---

## 四、跑过的测试

- 开发测试：`tests/v2/test_backup_sensitive_crypt.py`，**51 passed**（52.7 秒），在 Judge 工作树 d9c83be 上跑的。
- Judge 探针：`~/c3_scratch/judge_crypt/probe/test_judge_probe.py`，**17 passed**。每个用例 PASS 表示观察到的行为和注释描述的一致，不代表行为是对的。

| 探针 | 结果 |
|---|---|
| J1 盐被换 | 退出码 0、0；原盐所在的目录被轮换掉 → B2 |
| J2 链被截空 | 退出码 0；带完整链的那份被删 → B2 |
| J3 换成空库 | 退出码 0；旧库被删 → B2 |
| J5 / J5b kill -9 | 明文快照（5 个合成标记都在）留在 shm 和真实的 `/dev/shm` 里，下一次运行不清 → S1（`/dev/shm` 里的残留我已经删掉了） |
| J6 将来的日期 | 被接受，2099 那份永远不会被轮换 → S4 |
| J7 锁 | 两个方向都互斥；快照目录 0700 |
| J8 恢复 | 见第三节第 6 条；没有视图链时 verify 失败 → B1 |
| J9a / J9b / J9c | WAL 下多出 -shm/-wal → S3；并发写入一致；写锁占着时一直等 → S2 |
| J10 | 输出里没有哈希和大小；文件权限 600 |
| J12 | alias、union、名字前缀相同、`Crypt` → 都是退出码 8，只调用了 listremotes |
| J13 | 用户目录整个不见了 → 退出码 0，`items` 里还写着 users → B2 |

真 rclone 隔离探针（`rc_probe.sh`、`rc_probe2.sh`）：证实了 B3 说的绕过和修法，也看到真 rclone 对不存在的 OK 执行 `deletefile`（先重试 3 次）后退出码是 4，和脚本里 `3|4` 那个分支对得上。

## 五、变异（23 个，都在 Judge 工作树上跑开发测试，跑完都已还原）

结果：**17 个被抓住，6 个存活**。每个变异都确认真的改到了代码（`git diff` 不为空）、语法检查通过，跑完用 `git checkout` 还原。结果文件：`~/c3_scratch/judge_crypt/mut_results.txt`。

| 变异 | 结果 | 抓住它的测试，或者存活意味着什么 |
|---|---|---|
| M01 复制链时不拿共享锁 | 被抓住 | test_user_chain_lock_held_by_a_writer_is_exit_3 |
| M02 不查远端类型 | 被抓住 | test_missing_or_non_crypt_remote…[drive] |
| M03 上传前不撤当天的 OK | 被抓住 | test_same_day_rerun_failing_midway_leaves_no_ok |
| M04 不用 backup API，直接拷库文件 | 被抓住 | test_holdings_snapshot_includes_committed_rows_still_in_the_wal |
| M05 不比对下载回来的 sha256 | 被抓住 | …even_if_cryptcheck_lies |
| M06 不再单独列一次 | 被抓住 | test_dropped_listing_is_rechecked… |
| M07 恢复“删残缺目录” | 被抓住 | test_partial_folders_are_never_deleted |
| M08 允许过去的日期 | 被抓住 | test_judge_s10… |
| M09 保留份数差一 | 被抓住 | test_keeps_the_newest_valid_backups… |
| M10 不看 integrity_check 的结果 | 被抓住 | test_holdings_db_failing_integrity_check_is_exit_3 |
| M11 退出时不删明文快照 | 被抓住 | test_backs_up_the_four_kinds…（检查 shm 是空的） |
| M12 umask 077 改成 022 | **存活** | 没有测试检查日志和 status.json 的权限（我的 J10 现在看到的是 0600） |
| M13 OK 对不上时照样轮换 | 被抓住 | …blocks_pruning[file_missing] |
| M14 OK 清单不比字节数 | 被抓住 | …blocks_pruning[size_differs] |
| M15 sync 改成 copy | 被抓住 | test_same_day_rerun_failing_midway_leaves_no_ok |
| M16 轮换时可能删掉当天的 | **存活** | 平时这个变异和原代码等价，但碰上 S4（存在将来日期的目录）且 `--keep 1` 时，当天的就会被删。要么补测试，要么修 S4 |
| M17 允许快照为空时照样上传 | **存活** | 文档第 8 节写了“快照为空是退出码 3”，但没有测试 |
| M18 跟随符号链接的用户目录 | **存活** | 没有测试覆盖“用户目录是符号链接”的情况 |
| M19 去掉单实例锁 | 被抓住 | test_second_instance_exits_7… |
| M20 源库不用 `mode=ro` 打开 | **存活** | 没有测试证明源库是只读打开的（WAL 源库用读写方式打开会做 checkpoint，改动源文件） |
| M21 deletefile 出任何错都当“本来就没有” | 被抓住 | test_ok_that_cannot_be_withdrawn_means_no_upload |
| M22 去掉 cryptcheck | 被抓住 | test_backs_up_the_four_kinds…（检查调用记录） |
| M23 把盐的 sha256 和库的大小写进日志 | **存活** | `_no_leak` 只查合成标记和盐的原始字节，不查哈希和大小，可文档 0.1 明确承诺日志里不出现这两样。要补测试（可以参考我的 J10） |

开发者自己写的 6 个以上变异（锁、撤 OK、拷 SQLite、下载核对、OK 清单、类型、残缺目录）我都独立复现了，全部被抓住。存活的 6 个归到 S9，要求补测试；其中 M23 和文档承诺直接相关，建议这次就一起补上。

## 六、复现方法

```
# WSL 里
source ~/miniforge3/etc/profile.d/conda.sh; conda activate quantmind
cd ~/c3_scratch/judge_crypt/wt && python -m pytest -q -p no:cacheprovider tests/v2/test_backup_sensitive_crypt.py
cd ~/c3_scratch/judge_crypt/probe && python -m pytest -q -s -p no:cacheprovider -o addopts="" --rootdir . test_judge_probe.py
bash ~/c3_scratch/judge_crypt/mut.sh        # 结果在 ~/c3_scratch/judge_crypt/mut_results.txt
bash ~/c3_scratch/judge_crypt/rc_probe.sh; bash ~/c3_scratch/judge_crypt/rc_probe2.sh   # 隔离环境里的真 rclone，只用本地路径
```

约束执行情况：没有打开、列出或创建 `~/.local/share/quantmind/personal/`；没有创建 `~/.config/qm-sensitive-backup.conf`，也没有创建 `~/.local/state/qm-sensitive-backup`（所有探针的 HOME 都指到 pytest 的临时目录）；没有碰真实的 Drive 和 rclone 配置；没有改开发工作树和其他工作树；没有 push，没有改 crontab，没有用 git stash；Judge 工作树最后是干净的。有一处需要说明：B3 用到了真 rclone **二进制**，但运行环境是 `env -i` 加临时配置、只用本地路径，目的只是核实 rclone 自身的选项行为。备份脚本本身的所有运行都用的是假 rclone。

---

# 复核（ada1502）

- 对象：分支 `v2/sensitive-crypt-backup`。171dc1b 是预登记补充二（文档第 10 节），ada1502 是脚本、测试和文档。Judge 工作树 `~/c3_scratch/judge_crypt/wt` 已切到 ada1502（detached）。
- 下面每一条结论都来自我自己读代码、跑测试、做变异，开发者的自述只当索引用。
- 开发测试：**80 passed**。Judge 探针：`probe/test_judge_probe2.py`，33 个用例，其中前 17 个是上一轮 17 个探针按新预期改写的；另有 `probe/test_judge_probe3.py` 8 个用例。变异：**43 个，42 个被抓住，1 个存活**。

## 结论：不通过（还剩 2 个 P2）

B1 已修好，B3 的明文绕过也已修好，S1–S10 基本都修好了，上一轮存活的 6 个变异这次都被抓住了。剩下两个阻塞项：

1. **R1（B2 没修完）**：持仓库在代码里真实的那条“重建”路径（`HoldingsStore` 发现库不在，自动建一个新的空库）发现不了。脚本退出码 0，好库被轮换删掉。
2. **R2（B3 的环境变量检查没覆盖到 `RCLONE_CONFIG_<远端>_*`）**：这些变量能把口令换成站长手里没有的，也能把底层位置换掉。脚本照样退出码 0，自己的核对也全部通过，但这份备份站长用离线保存的口令解不开。这一项是主控明确要求的。

两项改起来都很便宜，改完再复核一次就行。

## 阻塞项

### R1（P2）`HoldingsStore` 重建出来的新库，“变空”和“变小一半”都抓不到（J3b）

- 代码：`holdings/store.py` 第 298 行，`HoldingsStore.__init__` 发现库不在就新建一个，`migrate()` 第 125 行会往 `schema_migrations` 里写版本行。脚本第 255–259 行的 `rows()` 把**所有表**都算进去，`schema_migrations`、`sqlite_sequence` 也在里面。
- 复现（J3b，合成数据）：先用 `HoldingsStore` 建库，写入 1 个账户和 n 条 lots、transactions（金额是合成的），11-16 备份；然后删掉库，再执行一次 `HoldingsStore(db)`；11-17 用 `--keep 1` 跑。
  - n=3 和 n=40 两种情况：旧库 49152 字节，新库也是 **49152 字节**。新库的行数是 `{'schema_migrations': 2, 其他表都是 0}`，所以 `SNAP_ROWS=2`。
  - 结果：**退出码 0，`reset=[]`，11-16 那份被轮换删掉**。
  - 开发自己的测试 `test_judge_j3…` 用的是一张自己建的空表，`HoldingsStore` 的真实路径没测到。
- 开发者承认的局限（J3c：换成另一份不空、大小差不多的库）：复现结果同样是退出码 0、旧备份被删。
- **低成本的补强办法，建议三条一起做：**
  1. 数行数时排除 `sqlite_%` 和 `schema_migrations`，只数业务表（accounts、lots、transactions、watchlist）。J3b 就能报 `holdings_emptied`。
  2. **库的出生标记**：`SELECT applied_at FROM schema_migrations ORDER BY version LIMIT 1`，也就是这个库第一次迁移的时刻。同一个库永远不会变，重建或换库就会变。把它写进 OK（OK 本身经过 crypt 加密），和上一份比较，不同就记 `holdings_replaced`。这条能覆盖 J3c，除非替换进来的库正好是同一个库的拷贝。
  3. **自增水位只增不减**：每张表在 `sqlite_sequence` 里的 `seq` 不能比上一份小。AUTOINCREMENT 在同一个库里从不回退，换库或者从旧拷贝回滚都会让它变小。这些只是计数，不是金额，也只写进 OK。
  - 注意：这些元数据如果写成 OK 里的额外行，要保证文档第 6 节的 `awk 'NR > 1 {print $1 "  " $3}' OK | sha256sum -c` 不会把它们当成文件行，比如改成只取第 1 列是 64 位十六进制的行，或者把元数据单独写一个文件。脚本里现有的 awk 已经按 `$1 ~ /^[0-9a-f]{64}$/` 过滤了，所以只有恢复文档那一处要改。
- 我的判断：这一条要修。开发者承认的局限（换成不空、大小相近的库）用第 2、3 条就能低成本补上，补上之后可以接受；剩下的只有“换成同一个库的旧拷贝而且水位没回退”这种极端情况，可以不管。

### R2（P2）环境变量检查没覆盖 `RCLONE_CONFIG_<远端>_*` 和 `RCLONE_CONFIG`

- 代码第 179–183 行只拦 `RCLONE_CRYPT_*` 和名字里含 `NO_DATA_ENCRYPTION` 的变量。
- J15（假 rclone，只看脚本拦不拦）：`RCLONE_CRYPT_PASSWORD`、`RCLONE_NO_DATA_ENCRYPTION`、`RCLONE_CONFIG_GDRIVECRYPT_NO_DATA_ENCRYPTION` → 退出码 8，拦住了。下面这些都**没拦**，退出码 0：`RCLONE_CONFIG_GDRIVECRYPT_PASSWORD`、`…_PASSWORD2`、`…_REMOTE`、`…_FILENAME_ENCRYPTION=off`、`…_TYPE`、`RCLONE_CONFIG=<别的文件>`、`RCLONE_CONFIG_PASS`。
- 后果（真 rclone v1.75.2，完全隔离：`env -i`、临时 HOME、临时 `RCLONE_CONFIG`、只用本地路径，见 `~/c3_scratch/judge_crypt/rc_probe3.sh` 和 `.out`）：
  - `RCLONE_CONFIG_JCRYPT_PASSWORD=<另一个口令>`：数据用另一把钥匙加密了。在同样的环境变量下，`cryptcheck` 返回 0，下载回来比对也一致，所以脚本的核对会全部通过。可只用配置文件（也就是站长的口令）时，`lsf` 什么都看不到，`cat` 退出码 3。结果就是**备份显示成功，实际解不开**。
  - `RCLONE_CONFIG_JCRYPT_REMOTE=<别处>`：文件被传到了别的地方。
  - `RCLONE_CONFIG=<别的文件>`：`listremotes` 照样报 `jcrypt: crypt`，类型检查拦不住。
- 修法：拒绝**所有** `RCLONE_` 开头的环境变量（cron 本来就不需要它们），或者至少拒绝 `RCLONE_CONFIG*` 和 `RCLONE_CRYPT_*`；补测试。
- 这些都不会让明文上传：明文那条路已经被参数堵死了，见下面 B3。

## 逐项核实

### 1. B1 视图链 —— 通过
- `views_dir` 和 `--views-dir` 都有，按链的方式复制：拿共享锁，只复制 `chain.jsonl` 和 `head.json`。
- 复制顺序（J7）：用垫片 `cp` 记录复制顺序，得到 `users, users, users, views`，确实先用户链、后视图链。写入方被共享锁挡住（`ChainBusyError`），锁协议兼容。
- 恢复演练（J8，我自己重做的）：用真的 `Chain` 建合成视图链，里面有一个 view 事件和一条开关打开前的 pv 动作；建 u01 用户链（一条指向 pv 编号的动作）；建盐；用真的 `HoldingsStore` 建库。备份退出码 0 → 假 rclone 下载 → `sha256sum -c` 6 个文件全部 OK → 盐、两条链、两个 head 和源**逐字节一致** → `install -m 600` 放到新的账本根目录 → `load_salt` 读出的就是原盐 → `verify_user(…, view_rows=恢复出来的视图链)` **ok**，视图链自身 verify **ok**，开关打开前的 pv 动作 1 条也恢复回来了 → 持仓库 `integrity_check=('ok',)`，合成金额还在，`HoldingsStore` 能打开。
- 再查有没有别的遗漏（只读代码，没有打开个人目录）：开发者在第 10.1 节列的那份清单我同意，没有发现别的恢复必需项。个人目录下只有 `holdings.sqlite` 一个文件被代码用到。
- 变异 N09（视图链不备份）被抓住。N20（视图链挪到用户链之前复制）**存活**：复制顺序没有测试，见 P3-c。

### 2. B2 重置迹象 —— 没有完全通过（R1）
- 盐、延续、缺文件、变空、变小一半，五种迹象代码里都有（第 404–435 行），出现时退出码 9，不轮换；删每一份旧备份之前都会再比一次（第 466–472 行）。
- 重跑我上一轮的探针，结果都是“原来的好备份一直保留”：
  - J1：盐被换掉后连跑 4 天，退出码都是 9，原盐那份 11-16 一直都在；
  - J2：u01 链被截空、`head.json` 不见，`reset` 报 `not_continued` 和 `missing`，退出码 9、9，完整链那份一直在；
  - J3（一张空表）：报 `holdings_emptied`，退出码 9、9，旧库那份一直在；
  - J13：用户目录整个不见了，退出码 9，`counts.users=0`，`reset` 列出了 4 个 missing。
- 变异 N03、N04b、N05、N06、N07、N08、N14、N15、N19 都被抓住。
- 例外是 R1：`HoldingsStore` 重建的库，以及换成不空、大小相近的库。

### 3. B3 crypt —— 明文绕过已修好；环境变量覆盖不全（R2）
- J10：一次正常运行的 9 次 rclone 调用**全部**带着 `--crypt-no-data-encryption=false`。变异 N01（去掉这个参数）被抓住。
- 真 rclone 隔离验证（`rc_probe3.sh`）：
  - 脚本用到的 listremotes、lsf、sync、cryptcheck、copyto、copy、cat、purge 都接受这个参数；`lsf` 一个不存在的目录，退出码 3。
  - 带着这个参数：环境里有 `RCLONE_CONFIG_<远端>_NO_DATA_ENCRYPTION=true`，底层没有明文；**crypt 套 crypt，内外两层都在配置里写了 `no_data_encryption = true`，底层也没有明文**（不带参数时明文 1 个）。
  - 参数顺序：`=false` 后面再跟一个 `=true`，生效的是后面那个。脚本的 rclone 参数都是脚本自己拼的，不接收外部参数，所以现在利用不了。以后改 `rc()` 时要保持这一点。
- 远端名或 `dest_path` 里塞逗号、冒号、路径、`..`（J16，8 种写法）：都是退出码 2，一次 rclone 都没调用。alias、union、名字前缀相同、大小写不同的 `Crypt`（J12）：都是退出码 8，只调用了 listremotes。
- 例外是 R2。

### 4. S1–S10
| 项 | 结果 | 依据 |
|---|---|---|
| S1 kill -9 残留 | 通过 | J5、J5b：用 kill -9 杀掉后留下明文目录（6 个合成标记都在），下一次运行把它删了，退出码 0；真实 `/dev/shm` 里也一样。N10、N18 被抓住 |
| S2 等锁超时 | 通过 | J9c：写入方拿着 EXCLUSIVE 锁、`LOCK_WAIT=5` 时，5.1 秒退出码 11，没有上传，status 是 11；链锁超时也是 11（M01、N11 被抓住） |
| S3 WAL 下多出的文件 | 通过（已写进文档） | J9a：多出 `-shm`、`-wal`，但库文件的字节没变；M20 被抓住 |
| S4、S6 只认今天，只算一次 | 通过 | J6：`--date 2099-01-01` 退出码 2，没有任何 rclone 调用；M08 被抓住 |
| S5 不覆盖当天的有效备份 | 通过，附 P3-a | J14a：第一次中途失败、留下残缺目录，同一天补跑退出码 0，OK 齐全；J14b：当天已有 OK 时退出码 10，当天那份一个字节都没变，status 里 `uploaded=""`；M03、M15、M21 被抓住 |
| S7 没有 `.lock` | 通过 | N12 被抓住 |
| S8 “没配置” | 通过 | N13 被抓住 |
| S9 上一轮存活的 6 个变异 | 通过 | M12、M16、M17、M18、M20、M23 这次全部被抓住 |
| S10 文档路径 | 通过 | 第 4 节开头写明了 |

整体看 P3-A 这一类：残缺目录从不自动删（M07）；当天的有效备份不会被覆盖（除了 P3-a 说的那种列表漏列）；每一份旧备份删之前都会再比一次（N08）。没有发现新的“删掉唯一一份有效备份”的路径，R1 是例外。

### 5. 退出码 9、10、11 —— 通过
脚本开头的注释、文档第 10.5 节和实际行为一致；退出码 9、10、11 都会写 status.json（J1、J14b、J9c）。只有一个小问题：文档第 7 节 `exit_code` 那一行还写着“（0.4）”，应该指向第 10.5 节，见 P3-e。

### 6. 预登记 —— 通过
- 时间顺序：171dc1b（19:15，只有文档，+90 行，没有删除）在 ada1502（19:46）之前。
- ada1502 在文档里改了 6 行，都在第 2、6、7、8 节：用法里加了 `--views-dir`，句末加了内容，恢复步骤重新编号，作废的那条局限后面加了“作废”说明。第 0、9、10 节一行都没动，也没有删掉任何内容。

### 7. 探针和变异
- 探针：上一轮 17 个按新预期改写后全部符合，失败的只有 R1 对应的 J3b、J3c。新加的 J14a、J14b、J14c、J15、J16 见上面。
- 变异（结果在 `~/c3_scratch/judge_crypt/mut2_results.txt`，脚本是 `mut2.sh` 和 `mut3.sh`）：
  - 上一轮的 23 个，按新代码改写后**全部被抓住**。
  - 新做的 20 个：N01 去掉强制加密参数、N02 去掉环境变量检查、N03 不查盐、N04b 不查延续（第一次的 sed 没有命中，改写后重跑）、N05 不查缺文件、N06 不查变空、N07 不查变小、N08 删之前不再比、N09 不备份视图链、N10 不清 shm 残留、N11 持仓库不设截止时间、N12 没有 `.lock` 时悄悄跳过、N13 不写“没配置”、N14 不和上一份比、N15 有重置迹象也不退出码 9、N16 不处理 TERM 信号、N17 环境变量检查去掉 `RCLONE_CRYPT_` 前缀、N18 连活着的进程的快照目录也删、N19 延续检查改成比整个文件、N20 视图链先复制。
  - 19 个被抓住，**N20 存活**。
- 一共 43 个，42 个被抓住。每个变异都确认改到了代码、过了 `bash -n`，跑完用 `git checkout` 还原。

## 建议项（P3）
- **P3-a** 判断当天目录有没有 OK 只列一次（第 319 行）。J14c：这次列表漏掉了 OK，脚本就会往一份有效的当天备份上 sync（这次是中途失败，退出码 4，而不是 10）。真 rclone 的 sync 出错时不会删文件，所以 OK 还在；但已经覆盖的文件可能和 OK 清单对不上，平时的大小比对未必发现，要靠 `--deep`。建议覆盖之前再用 `rc cat "$TARGET/OK"` 确认一次，和第 9.3 节“先再确认一次”的原则一致。
- **P3-b** 重置迹象一旦出现，就会一直退出码 9、不轮换，要等站长手动删掉每一份有冲突的旧备份，最多可能是 30 份。正常的改动也会触发这种情况：成员退出删了目录、持仓库做过 VACUUM、链尾半行修复（`repair_tail`）把链截短。建议加一个确认机制，例如站长写一个文件，列出“接受这次重置、以它为新的基线”的迹象；不要逼站长删掉整段历史。
- **P3-c** 补一个测试，固定“先用户链、后视图链”的顺序（N20 现在存活）。
- **P3-d** 个人映射如果是单个 `.jsonl` 文件，会按“只追加”来查延续。W7 实现时，如果映射文件是整个重写的，每次都会触发退出码 9。到时候要么让它走链目录，要么单独处理。
- **P3-e** 文档第 7 节 `exit_code` 的“（0.4）”改成“（第 10.5 节）”。

## 约束执行情况
- 没有打开、列出或创建 `~/.local/share/quantmind/personal/`；没有创建 `~/.config/qm-sensitive-backup.conf`，也没有创建 `~/.local/state/qm-sensitive-backup`；所有备份运行都用假 rclone 和合成数据。
- 真 rclone 二进制只在 `env -i`、临时配置、只有本地路径的隔离环境里，用来核实 rclone 自身的行为，没有用它跑过备份脚本。
- 没有改开发工作树和其他工作树；没有 push，没有改 crontab，没有用 git stash。
- Judge 工作树最后是干净的（`git status --short --ignored` 为空），变异全部还原，`/dev/shm` 里没有残留。
- 所有重测试都在悉尼时间 19:47–20:20 跑完，没碰禁跑时段。

---

# 复核（72904ce）

- 对象：分支 `v2/sensitive-crypt-backup`，提交 cae3d44（预登记第 11 节）、078faf0（代码）、4667f49 和 72904ce（第 12 节，只有文档）。Judge 工作树已切到 72904ce（detached）。
- 时段：读代码、写探针在悉尼时间 00:38 以后做；所有测试、演练、变异都等到 05:00 才开始跑（05:00:39–05:49:40，由后台脚本到点自动开始）。
- 开发测试：**108 passed**。Judge 探针：`probe/test_judge_probe2.py`、`probe/test_judge_probe3.py`、`probe/test_judge_probe4.py` 共 **47 个，全部按预期**。真 rclone 隔离运行：`rc_j15_real.sh`；第 12 节演练：`rc_keys_drill.sh`；变异：`mut4.sh`。结果都汇总在 `~/c3_scratch/judge_crypt/round3.out`。
- 变异 **61 个：59 个被抓住，2 个存活**（N15、P19，都是测试缺口，见 P3）。

## 结论：有条件通过

脚本本身没有阻塞项了：R1、R2、P3-a 到 P3-e 都修好了，我自己都复现过。剩下的是**一条合入前必须做的文档同步（C1）**：第 12 节写 CA 私钥“签完就销毁、不备份”，可 `gen_ca.sh` 文件头和 `deploy/mobile/user/README.md` 还写着“离线备份”；第 12.1 节第 4 步对“重建 CA 以后要做什么”的说法也不准确。这一条只改文档，不碰脚本。改完以后 Judge 只核对这几处文档 diff，不用再重跑代码复核。下面列的 P3 都不阻塞。

## 合入条件

### C1（文档）CA 私钥的处理，几份文档互相矛盾
- 主控裁决补充里的 D14（读过原文）写的是：CA 私钥不备份，网关和手机走通以后 shred 销毁；到期或地址变了就**重建 CA、重装 App**。第 12.1 节和 D14 一致，并且写明“以本节为准”。
- 但站长生成 CA 时实际照着读的是另外两份，它们仍然写着离线备份：
  - `deploy/mobile/user/gen_ca.sh` 第 13 行：`ca.key … 生成后离线备份，再从这台电脑上删掉（见 README）`；
  - `deploy/mobile/user/README.md` 第 2 步（第 106–109 行）：“把 `ca.key` 离线备份，然后从这台电脑上删掉”；第 151 行的示例记录写着“CA 私钥（已加口令）只在 U 盘甲和加密盘乙上”。
- 站长跑 A2 时照 README 做，就会把 CA 私钥备份到 U 盘，和 D14 相反。**必须同步改**：`gen_ca.sh` 文件头这一行、README 第 2 步和第 151 行示例，都改成“走通后 shred 销毁、不备份”，并引用 D14 和第 12.1 节。`docs/v2/judge/INSTALL-PREP.md` 是历史复核记录，不用改。
- 第 12.1 节第 4 步写“在每台手机上重新安装新的 `ca.crt`”，**不准确**。README 第 101–105、112 行说明 `ca.crt` 是在构建时用 `-PqmGwCa=` 打进 App 的，D14 也写的是“重装 App”。应改成：重新跑 `gen_ca.sh` → 用新的 `ca.crt` 重新构建（B1–B3）→ 每台手机重装 App。
- 第 12.1 节第 2 步写“`shred` 会先覆写再删除”，应补上 README 第 107–108 行已经写过的限定：在 SSD 或 vhdx 上 `shred` 擦不干净，只能算尽力而为；好在 CA 私钥本身有口令，没擦干净也用不了。

## 逐项核实

### 1. R1 持仓库被重建或替换 —— 通过
- 代码第 225–245 行：
  - 行数排除 `sqlite_%` 和 `schema_migrations`；
  - 出生标记是最早一次迁移的 `applied_at` 的 sha256；
  - 自增水位取 `sqlite_sequence`，只收名字合法的表。
- 这些只写进 OK，每行以 `meta holdings_` 开头（第 403–404 行）；所有读文件清单的地方都改用 `filelines`，只取第 1 列是 64 位十六进制的行。
- J3b（真的走 `HoldingsStore` 删库重建）：3 笔和 40 笔两种情况，现在都是**退出码 9，好备份保留**。3 笔时 `reset` 报 `holdings_emptied`、`holdings_replaced`、`holdings_seq_regressed`；40 笔时报 `holdings_emptied` 和 `holdings_seq_regressed`。
- J3c（换成另一份不空、大小相近的库）：**退出码 9**，报 `holdings_seq_regressed`，好备份保留。
- 这两个用例里有时没报 `holdings_replaced`，原因是：我的合成库和替换进来的库是在**同一秒**建的，`applied_at` 只精确到秒，所以出生标记相同。这是测试数据造成的，现实里两个库不会在同一秒建；而且有自增水位兜底，照样抓到了。记一笔：出生标记的分辨率是秒。
- J17：日志、status.json、标准错误、rclone 调用记录、基线文件里，**都找不到**出生标记的 sha256（完整的和前 16 位都查了）、`applied_at` 原文、`holdings_rows`、`meta holdings`、`seq lots` 这些值。OK 里有 5 行 meta，出生标记以哈希形式写在 OK 里，原文不在。
- 我对“开发者承认的局限”的评估：加上出生标记和自增水位以后，剩下发现不了的只有“换成同一个库的旧拷贝、而水位又没有回退”，可以接受。变异 P01、P02、P03、P04、P05、P13、P14、P15、P16 都被抓住。

### 2. R2 环境变量和 rclone 配置文件 —— 通过
- 代码第 194–200 行：只要有 `RCLONE_` 开头的变量，就退出码 8，日志只写变量名；rclone 配置文件不存在也是退出码 8；第 142 行每次调用都带 `--config "$RCONF"`。
- 假 rclone（J15）：上一轮没拦住的 7 个变量，现在**全部退出码 8**。
- **真 rclone，完全隔离**（`env -i`、临时 HOME、临时配置、底层是本地目录、合成数据，用一个记录参数的包装程序转发给真 rclone，整个脚本跑了一遍）：
  - 正常跑：退出码 0，9 次调用，**全部**带 `--config <指定的那份>` 和强制加密参数，底层没有明文文件；同一天再跑一次是退出码 10。
  - `RCLONE_CONFIG_GDRIVECRYPT_PASSWORD`、`…_PASSWORD2`、`…_REMOTE`、`…_FILENAME_ENCRYPTION`、`…_TYPE`、`RCLONE_CONFIG`、`RCLONE_CONFIG_PASS`、`RCLONE_CRYPT_NO_DATA_ENCRYPTION`、`RCLONE_LOG_LEVEL`、`RCLONE_CONFIG_DIR`：**都是退出码 8，rclone 一次都没被调用**，别的地方没有多出文件，日志里也没有出现变量的值。
  - 另外几种绕过：`XDG_CONFIG_HOME` 和旧的 `~/.rclone.conf` 都指到另一份配置 → 被 `--config` 盖过，数据仍然进指定的位置；`rclone_config` 指向一份设了 `no_data_encryption = true` 的配置 → 底层没有明文；`rclone_config` 指向不存在的文件 → 退出码 8，没有调用。远端名和 `dest_path` 的注入（J16，8 种写法）都是退出码 2。**没有发现别的绕过方式。**
  - 用真 rclone 按第 6 节恢复：用新的 awk，`sha256sum -c` 全部 OK；用 078faf0 之前的旧 awk 会报 `2 lines are improperly formatted`，证明这个 awk 必须改，而且已经改了。
- 变异 N02、N17、P07、P08 都被抓住。

### 3. `--accept-reset` —— 通过，附 P3
- **cron 触发不了**：第 101 行在任何 rclone 调用之前检查 `[ -t 0 ]`。J18 里标准输入是 /dev/null（和 cron 一样）时，退出码 2，**rclone 调用 0 次**。只有站长自己刻意用 `script` 之类造一个伪终端、再把 `yes` 喂进去才能触发，不可能误触发。变异 P09 被抓住。
- **必须输入 yes**：J18 在伪终端里输入 `no` → 退出码 9，没有写基线，什么都没删。变异 P10 被抓住。
- 输入 `yes` → 退出码 0，写基线文件（内容是 `baseline=`、`accepted_at=`、`reasons=` 加迹象代码，不含任何值）；**同一次运行里马上按 keep 轮换**，J18 用 `--keep 1` 时，原盐那份立即被删。这正是“确认”的本意，但提示里只列了迹象代码，没有列出“接下来会删掉哪些日期的备份”，见 P3-1。
- 基线文件会不会被误写、被利用：
  - 只有 `--accept-reset` 加 `yes` 才会写；读的时候只做 `valid_day` 校验，格式不对就忽略（变异 P11、P18 被抓住）。
  - **J19**：手工写一个 `baseline=2099-01-01` → 之后的普通运行退出码 0，原盐那份被悄悄轮换掉，`reset` 为空。也就是说，将来日期的基线会让保护整个失效。触发前提是本机状态目录被手工误写（能写这个目录的人也能删 Drive），所以算 P3-2。建议基线日期晚于今天，或者不等于某份现存有效备份的日期时，一律忽略并告警。
  - 基线文件不区分目的地：放在状态目录里，没有记它属于哪个 dest，读代码就能确认。站长如果用同一个状态目录对另一个 dest_path（比如试验目录）做过确认，主备份也会照着用。我的 J20 没能把这条路走通（试验目录只有一份备份，没有需要确认的），所以是**读代码得出的** P3-3。建议基线里记上 `dest=`，读的时候核对。
- “先查完再删”：代码第 543–552 行。变异 P19（查到第一处迹象就停）**存活**：在普通运行里它和原代码等价，都是退出码 9、一份不删；差别只在 `--accept-reset` 时列出来的迹象是否完整。见 P3-4。

### 4. 第 12 节一次性密钥备份 —— 演练通过；文档要同步（C1）
- 演练做法（`rc_keys_drill.sh`）：
  - 合成 keystore 用 Windows 上 JDK 17 的 keytool 生成：PKCS12、RSA 4096、SHA256withRSA，口令是测试用的假值，文件只放在 scratchpad 里。
  - 真 rclone，完全隔离：`env -i`、临时 HOME；`gdrive` 换成一个指向本地目录的 alias；两个“终端”就是两个新的 bash 进程，口令从标准输入喂给 `read -rsp`。
  - 命令逐字照第 12.2、12.3 节，只把路径换掉。
- 结果：
  - `rclone obscure -` 能从标准输入读口令；只靠环境变量定义的 crypt 远端，`copy` 和 `cryptcheck` 都通过；底层**全是乱码名字**，没有 PEM 头，也没有明文文件名。
  - 在新的“终端”里重新输入口令后下载：`sha256sum -c` 两行都 OK，和原件**逐字节相同**。
  - `openssl pkcs12`（OpenSSL 3.0.13）**不加 `-legacy`** 就能读 JDK 17 生成的 p12，算出的指纹 `0A:B7:…:42:06` 和 keytool 打印的一致，`.cert.pem` 的指纹也一样。
  - 口令输错：什么都列不出来（0 行）。
- 口令会不会落盘、会不会出现在 ps 里：
  - 包装程序记下了每一次 rclone 调用的参数，里面**没有口令**，`obscure` 的参数只是 `-`；
  - 临时目录和两个 shm 目录里**没有任何文件含有口令**；
  - `printf` 是 shell 内建命令，不会生成进程。
  - 要补一句（P3-5）：环境变量里存的是 *obscure* 过的口令，同一个用户运行 `rclone reveal` 就能还原（演练里还原成功了）。文档说“只有你自己和 root 能读到”没有错，但应该写明“obscure 不是加密”，并提醒站长那个终端里不要再跑别的程序。
  - `set +o history` 在交互式 bash 里有效。演练用的是非交互 shell，验证不了这一条；但就算历史被记下，命令行里出现的也只是变量名 `$P1`，不是口令的值。
- 站长能不能照着做：可行。步骤清楚，要输两次口令，加一次 keystore 口令。

### 5. P3-a 到 P3-e —— 都通过
- a：J21 让当天的列表漏掉 OK，这次靠 `cat` 再确认一次 → 退出码 10，当天那份一个字节都没变（P12 被抓住）。顺带说一句，上一轮我的 J14c 有个探针 bug，把 meta 行当成文件行解析了；这次它也是退出码 10，结论不受影响。
- b：见第 3 条。
- c：J7 记录的复制顺序是 `users, users, users, views`；变异 N20 这次**被抓住**。
- d：第 11.3 节 d 写明了。
- e：第 7 节里的“（0.4）”已经改成指向第 10.5 节。

### 6. 预登记 —— 通过
- cae3d44（11-15 20:24，只有文档，+49 行，没有删除）在 078faf0（11-16 00:16）之前。
- 078faf0 在文档里删了两行：第 6 节的旧 awk、第 7 节的“（0.4）”。这两处都是第 11.1、11.3 节预先登记过要改的，而且都不在第 0、9、10、11 节。
- 4667f49、72904ce 只有新增（+85、+5 行）。第 12 节是写给站长的手工操作步骤，不是代码的预登记，放在代码之后提交没有问题。

### 7. 变异（61 个）
- 第一轮的 23 个（M01–M23）、第二轮的 20 个（N01–N20），都按 078faf0 的代码改写后重跑：**M 系列全部被抓住，N 系列抓住 19 个，N15 存活**。
- 第三轮新做的 18 个（P01–P05、P07–P19，没有 P06）：行数算进 `schema_migrations`、不比出生标记、不比水位、元数据不写进 OK、`filelines` 把 meta 行也算进去、去掉 `--config`、配置文件不存在也照跑、`--accept-reset` 不要求终端、输入任何内容都接受、基线不起作用、覆盖前不再 `cat` 一次、去掉旧格式 OK 的下载回退、水位比较方向反了、出生标记不做哈希、把元数据写进日志、`--accept-reset` 不要求今天有备份、任意内容都当基线日期、查到第一处迹象就停。**抓住 17 个，P19 存活**。
- 存活的两个：
  - **N15**（普通运行有迹象时也不退出码 9）：普通运行接下来会走到确认提示，`read` 读到的不是终端（测试和 cron 都是），照样以退出码 9 结束，所以测试分辨不出来。可是站长**在终端里手动跑一次普通备份**时，就会看到确认提示，输入 yes 就会写基线、直接轮换。应补一条测试：在伪终端里跑**普通**运行并输入 yes，断言不写基线。见 P3-4。
  - **P19**：见第 3 条。
- 每个变异都确认改到了代码、过了 `bash -n`，跑完用 `git checkout` 还原；跑之前还会检查当前是否落在 11:15–12:35，在的话就跳过。

## 建议项（P3，不阻塞）
- **P3-1** `--accept-reset` 的提示里，除了迹象代码，还应列出“输入 yes 之后会马上删掉的备份日期”。这些删除不可恢复，比如原盐那一份。
- **P3-2** 基线日期晚于今天，或者不等于任何一份现存有效备份的日期时，忽略并告警（J19）。
- **P3-3** 基线文件里记上 `dest=`，读的时候核对；避免确认试验目录的结果被主备份沿用。
- **P3-4** 补两条测试：普通运行在伪终端里输入 yes 不写基线（N15）；`--accept-reset` 一次列出全部迹象（P19）。
- **P3-5** 第 12.2 节补一句：obscure 可以用 `rclone reveal` 还原，不是加密；那个终端只用来做这一件事。
- **P3-6** 测试用的环境变量钩子在正式运行里同样生效：`QM_RCLONE` 指向别的程序，脚本照样退出码 0（J22）；`QM_CRYPT_TMP`、`QM_BACKUP_TODAY` 也一样。它们和 `RCLONE_*` 属于同一类“环境可以改变行为”的风险，只是不会被误设。建议正式运行时（比如没有设某个 `QM_TEST=1` 时）忽略它们，或者在日志里醒目地记一笔。
- **P3-7** 第 6 节恢复命令 `rclone copy …` 建议也带上 `--config` 和 `--crypt-no-data-encryption=false`，和脚本保持一致。

## 约束执行情况
- 没有打开、列出或创建 `~/.local/share/quantmind/personal/`；没有创建真实的 `~/.config/qm-sensitive-backup.conf`，也没有创建 `~/.local/state/qm-sensitive-backup`。
- 备份数据全部是合成的。真 rclone 只在 `env -i`、临时 HOME、临时配置、底层是本地目录的隔离环境里使用，这是这一轮主控明确要求的 J15 重跑和第 12 节演练。没有碰真实的 Drive 和真实的 rclone 配置。
- 合成 keystore 的口令是测试用的假值，文件放在 scratchpad 里，演练用完已经删除。
- 没有改开发工作树和其他工作树；没有 push，没有改 crontab，没有用 git stash。Judge 工作树最后是干净的（`git status --short --ignored` 为 0），`/dev/shm` 里没有残留。

---

# Judge 复核：D8 敏感数据加密备份，fb90cb9（2026-11-16）

- 对象：分支 `v2/sensitive-crypt-backup`，提交 fcba63a（预登记补充四，文档第 13 节）和 fb90cb9（C1 的文档和提示文字，P3-1/2/3/5/6/7 的代码、测试、文档）。上一轮停在 72904ce，结论是有条件通过（合入条件 C1）。
- 依据：主控裁决补充 20261115 的 D14（读过原文）；上一轮报告 `QuantMind手机App_Judge_D8加密备份_20261115.md` 末尾“复核（72904ce）”一节。
- Judge 工作树：`~/c3_scratch/judge_crypt/wt`（detached 在 fb90cb9）。所有测试、探针、变异都在这里跑，没有碰开发工作树。
- 下面的结论只来自我自己读的 diff、跑的测试、做的变异。开发者的自述只当索引用。

## 结论：通过

合入条件 C1 已满足，P3-1/2/3/5/6/7 都改了，没有发现 P1、P2。没有新的明文降级路径，没有新的误删有效备份的路径，测试钩子在正式运行里不生效。

下面列的 6 条都是 P3，不阻塞合入。其中 N1（伪造基线还剩两种写法能绕过）和 N2（gen_ca 测试的偶发失败，已找到根因）建议排进下一次改动。

| 编号 | 级别 | 一句话 |
|---|---|---|
| N1 | P3 | 手写的基线文件，日期写成今天，或写成上一份备份之后的空档日，仍会让原盐备份被悄悄轮换掉（J19 的残留） |
| N2 | P3 | `test_gen_ca_outputs_formats…` 的偶发失败能复现：测试在 openssl 关掉回显之前就把口令写进伪终端，和这次的文字改动无关 |
| N3 | P3 | 测试缺口：我做的 10 个变异里 4 个存活（1 个是等价变异） |
| N4 | P3 | 文档还有三处和 D14 不一致或已经过时的说法 |
| N5 | P3 | 站长手动删到基线当天之后，每天退出码 9，直到再确认一次；提示里也没说基线之前的备份以后会不比对就轮换 |
| N6 | P3 | 旧文件名 `baseline` 被悄悄忽略；`reset` 里同一个代码会重复出现 |

---

## 一、开发者自述逐条核实

| 自述 | 核实结果 |
|---|---|
| 专属测试 125 passed | 属实。我在 Judge 工作树上跑：`125 passed in 107.60s` |
| 67 个变异全部被抓住，新增 T01–T12 | 结果文件里确实是 67 行 KILLED（T 12 个、R 16 个、O 14 个、J 6 个、N 19 个），没有 SURVIVED。我亲手复现了其中 7 个，全部被抓住。但“全部被抓住”只说明他选的变异被抓住：我另做的 10 个里有 4 个存活，见 N3 |
| gen_ca.sh 只改了文字，逻辑没动 | 属实，见第四节 |
| gen_ca 测试的一次失败归因于并发的 pytest | 只说对了一半。负载是诱因，根因是测试夹具里的竞争，不用并发也能稳定复现，见 N2 |

两点说明：
- 开发者的变异是直接改开发工作树里的脚本、跑完再拷回去的。我核对过，开发工作树现在是干净的（fb90cb9，`git status` 为空）。
- `cr6_mut.out` 里 N07 以后的 13 个因为进了 11:05 的禁跑窗口被跳过，由 `cr7_rest.out` 在 12:35 之后补跑，两份合起来才是 67 个。

## 二、逐项对照上一轮的 C1 和 P3

### C1（合入条件）—— 已满足

| 上一轮要求 | 现在 |
|---|---|
| `gen_ca.sh` 文件头 `ca.key` 那一行 | 改成“按 D14 不备份：网关和手机都走通后用 shred 销毁”，并指向 README 和第 12.1 节 |
| README 第 2 步 | 改成“不备份，走通后销毁”，引用 D14 和第 12.1 节，保留了 SSD、vhdx 擦不干净的限定 |
| README 示例记录（原第 151 行） | 改成“CA 私钥按 D14 不备份，已 shred 销毁”；keystore 写了 crypt 远端那一份；口令写了“不属于 Google 账号体系的密码管理器，另有一份纸质” |
| 第 12.1 节第 4 步“在手机上重新安装 ca.crt”不准确 | 改成三步：重新跑 `gen_ca.sh` → 用新的 `ca.crt` 按 B1–B3 重新构建 → 每台手机重装 App |
| 第 12.1 节第 2 步补 shred 的限定 | 已补 |

开发者还多改了三处同样说法的地方，都和 D14 一致：`gen_ca.sh` 结尾打印的提示、输出文件已存在时的提示、README 的口令说明和产物表。剩下的小出入见 N4。

### P3-1 提示里列出会删掉的日期 —— 通过
- 代码第 603–607 行：有要删的就列 `${cands[*]}`，没有就写“不会删任何备份”。
- 探针 K5（keep 3，中途确认）：提示是“会马上删掉这些备份（删了不能恢复）：2026-11-10”，随后删掉的正是 11-10。K7：提示里是 `2026-11-15 2026-11-16`，随后删掉的也是这两份。列出的和实际删的一致。

### P3-2 基线校验 —— J19 本身修好了，还剩两种写法（N1）
- 代码第 214–221、573–580 行。四种情况记 `baseline_invalid`、退出码 9、不轮换：日期格式不对、目的地不同、晚于今天、早于最早一份有效备份。
- 探针 K4（先备份 11-15、11-16，换盐，手写基线，再跑）：

| 手写的基线 | 结果 |
|---|---|
| 2099-01-01（上一轮的 J19） | 退出码 9，`baseline_invalid`，一份没删 |
| 明天 | 退出码 9，一份没删 |
| 早于最早一份（11-14） | 退出码 9，一份没删 |
| 没有 `dest=` 行 | 退出码 9，一份没删 |
| CRLF 行尾 | 退出码 9，一份没删 |
| 等于上一份的日期（11-16） | 退出码 9，报 `salt_changed`，一份没删（上一份照样被比对） |
| **等于今天** | **退出码 0，11-15、11-16 两份原盐备份被删，`reset` 为空** |
| **上一份之后的空档日（上一份 11-16，基线 11-17，今天 11-18）** | **退出码 0，两份原盐备份被删** |

- 最后两行就是 N1。
- “用完就删”没有引入误报：K5 里基线在它之前的备份轮换完的那一天被删掉，前后每天都是退出码 0，中间漏一天也一样。

### P3-3 基线按目的地区分 —— 通过
- 文件名是 `baseline.<sha256(dest) 前 16 位>`，文件里记 `dest=`，读的时候核对。
- 开发测试 `test_baselines_are_kept_per_destination`：主目录确认过，试验目录照样退出码 9、原盐那份不删。变异 T08（所有目的地共用一个文件名）被抓住，7 个用例失败。

### P3-4 补测试（N15、P19）—— 通过
- T01（普通运行也走确认提示）被 `test_normal_run_in_a_terminal_never_offers_to_accept` 抓住；T02（查到第一处迹象就停）被 `test_accept_reset_lists_every_sign_and_every_date_it_will_delete` 抓住。两个都是我亲手复现的。

### P3-5 obscure 不是加密 —— 通过
- 第 12.2 节加了一段：`rclone obscure` 只是混淆，同一个用户用 `rclone reveal` 能还原；那个终端只做这一件事，做完立刻关掉。同一节还按 D14 写了口令记在不属于 Google 账号体系的密码管理器，加一份纸质。

### P3-6 测试钩子 —— 通过
- 代码第 31–45、114–118 行。没有 `QM_BACKUP_TEST` 时，五个钩子设了任何一个就退出码 2；`QM_BACKUP_TEST` 设了但不是 `1` 也退出码 2。检查在拿锁、建快照目录、调用 rclone 之前。
- 探针 K1：五个钩子各设成空串和 `x`，10 种情况全部退出码 2，rclone 调用 0 次，临时 HOME 里没有多出任何文件（没有锁，没有 status.json）。
- 探针 K2：`QM_BACKUP_TEST` 取 `1␠`、`␠1`、`01`、`true`、`TRUE`、`1\n`、`11`、`2`、全角 `１`，全部退出码 2，rclone 调用 0 次。判断是严格的字符串相等。
- 探针 K3：正式运行的样子（没有开关、没有钩子、临时 HOME、rclone 配置指到不存在的文件）走到 rclone 配置检查就停，退出码 8，rclone 调用 0 次，日志写“测试钩子：无”。
- 钩子取值的函数 `hook()` 自己还要再看一次 `QM_BACKUP_TEST = 1`，所以就算前面的检查被绕过，钩子也不会生效。
- 没有发现钩子泄漏到正式运行的路径。唯一能让钩子生效的办法是同时设 `QM_BACKUP_TEST=1`，这时日志和 status.json 的 `test_hooks` 会列出生效的钩子名。

### P3-7 恢复命令 —— 通过
- 第 6 节的 `rclone copy` 加了 `--config ~/.config/rclone/rclone.conf --crypt-no-data-encryption=false`，并写明在没有 `RCLONE_` 环境变量的终端里执行。上一轮已经用真 rclone 证实 `copy` 接受这个参数，这次没有重跑。

### 三类风险的专门检查

| 风险 | 结论 | 依据 |
|---|---|---|
| crypt 降级成明文 | 没有 | `rc()`（第 162 行）这次没动。探针 K8：正常运行、退出码 9、`--accept-reset`、`--deep` 四次运行共 40 次 rclone 调用，全部带 `--config` 和 `--crypt-no-data-encryption=false`。`RCLONE_` 变量的拒绝和远端类型检查也没动 |
| 误删有效备份 | 没有新路径 | 这次新增的删除只有 `rm -f` 基线文件。轮换逻辑的改动都是往“更不轮换”的方向收紧：以前格式不对的基线被忽略后照常轮换，现在是退出码 9。残留的是 N1 |
| 测试钩子泄漏、`QM_BACKUP_TEST` 判断不严 | 没有 | K1、K2、K3，见上 |
| 泄露 | 没有 | 探针 K9：新加的日志行、status 字段、基线文件里找不到盐的 sha256（完整和前 16 位）和四个合成标记；基线文件权限 0600，内容只有日期、写入时间、目的地、迹象代码 |

## 三、预登记

- 顺序成立：fcba63a 是 05:54:27，fb90cb9 是 06:04:10，作者时间和提交时间一致。
- fcba63a 只增不删：只动一个文件，`38 insertions(+), 0 deletions`，全部是文件末尾新增的第 13 节。
- fb90cb9 没有改第 13 节：我把两个提交里“## 13.”到文件末尾的内容取出来比，逐字相同。第 0、9、10、11 节也没有被动到。
- fb90cb9 在文档里删了 3 行，都是第 13 节预先登记过要改的：第 6 节的恢复命令（P3-7）、第 12.1 节第 4 步（C1）、第 12.2 节的口令说明（P3-5，原句保留，句末加了内容）。
- 实现和预登记一致。唯一的出入是 P3-2 的范围：我上一轮建议的是“不等于任何一份现存有效备份的日期时忽略”，预登记写成了“早于最早一份有效备份”，代码照预登记实现。这个替换正是 N1 里空档日那种写法没被拦住的原因。

## 四、gen_ca.sh 的 diff

`git diff 72904ce..fb90cb9 -- deploy/mobile/user/gen_ca.sh`：`4 insertions(+), 3 deletions(-)`，一共三处，全部是文字：

1. 文件头注释里 `ca.key` 那一行（一行变两行）；
2. 第 85 行 `die "…"` 的提示文字；
3. 第 176 行 `echo "…"` 的提示文字。

没有改到任何命令、条件、变量或 openssl 参数。`bash -n` 通过。`tests/v2/test_install_prep.py` 整个文件 11 passed。新的 `echo` 文字在测试输出里能看到（见 N2 的失败输出），说明新提示确实是脚本打出来的。

## 五、问题清单（都是 P3）

### N1（P3）伪造的基线还剩两种写法能让原盐备份被悄悄删掉

- 现象（探针 K4a、K4b，合成目录加假 rclone）：
  - 先备份 11-15、11-16，换盐，手写基线文件 `baseline=2026-11-17` 加正确的 `dest=`，以 11-17 为今天、`--keep 1` 运行：退出码 0，`reset` 为空，11-15、11-16 被删。
  - 同样的准备，以 11-18 为今天运行（11-17 那天没有备份）：退出码 0，两份被删。
- 原因：比对时跳过所有早于基线的备份。基线等于今天，或落在上一份之后的空档日，上一份就被跳过，换盐就看不出来。
- 前提和上一轮的 J19 一样：有人能写本机状态目录。文件名里的哈希由目的地算出，目的地不是秘密。所以定 P3。
- 两条便宜的检查能把这两种写法都堵上，而且不会误伤正常流程：
  1. 普通运行（不带 `--accept-reset`）里，基线必须**早于今天**。正常的基线只由 `--accept-reset` 写成当天的日期，而当天再跑普通运行会因为已有 OK 以退出码 10 结束，走不到比对这一步。所以普通运行走到比对时，合法的基线一定早于今天。
  2. 基线日期必须**等于某一份现存有效备份的日期**（上一轮的原建议）。`--accept-reset` 要求当天已有有效备份才会写基线，所以合法的基线一定对应一份备份。
  - 两条都加上之后，伪造的基线最晚只能写成上一份的日期，而上一份照样会被比对（K4c 已经是这样）。
- 文档里建议加一句：基线文件没有防伪，能写状态目录的人就能写它。

复现：
```
cd ~/c3_scratch/judge_crypt/probe
python -m pytest -q -s -p no:cacheprovider -o addopts="" --rootdir . test_judge_probe5.py -k K4
```

### N2（P3）`test_gen_ca_outputs_formats_permissions_and_encrypted_ca_key` 的偶发失败：根因是测试夹具的竞争

- 能稳定复现。把这个用例钉在一个核上跑 20 次：

| 条件 | 通过 | 失败 |
|---|---|---|
| fb90cb9，不钉核（当时有别的 pytest 在跑），25 次 | 25 | 0 |
| fb90cb9，钉在一个核上，20 次 | 5 | 15 |
| fb90cb9，钉在一个核上，同核再放 6 个空转进程，20 次 | 5 | 15 |
| **72904ce（文字改动之前），钉在一个核上，20 次** | 4 | 16 |
| 72904ce，不钉核，20 次 | 20 | 0 |
| fb90cb9，用 LD_PRELOAD 把 openssl 的 `tcsetattr` 推迟 0.3 秒，1 次 | 0 | 1 |

- 每次失败的都是同一句断言：`assert PHRASE not in out_text`。输出里口令紧跟在提示后面，例如 `Enter pass phrase for …/ca.key:qm-test-ca-phrase-519c5b14`。
- 根因：openssl 问口令时先把提示写到终端，然后才关掉终端回显。测试夹具 `_gen_tty` 一看到提示里的冒号就立刻把口令写进伪终端。如果写入发生在 openssl 关回显之前，终端就把口令回显出来，`out_text` 里就有了口令。两个进程抢同一个核时，openssl 写完提示就被换下去，这个窗口很容易被踩中。最后一行的延迟注入直接证明了这个机制。
- 判断：
  - 和这次的文字改动无关，旧版本失败率一样。
  - 不是 `gen_ca.sh` 的缺陷，脚本没有打印口令；人打字不可能这么快。
  - 开发者说的“并发的 pytest”是诱因，不是根因。只要机器忙，这个用例以后还会在回归里偶发失败。
- 修法（只改测试）：`_gen_tty` 写口令之前，先等伪终端的回显关掉。例如循环检查 `termios.tcgetattr(fd)[3] & termios.ECHO == 0`，带截止时间，再 `os.write`。
- 这个文件不属于 D8 脚本，问题也早于本分支，所以不作为合入条件。

复现：
```
bash ~/c3_scratch/jr4_genca2.sh    # 钉核、同核负载、延迟注入；输出在 ~/c3_scratch/jr4/genca2.out
bash ~/c3_scratch/jr4_genca3.sh    # 72904ce 对照；输出在 ~/c3_scratch/jr4/genca3.out
```

### N3（P3）测试缺口：我做的 10 个变异里 4 个存活

| 变异 | 结果 | 说明 |
|---|---|---|
| X01 基线文件没有 `dest=` 行时不查目的地 | **存活** | 原代码的行为是对的（K4g 退出码 9），但没有测试。补一个参数：只有 `baseline=` 一行的文件 |
| X02 提示里列的日期换成全部有效备份（含今天） | **存活** | 两条断言都是子串匹配，多列了也能过。断言改成匹配到行尾 |
| X04 `QM_BACKUP_TEST` 以 1 开头就放行（`11`、`1x`） | **存活** | 测试只试了 `0`、空串、`yes`。加一个 `11` |
| X10 基线早于最早一份时不清空 `BASELINE` | **存活** | 等价变异：这时没有任何备份早于基线，跳过不了什么；差别只在 status.json 的 `baseline` 字段。可以不管 |
| X03 提示里只列第一份要删的 | 被抓住 | |
| X05 基线不对时只写日志、不拦轮换 | 被抓住 | 5 个用例失败 |
| X06 基线文件每次都删 | 被抓住 | |
| X07 判断“剩下最早的一份”时不排除刚删掉的 | 被抓住 | |
| X08 钩子名单里漏掉 `QM_CRYPT_TMP` | 被抓住 | |
| X11 开始那行日志不写“今天”和钩子 | 被抓住 | |

亲手复现的开发者变异 7 个（T01、T02、T05、T06、T08、T10、T11）全部被抓住，抓住它们的用例和开发者结果文件里写的一致。我这次不用 `-x`，所以 T08、T10、T11 能看到全部失败的用例（分别是 7、5、3 个）。

每个变异都确认真的改到了代码（替换前检查原文只出现一次，替换后 `git diff` 不为空）、过了 `bash -n`，跑完用 `git checkout` 还原。结果在 `~/c3_scratch/jr4/mut.out`，脚本是 `~/c3_scratch/jr4_mut.sh`。

### N4（P3）文档里还有三处和 D14 不一致或已经过时
- `deploy/mobile/user/README.md` 第 184 行“常见错误”表：“两个脚本都不覆盖已有文件。确认旧文件已经离线备份，自己挪走后再运行”。对 `gen_ca.sh` 来说，旧的 `ca.key` 按 D14 不备份。脚本自己的提示已经改对了，这一行没跟上。
- `docs/v2/sensitive_crypt_backup.md` 第 457 行（第 12.1 节）：“`gen_ca.sh` 文件头和 README 里写的是‘离线备份’…以本节为准”。这两处现在已经改了，这句话过时了。
- 同一文件第 11 行开头引用的 D8 表还写着“私有 CA 私钥：只放离线 U 盘（两份）”。第 12 节已经声明取代它，但第 11 行自己没有任何指向。建议加一个“见第 12 节，D14 已改”的注。

### N5（P3）手动删到基线当天之后一直退出码 9；提示没说基线之前的备份以后的去向
- 探针 K6：确认之后（基线 11-13），站长手动删掉 11-11、11-12、11-13。之后 11-14、11-15 每天都是退出码 9（`baseline_invalid`，基线早于最早一份），不轮换，直到再跑一次 `--accept-reset`。再确认之后恢复正常（退出码 0）。
- 方向是安全的（只会多报、不会多删），文档也写了“重新跑一次 `--accept-reset`”。但文档把这种情况叫“基线文件被手工改坏”，站长删备份时想不到会走到这里。建议在第 7 节补一句：手动删掉基线当天及更早的备份，也会报 `baseline_invalid`。
- 提示写“输入 yes 之后不会删任何备份（还没到 keep 的份数）”时，站长可能以为原来的备份安全了。实际上确认之后，基线之前的备份会在以后的轮换里不比对就删掉。建议提示里加半句。

### N6（P3）两个小问题
- 上一版（078faf0）写的基线文件叫 `baseline`，新代码只认 `baseline.<哈希>`，旧文件被悄悄忽略（K4h：退出码 9，日志里没有提到它）。脚本还没上线，没有真实的旧文件，所以没有实际影响；方向也是安全的。
- status.json 的 `reset` 里同一个代码会重复，例如 `["baseline_invalid", "salt_changed", "salt_changed"]`（和两份旧备份各比出一次）。不影响判断，去重会更好读。

## 六、跑过的东西

| 项 | 结果 |
|---|---|
| 开发测试 `tests/v2/test_backup_sensitive_crypt.py` | 125 passed（107.6 秒） |
| `tests/v2/test_install_prep.py` 整个文件 | 11 passed |
| Judge 探针 `probe/test_judge_probe5.py`（K1–K9，34 个用例） | 34 passed；每个用例只打印观察到的事实，PASS 不代表行为是对的 |
| 变异 17 个（开发者的 7 个加我的 10 个） | 13 个被抓住，4 个存活（N3） |
| gen_ca 偶发失败的复现 | 见 N2 |

没有重跑的：上一轮的 47 个探针、61 个变异、真 rclone 隔离运行和第 12 节演练。这一轮的 diff 没有动到 `rc()`、快照、核对、OK 清单、分类这些部分，开发者重跑的 55 个旧变异我只核对了结果文件，没有亲手再跑。

复现：
```
# WSL 里
source ~/miniforge3/etc/profile.d/conda.sh; conda activate quantmind
bash ~/c3_scratch/jr4_run1.sh     # 开发测试、install_prep、探针 5；输出 ~/c3_scratch/jr4/run1.out
bash ~/c3_scratch/jr4_mut.sh      # 17 个变异；输出 ~/c3_scratch/jr4/mut.out
```

## 七、约束执行情况

- 没有打开、列出或创建 `~/.local/share/quantmind/personal/`。没有碰真实的 `~/.config/rclone`、crontab 和任何真实的 rclone 远端。这一轮没有用真 rclone 二进制。
- 备份脚本的所有运行都用合成目录和假 rclone，HOME 指到 pytest 的临时目录。“正式运行”的探针（K1、K3）没有设钩子，但 HOME 是临时目录，rclone 配置指到不存在的文件，实测 rclone 调用 0 次。
- 没有改开发工作树，没有提交，没有 push，没有用 git stash，没有碰主仓库，没有重启服务，没有杀别人的进程。
- 重测试和变异都经过 `heavy_run.sh`（4G），在悉尼时间 17:33–18:26 跑完，没有进禁跑时段。gen_ca 的单用例循环是轻量的，直接跑；其中“同核 6 个空转进程”只占一个核，最长 150 秒，已结束。
- Judge 工作树最后是干净的（fb90cb9，`git status --short --ignored` 为空）。`/dev/shm` 和 `/tmp` 里没有残留。72904ce 的对照是用 `git archive` 导出到临时目录跑的，跑完已删。

---

# 复核（750b528）（2026-11-17）

- 对象：fb90cb9 之后的三个提交。4066e63 是预登记补充五（第 14 节），63086a2 是代码、测试和文档，750b528 只改测试（为了杀死 Z06）。
- 接手说明：这一轮先由前一位 Judge 开始，他停在半路，由我接着做完。他已经写好并排进队列的 `jr5_run1.sh`（开发测试、旧测试回归、探针 5 和 6、11 个变异），我没有重跑，等它自己跑完后直接用了结果；他的 `jr5_genca.sh`（gen_ca 钉核循环和延迟注入）已经有结果，也没有重跑。我新加的是：`jr6_n2.sh`（自己写的假 openssl）、`jr6_mut.sh`（我的 5 个变异，加上亲手复现 X01、X04）、探针 7。
- 所有测试、探针和变异都在 Judge 工作树 `~/c3_scratch/judge_crypt/wt`（detached 在 750b528）或者 `git archive` 导出的临时树里跑，没有碰开发工作树。
- 开发者的自述只当索引用，下面每一条都是我自己核实过的。

## 结论：通过

- 没有 P1、P2。N1–N6 都按预登记第 14 节改了，开发者自述的数字也都属实。
- 我关心的三类风险里，crypt 降级和测试钩子泄漏这两类，这次的 diff 根本没有碰到相关代码。误删有效备份这一类，这次的改动只是往“更不轮换”的方向收紧，没有新增删除路径。
- 不过 N1 没有完全关上。新发现的两种伪造写法（N7）仍然能让原盐备份被删，其中一种是在站长照日志提示跑 `--accept-reset` 时直接删的，而且不弹确认。另外有两个和删除有关的变异存活（N8）。
- 这些都和上一轮 N1 的前提相同：攻击者要能写本机的状态目录。能写状态目录的同一个用户，本来就能用同一份 rclone 配置直接删远端备份，所以伪造基线并没有给他额外的能力。因此仍定 P3，不阻塞合入。建议 N7 的第一条修法和 N8 的两条测试排进下一次改动。

| 编号 | 级别 | 一句话 |
|---|---|---|
| N7 | P3 | 还有两种伪造基线能删原盐备份：①基线写成今天，站长照提示跑 `--accept-reset`，脚本不提示就删；②基线写成换盐后第一份（被退出码 9 拦下的那份）的日期。文档里“最多写成上一份的日期，而上一份照样会被比对”的说法过于乐观 |
| N8 | P3 | 测试缺口：两个和删除有关的变异存活。J1：基线当天那份也跳过比对。Y2：基线可以对应残缺或无效的目录 |
| N9 | P3 | N5 的提示只改了“不会删”那一支；“会马上删掉”那一支没提剩下的旧备份以后会不经比对就删掉 |
| N10 | P3 | 文档小出入：README 第 5 步和 `gen_keystore.ps1` 第 163 行还写着 keystore“不放云盘”，和 D14 的“另在单独的 crypt 远端放一份”字面上冲突 |

N1–N6 本身：N1、N3、N4、N5、N6 已关闭；N2 已关闭，也不会误伤（见下）。

## 一、开发者自述逐条核实

| 自述 | 核实结果 |
|---|---|
| crypt 和 install_prep 共 147 passed | 属实。Judge 工作树 750b528 上 `147 passed in 127.63s`（jr5/run1.out） |
| gen_ca 测试钉单核 40 次 0 失败 | 属实，而且更严的条件下也成立：钉在 CPU 15 上 40 次 0 失败；同一个核再放 6 个空转进程，20 次 0 失败（jr5/genca.out）。上一轮同样的条件是 20 次失败 15 次 |
| 上一轮 10 个变异抓住 9 个，X10 是等价变异 | 属实（cr8_mut.out）。X01、X02、X04 我亲手复现，都被抓住，见 N3。X10 的等价性我同意：基线早于最早一份时，没有任何备份早于它，跳过不了什么 |
| Z01–Z06 全部抓住，Z06 是补了测试才抓住的 | 属实。Z06 在 63086a2 上存活（cr8_mut.out），在 750b528 上被抓住（cr10_z06.out，和我前任的 jr5 mut.out 都是这样）。Z01、Z02 我也亲手复现了，都被抓住 |
| PTY 驱动的 3 个、T01–T12 都抓住 | 结果文件属实（W01–W03、T01–T12 全部 KILLED）。我亲手复现了 W02，另外又做了 Y5、Y6、J4 三个驱动变异，都被抓住。T 系列这一轮没有亲手再跑 |

两点说明：
- 开发者的变异是在开发工作树的 63086a2 上跑的（悉尼 05:43–06:25），用了 `-x`，跑完逐字还原。开发工作树现在是干净的（750b528，`git status` 为空）。
- 63086a2 的提交时间是 01:32，在禁跑时段里，但那只是提交，没有跑测试。测试在 21:21 跑，变异等到 05:05 之后才提交到队列。

## 二、预登记

- 顺序成立：4066e63 的时间是 11-16 20:36:19，早于 63086a2（11-17 01:32:33）和 750b528（06:59:24）。cr8_ev1.out（20:37:54）证明新测试是先在 fb90cb9 的脚本上跑的：K4a、K4b、N5、N6 的 6 个用例失败，旧驱动上伪终端测试的 3 个用例失败。脚本是这之后才改的。
- 4066e63 只增不删：只改一个文件，`61 insertions, 0 deletions`。
- 第 14 节从 4066e63 到 750b528 逐字相同，后两个提交没有动它。
- 63086a2 改到的前面几节，都是第 14 节预先登记过要改的：第 11 行的 D8 表（14.4）、第 7 节的 `baseline_invalid` 说明（14.5）、第 8 节新加的“第 14 节的实现”（含 X10，14.1）、第 12.1 节开头（14.4）。
- 实现和预登记一致。

## 三、N1–N6 逐条

### N1 基线伪造：要求的写法全部退出码 9（F4 是 6），一份不删；但另有两种能绕过（N7）

探针 5 的 K4 和探针 6，跑在合成目录加假 rclone 上，每个用例都是先备份 11-15、11-16，再换盐：

| 写法 | 结果 |
|---|---|
| K4a 基线等于今天（上一轮能绕过） | 退出码 9，`baseline_invalid`、`salt_changed`，一份没删 |
| K4b 基线是上一份之后的空档日（上一轮能绕过） | 退出码 9，一份没删 |
| F5 基线日期上确实有一份有效备份，但那份在另一个目的地（quantmind_trial） | 退出码 9，一份没删 |
| F6 把另一个目的地的真基线文件原样拷成本目的地的文件名 | 退出码 9，一份没删 |
| F3 基线写成昨天，昨天那个目录是残缺的（没有 OK） | 退出码 9，一份没删 |
| F4 基线写成昨天，昨天那份的 OK 和目录对不上（无效备份） | 退出码 **6**（有无效备份，优先报 6），`reset` 里有 `baseline_invalid`，一份没删 |
| F7 两行 `baseline=`、行尾空格、两行 `dest=`、`dest` 行尾空格 | 都是退出码 9，一份没删。两行 `baseline=` 时取第一行（11-16），上一份照样比对，报 `salt_changed` |
| K4c–K4i（等于上一份、未来、明天、早于最早一份、没有 `dest=`、旧文件名、CRLF） | 都是退出码 9，一份没删，和上一轮一样 |

你要求的“旧写法两种加新写法至少两种”全部满足。新写法里，F5 对应“目的地不对”，F3、F4 对应“昨天恰好有一份无效备份”。

### N2 回显等待：off / on / flicker 三种结果都对，不会误伤真 openssl

开发者的测试 `test_pty_driver_fails_whenever_the_program_does_not_keep_echo_off`（off / on / flicker）3 个用例全部通过。我另写了一个假 openssl（`~/c3_scratch/jr6_n2.py`），时序和开发者的不同，驱动用默认的 `echo_wait=5`：

| 假 openssl 的行为 | 结果 | 口令是否出现在输出里 | 残留进程 |
|---|---|---|---|
| off：先关回显再读 | 通过，问了 4 次（2.8 秒） | 否 | 0 |
| 1 秒后才关回显 | 通过（6.8 秒） | 否 | 0 |
| 4.2 秒后才关回显 | 通过（19.5 秒） | 否 | 0 |
| 6 秒后才关回显 | 判失败：“5.0 秒内回显没有稳定关掉” | 否 | 0 |
| 关 0.4 秒、开 0.1 秒、再关、再读 | 通过：中途打开时重新计时 | 否 | 0 |
| 一直不关回显 | 判失败 | 否 | 0 |
| 关回显 1 秒、打开、再读 | 通过：口令是在回显关着的时候写进去的，不会被回显 | 否 | 0 |

前任用 LD_PRELOAD 把真 openssl 的 `tcsetattr` 推迟，结果是：推迟 0.3 秒和 3 秒都通过；推迟 6 秒判失败，口令不出现在输出里，也没有残留的 openssl 进程（jr5/genca.out）。

会不会误伤真实的慢机器：基本不会。
- OpenSSL 打印提示、刷新输出之后，紧接着就在同一个进程里关回显，中间只隔几条系统调用。要超过 4.5 秒，只能是这个进程被调度器连续停住 4.5 秒以上。
- 实测在同一个核上放 6 个空转进程，20 次也没有一次失败。
- 万一真的超时，结果是测试大声失败、报“回显没有关”，口令不会泄露，测试也不会时好时坏地通过。
- 正常情况下的代价只是每次问口令多等 0.5 秒。
- 可选的改进：把 5 秒上限放宽到 15–30 秒。这只会拉长失败的那种情况，不影响正常运行。不作为问题记。

附带一点：前任 jr5/genca.out 的 G 段在导出树里跑 install_prep 整个文件，得到“2 failed”。我查过，这是导出树造成的假象，不是代码问题：
- 导出树不是 git 仓库，所以 `refuses_repo_paths` 那条测试的前提不成立；
- 导出时没有带上网关依赖的其他模块，所以 TLS 那条测试跑不起来。
- 在 Judge 工作树里跑，14 个全部通过。

### N3 X01、X02、X04 现在会被抓住

| 变异 | 结果（Judge 亲手） |
|---|---|
| X01 没有 `dest=` 行时不查目的地 | 被抓住：`test_a_bad_baseline_file_is_refused_with_exit_9[baseline=2026-11-16\n-目的地不是这次的]` |
| X02 提示里列出全部有效备份 | 被抓住：2 个用例失败（整行匹配生效） |
| X04 `QM_BACKUP_TEST` 以 1 开头就放行 | 被抓住：`[11]` 和 `[1x]` 两个用例失败 |

### N4 文档残留：已清掉，剩一处措辞（N10）

在 750b528 上对整个仓库（不含 `docs/v2/judge`）搜“U 盘 / U盘 / 离线备份 / 离线 U / 加密盘 / 离线保存 / 离线存”，逐条看过：
- 和 CA 私钥有关的残留：没有了。
  - README 常见错误表（第 185 行）改成“CA 的 `ca.key` 按 D14 不备份，用 `shred -u` 销毁”；
  - 第 12.1 节开头那句过时的话已删；
  - 第 11 行的 D8 表加了“**已由 D14 改**：CA 私钥不备份……keystore 除了两份 U 盘，另在单独的 crypt 远端放一份。见第 12 节”。
- 剩下的命中都在允许范围内：
  - keystore 放两份 U 盘的地方：README 第 41、42、153 行，doc 第 466、492 行，`gen_keystore.ps1` 第 18、85、163 行；
  - crypt 口令“离线保存”：doc 第 10、125、132、133、179、338 行，和 U 盘、CA 无关；
  - doc 第 474 行“不要拷到 U 盘”，是对的；
  - 预登记里的引文：doc 第 563–565、636–639 行。
- `gen_ca.sh` 和 `gen_keystore.ps1` 自 fb90cb9 以来没有改动。

### N5 已改；“会马上删掉”那一支漏了（N9）

- 第 7 节重写成三部分：怎么会走到这里（多半是手动删了备份）、表现、怎么恢复。
- 日志里 `baseline_invalid` 那一行本身就写了原因，也指向 `--accept-reset`（Z06 被抓住）。
- K6 复跑：手动删掉基线前的备份后，每天退出码 9；重新确认一次后恢复成 0。
- “不会删任何备份”那一支的提示补了半句，测试用整行匹配。

### N6 已改

- 旧文件名 `baseline` 存在时，日志写一行提示：K4h 里 `mentioned_in_log True`，Z03 被抓住。
- `reset` 去重：K4a 是 `['baseline_invalid', 'salt_changed']`，不再重复；Z04 被抓住。

## 四、回归（对比 fb90cb9）

| 项 | 结果 |
|---|---|
| fb90cb9 的测试文件跑 750b528 的脚本 | 125 passed：旧行为没有被破坏 |
| 开发测试（crypt 加 install_prep） | 147 passed |
| 探针 5（K1–K9）、6（F1–F8） | 42 passed（PASS 只表示跑完；行为看打印出的事实，见上） |
| 探针 7（G1、G2） | 2 passed，事实见 N7、N9 |
| 脚本的 diff | 只改了三处：基线校验（第 214–228 行）、`note_reset` 去重、`--accept-reset` 提示里补的半句。`rc()`、`--crypt-no-data-encryption`、钩子、`RCLONE_` 检查、`purge` 和 `rm` 都没有出现在 diff 里 |

我自己构造的变异：

| 变异 | 结果 |
|---|---|
| J1 基线当天那份也跳过比对（`<` 改成 `<=`） | **存活**，见 N8 |
| J2 只有一份要删时，提示说“不会删任何备份”，但照删 | 被抓住 |
| J3 只和上一份比，不和要删的那几份比 | 被抓住（4 个用例失败） |
| J4 伪终端驱动的稳定窗口从 0.5 秒改成 0.15 秒 | 被抓住（flicker） |
| J5 `reset` 去重改成前缀匹配 | 存活。只有两条路径一条是另一条前缀时才会少记一个代码，而且只影响 status.json，不影响退出码。不记为问题 |

前任这一轮构造的变异：

| 变异 | 结果 |
|---|---|
| Y1 “基线不能是今天”在 `--accept-reset` 里也生效 | 存活。这其实是 N7 建议的方向，没有测试钉住 `--accept-reset` 遇到基线等于今天时的行为 |
| Y2 基线只要对应某个日期目录就算（残缺、无效的也算） | **存活**，见 N8 |
| Y3 `--accept-reset` 里不查“等于某份有效备份” | 被抓住 |
| Y4 基线对不上任何一份备份时不清空 `BASELINE` | 被抓住 |
| Y5 驱动在回显中途打开时不重新计时 | 被抓住 |
| Y6 驱动等不到时悄悄放弃 | 被抓住 |

每个变异都先检查原文只出现一次、`bash -n` 通过，跑完用 `git checkout` 还原。结束时 Judge 工作树干净（750b528，`git status --short --ignored` 为 0 行）。

## 五、三类风险

| 风险 | 结论 | 依据 |
|---|---|---|
| crypt 降级成明文 | 没有 | diff 没有碰 `rc()` 和远端检查。K8：正常运行、退出码 9、`--accept-reset`、`--deep` 一共 40 次 rclone 调用，全部带两个参数 |
| 测试钩子泄漏 | 没有 | 钩子代码没动。K1（5 个钩子各取空串和 `x`）、K2（`QM_BACKUP_TEST` 取 9 种近似值）里，每个用例都断言退出码 2、rclone 调用 0 次，全部通过。K3 的正式运行是退出码 8、调用 0 次、日志写“测试钩子：无”。X04 现在会被抓住 |
| 误删有效备份 | 没有新增的删除路径 | 这次新增的只有更多拦截（退出码 9）。`purge` 和 `rm -f "$BFILE"` 没有改动。剩下的都是伪造基线这个已知前提下的绕过（N7），以及测试缺口（N8） |
| 泄露 | 没有 | K9：日志、status、基线文件里找不到盐的哈希和合成标记；基线文件权限 0600 |

## 六、问题清单（都是 P3）

### N7（P3）还有两种伪造基线能删原盐备份；第 7 节的防伪说法过于乐观

1. **伪造基线等于今天，然后站长照提示跑 `--accept-reset`**（F1、G2）：
   - 普通运行正确地拦下了：退出码 9，`baseline_invalid`、`salt_changed`。
   - 站长照提示跑 `--accept-reset`（keep 1）时，结果是退出码 0、“不需要确认”、**不弹提示**，11-15、11-16 两份原盐备份当场被删。F1 里站长准备回答 no，根本没有被问到。
   - keep 9 的时候，确认这一步什么都不删，但伪造的基线留了下来；第二天普通运行（keep 1）退出码 0，三份旧备份一起被删（G2）。
   - 原因：“普通运行时基线不能是今天”这条只在 `ACCEPT=0` 时查。`--accept-reset` 里，基线等于今天会被当成合法基线，比对时跳过所有更早的备份。
2. **伪造基线等于换盐后第一份备份的日期**（F2）：
   - 第一天换盐，退出码 9 拦下，但当天的新盐备份已经传上去了。
   - 第二天把基线写成第一天的日期：这一天确实有一份有效备份，而且早于今天，所以能通过所有检查。上一份照样被比对了，但它本身就是新盐，比不出变化。
   - 结果：退出码 0，11-15、11-16、11-17 全被删。
- 前提和 N1 一样：要能写本机状态目录（同一个用户也能直接用 rclone 配置删远端），所以定 P3。
- 建议：
  - 对第 1 条：`--accept-reset` 里**不使用已有的基线**做跳过，总是和上一份以及每一份要删的备份比，有迹象就提示。代价只是同一天第二次确认时要再回答一次 yes。顺手给 Y1 方向补一条测试。
  - 对第 2 条：不加密钥就无法区分，没有便宜的修法。把第 7 节“只能让手写的基线最多写成上一份备份的日期，而上一份照样会被比对”改成如实的说法：能写状态目录的人可以让脚本跳过比对、轮换掉旧备份；这和他能直接用 rclone 删备份是同一级别的风险。
- 复现：
  ```
  cd ~/c3_scratch/judge_crypt/probe   # conftest 指向 ~/c3_scratch/judge_crypt/wt（检出 750b528）
  python -m pytest -q -s -p no:cacheprovider -o addopts="" --rootdir . test_judge_probe6.py -k "F1 or F2"
  python -m pytest -q -s -p no:cacheprovider -o addopts="" --rootdir . test_judge_probe7.py -k G2
  ```

### N8（P3）测试缺口：两个和删除有关的变异存活

- **J1**（`before_baseline` 把基线当天也算进去）：
  - 确认之后的第二天如果又出现重置，上一份恰好就是基线当天那份，会被跳过，更早的也全被跳过，于是一处比对都没有，照常轮换。
  - 现在的代码是对的，但第 7 节第 5 条“基线之后再出现的变化照样报退出码 9”没有测试。
  - 建议：确认（11-17）之后，11-18 再换一次盐，以 keep 1 运行，必须退出码 9、11-17 不删。
- **Y2**（基线只要对应某个日期目录就算，残缺、无效的也算）：
  - 现在的代码在 F3、F4 里是对的（退出码 9 和 6，一份不删），但开发测试里没有对应的用例。
  - 建议：把 F3（残缺目录）写成开发测试，结果必须是退出码 9、原盐备份一份不删。
- 复现：`bash ~/c3_scratch/jr6_mut.sh`（J1），`bash ~/c3_scratch/jr5_run1.sh` 的变异段（Y2）。两个都要经 `heavy_run.sh` 跑。

### N9（P3）“会马上删掉”那一支的提示没说剩下的旧备份以后会不经比对就删掉

- G1：keep 2，有 11-14、11-15、11-16 三份旧备份，换盐后确认。提示是“会马上删掉这些备份（删了不能恢复）：2026-11-14 2026-11-15”，全文没有“不经比对”。第二天，11-16（原盐）不经比对就被删了（退出码 0）。
- 第 7 节里有这句话，但提示里只有“不会删”那一支有。
- 建议：两支都加半句，例如“另外 11-16 以后会在轮换时不经比对就删掉”。
- 复现：`test_judge_probe7.py -k G1`。

### N10（P3）keystore“不放云盘”和 D14 字面上冲突

- `deploy/mobile/user/README.md` 第 42 行写“放 U 盘或加密盘，不要放云盘”，下一行又按 D14 写“另外再在一个单独的 crypt 远端放一份”。
- `gen_keystore.ps1` 第 163 行的提示只写了“不放云盘”。
- 意思能读懂：指的是不要放明文。建议写成“不要把明文放云盘；按 D14 另在单独的 crypt 远端放一份加密的”，ps1 的提示同步改。

## 七、跑过的东西

| 项 | 结果 | 文件 |
|---|---|---|
| 开发测试、旧测试回归、探针 5 和 6 | 147 / 125 / 42 passed | `~/c3_scratch/jr5/run1.out`（前任脚本 `jr5_run1.sh`，经 heavy_run，07:42–07:46） |
| 前任的 11 个变异（Y1–Y6、Z01、Z02、Z06、W02、X02） | 9 个被抓住，Y1、Y2 存活 | `~/c3_scratch/jr5/mut.out`（07:46–08:00） |
| gen_ca 钉核、同核负载、延迟注入 | 见 N2 | `~/c3_scratch/jr5/genca.out`（前任，轻量） |
| 我的假 openssl 和开发者的驱动测试 | 见 N2 | `~/c3_scratch/jr6/n2.out`（轻量，约 1 分钟，导出树） |
| 我的变异 J1–J5、X01、X04，探针 7 | 5 个被抓住，J1、J5 存活；G1、G2 | `~/c3_scratch/jr6/mut.out`（`jr6_mut.sh`，经 heavy_run，08:12–08:23） |

## 八、约束执行情况

- 没有打开、列出或创建 `~/.local/share/quantmind/personal/`。没有碰真实的 `~/.config/rclone`、crontab 和任何真实的 rclone 远端。备份脚本的所有运行都用合成目录、假 rclone，HOME 指到 pytest 的临时目录。
- 没有改分支，没有提交，没有 push，没有 stash，没有碰主仓库和开发工作树（结束时开发工作树在 750b528，`git status` 为空）。没有杀任何进程。
- 重测试和变异都经过 `heavy_run.sh`（4G），在悉尼时间 07:42–08:23 跑完，没有进禁跑时段。gen_ca 的循环和假 openssl 是轻量的，直接跑。
- Judge 工作树最后是干净的（750b528，`git status --short --ignored` 为 0 行）。`/tmp`、`/dev/shm` 没有残留。

---

# 复核（220c723）（轻量，2026-11-17 跑，11-20 写完）

- 对象：bd2c705（预登记补充六，第 15 节）和 220c723（N7–N10 的代码、测试、文档）。
- 所有测试、探针和变异都是我在 Judge 工作树（detached 在 220c723）上亲手跑的，只经过一次 `heavy_run`（悉尼 11-17 15:19–15:35，不在禁跑时段）。11-20 接着写报告时，先查了这次后台任务的结果，任务已经正常结束（rc=0），没有重跑任何东西。
- 输出在 `~/c3_scratch/jr7/run.out` 和 `mut.out`，脚本是 `~/c3_scratch/jr7_run.sh`，新探针是 `~/c3_scratch/judge_crypt/probe/test_judge_probe8.py`。

## 结论：通过

- N7–N10 都按第 15 节改了。没有 P1、P2。
- 新增 1 条 P3（N11，测试缺口），不阻塞合入。

| 编号 | 级别 | 一句话 |
|---|---|---|
| N11 | P3 | 变异 K2 存活：`--accept-reset` 只在基线等于今天时才不借用，更早的有效基线照样用来跳过比对，现有测试抓不到。第 15.1 节第 1 条“每次都比”缺一条测试 |

## 一、开发者自述

| 自述 | 核实结果 |
|---|---|
| 156 passed | 属实。Judge 工作树 `156 passed in 175.60s`。install_prep 整个文件也在里面，包括对 ps1 的静态检查 |
| 14 个变异抓住 13 个，J5 存活、认为等价 | 结果文件属实（cr11_mut.out）。J5 在上一轮我就判过“不记为问题” |
| 新测试在 750b528 上会失败 | 属实。cr11_ev.out：在 750b528 的脚本上，F1、G2、F2（两种参数）、G1、cron 用例共 6 个失败；cr11_ev2.out：同一天第二次确认那条测试也失败 |
| 预登记顺序 | bd2c705（13:01:40）早于 220c723（13:26:03）。bd2c705 只增不删（38 行）。第 15 节到 220c723 逐字没变，第 14 节也没变。文档的其他改动在第 7、8 节，都是第 15 节预先登记过的 |

## 二、重点 1：ok_sha256 绑定

伪造方法都是同一套准备：先备份 11-15、11-16，换盐；11-17 普通运行被拦下（退出码 9），但新盐备份已经上传。然后手写基线 `baseline=2026-11-17`，以 11-18 为今天、keep 1 运行。

| 伪造写法 | 结果 |
|---|---|
| F1 重放（基线等于今天，站长照提示跑 `--accept-reset`，回答 no） | 弹出提示，列出了 `salt_changed`；退出码 9，一份没删（上一轮是不提示就删） |
| G2 重放（同样的伪造，keep 9，回答 no，第二天 keep 1） | 两次都是退出码 9，一份没删 |
| F2 重放（没有 `ok_sha256` 行） | 退出码 9，一份没删 |
| 填另一天（11-16）的 OK 的 sha256 | 退出码 9，一份没删 |
| 用 OK 去掉末尾换行后算 sha256 | 退出码 9，一份没删 |
| 用 OK 多加一个换行后算 sha256 | 退出码 9，一份没删 |
| 用 OK 换成 CRLF 行尾后算 sha256 | 退出码 9，一份没删 |
| 正确的 sha256 写成大写 | 退出码 9，一份没删 |
| 正确的 sha256 后面加空格 | 退出码 9，一份没删 |
| 正确的 sha256 所在行用 CRLF 结尾 | 退出码 9，一份没删 |
| `ok_sha256=` 前面加空格 | 退出码 9，一份没删 |
| 正确的 sha256 截掉最后一位（63 位） | 退出码 9，一份没删 |
| 写两行，第一行错、第二行对 | 退出码 9，一份没删（只取第一行） |
| 写了 `ok_sha256=` 但值为空 | 退出码 9，一份没删 |
| 正确的 sha256（模拟同一用户从远端读到 OK 后算出来） | 退出码 0，三份全删。这是文档第 7 节已经如实承认的局限：检查只防手误和随手伪造，不防有意的同用户攻击 |

上一轮的 F3–F7、K4 系列全部还是退出码 9（F4 是 6），一份没删。

## 三、重点 2：同一天第二次 `--accept-reset`，真基线不会被误判成 invalid

探针 H3、H3b，开发测试 `test_a_second_accept_reset_on_the_same_day…`：

- keep 9 的情况（H3）：
  - 第一次确认，退出码 0。
  - 第二次回答 no：退出码 9，提示里没有 `baseline_invalid`，只有 `salt_changed`；基线文件原样不动。
  - 第三次回答 yes：退出码 0，`ok_sha256` 那一行和第一次写的一样。
  - 当天再跑普通运行，退出码 10；11-18、11-19 都是退出码 0。11-20 用 keep 2 正常轮换，没有误报。
- keep 1 的情况（H3b）：第一次确认时旧备份已经删完，基线文件也作为没用了的文件删掉了；第二次确认是“不需要确认”，退出码 0。
- 代价和预登记说的一致：同一天再确认一次，要再回答一次 yes。
- 另外，基线早于上一份时，绑定用的是基线那一份的 OK，不是上一份的。变异 K3 把它改成上一份，被开发测试抓住了。

## 四、重点 3：`gen_keystore.ps1`

- `git diff --stat 750b528..220c723`：`1 insertion(+), 1 deletion(-)`，只改了第 163 行的 `Write-Host` 文字。新的文字里没有单引号，单引号字符串的语法不受影响。
- 编码和行尾没变：两个版本都是 UTF-8 带 BOM（`efbbbf`），165 行，165 行都是 CRLF 结尾。大小从 9427 字节变成 9548 字节，差的就是那一行文字。
- README 第 5 步改成了一行，和 ps1 的说法一致。全仓库搜“云盘”，剩下的命中都是对的：README 第 24 行（目录不被云盘同步）、doc 第 484 行（CA 私钥不要拷到云盘）、第 15 节里的引文。

## 五、重点 4：我的变异，和回归

| 变异 | 结果 |
|---|---|
| K1 没有 `ok_sha256` 行就不查绑定 | 被抓住（F2 那条测试，无 `ok_sha256` 的参数） |
| K2 `--accept-reset` 只在基线等于今天时才不借用 | **存活**，见 N11 |
| K3 绑定改用上一份的 OK 来算 | 被抓住（同一天第二次确认那条测试） |
| K4 “以后不经比对就删”的名单里包含今天这份 | 被抓住（3 个用例失败） |
| K5 `ok_sha256` 取最后一行而不是第一行 | 存活，但安全上等价：两种取法都要求写对正确的 sha256，只差在“写了两行”这种情况 |

回归：
- 750b528 的测试文件跑 220c723 的脚本：133 passed，旧行为没有被破坏。
- 探针 5–8：49 passed。K8 的 40 次 rclone 调用全部带加密参数；K9 没有泄露，基线文件权限 0600，多出的 `ok_sha256` 是 OK 记号的哈希，不是敏感文件的哈希。
- 预期内的变化有两处。一是 K4c 和 F7 的“两行 baseline”现在多报一个 `baseline_invalid`，因为它们手写的基线没有 `ok_sha256` 行。二是 K5 和 G1 的提示多了“另外 … 以后轮换时会不经比对就删掉”（N9 已关闭）。
- 三类风险：
  - crypt 降级：没有，`rc()` 没动。
  - 钩子泄漏：没有，相关代码没动；K1、K2、K3 的断言照样通过。
  - 误删有效备份：没有新增的删除路径。这次的改动只会让脚本多报退出码 9、多问一次。

### N11（P3）K2 存活：`--accept-reset` 遇到更早的有效基线时，“照样比”没有测试

- 现在的代码是对的。探针 H4：11-17 确认之后，11-19 又换盐，再跑 `--accept-reset`（keep 1）。日志写“已有的基线 2026-11-17 不用来跳过比对”，和 11-18、11-15、11-16、11-17 都比了一遍，并且列出了要删的四份备份。
- 但开发测试只覆盖了“基线等于今天”的情况。如果改回 K2 那样只在基线等于今天时才不借用，没有测试会失败。
- 影响很小：被借用的是绑定过、站长确认过的基线。所以只是测试缺口。
- 建议：把 H4 写成开发测试，断言提示里能看到和基线之前那几份比出来的迹象。
- 复现：
  ```
  cd ~/c3_scratch/judge_crypt/probe   # 工作树检出 220c723
  python -m pytest -q -s -p no:cacheprovider -o addopts="" --rootdir . test_judge_probe8.py -k H4
  ```
  K2 变异见 `~/c3_scratch/jr7_run.sh`。

## 六、约束执行情况

- 没有碰 `~/.local/share/quantmind/personal/`、真实的 rclone 配置、crontab 和远端。备份脚本的所有运行都用合成目录和假 rclone。
- 没有改分支，没有提交，没有 push，没有 stash，没有杀任何进程。开发工作树在 220c723，干净。
- Judge 工作树最后在 220c723，`git status --short --ignored` 为 0 行。`/dev/shm` 没有残留。

---

# 复核（07d9964，N11）（轻量，2026-11-20）

- 对象：dc9e4f6（预登记第 16 节，+11/−0）和 07d9964（只改测试，+22 行）。
- 测试和变异都在 Judge 工作树（detached 在 07d9964）上跑，经过一次 `heavy_run`（悉尼 07:15–07:22）。输出在 `~/c3_scratch/jr8/run.out`，脚本是 `~/c3_scratch/jr8_run.sh`。

## 结论：通过

N11 已关闭：新测试抓住了 K2。另外记一条 P3（N12）：我自造的变异 L2 存活，可以补一个参数，不阻塞合入。

## 核实

| 项 | 结果 |
|---|---|
| 脚本相对 220c723 零改动 | 属实。`git diff --stat 220c723..07d9964` 只有文档（+11）和测试（+22）两个文件；`scripts`、`deploy` 下 `git diff --quiet` 为真 |
| 预登记只增不删 | 属实。dc9e4f6 只改一个文件，11 行新增、0 行删除，全部在文件末尾，就是第 16 节。07d9964 没有再动文档 |
| 顺序 | dc9e4f6（02:19:54）早于 07d9964（07:12:07）。开发者的测试和 K2 证据（cr12.out）是 05:05 之后才跑的，不在禁跑时段 |
| 新测试在 220c723 的脚本上通过、加上 K2 后失败 | 结果文件属实（cr12.out）。K2 在上一轮的探针 H4 里我就亲手看过：去掉那个修改后探针打出的事实，和这条测试断言的完全一致 |
| crypt + install_prep 157 passed | 属实。Judge 工作树 `157 passed in 165.37s` |

新测试的断言够严，覆盖了这几点：
- 日志写了“不用来跳过比对”；
- 和 11-15、11-16、11-17、11-18 每一份都比过，并且逐条断言比出来的迹象（盐不一样）；
- 提示整行匹配，列出的正是那四份；
- 回答 no 之后退出码 9，`pruned` 为空，五份备份都还在。

## 我自造的变异

| 变异 | 结果 |
|---|---|
| L1 只写“不用来跳过比对”那行日志，不真的清掉 `BASELINE` | 被抓住：新测试和同一天第二次确认那条测试都失败 |
| L2 基线恰好是上一份时照样借用（`&& [ "$BASELINE" != "$prev" ]`） | **存活**，见 N12 |

### N12（P3）L2 存活：基线恰好是上一份时，`--accept-reset` 仍借用它，没有测试覆盖

- 新测试的场景是基线 11-17、上一份 11-18，两者不同，所以 L2 那样的条件照样会清掉基线，测试抓不到。
- 抓不到的情况是：基线当天的第二天就换盐，并且当天就跑 `--accept-reset`。这时基线就是上一份，L2 会借用它，跳过基线之前的备份。
- 影响和 K2 一样小：被跳过的那几份是站长已经确认过的、绑定过的基线之前的备份。
- 建议：给新测试加一个参数，11-17 确认之后，11-18 直接换盐并跑 `--accept-reset`，断言和 11-15、11-16 也比了。
- 复现：`~/c3_scratch/jr8_run.sh` 里的 L2，要经过 `heavy_run` 跑。

## 约束执行情况

- 只用合成目录和假 rclone。没有碰 `personal/`、真实的 rclone 配置、crontab 和远端。
- 没有改分支，没有提交，没有 push，没有 stash，没有杀进程。开发工作树在 07d9964，干净。
- Judge 工作树最后在 07d9964，`git status --short --ignored` 为 0 行。

---

# 复核（84cfeb6，N12）（轻量，2026-11-20）

- 对象：c8ba703（预登记第 17 节，+8/−0）和 84cfeb6（只改测试，+14/−8）。
- 测试和变异都在 Judge 工作树（detached 在 84cfeb6）上跑，经过一次 `heavy_run`，悉尼 12:42–12:49 跑完：在 12:35 之后开始，12:55 之前结束，没有碰 13:00 的生产备份。
- 输出在 `~/c3_scratch/jr9/run.out`，脚本是 `~/c3_scratch/jr9_run.sh`。

## 结论：通过（可以合入）

N12 已关闭。没有新问题。

| 项 | 结果 |
|---|---|
| 脚本零改动 | 属实。84cfeb6 的脚本和 07d9964、220c723 都逐字相同；`scripts` 和 `deploy` 下没有任何 diff |
| 预登记只追加 | 属实。c8ba703 只改一个文件，8 行新增、0 行删除，全部在文件末尾，就是第 17 节。84cfeb6 没有再动文档。时间顺序：c8ba703（07:23）早于 84cfeb6（12:12） |
| 断言的严格程度 | 两种场景的断言是同一套：日志写了“不借用”；和每一份备份都比过，逐条断言比出来的盐不一样；提示整行列出要删的日期；回答 no 之后退出码 9，`pruned` 为空，备份一份不少。`baseline_is_prev` 场景里，换盐当天先跑普通运行，断言退出码 9，再跑 `--accept-reset`。这时上一份就是基线 11-17，正好是 L2 绕过的那种情况 |
| crypt + install_prep | 158 passed（Judge 工作树），和开发者自报一致（cr13.out） |
| 重跑 L2 | 被抓住：`[baseline_is_prev]` 失败，`[older_baseline]` 通过，正是预期的效果 |
| 自造 M1：只有这次真要删备份时才不借用基线 | 被抓住：同一天第二次确认那条测试失败 |

约束：只用合成目录和假 rclone；没有改分支、提交、push、stash，没有杀进程。开发工作树在 84cfeb6，干净。Judge 工作树最后在 84cfeb6，`git status --short --ignored` 为 0 行。
