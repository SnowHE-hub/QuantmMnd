"""纸面账户对照的命令行入口（只读账本，写旁路文件）.

用法：PYTHONPATH=<repo> python scripts/v2/paper_control.py [--as-of 2026-11-05] [--root ...]
不带 --as-of 时用账本当前日期。产物：data/line_a_v2/v2/paper_control/<as_of>/paper_control.{json,md}
"""
from __future__ import annotations

import argparse
from pathlib import Path

from quantmind.v2.forward.ens_eval import DEFAULT_ROOT
from quantmind.v2.forward.paper_control import build, write_sidecar


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    ap.add_argument("--as-of", default=None)
    a = ap.parse_args()
    rep = build(a.root, a.as_of)
    for p in write_sidecar(rep, a.root / "data/line_a_v2/v2/paper_control"):
        print(p)
    for k, t in rep["tiers"].items():
        print(k, f"account {t['account_ret']:+.4f} control {t['control_ret']:+.4f} diff {t['account_minus_control']:+.4f}")


if __name__ == "__main__":
    main()
