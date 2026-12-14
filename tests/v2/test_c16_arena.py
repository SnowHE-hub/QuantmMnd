"""C16 擂台页：judge/arena.json（ar-1）。设计见 docs/v2/prereg/C16_arena_page.md；合同见 D1 事后改动 33。

全部是临时目录里造的合成 arena 产物（批次、报告、净值都是编的）。不读仓库里真实的 arena 目录。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pandas as pd
import pytest
from test_mobile_export import all_bytes, doc, export, make_world

from quantmind.v2.decision_ledger.privacy import find_violation
from quantmind.v2.mobile_export import build

LABELS = ("10 万", "50 万", "100 万", "1000 万")          # 合成的资金档标签：导出里一个都不许出现
CANARY = ["LEADERBOARDCANARY", "REPORTMDCANARY", "987654.32", "1000000", "100000", *LABELS, "万"]
DAYS = pd.bdate_range("2026-09-01", "2026-09-30")          # 09-01 是周二；周五 04、11、18、25，最后一天 30 是周三
_opened: list = []


def _hook(ev, args):
    if ev == "open" and args and isinstance(args[0], (str, bytes, os.PathLike)):
        p = os.fsdecode(args[0])
        if "/arena/" in p:
            _opened.append(p)


sys.addaudithook(_hook)


class _Ctx:
    """arena_doc 只用 ctx.paths.data_root、ctx.env、ctx.export_errors"""
    e = "2026-12-11"

    def __init__(self, data_root: Path):
        self.export_errors = []
        self.paths = type("P", (), {"data_root": data_root})()

    def env(self, status, source, *, as_of=None, data=None, reason=None, **kw):
        return {"status": status, "source": source, "as_of": as_of, "reason": reason, "data": data}


@pytest.fixture(autouse=True)
def clean():
    _opened.clear()
    yield


def tiers(**over) -> list[dict]:
    words = ["未检测到正向差异", "未检测到正向差异", "无法进行可靠确认性推断", "检测到正向差异"]
    tails = ["：区间不包含年化 1pp 以上的正效应", "：区间仍包含有经济意义的正效应（上沿 ≥ 年化 1pp）；点估计为负（没有登记负向检验，不做负向判定）",
             "：4 个相位共同的日子只有 512 个（覆盖完整性门槛 750）", "：θ = 年化 +1.23pp（简单日收益差），年化复利收益差 +1.10pp"]
    out = [{"id": f"C{j + 1}", "tier": LABELS[j], "aum": 10 ** (5 + j), "status": words[j], "conclusion": f"{words[j]}（{LABELS[j]}）{tails[j]}",
            "holm": {"reject": j == 3, "threshold": 0.05}} for j in range(4)]
    for j, kv in over.items():
        out[int(j[1:]) - 1] |= kv
    return out


def put_run(bdir: Path, style: str, *, k: float = 1.0, passed: bool = True, nav: bool = True, equity=None):
    d = bdir / build._ar_key(style)
    d.mkdir(parents=True)
    (d / "summary.json").write_text(json.dumps({"config": {"aum": 100000, "style": style}, "checks": {"passed": passed},
                                                "metrics": {"final_equity": 987654.32}}), encoding="utf-8")
    if nav:
        eq = equity if equity is not None else [100000 * k * (1 + 0.001 * i) for i in range(len(DAYS))]
        pd.DataFrame({"equity": eq, "drawdown": 0.0}, index=DAYS[:len(eq)]).to_parquet(d / "nav.parquet")


def put_batch(data_root: Path, batch: str, *, report: str | None = "report_20261020T100000", conf=None, meta=None, styles=build.AR_STYLES) -> Path:
    bdir = data_root / "v2/arena/matrix" / batch
    bdir.mkdir(parents=True)
    for j, s in enumerate(styles):
        put_run(bdir, s, k=1 + j / 10)
    if report:
        r = bdir / report
        r.mkdir()
        (r / "confirmatory.json").write_text(conf if isinstance(conf, str) else json.dumps({"tiers": conf or tiers(), "positioning": "x"}, ensure_ascii=False), encoding="utf-8")
        (r / "report_meta.json").write_text(json.dumps(meta or {"n_registered": 1272, "n_runs": 1270}), encoding="utf-8")
        (r / "leaderboard.json").write_text(json.dumps({"tiers": {"x": {"rows": [{"rank": 1, "style": "LEADERBOARDCANARY"}]}}}), encoding="utf-8")
        (r / "report.md").write_text("REPORTMDCANARY", encoding="utf-8")
    return bdir


def run(tmp_path) -> tuple[dict, _Ctx]:
    ctx = _Ctx(tmp_path)
    return build.arena_doc(ctx), ctx


# ---------------------------------------------------------------------------- 正常
def test_latest_batch_conclusions_trials_and_curves(tmp_path):
    put_batch(tmp_path, "20261001T090000", meta={"n_registered": 1, "n_runs": 1})
    put_batch(tmp_path, "20261020T090000")
    got, ctx = run(tmp_path)
    assert got["status"] == "ok" and ctx.export_errors == []
    d = got["data"]
    assert d["format"] == "ar-1" and d["trials"] == {"registered": 1272, "runs": 1270, "confirmatory": 4}
    assert [c["id"] for c in d["conclusions"]] == ["C1", "C2", "C3", "C4"]
    assert [c["tier"] for c in d["conclusions"]] == ["档位 A", "档位 B", "档位 C", "档位 D"]
    assert [c["status"] for c in d["conclusions"]] == ["未检测到正向差异", "未检测到正向差异", "无法进行可靠确认性推断", "检测到正向差异"]
    assert d["conclusions"][0]["text"] == "未检测到正向差异（档位 A）：区间不包含年化 1pp 以上的正效应" and d["conclusions"][0]["text_note"] is None
    assert d["conclusions"][3]["text"].startswith("检测到正向差异（档位 D）：θ = 年化 +1.23pp")
    assert d["fixed_note"] == "曲线最高的那条不代表更好，见结论" and d["correction_note"] == build.AR_CORRECTION
    assert [c["style"] for c in d["curves"]] == ["ENS", "DEF", "BAL", "AGG", "CON"]          # 固定顺序：最后一条（CON）涨得最多也排最后
    assert d["data_through"] == got["as_of"] == "2026-09-30"
    assert not {"rank", "leaderboard", "aum", "equity", "batch"} & set(json.dumps(d).replace('"', " ").split())


def test_curve_is_a_weekly_ratio_starting_at_one(tmp_path):
    put_batch(tmp_path, "20261020T090000")
    d = run(tmp_path)[0]["data"]
    for j, c in enumerate(d["curves"]):
        assert c["note"] is None
        assert [p[0] for p in c["points"]] == ["2026-09-01", "2026-09-04", "2026-09-11", "2026-09-18", "2026-09-25", "2026-09-30"]
        idx = [0, 3, 8, 13, 18, 21]
        assert [p[1] for p in c["points"]] == [round(1 + 0.001 * i, 4) for i in idx]          # 比值，与风格的规模 k 无关
        assert set(c) == {"style", "points", "note"}


def test_newest_batch_without_report_falls_back_to_older_with_report(tmp_path):
    put_batch(tmp_path, "20261001T090000", meta={"n_registered": 7, "n_runs": 6})
    put_batch(tmp_path, "20261020T090000", report=None)
    got = run(tmp_path)[0]
    assert got["status"] == "ok" and got["data"]["trials"]["registered"] == 7


def test_broken_newest_report_fails_whole_file_without_substitution(tmp_path):
    put_batch(tmp_path, "20261001T090000")
    put_batch(tmp_path, "20261020T090000", conf="{not json")
    got, ctx = run(tmp_path)
    assert got["status"] == "failed" and got["data"] is None and ctx.export_errors == ["擂台 ValueError"]


def test_latest_report_in_batch_is_used(tmp_path):
    b = put_batch(tmp_path, "20261020T090000", meta={"n_registered": 1, "n_runs": 1})
    r = b / "report_20261021T090000-2"
    r.mkdir()
    (r / "confirmatory.json").write_text(json.dumps({"tiers": tiers()}, ensure_ascii=False), encoding="utf-8")
    (r / "report_meta.json").write_text(json.dumps({"n_registered": 9, "n_runs": 8}), encoding="utf-8")
    assert run(tmp_path)[0]["data"]["trials"] == {"registered": 9, "runs": 8, "confirmatory": 4}


# ---------------------------------------------------------------------------- 结论原文的资金档和金额
def test_amount_left_after_tier_replacement_withholds_text(tmp_path):
    put_batch(tmp_path, "20261020T090000", conf=tiers(C2={"conclusion": "未检测到正向差异（50 万）：另一档 200 万也一样"},
                                                       C3={"conclusion": "无法进行可靠确认性推断：本金不足", "tier": ""}))
    c = run(tmp_path)[0]["data"]["conclusions"]
    assert c[1]["text"] is None and c[1]["text_note"] == build.AR_TEXT_WITHHELD and c[1]["status"] == "未检测到正向差异"
    assert c[2]["text"] is None and c[2]["text_note"] == build.AR_TEXT_WITHHELD


def test_unknown_status_word_is_not_passed_through(tmp_path):
    put_batch(tmp_path, "20261020T090000", conf=tiers(C1={"status": "第一名：ENS 最强"}, C2={"status": "检测到正向差异（执行稳健性未完成）"},
                                                       C3={"status": "检测到正向差异（执行稳健性未完成）！"}, C4={"conclusion": None}))
    c = run(tmp_path)[0]["data"]["conclusions"]
    assert c[0]["status"] == "状态未解析" and c[3]["text"] is None and c[3]["text_note"] == build.AR_NO_TEXT
    assert c[1]["status"] == build.AR_PENDING == "检测到正向差异（暂不作最终结论）" and c[2]["status"] == "状态未解析"


def test_wrong_ids_or_count_fail(tmp_path):
    put_batch(tmp_path, "20261020T090000", conf=tiers()[:3])
    assert run(tmp_path)[0]["status"] == "failed"


# ---------------------------------------------------------------------------- 单条曲线不画
def test_missing_failed_or_bad_runs_leave_points_null(tmp_path):
    b = put_batch(tmp_path, "20261020T090000", styles=("ENS", "BAL", "CON"))
    put_run(b, "DEF", passed=False)
    put_run(b, "AGG", equity=[0.0, 1.0, 2.0])
    got, ctx = run(tmp_path)
    cv = {c["style"]: c for c in got["data"]["curves"]}
    assert cv["DEF"]["points"] is None and cv["DEF"]["note"] == build.AR_CHECKS_FAILED
    assert cv["AGG"]["points"] is None and cv["AGG"]["note"] == build.AR_BAD_NAV
    assert cv["ENS"]["points"] and cv["CON"]["points"]
    (b / build._ar_key("ENS") / "summary.json").unlink()
    cv = {c["style"]: c for c in run(tmp_path)[0]["data"]["curves"]}
    assert cv["ENS"]["points"] is None and cv["ENS"]["note"] == build.AR_NO_RUN


def test_no_arena_dir_is_missing(tmp_path):
    got = run(tmp_path)[0]
    assert got["status"] == "missing" and got["data"] is None


# ---------------------------------------------------------------------------- 隐私、不打开的文件
def test_no_amount_or_tier_label_and_privacy_gate_passes(tmp_path):
    put_batch(tmp_path, "20261020T090000")
    _opened.clear()                                         # 只看导出读了什么，不看造产物时写了什么
    got = run(tmp_path)[0]
    s = json.dumps(got, ensure_ascii=False)
    for c in CANARY:
        assert c not in s, c
    assert find_violation(got) is None
    assert not [p for p in _opened if p.endswith(("leaderboard.json", "report.md"))]
    assert any(p.endswith("confirmatory.json") for p in _opened)


def test_end_to_end_export_is_stale_amber_and_amount_free(tmp_path):
    world = make_world(tmp_path)
    put_batch(world.data_root, "20261020T090000")
    res = export(world)
    assert res["blocked"] == []
    a = doc(world, "judge/arena.json")
    assert a["status"] == "stale" and a["as_of"] == "2026-09-30" and any("陈旧" in x for x in a["labels"])
    assert a["data"]["format"] == "ar-1"
    for name, b in all_bytes(world.out_root).items():
        if "arena" in name:
            for c in CANARY:
                assert c.encode() not in b, (name, c)


def test_export_package_does_not_import_the_arena_package():
    import ast
    mods = set()
    for p in Path(build.__file__).parent.glob("*.py"):
        for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if isinstance(n, ast.ImportFrom) and n.module:
                mods.add(n.module)
            elif isinstance(n, ast.Import):
                mods |= {a.name for a in n.names}
    assert mods and not [m for m in mods if m.startswith("quantmind.v2.arena")]


def test_judge_p3_7_curve_ratio_outside_contract_range_withholds_only_that_curve(tmp_path):
    """Judge P3-7：单条曲线出现 <=0 或 >=1000 的净值比值时，只扣留该条曲线，不拖垮整份 arena.json。"""
    import pandas as pd
    bdir = put_batch(tmp_path, "20261020T090000")
    for style, bad_val in (("DEF", 0.0), ("AGG", 200000000.0)):
        pnav = bdir / build._ar_key(style) / "nav.parquet"
        df = pd.read_parquet(pnav)
        df.iloc[-1, df.columns.get_loc("equity")] = bad_val
        df.to_parquet(pnav)
    got, _ = run(tmp_path)
    assert got["status"] == "ok"
    by = {c["style"]: c for c in got["data"]["curves"]}
    assert by["DEF"]["points"] is None and by["DEF"]["note"] == build.AR_BAD_NAV
    assert by["AGG"]["points"] is None and by["AGG"]["note"] == build.AR_BAD_NAV
    assert by["ENS"]["points"] is not None and all(0 < pt[1] < 1000 for pt in by["ENS"]["points"])
