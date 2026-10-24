"""scripts/v2/checkpoint.py — QuantMind V2 状态机（state/refactor_checkpoint.json）的读写工具.

只有主控（orchestrator）写这个文件；子代理把进度写在 state/agents/<子代理>.json，主控汇总。
写入是原子的（临时文件 + rename）并加文件锁，续跑守护进程和主控同时读写也不会写坏。

用法：
  python scripts/v2/checkpoint.py show                     # 一屏概览
  python scripts/v2/checkpoint.py next                     # 可以接着做的任务（含 resume_context）
  python scripts/v2/checkpoint.py set <task_id> <status> [--commit SHA] [--note TEXT] [--judge TEXT]
  python scripts/v2/checkpoint.py validate                 # 结构检查（续跑前先跑）
  python scripts/v2/checkpoint.py done                     # 全部 completed 时退出码 0，否则 1（守护进程用）
状态：pending → in_progress → verifying（等 Judge）→ completed；被 Judge 退回为 rework。
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CK = Path(os.environ.get("QM_V2_CHECKPOINT", ROOT / "state" / "refactor_checkpoint.json"))   # 测试时可指向临时副本
STATUSES = ("pending", "in_progress", "verifying", "rework", "completed", "blocked")
TASK_KEYS = ("id", "title", "status", "assigned_subagent", "acceptance_criteria", "git_commit", "resume_context")


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def load() -> dict:
    return json.loads(CK.read_text(encoding="utf-8"))


def save(d: dict) -> None:
    d["updated_at"] = _now()
    CK.parent.mkdir(parents=True, exist_ok=True)
    with open(CK.with_suffix(".lock"), "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        fd, tmp = tempfile.mkstemp(dir=CK.parent, prefix=".ck_", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
            f.write("\n")
        os.replace(tmp, CK)


def tasks(d: dict):
    for e in d["epics"]:
        for p in e["phases"]:
            for t in p["tasks"]:
                yield e, p, t


def validate(d: dict) -> list[str]:
    errs, seen = [], set()
    for e, p, t in tasks(d):
        for k in TASK_KEYS:
            if k not in t:
                errs.append(f"{t.get('id', '?')}: missing {k}")
        if t.get("status") not in STATUSES:
            errs.append(f"{t['id']}: bad status {t.get('status')}")
        if t["id"] in seen:
            errs.append(f"duplicate id {t['id']}")
        seen.add(t["id"])
        if t.get("status") == "completed" and not (p.get("judge") or {}).get("verdict") == "pass" and not t.get("judge_exempt"):
            errs.append(f"{t['id']}: completed without a Judge pass on phase {p['id']}")
        for dep in t.get("depends_on", []):
            if dep not in {x["id"] for _, _, x in tasks(d)}:
                errs.append(f"{t['id']}: unknown dependency {dep}")
    return errs


def ready(d: dict) -> list[dict]:
    st = {t["id"]: t["status"] for _, _, t in tasks(d)}
    out = []
    for _, p, t in tasks(d):
        if t["status"] in ("pending", "in_progress", "rework") and all(st.get(x) == "completed" for x in t.get("depends_on", [])):
            out.append(t | {"phase": p["id"]})
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["show", "next", "set", "validate", "done"])
    ap.add_argument("task", nargs="?")
    ap.add_argument("status", nargs="?")
    ap.add_argument("--commit")
    ap.add_argument("--note")
    ap.add_argument("--judge")
    a = ap.parse_args()
    d = load()
    if a.cmd == "show":
        for e in d["epics"]:
            print(f"{e['id']} {e['title']}")
            for p in e["phases"]:
                j = (p.get("judge") or {}).get("verdict", "-")
                print(f"  {p['id']} [{j}] {p['title']}")
                for t in p["tasks"]:
                    print(f"    {t['status']:<11} {t['id']:<8} {t['assigned_subagent']:<10} {t['title']}")
    elif a.cmd == "next":
        for t in ready(d):
            print(json.dumps({k: t[k] for k in ("id", "phase", "title", "status", "assigned_subagent", "resume_context")}, ensure_ascii=False))
    elif a.cmd == "validate":
        errs = validate(d)
        print("\n".join(errs) or "ok")
        sys.exit(1 if errs else 0)
    elif a.cmd == "done":
        sys.exit(0 if all(t["status"] == "completed" for _, _, t in tasks(d)) else 1)
    elif a.cmd == "set":
        if a.status not in STATUSES:
            sys.exit(f"status must be one of {STATUSES}")
        hit = [t for _, _, t in tasks(d) if t["id"] == a.task]
        if not hit:
            sys.exit(f"no task {a.task}")
        t = hit[0]
        t["status"] = a.status
        if a.commit:
            t["git_commit"] = a.commit
        if a.note:
            t["resume_context"] = a.note
        t.setdefault("history", []).append({"at": _now(), "status": a.status, "commit": a.commit, "note": a.note})
        if a.judge:
            for _, p, x in tasks(d):
                if x is t:
                    p["judge"] = {"verdict": a.judge, "at": _now()}
        save(d)
        print(f"{a.task} -> {a.status}")


if __name__ == "__main__":
    main()
