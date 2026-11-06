"""健康检查的一节：ENS 前瞻 IC 和净超额（预登记 docs/v2/prereg/M1_ens_forward_verdict.md）.

只读。到期才显示，写清段数；标签没到期时不读价格。F3 分数缺留档或留档后变化时告警。用法：PYTHONPATH=<repo> python scripts/v2/ens_forward_status.py [--root ...] [--json]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from quantmind.v2.forward import f3_manifest
from quantmind.v2.forward.ens_eval import DEFAULT_ROOT, evaluate, status_lines


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    for name in ("ENS20", "ENS63"):
        try:
            r = evaluate(a.root, name)
        except Exception as e:  # noqa: BLE001  健康检查不能因为这一节中断
            print(f"   {name}：计算失败（{type(e).__name__}：{str(e)[:120]}）")
            continue
        print(json.dumps(r, ensure_ascii=False, default=str) if a.json else "\n".join(status_lines(r)))
    try:
        print("\n".join(f3_manifest.status_lines(f3_manifest.check(a.root))))
    except Exception as e:  # noqa: BLE001  留档检查本身失败也要显示出来，不能当成没问题
        print(f"   告警：F3 留档检查失败（{type(e).__name__}：{str(e)[:120]}）")


if __name__ == "__main__":
    main()
