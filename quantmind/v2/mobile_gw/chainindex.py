"""主链的精简索引：增量读，不把整条链留在内存里（Judge B2 的 BL-5）.

网关的写接口要查三样：哪条冻结事件的哈希前缀是这个版本、它有哪些条目、链是不是自洽的。
以前每个请求把整条链读进来解析一遍，内存是链大小的七八倍，并发几个请求就是几份。现在：
- 逐行读、逐行复核哈希，每行只留几个要用的字段（冻结事件留条目编号，不留理由和证据）；
- 很长的行（上万个条目的冻结事件）不整行解析：哈希在原始字节上复核，条目编号用正则取（chain.py 的 line_hash_ok、skeleton）；
- 记住读到了哪个字节，下次只解析新增的尾部；每次先把读过的那一段重新算一遍哈希（只算哈希，不解析），原地篡改瞒不过去；
- 全程只有一把锁，同一时刻最多一个线程在读。
只读，不拿账本的锁。最后一行没写完（没有换行）就先不读它，下次再来。
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path

from quantmind.v2.decision_ledger.chain import (
    BIG_LINE,
    GENESIS,
    line_hash_ok,
    record_hash,
    skeleton,
)

FREEZE_KEEP = ("kind", "status", "hash", "seq", "decision_date", "section", "next_session", "result_visible_at", "shown_to_user")
ACTION_KEEP = ("kind", "seq", "hash", "item_id", "decision_date", "did", "recorded_at", "late", "fraction", "falsify", "note")   # 后三项：认领时要比（W18.4）
ITEM_KEEP = ("item_id", "decision_date", "section")     # 精简后的条目有这三项；后两项取自所在的事件


def lean(r: dict) -> dict:
    """一行事件只留网关用得着的字段。"""
    kind = r.get("kind")
    if kind == "freeze":
        out = {k: r.get(k) for k in FREEZE_KEEP}
        # 条目的决策日和段就是事件的，不从条目里取：大行走 skeleton 时条目只有编号
        out["items"] = [{"item_id": it.get("item_id"), "decision_date": r.get("decision_date"), "section": r.get("section")} for it in r.get("items") or []]
        return out
    if kind == "user_action":
        return {k: r.get(k) for k in ACTION_KEEP}
    if kind == "view":
        return {"kind": kind, "seq": r.get("seq"), "digest": r.get("digest"), "decision_date": r.get("decision_date")}
    return {"kind": kind, "seq": r.get("seq")}


class ChainIndex:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.path = self.root / "chain.jsonl"
        self.lock = threading.Lock()
        self._reset()

    def _reset(self) -> None:
        self.rows: list[dict] = []
        self.hashes: list[str] = []
        self.offset = 0
        self.prev = GENESIS
        self.ident: tuple | None = None
        self.error: str | None = None
        self.reads = 0                    # 解析过多少字节（测试用：证明第二次只解析了尾部）
        self.digest = hashlib.sha256()    # 已读部分的原始字节的哈希：每次刷新都拿它核对前缀有没有被原地改过

    def refresh(self) -> dict:
        """读到最新。返回 {exists, hash_ok, errors, rows}。rows 是精简后的事件，调用方不要改它。"""
        with self.lock:
            try:
                st = os.stat(self.path)
            except OSError:
                self._reset()
                return {"exists": False, "hash_ok": False, "errors": ["没有 chain.jsonl"], "rows": []}
            ident = (st.st_dev, st.st_ino)
            if self.error is not None or self.ident != ident or st.st_size < self.offset:      # 上次读坏了、文件被换掉或变短了：从头来
                self._reset()
                self.ident = ident
            # 每次都核对：文件的修改时间精度不够（同一个时钟节拍里改两次看不出来），不能拿它当“没变”的依据
            if self.offset and not self._prefix_intact():
                self._reset()                                        # 读过的那一段被改了（长度没变也算）：从头来
                self.ident = ident
            errors: list[str] = []
            for attempt in range(5):
                if self.error is None and st.st_size > self.offset:
                    self._read_tail()
                errors = [self.error] if self.error else self._check_head(st.st_size)
                if not errors or self.error:
                    break
                # 链头对不上：很可能是别的线程正好在追加（先写链、再换链头）。等一下再看一眼，文件长了就接着读
                time.sleep(0.02 * (attempt + 1))
                try:
                    st = os.stat(self.path)
                except OSError:
                    break
            return {"exists": True, "hash_ok": not errors, "errors": errors, "rows": self.rows}

    def _prefix_intact(self) -> bool:
        """把已经读过的那一段重新算一遍哈希（只算哈希，不解析，一次 1 MB）。追加不会改它；原地篡改会。"""
        h = hashlib.sha256()
        left = self.offset
        try:
            with open(self.path, "rb") as f:
                while left > 0:
                    b = f.read(min(left, 1 << 20))
                    if not b:
                        return False
                    h.update(b)
                    left -= len(b)
        except OSError:
            return False
        return h.digest() == self.digest.digest()

    def _read_tail(self) -> None:
        with open(self.path, "rb") as f:
            f.seek(self.offset)
            for line in f:                                           # 一次只有一行在内存里
                if not line.endswith(b"\n"):
                    break                                            # 正在写的半行：这次不读
                self.reads += len(line)
                if line.strip():
                    i = len(self.rows) + 1
                    body = line[:-1]
                    r = skeleton(body) if len(body) > BIG_LINE else None
                    if r is not None:                                # 很长的行：不整行解析，哈希在原始字节上复核
                        ok = line_hash_ok(self.prev, body) == r.get("hash")
                    else:
                        try:
                            r = json.loads(body)
                        except ValueError:
                            self.error = f"第 {i} 行不是合法 JSON"
                            return
                        ok = record_hash(r.get("prev_hash", ""), r) == r.get("hash")
                    if not ok or r.get("seq") != i or r.get("prev_hash") != self.prev:
                        self.error = f"第 {i} 行与哈希链对不上"
                        return
                    self.prev = r["hash"]
                    self.hashes.append(r["hash"])
                    self.rows.append(lean(r))
                self.offset += len(line)
                self.digest.update(line)

    def _check_head(self, size: int) -> list[str]:
        try:
            head = json.loads((self.root / "head.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ["链有内容但读不到 head.json"] if self.rows else []
        n, hs = len(self.rows), head.get("seq", 0)
        if hs > n and size == self.offset:                           # 还有半行没读时，链头超前不算错
            return ["head 超过链的长度：尾部被截断"]
        if 1 <= hs <= n and self.hashes[hs - 1] != head.get("hash"):
            return ["head 的 hash 与链对不上"]
        return []
