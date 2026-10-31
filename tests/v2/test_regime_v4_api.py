"""U4 regime-v4 只读接口：影子 / 待验证标记、叠加层、404 / 400（合成产物写在临时目录，不读正式产物）。"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from quantmind.v2.api import include
from quantmind.v2.api import regime_v4 as api
from quantmind.v2.pillars.common import LAKE, Calendar
from quantmind.v2.regime_v4 import classify as cl
from quantmind.v2.regime_v4 import load_cfg

pytestmark = pytest.mark.skipif(not (LAKE / "trade_cal_sse.parquet").exists(), reason="needs the trading calendar")
CFG = load_cfg()


def _labels(days: pd.DatetimeIndex) -> pd.DataFrame:
    base = {"limit_down_hard_share": 0.001, "csi_all_vs_ma20": 0.01, "funding_tight": np.nan, "csi_all_ret_10d": 0.0,
            "above_ma20_share": 0.45, "breadth_collapse_3in5": 0.0, "hs300_vol_pct3y": 0.5, "hs300_vs_ma60": -0.01,
            "csi_all_vs_ma60": -0.01, "csi_all_ret_20d": 0.0, "ew_ret_20d": 0.0, "max_ret_20d_v4": 0.0, "amount_ratio": 0.9,
            "dr001": 1.3, "policy_anchor": "7D", "idx_break_sse_method": 0, "amount_yi": 15000.0}
    m = pd.DataFrame(dict(base), index=days)
    m.index.name = "trade_date"
    m.iloc[-3:, m.columns.get_loc("breadth_collapse_3in5")] = 1.0
    return cl.classify(m, CFG)


@pytest.fixture
def client(tmp_path):
    cal = Calendar.load()
    days = cal.between("2026-09-01", "2026-10-30")
    lab = _labels(days)
    lab.to_parquet(tmp_path / f"regime_v4_{days[-1].date()}.parquet")
    d_next = cal.shift(days[-1], 1)
    pd.DataFrame([{"decision_date": d_next, "as_of": days[-1], "ext_shock": 1.0, "supply_pressure": 0.0,
                   "risk_appetite_low": np.nan, "overlay_state": "structural_stampede", "backfilled": False, "status": "待验证"}]
                 ).to_parquet(tmp_path / f"overlay_v4_{d_next.date()}.parquet")
    app = FastAPI()
    include(app, api.router)
    store = api.Store(root=tmp_path, v3_root=tmp_path / "nov3")
    app.dependency_overrides[api.get_store] = lambda: store
    return TestClient(app), days, d_next


def test_day_latest_shadow_and_pending(client):
    c, days, d_next = client
    r = c.get("/api/v2/regime-v4/latest")
    assert r.status_code == 200
    j = r.json()
    assert j["shadow"] is True and j["status"] == "影子运行 · 待验证"
    assert j["as_of"] == str(days[-1].date())
    assert j["state"] == "structural_stampede" and j["shadow_routing"]["exposure_cap_shadow"] == 0.4
    assert j["shadow_routing"]["a5_weight_state"] == "high_vol_defense" and j["shadow_routing"]["status"] == "待验证"
    assert "NA" in j["funding"]["note"]
    ov = j["overlay"]
    assert ov["decision_date"] == str(d_next.date()) and ov["status"] == "待验证" and ov["source"] == "live"
    assert all(p["status"] == "待验证" for p in ov["pending_features"])
    assert j["v3_same_day"] is None


def test_day_errors(client):
    c, days, _ = client
    assert c.get("/api/v2/regime-v4/2026-13-01").status_code in (400, 404)
    assert c.get("/api/v2/regime-v4/abc").status_code == 400
    assert c.get("/api/v2/regime-v4/2026-10-31").status_code == 404        # 周六：不在标注里
    assert c.get(f"/api/v2/regime-v4/{days[5].date()}").json()["overlay"] is None


def test_meta_and_history(client):
    c, days, _ = client
    m = c.get("/api/v2/regime-v4/meta").json()
    assert m["shadow"] is True and m["rule_version"] == CFG["rule_version"]
    assert [s["id"] for s in m["states"]][:2] == ["liquidity_crisis", "structural_stampede"]
    assert all(p["status"] == "待验证" for p in m["pending_features"])
    assert any(r["anchor"] == "ON" for r in m["policy_rate_table"])
    assert m["gate_progress"]["need_days"] == 250 and m["gate_progress"]["need_switches"] == 12
    h = c.get("/api/v2/regime-v4/history", params={"start": "2026-10-01"}).json()
    assert h["n"] == len(days[days >= pd.Timestamp("2026-10-01")]) and h["rows"][-1]["state"] == "structural_stampede"
    assert c.get("/api/v2/regime-v4/history", params={"start": "x"}).status_code == 400
    assert c.get("/api/v2/regime-v4/history", params={"start": "2026-13-45"}).status_code == 400    # 过了正则但不是合法日期
    assert c.get("/api/v2/regime-v4/history", params={"end": "2026-02-30"}).status_code == 400


def test_no_writes():
    assert all(getattr(r, "methods", {"GET"}) <= {"GET", "HEAD"} for r in api.router.routes)
