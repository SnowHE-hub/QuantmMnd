"""预登记常数：docs/v2/prereg/V1_constants.json（代码不写死数字；输出清单记它的 sha256）."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
CONSTANTS_PATH = REPO / "docs/v2/prereg/V1_constants.json"


def load_constants(path: Path = CONSTANTS_PATH) -> dict:
    raw = Path(path).read_bytes()
    c = json.loads(raw.decode("utf-8"))
    c["_sha256"] = hashlib.sha256(raw).hexdigest()
    c["_path"] = str(path)
    return c
