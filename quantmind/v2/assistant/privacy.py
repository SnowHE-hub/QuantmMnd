"""quantmind.v2.assistant.privacy — 发给外部模型之前的本机隐私检查.

问题文本会原样进入发给 DeepSeek 的消息，所以在本机先查一遍，命中就拒绝发送并说明（不改写、不猜）：
1. harness.llm 的私密标记（"我的持仓""账户规模"等，assert_public 同一套）；
2. 本机持仓库里任何一个账户名出现在问题里；
3. 第一人称或持仓用语（我 / 本人 / 持有 / 持仓 / 仓位 / 成本 / 买入价 / 本金 / 浮盈 / 盈亏 / 股数 / 市值……）与数字同时出现——
   这时数字很可能是自己的股数、成本或金额。股票代码、日期不算数字。
公开问题（"600519.SH 2025 年营收多少"）不受影响。持仓诊断请用 include_holdings，在本机生成，不经过模型。
"""
from __future__ import annotations

import re

from quantmind.line_a.harness.llm import PrivateContentError, assert_public

PERSONAL = re.compile(r"我|本人|俺|咱|自己|持有|持仓|仓位|建仓|加仓|减仓|成本|买入价|买入均价|摊薄|本金|浮盈|浮亏|盈亏|股数|市值|账户|"
                      r"\bmy\b|\bI\b|holding|cost basis|position", re.IGNORECASE)
# 公开财务用语里也有"成本""市值""账户"：先去掉这些复合词，再查持仓用语（避免把"营业成本同比 +10%"当成自己的成本）
PUBLIC_TERMS = re.compile(r"营业成本|销售成本|融资成本|财务成本|成本费用|成本率|单位成本|总市值|流通市值|自由流通市值|市值管理|"
                          r"募集资金账户|资金账户|专用账户|股东持股|机构持仓|基金持仓|北向持仓|持仓机构|前十大|大股东持有|控股股东持有")
_CODE = re.compile(r"\d{6}(?:\.(?:SH|SZ|BJ))?", re.IGNORECASE)
_DATE = re.compile(r"(?:19|20)\d{2}\s*[-年/.]\s*\d{1,2}(?:\s*[-月/.]\s*\d{1,2}\s*日?)?|(?:19|20)\d{2}\s*年|\d{1,2}\s*月\s*\d{1,2}\s*日")
_NUM = re.compile(r"\d+(?:\.\d+)?")


def screen_question(text: str, account_names: list[str] | None = None) -> list[str]:
    """返回拒绝原因（空列表 = 可以发送）。"""
    why = []
    try:
        assert_public([{"role": "user", "content": text}])
    except PrivateContentError:
        why.append("问题里有私密标记（例如\"我的持仓\"\"账户规模\"）")
    for n in account_names or []:
        if n and len(n) >= 2 and n in text:
            why.append("问题里出现了本机持仓库的账户名")
            break
    stripped = _DATE.sub(" ", _CODE.sub(" ", text))
    if PERSONAL.search(PUBLIC_TERMS.sub(" ", text)) and _NUM.search(stripped):
        why.append("问题里同时有第一人称 / 持仓用语和数字，可能是自己的股数、成本或金额")
    return why
