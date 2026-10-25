"""赛马风格与按时点特征（quantmind/v2/arena/styles.py、data.py），离线；除最后一个真实数据测试外都是合成数据：
1. 时点正确：决策日 d 的 vol60 / beta120 / mom60 / ATR / 换手只用到 d 及之前（改动 d 之后的数据，结果不变）；
   财报只用可用日严格早于 d 的（d 当天公告的不算；挂在原公告日下的更正版到它真正公布的日子才可用，T-039 PIT 规则 v1a；
   真实数据上用 T-039 记录的 002657.SZ 追溯调整核对 lake 的前视被挡住）；行业按 d 的成分区间；
2. 每种风格的变换：稳健（ROE 过滤 + 低风险留一半 + ENS 排序）、均衡（行业上限）、激进（打分公式、选股池 3000）、
   共识（三个源都在前 30%；缺源当天不调仓并记录）；
3. 可插拔：注册一个新的打分源（模拟 Alpha 的四维评分）+ blend_style，不改引擎就能跑。
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from test_arena_engine import DAYS, _cfg, _px, _scores

from quantmind.line_a.sim_account import Market
from quantmind.v2.arena.data import ArenaData
from quantmind.v2.arena.engine import ArenaSimulator, sim_config
from quantmind.v2.arena.exits import EXITS
from quantmind.v2.arena.matrix import ArenaConfig
from quantmind.v2.arena.styles import (
    STYLES,
    StyleContext,
    _aggressive,
    _balanced,
    _consensus,
    _defensive,
    blend_style,
    industry_cap,
)

LONG = pd.bdate_range("2025-11-03", periods=160)
NAMES = [f"6000{k:02d}.SH" for k in range(6)]


def _long_px(seed=0, bump_after=None):
    rng = np.random.default_rng(seed)
    rows = []
    for j, t in enumerate(NAMES):
        r = rng.normal(0, 0.01 * (1 + j), len(LONG))
        c = np.round(10 * np.cumprod(1 + r), 2)
        if bump_after is not None:
            c[bump_after + 1:] = np.round(c[bump_after + 1:] * 1.7, 2)        # 改动 d 之后的价格
        for i, d in enumerate(LONG):
            rows.append({"ts_code": t, "trade_date": d, "open": c[i], "high": c[i] * 1.02, "low": c[i] * 0.98,
                         "close": c[i], "pre_close": c[i - 1] if i else c[i], "vol": 1e5, "amount": c[i] * 1e4,
                         "adj_factor": 1.0})
    return pd.DataFrame(rows)


def _data(px, ens: pd.Series | None = None, **kw):
    """ENS20 只在 LONG[130] 有分数；缺省 NAMES[k] = k。"""
    ens = ens if ens is not None else pd.Series({t: float(k) for k, t in enumerate(NAMES)})
    sc = pd.DataFrame({"as_of": LONG[130], "ticker": ens.index, "score": ens.to_numpy()})
    return ArenaData(Market(px, LONG[0], LONG[-1]), {"ENS20": sc}, **kw)


def test_price_features_use_only_data_up_to_d():
    i = 130
    a, b = _data(_long_px()), _data(_long_px(bump_after=i))
    ra, rb = a.risk(LONG[i]), b.risk(LONG[i])
    assert ra[["vol60", "beta120", "mom60"]].notna().all().all()
    pd.testing.assert_frame_equal(ra, rb)
    assert np.array_equal(a.atr(14)[: i + 1], b.atr(14)[: i + 1], equal_nan=True)
    assert not np.array_equal(a.atr(14)[i + 2:], b.atr(14)[i + 2:], equal_nan=True)       # 之后确实变了（检验本身有效）
    assert not a.risk(LONG[i + 5]).equals(b.risk(LONG[i + 5]))


def test_turnover_uses_only_data_up_to_d():
    i = 130
    t1 = pd.DataFrame(np.arange(len(LONG) * len(NAMES), dtype=float).reshape(len(LONG), -1), index=LONG, columns=NAMES)
    t2 = t1.copy()
    t2.iloc[i + 1:] *= 10
    a, b = _data(_long_px(), turnover=t1), _data(_long_px(), turnover=t2)
    pd.testing.assert_series_equal(a.turnover20(LONG[i]), b.turnover20(LONG[i]))
    assert a.turnover20(LONG[i])[NAMES[0]] == pytest.approx(t1[NAMES[0]].iloc[i - 19: i + 1].mean())


def test_fundamentals_strictly_before_announcement_day():
    f = pd.DataFrame([
        {"ts_code": NAMES[0], "ann_date": "20260420", "end_date": "20251231", "roe_yearly": 8.0},
        {"ts_code": NAMES[0], "ann_date": str(LONG[130].strftime("%Y%m%d")), "end_date": "20260331", "roe_yearly": -3.0},
        {"ts_code": NAMES[1], "ann_date": None, "end_date": "20260331", "roe_yearly": 50.0},
    ])
    data = _data(_long_px(), fundamentals=f)
    at_d = data.fundamentals(LONG[130])                 # 当天公告的一季报还不能用
    assert at_d.loc[NAMES[0], "roe_yearly"] == 8.0 and NAMES[1] not in at_d.index
    nxt = data.fundamentals(LONG[131])
    assert nxt.loc[NAMES[0], "roe_yearly"] == -3.0


def test_fundamentals_use_availability_date_not_ann_date():
    # 同一期两行：原始版（ann_date 当天可用）与更正版（挂在同一 ann_date 下，但到 avail_date 才公布）
    f = pd.DataFrame([
        {"ts_code": NAMES[0], "ann_date": "20260105", "end_date": "20250930", "avail_date": "20260105", "roe_yearly": 4.0},
        {"ts_code": NAMES[0], "ann_date": "20260105", "end_date": "20250930", "avail_date": "20260420", "roe_yearly": -2.0},
        {"ts_code": NAMES[1], "ann_date": "20260105", "end_date": "20250930", "avail_date": "20260420", "roe_yearly": 7.0},
        {"ts_code": NAMES[1], "ann_date": "20250801", "end_date": "20250630", "avail_date": "20250801", "roe_yearly": 1.0},
    ])
    data = _data(_long_px(), fundamentals=f)
    early = data.fundamentals(pd.Timestamp("2026-02-02"))
    assert early.loc[NAMES[0], "roe_yearly"] == 4.0                       # 更正版还没公布
    assert early.loc[NAMES[1], "end_date"] == pd.Timestamp("2025-06-30")  # 原始版已不在的期：到可用日之前回退到上一期
    late = data.fundamentals(pd.Timestamp("2026-04-21"))
    assert late.loc[NAMES[0], "roe_yearly"] == 4.0                        # 同一期按 (ann_date, 内容) 取第一行（T-039 规则 v1a）
    assert late.loc[NAMES[1], "roe_yearly"] == 7.0
    assert data.fundamentals(pd.Timestamp("2026-04-20")).loc[NAMES[1], "roe_yearly"] == 1.0   # 可用日当天还不算


PIT_DIR = Path("/home/lenovo/projects/quantmind/data/lake_pit")


@pytest.mark.timeout(300)
def test_pit_fundamentals_block_restated_values_on_real_data():
    """T-039 的例子：002657.SZ 在 2026-04-29 追溯调整了 2024 年报、2025 中报和三季报；lake 的 fina 是调整后的值（前视）。
    时点版在 2026-04-29 之前看不到调整后的 2025 三季报（原始版在 Tushare 已经没有了，回退到 2025 中报的原始值）。"""
    if not (PIT_DIR / "fina_indicator.parquet").exists():
        pytest.skip("data/lake_pit not available")
    from quantmind.v2.arena.data import LAKE, pit_fundamentals
    pit, info = pit_fundamentals()
    assert info["v1a_supplement_rows"] >= 0 and info["rows_available_after_ann_date"] > 0
    lake = pd.read_parquet(LAKE / "fina_indicator_full.parquet", columns=["ts_code", "ann_date", "end_date", "roe_yearly"])
    a, b = _data(_long_px(), fundamentals=pit), _data(_long_px(), fundamentals=lake)
    t = "002657.SZ"
    before = a.fundamentals(pd.Timestamp("2025-12-01")).loc[t]
    leak = b.fundamentals(pd.Timestamp("2025-12-01")).loc[t]
    assert leak["end_date"] == pd.Timestamp("2025-09-30")                 # lake：调整后的三季报挂在原公告日 2025-10-28 下
    assert before["end_date"] == pd.Timestamp("2025-06-30") and before["roe_yearly"] != leak["roe_yearly"]
    after = a.fundamentals(pd.Timestamp("2026-04-30")).loc[t]
    assert after["end_date"] == pd.Timestamp("2026-03-31")


def test_industry_by_membership_interval():
    ind = pd.DataFrame([
        {"ts_code": NAMES[0], "l1_name": "银行", "in_date": "20200101", "out_date": LONG[100].strftime("%Y%m%d")},
        {"ts_code": NAMES[0], "l1_name": "非银金融", "in_date": LONG[100].strftime("%Y%m%d"), "out_date": None},
    ])
    data = _data(_long_px(), industry=ind)
    assert data.industry(LONG[99])[NAMES[0]] == "银行"
    assert data.industry(LONG[100])[NAMES[0]] == "非银金融"


def _ctx(data, base, n=10, d=None):
    d = d or LONG[130]
    return StyleContext(d, data, base, n, lambda: pd.Index(sorted(base.index)))


def test_defensive_quality_filter_then_low_risk_then_ens():
    base = pd.Series({t: float(10 - k) for k, t in enumerate(NAMES)})          # ENS：NAMES[0] 最高
    f = pd.DataFrame([{"ts_code": t, "ann_date": "20250101", "end_date": "20241231", "roe_yearly": roe}
                      for t, roe in zip(NAMES, [5.0, -1.0, 3.0, 4.0, 2.0, 1.0], strict=True)])
    data = _data(_long_px(), base, fundamentals=f)
    risk = pd.DataFrame({"vol60": [0.05, 0.01, 0.02, 0.01, 0.03, 0.04], "beta120": [1.5, 0.5, 0.8, 0.6, 1.0, 1.2],
                         "mom60": 0.0}, index=NAMES)
    data.risk = lambda d: risk
    out = _defensive(_ctx(data, base))
    # NAMES[1] ROE < 0 被过滤；剩下 5 只里低风险的一半（≥ 中位数的百分位）= NAMES[3]、NAMES[2]、NAMES[4]
    assert set(out.index) == {NAMES[2], NAMES[3], NAMES[4]}
    assert list(out.sort_values(ascending=False).index) == [NAMES[2], NAMES[3], NAMES[4]]   # 按 ENS 排
    assert _defensive(_ctx(_data(_long_px(), base), base)) is None              # 没有财报数据 → 当天缺输入


def test_balanced_industry_cap():
    names = [f"6001{k:02d}.SH" for k in range(12)]
    base = pd.Series({t: float(100 - k) for k, t in enumerate(names)})
    ind = pd.DataFrame([{"ts_code": t, "l1_name": "电子" if k < 5 else f"行业{k}", "in_date": "20100101",
                         "out_date": None} for k, t in enumerate(names)])
    data = _data(_long_px(), base, industry=ind)
    out = _balanced(_ctx(data, base, n=10))
    assert industry_cap(10) == 2 and industry_cap(5) == 1 and industry_cap(100) == 20
    assert [t for t in out.index if t in names[:5]] == names[:2]                # 电子只留排名最高的 2 只
    assert set(names[5:]) <= set(out.index)


def test_aggressive_formula_and_universe():
    base = pd.Series({t: float(k) for k, t in enumerate(NAMES)})
    to = pd.DataFrame(1.0, index=LONG, columns=NAMES)
    for k, t in enumerate(NAMES):
        to[t] = float(len(NAMES) - k)
    data = _data(_long_px(), base, turnover=to)
    out = _aggressive(_ctx(data, base))
    mom = data.risk(LONG[130])["mom60"].reindex(NAMES)
    tov = data.turnover20(LONG[130]).reindex(NAMES)
    exp = 0.5 * base.rank(pct=True) + 0.5 * (mom.rank(pct=True) + tov.rank(pct=True)) / 2
    pd.testing.assert_series_equal(out.sort_index(), exp.sort_index(), check_names=False)
    assert sim_config(ArenaConfig("L", "AGG", "X0", 1_000_000, 30, 4, 0, "all")).universe_size == 3000
    assert sim_config(ArenaConfig("L", "ENS", "X0", 1_000_000, 30, 4, 0, "all")).universe_size == 1500


def test_consensus_requires_all_three_sources():
    names = [f"6002{k:02d}.SH" for k in range(10)]
    d = LONG[130]
    mk = lambda vals: pd.DataFrame({"as_of": d, "ticker": names, "score": vals})  # noqa: E731
    e20 = mk(np.arange(10, 0, -1.0))                     # names[0] 最高
    e63 = mk(np.r_[np.arange(10, 7, -1.0), np.zeros(7)])
    rid = mk(np.r_[[1.0, 10.0, 9.0], np.arange(7, 0, -1.0)])
    data = ArenaData(Market(_long_px(), LONG[0], LONG[-1]), {"ENS20": e20, "ENS63": e63, "RIDGE20": rid})
    out = _consensus(_ctx(data, e20.set_index("ticker")["score"]))
    assert set(out.index) == {names[1], names[2]}         # 三个源都在前 30%：只有 1、2（0 在 ridge 里垫底）
    data2 = ArenaData(Market(_long_px(), LONG[0], LONG[-1]), {"ENS20": e20, "ENS63": e63})
    assert _consensus(_ctx(data2, e20.set_index("ticker")["score"])) is None


def test_missing_style_inputs_skip_decision_and_are_recorded():
    px = _px({t: {"close": 10.0} for t in ["600001.SH", "600002.SH"]})
    sc = _scores(["600001.SH", "600002.SH"], day_idx=(0, 5))
    e63 = _scores(["600001.SH", "600002.SH"], day_idx=(5,))                   # 第 0 天没有 ENS63 / RIDGE20
    data = ArenaData(Market(px, DAYS[0], DAYS[-1]), {"ENS20": sc, "ENS63": e63, "RIDGE20": e63})
    sim = ArenaSimulator(data, _cfg(rebalance_step=1), style=STYLES["CON"], exit_policy=EXITS["X0"],
                         start=DAYS[0], end=DAYS[-1])
    r = sim.run()
    assert list(r["skipped"]["date"]) == [DAYS[0]] and r["skipped"]["reason"].iloc[0] == "style_inputs_missing"
    assert r["trade_log"]["decided"].min() == DAYS[5]


def test_pluggable_score_source_and_blend_style():
    names = ["600001.SH", "600002.SH", "600003.SH"]
    px = _px({t: {"close": 10.0} for t in names})
    ens = _scores(names)                                                         # ENS：600001 最高
    pil = pd.DataFrame({"as_of": DAYS[0], "ticker": names, "score": [0.0, 1.0, 5.0]})   # 模拟四维评分：600003 最高
    data = ArenaData(Market(px, DAYS[0], DAYS[-1]), {"ENS20": ens})
    data.add_scores("PILLAR_TEST", pil)
    spec = blend_style("PX_TEST", "四维 + ENS（测试）", {"PILLAR_TEST": 3.0, "ENS20": 1.0})
    sim = ArenaSimulator(data, _cfg(), style=spec, exit_policy=EXITS["X0"], start=DAYS[0], end=DAYS[-1])
    r = sim.run()
    assert r["trade_log"]["ticker"].iloc[0] == "600003.SH"
    assert "PX_TEST" not in STYLES                                               # 不注册也能跑；矩阵的风格清单不变
