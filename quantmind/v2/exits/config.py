"""quantmind.v2.exits.config — 读 configs/v2/exits.yaml，按账户风格偏好叠加覆盖参数."""
from __future__ import annotations

import copy
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[3]
CONFIG = REPO / "configs/v2/exits.yaml"


def _merge(a: dict, b: dict) -> dict:
    out = copy.deepcopy(a)
    for k, v in (b or {}).items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else copy.deepcopy(v)
    return out


def load_config(path: str | Path | None = None, style: str | None = None) -> dict:
    cfg = yaml.safe_load(Path(path or CONFIG).read_text(encoding="utf-8"))
    over = (cfg.get("styles") or {}).get(style) if style else None
    if style and style not in (cfg.get("styles") or {}):
        raise ValueError(f"unknown style {style}")
    if over:
        cfg = cfg | {"rules": _merge(cfg["rules"], {k: v for k, v in over.items() if k.startswith("R")}),
                     "diagnose": _merge(cfg.get("diagnose", {}), over.get("diagnose", {}))}
    cfg["style"] = style
    return cfg
