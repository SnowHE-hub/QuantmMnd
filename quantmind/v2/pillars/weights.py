"""quantmind.v2.pillars.weights — A5：市场态势 → 四维权重（预登记 docs/work/tasks/V2-A5.md，参数在 configs/v2/pillars.yaml weights 段）.

按卡执行，不在这里做任何卡外的选择：
1. 样本：周频网格决策日；研究池内、四维分数都有、没有否决、入场可成交的股票；
   y = T+1 开盘（复权）→ 第 20 个交易日收盘的收益减同日样本等权平均（截面超额）；
2. 拟合（训练期）：每个态势各维平均 RankIC 取正部、归一，再按 n_s/(n_s+n0) 向等权收缩；没有出现的态势用等权；
3. 检验（评估期）：H1 = RankIC(态势权重) − RankIC(等权)，H2 = 前 20% 超额收益之差；移动块自助法中心化单侧 p，Holm（m=2）；
   块长、成本敏感性与描述性结果见卡 §4–§5。
所有函数都是纯计算（输入数据框 → 结果），读数据和写产物只在 load_* 与 run 里，便于用合成数据测试。
"""
from __future__ import annotations

import json
import subprocess
import time

import numpy as np
import pandas as pd

from quantmind.research.gpu.metrics import moving_block_bootstrap
from quantmind.v2.pillars.common import (
    OUT,
    PILLARS_OUT,
    REPO,
    Calendar,
    file_sig,
    git_head,
    latest,
    load_cfg,
    price_panel_path,
    to_ts,
    write_json,
    write_new,
)
from quantmind.v2.pillars.spec import PILLARS

SCORE_COLS = [f"score_{p}" for p in PILLARS]


def _loaded_code() -> dict:
    """实际加载的代码文件的 git blob 哈希（Judge 建议 3：快照里的 HEAD 不一定是加载的代码）。"""
    import hashlib
    from pathlib import Path
    out = {}
    for f in (Path(__file__), Path(__file__).with_name("score.py"), Path(__file__).with_name("common.py")):
        b = f.read_bytes()
        out[f.name] = hashlib.sha1(b"blob %d\0" % len(b) + b).hexdigest()
    return out


LOADED_CODE = _loaded_code()
STATES = ("offense", "range_rotation", "high_vol_defense", "liquidity_crisis", "ebb_recovery")


# ---------------------------------------------------------------- 纯计算
def rank_ic(g: pd.DataFrame, col: str, y: str = "y") -> float:
    """截面 Spearman：两列先转平均秩再做 Pearson。"""
    if len(g) < 3:
        return np.nan
    a, b = g[col].rank(), g[y].rank()
    if a.std() == 0 or b.std() == 0:
        return np.nan
    return float(np.corrcoef(a, b)[0, 1])


def daily_ic(panel: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
    """panel：as_of、ticker、各分数列、y。返回 index = as_of、列 = cols 的逐日 RankIC。"""
    return panel.groupby("as_of").apply(lambda g: pd.Series({c: rank_ic(g, c) for c in cols}), include_groups=False)


def fit_weights(train_ic: pd.DataFrame, states: pd.Series, n0: float) -> dict:
    """train_ic：逐日四维 RankIC（index as_of）；states：as_of → 态势。返回 {态势: {weights, raw, mean_ic, n}} 和 global。"""
    eq = np.full(len(SCORE_COLS), 1 / len(SCORE_COLS))
    out = {}

    def one(ic: pd.DataFrame) -> dict:
        n = int(len(ic))
        if n == 0:
            return {"weights": eq.tolist(), "raw": eq.tolist(), "mean_ic": [None] * len(SCORE_COLS), "n": 0, "rule": "absent → equal"}
        m = ic[SCORE_COLS].mean().to_numpy()
        r = np.maximum(np.nan_to_num(m, nan=0.0), 0.0)
        raw = r / r.sum() if r.sum() > 0 else eq
        lam = n / (n + n0)
        w = lam * raw + (1 - lam) * eq
        return {"weights": w.tolist(), "raw": raw.tolist(), "mean_ic": m.tolist(), "n": n, "shrink_lambda": lam,
                "rule": "positive-part mean RankIC, normalized, shrunk to equal" if r.sum() > 0 else "all <= 0 → equal, shrunk"}

    st = states.reindex(train_ic.index)
    for s in STATES:
        out[s] = one(train_ic[st == s])
    out["global"] = one(train_ic)
    return out


def composite(panel: pd.DataFrame, w: np.ndarray) -> pd.Series:
    return pd.Series(panel[SCORE_COLS].to_numpy() @ np.asarray(w, dtype=float), index=panel.index)


def top_set(g: pd.DataFrame, col: str, share: float) -> pd.Index:
    """当日样本里按 col 从高到低取前 share（并列按代码排序，结果确定）；至少 1 只。"""
    k = max(1, int(round(share * len(g))))
    return g.sort_values([col, "ticker"], ascending=[False, True]).head(k)["ticker"]


def eval_daily(panel: pd.DataFrame, states: pd.Series, weights: dict, share: float) -> pd.DataFrame:
    """评估期逐日：两种合成分的 RankIC、前 share 组合的平均超额、换手（相邻决策日名单变动比例）、差值。"""
    eq = np.full(len(SCORE_COLS), 1 / len(SCORE_COLS))
    rows, prev = [], {"reg": None, "eq": None, "glob": None}
    for d, g in panel.groupby("as_of", sort=True):
        s = states.get(d)
        if s not in weights:                               # 未知态势：显式报错，不静默回退等权（Judge P1.2-A5 建议 2）
            raise KeyError(f"no weights for regime state {s!r} on {d}")
        w = np.asarray(weights[s]["weights"])
        g = g.copy()
        g["c_reg"], g["c_eq"], g["c_glob"] = composite(g, w), composite(g, eq), composite(g, weights["global"]["weights"])
        r = {"as_of": d, "state": s, "n": int(len(g))}
        for k in ("reg", "eq", "glob"):
            r[f"ic_{k}"] = rank_ic(g, f"c_{k}")
            t = top_set(g, f"c_{k}", share)
            r[f"top_{k}"] = float(g.set_index("ticker").loc[t, "y"].mean())
            r[f"turn_{k}"] = np.nan if prev[k] is None else 1 - len(set(t) & prev[k]) / max(1, len(t))
            prev[k] = set(t)
        rows.append(r)
    e = pd.DataFrame(rows).set_index("as_of")
    e["d1"] = e["ic_reg"] - e["ic_eq"]
    e["d2"] = e["top_reg"] - e["top_eq"]
    e["d1_glob"] = e["ic_glob"] - e["ic_eq"]
    e["d2_glob"] = e["top_glob"] - e["top_eq"]
    return e


def boot_test(x: np.ndarray, block: int, n_boot: int, seed: int) -> dict:
    """中心化单侧 p（H0: θ ≤ 0）、双侧 95% 区间（展示用）、自助标准差、Monte Carlo 误差。"""
    x = np.asarray(x, dtype=float)
    x = x[np.isfinite(x)]
    n = len(x)
    if n < 2:
        return {"n": n, "theta": None, "p_one_sided": None}
    b = max(1, min(int(block), n))
    th = float(x.mean())
    boots = moving_block_bootstrap(x, b, n_boot=n_boot, seed=seed)
    p = float((1 + np.sum(boots - th >= th)) / (n_boot + 1))
    return {"n": n, "block": b, "theta": th, "p_one_sided": p, "p_mc_se": float(np.sqrt(p * (1 - p) / n_boot)),
            "ci95": [float(np.percentile(boots, 2.5)), float(np.percentile(boots, 97.5))], "boot_sd": float(boots.std(ddof=1))}


def holm(ps: list[float | None], alpha: float) -> list[bool]:
    """Holm step-down（单侧 p）；缺失的 p 按 1 处理（不从族里拿掉）。"""
    p = np.array([1.0 if v is None else v for v in ps])
    order = np.argsort(p)
    m = len(p)
    ok = np.zeros(m, dtype=bool)
    for r, i in enumerate(order):
        if p[i] <= alpha / (m - r):
            ok[i] = True
        else:
            break
    return ok.tolist()


def politis_white(x: np.ndarray) -> int:
    """Politis–White（2004）/ Patton–Politis–White（2009 修正）的移动 / 循环块自助法最优块长。"""
    x = np.asarray(x, dtype=float)
    x = x[np.isfinite(x)] - np.nanmean(x)
    n = len(x)
    if n < 8:
        return 1
    kn = max(5, int(np.sqrt(np.log10(n))))
    mmax = int(np.ceil(np.sqrt(n))) + kn
    c = 2 * np.sqrt(np.log10(n) / n)
    acf = np.array([np.sum(x[: n - k] * x[k:]) / np.sum(x * x) for k in range(mmax + kn + 1)])
    mhat = None
    for m in range(1, mmax + 1):
        if np.all(np.abs(acf[m: m + kn]) < c):
            mhat = m
            break
    if mhat is None:
        mhat = mmax
    M = min(2 * mhat, mmax)
    gam = np.array([np.sum(x[: n - k] * x[k:]) / n for k in range(M + 1)])
    lam = lambda t: np.where(np.abs(t) <= 0.5, 1.0, np.where(np.abs(t) <= 1, 2 * (1 - np.abs(t)), 0.0))  # noqa: E731
    ks = np.arange(-M, M + 1)
    g = np.sum(lam(ks / M) * np.abs(ks) * gam[np.abs(ks)])
    s = np.sum(lam(ks / M) * gam[np.abs(ks)])
    dcb = (4 / 3) * s ** 2
    if dcb <= 0:
        return 1
    b = (2 * g ** 2 / dcb) ** (1 / 3) * n ** (1 / 3)
    return int(max(1, min(round(b), n // 2)))


def state_pillar_ic(ic: pd.DataFrame, states: pd.Series, block: int, n_boot: int, seed: int,
                    ci_min_dates: int | None = None) -> list[dict]:
    """各态势 × 各维的平均 RankIC 与块自助 95% 区间（描述性）。"""
    out = []
    st = states.reindex(ic.index)
    for s in (*STATES, "all"):
        sub = ic if s == "all" else ic[st == s]
        for c in SCORE_COLS:
            if ci_min_dates and len(sub) < int(ci_min_dates):   # 小样本：只给点估计（Judge 建议 5；v1 的配置为 null，行为不变）
                t = {"theta": float(sub[c].mean()) if len(sub) else None, "ci95": None}
            else:
                t = boot_test(sub[c].to_numpy(), min(block, max(1, len(sub) // 2)), n_boot, seed) if len(sub) >= 2 else {"n": len(sub)}
            out.append({"state": s, "pillar": c[6:], "n_dates": int(len(sub)), "mean_ic": t.get("theta"), "ci95": t.get("ci95")})
    return out


def decide(tests: dict, cfg: dict) -> dict:
    """卡 §4 的判定：Holm（m=2）；未检测到时看区间上沿是否 ≥ 经济阈值。"""
    W = cfg["weights"]
    ok = holm([tests["H1"]["main"].get("p_one_sided"), tests["H2"]["main"].get("p_one_sided")], float(W["alpha"]))
    out = {}
    for (h, econ), passed in zip((("H1", float(W["econ_ic"])), ("H2", float(W["econ_top_ret"]))), ok, strict=True):
        t = tests[h]
        if t.get("invalid"):
            out[h] = {"verdict": "无法进行可靠推断", "reason": t["invalid"]}
            continue
        main = t["main"]
        v = {"holm_pass": passed, "theta": main["theta"], "p_one_sided": main["p_one_sided"], "ci95": main["ci95"]}
        if passed:
            v["verdict"] = "检测到正向差异"
            sens = [k for k, r in t["sensitivity"].items() if not holm(
                [r.get("p_one_sided"), tests["H2" if h == "H1" else "H1"]["sensitivity"].get(k, {}).get("p_one_sided")],
                float(W["alpha"]))[0]]
            if sens:
                v["note_block_sensitive"] = sens
            if h == "H2":
                cs = [c for c, r in t["cost"].items() if (r.get("p_one_sided") or 1) > float(W["cost_p_uncorrected"])]
                if cs:
                    v["note_cost_sensitive"] = cs
        else:
            v["verdict"] = "未检测到正向差异"
            v["ci_upper_ge_econ"] = bool(main["ci95"][1] >= econ)
            v["econ_threshold"] = econ
        out[h] = v
    return out


# ---------------------------------------------------------------- 数据
def weekly_grid(lo, hi) -> list[pd.Timestamp]:
    from quantmind.line_a.f8_books import extended_grid
    from quantmind.research.gpu.folds import calendar_and_grid
    from quantmind.v2.pillars.common import ROOT
    _, frozen = calendar_and_grid(ROOT)
    full = pd.DatetimeIndex(pd.to_datetime(pd.read_parquet(ROOT / "data/lake/trade_cal_sse.parquet")["cal_date"].astype(str)))
    # 网格在完整日历上延伸（冻结网格的末日 2026-09-15 必须在日历里），再截取 [lo, hi]
    full = full.sort_values()
    return [d for d in extended_grid(full, frozen) if pd.Timestamp(lo) <= d <= pd.Timestamp(hi)]


def load_scores(dates, rule_version: str) -> tuple[pd.DataFrame, list[dict]]:
    base = PILLARS_OUT / "scores" / rule_version
    parts, sigs = [], []
    for d in dates:
        p = base / f"{pd.Timestamp(d).date()}.parquet"
        if not p.exists():
            raise FileNotFoundError(str(p))
        x = pd.read_parquet(p, columns=["in_pool", "veto", *SCORE_COLS]).reset_index()
        x["as_of"] = pd.Timestamp(d)
        parts.append(x)
        sigs.append(file_sig(p))
    return pd.concat(parts, ignore_index=True), sigs


def forward_excess_raw(dates, tickers, h: int) -> pd.DataFrame:
    """每个 (决策日, 股票)：T+1 开盘复权入场、第 h 个交易日收盘出场的收益；不可成交（停牌 / 开盘涨停）或持有期超出面板为空。"""
    from quantmind.v2.pillars.sources import read
    dates = sorted(pd.Timestamp(d) for d in dates)
    p = price_panel_path()
    import pyarrow.compute as pc
    import pyarrow.dataset as pds
    last = pc.max(pds.dataset(str(p)).to_table(columns=["trade_date"]).column(0)).as_py()
    cal = Calendar.load().days
    cal = cal[cal <= pd.Timestamp(last)]                   # 交易日历 = 价格面板的日期（folds.calendar_and_grid 断言过）
    # 按年分批读（全期一次读进来在 3G 单元里会被 OOM 杀掉）。每批只读 [第一个决策日, 最后一个出场日]：
    # 入场日停牌的本来就不可成交，所以收盘价的沿用只需从决策日起，结果与一次读全期相同
    rows = []
    for _, ds in pd.Series(dates).groupby(pd.Series(dates).dt.year):
        plan = []
        for d in ds:
            i = cal.searchsorted(d, side="right")          # T+1
            if i + h - 1 < len(cal):
                plan.append((d, cal[i], cal[i + h - 1]))
        if not plan:
            continue
        lo, hi = plan[0][0], plan[-1][2]
        px = read(p, ["ts_code", "trade_date", "open", "close", "vol", "adj_factor"], "trade_date", lo, hi, tickers)
        px["trade_date"] = to_ts(px["trade_date"])
        px = px.drop_duplicates(["trade_date", "ts_code"], keep="last")
        sub = cal[(cal >= lo) & (cal <= hi)]
        w = {c: px.pivot(index="trade_date", columns="ts_code", values=c).reindex(sub) for c in ("open", "close", "vol", "adj_factor")}
        del px
        adj = w["adj_factor"].ffill()
        o_adj, c_adj = w["open"] * adj, (w["close"] * adj).ffill()
        lim = read(latest("stk_limit"), ["ts_code", "trade_date", "up_limit"], "trade_date", lo, hi, tickers)
        lim["trade_date"] = to_ts(lim["trade_date"])
        lim = lim[lim["trade_date"].isin([e for _, e, _ in plan])]
        up = lim.drop_duplicates(["trade_date", "ts_code"]).pivot(index="trade_date", columns="ts_code", values="up_limit") \
            .reindex(index=sub, columns=w["open"].columns)
        for d, e, x in plan:
            ok = (w["vol"].loc[e] > 0) & w["open"].loc[e].notna() & ~(w["open"].loc[e] >= up.loc[e] - 1e-9)
            r = c_adj.loc[x] / o_adj.loc[e] - 1
            rows.append(pd.DataFrame({"as_of": d, "ticker": r.index, "ret": r.where(ok).to_numpy(), "entry": e, "exit": x}))
        del w, adj, o_adj, c_adj, up, lim
    return pd.concat(rows, ignore_index=True)


def build_panel(scores: pd.DataFrame, fwd: pd.DataFrame) -> pd.DataFrame:
    """卡 §2 的样本与截面超额 y。"""
    s = scores[scores["in_pool"].astype(bool) & ~scores["veto"].astype(bool)].dropna(subset=SCORE_COLS)
    p = s.merge(fwd, on=["as_of", "ticker"], how="inner").dropna(subset=["ret"])
    p["y"] = p["ret"] - p.groupby("as_of")["ret"].transform("mean")
    return p.reset_index(drop=True)


def _git_dirty(paths: list[str]) -> bool:
    r = subprocess.run(["git", "-C", str(REPO), "status", "--porcelain", "--", *paths], capture_output=True, text=True, timeout=30)
    return bool(r.stdout.strip())


def _card_info() -> dict:
    def g(*a):
        return subprocess.run(["git", "-C", str(REPO), *a], capture_output=True, text=True, timeout=30).stdout.strip()
    return {"card": "docs/work/tasks/V2-A5.md", "first_commit": g("log", "--diff-filter=A", "--format=%h %cI", "--", "docs/work/tasks/V2-A5.md"),
            "blob_at_head": g("rev-parse", "HEAD:docs/work/tasks/V2-A5.md")}


# ---------------------------------------------------------------- 运行
def run(allow_dirty: bool = False, log=print) -> dict:
    cfg = load_cfg()
    W = cfg["weights"]
    code_paths = ["quantmind/v2/pillars", "configs/v2/pillars.yaml", "scripts/v2/build_pillars.py"]
    if not allow_dirty and _git_dirty(code_paths):
        raise RuntimeError("uncommitted changes in A5 code / config; commit first (card §7.4)")
    od = PILLARS_OUT / "weights" / W["weights_version"]
    if (od / "report.json").exists():
        raise FileExistsError(f"{od} already has results; never rewritten")
    t0 = time.time()
    tr_dates = weekly_grid(*W["train"])
    ev_dates = weekly_grid(*W["eval"])
    reg = pd.read_parquet(OUT / W["regime_file"])
    states = reg["state"].where(~reg["warmup"].astype(bool))
    scores, sigs = load_scores(tr_dates + ev_dates, W["scores_rule_version"])
    fwd = forward_excess_raw(tr_dates + ev_dates, sorted(scores["ticker"].unique()), int(W["horizon_td"]))
    panel = build_panel(scores, fwd)
    tr_end, ev_end = pd.Timestamp(W["train"][1]), pd.Timestamp(W["eval"][1])
    exit_of = fwd.groupby("as_of")["exit"].first()
    tr = panel[panel["as_of"].isin([d for d in tr_dates if d in exit_of.index and exit_of[d] <= tr_end])]
    ev = panel[panel["as_of"].isin([d for d in ev_dates if d in exit_of.index and exit_of[d] <= ev_end])]
    n_by_date = ev.groupby("as_of").size()
    small = n_by_date.index[n_by_date < int(W["min_names"])]
    ev = ev[~ev["as_of"].isin(small)]
    tr = tr[tr["as_of"].map(states).notna()]
    ev = ev[ev["as_of"].map(states).notna()]
    log(f"[weights] train {tr['as_of'].nunique()} dates, eval {ev['as_of'].nunique()} dates, {time.time() - t0:.0f}s")
    tr_ic = daily_ic(tr, SCORE_COLS)
    weights = fit_weights(tr_ic, states, float(W["shrink_n0"]))
    od.mkdir(parents=True, exist_ok=True)
    wj = {"weights_version": W["weights_version"], "pillars": list(PILLARS), "weights": weights,
          "train_dates": [str(d.date()) for d in tr_ic.index]}
    if (od / "weights.json").exists():                     # 中断的上一次运行留下的：内容必须相同（不覆盖）
        old = json.loads((od / "weights.json").read_text(encoding="utf-8"))
        if json.dumps(old, sort_keys=True, default=str) != json.dumps(json.loads(json.dumps(wj, default=str)), sort_keys=True):
            raise RuntimeError("weights.json from an earlier run differs; refusing to overwrite")
    else:
        write_json(od / "weights.json", wj)
    e = eval_daily(ev, states, weights, float(W["top_share"]))
    B, seed, blk = int(W["n_boot"]), int(W["seed"]), int(W["block"])
    invalid = None if len(e) >= int(W["min_eval_dates"]) else f"eval dates {len(e)} < {W['min_eval_dates']}"
    tests = {}
    pw = {h: politis_white(e[c].to_numpy()) for h, c in (("H1", "d1"), ("H2", "d2"))}
    for h, c in (("H1", "d1"), ("H2", "d2")):
        sens = {f"block_{b}": boot_test(e[c].to_numpy(), b, B, seed) for b in W["block_sensitivity"]}
        sens["politis_white"] = boot_test(e[c].to_numpy(), pw[h], B, seed) | {"pw_block": pw[h]}
        tests[h] = {"main": boot_test(e[c].to_numpy(), blk, B, seed), "sensitivity": sens, "invalid": invalid}
    tests["H2"]["cost"] = {str(cr): boot_test((e["d2"] - cr * (e["turn_reg"] - e["turn_eq"])).to_numpy(), blk, B, seed)
                           for cr in W["cost_roundtrip"]}
    verdict = decide(tests, cfg)
    half = e.index[len(e) // 2]
    desc = {
        "state_pillar_ic_train": state_pillar_ic(tr_ic, states, blk, B, seed, W["ci_min_dates"]),
        "state_pillar_ic_eval": state_pillar_ic(daily_ic(ev, SCORE_COLS), states, blk, B, seed, W["ci_min_dates"]),
        "eval_by_state": {s: {"d1_mean": float(g["d1"].mean()), "d2_mean": float(g["d2"].mean()), "n": int(len(g))}
                          for s, g in e.groupby("state")},
        "global_vs_equal": {"d1": boot_test(e["d1_glob"].to_numpy(), blk, B, seed), "d2": boot_test(e["d2_glob"].to_numpy(), blk, B, seed)},
        "halves": {"first": e.loc[:half, ["d1", "d2"]].mean().to_dict(), "second": e.loc[half:, ["d1", "d2"]].iloc[1:].mean().to_dict()},
        "by_year": e.groupby(e.index.year)[["d1", "d2"]].mean().to_dict(),
        "turnover_mean": e[["turn_reg", "turn_eq", "turn_glob"]].mean().to_dict(),
        "mde": {h: (1.959964 + 0.841621) * tests[h]["main"]["boot_sd"] for h in ("H1", "H2") if tests[h]["main"].get("boot_sd")},
        "eval_mean_ic": e[["ic_reg", "ic_eq", "ic_glob"]].mean().to_dict(),
        "eval_mean_top": e[["top_reg", "top_eq", "top_glob"]].mean().to_dict(),
        "dates_dropped_min_names": [str(d.date()) for d in small],
    }
    for name, df in (("eval_daily.parquet", e.reset_index()), ("train_ic_daily.parquet", tr_ic.reset_index())):
        if not write_new(od / name, df):                   # 中断的上一次运行留下的同名文件：必须逐位相同，否则报错（不覆盖）
            pd.testing.assert_frame_equal(pd.read_parquet(od / name), df, check_exact=True)
    snap = {"card": _card_info(), "code_commit": git_head(), "code_loaded": LOADED_CODE, "params": W, "scores_files_sha256": [s["sha256"] for s in sigs],
            "price_panel": file_sig(price_panel_path()), "regime": file_sig(OUT / W["regime_file"]),
            "stk_limit": file_sig(latest("stk_limit")), "seconds": round(time.time() - t0, 1),
            "built_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    sn = od / "snapshot.json"
    write_json(sn if not sn.exists() else od / f"snapshot_rerun_{time.strftime('%Y%m%dT%H%M%S')}.json", snap)
    rep = {"weights_version": W["weights_version"], "verdict": verdict, "tests": tests, "descriptive": desc,
           "n_train_dates": int(len(tr_ic)), "n_eval_dates": int(len(e)),
           "eval_span": [str(e.index.min().date()), str(e.index.max().date())]}
    write_json(od / "report.json", rep)
    log(f"[weights] -> {od} ({time.time() - t0:.0f}s)")
    log(json.dumps(verdict, ensure_ascii=False, default=str))
    return rep
