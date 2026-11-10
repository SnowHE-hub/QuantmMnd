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


def _b64d(s: str) -> bytes:
    return base64.b64decode(s + "=" * (-len(s) % 4), altchars=b"-_", validate=True)


@dataclass
class State:
    root: Path

    def __post_init__(self):
        self.root = Path(self.root)
        if PERSONAL in str(self.root) or PERSONAL in str(self.root.resolve()):
            raise StateError("网关的状态不能放在个人目录下")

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
        """只追加一行，写完 fsync。调用方自己拿锁。"""
        self._ensure()
        fd = os.open(self.root / name, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, (json.dumps(rec, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)

    def rows(self, name: str) -> list[dict]:
        try:
            lines = (self.root / name).read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return []
        return [json.loads(x) for x in lines if x.strip()]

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
