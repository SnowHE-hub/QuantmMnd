"""手机快照导出（APP-B1）.

全部用临时目录里的合成产物：不读生产数据，不联网，不调用模型。
挂了文件审计钩子，每个测试结束都确认没有打开、列出或创建过个人目录。
合成产物里埋了金丝雀（金额、股数、账户名、持仓代码），断言它们在任何导出文件里出现 0 次。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import pytest

from quantmind.v2 import research_root
from quantmind.v2.decision_ledger.chain import Chain
from quantmind.v2.decision_ledger.freeze import make_item
from quantmind.v2.decision_ledger.timing import Calendar, iso
from quantmind.v2.mobile_export import build, core
from quantmind.v2.mobile_export import sources as src
from quantmind.v2.mobile_export import whitelist as wl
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
_writes: list = []            # 以写方式打开过的路径（test_source_tree_is_never_written 用）
_W_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC


def _audit(ev, args):
    if ev in AUDIT_EVENTS and args and ".local/share/quantmind" in str(args[0]):
        _touched.append((ev, str(args[0])))
    if ev == "open" and args and isinstance(args[0], (str, bytes, os.PathLike)):
        mode, flags = (args[1] if len(args) > 1 else None), (args[2] if len(args) > 2 else 0)
        if (isinstance(mode, str) and any(c in mode for c in "wax+")) or (isinstance(flags, int) and flags & _W_FLAGS):
            _writes.append(os.fsdecode(args[0]))
    elif ev in ("os.mkdir", "os.rename", "os.remove", "os.symlink", "os.chmod", "os.utime", "os.truncate") and args:
        _writes.append(os.fsdecode(args[0]) if isinstance(args[0], (str, bytes, os.PathLike)) else str(args[0]))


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


def _drivers(*feats) -> str:
    """评分文件里驱动子项的 JSON。value 是原值（导出不许带出去），holder 是清单外的键。"""
    return json.dumps([{"feature": f, "value": 987654.32, "subscore": 0.9, "direction": 1, "contribution": 12.5, "holder": "金丝雀账户甲"} for f in feats],
                      ensure_ascii=False)


def write_scores(data: Path, d: str) -> Path:
    """当日的四维评分文件（合成）：600109.SH 在研究池、四维齐全、否决有一条无法核查；600000.SH 资金一维覆盖率不足；000001.SZ 不在文件里。
    另有一列 market_value 和一只不在名单上的金丝雀代码：导出只读点名的几列、名单上的几行。"""
    rows = {}
    for t, flow_ok in (("600109.SH", True), ("600000.SH", False), ("688999.SH", True)):
        r = {"in_pool": True, "industry_sw_l1": "非银金融", "composite_eqw": 61.25, "veto": False, "veto_rules": "",
             "veto_unknown": "veto_holder_reduction" if t == "600109.SH" else "", "market_value": 31415926.0, "owner": "金丝雀账户甲"}
        for p in build.PILLAR_CN:
            thin = p == "flow" and not flow_ok
            r |= {f"score_{p}": float("nan") if thin else 64.5, f"coverage_{p}": 0.3 if thin else 0.875, f"n_{p}": "2/8" if thin else "7/8",
                  f"drivers_{p}": None if thin else _drivers(f"{p[0]}_a", f"{p[0]}_b", f"{p[0]}_c", f"{p[0]}_d")}
        rows[t] = r
    df = pd.DataFrame.from_dict(rows, orient="index")
    df.index.name = "ticker"
    p = data / "v2/pillars/scores" / build.pillars_rule_version() / f"{d}.parquet"
    p.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(p)
    return p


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
    write_scores(data, D)
    rs = data / "research/daily" / D                       # 11-06 早于 Claude 根的生效日：只看主根（D1 事后改动 17）
    _w(rs / "status.json", {"as_of": D, "state": "partial", "n_selected": 5, "n_ok": 4, "by_status": {"ok": 4, "budget": 1}, "cost_rmb": 987654.32,
                            "ledger": "/x/金丝雀账户甲.jsonl", "day_spent_usd": 0.33, "daily_cap_usd": 0.5, "temporary_until": "2026-11-30",
                            "cap_stop": "日上限：已用 987654.32"})
    _w(rs / "brain_memo.json", {"as_of": D, "flags": [{"ticker": "688999.SH", "note": "CANARYNOTE 金丝雀账户甲 987654.32"}]})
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
        # 链上也埋金丝雀（Judge I-1）：清单外的键、清单内但类型或范围不对的值，都不许出去
        ch.append(freeze_event(cal, "premarket", [
            make_item(D, "premarket", "600109.SH", "candidate", "buy", "none", name="国金证券", rationale="四维合成靠前", evidence_ids=["a", "b"], rank=1,
                      composite=71.5, entry_low=9.8, entry_high=987654.32, stop=31415926, weight=31415926, industry="证券",
                      lot_value=987654.32, qty=31415926, memo="CANARYNOTE", owner="金丝雀账户甲", ens_pct="金丝雀账户甲",
                      risk_flags=[{"kind": "event", "text": "公告", "holder": "金丝雀账户甲"}])],
            context={"view": "public_no_account", "veto_count": 3, "acct_total": 987654.32, "owner": "金丝雀账户甲", "excluded": {"否决命中": 2},
                     "style": {"style": "均衡", "exposure_cap": 31415926, "who": "688999.SH"}}))
        ch.append({"kind": "drift", "key": f"drift:{D}:premarket:x", "decision_date": D, "section": "premarket", "note": "重算版不同",
                   "old_sha256": "a" * 64, "new_sha256": "b" * 64})
        ok = {"status": "ok", "at": iso(FROZEN), "backfilled": False, "reconstructed": False, "n_items": 1}
        _w(led / "status.json", {"run_at": iso(FROZEN), "decision_date": D, "all_ok": False, "n_ok": 3, "n_sections": 4, "any_backfilled": False,
                                 "sections": {"paper_orders": ok, "veto": ok, "premarket": ok,
                                              "brain": {"status": "missing", "at": iso(FROZEN),
                                                        "reason": f"没有 research/daily/{D}/brain_memo.json（大脑当天没有运行）"}},     # freeze.py 的原句（S1 增补 F）
                                 "drift": ["premarket"], "chain": {"n": 5, "verify_ok": True}, "views": {"n": 0}})
    for p in (tmp / "prod").rglob("*"):
        if p.is_file():
            os.utime(p, (MTIME, MTIME))
    for p in logs.rglob("*"):
        if p.is_file():
            os.utime(p, (MTIME, MTIME))
    return src.Paths(data_root=data, claude_root=claude, log_dir=logs, lake=lake, out_root=tmp / "qm_app/snapshots",
                     marker=tmp / "qm_app/export.enabled", allow_roots=(tmp,), gw_state=tmp / "state/qm-mobile")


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
    monkeypatch.setenv("QM_MOBILE_EXPORT_CLAUDE_ROOT", str(paths.claude_root))
    monkeypatch.setenv("QM_MOBILE_EXPORT_LOG_DIR", str(paths.log_dir))
    monkeypatch.setenv("QM_MOBILE_EXPORT_LAKE", str(paths.lake))
    monkeypatch.setenv("QM_MOBILE_EXPORT_ALLOW_ROOT", str(paths.out_root.parent.parent))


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
    def paths(**kw):
        return src.Paths(**{**world.__dict__, "marker": tmp_path / "m", **kw})
    (tmp_path / "repo/.git").mkdir(parents=True)
    for bad in (world.data_root / "v2/mobile", world.log_dir / "x", world.lake / "x", tmp_path / "repo/sub/snapshots",
                tmp_path / ".local/share/quantmind/personal/x"):
        with pytest.raises(ValueError):
            paths(out_root=bad).check()
    with pytest.raises(ValueError):
        paths(data_root=tmp_path / ".local/share/quantmind/personal").check()
    with pytest.raises(ValueError):                         # 白名单前缀之外
        paths(out_root=tmp_path / "ok/snapshots", allow_roots=(tmp_path / "elsewhere",)).check()
    with pytest.raises(ValueError):                         # 缺省只允许 ~/qm_app
        src.Paths(out_root=tmp_path / "ok/snapshots", marker=tmp_path / "m").check()
    paths(out_root=tmp_path / "ok/snapshots").check()


def test_symlink_cannot_smuggle_output_or_sources_into_a_personal_dir(world, tmp_path, monkeypatch):
    """Judge I-2：字面检查在 resolve 之前，名字无害的符号链接以前能绕过去。

    假目录在临时目录里。它的名字不带真的个人目录前缀，而是把被检查的前缀换成一个记号：
    别的测试模块也挂着查那个前缀的审计钩子，这里真建一个带前缀的目录会让它们全部报错。
    """
    monkeypatch.setattr(src, "PERSONAL", "PERSONAL_MARK_FOR_TEST")
    fake = tmp_path / "fakehome/PERSONAL_MARK_FOR_TEST/personal_FAKE"
    fake.mkdir(parents=True)
    (tmp_path / "innocent").symlink_to(fake)
    (tmp_path / "repo/.git").mkdir(parents=True)
    (tmp_path / "plain").symlink_to(tmp_path / "repo")
    for kw in ({"out_root": tmp_path / "innocent/snapshots"}, {"data_root": tmp_path / "innocent"}, {"log_dir": tmp_path / "innocent/logs"},
               {"claude_root": tmp_path / "innocent"}, {"out_root": tmp_path / "plain/snapshots"}):
        with pytest.raises(ValueError):
            src.Paths(**{**world.__dict__, **kw}).check()
        with pytest.raises(ValueError):
            export(src.Paths(**{**world.__dict__, **kw}))
    assert list(fake.iterdir()) == [] and not (tmp_path / "repo/snapshots").exists()


# ---------------------------------------------------------------------------- 清单与哈希
def test_three_trees_and_hashes_recompute_independently(world):
    res = export(world)
    assert res["published"] and res["data_date"] == D and res["blocked"] == []
    root = world.out_root / D
    assert root.is_symlink() and sorted(x.name for x in root.iterdir()) == ["index.json", "judge", "ops", "research", "users"]
    latest = json.loads((world.out_root / "latest.json").read_bytes())
    ib = (root / "index.json").read_bytes()
    assert latest["data_date"] == D and latest["index_sha256"] == hashlib.sha256(ib).hexdigest()
    index = json.loads(ib)
    n = 0
    assert core.TREES == ("judge", "research", "ops", "users/u01")
    for t in core.TREES:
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
    assert n == res["n_files"] == 21          # C15 起 judge/ 多一份 experiments.json；C16 再多一份 arena.json
    assert core.verify_snapshot(root) == {"ok": True, "errors": [], "n_files": 21, "data_date": D, "content_key": index["content_key"]}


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
    assert a == b and len(a) == 26          # C15：+ judge/experiments.json；C16：+ judge/arena.json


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
    assert res["statuses"] == {"ok": 18, "missing": 3} and res["not_ok"] == ["judge/arena.json:missing", "research/brain.json:missing", "research/review.json:missing"]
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
    shutil.rmtree(world.data_root / "research/daily" / D)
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
    td = doc(w, "users/u01/today.json")
    assert td["status"] == "ok" and td["data"]["items"] == {} and td["data"]["empty_reasons"]
    s = steps(w)
    assert s["ledger_freeze"]["status"] == "missing" and s["ledger_chain"]["status"] == "missing"
    assert res["statuses"]["missing"] == 8 and doc(w, "judge/status.json")["status"] == "ok"          # C16：+ judge/arena.json（合成世界里没有 arena 目录）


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
    assert steps(world)["ledger_chain"]["status"] == "failed" and res["statuses"]["failed"] == 6
    assert doc(world, "users/u01/today.json")["data"]["items"] == {}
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
    assert res["statuses"] == {"stale": 14, "ok": 4, "missing": 3}          # C15：experiments.json 同记分牌，as_of 写应到日
    cal = doc(world, "judge/calendar.json")                 # 日历没有陈旧这回事（Judge A20）
    assert cal["status"] == "ok" and cal["as_of"] == "2026-11-10" and cal["labels"] == []
    for rel in ("judge/status.json", "judge/regime.json", "judge/paper_summary.json", "research/candidates.json",
                "research/paper_orders.json", "ops/health.json", "ops/ledger.json", "users/u01/today.json"):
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
    assert s["regime_v4"]["labels"] == ["待验证"] and s["brain"]["detail"]["root"] == "line_a_v2"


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
    assert snap() == before                                   # 没有新文件，没有改时间
    # 上面的比对抓不住“以追加模式打开已有的 .lock”（Judge J3）：再用审计钩子查一遍，源目录下没有任何路径被以写方式碰过
    _writes.clear()
    export(world, now=datetime(2026, 11, 6, 19, 0, tzinfo=UTC))
    export(world, now=LATER)
    hit = [w for w in _writes if w.startswith((str(tmp_path / "prod"), str(tmp_path / "logs")))]
    assert hit == [] and any(w.startswith(str(world.out_root)) for w in _writes)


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
    assert len(files) == 3 * 26 + 1          # C15、C16：每代多一份 judge/experiments.json、judge/arena.json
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
        if "/ops/" in name or "/users/" in name or name == "latest.json" or name.endswith("index.json"):
            continue
        for word in (b"/home/", b"/tmp/", b"cron", b"t030", b"line_a_v2", b"day_spent", b"usd", b"qm-", b".parquet", b"brain_memo", b"FAILED",
                     str(world.data_root).encode()):
            assert word not in b, (name, word)


PKG_BANNED = ("holdings", "sqlite3", "quantmind.v2.api", "fastapi", "requests", "httpx", "urllib", "socket", "anthropic", "openai", "assistant", "llm")
PKG_BANNED_MODULES = ("socketserver", "socketio", "litellm", "pysqlite3",   # 拆不开的连写模块名：只用于导入规则（事后改动 28.7）
                      "websocket", "websockets")                          # 28.8：对环境里全部顶层模块自查后补上的两个联网库
PKG_DYNAMIC = ("importlib", "__import__", "import_module")              # 动态导入的入口（事后改动 28.8）
PKG_EXEC_NAMES = ("exec", "eval", "compile", "vars", "globals", "__import__", "builtins", "__builtins__")   # 28.9：裸名字出现就算（re.compile 是属性，不算）
PKG_EXEC_MODULES = ("builtins", "runpy", "pkgutil", "zipimport", "ctypes", "marshal")                   # 28.9：导入就算

# ---- 28.10：白名单。导出包现在确实用到的东西（2026-11-20 统计），表外的一律判失败；表要刚好够用（见 test_28_10_whitelists_are_exactly_what_the_package_uses）
PKG_ALLOWED_IMPORTS = frozenset({
    "__future__.annotations", "argparse", "collections.Counter", "collections.abc.Callable", "dataclasses.dataclass", "dataclasses.field",
    "datetime.UTC", "datetime.datetime", "hashlib", "json", "math", "os", "pandas", "pathlib.Path", "re", "secrets", "subprocess", "sys", "time",
    "yaml", "zoneinfo.ZoneInfo", "quantmind.v2.research_root",
    "quantmind.v2.decision_ledger.chain.GENESIS", "quantmind.v2.decision_ledger.chain.record_hash", "quantmind.v2.decision_ledger.freeze.tier_alias",
    "quantmind.v2.decision_ledger.privacy", "quantmind.v2.decision_ledger.privacy.find_violation", "quantmind.v2.decision_ledger.privacy.scrub",
    "quantmind.v2.decision_ledger.report.did_valid", "quantmind.v2.decision_ledger.report.merged_did",
    "quantmind.v2.decision_ledger.timing.Calendar", "quantmind.v2.decision_ledger.timing.close_of", "quantmind.v2.decision_ledger.timing.iso",
    "quantmind.v2.decision_ledger.timing.parse_ts", "quantmind.v2.decision_ledger.timing.utcnow", "quantmind.v2.decision_ledger.users",
    "quantmind.v2.mobile_export.build", "quantmind.v2.mobile_export.core", "quantmind.v2.mobile_export.core.envelope", "quantmind.v2.mobile_export.core.gate",
    "quantmind.v2.mobile_export.core.with_staleness", "quantmind.v2.mobile_export.sources", "quantmind.v2.mobile_export.whitelist"})
PKG_ALLOWED_DUNDER_ATTRS = frozenset({"__name__"})
PKG_ALLOWED_DUNDER_NAMES = frozenset({"__file__", "__name__"})
PKG_ALLOWED_SYS = frozenset({"stderr"})
PKG_ALLOWED_OS = frozenset({"O_CREAT", "O_EXCL", "O_RDONLY", "O_WRONLY", "chmod", "close", "environ", "fsync", "getpid", "open", "path", "readlink",
                            "rename", "replace", "symlink", "write"})
PKG_ALLOWED_OS_PATH = frozenset({"basename", "join", "realpath"})
PKG_ALLOWED_BUILTINS = frozenset({
    "BaseException", "Exception", "FileNotFoundError", "KeyError", "LookupError", "OSError", "RuntimeError", "SystemExit", "ValueError", "__name__",
    "any", "bool", "bytes", "dict", "enumerate", "float", "frozenset", "hasattr", "int", "isinstance", "len", "list", "max", "min", "next", "object",
    "open", "print", "property", "round", "set", "sorted", "str", "sum", "tuple", "type"})          # getattr、setattr、vars、globals、eval、exec、compile、__import__ 都不在表里
PKG_NO_ALIAS = ("os", "sys", "subprocess", "builtins")                  # 改名导入之后的属性访问会逃过 sys./os. 的检查
PKG_MODULE_NAMES = ("os", "sys", "subprocess")                          # 28.12（W-1）：不论本文件有没有导入，这三个名字都只许作属性访问的左边
# 28.12（W-2）：导入绑定的每个名字（模块，或 from 导入的类、函数）上能取的属性，按导入全名一名一张表；os、sys、os.path 用上面 28.10 的表，subprocess 用形状检查。
# 只看名字后面的第一个属性：pd.compat._optional 记作 pandas.compat。S1 合入时往对应的表里加项（新名字就加一张表）。
PKG_ALLOWED_ATTRS = {
    "argparse": frozenset({"ArgumentParser"}),
    "datetime.datetime": frozenset({"fromtimestamp", "strptime"}),
    "hashlib": frozenset({"sha256"}),
    "json": frozenset({"dumps", "loads"}),
    "math": frozenset({"isfinite"}),
    "pandas": frozenset({"Timestamp", "read_parquet"}),
    "pathlib.Path": frozenset({"home"}),
    "re": frozenset({"Pattern", "compile"}),
    "secrets": frozenset({"token_hex"}),
    "time": frozenset({"sleep"}),
    "yaml": frozenset({"safe_load"}),
    "quantmind.v2.decision_ledger.privacy": frozenset({"_CODE6", "_EXCHANGE_FIRST"}),
    "quantmind.v2.decision_ledger.timing.Calendar": frozenset({"load"}),
    "quantmind.v2.decision_ledger.users": frozenset({"OWNER", "batch_state", "merged_actions"}),
    "quantmind.v2.mobile_export.build": frozenset({"REPO", "build_trees", "make_ctx"}),
    "quantmind.v2.mobile_export.core": frozenset({"SCHEMA", "publish", "verify_latest", "verify_snapshot", "write_last_run"}),
    "quantmind.v2.mobile_export.sources": frozenset({"DATE_RE", "Paths", "cron_events", "cron_log_start", "day_steps", "enabled", "last_dated_dir", "last_done",
                                                     "load_calendar", "mtime_iso", "paths_from_env", "read_chain", "read_json", "read_jsonl", "regime_day"}),
    "quantmind.v2.mobile_export.whitelist": frozenset({"CARD", "CONTEXT", "DETAIL", "DROP", "integer", "keep", "num", "record", "text"}),
    "quantmind.v2.research_root": frozenset({"Pick", "claude_root", "memo_usable", "pick"}),
}
# 28.13（做法 B）：导出包源码里出现过的全部属性名（x.名字 的“名字”，不论左边是模块、对象实例还是表达式），表要刚好够用。
# 新功能用到新的属性名就改表并在预登记里记一笔；gi_frame、f_globals、unsafe_load、compat、read_pickle 这类现在没用过的一律拦下
PKG_ALLOWED_ATTR_NAMES = frozenset({
    "ArgumentParser", "CARD", "CONTEXT", "DATE_RE", "DETAIL", "DROP", "OWNER", "O_CREAT", "O_EXCL", "O_RDONLY", "O_WRONLY", "Paths", "Pattern",
    "Pick", "REPO", "SCHEMA", "Timestamp", "_CODE6", "_EXCHANGE_FIRST", "__name__", "add", "add_argument", "add_parser", "add_subparsers", "all",
    "allow_roots", "append", "argmin", "astimezone", "astype", "basename", "batch_state", "between", "build_trees", "cal", "chain", "check", "chmod",
    "claude_root", "close", "cmd", "compile", "cron_events", "cron_log_start", "d", "data_root", "date", "day_steps", "days", "decode", "dropped",
    "dry_run", "dumps", "e", "empty", "enabled", "encode", "endswith", "env", "environ", "events", "exists", "extend", "fromtimestamp", "fsync",
    "gen", "get", "getpid", "glob", "group", "groups", "gw_state", "hexdigest", "home", "iloc", "index", "integer", "is_dir", "is_file",
    "is_integer", "is_trading", "isfinite", "item", "items", "iterdir", "iterrows", "join", "keep", "lake", "last_dated_dir", "last_done",
    "latest_closed", "ledger_dir", "ledger_status", "load", "load_calendar", "loads", "loc", "local_tz", "log_dir", "log_start", "lower", "make_ctx",
    "marker", "match", "memo_usable", "merged_actions", "mkdir", "mtime_iso", "name", "next_session", "now", "num", "open", "out_root", "parent",
    "parents", "parse_args", "path", "paths", "paths_from_env", "pick", "publish", "read_bytes", "read_chain", "read_json", "read_jsonl",
    "read_parquet", "read_text", "readlink", "realpath", "record", "regime", "regime_day", "regime_error", "relative_to", "rename", "replace",
    "research_claude", "research_pick", "resolve", "result_visible_at", "rglob", "rstrip", "run", "safe_load", "setdefault", "sha256", "sleep",
    "split", "splitlines", "st_mtime", "startswith", "stat", "stderr", "stdout", "stem", "strftime", "strip", "strptime", "symlink", "text",
    "to_numpy", "token_hex", "total_seconds", "usable", "user", "values", "verify_latest", "verify_snapshot", "visible", "with_name", "write",
    "write_last_run"})
GIT_REV_PARSE = ("git", "-C", None, "rev-parse", "--short", "HEAD")      # 28.10（U-2）：None 这一项是任意表达式，其余必须是这几个字面量
GIT_KEYWORDS = frozenset({"capture_output", "text", "check"})


def _is_git_rev_parse(node) -> bool:
    """subprocess 唯一许可的写法（事后改动 28.10）：subprocess.run(["git", "-C", <表达式>, "rev-parse", "--short", "HEAD"], 关键字参数)，
    列表恰好 6 项，关键字只许 capture_output、text、check 且值是常量。"""
    import ast
    f = node.func
    if not (isinstance(f, ast.Attribute) and f.attr == "run" and isinstance(f.value, ast.Name) and f.value.id == "subprocess"):
        return False
    if len(node.args) != 1 or not isinstance(node.args[0], ast.List) or len(node.args[0].elts) != len(GIT_REV_PARSE):
        return False
    for want, got in zip(GIT_REV_PARSE, node.args[0].elts, strict=True):
        if want is not None and not (isinstance(got, ast.Constant) and got.value == want):
            return False
    return all(k.arg in GIT_KEYWORDS and isinstance(k.value, ast.Constant) for k in node.keywords)


def _is_module(full: str) -> bool:
    """from 导入的东西是不是模块。quantmind 下按文件判断；包外的 from 导入当作非模块，由 28.12 的相等检查核对它们确实不是模块。"""
    if not full.startswith("quantmind."):
        return False
    p = REPO.joinpath(*full.split("."))
    return p.with_suffix(".py").is_file() or (p / "__init__.py").is_file()


def _import_bindings(tree) -> dict:
    """28.12：按作用域（模块、函数、类、lambda）找每个名字节点由哪条导入绑定：{id(Name 节点): (导入全名, 是不是模块)}。
    导入只在它所在的作用域及内层生效，内层的导入覆盖外层的同名绑定（S1 的 series.py 在一个函数里 import pyarrow.compute as pc，另一个函数里 pc 是普通变量）。"""
    import ast
    scopes = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)

    def direct(scope) -> dict:
        b, stack = {}, list(ast.iter_child_nodes(scope))
        while stack:
            n = stack.pop()
            if isinstance(n, scopes):
                continue
            if isinstance(n, ast.Import):
                for x in n.names:
                    b[x.asname or x.name.split(".")[0]] = (x.name if x.asname else x.name.split(".")[0], True)
            elif isinstance(n, ast.ImportFrom):
                mod = "." * n.level + (n.module or "")
                for x in n.names:
                    full = f"{mod}.{x.name}" if mod else x.name
                    b[x.asname or x.name] = (full, _is_module(full))
            stack.extend(ast.iter_child_nodes(n))
        return b

    out = {}
    todo = [(tree, {})]
    while todo:
        node, env = todo.pop()
        if isinstance(node, scopes):
            env = {**env, **direct(node)}
        if isinstance(node, ast.Name) and node.id in env:
            out[id(node)] = env[node.id]
        todo.extend((c, env) for c in ast.iter_child_nodes(node))
    return out


def _usage(tree) -> dict:
    """语法树里实际用到的：导入的全名（from a import b 记作 a.b）、双下划线的属性和名字、sys./os./os.path. 的属性、内建名字（调用或引用）、
    改名导入的 os/sys/subprocess/builtins、不合许可形状的 subprocess 用法；28.12 加：导入绑定的名字上取的属性（按导入全名），
    以及模块名字出现在属性访问左边以外的地方（赋值、放进容器、默认参数、传参、return……）。"""
    import ast
    import builtins
    names = set(dir(builtins))
    u = {k: set() for k in ("imports", "dunder_attrs", "dunder_names", "sys", "os", "os_path", "builtins", "alias", "subprocess", "attrs", "module_name",
                            "attr_names", "scope_tricks")}
    ok_func = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call) and _is_git_rev_parse(n)}
    bound = _import_bindings(tree)
    left = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    for n in ast.walk(tree):                                            # 28.13：全部属性名；global、nonlocal；类里（含类的方法里）的导入
        if isinstance(n, ast.Attribute):
            u["attr_names"].add(n.attr)
        elif isinstance(n, ast.MatchClass):                              # 28.14（Y-1）：case X(名字=...) 运行时会取属性
            u["attr_names"] |= set(n.kwd_attrs)
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            u["scope_tricks"].add(f"{type(n).__name__.lower()}@{n.lineno}")
        elif isinstance(n, ast.ClassDef):
            u["scope_tricks"] |= {f"class_import@{b.lineno}" for b in ast.walk(n) if isinstance(b, (ast.Import, ast.ImportFrom))}
    for n in ast.walk(tree):
        if isinstance(n, ast.Name):
            full, is_mod = bound.get(id(n), (None, False))
            if (is_mod or n.id in PKG_MODULE_NAMES) and id(n) not in left:
                u["module_name"].add(f"{n.id}@{n.lineno}")
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and id(n.value) in bound:
            full = bound[id(n.value)][0]
            if full not in PKG_MODULE_NAMES:
                u["attrs"].add(f"{full}.{n.attr}")
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for x in n.names:
                u["imports"].add(x.name)
                if x.asname and x.name.split(".")[0] in PKG_NO_ALIAS:
                    u["alias"].add(x.name)
        elif isinstance(n, ast.ImportFrom):
            mod = "." * n.level + (n.module or "")
            for x in n.names:
                u["imports"].add(f"{mod}.{x.name}" if mod else x.name)
        elif isinstance(n, ast.Attribute):
            if n.attr.startswith("__") and n.attr.endswith("__"):
                u["dunder_attrs"].add(n.attr)
            if isinstance(n.value, ast.Name) and n.value.id == "sys":
                u["sys"].add(n.attr)
            if isinstance(n.value, ast.Name) and n.value.id == "os":
                u["os"].add(n.attr)
            if isinstance(n.value, ast.Attribute) and n.value.attr == "path" and isinstance(n.value.value, ast.Name) and n.value.value.id == "os":
                u["os_path"].add(n.attr)
            if isinstance(n.value, ast.Name) and n.value.id == "subprocess" and id(n) not in ok_func:
                u["subprocess"].add(n.attr)
        elif isinstance(n, ast.Name):
            if n.id.startswith("__") and n.id.endswith("__"):
                u["dunder_names"].add(n.id)
            if isinstance(n.ctx, ast.Load) and n.id in names:
                u["builtins"].add(n.id)
    return u


# 28.16：S1（导出图表序列）合入时按实际用到的补齐，逐项来历见 D1 预登记 28.16。只增不减；28.10 的相等检查照旧。
PKG_ALLOWED_IMPORTS = PKG_ALLOWED_IMPORTS | frozenset({"contextlib", "pyarrow", "pyarrow.compute", "pyarrow.parquet", "quantmind.v2.forward.paper_control", "quantmind.v2.mobile_export.series"})
PKG_ALLOWED_BUILTINS = PKG_ALLOWED_BUILTINS | frozenset({"AttributeError", "IndexError", "TypeError", "abs", "all", "range", "zip"})
for _m, _a in {"contextlib": frozenset({"suppress"}), "math": frozenset({"ceil"}), "pandas": frozenset({"DataFrame", "concat", "to_datetime"}), "pyarrow": frozenset({"array", "string"}), "pyarrow.compute": frozenset({"is_in"}), "pyarrow.parquet": frozenset({"ParquetFile"}), "quantmind.v2.forward.paper_control": frozenset({"FORMAL", "SLIP_BP", "net_flows", "replay"}), "quantmind.v2.mobile_export.build": frozenset({"M1_CONSTANTS"}), "quantmind.v2.mobile_export.series": frozenset({"_capped", "attach"}), "quantmind.v2.mobile_export.whitelist": frozenset({"TICKER_RE"})}.items():
    PKG_ALLOWED_ATTRS[_m] = PKG_ALLOWED_ATTRS.get(_m, frozenset()) | _a
PKG_ALLOWED_ATTR_NAMES = PKG_ALLOWED_ATTR_NAMES | frozenset({"DataFrame", "FORMAL", "M1_CONSTANTS", "ParquetFile", "SLIP_BP", "TICKER_RE", "_capped", "array", "at", "attach", "cast", "ceil", "chart_errors", "column", "concat", "copy", "cummax", "default_claude", "drop_duplicates", "dt", "export_errors", "filter", "groupby", "has_min_max", "is_in", "isin", "ledger_checked_cache", "max", "merge", "metadata", "min", "names", "net_flows", "num_row_groups", "num_rows", "read_row_group", "reindex", "replay", "reset_index", "row_group", "schema_arrow", "set_index", "slice", "sort_index", "sort_values", "statistics", "str", "string", "suppress", "to_datetime", "to_pandas", "where"})


PKG_WHITELISTS = (("imports", PKG_ALLOWED_IMPORTS), ("dunder_attrs", PKG_ALLOWED_DUNDER_ATTRS), ("dunder_names", PKG_ALLOWED_DUNDER_NAMES),
                  ("sys", PKG_ALLOWED_SYS), ("os", PKG_ALLOWED_OS), ("os_path", PKG_ALLOWED_OS_PATH), ("builtins", PKG_ALLOWED_BUILTINS),
                  ("attrs", frozenset(f"{m}.{a}" for m, s in PKG_ALLOWED_ATTRS.items() for a in s)),      # 28.12：属性表摊平成“全名.属性”
                  ("attr_names", PKG_ALLOWED_ATTR_NAMES))                                                   # 28.13：全局属性名
PKG_MUST_BE_EMPTY = ("alias", "subprocess", "module_name", "scope_tricks")


def _outside_whitelist(tree) -> list:
    """28.10：表外的一律算违规；改名导入 os/sys/subprocess/builtins、不合许可形状的 subprocess 用法也算；28.12：模块名字只许作属性访问的左边。"""
    u = _usage(tree)
    hits = [(f"not_allowed_{k}", x) for k, allowed in PKG_WHITELISTS for x in sorted(u[k] - allowed)]
    hits += [(k, x) for k in PKG_MUST_BE_EMPTY for x in sorted(u[k])]
    return hits


def _exec_and_subprocess(tree) -> list:
    """28.9（第二道检查）：(a) 裸名字 exec、eval、compile、vars、globals、__import__、builtins、__builtins__ 出现就算，属性 .__builtins__、.__import__ 也算；
    (b) subprocess 只许 _is_git_rev_parse 那一种写法（28.10 起收紧）；改名导入、from subprocess import、别的用法都算。"""
    import ast
    hits = []
    ok_attr = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call) and _is_git_rev_parse(n)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in PKG_EXEC_NAMES:
            hits.append(("exec_name", node.id))
        elif isinstance(node, ast.Attribute) and node.attr in ("__builtins__", "__import__"):
            hits.append(("exec_attr", node.attr))
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "subprocess" and id(node) not in ok_attr:
            hits.append(("subprocess", node.attr))
        elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "subprocess":
            hits.append(("subprocess", "from"))
        elif isinstance(node, ast.Import) and any(a.name == "subprocess" and a.asname for a in node.names):
            hits.append(("subprocess", "as"))
    return hits


def _module_pieces(m: str) -> set:
    """模块名按 . 分段，每段再按 _ 拆开、去掉末尾数字（事后改动 28.7）：llm_keys→llm、mobile_holdings→holdings、urllib3→urllib。"""
    out = set()
    for seg in m.split("."):
        out.add(seg)
        out.add(seg.rstrip("0123456789"))
        out |= {x.rstrip("0123456789") for x in seg.split("_")}
    return out - {""}


def _banned_module(m: str) -> list:
    """一个模块名命中哪些禁用名字（28.5 禁用表 + 28.7 拆段 + 28.7、28.8 连写名字表）。导入语句（_banned_in）和传递导入（28.11）共用这一条。"""
    pieces = _module_pieces(m)
    return [b for b in PKG_BANNED + PKG_BANNED_MODULES if b in pieces or b.rstrip("0123456789") in pieces or m == b or m.startswith(b + ".")]


def _banned_in(text: str) -> list:
    """导出包的包边界检查：返回违规的清单，空清单才算干净。先对源码做 NFKC 归一（28.9：Python 会把标识符里的全角字母归一），再在语法树和文字上跑：

    一、白名单（28.10，主防线）：导入的全名、双下划线的属性和名字、sys./os./os.path. 的属性、内建名字（调用或引用）都只许导出包现在用到的那些；
        os/sys/subprocess/builtins 不许改名导入；subprocess 只许 _is_git_rev_parse 那一种写法。getattr、setattr、vars、globals 不在内建名字白名单里，
        所以“getattr(builtins, ...)”一类由白名单覆盖（28.9 时靠禁 builtins、__builtins__ 两个裸名字顺带覆盖，没有单独的判断）。
        28.12：导入绑定的每个名字上取的属性也只许表里那些（PKG_ALLOWED_ATTRS，按作用域找绑定）；模块名字（含 os、sys、subprocess）只许作属性访问的左边。
        28.13：全部属性名（不论左边是什么）只许 PKG_ALLOWED_ATTR_NAMES 里那些；不许 global、nonlocal，不许在类里导入。
        本测试防的是无意引入依赖和常见的混淆写法；更深的故意混淆交给代码审查，28.13 起不再按轮补禁用表。
    二、禁用规则（28.5 到 28.9，第二道）：
        28.5 导入语句里模块名的任何一段是禁用名字，或源码文字里以完整单词出现（前后不是字母、数字、下划线，不分大小写）；
        28.7 模块名每段再按 _ 拆开、去掉末尾数字后比（llm_keys、mobile_holdings、urllib3），另加连写名字表；
        28.8 出现 importlib、__import__、import_module 就算（动态导入）；连写名字表补 websocket、websockets；
        28.9 裸名字 exec、eval、compile、vars、globals、__import__、builtins、__builtins__，属性 .__builtins__、.__import__，导入 builtins、runpy、pkgutil、
             zipimport、ctypes、marshal，以及不合许可形状的 subprocess。
    """
    import ast
    import unicodedata
    text = unicodedata.normalize("NFKC", text)
    hits = []
    tree = ast.parse(text)
    hits += _outside_whitelist(tree)
    for node in ast.walk(tree):
        mods = [a.name for a in node.names] if isinstance(node, ast.Import) else \
               [node.module or ""] + [f"{node.module}.{a.name}" for a in node.names] if isinstance(node, ast.ImportFrom) else []
        for m in mods:
            hits += [("import", m, b) for b in _banned_module(m)]
            hits += [("exec_import", m) for b in PKG_EXEC_MODULES if m == b or m.startswith(b + ".")]
    hits += _exec_and_subprocess(tree)
    hits += [("word", b) for b in PKG_BANNED if re.search(r"(?<![A-Za-z0-9_])" + re.escape(b) + r"(?![A-Za-z0-9_])", text, re.IGNORECASE)]
    hits += [("dynamic", x) for x in PKG_DYNAMIC if x in text]
    return hits


def test_package_does_not_import_holdings_or_the_api():
    pkg = REPO / "quantmind/v2/mobile_export"
    for p in pkg.glob("*.py"):
        assert _banned_in(p.read_text(encoding="utf-8")) == [], p.name
    # 判断方法本身：无关的词（fullmatch、llm_quota）不算；导入语句和完整单词都抓得到
    hits = _banned_in("x = re.compile('a').fullmatch('a')\nllm_quota = 1\n")    # 28.13：fullmatch 不在全局属性名表里，只许被那一张表拦
    assert [h for h in hits if h[0] != "not_allowed_attr_names"] == [] and {h[1] for h in hits} == {"fullmatch"}
    for bad in ("import sqlite3\n", "from quantmind.v2.api import holdings as h\n", "from quantmind.v2 import assistant\n", "import urllib.request\n",
                "from quantmind.v2.holdings.store import db_path\n", "x = 1  # 这里调用 LLM\n", "s = 'openai'\n", "import socket as s\n"):
        assert _banned_in(bad), bad
    # 28.7：28.5 之后放过、旧的子串测试拦得住的写法，全部重新拦住（Judge D9 28.5-28.6 的 P2-1）
    p21 = ["from quantmind.v2 import llm_keys", "import quantmind.v2.llm_keys", "from quantmind.v2.llm_keys import load_keys",
           "from quantmind.v2 import mobile_holdings", "from quantmind.v2.mobile_holdings import ratio", "from quantmind.v2.mobile_holdings import store_ro",
           "from quantmind.v2.mobile_holdings import task", "from quantmind.v2.mobile_holdings.amounts import build", "import quantmind.v2.mobile_holdings.__main__",
           "from quantmind.agents.llm_client import Client", "from quantmind.core import llm_router", "import quantmind.models.llm_reranker",
           "from quantmind.models import llm_reranker_eval", "import urllib3", "import socketserver", "from socketserver import TCPServer",
           "import requests_toolbelt", "import httpx_sse", "import requests_cache", "import litellm", "import pysqlite3", "import socketio"]
    for bad in p21:
        assert _banned_in(bad + "\n"), bad
    # 28.8：连写的联网库名、各种动态导入（含 Judge 复现用的写法：函数里 importlib.import_module，导出时执行不到）
    r28_8 = ["import websockets\n", "import websocket\n", "from websockets.client import connect\n",
             "def _later():\n    import importlib\n    return importlib.import_module(\"quantmind.agents.llm_client\")\n",
             "x = __import__('urllib3')\n", "from importlib import import_module\nm = import_module('socketserver')\n",
             "import importlib.util\n", "exec(\"importlib\")\n"]
    for bad in r28_8:
        assert _banned_in(bad), bad
    # 28.9：Judge 复现用的 B01–B04，以及同类写法；全角字母用转义写
    r28_9 = ["def _p():\n    import builtins\n    return getattr(builtins, \"__imp\" + \"ort__\")(\"quantmind.agents.llm_client\")\n",
             "def _p():\n    exec(\"import websockets\")\n",
             "def _p():\n    import pkgutil\n    return pkgutil.resolve_name(\"quantmind.v2.llm_keys\")\n",
             "def _p():\n    return __\uff49mport__(\"urllib3\")\n",
             "def _p():\n    return \uff49mportlib.\uff49mport_module(\"json\")\n",
             "x = eval(\"__imp\" + \"ort__(\\'urllib3\\')\")\n", "import runpy\nrunpy.run_module(\"urllib3\")\n",
             "exec(compile(\"import urllib3\", \"x\", \"exec\"))\n", "f = vars(builtins)[\"_\" + \"_import__\"]\n",
             "f = __builtins__[\"__imp\" + \"ort__\"]\n", "g = globals()\n", "import zipimport\n", "import ctypes\n", "import marshal\n",
             "import subprocess, sys\nsubprocess.run([sys.executable, \"-c\", \"import urllib3\"])\n",
             "import subprocess\nsubprocess.run(\"git status\", shell=True)\n", "import subprocess\nrun = subprocess.run\n",
             "from subprocess import run\nrun([\"git\", \"status\"])\n", "import subprocess as sp\nsp.run([\"python\"])\n",
             "import subprocess\nsubprocess.run([\"bash\", \"-c\", \"git status\"])\n", "x = sys.__builtins__\n"]
    for bad in r28_9:
        assert _banned_in(bad), bad
    # 28.10：Judge 的 C01–C04（写在函数里），以及同类绕过；subprocess 只许取版本号那一种
    r28_10 = ["def _p():\n    import sys\n    return getattr(sys.modules[\"buil\" + \"tins\"], \"__imp\" + \"ort__\")(\"quantmind.agents.llm_client\")\n",
              "def _p():\n    return (lambda: 0).__globals__[\"__buil\" + \"tins__\"][\"__imp\" + \"ort__\"](\"urllib3\")\n",
              "def _p():\n    import pickle\n    return pickle.loads(b\"cquantmind.v2.llm_keys\\nload_keys\\n.\")\n",
              "def _p():\n    import os, sys\n    os.system(sys.executable + \" -c 'import urllib3'\")\n",
              "def _p():\n    import operator, sys\n    return operator.attrgetter(\"__imp\" + \"ort__\")(sys.modules[\"buil\" + \"tins\"])(\"json\")\n",
              "def _p():\n    import sys\n    return sys.modules[\"buil\" + \"tins\"].__dict__[\"__imp\" + \"ort__\"](\"json\")\n",
              "def _p():\n    import os\n    return os.popen(\"python -c 1\")\n",
              "def _p():\n    return ().__class__.__base__.__subclasses__()\n",
              "def _p(code):\n    import types\n    return types.FunctionType(code, {})\n",
              "def _p():\n    return type(__loader__)(\"x\", \"y\").load_module()\n",
              "import os as o\no.system(\"true\")\n", "from os import system\nsystem(\"true\")\n", "import os\nf = getattr(os, \"sys\" + \"tem\")\n",
              "import sys as s\nm = s.modules\n", "import os\nos.execv(\"/bin/sh\", [\"sh\"])\n", "x = setattr\n",
              "import subprocess\nsubprocess.run([\"git\", \"-c\", \"alias.x=!python -c 'import urllib3'\", \"x\"])\n",
              "import subprocess\nsubprocess.run([\"git\", \"-C\", str(x), \"rev-parse\", \"--short\", \"HEAD\"], shell=True)\n",
              "import subprocess\nsubprocess.run([\"git\", \"-C\", str(x), \"rev-parse\", \"--short\", \"HEAD\", \"--exec-path=/tmp\"])\n",
              "import subprocess\nsubprocess.check_output([\"git\", \"-C\", str(x), \"rev-parse\", \"--short\", \"HEAD\"])\n",
              "import subprocess\nr = subprocess.run(args=[\"git\", \"log\"])\n"]
    for bad in r28_10:
        assert _banned_in(bad), bad
    # 28.12：Judge 的 D01–D03（W-1、W-2），以及同类写法：模块名字离开属性访问的左边、已放行模块上的表外属性、包内模块上取到 os
    r28_12 = ["def _p():\n    import os\n    o = os\n    o.system(\"python3 -c 'import urllib3'\")\n",
              "def _p():\n    import yaml\n    return yaml.unsafe_load(\"!!python/module:quantmind.v2.llm_keys\")\n",
              "def _p():\n    import pandas as pd\n    return pd.compat._optional.import_optional_dependency(\"urllib3\")\n",
              "def _p(path):\n    import pandas as pd\n    return pd.read_pickle(path)\n",
              "def _p():\n    import yaml\n    return yaml.load(\"x\", Loader=yaml.UnsafeLoader)\n",
              "import os\nx = [os][0].system(\"true\")\n", "import os\n\n\ndef _p(o=os):\n    return o.system(\"true\")\n",
              "import subprocess\ns = subprocess\n", "import sys\n\n\ndef _p():\n    return sys\n", "def _p(f):\n    return f(os)\n",
              "def _p():\n    from quantmind.v2.mobile_export import core\n    return core.os.system(\"true\")\n",
              "def _p():\n    from quantmind.v2.mobile_export import build\n    return build.subprocess\n",
              "def _p():\n    from quantmind.v2.mobile_export import core\n    m = core\n    return m\n",
              "import json\nj = json.decoder\n", "def _p():\n    import re\n    return re.sre_compile\n"]
    for bad in r28_12:
        assert _banned_in(bad), bad
    # 28.12 的作用域：函数里导入的模块名字只在那个函数里算模块；别的函数里的同名普通变量不算（S1 series.py 的 pc）
    assert _banned_in("def _a():\n    import re\n    return re.compile('x')\n\n\ndef _b(t):\n    re = t\n    return re.get('k')\n") == []
    # 照收的写法：re.compile（属性）、取版本号的 subprocess（__main__.py 现在的那一种）
    for ok in ("import re\nR = re.compile(r\"^a\\Z\")\n",
               "import subprocess\nr = subprocess.run([\"git\", \"-C\", str(x), \"rev-parse\", \"--short\", \"HEAD\"], capture_output=True, text=True)\n",
               "import subprocess\nr = subprocess.run([\"git\", \"-C\", str(x), \"rev-parse\", \"--short\", \"HEAD\"], capture_output=True, text=True, check=False)\n",
               "y = x.compile_flags\n", "evaluated = 1\n"):
        hits = _banned_in(ok)                                           # 28.13：compile_flags 不在全局属性名表里，只许被那一张表拦，别的规则一条都不许命中
        assert [h for h in hits if h[0] != "not_allowed_attr_names"] == [] and {h[1] for h in hits} <= {"compile_flags"}, ok
    # 28.5 要解决的误伤不回来：标识符、属性、字符串里的词的一部分不算
    for ok in ("x = re.compile('a').fullmatch('a')\n", "llm_quota = 1\n", "d = {'llm_quota': 2}\n", "from quantmind.v2.mobile_export import build\n",
               "import json\n", "from quantmind.v2.decision_ledger.privacy import scrub\n", "socketish = 1\n", "urllib_note = 'x'\n"):
        hits = _banned_in(ok)                                           # 28.13：同上，fullmatch 只许被全局属性名表拦
        assert [h for h in hits if h[0] != "not_allowed_attr_names"] == [] and {h[1] for h in hits} <= {"fullmatch"}, ok
    # 28.13：Judge 的 F01–F03（X-1 到 X-3），以及同类写法
    r28_13 = ["class _K:\n    import yaml\n\n\ndef _p():\n    return _K.yaml.unsafe_load(\"!!python/module:quantmind.v2.llm_keys\")\n",
              "def _a():\n    global _y\n    import yaml as _y\n\n\ndef _p():\n    return _y.unsafe_load(\"x\")\n",
              "def _p():\n    return (x for x in ()).gi_frame.f_globals[\"__buil\" + \"tins__\"][\"__imp\" + \"ort__\"](\"quantmind.agents.llm_client\")\n",
              "def _o():\n    y = None\n\n    def _i():\n        nonlocal y\n        import yaml as y\n    return y\n",
              "class _K:\n    def m(self):\n        import json\n        return json.dumps(1)\n",
              "def _p(e):\n    return e.__traceback__.tb_frame.f_globals\n", "def _p(f):\n    return f.__code__.co_names\n", "x = obj.unsafe_load\n",
              # 28.14（Y-1）：match 的类模式取属性
              "def _p():\n    g = (x for x in ())\n    match g:\n        case object(gi_frame=f):\n            pass\n    return f\n",
              "def _p(m):\n    match m:\n        case object(unsafe_load=f):\n            return f\n"]
    for bad in r28_13:
        assert _banned_in(bad), bad
    # 28.15（Judge Z-1）：match 的正常写法，关键字在全局属性名表里，不许被属性名表误拦
    ok_match = "def _p(m):\n    match m:\n        case object(stem=s):\n            return s\n    return None\n"
    assert [h for h in _banned_in(ok_match) if h[0] == "not_allowed_attr_names"] == [], ok_match


def test_28_10_whitelists_are_exactly_what_the_package_uses():
    """28.10：白名单要刚好够用。导出包实际用到的集合与表相等：表里不许有用不到的项（以后不会悄悄放宽），也不许有表外的用法。"""
    import ast
    import importlib
    import inspect
    import unicodedata
    total = {k: set() for k, _ in PKG_WHITELISTS}
    extra, from_outside = [], set()
    for p in sorted((REPO / "quantmind/v2/mobile_export").glob("*.py")):
        tree = ast.parse(unicodedata.normalize("NFKC", p.read_text(encoding="utf-8")))
        u = _usage(tree)
        for k, _ in PKG_WHITELISTS:
            total[k] |= u[k]
        extra += [(p.name, k, sorted(u[k])) for k in PKG_MUST_BE_EMPTY if u[k]]
        from_outside |= {(n.module, x.name) for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.level == 0
                         and not n.module.startswith(("quantmind.", "__future__")) for x in n.names}
    for k, allowed in PKG_WHITELISTS:
        assert total[k] == set(allowed), (k, sorted(total[k] - allowed), sorted(allowed - total[k]))
    assert extra == [] and all(PKG_ALLOWED_ATTRS.values())
    # 28.12：包外的 from 导入都不是模块（_is_module 把它们当非模块，这里核对；是模块的话名字规则要管它）
    assert from_outside and [(m, x) for m, x in sorted(from_outside) if inspect.ismodule(getattr(importlib.import_module(m), x))] == []

    # 28.13：属性表里每一项取到的都不是模块（第一个属性就是模块的话，往下的属性就不受 28.12 的表管）
    def obj(full):
        try:
            return importlib.import_module(full)
        except ImportError:
            mod, _, name = full.rpartition(".")
            return getattr(importlib.import_module(mod), name)
    assert [f"{m}.{a}" for m, s in sorted(PKG_ALLOWED_ATTRS.items()) for a in sorted(s) if inspect.ismodule(getattr(obj(m), a))] == []
    main = ast.parse((REPO / "quantmind/v2/mobile_export/__main__.py").read_text(encoding="utf-8"))
    calls = [n for n in ast.walk(main) if isinstance(n, ast.Call) and "subprocess" in ast.unparse(n.func)]
    assert len(calls) == 1 and _is_git_rev_parse(calls[0])                # 现有的那一处取版本号，正好是许可的形状


# ---- 28.11：传递导入。命中禁用规则、但允许出现在 sys.modules 里的模块，每一项写明来历
PKG_RUNTIME_ALLOWED = {
    "urllib": "解释器启动时就已载入（python -I 的空进程里就有），不是导出包带进来的",
    "urllib.parse": "同上",
    "socket": "pandas 带入：导出包在函数里导入 pandas，运行时会出现；S1 的 forward.paper_control 在模块顶层导入 pandas",
    "_socket": "同上，socket 的 C 扩展",
    "ssl": "pyarrow 带入（28.12）：pd.read_parquet 的引擎是 pyarrow，运行时会出现；S1 直接导入 pyarrow",
    "_ssl": "同上，ssl 的 C 扩展",
}
# 28.12（W-3）：标准库的联网、进程模块（按前缀）。不在 28.x 的禁用规则里，但出现在 sys.modules 里同样判失败；只有放行表里来历可查的两项（ssl、_ssl）例外
PKG_RUNTIME_NET = ("http", "ssl", "_ssl", "asyncio", "_asyncio", "smtplib", "ftplib", "imaplib", "poplib", "nntplib", "telnetlib", "xmlrpc",
                   "urllib.request", "urllib.response", "urllib.robotparser", "socketserver", "multiprocessing", "_multiprocessing",
                   "concurrent.futures.process", "webbrowser", "wsgiref", "pty")
PKG_RUNTIME_DEPS = ["pandas", "pyarrow.parquet"]                          # 放行表的来历：只导入这两个的干净子进程里同样命中
# 旧的运行测试原来的前缀表（28.7、28.8），28.12 起和 _runtime_bad 一起用，只增不减
PKG_RUN_PREFIXES = ("quantmind.v2.holdings", "quantmind.v2.api", "quantmind.v2.exits", "quantmind.v2.assistant", "fastapi", "sqlite3", "requests", "httpx",
                    "quantmind.v2.llm_keys", "quantmind.v2.mobile_holdings", "urllib3", "socketserver", "websocket", "websockets")


def _net_module(m: str) -> list:
    return [x for x in PKG_RUNTIME_NET if m == x or m.startswith(x + ".")]


# 28.13（X-4）：有条件的放行。这几项只在带入它们的那个包已经载入时才放行；整包导入时 pandas、pyarrow 都不载入，它们出现就失败
PKG_RUNTIME_ALLOWED_IF = {"socket": "pandas", "_socket": "pandas", "ssl": "pyarrow", "_ssl": "pyarrow"}
PKG_RUNTIME_IF_PROBE = {"pandas": ["pandas"], "pyarrow": ["pyarrow.parquet"]}    # 证明条件属实：只导入这些的干净子进程里，对应的项确实出现


def _runtime_bad(modules) -> list:
    """sys.modules 里不该有的：命中 28.x 禁用规则或 28.12 联网、进程模块表，而且不在放行表里；有条件的放行项，条件里的包没载入也算。"""
    loaded = set(modules)
    return sorted(m for m in loaded if (_banned_module(m) or _net_module(m))
                  and not (m in PKG_RUNTIME_ALLOWED and PKG_RUNTIME_ALLOWED_IF.get(m, m) in loaded))
_CLEAN_IMPORT = """
import importlib, json, sys
sys.path.insert(0, __REPO__)
for m in __MODS__:
    importlib.import_module(m)
import quantmind
print("RESULT " + json.dumps({"modules": sorted(sys.modules), "root": quantmind.__file__}))
"""


def _clean_import(mods: list, cwd: Path) -> dict:
    """干净子进程（python -I：不读 PYTHON* 环境变量、不加用户 site、不把当前目录放进 sys.path）里导入 mods，返回 sys.modules 全表。"""
    code = _CLEAN_IMPORT.replace("__REPO__", repr(str(REPO))).replace("__MODS__", repr(mods))
    r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, cwd=cwd, check=False,
                       env={"PATH": os.environ["PATH"], "HOME": str(cwd)})
    line = [x for x in r.stdout.splitlines() if x.startswith("RESULT ")]
    assert r.returncode == 0 and line, r.stderr[-800:]
    return json.loads(line[0][7:])


def test_28_11_importing_the_whole_package_loads_no_banned_module(tmp_path):
    """28.11：导入导出包的全部模块之后，sys.modules 里不许有命中禁用规则的模块（包括导出包导入的 quantmind 模块再导入的），放行表除外；
    放行表要有来历：必须是只导入 PKG_RUNTIME_DEPS 的干净子进程里同样命中规则的模块（28.11 时只导入 pandas，28.12 加 pyarrow.parquet）。
    28.12（W-3）：联网、进程模块表也算，socket 放行了它们照样失败。"""
    pkg = sorted("quantmind.v2.mobile_export" + ("" if p.stem == "__init__" else "." + p.stem) for p in (REPO / "quantmind/v2/mobile_export").glob("*.py"))
    assert {"quantmind.v2.mobile_export", "quantmind.v2.mobile_export.__main__", "quantmind.v2.mobile_export.build"} <= set(pkg)
    res = _clean_import(pkg, tmp_path)
    assert res["root"] == str(REPO / "quantmind/__init__.py")                             # 导入的是本仓库，不是别处装的 quantmind
    assert set(pkg) <= set(res["modules"]) and "quantmind.v2.decision_ledger.privacy" in res["modules"]     # 确实走到了包外的 quantmind 模块
    assert _runtime_bad(res["modules"]) == []
    dep = {m for m in _clean_import(PKG_RUNTIME_DEPS, tmp_path)["modules"] if _banned_module(m) or _net_module(m)}
    assert all(_banned_module(m) or _net_module(m) for m in PKG_RUNTIME_ALLOWED) and set(PKG_RUNTIME_ALLOWED) <= dep, sorted(set(PKG_RUNTIME_ALLOWED) - dep)
    assert not any(_net_module(m) for m in dep - set(PKG_RUNTIME_ALLOWED))            # 依赖本身不带入表里别的联网、进程模块
    assert set(PKG_RUNTIME_ALLOWED_IF) <= set(PKG_RUNTIME_ALLOWED) and set(PKG_RUNTIME_ALLOWED_IF.values()) == set(PKG_RUNTIME_IF_PROBE)
    for cond, mods in PKG_RUNTIME_IF_PROBE.items():                                    # 28.13：条件属实
        got = set(_clean_import(mods, tmp_path)["modules"])
        assert cond in got and {m for m, c in PKG_RUNTIME_ALLOWED_IF.items() if c == cond} <= got, cond


def test_28_5_day_steps_ignores_a_bom(tmp_path):
    """status 文件开头带 BOM：去掉之后结论与没有 BOM 的文件相同，第一个步骤名不带 \\ufeff。"""
    from types import SimpleNamespace
    body = "daily_v2 start 2026-11-06 18:01:02\ndaily_v2 exit 0 2026-11-06 18:20:00\nbrain start 2026-11-06 18:21:00\n"
    got = {}
    for tag, raw in (("plain", body.encode()), ("bom", b"\xef\xbb\xbf" + body.encode())):
        d = tmp_path / tag / "20261106"
        d.mkdir(parents=True)
        (d / "status").write_bytes(raw)
        got[tag] = src.day_steps(SimpleNamespace(log_dir=tmp_path / tag, local_tz="Australia/Sydney"), "2026-11-06")
    assert got["bom"] == got["plain"] and [s["name"] for s in got["bom"]] == ["daily_v2", "brain"]
    assert [s["status"] for s in got["bom"]] == ["ok", "unknown"]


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
print("RESULT " + json.dumps({"rc": rc, "touched": touched, "modules": sorted(sys.modules)}))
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
    mods = res.pop("modules")
    assert "quantmind.v2.mobile_export.__main__" in mods and len(mods) > 300                 # 确实跑过一遍（函数里才导入的 pandas 也载入了）
    bad = {"old_prefixes": sorted(m for m in mods if m.startswith(PKG_RUN_PREFIXES)), "runtime": _runtime_bad(mods)}   # 28.12（W-4）：跑完之后的全表
    assert res == {"rc": 3, "touched": []} and bad == {"old_prefixes": [], "runtime": []}, (bad, r.stderr[-800:])   # 3：真实时钟下合成数据日已经陈旧
    out = json.loads(r.stdout.splitlines()[0])
    assert out["published"] and out["data_date"] == D
    assert core.verify_snapshot(world.out_root / D)["ok"]
    assert list(home.iterdir()) == []                                          # 没有往 HOME 下写任何东西
    assert json.loads((world.out_root / "last_run.json").read_bytes())["rc"] == 3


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
    for bad in ("crontab", "wget", "systemctl", "kill ", "qm-t035", "rm -"):
        assert bad not in text, bad
    curls = [x for x in text.splitlines() if "curl" in x]                   # APP-B6：导出心跳是正常提交，只有这一行
    assert len(curls) == 1 and "heartbeat_export.url" in curls[0] and "-d " not in curls[0] and "-X" not in curls[0]


@pytest.mark.parametrize(("rc", "sent"), [("0", True), ("3", True), ("5", True), ("1", False), ("2", False)])
def test_export_heartbeat_only_after_a_run_that_published_and_only_with_the_url_file(tmp_path, rc, sent):
    """APP-B6（Judge B4 的 C4）：心跳从补丁变成正常提交。只在导出跑成（0、3、5）之后发，只发不带正文的 GET；没有地址文件不发。"""
    (tmp_path / "app").mkdir()
    (tmp_path / "app/export.enabled").write_text("")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "curl").write_text('#!/bin/bash\nfor a in "$@"; do echo "$a"; done > "$CURL_OUT"\n')
    (bin_ / "curl").chmod(0o755)
    env = {"QM_MOBILE_EXPORT_ROOT": str(tmp_path / "app/snapshots"), "FAKE_RC": rc, "PATH": f"{bin_}:{os.environ['PATH']}", "CURL_OUT": str(tmp_path / "curl.txt")}
    r = _sh(tmp_path, env)
    assert r.returncode == int(rc) and not (tmp_path / "curl.txt").exists()                  # 没有地址文件：不发
    cfg = tmp_path / "home/.config/qmm"
    cfg.mkdir(parents=True)
    (cfg / "heartbeat_export.url").write_text("https://example.invalid/PING-ID")
    r = _sh(tmp_path, env)
    assert r.returncode == int(rc) and (tmp_path / "curl.txt").exists() is sent
    if sent:
        args = (tmp_path / "curl.txt").read_text().splitlines()
        assert args[-1] == "https://example.invalid/PING-ID" and "-o" in args and "/dev/null" in args
        assert not {"-d", "--data", "-X", "POST"} & set(args)
    assert "PING-ID" not in r.stdout + r.stderr                                              # 地址不进日志


# ============================================================================ APP-B2：Judge B1 的条件
def act(world, item_id, did="照做", when=None):
    ch = Chain(world.ledger_dir, clock=lambda: when or datetime(2026, 11, 6, 17, 30, tzinfo=UTC))
    return ch.append({"kind": "user_action", "item_id": item_id, "decision_date": D, "did": did, "falsify": None, "fraction": None, "note": None,
                      "act_deadline": "2026-11-09T15:00:00.000000+08:00"})


def test_research_cards_are_whitelisted_with_types_and_ranges(world):
    """Judge I-1：detail 和 context 不再透传。清单外的键丢掉；清单内但类型或范围不对的值也丢掉。"""
    res = export(world)
    assert res["blocked"] == []
    cd = doc(world, "research/candidates.json")
    assert cd["status"] == "ok"
    c = cd["data"]["cards"][0]
    assert set(c["detail"]) == set(wl.DETAIL["premarket"])
    assert c["detail"] | {"risk_flags": None} == dict.fromkeys(wl.DETAIL["premarket"]) | {"rank": 1, "composite": 71.5, "entry_low": 9.8, "industry": "证券"}
    assert c["detail"]["risk_flags"] == [{"kind": "event", "text": "公告"}]
    cx = cd["data"]["context"]
    assert set(cx) == set(wl.CONTEXT["premarket"]) and cx["veto_count"] == 3 and cx["excluded"] == {"否决命中": 2}
    assert cx["style"] == {"style": "均衡", "exposure_cap": None, "why": None, "reason": None}
    po = doc(world, "research/paper_orders.json")["data"]
    assert po["cards"][0]["detail"]["tiers"] == {"paper_a": 0.05} and po["context"]["today_is_rebalance"] is True
    dropped = doc(world, "ops/ledger.json")["data"]["whitelist_dropped"]
    for f in ("premarket.detail.lot_value", "premarket.detail.qty", "premarket.detail.owner", "premarket.detail.memo", "premarket.detail.entry_high",
              "premarket.detail.stop", "premarket.detail.weight", "premarket.detail.ens_pct", "premarket.context.acct_total", "premarket.context.owner"):
        assert f in dropped["fields"], f
    assert dropped["n"] >= 10 and doc(world, "ops/ledger.json")["notes"]
    blob = b"".join(all_bytes(world.out_root).values())
    for c_ in CANARY:
        assert c_.encode() not in blob


@pytest.mark.parametrize(("f", "good", "bad"), [
    (wl.PRICE, [9.8, 0, 1999.5], [987654.32, -1, True, "9.8", float("nan")]),
    (wl.RATIO, [0, 0.5, 1], [1.01, 31415926, "0.5", True]),
    (wl.integer(1, 10000), [1, 3.0, 10000], [0, 10001, 2.5, True, "3"]),
    (wl.text(12, wl.TICKER_RE), ["600000.SH", "000001.SZ"], ["金丝雀账户甲", "600000", 600000, "x" * 20 + ".SH"]),
    (wl.text(40), ["证券", "〔已隐去〕"], ["账户里还有 30万元", "x" * 41, 12, ["a"]]),
    (wl.CONF, [0.7, "高"], [987654.32, {"a": 1}]),
    (wl.DETAIL["premarket"]["composite_label"], ["equal_weight_placeholder：四维等权平均，占位，未经验证（A5 预登记后替换）"], ["x" * 201]),
    (wl.mapping(wl.text(10, wl.ALIAS_RE), wl.num(0, 5), 10), [{"paper_a": 0.05, "paper_b": None}], [{"aum_1e5": 0.05}, {"paper_a": 987654.32}, [1]]),
    (wl.listof(wl.text(10, wl.ALIAS_RE), 10), [["paper_a"]], [["金丝雀账户甲"], "paper_a", ["paper_a"] * 11]),
    (wl.boolean, [True, False], [1, "true"]),
])
def test_whitelist_validators(f, good, bad):
    for v in good:
        assert f(v) is not wl.DROP, v
    for v in bad:
        assert f(v) is wl.DROP, v


def test_new_freeze_fields_do_not_flow_out_by_default(tmp_path):
    w = make_world(tmp_path, freeze=False)
    cal = Calendar(DAYS)
    ch = Chain(w.ledger_dir, clock=lambda: FROZEN)
    ch.append(freeze_event(cal, "brain", [make_item(D, "brain", "600000.SH", "caution", "risk", "none", rationale="x", confidence=0.6, new_field=1)],
                           context={"summary": "摘要", "brand_new": {"deep": 987654.32}}))
    ch.append(freeze_event(cal, "paper_orders", [make_item(D, "paper_orders", "600000.SH", "buy", "buy", "buy", tiers={"bad key": 0.1}, future=[1, 2])]))
    export(w)
    b = doc(w, "research/brain.json")["data"]
    assert b["cards"][0]["detail"] == {"confidence": 0.6} and b["context"]["summary"] == "摘要" and "brand_new" not in b["context"]
    assert doc(w, "research/paper_orders.json")["data"]["cards"][0]["detail"]["tiers"] is None
    f = doc(w, "ops/ledger.json")["data"]["whitelist_dropped"]["fields"]
    assert {"brain.detail.new_field", "brain.context.brand_new", "paper_orders.detail.future", "paper_orders.detail.tiers"} <= set(f)


def test_ledger_verify_failure_means_no_ok_cards(world):
    """Judge I-3：账本自己的 verify 不通过而哈希没坏时，研究层不能照常是 ok。"""
    st = json.loads((world.ledger_dir / "status.json").read_text())
    _w(world.ledger_dir / "status.json", st | {"chain": {"n": 5, "verify_ok": False}})
    res = export(world)
    for name in ("candidates", "paper_orders", "brain", "veto_summary"):
        d = doc(world, f"research/{name}.json")
        assert d["status"] == "failed" and d["data"] is None and "校验" in d["reason"], name
    lg = doc(world, "ops/ledger.json")
    assert lg["status"] == "failed" and "verify" in lg["reason"]
    assert steps(world)["ledger_freeze"]["status"] == "failed" and steps(world)["ledger_chain"]["status"] == "ok"      # 哈希本身是对的
    assert doc(world, "users/u01/today.json")["data"]["items"] == {} and res["statuses"]["failed"] == 6
    _w(world.ledger_dir / "status.json", st | {"chain": {"n": 5, "verify_ok": None}})                                   # 没跑过校验不算不通过
    export(world, now=datetime(2026, 11, 6, 19, 0, tzinfo=UTC))
    assert doc(world, "research/candidates.json")["status"] == "ok"


def test_truncated_chain_tail_is_detected(world):
    """Judge J10：整行被截掉（文件仍以换行结尾），只有 head.json 能发现。"""
    p = world.ledger_dir / "chain.jsonl"
    os.chmod(p, 0o644)
    lines = p.read_bytes().split(b"\n")
    p.write_bytes(b"\n".join(lines[:-2]) + b"\n")
    ch = src.read_chain(world.ledger_dir, retry_sleep=0)
    assert not ch["hash_ok"] and not ch["partial_tail"] and any("尾部被截断" in e for e in ch["errors"])
    export(world)
    assert doc(world, "research/candidates.json")["status"] == "failed" and doc(world, "ops/ledger.json")["status"] == "failed"
    assert "尾部被截断" in steps(world)["ledger_chain"]["reason"]
    p.write_bytes(b"")
    assert any("尾部被截断" in e for e in src.read_chain(world.ledger_dir, retry_sleep=0)["errors"])


def test_concurrent_append_is_reread_once_before_judging(world, monkeypatch):
    good = src._read_chain_once(world.ledger_dir)
    calls = []

    def flaky(root):
        calls.append(1)
        return {**good, "rows": good["rows"][:-1], "partial_tail": True} if len(calls) == 1 else good
    monkeypatch.setattr(src, "_read_chain_once", flaky)
    slept = []
    monkeypatch.setattr(src.time, "sleep", slept.append)
    ch = src.read_chain(world.ledger_dir)
    assert len(calls) == 2 and slept == [0.2] and ch["partial_tail"] is False and len(ch["rows"]) == 5


def test_permissions_are_700_and_600(world):
    """Judge J11、I-10：文件 600；目录 700，包括输出根目录和 _gen。"""
    old = os.umask(0o022)
    try:
        export(world)
    finally:
        os.umask(old)
    root = world.out_root
    dirs = [root, root / "_gen", root / "_gen" / D, root / ".tmp", *[p for p in (root / "_gen").rglob("*") if p.is_dir()]]
    assert len(dirs) >= 10
    for d_ in dirs:
        assert d_.stat().st_mode & 0o777 == 0o700, d_
    files = [p for p in root.rglob("*") if p.is_file() and not p.is_symlink()]
    assert len(files) == 27          # C15：+ judge/experiments.json；C16：+ judge/arena.json
    for f in files:
        assert f.stat().st_mode & 0o777 == 0o600, f


def test_non_ok_envelopes_never_carry_data():
    """Judge J13：外层结构里的这道保险以前没有被测到。"""
    for st in ("missing", "failed", "unknown"):
        e = core.envelope(st, as_of=None, expected_as_of=D, generated_at="x", source="s", reason="r", data={"leak": 1})
        assert e["data"] is None
    for st in ("ok", "stale", "insufficient"):
        assert core.envelope(st, as_of=D, expected_as_of=D, generated_at="x", source="s", reason="r", data={"a": 1})["data"] == {"a": 1}
    with pytest.raises(core.ExportError):
        core.envelope("missing", as_of=None, expected_as_of=D, generated_at="x", source="s")
    with pytest.raises(core.ExportError):
        core.envelope("fine", as_of=None, expected_as_of=D, generated_at="x", source="s")


def test_verify_starts_from_latest_json(world, monkeypatch, capsys):
    """Judge I-6：latest.json 是手机同步的入口，它被改或与链接不一致时 verify 要报错。"""
    _cli_env(monkeypatch, world)
    export(world)
    assert core.verify_latest(world.out_root)["ok"] and cli(["verify"]) == 0
    lp = world.out_root / "latest.json"
    good = json.loads(lp.read_bytes())
    for change in ({"index_sha256": "0" * 64}, {"generation": "20000101T000000Z"}, {"data_date": "2026-11-05"}):
        lp.write_text(json.dumps(good | change))
        v = core.verify_latest(world.out_root)
        assert not v["ok"] and v["errors"], change
        assert cli(["verify"]) == 4
        assert cli(["verify", "--date", D]) == 0                       # 带 --date 只查那一代本身
    lp.write_text("{")
    assert cli(["verify"]) == 4
    capsys.readouterr()


def test_last_run_json_tells_ran_but_unchanged_from_never_ran(world, monkeypatch, capsys):
    """Judge I-8。"""
    _cli_env(monkeypatch, world)
    monkeypatch.setattr(src, "load_calendar", lambda p: Calendar(DAYS))
    assert cli(["run", "--date", D]) == 0 and not world.out_root.exists()          # 开关没开：不留痕迹
    monkeypatch.setenv("QM_MOBILE_EXPORT", "1")
    assert cli(["run", "--date", D, "--dry-run"]) == 3 and not world.out_root.exists()
    assert cli(["run", "--date", D]) == 3
    lr = json.loads((world.out_root / "last_run.json").read_bytes())
    assert lr["published"] is True and lr["unchanged"] is False and lr["rc"] == 3 and lr["data_date"] == D and lr["generation"] and lr["error"] is None
    first = lr["finished_at"]
    assert cli(["run", "--date", D]) == 3
    lr = json.loads((world.out_root / "last_run.json").read_bytes())
    assert lr["published"] is False and lr["unchanged"] is True and lr["finished_at"] >= first
    assert core.verify_latest(world.out_root)["ok"]                                 # 它不在哈希链里，也不算多出来的文件
    monkeypatch.setattr(build, "build_trees", lambda ctx: (_ for _ in ()).throw(RuntimeError("内容不该出现 987654.32")))
    assert cli(["run", "--date", D]) == 1
    lr = json.loads((world.out_root / "last_run.json").read_bytes())
    assert lr["rc"] == 1 and lr["error"] == "RuntimeError" and lr["published"] is False and "987654" not in json.dumps(lr)
    assert (world.out_root / "last_run.json").stat().st_mode & 0o777 == 0o600
    capsys.readouterr()


def test_calendar_carries_the_due_rule_and_health_the_last_success(world):
    export(world, now=LATER)
    cal = doc(world, "judge/calendar.json")
    assert cal["data"]["due_rule"]["tz"] == "Australia/Sydney" and cal["data"]["due_rule"]["time"] == "07:30" and cal["data"]["due_rule"]["day_offset"] == 1
    assert "2026-11-10" in cal["data"]["days"] and cal["data"]["through"] == DAYS[-1]
    h = doc(world, "ops/health.json")["data"]
    assert h["last_success"] == {"date": D, "at": "2026-11-06T23:53:01.000000+08:00"}


# ---------------------------------------------------------------------------- users/u01/today.json
def today(world):
    return doc(world, "users/u01/today.json")["data"]


PO = [f"{D}:paper_orders:000001.SZ:sell", f"{D}:paper_orders:600000.SH:buy"]
CARD = f"card:{D}:paper_orders"


def test_users_today_fresh(world):
    export(world)
    t = today(world)
    assert set(t) == {"decision_date", "items", "personal_cards", "personal_note", "system", "no_action", "empty_reasons", "failure", "review"}
    assert t["decision_date"] == D and t["personal_cards"] == [] and t["review"] is None and t["failure"] is None
    assert sorted(t["items"]) == sorted([*PO, CARD])
    for k, v in t["items"].items():
        extra = {"recorded_items": 0, "total_items": 2} if k == CARD else {}
        assert v == {"my_status": "未记录", "recordable": {"can": True, "reason": None}} | extra
    assert t["system"] == {"artifacts_ready_at": "2026-11-06T23:53:01.000000+08:00", "late": False, "frozen_sections": 3, "total_sections": 4}
    assert {"text": "盘前候选 1 只，不需要逐条决定", "hint": "在研究页查看"} in t["no_action"]
    assert {"text": "否决命中 1 条，已排除在候选之外", "hint": None} in t["no_action"]
    assert t["empty_reasons"] == []
    assert sorted(doc(world, "research/paper_orders.json")["data"]["cards"], key=lambda c: c["item_id"])[0]["item_id"] in t["items"]
    b = (world.out_root / D / "users/u01/today.json").read_bytes()
    for word in (b"amounts", b"shares", b"market_value", b"cost"):
        assert word not in b


def test_users_today_my_status_follows_the_chain(world):
    act(world, PO[0], "照做")
    export(world)
    t = today(world)["items"]
    assert t[PO[0]]["my_status"] == "照做" and t[PO[1]]["my_status"] == "未记录"
    assert t[CARD]["my_status"] == "部分写入" and (t[CARD]["recorded_items"], t[CARD]["total_items"]) == (1, 2)      # 不能显示成照做（W16.4）
    act(world, PO[1], "不照做")
    export(world, now=datetime(2026, 11, 6, 19, 0, tzinfo=UTC))
    t = today(world)["items"]
    assert t[PO[1]]["my_status"] == "不照做" and t[CARD]["my_status"] == "冲突"
    act(world, PO[1], "照做")                                             # 截止前改主意：取最后一条
    export(world, now=datetime(2026, 11, 6, 20, 0, tzinfo=UTC))
    assert today(world)["items"][CARD]["my_status"] == "照做"


def test_users_today_late_action_and_past_deadline(world):
    act(world, PO[0], "照做", when=datetime(2026, 11, 9, 8, 0, tzinfo=UTC))        # 北京 11-09 16:00，过了截止
    export(world, now=datetime(2026, 11, 9, 8, 30, tzinfo=UTC), data_date=D)       # 这时 11-09 已收盘，D 落后
    t = today(world)["items"]
    assert t[PO[0]]["my_status"] == "late" and t[CARD]["my_status"] == "部分写入"
    act(world, PO[1], "照做", when=datetime(2026, 11, 9, 8, 10, tzinfo=UTC))
    export(world, now=datetime(2026, 11, 9, 8, 40, tzinfo=UTC), data_date=D)
    t = today(world)["items"]
    assert t[CARD]["my_status"] == "late"                                               # 两条都记了，都过了截止
    assert t[CARD]["recordable"]["can"] is False and D in t[CARD]["recordable"]["reason"] and "late" in t[CARD]["recordable"]["reason"]


def test_w18_4_card_with_valid_and_late_only_items_is_partial(world):
    """合并卡的四种状态里最容易错的一种：两条都有记录，一条有效、一条只有 late。不能显示成照做（增补 W18.4 第 2 条）。"""
    act(world, PO[0], "照做")
    act(world, PO[1], "照做", when=datetime(2026, 11, 9, 8, 0, tzinfo=UTC))        # 过了截止才记
    export(world, now=datetime(2026, 11, 9, 8, 30, tzinfo=UTC), data_date=D)
    t = today(world)["items"]
    assert sorted(t[i]["my_status"] for i in PO) == ["late", "照做"]
    assert t[CARD]["my_status"] == "部分写入" and (t[CARD]["recorded_items"], t[CARD]["total_items"]) == (2, 2)
    act(world, PO[1], "不照做", when=datetime(2026, 11, 9, 8, 35, tzinfo=UTC))      # 还是 late：状态不变，也不算冲突
    export(world, now=datetime(2026, 11, 9, 8, 40, tzinfo=UTC), data_date=D)
    assert today(world)["items"][CARD]["my_status"] == "部分写入"


def test_recordable_rule_after_deadline(world):
    # 截止是下一交易日收盘，那一刻应到日也往前走了，所以正常情况下先命中“数据日落后”那一条；这一条是兜底，直接测
    ctx = build.make_ctx(world, Calendar(DAYS), NOW)
    assert build._recordable(ctx, "2026-11-09T15:00:00.000000+08:00") == {"can": True, "reason": None}
    assert build._recordable(ctx, "2026-11-06T15:00:00.000000+08:00") == {
        "can": False, "reason": "已过记录截止（11-06 北京 15:00）。现在记录会标为 late，不进主指标。"}


def test_users_today_empty_merged_card_is_not_recordable(tmp_path):
    """增补 W14.5：条目数为 0 的合并卡不出现在 items 里，只在“不需要你做的”里有一行；空状态要给原因。"""
    w = make_world(tmp_path, freeze=False)
    cal = Calendar(DAYS)
    ch = Chain(w.ledger_dir, clock=lambda: FROZEN)
    ch.append(freeze_event(cal, "paper_orders", [], context={"today_is_rebalance": False, "next_rebalance": "2026-11-25"}))
    _w(w.ledger_dir / "status.json", {"decision_date": D, "n_ok": 1, "n_sections": 5, "all_ok": False, "sections": {}, "chain": {"verify_ok": True}})
    export(w)
    t = today(w)
    assert t["items"] == {} and doc(w, "research/paper_orders.json")["data"]["n_items"] == 0
    assert {"text": "今天不是调仓日，纸面账户没有委托，下一个调仓日 2026-11-25", "hint": None} in t["no_action"]
    assert "大脑标记：这一段还没有冻结" in t["empty_reasons"] and "盘前候选：这一段还没有冻结" in t["empty_reasons"]
    assert "产物 11-06 23:53 到齐（北京时间）" in t["empty_reasons"] and "账本冻结 1/5 段" in t["empty_reasons"]
    assert t["system"]["frozen_sections"] == 1 and t["system"]["total_sections"] == 5


def test_users_today_failure_block(world):
    _cron(world, ["2026-11-07 00:30:07 END=2026-11-06 LAST=2026-11-05 open=1", "2026-11-07 02:53:01 done 2026-11-06",
                  "2026-11-11 00:30:09 END=2026-11-10 LAST=2026-11-06 open=1", "2026-11-11 00:40:00 FAILED 2026-11-10 (see x)"])
    export(world, now=LATER)
    t = today(world)
    assert t["failure"] == {"raw": "夜间生产失败（原话：FAILED），之后没有见到完成标记", "runbook": None, "last_success": D}
    assert doc(world, "users/u01/today.json")["status"] == "stale"


# ============================================================================ 研究产物的根：共用 research_root.pick（D1 事后改动 17）
ON = "2026-11-11"                    # Claude 根的生效日


def _research(root: Path, d: str, state: str, memo_ok: bool = True) -> None:
    rs = root / "research/daily" / d
    _w(rs / "status.json", {"as_of": d, "state": state, "n_selected": 1, "n_ok": 1, "by_status": {"ok": 1}})
    _w(rs / "brain_memo.json", {"as_of": d, "flags": []} if memo_ok else {})
    _w(rs / "brain_status.json", {"state": state, "n_flags": 0})


def _steps_on(world, d=ON):
    _cron(world, [f"2026-11-12 02:53:01 done {d}"])
    export(world, now=datetime(2026, 11, 11, 20, 0, tzinfo=UTC), data_date=d)
    return {s["id"]: s for s in doc(world, "ops/health.json", d)["data"]["steps"]}


def test_research_root_is_picked_by_the_shared_rule_main_root_first(world):
    assert research_root.CLAUDE_FROM == ON
    _research(world.data_root, ON, "ok")
    _research(world.claude_root, ON, "partial")
    s = _steps_on(world)                                                                 # 两个根都有：取主根
    assert s["research"]["detail"]["root"] == "line_a_v2" and s["research"]["detail"]["state_raw"] == "ok"
    assert s["brain"]["detail"]["root"] == "line_a_v2" and s["brain"]["status"] == "ok"
    pk = world.research_pick(ON, "brain_memo.json")
    assert pk == research_root.pick(ON, "brain_memo.json", world.data_root, claude=world.claude_root, usable=research_root.memo_usable)      # 与冻结同一个函数、同样的参数


def test_research_root_falls_back_to_claude_only_from_the_effective_day(tmp_path):
    w = make_world(tmp_path)
    _research(w.claude_root, ON, "partial")
    s = _steps_on(w)                                                                     # 主根没有、Claude 根有、日期在生效日当天：取 Claude 根
    assert s["research"]["detail"]["root"] == "line_a_v2_claude" and s["brain"]["detail"]["root"] == "line_a_v2_claude"
    _research(w.data_root, ON, "ok", memo_ok=False)                                      # 主根的备忘是空对象（没得出备忘）：不可用，用 Claude 根的
    s = _steps_on(w)
    assert s["research"]["detail"]["root"] == "line_a_v2" and s["brain"]["detail"]["root"] == "line_a_v2_claude"
    early = "2026-11-10"
    _research(w.claude_root, early, "partial")                                           # 生效日之前：Claude 根不算数
    s = _steps_on(w, early)
    assert s["research"]["status"] == "missing" and s["brain"]["status"] == "missing"
    text = (REPO / "quantmind/v2/mobile_export/build.py").read_text(encoding="utf-8") + (REPO / "quantmind/v2/mobile_export/sources.py").read_text(encoding="utf-8")
    assert "research_roots" not in text and "line_a_v2_claude" not in text                # 导出里不再有自己的一套顺序
    assert src.Paths().research_claude == Path("/home/lenovo/projects/quantmind/data/line_a_v2_claude")


# ============================================================================ APP-B5：个股详情、记分牌、系统承诺对账、复盘
def test_b5_files_are_in_the_trees_with_names_the_gateway_accepts(world):
    import re
    res = export(world)
    root = world.out_root / D
    stems = {p.stem for p in (root / "research").glob("*.json")}
    assert {"stocks", "stock_600109_sh", "stock_600000_sh", "stock_000001_sz", "review"} <= stems
    assert {"scoreboard", "reconcile_system", "experiments"} <= {p.stem for p in (root / "judge").glob("*.json")}
    for t in ("judge", "research"):
        for p in (root / t).glob("*.json"):
            assert re.fullmatch(r"manifest|[a-z0-9_]{1,40}", p.stem), p.name        # 网关的文件名规则（mobile_gw/app.py 的 sync/g/file）
    assert res["statuses"] == {"ok": 18, "missing": 3}
    assert sorted(res["not_ok"]) == ["judge/arena.json:missing", "research/brain.json:missing", "research/review.json:missing"]
    rv = doc(world, "research/review.json")
    assert rv["data"] is None and rv["reason"] == f"没有 {D} 的复盘产物：盘后复盘的公开部分这一天没有生成"     # C14：原来是“现算”那一句；合成世界里没有复盘产物


def test_stock_detail_pillars_are_whitelisted_and_from_the_day_score_file(world):
    export(world)
    s = doc(world, "research/stock_600109_sh.json")
    assert s["status"] == "ok" and s["labels"] == ["待验证"]
    d = s["data"]
    assert [x["section"] for x in d["on_lists"]] == ["premarket"] and d["on_lists"][0]["view_ref"]["ref_kind"] == "freeze"
    pl = d["pillars"]
    assert pl["in_pool"] is True and pl["industry_sw_l1"] == "非银金融" and pl["composite_eqw"] == 61.25 and "未经验证" in pl["composite_note"]
    assert set(pl["dims"]) == set(build.PILLAR_CN)
    f = pl["dims"]["fundamental"]
    assert f["score"] == 64.5 and f["coverage"] == 0.875 and f["n_available"] == "7/8" and f["reason"] is None
    assert len(f["drivers"]) == 3                                                         # 只给前三个
    assert f["drivers"][0] == {"feature": "f_a", "subscore": 0.9, "direction": 1, "contribution": 12.5}       # 没有原值，没有清单外的键
    w = d["wrong_if"]["stock"]
    assert w["veto"]["hits"] == [] and w["veto"]["unknown"] == [{"rule": "veto_holder_reduction", "name": "大股东减持"}]
    assert w["thin_pillars"] == [] and w["risk_flags"] == [{"kind": "event", "text": "公告"}]
    thin = doc(world, "research/stock_600000_sh.json")["data"]
    assert thin["pillars"]["dims"]["flow"] == {"name": "资金情绪", "score": None, "coverage": 0.3, "n_available": "2/8", "drivers": [],
                                               "reason": "可用子项不足一半（覆盖率低于 50%），这一维不给分"}
    assert thin["wrong_if"]["stock"]["thin_pillars"] == ["资金情绪"]
    out = doc(world, "research/stock_000001_sz.json")["data"]
    assert out["pillars"] is None and out["pillars_reason"] == "这只票不在今天的研究池，四维评分不计算"
    assert doc(world, "research/stock_000001_sz.json")["labels"] == []
    idx = doc(world, "research/stocks.json")["data"]
    assert [x["ticker"] for x in idx["stocks"]] == ["000001.SZ", "600000.SH", "600109.SH"] and idx["pillars_status"] == "ok"
    blob = b"".join(all_bytes((world.out_root / D).resolve()).values())
    for bad in (b"987654", b"31415926", "金丝雀".encode(), b"688999", b"market_value", b'"holder"', b'"value"'):
        assert bad not in blob, bad


def test_no_score_file_that_day_is_missing_and_an_older_one_is_not_substituted(world):
    p = next((world.data_root / "v2/pillars/scores").rglob(f"{D}.parquet"))
    write_scores(world.data_root, PREV)
    p.unlink()
    export(world)
    s = doc(world, "research/stock_600109_sh.json")
    assert s["status"] == "ok" and s["data"]["pillars"] is None
    assert s["data"]["pillars_reason"] == f"{D} 没有四维评分文件。最近一份是 {PREV}，不拿它顶替"
    assert s["data"]["wrong_if"]["stock"]["veto"] is None and s["data"]["wrong_if"]["stock"]["veto_note"]
    assert doc(world, "research/stocks.json")["data"]["pillars_status"] == "missing"
    p.write_bytes(b"not a parquet")
    res = export(world, now=datetime(2026, 11, 6, 18, 30, tzinfo=UTC))
    s = doc(world, "research/stock_600109_sh.json")["data"]
    assert s["pillars"] is None and s["pillars_reason"] == build.PILLARS_ERROR == "四维评分文件读不出来，四维拆解暂时不显示"     # 不带类型名（S1 增补 E2）
    assert len(res["export_errors"]) == 1 and res["export_errors"][0].startswith("四维评分 ")


def test_cards_without_a_ticker_get_no_stock_file(tmp_path):
    w = make_world(tmp_path, freeze=False)
    cal = Calendar(DAYS)
    ch = Chain(w.ledger_dir, clock=lambda: FROZEN)
    ch.append(freeze_event(cal, "brain", [make_item(D, "brain", "BAD-TICKER", "caution", "risk", "none", rationale="代码不合格式")]))
    export(w)
    assert [x["ticker"] for x in doc(w, "research/stocks.json")["data"]["stocks"]] == []


def test_scoreboard_only_carries_preregistered_constants(world):
    export(world)
    sb = doc(world, "judge/scoreboard.json")
    assert sb["status"] == "ok"
    d = sb["data"]
    rows = {r["object"]: r for r in d["rows"]}
    assert sorted(rows) == ["ENS20", "ENS63"] and d["order_note"]
    e = rows["ENS20"]
    assert e["forward_since"] == "2026-10-14" and e["breakeven_ic"] == 0.114 and e["looks_at_segments"] == [4, 8, 12, 16]
    assert e["tier"] is None and e["forward"] is None and e["trials"] is None and e["trials_note"] == "未计算"
    assert {x["object"] for x in d["not_available"]} >= {"退出规则 X1 对 X0", "四维合成", "态势 v4"}
    b = json.dumps(sb, ensure_ascii=False)
    for bad in ("docs/", ".md", "data/", "fold", "bundle", "ens_native"):
        assert bad not in b, bad


def test_reconcile_system_one_cell_per_trading_day(world):
    _cron(world, ["2026-10-29 00:30:00 END=2026-10-28 LAST=2026-10-27 open=1", "2026-10-29 02:00:00 done 2026-10-28",
                  "2026-10-30 00:30:00 END=2026-10-29 LAST=2026-10-28 open=1", "2026-10-30 13:00:00 done 2026-10-29",
                  "2026-11-02 13:00:00 END=2026-10-30 LAST=2026-10-29 open=1", "2026-11-02 14:00:00 done 2026-10-30",
                  "2026-11-03 00:30:00 END=2026-11-02 LAST=2026-10-30 open=1", "2026-11-03 01:00:00 FAILED 2026-11-02 (x)",
                  "2026-11-05 00:30:00 END=2026-11-04 LAST=2026-11-03 open=1",
                  "2026-11-06 03:10:00 done 2026-11-05", "2026-11-07 02:53:01 done 2026-11-06"])
    export(world)
    r = doc(world, "judge/reconcile_system.json")
    assert r["status"] == "ok" and r["as_of"] == D
    d = r["data"]
    cells = {c["date"]: c["cell"] for c in d["days"]}
    assert d["n_days"] == 20 and min(cells) == "2026-10-12" and max(cells) == D
    assert [cells[x] for x in ("2026-10-28", "2026-10-29", "2026-10-30", "2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", D)] == \
        ["按时", "晚到", "补跑", "失败", "未运行", "未知", "按时", "按时"]
    assert cells["2026-10-27"] == "未知"                                            # 运行日志够不着
    assert d["by_cell"] == {"按时": 3, "晚到": 1, "补跑": 1, "失败": 1, "未运行": 1, "未知": 13} and d["on_time"] == 3
    day = {c["date"]: c for c in d["days"]}
    assert day[D]["frozen_ok"] == 3 and day[D]["frozen_sections"] == 4 and day["2026-11-05"]["frozen_ok"] == 0
    assert "关机" not in json.dumps([c["cell"] for c in d["days"]], ensure_ascii=False)
    assert day["2026-11-02"]["reason"] == "这一天的数据更新没有完成" and day["2026-10-29"]["reason"] == "产物在结果可见之后才到齐"
    blob = json.dumps(r, ensure_ascii=False)
    for word in ("FAILED", "原话", "cron", "END=", "(x)"):                         # 裁判层不转述运行日志的原话
        assert word not in blob, word


def test_reconcile_system_hides_freeze_counts_when_the_ledger_is_not_trusted(world):
    st = json.loads((world.ledger_dir / "status.json").read_text(encoding="utf-8"))
    st["chain"]["verify_ok"] = False
    _w(world.ledger_dir / "status.json", st)
    export(world)
    d = doc(world, "judge/reconcile_system.json")["data"]
    assert all(c["frozen_ok"] is None for c in d["days"]) and d["frozen_note"]


def test_reconcile_system_without_a_run_log_is_all_unknown(world):
    (world.log_dir / "cron.log").unlink()
    export(world, data_date=D)
    d = doc(world, "judge/reconcile_system.json")["data"]
    assert d["by_cell"]["未知"] == 20 and d["on_time"] == 0


# ============================================================================ APP-B6：Judge B5 的 C1、C2、C3 和记分牌的排序
def _scores_with(world, ticker: str, **cols) -> None:
    """把当日评分文件里某只票的几格改掉（合成数据）。"""
    p = next((world.data_root / "v2/pillars/scores").rglob(f"{D}.parquet"))
    df = pd.read_parquet(p)
    for k, v in cols.items():
        df[k] = df[k].astype(object)
        df.at[ticker, k] = v
    df.to_parquet(p)


@pytest.mark.parametrize(("label", "value"), [("对象", '{"feature": "f_a", "subscore": 0.9}'), ("数", "5"), ("字符串", '"x"')])
def test_b6_c1_a_malformed_drivers_cell_degrades_only_that_stock(world, label, value):
    """Judge B5 的 C1：某一格驱动子项不是数组时，只有这只票的四维拆解没有，别的票和整份快照照常发布。"""
    _scores_with(world, "600109.SH", drivers_flow=value)
    res = export(world)
    assert res["published"] and core.verify_snapshot(world.out_root / D)["ok"]
    s = doc(world, "research/stock_600109_sh.json")
    assert s["status"] == "ok" and s["data"]["pillars"] is None and s["data"]["on_lists"]                 # 冻结时的那部分照常
    assert s["data"]["pillars_reason"] == "评分文件里这只票“资金情绪”一维的驱动子项格式不对，四维拆解没有给出", label
    assert s["data"]["wrong_if"]["stock"]["veto"] is None
    other = doc(world, "research/stock_600000_sh.json")["data"]
    assert other["pillars"] is not None and other["pillars"]["dims"]["fundamental"]["score"] == 64.5
    idx = {x["ticker"]: x["has_pillars"] for x in doc(world, "research/stocks.json")["data"]["stocks"]}
    assert idx == {"000001.SZ": False, "600000.SH": True, "600109.SH": False}


def test_b6_c1_any_error_in_one_stock_marks_only_that_file_missing(world, monkeypatch):
    real = build._pillar_block

    def flaky(rec, fail):
        if rec is not None and rec.get("industry_sw_l1") == "炸":
            raise KeyError("x")
        return real(rec, fail)
    monkeypatch.setattr(build, "_pillar_block", flaky)
    _scores_with(world, "600109.SH", industry_sw_l1="炸")
    res = export(world)
    assert res["published"]
    s = doc(world, "research/stock_600109_sh.json")
    assert s["status"] == "missing" and s["data"] is None and s["reason"] == build.STOCK_ERROR                 # 不带类型名（S1 增补 E2）
    assert res["export_errors"] == ["个股详情 600109.SH KeyError"]                                                # 类型名只在导出日志里
    assert doc(world, "research/stock_600000_sh.json")["status"] == "ok"
    assert {x["ticker"] for x in doc(world, "research/stocks.json")["data"]["stocks"]} == {"000001.SZ", "600000.SH", "600109.SH"}


def test_b6_c3_not_in_pool_and_unknown_veto_rules(world):
    """Judge B5 的 C3（变异 M15、M16）：in_pool 为假的票不给四维；不认识的否决规则名不出去。"""
    _scores_with(world, "600000.SH", in_pool=False)
    _scores_with(world, "600109.SH", veto_rules="veto_st,veto_made_up_rule", veto_unknown="veto_unlock,veto_another_new_one")
    export(world)
    s = doc(world, "research/stock_600000_sh.json")["data"]
    assert s["pillars"] is None and s["pillars_reason"] == "这只票不在今天的研究池，四维评分不计算"
    v = doc(world, "research/stock_600109_sh.json")["data"]["wrong_if"]["stock"]["veto"]
    assert v["hits"] == [{"rule": "veto_st", "name": "ST 或 *ST"}] and v["unknown"] == [{"rule": "veto_unlock", "name": "限售解禁"}]
    blob = b"".join(all_bytes((world.out_root / D).resolve()).values())
    assert b"made_up" not in blob and b"another_new" not in blob


def test_b6_c3_finishing_exactly_at_result_visible_is_late(world):
    """Judge B5 的 C3（变异 M12）：承诺是“在结果可见之前”到齐，恰好在那一刻完成算晚到；早一秒算按时。11-05 的结果可见是北京 11-06 09:25 = 悉尼 12:25。"""
    _cron(world, ["2026-11-05 00:30:00 END=2026-11-04 LAST=2026-11-03 open=1", "2026-11-05 12:24:59 done 2026-11-04",
                  "2026-11-06 00:30:00 END=2026-11-05 LAST=2026-11-04 open=1", "2026-11-06 12:25:00 done 2026-11-05",
                  "2026-11-07 00:30:07 END=2026-11-06 LAST=2026-11-05 open=1", "2026-11-07 02:53:01 done 2026-11-06"])
    export(world)
    cells = {c["date"]: c["cell"] for c in doc(world, "judge/reconcile_system.json")["data"]["days"]}
    assert (cells["2026-11-04"], cells["2026-11-05"], cells[D]) == ("按时", "晚到", "按时")


def test_b6_c2_the_unknown_bound_is_the_first_log_line_not_the_earliest_event_date(world):
    """Judge B5 的 C2（它的 E5d）：日志从 11-02 才开始（之前被覆盖），第一行是给 10-15 的补跑。10-16 到 10-30 查不到记录，只能是“未知”。"""
    _cron(world, ["2026-11-02 09:00:00 END=2026-10-15 LAST=2026-10-14 open=1", "2026-11-02 10:00:00 done 2026-10-15",
                  "2026-11-03 00:30:00 END=2026-11-02 LAST=2026-10-30 open=1", "2026-11-03 02:00:00 done 2026-11-02",
                  "2026-11-04 00:30:00 END=2026-11-03 LAST=2026-11-02 open=1", "2026-11-04 02:00:00 done 2026-11-03",
                  "2026-11-05 00:30:00 END=2026-11-04 LAST=2026-11-03 open=1", "2026-11-05 02:00:00 done 2026-11-04",
                  "2026-11-06 00:30:00 END=2026-11-05 LAST=2026-11-04 open=1", "2026-11-06 03:10:00 done 2026-11-05",
                  "2026-11-07 00:30:07 END=2026-11-06 LAST=2026-11-05 open=1", "2026-11-07 02:53:01 done 2026-11-06"])
    export(world)
    cells = {c["date"]: c["cell"] for c in doc(world, "judge/reconcile_system.json")["data"]["days"]}
    gap = {d: c for d, c in cells.items() if "2026-10-16" <= d <= "2026-10-30"}
    assert len(gap) == 11 and set(gap.values()) == {"未知"}
    assert cells["2026-10-15"] == "补跑" and cells["2026-11-02"] == "按时"                 # 补跑的那一天照样有格子
    (world.log_dir / "cron.log").write_text("retention: no timestamp here\n2026-11-04 00:30:00 END=2026-11-03 LAST=2026-11-02 open=1\n"
                                            "2026-11-04 02:00:00 done 2026-11-03\n2026-11-07 02:53:01 done 2026-11-06\n")
    export(world, now=datetime(2026, 11, 6, 18, 5, tzinfo=UTC))
    cells = {c["date"]: c["cell"] for c in doc(world, "judge/reconcile_system.json")["data"]["days"]}
    assert cells["2026-11-03"] == "按时" and cells["2026-11-02"] == "未知" and cells["2026-11-04"] == "未运行"   # 没有时刻的行不算第一行


def test_b6_scoreboard_is_ordered_by_the_preregistered_date(world, tmp_path, monkeypatch):
    c = {"prereg": "x.md", "alpha_one_sided": 0.0125, "z_downgrade": 1.645,
         "objects": {"AAA_late": {"first_as_of": "2026-12-01", "horizon": "5d"}, "ZZZ_early": {"first_as_of": "2026-10-01", "horizon": "5d"},
                     "MMM_same_day": {"first_as_of": "2026-10-01", "horizon": "5d"}}}
    p = tmp_path / "consts.json"
    p.write_text(json.dumps(c))
    monkeypatch.setattr(build, "M1_CONSTANTS", p)
    export(world)
    d = doc(world, "judge/scoreboard.json")["data"]
    assert [r["object"] for r in d["rows"]] == ["MMM_same_day", "ZZZ_early", "AAA_late"] and "前瞻起点日期" in d["order_note"]


@pytest.mark.parametrize("exc", [RuntimeError, TypeError, ValueError, OSError])
def test_b7_j23_any_kind_of_error_in_one_stock_only_takes_that_file_down(world, monkeypatch, exc):
    """Judge B6 的 J23：兜底收的是任何错误，不只是 KeyError。"""
    real = build._pillar_block

    def flaky(rec, fail):
        if rec is not None and rec.get("industry_sw_l1") == "炸":
            raise exc("x")
        return real(rec, fail)
    monkeypatch.setattr(build, "_pillar_block", flaky)
    _scores_with(world, "600109.SH", industry_sw_l1="炸")
    assert (res := export(world))["published"]
    s = doc(world, "research/stock_600109_sh.json")
    assert s["status"] == "missing" and s["reason"] == build.STOCK_ERROR and exc.__name__ not in json.dumps(s, ensure_ascii=False)
    assert res["export_errors"] == [f"个股详情 600109.SH {exc.__name__}"]                   # 类型名进了导出日志（S1 增补 F3，Judge P3-N）
    assert doc(world, "research/stock_600000_sh.json")["status"] == "ok"


# ---------------------------------------------------------------------------- 事后改动 28.4：sources.py 的三个正则整串匹配、数字只认 ASCII
_OLD_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")                       # 改动前的写法：只在测试里拿来对照，结论要与新的一样
_OLD_CRON = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) (.*)$")
_OLD_STEP = re.compile(r"^(\S+) (start|exit)(?: (-?\d+))? (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})(?: \((\w+)\))?\s*$")
_AR, _FU = "\u0661", "\uff11"                                           # 阿拉伯-印度数字 1、全角数字 1


def test_28_4_sources_regexes_match_the_whole_string_and_ascii_digits_only():
    cases = {
        src.DATE_RE: ("2026-11-06", ["2026-11-0" + _AR, "2026-11-0" + _FU, "２０２６-11-06"]),
        src._CRON_RE: ("2026-11-06 18:01:02 done 2026-11-06", ["2026-11-0" + _AR + " 18:01:02 done x", "2026-11-06 18:01:0" + _FU + " done x"]),
        src._STEP_RE: ("daily_v2 exit 0 2026-11-06 18:01:02", ["daily_v2 exit " + _AR + " 2026-11-06 18:01:02", "daily_v2 exit 0 2026-11-06 18:01:0" + _FU]),
    }
    for rx, (good, uni) in cases.items():
        assert rx.match(good), rx.pattern
        bad = uni + ([good + "\n", good + "\r\n", good + "\n\n", "\n" + good] if rx is not src._STEP_RE else ["\n" + good])
        if rx is src.DATE_RE:
            bad += [good + "\r"]
        for b in bad:
            assert rx.match(b) is None, (rx.pattern, repr(b))
        assert rx.pattern.endswith("\\Z") and "\\d" not in rx.pattern and "$" not in rx.pattern, rx.pattern
    # _STEP_RE 的 \s* 本来就吃掉行尾空白：末尾的换行、\r 新旧都收，结论相同
    for tail in ("\n", "\r", "\r\n", "  "):
        line = "daily_v2 exit 0 2026-11-06 18:01:02" + tail
        assert bool(src._STEP_RE.match(line)) == bool(_OLD_STEP.match(line)) is True, repr(tail)


def test_28_4_cron_log_start_and_events_unchanged_on_synthetic_logs(tmp_path, monkeypatch):
    """逐行迭代文件时行尾带 \\n：cron_log_start 去掉它再匹配，结论与改动前（$ 放过换行）相同。cron_events、day_steps 也与旧正则的结论相同。"""
    from types import SimpleNamespace
    lines = ["# 注释行", "2026-11-04 18:00:01 END=2026-11-04", "garbage", "2026-11-04 21:10:00 done 2026-11-04", "2026-11-05 18:00:01 END=2026-11-05",
             "2026-11-05 22:00:00 FAILED 2026-11-05", "2026-11-06 18:00:01 END=2026-11-06", "2026-11-06 20:00:00 HELD 2026-11-06", "2026-11-0" + _AR + " 18:00:00 done x"]
    for nl in ("\n", "\r\n"):
        d = tmp_path / ("lf" if nl == "\n" else "crlf")
        (d / "20261106").mkdir(parents=True)
        (d / "cron.log").write_bytes(nl.join(lines).encode("utf-8") + nl.encode())
        (d / "20261106/status").write_bytes(nl.join(["daily_v2 start 2026-11-06 18:01:02", "daily_v2 exit 0 2026-11-06 18:20:00",
                                                     "brain start 2026-11-06 18:21:00", "brain exit 3 2026-11-06 18:30:00 (soft)", "junk"]).encode() + nl.encode())
        paths = SimpleNamespace(log_dir=d, local_tz="Australia/Sydney")
        new = (src.cron_log_start(paths), src.cron_events(paths), src.day_steps(paths, "2026-11-06"))
        assert new[0] == "2026-11-04" and len(new[1]) == 6 and [s["status"] for s in new[2]] == ["ok", "failed"]
        monkeypatch.setattr(src, "_CRON_RE", _OLD_CRON)
        monkeypatch.setattr(src, "_STEP_RE", _OLD_STEP)
        monkeypatch.setattr(src, "DATE_RE", _OLD_DATE)
        old = (src.cron_log_start(paths), src.cron_events(paths), src.day_steps(paths, "2026-11-06"))
        monkeypatch.undo()
        assert new == old, nl
    (tmp_path / "only_comment").mkdir()
    (tmp_path / "only_comment/cron.log").write_text("# 没有带时刻的行\n", encoding="utf-8")
    assert src.cron_log_start(SimpleNamespace(log_dir=tmp_path / "only_comment")) is None


def test_28_4_dated_names_pick_the_same_with_old_and_new_patterns(tmp_path):
    """last_dated_dir 和四维评分文件的挑法：合成的名字里，正常的日期名新旧结论相同；只有带换行、非 ASCII 数字的名字新的不认。"""
    normal = ["2026-11-03", "2026-11-04", "2026-11-05", "latest", "2026-11", "20261105", "2026-11-05.bak", "_tmp"]
    odd = ["2026-11-0" + _AR, "2026-11-0" + _FU]
    for n in normal + odd:
        (tmp_path / "dirs" / n).mkdir(parents=True)
        (tmp_path / "scores").mkdir(exist_ok=True)
        (tmp_path / "scores" / f"{n}.parquet").write_bytes(b"")
    for n in normal:
        assert bool(src.DATE_RE.match(n)) == bool(_OLD_DATE.match(n)), n
    for n in odd:
        assert _OLD_DATE.match(n) and not src.DATE_RE.match(n), n   # 旧的认 Unicode 数字，新的不认
    assert src.last_dated_dir(tmp_path / "dirs", "2026-11-06") == "2026-11-05"
    stems = sorted(x.stem for x in (tmp_path / "scores").glob("2*.parquet") if x.stem < "2026-11-06" and src.DATE_RE.match(x.stem))
    assert stems == ["2026-11-03", "2026-11-04", "2026-11-05"]


def test_28_6_cron_log_with_a_bom_reads_the_same(tmp_path):
    """cron.log 开头带 BOM：cron_log_start、cron_events 的结果与没有 BOM 的文件逐项相同，第一行的事件不漏（事后改动 28.6）。"""
    from types import SimpleNamespace
    lines = ["2026-11-03 18:00:01 END=2026-11-03", "2026-11-04 21:10:00 done 2026-11-03", "2026-11-05 18:00:01 END=2026-11-05",       # 第一行的日期独一份：被 BOM 挡住就看得出来
             "2026-11-05 22:00:00 FAILED 2026-11-05"]
    for nl in ("\n", "\r\n"):
        got = {}
        for tag, bom in (("plain", b""), ("bom", b"\xef\xbb\xbf")):
            d = tmp_path / f"{tag}_{len(nl)}"
            d.mkdir()
            (d / "cron.log").write_bytes(bom + nl.join(lines).encode("utf-8") + nl.encode())
            paths = SimpleNamespace(log_dir=d, local_tz="Australia/Sydney")
            got[tag] = (src.cron_log_start(paths), src.cron_events(paths))
        assert got["bom"] == got["plain"], nl
        start, events = got["bom"]
        assert start == "2026-11-03" and len(events) == 4 and events[0]["date"] == "2026-11-03"      # 第一行没有被 BOM 挡住


# ---------------------------------------------------------------------------- 事后改动 28.7：read_jsonl 去 BOM；三处读日志的行为钉住
def _log_paths(d):
    from types import SimpleNamespace
    return SimpleNamespace(log_dir=d, local_tz="Australia/Sydney")


def test_28_7_read_jsonl_keeps_the_first_record_behind_a_bom(tmp_path):
    """P3-1：actions.jsonl 开头带 BOM，第一条记录不丢；切行仍只按 \n（事后改动 18）。"""
    rows = [{"t": "done", "i": 0}, {"t": "done", "i": 1}, {"t": "intent", "i": 2}]
    body = "\n".join(json.dumps(r) for r in rows) + "\n"
    a, b = tmp_path / "plain.jsonl", tmp_path / "bom.jsonl"
    a.write_bytes(body.encode())
    b.write_bytes(b"\xef\xbb\xbf" + body.encode())
    assert src.read_jsonl(b) == src.read_jsonl(a) == rows
    c = tmp_path / "bom_mid.jsonl"                                       # 只剥文件开头的一个：第二行行首的 BOM 仍让那一行读不出来
    c.write_bytes(b"\xef\xbb\xbf" + (json.dumps(rows[0]) + "\n\ufeff" + json.dumps(rows[1]) + "\n" + json.dumps(rows[2]) + "\n").encode())
    assert src.read_jsonl(c) == [rows[0], rows[2]]


def test_28_7_only_the_bom_at_the_very_start_is_stripped(tmp_path):
    """P3-2：只剥文件开头的一个 BOM。第二行行首的 BOM 不剥，那一行照旧认不出；开头连着两个 BOM 只剥一个。"""
    d = tmp_path / "mid"
    (d / "20261106").mkdir(parents=True)
    (d / "cron.log").write_bytes(("# 注释\n\ufeff2026-11-02 18:00:01 END=2026-11-02\n2026-11-04 18:00:01 END=2026-11-04\n"
                                  "2026-11-04 21:00:00 done 2026-11-04\n").encode())
    (d / "20261106/status").write_bytes("daily_v2 start 2026-11-06 18:01:02\n\ufeffbrain start 2026-11-06 18:21:00\n".encode())
    pa = _log_paths(d)
    assert src.cron_log_start(pa) == "2026-11-04"                       # 带 BOM 的那一行不算第一行
    assert [e["date"] for e in src.cron_events(pa)] == ["2026-11-04", "2026-11-04"]      # 带 BOM 的那一行不是事件
    assert [s["name"] for s in src.day_steps(pa, "2026-11-06")] == ["daily_v2", "\ufeffbrain"]
    d2 = tmp_path / "two"
    (d2 / "20261106").mkdir(parents=True)
    (d2 / "cron.log").write_bytes(b"\xef\xbb\xbf\xef\xbb\xbf2026-11-03 18:00:01 END=2026-11-03\n2026-11-04 18:00:01 END=2026-11-04\n")
    (d2 / "20261106/status").write_bytes(b"\xef\xbb\xbf\xef\xbb\xbfdaily_v2 start 2026-11-06 18:01:02\n")
    pb = _log_paths(d2)
    assert src.cron_log_start(pb) == "2026-11-04" and [e["date"] for e in src.cron_events(pb)] == ["2026-11-04"]
    assert [s["name"] for s in src.day_steps(pb, "2026-11-06")] == ["\ufeffdaily_v2"]


def test_28_7_bad_bytes_do_not_break_the_log_readers(tmp_path):
    """P3-3：日志里有非法字节（errors="replace"）：三个函数照常返回，不抛 UnicodeDecodeError，其余行照常解析。read_jsonl 同样。"""
    d = tmp_path / "bad"
    (d / "20261106").mkdir(parents=True)
    (d / "cron.log").write_bytes(b"2026-11-04 18:00:01 END=2026-11-04 \xff\xfe\n2026-11-04 21:00:00 done 2026-11-04\n\xc3\x28 garbage\n")
    (d / "20261106/status").write_bytes(b"daily_v2 start 2026-11-06 18:01:02\n\xff\xfe\xfd\ndaily_v2 exit 0 2026-11-06 18:20:00\n")
    pa = _log_paths(d)
    assert src.cron_log_start(pa) == "2026-11-04"
    assert [(e["kind"], e["date"]) for e in src.cron_events(pa)] == [("start", "2026-11-04"), ("done", "2026-11-04")]
    assert [(s["name"], s["status"]) for s in src.day_steps(pa, "2026-11-06")] == [("daily_v2", "ok")]
    j = tmp_path / "bad.jsonl"
    j.write_bytes(b'{"i": 0}\n\xff\xfe\n{"i": 1}\n')
    assert src.read_jsonl(j) == [{"i": 0}, {"i": 1}]


def test_28_7_lone_cr_line_endings(tmp_path):
    """P3-4：单独的 \r 做行尾时照常分行（cron_events、day_steps 按 splitlines，cron_log_start 走通用换行）。"""
    d = tmp_path / "cr"
    (d / "20261106").mkdir(parents=True)
    (d / "cron.log").write_bytes(b"2026-11-03 18:00:01 END=2026-11-03\r2026-11-03 21:00:00 done 2026-11-03\r2026-11-04 18:00:01 END=2026-11-04\r")
    (d / "20261106/status").write_bytes(b"daily_v2 start 2026-11-06 18:01:02\rdaily_v2 exit 0 2026-11-06 18:20:00\rbrain start 2026-11-06 18:21:00\r")
    pa = _log_paths(d)
    assert src.cron_log_start(pa) == "2026-11-03"
    assert [(e["kind"], e["date"]) for e in src.cron_events(pa)] == [("start", "2026-11-03"), ("done", "2026-11-03"), ("start", "2026-11-04")]
    assert [(s["name"], s["status"]) for s in src.day_steps(pa, "2026-11-06")] == [("daily_v2", "ok"), ("brain", "unknown")]


def test_28_8_read_jsonl_splits_on_newline_only(tmp_path):
    """R-3：只按 \n 切行（事后改动 18）。字符串值里的 U+2028、U+2029、U+0085、\r、\x0c 原样写出（ensure_ascii=False），整条读回；
    换成 splitlines() 会把这些记录切断、丢掉。"""
    rows = [{"note": "行分隔符\u2028在中间", "i": 0}, {"note": "段分隔符\u2029在中间", "i": 1}, {"note": "下一行\x85在中间", "i": 2},
            {"note": "换页\x0c和回车\r也在中间", "i": 3}]
    p = tmp_path / "actions.jsonl"
    body = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n"
    assert "\u2028" in body and "\x85" in body                           # 确实是原样写出，不是转义
    p.write_bytes(body.encode("utf-8"))
    assert src.read_jsonl(p) == rows
    assert len(body.splitlines()) > len(rows)                             # 对照：splitlines() 会多切出几段


def test_28_9_test_source_has_no_invisible_literals():
    """28.9（S-3）：本测试文件里除了普通空格和制表符，不许有任何看不见的字面字符（控制字符、格式字符如 BOM、行和段分隔符、非普通空格）。
    这类字符要写成转义：编辑器、格式化工具、diff 可能把它们悄悄删掉或当成换行，测试就失效了。"""
    import unicodedata
    bad = []
    for i, line in enumerate(Path(__file__).read_text(encoding="utf-8").split("\n"), 1):
        for ch in line:
            cat = unicodedata.category(ch)
            if (cat in ("Cc", "Cf", "Zl", "Zp", "Co", "Cn") and ch != "\t") or (cat == "Zs" and ch != " "):
                bad.append((i, f"U+{ord(ch):04X}"))
    assert bad == [], bad
