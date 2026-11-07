#!/usr/bin/env python
"""scripts/v2/veto_event_study.py — V1 否决规则事件研究（预登记 docs/v2/prereg/V1_veto_event_study.md）.

  PYTHONPATH=. python scripts/v2/veto_event_study.py events  --tag r1            # 只提取事件与计数（不读价格）
  PYTHONPATH=. python scripts/v2/veto_event_study.py run     --tag r1 --segment dev
  PYTHONPATH=. python scripts/v2/veto_event_study.py run     --tag r1 --segment holdout
  PYTHONPATH=. python scripts/v2/veto_event_study.py verdict --tag r1            # 合并两段：Holm、档位、功效
  PYTHONPATH=. python scripts/v2/veto_event_study.py counterfactual --tag r1

- 只读本地数据（数据湖最新快照、v6 价格面板、pillars-v4 评分产物、公告分类缓存）；0 次 API 调用。
- 输出 data/line_a_v2/v2/veto_event_study/<tag>/，同名文件已存在就拒绝（换 tag），不覆盖。
- 常数一律来自 docs/v2/prereg/V1_constants.json，清单里记它的 sha256 与代码提交号。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from quantmind.v2.pillars.common import load_cfg, write_json  # noqa: E402
from quantmind.v2.veto_study import car as carmod  # noqa: E402
from quantmind.v2.veto_study.constants import load_constants  # noqa: E402
from quantmind.v2.veto_study.counterfactual import (  # noqa: E402
    run_counterfactual,
    summarize_counterfactual,
)
from quantmind.v2.veto_study.data import (  # noqa: E402
    STUDY_OUT,
    _all_tickers,
    event_grid_days,
    load_event_tables,
    load_float_share,
    load_limits,
    load_market,
    load_scores_all,
    weekly_grid,
)
from quantmind.v2.veto_study.events import (  # noqa: E402
    RULES,
    Grid,
    attach_pool,
    extract_events,
    summarize_events,
)

DATE_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}\.parquet$")


def log(msg: str) -> None:
    print(f"{time.strftime('%H:%M:%S')} {msg}", flush=True)


def git_head() -> str | None:
    try:
        return subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def out_dir(tag: str) -> Path:
    d = STUDY_OUT / tag
    d.mkdir(parents=True, exist_ok=True)
    return d


def fresh(p: Path) -> Path:
    if p.exists():
        raise FileExistsError(f"{p} exists; use another --tag (outputs are never overwritten)")
    return p


def manifest_add(d: Path, step: str, payload: dict, const: dict) -> None:
    p = d / "manifest.json"
    m = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"tag": d.name, "steps": []}
    m["steps"].append({"step": step, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "git_head": git_head(),
                       "constants_sha256": const["_sha256"], "constants_path": const["_path"], **payload})
    write_json(p, m)


def _jsonable(o):
    if isinstance(o, dict):
        return {str(k): _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_jsonable(v) for v in o]
    if isinstance(o, (np.floating, float)):
        return None if not np.isfinite(o) else float(o)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.bool_,)):
        return bool(o)
    if isinstance(o, (pd.Timestamp,)):
        return str(o.date())
    return o


# ---------------------------------------------------------------- events
def cmd_events(a) -> int:
    const, cfg = load_constants(), load_cfg()
    d = out_dir(a.tag)
    p_ev = fresh(d / "events.parquet")
    days = event_grid_days(const)
    tickers = _all_tickers()
    grid = Grid(days, tickers)
    log(f"[events] grid {days[0].date()}..{days[-1].date()} {len(days)} days × {len(tickers)} tickers")
    tables, used = load_event_tables(cfg, hi=const["event_last"], log=log)
    fs, used_fs = load_float_share(days, tickers)
    ev, info = extract_events(grid, tables, fs, cfg, const)
    scores = load_scores_all(cfg["rule_version"], hi=const["event_last"], log=log)
    ev = attach_pool(ev, scores, grid, int(const["pool_grid_max_lag_td"]))
    ev["segment"] = carmod.segment_of(ev["d0"], const)
    ev.to_parquet(p_ev)
    summ = {"rules": summarize_events(ev, const), "extraction": info, "rule_version": cfg["rule_version"],
            "event_range": [const["event_first"], const["event_last"]], "n_grid_days": int(len(days)), "n_tickers": int(len(tickers))}
    write_json(d / "events_summary.json", _jsonable(summ))
    manifest_add(d, "events", {"inputs": used | used_fs, "n_events": int(len(ev)), "n_in_pool": int(ev["in_pool"].sum())}, const)
    log(f"[events] wrote {p_ev} ({len(ev)} onsets, {int(ev['in_pool'].sum())} in pool)")
    for r in RULES:
        s = summ["rules"][r]
        log(f"  {r}: all {s['onsets_all_stocks']}, in_pool {s['in_pool']} (dev {s['in_pool_dev']}, holdout {s['in_pool_holdout']})")
    return 0


# ---------------------------------------------------------------- run
def cmd_run(a) -> int:
    const, cfg = load_constants(), load_cfg()
    d = out_dir(a.tag)
    seg = a.segment
    p_car = fresh(d / f"car_{seg}.parquet")
    ev = pd.read_parquet(d / "events.parquet")
    ev = ev[(ev["segment"] == seg) & ev["in_pool"]].copy()
    if ev.empty:
        log(f"[run] no in-pool events in segment {seg}")
        return 2
    m = load_market(log=log)
    limits, lim_sig = load_limits(sorted(ev["d0"].unique()))
    ev = carmod.attach_market(ev, m, limits)
    n0 = len(ev)
    sample = ev[ev["has_price_row"] & ev["traded_d0"]].copy()
    dropped = {"no_price_row": int((~ev["has_price_row"]).sum()), "suspended_d0": int((ev["has_price_row"] & ~ev["traded_d0"]).sum())}
    log(f"[run] segment {seg}: {n0} in-pool events, sample {len(sample)}, dropped {dropped}")
    scores = load_scores_all(cfg["rule_version"], hi=const["event_last"], log=log)
    car = carmod.compute_car(sample, m, scores, const, log=log)
    car.to_parquet(p_car)
    st = carmod.stats_table(car, const)
    write_json(d / f"stats_{seg}.json", _jsonable(st))
    manifest_add(d, f"run_{seg}", {"inputs": m.used | {"stk_limit": lim_sig}, "n_in_pool": n0, "n_sample": int(len(car)),
                                   "dropped": dropped, "limit_down_d0": int(car["limit_down_d0"].sum()),
                                   "already_vetoed_other": int(car["already_vetoed_other"].sum())}, const)
    hp = str(const["primary_window_td"])
    for r in RULES:
        s = st["match"][r][hp]
        if s.get("n"):
            log(f"  {r}: n={s['n']} car_match_{hp}d mean={s['mean']:+.4f} ci=[{s['ci_lo']:+.4f},{s['ci_hi']:+.4f}] p={s['p_boot']:.3f}")
        else:
            log(f"  {r}: n=0")
    return 0


# ---------------------------------------------------------------- verdict
def cmd_verdict(a) -> int:
    const = load_constants()
    d = out_dir(a.tag)
    p_out = fresh(d / "verdict.json")
    parts = [pd.read_parquet(d / f"car_{s}.parquet") for s in ("dev", "holdout") if (d / f"car_{s}.parquet").exists()]
    if not parts:
        log("[verdict] no car_*.parquet")
        return 2
    car = pd.concat(parts, ignore_index=True)
    v = carmod.verdict(car, const)
    v["segments_present"] = sorted(car["segment"].unique().tolist())
    write_json(p_out, _jsonable(v))
    write_json(d / "power.json", _jsonable(v["power"]))
    manifest_add(d, "verdict", {"n_events": int(len(car)), "segments": v["segments_present"]}, const)
    for r in RULES:
        x = v["rules"][r]
        log(f"  {r}: n={x['n']} mean={x.get('mean')} ci={x.get('ci')} p_H={x.get('p_holm')} → {x['tier']} {x.get('notes')}")
    return 0


# ---------------------------------------------------------------- counterfactual
def cmd_counterfactual(a) -> int:
    const, cfg = load_constants(), load_cfg()
    d = out_dir(a.tag)
    p_out = fresh(d / "counterfactual.parquet")
    scores = load_scores_all(cfg["rule_version"], hi=const["event_last"], log=log)
    grid = weekly_grid(sorted(scores))
    grid = [g for g in grid if pd.Timestamp(const["event_first"]) <= g <= pd.Timestamp(const["event_last"])]
    log(f"[counterfactual] {len(grid)} weekly decision days {grid[0].date()}..{grid[-1].date()}")
    m = load_market(log=log)
    limits, lim_sig = load_limits(grid)
    cf, members = run_counterfactual(m, scores, grid, limits, const, log=log)
    cf.to_parquet(p_out)
    members.to_parquet(d / "counterfactual_members.parquet")
    summ = summarize_counterfactual(cf, const)
    write_json(d / "counterfactual_summary.json", _jsonable(summ))
    manifest_add(d, "counterfactual", {"inputs": m.used | {"stk_limit": lim_sig}, "n_dates": int(cf["g"].nunique()),
                                       "grid": [str(g.date()) for g in grid[:3]] + ["..."] + [str(g.date()) for g in grid[-3:]]}, const)
    for N, b in summ.items():
        x = b["all"]
        log(f"  {N}: dates {x['n_dates']}, mean removed/date {x['mean_n_removed']:.2f}, r_all {x['r_all']:+.4f} r_veto {x['r_veto']:+.4f} "
            f"removed {x['r_removed']} replaced {x['r_replaced']}")
    return 0


# ---------------------------------------------------------------- check：状态矩阵 vs 四维特征的否决列
def cmd_check(a) -> int:
    """在每个四维决策日 g 上，把本研究重算的六条状态与 features/<g>.parquet 的 veto_* 列（研究池内）逐只比对。不读价格。"""
    from quantmind.v2.pillars.features import features_dir
    from quantmind.v2.veto_study.events import compute_states
    const, cfg = load_constants(), load_cfg()
    d = out_dir(a.tag)
    p_out = fresh(d / "state_check.json")
    days = event_grid_days(const)
    tickers = _all_tickers()
    grid = Grid(days, tickers)
    tables, _ = load_event_tables(cfg, hi=const["event_last"], log=log)
    fs, _ = load_float_share(days, tickers)
    states, _, _ = compute_states(grid, tables, fs, cfg, const)
    fd = features_dir(cfg["rule_version"])
    res = {r: {"both": 0, "only_feature": 0, "only_state": 0, "unknown_feature": 0, "examples_only_feature": [], "examples_only_state": []}
           for r in RULES}
    n_dates = 0
    for p in sorted(fd.glob("2*.parquet")):
        if not DATE_NAME.match(p.name):          # 跳过 .conflict-* 等非日期文件
            continue
        g = pd.Timestamp(p.stem)
        if g < pd.Timestamp(const["event_first"]) or g > pd.Timestamp(const["event_last"]) or g not in set(days):
            continue
        f = pd.read_parquet(p, columns=["in_pool", *RULES])
        f = f[f["in_pool"].astype(bool)]
        gi = int(np.searchsorted(days.values, g.to_datetime64()))
        jj = f.index.map(grid.col)
        ok = jj.notna()
        f, jj = f[ok], jj[ok].astype(int).to_numpy()
        n_dates += 1
        for r in RULES:
            col = f[r]
            unk = col.isna()
            hit_f = (~unk) & (col.astype(str) != "")
            hit_s = states[r][gi, jj]
            res[r]["both"] += int((hit_f.to_numpy() & hit_s).sum())
            res[r]["only_feature"] += int((hit_f.to_numpy() & ~hit_s).sum())
            res[r]["only_state"] += int((~hit_f.to_numpy() & ~unk.to_numpy() & hit_s).sum())
            res[r]["unknown_feature"] += int(unk.sum())
            for t in f.index[hit_f.to_numpy() & ~hit_s][:2]:
                if len(res[r]["examples_only_feature"]) < 12:
                    res[r]["examples_only_feature"].append(f"{g.date()} {t} {col[t]}")
            for t in f.index[~hit_f.to_numpy() & ~unk.to_numpy() & hit_s][:2]:
                if len(res[r]["examples_only_state"]) < 12:
                    res[r]["examples_only_state"].append(f"{g.date()} {t}")
    for r in RULES:
        tot = res[r]["both"] + res[r]["only_feature"] + res[r]["only_state"]
        res[r]["agreement"] = res[r]["both"] / tot if tot else None
        log(f"  {r}: both {res[r]['both']} only_feature {res[r]['only_feature']} only_state {res[r]['only_state']} "
            f"unknown {res[r]['unknown_feature']} agreement {res[r]['agreement']}")
    write_json(p_out, _jsonable({"n_dates": n_dates, "rules": res, "features_dir": str(fd)}))
    manifest_add(d, "check", {"n_dates": n_dates}, const)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("events", cmd_events), ("run", cmd_run), ("verdict", cmd_verdict), ("counterfactual", cmd_counterfactual),
                     ("check", cmd_check)):
        s = sub.add_parser(name)
        s.add_argument("--tag", required=True)
        if name == "run":
            s.add_argument("--segment", choices=["dev", "holdout"], required=True)
        s.set_defaults(fn=fn)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
