"""M1：ENS 前瞻判定的历史校准（只读研究期，as_of ≤ 2026-10-09 的样本外预测与冻结标签）.

为什么要有它：预登记 `docs/v2/prereg/M1_ens_forward_verdict.md` 的阈值、样本量和功效全部从这里算，
不看任何冻结之后的标签。脚本里没有读取 `data/line_a_v2/runs/` 的路径，也不碰 2026-10-09 之后的价格：
价格固定读冻结面板 `alpha_prices_panel_v6_20261009.parquet`。

子命令：
  ic   逐 as_of 的 RankIC（ENS、Ridge C、配对差 d_t）与分层，写 M1_history_<h>.csv；复现 primary_<h>.json 才算对
  nav  T-030 同口径可执行净值（只跑 ENS），写逐调仓段的净超额 M1_history_nav_<h>.csv
  constants  从上面两份 CSV 算冻结常数，写 M1_constants.json
  oc   读 CSV 和常数，算功效和判定规则的工作特性（不再读行情），写 M1_history_summary.json

用法：PYTHONPATH=. python scripts/v2/ens_forward_history.py ic|nav|constants|oc [--root /home/lenovo/projects/quantmind]
"""
from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[2]
OUT = REPO / "docs/v2/prereg"
FREEZE = pd.Timestamp("2026-10-09")
FROZEN_PRICES = "raw/alpha_prices_panel_v6_20261009.parquet"


def _eval_primary():
    p = REPO / "docs/work/evidence/T-030/eval_primary.py"
    spec = importlib.util.spec_from_file_location("eval_primary_t030", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _scores(root: Path, h: str, ep):
    """与 eval_primary.main 相同的 ENS / Ridge C 分数和评估行（池内、两者都有分数、标签非缺失）。"""
    from quantmind.research.gpu.ensemble import rank_average_frames
    from quantmind.research.gpu.folds import calendar_and_grid, make_folds
    D = root / "data"
    cal, grid = calendar_and_grid(root)
    test = sorted({d for f in make_folds(cal, grid, h) for d in f.test_asof})
    assert max(test) <= FREEZE, "测试网格超出冻结日"
    ycol = "y20" if h == "20d" else "y63"
    wanted = [pd.Timestamp(d).to_datetime64() for d in test]     # 预测和 meta 是日频的；只取测试网格日，否则 1.5G 内存不够
    def _read(files, cols):
        return pd.concat([pd.read_parquet(f, columns=cols, filters=[("as_of", "in", wanted)]) for f in files], ignore_index=True)
    meta = _read(sorted((D / "gpu_v1/model/v1").glob("*.meta.parquet")), ["as_of", "ticker", ycol, "top1500"])
    meta["as_of"] = pd.to_datetime(meta["as_of"])
    meta = meta.set_index(["as_of", "ticker"]).rename(columns={ycol: "y"})
    idx = meta.index
    fams = {}
    for m in ep.ENS_MEMBERS:
        x = _read(sorted((D / "gpu_v1/preds" / f"{m}_{h}").glob("fold_*.parquet")), ["as_of", "ticker", "score"])
        x["as_of"] = pd.to_datetime(x["as_of"])
        fams[m] = x.set_index(["as_of", "ticker"])["score"].sort_index()
    ens = rank_average_frames({m: s.reindex(idx) for m, s in fams.items()}).reindex(idx)
    ridge = pd.read_parquet(D / ep.BASE[h], columns=["as_of", "ticker", "score"])
    ridge["as_of"] = pd.to_datetime(ridge["as_of"])
    ridge = ridge.set_index(["as_of", "ticker"])["score"].reindex(idx)
    return meta, ens, ridge


def _layers(df: pd.DataFrame) -> pd.Series:
    """分层：按 ENS 分十组；返回头尾相对全池等权的标签差（毛，未扣费）。"""
    q = df["e"].rank(pct=True)
    pool = df["y"].mean()
    return pd.Series({"top10_minus_pool": df.loc[q > 0.9, "y"].mean() - pool,
                      "bottom10_minus_pool": df.loc[q <= 0.1, "y"].mean() - pool,
                      "top20pct_minus_pool": df.loc[q > 0.8, "y"].mean() - pool})


def _y5(root: Path, dates: pd.DatetimeIndex) -> pd.Series:
    """研究期 5 日标签：与 T-030 标签相同的函数，只把 h 换成 5（冻结面板，信号日收盘 → 第 5 个交易日收盘）。"""
    import pyarrow.dataset as pds

    import scripts.survivorship.p2_build_v6 as p2
    t = pds.dataset(root / "data" / FROZEN_PRICES).to_table(
        columns=["ts_code", "trade_date", "adj_close"],
        filter=pds.field("trade_date") >= pd.Timestamp("2022-01-01")).to_pandas().dropna(subset=["adj_close"])
    t["trade_date"] = pd.to_datetime(t["trade_date"]).dt.normalize()
    adj = t.pivot_table(index="trade_date", columns="ts_code", values="adj_close", aggfunc="last").sort_index()
    del t
    assert adj.index.max() <= FREEZE
    sb = pd.read_parquet(root / "data/lake/stock_basic_full_merged_20261009.parquet",
                         columns=["ts_code", "list_status", "delist_date"]).drop_duplicates("ts_code").set_index("ts_code")
    has = pd.Series(False, index=adj.columns)
    c = has.index.intersection(sb.index)
    has.loc[c] = ((sb.loc[c, "list_status"] == "D") & sb.loc[c, "delist_date"].notna()).to_numpy()
    last = adj.apply(lambda s: s.last_valid_index())
    ff = adj.ffill()
    out = []
    for d in dates:
        fr = p2.compute_forward_returns_delist_aware(adj, ff, d, (5,), last, has)
        if len(fr):
            s = fr["forward_return_5d"].rename("y5").to_frame()
            s["as_of"] = d
            out.append(s.rename_axis("ticker").reset_index())
    return pd.concat(out, ignore_index=True).set_index(["as_of", "ticker"])["y5"]


def cmd_ic(root: Path) -> None:
    ep = _eval_primary()
    rep = {}
    for h in ("20d", "63d"):
        meta, ens, ridge = _scores(root, h, ep)
        pool = meta[meta["top1500"]]
        both = pool.assign(e=ens.reindex(pool.index), r=ridge.reindex(pool.index)).dropna(subset=["y", "e", "r"])
        ie, ir = ep.ic_by_date(both, "e"), ep.ic_by_date(both, "r")
        tab = pd.DataFrame({"ic_ens": ie, "ic_ridge": ir})
        tab["d"] = tab["ic_ens"] - tab["ic_ridge"]
        tab["n"] = both.groupby(level="as_of").size()
        lay = both.groupby(level="as_of", group_keys=True).apply(_layers)
        tab = tab.join(lay)
        if h == "20d":                                  # 5 日：只用来校准监控项，不进入判定
            y5 = _y5(root, tab.index)
            b5 = both.assign(y=y5.reindex(both.index)).dropna(subset=["y"])
            tab["ic_ens_5d"] = ep.ic_by_date(b5, "e")
            tab["ic_ridge_5d"] = ep.ic_by_date(b5, "r")
        tab.index.name = "as_of"
        tab.round(8).to_csv(OUT / f"M1_history_{h}.csv")
        reg = json.loads((REPO / f"docs/work/evidence/T-030/p6/primary_{h}.json").read_text(encoding="utf-8"))["primary"]
        rep[h] = {"n_dates": len(tab), "ic_ens": float(ie.mean()), "ic_ridge": float(ir.mean()), "mean_d": float(tab["d"].mean()),
                  "registered": {k: reg[k] for k in ("n_dates", "ic_a", "ic_b", "mean_diff")}}
        print(h, json.dumps(rep[h], ensure_ascii=False), flush=True)
        assert len(tab) == reg["n_dates"] and abs(tab["d"].mean() - reg["mean_diff"]) < 1e-9, "没有复现已登记的 d_t"
        del meta, ens, ridge, pool, both


def cmd_nav(root: Path) -> None:
    from quantmind.execution.nav_engine import ExecutableNavEngine, NavConfig
    ep = _eval_primary()
    D = root / "data"
    amihud = pd.read_parquet(D / "panel/alpha_panel_weekly_v6_1.parquet", columns=["amihud_illiquidity"])
    cols = ["ts_code", "trade_date", "open", "high", "low", "close", "pre_close", "adj_factor", "amount"]
    prices = pd.read_parquet(D / FROZEN_PRICES, columns=cols)
    for h in ("20d", "63d"):
        meta, ens, _ = _scores(root, h, ep)
        hd, step, _blk = ep.NAV[h]
        s = ens.dropna().rename("score").reset_index()
        del meta, ens
        r = ExecutableNavEngine(s, prices, NavConfig(horizon_td=hd, rebalance_step=step, top_n=300, universe_size=1500),
                                amihud=amihud).run()
        nav = r["nav_daily"].copy()
        nav["date"] = pd.to_datetime(nav["date"])
        nav = nav.set_index("date").sort_index()
        reb = pd.to_datetime(r["targets"]["as_of"]).sort_values().unique()
        pts = [d for d in reb if nav.index[0] <= d <= nav.index[-1]]
        rows = []
        for a, b in zip(pts[:-1], pts[1:], strict=True):
            na, nb = nav["nav_net"].asof(a), nav["nav_net"].asof(b)
            ba, bb = nav["nav_bench"].asof(a), nav["nav_bench"].asof(b)
            rows.append({"start": str(pd.Timestamp(a).date()), "end": str(pd.Timestamp(b).date()), "ret_net": nb / na - 1,
                         "ret_pool": bb / ba - 1, "excess_net": (nb / na) - (bb / ba),
                         "ret_gross": nav["nav_gross"].asof(b) / nav["nav_gross"].asof(a) - 1 if "nav_gross" in nav else np.nan})
        pd.DataFrame(rows).round(8).to_csv(OUT / f"M1_history_nav_{h}.csv", index=False)
        m = ep.nav_metrics(nav[["nav_net", "nav_bench"]])
        print(h, len(rows), {k: m[k] for k in ("ann_net_excess", "information_ratio", "max_relative_wealth_drawdown")}, flush=True)


# ------------------------------------------------------------------ 工作特性（判定规则在 quantmind/v2/forward/verdict.py）
def batch_means(x: np.ndarray, size: int) -> np.ndarray:
    n = len(x) // size
    return x[:n * size].reshape(n, size).mean(axis=1)


def _block_paths(x: np.ndarray, n: int, block: int, n_sim: int, rng: np.random.Generator) -> np.ndarray:
    """循环移动块抽样：保留重叠标签造成的自相关。"""
    m = len(x)
    k = int(np.ceil(n / block))
    st = rng.integers(0, m, size=(n_sim, k))
    idx = (st[..., None] + np.arange(block)) % m
    return x[idx.reshape(n_sim, -1)[:, :n]]


def obf_constant(ks: list[int], alpha: float, seed: int = 0, n: int = 400_000) -> float:
    """O'Brien-Fleming 型边界 z_k = c·√(K_max/K)：等方差独立增量下，任一看点越过上界的概率 = alpha 时的 c。"""
    rng = np.random.default_rng(seed)
    cum = np.cumsum(rng.standard_normal((n, max(ks))), axis=1)
    stat = np.stack([cum[:, k - 1] / np.sqrt(max(ks)) for k in ks], axis=1)      # 等价于 z_k·√(K/K_max)
    return float(np.quantile(stat.max(axis=1), 1 - alpha))


def cmd_constants(_root: Path) -> None:
    """从 CSV 确定性地算出冻结常数，写 M1_constants.json。只用研究期数据。"""
    spec = {"ENS20": {"horizon": "20d", "h_td": 20, "segment_weeks": 4, "boot_block_weeks": 13, "looks": [4, 8, 12, 16],
                      "min_valid_weeks": 3, "ens_key": "ens_20d", "ridge_key": "ridge_20d", "book": "ens_native_20d__all_boards",
                      "bundle": "data/gpu_v1/forward_models/20d_fold18"},
            "ENS63": {"horizon": "63d", "h_td": 63, "segment_weeks": 13, "boot_block_weeks": 26, "looks": [4, 8],
                      "min_valid_weeks": 10, "ens_key": "ens_63d", "ridge_key": "ridge_63d", "book": "ens_native_63d__all_boards",
                      "bundle": "data/gpu_v1/forward_models/63d_fold8"}}
    alpha = 0.0125                          # 单侧；两个对象 Bonferroni，与 T-030 的 k = 2、97.5% 区间相同
    rng = np.random.default_rng(0)
    out: dict = {"prereg": "docs/v2/prereg/M1_ens_forward_verdict.md", "alpha_one_sided": alpha, "z_downgrade": 1.645, "objects": {}}
    for name, c in spec.items():
        tab = pd.read_csv(OUT / f"M1_history_{c['horizon']}.csv", parse_dates=["as_of"]).set_index("as_of")
        nv = pd.read_csv(OUT / f"M1_history_nav_{c['horizon']}.csv", parse_dates=["start", "end"])
        size = c["segment_weeks"]
        ic, d = tab["ic_ens"].to_numpy(), tab["d"].to_numpy()
        bm, bd = batch_means(ic, size), batch_means(d, size)

        def eff(x):                         # 相邻段的标签仍有重叠：正自相关时按 AR(1) 放大，负自相关不打折
            r = float(pd.Series(x).autocorr(1))
            return float(x.std(ddof=1) * np.sqrt(1 + 2 * max(r, 0.0)))
        seg_ic = np.array([tab.loc[(tab.index >= a) & (tab.index < b), "ic_ens"].mean()
                           for a, b in zip(nv["start"], nv["end"], strict=True)])
        ok = np.isfinite(seg_ic)
        xs, ys = seg_ic[ok], nv["excess_net"].to_numpy()[ok]
        slope, icpt = np.polyfit(xs, ys, 1)
        be = float(-icpt / slope)
        boots = []
        for _ in range(10000):
            i = rng.integers(0, len(xs), len(xs))
            if np.ptp(xs[i]) > 0:
                b1, a1 = np.polyfit(xs[i], ys[i], 1)
                if b1 > 0:
                    boots.append(-a1 / b1)
        c_obf = obf_constant(c["looks"], alpha)
        kmax = max(c["looks"])
        out["objects"][name] = c | {
            "first_as_of": "2026-10-14", "theta_R": float(ic.mean()), "theta_BE": round(be, 3),
            "theta_BE_raw": be, "theta_BE_boot_95": [float(np.quantile(boots, .025)), float(np.quantile(boots, .975))],
            "nav_ic_slope": float(slope), "nav_ic_intercept": float(icpt), "nav_ic_corr": float(np.corrcoef(xs, ys)[0, 1]),
            "sigma_segment": eff(bm), "sigma_segment_raw": float(bm.std(ddof=1)), "sigma_segment_d": eff(bd),
            "nav_mean_segment": float(nv["excess_net"].mean()), "nav_sd_segment": float(nv["excess_net"].std(ddof=1)),
            "obf_c": c_obf, "z_look": {str(k): float(c_obf * np.sqrt(kmax / k)) for k in c["looks"]}, "d_min_weeks": 26}
    (OUT / "M1_constants.json").write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False)[:3000])


def cmd_oc(_root: Path) -> None:
    from quantmind.v2.forward.verdict import OC_LEVELS, classify_look, load_constants, veto_line
    con = load_constants()
    rng = np.random.default_rng(0)
    n_sim = 20000
    res: dict = {"seed": 0, "n_sim": n_sim}
    tiers = ("继续", "降级", "下线", "证据不足")
    for name, c in con["objects"].items():
        tab = pd.read_csv(OUT / f"M1_history_{c['horizon']}.csv", parse_dates=["as_of"]).set_index("as_of")
        ic, d = tab["ic_ens"].to_numpy(), tab["d"].to_numpy()
        size, block = c["segment_weeks"], c["boot_block_weeks"]
        bm, bd = batch_means(ic, size), batch_means(d, size)
        ser = {"n_weeks": len(ic), "mean_ic": float(ic.mean()), "sd_week": float(ic.std(ddof=1)),
               "acf1_week": float(pd.Series(ic).autocorr(1)), "n_segments": len(bm), "sd_segment": float(bm.std(ddof=1)),
               "acf1_segment": float(pd.Series(bm).autocorr(1)), "mean_d": float(d.mean()), "sd_segment_d": float(bd.std(ddof=1)),
               "acf1_segment_d": float(pd.Series(bd).autocorr(1)),
               "by_year_ic": {str(y): float(g.mean()) for y, g in tab["ic_ens"].groupby(tab.index.year)}}
        nv = pd.read_csv(OUT / f"M1_history_nav_{c['horizon']}.csv")
        ex = nv["excess_net"].to_numpy()
        ser["nav"] = {"n_segments": len(ex), "mean_excess": float(ex.mean()), "sd_excess": float(ex.std(ddof=1)),
                      "share_negative": float((ex < 0).mean()), "ir_per_segment": float(ex.mean() / ex.std(ddof=1)),
                      "veto_line": {str(k): veto_line(k, c) for k in c["looks"]},
                      "share_windows_below_veto": {str(k): float((np.convolve(ex, np.ones(k), "valid") < veto_line(k, c)).mean())
                                                    for k in c["looks"] if k <= len(ex)}}
        # 功效（解析）：单次检验，边界取最后一个看点的 z，功效 80%
        sig, z1 = c["sigma_segment"], float(c["z_look"][str(max(c["looks"]))])
        ser["segments_needed"] = {
            "ic_gt0_if_true_research": float(((z1 + 0.8416) * sig / c["theta_R"]) ** 2),
            "ic_gt0_if_true_half": float(((z1 + 0.8416) * sig / (0.5 * c["theta_R"])) ** 2),
            "ic_below_BE_if_true_0": float(((1.645 + 0.8416) * sig / c["theta_BE"]) ** 2),
            "d_gt0_if_true_research": float(((z1 + 0.8416) * c["sigma_segment_d"] / d.mean()) ** 2),
            "net_excess_gt0_if_true_research": float(((z1 + 0.8416) / (ex.mean() / ex.std(ddof=1))) ** 2)}
        res[name] = {"history": ser}
        n_weeks = max(c["looks"]) * size
        paths = _block_paths(ic - ic.mean(), n_weeks, block, n_sim, rng)
        oc = {}
        levels = {**{k: v * c["theta_R"] for k, v in OC_LEVELS.items()}, "盈亏平衡": c["theta_BE"]}
        for lv, th in levels.items():
            state = paths + th
            by, first_act, first_cont = {}, np.zeros(n_sim, dtype=int), np.zeros(n_sim, dtype=int)
            for k in c["looks"]:
                seg = state[:, :k * size].reshape(n_sim, k, size).mean(axis=2)
                m, s = seg.mean(axis=1), seg.std(axis=1, ddof=1)
                v = np.array([classify_look(float(a), float(b), k, c) for a, b in zip(m, s, strict=True)])
                by[str(k)] = {x: float((v == x).mean()) for x in tiers}
                first_act[(first_act == 0) & np.isin(v, ("降级", "下线"))] = k
                first_cont[(first_cont == 0) & (v == "继续")] = k
            oc[lv] = {"theta": float(th), "by_look": by, "ever_downgrade_or_retire": float((first_act > 0).mean()),
                      "ever_continue": float((first_cont > 0).mean())}
        res[name]["operating_characteristics"] = oc
        win = {}                                      # 研究期连续窗口：规则放回历史上的真实路径
        for k in c["looks"]:
            need = k * size
            if need > len(ic):
                continue
            vs = []
            for st in range(0, len(ic) - need + 1, size):
                seg = ic[st:st + need].reshape(k, size).mean(axis=1)
                vs.append(classify_look(float(seg.mean()), float(seg.std(ddof=1)), k, c))
            win[str(k)] = {"n_windows": len(vs), **{x: vs.count(x) for x in tiers}}
        res[name]["history_windows"] = win
        print(name, json.dumps(ser, ensure_ascii=False), flush=True)
        print(" windows", json.dumps(win, ensure_ascii=False), flush=True)
        for lv, o in oc.items():
            print(" ", lv, round(o["theta"], 4), "ever_act", round(o["ever_downgrade_or_retire"], 4), "ever_cont", round(o["ever_continue"], 4),
                  json.dumps({k: {t[:1]: round(p, 3) for t, p in x.items()} for k, x in o["by_look"].items()}, ensure_ascii=False), flush=True)
    (OUT / "M1_history_summary.json").write_text(json.dumps(res, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["ic", "nav", "constants", "oc"])
    ap.add_argument("--root", type=Path, default=Path("/home/lenovo/projects/quantmind"))
    a = ap.parse_args()
    {"ic": cmd_ic, "nav": cmd_nav, "constants": cmd_constants, "oc": cmd_oc}[a.cmd](a.root)


if __name__ == "__main__":
    main()
