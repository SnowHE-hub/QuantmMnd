"""quantmind.v2.arena.metrics — 每次运行的指标、按市场阶段分段、确认性比较的区间、近 20 日排行榜.

口径（预登记 V2-G2 §4）：
- 日收益 r_t = 总资产_t / 总资产_{t−1} − 1（第一天对本金）；年数 = (天数 − 1) / 252，与 sim_account.summarize 相同；
- 年化收益 = (1 + 区间收益)^(1 / 年数) − 1；夏普 = 日收益均值 / 标准差 × √252（无风险利率取 0，写明）；
- 卡玛 = 年化收益 / |最大回撤|（没有回撤时为空）；月胜率 = 自然月收益 > 0 的月份占比（另报跑赢前 1500 等权的月份占比）；
- 换手 = 买卖成交额之和 / 2 / 平均总资产 / 年数；成本按类型（佣金、过户费、印花税、滑点、红利税）分别占本金与年化占平均总资产；
- 闲置现金 = 现金 / 总资产 的日均；无法成交的委托按原因计数。
确认性比较只用 paired_phase_diff + 移动块自助；其他所有比较都是描述性的。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from quantmind.research.gpu.metrics import moving_block_bootstrap, two_sided_ci
from quantmind.v2.arena.phases import label_for_returns

FEES = ("commission", "transfer", "stamp", "slippage", "dividend_tax")
BLOCK, N_BOOT, SEED = 20, 10_000, 0


def daily_returns(equity: pd.Series, aum: float) -> pd.Series:
    return equity / equity.shift().fillna(aum) - 1


def account_metrics(nav: pd.DataFrame, trades: pd.DataFrame, rejects: pd.DataFrame, exits: pd.DataFrame | None,
                    aum: float, index: pd.DataFrame | None = None) -> dict:
    eq = nav["equity"].astype(float)
    r = daily_returns(eq, aum)
    days = int(len(eq))
    yrs = max(days - 1, 1) / 252
    tot = float(eq.iloc[-1] / aum - 1)
    ann = float((1 + tot) ** (1 / yrs) - 1)
    mdd = float((eq / eq.cummax() - 1).min())
    sd = float(r.std())
    me = eq.groupby(eq.index.to_period("M")).last()
    mret = me / me.shift().fillna(aum) - 1
    pool = nav["bench_pool_ew"].astype(float)
    pm = pool.groupby(pool.index.to_period("M")).last()
    pret = pm / pm.shift().fillna(float(pool.iloc[0])) - 1
    gross = float(trades.loc[trades["side"].isin(["buy", "sell"]), "gross"].sum()) if len(trades) else 0.0
    fees = {k: float(trades[k].sum()) if len(trades) and k in trades else 0.0 for k in FEES}
    avg_eq = float(eq.mean())
    out = {"start": str(eq.index[0].date()), "end": str(eq.index[-1].date()), "days": days,
           "total_return": tot, "ann_return": ann, "max_drawdown": mdd, "vol_ann": sd * np.sqrt(252),
           "sharpe": float(r.mean() / sd * np.sqrt(252)) if sd > 0 else None,
           "calmar": float(ann / abs(mdd)) if mdd < 0 else None,
           "monthly_win_rate": float((mret > 0).mean()), "monthly_beat_pool_rate": float((mret > pret.reindex(mret.index)).mean()),
           "n_months": int(len(mret)), "turnover_ann": gross / 2 / avg_eq / yrs if avg_eq > 0 else None,
           "costs": fees, "cost_total": float(sum(fees.values())), "cost_share_of_aum": float(sum(fees.values()) / aum),
           "cost_ann_share_of_equity": float(sum(fees.values()) / avg_eq / yrs) if avg_eq > 0 else None,
           "avg_cash_share": float((nav["cash"] / nav["equity"]).mean()),
           "n_trades": int(trades["side"].isin(["buy", "sell"]).sum()) if len(trades) else 0,
           "unfillable_by_reason": rejects["reason"].value_counts().to_dict() if len(rejects) else {},
           "n_unfillable": int(len(rejects))}
    btot = float(pool.iloc[-1] / pool.iloc[0] - 1)
    out["bench"] = {"pool_ew": {"total_return": btot, "ann_return": float((1 + btot) ** (1 / yrs) - 1)}}
    if index is not None:
        ix = index.reindex(eq.index).ffill()
        for k in ("沪深300", "中证500", "中证1000", "中证2000"):
            if k in ix and ix[k].notna().all():
                bt = float(ix[k].iloc[-1] / ix[k].iloc[0] - 1)
                out["bench"][k] = {"total_return": bt, "ann_return": float((1 + bt) ** (1 / yrs) - 1)}
    out["excess_ann_vs_pool"] = out["ann_return"] - out["bench"]["pool_ew"]["ann_return"]
    if exits is not None and len(exits):
        out["exits"] = {"n_signals": int(len(exits)), "by_rule": exits["rule"].value_counts().to_dict(),
                        "by_status": exits["status"].value_counts().to_dict(),
                        "n_blocked_attempts": int(exits["n_blocked"].sum()) if "n_blocked" in exits else None}
    else:
        out["exits"] = {"n_signals": 0, "by_rule": {}, "by_status": {}, "n_blocked_attempts": 0}
    return out


def run_metrics(out: dict, index: pd.DataFrame | None = None, labels: pd.DataFrame | None = None) -> dict:
    """engine.run_config 的输出 → 预登记 §4 的全部指标（+ 市场阶段分段）。"""
    r, sim = out["result"], out["sim"]
    aum = float(sim.cfg.aum)
    tl = r["trade_log"]
    m = account_metrics(r["nav"], tl, r["rejects"], r.get("exits"), aum, index)
    s = r["summary"]
    m["n_cannot_afford_one_lot"] = int(s.get("n_cannot_afford_one_lot", 0))
    m["max_participation"] = s.get("max_participation")
    m["n_decisions"] = int(len(sim.targets))
    m["n_skipped_decisions"] = int(len(sim.skipped))
    m["skipped_by_reason"] = (r["skipped"]["reason"].value_counts().to_dict() if len(r.get("skipped", [])) else {})
    m["trades_by_tag"] = tl["tag"].value_counts().to_dict() if len(tl) and "tag" in tl else {}
    m["n_refills"] = int(len(r.get("refills", [])))
    m["pending_orders_at_end"] = int(len(sim.pending))
    m["checks_passed"] = (out.get("checks") or {}).get("passed")
    if labels is not None and len(labels.columns):
        m["segments"] = segment_metrics(r["nav"], aum, labels)
    return m


def segment_metrics(nav: pd.DataFrame, aum: float, labels: pd.DataFrame) -> dict:
    """按市场阶段分段（第 t 天的收益归到 t − 1 收盘时的标签）：每段的天数、复利收益、年化、同期前 1500 等权。"""
    r = daily_returns(nav["equity"].astype(float), aum)
    b = nav["bench_pool_ew"].astype(float).pct_change()
    out = {}
    for col in labels.columns:
        lab = label_for_returns(labels[col]).reindex(r.index)
        seg = {}
        for v in sorted(x for x in lab.dropna().unique()):
            m = lab == v
            rr, bb = r[m], b[m].fillna(0.0)
            n = int(m.sum())
            cum, bcum = float(np.prod(1 + rr) - 1), float(np.prod(1 + bb) - 1)
            seg[v] = {"days": n, "cum_return": cum, "ann_return": float((1 + cum) ** (252 / n) - 1) if n else None,
                      "bench_pool_cum": bcum, "mean_daily_excess_ann": float((rr - bb).mean() * 252) if n else None}
        seg["未标注"] = {"days": int(lab.isna().sum())}
        out[col] = seg
    return out


def paired_phase_diff(treat: list[pd.Series], ctrl: list[pd.Series], aum: float, *, block: int = BLOCK,
                      n_boot: int = N_BOOT, seed: int = SEED, levels=(0.95, 0.9875)) -> dict:
    """确认性比较：每个相位的两个账户（同起点）日净收益差，相位之间逐日平均（只用所有相位都在运行的日子），
    年化算术均值差 = 平均 × 252；移动块自助（块长 20、10,000 次、种子 0）给双侧区间。"""
    if len(treat) != len(ctrl) or not treat:
        raise ValueError("need the same phases for both arms")
    diffs = []
    for a, b in zip(treat, ctrl, strict=True):
        ra, rb = daily_returns(a.astype(float), aum), daily_returns(b.astype(float), aum)
        diffs.append((ra - rb).dropna())
    common = diffs[0].index
    for d in diffs[1:]:
        common = common.intersection(d.index)
    common = common[common >= max(d.index[0] for d in diffs)]
    x = np.mean([d.reindex(common).to_numpy() for d in diffs], axis=0)
    boots = moving_block_bootstrap(x, block, n_boot, seed) * 252
    res = {"n_days": int(len(x)), "first": str(common[0].date()), "last": str(common[-1].date()),
           "n_phases": len(diffs), "ann_mean_diff": float(x.mean() * 252),
           "per_phase_ann_mean_diff": [float(d.reindex(common).mean() * 252) for d in diffs],
           "block": block, "n_boot": n_boot, "seed": seed}
    for lv in levels:
        res[f"ci{lv * 100:g}"] = two_sided_ci(boots, lv)
    lo = res["ci95"][0]
    res["decision"] = "检测到净收益增益" if lo > 0 else "未检测到净收益增益"
    return res


def leaderboard(navs: dict[str, pd.Series], days: int = 20) -> pd.DataFrame:
    """近 days 个交易日的区间收益排行（描述性展示；不改变任何正式规则，也不据此切换风格）。"""
    rows = []
    for k, eq in navs.items():
        eq = eq.dropna()
        if len(eq) <= days:
            continue
        rows.append({"key": k, "start": eq.index[-days - 1], "end": eq.index[-1],
                     "ret": float(eq.iloc[-1] / eq.iloc[-days - 1] - 1)})
    df = pd.DataFrame(rows, columns=["key", "start", "end", "ret"])
    return df.sort_values("ret", ascending=False, kind="mergesort").reset_index(drop=True)
