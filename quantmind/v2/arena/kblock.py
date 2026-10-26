"""quantmind.v2.arena.kblock — K 块（C1–C4）的确认性推断，按 V2-G2 登记后改动 5（外部统计审稿 2026-10-26，揭盲前锁定）.

判定规则（卡里"改动 5 的实现细则"逐条写明，先于任何 K 块结果提交）：
1. 每档 d_t = 同相位日净收益差（X1 − X0）在 4 个相位都在运行的日子上逐日平均；θ = 252 × mean(d_t)。
2. 主判定：块长 20、B = 50,000、种子 0 的中心化单侧 p；Holm（m = 4，失效的档 p 记 1）控制 FWER ≤ 5%。
3. 通过 Holm 的档再看执行稳健性（5 种情形，未校正单侧 p，阈值 0.05）：
   - "前一日成交量限额"不成立 → 改写为"无法进行可靠确认性推断"（结论依赖已知的执行时点问题）；
   - 其余 4 种（滑点 × 1.5 / × 2、退出卖单晚 1 天、参与率 2.5%）任何一种不成立 → 加注"对成本 / 执行假设敏感"；
   - 块长 10 / 40 / 60 / Politis–White 下按同样的 Holm 有任何一种不通过 → 加注"对块长敏感"。
4. 没通过 Holm：写"未检测到正向差异"，并写明双侧 95% 区间（展示用）的上沿是否 ≥ 年化 1pp（"仍包含有经济意义的正效应"）。
   点估计为负只如实描述，不做"检测到负向"的判定。
5. 失效（§7：运行缺失 / 会计核对不通过；共同日 < 750 的覆盖完整性门槛）→ "无法进行可靠确认性推断"。
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from quantmind.v2.arena import store
from quantmind.v2.arena.inference import (
    ANN,
    B_MAIN,
    BLOCK_MAIN,
    BLOCKS_SENS,
    SEED,
    holm,
    mde,
    one_sided,
    politis_white_block,
    romano_wolf,
    simulated_power,
)
from quantmind.v2.arena.matrix import CONFIRMATORY, ArenaConfig

MIN_COMMON_DAYS = 750            # 覆盖完整性门槛（不是功效依据）
ECON = 0.01                      # 有经济意义的正效应：年化 1 个百分点
ROBUST_P = 0.05
ROBUST = {
    "slipx15": {"label": "滑点 × 1.5", "exec_opts": {"slip_mult": 1.5}},
    "slipx20": {"label": "滑点 × 2", "exec_opts": {"slip_mult": 2.0}},
    "exitdelay1": {"label": "退出卖单晚 1 个交易日", "exec_opts": {"exit_sell_delay": 1}},
    "part25": {"label": "参与率上限 2.5%", "sim_overrides": {"participation": 0.025}},
    "prevvol": {"label": "参与率用前一日成交量", "exec_opts": {"prev_day_volume": True}},
}
TIMING_SCENARIO = "prevvol"
DECISION_RULES = __doc__.split("判定规则", 1)[1].strip()


def k_keys(c: dict) -> dict[str, list[str]]:
    return {arm: [ArenaConfig(c["window"], c["style"], arm, c["aum"], c["n"], c["step"], p, c["boards"]).key
                  for p in c["phases"]] for arm in (c["treatment"], c["control"])}


def _navf(path) -> pd.DataFrame:
    f = pd.read_parquet(path)
    f.index = pd.to_datetime(f.index)
    return f


def panel(treat: list[pd.DataFrame], ctrl: list[pd.DataFrame], aum: float) -> dict:
    """4 个相位的两臂 nav（equity / cash）→ 共同日上的 d_t、各相位日差、两臂日收益与共同样本信息。"""
    def ret(f):
        e = f["equity"].astype(float)
        return e / e.shift().fillna(aum) - 1
    rt, rc = [ret(f) for f in treat], [ret(f) for f in ctrl]
    diffs = [(a - b).dropna() for a, b in zip(rt, rc, strict=True)]
    common = diffs[0].index
    for x in diffs[1:]:
        common = common.intersection(x.index)
    common = common[common >= max(x.index[0] for x in diffs)].sort_values()
    D = pd.DataFrame({f"p{i}": x.reindex(common) for i, x in enumerate(diffs)})
    first = min(x.index[0] for x in diffs)
    return {"d": D.mean(axis=1), "D": D, "rt": [r.reindex(common) for r in rt], "rc": [r.reindex(common) for r in rc],
            "cash_t": [(f["cash"] / f["equity"]).reindex(common) for f in treat],
            "cash_c": [(f["cash"] / f["equity"]).reindex(common) for f in ctrl],
            "common": common, "excluded_initial_days": int((diffs[0].index < common[0]).sum()) if len(common) else None,
            "first_any": str(first.date())}


def estimands(P: dict) -> dict:
    """§5.4：配对（同相位）后 4 个相位平均的年化复利收益差、终值财富差（每 1 元起始资金）、最大回撤差、平均现金 / 股票仓位差。
    口径说明（Judge P3.2 S3）：这里的年化复利用共同日上的 n 个日收益，年数 = n / 252；§4 的账户指标用 nav 点数，
    年数 = (天数 − 1) / 252。两者对应的样本不同（共同日 vs 各账户自己的全窗口），1,123 天时年数定义的差别 < 0.1%。
    G3 已存档的数字按这里的口径，不改。"""
    n = len(P["common"])
    out = {"cagr_diff": [], "terminal_wealth_diff": [], "max_drawdown_diff": [], "avg_cash_diff": []}
    for rt, rc, ct, cc in zip(P["rt"], P["rc"], P["cash_t"], P["cash_c"], strict=True):
        wt, wc = (1 + rt).cumprod(), (1 + rc).cumprod()
        out["cagr_diff"].append(float(wt.iloc[-1] ** (ANN / n) - wc.iloc[-1] ** (ANN / n)))
        out["terminal_wealth_diff"].append(float(wt.iloc[-1] - wc.iloc[-1]))
        out["max_drawdown_diff"].append(float((wt / wt.cummax() - 1).min() - (wc / wc.cummax() - 1).min()))
        out["avg_cash_diff"].append(float(ct.mean() - cc.mean()))
    res = {f"{k}_by_phase": v for k, v in out.items()} | {k: float(np.mean(v)) for k, v in out.items()}
    res["avg_stock_position_diff"] = -res["avg_cash_diff"]
    return res


def diagnostics(P: dict, mkt: pd.Series | None, freeze: pd.Timestamp) -> dict:
    d, D = P["d"], P["D"]
    out = {"common_start": str(P["common"][0].date()), "common_end": str(P["common"][-1].date()),
           "n_days": int(len(d)), "excluded_initial_days": P["excluded_initial_days"], "first_day_any_phase": P["first_any"],
           "autocorr": {str(k): float(d.autocorr(k)) for k in range(1, 6)}}
    cm = D.corr().to_numpy()
    off = cm[~np.eye(len(cm), dtype=bool)]
    out["cross_phase_corr"] = {"mean": float(off.mean()), "min": float(off.min()), "max": float(off.max())}
    yr = d.groupby(d.index.year)
    out["by_year"] = {str(y): {"theta": float(g.mean() * ANN), "n_days": int(len(g))} for y, g in yr}
    h = len(d) // 2
    out["halves"] = {"first": {"theta": float(d.iloc[:h].mean() * ANN), "from": str(d.index[0].date()), "n_days": h},
                     "second": {"theta": float(d.iloc[h:].mean() * ANN), "from": str(d.index[h].date()), "n_days": len(d) - h}}
    pre, post = d[d.index <= freeze], d[d.index > freeze]
    out["score_source_switch"] = {"freeze": str(freeze.date()), "theta_before": float(pre.mean() * ANN) if len(pre) else None,
                                  "n_before": int(len(pre)), "theta_after": float(post.mean() * ANN) if len(post) else None,
                                  "n_after": int(len(post)), "note": "连续性检查，只描述，不单独做显著性"}
    if mkt is not None:
        m = mkt.reindex(d.index)
        ok = m.notna()
        x, y = m[ok].to_numpy(), d[ok].to_numpy()
        slope, icpt = np.polyfit(x, y, 1)
        resid = y - (slope * x + icpt)
        out["d_on_csi1000"] = {"slope": float(slope), "intercept_ann": float(icpt * ANN),
                               "r2": float(1 - resid.var() / y.var()) if y.var() > 0 else None, "n": int(ok.sum())}
        bt = [float(np.polyfit(x, r.reindex(d.index)[ok].to_numpy(), 1)[0]) for r in P["rt"]]
        bc = [float(np.polyfit(x, r.reindex(d.index)[ok].to_numpy(), 1)[0]) for r in P["rc"]]
        out["beta_csi1000"] = {"treatment": float(np.mean(bt)), "control": float(np.mean(bc)),
                               "diff": float(np.mean(bt) - np.mean(bc)), "diff_by_phase": [a - b for a, b in zip(bt, bc, strict=True)]}
    return out


def analyze(batch: str, runs: pd.DataFrame, *, mkt: pd.Series | None = None, freeze: pd.Timestamp | None = None,
            n_boot: int = B_MAIN, power_reps: int = 400, min_days: int = MIN_COMMON_DAYS) -> dict:
    """K 块全部推断。runs = report.load_runs(batch)；mkt = 中证 1000 日收益；freeze = 打分来源切换日。"""
    mdir = store._dir("matrix", batch)
    tiers, series, p20 = [], {}, {}
    for c in CONFIRMATORY:
        keys = k_keys(c)
        allk = [k for ks in keys.values() for k in ks]
        res = {"id": c["id"], "tier": c["tier"], "aum": c["aum"], "spec": c, "keys": keys}
        missing = [k for k in allk if k not in runs.index]
        failed = [k for k in allk if k in runs.index and not runs.loc[k, "checks_passed"]]
        if missing or failed:
            res |= {"valid": False, "invalid_reason": {"missing_runs": missing, "accounting_failed": failed}}
            tiers.append(res)
            p20[c["id"]] = 1.0
            continue
        P = panel([_navf(mdir / k / "nav.parquet") for k in keys["X1"]], [_navf(mdir / k / "nav.parquet") for k in keys["X0"]],
                  float(c["aum"]))
        if len(P["d"]) < min_days:
            res |= {"valid": False, "invalid_reason": f"4 个相位共同的日子只有 {len(P['d'])} 个（覆盖完整性门槛 {min_days}）"}
            tiers.append(res)
            p20[c["id"]] = 1.0
            continue
        main = one_sided(P["d"].to_numpy(), BLOCK_MAIN, n_boot, SEED)
        pw = politis_white_block(P["d"].to_numpy())
        sens = {str(b): one_sided(P["d"].to_numpy(), b, n_boot, SEED) for b in BLOCKS_SENS}
        sens["politis_white"] = one_sided(P["d"].to_numpy(), int(round(pw)), n_boot, SEED) | {"pw_block_raw": pw}
        res |= {"valid": True, "main": main, "block_sensitivity": sens, "estimands": estimands(P),
                "diagnostics": diagnostics(P, mkt, freeze) if freeze is not None else None,
                "mde": {"alpha_0.05": mde(main["se_boot"], 0.05), "alpha_0.0125": mde(main["se_boot"], 0.0125)},
                "power": simulated_power(P["d"].to_numpy(), reps=power_reps),
                "arms": {arm: {"exit_signals_by_phase": [int(runs.loc[k, "exit_signals"] or 0) for k in keys[arm]],
                               "exit_blocked_by_phase": [int(runs.loc[k, "exit_blocked"] or 0) for k in keys[arm]]}
                         for arm in keys},
                "cum_diff": P["d"].cumsum()}
        series[c["id"]] = P["d"]
        p20[c["id"]] = main["p_one_sided"]
        tiers.append(res)
    H = holm(p20)
    holm_by_block = {}
    for b in [str(x) for x in BLOCKS_SENS] + ["politis_white"]:
        pb = {t["id"]: (t["block_sensitivity"][b]["p_one_sided"] if t.get("valid") else 1.0) for t in tiers}
        holm_by_block[b] = holm(pb)
    rw = romano_wolf(pd.DataFrame(series).dropna(), BLOCK_MAIN, n_boot, SEED) if len(series) >= 2 else None
    robust = robustness(batch, tiers, n_boot)
    for t in tiers:
        t["holm"] = H[t["id"]]
        t |= decide(t, H, holm_by_block, robust.get(t["id"], {}))
    return {"rules": DECISION_RULES, "holm": H, "holm_by_block": holm_by_block, "romano_wolf": rw, "robustness": robust,
            "tiers": tiers, "positioning": POSITIONING}


POSITIONING = ("K 块是“预先锁定分析方案的历史增量检验”，不是独立样本的确认。ENS 的方法、主 N、每 4 期调仓与 4 个相位、2N 缓冲、"
               "floor + skip 在登记前都受过这段历史表现的影响；X1 的参数没有在这段数据上调过。四档资金同时改变了 N 和可交易板块，"
               "只能称“四套预设配置下的增量效应”，不能解释为资金规模的因果。2026-10-23 之后的数据留作独立验证集（不重新选参数）。"
               "θ 是年化净简单日收益差，它的区间不是 CAGR 或终值的区间。")


def robustness(batch: str, tiers: list[dict], n_boot: int) -> dict:
    """K 块 32 次运行在 5 种执行情形下另跑的结果（run_arena.py --robust <批次> 写在 robust/<批次>/<情形>__<key>/）。"""
    out = {}
    for t in tiers:
        if not t.get("valid"):
            continue
        r = {}
        for s, spec in ROBUST.items():
            d = store._dir("robust", batch)
            paths = {arm: [d / f"{s}__{k}" / "nav.parquet" for k in ks] for arm, ks in t["keys"].items()}
            if not all(p.exists() for ps in paths.values() for p in ps):
                r[s] = {"label": spec["label"], "status": "未运行"}
                continue
            ok = all(json.loads((p.parent / "summary.json").read_text(encoding="utf-8")).get("checks", {}).get("passed")
                     for ps in paths.values() for p in ps)
            P = panel([_navf(p) for p in paths["X1"]], [_navf(p) for p in paths["X0"]], float(t["aum"]))
            r[s] = {"label": spec["label"], "status": "ok" if ok else "会计核对不通过",
                    "test": one_sided(P["d"].to_numpy(), BLOCK_MAIN, n_boot, SEED), "estimands": estimands(P)}
        out[t["id"]] = r
    return out


def decide(t: dict, H: dict, hb: dict, rob: dict) -> dict:
    tier = t["tier"]
    if not t.get("valid"):
        return {"status": "无法进行可靠确认性推断", "conclusion": f"无法进行可靠确认性推断（{tier}）：{t['invalid_reason']}"}
    th, ci = t["main"]["theta"], t["main"]["ci95"]
    if not H[t["id"]]["reject"]:
        econ = "区间仍包含有经济意义的正效应（上沿 ≥ 年化 1pp）" if ci[1] >= ECON else "区间不包含年化 1pp 以上的正效应"
        neg = "；点估计为负（没有登记负向检验，不做负向判定）" if th < 0 else ""
        return {"status": "未检测到正向差异", "conclusion": f"未检测到正向差异（{tier}）：{econ}{neg}"}
    tim = rob.get(TIMING_SCENARIO, {})
    if tim.get("status") != "ok":
        return {"status": "检测到正向差异（执行稳健性未完成）",
                "conclusion": f"检测到正向差异（{tier}），但“{ROBUST[TIMING_SCENARIO]['label']}”的核对没有完成，暂不作最终结论"}
    if tim["test"]["p_one_sided"] > ROBUST_P:
        return {"status": "无法进行可靠确认性推断",
                "conclusion": f"无法进行可靠确认性推断（{tier}）：原始模型下通过 Holm，但参与率改用前一日成交量后不成立"
                              f"（结论依赖已知的执行时点问题）"}
    notes = []
    weak = [ROBUST[s]["label"] for s, v in rob.items() if s != TIMING_SCENARIO
            and (v.get("status") != "ok" or v["test"]["p_one_sided"] > ROBUST_P)]
    if weak:
        notes.append(f"对成本 / 执行假设敏感（{'、'.join(weak)}）")
    blk = [b for b, h in hb.items() if not h[t["id"]]["reject"]]
    if blk:
        notes.append(f"对块长敏感（{'、'.join(blk)} 下不通过 Holm）")
    eff = t["estimands"]
    return {"status": "检测到正向差异",
            "conclusion": f"检测到正向差异（{tier}）：θ = 年化 {th * 100:+.2f}pp（简单日收益差），年化复利收益差 "
                          f"{eff['cagr_diff'] * 100:+.2f}pp" + (f"；{'；'.join(notes)}" if notes else "")}
