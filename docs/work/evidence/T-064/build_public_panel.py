"""T-064：公开日线（qlib 目录格式）→ 引擎长表 + 沪深 300 收盘，只到留出期之前。

用法：PYTHONPATH=. python docs/work/evidence/T-064/build_public_panel.py --qlib <含 calendars/ 与 features/ 的目录> --out <目录>
本次所用数据包的 sha256：3d90ff535eba8ce16ba46e257d2345ff886cd0d93da5a8a3a4aa6d596e90aa69（qlib_bin.tar.gz，日历到 2026-12-21）
有项目自己的 alpha_prices_panel_v6_*.parquet 时不需要这一步：run_nav.py 的 --prices 直接指向那份文件。
"""
from __future__ import annotations

import argparse
from pathlib import Path

from quantmind.research.a1min import market as mk
from quantmind.research.a1min.scores import sha256_file

START, END = "2019-06-03", "2025-06-30"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--qlib", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    files = {"prices_public_201906_202506.parquet": lambda: mk.panel_from_qlib(a.qlib, START, END),
             "csi300_201906_202506.parquet": lambda: mk.index_close_from_qlib(a.qlib, "sh000300", START, END).to_frame("close")}
    a.out.mkdir(parents=True, exist_ok=True)
    for name, make in files.items():
        if (a.out / name).exists():
            raise SystemExit(f"{name} 已存在，不覆盖")
        d = make()
        d.to_parquet(a.out / name)
        print(name, d.shape, sha256_file(a.out / name))


if __name__ == "__main__":
    main()
