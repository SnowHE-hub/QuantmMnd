"""T-065：信息模型。重点：特征与逐条手算一致；任何一步都不用未来信息；走步训练只用标签已走完的样本。"""
from __future__ import annotations

import io
import json
import sys
import tarfile
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quantmind.research.info import analyst as an
from quantmind.research.info import filings as fl
from quantmind.research.info import model as md
from quantmind.research.info import packs as pk
from quantmind.research.info import text as tx
from quantmind.research.info.panel import Panel, load_panel

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "docs/work/evidence/T-065"))
import run_info as ri  # noqa: E402

zstandard = pytest.importorskip("zstandard")
DAYS = pd.bdate_range("2013-01-01", "2016-12-30").strftime("%Y%m%d").astype("int64").to_numpy()


def make_panel(n: int = 60, seed: int = 0, drift: np.ndarray | None = None) -> Panel:
    rng = np.random.default_rng(seed)
    r = rng.normal(0, 0.015, (len(DAYS), n)) + (0 if drift is None else drift)
    adj = 10 * np.exp(np.cumsum(r, axis=0))
    halt = rng.random(adj.shape) < 0.01
    split = np.where(np.arange(len(DAYS))[:, None] >= 500, 2.0, 1.0) * np.ones((1, n))              # 全体在第 500 天 10 送 10
    op = adj * (1 + rng.normal(0, 0.004, adj.shape))
    close = pd.DataFrame(np.where(halt, np.nan, adj)).ffill().bfill().to_numpy()
    adv = np.tile(np.arange(1, n + 1, dtype="float32"), (len(DAYS), 1))
    return Panel(DAYS, np.arange(600000, 600000 + n, dtype="int32"), np.where(halt, np.nan, adj / split).astype("float32"),
                 close.astype("float32"), np.where(halt, np.nan, op).astype("float32"), adv)


def make_reports(n: int = 60, m: int = 9000, seed: int = 1) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    date = rng.choice(pd.date_range("2013-02-01", "2016-12-20").strftime("%Y%m%d").astype(int), m)
    fy = date // 10000 + rng.integers(-1, 3, m)
    base = rng.uniform(100, 900, m)
    d = pd.DataFrame({"code": rng.integers(600000, 600000 + n + 3, m), "date": date, "org": pd.Categorical([f"机构{i}" for i in rng.integers(0, 7, m)]),
                      "fy": fy, "np": base, "eps": base / 500, "rating": rng.choice([3.0, 4.0, 5.0, np.nan], m),
                      "tp": np.where(rng.random(m) < 0.4, rng.uniform(5, 25, m), np.nan)})
    d.loc[rng.random(m) < 0.1, ["fy", "np", "eps"]] = [0, np.nan, np.nan]                             # 没有盈利预测的报告
    return d.sort_values(["date", "code"]).reset_index(drop=True)


# ---------------------------------------------------------------- 研报特征：逐条手算
def by_hand(r: pd.DataFrame, p: Panel, t: int, code: int) -> dict:
    j, year = int(p.cols(np.array([code]))[0]), int(p.dates[t] // 10000)
    r = r[r["code"] == code].groupby(["org", "fy", "date"], as_index=False, observed=True)[["np", "eps", "rating", "tp"]].median()
    r["a"] = [int(np.searchsorted(p.dates, d, side="right")) for d in r["date"]]
    r = r[(r["a"] > 0) & (r["a"] <= t)]
    reps = []
    for (org, date), g in r.groupby(["org", "date"], observed=True):
        rev = []
        for x in g[g["fy"] > 0].itertuples():
            old = r[(r["org"] == org) & (r["fy"] == x.fy) & (r["date"] < date)].sort_values("date").tail(1)
            if len(old) and (pd.Timestamp(str(date)) - pd.Timestamp(str(old["date"].iloc[0]))).days <= 365:
                o = float(old["np"].iloc[0])
                rev.append(np.clip((x.np - o) / abs(o), -1, 1))
        past = [d for d in r[r["org"] == org]["date"].unique() if d < date]
        new = not past or (pd.Timestamp(str(date)) - pd.Timestamp(str(max(past)))).days > 365
        k = int(g["a"].iloc[0])
        raw = pd.Series(p.raw_close[:k, j]).ffill().iloc[-1]
        reps.append({"org": org, "a": k, "date": date, "rev": np.mean(rev) if rev else np.nan, "new": new, "rating": g["rating"].median(),
                     "tp": g["tp"].median(), "np": dict(zip(g["fy"], g["np"], strict=True)), "eps": dict(zip(g["fy"], g["eps"], strict=True)),
                     "price": raw})
    q = pd.DataFrame(reps)

    def win(lo, hi=0):
        return q[(q["a"] > t - lo) & (q["a"] <= t - hi)]

    def last(lo, hi=0):
        return win(lo, hi).sort_values("date").groupby("org", observed=True).tail(1)

    def forecast(d, y, c="np"):
        # 只认报告当年起第 0–2 年的预测
        return np.array([x[c].get(y, np.nan) if 0 <= y - x["date"] // 10000 <= 2 else np.nan for _, x in d.iterrows()], float)

    med = lambda v: np.median(v[np.isfinite(v)]) if np.isfinite(v).any() else np.nan                  # noqa: E731
    now, f0, f1 = last(120), forecast(last(120), year), forecast(last(120), year + 1)
    z, n6 = f0[np.isfinite(f0)], len(win(120))
    s60 = win(60)["rev"].dropna()
    o0 = med(forecast(last(180, 60), year)) if len(last(180, 60)) else np.nan
    tp = now["tp"].to_numpy(float) / now["price"].to_numpy(float) - 1
    return {"rev_20": win(20)["rev"].mean(), "rev_60": s60.mean(), "rev_120": win(120)["rev"].mean(),
            "up_60": ((s60 > 0.01).astype(int) - (s60 < -0.01).astype(int)).mean(), "nrep_20": len(win(20)), "nrep_120": n6,
            "nrep_trend": len(win(20)) / (n6 / 6), "norg_120": now["org"].nunique(), "newcov_60": win(60)["new"].sum(),
            "ep1": med(forecast(now, year, "eps") / now["price"].to_numpy(float)), "g12": med(f1) / med(f0) - 1,
            "disp": z.std(ddof=1) / abs(z.mean()) if len(z) >= 3 else np.nan,
            "cons_chg_60": np.clip((med(f0) - o0) / abs(o0), -1, 1), "rating_60": win(60)["rating"].mean(),
            "rating_chg": win(60)["rating"].mean() - win(120, 60)["rating"].mean(), "tp_up": med(tp), "age": t - q["a"].max()}


def test_analyst_features_by_hand():
    p, r = make_panel(), make_reports()
    rows = np.array([300, 499, 520, 760, 1000])
    f = an.features(an.report_table(r, p), p, rows)
    assert set(f) == set(an.FEATURES)
    checked = 0
    for i, t in enumerate(rows):
        for j in (0, 7, 23, 59):
            want = by_hand(r, p, int(t), 600000 + j)
            for k, v in want.items():
                assert f[k][i, j] == pytest.approx(v, rel=2e-4, abs=2e-5, nan_ok=True), (k, t, j)
                checked += bool(np.isfinite(v))
    assert checked > 250


def test_features_do_not_change_when_the_future_changes():
    p, r = make_panel(), make_reports()
    t = 640
    late = p.raw_close.copy(), p.adj_close.copy(), p.adj_open.copy()
    for x in late:
        x[t + 1:] *= 3.0
    q = Panel(p.dates, p.codes, *late, p.adv_rank)
    r2 = r.copy()
    r2.loc[r2["date"] >= p.dates[t], ["np", "eps", "tp"]] *= 5                                         # 当天的研报也还不能用
    a, b = (an.features(an.report_table(x, y), y, np.array([t])) for x, y in ((r, p), (r2, q)))
    for k in a:
        np.testing.assert_array_equal(a[k], b[k])


def test_features_carry_no_price_information():
    """报告内容不变、只改报告日之后的股价，研报特征必须一个都不变：否则信息分里混进了反转因子。"""
    p, r = make_panel(), make_reports()
    t, q = 700, make_panel()
    r = r[r["date"] < p.dates[600]]
    for x in (q.raw_close, q.adj_close, q.adj_open):
        x[601:] *= np.linspace(0.3, 3.0, 60)
    a, b = (an.features(an.report_table(r, x), x, np.array([t])) for x in (p, q))
    assert sum(np.isfinite(v).sum() for v in a.values()) > 300
    for k in a:
        np.testing.assert_array_equal(a[k], b[k], err_msg=k)


def test_reports_become_usable_the_next_trading_day():
    p = make_panel()
    r = pd.DataFrame({"code": [600000], "date": [int(p.dates[100])], "org": ["甲"], "fy": [2013], "np": [1.0], "eps": [1.0], "rating": [5.0], "tp": [np.nan]})
    f = an.features(an.report_table(r, p), p, np.array([100, 101]))["nrep_20"]
    assert np.isnan(f[0, 0]) and f[1, 0] == 1


# ---------------------------------------------------------------- 财报与公告
def test_latest_index_respects_age_and_order():
    p = make_panel(3)
    m = fl.latest_index(p, np.array([0, 1, 0]), np.array([10, 12, 15]), np.array([9, 10, 14, 15, 40, 41]), 25)
    assert m[:, 0].tolist() == [-1, 0, 0, 2, 2, -1] and m[:, 1].tolist() == [-1, -1, 1, 1, -1, -1]


def test_surprise_uses_only_reports_available_before_the_event():
    p = make_panel(3)
    d = p.dates
    r = pd.DataFrame({"code": 600000, "date": [d[50], d[55], d[60], d[70]], "org": ["甲", "乙", "甲", "丙"], "fy": 2013, "np": [100.0, 120.0, 80.0, 9e9],
                      "eps": np.nan, "rating": np.nan, "tp": np.nan})
    rep = an.report_table(r, p)
    ev = pd.DataFrame({"s": [0, 0, 1], "a": [71, 72, 71], "fy": 2013, "actual": [150.0, 150.0, 150.0]})
    got = fl.surprise(ev, rep)
    assert got[0] == pytest.approx((150 - 100) / 100)                                                 # 甲最近 80、乙 120 → 中位数 100；丙 71 日才可用
    assert got[1] == pytest.approx((150 - 120) / 120) and np.isnan(got[2])


def raw_tables() -> dict[str, pd.DataFrame]:
    day = lambda i: str(DAYS[i])                                                                       # noqa: E731
    row = {"ts_code": "600000.SH", "update_flag": "0"}
    inc = [{**row, "ann_date": day(i), "f_ann_date": day(i), "end_date": e, "revenue": v * 1e6, "n_income_attr_p": v * 1e5}
           for i, e, v in ((325, "20131231", 50.0), (340, "20140331", 15.0), (580, "20141231", 80.0))]
    bal = [{**{k: x[k] for k in ("ts_code", "ann_date", "f_ann_date", "end_date", "update_flag")}, "total_assets": 9e7, "total_liab": 3e7,
            "total_hldr_eqy_exc_min_int": 5e7} for x in inc]
    cfs = [{**{k: x[k] for k in ("ts_code", "ann_date", "f_ann_date", "end_date", "update_flag")}, "n_cashflow_act": 1e6, "c_pay_acq_const_fiolta": 1e6} for x in inc]
    fc = [{"ts_code": "600000.SH", "ann_date": day(270), "end_date": "20131231", "type": "预增", "p_change_min": 40.0, "p_change_max": 60.0,
           "net_profit_min": 400.0, "net_profit_max": 600.0}]
    ex = [{"ts_code": "600000.SH", "ann_date": day(300), "end_date": "20131231", "n_income": 5.2e6, "yoy_net_profit": 4.0e6}]
    return {"income": pd.DataFrame(inc), "balancesheet": pd.DataFrame(bal), "cashflow": pd.DataFrame(cfs), "forecast": pd.DataFrame(fc), "express": pd.DataFrame(ex)}


def test_filing_features():
    p, t = make_panel(3), raw_tables()
    r = pd.DataFrame({"code": 600000, "date": [DAYS[240], DAYS[242]], "org": ["甲", "乙"], "fy": 2013, "np": [400.0, 400.0], "eps": 1.0, "rating": 5.0, "tp": np.nan})
    rows = np.array([270, 271, 300, 301, 326, 341, 400])
    e = fl.event_features(t, an.report_table(r, p), p, rows)
    nan = float("nan")
    assert e["fc_type"][:, 0].tolist() == pytest.approx([nan, 1, 1, 1, 1, 1, nan], nan_ok=True)          # 270 日公告，271 日起可用，80 日后失效
    assert e["fc_mid"][1, 0] == 50 and e["ex_g"][3, 0] == pytest.approx(0.3)
    assert e["sur"][:, 0].tolist() == pytest.approx([nan, 0.25, 0.25, 0.30, 0.25, 0.25, nan], nan_ok=True)   # 预告 500、快报 520、年报 500，对一致预期 400
    s = fl.statement_features(t, p, rows)
    assert np.isnan(s["roe_ttm"][3, 0]) and s["roe_ttm"][4, 0] == pytest.approx(5e6 / 5e7) and "rd_ttm_a" not in s


# ---------------------------------------------------------------- 文本
def test_clean_removes_the_company_name_and_numbers():
    t = pd.Series(["贵州茅台：2024年净利润增长15.3%，买入！Buy", "*ST 甲 板：关于甲板股份解除质押的公告", None])
    got = tx.clean(t, pd.Series(["贵州茅台", "*ST甲板", None])).tolist()
    assert got == ["0年净利润增长0%买入", "关于股份解除质押的公告", ""]


def planted_text(p: Panel, x: np.ndarray, m: int = 9000, seed: int = 5) -> pd.DataFrame:
    """文本里"预期向好" / "预期承压"由可用日当天的信号决定，其余是噪声字。"""
    rng = np.random.default_rng(seed)
    i, j = rng.integers(30, len(DAYS) - 2, m), rng.integers(0, 60, m)
    noise = ["".join(rng.choice(list("天地玄黄宇宙洪荒日月盈昃辰宿列张"), 12)) for _ in range(m)]
    word = np.where(x[i + 1, j] > 0, "预期向好", "预期承压")
    return pd.DataFrame({"code": 600000 + j, "date": DAYS[i], "text": [a + b for a, b in zip(noise, word, strict=True)]}).sort_values(["date", "code"], ignore_index=True)


def test_text_scores_learn_words_and_never_see_unfinished_labels():
    x, p = planted()
    d = planted_text(p, x)
    target = md.rank_rows(p.forward_return(20), p.top(60)) - 0.5
    r = tx.walk_forward_text(d, target, p, [2013, 2014, 2015, 2016])
    assert p.dates[r["a"].min()] // 10000 == 2014                                                     # 第一年没有可训练的历史
    good = x[r["a"], r["s"]] > 0
    assert r["score"][good].mean() - r["score"][~good].mean() > 5 * r["score"][good].std() / 10
    start = np.searchsorted(p.dates, 20150000)
    t2 = target.copy()
    t2[start - 21:] = np.random.default_rng(0).random(t2[start - 21:].shape)                          # 2015 年开始时还没走完的标签
    a, b = (tx.walk_forward_text(d, t, p, [2015])["score"].to_numpy() for t in (target, t2))
    np.testing.assert_array_equal(a, b)


def test_text_features_by_hand():
    p = make_panel(3)
    sc = pd.DataFrame({"a": [10, 14, 14, 30], "s": [0, 0, 1, 0], "score": [1.0, 2.0, 5.0, 9.0]})
    f = tx.text_features("filing", sc, p, np.array([13, 14, 18, 19, 29, 30]))
    nan = float("nan")
    assert f["txt_ann_5"][:, 0].tolist() == pytest.approx([1, 1.5, 2, nan, nan, 9], nan_ok=True)
    assert f["nann_20"][:, 0].tolist() == pytest.approx([1, 2, 2, 2, 2, 2], nan_ok=True) and f["txt_ann_20"][2, 1] == 5


def test_compact_text_tables():
    r = tx.compact_report_text(pd.DataFrame({"ts_code": ["600000.SH", None, "000001.SZ"], "name": ["甲", "", "乙"], "trade_date": ["20240105"] * 3,
                                             "title": ["业绩超出预期", "行业周报点评", "短"], "abstr": ["维持买入评级", "x", None]}))
    assert r.to_dict("records") == [{"code": 600000, "date": 20240105, "text": "业绩超出预期维持买入评级"}]
    n = pd.DataFrame({"secCode": ["600000", "600000", "920001", "000001"], "secName": ["甲"] * 4, "publish_ts_bj": ["2024-01-05T00:00:00+08:00"] * 4,
                      "announcementTitle": ["关于回购股份的公告", "关于股东减持的公告", "关于停牌的公告", "关于回购股份的公告"]})
    f = tx.compact_filing_titles([n, n.iloc[:0]])
    assert f["code"].tolist() == [1, 600000] and f.loc[1, "text"] == "关于回购股份的公告；关于股东减持的公告"


# ---------------------------------------------------------------- 走步训练与融合
CFG = md.Config(train_from=2013, train_step=1, train_top=60, pool=30, rounds=40, seeds=(0,), params={**md.Config().params, "min_data_in_leaf": 50, "num_leaves": 7})


def planted(seed: int = 0, strength: float = 1.0):
    """特征 x 每 20 日变一次，随后 20 个交易日的漂移与它成正比。"""
    rng = np.random.default_rng(seed)
    x = np.repeat(rng.normal(size=(len(DAYS) // 20 + 1, 60)), 20, axis=0)[:len(DAYS)]
    drift = np.zeros_like(x)
    drift[1:] = 0.002 * strength * x[:-1]
    return x, make_panel(60, seed, drift)


def test_walk_forward_finds_a_planted_signal_and_nothing_in_noise():
    x, p = planted()
    rows = np.arange(40, len(DAYS), 2)
    y, uni = p.forward_return(20)[rows], p.top(60)[rows]
    rng = np.random.default_rng(3)
    feats = {"x": x[rows].astype("float32"), "noise": rng.normal(size=uni.shape).astype("float32")}
    s, imp = md.walk_forward(feats, y, uni, p, rows, [2015, 2016], CFG, threads=2)
    k = p.dates[rows] >= 20150101
    best = np.nanmean(md.rank_ic(x[rows], y, uni)[k])                                                 # 直接用真信号排序能达到的 IC
    assert best > 0.2 and np.isnan(s[~k]).all() and (imp.loc["x"] > 0.7).all()
    assert np.nanmean(md.rank_ic(s, y, uni)[k]) > 0.9 * best
    s0, _ = md.walk_forward({"noise": feats["noise"]}, y, uni, p, rows, [2015, 2016], CFG, threads=2)
    assert abs(np.nanmean(md.rank_ic(s0, y, uni)[k])) < 0.03


def test_walk_forward_never_trains_on_unfinished_labels():
    x, p = planted()
    rows = np.arange(40, len(DAYS), 2)
    y, uni = p.forward_return(20)[rows], p.top(60)[rows]
    start = np.searchsorted(p.dates, 20150000)
    late = rows + 21 >= start                                                                          # 标签在 2015 年开始时还没走完
    y2 = y.copy()
    y2[late] = np.random.default_rng(1).normal(size=y2[late].shape)
    feats = {"x": x[rows].astype("float32")}
    a, b = (md.walk_forward(feats, v, uni, p, rows, [2015], CFG, threads=2)[0] for v in (y, y2))
    np.testing.assert_array_equal(a, b)
    y3 = y.copy()
    y3[np.flatnonzero(~late)[-1]] *= -50                                                               # 最后一个走完的样本确实参与了训练
    assert not np.array_equal(a, md.walk_forward(feats, y3, uni, p, rows, [2015], CFG, threads=2)[0], equal_nan=True)


def test_forward_return_is_open_to_open():
    p = make_panel(4)
    y = p.forward_return(20)
    t, j = np.argwhere(np.isfinite(p.adj_open[1:-21] + p.adj_open[21:-1]))[37]
    assert y[t, j] == pytest.approx(p.adj_open[t + 21, j] / p.adj_open[t + 1, j] - 1, rel=1e-5)
    assert np.isnan(y[-21:]).all()


def test_fuse_is_neutral_without_information():
    pool = np.array([[True, True, True, True, False]])
    v1, info = np.array([[1.0, 2.0, 3.0, np.nan, 9.0]]), np.array([[np.nan, 5.0, 1.0, 7.0, 7.0]])
    f = md.fuse(v1, info, pool, 0.25)[0]
    assert f[:3] == pytest.approx([0.75 / 3 + 0.125, 0.75 * 2 / 3 + 0.25 * 2 / 3, 0.75 + 0.25 / 3]) and np.isnan(f[3:]).all()


def test_ic_and_top_excess_by_hand():
    s, y = np.array([[1.0, 2, 3, 4, 5]]), np.array([[0.01, 0.03, 0.02, 0.05, np.nan]])
    pool = np.ones((1, 5), bool)
    assert md.rank_ic(s, y, pool)[0] == pytest.approx(0.8)
    assert md.top_excess(s, y, pool, 2)[0] == pytest.approx(0.035 - 0.0275)


# ---------------------------------------------------------------- 负对照与判定
def test_permuted_keeps_the_forward_yield_and_moves_the_stock():
    """换到别的股票后，EPS ÷ 当时股价不变；只换代码不换算的话，它会变成"低股价"因子。"""
    p = make_panel(40)
    p.raw_close[:] *= np.linspace(0.2, 5, 40)                                                          # 拉开股价水平
    p.adj_close[:] *= np.linspace(0.2, 5, 40)
    rng = np.random.default_rng(2)
    i, j = rng.integers(50, len(DAYS) - 5, 4000), rng.integers(0, 40, 4000)
    raw = pd.DataFrame(p.raw_close).ffill().to_numpy()
    d = pd.DataFrame({"code": 600000 + j, "date": DAYS[i], "org": pd.Categorical(["甲"] * 4000), "fy": DAYS[i] // 10000, "np": 1.0,
                      "eps": raw[i, j] * rng.uniform(0.03, 0.06, 4000), "rating": 5.0, "tp": raw[i, j] * 1.2})
    new = np.random.default_rng(0).permutation(40)
    q = ri.permuted(d, p, new)
    s2 = p.cols(q["code"].to_numpy())
    np.testing.assert_array_equal(s2, new[j])
    np.testing.assert_allclose(q["eps"] / raw[i, s2], d["eps"] / raw[i, j], rtol=1e-5)
    rows = np.arange(300, 1000, 50)
    corr = {k: np.nanmean(md.rank_ic(an.features(an.report_table(x.sort_values("date"), p), p, rows)["ep1"], -raw[rows], p.top(40)[rows]))
            for k, x in (("换算", q), ("只换代码", d.assign(code=600000 + new[j])))}
    assert abs(corr["换算"]) < 0.1 and corr["只换代码"] > 0.5
    t = ri.permuted(pd.DataFrame({"ts_code": ["600003.SH", "999999.SZ"], "x": [1, 2]}), p, new)
    assert t["ts_code"].tolist() == [f"{600000 + new[3]:06d}"]                                          # 面板外的股票丢掉


def test_cohort_permutation_swaps_only_stocks_listed_together():
    p = make_panel(60)
    p.raw_close[:400, 30:] = np.nan                                                                    # 后一半第 400 天才上市
    new = ri.cohort_permutation(p, block=30)
    assert sorted(new) == list(range(60)) and (new[:30] < 30).all() and (new[30:] >= 30).all() and (new != np.arange(60)).sum() > 50


def test_permutation_test_separates_signal_from_a_persistent_random_trait(monkeypatch):
    x, p = planted()
    rows = np.arange(40, len(DAYS), 2)
    y, uni = p.forward_return(20)[rows], p.top(60)[rows]
    monkeypatch.setattr(md, "Config", lambda seeds=(0,): CFG)
    v1 = np.random.default_rng(1).random(uni.shape).astype("float32")
    trait = np.tile(np.random.default_rng(4).normal(size=60).astype("float32"), (len(rows), 1))           # 与收益无关、但长期跟着股票走的特征
    good = ri.permutation_test({"x": x[rows].astype("float32")}, y, uni, uni, v1, p, rows, range(2015, 2017), 2, draws=9)
    bad = ri.permutation_test({"trait": trait}, y, uni, uni, v1, p, rows, range(2015, 2017), 2, draws=9)
    assert good["p_value"] == 0.1 and good["real"] > 5 * max(np.abs(good["null"])) and len(good["null"]) == 9
    assert bad["p_value"] > 0.1


def test_training_and_permutations_resume_from_disk(tmp_path, monkeypatch):
    calls = []

    def make():
        calls.append(1)
        return np.array([[1.0, np.nan]], "float32"), pd.DataFrame({2021: [0.4, 0.6]}, index=["a", "b"])

    a, b = (ri.cached(tmp_path / "c/m.npz", make) for _ in range(2))
    assert len(calls) == 1 and np.array_equal(a[0], b[0], equal_nan=True) and b[1].loc["b", 2021] == 0.6

    x, p = planted()
    rows = np.arange(40, len(DAYS), 2)
    y, uni = p.forward_return(20)[rows], p.top(60)[rows]
    monkeypatch.setattr(md, "Config", lambda seeds=(0,): CFG)
    v1, f = np.random.default_rng(1).random(uni.shape).astype("float32"), {"x": x[rows].astype("float32")}
    whole = ri.permutation_test(f, y, uni, uni, v1, p, rows, range(2016, 2017), 2, draws=3)
    save = tmp_path / "perm.json"
    ri.permutation_test(f, y, uni, uni, v1, p, rows, range(2016, 2017), 2, draws=1, save=save)            # 只做完一次就"断开"
    assert ri.permutation_test(f, y, uni, uni, v1, p, rows, range(2016, 2017), 2, draws=3, save=save) == whole


@pytest.mark.parametrize(("v2", "null", "p", "nav2", "want"), [
    ([0.001, 0.002], [-0.001, 0.001], 0.05, 0.09, (True, True, True, True, True)), ([0.001, -0.001], [-0.001, -0.001], 0.05, 0.09, (True, False, True, True, False)),
    ([0.001, 0.002], [0.001, 0.001], 0.05, 0.09, (False, True, True, True, False)), ([0.001, 0.002], [-0.001, -0.001], 0.10, 0.09, (True, True, False, True, False)),
    ([0.001, 0.002], [-0.001, -0.001], 0.05, 0.07, (True, True, True, False, False))])
def test_verdict(tmp_path, v2, null, p, nav2, want):
    def ci(x):
        return {"ci95_block20": [x[0], 1], "ci95_block60": [x[1], 1]}

    (tmp_path / "ic.json").write_text(json.dumps({"permutation_test": {"p_value": p}, "segments": {"2021_2025H1": {"ic_minus_v1": {"v2": ci(v2), "v1+null": ci(null)}}}}))
    (tmp_path / "nav.json").write_text(json.dumps({"variants": {k: {"composite": {"ann_net_excess": x}} for k, x in (("v1", 0.08), ("v2", nav2))}}))
    assert tuple(ri.verdict(tmp_path).values()) == want


# ---------------------------------------------------------------- 读备份包
def test_extract_compact_and_parts(tmp_path):
    n = 4000
    rng = np.random.default_rng(0)
    t = pd.DataFrame({"ts_code": rng.choice(["600000.SH", "000001.SZ"], n), "report_date": rng.integers(20240101, 20240128, n).astype(str), "org_name": "甲",
                      "quarter": rng.choice(["2024Q4", "2025Q4", "2024Q2", "2031Q4", ""], n), "np": rng.random(n), "eps": rng.random(n), "rating": rng.choice(["买入", "中性", "看不懂", None], n),
                      "max_price": 12.0, "min_price": np.where(rng.random(n) < 0.5, 10.0, np.nan), "version_conflict": rng.random(n) < 0.1, "report_title": "不需要"})
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        for name in ("data/events/_parts/a/1.parquet", "data/events/_parts/forecast/1.parquet", "data/events/_parts/forecast/2.parquet", "data/events/_parts/z/1.parquet", "data/x/report_rc.parquet"):
            b = io.BytesIO()
            t.to_parquet(b)
            i = tarfile.TarInfo(name)
            i.size = b.getbuffer().nbytes
            tar.addfile(i, io.BytesIO(b.getvalue()))
    (tmp_path / "p.tar.zst").write_bytes(zstandard.ZstdCompressor().compress(raw.getvalue()))
    got = pk.extract(tmp_path / "p.tar.zst", {"forecast": "_parts/forecast/"}, tmp_path / "o")
    assert [f.name for f in got["forecast"]] == ["1.parquet", "2.parquet"]
    got = pk.extract(tmp_path / "p.tar.zst", {"rc": "x/report_rc.parquet"}, tmp_path / "o")
    with pytest.raises(FileNotFoundError):
        pk.extract(tmp_path / "p.tar.zst", {"rc": "nothing.parquet"}, tmp_path / "o")
    c = pk.compact_reports(pd.read_parquet(got["rc"][0]))
    assert len(c) == (~t["version_conflict"]).sum() and set(c["fy"]) == {0, 2024, 2025} and c.loc[c["fy"] == 0, "np"].isna().all()
    assert set(c["rating"].dropna()) == {3.0, 5.0} and set(c["tp"]) == {11.0, 12.0} and set(c["code"]) == {1, 600000}
    files = pk.write_parts(c, tmp_path / "c", "rc", max_mb=0.012)
    assert len(files) > 1 and max(f.stat().st_size for f in files) <= 12_000
    back = pk.read_parts(tmp_path / "c", "rc")
    pd.testing.assert_frame_equal(back.assign(org=back["org"].astype(str)), c.assign(org=c["org"].astype(str)))
    files[0].unlink()
    with pytest.raises(FileNotFoundError):
        pk.read_parts(tmp_path / "c", "rc")


def test_read_columns_skips_empty_days(tmp_path):
    pd.DataFrame().to_parquet(tmp_path / "0.parquet")
    pd.DataFrame({"a": [1], "b": [2]}).to_parquet(tmp_path / "1.parquet")
    got = list(pk.read_columns([tmp_path / "0.parquet", tmp_path / "1.parquet"], ["a"]))
    assert len(got) == 1 and list(got[0].columns) == ["a"]


def test_series_stats_blocks_and_short_series():
    x = np.r_[np.nan, np.random.default_rng(0).normal(0.01, 0.05, 600)]
    r = md.series_stats(x, np.r_[2020, np.repeat([2021, 2022], 300)])
    assert r["n"] == 600 and set(r["yearly"]) == {"2021", "2022"} and r["ci95_block20"][0] < r["mean"] < r["ci95_block20"][1]
    assert md.series_stats(x[:50], np.full(50, 2021))["n"] == 49 and np.isnan(md.series_stats(x[:50], np.full(50, 2021))["mean"])


def test_load_panel_from_qlib_files(tmp_path):
    cal = pd.bdate_range("2024-01-01", periods=30)
    (tmp_path / "calendars").mkdir()
    (tmp_path / "calendars/day.txt").write_text("\n".join(f"{d:%Y-%m-%d}" for d in cal))
    for name, k in (("sh600000", 1.0), ("sz000001", 2.0), ("sh000300", 9.0)):
        (tmp_path / "features" / name).mkdir(parents=True)
        for f, v in (("open", 20.0), ("close", 22.0), ("factor", 2.0), ("volume", 1.0), ("amount", 5.0 * k)):
            np.r_[0, np.full(30, v)].astype("<f4").tofile(tmp_path / "features" / name / f"{f}.day.bin")
    p = load_panel(tmp_path, cal[0], cal[-1])
    assert p.codes.tolist() == [1, 600000] and p.raw_close[5, 0] == 11 and p.adj_close[5, 0] == 22
    assert np.isinf(p.adv_rank[8]).all() and p.adv_rank[9].tolist() == [1, 2]
