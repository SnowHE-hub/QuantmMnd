"""V2 S1 隐私（最高优先级）：个人持仓、成本、股数、账户规模、账户名绝不进入发给外部模型的请求.

做法与 B1 相同：替身 transport 记下每一个发往外部的请求体，逐个断言里面没有任何持仓相关的字符串；
同时确认本机持仓段落（local_sections）里确实有这些内容——说明诊断跑了，只是没有发出去。
另有：问题文本的本机隐私检查、模块不自己读密钥 / 不关证书校验 / 不直接用网络库。"""
from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from quantmind.v2.assistant import engine as en
from quantmind.v2.assistant.privacy import screen_question
from quantmind.v2.holdings.store import HoldingsStore

ROOT = Path(__file__).resolve().parents[2]
ACCOUNT, SHARES, PRICE, CAPITAL, HELD = "隐私账户甲", 1200, 56.78, 345678, "300750.SZ"


@pytest.fixture
def private_store(tmp_path, make_ref):
    s = HoldingsStore(tmp_path / "p.sqlite", refdata=make_ref())
    s.create_account(ACCOUNT, "均衡", capital=CAPITAL)
    s.add_lot(ACCOUNT, ticker=HELD, buy_date="2026-09-01", shares=SHARES, price=PRICE, fees=7.89, rationale="私密买入逻辑")
    return s


def fake_diagnosis(store, account, as_of):
    """模拟本机诊断结果（结构与 exits.diagnose 相同），里面带着股数、成本、浮盈。"""
    lot = store.list_lots(account)[0]
    return {"as_of": as_of, "account": store.get_account(account), "summary": {"止损卖出": 1},
            "interim_notice": "临时提供者", "holdings": [{
                "ticker": lot["ticker"], "name": "宁德时代", "action": "止损卖出", "triggered_rules": ["R1_atr_stop"],
                "price_levels": {"stop": 52.24, "take_profit": None}, "reason": "硬止损",
                "position": {"shares": lot["shares"], "avg_cost": lot["price"], "unrealized_pct": -0.12,
                             "market_value": lot["shares"] * 50.0}}]}


def all_text(bodies) -> str:
    return json.dumps(bodies, ensure_ascii=False)


def test_holdings_never_reach_the_model(tmp_path, make_ref, assistant_sources, scripted, make_tool_call, private_store):
    tr = scripted([{"tool_calls": [make_tool_call("market_snapshot", 1, ticker="600000.SH")]},
                   {"content": json.dumps({"as_of": "2026-10-23", "tickers": ["600000.SH"], "answer": "数据里没有更多信息。",
                                           "claims": []}, ensure_ascii=False)}])
    deps = en.AskDeps(cfg=en.load_cfg(), ref=make_ref(), sources_fn=assistant_sources, transport=tr,
                      store_fn=lambda: private_store, diagnose_fn=fake_diagnosis, base_dir=tmp_path / "a")
    res = en.ask("浦发银行最近走势怎么样？", deps, include_holdings=True, account=ACCOUNT)
    sent = all_text(tr.bodies)
    assert len(tr.bodies) == 2
    for s in (ACCOUNT, str(SHARES), str(PRICE), str(CAPITAL), "7.89", "私密买入逻辑", HELD, "300750", "宁德时代", "52.24"):
        assert s not in sent, f"发往外部模型的请求里出现了 {s}"
    sec = res["local_sections"][0]
    assert sec["local_only"] and sec["status"] == "ok" and HELD in sec["text"]
    assert sec["holdings"][0]["position"]["shares"] == SHARES and sec["holdings"][0]["position"]["avg_cost"] == PRICE
    # 本机记录也不含账户名与持仓
    log = (tmp_path / "a" / "asks.jsonl").read_text(encoding="utf-8")
    assert ACCOUNT not in log and str(SHARES) not in log and HELD not in log


def test_holdings_section_is_built_after_all_model_calls(tmp_path, make_ref, assistant_sources, scripted, private_store):
    order = []
    tr = scripted([{"content": json.dumps({"as_of": "2026-10-23", "answer": "数据里没有。", "claims": []}, ensure_ascii=False)}])

    def transport(url, headers, body):
        order.append("model")
        return tr(url, headers, body)

    def diag(store, account, as_of):
        order.append("local")
        return fake_diagnosis(store, account, as_of)
    deps = en.AskDeps(cfg=en.load_cfg(), ref=make_ref(), sources_fn=assistant_sources, transport=transport,
                      store_fn=lambda: private_store, diagnose_fn=diag, base_dir=tmp_path / "a")
    en.ask("600000.SH 怎么样", deps, include_holdings=True, account=ACCOUNT)
    assert order == ["model", "local"]


NAMES = [ACCOUNT, "Zhang San Retire"]


@pytest.mark.parametrize("q,blocked", [
    ("我持有宁德时代 1200 股，成本 56.78 元，要不要卖？", True),
    ("我的持仓里宁德时代怎么样", True),                        # harness 的私密标记
    ("仓位 30% 还要不要加", True),
    ("本金 20 万怎么配置", True),
    # Judge P5.1 B1：6 位数金额不再被当成股票代码剥掉
    ("我的本金 500000 元怎么配置", True), ("我持有 100000 元的宁德时代", True), ("本金 200000 怎么配置", True),
    ("我的仓位 500000", True), ("总仓位 345678 元", True), ("我买了 1234567 元", True),
    # §2.2 其余漏网
    ("宁德时代 1200 股 56.78 要不要卖", True),               # 没有第一人称：数字 + 股
    ("买了 1200 股 300750.SZ，56.78 进的", True),
    ("宁德时代 56.78 元进的，亏了 12%", True),
    ("Bought 1200 shares of 300750.SZ at 56.78, sell?", True),
    ("my position in 300750.SZ is 50000 yuan", True),
    ("我持有一千二百股宁德时代，成本五十六块七毛八", True),   # 中文数字
    ("我持有１２００股宁德时代", True),                        # 全角数字
    (f"{ACCOUNT}的情况", True), ("隐私 账户甲的情况", True), ("隐私-账户甲", True), ("隱私賬戶甲", True),   # 账户名归一
    ("zhang san retire 怎么样", True), ("ZhangSanRetire 的持仓", True),
    # 公开问法：不误拦
    ("600519.SH 2025 年营收多少？", False),
    ("贵州茅台最近 20 天涨了多少", False),
    ("宁德时代营业成本同比增长 10% 是什么原因", False),
    ("300750.SZ 总市值 1 万亿元左右吗", False),
    ("市值 2 万亿的公司有哪些", False),
    ("宁德时代最近有没有减持公告", False),
    ("宁德时代机构持仓比例最近变化大吗", False),
    ("宁德时代回购了 500 万股吗", False),                     # 公司口径的万股
    ("我想比较这 2 只股票", False),                           # 小整数计数
    ("宁德时代一季报怎么样", False), ("万科最近有什么公告", False),
    ("600000 最近 20 天走势", False),                          # 代码表里的 6 位代码
    ("贵州茅台 ROE 是多少", False),
    ("每 10 股派 5 元合理吗", False), ("每10股派5元合理吗", False),          # 分红送转：股数是方案基数
    ("宁德时代 10 股送 3 股转 4 股是什么意思", False), ("10股转增4股算多吗", False),
    ("每 10 股派 5 元，我有 1200 股能分多少", True),               # 分红表达之外的持仓股数照拦
    ("有 700 股的话分红多少", True)])
def test_question_screening(q, blocked, make_ref):
    ref = make_ref()
    why = screen_question(q, NAMES, is_ticker=lambda c: any(ref.has_ticker(c + s) for s in (".SH", ".SZ", ".BJ")))
    assert bool(why) is blocked, why


@pytest.mark.parametrize("q,blocked", [
    ("345678 元买宁德时代合适吗", True),                      # 本金完全相同（无任何用语）
    ("34.57 万能买多少宁德时代", True),                        # 万换算后在 0.5% 以内
    ("56.78 这个价位怎么样", True),                           # 成交价
    ("宁德时代 1200 和别的有什么关系", True),                  # 股数
    ("68143.89 是多少", True),                               # 成本金额
    ("宁德时代 2025 年三季报营收多少", False),
    ("55.0 这个价位怎么样", False)])                          # 相差超过 0.5% 的不算（56.5 与 56.78 只差 0.49%，会拦）
def test_local_reconciliation_against_holdings_db(q, blocked, private_store):
    from quantmind.v2.assistant.privacy import private_values_of
    pv = private_values_of(private_store)
    assert {float(SHARES), PRICE, float(CAPITAL)} <= set(pv) and 7.89 not in pv           # 费用不参与对账
    assert bool(screen_question(q, [], private_values=pv)) is blocked, screen_question(q, [], private_values=pv)


@pytest.fixture
def small_store(tmp_path, make_ref):
    """费用正好 5.00 元（最低佣金）、700 股、成交价 10.11 —— 复核里误拦最多的组合。"""
    s = HoldingsStore(tmp_path / "s.sqlite", refdata=make_ref())
    s.create_account("小账户", "均衡")
    s.add_lot("小账户", ticker="600000.SH", buy_date="2026-09-01", shares=700, price=10.11, fees=5.0)
    s.add_lot("小账户", ticker="300750.SZ", buy_date="2026-09-01", shares=1200, price=56.78, fees=5.0)
    return s


@pytest.mark.parametrize("q", ["宁德时代过去 5 年营收增长多少", "5 日均线和 20 日均线怎么样", "前 5 大客户是谁", "营收增长 5% 正常吗",
                               "有 700 家机构持有吗", "最近 1200 天的走势", "近 12 个月的分红", "3 季度业绩怎么样",
                               "宁德时代 5 元以下的竞争对手", "股价跌了 20 个交易日"])
def test_public_questions_not_blocked_by_reconciliation(q, small_store, make_ref):
    from quantmind.v2.assistant.privacy import private_values_of
    ref = make_ref()
    why = screen_question(q, ["小账户"], private_values=private_values_of(small_store),
                          is_ticker=lambda c: any(ref.has_ticker(c + s) for s in (".SH", ".SZ", ".BJ")))
    assert why == [], why


@pytest.mark.parametrize("q", ["700 股浦发银行要不要卖", "我有 700 股", "10.11 元买的浦发", "宁德时代 1200 和别的有什么关系",
                               "56.78 这个价位怎么样", "七百股浦发银行"])
def test_small_store_values_still_blocked(q, small_store):
    from quantmind.v2.assistant.privacy import private_values_of
    assert screen_question(q, ["小账户"], private_values=private_values_of(small_store)), q


def test_include_holdings_rejects_held_tickers_not_in_question(tmp_path, make_ref, assistant_sources, scripted, private_store):
    """S2 保险：tickers 里混进了本机持有、但问题里没写到的代码 → 422，不外发。问题里写到的持仓代码可以问。"""
    tr = scripted([{"content": json.dumps({"as_of": "2026-10-23", "answer": "数据里没有。", "claims": []}, ensure_ascii=False)}])
    deps = en.AskDeps(cfg=en.load_cfg(), ref=make_ref(), sources_fn=assistant_sources, transport=tr,
                      store_fn=lambda: private_store, diagnose_fn=fake_diagnosis, base_dir=tmp_path / "a")
    with pytest.raises(en.AskRefusedError) as e:
        en.ask("大盘怎么样", deps, tickers=[HELD], include_holdings=True, account=ACCOUNT)
    assert e.value.code == 422 and "tickers" in e.value.reasons[0] and tr.bodies == []
    res = en.ask("宁德时代最近怎么样", deps, tickers=[HELD], include_holdings=True, account=ACCOUNT)
    assert res["tickers"] == [HELD] and len(tr.bodies) == 1


def test_include_holdings_s2_checks_all_accounts(tmp_path, make_ref, assistant_sources, scripted, private_store):
    """S2 保险看全库所有账户的持仓：其他账户持有的代码混进 tickers 也拒绝（不只 account 这一个账户）。"""
    private_store.create_account("另一个账户", "均衡")
    private_store.add_lot("另一个账户", ticker="600000.SH", buy_date="2026-09-01", shares=300, price=10.11, fees=5.0)
    tr = scripted([{"content": json.dumps({"as_of": "2026-10-23", "answer": "数据里没有。", "claims": []}, ensure_ascii=False)}])
    deps = en.AskDeps(cfg=en.load_cfg(), ref=make_ref(), sources_fn=assistant_sources, transport=tr,
                      store_fn=lambda: private_store, diagnose_fn=fake_diagnosis, base_dir=tmp_path / "a")
    with pytest.raises(en.AskRefusedError) as e:
        en.ask("大盘怎么样", deps, tickers=["600000.SH"], include_holdings=True, account=ACCOUNT)
    assert e.value.code == 422 and "tickers" in e.value.reasons[0] and tr.bodies == []
    res = en.ask("浦发银行最近怎么样", deps, tickers=["600000.SH"], include_holdings=True, account=ACCOUNT)
    assert res["tickers"] == ["600000.SH"] and len(tr.bodies) == 1


def test_engine_uses_reconciliation_and_code_table(tmp_path, make_ref, assistant_sources, scripted, private_store):
    tr = scripted([{"content": json.dumps({"as_of": "2026-10-23", "answer": "数据里没有。", "claims": []}, ensure_ascii=False)}])
    deps = en.AskDeps(cfg=en.load_cfg(), ref=make_ref(), sources_fn=assistant_sources, transport=tr,
                      store_fn=lambda: private_store, base_dir=tmp_path / "a")
    for q in ("345678 元买宁德时代合适吗", "我的本金 500000 元怎么配置"):
        with pytest.raises(en.AskRefusedError) as e:
            en.ask(q, deps)
        assert e.value.code == 422
    assert tr.bodies == []
    assert en.ask("600000 最近怎么样", deps)["tickers"] == ["600000.SH"] and len(tr.bodies) == 1


def test_private_question_is_refused_before_any_call(tmp_path, make_ref, assistant_sources, scripted, private_store):
    tr = scripted([])
    deps = en.AskDeps(cfg=en.load_cfg(), ref=make_ref(), sources_fn=assistant_sources, transport=tr,
                      store_fn=lambda: private_store, base_dir=tmp_path / "a")
    with pytest.raises(en.AskRefusedError) as e:
        en.ask("我持有宁德时代 1200 股，成本 56.78 元，要不要卖？", deps)
    assert e.value.code == 422 and "include_holdings" in e.value.reasons[-1] and tr.bodies == []


SCOPE = sorted((ROOT / "quantmind/v2/assistant").glob("*.py")) + [ROOT / "quantmind/v2/api/assistant.py"]


@pytest.mark.parametrize("path", SCOPE, ids=lambda p: p.name)
def test_keys_tls_and_network_only_through_harness_llm(path):
    src = path.read_text(encoding="utf-8")
    assert "DEEPSEEK_API_KEY" not in src.replace("（DEEPSEEK_API_KEY）", "") and "read_key" not in src
    assert "verify=False" not in src and "verify = False" not in src
    mods = set()
    for n in ast.walk(ast.parse(src)):
        if isinstance(n, ast.Import):
            mods |= {a.name for a in n.names}
        elif isinstance(n, ast.ImportFrom) and n.module:
            mods.add(n.module)
    assert not {m for m in mods if m.split(".")[0] in ("httpx", "requests", "urllib", "aiohttp", "openai", "socket")}
    assert "print(" not in src and "import logging" not in src
