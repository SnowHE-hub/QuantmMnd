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


@pytest.mark.parametrize("q,blocked", [
    ("我持有宁德时代 1200 股，成本 56.78 元，要不要卖？", True),
    ("我的持仓里宁德时代怎么样", True),                        # harness 的私密标记
    ("仓位 30% 还要不要加", True),
    ("本金 20 万怎么配置", True),
    (f"{ACCOUNT}的情况", True),                                # 本机账户名
    ("600519.SH 2025 年营收多少？", False),
    ("贵州茅台最近 20 天涨了多少", False),
    ("宁德时代营业成本同比增长 10% 是什么原因", False),          # 公开财务用语里的"成本"
    ("300750.SZ 总市值 1 万亿元左右吗", False),
    ("宁德时代最近有没有减持公告", False)])
def test_question_screening(q, blocked):
    assert bool(screen_question(q, [ACCOUNT])) is blocked, screen_question(q, [ACCOUNT])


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
