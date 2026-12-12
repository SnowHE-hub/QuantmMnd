"""页面旁路事件（预登记增补 V）：带账户的页面发出时，在本机记一条摘要.

只存 page、decision_date、digest 和时间，不存任何页面内容、金额、持仓明细、账户名或股票代码。
能证明的是“接口算好并准备发送过这个版本，这是第一次”，不是用户看到了，也不是版本里写了什么：要说内容，手里得有当时保存的原始响应。
事件里没有账户。同一持仓在列表页和单只页的编号不同，因为页面不同。

摘要是 HMAC-SHA256，不是裸 sha256：只带本金头时页面 = 公开计划 + 本金，枚举本金重建页面就能命中裸摘要（Fable 验收：35 次猜测反推出本金）。
盐在 views/.salt（随机 32 字节、0600），不进链、不进备份、不进上传清单。盐丢了，旧事件就验证不了了。

- 默认关闭：只有运行 API 的进程设了 QM_DECISION_VIEW_LOG=1 才写事件、才给响应加字段。没有部署就没有事件。
- 旁路不能影响页面：stamp 吞掉一切异常，只记异常类型。
- 写到独立的链 decision_ledger/views/：接口请求不和冻结抢锁，也不用读主链。拿不到锁就退避重试，最多 3 次、总等待
  不超过 200 ms，还拿不到就跳过这次。所以 recorded_at 是第一次成功写入的时刻，失败或跳过只会让它更晚。
- 行编号的原料是盐和整页原文，不能由摘要派生：摘要在账本里，枚举代码和动作就能反推持仓。
"""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import logging
import os
import random
import re
import secrets
import threading
import time
from collections import Counter
from pathlib import Path

from quantmind.v2.decision_ledger.chain import Chain, ChainBusyError, DuplicateKeyError
from quantmind.v2.decision_ledger.freeze import OUT
from quantmind.v2.decision_ledger.timing import Calendar, parse_ts

log = logging.getLogger(__name__)
PAGES = ("premarket", "diagnosis", "diagnosis_ticker", "postmarket")
BATCH_PAGES = ("diagnosis_ratio", "holdings_actions")   # 增补 W13.1：批处理按字段白名单算出的比例版；事后改动 30.1：持仓行为（C13）
STRIP = frozenset({"view", "decision_item_id"})
ITEM_RE = re.compile(r"^pv:([0-9a-f]{16}):[0-9a-f]{16}$")
PERSONAL = str(Path.home() / ".local/share/quantmind")
SALT_LEN = 32
RETRY_TRIES = 3
RETRY_BUDGET = 0.2                          # 秒：页面最多多等这么久
_sleep, _clock = time.sleep, time.monotonic   # 测试替换
# 同一进程里的请求线程先在这里排队（预登记 V13）：排队时阻塞、不抢 GIL，持文件锁的线程才能很快做完
_INPROC = threading.Lock()
NOT_SCORED = "个人页面的动作能记，不能打分：账本里没有代码，不进 P1、P2"


def enabled() -> bool:
    return os.environ.get("QM_DECISION_VIEW_LOG") == "1"


def ledger_dir() -> Path:
    d = Path(os.environ.get("QM_DECISION_LEDGER_DIR") or OUT / "v2/decision_ledger").resolve()
    if str(d).startswith(PERSONAL):
        raise ValueError("决策账本不能放在个人目录下")
    return d


def view_chain(root: Path | None = None) -> Chain:
    return Chain((root or ledger_dir()) / "views")


def salt_path(root: Path | None = None) -> Path:
    return (root or ledger_dir()) / "views" / ".salt"


def _create_salt(p: Path) -> None:
    """先写临时文件再 link：两个请求同时首次写入时只有一个生效，读到的永远是完整的 32 字节。"""
    p.parent.mkdir(parents=True, exist_ok=True)
    ignore = p.parent / ".gitignore"
    if not ignore.exists() or ignore.read_text(encoding="utf-8") != "*\n":   # 主检出没有忽略 data/line_a_v2/，git add -A 不能把盐带上
        ignore.write_text("*\n", encoding="utf-8")                          # 链先建时写的是只忽略索引的窄规则，这里改成忽略全部
    tmp = p.with_name(f".salt.{os.getpid()}.{secrets.token_hex(4)}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(secrets.token_bytes(SALT_LEN))
            f.flush()
            os.fsync(f.fileno())
        with contextlib.suppress(FileExistsError):
            os.link(tmp, p)
    finally:
        tmp.unlink()


def salt_status(root: Path | None = None) -> dict:
    """给状态和健康检查：存在、权限、长度。只看文件属性，不读内容。"""
    try:
        st = salt_path(root).stat()
    except FileNotFoundError:
        return {"exists": False, "mode": None, "mode_ok": None, "length_ok": None}
    return {"exists": True, "mode": oct(st.st_mode & 0o777)[2:].zfill(4), "mode_ok": not st.st_mode & 0o077, "length_ok": st.st_size == SALT_LEN}


def load_salt(root: Path | None = None, *, create: bool = False) -> bytes:
    """只有 stamp 传 create=True。view-check 不能新建：新盐会让旧事件悄悄变成查不到。

    只查存在、权限和长度，不查内容：有本机写权限的人可以换上弱盐（比如全零），之后的摘要就能被枚举。
    """
    p = salt_path(root)
    if create and not p.exists():
        _create_salt(p)
    if p.stat().st_mode & 0o077:
        raise PermissionError("盐文件权限过宽，要 0600")
    data = p.read_bytes()
    if len(data) != SALT_LEN:
        raise ValueError("盐文件长度不对")
    return data


def _strip(x):
    if isinstance(x, dict):
        return {k: _strip(v) for k, v in x.items() if k not in STRIP}
    if isinstance(x, list):
        return [_strip(v) for v in x]
    return x


def page_bytes(payload) -> bytes:
    """规范化的页面原文。payload 要是 JSON 能表示的；去掉本模块加的字段，所以保存下来的响应能复算。"""
    return json.dumps(_strip(payload), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def page_digest(salt: bytes, body: bytes) -> str:
    return hmac.new(salt, body, hashlib.sha256).hexdigest()


def row_id(salt: bytes, digest: str, body: bytes, ticker: str, action: str) -> str:
    """原料里有盐和整页原文。账本里只有摘要，拿它枚举不出行编号。"""
    h = hmac.new(salt, b"row\0" + body + b"\0" + ticker.encode("utf-8") + b"\0" + action.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"pv:{digest[:16]}:{h[:16]}"


def append_with_retry(chain: Chain, event: dict) -> dict:
    """先在进程内排队，再试文件锁：LOCK_NB 加退避，最多 RETRY_TRIES 次。两段共用 RETRY_BUDGET，用完就抛 ChainBusyError。"""
    t0 = _clock()
    if not _INPROC.acquire(timeout=RETRY_BUDGET):
        raise ChainBusyError("本进程排队超时")
    try:
        for i in range(RETRY_TRIES):
            try:
                return chain.append(event, block=False)
            except ChainBusyError:
                left = RETRY_BUDGET - (_clock() - t0)
                if i == RETRY_TRIES - 1 or left <= 0:
                    raise
                _sleep(min(left, random.uniform(0.01, 0.06) * (i + 1)))     # 抖动：跨进程时不要同步重撞
        raise AssertionError("unreachable")
    finally:
        _INPROC.release()


def stamp(page: str, decision_date: str, payload: dict, rows=()) -> dict:
    """页面已经算好：写旁路事件，给持仓行加编号。开关没开或任何一步失败，都原样返回页面。"""
    if not enabled():
        return payload
    try:
        from fastapi.encoders import jsonable_encoder
        salt = load_salt(create=True)
        body = page_bytes(jsonable_encoder(payload))
        digest = page_digest(salt, body)
        ids = [row_id(salt, digest, body, r["ticker"], r["action"]) for r in rows]
        with contextlib.suppress(DuplicateKeyError):         # 同一版本只记第一次
            append_with_retry(view_chain(), {"kind": "view", "key": f"view:{page}:{decision_date}:{digest}", "page": page,
                                             "decision_date": decision_date, "digest": digest})    # 重试用完抛 ChainBusyError，下面吞掉
        for r, i in zip(rows, ids, strict=True):
            r["decision_item_id"] = i
        return payload | {"view": {"digest": digest, "page": page, "decision_date": decision_date}}
    except Exception as e:  # noqa: BLE001  旁路不能影响页面；只记类型，异常消息可能带内容
        log.warning("decision view event skipped: %s", type(e).__name__)
        return payload


def find_item(rows: list[dict], item_id: str) -> dict | None:
    """pv: 编号对应的 view 事件。只能校验摘要前缀：账本没有原文，校验不了行编号。"""
    m = ITEM_RE.match(item_id)
    if not m:
        return None
    return next((r for r in rows if r["kind"] == "view" and r["digest"].startswith(m.group(1))), None)


def check_page(rows: list[dict], payload) -> dict:
    """原始响应复算摘要，查链。要本机的盐；缺盐抛异常，绝不新建。

    payload 要解析自原始响应文本。JS 转存的 JSON 对不上：JSON.stringify 会把 1.0 写成 1。
    """
    digest = page_digest(load_salt(), page_bytes(payload))
    return {"digest": digest, "matches": [{k: r[k] for k in ("page", "decision_date", "recorded_at", "seq")} for r in rows
                                          if r["kind"] == "view" and r["digest"] == digest]}


def summary(rows: list[dict], cal: Calendar) -> dict:
    views = [r for r in rows if r["kind"] == "view"]
    acts = [r for r in rows if r["kind"] == "user_action"]
    api = [r for r in views if r["page"] not in BATCH_PAGES]       # 批处理事件没有请求，“结果可见前、后”说明不了用户什么时候看到：只给条数
    before = sum(parse_ts(r["recorded_at"]) < cal.result_visible_at(r["decision_date"]) for r in api)
    return {"n_views": len(views), "by_page": dict(Counter(r["page"] for r in views)), "before_result_visible": before,
            "after_result_visible": len(api) - before, "batch_views": len(views) - len(api), "personal_actions": dict(Counter(r["did"] for r in acts)),
            "personal_actions_late": sum(bool(r["late"]) for r in acts), "note": NOT_SCORED if acts else None,
            "deployed_note": None if views else "没有事件：没部署，或没打开过带账户的页面。这时账本答不了用户看到什么"}
