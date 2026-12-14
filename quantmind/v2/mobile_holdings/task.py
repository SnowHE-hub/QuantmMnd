"""一次性任务：只读地打开持仓库 → 诊断 → 比例版 → 旁路事件 → 写到内存文件系统（预登记 W13.1、W14、W19.2）.

顺序是定死的：先算好并检查比例版，再写旁路事件，最后才发布文件。事件写不成就不发布（W19.2 第 6 条）。
出错时只留异常的类型，不留消息：消息里可能带账户名或持仓内容。标准输出只有状态、数据日和是否发布。

金额版（C12，预登记 W23、W23.1、W23.3）：第三个开关打开时，在打开持仓库之前先确认本进程不可转储（不行就定为这一次不产出金额），
在比例版之后、写事件之前算好并检查金额版，
写事件前做事件的结构断言和按数值的边界断言，比例版发布之后再写金额版（补齐到定长）。金额版只写内存文件系统，
不进账本、不进比例版、不进标准输出和 last_run.json；写失败、开关关掉时连临时文件一起删。

持仓行为（C13，预登记 C13_holdings_actions.md、D1 事后改动 30）：第四个开关打开时，在比例版和金额版都写完之后，
由持仓库 d-1 → d 的股数变化推出买入、卖出、未动，写 holdings_actions 事件和 actions.json。这一步出任何错，
actions.json 写成 failed，比例版、金额版不受影响。开关关着时先删掉上一次留下的 actions.json，其余逐字节同以前。

复盘归因（C14，预登记 C14_review_page.md 第 4 节、D1 事后改动 31.3）：第五个开关打开时，在持仓行为之后调用
postmarket.review.attribution_section，只留各组的贡献占比和恒等式通过与否，写 review_attribution.json。不写事件。
这一步出任何错，review_attribution.json 写成 failed，前面三样不受影响。开关关着时先删掉上一次留下的文件，其余逐字节同以前。
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from quantmind.v2 import nodump
from quantmind.v2.decision_ledger import views as vw
from quantmind.v2.decision_ledger.chain import DuplicateKeyError
from quantmind.v2.decision_ledger.timing import iso, utcnow
from quantmind.v2.memfs import on_memory_fs, under_personal
from quantmind.v2.mobile_holdings import actions, amounts, ratio, review_attr

ENV_SWITCH = "QM_MOBILE_HOLDINGS"
ENV_OUT = "QM_MOBILE_HOLDINGS_DIR"
ENV_ACCOUNT = "QM_MOBILE_HOLDINGS_ACCOUNT"
ENV_AMOUNTS = "QM_MOBILE_HOLDINGS_AMOUNTS"            # 金额版（C12，裁决补充 D3'，预登记 W23）：默认关闭
ENV_ACTIONS = "QM_MOBILE_HOLDINGS_ACTIONS"            # 持仓行为（C13，D1 事后改动 30）：默认关闭
ENV_REVIEW = "QM_MOBILE_HOLDINGS_REVIEW"              # 复盘归因的比例版（C14，D1 事后改动 31.3）：默认关闭
OWNER = "u01"
FILE = "holdings_ratio.json"
AMOUNTS_FILE = "holdings_amounts.json"
ACTIONS_FILE = "actions.json"
REVIEW_FILE = "review_attribution.json"
PAGE = "diagnosis_ratio"
SCHEMA_VERSION = 1
SOURCE = "站长持仓的一次性任务（比例版，字段白名单 " + ratio.WHITELIST + "）"
AMOUNTS_SOURCE = "站长持仓的一次性任务（金额版，" + amounts.FORMAT + "）"
ACTIONS_SOURCE = "站长持仓的一次性任务（持仓行为，" + actions.FORMAT + "）"
REVIEW_SOURCE = "站长持仓的一次性任务（复盘归因，" + review_attr.FORMAT + "）"
NO_DB = "本机持仓库尚未创建，或里面还没有账户"
AMOUNTS_FAILED = "金额版没有通过检查，这一版不发金额；比例版照常"
NODUMP_FAILED = "这台电脑没能关掉任务进程的内存转储，这一版不发金额；比例版照常"
RC_OK, RC_CONFIG, RC_FAILED = 0, 2, 3
_harden = nodump.disable                              # 关掉本进程的内存转储并核对（W23.1 第 1 条）；测试里换成假的，免得把测试进程本身改成不可转储


class TaskError(RuntimeError):
    """配置不对或前提不满足。消息是固定的说明，不带路径以外的内容。"""


def enabled(env=os.environ) -> bool:
    return env.get(ENV_SWITCH) == "1"


def amounts_enabled(env=os.environ) -> bool:
    return env.get(ENV_AMOUNTS) == "1"


def actions_enabled(env=os.environ) -> bool:
    return env.get(ENV_ACTIONS) == "1"


def review_enabled(env=os.environ) -> bool:
    return env.get(ENV_REVIEW) == "1"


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
    """先写临时文件再换名。中途出任何错，临时文件当场删掉：金额版的临时文件里是完整的金额（Judge C12 的 B-2）。"""
    tmp = d / f".{name}.{os.getpid()}.tmp"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, d / name)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _clean_amounts(d: Path, *, keep_file: bool, name: str = AMOUNTS_FILE) -> str | None:
    """删掉金额版写到一半留下的临时文件；keep_file 为假（开关没开）时连金额版本身一起删（W23.1 第 2 条）。
    持仓行为的 actions.json 用同一个做法（name 换成它，C13）。

    删不掉（那个名字是目录、没有权限）不抛：返回第一个异常的类型，由调用方记进状态行。
    """
    err = None
    try:
        names = [p.name for p in d.iterdir() if p.name.startswith(f".{name}.") and p.name.endswith(".tmp")]
    except OSError as e:
        names, err = [], type(e).__name__
    if not keep_file:
        names.append(name)
    for n in names:
        try:
            os.unlink(d / n)
        except FileNotFoundError:
            pass
        except OSError as e:
            err = err or type(e).__name__
    return err


EVENT_KEYS = ("kind", "key", "page", "decision_date", "digest")
_DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
_HEX64 = re.compile(r"^[0-9a-f]{64}\Z")


def check_event(event: dict | None, page: str = PAGE) -> None:
    """将要写进账本的事件的结构断言（W23.1 第 3 条）：键恰好那五个，每个的形状固定，key 由其余字段拼成。事件里没有能放金额的地方。
    page：比例版是 diagnosis_ratio，持仓行为是 holdings_actions（D1 事后改动 30.1）。"""
    if event is None:
        return
    ok = (isinstance(event, dict) and tuple(event) == EVENT_KEYS and event["kind"] == "view" and event["page"] == page
          and isinstance(event["decision_date"], str) and _DATE.match(event["decision_date"]) is not None
          and isinstance(event["digest"], str) and _HEX64.match(event["digest"]) is not None
          and event["key"] == f"view:{page}:{event['decision_date']}:{event['digest']}")
    if not ok:
        raise amounts.AmountsError("将要写进账本的事件形状不对，整次不写")


def _dump(obj: dict) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def envelope(status: str, now: datetime, *, as_of: str | None = None, reason: str | None = None, data: dict | None = None,
             source: str = SOURCE) -> dict:
    return {"schema_version": SCHEMA_VERSION, "status": status, "reason": reason, "as_of": as_of, "generated_at": iso(now), "source": source,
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


def build(page: dict, now: datetime, *, with_event: bool, guard: amounts.Secrets | None = None) -> dict:
    """比例版页面 → 要下发的文件内容。with_event 为真时写旁路事件、给行加编号（没有持仓不记）。

    写事件之前：事件的结构断言；guard（这一版要守住的金额，没有就是 None）不为空时做边界断言（W23 第 3 条、W23.1 第 3 条）：
    将要写的事件、比例版原文、整份比例版里按数值出现这一版的任何一个金额，就抛 AmountsError，事件不写、文件也不会发布。
    """
    body = vw.page_bytes(page)
    view, items, event = None, [], None
    if with_event and page["holdings"]:
        salt = vw.load_salt(create=True)
        digest = vw.page_digest(salt, body)
        items = [{"ticker": r["ticker"], "decision_item_id": vw.row_id(salt, digest, body, r["ticker"], r["action"])} for r in page["holdings"]]
        event = {"kind": "view", "key": f"view:{PAGE}:{page['as_of']}:{digest}", "page": PAGE, "decision_date": page["as_of"], "digest": digest}
        view = {"page": PAGE, "decision_date": page["as_of"], "digest": digest}
    notes = []
    if not page["holdings"]:
        notes.append("现在没有持仓")
    elif view is None:
        notes.append("旁路事件的开关没有打开：这一版没有事件，这些行不能记录")
    doc = envelope("ok", now, as_of=page["as_of"], data={
        "page": page, "page_raw": body.decode("utf-8"), "view": view, "items": items, "recordable": view is not None, "notes": notes})
    check_event(event)                                                    # 事件的结构：没有能放金额的地方
    if guard:
        amounts.assert_absent(body, guard, shape=amounts.SHAPE_PAGE)      # 账本的边界：金额不进摘要和行编号的原料
        amounts.assert_absent(event, guard)                               # 金额不进事件（不说明形状：没有任何豁免）
        amounts.assert_absent(_dump(doc), guard, shape=amounts.SHAPE_FILE, schema_version=SCHEMA_VERSION)      # 金额不进比例版（旧客户端）
    if event is not None:
        with contextlib.suppress(DuplicateKeyError):                      # 同一版本只记第一次；批处理等锁，不跳过（W19.2 第 6 条）
            vw.view_chain().append(event)
    return doc


def build_actions_doc(page: dict, now: datetime, *, with_event: bool, guard: amounts.Secrets | None = None) -> dict:
    """持仓行为页面 → 要下发的 actions.json 内容（C13）。with_event 为真、并且有买卖条目时写 holdings_actions 事件、给条目加编号。

    写事件之前：事件的结构断言；guard 不为空（金额版开着）时再对事件做按数值的边界断言。页面本身不按数值比：
    页面里唯一的数是未动的只数，形状由 actions.check_page 钉死（预登记 C13 第 3.3 节）。
    """
    actions.check_page(page)
    body = vw.page_bytes(page)
    view, items, event = None, [], None
    if with_event and page["actions"]:
        salt = vw.load_salt(create=True)
        digest = vw.page_digest(salt, body)
        items = [{"ticker": r["ticker"], "decision_item_id": vw.row_id(salt, digest, body, r["ticker"], r["action"])} for r in page["actions"]]
        event = {"kind": "view", "key": f"view:{actions.PAGE}:{page['as_of']}:{digest}", "page": actions.PAGE, "decision_date": page["as_of"],
                 "digest": digest}
        view = {"page": actions.PAGE, "decision_date": page["as_of"], "digest": digest}
    notes = []
    if not page["actions"]:
        notes.append("昨天没有买卖")
    elif view is None:
        notes.append("旁路事件的开关没有打开：这一版没有事件，这些条目不能记录")
    doc = envelope("ok", now, as_of=page["as_of"], source=ACTIONS_SOURCE, data={
        "page": page, "page_raw": body.decode("utf-8"), "view": view, "items": items, "recordable": view is not None, "notes": notes})
    check_event(event, actions.PAGE)
    if guard:
        amounts.assert_absent(event, guard)                               # 金额不进事件（没有任何豁免）
    if event is not None:
        with contextlib.suppress(DuplicateKeyError):                      # 同一版本只记第一次
            vw.view_chain().append(event)
    return doc


def build_actions(store, account: str | None, d: str | None, now: datetime, guard: amounts.Secrets | None = None) -> tuple[dict, str | None]:
    """actions.json 的内容和失败时的异常类型。出错不拖累比例版：这一版的持仓行为是 failed（预登记 C13 第 3.3 节）。"""
    if account is None:
        return envelope("missing", now, reason=NO_DB, source=ACTIONS_SOURCE), None
    try:
        page = actions.build_page(store, account, d)
    except actions.NoPrevDayError:
        return envelope("no_prev", now, as_of=d, reason=actions.NO_PREV, source=ACTIONS_SOURCE), None
    except Exception as e:  # noqa: BLE001  只留类型：消息里可能带持仓内容
        return envelope("failed", now, as_of=d, reason=actions.FAILED, source=ACTIONS_SOURCE), type(e).__name__
    try:
        return build_actions_doc(page, now, with_event=vw.enabled(), guard=guard), None
    except Exception as e:  # noqa: BLE001
        return envelope("failed", now, as_of=d, reason=actions.FAILED, source=ACTIONS_SOURCE), type(e).__name__


def build_review(store, account: str | None, d: str | None, now: datetime, attribution: Callable | None = None) -> tuple[dict, str | None]:
    """review_attribution.json 的内容和失败时的异常类型（C14）。只有比例和恒等式通过与否；不写事件。出错不拖累前面几样。"""
    if account is None:
        return envelope("missing", now, reason=NO_DB, source=REVIEW_SOURCE), None
    try:
        attr = (attribution or review_attr.default_attribution)(store, account, d)
        page, notes = review_attr.build_page(attr)
        review_attr.check_page(page)
    except Exception as e:  # noqa: BLE001  只留类型：消息里可能带持仓内容
        return envelope("failed", now, as_of=d, reason=review_attr.FAILED, source=REVIEW_SOURCE), type(e).__name__
    return envelope("ok", now, as_of=page["as_of"], source=REVIEW_SOURCE, data={"page": page, "notes": notes}), None


def build_amounts(diag: dict, page: dict, now: datetime) -> tuple[dict, str | None]:
    """金额版的文件内容和失败时的异常类型。金额版出错不拖累比例版：这一版的金额版是 failed，比例版照常（docs 9.5）。"""
    try:
        data = amounts.build(diag, page, vw.page_bytes(page))
    except Exception as e:  # noqa: BLE001  只留类型：消息里可能带金额
        return envelope("failed", now, as_of=page["as_of"], reason=AMOUNTS_FAILED, source=AMOUNTS_SOURCE), type(e).__name__
    return envelope("ok", now, as_of=page["as_of"], data=data, source=AMOUNTS_SOURCE), None


def run(*, env=os.environ, clock: Callable[[], datetime] = utcnow, open_store=None, diagnose=None, account: str | None = None,
        attribution: Callable | None = None) -> tuple[int, dict]:
    """返回 (退出码, 一行状态)。open_store、diagnose、attribution 只给测试换成假的。"""
    if not enabled(env):
        return RC_OK, {"status": "disabled", "published": False}             # 开关没开：什么都不打开
    try:
        d = prepare_out(out_root(env))
    except TaskError as e:
        return RC_CONFIG, {"status": "refused", "published": False, "reason": str(e)}
    now = clock()
    with_amounts = amounts_enabled(env)
    cleanup_err = _clean_amounts(d, keep_file=with_amounts)              # 临时文件每次都清；开关关了连金额版一起删（docs 9.1）
    with_actions = actions_enabled(env)
    actions_cleanup = _clean_amounts(d, keep_file=with_actions, name=ACTIONS_FILE)      # 持仓行为同样（C13）
    with_review = review_enabled(env)
    review_cleanup = _clean_amounts(d, keep_file=with_review, name=REVIEW_FILE)         # 复盘归因同样（C14）
    # 是否产出金额在打开持仓库之前就定下（W23.3 第 4 条）：进程不可转储才产出（W23.1 第 1 条）。定为不产出之后，金额版一律 failed
    produce = with_amounts and _harden()
    try:
        store = (open_store or _open_store)()
        acct = pick_account(store, account or env.get(ENV_ACCOUNT)) if store is not None else None
        adoc, aerr, guard, as_of = None, None, None, None
        if acct is None:
            doc = envelope("missing", now, reason=NO_DB)
            if produce:
                adoc = envelope("missing", now, reason=NO_DB, source=AMOUNTS_SOURCE)
            elif with_amounts:
                adoc, aerr = envelope("failed", now, reason=NODUMP_FAILED, source=AMOUNTS_SOURCE), "CoreDumpable"
        else:
            diag = (diagnose or _diagnose)(store, acct)
            page = ratio.build_page(diag)
            ratio.check_page(page, _actions(), _rule_ids())
            if with_amounts:
                if produce:
                    adoc, aerr = build_amounts(diag, page, now)
                else:
                    adoc, aerr = envelope("failed", now, as_of=page["as_of"], reason=NODUMP_FAILED, source=AMOUNTS_SOURCE), "CoreDumpable"
                guard = amounts.secrets(adoc["data"], diag)              # 金额版没有产出时，诊断结果里的原值照样要守
            doc = build(page, now, with_event=vw.enabled(), guard=guard)
            as_of = page["as_of"]
        data = _dump(doc)
        _write(d, FILE, data)
        st = {"status": doc["status"], "published": True, "as_of": doc["as_of"], "sha256": hashlib.sha256(data).hexdigest()}
        if with_amounts:                                                  # 金额版的 sha256 不进状态：它是金额内容的指纹
            try:
                _write(d, AMOUNTS_FILE, amounts.pad(_dump(adoc), len((adoc["data"] or {}).get("holdings") or [])))
            except (OSError, amounts.AmountsError) as e:                  # 比例版已经发布了：金额版写不成就删掉旧的，不留下对不上的一对
                with contextlib.suppress(OSError):
                    os.unlink(d / AMOUNTS_FILE)
                adoc, aerr = {"status": "failed"}, type(e).__name__
            st["amounts"] = adoc["status"]
            if aerr:
                st["amounts_error"] = aerr
        if with_actions:                                                  # 持仓行为（C13）：比例版、金额版都写完之后才做
            xdoc, xerr = build_actions(store, acct, as_of, now, guard)
            try:
                _write(d, ACTIONS_FILE, _dump(xdoc))
            except OSError as e:                                          # 写不成就删掉旧的，不留下对不上的一版
                with contextlib.suppress(OSError):
                    os.unlink(d / ACTIONS_FILE)
                xdoc, xerr = {"status": "failed"}, type(e).__name__
            st["actions"] = xdoc["status"]
            if xerr:
                st["actions_error"] = xerr
        if with_review:                                                   # 复盘归因（C14）：前面几样都写完之后才做
            rdoc, rerr = build_review(store, acct, as_of, now, attribution)
            try:
                _write(d, REVIEW_FILE, _dump(rdoc))
            except OSError as e:                                          # 写不成就删掉旧的，不留下对不上的一版
                with contextlib.suppress(OSError):
                    os.unlink(d / REVIEW_FILE)
                rdoc, rerr = {"status": "failed"}, type(e).__name__
            st["review"] = rdoc["status"]
            if rerr:
                st["review_error"] = rerr
        rc = RC_OK
    except TaskError as e:
        st, rc = {"status": "refused", "published": False, "reason": str(e)}, RC_CONFIG
    except Exception as e:  # noqa: BLE001  只留类型：消息里可能带账户名或持仓内容
        st, rc = {"status": "failed", "published": False, "error": type(e).__name__}, RC_FAILED
    if cleanup_err:
        st["amounts_cleanup"] = cleanup_err
    if actions_cleanup:
        st["actions_cleanup"] = actions_cleanup
    if review_cleanup:
        st["review_cleanup"] = review_cleanup
    with contextlib.suppress(OSError):
        _write(d, "last_run.json", _dump({"at": iso(now), "rc": rc, **st}))
    return rc, st
