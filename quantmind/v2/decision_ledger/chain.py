"""只追加的哈希链.

每行一条事件，hash = sha256(prev_hash + 规范化 JSON(除 hash 外的全部字段))。
recorded_at、frozen_at、backfilled、reconstructed、late 都在这里、在锁内用系统时钟定下，调用方传不进来。
唯一键 key：同一个 key 只能写一次（freeze:D:段、score:D:段:h、drift:...）。

独占锁里只读链尾一行、查一个键（index/ 下一个键一个小文件），持锁时间不随链长增长（预登记 V12）。
索引只是缓存：链尾的 seq、hash 和 index.json 对不上就整个重建；键文件说“已存在”要回链上核对那一行。
verify 不看索引，自己读整条链查重复键。
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from quantmind.v2.decision_ledger.privacy import assert_clean
from quantmind.v2.decision_ledger.timing import Calendar, close_of, iso, parse_ts, utcnow

GENESIS = "0" * 64
SCHEMA = 1
KINDS = ("freeze", "drift", "user_action", "score", "view")
PROTECTED = ("seq", "prev_hash", "hash", "recorded_at", "frozen_at", "backfilled", "reconstructed", "late", "schema")


class ChainError(RuntimeError):
    pass


class DuplicateKeyError(ChainError):
    pass


class ChainBusyError(ChainError):
    """block=False 时拿不到锁。"""


def canonical(rec: dict) -> str:
    return json.dumps(rec, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def record_hash(prev: str, rec: dict) -> str:
    body = {k: v for k, v in rec.items() if k != "hash"}
    return hashlib.sha256((prev + canonical(body)).encode("utf-8")).hexdigest()


class Chain:
    def __init__(self, root: Path, clock: Callable[[], datetime] = utcnow):
        self.root = Path(root)
        self.path = self.root / "chain.jsonl"
        self.head_path = self.root / "head.json"
        self.lock_path = self.root / ".lock"
        self.clock = clock

    def read(self) -> list[dict]:
        """给锁外的调用方：持共享锁读，不会读到写了一半的行。"""
        if not self.root.exists():
            return []
        with open(self.lock_path, "a+", encoding="utf-8") as lk:
            fcntl.flock(lk, fcntl.LOCK_SH)
            return self._read()

    def _read(self) -> list[dict]:
        """调用方已经持锁。"""
        if not self.path.exists():
            return []
        return [json.loads(x) for x in self.path.read_text(encoding="utf-8").splitlines() if x.strip()]

    # ------------------------------------------------------------------ 索引（调用方已持独占锁）
    @property
    def index_dir(self) -> Path:
        return self.root / "index"

    @property
    def index_meta(self) -> Path:
        return self.root / "index.json"

    def _tail(self) -> dict | None:
        """链尾一行。从文件末尾往回读到上一个换行，代价只和最后一行的长度有关。"""
        if not self.path.exists():
            return None
        with open(self.path, "rb") as f:
            f.seek(0, os.SEEK_END)
            pos = f.tell()
            buf = b""
            while pos > 0:
                step = min(65536, pos)
                pos -= step
                f.seek(pos)
                buf = f.read(step) + buf
                body = buf.rstrip(b"\n")
                i = body.rfind(b"\n")
                if i >= 0:
                    return json.loads(body[i + 1:])
            body = buf.rstrip(b"\n")
            return json.loads(body) if body else None

    def _key_path(self, key: str) -> Path:
        h = hashlib.sha256(key.encode("utf-8")).hexdigest()
        return self.index_dir / h[:2] / h

    def _load_meta(self) -> dict | None:
        try:
            m = json.loads(self.index_meta.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return None
        return m if isinstance(m, dict) else None

    def _index_ok(self, tail: dict | None, m: dict | None) -> bool:
        """索引可信：index.json 和链尾对得上、有键数、index/ 是目录、有键时目录不空（预登记 V14）。

        不精确数键文件：那要列整个目录，持锁时间会随键数增长。删掉部分键文件查不出，由 verify 报重复键。
        """
        if m is None or not isinstance(m.get("n_keys"), int) or isinstance(m.get("n_keys"), bool) or m["n_keys"] < 0:
            return False
        if not self.index_dir.is_dir():
            return False
        if m["n_keys"] > 0:
            with os.scandir(self.index_dir) as it:
                if next(it, None) is None:
                    return False
        if tail is None:
            return m.get("seq") == 0
        return m.get("seq") == tail["seq"] and m.get("hash") == tail["hash"]

    def _write_meta(self, seq: int, h: str | None, n_keys: int) -> None:
        tmp = self.index_meta.with_suffix(".tmp")
        tmp.write_text(json.dumps({"seq": seq, "hash": h, "n_keys": n_keys}), encoding="utf-8")
        os.replace(tmp, self.index_meta)

    def _ensure_gitignore(self) -> None:
        """索引是缓存，随时能从链上重建，不进 git：主检出没有忽略 data/line_a_v2/，git add -A 会带上两万个键文件。
        只忽略索引相关的文件；已有 .gitignore（比如 views/ 里忽略全部的那个）不动。chain.jsonl 进不进 git 由用户定。"""
        p = self.root / ".gitignore"
        if not p.exists():
            p.write_text("# 决策账本的键索引是缓存，可以从 chain.jsonl 重建，不进 git\nindex/\nindex.json\nindex.json.tmp\nindex.rebuild.*\nindex.old.*\n",
                         encoding="utf-8")

    def _write_key(self, key: str, seq: int, offset: int) -> None:
        p = self._key_path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"{seq} {offset}", encoding="utf-8")

    def _rebuild_index(self) -> None:
        """从链上整个重建。只在索引对不上时走这里（崩溃、丢失、被改），代价随链长增长。"""
        self._ensure_gitignore()
        tmp = self.root / f"index.rebuild.{os.getpid()}"
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir()
        last = None
        keys: set[str] = set()
        if self.path.exists():
            data = self.path.read_bytes()
            off = 0
            for line in data.splitlines(keepends=True):
                if line.strip():
                    r = json.loads(line)
                    last = r
                    k = r.get("key")
                    if k is not None:
                        keys.add(k)
                        h = hashlib.sha256(k.encode("utf-8")).hexdigest()
                        p = tmp / h[:2] / h
                        p.parent.mkdir(exist_ok=True)              # 链上有重复键（只能是篡改）时留最后一条，查重结果一样，verify 会报
                        p.write_text(f"{r['seq']} {off}", encoding="utf-8")
                off += len(line)
        old = self.root / f"index.old.{os.getpid()}"
        if self.index_dir.exists() or self.index_dir.is_symlink():
            os.replace(self.index_dir, old)
        os.replace(tmp, self.index_dir)
        if old.is_dir() and not old.is_symlink():
            shutil.rmtree(old, ignore_errors=True)
        else:
            old.unlink(missing_ok=True)
        self._write_meta(last["seq"] if last else 0, last["hash"] if last else None, len(keys))

    def _key_status(self, key: str) -> bool | None:
        """True 链上有；False 没有；None 键文件和链对不上（索引坏了）。"""
        p = self._key_path(key)
        try:
            seq, off = p.read_text(encoding="utf-8").split()
        except FileNotFoundError:
            return False
        except ValueError:
            return None
        try:                                                     # 链文件打不开、偏移越界、那一行坏了，都算索引坏了
            with open(self.path, "rb") as f:
                f.seek(int(off))
                r = json.loads(f.readline())
        except (OSError, ValueError):
            return None
        return True if r.get("key") == key and r.get("seq") == int(seq) else None

    def append(self, event: dict, *, block: bool = True) -> dict:
        """写一条事件，返回完整记录。调用方不能指定受保护字段。

        block=False 给接口请求用：拿不到锁就抛 ChainBusyError，不让页面等锁。
        """
        bad = [k for k in PROTECTED if k in event]
        if bad:
            raise ChainError(f"调用方不能指定：{bad}")
        if event.get("kind") not in KINDS:
            raise ChainError(f"未知事件类型：{event.get('kind')}")
        assert_clean(event)
        self.root.mkdir(parents=True, exist_ok=True)
        with open(self.lock_path, "a+", encoding="utf-8") as lk:
            try:
                fcntl.flock(lk, fcntl.LOCK_EX if block else fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as e:
                raise ChainBusyError(str(self.root.name)) from e
            tail = self._tail()
            meta = self._load_meta()
            if not self._index_ok(tail, meta):
                self._rebuild_index()
                meta = self._load_meta()
            key = event.get("key")
            if key is not None:
                st = self._key_status(key)
                if st is None:                                   # 键文件指向的那一行对不上：重建后再查
                    self._rebuild_index()
                    meta = self._load_meta()
                    st = self._key_status(key)
                    if st is None:
                        raise ChainError(f"重建索引后键仍对不上：{key}")
                if st:
                    raise DuplicateKeyError(key)
            now = self.clock()
            if tail and now < parse_ts(tail["recorded_at"]):
                raise ChainError(f"系统时钟倒退：现在 {iso(now)}，上一条 {tail['recorded_at']}")
            rec = {"schema": SCHEMA, **event, "seq": tail["seq"] + 1 if tail else 1, "recorded_at": iso(now),
                   "prev_hash": tail["hash"] if tail else GENESIS}
            if event["kind"] == "freeze":
                rec["frozen_at"] = rec["recorded_at"]
                rec["backfilled"] = now >= parse_ts(rec["result_visible_at"])
                rec["reconstructed"] = bool(rec["backfilled"] and rec.get("computed_at_freeze"))
            elif event["kind"] == "user_action":
                rec["late"] = now >= parse_ts(rec["act_deadline"])
            rec["hash"] = record_hash(rec["prev_hash"], rec)
            if self.path.exists():
                os.chmod(self.path, 0o644)
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
            try:
                offset = os.fstat(fd).st_size                     # 持独占锁，没人同时追加
                os.write(fd, (canonical(rec) + "\n").encode("utf-8"))
                os.fsync(fd)
            finally:
                os.close(fd)
            os.chmod(self.path, 0o444)
            # 顺序：链 → 键文件 → index.json → head.json。任何一步之前崩溃，下次 index.json 和链尾对不上，整个重建
            if key is not None:
                self._write_key(key, rec["seq"], offset)
            self._write_meta(rec["seq"], rec["hash"], meta["n_keys"] + (key is not None))
            tmp = self.head_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"seq": rec["seq"], "hash": rec["hash"], "recorded_at": rec["recorded_at"]}), encoding="utf-8")
            os.replace(tmp, self.head_path)
            return rec

    def verify(self, cal: Calendar | None = None) -> dict:
        """逐行复核。cal 给出时再按日历重算 result_visible_at、backfilled、用户动作的截止。持共享锁，不和写入交错。"""
        if not self.root.exists():
            return self._verify(cal)
        with open(self.lock_path, "a+", encoding="utf-8") as lk:
            fcntl.flock(lk, fcntl.LOCK_SH)
            return self._verify(cal)

    def _verify(self, cal: Calendar | None) -> dict:
        errors: list[str] = []
        warnings: list[str] = []
        try:
            rows = self._read()
        except json.JSONDecodeError as e:
            return {"ok": False, "n": 0, "errors": [f"有一行不是合法 JSON：{e.msg}"], "warnings": [], "head": None}
        prev, last_t = GENESIS, None
        keys: set[str] = set()
        items: set[str] = set()
        views: set[str] = set()
        for i, r in enumerate(rows, 1):
            where = f"第 {i} 行"
            if r.get("seq") != i:
                errors.append(f"{where}：seq = {r.get('seq')}，应为 {i}")
            if r.get("prev_hash") != prev:
                errors.append(f"{where}：prev_hash 对不上")
            if record_hash(r.get("prev_hash", ""), r) != r.get("hash"):
                errors.append(f"{where}：内容与 hash 不符")
            prev = r.get("hash", "")
            t = parse_ts(r["recorded_at"])
            if last_t is not None and t < last_t:
                errors.append(f"{where}：时间倒退")
            last_t = t
            k = r.get("key")
            if k is not None:
                if k in keys:
                    errors.append(f"{where}：重复的唯一键 {k}")
                keys.add(k)
            try:
                assert_clean({a: b for a, b in r.items() if a not in ("hash", "prev_hash")})
            except ValueError as e:
                errors.append(f"{where}：{e}")
            if r.get("kind") == "freeze":
                errors += self._check_freeze(where, r, cal)
                items |= {x["item_id"] for x in r.get("items", [])}
            elif r.get("kind") == "view":
                views.add(r["digest"][:16])
            elif r.get("kind") == "user_action":
                iid = str(r.get("item_id"))
                known = iid.split(":")[1] in views if iid.startswith("pv:") and iid.count(":") == 2 else iid in items
                if not known:
                    errors.append(f"{where}：用户动作指向账本里没有的决策")
                errors += self._check_action(where, r, cal)
        if self.head_path.exists():
            head = json.loads(self.head_path.read_text(encoding="utf-8"))
            n = len(rows)
            if head["seq"] > n:
                errors.append(f"head 在第 {head['seq']} 条，链只有 {n} 条：尾部被截断")
            elif head["seq"] >= 1 and rows[head["seq"] - 1]["hash"] != head["hash"]:
                errors.append("head 的 hash 与链对不上")
            elif head["seq"] < n:
                warnings.append(f"head 落后 {n - head['seq']} 条（上次写完没来得及更新），下次追加会修正")
        elif rows:
            errors.append("链有内容但没有 head.json")
        return {"ok": not errors, "n": len(rows), "errors": errors, "warnings": warnings, "head": rows[-1]["hash"] if rows else None}

    @staticmethod
    def _check_action(where: str, r: dict, cal: Calendar | None) -> list[str]:
        out = []
        due = parse_ts(r["act_deadline"])
        if cal is not None and due != close_of(cal.next_session(r["decision_date"])):
            out.append(f"{where}：act_deadline 与日历不符")
        if bool(r.get("late")) != (parse_ts(r["recorded_at"]) >= due):
            out.append(f"{where}：late 与时间不符")
        return out

    @staticmethod
    def _check_freeze(where: str, r: dict, cal: Calendar | None) -> list[str]:
        out = []
        if r.get("frozen_at") != r.get("recorded_at"):
            out.append(f"{where}：frozen_at 与 recorded_at 不同")
        if r.get("status") == "ok" and r.get("key") != f"freeze:{r.get('decision_date')}:{r.get('section')}":
            out.append(f"{where}：ok 记录的唯一键不对")
        vis = parse_ts(r["result_visible_at"])
        if cal is not None:
            want = cal.result_visible_at(r["decision_date"])
            if vis != want:
                out.append(f"{where}：result_visible_at 与日历不符（应为 {iso(want)}）")
        bf = parse_ts(r["frozen_at"]) >= vis
        if bool(r.get("backfilled")) != bf:
            out.append(f"{where}：backfilled = {r.get('backfilled')}，按时间应为 {bf}")
        if bool(r.get("reconstructed")) != bool(bf and r.get("computed_at_freeze")):
            out.append(f"{where}：reconstructed 与时间不符")
        return out
