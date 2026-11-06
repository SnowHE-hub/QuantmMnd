"""健康检查的一节：ENS 前瞻 IC 和净超额（预登记 docs/v2/prereg/M1_ens_forward_verdict.md）.

只读。到期才显示，写清段数；标签没到期时不读价格。用法：PYTHONPATH=<repo> python scripts/v2/ens_forward_status.py [--root ...] [--json]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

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


if __name__ == "__main__":
    main()
