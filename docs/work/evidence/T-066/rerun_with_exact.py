"""T-066：不改旧脚本，用涨跌停判断修正版的引擎重跑任何一个历史评估脚本。

做法：先把三个引擎类换成修正版，再原样执行目标脚本，所以输入、参数、成本、指标都与当时相同，只有涨跌停判断不同。
冻结文件不改，替换只在这一个进程里有效。目标脚本须以 ``from quantmind.execution.nav_*`` 的方式导入引擎（历史脚本都是）。

用法（仓库根目录；**输出路径一定要换成新的**，不要覆盖旧结果）：
  PYTHONPATH=. python docs/work/evidence/T-066/rerun_with_exact.py docs/work/evidence/T-030/eval_primary.py \
      ~/projects/quantmind 20d docs/work/evidence/T-066/T-030_20d_exact.json
先用同样的参数直接跑一遍旧脚本（输出也另存），确认能复现当时的数字，两份结果才能放在一起比。
"""
from __future__ import annotations

import runpy
import sys
from pathlib import Path

from quantmind.execution import nav_engine, nav_stratified, nav_turnover
from quantmind.execution.nav_exact import (
    ExactNavEngine,
    ExactStratifiedNavEngine,
    ExactTurnoverNavEngine,
)


def install() -> None:
    nav_engine.ExecutableNavEngine = ExactNavEngine
    nav_turnover.TurnoverControlledNavEngine = ExactTurnoverNavEngine
    nav_stratified.StratifiedNavEngine = ExactStratifiedNavEngine


def main(argv: list[str]) -> None:
    if not argv:
        raise SystemExit(__doc__)
    script = Path(argv[0]).resolve()
    install()
    sys.argv = [str(script), *argv[1:]]
    sys.path.insert(0, str(script.parent))                    # 与直接运行脚本时相同：能导入同目录的模块
    print(f"[rerun_with_exact] 用修正版引擎执行 {script.name} {' '.join(argv[1:])}", flush=True)
    runpy.run_path(str(script), run_name="__main__")


if __name__ == "__main__":
    main(sys.argv[1:])
