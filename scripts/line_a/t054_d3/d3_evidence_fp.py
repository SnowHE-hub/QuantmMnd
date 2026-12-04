"""scripts/line_a/t054_d3/d3_evidence_fp.py — 留出集 9 的证据指纹快照（不调用任何模型）.

数据湖每天在更新。R9 今天跑、本机各臂过几天才跑，同一案例两次拿到的证据可能不同（T-054 U16 变更 (c) 说的证据漂移）。
这里对留出集 9 的每个案例，按本机各臂的口径（A1 单次调用、v3、紧凑证据视图）重建证据包，记下 sha256(canonical(evidence))。
R9 当天跑一次（快照 A）；本机评测时各臂的 runs/*.json 里自带证据包，d3_verdict.py 用它与快照 A 比。

用法：PYTHONPATH=. python scripts/line_a/t054_d3/d3_evidence_fp.py --lake <lake> --out <json> [--check-run <runs/*.json>]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))
KEYS = REPO / "docs/work/evidence/T-054/d3/holdout9_cases.json"


def fp_of(evidence: dict) -> str:
    from quantmind.line_a.harness.llm import canonical
    return hashlib.sha256(canonical(evidence).encode("utf-8")).hexdigest()


def compact_evidence(lake: Path, ticker: str, as_of: str) -> dict:
    """与 run_slice(A1, single=True, v3=True, structured_a1=True, aids ⊇ {compact}) 存进 runs/*.json 的 evidence 相同的构造。"""
    from quantmind.line_a.harness import slices
    from quantmind.line_a.harness.tools_more import ResearchTools
    dt = ResearchTools(lake, as_of)
    dt.display_amounts = True
    spec = slices.role_spec("A1", dt, ticker)
    _, pre = slices._single_call_task(spec, ticker, dt.as_of, slices.V3_NOTE, compact=True)
    ev = dict(pre)
    ev.update(getattr(dt, "side_evidence", {}))
    return ev


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lake", type=Path, required=True)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--check-run", type=Path, help="拿一个已有的 runs/*.json（开发集冒烟，非留出集）核对本脚本的构造与 run_slice 存的 evidence 相同")
    a = ap.parse_args()
    if a.check_run:
        d = json.loads(a.check_run.read_text(encoding="utf-8"))
        mine = compact_evidence(a.lake, d["ticker"], d["as_of"])
        same = fp_of(mine) == fp_of(d["evidence"])
        print(json.dumps({"check_run": a.check_run.name, "same_fingerprint": same, "n_records_mine": len(mine),
                          "n_records_run": len(d["evidence"]),
                          "ids_only_mine": len(set(mine) - set(d["evidence"])), "ids_only_run": len(set(d["evidence"]) - set(mine)),
                          "ids_differ": sum(1 for k in set(mine) & set(d["evidence"])
                                            if fp_of({"x": mine[k]}) != fp_of({"x": d["evidence"][k]}))}))
        return
    cases = json.loads(KEYS.read_text(encoding="utf-8"))
    fps = {}
    for i, c in enumerate(cases):
        ev = compact_evidence(a.lake, c["ticker"], c["as_of"])
        fps[c["case_id"]] = {"evidence_sha256": fp_of(ev), "n_records": len(ev)}
        if i % 20 == 0:
            print(i, c["case_id"], len(ev), flush=True)
    out = {"set": "holdout9", "view": "A1 single v3 compact", "n": len(fps),
           "keys_sha256": hashlib.sha256(KEYS.read_bytes()).hexdigest(),
           "built_utc": datetime.now(UTC).isoformat(timespec="seconds"), "cases": fps}
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("wrote", a.out, "n", len(fps))


if __name__ == "__main__":
    main()
