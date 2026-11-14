"""一次性任务：只读地打开持仓库 → 诊断 → 比例版 → 旁路事件 → 写到内存文件系统（预登记 W13.1、W14、W19.2）.

顺序是定死的：先算好并检查比例版，再写旁路事件，最后才发布文件。事件写不成就不发布（W19.2 第 6 条）。
出错时只留异常的类型，不留消息：消息里可能带账户名或持仓内容。标准输出只有状态、数据日和是否发布。
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from quantmind.v2.decision_ledger import views as vw
from quantmind.v2.decision_ledger.chain import DuplicateKeyError
from quantmind.v2.decision_ledger.timing import iso, utcnow
from quantmind.v2.memfs import on_memory_fs, under_personal
from quantmind.v2.mobile_holdings import ratio

ENV_SWITCH = "QM_MOBILE_HOLDINGS"
ENV_OUT = "QM_MOBILE_HOLDINGS_DIR"
ENV_ACCOUNT = "QM_MOBILE_HOLDINGS_ACCOUNT"
OWNER = "u01"
FILE = "holdings_ratio.json"
PAGE = "diagnosis_ratio"
SCHEMA_VERSION = 1
SOURCE = "站长持仓的一次性任务（比例版，字段白名单 " + ratio.WHITELIST + "）"
NO_DB = "本机持仓库尚未创建，或里面还没有账户"
RC_OK, RC_CONFIG, RC_FAILED = 0, 2, 3


class TaskError(RuntimeError):
    """配置不对或前提不满足。消息是固定的说明，不带路径以外的内容。"""


def enabled(env=os.environ) -> bool:
    return env.get(ENV_SWITCH) == "1"


def out_root(env=os.environ) -> Path:
    if env.get(ENV_OUT):
        return Path(env[ENV_OUT])
    rt = env.get("XDG_RUNTIME_DIR")
    if not rt:
        raise TaskError(f"没有设 {ENV_OUT}，也没有 XDG_RUNTIME_DIR：不知道往哪个内存文件系统写")
    return Path(rt) / "qm-mobile"


def user_dir(root: Path, uid: str = OWNER) -> Path:
    return Path(root) / "users" / uid


def prepare_out(root: Path) -> Path:
    """目标必须在内存文件系统上，不在个人目录下；一路建出来的目录都是 700。返回 users/u01 那一层。"""
    if under_personal(root):
        raise TaskError("产物不能写到个人目录下")
    d = user_dir(root)
    anc = d
    while not os.path.lexists(anc):
        anc = anc.parent
    if os.path.realpath(anc) != os.path.normpath(os.path.abspath(anc)):      # 路径上任何一段是符号链接（含悬空的）：不跟着走
        raise TaskError("目标目录的路径上有符号链接，不写")
    if under_personal(os.path.realpath(anc)) or not on_memory_fs(anc):
        raise TaskError("目标不在内存文件系统上，不写。比例版只放内存文件系统（重启即无），不进磁盘上的任何目录")
    try:
        for p in (Path(root), Path(root) / "users", d):
            if p.is_symlink():
                raise TaskError("目标目录的路径上有符号链接，不写")
            if not p.exists():
                os.makedirs(p, 0o700) if p == Path(root) else os.mkdir(p, 0o700)
            os.chmod(p, 0o700)
    except OSError as e:
        raise TaskError("目标目录建不出来") from e
    if not on_memory_fs(d):
        raise TaskError("目标不在内存文件系统上，不写")
    return d


def _write(d: Path, name: str, data: bytes) -> None:
    tmp = d / f".{name}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, d / name)


def _dump(obj: dict) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def envelope(status: str, now: datetime, *, as_of: str | None = None, reason: str | None = None, data: dict | None = None) -> dict:
    return {"schema_version": SCHEMA_VERSION, "status": status, "reason": reason, "as_of": as_of, "generated_at": iso(now), "source": SOURCE,
            "data": data if status == "ok" else None}


def _open_store():
    from quantmind.v2.holdings.store import db_path
    from quantmind.v2.mobile_holdings.store_ro import ReadOnlyStore
    return ReadOnlyStore() if db_path().is_file() else None


def _diagnose(store, account: str) -> dict:
    """调用路由函数内部的诊断函数，不调用路由函数（W13.1）：路由函数会对完整页面写 diagnosis 事件。"""
    from quantmind.v2.api import holdings as hapi
    return hapi._diagnose(store, account, None, hapi.get_deps_factory())


def _actions() -> tuple[str, ...]:
    from quantmind.v2.exits.schema import ACTIONS
    return tuple(ACTIONS)


def _rule_ids() -> frozenset:
    """退出规则模块里登记过的规则编号：比例版的 rules 只许是这些（W22）。"""
    from quantmind.v2.exits.rules import RULES
    return frozenset(RULES)


def pick_account(store, wanted: str | None) -> str | None:
    names = [a["name"] for a in store.list_accounts()]
    if wanted:
        if wanted not in names:
            raise TaskError("持仓库里没有指定的那个账户")
        return wanted
    if len(names) > 1:
        raise TaskError(f"持仓库里有不止一个账户，要用 {ENV_ACCOUNT} 指定用哪一个")
    return names[0] if names else None


def build(page: dict, now: datetime, *, with_event: bool) -> dict:
    """比例版页面 → 要下发的文件内容。with_event 为真时写旁路事件、给行加编号（没有持仓不记）。"""
    body = vw.page_bytes(page)
    view, items = None, []
    if with_event and page["holdings"]:
        salt = vw.load_salt(create=True)
        digest = vw.page_digest(salt, body)
        items = [{"ticker": r["ticker"], "decision_item_id": vw.row_id(salt, digest, body, r["ticker"], r["action"])} for r in page["holdings"]]
        with contextlib.suppress(DuplicateKeyError):                      # 同一版本只记第一次；批处理等锁，不跳过（W19.2 第 6 条）
            vw.view_chain().append({"kind": "view", "key": f"view:{PAGE}:{page['as_of']}:{digest}", "page": PAGE, "decision_date": page["as_of"],
                                    "digest": digest})
        view = {"page": PAGE, "decision_date": page["as_of"], "digest": digest}
    notes = []
    if not page["holdings"]:
        notes.append("现在没有持仓")
    elif view is None:
        notes.append("旁路事件的开关没有打开：这一版没有事件，这些行不能记录")
    return envelope("ok", now, as_of=page["as_of"], data={
        "page": page, "page_raw": body.decode("utf-8"), "view": view, "items": items, "recordable": view is not None, "notes": notes})


def run(*, env=os.environ, clock: Callable[[], datetime] = utcnow, open_store=None, diagnose=None, account: str | None = None) -> tuple[int, dict]:
    """返回 (退出码, 一行状态)。open_store、diagnose 只给测试换成假的。"""
    if not enabled(env):
        return RC_OK, {"status": "disabled", "published": False}             # 开关没开：什么都不打开
    try:
        d = prepare_out(out_root(env))
    except TaskError as e:
        return RC_CONFIG, {"status": "refused", "published": False, "reason": str(e)}
    now = clock()
    try:
        store = (open_store or _open_store)()
        acct = pick_account(store, account or env.get(ENV_ACCOUNT)) if store is not None else None
        if acct is None:
            doc = envelope("missing", now, reason=NO_DB)
        else:
            page = ratio.build_page((diagnose or _diagnose)(store, acct))
            ratio.check_page(page, _actions(), _rule_ids())
            doc = build(page, now, with_event=vw.enabled())
        data = _dump(doc)
        _write(d, FILE, data)
        st = {"status": doc["status"], "published": True, "as_of": doc["as_of"], "sha256": hashlib.sha256(data).hexdigest()}
        rc = RC_OK
    except TaskError as e:
        st, rc = {"status": "refused", "published": False, "reason": str(e)}, RC_CONFIG
    except Exception as e:  # noqa: BLE001  只留类型：消息里可能带账户名或持仓内容
        st, rc = {"status": "failed", "published": False, "error": type(e).__name__}, RC_FAILED
    with contextlib.suppress(OSError):
        _write(d, "last_run.json", _dump({"at": iso(now), "rc": rc, **st}))
    return rc, st
