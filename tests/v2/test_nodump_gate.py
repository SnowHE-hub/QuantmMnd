"""进程仍可转储时个人持仓的路由回 503（quantmind/v2/nodump_gate.py；docs/v2/nodump_desktop_api.md）.

持仓库是夹具现造的假库，金额都是合成的（88888 这一类）。pytest 进程自己不变成不可转储：
“入口调用过 harden”和“现在是否不可转储”用替身；真的 prctl 只在子进程里做。不让任何进程真的崩溃。
"""
from __future__ import annotations

import ast
import os
import subprocess
import sys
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
    personal = [("/api/v2/holdings/accounts", (), (), False), ("/api/v2/holdings", (), (), False), ("/api/v2/holdings/valuation", ("account",), (), False),
                ("/api/v2/holdings/lots/3", (), (), False), ("/api/v2/holdings/export", (), (), False), ("/api/v2/holdings/diagnosis/600000.SH", (), (), False),
                ("/api/v2/holdings/meta/", (), (), False), ("/api/v2/holdings/meta/x", (), (), False),
                ("/api/v2/premarket/latest", ("account",), (), False), ("/api/v2/premarket/2026-10-23", (), ("x-qm-capital",), False),
                ("/api/v2/postmarket/2026-10-23", ("account",), (), False), ("/api/v2/postmarket/2026-10-23/watch", ("account", "x"), (), False),
                ("/api/v2/pillars/2026-10-23", ("account",), (), False),                 # 带了 account 就按个人算，不管哪个模块
                ("/api/v2/assistant/ask", (), (), True)]
    public = [("/api/v2/holdings/meta", (), (), False), ("/api/v2/holdingsX", (), (), False), ("/api/v2/premarket/latest", (), (), False),
              ("/api/v2/premarket/meta", ("x",), ("accept",), False), ("/api/v2/postmarket/2026-10-23", (), (), False), ("/api/v2/postmarket/arena", (), (), False),
              ("/api/v2/pillars/2026-10-23", (), (), False), ("/api/v2/regime-v4/meta", (), (), False), ("/api/v2/arena/runs", (), (), False),
              ("/api/v2/assistant/ask", (), (), False), ("/api/v2/assistant/budget", (), (), True), ("/api/health", (), (), False),
              ("/api/ledger/formal_100w/positions", (), (), False)]
    for case in personal:
        assert ng.is_personal(*case), case
    for case in public:
        assert not ng.is_personal(*case), case
    for body, want in (({"question": "q"}, False), ({"include_holdings": False}, False), ({"include_holdings": True}, True), ({"account": "主账户"}, True),
                       ({"account": ""}, True), ({"include_holdings": "yes"}, False), ({"account": None}, False), ([1], False), (None, False)):
        assert ng.asks_for_holdings(body) is want, body


def test_blocked_only_after_an_entry_point_tried_and_the_process_is_still_dumpable(monkeypatch):
    for attempted, off, want in ((None, False, False), (None, True, False), (True, True, False), (False, True, False),
                                 (False, False, True), (True, False, True)):       # 最后一种：启动时关掉了，后来又变回可转储
        monkeypatch.setattr(nodump, "_attempted", attempted)
        monkeypatch.setattr(nodump, "is_off", lambda off=off: off)
        assert ng.blocked() is want, (attempted, off)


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
            ("POST", "/api/v2/assistant/ask", {"json": {"question": "q", "account": "主账户"}, "headers": LOCAL})]
PUBLIC = [("GET", "/api/v2/holdings/meta", {}), ("GET", "/api/v2/pillars/2026-10-23", {}), ("GET", "/api/v2/premarket/2026-10-23", {}),
          ("GET", "/api/v2/postmarket/2026-10-23", {}), ("POST", "/api/v2/assistant/ask", {"json": {"question": "q"}, "headers": LOCAL}),
          ("POST", "/api/v2/assistant/ask", {"json": {"question": "q", "include_holdings": False}, "headers": LOCAL})]


def _state(monkeypatch, attempted, off):
    monkeypatch.setattr(nodump, "_attempted", attempted)
    monkeypatch.setattr(nodump, "is_off", lambda: off)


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
    assert calls == ["pillars", "premarket", "postmarket", "ask", "ask"]
    _state(monkeypatch, True, False)                                      # 启动时关掉了，后来又变回可转储：照样拒绝（现查）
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


# ---------------------------------------------------------------------------- 子进程：真的 main()、真的 prctl
def run_py(code: str, tmp_path: Path, extra_env: dict | None = None) -> list[str]:
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "PYTHONPATH": str(REPO), "PYTHONDONTWRITEBYTECODE": "1",
           "QM_V2_HOLDINGS_DB": str(tmp_path / "absent.sqlite")} | (extra_env or {})
    r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, cwd=tmp_path, timeout=55)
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


def test_gate_module_is_small_and_has_no_output():
    src = (REPO / "quantmind/v2/nodump_gate.py").read_text(encoding="utf-8")
    assert [x for x in src.splitlines() if x.startswith(("import ", "from "))] == ["from __future__ import annotations", "from quantmind.common import nodump"]
    assert "print(" not in src and "logging" not in src
    assert not (REPO / "quantmind/v2/nodump.py").exists() or "from quantmind.common.nodump import" in (REPO / "quantmind/v2/nodump.py").read_text(encoding="utf-8")
