"""只追加的哈希链.

每行一条事件，hash = sha256(prev_hash + 规范化 JSON(除 hash 外的全部字段))。
recorded_at、frozen_at、backfilled、reconstructed、late 都在这里、在锁内用系统时钟定下，调用方传不进来。
唯一键 key：同一个 key 只能写一次（freeze:D:段、score:D:段:h、drift:...）。
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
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
    def __init__(self, root: Path, clock: Callable[[], datetime] = utcnow, kinds: tuple[str, ...] = KINDS):
        """kinds：这条链接受的事件类型。主链和 views/ 链用缺省值；用户链（增补 W1）只收 seen 和 user_action。"""
        self.kinds = tuple(kinds)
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

    def _scan(self) -> tuple[dict | None, set]:
        """调用方已经持锁。追加只需要最后一行和全部唯一键：逐行读，不把整条链留在内存里。

        以前这里是 _read()，把整条链解析成对象，内存是文件大小的七八倍；常驻的网关每写一条就来一次。
        """
        if not self.path.exists():
            return None, set()
        last, keys = None, set()
        with open(self.path, "rb") as f:
            for line in f:
                if not line.strip():
                    continue
                last = json.loads(line)
                if last.get("key") is not None:
                    keys.add(last["key"])
        return last, keys

    def append(self, event: dict, *, block: bool = True) -> dict:
        """写一条事件，返回完整记录。调用方不能指定受保护字段。

        block=False 给接口请求用：拿不到锁就抛 ChainBusyError，不让页面等锁。
        """
        return self.append_many([event], block=block)[0]

    def append_many(self, events: list[dict], *, block: bool = True) -> list[dict]:
        """同一把锁内写一批事件：要么全写，要么一条不写（增补 W13.2 的合并卡）。整批用同一个时刻，seq 连续。

        全部事件先过检查（受保护字段、事件类型、隐私闸、唯一键），有一条不过就整批不写。
        """
        if not events:
            raise ChainError("没有要写的事件")
        for event in events:
            bad = [k for k in PROTECTED if k in event]
            if bad:
                raise ChainError(f"调用方不能指定：{bad}")
            if event.get("kind") not in self.kinds:
                raise ChainError(f"未知事件类型：{event.get('kind')}")
            assert_clean(event)
        new_keys = [e["key"] for e in events if e.get("key") is not None]
        if len(set(new_keys)) != len(new_keys):
            raise DuplicateKeyError(next(k for k in new_keys if new_keys.count(k) > 1))
        self.root.mkdir(parents=True, exist_ok=True)
        with open(self.lock_path, "a+", encoding="utf-8") as lk:
            try:
                fcntl.flock(lk, fcntl.LOCK_EX if block else fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as e:
                raise ChainBusyError(str(self.root.name)) from e
            last, have = self._scan()
            for key in new_keys:
                if key in have:
                    raise DuplicateKeyError(key)
            now = self.clock()
            if last is not None and now < parse_ts(last["recorded_at"]):
                raise ChainError(f"系统时钟倒退：现在 {iso(now)}，上一条 {last['recorded_at']}")
            seq, prev, recs = (last["seq"] if last else 0), (last["hash"] if last else GENESIS), []
            for event in events:
                seq += 1
                rec = {"schema": SCHEMA, **event, "seq": seq, "recorded_at": iso(now), "prev_hash": prev}
                if event["kind"] == "freeze":
                    rec["frozen_at"] = rec["recorded_at"]
                    rec["backfilled"] = now >= parse_ts(rec["result_visible_at"])
                    rec["reconstructed"] = bool(rec["backfilled"] and rec.get("computed_at_freeze"))
                elif event["kind"] == "user_action":
                    rec["late"] = now >= parse_ts(rec["act_deadline"])
                rec["hash"] = prev = record_hash(rec["prev_hash"], rec)
                recs.append(rec)
            if self.path.exists():
                os.chmod(self.path, 0o644)
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
            try:
                os.write(fd, "".join(canonical(r) + "\n" for r in recs).encode("utf-8"))      # 一次 write：整批一起落盘
                os.fsync(fd)
            finally:
                os.close(fd)
            os.chmod(self.path, 0o444)
            last = recs[-1]
            tmp = self.head_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"seq": last["seq"], "hash": last["hash"], "recorded_at": last["recorded_at"]}), encoding="utf-8")
            os.replace(tmp, self.head_path)
            return recs

    def verify(self, cal: Calendar | None = None, *, ext_items: set | None = None, ext_views: set | None = None) -> dict:
        """逐行复核。cal 给出时再按日历重算 result_visible_at、backfilled、用户动作的截止。持共享锁，不和写入交错。

        ext_items、ext_views 只给用户链用（增补 W5 第 1 条）：用户动作指向的决策在主链和 views/ 链里，不在本链里。
        两个都不给时与原来逐字相同：只认本链。
        """
        if not self.root.exists():
            return self._verify(cal, ext_items, ext_views)
        with open(self.lock_path, "a+", encoding="utf-8") as lk:
            fcntl.flock(lk, fcntl.LOCK_SH)
            return self._verify(cal, ext_items, ext_views)

    def _verify(self, cal: Calendar | None, ext_items: set | None = None, ext_views: set | None = None) -> dict:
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
                known_items = items if ext_items is None else ext_items
                known_views = views if ext_views is None else ext_views
                known = iid.split(":")[1] in known_views if iid.startswith("pv:") and iid.count(":") == 2 else iid in known_items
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
