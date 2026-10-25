"""A3 四维评分：方向、截面百分位、缺失重新归一、覆盖率门槛、驱动子项、否决单独输出、合成占位（合成数据，离线）；
已构建的真实评分文件做契约检查（没有就跳过）。"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from quantmind.v2.pillars.common import load_cfg
from quantmind.v2.pillars.features import META_COLS, SPECS, VETO_COLS, feature_columns
from quantmind.v2.pillars.score import COMPOSITE_LABEL, score_frame, scored_specs, subscores
from quantmind.v2.pillars.spec import PILLARS

CFG = load_cfg()


def _feat(n_pool=90, n_extra=10, seed=0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    idx = [f"{i:06d}.SZ" for i in range(n_pool + n_extra)]
    f = pd.DataFrame(index=pd.Index(idx, name="ticker"))
    f["as_of"] = "2024-06-28"
    f["in_pool"] = [True] * n_pool + [False] * n_extra
    f["industry_sw_l1"] = rng.choice(["银行", "电子", "医药生物"], size=len(idx))
    f["industry_tushare"] = None
    for s in SPECS:
        f[s.name] = rng.normal(size=len(idx)) if s.name not in ("f_report_end", "f_preann_source") else "x"
    for c in VETO_COLS:
        f[c] = ""
    f.loc[idx[0], "veto_investigation"] = "cninfo:ann:1;cninfo:ann:2"
    f.loc[idx[1], "veto_st"] = "tushare:namechange:000001.SZ:20240101"
    f.loc[idx[2], "veto_unlock"] = None
    return f[META_COLS + feature_columns() + VETO_COLS]


def test_scores_in_range_and_columns():
    sc, veto = score_frame(_feat(), CFG)
    for p in PILLARS:
        s = sc[f"score_{p}"].dropna()
        assert len(s) > 80 and s.between(0, 100).all()
        assert {f"coverage_{p}", f"n_{p}", f"drivers_{p}"} <= set(sc.columns)
    assert (sc["composite_label"] == COMPOSITE_LABEL).all() and "占位" in COMPOSITE_LABEL


def test_direction_and_monotonicity():
    f = _feat()
    a, b = f.index[10], f.index[11]
    for s in scored_specs("price"):
        f.loc[a, s.name] = 1e3 * s.direction          # a 在每个子项上都最强
        f.loc[b, s.name] = -1e3 * s.direction         # b 都最弱
    sc, _ = score_frame(f, CFG)
    assert sc.loc[a, "score_price"] > 95 and sc.loc[b, "score_price"] < 5
    sub = subscores(f, CFG)
    neg = [s.name for s in scored_specs("price") if s.direction < 0][0]
    assert f.loc[a, neg] < f.loc[b, neg]
    assert sub.loc[a, neg] > 0.95 and sub.loc[b, neg] < 0.05      # 方向 −1：值最低 → 子项分最高


def test_extra_tickers_do_not_change_pool_scores():
    f = _feat()
    sc_all, _ = score_frame(f, CFG)
    sc_pool, _ = score_frame(f[f["in_pool"]], CFG)
    cols = [f"score_{p}" for p in PILLARS] + ["composite_eqw"]
    pd.testing.assert_frame_equal(sc_all.loc[sc_pool.index, cols], sc_pool[cols])
    assert sc_all.loc[~f["in_pool"], "score_price"].notna().all()     # 额外股票也有分（相对研究池）


def test_missing_renormalized_and_coverage_threshold():
    f = _feat()
    t = f.index[20]
    names = [s.name for s in scored_specs("fundamental")]
    keep = names[: int(np.ceil(len(names) * 0.6))]
    f.loc[t, [n for n in names if n not in keep]] = np.nan
    sc, _ = score_frame(f, CFG)
    sub = subscores(f, CFG)
    assert sc.loc[t, "score_fundamental"] == pytest.approx(sub.loc[t, keep].mean() * 100)   # 缺失不当 50 分
    assert sc.loc[t, "coverage_fundamental"] == pytest.approx(len(keep) / len(names))
    f.loc[t, keep[1:]] = np.nan                                      # 只剩 1 项：低于 min_coverage
    sc2, _ = score_frame(f, CFG)
    assert np.isnan(sc2.loc[t, "score_fundamental"]) and sc2.loc[t, "drivers_fundamental"] is None


def test_drivers_explain_score():
    f = _feat()
    sc, _ = score_frame(f, CFG)
    sub = subscores(f, CFG)
    for p in PILLARS:
        names = [s.name for s in scored_specs(p)]
        for t in f.index[:5]:
            drv = json.loads(sc.loc[t, f"drivers_{p}"])
            assert 1 <= len(drv) <= CFG["score"]["top_drivers"]
            assert all(d["feature"] in names for d in drv)
            c = [abs(d["contribution"]) for d in drv]
            assert c == sorted(c, reverse=True)
            s = sub.loc[t, names].dropna()
            contrib_all = (s - 0.5) / len(s) * 100
            assert contrib_all.sum() == pytest.approx(sc.loc[t, f"score_{p}"] - 50, abs=1e-6)   # 分数 − 50 = 子项贡献之和
            # 百分位是离散的，贡献可能并列：比较绝对值，而不是比较名字的顺序
            top = contrib_all.abs().sort_values(ascending=False).round(2).iloc[: len(drv)].tolist()
            assert c == pytest.approx(top, abs=0.011)
            for d in drv:
                assert d["contribution"] == pytest.approx(contrib_all[d["feature"]], abs=0.006)


def test_industry_scope_uses_only_industry_peers():
    f = _feat()
    name = [s.name for s in SPECS if s.scope == "industry" and s.direction != 0][0]
    sub1 = subscores(f, CFG)[name]
    g = f["industry_sw_l1"] == "电子"
    f.loc[~g, name] = f.loc[~g, name] * 100 + 7      # 改其他行业的值，不影响电子行业内的分位
    sub2 = subscores(f, CFG)[name]
    pd.testing.assert_series_equal(sub1[g], sub2[g])


def test_veto_separate_with_evidence_and_unknown():
    f = _feat()
    sc, veto = score_frame(f, CFG)
    t0, t1, t2 = f.index[:3]
    assert sc.loc[t0, "veto"] and sc.loc[t0, "veto_rules"] == "veto_investigation"
    assert sc.loc[t1, "veto"] and "veto_st" in sc.loc[t1, "veto_rules"]
    assert not sc.loc[t2, "veto"] and "veto_unlock" in sc.loc[t2, "veto_unknown"]
    assert set(veto["evidence_id"]) == {"cninfo:ann:1", "cninfo:ann:2", "tushare:namechange:000001.SZ:20240101"}
    # 否决不进平均：去掉否决列的内容，分数不变
    f2 = f.copy()
    for c in VETO_COLS:
        f2[c] = ""
    sc2, _ = score_frame(f2, CFG)
    pd.testing.assert_series_equal(sc["composite_eqw"], sc2["composite_eqw"])


def test_composite_needs_min_pillars():
    f = _feat()
    t = f.index[30]
    for p in PILLARS[:2]:
        f.loc[t, [s.name for s in scored_specs(p)]] = np.nan
    sc, _ = score_frame(f, CFG)
    assert np.isnan(sc.loc[t, "composite_eqw"])
    t2 = f.index[31]
    assert sc.loc[t2, "composite_eqw"] == pytest.approx(sc.loc[t2, [f"score_{p}" for p in PILLARS]].mean())


def test_deterministic():
    a, va = score_frame(_feat(seed=3), CFG)
    b, vb = score_frame(_feat(seed=3), CFG)
    pd.testing.assert_frame_equal(a, b)
    pd.testing.assert_frame_equal(va, vb)


def test_built_scores_contract():
    from quantmind.v2.pillars.score import scores_dir
    fs = sorted(p for p in scores_dir().glob("2*.parquet") if not p.name.endswith(".veto.parquet")) if scores_dir().exists() else []
    if not fs:
        pytest.skip("no built scores")
    sc = pd.read_parquet(fs[-1])
    pool = sc[sc["in_pool"]]
    for p in PILLARS:
        s = pool[f"score_{p}"].dropna()
        assert len(s) > 0.5 * len(pool) and s.between(0, 100).all()
        assert abs(s.median() - 50) < 15                            # 截面百分位的中位数应在 50 附近
    v = pd.read_parquet(fs[-1].with_name(fs[-1].name.replace(".parquet", ".veto.parquet")))
    assert set(v["ticker"]) == set(sc.index[sc["veto"]])
    assert v["evidence_id"].str.match(r"^(cninfo:ann:|tushare:)").all()
