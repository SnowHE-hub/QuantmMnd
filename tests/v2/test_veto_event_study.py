"""V1 否决事件研究：离线数值测试（合成网格 / 价格，不读任何真实数据）."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quantmind.v2.veto_study import car as carmod
from quantmind.v2.veto_study.constants import load_constants
from quantmind.v2.veto_study.data import Market, ffill_rows
from quantmind.v2.veto_study.events import (
    Grid,
    ffill_state,
    onsets,
    state_audit,
    state_from_intervals,
    state_from_records,
    state_unlock,
)
from quantmind.v2.veto_study.returns import forward_returns, past_return

DAYS = pd.bdate_range("2020-01-01", "2021-12-31")
TICKERS = ["A", "B", "C"]


@pytest.fixture
def grid() -> Grid:
    return Grid(DAYS, TICKERS)


def test_state_from_records_window_and_single_onset(grid):
    av = DAYS[10]
    df = pd.DataFrame({"ts_code": ["A", "A"], "avail": [av, DAYS[12]]})
    s = state_from_records(grid, df, 7)          # 7 个自然日 = 5 个工作日
    col = grid.col["A"]
    assert s[10, col] and s[14, col] and not s[9, col]
    assert s[15, col] and s[16, col] and not s[17, col]   # 第二条把状态延到 12 + 5
    i, j = onsets(s)
    assert list(i) == [10] and list(j) == [col]


def test_state_from_intervals_merges_adjacent(grid):
    df = pd.DataFrame({"ts_code": ["B", "B"], "s": [DAYS[5], DAYS[21]], "e": [DAYS[20], DAYS[30]]})
    s = state_from_intervals(grid, df)
    i, _ = onsets(s)
    assert list(i) == [5]
    assert s[5:31, grid.col["B"]].all() and not s[31, grid.col["B"]]


def test_state_audit_latest_report_rules(grid):
    au = pd.DataFrame({"ts_code": ["A", "A", "C", "C"],
                       "avail": [DAYS[80], DAYS[340], DAYS[80], DAYS[340]],
                       "end": [pd.Timestamp("2019-12-31"), pd.Timestamp("2020-12-31")] * 2,
                       "end_date": ["20191231", "20201231"] * 2, "ann_date": ["x"] * 4,
                       "nonstd": [True, False, False, True]})
    s = state_audit(grid, au, 27)
    a, c = grid.col["A"], grid.col["C"]
    assert s[80, a] and s[339, a] and not s[340, a]        # 新年报（标准）替换旧非标
    assert not s[80, c] and s[340, c]                       # 新年报非标才命中
    i, j = onsets(s)
    assert sorted(zip(i, j, strict=True)) == [(80, a), (340, c)]


def test_state_audit_expires_after_fresh_months(grid):
    au = pd.DataFrame({"ts_code": ["A"], "avail": [DAYS[5]], "end": [pd.Timestamp("2018-12-31")], "end_date": ["20181231"],
                       "ann_date": ["x"], "nonstd": [True]})
    s = state_audit(grid, au, 27)
    last_fresh = grid.last_on_or_before([pd.Timestamp("2018-12-31") + pd.DateOffset(months=27)])[0]
    assert s[5, 0] and s[last_fresh, 0] and not s[last_fresh + 1, 0]


def test_state_unlock_window_and_versions(grid):
    fs = np.full((len(DAYS), 3), 1000.0)          # 万股
    fs[35, 0] = np.nan                            # 一天缺流通股 → 不可判
    sf = pd.DataFrame({"ts_code": ["A", "A"], "fdate": [DAYS[50], DAYS[50]], "share_type": ["x", "x"],
                       "avail": [DAYS[20], DAYS[40]], "float_share": [600e4, 100e4]})   # 60% → 10%
    s, known = state_unlock(grid, sf, fs, 20, 5.0)
    a = grid.col["A"]
    assert not s[29, a] and s[30, a] and s[49, a] and not s[50, a]
    assert not known[35, a]
    i, _ = onsets(ffill_state(s, known))
    assert list(i) == [30]                        # 不可判的一天沿用前一天，不产生第二个 onset
    sf2 = sf.copy()
    sf2.loc[1, "float_share"] = 10e4              # 第二版只有 1% → 从 avail 40 起不再命中
    s2, known2 = state_unlock(grid, sf2, fs, 20, 5.0)
    assert s2[39, a] and not s2[40, a]
    # 解禁日在网格之外（r1 的缺陷：searchsorted 夹到 n，把窗口错放到网格最后 20 天）
    sf3 = pd.DataFrame({"ts_code": ["B"], "fdate": [DAYS[-1] + pd.Timedelta(days=200)], "share_type": ["x"],
                        "avail": [DAYS[10]], "float_share": [600e4]})
    s3, _ = state_unlock(grid, sf3, fs, 20, 5.0)
    assert not s3[:, grid.col["B"]].any()
    # 网格之外的解禁日一律不进状态（网格末尾 n_td 天内的状态本来就不完整，调用方用 event_grid_days 把网格延到事件末尾之后）
    sf4 = sf3.assign(fdate=[DAYS[-1] + pd.Timedelta(days=1)])
    s4, _ = state_unlock(grid, sf4, fs, 20, 5.0)
    assert not s4[:, grid.col["B"]].any()
    sf5 = sf3.assign(fdate=[DAYS[-1]])                            # 网格末日本身：前 20 天命中
    s5, _ = state_unlock(grid, sf5, fs, 20, 5.0)
    assert s5[-21:-1, grid.col["B"]].all() and not s5[-1, grid.col["B"]] and not s5[-22, grid.col["B"]]


def _market(adj: np.ndarray, traded=None, has_delist=None, total_mv=None) -> Market:
    n, k = adj.shape
    traded = np.isfinite(adj) if traded is None else traded
    fin = np.isfinite(adj)
    last = np.where(fin.any(0), n - 1 - np.argmax(fin[::-1], 0), -1)
    return Market(days=DAYS[:n], tickers=[f"T{i}" for i in range(k)], adj=adj, adj_ff=ffill_rows(adj), close=adj, traded=traded,
                  total_mv=np.full((n, k), 1e5) if total_mv is None else total_mv, float_share=np.full((n, k), 1e3),
                  has_delist=np.zeros(k, dtype=bool) if has_delist is None else has_delist, last_trade_idx=last)


def test_forward_returns_delist_suspension_maturity():
    n = 30
    adj = np.tile(np.linspace(10, 20, n)[:, None], (1, 3))
    adj[15:, 0] = np.nan                           # T0 第 15 天起退市（最后价 = 第 14 天）
    adj[12:18, 1] = np.nan                         # T1 停牌 12..17，18 复牌
    m = _market(adj, has_delist=np.array([True, False, False]))
    r, fl = forward_returns(m, np.array([10, 10, 10]), np.array([0, 1, 2]), 5)
    assert np.isclose(r[0], adj[14, 0] / adj[10, 0] - 1) and fl["delisted"][0]
    assert np.isclose(r[1], adj[11, 1] / adj[10, 1] - 1) and fl["exit_ffilled"][1]      # 停牌：最后已知价
    assert np.isclose(r[2], adj[15, 2] / adj[10, 2] - 1)
    r2, _ = forward_returns(m, np.array([10, 10]), np.array([0, 1]), 5, suspension="nan")
    assert np.isfinite(r2[0]) and np.isnan(r2[1])                                         # 敏感性：停牌记缺失、退市照算
    r3, fl3 = forward_returns(m, np.array([28]), np.array([2]), 5)
    assert np.isnan(r3[0]) and not fl3["mature"][0]
    assert np.isclose(past_return(m, np.array([10]), np.array([2]), 5)[0], adj[10, 2] / adj[5, 2] - 1)


def test_cluster_bootstrap_and_holm():
    rng = np.random.default_rng(1)
    x = rng.normal(-0.05, 0.1, 400)
    cl = np.repeat(np.arange(40), 10)
    b = carmod.cluster_bootstrap(x, cl, 2000, 0)
    b2 = carmod.cluster_bootstrap(x, cl, 2000, 0)
    assert b == b2 and b["ci_lo"] <= b["mean"] <= b["ci_hi"] and b["p_boot"] < 0.01 and b["n_clusters"] == 40
    z = carmod.cluster_bootstrap(rng.normal(0, 0.1, 400), cl, 2000, 0)
    assert z["p_boot"] > 0.05
    adj = carmod.holm({"a": 0.01, "b": 0.04, "c": 0.03})
    assert np.isclose(adj["a"], 0.03) and np.isclose(adj["b"], 0.06) and np.isclose(adj["c"], 0.06)


def _synthetic_car(const: dict, n_strong=400, n_weak=20) -> pd.DataFrame:
    rng = np.random.default_rng(0)
    rows = []
    months = pd.period_range("2021-01", "2026-09", freq="M")

    def add(rule, n, mu, sd=0.12):
        for k in range(n):
            mo = months[k % len(months)]
            d0 = mo.to_timestamp() + pd.Timedelta(days=3)
            seg = "dev" if d0 <= pd.Timestamp(const["dev"][1]) else "holdout"
            r = {"rule": rule, "ts_code": f"S{k}", "d0": d0, "segment": seg, "event_month": str(mo), "limit_down_d0": False,
                 "already_vetoed_other": False, "reaction_ind": 0.0}
            for h in const["windows_td"]:
                v = rng.normal(mu, sd)
                r.update({f"car_match_{h}": v, f"car_ind_{h}": v, f"car_match_nan_{h}": v})
            rows.append(r)

    add("veto_holder_reduction", n_strong, -0.04)
    add("veto_unlock", n_strong, 0.0)
    add("veto_st", n_weak, -0.02)
    add("veto_delisting_risk", 40, -0.15)        # 事件少但效应大：先验判不了 + p_H < 0.05 → 不写"有用"
    for r in ("veto_audit_nonstd", "veto_investigation"):
        add(r, 40, 0.0)
    return pd.DataFrame(rows)


def test_verdict_tiers_and_notes():
    const = load_constants()
    # 自助 p 的最小值是 2/(B+1)，Holm ×24 之后要 < 0.05，B 至少要约 1000；这里用 5000
    const = dict(const, bootstrap={"n": 5000, "seed": 0, "cluster": "event_month"})
    v = carmod.verdict(_synthetic_car(const), const)
    assert v["rules"]["veto_holder_reduction"]["tier"].startswith("有用")
    assert v["rules"]["veto_holder_reduction"]["p_holm"] < 0.05
    assert v["rules"]["veto_st"]["tier"].startswith("判不了")
    assert any("N_min" in n for n in v["rules"]["veto_st"]["notes"])
    assert v["rules"]["veto_unlock"]["tier"].startswith(("无用", "判不了"))
    # 预登记 §7"不写规则有用"：先验判不了而显著的规则，档位是"判不了（事件数不够）；在这 N 个事件里 ±x%"
    dr = v["rules"]["veto_delisting_risk"]
    assert dr["p_holm"] < 0.05 and dr["tier"].startswith("判不了（事件数不够）；在这 40 个事件里 -")
    assert not any(x["tier"].startswith(("有用（仅限", "有害（仅限")) for x in v["rules"].values())
    assert v["power"]["z_sum"] > 3.9


def test_relabel_tier_strings_only():
    """对已有 verdict.json 的档位做措辞替换（relabel 子命令用），不碰数字。"""
    f = carmod.relabel_tier
    assert f("有用（仅限本样本，事件数不足）", 111, -0.1727, ["x"]) == "判不了（事件数不够）；在这 111 个事件里 -17.3%"
    assert f("有害（仅限本样本，事件数不足），不稳健（行业调整口径不一致）", 50, 0.05, []) == \
        "判不了（事件数不够）；在这 50 个事件里 +5.0%，不稳健（行业调整口径不一致）"
    opp = ["两段 20 日点估计符号相反（效应接近 0 时符号本身是噪声）"]
    assert f("无用", 2140, -0.0016, opp) == "无用（附录 A 澄清口径）；原文口径：判不了（两段不一致）"
    assert f("判不了", 185, 0.0044, opp) == "判不了（附录 A 澄清口径）；原文口径：判不了（两段不一致）"
    assert f("判不了（两段不一致）", 10, -0.2, opp) == "判不了（两段不一致）"
    assert f("有用", 1520, -0.0219, ["有经济意义（|m| ≥ 1%）"]) == "有用"
    assert f("无用", 100, 0.0, []) == "无用"


def test_compute_car_matching_nearest():
    const = load_constants()
    n, k = 120, 8
    rng = np.random.default_rng(3)
    adj = np.cumprod(1 + rng.normal(0, 0.01, (n, k)), axis=0) * 10
    mv = np.tile(np.array([1e5, 1.1e5, 1.2e5, 5e5, 6e5, 7e5, 8e5, 9e5])[None, :], (n, 1))
    m = _market(adj, total_mv=mv)
    tick = m.tickers
    g = DAYS[70]
    sc = pd.DataFrame({"in_pool": True, "industry_sw_l1": "医药", "veto": [True] + [False] * 7, "veto_rules": ["veto_st"] + [""] * 7,
                       "composite_eqw": 50.0, "n_pillars": 4}, index=pd.Index(tick, name="ticker"))
    scores = {g: sc}
    sample = pd.DataFrame([{"rule": "veto_st", "ts_code": tick[0], "d0": DAYS[72], "g": g, "i": 72, "j": 0, "industry_sw_l1": "医药",
                            "already_vetoed_other": False, "multi_rule": False, "limit_down_d0": False, "n_records": 1, "evidence": "e",
                            "segment": "dev"}])
    c2 = dict(const, match=dict(const["match"], k=2, min_controls=2, min_industry_candidates=3))
    car = carmod.compute_car(sample, m, scores, c2, log=lambda *_: None)
    assert len(car) == 1
    row = car.iloc[0]
    ctrl = set(row["controls"].split(";"))
    assert row["n_match"] == 2 and ctrl <= {"T1", "T2"} or ctrl <= {"T1", "T2", "T3"}
    r20, _ = forward_returns(m, np.array([72]), np.array([0]), 20)
    assert np.isclose(row["r_20"], r20[0])
    cj = [tick.index(t) for t in row["controls"].split(";")]
    rc, _ = forward_returns(m, np.full(len(cj), 72), np.array(cj), 20)
    assert np.isclose(row["car_match_20"], r20[0] - rc.mean())
    assert row["ind_scope"] == "industry" and row["n_ind_members"] == 7
