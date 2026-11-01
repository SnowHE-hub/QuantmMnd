"""scripts/v2/lake_pit_pointer.py — lake_pit 的"当前快照"指针（V2 U15）：查看与切换。切换由人工或主控决定，本脚本不自动切。

指针就是路径 data/lake_pit 本身。所有读取方（四维 pillars/sources、pit_fundamentals、arena、助手 versions / pit_versions、
Line A DataTools.pit_versions、T-039 build_fnd_pit）都按固定路径 data/lake_pit/<表>.parquet 读，**不改任何读取代码**：
- 现在（默认）：data/lake_pit 是 2026-10-22 那次拉取的真实目录 = 当前快照是 20261022；
- 切换：data/lake_pit 变成指向 data/lake_pit_snapshots/<日期>/ 的符号链接（原子替换）。读取方看到的路径字符串不变；
  第一次切换时，原来的真实目录整体移到 data/lake_pit_snapshots/<它的 manifest 构建日期>/（同一文件系统内 rename，
  不复制、不删除，文件的字节和 mtime 都不变），再建链接；
- 回退：switch 20261022。
为什么用符号链接而不是配置项：四维的输入签名（pillars/sources._pit_fina 的 inputs_sig）记录了路径、大小与 mtime，
只要路径字符串不变、数据相同，读取方的输出就逐字节不变（tests/v2/test_lake_pit_refresh.py 与 scripts/v2/lake_pit_switch_check.py 对照）。

用法：
  python scripts/v2/lake_pit_pointer.py --data-root /home/lenovo/projects/quantmind status
  python scripts/v2/lake_pit_pointer.py --data-root ... switch 20261101 [--dry-run]
  python scripts/v2/lake_pit_pointer.py --data-root ... switch 20261022            # 回退
切换前确认没有正在读 lake_pit 的任务（每日运行、四维回填）；切换记一行到 data/lake_pit_snapshots/_pointer_log.jsonl。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime
from pathlib import Path

SNAP_DIR = "data/lake_pit_snapshots"
CURRENT = "data/lake_pit"


def _sha(p: Path) -> str | None:
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None


def built_date(d: Path) -> str | None:
    """快照目录的日期：_provenance.json 的 snapshot_date；没有就用 manifest.json 的 built（10-22 那次只有 built）。"""
    prov = d / "_provenance.json"
    if prov.exists():
        s = json.loads(prov.read_text(encoding="utf-8")).get("snapshot_date")
        if s:
            return str(s)
    man = d / "manifest.json"
    if man.exists():
        b = json.loads(man.read_text(encoding="utf-8")).get("built", "")
        return b[:10].replace("-", "") or None
    return None


def status(root: Path) -> dict:
    cur = root / CURRENT
    snaps = root / SNAP_DIR
    real = cur.resolve() if cur.exists() else None
    out = {"current_path": str(cur), "is_symlink": cur.is_symlink(), "resolves_to": str(real) if real else None,
           "current_snapshot": built_date(real) if real else None,
           "current_manifest_sha256": _sha(cur / "manifest.json"),
           "snapshots": sorted(p.name for p in snaps.iterdir() if p.is_dir() and not p.name.startswith(".")) if snaps.exists() else [],
           "staging": sorted(p.name for p in snaps.iterdir() if p.name.startswith(".staging_")) if snaps.exists() else []}
    if cur.exists() and not cur.is_symlink():
        out["note"] = f"data/lake_pit 是真实目录（快照 {out['current_snapshot']}），第一次 switch 时会把它移到 {SNAP_DIR}/{out['current_snapshot']}/"
    return out


def switch(root: Path, date: str, dry_run: bool = False, log=print) -> dict:
    cur, snaps = root / CURRENT, root / SNAP_DIR
    target = snaps / date
    actions = []
    if cur.exists() and not cur.is_symlink():                     # 第一次：原真实目录收进快照目录（rename，不复制不删除）
        own = built_date(cur)
        if not own:
            raise SystemExit("data/lake_pit 没有 manifest.json / _provenance.json，不知道它是哪一天的快照，不切换")
        home = snaps / own
        if home.exists() or home.is_symlink():
            raise SystemExit(f"{home} 已存在，不能把 data/lake_pit 移过去（不覆盖）")
        actions.append(("move", str(cur), str(home)))
        if own == date:
            target = home
    if not (target.exists() or any(a[0] == "move" and a[2] == str(target) for a in actions)):
        raise SystemExit(f"快照 {target} 不存在")
    probe = target if target.exists() else cur
    if not (probe / "manifest.json").exists():
        raise SystemExit(f"快照 {target} 没有 manifest.json（不是完整发布的快照）")
    actions.append(("link", str(cur), os.path.relpath(target, cur.parent)))
    rec = {"at": datetime.now().isoformat(timespec="seconds"), "from": status(root)["current_snapshot"], "to": date,
           "actions": actions, "dry_run": dry_run}
    if dry_run:
        log(json.dumps(rec, ensure_ascii=False))
        return rec
    snaps.mkdir(parents=True, exist_ok=True)
    for kind, a, b in actions:
        if kind == "move":
            os.rename(a, b)
        else:
            tmp = Path(a).with_name(f".lake_pit.link.{os.getpid()}")
            if tmp.is_symlink() or tmp.exists():
                tmp.unlink()
            os.symlink(b, tmp)
            os.replace(tmp, a)                                      # 原子替换（a 此时不存在或是旧链接）
    rec["after"] = status(root)
    with (snaps / "_pointer_log.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    log(json.dumps(rec, ensure_ascii=False))
    return rec


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-root", type=Path, required=True)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    s = sub.add_parser("switch")
    s.add_argument("date")
    s.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "status":
        print(json.dumps(status(a.data_root), ensure_ascii=False, indent=1))
        return 0
    switch(a.data_root, a.date, a.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
