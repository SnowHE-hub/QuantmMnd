"""F3 分数留档（M1 增补说明 E1-6）：在标签到期之前记下每个周频 as_of 的分数文件 sha256.

为什么：`ens_eval.read_day` 取修改时间最新的 `day_*.json`。标签可见之后如果有人重跑某一天，分数会静默改变，
判定就可能用上看过标签之后的分数。这里在到期之前记一次，之后每次健康检查比对，缺失或变化就告警。

- 只哈希文件字节，不读分数，不读价格，不算任何标签；
- 每个 as_of 一个文件 `data/line_a_v2/v2/forward_f3/<as_of>.json`，独占创建，写过就不再改：
  第一次记录就是基准，后来的变化只告警，不覆盖；
- `check` 只读，不写任何文件。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path

import pandas as pd

from quantmind.v2.forward import ens_eval as E
from quantmind.v2.forward.verdict import load_constants

KEYS = ("ens_20d", "ens_63d", "ridge_20d", "ridge_63d", "f2")
OUT_REL = "data/line_a_v2/v2/forward_f3"


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def grid_so_far(root: Path) -> tuple[list[pd.Timestamp], pd.DatetimeIndex]:
    """到价格面板末日为止的前瞻周频 as_of。两个对象共用同一个网格。"""
    con = load_constants()
    cal = E.load_calendar(root)
    end = E.panel_end(root)
    first = next(iter(con["objects"].values()))["first_as_of"]
    return ([] if end is None else [d for d in E.forward_grid(cal, first) if d <= end]), cal


def snapshot(root: Path, d: pd.Timestamp) -> dict | None:
    """as_of 当前生效的分数文件（与 read_day 取同一份 day_*.json）。没有运行记录返回 None。"""
    o = E._day_outputs(root, d)
    if o is None:
        return None
    files, missing = {}, []
    for k in KEYS:
        p = Path(o[k]) if k in o else None
        if p is None or not p.exists():
            missing.append(k)
        else:
            files[k] = {"path": str(p), "sha256": _sha(p)}
    return {"files": files, "missing_keys": missing}


def record(root: Path, out: Path | None = None, now: datetime | None = None) -> list[Path]:
    """给还没有留档的周频 as_of 各写一个文件。已有文件不动。"""
    out = out or root / OUT_REL
    now = now or datetime.now().astimezone()
    grid, cal = grid_so_far(root)
    written = []
    for d in grid:
        p = out / f"{d.date()}.json"
        if p.exists():
            continue
        snap = snapshot(root, d)
        if snap is None:
            continue
        due20 = E.due(d, 20, cal)
        rec = {"as_of": str(d.date()), "recorded_at": now.isoformat(timespec="seconds"), "label_due_20d": str(due20.date()) if due20 is not None else None,
               "before_label_due": bool(due20 is not None and pd.Timestamp(now.date()) <= due20), **snap}
        out.mkdir(parents=True, exist_ok=True)
        try:
            with open(p, "x", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False, indent=1) + "\n")
        except FileExistsError:
            continue
        written.append(p)
    return written


def check(root: Path, out: Path | None = None) -> dict:
    """比对留档和当前文件。只读。"""
    out = out or root / OUT_REL
    grid, _ = grid_so_far(root)
    res: dict = {"n_grid": len(grid), "n_ok": 0, "no_run": [], "not_recorded": [], "changed": [], "late": [], "incomplete": []}
    for d in grid:
        day = str(d.date())
        p = out / f"{day}.json"
        snap = snapshot(root, d)
        if not p.exists():
            res["no_run" if snap is None else "not_recorded"].append(day)
            continue
        rec = json.loads(p.read_text(encoding="utf-8"))
        ok = True
        if not rec.get("before_label_due"):
            res["late"].append(day)
            ok = False
        if rec.get("missing_keys"):
            res["incomplete"].append(f"{day}（{'、'.join(rec['missing_keys'])}）")
            ok = False
        now_f = (snap or {}).get("files", {})
        diff = [k for k in KEYS if (rec["files"].get(k) or {}).get("sha256") != (now_f.get(k) or {}).get("sha256")]
        if diff:
            res["changed"].append(f"{day}（{'、'.join(diff)}）")
            ok = False
        res["n_ok"] += ok
    return res


def status_lines(c: dict) -> list[str]:
    """健康检查用。有问题就写“告警”，并列出 as_of。"""
    head = f"   F3 留档：{c['n_ok']}/{c['n_grid']} 个周频 as_of 与留档一致"
    items = (("changed", "分数在留档之后变了，判定不能静默用新分数，要查是谁重跑的"), ("not_recorded", "有分数但没有留档，运行 scripts/v2/f3_manifest.py"),
             ("no_run", "没有运行记录，记缺失"), ("late", "留档晚于标签到期"), ("incomplete", "留档时缺文件"))
    L = [head + ("" if c["n_ok"] == c["n_grid"] else "；有告警，见下")]
    for k, why in items:
        if c[k]:
            L.append(f"   告警：{why}：{'、'.join(c[k][:6])}{' 等' if len(c[k]) > 6 else ''}（共 {len(c[k])} 个）")
    return L
