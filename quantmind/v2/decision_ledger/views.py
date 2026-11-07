"""页面旁路事件（预登记增补 V）：带账户的页面发出时，在本机记一条摘要.

只存 page、decision_date、sha256 和时间，不存任何页面内容、金额、持仓明细、账户名或股票代码。
能证明的是“接口在某时刻发出过这个版本”，不是用户看到了，也不是版本里写了什么：要说内容，手里得有当时保存的页面。

- 默认关闭：只有运行 API 的进程设了 QM_DECISION_VIEW_LOG=1 才写事件、才给响应加字段。没有部署就没有事件。
- 旁路不能影响页面：stamp 吞掉一切异常，只记异常类型。
- 写到独立的链 decision_ledger/views/：接口请求不和冻结抢锁，也不用读主链。
- 行编号用整页原文做原料，不能由摘要派生：摘要在账本里，枚举代码和动作就能反推持仓。
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
from collections import Counter
from pathlib import Path

from quantmind.v2.decision_ledger.chain import Chain, DuplicateKeyError
from quantmind.v2.decision_ledger.freeze import OUT
from quantmind.v2.decision_ledger.timing import Calendar, parse_ts

log = logging.getLogger(__name__)
PAGES = ("premarket", "diagnosis", "diagnosis_ticker", "postmarket")
STRIP = frozenset({"view", "decision_item_id"})
ITEM_RE = re.compile(r"^pv:([0-9a-f]{16}):[0-9a-f]{16}$")
PERSONAL = str(Path.home() / ".local/share/quantmind")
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


def _strip(x):
    if isinstance(x, dict):
        return {k: _strip(v) for k, v in x.items() if k not in STRIP}
    if isinstance(x, list):
        return [_strip(v) for v in x]
    return x


def page_bytes(payload) -> bytes:
    """规范化的页面原文。payload 要是 JSON 能表示的；去掉本模块加的字段，所以保存下来的响应能复算。"""
    return json.dumps(_strip(payload), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def row_id(sha: str, body: bytes, ticker: str, action: str) -> str:
    """原料里有整页原文。账本里只有摘要，拿它枚举不出行编号。"""
    h = hashlib.sha256(b"row\0" + body + b"\0" + ticker.encode("utf-8") + b"\0" + action.encode("utf-8")).hexdigest()
    return f"pv:{sha[:16]}:{h[:16]}"


def stamp(page: str, decision_date: str, payload: dict, rows=()) -> dict:
    """页面已经算好：写旁路事件，给持仓行加编号。开关没开或任何一步失败，都原样返回页面。"""
    if not enabled():
        return payload
    try:
        from fastapi.encoders import jsonable_encoder
        body = page_bytes(jsonable_encoder(payload))
        sha = hashlib.sha256(body).hexdigest()
        ids = [row_id(sha, body, r["ticker"], r["action"]) for r in rows]
        with contextlib.suppress(DuplicateKeyError):         # 同一版本只记第一次
            view_chain().append({"kind": "view", "key": f"view:{page}:{decision_date}:{sha}", "page": page, "decision_date": decision_date, "sha256": sha})
        for r, i in zip(rows, ids, strict=True):
            r["decision_item_id"] = i
        return payload | {"view": {"sha256": sha, "page": page, "decision_date": decision_date}}
    except Exception as e:  # noqa: BLE001  旁路不能影响页面；只记类型，异常消息可能带内容
        log.warning("decision view event skipped: %s", type(e).__name__)
        return payload


def find_item(rows: list[dict], item_id: str) -> dict | None:
    """pv: 编号对应的 view 事件。只能校验摘要前缀：账本没有原文，校验不了行编号。"""
    m = ITEM_RE.match(item_id)
    if not m:
        return None
    return next((r for r in rows if r["kind"] == "view" and r["sha256"].startswith(m.group(1))), None)


def check_page(rows: list[dict], payload) -> dict:
    """保存下来的响应复算摘要，查链。"""
    sha = hashlib.sha256(page_bytes(payload)).hexdigest()
    return {"sha256": sha, "matches": [{k: r[k] for k in ("page", "decision_date", "recorded_at", "seq")} for r in rows
                                       if r["kind"] == "view" and r["sha256"] == sha]}


def summary(rows: list[dict], cal: Calendar) -> dict:
    views = [r for r in rows if r["kind"] == "view"]
    acts = [r for r in rows if r["kind"] == "user_action"]
    before = sum(parse_ts(r["recorded_at"]) < cal.result_visible_at(r["decision_date"]) for r in views)
    return {"n_views": len(views), "by_page": dict(Counter(r["page"] for r in views)), "before_result_visible": before,
            "after_result_visible": len(views) - before, "personal_actions": dict(Counter(r["did"] for r in acts)),
            "personal_actions_late": sum(bool(r["late"]) for r in acts), "note": NOT_SCORED if acts else None,
            "deployed_note": None if views else "没有事件：没部署，或没打开过带账户的页面。这时账本答不了用户看到什么"}
