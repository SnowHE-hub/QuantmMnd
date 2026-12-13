"""C14 复盘页（预登记 docs/v2/prereg/C14_review_page.md；D1 事后改动 31）.

全部是临时目录里的合成数据：复盘的数据源是注入的假函数（照 test_postmarket.py 的造法），导出用 test_mobile_export 的合成世界，
持仓库是现造的假库（照 test_mobile_holdings_actions.py 的造法），产物写在 /dev/shm 下的临时目录。
沿用导出测试的文件审计钩子：每个测试结束都确认没有打开、列出或创建过真实的个人目录。
合成数据里埋了认得出的金额、股数、本金、账户名（金丝雀），断言它们在每一处出现 0 次。
"""
from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import pytest
import shm_guard
from test_mobile_export import AUDIT_EVENTS, PREV, D, _touched, doc, export, make_world
from test_mobile_holdings import leaked

from quantmind.v2.decision_ledger.privacy import PrivacyError
from quantmind.v2.holdings.prices import WidePrices
from quantmind.v2.holdings.store import HoldingsStore
from quantmind.v2.mobile_export import build
from quantmind.v2.mobile_holdings import review_attr, task
from quantmind.v2.mobile_holdings.store_ro import ReadOnlyStore
from quantmind.v2.postmarket import public
from quantmind.v2.postmarket import review as rv

REPO = Path(__file__).resolve().parents[2]
DAY = "2026-10-23"                                     # 复盘生成用的交易日（make_ref 的“今天”）
A, B = "600000.SH", "300750.SZ"
CAND = [f"{600100 + i:06d}.SH" for i in range(24)]     # 盘前候选 24 只：前 15 只之后跑赢研究池
POOL = [f"{1 + i:06d}.SZ" for i in range(40)]          # 研究池 40 只
ACCOUNT = "金丝雀账户甲"
CANARY = ["987654.32", "31415926", ACCOUNT, "金丝雀", "CANARYNOTE"]
HOLD_CANARY = ["31400", "9300", "4100", "27.1828", "26.93", "987654", "7.77", ACCOUNT, "金丝雀", "买入逻辑原文"]
ENVS = ("QM_MOBILE_HOLDINGS", "QM_MOBILE_HOLDINGS_DIR", "QM_MOBILE_HOLDINGS_ACCOUNT", "QM_MOBILE_HOLDINGS_AMOUNTS", "QM_MOBILE_HOLDINGS_ACTIONS",
        "QM_MOBILE_HOLDINGS_REVIEW", "QM_DECISION_VIEW_LOG", "QM_V2_HOLDINGS_DB", "QM_DECISION_USER_CHAIN")


@pytest.fixture(autouse=True)
def no_personal_dir(monkeypatch):
    for k in ENVS:
        monkeypatch.delenv(k, raising=False)
    for k in [k for k in os.environ if k.startswith("QM_MOBILE_EXPORT")]:
        monkeypatch.delenv(k)
    _touched.clear()
    yield
    assert _touched == []


# ---------------------------------------------------------------------------- 复盘的合成数据源
def fw(rows: dict, h: int, as_of: str) -> dict:
    return {"meta": {"as_of": as_of, "entry_date": as_of, "convention": "T+1 开盘复权"},
            "rows": [{"ticker": t, "status": "filled", f"excess_pool_{h}": v} for t, v in rows.items()], "benchmarks": {str(h): {"exit_date": as_of}}}


def excess(t: str) -> float:
    if t in CAND:
        return 0.01 if CAND.index(t) < 15 else -0.01
    if t in POOL:
        return 0.02 if POOL.index(t) % 2 == 0 else -0.02
    return {"600000.SH": 0.01, "300750.SZ": -0.02, "688981.SH": -0.01}.get(t, 0.0)     # 委托：买对、卖对、买错


def boom(*a, **k):
    raise AssertionError("公开部分不许碰持仓库或持仓诊断")


def make_deps(ref, day: str, tmp: Path) -> rv.PMDeps:
    """day 是复盘日；1 日前的决策日有 24 只候选、3 笔委托；5 日前的决策日候选重算不出来、没有正式日报。"""
    d1 = str(ref.shift_td(pd.Timestamp(day), -1).date())
    sc = pd.DataFrame({"composite_eqw": range(40), "score_fundamental": range(40)[::-1], "score_events": range(40), "score_flow": range(40),
                       "score_price": range(40), "in_pool": True, "market_value": 31415926.0}, index=POOL)
    lookback = pd.DatetimeIndex([d for d in ref.trading_days if d <= pd.Timestamp(day)][-25:])
    closes = {"000300.SH": pd.Series([4000.0 + 2 * i for i in range(25)], index=lookback),
              "932000.CSI": pd.Series([2100.0] * 24 + [2121.0], index=lookback)}
    f7 = pd.DataFrame({"ticker": "x", "ref": [f"A1:c{i}" for i in range(35)] + ["A2:c1", "A2:c2", "A2:c3"],
                       "check": ["verified"] * 30 + ["mismatch"] * 5 + ["verified", "mismatch", "minor_mismatch"]})
    return rv.PMDeps(
        cfg=rv.load_cfg(), ref=ref,
        forward_fn=lambda tickers, d, horizons, pool: fw({t: excess(t) for t in tickers}, horizons[0], d),
        index_closes_fn=lambda codes: closes,
        m_market_fn=lambda d: {"breadth": {"n": 5000, "up_share": 0.6, "above_ma20_share": 0.4, "above_ma60_share": 0.3, "new_high_20d": 10,
                                           "new_low_20d": 20}, "margin": {"chg_5d": 9.87654}},
        f1_fn=lambda d: pd.DataFrame({"limit_up_close": [True, True, False], "limit_down_close": [False, False, True], "suspended": [False, True, False]}),
        regime_fn=lambda d: {"evidence_id": "calc:regime:test", "state": "range_rotation", "state_cn": "震荡轮动", "days_in_state": 3,
                             "rule_hits": ["CANARYNOTE"]},
        scores_fn=lambda d: (sc, str(pd.Timestamp(d).date())),
        redteam_fn=lambda d, s, h: {"by_rule": {"brain_caution": {"n": 3, "mean": -0.0123, "share_below_0": 2 / 3},
                                                "veto_event": {"n": 40, "mean": 0.01, "share_below_0": 0.55}}, "missing_inputs": ["/home/x/金丝雀账户甲"]},
        f7_fn=lambda d: f7,
        formal_fn=lambda d: {"account_name": ACCOUNT, "tiers": {"aum_1e5": {"equity": 987654.32, "orders_next_open": [
            {"side": "buy", "ticker": A, "est_value": 31415926}, {"side": "sell", "ticker": "688981.SH"}, {"side": "buy", "ticker": B}]}}}
        if str(pd.Timestamp(d).date()) == d1 else None,
        premarket_fn=lambda d: {"version": "pm-test", "candidates": {"rows": [{"rank": i + 1, "ticker": t} for i, t in enumerate(CAND)]}}
        if str(pd.Timestamp(d).date()) == d1 else {"_missing": "D1 输入不全：/home/lenovo/金丝雀账户甲/scores.parquet"},
        store_fn=boom, diagnose_fn=boom, prices_fn=boom, lake=tmp / "lake")


@pytest.fixture
def ref(make_ref):
    return make_ref()


@pytest.fixture
def deps(ref, tmp_path):
    return make_deps(ref, DAY, tmp_path)


# ---------------------------------------------------------------------------- 1–4. 生成（postmarket.public）
def test_1_public_artifact_takes_only_the_registered_fields(deps):
    p = public.build(deps, DAY)
    assert p["format"] == "pr-1" and p["date"] == DAY and p["requested"] == DAY
    assert p["thresholds"] == {"suggestions": 20, "signals": 30, "lookback_td": 20}
    h1, h5 = p["suggestions"]
    assert (h1["horizon_td"], h1["decided"], h1["state"]) == (1, "2026-10-22", "ok") and (h5["horizon_td"], h5["decided"]) == (5, "2026-10-16")
    assert h1["blocks"] == {"diagnosis": {"state": "personal"}, "premarket": {"state": "counted", "n": 24, "hits": 15},
                            "formal": {"state": "counted", "n": 3, "hits": 2}}
    assert h5["blocks"] == {"diagnosis": {"state": "personal"}, "premarket": {"state": "missing", "n": None, "hits": None},
                            "formal": {"state": "empty", "n": None, "hits": None}}
    s = p["signals"]
    assert s["decided"] == "2026-10-16" and s["horizon_td"] == 5 and s["pillars"]["state"] == "counted"
    comp = s["pillars"]["rows"][0]
    assert comp == {"name": "综合（等权）", "n": 8, "hits": 4, "base_n": 40, "base_rate": 0.5}
    assert s["rules"] == {"state": "counted", "rows": [{"rule": "brain_caution", "n": 3, "hits": 2}, {"rule": "veto_event", "n": 40, "hits": 22}]}
    assert s["roles"] == {"state": "counted", "rows": [{"role": "A1", "n": 35, "hits": 30}, {"role": "A2", "n": 3, "hits": 2}]}
    m = p["market"]
    hs = next(x for x in m["indices"] if x["code"] == "000300.SH")
    assert hs["close"] == 4048.0 and hs["ret_1d"] == pytest.approx(2 / 4046 * 100) and hs["ret_nd"] == pytest.approx(40 / 4008 * 100)
    assert next(x for x in m["indices"] if x["code"] == "000001.SH")["close"] is None
    assert m["breadth"] == {"state": "ok", "n": 5000, "up_pct": pytest.approx(60), "above_ma20_pct": pytest.approx(40), "above_ma60_pct": pytest.approx(30),
                            "new_high_20d": 10, "new_low_20d": 20}
    assert m["limits"] == {"state": "ok", "limit_up": 2, "limit_down": 1, "suspended": 1, "n": 3}
    assert m["regime"] == {"state": "ok", "code": "range_rotation", "name": "震荡轮动", "days_in_state": 3}
    assert p["watch"] == {"next_session": "2026-10-26", "window_end": "2026-10-30", "regime": m["regime"]}
    blob = json.dumps(p, ensure_ascii=False)
    for word in ("margin", "mean_excess", "excess_pool", "rows\": [{\"ticker", "lift", "f7_root", "evidence", "rule_hits", "convention", "/home/", *CANARY):
        assert word not in blob, word


def test_1b_missing_score_file_and_missing_runs(deps):
    sc = deps.scores_fn(DAY)[0]
    deps.scores_fn = lambda d: (sc, "2026-10-09")
    deps.redteam_fn = lambda d, s, h: (_ for _ in ()).throw(FileNotFoundError("/home/lenovo/金丝雀账户甲"))
    deps.f7_fn = lambda d: None
    deps.m_market_fn = lambda d: None
    deps.f1_fn = lambda d: None
    deps.regime_fn = lambda d: {"status": "missing", "reason": "/home/x"}
    p = public.build(deps, DAY)
    assert p["signals"]["pillars"] == {"state": "missing", "nearest_score_date": "2026-10-09", "rows": []}
    assert p["signals"]["rules"] == {"state": "missing", "rows": []} and p["signals"]["roles"] == {"state": "missing", "rows": []}
    assert p["market"]["breadth"]["state"] == "missing" and p["market"]["limits"]["state"] == "missing"
    assert p["market"]["regime"] == {"state": "missing", "code": None, "name": None, "days_in_state": None}
    assert "/home/" not in json.dumps(p, ensure_ascii=False)


def test_2_public_never_touches_the_holdings_store(deps):
    """store_fn、diagnose_fn、prices_fn 一调用就抛错：生成照样成功（没有账户就不碰它们）。"""
    p = public.build(deps, DAY)
    assert p["suggestions"][0]["blocks"]["diagnosis"] == {"state": "personal"}
    assert public.default_deps.__code__.co_names.count("store_fn") == 0        # 真实数据源也不给持仓库


def test_3_non_trading_day_falls_back(deps):
    p = public.build(deps, "2026-10-25")                                     # 周日
    assert p["date"] == DAY and p["requested"] == "2026-10-25"


def test_4_write_is_atomic_and_the_cli_prints_one_status_line(deps, tmp_path, monkeypatch, capsys):
    root = tmp_path / "data"
    rc, st = public.run(DAY, root, deps)
    p = root / "v2/postmarket/review" / f"{DAY}.json"
    assert rc == 0 and st == {"status": "ok", "date": DAY, "requested": DAY, "written": True, "file": f"{DAY}.json"}
    assert json.loads(p.read_bytes()) == public.build(deps, DAY) and sorted(x.name for x in p.parent.iterdir()) == [p.name]
    monkeypatch.setattr(public, "default_deps", lambda: deps)
    assert public.main(["--date", DAY, "--data-root", str(root)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert len(out) == 1 and json.loads(out[0])["written"] is True and "pr-1" not in out[0]
    # 产物里有金额样式的文字：不写，退出码 3，状态行只有命中的位置
    deps.regime_fn = lambda d: {"state": "range_rotation", "state_cn": "市值 987654.32 元", "days_in_state": 3}
    rc, st = public.run("2026-10-22", root, deps)
    assert rc == 3 and st["written"] is False and not (root / "v2/postmarket/review/2026-10-22.json").exists()
    assert "987654" not in json.dumps(st, ensure_ascii=False) and sorted(x.name for x in p.parent.iterdir()) == [p.name]
    with pytest.raises(public.PublicError):
        public.write(Path("/home/lenovo/.local/share/quantmind/personal"), public.build(make_deps(deps.ref, DAY, tmp_path), DAY))


# ---------------------------------------------------------------------------- 5–8. 导出（research/review.json）
@pytest.fixture
def world(tmp_path):
    return make_world(tmp_path)


def put_review(world, d: str, p: dict) -> Path:
    path = world.data_root / "v2/postmarket/review" / f"{d}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(p, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.fixture
def art(ref, tmp_path):
    """导出合成世界那一天（11-06）的 pr-1 产物，由生成函数真的算出来。"""
    return public.build(make_deps(ref, D, tmp_path), D)


def review(world) -> dict:
    return doc(world, "research/review.json")


def test_5_export_ok_with_fixed_note_and_count_only_thresholds(world, art):
    public.write(world.data_root, art)
    res = export(world)
    assert "research/review.json:missing" not in res["not_ok"]
    r = review(world)
    assert r["status"] == "ok" and r["labels"] == ["重算版"] and r["as_of"] == D and r["source"] == build.SRC_REVIEW
    x = r["data"]
    assert x["format"] == "rv-1" and x["date"] == D and set(x) == {"format", "date", "suggestions", "signals", "market", "watch"}
    s = x["suggestions"]
    assert s["note"] == "重算版，不是当时展示的那一版" and s["min_n"] == 20
    h1, h5 = s["horizons"]
    assert (h1["horizon_td"], h1["decided"], h1["state"]) == (1, PREV, "ok")
    by = {b["key"]: b for b in h1["blocks"]}
    assert [b["key"] for b in h1["blocks"]] == ["diagnosis", "premarket", "formal"]
    assert by["diagnosis"] == {"key": "diagnosis", "title": "持仓诊断", "hits": None, "n": None, "rate": None, "state": "personal",
                               "reason": "持仓诊断按你本人的持仓算，不进共享的研究层"}
    assert by["premarket"] | {} == {"key": "premarket", "title": "精选候选", "hits": 15, "n": 24, "rate": 15 / 24, "state": "ok", "reason": None}
    assert by["formal"]["state"] == "insufficient" and by["formal"]["rate"] is None and (by["formal"]["hits"], by["formal"]["n"]) == (2, 3)
    assert by["formal"]["reason"] == "样本 3，门槛 20，只给计数"
    b5 = {b["key"]: b for b in h5["blocks"]}
    assert b5["premarket"]["state"] == "missing" and b5["premarket"]["reason"] == "那天的盘前候选重算不出来，这一项没有评价"
    assert b5["formal"]["state"] == "empty" and b5["formal"]["reason"] == "正式日报只有少数几天，这一项暂时是 0 条"
    g = x["signals"]
    assert g["min_n"] == 30 and g["pillars"]["state"] == "ok"
    comp = g["pillars"]["rows"][0]
    assert comp == {"name": "综合（等权）", "hits": 4, "n": 8, "rate": None, "base_n": 40, "base_rate": 0.5}        # 8 < 30：只给计数；基准 40 ≥ 30
    rules = {r["rule"]: r for r in g["rules"]["rows"]}
    assert rules["brain_caution"]["rate"] is None and rules["veto_event"]["rate"] == 22 / 40
    roles = {r["role"]: r for r in g["roles"]["rows"]}
    assert roles["A1"]["rate"] == 30 / 35 and roles["A2"]["rate"] is None
    m = x["market"]
    assert m["lookback_td"] == 20 and m["breadth"]["reason"] is None and m["limits"]["limit_up"] == 2
    assert m["regime"] == {"state": "ok", "code": "range_rotation", "name": "震荡轮动", "days_in_state": 3}
    assert x["watch"]["next_session"] == "2026-11-09" and x["watch"]["note"].startswith("和持仓有关的观察")


def test_5b_missing_score_file_reason_carries_the_nearest_date(world, art):
    a = copy.deepcopy(art)
    a["signals"]["pillars"] = {"state": "missing", "nearest_score_date": "2026-10-20", "rows": []}
    a["signals"]["rules"] = {"state": "missing", "rows": []}
    put_review(world, D, a)
    export(world)
    g = review(world)["data"]["signals"]
    assert g["pillars"] == {"state": "missing", "reason": f"缺失：{g['decided']} 没有评分文件", "nearest_score_date": "2026-10-20", "rows": []}
    assert g["rules"] == {"state": "missing", "reason": "那天没有每日运行，规则命中算不出来", "rows": []}


def test_6_missing_artifact_is_missing_and_an_older_one_is_not_substituted(world, art):
    older = copy.deepcopy(art)
    older["date"] = PREV
    put_review(world, PREV, older)
    export(world)
    r = review(world)
    assert r["status"] == "missing" and r["data"] is None and r["as_of"] is None
    assert r["reason"] == f"没有 {D} 的复盘产物：盘后复盘的公开部分这一天没有生成"


@pytest.mark.parametrize("label, bad", [
    ("format", lambda a: a.update(format="pr-0")),
    ("date", lambda a: a.update(date=PREV)),
    ("hits_gt_n", lambda a: a["suggestions"][0]["blocks"]["premarket"].update(hits=25)),
    ("fraction", lambda a: a["suggestions"][0]["blocks"]["premarket"].update(n=24.5)),
    ("index_code", lambda a: a["market"]["indices"][0].update(code="/home/x")),
    ("money_name", lambda a: a["market"]["regime"].update(name="市值 987654.32 元")),
    ("unknown_state", lambda a: a["suggestions"][0]["blocks"]["formal"].update(state="maybe")),
    ("diagnosis_counted", lambda a: a["suggestions"][0]["blocks"].update(diagnosis={"state": "counted", "n": 31415926, "hits": 1})),
    ("not_json", None),
])
def test_7_malformed_artifact_fails_the_whole_file(world, art, label, bad):
    if bad is None:
        p = world.data_root / "v2/postmarket/review" / f"{D}.json"
        p.parent.mkdir(parents=True)
        p.write_text("{not json 987654.32", encoding="utf-8")
    else:
        a = copy.deepcopy(art)
        bad(a)
        put_review(world, D, a)
    export(world)
    r = review(world)
    assert r["status"] == "failed" and r["data"] is None and r["reason"] == build.REVIEW_FAILED, label
    raw = (world.out_root / D / "research/review.json").read_text(encoding="utf-8")
    for c in (*CANARY, "ReviewShapeError", "/home/", "pr-0"):
        assert c not in raw, (label, c)


def test_7b_extra_keys_never_flow_out(world, art):
    a = copy.deepcopy(art)
    a["account_name"] = ACCOUNT
    a["suggestions"][0]["blocks"]["premarket"]["shares"] = 31415926
    a["suggestions"][0]["blocks"]["premarket"]["rows"] = [{"ticker": "688999.SH", "excess_pool": 0.01, "note": "CANARYNOTE"}]
    a["market"]["indices"][0]["amount"] = 987654.32
    a["market"]["breadth"]["margin_chg_5d_pct"] = 987654.32
    a["signals"]["rules"]["rows"][0]["mean_excess"] = 31415926
    put_review(world, D, a)
    export(world)
    r = review(world)
    assert r["status"] == "ok"
    raw = (world.out_root / D / "research/review.json").read_text(encoding="utf-8")
    for c in (*CANARY, "688999", "amount", "shares", "margin", "mean_excess", "excess_pool", "account"):
        assert c not in raw, c


def test_8_no_money_fields_anywhere_in_the_export(world, art):
    public.write(world.data_root, art)
    export(world)
    for p in sorted((world.out_root / D).rglob("*.json")):
        raw = p.read_text(encoding="utf-8")
        for c in CANARY:
            assert c not in raw, (p.name, c)
    raw = (world.out_root / D / "research/review.json").read_text(encoding="utf-8")
    for key in ("amount", "shares", "capital", "principal", "market_value", "pnl", "equity", "cost", "\"value\"", "元"):
        assert key not in raw, key
    research = "".join(p.read_text(encoding="utf-8") for p in (world.out_root / D / "research").glob("*.json"))
    for word in ("/home/", "line_a_v2", "postmarket/review", ".parquet", "pr-1"):
        assert word not in research, word


# ---------------------------------------------------------------------------- 13. 包边界：导出包不导入复盘模块
def test_13_export_package_does_not_import_postmarket():
    import ast
    for p in (REPO / "quantmind/v2/mobile_export").glob("*.py"):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        mods = [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
        mods += [f"{n.module}.{a.name}" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names]
        assert [m for m in mods if "postmarket" in m] == [], p.name


def test_13b_an_export_run_loads_no_postmarket_module(world, art, tmp_path):
    public.write(world.data_root, art)
    code = """
import json, sys
touched = []
EVENTS = __EVENTS__
def hook(ev, args):
    if ev in EVENTS and args and ".local/share/quantmind" in str(args[0]):
        touched.append([ev, str(args[0])])
sys.addaudithook(hook)
from quantmind.v2.mobile_export.__main__ import main
rc = main(["run"])
print("RESULT " + json.dumps({"rc": rc, "touched": touched, "pm": sorted(m for m in sys.modules if m.startswith("quantmind.v2.postmarket"))}))
""".replace("__EVENTS__", repr(AUDIT_EVENTS))
    home = tmp_path / "home"
    home.mkdir()
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "PYTHONPATH": str(REPO), "QM_MOBILE_EXPORT": "1",
           "QM_MOBILE_EXPORT_ROOT": str(world.out_root), "QM_MOBILE_EXPORT_DATA_ROOT": str(world.data_root),
           "QM_MOBILE_EXPORT_CLAUDE_ROOT": str(world.claude_root), "QM_MOBILE_EXPORT_LOG_DIR": str(world.log_dir),
           "QM_MOBILE_EXPORT_LAKE": str(world.lake), "QM_MOBILE_EXPORT_ALLOW_ROOT": str(tmp_path)}
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, cwd=tmp_path, check=False)
    line = next(x for x in r.stdout.splitlines() if x.startswith("RESULT "))
    res = json.loads(line[7:])
    assert res == {"rc": 3, "touched": [], "pm": []}, r.stderr[-800:]
    assert json.loads((world.out_root / D / "research/review.json").read_bytes())["status"] in ("ok", "stale")     # 真实时钟下合成数据日已经陈旧


# ---------------------------------------------------------------------------- 9–12. 第四块：归因比例版（mobile_holdings）
AS_OF = DAY
DAYS_PX = pd.bdate_range("2026-01-05", AS_OF)


def close(t, d):
    i = DAYS_PX.get_loc(pd.Timestamp(d))
    return (10.0 + 0.02 * i) if t == A else (50.0 + 0.1 * i)


@pytest.fixture
def px():
    rows = [{"ts_code": t, "trade_date": d, "open": close(t, d), "high": close(t, d) * 1.01, "low": close(t, d) * 0.99, "close": close(t, d),
             "pre_close": close(t, d), "vol": 1000.0, "adj_factor": 1.0} for t in (A, B) for d in DAYS_PX]
    return WidePrices.from_long(pd.DataFrame(rows))


@pytest.fixture
def shm():
    d = shm_guard.mkdtemp("qm-c14-test-")
    yield d
    shm_guard.release(d)


@pytest.fixture
def db(tmp_path, ref):
    st = HoldingsStore(tmp_path / "fake_store/holdings.sqlite", refdata=ref)
    st.create_account(ACCOUNT, "均衡", capital=987654.32)
    st.add_lot(ACCOUNT, ticker=A, buy_date="2026-10-19", shares=31400, price=27.1828, fees=7.77, rationale="买入逻辑原文", note="金丝雀备注")
    st.add_lot(ACCOUNT, ticker=B, buy_date="2026-10-21", shares=9300, price=27.1828, fees=7.77, rationale="买入逻辑原文")
    st.add_transaction(ACCOUNT, type="sell", ticker=B, trade_date=AS_OF, shares=4100, price=26.93, fees=7.77, note="金丝雀卖出")
    return tmp_path / "fake_store/holdings.sqlite"


@pytest.fixture
def hw(tmp_path, shm, db, monkeypatch):
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_DIR", str(shm / "out"))
    monkeypatch.setenv("QM_DECISION_LEDGER_DIR", str(tmp_path / "led"))
    monkeypatch.setenv("QM_MOBILE_HOLDINGS", "1")
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_REVIEW", "1")
    u = shm / "out/users/u01"
    return {"out": shm / "out", "dir": u, "file": u / "review_attribution.json", "ratio": u / "holdings_ratio.json"}


def diagnose(store, account):
    return {"as_of": AS_OF, "holdings": [{"ticker": A, "name": "浦发银行", "action": "坚定持有",
                                          "position": {"market_value": 853492.57, "shares": 31400, "holding_days": 9}}]}


def attribution_fn(ref, px):
    sc = pd.DataFrame({"composite_eqw": [0.9, 0.1], "score_fundamental": [0.5, 0.4], "in_pool": True}, index=[A, "000001.SZ"])

    def f(store, account, d):
        deps = rv.PMDeps(cfg=rv.load_cfg(), ref=ref, store_fn=lambda: store, prices_fn=lambda: px, scores_fn=lambda x: (sc, str(pd.Timestamp(x).date())))
        return rv.attribution_section(deps, account, d)
    return f


def go(db, ref, px, **kw):
    return task.run(clock=lambda: datetime(2026, 11, 20, 14, 0, tzinfo=UTC), diagnose=kw.pop("diagnose", diagnose),
                    open_store=kw.pop("open_store", None) or (lambda: ReadOnlyStore(db, refdata=ref)), attribution=kw.pop("attribution", attribution_fn(ref, px)),
                    **kw)


def rdoc(w) -> dict:
    return json.loads(w["file"].read_bytes())


def _numbers(x, path=""):
    if isinstance(x, dict):
        for k, v in x.items():
            yield from _numbers(v, f"{path}.{k}")
    elif isinstance(x, list):
        for v in x:
            yield from _numbers(v, path + "[]")
    elif isinstance(x, (int, float)) and not isinstance(x, bool):
        yield path


def test_9_attribution_ratios_from_the_existing_function(hw, db, ref, px):
    rc, st = go(db, ref, px)
    assert rc == 0 and st["status"] == "ok" and st["review"] == "ok" and "review_error" not in st
    d = rdoc(hw)
    assert d["status"] == "ok" and d["as_of"] == AS_OF and d["source"] == "站长持仓的一次性任务（复盘归因，ra-1）" and d["reason"] is None
    page = d["data"]["page"]
    assert set(page) == set(review_attr.PAGE_KEYS) and set(page["groups"]) == set(review_attr.GROUPS)     # 文件按键排序写出
    assert page["identity"] == "通过" and page["prev_date"] == "2026-10-22" and page["n_missing"] == 0 and page["basis"] == review_attr.BASIS
    raw = attribution_fn(ref, px)(ReadOnlyStore(db, refdata=ref), ACCOUNT, AS_OF)
    pnl = {r["ticker"]: r["day_pnl"] for r in raw["rows"]}
    den = sum(abs(v) for v in pnl.values())
    assert pnl[A] > 0 > pnl[B]                                                         # 一正一负：分母取绝对值之和才对
    assert page["groups"]["by_ticker"] == [{"group": f"宁德时代（{B}）", "contrib": round(pnl[B] / den, 4)},          # 按代码排
                                           {"group": f"浦发银行（{A}）", "contrib": round(pnl[A] / den, 4)}]
    for g, lst in page["groups"].items():
        assert lst and sum(abs(x["contrib"]) for x in lst) == pytest.approx(1, abs=1e-3), g
        assert all(-1 <= x["contrib"] <= 1 for x in lst)
    assert {x["group"] for x in page["groups"]["by_board"]} == {"主板", "创业板"}
    assert sorted(set(_numbers(page))) == [".groups.by_board[].contrib", ".groups.by_pillar[].contrib", ".groups.by_style[].contrib",
                                           ".groups.by_ticker[].contrib", ".n_missing"]
    blob = hw["file"].read_bytes() + (hw["dir"] / "last_run.json").read_bytes() + json.dumps(st, ensure_ascii=False).encode()
    for c in HOLD_CANARY:
        assert not leaked(c, blob), c
    for word in ("稳健", "激进", "day_pnl", "market_value", "shares", "total"):
        assert word.encode() not in hw["file"].read_bytes(), word


def _attr(**kw) -> dict:
    a = {"date": AS_OF, "prev": "2026-10-22", "missing": [], "checks": {"passed": True},
         "rows": [{"ticker": A, "name": "浦发银行", "day_pnl": 300.0}, {"ticker": B, "name": "", "day_pnl": -100.0},
                  {"ticker": "688981.SH", "name": "中芯国际", "day_pnl": None}],
         "groups": {"by_pillar": [{"group": "综合分 Q5/5（2026-10-22）", "day_pnl": 300.0}, {"group": "—（不在研究池评分里）", "day_pnl": -100.0}],
                    "by_style": [{"group": "稳健（低波动）", "day_pnl": 300.0}, {"group": "激进（高波动）", "day_pnl": -100.0}],
                    "by_board": [{"group": "主板", "day_pnl": 200.0}]}}
    return a | kw


def test_10_identity_zero_and_page_checks():
    page, notes = review_attr.build_page(_attr())
    review_attr.check_page(page)
    assert page["groups"]["by_ticker"] == [{"group": B, "contrib": -0.25}, {"group": f"浦发银行（{A}）", "contrib": 0.75}]
    assert [x["group"] for x in page["groups"]["by_style"]] == ["低波动", "高波动"] and page["groups"]["by_board"] == [{"group": "主板", "contrib": 1.0}]
    assert page["identity"] == "通过" and page["n_missing"] == 0 and notes == []
    page, _ = review_attr.build_page(_attr(checks={"passed": False, "by_ticker_sum_minus_total": 0.5}, missing=["688981.SH"]))
    assert page["identity"] == "未通过" and page["n_missing"] == 1 and "0.5" not in json.dumps(page)
    zero = _attr(rows=[{"ticker": A, "name": "浦发银行", "day_pnl": 0.0}], groups={"by_board": [{"group": "主板", "day_pnl": 0.0}]})
    page, notes = review_attr.build_page(zero)
    review_attr.check_page(page)
    assert page["groups"]["by_ticker"] == [{"group": f"浦发银行（{A}）", "contrib": None}] and notes == [review_attr.ZERO_NOTE]
    with pytest.raises(review_attr.ReviewAttrError):
        review_attr.build_page({"status": "missing", "reason": "x"})
    good, _ = review_attr.build_page(_attr())

    def bad(f):
        p = json.loads(json.dumps(good, ensure_ascii=False))
        f(p)
        with pytest.raises((review_attr.ReviewAttrError, PrivacyError)):
            review_attr.check_page(p)
    bad(lambda p: p.update(day_pnl=200.0))
    bad(lambda p: p["groups"]["by_ticker"][0].update(day_pnl=300.0))
    bad(lambda p: p["groups"]["by_ticker"][0].update(contrib=1.5))
    bad(lambda p: p["groups"]["by_ticker"][0].update(contrib=True))
    bad(lambda p: p["groups"]["by_board"][0].update(group="市值 30万元"))
    bad(lambda p: p["groups"].update(by_amount=[]))
    bad(lambda p: p.update(identity="通过了"))
    bad(lambda p: p.update(format="ra-0"))
    bad(lambda p: p.update(basis="按金额"))
    bad(lambda p: p.update(n_missing=1.0))
    bad(lambda p: p.update(prev_date=AS_OF))


def test_11_switch_off_failure_isolation_and_missing_store(hw, db, ref, px, monkeypatch):
    rc, st = go(db, ref, px, open_store=lambda: None)
    assert rc == 0 and st["review"] == "missing" and rdoc(hw)["status"] == "missing" and rdoc(hw)["data"] is None
    go(db, ref, px)
    assert hw["file"].exists()
    monkeypatch.delenv("QM_MOBILE_HOLDINGS_REVIEW")                        # 关掉：上一次的文件被删，其余与 C14 之前相同
    rc, st = go(db, ref, px)
    assert rc == 0 and "review" not in st and not hw["file"].exists()
    assert sorted(p.name for p in hw["dir"].iterdir()) == ["holdings_ratio.json", "last_run.json"]
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_REVIEW", "1")

    def blow(*a, **k):
        raise RuntimeError("31400 股 金丝雀账户甲 987654.32 元")
    monkeypatch.setattr(review_attr, "build_page", blow)
    rc, st = go(db, ref, px)
    d = rdoc(hw)
    assert rc == 0 and st["status"] == "ok" and st["review"] == "failed" and st["review_error"] == "RuntimeError"
    assert d["status"] == "failed" and d["data"] is None and d["reason"] == review_attr.FAILED
    assert json.loads(hw["ratio"].read_bytes())["status"] == "ok"
    blob = hw["file"].read_bytes() + (hw["dir"] / "last_run.json").read_bytes() + json.dumps(st, ensure_ascii=False).encode()
    assert not any(leaked(c, blob) for c in HOLD_CANARY)


def test_11b_default_attribution_uses_the_existing_function(monkeypatch, ref):
    seen = {}

    def fake(deps, account, d):
        seen.update(store=deps.store_fn(), account=account, d=d)
        return {"x": 1}
    monkeypatch.setattr(rv, "attribution_section", fake)
    monkeypatch.setattr("quantmind.v2.holdings.refdata.load_refdata", lambda: ref)
    assert review_attr.default_attribution("仓库", ACCOUNT, AS_OF) == {"x": 1} and seen == {"store": "仓库", "account": ACCOUNT, "d": AS_OF}


def test_12_gateway_route_serves_the_owner_only(tmp_path, shm, db, ref, px, monkeypatch):
    from test_mobile_gateway import Env
    e = Env(tmp_path, holdings_dir=shm)
    url = "/m/v1/me/review_attribution.json"
    r = e.call("GET", url)
    assert r.status == 200 and r.json["status"] == "missing" and "复盘归因" in r.json["reason"]
    monkeypatch.setenv("QM_MOBILE_HOLDINGS", "1")
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_REVIEW", "1")
    monkeypatch.setenv("QM_MOBILE_HOLDINGS_DIR", str(shm))
    monkeypatch.setenv("QM_DECISION_LEDGER_DIR", str(tmp_path / "led"))
    rc, st = go(db, ref, px)
    assert rc == 0 and st["review"] == "ok"
    r = e.call("GET", url)
    assert r.status == 200 and r.body == (shm / "users/u01/review_attribution.json").read_bytes() and r.headers["Cache-Control"] == "no-store"
    assert json.loads(r.body)["data"]["page"]["format"] == "ra-1"
    member, reader = e.add_user("u02", False), e.add_user("u03", True)
    for dev in (member, reader):
        assert e.call("GET", url, None, dev).status == 403
    assert e.call("POST", url, {}).status == 404 and e.call("GET", url, dev=None).status == 401
    audit = (e.state.root / "audit.jsonl").read_text()
    assert "me/review_attribution" in audit and "浦发银行" not in audit and "contrib" not in audit
    for c in HOLD_CANARY:
        assert not leaked(c, audit.encode()), c
    (shm / "users/u01/review_attribution.json").chmod(0o644)
    assert e.call("GET", url).json["status"] == "missing"


def test_13_judge_j14_2_base_rate_requires_min_n():
    """Judge P3-11 (J14-2)：base_n 低于 min_n 时即使原始 pr-1 带 base_rate，导出也必须置空。"""
    from quantmind.v2.mobile_export import build as meb
    raw = {
        "decided": "2026-10-16", "horizon_td": 5,
        "pillars": {"state": "counted", "rows": [{"name": "综合（等权）", "n": 8, "hits": 4, "base_n": 10, "base_rate": 0.55}]},
        "rules": {"state": "missing", "rows": []},
        "roles": {"state": "missing", "rows": []},
    }
    out = meb._rv_signals(raw, 30)
    assert out["pillars"]["rows"][0]["base_n"] == 10 and out["pillars"]["rows"][0]["base_rate"] is None
