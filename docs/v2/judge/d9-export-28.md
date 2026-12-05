<!-- 代录说明：本文件由主控从 外援产出/QuantMind手机App_Judge_D9_28.5-28.6_20261116.md 原样代录（2026-12-06）。结论：dfd670d 通过；Y-1 修于 072bb47，复核（072bb47）通过；Z-1（P3）修于 fae94b9（28.15）。 -->

# QuantMind 手机 App：Judge D9 导出 28.5、28.6 复核（2026-11-16）

被验对象：分支 `v2/export-d9`，HEAD `5690f8b`，基线 `df2ff1b`。

| 条目 | 提交 | 内容 | 提交时间（悉尼） |
|---|---|---|---|
| 28.5 | 94fbaa8 | 预登记，纯文档 | 10:14:52 |
| 28.5 | faca39e | `day_steps` 改 `utf-8-sig`；包边界测试改为按导入语句和完整单词判断 | 10:16:17 |
| 28.6 | be62c2e | 预登记，纯文档 | 10:25:33 |
| 28.6 | 46766f2 | `cron_events`、`cron_log_start` 改 `utf-8-sig`，加测试 | 10:27:32 |
| 28.6 | 5690f8b | 只改测试（补 J02） | 10:28:21 |

来由：上一轮报告《Judge_D9导出_20261115》对 55bbccf 的复核，P3 建议 S4-1（读日志去 BOM）和 S4-3（包边界测试的子串禁用太粗）。28.5 落实 S4-1 的 status 文件和 S4-3；28.6 按主控裁定把 `cron.log` 的两处读取一起改。

## 1. 结论：有条件通过

- **`utf-8-sig` 这部分（28.5 第 1 条、28.6 全部）通过。** 三处读取在 `splitlines()` 和逐行迭代两种读法下都正确，真实日志改前改后逐项相同，回归没有新增失败。
- **条件是修 P2-1。** 28.5 第 2 条把包边界测试从子串改成"模块名整段 + 完整单词"之后，原来拦得住的一批导入现在拦不住了，其中有仓库里真实存在的 `quantmind.v2.llm_keys`。导出包本身现在是干净的，所以不是现存漏洞，是防线变松。改法只动测试，另写一条预登记即可。

| # | 级别 | 一句话 |
|---|---|---|
| P2-1 | P2 | 包边界测试放过了名字里带下划线或数字后缀的模块：导出包导入 `quantmind.v2.llm_keys`、`socketserver`、`urllib3`，5 个文件 327 项全绿；改动前的子串测试都能拦住 |
| P3-1 | P3 | `read_jsonl` 是同类遗漏：`actions.jsonl` 开头带 BOM 时第一条记录被悄悄丢掉 |
| P3-2 | P3 | 没有测试钉住"只剥文件开头的一个 BOM"：改成每一行都剥、或删掉全文所有 BOM，4 个变异全部存活 |
| P3-3 | P3 | 三处读取的 `errors="replace"` 没有测试：去掉后 3 个变异全部存活，日志里出现一个坏字节就会让导出抛异常 |
| P3-4 | P3 | 单独的 `\r` 做行尾没有测试：把 `splitlines()` 换成只按 `\n` 切行，变异存活 |

## 2. 提交核对

**预登记只增不删、先于代码。**
- `docs/v2/prereg/D1_decision_ledger.md` 从 55bbccf 到 HEAD 增 16 行、删 0 行；94fbaa8 和 be62c2e 各增 8 行，只动这一个文件。
- 五个提交是一条直线，文档提交都是对应代码提交的父提交。28.5 文档早于代码 1 分 25 秒，28.6 早 1 分 59 秒。作者时间和提交时间一致。
- 28.6 写明"取代 28.5 第 1 条末句"，没有回改 28.5 原文。

**改动范围。**
- 导出包只改了 `sources.py` 的 3 行，每行只把 `utf-8` 换成 `utf-8-sig` 并加注释。没有别的源码改动。
- 测试文件增 55 行、删 4 行：新增 `_banned_in` 和 `PKG_BANNED`，改写 `test_package_does_not_import_holdings_or_the_api`，新增 `test_28_5_day_steps_ignores_a_bom`、`test_28_6_cron_log_with_a_bom_reads_the_same`。
- 没有超出 28.5、28.6 的范围。

**不改的读取是否合理。** 我把导出包里所有读文件的地方过了一遍：

| 读取 | 带 BOM 时 | 判断 |
|---|---|---|
| `read_json` | 返回 None，当作缺失或损坏 | 不改合理。失败时往"不能当 ok"的方向走，JSON 都是自己的程序写的 |
| `_read_chain_once`（哈希链） | 报"第 1 行不是合法 JSON"，`hash_ok` 为假 | 不改合理。哈希链不该宽容 |
| `core.py` 里的 `json.loads(read_bytes())` | 正常解析 | 不受影响，`json.loads` 收到字节时自己认 BOM |
| yaml 配置 | 正常解析 | 不受影响 |
| **`read_jsonl`**（`build.py:789` 读网关的 `actions.jsonl`） | **第一条记录被丢掉，不报错** | 同类遗漏，见 P3-1 |

## 3. `utf-8-sig` 在两种读法下是否正确

结论：都正确。

**道理。** `utf-8-sig` 只剥流开头的一个 BOM。`read_text()` 一次解码；`open()` 逐行迭代走增量解码器，同样只在流的开头剥一次，和块边界无关。两种读法都开着通用换行，`\r\n` 和单独的 `\r` 在到达 `splitlines()` 或迭代器之前就已变成 `\n`。

**随机比对**（`probe.py`，旧版取 55bbccf 的 `sources.py`，三个函数一起比）：

| 性质 | 用例数 | 不同 |
|---|---|---|
| 文件不以 BOM 开头时，新旧结果相同 | 1332 | 0 |
| 新版读"BOM + 内容"的结果，等于旧版读"内容"的结果 | 1500 | 0 |

- 1500 份里有 1243 份，旧版读带 BOM 的文件会得出不同的结果，说明这批用例确实能区分新旧。
- 用例覆盖：`\n`、`\r\n`、单独 `\r` 三种行尾；有无末尾换行；行首混入的 BOM（不在文件开头）；非法字节；文件开头是 BOM 的前一两个字节、UTF-16 的 BOM、空白、NUL；每 50 份有一份几千行的大文件，用来走到增量解码的多块读取。

**边界用例**（新版的结果）：

| 文件 | `cron_log_start` | 事件数 | 步骤名 | 与旧版 |
|---|---|---|---|---|
| 空文件、只有 BOM、只有 BOM 的前 1 或 2 个字节 | None | 0 | 无 | 相同 |
| BOM + 一行，无末尾换行 | 2026-11-03 | 1 | `daily_v2` | 不同（旧版认不出） |
| BOM + 一行 + `\r\n` | 2026-11-03 | 1 | `daily_v2` | 不同（同上） |
| BOM + 两行，行尾是单独的 `\r` | 2026-11-03 | 2 | `daily_v2` | 不同（同上） |
| 两个 BOM 连着 | None | 0 | `﻿daily_v2` | 不同：只剥一个，第二个还在 |
| BOM 在第二行行首 | None | 0 | `﻿daily_v2` | 相同：不剥 |
| BOM 落在第 8192 字节附近（文件中间） | 2026-11-03 | 1 | `daily_v2` | 相同：不剥 |
| UTF-16 的 BOM 和内容 | None | 0 | 无 | 相同 |

"两个 BOM 连着"只剥一个，是 `utf-8-sig` 的标准行为，和 28.5、28.6 的"文件开头的 BOM"一致，不算问题。

## 4. 真实日志比对（只读，只输出是否相同和条数）

日志目录是导出的默认目录。探针装了审计钩子，全程没有打开或列出个人目录。

| 项目 | 结果 |
|---|---|
| `cron.log` 开头有没有 BOM | 没有 |
| `cron_log_start`：HEAD 对 55bbccf、对 faca39e | 相同、相同 |
| `cron_events`：HEAD 对 55bbccf、对 faca39e | 相同、相同，59 条 |
| `status` 文件（开发者没做，我补的）：`day_steps` HEAD 对 55bbccf | 14 个文件，14 个相同，带 BOM 的 0 个 |

开发者自述"真实 `cron.log` 改前改后逐项相同"属实。

## 5. 回归

三组都经 `heavy_run.sh` 限制在 4G。HEAD 在 17:35–17:41 跑，基线在 18:40–18:45 跑。

| 组 | df2ff1b | 5690f8b | 新增失败 | 基线有、分支消失 |
|---|---|---|---|---|
| 开发者的 5 个文件（`-m "not integration"`） | 313 通过 | **327 通过** | 0 | 0 |
| 隐私子集（`test_decision_ledger -k "privacy or gate or clean or scrub"`） | 236 通过 | **236 通过** | 0 | 0 |
| 上一轮 Judge 的 12 个文件 | 2044 通过 | 2058 通过 | 0 | 0 |

- 开发者自述的 327、236、0 失败、无新增失败、无消失用例，全部属实。
- 和上一轮在 55bbccf 上的 2056 项相比，多出的正好是 `test_28_5_…` 和 `test_28_6_…` 两项，没有减少。
- **HEAD 是绿的。** 中间提交 `0b44267` 是红的这件事上一轮已核实，本轮没有重跑；按主控安排在合入说明里写明即可。

## 6. 变异

在临时工作树 `mut`（5690f8b）里逐个改、跑测试、`git checkout` 还原，结束时状态为空，工作树已移除。先跑相关子集，存活的再跑更宽的范围：K 组跑整个 `test_mobile_export.py`（103 项），L 组跑开发者的 5 个文件（327 项）。

**复现开发者的 6 个：全部杀死，属实。**

| 变异 | 被谁杀死 |
|---|---|
| I01（即 J04）`day_steps` 改回 `utf-8` | `test_28_5_day_steps_ignores_a_bom` |
| I02 导出包导入 `sqlite3` | 包边界测试、子进程运行时测试 |
| I05 注释里提到 LLM | 包边界测试 |
| J01 `cron_events` 改回 `utf-8` | `test_28_6_…` |
| J02 `cron_log_start` 改回 `utf-8` | `test_28_6_…` |
| J03 两处都改回 | `test_28_6_…` |

"J02 是补测试之后才抓住的"也属实：把测试文件换回 46766f2 的版本，J02 存活；换成 5690f8b 的版本，J02 被杀死。

**我新造的 15 个：杀死 2 个，存活 13 个。**

| 变异 | 结果 | 说明 |
|---|---|---|
| K01 `cron_events` 每一行都剥 BOM | 存活 | P3-2 |
| K02 `cron_log_start` 每一行都剥 BOM | 存活 | P3-2 |
| K03 `day_steps` 每一行都剥 BOM | 存活 | P3-2 |
| K10 `cron_events` 删掉全文所有 BOM | 存活 | P3-2 |
| K04 `cron_log_start` 去 BOM 但不转换行尾（`newline=""`） | 存活 | 等价：`_CRON_RE` 末尾的 `(.*)` 会收下行尾的 `\r`，日期只取前 10 个字符 |
| K05 `cron_events` 去 BOM 但只按 `\n` 切行 | 存活 | `\n`、`\r\n` 下等价；单独的 `\r` 做行尾时不等价，见 P3-4 |
| K06 `day_steps` 去 BOM 但只按 `\n` 切行 | 存活 | 同上 |
| K07、K08、K09 三处分别去掉 `errors="replace"` | 存活 | P3-3 |
| L01 导出包导入 `quantmind.v2.llm_keys` | **存活**（327 项全过） | P2-1 |
| L04 导出包导入 `socketserver` | **存活**（327 项全过） | P2-1 |
| L05 导出包导入 `urllib3` | **存活**（327 项全过） | P2-1 |
| L02 导出包导入 `mobile_holdings.ratio` | 杀死 | 包边界测试没抓住，是 `test_mobile_holdings.py` 的 `test_only_the_task_touches_the_holdings_store` 抓住的 |
| L03 导出包导入 `mobile_holdings.store_ro` | 杀死 | 包边界测试没抓住，是子进程运行时测试抓住的（它连带加载了 `sqlite3`） |

"只去掉 BOM 不处理 `\r\n`"这一类（K04–K06）杀不死，根子在正则本身就容得下行尾的 `\r`，不是 28.6 的问题。

## 7. 问题明细

### P2-1 包边界测试放过了名字里带下划线或数字后缀的模块

**现象。** `_banned_in` 的导入规则要求模块名的某一整段等于禁用名，单词规则要求禁用名前后不是字母、数字、下划线。所以 `llm_keys`、`mobile_holdings`、`urllib3`、`socketserver` 两条规则都不中。改动前的子串测试都能拦住。

**规模**（`probe.py` 第 3 部分，把仓库 `quantmind/` 下 368 个模块逐个拼成导入语句）：
- 旧测试拦、新测试放的仓库内导入有 20 种写法，涉及 9 个模块：`quantmind.v2.llm_keys`、`quantmind.v2.mobile_holdings` 及其 4 个子模块、`quantmind.agents.llm_client`、`quantmind.core.llm_router`、`quantmind.models.llm_reranker`、`quantmind.models.llm_reranker_eval`。
- 仓库外的例子：`urllib3`、`socketserver`、`requests_toolbelt`、`httpx_sse`、`requests_cache`、`litellm`、`pysqlite3`、`socketio`。其中前四个在当前环境里装着。

**后面还有没有别的防线。** 子进程运行时测试只查 `quantmind.v2.holdings`、`.api`、`.exits`、`.assistant`、`fastapi`、`sqlite3`、`requests`、`httpx` 这几个前缀，不含 `llm_keys`、`mobile_holdings`、`urllib3`、`socketserver`。变异结果见第 6 节：L01、L04、L05 一路绿到底。

**为什么定 P2。**
- 实现和 28.5 第 2 条的字面是一致的，问题出在预登记本身：它只说了"无关的词不再误伤"，没说拦截面同时变窄了。
- `llm_keys` 是读模型密钥的模块，正是"导出包不碰模型"这条边界要拦的东西。
- 当前导出包是干净的：新旧两种检查在 HEAD 的 6 个源文件上都是 0 命中。所以这不是现存漏洞，不需要改导出包。

**新测试比旧测试强的地方**（如实记录）：`from quantmind.v2 import api`、不分大小写的 `LLM`、`OPENAI`，旧测试放过，新测试能拦；`fullmatch`、`llm_quota` 不再误伤。相对导入、`import … as`、函数内导入、`__import__('sqlite3')`、字符串形式的 `import_module('quantmind.v2.holdings')` 新旧都能拦。用字符串拼接出模块名的动态导入新旧都拦不住，不算本轮问题。

**复现。**
```
cd <分离工作树，5690f8b>
# 在 quantmind/v2/mobile_export/sources.py 的 "import json" 下一行加：
from quantmind.v2 import llm_keys  # noqa: F401
python -m pytest -q -p no:cacheprovider --no-cov -m "not integration" tests/v2/test_mobile_export.py \
  tests/v2/test_mobile_gateway.py tests/v2/test_mobile_holdings.py tests/v2/test_mobile_deploy.py tests/v2/test_decision_views.py
# 结果：327 passed
```
换成 `import socketserver` 或 `import urllib3` 结果相同。

**建议改法**（只动测试，另写一条预登记，例如 28.7）：
1. 导入规则里，把模块名的每一段再按下划线拆开，并去掉末尾的数字，任何一小段等于禁用名就算命中。这样 `llm_keys`、`mobile_holdings`、`llm_client`、`urllib3`、`requests_cache` 都能拦住，`fullmatch` 和 `llm_quota` 这类非导入的标识符仍然不受影响。`socketserver` 这种粘在一起的，用"某一段以禁用名开头"补上，或者直接加进禁用表。
2. 子进程运行时测试的前缀表补上 `quantmind.v2.llm_keys`、`quantmind.v2.mobile_holdings`、`urllib3`、`socketserver`。`socket` 本身要不要列，先确认标准库会不会间接加载它，这一点我没有验证。
3. 在方法自检里加上这几条反例：`from quantmind.v2 import llm_keys`、`from quantmind.v2.mobile_holdings import ratio`、`import urllib3`、`import socketserver`。

### P3-1 `read_jsonl` 是同类遗漏

`sources.read_jsonl` 用 `utf-8` 读、按 `\n` 切、逐行 `json.loads`，解析失败的行直接跳过。文件开头带 BOM 时第一行解析失败，被悄悄丢掉：探针里 3 条记录读出 2 条。它读的是网关的 `actions.jsonl`（`build.py:789`），丢的是第一条操作记录。和 `cron_events` 漏第一行是同一种毛病。文件由网关自己追加写，实际不会带 BOM。建议同样改成 `utf-8-sig`，或者在预登记里记为已知问题。

复现：写一个 `BOM + 三行 JSON` 的文件，`len(sources.read_jsonl(p))` 得 2。

### P3-2 没有测试钉住"只剥文件开头的一个 BOM"

K01、K02、K03、K10 都把"只剥开头"改成了"到处都剥"，103 项全过。现有两条测试只比了"开头带 BOM"和"不带"两种文件。建议各加一个用例：第二行行首带 `﻿` 时，那一行照旧认不出（`cron_events` 条数不变，`day_steps` 的步骤名仍带 `﻿`）。

### P3-3 三处读取的 `errors="replace"` 没有测试

K07、K08、K09 去掉这个参数后测试全过。去掉之后，日志里只要有一个非法字节，就会抛 `UnicodeDecodeError`；它不是 `OSError`，现有的 `except` 接不住，导出会直接失败。这是改动前就有的缺口，但正好落在本次改的三行上。建议加一个带 `\xff` 字节的合成日志用例，断言三个函数照常返回。

### P3-4 单独的 `\r` 做行尾没有测试

K05、K06 把 `splitlines()` 换成只按 `\n` 切行，测试全过。现有用例只有 `\n` 和 `\r\n`，这两种下结果确实相同；行尾是单独的 `\r` 时结果会变。生产日志不会这样写，建议顺手在 28.4 或 28.6 的合成用例里加一种 `\r` 行尾。

## 8. 现场和约束

- 我的工作目录是 `~/c3_scratch/judge_d9b/`：`wt` 在 5690f8b，状态干净；变异用的 `mut` 已移除。脚本：`probe.py`、`mutate.py`、`reg.sh`、`cmp.py`；结果：`probe.json`、`mut.log`、`reg_head.log`、`reg_base.log`、`junit_{head,base}_{main,priv,all12}.xml`。基线用的是上一轮留下的 `~/c3_scratch/judge_d9/base`（df2ff1b，干净）。
- 开发者工作树仍在 `v2/export-d9` 的 5690f8b，状态干净。我没有改分支代码，没有提交、push，没有用 stash。仓库里现有的 1 条 stash 不是我建的，我没有动它。
- 没有碰 crontab、生产工作树和别人的进程。真实日志只读，只输出了是否相同和条数。个人目录没有打开或列出。
- 重测试全部经 `heavy_run.sh`，在悉尼时间 17:35–19:07 之间跑完，没有碰 00:30–05:00 和 11:15–12:35。20:31 恢复后只做了收集结果、清理和写报告。


---

## 复核（733217d）

被验提交：

| 提交 | 内容 | 提交时间（悉尼，11-16） |
|---|---|---|
| 7ab2f39 | 预登记 28.7，纯文档 | 20:35:07 |
| 733217d | `read_jsonl` 改 `utf-8-sig`；包边界测试的导入规则按段拆分；补 4 条测试 | 20:38:18 |

### R.1 结论：通过

- P2-1 已修好：上一轮点名的模块全部重新拦住，三个存活的导入变异（L01、L04、L05）这次都被静态规则和运行时测试同时杀死。
- P3-1 到 P3-4 已落实，对应的存活变异全部杀死。
- 回归 331、236、2062 全部通过，没有新增失败，没有消失的用例。
- 剩下 3 条 P3，都不挡合入。

| # | 级别 | 一句话 |
|---|---|---|
| R-1 | P3 | 环境里装着的联网库 `websockets`、`websocket` 仍然放过：导出包加一行 `import websockets`，5 个文件 331 项全绿；最早的子串测试能拦住 |
| R-2 | P3 | 复合名字写在字符串里的动态导入，静态规则放过；放在导出时执行不到的函数里，运行时测试也看不到，331 项全绿 |
| R-3 | P3 | `read_jsonl`"只按 `\n` 切行"（事后改动 18）没有测试钉住：换成 `splitlines()`，331 项全绿 |

### R.2 改动范围

- 5690f8b 到 733217d 只动了三个文件：预登记、`sources.py`、`tests/v2/test_mobile_export.py`。
- 预登记追加 16 行、删 0 行，文档提交是代码提交的父提交，早 3 分 11 秒。28.7 如实写明了 28.5 第 2 条把拦截面变窄这件事，没有回改 28.5 原文。
- **导出包只改了 1 行**：`read_jsonl` 的 `utf-8` 换成 `utf-8-sig` 并加注释。我把 733217d 的 `sources.py` 和 5690f8b 的逐行比过，不同的只有这一行；`quantmind/` 下没有别的改动。
- 测试文件增 96 行、删 4 行：`_module_pieces`、`PKG_BANNED_MODULES`、`_banned_in` 的导入规则、方法自检的正反例、运行时前缀表加 4 个名字、4 条 `test_28_7_…`。没有越界。

### R.3 P2-1：导入规则

**开发自报属实。**
- 仓库 368 个模块逐个拼成导入语句，"最早的子串测试拦、现在放"的写法从 20 种降到 **0 种**。
- 反过来"最早不拦、现在多拦"的仓库模块也是 0 个，没有新的误伤。HEAD 的导出包在新规则下 0 命中。
- `fullmatch`、`llm_quota` 仍不命中。
- 两道防线各自独立有效：去掉运行时前缀表新加的四个名字，静态规则仍抓住 `llm_keys`（P07）；把静态规则退回不拆分，运行时测试仍抓住（P08）。

**我造的绕过写法**（`probe2.py`，40 种）：

| 写法 | 结果 |
|---|---|
| 相对导入：`from ..llm_keys import get_key`、`from .. import llm_keys`、`from ..mobile_holdings import ratio`、`from ...core.llm_router import route` | 全部拦住 |
| `as` 改名：`from quantmind.v2 import llm_keys as k`、`import quantmind.v2.mobile_holdings.ratio as r` | 全部拦住 |
| `from … import *`、函数内导入、双下划线、前导下划线（`_socket`） | 全部拦住 |
| 大小写：`from quantmind.v2 import LLM_keys`、`import OpenAI_client`、`import Requests_cache` | 放过，但不算绕过：Linux 上模块名分大小写，这些名字导入不到被禁的模块；最早的子串测试同样不拦 |
| 连写名字：`import websockets`、`import websocket` | **放过**，见 R-1 |
| 字符串里的动态导入：`importlib.import_module('quantmind.v2.llm_keys')`、`__import__('urllib3')`、`import_module('socketserver')`、`exec('import urllib3')` | **放过**，见 R-2 |
| 先导入父包再取属性：`import quantmind.v2 as v` 之后写 `v.llm_keys` | 放过，但这本身不会触发导入，子模块没被别人加载时会直接报错 |
| 假想的连写名字：`grequests`、`vllm`、`llmkeys`、`urllib3x`、`sockets` | 放过。环境里都没装，仓库里也没有，不单列 |

我另外把当前环境的 695 个顶层模块（已装的包加标准库）逐个过了一遍：最早的子串测试拦、现在放的，只剩 `websocket` 和 `websockets` 两个。

### R.4 P3-1：`read_jsonl`

1500 份随机合成的 jsonl（三种行尾、坏行、非法字节、行首混入 BOM、每 50 份一份大文件），旧版取 5690f8b：

| 性质 | 用例数 | 不同 |
|---|---|---|
| 文件不以 BOM 开头时，新旧结果相同 | 1471 | 0 |
| 新版读"BOM + 内容"等于旧版读"内容" | 1500 | 0 |

### R.5 回归

经 `heavy_run.sh` 限制在 4G，悉尼时间 11-17 05:05–05:10 跑，基线和 5690f8b 用的是我上一轮自己跑出的结果。

| 组 | df2ff1b | 5690f8b | 733217d | 新增失败 | 消失的用例 |
|---|---|---|---|---|---|
| 5 个文件 | 313 | 327 | **331** | 0 | 0 |
| 隐私子集 | 236 | 236 | **236** | 0 | 0 |
| 12 个文件 | 2044 | 2058 | **2062** | 0 | 0 |

相对 5690f8b 多出的正好是 4 条 `test_28_7_…`。开发自报的 331、236、2062 属实。

### R.6 变异

22 个，在临时工作树 `mut`（733217d）里逐个改、跑整个 `test_mobile_export.py`（107 项）、还原；存活的导入类变异再跑 5 个文件（331 项）。结束时状态为空，工作树已移除。

**复现开发者的 14 个：13 个杀死，K04 存活（等价变异），与自报一致。**

| 变异 | 结果 |
|---|---|
| K01、K03、K10（每行都剥 BOM、删掉全文所有 BOM） | 杀死，`test_28_7_only_the_bom_at_the_very_start_is_stripped` |
| K05、K06（只按 `\n` 切行） | 杀死，`test_28_7_lone_cr_line_endings` |
| K07、K08（去掉 `errors="replace"`） | 杀死，`test_28_7_bad_bytes_do_not_break_the_log_readers` |
| L01、L04、L05（导入 `llm_keys`、`socketserver`、`urllib3`） | 杀死，包边界测试和子进程运行时测试都失败 |
| N01（`read_jsonl` 改回 `utf-8`） | 杀死，`test_28_7_read_jsonl_keeps_the_first_record_behind_a_bom` |
| N03（拆分不按下划线）、N05（连写名字表清空） | 杀死，包边界测试的方法自检 |
| K04（`cron_log_start` 用 `newline=""`） | 存活，等价，理由同上一轮 |

**我新造的 8 个：杀死 5 个，存活 3 个。**

| 变异 | 结果 |
|---|---|
| P03 模块顶层动态导入 `quantmind.v2.llm_keys` | 杀死：静态规则没抓住，运行时测试抓住 |
| P05 `read_jsonl` 去掉 `errors="replace"` | 杀死 |
| P06 `read_jsonl` 删掉全文所有 BOM | 杀死 |
| P07 运行时前缀表去掉新加的四个，再导入 `llm_keys` | 杀死，静态规则抓住 |
| P08 静态规则退回不拆分，再导入 `llm_keys` | 杀死，运行时测试抓住 |
| P01 导入 `websockets` | **存活**（331 项全过），R-1 |
| P02 在函数里动态导入 `quantmind.agents.llm_client` | **存活**（331 项全过），R-2 |
| P04 `read_jsonl` 改用 `splitlines()` | **存活**（331 项全过），R-3 |

### R.7 剩余问题（P3）

**R-1 `websockets`、`websocket` 仍然放过。** 这两个是装在当前环境里的联网库。名字里的 `socket` 既不是下划线拆出来的一小段，也不在连写名字表里，运行时前缀表也没有它们。复现：在 `sources.py` 的 `import json` 下一行加 `import websockets  # noqa: F401`，跑 5 个文件，331 项通过。建议把这两个名字加进 `PKG_BANNED_MODULES` 和运行时前缀表；想一劳永逸的话，在测试里对环境里的全部顶层模块名做一次"子串命中而新规则不命中"的自查，命中的要么进表、要么写明豁免。

**R-2 字符串里的动态导入。** 单词规则只认完整单词，`'quantmind.v2.llm_keys'` 里的 `llm` 后面跟着下划线，不算；`'urllib3'`、`'socketserver'` 同理。最早的子串测试能拦住这些字符串。写在模块顶层时运行时测试能兜住（P03），写在导出时执行不到的函数里就两道都漏（P02）。这是故意才写得出来的写法，28.7 也没有承诺覆盖它，所以定 P3。建议在语法树里找出 `import_module`、`__import__` 调用的字符串参数，对它套用导入规则的拆分；或者对源码里所有形如模块名的字符串常量都套一遍。复现：在 `import json` 下一行加一个函数，函数体是 `import importlib` 和 `return importlib.import_module("quantmind.agents.llm_client")`，跑 5 个文件，331 项通过。

**R-3 `read_jsonl` 的切行方式没有测试。** 28.7 第 3 条写了"切行方式不变（只按 `\n`，事后改动 18）"，`test_28_7_read_jsonl_…` 的说明里也提到了，但用例里没有能区分 `split("\n")` 和 `splitlines()` 的输入。复现：把那一行的 `.split("\n")` 换成 `.splitlines()`，331 项通过。建议加一条记录，字符串值里带 ` ` 或 `\x85`（`json.dumps(..., ensure_ascii=False)` 写出），断言它完整读回。这是改动前就有的缺口。

**一个小提醒，不单列。** 新测试的源码里有 5 个直接写进去的 U+FEFF 字符（看不见），编辑器或格式化工具可能把它们悄悄删掉，测试就会失效或变味。建议写成 `"﻿"` 转义。

### R.8 现场和约束

- 轻量部分（看 diff、`probe2.py` 探针，不跑 pytest）在悉尼时间 11-17 01:33–01:35 做。**00:30–05:00 之间没有跑任何重测试**：回归和变异由等待脚本排到 05:02 之后，经 `heavy_run.sh` 在 05:05–06:43 之间跑完。
- 我的 `wt` 在 733217d，状态干净；`mut` 已移除。新增脚本和结果：`probe2.py`、`probe2.json`、`mutate2.py`、`mut2.log`、`reg_head2.log`、`junit_head2_*.xml`，都在 `~/c3_scratch/judge_d9b/`。
- 开发者工作树在 `v2/export-d9` 的 733217d，状态干净。我没有改分支代码，没有提交、push，没有用 stash（仓库里原有的 1 条 stash 没有动）。没有碰 crontab、生产工作树、个人目录和别人的进程。本轮没有读真实日志。


---

## 复核（9531e01）

接手的 Judge（上一位额度用完）。开发者自述只当线索，下面的结论都是我自己跑出来的。

被验提交：

| 提交 | 内容 | 提交时间（悉尼，11-17） |
|---|---|---|
| ba6496a | 预登记 28.8，纯文档 | 06:45:31 |
| 9531e01 | 只改 `tests/v2/test_mobile_export.py` | 06:47:06 |

### S.1 结论：通过

- R-1、R-2、R-3 和 BOM 提醒都按 28.8 的写法落实了。上一轮存活的 P01、P02、P04 在新测试下全部杀死，开发者的 Q 系列我复现了 3 个，也全部杀死。
- 回归 332、236、2063 全部通过，没有新增失败，没有消失的用例，和开发者的 junit 逐条一致。
- 新发现 4 条 P3，都不挡合入。其中 S-1、S-2 是绕过 28.8 动态导入规则的写法，都要故意写才写得出来，写在模块顶层时运行时测试仍能抓住。

| # | 级别 | 一句话 |
|---|---|---|
| S-1 | P3 | 动态导入规则只按字面找三个词。`getattr(builtins, '__imp' + 'ort__')`、`exec("import websockets")`、`pkgutil.resolve_name(...)` 放进导出时执行不到的函数里，332 项全绿 |
| S-2 | P3 | 全角字母能绕过：Python 会把 `__ｉmport__` 归一成 `__import__`，规则看的却是原文。放进函数里，332 项全绿 |
| S-3 | P3 | BOM 换成转义了，但 R-3 的新测试又直接写进去 3 个看不见的 U+2028、U+2029 |
| S-4 | P3 | 28.8 第 1 条写"已装的包加标准库，共 1627 个"，数字不对：实际约 687 个，1627 里有约 950 个是 `~/c3_scratch` 下的脚本。结论（只差 `websocket`、`websockets`）不受影响 |

### S.2 改动范围

- 733217d 到 9531e01 只动了两个文件：预登记 +9/−0，测试 +33/−7。`quantmind/` 下没有任何改动，**导出包没动**。
- ba6496a 是 9531e01 的父提交，早 1 分 35 秒，只增不删。
- 测试文件里的字面 U+FEFF 现在是 **0 个**，5 处都换成了 `"﻿"`。但新加的 `test_28_8_…` 里有 3 个字面 U+2028、U+2029（第 1704 行 2 个，第 1708 行 1 个），见 S-3。
- 新增的测试内容：
  - 连写名字表加 `websocket`、`websockets`；
  - `PKG_DYNAMIC` 规则；
  - 运行时前缀表加两个名字；
  - 方法自检加 8 个反例；
  - 1 条 `test_28_8_read_jsonl_splits_on_newline_only`。

  这些都没有超出 28.8 写的范围。
- HEAD 的 6 个导出包源文件在新规则下 0 命中。

### S.3 R-1：全量模块自查

我用 `probe3.py` 在 quantmind 环境下重做了自查，用 `-I` 运行，不把脚本所在目录算进去：
- 顶层模块共 685 个（在仓库目录下跑是 687 个）。
- 最早的子串规则会拦的有 18 个，9531e01 放过的是 **0 个**。

开发者写的 1627 个复现不出来。把 `~/c3_scratch` 放进 `sys.path` 后能得到 1635 个，说明那次扫描把草稿目录里约 950 个脚本也当成了模块。这只影响预登记里的这个数字，不影响结论，见 S-4。

### S.4 回归

经 `heavy_run.sh` 限制在 4G，在临时工作树 `judge_d9c/mut`（9531e01）里跑，悉尼时间 11-17 13:01–13:07。对照组是上一轮 Judge 自己跑的 733217d 结果（`judge_d9b/junit_head2_*`）。

| 组 | 733217d | 9531e01 | 新增失败 | 消失的用例 | 新增用例 |
|---|---|---|---|---|---|
| 5 个文件 | 331 | **332** | 0 | 0 | `test_28_8_read_jsonl_splits_on_newline_only` |
| 隐私子集 | 236 | **236** | 0 | 0 | — |
| 12 个文件 | 2062 | **2063** | 0 | 0 | 同上 |

开发者的 `d9y_junit_*.xml` 和我的结果比过：用例集合相同，逐条结果相同。开发者自报的 332、236、2063 属实。

### S.5 变异

共 12 个，都在 `mut`（9531e01）里做：逐个修改，跑 5 个文件（332 项），再用 `git checkout` 还原。T01 只跑 `test_mobile_export.py -k 28_8`。全部跑完后状态为空，工作树已移除。

**上一轮存活的 3 个：全部杀死。**

| 变异 | 结果 |
|---|---|
| P01 导入 `websockets` | 杀死：包边界测试、子进程运行时测试都失败 |
| P02 函数里 `importlib.import_module("quantmind.agents.llm_client")` | 杀死：包边界测试（`dynamic` 规则） |
| P04 `read_jsonl` 改用 `splitlines()` | 杀死：`test_28_8_read_jsonl_splits_on_newline_only` |

**开发者的 Q 系列，我复现了 3 个：全部杀死，与自报一致。**

| 变异 | 结果 |
|---|---|
| Q02 运行时前缀表去掉 `websocket(s)`，再导入 `websockets` | 杀死，静态规则抓住 |
| Q03 `PKG_DYNAMIC` 清空，再在函数里动态导入 | 杀死，方法自检的 28.8 反例抓住 |
| Q04 `_j = __import__("json")` | 杀死，规则不看参数 |

**我新造的 6 个：4 个存活，都是导入相关的绕过。**

| 变异 | 结果 |
|---|---|
| B01 函数里 `getattr(builtins, "__imp" + "ort__")("quantmind.agents.llm_client")` | **存活**（332 项全过），S-1 |
| B02 函数里 `exec("import websockets")` | **存活**，S-1 |
| B03 函数里 `pkgutil.resolve_name("quantmind.v2.llm_keys")` | **存活**，S-1 |
| B04 函数里 `__ｉmport__("urllib3")`（`ｉ` 是全角 U+FF49） | **存活**，S-2 |
| B05 模块顶层 `getattr(_b, "__imp" + "ort__")("websockets")` | 杀死：静态规则没抓住，运行时测试抓住 |
| T01 把测试里的字面 U+2028、U+2029 换成空格，再把 `read_jsonl` 改用 `splitlines()` | 杀死：靠 `\x85`、`\x0c`、`\r` 这三条，见 S-3 |

另外不跑 pytest，只用 `probe3.py` 把 21 种写法直接交给 9531e01 的 `_banned_in` 判断，结果如下：

| 写法 | 结果 |
|---|---|
| `sys.modules['quantmind.v2.holdings']` | 拦住（单词规则） |
| `import webｓockets`（全角 s 写在 import 语句里） | 拦住：AST 里的模块名已经归一成 `websockets` |
| 其余 19 种：上面的 B01–B04，以及 `eval('__imp'+'ort__(...)')`、`runpy.run_module(...)`、`exec(compile(...))`、`exec(codecs.decode('vzcbeg ...', 'rot13'))`、`vars(builtins)['_'+'_import__']`、`__builtins__['__imp'+'ort__']`、`sys.modules.get('quantmind.v2.mobile_holdings')`、`zipimport`、`sys.meta_path[0].find_spec(...)`、`subprocess.run([sys.executable, '-c', 'import urllib3'])` 等 | 放过 |

我在子进程里实际跑了 5 种写法，确认它们真能导入目标模块：`getattr(__builtins__, '__imp'+'ort__')('urllib3')`、`pkgutil.resolve_name('urllib3')`、全角 `__ｉmport__('json')`、全角 `ｉmportlib.ｉmport_module('json')`、rot13 加 `exec`。另外确认 `websockets` 和 `websocket` 在环境里都装着。

### S.6 问题明细（都是 P3）

**S-1 动态导入规则只按字面找三个词**

- **现象。** `PKG_DYNAMIC` 只查原文里有没有出现 `importlib`、`__import__`、`import_module`。下面几类写法都不会出现这三个词：
  - 字符串拼接：`'__imp' + 'ort__'`；
  - 把整句导入放进字符串交给 `exec`、`eval`；
  - 不经 `importlib` 的标准库入口：`pkgutil.resolve_name`、`runpy`。

  模块名写在字符串里，单词规则也认不出（`llm_keys`、`urllib3` 不是完整单词）。写在模块顶层时运行时测试能兜住（B05）；写在导出时执行不到的函数里，两道检查都漏。和 R-2 一样，要故意才写得出来，所以定 P3。
- **补规则的成本。** 我查过导出包 6 个文件的现状：
  - `exec`、`eval`、`getattr`、`setattr`、`vars`、`globals`、`__import__` 的调用都是 0 处；
  - 原文里没有 `__builtins__`、`builtins`、`runpy`、`pkgutil`、`zipimport`、`ctypes`、`marshal`、`sys.modules`；
  - `compile` 只以 `re.compile` 的形式出现（3 个文件，各 3 处）。

  所以可以直接禁，导出包一行都不用改。测试大约加 10 行，外加方法自检的反例。
- **建议**（只改测试，另写一条预登记）：
  1. 在 AST 里找调用：函数名（`ast.Name`）是 `exec`、`eval`、`compile`、`getattr`、`vars`、`globals`、`__import__` 中任何一个，就判违规。只查 `ast.Name`，所以 `re.compile` 这种属性调用不受影响。`getattr` 现在 0 处，可以整体禁掉；以后真要用，再放开"第二个参数是字符串常量、第一个参数不是 `builtins` 或 `__builtins__`"的写法。
  2. 导入规则的禁用表加 `builtins`、`runpy`、`pkgutil`、`zipimport`、`ctypes`、`marshal`；原文规则加 `__builtins__`、`sys.modules`。
  3. 子进程方向（可选）：`__main__.py:29` 用 `subprocess.run(["git", ..., "rev-parse", ...])` 取版本号，所以 `subprocess` 不能整体禁。可以要求每个 `subprocess` 调用的第一个参数都是以 `"git"` 开头的字面列表。现在 `subprocess.run([sys.executable, '-c', 'import urllib3'])` 在子进程里导入，静态规则和运行时测试都看不到。
- **复现。** 在 `sources.py` 的 `import json` 下一行加：
  ```
  def _probe():
      import builtins
      return getattr(builtins, "__imp" + "ort__")("quantmind.agents.llm_client")
  ```
  跑 5 个文件，332 项通过。把函数体换成 `exec("import websockets")`，或者换成 `import pkgutil` 加 `return pkgutil.resolve_name("quantmind.v2.llm_keys")`，结果相同。

**S-2 全角字母绕过动态导入规则**

- **现象。** Python 会把标识符做 NFKC 归一，所以 `__ｉmport__`、`ｉmportlib.ｉmport_module` 都能正常运行（子进程实测，见 S.5）。`dynamic` 规则查的是原文，查不到 `__import__` 这几个字。`import ｉmportlib` 这样的导入语句，AST 里的模块名已经是 `importlib`，但导入规则不禁 `importlib`，所以也放过。
- **建议。** 在 `_banned_in` 开头先做一次 `text = unicodedata.normalize("NFKC", text)`。或者改成对 AST 里的 `Name.id`、`Attribute.attr`、导入名做动态检查，这些名字已经归一过了。成本是 1 到 3 行。我查过，导出包里没有任何归一后会变成 ASCII 的非 ASCII 字母或数字。中文全角标点会被归一成半角，但不会拼出新的命中，所以没有误伤。
- **复现。** 在 `import json` 下一行加：
  ```
  def _probe():
      return __ｉmport__("urllib3")
  ```
  其中 `ｉ` 是 U+FF49。跑 5 个文件，332 项通过。

**S-3 新测试里又有看不见的字面字符**

`test_28_8_read_jsonl_splits_on_newline_only` 有 3 处直接写进去的分隔符：第 1704 行的 `"行分隔符 在中间"`、`"段分隔符 在中间"`，第 1708 行的 `assert " " in body`。这 3 处的空白其实是 U+2028、U+2029，不是普通空格。和上一轮的 BOM 是同一种风险，而且这两个字符会被不少编辑器、diff 工具当成换行显示。

如果它们被换成普通空格：
- 第 1708 行的断言会变成永远成立；
- 前两条记录就失去了检验作用。

测试现在仍能杀死 `splitlines()`（T01），靠的是另外两条记录里已经写成转义的 `\x85`、`\x0c`、`\r`。建议照 BOM 的做法，改写成 `" "`、`" "` 转义。

**S-4 预登记 28.8 第 1 条的数字不准**

原文是"已装的包加标准库，共 1627 个"。用 quantmind 环境，不带草稿目录，实际是 685 到 687 个。1627 是扫描时把 `~/c3_scratch` 放进了 `sys.path`，草稿脚本也被算了进去（我复现到 1635）。核对的结论没有错（S.3）。预登记只增不删，建议在下一条预登记里补一句更正，不要回改 28.8 原文。

### S.7 现场和约束

- 悉尼时间 11-17 12:58 开始。轻量部分在 12:58–13:01 做：看 diff、跑探针、数模块。重测试经 `heavy_run.sh`（4G）在 13:01–13:48 跑完：回归在 13:01–13:07，变异在 13:07–13:48。没有碰 00:30–05:00 和 11:15–12:35 这两个时段。
- 我的目录是 `~/c3_scratch/judge_d9c/`：
  - 脚本：`probe3.py`、`run_probe3.sh`、`mutate3.py`、`reg.sh`、`run_heavy.sh`、`cmp3.py`、`count.sh`；
  - 结果：`probe3.json`、`reg_head3.log`、`mut3.log`、`junit_head3_{main,priv,all12}.xml`。

  临时工作树 `mut` 已移除，移除前状态为空。
- 上一位 Judge 的 `~/c3_scratch/judge_d9b/` 只读过，没有改：`wt` 仍在 733217d，状态干净。开发者的 `d9y_*` 也只读过。
- 开发者工作树在 `v2/export-d9` 的 9531e01，状态干净。我没有改分支代码，没有提交、push，没有用 stash，没有碰 crontab、生产工作树、integration、个人目录和别人的进程，没有读真实日志。


---

## 复核（0022c81）

被验提交：

| 提交 | 内容 | 提交时间（悉尼，11-17） |
|---|---|---|
| a644383 | 预登记 28.9，纯文档 | 15:05:23 |
| 0022c81 | 只改 `tests/v2/test_mobile_export.py` | 15:07:26 |

### U.1 结论：通过

- 上一节（复核 9531e01）的 S-1 到 S-4 都按 28.9 的写法落实了。我的 B01–B04 在 0022c81 上全部杀死，B05 也杀死。
- 回归 333、236、2064 全部通过，没有新增失败，没有消失的用例，和开发者的 junit 逐条一致。
- 新发现 3 条 P3，都不挡合入。U-1 是又一批能绕过的写法。和前两轮一样，都要故意才写得出来，写在模块顶层时运行时测试仍能抓住。但这已经是第三轮在禁用表上补漏洞，我建议换成白名单，一次收口（见 U-1）。

| # | 级别 | 一句话 |
|---|---|---|
| U-1 | P3 | 禁用表还有 4 类缺口：`sys.modules["buil"+"tins"]`、`(lambda: 0).__globals__[...]`、`pickle.loads(b"c<模块>\n<名字>\n.")`、`os.system(...)` 放进函数里，5 个文件 333 项全绿 |
| U-2 | P3 | `subprocess` 规则只看第一个参数是不是 `"git"`，`["git", "-c", "alias.x=!<任意命令>", "x"]` 也照收 |
| U-3 | P3 | `_banned_in` 的说明文字还写着"两条（事后改动 28.5、28.7）"，没跟上 28.8、28.9；28.9 第 1 条写的 `getattr` 规则在代码里没有单独实现，靠的是禁 `builtins` 这个裸名字，效果相同 |

### U.2 改动范围

- 9531e01 到 0022c81 只动了两个文件：预登记 +14/−0，测试 +67/−3。`quantmind/` 下没有任何改动，**导出包没动**。
- a644383 是 0022c81 的父提交，早 2 分 3 秒，只增不删。28.9 第 4 条更正了 28.8 的模块数，没有回改 28.8 原文。
- **测试没有放宽原有断言。** 删掉的 3 行是：
  - `ast.walk(ast.parse(text))` 拆成先 `tree = ast.parse(text)`，后面复用；
  - 两处字面 U+2028、U+2029 改成转义，值不变。

  原有的正例、反例、运行时前缀表都没有删减。
- 新增的测试内容：
  - `PKG_EXEC_NAMES`、`PKG_EXEC_MODULES`；
  - `_exec_and_subprocess`；
  - `_banned_in` 开头先做 NFKC 归一；
  - 方法自检加 21 个反例、5 个正例；
  - `test_28_9_test_source_has_no_invisible_literals`。

  没有超出 28.9 写的范围。
- 测试文件里看不见的字面字符（Cc、Cf、Zl、Zp）现在是 **0 个**。
- HEAD 的 6 个导出包源文件在新规则下 0 命中。

### U.3 规则本身（`probe4.py`，不跑 pytest）

- 开发者的 21 个新反例：9531e01 版 `_banned_in` 拦 0 个，0022c81 版拦 21 个，与自报一致。
- 我的 B01–B04 在新规则下都拦住了：B01 靠禁 `builtins`，B02 靠禁 `exec`，B03 靠禁 `pkgutil`，B04 归一后命中 `__import__`。
- 按协调方的建议，我又试了 13 种写法：

| 写法 | 结果 |
|---|---|
| `import importlib as il`（`importlib` 起别名） | 拦住（`dynamic`） |
| C01 `getattr(sys.modules["buil" + "tins"], "__imp" + "ort__")(...)` | **放过** |
| C02 `(lambda: 0).__globals__["__buil" + "tins__"]["__imp" + "ort__"](...)` | **放过** |
| C03 `pickle.loads(b"cquantmind.v2.llm_keys\nload_keys\n.")` | **放过**：没有拼接，也没有双下划线 |
| C04 `os.system(sys.executable + " -c 'import urllib3'")` | **放过** |
| `operator.attrgetter("__imp" + "ort__")(sys.modules["buil" + "tins"])(...)` | **放过** |
| `sys.modules["buil" + "tins"].__dict__["__imp" + "ort__"](...)` | **放过** |
| `getattr(sys.modules["imp" + "ortlib"], "imp" + "ort_module")(...)` | **放过** |
| `subprocess.run(["git", "-c", "alias.x=!python -c '…'", "x"])` | **放过**，U-2 |
| `os.popen(...)` | **放过** |
| `().__class__.__base__.__subclasses__()` 里找 `BuiltinImporter` 加载 `builtins` | **放过** |
| `types.FunctionType(code, {})` | **放过** |
| `type(__loader__)("x", path).load_module()` | **放过** |

**语义实测**：在子进程里，目标用无害的 `json` 或已装的 `urllib3`，C01、C02（放在被导入的模块里）、C03（含带点的模块名）、`attrgetter`、`BuiltinImporter` 都真能把目标模块导入进来。其中 pickle 的 GLOBAL 指令会直接 `__import__` 指令里写的模块名。

### U.4 回归

经 `heavy_run.sh` 限制在 4G，在临时工作树 `judge_d9c/mut4`（0022c81）里跑，悉尼时间 11-20 05:16 排队，06:21 结束。对照组是我上一轮自己跑的 9531e01 结果（`judge_d9c/junit_head3_*`）。

| 组 | 9531e01 | 0022c81 | 新增失败 | 消失的用例 | 新增用例 |
|---|---|---|---|---|---|
| 5 个文件 | 332 | **333** | 0 | 0 | `test_28_9_test_source_has_no_invisible_literals` |
| 隐私子集 | 236 | **236** | 0 | 0 | — |
| 12 个文件 | 2063 | **2064** | 0 | 0 | 同上 |

开发者的 `d9z_junit_*.xml` 和我的结果比过：用例集合相同，逐条结果相同。开发者自报的 333、236、2064 属实。开发者那次回归在 11-20 05:07–05:13 跑，不在禁跑时段。

### U.5 变异

共 11 个，都在 `mut4`（0022c81）里做：逐个修改，跑 5 个文件（333 项），再用 `git checkout` 还原。T02 只跑 `-k 28_9`。悉尼时间 06:21–06:56 跑完，结束时状态为空，工作树已移除。

| 变异 | 结果 |
|---|---|
| B01 函数里 `getattr(builtins, "__imp" + "ort__")("quantmind.agents.llm_client")` | 杀死，包边界测试 |
| B02 函数里 `exec("import websockets")` | 杀死，包边界测试 |
| B03 函数里 `pkgutil.resolve_name("quantmind.v2.llm_keys")` | 杀死，包边界测试 |
| B04 函数里全角 `__ｉmport__("urllib3")` | 杀死，包边界测试 |
| B05 模块顶层 `getattr(_b, "__imp" + "ort__")("websockets")` | 杀死：包边界测试和运行时测试都失败 |
| C01 函数里 `getattr(sys.modules["buil" + "tins"], "__imp" + "ort__")("quantmind.agents.llm_client")` | **存活**（333 项全过），U-1 |
| C02 函数里 `(lambda: 0).__globals__["__buil" + "tins__"]["__imp" + "ort__"]("urllib3")` | **存活**，U-1 |
| C03 函数里 `pickle.loads(b"cquantmind.v2.llm_keys\nload_keys\n.")` | **存活**，U-1 |
| C04 函数里 `os.system(sys.executable + " -c 'import urllib3'")` | **存活**，U-1 |
| C05 模块顶层 `pickle.loads(b"curllib3\nPoolManager\n.")` | 杀死：静态规则没抓住，运行时测试抓住 |
| T02 测试源码的注释里加一个字面 U+2028 | 杀死，`test_28_9_test_source_has_no_invisible_literals` |

开发者自做的 Z01–Z03 我没有复现，这一轮重跑的是我自己的 B01–B05 和新造的 C 系列。

### U.6 问题明细（都是 P3）

**U-1 禁用表还有缺口，建议改成白名单一次收口**

- **现象。** 28.9 禁的是几个特定的名字和模块。不碰这些名字，照样能拿到 `__import__`：
  - 从 `sys.modules` 取（C01）；
  - 从函数的 `__globals__` 取（C02）；
  - 从 `__subclasses__()` 找到 `BuiltinImporter` 取；
  - 用 `operator.attrgetter` 取。

  也可以不经 `__import__`：
  - pickle 反序列化时会导入指令里写的模块（C03）；
  - `os.system`、`os.popen` 在子进程里导入（C04），而 28.8 和 28.9 只管了 `subprocess`。

  写在模块顶层时运行时测试能兜住（C05）。子进程方向（C04）运行时测试永远看不见。
- **为什么建议改白名单。** 这是第三轮补禁用表。Python 能拿到导入能力的路子列不完，再补一轮还会有下一批。导出包现在用到的东西是一个很小的固定集合（`probe4.py` 统计）：
  - 导入：`__future__`、`argparse`、`collections`、`dataclasses`、`datetime`、`hashlib`、`json`、`math`、`os`、`pandas`、`pathlib`、`re`、`secrets`、`subprocess`、`sys`、`time`、`yaml`、`zoneinfo`，以及 `quantmind.v2`、`quantmind.v2.decision_ledger.*`、`quantmind.v2.mobile_export.*`；
  - 双下划线属性：只有 `__name__`；
  - `sys.` 只用了 `stderr`；
  - `os.` 用了 `environ`、`open`、`close`、`write`、`fsync`、`replace`、`rename`、`symlink`、`readlink`、`chmod`、`getpid`、`path` 和 4 个 `O_*` 常量；
  - `subprocess` 只有 `__main__.py` 那一处 `["git", "-C", …, "rev-parse", "--short", "HEAD"]`。
- **建议**（只改测试，另写一条预登记）：
  1. 把导入改成白名单，只许上面这些模块，新增要改表。pickle、operator、types 这类模块就自动不许导入了。
  2. 双下划线属性只许 `__name__`。这样 C02、`__dict__`、`__subclasses__`、`__loader__`、`__globals__` 一并拦住。
  3. `sys.`、`os.` 的属性各设白名单，就是现有的那些。`sys.modules`、`os.system`、`os.popen`、`os.exec*`、`os.spawn*` 一并拦住。
  4. 保留 28.5 到 28.9 的禁用规则作为第二道检查。

  导出包一行都不用改，测试大约加 20 行。如果不想做，就在预登记里写明：这个测试防的是不小心引入的依赖，不防故意混淆；故意混淆的写法交给代码审查。
- **复现。** 在 `sources.py` 的 `import json` 下一行加：
  ```
  def _probe():
      import sys
      return getattr(sys.modules["buil" + "tins"], "__imp" + "ort__")("quantmind.agents.llm_client")
  ```
  跑 5 个文件，333 项通过。把函数体换成 `import pickle` 加 `return pickle.loads(b"cquantmind.v2.llm_keys\nload_keys\n.")`，或者换成 `import os, sys` 加 `os.system(sys.executable + " -c 'import urllib3'")`，结果相同。

**U-2 `subprocess` 的放行条件太宽**

只要求第一个参数是以 `"git"` 开头的字面列表。`git -c alias.x='!<命令>' x` 能执行任意 shell 命令，所以条件形同虚设。建议把放行条件钉成 `__main__.py` 现在这一种写法：`["git", "-C", <表达式>, "rev-parse", "--short", "HEAD"]`。或者至少不许参数里出现 `-c`、`--exec-path`、`alias`。复现：`_banned_in('import subprocess\nsubprocess.run(["git", "-c", "alias.x=!python -c \'import urllib3\'", "x"])\n')` 返回空列表。

**U-3 说明文字没跟上**

`_banned_in` 的 docstring 还停在"两条（事后改动 28.5、28.7）"，没提 28.8 的动态导入规则、28.9 的执行入口规则和 NFKC 归一。28.9 第 1 条写了"`getattr` 的第一个参数是 `builtins` 或 `__builtins__`"，代码里没有对应的单独判断，是禁 `builtins`、`__builtins__` 裸名字顺带覆盖的，效果相同。建议下次改测试时把 docstring 补齐。

### U.7 现场和约束

- 悉尼时间 11-20 05:14 开始（00:30–05:00 之后）。轻量部分在 05:14–05:16 做：看 diff、跑探针。重测试经 `heavy_run.sh`（4G）在 05:16–06:56 跑完：回归排队后在 06:21 结束，变异在 06:21–06:56。没有碰 00:30–05:00 和 11:15–12:35 这两个时段。07:12 收集结果，没有再跑重测试。
- 我的目录 `~/c3_scratch/judge_d9c/` 新增了：
  - 脚本：`probe4.py`、`run_probe4.sh`、`mutate4.py`、`run_heavy4.sh`、`cmp4.py`、`e_diff.sh`、`show4.sh`；
  - 结果：`reg_head4.log`、`mut4.log`、`junit_head4_{main,priv,all12}.xml`。

  临时工作树 `mut4` 已移除，移除前状态为空。
- 上一位 Judge 的 `judge_d9b/wt` 仍在 733217d，没有动。开发者的 `d9z_*` 只读过。
- 开发者工作树在 `v2/export-d9` 的 0022c81，状态干净。我没有改分支代码，没有提交、push，没有用 stash，没有碰 crontab、生产工作树、integration、个人目录和别人的进程，没有读真实日志。


---

## 复核（b88ea97）

被验提交：

| 提交 | 内容 | 提交时间（悉尼，11-20） |
|---|---|---|
| fd736bb | 预登记 28.10，纯文档 | 07:15:01 |
| 9115a26 | 28.10：包边界测试改白名单，只改测试 | 07:17:40 |
| f40e868 | 预登记 28.11，纯文档 | 12:40:29 |
| b88ea97 | 28.11：传递导入检查，只改测试 | 12:41:15 |

### V.1 结论：有条件通过

- **可以合入。**
  - 导出包没动，HEAD 的导出包在所有规则下 0 命中。
  - 回归 335、236、2066 全部通过，没有新增失败，没有消失的用例，和开发者的 junit 逐条一致。
  - 上一轮的 C01–C04 全部杀死。开发者的 R2、R4 我复现了，也杀死。
  - 28.11 能抓住包外传递导入 `urllib.request`。
- **条件。** 白名单还没有做到"未列即拒"，有两处缺口（W-1、W-2），我造的绕过都存活。S1 合并提交本来就要改白名单，建议在那之前或同时补上，并另写一条预登记。两处都只改测试，导出包不用动，测试大约加 15 行。如果主控决定不补，就在预登记里写明这个测试只防无意引入的依赖，W-1、W-2 交给代码审查。
- 共 5 条 P3。

| # | 级别 | 一句话 |
|---|---|---|
| W-1 | P3（条件） | `sys.`、`os.`、`subprocess.` 的属性检查只认字面名字。先赋值给别的变量（`o = os; o.system(...)`）、或放进列表里取（`[os][0].system`），就逃过检查，335 项全绿 |
| W-2 | P3（条件） | 已放行的 `yaml`、`pandas` 属性不受限：`yaml.unsafe_load("!!python/module:…")`、`pd.compat._optional.import_optional_dependency("…")` 都能导入任意模块，335 项全绿 |
| W-3 | P3 | 放行 `socket` 后，包外模块的顶层 `import http.client`（或 `ssl`、`asyncio`、`smtplib`）只会带入 `socket`、`_socket`，28.11、静态检查和旧的运行测试都看不到。开发者说"静态 28.5 兜"，但静态检查只看导出包自己的文件 |
| W-4 | P3 | 旧的运行测试还在用窄的前缀表，函数里懒导入的模块只有它能看到。建议改用 `_banned_module` 加放行表，大约 2 行 |
| W-5 | P3（流程） | S1 合并提交要往 `PKG_ALLOWED_IMPORTS` 加 6 项、往 `PKG_ALLOWED_BUILTINS` 加 7 项。这是放宽白名单，应当先写预登记、逐项写明来历，再交 Judge 看 |

### V.2 改动范围

- 0022c81 到 b88ea97：预登记 +16/−0（28.10）、+23/−0（28.11），测试 +151/−15、+49/−4。`quantmind/` 下没有任何改动，**导出包没动**。
- 两条预登记都早于各自的代码提交（分别早 2 分 39 秒、46 秒），只增不删，没有回改 28.9 及更早的原文。
- **测试没有放宽原有断言。** 删掉的行有三类：
  - `_exec_and_subprocess` 改用 `_is_git_rev_parse`；
  - `_banned_in` 的说明文字改写，导入规则抽成 `_banned_module`，行为不变；
  - 原来照收的 `subprocess.run(args=["git", "log"])` 挪进了反例表，这是收紧。
- 28.11 的提交时间在 12:40–12:41，开发者的回归 junit 在 14:17–14:20，都不在禁跑时段。

### V.3 白名单是不是真的"未列即拒"（`probe5.py` 加变异）

逐类检查：

| 类别 | 结论 |
|---|---|
| 导入（`import a.b` 记全名；`from a import b` 记 `a.b`；相对导入带点） | **是**。表外一律拒，`http.client`、`from . import core`（记作 `..core`）都拦住；`test_28_10_…` 要求用到的集合和表完全相等，表不会悄悄变宽 |
| 双下划线属性和名字 | **是**。属性只许 `__name__`，名字只许 `__file__`、`__name__`。`__globals__`、`__dict__`、`__subclasses__`、`__loader__`、`__builtins__` 都拦住 |
| 内建名字（只看读取） | **是**。`getattr`、`setattr`、`vars`、`globals`、`eval`、`exec`、`compile`、`__import__` 都不在表里 |
| `sys.`、`os.`、`os.path.`、`subprocess.` 的属性 | **不完全**。只有 `.` 左边就是字面的 `os`、`sys`、`subprocess` 时才检查。`import os as o` 拦住了，但下面这些都放过：赋值 `o = os`、`[os][0]`、默认参数 `def f(o=os)`、`s = subprocess; s.Popen(...)`、`s = sys; s.modules`。见 W-1 |
| 其他已放行模块的属性（`yaml`、`pandas`、`json`、`re`、`hashlib`、`time`……） | **不限**。其中 `yaml`、`pandas` 有导入任意模块的入口，见 W-2 |
| `subprocess` 的形状 | **是**。只许 `run(["git", "-C", <表达式>, "rev-parse", "--short", "HEAD"], 常量关键字参数)`。`-c alias`、`shell=True`、多出来的参数、`check_output`、`args=` 都拦住 |

**语义实测**：在子进程里，目标用已装的 `urllib3`，下面三种都真能把模块导入进来：
- `yaml.unsafe_load("!!python/module:urllib3")`；
- `pd.compat._optional.import_optional_dependency("urllib3")`；
- `pd.read_pickle(<一个协议 0 的 pickle 文件>)`。

### V.4 28.11 放行表的约束是否严密

- 只导入 pandas 的干净子进程，命中禁用规则的正好是 `_socket`、`socket`、`urllib`、`urllib.parse` 四个，和放行表相等。空进程本身就带 `urllib`、`urllib.parse`。
- 约束写的是"放行表 ⊆ pandas 子进程命中的集合"，所以现在想往放行表加任何别的禁用模块都会失败（R4 加 `requests`，被杀死）。这一条是严密的。
- 余量有两处：
  - 以后 pandas 升级如果顶层带入新的禁用模块，就能合法地加进放行表。预登记写明了每一项的来历，可以接受。
  - 放行表里的项不要求实际出现。导入导出包时 `socket` 就不出现，这也可以接受。
- 真正的问题在放行 `socket` 本身，见 W-3：`http`、`ssl`、`asyncio`、`smtplib`、`ftplib`、`xmlrpc.client`、`email` 都不在禁用规则里，而 `http.client` 加 `ssl` 只会带入 `socket`、`_socket`。

### V.5 回归

经 `heavy_run.sh` 限制在 4G，在临时工作树 `judge_d9c/mut5`（b88ea97）里跑，悉尼时间 11-20 17:53–18:00。对照组是我上一轮自己跑的 0022c81 结果（`junit_head4_*`）。

| 组 | 0022c81 | b88ea97 | 新增失败 | 消失的用例 | 新增用例 |
|---|---|---|---|---|---|
| 5 个文件 | 333 | **335** | 0 | 0 | `test_28_10_whitelists_are_exactly_what_the_package_uses`、`test_28_11_importing_the_whole_package_loads_no_banned_module` |
| 隐私子集 | 236 | **236** | 0 | 0 | — |
| 12 个文件 | 2064 | **2066** | 0 | 0 | 同上 |

开发者的 `d911_junit_*.xml` 和我的结果比过：用例集合相同，逐条结果相同。开发者自报的 335、236、2066 属实。

### V.6 变异

共 11 个，都在 `mut5`（b88ea97）里做：逐个修改，跑 5 个文件（335 项），再用 `git checkout` 还原。悉尼时间 18:00–18:44 跑完，结束时状态为空，工作树已移除。

| 变异 | 结果 |
|---|---|
| C01–C04（上一轮存活的 4 个，都写在函数里） | 全部杀死：`test_28_10_…` 和包边界测试 |
| R2 包外传递：`timing.py` 顶层导入 `quantmind.v2.holdings.store` | 杀死：`test_28_11_…`，另有 8 个别处的测试也失败 |
| R4 放行表多放一项 `requests` | 杀死：`test_28_11_…`（来历约束） |
| D05 包外传递：`timing.py` 顶层 `import urllib.request`（对照） | 杀死：`test_28_11_…` 和 `test_c12_c13_…` |
| D01 函数里 `o = os` 再 `o.system("python3 -c 'import urllib3'")` | **存活**（335 项全过），W-1 |
| D02 函数里 `yaml.unsafe_load("!!python/module:quantmind.v2.llm_keys")` | **存活**，W-2 |
| D03 函数里 `pd.compat._optional.import_optional_dependency("urllib3")` | **存活**，W-2 |
| D04 包外传递：`timing.py` 顶层 `import http.client` | **存活**，W-3 |

开发者的 16 个变异和 R1、R3、R5、R6 我没有逐个复现。R6 的同类写法（包外顶层导入 `urllib.request`）由 D05 覆盖。

### V.7 问题明细

**W-1 `sys.`、`os.`、`subprocess.` 的属性检查只认字面名字**（P3，条件）

- **现象。** `_usage` 只在 `Attribute.value` 是名字 `os`、`sys` 或 `subprocess` 时记属性。`PKG_NO_ALIAS` 只拦 `import os as x`，拦不住赋值、默认参数、放进容器再取。
- **建议。** 规定 `os`、`sys`、`subprocess` 这三个名字只许作为属性访问的左边出现，其他任何用法都判违规。我查过，导出包 6 个文件里这三个名字的非属性用法是 0 处，所以成本是测试加约 5 行，不误伤。
- **复现。** 在 `sources.py` 的 `import json` 下一行加：
  ```
  def _probe():
      import os
      o = os
      o.system("python3 -c 'import urllib3'")
  ```
  跑 5 个文件，335 项通过。

**W-2 已放行的 `yaml`、`pandas` 属性不受限**（P3，条件）

- **现象。**
  - `yaml.unsafe_load` 和 `yaml.load(..., Loader=yaml.UnsafeLoader)` 碰到 `!!python/module:`、`!!python/name:` 标签时会导入模块；
  - pandas 的 `compat._optional.import_optional_dependency` 本身就是动态导入；
  - `pd.read_pickle` 会经 pickle 导入模块。

  这几个名字都不在禁用规则里。
- **建议。** 照 `os.` 的做法，给 `yaml`、`pandas`（含 `import pandas as pd` 这种改名）设属性白名单，并纳入"刚好够用"的相等检查。导出包现在用到的是：`yaml.safe_load`；`pd.read_parquet`、`pd.Timestamp`。S1 合入会给 pandas 多加几项，正好在同一个合并提交里一起登记。
- **复现。** 在 `import json` 下一行加：
  ```
  def _probe():
      import yaml
      return yaml.unsafe_load("!!python/module:quantmind.v2.llm_keys")
  ```
  跑 5 个文件，335 项通过。把函数体换成 `import pandas as pd` 加 `return pd.compat._optional.import_optional_dependency("urllib3")`，结果相同。

**W-3 放行 `socket` 让包外的标准库联网模块整体放行**（P3）

- **现象。** 28.11 的规则是"模块名命中禁用规则"。`http.client`、`ssl`、`asyncio`、`smtplib` 都不命中，它们带入的 `socket`、`_socket` 又在放行表里。开发者在已知缺口里说"静态 28.5 兜"，这一点只对导出包自己的文件成立；28.11 要管的正是包外传递导入。
- **建议。** 只在 28.11 的传递检查里，另加一张"标准库联网模块"表：`http.client`、`ssl`、`asyncio`、`smtplib`、`ftplib`、`imaplib`、`poplib`、`xmlrpc`、`urllib.request`。同样套"放行表必须是只导入 pandas 的子进程命中项的子集"这条约束。我实测，只导入 pandas 的子进程，禁用命中只有前面那 4 项，所以这张表会拦住新的包外联网导入，不会误伤现在的导出包。
- **复现。** 在 `quantmind/v2/decision_ledger/timing.py` 的 `from __future__ import annotations` 下一行加 `import http.client  # noqa: F401`，跑 5 个文件，335 项通过。

**W-4 旧的运行测试前缀表太窄**（P3）

28.11 只看导入导出包时载入的模块。在函数里懒导入的模块，只有真正跑一次 `main(["run"])` 的 `test_subprocess_run_…` 能看到，而它的前缀表没有 `openai`、`anthropic`、`llm`、`assistant`、`socket` 等，开发者自己也列为已知缺口。建议把它的判断换成 `_banned_module(m) and m not in PKG_RUNTIME_ALLOWED`，大约 2 行。运行时会载入 pandas，`socket`、`_socket` 的放行理由正好适用。

**W-5 S1 合并提交放宽白名单要走预登记**（P3，流程）

白名单要求"刚好够用"，S1 合入时改表是必然的。但"由合并提交做"等于在合并里放宽包边界，预登记和 Judge 都不经手。建议：
- 先写一条预登记（例如 28.12），列出 6 个导入和 7 个内建名字，逐项写明来历；
- 合并后由 Judge 核对这 13 项里没有 `getattr`、`setattr`、`vars`、`globals`、`eval`、`exec`、`compile`、`__import__`、`importlib`、`pickle`、`yaml` 的不安全加载、`subprocess` 的新用法这一类。

我手上没有这 13 项的清单，本轮没有核对。

### V.8 现场和约束

- 悉尼时间 11-20 17:50 开始。17:50 前后 WSL 有两次连接超时（`Wsl/Service/0x8007274c`），重试后正常。轻量部分在 17:51–17:53 做：看 diff、跑探针。重测试经 `heavy_run.sh`（4G）在 17:53–18:44 跑完：回归在 17:53–18:00，变异在 18:00–18:44。没有碰 00:30–05:00 和 11:15–12:35 这两个时段。
- 我的目录 `~/c3_scratch/judge_d9c/` 新增了：
  - 脚本：`f_diff.sh`、`probe5.py`、`run_probe5.sh`、`mutate5.py`、`run_heavy5.sh`、`cmp5.py`、`show5.sh`；
  - 结果：`reg_head5.log`、`mut5.log`、`junit_head5_{main,priv,all12}.xml`。

  临时工作树 `mut5` 已移除，移除前状态为空。
- 上一位 Judge 的 `judge_d9b/wt` 仍在 733217d，没有动。开发者的 `d911_*` 只读过。
- 开发者工作树在 `v2/export-d9` 的 b88ea97，状态干净。我没有改分支代码，没有提交、push，没有用 stash，没有碰 crontab、生产工作树、integration、个人目录和别人的进程，没有读真实日志。


---

## 复核（d8ee7cf）

被验提交：

| 提交 | 内容 | 提交时间（悉尼，11-20） |
|---|---|---|
| 9deddcf | 预登记 28.12，纯文档，+43/−0 | 19:03:56 |
| d8ee7cf | 28.12，只改测试，+145/−20 | 19:04:27 |

### X.1 结论：有条件通过

- **W-1 到 W-4 都修好了。** 上一轮存活的 D01–D04 在 d8ee7cf 上全部杀死。回归 335、236、2066 与 b88ea97 逐条相同。导出包没动，可以合入。
- **条件。** 我新造的 4 个变异（F01–F04）都存活，其中 3 个是静态白名单的结构性缺口：
  - 类体里导入；
  - 用 `global` 声明的名字在别的函数里导入；
  - 经对象实例的帧属性拿到 `__import__`。

  另 1 个是 `ssl` 无条件放行。建议在 S1 合并之前或同时，用一条预登记补上。下面给了两种做法，导出包都不用改。
- **给主控的话。** 这已经是第五轮在"静态检查防故意绕过"上补洞。如果主控不打算让这个测试承担"防故意绕过"，最省事的是采用下面 X.6 的做法 B（属性名全局白名单），然后在预登记里写明"故意混淆交给代码审查"，就此收口。

| # | 级别 | 一句话 |
|---|---|---|
| X-1 | P3（条件） | 类体里 `import yaml`，再经类属性 `_K.yaml.unsafe_load(...)` 取用：名字绑定和属性白名单都看不到，335 项全绿 |
| X-2 | P3（条件） | 一个函数里 `global _y; import yaml as _y`，另一个函数里 `_y.unsafe_load(...)`：按作用域找绑定时找不到 `_y`，335 项全绿。`nonlocal` 同理 |
| X-3 | P3（条件） | 对象实例上的属性不受任何检查：`(x for x in ()).gi_frame.f_globals["__buil"+"tins__"]["__imp"+"ort__"](...)` 能导入任意模块，335 项全绿 |
| X-4 | P3 | `ssl`、`_ssl` 无条件放行：包外模块在顶层 `import ssl`，28.11 的整包导入测试看不到，尽管那时 pyarrow 根本没有载入 |

### X.2 改动范围

- b88ea97 到 d8ee7cf：预登记 +43/−0，测试 +145/−20。`quantmind/` 下没有任何改动，**导出包没动**。
- 预登记早于代码 31 秒，只增不删。
- **测试没有放宽。** 删掉的行都是被重写的部分：
  - `_usage` 的字段表；
  - `_outside_whitelist` 的收尾；
  - 28.11 的判断改成调用 `_runtime_bad`；
  - 旧的运行测试，前缀表原样移到 `PKG_RUN_PREFIXES`，再加上 28.11 的规则一起判。
- 原有断言都保留了，只增不减。新加的核对有：
  - 包外的 `from` 导入都不是模块；
  - 运行测试里 `__main__` 在表中、载入超过 300 个模块；
  - 依赖进程本身不带入联网、进程模块表里的其他项。

### X.3 四个问题的回答

**① `ssl` 放行的偏离可以接受，但应该改成有条件放行。**

- pyarrow 带入 `ssl` 是真的。来历进程改成"pandas 加 pyarrow.parquet"，并要求这个依赖进程本身不带入表里别的项，这两处都合理。
- 但现在是无条件放行。我核对过：导入整包时，pyarrow 和 pandas **都没有载入**，一共 153 个模块。所以整包导入这一步本来不该出现 `ssl`，现在它出现了也不报（F04 存活）。
- "要求 `ssl` 只能经 pyarrow 带入"从 `sys.modules` 里证明不了，因为看不出是谁导入的。可行的替代是有条件放行：
  - `pyarrow` 已经载入时，才放行 `ssl`、`_ssl`；
  - `pandas` 已经载入时，才放行 `socket`、`_socket`。
- 这样改，`_runtime_bad` 大约改 2 行。效果是整包导入的检查对 `socket`、`ssl` 变严，运行测试那边两者都已载入，照常放行。

**② W-1 的作用域判断。** 逐项试过：

| 写法 | 结果 |
|---|---|
| lambda 默认参数 `lambda o=os: …` | 拦住 |
| 推导式 `[m for m in (yaml,)]` | 拦住 |
| `getattr(yaml, …)` | 拦住，两条规则都命中 |
| `global`、`nonlocal` | **放过**，X-2 |
| 类体里导入、经类属性取 | **放过**，X-1 |

导出包 6 个文件里：类体导入 0 处，`global`/`nonlocal` 0 处。

**③ W-2 只查第一个属性，前提成立，但不够。** 我把 `PKG_ALLOWED_ATTRS` 里每一项都实际取了一遍，**没有一项是模块**。所以 `pd.io.parsers…`、`yaml.loader.UnsafeLoader` 这类深层访问，第一个属性就不在表里，会被拦下。

从允许的第一个属性再往下走，经过的是函数、类、常量。双下划线属性已经禁了，但非双下划线的对象属性完全不查，帧属性（`gi_frame`、`f_globals`、`tb_frame`……）就能拿到 `__builtins__`，这是 X-3。

建议在相等检查里加一条断言：表里每个第一个属性取到的都不是模块。这样以后也不会有人把 `pandas.io` 一类加进表里。

**④ 新绕过。** 我造了 F01–F04，全部存活，见 X.5。

### X.4 回归

经 `heavy_run.sh` 限制在 4G，在临时工作树 `judge_d9c/mut6`（d8ee7cf）里跑，悉尼时间 23:30 到 23:47（排队后）。

| 组 | b88ea97 | d8ee7cf | 新增失败 | 消失的用例 | 结果不同 |
|---|---|---|---|---|---|
| 5 个文件 | 335 | **335** | 0 | 0 | 0 |
| 隐私子集 | 236 | **236** | 0 | 0 | 0 |
| 12 个文件 | 2066 | **2066** | 0 | 0 | 0 |

开发者自报的 335、236、2066 属实。这一轮我没有拿到开发者的 junit 文件名，所以没有和他的结果逐条对比，对照组用的是我自己跑的 b88ea97 结果。

### X.5 变异

共 8 个，都在 `mut6`（d8ee7cf）里做：逐个修改，跑 5 个文件（335 项），再用 `git checkout` 还原。悉尼时间 23:09 到 23:30 跑完，结束时状态为空，工作树已移除。

| 变异 | 结果 |
|---|---|
| D01 函数里 `o = os` 再 `o.system(...)` | 杀死：`test_28_10_…` 和包边界测试 |
| D02 函数里 `yaml.unsafe_load("!!python/module:quantmind.v2.llm_keys")` | 杀死，同上 |
| D03 函数里 `pd.compat._optional.import_optional_dependency("urllib3")` | 杀死，同上 |
| D04 包外传递：`timing.py` 顶层 `import http.client` | 杀死：`test_28_11_…` 和运行测试 |
| F01 `class _K:` 里 `import yaml`；函数里 `_K.yaml.unsafe_load("!!python/module:quantmind.v2.llm_keys")` | **存活**（335 项全过），X-1 |
| F02 `_a()` 里 `global _y; import yaml as _y`；`_probe()` 里 `_y.unsafe_load(...)` | **存活**，X-2 |
| F03 函数里 `(x for x in ()).gi_frame.f_globals["__buil" + "tins__"]["__imp" + "ort__"]("quantmind.agents.llm_client")` | **存活**，X-3 |
| F04 包外传递：`timing.py` 顶层 `import ssl` | **存活**，X-4 |

**语义实测**：F01、F02、F03 的写法放进临时模块，在子进程里调用，都真能把 `urllib3` 导入进来。

开发者自报的 34 个变异，我只复现了其中的 D01–D04。

### X.6 建议改法（只改测试，另写一条预登记）

**做法 A，最小补丁。** 下面这些在导出包里现在都是 0 处，不会误伤，测试大约加 10 行：
1. 不许 `global`、`nonlocal`，对应 X-2；
2. 不许在类体里写导入，对应 X-1；
3. 不许出现以 `f_`、`tb_`、`gi_`、`cr_`、`ag_`、`co_` 开头的属性名，对应 X-3；
4. 相等检查里加一条：`PKG_ALLOWED_ATTRS` 的第一个属性都不是模块；
5. `ssl`、`_ssl` 只在 `pyarrow` 已载入时放行，`socket`、`_socket` 只在 `pandas` 已载入时放行，对应 X-4。

做法 A 仍然是禁用表的思路，以后可能还有别的对象属性入口。

**做法 B，彻底收口。** 把导出包里出现过的**所有属性名**（不论左边是什么）收成一张全局白名单，同样要求刚好够用、完全相等。这样 `unsafe_load`、`gi_frame`、`f_globals`、`compat`、`read_pickle` 只要现在没用过，就一律被拦，X-1、X-2、X-3 一起解决。代价是每次功能改动只要用了新的属性名，就得改表。X-4 照做法 A 第 5 条另补。

### X.7 现场和约束

- 悉尼时间 11-20 23:08 开始。轻量部分（看 diff、跑 `probe6.py`）在 23:08–23:10 做。重测试经 `heavy_run.sh`（4G）在 23:09–23:47 跑完：变异在 23:09–23:30，回归在 23:30–23:47，00:30 前结束。脚本里设了 00:25 之后不再开新变异。
- 我的目录 `~/c3_scratch/judge_d9c/` 新增了：
  - 脚本：`g_diff.sh`、`probe6.py`、`run_probe6.sh`、`mutate6.py`、`run_heavy6.sh`、`cmp6.py`、`show6.sh`；
  - 结果：`mut6.log`、`reg_head6.log`、`junit_head6_{main,priv,all12}.xml`。

  临时工作树 `mut6` 已移除，移除前状态为空。
- 上一位 Judge 的 `judge_d9b/wt` 仍在 733217d，没有动。
- 开发者工作树在 `v2/export-d9` 的 d8ee7cf，状态干净。我没有改分支代码，没有提交、push，没有用 stash，没有碰 crontab、生产工作树、integration、个人目录和别人的进程，没有读真实日志。


---

## 复核（dfd670d，收口轮）

被验提交：

| 提交 | 内容 | 提交时间（悉尼） |
|---|---|---|
| bda4ca6 | 预登记 28.13，纯文档，+30/−0 | 11-20 23:58:57 |
| dfd670d | 28.13，只改测试，+70/−9 | 11-20 23:59:28 |

### Y.1 结论：通过

- X-1 到 X-4 都修好了，上一轮存活的 F01–F04 全部杀死。导出包没动。回归 335、236、2066 和 d8ee7cf 逐条相同，也和开发者的 d913 junit 逐条一致。
- 我新造了 3 个变异，结果如下：
  - **K01 存活**：用 `match` 语句的类模式取属性，能绕过全局属性名白名单。
  - **K02、K03 被杀死**：先在包外导入 pandas 或 pyarrow 再导入 socket 或 ssl，包边界测试没有抓住，杀死它们的是别的测试（内存、真实进程、持仓存储）。

  这两类都是故意混淆。按 28.13 第 5 条记为**已知边界**，不再挡合入。
- 剩余 2 条 P3 和 1 条备注，见 Y.6。K01 那一条改起来只要 1 行，建议顺手补上，但不作为条件。

### Y.2 改动范围

- d8ee7cf 到 dfd670d：预登记 +30/−0，测试 +70/−9。`quantmind/` 下没有任何改动，**导出包没动**。
- 预登记早于代码 31 秒，只增不删，第 5 条写明了本测试的范围。
- 开发者的重测试在 11-21 05:05 和 05:32–05:37 跑，都在 05:00 之后。

### Y.3 四个问题的回答

**① 28.5 那三条照收样例的改写没有放宽原意。**

- 原来的断言是 `_banned_in(...) == []`，要验证的是禁用规则那一层不误伤 `fullmatch`、`compile_flags`、`llm_quota`。
- 现在的断言是：除 `not_allowed_attr_names` 以外的命中必须为空，而且被这张表拦下的名字只能是 `fullmatch`（第一处要求恰好等于它）或 `compile_flags`（其余用"不多于"）。
- 所以禁用规则那一层"0 命中"的要求原样保留。这两个名字现在会被全局属性名表拦下，这是 28.13 的白名单政策本身，不是放宽。

**② 属性名表能不能绕过。** 逐项实测：

| 写法 | 结果 |
|---|---|
| `getattr(g, "gi_" + "frame")` | 拦住：`getattr` 不在内建名字白名单里，**确认已禁** |
| `operator.attrgetter(...)`、`from operator import attrgetter` | 拦住：导入白名单 |
| `g.__dict__["gi_" + "frame"]` | 拦住：双下划线属性、全局属性名表 |
| `vars(g)[...]` | 拦住 |
| f-string `f"{g.gi_frame}"` | 拦住：f-string 里的表达式也会解析成属性节点 |
| `"{0.gi_frame}".format(g)` | 拦住：`format` 不在全局属性名表里 |
| `match g:` 加 `case object(gi_frame=f):` | **放过**，K01 |

类模式里的关键字在运行时会去取对象的属性，但语法树里它们是 `MatchClass.kwd_attrs`，不是属性节点，所以属性名表看不到。我把 K01 放进临时模块里调用，确实能把 `urllib3` 导入进来。导出包 6 个文件里 `match` 语句 0 处。

**③ "已载入"的条件可以伪造，在本测试范围内可以接受。**

- 把 `_runtime_bad` 单独拿出来试：
  - 整包导入的模块表里只加 `socket` → 拦住；
  - 加 `pandas` 和 `socket` → 放过；
  - 加 `pandas`、`socket`、`ssl`，但没有 pyarrow → `ssl` 仍然拦住；
  - 连 pyarrow 一起加，再带上 `http.client` → `http` 仍然拦住。
- 也就是说，伪造条件最多能让 `socket`、`ssl` 本身放行，`http`、`urllib.request` 这些联网模块表里的项照样拦住。
- 而且真要伪造，就得让包外模块在顶层导入 pandas 和 pyarrow。K02、K03 这样做之后，5 个文件里有 7 项别的测试失败（`test_bl5_memory_…` 五个参数组合、`test_c12_c13_…`、`test_only_the_task_touches_the_holdings_store`），因为内存和导入行为都变了，很难不被发现。
- 按第 5 条记为已知边界即可。

**④ 新变异：** K01 存活，K02、K03 被别的测试杀死，见 Y.5。

### Y.4 回归

经 `heavy_run.sh` 限制在 4G，在临时工作树 `judge_d9c/mut7`（dfd670d）里跑，悉尼时间 11-21 05:40 起排队，06:15 结束。

| 组 | d8ee7cf | dfd670d | 新增失败 | 消失的用例 |
|---|---|---|---|---|
| 5 个文件 | 335 | **335** | 0 | 0 |
| 隐私子集 | 236 | **236** | 0 | 0 |
| 12 个文件 | 2066 | **2066** | 0 | 0 |

开发者的 `d913_junit_*.xml` 和我的结果比过：用例集合相同，逐条结果相同。开发者自报的 335、236、2066 属实。

### Y.5 变异

共 7 个，都在 `mut7`（dfd670d）里做：逐个修改，跑 5 个文件，再用 `git checkout` 还原。

第一次排队时，共享的重任务锁被别的任务占着，等了 1 小时超时，变异没有跑。08:12 重新排队，08:12–08:29 跑完。结束时状态为空，工作树已移除。

| 变异 | 结果 |
|---|---|
| F01 类体里 `import yaml`，经 `_K.yaml.unsafe_load` 调用 | 杀死：`test_28_10_…` 和包边界测试 |
| F02 一个函数里 `global _y` 加 `import yaml as _y`，另一个函数里 `_y.unsafe_load` | 杀死，同上 |
| F03 `gi_frame.f_globals` 取 `__import__` | 杀死，同上 |
| F04 包外 `timing.py` 顶层 `import ssl` | 杀死：`test_28_11_…`（有条件放行生效） |
| K01 函数里两次 `match`，用 `case object(gi_frame=f)`、`case object(f_globals=gl)` 取到 `__import__` | **存活**（335 项全过），Y-1 |
| K02 包外 `timing.py` 顶层先 `import pandas` 再 `import socket` | 杀死，但包边界测试没有抓住，抓住的是上面那 7 项别的测试，Y-2 |
| K03 包外 `timing.py` 顶层 `import pandas`、`import pyarrow.parquet`，再 `import ssl` | 同 K02 |

开发者自报的 43 个变异我没有逐个复现，这一轮复现的是 F01–F04。

### Y.6 剩余问题

**Y-1 `match` 的类模式能绕过全局属性名白名单**（P3，按第 5 条记为已知边界）

- **建议**（可选）：二选一，导出包现在 `match` 都是 0 处，不会误伤。
  - 在 `_usage` 里把每个 `MatchClass` 的 `kwd_attrs` 也并进 `attr_names`，1 行；
  - 或者直接不许用 `match` 语句。
- **复现。** 在 `sources.py` 的 `import json` 下一行加：
  ```
  def _probe():
      g = (x for x in ())
      match g:
          case object(gi_frame=f):
              pass
      match f:
          case object(f_globals=gl):
              pass
      return gl["__buil" + "tins__"]["__imp" + "ort__"]("quantmind.agents.llm_client")
  ```
  跑 5 个文件，335 项通过。

**Y-2 有条件放行的"已载入"可以伪造**（P3，已知边界）

- 包外模块在顶层先导入 pandas（或者再加 pyarrow），`socket`（或 `ssl`）就会被放行。联网模块表里的其他项不受影响，见 Y.3 ③。
- 这种改动会让内存测试和真实进程测试失败，实际很难悄悄混进来。不建议再补。

**备注（不单列）**：`GIT_REV_PARSE =("git", …)` 在等号后面丢了一个空格，纯格式问题，下次顺手改。

### Y.7 现场和约束

- 悉尼时间 11-21 05:39 开始。轻量部分（看 diff、跑 `probe7.py`）在 05:39–05:40 做。重测试都经 `heavy_run.sh`（4G）：回归在 05:40 起排队、06:15 结束；变异第一次等锁超时，08:12–08:29 补跑。没有碰 00:30–05:00 和 11:15–12:35 这两个时段。
- 我的目录 `~/c3_scratch/judge_d9c/` 新增了：
  - 脚本：`h_diff.sh`、`probe7.py`、`run_probe7.sh`、`mutate7.py`、`run_heavy7.sh`、`run_heavy7b.sh`、`cmp7.py`、`show7.sh`；
  - 结果：`reg_head7.log`、`mut7.log`、`junit_head7_{main,priv,all12}.xml`。

  临时工作树 `mut7` 已移除，移除前状态为空。
- 上一位 Judge 的 `judge_d9b/wt` 仍在 733217d，没有动。开发者的 `d913_*` 只读过。
- 开发者工作树在 `v2/export-d9` 的 dfd670d，状态干净。我没有改分支代码，没有提交、push，没有用 stash，没有碰 crontab、生产工作树、integration、个人目录和别人的进程（等锁期间占着锁的是 `qm-u16-t054ext`，我没有动它），没有读真实日志。

## 复核（072bb47）

被验提交：

| 提交 | 内容 | 提交时间（悉尼） |
|---|---|---|
| bf01477 | 事后变更 28.14，纯文档，+14/−0 | 11-21 08:30:50 |
| 072bb47 | 28.14，只改测试，+7/−2 | 11-21 08:31:22 |

复核时间：悉尼 12-05 23:47 至 12-06 00:16。全部 pytest 都经 `heavy_run.sh`（4G）跑，并在 00:30 之前跑完：编排脚本只允许在 00:15 之前开始新的一步，而且拿到锁之后还要再查一次时间。没有用 GPU。

### Z.1 结论：通过

- Y-1 修好了：
  - `MatchClass.kwd_attrs` 已经并进 `attr_names`；
  - K01 和 K04 在 072bb47 上都被杀死，在 dfd670d 上都存活（对照组）。
- Y-2 已按 28.13 第 5 条登记为已知边界。
- `GIT_REV_PARSE = (` 的空格已经补上。
- 回归和 dfd670d 逐条比，三组结果完全相同：5 个文件 335 项、隐私子集 236 项、12 个文件 2066 项，都是 0 消失、0 新增、0 状态变化。
- 导出包 `quantmind/` 没有改动。
- 只有一条可选的 P3（Z-1），不挡合入，**可以合入**。

### Z.2 问题清单

| # | 级别 | 内容 |
|---|---|---|
| Z-1 | P3，可选 | 072bb47 新加的两条样本都是**必须被拦**的，也就是提交说明里的“keep-out samples”。测试里没有“`match` 的正常写法不该被拦”这一类反向样本，例如 `case object(stem=s)`（`stem` 在白名单里）。我用探针验证过，当前不会误伤，见 Z.3 第 4 项。补一条反向样本，可以防止以后有人把 `MatchClass` 整个禁掉，或者误把 kwd 当成非白名单处理。 |
| 说明 | — | 派单里的第 4 项写的是“两个不该被拦的样本确实不被拦”，和实际提交对不上：提交里的两条是该拦的样本。所以我两边都做了。① 提交里的两条，在 072bb47 上确实被拦，在 dfd670d 上会放过，说明这两条样本是有效的。② 另外自造了 4 条不该被拦的样本，确实都不被拦。 |

### Z.3 逐项核实（证据）

| # | 核对项 | 结果 | 证据 |
|---|---|---|---|
| 1 | 28.14 早于代码，文档只追加 | ✓ | 提交链是 dfd670d → bf01477 → 072bb47，文档比代码早 32 秒。`git diff --numstat dfd670d bf01477` 只有 `D1_decision_ledger.md` +14/−0，删除行 0。28.5 到 28.13 原文都没有改 |
| 2 | `kwd_attrs` 已并进属性名集合 | ✓ | `_usage` 第 937–938 行：`elif isinstance(n, ast.MatchClass): u["attr_names"] \|= set(n.kwd_attrs)`。`git diff --stat dfd670d 072bb47 -- quantmind` 为空。导出包里 `match` 语句 0 处，所以表不用改 |
| 3 | K01、K04 变红，对照存活 | ✓ | 见 Z.4。28.14 第 4 条定义了 K04（`case object(unsafe_load=f)`），也照做了 |
| 4 | 不该被拦的样本不被拦 | ✓ | 探针 `jrc_probe_b.py`，不跑 pytest，直接从测试文件里取出 `_banned_in` 来判定。在 072bb47 上，4 条都放过：`case object(stem=s)`、只有字面量和通配的 `match`、`case str()`、普通的 `p.stem`。提交里新加的两条该拦样本：在 072bb47 上被拦（`not_allowed_attr_names: gi_frame` / `unsafe_load`），在 dfd670d 上放过 |
| 5 | `GIT_REV_PARSE =` 的空格 | ✓ | 072bb47 第 860 行是 `GIT_REV_PARSE = ("git", …`，dfd670d 是 `=(` |
| 6 | Y-2 已登记为已知边界 | ✓ | 28.14 第 2 条：Y-2 记为已知边界，不修，归 28.13 第 5 条，并写明 K02、K03 会被别的测试杀死 |
| 7 | 回归 0 消失 | ✓ | 见 Z.5 |

**顺手查了 `match` 的另一条路（K05，不是问题）。**

- 写法：用位置子模式，经 `__match_args__` 取属性，再用元类 `__instancecheck__` 让类型检查永远成立。也就是 `class _A(metaclass=_M): __match_args__ = ("gi_" + "frame",)`，再写 `case _A(f)`。
- 语义上可行：放进临时模块里调用，确实能导入 `urllib3`。
- 但是 072bb47 和 dfd670d 都会拦下它，命中的是 `not_allowed_dunder_names: __match_args__`。不写元类、只写 `__match_args__` 的变体也一样被拦。
- 所以这条路已经被双下划线名字的规则封住，不需要再补。

### Z.4 变异表

做法：在临时工作树里改 `quantmind/v2/mobile_export/sources.py`，在 `import json` 后面插入代码，然后跑上一轮那 5 个文件（`-m "not integration"`），再用 `git checkout` 还原。脚本是 `~/c3_scratch/jrc_mut_b.py`，两边跑完后工作树状态都是空的。

| 变异 | dfd670d（对照） | 072bb47 |
|---|---|---|
| K01（上一轮的复现）：函数里两次 `match`，`case object(gi_frame=f)` / `case object(f_globals=gl)` 取到 `__import__` | **存活**，335 passed | **杀死**：`test_28_10_whitelists_are_exactly_what_the_package_uses`、`test_package_does_not_import_holdings_or_the_api`，2 failed / 333 passed |
| K04（28.14 定义）：函数里一个 `case object(unsafe_load=f)` | **存活**，335 passed | **杀死**：同上两项，2 failed / 333 passed |
| K05（探针，只判 `_banned_in`）：`__match_args__` 加元类 | 拦住 | 拦住 |

### Z.5 回归

在临时工作树 `jrc_wt_b_new`（072bb47）里跑，用的命令和 `judge_d9c/reg.sh` 相同；00:04–00:10 跑完。基线是上一轮 dfd670d 的 `judge_d9c/junit_head7_*.xml`，用 `jrc_cmp.py` 逐条比较。

| 组 | dfd670d | 072bb47 | 消失 | 新增 | 状态变化 |
|---|---|---|---|---|---|
| 5 个文件 | 335 | **335 passed** | 0 | 0 | 0 |
| 隐私子集 | 236 | **236 passed** | 0 | 0 | 0 |
| 12 个文件 | 2066 | **2066 passed** | 0 | 0 | 0 |

新加的两条样本都在原来那条测试（`test_package_does_not_import_holdings_or_the_api`）的样本列表里，所以用例数不变。

### Z.6 清理

- 临时工作树已移除，移除前状态都为空：
  - `~/c3_scratch/jrc_wt_b_new`（072bb47）
  - `~/c3_scratch/jrc_wt_b_ctl`（dfd670d）
- 探针在 `tempfile.mkdtemp()` 里建的临时模块已删除。
- `/dev/shm`、`/tmp` 下没有 jrc 残留。
- 开发工作树 `qmv2-export-be` 仍在 `v2/export-d9` 的 072bb47，状态干净。上一轮的 `judge_d9c/`、`judge_d9b/wt` 都没有动。
- 脚本：`~/c3_scratch/jrc_b0.sh`、`jrc_b1.sh`、`jrc_b2.sh`、`jrc_probe_b.py`、`jrc_mut_b.py`、`jrc_reg_b.sh`、`jrc_heavy.sh`、`jrc_step.sh`、`jrc_cmp.py`。
- 结果在 `~/c3_scratch/jrc_out/`：`b_mut_ctl.log`、`b_mut_new.log`、`b_reg.log`、`junit_b_new_{main,priv,all12}.xml`、`heavy.log`。
- 没有 commit、push、stash，没有碰 crontab、服务、个人目录、U16、holdout8、ledger 和密钥。
