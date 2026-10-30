"""竞技场每日增量（quantmind/v2/arena/daily.py），离线、临时目录、合成行情（引擎真跑）：
1. 前置没完成（没有 daily_v2 清单，或清单 rc ≠ 0）→ rc 3，什么也不写；
2. 第一次（D = 参照的最后一天）与 G3 式参照逐日一致 → 写 navs / 排行榜 / 清单；同一天再跑 → identical（幂等）；
3. 延长一天：参照换成前一天的日增量输出，前缀逐日一致，排行榜更新到新的 D；
4. 与已有区间不一致 → rc 1，只写冲突副本，参照不动；输入缺失 → 软失败，清单里记错误。
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd
from test_arena_engine import DAYS, _px

from quantmind.line_a.sim_account import Market
from quantmind.v2.arena import daily
from quantmind.v2.arena.data import ArenaData
from quantmind.v2.arena.engine import run_config
from quantmind.v2.arena.matrix import ArenaConfig

NAMES = ["600001.SH", "600002.SH", "600003.SH"]
CFGS = [ArenaConfig("L", "ENS", x, 100_000, 10, 4, 0, "main+chinext") for x in ("X0", "X1")]
D1, D2 = DAYS[-2], DAYS[-1]


def _px_all():
    rng = np.random.default_rng(4)
    return _px({t: {"close": list(np.round(10 * np.cumprod(1 + rng.normal(0, 0.03, len(DAYS))), 2))} for t in NAMES})


def _sc():
    return pd.DataFrame([{"as_of": DAYS[i], "ticker": t, "score": float(len(NAMES) - k)} for i in range(0, len(DAYS), 5)
                         for k, t in enumerate(NAMES)])


def loader(d):
    px = _px_all()
    px = px[px["trade_date"] <= d]
    s = _sc()
    return ArenaData(Market(px, DAYS[0], d), {"ENS20": s, "ENS63": s, "RIDGE20": s}), {"synthetic": True}


def _setup(tmp_path, rc=0):
    dv2 = tmp_path / "v2daily"
    for d in (D1, D2):
        (dv2 / str(d.date())).mkdir(parents=True)
        (dv2 / str(d.date()) / "manifest_20261026T000000.json").write_text(json.dumps({"rc": rc}), encoding="utf-8")
    mdir = tmp_path / "matrix" / "20261025T222720"                     # G3 式参照：数据到 D1 的运行
    data, _ = loader(D1)
    for c in CFGS:
        (mdir / c.key).mkdir(parents=True)
        run_config(c, data, check=False)["result"]["nav"].to_parquet(mdir / c.key / "nav.parquet")
    return {"daily_root": dv2, "matrix_dir": mdir, "root": tmp_path / "out", "configs": CFGS, "loader": loader,
            "log": lambda *a: None}


def _man(root, d):
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((root / str(d.date())).glob("manifest_*.json"))]


def test_precondition_not_met_writes_nothing(tmp_path):
    kw = _setup(tmp_path, rc=1)
    assert daily.run_day(D1, **kw) == 3
    assert not kw["root"].exists()
    kw2 = _setup(tmp_path / "b") | {"daily_root": tmp_path / "nothing"}
    assert daily.run_day(D1, **kw2) == 3 and not kw2["root"].exists()


def test_first_run_matches_reference_and_is_idempotent(tmp_path):
    kw = _setup(tmp_path)
    assert daily.run_day(D1, **kw) == 0
    od = kw["root"] / str(D1.date())
    m = _man(kw["root"], D1)[-1]
    assert m["rc"] == 0 and m["steps"]["overlap"]["ok"] and m["steps"]["overlap"]["max_abs_diff"] == 0.0
    assert m["steps"]["overlap"]["reference"].startswith("matrix/") and m["steps"]["write"]["navs"] == "written"
    lb = json.loads((od / "leaderboard.json").read_text(encoding="utf-8"))
    assert lb["as_of"] == str(D1.date()) and lb["tiers"]["100000"]["rows"][0]["to"] == str(D1.date())
    assert daily.run_day(D1, **kw) == 0                                  # 同一天再跑
    m2 = _man(kw["root"], D1)
    assert len(m2) == 2 and m2[-1]["steps"]["write"] == {**m2[-1]["steps"]["write"], "navs": "identical", "leaderboard": "identical"}
    assert not list(od.glob("*conflict*"))


def test_extend_one_day_uses_previous_daily_output(tmp_path):
    kw = _setup(tmp_path)
    assert daily.run_day(D1, **kw) == 0
    assert daily.run_day(D2, **kw) == 0
    m = _man(kw["root"], D2)[-1]
    assert m["steps"]["overlap"]["reference"] == f"daily/{D1.date()}" and m["steps"]["overlap"]["ok"]
    n2 = pd.read_parquet(kw["root"] / str(D2.date()) / "navs.parquet")
    assert n2["date"].max() == D2 and n2.groupby("key").size().min() == len(DAYS)
    lb = json.loads((kw["root"] / str(D2.date()) / "leaderboard.json").read_text(encoding="utf-8"))
    assert lb["tiers"]["100000"]["rows"][0]["to"] == str(D2.date())


def test_mismatch_with_reference_keeps_both(tmp_path):
    kw = _setup(tmp_path)
    f = kw["matrix_dir"] / CFGS[0].key / "nav.parquet"
    nav = pd.read_parquet(f)
    nav.loc[nav.index[10], "equity"] += 1.0                               # 参照里改一个数
    nav.to_parquet(f)
    assert daily.run_day(D1, **kw) == 1
    od = kw["root"] / str(D1.date())
    m = _man(kw["root"], D1)[-1]
    assert m["steps"]["overlap"]["rc"] == 1 and "mismatch" in m["steps"]["overlap"]["error"]
    assert not (od / "navs.parquet").exists() and list(od.glob("navs.conflict-*.parquet"))
    assert pd.read_parquet(f).loc[nav.index[10], "equity"] == nav.loc[nav.index[10], "equity"]   # 参照不动


def test_missing_input_is_a_soft_failure(tmp_path):
    kw = _setup(tmp_path)

    def bad(d):
        raise FileNotFoundError("input missing: alpha_prices_panel_v6_x.parquet")
    assert daily.run_day(D1, **(kw | {"loader": bad})) == 1
    m = _man(kw["root"], D1)[-1]
    assert m["steps"]["load"]["rc"] == 1 and "input missing" in m["steps"]["load"]["error"] and set(m["steps"]) == {"load"}


def test_leaderboard_api_serves_latest_daily(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from quantmind.v2.api import arena as arena_api
    from quantmind.v2.api import include
    from quantmind.v2.arena import store
    monkeypatch.setattr(store, "OUT", tmp_path / "arena")
    app = FastAPI()
    include(app, arena_api.router)
    c = TestClient(app)
    j = c.get("/api/v2/arena/leaderboard", params={"source": "daily"}).json()
    assert j["tiers"] == {} and j["empty_reason"]                                  # 还没有每日增量
    kw = _setup(tmp_path) | {"root": tmp_path / "arena" / "daily"}
    assert daily.run_day(D1, **kw) == 0
    j = c.get("/api/v2/arena/leaderboard", params={"aum": 100000}).json()
    assert j["source"] == "daily" and j["as_of"] == str(D1.date()) and list(j["tiers"]) == ["100000"]
    assert c.get("/api/v2/arena/leaderboard", params={"source": "report"}).json()["source"] == "report"
    assert c.get("/api/v2/arena/leaderboard", params={"source": "x"}).status_code == 422


def test_leaderboard_configs_cover_the_a_block():
    cs = daily.leaderboard_configs()
    assert len(cs) == 640 and {c.window for c in cs} == {"L"} and {c.step for c in cs} == {4}
    assert len({(c.aum, c.style, c.exit) for c in cs}) == 160
