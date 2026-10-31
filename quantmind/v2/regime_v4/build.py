"""quantmind.v2.regime_v4.build — regime-v4 影子版的历史回填与每日增量（只写新文件；已有日期逐位不变）.

产物目录：REGIME_OUT / <rule_version>/（v3 的目录不读写）。
- `--backfill END`：2019 → END 全量（描述性；≥ 2 GB，必须经 heavy_run.sh）→ regime_v4_<END>.parquet、清单、报告、
  overlay_v4_history_<END>.parquet（叠加层历史，backfilled = True，只作描述）；
- `--as-of D`（或 `--from D1 --to D2`）：每日增量。价格 / 跌停 / 两融只读最近 daily_price_lookback_td 个交易日，指数读全历史；
  新算的最近 daily_overlap_check_td 个已有日期与上一份文件核对（数值差 ≤ 1e-9），已有日期原样拼接，只追加新日期；
  分类在拼接后的整段特征上重跑，已有日期的标签必须与上一份文件逐位相同（滞后只依赖过去），否则失败、不写；
- `--overlay-for D'`：D' 盘前叠加层（北京时间 05:30 之后、外盘拉取之后运行；live 模式，按 fetched_at 卡时点）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

from quantmind.v2.pillars.common import (
    REGIME_OUT,
    REPO,
    Calendar,
    cfg_hash,
    file_sig,
    git_head,
    write_json,
)
from quantmind.v2.pillars.daily import roundtrip, write_or_compare
from quantmind.v2.regime_v4 import BREAKS_PATH, CFG_PATH, POLICY_PATH, load_cfg
from quantmind.v2.regime_v4.classify import classify
from quantmind.v2.regime_v4.ext_data import MARKET_EXT, now_bj
from quantmind.v2.regime_v4.features import V4Source, index_close, index_gaps, metrics_v4
from quantmind.v2.regime_v4.overlay import build_overlay, cutoff_bj

LABEL_COLS_ADDED = {"recent_stress", "raw_state", "state", "state_cn", "raw_state_cn", "days_in_state", "warmup",
                    "exposure_cap_shadow", "a5_weight_state"}
CODE_PATHS = ["quantmind/v2/regime_v4", "quantmind/v2/regime.py", "configs/v2/regime.yaml", "configs/v2/premarket.yaml"]


def out_dir(cfg: dict) -> Path:
    return REGIME_OUT / cfg["rule_version"]


def label_path(cfg, d) -> Path:
    return out_dir(cfg) / f"regime_v4_{pd.Timestamp(d).date()}.parquet"


def overlay_path(cfg, d_next) -> Path:
    return out_dir(cfg) / f"overlay_v4_{pd.Timestamp(d_next).date()}.parquet"


LABEL_RE = re.compile(r"^regime_v4_(\d{4}-\d{2}-\d{2})\.parquet$")      # 精确匹配：不会匹配 .conflict-… / .tmp 文件


def label_date(p: Path) -> pd.Timestamp:
    return pd.Timestamp(LABEL_RE.match(Path(p).name).group(1))


def label_files(cfg, root: Path | None = None) -> list[Path]:
    od = Path(root) if root is not None else out_dir(cfg)
    return sorted(f for f in od.glob("regime_v4_*.parquet") if LABEL_RE.match(f.name))


def _sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def git_dirty(paths=CODE_PATHS) -> bool | None:
    try:
        r = subprocess.run(["git", "-C", str(REPO), "status", "--porcelain", "--", *paths], capture_output=True, text=True, timeout=10)
        return bool(r.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return None


def feature_cols(lab: pd.DataFrame) -> list[str]:
    return [c for c in lab.columns if c not in LABEL_COLS_ADDED and not c.startswith("hit_")]


# ---------------------------------------------------------------- 报告（描述性）
def spells(s: pd.Series) -> pd.DataFrame:
    g = (s != s.shift()).cumsum()
    return pd.DataFrame({"state": s.groupby(g).first(), "start": s.index.to_series().groupby(g.to_numpy()).first().to_numpy(),
                         "days": s.groupby(g).size()}).reset_index(drop=True)


def report(lab: pd.DataFrame, cfg: dict, csi_all_close: pd.Series | None = None) -> dict:
    names = {k: v["name"] for k, v in cfg["states"].items()}
    fwd0 = pd.Timestamp(cfg["forward_start"])
    out = {"n_days": int(len(lab)), "first": str(lab.index[0].date()), "last": str(lab.index[-1].date()),
           "warmup_days": int(lab["warmup"].sum())}
    for col in ("state", "raw_state"):
        sp = spells(lab[col])
        out[col] = {"switches": int(len(sp) - 1), "median_spell_days": float(sp["days"].median()),
                    "days_by_state": {names[k]: int(v) for k, v in lab[col].value_counts().items()}}
    fw = lab[lab.index >= fwd0]
    from quantmind.v2.regime_v4.placebo import gate_status
    out["forward"] = {"start": str(fwd0.date()), **gate_status(fw["state"], cfg)}
    ft = lab["funding_tight"]
    out["funding"] = {"dr001_first": str(lab["dr001"].first_valid_index().date()) if lab["dr001"].notna().any() else None,
                      "dr001_missing_after_first": int(lab["dr001"].loc[lab["dr001"].first_valid_index():].isna().sum())
                      if lab["dr001"].notna().any() else None,
                      "funding_tight_1": int((ft == 1).sum()), "funding_tight_0": int((ft == 0).sum()), "funding_tight_na": int(ft.isna().sum()),
                      "spread_on_obs": int(lab["spread_on"].notna().sum()),
                      "variance_floor": f"not yet (need {int(cfg['funding']['variance_floor_window_td'])} obs)"
                      if lab["spread_on_std60"].notna().sum() == 0 else
                      {"spread_on_std60_last": float(lab["spread_on_std60"].dropna().iloc[-1]),
                       "spread_no_info": bool(lab["spread_no_info"].dropna().iloc[-1] == 1)}}
    if csi_all_close is not None:
        out["csi_all_gaps"] = index_gaps(csi_all_close)
    out["crisis_days"] = int((lab["state"] == "liquidity_crisis").sum())
    out["stampede_days"] = int((lab["state"] == "structural_stampede").sum())
    return out


def manifest(lab: pd.DataFrame, cfg: dict, src: V4Source, p: Path, mode: str, t0: float, extra: dict | None = None) -> dict:
    return {"rule_version": cfg["rule_version"], "mode": mode, "cfg_hash": cfg_hash(cfg), "git_head": git_head(),
            "git_dirty": git_dirty(), "end": str(lab.index[-1].date()), "first": str(lab.index[0].date()), "n_days": int(len(lab)),
            "path": str(p), "config_sha256": _sha(CFG_PATH), "policy_rate_sha256": _sha(POLICY_PATH), "breaks_sha256": _sha(BREAKS_PATH),
            "inputs": {k: (file_sig(v) if Path(str(v)).is_file() else {"path": str(v)}) for k, v in sorted(src.used.items())},
            "market_ext": str(MARKET_EXT), "ew_ret_formula": cfg.get("ew_ret_formula"),
            "shadow": True, "status": "影子运行 · 待验证（不进线上计划）",
            "pit": "收盘后可得数据；回购利率用前一交易日；两融用前一交易日；滞后只依赖过去的原始态势；外盘 / 汇率只进 D' 叠加层",
            "built_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "seconds": round(time.time() - t0, 1), **(extra or {})}


# ---------------------------------------------------------------- 回填
def backfill(end, log=print, with_overlay: bool = True) -> dict:
    t0 = time.time()
    cfg = load_cfg()
    end = pd.Timestamp(end)
    src = V4Source(start=cfg["data"]["start"])
    m, src = metrics_v4(end, cfg, src)
    lab = classify(m, cfg)
    if lab.index[-1] != end:
        raise RuntimeError(f"labels end at {lab.index[-1].date()}, not {end.date()}")
    p = label_path(cfg, end)
    status = write_or_compare(p, lab)
    close = index_close(src, cfg, end)[cfg["indices"]["csi_all"]]
    rep = report(lab, cfg, close)
    od = out_dir(cfg)
    if status == "written":
        write_json(p.with_name(p.name.replace(".parquet", ".manifest.json")), manifest(lab, cfg, src, p, "backfill", t0))
        write_json(p.with_name(p.name.replace(".parquet", ".report.json")), rep)
    res = {"labels": str(p), "status": status, "report": rep}
    if with_overlay:
        cal = Calendar.load()
        ov = build_overlay(lab.index[lab.index >= cal.shift(lab.index[0], 60)], lab, cfg, cal, live=False)
        po = od / f"overlay_v4_history_{end.date()}.parquet"
        res["overlay_history"] = {"path": str(po), "status": write_or_compare(po, ov.reset_index()), "n": int(len(ov))}
    log(f"[regime-v4] backfill {len(lab)} days -> {p} ({status}, {time.time() - t0:.0f}s)")
    return res


# ---------------------------------------------------------------- 每日增量
def _compare_overlap(old: pd.DataFrame, new: pd.DataFrame, cols: list[str], atol: float = 1e-9) -> dict:
    bad = {}
    for c in cols:
        a, b = old[c], new[c]
        if pd.api.types.is_numeric_dtype(a) and pd.api.types.is_numeric_dtype(b) and not pd.api.types.is_bool_dtype(a):
            x, y = a.to_numpy(dtype=float), b.to_numpy(dtype=float)
            ok = (np.isnan(x) & np.isnan(y)) | (np.abs(x - y) <= atol)
            if not ok.all():
                bad[c] = float(np.nanmax(np.abs(x - y))) if np.isfinite(np.abs(x - y)).any() else "nan mismatch"
        else:
            if not (a.astype(str).to_numpy() == b.astype(str).to_numpy()).all():
                bad[c] = "value mismatch"
    return bad


def check_inputs(d, m: pd.DataFrame, cfg: dict, repo_max: pd.Timestamp | None = None) -> None:
    """写 D 之前确认关键输入已经到了：D 的中证全指 / 沪深 300 收盘（缺了特征为空，分类会把条件当"不成立"，标签静默变错）；
    回购快照至少覆盖到 D 的资金面观测日（快照没拉到 ≠ 那天没有记录：前者报错，后者按预登记记空）。"""
    for c in ("csi_all_vs_ma20", "hs300_vs_ma60"):
        if not np.isfinite(float(m.at[d, c])):
            raise RuntimeError(f"{c} is empty on {d.date()}: index close for D not available yet (fetch 000985.CSI / update the lake first)")
    obs = m.at[d, "funding_obs_date"]
    if repo_max is None:
        from quantmind.v2.regime_v4.features import repo_series
        rs = repo_series(cfg)
        repo_max = rs.index.max() if len(rs) else None
    if pd.notna(obs) and (repo_max is None or pd.Timestamp(repo_max) < pd.Timestamp(obs)):
        raise RuntimeError(f"repo_daily snapshots end at {repo_max}, before the funding observation date {pd.Timestamp(obs).date()} "
                           f"for {d.date()}; fetch repo_daily first")


def run_day(d, log=print) -> dict:
    t0 = time.time()
    cfg = load_cfg()
    d = pd.Timestamp(d)
    cal = Calendar.load()
    prev = [f for f in label_files(cfg) if label_date(f) < d]
    if not prev:
        raise FileNotFoundError("no earlier regime_v4 file; run --backfill first")
    old = pd.read_parquet(prev[-1])
    prev_end = old.index[-1]
    D = cfg["data"]
    start = cal.shift(d, -int(D["daily_price_lookback_td"]))
    max_window = max(int(cfg["windows"]["amount_long"]), int(cfg["windows"]["newhl"]))   # 价格类特征的最长窗口
    ov_n = int(D["daily_overlap_check_td"])
    ov_dates = old.index[old.index > cal.shift(prev_end, -ov_n)]
    if len(ov_dates) == 0 or ov_dates[0] < cal.shift(start, max_window):
        allowed = int(D["daily_price_lookback_td"]) - max_window - ov_n + 1
        raise RuntimeError(f"gap too long: previous file ends {prev_end.date()}, short window starts {start.date()} "
                           f"(daily increments allow at most {allowed} trading days between the previous file and D); rerun --backfill")
    src = V4Source(start=start)
    m, src = metrics_v4(d, cfg, src)
    if m.index[-1] != d:
        raise RuntimeError(f"features end at {m.index[-1].date()}, not {d.date()} (data not yet in the lake?)")
    check_inputs(d, m, cfg)
    cols = list(m.columns)
    missing = [c for c in cols if c not in old.columns]
    if missing:
        raise RuntimeError(f"previous file lacks feature columns {missing[:5]}")
    bad = _compare_overlap(roundtrip(old.loc[ov_dates, cols]), roundtrip(m.loc[ov_dates, cols]), cols)
    if bad:
        raise RuntimeError(f"short-window recomputation differs from {prev[-1].name} on the overlap: {dict(list(bad.items())[:6])}")
    new_rows = m.loc[m.index > prev_end, cols]
    expect = cal.between(cal.shift(prev_end, 1), d)
    if not new_rows.index.equals(expect):
        raise RuntimeError(f"new rows {list(new_rows.index.date)} != trading days {list(expect.date)}")
    feats = pd.concat([roundtrip(old[cols]), roundtrip(new_rows)])
    lab = classify(feats, cfg)
    try:
        pd.testing.assert_frame_equal(old, roundtrip(lab).loc[:prev_end], check_exact=True)
    except AssertionError as e:
        raise RuntimeError(f"labels up to {prev_end.date()} changed vs {prev[-1].name}: {str(e)[:300]}") from e
    p = label_path(cfg, d)
    status = write_or_compare(p, lab)
    if status == "written":
        write_json(p.with_name(p.name.replace(".parquet", ".manifest.json")),
                   manifest(lab, cfg, src, p, "daily", t0, {"prev_file": prev[-1].name, "prefix_identical_days": int(len(old)),
                                                            "overlap_checked_days": int(len(ov_dates)), "short_start": str(start.date())}))
        write_json(p.with_name(p.name.replace(".parquet", ".report.json")), report(lab, cfg))
    r = lab.iloc[-1]
    log(f"[regime-v4] {d.date()} {status}: state={r['state']} raw={r['raw_state']} ({time.time() - t0:.0f}s)")
    return {"path": str(p), "status": status, "state": str(r["state"]), "raw_state": str(r["raw_state"]),
            "prefix_identical_days": int(len(old)), "overlap_checked_days": int(len(ov_dates))}


# ---------------------------------------------------------------- 盘前叠加层
def run_overlay(d_next, log=print, clock=now_bj) -> dict:
    cfg = load_cfg()
    cal = Calendar.load()
    d_next = pd.Timestamp(d_next)
    if not cal.is_open(d_next):
        raise ValueError(f"{d_next.date()} is not a trading day")
    d = cal.shift(d_next, -1)
    now = clock()
    open_bj = pd.Timestamp.combine(d_next.date(), pd.Timestamp("05:30").time()).tz_localize("Asia/Shanghai")
    if pd.Timestamp(now) < open_bj:
        raise RuntimeError(f"overlay for {d_next.date()} can only be built after {open_bj.isoformat()} (Beijing)")
    fs = [f for f in label_files(cfg) if label_date(f) >= d]
    if not fs:
        raise FileNotFoundError(f"no regime_v4 labels covering {d.date()}")
    lab = pd.read_parquet(fs[0])
    ov = build_overlay([d], lab, cfg, cal, live=True)
    row = ov.iloc[0]
    if row["ext_shock_n_inputs"] == 0 and pd.Timestamp(now) < cutoff_bj(d_next, cfg):
        return {"status": "waiting: no external session passed the time rules yet (fetch after 05:30 first)", "written": False}
    p = overlay_path(cfg, d_next)
    status = write_or_compare(p, ov.reset_index())
    log(f"[regime-v4] overlay {d_next.date()} {status}: ext_shock={row['ext_shock']} overlay_state={row['overlay_state']}")
    return {"path": str(p), "status": status, "ext_shock": None if pd.isna(row["ext_shock"]) else float(row["ext_shock"]),
            "overlay_state": row["overlay_state"]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--backfill")
    g.add_argument("--as-of")
    g.add_argument("--from", dest="d1")
    g.add_argument("--overlay-for")
    ap.add_argument("--to", dest="d2")
    ap.add_argument("--no-overlay", action="store_true")
    a = ap.parse_args(argv)
    if a.backfill:
        r = backfill(a.backfill, with_overlay=not a.no_overlay)
        print(json.dumps(r, ensure_ascii=False, indent=1, default=str))
        return 0
    if a.overlay_for:
        r = run_overlay(a.overlay_for)
        print(json.dumps(r, ensure_ascii=False, default=str))
        return 0 if r.get("written", True) else 3          # 3 = 还没有满足时点规则的外盘时段，没写
    cal = Calendar.load()
    days = [pd.Timestamp(a.as_of)] if a.as_of else list(cal.between(a.d1, a.d2 or a.d1))
    for d in days:
        if not cal.is_open(d):
            print(f"{d.date()} is not a trading day; skip")
            continue
        print(json.dumps(run_day(d), ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
