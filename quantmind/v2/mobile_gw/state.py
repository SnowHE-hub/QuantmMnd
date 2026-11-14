"""网关自己的状态：设备表、用户表、配对码、三份只追加日志.

放在 ~/.local/state/qm-mobile/（可用 QM_MOBILE_GW_STATE 改），不放在 ~/.local/share/quantmind 下：那个前缀整个算个人目录。
目录 700、文件 600。这些文件不进任何仓库、备份和上传清单；设备公钥表和配对码尤其不能外传。
"""
from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
import secrets
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from quantmind.v2.decision_ledger.timing import iso, parse_ts

PERSONAL = ".local/share/quantmind"
PAIR_TTL_S = 600
PAIR_MAX_FAILS = 5
OWNER = "u01"


class StateError(RuntimeError):
    pass


class LogTail:
    """一份只追加日志的增量读取：记住读到了哪个字节，下次只读新增的尾部，不把整份文件再解析一遍。

    读不出来的行跳过并计数。最后一行没写完（没有换行）先不读：下次追加会先给它补上换行，那时它才算一行（坏行）。
    文件被换掉或变短了就从头读。这些日志只是旁注，不做防篡改；防篡改的是账本链。
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self.lock = threading.Lock()
        self.total_read = 0               # 这个对象一共从文件里读过多少字节，重读也累计（测试用：证明不是每次从头读）
        self._reset()

    def _reset(self) -> None:
        self.rows: list[dict] = []
        self.offset = 0
        self.ident: tuple | None = None
        self.bad = 0
        self.read_bytes = 0               # 读过多少字节（测试用）

    def refresh(self) -> list[dict]:
        """返回全部行。调用方不要改这个列表。"""
        with self.lock:
            try:
                s = os.stat(self.path)
            except FileNotFoundError:
                self._reset()
                return self.rows
            ident = (s.st_dev, s.st_ino)
            if ident != self.ident or s.st_size < self.offset:
                self._reset()
                self.ident = ident
            if s.st_size > self.offset:
                with open(self.path, "rb") as f:
                    f.seek(self.offset)
                    for line in f:
                        if not line.endswith(b"\n"):
                            break
                        self.offset += len(line)
                        self.read_bytes += len(line)
                        self.total_read += len(line)
                        if not line.strip():
                            continue
                        try:
                            r = json.loads(line)
                        except ValueError:
                            self.bad += 1
                            continue
                        if isinstance(r, dict):
                            self.rows.append(r)
                        else:
                            self.bad += 1
            return self.rows

    def pending(self) -> bool:
        """末尾有没有一段没写完的半行。"""
        try:
            return os.stat(self.path).st_size > self.offset
        except FileNotFoundError:
            return False


def _b64d(s: str) -> bytes:
    return base64.b64decode(s + "=" * (-len(s) % 4), altchars=b"-_", validate=True)


@dataclass
class State:
    root: Path

    def __post_init__(self):
        self.root = Path(self.root)
        if PERSONAL in str(self.root) or PERSONAL in str(self.root.resolve()):
            raise StateError("网关的状态不能放在个人目录下")
        self._tails: dict = {}

    # ------------------------------------------------------------------ 基础
    def _ensure(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.root, 0o700)

    @contextmanager
    def lock(self, name: str = "state"):
        self._ensure()
        fd = os.open(self.root / f".{name}.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def _load(self, name: str, default):
        try:
            return json.loads((self.root / name).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return default

    def _save(self, name: str, obj) -> None:
        self._ensure()
        tmp = self.root / f".{name}.{os.getpid()}.{secrets.token_hex(3)}"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, json.dumps(obj, ensure_ascii=False, indent=1).encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, self.root / name)

    def append(self, name: str, rec: dict) -> None:
        """只追加一行，写完 fsync。调用方自己拿锁。

        文件最后一行是半行（上次写到一半断电）时，先补一个换行再写：不然新的一行会接在半行后面，两行都废掉。
        """
        self._ensure()
        p = self.root / name
        torn = False
        try:
            with open(p, "rb") as f:
                f.seek(0, os.SEEK_END)
                if f.tell() > 0:
                    f.seek(-1, os.SEEK_END)
                    torn = f.read(1) != b"\n"
        except FileNotFoundError:
            pass
        fd = os.open(p, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, (b"\n" if torn else b"") + (json.dumps(rec, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        if torn and name != "repairs.jsonl":
            self.append("repairs.jsonl", {"file": name, "what": "补了换行：上一行没写完", "at_bytes": p.stat().st_size})

    def tail(self, name: str) -> LogTail:
        if name not in self._tails:
            self._tails[name] = LogTail(self.root / name)
        return self._tails[name]

    def rows(self, name: str) -> list[dict]:
        """读一份只追加日志：增量读，只解析上次之后新增的行。读不出来的行跳过，不让整个接口因为一行坏掉而 500。"""
        return self.tail(name).refresh()

    def bad_lines(self, name: str) -> int:
        """这份日志里有几行读不出来（含末尾还没补上换行的半行）。给站长看的（me/chain/head）。"""
        t = self.tail(name)
        t.refresh()
        return t.bad + int(t.pending())

    # ------------------------------------------------------------------ 用户与设备
    def users(self) -> dict:
        return self._load("users.json", {OWNER: {"role": "owner", "research": True}})

    def devices(self) -> dict:
        return self._load("devices.json", {})

    def device(self, device_id: str) -> dict | None:
        return self.devices().get(device_id)

    def revoke(self, device_id: str, now: datetime) -> bool:
        with self.lock():
            ds = self.devices()
            if device_id not in ds:
                return False
            if not ds[device_id].get("revoked_at"):
                ds[device_id]["revoked_at"] = iso(now)
                self._save("devices.json", ds)
            return True

    # ------------------------------------------------------------------ 配对
    def new_pairing_code(self, uid: str, now: datetime, ttl_s: int = PAIR_TTL_S) -> str:
        """一次性配对码。只存它的 sha256；明文只在调用方手里出现一次。"""
        if uid not in self.users():
            raise StateError(f"没有用户 {uid}")
        code = secrets.token_hex(16)
        with self.lock():
            codes = [c for c in self._load("pairing.json", []) if parse_ts(c["expires_at"]) > now and not c.get("used")]
            codes.append({"sha256": hashlib.sha256(code.encode()).hexdigest(), "uid": uid, "expires_at": iso(now + timedelta(seconds=ttl_s)), "fails": 0,
                          "used": False})
            self._save("pairing.json", codes)
        return code

    def redeem(self, code: str, pub_b64: str, name: str | None, now: datetime) -> dict | None:
        """配对码换设备。码不对时所有还有效的码各记一次失败，错满 5 次作废：不知道对方猜的是哪一个。"""
        h = hashlib.sha256(code.encode()).hexdigest()
        with self.lock():
            codes = self._load("pairing.json", [])
            live = [c for c in codes if not c.get("used") and parse_ts(c["expires_at"]) > now and c.get("fails", 0) < PAIR_MAX_FAILS]
            hit = next((c for c in live if secrets.compare_digest(c["sha256"], h)), None)
            if hit is None:
                for c in live:
                    c["fails"] = c.get("fails", 0) + 1
                self._save("pairing.json", codes)
                return None
            hit["used"] = True
            ds = self.devices()
            dev = "d" + secrets.token_hex(6)
            role = self.users()[hit["uid"]]["role"]
            ds[dev] = {"uid": hit["uid"], "role": role, "pub": pub_b64, "name": (name or "")[:40], "created_at": iso(now), "revoked_at": None}
            self._save("devices.json", ds)
            self._save("pairing.json", codes)
            return {"device_id": dev, "uid": hit["uid"], "role": role}
