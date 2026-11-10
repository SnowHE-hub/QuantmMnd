"""手机快照导出（APP-B1）.

全部用临时目录里的合成产物：不读生产数据，不联网，不调用模型。
挂了文件审计钩子，每个测试结束都确认没有打开、列出或创建过个人目录。
合成产物里埋了金丝雀（金额、股数、账户名、持仓代码），断言它们在任何导出文件里出现 0 次。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import pytest

from quantmind.v2.decision_ledger.chain import Chain
from quantmind.v2.decision_ledger.freeze import make_item
from quantmind.v2.decision_ledger.timing import Calendar, iso
from quantmind.v2.mobile_export import build, core
from quantmind.v2.mobile_export import sources as src
from quantmind.v2.mobile_export.__main__ import main as cli
from quantmind.v2.mobile_export.__main__ import run_export

REPO = Path(__file__).resolve().parents[2]
DAYS = [str(d.date()) for d in pd.bdate_range("2026-10-01", "2027-04-30")]
D, PREV, NEXT = "2026-11-06", "2026-11-05", "2026-11-09"
NOW = datetime(2026, 11, 6, 18, 0, tzinfo=UTC)            # 北京 11-07 02:00：11-06 已收盘，结果还不可见
LATER = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)         # 北京 11-10 20:00：应到 11-10
FROZEN = datetime(2026, 11, 6, 17, 0, tzinfo=UTC)
MTIME = datetime(2026, 11, 6, 17, 30, tzinfo=UTC).timestamp()
CANARY = ["987654.32", "31415926", "金丝雀账户甲", "688999.SH", "CANARYNOTE"]
AUDIT_EVENTS = ("open", "os.mkdir", "os.listdir", "os.scandir", "os.rename", "os.symlink", "os.remove", "sqlite3.connect", "glob.glob")
_touched: list = []


def _audit(ev, args):
    if ev in AUDIT_EVENTS and args and ".local/share/quantmind" in str(args[0]):
        _touched.append((ev, str(args[0])))


sys.addaudithook(_audit)


@pytest.fixture(autouse=True)
def no_personal_dir(monkeypatch):
    for k in [k for k in os.environ if k.startswith("QM_MOBILE_EXPORT")]:
        monkeypatch.delenv(k)
    _touched.clear()
    yield
    assert _touched == []


def _w(p: Path, obj) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def paper_control(d: str, ret: float = -0.05) -> dict:
    t = {"account_ret": ret, "control_ret": -0.002, "account_minus_control": ret + 0.002, "account_max_dd": -0.08, "control_max_dd": -0.01,
         "avg_exposure": 0.5, "pool_ew_ret": -0.01, "full_hs300_ret": -0.005, "n_days": 9, "start": "2026-10-28", "end": d,
         "first_trade": "2026-10-29", "aum": 987654.32, "control_fees": 31415926, "cash_ret": 0.0}
    return {"index": "000300.SH", "index_note": "价格指数，不含分红；现金不计息", "tiers": {"aum_1e5": dict(t), "aum_1e6": dict(t), "aum_1e7": dict(t)}}


def freeze_event(cal: Calendar, section: str, items: list, **kw) -> dict:
    return {"kind": "freeze", "key": f"freeze:{D}:{section}", "decision_date": D, "section": section, "status": "ok", "next_session": NEXT,
            "result_visible_at": iso(cal.result_visible_at(D)), "items": items, "context": kw.get("context", {}), "source": {"kind": "file"},
            "shown_to_user": True, "computed_at_freeze": False}


def make_world(tmp: Path, *, freeze: bool = True) -> src.Paths:
    """一套完整的合成生产产物。金丝雀埋在导出会读到的每一类来源里。"""
    cal = Calendar(DAYS)
    data, claude, logs, lake = tmp / "prod/line_a_v2", tmp / "prod/line_a_v2_claude", tmp / "logs/daily", tmp / "prod/lake"
    _w(data / "formal" / D / "report.json", {
        "as_of": D, "mode": "live", "today_is_rebalance": True, "next_rebalance": "2026-11-25", "kill_switch": False, "account_name": "金丝雀账户甲",
        "tiers": {"aum_1e5": {"equity": 987654.32, "orders_next_open": [{"ticker": "688999.SH", "side": "buy", "est_value": 31415926, "shares": 31415926}]}}})
    _w(data / "v2/paper_control" / D / "paper_control.json", paper_control(D))
    _w(data / "v2/paper_control" / PREV / "paper_control.json", paper_control(PREV, ret=-0.123456))
    _w(data / "v2/daily" / D / "manifest_20261107T043104.json", {
        "as_of": D, "rc": 0, "steps": {"features": {"rc": 0, "path": "/x/金丝雀账户甲/f.parquet"}, "regime": {"rc": 0, "state": "range_rotation"}}})
    rd = data / "v2/regime/regime-v3-test"
    rd.mkdir(parents=True)
    idx = pd.DatetimeIndex(pd.to_datetime(DAYS[:DAYS.index(D) + 1]), name="trade_date")
    states = ["trend_up"] * (len(idx) - 3) + ["range_rotation"] * 3
    pd.DataFrame({"state": states, "raw_state": states, "warmup": [False] * len(idx)}, index=idx).to_parquet(rd / f"regime_{D}.parquet")
    _w(rd / f"regime_{D}.manifest.json", {"rule_version": "regime-v3-test", "end": D})
    _w(data / "v2/regime/regime-v4-test" / f"regime_v4_{D}.manifest.json", {"end": D})
    rs = claude / "research/daily" / D
    _w(rs / "status.json", {"as_of": D, "state": "partial", "n_selected": 5, "n_ok": 4, "by_status": {"ok": 4, "budget": 1}, "cost_rmb": 987654.32,
                            "ledger": "/x/金丝雀账户甲.jsonl", "day_spent_usd": 0.33, "daily_cap_usd": 0.5, "temporary_until": "2026-11-30",
                            "cap_stop": "日上限：已用 987654.32"})
    _w(rs / "brain_memo.json", {"flags": [{"ticker": "688999.SH", "note": "CANARYNOTE 金丝雀账户甲 987654.32"}]})
    _w(rs / "brain_status.json", {"state": "ok", "n_flags": 4, "usage_a0": {"cost_usd": 31415926}})
    _w(logs / "cron.log", "\n".join([
        "2026-11-06 00:30:05 END=2026-11-05 LAST=2026-11-04 open=1", "2026-11-06 03:10:00 done 2026-11-05",
        "2026-11-07 00:30:07 END=2026-11-06 LAST=2026-11-05 open=1", "2026-11-07 01:00:00 note 金丝雀账户甲 987654.32",
        "2026-11-07 02:53:01 retention: remove /x/20261029", "2026-11-07 02:53:01 done 2026-11-06"]) + "\n")
    _w(logs / "20261106" / "status", "\n".join([
        "lake start 2026-11-07 00:30:09", "lake exit 0 2026-11-07 00:36:20", "cninfo start 2026-11-07 00:36:20",
        "cninfo exit 0 2026-11-07 00:40:35 (soft)", "ALL DONE 2026-11-07 02:17:27", "金丝雀账户甲 987654.32"]) + "\n")
    lake.mkdir(parents=True)
    pd.DataFrame({"cal_date": [d.replace("-", "") for d in DAYS]}).to_parquet(lake / "trade_cal_sse_future.parquet")
    _w(tmp / "替身个人库" / "holdings.json", {"account": "金丝雀账户甲", "positions": [{"ticker": "688999.SH", "shares": 31415926, "cost": 987654.32,
                                                                                   "note": "CANARYNOTE"}]})
    led = data / "v2/decision_ledger"
    if freeze:
        ch = Chain(led, clock=lambda: FROZEN)
        ch.append(freeze_event(cal, "paper_orders", [
            make_item(D, "paper_orders", "600000.SH", "buy", "buy", "buy", name="浦发银行", rationale="目标第 3 名，下一开盘买入", evidence_ids=[f"formal:{D}"],
                      tiers={"paper_a": 0.05}),
            make_item(D, "paper_orders", "000001.SZ", "sell", "sell", "sell", name="平安银行", rationale="跌出目标，下一开盘卖出")],
            context={"today_is_rebalance": True, "tiers": ["paper_a", "paper_b", "paper_c"]}))
        ch.append(freeze_event(cal, "veto", [make_item(D, "veto", "600001.SH", "veto", "sell", "none", rationale="否决命中")]))
        ch.append({"kind": "freeze", "decision_date": D, "section": "brain", "status": "missing", "next_session": NEXT,
                   "result_visible_at": iso(cal.result_visible_at(D)), "reason": "没有 research/daily/2026-11-06/brain_memo.json", "shown_to_user": True,
                   "computed_at_freeze": False})
        ch.append(freeze_event(cal, "premarket", [
            make_item(D, "premarket", "600109.SH", "candidate", "buy", "none", name="国金证券", rationale="四维合成靠前", evidence_ids=["a", "b"], rank=1)]))
        ch.append({"kind": "drift", "key": f"drift:{D}:premarket:x", "decision_date": D, "section": "premarket", "note": "重算版不同",
                   "old_sha256": "a" * 64, "new_sha256": "b" * 64})
        ok = {"status": "ok", "at": iso(FROZEN), "backfilled": False, "reconstructed": False, "n_items": 1}
        _w(led / "status.json", {"run_at": iso(FROZEN), "decision_date": D, "all_ok": False, "n_ok": 3, "n_sections": 4, "any_backfilled": False,
                                 "sections": {"paper_orders": ok, "veto": ok, "premarket": ok,
                                              "brain": {"status": "missing", "at": iso(FROZEN), "reason": "大脑当天没有运行"}},
                                 "drift": ["premarket"], "chain": {"n": 5, "verify_ok": True}, "views": {"n": 0}})
    for p in (tmp / "prod").rglob("*"):
        if p.is_file():
            os.utime(p, (MTIME, MTIME))
    for p in logs.rglob("*"):
        if p.is_file():
            os.utime(p, (MTIME, MTIME))
    return src.Paths(data_root=data, research_roots=(claude, data), log_dir=logs, lake=lake, out_root=tmp / "qm_app/snapshots",
                     marker=tmp / "qm_app/export.enabled")


@pytest.fixture
def world(tmp_path):
    return make_world(tmp_path)


def export(paths, now=NOW, **kw):
    return run_export(paths, cal=Calendar(DAYS), clock=lambda: now, **kw)


def doc(paths, rel: str, d: str = D) -> dict:
    return json.loads((paths.out_root / d / rel).read_bytes())


def all_bytes(root: Path) -> dict:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def steps(paths) -> dict:
    return {s["id"]: s for s in doc(paths, "ops/health.json")["data"]["steps"]}


# ---------------------------------------------------------------------------- 开关
def test_disabled_by_default_reads_and_writes_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("QM_MOBILE_EXPORT_ROOT", str(tmp_path / "out/snapshots"))
    monkeypatch.setenv("QM_MOBILE_EXPORT_DATA_ROOT", str(tmp_path / "不存在"))
    assert cli(["run"]) == 0
    assert json.loads(capsys.readouterr().out)["enabled"] is False
    assert not (tmp_path / "out").exists()


def _cli_env(monkeypatch, paths):
    monkeypatch.setenv("QM_MOBILE_EXPORT_ROOT", str(paths.out_root))
    monkeypatch.setenv("QM_MOBILE_EXPORT_DATA_ROOT", str(paths.data_root))
    monkeypatch.setenv("QM_MOBILE_EXPORT_RESEARCH_ROOTS", ":".join(str(x) for x in paths.research_roots))
    monkeypatch.setenv("QM_MOBILE_EXPORT_LOG_DIR", str(paths.log_dir))
    monkeypatch.setenv("QM_MOBILE_EXPORT_LAKE", str(paths.lake))


def test_marker_file_or_env_enables(world, monkeypatch, capsys):
    _cli_env(monkeypatch, world)
    assert cli(["run", "--dry-run", "--date", D]) == 0 and not world.out_root.exists()        # 没开
    world.marker.parent.mkdir(parents=True)
    world.marker.write_text("")
    capsys.readouterr()
    rc = cli(["run", "--dry-run", "--date", D])
    out = json.loads(capsys.readouterr().out)
    assert out["data_date"] == D and out["published"] is False and rc in (0, 3)
    assert not world.out_root.exists()                                                       # dry-run 不写文件
    world.marker.unlink()
    monkeypatch.setenv("QM_MOBILE_EXPORT", "1")
    assert cli(["run", "--date", D]) in (0, 3)
    assert (world.out_root / D / "index.json").is_file()
    assert cli(["verify"]) == 0


def test_out_root_must_be_a_new_path(world, tmp_path):
    for bad in (world.data_root / "v2/mobile", world.log_dir / "x", Path.home() / "projects/x", tmp_path / ".local/share/quantmind/personal/x"):
        with pytest.raises(ValueError):
            src.Paths(data_root=world.data_root, research_roots=world.research_roots, log_dir=world.log_dir, lake=world.lake, out_root=bad,
                      marker=tmp_path / "m").check()
    with pytest.raises(ValueError):
        src.Paths(data_root=tmp_path / ".local/share/quantmind/personal", out_root=tmp_path / "o", marker=tmp_path / "m").check()


# ---------------------------------------------------------------------------- 清单与哈希
def test_three_trees_and_hashes_recompute_independently(world):
    res = export(world)
    assert res["published"] and res["data_date"] == D and res["blocked"] == []
    root = world.out_root / D
    assert root.is_symlink() and sorted(x.name for x in root.iterdir()) == ["index.json", "judge", "ops", "research"]
    latest = json.loads((world.out_root / "latest.json").read_bytes())
    ib = (root / "index.json").read_bytes()
    assert latest["data_date"] == D and latest["index_sha256"] == hashlib.sha256(ib).hexdigest()
    index = json.loads(ib)
    n = 0
    for t in ("judge", "research", "ops"):
        mb = (root / t / "manifest.json").read_bytes()
        assert hashlib.sha256(mb).hexdigest() == index["trees"][t]["manifest_sha256"]
        man = json.loads(mb)
        assert man["tree"] == t and man["data_date"] == D
        lines = []
        for f in sorted(man["files"], key=lambda f: f["path"]):
            b = (root / t / f["path"]).read_bytes()
            assert hashlib.sha256(b).hexdigest() == f["sha256"] and len(b) == f["bytes"]
            assert json.loads(b)["status"] == f["status"]
            lines.append(f"{f['path']}\t{f['sha256']}\t{f['bytes']}")
            n += 1
        assert hashlib.sha256("\n".join(lines).encode()).hexdigest() == man["tree_sha256"] == index["trees"][t]["tree_sha256"]
        assert {f["path"] for f in man["files"]} == {p.name for p in (root / t).iterdir()} - {"manifest.json"}
    assert n == res["n_files"] == 10
    assert core.verify_snapshot(root) == {"ok": True, "errors": [], "n_files": 10, "data_date": D, "content_key": index["content_key"]}


def test_verify_catches_tamper_missing_and_extra_files(world, tmp_path):
    export(world)
    real = (world.out_root / D).resolve()
    for name, change in (("改内容", lambda c: (c / "judge/status.json").write_bytes((c / "judge/status.json").read_bytes().replace(b"ok", b"OK", 1))),
                         ("少文件", lambda c: (c / "research/candidates.json").unlink()),
                         ("多文件", lambda c: (c / "ops/extra.json").write_text("{}")),
                         ("改清单", lambda c: (c / "ops/manifest.json").write_bytes((c / "ops/manifest.json").read_bytes() + b" "))):
        c = tmp_path / name
        shutil.copytree(real, c)
        os.chmod(c, 0o700)
        for p in c.rglob("*"):
            os.chmod(p, 0o700 if p.is_dir() else 0o600)
        change(c)
        v = core.verify_snapshot(c)
        assert not v["ok"] and v["errors"], name
    assert core.verify_snapshot(real)["ok"]


def test_same_clock_same_bytes(world, tmp_path):
    export(world)
    other = src.Paths(**{**world.__dict__, "out_root": tmp_path / "second/snapshots"})
    export(other)
    a, b = all_bytes((world.out_root / D).resolve()), all_bytes((other.out_root / D).resolve())
    assert a == b and len(a) == 14


# ---------------------------------------------------------------------------- 通用状态字段
def test_every_file_has_the_contract_envelope(world):
    export(world)
    keys = {"status", "reason", "as_of", "expected_as_of", "generated_at", "source", "labels", "notes", "data"}
    for t in core.TREES:
        for p in (world.out_root / D / t).glob("*.json"):
            if p.name == "manifest.json":
                continue
            d = json.loads(p.read_bytes())
            assert set(d) == keys, p
            assert d["status"] in core.STATUSES and d["expected_as_of"] == D
            assert datetime.fromisoformat(d["generated_at"]).tzinfo is not None
            if d["status"] != "ok":
                assert d["reason"]
            if d["status"] in ("missing", "failed", "unknown"):
                assert d["data"] is None and d["reason"]


def test_fresh_day_contents(world):
    res = export(world)
    assert res["statuses"] == {"ok": 9, "missing": 1} and res["not_ok"] == ["research/brain.json:missing"]
    st = doc(world, "judge/status.json")["data"]
    assert st["data_through"] == D and st["updated"] is True and st["next_session"] == NEXT
    assert st["result_visible_at"] == "2026-11-09T09:25:00.000000+08:00" and st["act_deadline"] == "2026-11-09T15:00:00.000000+08:00"
    assert st["updated_at"] == "2026-11-06T23:53:01.000000+08:00" and st["arrived_after_result_visible"] is False      # 悉尼 02:53 = 北京前一日 23:53
    cal = doc(world, "judge/calendar.json")["data"]
    assert D in cal["days"] and NEXT in cal["days"] and cal["through"] == DAYS[-1]
    rg = doc(world, "judge/regime.json")["data"]
    assert rg["state"] == "range_rotation" and rg["days_in_state"] == 3 and rg["warmup"] is False
    pp = doc(world, "judge/paper_summary.json")
    assert sorted(pp["data"]["tiers"]) == ["paper_a", "paper_b", "paper_c"]
    assert pp["data"]["tiers"]["paper_a"]["account_ret"] == -0.05 and pp["data"]["tiers"]["paper_a"]["n"] == 9


def test_cards_render_from_freeze_events(world):
    export(world)
    rows = Chain(world.ledger_dir).read()
    by = {r["section"]: r for r in rows if r["kind"] == "freeze" and r["status"] == "ok"}
    po = doc(world, "research/paper_orders.json")["data"]
    assert po["view_ref"] == {"ref_kind": "freeze", "ref": by["paper_orders"]["hash"][:16]} and po["card_id"] == f"card:{D}:paper_orders"
    assert [c["item_id"] for c in po["cards"]] == [x["item_id"] for x in by["paper_orders"]["items"]]
    c = po["cards"][0]
    assert c["view_ref"] == po["view_ref"] and c["freeze_state"] == "实时冻结" and c["drift"] is False and c["evidence_count"] == 1
    assert c["act_deadline"] == "2026-11-09T15:00:00.000000+08:00" and c["detail"]["tiers"] == {"paper_a": 0.05}
    cd = doc(world, "research/candidates.json")
    assert cd["data"]["drift"] is True and cd["data"]["card_id"] is None and cd["notes"] and cd["data"]["cards"][0]["drift"] is True
    assert cd["data"]["view_ref"]["ref"] == by["premarket"]["hash"][:16]
    veto = doc(world, "research/veto_summary.json")["data"]
    assert veto["n_items"] == 1 and "cards" not in veto
    for b in all_bytes((world.out_root / D).resolve()).values():          # 主控裁决 D3：导出里没有 amounts
        assert b'"amounts"' not in b


def test_backfilled_freeze_is_labelled(tmp_path):
    w = make_world(tmp_path, freeze=False)
    cal = Calendar(DAYS)
    late = datetime(2026, 11, 9, 2, 0, tzinfo=UTC)                       # 北京 11-09 10:00，晚于结果可见
    ch = Chain(w.ledger_dir, clock=lambda: late)
    ch.append(freeze_event(cal, "premarket", [make_item(D, "premarket", "600109.SH", "candidate", "buy", "none", rationale="x")]))
    ch.append(freeze_event(cal, "paper_orders", []) | {"computed_at_freeze": True})
    export(w)
    cd = doc(w, "research/candidates.json")
    assert cd["labels"] == ["补建"] and cd["data"]["freeze_state"] == "补建" and cd["data"]["cards"][0]["labels"] == ["补建"]
    assert doc(w, "research/paper_orders.json")["data"]["freeze_state"] == "重算版"


# ---------------------------------------------------------------------------- 缺产物：missing，不是 ok
def test_missing_product_is_missing_and_older_data_is_not_substituted(world):
    shutil.rmtree(world.data_root / "v2/paper_control" / D)
    res = export(world)
    assert "judge/paper_summary.json:missing" in res["not_ok"]
    pp = doc(world, "judge/paper_summary.json")
    assert pp["status"] == "missing" and pp["data"] is None and pp["as_of"] is None and PREV in pp["reason"]
    s = steps(world)["paper_control"]
    assert s["status"] == "missing" and s["missing"] is True and s["as_of"] is None and s["last_available"] == PREV and s["arrived_at"] is None
    assert b"0.123456" not in b"".join(all_bytes((world.out_root / D).resolve()).values())      # 前一天的数没有被拿来顶替
    h = doc(world, "ops/health.json")["data"]
    assert h["overall"] == "仅核心" and "paper_control" in h["not_ok"]


@pytest.mark.parametrize(("victim", "sid", "judge_file"), [
    ("formal/{d}/report.json", "formal_report", None), ("v2/daily/{d}", "daily_v2", None),
    ("v2/regime/regime-v3-test/regime_{d}.parquet", "regime", "judge/regime.json"), ("v2/regime/regime-v4-test", "regime_v4", None)])
def test_each_missing_source_marks_its_step_missing(world, victim, sid, judge_file):
    p = world.data_root / victim.format(d=D)
    shutil.rmtree(p) if p.is_dir() else p.unlink()
    export(world)
    s = steps(world)[sid]
    assert s["status"] == "missing" and s["missing"] is True and s["reason"] and s["as_of"] is None
    if judge_file:
        j = doc(world, judge_file)
        assert j["status"] == "missing" and j["data"] is None


def test_missing_research_and_brain(world):
    shutil.rmtree(world.research_roots[0] / "research/daily" / D)
    export(world)
    s = steps(world)
    assert s["research"]["status"] == "missing" and s["brain"]["status"] == "missing"
    h = doc(world, "ops/health.json")["data"]
    assert "research" in h["not_ok"] and "brain" not in h["not_ok"] and "brain" in h["exempt_not_ok"]      # 大脑缺失单列，不拖整体结论


def test_corrupt_or_wrong_day_sources_are_not_ok(world):
    (world.data_root / "v2/paper_control" / D / "paper_control.json").write_text("{坏的")
    rep = world.data_root / "formal" / D / "report.json"
    rep.write_text(json.dumps({"as_of": PREV}))
    m = world.data_root / "v2/daily" / D / "manifest_20261107T043104.json"
    m.write_text(json.dumps({"rc": 1, "steps": {"features": {"rc": 1}, "regime": {"rc": 0}}}))
    export(world)
    s = steps(world)
    assert doc(world, "judge/paper_summary.json")["status"] == "missing" and s["paper_control"]["status"] == "missing"
    assert s["formal_report"]["status"] == "failed" and PREV in s["formal_report"]["reason"]
    assert s["daily_v2"]["status"] == "failed" and "features" in s["daily_v2"]["reason"]


def test_paper_ledger_stuck_on_an_older_day_is_stale(world):
    pc = paper_control(D)
    pc["tiers"]["aum_1e6"]["end"] = PREV
    _w(world.data_root / "v2/paper_control" / D / "paper_control.json", pc)
    export(world)
    pp = doc(world, "judge/paper_summary.json")
    assert pp["status"] == "stale" and pp["as_of"] == PREV and PREV in pp["reason"]


def test_nothing_frozen_yet(tmp_path):
    w = make_world(tmp_path, freeze=False)
    res = export(w)
    for name in ("candidates", "paper_orders", "brain", "veto_summary"):
        d = doc(w, f"research/{name}.json")
        assert d["status"] == "missing" and d["data"] is None and d["reason"]
    assert doc(w, "ops/ledger.json")["status"] == "missing"
    s = steps(w)
    assert s["ledger_freeze"]["status"] == "missing" and s["ledger_chain"]["status"] == "missing"
    assert res["statuses"]["missing"] == 5 and doc(w, "judge/status.json")["status"] == "ok"


def test_ledger_frozen_for_an_older_day_only(world):
    st = json.loads((world.ledger_dir / "status.json").read_text())
    _w(world.ledger_dir / "status.json", st | {"decision_date": PREV})
    export(world)
    s = steps(world)["ledger_freeze"]
    assert s["status"] == "missing" and s["last_available"] == PREV and D in s["reason"]


def test_ledger_sections_missing_and_verify_failed(world):
    export(world)
    s = steps(world)["ledger_freeze"]
    assert s["status"] == "missing" and "3/4" in s["reason"] and "brain" in s["reason"] and s["detail"]["drift"] == ["premarket"]
    assert s["arrived_at"] == iso(FROZEN)
    st = json.loads((world.ledger_dir / "status.json").read_text())
    _w(world.ledger_dir / "status.json", st | {"chain": {"n": 5, "verify_ok": False}})
    export(world, now=datetime(2026, 11, 6, 19, 0, tzinfo=UTC))
    assert steps(world)["ledger_freeze"]["status"] == "failed"


def test_tampered_chain_fails_closed(world):
    p = world.ledger_dir / "chain.jsonl"
    os.chmod(p, 0o644)
    p.write_bytes(p.read_bytes().replace("浦发银行".encode(), "浦发银航".encode()))
    res = export(world)
    for name in ("candidates", "paper_orders", "brain", "veto_summary"):
        d = doc(world, f"research/{name}.json")
        assert d["status"] == "failed" and d["data"] is None
    assert doc(world, "ops/ledger.json")["status"] == "failed"
    assert steps(world)["ledger_chain"]["status"] == "failed" and res["statuses"]["failed"] == 5
    assert "浦发银航".encode() not in b"".join(all_bytes((world.out_root / D).resolve()).values())


def test_half_written_last_line_is_dropped_not_fatal(world):
    p = world.ledger_dir / "chain.jsonl"
    os.chmod(p, 0o644)
    with open(p, "ab") as f:
        f.write(b'{"kind":"freeze","seq":6,"dec')
    ch = src.read_chain(world.ledger_dir)
    assert ch["hash_ok"] and ch["partial_tail"] and len(ch["rows"]) == 5
    export(world)
    assert doc(world, "ops/ledger.json")["data"]["partial_tail"] is True


# ---------------------------------------------------------------------------- 夜间生产的状态与到达时刻
def _cron(world, lines):
    (world.log_dir / "cron.log").write_text("\n".join(lines) + "\n")


def test_production_states(world):
    export(world)
    h = doc(world, "ops/health.json")["data"]
    p = h["steps"][0]
    assert p["id"] == "production" and p["status"] == "ok" and p["arrived_at"] == "2026-11-06T23:53:01.000000+08:00"
    assert p["detail"]["attempts"] == 1 and p["detail"]["failed_attempts"] == 0 and p["arrived_after_result_visible"] is False
    assert [x["name"] for x in p["detail"]["steps"]] == ["lake", "cninfo"] and p["detail"]["steps"][1]["soft"] is True
    assert p["detail"]["steps"][0] == {"name": "lake", "started_at": "2026-11-06T21:30:09.000000+08:00", "ended_at": "2026-11-06T21:36:20.000000+08:00",
                                       "rc": 0, "soft": False, "status": "ok"}
    assert h["minutes_to_result_visible"] == pytest.approx(57 * 60 + 31 + 59 / 60, abs=0.2) and h["expected_day"] is None
    assert h["overall"] == "仅核心" and h["not_ok"] == ["ledger_freeze"]                    # 账本缺一段

    _cron(world, ["2026-11-07 00:30:07 END=2026-11-06 LAST=2026-11-05 open=1", "2026-11-07 00:40:46 FAILED 2026-11-06 (see x)",
                  "2026-11-07 02:18:21 END=2026-11-06 LAST=2026-11-05 open=1", "2026-11-07 04:06:07 done 2026-11-06"])
    export(world, now=datetime(2026, 11, 6, 19, 0, tzinfo=UTC))
    p = steps(world)["production"]
    assert p["status"] == "ok" and p["reason"] == "失败后重试成功" and p["detail"] == p["detail"] | {"attempts": 2, "failed_attempts": 1,
                                                                                                "retried_after_failure": True}

    _cron(world, ["2026-11-07 00:30:07 END=2026-11-06 LAST=2026-11-05 open=1", "2026-11-07 00:40:46 FAILED 2026-11-06 (see x)"])
    res = export(world, now=datetime(2026, 11, 6, 20, 0, tzinfo=UTC), data_date=D)
    h = doc(world, "ops/health.json")["data"]
    assert h["steps"][0]["status"] == "failed" and h["overall"] == "失败" and h["minutes_to_result_visible"] is None
    js = doc(world, "judge/status.json")
    assert js["status"] == "failed" and js["data"] is None and "judge/status.json:failed" in res["not_ok"]
    assert "FAILED" not in js["reason"] and "cron" not in js["reason"]

    _cron(world, ["2026-11-07 00:30:07 END=2026-11-06 LAST=2026-11-05 open=1"])
    export(world, now=datetime(2026, 11, 6, 21, 0, tzinfo=UTC), data_date=D)
    h = doc(world, "ops/health.json")["data"]
    assert h["steps"][0]["status"] == "unknown" and h["overall"] == "未知" and doc(world, "judge/status.json")["status"] == "unknown"

    (world.log_dir / "cron.log").unlink()
    export(world, now=datetime(2026, 11, 6, 22, 0, tzinfo=UTC), data_date=D)
    assert steps(world)["production"]["status"] == "unknown" and "读不到" in steps(world)["production"]["reason"]


def test_held_and_graded_lines_are_relayed_verbatim(world):
    _cron(world, ["2026-11-07 00:30:07 END=2026-11-06 LAST=2026-11-05 open=1", "2026-11-07 02:53:01 HELD 2026-11-06 (line A finished; V2 waits, see status)"])
    export(world, data_date=D)
    p = steps(world)["production"]
    assert p["status"] == "unknown" and "HELD" in p["reason"] and p["detail"]["held_at"] == "2026-11-06T23:53:01.000000+08:00"
    assert doc(world, "judge/status.json")["status"] == "unknown" and "HELD" not in doc(world, "judge/status.json")["reason"]
    _cron(world, ["2026-11-07 00:30:07 END=2026-11-06 LAST=2026-11-05 open=1", "2026-11-07 02:53:01 done 2026-11-06",
                  "2026-11-07 02:53:05 STALE 2026-11-06 core_only KEY=formal"])
    export(world, now=datetime(2026, 11, 6, 19, 0, tzinfo=UTC))
    p = steps(world)["production"]
    assert p["status"] == "ok" and p["detail"]["grade_raw"] == "core_only" and "STALE core_only" in p["reason"]


def test_arrival_after_result_visible_is_flagged(world):
    _cron(world, ["2026-11-07 00:30:07 END=2026-11-06 LAST=2026-11-05 open=1", "2026-11-09 12:40:00 done 2026-11-06"])     # 北京 11-09 09:40
    export(world, now=datetime(2026, 11, 9, 2, 0, tzinfo=UTC))
    assert steps(world)["production"]["arrived_after_result_visible"] is True
    assert doc(world, "judge/status.json")["data"]["arrived_after_result_visible"] is True
    assert doc(world, "ops/health.json")["data"]["minutes_to_result_visible"] == -15.0


def test_data_date_defaults_to_last_done_not_last_line(world):
    _cron(world, ["2026-11-07 02:53:01 done 2026-11-06", "2026-11-07 09:00:00 done 2026-11-05", "2026-11-08 00:30:04 END=2026-11-07 LAST=2026-11-06 open=0"])
    assert export(world)["data_date"] == D
    with pytest.raises(ValueError):
        export(world, data_date="2026-11-07")           # 周六不是交易日
    with pytest.raises(ValueError):
        export(world, data_date=NEXT)                   # 还没收盘


# ---------------------------------------------------------------------------- 陈旧
def test_stale_when_data_date_is_behind(world):
    res = export(world, now=LATER)
    assert res["data_date"] == D and res["expected_data_date"] == "2026-11-10"
    assert res["statuses"] == {"stale": 9, "missing": 1}
    for rel in ("judge/status.json", "judge/regime.json", "judge/paper_summary.json", "judge/calendar.json", "research/candidates.json",
                "research/paper_orders.json", "ops/health.json", "ops/ledger.json"):
        d = doc(world, rel)
        assert d["status"] == "stale" and d["as_of"] == D and d["expected_as_of"] == "2026-11-10", rel
        assert D in d["reason"] and "2026-11-10" in d["reason"] and d["labels"][-1] == f"陈旧（截至 {D}）"
        assert d["data"] is not None
    assert doc(world, "judge/status.json")["data"]["updated"] is False
    h = doc(world, "ops/health.json")["data"]
    assert h["overall"] == "部分陈旧" and h["stale_trading_days"] == 2
    assert h["expected_day"] == {"date": "2026-11-10", "status": "missing", "reason": "运行日志里没有这一天的夜间生产", "arrived_at": None}
    for s in h["steps"]:
        assert s["expected_as_of"] == "2026-11-10"
        assert s["stale"] is (s["status"] not in ("missing", "unknown")), s["id"]
        if s["status"] == "stale":
            assert s["as_of"] == D and s["missing"] is False
    assert steps(world)["production"]["status"] == "stale" and steps(world)["brain"]["status"] == "stale"


def test_expected_day_shows_tonights_failure(world):
    with open(world.log_dir / "cron.log", "a") as f:
        f.write("2026-11-11 00:30:09 END=2026-11-10 LAST=2026-11-06 open=1\n2026-11-11 00:40:00 FAILED 2026-11-10 (see x)\n")
    export(world, now=LATER)
    ed = doc(world, "ops/health.json")["data"]["expected_day"]
    assert ed["date"] == "2026-11-10" and ed["status"] == "failed"


def test_health_step_shape(world):
    export(world)
    ids = [s["id"] for s in doc(world, "ops/health.json")["data"]["steps"]]
    assert ids == ["production", "formal_report", "research", "brain", "daily_v2", "regime", "regime_v4", "paper_control", "ledger_freeze", "ledger_chain"]
    keys = {"id", "title", "status", "reason", "as_of", "expected_as_of", "arrived_at", "missing", "stale", "arrived_after_result_visible",
            "last_available", "labels", "detail"}
    for s in steps(world).values():
        assert set(s) == keys and s["status"] in core.STATUSES
        if s["status"] == "ok":
            assert s["as_of"] == D and not s["missing"] and not s["stale"]
    s = steps(world)
    assert s["formal_report"]["arrived_at"] == "2026-11-07T01:30:00.000000+08:00"
    assert s["research"]["detail"]["state_raw"] == "partial" and "partial" in s["research"]["reason"]
    assert s["research"]["detail"]["by_status"] == [{"state": "budget", "n": 1}, {"state": "ok", "n": 4}]
    assert s["research"]["detail"]["llm_quota"] == {"day_spent_usd": 0.33, "daily_cap_usd": 0.5, "temporary_until": "2026-11-30", "cap_stopped": True,
                                                    "breach": False}
    assert s["regime_v4"]["labels"] == ["待验证"] and s["brain"]["detail"]["root"] == "line_a_v2_claude"


# ---------------------------------------------------------------------------- 原子性
def test_failed_export_publishes_nothing(world, monkeypatch):
    real = core._write

    def boom(p, data):
        if str(p).endswith("ops/health.json"):
            raise OSError("磁盘满了")
        real(p, data)
    monkeypatch.setattr(core, "_write", boom)
    with pytest.raises(OSError):
        export(world)
    assert not (world.out_root / D).exists() and not (world.out_root / "latest.json").exists() and not (world.out_root / "_gen").exists()
    assert list((world.out_root / ".tmp").iterdir()) == []
    assert len(list((world.out_root / ".failed").iterdir())) == 1          # 隔离，不删


def test_failed_reexport_leaves_published_snapshot_untouched(world, monkeypatch):
    export(world)
    before, target = all_bytes(world.out_root / "_gen"), os.readlink(world.out_root / D)
    latest = (world.out_root / "latest.json").read_bytes()
    _w(world.data_root / "v2/paper_control" / D / "paper_control.json", paper_control(D, ret=-0.07))
    monkeypatch.setattr(core, "verify_snapshot", lambda p: {"ok": False, "errors": ["模拟"], "n_files": 0})
    with pytest.raises(core.ExportError):
        export(world, now=datetime(2026, 11, 6, 19, 0, tzinfo=UTC))
    assert all_bytes(world.out_root / "_gen") == before and os.readlink(world.out_root / D) == target
    assert (world.out_root / "latest.json").read_bytes() == latest


def test_reexport_swaps_atomically_and_keeps_old_generation(world, monkeypatch):
    r1 = export(world)
    old = (world.out_root / D).resolve()
    old_bytes = all_bytes(old)
    _w(world.data_root / "v2/paper_control" / D / "paper_control.json", paper_control(D, ret=-0.07))
    seen = []
    real_replace = os.replace

    def spy(a, b):
        if str(b) == str(world.out_root / D):                 # 换链接的那一刻：新的一代已经完整，旧链接还指着旧的一代
            seen.append((core.verify_snapshot(Path(os.path.dirname(a)) / os.readlink(a))["ok"], os.readlink(b)))
        real_replace(a, b)
    monkeypatch.setattr(os, "replace", spy)
    r2 = export(world, now=datetime(2026, 11, 6, 19, 0, tzinfo=UTC))
    assert seen == [(True, f"_gen/{D}/{r1['generation']}")]
    new = (world.out_root / D).resolve()
    assert r2["published"] and r2["generation"] != r1["generation"] and new != old
    assert doc(world, "judge/paper_summary.json")["data"]["tiers"]["paper_a"]["account_ret"] == -0.07
    assert all_bytes(old) == old_bytes and core.verify_snapshot(old)["ok"] and core.verify_snapshot(new)["ok"]
    assert json.loads((world.out_root / "latest.json").read_bytes())["generation"] == r2["generation"]
    assert list((world.out_root / ".tmp").iterdir()) == []
    assert sorted(x.name for x in world.out_root.iterdir()) == [".tmp", D, "_gen", "latest.json"]


def test_unchanged_content_is_not_republished(world):
    r1 = export(world)
    r2 = export(world, now=datetime(2026, 11, 6, 19, 0, tzinfo=UTC))
    assert r2["published"] is False and r2["unchanged"] is True and r2["generation"] == r1["generation"]
    assert len(list((world.out_root / "_gen" / D).iterdir())) == 1


def test_same_second_generations_do_not_collide_and_backfill_does_not_move_latest(world):
    r1 = export(world)
    _w(world.data_root / "v2/paper_control" / D / "paper_control.json", paper_control(D, ret=-0.07))
    r2 = export(world)
    assert r2["generation"] == r1["generation"] + "-2"
    shutil.copytree(world.data_root / "v2/paper_control" / D, world.data_root / "v2/paper_control" / "2026-11-04")
    r3 = export(world, data_date="2026-11-04")
    assert r3["published"] and r3["latest_moved"] is False
    assert json.loads((world.out_root / "latest.json").read_bytes())["data_date"] == D


def test_source_tree_is_never_written(world, tmp_path):
    def snap():
        out = {}
        for root in (tmp_path / "prod", tmp_path / "logs"):
            for p in sorted(root.rglob("*")):
                st = p.lstat()
                out[str(p)] = (st.st_mode, st.st_mtime_ns, st.st_size, hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None)
        return out
    before = snap()
    export(world)
    export(world, now=LATER)
    assert snap() == before                                   # 连 .lock 都没有碰：没有新文件，没有改时间


# ---------------------------------------------------------------------------- 隐私
def test_canary_appears_zero_times_in_any_exported_file(world, tmp_path):
    read = b"".join(p.read_bytes() for root in (tmp_path / "prod", tmp_path / "logs") for p in root.rglob("*") if p.is_file() and p.suffix != ".parquet")
    for c in CANARY:
        assert c.encode() in read, f"金丝雀 {c} 没有埋进导出会读到的来源里，测试是空的"
    export(world)
    export(world, now=LATER)
    shutil.rmtree(world.data_root / "v2/paper_control" / D)
    export(world, now=datetime(2026, 11, 6, 19, 0, tzinfo=UTC))
    files = all_bytes(world.out_root)
    assert len(files) == 3 * 14 + 1
    for name, b in files.items():
        for c in CANARY:
            assert c.encode() not in b, f"{name} 里出现了金丝雀 {c}"
            assert c.encode("unicode_escape") not in b, name
    for name in files:
        for c in CANARY:
            assert c not in name


def test_privacy_gate_blocks_the_whole_file(world, monkeypatch, capsys):
    real = build.judge_paper

    def leaky(ctx):
        d = real(ctx)
        return d | {"data": d["data"] | {"market_value": 424242.42}}
    monkeypatch.setattr(build, "judge_paper", leaky)
    monkeypatch.setattr(build, "judge_regime", lambda ctx: ctx.env("ok", "x", data={"memo": "账户里还有 30万元"}))
    res = export(world)
    assert sorted(b["path"] for b in res["blocked"]) == ["paper_summary.json", "regime.json"]
    for rel in ("judge/paper_summary.json", "judge/regime.json"):
        d = doc(world, rel)
        assert d["status"] == "failed" and d["reason"] == core.BLOCKED_REASON and d["data"] is None
    blob = b"".join(all_bytes(world.out_root).values())
    assert b"424242" not in blob and "30万".encode() not in blob and b"market_value" not in blob
    assert core.verify_snapshot(world.out_root / D)["ok"]
    _cli_env(monkeypatch, world)
    monkeypatch.setenv("QM_MOBILE_EXPORT", "1")
    monkeypatch.setattr(src, "load_calendar", lambda p: Calendar(DAYS))
    _w(world.data_root / "v2/paper_control" / D / "paper_control.json", paper_control(D, ret=-0.07))
    assert cli(["run", "--date", D]) == 5


def test_no_internal_details_outside_ops(world):
    export(world)
    export(world, now=LATER)
    for name, b in all_bytes(world.out_root).items():
        if "/ops/" in name or name == "latest.json" or name.endswith("index.json"):
            continue
        for word in (b"/home/", b"/tmp/", b"cron", b"t030", b"line_a_v2", b"day_spent", b"usd", b"qm-", b".parquet", b"brain_memo", b"FAILED",
                     str(world.data_root).encode()):
            assert word not in b, (name, word)


def test_package_does_not_import_holdings_or_the_api():
    pkg = REPO / "quantmind/v2/mobile_export"
    for p in pkg.glob("*.py"):
        text = p.read_text(encoding="utf-8")
        for bad in ("holdings", "sqlite3", "quantmind.v2.api", "fastapi", "requests", "httpx", "urllib", "socket", "anthropic", "openai",
                    "assistant", "llm"):
            assert bad not in text.replace("llm_quota", ""), (p.name, bad)


def test_subprocess_run_touches_no_personal_dir_and_loads_no_holdings_code(world, tmp_path):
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
bad = sorted(m for m in sys.modules if m.startswith(("quantmind.v2.holdings", "quantmind.v2.api", "quantmind.v2.exits", "quantmind.v2.assistant",
                                                     "fastapi", "sqlite3", "requests", "httpx")))
print("RESULT " + json.dumps({"rc": rc, "touched": touched, "bad": bad}))
""".replace("__EVENTS__", repr(AUDIT_EVENTS))
    home = tmp_path / "home"
    home.mkdir()
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "PYTHONPATH": str(REPO), "QM_MOBILE_EXPORT": "1",
           "QM_MOBILE_EXPORT_ROOT": str(world.out_root), "QM_MOBILE_EXPORT_DATA_ROOT": str(world.data_root),
           "QM_MOBILE_EXPORT_RESEARCH_ROOTS": ":".join(str(x) for x in world.research_roots), "QM_MOBILE_EXPORT_LOG_DIR": str(world.log_dir),
           "QM_MOBILE_EXPORT_LAKE": str(world.lake)}
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, cwd=tmp_path, check=False)
    line = next(x for x in r.stdout.splitlines() if x.startswith("RESULT "))
    res = json.loads(line[7:])
    assert res == {"rc": 3, "touched": [], "bad": []}, r.stderr[-800:]         # 3：真实时钟下合成数据日已经陈旧
    out = json.loads(r.stdout.splitlines()[0])
    assert out["published"] and out["data_date"] == D
    assert core.verify_snapshot(world.out_root / D)["ok"]
    assert list(home.iterdir()) == []                                          # 没有往 HOME 下写任何东西


# ---------------------------------------------------------------------------- 包装脚本（不起真的 systemd 单元）
SCRIPT = REPO / "scripts/v2/mobile_export.sh"


def _sh(tmp_path, env_extra, *args):
    fake = tmp_path / "fake_run_unit.sh"
    fake.write_text("\n".join(["#!/bin/bash", 'for a in "$@"; do echo "$a"; done > "$FAKE_OUT"', "exit ${FAKE_RC:-0}", ""]))
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path / "home"), "QM_RUN_UNIT": str(fake), "QM_LOCK_DIR": str(tmp_path / "locks"),
           "FAKE_OUT": str(tmp_path / "args.txt"), "QM_PY": "/bin/true", **env_extra}
    return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, env=env, check=False)


def test_wrapper_script_is_off_by_default(tmp_path):
    assert subprocess.run(["bash", "-n", str(SCRIPT)], check=False).returncode == 0
    r = _sh(tmp_path, {})
    assert r.returncode == 0 and "disabled" in r.stdout
    assert not (tmp_path / "args.txt").exists() and not (tmp_path / "locks").exists() and not (tmp_path / "home").exists()


def test_wrapper_script_runs_one_capped_unit_and_returns_its_rc(tmp_path):
    root = tmp_path / "app/snapshots"
    (tmp_path / "app").mkdir()
    (tmp_path / "app/export.enabled").write_text("")
    r = _sh(tmp_path, {"QM_MOBILE_EXPORT_ROOT": str(root), "FAKE_RC": "3"}, "--date", D)
    assert r.returncode == 3 and "finished rc=3" in r.stdout
    args = (tmp_path / "args.txt").read_text().splitlines()
    assert args[args.index("--mem") + 1] == "1G" and "--no-lock" in args
    assert any(a.startswith("v2-mobile-export-") for a in args)
    tail = args[args.index("--") + 1:]
    assert "QM_MOBILE_EXPORT=1" in tail and f"QM_MOBILE_EXPORT_ROOT={root}" in tail
    assert tail[-6:] == ["-u", "-m", "quantmind.v2.mobile_export", "run", "--date", D]
    assert not root.exists()                                 # 脚本自己不建输出目录
    text = "\n".join(x for x in SCRIPT.read_text(encoding="utf-8").splitlines() if not x.lstrip().startswith("#"))      # 只看命令，不看注释
    for bad in ("crontab", "curl", "wget", "systemctl", "kill ", "qm-t035", "rm -"):
        assert bad not in text, bad
