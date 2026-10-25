"""登记的赛马矩阵（quantmind/v2/arena/matrix.py）与预登记卡 docs/work/tasks/V2-G2.md 互相核对：
规模（各块次数）、key 唯一且可解析、确认性比较每档恰好 1 个且它的组合都在 K 块里、资金档的 N 与板块权限、
退出 / 风格的参数与卡里写的一致；run_arena 的全矩阵入口在预登记没提交时拒绝运行。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

from quantmind.v2.arena.exits import (
    EXITS,
    AtrTrail,
    Giveback,
    HardStop,
    SignalDecay,
    TakeProfit,
    TimeStop,
)
from quantmind.v2.arena.matrix import (
    CONFIRMATORY,
    MATRIX_EXITS,
    MATRIX_STYLES,
    TIERS,
    ArenaConfig,
    config_of,
    parse_key,
    registered,
    summary,
)
from quantmind.v2.arena.styles import AGG_UNIVERSE, AGG_W, BAL_SHARE, CON_Q, DEF_KEEP, STYLES

REPO = Path(__file__).resolve().parents[2]
CARD = REPO / "docs/work/tasks/V2-G2.md"


def test_matrix_size_and_blocks():
    s = summary()
    assert s["n_configs"] == 1272
    assert s["blocks"] == {"A": 640, "B": 520, "C": 80, "K": 32}
    rows = registered()
    assert len({r["key"] for r in rows}) == len(rows)
    assert all(len(r["blocks"]) == 1 for r in rows)                    # 块之间不重叠
    assert {r["window"] for r in rows if r["blocks"] == ["K"]} == {"LE"}
    assert {r["window"] for r in rows if r["blocks"] != ["K"]} == {"L"}


def test_keys_roundtrip_and_reject_bad():
    for r in registered():
        c = parse_key(r["key"])
        assert c is not None and c == config_of(r)
    for bad in ["..", "L_ENS_X0_n10", "L_FOO_X0_n10_s4_p0_100000_all", "L_ENS_X0_n10_s4_p0_100000_mars",
                "Q_ENS_X0_n10_s4_p0_100000_all", "L_ENS_X0_n010_s4_p0_100000_all"]:
        assert parse_key(bad) is None
    k = ArenaConfig("W6", "ENS", "X0", 100000, 10, 4, 0, "main_only").key
    assert parse_key(k) is not None                                    # 板块名里有下划线也能解析


def test_tiers_and_permissions():
    assert set(TIERS) == {100_000, 500_000, 1_000_000, 10_000_000}
    for aum, t in TIERS.items():
        assert set(t["ns"]) >= {5, 10, 20, 30} and t["primary_n"] in t["ns"]
        assert t["boards"] == ("main+chinext" if aum <= 500_000 else "all")
    assert 100 in TIERS[10_000_000]["ns"] and all(100 not in TIERS[a]["ns"] for a in (100_000, 500_000, 1_000_000))
    for r in registered():
        assert r["boards"] == TIERS[r["aum"]]["boards"]


def test_one_confirmatory_per_tier_and_its_runs_exist():
    assert len(CONFIRMATORY) == len(TIERS) and {c["aum"] for c in CONFIRMATORY} == set(TIERS)
    keys = {r["key"]: r for r in registered()}
    for c in CONFIRMATORY:
        assert (c["treatment"], c["control"], c["style"], c["window"]) == ("X1", "X0", "ENS", "LE")
        for arm in (c["treatment"], c["control"]):
            for p in c["phases"]:
                k = ArenaConfig(c["window"], c["style"], arm, c["aum"], c["n"], c["step"], p, c["boards"]).key
                assert keys[k]["blocks"] == ["K"]


def test_prereg_card_matches_code():
    if not CARD.exists():
        pytest.skip("prereg card missing")
    t = CARD.read_text(encoding="utf-8")
    s = summary()
    assert f"{s['n_configs']:,}" in t
    for b, n in s["blocks"].items():
        assert re.search(rf"\| {b} [^|]*\|[^|]*\| {n:,} \|", t), b
    for c in CONFIRMATORY:
        assert f"| {c['id']} | {c['tier']} |" in t
    assert all(f"| {x} |" in t for x in MATRIX_EXITS) and all(f"| {s_} |" in t for s_ in MATRIX_STYLES)
    # 参数：卡里写的数字与代码一致
    x1 = EXITS["X1"].rules[0]
    assert isinstance(x1, AtrTrail) and (x1.k, x1.window) == (3.0, 14) and EXITS["X1"].cooldown_td == 10
    assert "3 × ATR14" in t
    assert isinstance(EXITS["X2"].rules[0], HardStop) and EXITS["X2"].rules[0].loss == 0.12 and "−12%" in t
    g = EXITS["X3"].rules[0]
    assert isinstance(g, Giveback) and (g.activate, g.drop) == (0.15, 0.10) and EXITS["X3"].cooldown_td == 5
    tp = EXITS["X4"].rules[0]
    assert isinstance(tp, TakeProfit) and [lv[0] for lv in tp.levels] == [0.20, 0.40]
    ts = EXITS["X5"].rules[0]
    assert isinstance(ts, TimeStop) and (ts.days, ts.min_ret) == (40, 0.0)
    sd = EXITS["X6"].rules[0]
    assert isinstance(sd, SignalDecay) and sd.rank_mult == 3.0 and "前 3N" in t
    assert EXITS["X7"].refill and not any(EXITS[x].refill for x in MATRIX_EXITS if x != "X7")
    assert (DEF_KEEP, BAL_SHARE, AGG_W, AGG_UNIVERSE, CON_Q) == (0.5, 0.2, 0.5, 3000, 0.7)
    assert "前 50%" in t and "⌊0.2 N⌋" in t and "前 3000" in t and "前 30%" in t
    assert STYLES["CON"].needs == ("ENS20", "ENS63", "RIDGE20")


def test_matrix_runner_refuses_without_committed_prereg(monkeypatch):
    sys.path.insert(0, str(REPO / "scripts/v2"))
    import run_arena
    monkeypatch.setattr(run_arena, "prereg_commit", lambda: None)
    monkeypatch.setattr(run_arena, "_setup", lambda *a, **k: pytest.fail("must not load data"))
    assert run_arena.matrix(1, {"A"}, None) == 2
    assert run_arena.matrix(1, {"A"}, None, (2, 2)) == 2
    # 预登记已提交、但代码有未提交的改动：同样拒绝（run_info.json 必须记干净的提交号，Judge P3.1 S7）
    monkeypatch.setattr(run_arena, "prereg_commit", lambda: "0" * 40)
    monkeypatch.setattr(run_arena, "_commit", lambda: "abc1234-dirty")
    assert run_arena.matrix(1, {"A"}, None) == 2
    assert "quantmind/v2/arena" in run_arena.CODE_PATHS and "quantmind/line_a/sim_account.py" in run_arena.CODE_PATHS
    assert len(run_arena.smoke_configs()) == 15
    assert {c.window for c in run_arena.smoke_configs()} == {"W3"}             # 冒烟不碰矩阵窗口


def test_matrix_shards_partition_the_registered_configs():
    sys.path.insert(0, str(REPO / "scripts/v2"))
    import run_arena
    blocks = {"A", "B", "C", "K"}
    allk = [r["key"] for r in registered()]
    for n in (1, 2, 3):
        parts = [[r["key"] for r in run_arena.shard_rows(blocks, (k, n))] for k in range(1, n + 1)]
        assert sorted(sum(parts, [])) == sorted(allk)                          # 不重不漏
        assert max(map(len, parts)) - min(map(len, parts)) <= 1
    assert {r["blocks"][0] for r in run_arena.shard_rows({"K"}, (1, 2))} == {"K"}
