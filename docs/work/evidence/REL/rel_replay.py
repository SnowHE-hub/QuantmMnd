"""docs/work/evidence/REL/rel_replay.py — 一次性分析：用历史 status 与 cron.log 回放新规则（只读）.

对每个交易日回答三件事：实际发生了什么；新规则怎么判；装不装 30 1 * * * 重试各能救回多少。
status 只记到"哪一步停了"，事件接口的细节已被重跑覆盖（这正是要修的问题之一），所以少量事实写在 FACTS 里，并注明来源。
用法：python docs/work/evidence/REL/rel_replay.py [--log-dir DIR] [--events-dir DIR] [--start D] [--end D] [--json OUT]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "scripts/line_a"))
import rel_gate as gate  # noqa: E402

# 人工核对过的事实。boot = last -x / journalctl --list-boots；intermittent = 再跑一次有望成功的原因（网络、重启），不是内存或脚本问题。
FACTS = {
    "2026-10-21": {"retry_helps": False, "cause": "首日：00:34 lake 中断（原因已不可查），05:02 起人工重跑时 events_cmp、prices、qlib_dump 依次失败，改内存上限和 Arrow 合并后才过"},
    "2026-10-26": {"retry_helps": True, "cause": "boot：10-27 01:29 系统重启杀掉单元（fin_queues 中途），重启后机器在线"},
    "2026-10-27": {"cause": "research 中途 04:24 用户总线断开（Failed to query unit state），formal、ledger 没跑，但 cron 记了 done"},
    "2026-11-05": {"retry_helps": True, "cause": "boot：11-06 00:30:46 系统重启杀掉单元，00:37 起机器在线，实际 03:25 才补跑"},
    "2026-11-06": {"retry_helps": True, "events_failed": ["stk_holdernumber"],
                   "cause": "stk_holdernumber 202610 分块 Read timed out（来源：主控记录；02:18 重跑已覆盖检查点和日志）"},
}
TS = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}")


def expected(end: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """这一天的脚本里应该有的尾部步骤和软数据步骤（git log：研究 10-23 加入，formal / ledger 10-24 加入）。"""
    tail = () if end < "2026-10-23" else (("research",) if end == "2026-10-23" else ("research", "formal", "ledger"))
    data = ("fin_queues", "index_extra") if end < "2026-10-23" else gate.SOFT_DATA_STEPS
    return tail, data


def first_attempt(text: str) -> dict:
    """第一轮尝试（到第二次出现 lake start / lake skip 为止）的结果。"""
    lines, seen, out = text.splitlines(), 0, []
    for ln in lines:
        if ln.startswith(("lake start", "lake skip")):
            seen += 1
            if seen == 2:
                break
        out.append(ln)
    st = gate.parse_status("\n".join(out))
    if st["all_done"]:
        return {"ok": True}
    running = [n for n, s in st["steps"].items() if s["state"] == "running"]
    failed = [n for n, s in st["steps"].items() if s["state"] == "exit" and s["rc"]]
    ts = [m.group(0) for ln in out if (m := TS.search(ln))]
    return {"ok": False, "step": (failed or running or ["?"])[-1], "killed": bool(running) and not failed, "at": ts[-1] if ts else None}


def failed_at(end: str, cron: str) -> str | None:
    return next(iter(re.findall(rf"^(\S+ \S+) FAILED {end}\b", cron, re.M)), None)


def replay_day(end: str, text: str | None, cron: str) -> dict:
    fact = FACTS.get(end, {})
    done_at = next(iter(re.findall(rf"^(\S+ \S+) done {end}$", cron, re.M)), None)
    if text is None:
        return {"end": end, "actual": "没有运行", "new_rule": "没有运行", "no_cron": "救不了", "with_cron": "救不了",
                "note": "00:30 机器不在线（cron.log 没有这一天）；日任务和账本由下一次运行的 (LAST, END] 补上"}
    tail, data = expected(end)
    r = gate.evaluate(text, None, tail=tail, data_steps=data)
    fa = first_attempt(text)
    actual = f"done {done_at}" if done_at else ("ALL DONE（status）" if r["kind"] != "failed" else "没有 done")
    if fa["ok"]:
        if r["kind"] == "full":
            return {"end": end, "actual": actual, "new_rule": "full", "no_cron": "不需要", "with_cron": "不需要",
                    "note": "; ".join(r.get("notes", []))}
        return {"end": end, "actual": actual, "new_rule": f"{r['kind']}（不再记成全部成功）：{r['detail']}", "no_cron": "判定变诚实，产物救不回",
                "with_cron": "救不回：01:30 时主运行还没到这一步", "note": fact.get("cause", "")}
    tier = gate.STEP_TIERS.get("day" if fa["step"].startswith("day_") else fa["step"], ("hard", ""))[0]
    how = "杀掉" if fa["killed"] else "失败"
    first = f"第一轮在 {fa['step']} {how}（{failed_at(end, cron) or fa['at']}）"
    apis = fact.get("events_failed", [])
    soft = fa["step"] == "events" and apis and all(gate.API_TIERS[a][0] == gate.STALE for a in apis)
    if soft:
        rule = f"partial：{','.join(apis)} 陈旧，其余接口和下游继续"
        no_cron = "救回（软失败当晚继续，无人值守）"
    else:
        rule = f"{first}，仍是 FAILED（{'整个单元被杀，分级帮不上' if fa['killed'] else tier}）"
        no_cron = "救不回：等下一次 00:30 补"
    if fact.get("retry_helps"):
        with_cron = no_cron if soft else "救回（01:30 从停的那一步续跑）"
    elif "retry_helps" in fact:
        with_cron = "救不回：重试同样失败"
    else:
        with_cron = "未知"
    return {"end": end, "actual": f"{first}；最终 {actual}", "new_rule": rule, "no_cron": no_cron, "with_cron": with_cron,
            "note": fact.get("cause", "")}


def replay(log_dir: Path, days: list[str]) -> list[dict]:
    cp = log_dir / "cron.log"
    cron = cp.read_text(encoding="utf-8", errors="replace") if cp.exists() else ""
    rows = []
    for d in days:
        st = log_dir / gate.ymd(d) / "status"
        rows.append(replay_day(d, st.read_text(encoding="utf-8", errors="replace") if st.exists() else None, cron))
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--log-dir", type=Path, default=Path("/home/lenovo/t030_scratch/logs/daily"))
    ap.add_argument("--events-dir", type=Path, default=Path("/home/lenovo/projects/quantmind/data/lake/events"))
    ap.add_argument("--start", default="2026-10-21")
    ap.add_argument("--end", default="2026-11-06")
    ap.add_argument("--json", type=Path)
    a = ap.parse_args()
    days = [d for d in gate.trade_days(a.events_dir) if a.start <= d <= a.end]
    rows = replay(a.log_dir, days)
    for r in rows:
        print(f"{r['end']} | {r['actual']} | {r['new_rule']} | 无重试：{r['no_cron']} | 有重试：{r['with_cron']} | {r['note']}")
    if a.json:
        a.json.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
