"""scripts/v2/checkpoint.py — QuantMind V2 状态机（state/refactor_checkpoint.json）的读写工具.

只有主控（orchestrator）写这个文件；子代理把进度写在 state/agents/<子代理>.json，主控汇总。
写入：读 → 改 → 原子替换（临时文件 + rename）整个过程持有文件锁，并发写不会丢更新，也不会写坏（Judge P0.1 M3）。

用法：
  python scripts/v2/checkpoint.py show                     # 一屏概览
  python scripts/v2/checkpoint.py next                     # 可以接着做的任务（含 resume_context）
  python scripts/v2/checkpoint.py set <task_id> <status> [--commit SHA] [--note TEXT]
  python scripts/v2/checkpoint.py judge <task_id,...> pass|rework --report docs/v2/judge/<阶段>.md [--note TEXT]
  python scripts/v2/checkpoint.py validate                 # 结构检查（续跑前先跑）
  python scripts/v2/checkpoint.py done                     # 全部 completed 时退出码 0，否则 1（守护进程用）
状态：pending → in_progress → verifying（等 Judge）→ completed；被 Judge 退回为 rework。
验收闸门（Judge P0.1 S2）：
- 验收结论记在**每个任务**上（task.judge = {verdict, report, at}），不是阶段级，没有豁免；
- 标 completed 需要该任务最近一次 Judge 结论为 pass，且报告文件存在；
- 只能给 verifying 状态的任务记结论，报告必须在 docs/v2/judge/ 下（Judge P0.1 r2 低项）；
- 任务进入 completed 以外的任何状态（pending / in_progress / verifying / rework / blocked）时清除它的验收结论
  （改过的代码要重新验收；rework 结论本身记在历史里）。
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CK = Path(os.environ.get("QM_V2_CHECKPOINT", ROOT / "state" / "refactor_checkpoint.json"))   # 测试时可指向临时副本
STATUSES = ("pending", "in_progress", "verifying", "rework", "completed", "blocked")
TASK_KEYS = ("id", "title", "status", "assigned_subagent", "acceptance_criteria", "git_commit", "resume_context")
VERDICTS = ("pass", "rework")


def _now() -> str:
    return datetime.now(UTC).astimezone().isoformat(timespec="seconds")


def load() -> dict:
    return json.loads(CK.read_text(encoding="utf-8"))


@contextlib.contextmanager
def locked():
    """持锁读改写：with locked() as d: 修改 d；退出时原子写回。"""
    CK.parent.mkdir(parents=True, exist_ok=True)
    with open(CK.with_suffix(".lock"), "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        d = load()
        yield d
        d["updated_at"] = _now()
        fd, tmp = tempfile.mkstemp(dir=CK.parent, prefix=".ck_", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
            f.write("\n")
        os.replace(tmp, CK)


def tasks(d: dict):
    for e in d.get("epics", []):
        for p in e.get("phases", []):
            for t in p.get("tasks", []):
                yield e, p, t


JUDGE_DIR = Path(os.environ.get("QM_V2_JUDGE_DIR", ROOT / "docs" / "v2" / "judge"))     # 测试时可指向临时目录


def _report_ok(path: str | None) -> bool:
    if not path:
        return False
    p = Path(path)
    return (p if p.is_absolute() else ROOT / p).is_file()


def _report_in_judge_dir(path: str | None) -> bool:
    if not _report_ok(path):
        return False
    p = Path(path)
    p = (p if p.is_absolute() else ROOT / p).resolve()
    return p.is_relative_to(JUDGE_DIR.resolve())


def validate(d: dict) -> list[str]:
    errs, seen = [], set()
    if not d.get("resume_prompt"):
        errs.append("missing resume_prompt")
    all_ids = {t.get("id") for _, _, t in tasks(d)}
    for _, p, t in tasks(d):
        tid = t.get("id")
        if not tid:
            errs.append(f"task without id in phase {p.get('id', '?')}")
            continue
        for k in TASK_KEYS:
            if k not in t:
                errs.append(f"{tid}: missing {k}")
        if t.get("status") not in STATUSES:
            errs.append(f"{tid}: bad status {t.get('status')}")
        if tid in seen:
            errs.append(f"duplicate id {tid}")
        seen.add(tid)
        if t.get("judge_exempt"):
            errs.append(f"{tid}: judge_exempt is not allowed")
        if t.get("status") == "completed":
            j = t.get("judge") or {}
            if j.get("verdict") != "pass":
                errs.append(f"{tid}: completed without a task-level Judge pass")
            elif not _report_ok(j.get("report")):
                errs.append(f"{tid}: Judge report missing: {j.get('report')}")
        for dep in t.get("depends_on", []):
            if dep not in all_ids:
                errs.append(f"{tid}: unknown dependency {dep}")
    # 依赖环
    deps = {t["id"]: list(t.get("depends_on", [])) for _, _, t in tasks(d) if t.get("id")}
    state: dict[str, int] = {}

    def visit(n: str, stack: list[str]) -> None:
        if state.get(n) == 2:
            return
        if state.get(n) == 1:
            errs.append("dependency cycle: " + " -> ".join(stack + [n]))
            return
        state[n] = 1
        for m in deps.get(n, []):
            if m in deps:
                visit(m, stack + [n])
        state[n] = 2
    for n in deps:
        visit(n, [])
    return errs


def ready(d: dict) -> list[dict]:
    st = {t["id"]: t["status"] for _, _, t in tasks(d)}
    out = []
    for _, p, t in tasks(d):
        if t["status"] in ("pending", "in_progress", "rework") and all(st.get(x) == "completed" for x in t.get("depends_on", [])):
            out.append(t | {"phase": p["id"]})
    return out


def _find(d: dict, tid: str) -> dict:
    hit = [t for _, _, t in tasks(d) if t["id"] == tid]
    if not hit:
        sys.exit(f"no task {tid}")
    return hit[0]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["show", "next", "set", "judge", "validate", "done"])
    ap.add_argument("task", nargs="?")
    ap.add_argument("status", nargs="?")
    ap.add_argument("--commit")
    ap.add_argument("--note")
    ap.add_argument("--report")
    a = ap.parse_args()
    # 守护拉起的无人值守会话（环境里带 QM_V2_UNATTENDED=1）不能记验收结论、不能标 completed：10-26 17:34 那次会话
    # 15 分钟里用 2–5 分钟一份的快速复核把 5 个任务标成了 pass，主控不采纳。验收结论只由交互式主控记录
    if os.environ.get("QM_V2_UNATTENDED") == "1" and (a.cmd == "judge" or (a.cmd == "set" and a.status == "completed")):
        sys.exit("unattended session: recording Judge verdicts or marking tasks completed is reserved for the interactive "
                 "orchestrator; leave the Judge report under docs/v2/judge/ and keep the task verifying")
    if a.cmd in ("show", "next", "validate", "done"):
        d = load()
        if a.cmd == "show":
            for e in d["epics"]:
                print(f"{e['id']} {e['title']}")
                for p in e["phases"]:
                    print(f"  {p['id']} {p['title']}")
                    for t in p["tasks"]:
                        j = (t.get("judge") or {}).get("verdict", "-")
                        print(f"    {t['status']:<11} {t['id']:<8} {t['assigned_subagent']:<12} [{j:<6}] {t['title']}")
        elif a.cmd == "next":
            for t in ready(d):
                print(json.dumps({k: t[k] for k in ("id", "phase", "title", "status", "assigned_subagent", "resume_context")}, ensure_ascii=False))
        elif a.cmd == "validate":
            errs = validate(d)
            print("\n".join(errs) or "ok")
            sys.exit(1 if errs else 0)
        else:
            sys.exit(0 if all(t["status"] == "completed" for _, _, t in tasks(d)) else 1)
        return
    if a.cmd == "set":
        if a.status not in STATUSES:
            sys.exit(f"status must be one of {STATUSES}")
        with locked() as d:
            t = _find(d, a.task)
            if a.status == "completed":
                j = t.get("judge") or {}
                if j.get("verdict") != "pass" or not _report_ok(j.get("report")):
                    sys.exit(f"{a.task}: cannot mark completed without a task-level Judge pass with an existing report")
            if a.status != "completed":
                t.pop("judge", None)
            t["status"] = a.status
            if a.commit:
                t["git_commit"] = a.commit
            if a.note:
                t["resume_context"] = a.note
            t.setdefault("history", []).append({"at": _now(), "status": a.status, "commit": a.commit, "note": a.note})
        print(f"{a.task} -> {a.status}")
    elif a.cmd == "judge":
        verdict = a.status
        if verdict not in VERDICTS:
            sys.exit(f"verdict must be one of {VERDICTS}")
        if not _report_in_judge_dir(a.report):
            sys.exit(f"Judge report not found under {JUDGE_DIR}: {a.report}")
        with locked() as d:
            ids = a.task.split(",")
            bad = [f"{tid}({_find(d, tid)['status']})" for tid in ids if _find(d, tid)["status"] != "verifying"]
            if bad:
                sys.exit(f"Judge verdicts can only be recorded on verifying tasks: {', '.join(bad)}")
            for tid in ids:
                t = _find(d, tid)
                t["judge"] = {"verdict": verdict, "report": a.report, "at": _now()}
                if verdict == "rework":
                    t["status"] = "rework"
                t.setdefault("history", []).append({"at": _now(), "status": t["status"], "commit": None,
                                                    "note": f"Judge {verdict}: {a.report}" + (f"；{a.note}" if a.note else "")})
        print(f"{a.task}: judge {verdict}")


if __name__ == "__main__":
    main()
