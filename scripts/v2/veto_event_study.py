#!/usr/bin/env python
"""scripts/v2/veto_event_study.py — V1 否决规则事件研究（预登记 docs/v2/prereg/V1_veto_event_study.md）.

  PYTHONPATH=. python scripts/v2/veto_event_study.py events  --tag r1            # 只提取事件与计数（不读价格）
  PYTHONPATH=. python scripts/v2/veto_event_study.py run     --tag r1 --segment dev
  PYTHONPATH=. python scripts/v2/veto_event_study.py run     --tag r1 --segment holdout
  PYTHONPATH=. python scripts/v2/veto_event_study.py verdict --tag r1            # 合并两段：Holm、档位、功效
  PYTHONPATH=. python scripts/v2/veto_event_study.py counterfactual --tag r1
  PYTHONPATH=. python scripts/v2/veto_event_study.py relabel --tag r1        # 只改已有 verdict.json 的档位措辞（评审后）
  PYTHONPATH=. python scripts/v2/veto_event_study.py report  --tag r1        # 渲染 report_tables.md（优先 verdict_relabeled.json）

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


# ---------------------------------------------------------------- report：把 JSON 结果渲染成 Markdown 表（结果文档引用）
def _f(x, pct=True, nd=2):
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return "—"
    return f"{x * 100:+.{nd}f}%" if pct else f"{x:.{nd}f}"


def cmd_relabel(a) -> int:
    """对已有的 verdict.json 只改档位措辞（car.relabel_tier），数字一个不动：原件不改，写 verdict_relabeled.json，原档位存 tier_original。
    为什么有这一步：预登记 §7 写明"不写'规则有用'"，而定稿代码把先验判不了且 p_H < 0.05 的规则标成了"有用（仅限本样本…）"；
    两段符号相反的"无用 / 判不了"也要把 §7 原文口径（判不了（两段不一致））并列写出。评审后改措辞，不重跑留出段、不重算统计量。"""
    const = load_constants()
    d = out_dir(a.tag)
    src = d / "verdict.json"
    dst = fresh(d / "verdict_relabeled.json")
    v = json.loads(src.read_text(encoding="utf-8"))
    changes = {}
    for r, x in v["rules"].items():
        old = x.get("tier", "")
        new = carmod.relabel_tier(old, int(x.get("n") or 0), float(x.get("mean") or 0.0), list(x.get("notes") or []))
        if new != old:
            x["tier_original"] = old
            x["tier"] = new
            changes[r] = [old, new]
    v["relabel"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "git_head": git_head(), "source": "verdict.json",
                    "note": "只改档位措辞（预登记 §7 不写'规则有用'；两段一致性的原文口径并列），不改任何数字；留出段未重跑",
                    "changes": changes}
    write_json(dst, v)
    manifest_add(d, "relabel", {"source": "verdict.json", "changes": changes}, const)
    for r, (old, new) in changes.items():
        log(f"  {r}: {old} → {new}")
    log(f"[relabel] wrote {dst} ({len(changes)} tiers relabeled)")
    return 0


def cmd_report(a) -> int:
    const = load_constants()
    d = out_dir(a.tag)
    W = [int(h) for h in const["windows_td"]]
    L = [f"<!-- generated by veto_event_study.py report --tag {a.tag} -->"]
    vp = d / "verdict_relabeled.json" if (d / "verdict_relabeled.json").exists() else d / "verdict.json"
    v = json.loads(vp.read_text(encoding="utf-8")) if vp.exists() else None
    if v and vp.name == "verdict_relabeled.json":
        L.append(f"<!-- 档位措辞来自 {vp.name}（relabel 子命令，只改字符串；数字与 verdict.json 逐位相同） -->")
    ev = json.loads((d / "events_summary.json").read_text(encoding="utf-8"))
    if v:
        L += ["", "### 合并样本：20 日匹配对照 CAR 与档位", "",
              "| 规则 | N | 均值 | 95% 区间 | p（自助） | p_Holm | 开发段 N / 均值 | 留出段 N / 均值 | 档位 | 说明 |", "|---|---:|---:|---|---:|---:|---|---|---|---|"]
        for r in RULES:
            x = v["rules"][r]
            dv, ho = x.get("dev", {}), x.get("holdout", {})
            L.append(f"| `{r}` | {x['n']} | {_f(x.get('mean'))} | [{_f((x.get('ci') or [None, None])[0])}, {_f((x.get('ci') or [None, None])[1])}] | "
                     f"{_f(x.get('p_boot'), False, 3)} | {_f(x.get('p_holm'), False, 3)} | {dv.get('n', 0)} / {_f(dv.get('mean'))} | "
                     f"{ho.get('n', 0)} / {_f(ho.get('mean'))} | **{x['tier']}** | {'；'.join(x.get('notes', []))} |")
        for name, title in (("match", "匹配对照 CAR（主）"), ("ind", "行业调整 CAR（辅）"), ("match_susp_nan", "敏感性：停牌记缺失"),
                            ("match_no_limit_down", "敏感性：去掉 d0 封跌停"), ("match_no_other_veto", "敏感性：去掉已被其它规则否决")):
            st = v["stats_pooled"][name]
            L += ["", f"### 合并样本：{title}，各窗口", "", "| 规则 | 窗口 | N | 均值 | 中位数 | 为负比例 | 95% 区间 | p（自助） | p_Holm |",
                  "|---|---:|---:|---:|---:|---:|---|---:|---:|"]
            ph = v["p_holm_match"] if name == "match" else (v["p_holm_ind"] if name == "ind" else {})
            for r in RULES:
                for h in W:
                    s_ = st[r][str(h)]
                    if not s_.get("n"):
                        L.append(f"| `{r}` | {h} | 0 | — | — | — | — | — | — |")
                        continue
                    L.append(f"| `{r}` | {h} | {s_['n']} | {_f(s_['mean'])} | {_f(s_['median'])} | {s_['share_neg']:.2f} | "
                             f"[{_f(s_['ci_lo'])}, {_f(s_['ci_hi'])}] | {_f(s_['p_boot'], False, 3)} | {_f(ph.get(f'{r}|{h}'), False, 3) if ph else '—'} |")
        L += ["", "### 公告反应 [−2, 0]（行业调整，只描述）", "", "| 规则 | N | 均值 | 中位数 |", "|---|---:|---:|---:|"]
        for r, x in v["stats_pooled"]["reaction_ind"].items():
            L.append(f"| `{r}` | {x['n']} | {_f(x['mean'])} | {_f(x['median'])} |")
        pw = v["power"]
        L += ["", f"### 功效（z = {pw['z_sum']:.2f}，MDE 门槛 {pw['mde_floor'] * 100:.0f}%，N_min 假定 σ = {pw['sigma_assumed'] * 100:.0f}% → {pw['n_min_assumed']:.0f}）", "",
              "| 规则 | N | 实测 σ（20 日） | N 下的 MDE | 实测 N_min | 先验判不了 |", "|---|---:|---:|---:|---:|---|"]
        for r in RULES:
            x = pw["rules"][r]
            L.append(f"| `{r}` | {x['n']} | {_f(x['sigma_measured'])} | {_f(x['mde_at_n'])} | {_f(x['n_min_measured'], False, 0)} | {'是' if x['a_priori_undecidable'] else '否'} |")
        for seg in ("dev", "holdout"):
            st = v["stats_segments"][seg]["match"]
            L += ["", f"### {'开发段' if seg == 'dev' else '留出段'}：匹配对照 CAR，各窗口（未校正 p）", "",
                  "| 规则 | 窗口 | N | 均值 | 95% 区间 | p（自助） |", "|---|---:|---:|---:|---|---:|"]
            for r in RULES:
                for h in W:
                    s_ = st[r][str(h)]
                    if not s_.get("n"):
                        L.append(f"| `{r}` | {h} | 0 | — | — | — |")
                        continue
                    L.append(f"| `{r}` | {h} | {s_['n']} | {_f(s_['mean'])} | [{_f(s_['ci_lo'])}, {_f(s_['ci_hi'])}] | {_f(s_['p_boot'], False, 3)} |")
    cfp = d / "counterfactual_summary.json"
    if cfp.exists():
        cf = json.loads(cfp.read_text(encoding="utf-8"))
        for key, b in cf.items():
            L += ["", f"### 反事实（{key}，20 日收益，等权）", "",
                  "| 范围 | 决策日 | 有被挡掉的日数 | 平均每期被挡掉 | 无否决名单 | 有否决名单 | 名单差（有 − 无） | 被挡掉 | 顶上来 | 被挡掉 − 顶上来 |",
                  "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
            def row(name, x):
                return (f"| {name} | {x['n_dates']} | {x['dates_with_removed']} | {x['mean_n_removed']:.2f} | {_f(x['r_all'])} | {_f(x['r_veto'])} | "
                        f"{_f(x['list_diff_veto_minus_all'])} | {_f(x['r_removed'])} | {_f(x['r_replaced'])} | {_f(x['removed_minus_replaced'])} |")
            L.append(row("合计", b["all"]))
            for s_, x in b["by_segment"].items():
                L.append(row(s_, x))
            for y, x in b["by_year"].items():
                L.append(row(y, x))
            L += ["", f"按规则（{key}，合计）：被挡掉的股票数、它们的 20 日收益、与有否决名单的差", "",
                  "| 规则 | 被挡掉（只·期） | 出现期数 | 被挡掉收益 | 被挡掉 − 有否决名单 | 只命中这一条 | 只命中这一条的收益 |", "|---|---:|---:|---:|---:|---:|---:|"]
            for r in RULES:
                x = b["all"]["rules"][r]
                L.append(f"| `{r}` | {x['total_removed']} | {x['dates']} | {_f(x['r_removed'])} | {_f(x['r_removed_minus_list'])} | {x['sole_total']} | {_f(x['r_sole_removed'])} |")
    L += ["", "### 事件数（附录 A 的来源）", "", "| 规则 | 全市场 onset | 池内 | 开发段 | 留出段 | 已被其它规则否决 | 事件月数 |", "|---|---:|---:|---:|---:|---:|---:|"]
    for r in RULES:
        x = ev["rules"][r]
        L.append(f"| `{r}` | {x['onsets_all_stocks']} | {x['in_pool']} | {x['in_pool_dev']} | {x['in_pool_holdout']} | {x['in_pool_already_vetoed_other']} | {x['in_pool_months']} |")
    out = d / "report_tables.md"
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    log(f"[report] wrote {out} ({len(L)} lines)")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("events", cmd_events), ("run", cmd_run), ("verdict", cmd_verdict), ("counterfactual", cmd_counterfactual),
                     ("check", cmd_check), ("report", cmd_report), ("relabel", cmd_relabel)):
        s = sub.add_parser(name)
        s.add_argument("--tag", required=True)
        if name == "run":
            s.add_argument("--segment", choices=["dev", "holdout"], required=True)
        s.set_defaults(fn=fn)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
