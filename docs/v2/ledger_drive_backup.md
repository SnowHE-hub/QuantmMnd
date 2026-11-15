# 决策账本每天备份到 Google Drive

2026-11-15，站长定。脚本是 `scripts/v2/backup_ledger_drive.sh`，**没有装进 crontab**，由站长自己装（见第 3 节）。

## 1. 做什么

- **备份哪些**：生产账本目录 `/home/lenovo/projects/quantmind/data/line_a_v2/v2/decision_ledger` 里的四样：
  - `chain.jsonl`、`head.json`、`status.json`；
  - `replay_t052/` 整个目录。
- **不备份**：`index/` 和 `index.json`（只是缓存：账本代码发现索引和链对不上、包括索引不存在时，会从链上整个重建）、`reports/`（可以再生成）、`.lock`。
- **备份到哪**：`gdrive:quantmind_coldstore/decision_ledger/<悉尼日期>/`。只保留最近 30 份：按目录名（`YYYY-MM-DD`）排序，删掉最旧的多余几份。名字不是**合法**日期的目录（包括 `2026-13-45` 这种）不计入名额，也一个都不删。`--dest` 写成 `gdrive:.`、含 `.` 或 `..` 这一级的路径时直接拒绝（退出码 2）。
- **步骤**：
  1. **快照**：拿账本 `.lock` 的共享锁，最多等 60 秒，把四样复制到临时目录。写入方这时会等一下，复制只要几毫秒。生产目录的任何文件都不改。
  2. **校验链**：在快照的另一份副本上，用 `~/projects/qmv2-integration` 的代码跑 `verify`，主链和回放链各一次。因为 verify 会写它所在目录的 `status.json`，所以不在生产目录、也不在快照本身上跑。**不通过就不上传，已有的备份一个都不动**，日志写明是哪条链、退出码和 verify 的输出。
  3. **上传**：`rclone copy`。
  4. **核对**：
     - 先跑 `rclone check`，Drive 上用的是 md5；
     - 再逐个文件比 sha256：Drive 自己算的 sha256 必须和本地快照一一相同。Drive 没给 sha256 的文件，就下载回来再算。
     - 有一个不同就失败，并且不做后面的清理。
  5. **OK 记号**（第二次复核 P2）：sha256 核对通过之后，往当天目录再传一个小文件 `OK`，里面是时间、链的行数和 sha256。**只有带 OK 的目录才算有效备份**：单调性比对、保留名额都只看它们。
     - 没有 OK 的是残缺目录（上传失败、核对没过、只传了一半）：不当作“上一份”，不触发 HOLD，不占名额。
     - 残缺目录比昨天还早的（日期早于“当天减一天”），清理时直接删掉，日志写“删掉残缺目录”；昨天的先留着，日志列出来。
  6. **单调性检查和 HOLD**（Judge 复核 P2-2、C-B1）：账本只追加，一份“合法但更短”的链（被回滚或误替换）照样能过 verify。
     - 先和最近一份有效备份比：从 Drive 读回它的 `chain.jsonl`，当前链的行数不能比它少，前面那些行要逐字节相同。
     - **拿到了完整的链、比对后确认不是延续**：在本机写一个 **HOLD 标记**（见第 6 节），不清理，退出码 6。
     - **读不到**（网络失败、文件缺失、空文件）：只让当天退出码 6、不清理，**不写 HOLD**。读不到不等于不是延续，下一次能读到就自动恢复。
     - **只要 HOLD 标记还在**，以后每天照常上传、照常核对，但一份旧备份都不删，退出码保持 6。站长人工确认之后删掉标记，才恢复清理。这样即使第一天的退出码 6 没人看到，第二天也不会拿“已经回滚的那份”当基准，把好的备份轮换掉。
  7. **清理旧备份**：有效备份只保留最近 30 份。**删每一份之前**，都先读回那一份的 `chain.jsonl`，确认当前链是它的延续（同样是行数不少、前缀逐字节相同）。确认不是延续的就不删，写 HOLD 标记，退出码 6，后面更新的旧备份也不再删；读不到的同样不删，退出码 6，但不写 HOLD。所以就算 HOLD 标记被删了，回滚之前的好备份也不会被删。
- **退出码**：

| 退出码 | 含义 |
|---|---|
| 0 | 成功 |
| 2 | 参数或环境不对 |
| 3 | 链校验没过，没有上传 |
| 4 | 拿不到锁、上传失败，或核对对不上 |
| 5 | 清理旧备份失败（新备份已经好了） |
| 6 | 单调性不满足、读不到上一份的链，或 HOLD 标记还在：新备份已经上传，但没有清理（第 6 节） |

- **日志**：写到 `~/logs/ledger_drive_backup.log`，同时打到标准错误。
- **不打印 token**：
  - 脚本不读、不显示 rclone 的配置；
  - rclone 只开 NOTICE 级别，不用 `-v`、`--dump`，这两个在 DEBUG 级别可能带出请求头。

## 1.1 覆盖范围：views/、users/、torn/ 暂不备份

账本目录以后可能还会有这三个目录，现在生产账本里都没有：

| 目录 | 是什么 | 现在 | 建议 |
|---|---|---|---|
| `views/`（含 `.salt`） | 手机看过的视图链；`.salt` 是算视图摘要用的秘密盐 | 不备份 | 进“加密后再上 Drive”那一档：`.salt` 泄露会让摘要可以被反推 |
| `users/` | 按用户分的链（增补 W15.1，开关打开之后才有） | 不备份 | 同上，进加密档：是每个人自己的动作记录 |
| `torn/` | 链尾坏掉时隔离出来的半行和修复记录（事后改动 19） | 不备份 | 只留在本机。出事时连同生产目录一起由站长本人处理 |

“加密后再上 Drive”这一档要等站长确认分档、并且定下密钥怎么保管之后再实现，这个脚本现在不碰这三个目录。

## 2. 试跑（2026-11-15，只读）

备份到 `gdrive:quantmind_coldstore/decision_ledger_test/`，用的是真的 rclone 和真的 verify，验证完已经把这个测试目录删掉。前后比对过生产账本所有文件的大小、时间戳和 sha256，没有变化。三项结果：

1. **正常备份**：快照 7 个文件（`replay_t052/` 里有 `.lock`、结果文件）。verify 主链、回放链都通过。上传后 sha256 逐个对上，`chain.jsonl` 是 `ad455cba…cee4`。
2. **保留份数**：先放 3 个更早的日期目录和一个 `notes/`，再用 `--keep 2` 跑。结果删掉了最旧的 3 个，留下 2 份，`notes/` 没动。
3. **链坏了**：拿生产账本的一份副本，把第一条事件 `code_version` 里的一个字符改掉，但不改它的哈希；测试目录里先放一份“已有的备份”。
   - verify 报“第 1 行：内容与 hash 不符”（退出码 4），日志里原样记下；
   - 脚本退出码 3，没有上传，那份已有的备份没动。
   - 另外，第一次试跑时改坏的是日期字段，verify 直接抛异常（退出码 1）。脚本同样按“没通过”处理，退出码 3，没有上传。

试跑的时候，公用 client_id 撞到过一次 Google 的每分钟限额（403 rateLimitExceeded），rclone 自动重试第 2 次成功了。这也是要尽快换成自己的 client_id 的原因（第 5 节）。

试跑的脚本和输出在仓库外：`~/c3_scratch/app_b5/drive_trial.sh`、`drive_trial.out`、`drive_trial.log`、`drive_trial_bad.sh`、`drive_trial_bad.out`。单元测试 `tests/v2/test_backup_ledger_drive.py` 用一个假的 rclone 测脚本自己的逻辑：只读、校验不过不上传、sha256 对不上、Drive 不给 sha256 时下载比对、保留份数、等锁、参数检查。Judge 复核之后又加了：

- 一条端到端测试：用真的 verify（这个检出的代码）和生产形状的临时账本（含 `status.json`），断言账本目录全部文件的字节和 mtime 都不变。把 verify 改成在生产目录上跑的变异，会被这条测试抓住；
- 一条用假的 `QM_PY` 记下 verify 收到的目录和工作目录的测试；
- 单调性（更短、前缀被改写、读不到上一份、等长）、不合法日期名、`gdrive:.` 等参数的测试。

第二次复核（C-B1）之后又加了：

- Judge `b_mono.py` 第 14 项的复现：Drive 上有 5 份好备份，生产链被回滚，连跑 3 天，3 天都是退出码 6，一份好备份都没丢，每天照常上传；
- HOLD 标记删掉之后，仍然只删“当前链是它的延续”的旧备份；
- 上一份的链是空文件时按“读不到”处理；状态文件的格式。

Judge 的 `b_mono.py`（14 项，去掉 120 MB 那项）指向这个版本重跑：没有一项删掉好备份；第 14 项连续 3 天退出码 6，`deleted=[]`（`~/c3_scratch/app_b5/b_mono_mine.out`）。

这些都只用假的 rclone，没有往 Drive 上传任何东西。

## 3. 建议的 crontab 行（站长自己装）

```
0 13 * * * bash /home/lenovo/projects/qmv2-integration/scripts/v2/backup_ledger_drive.sh >> /home/lenovo/t030_scratch/logs/daily/ledger_drive_backup.cron.log 2>&1
```

- WSL 的时区是悉尼，cron 按本地时间跑。
- 每天 13:00 跑一次：在 11:20 冻结和 12:21、12:24 两次重试之后。周末也跑：用户动作周末也可能写进链，没有新内容时就是多一份相同的备份。
- 要合并进 `qmv2-integration` 之后才有这个脚本。
- 装之前先手动跑一次，退出码应为 0：`bash /home/lenovo/projects/qmv2-integration/scripts/v2/backup_ledger_drive.sh; echo $?`

## 4. 恢复

1. 下载到一个临时目录：`rclone copy gdrive:quantmind_coldstore/decision_ledger/<日期> /tmp/ledger_restore`。
2. 在那里校验：`QM_DECISION_LEDGER_DIR=/tmp/ledger_restore python -m quantmind.v2.decision_ledger verify`。
3. 校验通过后，由站长本人决定是否替换生产账本。替换前先把生产目录整个复制一份，只隔离不删除。`index/` 不用拷，账本代码发现索引不存在时会从链上整个重建。

## 5. rclone 的共享 client_id 要停用：换成自己的

现在 `gdrive` 这个 remote 用的是 rclone 公用的 Google client_id，rclone 每次都会提示它会在 2026 年内停用。停用之后备份会失败，退出码 4。请站长本人按下面的步骤换成自己的 client_id。**client secret 和 token 不要贴进任何对话、文件或仓库。**

**A. 在 Google Cloud 里建自己的 OAuth 客户端**（用拥有这个 Drive 的 Google 账号登录）

1. 打开 <https://console.cloud.google.com/>，左上角“选择项目”→“新建项目”，名字随意，例如 `qm-rclone`，然后创建。
2. 左侧菜单“API 和服务”→“库”，搜 **Google Drive API**，点“启用”。
3. “API 和服务”→“OAuth 同意屏幕”（新版界面叫“Google Auth Platform”）：
   - 用户类型选 **外部**（External）；应用名称随意；用户支持邮箱和开发者联系邮箱填你自己的。
   - “数据访问”（Scopes）里加 `https://www.googleapis.com/auth/drive`。这和现在 `gdrive` 的权限范围相同，`quantmind_coldstore` 是用这个权限建的，换小了会看不到它。
   - “目标对象”（Audience）里把自己的 Gmail 加为测试用户。
   - **最后点“发布应用”（Publish app），把状态从“测试”改成“正式”**。停在“测试”状态时，refresh token 7 天就失效，备份会每周断一次。只给自己用不需要 Google 审核；授权时会看到一次“Google 未验证此应用”，点“高级”→“继续”。
4. “API 和服务”→“凭据”→“创建凭据”→“OAuth 客户端 ID”，应用类型选 **桌面应用**（Desktop app），创建。记下 **客户端 ID** 和 **客户端密钥**，只抄在你自己的密码管理器里。

**B. 在 WSL 里改 rclone 的 `gdrive`**（交互式，密钥不进命令历史）

1. 运行 `/home/lenovo/miniforge3/envs/qm-tools/bin/rclone config`。
2. 选 `e`（Edit existing remote），再选 `gdrive`。
3. 问到 `client_id` 时填 A 第 4 步的客户端 ID，问到 `client_secret` 时填客户端密钥；`scope` 保持 `drive`。其余问题直接回车，保持原样。
4. 问 “Already have a token - refresh?” 时选 `y`；问 “Use web browser to automatically authenticate” 时选 `y`。
   - WSL2 会把 `127.0.0.1:53682` 转到 Windows。如果浏览器没有自动打开，就把终端里打印的那个 `http://127.0.0.1:53682/auth?...` 地址复制到 Windows 的浏览器里打开；
   - 用同一个 Google 账号登录并允许。
5. 保存退出（`y`，然后 `q`）。

**C. 核对**

1. `/home/lenovo/miniforge3/envs/qm-tools/bin/rclone lsf --dirs-only gdrive:quantmind_coldstore` 应当能列出目录，并且**不再出现** “shared Google Drive client_id … retired” 那行提示。
2. 手动跑一次备份脚本，退出码 0。
3. `rclone config file` 显示配置文件的位置；确认这个文件的权限是 600：`chmod 600 <那个路径>`。

以后 token 失效或换了 Google 账号，用 `rclone config reconnect gdrive:` 重新授权，按 B 第 4 步操作。

## 6. HOLD 标记和状态文件

都在 `~/.local/state/qm-ledger-backup/`（目录 700，文件 600）。这不是个人目录 `~/.local/share/quantmind/`。

**HOLD 标记**：`~/.local/state/qm-ledger-backup/HOLD`

- 什么时候出现：**拿到了完整的链、比对后确认**当前链不是最近一份有效备份的延续，或者清理时确认某份旧备份不是当前链的前身。第一次出现时写入，以后不覆盖，所以记的始终是第一次的原因。读不到链（网络、文件缺失、空文件）、残缺目录，都不会写 HOLD。
- 内容是两行纯文字：`since=<悉尼时间>`、`reason=<原因>`，例如 `reason=单调性不满足（2026-11-16 对 2026-11-13）：新链 30 行，比 2026-11-13 的 65 行短`。
- 标记在的时候：每天照常上传、照常核对 sha256，但一份旧备份都不删，退出码 6。
- **怎么检查**：`cat ~/.local/state/qm-ledger-backup/HOLD`，没有这个文件就是正常；日志 `~/logs/ledger_drive_backup.log` 里搜“单调性不满足”“HOLD”。
- **怎么清除**（站长本人）：
  1. 先弄清楚为什么生产链变短或变了，比如误替换、被回滚。必要时按第 4 节，从 Drive 上回滚之前的那份恢复。
  2. 确认现在的生产链是对的之后，删掉标记：`rm ~/.local/state/qm-ledger-backup/HOLD`。
  3. 删掉之后，脚本仍然只删“当前链是它的延续”的旧备份；回滚之前那些更长的好备份，在被站长手动挪走之前，脚本不会删，每次遇到都会重新写 HOLD。确实不要了，就自己用 `rclone purge gdrive:quantmind_coldstore/decision_ledger/<日期>` 删掉，或者先下载保存再删。

**退出码 6 的几种原因和处理**（第二次复核 P2）：

| 原因 | 日志里的样子 | 写不写 HOLD | 怎么处理 |
|---|---|---|---|
| 网络抖动，读回上一份的链失败 | “读不到 <日期> 的 chain.jsonl；这次不清理，也不写 HOLD” | 不写 | 不用管。下一次能读到就自动恢复；连着几天都这样，就查网络和 rclone 授权（第 5 节） |
| 上一份有效备份里的 `chain.jsonl` 被人删了或是空的 | “读不到”或“是空文件” | 不写 | 去 Drive 上看那一份；确实坏了，就把那个目录挪走或删掉 |
| 前一天上传失败、核对没过、只传了一半 | “残缺目录 …：没有 OK 记号” | 不写，也不报 6 | 不用管。它不当作上一份；比昨天还早的会被自动删掉 |
| 生产链真的被回滚、误替换（变短，或者前面的行变了） | “新链 N 行，比 <日期> 的 M 行短”或“链头前缀变了” | 写 | 按下面“怎么清除”处理 |
| 旧备份不是当前链的前身（回滚之前的更长备份到了清理窗口） | “旧备份 <日期> 不能删” | 写 | 同上：确认要不要那份旧备份，不要了再手动删 |

**状态文件**：`~/.local/state/qm-ledger-backup/status.json`，每次运行结束都会覆盖。参数不对（退出码 2）、还没开始处理就退出时，不写。给以后的健康摘要读，现在还没有接入任何系统。格式是一行 JSON：

| 字段 | 类型 | 含义 |
|---|---|---|
| `run_at` | 字符串 | 这次结束的悉尼时间（ISO 8601） |
| `date` | 字符串 | 这次备份的日期（目录名） |
| `dest` | 字符串 | 备份的根，例如 `gdrive:quantmind_coldstore/decision_ledger` |
| `exit_code` | 整数 | 退出码（见第 1 节的表） |
| `uploaded` | 字符串 | 这次上传到的目录；没有上传时是空串 |
| `pruned` | 字符串数组 | 这次删掉的旧备份目录名 |
| `hold` | 布尔 | HOLD 标记在不在 |
| `hold_since`、`hold_reason` | 字符串 | HOLD 标记里的两行；没有标记时是空串 |

健康摘要建议这样读：`exit_code` 不为 0，或者 `hold` 为 true，就提示；`run_at` 超过 26 小时没有更新，提示“备份没有运行”。

