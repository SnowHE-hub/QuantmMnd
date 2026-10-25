"""赛马的取数（quantmind/v2/arena/data.py）与 T-052 的 sim_data 逐行一致：
data.ens_scores 先把各族逐日预测收窄到决策网格日再做排名平均，结果必须与 sim_data.ens_scores 完全相同
（20 日、63 日；T-052 的窗口起点，含冻结日之后的每日 F3）。数据不在就跳过。
全历史上的同样核对与耗时 / 内存对比记在 docs/v2/arena.md（一次性脚本，太慢不放进单元测试）。
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

PREDS = Path("/home/lenovo/projects/quantmind/data/gpu_v1/preds")


@pytest.mark.timeout(900)
@pytest.mark.parametrize("h", ["20d", "63d"])
def test_ens_scores_identical_to_t052_loader(h):
    if not (PREDS / f"xgb_{h}").exists():
        pytest.skip("T-030 fold predictions not available")
    from quantmind.v2.arena.data import ens_scores, sim_data
    from quantmind.v2.arena.engine import t052_windows
    start = min(s for s, _ in t052_windows().values())
    a, ia = ens_scores(h, start)
    b, ib = sim_data().ens_scores(h, start)
    key = ["as_of", "ticker"]
    a = a.sort_values(key, kind="mergesort").reset_index(drop=True)
    b = b.sort_values(key, kind="mergesort").reset_index(drop=True)
    assert len(a) > 0 and a["as_of"].nunique() == b["as_of"].nunique()
    pd.testing.assert_frame_equal(a[key + ["score"]], b[key + ["score"]], check_exact=True)
    assert ia == ib
