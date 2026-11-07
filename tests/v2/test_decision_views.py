"""V2 D1 增补 V：页面旁路事件。

全部用临时目录和替身：账本在 tmp_path，持仓库路径指到 tmp_path，诊断和计划都是合成结果。
挂了文件审计钩子，每个测试结束都确认没有打开过个人目录。
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from quantmind.v2.api import holdings as hapi
from quantmind.v2.api import include
from quantmind.v2.api import postmarket as post_api
from quantmind.v2.api import premarket as pm_api
from quantmind.v2.decision_ledger import views as vw
from quantmind.v2.decision_ledger.__main__ import main as cli
from quantmind.v2.decision_ledger.chain import Chain
from quantmind.v2.decision_ledger.freeze import make_item
from quantmind.v2.decision_ledger.privacy import find_violation
from quantmind.v2.decision_ledger.timing import CST, Calendar, close_of, iso

REPO = Path(__file__).resolve().parents[2]
DAYS = [str(d.date()) for d in pd.bdate_range("2026-10-01", "2027-04-30")]
D = "2026-11-06"
SECRET = ["600519.SH", "贵州茅台", "987654.32", "1234", "200000", "我的账户"]
_touched: list = []


def _audit(ev, args):
    if ev in ("open", "os.mkdir", "os.listdir", "sqlite3.connect") and args and ".local/share/quantmind" in str(args[0]):
        _touched.append(str(args[0]))


sys.addaudithook(_audit)


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("QM_DECISION_LEDGER_DIR", str(tmp_path / "led"))
    monkeypatch.setenv("QM_DECISION_VIEW_LOG", "1")
    monkeypatch.setenv("QM_V2_HOLDINGS_DB", str(tmp_path / "替身" / "h.sqlite"))
    monkeypatch.setattr(Calendar, "load", classmethod(lambda c, lake=None: Calendar(DAYS)))
    yield
    assert _touched == []


@pytest.fixture
def cal():
    return Calendar(DAYS)


@pytest.fixture
def vc(tmp_path):
    return Chain(tmp_path / "led" / "views")


def rows(c):
    return c.read()


def diag(pct=-0.23):
    h = {"ticker": "600519.SH", "name": "贵州茅台", "action": "止损卖出", "reason": "浮亏", "triggered_rules": ["R1"], "rules": [],
         "suggested_shares": 1234, "position": {"shares": 1234, "market_value": 987654.32, "unrealized_pct": pct}}
    return {"as_of": D, "account": {"name": "我的账户"}, "summary": {"止损卖出": 1}, "holdings": [h, h | {"ticker": "000001.SZ", "name": "平安银行", "action": "坚定持有"}]}


def plan_out(capital=None, rows_=True):
    d = diag()
    return {"as_of": D, "capital": capital, "regime": {"state": "x"}, "holdings": {"rows": copy.deepcopy(d["holdings"]) if rows_ else [], "market_value": 987654.32},
            "candidates": {"rows": []}}


@pytest.fixture
def api(monkeypatch):
    """三个真实路由，数据源全换成替身。不经过持仓库。"""
    app = FastAPI()
    include(app, hapi.router)
    include(app, pm_api.router)
    include(app, post_api.router)
    app.dependency_overrides[hapi.get_store_ro] = lambda: object()
    app.dependency_overrides[hapi.get_deps_factory] = lambda: None
    app.state.diag = diag()
    monkeypatch.setattr(hapi, "_diagnose", lambda store, account, date, factory: copy.deepcopy(app.state.diag))

    class Inp:
        scores, regime, as_of = 1, 1, pd.Timestamp(D)
    monkeypatch.setattr("quantmind.v2.premarket.build.build_plan", lambda inp, **k: plan_out(k.get("capital")))
    app.dependency_overrides[pm_api.get_inputs_dep] = lambda: (lambda d: Inp)
    app.dependency_overrides[pm_api.get_account_diag_dep] = lambda: (lambda a, d: ({"id": 1, "name": "我的账户", "capital": 200000.0}, app.state.diag, None))

    class Deps:
        fingerprint_fn = None
    app.dependency_overrides[post_api.get_deps] = lambda: Deps
    monkeypatch.setattr(post_api, "_date", lambda deps, date: pd.Timestamp(D))
    monkeypatch.setattr("quantmind.v2.postmarket.review.full_review", lambda deps, d, account: {"as_of": D, "attribution": {"pnl": 987654.32}} if account else {"as_of": D})
    return TestClient(app)


PM = f"/api/v2/premarket/{D}"
DG = "/api/v2/holdings/diagnosis"
PS = f"/api/v2/postmarket/{D}"


# ---------------------------------------------------------------------------- 开关
def test_off_by_default_no_file_no_field(api, monkeypatch, tmp_path):
    monkeypatch.delenv("QM_DECISION_VIEW_LOG")
    r = api.get(DG, params={"account": "a"})
    assert r.status_code == 200 and "view" not in r.json() and "decision_item_id" not in r.json()["holdings"][0]
    assert api.get(PM, params={"account": "a"}).status_code == 200
    assert not (tmp_path / "led").exists()


@pytest.mark.parametrize("v", ["0", "", "true", "yes"])
def test_only_exact_one_enables(api, monkeypatch, tmp_path, v):
    monkeypatch.setenv("QM_DECISION_VIEW_LOG", v)
    api.get(DG, params={"account": "a"})
    assert not (tmp_path / "led").exists()


# ---------------------------------------------------------------------------- 四个页面
@pytest.mark.parametrize(("url", "params", "page"), [(PM, {"account": "a"}, "premarket"), (DG, {"account": "a"}, "diagnosis"), (f"{DG}/600519.SH", {"account": "a"}, "diagnosis_ticker"),
                                                     (PS, {"account": "a"}, "postmarket")])
def test_each_page_writes_one_event(api, vc, url, params, page):
    r = api.get(url, params=params)
    assert r.status_code == 200
    ev = rows(vc)
    assert [(e["kind"], e["page"], e["decision_date"]) for e in ev] == [("view", page, D)]
    assert r.json()["view"] == {"sha256": ev[0]["sha256"], "page": page, "decision_date": D}


def test_capital_header_counts_as_personal(api, vc):
    assert api.get(PM, headers={"X-QM-Capital": "200000"}).status_code == 200
    assert [e["page"] for e in rows(vc)] == ["premarket"]


@pytest.mark.parametrize("url", [PM, PS])
def test_public_pages_write_nothing(api, tmp_path, url):
    r = api.get(url)
    assert r.status_code == 200 and "view" not in r.json()
    assert not (tmp_path / "led").exists()


def test_error_page_writes_nothing(api, tmp_path, monkeypatch):
    from fastapi import HTTPException

    def boom(*a):
        raise HTTPException(404, "没有这个账户")
    monkeypatch.setattr(hapi, "_diagnose", boom)
    assert api.get(DG, params={"account": "a"}).status_code == 404
    assert not (tmp_path / "led").exists()


# ---------------------------------------------------------------------------- 内容
ALLOWED = {"schema", "kind", "key", "page", "decision_date", "sha256", "seq", "recorded_at", "prev_hash", "hash"}


def test_event_fields_are_a_whitelist(api, vc):
    for u in (PM, DG, PS):
        api.get(u, params={"account": "a"})
    for e in rows(vc):
        assert set(e) == ALLOWED


def test_no_content_reaches_disk(api, tmp_path):
    for u in (PM, DG, f"{DG}/600519.SH", PS):
        api.get(u, params={"account": "a"})
    d = tmp_path / "led" / "views"
    raw = "".join(p.read_text(encoding="utf-8") for p in d.iterdir() if p.is_file())
    for s in SECRET:
        assert s not in raw
    assert find_violation([json.loads(x) for x in (d / "chain.jsonl").read_text(encoding="utf-8").splitlines()]) is None


def test_same_page_twice_one_event(api, vc):
    a = api.get(DG, params={"account": "a"}).json()
    b = api.get(DG, params={"account": "a"}).json()
    assert a == b and len(rows(vc)) == 1


def test_changed_page_new_event(api, vc):
    api.get(DG, params={"account": "a"})
    api.app.state.diag = diag(-0.24)
    api.get(DG, params={"account": "a"})
    ev = rows(vc)
    assert len(ev) == 2 and ev[0]["sha256"] != ev[1]["sha256"]


def test_digest_reproducible_from_saved_response(api, vc):
    """保存响应、再经 JSON 来回：复算的摘要和链上一样。"""
    for u in (PM, DG, f"{DG}/600519.SH", PS):
        j = json.loads(api.get(u, params={"account": "a"}).text)
        assert vw.check_page(rows(vc), j)["sha256"] == j["view"]["sha256"]


def test_cached_postmarket_object_is_not_mutated():
    res = {"as_of": D}
    assert "view" in vw.stamp("postmarket", D, res) and "view" not in res


# ---------------------------------------------------------------------------- 行编号
def test_rows_get_item_ids(api):
    j = api.get(DG, params={"account": "a"}).json()
    ids = [h["decision_item_id"] for h in j["holdings"]]
    assert len(set(ids)) == 2 and all(vw.ITEM_RE.match(i) for i in ids) and all(i.split(":")[1] == j["view"]["sha256"][:16] for i in ids)
    p = api.get(PM, params={"account": "a"}).json()
    assert all(vw.ITEM_RE.match(r["decision_item_id"]) for r in p["holdings"]["rows"])
    assert vw.ITEM_RE.match(api.get(f"{DG}/600519.SH", params={"account": "a"}).json()["holding"]["decision_item_id"])


def test_item_id_stable_for_same_page(api):
    a = api.get(DG, params={"account": "a"}).json()["holdings"][0]["decision_item_id"]
    assert api.get(DG, params={"account": "a"}).json()["holdings"][0]["decision_item_id"] == a


def test_item_id_cannot_be_enumerated_from_ledger(api):
    """只拿账本里的摘要、枚举代码和动作，算不出行编号；有整页原文才行。"""
    j = api.get(DG, params={"account": "a"}).json()
    iid, sha = j["holdings"][0]["decision_item_id"], j["view"]["sha256"]
    guess = [hashlib.sha256(x.encode()).hexdigest()[:16] for x in (f"{sha}600519.SH止损卖出", f"row\0{sha}\0600519.SH\0止损卖出", f"{sha}\0600519.SH\0止损卖出")]
    assert iid.split(":")[2] not in guess
    assert vw.row_id(sha, sha.encode(), "600519.SH", "止损卖出") != iid
    assert vw.row_id(sha, vw.page_bytes(j), "600519.SH", "止损卖出") == iid


# ---------------------------------------------------------------------------- 旁路不影响页面
def test_write_failure_returns_page_untouched(api, monkeypatch, tmp_path, caplog):
    def boom(self, ev):
        raise OSError("写不了 987654.32")
    monkeypatch.setattr(Chain, "append", boom)
    with caplog.at_level(logging.WARNING):
        r = api.get(DG, params={"account": "a"})
    j = r.json()
    assert r.status_code == 200 and "view" not in j and "decision_item_id" not in j["holdings"][0]
    assert "OSError" in caplog.text and "987654" not in caplog.text


def test_ledger_dir_under_personal_does_not_break_page(api, monkeypatch):
    monkeypatch.setenv("QM_DECISION_LEDGER_DIR", vw.PERSONAL + "/x")
    r = api.get(DG, params={"account": "a"})
    assert r.status_code == 200 and "view" not in r.json()


def test_non_json_page_does_not_break():
    res = {"x": float("nan")}
    assert vw.stamp("diagnosis", D, res) is res


def test_row_missing_field_leaves_no_partial_ids():
    a, b = {"ticker": "A", "action": "x"}, {"ticker": "B"}
    assert "view" not in vw.stamp("diagnosis", D, {"holdings": [a, b]}, [a, b])
    assert "decision_item_id" not in a


# ---------------------------------------------------------------------------- 用户动作
@pytest.fixture
def item(api):
    return api.get(DG, params={"account": "a"}).json()["holdings"][0]["decision_item_id"]


def test_act_on_personal_item(item, vc, capsys):
    assert cli(["act", "--item", item, "--did", "不照做", "--falsify", "20 日内不跌破 10.5"]) == 0
    r = [e for e in rows(vc) if e["kind"] == "user_action"]
    assert r[0]["item_id"] == item and r[0]["decision_date"] == D and r[0]["act_deadline"].startswith("2026-11-09T15:00")
    assert cli(["verify"]) == 0


def test_personal_action_late_rule_is_clock_based(vc, cal):
    clk = [datetime(2026, 11, 7, 10, tzinfo=CST)]
    c = Chain(vc.root, lambda: clk[0])
    sha = "a" * 64
    c.append({"kind": "view", "key": "k", "page": "diagnosis", "decision_date": D, "sha256": sha})
    ev = {"kind": "user_action", "item_id": f"pv:{sha[:16]}:{'b' * 16}", "decision_date": D, "did": "照做", "act_deadline": iso(close_of(cal.next_session(D)))}
    assert c.append(ev)["late"] is False
    clk[0] = close_of("2026-11-09")
    assert c.append(ev)["late"] is True
    assert c.verify(cal)["ok"]


@pytest.mark.parametrize("args", [["--note", "持有五万元"], ["--falsify", "成本 10.5"], ["--note", "买了 1000 股"]])
def test_personal_action_text_gate(item, vc, args):
    n = len(rows(vc))
    assert cli(["act", "--item", item, "--did", "照做", *args]) == 2
    assert len(rows(vc)) == n


def test_unknown_or_malformed_pv_rejected(item, vc):
    n = len(rows(vc))
    for bad in ("pv:" + "0" * 16 + ":" + "0" * 16, "pv:xyz", "pv:" + item.split(":")[1]):
        assert cli(["act", "--item", bad, "--did", "照做"]) == 2
    assert len(rows(vc)) == n


def test_pv_rejected_when_not_deployed(monkeypatch, tmp_path):
    assert cli(["act", "--item", "pv:" + "a" * 16 + ":" + "b" * 16, "--did", "照做"]) == 2


def test_orphan_personal_action_fails_verify(vc, cal):
    vc.append({"kind": "user_action", "item_id": "pv:" + "a" * 16 + ":" + "b" * 16, "decision_date": D, "did": "照做", "act_deadline": iso(close_of("2026-11-09"))})
    assert any("没有的决策" in e for e in vc.verify(cal)["errors"])


def test_main_chain_items_still_work(tmp_path, cal):
    """普通决策照旧写主链，不进 views。"""
    c = Chain(tmp_path / "led", lambda: datetime(2026, 11, 6, 20, tzinfo=CST))
    it = make_item(D, "veto", "000001.SZ", "veto_st", "sell", "none")
    c.append({"kind": "freeze", "key": f"freeze:{D}:veto", "decision_date": D, "section": "veto", "status": "ok", "next_session": cal.next_session(D),
              "result_visible_at": iso(cal.result_visible_at(D)), "computed_at_freeze": False, "shown_to_user": False, "items": [it]})
    assert cli(["act", "--item", it["item_id"], "--did", "照做"]) == 0
    assert [r["kind"] for r in c.read()] == ["freeze", "user_action"]
    assert not (tmp_path / "led" / "views" / "chain.jsonl").exists()


# ---------------------------------------------------------------------------- 命令行
def test_view_check_found_and_not_found(api, tmp_path, capsys):
    j = api.get(DG, params={"account": "a"}).json()
    f = tmp_path / "page.json"
    f.write_text(json.dumps(j, ensure_ascii=False), encoding="utf-8")
    assert cli(["view-check", "--file", str(f)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["sha256"] == j["view"]["sha256"] and out["matches"][0]["page"] == "diagnosis"
    j["holdings"][0]["reason"] = "改过"
    f.write_text(json.dumps(j, ensure_ascii=False), encoding="utf-8")
    assert cli(["view-check", "--file", str(f)]) == 1


def test_views_summary_before_and_after_visible(vc, cal, capsys):
    clk = [cal.result_visible_at(D) - timedelta(seconds=1)]
    c = Chain(vc.root, lambda: clk[0])
    c.append({"kind": "view", "key": "a", "page": "diagnosis", "decision_date": D, "sha256": "a" * 64})
    clk[0] = cal.result_visible_at(D)
    c.append({"kind": "view", "key": "b", "page": "premarket", "decision_date": D, "sha256": "b" * 64})
    c.append({"kind": "user_action", "item_id": "pv:" + "a" * 16 + ":" + "b" * 16, "decision_date": D, "did": "照做", "act_deadline": iso(close_of("2026-11-09"))})
    s = vw.summary(c.read(), cal)
    assert s["n_views"] == 2 and s["before_result_visible"] == 1 and s["after_result_visible"] == 1
    assert s["by_page"] == {"diagnosis": 1, "premarket": 1} and s["personal_actions"] == {"照做": 1} and "不能打分" in s["note"]


def test_views_summary_says_not_deployed(cal):
    assert "没部署" in vw.summary([], cal)["deployed_note"]


def test_verify_covers_views_chain(api, vc, capsys):
    api.get(DG, params={"account": "a"})
    assert cli(["verify"]) == 0
    os.chmod(vc.path, 0o644)
    vc.path.write_text(vc.path.read_text(encoding="utf-8").replace('"diagnosis"', '"premarket"'), encoding="utf-8")
    assert cli(["verify"]) == 4


def test_status_counts_views(api, tmp_path, cal, capsys):
    from quantmind.v2.decision_ledger.__main__ import write_status
    api.get(DG, params={"account": "a"})
    root = tmp_path / "led"
    assert write_status(root, Chain(root), cal, D, None)["views"] == {"n": 1}


def test_report_has_views_block(api, tmp_path, capsys):
    api.get(DG, params={"account": "a"})
    assert cli(["report"]) == 0
    p = Path(capsys.readouterr().out.strip().splitlines()[-1])
    r = json.loads(p.read_text(encoding="utf-8"))
    assert r["views"]["n_views"] == 1 and r["primary"]["1"]["P2_followed_diff"]["counts"]["未记录"] == 0


# ---------------------------------------------------------------------------- 健康检查
def _health(tmp_path, n):
    s = (REPO / "scripts/v2/v2_health.sh").read_text(encoding="utf-8")
    snip = s[s.index("# --- decision_ledger begin"):s.index("# --- decision_ledger end")]
    d = tmp_path / "v2"
    (d / "decision_ledger").mkdir(parents=True)
    now = datetime.now(CST)
    (d / "decision_ledger/status.json").write_text(json.dumps({
        "run_at": iso(now), "decision_date": D, "next_session": str((now + timedelta(days=2)).date()), "result_visible_at": "2026-11-09T09:25:00+08:00", "n_ok": 4, "n_sections": 5,
        "any_backfilled": False, "sections": {}, "chain": {"n": 9, "verify_ok": True}, "views": {"n": n}}, ensure_ascii=False), encoding="utf-8")
    return subprocess.run(["bash", "-c", snip], env={**os.environ, "D": str(d)}, capture_output=True, text=True).stdout


def test_health_says_not_deployed_when_zero(tmp_path):
    assert "页面旁路事件 0 条（没部署" in _health(tmp_path, 0)


def test_health_counts_when_present(tmp_path):
    o = _health(tmp_path, 3)
    assert "页面旁路事件 3 条" in o and "没部署" not in o
