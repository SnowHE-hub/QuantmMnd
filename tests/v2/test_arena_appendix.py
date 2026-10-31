"""U3 稳健性与描述性附录（quantmind/v2/arena/appendix.py、inference 的 HAC、styles.REV5），离线：
1. HAC：滞后 0 = 普通标准误；滞后 1 与手算的 Bartlett 长期方差相同；平衡面板的 Driscoll–Kraay = 对逐日均值做 Newey–West；
   不平衡面板与按定义直接算的相同；正自相关让标准误变大；hac_test 的 θ、正态单侧 p、区间；NW 自动滞后；
2. 集中度：手算的前 5 占总增益 / 占正增益（可以 > 1）、总增益 ≤ 0 时为 None 并改报最大亏损的占比、并列确定；
3. 朴素基线：reversal 与按定义算的一致（只用 d 与 d − 5）；REV5 选中近 5 日跌得最多的；
4. 端到端：合成行情上按登记 key 存一档 K 块（ENS），run 重跑 ENS（与矩阵逐日一致）并另跑 REV5，逐股盈亏之和 = 期末权益 −
   初始资金；analyze 的 K 块 θ 与 kblock.panel 相同，差中差 = 两个 d_t 相减；集中度与账本一致；附录写进新目录、
   矩阵里原有的文件一个字节都不变；再跑一次 run 什么都不做。
"""
from __future__ import annotations

import hashlib
import json
import math
from statistics import NormalDist

import numpy as np
import pandas as pd
import pytest
from test_arena_engine import DAYS, _px

from quantmind.line_a.sim_account import Market
from quantmind.v2.arena import appendix, store
from quantmind.v2.arena.data import ArenaData
from quantmind.v2.arena.engine import run_config
from quantmind.v2.arena.inference import ANN, driscoll_kraay, hac_se, hac_test, nw_lag
from quantmind.v2.arena.kblock import _navf, k_keys, panel
from quantmind.v2.arena.matrix import CONFIRMATORY
from quantmind.v2.arena.metrics import run_metrics
from quantmind.v2.arena.styles import STYLES, StyleContext


# ------------------------------------------------------------------ 1. HAC
def test_hac_lag0_and_lag1_by_hand():
    x = np.array([0.01, -0.02, 0.03, 0.0, 0.015, -0.005])
    u = x - x.mean()
    n = len(x)
    assert hac_se(x, 0) == pytest.approx(math.sqrt((u @ u) / n / n))
    g0, g1 = (u @ u) / n, (u[1:] @ u[:-1]) / n
    assert hac_se(x, 1) == pytest.approx(math.sqrt((g0 + 2 * 0.5 * g1) / n))
    g2 = (u[2:] @ u[:-2]) / n
    assert hac_se(x, 2) == pytest.approx(math.sqrt((g0 + 2 * (2 / 3) * g1 + 2 * (1 / 3) * g2) / n))


def test_driscoll_kraay_balanced_equals_nw_on_date_means():
    rng = np.random.default_rng(3)
    D = rng.normal(0.0002, 0.01, (300, 4)) + rng.normal(0, 0.01, (300, 1))     # 同一目标日的 4 个相位强相关
    for lags in (0, 5, 20):
        assert driscoll_kraay(D, lags) == pytest.approx(hac_se(D.mean(axis=1), lags))
    # 把相关的相位当独立观测（不按日聚类）会低估标准误
    naive = D.reshape(-1).std() / math.sqrt(D.size)
    assert driscoll_kraay(D, 0) > 1.5 * naive


def test_driscoll_kraay_unbalanced_by_definition():
    D = np.array([[0.01, 0.02], [np.nan, -0.01], [0.03, 0.0], [0.005, np.nan]])
    ok = ~np.isnan(D)
    N = ok.sum()
    mu = np.nansum(D) / N
    h = np.where(ok, D - mu, 0).sum(axis=1)
    n = len(h)
    g0, g1 = (h @ h) / n, (h[1:] @ h[:-1]) / n
    assert driscoll_kraay(D, 1) == pytest.approx(math.sqrt(n * (g0 + g1) / N ** 2))


def test_positive_autocorrelation_widens_se():
    rng = np.random.default_rng(5)
    e = rng.normal(0, 0.01, 3000)
    x = np.empty_like(e)
    x[0] = e[0]
    for i in range(1, len(e)):
        x[i] = 0.5 * x[i - 1] + e[i]
    ratio = hac_se(x, 20) / hac_se(x, 0)
    assert 1.4 < ratio < math.sqrt(3) * 1.1                 # AR(1) ρ = 0.5 的长期方差 / 方差 = 3


def test_hac_test_fields_and_nw_lag():
    rng = np.random.default_rng(1)
    D = rng.normal(0.0004, 0.01, (500, 4))
    r = hac_test(D, 6)
    se = driscoll_kraay(D, 6) * ANN
    assert r["theta"] == pytest.approx(D.mean() * ANN) and r["se_ann"] == pytest.approx(se)
    assert r["p_one_sided_normal"] == pytest.approx(1 - NormalDist().cdf(r["theta"] / se))
    assert r["ci95"][0] == pytest.approx(r["theta"] - 1.96 * se, rel=1e-4)
    assert nw_lag(1123) == 6 and nw_lag(100) == 4


# ------------------------------------------------------------------ 2. 集中度
def test_concentration_by_hand():
    x = pd.Series({"a": 10.0, "b": 5.0, "c": -3.0, "d": 1.0, "e": 2.0, "f": 4.0, "g": 6.0})
    r = appendix.concentration(x, 5)
    assert r["top_sum"] == 27 and r["total"] == 25 and r["positive_total"] == 28
    assert r["top_share_of_total"] == pytest.approx(27 / 25) and r["top_share_of_positive"] == pytest.approx(27 / 28)
    assert [t["unit"] for t in r["top"]] == ["a", "g", "b", "f", "e"] and r["bottom_share_of_total_loss"] is None
    neg = appendix.concentration(pd.Series({"a": 1.0, "b": -4.0, "c": -2.0}), 5)
    assert neg["top_share_of_total"] is None and neg["top_share_of_positive"] == 1.0
    assert neg["bottom_share_of_total_loss"] == pytest.approx(6 / 5)
    zero = appendix.concentration(pd.Series({"a": 1.0, "b": -1.0}), 5)
    assert zero["top_share_of_total"] is None and zero["bottom_share_of_total_loss"] is None
    tie = appendix.concentration(pd.Series({"z": 1.0, "y": 1.0, "x": 1.0}), 2)
    assert [t["unit"] for t in tie["top"]] == ["x", "y"]          # 并列按名字
    assert appendix.concentration(pd.Series(dtype=float))["n"] == 0


# ------------------------------------------------------------------ 合成数据
NAMES = ["600001.SH", "600002.SH", "600003.SH", "600004.SH", "600005.SH", "000006.SZ"]
GRID = list(range(6, 38, 2))


def _data(seed=11):
    rng = np.random.default_rng(seed)
    rows = {t: {"close": list(np.round(10 * np.cumprod(1 + rng.normal(0, 0.04, len(DAYS))), 2))} for t in NAMES}
    sc = pd.DataFrame([{"as_of": DAYS[i], "ticker": t, "score": float(rng.normal())} for i in GRID for t in NAMES])
    return ArenaData(Market(_px(rows), DAYS[0], DAYS[-1]), {"ENS20": sc})


# ------------------------------------------------------------------ 3. 朴素基线
def test_reversal_feature_and_style():
    data = _data()
    adjc = data.market.adjc_ffill
    d = DAYS[12]
    r = data.reversal(d, 5)
    exp = -(adjc.loc[d] / adjc.loc[DAYS[7]] - 1)
    pd.testing.assert_series_equal(r, exp.rename(None), check_names=False)
    assert data.reversal(DAYS[4], 5).isna().all()                       # 不足 5 个交易日的历史 → NaN
    elig = pd.Index(sorted(NAMES))
    s = STYLES["REV5"].transform(StyleContext(d, data, pd.Series(dtype=float), 2, lambda: elig))
    assert list(s.sort_values(ascending=False).index[:2]) == list(exp.sort_values(ascending=False).index[:2])
    assert STYLES["REV5"].needs == () and "REV5" not in __import__("quantmind.v2.arena.matrix", fromlist=["x"]).MATRIX_STYLES


# ------------------------------------------------------------------ 4. 端到端
def _hash_tree(d):
    return {str(p.relative_to(d)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(d.rglob("*")) if p.is_file()}


@pytest.fixture()
def batch(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "OUT", tmp_path)
    b = store.new_batch()
    data = _data()
    c = CONFIRMATORY[0]
    for x in appendix.configs(c, "ENS"):
        out = run_config(x, data)
        store.save("matrix", b, out, run_metrics(out, None, None), {"code_commit": "testcommit"})
    return b, data, c


def test_end_to_end(batch):
    b, data, c = batch
    mdir = store._dir("matrix", b)
    before = _hash_tree(mdir)
    cfgs = [x for s in ("ENS", appendix.BASELINE) for x in appendix.configs(c, s)]
    res = appendix.run(b, data=data, cfgs=cfgs, log=lambda s: None)
    assert res["ran"] == 16 and res["bad"] == []
    rec = json.loads(next(store._dir("baseline", b).glob("run_*.json")).read_text(encoding="utf-8"))
    ens = [r for r in rec["runs"] if "_ENS_" in r["key"]]
    assert len(ens) == 8 and all(r["vs_matrix"]["same_dates"] and r["vs_matrix"]["max_abs_diff"] == 0 for r in ens)
    assert all(r["ledger_identity"]["passed"] for r in rec["runs"])
    assert appendix.run(b, data=data, cfgs=cfgs, log=lambda s: None) == {"ran": 0}      # 幂等

    A = appendix.analyze(b, n_boot=199, specs=[c])
    t = A["tiers"][0]
    P = panel([_navf(mdir / k / "nav.parquet") for k in k_keys(c)["X1"]],
              [_navf(mdir / k / "nav.parquet") for k in k_keys(c)["X0"]], float(c["aum"]))
    assert t["k_block"]["theta"] == pytest.approx(P["d"].mean() * ANN)
    assert t["k_block"]["hac"]["lag0"]["se_ann"] == pytest.approx(hac_se(P["d"], 0) * ANN)
    rk = appendix.k_keys(appendix.baseline_spec(c))
    assert all("_REV5_" in k for ks in rk.values() for k in ks)
    bdir = store._dir("baseline", b)
    Pr = panel([_navf(bdir / k / "nav.parquet") for k in rk["X1"]], [_navf(bdir / k / "nav.parquet") for k in rk["X0"]],
               float(c["aum"]))
    common = P["common"].intersection(Pr["common"])
    did = (P["D"].reindex(common) - Pr["D"].reindex(common)).mean(axis=1)
    base = t["baseline"]
    assert base["did"]["boot"]["theta"] == pytest.approx(did.mean() * ANN)
    assert base["rev5_x1_minus_x0"]["boot"]["theta"] == pytest.approx(Pr["d"].mean() * ANN)
    assert set(base["ens_minus_rev5"]) == {"X0", "X1"} and set(base["levels"]) == {"ENS_X0", "ENS_X1", "REV5_X0", "REV5_X1"}

    # 集中度：账户总增益 = 期末权益 − 初始资金；逐日增量 = d_t
    row = t["concentration"]["ENS_X1"]["by_phase"][0]
    nav = _navf(mdir / row["key"] / "nav.parquet")
    gain = float(nav["equity"].iloc[-1]) - float(c["aum"])
    assert row["stock"]["total"] == pytest.approx(gain, abs=1e-4) and row["day"]["total"] == pytest.approx(gain, abs=1e-4)
    assert t["concentration"]["increment_x1_minus_x0"]["ENS"]["day"]["total"] == pytest.approx(P["d"].sum())
    assert len(t["concentration"]["ENS_X0"]["by_phase"]) == 4

    d = appendix.write(b, A)
    assert d.parent == mdir and d.name.startswith("appendix_u3_")
    assert json.loads((d / "appendix.json").read_text(encoding="utf-8"))["note"] == appendix.NOTE
    md = (d / "appendix.md").read_text(encoding="utf-8")
    assert "不改写" in md and "REV5" in md and "Driscoll–Kraay" in md
    d2 = appendix.write(b, A)
    assert d2 != d                                                     # 不覆盖
    after = {k: v for k, v in _hash_tree(mdir).items() if not k.startswith("appendix_u3_")}
    assert after == before                                             # 矩阵里原有的文件不变


def test_run_stops_when_rerun_differs_from_matrix(batch):
    b, _, c = batch
    other = _data(seed=99)                                             # 换了输入：ENS 重跑对不上矩阵
    cfgs = [x for s in ("ENS", appendix.BASELINE) for x in appendix.configs(c, s)]
    res = appendix.run(b, data=other, cfgs=cfgs, log=lambda s: None)
    assert len(res["bad"]) == 8 and res["ran"] == 8                    # 基线一次都没跑
    assert not list((store._dir("baseline", b) / appendix.EXTRACT).glob("*.parquet"))
    assert not (store._dir("baseline", b) / appendix.configs(c, appendix.BASELINE)[0].key).exists()


def test_fwd_root_covering(tmp_path):
    from quantmind.v2.arena.data import fwd_root_covering

    def mk(day, months):
        d = tmp_path / day / "main/data/gpu_v1/panel/base"
        d.mkdir(parents=True)
        for m in months:
            (d / f"{m}.parquet").write_bytes(b"")
        return tmp_path / day / "main"
    full = ["2026-08", "2026-09", "2026-10"]
    mk("20261020", full)                                               # 比 end 早：不用
    mk("20261028", ["2026-09", "2026-10"])                             # 缺月份：不用
    r29, r30 = mk("20261029", full), mk("20261030", full)
    s, e = pd.Timestamp("2026-09-15"), pd.Timestamp("2026-10-23")
    assert fwd_root_covering(s, e, prefer=tmp_path / "gone", base=tmp_path) == r29          # 日期 ≥ end 里最近的、月份齐全的
    assert fwd_root_covering(s, e, prefer=r30, base=tmp_path) == r30                         # 原目录还在就用原目录
    assert fwd_root_covering(pd.Timestamp("2026-01-15"), e, prefer=tmp_path / "gone", base=tmp_path) is None
