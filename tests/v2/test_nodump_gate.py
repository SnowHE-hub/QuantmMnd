"""进程仍可转储时个人持仓的路由回 503（quantmind/v2/nodump_gate.py；docs/v2/nodump_desktop_api.md）.

持仓库是夹具现造的假库，金额都是合成的（88888 这一类）。pytest 进程自己不变成不可转储：
“入口调用过 harden”和“现在是否不可转储”用替身；真的 prctl 只在子进程里做。不让任何进程真的崩溃。

Judge 复核 4817d85 之后（docs/v2/nodump_desktop_api.md 第 9 节）：
- I-1：进程仍可转储时助手提问一律 503。用真的 engine.ask 和假库，数持仓库被打开了几次；模型是进程内的替身，外发入口换成截停函数。
- I-2：闸默认关闭。pytest 进程里 tests/conftest.py 的夹具显式放行（_ALLOW_DUMPABLE），所以这里用 _state(…, allow=False) 才是“直接用 app”的真实情形；
  子进程里没有这个夹具，直接导入 app 就是 503。
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.testclient import TestClient

import quantmind.v2.api as v2api
from quantmind.common import nodump
from quantmind.v2 import nodump_gate as ng
from quantmind.v2.api import holdings as hapi
from quantmind.v2.holdings.store import HoldingsStore

REPO = Path(__file__).resolve().parents[2]
LOCAL = {"X-QM-Local": "1"}
GET = "ctypes.CDLL(None).prctl(3, 0, 0, 0, 0)"
CLIS = (("quantmind.v2.exits.diagnose", "exits.diagnose"), ("quantmind.v2.postmarket.review", "postmarket.review"),
        ("quantmind.v2.premarket.build", "premarket.build"))
FAKE = ("88888", "主账户", "600000.SH")                  # 假库里的本金、账户名、代码：被拒绝的响应里一个都不许有


# ---------------------------------------------------------------------------- 判断函数
def test_which_requests_are_personal():
    personal = [("/api/v2/holdings/accounts", (), ()), ("/api/v2/holdings", (), ()), ("/api/v2/holdings/valuation", ("account",), ()),
                ("/api/v2/holdings/lots/3", (), ()), ("/api/v2/holdings/export", (), ()), ("/api/v2/holdings/diagnosis/600000.SH", (), ()),
                ("/api/v2/holdings/meta/", (), ()), ("/api/v2/holdings/meta/x", (), ()),
                ("/api/v2/premarket/latest", ("account",), ()), ("/api/v2/premarket/2026-10-23", (), ("x-qm-capital",)),
                ("/api/v2/postmarket/2026-10-23", ("account",), ()), ("/api/v2/postmarket/2026-10-23/watch", ("account", "x"), ()),
                ("/api/v2/pillars/2026-10-23", ("account",), ()),                        # 带了 account 就按个人算，不管哪个模块
                ("/api/v2/assistant/ask", (), ()),                                       # I-1：助手提问一律算，不看请求体
                ("/api/v2/assistant/ask", ("x",), ("accept",)), ("/api/v2/assistant/ask/", (), ()), ("/api/v2/assistant/ask/x", (), ())]
    public = [("/api/v2/holdings/meta", (), ()), ("/api/v2/holdingsX", (), ()), ("/api/v2/premarket/latest", (), ()),
              ("/api/v2/premarket/meta", ("x",), ("accept",)), ("/api/v2/postmarket/2026-10-23", (), ()), ("/api/v2/postmarket/arena", (), ()),
              ("/api/v2/pillars/2026-10-23", (), ()), ("/api/v2/regime-v4/meta", (), ()), ("/api/v2/arena/runs", (), ()),
              ("/api/v2/assistant/budget", (), ()), ("/api/v2/assistant/askX", (), ()), ("/api/v2/assistant", (), ()), ("/api/health", (), ()),
              ("/api/ledger/formal_100w/positions", (), ())]
    for case in personal:
        assert ng.is_personal(*case), case
    for case in public:
        assert not ng.is_personal(*case), case
    assert not hasattr(ng, "asks_for_holdings")                                          # 闸不再看请求体（I-1、I-3）
    with pytest.raises(TypeError):
        ng.is_personal("/api/v2/assistant/ask", (), (), False)                           # 没有“请求体说不读持仓”这个参数了


def test_blocked_only_after_an_entry_point_tried_and_the_process_is_still_dumpable(monkeypatch):
    for attempted, off, want in ((None, False, False), (None, True, False), (True, True, False), (False, True, False),
                                 (False, False, True), (True, False, True)):       # 最后一种：启动时关掉了，后来又变回可转储
        monkeypatch.setattr(nodump, "_attempted", attempted)
        monkeypatch.setattr(nodump, "is_off", lambda off=off: off)
        assert ng.blocked() is want, (attempted, off)


def test_blocked_is_the_default_for_a_dumpable_process(monkeypatch):
    """I-2：可转储就拦。唯一的例外是“没有入口调用过 harden，而且进程内显式放行过”；入口调用过之后开关不起作用。"""
    n = 0
    for attempted in (None, True, False):
        for off in (True, False):
            for allow in (True, False):
                _state(monkeypatch, attempted, off, allow)
                want = (not off) and (attempted is not None or not allow)
                assert ng.blocked() is want, (attempted, off, allow)
                n += want
    assert n == 5                                                         # 可转储的 6 种里只有 (None, 放行) 一种不拦
    _state(monkeypatch, None, False, False)
    assert ng.refusal() == ng.REFUSED_NO_ENTRY != ng.REFUSED and "python -m quantmind.line_a.api_server" in ng.REFUSED_NO_ENTRY
    _state(monkeypatch, False, False, False)
    assert ng.refusal() == ng.REFUSED
    monkeypatch.setattr(ng, "_ALLOW_DUMPABLE", False)
    ng.allow_dumpable()                                                   # 放行函数只做一件事：把开关设成真（monkeypatch 在测试结束时恢复）
    assert ng._ALLOW_DUMPABLE is True


# ---------------------------------------------------------------------------- 真的路由和挂载方式
@pytest.fixture
def world(tmp_path, make_ref, monkeypatch):
    """真的持仓路由（假库）+ 路径与真接口相同的替身路由，都经 v2api.include 挂上（与 mount 同一条路径）。"""
    monkeypatch.setenv("QM_V2_HOLDINGS_DB", str(tmp_path / "gate.sqlite"))     # /meta 自己按路径看库在不在：指向夹具的假库
    store = HoldingsStore(tmp_path / "gate.sqlite", refdata=make_ref())
    stub = APIRouter()
    calls = []

    @stub.get("/api/v2/pillars/{date}")
    def pillars(date: str) -> dict:
        calls.append("pillars")
        return {"public": date}

    @stub.get("/api/v2/premarket/{date}")
    def premarket(date: str, account: str | None = None) -> dict:
        calls.append("premarket")
        return {"plan": date, "account": account}

    @stub.get("/api/v2/postmarket/{date}")
    def postmarket(date: str, account: str | None = None) -> dict:
        calls.append("postmarket")
        return {"review": date, "account": account}

    @stub.post("/api/v2/assistant/ask")
    def ask(body: dict) -> dict:
        calls.append("ask")
        return {"echo": body}

    app = FastAPI()
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
    v2api.include(app, hapi.router)
    v2api.include(app, stub)
    app.dependency_overrides[hapi.get_store] = lambda: store
    app.dependency_overrides[hapi.get_store_ro] = lambda: store
    c = TestClient(app)
    monkeypatch.setattr(nodump, "_attempted", None)
    r = c.post("/api/v2/holdings/accounts", json={"name": "主账户", "style_preference": "均衡", "capital": 88888}, headers=LOCAL)
    assert r.status_code == 201, r.text
    r = c.post("/api/v2/holdings/lots", params={"account": "主账户"}, headers=LOCAL,
               json={"ticker": "600000.SH", "buy_date": "2026-09-01", "shares": 1000, "price": 11.0, "fees": 5.0, "rationale": "测试"})
    assert r.status_code == 201, r.text
    return {"c": c, "calls": calls}


PERSONAL = [("GET", "/api/v2/holdings/accounts", {}), ("GET", "/api/v2/holdings/accounts/主账户", {}), ("GET", "/api/v2/holdings/lots?account=主账户", {}),
            ("GET", "/api/v2/holdings/export?kind=lots&account=主账户", {}), ("GET", "/api/v2/holdings/transactions?account=主账户", {}),
            ("POST", "/api/v2/holdings/accounts", {"json": {"name": "第二个", "style_preference": "均衡", "capital": 1}, "headers": LOCAL}),
            ("DELETE", "/api/v2/holdings/lots/1", {"headers": LOCAL}),
            ("GET", "/api/v2/premarket/2026-10-23?account=主账户", {}), ("GET", "/api/v2/premarket/2026-10-23", {"headers": {"X-QM-Capital": "88888"}}),
            ("GET", "/api/v2/postmarket/2026-10-23?account=主账户", {}),
            ("POST", "/api/v2/assistant/ask", {"json": {"question": "q", "include_holdings": True}, "headers": LOCAL}),
            ("POST", "/api/v2/assistant/ask", {"json": {"question": "q", "account": "主账户"}, "headers": LOCAL}),
            ("POST", "/api/v2/assistant/ask", {"json": {"question": "q"}, "headers": LOCAL}),                 # I-1：不带持仓的提问同样拦
            ("POST", "/api/v2/assistant/ask", {"json": {"question": "q", "include_holdings": False}, "headers": LOCAL}),
            ("POST", "/api/v2/assistant/ask", {"json": {"question": "q", "account": None}, "headers": LOCAL})]
PUBLIC = [("GET", "/api/v2/holdings/meta", {}), ("GET", "/api/v2/pillars/2026-10-23", {}), ("GET", "/api/v2/premarket/2026-10-23", {}),
          ("GET", "/api/v2/postmarket/2026-10-23", {})]
PLAIN_ASKS = [{"question": "q"}, {"question": "q", "include_holdings": False}, {"question": "q", "account": None}]


def _state(monkeypatch, attempted, off, allow=True):
    """allow=True 是 pytest 进程里的常态（tests/conftest.py 的夹具放行）；allow=False 是没有放行的进程（uvicorn 模块:app、python -c）。"""
    monkeypatch.setattr(nodump, "_attempted", attempted)
    monkeypatch.setattr(nodump, "is_off", lambda: off)
    monkeypatch.setattr(ng, "_ALLOW_DUMPABLE", allow, raising=False)


def test_personal_routes_answer_503_while_dumpable_and_public_routes_keep_working(world, monkeypatch):
    c, calls = world["c"], world["calls"]
    _state(monkeypatch, False, False)                                    # 入口想关而没关掉
    for method, url, kw in PERSONAL:
        r = c.request(method, url, **kw)
        assert r.status_code == 503 and r.headers["cache-control"] == "no-store", (method, url, r.status_code, r.text[:200])
        assert r.json() == {"detail": ng.REFUSED} and not any(f in r.text for f in FAKE), (method, url)
    r = c.post("/api/v2/assistant/ask", content=b"{not json", headers=LOCAL | {"Content-Type": "application/json"})
    assert r.status_code == 422                                           # 请求体不是 JSON：框架在这道闸之前就回 422，同样走不到处理函数
    assert calls == []                                                    # 被拒绝的请求没有走到处理函数
    for method, url, kw in PUBLIC:
        r = c.request(method, url, **kw)
        assert r.status_code == 200, (method, url, r.status_code, r.text[:200])
    assert calls == ["pillars", "premarket", "postmarket"]
    _state(monkeypatch, True, False)                                    # 启动时关掉了，后来又变回可转储：照样拒绝（现查）
    assert c.get("/api/v2/holdings/accounts").status_code == 503 and c.get("/api/v2/pillars/2026-10-23").status_code == 200
    _state(monkeypatch, False, False)
    assert c.get("/api/v2/holdings/accounts").status_code == 503
    assert [a["name"] for a in _served(c, monkeypatch)] == ["主账户"]     # 被拒绝的写请求没有落库：没有“第二个”，那一笔也还在
    assert len(c.get("/api/v2/holdings/lots", params={"account": "主账户"}).json()) == 1


def _served(c, monkeypatch):
    _state(monkeypatch, True, True)
    r = c.get("/api/v2/holdings/accounts")
    assert r.status_code == 200
    return r.json()


@pytest.mark.parametrize("attempted,off", [(None, False), (None, True), (True, True), (False, True)])
def test_everything_is_served_when_not_blocked(attempted, off, world, monkeypatch):
    """没有经过入口（测试里直接用 app），或者进程不可转储：全部照常。"""
    c = world["c"]
    _state(monkeypatch, attempted, off)
    assert "88888" in c.get("/api/v2/holdings/accounts").text and c.get("/api/v2/holdings/lots", params={"account": "主账户"}).status_code == 200
    assert c.get("/api/v2/premarket/2026-10-23", params={"account": "主账户"}).json() == {"plan": "2026-10-23", "account": "主账户"}
    assert c.get("/api/v2/premarket/2026-10-23", headers={"X-QM-Capital": "88888"}).status_code == 200
    r = c.post("/api/v2/assistant/ask", json={"question": "q", "include_holdings": True}, headers=LOCAL)
    assert r.status_code == 200 and r.json() == {"echo": {"question": "q", "include_holdings": True}}       # 闸读过请求体，处理函数照样读得到
    for method, url, kw in PUBLIC:
        assert c.request(method, url, **kw).status_code == 200, url
    for body in PLAIN_ASKS:
        assert c.post("/api/v2/assistant/ask", json=body, headers=LOCAL).json() == {"echo": body}


def test_app_used_without_an_entry_point_refuses_personal_routes(world, monkeypatch):
    """I-2：没有入口调用过 harden、也没有放行（uvicorn 模块:app 那种进程）：可转储就拦，正文提示用入口启动；不可转储照常。"""
    c, calls = world["c"], world["calls"]
    _state(monkeypatch, None, False, allow=False)
    for method, url, kw in PERSONAL:
        r = c.request(method, url, **kw)
        assert r.status_code == 503 and r.headers["cache-control"] == "no-store", (method, url, r.status_code, r.text[:200])
        assert r.json() == {"detail": ng.REFUSED_NO_ENTRY} and not any(f in r.text for f in FAKE), (method, url)
    assert calls == []
    for method, url, kw in PUBLIC:
        assert c.request(method, url, **kw).status_code == 200, (method, url)
    _state(monkeypatch, None, True, allow=False)                          # 不可转储：不需要放行
    assert "88888" in c.get("/api/v2/holdings/accounts").text
    assert c.post("/api/v2/assistant/ask", json={"question": "q"}, headers=LOCAL).status_code == 200


def test_the_allow_switch_does_nothing_once_an_entry_point_called_harden(world, monkeypatch):
    """I-2：放行开关只对“没有经过入口”的进程有效。真的 nodump.harden 调用过（这里 QM_NODUMP=0，没关掉）之后，开关是真也照样 503。"""
    c = world["c"]
    monkeypatch.setattr(ng, "_ALLOW_DUMPABLE", True, raising=False)
    monkeypatch.setattr(nodump, "is_off", lambda: False)
    assert c.get("/api/v2/holdings/accounts").status_code == 200          # 还没有入口调用过 harden：放行有效
    assert nodump.harden("test-entry") is False and nodump.attempted() is False
    r = c.get("/api/v2/holdings/accounts")
    assert r.status_code == 503 and r.json() == {"detail": ng.REFUSED} and not any(f in r.text for f in FAKE)
    assert c.post("/api/v2/assistant/ask", json={"question": "q"}, headers=LOCAL).status_code == 503
    ng.allow_dumpable()                                                   # 再放行一次也没有用
    assert c.get("/api/v2/holdings/accounts").status_code == 503 and c.get("/api/v2/pillars/2026-10-23").status_code == 200


# ---------------------------------------------------------------------------- I-1：真的 engine.ask，数持仓库被打开了几次
ASK_URL = "/api/v2/assistant/ask"
ASK_FAKE = ("88888", "主账户", "300750", "11000", "11005")   # 假库里的本金、账户名、持仓代码、成本金额：拒绝的响应和发给模型替身的请求里都不许有
Q = "今天大盘怎么样"
ASK_BODIES = [("plain", {"question": Q}), ("include_false", {"question": Q, "include_holdings": False}), ("account_null", {"question": Q, "account": None}),
              ("include_true", {"question": Q, "include_holdings": True, "account": "主账户"}), ("account_only", {"question": Q, "account": "主账户"}),
              ("tickers", {"question": "600000.SH 怎么样", "tickers": ["600000.SH"]})]
OK_REPLY = {"content": json.dumps({"as_of": "2026-10-23", "tickers": ["600000.SH"], "answer": "数据里没有更多信息。", "claims": []}, ensure_ascii=False)}
ZERO = {"connect": [], "init": 0, "store_fn": 0, "private_values_of": 0, "all_lots": 0, "screen": 0}


@pytest.fixture
def real_ask(tmp_path, make_ref, assistant_sources, scripted, monkeypatch):
    """真的 api_server.app、真的闸、真的 engine.ask；假库里一个账户、一笔买入。模型是进程内的替身，外发入口换成截停函数。

    持仓库有没有被打开，数四处：sqlite3.connect（记路径）、HoldingsStore.__init__、注入的 store_fn、engine 读私有数值和持仓批次的两个函数。"""
    import sqlite3

    import httpx

    import quantmind.line_a.harness.llm as hllm
    from quantmind.line_a.api_server import app
    from quantmind.v2.api import assistant as aapi
    from quantmind.v2.assistant import engine as en
    db = tmp_path / "ask.sqlite"
    monkeypatch.setenv("QM_V2_HOLDINGS_DB", str(db))
    monkeypatch.setenv(en.ENV_DIR, str(tmp_path / "assistant"))
    st = HoldingsStore(db, refdata=make_ref())
    st.create_account("主账户", "均衡", capital=88888)
    st.add_lot("主账户", ticker="300750.SZ", buy_date="2026-09-01", shares=1000, price=11.0, fees=5.0, rationale="测试")
    seen = {k: (list(v) if isinstance(v, list) else v) for k, v in ZERO.items()}

    def no_outbound(*_a, **_k):
        raise AssertionError("测试里不许有任何外发请求")
    monkeypatch.setattr(hllm, "read_key", no_outbound)
    monkeypatch.setattr(httpx, "post", no_outbound)
    real_connect, real_init = sqlite3.connect, HoldingsStore.__init__

    def connect(database, *a, **k):
        seen["connect"].append(str(database))
        return real_connect(database, *a, **k)

    def init(self, *a, **k):
        seen["init"] += 1
        return real_init(self, *a, **k)
    monkeypatch.setattr(sqlite3, "connect", connect)
    monkeypatch.setattr(HoldingsStore, "__init__", init)
    for name in ("private_values_of", "all_lots", "screen_question"):
        def counted(*a, _real=getattr(en, name), _key="screen" if name == "screen_question" else name, **k):
            seen[_key] += 1
            return _real(*a, **k)
        monkeypatch.setattr(en, name, counted)

    def store_fn():
        seen["store_fn"] += 1
        return HoldingsStore.open_existing(db, refdata=make_ref())

    def make(replies):
        tr = scripted(replies)
        app.dependency_overrides[aapi.get_deps] = lambda: en.AskDeps(
            cfg=en.load_cfg(), ref=make_ref(), sources_fn=assistant_sources, transport=tr, base_dir=tmp_path / "assistant", store_fn=store_fn)
        return TestClient(app, raise_server_exceptions=False), tr, seen
    yield make
    app.dependency_overrides.pop(aapi.get_deps, None)


@pytest.mark.parametrize("attempted,off,allow", [(False, False, True), (True, False, True), (None, False, False), (False, False, False)],
                         ids=["entry_failed", "dumpable_again", "no_entry_point", "entry_failed_no_allow"])
def test_every_assistant_question_is_refused_before_the_holdings_store_is_opened(attempted, off, allow, real_ask, monkeypatch):
    """I-1：进程仍可转储时，不管请求体写什么，提问都回 503，持仓库一次都没有打开。前三种请求体是 Judge 在 4817d85 上实测绕过去的。"""
    from quantmind.v2.assistant import engine as en
    c, tr, seen = real_ask([])                                             # 模型替身手里没有回复：真走到模型那一步会报错

    def stop(*_a, **_k):
        seen["screen"] += 1
        raise RuntimeError("截停：拦截状态下不应该走到隐私检查")
    monkeypatch.setattr(en, "screen_question", stop)
    _state(monkeypatch, attempted, off, allow)
    want = {"detail": ng.REFUSED if attempted is not None else getattr(ng, "REFUSED_NO_ENTRY", None)}
    for label, body in ASK_BODIES:
        r = c.post(ASK_URL, json=body, headers=LOCAL)
        assert r.status_code == 503, (label, r.status_code, r.text[:200], seen)
        assert r.headers["cache-control"] == "no-store" and r.json() == want, (label, r.text[:200])
        assert not any(f in r.text for f in ASK_FAKE), label
        assert seen == ZERO, (label, seen)                                 # 持仓库没有打开，私有数值没有读，没有走到隐私检查
    assert c.post(ASK_URL, json={"question": Q}).status_code == 403        # 没带 X-QM-Local：写防护在闸之前
    r = c.post(ASK_URL, content=b"{not json", headers=LOCAL | {"Content-Type": "application/json"})
    assert r.status_code == 422                                            # 请求体不是 JSON：框架在任何依赖之前就回 422
    assert c.get("/api/v2/assistant/budget").status_code == 200            # 不读持仓的那一条照常
    assert seen == ZERO and tr.bodies == []


@pytest.mark.parametrize("attempted,off,allow", [(True, True, False), (None, True, False), (False, True, True), (None, False, True)],
                         ids=["entry_ok", "not_dumpable_no_entry", "not_dumpable_after_failed_entry", "pytest_allowed"])
def test_assistant_question_goes_through_when_not_blocked(attempted, off, allow, real_ask, monkeypatch, tmp_path):
    """正常状态（不可转储）下提问照常走通：真的 engine.ask 打开持仓库、读私有数值做隐私检查，再问模型替身。最后一种是 pytest 进程里的放行。"""
    c, tr, seen = real_ask([OK_REPLY, OK_REPLY, OK_REPLY])
    _state(monkeypatch, attempted, off, allow)
    for i, body in enumerate(({"question": "600000.SH 怎么样"}, {"question": "600000.SH 最近怎么样", "include_holdings": False},
                              {"question": "600000.SH 现在怎么样", "account": None}), start=1):         # 问题各不相同：同一个问题第二次会读本机缓存
        r = c.post(ASK_URL, json=body, headers=LOCAL)
        assert r.status_code == 200 and r.json()["status"] == "ok", (body, r.status_code, r.text[:300])
        assert seen["store_fn"] == i and seen["init"] == i and seen["private_values_of"] == i and seen["all_lots"] == i and seen["screen"] == i, seen
        assert len(tr.bodies) == i
    assert seen["connect"] and all(p == str(tmp_path / "ask.sqlite") for p in seen["connect"])
    sent = json.dumps(tr.bodies, ensure_ascii=False)
    assert not any(f in sent for f in ASK_FAKE)                            # 持仓只用来做本机的隐私检查，没有发给模型
    r = c.post(ASK_URL, json={"question": "主账户今天怎么样"}, headers=LOCAL)
    assert r.status_code == 422 and seen["screen"] == 4 and len(tr.bodies) == 3      # 隐私检查用到了读出来的账户名：问题里有它就不发


def test_the_real_mount_injects_the_gate(monkeypatch, tmp_path):
    """真的 api_server.app：每一条 V2 模块的路由都带着这道闸（/api/v2/health 是挂载点自己的，不带）。持仓库路径指向一个不存在的文件。"""
    monkeypatch.setenv("QM_V2_HOLDINGS_DB", str(tmp_path / "absent.sqlite"))
    from quantmind.line_a.api_server import app
    v2 = [r for r in app.routes if str(getattr(r, "path", "")).startswith("/api/v2/") and r.path != "/api/v2/health"]
    assert len(v2) > 40 and {r.path.split("/")[3] for r in v2} >= {"holdings", "assistant", "premarket", "postmarket", "pillars", "arena", "regime-v4"}
    for r in v2:
        deps = [d.call for d in r.dependant.dependencies]
        assert v2api._nodump_gate in deps and v2api._guard in deps, r.path
    _state(monkeypatch, False, False)
    c = TestClient(app)
    r = c.get("/api/v2/holdings/accounts")
    assert r.status_code == 503 and r.json() == {"detail": ng.REFUSED} and r.headers["cache-control"] == "no-store"
    assert c.get("/api/v2/holdings/lots", params={"account": "x"}).status_code == 503
    assert c.get("/api/v2/premarket/latest", params={"account": "x"}).status_code == 503 and c.get("/api/v2/postmarket/latest", params={"account": "x"}).status_code == 503
    assert c.post("/api/v2/assistant/ask", json={"question": "q", "include_holdings": True}, headers=LOCAL).status_code == 503
    assert c.get("/api/v2/health").status_code == 200 and c.get("/api/v2/holdings/meta").status_code != 503
    assert c.get("/api/v2/arena/configs").status_code != 503 and c.get("/api/v2/assistant/budget").status_code != 503


def test_no_other_v2_route_takes_input_the_gate_does_not_look_at(monkeypatch, tmp_path):
    """其他路由的排查（第 10 节）钉成测试：持仓路由之外，带请求体的 V2 路由只有助手提问（已经一律拦）；
    其余路由能影响“读不读持仓”的输入只有查询参数 account 和请求头 X-QM-Capital，正是闸看的那两样。以后加了新的输入，这条测试会提醒重新归类。"""
    from fastapi.dependencies.utils import get_flat_dependant
    monkeypatch.setenv("QM_V2_HOLDINGS_DB", str(tmp_path / "absent.sqlite"))
    from quantmind.line_a.api_server import app
    v2 = [r for r in app.routes if str(getattr(r, "path", "")).startswith("/api/v2/") and r.path != "/api/v2/health"]
    outside = [r for r in v2 if not ng.is_personal(r.path.replace("{", "x").replace("}", "x"))]      # 不看参数就已经拦的（持仓、提问）不用再查
    assert {r.path for r in v2} - {r.path for r in outside} >= {"/api/v2/assistant/ask", "/api/v2/holdings/accounts", "/api/v2/holdings/lots"}
    assert "/api/v2/holdings/meta" in {r.path for r in outside} and len(outside) > 20
    seen_q, seen_h, by_param = set(), set(), set()
    for r in outside:
        flat = get_flat_dependant(r.dependant)
        assert r.methods <= {"GET", "HEAD"}, r.path                                         # 没有写请求
        assert not flat.body_params and not flat.cookie_params, r.path                      # 没有请求体、没有 cookie
        q, h = {p.alias for p in flat.query_params}, {p.alias.lower() for p in flat.header_params}
        seen_q |= q
        seen_h |= h
        if "account" in q or h:
            by_param.add(r.path)
            assert ng.is_personal(r.path, q & {"account"}, h), r.path                       # 带上这些参数，闸就拦
    assert seen_h == {ng.CAPITAL_HEADER}                                                    # 唯一的请求头参数：本金，闸看它
    assert by_param == {"/api/v2/premarket/{date}", "/api/v2/postmarket/{date}", "/api/v2/postmarket/{date}/attribution",
                        "/api/v2/postmarket/{date}/suggestions", "/api/v2/postmarket/{date}/watch"}
    assert seen_q == {"account", "aum", "batch", "block", "end", "exit", "limit", "n", "pool_only", "set", "sort", "source", "start", "style",
                      "table", "tickers", "top", "trades", "trades_limit", "window"}        # 查询参数的全集：只有 account 和持仓有关


# ---------------------------------------------------------------------------- 子进程：真的 main()、真的 prctl
def run_py(code: str, tmp_path: Path, extra_env: dict | None = None, timeout: float = 55) -> list[str]:
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "PYTHONPATH": str(REPO), "PYTHONDONTWRITEBYTECODE": "1",
           "QM_V2_HOLDINGS_DB": str(tmp_path / "absent.sqlite")} | (extra_env or {})
    r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, cwd=tmp_path, timeout=timeout)
    lines = [x for x in r.stdout.splitlines() if x.startswith("RESULT")]
    assert len(lines) == 1, (r.stdout[-500:], r.stderr[-1200:])
    return lines[0].split()[1:]


SERVE = ("import ctypes, sys\nfrom quantmind.common import nodump\n{patch}"
         "from quantmind.line_a import api_server as m\nfrom fastapi.testclient import TestClient\nimport uvicorn\n"
         "m._date = lambda *a, **k: '2026-01-02'\n"
         "def fake_run(app, **kw):\n"
         "    c = TestClient(app)\n"
         "    print('RESULT', {get}, c.get('/api/health').json()['core_dumps'], c.get('/api/v2/holdings/accounts').status_code,\n"
         "          c.get('/api/v2/holdings/meta').status_code, c.get('/api/v2/health').status_code,\n"
         "          c.get('/api/v2/premarket/meta', params={{'account': 'x'}}).status_code, flush=True)\n"
         "uvicorn.run = fake_run\nsys.argv = ['api_server']\nm.main()\n")


def test_real_main_serves_personal_routes_only_when_core_dumps_are_off(tmp_path):
    """经真的 main() 启动。持仓库路径指向一个不存在的文件：关掉了转储时账户列表是 200（空），关不掉时是 503。"""
    ok = run_py(SERVE.format(patch="", get=GET), tmp_path)
    assert ok[:5] == ["0", "off", "200", "200", "200"] and ok[5] != "503", ok
    failed = run_py(SERVE.format(patch="nodump._prctl = lambda option, arg=0: 1\n", get=GET), tmp_path)
    assert failed == ["1", "on", "503", "200", "200", "503"], failed
    switched = run_py(SERVE.format(patch="", get=GET), tmp_path, {"QM_NODUMP": "0"})                  # 排障开关：要调试就不带个人持仓
    assert switched == ["1", "on", "503", "200", "200", "503"], switched


@pytest.mark.parametrize("mod,who", CLIS)
def test_cli_entry_points_that_read_personal_holdings(mod, who, tmp_path):
    code = (f"import ctypes, sys\nimport {mod} as m\nbefore = {GET}\nsys.argv = ['x', '--help']\n"
            f"try:\n    m.main()\nexcept SystemExit as e:\n    assert e.code == 0\nprint('RESULT', before, {GET})\n")
    assert run_py(code, tmp_path) == ["1", "0"]
    code = (f"import ctypes, sys\nfrom quantmind.common import nodump\nnodump._prctl = lambda option, arg=0: -1\nimport {mod} as m\nsys.argv = ['x', '--help']\n"
            f"try:\n    m.main()\nexcept SystemExit as e:\n    print('RESULT', e.code, {GET})\n")
    assert run_py(code, tmp_path) == ["0", "1"]                           # 关不掉：只警告，命令照常
    tree = ast.parse((REPO / (mod.replace(".", "/") + ".py")).read_text(encoding="utf-8"))
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    assert ast.unparse(main.body[0].value) == f"nodump.harden('{who}')"


# ---------------------------------------------------------------------------- I-2：不经过 main()；放行开关在哪里
DIRECT = ("import ctypes, sys\nfrom uvicorn.importer import import_from_string\n"
          "app = import_from_string('quantmind.line_a.api_server:app')\n"             # uvicorn 模块:app 就是这样取到 app 的；main() 没有运行
          "from fastapi.testclient import TestClient\nfrom quantmind.common import nodump\nfrom quantmind.v2 import nodump_gate as g\n"
          "import httpx\nimport quantmind.line_a.harness.llm as hllm\nfrom quantmind.v2.assistant import engine as en\n"
          "def stop(*a, **k):\n    raise RuntimeError('stop: no model call in tests')\n"
          "hllm.read_key = httpx.post = en.screen_question = stop\n"                   # 截停：就算闸没拦住，也走不到任何外部模型
          "import quantmind.line_a.api_server as m\nm._date = lambda *a, **k: '2026-01-02'\n"
          "c = TestClient(app, raise_server_exceptions=False)\nL = {'X-QM-Local': '1'}\n"
          "rs = [c.get('/api/v2/holdings/accounts'), c.get('/api/v2/holdings/lots', params={'account': '主账户'}),\n"
          "      c.get('/api/v2/holdings/export', params={'account': '主账户', 'kind': 'lots'}),\n"
          "      c.get('/api/v2/premarket/latest', params={'account': 'x'}), c.get('/api/v2/postmarket/latest', params={'account': 'x'}),\n"
          "      c.get('/api/v2/premarket/latest', headers={'X-QM-Capital': '88888'}),\n"
          "      c.post('/api/v2/assistant/ask', json={'question': '今天大盘怎么样'}, headers=L),\n"
          "      c.post('/api/v2/assistant/ask', json={'question': '今天大盘怎么样', 'include_holdings': False}, headers=L),\n"
          "      c.post('/api/v2/assistant/ask', json={'question': '今天大盘怎么样', 'account': None}, headers=L)]\n"
          "leak = any(f in r.text for r in rs for f in ('88888', '主账户', '600000'))\n"
          "fixed = all(r.json() == {'detail': getattr(g, 'REFUSED_NO_ENTRY', None)} and r.headers.get('cache-control') == 'no-store' for r in rs)\n"
          "print('RESULT', {get}, nodump.attempted(), getattr(g, '_ALLOW_DUMPABLE', None), c.get('/api/health').json()['core_dumps'],\n"
          "      ','.join(str(r.status_code) for r in rs), leak, fixed, c.get('/api/v2/holdings/meta').json()['db_exists'], c.get('/api/v2/health').status_code,\n"
          "      c.get('/api/v2/assistant/budget').status_code != 503, c.get('/api/v2/arena/configs').status_code != 503, flush=True)\n").replace("{get}", GET)


def _fake_db(tmp_path, make_ref) -> Path:
    db = tmp_path / "direct.sqlite"
    st = HoldingsStore(db, refdata=make_ref())
    st.create_account("主账户", "均衡", capital=88888)
    st.add_lot("主账户", ticker="600000.SH", buy_date="2026-09-01", shares=1000, price=11.0, fees=5.0, rationale="测试")
    return db


def test_app_imported_without_main_refuses_personal_routes(tmp_path, make_ref):
    """I-2：不经过 main()、像 uvicorn 模块:app 那样直接取 app（子进程里没有 conftest 的放行）。假库里有内容：个人路由全部 503，一个字都不带出来。"""
    db = _fake_db(tmp_path, make_ref)
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    out = run_py(DIRECT, tmp_path, {"QM_V2_HOLDINGS_DB": str(db), "QM_V2_ASSISTANT_DIR": str(tmp_path / "assistant")})
    assert out == ["1", "None", "False", "on", ",".join(["503"] * 9), "False", "True", "True", "200", "True", "True"], out
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before
    off = run_py("import ctypes\nfrom quantmind.common import nodump\nassert nodump.disable()\n"                       # 同一种进程自己关掉了转储：不拦
                 "from uvicorn.importer import import_from_string\nfrom fastapi.testclient import TestClient\n"
                 "c = TestClient(import_from_string('quantmind.line_a.api_server:app'), raise_server_exceptions=False)\n"
                 f"print('RESULT', {GET}, nodump.attempted(), c.get('/api/v2/holdings/accounts').status_code != 503, flush=True)\n",
                 tmp_path, {"QM_V2_HOLDINGS_DB": str(tmp_path / "absent.sqlite")})
    assert off == ["0", "None", "True"], off


ALLOWED_TO_NAME_THE_SWITCH = {"quantmind/v2/nodump_gate.py", "tests/conftest.py", "tests/v2/test_nodump_gate.py", "frontend/scripts/assistant_mock_backend.py"}
MOCK = REPO / "frontend/scripts/assistant_mock_backend.py"


def test_the_allow_switch_is_named_only_by_the_test_fixture_and_the_mock_backend():
    """I-2：生产代码（quantmind/、scripts/、启动脚本、前端）里不许出现放行开关的名字。扫整个工作树，文档除外。"""
    r = subprocess.run(["git", "grep", "-l", "-I", "-z", "--untracked", "-e", "_ALLOW_DUMPABLE", "-e", "allow_dumpable", "--", ".", ":!docs", ":!*.md"],
                       cwd=REPO, capture_output=True, text=True, timeout=50)
    assert r.returncode == 0, r.stderr[-300:]
    assert {x for x in r.stdout.split("\0") if x} == ALLOWED_TO_NAME_THE_SWITCH
    src = (REPO / "quantmind/v2/nodump_gate.py").read_text(encoding="utf-8")
    assert src.count("_ALLOW_DUMPABLE = False\n") == 1 and src.count("_ALLOW_DUMPABLE = True\n") == 1     # 默认关；只有 allow_dumpable() 里设成真
    assert "environ" not in src and "getenv" not in src and "argv" not in src                           # 没有环境变量、命令行这类进程外的开法
    conf = ast.parse((REPO / "tests/conftest.py").read_text(encoding="utf-8"))                          # conftest 里只在一个自动夹具的函数体内放行
    owners = [n.name for n in conf.body if isinstance(n, ast.FunctionDef) and "_ALLOW_DUMPABLE" in ast.unparse(n)]
    assert owners == ["_allow_dumpable_test_process"] and "_ALLOW_DUMPABLE" not in ast.unparse(
        ast.Module([n for n in conf.body if not isinstance(n, ast.FunctionDef)], []))


def test_mock_backend_allows_only_after_its_environment_check(tmp_path):
    """I-2：替身后端是另一处放行。它先检查库路径（必须显式给、不能在个人持仓目录下），通过了才放行；检查不过就退出，开关没有动。"""
    src = MOCK.read_text(encoding="utf-8")
    tree = ast.parse(src)
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    line = {ast.unparse(n.func): n.lineno for n in ast.walk(main) if isinstance(n, ast.Call)}
    assert line["check_env"] < line["nodump_gate.allow_dumpable"] < line["uvicorn.run"]
    assert src.count("allow_dumpable") == 1                                # 只在 main() 里这一处；导入这个文件、调用 build_app() 都不放行
    temp, env = _mock_env(tmp_path)
    new = temp / "new.sqlite"
    assert _mock(tmp_path, env, new)[:4] == ["served", "True", "200", "True"]                               # 库路径是临时目录里一个还不存在的文件
    assert _marked(new)                                                                                     # 它是替身后端用生成函数现建的，带标记（F-1）
    assert _mock(tmp_path, env, "")[:3] == ["exit", "False", "True"]                                        # 没给库路径：退出，没有放行
    personal = tmp_path / ".local/share/quantmind/personal/holdings.sqlite"                                 # 子进程的 HOME 是 tmp_path；这个路径只是个字符串，不创建
    assert _mock(tmp_path, env, personal)[:3] == ["exit", "False", "True"]
    assert not (tmp_path / ".local").exists()


# ---------------------------------------------------------------------------- F-1：替身后端只接受合成库（临时目录下 + 带标记）
MOCK_RUN = ("import os, runpy, sys\nimport uvicorn\nfrom fastapi.testclient import TestClient\nfrom quantmind.v2 import nodump_gate as g\n"
            "DB = os.path.realpath(os.environ.get('QM_V2_HOLDINGS_DB') or '/nonexistent/none')\n"
            "seen = {'open': 0, 'sqlite3.connect': 0}\n"
            "def audit(event, args):\n"                                                 # 数这个进程对库文件做了几次普通打开、几次 sqlite 连接
            "    if event in seen and args:\n"
            "        try:\n"
            "            p = os.fsdecode(os.fspath(args[0]))\n"
            "        except TypeError:\n"
            "            return\n"
            "        p = p[5:].split('?')[0] if p.startswith('file:') else p\n"
            "        if os.path.realpath(p) == DB:\n"
            "            seen[event] += 1\n"
            "sys.addaudithook(audit)\n"
            "def fake_run(app, **kw):\n"
            "    c = TestClient(app, raise_server_exceptions=False)\n"
            "    r = c.get('/api/v2/holdings/accounts')\n"
            "    print('RESULT', 'served', g._ALLOW_DUMPABLE, r.status_code, c.get('/api/__mock__/assistant/info').json()['mock'], '88888' in r.text, flush=True)\n"
            "uvicorn.run = fake_run\nsys.argv = ['mock']\n"
            "try:\n    runpy.run_path(MOCK_PATH, run_name='__main__')\n"
            "except SystemExit as e:\n"
            "    print('RESULT', 'exit', g._ALLOW_DUMPABLE, bool(e.code), seen['open'], seen['sqlite3.connect'], flush=True)\n").replace("MOCK_PATH", repr(str(MOCK)))
REFUSED_UNTOUCHED = ["exit", "False", "True", "0", "0"]              # 退出、开关没动、库文件没有被打开过、没有 sqlite 连接


def _mock_env(tmp_path) -> tuple[Path, dict]:
    """子进程的临时目录定在 tmp_path/tmp（TMPDIR），所以 tmp_path 下别的目录对它来说就是“非临时目录”。"""
    temp = tmp_path / "tmp"
    temp.mkdir(exist_ok=True)
    return temp, {"QM_V2_ASSISTANT_DIR": str(tmp_path / "assistant"), "TMPDIR": str(temp)}


def _mock(tmp_path, env, db, timeout: float = 55) -> list[str]:
    return run_py(MOCK_RUN, tmp_path, env | {"QM_V2_HOLDINGS_DB": str(db)}, timeout=timeout)


def _marked(p) -> bool:
    from quantmind.v2.holdings import synthetic
    return synthetic.is_marked(p)


@pytest.fixture
def synth(tmp_path, monkeypatch, make_ref):
    """合成库生成函数（quantmind.v2.holdings.synthetic.create）；本进程的临时目录定在 tmp_path/tmp，与 _mock_env 给子进程的相同。"""
    import tempfile

    from quantmind.v2.holdings import synthetic
    temp, _ = _mock_env(tmp_path)
    monkeypatch.setattr(tempfile, "tempdir", str(temp))

    def make(name: str, fill: bool = True) -> Path:
        st = synthetic.create(temp / name, refdata=make_ref())
        if fill:
            st.create_account("主账户", "均衡", capital=88888)
            st.add_lot("主账户", ticker="600000.SH", buy_date="2026-09-01", shares=1000, price=11.0, fees=5.0, rationale="测试")
        return temp / name
    return make


def test_mock_backend_accepts_only_a_synthetic_database_under_the_temp_directory(tmp_path, synth, make_ref):
    """F-1：替身后端在可转储的进程里放行个人持仓路由，所以只接受合成库。把库复制到非临时目录、或者库没有标记，都拒绝启动，库不会被打开。"""
    import shutil
    import sqlite3
    temp, env = _mock_env(tmp_path)
    good = synth("good.sqlite")
    assert _marked(good)
    assert _mock(tmp_path, env, good) == ["served", "True", "200", "True", "True"]          # 临时目录下的合成库：照常，账户读得到
    assert _marked(good)                                                                    # 用过之后标记还在
    # 1. 同一个合成库复制到非临时目录：拒绝，文件完全没有碰
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    copy = elsewhere / "copy.sqlite"
    shutil.copy(good, copy)
    assert _marked(copy) and _mock(tmp_path, env, copy) == REFUSED_UNTOUCHED
    absent = elsewhere / "absent.sqlite"                                                    # 非临时目录下不存在的路径：拒绝，也不新建
    assert _mock(tmp_path, env, absent) == REFUSED_UNTOUCHED and not absent.exists()
    assert _mock(tmp_path, env, "/nonexistent-qm-dir/holdings.sqlite") == REFUSED_UNTOUCHED and not Path("/nonexistent-qm-dir").exists()
    link = temp / "link.sqlite"                                                             # 临时目录下的符号链接指向外面的库：看的是解析之后的位置
    link.symlink_to(copy)
    assert _mock(tmp_path, env, link) == REFUSED_UNTOUCHED
    # 2. 在临时目录下、但没有标记：拒绝；只读过一次库头，没有 sqlite 连接
    cleared = temp / "cleared.sqlite"
    shutil.copy(good, cleared)
    con = sqlite3.connect(cleared)
    con.execute("PRAGMA application_id = 0")                                                # 去掉标记
    con.close()
    plain = temp / "plain.sqlite"                                                           # 普通方式建的库（真实库就是这样建的）：没有标记
    HoldingsStore(plain, refdata=make_ref()).create_account("主账户", "均衡", capital=88888)
    junk = temp / "junk.sqlite"
    junk.write_bytes(b"not a database")
    for db in (cleared, plain, junk):
        assert not _marked(db)
        assert _mock(tmp_path, env, db) == ["exit", "False", "True", "1", "0"], db.name
    before = hashlib.sha256(plain.read_bytes()).hexdigest()
    assert _mock(tmp_path, env, plain)[0] == "exit" and hashlib.sha256(plain.read_bytes()).hexdigest() == before     # 被拒绝的库一个字节没变


def test_synthetic_generator_marks_only_new_databases_under_the_temp_directory(tmp_path, synth, make_ref, monkeypatch):
    """F-1：合成库标记在 SQLite 文件头的 application_id；生成函数只在临时目录下新建，不能给已有的库补标记；核对标记不建 sqlite 连接。"""
    import sqlite3

    from quantmind.v2.holdings import synthetic
    temp, _ = _mock_env(tmp_path)
    db = synth("a.sqlite")
    assert synthetic.temp_root() == temp.resolve() and synthetic.in_temp(db) and not synthetic.in_temp(temp) and not synthetic.in_temp(tmp_path / "x.sqlite")
    head = db.read_bytes()[:100]
    assert head[:16] == b"SQLite format 3\x00" and int.from_bytes(head[68:72], "big") == synthetic.APPLICATION_ID != 0
    st = HoldingsStore(db, refdata=make_ref())                                              # 带标记的库照常能用，标记不受读写影响
    st.add_lot("主账户", ticker="300750.SZ", buy_date="2026-09-02", shares=100, price=200.0, fees=5.0, rationale="测试")
    assert [a["name"] for a in st.list_accounts()] == ["主账户"] and synthetic.is_marked(db)
    con = sqlite3.connect(db)
    assert con.execute("PRAGMA application_id").fetchone()[0] == synthetic.APPLICATION_ID and con.execute("PRAGMA user_version").fetchone()[0] == st.version
    con.close()
    with pytest.raises(FileExistsError):                                                    # 已经存在：拒绝（哪怕它本来就是合成库）
        synthetic.create(db)
    plain = temp / "plain.sqlite"
    HoldingsStore(plain, refdata=make_ref())
    assert not synthetic.is_marked(plain)                                                   # 正式代码建的库没有标记
    with pytest.raises(FileExistsError):
        synthetic.create(plain)                                                             # 不能给已有的库补标记
    assert not synthetic.is_marked(plain)
    outside = tmp_path / "elsewhere" / "x.sqlite"
    with pytest.raises(ValueError):
        synthetic.create(outside)                                                           # 临时目录之外：拒绝，什么都不建
    assert not outside.parent.exists()
    link = temp / "link.sqlite"
    link.symlink_to(tmp_path / "elsewhere-target.sqlite")
    assert not synthetic.in_temp(link)
    with pytest.raises(ValueError):
        synthetic.create(link)
    assert not (tmp_path / "elsewhere-target.sqlite").exists()

    def no_sqlite(*_a, **_k):
        raise AssertionError("核对标记不应该建 sqlite 连接")
    monkeypatch.setattr(sqlite3, "connect", no_sqlite)
    assert synthetic.is_marked(db) and not synthetic.is_marked(plain)
    cases = {"empty": b"", "short": head[:99], "zeros": bytes(100), "text": b"x" * 200, "magic_only": head[:68] + bytes(4) + head[72:],
             "wrong_magic": b"SQLite format 4\x00" + head[16:]}
    for name, data in cases.items():
        (temp / name).write_bytes(data)
        assert not synthetic.is_marked(temp / name), name
    assert not synthetic.is_marked(temp) and not synthetic.is_marked(temp / "absent")       # 目录、不存在的路径
    src = {p.name for p in (REPO / "quantmind").rglob("*.py") if "application_id" in p.read_text(encoding="utf-8")}
    assert src == {"synthetic.py"}                                                          # 正式代码里只有这个模块碰 application_id


# ---------------------------------------------------------------------------- 第 11.7 节：L-1（FIFO）、L-2（只读 100 字节）、L-3（TMPDIR）
IS_MARKED_RUN = "import os\nfrom quantmind.v2.holdings import synthetic\nprint('RESULT', synthetic.is_marked(os.environ['QM_PROBE']), flush=True)\n"
RCHAR_RUN = ("import os\nfrom quantmind.v2.holdings import synthetic\n"
             "def rchar():\n"                                                    # 本进程经系统调用实际读入的字节数（/proc/self/io）
             "    fd = os.open('/proc/self/io', os.O_RDONLY)\n"
             "    try:\n        data = os.read(fd, 4096)\n    finally:\n        os.close(fd)\n"
             "    return int(data.split(b'rchar:')[1].split()[0])\n"
             "a = rchar()\nb = rchar()\nr = synthetic.is_marked(os.environ['QM_PROBE'])\nc = rchar()\n"
             "print('RESULT', r, (c - b) - (b - a), flush=True)\n")                # 扣掉读 /proc/self/io 本身的开销


def test_is_marked_refuses_a_fifo_without_blocking(tmp_path, synth):
    """L-1：临时目录里的 FIFO。没有写端时 is_marked 很快返回 False（子进程 10 秒超时，修复前会卡住）；
    有写端、管道里是一个带标记的库头时也返回 False（不是普通文件就不读）。"""
    from quantmind.v2.holdings import synthetic
    temp, env = _mock_env(tmp_path)
    fifo = temp / "fifo.sqlite"
    os.mkfifo(fifo)
    t0 = time.monotonic()
    assert run_py(IS_MARKED_RUN, tmp_path, env | {"QM_PROBE": str(fifo)}, timeout=10) == ["False"]
    assert time.monotonic() - t0 < 10
    head = synth("good.sqlite").read_bytes()[:100]
    assert synthetic.is_marked(temp / "good.sqlite")
    fd = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)                                           # 测试自己占住写端，往管道里放一个带标记的库头
    try:
        assert os.write(fd, head) == 100
        assert not synthetic.is_marked(fifo)
    finally:
        os.close(fd)


def test_mock_backend_refuses_a_fifo_quickly(tmp_path):
    """L-1：库路径是临时目录里的 FIFO：替身后端很快退出、开关没动、没有 sqlite 连接（子进程 15 秒超时，修复前会卡住）。"""
    temp, env = _mock_env(tmp_path)
    fifo = temp / "fifo.sqlite"
    os.mkfifo(fifo)
    t0 = time.monotonic()
    assert _mock(tmp_path, env, fifo, timeout=15) == ["exit", "False", "True", "1", "0"]
    assert time.monotonic() - t0 < 15


def test_is_marked_reads_only_the_100_byte_header(tmp_path, synth):
    """L-2：4 MB 的文件，前 100 字节是合成库头（带标记、不带标记各一个）。子进程里按 /proc/self/io 的 rchar 量 is_marked 实际读入的字节数：
    100 字节左右（读 /proc/self/io 本身的开销已扣掉，余下几个字节是计数位数的变化）。读整个文件、或者带缓冲一次读进几 KB，都会超出。"""
    assert Path("/proc/self/io").exists()
    temp, env = _mock_env(tmp_path)
    head = synth("good.sqlite").read_bytes()[:100]
    marked, plain = temp / "big_marked.sqlite", temp / "big_plain.sqlite"
    marked.write_bytes(head + bytes(4 << 20))
    plain.write_bytes(head[:68] + bytes(4) + head[72:] + bytes(4 << 20))
    for p, want in ((marked, "True"), (plain, "False")):
        r, n = run_py(RCHAR_RUN, tmp_path, env | {"QM_PROBE": str(p)}, timeout=30)
        assert r == want and 100 <= int(n) <= 120, (p.name, r, n)


def test_mock_backend_with_tmpdir_at_home_still_needs_the_marker_and_refuses_the_personal_dir(tmp_path, make_ref):
    """L-3：临时目录跟着 TMPDIR 走。子进程的 TMPDIR 设成它的 HOME（tmp_path），家目录就成了“临时目录”：
    个人目录下的路径照样先被拒绝（只是字符串，不创建、不碰）；家目录下普通方式建的、没有标记的库照样被拒绝。"""
    env = {"QM_V2_ASSISTANT_DIR": str(tmp_path / "assistant"), "TMPDIR": str(tmp_path)}
    personal = tmp_path / ".local/share/quantmind/personal/holdings.sqlite"
    assert _mock(tmp_path, env, personal) == REFUSED_UNTOUCHED
    assert not (tmp_path / ".local").exists()
    plain = tmp_path / "home_plain.sqlite"
    HoldingsStore(plain, refdata=make_ref()).create_account("主账户", "均衡", capital=88888)
    assert _mock(tmp_path, env, plain) == ["exit", "False", "True", "1", "0"]


def test_gate_module_is_small_and_has_no_output():
    src = (REPO / "quantmind/v2/nodump_gate.py").read_text(encoding="utf-8")
    assert [x for x in src.splitlines() if x.startswith(("import ", "from "))] == ["from __future__ import annotations", "from quantmind.common import nodump"]
    assert "print(" not in src and "logging" not in src
    assert not (REPO / "quantmind/v2/nodump.py").exists() or "from quantmind.common.nodump import" in (REPO / "quantmind/v2/nodump.py").read_text(encoding="utf-8")
