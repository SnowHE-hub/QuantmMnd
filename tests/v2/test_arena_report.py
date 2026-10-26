"""G3 报告（quantmind/v2/arena/report.py）与报告接口，离线：在临时结果目录里用合成行情真跑引擎，按登记的 key 存成一个小批次：
1. 确认性（登记后改动 5）：K 块 10 万档 4 个相位 × {X0, X1}；共同日 < 750 → "无法进行可靠确认性推断"；把门槛调小后
   θ 与直接调用 paired_phase_diff 相同，判定按单侧 + Holm；其余三档缺运行 → 失效并列出缺的 key（p 记 1）；判定措辞规则单测；
2. 描述性：会计核对不通过的运行单列、不进统计；退出规则对 X0 按同相位配对；报告目录每次新建、不覆盖；
3. 近 20 日排行榜：4 个相位最近 20 个交易日净收益的平均、排序、只作展示的说明；
4. 接口 /confirmatory、/leaderboard、/report：报告之前返回空和原因，之后读到同样的数。
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.testclient import TestClient
from test_arena_engine import DAYS, _cfg, _path, _px

from quantmind.line_a.sim_account import Market
from quantmind.v2.api import arena as arena_api
from quantmind.v2.api import include
from quantmind.v2.arena import report, store
from quantmind.v2.arena.data import ArenaData
from quantmind.v2.arena.engine import ArenaSimulator, audit
from quantmind.v2.arena.exits import EXITS
from quantmind.v2.arena.matrix import TIERS, ArenaConfig
from quantmind.v2.arena.metrics import paired_phase_diff, run_metrics
from quantmind.v2.arena.phases import DOWN, UP
from quantmind.v2.arena.styles import STYLES

NAMES = ["600001.SH", "600002.SH", "600003.SH"]
LABELS = pd.DataFrame({"trend_csi1000": [UP] * 20 + [DOWN] * (len(DAYS) - 20)}, index=DAYS)


def _data():
    rng = np.random.default_rng(7)
    rows = {t: {"close": list(np.round(10 * np.cumprod(1 + rng.normal(0, 0.03, len(DAYS))), 2))} for t in NAMES}
    sc = pd.DataFrame([{"as_of": DAYS[i], "ticker": t, "score": float(len(NAMES) - k)} for i in range(4)
                       for k, t in enumerate(NAMES)])
    return ArenaData(Market(_px(rows), DAYS[0], DAYS[-1]), {"ENS20": sc})


def _save(batch, data, cfg: ArenaConfig, *, fail=False):
    sim = ArenaSimulator(data, _cfg(top_n=2, aum=float(cfg.aum)), style=STYLES[cfg.style], exit_policy=EXITS[cfg.exit],
                         start=DAYS[cfg.phase], end=DAYS[-1])
    r = sim.run()
    out = {"config": cfg.to_json(), "sim": sim, "result": r, "secs_sim": 0.0}
    out["ledger"] = audit(sim, r, {"account": cfg.key, "kind": "arena"})
    out["checks"] = dict(out["ledger"]["meta"]["checks"]) | ({"passed": False} if fail else {})
    store.save("matrix", batch, out, run_metrics(out, None, LABELS), {"code_commit": "testcommit"})
    return r


@pytest.fixture()
def batch(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "OUT", tmp_path)
    b = store.new_batch()
    data = _data()
    t = TIERS[100_000]
    for x in ("X0", "X1"):
        for p in range(4):
            _save(b, data, ArenaConfig("LE", "ENS", x, 100_000, t["primary_n"], 4, p, t["boards"]))
            _save(b, data, ArenaConfig("L", "ENS", x, 100_000, t["primary_n"], 4, p, t["boards"]))
    for p in range(4):
        _save(b, data, ArenaConfig("L", "DEF", "X0", 100_000, t["primary_n"], 4, p, t["boards"]), fail=(p == 3))
    (store.OUT / "matrix" / b / "run_info.json").write_text(json.dumps({"prereg_commit": "p" * 40}), encoding="utf-8")
    return b


FAST = {"n_boot": 999, "power_reps": 10}
MKT = pd.Series(np.random.default_rng(9).normal(0, 0.01, len(DAYS)), index=DAYS)
BUILD = {"mkt_returns": MKT, "phase_labels": LABELS, "conf_kw": FAST, "snapshot": False}


def test_confirmatory_rules(batch):
    runs = report.load_runs(batch)
    res = report.confirmatory(batch, runs, mkt=MKT, freeze=DAYS[30], **FAST)
    t = {r["id"]: r for r in res["tiers"]}
    assert t["C1"]["status"] == "无法进行可靠确认性推断" and "750" in str(t["C1"]["invalid_reason"])   # 覆盖完整性门槛
    for cid in ("C2", "C3", "C4"):
        assert t[cid]["status"] == "无法进行可靠确认性推断" and len(t[cid]["invalid_reason"]["missing_runs"]) == 8
    assert all(res["holm"][c]["p"] == 1.0 and not res["holm"][c]["reject"] for c in t)
    res2 = report.confirmatory(batch, runs, mkt=MKT, freeze=DAYS[30], min_days=10, **FAST)
    c1 = {r["id"]: r for r in res2["tiers"]}["C1"]
    keys = c1["keys"]
    direct = paired_phase_diff([report.nav(batch, k) for k in keys["X1"]], [report.nav(batch, k) for k in keys["X0"]], 1e5)
    assert c1["main"]["theta"] == pytest.approx(direct["ann_mean_diff"]) and c1["main"]["n_days"] == direct["n_days"]
    assert c1["holm"]["threshold"] == 0.0125 and c1["holm"]["rank"] == 1               # 其余三档 p 记 1
    assert c1["status"] in ("检测到正向差异（执行稳健性未完成）", "未检测到正向差异")
    e = c1["estimands"]
    assert e["avg_stock_position_diff"] == pytest.approx(-e["avg_cash_diff"]) and len(e["cagr_diff_by_phase"]) == 4
    dg = c1["diagnostics"]
    assert dg["n_days"] == direct["n_days"] and dg["excluded_initial_days"] == 3 and "beta_csi1000" in dg
    assert dg["score_source_switch"]["n_before"] + dg["score_source_switch"]["n_after"] == dg["n_days"]
    assert set(c1["block_sensitivity"]) == {"10", "40", "60", "politis_white"}
    assert res2["robustness"]["C1"]["prevvol"]["status"] == "未运行"
    assert "预先锁定分析方案的历史增量检验" in res2["positioning"]


def test_decision_wording_rules():
    from quantmind.v2.arena.kblock import decide
    base = {"id": "C1", "tier": "10 万", "valid": True, "main": {"theta": 0.03, "ci95": [0.01, 0.05]},
            "estimands": {"cagr_diff": 0.028}}
    H = {"C1": {"reject": True}}
    hb_ok = {b: {"C1": {"reject": True}} for b in ("10", "40", "60", "politis_white")}
    ok = {"status": "ok", "test": {"p_one_sided": 0.01}}
    rob = dict.fromkeys(("slipx15", "slipx20", "exitdelay1", "part25", "prevvol"), ok)
    assert decide(base, H, hb_ok, rob)["status"] == "检测到正向差异"
    weak = rob | {"prevvol": {"status": "ok", "test": {"p_one_sided": 0.2}}}
    assert decide(base, H, hb_ok, weak)["status"] == "无法进行可靠确认性推断"          # 依赖已知的执行时点问题
    cost = rob | {"slipx20": {"status": "ok", "test": {"p_one_sided": 0.3}}}
    hb = hb_ok | {"60": {"C1": {"reject": False}}}
    c = decide(base, H, hb, cost)["conclusion"]
    assert "对成本 / 执行假设敏感（滑点 × 2）" in c and "对块长敏感（60" in c
    no = decide(base | {"main": {"theta": -0.004, "ci95": [-0.03, 0.02]}}, {"C1": {"reject": False}}, hb_ok, rob)
    assert no["status"] == "未检测到正向差异" and "仍包含有经济意义的正效应" in no["conclusion"] and "不做负向判定" in no["conclusion"]
    no2 = decide(base | {"main": {"theta": 0.001, "ci95": [-0.003, 0.005]}}, {"C1": {"reject": False}}, hb_ok, rob)
    assert "区间不包含年化 1pp 以上的正效应" in no2["conclusion"]


def test_report_files_flags_and_leaderboard(batch):
    d = report.build_report(batch, **BUILD)
    assert d.name.startswith("report_") and report.latest_report(batch) == d
    meta = json.loads((d / "report_meta.json").read_text(encoding="utf-8"))
    bad = ArenaConfig("L", "DEF", "X0", 100_000, 10, 4, 3, "main+chinext").key
    assert meta["flags"]["accounting_failed"] == [bad] and meta["prereg_commit"] == "p" * 40
    agg = pd.read_parquet(d / "agg.parquet")
    row = agg[(agg["style"] == "DEF") & (agg["block"] == "A")].iloc[0]
    assert row["n_phases"] == 3                                                       # 不通过核对的那一次不进统计
    ex = pd.read_parquet(d / "exit_effect.parquet")
    runs = report.load_runs(batch)
    a = runs[(runs["block"] == "A") & (runs["style"] == "ENS")]
    dif = (a[a["exit"] == "X1"].set_index("phase")["ann_return"] - a[a["exit"] == "X0"].set_index("phase")["ann_return"])
    e = ex[(ex["style"] == "ENS") & (ex["exit"] == "X1")].iloc[0]
    assert e["n_phases"] == 4 and e["d_ann_return_median"] == pytest.approx(dif.median())
    seg = pd.read_parquet(d / "segments.parquet")
    assert set(seg["label"]) >= {UP, DOWN} and (seg["segmentation"] == "trend_csi1000").all()
    lb = json.loads((d / "leaderboard.json").read_text(encoding="utf-8"))
    t = lb["tiers"]["100000"]
    assert t["n_expected"] == 40 and "不自动切换" in lb["note"]
    assert [r["rank"] for r in t["rows"]] == list(range(1, len(t["rows"]) + 1))
    assert all(t["rows"][i]["ret_mean"] >= t["rows"][i + 1]["ret_mean"] for i in range(len(t["rows"]) - 1))
    ens0 = next(r for r in t["rows"] if r["style"] == "ENS" and r["exit"] == "X0")
    manual = np.mean([float(report.nav(batch, k).iloc[-1] / report.nav(batch, k).iloc[-21] - 1)
                      for k in a[a["exit"] == "X0"].sort_values("phase").index])
    assert ens0["ret_mean"] == pytest.approx(manual) and ens0["n_phases"] == 4
    md = (d / "report.md").read_text(encoding="utf-8")
    assert "描述性，未校正多重比较" in md and "C1" in md and "无法进行可靠确认性推断" in md and "Holm" in md
    sc = pd.read_parquet(d / "segment_conditions.parquet")
    assert {"avg_stock_position", "avg_cash", "beta_csi1000", "exit_signals", "cost_share_of_avg_equity"} <= set(sc.columns)
    ks = pd.read_parquet(d / "k_segments.parquet")
    assert set(ks["id"]) == {"C1"} and {"d_avg_cash", "d_beta_csi1000", "d_exit_signals"} <= set(ks.columns)
    d2 = report.build_report(batch, **BUILD)                                          # 再出一次：新目录，不覆盖
    assert d2 != d and d.exists()


def test_report_api(batch):
    app = FastAPI()
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["testserver"])
    include(app, arena_api.router)
    c = TestClient(app)
    j = c.get("/api/v2/arena/confirmatory").json()
    assert j["results"] == [] and j["empty_reason"] and j["batch"] == batch            # 还没有报告
    d = report.build_report(batch, **BUILD)
    j = c.get("/api/v2/arena/confirmatory").json()
    assert j["report"] == d.name and [r["id"] for r in j["results"]] == ["C1", "C2", "C3", "C4"]
    assert set(j["joint"]) == {"holm", "holm_by_block", "romano_wolf", "robustness"} and "Holm" in j["note"]
    lb = c.get("/api/v2/arena/leaderboard", params={"aum": 100000}).json()
    assert list(lb["tiers"]) == ["100000"] and lb["tiers"]["100000"]["rows"]
    assert c.get("/api/v2/arena/leaderboard", params={"aum": 123}).status_code == 404
    r = c.get("/api/v2/arena/report", params={"table": "exit_effect", "style": "ENS"}).json()
    assert r["n"] == 1 and r["rows"][0]["exit"] == "X1" and "多重比较" in r["warning"]
    assert c.get("/api/v2/arena/report", params={"table": "secrets"}).status_code == 422
    assert c.get("/api/v2/arena/confirmatory", params={"batch": "20000101T000000"}).status_code == 404
    assert c.post("/api/v2/arena/confirmatory").status_code == 405
