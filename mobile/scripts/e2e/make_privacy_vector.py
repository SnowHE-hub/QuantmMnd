"""生成隐私闸的对照样例：每条文字，后端 decision_ledger/privacy.py 的总检查（amount_hit）判不判它是金额；
另有一组对象样例，后端 find_violation 判不判它违规（标识符按位置和形状豁免）。

客户端的 src/contract/privacy.ts 照抄后端；tests/privacy_gate.test.ts 逐条比对，要求两边判定完全相同。

样例从后端副本里取，不手抄：
  1. 对照表 docs/v2/privacy_gate.md 第 2 节到第 3.2 节里所有用反引号括起来的写法；其中第 3 节主表每一行的"例子（拦）"
     和"不拦（反例）"两栏另外打上标签（文档写的预期也要和两边的判定一致）；
  2. 后端测试 tests/v2/test_decision_ledger.py 里所有模块级的字符串列表（B7_MUST_BLOCK、B8_MUST_PASS、B9_UNIT_BLOCK、
     JUDGE_B10_LONG 等），用 ast 读出字面量，不导入测试模块；
  3. 客户端补充的边界写法（下面的 EXTRA）。

用法（代码取自 git archive 导出的后端副本，不碰任何工作树）：
  python make_privacy_vector.py <后端副本目录> <提交号> <输出 json>
"""
import ast
import json
import re
import sys

src, commit, out = sys.argv[1], sys.argv[2], sys.argv[3]
sys.dont_write_bytecode = True
sys.path.insert(0, src)
from quantmind.v2.decision_ledger import privacy as pv  # noqa: E402

cases = []
seen = set()


def add(text, tag):
    if not isinstance(text, str) or text in seen:
        return
    seen.add(text)
    cases.append({"text": text, "hit": bool(pv.amount_hit(text)), "tag": tag})


# ---- 1. 对照表
doc = open(f"{src}/docs/v2/privacy_gate.md", encoding="utf-8").read()
part = doc[doc.index("## 2."):doc.index("## 4.")]
SPAN = re.compile(r"`([^`]+)`")
in_main = False
for line in part.split("\n"):
    if line.startswith("| # | 写法"):
        in_main = True
        continue
    if in_main and not line.startswith("|"):
        in_main = False
    if in_main and line.startswith("| ") and not line.startswith("|---"):
        cols = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cols) >= 5:
            row = cols[0]
            for t in SPAN.findall(cols[2]):
                add(t, f"对照表第 {row} 条·例子")
            for t in SPAN.findall(cols[3]):
                add(t, f"对照表第 {row} 条·反例")
for t in SPAN.findall(part):
    add(t, "对照表")

# ---- 2. 后端测试里的字符串列表（只读字面量）
tree = ast.parse(open(f"{src}/tests/v2/test_decision_ledger.py", encoding="utf-8").read())
for node in tree.body:
    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
        try:
            v = ast.literal_eval(node.value)
        except (ValueError, SyntaxError):
            continue
        if isinstance(v, (list, tuple)) and v and all(isinstance(x, str) for x in v):
            for x in v:
                add(x, f"后端测试·{node.targets[0].id}")

# ---- 3. 客户端补充
EXTRA = [
    "853,492", "5000元", "3万股", "¥12.5", "1e6", "aum 30m", "200股", "十万元", "3.5w", "RMB 100",
    "浦发银行", "持有 31 天", "46.2%", "hr-1", "hr-2", "2026-11-06", "坚定持有", "600000.SH", "股东大会", "手续费",
    "50W", "3K", "2M", "rmb 5000", "Rmb 100", "AUM 30m", "Usd 20", "10 Shares", "1E6",
    "示例甲８５３４９２元", "１０００股", "ＲＭＢ5000", "ＲＭＢ５０００", "85​万", "₹85349", "5000港币", "€500", "EUR 500", "JPY 5000",
    "5 thousand", "85萬", "1.2e5", "853 492", "853.492.000", "浮盈12.5%", "八十五万", "853492 RMB",
    "万科Ａ", "三六零", "七一二", "〔已隐去〕股份", "ＴＣＬ科技", "两面针", "示例甲", "示例乙", "止损卖出", "分批止盈",
    "站长持仓的一次性任务（比例版，字段白名单 hr-2）", "旁路事件的开关没有打开：这一版没有事件，这些行不能记录", "现在没有持仓",
    "持仓比例版还没有生成：任务没有跑成，或电脑重启后还没有重新生成", "2026-11-26T03:31:40+08:00",
    "R1_atr_stop", "R2_ma_break", "R3b_tp_ladder",
    "902345.SH", "912345.SH", "922345.BJ", "902345.SZ",  # .SH 的合法开头 90（不是号段）、.BJ 的 92；和不该豁免的对照
    "312345.5.SZ", "652345.5.SH", "472345.5.BJ", "312345.SZ", "652345.SH", "472345.BJ",  # 带小数的 6 位数不按交易所后缀豁免
    "853" + chr(0x20DE) + "492", "市值853" + chr(0x0488) + "492", "853" + chr(0x20DF) + "492元", "8" + chr(0x20DD) + "53492",  # 包围记号 Me：不跟在数字后面、键帽规则管不到的那种
    "12345", "123456", "1234567", "99999", "9999", "68812", "600000", "888888", "850000", "20261332", "19991231", "2026110612",
    "001234567", "12345.67", "x12345", "12345x", "_12345", "a-12345", "中-12345", "12345 %", "12345 ％", ":12345", ".12345",
    "1.5e4", "1e19", "1e20", "2e3", "5E+19", "abc1e5", "1e5x", "v1.2.3.4", "12.345.678", "1.23.456",
    "EUR", "eur5", "5eur", "XEUR 5", "EUR5X", "€", "5€", "₩", "฿100", "100฿",
    "港币", "港币100", "一百港元", "日元", "萬", "5萬", "億元", "千", "5千", "5百分", "三百", "5 mn", "5mnx", "bn", "5bn",
    "​", "é", "８e５", "١٢٣٤٥٦٧", "٨٥٣٤٩٢元", "۱۰۰۰股", "८५३४९२",
    "٦٠٠٥١٩", "٢٠٢٦١١٠٦", "٠٠٧٠٠", "890000", "860000", "430000", "920000", "000100", "004000", "302000", "602000", "604000", "690000",
    # 这一轮（3fce5a1）：号段、交易所后缀、单位词、资金词窗口、冒号和连字符、英文资金词、圈号和键帽、填充字符、非 BMP 字符
    "302132", "399006", "159915", "510300", "518880", "519000", "560050", "563000", "564000", "588000", "589000", "587000", "200002", "900901", "932000", "940000",
    "302132.SZ", "399006.SZ", "510300.SH", "900901.SH", "920001.BJ", "932000.CSI", "853492.SZ", "123456.SH", "999999.SH", "853492.sz", "8534921.SZ",
    "853492.5.SZ", "853492.SZA", "853492.BJ", "600000.SH", "912345.BJ", "572345.CSI", "430047.BJ", "830000.BJ", "000300.SH", "000300.CSI",
    "市值 302132", "市值:600000", "余额：510300", "cash 302132", "NAV:399006", "市值 302132.sz", "持仓 600519 贵州茅台", "仓位 300750", "position 600519",
    "持仓 600519.SH 贵州茅台", "市值 932000", "关注 302132 的走势", "创业板指 399006", "中航成飞(302132)",
    "共 12345 条", "共 12345 条记录", "12345 份", "12345张", "12345 bpsx", "€12345 点", "持有 12345 天", "853492 天后到期", "853492 天后元", "853492 个后",
    "12345 个交易日内", "市值 853492 点", "资金，853492 点", "资金。853492 点", "市值靠前；共 12345 条", "市值靠前。共 12345 条", "价值股 12345 只",
    "资金面宽松深成指报 11523.45 点", "北向资金持续流入，恒指 25123 点", "市值，深证成指 853492 点", "市值深证成指 853492 点", "账户市值 12345 只股票",
    "账户余额充足，全市场 12345 只股票", "资金" + "一" * 13 + "853492 点", "资金" + "一" * 17 + "853492 点", "资金" + "一" * 18 + "853492 点", "资金" + "一" * 25 + "853492 点",
    "mv:853492", "bal:853492", "CashBal:853492", "holding:853492", "holdings:302132", "holding:300131.SZ:2026-11-13", "global:12345", "mvp:12345",
    "id:853492", "Ａ:853492", "1:853492", "localhost:12345", "run:12345", "cash-853492", "totalCash:853492", "total_cash:853492", "PnL:853492", "NAV2:853492",
    "navigation:12345", "position_id:12345", "valueRank:12345", "assetsV2:12345",
    "①②③④⑤", "⑧⑤③④⑨②", "1️⃣2️⃣3️⃣4️⃣5️⃣", "85⃝3492", "8⃣5349", "8ㅤ5349ㅤ元", "85⠀3492",
    "765円", "765 yen", "765 dollars", "3 lakh", "2 crores", "7.6MM", "7.6mm", "5mm", "MMM", "Rs. 5000", "rs 500", "RSI 70", "5 grand", "grand total",
    "半億", "大半年", "5x10^5", "5×10^5", "5*10**5", "5x10^3", "10^5 次", "MA5×10", "1'234'567", "1_234_567", "5'000", "x_123_456", "$20", "20$", "20¥",
    "\U0001F600" + "12345", "12345" + "\U0001F600" + "元", "资金" + "\U0001F600" * 17 + "853492 点", "资金" + "\U0001F600" * 19 + "853492 点",
]
for t in EXTRA:
    add(t, "客户端补充")

# ---- 对象样例：find_violation（标识符按位置和形状豁免）
D64 = "1" * 63 + "a"
objs = []
for path_keys, val in [
    (["hash"], D64), (["hash"], "1" * 64), (["prev_hash"], D64), (["digest"], D64), (["old_sha256"], D64), (["new_sha256"], D64),
    (["source", "sha256"], D64), (["code_version"], "3127911"), (["code_version"], "1234567890123"), (["ref"], "1234567890123456"),
    (["ref"], "12345678901234567"), (["view_ref", "ref"], "1234567890123456"), (["batch", "id"], "1" * 32), (["batch_id"], "1" * 32),
    (["batch_id"], "1" * 31), (["data", "view_ref", "ref"], "1234567890123456"), (["data", "freeze_hash"], D64), (["data", "head"], D64),
    (["content_key"], D64), (["git_head"], "3127911"), (["data", "digest"], D64), (["other", "hash"], D64),
]:
    o = val
    for k in reversed(path_keys):
        o = {k: o}
    objs.append(o)
objs += [
    {"items": [{"rationale_sha256": D64}]}, {"data": {"cards": [{"view_ref": {"ref": "1234567890123456"}}]}},
    {"data": {"on_lists": [{"view_ref": {"ref": "1234567890123456"}}]}}, {"data": {"days": [{"items": [{"hash": "1234567890"}]}]}},
    {"data": {"days": [{"items": [{"hash": "12345678901"}]}]}}, [{"hash": D64}], [{"ref": "1234567890123456"}],
    {"market_value": 1}, {"Cash": 1}, {"市值853492": 1}, {"x": "市值853492"}, {"x": ["ok", "600000.SH 浦发银行"]},
]
objects = [{"obj": o, "violation": pv.find_violation(o) is not None} for o in objs]

with open(out, "w", encoding="utf-8") as f:
    json.dump({"source": f"integration {commit} quantmind/v2/decision_ledger/privacy.py amount_hit / find_violation", "cases": cases, "objects": objects},
              f, ensure_ascii=True, indent=1)
    f.write("\n")
print(len(cases), "cases,", sum(c["hit"] for c in cases), "hit;", len(objects), "objects,", sum(o["violation"] for o in objects), "violations")
