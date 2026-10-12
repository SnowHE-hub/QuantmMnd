"""T-028 第二阶段训练：主线 B 种子（方案 C 连续样本外），BASE = 原特征，EVT = 原特征 + 第一阶段通过的事件因子.

63d 的折、切点、标签与 T-018 方案 C 相同；20d 与 T-023 相同。RidgePredictor 已含 T-026 的 ±inf 修复（视为缺失）。
事件因子缺失（含 2019 年前的交易类）在标准化后填 0，与原特征的处理相同。
输出 data/bakeoff/preds_v6_1_t028/ridge_<seed>_v6_1_<MODE>.parquet + .dirs.json；已存在则拒绝。
用法：PYTHONPATH=. python train_event_aug.py <data_root> <seed: 63d|20d> <BASE|EVT> <screen.json>
"""
from __future__ import annotations

import importlib.util
import json
import sys
import time
from pathlib import Path

import pandas as pd

from quantmind.backtest.wf_split import PurgedWalkForwardSplit
from quantmind.features.weekly_panel import merge_increment
from scripts.bakeoff.p3b_tabular import make_quarterly_cutoffs

_ev = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("t018train", _ev / "T-018/train_line_b_v6_1.py")
t18 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(t18)

SEEDS = {
    "63d": {"label": "forward_return_63d", "H": 63, "E": 63,
            "cuts": lambda cal: t18.SEEDS["63d"]["cuts"](cal, t18.SEEDS["63d"]["end_X"])},       # 与 T-018 方案 C 相同
    "20d": {"label": "forward_return_20d", "H": 20, "E": 20,
            "cuts": lambda cal: make_quarterly_cutoffs(cal, pd.Timestamp("2022-01-01"), pd.Timestamp("2026-07-01"))},  # T-023
}


def main() -> None:
    root, seed, mode, screen = Path(sys.argv[1]), sys.argv[2], sys.argv[3], Path(sys.argv[4])
    assert seed in SEEDS and mode in ("BASE", "EVT")
    cfg = SEEDS[seed]
    out_dir = root / "data/bakeoff/preds_v6_1_t028"
    out = out_dir / f"ridge_{seed}_v6_1_{mode}.parquet"
    if out.exists():
        raise SystemExit(f"refusing to overwrite {out}")
    extra_feats = json.loads(screen.read_text(encoding="utf-8"))["passed"][seed] if mode == "EVT" else []
    if mode == "EVT" and not extra_feats:
        raise SystemExit(f"no factor passed screening for {seed}: stage 2 not run (pre-registered)")
    t0 = time.time()
    panel, feats, inputs = t18.build(root, "63d")                   # 63d 种子的特征超集（与 T-018 / T-023 相同）
    if seed == "20d":
        p = root / "data/panel/labels_extra_v6_1.parquet"
        panel[cfg["label"]] = pd.read_parquet(p).reindex(panel.index)[cfg["label"]]
        inputs["labels_extra"] = {"path": str(p), "sha256": t18.sha(p)}
    if extra_feats:
        p = root / "data/panel/event_factors_v6_1.parquet"
        ev = pd.read_parquet(p, columns=extra_feats).reindex(panel.index)
        ev.columns = [f"evt_{c}" for c in ev.columns]
        panel = merge_increment(panel, ev)
        feats = feats + list(ev.columns)
        inputs["event_factors"] = {"path": str(p), "sha256": t18.sha(p), "columns": extra_feats}
    cal = t18.calendar(root)
    as_of = sorted(panel.index.get_level_values("as_of").unique())
    sp = PurgedWalkForwardSplit(cal, horizon=cfg["H"], embargo=cfg["E"], mode="rolling", rolling_lookback_td=756, n_val=2)
    cuts = cfg["cuts"](cal)
    folds = t18.make_folds(sp, as_of, cuts, "C")
    print(f"[{seed}/{mode}] feats={len(feats)} extra={extra_feats} folds={len(folds)} panel={panel.shape}", flush=True)
    rows, dirs, fold_log = [], {}, []
    for i, fold in enumerate(folds):
        if not fold.test_dates or not fold.train_dates:
            continue
        PurgedWalkForwardSplit.assert_no_leakage(fold)
        r, d = t18.fit_score(panel, feats, cfg["label"], fold)
        rows += r
        dirs[str(i)] = d
        fold_log.append({"cutoff": str(fold.cutoff.date()), "n_test": len(fold.test_dates)})
        print(f"  fold {i} cut={fold.cutoff.date()} ({time.time() - t0:.0f}s)", flush=True)
    preds = pd.concat(rows, ignore_index=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    preds.to_parquet(out, index=False)
    out.with_suffix(".dirs.json").write_text(json.dumps(
        {"seed": seed, "mode": mode, "extra": extra_feats, "dirs": dirs, "n_flips": sum(1 for v in dirs.values() if v < 0),
         "n_feats": len(feats), "folds": fold_log, "inputs": inputs, "train_seconds": round(time.time() - t0, 1)},
        ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[{seed}/{mode}] saved {out} {preds.shape}", flush=True)


if __name__ == "__main__":
    main()
