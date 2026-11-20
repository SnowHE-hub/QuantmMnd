# 按用户的动作链：实现说明（APP-B3）

2026-11-11。口径在 `docs/v2/prereg/D1_decision_ledger.md` 的增补 W、W13、W14、W15，本文不重复，也不改它。本文只说三件事：每一条落在哪段代码和哪个测试上；两种模式怎么切、怎么退；什么没有做。

代码：`quantmind/v2/decision_ledger/users.py`（新），`chain.py`（两处改动），`__main__.py`（`act`、`verify`、`list`），`quantmind/v2/mobile_gw/app.py`（开关打开时的两个处理函数），`quantmind/v2/mobile_export/build.py`（今日和决策日志读用户链）。测试：`tests/v2/test_decision_users.py`，`tests/v2/test_mobile_gateway.py` 里名字带 `w_mode` 的几条。

**现状：没有启用。** 开关默认关。生产账本目录下没有 `users/`，没有任何 W 事件。所有测试都在临时目录里，没有写过生产主链。

## 1. 对 `chain.py` 的两处改动

| 改动 | 为什么 | 对主链的影响 |
|---|---|---|
| `Chain(..., kinds=…)`：每条链自己的事件类型白名单，缺省就是原来的五种 | 用户链只收 `seen` 和 `user_action`；主链仍然不收 `seen`（W1） | 没有。缺省值不变 |
| `append_many`：同一把锁内写一批，全部先过检查，一次 `write` 落盘；`append` 改成调用它 | 合并卡要么全写要么不写（W13.2） | 写出的字节与原来逐字相同（有测试：同一套事件用合入前的 `chain.py` 再写一遍，文件逐字节相等） |
| `verify(cal, *, ext_items, ext_views)`：两个新参数只给用户链用 | 用户动作指向的决策在主链和 `views/` 链里（W5 第 1 条） | 没有。两个参数都不给时走原来的分支 |

### 1.1 与 D1-V（键索引）合并之后的 `chain.py`（APP-B4，合入 integration `86a3a16`）

两边原来在做同一件事：不在锁内把整条链解析一遍。这边是 `_scan`（逐行扫），D1-V 是“读链尾一行，加一个键一个小文件的索引”。合并后以 D1-V 的结构为底：

| # | 取舍 | 说明 |
|---|---|---|
| 1 | `_scan` 去掉，`append_many` 留下，`append` 仍然转调它 | 锁内：`_tail()` 取链尾；`_index_ok` 不过就重建；这一批的每个键各查一次 `_key_status`（对不上先重建再查，仍对不上报错）；批内自己的重复键在进锁之前查 |
| 2 | 每条记录的偏移逐条算 | 起始偏移是写之前文件的长度，第 i 条是它加上前面各行的字节数。写错不会坏链，但回链核对会判“索引坏了”，每次都重建；有测试数重建次数 |
| 3 | `index.json` 的 `n_keys` 加这一批带键的条数，`seq`、`hash` 取最后一条 | 写的顺序保持 D1-V 的：链 → 键文件 → `index.json` → `head.json` |
| 4 | `_tail()` 很长的最后一行走 `parse_line` | 它只要 `seq`、`hash`、`recorded_at`。冻结任务刚跑完、网关写第一条动作时，最后一行可能是上万个条目的冻结事件，不整行解析成对象。另外两处小改：每块只读一次、最后拼一次（原来每读一块就把缓冲整个复制一遍）；结尾的空白行跳过，取最后一个有内容的行（与合并前 `_scan` 的行为一致） |
| 5 | `_rebuild_index()` 逐行读 | 原来是整个文件读进内存再切行。二进制逐行读，只在换行符处断行 |
| 6 | 重建和回链核对取键用 `parse_top`，不用 `skeleton` | `skeleton` 靠规范化写法里键的排序，顶层多一个排在 `key` 和 `kind` 之间的数组字段时会把 `key` 一起挖掉（Judge B3 3.3 节第 3 条）。`parse_top` 是完整的 JSON 解析，嵌套的对象解析完就丢，只留顶层字段，没有那个假设；顶层认不出来时退回整行解析 |
| 7 | D1 事后改动 18（行分隔符）覆盖 D1-V 的三条路 | `_tail`、`_rebuild_index`、`_key_status` 都在原始字节上只按换行符找行的边界；`canonical` 的转义对它们透明。有测试：新写法的链、和假设的旧写法（原样带这三个字符）的链，各走一遍 |
| 8 | `kinds=`、`verify(ext_items, ext_views)`、O_NOFOLLOW 和写之前的符号链接检查照留 | 与索引无关 |
| 9 | `skeleton`、`line_hash_ok`、`parse_line` 留着 | 网关的 `chainindex.py` 在用；`_tail` 用 `parse_line` |
| 10 | 用户链也带索引 | `users/<uid>/` 下多出 `index/`、`index.json` 和一份只忽略索引的 `.gitignore`。`list_uids` 只认 `u` 加两位数字的目录，不受影响；删掉成员的整个目录仍然成立。网关的链接检查把 `index/`、`index.json` 也算进去 |
| 11 | 什么时候会重建 | 索引只是缓存。不带索引的旧代码每写一条，带索引的代码下次就要重建一遍，所以网关必须和冻结任务从同一个检出跑。`repair-tail` 截掉半行之后、测试里整条重写之后，下一次追加也会重建一次 |

主链 `verify` 结果不变的证据：

- 合成主链（五种事件都有，含 W 之前的用户动作和补建的冻结），做 10 种改动、重算和不重算哈希各一遍、带和不带日历，共 40 种情况，用合入前的 `chain.py`（从提交 `6851bf3` 取出）和现在的各校验一遍，结果字典逐项相同。
- 真实主链：把 `chain.jsonl` 和 `head.json` 只读复制到临时目录，新旧各校验一遍。结果见交付报告。

## 2. 逐条对照

| 增补 | 规定 | 代码 | 测试（`test_decision_users.py`，除非另注） |
|---|---|---|---|
| W1 | `users/<uid>/` 一条链，只有 `seen` 和 `user_action`；主链不收 `seen` | `users.user_chain`、`USER_KINDS`；`Chain.kinds` | `test_user_chain_accepts_only_…` |
| W1 | `users/` 写内容为 `*` 的 `.gitignore` | `users._prepare` | `test_layout_gitignore_and_no_uid_inside_events` |
| W1 | W 生效后新动作都写用户链，公开项和 `pv:` 项都是 | `users.write_action`；命令行 `cmd_act_user`；网关 `_action_w` | `test_action_fields_…`、`test_cli_with_the_switch_…`、网关 `test_w_mode_writes_…` |
| W1、W15.6 | W 之前主链里的动作算 `u01`，读取时按时间合并 | `users.merged_actions`；导出 `build.my_actions`；命令行 `list` | `test_merged_actions_for_the_owner`、`test_cli_with_the_switch_…` |
| W2 | `uid` 只在目录名里，事件里不写 | 事件里没有这个字段；`UID_RE` | `test_layout_…`（文件里搜不到编号） |
| W2 | 删掉一个成员的整条链，别的链照常校验 | 没有删除的代码：就是删目录 | `test_deleting_one_user_leaves_everything_else_verifiable` |
| W3 | `seen` 的字段、唯一键、只记第一次、时刻只有服务器的 | `users.write_seen` | `test_seen_event_fields_and_first_only` |
| W3 | `ref` 找不到、条目不属于那条冻结事件：拒绝，不写 | `users.resolve` | `test_seen_is_refused_and_nothing_is_written`（13 种） |
| W3 | 不记停留时长 | 请求体白名单（网关） | 网关 `test_c8_receipts` |
| W4 | 新字段 `key, view_ref, seen_seq, confidence, client`，加 `falsify_code` | `users.write_action` | `test_action_fields_seen_seq_and_no_receipt`（字段集合逐个比对） |
| W4、W12 第 7 条 | 幂等编号 32 位小写十六进制；重放返回第一次的结果 | `IDEM_RE`、`_batch_rows` | `test_action_idempotent_replay_…`、`test_action_is_refused_…` |
| W4 | `seen_seq` 由服务器查；没有回执照样写入 | `users._find_seen` | `test_action_fields_…` |
| W5.1 | 动作的 `item_id` 要在主链冻结项或 `views/` 摘要里 | `Chain._verify` 的 `ext_items`、`ext_views` | `REHASHED["动作指向主链里没有的决策"]`、`test_cross_chain_references_…` |
| W5.2 | 回执的 `ref` 要找得到，决策日一致 | `users._check_seen` | `REHASHED` 里“回执指向…”“回执的…”共 4 种、“pv 回执…” |
| W5.3、W13.2 | `seen_seq` 指向本链里更早的、同一张卡（或它的合并卡）同一版本的回执 | `users.verify_user` | `REHASHED` 里 `seen_seq` 的 3 种、“回执排到了动作后面” |
| W5 | 任何一条链失败，`verify` 退出码 4 | `__main__` 的 `verify` | `test_cli_with_the_switch_…` |
| W8 | 每条事件过隐私闸；文字过严格的文字闸 | `Chain.append_many` 里的 `assert_clean`；`assert_user_text` | `test_action_text_gate`、`REHASHED["金额混进备注"]` |
| W9.3 | 版本用冻结事件哈希的前 16 位指认 | `users._freeze_by_ref` | 各处 |
| W10 | 命令行 `act` 写 `u01` 的链，`client = cli`，没有 `seen_seq` | `cmd_act_user` | `test_cli_with_the_switch_…` |
| W13.2 | 合并卡编号、只有 `paper_orders`、卡片级回执 | `CARD_RE`、`MERGED_CARD`、`resolve` | `test_seen_event_fields_…`、`test_seen_is_refused_…` |
| W13.2 | 点一次每个条目一条；条目清单和顺序取自冻结事件；整批原子；`batch = {id, n, i}`；键 `act:<编号>:<三位序号>` | `write_action`、`Chain.append_many` | `test_merged_card_writes_one_action_per_item_atomically`、`test_batch_is_all_or_nothing` |
| W13.2、W15.4 | 条目级回执没有时认卡片级的 | `_find_seen`、`card_of` | `test_action_fields_…` |
| W14.3、W15.3 | `verify` 查整批：条数和序号、`seq` 连续、11 个字段相同、条目集合等于冻结事件的 | `users._check_batch`、`BATCH_SAME` | `REHASHED` 里以“批”“半批”开头的 10 种、`test_truncated_batch_with_head_fixed_…` |
| W14.5 | 空的合并卡不可记录，不产生回执 | `resolve` | `test_seen_is_refused_…`、网关 `test_empty_merged_card_is_refused` |
| W14.7 | 请求里的 `item_id` 可以是合并卡编号，服务器展开；响应给 `n` 和逐条的结果 | 网关 `_action_w` | 网关 `test_w_mode_writes_…` |
| W15.1 | 开关 `QM_DECISION_USER_CHAIN=1`；关着就是退路 | `users.enabled`；网关 `Config.user_chain` | `test_cli_default_is_the_fallback_path`、网关 `test_default_mode_is_the_fallback_…` |
| W15.2 | `verify` 也复核动作的 `view_ref` | `verify_user` | `REHASHED["动作的所见版本不存在"]`、“…是别的卡的” |
| W15.5 | 卡片编号只在合并卡的段有效 | `resolve`；`verify` 里同一个函数 | `REHASHED["非合并卡的段出现卡片回执"]` |

`REHASHED` 是 `test_verify_catches_tamper_even_after_full_rehash` 的 29 种改法：每一种改完都把整条链的哈希和链头重算一遍，链自身是自洽的，只有跨链检查抓得住。`RAW` 是另外 7 种不重算哈希的（改内容、删行、对调、截尾、重放）。

### 2.1 增补 W16（事后改动：晚于 W 代码 `d122df4`，早于任何 W 事件）

W16 的文档提交是 `819547b`，它之后才改的代码。

| 增补 | 规定 | 代码 | 测试 |
|---|---|---|---|
| W16.1 | 用户链第三种事件 `void`；只能作废不完整的批；只有命令行能写 | `users.write_void`、`USER_KINDS`；命令行 `void-batch` | `test_w16_void_recovers_…`、`test_w16_only_incomplete_batches_can_be_voided`、`test_w16_void_via_cli_…` |
| W16.1 第 5 条 | `verify` 对被作废的批放宽条数、连续、条目集合三项，改查子集和序号不重复；`void` 指向完整的批、不存在的批、作废后又写，都失败 | `verify_user`、`_check_batch(voided=…)`、`batch_state` | `test_w16_verify_checks_void_events`（8 种） |
| W16.1 第 6 条 | 被作废的批里的动作不算数 | `users.live_rows`、`merged_actions` | `test_w16_void_recovers_…` |
| W16.2 | 同一批用同一个时刻，`recorded_at`、`late` 批内相同 | `Chain.append_many` 锁内只取一次时钟；`BATCH_SAME` | `test_w16_same_instant_for_the_whole_batch` |
| W16.3 | 退路的半批：已写入的各算一条；单列不完整的批数 | 网关 `incomplete_batches`；`decisions.json` 的 `incomplete_batches` | 网关 `test_bl2a_…` |
| W16.4 | 合并卡有的条目有记录、有的没有：`部分写入` | 导出 `users_today` | 导出 `test_users_today_my_status_follows_the_chain`、网关 `test_decisions_json_in_fallback_mode` |
| W16.5 | 重放不重写：先记“准备写”，重放时到链上认领 | 网关 `h_action` | 网关 `test_bl2a_…` 两条 |

另外两处与截止时刻有关的改动（Judge B2 的 BL-1），不改口径，只是不再写错的值：`users.next_session_for` 先用冻结事件自己记的下一交易日，再拿日历核对；日历不含这个决策日时不信它（`Calendar.next_session` 对早于起点的日期不报错，会返回日历的第一天）；两边不一致或都没有就拒绝。

### 2.2 增补 W17：P2 按用户算（APP-B4）

W17 的文档提交是 `43089ec`，它之后才改的 `report.py`。

| 增补 | 规定 | 代码 | 测试（`test_decision_users.py`） |
|---|---|---|---|
| W17.1、W15.6 | 一条动作只在一个地方；同一个条目切换前后各记一次，合并后只取最后一条有效的 | `users.merged_actions`；`report.metrics(acts=…)` | `test_report_p2_per_user_counts_each_action_once`（64 条，34 条在主链、34 条在用户链，其中 4 条两处都有：合计 64，不重不漏；差值手算） |
| W17.2 | 主链里的动作一律算站长的；成员只有自己的链；`pv:` 只计数；作废的批不算数 | `report.metrics_with_users` | 同上；`test_report_voided_batch_and_failed_chain` |
| W17.3 | 没有 `users/` 时与改动之前逐字相同 | `metrics_with_users` 第一行就返回原来的 `metrics` | `test_report_without_user_chains_is_identical_to_before`（与提交 `6851bf3` 的 `report.py` 逐项比）；真实主链的副本另核对过，见交付报告 |
| W17.3 | 顶层是站长的；`by_user` 每人只有自己的 P2；没有跨用户的合计 | 同上 | `test_report_p2_per_user_…` |
| W17.4 | 某条链校验不过：那个人的 P2 不出，别人照出；站长的链不过时顶层 P2 也不出，P1 照出 | 同上 | `test_report_voided_batch_and_failed_chain` |
| W17.6 | `report` 不看开关，只看 `users/` 在不在 | `__main__` 的 `report` | `test_report_cli_reads_user_chains_regardless_of_the_switch` |

P1、S1、S2、`dl-score-v1`、P2 的算法和门槛都没有动。`metrics` 只多了一个可选参数 `acts`，不给时走原来的路。

### 2.3 D1 事后改动 18 和增补 W18：Judge 验收 B3 之后（APP-B4）

文档提交是 `8ca349c`（纯文档），它之后才改的代码。来由是《QuantMind 手机 App Judge B3 20261114》。

| 条目 | 规定 | 代码 | 测试 |
|---|---|---|---|
| 事后改动 18 | 规范化写法把 U+2028、U+2029、U+0085 写成转义；读链只按换行符切；用户手写的文字里有这三个字符就拒绝 | `chain.canonical`、`Chain._read`、`privacy.assert_user_text`；导出的 `read_jsonl` 也改成只按换行符切 | 用户链 `test_bl6_…` 五条；网关 `test_bl6_…` 两条 |
| W18.1 | 用户链尾部半行：搬到 `users/<uid>/torn/`，链截到最后一个换行符，登记一行；只缺换行符时只补；别的情况都拒绝；只有命令行 | `users.repair_tail`、`torn_log`；命令行 `repair-tail --uid`；`verify` 的 `n_tail_repairs` | `test_w18_1_…` 四条（拒绝的八种情形各一例）；网关 `test_w18_1_gateway_says_503_…` |
| W18.2 | 不完整的批、已作废的批用原编号重放：拒绝，不算成功 | `users._replayed`；网关回 409，`code` 是 `incomplete_batch` 或 `voided` | `test_w18_2_replay_…`；网关 `test_w18_2_gateway_answers_409_…` |
| W18.3 | 没有给用户看过的冻结事件不能回执、不能记录；`verify` 同规则；命令行不受影响 | `users.resolve` | `test_w18_3_…` 两条；网关 `test_w18_3_not_shown_freeze_is_refused_in_both_modes` |
| W18.4 第 2 条 | 合并卡的四种记录状态：未记录、一致或冲突、late、部分写入 | 导出 `users_today` | 导出 `test_w18_4_card_with_valid_and_late_only_items_is_partial`，加原有的三条 |
| W18.4 第 3 条 | 认领时 `fraction`、`falsify`、`note` 也要相同 | 网关 `h_action`；索引 `ACTION_KEEP` 多留这三项 | 网关 `test_w18_4_adoption_compares_…`、`test_k26_…` |

BL-3 的残留（账本目录是临时的，里面的文件是链接出来的）不涉及预登记，写在《手机网关》说明的 9.1 节。

Judge 5.3 节列的 8 个存活变异各补了一条只触发那一个条件的测试：`test_each_cross_chain_condition_is_caught_on_its_own`（K05、K15、K17、K18、K19）、`test_k22_…`、`test_k24_…`、网关 `test_k26_…`。

### 2.4 增补 W19.1：`repair-tail` 登记先行、两阶段（APP-B5）

文档提交是 `43b78dd`（纯文档），它之后才改的代码（`106ca08`，APP-B5 接手后又补了两处）。

| 规定 | 代码 | 测试 |
|---|---|---|
| 动手之前在 `torn/log.jsonl` 写 `phase = intent`，做完写 `phase = done`；顺序 intent → 半行写到 `torn/`（临时文件改名）→ 截链 → done；只缺换行符时 intent → 补换行符 → done | `users.repair_tail`、`open_repairs`、`_finish` | `test_w19_1_repair_tail_is_idempotent_after_a_power_cut`（断在 intent 之后、半行写出之后、截链之后）；`test_w19_1_newline_only_repair_is_idempotent_too`（补换行符之后）；`test_w19_1_newline_only_repair_survives_a_cut_right_after_the_intent`（补换行符之前） |
| 重跑幂等：链尾还是那一截就沿用 intent 的文件名接着做；链已截好只补 done；对不上就拒绝、不动文件 | 同上 | `test_w19_1_an_open_intent_that_does_not_match_is_refused`（四种情形） |
| `verify` 给出做完和没做完的次数 | `verify` 的 `n_tail_repairs`、`n_tail_repairs_unfinished` | 上面几条都核对 |
| （接手后补）写登记时断电，登记文件最后是半行：下一行不接在半行后面（否则新的 intent 读不出来，重跑会再搬一份），半行单独成行留着 | `users._log_append` | `test_w19_1_a_torn_line_in_the_registration_log_does_not_swallow_the_next_entry` |
| （接手后补）断在临时文件写好、还没改名时，留下的临时文件是只读的，原来的固定文件名会让重跑打不开它而报错：临时文件名改成每次不同，旧的留着不删 | `users.repair_tail` | `test_w19_1_a_read_only_half_temp_file_from_a_cut_does_not_block_the_rerun` |

后两处没有改 W19.1 的任何规定，只是让“重跑是幂等的”在这两个断电位置上也成立。这两条测试在接手前的代码上会失败（在 `git archive HEAD` 导出的副本里核对过）。

用户链尾部半行的处理顺序（都在电脑上，由站长运行）：

```
python -m quantmind.v2.decision_ledger verify                              # 退出码 4，用户链那一项说有一行不是合法 JSON
python -m quantmind.v2.decision_ledger repair-tail --uid u01               # 半行搬到 users/u01/torn/，输出里列出还留着的不完整的批
python -m quantmind.v2.decision_ledger void-batch --uid u01 --batch <批号>  # 留着不完整的批时，逐个作废
python -m quantmind.v2.decision_ledger verify                              # 退出码 0
```

两步各在预登记的事后改动里记一条。手机上那次记录用**新的编号**重新记；用原编号重发会得到 409。`views/` 链不在这条恢复路径里；主链见 2.5 节（事后改动 19 取代了 W18.1 第 8 条里关于主链的那半句）。

### 2.5 Judge B4 的 C1、C2、C3、J10、J11（APP-B6）

文档提交是 `ab0e842`（纯文档：事后改动 19、V15、W20），它之后才改的代码。

| 条目 | 规定 | 代码 | 测试（都在 `test_decision_users.py`；除注明的以外，在 B6 之前的代码上都失败） |
|---|---|---|---|
| C1 / V15 | 键文件和它的目录先 `fsync`，再写 `index.json`（自己也先 `fsync` 再改名）；整个重建后先 `os.sync()` 再写 `index.json` | `chain._write_key`、`_write_meta`、`_rebuild_index`、`append_many` | `test_c1_key_files_and_their_dirs_reach_disk_before_index_json`、`test_c1_a_rebuilt_index_is_synced_before_index_json`、`test_c1_power_loss_model_…`（断电模型：没 `fsync` 过的键文件删掉，重复键仍被拒） |
| C2 | “链已截、登记未写”：W19.1 两阶段已覆盖（只会是 intent 在、done 不在，重跑补上 done）；另按 W20 第 3 条在截链之前 `fsync` 两次 `torn/` | `users.repair_chain_tail` | `test_c2_judge_scenario_…`（Judge E3b 的注入方法；W19 之后的代码上本来就通过）、`test_c2_torn_dir_is_synced_…` |
| C3 / 事后改动 19 | 链文件最后一个字节不是换行符：`Chain.append` 拒绝（`TailError`），不接在后面；`freeze`、`score`、`act` 退出码 5，什么都不写；网关 503 `ledger`；恢复只有 `repair-tail --main --confirm` | `chain.tail_problem`、`TailError`；`__main__`；`users.repair_main_tail`；网关 `_chain` | `test_c3_…` 六条（含三处断电点）；网关 `test_c3_gateway_…` |
| J10 / W20 第 1 条 | 隔离出去的文件读回核对；写入返回的字节数不对就拒绝 | `users._write_once` | `test_j10_…` 两条 |
| J11 / W20 第 2 条 | 用硬链接改名，同名文件在就失败，绝不覆盖 | `users._write_once` | `test_j11_the_isolated_file_is_never_overwritten`（守护变异：把硬链接换成覆盖式改名就失败；B6 之前的代码上通过） |

主链尾部坏了时的处理顺序（都在电脑上，由站长运行；冻结、打分、网关都只会停下报告，不会自己修）：

```
python -m quantmind.v2.decision_ledger repair-tail --main            # 只打印：尾巴是否坏了、将要做什么；退出码 5 = 坏了
python -m quantmind.v2.decision_ledger repair-tail --main --confirm  # 持主链的锁，登记先行，半行原样搬到账本目录下的 torn/
python -m quantmind.v2.decision_ledger verify                        # 输出多一块 tail_repairs
```

用一次就在预登记里记一条事后改动（事后改动 19 第 7 条）。

### 2.6 Judge B6 的 C1、C2、J28（APP-B7）

文档提交是 `9068dfd`（纯文档：事后改动 20、W22），它之后才改的代码。

| 条目 | 规定 | 代码 | 测试（`test_decision_users.py`） |
|---|---|---|---|
| C1 / 事后改动 20.1 | `verify` 遇到坏尾巴不崩：只读完整行，`status.json` 如实写 `verify_ok: false`、`tail_ok: false` 和原因，退出码 5；尾巴好的时候 `status.json` 一个字段都不多。`freeze`、`score`、`act` 在读交易日历之前就查尾巴。每日脚本：任何一步返回 5，最终就是 5，先于“链校验失败（4）” | `Chain.read_complete`；`__main__.write_status`、`verify`；`decision_ledger_daily.sh` | `test_c1_b7_the_nightly_script_ends_with_rc5_…`（拿真的坏尾巴把整个脚本跑一遍，半行和少换行各一次）、`test_c1_b7_verify_on_a_good_tail_…` |
| C2 / 事后改动 20.2 | 重跑时认出“上一次已经截好（或补好换行符）但没登记，之后链又写了”：补写 `done`，链和后来的事件一个字节不动；接着若又有半行，同一次运行里另起一对 `intent`、`done`。主链和用户链同一段代码 | `users._finished_then_appended`、`_hash_chain`、`repair_chain_tail` | `test_c2_b7_a_finished_but_unlogged_repair_…`（主链、用户链 × 半行、少换行）、`test_c2_b7_then_a_new_torn_tail_…`（Judge 的 t3b）、`test_c2_b7_one_condition_off_…`（`.bin` 不在、那一行不是规范化写法、哈希断了：拒绝且文件不变） |
| J28 | `torn` 是普通文件、指向别处的符号链接、悬空的符号链接：拒绝，链和别处都不动 | `repair_chain_tail` 开头（B6 就有） | `test_j28_torn_that_is_not_a_plain_directory_is_refused` |

### 2.7 隐私闸的豁免和吃整个数：生产零影响的核对（APP-B8）

规则见预登记事后改动 22 和《隐私闸对照表》`docs/v2/privacy_gate.md`。这里只记“合入之后冻结内容会不会变”的核对。

**冻结逐日重放**（照 Judge B7 的 `hist.sh`）：13 个有真实源文件的决策日（10-22、10-23、10-27 到 10-30、11-05、11-06、11-09 到 11-13），每天跑一次 `freeze --date D --allow-backfill`，integration `3127911`（B7）和本次各写一份空账本（先对 `5038ac3`，补完事后改动 22.7 之后对 `9bdd184` 又跑一遍，两次结果相同）；时钟钉在 2026-11-15T00:00Z，代码版本钉成同一个字符串；在只读沙盒里跑（`/home/lenovo` 只读，只有我的临时目录可写，没有网络，账本副本 bind 到生产账本的路径上）。结果：

- 退出码逐日相同（12 天 3，11-13 是 0），标准输出和标准错误逐日相同；
- 两份 `chain.jsonl` **逐字节相同**：65 条记录，1861684 字节，2996 个条目，40 个 ok 段、25 个 missing 段，两边都有 42 处“〔已隐去〕”；`head.json` 相同。
- 也就是说，在这 13 天的真实源文件上，事后改动 22 的豁免、吃整个数、补的写法，一个字节都没有改变冻结内容（“少遮”一处也没有出现，因为这 13 天的源文件里没有被豁免的写法）。

**字符串级的核对**：Judge B7 的 `measure_all`（13 天、101446 个字符串），同时拿 `3127911` 的 `privacy.py` 对照：B8 比 B7 多拦 0、少拦 0、脱敏结果不同 0，导出被拦 0。

**全是数字的代码版本（事后改动 22.8）**：上面的重放和 Judge 的重放都把代码版本钉成了一个带字母的字符串，所以没有暴露下面这个问题。把代码版本钉成 integration 现在真实的 HEAD `3127911` 再冻结 11-13：`3127911`（B7）上冻结**退出码 2，一条都没写**，原因是“记录含不允许进账本的内容：$.code_version（金额样式）”；本次（B8）退出码 0，写了 5 条。也就是说，按 integration 现在的代码，下一次生产冻结会失败，直到 integration 的 HEAD 换成一个带字母的哈希，或者合入本次的修复。脚本 `~/c3_scratch/app_b5/replay/cv.sh`。

脚本和输出在仓库外：`~/c3_scratch/app_b5/replay/{setup.sh,hist.sh,hist.log,cv.sh}`、`~/c3_scratch/app_b5/gate/{measure_b8.py,measure_b8.out}`。

另外顺手修了 Judge B4 第 3.2、3.3 节列的三处原有小事（不是条件，B4 之前就如此）：追加时写入返回的字节数不对（短写）就不再写键文件、`index.json`、`head.json`，抛错，链尾留下的半行按事后改动 19 处理；写失败之后链文件也回到 444；整个重建索引时旧索引搬到每次不同名的 `index.old.<pid>.<随机>`，被杀之后留下的旧目录不再挡住同一个 pid 的下一次重建（留下的不删）。测试 `test_b6_a_short_append_write_…`、`test_b6_a_leftover_old_index_…`，在之前的代码上都失败。

### 2.8 标识符按位置豁免、单位词堵口子、圈号键帽分层：生产零影响的核对（APP-B9）

规则见预登记事后改动 23（含 23.7）和《隐私闸对照表》`docs/v2/privacy_gate.md` 第 2、3 节。

**冻结逐日重放**（同 2.7 节的沙盒和 13 个决策日）：integration `12ceb7c`（B8）对本次 HEAD，各写一份空账本；时钟钉在 2026-11-15T00:00Z；**代码版本用真实形状，不钉成任意字符串**：全是数字的 `3127911` 跑一遍、带字母的 `12ceb7c` 再跑一遍。两遍的结果一样：

- 退出码逐日相同（12 天 3，11-13 是 0），标准输出和标准错误逐日相同；
- 两份账本目录（`chain.jsonl`、`index/`、`index.json`、`head.json`、`status.json`，共 46 个文件）`diff -r` **逐字节相同**：65 条记录，1861619 字节（比 2.7 节少 65 字节，因为代码版本是 7 位，2.7 节钉的是 8 位的字符串），2996 个条目，40 个 ok 段、25 个 missing 段，42 处“〔已隐去〕”。

**字符串和整棵树的核对**：`measure_all`（13 天、101446 个字符串）对照 `12ceb7c` 的 `privacy.py`：多拦 0、少拦 0、脱敏结果不同 0；主链 39 条事件、导出 249 份、比例版样例逐棵过 `find_violation`：拒绝 0 棵，`scrub_tree` 结果不同 0 棵。

**H1（冻结哈希前 16 位全是数字）**：`ref` 在 B8 不在标识符键里，冻结哈希的前 16 位碰巧全是数字（概率约 (10/16)^16 ≈ 5×10⁻⁴）时，这一版的回执、动作写不进用户链，导出里带它的文件整份变 `failed`。B9 把 `$.ref`、`$.view_ref.ref` 和导出里的三个 `view_ref.ref` 位置列进表（正好 16 位）。测试 `test_b9_all_digit_ref_can_be_written_to_the_user_chain_and_verified`、`test_b9_all_digit_identifiers_at_known_positions_pass` 在 `12ceb7c` 上失败。

脚本和输出在仓库外：`~/c3_scratch/app_b5/replay/{b9.sh,b9.log}`、`~/c3_scratch/app_b5/gate/{mk_measure_b9.py,measure_b9.py,measure_b9.out}`、`~/c3_scratch/app_b5/idscan/{scan_b9.py,tests_b9.out,real_b9.out}`、变异 `~/c3_scratch/app_b5/mut_b9.py`。

### 2.9 英文资金词、整句窗口、市场用语、时长后缀：生产零影响的核对（APP-B10）

规则见预登记事后改动 24（含 24.6–24.8）和《隐私闸对照表》`docs/v2/privacy_gate.md` 第 3 节。

**冻结逐日重放**（同 2.7、2.8 节的沙盒和 13 个决策日）：integration `3016bbb`（B9）对本次 HEAD `07bc2f0`；时钟钉在 2026-11-15T00:00Z；代码版本用真实值：全是数字的 `3127911` 跑一遍、integration 现在的 HEAD `3016bbb` 再跑一遍。两遍都是：退出码逐日相同（12 天 3，11-13 是 0），标准输出、标准错误逐日相同；两份账本目录 46 个文件 `diff -r` **逐字节相同**，65 条记录、1861619 字节、2996 个条目、42 处“〔已隐去〕”。

**字符串和整棵树**：`measure_all` 对照 `3016bbb`：多拦 0、少拦 0、脱敏不同 0；整棵树拒绝 0、`scrub_tree` 不同 0。真实数据里 B10 改到的分支走到几次见对照表第 5 节：五位以上数字后面跟单位词的写法一处都没有，冒号前是英文资金词的写法在去掉 `holding` 之后也没有。

脚本和输出在仓库外：`~/c3_scratch/app_b5/replay/{b10.sh,b10.log}`、`~/c3_scratch/app_b5/gate/{run_b10.sh,measure_b10.out,coverage_b10.py,coverage_b10b.py,coverage_b10_2.out,coverage_b10b_2.out}`、变异 `~/c3_scratch/app_b5/mut_b10.py`（输出 `mut_b10.out`）。

### 2.10 号段热修复：302132.SZ 不再让整段冻结失败（事后改动 25）

**缺陷**：隐私闸的 A 股代码号段表没有 302，`"ticker": "302132.SZ"`（中航成飞，10-28 起每天在选股池里）被当成裸大数字，冻结追加时 `PrivacyError`，整段记 missing，两次重试同样失败。B7 起就有，13 天真实冻结里还没出现过这只票。修法见预登记事后改动 25 和《隐私闸对照表》第 3 节。

**构造的一天**（只读沙盒；overlay 盖在生产评分目录上，写只落在临时目录，生产的否决表没有改动）：2026-11-13 的否决表（283 行）加一行 `302132.SZ`，空账本各冻结一次 11-13，代码版本 `82bd046`：

| 代码 | 退出码 | 否决段 | 原因 |
|---|---|---|---|
| integration `82bd046` | 3 | **missing**，0 条 | 记录含不允许进账本的内容：`$.items[112].ticker`（金额样式） |
| 热修复 | 0 | **ok**，208 条，其中 `302132.SZ` 1 条 | |

其余四段两边都是 ok。

**生产零影响**：13 天逐日重放，`82bd046` 对热修复 HEAD，代码版本用真实值 `3127911` 和 `82bd046` 各一遍：退出码逐日相同（12 天 3，11-13 是 0），标准输出、标准错误逐日相同，两份账本目录 46 个文件 `diff -r` **逐字节相同**（65 条记录，1861619 字节）。`measure_all` 对照 `82bd046`：多拦、少拦、脱敏不同、整棵树拒绝都是 0。选股池 1470 只代码带后缀、不带后缀都 0 拦截。

脚本和输出在仓库外：`~/c3_scratch/app_b5/replay/{hf.sh,hf.log}`、`~/c3_scratch/app_b5/gate/{run_hf.sh,measure_hf.out}`、`~/c3_scratch/app_b5/chk_hf.py`、变异 `~/c3_scratch/app_b5/mut_hf.py`（输出 `mut_hf.out`）。

### 2.11 事后改动 26、27：生产零影响的核对

规则见预登记事后改动 26（放回 holding、加 mv 和 bal、窗口 20 字上限、指数点位和复合计数词只看分句）、27（交易所后缀要和开头对得上；生成的文字里股票代码一律带交易所后缀）和《隐私闸对照表》。

- **对照热修复 `25d0226`（只含 26）**：13 天逐日重放，本步 HEAD `18e3c52`，代码版本 `3127911`、`82bd046` 各一遍，两份账本目录逐字节相同；`measure_all` 0 差异。
- **对照 integration `f1b92ac`（含 26、27，合并 f1b92ac 之后）**：13 天逐日重放，本步 HEAD `f22ce77`，代码版本用真实值 `3127911` 和 `f1b92ac` 各一遍：退出码逐日相同（12 天 3，11-13 是 0），标准输出、标准错误逐日相同，两份账本目录 46 个文件 `diff -r` **逐字节相同**（65 条记录，1861619 字节，42 处“〔已隐去〕”）。`measure_all` 对照 `f1b92ac`：多拦、少拦、脱敏不同、整棵树拒绝都是 0。
- **lake 全部代码**（现在 5930 个）：带后缀、不带后缀、放在句子里三种写法拒绝 0（27.5 把中证指数 93x 补进号段表之后）；选股池 1470 只三种写法拒绝 0。27.5 之后（HEAD `cc037a9`）对 `f1b92ac` 又重放一遍（版本 `3127911`、`f1b92ac`），账本目录逐字节相同；`measure_all` 0 差异（`replay/p275.log`、`gate/measure_p275.out`、`chk_p275.out`）。

**写法约定**：系统生成的文字里股票代码一律带交易所后缀。不带后缀的代码前面紧挨资金词（`持仓 600519 贵州茅台`）会被当成金额。大脑提示词是否加这条要求属于生产（qm-t035）的改动，这次没有动。

脚本和输出在仓库外：`~/c3_scratch/app_b5/replay/{s2.sh,s2.log,p27.sh,p27.log}`、`~/c3_scratch/app_b5/gate/{run_s2.sh,measure_s2.out,run_p27.sh,measure_p27.out}`、`~/c3_scratch/app_b5/{chk_p27.py,chk_p27.out}`、变异 `~/c3_scratch/app_b5/{mut_s2.py,mut_p27.py}`（输出 `mut_s2b.out`、`mut_p27.out`）。

### 2.12 事后改动 29：带后缀的代码前后是金额的写法时照常拦（生产影响的核对）

规则见预登记事后改动 29 和《隐私闸对照表》第 3 节。来由是 Judge D9 的建议项 S-2：`金额 600519.SH`、`市值：600519.SH`、`600519.SH 元`、`cash 600519.SH`、`市值 853492.BJ` 这类写法在 `df2ff1b` 上过闸。

**verify 会重查旧事件。** `chain.py` 的 `_verify` 对链上每一条事件重新调用 `assert_clean`（除 `hash`、`prev_hash` 外的全部字段），用的是**当前**的规则。所以隐私闸每次收紧，写入时合规的旧事件只要被新规则多拦一条，主链 verify 就会失败（退出码 4，`status.json` 记 `verify_ok` 假）。测试 `test_p29_verify_rechecks_old_events_with_the_current_rules` 锁住这个行为；这次的核对结果是旧事件一条都不受影响：

- **生产主链的副本**（只读复制到临时目录，2026-11-16 00:16；06:20 在 `0ffa684` 上又核一遍，相同）：主链 39 条、回放链 `replay_t052/` 33 条，新规则下 `verify` 都是 ok，errors 空；逐条过总检查，`df2ff1b` 拒绝 0、新规则拒绝 0。账本目录下没有别的链（用户链、views 链还没有建）。
- **冻结逐日重放**（同 2.7 到 2.11 节的只读沙盒和 13 个决策日，10-22 到 11-13，是现在有真实冻结来源的全部交易日）：integration `df2ff1b` 对分支 `67678ca`（规则的代码），加了公开函数 `is_listed_code` 之后的 `0ffa684` 又重放一遍，两次结果相同；时钟钉在 2026-11-15T00:00Z，代码版本 `3127911`、`df2ff1b` 各一遍。两遍都是：退出码逐日相同（12 天 3，11-13 是 0），标准输出、标准错误逐日相同，两份账本目录 46 个文件 `diff -r` **逐字节相同**（65 条记录，1861619 字节，2996 个条目，42 处“〔已隐去〕”；`chain.jsonl` 的 sha256 前 16 位两边都是 `6b110fc7c4c09421`、`6179dc38c6ce8f40`）。没有任何一处改变，所以没有要逐条解释的。重放只写临时目录，生产账本 `chain.jsonl` 的修改时间前后都是 11-13 11:20。
- `measure_all`、lake 全部代码、误伤率、Line A `5fbf987` 的抽查见《隐私闸对照表》第 5 节。
- 回归：`tests/v2` 全量（`-m 'not integration'`，经 `heavy_run.sh` 限 4G），`df2ff1b` 对分支 `0ffa684`，junit 逐条比对：`df2ff1b` 3753 条（3720 过、26 败、7 跳过），分支 4176 条（4143 过、26 败、7 跳过）；**新增失败 0、消失的失败 0**，两边的 26 条失败是同一批。只在分支上有的 426 条是 424 条 `p29` 测试加 `test_hotfix_exchange_suffix_makes_any_six_digits_a_code` 的 2 个新参数；只在 `df2ff1b` 上有的 3 条是这条测试挪走的 3 个旧参数。那 26 条失败不是代码的问题，是这次回归的跑法造成的：两边都是在 `git archive` 解出来的目录里跑的，没有 `.git`，`tests/v2/test_decision_users.py` 的 25 条要 `git show 6851bf3:…` 取旧实现来比对（退出码 128），`tests/v2/test_install_prep.py::test_gen_ca_refuses_repo_paths_existing_files_and_bad_names` 要认出“仓库里的路径”。在真正的 git 检出里重跑这两个文件：`df2ff1b` 214 条全过，分支 `0ffa684` 214 条全过。任务书说的基线失败（2 个缺 fitz、1 个 t030_gpu）不在 `tests/v2` 里，这次没有跑到，也没有出现。

**两条要记住的后果**：

1. 号段表里没有的新号段，带后缀也会让那一段冻结记 missing（事后改动 29.3 的代价，测试 `test_p29_ticker_outside_the_range_table_makes_the_section_missing`）。交易所开新号段时先补表，再跑一遍“lake 全部代码带后缀 0 拒绝”的核对。
2. 生成文字时代码前面不要紧挨金额、市值、资金、成本这类词，后面不要紧跟元、万、亿；股票写成“名称（代码.后缀）”。冻结时理由和备忘走 `scrub`，这种写法会被遮成“〔已隐去〕”（不会让整段失败）；`ticker`、`item_id`、导出文件里没有经过 `scrub` 的字段命中时是整条拒绝。

脚本和输出在仓库外：`~/c3_scratch/pg29_replay.sh`（输出在 `~/c3_scratch/pg29w/replay/out`）、`~/c3_scratch/pg29_chk.py`（`pg29w/chk.out`）、`~/c3_scratch/pg29_probe.py`、`~/c3_scratch/pg29_batch.sh`（`pg29w/batch.log`、`pg29w/reg/junit_{base,head}.xml`、`pg29w/measure_p29.out`）、变异 `~/c3_scratch/pg29_mut.py`（`pg29w/mut.out`）。

### 2.13 事后改动 29.7：Judge 隐私闸 29 报告的 P3（生产影响的核对）

规则见预登记 29.7（含 29.7.13）和《隐私闸对照表》第 3 节。Judge 对 29 的结论是通过、没有 P0–P2；这一节是把 11 条 P3 修完之后的核对，对照的是分支上一版 `7e359c1`。提交顺序：预登记 `9703384`（17:21:42）、预登记补充 `a7a4b37`（17:36:31）、代码和测试 `09423f7`（20:32:05）。**29.6 的预登记和代码是同一秒提交的，提交时间证明不了先后**，已在预登记 29.7 里写明。

这一轮收紧的规则（冒号编号的例外收窄、市场用语例外删除、股手份张、符号边界、后缀变体、形近冒号、繁体标签、新加的标签）都会被 verify 拿去重查旧事件（见 2.12），所以同样先在副本上核对：

- **生产主链副本上的 verify、13 个决策日的冻结重放：写本节时还没有跑成**（11-16 20:43 排进重任务队列，等锁 40 分钟超时退出；之后是 00:30–05:00 的禁跑时段）。**11-17 补跑**（`~/c3_scratch/p29fix_replay.sh`，做法同 2.12：只读沙盒、副本 bind 到生产路径，`7e359c1` 对 `09423f7`）：
  - 06:59（沙盒 `p29fix/sb_r1`，输出 `p29fix/out/replay_r1.log`）：11-16 的账本副本（主链 51 条、回放链 33 条），两边 `verify`、`verify --replay-chain` 都是 ok、errors 空，head 相同；13 天冻结重放，代码版本 `3127911`、`df2ff1b` 各一遍：退出码逐日相同（13 天都是 3），两份账本目录 45 个文件**逐字节相同**（65 条记录，1788601 字节，2895 个条目，42 处“〔已隐去〕”）。
  - 13:07（沙盒 `p29fix/sb_r1b`，`out/replay_r1b.log`）：换成 11-17 13:03 新复制的账本副本（主链 63 条，前 51 条和 11-16 的副本相同；回放链 33 条），verify 两边都 ok；重放结果同上，逐字节相同。
  - 和 2.12 的数字不同（2.12：12 天退出码 3、11-13 是 0，2996 个条目、46 个文件），是**输入变了，不是代码**：生产的纸面账本 `paper_a` 已经走到 11-16，重放时每天纸面账户那一段都记 missing（“纸面账本停在 2026-11-16，不是 …”），所以 11-13 也是 3。两边面对的是同一份输入，比的是是否逐字节相同。
  - 重放只写临时目录；生产账本几个文件的修改时间、大小前后相同。
- **回归**：`tests/v2` 全量（`-m 'not integration'`，经 `heavy_run.sh` 限 4G），**在真正的 git 检出里跑**（`git worktree`）：`7e359c1` 4176 条全过（0 失败、0 错误、0 跳过，584 s）；`09423f7` 4445 条全过（0 失败、0 错误、0 跳过，669 s）。junit 逐条比对：**新增失败 0**；只在新提交上有的 280 条（270 条 `test_p29_p3_*`，加旧测试新增的 10 个参数）；只在 `7e359c1` 上有的 11 条，全部是预登记 29.7.13 第 6 条写明要改的：`test_p29_market_terms_before_a_suffixed_code_pass` 的 4 个参数（改名）、`test_p29_colon_chained_ids_with_an_english_money_word_pass` 的 5 个参数、`test_p29_names_and_words_after_a_code_are_not_currency_units[600519.SH 股]`、`test_p29_is_listed_code_accepts_every_family_in_the_range_table[932000-CSI]`。
- **变异**：38 个（P3-1 到 P3-8、P3-10 每条至少一个，另加 3 个针对这次挪动过的 29 原有规则），全部被测试杀死；不改代码的对照通过。每个变异跑完用 `git checkout` 还原并断言文件与原文相同。
- 真实文本逐字符串对照、lake 误伤集、D9 标题集、Line A 抽查见《隐私闸对照表》第 5 节。

**多出来的两条写法约束**（生成文字时）：“持仓”“仓位”后面接带后缀的代码可以，但代码后面不要再跟股、手、份、张；“主力资金”“北向资金”“南向资金”“两融余额”后面不要直接接带后缀的代码（写成 `主力资金净流出（300750.SZ）` 或 `贵州茅台（600519.SH）主力资金净流出`；主控 11-17 接受 `主力资金 300750.SZ 净流出` 这类写法以后被遮或拒，Line A 代码不改）。真实文本里这两种写法现在都是 0 处。证据编号里含英文金额词的，只有 `margin:<代码>:<YYYY-MM-DD>` 这一个形状放行；以后新加的证据类别名不要用金额词（对照表“字段名提示”）。

脚本和输出在仓库外：`~/c3_scratch/p29fix/{recon.py,cmp_all.py,mutate.py,corpus.py}`、`~/c3_scratch/p29fix/out/`、`~/c3_scratch/p29fix/reg/junit_{base,new}.xml`、`~/c3_scratch/p29fix_{reg,replay,pipeline}.sh`（变异是 `p29fix_pipeline.sh` 调 `p29fix/mutate.py`；原来写的 `p29fix_mut.sh` 不存在，11-17 更正）、沙盒 `~/c3_scratch/p29fix/sb_r1/`（`p29fix_replay.sh` 第二个参数是沙盒目录的后缀）。

### 2.14 事后改动 29.8：主控 11-17 的裁定和第二轮（生产影响的核对）

规则见预登记 29.8（含 29.8.8）和《隐私闸对照表》第 3 节。提交顺序：预登记 `da397d3`（11-17 01:36:53）、代码和测试 `2cde443`（11-17 13:01:59）、预登记补充 `dd00168`（11-20 07:13:19）、只加测试 `baa1888`（11-20 07:13:59，`privacy.py` 不变）。对照 `7e359c1`。

- **生产主链副本上的 verify**（每次都是先把生产账本只读复制到临时目录，复制前后核对生产目录的文件列表、修改时间、大小不变，再在沙盒里把副本 bind 到生产路径；生产路径上从不跑 verify）：
  - 11-17 14:17（`p29fix/out/replay_r2.log`，沙盒 `p29fix/sb_r2`）：11-17 13:03 的副本，主链 63 条、回放链 33 条：`7e359c1`、`2cde443` 的 `verify`、`verify --replay-chain` 都是 ok、errors 空，主链 head 相同。
  - 11-20 05:01（`out/replay_r3.log`，沙盒 `sb_r3`）：11-20 05:01 新复制的副本，主链 75 条（前 63 条和 11-17 的副本相同）、回放链 33 条：两边都 ok、errors 空，head 相同。
- **13 个决策日的冻结重放**（10-22 到 11-13，时钟钉在 2026-11-15T00:00Z，代码版本 `3127911`、`df2ff1b` 各一遍，同 2.12、2.13）：
  - 11-17（r2）、11-20（r3）两次：退出码逐日相同（13 天都是 3），两份账本目录 45 个文件**逐字节相同**（65 条记录，1788601 字节，2895 个条目，42 处“〔已隐去〕”），逐字段比对差异 0。
  - r3 和 11-17 那几次的 sha256 不同，是输入变了：`paper_diagnosis` 那一段的 10 个 `reason` 从“纸面账本 paper_a 停在 2026-11-16”变成“停在 2026-11-18”。两边面对同一份输入，仍然逐字节相同。
- **加两天的重放（r3x，`out/replay_r3x.log`）**：13 天加上 11-16、11-17（11-17 之后生产上有真实冻结的就这两个决策日），时钟钉在 2026-11-19T00:00Z：15 天退出码逐日相同（都是 3），账本目录 53 个文件逐字节相同（75 条记录，2060483 字节，3315 个条目，46 处“〔已隐去〕”）。
- **11-18 这个决策日生产上没有冻结（如实记录）**：11-19 WSL 从 02:38 停到 13:28，11-19 那次冻结（冻结的是 11-18）没有跑。11-20 05:01 复制时生产主链 75 条，最后一次写入是 11-18 11:20，最新的决策日是 11-17。所以 r3x 只加到 11-17，没有 11-18；13 天重放不受影响。
- 每次重放只写临时目录，生产账本几个文件的修改时间和大小前后相同。
- **回归**：`tests/v2` 全量（`-m 'not integration'`，经 `heavy_run.sh` 限 4G，真正的 git 检出）：`2cde443` 4577 条全过（0 失败、0 错误、0 跳过，641 s）。junit 逐条比对：对 `7e359c1`，新增失败 0；对 `09423f7`，新增失败 0，多出 133 条（132 条 `p29_r2` 加 `600519.SH retry again`），少了 1 条（`test_p29_names_and_words_after_a_code_are_not_currency_units[600519.SH try again]`，29.8.3 写明的挪动）。预登记 29.8.7 写的是“两处”，另一处（`test_p29_currency_code_before_or_after_a_suffixed_code` 改断言）参数名没有变，所以只消失 1 条。`baa1888`（11-20 07:22）4587 条全过（0 失败、0 错误、0 跳过，733 s）；对 `7e359c1`、`2cde443` 新增失败都是 0；对 `2cde443` 只多出 29.8.8 的 10 条，没有消失的。
- **变异**（`p29fix/mutate.py`，53 个：29.7 的 38 个加 29.8.2 到 29.8.4 的 15 个；每个跑完用 `git checkout` 还原并断言文件与原文相同）：`2cde443` 上（11-20 06:21）52 个被杀、**M03 存活**（量级规则的间隔只认空白；原因和补的测试见预登记 29.8.8）；补测试之后 `baa1888` 上（11-20 07:35）**53 个全部被杀**，M03 由 `test_p29_r2_magnitude_scrub_after_a_colon_or_equals_takes_the_code` 杀死；不改代码的对照通过。`baa1888` 只改测试，所以 verify 和冻结重放沿用 `2cde443` 的结果。
- 真实文本、lake 误伤集、D9 标题集、Line A 抽查和“不改的那一类有多少误拦”的实验见《隐私闸对照表》第 5 节。

脚本和输出在仓库外：`~/c3_scratch/p29h_{heavy,phase2,rest,final}.sh`（`p29h_heavy.sh` 跑了 11-17 的复制、重放和回归；后面几个跑 11-20 的部分）、`~/c3_scratch/p29h/{replay.sh,replay2.sh,reg.sh,cmp_all.py,corpus.py,probe_leak.py,cmp_junit.py}`、`~/c3_scratch/p29fix/out/{replay_r1b,replay_r2,replay_r3,replay_r3x,cmp_all.r3,probe_leak.r3,exp1,mut_r2,mut_r3}.*`、`~/c3_scratch/p29fix/reg/junit_{new2,new3}.xml`、账本副本 `~/c3_scratch/p29fix/led/{orig2,orig3}`。

### 2.15 事后改动 29.9：主控 11-20 的裁定和第三轮（生产影响的核对）

规则见预登记 29.9 和《隐私闸对照表》第 3 节。提交顺序：预登记 `1d2d2c1`（11-20 07:47:08）→ 代码和测试 `da76c5d`（11-20 12:12:24）。29.8.8 的 `baa1888` 只改测试：`privacy.py` 在 `2cde443`、`baa1888` 上是同一个 blob `63fc96d`（`git diff 2cde443 baa1888 -- privacy.py` 0 行）。所以那一轮沿用 `2cde443` 的 verify 和重放。`da76c5d` 的 `privacy.py` 是 `c773361`。对照 `7e359c1`。

- **四个对照集**（在提交前的工作区上量，内容和 `da76c5d` 相同，作为预登记 29.9.1 的验收）：真实文本、lake 误伤集、D9 标题集、Line A 抽查，新增误拦都是 0，脱敏差异都是 0。见对照表第 5 节。
- **回归**（`tests/v2` 全量，真正的 git 检出，11-20 15:17）：`da76c5d` 4624 条全过（0 失败、0 错误、0 跳过，592 s）。
  - 对 `7e359c1`：新增失败 0。
  - 对 `baa1888`：新增失败 0，多出 42 条（29.9 的新测试），少了 5 条。少的 5 条正是预登记 29.9.1 写明要从 `test_p29_r2_forms_ruled_as_not_amounts_or_left_alone_pass` 挪走的 5 个参数。
- **变异**（`p29fix/mutate.py` 59 个：29.8 的 53 个加 29.9 的 6 个）：**59 个全部被杀**，不改代码的对照通过。改动前的版本留在 `mutate_r2.py`。
- **生产账本只读副本上的 verify**：副本是 11-20 15:17 复制的 `orig4`，主链 89 条（前 75 条和 05:01 的副本相同），回放链 33 条。复制前确认没有生产任务在跑，复制前后核对了生产目录。`7e359c1`、`da76c5d` 的 `verify`、`verify --replay-chain` 都是 ok、errors 空，主链 head 相同。
- **13 天冻结重放**（r4，时钟 11-15，代码版本 `3127911`、`df2ff1b` 各一遍）：退出码逐日相同（13 天都是 3），两份账本目录 45 个文件**逐字节相同**（65 条记录，1788601 字节，2895 个条目，42 处“〔已隐去〕”），逐字段差异 0。
- **15 天冻结重放**（r4x，加 11-16、11-17，时钟 11-19）：15 天退出码逐日相同，53 个文件逐字节相同（75 条记录，2060483 字节，3315 个条目，46 处“〔已隐去〕”）。
- 两次重放生产账本几个文件的修改时间、大小前后相同。
- **生产上 11-18、11-19 两个决策日（如实记录，接 2.14）**：
  - 11-20 15:17 的副本里，11-20 11:20 的生产运行补上了 11-18 的冻结（4 段 ok、1 段 missing），11-19 记了 5 段 missing。
  - 12:41 生产又起了一个补跑（`daily_shadow.sh 2026-11-19 2026-11-18`），到 15:17 已结束；主链的修改时间仍是 11:20，这次补跑没有写账本。
  - 这次的单元在 12:41 碰到这个补跑，按脚本规则停下，等生产空闲两分钟后才复制账本、开跑。
  - r4x 仍只到 11-17：那是 2.14 定下的 15 天集合，11-18 的冻结是补的，这次没有加进重放。
- **加做的 16 天冻结重放（r5x，主控 11-20 要求，预登记 29.9.4，单独记录，不改上面 13 天、15 天的数字）**：15 天加 11-18，时钟钉在 2026-11-20T00:00Z。
  - 账本副本是 11-20 17:54 新复制的 `orig5`：复制前确认没有生产任务在跑，复制前后核对了生产目录。主链 89 条、回放链 33 条，和 15:17 的 `orig4` 完全相同。
  - verify 两边都是 ok、errors 空，head 相同。
  - 重放代码版本 `3127911`、`df2ff1b` 各一遍，`7e359c1` 对 `da76c5d`：16 天退出码逐日相同（都是 3），两份账本目录 56 个文件**逐字节相同**（80 条记录，2195549 字节，3529 个条目，46 处“〔已隐去〕”），逐字段差异 0。
  - 生产账本几个文件的修改时间、大小前后相同。输出 `p29fix/out/replay_r5x.log`，脚本 `~/c3_scratch/p29h_r5.sh`。

脚本和输出在仓库外：`~/c3_scratch/p29h_{cmp4,b2,b_inner,waitprod,r5}.sh`、`~/c3_scratch/p29h_mutfix3.py`，输出 `~/c3_scratch/p29fix/out/{cmp_all.r4,probe_leak.r4,mut_r4,replay_r4,replay_r4x,replay_r5x}.*`、`p29fix/reg/junit_new4.xml`，账本副本 `~/c3_scratch/p29fix/led/{orig4,orig5}`。

### 2.16 事后改动 29.10：Judge 对 29.8–29.9 复核的 P3-R3-1 到 P3-R3-5（生产影响的核对）

规则见预登记 29.10（含 29.10.7）和《隐私闸对照表》第 3 节。

提交顺序：

| 提交 | 时间 | 内容 |
|---|---|---|
| `ca47e31` | 11-20 23:13:59 | 预登记 29.10 |
| `8e1389e` | 11-20 23:19:21 | 预登记 29.10.7 |
| `ddc5403` | 11-21 05:05:19 | 代码和测试 |

`ddc5403` 由早上的流水脚本（`~/c3_scratch/p29h_m.sh`）在四个对照集验收通过后自动提交；验收不过就不提交。`privacy.py` 的 blob 是 `f99b908`。对照 `7e359c1`。重任务都在 05:01 之后，到 06:09 全部结束。

- **四个对照集**：新增误拦 0、少拦 0、脱敏差异 0，见对照表第 5 节。
- **回归**（`tests/v2` 全量，真正的 git 检出，11-21 05:42）：`ddc5403` 4732 条全过（0 失败、0 错误、0 跳过，664 s）。
  - 对 `7e359c1`：新增失败 0。
  - 对 `da76c5d`：新增失败 0，多出 108 条，没有消失的。
- **变异**（`p29fix/mutate.py` 75 个，是 29.9 的 59 个加 29.10 的 16 个）：**75 个全部被杀**，不改代码的对照通过。
  - 新加的 16 个包括 Judge 复核里存活的 N08、N09、N15 三种写法（J08、J09、J15）。
  - 改之前的版本留在 `mutate_r4.py`。
- **生产账本只读副本上的 verify**：
  - 副本是 11-21 05:06 复制的 `orig6`，主链 89 条、回放链 33 条，和 11-20 的 `orig5` 相同。
  - 复制时避开了生产 cron（11:20、12:21、12:24），复制前确认没有生产任务在跑，复制前后核对了生产目录。
  - `7e359c1`、`ddc5403` 的 `verify`、`verify --replay-chain` 都是 ok、errors 空，head 相同。
- **冻结重放**：日志开头打印实际参数（天数、时钟、代码版本、账本副本），这是 Judge R3.5 指出的小瑕疵，已改。代码版本 `3127911`、`df2ff1b` 各一遍，`7e359c1` 对 `ddc5403` 全部**逐字节相同**，逐字段差异 0。

| 组 | 时钟 | 退出码 | 账本目录 |
|---|---|---|---|
| r6：13 天 | 11-15 | 13 天都是 3 | 45 个文件，65 条记录，1788601 字节，2895 个条目，42 处“〔已隐去〕” |
| r6x：15 天 | 11-19 | 都是 3 | 53 个文件，75 条记录，2060483 字节，3315 个条目，46 处 |
| r6y：16 天 | 11-20 | 都是 3 | 56 个文件，80 条记录，2195549 字节，3529 个条目，46 处 |

  - 和前几轮相比，sha256 变了，是输入变了：`paper_diagnosis` 的 `reason` 里纸面账本 `paper_a` 停的日子变了（r6y 对 r5x 是 13 处，“停在 2026-11-19”变成“停在 2026-11-20”）。两边面对同一份输入。
  - 生产账本几个文件的修改时间、大小前后相同。

脚本和输出在仓库外：`~/c3_scratch/p29h_{m,c_inner,t5}.sh`、`~/c3_scratch/p29h_{mutfix4,mutfix5,replayfix}.py`，输出 `~/c3_scratch/p29fix/out/{cmp_all.r5,probe_leak.r5,mut_r5,replay_r6,replay_r6x,replay_r6y}.*`、`p29fix/reg/junit_new5.xml`，账本副本 `~/c3_scratch/p29fix/led/orig6`。

## 3. 没有实现的（口径不变，见增补 W15.7）

| 增补 | 内容 | 现在的样子 |
|---|---|---|
| W6 | 过程达标、结果有利、二乘二表、信心校准、`dl-metrics-v3` | `report` 仍是 `dl-metrics-v2`，只读主链。`decisions.json` 的 `summary` 恒为空，并写明“不给 0” |
| W10 | P2 按用户分别算 | **已实现（APP-B4，见 2.2）** |
| W7 | 本机个人映射和个人 P2 | 没有 |
| W13.1 | `diagnosis_ratio` 批处理事件 | `views.py` 的页面名没有加第五个。它属于站长持仓的一次性任务 |
| W2 | 停用成员的命令 | 没有命令，手工删目录 |

（APP-B3 时这里写过一条提醒：`report` 读不到用户链，所以不能先开开关。APP-B4 已经补上，这条提醒作废。）

## 4. 两种模式

| | 退路（缺省） | 用户链 |
|---|---|---|
| 开关 | 不设 `QM_DECISION_USER_CHAIN` | `QM_DECISION_USER_CHAIN=1` |
| 动作写到 | 主链，事件与命令行原来写的一模一样 | `users/<uid>/`，带 W4 的新字段 |
| 回执 | 网关的 `receipts.jsonl`（不是哈希链） | `users/<uid>/` 里的 `seen` 事件 |
| 信心、证伪代码、所见版本、幂等编号 | 网关的 `actions.jsonl` | 链上 |
| 合并卡 | 逐条写，不原子，重放时从断点补完 | 一批原子 |
| 同一个幂等编号、不同内容 | 409 | 返回第一次的结果（W4 的原话） |
| 原编号重放时那一批不完整或已作废 | 从断点补完（W14.8） | 409，`code` 是 `incomplete_batch` 或 `voided`（W18.2） |
| 没有给用户看过的冻结事件 | 422 | 422（W18.3） |
| 谁能写 | 只有站长 | 站长；研究层已对他打开的成员（写自己的链） |
| `me/chain/head` | 主链链头，加网关日志的条数和 `incomplete_batches` | 主链链头，加自己那条链的链头、`readable`、`incomplete_batches` |
| 今日和决策日志 | 读主链，旁注去网关日志里按 `seq` 和哈希对 | 读主链里 W 之前的动作，加自己的链 |

### 4.1 切到用户链（由主控在 11-17 判定点之后做）

前提（缺一条不切）：

- W 的实现过了 Judge，包括 `report` 按用户读链（W17）和 Judge B3 的条件（事后改动 18、W18）；站长同意。
- 合进 `qmv2-integration` 的是**已经与 D1-V（`v2/d1-hmac`）合并、并且合并之后的 `chain.py` 重新验过的版本**，不是本分支单独的版本（Judge B3 3.5 节）。
- **没有不完整的批，手机的发件箱是空的。** 具体查三处：`GET /m/v1/me/chain/head` 的 `gateway_log.incomplete_batches` 是 0；最新的 `users/u01/decisions.json` 里 `incomplete_batches` 是 0；手机“待发送”里没有东西（每一台配过对的设备都看）。原因：退路期间留着的半批，切换之后用原编号重放，用户链模式的网关不认识网关日志里的登记，会把整批写进用户链；主链上已有的那几条加上用户链上的一整批，同一次点击算了两遍。有半批时先在退路模式下用原编号重发到补完，再切。
- **先在主链的副本上演练一遍。** 把账本目录整份复制到临时目录（只许复制，不许链接），网关指向副本、打开开关，走完下面第 5 步的验证。真链上不留试验动作：真链上第 5 步的那次记录就是第一条真实的 W 事件，要是站长真想记的一条。

步骤：

1. 在冻结任务和网关共用的那个检出（`qmv2-integration`）里合入上面说的那个版本。
2. 给**网关**的服务环境加 `QM_DECISION_USER_CHAIN=1`，重启网关。站长要用命令行 `act` 的话，那个终端也要设同一个变量，否则命令行仍写主链。
3. 定时的冻结、打分任务**不需要**设这个变量：它们不写用户动作。`verify` 不看开关，只要 `users/` 下有链就一起校验。
4. 在 `D1_decision_ledger.md` 的“事后改动”里记一条：切换的时刻、**当时主链的 `seq` 和链头哈希**（`head.json` 里的两项，以后要能复核分界点）、切换前主链上的用户动作条数、网关日志里的回执条数（W0：两步的分界点要记）。
5. 验证：在手机上对一张卡回执、记录一次；`python -m quantmind.v2.decision_ledger verify` 退出码 0，输出里有 `users.u01.ok = true`；主链的 `user_action` 条数没有变；`users/` 目录里有内容为 `*` 的 `.gitignore`。
6. 网关日志里已有的回执**不补写进链**（W0）。`receipts.jsonl`、`actions.jsonl` 原样留着，以后的报告里单列。

7. 有了成员之后要知道：任何一条成员的链坏了，每天的 `verify` 退出码都是 4，导出把 `research/` 标 `failed`，写接口 503（W5 的规定）。处理办法按情形分：
   - 最后一行没写完：`repair-tail --uid <uid>`，再按需要 `void-batch`（2.3 节）。
   - 别的损坏（中间的行读不出来、哈希对不上、链头对不上）：成员的链可以整条删掉，即删 `users/<uid>/` 这个目录（W2），别人的链和主链不受影响；删之前把目录另存一份，并在事后改动里记一条。**站长的链（`u01`）不能删**，只能按上一条恢复；恢复不了就停在这里，不要手改链文件。

### 4.2 退回退路

退回之前同样要求：**用户链上没有不完整的批**（`me/chain/head` 的 `user.incomplete_batches` 是 0；不是 0 就先 `void-batch`），**手机的发件箱是空的**。反方向的原因相同：写在用户链里的编号，退路模式的网关日志里没有，重放会在主链上再写一遍。退回之后也要再看一眼发件箱是空的。

1. 去掉网关服务环境里的 `QM_DECISION_USER_CHAIN`，重启网关。新动作回到主链，新回执回到网关日志。
2. **不要删 `users/`。** 已经写进用户链的事件原样保留，`verify` 照常校验它们，今日和决策日志照常把它们合并进来。
3. 在“事后改动”里记一条（W15.1），同样带上当时主链的 `seq` 和链头哈希、用户链的 `seq` 和链头哈希。
4. 退回之后同一个用户的动作分在两处：主链（切换前和退回后）和用户链（中间那一段）。合并读取按时间排，取截止前最后一条有效记录，规则不变（W15.6）。

### 4.3 两种模式都要知道的

- 开关是进程启动时读的。改了环境变量不重启，网关不会变。
- 网关和命令行各读各的环境变量。两边不一致时，同一个用户的动作会分写两处；不会丢，但不整齐。
- 导出不看开关，只看 `users/u01/` 这条链在不在。链在但哈希对不上时，今日和决策日志都是 `failed`，不显示记录状态。
- 成员能不能写，在用户链模式下取决于研究层开关（网关的 `users.json`）。v1 只有站长。

## 5. `users/u01/decisions.json`

由导出任务生成。`data` 的字段对齐客户端的 `UsersDecisions`：

| 字段 | 内容 |
|---|---|
| `days[]` | 最近 30 个交易日里，`paper_orders` 和 `brain` 两段有条目的决策日，新的在前 |
| `days[].pending` | 还没记、并且还没过截止的条目数。过了截止没记的不算待决定 |
| `days[].recorded`、`before_visible`、`late` | 记过的条目数；其中有效记录早于结果可见的；只有截止后记录的 |
| `days[].items[]` | 每个记过的条目一行，取截止前最后一条有效记录（只有截止后的就取最后一条）：`item_id, title, section, did, fraction, timing, seen, falsify_code, confidence, seq, hash, scorable`，另加 `chain`（这条记录在主链还是用户链） |
| `items[].seen` | 有回执且版本是当前冻结版：“看到了当前冻结版”；有回执但版本不同：“看到的是旧版”；没有：“没有看到回执” |
| `items[].hash` | 前 10 位 |
| `summary` | 恒为空（W6 没有实现）。`summary_note` 写明原因 |
| `incomplete_batches`、`voided_batches` | 没写完的批的个数（退路：网关日志里登记了 n 条、写成的不足 n 条；用户链：不完整且还没有作废的批）；已经作废的批的个数和动作条数 |
| `window`、`mode` | 时间窗；现在读的是哪种模式 |

- 合并卡在这里是逐条的：一次点击写了几条，就列几条。
- 盘前候选不在里面（不逐条决定）。个人持仓的行本阶段记不了，所以也没有；`scorable` 现在恒为真。
- 退路期间，信心、证伪代码、回执要去网关的日志目录里读（只读）。按 `seq` 对上之后还要比哈希，对不上的不认。网关日志丢了，这三项就是空，记录本身不受影响。
- 备注和自由文字的证伪条件不进这个文件。
