"""quantmind.v2.arena.appendix — U3 稳健性与描述性附录（2026-10-31；统计补强依据 Cross-Bond，arXiv 2610.33453）.

只作稳健性与描述，不属于 V2-G2 预登记，**不改写 G3 已揭盲的确认性结论**（C1–C4 的判定只看 confirmatory.json）。
G3 的预登记卡与结果文件都不动：附录写到 matrix/<批次>/appendix_u3_<时间>/（新目录），另跑的运行写到 baseline/<批次>/。
三项：
1. 朴素基线：REV5（A 股 5 日短期反转，见 styles.REV5）在 K 块的同一设定下另跑 32 次（窗口 LE、各档主 N、每 4 期、4 个相位、
   X0 / X1；池子、2N 缓冲、执行、费用都一样，只换排序）。每档报告：
   - ENS − REV5（同退出、同相位配对，与 K 块同样的 d_t 构造：同相位日收益差在 4 个相位都在运行的日子上平均）；
   - REV5 上的同一检验（X1 − X0）；差中差 =（ENS 的 X1 − X0）−（REV5 的 X1 − X0），即"退出规则对策略的增量比对朴素基线多多少"；
   检验沿用确认性的块自助（块长 20、种子 0），p 值只作描述，不做 Holm 判定。
2. HAC：K 块 d_t 的 4 相位 × 共同日面板上的 Driscoll–Kraay 标准误（同一目标日的 4 个相位为一个聚类，日间 Bartlett 核），
   滞后 0（只按目标日聚类）、Newey–West 自动滞后、20（与主块长相同）；朴素基线的各项差异同样计算。正态近似的单侧 p，
   与确认性的块自助 p 并列，只看结论是否一致。
3. 增益集中度：重跑 K 块 ENS 的 32 次（逐日净值必须与矩阵一致），连同 REV5 的 32 次取完整账本：
   每只股票的总盈亏 = Σ 成交净现金（含费用）+ 现金分红 + 期末市值，各股相加 = 期末权益 − 初始资金（逐次核对）；
   每天的盈亏 = 账本的日盈亏。报告前 5 只股票、前 5 个交易日占总增益的比例（总增益 ≤ 0 时不定义，记 None），
   另给占正增益之和的比例。X1 相对 X0 的增量：逐股（4 个相位相加，每 1 元初始资金）与逐日（d_t）同样统计；增量为负时
   改报"前 5 个最大亏损占总亏损"的比例。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import time
from pathlib import Path

import numpy as np
import pandas as pd

from quantmind.v2.arena import store
from quantmind.v2.arena.inference import (
    ANN,
    B_MAIN,
    BLOCK_MAIN,
    SEED,
    hac_test,
    holm,
    nw_lag,
    one_sided,
)
from quantmind.v2.arena.kblock import _navf, estimands, k_keys, panel
from quantmind.v2.arena.matrix import CONFIRMATORY, ArenaConfig

BASELINE = "REV5"
TOP_K = 5
TOL_RERUN = 0.01
SET = "baseline"
EXTRACT = "u3_ledger"
CODE_PATHS = ("quantmind/v2/arena", "quantmind/line_a/sim_account.py", "quantmind/line_a/ledger.py",
              "docs/work/evidence/T-052/sim_data.py")
REPO = Path(__file__).resolve().parents[3]
NOTE = ("U3 附录只作稳健性与描述，不属于 V2-G2 预登记；G3 已揭盲的确认性结论（C1–C4，见 confirmatory.json）不因本附录改写。"
        "这里的 p 值都不做多重比较判定。")


# ------------------------------------------------------------------ 集中度
def concentration(x: pd.Series, k: int = TOP_K) -> dict:
    """x：每个单位（股票 / 交易日）的盈亏。前 k 个最大正值之和占总增益（Σx）的比例（Σx ≤ 0 → None）与占正值之和的比例；
    总增益为负时另给前 k 个最大亏损占总亏损的比例。占总增益的比例可以 > 1（其余单位合计为亏损）。并列按单位名排序，结果确定。"""
    x = pd.Series(x, dtype=float).dropna()
    tot, pos, neg = float(x.sum()), float(x[x > 0].sum()), float(x[x < 0].sum())
    df = pd.DataFrame({"u": x.index.astype(str), "v": x.to_numpy()})
    top = df[df["v"] > 0].sort_values(["v", "u"], ascending=[False, True], kind="mergesort").head(k)
    bot = df[df["v"] < 0].sort_values(["v", "u"], ascending=[True, True], kind="mergesort").head(k)
    ts, bs = float(top["v"].sum()), float(bot["v"].sum())
    return {"n": int(len(x)), "n_positive": int((x > 0).sum()), "k": int(k), "total": tot, "positive_total": pos,
            "negative_total": neg, "top_sum": ts,
            "top_share_of_total": ts / tot if tot > 0 else None,
            "top_share_of_positive": ts / pos if pos > 0 else None,
            "bottom_share_of_total_loss": bs / tot if tot < 0 else None,
            "top": [{"unit": u, "value": float(v)} for u, v in zip(top["u"], top["v"], strict=True)],
            "bottom": [{"unit": u, "value": float(v)} for u, v in zip(bot["u"], bot["v"], strict=True)]}


def ledger_extract(led: dict, aum: float) -> tuple[pd.Series, pd.Series, dict]:
    """账本 → (逐股总盈亏, 逐日盈亏, 核对)。逐股 = Σ 净现金 + Σ 现金分红 + 期末市值（期末 = 账本最后一天）。"""
    daily = led["daily"]
    end = pd.Timestamp(daily["date"].max())
    tr, acts, pos = led["trades"], led["actions"], led["positions"]
    parts = []
    if len(tr):
        parts.append(tr.groupby("ticker")["net_cash"].sum())
    if len(acts):
        parts.append(acts.groupby("ticker")["cash_dividend"].sum())
    if len(pos):
        p = pos[pd.to_datetime(pos["date"]) == end]
        parts.append(p.groupby("ticker")["value"].sum())
    stock = pd.concat(parts, axis=1).fillna(0.0).sum(axis=1) if parts else pd.Series(dtype=float)
    stock = stock.sort_index()
    day = daily.set_index(pd.to_datetime(daily["date"]))["daily_pnl"].astype(float)
    gain = float(daily["equity"].iloc[-1]) - aum
    chk = {"gain": gain, "stock_sum_diff": float(stock.sum() - gain), "day_sum_diff": float(day.sum() - gain)}
    chk["passed"] = bool(abs(chk["stock_sum_diff"]) <= 1e-6 * aum and abs(chk["day_sum_diff"]) <= 1e-6 * aum)
    return stock, day, chk


def account_concentration(stock: pd.Series, day: pd.Series, k: int = TOP_K) -> dict:
    return {"stock": concentration(stock, k), "day": concentration(day.set_axis(day.index.strftime("%Y-%m-%d")), k)}


def _phase_summary(rows: list[dict]) -> dict:
    """各相位的集中度 → 比例的相位平均（有 None 的相位不进平均，并记下个数）。"""
    out = {}
    for unit in ("stock", "day"):
        for f in ("top_share_of_total", "top_share_of_positive"):
            v = [r[unit][f] for r in rows if r[unit][f] is not None]
            out[f"{unit}_{f}_mean"] = float(np.mean(v)) if v else None
            out[f"{unit}_{f}_n"] = len(v)
    return out


# ------------------------------------------------------------------ 配置
def baseline_spec(c: dict) -> dict:
    return c | {"style": BASELINE}


def configs(c: dict, style: str) -> list[ArenaConfig]:
    s = baseline_spec(c) if style == BASELINE else c
    return [ArenaConfig(s["window"], s["style"], arm, s["aum"], s["n"], s["step"], p, s["boards"])
            for arm in (c["control"], c["treatment"]) for p in c["phases"]]


def all_configs() -> list[ArenaConfig]:
    return [x for c in CONFIRMATORY for style in ("ENS", BASELINE) for x in configs(c, style)]


def _commit() -> str:
    r = subprocess.run(["git", "log", "-1", "--format=%h", "--", *CODE_PATHS], cwd=REPO, capture_output=True, text=True)
    dirty = subprocess.run(["git", "status", "--porcelain", "--", *CODE_PATHS], cwd=REPO, capture_output=True, text=True)
    return r.stdout.strip() + ("-dirty" if dirty.stdout.strip() else "")


def _write_parquet(df: pd.DataFrame, path: Path) -> None:
    tmp = path.with_name(f".tmp_{path.name}_{os.getpid()}")
    df.to_parquet(tmp)
    tmp.rename(path)


# ------------------------------------------------------------------ 第一步：另跑（要全量数据）
def run(batch: str, *, data=None, cfgs: list[ArenaConfig] | None = None, log=print) -> dict:
    """K 块 ENS 的 32 次重跑（只取账本摘要，与矩阵逐日比对）与 REV5 的 32 次（存进 baseline/<批次>/）。已有摘要的跳过。"""
    from quantmind.v2.arena.engine import run_config
    from quantmind.v2.arena.metrics import run_metrics
    from quantmind.v2.arena.phases import market_phases
    root = store._dir(SET, batch)
    ext = root / EXTRACT
    ext.mkdir(parents=True, exist_ok=True)
    cfgs = cfgs if cfgs is not None else all_configs()
    todo = [c for c in cfgs if not (ext / f"{c.key}.parquet").exists()]
    log(f"u3 run {batch}: {len(cfgs)} configs, {len(todo)} to run")
    if not todo:
        return {"ran": 0}
    if data is None:
        from quantmind.v2.arena.data import fwd_root_covering, load, sim_data
        sd = sim_data()
        # 滑点用的 Amihud 在前瞻根目录里，生产会轮换（G3 用的 20261023 已不在）：取覆盖所需月份的最近一份；
        # 所需月份 = load 读 Amihud 的区间 = 批次里 K 块窗口（LE 起点 = 第一个有 ENS20 的决策日）到终点。
        # 换了目录是否仍与 G3 一致，由下面 ENS 重跑与矩阵的逐日比对判断（不一致就不跑基线）
        w = json.loads((store._dir("matrix", batch, cfgs[0].key.replace(f"_{BASELINE}_", "_ENS_")) / "summary.json")
                       .read_text(encoding="utf-8"))["window"]
        fwd = fwd_root_covering(pd.Timestamp(w["start"]), pd.Timestamp(w["end"]))
        if fwd is None:
            raise FileNotFoundError("no fwd_root has the Amihud months the G3 window needs")
        data = load(sources=("ENS20",), features=False, fwd_root=None if fwd == sd.FWD else fwd)
    labels = market_phases(data.index) if data.index is not None else None
    mdir = store._dir("matrix", batch)
    code, rec, t0 = _commit(), [], time.time()
    todo = sorted(todo, key=lambda c: c.style != "ENS")             # 先重跑 ENS：与矩阵对不上就不往下跑基线
    bad: list[str] = []
    for i, c in enumerate(todo):
        if c.style != "ENS" and bad:
            log(f"stop: {len(bad)} ENS reruns / checks failed, baseline not run")
            break
        out = run_config(c, data)
        aum = float(c.aum)
        stock, day, chk = ledger_extract(out["ledger"], aum)
        row = {"key": c.key, "checks_passed": bool(out["checks"]["passed"]), "ledger_identity": chk,
               "secs": round(time.time() - t0, 1)}
        e = out["result"]["nav"]["equity"]
        if c.style == "ENS":
            m = _navf(mdir / c.key / "nav.parquet")["equity"]
            same = list(pd.to_datetime(e.index)) == list(m.index)
            row["vs_matrix"] = {"same_dates": same, "max_abs_diff": float(np.abs(e.to_numpy() - m.to_numpy()).max())
                                if same else None}
        ok = row["checks_passed"] and chk["passed"] and (
            c.style != "ENS" or (row["vs_matrix"]["same_dates"] and row["vs_matrix"]["max_abs_diff"] < TOL_RERUN))
        rec.append(row)
        log(f"{i + 1}/{len(todo)} {c.key} ok={ok} checks={row['checks_passed']} identity={chk['passed']} "
            f"{json.dumps(row.get('vs_matrix'))} {row['secs']}s")
        if not ok:                                              # 不写摘要：下次还会重跑，不会被当成已完成
            bad.append(c.key)
            continue
        if c.style != "ENS" and not (store._dir(SET, batch, c.key) / "summary.json").exists():
            store.save(SET, batch, out, run_metrics(out, data.index, labels),
                       {"code_commit": code, "data_info": data.info, "purpose": "U3 朴素基线（不属于 V2-G2 预登记）"})
        frame = pd.concat([pd.DataFrame({"kind": "stock", "unit": stock.index.astype(str), "pnl": stock.to_numpy()}),
                           pd.DataFrame({"kind": "day", "unit": day.index.strftime("%Y-%m-%d"), "pnl": day.to_numpy()})],
                          ignore_index=True)
        _write_parquet(frame, ext / f"{c.key}.parquet")
    (root / f"run_{time.strftime('%Y%m%dT%H%M%S')}_{os.getpid()}.json").write_text(
        json.dumps({"code_commit": code, "data_info": data.info, "runs": rec, "bad": bad}, ensure_ascii=False, indent=1,
                   default=str), encoding="utf-8")
    return {"ran": len(rec), "bad": bad}


# ------------------------------------------------------------------ 第二步：附录（只读已存的结果）
def _extract(batch: str, key: str) -> tuple[pd.Series, pd.Series]:
    f = pd.read_parquet(store._dir(SET, batch) / EXTRACT / f"{key}.parquet")
    s, d = f[f["kind"] == "stock"], f[f["kind"] == "day"]
    return pd.Series(s["pnl"].to_numpy(), index=s["unit"]), pd.Series(d["pnl"].to_numpy(), index=pd.to_datetime(d["unit"]))


def hac_block(D: pd.DataFrame, lags20: int = BLOCK_MAIN) -> dict:
    n = len(D)
    return {"lag0": hac_test(D, 0), "nw_auto": hac_test(D, nw_lag(n)), f"lag{lags20}": hac_test(D, lags20)}


def compare(treat: list[pd.DataFrame], ctrl: list[pd.DataFrame], aum: float, n_boot: int) -> tuple[dict, dict]:
    P = panel(treat, ctrl, aum)
    res = {"boot": one_sided(P["d"].to_numpy(), BLOCK_MAIN, n_boot, SEED), "hac": hac_block(P["D"]),
           "estimands": {k: v for k, v in estimands(P).items() if not k.endswith("_by_phase")}}
    return res, P


def _levels(navs: list[pd.DataFrame], aum: float, common: pd.DatetimeIndex) -> dict:
    r = [(f["equity"] / f["equity"].shift().fillna(aum) - 1).reindex(common) for f in navs]
    n = len(common)
    return {"mean_ret_ann": float(np.mean([x.mean() * ANN for x in r])),
            "cagr": float(np.mean([(1 + x).prod() ** (ANN / n) - 1 for x in r]))}


def tier(batch: str, c: dict, *, n_boot: int, k: int = TOP_K) -> dict:
    mdir, bdir = store._dir("matrix", batch), store._dir(SET, batch)
    aum = float(c["aum"])
    ens = {arm: [_navf(mdir / x / "nav.parquet") for x in ks] for arm, ks in k_keys(c).items()}
    bk = k_keys(baseline_spec(c))
    rev = {arm: [_navf(bdir / x / "nav.parquet") for x in ks] for arm, ks in bk.items()}
    tr, ct = c["treatment"], c["control"]
    out = {"id": c["id"], "tier": c["tier"], "aum": c["aum"], "keys": {"ENS": k_keys(c), BASELINE: bk}}

    # K 块本身的 d_t（与确认性同一构造）→ HAC
    Pk = panel(ens[tr], ens[ct], aum)
    out["k_block"] = {"theta": float(Pk["d"].mean() * ANN), "n_days": int(len(Pk["d"])), "hac": hac_block(Pk["D"])}

    # 朴素基线
    base = {}
    base["rev5_x1_minus_x0"], Pr = compare(rev[tr], rev[ct], aum, n_boot)
    base["ens_minus_rev5"] = {arm: compare(ens[arm], rev[arm], aum, n_boot)[0] for arm in (ct, tr)}
    common = Pk["common"].intersection(Pr["common"])
    DD = Pk["D"].reindex(common) - Pr["D"].reindex(common)
    dd = DD.mean(axis=1)
    base["did"] = {"boot": one_sided(dd.to_numpy(), BLOCK_MAIN, n_boot, SEED), "hac": hac_block(DD),
                   "note": "（ENS 的 X1 − X0）−（REV5 的 X1 − X0），两边共同的日子"}
    base["levels"] = {f"{s}_{arm}": _levels(navs, aum, Pk["common"].intersection(Pr["common"]))
                      for s, src in (("ENS", ens), (BASELINE, rev)) for arm, navs in src.items()}
    out["baseline"] = base

    # 增益集中度
    conc, stocks = {}, {}
    for s, keys in (("ENS", k_keys(c)), (BASELINE, bk)):
        for arm, ks in keys.items():
            rows = []
            for p, key in zip(c["phases"], ks, strict=True):
                st, dy = _extract(batch, key)
                stocks[(s, arm, p)] = st
                rows.append({"phase": p, "key": key} | account_concentration(st, dy, k))
            conc[f"{s}_{arm}"] = {"by_phase": rows, "summary": _phase_summary(rows)}
    inc = {}
    for s in ("ENS", BASELINE):
        diff = pd.Series(dtype=float)
        for p in c["phases"]:
            diff = diff.add(stocks[(s, tr, p)].sub(stocks[(s, ct, p)], fill_value=0.0), fill_value=0.0)
        diff = diff / aum
        inc[s] = {"stock": concentration(diff, k)}
    inc["ENS"]["day"] = concentration(Pk["d"].set_axis(Pk["d"].index.strftime("%Y-%m-%d")), k)
    inc[BASELINE]["day"] = concentration(Pr["d"].set_axis(Pr["d"].index.strftime("%Y-%m-%d")), k)
    conc["increment_x1_minus_x0"] = inc
    out["concentration"] = conc
    return out


def analyze(batch: str, *, n_boot: int = B_MAIN, k: int = TOP_K, confirmatory: dict | None = None,
            specs: list[dict] | None = None) -> dict:
    """全部四档（specs 缺省 = matrix.CONFIRMATORY；测试只给一档）。confirmatory = G3 报告的 confirmatory.json
    （只读，用来并列确认性的数字、核对 d_t 一致）。"""
    tiers = [tier(batch, c, n_boot=n_boot, k=k) for c in (specs or CONFIRMATORY)]
    ref = {t["id"]: t for t in (confirmatory or {}).get("tiers", [])}
    for t in tiers:
        r = ref.get(t["id"])
        if r and r.get("main"):
            t["confirmatory_ref"] = {"status": r["status"], "theta": r["main"]["theta"], "se_boot": r["main"]["se_boot"],
                                     "p_one_sided": r["main"]["p_one_sided"], "ci95": r["main"]["ci95"],
                                     "theta_diff_vs_here": abs(r["main"]["theta"] - t["k_block"]["theta"])}
    lags = list(tiers[0]["k_block"]["hac"])
    holm_hac = {lg: holm({t["id"]: (t["k_block"]["hac"][lg]["p_one_sided_normal"] or 1.0) for t in tiers}) for lg in lags}
    consistent = {lg: {t["id"]: (h[t["id"]]["reject"] == (ref.get(t["id"], {}).get("holm") or {}).get("reject", False))
                       for t in tiers} for lg, h in holm_hac.items()}
    return {"batch": batch, "note": NOTE, "method": __doc__.split("\n", 1)[1].strip(), "top_k": k, "n_boot": n_boot,
            "block": BLOCK_MAIN, "seed": SEED, "baseline_style": BASELINE, "tiers": tiers,
            "hac_holm_descriptive": holm_hac, "hac_agrees_with_confirmatory": consistent}


# ------------------------------------------------------------------ 输出
def _pp(x) -> str:
    return "—" if x is None else f"{x * 100:+.2f}"


def _pct(x) -> str:
    return "—" if x is None else f"{x * 100:.1f}%"


def to_markdown(A: dict) -> str:
    L = [f"# U3 稳健性与描述性附录（批次 {A['batch']}）", "", f"> {A['note']}", "",
         "θ、区间均为年化百分点（pp，简单日收益差 × 252）；p 值只作描述。", "",
         "## 1. 朴素基线 REV5（A 股 5 日短期反转）", "",
         "| 档 | G3 确认性（X1 − X0） | REV5 上 X1 − X0 θ / p | 差中差 θ [95%] | ENS − REV5（X0）θ / p | ENS − REV5（X1）θ / p |",
         "|---|---|---|---|---|---|"]
    for t in A["tiers"]:
        b, cr = t["baseline"], t.get("confirmatory_ref") or {}
        r, d, e0, e1 = b["rev5_x1_minus_x0"]["boot"], b["did"]["boot"], b["ens_minus_rev5"]["X0"]["boot"], \
            b["ens_minus_rev5"]["X1"]["boot"]
        L.append(f"| {t['tier']} | {cr.get('status', '—')}，θ {_pp(cr.get('theta'))} | {_pp(r['theta'])} / {r['p_one_sided']:.3f} | "
                 f"{_pp(d['theta'])} [{_pp(d['ci95'][0])}, {_pp(d['ci95'][1])}] | {_pp(e0['theta'])} / {e0['p_one_sided']:.3f} | "
                 f"{_pp(e1['theta'])} / {e1['p_one_sided']:.3f} |")
    L += ["", "各臂水平（共同日上的年化算术均值 / 年化复利，4 个相位平均）：", "",
          "| 档 | ENS X0 | ENS X1 | REV5 X0 | REV5 X1 |", "|---|---|---|---|---|"]
    for t in A["tiers"]:
        lv = t["baseline"]["levels"]
        L.append(f"| {t['tier']} | " + " | ".join(f"{_pp(lv[k]['mean_ret_ann'])} / {_pp(lv[k]['cagr'])}"
                                              for k in ("ENS_X0", "ENS_X1", f"{BASELINE}_X0", f"{BASELINE}_X1")) + " |")
    L += ["", "## 2. 目标日聚类的 HAC 标准误（Driscoll–Kraay）", "",
          "| 档 | θ | 块自助 se / p（G3） | " + " | ".join(f"HAC {lg} se / p" for lg in A["hac_holm_descriptive"]) + " |",
          "|---|---|---|" + "---|" * len(A["hac_holm_descriptive"])]
    for t in A["tiers"]:
        cr, h = t.get("confirmatory_ref") or {}, t["k_block"]["hac"]
        cells = [f"{_pp(v['se_ann'])} / {v['p_one_sided_normal']:.3f}" for v in h.values()]
        L.append(f"| {t['tier']} | {_pp(t['k_block']['theta'])} | {_pp(cr.get('se_boot'))} / "
                 f"{cr.get('p_one_sided', float('nan')):.3f} | " + " | ".join(cells) + " |")
    agree = all(all(v.values()) for v in A["hac_agrees_with_confirmatory"].values())
    L += ["", f"按 HAC p 做同样的 Holm（只作对照）：与 G3 确认性的拒绝 / 不拒绝{'全部一致' if agree else '有不一致，见 JSON'}。",
          f"NW 自动滞后 = ⌊4 (n / 100)^(2/9)⌋（n = {A['tiers'][0]['k_block']['n_days']}）。", "",
          f"## 3. 增益集中度（前 {A['top_k']} 只股票 / 前 {A['top_k']} 个交易日）", "",
          "账户层面：4 个相位各自计算后取平均（总增益 ≤ 0 的相位不进\"占总增益\"的平均）。", "",
          "| 档 | 账户 | 股票：占总增益 / 占正增益 | 交易日：占总增益 / 占正增益 |", "|---|---|---|---|"]
    for t in A["tiers"]:
        for acc in ("ENS_X0", "ENS_X1", f"{BASELINE}_X0", f"{BASELINE}_X1"):
            s = t["concentration"][acc]["summary"]
            L.append(f"| {t['tier']} | {acc} | {_pct(s['stock_top_share_of_total_mean'])}（{s['stock_top_share_of_total_n']}/4）"
                     f" / {_pct(s['stock_top_share_of_positive_mean'])} | {_pct(s['day_top_share_of_total_mean'])}"
                     f"（{s['day_top_share_of_total_n']}/4） / {_pct(s['day_top_share_of_positive_mean'])} |")
    L += ["", "X1 相对 X0 的增量（逐股 = 4 个相位相加、每 1 元初始资金；逐日 = d_t）：", "",
          "| 档 | 策略 | 股票：总增量 / 前 5 占总增益 / 前 5 占正增益 / 前 5 亏损占总亏损 | 交易日：同左 |", "|---|---|---|---|"]
    for t in A["tiers"]:
        for s, v in t["concentration"]["increment_x1_minus_x0"].items():
            cells = [f"{_pp(x['total'])} / {_pct(x['top_share_of_total'])} / {_pct(x['top_share_of_positive'])} / "
                     f"{_pct(x['bottom_share_of_total_loss'])}" for x in (v["stock"], v["day"])]
            L.append(f"| {t['tier']} | {s} | " + " | ".join(cells) + " |")
    L += ["", "（逐股总增量单位：每 1 元初始资金的百分点，4 个相位相加；逐日总增量 = Σ d_t，同单位。）", "",
          "## 方法", "", A["method"], ""]
    return "\n".join(L)


def write(batch: str, A: dict, extra: dict | None = None) -> Path:
    """写到 matrix/<批次>/appendix_u3_<时间>/（同名已存在就加 -2、-3 …，不覆盖）。"""
    base = store._dir("matrix", batch)
    ts = time.strftime("%Y%m%dT%H%M%S")
    d, i = base / f"appendix_u3_{ts}", 2
    while d.exists():
        d, i = base / f"appendix_u3_{ts}-{i}", i + 1
    tmp = base / f".tmp_appendix_u3_{os.getpid()}"
    tmp.mkdir()
    (tmp / "appendix.json").write_text(json.dumps(A | (extra or {}), ensure_ascii=False, indent=1, default=str),
                                       encoding="utf-8")
    (tmp / "appendix.md").write_text(to_markdown(A), encoding="utf-8")
    tmp.rename(d)
    return d


def build(batch: str, *, n_boot: int = B_MAIN) -> Path:
    from quantmind.v2.arena.report import latest_report
    rep = latest_report(batch)
    conf = json.loads((rep / "confirmatory.json").read_text(encoding="utf-8")) if rep is not None else None
    t0 = time.time()
    A = analyze(batch, n_boot=n_boot, confirmatory=conf)
    runs = sorted(store._dir(SET, batch).glob("run_*.json"))
    return write(batch, A, {"code_commit": _commit(), "confirmatory_source": str(rep / "confirmatory.json") if rep else None,
                            "run_records": [str(p) for p in runs], "secs": round(time.time() - t0, 1)})


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="U3 稳健性与描述性附录")
    ap.add_argument("batch")
    ap.add_argument("--run", action="store_true", help="另跑 REV5 与 ENS 重跑（要全量数据，约 3 GB 内存）")
    ap.add_argument("--build", action="store_true", help="读已存结果，生成附录")
    ap.add_argument("--n-boot", type=int, default=B_MAIN)
    a = ap.parse_args(argv)
    rc = 0
    if a.run:
        r = run(a.batch, log=lambda s: print(s, flush=True))
        print("run:", json.dumps(r), flush=True)
        rc = 1 if r.get("bad") else 0
        if rc:
            return rc
    if a.build:
        print("appendix:", build(a.batch, n_boot=a.n_boot), flush=True)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
