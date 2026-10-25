"""formal.py 写 report.json 时参考价缺失（NaN）的序列化（Delta，F1 Judge r2 的后端遗留）.

问题：build() 在参考价缺失时给委托写 ref_close = NaN、est_value = None；原来 json.dumps(default=str) 写出非法的 JSON
字面量 NaN，api_server 用 json.loads 读回后交给 Starlette 的 JSONResponse（allow_nan=False），/api/formal/{d} 整个 500。
修复只改序列化（json_safe + allow_nan=False），不改任何计算；render() 仍用内存里的 rep。离线，不读数据湖。
"""
from __future__ import annotations

import json
import math

import numpy as np
import pytest
from fastapi.responses import JSONResponse

from quantmind.line_a import formal


def _rep(px):
    return {"as_of": "2026-10-23", "mode": "preview", "next_rebalance": "2026-10-28",
            "tiers": {"aum_1e5": {"aum": 1e5, "top_n": 10, "boards": ["MAIN", "CHINEXT"], "equity": 1e5, "cash": 1e5,
                                  "return_since_start": 0.0, "pool_ew_since_start": np.float64("nan"),
                                  "holdings": [],
                                  "orders_next_open": [
                                      {"side": "buy", "ticker": "600000.SH", "name": "浦发银行", "board": "主板",
                                       "est_shares": 0.0, "ref_close": px, "est_value": None if px != px else 0.0,
                                       "rank_in_target": 1, "decided": "2026-10-23"},
                                      {"side": "buy", "ticker": "000001.SZ", "name": "平安银行", "board": "主板",
                                       "est_shares": 800.0, "ref_close": 11.25, "est_value": 9000.0,
                                       "rank_in_target": 2, "decided": "2026-10-23"}]}}}


def test_json_safe_replaces_non_finite_and_keeps_the_rest():
    x = {"a": float("nan"), "b": [1.5, float("inf"), -float("inf"), np.float64("nan"), np.float32("nan"), np.float32(2.5)],
         "c": {"d": 0.0, "e": None, "f": "NaN", "g": 3, "h": True, "i": (1, float("nan"))}}
    y = formal.json_safe(x)
    assert y["a"] is None
    assert y["b"][0] == 1.5 and y["b"][1] is None and y["b"][2] is None and y["b"][3] is None and y["b"][4] is None
    assert y["b"][5] == pytest.approx(2.5) and isinstance(y["b"][5], float)
    assert y["c"] == {"d": 0.0, "e": None, "f": "NaN", "g": 3, "h": True, "i": [1, None]}   # 字符串 "NaN" 不动
    json.dumps(y, allow_nan=False)                                                         # 不再有 NaN


def test_old_serialization_breaks_the_api_and_new_one_does_not():
    rep = _rep(float("nan"))
    old = json.loads(json.dumps(rep, ensure_ascii=False, indent=1, default=str))           # 修复前的写法
    with pytest.raises(ValueError):
        JSONResponse(old)                                                                   # Starlette allow_nan=False → 500
    new_txt = json.dumps(formal.json_safe(rep), ensure_ascii=False, indent=1, default=str, allow_nan=False)
    assert "NaN" not in new_txt
    new = json.loads(new_txt)
    body = json.loads(JSONResponse(new).body)
    o = body["tiers"]["aum_1e5"]["orders_next_open"]
    assert o[0]["ref_close"] is None and o[0]["est_value"] is None and o[0]["est_shares"] == 0.0
    assert o[1] == rep["tiers"]["aum_1e5"]["orders_next_open"][1]                           # 正常委托原样
    assert body["tiers"]["aum_1e5"]["pool_ew_since_start"] is None


def test_json_safe_does_not_mutate_the_in_memory_report():
    rep = _rep(float("nan"))
    formal.json_safe(rep)
    assert math.isnan(rep["tiers"]["aum_1e5"]["orders_next_open"][0]["ref_close"])         # render() 用的 rep 不变


def test_main_writes_valid_json(tmp_path, monkeypatch):
    rep = _rep(float("nan"))
    monkeypatch.setattr(formal, "load_cfg", lambda p=formal.CFG: {"enabled": True, "output": {"windows_dir": str(tmp_path / "win")}})
    monkeypatch.setattr(formal, "build", lambda data_root, out_root, as_of, cfg: rep)
    monkeypatch.setattr(formal, "render", lambda r, out_root: "# md")
    monkeypatch.setattr("sys.argv", ["formal", "--as-of", "2026-10-23", "--data-root", str(tmp_path), "--out-root", str(tmp_path / "out")])
    formal.main()
    txt = (tmp_path / "out" / "formal" / "2026-10-23" / "report.json").read_text(encoding="utf-8")
    assert "NaN" not in txt
    got = json.loads(txt)
    assert got["tiers"]["aum_1e5"]["orders_next_open"][0]["ref_close"] is None
    JSONResponse(got)                                                                       # 能被 API 原样返回
    assert (tmp_path / "out" / "formal" / "2026-10-23" / "report.md").read_text(encoding="utf-8") == "# md"
