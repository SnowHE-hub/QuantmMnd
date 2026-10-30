"""D3b 早盘公告增量刷新（离线：假公告分区、假交易日历、临时目录）：窗口边界、去重、没有时分的处理、分类器失败时的记录。"""
from __future__ import annotations

import json

import pandas as pd

from quantmind.v2.pillars import ann_refresh as ar
from quantmind.v2.pillars.common import Calendar

CAL = Calendar(pd.to_datetime(["2026-10-22", "2026-10-23", "2026-10-26", "2026-10-27"]))
D = "2026-10-26"                                            # 上一交易日 10-23（周五）


def _row(aid, t, title="关于召开股东大会的通知", fetched="2026-10-26T08:40:00+08:00", code="600001"):
    ts = pd.Timestamp(t, tz="Asia/Shanghai")
    return {"announcementId": aid, "secCode": code, "secName": "测试", "announcementTitle": title,
            "announcementTime": ts.value // 10 ** 6, "adjunctUrl": f"finalpage/{ts.date()}/{aid}.PDF",
            "publish_ts_bj": ts.isoformat(), "fetched_at": fetched}


def _parts(tmp_path, rows):
    p = tmp_path / "parts"
    p.mkdir(exist_ok=True)
    df = pd.DataFrame(rows)
    df["_d"] = [pd.Timestamp(r["publish_ts_bj"]).strftime("%Y%m%d") for r in rows]
    for d, g in df.groupby("_d"):
        g.drop(columns="_d").to_parquet(p / f"{d}.parquet")
    return p


ROWS = [
    _row("a", "2026-10-23 14:59:59"),            # 上一交易日盘中：10-23 已可用 → 不进
    _row("a2", "2026-10-23 15:00:00"),           # 恰好 15:00：仍算盘中（<= 15:00）→ 不进
    _row("b", "2026-10-23 15:00:01"),            # 收盘后 → 进
    _row("c", "2026-10-23 00:00:00"),            # 只有日期、日期在 D 之前 → 可用日 D → 进
    _row("d", "2026-10-24 10:00:00"),            # 周六 → 进
    _row("e", "2026-10-26 08:59:59"),            # D 早盘 → 进
    _row("f", "2026-10-26 09:00:00"),            # 恰好 09:00 → 进（<=）
    _row("g", "2026-10-26 09:00:01"),            # 09:00 之后 → 不进
    _row("h", "2026-10-26 00:00:00"),            # 只有日期、就是 D → 次日可用 → 不进
    _row("i", "2026-10-22 20:00:00"),            # 前天晚上 → 10-23 已可用 → 不进
]


def test_window_boundaries_and_date_only(tmp_path):
    raw, _ = ar.read_parts(list(pd.date_range("2026-10-22", D)), _parts(tmp_path, ROWS))
    df, st = ar.window(raw, D, CAL)
    assert sorted(df["announcementId"]) == ["b", "c", "d", "e", "f"]
    assert st["date_only_dated_today_deferred"] == 1 and st["timed_after_cutoff"] == 1
    assert not df.set_index("announcementId").loc["c", "has_time"] and df.set_index("announcementId").loc["b", "has_time"]
    assert (df["avail"] == pd.Timestamp(D)).all() and set(df["ticker"]) == {"600001.SH"}


def test_dedup_by_id_and_fetch_cutoff(tmp_path):
    rows = [_row("x", "2026-10-23 18:00:00", title="旧标题", fetched="2026-10-23T22:00:00+08:00"),
            _row("x", "2026-10-23 18:00:00", title="新标题", fetched="2026-10-26T08:30:00+08:00"),
            _row("x", "2026-10-23 18:00:00", title="截止后", fetched="2026-10-26T09:30:00+08:00"),
            _row("y", "2026-10-26 08:00:00", fetched="2026-10-26T09:10:00+08:00")]      # 09:00 后才抓到：当时不可知
    raw = pd.DataFrame(rows)
    df, st = ar.window(raw, D, CAL)
    assert list(df["announcementId"]) == ["x"] and df["title"].iloc[0] == "新标题" and df["n_fetches"].iloc[0] == 2
    assert st["fetched_after_cutoff"] == 2 and st["latest_fetch_bj"].startswith("2026-10-26 08:30")


def test_run_rule_fallback_veto_and_append_only(tmp_path):
    rows = ROWS + [_row("v", "2026-10-25 19:00:00", title="关于公司收到中国证券监督管理委员会立案告知书的公告", code="000002"),
                   _row("w", "2026-10-25 19:00:00", title="关于收到中国证监会结案通知书的公告", code="000003")]
    parts = _parts(tmp_path, rows)
    out = tmp_path / "out"
    m = ar.run(D, parts_dir=parts, out_root=out, cal=CAL, mem_mb=500, pool_fn=lambda d: ["000002.SZ"])
    assert m["rc"] == 0 and m["classifier"]["mode"] == "rule" and "MemAvailable" in m["classifier"]["reason"]
    df = pd.read_parquet(m["outputs"]["ann"]["path"])
    assert set(df["source"]) == {"rule"} and len(df) == 7
    v = pd.read_parquet(m["outputs"]["veto"]["path"])
    assert list(v["announcementId"]) == ["v"] and bool(v["veto_investigation"].iloc[0]) and bool(v["in_pool_prev"].iloc[0])
    assert [h["announcementId"] for h in m["veto_hits"]] == ["v"] and m["veto_hits"][0]["veto_investigation"] is True
    m2 = ar.run(D, parts_dir=parts, out_root=out, cal=CAL, mem_mb=500, pool_fn=lambda d: [])
    od = out / D
    assert len(list(od.glob("ann_*.parquet"))) == 2 and len(list(od.glob("manifest_*.json"))) == 2   # 只追加
    assert m2["outputs"]["ann"]["path"] != m["outputs"]["ann"]["path"]
    from quantmind.v2.pillars.common import file_sig
    assert file_sig(m["outputs"]["ann"]["path"])["sha256"] == m["outputs"]["ann"]["sha256"]                 # 第一份没被改


def test_classifier_failure_recorded_titles_kept(tmp_path, monkeypatch):
    class Boom:
        degraded = None

        def classify(self, titles):
            raise RuntimeError("torch exploded")
    monkeypatch.setattr(ar, "make_classifier", lambda mode, mem: (Boom(), {"requested": mode}))
    m = ar.run(D, parts_dir=_parts(tmp_path, ROWS), out_root=tmp_path / "out", cal=CAL, mem_mb=8000,
               pool_fn=lambda d: (_ for _ in ()).throw(FileNotFoundError("no F2")))
    assert m["rc"] == 1 and m["classifier"]["mode"] == "failed" and "torch exploded" in m["classifier"]["error"]
    df = pd.read_parquet(m["outputs"]["ann"]["path"])
    assert len(df) == 5 and df["event_type"].isna().all() and df["title"].notna().all()
    assert "error" in m["pool"]
    man = json.loads(next((tmp_path / "out" / D).glob("manifest_*.json")).read_text(encoding="utf-8"))
    assert man["rc"] == 1 and man["n_ann"] == 5


def test_missing_parts_and_non_trading_day(tmp_path):
    m = ar.run(D, parts_dir=tmp_path / "none", out_root=tmp_path / "out", cal=CAL, mem_mb=500, pool_fn=lambda d: [])
    assert m["rc"] == 0 and m["n_ann"] == 0 and all(v is None for v in m["inputs"].values())
    assert ar.main(["--date", "2026-10-25"]) == 0                                            # 周日
