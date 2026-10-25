"""共享模块 quantmind.v2.pit_fundamentals 与 arena 现有实现（quantmind.v2.arena.data.pit_fundamentals）逐位相同。
arena 切到共享模块之前，这条测试保证两者是同一套 T-039「PIT 规则 v1a」。"""
from __future__ import annotations

import pandas as pd
import pytest

from quantmind.v2.pit_fundamentals import ROOT

HAVE = (ROOT / "data/lake_pit/fina_indicator.parquet").exists()


# 每次调用要对账约 26 万行（空闲机器约 15 秒），比较需要调用 4 次；有显卡训练时 CPU 被抢，所以放宽到 300 秒
@pytest.mark.timeout(300)
@pytest.mark.skipif(not HAVE, reason="no lake_pit")
@pytest.mark.parametrize("cols", [None, ("roe", "grossprofit_margin", "debt_to_assets", "or_yoy", "netprofit_yoy")])
def test_shared_module_equals_arena(cols):
    from quantmind.v2 import pit_fundamentals as shared
    from quantmind.v2.arena import data as arena
    kw = {} if cols is None else {"cols": cols}
    a, ia = shared.pit_fundamentals(**kw)
    b, ib = arena.pit_fundamentals(**kw)
    pd.testing.assert_frame_equal(a, b, check_exact=True)
    assert ia == ib
    assert shared.FUND_COLS == arena.FUND_COLS
