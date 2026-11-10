"""按用户的动作链（预登记增补 W、W13、W14、W15）.

每个用户一条链 decision_ledger/users/<uid>/，只放两种事件：seen（“显示”回执）和 user_action。
事件里不写 uid：是谁只由目录名决定。成员没有盐，没有 view 事件。
默认不启用：只有设了 QM_DECISION_USER_CHAIN=1（W15.1）才往这里写；没有设时账本的写入路径与以前完全相同。
这个模块只用标准库，不导入持仓库，不打开个人目录。

没有在这里实现的（W15.7）：W6 的二乘二表和信心校准、W7 的本机个人映射、W13.1 的 diagnosis_ratio 批处理事件。
"""
from __future__ import annotations

import os
import re
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from quantmind.v2.decision_ledger.chain import Chain, DuplicateKeyError
from quantmind.v2.decision_ledger.privacy import assert_user_text
from quantmind.v2.decision_ledger.timing import Calendar, close_of, iso, utcnow

USER_KINDS = ("seen", "user_action")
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
              "act_deadline")                                 # W15.3
MAX_BATCH = 999                                               # 键里的序号是三位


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
        return {"decision_date": ev["decision_date"], "items": [{"item_id": item_id}], "card": None, "section": None}
    ev = _freeze_by_ref(main_rows, ref)
    if ev is None:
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
        return {"decision_date": ev["decision_date"], "items": items, "card": item_id, "section": ev["section"]}
    hit = [it for it in ev.get("items") or [] if it.get("item_id") == item_id]
    if not hit:
        raise RefusedError("账本里没有这张卡的这个版本。先同步，再记录。", "version")
    return {"decision_date": ev["decision_date"], "items": hit, "card": None, "section": ev["section"]}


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


def write_action(root: Path, uid: str, cal: Calendar, *, idem, item_id, view_ref, did, fraction=None, falsify=None, falsify_code=None,
                 confidence=None, note=None, client, main_rows: list[dict], view_rows: list[dict],
                 clock: Callable[[], datetime] = utcnow) -> tuple[list[dict], bool]:
    """写一条动作，或把合并卡展开成一批。返回 (写下的事件, 是不是重放)。

    view_ref 为 None 只给命令行用（W10）：没有所见版本，没有回执，不能对合并卡操作。
    同一个幂等编号重放：返回第一次写下的事件，不写第二次（W4）。
    """
    if not isinstance(idem, str) or not IDEM_RE.match(idem):
        raise RefusedError("幂等编号要是 32 位小写十六进制", "format")
    if did not in DID:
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
    d = t["decision_date"]
    deadline = iso(close_of(cal.next_session(d)))
    _prepare(root)
    chain = user_chain(root, uid, clock)
    rows = chain.read()
    old = _batch_rows(rows, idem)
    if old:
        return old, True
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
        events.append(ev)
    try:
        return chain.append_many(events), False               # 同一把锁内：要么全写，要么一条不写
    except DuplicateKeyError:
        return _batch_rows(chain.read(), idem), True          # 并发的同一个编号：另一个请求先写完了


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
        return {"decision_date": ev["decision_date"], "items": [{"item_id": item_id}], "card": None, "section": None}
    for r in main_rows:
        if r.get("kind") == "freeze" and r.get("status") == "ok":
            hit = [it for it in r.get("items") or [] if it.get("item_id") == item_id]
            if hit:
                return {"decision_date": r["decision_date"], "items": hit, "card": None, "section": r["section"]}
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
    for bid, rs in batches.items():                           # W14.3
        errors += [f"批 {str(bid)[:8]}…：{e}" for e in _check_batch(bid, rs, main_rows)]
    return res | {"ok": not errors, "errors": errors}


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


def _check_batch(bid, rs: list[dict], main_rows: list[dict]) -> list[str]:
    out = []
    n = rs[0]["batch"].get("n")
    if not isinstance(n, int) or isinstance(n, bool) or any(x["batch"].get("n") != n for x in rs):
        return ["同一批里的 n 不一致"]
    if sorted((x["batch"].get("i") for x in rs), key=str) != sorted(range(n), key=str) or len(rs) != n:
        out.append(f"应有 {n} 条、序号从 0 到 {n - 1} 各一次，实际 {len(rs)} 条")
    seqs = sorted(x.get("seq", 0) for x in rs)
    if seqs != list(range(seqs[0], seqs[0] + len(rs))):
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
        if n != len(want) or sorted(got) != sorted(want):
            out.append("这一批的条目与被指认的冻结事件的条目不一致")
    return out


def verify_all(root: Path, cal: Calendar | None, *, main_rows: list[dict], view_rows: list[dict]) -> dict:
    return {uid: verify_user(root, uid, cal, main_rows=main_rows, view_rows=view_rows) for uid in list_uids(root)}


# ---------------------------------------------------------------------------- 读：合并（W1、W15.6）
def merged_actions(main_rows: list[dict], view_rows: list[dict], user_rows: list[dict]) -> dict:
    """item_id → 这个用户的动作，按时间。给 u01 用时传进主链和 views/ 链里 W 之前的动作；成员只传自己的链。"""
    tagged = [(r["recorded_at"], order, r) for order, rows in enumerate((main_rows, view_rows, user_rows)) for r in rows if r.get("kind") == "user_action"]
    acts: dict = {}
    for _t, _o, r in sorted(tagged, key=lambda x: (x[0], x[1], x[2].get("seq", 0))):
        acts.setdefault(r["item_id"], []).append(r)
    return acts
