"""网关的全部逻辑：一个与传输无关的 handle(Request) -> Response.

顺序固定：门禁头 → 路由白名单（不认识的一律 404，这时还没有碰过盘）→ 验签 → 限速 → 按树判权限 → 处理。默认拒绝。
"""
from __future__ import annotations

import base64
import contextlib
import errno
import hashlib
import json
import os
import re
import stat
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from quantmind.v2 import nodump
from quantmind.v2.decision_ledger import users as us
from quantmind.v2.decision_ledger.chain import Chain, ChainError, tail_problem
from quantmind.v2.decision_ledger.privacy import PrivacyError, assert_user_text
from quantmind.v2.decision_ledger.timing import Calendar, close_of, iso, parse_ts, utcnow
from quantmind.v2.memfs import on_memory_fs
from quantmind.v2.mobile_export.sources import read_chain, read_json
from quantmind.v2.mobile_gw import ask as gwask
from quantmind.v2.mobile_gw.chainindex import ChainIndex
from quantmind.v2.mobile_gw.state import State, _b64d

SCHEMA = 1
MAX_BODY = 8192
MAX_HOLDINGS_BYTES = 512 * 1024
TS_WINDOW_S = 300
READ_PER_MIN, WRITE_PER_MIN, PAIR_PER_HOUR = 120, 10, 5
DID = ("照做", "不照做", "部分照做")
CONFIDENCE = ("低", "中", "高")
FALSIFY_CODES = ("below_ma20", "underperform_pool_20d", "downgrade_event", "earnings_miss")      # 预登记增补 W4
MERGED_CARD = frozenset({"paper_orders"})                                                           # 增补 W13.2
DUE_TZ, DUE_TIME = "Australia/Sydney", time(7, 30)
TREES = {"judge": "judge", "research": "research", "ops": "ops", "me": "users"}
IDEM_RE = re.compile(r"^[0-9a-f]{32}$")
REF_RE = re.compile(r"^[0-9a-f]{16}$")
NONCE_RE = re.compile(r"^[0-9a-f]{16,64}$")
CLIENT_RE = re.compile(r"^[A-Za-z0-9._-]{1,20}$")
DEVICE_RE = re.compile(r"^d[0-9a-f]{12}$")
CARD_RE = re.compile(r"^card:(\d{4}-\d{2}-\d{2}):([a-z_]+)$")
G = r"/m/v1/sync/g/(?P<date>\d{4}-\d{2}-\d{2})/(?P<gen>\d{8}T\d{6}Z(?:-\d{1,3})?)"
ACTION_KEYS = frozenset({"idem", "item_id", "view_ref", "did", "fraction", "falsify_code", "falsify", "confidence", "note", "client",
                         "act_type", "derived"})                 # 后两项：C13 持仓行为确认（D1 事后改动 30.5），只在用户链模式下收
SEEN_KEYS = frozenset({"ref_kind", "ref", "item_id", "client"})
USER_CHAIN_BROKEN = "你的记录链现在读不了，没有写入。要在电脑上处理之后再记。"
TEXT_REFUSED = "备注或证伪条件里有金额、股数或资金规模样式的内容，账本不存这些；没有写入。"


@dataclass
class Request:
    method: str
    target: str                      # 路径加查询串，原样
    headers: dict                    # 键全部小写
    body: bytes = b""
    peer: str = "127.0.0.1"


@dataclass
class Response:
    status: int
    body: bytes
    content_type: str = "application/json; charset=utf-8"
    headers: dict = field(default_factory=dict)
    route: str = "-"                 # 审计日志里的路由模板


@dataclass
class Config:
    snapshots: Path                  # 导出的输出目录
    ledger_dir: Path
    state: State
    clock: Callable[[], datetime] = utcnow
    gate: str | None = None          # 门禁头的值；None = 不查。D7 起前面没有 nginx，要查就设 QM_MOBILE_GW_GATE_FILE
    read_per_min: int = READ_PER_MIN
    write_per_min: int = WRITE_PER_MIN
    pair_per_hour: int = PAIR_PER_HOUR
    user_chain: bool = False         # 增补 W15.1：真 = 回执和动作写进按用户的链；假（缺省）= 退路，主链加网关日志
    holdings_dir: Path | None = None  # 站长持仓比例版所在的内存文件系统目录（一次性任务写的）；None = 没有配置
    production_ledger: bool = False  # 账本目录解析到生产数据目录下时，必须显式给这个开关才肯起来（Judge B2 的 BL-3）
    assistant: Callable | None = None  # C17 问证据：(问题, 代码, 日期) → 引擎结果（ask.EngineAsker）；None = 没接助手，路由回 503


PRODUCTION_ROOTS = (Path("/home/lenovo/projects/quantmind/data"),)      # 生产数据根：主链就在它下面


class ConfigError(RuntimeError):
    pass


PRODUCTION_LEDGER_REL = "line_a_v2/v2/decision_ledger"                  # 生产主链在数据根下的位置
LEDGER_FILES = ("chain.jsonl", "head.json", ".lock", "status.json", "index.json")      # index.json、index/：D1-V 的键索引，写入时也会动


def check_config(cfg: Config) -> None:
    """联调和测试一律用临时目录。账本目录（解析符号链接之后）落在生产数据根下，而又没有显式开关：拒绝。"""
    led = Path(cfg.ledger_dir).resolve()
    for root in PRODUCTION_ROOTS:
        r = root.resolve()
        if (led == r or r in led.parents) and not cfg.production_ledger:
            raise ConfigError("账本目录指向生产数据目录。联调和测试要用临时目录；确实要写生产主链，启动时加 --production-ledger")
    bad = ledger_links(cfg)
    if bad:
        raise ConfigError(bad)
    # 快照目录只读、状态目录是网关自己写的：两个都不该在生产数据根下，也不该在个人目录下。没有开关能放行（Judge B2 3.6 节、B4 未解决问题 5）
    for name, d in (("快照目录", cfg.snapshots), ("状态目录", cfg.state.root)):
        check_dir(name, d)
    if cfg.holdings_dir is not None:
        hd = cfg.holdings_dir
        if _under_personal(hd) or _under_personal(Path(hd).resolve()):
            raise ConfigError("持仓比例版的目录不能放在个人目录下")
        if not on_memory_fs(hd):
            raise ConfigError("持仓比例版的目录不在内存文件系统上。比例版只放内存文件系统，网关不从磁盘上的目录读它")


def check_dir(name: str, d) -> None:
    """快照目录、状态目录不许在个人目录或生产数据根下。serve 和 pair、devices、revoke 都走这里，而且在建任何目录之前（Judge B5 的 C4）。"""
    if _under_personal(d):
        raise ConfigError(f"{name}不能放在个人目录下")
    rd = Path(d).resolve()
    if _under_personal(rd):
        raise ConfigError(f"{name}不能放在个人目录下")
    for root in PRODUCTION_ROOTS:
        r = root.resolve()
        if rd == r or r in rd.parents:
            raise ConfigError(f"{name}指向生产数据目录。网关只读快照、只写自己的状态目录，两个都要在生产数据目录之外")


PERSONAL_PREFIX = str(Path.home() / ".local/share/quantmind")
HOLDINGS_FILE = "holdings_ratio.json"
AMOUNTS_FILE = "holdings_amounts.json"                   # 金额版（C12，裁决补充 D3'）：与比例版同一个目录，同样只在内存文件系统上
ACTIONS_FILE = "actions.json"                            # 持仓行为（C13，D1 事后改动 30.5）：与比例版同一个目录，同样只在内存文件系统上
REVIEW_FILE = "review_attribution.json"                  # 复盘归因的比例版（C14，D1 事后改动 31.3）：同上
CAPABILITIES = "holdings_amounts=ha-1"                   # 能力标记：这个网关有金额版路由。有没有金额看那条路由的 status
UNLOCKED_WRITES = frozenset({"assistant/ask"})          # 不碰账本的写请求不进写锁：一次提问要等模型几分钟，不能挡住确认动作（C17）
SIZE_HIDDEN_ROUTES = frozenset({"me/holdings_amounts"})  # 审计日志里不记字节数的路由：金额版的长度随金额的位数变
core_dumps_off = nodump.is_off                           # 金额路由每次核对本进程不可转储（W23.1 第 1 条）；测试里换成假的


def _under_personal(p) -> bool:
    """只比路径的写法，不去碰那个目录。"""
    s = os.path.normpath(os.path.abspath(str(p)))
    return s == PERSONAL_PREFIX or s.startswith(PERSONAL_PREFIX + os.sep)


def _production_inodes() -> set:
    out = set()
    for root in PRODUCTION_ROOTS:
        for sub in ("", "views"):
            try:
                st = os.stat(root / PRODUCTION_LEDGER_REL / sub / "chain.jsonl")
            except OSError:
                continue
            out.add((st.st_dev, st.st_ino))
    return out


def ledger_links(cfg: Config, uid: str | None = None) -> str | None:
    """目录是临时的，里面的文件却是链接出来的：写下去会落到别处（Judge B3 的 BL-3 残留）。有问题返回说明，没有返回 None。

    账本目录、views/、users/、users/<uid>/ 下：子目录不许是符号链接；chain.jsonl、head.json、.lock、status.json、index.json 不许是符号链接；
    键索引的目录 index/ 不许是符号链接（键文件会写进去）；
    chain.jsonl 不许有别的硬链接；chain.jsonl 与生产主链是同一个文件（设备号和 inode 相同）而又没有 --production-ledger：拒绝。
    启动时查一次，每次写之前再查一次。只做 lstat 和 stat，不打开任何文件。
    """
    base = Path(cfg.ledger_dir)
    prod = set() if cfg.production_ledger else _production_inodes()
    dirs = [base, base / "views", base / "users"] + ([base / "users" / uid] if uid else [])
    for d in dirs:
        if (d != base and d.is_symlink()) or (d / "index").is_symlink():
            return "账本目录里有一个子目录是符号链接。账本目录只许整份复制，不许链接"
        for name in LEDGER_FILES:
            p = d / name
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if os.path.islink(p):
                return "账本目录里有文件是符号链接。账本目录只许整份复制，不许链接"
            if name == "chain.jsonl":
                if st.st_nlink > 1:
                    return "账本目录里的 chain.jsonl 还有别的硬链接。账本目录只许整份复制，不许链接"
                if (st.st_dev, st.st_ino) in prod:
                    return "账本目录里的 chain.jsonl 就是生产主链那个文件。确实要写生产主链，启动时加 --production-ledger"
    return None


class RejectError(Exception):
    """被拒的请求。code 必填、不能为空：客户端只认带 code 的 4xx 为“被拒”（代号表见 docs/v2/mobile_gateway.md 2.1 节）。"""

    def __init__(self, status: int, reason: str, code: str):
        if not isinstance(code, str) or not code:
            raise ValueError("RejectError 要带非空的 code")
        self.status, self.reason, self.code = status, reason, code


class Limiter:
    def __init__(self):
        self.hits: dict = {}
        self.lock = threading.Lock()

    def allow(self, key: str, limit: int, window_s: float, now: float) -> bool:
        with self.lock:
            q = self.hits.setdefault(key, deque())
            while q and q[0] <= now - window_s:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            return True


def canonical(method: str, target: str, ts: str, nonce: str, body: bytes) -> bytes:
    """被签名的串。手机端用同一个写法。"""
    return "\n".join(["QM1", method.upper(), target, ts, nonce, hashlib.sha256(body).hexdigest()]).encode("utf-8")


def load_pub(pub_b64: str) -> ec.EllipticCurvePublicKey:
    """P-256 公钥，未压缩点（65 字节，WebCrypto 的 raw 导出）。"""
    raw = _b64d(pub_b64)
    if len(raw) != 65 or raw[0] != 4:
        raise ValueError("公钥不是未压缩的 P-256 点")
    return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)


class Gateway:
    def __init__(self, cfg: Config):
        check_config(cfg)
        self.cfg = cfg
        self.index = ChainIndex(cfg.ledger_dir)
        self.limiter = Limiter()
        self.nonces: dict = {}
        self.nonce_lock = threading.Lock()
        self.write_lock = threading.RLock()      # 可重入：整个写请求在它里面，里面的步骤还会再拿一次
        self._cal: tuple | None = None
        self.routes = [
            ("POST", re.compile(r"^/m/v1/pair$"), "pair", self.h_pair, None),
            ("GET", re.compile(r"^/m/v1/sync/latest$"), "sync/latest", self.h_latest, "judge"),
            ("GET", re.compile("^" + G + r"/index\.json$"), "sync/g/index", self.h_index, "ops"),
            ("GET", re.compile("^" + G + r"/(?P<tree>judge|research|ops|me)/(?P<file>manifest|[a-z0-9_]{1,40})\.json$"), "sync/g/file", self.h_file, "tree"),
            ("POST", re.compile(r"^/m/v1/me/seen$"), "me/seen", self.h_seen, "me"),
            ("POST", re.compile(r"^/m/v1/me/actions$"), "me/actions", self.h_action, "me"),
            ("GET", re.compile(r"^/m/v1/me/chain/head$"), "me/chain/head", self.h_head, "me"),
            ("GET", re.compile(r"^/m/v1/me/holdings_ratio\.json$"), "me/holdings_ratio", self.h_holdings, "me"),
            ("GET", re.compile(r"^/m/v1/me/holdings_amounts\.json$"), "me/holdings_amounts", self.h_amounts, "me"),
            ("GET", re.compile(r"^/m/v1/me/holdings_actions\.json$"), "me/holdings_actions", self.h_actions, "me"),
            ("GET", re.compile(r"^/m/v1/me/review_attribution\.json$"), "me/review_attribution", self.h_review, "me"),
            ("POST", re.compile(r"^/m/v1/owner/devices/(?P<device>d[0-9a-f]{12})/revoke$"), "owner/devices/revoke", self.h_revoke, "owner"),
            ("POST", re.compile(r"^/m/v1/assistant/ask$"), "assistant/ask", self.h_ask, "owner"),       # C17（D1 事后改动 34）：只给站长
        ]

    # ------------------------------------------------------------------ 入口
    def handle(self, req: Request) -> Response:
        now = self.cfg.clock()
        who = {"device": None, "uid": None}
        try:
            resp = self._handle(req, now, who)
        except RejectError as r:
            resp = self._json(r.status, {"status": "failed", "reason": r.reason, "code": r.code, "data": None}, now)
        except Exception as e:  # noqa: BLE001  任何没想到的错都不能变成带内容的 500；只留类型
            resp = self._json(500, {"status": "failed", "reason": "网关内部出错", "code": type(e).__name__, "data": None}, now)
            resp.route = who.get("route", "-")    # 审计行记下已经匹配到的路由模板，排障时知道是哪条路由出的错（W23.1 第 5 条）
        resp.headers.setdefault("Cache-Control", "no-store")
        if who["device"] is not None:             # 能力标记只给通过了签名的请求：没配对的人认不出网关的版本（C12）
            resp.headers["X-QM-Capabilities"] = CAPABILITIES
        with contextlib.suppress(OSError):        # 审计：只有时刻、设备、用户、路由模板、状态码、字节数。不记查询串、请求体、响应体
            self.cfg.state.append("audit.jsonl", {"at": iso(now), "device": who["device"], "uid": who["uid"], "route": resp.route,
                                                  "method": req.method if req.method in ("GET", "POST") else "?", "status": resp.status,
                                                  "bytes": None if resp.route in SIZE_HIDDEN_ROUTES else len(resp.body)})
        return resp

    def _handle(self, req: Request, now: datetime, who: dict) -> Response:
        if self.cfg.gate is not None and req.headers.get("x-qm-gate") != self.cfg.gate:
            raise RejectError(404, "没有这个接口", "no_route")              # 门禁头不对：和路由不存在一模一样，不暴露网关在这里
        if "?" in req.target or "#" in req.target:
            raise RejectError(404, "没有这个接口", "query")              # 任何接口都不接受查询参数：造不出“读别人”的请求，个人数据也进不了地址
        hit = next(((rx.match(req.target), name, fn, need) for method, rx, name, fn, need in self.routes
                    if method == req.method and rx.match(req.target)), None)
        if hit is None:
            raise RejectError(404, "没有这个接口", "no_route")           # 到这里还没有读过任何文件
        m, name, fn, need = hit
        who["route"] = name
        try:
            if fn == self.h_pair:
                return self._tag(self.h_pair(req, now), name)
            dev = self._authenticate(req, now)
            who.update(device=dev["id"], uid=dev["uid"])
            write = req.method != "GET"
            if not self.limiter.allow(f"{'w' if write else 'r'}:{dev['id']}", self.cfg.write_per_min if write else self.cfg.read_per_min, 60, now.timestamp()):
                raise RejectError(429, "请求太频繁，稍后再试", "rate")
            self._authorize(dev, need, m)
            if write and name not in UNLOCKED_WRITES:
                # 写请求从读链到写完整个串行：同一时刻只有一个线程在碰主链，内存峰值不随并发数增长（BL-5）
                with self.write_lock:
                    return self._tag(fn(req, now, dev, m), name)
            return self._tag(fn(req, now, dev, m), name)
        except RejectError as r:
            resp = self._json(r.status, {"status": "failed", "reason": r.reason, "code": r.code, "data": None}, now)
            return self._tag(resp, name)

    @staticmethod
    def _tag(resp: Response, name: str) -> Response:
        resp.route = name
        return resp

    def _json(self, status: int, obj: dict, now: datetime) -> Response:
        obj = {"generated_at": iso(now), **obj}
        return Response(status, json.dumps(obj, ensure_ascii=False, sort_keys=True).encode("utf-8"))

    def reject(self, status: int, reason: str, code: str) -> Response:
        """不经过路由的拒绝（HTTP 层：请求体长度不对、请求行坏了）：同样的 JSON 外形，同样带 code。"""
        return self._json(status, {"status": "failed", "reason": reason, "code": code, "data": None}, self.cfg.clock())

    def _ok(self, data: dict, now: datetime, status: str = "ok", reason: str | None = None) -> Response:
        return self._json(200, {"status": status, "reason": reason, "data": data}, now)

    # ------------------------------------------------------------------ 认证与权限
    def _authenticate(self, req: Request, now: datetime) -> dict:
        h = req.headers
        dev_id, ts, nonce, sig = h.get("x-qm-device", ""), h.get("x-qm-ts", ""), h.get("x-qm-nonce", ""), h.get("x-qm-sig", "")
        if not DEVICE_RE.match(dev_id) or not ts.isdigit() or not NONCE_RE.match(nonce) or not sig:
            raise RejectError(401, "需要设备签名", "unauthenticated")
        dev = self.cfg.state.device(dev_id)
        if dev is None:
            raise RejectError(401, "不认识这台设备", "unauthenticated")
        if dev.get("revoked_at"):
            raise RejectError(401, "这台设备已被吊销", "revoked")          # 手机收到这个代号要清空本地缓存和密钥
        if abs(now.timestamp() - int(ts)) > TS_WINDOW_S:
            raise RejectError(401, "请求时刻与服务器相差太多", "clock")
        try:
            raw = _b64d(sig)
            if len(raw) != 64:
                raise ValueError
            der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
            load_pub(dev["pub"]).verify(der, canonical(req.method, req.target, ts, nonce, req.body), ec.ECDSA(hashes.SHA256()))
        except (InvalidSignature, ValueError) as e:
            raise RejectError(401, "签名不对", "unauthenticated") from e
        with self.nonce_lock:                                         # 验签通过之后才记随机数：别人不能替这台设备把随机数占掉
            cutoff = now.timestamp() - 2 * TS_WINDOW_S
            for k in [k for k, t in self.nonces.items() if t < cutoff]:
                del self.nonces[k]
            if (dev_id, nonce) in self.nonces:
                raise RejectError(401, "这个请求已经用过了", "replay")
            self.nonces[(dev_id, nonce)] = now.timestamp()
        user = self.cfg.state.users().get(dev["uid"])
        if user is None:
            raise RejectError(401, "不认识这台设备", "unauthenticated")
        return {"id": dev_id, "uid": dev["uid"], "role": user["role"], "research": bool(user.get("research"))}

    @staticmethod
    def _authorize(dev: dict, need: str, m: re.Match) -> None:
        """按树判权限，默认拒绝。个人层没有任何 uid 参数：是谁永远取自已验证的设备。"""
        tree = m.groupdict().get("tree") if need == "tree" else need
        owner = dev["role"] == "owner"
        ok = {"judge": True, "me": True, "research": owner or dev["research"], "ops": owner, "owner": owner}.get(tree, False)
        if not ok:
            raise RejectError(403, "这部分没有向你开放" if tree == "research" else "没有权限", "forbidden")

    # ------------------------------------------------------------------ 快照
    def _gen_dir(self, d: str, gen: str) -> Path:
        base = (self.cfg.snapshots / "_gen").resolve()
        p = (self.cfg.snapshots / "_gen" / d / gen).resolve()
        if base not in p.parents or not p.is_dir():
            raise RejectError(404, "没有这一代快照", "gone")
        return p

    def _calendar(self, latest: dict) -> Calendar | None:
        """交易日历取自最新一代快照里的 judge/calendar.json。网关不读 parquet，不需要任何重依赖。"""
        key = (latest.get("data_date"), latest.get("generation"))
        if self._cal and self._cal[0] == key:
            return self._cal[1]
        doc = read_json(self.cfg.snapshots / "_gen" / str(key[0]) / str(key[1]) / "judge" / "calendar.json")
        days = ((doc or {}).get("data") or {}).get("days")
        cal = Calendar(days) if days else None
        self._cal = (key, cal)
        return cal

    @staticmethod
    def due_at(expected: str) -> datetime:
        """某个交易日的数据应到的时刻：悉尼次日 07:30。"""
        d = date.fromisoformat(expected) + timedelta(days=1)
        return datetime.combine(d, DUE_TIME, tzinfo=ZoneInfo(DUE_TZ))

    def h_latest(self, req, now, dev, m) -> Response:
        """同步的入口。除了 latest.json 原文，还给出按现在的时刻算的应到日：导出不跑时，旧快照自己发现不了自己过期。"""
        latest = read_json(self.cfg.snapshots / "latest.json")
        last = read_json(self.cfg.snapshots / "last_run.json") or {}
        export = {k: last.get(k) for k in ("finished_at", "rc", "published", "unchanged", "data_date")} if last else None
        if latest is None:
            return self._ok({"latest": None, "now": None, "last_export": export if dev["role"] == "owner" else None}, now, "missing", "还没有任何快照")
        cal = self._calendar(latest)
        live, status, reason = None, "ok", None
        if cal is None:
            status, reason = "unknown", "快照里没有交易日历，判断不了内容是不是过期了"
        else:
            try:
                e = cal.latest_closed(now)
                due = self.due_at(e)
                behind = str(latest["data_date"]) < e
                gap = len(cal.between(str(latest["data_date"]), e))
                # 过期 = 落后，并且要么过了应到时刻，要么已经落后不止一个交易日（那就不用等今天的应到时刻了）
                live = {"expected_as_of": e, "due_at": iso(due), "behind": behind, "overdue": behind and (now >= due or gap >= 2),
                        "stale_trading_days": gap, "calendar_through": cal.days[-1]}
                if live["overdue"]:
                    status, reason = "stale", f"应为 {e}，现为 {latest['data_date']}"
            except LookupError:
                status, reason = "unknown", "交易日历不够长，判断不了内容是不是过期了"
        data = {"latest": latest, "now": live, "server_time": iso(now), "last_export": export if dev["role"] == "owner" else None}
        return self._ok(data, now, status, reason)

    def h_index(self, req, now, dev, m) -> Response:
        p = self._gen_dir(m["date"], m["gen"]) / "index.json"
        return self._raw(p)

    def h_file(self, req, now, dev, m) -> Response:
        g = self._gen_dir(m["date"], m["gen"])
        tree = m["tree"]
        sub = Path("users") / dev["uid"] if tree == "me" else Path(TREES[tree])       # “我的”那棵树永远是已验证设备的用户
        return self._raw(g / sub / f"{m['file']}.json", root=g)

    def h_holdings(self, req, now, dev, m) -> Response:
        """站长持仓的比例版。文件是一次性任务写在内存文件系统上的，网关只原样读出来，不算、不改、不缓存到磁盘。

        只给站长自己：是谁取自已验证的设备。没有配置、电脑重启后还没重新生成、文件属性不对，都是 200 加 missing，不是 404 或 500。
        """
        return self._memfs_file(dev, now, HOLDINGS_FILE, "持仓比例版", "这台电脑没有配置持仓比例版",
                                "持仓比例版还没有生成：任务没有跑成，或电脑重启后还没有重新生成")

    def h_amounts(self, req, now, dev, m) -> Response:
        """站长持仓的金额版（C12，裁决补充 D3'）。与比例版同一个目录、同样的规矩：原样读出，不算、不改、不缓存；只给站长。

        金额只在这一条路由的响应体里：审计日志不记它的字节数，所有拒绝和缺失的原因都是固定文字。
        """
        return self._memfs_file(dev, now, AMOUNTS_FILE, "持仓金额版", "这台电脑没有配置持仓目录",
                                "持仓金额版还没有生成：金额版的开关没开、任务没有跑成，或电脑重启后还没有重新生成", need_nodump=True)

    def h_actions(self, req, now, dev, m) -> Response:
        """站长的持仓行为（C13，D1 事后改动 30.5）：由持仓库 d-1 → d 的股数变化推出的买入、卖出。与比例版同一个目录、同样的规矩：
        原样读出，不算、不改、不缓存；只给站长。文件里没有股数、金额、成本和变化幅度。"""
        return self._memfs_file(dev, now, ACTIONS_FILE, "持仓行为", "这台电脑没有配置持仓目录",
                                "持仓行为还没有生成：持仓行为的开关没开、任务没有跑成，或电脑重启后还没有重新生成")

    def h_review(self, req, now, dev, m) -> Response:
        """站长的复盘归因比例版（C14，D1 事后改动 31.3）：各组对当日盈亏的贡献占比和恒等式通过与否。与比例版同一个目录、同样的规矩：
        原样读出，不算、不改、不缓存；只给站长。文件里没有金额、股数、本金。"""
        return self._memfs_file(dev, now, REVIEW_FILE, "复盘归因", "这台电脑没有配置持仓目录",
                                "复盘归因还没有生成：复盘归因的开关没开、任务没有跑成，或电脑重启后还没有重新生成")

    def _memfs_file(self, dev: dict, now: datetime, name: str, what: str, unconfigured: str, absent: str, *, need_nodump: bool = False) -> Response:
        """内存文件系统上的一个文件，原样发出。不满足任何一条规矩就是 200 加 missing，不发内容。

        从持仓目录起逐段打开（users、<uid>、文件本身都带 O_NOFOLLOW），打开之后按文件描述符核对类型、属主、权限、链接数、大小
        和所在的文件系统：检查的和读的是同一个文件，路径上任何一段是符号链接都不发（Judge C12 的 M09、S-4）。
        need_nodump：金额版。本进程可转储（没能关掉内存转储）就不发（W23.1 第 1 条）。
        """
        if dev["role"] != "owner":
            raise RejectError(403, "没有权限", "forbidden")
        if self.cfg.holdings_dir is None:
            return self._ok(None, now, "missing", unconfigured)
        if need_nodump and not core_dumps_off():
            return self._ok(None, now, "missing", "网关进程没能关掉内存转储，不发金额")
        p = Path(self.cfg.holdings_dir) / "users" / dev["uid"] / name
        bad = self._ok(None, now, "missing", f"{what}的文件属性不对，没有发出")
        fds: list[int] = []
        try:
            fds.append(os.open(self.cfg.holdings_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC))
            for part in ("users", dev["uid"]):
                fds.append(os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fds[-1]))
            fds.append(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=fds[-1]))
            st, root = os.fstat(fds[-1]), os.fstat(fds[0])
            ok = (stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o077 and st.st_nlink == 1
                  and st.st_size <= MAX_HOLDINGS_BYTES and st.st_dev == root.st_dev)
            if not ok or not on_memory_fs(p):
                return bad
            chunks, n = [], 0
            while n <= MAX_HOLDINGS_BYTES:
                c = os.read(fds[-1], MAX_HOLDINGS_BYTES + 1 - n)
                if not c:
                    break
                chunks.append(c)
                n += len(c)
            body = b"".join(chunks)
            if len(body) > MAX_HOLDINGS_BYTES:
                return bad
        except OSError as e:
            return bad if e.errno in (errno.ELOOP, errno.ENOTDIR) else self._ok(None, now, "missing", absent)
        finally:
            for fd in reversed(fds):
                os.close(fd)
        return Response(200, body, headers={"Cache-Control": "no-store", "X-QM-Sha256": hashlib.sha256(body).hexdigest()})

    def _raw(self, p: Path, root: Path | None = None) -> Response:
        """原始字节原样发出，不解析、不重新序列化：手机要拿它复算哈希。"""
        try:
            rp = p.resolve()
            if root is not None and root not in rp.parents:
                raise RejectError(404, "没有这个文件", "gone")
            body = rp.read_bytes()
        except OSError as e:
            raise RejectError(404, "没有这个文件", "gone") from e
        return Response(200, body, headers={"Cache-Control": "private, max-age=31536000, immutable", "X-QM-Sha256": hashlib.sha256(body).hexdigest()})

    # ------------------------------------------------------------------ 写：配对、吊销
    def _body(self, req: Request, allowed: frozenset) -> dict:
        if len(req.body) > MAX_BODY:
            raise RejectError(413, "请求体太大", "too_large")
        try:
            obj = json.loads(req.body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as e:
            raise RejectError(422, "请求体不是合法的 JSON", "json") from e
        if not isinstance(obj, dict) or set(obj) - allowed:
            raise RejectError(422, "请求体里有不认识的字段。时刻由服务器写，是谁由设备决定，这两样都不接受传入。", "fields")
        return obj

    def h_pair(self, req: Request, now: datetime) -> Response:
        if not self.limiter.allow(f"pair:{req.peer}", self.cfg.pair_per_hour, 3600, now.timestamp()):
            raise RejectError(429, "配对尝试太多，过一小时再试", "rate")
        b = self._body(req, frozenset({"code", "pub", "name"}))
        code, pub = b.get("code"), b.get("pub")
        if not isinstance(code, str) or not IDEM_RE.match(code) or not isinstance(pub, str) or not isinstance(b.get("name", ""), str):
            raise RejectError(422, "配对请求的格式不对", "pair_format")
        try:
            load_pub(pub)
        except ValueError as e:
            raise RejectError(422, "配对请求的格式不对", "pair_format") from e
        res = self.cfg.state.redeem(code, pub, b.get("name"), now)
        if res is None:
            raise RejectError(403, "配对码不对、已用过或已过期", "pair")
        return self._ok(res | {"server_time": iso(now)}, now)

    def h_ask(self, req, now, dev, m) -> Response:
        """C17 问证据（预登记 C17_assistant_ask.md）：请求体四个键 → 隐私检查 → 引擎（不开持仓库、只有公开工具）→ 整形。
        请求体和回答都不进审计行；这里也不写任何状态文件。"""
        if self.cfg.assistant is None:
            raise RejectError(503, "助手没有开", "assistant_off")
        b = self._body(req, gwask.ASK_KEYS)
        bad = gwask.bad_input(b)
        if bad:
            raise RejectError(422, bad, "bad_input")
        why = gwask.screen(b["question"].strip(), b["code"])
        if why:
            raise RejectError(422, "；".join(why) + "。按隐私规则这段问题不会发给外部模型，请去掉自己的股数、成本、金额后再问", "privacy")
        try:
            res = self.cfg.assistant(b["question"], b["code"], b["date"])
        except gwask.AskFailed as e:
            raise RejectError(e.status, e.reason, e.code or "unreachable") from None
        return self._ok(gwask.shape(res), now)

    def h_revoke(self, req, now, dev, m) -> Response:
        if req.body not in (b"", b"{}"):
            raise RejectError(422, "这个请求不带内容", "body")
        if not self.cfg.state.revoke(m["device"], now):
            raise RejectError(404, "没有这台设备", "gone")
        return self._ok({"device": m["device"], "revoked": True}, now)

    # ------------------------------------------------------------------ 写：回执与动作（增补 W0 第一步）
    def _guard(self, uid: str | None) -> None:
        """每次写之前复查：账本目录里有没有后来才放进去的链接。"""
        bad = ledger_links(self.cfg, uid if self.cfg.user_chain else None)
        if bad:
            raise RejectError(503, bad, "ledger")

    def _chain(self) -> list[dict]:
        """主链的精简索引，增量读（BL-5）。不是整条链：每条事件只有网关用得着的几个字段。"""
        if tail_problem(self.cfg.ledger_dir / "chain.jsonl"):
            raise RejectError(503, "账本链的最后一行没有写完，现在不接受记录", "ledger")      # 事后改动 19 第 3 条：不写、不重试、不修
        ch = self.index.refresh()
        if not ch["exists"] or not ch["hash_ok"]:
            raise RejectError(503, "账本链读不了或校验没有通过，现在不接受记录", "ledger")
        if ((read_json(self.cfg.ledger_dir / "status.json") or {}).get("chain") or {}).get("verify_ok") is False:
            raise RejectError(503, "账本自己的校验没有通过，现在不接受记录", "ledger")
        return ch["rows"]

    def _times(self, d: str, ev: dict) -> tuple[str, datetime]:
        """(截止时刻, 结果可见时刻)。先用冻结事件自己记的，再用日历核对；定不了就拒绝，不写猜的值（BL-1）。"""
        cal = self._calendar(read_json(self.cfg.snapshots / "latest.json") or {})
        try:
            nxt = us.next_session_for(d, ev.get("next_session"), cal)
        except us.RefusedError as e:
            raise RejectError(503, str(e), "calendar") from e
        vis = ev.get("result_visible_at")
        try:
            visible = parse_ts(vis) if isinstance(vis, str) else datetime.combine(date.fromisoformat(nxt), time(9, 25), tzinfo=ZoneInfo("Asia/Shanghai"))
        except ValueError as e:
            raise RejectError(503, "账本记的结果可见时刻读不出来，没有写入", "calendar") from e
        return iso(close_of(nxt)), visible

    @staticmethod
    def _target(rows: list[dict], item_id, view_ref) -> tuple[dict, list[dict], str | None]:
        """卡片或条目 → (冻结事件, 条目清单, 合并卡编号)。版本必须对得上那条冻结事件的哈希前缀。"""
        if not isinstance(item_id, str) or not isinstance(view_ref, dict) or set(view_ref) != {"ref_kind", "ref"}:
            raise RejectError(422, "卡片编号或所见版本的格式不对", "format")
        kind, ref = view_ref["ref_kind"], view_ref["ref"]
        if not isinstance(ref, str) or not REF_RE.match(ref):
            raise RejectError(422, "卡片编号或所见版本的格式不对", "format")
        if item_id.startswith("pv:") or kind == "view":
            raise RejectError(422, "个人持仓的行本阶段还不能在手机上记录", "not_yet")
        if kind != "freeze":
            raise RejectError(422, "卡片编号或所见版本的格式不对", "format")
        evs = [r for r in rows if r.get("kind") == "freeze" and r.get("status") == "ok" and r.get("shown_to_user") is not False
               and str(r.get("hash", "")).startswith(ref)]
        cm = CARD_RE.match(item_id)
        for ev in evs:
            if cm:
                if (ev.get("decision_date"), ev.get("section")) == (cm.group(1), cm.group(2)):
                    if ev["section"] not in MERGED_CARD:
                        raise RejectError(422, "这一段没有合并卡", "card")
                    if not ev.get("items"):
                        raise RejectError(422, "这张卡没有条目，不可记录", "empty_card")       # 增补 W14.5
                    return ev, list(ev["items"]), item_id
            else:
                hit = [it for it in ev.get("items", []) if it.get("item_id") == item_id]
                if hit:
                    return ev, hit, None
        raise RejectError(422, "账本里没有这张卡的这个版本。先同步，再记录。", "version")

    def h_seen(self, req, now, dev, m) -> Response:
        """“显示”回执。W 的实现通过 Judge 之前，它记在网关的审计日志里，不是哈希链，证据等级低于 W。"""
        b = self._body(req, SEEN_KEYS)
        self._guard(dev["uid"])
        if self.cfg.user_chain:
            return self._seen_w(b, now, dev)
        if dev["role"] != "owner":
            raise RejectError(403, "成员的回执要等按用户分链启用之后才开放", "forbidden")
        if not isinstance(b.get("client"), str) or not CLIENT_RE.match(b["client"]):
            raise RejectError(422, "client 的格式不对", "client")
        ev, _items, _card = self._target(self._chain(), b.get("item_id"), {"ref_kind": b.get("ref_kind"), "ref": b.get("ref")})
        st = self.cfg.state
        with self.write_lock, st.lock("receipts"):
            rows = st.rows("receipts.jsonl")
            old = next((r for r in rows if (r["uid"], r["ref"], r["item_id"]) == (dev["uid"], b["ref"], b["item_id"])), None)
            if old is None:
                old = {"rid": len(rows) + 1, "uid": dev["uid"], "device": dev["id"], "ref_kind": "freeze", "ref": b["ref"], "item_id": b["item_id"],
                       "decision_date": ev["decision_date"], "client": b["client"], "recorded_at": iso(now)}
                st.append("receipts.jsonl", old)
                first = True
            else:
                first = False                                         # 同一版本的同一张卡只记第一次
        return self._ok({"rid": old["rid"], "recorded_at": old["recorded_at"], "first": first, "where": "网关日志"}, now)

    def h_action(self, req, now, dev, m) -> Response:
        b = self._body(req, ACTION_KEYS)
        self._guard(dev["uid"])
        if self.cfg.user_chain:
            return self._action_w(b, now, dev)
        if dev["role"] != "owner":
            raise RejectError(403, "成员的记录要等按用户分链启用之后才开放", "forbidden")
        if b.get("act_type") is not None or b.get("derived") is not None:
            # 退路模式本来就不收个人持仓的行；持仓行为确认在检查 did 之前就拒绝（D1 事后改动 30.5）
            raise RejectError(422, "持仓行为确认要等按用户分链启用之后才能在手机上记录", "not_yet")
        idem, did, frac = b.get("idem"), b.get("did"), b.get("fraction")
        if not isinstance(idem, str) or not IDEM_RE.match(idem):
            raise RejectError(422, "幂等编号要是 32 位小写十六进制", "idem_format")
        if did not in DID:
            raise RejectError(422, "did 只能是照做、不照做、部分照做", "did")
        if frac is not None and (did != "部分照做" or isinstance(frac, bool) or not isinstance(frac, (int, float)) or not 0 < frac < 1):
            raise RejectError(422, "fraction 只用于部分照做，取值在 0 和 1 之间", "fraction")
        if b.get("falsify_code") is not None and b["falsify_code"] not in FALSIFY_CODES:
            raise RejectError(422, "falsify_code 不在预登记的四个取值里", "falsify_code")
        if b.get("confidence") is not None and b["confidence"] not in CONFIDENCE:
            raise RejectError(422, "confidence 只能是低、中、高", "confidence")
        if not isinstance(b.get("client"), str) or not CLIENT_RE.match(b["client"]):
            raise RejectError(422, "client 的格式不对", "client")
        for k in ("falsify", "note"):
            if b.get(k) is not None and not isinstance(b[k], str):
                raise RejectError(422, "备注和证伪条件要是文字", "text_type")
        try:
            assert_user_text(b.get("note"))
            assert_user_text(b.get("falsify"))
        except PrivacyError as e:
            raise RejectError(422, TEXT_REFUSED, "text") from e           # 不回显被拒的内容
        rows = self._chain()
        ev, items, card = self._target(rows, b.get("item_id"), b.get("view_ref"))
        d = ev["decision_date"]
        deadline, visible = self._times(d, ev)
        fp = hashlib.sha256(json.dumps([b.get("item_id"), b["view_ref"], did, frac, b.get("falsify_code"), b.get("falsify"), b.get("confidence"),
                                        b.get("note")], ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
        st = self.cfg.state
        chain = Chain(self.cfg.ledger_dir, clock=self.cfg.clock)
        with self.write_lock, st.lock("actions"):                   # 同一个幂等编号并发提交：排队，后来的直接拿到第一次的结果
            log = st.rows("actions.jsonl")
            mine = [r for r in log if r.get("uid") == dev["uid"] and r.get("idem") == idem]
            if mine and mine[0].get("fp") != fp:
                raise RejectError(409, "同一个幂等编号对应了不同的内容", "idem")
            done = {r["i"]: r for r in mine if r.get("t") == "done"}
            intent = {r["i"]: r for r in mine if r.get("t") == "intent"}
            replay = len(done) == len(items)
            receipts = st.rows("receipts.jsonl")
            whole = f"card:{d}:{ev['section']}" if ev["section"] in MERGED_CARD else None      # 条目级回执没有时，认卡片级的（增补 W13.2）
            seen = next((r["rid"] for r in receipts if r["uid"] == dev["uid"] and r["ref"] == b["view_ref"]["ref"]
                         and r["item_id"] in (b["item_id"], whole)), None)
            claimed = {r.get("seq") for r in log if r.get("t") == "done"}

            def result(i: int, it: dict, rec: dict, adopted: bool) -> dict:
                row = {"t": "done", "uid": dev["uid"], "device": dev["id"], "idem": idem, "fp": fp, "i": i, "n": len(items), "card": card,
                       "item_id": it["item_id"], "seq": rec["seq"], "hash": rec["hash"], "recorded_at": rec["recorded_at"], "late": rec["late"],
                       "view_ref": b["view_ref"], "seen_rid": seen, "confidence": b.get("confidence"), "falsify_code": b.get("falsify_code"),
                       "client": b["client"], "adopted": adopted}
                st.append("actions.jsonl", row)
                claimed.add(rec["seq"])
                return row

            for i, it in enumerate(items):
                if i in done:
                    continue                                          # 已经写成了：不重写（增补 W14.8）
                if i in intent:
                    # 上次“准备写”之后没有结果：也许链已经写进去了，只是没来得及记。到链上找，找到就认它，不再写（增补 W16.5）
                    rows = self._chain()
                    # 内容全部相同才认领（W18.4 第 3 条）：比例、证伪条件、备注有一项不同，就不是这次点击要写的那一条
                    hit = next((r for r in rows if r.get("kind") == "user_action" and r.get("item_id") == it["item_id"] and r.get("did") == did
                                and r.get("fraction") == frac and r.get("falsify") == b.get("falsify") and r.get("note") == b.get("note")
                                and r.get("seq") not in claimed and str(r.get("recorded_at", "")) >= intent[i]["at"]), None)
                    if hit is not None:
                        done[i] = result(i, it, hit, True)
                        continue
                else:
                    st.append("actions.jsonl", {"t": "intent", "uid": dev["uid"], "idem": idem, "fp": fp, "i": i, "n": len(items), "card": card,
                                                "item_id": it["item_id"], "at": iso(self.cfg.clock())})
                # 与命令行 act 完全相同的事件：不带任何新字段（增补 W0 第一步）
                try:
                    rec = chain.append({"kind": "user_action", "item_id": it["item_id"], "decision_date": d, "did": did, "falsify": b.get("falsify"),
                                        "fraction": frac, "note": b.get("note"), "act_deadline": deadline})
                except (ChainError, ValueError) as e:                 # 主链读不出来或尾巴坏了：503，不是 500（事后改动 19 第 3 条）
                    raise RejectError(503, "账本链的最后一行没有写完，现在不接受记录", "ledger") from e
                done[i] = result(i, it, rec, False)
        out = [done[i] for i in range(len(items))]
        first = out[0]
        timing = "late" if first["late"] else "结果可见前" if parse_ts(first["recorded_at"]) < visible else "结果可见后"
        data = {"seq": first["seq"], "hash": first["hash"][:8], "recorded_at": first["recorded_at"], "timing": timing, "seen": first["seen_rid"] is not None,
                "n": len(out), "batch_n": len(out), "items": [{"item_id": r["item_id"], "seq": r["seq"], "hash": r["hash"][:8]} for r in out],
                "replay": replay, "did": did,                   # 退路：同编号不同内容早就 409 了，这里的 did 就是第一次写入的
                "receipt_where": "网关日志"}
        return self._ok(data, now)

    # ------------------------------------------------------------------ 写：按用户的链（增补 W 本身，开关打开时）
    def _w_rows(self, dev: dict) -> tuple[list[dict], list[dict]]:
        if dev["role"] != "owner" and not dev["research"]:
            raise RejectError(403, "这部分没有向你开放", "forbidden")       # 成员读不到研究层，就不能对它的卡片回执或记录
        main = self._chain()
        vch = read_chain(self.cfg.ledger_dir / "views")
        if vch["exists"] and not vch["hash_ok"]:
            raise RejectError(503, "账本链读不了或校验没有通过，现在不接受记录", "ledger")
        return main, vch["rows"]

    def _seen_w(self, b: dict, now: datetime, dev: dict) -> Response:
        main, views = self._w_rows(dev)
        try:
            with self.write_lock:
                rec, first = us.write_seen(self.cfg.ledger_dir, dev["uid"], ref_kind=b.get("ref_kind"), ref=b.get("ref"), item_id=b.get("item_id"),
                                           client=b.get("client"), main_rows=main, view_rows=views, clock=self.cfg.clock)
        except us.RefusedError as e:
            raise RejectError(422, str(e), e.code or "refused") from e
        except (ChainError, ValueError) as e:                       # 用户链读不出来（比如最后一行只写了一截）：不是 500
            raise RejectError(503, USER_CHAIN_BROKEN, "user_chain") from e
        return self._ok({"rid": rec["seq"], "recorded_at": rec["recorded_at"], "first": first, "where": "用户链"}, now)

    def _action_w(self, b: dict, now: datetime, dev: dict) -> Response:
        if b.get("view_ref") is None:                               # 没有所见版本的写法只给命令行
            raise RejectError(422, "卡片编号或所见版本的格式不对", "format")
        main, views = self._w_rows(dev)
        cal = self._calendar(read_json(self.cfg.snapshots / "latest.json") or {})
        try:
            with self.write_lock:
                recs, replay = us.write_action(
                    self.cfg.ledger_dir, dev["uid"], cal, idem=b.get("idem"), item_id=b.get("item_id"), view_ref=b.get("view_ref"), did=b.get("did"),
                    fraction=b.get("fraction"), falsify=b.get("falsify"), falsify_code=b.get("falsify_code"), confidence=b.get("confidence"),
                    note=b.get("note"), client=b.get("client"), main_rows=main, view_rows=views, clock=self.cfg.clock,
                    act_type=b.get("act_type"), derived=b.get("derived"))
        except PrivacyError as e:
            raise RejectError(422, TEXT_REFUSED, "text") from e
        except us.RefusedError as e:
            # 不完整的批、已作废的批用原编号重放（W18.2）：409，手机不能把它标成已发送
            status = 503 if e.code == "calendar" else 409 if e.code in ("incomplete_batch", "voided") else 422
            raise RejectError(status, str(e), e.code or "refused") from e
        except (ChainError, ValueError) as e:
            raise RejectError(503, USER_CHAIN_BROKEN, "user_chain") from e
        first = recs[0]
        visible = parse_ts(first["act_deadline"]).replace(hour=9, minute=25)      # 结果可见 = 截止那一天的北京 09:25
        timing = "late" if first["late"] else "结果可见前" if parse_ts(first["recorded_at"]) < visible else "结果可见后"
        data = {"seq": first["seq"], "hash": first["hash"][:8], "recorded_at": first["recorded_at"], "timing": timing, "seen": first.get("seen_seq") is not None,
                "n": len(recs), "batch_n": len(recs), "items": [{"item_id": r["item_id"], "seq": r["seq"], "hash": r["hash"][:8]} for r in recs],
                "replay": replay, "did": first["did"],          # 链上第一次写入的 did：重放时可能与这次请求里的不同（W4 返回第一次的结果）
                "receipt_where": "用户链"}
        return self._ok(data, now)

    def h_head(self, req, now, dev, m) -> Response:
        head = read_json(self.cfg.ledger_dir / "head.json")
        if head is None:
            return self._ok({"main": None}, now, "missing", "还没有账本链")
        if self.cfg.user_chain:
            mine = read_json(self.cfg.ledger_dir / "users" / dev["uid"] / "head.json")
            user = None
            if mine is not None:
                uch = read_chain(self.cfg.ledger_dir / "users" / dev["uid"])
                user = {"seq": mine.get("seq"), "hash": mine.get("hash"), "readable": bool(uch["hash_ok"] and not uch["partial_tail"]),
                        "incomplete_batches": len(us.incomplete(uch["rows"]))}        # 切换和退回之前必须是 0
            return self._ok({"main": {"seq": head.get("seq"), "hash": head.get("hash")}, "user": user}, now)
        st = self.cfg.state
        log = [r for r in st.rows("actions.jsonl") if r.get("uid") == dev["uid"]]
        mine_r = sum(r.get("uid") == dev["uid"] for r in st.rows("receipts.jsonl"))
        gl = {"n_actions": sum(r.get("t") == "done" for r in log), "n_receipts": mine_r, "incomplete_batches": len(incomplete_batches(log))}
        if dev["role"] == "owner":
            gl["unreadable_lines"] = st.bad_lines("actions.jsonl") + st.bad_lines("receipts.jsonl")
            gl["repairs"] = len(st.rows("repairs.jsonl"))
        return self._ok({"main": {"seq": head.get("seq"), "hash": head.get("hash")}, "gateway_log": gl}, now)


def incomplete_batches(log: list[dict]) -> list[str]:
    """网关日志里登记了 n 条、写成的不足 n 条的幂等编号（增补 W16.3 第 2 条）。log 是同一个用户的行。"""
    want: dict = {}
    got: dict = {}
    for r in log:
        if r.get("t") in ("intent", "done"):
            want[r["idem"]] = r.get("n")
        if r.get("t") == "done":
            got.setdefault(r["idem"], set()).add(r.get("i"))
    return sorted(k for k, n in want.items() if isinstance(n, int) and len(got.get(k, ())) < n)


def sign(priv: ec.EllipticCurvePrivateKey, method: str, target: str, ts: str, nonce: str, body: bytes) -> str:
    """给命令行自检和测试用的签名函数。写法与手机端一致：P-256、SHA-256、r 和 s 各 32 字节拼起来。"""
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    r, s = decode_dss_signature(priv.sign(canonical(method, target, ts, nonce, body), ec.ECDSA(hashes.SHA256())))
    return base64.b64encode(r.to_bytes(32, "big") + s.to_bytes(32, "big")).decode()


__all__ = ["Config", "ConfigError", "Gateway", "Request", "Response", "canonical", "check_config", "incomplete_batches", "ledger_links", "load_pub",
           "sign"]
