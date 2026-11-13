"""手机快照导出命令行. 说明见 docs/v2/mobile_export.md。

  python -m quantmind.v2.mobile_export run [--date D] [--dry-run]     导出一次。开关没开时什么都不写，退出码 0
  python -m quantmind.v2.mobile_export verify [--date D]              复算已发布快照的全部哈希
  python -m quantmind.v2.mobile_export status                         开关、输出目录、latest.json

没有任何传入时间的参数：生成时刻只来自系统时钟。
开关：QM_MOBILE_EXPORT=1，或 marker 文件（缺省 ~/qm_app/export.enabled）存在。输出目录：QM_MOBILE_EXPORT_ROOT（缺省 ~/qm_app/snapshots）。
退出码：0 已发布且全部文件 ok（或开关没开、或内容没变）；3 已发布，但有文件是 missing / stale / failed / unknown；
        5 已发布，但有文件被隐私闸拦下（内容没有写出）；4 verify 不通过；2 用法或配置错误；1 导出出错，没有发布。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import Counter
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from quantmind.v2.decision_ledger.timing import Calendar, utcnow
from quantmind.v2.mobile_export import build, core
from quantmind.v2.mobile_export import sources as src


def git_head() -> str | None:
    r = subprocess.run(["git", "-C", str(build.REPO), "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=False)
    return r.stdout.strip() or None


def run_export(paths: src.Paths, *, cal: Calendar | None = None, clock: Callable[[], datetime] = utcnow, data_date: str | None = None,
               dry_run: bool = False, code_version: str | None = None) -> dict:
    """导出一次。开关由调用方（命令行）判断；这里只管生成和发布。"""
    paths.check()
    cal = cal or src.load_calendar(paths)
    now = clock()
    ctx = build.make_ctx(paths, cal, now, data_date)
    trees, blocked = build.build_trees(ctx)
    statuses = Counter(d["status"] for docs in trees.values() for d in docs.values())
    res = {"data_date": ctx.d, "expected_data_date": ctx.e, "statuses": dict(statuses), "blocked": blocked,
           "not_ok": sorted(f"{t}/{p}:{d['status']}" for t, docs in trees.items() for p, d in docs.items() if d["status"] != "ok")}
    if dry_run:
        return res | {"published": False, "dry_run": True}
    meta = {"expected_data_date": ctx.e, "generated_at": ctx.gen, "code_version": code_version}
    return res | core.publish(paths.out_root, ctx.d, trees, meta, now)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="mobile_export", description="手机快照导出：judge/、research/、ops/ 三棵树")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--date", help="数据日 YYYY-MM-DD；缺省 = 夜间生产最后完成的那一天")
    r.add_argument("--dry-run", action="store_true", help="只生成不发布，不写任何文件")
    v = sub.add_parser("verify")
    v.add_argument("--date", help="缺省 = latest.json 指向的数据日")
    sub.add_parser("status")
    a = ap.parse_args(argv)
    try:
        paths = src.paths_from_env()
        paths.check()
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    on = src.enabled(paths)
    if a.cmd == "status":
        latest = src.read_json(paths.out_root / "latest.json")
        print(json.dumps({"enabled": on, "out_root": str(paths.out_root), "marker": str(paths.marker), "latest": latest}, ensure_ascii=False))
        return 0
    if a.cmd == "verify":
        d = a.date or (src.read_json(paths.out_root / "latest.json") or {}).get("data_date")
        if not d or not src.DATE_RE.match(d):
            print("没有可复核的快照（给 --date，或先导出一次）", file=sys.stderr)
            return 2
        res = core.verify_snapshot(Path(paths.out_root) / d)
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res["ok"] else 4
    if not on:
        print(json.dumps({"enabled": False, "published": False, "note": "开关没开：没有读任何数据，没有写任何文件"}, ensure_ascii=False))
        return 0
    if a.date and not src.DATE_RE.match(a.date):
        print("--date 要写成 YYYY-MM-DD", file=sys.stderr)
        return 2
    try:
        res = run_export(paths, data_date=a.date, dry_run=a.dry_run, code_version=git_head())
    except (ValueError, LookupError, FileNotFoundError) as e:
        print(f"没有导出：{e}", file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001  只报类型：异常消息可能带内容
        print(f"导出出错，没有发布：{type(e).__name__}", file=sys.stderr)
        return 1
    print(json.dumps(res, ensure_ascii=False))
    if res["blocked"]:
        return 5
    return 3 if res["not_ok"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
