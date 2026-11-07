"""匹配对照 CAR、行业调整 CAR、聚类自助、Holm、档位、功效（预登记 §5–§8）.

- 匹配：g 的研究池里同行业、无否决、d0 有成交的股票，按 (z(ln 总市值), z(60 日动量)) 欧氏距离取最近 k 只；
  同行业候选少于 min_industry_candidates 或行业为空时在整个池里匹配（match_scope = pool）；
- 行业调整：同行业池（无否决、d0 有成交）等权均值；成员少于 5 只用整个池；
- 推断：按事件月聚类自助（有放回抽月份），百分位区间，双侧 p 以 0 为中心平移；
- 多重检验：合并样本 6 规则 × 4 窗口 Holm；
- 档位：只看 20 日匹配对照 CAR。
"""
from __future__ import annotations

import time

import numpy as np
import pandas as pd
from scipy import stats as sps

from quantmind.v2.veto_study.data import Market
from quantmind.v2.veto_study.events import RULES
from quantmind.v2.veto_study.returns import forward_returns, past_return


# ---------------------------------------------------------------- 样本接市场
def attach_market(ev: pd.DataFrame, m: Market, limits: pd.DataFrame | None) -> pd.DataFrame:
    """事件表接上价格宽表的行列号、d0 是否有成交、d0 收盘是否封跌停。"""
    ev = ev.copy()
    ev["i"] = [m.pos.get(pd.Timestamp(d), -1) for d in ev["d0"]]
    ev["j"] = ev["ts_code"].map(m.col).fillna(-1).astype(int)
    ok = (ev["i"] >= 0) & (ev["j"] >= 0)
    ev["has_price_row"] = ok
    ii = ev["i"].where(ok, 0).to_numpy()
    jj = ev["j"].where(ok, 0).to_numpy()
    ev["traded_d0"] = np.where(ok, m.traded[ii, jj], False)
    ev["close_d0"] = np.where(ok, m.close[ii, jj], np.nan)
    ev["limit_down_d0"] = False
    if limits is not None and len(limits):
        lim = limits.set_index(["trade_date", "ts_code"])["down_limit"]
        key = pd.MultiIndex.from_arrays([pd.to_datetime(ev["d0"]), ev["ts_code"]])
        dl = lim.reindex(key).to_numpy(dtype=float)
        ev["limit_down_d0"] = np.isfinite(dl) & (ev["close_d0"].to_numpy() <= dl + 1e-9)
    return ev


def segment_of(d0: pd.Series, const: dict) -> pd.Series:
    out = pd.Series("", index=d0.index, dtype=object)
    for name in ("dev", "holdout"):
        lo, hi = pd.Timestamp(const[name][0]), pd.Timestamp(const[name][1])
        out[(d0 >= lo) & (d0 <= hi)] = name
    return out


# ---------------------------------------------------------------- CAR
def compute_car(sample: pd.DataFrame, m: Market, scores: dict, const: dict, log=print) -> pd.DataFrame:
    """主样本（in_pool、traded_d0、有价格行）逐事件：自身收益、行业池均值、匹配对照均值、CAR、公告反应。"""
    W = [int(h) for h in const["windows_td"]]
    mc = const["match"]
    k, mom_td, min_ctrl, min_ind = int(mc["k"]), int(mc["mom_td"]), int(mc["min_controls"]), int(mc["min_industry_candidates"])
    rx = int(const["reaction_window_td"])
    rows = []
    t0 = time.time()
    groups = sample.groupby(["g", "d0"], sort=True)
    for (g, d0), sub in groups:
        sc = scores[pd.Timestamp(g)]
        i = m.pos[pd.Timestamp(d0)]
        pool = sc.index[sc["in_pool"].astype(bool) & ~sc["veto"].astype(bool)]
        pj = pool.map(m.col)
        okj = pj.notna()
        pool, pj = pool[okj], pj[okj].astype(int).to_numpy()
        tr = m.traded[i, pj]
        pool, pj = pool[tr], pj[tr]
        ii = np.full(len(pj), i)
        R = {h: forward_returns(m, ii, pj, h)[0] for h in W}
        size = np.log(m.total_mv[i, pj])
        mom = past_return(m, ii, pj, mom_td)
        rea = past_return(m, ii, pj, rx)
        zok = np.isfinite(size) & np.isfinite(mom)
        zs = (size - np.nanmean(size[zok])) / (np.nanstd(size[zok]) + 1e-12) if zok.sum() > 1 else np.full(len(pj), np.nan)
        zm = (mom - np.nanmean(mom[zok])) / (np.nanstd(mom[zok]) + 1e-12) if zok.sum() > 1 else np.full(len(pj), np.nan)
        ind = sc["industry_sw_l1"].reindex(pool).to_numpy(dtype=object)
        pool_arr = np.asarray(pool)
        for e in sub.itertuples():
            j = int(e.j)
            own = {h: forward_returns(m, np.array([i]), np.array([j]), h) for h in W}
            own_nan = {h: forward_returns(m, np.array([i]), np.array([j]), h, suspension="nan")[0][0] for h in W}
            row = {"rule": e.rule, "ts_code": e.ts_code, "d0": pd.Timestamp(d0), "g": pd.Timestamp(g), "i": i, "j": j,
                   "industry_sw_l1": e.industry_sw_l1, "already_vetoed_other": bool(e.already_vetoed_other),
                   "multi_rule": bool(e.multi_rule), "limit_down_d0": bool(e.limit_down_d0), "n_records": int(e.n_records),
                   "evidence": e.evidence, "segment": e.segment, "event_month": pd.Timestamp(d0).strftime("%Y-%m")}
            self_mask = pool_arr != e.ts_code
            same_ind = self_mask & (ind == e.industry_sw_l1) if isinstance(e.industry_sw_l1, str) else np.zeros(len(pj), dtype=bool)
            if same_ind.sum() >= min_ind:
                members, ind_scope = same_ind, "industry"
            else:
                members, ind_scope = self_mask, "pool"
            cand = members & zok
            if cand.sum() < min_ind:
                cand = self_mask & zok
                match_scope = "pool"
            else:
                match_scope = ind_scope
            zs_e = (np.log(m.total_mv[i, j]) - np.nanmean(size[zok])) / (np.nanstd(size[zok]) + 1e-12)
            zm_e = (past_return(m, np.array([i]), np.array([j]), mom_td)[0] - np.nanmean(mom[zok])) / (np.nanstd(mom[zok]) + 1e-12)
            if np.isfinite(zs_e) and np.isfinite(zm_e) and cand.sum() > 0:
                d = np.where(cand, np.sqrt((zs - zs_e) ** 2 + (zm - zm_e) ** 2), np.inf)
                order = np.argsort(d, kind="stable")[: min(k, int(cand.sum()))]
                ctrl = order[np.isfinite(d[order])]
            else:
                ctrl = np.array([], dtype=int)
            row.update({"ind_scope": ind_scope, "match_scope": match_scope, "n_ind_members": int(members.sum()),
                        "n_match": int(len(ctrl)), "controls": ";".join(pool_arr[ctrl]) if len(ctrl) else "",
                        "z_size": zs_e, "z_mom": zm_e, "mom60": past_return(m, np.array([i]), np.array([j]), mom_td)[0],
                        "log_total_mv": float(np.log(m.total_mv[i, j])) if np.isfinite(m.total_mv[i, j]) else np.nan})
            rea_e = past_return(m, np.array([i]), np.array([j]), rx)[0]
            rea_ind = np.nanmean(rea[members]) if members.sum() and np.isfinite(rea[members]).any() else np.nan
            row["reaction"] = rea_e
            row["reaction_ind"] = rea_e - rea_ind
            for h in W:
                r, fl = own[h]
                r = float(r[0])
                rm = R[h][members]
                ind_mean = float(np.nanmean(rm)) if np.isfinite(rm).any() else np.nan
                rc = R[h][ctrl] if len(ctrl) else np.array([])
                n_c = int(np.isfinite(rc).sum())
                match_mean = float(np.nanmean(rc)) if n_c >= min_ctrl else np.nan
                row.update({f"r_{h}": r, f"r_nan_{h}": float(own_nan[h]), f"ind_{h}": ind_mean, f"match_{h}": match_mean,
                            f"n_match_{h}": n_c, f"car_ind_{h}": r - ind_mean, f"car_match_{h}": r - match_mean,
                            f"car_match_nan_{h}": float(own_nan[h]) - match_mean,
                            f"exit_ffilled_{h}": bool(fl["exit_ffilled"][0]), f"delisted_{h}": bool(fl["delisted"][0]),
                            f"mature_{h}": bool(fl["mature"][0])})
            rows.append(row)
    log(f"[car] {len(rows)} events, {groups.ngroups} (g, d0) groups, {time.time() - t0:.0f}s")
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- 统计
def cluster_bootstrap(x: np.ndarray, clusters: np.ndarray, n: int, seed: int) -> dict:
    """按簇有放回重抽，返回均值的自助分布摘要（百分位区间、以 0 为中心的双侧 p）。"""
    x = np.asarray(x, dtype=float)
    ok = np.isfinite(x)
    x, clusters = x[ok], np.asarray(clusters)[ok]
    if len(x) == 0:
        return {"n": 0}
    m = float(x.mean())
    codes, uniq = pd.factorize(clusters)
    C = len(uniq)
    sums = np.bincount(codes, weights=x, minlength=C)
    cnts = np.bincount(codes, minlength=C).astype(float)
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, C, size=(n, C))
    bm = sums[idx].sum(axis=1) / cnts[idx].sum(axis=1)
    d = bm - m
    lo, hi = np.percentile(bm, [2.5, 97.5])
    p_hi = (np.sum(d >= m) + 1) / (n + 1)
    p_lo = (np.sum(d <= m) + 1) / (n + 1)
    p = float(min(1.0, 2 * min(p_hi, p_lo)))
    return {"n": int(len(x)), "n_clusters": int(C), "mean": m, "ci_lo": float(lo), "ci_hi": float(hi), "p_boot": p,
            "se_boot": float(bm.std(ddof=1))}


def rule_window_stats(x: pd.Series, clusters: pd.Series, const: dict) -> dict:
    b = const["bootstrap"]
    v = pd.to_numeric(x, errors="coerce").to_numpy(dtype=float)
    ok = np.isfinite(v)
    out = cluster_bootstrap(v, clusters.to_numpy(), int(b["n"]), int(b["seed"]))
    if out["n"] == 0:
        return out
    vv = v[ok]
    out["median"] = float(np.median(vv))
    out["share_neg"] = float((vv < 0).mean())
    out["sd"] = float(vv.std(ddof=1)) if len(vv) > 1 else np.nan
    if len(vv) > 1:
        t = sps.ttest_1samp(vv, 0.0)
        out["t_naive"], out["p_naive"] = float(t.statistic), float(t.pvalue)
        try:
            out["p_wilcoxon"] = float(sps.wilcoxon(vv, zero_method="wilcox").pvalue) if (vv != 0).any() else np.nan
        except ValueError:
            out["p_wilcoxon"] = np.nan
    return out


VARIANTS = {
    "match": ("car_match_{h}", None),                           # 主：匹配对照
    "ind": ("car_ind_{h}", None),                               # 辅：行业调整
    "match_susp_nan": ("car_match_nan_{h}", None),              # 敏感性：停牌记缺失
    "match_no_limit_down": ("car_match_{h}", "limit_down_d0"),  # 敏感性：去掉 d0 封跌停
    "match_no_other_veto": ("car_match_{h}", "already_vetoed_other"),  # 敏感性：去掉已被其它规则否决
}


def stats_table(car: pd.DataFrame, const: dict, variants: dict | None = None) -> dict:
    W = [int(h) for h in const["windows_td"]]
    variants = variants or VARIANTS
    out = {}
    for name, (tmpl, excl) in variants.items():
        out[name] = {}
        for r in RULES:
            x = car[car["rule"] == r]
            if excl:
                x = x[~x[excl].astype(bool)]
            out[name][r] = {}
            for h in W:
                out[name][r][str(h)] = rule_window_stats(x[tmpl.format(h=h)], x["event_month"], const) if len(x) else {"n": 0}
    rx = car.groupby("rule")["reaction_ind"].agg(["count", "mean", "median"])
    out["reaction_ind"] = {r: {"n": int(rx.loc[r, "count"]), "mean": float(rx.loc[r, "mean"]), "median": float(rx.loc[r, "median"])}
                           for r in rx.index}
    return out


def holm(pvals: dict) -> dict:
    """pvals: {key: p} → {key: p_holm}。"""
    items = [(k, p) for k, p in pvals.items() if p is not None and np.isfinite(p)]
    mtot = len(items)
    items.sort(key=lambda kv: kv[1])
    adj, run = {}, 0.0
    for r, (k, p) in enumerate(items):
        run = max(run, (mtot - r) * p)
        adj[k] = float(min(1.0, run))
    for k in pvals:
        adj.setdefault(k, np.nan)
    return adj


def power_table(car: pd.DataFrame, const: dict) -> dict:
    pw = const["power"]
    h = int(const["primary_window_td"])
    z = sps.norm.ppf(1 - const["alpha_fwer"] / (2 * int(const["holm_family_size"]))) + sps.norm.ppf(float(pw["target"]))
    out = {"z_sum": float(z), "sigma_assumed": pw["sigma_assumed_20d"], "mde_floor": pw["mde_floor"],
           "n_min_assumed": float((z * pw["sigma_assumed_20d"] / pw["mde_floor"]) ** 2), "rules": {}}
    for r in RULES:
        v = pd.to_numeric(car.loc[car["rule"] == r, f"car_match_{h}"], errors="coerce").dropna()
        n = int(len(v))
        sigma = float(v.std(ddof=1)) if n > 1 else np.nan
        out["rules"][r] = {"n": n, "sigma_measured": sigma,
                           "mde_at_n": float(z * sigma / np.sqrt(n)) if n > 1 else np.nan,
                           "n_min_measured": float((z * sigma / pw["mde_floor"]) ** 2) if n > 1 else np.nan,
                           "n_min_assumed": out["n_min_assumed"]}
        out["rules"][r]["a_priori_undecidable"] = bool(n < out["rules"][r]["n_min_measured"]) if n > 1 else True
    return out


def relabel_tier(tier: str, n: int, mean: float, notes: list[str]) -> str:
    """档位的最终措辞（只改字符串，不改任何数字）。
    1. 预登记 §7 原文"不写'规则有用'"：先验判不了（N < N_min）而 p_H < 0.05 的规则，不写"有用 / 有害（仅限本样本）"，
       写"判不了（事件数不够）；在这 N 个事件里 ±x%"；
    2. 两段 20 日点估计符号相反而档位是"无用 / 判不了"的规则：附录 A 的澄清口径和 §7 原文口径（判不了（两段不一致））并列写出，
       原文优先、两种都写——附录 A 的澄清在任何收益计算之前提交，但 §3 只允许附录放计数，澄清超出了附录的权限。
    这段措辞是在 r2 的 verdict.json 生成之后、评审之后改的（结果文档第 8 节）；对已有 JSON 用 scripts 的 relabel 子命令套用同一函数。"""
    for old in ("有用（仅限本样本，事件数不足）", "有害（仅限本样本，事件数不足）"):
        if tier.startswith(old):
            return f"判不了（事件数不够）；在这 {n} 个事件里 {mean:+.1%}" + tier[len(old):]
    if any("两段 20 日点估计符号相反" in x for x in notes):
        for base in ("无用", "判不了"):
            if tier.startswith(base) and not tier.startswith("判不了（"):
                return f"{base}（附录 A 澄清口径）；原文口径：判不了（两段不一致）" + tier[len(base):]
    return tier


def verdict(car_all: pd.DataFrame, const: dict) -> dict:
    """合并样本：Holm 校正（主变体 24 个检验）、档位、两段一致性、辅变体稳健性。"""
    W = [int(h) for h in const["windows_td"]]
    hp = int(const["primary_window_td"])
    delta = float(const["delta_econ"])
    alpha = float(const["alpha_fwer"])
    st = stats_table(car_all, const)
    pv = {f"{r}|{h}": st["match"][r][str(h)].get("p_boot") for r in RULES for h in W}
    ph = holm(pv)
    pv_ind = {f"{r}|{h}": st["ind"][r][str(h)].get("p_boot") for r in RULES for h in W}
    ph_ind = holm(pv_ind)
    seg = {s: stats_table(car_all[car_all["segment"] == s], const, {"match": VARIANTS["match"]}) for s in ("dev", "holdout")}
    pw = power_table(car_all, const)
    out = {"holm_family_size": len([p for p in pv.values() if p is not None and np.isfinite(p)]), "p_holm_match": ph,
           "p_holm_ind": ph_ind, "rules": {}}
    for r in RULES:
        s = st["match"][r][str(hp)]
        n = s.get("n", 0)
        res = {"n": n, "mean": s.get("mean"), "ci": [s.get("ci_lo"), s.get("ci_hi")], "p_boot": s.get("p_boot"),
               "p_holm": ph.get(f"{r}|{hp}"), "n_clusters": s.get("n_clusters")}
        if n == 0:
            res["tier"] = "判不了"
            res["notes"] = ["没有事件"]
            out["rules"][r] = res
            continue
        m_, lo, hi, p = s["mean"], s["ci_lo"], s["ci_hi"], res["p_holm"]
        if p < alpha and m_ < 0:
            tier = "有用"
        elif p < alpha and m_ > 0:
            tier = "有害"
        elif p >= alpha and lo > -delta and hi < delta:
            tier = "无用"
        else:
            tier = "判不了"
        notes = []
        if tier in ("有用", "有害"):
            notes.append("有经济意义（|m| ≥ 1%）" if abs(m_) >= delta else "方向明确但效应小于 1%")
        # 两段一致性
        d_, h_ = seg["dev"]["match"][r][str(hp)], seg["holdout"]["match"][r][str(hp)]
        res["dev"] = {k: d_.get(k) for k in ("n", "mean", "ci_lo", "ci_hi", "p_boot")}
        res["holdout"] = {k: h_.get(k) for k in ("n", "mean", "ci_lo", "ci_hi", "p_boot")}
        if h_.get("n", 0) >= int(const["min_holdout_events_for_consistency"]) and d_.get("n", 0) > 0 \
                and np.sign(h_["mean"]) != np.sign(d_["mean"]):
            # 预登记附录（看收益前的澄清）：两段一致性只改写"有用 / 有害"；"无用 / 判不了"的符号本身就是噪声，只记一条说明
            if tier in ("有用", "有害"):
                tier = "判不了（两段不一致）"
            else:
                notes.append("两段 20 日点估计符号相反（效应接近 0 时符号本身是噪声）")
        elif h_.get("n", 0) < int(const["min_holdout_events_for_consistency"]):
            notes.append(f"留出段只有 {h_.get('n', 0)} 个事件（< {const['min_holdout_events_for_consistency']}），只描述")
        # 先验判不了
        pr = pw["rules"][r]
        if pr["a_priori_undecidable"]:
            notes.append(f"事件数 {n} < N_min {pr['n_min_measured']:.0f}（按实测 σ {pr['sigma_measured']:.3f}），判不了 3% 以内的效应")
            if tier in ("有用", "有害"):
                notes.append(f"p_H < 0.05 只说明在这 {n} 个事件里效应 {m_:+.3%}，不写'规则有用'")
                tier = f"{tier}（仅限本样本，事件数不足）"
        # 辅变体稳健性
        si = st["ind"][r][str(hp)]
        p_i = ph_ind.get(f"{r}|{hp}")
        if si.get("n", 0) and ((np.sign(si["mean"]) != np.sign(m_)) or (p < alpha and (p_i is None or si["p_boot"] > 0.2))
                              or (p_i is not None and p_i < alpha and s["p_boot"] > 0.2)):
            tier += "，不稳健（行业调整口径不一致）"
        if s.get("n_clusters", 0) < 10:
            notes.append(f"只有 {s.get('n_clusters')} 个事件月，自助区间不可靠")
        res["tier"] = relabel_tier(tier, n, m_, notes)
        res["notes"] = notes
        res["ind_20d"] = {k: si.get(k) for k in ("n", "mean", "ci_lo", "ci_hi", "p_boot")} | {"p_holm": p_i}
        out["rules"][r] = res
    out["stats_pooled"] = st
    out["stats_segments"] = seg
    out["power"] = pw
    return out
