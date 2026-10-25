"""四维评分 / 市场态势只读接口：经 api_server 自动挂载（TestClient，不占端口）；输入校验、404、数值与产物文件一致。"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient

    from quantmind.line_a.api_server import app
    return TestClient(app)


def _built_scores():
    from quantmind.v2.pillars.score import scores_dir
    d = scores_dir()
    fs = sorted(p for p in d.glob("2*.parquet") if not p.name.endswith(".veto.parquet")) if d.exists() else []
    return fs


def test_mounted(client):
    r = client.get("/api/v2/health").json()
    assert r["mounted"].get("pillars") == "ok", r


def test_router_is_read_only():
    from quantmind.v2.api.pillars import router
    for r in router.routes:
        assert r.path.startswith("/api/v2/") and set(r.methods) <= {"GET", "HEAD"}, (r.path, r.methods)


def test_input_validation(client):
    assert client.get("/api/v2/pillars/2024-13-45").status_code == 400
    assert client.get("/api/v2/pillars/20240628").status_code == 400
    assert client.get("/api/v2/pillars/2024-06-28?tickers=rm%20-rf").status_code == 400
    assert client.get("/api/v2/pillars/2024-06-28?sort=evil").status_code == 400
    assert client.get("/api/v2/pillars/2024-06-28/abc").status_code == 400
    assert client.get("/api/v2/regime/2024-6-1").status_code == 400
    assert client.get("/api/v2/regime/history?start=bad").status_code == 400
    assert client.get("/api/v2/regime/2024-13-45").status_code == 400            # 正则放过的非法月日（Judge：原来 500）
    assert client.get("/api/v2/regime/history?start=2024-13-45").status_code == 400
    assert client.get("/api/v2/regime/history?end=2024-02-30").status_code == 400


def test_missing_returns_404(client):
    assert client.get("/api/v2/pillars/2001-01-05").status_code == 404
    assert client.get("/api/v2/pillars/2001-01-05/000001.SZ").status_code == 404


@pytest.mark.skipif(not _built_scores(), reason="no built scores")
def test_day_endpoint_matches_file(client):
    p = _built_scores()[-1]
    d = p.stem
    sc = pd.read_parquet(p)
    r = client.get(f"/api/v2/pillars/{d}?top=20").json()
    assert r["as_of"] == d and r["n"] == 20 and "占位" in r["composite_label"]
    comp = [x["composite_eqw"] for x in r["rows"]]
    assert comp == sorted(comp, key=lambda v: -np.inf if v is None else v, reverse=True)
    for x in r["rows"][:5]:
        row = sc.loc[x["ticker"]]
        for k in ("score_fundamental", "score_events", "score_flow", "score_price", "composite_eqw"):
            v = row[k]
            assert (x[k] is None and pd.isna(v)) or x[k] == pytest.approx(float(v))
        assert x["drivers_price"] is None or isinstance(x["drivers_price"], list)
    t = r["rows"][0]["ticker"]
    one = client.get(f"/api/v2/pillars/{d}?tickers={t},000000.SZ").json()
    assert [x["ticker"] for x in one["rows"]] == [t] and one["missing"] == ["000000.SZ"]
    assert client.get("/api/v2/pillars/latest").json()["as_of"] == _built_scores()[-1].stem


@pytest.mark.skipif(not _built_scores(), reason="no built scores")
def test_ticker_endpoint(client):
    from quantmind.v2.pillars.features import SPECS, features_dir
    p = _built_scores()[-1]
    d = p.stem
    sc = pd.read_parquet(p)
    feat = pd.read_parquet(features_dir() / f"{d}.parquet")
    vetoed = sc.index[sc["veto"]]
    t = vetoed[0] if len(vetoed) else sc.index[sc["in_pool"]][0]
    r = client.get(f"/api/v2/pillars/{d}/{t}").json()
    assert r["ticker"] == t and set(r["pillars"]) == {"fundamental", "events", "flow", "price"}
    assert sum(len(v["features"]) for v in r["pillars"].values()) == len(SPECS)
    for v in r["pillars"].values():
        for f in v["features"]:
            assert f["definition"] and f["unit"] and f["pit"]
            fv = feat.loc[t, f["name"]]
            if isinstance(f["value"], float):
                assert f["value"] == pytest.approx(float(fv))
    if len(vetoed):
        assert r["veto"]["hits"], r["veto"]
        for ids in r["veto"]["hits"].values():
            assert all(i.startswith(("cninfo:ann:", "tushare:")) for i in ids)
    assert client.get(f"/api/v2/pillars/{d}/999999.SH").status_code == 404


def _built_regime():
    from quantmind.v2.regime import load_cfg, out_dir
    d = out_dir(load_cfg())
    return sorted(d.glob("regime_2*.parquet")) if d.exists() else []


@pytest.mark.skipif(not _built_regime(), reason="no built regime labels")
def test_regime_endpoints(client):
    lab = pd.read_parquet(_built_regime()[-1])
    last = lab.index[-1]
    r = client.get("/api/v2/regime/latest").json()
    assert r["date"] == str(last.date()) and r["state"] == lab["state"].iloc[-1]
    assert set(r["rule_hits"]) == {c[4:] for c in lab.columns if c.startswith("hit_")}
    d = lab.index[len(lab) // 2]
    r = client.get(f"/api/v2/regime/{d.date()}").json()
    assert r["state"] == lab.loc[d, "state"] and r["days_in_state"] == int(lab.loc[d, "days_in_state"])
    assert client.get("/api/v2/regime/2024-02-10").status_code == 404           # 春节休市
    h = client.get("/api/v2/regime/history?start=2024-01-01&end=2024-03-31").json()
    x = lab.loc["2024-01-01":"2024-03-31"]
    assert h["n"] == len(x) and [row["state"] for row in h["rows"]] == x["state"].tolist()
    assert sum(s["days"] for s in h["spells"]) == len(x)
    json.dumps(h)
