"""V2 U5：出境金丝雀 + 过滤条件生效断言.

1. 金丝雀：临时目录里建一个带特殊标记的假持仓库（两个账户、持仓、流水、模拟自选、买入逻辑、标签、备注、本金），
   让助手走完整流程（问题检查 → 公开工具循环 → harness.llm 的**真实发送路径** → F7 → 本机持仓段落 → 记账）。
   网络层被替换：httpx.post 换成记录器，socket 连接一律报错（任何漏网的直接联网都会失败）；密钥用测试假值。
   断言：每一个出站请求（URL、请求头、请求体）里，金丝雀标记出现 0 次；本机段落里标记确实出现（说明持仓数据真的走过了流程）；
   本机记录（账本、llm_cache、asks.jsonl）里也没有标记。不读写真实持仓库与个人目录。
2. 过滤条件生效：时点过滤（工具结果里的可得时间 ≤ as_of）与持仓过滤（每行 account_id = 所请求账户、各账户记录不重叠），
   条件被"静默丢掉"时要报出来，而不是照常返回（LanceDB 静默丢 where 条件的教训）。
"""
from __future__ import annotations

import json
import re
import socket

import httpx
import pytest

from quantmind.line_a.harness.llm import DEEPSEEK_URL
from quantmind.v2.assistant import engine as en
from quantmind.v2.assistant.guards import (
    FilterNotAppliedError,
    all_lots,
    lots_of,
    pit_checked,
    pit_violations,
)
from quantmind.v2.assistant.local import holdings_section
from quantmind.v2.assistant.tools import Sources, build_tools
from quantmind.v2.holdings.store import HoldingsStore

ACCT, ACCT2 = "金丝雀账户CANARY7Q", "备用账户CANARY8R"
TEXT_MARKERS = [ACCT, ACCT2, "CANARY7Q", "CANARY8R", "CANARY-NOTE-a1", "CANARY-RATIONALE-b2", "CANARYTAGc3", "CANARY-WATCH-d4",
                "CANARY-RATIONALE-e5", "CANARY", "金丝雀", "300750.SZ", "300750", "宁德时代", "688981.SH", "688981", "中芯国际",
                "830799.BJ", "830799", "北交样本"]
NUM_MARKERS = ["918273.64", "3700", "31.4159", "2.7183", "116241.55", "116241.5483", "500", "41.4214", "4200", "27.1828"]


def leaks(text: str) -> list[str]:
    """出现的标记（带前后文，方便定位）。"""
    out = [f"{m} @ …{text[max(0, i - 30):i + 30]}…" for m in TEXT_MARKERS if (i := text.find(m)) >= 0]
    for m in NUM_MARKERS:
        hit = re.search(rf"(?<![\d.])(?<!\\u){re.escape(m)}(?![\d])", text)      # 不算 \\uXXXX 转义里的十六进制
        if hit:
            out.append(f"{m} @ …{text[max(0, hit.start() - 30):hit.end() + 30]}…")
    return out


@pytest.fixture
def canary_store(tmp_path, make_ref):
    s = HoldingsStore(tmp_path / "canary_holdings.sqlite", refdata=make_ref())
    s.create_account(ACCT, "均衡", capital=918273.64, note="CANARY-NOTE-a1")
    s.add_lot(ACCT, ticker="300750.SZ", buy_date="2026-09-01", shares=3700, price=31.4159, fees=2.7183,
              rationale="CANARY-RATIONALE-b2", tags=["CANARYTAGc3"])
    s.add_watch(ACCT, ticker="830799.BJ", kind="simulated", sim_shares=4200, sim_price=27.1828, sim_date="2026-10-20",
                rationale="CANARY-WATCH-d4")
    s.create_account(ACCT2, "激进")
    s.add_lot(ACCT2, ticker="688981.SH", buy_date="2026-08-03", shares=500, price=41.4214, rationale="CANARY-RATIONALE-e5")
    return s


def canary_diagnosis(store, account, as_of):
    """本机诊断（结构与 exits.diagnose 相同），直接用库里的金丝雀数据。"""
    a = store.get_account(account)
    hs = []
    for lot in store.list_lots(account):
        hs.append({"ticker": lot["ticker"], "name": "宁德时代", "action": "持有", "triggered_rules": [],
                   "price_levels": {"stop": None, "take_profit": None}, "reason": lot["rationale"],
                   "position": {"shares": lot["shares"], "avg_cost": lot["price"], "unrealized_pct": 0.01,
                                "market_value": lot["shares"] * lot["price"]}})
    return {"as_of": as_of, "account": a, "summary": {"持有": len(hs)}, "interim_notice": "", "holdings": hs}


class NetRecorder:
    """替换 httpx.post：记下 URL / 请求头 / 请求体，按顺序返回写好的模型回复。"""

    def __init__(self, replies):
        self.replies, self.calls = list(replies), []

    def __call__(self, url, json=None, timeout=None, headers=None, **kw):
        import copy
        self.calls.append({"url": url, "headers": dict(headers or {}), "body": copy.deepcopy(json), "extra": kw})
        r = self.replies.pop(0)
        msg = {"role": "assistant", "content": r.get("content", ""), "tool_calls": r.get("tool_calls")}
        data = {"choices": [{"message": msg, "finish_reason": "tool_calls" if r.get("tool_calls") else "stop"}],
                "usage": {"prompt_tokens": 900, "completion_tokens": 120}, "model": "deepseek-flash"}
        return type("R", (), {"status_code": 200, "json": lambda self_: data, "text": ""})()


@pytest.fixture
def offline_network(monkeypatch):
    def refuse(*a, **k):
        raise OSError("测试里禁止真实联网")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key-not-real")

    def install(replies):
        rec = NetRecorder(replies)
        monkeypatch.setattr(httpx, "post", rec)
        return rec
    return install


def _final(**kw):
    out = {"as_of": "2026-10-23", "tickers": ["600000.SH"], "abstain": False,
           "answer": "浦发银行2025年三季报归母净利润123.40亿元。",
           "claims": [{"local_id": "c1", "claim_type": "reported_fact", "text": "2025年三季报归母净利润123.40亿元。",
                       "subject": "600000.SH", "period": "20250930", "value": 12340000000.0, "unit": "元",
                       "evidence": [{"evidence_id": "tushare:income:600000.SH:20250930:20251030", "field": "n_income_attr_p"}]}]}
    out.update(kw)
    return {"content": json.dumps(out, ensure_ascii=False)}


def test_canary_markers_never_in_outbound_payloads(tmp_path, make_ref, assistant_sources, make_tool_call, canary_store,
                                                   offline_network):
    assert str(canary_store.path).startswith(str(tmp_path))                 # 只用测试临时目录里的库
    net = offline_network([
        {"tool_calls": [make_tool_call("financials", 1, ticker="600000.SH"), make_tool_call("market_snapshot", 2, ticker="600000.SH"),
                        make_tool_call("market_snapshot", 3, ticker="000004.SZ")]},          # 不允许的代码：工具拒绝
        _final()])
    deps = en.AskDeps(cfg=en.load_cfg(), ref=make_ref(), sources_fn=assistant_sources, transport=None,
                      store_fn=lambda: canary_store, diagnose_fn=canary_diagnosis, base_dir=tmp_path / "a")
    res = en.ask("浦发银行最近一期利润和走势怎么样？", deps, include_holdings=True, account=ACCT)
    assert res["status"] == "ok", res["error"]
    assert [c["local_id"] for c in res["claims"]] == ["c1"]
    # 出站：真实发送路径（DeepSeek URL、Bearer 测试密钥），两次请求
    assert len(net.calls) == 2 and all(c["url"] == DEEPSEEK_URL for c in net.calls)
    assert all(c["headers"].get("Authorization") == "Bearer test-key-not-real" for c in net.calls)
    checked = 0
    for c in net.calls:
        payload = json.dumps({"url": c["url"], "headers": {k: v for k, v in c["headers"].items() if k != "Authorization"},
                              "body": c["body"], "extra": c["extra"]}, ensure_ascii=False)
        payload_ascii = json.dumps(c["body"], ensure_ascii=True)                 # \\uXXXX 转义形式也查
        assert leaks(payload) == [] and leaks(payload_ascii) == [], leaks(payload) + leaks(payload_ascii)
        checked += len(TEXT_MARKERS) + len(NUM_MARKERS)
    assert checked == 2 * (len(TEXT_MARKERS) + len(NUM_MARKERS))
    # 本机段落里确实有金丝雀数据（持仓真的走过流程，只是没有发出去）
    sec = res["local_sections"][0]
    assert sec["status"] == "ok" and sec["local_only"] and "300750.SZ" in sec["text"]
    assert sec["holdings"][0]["position"]["shares"] == 3700 and sec["holdings"][0]["reason"] == "CANARY-RATIONALE-b2"
    # 本机记录：账本、缓存、提问日志
    for p in (tmp_path / "a").rglob("*"):
        if p.is_file():
            assert leaks(p.read_text(encoding="utf-8")) == [], p


def test_canary_include_holdings_false_sends_identical_bodies(tmp_path, make_ref, assistant_sources, make_tool_call,
                                                               canary_store, offline_network):
    bodies = []
    for inc in (False, True):
        net = offline_network([{"tool_calls": [make_tool_call("financials", 1, ticker="600000.SH")]}, _final()])
        deps = en.AskDeps(cfg=en.load_cfg(), ref=make_ref(), sources_fn=assistant_sources, transport=None,
                          store_fn=lambda: canary_store, diagnose_fn=canary_diagnosis, base_dir=tmp_path / f"a{inc}")
        en.ask("浦发银行最近一期利润怎么样？", deps, include_holdings=inc, account=ACCT if inc else None)
        bodies.append([c["body"] for c in net.calls])
    assert bodies[0] == bodies[1] and len(bodies[0]) == 2


# ---------------------------------------------------------------------------- 时点过滤
def test_pit_violations_only_on_availability_fields():
    ok = {"tables": {"income": [{"end_date": "20251231", "ann_date": "20251030"}]},
          "schedule": [{"end_date": "20261231", "pre_date": "20270425"}]}          # 报告期末、预约日可以晚于 as_of
    assert pit_violations(ok, "2026-10-23") == []
    bad = {"announcements": [{"available_at": "2026-10-24 19:30:00"}, {"available_at": "2026-10-23 20:00:00"}],
           "chains": [{"updated_at": "2026-11-01T00:00:00+08:00"}]}
    assert [p for p, _ in pit_violations(bad, "2026-10-23")] == ["announcements[0].available_at", "chains[0].updated_at"]
    r = pit_checked("announcements", bad, "2026-10-23")
    assert set(r) == {"error", "pit_check"} and r["pit_check"]["violations"] == 2 and "announcements" not in r


class LeakyDataTools:
    """时点条件被静默丢掉的 DataTools：返回一条 as_of 之后才公告的财报。"""

    def financial_snapshot(self, ticker, periods=4):
        return {"ticker": ticker, "tables": {"income": [
            {"evidence_id": f"tushare:income:{ticker}:20251231:20260428", "end_date": "20251231", "ann_date": "20260428",
             "n_income_attr_p": 1.0e10, "_units": {"n_income_attr_p": "元"}}]}}


def test_tool_results_with_future_records_are_withheld(tmp_path, make_ref, assistant_sources, scripted, make_tool_call):
    tools = {t.name: t for t in build_tools(Sources(as_of="2026-01-15", data_tools=LeakyDataTools()), ["600000.SH"])}
    r = tools["financials"].fn(ticker="600000.SH")
    assert "error" in r and "时点过滤没有生效" in r["error"] and "tables" not in r
    # 整个流程：未来记录不进模型、不进证据池，引用它的声明判证据缺失
    src = assistant_sources

    def leaky(as_of):
        s = src(as_of)
        s.data_tools = LeakyDataTools()
        return s
    tr = scripted([{"tool_calls": [make_tool_call("financials", 1, ticker="600000.SH")]},
                   _final(as_of="2026-01-15", claims=[{"local_id": "c1", "claim_type": "reported_fact", "text": "2025年年报归母净利润100亿元。",
                                                       "value": 1.0e10, "unit": "元", "evidence": [
                                                           {"evidence_id": "tushare:income:600000.SH:20251231:20260428",
                                                            "field": "n_income_attr_p"}]}], answer="")])
    deps = en.AskDeps(cfg=en.load_cfg(), ref=make_ref(), sources_fn=leaky, transport=tr, base_dir=tmp_path / "a")
    res = en.ask("浦发银行2025年利润多少？", deps, as_of="2026-01-15")
    sent = json.dumps(tr.bodies, ensure_ascii=False)
    assert "20260428" not in sent and "时点过滤没有生效" in sent
    assert res["claims"] == [] and res["removed"][0]["status"] == "missing_evidence"


def test_regime_and_pillar_tools_with_future_dates_are_withheld():
    s = Sources(as_of="2026-10-23", regime_fn=lambda d: {"record": {"evidence_id": "calc:regime:x:2026-10-26", "date": "2026-10-26"}},
                pillars_fn=lambda t, d: {"record": {"evidence_id": "calc:pillars:v:600000.SH:2026-10-23", "score_date": "2026-10-23"}})
    tools = {t.name: t for t in build_tools(s, ["600000.SH"])}
    assert "时点过滤没有生效" in tools["market_regime"].fn()["error"]
    assert tools["pillar_scores"].fn(ticker="600000.SH")["record"]["score_date"] == "2026-10-23"


# ---------------------------------------------------------------------------- 持仓过滤
class DroppedFilterStore:
    """按账户过滤的条件被静默丢掉：list_lots / list_transactions / list_watch 不管传哪个账户都返回全部行。"""

    def __init__(self, real: HoldingsStore):
        self.real = real

    def __getattr__(self, k):
        return getattr(self.real, k)

    def list_lots(self, account):
        return [lot for a in self.real.list_accounts() for lot in self.real.list_lots(a["id"])]

    def list_transactions(self, account, ticker=None):
        return [x for a in self.real.list_accounts() for x in self.real.list_transactions(a["id"])]

    def list_watch(self, account):
        return [w for a in self.real.list_accounts() for w in self.real.list_watch(a["id"])]


def test_real_store_passes_row_level_filter_checks(canary_store):
    lots = all_lots(canary_store)
    accts = {a["name"]: a["id"] for a in canary_store.list_accounts()}
    assert [x["ticker"] for x in lots[accts[ACCT]]] == ["300750.SZ"] and [x["ticker"] for x in lots[accts[ACCT2]]] == ["688981.SH"]
    assert sum(len(v) for v in lots.values()) == 2                             # 行数：每个账户只有自己的那一笔


def test_dropped_account_filter_is_detected(canary_store):
    bad = DroppedFilterStore(canary_store)
    aid = canary_store.list_accounts()[0]["id"]
    with pytest.raises(FilterNotAppliedError, match="其他账户"):
        lots_of(bad, aid)
    with pytest.raises(FilterNotAppliedError):
        all_lots(bad)


def test_engine_fails_closed_when_holdings_filter_not_applied(tmp_path, make_ref, assistant_sources, scripted, canary_store):
    tr = scripted([_final()])
    deps = en.AskDeps(cfg=en.load_cfg(), ref=make_ref(), sources_fn=assistant_sources, transport=tr,
                      store_fn=lambda: DroppedFilterStore(canary_store), diagnose_fn=canary_diagnosis, base_dir=tmp_path / "a")
    with pytest.raises(en.AskRefusedError) as e:
        en.ask("浦发银行最近一期利润怎么样？", deps)
    assert e.value.code == 500 and "过滤条件没有生效" in e.value.reasons[0]
    assert tr.bodies == []                                                     # 一次都没有发出去


def test_holdings_section_rejects_diagnosis_of_other_accounts(canary_store):
    def wrong_diag(store, account, as_of):                                     # 诊断里混进了另一个账户的持仓
        d = canary_diagnosis(store, account, as_of)
        d["holdings"].append(dict(d["holdings"][0], ticker="688981.SH"))
        return d
    sec = holdings_section(ACCT, "2026-10-23", store_fn=lambda: canary_store, diagnose_fn=wrong_diag)
    assert sec["status"] == "error" and "持仓过滤没有生效" in sec["text"] and "holdings" not in sec
    ok = holdings_section(ACCT, "2026-10-23", store_fn=lambda: canary_store, diagnose_fn=canary_diagnosis)
    assert ok["status"] == "ok" and [h["ticker"] for h in ok["holdings"]] == ["300750.SZ"]
