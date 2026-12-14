"""按用户的动作链（预登记增补 W、W13、W14、W15）.

每个用户一条链 decision_ledger/users/<uid>/，放三种事件：seen（“显示”回执）、user_action，和 void（作废一个不完整的批，W16.1）。
事件里不写 uid：是谁只由目录名决定。成员没有盐，没有 view 事件。
默认不启用：只有设了 QM_DECISION_USER_CHAIN=1（W15.1）才往这里写；没有设时账本的写入路径与以前完全相同。
这个模块只用标准库，不导入持仓库，不打开个人目录。

没有在这里实现的（W15.7）：W6 的二乘二表和信心校准、W7 的本机个人映射、W13.1 的 diagnosis_ratio 批处理事件。
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from quantmind.v2.decision_ledger.chain import (
    GENESIS,
    Chain,
    DuplicateKeyError,
    _fsync_dir,
    canonical,
    record_hash,
)
from quantmind.v2.decision_ledger.privacy import assert_user_text
from quantmind.v2.decision_ledger.timing import Calendar, close_of, iso, utcnow

USER_KINDS = ("seen", "user_action", "void")                  # void：作废一个不完整的批（W16.1）
OWNER = "u01"
UID_RE = re.compile(r"^u\d{2}$")
IDEM_RE = re.compile(r"^[0-9a-f]{32}$")                       # W4、W12 第 7 条：别的写法会被隐私闸误拒
REF_RE = re.compile(r"^[0-9a-f]{16}$")
CARD_RE = re.compile(r"^card:(\d{4}-\d{2}-\d{2}):([a-z_]+)$")
PV_RE = re.compile(r"^pv:([0-9a-f]{16}):[0-9a-f]{16}$")
CLIENT_RE = re.compile(r"^[A-Za-z0-9._-]{1,20}$")
MERGED_CARD = frozenset({"paper_orders"})                     # W13.2：v1 只有这一段用合并卡
DID = ("照做", "不照做", "部分照做")
CONFIDENCE = ("低", "中", "高")
FALSIFY_CODES = ("below_ma20", "underperform_pool_20d", "downgrade_event", "earnings_miss")
BATCH_SAME = ("did", "fraction", "falsify", "falsify_code", "confidence", "note", "view_ref", "client", "decision_date", "seen_seq",
              "act_deadline", "recorded_at", "late")          # W15.3；后两项是 W16.2：同一批用同一个时刻
VOID_REASON = "incomplete_batch"
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAX_BATCH = 999                                               # 键里的序号是三位
# 事后改动 30（C13 持仓行为确认）：holdings_actions 页面的 pv: 条目，动作类型是“实际执行”
ACTUAL_PAGE = "holdings_actions"
ACT_TYPE = "实际执行"
DERIVED = "由持仓变化推出"
ACTUAL_DID = ("确认", "不是我做的")
ACTUAL_EMPTY = ("fraction", "falsify", "falsify_code", "confidence")    # 30.3：这四项在“实际执行”的动作里一律为空


class RefusedError(ValueError):
    """请求不合规矩：不写任何事件。消息是固定的中文说明，不回显请求内容。"""

    def __init__(self, reason: str, code: str = "refused"):
        super().__init__(reason)
        self.code = code


def enabled() -> bool:
    return os.environ.get("QM_DECISION_USER_CHAIN") == "1"


def users_dir(root: Path) -> Path:
    return Path(root) / "users"


def user_chain(root: Path, uid: str, clock: Callable[[], datetime] = utcnow) -> Chain:
    if not UID_RE.match(uid):
        raise ValueError("用户编号的格式不对")
    return Chain(users_dir(root) / uid, clock=clock, kinds=USER_KINDS)


def _prepare(root: Path) -> None:
    """users/ 和 views/ 一样不进仓库、备份和上传清单（W1）。"""
    d = users_dir(root)
    d.mkdir(parents=True, exist_ok=True)
    ignore = d / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n", encoding="utf-8")


def list_uids(root: Path) -> list[str]:
    d = users_dir(root)
    if not d.is_dir():
        return []
    return sorted(x.name for x in d.iterdir() if x.is_dir() and UID_RE.match(x.name))


def card_of(item: dict) -> str | None:
    """条目所属的合并卡编号；这一段不是合并卡的段就没有。"""
    return f"card:{item['decision_date']}:{item['section']}" if item.get("section") in MERGED_CARD else None


# ---------------------------------------------------------------------------- 指认版本（W3、W13.2、W14.5、W15.5）
def _freeze_by_ref(main_rows: list[dict], ref: str) -> dict | None:
    return next((r for r in main_rows if r.get("kind") == "freeze" and r.get("status") == "ok" and str(r.get("hash", "")).startswith(ref)), None)


def _view_by_ref(view_rows: list[dict], ref: str) -> dict | None:
    return next((r for r in view_rows if r.get("kind") == "view" and str(r.get("digest", "")).startswith(ref)), None)


def resolve(main_rows: list[dict], view_rows: list[dict], item_id, ref_kind, ref) -> dict:
    """卡片或条目加所见版本 → {decision_date, items, card, section}。对不上就拒绝。

    items：公开项是冻结事件里的条目（合并卡是全部条目）；pv: 项账本里没有条目内容，是 [{"item_id": ...}]。
    """
    if not isinstance(item_id, str) or not isinstance(ref, str) or not REF_RE.match(ref) or ref_kind not in ("freeze", "view"):
        raise RefusedError("卡片编号或所见版本的格式不对", "format")
    if ref_kind == "view":
        m = PV_RE.match(item_id)
        ev = _view_by_ref(view_rows, ref)
        if not m or m.group(1) != ref or ev is None:
            raise RefusedError("账本里没有这张卡的这个版本。先同步，再记录。", "version")
        return {"decision_date": ev["decision_date"], "items": [{"item_id": item_id}], "card": None, "section": None, "page": ev.get("page")}
    ev = _freeze_by_ref(main_rows, ref)
    if ev is None or ev.get("shown_to_user") is False:        # W18.3：没有给用户看过的冻结事件，不能回执也不能记录
        raise RefusedError("账本里没有这张卡的这个版本。先同步，再记录。", "version")
    cm = CARD_RE.match(item_id)
    if cm:
        if (ev.get("decision_date"), ev.get("section")) != (cm.group(1), cm.group(2)):
            raise RefusedError("账本里没有这张卡的这个版本。先同步，再记录。", "version")
        if ev["section"] not in MERGED_CARD:
            raise RefusedError("这一段没有合并卡", "card")
        items = list(ev.get("items") or [])
        if not items:
            raise RefusedError("这张卡没有条目，不可记录", "empty_card")
        if len(items) > MAX_BATCH:
            raise RefusedError("这张卡的条目太多，要逐条记录", "card")
        return {"decision_date": ev["decision_date"], "items": items, "card": item_id, "section": ev["section"], **_times(ev)}
    hit = [it for it in ev.get("items") or [] if it.get("item_id") == item_id]
    if not hit:
        raise RefusedError("账本里没有这张卡的这个版本。先同步，再记录。", "version")
    return {"decision_date": ev["decision_date"], "items": hit, "card": None, "section": ev["section"], **_times(ev)}


def _times(ev: dict) -> dict:
    return {"next_session": ev.get("next_session"), "result_visible_at": ev.get("result_visible_at")}


def next_session_for(d: str, ledger_next, cal: Calendar | None) -> str:
    """决策日的下一个交易日。先看冻结事件自己记的，再看日历；两边都有而不一致、或者都没有，就拒绝，绝不写一个猜的值。

    日历只在它确实包含这个决策日时才算数：Calendar.next_session 对早于日历起点的日期不报错，会返回日历的第一天，
    那样写下去的截止时刻是错的，而且链只能追加，改不回来（Judge B2 的 BL-1）。
    """
    led = ledger_next if isinstance(ledger_next, str) and ISO_DATE_RE.match(ledger_next) and ledger_next > d else None
    from_cal = None
    if cal is not None and cal.is_trading(d):
        try:
            from_cal = cal.next_session(d)
        except LookupError:
            from_cal = None
    if led and from_cal and led != from_cal:
        raise RefusedError("账本记的下一交易日与日历对不上，定不了截止时刻，没有写入", "calendar")
    if not (led or from_cal):
        raise RefusedError("日历不够长，定不了这个决策日的截止时刻，没有写入", "calendar")
    return led or from_cal


# ---------------------------------------------------------------------------- 写：回执（W3）
def write_seen(root: Path, uid: str, *, ref_kind, ref, item_id, client, main_rows: list[dict], view_rows: list[dict],
               clock: Callable[[], datetime] = utcnow) -> tuple[dict, bool]:
    """返回 (回执事件, 是不是第一次)。同一版本的同一张卡只记第一次；时刻只有服务器的 recorded_at。"""
    if not isinstance(client, str) or not CLIENT_RE.match(client):
        raise RefusedError("client 的格式不对", "format")
    t = resolve(main_rows, view_rows, item_id, ref_kind, ref)
    key = f"seen:{ref_kind}:{ref}:{item_id}"
    _prepare(root)
    chain = user_chain(root, uid, clock)
    try:
        return chain.append({"kind": "seen", "key": key, "ref_kind": ref_kind, "ref": ref, "item_id": item_id, "decision_date": t["decision_date"],
                             "client": client}), True
    except DuplicateKeyError:
        return next(r for r in chain.read() if r.get("key") == key), False


# ---------------------------------------------------------------------------- 写：动作（W4、W13.2、W14.7）
def _find_seen(rows: list[dict], ref: str, item_id: str, card: str | None) -> int | None:
    """W15.4：先找条目级的回执，没有就找卡片级的。seq 由服务器查，不取客户端的值。"""
    for want in (item_id, card):
        if want is None:
            continue
        hit = next((r["seq"] for r in rows if r.get("kind") == "seen" and r.get("ref") == ref and r.get("item_id") == want), None)
        if hit is not None:
            return hit
    return None


def actual_problem(page, act_type, derived, did, empty: dict) -> str | None:
    """事后改动 30.4：动作和它指认的页面对不对得上。返回问题的固定说明；对得上返回 None。

    页面是 holdings_actions：必须带 act_type、derived，did 只能是确认、不是我做的，四个字段为空。别的页面和冻结项：不许带这两个键，did 照旧。
    """
    if page == ACTUAL_PAGE:
        if act_type != ACT_TYPE or derived != DERIVED:
            return "持仓行为的条目要带动作类型“实际执行”和“由持仓变化推出”的标记"
        if did not in ACTUAL_DID:
            return "持仓行为的条目只能记确认或不是我做的"
        if any(empty.get(k) is not None for k in ACTUAL_EMPTY):
            return "持仓行为的条目不记比例、证伪条件和信心"
        return None
    if act_type is not None or derived is not None:
        return "只有持仓行为的条目才有动作类型“实际执行”"
    if did not in DID:
        return "did 只能是照做、不照做、部分照做"
    return None


def write_action(root: Path, uid: str, cal: Calendar, *, idem, item_id, view_ref, did, fraction=None, falsify=None, falsify_code=None,
                 confidence=None, note=None, client, main_rows: list[dict], view_rows: list[dict],
                 clock: Callable[[], datetime] = utcnow, act_type=None, derived=None) -> tuple[list[dict], bool]:
    """写一条动作，或把合并卡展开成一批。返回 (写下的事件, 是不是重放)。

    view_ref 为 None 只给命令行用（W10）：没有所见版本，没有回执，不能对合并卡操作。
    同一个幂等编号重放：返回第一次写下的事件，不写第二次（W4）。
    act_type、derived：只给持仓行为的条目（事后改动 30），别的条目不许带；不带时事件里没有这两个键，与以前逐字节相同。
    """
    if not isinstance(idem, str) or not IDEM_RE.match(idem):
        raise RefusedError("幂等编号要是 32 位小写十六进制", "format")
    if did not in DID and not (act_type is not None and did in ACTUAL_DID):
        raise RefusedError("did 只能是照做、不照做、部分照做", "format")
    if fraction is not None and (did != "部分照做" or isinstance(fraction, bool) or not isinstance(fraction, (int, float)) or not 0 < fraction < 1):
        raise RefusedError("fraction 只用于部分照做，取值在 0 和 1 之间", "format")
    if falsify_code is not None and falsify_code not in FALSIFY_CODES:
        raise RefusedError("falsify_code 不在预登记的四个取值里", "format")
    if confidence is not None and confidence not in CONFIDENCE:
        raise RefusedError("confidence 只能是低、中、高", "format")
    if not isinstance(client, str) or not CLIENT_RE.match(client):
        raise RefusedError("client 的格式不对", "format")
    for x in (falsify, note):
        if x is not None and not isinstance(x, str):
            raise RefusedError("备注和证伪条件要是文字", "format")
    assert_user_text(note)                                    # PrivacyError：调用方换成固定说明，不回显
    assert_user_text(falsify)
    if view_ref is None:
        t = _resolve_without_ref(main_rows, view_rows, item_id)
        ref = None
    else:
        if not isinstance(view_ref, dict) or set(view_ref) != {"ref_kind", "ref"}:
            raise RefusedError("卡片编号或所见版本的格式不对", "format")
        t = resolve(main_rows, view_rows, item_id, view_ref["ref_kind"], view_ref["ref"])
        ref = view_ref["ref"]
    bad = actual_problem(t.get("page"), act_type, derived, did,
                         {"fraction": fraction, "falsify": falsify, "falsify_code": falsify_code, "confidence": confidence})
    if bad:
        raise RefusedError(bad, "actual")
    d = t["decision_date"]
    deadline = iso(close_of(next_session_for(d, t.get("next_session"), cal)))
    _prepare(root)
    chain = user_chain(root, uid, clock)
    rows = chain.read()
    old = _batch_rows(rows, idem)
    if old:
        return _replayed(rows, idem, old), True
    items = t["items"]
    batch = t["card"] is not None
    if ref is None:
        seen = None
    elif batch:
        seen = _find_seen(rows, ref, t["card"], None)
    else:
        seen = _find_seen(rows, ref, item_id, card_of(items[0]) if t["section"] else None)
    events = []
    for i, it in enumerate(items):
        ev = {"kind": "user_action", "key": f"act:{idem}:{i:03d}" if batch else f"act:{idem}", "item_id": it["item_id"], "decision_date": d,
              "did": did, "falsify": falsify, "fraction": fraction, "note": note, "act_deadline": deadline, "view_ref": view_ref,
              "seen_seq": seen, "confidence": confidence, "client": client, "falsify_code": falsify_code}
        if batch:
            ev["batch"] = {"id": idem, "n": len(items), "i": i}
        if act_type is not None:                              # 事后改动 30.2：只在持仓行为的动作里有这两个键
            ev["act_type"], ev["derived"] = act_type, derived
        events.append(ev)
    try:
        return chain.append_many(events), False               # 同一把锁内：要么全写，要么一条不写
    except DuplicateKeyError:
        rows = chain.read()
        return _replayed(rows, idem, _batch_rows(rows, idem)), True      # 并发的同一个编号：另一个请求先写完了


def _replayed(rows: list[dict], idem: str, old: list[dict]) -> list[dict]:
    """W18.2：重放只对一次完整的记录算数。链上这个编号对应的是不完整的批、或已经作废的批，就拒绝，不当作成功。"""
    st = batch_state(rows).get(idem)
    if st is not None and st["rows"]:
        if st["void"] is not None:
            raise RefusedError("这次记录没有写完，已经在电脑上作废了。请重新记一次。", "voided")
        if not st["complete"]:
            raise RefusedError("这次记录没有写完。要先在电脑上处理，之后重新记一次。", "incomplete_batch")
    return old


def incomplete(rows: list[dict]) -> list[str]:
    """这条用户链上不完整、又还没有作废的批号。切换和退回之前必须是空的（Judge B3 6.1 节第 1、2 条）。"""
    return sorted(str(bid) for bid, x in batch_state(rows).items() if x["rows"] and not x["complete"] and x["void"] is None)


def batch_state(rows: list[dict]) -> dict:
    """批号 → {rows, n, complete, void}。complete：恰好 n 条、序号 0 到 n−1 各一次（W14.3 第 1 条）。"""
    out: dict = {}
    for r in rows:
        b = r.get("batch")
        if r.get("kind") == "user_action" and isinstance(b, dict) and "id" in b:
            out.setdefault(b["id"], {"rows": [], "void": None})["rows"].append(r)
        elif r.get("kind") == "void":
            out.setdefault(r.get("batch_id"), {"rows": [], "void": None})["void"] = r
    for x in out.values():
        ns = {r["batch"].get("n") for r in x["rows"]}
        x["n"] = ns.pop() if len(ns) == 1 else None
        idx = [r["batch"].get("i") for r in x["rows"]]
        x["complete"] = isinstance(x["n"], int) and len(idx) == x["n"] and sorted(idx, key=repr) == sorted(range(x["n"]), key=repr)
    return out


def voided_ids(rows: list[dict]) -> set:
    return {r.get("batch_id") for r in rows if r.get("kind") == "void"}


def live_rows(rows: list[dict]) -> list[dict]:
    """去掉被作废的批里的动作：它们不算数，不参与卡片状态，不进任何表（W16.1 第 6 条）。"""
    dead = voided_ids(rows)
    return [r for r in rows if not (r.get("kind") == "user_action" and isinstance(r.get("batch"), dict) and r["batch"].get("id") in dead)]


def write_void(root: Path, uid: str, batch_id, clock: Callable[[], datetime] = utcnow) -> dict:
    """作废一个不完整的批（W16.1）。只有命令行调用它；网关没有这个入口。完整的批、不存在的批号、已经作废过的，都拒绝。"""
    if not isinstance(batch_id, str) or not IDEM_RE.match(batch_id):
        raise RefusedError("批号要是 32 位小写十六进制", "format")
    chain = user_chain(root, uid, clock)
    st = batch_state(chain.read()).get(batch_id)
    if st is None or not st["rows"]:
        raise RefusedError("这条链上没有这个批号的动作", "version")
    if st["void"] is not None:
        raise RefusedError("这一批已经作废过了", "void")
    if st["complete"]:
        raise RefusedError("这一批是完整的，不能作废", "void")
    return chain.append({"kind": "void", "key": f"void:{batch_id}", "batch_id": batch_id, "reason": VOID_REASON})


# ---------------------------------------------------------------------------- 尾部半行的恢复（W18.1）
def torn_dir(root: Path, uid: str) -> Path:
    return users_dir(root) / uid / "torn"


def torn_log(root: Path, uid: str) -> list[dict]:
    return read_torn_log(torn_dir(root, uid))


def read_torn_log(td: Path) -> list[dict]:
    try:
        text = (td / "log.jsonl").read_text(encoding="utf-8")
    except OSError:
        return []
    out = []
    for ln in text.split("\n"):
        try:
            x = json.loads(ln)
        except ValueError:
            continue
        if isinstance(x, dict):
            out.append(x)
    return out


def _log_append(td: Path, entry: dict) -> None:
    """登记追加一行。上一次写登记时断电留下的半行单独成行留着（不删），新的一行不接在它后面，否则新的一行也读不出来。"""
    fd = os.open(td / "log.jsonl", os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o644)
    try:
        size = os.fstat(fd).st_size
        lead = b"\n" if size and os.pread(fd, 1, size - 1) != b"\n" else b""
        os.write(fd, lead + (json.dumps(entry, ensure_ascii=True, sort_keys=True) + "\n").encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)


def open_repairs(log: list[dict]) -> list[dict]:
    """登记里有 intent、没有 done 的恢复（W19.1）。一次恢复用（起始字节, sha256, 文件名）认。"""
    def ident(e: dict) -> tuple:
        return (e.get("offset"), e.get("sha256"), e.get("file"), e.get("at") if e.get("phase") == "intent" else e.get("intent_at"))
    done = {ident(e) for e in log if e.get("phase") == "done"}
    return [e for e in log if e.get("phase") == "intent" and ident(e) not in done]


def _crash(point: str) -> None:
    """测试用的断电点：平时什么都不做。"""


def repair_tail(root: Path, uid: str, clock: Callable[[], datetime] = utcnow) -> dict:
    """用户链的最后一行没有以换行符结束时的恢复。只有命令行调用它；网关没有这个入口。

    只处理这一种情况。最后一行是没写完的一截：把这一截字节原样搬到 torn/ 下，链文件截到最后一个换行符（只隔离，不删除）。
    最后一行其实是完整的、哈希对得上的一条事件，只是少了换行符：只补一个换行符。
    别的情况（前面的行读不出来或哈希对不上、链头超前或对不上）一律拒绝，不动文件。

    登记先行、两阶段（W19.1）：动手之前在 torn/log.jsonl 里写一行 intent，全部做完再写一行 done。中途断电后重跑是幂等的：
    沿用 intent 里的文件名接着做，不会多出第二份 .bin，也不会留下没有登记的文件。返回 done 那一行。
    """
    return repair_chain_tail(user_chain(root, uid, clock), torn_dir(root, uid), clock)


def main_torn_dir(root: Path) -> Path:
    return Path(root) / "torn"


def repair_main_tail(root: Path, clock: Callable[[], datetime] = utcnow) -> dict:
    """主链尾部的恢复（D1 事后改动 19）：做法与用户链完全相同，半行搬到账本目录下的 torn/。

    只由命令行 `repair-tail --main --confirm` 调用：网关、冻结、打分、verify 都不调用它。持主链的独占锁，与冻结、打分不会同时进行。
    """
    return repair_chain_tail(Chain(root, clock=clock), main_torn_dir(root), clock)


def _write_once(td: Path, name: str, data: bytes, sha: str) -> Path:
    """把 data 写成 td/name：先写一个每次不同名的临时文件（落盘），再用硬链接改名（同名文件已经在就失败，绝不覆盖），最后读回核对（W20）。
    上一次断电留下的临时文件不挡路，留着不删。"""
    dst = td / name
    tmp = td / f".{name}.{os.getpid()}.{secrets.token_hex(3)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o444)
    try:
        n = os.write(fd, data)
        if n != len(data):
            raise RefusedError("隔离出去的文件没有写全（磁盘满？），没有截链文件。", "chain")
        os.fsync(fd)
    finally:
        os.close(fd)
    os.link(tmp, dst)                                     # 已经有同名文件就抛 FileExistsError：绝不覆盖搬出去的东西
    os.unlink(tmp)
    if not _same_bytes(dst, sha, len(data)):              # 读回核对：对不上就不截链（W20 第 1 条）
        raise RefusedError("隔离出去的文件读回来对不上，没有截链文件。", "chain")
    return dst


def _hash_chain(lines: list[bytes]) -> list[dict] | None:
    """一串完整的行（不含空白行）：都是对象、seq 从 1 连续、prev_hash 一环扣一环、哈希对得上，返回解析结果；否则 None。"""
    prev, out = GENESIS, []
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            return None
        if not isinstance(r, dict) or r.get("seq") != len(out) + 1 or r.get("prev_hash") != prev or record_hash(prev, r) != r.get("hash"):
            return None
        prev = r["hash"]
        out.append(r)
    return out


def _finished_then_appended(complete: bytes, it: dict, td: Path) -> bool:
    """事后改动 20.2：登记里没做完的那一次，其实已经截好（或补好换行符），只是没写 done，之后链又往后写了。

    complete 是链里以换行符结束的那一段。条件全部满足才算：起始字节之前恰好是 intent 记的那么多行完整事件；
    半行的情形 .bin 完好、起始字节处是一条新的规范化事件；补换行符的情形起始字节处还是那一截、后面紧跟换行符；整段哈希一环扣一环。
    """
    off, n, mode = it.get("offset"), it.get("lines_before"), it.get("mode")
    if not isinstance(off, int) or isinstance(off, bool) or not isinstance(n, int) or isinstance(n, bool) or off < 0 or off >= len(complete):
        return False
    if off and complete[off - 1:off] != b"\n":
        return False
    rows = _hash_chain([x for x in complete.split(b"\n") if x.strip()])
    if rows is None:
        return False
    if len([x for x in complete[:off].split(b"\n") if x.strip()]) != n or len(rows) <= n:
        return False
    first_after = complete[off:].split(b"\n", 1)[0]
    if mode == "moved":
        return (isinstance(it.get("file"), str) and _same_bytes(td / it["file"], it.get("sha256"), it.get("bytes"))
                and canonical(rows[n]).encode("utf-8") == first_after)
    if mode == "newline":
        b = it.get("bytes")
        return (isinstance(b, int) and hashlib.sha256(complete[off:off + b]).hexdigest() == it.get("sha256")
                and complete[off + b:off + b + 1] == b"\n" and first_after == complete[off:off + b])
    return False


def repair_chain_tail(chain: Chain, td: Path, clock: Callable[[], datetime] = utcnow) -> dict:
    """repair_tail 和 repair_main_tail 共用的做法（W18.1、W19.1、W20、事后改动 19、20）。"""
    if not chain.path.exists():
        raise RefusedError("这条链不存在", "version")
    if chain.path.is_symlink():
        raise RefusedError("链文件是符号链接，不动它", "chain")
    if td.is_symlink() or (td.exists() and not td.is_dir()):
        raise RefusedError("torn 不是一个普通目录（是文件或符号链接），没有动文件。", "chain")
    with open(chain.lock_path, "a+", encoding="utf-8") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        pending = open_repairs(read_torn_log(td))
        if len(pending) > 1:
            raise RefusedError("登记里有不止一次没做完的恢复，没有动文件。", "chain")
        data = chain.path.read_bytes()
        if not data or data.endswith(b"\n"):
            if pending:                                           # 上一次已经把链截好（或补好换行符），只差 done 这一行
                it = pending[0]
                want = it["offset"] if it["mode"] == "moved" else it["offset"] + it["bytes"] + 1
                tail_ok = it["mode"] != "newline" or hashlib.sha256(data[it["offset"]:-1]).hexdigest() == it["sha256"]
                file_ok = it["mode"] != "moved" or _same_bytes(td / it["file"], it["sha256"], it["bytes"])
                if len(data) == want and tail_ok and file_ok:
                    return _finish(td, it, clock)
                if _finished_then_appended(data, it, td):         # 已经做完、只是没登记，之后链又往后写了：补登记（事后改动 20.2）
                    return _finish(td, it, clock)
                raise RefusedError("登记里有一次没做完的恢复，与现在的链对不上，没有动文件。", "chain")
            raise RefusedError("最后一行是完整的，没有要修的。别的问题这个命令不处理。", "tail")
        cut = data.rfind(b"\n") + 1
        prev, hashes = GENESIS, []
        for line in data[:cut].split(b"\n"):
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except ValueError as e:
                raise RefusedError("前面有一行读不出来。这不是尾部半行的问题，没有动文件。", "chain") from e
            if not isinstance(r, dict) or r.get("seq") != len(hashes) + 1 or r.get("prev_hash") != prev or record_hash(prev, r) != r.get("hash"):
                raise RefusedError("前面的行与哈希链对不上。这不是尾部半行的问题，没有动文件。", "chain")
            prev = r["hash"]
            hashes.append(prev)
        tail = data[cut:]
        whole = False
        try:
            r = json.loads(tail)
            whole = (isinstance(r, dict) and r.get("seq") == len(hashes) + 1 and r.get("prev_hash") == prev and record_hash(prev, r) == r.get("hash")
                     and canonical(r).encode("utf-8") == tail)
        except ValueError:
            whole = False
        n_before = len(hashes)
        if whole:
            hashes.append(r["hash"])
        try:
            head = json.loads(chain.head_path.read_text(encoding="utf-8"))
            hs = head.get("seq")
        except (OSError, ValueError, AttributeError):
            head, hs = None, None
        if head is None:
            if hashes:
                raise RefusedError("链有内容但读不到 head.json，没有动文件。", "chain")
        elif not isinstance(hs, int) or isinstance(hs, bool) or hs > len(hashes) or (hs >= 1 and hashes[hs - 1] != head.get("hash")):
            raise RefusedError("链头超前或与链对不上。这不是尾部半行的问题，没有动文件。", "chain")
        mode, sha = ("newline" if whole else "moved"), hashlib.sha256(tail).hexdigest()
        if pending:
            it = pending[0]
            if (it.get("mode"), it.get("offset"), it.get("bytes"), it.get("sha256")) != (mode, cut, len(tail), sha):
                if not _finished_then_appended(data[:cut], it, td):
                    raise RefusedError("登记里有一次没做完的恢复，与现在的链对不上，没有动文件。", "chain")
                _finish(td, it, clock)                            # 上一次其实做完了：先补登记，再按新的一次处理现在的半行（事后改动 20.2 第 2 条）
                pending = []
        if not pending:
            now = clock()
            it = {"phase": "intent", "at": iso(now), "mode": mode, "offset": cut, "bytes": len(tail), "sha256": sha, "lines_before": n_before,
                  "file": None if whole else f"{now.astimezone(UTC).strftime('%Y%m%dT%H%M%SZ')}-{cut}.bin"}
            new_dir = not td.exists()
            td.mkdir(exist_ok=True)
            _log_append(td, it)                                   # 先登记，再动文件
            _fsync_dir(td)                                        # 登记落盘之后才动文件（W20 第 3 条）
            if new_dir:
                _fsync_dir(td.parent)
        _crash("after_intent")
        if not whole:
            dst = td / it["file"]
            if dst.exists() or dst.is_symlink():
                if dst.is_symlink() or not _same_bytes(dst, sha, len(tail)):
                    raise RefusedError("要用的文件名已经被占，内容不同。不覆盖，没有截链文件。", "chain")
            else:
                _write_once(td, it["file"], tail, sha)
                _fsync_dir(td)                                    # 隔离出去的文件落盘之后才截链（W20 第 3 条）
            _crash("after_bin")
        os.chmod(chain.path, 0o644)
        try:
            if whole:
                fd = os.open(chain.path, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW)
                try:
                    os.write(fd, b"\n")
                    os.fsync(fd)
                finally:
                    os.close(fd)
            else:
                fd = os.open(chain.path, os.O_WRONLY | os.O_NOFOLLOW)
                try:
                    os.ftruncate(fd, cut)
                    os.fsync(fd)
                finally:
                    os.close(fd)
        finally:
            os.chmod(chain.path, 0o444)
        _crash("after_chain")
        return _finish(td, it, clock)


def _same_bytes(p: Path, sha: str, n: int) -> bool:
    try:
        b = p.read_bytes()
    except OSError:
        return False
    return len(b) == n and hashlib.sha256(b).hexdigest() == sha


def _finish(td: Path, it: dict, clock: Callable[[], datetime]) -> dict:
    done = {k: it[k] for k in ("mode", "offset", "bytes", "sha256", "lines_before", "file")} | {"phase": "done", "intent_at": it["at"], "at": iso(clock())}
    _log_append(td, done)
    return done


def _batch_rows(rows: list[dict], idem: str) -> list[dict]:
    single, prefix = f"act:{idem}", f"act:{idem}:"
    return [r for r in rows if r.get("kind") == "user_action" and (r.get("key") == single or str(r.get("key", "")).startswith(prefix))]


def _resolve_without_ref(main_rows: list[dict], view_rows: list[dict], item_id) -> dict:
    """命令行的路：只要求条目在账本里（与原来的 act 相同）。"""
    if not isinstance(item_id, str) or CARD_RE.match(item_id):
        raise RefusedError("账本里没有这条决策", "version")
    m = PV_RE.match(item_id)
    if m:
        ev = _view_by_ref(view_rows, m.group(1))
        if ev is None:
            raise RefusedError("页面旁路链里没有这个编号", "version")
        return {"decision_date": ev["decision_date"], "items": [{"item_id": item_id}], "card": None, "section": None, "page": ev.get("page")}
    for r in main_rows:
        if r.get("kind") == "freeze" and r.get("status") == "ok":
            hit = [it for it in r.get("items") or [] if it.get("item_id") == item_id]
            if hit:
                return {"decision_date": r["decision_date"], "items": hit, "card": None, "section": r["section"], **_times(r)}
    raise RefusedError("账本里没有这条决策", "version")


# ---------------------------------------------------------------------------- 校验（W5、W14.3、W15.2、W15.3、W15.5）
def verify_user(root: Path, uid: str, cal: Calendar | None, *, main_rows: list[dict], view_rows: list[dict]) -> dict:
    """一条用户链的全部检查。先是链自身的（哈希、序号、时间、唯一键、late、隐私闸，以及 W5 第 1 条），再是跨链的。"""
    chain = user_chain(root, uid)
    items: dict = {}
    for r in main_rows:
        if r.get("kind") == "freeze":
            for it in r.get("items") or []:
                items[it["item_id"]] = it
    views = {str(r["digest"])[:16] for r in view_rows if r.get("kind") == "view"}
    res = chain.verify(cal, ext_items=set(items), ext_views=views)
    if res["errors"] and res["n"] == 0:
        return res
    errors = list(res["errors"])
    rows = chain.read()
    by_seq = {r.get("seq"): r for r in rows}
    batches: dict = {}
    for i, r in enumerate(rows, 1):
        where = f"第 {i} 行"
        kind = r.get("kind")
        if kind not in USER_KINDS:
            errors.append(f"{where}：用户链里不该有 {kind} 事件")
            continue
        if kind == "void":
            continue                                          # 在下面按批一起查
        if kind == "seen":
            errors += [f"{where}：{e}" for e in _check_seen(r, main_rows, view_rows)]
            continue
        vr = r.get("view_ref")
        if vr is not None:                                    # W15.2
            try:
                if not isinstance(vr, dict) or set(vr) != {"ref_kind", "ref"}:
                    raise RefusedError("格式")
                t = resolve(main_rows, view_rows, r.get("item_id"), vr["ref_kind"], vr["ref"])
                if t["decision_date"] != r.get("decision_date"):
                    errors.append(f"{where}：动作的决策日与所见版本的不一致")
            except RefusedError:
                errors.append(f"{where}：动作的所见版本在账本里找不到，或条目不属于它")
        page = None
        if vr is not None and isinstance(vr, dict) and vr.get("ref_kind") == "view" and isinstance(vr.get("ref"), str):
            ev = _view_by_ref(view_rows, vr["ref"])
            page = ev.get("page") if ev is not None else None
        elif vr is None and isinstance(r.get("item_id"), str) and PV_RE.match(r["item_id"]):
            ev = _view_by_ref(view_rows, PV_RE.match(r["item_id"]).group(1))
            page = ev.get("page") if ev is not None else None
        bad = actual_problem(page, r.get("act_type"), r.get("derived"), r.get("did"), r)      # 事后改动 30.4：校验时按同一条规则复核
        if bad:
            errors.append(f"{where}：{bad}")
        ss = r.get("seen_seq")
        if ss is not None:                                    # W5 第 3 条，按 W13.2 放宽到卡片级
            s = by_seq.get(ss)
            it = items.get(r.get("item_id"))
            same_item = s is not None and (s.get("item_id") == r.get("item_id") or (it is not None and s.get("item_id") == card_of(it)))
            if s is None or s.get("kind") != "seen" or not isinstance(ss, int) or ss >= r.get("seq", 0) or vr is None or s.get("ref") != vr.get("ref") \
                    or not same_item:
                errors.append(f"{where}：seen_seq 没有指向本链里更早的、同一张卡同一版本的回执")
        b = r.get("batch")
        if b is not None:
            if not isinstance(b, dict) or set(b) != {"id", "n", "i"}:
                errors.append(f"{where}：batch 的格式不对")
            else:
                batches.setdefault(b["id"], []).append(r)
        elif not (r.get("key") is None or IDEM_RE.match(str(r["key"])[4:]) and str(r["key"]).startswith("act:")):
            errors.append(f"{where}：动作的唯一键写法不对")
    tlog = torn_log(root, uid)
    state = batch_state(rows)
    for bid, rs in batches.items():                           # W14.3；被作废的批按 W16.1 第 5 条放宽
        errors += [f"批 {str(bid)[:8]}…：{e}" for e in _check_batch(bid, rs, main_rows, voided=state[bid]["void"] is not None)]
    for bid, x in state.items():                              # W16.1：void 只能指向本链里一个不完整的批
        v = x["void"]
        if v is None:
            continue
        if not isinstance(bid, str) or v.get("key") != f"void:{bid}" or v.get("reason") != VOID_REASON:
            errors.append(f"第 {v.get('seq')} 行：作废事件的格式不对")
        elif not x["rows"]:
            errors.append(f"第 {v.get('seq')} 行：作废事件指向的批号在本链里没有动作")
        elif x["complete"]:
            errors.append(f"第 {v.get('seq')} 行：作废事件指向的是一个完整的批")
        elif any(r.get("seq", 0) > v.get("seq", 0) for r in x["rows"]):
            errors.append(f"第 {v.get('seq')} 行：作废之后这一批又写了动作")
    return res | {"ok": not errors, "errors": errors, "n_void": sum(x["void"] is not None for x in state.values()),
                  "n_tail_repairs": sum(e.get("phase") == "done" for e in tlog),      # W18.1 第 4 条、W19.1 第 5 条：只给次数，不拿它判对错
                  "n_tail_repairs_unfinished": len(open_repairs(tlog))}


def _check_seen(r: dict, main_rows: list[dict], view_rows: list[dict]) -> list[str]:
    try:
        t = resolve(main_rows, view_rows, r.get("item_id"), r.get("ref_kind"), r.get("ref"))
    except RefusedError:
        return ["回执指向的版本在账本里找不到，或卡片不属于它"]
    out = []
    if t["decision_date"] != r.get("decision_date"):
        out.append("回执的决策日与被指认的事件不一致")
    if r.get("key") != f"seen:{r.get('ref_kind')}:{r.get('ref')}:{r.get('item_id')}":
        out.append("回执的唯一键与内容不符")
    return out


def _check_batch(bid, rs: list[dict], main_rows: list[dict], *, voided: bool = False) -> list[str]:
    out = []
    n = rs[0]["batch"].get("n")
    if not isinstance(n, int) or isinstance(n, bool) or any(x["batch"].get("n") != n for x in rs):
        return ["同一批里的 n 不一致"]
    idx = [x["batch"].get("i") for x in rs]
    if voided:
        if len(set(map(repr, idx))) != len(idx) or any(not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < n for i in idx):
            out.append("被作废的批里序号重复或越界")
    elif sorted(idx, key=str) != sorted(range(n), key=str) or len(rs) != n:
        out.append(f"应有 {n} 条、序号从 0 到 {n - 1} 各一次，实际 {len(rs)} 条")
    seqs = sorted(x.get("seq", 0) for x in rs)
    if not voided and seqs != list(range(seqs[0], seqs[0] + len(rs))):
        out.append("这一批的 seq 不连续")
    for k in BATCH_SAME:
        if any(x.get(k) != rs[0].get(k) for x in rs):
            out.append(f"同一批里的 {k} 不一致")
    if any(x.get("key") != f"act:{bid}:{x['batch'].get('i'):03d}" for x in rs if isinstance(x["batch"].get("i"), int)):
        out.append("这一批的唯一键与批号、序号不符")
    vr = rs[0].get("view_ref") or {}
    ev = _freeze_by_ref(main_rows, vr.get("ref")) if isinstance(vr.get("ref"), str) and vr.get("ref_kind") == "freeze" else None
    if ev is None or ev.get("section") not in MERGED_CARD:
        out.append("这一批指认的冻结事件找不到，或那一段不是合并卡的段")
    else:
        want = [it["item_id"] for it in ev.get("items") or []]
        got = [x.get("item_id") for x in sorted(rs, key=lambda x: str(x["batch"].get("i")).zfill(6))]
        if voided:
            if not set(got) <= set(want) or n != len(want):
                out.append("被作废的批里有不属于被指认的冻结事件的条目")
        elif n != len(want) or sorted(got) != sorted(want):
            out.append("这一批的条目与被指认的冻结事件的条目不一致")
    return out


def verify_all(root: Path, cal: Calendar | None, *, main_rows: list[dict], view_rows: list[dict]) -> dict:
    return {uid: verify_user(root, uid, cal, main_rows=main_rows, view_rows=view_rows) for uid in list_uids(root)}


# ---------------------------------------------------------------------------- 读：合并（W1、W15.6）
def merged_actions(main_rows: list[dict], view_rows: list[dict], user_rows: list[dict]) -> dict:
    """item_id → 这个用户的动作，按时间。给 u01 用时传进主链和 views/ 链里 W 之前的动作；成员只传自己的链。"""
    tagged = [(r["recorded_at"], order, r) for order, rows in enumerate((main_rows, view_rows, live_rows(user_rows))) for r in rows
              if r.get("kind") == "user_action"]
    acts: dict = {}
    for _t, _o, r in sorted(tagged, key=lambda x: (x[0], x[1], x[2].get("seq", 0))):
        acts.setdefault(r["item_id"], []).append(r)
    return acts
