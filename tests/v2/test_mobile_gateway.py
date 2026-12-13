"""手机网关（APP-B2）：认证、按树判权限、读快照、写动作和回执、配对、吊销.

全部用临时目录里的合成产物和临时账本；设备密钥和 TLS 证书在测试里现造，放在临时目录，不在仓库里。
沿用导出测试的文件审计钩子：每个测试结束都确认没有打开、列出或创建过个人目录。
契约测试（《接口与权限契约》第 7 节）1、4、5、6、7、8、10、12 在本文件里各有对应，名字里带编号。
"""
from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import secrets
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time as _time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import shm_guard
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from test_decision_users import rewrite
from test_mobile_export import (
    CANARY,
    DAYS,
    LATER,
    NEXT,
    NOW,
    D,
    _touched,
    _w,
    _writes,
    export,
    freeze_event,
    make_world,
)

from quantmind.v2.decision_ledger import users as us
from quantmind.v2.decision_ledger.chain import Chain, ChainError, DuplicateKeyError
from quantmind.v2.decision_ledger.freeze import make_item
from quantmind.v2.decision_ledger.timing import Calendar, parse_ts
from quantmind.v2.mobile_export import build
from quantmind.v2.mobile_export.sources import read_chain
from quantmind.v2.mobile_gw import __main__ as gwmain
from quantmind.v2.mobile_gw import app as gwapp
from quantmind.v2.mobile_gw.__main__ import check_host
from quantmind.v2.mobile_gw.app import Config, Gateway, Request, sign
from quantmind.v2.mobile_gw.chainindex import FREEZE_KEEP, ChainIndex
from quantmind.v2.mobile_gw.state import State, StateError

REPO = Path(__file__).resolve().parents[2]
PO = [f"{D}:paper_orders:600000.SH:buy", f"{D}:paper_orders:000001.SZ:sell"]
CARD = f"card:{D}:paper_orders"
CLI_KEYS = {"kind", "item_id", "decision_date", "did", "falsify", "fraction", "note", "act_deadline", "late", "schema", "seq", "recorded_at", "prev_hash",
            "hash"}


@pytest.fixture(autouse=True)
def no_personal_dir():
    _touched.clear()
    yield
    assert _touched == []


def pub_b64(key) -> str:
    return base64.b64encode(key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)).decode()


class Env:
    """一个配好对的网关。clock 可以拨。"""

    def __init__(self, tmp: Path, world=None, **cfg):
        self.world = world or make_world(tmp)
        export(self.world)
        self.now = [NOW]
        self.state = State(tmp / "state/qm-mobile")
        self.gw = Gateway(Config(snapshots=self.world.out_root, ledger_dir=self.world.ledger_dir, state=self.state, clock=lambda: self.now[0],
                                 **{"write_per_min": 1000, "read_per_min": 100000, "pair_per_hour": 1000, **cfg}))
        self.latest = json.loads((self.world.out_root / "latest.json").read_bytes())
        self.g = f"/m/v1/sync/g/{D}/{self.latest['generation']}"
        self.owner = self.pair("u01")

    def pair(self, uid: str) -> dict:
        key = ec.generate_private_key(ec.SECP256R1())
        code = self.state.new_pairing_code(uid, self.now[0])
        gate = {"x-qm-gate": self.gw.cfg.gate} if self.gw.cfg.gate else {}
        r = self.gw.handle(Request("POST", "/m/v1/pair", gate, json.dumps({"code": code, "pub": pub_b64(key), "name": "测试机"}).encode()))
        assert r.status == 200, r.body
        return {"id": json.loads(r.body)["data"]["device_id"], "key": key}

    def add_user(self, uid: str, research: bool) -> dict:
        _w(self.state.root / "users.json", self.state.users() | {uid: {"role": "member", "research": research}})
        return self.pair(uid)

    def call(self, method: str, target: str, body=None, dev="owner", *, headers=None, ts=None, nonce=None, raw=None, sig=None):
        b = raw if raw is not None else (b"" if body is None else json.dumps(body, ensure_ascii=False).encode())
        h = dict(headers or {})
        d = self.owner if dev == "owner" else dev
        if d is not None:
            ts = ts or str(int(self.now[0].timestamp()))
            nonce = nonce or secrets.token_hex(12)
            h |= {"x-qm-device": d["id"], "x-qm-ts": ts, "x-qm-nonce": nonce, "x-qm-sig": sig or sign(d["key"], method, target, ts, nonce, b)}
        r = self.gw.handle(Request(method, target, h, b))
        try:
            r.json = json.loads(r.body)
        except ValueError:
            r.json = None
        return r

    def refs(self) -> dict:
        rows = Chain(self.world.ledger_dir).read()
        return {r["section"]: r["hash"][:16] for r in rows if r["kind"] == "freeze" and r["status"] == "ok"}

    def action(self, item_id=None, dev="owner", **kw):
        sec = kw.pop("section", "paper_orders")
        body = {"idem": secrets.token_hex(16), "item_id": item_id or PO[0], "view_ref": {"ref_kind": "freeze", "ref": self.refs()[sec]}, "did": "照做",
                "client": "a1.0.0"} | kw
        return self.call("POST", "/m/v1/me/actions", body, dev)

    def actions_on_chain(self) -> list[dict]:
        return [r for r in Chain(self.world.ledger_dir).read() if r["kind"] == "user_action"]


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


# ---------------------------------------------------------------------------- 契约测试 1：权限矩阵
ROUTES = [
    ("GET", "/m/v1/sync/latest", None, (200, 200, 200)),
    ("GET", "{g}/index.json", None, (200, 403, 403)),
    ("GET", "{g}/judge/manifest.json", None, (200, 200, 200)),
    ("GET", "{g}/judge/status.json", None, (200, 200, 200)),
    ("GET", "{g}/research/manifest.json", None, (200, 403, 200)),
    ("GET", "{g}/research/candidates.json", None, (200, 403, 200)),
    ("GET", "{g}/ops/manifest.json", None, (200, 403, 403)),
    ("GET", "{g}/ops/health.json", None, (200, 403, 403)),
    ("GET", "{g}/me/today.json", None, (200, 404, 404)),            # 成员没有自己的树；拿不到站长的
    ("POST", "/m/v1/me/seen", "seen", (200, 403, 403)),
    ("POST", "/m/v1/me/actions", "action", (200, 403, 403)),
    ("GET", "/m/v1/me/chain/head", None, (200, 200, 200)),
    ("GET", "/m/v1/me/review_attribution.json", None, (200, 403, 403)),      # C14（D1 事后改动 31.3）：只给站长；没配持仓目录时站长拿到 missing
    ("POST", "/m/v1/owner/devices/d000000000000/revoke", None, (404, 403, 403)),      # 站长：有权限，设备不存在
]


def test_c1_permission_matrix(tmp_path):
    e = Env(tmp_path)
    off, on = e.add_user("u02", False), e.add_user("u03", True)
    gone = e.pair("u01")
    assert e.state.revoke(gone["id"], NOW)
    ref = e.refs()["paper_orders"]
    bodies = {"seen": {"ref_kind": "freeze", "ref": ref, "item_id": PO[0], "client": "a1"},
              "action": {"item_id": PO[0], "view_ref": {"ref_kind": "freeze", "ref": ref}, "did": "照做", "client": "a1"}}
    for method, target, kind, want in ROUTES:
        target = target.format(g=e.g)
        for who, dev, code in (("站长", "owner", want[0]), ("成员·研究层关", off, want[1]), ("成员·研究层开", on, want[2])):
            body = None if kind is None else bodies[kind] | ({"idem": secrets.token_hex(16)} if kind == "action" else {})
            r = e.call(method, target, body, dev)
            assert r.status == code, (who, method, target, r.status, r.body[:200])
        body = None if kind is None else bodies[kind] | ({"idem": secrets.token_hex(16)} if kind == "action" else {})
        r = e.call(method, target, body, None)
        assert r.status == 401 and r.json["code"] == "unauthenticated", (method, target)
        r = e.call(method, target, body, gone)
        assert r.status == 401 and r.json["code"] == "revoked", (method, target)
    assert len(e.actions_on_chain()) == 1                               # 整张矩阵里只有站长那一次写进了账本


def test_member_never_sees_owner_tree_or_ops(tmp_path):
    e = Env(tmp_path)
    m = e.add_user("u02", True)
    for t in ("/users/u01/today.json", "/users/u01/manifest.json", "/me/../users/u01/today.json", "/me/..%2Fusers%2Fu01/today.json", "/ops/ledger.json"):
        assert e.call("GET", e.g + t, None, m).status in (403, 404), t
    r = e.call("GET", "/m/v1/sync/latest", None, m)
    assert r.json["data"]["last_export"] is None                       # 运维信息只给站长


# ---------------------------------------------------------------------------- 认证
def test_signature_replay_clock_and_tamper(env):
    e = env
    ts, nonce = str(int(NOW.timestamp())), secrets.token_hex(12)
    assert e.call("GET", "/m/v1/sync/latest", ts=ts, nonce=nonce).status == 200
    r = e.call("GET", "/m/v1/sync/latest", ts=ts, nonce=nonce)
    assert r.status == 401 and r.json["code"] == "replay"
    r = e.call("GET", "/m/v1/sync/latest", ts=str(int(NOW.timestamp()) - 301))
    assert r.status == 401 and r.json["code"] == "clock"
    good = sign(e.owner["key"], "GET", "/m/v1/sync/latest", ts, "ab" * 12, b"")
    assert e.call("GET", "/m/v1/me/chain/head", ts=ts, nonce="ab" * 12, sig=good).status == 401          # 签的是别的路径
    other = ec.generate_private_key(ec.SECP256R1())
    assert e.call("GET", "/m/v1/sync/latest", dev={"id": e.owner["id"], "key": other}).status == 401     # 别人的密钥
    body = {"ref_kind": "freeze", "ref": e.refs()["paper_orders"], "item_id": PO[0], "client": "a1"}
    sig = sign(e.owner["key"], "POST", "/m/v1/me/seen", ts, "cd" * 12, json.dumps(body).encode())
    r = e.call("POST", "/m/v1/me/seen", body | {"item_id": PO[1]}, ts=ts, nonce="cd" * 12, sig=sig)
    assert r.status == 401 and e.state.rows("receipts.jsonl") == []                                       # 改过内容的请求
    for h in ({"x-qm-device": "d000000000000"}, {"x-qm-sig": "!!"}, {"x-qm-nonce": "zz"}, {"x-qm-ts": "now"}):
        r = e.gw.handle(Request("GET", "/m/v1/sync/latest", {"x-qm-device": e.owner["id"], "x-qm-ts": ts, "x-qm-nonce": "ef" * 12, "x-qm-sig": "AAAA"} | h))
        assert r.status == 401


def test_pairing_rules(tmp_path):
    e = Env(tmp_path)
    key = ec.generate_private_key(ec.SECP256R1())

    def pair(code, pub=None, **kw):
        return e.gw.handle(Request("POST", "/m/v1/pair", {}, json.dumps({"code": code, "pub": pub or pub_b64(key)} | kw).encode()))
    code = e.state.new_pairing_code("u01", NOW)
    assert code not in (e.state.root / "pairing.json").read_text()                   # 磁盘上只有哈希
    assert pair(code, pub="AAAA").status == 422 and pair("short").status == 422 and pair(code, uid="u01").status == 422
    assert pair(code).status == 200
    assert pair(code).status == 403                                                  # 一次性
    c2 = e.state.new_pairing_code("u01", NOW)
    e.now[0] = NOW + timedelta(seconds=601)
    assert pair(c2).status == 403                                                    # 10 分钟过期
    c3 = e.state.new_pairing_code("u01", e.now[0])
    for _ in range(5):
        assert pair(secrets.token_hex(16)).status == 403
    assert pair(c3).status == 403                                                    # 错满 5 次，还有效的码一起作废
    with pytest.raises(StateError):
        e.state.new_pairing_code("u99", NOW)
    lim = Env(tmp_path / "lim", pair_per_hour=6)                                     # 夹具自己配对用掉 1 次
    for i in range(6):
        r = lim.gw.handle(Request("POST", "/m/v1/pair", {}, json.dumps({"code": secrets.token_hex(16), "pub": pub_b64(key)}).encode()))
        assert r.status == (403 if i < 5 else 429), i


def test_revoke_takes_effect_on_the_next_request(env):
    e = env
    d2 = e.pair("u01")
    assert e.call("GET", "/m/v1/sync/latest", None, d2).status == 200
    r = e.call("POST", f"/m/v1/owner/devices/{d2['id']}/revoke")
    assert r.status == 200 and r.json["data"]["revoked"] is True
    r = e.call("GET", "/m/v1/sync/latest", None, d2)
    assert r.status == 401 and r.json["code"] == "revoked"
    assert e.action(dev=d2).status == 401 and e.actions_on_chain() == []
    assert e.call("GET", "/m/v1/sync/latest").status == 200                          # 别的设备不受影响


def test_rate_limits(tmp_path):
    e = Env(tmp_path, write_per_min=3, read_per_min=5)
    assert [e.call("GET", "/m/v1/me/chain/head").status for _ in range(6)] == [200] * 5 + [429]
    ref = e.refs()["paper_orders"]
    codes = [e.call("POST", "/m/v1/me/seen", {"ref_kind": "freeze", "ref": ref, "item_id": PO[0], "client": "a1"}).status for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    e.now[0] = NOW + timedelta(seconds=61)
    assert e.call("GET", "/m/v1/me/chain/head").status == 200
    assert gwapp.READ_PER_MIN == 120 and gwapp.WRITE_PER_MIN == 10 and gwapp.PAIR_PER_HOUR == 5


# ---------------------------------------------------------------------------- 读快照
def test_files_are_served_as_raw_bytes_from_a_fixed_generation(env):
    e = env
    gen = e.world.out_root / "_gen" / D / e.latest["generation"]
    r = e.call("GET", e.g + "/index.json")
    assert r.body == (gen / "index.json").read_bytes() and hashlib.sha256(r.body).hexdigest() == e.latest["index_sha256"]
    index = r.json
    for tree, sub in (("judge", "judge"), ("research", "research"), ("ops", "ops"), ("me", "users/u01")):
        mb = e.call("GET", f"{e.g}/{tree}/manifest.json")
        assert mb.status == 200 and hashlib.sha256(mb.body).hexdigest() == index["trees"][sub]["manifest_sha256"]
        for f in mb.json["files"]:
            r = e.call("GET", f"{e.g}/{tree}/{f['path']}")
            assert r.body == (gen / sub / f["path"]).read_bytes() and hashlib.sha256(r.body).hexdigest() == f["sha256"] == r.headers["X-QM-Sha256"]
            assert "immutable" in r.headers["Cache-Control"]
    # 重新导出一代之后：旧的一代路径仍然给出旧的字节，不会半新半旧
    old = e.call("GET", e.g + "/judge/paper_summary.json").body
    pc = json.loads((e.world.data_root / "v2/paper_control" / D / "paper_control.json").read_text())
    pc["tiers"]["aum_1e5"]["account_ret"] = -0.07
    _w(e.world.data_root / "v2/paper_control" / D / "paper_control.json", pc)
    export(e.world, now=datetime(2026, 11, 6, 19, 0, tzinfo=UTC))
    assert e.call("GET", e.g + "/judge/paper_summary.json").body == old
    new = e.call("GET", "/m/v1/sync/latest").json["data"]["latest"]
    assert new["generation"] != e.latest["generation"]
    assert e.call("GET", f"/m/v1/sync/g/{D}/{new['generation']}/judge/paper_summary.json").body != old
    assert e.call("GET", f"/m/v1/sync/g/{D}/20000101T000000Z/judge/status.json").status == 404
    assert e.call("GET", e.g + "/judge/nope.json").status == 404


def test_c10_latest_tells_live_staleness_when_export_stops(env):
    """N-1、契约测试 10 情形 ①：导出不跑时，快照里的 expected_as_of 不会自己变；网关按现在的时刻另算一遍。"""
    e = env
    r = e.call("GET", "/m/v1/sync/latest")
    assert r.json["status"] == "ok" and r.json["data"]["now"] == {
        "expected_as_of": D, "due_at": "2026-11-07T04:30:00.000000+08:00", "behind": False, "overdue": False, "stale_trading_days": 0,
        "calendar_through": DAYS[-1]}
    assert r.json["data"]["latest"] == e.latest and r.headers["Cache-Control"] == "no-store"
    e.now[0] = datetime(2026, 11, 9, 8, 0, tzinfo=UTC)                    # 北京 11-09 16:00：收盘了，但还没到悉尼次日 07:30
    r = e.call("GET", "/m/v1/sync/latest")
    assert r.json["status"] == "ok" and r.json["data"]["now"]["expected_as_of"] == NEXT
    assert r.json["data"]["now"]["behind"] is True and r.json["data"]["now"]["overdue"] is False
    e.now[0] = datetime(2026, 11, 9, 20, 31, tzinfo=UTC)                  # 悉尼 11-10 07:31：过了应到时刻，导出还是没来
    r = e.call("GET", "/m/v1/sync/latest")
    assert r.json["status"] == "stale" and r.json["reason"] == f"应为 {NEXT}，现为 {D}" and r.json["data"]["now"]["overdue"] is True
    e.now[0] = LATER + timedelta(days=3)                                  # 落后不止一个交易日：不用等当天的应到时刻
    r = e.call("GET", "/m/v1/sync/latest")
    assert r.json["status"] == "stale" and r.json["data"]["now"]["stale_trading_days"] >= 4
    assert parse_ts(r.json["data"]["now"]["due_at"]) > e.now[0]
    snap = json.loads(e.call("GET", e.g + "/judge/status.json").body)
    assert snap["status"] == "ok" and snap["expected_as_of"] == D          # 旧快照仍然自称没问题：所以必须有上面那一层


def test_c10_states_never_500(tmp_path):
    w = make_world(tmp_path)
    st = State(tmp_path / "state")
    gw = Gateway(Config(snapshots=w.out_root, ledger_dir=w.ledger_dir, state=st, clock=lambda: NOW))
    e = Env.__new__(Env)
    e.world, e.now, e.state, e.gw = w, [NOW], st, gw
    e.owner = e.pair("u01")
    r = e.call("GET", "/m/v1/sync/latest")                                # 还没有任何快照
    assert r.status == 200 and r.json["status"] == "missing" and r.json["data"]["latest"] is None
    assert e.call("GET", f"/m/v1/sync/g/{D}/20261106T180000Z/judge/status.json").status == 404
    ref = Chain(w.ledger_dir).read()[0]["hash"][:16]
    body = {"idem": secrets.token_hex(16), "item_id": PO[0], "view_ref": {"ref_kind": "freeze", "ref": ref}, "did": "照做", "client": "a1"}
    r = e.call("POST", "/m/v1/me/actions", body)                          # 没有快照日历也能记：截止时刻用冻结事件自己记的下一交易日
    assert r.status == 200 and Chain(w.ledger_dir).read()[-1]["act_deadline"] == "2026-11-09T15:00:00.000000+08:00"
    export(w)
    assert e.call("POST", "/m/v1/me/actions", body).json["data"]["replay"] is True
    stj = json.loads((w.ledger_dir / "status.json").read_text())
    _w(w.ledger_dir / "status.json", stj | {"chain": {"verify_ok": False}})
    r = e.call("POST", "/m/v1/me/actions", body | {"idem": secrets.token_hex(16)})
    assert r.status == 503 and r.json["code"] == "ledger"
    _w(w.ledger_dir / "status.json", stj)
    p = w.ledger_dir / "chain.jsonl"
    os.chmod(p, 0o644)
    p.write_bytes(p.read_bytes().replace("浦发银行".encode(), "浦发银航".encode()))
    for path, b in (("/m/v1/me/actions", body | {"idem": secrets.token_hex(16)}),
                    ("/m/v1/me/seen", {"ref_kind": "freeze", "ref": ref, "item_id": PO[0], "client": "a1"})):
        r = e.call("POST", path, b)
        assert r.status == 503 and r.json["code"] == "ledger" and r.json["data"] is None
    assert len([x for x in p.read_bytes().split(b"\n") if b'"user_action"' in x]) == 1


# ---------------------------------------------------------------------------- 契约测试 4、5：没有 uid 参数；不转发
def test_c4_no_uid_parameter_anywhere(tmp_path):
    e = Env(tmp_path)
    m = e.add_user("u02", True)
    for t in ("/m/v1/sync/latest?uid=u01", e.g + "/me/today.json?uid=u01", "/m/v1/me/chain/head?uid=u01", "/m/v1/me/chain/head#u01"):
        assert e.call("GET", t, None, m).status == 404, t
    ref = e.refs()["paper_orders"]
    r = e.call("POST", "/m/v1/me/seen", {"ref_kind": "freeze", "ref": ref, "item_id": PO[0], "client": "a1", "uid": "u02"})
    assert r.status == 422 and r.json["code"] == "fields" and e.state.rows("receipts.jsonl") == []
    assert e.action(uid="u01").status == 422 and e.actions_on_chain() == []
    assert e.call("GET", e.g + "/me/today.json", None, m).status == 404              # “我的”永远是已验证设备的用户：成员拿不到站长的
    assert e.call("GET", e.g + "/me/today.json").status == 200


OUTSIDE = ["/api/live_run", "/api/execute", "/api/stream/x", "/api/chat", "/api/v2/holdings/diagnosis", "/api/v2/holdings/valuation",
           "/m/v1/owner/holdings/amounts", "/m/v1/owner/holdings/positions", "/m/v1/sync/latest.json", "/m/v1/sync", "/", "/m/v1/",
           "/snapshots/latest.json", "/_gen/x", "/m/v1/sync/g/2026-11-06/x/judge/status.json", "/m/v1/proxy/http://127.0.0.1:8780/api/v2/health",
           "/m/v1/sync/g/2026-11-06/20261106T180000Z/judge/../ops/health.json", "/m/v1/sync/g/2026-11-06/20261106T180000Z/judge/status.json/",
           "/m/v1/sync/g/2026-11-06/20261106T180000Z/users/u01/today.json", "/m/v1/sync/g/2026-11-06/20261106T180000Z/judge/.salt",
           "/m/v1/sync/g/2026-11-06/20261106T180000Z/judge/%2e%2e/ops/health.json", "/m/v1/me/actions/", "/m/v1/ME/ACTIONS"]


def test_c5_no_forwarding_whitelist_only_and_nothing_read_from_disk(env):
    """契约测试 5（按没有 8780 常驻重写）：白名单之外一律 404，这时除了自己的审计日志没有碰任何文件；伪造的转发头改变不了结果。"""
    e = env
    _writes.clear()
    opened = []
    active = [True]

    def hook(ev, args):
        if not active[0]:
            return
        if ev == "open" and args and isinstance(args[0], (str, bytes, os.PathLike)):
            opened.append(os.fsdecode(args[0]))
        if ev in ("socket.connect", "socket.getaddrinfo", "socket.sendto", "subprocess.Popen", "os.system", "os.exec", "os.posix_spawn"):
            opened.append("!" + ev)
    sys.addaudithook(hook)
    try:
        for t in OUTSIDE:
            for method in ("GET", "POST", "PUT", "DELETE"):
                for dev in ("owner", None):
                    r = e.call(method, t, None, dev)
                    assert r.status == 404 and r.json["data"] is None, (method, t, r.status)
        assert opened and all(p.startswith(str(e.state.root)) for p in opened), [p for p in opened if not p.startswith(str(e.state.root))][:3]
        del opened[:]
        # 正常请求全程也没有对外连接、没有起子进程
        e.call("GET", "/m/v1/sync/latest")
        e.call("GET", e.g + "/judge/status.json")
        assert e.action(CARD).status == 200
        assert not [p for p in opened if p.startswith("!")]
    finally:
        active[0] = False           # 钩子摘不掉；让它之后不再记东西
    forged = {"x-forwarded-for": "127.0.0.1", "x-real-ip": "127.0.0.1", "x-qm-local": "1", "host": "127.0.0.1:8780", "origin": "http://localhost:5173",
              "forwarded": "for=127.0.0.1"}
    for t in ("/m/v1/sync/latest", e.g + "/ops/health.json", "/m/v1/me/chain/head"):
        assert e.call("GET", t, headers=forged).body == e.call("GET", t).body          # 读接口逐字节相同
    m = e.add_user("u02", False)
    for t in (e.g + "/ops/health.json", e.g + "/research/candidates.json"):
        assert e.call("GET", t, None, m, headers=forged).status == 403                 # 鉴权结果不变
    assert e.call("GET", "/m/v1/sync/latest", None, None, headers=forged).status == 401
    for p in (REPO / "quantmind/v2/mobile_gw").glob("*.py"):                           # 进程里没有任何 HTTP 客户端
        imports = [x for x in p.read_text(encoding="utf-8").splitlines() if x.lstrip().startswith(("import ", "from "))]
        for bad in ("http.client", "urllib", "requests", "httpx", "socket", "pandas", "pyarrow", "numpy", "holdings", "fastapi", "subprocess",
                    "quantmind.v2.api", "quantmind.v2.mobile_export.build", "exits", "assistant"):
            # C17 事后改动 1：只有 ask.py 允许在函数体内懒加载 quantmind.v2.assistant；其余文件和顶层一律禁止
            if bad == "assistant" and p.name == "ask.py":
                assert not [x for x in imports if bad in x and (not x.startswith(" ") or "quantmind.v2.assistant" not in x)], (p.name, bad)
                continue
            assert not [x for x in imports if bad in x], (p.name, bad)
        assert "create_connection" not in p.read_text(encoding="utf-8")


def test_gate_header_when_configured(tmp_path):
    e = Env(tmp_path, gate="g-" + "7" * 20)
    assert e.call("GET", "/m/v1/sync/latest").status == 404 and e.call("GET", "/m/v1/sync/latest", None, None).status == 404
    assert e.call("GET", "/m/v1/sync/latest", headers={"x-qm-gate": "g-" + "7" * 20}).status == 200
    assert e.call("GET", "/m/v1/sync/latest", headers={"x-qm-gate": "wrong"}).status == 404


# ---------------------------------------------------------------------------- 契约测试 6：时刻只由服务器定
def test_c6_time_fields_are_refused_and_timing_is_server_side(env):
    e = env
    for k in ("recorded_at", "ts", "time", "late", "timing", "act_deadline", "decision_date", "date"):
        r = e.action(**{k: "2026-11-06T10:00:00+08:00"})
        assert r.status == 422 and r.json["code"] == "fields", k
    assert e.actions_on_chain() == []
    r = e.action()                                                         # 北京 11-07 02:00
    assert r.json["data"]["timing"] == "结果可见前" and r.json["data"]["recorded_at"] == "2026-11-07T02:00:00.000000+08:00"
    e.now[0] = datetime(2026, 11, 9, 2, 0, tzinfo=UTC)                     # 北京 11-09 10:00：开盘后、收盘前
    r = e.action(PO[1])
    assert r.json["data"]["timing"] == "结果可见后"
    e.now[0] = datetime(2026, 11, 9, 7, 0, 1, tzinfo=UTC)                  # 北京 11-09 15:00:01：过了截止
    r = e.action(PO[1])
    assert r.status == 200 and r.json["data"]["timing"] == "late"
    acts = e.actions_on_chain()
    assert [a["late"] for a in acts] == [False, False, True] and all(a["act_deadline"] == "2026-11-09T15:00:00.000000+08:00" for a in acts)
    # 手机自己的时钟只用来防重放，决定不了记录时刻：差得太远的请求直接不认
    r = e.call("GET", "/m/v1/me/chain/head", ts=str(int(datetime(2026, 11, 6, 12, 0, tzinfo=UTC).timestamp())))
    assert r.status == 401 and r.json["code"] == "clock"
    assert Chain(e.world.ledger_dir).verify(Calendar(DAYS))["ok"]          # 账本自己的校验（含 late 复核）通过


# ---------------------------------------------------------------------------- 契约测试 7：幂等
def test_c7_same_idem_submitted_five_times_concurrently_writes_once(env):
    e = env
    for target, n in ((PO[0], 1), (CARD, 2)):
        idem = secrets.token_hex(16)
        before = len(e.actions_on_chain())
        out = []

        def go(target=target, idem=idem, out=out):
            out.append(e.action(target, idem=idem))
        ts = [threading.Thread(target=go) for _ in range(5)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        assert [r.status for r in out] == [200] * 5
        assert len(e.actions_on_chain()) == before + n
        assert len({(r.json["data"]["seq"], r.json["data"]["hash"], r.json["data"]["recorded_at"]) for r in out}) == 1
        assert sorted(r.json["data"]["replay"] for r in out) == [False, True, True, True, True]
    idem = secrets.token_hex(16)
    assert e.action(idem=idem).status == 200
    r = e.action(idem=idem, did="不照做")                                   # 同一个编号、不同的内容
    assert r.status == 409 and r.json["code"] == "idem"
    for bad in ("abc", "A" * 32, secrets.token_urlsafe(16), "0" * 31, 12, None):
        assert e.action(idem=bad).status == 422


# ---------------------------------------------------------------------------- 契约测试 8：回执
def test_c8_receipts(env):
    e = env
    ref = e.refs()

    def seen(item, r=None, kind="freeze", **kw):
        return e.call("POST", "/m/v1/me/seen", {"ref_kind": kind, "ref": r or ref["paper_orders"], "item_id": item, "client": "a1.0.0"} | kw)
    assert seen(PO[0], "0" * 16).status == 422                              # 不存在的版本
    assert seen(PO[0], ref["premarket"]).status == 422                      # 条目不属于那条冻结事件
    assert seen(f"{D}:premarket:600109.SH:candidate").status == 422
    assert seen(f"{D}:paper_orders:999999.SH:buy").status == 422
    assert seen(PO[0], kind="view").status == 422 and seen("pv:0123456789abcdef:0123456789abcdef").status == 422
    assert seen(PO[0], dwell_ms=1500).status == 422                         # 不收停留时长
    assert e.state.rows("receipts.jsonl") == []
    r1 = seen(PO[0])
    assert r1.status == 200 and r1.json["data"]["first"] is True and r1.json["data"]["where"] == "网关日志"
    e.now[0] = NOW + timedelta(minutes=5)
    r2 = seen(PO[0])
    assert r2.json["data"] == r1.json["data"] | {"first": False}            # 同一版本的同一张卡只记第一次，时刻不变
    rows = e.state.rows("receipts.jsonl")
    assert len(rows) == 1 and set(rows[0]) == {"rid", "uid", "device", "ref_kind", "ref", "item_id", "decision_date", "client", "recorded_at"}
    assert e.action(PO[0]).json["data"]["seen"] is True
    assert e.action(PO[1]).json["data"]["seen"] is False                    # 没有回执的动作照样写入
    assert seen(CARD).status == 200                                         # 合并卡：一张卡一条
    assert e.action(PO[1]).json["data"]["seen"] is True                     # 条目级没有时认卡片级的
    assert e.action(CARD).json["data"]["seen"] is True
    assert seen(f"card:{D}:premarket", ref["premarket"]).status == 422      # 这一段没有合并卡
    assert len(e.state.rows("receipts.jsonl")) == 2


# ---------------------------------------------------------------------------- 合并卡（N-3，增补 W13.2、W14.5、W14.7、W14.8）
def test_merged_card_expands_on_the_server(env):
    e = env
    r = e.action(CARD, confidence="高", falsify_code="below_ma20")
    d = r.json["data"]
    assert r.status == 200 and d["n"] == 2 and [x["item_id"] for x in d["items"]] == PO
    acts = e.actions_on_chain()
    frozen = next(x for x in Chain(e.world.ledger_dir).read() if x["kind"] == "freeze" and x.get("section") == "paper_orders" and x["status"] == "ok")
    assert [a["item_id"] for a in acts] == [it["item_id"] for it in frozen["items"]]          # 条目清单取自服务器上的冻结事件
    for a in acts:
        assert set(a) == CLI_KEYS and a["did"] == "照做"                                       # 退路期间：与命令行写出的事件一模一样，没有新字段
    assert d["seq"] == acts[0]["seq"] and d["hash"] == acts[0]["hash"][:8] and d["items"][1]["seq"] == acts[1]["seq"]
    log = e.state.rows("actions.jsonl")
    assert [x["t"] for x in e.state.rows("actions.jsonl")] == ["intent", "done", "intent", "done"]      # 先记“准备写”，再写链，再记结果
    log = [x for x in log if x["t"] == "done"]
    assert [x["card"] for x in log] == [CARD, CARD] and [x["i"] for x in log] == [0, 1] and log[0]["confidence"] == "高"
    assert log[0]["falsify_code"] == "below_ma20" and log[0]["view_ref"]["ref"] == e.refs()["paper_orders"]
    for extra in ({"items": PO}, {"card_id": CARD}, {"batch": {"n": 1}}):
        assert e.action(CARD, **extra).status == 422                                          # 客户端不发条目清单
    assert e.action(f"card:{D}:premarket", section="premarket").status == 422
    assert e.action(f"card:{D}:brain").status == 422 and e.action("card:2026-11-05:paper_orders").status == 422
    assert e.action(PO[0], section="premarket").status == 422                                 # 版本对不上
    assert len(e.actions_on_chain()) == 2
    assert Chain(e.world.ledger_dir).verify(Calendar(DAYS))["ok"]


def test_empty_merged_card_is_refused(tmp_path):
    w = make_world(tmp_path, freeze=False)
    Chain(w.ledger_dir, clock=lambda: datetime(2026, 11, 6, 17, 0, tzinfo=UTC)).append(freeze_event(Calendar(DAYS), "paper_orders", []))
    e = Env(tmp_path, world=w)
    r = e.action(CARD)
    assert r.status == 422 and r.json["code"] == "empty_card"
    r = e.call("POST", "/m/v1/me/seen", {"ref_kind": "freeze", "ref": e.refs()["paper_orders"], "item_id": CARD, "client": "a1"})
    assert r.status == 422 and e.actions_on_chain() == [] and e.state.rows("receipts.jsonl") == []


def test_half_written_batch_is_completed_on_replay_without_duplicates(env, monkeypatch):
    e = env
    real = Chain.append
    n = []

    def flaky(self, event, **kw):
        if event.get("kind") == "user_action":
            n.append(1)
            if len(n) == 2:
                raise OSError("磁盘满了 987654.32")
        return real(self, event, **kw)
    monkeypatch.setattr(Chain, "append", flaky)
    idem = secrets.token_hex(16)
    r = e.action(CARD, idem=idem)
    assert r.status == 500 and b"987654" not in r.body and r.json["code"] == "OSError"        # 出错不带内容
    assert len(e.actions_on_chain()) == 1
    r = e.action(CARD, idem=idem)
    assert r.status == 200 and r.json["data"]["n"] == 2 and r.json["data"]["replay"] is False
    acts = e.actions_on_chain()
    assert len(acts) == 2 and len({a["item_id"] for a in acts}) == 2
    assert e.action(CARD, idem=idem).json["data"]["replay"] is True and len(e.actions_on_chain()) == 2


def test_action_validation_and_text_gate(env):
    e = env
    bad = [{"did": "followed"}, {"did": "照做", "fraction": 0.5}, {"did": "部分照做", "fraction": 1.5}, {"did": "部分照做", "fraction": True},
           {"falsify_code": "lag_pool_20d"}, {"confidence": "很高"}, {"client": "a b"}, {"client": None}, {"note": 12},
           {"view_ref": {"ref_kind": "freeze", "ref": "xyz"}}, {"view_ref": "x"}, {"view_ref": {"ref_kind": "freeze", "ref": "0" * 16, "x": 1}}]
    for kw in bad:
        assert e.action(**kw).status == 422, kw
    assert e.action("pv:0123456789abcdef:0123456789abcdef").json["code"] == "not_yet"
    for text in ("成本 30万元 以下再说", "买了 5000 股", "账户还有 987654.32"):
        for k in ("note", "falsify"):
            r = e.action(**{k: text})
            assert r.status == 422 and r.json["code"] == "text" and r.json["reason"] == gwapp.TEXT_REFUSED
            assert text.encode() not in r.body and "987654" not in r.body.decode()             # 不回显被拒的内容
    assert e.call("POST", "/m/v1/me/actions", raw=b"[1]").status == 422 and e.call("POST", "/m/v1/me/actions", raw=b"{").status == 422
    assert e.call("POST", "/m/v1/me/actions", raw=b"{" + b" " * 9000 + b"}").status == 413
    assert e.actions_on_chain() == []
    r = e.action(did="部分照做", fraction=0.5, falsify="跌破 20 日线就认错", note="先做一半", confidence="中", falsify_code="below_ma20")
    assert r.status == 200
    a = e.actions_on_chain()[0]
    assert (a["did"], a["fraction"], a["falsify"], a["note"]) == ("部分照做", 0.5, "跌破 20 日线就认错", "先做一半")
    assert e.call("GET", "/m/v1/me/chain/head").json["data"] == {"main": {"seq": a["seq"], "hash": a["hash"]}, "gateway_log": {"n_actions": 1, "n_receipts": 0, "incomplete_batches": 0, "unreadable_lines": 0, "repairs": 0}}


# ---------------------------------------------------------------------------- 日志、金丝雀
def test_c2_canary_and_audit_log_contents(tmp_path):
    e = Env(tmp_path)
    m = e.add_user("u02", True)
    bodies = []
    for dev in (m, "owner"):
        for method, target, kind, _ in ROUTES:
            target = target.format(g=e.g)
            r = e.call(method, target + ("" if method == "POST" else ""), None if kind is None else {"client": "a1"}, dev)
            bodies.append(r.body)
        for t in ("judge/regime.json", "judge/paper_summary.json", "judge/calendar.json", "research/paper_orders.json", "research/brain.json",
                  "research/veto_summary.json", "ops/ledger.json"):
            bodies.append(e.call("GET", f"{e.g}/{t}", None, dev).body)
    e.action(CARD, note="先看一周")
    e.call("GET", "/m/v1/sync/latest?secret=987654.32")
    e.call("POST", "/m/v1/me/actions", {"note": "金丝雀账户甲"}, m)
    blob = b"".join(bodies) + b"".join(p.read_bytes() for p in e.state.root.iterdir() if p.is_file())
    for c in CANARY:
        assert c.encode() not in blob, c
    audit = e.state.rows("audit.jsonl")
    assert len(audit) > 40
    for a in audit:
        assert set(a) == {"at", "device", "uid", "route", "method", "status", "bytes"}
        assert a["route"] in {"-", "pair", "sync/latest", "sync/g/index", "sync/g/file", "me/seen", "me/actions", "me/chain/head", "owner/devices/revoke",
                              "me/review_attribution"}                     # C14：只记路由名，不记文件内容
    text = (e.state.root / "audit.jsonl").read_text()
    for word in ("secret", "先看一周", D, "paper_orders", "candidates", "?"):
        assert word not in text, word                                       # 不记查询串、请求体、文件名
    assert (e.state.root / "audit.jsonl").stat().st_mode & 0o777 == 0o600 and e.state.root.stat().st_mode & 0o777 == 0o700
    assert "pub" in (e.state.root / "devices.json").read_text() and "PRIVATE" not in (e.state.root / "devices.json").read_text()


def test_state_dir_and_listen_address_rules(tmp_path):
    with pytest.raises(StateError):
        State(tmp_path / ".local/share/quantmind/gw")
    for ok in ("127.0.0.1", "100.76.31.31"):                            # D7：本机和 tailnet 缺省允许
        check_host(ok)
    for lan in ("192.168.1.20", "10.0.0.5"):                              # 局域网要显式 --allow-lan（完整的表在 test_mobile_gw_transport.py）
        with pytest.raises(ValueError):
            check_host(lan)
        check_host(lan, True)
    for bad in ("0.0.0.0", "8.8.8.8", "::", "::1", "1.1.1.1"):          # 只支持 IPv4：::1 也拒绝（Judge GW-D7 P3-5）
        with pytest.raises(ValueError):
            check_host(bad, True)
    with pytest.raises(ValueError):
        check_host("example.com")


# ---------------------------------------------------------------------------- 契约测试 12、内存、TLS：真的起一个进程
def _selfsigned(d: Path) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "qmm-test")])
    import ipaddress
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(datetime.now(UTC) - timedelta(minutes=5)).not_valid_after(datetime.now(UTC) + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True).sign(key, hashes.SHA256()))
    c, k = d / "cert.pem", d / "key.pem"
    c.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    k.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    os.chmod(k, 0o600)
    return c, k


def test_c12_c13_real_process_tls_memory_and_no_personal_dir(tmp_path):
    """起一个真的网关进程（带 TLS，证书在临时目录）：连续 200 次同步加若干次写之后，常驻内存低于 120 MB；

    进程里没有 pandas、pyarrow、接口模块、持仓库；审计钩子没有记到个人目录。
    """
    e = Env(tmp_path)                                    # 只用它造数据和配对；真正被测的是下面的子进程
    cert, key = _selfsigned(tmp_path)
    report = tmp_path / "report.json"
    code = """
import json, sys, threading
touched = []
def hook(ev, args):
    if ev in ("open", "os.mkdir", "os.listdir", "os.scandir", "os.rename", "os.remove", "os.symlink", "sqlite3.connect") and args \
            and ".local/share/quantmind" in str(args[0]):
        touched.append([ev, str(args[0])])
    if ev in ("socket.connect", "subprocess.Popen", "os.system"):
        touched.append([ev, ""])
sys.addaudithook(hook)
from quantmind.v2.mobile_gw.__main__ import config_from_env, serve
from quantmind.v2.mobile_gw.app import Gateway
srv = serve(Gateway(config_from_env()), "127.0.0.1", 0, sys.argv[1], sys.argv[2])
print(srv.server_address[1], flush=True)
t = threading.Thread(target=srv.serve_forever, daemon=True); t.start()
sys.stdin.read()
rss = int(next(x for x in open("/proc/self/status") if x.startswith("VmRSS")).split()[1])
hwm = int(next(x for x in open("/proc/self/status") if x.startswith("VmHWM")).split()[1])
bad = sorted(m for m in sys.modules if m.split(".")[0] in ("pandas", "pyarrow", "numpy", "fastapi", "sqlite3", "requests", "httpx", "torch")
             or m.startswith(("quantmind.v2.holdings", "quantmind.v2.api", "quantmind.v2.exits", "quantmind.v2.assistant", "urllib.request")))
json.dump({"rss_kb": rss, "hwm_kb": hwm, "bad": bad, "touched": touched}, open(sys.argv[3], "w"))
"""
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path / "home"), "PYTHONPATH": str(REPO), "QM_MOBILE_EXPORT_ROOT": str(e.world.out_root),
           "QM_DECISION_LEDGER_DIR": str(e.world.ledger_dir), "QM_MOBILE_GW_STATE": str(e.state.root),
           "QM_MOBILE_GW_READ_PER_MIN": "100000"}                 # 这个测试量内存，不测限速
    (tmp_path / "home").mkdir()
    p = subprocess.Popen([sys.executable, "-c", code, str(cert), str(key), str(report)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env,
                         cwd=tmp_path)
    try:
        port = int(p.stdout.readline())
        ctx = ssl.create_default_context(cafile=str(cert))              # 验证证书，不关校验
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3

        def call(method, target, body=None):
            b = b"" if body is None else json.dumps(body, ensure_ascii=False).encode()
            ts, nonce = str(int(_time.time())), secrets.token_hex(12)
            h = {"X-QM-Device": e.owner["id"], "X-QM-Ts": ts, "X-QM-Nonce": nonce, "X-QM-Sig": sign(e.owner["key"], method, target, ts, nonce, b)}
            c = http.client.HTTPSConnection("127.0.0.1", port, context=ctx, timeout=20)
            c.request(method, target, body=b or None, headers=h)
            r = c.getresponse()
            out = (r.status, r.read())
            c.close()
            return out
        with pytest.raises(ssl.SSLError):                               # 不信任这张证书的客户端连不上
            c = http.client.HTTPSConnection("127.0.0.1", port, context=ssl.create_default_context(), timeout=20)
            c.request("GET", "/m/v1/sync/latest")
        old_tls = ssl.create_default_context(cafile=str(cert))          # Judge G20：只会 TLS 1.2 的客户端握不上手
        old_tls.maximum_version = ssl.TLSVersion.TLSv1_2
        with pytest.raises((ssl.SSLError, ConnectionError)):
            c = http.client.HTTPSConnection("127.0.0.1", port, context=old_tls, timeout=20)
            c.request("GET", "/m/v1/sync/latest")
            c.getresponse()
        files = ["judge/status.json", "judge/calendar.json", "judge/regime.json", "judge/paper_summary.json", "research/candidates.json",
                 "research/paper_orders.json", "ops/health.json", "ops/ledger.json", "me/today.json"]
        for i in range(200):
            st, body = call("GET", "/m/v1/sync/latest")
            assert st == 200
            st, body = call("GET", f"{e.g}/{files[i % len(files)]}")
            assert st == 200
        st, body = call("GET", e.g + "/judge/status.json")
        assert body == (e.world.out_root / "_gen" / D / e.latest["generation"] / "judge/status.json").read_bytes()
        for _ in range(20):                                             # 设想过的站长金额接口没有做：它必须是 404（C12 的金额版是 me/holdings_amounts.json）
            assert call("GET", "/m/v1/owner/holdings/amounts")[0] == 404
        ref = e.refs()["paper_orders"]
        st, body = call("POST", "/m/v1/me/actions", {"idem": secrets.token_hex(16), "item_id": CARD, "view_ref": {"ref_kind": "freeze", "ref": ref},
                                                     "did": "照做", "client": "a1.0.0"})
        assert st == 200 and json.loads(body)["data"]["n"] == 2          # 真实时钟下是 late，照样写入
        assert call("GET", "/api/live_run")[0] == 404 and call("PUT", "/m/v1/me/actions")[0] == 404
    finally:
        p.stdin.close()
        p.wait(timeout=30)
    rep = json.loads(report.read_text())
    assert rep["bad"] == [] and rep["touched"] == [], rep
    assert rep["hwm_kb"] < 120 * 1024, rep                               # 峰值都低于 120 MB，95 分位自然也低于
    assert list((tmp_path / "home").iterdir()) == []
    assert len(e.actions_on_chain()) == 2


# ============================================================================ APP-B3：用户链模式（增补 W 本身，开关打开时）
def uchain(e, uid="u01"):
    return us.user_chain(e.world.ledger_dir, uid)


def uverify(e, uid="u01"):
    return us.verify_user(e.world.ledger_dir, uid, Calendar(DAYS), main_rows=Chain(e.world.ledger_dir).read(), view_rows=[])


def test_default_mode_is_the_fallback_and_creates_no_user_chain(env):
    e = env
    assert e.gw.cfg.user_chain is False
    e.call("POST", "/m/v1/me/seen", {"ref_kind": "freeze", "ref": e.refs()["paper_orders"], "item_id": CARD, "client": "a1"})
    r = e.action(CARD)
    assert r.json["data"]["receipt_where"] == "网关日志" and r.json["data"]["batch_n"] == 2
    assert not (e.world.ledger_dir / "users").exists() and len(e.actions_on_chain()) == 2
    assert "user" not in e.call("GET", "/m/v1/me/chain/head").json["data"]


def test_w_mode_writes_seen_and_actions_to_the_user_chain(tmp_path):
    e = Env(tmp_path, user_chain=True)
    ref = e.refs()["paper_orders"]
    r = e.call("POST", "/m/v1/me/seen", {"ref_kind": "freeze", "ref": ref, "item_id": CARD, "client": "a1.0.0"})
    assert r.status == 200 and r.json["data"] == {"rid": 1, "recorded_at": "2026-11-07T02:00:00.000000+08:00", "first": True, "where": "用户链"}
    r2 = e.call("POST", "/m/v1/me/seen", {"ref_kind": "freeze", "ref": ref, "item_id": CARD, "client": "a1.0.0"})
    assert r2.json["data"] == r.json["data"] | {"first": False}
    idem = secrets.token_hex(16)
    r = e.action(CARD, idem=idem, confidence="高", falsify_code="below_ma20")
    d = r.json["data"]
    assert r.status == 200 and d["n"] == d["batch_n"] == 2 and d["seen"] is True and d["timing"] == "结果可见前" and d["receipt_where"] == "用户链"
    assert d["replay"] is False and [x["item_id"] for x in d["items"]] == PO
    rows = uchain(e).read()
    assert [x["kind"] for x in rows] == ["seen", "user_action", "user_action"] and rows[1]["batch"] == {"id": idem, "n": 2, "i": 0}
    assert rows[1]["seen_seq"] == 1 and rows[1]["confidence"] == "高" and rows[1]["client"] == "a1.0.0" and d["seq"] == 2 and d["hash"] == rows[1]["hash"][:8]
    assert e.actions_on_chain() == []                                                   # 主链一条用户动作都没有
    assert not (e.state.root / "actions.jsonl").exists() and not (e.state.root / "receipts.jsonl").exists()      # 证据在链上，不在网关日志里
    again = e.action(CARD, idem=idem, did="不照做")                                      # 重放：返回第一次的结果（W4）
    assert again.status == 200 and again.json["data"] == d | {"replay": True} and len(uchain(e).read()) == 3
    assert e.action(PO[0], did="不照做").json["data"]["seen"] is True                    # 条目级没有时认卡片级的
    head = e.call("GET", "/m/v1/me/chain/head").json["data"]
    last = uchain(e).read()[-1]
    assert head["user"] == {"seq": last["seq"], "hash": last["hash"], "readable": True, "incomplete_batches": 0} and head["main"]["seq"] == len(Chain(e.world.ledger_dir).read())
    assert uverify(e)["ok"] and Chain(e.world.ledger_dir).verify(Calendar(DAYS))["ok"]
    for bad in ({"idem": "x"}, {"did": "no"}, {"confidence": "很高"}, {"falsify_code": "x"}, {"view_ref": None}, {"note": "成本 30万元"},
                {"view_ref": {"ref_kind": "freeze", "ref": "0" * 16}}, {"uid": "u02"}, {"recorded_at": "x"}):
        assert e.action(**bad).status == 422, bad
    assert e.action(f"card:{D}:premarket", section="premarket").json["code"] == "card"
    assert len(uchain(e).read()) == 4


def test_w_mode_concurrent_same_idem_and_timing(tmp_path):
    e = Env(tmp_path, user_chain=True)
    idem, out = secrets.token_hex(16), []

    def go():
        out.append(e.action(CARD, idem=idem))
    ts = [threading.Thread(target=go) for _ in range(5)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert [r.status for r in out] == [200] * 5 and len(uchain(e).read()) == 2
    assert len({r.json["data"]["seq"] for r in out}) == 1 and sorted(r.json["data"]["replay"] for r in out) == [False, True, True, True, True]
    e.now[0] = datetime(2026, 11, 9, 2, 0, tzinfo=UTC)
    assert e.action(PO[0]).json["data"]["timing"] == "结果可见后"
    e.now[0] = datetime(2026, 11, 9, 7, 0, 1, tzinfo=UTC)
    r = e.action(PO[1])
    assert r.json["data"]["timing"] == "late" and uchain(e).read()[-1]["late"] is True and uverify(e)["ok"]


def test_w_mode_members_have_their_own_chain(tmp_path):
    e = Env(tmp_path, user_chain=True)
    off, on = e.add_user("u02", False), e.add_user("u03", True)
    ref = e.refs()["paper_orders"]
    seen = {"ref_kind": "freeze", "ref": ref, "item_id": PO[0], "client": "a1"}
    assert e.call("POST", "/m/v1/me/seen", seen, off).status == 403 and e.action(dev=off).status == 403       # 读不到研究层就不能对它的卡片回执或记录
    assert e.call("POST", "/m/v1/me/seen", seen, on).status == 200 and e.action(PO[0], dev=on, did="不照做").status == 200
    assert e.action(PO[0]).status == 200
    assert us.list_uids(e.world.ledger_dir) == ["u01", "u03"]
    mine, theirs = uchain(e, "u01").read(), uchain(e, "u03").read()
    assert [x["kind"] for x in theirs] == ["seen", "user_action"] and theirs[1]["did"] == "不照做" and [x["did"] for x in mine] == ["照做"]
    assert mine[0]["seen_seq"] is None                                                  # 别人的回执不算我的
    h1, h3 = e.call("GET", "/m/v1/me/chain/head").json["data"]["user"], e.call("GET", "/m/v1/me/chain/head", None, on).json["data"]["user"]
    assert h1["hash"] == mine[-1]["hash"] and h3["hash"] == theirs[-1]["hash"] and h1 != h3
    assert e.call("GET", "/m/v1/me/chain/head", None, off).json["data"]["user"] is None
    assert uverify(e, "u01")["ok"] and uverify(e, "u03")["ok"]


def test_w_mode_ledger_problems_refuse_writes(tmp_path):
    e = Env(tmp_path, user_chain=True)
    stj = json.loads((e.world.ledger_dir / "status.json").read_text())
    _w(e.world.ledger_dir / "status.json", stj | {"chain": {"verify_ok": False}})
    assert e.action().json["code"] == "ledger"
    _w(e.world.ledger_dir / "status.json", stj)
    (e.world.out_root / "latest.json").unlink()                           # 没有快照日历：公开项照样能记，截止用冻结事件记的
    r = e.action()
    assert r.status == 200 and uchain(e).read()[-1]["act_deadline"] == "2026-11-09T15:00:00.000000+08:00"


# ---------------------------------------------------------------------------- 导出：两种模式下的今日和决策日志
def reexport(e, now=None):
    export(e.world, now=now or datetime(2026, 11, 6, 19, 0, tzinfo=UTC))
    return (json.loads((e.world.out_root / D / "users/u01/today.json").read_bytes())["data"],
            json.loads((e.world.out_root / D / "users/u01/decisions.json").read_bytes()))


def test_decisions_json_in_fallback_mode(env):
    e = env
    today, dec = reexport(e)
    assert dec["status"] == "ok" and dec["data"]["summary"] is None and dec["data"]["mode"] == "主链加网关日志"
    assert dec["data"]["days"] == [{"decision_date": D, "pending": 2, "recorded": 0, "before_visible": 0, "late": 0, "items": []}]
    ref = e.refs()["paper_orders"]
    e.call("POST", "/m/v1/me/seen", {"ref_kind": "freeze", "ref": ref, "item_id": PO[0], "client": "a1"})
    a = e.action(PO[0], confidence="高", falsify_code="below_ma20").json["data"]
    today, dec = reexport(e, datetime(2026, 11, 6, 20, 0, tzinfo=UTC))
    day = dec["data"]["days"][0]
    assert (day["pending"], day["recorded"], day["before_visible"], day["late"]) == (1, 1, 1, 0)
    assert day["items"] == [{"item_id": PO[0], "title": "浦发银行（600000.SH） · 买入", "ticker": "600000.SH", "name": "浦发银行",      # 裁决 D9
                             "section": "paper_orders", "did": "照做", "fraction": None,
                             "timing": "结果可见前", "seen": "看到了当前冻结版", "falsify_code": "below_ma20", "confidence": "高", "seq": a["seq"],
                             "hash": Chain(e.world.ledger_dir).read()[-1]["hash"][:10], "scorable": True, "chain": "主链"}]
    assert today["items"][PO[0]]["my_status"] == "照做" and today["items"][CARD]["my_status"] == "部分写入"      # 只记了一条（W16.4）
    assert (today["items"][CARD]["recorded_items"], today["items"][CARD]["total_items"]) == (1, 2)
    e.now[0] = datetime(2026, 11, 9, 7, 30, tzinfo=UTC)                                 # 过了截止才记另一条：late，没有回执
    e.action(PO[1], did="不照做")
    _today, dec = reexport(e, datetime(2026, 11, 9, 7, 40, tzinfo=UTC))
    assert dec["status"] == "stale"
    day = dec["data"]["days"][0]
    assert (day["pending"], day["recorded"], day["before_visible"], day["late"]) == (0, 2, 1, 1)
    late = next(x for x in day["items"] if x["item_id"] == PO[1])
    assert (late["timing"], late["seen"], late["confidence"], late["did"]) == ("late", "没有看到回执", None, "不照做")
    # 网关日志里 seq 对得上、哈希对不上的行不认
    p = e.state.root / "actions.jsonl"
    p.write_text(p.read_text().replace(Chain(e.world.ledger_dir).read()[-2]["hash"], "f" * 64))
    _today, dec = reexport(e, datetime(2026, 11, 9, 7, 50, tzinfo=UTC))
    first = next(x for x in dec["data"]["days"][0]["items"] if x["item_id"] == PO[0])
    assert first["confidence"] is None and first["seen"] == "没有看到回执"
    blob = (e.world.out_root / D / "users/u01/decisions.json").read_bytes()
    for c in CANARY:
        assert c.encode() not in blob
    assert b'"note"' not in blob and b"amounts" not in blob


def test_decisions_json_and_today_in_w_mode(tmp_path):
    e = Env(tmp_path, user_chain=True)
    ref = e.refs()["paper_orders"]
    e.call("POST", "/m/v1/me/seen", {"ref_kind": "freeze", "ref": ref, "item_id": CARD, "client": "a1"})
    a = e.action(CARD, confidence="中").json["data"]
    today, dec = reexport(e)
    assert dec["data"]["mode"] == "用户链" and dec["notes"] == []
    day = dec["data"]["days"][0]
    assert (day["pending"], day["recorded"], day["before_visible"], day["late"]) == (0, 2, 2, 0)
    assert [(x["item_id"], x["seen"], x["confidence"], x["chain"], x["seq"]) for x in day["items"]] == [
        (PO[0], "看到了当前冻结版", "中", "用户链", a["seq"]), (PO[1], "看到了当前冻结版", "中", "用户链", a["seq"] + 1)]
    assert today["items"][CARD]["my_status"] == "照做" and today["items"][PO[0]]["my_status"] == "照做"
    e.action(PO[1], did="不照做")                                                        # 展开卡片改了其中一条
    today, dec = reexport(e, datetime(2026, 11, 6, 20, 0, tzinfo=UTC))
    assert today["items"][CARD]["my_status"] == "冲突" and today["items"][PO[1]]["my_status"] == "不照做"
    p = uchain(e).path                                                                   # 用户链被改：不显示记录状态，不列出决定
    os.chmod(p, 0o644)
    p.write_bytes(p.read_bytes().replace("不照做".encode(), "部分照做".encode()))
    export(e.world, now=datetime(2026, 11, 6, 21, 0, tzinfo=UTC))
    for name in ("today", "decisions"):
        d = json.loads((e.world.out_root / D / f"users/u01/{name}.json").read_bytes())
        assert d["status"] == "failed" and d["data"] is None and "记录链" in d["reason"], name


def test_decisions_window_and_states(tmp_path):
    w = make_world(tmp_path, freeze=False)
    export(w)
    d = json.loads((w.out_root / D / "users/u01/decisions.json").read_bytes())
    assert d["status"] == "missing" and d["data"] is None                               # 还没有账本
    cal = Calendar(DAYS)
    ch = Chain(w.ledger_dir, clock=lambda: datetime(2026, 11, 6, 17, 0, tzinfo=UTC))
    ch.append(freeze_event(cal, "paper_orders", []))                                    # 非调仓日：没有可决定的
    ch.append(freeze_event(cal, "premarket", [make_item(D, "premarket", "600109.SH", "candidate", "buy", "none")]))
    export(w, now=datetime(2026, 11, 6, 19, 0, tzinfo=UTC))
    d = json.loads((w.out_root / D / "users/u01/decisions.json").read_bytes())
    assert d["status"] == "ok" and d["data"]["days"] == [] and d["data"]["window"]["to"] == D and d["data"]["window"]["trading_days"] == 30
    assert d["data"]["summary"] is None and "不给 0" in d["data"]["summary_note"]


# ---------------------------------------------------------------------------- 裁决 D9：股票写成“名称（代码.后缀）”（预登记事后改动 28）
D9_OLD_ITEM_KEYS = {"item_id", "title", "section", "did", "fraction", "timing", "seen", "falsify_code", "confidence", "seq", "hash", "scorable", "chain"}


# Judge D9 的 D-1 反例：卡片白名单收、但不是合格代码的写法（后缀与开头不符、不在号段表、不是 6 位数字）
D9_JUDGE_BAD = ["600519.SZ", "000001.SH", "932000.SH", "ABC.SH", "1234.SZ", "a1.SZ"]
# D1 29.11：号段表外的 6 位数（Judge D9 的 853492.BJ）在隐私闸 29 看来是裸大数字，整份文件会被拦（宁拦勿漏），单独测
D9_OUT_OF_RANGE = "853492.BJ"


def test_29_11_out_of_range_six_digit_ticker_fails_closed():
    """D1 29.11：不在号段表的 6 位数代码被隐私闸当金额拦下；号段表内的合格代码不拦。"""
    from quantmind.v2.decision_ledger import privacy
    assert privacy.amount_hit(f"反例 · {D9_OUT_OF_RANGE}") and privacy.amount_hit(f"{D9_OUT_OF_RANGE} · 卖出")
    for ok in ("平安银行（000001.SZ） · 卖出", "920002.BJ · 卖出", "市值示例（600000.SH） · 买入"):
        assert not privacy.amount_hit(ok), ok


def test_d9_decision_titles_put_the_name_first_and_carry_ticker_and_name(tmp_path):
    """合成的名称和代码：带“资金”“市值”字样的名称、北交所 92 开头、没有名称的行、没有后缀的代码、Judge 的反例、过不了白名单的名称。"""
    w = make_world(tmp_path, freeze=False)
    cal = Calendar(DAYS)
    ch = Chain(w.ledger_dir, clock=lambda: datetime(2026, 11, 6, 17, 0, tzinfo=UTC))
    items = [make_item(D, "paper_orders", "300059.SZ", "buy", "buy", "buy", name="资金示例"),
             make_item(D, "paper_orders", "920002.BJ", "sell", "sell", "sell"),
             make_item(D, "paper_orders", "600000.SH", "buy", "buy", "buy", name="市值示例", suffix="b"),
             make_item(D, "paper_orders", "600001", "sell", "sell", "sell", name="缺后缀示例"),             # 不带后缀：过不了卡片白名单，当没有代码
             make_item(D, "paper_orders", "600002.SH", "buy", "buy", "buy", name="长" * 41)]               # 名称超过 40 字：过不了白名单，name 为空（S-3）
    items += [make_item(D, "paper_orders", c, "sell", "sell", "sell", name=f"反例{i}") for i, c in enumerate(D9_JUDGE_BAD)]
    ch.append(freeze_event(cal, "paper_orders", items))
    e = Env(tmp_path / "gw", world=w)
    for it in items:
        assert e.action(it["item_id"]).status == 200
    _today, dec = reexport(e, datetime(2026, 11, 6, 20, 0, tzinfo=UTC))
    assert dec["status"] == "ok"                                          # 新写法没有让隐私闸拦下整份文件
    got = {x["item_id"]: (x["title"], x["ticker"], x["name"]) for x in dec["data"]["days"][0]["items"]}
    want = {items[0]["item_id"]: ("资金示例（300059.SZ） · 买入", "300059.SZ", "资金示例"),
            items[1]["item_id"]: ("920002.BJ · 卖出", "920002.BJ", None),
            items[2]["item_id"]: ("市值示例（600000.SH） · 买入", "600000.SH", "市值示例"),
            items[3]["item_id"]: ("缺后缀示例 · 卖出", None, "缺后缀示例"),
            items[4]["item_id"]: ("600002.SH · 买入", "600002.SH", None)}
    want |= {items[5 + i]["item_id"]: (f"反例{i} · 卖出", None, f"反例{i}") for i in range(len(D9_JUDGE_BAD))}      # D-1：不合格的代码当没有代码
    assert got == want
    for x in dec["data"]["days"][0]["items"]:
        assert D9_OLD_ITEM_KEYS <= set(x) and set(x) - D9_OLD_ITEM_KEYS == {"ticker", "name"}     # 旧客户端的键都在，只多了两个（它用 obj，不用 exact）
        assert isinstance(x["title"], str)
    cards = json.loads((w.out_root / D / "research/paper_orders.json").read_bytes())["data"]["cards"]
    assert {c["ticker"] for c in cards} >= {"600519.SZ", "ABC.SH"}         # 卡片白名单本身没有改（检查只加在拼文字这一侧）


def test_d9_label_and_title_rules():
    assert build.stock_label("平安银行", "000001.SZ") == "平安银行（000001.SZ）"
    assert build.stock_label(None, "000001.SZ") == "000001.SZ" and build.stock_label("平安银行", None) == "平安银行"
    assert build.stock_label(None, None) == "" and build.stock_label("", "") == ""
    assert build.decision_title("平安银行", "000001.SZ", "sell") == "平安银行（000001.SZ） · 卖出"
    assert build.decision_title(None, "000001.SZ", "sell") == "000001.SZ · 卖出"
    assert build.decision_title("平安银行", None, "buy") == "平安银行 · 买入"
    assert build.decision_title(None, None, "caution") == "留意风险" and build.decision_title(None, None, None) == ""
    assert build.decision_title("平安银行", "000001.SZ", "hold_x") == "平安银行（000001.SZ） · hold_x"      # 不认识的动作原样
    assert "（" in build.stock_label("a", "000001.SZ") and "(" not in build.stock_label("a", "000001.SZ")    # 全角括号


def test_d9_stock_code_check():
    """D-1：恰好 6 位数字加 .SH/.SZ/.BJ；开头与交易所对得上；在号段表里。两张表用隐私闸自己的。"""
    from quantmind.v2.decision_ledger import privacy as pv
    for c in D9_CODES:
        assert build.stock_code(c) == c, c
    for bad in D9_JUDGE_BAD + ["123456.SH", "853492.SZ", "000001", "600000.HK", "60000.SH ", "6005190.SH", "60051.SH", "600519.sh", "６００５１９.SH",
                               "600519.CSI", "932000.CSI", "432000.SH", "900901.SZ", "920002.SZ", "430047.SH", "", None, 600519]:
        assert build.stock_code(bad) is None, bad
    assert build.pv is pv                                                                                   # 复用隐私闸的表，没有另抄一份
    assert "_EXCHANGE_FIRST = " not in (REPO / "quantmind/v2/mobile_export/build.py").read_text(encoding="utf-8")
    assert "_CODE6 = " not in (REPO / "quantmind/v2/mobile_export/build.py").read_text(encoding="utf-8")


def _privacy_says_listed(code: str) -> bool:
    """隐私闸那两张表对一个“6 位 ASCII 数字 + 后缀”给出的结论：开头与交易所相符，并且在号段表里。
    不写死表的内容（S2-2）；隐私闸提供公开函数之后，这里和 stock_code 都改为调用它。"""
    from quantmind.v2.decision_ledger import privacy as pv
    digits, _, ex = code.partition(".")
    return digits.startswith(pv._EXCHANGE_FIRST[ex]) and pv._CODE6.match(digits) is not None


def test_d9_stock_code_agrees_with_the_privacy_tables():
    """所有交易所 × 一批开头（每个三位前缀取一个代表）：stock_code 收不收，与隐私闸的两张表给出的结论一致。"""
    n_yes = n = 0
    for ex in ("SH", "SZ", "BJ"):
        for head in range(1000):
            code = f"{head:03d}{(head * 7) % 1000:03d}.{ex}"
            want = _privacy_says_listed(code)
            assert (build.stock_code(code) == code) is want and (build.stock_code(code) is None) is (not want), code
            n_yes += want
            n += 1
    assert n == 3000 and 0 < n_yes < n


def test_d9_every_validating_regex_matches_the_whole_string_and_ascii_digits_only():
    """28.3：白名单和个股详情里的六个校验正则，各自的合格值收；末尾 \\n、\\r、\\r\\n，混入非 ASCII 数字，一律拦。也经过白名单的包装函数走一遍。"""
    from quantmind.v2.mobile_export import whitelist as wl
    ar, fu = "\u0661", "\uff11"                                        # 阿拉伯-印度数字 1、全角数字 1
    cases = {  # 正则: (合格值, [混入非 ASCII 数字或别的字符的写法])
        wl.ALIAS_RE: ("paper_a", ["paper_\uff41", "paper_" + ar, "paper_a" + fu]),
        wl.DATE_RE: ("2026-11-09", ["2026-11-0" + ar, "2026-11-0" + fu, "２０２６-11-09", "2026-1\u0661-09"]),
        wl.TICKER_RE: ("000001.SZ", ["00000" + ar + ".SZ", "00000" + fu + ".SZ"]),
        build.FEATURE_RE: ("roe_ttm_2", ["roe_ttm_" + ar, "roe_ttm_" + fu, "Roe"]),
        build.COVERAGE_N_RE: ("7/9", [ar + "/9", "7/" + fu, "７/9"]),
        build.STOCK_CODE_RE: ("000001.SZ", ["00000" + ar + ".SZ", "00000" + fu + ".SZ"]),
    }
    for rx, (good, uni) in cases.items():
        assert rx.match(good), (rx.pattern, good)
        for bad in [good + "\n", good + "\r", good + "\r\n", good + "\n\n", "\n" + good] + uni:
            assert rx.match(bad) is None, (rx.pattern, repr(bad))
        assert rx.pattern.endswith("\\Z") and "\\d" not in rx.pattern and "$" not in rx.pattern, rx.pattern
    # 经过白名单的包装：纸面的化名、下一个调仓日、卡片代码、驱动子项、子项数
    cx = wl.keep({"next_rebalance": "2026-11-09\n", "tiers": ["paper_a", "paper_b\r"], "today_is_rebalance": False}, wl.CONTEXT["paper_orders"], dropped := [], "c")
    assert cx["next_rebalance"] is None and cx["tiers"] is None and set(dropped) == {"c.next_rebalance", "c.tiers"}
    ok = wl.keep({"next_rebalance": "2026-11-09", "tiers": ["paper_a", "paper_b"]}, wl.CONTEXT["paper_orders"], [], "c")
    assert ok["next_rebalance"] == "2026-11-09" and ok["tiers"] == ["paper_a", "paper_b"]
    assert wl.CONTEXT["paper_orders"]["next_rebalance"]("2026-11-0" + ar) is wl.DROP
    det = wl.keep({"tiers": {"paper_a\n": 1.0}, "ranks": {"paper_" + ar: 3}}, wl.DETAIL["paper_orders"], [], "d")
    assert det["tiers"] is None and det["ranks"] is None
    assert wl.CARD["ticker"]("000001.SZ\r\n") is wl.DROP
    assert build.DRIVER({"feature": "roe_ttm\n", "subscore": 0.5, "direction": 1, "contribution": 1.0})["feature"] is None
    assert build.DRIVER({"feature": "roe_ttm", "subscore": 0.5, "direction": 1, "contribution": 1.0})["feature"] == "roe_ttm"
    for bad in ("7/9\n", "7/9\r", "7/" + ar, "1234/9"):
        assert wl.text(12, build.COVERAGE_N_RE)(bad) is wl.DROP, repr(bad)
    src_ = (REPO / "quantmind/v2/mobile_export/whitelist.py").read_text(encoding="utf-8") + (REPO / "quantmind/v2/mobile_export/build.py").read_text(encoding="utf-8")
    import re as _re
    for pat in _re.findall(r're\.compile\(r"([^"]*)"\)', src_):            # 两个文件里所有编译的正则：没有 $，没有 \\d
        assert "$" not in pat and "\\d" not in pat, pat


def test_d9_stock_code_matches_the_whole_string_and_ascii_digits_only():
    """S2-1：末尾或开头带换行、带 \\r、混入全角数字或阿拉伯-印度数字的代码，拼文字一侧和卡片白名单都拦下。"""
    from quantmind.v2.mobile_export import whitelist as wl
    bad = ["000001.SZ\n", "000001.SZ\r", "000001.SZ\r\n", "\n000001.SZ", "000001.SZ\n\n", "000001\n.SZ", "43\uff10\uff10\uff14\uff17.BJ",
           "43\u0660\u0660\u0664\u0667.BJ", "6005\u0661\u0669.SH", "\uff16\uff10\uff10\uff15\uff11\uff19.SH", "600519\u200b.SH", "600519.S\uff28"]
    for b in bad:
        assert build.stock_code(b) is None, repr(b)
        pub = wl.keep({"ticker": b, "name": "示例", "action": "buy"}, wl.CARD, [], "x")
        code = build.stock_code(pub["ticker"])
        assert code is None and build.decision_title(pub["name"], code, pub["action"]) == "示例 · 买入", repr(b)
    for b in ("000001.SZ\n", "000001.SZ\r", "43\uff10\uff10\uff14\uff17.BJ", "43\u0660\u0660\u0664\u0667.BJ"):
        assert wl.CARD["ticker"](b) is wl.DROP, repr(b)                    # 卡片白名单自己也拦（TICKER_RE 以 \\Z 结尾、字符类只收 ASCII）
    assert wl.CARD["ticker"]("000001.SZ") == "000001.SZ" and build.stock_code("000001.SZ") == "000001.SZ"


def test_d9_bad_codes_never_reach_the_title():
    """代码先过卡片白名单，再过 stock_code：两道里哪道过不了都当没有代码。"""
    from quantmind.v2.mobile_export import whitelist as wl
    for bad in ["123456.SH", "853492.SZ", "000001", "600000.HK", "60000.SH "] + D9_JUDGE_BAD:
        pub = wl.keep({"ticker": bad, "name": "示例", "action": "buy"}, wl.CARD, [], "x")
        code = build.stock_code(pub["ticker"])
        assert code is None and build.decision_title(pub["name"], code, pub["action"]) == "示例 · 买入", bad


D9_CODES = ["000001.SZ", "002594.SZ", "003816.SZ", "300750.SZ", "301269.SZ", "302132.SZ", "200596.SZ", "600519.SH", "601318.SH", "603288.SH",
            "605499.SH", "688981.SH", "689009.SH", "900901.SH", "430047.BJ", "830799.BJ", "872808.BJ", "920002.BJ"]
D9_NAMES = ["平安银行", "东方财富", "国金证券", "中国人寿", "招商银行", "比亚迪", "贵州茅台", "资金示例", "市值示例", "万科A", "*ST示例", "现金示例", "金额示例"]


def test_d9_new_wording_passes_the_privacy_gate_for_every_code_range():
    """说明文件 13.4 节的核对：18 个代码 × 13 个名称 × 6 个动作 × 3 种写法 = 4212 条，全部过隐私闸。"""
    from quantmind.v2.decision_ledger.privacy import assert_clean, find_violation
    from quantmind.v2.mobile_export import whitelist as wl
    n = 0
    for c in D9_CODES:
        assert wl.CARD["ticker"](c) == c and build.stock_code(c) == c, c  # 卡片白名单和代码检查都收这些代码
        for nm in D9_NAMES:
            assert wl.CARD["name"](nm) == nm, nm
            for a in build.ACTION_CN:
                t = build.decision_title(nm, c, a)
                for form in (build.stock_label(nm, c), t, f"决策日志里记着：{t}，已经照做。"):
                    assert find_violation({"text": form}) is None, form
                    assert_clean({"text": form})
                    n += 1
    assert (len(D9_CODES), len(D9_NAMES), len(build.ACTION_CN)) == (18, 13, 6) and n == 4212


def test_d9_no_code_first_wording_left_in_the_export():
    """导出的源码里不再有“代码在前、名称在后”的拼法；股票文字只经过 stock_label，代码只用过了 stock_code 的。"""
    import re
    for p in (REPO / "quantmind/v2/mobile_export").glob("*.py"):
        src_ = p.read_text(encoding="utf-8")
        assert not re.search(r"\{[^{}]*ticker[^{}]*\}\s*\{[^{}]*name[^{}]*\}", src_), p.name          # f"{ticker} {name}" 一类
        assert not re.search(r"\(\s*pub\[\"ticker\"\]\s*,\s*pub\[\"name\"\]\s*\)", src_), p.name       # (ticker, name) 再拼起来
        assert '" ".join(x for x in (pub["ticker"], pub["name"])' not in src_, p.name
    body = (REPO / "quantmind/v2/mobile_export/build.py").read_text(encoding="utf-8")
    assert body.count("decision_title(") >= 2 and 'title = decision_title(pub["name"], code, pub["action"])' in body
    assert 'code = stock_code(pub["ticker"])' in body


# ============================================================================ Judge B2 的条件
# ---------------------------------------------------------------------------- BL-3：没有缺省账本目录；生产主链要显式开关
def test_bl3_gateway_refuses_to_start_without_explicit_dirs(tmp_path, monkeypatch, capsys):
    assert not hasattr(gwmain, "LEDGER")                                                # 以前这里有一个指向生产主链的缺省值
    for k in gwmain.REQUIRED:
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(gwapp.ConfigError):
        gwmain.config_from_env()
    assert gwmain.main(["serve", "--port", "0"]) == 2 and "QM_DECISION_LEDGER_DIR" in capsys.readouterr().err
    for cmd in (["pair"], ["devices"], ["revoke", "--device", "d000000000000"]):
        assert gwmain.main(cmd) == 2                                                    # 状态目录也没有缺省值
    monkeypatch.setenv("QM_MOBILE_EXPORT_ROOT", str(tmp_path / "snap"))
    monkeypatch.setenv("QM_MOBILE_GW_STATE", str(tmp_path / "state"))
    with pytest.raises(gwapp.ConfigError):                                              # 只差账本目录：照样不起来
        gwmain.config_from_env()
    monkeypatch.setenv("QM_DECISION_LEDGER_DIR", str(tmp_path / "led"))
    assert gwmain.config_from_env().ledger_dir == tmp_path / "led"
    assert not (tmp_path / "state").exists() and not (tmp_path / "led").exists()         # 读配置不建任何目录


def test_bl3_production_ledger_needs_an_explicit_switch(tmp_path, monkeypatch, capsys):
    assert Path("/home/lenovo/projects/quantmind/data") in gwapp.PRODUCTION_ROOTS
    prod = tmp_path / "fakeprod/data"                                                    # 拿临时目录当“生产数据根”，不碰真的
    led = prod / "line_a_v2/v2/decision_ledger"
    led.mkdir(parents=True)
    (tmp_path / "innocent").symlink_to(led)
    monkeypatch.setattr(gwapp, "PRODUCTION_ROOTS", (prod,))
    st = State(tmp_path / "state")
    for bad in (led, prod, tmp_path / "innocent", tmp_path / "innocent" / "sub", prod / "x/../line_a_v2/v2/decision_ledger"):
        with pytest.raises(gwapp.ConfigError):
            Gateway(Config(snapshots=tmp_path / "snap", ledger_dir=bad, state=st))
        with pytest.raises(gwapp.ConfigError):
            gwapp.check_config(Config(snapshots=tmp_path / "snap", ledger_dir=bad, state=st, user_chain=True))
    Gateway(Config(snapshots=tmp_path / "snap", ledger_dir=led, state=st, production_ledger=True))      # 显式开关：可以
    Gateway(Config(snapshots=tmp_path / "snap", ledger_dir=tmp_path / "elsewhere", state=st))            # 临时目录：不需要开关
    monkeypatch.setenv("QM_MOBILE_EXPORT_ROOT", str(tmp_path / "snap"))
    monkeypatch.setenv("QM_MOBILE_GW_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("QM_DECISION_LEDGER_DIR", str(tmp_path / "innocent"))
    with pytest.raises(gwapp.ConfigError):
        gwmain.config_from_env()
    assert gwmain.main(["serve", "--port", "0"]) == 2 and "--production-ledger" in capsys.readouterr().err
    assert gwmain.config_from_env(production_ledger=True).production_ledger is True
    assert list(led.iterdir()) == []                                                     # 被拒的配置什么都没有写


# ---------------------------------------------------------------------------- BL-1：截止时刻从账本算，算不出就拒绝
def _odd_freeze(e, d, section, items, **over):
    ev = {"kind": "freeze", "key": f"freeze:{d}:{section}", "decision_date": d, "section": section, "status": "ok",
          "result_visible_at": "2026-11-09T09:25:00.000000+08:00", "items": items, "context": {}, "source": {"kind": "file"}, "shown_to_user": True,
          "computed_at_freeze": False} | over
    return Chain(e.world.ledger_dir, clock=lambda: e.now[0]).append(ev)


@pytest.mark.parametrize("w_mode", [False, True])
def test_bl1_deadline_comes_from_the_ledger_or_the_write_is_refused(tmp_path, w_mode):
    e = Env(tmp_path, user_chain=w_mode)
    n0 = len(Chain(e.world.ledger_dir).read())
    old = "2026-09-30"                                                                   # 早于快照日历的第一天（10-01）
    it = make_item(old, "brain", "600000.SH", "caution", "risk", "none")
    r1 = _odd_freeze(e, old, "brain", [it], result_visible_at="2026-10-01T09:25:00.000000+08:00")      # 冻结事件没有记下一交易日，日历里也没有这一天
    body = {"idem": secrets.token_hex(16), "item_id": it["item_id"], "view_ref": {"ref_kind": "freeze", "ref": r1["hash"][:16]}, "did": "照做", "client": "a1"}
    r = e.call("POST", "/m/v1/me/actions", body)
    assert r.status == 503 and r.json["code"] == "calendar" and "日历不够长" in r.json["reason"]
    it2 = make_item(D, "brain", "600036.SH", "caution", "risk", "none")
    r2 = _odd_freeze(e, D, "brain", [it2], next_session="2026-11-10")                    # 账本记的下一交易日与日历对不上
    r = e.call("POST", "/m/v1/me/actions", body | {"idem": secrets.token_hex(16), "item_id": it2["item_id"], "view_ref": {"ref_kind": "freeze", "ref": r2["hash"][:16]}})
    assert r.status == 503 and r.json["code"] == "calendar" and "对不上" in r.json["reason"]
    it3 = make_item("2026-09-29", "brain", "600519.SH", "caution", "risk", "none")
    r3 = _odd_freeze(e, "2026-09-29", "brain", [it3], next_session="2026-09-30", result_visible_at="2026-09-30T09:25:00.000000+08:00")
    r = e.call("POST", "/m/v1/me/actions", body | {"idem": secrets.token_hex(16), "item_id": it3["item_id"], "view_ref": {"ref_kind": "freeze", "ref": r3["hash"][:16]}})
    assert r.status == 200 and r.json["data"]["timing"] == "late"                        # 日历够不着，但账本自己记着：用账本的
    rows = uchain(e).read() if w_mode else e.actions_on_chain()
    assert len(rows) == 1 and rows[0]["act_deadline"] == "2026-09-30T15:00:00.000000+08:00"
    if not w_mode:
        assert len(Chain(e.world.ledger_dir).read()) == n0 + 3 + 1                       # 三条冻结事件加一条动作；被拒的两次什么都没写
    full = Calendar(sorted({*DAYS, "2026-09-29", "2026-09-30"}))
    assert Chain(e.world.ledger_dir).verify(full)["ok"]                                  # 用完整日历复核：没有写进错的截止时刻
    if w_mode:
        assert us.verify_user(e.world.ledger_dir, "u01", full, main_rows=Chain(e.world.ledger_dir).read(), view_rows=[])["ok"]


def test_bl1_next_session_rule():
    cal = Calendar(DAYS)
    f = us.next_session_for
    assert f(D, NEXT, cal) == NEXT and f(D, None, cal) == NEXT and f(D, NEXT, None) == NEXT
    assert f("2026-09-29", "2026-09-30", cal) == "2026-09-30"                            # 日历不含这一天：只信账本
    for args in ((D, "2026-11-10", cal), ("2026-09-30", None, cal), (D, None, None), ("2026-09-30", "2026-09-30", cal), ("2026-09-30", "x", cal),
                 ("2026-09-30", 20261001, None)):
        with pytest.raises(us.RefusedError) as ex:
            f(*args)
        assert ex.value.code == "calendar"
    assert Calendar(DAYS).next_session("2026-09-30") == DAYS[0]                           # 这就是那个坑：早于起点不报错，返回第一天


# ---------------------------------------------------------------------------- BL-2：重放不重写，旁注日志坏了不 500
@pytest.mark.parametrize(("target", "n"), [(CARD, 2), (PO[0], 1)])
def test_bl2a_chain_written_but_log_lost_then_replay_does_not_duplicate(env, monkeypatch, target, n):
    e = env
    real = State.append
    fails = []

    def flaky(self, name, rec):
        if name == "actions.jsonl" and rec.get("t") == "done" and rec.get("i") == n - 1 and not fails:
            fails.append(1)
            raise OSError("磁盘满了")                                                      # 链已经写进去，旁注没记上
        return real(self, name, rec)
    monkeypatch.setattr(State, "append", flaky)
    idem = secrets.token_hex(16)
    r = e.action(target, idem=idem)
    assert r.status == 500 and len(e.actions_on_chain()) == n
    head = e.call("GET", "/m/v1/me/chain/head").json["data"]["gateway_log"]
    assert head["incomplete_batches"] == 1                                               # 站长看得见有一批没写完
    r = e.action(target, idem=idem)
    acts = e.actions_on_chain()
    assert r.status == 200 and r.json["data"]["n"] == n and len(acts) == n               # 以链为准：认领链上那一条，不再写
    assert len({a["item_id"] for a in acts}) == n
    done = [x for x in e.state.rows("actions.jsonl") if x["t"] == "done"]
    assert [x["adopted"] for x in done] == [False] * (n - 1) + [True] and done[-1]["seq"] == acts[-1]["seq"] and done[-1]["hash"] == acts[-1]["hash"]
    assert e.call("GET", "/m/v1/me/chain/head").json["data"]["gateway_log"]["incomplete_batches"] == 0
    assert e.action(target, idem=idem).json["data"]["replay"] is True and len(e.actions_on_chain()) == n
    other = e.action(target)                                                             # 新的编号是新的一次记录：不会被认领成旧的
    assert other.status == 200 and len(e.actions_on_chain()) == 2 * n


def test_bl2a_adoption_ignores_rows_already_claimed_or_older(env, monkeypatch):
    e = env
    e.action(PO[0])                                                                      # 一条更早的、内容相同的动作，已经被认领
    real = State.append
    fails = []

    def flaky(self, name, rec):
        if name == "actions.jsonl" and rec.get("t") == "intent" and len(fails) == 0 and rec.get("idem") == idem:
            fails.append(1)
            real(self, name, rec)
            raise OSError("写完“准备写”就断电")                                           # 链还没有写
        return real(self, name, rec)
    idem = secrets.token_hex(16)
    monkeypatch.setattr(State, "append", flaky)
    assert e.action(PO[0], idem=idem).status == 500 and len(e.actions_on_chain()) == 1
    r = e.action(PO[0], idem=idem)                                                       # 链上那条旧的不能被拿来顶：它已经有主了，而且更早
    assert r.status == 200 and len(e.actions_on_chain()) == 2 and r.json["data"]["seq"] == e.actions_on_chain()[-1]["seq"]


def test_bl2b_torn_last_line_in_gateway_logs_is_survived_and_recorded(env):
    e = env
    ref = e.refs()["paper_orders"]
    e.call("POST", "/m/v1/me/seen", {"ref_kind": "freeze", "ref": ref, "item_id": PO[0], "client": "a1"})
    e.action(PO[0])
    for name in ("actions.jsonl", "receipts.jsonl", "audit.jsonl"):
        with open(e.state.root / name, "ab") as f:
            f.write(b'{"t":"done","uid":"u01","idem":"0123')                             # 断电留下的半行，没有换行
    assert e.call("GET", "/m/v1/me/chain/head").status == 200                            # 以前这里是 500
    r = e.action(PO[1])
    assert r.status == 200 and r.json["data"]["seen"] is False
    assert e.call("POST", "/m/v1/me/seen", {"ref_kind": "freeze", "ref": ref, "item_id": PO[1], "client": "a1"}).status == 200
    assert e.action(PO[0]).json["data"]["seen"] is True                                  # 半行之前的回执还认得
    gl = e.call("GET", "/m/v1/me/chain/head").json["data"]["gateway_log"]
    assert gl["unreadable_lines"] == 2 and gl["repairs"] >= 2 and gl["n_actions"] == 3 and gl["n_receipts"] == 2
    for name in ("actions.jsonl", "receipts.jsonl"):
        lines = (e.state.root / name).read_text().splitlines()
        bad = [x for x in lines if not x.endswith("}")]
        assert len(bad) == 1 and bad[0].endswith('"0123')                                # 半行自己占一行：新的一行没有接在它后面
        json.loads(lines[-1])
    rep = e.state.rows("repairs.jsonl")
    assert {x["file"] for x in rep} >= {"actions.jsonl", "receipts.jsonl"} and all("补了换行" in x["what"] for x in rep)
    m = e.add_user("u02", True)
    assert "unreadable_lines" not in e.call("GET", "/m/v1/me/chain/head", None, m).json["data"]["gateway_log"]      # 运维细节只给站长


# ---------------------------------------------------------------------------- BL-5：主链增量读
def test_bl5_chain_index_reads_only_the_new_tail(env):
    e = env
    ix = ChainIndex(e.world.ledger_dir)
    p = e.world.ledger_dir / "chain.jsonl"
    r = ix.refresh()
    assert r["hash_ok"] and len(r["rows"]) == 5 and ix.reads == p.stat().st_size
    fr = next(x for x in r["rows"] if x["kind"] == "freeze" and x["section"] == "paper_orders")
    assert set(fr) == {*FREEZE_KEEP, "items"} and set(fr["items"][0]) == {"item_id", "decision_date", "section"}       # 没有理由、名称、证据
    assert "rationale" not in json.dumps(r["rows"]) and "浦发银行" not in json.dumps(r["rows"], ensure_ascii=False)
    before = ix.reads
    assert ix.refresh()["hash_ok"] and ix.reads == before                                # 没有新内容：一个字节都不读
    size0 = p.stat().st_size
    e.action(PO[0])
    r = ix.refresh()
    assert len(r["rows"]) == 6 and ix.reads - before == p.stat().st_size - size0         # 只读了新增的那一行
    assert r["rows"][-1] == {k: Chain(e.world.ledger_dir).read()[-1][k] for k in ("kind", "seq", "hash", "item_id", "decision_date", "did", "recorded_at", "late", "fraction", "falsify", "note")}
    os.chmod(p, 0o644)
    with open(p, "ab") as f:
        f.write(b'{"kind":"freeze","seq":7,"dec')                                        # 正在写的半行：这次不读，也不算错
    r = ix.refresh()
    assert r["hash_ok"] and len(r["rows"]) == 6
    raw = p.read_bytes()
    p.write_bytes(raw[:raw.rindex(b'{"kind":"freeze","seq":7')])
    assert ix.refresh()["hash_ok"]                                                       # 文件变短：从头重读
    lines = p.read_bytes().split(b"\n")
    p.write_bytes(b"\n".join(lines[:-2]) + b"\n")                                        # 整行被截掉：链头超前
    r = ix.refresh()
    assert not r["hash_ok"] and "尾部被截断" in r["errors"][0]
    p.write_bytes(raw[:raw.rindex(b'{"kind":"freeze","seq":7')].replace("浦发银行".encode(), "浦发银航".encode()))
    r = ix.refresh()
    assert not r["hash_ok"] and "与哈希链对不上" in r["errors"][0]
    assert e.action(PO[1]).status == 503                                                 # 网关用的就是这个索引
    p.write_bytes(raw[:raw.rindex(b'{"kind":"freeze","seq":7')])
    assert ix.refresh()["hash_ok"] and e.action(PO[1]).status == 200                     # 修好之后自己恢复，不用重启
    assert ChainIndex(tmp := e.world.ledger_dir / "nope").refresh() == {"exists": False, "hash_ok": False, "errors": ["没有 chain.jsonl"], "rows": []} and not tmp.exists()


def _big_chain(root: Path, mb: float, one_line: bool = False, big_last: bool = False) -> dict:
    """直接写出一条几 MB 到十几 MB 的合成主链（不经过 Chain.append：那样每追加一条都要把整条链扫一遍）。"""
    from quantmind.v2.decision_ledger.chain import GENESIS, canonical, record_hash
    cal = Calendar(DAYS)
    root.mkdir(parents=True)
    pad = "四维否决规则命中，说明文字用来把这一行撑大。" * 6
    rows, prev, size, i = [], GENESIS, 0, 0
    with open(root / "chain.jsonl", "wb") as f:
        def put(ev):
            nonlocal prev, size
            r = {"schema": 1, **ev, "seq": len(rows) + 1, "recorded_at": "2026-11-07T01:00:00.000000+08:00", "prev_hash": prev}
            r["frozen_at"], r["backfilled"], r["reconstructed"] = r["recorded_at"], False, False
            r["hash"] = prev = record_hash(prev, r)
            b = (canonical(r) + "\n").encode()
            f.write(b)
            size += len(b)
            rows.append({"hash": r["hash"], "section": r["section"]})
        po = freeze_event(cal, "paper_orders", [make_item(D, "paper_orders", "600000.SH", "buy", "buy", "buy"),
                                                make_item(D, "paper_orders", "000001.SZ", "sell", "sell", "sell")])
        if big_last:                 # 冻结任务刚跑完的样子：可记录的那条在前面，最后一行是那条很长的冻结事件
            put(po)
        if one_line:                 # Judge 的探针就是这样造的：一条冻结事件带一万多个条目，整条链几乎只有一行
            items = [make_item(D, "veto", f"{k:06d}.SH", "veto", "sell", "none", rationale=pad, evidence_ids=[f"e{k}"]) for k in range(int(mb * 1e6 / 700))]
            put(freeze_event(cal, "veto", items) | {"shown_to_user": False})
        while size < mb * 1e6:
            i += 1
            items = [make_item(D, "veto", f"{600000 + k:06d}.SH", f"r{i}", "sell", "none", rationale=pad, evidence_ids=[f"e{k}"]) for k in range(200)]
            put(freeze_event(cal, "veto", items) | {"key": f"freeze:{D}:veto:{i}", "shown_to_user": False})
        if not big_last:
            put(po)
    (root / "head.json").write_text(json.dumps({"seq": len(rows), "hash": prev, "recorded_at": "2026-11-07T01:00:00.000000+08:00"}))
    return {"ref": next(r["hash"] for r in rows if r["section"] == "paper_orders")[:16], "bytes": size, "n": len(rows)}


@pytest.mark.parametrize(("one_line", "big_last", "indexed"), [(False, False, False), (True, False, False), (True, True, False), (True, True, True),
                                                               (False, False, True)])
def test_bl5_memory_stays_flat_on_a_15mb_chain(tmp_path, one_line, big_last, indexed):
    """Judge 量过：主链 15 MB 时写一次的峰值是 139 MB，8 路并发写是 641 MB。改成增量读之后，两样都要低于 120 MB。

    量的是真进程的 /proc/<pid>/status 里的 VmHWM（不用 ru_maxrss：它会带上 exec 之前父进程的峰值）。
    与 D1-V 合并之后多量两种（Judge B3 3.5 节）：big_last = 最后一行就是那条 15 MB 的冻结行（取链尾要读它）；
    indexed = 假：键索引不存在，第一次写入要在网关进程里重建（逐行读，每行只留顶层字段）；真：索引已经建好。
    """
    led = tmp_path / "led"
    info = _big_chain(led, 15, one_line, big_last)
    if indexed:
        Chain(led)._rebuild_index()                                                      # 在测试进程里建好，网关进程里就不用重建
        assert (led / "index.json").exists()
    else:
        assert not (led / "index.json").exists() and not (led / "index").exists()
    if big_last:
        assert len((led / "chain.jsonl").read_bytes().rstrip(b"\n").rsplit(b"\n", 1)[-1]) > 10e6
    assert info["bytes"] > 15e6 and (not one_line or max(len(x) for x in (led / "chain.jsonl").read_bytes().split(b"\n")) > 10e6)
    state = State(tmp_path / "state")
    key = ec.generate_private_key(ec.SECP256R1())
    code = state.new_pairing_code("u01", datetime.now(UTC))
    dev = state.redeem(code, pub_b64(key), "测试机", datetime.now(UTC))["device_id"]
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path / "home"), "PYTHONPATH": str(REPO), "QM_MOBILE_EXPORT_ROOT": str(tmp_path / "snap"),
           "QM_DECISION_LEDGER_DIR": str(led), "QM_MOBILE_GW_STATE": str(state.root), "QM_MOBILE_GW_WRITE_PER_MIN": "100000"}
    (tmp_path / "home").mkdir()
    p = subprocess.Popen([sys.executable, "-m", "quantmind.v2.mobile_gw", "serve", "--port", "0"], stdout=subprocess.PIPE, text=True, env=env, cwd=tmp_path)
    try:
        port = int(json.loads(p.stdout.readline())["listening"].rsplit(":", 1)[1])

        def hwm() -> float:
            return int(next(x for x in open(f"/proc/{p.pid}/status") if x.startswith("VmHWM")).split()[1]) / 1024

        def write(item):
            b = json.dumps({"idem": secrets.token_hex(16), "item_id": item, "view_ref": {"ref_kind": "freeze", "ref": info["ref"]}, "did": "照做",
                            "client": "a1"}, ensure_ascii=False).encode()
            ts, nonce = str(int(_time.time())), secrets.token_hex(12)
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
            c.request("POST", "/m/v1/me/actions", body=b, headers={"X-QM-Device": dev, "X-QM-Ts": ts, "X-QM-Nonce": nonce,
                                                                 "X-QM-Sig": sign(key, "POST", "/m/v1/me/actions", ts, nonce, b)})
            r = c.getresponse()
            out = (r.status, r.read())
            c.close()
            return out
        idle = hwm()
        st, body = write(f"{D}:paper_orders:600000.SH:buy")
        assert st == 200, body
        one = hwm()
        results = []
        for _ in range(2):
            ts_ = [threading.Thread(target=lambda: results.append(write(f"{D}:paper_orders:000001.SZ:sell")[0])) for _ in range(8)]
            for t in ts_:
                t.start()
            for t in ts_:
                t.join()
        many = hwm()
    finally:
        p.terminate()
        p.wait(timeout=30)
    assert results == [200] * 16
    print(f"15 MB 主链（{'一行 15 MB' if one_line else '一百多行'}{'，在最后' if big_last else ''}；{'索引已建好' if indexed else '没有索引，第一次写入时重建'}）：空闲 {idle:.1f} MB，写 1 次后峰值 {one:.1f} MB，8 路并发写 2 轮后峰值 {many:.1f} MB")
    assert one < 120 and many < 120, (idle, one, many)
    lines = (led / "chain.jsonl").read_bytes().count(b"\n")
    assert lines == info["n"] + 17


def test_bl5_very_long_lines_are_not_parsed_whole(tmp_path):
    """一行十几 MB 的冻结事件（上万个条目）：不整行解析。哈希在原始字节上复核，条目只取编号。结果要和整行解析的一致。"""
    from quantmind.v2.decision_ledger import chain as ch
    led = tmp_path / "led"
    info = _big_chain(led, 3, one_line=True)
    raw = (led / "chain.jsonl").read_bytes().split(b"\n")
    big = raw[0]
    assert len(big) > ch.BIG_LINE * 8
    full = json.loads(big)
    sk = ch.skeleton(big)
    assert [x["item_id"] for x in sk["items"]] == [x["item_id"] for x in full["items"]] and len(sk["items"]) > 4000
    assert {k: v for k, v in sk.items() if k != "items"} == {k: v for k, v in full.items() if k != "items"}       # 除了条目内容，一个字段都不差
    assert ch.line_hash_ok(ch.GENESIS, big) == full["hash"] == ch.record_hash(ch.GENESIS, full)
    assert ch.line_hash_ok("1" * 64, big) is None and ch.line_hash_ok(ch.GENESIS, big.replace(b"600", b"601", 1)) is None
    tricky = dict(full, context={"hash": "f" * 64, "items": [1], "x": '],"key":"骗你的'})                              # 嵌套里也有叫 hash、items 的键，文字里有像结构的片段
    tricky["hash"] = ch.record_hash(ch.GENESIS, tricky)
    tb = ch.canonical(tricky).encode()
    assert ch.line_hash_ok(ch.GENESIS, tb) == tricky["hash"]
    sk2 = ch.skeleton(tb)
    assert sk2["context"] == tricky["context"] and len(sk2["items"]) == len(full["items"]) and sk2["hash"] == tricky["hash"]
    assert ch.skeleton(b'{"a":1}') is None and ch.skeleton(json.dumps(full).encode()) is None                         # 不是规范化写法：认不出，调用方退回整行解析
    assert ch.parse_line(json.dumps(full).encode()) == full and ch.parse_line(raw[1]) == json.loads(raw[1])
    calls = []
    real = json.loads

    def spy(s, *a, **kw):
        (top if "object_hook" in kw else calls).append(len(s))                                                          # 带 object_hook 的是 parse_top：嵌套对象解析完就丢
        return real(s, *a, **kw)
    top = []
    ix = ChainIndex(led)
    import quantmind.v2.mobile_gw.chainindex as cim
    cim.json.loads, ch.json.loads = spy, spy
    try:
        r = ix.refresh()
        c = Chain(led, clock=lambda: datetime(2026, 11, 8, tzinfo=UTC))
        rec = c.append({"kind": "drift", "key": "drift:x", "decision_date": D, "section": "veto", "note": "n"})         # 账本自己的追加也不整行解析
        with pytest.raises(DuplicateKeyError):
            c.append(freeze_event(Calendar(DAYS), "veto", []))                                                           # 大行里的唯一键照样查得到
    finally:
        cim.json.loads = ch.json.loads = real
    assert r["hash_ok"] and len(r["rows"]) == info["n"] and len(r["rows"][0]["items"]) == len(full["items"])
    assert r["rows"][0]["items"][0] == {"item_id": full["items"][0]["item_id"], "decision_date": D, "section": "veto"}
    assert max(calls) < ch.BIG_LINE, max(calls)                                                                          # 没有任何一次把那一整行解析成完整的对象
    # 合并 D1-V 之后：重建索引和回链核对要读那一行的顶层键，走 parse_top（完整解析但不留嵌套对象），不走 skeleton（Judge B3 3.3 节第 3 条）
    assert max(top) > ch.BIG_LINE * 8 and set(ch.parse_top(big)) == set(full) and ch.parse_top(big)["items"] == [None] * len(full["items"])
    assert {k: v for k, v in ch.parse_top(big).items() if not isinstance(full[k], (dict, list))} == {k: v for k, v in full.items() if not isinstance(v, (dict, list))}
    assert rec["seq"] == info["n"] + 1 and rec["prev_hash"] == json.loads(raw[info["n"] - 1])["hash"]
    assert Chain(led).verify(Calendar(DAYS))["ok"]                                                                       # 账本自己的完整校验（整行解析）也通过
    p = led / "chain.jsonl"
    os.chmod(p, 0o644)
    data = p.read_bytes()
    k = data.index(b"000123.SH")
    p.write_bytes(data[:k] + b"000124.SH" + data[k + 9:])                                                                # 大行中间改一个条目编号
    r = ChainIndex(led).refresh()
    assert not r["hash_ok"] and "第 1 行与哈希链对不上" in r["errors"][0]


def test_bl5_a_very_long_last_line_is_not_parsed_whole_when_reading_the_tail(tmp_path):
    """冻结任务刚跑完的样子：最后一行就是那条很长的冻结事件。下一次追加取链尾时不把它整行解析成对象（Judge B3 3.5 节第 4 条）。"""
    from quantmind.v2.decision_ledger import chain as ch
    led = tmp_path / "led"
    info = _big_chain(led, 3, one_line=True, big_last=True)
    last = (led / "chain.jsonl").read_bytes().rstrip(b"\n").rsplit(b"\n", 1)[-1]
    assert len(last) > ch.BIG_LINE * 8 and info["n"] == 2
    c = Chain(led, clock=lambda: datetime(2026, 11, 8, tzinfo=UTC))
    c._rebuild_index()                                                                                                   # 索引先建好：下面只看取链尾这一步
    calls, top = [], []
    real = json.loads

    def spy(s, *a, **kw):
        (top if "object_hook" in kw else calls).append(len(s))
        return real(s, *a, **kw)
    ch.json.loads = spy
    try:
        tail = c._tail()
        rec = c.append({"kind": "drift", "decision_date": D, "section": "veto", "note": "n"})
    finally:
        ch.json.loads = real
    full = json.loads(last)
    assert (tail["seq"], tail["hash"], tail["recorded_at"]) == (2, full["hash"], full["recorded_at"]) and len(tail["items"]) == len(full["items"])
    assert rec["seq"] == 3 and rec["prev_hash"] == full["hash"]
    assert max(calls) < ch.BIG_LINE and top == []                                                                        # 没有整行解析，也没有重建
    assert Chain(led).verify(Calendar(DAYS))["ok"]


# ---------------------------------------------------------------------------- Judge 留下的 5 个存活变异
def test_g06_g22_symlinks_inside_the_snapshot_tree_are_not_followed_out(env, tmp_path):
    e = env
    gen = e.world.out_root / "_gen" / D / e.latest["generation"]
    secret = tmp_path / "outside/secret.json"
    _w(secret, {"status": "ok", "data": "不该出去的内容"})
    (gen / "judge/leak.json").symlink_to(secret)                                         # G06：文件是指向这一代目录之外的链接
    r = e.call("GET", e.g + "/judge/leak.json")
    assert r.status == 404 and "不该出去" not in r.body.decode()
    (gen / "judge/inner.json").symlink_to(gen / "judge/status.json")                      # 指向这一代里面的链接可以
    assert e.call("GET", e.g + "/judge/inner.json").status == 200
    _w(tmp_path / "outside/gen/judge/status.json", {"status": "ok", "data": "不该出去的内容"})
    _w(tmp_path / "outside/gen/index.json", {"data": "不该出去的内容"})
    (e.world.out_root / "_gen" / D / "20000101T000000Z").symlink_to(tmp_path / "outside/gen")      # G22：整代目录是指向 _gen 之外的链接
    for t in ("/judge/status.json", "/index.json"):
        r = e.call("GET", f"/m/v1/sync/g/{D}/20000101T000000Z{t}")
        assert r.status == 404 and "不该出去" not in r.body.decode(), t


def test_g07_query_string_is_refused_before_routing(env):
    e = env
    for t in ("/m/v1/sync/latest?x=1", "/m/v1/me/chain/head?", "/m/v1/sync/latest#a", e.g + "/judge/status.json?uid=u01"):
        r = e.call("GET", t)
        assert r.status == 404 and r.json["code"] == "query", t
    assert e.call("GET", "/m/v1/nope").json["code"] == "no_route"
    assert e.state.rows("audit.jsonl")[-2]["route"] == "-"


def test_g23_last_export_is_for_the_owner_only(env):
    e = env
    _w(e.world.out_root / "last_run.json", {"finished_at": "2026-11-07T02:00:00+08:00", "rc": 3, "published": True, "unchanged": False, "data_date": D,
                                           "error": None, "generation": "x"})
    m = e.add_user("u02", True)
    mine = e.call("GET", "/m/v1/sync/latest").json["data"]["last_export"]
    assert mine == {"finished_at": "2026-11-07T02:00:00+08:00", "rc": 3, "published": True, "unchanged": False, "data_date": D}
    r = e.call("GET", "/m/v1/sync/latest", None, m)
    assert r.json["data"]["last_export"] is None and b"finished_at" not in r.body


def test_lan_listening_requires_tls(env, tmp_path):
    for host in ("192.168.1.20", "10.0.0.5", "100.64.0.1"):                              # 局域网（显式放行时）和 tailnet 都要 TLS
        with pytest.raises(ValueError, match="TLS"):
            gwmain.serve(env.gw, host, 0, allow_lan=True)                               # 没有证书：在绑定端口之前就拒绝
        with pytest.raises(ValueError, match="TLS"):
            gwmain.serve(env.gw, host, 0, cert=str(tmp_path / "c.pem"), allow_lan=True)   # 只给一半也不行
    srv = gwmain.serve(env.gw, "127.0.0.1", 0)                                           # 本机可以不带：只给联调和测试用
    srv.server_close()


# ============================================================================ APP-B4：网关日志增量读
def test_gateway_logs_are_read_incrementally(env):
    e = env
    t = e.state.tail("actions.jsonl")
    assert e.state.rows("actions.jsonl") == [] and t.read_bytes == 0
    e.action(PO[0])
    p = e.state.root / "actions.jsonl"
    size1 = p.stat().st_size
    assert len(e.state.rows("actions.jsonl")) == 2 and t.read_bytes == size1
    e.state.rows("actions.jsonl")
    e.call("GET", "/m/v1/me/chain/head")
    assert t.read_bytes == size1                                                        # 没有新内容：一个字节都不再读
    e.action(CARD)
    assert len(e.state.rows("actions.jsonl")) == 6 and t.read_bytes == p.stat().st_size  # 只读了新增的四行
    assert t.total_read == p.stat().st_size                                             # 读了这么多次，每个字节只读过一遍
    with open(p, "ab") as f:
        f.write(b'{"t":"done","uid":"u01"')                                             # 半行：先不读
    n = t.read_bytes
    assert len(e.state.rows("actions.jsonl")) == 6 and t.read_bytes == n and e.state.bad_lines("actions.jsonl") == 1
    e.action(PO[1])                                                                      # 追加时补上换行：半行成了一行坏行，后面的照读
    assert len(e.state.rows("actions.jsonl")) == 8 and t.bad == 1 and t.pending() is False
    lines = p.read_bytes().split(b"\n")
    p.write_bytes(b"\n".join(lines[:3]) + b"\n")                                         # 文件变短：从头重读
    assert len(e.state.rows("actions.jsonl")) == 3 and t.bad == 0
    old = p.read_bytes()
    p.unlink()
    assert e.state.rows("actions.jsonl") == []
    p.write_bytes(old)                                                                   # 换了一个文件：从头重读
    assert len(e.state.rows("actions.jsonl")) == 3
    other = State(e.state.root)                                                          # 另一个进程（比如导出）各读各的
    assert len(other.rows("actions.jsonl")) == 3


def test_replay_and_idempotency_still_hold_with_the_incremental_log(env):
    e = env
    idem = secrets.token_hex(16)
    first = e.action(CARD, idem=idem).json["data"]
    for _ in range(3):
        again = e.action(CARD, idem=idem).json["data"]
        assert again == first | {"replay": True}
    assert len(e.actions_on_chain()) == 2 and e.action(CARD, idem=idem, did="不照做").status == 409
    fresh = Gateway(Config(snapshots=e.world.out_root, ledger_dir=e.world.ledger_dir, state=State(e.state.root), clock=lambda: e.now[0],
                           write_per_min=1000, read_per_min=100000))                    # 网关重启：从文件重建，不靠内存
    e.gw = fresh
    assert e.action(CARD, idem=idem).json["data"] == first | {"replay": True} and len(e.actions_on_chain()) == 2


# ============================================================================ Judge B3 的条件（D1 事后改动 18、增补 W18）
SEPS = [" ", " ", "\u0085"]
ODD = "量价背离 等回踩 再看\u0085完"


# ---------------------------------------------------------------------------- BL-6：行分隔符
@pytest.mark.parametrize("w_mode", [False, True])
def test_bl6_line_separators_in_user_text_are_refused_in_both_modes(tmp_path, w_mode):
    e = Env(tmp_path, user_chain=w_mode)
    n = len(Chain(e.world.ledger_dir).read())
    for sep in SEPS:
        for k in ("note", "falsify"):
            r = e.action(PO[0], **{k: f"看好{sep}再等等"})
            assert r.status == 422 and r.json["code"] == "text" and sep not in r.body.decode("utf-8"), (sep, k)
    assert len(Chain(e.world.ledger_dir).read()) == n and not (e.world.ledger_dir / "users").exists()
    assert Chain(e.world.ledger_dir).verify(Calendar(DAYS))["ok"]
    assert e.action(PO[0], note="看好\n再等等").status == 200                             # 普通换行不受影响
    assert Chain(e.world.ledger_dir).verify(Calendar(DAYS))["ok"]


def test_bl6_gateway_and_export_read_a_chain_whose_freeze_text_has_line_separators(tmp_path):
    """冻结的内容不拒绝：照常冻结，写出来是转义的。网关的索引、导出的读链、完整校验都读得回来，之后照常能记。"""
    e = Env(tmp_path)
    it = make_item(D, "brain", "600519.SH", "caution", "risk", "none", rationale=ODD)
    _odd_freeze(e, D, "brain", [it], next_session=NEXT)
    raw = (e.world.ledger_dir / "chain.jsonl").read_bytes()
    full = Chain(e.world.ledger_dir).read()
    assert len(raw.decode("utf-8").splitlines()) == raw.count(b"\n") == len(full) and full[-1]["items"][0]["rationale"] == ODD
    idx = ChainIndex(e.world.ledger_dir).refresh()
    assert idx["hash_ok"] and len(idx["rows"]) == len(full)
    rc = read_chain(e.world.ledger_dir)
    assert rc["hash_ok"] and rc["rows"][-1]["items"][0]["rationale"] == ODD
    assert Chain(e.world.ledger_dir).verify(Calendar(DAYS))["ok"]
    r = e.action(it["item_id"], section="brain")
    assert r.status == 200 and Chain(e.world.ledger_dir).verify(Calendar(DAYS))["ok"]
    today, dec = reexport(e)
    assert dec["status"] == "ok" and it["item_id"] in [x["item_id"] for x in dec["data"]["days"][0]["items"]]


# ---------------------------------------------------------------------------- BL-3 残留：目录是临时的，里面的文件是链接出来的
def _fake_prod(tmp_path, monkeypatch) -> Path:
    """拿临时目录当“生产数据根”，里面放一条合成的主链。不碰真的。"""
    prod = tmp_path / "fakeprod/data"
    led = prod / gwapp.PRODUCTION_LEDGER_REL
    Chain(led, clock=lambda: NOW).append(freeze_event(Calendar(DAYS), "paper_orders", [make_item(D, "paper_orders", "600000.SH", "buy", "buy", "buy")]))
    monkeypatch.setattr(gwapp, "PRODUCTION_ROOTS", (prod,))
    return led


def _bytes(d: Path) -> tuple:
    return tuple((d / n).read_bytes() if (d / n).exists() else None for n in ("chain.jsonl", "head.json"))


LINKS = ["chain 符号链接", "chain 硬链接", "head 符号链接", "lock 符号链接", "status 符号链接", "views 目录是符号链接", "users 目录是符号链接",
         "views 里的 chain 是符号链接", "index 目录是符号链接", "index.json 符号链接", "views 里的 index 是符号链接"]


@pytest.mark.parametrize("how", LINKS)
def test_bl3_file_level_links_are_refused_at_start(tmp_path, monkeypatch, how):
    prod = _fake_prod(tmp_path, monkeypatch)
    st = os.stat(prod / "chain.jsonl")
    assert gwapp._production_inodes() == {(st.st_dev, st.st_ino)}
    before = _bytes(prod)
    led = tmp_path / "bypass"
    led.mkdir()
    for n in ("chain.jsonl", "head.json"):
        shutil.copy(prod / n, led / n)
    state = State(tmp_path / "state")
    Gateway(Config(snapshots=tmp_path / "snap", ledger_dir=led, state=state))            # 整份复制出来的：可以
    if how == "chain 符号链接":
        (led / "chain.jsonl").unlink()
        (led / "chain.jsonl").symlink_to(prod / "chain.jsonl")
    elif how == "chain 硬链接":
        (led / "chain.jsonl").unlink()
        os.link(prod / "chain.jsonl", led / "chain.jsonl")
    elif how == "head 符号链接":
        (led / "head.json").unlink()
        (led / "head.json").symlink_to(prod / "head.json")
    elif how == "lock 符号链接":
        (led / ".lock").symlink_to(prod / ".lock")
    elif how == "status 符号链接":
        (led / "status.json").symlink_to(prod / "status.json")                           # 悬空的链接也算
    elif how == "views 目录是符号链接":
        (led / "views").symlink_to(prod)
    elif how == "users 目录是符号链接":
        (tmp_path / "elsewhere").mkdir()
        (led / "users").symlink_to(tmp_path / "elsewhere")
    elif how == "views 里的 chain 是符号链接":
        (led / "views").mkdir()
        (led / "views/chain.jsonl").symlink_to(prod / "chain.jsonl")
    elif how == "index 目录是符号链接":
        (led / "index").symlink_to(prod / "index")                                       # 键文件会写进生产的索引目录
    elif how == "index.json 符号链接":
        (led / "index.json").symlink_to(prod / "index.json")
    elif how == "views 里的 index 是符号链接":
        (led / "views").mkdir()
        (led / "views/index").symlink_to(prod / "index")
    for uc in (False, True):
        with pytest.raises(gwapp.ConfigError, match="链接"):
            Gateway(Config(snapshots=tmp_path / "snap", ledger_dir=led, state=state, user_chain=uc))
        with pytest.raises(gwapp.ConfigError, match="链接"):
            gwapp.check_config(Config(snapshots=tmp_path / "snap", ledger_dir=led, state=state, user_chain=uc, production_ledger=True))   # 开关不放行链接
    assert _bytes(prod) == before and os.stat(prod / "chain.jsonl").st_mode & 0o777 == 0o444


def test_bl3_same_file_as_the_production_chain_needs_the_switch(tmp_path, monkeypatch):
    led = tmp_path / "led"
    Chain(led, clock=lambda: NOW).append(freeze_event(Calendar(DAYS), "paper_orders", []))
    st = os.stat(led / "chain.jsonl")
    state = State(tmp_path / "state")
    Gateway(Config(snapshots=tmp_path / "snap", ledger_dir=led, state=state))
    monkeypatch.setattr(gwapp, "_production_inodes", lambda: {(st.st_dev, st.st_ino)})   # 设备号和 inode 与生产主链相同：就是同一个文件
    with pytest.raises(gwapp.ConfigError, match="--production-ledger"):
        Gateway(Config(snapshots=tmp_path / "snap", ledger_dir=led, state=state))
    Gateway(Config(snapshots=tmp_path / "snap", ledger_dir=led, state=state, production_ledger=True))
    monkeypatch.setattr(gwapp, "_production_inodes", lambda: {(st.st_dev, st.st_ino + 1)})
    Gateway(Config(snapshots=tmp_path / "snap", ledger_dir=led, state=state))


@pytest.mark.parametrize("w_mode", [False, True])
def test_bl3_links_planted_after_start_are_caught_before_each_write(tmp_path, w_mode):
    e = Env(tmp_path, user_chain=w_mode)
    led = e.world.ledger_dir
    victim = tmp_path / "victim"
    shutil.copytree(led, victim)
    before = _bytes(victim)
    seen = {"ref_kind": "freeze", "ref": e.refs()["paper_orders"], "item_id": PO[0], "client": "a1"}
    p, saved = led / "chain.jsonl", tmp_path / "saved.jsonl"
    os.rename(p, saved)
    for plant in (lambda: p.symlink_to(victim / "chain.jsonl"), lambda: os.link(victim / "chain.jsonl", p)):
        plant()
        for r in (e.action(PO[0]), e.call("POST", "/m/v1/me/seen", seen)):
            assert r.status == 503 and r.json["code"] == "ledger" and "链接" in r.json["reason"]
        p.unlink()
    os.rename(saved, p)
    assert _bytes(victim) == before and os.stat(victim / "chain.jsonl").st_nlink == 1
    assert e.action(PO[0]).status == 200
    if w_mode:
        up, usaved = uchain(e).path, tmp_path / "u.jsonl"
        os.rename(up, usaved)
        os.link(usaved, up)                                                              # 用户链自己的文件多了一个硬链接
        r = e.action(PO[1])
        assert r.status == 503 and r.json["code"] == "ledger" and usaved.read_bytes().count(b"\n") == 1
        up.unlink()
        os.rename(usaved, up)
        assert e.action(PO[1]).status == 200 and uverify(e)["ok"]


def test_bl3_chain_append_does_not_follow_a_symlink(tmp_path, monkeypatch):
    real = tmp_path / "real"
    Chain(real, clock=lambda: NOW).append(freeze_event(Calendar(DAYS), "paper_orders", []))
    before = _bytes(real)
    d = tmp_path / "link"
    d.mkdir()
    (d / "chain.jsonl").symlink_to(real / "chain.jsonl")
    shutil.copy(real / "head.json", d / "head.json")
    drift = {"kind": "drift", "key": f"drift:{D}:veto:1", "decision_date": D, "section": "veto", "note": "变了", "old_sha256": "a" * 64, "new_sha256": "b" * 64}
    with pytest.raises(ChainError, match="符号链接"):
        Chain(d, clock=lambda: NOW).append(drift)
    assert _bytes(real) == before and os.stat(real / "chain.jsonl").st_mode & 0o777 == 0o444 and _bytes(d)[1] == before[1]
    monkeypatch.setattr(Path, "is_symlink", lambda self: False)                          # 就算先前那一眼没看出来，打开时也不跟着链接走
    with pytest.raises(ChainError, match="符号链接"):
        Chain(d, clock=lambda: NOW).append(drift)
    assert _bytes(real) == before


# ---------------------------------------------------------------------------- W18.1、W18.2：用户链上的半批和半行
def _w_half(e) -> str:
    """用户链上留一个 2 条里只写进 1 条的批（哈希链自洽）。"""
    idem = secrets.token_hex(16)
    assert e.action(CARD, idem=idem).status == 200
    ch = uchain(e)
    rewrite(ch, ch.read()[:-1])
    return idem


def test_w18_2_gateway_answers_409_for_incomplete_or_voided_batches(tmp_path):
    e = Env(tmp_path, user_chain=True)
    idem = _w_half(e)
    head = e.call("GET", "/m/v1/me/chain/head").json["data"]["user"]
    assert head["incomplete_batches"] == 1 and head["readable"] is True
    r = e.action(CARD, idem=idem)                                                        # 手机按原编号重发：不能当成成功
    assert r.status == 409 and r.json["code"] == "incomplete_batch" and r.json["data"] is None and len(uchain(e).read()) == 1
    us.write_void(e.world.ledger_dir, "u01", idem, clock=lambda: e.now[0])
    r = e.action(CARD, idem=idem)
    assert r.status == 409 and r.json["code"] == "voided" and len(uchain(e).read()) == 2
    assert e.call("GET", "/m/v1/me/chain/head").json["data"]["user"]["incomplete_batches"] == 0
    i2 = secrets.token_hex(16)
    a = e.action(CARD, idem=i2)                                                          # 新的编号：重新记
    b = e.action(CARD, idem=i2)
    assert a.status == b.status == 200 and a.json["data"]["n"] == 2 and b.json["data"] == a.json["data"] | {"replay": True} and uverify(e)["ok"]


def test_w18_1_gateway_says_503_on_a_torn_user_chain_and_has_no_repair_route(tmp_path):
    e = Env(tmp_path, user_chain=True)
    assert e.action(PO[0]).status == 200
    p = uchain(e).path
    torn = p.read_bytes() + b'{"kind":"user_act'
    os.chmod(p, 0o644)
    p.write_bytes(torn)
    seen = {"ref_kind": "freeze", "ref": e.refs()["paper_orders"], "item_id": PO[1], "client": "a1"}
    for r in (e.action(PO[1]), e.call("POST", "/m/v1/me/seen", seen)):
        assert r.status == 503 and r.json["code"] == "user_chain" and "user_act" not in r.body.decode("utf-8")
    assert e.call("GET", "/m/v1/me/chain/head").json["data"]["user"]["readable"] is False
    assert p.read_bytes() == torn                                                        # 网关不动它
    for path in ("/m/v1/me/repair-tail", "/m/v1/me/void", "/m/v1/owner/repair-tail", "/m/v1/owner/void-batch"):
        assert e.call("POST", path, {}).status == 404
    assert not any("repair" in name or "void" in name for _m, _re, name, _h, _need in e.gw.routes)
    assert us.repair_tail(e.world.ledger_dir, "u01", clock=lambda: e.now[0])["mode"] == "moved"      # 只有电脑上的命令能修
    assert e.action(PO[1]).status == 200 and uverify(e)["ok"]
    assert e.call("GET", "/m/v1/me/chain/head").json["data"]["user"] == {"seq": 2, "hash": uchain(e).read()[-1]["hash"], "readable": True,
                                                                         "incomplete_batches": 0}


# ---------------------------------------------------------------------------- W18.3：没有给用户看过的冻结事件
@pytest.mark.parametrize("w_mode", [False, True])
def test_w18_3_not_shown_freeze_is_refused_in_both_modes(tmp_path, w_mode):
    e = Env(tmp_path, user_chain=w_mode)
    it = make_item(D, "brain", "600519.SH", "caution", "risk", "none")
    ref = _odd_freeze(e, D, "brain", [it], next_session=NEXT, shown_to_user=False)["hash"][:16]
    r = e.call("POST", "/m/v1/me/actions", {"idem": secrets.token_hex(16), "item_id": it["item_id"], "view_ref": {"ref_kind": "freeze", "ref": ref},
                                            "did": "照做", "client": "a1"})
    assert r.status == 422 and r.json["code"] == "version"
    r = e.call("POST", "/m/v1/me/seen", {"ref_kind": "freeze", "ref": ref, "item_id": it["item_id"], "client": "a1"})
    assert r.status == 422 and r.json["code"] == "version"
    assert e.actions_on_chain() == [] and not (e.world.ledger_dir / "users").exists() and not (e.state.root / "receipts.jsonl").exists()


# ---------------------------------------------------------------------------- 认领（W16.5，按 W18.4 第 3 条）
def _lose_power_after_intent(monkeypatch, idem: str) -> None:
    real = State.append
    fails = []

    def flaky(self, name, rec):
        if name == "actions.jsonl" and rec.get("t") == "intent" and rec.get("idem") == idem and not fails:
            fails.append(1)
            real(self, name, rec)
            raise OSError("写完“准备写”就断电")                                           # 链还没有写
        return real(self, name, rec)
    monkeypatch.setattr(State, "append", flaky)


def _cli_row(e, **kw) -> dict:
    """命令行（或别的写入者）直接写在主链上的一条动作：网关日志里没有它，没有被任何编号认领。"""
    return Chain(e.world.ledger_dir, clock=lambda: e.now[0]).append(
        {"kind": "user_action", "item_id": PO[0], "decision_date": D, "did": "照做", "falsify": None, "fraction": None, "note": None,
         "act_deadline": "2026-11-09T15:00:00.000000+08:00"} | kw)


def test_k26_adoption_needs_the_row_to_be_newer_than_the_intent(env, monkeypatch):
    e = env
    old = _cli_row(e)                                                                    # 早先记的，内容相同，没有被认领过
    e.now[0] = NOW + timedelta(minutes=10)
    idem = secrets.token_hex(16)
    _lose_power_after_intent(monkeypatch, idem)
    assert e.action(PO[0], idem=idem).status == 500 and len(e.actions_on_chain()) == 1
    r = e.action(PO[0], idem=idem)                                                       # 那条旧的早于“准备写”：不是这次点击写的，不能认领
    assert r.status == 200 and len(e.actions_on_chain()) == 2 and r.json["data"]["seq"] == e.actions_on_chain()[-1]["seq"] != old["seq"]
    assert [x["adopted"] for x in e.state.rows("actions.jsonl") if x["t"] == "done"] == [False]


@pytest.mark.parametrize("diff", [{"fraction": 0.3}, {"falsify": "跌破 20 日线"}, {"note": "再看看"}, {}])
def test_w18_4_adoption_compares_fraction_falsify_and_note(env, monkeypatch, diff):
    e = env
    idem = secrets.token_hex(16)
    _lose_power_after_intent(monkeypatch, idem)
    want = {"did": "部分照做", "fraction": 0.5}
    assert e.action(PO[0], idem=idem, **want).status == 500 and e.actions_on_chain() == []
    e.now[0] = NOW + timedelta(minutes=1)
    other = _cli_row(e, **(want | diff))                                                 # 断电之后链上出现一条：同一个条目、同样是部分照做
    r = e.action(PO[0], idem=idem, **want)
    done = [x for x in e.state.rows("actions.jsonl") if x["t"] == "done"]
    assert r.status == 200 and len(done) == 1
    if diff:                                                                             # 有一项不同：不是这次点击要写的那一条，照常写一条新的
        acts = e.actions_on_chain()
        assert len(acts) == 2 and done[0]["adopted"] is False and r.json["data"]["seq"] == acts[-1]["seq"] != other["seq"]
        assert (acts[-1]["fraction"], acts[-1]["falsify"], acts[-1]["note"]) == (0.5, None, None)
    else:                                                                                # 全部相同：认领它，不再写
        assert len(e.actions_on_chain()) == 1 and done[0]["adopted"] is True and r.json["data"]["seq"] == other["seq"]


# ---------------------------------------------------------------------------- 客户端 C3 的 Judge：重放响应里带第一次写入的 did
@pytest.mark.parametrize("target", [PO[0], CARD])
def test_replay_response_carries_the_did_first_written(tmp_path, target):
    e = Env(tmp_path, user_chain=True)
    idem = secrets.token_hex(16)
    first = e.action(target, idem=idem, did="部分照做", fraction=0.5).json["data"]
    assert first["did"] == "部分照做" and first["replay"] is False
    same = e.action(target, idem=idem, did="部分照做", fraction=0.5).json["data"]            # 正常重放：did 与请求的相同
    assert same == first | {"replay": True}
    other = e.action(target, idem=idem, did="不照做")                                        # 同一个编号、内容不同：返回第一次的，did 是链上那个
    assert other.status == 200 and other.json["data"] == first | {"replay": True} and other.json["data"]["did"] != "不照做"
    assert other.json["data"]["seq"] == first["seq"] == uchain(e).read()[0]["seq"] and {r["did"] for r in uchain(e).read()} == {"部分照做"}


def test_fallback_response_also_carries_did(env):
    e = env
    idem = secrets.token_hex(16)
    a = e.action(PO[0], idem=idem, did="不照做").json["data"]
    b = e.action(PO[0], idem=idem, did="不照做").json["data"]
    assert a["did"] == b["did"] == "不照做" and b["replay"] is True and b["seq"] == a["seq"]
    assert e.action(PO[0], idem=idem, did="照做").status == 409                              # 退路：内容不同是 409，不会拿到别的 did


# ============================================================================ APP-B5
def test_b5_snapshot_and_state_dirs_must_be_outside_production_and_personal_roots(tmp_path, monkeypatch):
    prod = tmp_path / "fakeprod/data"                                                    # 拿临时目录当“生产数据根”
    (prod / "line_a_v2").mkdir(parents=True)
    (tmp_path / "lnk").symlink_to(prod / "line_a_v2")
    monkeypatch.setattr(gwapp, "PRODUCTION_ROOTS", (prod,))
    led, snap = tmp_path / "led", tmp_path / "snap"
    ok_state = State(tmp_path / "state")
    Gateway(Config(snapshots=snap, ledger_dir=led, state=ok_state))
    for bad in (prod, prod / "line_a_v2", prod / "line_a_v2/x/y", tmp_path / "lnk", tmp_path / "lnk/sub", prod / "a/../line_a_v2"):
        for pl in (False, True):                                                         # --production-ledger 也不放行这两个目录
            with pytest.raises(gwapp.ConfigError, match="快照目录"):
                Gateway(Config(snapshots=bad, ledger_dir=led, state=ok_state, production_ledger=pl))
    st = State.__new__(State)                                                            # 不真的去建那个目录：只看配置检查
    for bad in (prod / "state", tmp_path / "lnk/state"):
        st.root = bad
        with pytest.raises(gwapp.ConfigError, match="状态目录"):
            gwapp.check_config(Config(snapshots=snap, ledger_dir=led, state=st))
    personal = Path(gwapp.PERSONAL_PREFIX)
    for bad in (personal, personal / "personal", personal / "personal/x"):               # 只比写法，不碰那个目录（文件审计钩子守着）
        with pytest.raises(gwapp.ConfigError, match="个人目录"):
            gwapp.check_config(Config(snapshots=bad, ledger_dir=led, state=ok_state))
        st.root = bad
        with pytest.raises(gwapp.ConfigError, match="个人目录"):
            gwapp.check_config(Config(snapshots=snap, ledger_dir=led, state=st))
    assert sorted(x.name for x in prod.iterdir()) == ["line_a_v2"] and list((prod / "line_a_v2").iterdir()) == []      # 被拒的配置什么都没有写


# ---------------------------------------------------------------------------- 站长持仓的比例版：网关只原样读内存文件系统上的文件
@pytest.fixture
def shm():
    d = shm_guard.mkdtemp("qm-b5-gw-")                                  # 测试进程被强杀也会删掉（S2-6）
    yield d
    shm_guard.release(d)


def _put_ratio(root: Path, uid="u01", body=b'{"status":"ok","data":{"page_raw":"{}"}}', mode=0o600) -> Path:
    d = root / "users" / uid
    d.mkdir(parents=True, exist_ok=True)
    f = d / "holdings_ratio.json"
    f.write_bytes(body)
    os.chmod(f, mode)
    return f


def test_b5_holdings_ratio_route_serves_the_tmpfs_file_as_raw_bytes_to_the_owner_only(tmp_path, shm):
    e = Env(tmp_path, holdings_dir=shm)
    url = "/m/v1/me/holdings_ratio.json"
    r = e.call("GET", url)
    assert r.status == 200 and r.json["status"] == "missing" and r.json["data"] is None and "还没有生成" in r.json["reason"]      # 重启后还没重新生成：不是 404、500
    body = '{"status":"ok","data":{"page_raw":"{\\"a\\":1.0}"},"x":"原样，不重新序列化  "}'.encode()
    f = _put_ratio(shm, body=body)
    r = e.call("GET", url)
    assert r.status == 200 and r.body == body and r.headers["X-QM-Sha256"] == hashlib.sha256(body).hexdigest() and r.headers["Cache-Control"] == "no-store"
    member, reader = e.add_user("u02", False), e.add_user("u03", True)
    _put_ratio(shm, "u02", b'{"leak":1}')                                # 就算有人在成员的目录里放了文件，也不发
    for dev in (member, reader):
        r = e.call("GET", url, None, dev)
        assert r.status == 403 and b"leak" not in r.body and body not in r.body
    assert e.call("GET", url + "?uid=u01").status == 404 and e.call("GET", "/m/v1/me/holdings_ratio").status == 404
    assert e.call("POST", url, {}).status == 404 and e.call("GET", url, dev=None).status == 401
    for g in ("me", "research", "ops", "judge"):                          # 它不在任何一代快照里
        assert e.call("GET", f"{e.g}/{g}/holdings_ratio.json").status in (403, 404)
    assert not list(e.world.out_root.rglob("holdings_ratio*"))
    for mode in (0o644, 0o660, 0o604):                                    # 文件属性不对：不发
        os.chmod(f, mode)
        r = e.call("GET", url)
        assert r.status == 200 and r.json["status"] == "missing" and "属性" in r.json["reason"] and body not in r.body
    os.chmod(f, 0o600)
    os.link(f, shm / "other")                                            # 多了一个硬链接
    assert e.call("GET", url).json["status"] == "missing"
    (shm / "other").unlink()
    assert e.call("GET", url).body == body
    f.unlink()
    disk = tmp_path / "disk.json"
    disk.write_bytes(b'{"from":"disk"}')
    os.chmod(disk, 0o600)
    f.symlink_to(disk)                                                   # 符号链接指到磁盘上：不跟着走
    r = e.call("GET", url)
    assert r.json["status"] == "missing" and b"disk" not in r.body
    f.unlink()
    _put_ratio(shm, body=b"x" * (gwapp.MAX_HOLDINGS_BYTES + 1))
    assert e.call("GET", url).json["status"] == "missing"
    audit = (e.state.root / "audit.jsonl").read_text()
    assert "me/holdings_ratio" in audit and "page_raw" not in audit


def test_b5_holdings_dir_must_be_tmpfs_and_is_optional(tmp_path, shm, monkeypatch):
    e = Env(tmp_path)                                                    # 没有配置：有这条路由，回答 missing
    r = e.call("GET", "/m/v1/me/holdings_ratio.json")
    assert r.status == 200 and r.json["status"] == "missing" and "没有配置" in r.json["reason"]
    st = State(tmp_path / "state2")
    for bad, why in ((tmp_path / "on_disk", "内存文件系统"), (e.world.out_root, "内存文件系统"), (Path(gwapp.PERSONAL_PREFIX) / "personal", "个人目录")):
        with pytest.raises(gwapp.ConfigError, match=why):
            Gateway(Config(snapshots=tmp_path / "snap", ledger_dir=tmp_path / "led2", state=st, holdings_dir=bad))
    (shm / "lnk").symlink_to(tmp_path)                                    # 内存文件系统上的符号链接，指向磁盘
    with pytest.raises(gwapp.ConfigError, match="内存文件系统"):
        Gateway(Config(snapshots=tmp_path / "snap", ledger_dir=tmp_path / "led2", state=st, holdings_dir=shm / "lnk"))
    Gateway(Config(snapshots=tmp_path / "snap", ledger_dir=tmp_path / "led2", state=st, holdings_dir=shm))
    monkeypatch.setenv("QM_MOBILE_EXPORT_ROOT", str(tmp_path / "snap"))
    monkeypatch.setenv("QM_MOBILE_GW_STATE", str(tmp_path / "state2"))
    monkeypatch.setenv("QM_DECISION_LEDGER_DIR", str(tmp_path / "led2"))
    assert gwmain.config_from_env().holdings_dir is None
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_DIR", str(shm))
    assert gwmain.config_from_env().holdings_dir == shm
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_DIR", str(tmp_path / "on_disk"))
    with pytest.raises(gwapp.ConfigError):
        gwmain.config_from_env()


def test_b5_task_output_goes_through_the_gateway_unchanged(tmp_path, shm, monkeypatch):
    """一次性任务写、网关读，中间不经过磁盘：手机拿到的字节就是任务写下的字节，用里面的原文能复算旁路事件的摘要。"""
    from quantmind.v2.decision_ledger import views as vw
    from quantmind.v2.mobile_holdings import task
    e = Env(tmp_path, holdings_dir=shm)
    monkeypatch.setenv("QM_MOBILE_HOLDINGS", "1")
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_DIR", str(shm))
    monkeypatch.setenv("QM_DECISION_VIEW_LOG", "1")
    monkeypatch.setenv("QM_DECISION_LEDGER_DIR", str(e.world.ledger_dir))
    diag = {"as_of": D, "holdings": [{"ticker": "600000.SH", "name": "浦发银行", "action": "坚定持有", "position": {"market_value": 31415926.5, "shares": 27182800,
                                                                                                                  "holding_days": 9}}]}

    class FakeStore:
        def list_accounts(self):
            return [{"name": "金丝雀账户甲"}]
    rc, st = task.run(clock=lambda: e.now[0], open_store=FakeStore, diagnose=lambda s, a: diag)
    assert rc == 0 and st["published"]
    r = e.call("GET", "/m/v1/me/holdings_ratio.json")
    assert r.status == 200 and r.body == (shm / "users/u01/holdings_ratio.json").read_bytes() and r.headers["X-QM-Sha256"] == st["sha256"]
    d = json.loads(r.body)["data"]
    assert d["page"]["holdings"] == [{"ticker": "600000.SH", "name": "浦发银行", "weight_pct": 100.0, "holding_days": 9, "action": "坚定持有", "rules": []}]
    for c in (b"31415926", b"27182800", "金丝雀".encode()):
        assert c not in r.body
    rows = vw.view_chain(e.world.ledger_dir).read()
    assert vw.check_page(rows, json.loads(d["page_raw"]))["matches"][0]["page"] == "diagnosis_ratio"
    pv = d["items"][0]["decision_item_id"]
    r = e.action(pv, view_ref={"ref_kind": "view", "ref": d["view"]["digest"][:16]})        # 个人持仓的行本阶段还不能在手机上记录（退路模式）
    assert r.status == 422 and r.json["code"] == "not_yet"
    assert not list(e.world.out_root.rglob("holdings_ratio*")) and b"600000.SH\",\"weight_pct" not in b"".join(
        x.read_bytes() for x in e.world.out_root.rglob("*") if x.is_file() and "users" in x.parts)


# ============================================================================ APP-B6：所有 4xx 都带非空的 code；主链尾部坏了 503
_SEEN_4XX: list = []


@pytest.fixture(autouse=True)
def every_4xx_carries_a_code(monkeypatch):
    """本文件的每个测试里，网关发出的每个 4xx 都要带非空的 code（客户端只认带 code 的 4xx 为“被拒”）。"""
    real = Gateway._json
    seen: list = []

    def spy(self, status, obj, now):
        seen.append((status, obj.get("code"), obj.get("reason")))
        return real(self, status, obj, now)
    monkeypatch.setattr(Gateway, "_json", spy)
    yield
    _SEEN_4XX.extend(s for s in seen if 400 <= s[0] < 500)
    bad = [s for s in seen if 400 <= s[0] < 500 and not (isinstance(s[1], str) and s[1])]
    assert bad == [], bad


def _reject_calls(path: Path) -> list:
    import ast
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "RejectError"]


def _code_of(call) -> str | None:
    """RejectError(状态, 原因, code) 的 code：字面量直接给；`e.code or "refused"` 给 "refused"（e.code 的取值在 users.RefusedError 里）。"""
    import ast
    arg = call.args[2] if len(call.args) >= 3 else next((k.value for k in call.keywords if k.arg == "code"), None)
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value:
        return arg.value
    if isinstance(arg, ast.BoolOp) and isinstance(arg.op, ast.Or) and isinstance(arg.values[-1], ast.Constant) and arg.values[-1].value:
        return arg.values[-1].value
    return None


def test_b6_every_reject_in_the_gateway_source_names_a_code():
    """静态枚举：网关源码里每一处 RejectError 都带非空的 code；不带 code 构造不出来。"""
    calls = _reject_calls(REPO / "quantmind/v2/mobile_gw/app.py")
    assert len(calls) >= 50
    missing = [c.lineno for c in calls if _code_of(c) is None]
    assert missing == [], f"这些行的 RejectError 没有 code：{missing}"
    with pytest.raises(TypeError):
        gwapp.RejectError(404, "没有这个接口")
    with pytest.raises(ValueError):
        gwapp.RejectError(404, "没有这个接口", "")


def _doc_codes() -> set:
    import re
    text = (REPO / "docs/v2/mobile_gateway.md").read_text(encoding="utf-8")
    sec = text[text.index("### 2.1 被拒的代号"):]
    sec = sec[: sec.index("\n## ")]
    return set(re.findall(r"^\| `([a-z_0-9]+)` \|", sec, flags=re.M))


def _refused_codes() -> set:
    import re
    text = (REPO / "quantmind/v2/decision_ledger/users.py").read_text(encoding="utf-8")
    return set(re.findall(r'RefusedError\([^)]*?, "([a-z_]+)"\)', text)) | {"refused"}


def _ask_failed_codes() -> set:
    import re
    text = (REPO / "quantmind/v2/mobile_gw/ask.py").read_text(encoding="utf-8")
    return set(re.findall(r'AskFailed\(\d+,\s*"([a-z_]+)"', text))


def test_b6_the_code_table_in_the_gateway_notes_covers_every_code():
    codes = ({_code_of(c) for c in _reject_calls(REPO / "quantmind/v2/mobile_gw/app.py")} | _refused_codes() | _ask_failed_codes()
             | {"http_400", "http_414", "http_431"})
    doc = _doc_codes()
    assert codes - doc == set(), f"说明文件的代号表里少了：{sorted(codes - doc)}"


def test_b6_each_4xx_path_answers_with_its_code(tmp_path):
    """动态枚举：能从外面构造出来的每一种 4xx，代号都对。"""
    e = Env(tmp_path, gate="g-" + "7" * 20)
    gate = {"x-qm-gate": "g-" + "7" * 20}
    m = e.add_user("u02", False)
    ref = e.refs()["paper_orders"]
    act = {"idem": secrets.token_hex(16), "item_id": PO[0], "view_ref": {"ref_kind": "freeze", "ref": ref}, "did": "照做", "client": "a1"}

    def call(method, target, body=None, dev="owner", raw=None, headers=None):
        return e.call(method, target, body, dev, raw=raw, headers=gate | (headers or {}))

    cases = [
        (e.call("GET", "/m/v1/sync/latest"), 404, "no_route"),                                     # 门禁头不对：和路由不存在一样
        (call("GET", "/m/v1/nope"), 404, "no_route"),
        (call("PUT", "/m/v1/me/actions", act), 404, "no_route"),
        (call("GET", "/m/v1/sync/latest?x=1"), 404, "query"),
        (call("GET", "/m/v1/sync/latest", dev=None), 401, "unauthenticated"),
        (call("GET", e.g + "/ops/health.json", dev=m), 403, "forbidden"),
        (call("GET", e.g + "/judge/nothing_here.json"), 404, "gone"),
        (call("GET", "/m/v1/sync/g/2026-01-02/20000101T000000Z/judge/status.json"), 404, "gone"),
        (call("POST", "/m/v1/me/actions", raw=b"{"), 422, "json"),
        (call("POST", "/m/v1/me/actions", raw=b"{" + b" " * 9000 + b"}"), 413, "too_large"),
        (call("POST", "/m/v1/me/actions", act | {"recorded_at": "2026-11-06T09:00:00+08:00"}), 422, "fields"),
        (call("POST", "/m/v1/me/actions", act | {"idem": "XYZ"}), 422, "idem_format"),
        (call("POST", "/m/v1/me/actions", act | {"idem": secrets.token_hex(16), "did": "followed"}), 422, "did"),
        (call("POST", "/m/v1/me/actions", act | {"idem": secrets.token_hex(16), "fraction": 0.5}), 422, "fraction"),
        (call("POST", "/m/v1/me/actions", act | {"idem": secrets.token_hex(16), "falsify_code": "nope"}), 422, "falsify_code"),
        (call("POST", "/m/v1/me/actions", act | {"idem": secrets.token_hex(16), "confidence": "很高"}), 422, "confidence"),
        (call("POST", "/m/v1/me/actions", act | {"idem": secrets.token_hex(16), "client": "a b"}), 422, "client"),
        (call("POST", "/m/v1/me/actions", act | {"idem": secrets.token_hex(16), "note": 12}), 422, "text_type"),
        (call("POST", "/m/v1/me/actions", act | {"idem": secrets.token_hex(16), "note": "账户还有 987654.32"}), 422, "text"),
        (call("POST", "/m/v1/me/actions", act | {"idem": secrets.token_hex(16), "view_ref": "x"}), 422, "format"),
        (call("POST", "/m/v1/me/actions", act | {"idem": secrets.token_hex(16), "item_id": 7}), 422, "format"),
        (call("POST", "/m/v1/me/actions", act | {"idem": secrets.token_hex(16), "view_ref": {"ref_kind": "freeze", "ref": "0" * 16}}), 422, "version"),
        (call("POST", "/m/v1/me/seen", {"ref_kind": "freeze", "ref": ref, "item_id": PO[0], "client": "a b"}), 422, "client"),
        (call("POST", "/m/v1/me/seen", {"ref_kind": "freeze", "ref": ref, "item_id": PO[0], "client": "a1"}, dev=m), 403, "forbidden"),
        (call("POST", "/m/v1/owner/devices/d000000000000/revoke", raw=b'{"x": 1}'), 422, "body"),
        (call("POST", "/m/v1/owner/devices/d000000000000/revoke"), 404, "gone"),
        (call("POST", "/m/v1/pair", raw=b"[]", dev=None), 422, "fields"),
        (call("POST", "/m/v1/pair", {"code": "0" * 32, "pub": pub_b64(ec.generate_private_key(ec.SECP256R1())), "name": "x"}, dev=None), 403, "pair"),
        (call("POST", "/m/v1/pair", {"code": "x", "pub": "y"}, dev=None), 422, "pair_format"),
    ]
    idem = secrets.token_hex(16)
    assert call("POST", "/m/v1/me/actions", act | {"idem": idem}).status == 200
    cases.append((call("POST", "/m/v1/me/actions", act | {"idem": idem, "did": "不照做"}), 409, "idem"))
    for i, (r, status, code) in enumerate(cases):
        assert (r.status, r.json["code"]) == (status, code), (i, r.status, r.json)
        assert r.json["status"] == "failed" and r.json["reason"]


def test_b6_http_layer_errors_are_json_with_a_code(env):
    """不经过路由的错误（请求行坏了、长度不对、方法不认识）：标准库原来回 HTML 错误页，现在是同样外形的 JSON，带 code。"""
    import socket
    srv = gwmain.serve(env.gw, "127.0.0.1", 0)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        def raw(req: bytes) -> tuple[int, dict]:
            with socket.create_connection(srv.server_address, timeout=5) as s:
                s.sendall(req)
                buf = b""
                while True:
                    c = s.recv(65536)
                    if not c:
                        break
                    buf += c
            head, _, body = buf.partition(b"\r\n\r\n")
            return int(head.split()[1]), json.loads(body)
        for req, status, code in ((b"GARBAGE\r\n\r\n", 400, "http_400"),
                                  (b"GET /m/v1/sync/latest HTTP/1.1\r\nHost: x\r\nContent-Length: 99999999\r\n\r\n", 413, "too_large"),
                                  (b"GET /m/v1/sync/latest HTTP/1.1\r\nHost: x\r\nContent-Length: -5\r\n\r\n", 413, "too_large"),
                                  (b"GET /" + b"a" * 70000 + b" HTTP/1.1\r\n\r\n", 414, "http_414")):
            st, body = raw(req)
            assert (st, body["code"]) == (status, code), req[:40]
            assert body["status"] == "failed" and body["data"] is None
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.parametrize("damage", ["half", "no_newline"])
def test_c3_gateway_refuses_with_503_when_the_main_chain_tail_is_broken(env, damage):
    """退路模式写的是主链：尾巴坏了，回执和动作都是 503 ledger，什么都不写、不重试、不修（事后改动 19 第 3 条）。"""
    e = env
    ref = e.refs()["paper_orders"]                                                          # 先取好版本：尾巴坏了之后链读不出来
    p = e.world.ledger_dir / "chain.jsonl"
    raw = p.read_bytes()
    os.chmod(p, 0o644)
    p.write_bytes(raw + b'{"kind": "user_act' if damage == "half" else raw[:-1])
    before = p.read_bytes()
    r = e.call("POST", "/m/v1/me/actions", {"idem": secrets.token_hex(16), "item_id": CARD, "view_ref": {"ref_kind": "freeze", "ref": ref}, "did": "照做",
                                             "client": "a1"})
    assert (r.status, r.json["code"]) == (503, "ledger")
    r = e.call("POST", "/m/v1/me/seen", {"ref_kind": "freeze", "ref": ref, "item_id": PO[0], "client": "a1"})
    assert (r.status, r.json["code"]) == (503, "ledger")
    assert p.read_bytes() == before and not (e.world.ledger_dir / "torn").exists()
    assert [x for x in e.state.rows("actions.jsonl") if x.get("t") == "intent"] == []          # 连“准备写”都没有记


@pytest.mark.parametrize("cmd", [["pair"], ["devices"], ["revoke", "--device", "d000000000000"]])
def test_b6_c4_pair_devices_revoke_refuse_a_state_dir_under_production_or_personal(tmp_path, monkeypatch, capsys, cmd):
    """Judge B5 的 C4：命令行的 pair、devices、revoke 与 serve 同一道检查，而且在建任何目录之前就拒绝。"""
    prod = tmp_path / "fakeprod/data"
    (prod / "line_a_v2").mkdir(parents=True)
    monkeypatch.setattr(gwapp, "PRODUCTION_ROOTS", (prod,))
    for bad in (prod / "line_a_v2/gwstate", prod, Path(gwapp.PERSONAL_PREFIX) / "personal/gw"):
        monkeypatch.setenv("QM_MOBILE_GW_STATE", str(bad))
        assert gwmain.main(cmd) == 2
        assert "状态目录" in capsys.readouterr().err
    assert sorted(x.name for x in prod.iterdir()) == ["line_a_v2"] and list((prod / "line_a_v2").iterdir()) == []      # 什么都没有建
    monkeypatch.setenv("QM_MOBILE_GW_STATE", str(tmp_path / "ok_state"))
    assert gwmain.main(["devices"]) == 0                                                  # 正常的目录照常


# ============================================================================ C12：金额版路由（裁决补充 D3'；mobile_gateway.md 6.5 节）
# 金额全部是合成的、一看就是假的；文件内容由测试现造，不经过持仓库
C12_FAKE = ["88888888.88", "77777777.77", "11111111.11", "155555555.54"]
C12_DIGITS = [x.split(".")[0] for x in C12_FAKE]
C12_URL = "/m/v1/me/holdings_amounts.json"


@pytest.fixture(autouse=True)
def c12_no_prctl_in_the_test_process(monkeypatch):
    """本文件里不让测试进程自己变成不可转储：命令行入口的 prctl 换成假的；金额路由的核对当作“已经关掉”。真的调用在子进程里测
    （test_mobile_amounts.py 的 test_c12_entry_points_turn_core_dumps_off、本文件的 test_c12_real_serve_process_is_not_dumpable）。"""
    monkeypatch.setattr(gwmain, "harden", lambda: True)
    monkeypatch.setattr(gwapp, "core_dumps_off", lambda: True)


def _c12_leaks(blob: bytes) -> list:
    return [x for x in C12_FAKE + C12_DIGITS if x.encode() in blob]


def _put_amounts(root: Path, uid="u01", mode=0o600) -> tuple[Path, bytes]:
    body = json.dumps({"schema_version": 1, "status": "ok", "reason": None, "as_of": D, "generated_at": "x", "source": "示例",
                       "data": {"format": "ha-1", "currency": "CNY", "scale": 2, "as_of": D, "ratio_page_sha256": "0" * 64,
                                "holdings": [{"ticker": "600000.SH", "market_value": C12_FAKE[0], "cost": C12_FAKE[1], "unrealized_pnl": C12_FAKE[2]}],
                                "total_market_value": C12_FAKE[3]}}, ensure_ascii=False).encode()
    d = root / "users" / uid
    d.mkdir(parents=True, exist_ok=True)
    f = d / "holdings_amounts.json"
    f.write_bytes(body)
    os.chmod(f, mode)
    return f, body


def test_c12_amounts_route_owner_only_raw_bytes(tmp_path, shm):
    e = Env(tmp_path, holdings_dir=shm)
    r = e.call("GET", C12_URL)
    assert r.status == 200 and r.json["status"] == "missing" and r.json["data"] is None and "还没有生成" in r.json["reason"]
    f, body = _put_amounts(shm)
    r = e.call("GET", C12_URL)
    assert r.status == 200 and r.body == body and r.headers["X-QM-Sha256"] == hashlib.sha256(body).hexdigest() and r.headers["Cache-Control"] == "no-store"
    member, reader = e.add_user("u02", False), e.add_user("u03", True)
    _put_amounts(shm, "u02")                                              # 成员目录里就算有文件，也不发
    for dev in (member, reader):
        r = e.call("GET", C12_URL, None, dev)
        assert r.status == 403 and r.json["code"] == "forbidden" and _c12_leaks(r.body) == []
    assert e.call("GET", C12_URL + "?uid=u01").status == 404 and e.call("GET", "/m/v1/me/holdings_amounts").status == 404
    assert e.call("POST", C12_URL, {}).status == 404 and e.call("GET", C12_URL, dev=None).status == 401
    assert e.call("GET", "/m/v1/owner/holdings/amounts").status == 404     # 旧设想的站长金额接口仍然没有
    for g in ("me", "research", "ops", "judge"):
        assert e.call("GET", f"{e.g}/{g}/holdings_amounts.json").status in (403, 404)
    assert not list(e.world.out_root.rglob("holdings_amounts*"))         # 不在快照里
    for mode in (0o644, 0o660, 0o604):
        os.chmod(f, mode)
        r = e.call("GET", C12_URL)
        assert r.json["status"] == "missing" and "属性" in r.json["reason"] and _c12_leaks(r.body) == []
    os.chmod(f, 0o600)
    os.link(f, shm / "other")
    assert e.call("GET", C12_URL).json["status"] == "missing"
    (shm / "other").unlink()
    f.unlink()
    disk = tmp_path / "disk.json"
    disk.write_bytes(body)
    os.chmod(disk, 0o600)
    f.symlink_to(disk)                                                   # 指到磁盘上的文件：不跟着走
    r = e.call("GET", C12_URL)
    assert r.json["status"] == "missing" and _c12_leaks(r.body) == []
    f.unlink()
    e2 = Env(tmp_path / "noconf")                                        # 没有配置持仓目录：有这条路由，回答 missing
    r = e2.call("GET", C12_URL)
    assert r.status == 200 and r.json["status"] == "missing" and "没有配置" in r.json["reason"]
    r = e.call("GET", "/m/v1/me/holdings_ratio.json")                    # 比例版的原因文字没变
    assert r.json["status"] == "missing" and r.json["reason"] == "持仓比例版还没有生成：任务没有跑成，或电脑重启后还没有重新生成"


def test_c12_capability_header(tmp_path, shm):
    e = Env(tmp_path, holdings_dir=shm)
    m = e.add_user("u02", False)
    _put_ratio(shm, body=b'{"status":"ok","data":{"page_raw":"{}"}}')
    for target, dev in (("/m/v1/sync/latest", "owner"), ("/m/v1/me/holdings_ratio.json", "owner"), (C12_URL, "owner"), (C12_URL, m),
                        ("/m/v1/me/chain/head", m)):
        r = e.call("GET", target, None, dev)
        assert r.headers.get("X-QM-Capabilities") == "holdings_amounts=ha-1", (target, r.status)
    assert e.call("GET", "/m/v1/me/holdings_ratio.json").body == b'{"status":"ok","data":{"page_raw":"{}"}}'      # 比例版的字节不变
    for r in (e.call("GET", C12_URL, dev=None), e.call("GET", "/m/v1/nope", dev=None), e.call("GET", "/m/v1/nope"),
              e.call("GET", "/m/v1/sync/latest?x=1"), e.gw.handle(Request("POST", "/m/v1/pair", {}, b"[]"))):
        assert "X-QM-Capabilities" not in r.headers, r.status            # 没过签名（含验签之前就拒的 404）：不带能力标记


def test_c12_amounts_never_in_audit_state_or_4xx(tmp_path, shm):
    e = Env(tmp_path, holdings_dir=shm)
    _put_amounts(shm)
    m = e.add_user("u02", True)
    gone = e.pair("u01")
    ok = e.call("GET", C12_URL)
    assert ok.status == 200 and _c12_leaks(ok.body) == C12_FAKE + C12_DIGITS
    ts, nonce = str(int(NOW.timestamp())), secrets.token_hex(12)
    others = [e.call("GET", C12_URL, None, m), e.call("GET", C12_URL, dev=None), e.call("GET", C12_URL + "?x=" + C12_FAKE[0]),
              e.call("POST", C12_URL, {"x": C12_FAKE[0]}), e.call("GET", C12_URL, ts=str(int(NOW.timestamp()) - 999)),
              e.call("GET", C12_URL, ts=ts, nonce=nonce), e.call("GET", C12_URL, ts=ts, nonce=nonce)]
    assert e.state.revoke(gone["id"], NOW)
    others += [e.call("GET", C12_URL, None, gone), e.action(note=f"总市值 {C12_FAKE[3]}"), e.action(falsify=f"市值 {C12_FAKE[0]}")]
    lim = Env(tmp_path / "lim", holdings_dir=shm, read_per_min=2)
    others += [lim.call("GET", C12_URL) for _ in range(3)]
    codes = {(r.status, (r.json or {}).get("code")) for r in others}
    assert {(401, "clock"), (401, "replay"), (401, "revoked"), (401, "unauthenticated"), (403, "forbidden"), (404, "no_route"), (404, "query"),
            (422, "text"), (429, "rate")} <= codes, codes
    for r in others:
        if r.status >= 400:
            assert _c12_leaks(r.body) == [], (r.status, r.body[:120])     # 4xx 的 body：固定原因和代号，不回显
    for env_ in (e, lim):
        blob = b"".join(p.read_bytes() for p in env_.state.root.rglob("*") if p.is_file())
        assert _c12_leaks(blob) == []                                     # 审计日志、回执、动作日志、设备表：0 个金额
        for a in env_.state.rows("audit.jsonl"):
            assert set(a) == {"at", "device", "uid", "route", "method", "status", "bytes"}
            assert (a["bytes"] is None) == (a["route"] == "me/holdings_amounts"), a      # 金额版路由不记字节数，别的照旧
    assert _c12_leaks(b"".join(p.read_bytes() for p in e.world.ledger_dir.rglob("*") if p.is_file())) == []


def test_c12_unexpected_error_is_500_with_type_only(tmp_path, shm, monkeypatch):
    e = Env(tmp_path, holdings_dir=shm)
    _put_amounts(shm)

    def boom(p):
        raise ValueError(f"读到了 {C12_FAKE[0]}")
    monkeypatch.setattr(gwapp, "on_memory_fs", boom)
    r = e.call("GET", C12_URL)
    assert r.status == 500 and r.json["code"] == "ValueError" and r.json["reason"] == "网关内部出错" and _c12_leaks(r.body) == []
    assert _c12_leaks((e.state.root / "audit.jsonl").read_bytes()) == []
    last = e.state.rows("audit.jsonl")[-1]
    assert (last["route"], last["status"], last["bytes"]) == ("me/holdings_amounts", 500, None)      # 500 的审计行记下匹配到的路由（S-3）
    _put_ratio(shm)
    monkeypatch.setattr(gwapp, "on_memory_fs", lambda p: (_ for _ in ()).throw(KeyError("x")))
    e.call("GET", "/m/v1/me/holdings_ratio.json")
    last = e.state.rows("audit.jsonl")[-1]
    assert (last["route"], last["status"]) == ("me/holdings_ratio", 500) and isinstance(last["bytes"], int)


def test_c12_server_error_output_has_type_only(env, capfd, monkeypatch):
    """HTTP 服务自己的异常输出（标准库缺省打整段回溯，带消息）只留类型、errno 和最后 3 帧的位置：系统日志里不会出现响应里的内容。"""
    import re
    import socket

    def boom(req):
        raise RuntimeError(f"响应里有金额 {C12_FAKE[0]}")
    srv = gwmain.serve(env.gw, "127.0.0.1", 0)
    monkeypatch.setattr(env.gw, "handle", boom)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        capfd.readouterr()
        with socket.create_connection(srv.server_address, timeout=5) as s:
            s.sendall(b"GET /m/v1/me/holdings_amounts.json HTTP/1.1\r\nHost: x\r\n\r\n")
            buf = b""
            while True:
                c = s.recv(65536)
                if not c:
                    break
                buf += c
        assert buf == b""                                                 # 出错的连接直接关掉，不回内容
        _time.sleep(0.2)
        err = capfd.readouterr().err
        assert "RuntimeError" in err and _c12_leaks(err.encode()) == [] and "Traceback" not in err and "响应里有金额" not in err
        line = json.loads(next(x for x in err.splitlines() if "gateway_error" in x))
        assert set(line) == {"gateway_error", "errno", "where"} and line["gateway_error"] == "RuntimeError" and line["errno"] is None
        assert 1 <= len(line["where"]) <= 3 and all(re.fullmatch(r"[^:/]+\.py:\d+:\w+", w) for w in line["where"])     # 排障用的位置（S-3）
        assert line["where"][-1].endswith(":boom")
    finally:
        srv.shutdown()
        srv.server_close()
    e = OSError(32, f"Broken pipe {C12_FAKE[0]}")
    assert gwmain.error_line(e) == {"gateway_error": "BrokenPipeError", "errno": 32, "where": []} and _c12_leaks(json.dumps(gwmain.error_line(e)).encode()) == []


def test_c12_task_to_gateway_end_to_end(tmp_path, shm, monkeypatch):
    """任务写、网关读：手机拿到的两个文件就是任务写下的字节；金额版指向的正是这一版比例版。"""
    from quantmind.v2.mobile_holdings import task
    monkeypatch.setattr(task, "_harden", lambda: True)                    # 测试进程不改成不可转储
    e = Env(tmp_path, holdings_dir=shm)
    for k, v in (("QM_MOBILE_HOLDINGS", "1"), ("QM_MOBILE_HOLDINGS_DIR", str(shm)), ("QM_DECISION_VIEW_LOG", "1"),
                 ("QM_DECISION_LEDGER_DIR", str(e.world.ledger_dir)), ("QM_MOBILE_HOLDINGS_AMOUNTS", "1")):
        monkeypatch.setenv(k, v)
    diag = {"as_of": D, "holdings": [{"ticker": "600000.SH", "name": "浦发银行", "action": "坚定持有",
                                      "position": {"market_value": 88888888.88, "shares": 1, "avg_cost": 77777777.77, "holding_days": 9}}]}

    class FakeStore:
        def list_accounts(self):
            return [{"name": "示例账户"}]
    rc, st = task.run(clock=lambda: e.now[0], open_store=FakeStore, diagnose=lambda s, a: diag)
    assert rc == 0 and st["amounts"] == "ok"
    rr, ra = e.call("GET", "/m/v1/me/holdings_ratio.json"), e.call("GET", C12_URL)
    assert rr.body == (shm / "users/u01/holdings_ratio.json").read_bytes() and ra.body == (shm / "users/u01/holdings_amounts.json").read_bytes()
    assert ra.headers["X-QM-Sha256"] == hashlib.sha256(ra.body).hexdigest() and ra.headers["X-QM-Capabilities"] == "holdings_amounts=ha-1"
    ratio_doc, amt = json.loads(rr.body), json.loads(ra.body)
    assert amt["data"]["ratio_page_sha256"] == hashlib.sha256(ratio_doc["data"]["page_raw"].encode("utf-8")).hexdigest()
    assert amt["data"]["holdings"] == [{"ticker": "600000.SH", "market_value": "88888888.88", "cost": "77777777.77", "unrealized_pnl": "11111111.11"}]
    assert amt["data"]["total_market_value"] == "88888888.88" and _c12_leaks(rr.body) == []
    assert amt["data"]["cost_basis"] == "moving_weighted_avg_incl_fees" and len(ra.body) == 1024 + 192      # 定长：只随行数变
    blob = b"".join(p.read_bytes() for root in (e.world.ledger_dir, e.world.out_root, e.state.root) for p in root.rglob("*") if p.is_file())
    assert _c12_leaks(blob) == []                                         # 账本、快照、网关状态：0 个金额


def test_c12_gateway_never_follows_a_symlink_on_the_path(tmp_path, shm):
    """M09、S-4：持仓目录下的 users、users/u01、文件本身，任何一段是符号链接（即使指向另一个内存文件系统上的合格文件）都不发。"""
    e = Env(tmp_path, holdings_dir=shm / "h")
    other = shm_guard.mkdtemp("qm-c12-other-")
    try:
        f, body = _put_amounts(other)                                     # 另一个内存文件系统目录里的合格文件
        _put_ratio(other)
        assert e.call("GET", C12_URL).json["status"] == "missing"
        (shm / "h").mkdir()
        (shm / "h/users").symlink_to(other / "users")                     # 中间一段是链接
        for url in (C12_URL, "/m/v1/me/holdings_ratio.json"):
            r = e.call("GET", url)
            assert r.json["status"] == "missing" and "属性" in r.json["reason"] and _c12_leaks(r.body) == [], url
        (shm / "h/users").unlink()
        (shm / "h/users").mkdir()
        (shm / "h/users/u01").symlink_to(other / "users/u01")             # 最后一层目录是链接
        assert e.call("GET", C12_URL).json["status"] == "missing" and e.call("GET", "/m/v1/me/holdings_ratio.json").json["status"] == "missing"
        (shm / "h/users/u01").unlink()
        (shm / "h/users/u01").mkdir()
        (shm / "h/users/u01/holdings_amounts.json").symlink_to(f)         # 文件本身是链接，指向内存文件系统上的合格文件
        r = e.call("GET", C12_URL)
        assert r.json["status"] == "missing" and _c12_leaks(r.body) == []
        (shm / "h/users/u01/holdings_amounts.json").unlink()
        g, body = _put_amounts(shm / "h")                                 # 对照：路径上没有链接时照常发出
        assert e.call("GET", C12_URL).body == body
        fifo = shm / "h/users/u01/holdings_ratio.json"
        os.mkfifo(fifo, 0o600)                                            # FIFO：不阻塞，回答 missing
        got = []
        t = threading.Thread(target=lambda: got.append(e.call("GET", "/m/v1/me/holdings_ratio.json")), daemon=True)
        t.start()
        t.join(10)
        if t.is_alive():                                                  # 卡在 open 上：接上写端把它放开，算失败，不等到整个测试超时（S2-6）
            os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
            t.join(10)
            raise AssertionError("网关打开 FIFO 时卡住了")
        assert got[0].json["status"] == "missing"
    finally:
        shm_guard.release(other)


def test_c12_gateway_refuses_amounts_when_dumpable(tmp_path, shm, monkeypatch):
    """B-1：网关进程可转储（没能关掉内存转储）时，金额路由回答 missing，不发金额；比例版照常。"""
    e = Env(tmp_path, holdings_dir=shm)
    _put_amounts(shm)
    _put_ratio(shm)
    monkeypatch.setattr(gwapp, "core_dumps_off", lambda: False)
    r = e.call("GET", C12_URL)
    assert r.status == 200 and r.json["status"] == "missing" and "内存转储" in r.json["reason"] and _c12_leaks(r.body) == []
    assert e.call("GET", "/m/v1/me/holdings_ratio.json").json["status"] == "ok"
    from quantmind.v2 import nodump
    assert gwapp.nodump is nodump


def test_c12_real_serve_process_is_not_dumpable(tmp_path):
    """B-1：真的起 `python -m quantmind.v2.mobile_gw serve`：启动行写着 core_dumps=off，/proc/<pid>/status 的属主变成 root。"""
    e = Env(tmp_path)
    (tmp_path / "home").mkdir()
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path / "home"), "PYTHONPATH": str(REPO), "PYTHONDONTWRITEBYTECODE": "1",
           "QM_MOBILE_EXPORT_ROOT": str(e.world.out_root), "QM_DECISION_LEDGER_DIR": str(e.world.ledger_dir), "QM_MOBILE_GW_STATE": str(e.state.root)}
    p = subprocess.Popen([sys.executable, "-m", "quantmind.v2.mobile_gw", "serve", "--port", "0"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, env=env, cwd=tmp_path)
    try:
        line = json.loads(p.stdout.readline())
        assert line["core_dumps"] == "off", line
        assert os.stat(f"/proc/{p.pid}/status").st_uid == 0               # 不可转储的进程，/proc 下的文件属主是 root
        assert "VmHWM" in Path(f"/proc/{p.pid}/status").read_text()       # 照样读得到内存（契约测试 13 的量法不受影响）
    finally:
        p.terminate()
        p.wait(timeout=30)
