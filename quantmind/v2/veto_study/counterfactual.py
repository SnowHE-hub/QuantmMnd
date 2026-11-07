"""组合层面的反事实（预登记 §9，只描述）：四维候选名单"有 / 无否决"各取前 N，比较 20 日收益.

候选条件照 premarket.yaml 的机械项：in_pool、四维至少 min_pillars 个有分、g 当天有成交、g 收盘没有封涨停；
按 composite_eqw 降序。不套 ENS 凯利过滤、不套已持仓、不套 exclude_st（否则 veto_st 没有增量）。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from quantmind.v2.veto_study.data import Market
from quantmind.v2.veto_study.events import RULES
from quantmind.v2.veto_study.returns import forward_returns


def run_counterfactual(m: Market, scores: dict, grid_dates: list[pd.Timestamp], limits: pd.DataFrame, const: dict,
                       log=print) -> tuple[pd.DataFrame, pd.DataFrame]:
    cf = const["counterfactual"]
    h = int(cf["horizon_td"])
    min_p = int(cf["min_pillars"])
    tops = [int(n) for n in cf["top_n"]]
    lim = limits.set_index(["trade_date", "ts_code"])["up_limit"] if len(limits) else pd.Series(dtype=float)
    rows, members = [], []
    for g in grid_dates:
        g = pd.Timestamp(g)
        if g not in m.pos or g not in scores:
            continue
        i = m.pos[g]
        sc = scores[g]
        x = sc[sc["in_pool"].astype(bool) & (sc["n_pillars"] >= min_p) & sc["composite_eqw"].notna()].copy()
        jj = x.index.map(m.col)
        ok = jj.notna()
        x, jj = x[ok], jj[ok].astype(int).to_numpy()
        tr = m.traded[i, jj]
        x, jj = x[tr], jj[tr]
        if len(lim):
            key = pd.MultiIndex.from_arrays([pd.Series([g] * len(x)), x.index])
            up = lim.reindex(key).to_numpy(dtype=float)
            close = m.close[i, jj]
            not_up = ~(np.isfinite(up) & (close >= up - 1e-9))
            x, jj = x[not_up], jj[not_up]
        x = x.assign(j=jj)
        x["r"] = forward_returns(m, np.full(len(x), i), x["j"].to_numpy(), h)[0]
        x = x.sort_values("composite_eqw", ascending=False, kind="mergesort")
        for N in tops:
            c_all = x.head(N)
            c_veto = x[~x["veto"].astype(bool)].head(N)
            removed = c_all[c_all["veto"].astype(bool)]
            replaced = c_veto[~c_veto.index.isin(c_all.index)]
            rec = {"g": g, "top_n": N, "n_candidates": int(len(x)), "n_removed": int(len(removed)), "n_replaced": int(len(replaced)),
                   "r_all": float(np.nanmean(c_all["r"])) if c_all["r"].notna().any() else np.nan,
                   "r_veto": float(np.nanmean(c_veto["r"])) if c_veto["r"].notna().any() else np.nan,
                   "r_removed": float(np.nanmean(removed["r"])) if removed["r"].notna().any() else np.nan,
                   "r_replaced": float(np.nanmean(replaced["r"])) if replaced["r"].notna().any() else np.nan}
            for r in RULES:
                # 空集合时 .map 返回 object 型空序列，被 pandas 当成列选择；显式转成布尔掩码
                mask = removed["veto_rules"].fillna("").astype(str).str.split(",").map(lambda s, r=r: r in s).astype(bool)
                hit = removed[mask.to_numpy()]
                sole = hit[(hit["veto_rules"].fillna("").astype(str) == r).to_numpy()]
                rec[f"n_{r}"] = int(len(hit))
                rec[f"r_{r}"] = float(np.nanmean(hit["r"])) if hit["r"].notna().any() else np.nan
                rec[f"n_sole_{r}"] = int(len(sole))
                rec[f"r_sole_{r}"] = float(np.nanmean(sole["r"])) if sole["r"].notna().any() else np.nan
            rows.append(rec)
            for t, rr in removed.iterrows():
                members.append({"g": g, "top_n": N, "ts_code": t, "kind": "removed", "veto_rules": rr["veto_rules"],
                                "composite_eqw": rr["composite_eqw"], "r": rr["r"]})
            for t, rr in replaced.iterrows():
                members.append({"g": g, "top_n": N, "ts_code": t, "kind": "replaced", "veto_rules": "",
                                "composite_eqw": rr["composite_eqw"], "r": rr["r"]})
    out = pd.DataFrame(rows)
    log(f"[counterfactual] {out['g'].nunique() if len(out) else 0} decision days")
    return out, pd.DataFrame(members)


def summarize_counterfactual(cf: pd.DataFrame, const: dict) -> dict:
    """按段 / 按年 / 合计：平均每期被挡掉只数、各组平均 20 日收益、少避开 = 被挡掉 − 顶上来。"""
    if cf.empty:
        return {}
    cf = cf.copy()
    cf["year"] = cf["g"].dt.year.astype(str)
    cf["segment"] = "other"
    for s in ("dev", "holdout"):
        lo, hi = pd.Timestamp(const[s][0]), pd.Timestamp(const[s][1])
        cf.loc[(cf["g"] >= lo) & (cf["g"] <= hi), "segment"] = s
    out = {}

    def block(x: pd.DataFrame) -> dict:
        d = {"n_dates": int(len(x)), "dates_with_removed": int((x["n_removed"] > 0).sum()),
             "mean_n_removed": float(x["n_removed"].mean()),
             "r_all": float(np.nanmean(x["r_all"])), "r_veto": float(np.nanmean(x["r_veto"])),
             "r_removed": float(np.nanmean(x["r_removed"])) if x["r_removed"].notna().any() else None,
             "r_replaced": float(np.nanmean(x["r_replaced"])) if x["r_replaced"].notna().any() else None}
        d["list_diff_veto_minus_all"] = d["r_veto"] - d["r_all"]
        d["removed_minus_replaced"] = (d["r_removed"] - d["r_replaced"]) if d["r_removed"] is not None and d["r_replaced"] is not None else None
        d["rules"] = {}
        for r in RULES:
            n = x[f"n_{r}"]
            rr = x[f"r_{r}"]
            d["rules"][r] = {"total_removed": int(n.sum()), "dates": int((n > 0).sum()),
                             "r_removed": float(np.nanmean(rr)) if rr.notna().any() else None,
                             "r_removed_minus_list": (float(np.nanmean(rr - x["r_veto"])) if rr.notna().any() else None),
                             "sole_total": int(x[f"n_sole_{r}"].sum()),
                             "r_sole_removed": float(np.nanmean(x[f"r_sole_{r}"])) if x[f"r_sole_{r}"].notna().any() else None}
        return d

    for N, xn in cf.groupby("top_n"):
        key = f"top{N}"
        out[key] = {"all": block(xn), "by_segment": {s: block(y) for s, y in xn.groupby("segment")},
                    "by_year": {y: block(z) for y, z in xn.groupby("year")}}
    return out
