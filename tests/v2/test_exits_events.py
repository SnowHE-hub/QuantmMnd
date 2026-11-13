"""V2 Beta B3：事件来源（按时点）——合成的数据湖快照、巨潮公告分片、每日运行的旁路与大脑备忘，全部在临时目录."""
from __future__ import annotations

import json

import pandas as pd
import pytest

from quantmind.v2.exits.config import load_config
from quantmind.v2.exits.events import EventSource
from quantmind.v2.exits.rules import classify_event

T, U = "600000.SH", "000001.SZ"
AS_OF = pd.Timestamp("2026-10-23")
P6 = load_config()["rules"]["R6_event_veto"]


def _w(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_parquet(path)


@pytest.fixture
def lake(tmp_path):
    lk, ev = tmp_path / "lake", tmp_path / "lake/events"
    _w(ev / "fina_audit_20261020.parquet", [
        {"ts_code": T, "ann_date": "20261015", "end_date": "20251231", "audit_result": "保留意见"},
        {"ts_code": T, "ann_date": "20261026", "end_date": "20251231", "audit_result": "否定意见"},      # as_of 之后
        {"ts_code": U, "ann_date": "20260801", "end_date": "20251231", "audit_result": "无法表示意见"}])  # 窗口之前
    _w(ev / "forecast_20261023.parquet", [{"ts_code": U, "ann_date": "20261022", "end_date": "20260930", "type": "预减",
                                           "p_change_min": -60.0, "p_change_max": -40.0}])
    _w(ev / "express_20261023.parquet", [{"ts_code": U, "ann_date": "20261021", "end_date": "20260930", "yoy_net_profit": -10.0}])
    _w(ev / "stk_holdertrade_20261023.parquet", [{"ts_code": U, "ann_date": "20261020", "holder_name": "大股东", "in_de": "DE",
                                                  "change_ratio": 1.5}])
    _w(ev / "namechange_20261023.parquet", [{"ts_code": U, "ann_date": "20261019", "name": "*ST平安", "start_date": "20261020"}])
    _w(ev / "share_float_20261023.parquet", [
        {"ts_code": T, "ann_date": "20261001", "float_date": "20261110", "float_ratio": 3.0},
        {"ts_code": T, "ann_date": "20261002", "float_date": "20261112", "float_ratio": 2.5},
        {"ts_code": T, "ann_date": "20261030", "float_date": "20261113", "float_ratio": 9.0},           # 公告在 as_of 之后
        {"ts_code": T, "ann_date": "20261001", "float_date": "20261230", "float_ratio": 9.0}])          # 超出窗口
    _w(lk / "text/cninfo/_parts/20261022.parquet", [
        {"announcementId": "111", "secCode": "600000", "announcementTitle": "关于收到中国证监会立案告知书的公告"},
        {"announcementId": "112", "secCode": "600000", "announcementTitle": "2026年第三季度报告"},
        {"announcementId": "113", "secCode": "000001", "announcementTitle": "关于撤销退市风险警示的公告"}])
    out = tmp_path / "out"
    run = out / "runs/2026-10-22"
    _w(run / "bypass.parquet", [{"ticker": T, "importance": "major", "n_events": 2, "rules": "C:M:x,E05",
                                 "evidence_ids": ["cninfo:ann:111", "cninfo:ann:999"], "summaries": ["立案", "其他重大事项"],
                                 "rule_version": "v"}])
    (run / "day_x.json").write_text(json.dumps({"outputs": {"bypass": str(run / "bypass.parquet")}}), encoding="utf-8")
    memo = out / "research/daily/2026-10-22/brain_memo.json"
    memo.parent.mkdir(parents=True)
    memo.write_text(json.dumps({"flags": [{"ticker": U, "action": "caution", "reason": "高 beta", "evidence_ids": ["x"]}]}),
                    encoding="utf-8")
    return lk, out


def test_scan_point_in_time_windows_and_evidence_ids(lake):
    lk, out = lake
    src = EventSource(lk, out, run_dates=[pd.Timestamp("2026-10-22")])
    ev, st = src.scan([T, U], AS_OF, pd.Timestamp("2026-09-24"), pd.Timestamp("2026-11-20"))
    assert all(v == "ok" for v in st.values()), st
    t = {e.evidence_id: e for e in ev[T]}
    assert "tushare:fina_audit:600000.SH:20251231:20261015" in t
    assert not any("20261026" in k for k in t)                                       # as_of 之后公告的不读
    un = next(e for e in ev[T] if e.kind == "unlock")
    assert un.attrs["float_ratio_sum"] == pytest.approx(5.5) and un.attrs["float_dates"] == ["2026-11-10", "2026-11-12"]
    cn = {e.evidence_id: e for e in ev[T] if e.source == "cninfo"}
    assert set(cn) == {"cninfo:ann:111"} and cn["cninfo:ann:111"].attrs["event_type"] == "investigation"
    by = next(e for e in ev[T] if e.source == "bypass")
    assert by.attrs["evidence_ids"] == ["cninfo:ann:999"]                            # 已被巨潮覆盖的证据不重复计
    u = {e.kind for e in ev[U]}
    assert {"forecast", "express", "holder_trade", "namechange", "cninfo", "brain"} <= u
    assert not any(e.kind == "audit" for e in ev[U])                                 # 窗口之前


def test_classification_of_scanned_events(lake):
    lk, out = lake
    ev, _ = EventSource(lk, out, run_dates=[pd.Timestamp("2026-10-22")]).scan(
        [T, U], AS_OF, pd.Timestamp("2026-09-24"), pd.Timestamp("2026-11-20"))
    sev = {(e.ticker, e.kind, e.evidence_id): classify_event(e, P6) for v in ev.values() for e in v}
    def get(t, k):
        return [s for (tt, kk, _), s in sev.items() if tt == t and kk == k]
    assert get(T, "audit") == ["veto"] and get(T, "cninfo") == ["veto"] and get(T, "unlock") == ["moderate"]
    assert get(T, "bypass") == ["moderate"]
    assert get(U, "forecast") == ["moderate"] and get(U, "express") == ["info"] and get(U, "holder_trade") == ["moderate"]
    assert get(U, "namechange") == ["veto"] and get(U, "cninfo") == ["info"] and get(U, "brain") == ["info"]


def test_missing_sources_reported_not_silently_empty(tmp_path):
    src = EventSource(tmp_path / "nolake", tmp_path / "noout", run_dates=[])
    ev, st = src.scan([T], AS_OF, pd.Timestamp("2026-09-24"), pd.Timestamp("2026-11-20"))
    assert ev[T] == [] and all(v.startswith("missing") for v in st.values()) and "bypass" in st and "cninfo" in st
    assert "还没有任何每日运行" in st["bypass"]


def test_missing_daily_runs_message_comes_from_run_dates(tmp_path):
    runs = [pd.Timestamp("2026-11-02"), pd.Timestamp("2026-11-05")]           # 都在窗口之外
    _, st = EventSource(tmp_path / "nolake", tmp_path / "noout", run_dates=runs).scan(
        [T], AS_OF, pd.Timestamp("2026-09-24"), pd.Timestamp("2026-11-20"))
    assert "2026-11-02 ～ 2026-11-05" in st["bypass"] and "2026-10-12" not in st["bypass"]


# ---------------------------------------------------------------------------- D1 事后改动 17 / 17.7：大脑备忘在 Claude 根
def _memo(root, ds, ticker, action="review_holding"):
    p = root / "research/daily" / ds / "brain_memo.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"as_of": ds, "flags": [{"ticker": ticker, "action": action, "reason": "r", "evidence_ids": ["x"]}]}),
                 encoding="utf-8")


def _run_day(out, ds):
    (out / "runs" / ds).mkdir(parents=True, exist_ok=True)
    (out / "runs" / ds / "day_x.json").write_text(json.dumps({"outputs": {}}), encoding="utf-8")


def _brain(lk, out, runs, as_of):
    src = EventSource(lk, out, run_dates=[pd.Timestamp(r) for r in runs])
    ev, st = src.scan([T, U], pd.Timestamp(as_of), pd.Timestamp("2026-10-20"), pd.Timestamp("2026-12-20"))
    return [e for v in ev.values() for e in v if e.kind == "brain"], st["brain"]


@pytest.fixture
def claude_on(monkeypatch):
    """把开关打开：只用来证明打开后的读法，生产默认是关的。"""
    from quantmind.v2.exits import events as ev_mod
    monkeypatch.setattr(ev_mod, "READ_CLAUDE_BRAIN", True)


def test_claude_root_brain_memo_is_not_read_by_default(lake):
    """17.7：Haiku 标记在复核之前不能进 B4。Claude 根里有可用备忘（生效日及以后），B4 的大脑来源仍然报 missing，一条事件也没有。"""
    from quantmind.v2.exits import events as ev_mod
    assert ev_mod.READ_CLAUDE_BRAIN is False
    lk, out = lake
    claude = out.with_name(out.name + "_claude")
    for ds in ("2026-11-11", "2026-11-12"):
        _memo(claude, ds, T)
        _run_day(out, ds)
    br, st = _brain(lk, out, ["2026-11-11", "2026-11-12"], "2026-11-12")
    assert br == [] and st == "missing: 窗口内的运行日没有 Agent 大脑备忘"
    (out / "research/daily/2026-11-12").mkdir(parents=True)
    (out / "research/daily/2026-11-12/brain_memo.json").write_text("{}", encoding="utf-8")       # 主根是空备忘：也不落到 Claude 根
    br, st = _brain(lk, out, ["2026-11-11", "2026-11-12"], "2026-11-12")
    assert br == [] and st == "ok"                                         # 与改动之前相同：主根有文件就算来源在
    _memo(out, "2026-11-12", U, action="caution")                          # 主根（DeepSeek）的备忘照旧读
    br, st = _brain(lk, out, ["2026-11-11", "2026-11-12"], "2026-11-12")
    assert st == "ok" and [(e.ticker, e.date, e.attrs) for e in br] == [(U, "2026-11-12", {"action": "caution", "evidence_ids": ["x"]})]


def test_claude_root_does_not_change_diagnosis_inputs_by_default(lake):
    """同一批输入，Claude 根有没有备忘，scan 的全部结果逐项相同。"""
    lk, out = lake
    _run_day(out, "2026-11-11")
    args = ([T, U], pd.Timestamp("2026-11-11"), pd.Timestamp("2026-09-24"), pd.Timestamp("2026-12-20"))
    before = EventSource(lk, out, run_dates=[pd.Timestamp("2026-10-22"), pd.Timestamp("2026-11-11")]).scan(*args)
    _memo(out.with_name(out.name + "_claude"), "2026-11-11", T)
    after = EventSource(lk, out, run_dates=[pd.Timestamp("2026-10-22"), pd.Timestamp("2026-11-11")]).scan(*args)
    assert after == before


def test_switch_on_reads_claude_root_from_effective_date(lake, claude_on):
    """开关打开后的读法（现在不生效）：生效日起读 Claude 根，事件带 root，review_holding 算中等事件。"""
    lk, out = lake
    claude = out.with_name(out.name + "_claude")
    _memo(claude, "2026-11-11", T)
    _run_day(out, "2026-11-11")
    br, st = _brain(lk, out, ["2026-11-11"], "2026-11-11")
    assert st == "ok" and [(e.ticker, e.date, e.evidence_id) for e in br] == [(T, "2026-11-11", f"brain:2026-11-11:{T}")]
    assert br[0].attrs["root"] == "out_claude" and classify_event(br[0], P6) == "moderate"


def test_switch_on_effective_date_and_priority(lake, claude_on):
    lk, out = lake
    claude = out.with_name(out.name + "_claude")
    for ds in ("2026-11-10", "2026-11-11"):
        _run_day(out, ds)
    _memo(claude, "2026-11-10", T)                                         # 生效日之前：Claude 根不读
    br, st = _brain(lk, out, ["2026-11-10"], "2026-11-10")
    assert br == [] and st.startswith("missing")
    _memo(claude, "2026-11-11", T)
    _memo(out, "2026-11-11", U, action="caution")                          # 两个根都有：取主根，事件不带 root
    br, st = _brain(lk, out, ["2026-11-10", "2026-11-11"], "2026-11-11")
    assert [(e.ticker, e.attrs["action"]) for e in br] == [(U, "caution")] and "root" not in br[0].attrs
    (out / "research/daily/2026-11-11/brain_memo.json").write_text("{}", encoding="utf-8")   # 主根是空备忘：取 Claude 根
    br, _ = _brain(lk, out, ["2026-11-11"], "2026-11-11")
    assert [(e.ticker, e.attrs.get("root")) for e in br] == [(T, "out_claude")]


def test_old_fixture_memo_without_as_of_still_read_from_primary(lake):
    """改动之前的读法不查 as_of：主根里的备忘照旧读，事件内容与之前相同。"""
    lk, out = lake
    br, st = _brain(lk, out, ["2026-10-22"], "2026-10-23")
    assert st == "ok" and [(e.ticker, e.attrs) for e in br] == [(U, {"action": "caution", "evidence_ids": ["x"]})]
