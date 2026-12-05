"""scripts/line_a/t054_d3/d3_server_check.py — 开跑一个臂之前，核对 8093 上的 llama-server 挂的就是这个臂的 GGUF（Judge P2-3）.

五个臂轮流用同一个端口、手工换模型；这里把“服务报告的模型路径”和“该臂 GGUF 的 sha256”记进输出目录，对不上就停。
- 服务的模型路径：GET /props 的 model_path；没有就用 GET /v1/models 的 data[0].id（可能只有文件名，此时只比文件名并记 basename_only）。
- sha256：U7Q8、U7Q8n 与预登记的值比；d3a / d3b / d3c 与 convert 时写下的 <gguf>.sha256 比。
用法：python d3_server_check.py <臂> <GGUF 的 WSL 路径> <输出目录>      退出码 0 = 一致
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

CURL = "/mnt/c/Windows/System32/curl.exe"
BASE = "http://127.0.0.1:8093"
PINNED = {"U7Q8": "9a895ab050b81721f52f19d1330f5ff4d6976e02b820037cf059e29cfe534265",
          "U7Q8n": "1ca30df1a27ddd3349e6f361da3c491df0adb217f2cf6b72072a4f1a1fecd48f"}


def norm(p: str) -> str:
    return p.replace("\\", "/").lower().rstrip("/")


def win_path(wsl: str) -> str:
    """/mnt/d/a/b.gguf → d:/a/b.gguf"""
    parts = wsl.split("/")
    return norm(f"{parts[2]}:/" + "/".join(parts[3:])) if wsl.startswith("/mnt/") else norm(wsl)


def served(get) -> tuple[str | None, str]:
    for url, pick in (("/props", lambda j: j.get("model_path")), ("/v1/models", lambda j: (j.get("data") or [{}])[0].get("id"))):
        try:
            v = pick(json.loads(get(url)))
        except Exception:  # noqa: BLE001
            v = None
        if v:
            return str(v), url
    return None, ""


def match(served_path: str | None, gguf_wsl: str) -> tuple[bool, bool]:
    """(一致, 只比了文件名)"""
    if not served_path:
        return False, False
    s, e = norm(served_path), win_path(gguf_wsl)
    if "/" in s:
        return s == e, False
    return s == e.rsplit("/", 1)[-1], True


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def expected_sha(arm: str, gguf: Path) -> str | None:
    if arm in PINNED:
        return PINNED[arm]
    side = Path(str(gguf) + ".sha256")
    return side.read_text(encoding="utf-8").split()[0] if side.exists() else None


def main() -> int:
    arm, gguf, out = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])

    def get(url: str) -> str:
        return subprocess.run([CURL, "-s", "-m", "10", BASE + url], capture_output=True, timeout=30).stdout.decode("utf-8", "replace")
    sp, src = served(get)
    ok_path, base_only = match(sp, str(gguf))
    got, exp = sha256(gguf), expected_sha(arm, gguf)
    rec = {"arm": arm, "utc": datetime.now(UTC).isoformat(timespec="seconds"), "served_model_path": sp, "source": src,
           "expected_gguf": win_path(str(gguf)), "path_match": ok_path, "basename_only": base_only,
           "gguf_bytes": gguf.stat().st_size, "gguf_sha256": got, "expected_sha256": exp, "sha256_match": exp is not None and got == exp}
    out.mkdir(parents=True, exist_ok=True)
    with (out / "server_model.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(json.dumps(rec, ensure_ascii=False))
    return 0 if rec["path_match"] and rec["sha256_match"] else 1


if __name__ == "__main__":
    sys.exit(main())
