"""F3 分数留档的命令行入口：给还没留档的周频 as_of 记 sha256。只哈希文件，不算标签，已有留档不动.

用法：PYTHONPATH=<repo> python scripts/v2/f3_manifest.py [--root ...]
产物：data/line_a_v2/v2/forward_f3/<as_of>.json
"""
from __future__ import annotations

import argparse
from pathlib import Path

from quantmind.v2.forward.ens_eval import DEFAULT_ROOT
from quantmind.v2.forward.f3_manifest import check, record, status_lines


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    a = ap.parse_args()
    for p in record(a.root):
        print(p)
    print("\n".join(status_lines(check(a.root))))


if __name__ == "__main__":
    main()
