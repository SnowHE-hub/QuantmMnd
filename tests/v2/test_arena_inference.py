"""K 块推断（quantmind/v2/arena/inference.py，V2-G2 登记后改动 5）：
1. 移动块自助与 research/gpu/metrics.moving_block_bootstrap 同一抽样（同种子逐位相同），分块不改变结果；
2. 中心化单侧 p 的公式与 Monte Carlo 误差；
3. 模拟数据上的实际拒绝率：零效应（独立）、零效应（AR(1) 自相关 + 异方差）接近名义水平，已知正效应高功效；
4. Holm 的 step-down 与"第一次不通过就停"；Romano–Wolf 只拒绝真有效应的那一维；Politis–White 块长随自相关变长；MDE 公式。
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quantmind.research.gpu.metrics import moving_block_bootstrap
from quantmind.v2.arena import inference as inf


def test_bootstrap_matches_reference_sampler_and_chunking():
    x = np.random.default_rng(1).normal(0, 0.01, 777)
    ref = moving_block_bootstrap(x, 20, 5000, 3)
    got = inf.boot_means(x, 20, 5000, 3)
    np.testing.assert_allclose(got, ref, rtol=0, atol=1e-15)
    idx = inf.block_indices(777, 20, 50, np.random.default_rng(0))
    assert idx.shape == (50, 777) and idx.min() >= 0 and idx.max() <= 776        # 不越界、不循环
    starts = idx[:, ::20]
    assert (starts <= 777 - 20).all()


def test_one_sided_p_formula():
    x = np.random.default_rng(2).normal(0.0004, 0.01, 600)
    r = inf.one_sided(x, 20, 2000, 0)
    bt = inf.boot_means(x, 20, 2000, 0) * 252
    th = x.mean() * 252
    assert r["theta"] == pytest.approx(th)
    assert r["p_one_sided"] == pytest.approx((1 + ((bt - th) >= th).sum()) / 2001)
    assert r["p_mc_se"] == pytest.approx(np.sqrt(r["p_one_sided"] * (1 - r["p_one_sided"]) / 2000))
    assert r["ci95"][0] < th < r["ci95"][1] and r["ci98.75"][0] <= r["ci95"][0]


def _ar_het(rng, n, mu=0.0):
    e = rng.normal(0, 1, n) * (0.005 + 0.01 * (np.sin(np.arange(n) / 40) ** 2))       # 异方差
    x = np.empty(n)
    x[0] = e[0]
    for t in range(1, n):
        x[t] = 0.5 * x[t - 1] + e[t]                                                    # AR(1)
    return x + mu


@pytest.mark.timeout(300)
def test_rejection_rates_on_simulated_data():
    rng = np.random.default_rng(11)
    reps, n, a = 200, 500, 0.05
    rate = lambda gen: np.mean([inf.one_sided(gen(), 20, 499, s)["p_one_sided"] <= a for s in range(reps)])  # noqa: E731
    null_iid = rate(lambda: rng.normal(0, 0.01, n))
    null_ar = rate(lambda: _ar_het(rng, n))
    alt = rate(lambda: rng.normal(0.002, 0.01, n))                                       # 年化约 50%，信噪比高
    assert 0.01 <= null_iid <= 0.10 and 0.01 <= null_ar <= 0.12, (null_iid, null_ar)
    assert alt >= 0.9


def test_holm_step_down():
    h = inf.holm({"C1": 0.010, "C2": 0.020, "C3": 0.040, "C4": 0.001})
    assert [h[k]["reject"] for k in ("C4", "C1", "C2", "C3")] == [True, True, True, True]
    assert h["C4"]["threshold"] == 0.0125 and h["C1"]["threshold"] == pytest.approx(0.05 / 3)
    h2 = inf.holm({"C1": 0.017, "C2": 0.001, "C3": 0.02, "C4": 0.04})                 # 0.017 > 0.05/3 → 停
    assert h2["C2"]["reject"] and not h2["C1"]["reject"] and not h2["C3"]["reject"] and not h2["C4"]["reject"]
    h3 = inf.holm({"C1": 0.02, "C2": 0.001, "C3": 0.03, "C4": 0.04})
    assert h3["C2"]["reject"] and not h3["C1"]["reject"] and not h3["C3"]["reject"] and not h3["C4"]["reject"]


def test_romano_wolf_rejects_only_the_real_effect():
    rng = np.random.default_rng(5)
    n = 800
    common = rng.normal(0, 0.004, n)
    D = pd.DataFrame({"C1": common + rng.normal(0.003, 0.006, n), "C2": common + rng.normal(0, 0.006, n),
                      "C3": common + rng.normal(0, 0.006, n), "C4": common + rng.normal(0, 0.006, n)})
    r = inf.romano_wolf(D, 20, 3000, 0)
    assert r["rejected"] == ["C1"] and r["steps"][-1]["rejected"] == []


def test_politis_white_block_grows_with_dependence():
    rng = np.random.default_rng(8)
    iid = rng.normal(0, 1, 1000)
    ar = np.zeros(1000)
    for t in range(1, 1000):
        ar[t] = 0.8 * ar[t - 1] + rng.normal()
    b0, b1 = inf.politis_white_block(iid), inf.politis_white_block(ar)
    assert 1 <= b0 < b1 <= np.ceil(min(3 * np.sqrt(1000), 1000 / 3))


def test_mde_and_power_shape():
    assert inf.mde(0.01, 0.05, 0.8) == pytest.approx((1.6448536 + 0.8416212) * 0.01, rel=1e-6)
    d = np.random.default_rng(3).normal(0, 0.01, 400)
    p = inf.simulated_power(d, reps=30, n_boot=199)
    rr = p["rejection_rate"]
    assert set(rr) == {"0.00", "0.01", "0.02"} and all(0 <= v <= 1 for x in rr.values() for v in x.values())
