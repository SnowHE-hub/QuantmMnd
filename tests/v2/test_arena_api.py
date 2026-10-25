"""赛马接口（quantmind/v2/api/arena.py），TestClient，不监听端口：
- 主要的测试走 `quantmind.v2.api.include(app, router)`：与 mount 同一条注入路径（含写请求防护），挂到带
  TrustedHostMiddleware 的新 app 上；
- 另外在真实的 api_server.app 上（经过 mount）端到端核对：挂载成功（/api/v2/health）、GET 正常（不是 422）、写请求被拒；
- /configs 返回登记的矩阵并能筛选；结果目录为空时 /runs 返回空列表并说明原因；
- 用合成数据真跑一次引擎、写进临时结果目录后，/runs 和 /run/{key} 能读到（净值、退出、成交的各项费用与原因）；
- 参数校验：结果集、批次号、key 的格式；不存在 → 404；只读；结果不覆盖。
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.testclient import TestClient
from test_arena_engine import DAYS, _cfg, _path, _px, _scores

from quantmind.line_a.sim_account import Market
from quantmind.v2.api import arena as arena_api
from quantmind.v2.api import include
from quantmind.v2.arena import store
from quantmind.v2.arena.data import ArenaData
from quantmind.v2.arena.engine import ArenaSimulator, audit
from quantmind.v2.arena.exits import EXITS
from quantmind.v2.arena.matrix import ArenaConfig
from quantmind.v2.arena.metrics import run_metrics
from quantmind.v2.arena.styles import STYLES


def _client() -> TestClient:
    app = FastAPI()
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
    include(app, arena_api.router)
    return TestClient(app)


C = _client()
CFG = ArenaConfig("W3", "ENS", "X2", 100000, 1, 100, 0, "main+chinext")


@pytest.fixture()
def out_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "OUT", tmp_path)
    return tmp_path


def _real_synthetic_run():
    """合成行情上真跑一次（硬止损 X2）：返回与 engine.run_config 相同结构的输出。"""
    c = _path(10.0, [0, 0, -0.04, -0.04, -0.03, -0.03, 0, 0])
    px = _px({"600001.SH": {"close": c}, "600002.SH": {"close": 10.0}})
    data = ArenaData(Market(px, DAYS[0], DAYS[-1]), {"ENS20": _scores(["600001.SH", "600002.SH"])})
    sim = ArenaSimulator(data, _cfg(boards=frozenset({"MAIN", "CHINEXT"})), style=STYLES["ENS"],
                         exit_policy=EXITS["X2"], start=DAYS[0], end=DAYS[-1])
    r = sim.run()
    out = {"config": CFG.to_json(), "sim": sim, "result": r, "secs_sim": 0.0}
    out["ledger"] = audit(sim, r, {"account": CFG.key, "kind": "arena"})
    out["checks"] = out["ledger"]["meta"]["checks"]
    return out


def test_real_api_server_mount_end_to_end(out_dir):
    from quantmind.line_a.api_server import app
    real = TestClient(app)
    assert real.get("/api/v2/health").json()["mounted"].get("arena") == "ok"
    r = real.get("/api/v2/arena/configs", params={"style": "ENS", "exit": "X0", "block": "K"})
    assert r.status_code == 200, r.text                                          # 挂载后的防护注入不会让 GET 变成 422
    assert r.json()["n_selected"] == 16
    assert real.get("/api/v2/arena/runs").json()["runs"] == []
    assert real.post("/api/v2/arena/configs").status_code in (403, 405)          # 只读：没有写接口


def test_configs():
    j = C.get("/api/v2/arena/configs").json()
    assert j["n_configs"] == 1272 and j["n_selected"] == 1272 and len(j["configs"]) == 1272
    assert len(j["confirmatory"]) == 4 and j["market_phase_rules"]["primary"] == "trend_csi1000"
    f = C.get("/api/v2/arena/configs", params={"style": "CON", "exit": "X1", "block": "A"}).json()
    assert f["n_selected"] == 16 and all(r["style"] == "CON" and r["exit"] == "X1" for r in f["configs"])
    assert C.get("/api/v2/arena/configs", params={"style": "bad!"}).status_code == 422
    assert C.post("/api/v2/arena/configs").status_code == 405


def test_runs_empty_until_matrix(out_dir):
    j = C.get("/api/v2/arena/runs").json()
    assert j["runs"] == [] and j["batch"] is None and j["batches"] == [] and j["empty_reason"]
    assert C.get("/api/v2/arena/runs", params={"batch": "20261025T000000"}).status_code == 404
    assert C.get("/api/v2/arena/runs", params={"set": "other"}).status_code == 422
    assert C.get("/api/v2/arena/runs", params={"batch": "../x"}).status_code == 422


def test_run_roundtrip_after_saving_a_real_run(out_dir):
    out = _real_synthetic_run()
    assert out["checks"]["passed"]
    m = run_metrics(out)
    b = store.new_batch()
    store.save("smoke", b, out, m)
    with pytest.raises(FileExistsError):
        store.save("smoke", b, out, m)                                       # 不覆盖已有结果
    runs = C.get("/api/v2/arena/runs", params={"set": "smoke"}).json()
    assert runs["batch"] == b and runs["n"] == 1 and runs["runs"][0]["key"] == CFG.key
    assert runs["runs"][0]["checks_passed"] is True
    assert C.get("/api/v2/arena/runs", params={"set": "smoke", "exit": "X1"}).json()["n"] == 0
    assert C.get("/api/v2/arena/runs").json()["runs"] == []                    # matrix 结果集仍然是空的
    j = C.get(f"/api/v2/arena/run/{CFG.key}", params={"set": "smoke", "trades": True}).json()
    assert len(j["nav"]) == len(out["result"]["nav"]) and j["summary"]["config"]["key"] == CFG.key
    assert j["exits"][0]["rule"] == "hard_stop" and j["n_trades_total"] == 2
    sell = [t for t in j["trades"] if t["side"] == "sell"][0]
    assert sell["tag"] == "exit:hard_stop" and sell["reason"].startswith("退出规则触发")
    assert sell["commission"] >= 5.0 and sell["stamp"] > 0 and {"transfer", "slippage", "dividend_tax"} <= set(sell)
    assert "trades" not in C.get(f"/api/v2/arena/run/{CFG.key}", params={"set": "smoke"}).json()


def test_save_is_atomic_and_resumes_over_half_written_dir(out_dir):
    # 旧版本中途被杀会留下没有 summary.json 的 key 目录：不算完成，改名保留（不删），再完整写一次（Judge P3.1 S2）
    out = _real_synthetic_run()
    m = run_metrics(out)
    b = store.new_batch()
    half = store.OUT / "smoke" / b / CFG.key
    half.mkdir(parents=True)
    (half / "nav.parquet").write_bytes(b"partial")
    d = store.save("smoke", b, out, m)
    assert (d / "summary.json").exists() and (d / "nav.parquet").read_bytes() != b"partial"
    kept = [p for p in (store.OUT / "smoke" / b).iterdir() if p.name.startswith(f"{CFG.key}.incomplete-")]
    assert len(kept) == 1 and (kept[0] / "nav.parquet").read_bytes() == b"partial"
    assert not [p for p in (store.OUT / "smoke" / b).iterdir() if p.name.startswith(".tmp_")]   # 临时目录已改名
    assert [r["key"] for r in store.list_runs("smoke", b)] == [CFG.key]              # 半写目录不进列表
    with pytest.raises(FileExistsError):
        store.save("smoke", b, out, m)


def test_run_validation(out_dir):
    assert C.get("/api/v2/arena/run/..", params={"set": "smoke"}).status_code in (400, 404)
    assert C.get("/api/v2/arena/run/not_a_key", params={"set": "smoke"}).status_code == 400
    assert C.get("/api/v2/arena/run/.hidden", params={"set": "smoke"}).status_code == 400
    assert C.get(f"/api/v2/arena/run/{CFG.key}", params={"set": "smoke"}).status_code == 404
    assert C.get(f"/api/v2/arena/run/{CFG.key}", params={"set": "x"}).status_code == 422
    assert C.get(f"/api/v2/arena/run/{CFG.key}", params={"batch": "latest; rm"}).status_code == 422
    assert C.get(f"/api/v2/arena/run/{CFG.key}", params={"trades_limit": 0}).status_code == 422
