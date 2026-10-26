"""quantmind.v2.arena.report — G3：确认性比较、描述性报告、近 20 日排行榜（按预登记 V2-G2 §5，代码写在看任何矩阵结果之前）.

输入：一个矩阵批次 <OUT>/matrix/<batch>/（store.save 写的 summary.json + nav.parquet）。
输出：<batch>/report_<时间>/ 下的 confirmatory.json、leaderboard.json、report_meta.json、report.md 与各张 parquet 表；
每次分析都是新目录，不覆盖。
- 确认性：只算 C1–C4（K 块，ENS + X1 对 ENS + X0，主 N，4 个相位配对），按登记后改动 5 / 5.10（kblock.py）：
  单侧检验 + 4 档 Holm 为主判定，双侧 95% / 98.75% 区间只作展示；失效（缺运行 / 会计核对不通过 / 共同日 < 750）
  → "无法进行可靠确认性推断"。
- 描述性（§5.2）：全部组合的分布（跨相位的中位数、最小、最大），五类事先列出的对比，市场阶段分段；不给显著性结论，
  报告里标"描述性，未校正多重比较"。不通过会计核对的运行单列、不进统计；跳过决策日 > 10% 的组合标注。
- 近 20 日排行榜：每档主 N、A 块 40 个"风格 × 退出"，4 个相位最近 20 个交易日净收益的平均，只作展示，不自动切换任何规则。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import pandas as pd

from quantmind.v2.arena import store
from quantmind.v2.arena.matrix import (
    CONFIRMATORY,
    CORE_STEP,
    PHASES,
    TIERS,
    registered,
)

METRICS = ("total_return", "ann_return", "max_drawdown", "vol_ann", "sharpe", "calmar", "monthly_win_rate",
           "monthly_beat_pool_rate", "turnover_ann", "cost_share_of_aum", "cost_ann_share_of_equity", "avg_cash_share",
           "n_trades", "n_unfillable", "n_cannot_afford_one_lot", "max_participation", "excess_ann_vs_pool",
           "n_decisions", "n_skipped_decisions", "exit_signals", "exit_blocked")
GROUP = ["block", "window", "style", "exit", "aum", "n", "step"]
MIN_COMMON_DAYS = 750                      # §7 第 5 条
SKIP_FLAG = 0.10                           # §7 末条：跳过决策日超过 10% 的组合标注
LB_DAYS = 20
WARN = ("描述性，未校正多重比较：A 块每档 40 个'风格 × 退出'组合，两两比较有几百对；按样本内收益挑出的'最好的组合'期望上偏乐观，"
        "不作结论，也不据此改任何正式规则。ENS 的方法是在看过 2022–2026 之后定的，ENS 本身的绝对收益不是新证据。")
LB_NOTE = "描述性、样本只有 20 个交易日；只作展示，永远不自动切换正式日报的风格或规则（V2-G2 §5.2）。"


# ------------------------------------------------------------------ 读批次
def batch_dir(batch: str) -> Path:
    return store._dir("matrix", batch)


def load_runs(batch: str) -> pd.DataFrame:
    """每次运行一行：配置、所属的块、预登记 §4 的指标、会计核对、跳过决策日占比。index = key。"""
    blocks = {r["key"]: ",".join(r["blocks"]) for r in registered()}
    rows = []
    for f in sorted(batch_dir(batch).glob("*/summary.json")):
        s = json.loads(f.read_text(encoding="utf-8"))
        c, m = s["config"], s.get("metrics") or {}
        ex = m.get("exits") or {}
        row = {k: c[k] for k in ("key", "window", "style", "exit", "aum", "n", "step", "phase", "boards")}
        row["block"] = blocks.get(c["key"], "unregistered")
        row.update({k: m.get(k) for k in METRICS if k not in ("exit_signals", "exit_blocked")})
        row["exit_signals"], row["exit_blocked"] = ex.get("n_signals"), ex.get("n_blocked_attempts")
        for k, v in (m.get("costs") or {}).items():
            row[f"cost_{k}"] = v
        for b, v in (m.get("bench") or {}).items():
            row[f"bench_{b}_ann"] = v.get("ann_return")
        row["unfillable_by_reason"] = json.dumps(m.get("unfillable_by_reason") or {}, ensure_ascii=False)
        row["start"], row["end"], row["days"] = m.get("start"), m.get("end"), m.get("days")
        row["checks_passed"] = bool((s.get("checks") or {}).get("passed"))
        row["code_commit"] = s.get("code_commit")
        nd, ns = row.get("n_decisions") or 0, row.get("n_skipped_decisions") or 0
        row["skipped_share"] = ns / (nd + ns) if nd + ns else np.nan
        rows.append(row)
    if not rows:
        return pd.DataFrame(columns=["key"]).set_index("key")
    df = pd.DataFrame(rows).set_index("key")
    num = [c for c in df.columns if c in METRICS or c.startswith(("cost_", "bench_")) or c == "skipped_share"]
    df[num] = df[num].apply(pd.to_numeric, errors="coerce")
    return df


def nav(batch: str, key: str) -> pd.Series:
    s = pd.read_parquet(batch_dir(batch) / key / "nav.parquet")["equity"].astype(float)
    s.index = pd.to_datetime(s.index)
    return s


def _segments(batch: str, keys) -> pd.DataFrame:
    rows = []
    for k in keys:
        s = json.loads((batch_dir(batch) / k / "summary.json").read_text(encoding="utf-8"))
        for seg, labs in ((s.get("metrics") or {}).get("segments") or {}).items():
            for lab, v in labs.items():
                rows.append({"key": k, "segmentation": seg, "label": lab, "days": v.get("days"),
                             "ann_return": v.get("ann_return"), "cum_return": v.get("cum_return"),
                             "bench_pool_cum": v.get("bench_pool_cum"), "mean_daily_excess_ann": v.get("mean_daily_excess_ann")})
    return pd.DataFrame(rows)


# ------------------------------------------------------------------ 确认性（登记后改动 5：Holm 单侧，见 kblock.py）
def market_returns(start, end) -> pd.Series | None:
    """中证 1000 日收益（诊断用：beta 差、d_t 对市场收益的回归）。"""
    from quantmind.v2.arena.data import sim_data
    ix = sim_data().indexes(pd.Timestamp(start) - pd.Timedelta(days=10), pd.Timestamp(end))
    return ix["中证1000"].pct_change() if "中证1000" in ix else None


def confirmatory(batch: str, runs: pd.DataFrame, *, mkt: pd.Series | None = None, freeze=None, **kw) -> dict:
    from quantmind.v2.arena import kblock
    if freeze is None:
        from quantmind.line_a.f8_books import FREEZE
        freeze = pd.Timestamp(FREEZE)
    return kblock.analyze(batch, runs, mkt=mkt, freeze=freeze, **kw)


def k_snapshot(batch: str) -> dict:
    """K 块不可变快照（改动 5.9）：首次登记的卡、本次分析用的卡与统计脚本、代码提交、关键输入数据的哈希。"""
    import hashlib
    import subprocess
    repo = Path(__file__).resolve().parents[3]

    def git(*a):
        return subprocess.run(["git", *a], cwd=repo, capture_output=True, text=True).stdout.strip()

    def sha(p: Path):
        h = hashlib.sha256()
        with open(p, "rb") as f:
            for blk in iter(lambda: f.read(1 << 20), b""):
                h.update(blk)
        return h.hexdigest()
    from quantmind.v2.arena.data import ROOT
    preds = sorted((ROOT / "data/gpu_v1/preds").glob("*_*d/fold_*.parquet"))
    ph = hashlib.sha256("".join(f"{p.relative_to(ROOT)}:{sha(p)}" for p in preds
                                if p.parent.name.split("_")[0] in ("xgb", "cat", "tabm", "seqfusion")).encode()).hexdigest()
    info_f = batch_dir(batch) / "run_info.json"
    info = json.loads(info_f.read_text(encoding="utf-8")) if info_f.exists() else {}
    here = Path(__file__).resolve().parent
    return {"prereg_first_blob": git("rev-parse", "ddf0945:docs/work/tasks/V2-G2.md"),
            "prereg_now_commit": git("log", "-1", "--format=%H", "--", "docs/work/tasks/V2-G2.md"),
            "run_prereg_commit": info.get("prereg_commit"), "run_code_commit": info.get("code_commit"),
            "analysis_head": git("rev-parse", "HEAD"),
            "stats_scripts_sha256": {f: sha(here / f) for f in ("kblock.py", "inference.py", "report.py", "metrics.py")},
            "data_sha256": {"price_panel": sha(ROOT / "data/raw/alpha_prices_panel_v6_20261023.parquet"),
                            "ens_fold_preds_combined": ph,
                            "lake_pit_manifest": sha(ROOT / "data/lake_pit/manifest.json")}}


# ------------------------------------------------------------------ 描述性（§5.2）
def aggregate(runs: pd.DataFrame) -> pd.DataFrame:
    """跨相位的分布：每个组合（不含相位）每个指标的中位数、最小、最大，以及相位数。"""
    if not len(runs):
        return pd.DataFrame()
    num = [m for m in METRICS if m in runs]
    g = runs.groupby(GROUP)[num]
    med, lo, hi = g.median(), g.min(), g.max()
    out = med.add_suffix("_median").join(lo.add_suffix("_min")).join(hi.add_suffix("_max"))
    out["n_phases"] = runs.groupby(GROUP).size()
    out["max_skipped_share"] = runs.groupby(GROUP)["skipped_share"].max()
    return out.reset_index()


def style_effect(agg: pd.DataFrame) -> pd.DataFrame:
    """① 风格效应：A 块（主 N、每 4 期），X0 与 X1 两行。"""
    return agg[(agg["block"] == "A") & agg["exit"].isin(["X0", "X1"])].sort_values(["aum", "exit", "style"])


def exit_effect(runs: pd.DataFrame) -> pd.DataFrame:
    """② 每种风格下各退出规则对 X0：同档、同风格、同相位配对的差（年化收益、最大回撤、成本占本金、平均现金），跨相位的分布。"""
    a = runs[runs["block"] == "A"]
    base = a[a["exit"] == "X0"].set_index(["aum", "style", "phase"])
    rows = []
    for (aum, style, x), g in a[a["exit"] != "X0"].groupby(["aum", "style", "exit"]):
        d = g.set_index(["aum", "style", "phase"])
        idx = d.index.intersection(base.index)
        if not len(idx):
            continue
        diff = {m: (d.loc[idx, m] - base.loc[idx, m]) for m in ("ann_return", "max_drawdown", "cost_share_of_aum",
                                                                 "avg_cash_share", "sharpe")}
        row = {"aum": aum, "style": style, "exit": x, "n_phases": len(idx)}
        for m, v in diff.items():
            row |= {f"d_{m}_median": float(v.median()), f"d_{m}_min": float(v.min()), f"d_{m}_max": float(v.max())}
        rows.append(row)
    return pd.DataFrame(rows)


def n_effect(agg: pd.DataFrame) -> pd.DataFrame:
    """③ 持股数：A 块与 B 块的 X0 / X1（窗口 L、每 4 期）。"""
    return agg[agg["block"].isin(["A", "B"]) & agg["exit"].isin(["X0", "X1"]) & (agg["step"] == CORE_STEP)].sort_values(
        ["aum", "style", "exit", "n"])


def step_effect(agg: pd.DataFrame) -> pd.DataFrame:
    """④ 调仓周期：C 块（每 2 期、2 个相位）对 A 块（每 4 期、4 个相位）同档同风格的 X0 / X1，比较跨相位中位数。"""
    a = agg[(agg["block"] == "A") & agg["exit"].isin(["X0", "X1"])].set_index(["aum", "style", "exit"])
    c = agg[agg["block"] == "C"].set_index(["aum", "style", "exit"])
    idx = a.index.intersection(c.index)
    cols = ["ann_return_median", "max_drawdown_median", "turnover_ann_median", "cost_share_of_aum_median", "sharpe_median"]
    out = a.loc[idx, cols].add_prefix("step4_").join(c.loc[idx, cols].add_prefix("step2_"))
    for m in cols:
        out[f"d_{m}"] = out[f"step2_{m}"] - out[f"step4_{m}"]
    return out.reset_index()


def segment_table(batch: str, runs: pd.DataFrame) -> pd.DataFrame:
    """⑤ 市场阶段：A 块每个组合在各划分、各阶段下的天数、年化与日均超额 × 252，跨相位的中位数。"""
    a = runs[runs["block"] == "A"]
    seg = _segments(batch, a.index)
    if not len(seg):
        return seg
    seg = seg.join(a[GROUP], on="key")
    g = seg.groupby(GROUP + ["segmentation", "label"])
    return g.agg(days_median=("days", "median"), ann_return_median=("ann_return", "median"),
                 mean_daily_excess_ann_median=("mean_daily_excess_ann", "median"), n_phases=("key", "size")).reset_index()


def _seg_rows(batch: str, key: str, labels: pd.DataFrame, mkt: pd.Series | None, aum: float, base: Path | None = None) -> list[dict]:
    """一次运行在各市场阶段下的条件统计（改动 5.9：只作历史条件关联）：天数、年化（算术 × 252）、平均股票仓位 / 现金、
    对中证 1000 的 beta、退出信号数、成本占平均总资产。第 t 天归到 t − 1 收盘时的标签。"""
    from quantmind.v2.arena.phases import label_for_returns
    d = (base or batch_dir(batch)) / key
    nav_ = pd.read_parquet(d / "nav.parquet")
    nav_.index = pd.to_datetime(nav_.index)
    eq = nav_["equity"].astype(float)
    r = eq / eq.shift().fillna(aum) - 1
    cash = nav_["cash"] / eq
    ex = pd.read_parquet(d / "exits.parquet") if (d / "exits.parquet").exists() else pd.DataFrame(columns=["signal_date"])
    tr = pd.read_parquet(d / "trades.parquet") if (d / "trades.parquet").exists() else pd.DataFrame(columns=["date"])
    fee = (tr.assign(date=pd.to_datetime(tr["date"])).groupby("date")[["commission", "transfer", "stamp", "slippage",
                                                                       "dividend_tax"]].sum().sum(axis=1)
           if len(tr) else pd.Series(dtype=float))
    sig = pd.to_datetime(ex["signal_date"]).value_counts() if len(ex) else pd.Series(dtype=float)
    m = mkt.reindex(r.index) if mkt is not None else None
    rows = []
    for col in labels.columns:
        lab = label_for_returns(labels[col]).reindex(r.index)
        for v in sorted(x for x in lab.dropna().unique()):
            mask = lab == v
            n = int(mask.sum())
            row = {"key": key, "segmentation": col, "label": v, "days": n, "ann_return": float(r[mask].mean() * 252),
                   "avg_cash": float(cash[mask].mean()), "avg_stock_position": float(1 - cash[mask].mean()),
                   "exit_signals": int(sig.reindex(r.index[mask]).fillna(0).sum()),
                   "cost_share_of_avg_equity": float(fee.reindex(r.index[mask]).fillna(0).sum() / eq[mask].mean())}
            if m is not None:
                ok = mask & m.notna()
                row["beta_csi1000"] = float(np.polyfit(m[ok], r[ok], 1)[0]) if ok.sum() > 10 else np.nan
            rows.append(row)
    return rows


def segment_conditions(batch: str, runs: pd.DataFrame, labels: pd.DataFrame, mkt: pd.Series | None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """⑤ 的补充（改动 5.9）：A 块各组合在各阶段的仓位、现金、beta、退出次数、成本（跨相位中位数）；
    以及 K 块每档 X1 − X0 在各阶段的差（同相位配对后 4 个相位平均）。只作历史条件下的关联。"""
    a = runs[runs["block"] == "A"]
    rows = []
    for k, rr in a.iterrows():
        rows += _seg_rows(batch, k, labels, mkt, float(rr["aum"]))
    A = pd.DataFrame(rows)
    if len(A):
        A = A.join(a[GROUP], on="key").groupby(GROUP + ["segmentation", "label"]).median(numeric_only=True).reset_index()
    from quantmind.v2.arena.kblock import k_keys
    krows = []
    for c in CONFIRMATORY:
        keys = k_keys(c)
        if not all(k in runs.index and runs.loc[k, "checks_passed"] for ks in keys.values() for k in ks):
            continue
        per = []
        for kt, kc in zip(keys["X1"], keys["X0"], strict=True):
            t = pd.DataFrame(_seg_rows(batch, kt, labels, mkt, float(c["aum"]))).set_index(["segmentation", "label"])
            b = pd.DataFrame(_seg_rows(batch, kc, labels, mkt, float(c["aum"]))).set_index(["segmentation", "label"])
            cols = [x for x in t.columns if x not in ("key", "days")]
            per.append(t[cols] - b[cols])
        diff = pd.concat(per).groupby(level=[0, 1]).mean().add_prefix("d_").reset_index()
        krows.append(diff.assign(id=c["id"], aum=c["aum"]))
    K = pd.concat(krows, ignore_index=True) if krows else pd.DataFrame()
    return A, K


# ------------------------------------------------------------------ 近 20 日排行榜
def leaderboard(batch: str, runs: pd.DataFrame, days: int = LB_DAYS) -> dict:
    return leaderboard_from(runs, lambda k: nav(batch, k), days)


def leaderboard_from(runs: pd.DataFrame, get_nav, days: int = LB_DAYS) -> dict:
    """runs：index = key，列 block / aum / n / style / exit / phase / checks_passed；get_nav(key) → 总资产序列。
    G3 报告与每日增量（arena/daily.py）共用。"""
    out = {"note": LB_NOTE, "days": days, "tiers": {}}
    for aum, t in TIERS.items():
        a = runs[(runs["block"] == "A") & (runs["aum"] == aum) & (runs["n"] == t["primary_n"]) & runs["checks_passed"]]
        rows = []
        for (style, x), g in a.groupby(["style", "exit"]):
            per, span = [], None
            for k in g.sort_values("phase").index:
                eq = get_nav(k)
                if len(eq) > days:
                    per.append(float(eq.iloc[-1] / eq.iloc[-days - 1] - 1))
                    span = (str(eq.index[-days - 1].date()), str(eq.index[-1].date()))
            if per:
                rows.append({"style": style, "exit": x, "ret_mean": float(np.mean(per)), "ret_by_phase": per,
                             "n_phases": len(per), "from": span[0], "to": span[1]})
        rows.sort(key=lambda r: (-r["ret_mean"], r["style"], r["exit"]))   # 精确并列按组合名字典序（只影响展示，Judge P3.2 S5）
        for i, r in enumerate(rows):
            r["rank"] = i + 1
        out["tiers"][str(aum)] = {"label": t["label"], "n": t["primary_n"], "rows": rows,
                                  "n_expected": len([1 for r in registered() if r["blocks"] == ["A"] and r["aum"] == aum]) // PHASES[CORE_STEP]}
    return out


# ------------------------------------------------------------------ 汇总与写出
def _pct(x) -> str:
    return "—" if x is None or pd.isna(x) else f"{x * 100:+.2f}%"


def _num(x, fmt=".2f") -> str:
    return "—" if x is None or pd.isna(x) else format(float(x), fmt)


def _md(meta: dict, conf: dict, runs: pd.DataFrame, sty: pd.DataFrame, exe: pd.DataFrame, flags: dict) -> str:
    L = [f"# 赛马矩阵报告 · 批次 {meta['batch']}", "",
         f"- 预登记：`docs/work/tasks/V2-G2.md`（运行时的提交 {meta.get('prereg_commit')}；登记后改动 5 = 揭盲前的确认性方案修订）；"
         f"代码提交 {meta.get('code_commits')}。",
         f"- 运行：{meta['n_runs']} / {meta['n_registered']} 次；会计核对不通过 {len(flags['accounting_failed'])} 次（单列，不进统计）；"
         f"跳过决策日 > {SKIP_FLAG:.0%} 的组合 {len(flags['skipped_over_10pct'])} 个。",
         f"- 市场阶段划分：{meta['segmentations']}。", "", "## K 块：预先锁定分析方案的历史增量检验（C1–C4）", "",
         f"> {conf['positioning']}", "",
         "判定：单侧 H0: θ ≤ 0，Holm step-down（4 档，FWER ≤ 5%），块长 20、B = 50,000 的中心化移动块自助。双侧区间只作展示。", "",
         "| 编号 | 配置 | 结论 | θ（年化简单日收益差） | 单侧 p（MC 误差） | Holm 阈值 | 年化复利差 | 终值差 | 最大回撤差 | 现金差 | 双侧 95% | 98.75% |",
         "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in conf["tiers"]:
        m, e, h = r.get("main") or {}, r.get("estimands") or {}, r.get("holm") or {}
        ci, cb = m.get("ci95") or [None, None], m.get("ci98.75") or [None, None]
        cfg = f"{r['tier']} / N = {r['spec']['n']} / {r['spec']['boards']}"
        L.append(f"| {r['id']} | {cfg} | {r['conclusion']} | {_pct(m.get('theta'))} | {_num(m.get('p_one_sided'), '.5f')} "
                 f"（{_num(m.get('p_mc_se'), '.5f')}） | {_num(h.get('threshold'), '.4f')} | {_pct(e.get('cagr_diff'))} | "
                 f"{_num(e.get('terminal_wealth_diff'), '+.4f')} | {_pct(e.get('max_drawdown_diff'))} | {_pct(e.get('avg_cash_diff'))} | "
                 f"[{_pct(ci[0])}, {_pct(ci[1])}] | [{_pct(cb[0])}, {_pct(cb[1])}] |")
    rw = conf.get("romano_wolf") or {}
    L += ["", f"- Romano–Wolf / max-T step-down（辅助，同一组块索引）：拒绝 {rw.get('rejected', '—')}。",
          "- 块长敏感性、执行稳健性、诊断（共同样本、仓位 / beta 差、自相关、分年度、打分来源切换前后、MDE 与功效）见 `confirmatory.json`。"]
    L += ["", "## 描述性结果（§5.2）", "", f"> {WARN}", "", "### ① 风格效应（A 块，主 N，跨 4 个相位的中位数）", "",
          "| 资金 | 退出 | 风格 | 年化收益 | 最大回撤 | 夏普 | 换手（年化） | 成本占本金 | 平均现金 |", "|---|---|---|---|---|---|---|---|---|"]
    for r in sty.itertuples():
        L.append(f"| {TIERS[r.aum]['label']} | {r.exit} | {r.style} | {_pct(r.ann_return_median)} | {_pct(r.max_drawdown_median)} | "
                 f"{_num(r.sharpe_median)} | {_num(r.turnover_ann_median)} | {_pct(r.cost_share_of_aum_median)} | "
                 f"{_pct(r.avg_cash_share_median)} |")
    L += ["", "### ② 退出规则对 X0（A 块，同相位配对差的中位数 [最小, 最大]）", "",
          "| 资金 | 风格 | 退出 | 年化收益差 | 最大回撤差 | 成本占本金差 |", "|---|---|---|---|---|---|"]
    for r in exe.sort_values(["aum", "style", "exit"]).itertuples():
        L.append(f"| {TIERS[r.aum]['label']} | {r.style} | {r.exit} | {_pct(r.d_ann_return_median)} [{_pct(r.d_ann_return_min)}, "
                 f"{_pct(r.d_ann_return_max)}] | {_pct(r.d_max_drawdown_median)} | {_pct(r.d_cost_share_of_aum_median)} |")
    L += ["", "③ 持股数、④ 调仓周期、⑤ 市场阶段分段、全部组合的分布见同目录的 parquet 表（n_effect / step_effect / segments / agg / runs）。",
          "", "## 标注", f"- 会计核对不通过：{flags['accounting_failed'] or '无'}",
          f"- 跳过决策日 > {SKIP_FLAG:.0%}：{flags['skipped_over_10pct'] or '无'}", "", "## 近 20 日排行榜", "", f"> {LB_NOTE}", ""]
    return "\n".join(L) + "\n"


def _phase_labels(start, end) -> pd.DataFrame | None:
    """与矩阵运行时相同的三种划分（phases.market_phases，指数从 start 往前 400 天）。"""
    from quantmind.v2.arena.data import sim_data
    from quantmind.v2.arena.phases import market_phases
    return market_phases(sim_data().indexes(pd.Timestamp(start) - pd.Timedelta(days=400), pd.Timestamp(end)))


def build_report(batch: str, *, segmentations_note: str | None = None, mkt_returns: pd.Series | None = None,
                 conf_kw: dict | None = None, snapshot: bool = True, phase_labels: pd.DataFrame | None = None) -> Path:
    runs = load_runs(batch)
    if not len(runs):
        raise FileNotFoundError(f"no runs in matrix batch {batch}")
    ok = runs[runs["checks_passed"]]
    flags = {"accounting_failed": sorted(runs.index[~runs["checks_passed"]]),
             "skipped_over_10pct": sorted({",".join(map(str, k)) for k, v in
                                           ok.groupby(GROUP)["skipped_share"].max().items() if v is not None and v > SKIP_FLAG})}
    mkt = market_returns(min(runs["start"].dropna()), max(runs["end"].dropna())) if mkt_returns is None else mkt_returns
    conf = confirmatory(batch, runs, mkt=mkt, **(conf_kw or {}))
    agg = aggregate(ok)
    tabs = {"runs": runs.reset_index(), "agg": agg, "style_effect": style_effect(agg), "exit_effect": exit_effect(ok),
            "n_effect": n_effect(agg), "step_effect": step_effect(agg), "segments": segment_table(batch, ok)}
    labels = phase_labels if phase_labels is not None else _phase_labels(min(runs["start"].dropna()), max(runs["end"].dropna()))
    if labels is not None and len(labels.columns):
        tabs["segment_conditions"], tabs["k_segments"] = segment_conditions(batch, ok, labels, mkt)
    lb = leaderboard(batch, runs)
    info_f = batch_dir(batch) / "run_info.json"
    info = json.loads(info_f.read_text(encoding="utf-8")) if info_f.exists() else {}
    meta = {"batch": batch, "built": time.strftime("%Y-%m-%dT%H:%M:%S"), "n_runs": int(len(runs)),
            "n_registered": len(registered()), "prereg_commit": info.get("prereg_commit"),
            "code_commits": sorted({str(c) for c in runs["code_commit"].dropna()}),
            "segmentations": segmentations_note or "中证 1000 趋势（主）、中证 1000 回撤、沪深 300 趋势（V2-G2 §1.3）",
            "flags": flags, "warning": WARN}
    base = f"report_{time.strftime('%Y%m%dT%H%M%S')}"
    d, j = batch_dir(batch) / base, 1
    while d.exists():                                          # 同一秒内再出一次：另起一个目录，不覆盖
        j += 1
        d = batch_dir(batch) / f"{base}-{j}"
    d.mkdir(parents=False, exist_ok=False)
    for k, v in tabs.items():
        v.to_parquet(d / f"{k}.parquet")
    cum = {t["id"]: t.pop("cum_diff") for t in conf["tiers"] if "cum_diff" in t}
    if cum:
        pd.DataFrame(cum).to_parquet(d / "k_cum_diff.parquet")          # 累计差曲线（d_t 的累加），每档一列
    if snapshot:
        (d / "k_snapshot.json").write_text(json.dumps(k_snapshot(batch), ensure_ascii=False, indent=1), encoding="utf-8")
    (d / "confirmatory.json").write_text(json.dumps(conf, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    (d / "leaderboard.json").write_text(json.dumps(lb, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    (d / "report_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    md = _md(meta, conf, runs, tabs["style_effect"], tabs["exit_effect"], flags)
    for t in lb["tiers"].values():
        md += f"\n### {t['label']}（N = {t['n']}）\n\n| 名次 | 风格 | 退出 | 近 20 日净收益（4 相位平均） | 区间 |\n|---|---|---|---|---|\n"
        md += "".join(f"| {r['rank']} | {r['style']} | {r['exit']} | {_pct(r['ret_mean'])} | {r['from']} ~ {r['to']} |\n"
                      for r in t["rows"])
    (d / "report.md").write_text(md, encoding="utf-8")
    return d


def latest_report(batch: str) -> Path | None:
    ds = sorted(p for p in batch_dir(batch).glob("report_*") if p.is_dir() and (p / "report_meta.json").exists())
    return ds[-1] if ds else None
