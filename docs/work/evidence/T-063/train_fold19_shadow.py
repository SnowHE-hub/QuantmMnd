"""T-063：ENS 20 日“第 19 折”影子挑战臂（切点 2026-10-08）——守卫、内层健全性检查、四族 × 5 种子终训、出包、核对、与第 18 折描述性对照.

预登记：docs/work/tasks/T-063.md（先于本脚本提交）。本脚本只新增文件，不改任何已有代码；训练逻辑全部调用 T-030 的
quantmind/research/gpu/* 与 docs/work/evidence/T-030/run_dl.py::train_retry。超参逐字取自第 18 折的 k18_selected.json，不做内层选择。
标签只读冻结矩阵 data/gpu_v1/model/v1 里已有的 y20；凡是标签被用到的样本，标签终点 > 2026-10-09 即中止（Guard）。
不写 data/gpu_v1/forward_models/20d_fold18、63d_fold8，不写模型注册表，不碰每日运行。

阶段（都可断点续跑；--stage all 依次执行）：
  guard    只用 CPU：折定义、守卫表、输入文件 sha256
  inner    每族固定配置、种子 0，在内层训练日上训练，对内层验证日打分（不选参）
  final    四族 × 5 种子在全部训练日上终训，模型写进新包目录，对 2026-07-30 → 2026-10-09 打分（标签已置缺失）
  manifest 写 manifest.json 与 SHA256SUMS
  verify   用生产打分函数 scoring.score_ens20 从磁盘上的包重新打分，与训练进程内的预测比较
  compare  与第 18 折的描述性对照（C1 / C2 / C3）
用法：PYTHONPATH=. python docs/work/evidence/T-063/train_fold19_shadow.py <data_root> --stage all --evidence docs/work/evidence/T-063
"""
from __future__ import annotations

import argparse
import gc
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd

K, K_REF, H, HN = 19, 18, "20d", 20
FAMS = ("xgb", "cat", "tabm", "seqfusion")
CUT = pd.Timestamp("2026-10-08")
LIMIT = pd.Timestamp("2026-10-09")                 # 数据冻结日：任何被用到的标签，终点不得晚于这一天
LAST_LABELLED_ASOF = pd.Timestamp("2026-09-03")    # 冻结矩阵里 y20 非缺失的最后一个 as_of（终点 = LIMIT）
INNER_VAL_TD = 126
BUNDLE_NAME = "20d_fold19_shadow"
REPO = Path(__file__).resolve().parents[4]
T0 = time.time()


def log(msg: str) -> None:
    print(f"[ens19 {datetime.now().strftime('%F %T')} +{time.time() - T0:.0f}s] {msg}", flush=True)


def abort(msg: str) -> None:
    print(f"GUARD ABORT: {msg}", file=sys.stderr, flush=True)
    log(f"GUARD ABORT: {msg}")
    raise SystemExit(2)


def sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 22), b""):
            h.update(b)
    return h.hexdigest()


def write_json(p: Path, obj) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + f".tmp{os.getpid()}")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    os.replace(tmp, p)


class VramPoller:
    """全程每 5 秒读一次 nvidia-smi 的已用显存（整块显卡，含别的进程），记最大值。"""

    def __init__(self) -> None:
        self.peak, self.first, self.n = 0, None, 0
        threading.Thread(target=self._loop, daemon=True).start()

    @staticmethod
    def used() -> int | None:
        try:
            out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                                 capture_output=True, text=True, timeout=20).stdout.strip().splitlines()
            return int(out[0])
        except Exception:  # noqa: BLE001
            return None

    def _loop(self) -> None:
        while True:
            u = self.used()
            if u is not None:
                self.first = u if self.first is None else self.first
                self.peak, self.n = max(self.peak, u), self.n + 1
            time.sleep(5)

    def take(self) -> dict:
        out = {"peak_used_mib_whole_gpu": self.peak, "first_used_mib": self.first, "n_samples": self.n}
        self.peak = 0
        return out


class Guard:
    """标签终点守卫：登记每一类带标签样本的交易日；终点超出冻结日历或晚于 LIMIT 即中止。"""

    def __init__(self, cal: pd.DatetimeIndex) -> None:
        if cal[-1] != LIMIT:
            abort(f"calendar ends {cal[-1].date()}, expected {LIMIT.date()}")
        self.cal, self.pos = cal, {d: i for i, d in enumerate(cal)}
        self.approved: dict[str, set] = {}
        self.rec: dict[str, dict] = {}

    def label_end(self, d: pd.Timestamp) -> pd.Timestamp:
        i = self.pos[d] + HN
        if i >= len(self.cal):
            abort(f"as_of {d.date()}: label end beyond the frozen calendar")
        return self.cal[i]

    def register(self, name: str, days, before: pd.Timestamp | None = None) -> None:
        days = sorted(pd.Timestamp(d) for d in days)
        ends = [self.label_end(d) for d in days]
        bad = [d for d, e in zip(days, ends, strict=True) if e > LIMIT or (before is not None and not e < before)]
        if bad:
            abort(f"{name}: {len(bad)} as_of with label end > {LIMIT.date()} or >= {before}; first {bad[0].date()}")
        self.approved[name] = set(days)
        self.rec[name] = {"as_of_first": str(days[0].date()), "as_of_last": str(days[-1].date()), "n_days": len(days),
                          "label_end_max": str(max(ends).date()), "limit": str(LIMIT.date()),
                          "must_be_before": None if before is None else str(before.date())}

    def check_days(self, name: str, days) -> None:
        extra = {pd.Timestamp(d) for d in days} - self.approved[name]
        if extra:
            abort(f"{name}: {len(extra)} as_of not registered with the guard, e.g. {min(extra).date()}")


class Ctx:
    def __init__(self, root: Path, evidence: Path) -> None:
        from quantmind.research.gpu.data import ModelData
        from quantmind.research.gpu.folds import HORIZONS, ROLLING_TD, calendar_and_grid, make_folds, quarterly_cutoffs
        self.root, self.evidence = root, evidence
        self.runs, self.preds = root / "data/gpu_v1/runs", root / "data/gpu_v1/preds"
        self.bundle = root / "data/gpu_v1/forward_models" / BUNDLE_NAME
        self.ref_bundle = root / "data/gpu_v1/forward_models" / f"{H}_fold{K_REF}"
        self.work = root / "data/gpu_v1/shadow_runs" / f"{H}_fold{K}"
        for d in (self.work / "ledger", self.work / "ckpt", self.work / "inner", self.work / "final"):
            d.mkdir(parents=True, exist_ok=True)
        cal, grid = calendar_and_grid(root)
        self.cal, self.grid = cal, grid
        folds = make_folds(cal, grid, H)
        cuts = quarterly_cutoffs(cal, pd.Timestamp("2022-01-01"), pd.Timestamp("2026-10-01"))
        assert HORIZONS[H]["inner_val_td"] == INNER_VAL_TD and HORIZONS[H]["H"] == HN
        if not (len(folds) == 19 and len(cuts) == 20 and [f.cutoff for f in folds] == cuts[:19] and cuts[19] == CUT):
            abort(f"cutoffs differ from the registered ones: {cuts[-2:]} / {len(folds)} folds")
        pos = {d: i for i, d in enumerate(cal)}

        def days_for(c: pd.Timestamp):
            """= folds.make_folds 里的日频训练窗与内层切分（同一条公式）。"""
            ci = pos[c]
            train = [d for i, d in enumerate(cal) if ci - ROLLING_TD <= i <= ci - HN - 1]
            val = train[-INNER_VAL_TD:]
            v0 = pos[val[0]]
            inner = [d for d in train if pos[d] + HN < v0]
            return train, inner, val

        self.f_ref = folds[K_REF]
        t, i, v = days_for(self.f_ref.cutoff)
        if not (t == self.f_ref.train_days and i == self.f_ref.inner_train_days and v == self.f_ref.inner_val_days):
            abort("fold formula does not reproduce make_folds fold 18")
        self.train_days, self.inner_days, self.val_days = days_for(CUT)
        self.score_days = list(self.f_ref.pred_days)                     # 2026-07-30 → 2026-10-09，只打分
        self.ov_days = sorted(set(self.val_days) & set(self.score_days))  # C1：重叠验证期
        self.guard = Guard(cal)
        self.guard.register("final_train", self.train_days, before=CUT)
        self.guard.register("inner_train", self.inner_days, before=self.val_days[0])
        self.guard.register("inner_val", self.val_days)
        self.guard.register("compare_c1_ic", self.ov_days)
        self.md = ModelData(root)
        self.vram = VramPoller()

    # ---- 载入：带标签的块必须先过守卫；只打分的块标签立刻置缺失 ----
    def load_labelled(self, name: str, days):
        self.guard.check_days(name, days)
        b = self.md.load(days)
        b.meta["y63"] = np.nan
        lab = set(pd.to_datetime(b.meta.loc[b.meta["y20"].notna(), "as_of"]).unique())
        if not lab <= self.guard.approved[name]:
            abort(f"{name}: labelled rows on unregistered days")
        if max(lab) > LAST_LABELLED_ASOF:
            abort(f"{name}: labelled as_of {max(lab).date()} later than {LAST_LABELLED_ASOF.date()}")
        return b

    def load_scoring(self, days):
        b = self.md.load(days)
        b.meta["y20"] = np.nan
        b.meta["y63"] = np.nan
        return b

    def selected(self, fam: str) -> dict:
        p = self.runs / f"{fam}_{H}" / "ledger" / f"k{K_REF:02d}_selected.json"
        sel = json.loads(p.read_text(encoding="utf-8"))
        ref = json.loads((self.ref_bundle / "manifest.json").read_text(encoding="utf-8"))["families"][fam]["selected"]
        if sel != ref:
            abort(f"{fam}: k18_selected.json differs from the fold-18 bundle manifest")
        return sel

    def unit(self, name: str) -> Path:
        return self.work / "ledger" / f"{name}.json"

    def summary(self) -> dict:
        f = lambda xs: [str(xs[0].date()), str(xs[-1].date()), len(xs)]  # noqa: E731
        return {"fold": K, "horizon": H, "cutoff": str(CUT.date()), "train": f(self.train_days),
                "inner_train": f(self.inner_days), "inner_val": f(self.val_days), "score_days": f(self.score_days),
                "overlap_c1": f(self.ov_days), "calendar": f(list(self.cal))}


def input_files(ctx: Ctx) -> dict:
    """本卡读到的输入文件的 sha256 与修改时间；并核对冻结矩阵没有混入冻结日之后的标签。"""
    if getattr(ctx, "_inputs", None) is not None:
        return ctx._inputs
    d = ctx.md.dir
    months = sorted({x.strftime("%Y-%m") for x in ctx.train_days + ctx.score_days})
    files = [d / "features.json", d / "market.parquet"]
    for m in months:
        files += [d / f"{m}.meta.parquet", d / f"{m}.X.npy"]
    files += [ctx.root / "data/gpu_v1/seq/meta.json", ctx.root / "data/gpu_v1/seq/seq_raw_f32.npy",
              ctx.root / "data/raw/alpha_prices_panel_v6_20261009.parquet"]
    out = {}
    for p in files:
        st = p.stat()
        out[str(p.relative_to(ctx.root))] = {"sha256": sha(p), "bytes": st.st_size,
                                             "mtime_utc": datetime.fromtimestamp(st.st_mtime, UTC).isoformat()}
    last = None
    for m in sorted(x.name[:7] for x in d.glob("*.meta.parquet")):
        if m < "2026-08":
            continue
        meta = pd.read_parquet(d / f"{m}.meta.parquet", columns=["as_of", "y20"])
        lab = pd.to_datetime(meta.loc[meta["y20"].notna(), "as_of"])
        if len(lab):
            last = lab.max() if last is None else max(last, lab.max())
    if last != LAST_LABELLED_ASOF:
        abort(f"frozen matrix: last as_of with a 20d label is {last}, expected {LAST_LABELLED_ASOF.date()}")
    ref = json.loads((ctx.ref_bundle / "manifest.json").read_text(encoding="utf-8"))
    if out["data/gpu_v1/model/v1/features.json"]["sha256"] != ref["features_json_sha256"]:
        abort("features.json differs from the one recorded in the fold-18 manifest")
    ctx._inputs = {"files": out, "last_as_of_with_y20_in_frozen_matrix": str(last.date()),
                   "features_json_equals_fold18_manifest": True}
    return ctx._inputs


def stage_guard(ctx: Ctx) -> None:
    rec = {"fold": ctx.summary(), "guard": ctx.guard.rec, "inputs": input_files(ctx),
           "selected": {fam: ctx.selected(fam) for fam in FAMS},
           "selected_sha256": {fam: sha(ctx.runs / f"{fam}_{H}" / "ledger" / f"k{K_REF:02d}_selected.json") for fam in FAMS}}
    write_json(ctx.work / "guard.json", rec)
    write_json(ctx.evidence / "guard.json", rec)
    log("guard ok: " + json.dumps({k: v["label_end_max"] for k, v in ctx.guard.rec.items()}))
    log("fold: " + json.dumps(ctx.summary()))


def _run_dl():
    spec = importlib.util.spec_from_file_location("t030_run_dl", REPO / "docs/work/evidence/T-030/run_dl.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _dl_phase(ctx: Ctx, arch: str, cfg: dict, seq, train_name: str, train_days, other_block):
    """= run_dl.phase：归一化只用 train_days；F6 张量；训练块与另一个块的 GPU 输入。块经守卫载入。"""
    from quantmind.research.gpu import dl
    from quantmind.research.gpu.nets import INPUTS
    L = cfg.get("L", 1)
    trb = ctx.load_labelled(train_name, train_days)
    use_seq = seq if "seq" in INPUTS[arch] else None
    norm = dl.fit_norm(ctx.md, trb, use_seq, L)
    seq_t = dl.seq_tensor(seq, norm) if use_seq is not None else None
    ins_tr = dl.Inputs(ctx.md, trb, norm, arch, H, seq)
    n_days = len(trb.days)
    del trb
    gc.collect()
    ins_o = dl.Inputs(ctx.md, other_block, norm, arch, H, seq)
    return norm, seq_t, ins_tr, ins_o, n_days


def stage_inner(ctx: Ctx) -> None:
    """每族固定配置与轮数、种子 0，内层训练日上训练一次，对内层验证日打分。不出曲线、不选参。"""
    import torch

    from quantmind.research.gpu import dl
    from quantmind.research.gpu.configs import DL_MIN_FREE_VRAM_MB, TREE_SETTINGS
    from quantmind.research.gpu.nets import INPUTS
    from quantmind.research.gpu.runtime import wait_for_vram
    from quantmind.research.gpu.trees import FAMILIES, TreeInput, train_target
    for fam_name in ("xgb", "cat"):
        u = ctx.unit(f"inner_{fam_name}_s0")
        if u.exists():
            continue
        sel, st = ctx.selected(fam_name), TREE_SETTINGS[fam_name]
        stride = st.get("day_stride", 1)
        fam = FAMILIES[fam_name]()
        tr = ctx.load_labelled("inner_train", ctx.inner_days[::stride])
        rows, y = train_target(tr, H, sel["params"]["objective"])
        day = tr.meta["day"].to_numpy()[rows]
        X = TreeInput(ctx.md, tr, rows)
        n_days = len(tr.days)
        del tr
        wait_for_vram(st["min_free_vram_mb"], log=log)
        t1 = time.time()
        model = fam.fit(sel["params"], X, y, day, sel["rounds"], seed=0)
        del X
        gc.collect()
        va = ctx.load_labelled("inner_val", ctx.val_days)
        p = fam.predict(model, TreeInput(ctx.md, va), sel["rounds"]).astype(np.float32)
        np.save(ctx.work / "inner" / f"{fam_name}_s0.npy", p)
        write_json(u, {"family": fam_name, "seed": 0, "rounds": sel["rounds"], "n_train": int(len(y)), "n_train_days": n_days,
                       "day_stride": stride, "day_offset": 0, "seconds": round(time.time() - t1, 1), **ctx.vram.take()})
        log(f"inner {fam_name} done {time.time() - t1:.0f}s")
        del model, va
        gc.collect()
    rd = _run_dl()
    for arch in ("tabm", "seqfusion"):
        u = ctx.unit(f"inner_{arch}_s0")
        if u.exists():
            continue
        sel = ctx.selected(arch)
        cfg = dict(sel["params"])
        L, dpb = cfg.get("L", 1), cfg["days_per_batch"]
        seq = dl.SeqStore(ctx.root) if "seq" in INPUTS[arch] else None
        wait_for_vram(DL_MIN_FREE_VRAM_MB, log=log)
        torch.cuda.reset_peak_memory_stats()
        t1 = time.time()
        va = ctx.load_labelled("inner_val", ctx.val_days)
        _, seq_t, ins_tr, ins_va, n_days = _dl_phase(ctx, arch, cfg, seq, "inner_train", ctx.inner_days, va)
        del va
        model, curve, dpb_used, n_oom = rd.train_retry(arch, cfg, ctx.md, ins_tr, None, seq_t, seq, 0,
                                                       ctx.work / "ckpt" / f"inner_{arch}_s0.pt", log, epochs=sel["epochs"])
        p = dl.predict(model, ins_va, seq_t, L, dpb).astype(np.float32)
        np.save(ctx.work / "inner" / f"{arch}_s0.npy", p)
        write_json(u, {"family": arch, "seed": 0, "epochs": sel["epochs"], "curve": curve, "n_train_days": n_days,
                       "days_per_batch_used": dpb_used, "oom_retries": n_oom, "seconds": round(time.time() - t1, 1),
                       "peak_vram_mb": round(torch.cuda.max_memory_allocated() / 2**20), **ctx.vram.take()})
        log(f"inner {arch} done {time.time() - t1:.0f}s")
        del model, ins_tr, ins_va, seq_t
        gc.collect()
        torch.cuda.empty_cache()


def stage_final(ctx: Ctx) -> None:
    import torch

    from quantmind.research.gpu import dl
    from quantmind.research.gpu.configs import DL_MIN_FREE_VRAM_MB, DL_SEEDS, TREE_SETTINGS
    from quantmind.research.gpu.nets import INPUTS
    from quantmind.research.gpu.runtime import wait_for_vram
    from quantmind.research.gpu.trees import FAMILIES, TreeInput, train_target
    if (ctx.bundle / "manifest.json").exists():
        abort(f"{ctx.bundle} already has a manifest; refusing to overwrite")
    ext = {"xgb": "ubj", "cat": "cbm"}
    for fam_name in ("xgb", "cat"):
        sel, st = ctx.selected(fam_name), TREE_SETTINGS[fam_name]
        stride = st.get("day_stride", 1)
        seeds = [s for s in range(st["seeds"]) if not ctx.unit(f"final_{fam_name}_s{s}").exists()]
        if not seeds:
            continue
        fam = FAMILIES[fam_name]()
        d = ctx.bundle / fam_name
        d.mkdir(parents=True, exist_ok=True)
        pb = ctx.load_scoring(ctx.score_days)
        Xp = TreeInput(ctx.md, pb)
        for par in sorted({s % stride for s in seeds}):        # 隔 stride 天取一天，偏移 = 种子 % stride（同 run_trees）
            full = ctx.load_labelled("final_train", ctx.train_days[par::stride])
            rows, y = train_target(full, H, sel["params"]["objective"])
            day = full.meta["day"].to_numpy()[rows]
            X = TreeInput(ctx.md, full, rows)
            n_days = len(full.days)
            del full
            for s in [s for s in seeds if s % stride == par]:
                wait_for_vram(st["min_free_vram_mb"], log=log)
                t1 = time.time()
                model = fam.fit(sel["params"], X, y, day, sel["rounds"], seed=s)
                p = fam.predict(model, Xp, sel["rounds"]).astype(np.float32)
                mfile = d / f"k{K:02d}_s{s}.{ext[fam_name]}"
                tmp = d / f".tmp_k{K:02d}_s{s}.{ext[fam_name]}"
                model.save_model(str(tmp))
                os.replace(tmp, mfile)
                np.save(ctx.work / "final" / f"{fam_name}_s{s}.npy", p)
                write_json(ctx.unit(f"final_{fam_name}_s{s}"),
                           {"family": fam_name, "seed": s, "rounds": sel["rounds"], "n_train": int(len(y)),
                            "n_train_days": n_days, "day_stride": stride, "day_offset": par, "file": mfile.name,
                            "seconds": round(time.time() - t1, 1), **ctx.vram.take()})
                log(f"final {fam_name} seed {s} {time.time() - t1:.0f}s")
                del model
                gc.collect()
            del X
            gc.collect()
        del Xp, pb
        gc.collect()
    rd = _run_dl()
    for arch in ("tabm", "seqfusion"):
        seeds = [s for s in range(DL_SEEDS) if not ctx.unit(f"final_{arch}_s{s}").exists()]
        if not seeds:
            continue
        sel = ctx.selected(arch)
        cfg = dict(sel["params"])
        L, dpb = cfg.get("L", 1), cfg["days_per_batch"]
        seq = dl.SeqStore(ctx.root) if "seq" in INPUTS[arch] else None
        d = ctx.bundle / arch
        d.mkdir(parents=True, exist_ok=True)
        wait_for_vram(DL_MIN_FREE_VRAM_MB, log=log)
        pb = ctx.load_scoring(ctx.score_days)
        norm, seq_t, ins_tr, ins_pred, n_days = _dl_phase(ctx, arch, cfg, seq, "final_train", ctx.train_days, pb)
        del pb
        arrs = {"mkt_mu": norm.mkt.mu, "mkt_sd": norm.mkt.sd,
                **({"seq_mu": norm.seq_mu, "seq_sd": norm.seq_sd, "seq_lo": norm.seq_lo, "seq_hi": norm.seq_hi}
                   if norm.seq_mu is not None else {})}
        norm_file = d / "norm.npz"
        if norm_file.exists():                               # 续跑：重算的归一化必须与已存的逐值相同
            z = np.load(norm_file)
            if not all(np.array_equal(z[k], v, equal_nan=True) for k, v in arrs.items()):
                abort(f"{arch}: recomputed normalisation differs from the stored norm.npz")
        else:
            np.savez(d / ".tmp_norm.npz", **arrs)
            os.replace(d / ".tmp_norm.npz", norm_file)
        for s in seeds:
            wait_for_vram(1000, log=log)
            torch.cuda.reset_peak_memory_stats()
            t1 = time.time()
            model, curve, dpb_used, n_oom = rd.train_retry(arch, cfg, ctx.md, ins_tr, None, seq_t, seq, s,
                                                           ctx.work / "ckpt" / f"final_{arch}_s{s}.pt", log, epochs=sel["epochs"])
            p = dl.predict(model, ins_pred, seq_t, L, dpb).astype(np.float32)
            wfile = d / f"k{K:02d}_s{s}_state.pt"
            tmp = d / f".tmp_k{K:02d}_s{s}_state.pt"
            torch.save(model.state_dict(), tmp)
            os.replace(tmp, wfile)
            np.save(ctx.work / "final" / f"{arch}_s{s}.npy", p)
            write_json(ctx.unit(f"final_{arch}_s{s}"),
                       {"family": arch, "seed": s, "epochs": sel["epochs"], "curve": curve, "n_train_days": n_days,
                        "days_per_batch_used": dpb_used, "oom_retries": n_oom, "file": wfile.name,
                        "seconds": round(time.time() - t1, 1),
                        "peak_vram_mb": round(torch.cuda.max_memory_allocated() / 2**20), **ctx.vram.take()})
            log(f"final {arch} seed {s} {time.time() - t1:.0f}s")
            del model
            torch.cuda.empty_cache()
        del ins_tr, ins_pred, seq_t
        gc.collect()
        torch.cuda.empty_cache()


def _git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True).stdout.strip()


def stage_manifest(ctx: Ctx) -> None:
    import catboost
    import torch
    import xgboost as xgb
    if (ctx.bundle / "manifest.json").exists():
        log("manifest exists, skip")
        return
    man = {"what": "T-063：ENS 20 日第 19 折影子挑战臂模型包（切点 2026-10-08；不替换生产包，不写注册表，M1 不停表）",
           "task": "docs/work/tasks/T-063.md", "fold": K, "horizon": H, "cutoff": str(CUT.date()),
           "role": "shadow challenger candidate; NOT production",
           "fold_def": ctx.summary(), "guard": ctx.guard.rec, "inputs": input_files(ctx),
           "hyperparameters_from": f"data/gpu_v1/runs/<family>_{H}/ledger/k{K_REF:02d}_selected.json (no inner selection)",
           "scored_days": [str(ctx.score_days[0].date()), str(ctx.score_days[-1].date())],
           "env": {"xgboost": xgb.__version__, "catboost": catboost.__version__, "torch": torch.__version__,
                   "numpy": np.__version__, "pandas": pd.__version__, "python": sys.version.split()[0],
                   "gpu": subprocess.run(["nvidia-smi", "--query-gpu=name,driver_version,memory.total",
                                          "--format=csv,noheader"], capture_output=True, text=True).stdout.strip()},
           "code": {"git_head": _git("rev-parse", "HEAD"), "git_branch": _git("rev-parse", "--abbrev-ref", "HEAD"),
                    "script": str(Path(__file__).resolve().relative_to(REPO)), "script_sha256": sha(Path(__file__).resolve())},
           "families": {}, "inner_sanity_units": {}}
    total = 0.0
    for fam in FAMS:
        rec = {"selected": ctx.selected(fam), "seeds": {}}
        if fam in ("tabm", "seqfusion"):
            rec["norm_file"] = "norm.npz"
            rec["norm_sha256"] = sha(ctx.bundle / fam / "norm.npz")
        for s in range(5):
            u = json.loads(ctx.unit(f"final_{fam}_s{s}").read_text(encoding="utf-8"))
            f = ctx.bundle / fam / u["file"]
            rec["seeds"][str(s)] = {"file": u["file"], "sha256": sha(f), "bytes": f.stat().st_size,
                                    **{k: v for k, v in u.items() if k not in ("file", "family", "seed", "curve")}}
            total += u["seconds"]
        rec["seconds_5_seeds"] = round(sum(v["seconds"] for v in rec["seeds"].values()), 1)
        man["families"][fam] = rec
        iu = json.loads(ctx.unit(f"inner_{fam}_s0").read_text(encoding="utf-8"))
        man["inner_sanity_units"][fam] = {k: v for k, v in iu.items() if k != "curve"}
    man["final_train_seconds_total"] = round(total, 1)
    man["inner_sanity_seconds_total"] = round(sum(v["seconds"] for v in man["inner_sanity_units"].values()), 1)
    man["peak_vram_mb_torch"] = {f: max(v.get("peak_vram_mb", 0) for v in man["families"][f]["seeds"].values())
                                 for f in ("tabm", "seqfusion")}
    man["peak_used_mib_whole_gpu"] = max(v["peak_used_mib_whole_gpu"] for f in FAMS for v in man["families"][f]["seeds"].values())
    man["features_json_sha256"] = man["inputs"]["files"]["data/gpu_v1/model/v1/features.json"]["sha256"]
    man["utc_written"] = datetime.now(UTC).isoformat()
    write_json(ctx.bundle / "manifest.json", man)
    lines = [f"{sha(p)}  {p.relative_to(ctx.bundle).as_posix()}" for p in sorted(ctx.bundle.rglob("*"))
             if p.is_file() and p.name != "SHA256SUMS"]
    (ctx.bundle / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")
    ctx.evidence.mkdir(parents=True, exist_ok=True)
    (ctx.evidence / f"bundle_manifest_{BUNDLE_NAME}.json").write_bytes((ctx.bundle / "manifest.json").read_bytes())
    (ctx.evidence / f"SHA256SUMS_{BUNDLE_NAME}").write_bytes((ctx.bundle / "SHA256SUMS").read_bytes())
    log(f"manifest sha256 {sha(ctx.bundle / 'manifest.json')} final_train_seconds_total {man['final_train_seconds_total']}")


def _cmp(new: np.ndarray, old: np.ndarray) -> dict:
    new, old = np.asarray(new, dtype=np.float64), np.asarray(old, dtype=np.float64)
    return {"n": int(len(new)), "max_abs_diff": float(np.max(np.abs(new - old))),
            "pearson": float(np.corrcoef(new, old)[0, 1]),
            "exact_share_f32": float(np.mean(new.astype(np.float32) == old.astype(np.float32)))}


def _final_scores(ctx: Ctx, pb) -> dict[str, pd.Series]:
    from quantmind.research.gpu.ensemble import rank_average, rank_average_frames
    day = pb.meta["day"].to_numpy()
    key = pd.MultiIndex.from_arrays([pd.to_datetime(pb.meta["as_of"]), pb.meta["ticker"]], names=["as_of", "ticker"])
    out = {fam: pd.Series(rank_average([np.load(ctx.work / "final" / f"{fam}_s{s}.npy") for s in range(5)], day), index=key)
           for fam in FAMS}
    out["ENS"] = rank_average_frames({f: out[f] for f in FAMS})
    return out


def stage_verify(ctx: Ctx) -> None:
    """生产打分函数从磁盘上的包重新打分（标准见 T-063 第 7 节）。GpuLease 在本进程内换成空操作；打分块的标签置缺失。"""
    import quantmind.line_a.gpu_lease as gl
    from quantmind.research.gpu import data as gdata
    from quantmind.research.gpu.runtime import wait_for_vram

    class _NoLease:
        def __init__(self, *a, **k) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a) -> bool:
            return False

    gl.GpuLease = _NoLease
    orig = gdata.ModelData.load

    def load_no_labels(self, days, columns=None):
        b = orig(self, days, columns)
        b.meta["y20"] = np.nan
        b.meta["y63"] = np.nan
        return b

    gdata.ModelData.load = load_no_labels
    from quantmind.line_a.scoring import score_ens20
    wait_for_vram(4500, log=log)
    t1 = time.time()
    out, raw = score_ens20(ctx.root, ctx.score_days, ctx.bundle, horizon=H, fold=K)
    gdata.ModelData.load = orig
    res = {"scorer": "quantmind.line_a.scoring.score_ens20 (GpuLease replaced by a no-op in this process only)",
           "days": [str(ctx.score_days[0].date()), str(ctx.score_days[-1].date())], "n_rows": int(len(out)),
           "families": {}, "seconds": None}
    for fam in FAMS:
        seeds = {str(s): _cmp(raw[fam][s], np.load(ctx.work / "final" / f"{fam}_s{s}.npy")) for s in range(5)}
        rec = {"seeds": seeds}
        if fam == "xgb":
            rec["check_pass"] = all(v["max_abs_diff"] == 0 for v in seeds.values())
        elif fam == "cat":
            rec["flag_low_corr"] = any(v["pearson"] < 0.99 for v in seeds.values())
        else:
            rec["check_pass"] = all(v["max_abs_diff"] <= 1e-3 and v["pearson"] >= 0.9999 for v in seeds.values())
        res["families"][fam] = rec
    mine = _final_scores(ctx, ctx.load_scoring(ctx.score_days))
    both = pd.concat([out["ENS"].rename("disk"), mine["ENS"].rename("mem")], axis=1).dropna()
    res["ens_disk_vs_in_process"] = {"n": int(len(both)), "pearson": float(both["disk"].corr(both["mem"])),
                                     "spearman": float(both["disk"].corr(both["mem"], method="spearman")),
                                     "max_abs_diff": float((both["disk"] - both["mem"]).abs().max())}
    res["seconds"] = round(time.time() - t1, 1)
    res.update(ctx.vram.take())
    sc = out.reset_index()
    sc.to_parquet(ctx.work / "scores_fold19_from_bundle.parquet", index=False)
    res["scores_file"] = {"path": str((ctx.work / "scores_fold19_from_bundle.parquet").relative_to(ctx.root)),
                          "sha256": sha(ctx.work / "scores_fold19_from_bundle.parquet")}
    write_json(ctx.work / "verify_reload.json", res)
    write_json(ctx.evidence / "verify_reload.json", res)
    log("verify: " + json.dumps({"xgb": res["families"]["xgb"]["check_pass"], "tabm": res["families"]["tabm"]["check_pass"],
                                 "seqfusion": res["families"]["seqfusion"]["check_pass"],
                                 "cat_low_corr": res["families"]["cat"]["flag_low_corr"], "ens": res["ens_disk_vs_in_process"]}))


def _ic_by_day(score: pd.Series, y: pd.Series) -> pd.Series:
    from quantmind.research.gpu.metrics import rank_ic_by_date
    return rank_ic_by_date(score, y)


def _desc(x: pd.Series) -> dict:
    return {"mean": float(x.mean()), "std": float(x.std(ddof=1)) if len(x) > 1 else None, "n_days": int(len(x))}


def stage_compare(ctx: Ctx) -> None:
    """与第 18 折的描述性对照（T-063 第 8 节）。只描述，不检验、不出区间。"""
    from quantmind.research.gpu.ensemble import rank_average, rank_average_frames
    names = (*FAMS, "ENS")
    grid = set(ctx.grid)
    # 第 18 折已存折预测（与 p7 冻结清单核对 sha256）
    p7 = {f["path"]: f["sha256"] for f in json.loads(
        (REPO / "docs/work/evidence/T-030/p7/data_sha256.json").read_text(encoding="utf-8"))["files"]}
    old, old_files = {}, {}
    for fam in FAMS:
        rel = f"data/gpu_v1/preds/{fam}_{H}/fold_{K_REF}.parquet"
        s = sha(ctx.root / rel)
        old_files[rel] = {"sha256": s, "equals_p7_manifest": p7.get(rel) == s}
        if p7.get(rel) != s:
            abort(f"{rel}: sha256 differs from the T-030 p7 freeze manifest")
        q = pd.read_parquet(ctx.root / rel)
        q["as_of"] = pd.to_datetime(q["as_of"])
        old[fam] = q.set_index(["as_of", "ticker"])["score"]
    old["ENS"] = rank_average_frames({f: old[f] for f in FAMS})
    res = {"note": "全部描述性：不作检验、不出区间、不下结论。全部样本 as_of ≤ 2026-10-09；带标签的样本标签终点 ≤ 2026-09-30。",
           "fold18_pred_files": old_files, "guard": ctx.guard.rec}

    # ---- C2 / C1：第 19 折内层模型（固定配置，种子 0） ----
    va = ctx.load_labelled("inner_val", ctx.val_days)
    day = va.meta["day"].to_numpy()
    key = pd.MultiIndex.from_arrays([pd.to_datetime(va.meta["as_of"]), va.meta["ticker"]], names=["as_of", "ticker"])
    y = pd.Series(va.meta["y20"].to_numpy(dtype=np.float64), index=key)
    top = pd.Series(va.meta["top1500"].to_numpy().astype(bool), index=key)
    inner = {fam: pd.Series(rank_average([np.load(ctx.work / "inner" / f"{fam}_s0.npy")], day), index=key) for fam in FAMS}
    inner["ENS"] = rank_average_frames({f: inner[f] for f in FAMS})
    inner = {nm: s.reindex(key) for nm, s in inner.items()}       # ENS 只在四族都有分数的行上有值，对齐回全部行
    c2 = {}
    for nm in names:
        ic = _ic_by_day(inner[nm][top], y[top])
        c2[nm] = {"fold19_inner_ic_fixed_config_seed0": _desc(ic),
                  "fold18_ledger_inner_ic": None if nm == "ENS" else ctx.selected(nm)["inner_ic"]}
    res["C2_inner_sanity"] = {
        "fold19_window": [str(ctx.val_days[0].date()), str(ctx.val_days[-1].date()), len(ctx.val_days)],
        "fold18_window": [str(ctx.f_ref.inner_val_days[0].date()), str(ctx.f_ref.inner_val_days[-1].date()),
                          len(ctx.f_ref.inner_val_days)],
        "caveat": "两个窗口不同期，数值不能相减；第 18 折的 inner_ic 是内层选择时曲线上的最大值，第 19 折是固定点。",
        "by_model": c2}
    ctx.guard.check_days("compare_c1_ic", ctx.ov_days)
    ov = pd.DatetimeIndex(ctx.ov_days)
    in_ov = key.get_level_values("as_of").isin(ov)
    c1 = {}
    for nm in names:
        df = pd.DataFrame({"a": inner[nm][in_ov], "y": y[in_ov], "top": top[in_ov]})
        df["b"] = old[nm].reindex(df.index)
        df = df[df["top"]].drop(columns="top").dropna()
        ia, ib = _ic_by_day(df["a"], df["y"]), _ic_by_day(df["b"], df["y"])
        both = pd.concat([ia.rename("fold19_inner"), ib.rename("fold18")], axis=1).dropna()
        wk = both[both.index.isin(grid)]
        c1[nm] = {"fold19_inner_seed0": _desc(both["fold19_inner"]), "fold18_stored_5seeds": _desc(both["fold18"]),
                  "paired_diff_mean_19inner_minus_18": float((both["fold19_inner"] - both["fold18"]).mean()),
                  "n_rows": int(len(df)),
                  "weekly_grid_days": {"n": int(len(wk)), "fold19_inner_mean": float(wk["fold19_inner"].mean()),
                                       "fold18_mean": float(wk["fold18"].mean())},
                  "per_day": [{"as_of": str(d.date()), "fold19_inner": float(r["fold19_inner"]), "fold18": float(r["fold18"])}
                              for d, r in both.iterrows()]}
    res["C1_overlap_validation_ic"] = {
        "days": [str(ov[0].date()), str(ov[-1].date()), len(ov)], "pool": "top1500，两边都有分数且标签非缺失",
        "caveat": "两边都是样本外，但不对等：第 19 折一侧是内层模型（单种子，训练标签终点 ≤ 2026-03-02），"
                  "第 18 折一侧是 5 个种子的终训模型（训练标签终点 ≤ 2026-06-30）。不是第 19 折终训包的表现。",
        "by_model": c1}
    del va

    # ---- C3：终训包分数一致性（不用标签） ----
    pb = ctx.load_scoring(ctx.score_days)
    fin = _final_scores(ctx, pb)
    key = pd.MultiIndex.from_arrays([pd.to_datetime(pb.meta["as_of"]), pb.meta["ticker"]], names=["as_of", "ticker"])
    top = pd.Series(pb.meta["top1500"].to_numpy().astype(bool), index=key)
    last_train = ctx.train_days[-1]
    c3 = {}
    for nm in names:
        df = pd.DataFrame({"a": fin[nm].reindex(key), "b": old[nm].reindex(key), "top": top})
        df = df[df["top"]].drop(columns="top").dropna()
        g = df.groupby(level="as_of")
        rho = g.apply(lambda x: x["a"].rank().corr(x["b"].rank()))
        ovl = g.apply(lambda x: len(set(x["a"].nlargest(300).index) & set(x["b"].nlargest(300).index)) / 300.0)
        seg_a, seg_b = rho.index <= last_train, rho.index > last_train
        c3[nm] = {"spearman_all": _desc(rho), "spearman_A_in_fold19_train_asof": _desc(rho[seg_a]),
                  "spearman_B_after_fold19_train_asof": _desc(rho[seg_b]),
                  "top300_overlap_all": _desc(ovl), "top300_overlap_A": _desc(ovl[seg_a]), "top300_overlap_B": _desc(ovl[seg_b]),
                  "min_spearman": float(rho.min()), "n_rows": int(len(df)),
                  "per_day": [{"as_of": str(d.date()), "spearman": float(rho[d]), "top300_overlap": float(ovl[d])}
                              for d in rho.index]}
    res["C3_score_agreement_no_labels"] = {
        "days": [str(ctx.score_days[0].date()), str(ctx.score_days[-1].date()), len(ctx.score_days)],
        "segment_A": f"as_of ≤ {last_train.date()}（在第 19 折训练 as_of 之内）", "segment_B": f"as_of > {last_train.date()}",
        "pool": "top1500，两边都有分数；前 300 名按分数从高到低", "labels_used": False, "by_model": c3}
    write_json(ctx.work / "compare_fold18.json", res)
    write_json(ctx.evidence / "compare_fold18.json", res)
    log("compare C1 ENS: " + json.dumps({k: v for k, v in c1["ENS"].items() if k != "per_day"}, ensure_ascii=False))
    log("compare C2: " + json.dumps(c2, ensure_ascii=False))
    log("compare C3 ENS: " + json.dumps({k: v for k, v in c3["ENS"].items() if k != "per_day"}, ensure_ascii=False))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("root", type=Path)
    ap.add_argument("--stage", default="all", choices=["guard", "inner", "final", "manifest", "verify", "compare", "all"])
    ap.add_argument("--evidence", type=Path, default=REPO / "docs/work/evidence/T-063")
    a = ap.parse_args()
    os.environ.setdefault("WRITE_MODE", "parquet_only")
    from quantmind.research.gpu.runtime import cap_torch_memory, start_ram_guard
    start_ram_guard()
    log(f"start stage={a.stage} root={a.root} script_sha256={sha(Path(__file__).resolve())} head={_git('rev-parse', 'HEAD')}")
    ctx = Ctx(a.root, a.evidence)
    stages = ["guard", "inner", "final", "manifest", "verify", "compare"] if a.stage == "all" else [a.stage]
    if set(stages) & {"inner", "final", "verify"}:
        cap_torch_memory()
    for st in stages:
        t1 = time.time()
        {"guard": stage_guard, "inner": stage_inner, "final": stage_final, "manifest": stage_manifest,
         "verify": stage_verify, "compare": stage_compare}[st](ctx)
        log(f"stage {st} done in {time.time() - t1:.0f}s")
        gc.collect()
    log("all requested stages done")


if __name__ == "__main__":
    main()
