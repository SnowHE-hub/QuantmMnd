"""quantmind.v2.pillars.daily — V2 每日增量软步骤（D3a）：pillars-v4 特征与评分 + regime-v3 延长 + 当日清单.

为什么是"软步骤"：
1. 只在生产日运行（qm-t035 的 cron_daily_shadow.sh）完成之后跑：完成标记 = 日志目录 <YYYYMMDD>/status 里的 "ALL DONE"，
   或 cron.log 里的 "done <日期>"；没完成就等（--wait-minutes）或退出，不抢资源、不读写生产目录；
2. 每一步独立记录 rc 与错误，失败不影响其他步骤的记录，最后整体以非 0 退出；
3. 只写新路径、不覆盖：同日产物已存在时重算并逐位比对，相同则跳过；不同则另存 <名>.conflict-<时间>.parquet、记为失败，两份都保留；
4. 态势延长到 D 时，D 之前已有日期的标签必须与上一份标注逐位相同（滞后只依赖过去；V2-A5-fwd §1 的要求），否则失败。
入口：scripts/v2/daily_v2.sh（套 capped.sh）→ python -m quantmind.v2.pillars.daily --as-of D | --from D1 --to D2。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import traceback
from pathlib import Path

import pandas as pd

from quantmind.v2.pillars.common import OUT, Calendar, file_sig, git_head, write_json, write_parquet

PROD_LOG = Path("/home/lenovo/t030_scratch/logs/daily")
DAILY_OUT = OUT / "daily"


# ---------------------------------------------------------------- 生产日运行是否完成
def production_done(d, log_dir: Path = PROD_LOG) -> bool:
    d = pd.Timestamp(d)
    st = log_dir / d.strftime("%Y%m%d") / "status"
    if st.exists() and re.search(r"^ALL DONE", st.read_text(encoding="utf-8", errors="ignore"), re.M):
        return True
    cron = log_dir / "cron.log"
    if cron.exists():
        pat = re.compile(rf" done {d.date()}$")
        return any(pat.search(line) for line in cron.read_text(encoding="utf-8", errors="ignore").splitlines())
    return False


def wait_for_production(d, minutes: float, log_dir: Path = PROD_LOG, poll: float = 60.0, sleep=time.sleep) -> bool:
    end = time.time() + minutes * 60
    while True:
        if production_done(d, log_dir):
            return True
        if time.time() >= end:
            return False
        sleep(poll)


# ---------------------------------------------------------------- 只写新、已存在就比对
def roundtrip(df: pd.DataFrame) -> pd.DataFrame:
    """经过一次 parquet 读写（空值表示、dtype 与落盘文件一致），比较才有意义。"""
    import io
    b = io.BytesIO()
    df.to_parquet(b)
    b.seek(0)
    return pd.read_parquet(b)


def diff_summary(old: pd.DataFrame, new: pd.DataFrame) -> str:
    """只用于冲突报错的文案：列出有差异的列（与不同的行数）、形状 / 列 / 索引的差别。不参与判定。"""
    try:
        parts = []
        if old.shape != new.shape:
            parts.append(f"shape {old.shape} -> {new.shape}")
        gone = [c for c in old.columns if c not in new.columns]
        added = [c for c in new.columns if c not in old.columns]
        if gone:
            parts.append(f"columns only in existing file: {gone}")
        if added:
            parts.append(f"columns only in new result: {added}")
        if old.index.equals(new.index):
            a, b = old, new
        elif old.index.is_unique and new.index.is_unique:
            idx = old.index.intersection(new.index)
            parts.append(f"rows only in existing file: {len(old.index.difference(new.index))}, only in new result: {len(new.index.difference(old.index))}")
            a, b = old.loc[idx], new.loc[idx]
        else:
            parts.append("index differs (not unique; values not compared row by row)")
            a = b = None
        if a is not None:
            cols = []
            for c in [c for c in old.columns if c in new.columns]:
                x, y = a[c].reset_index(drop=True), b[c].reset_index(drop=True)
                if x.dtype != y.dtype:
                    cols.append(f"{c} (dtype {x.dtype} -> {y.dtype})")
                    continue
                try:
                    eq = (x == y)
                    eq = eq.fillna(False).astype(bool) if hasattr(eq, "fillna") else eq
                    n = int((~(eq | (x.isna() & y.isna()))).sum())
                except Exception:  # noqa: BLE001  比较不了的列（如列表）只报列名
                    n = -1
                if n:
                    cols.append(f"{c} ({n} rows)" if n > 0 else f"{c} (not comparable)")
            parts.append(f"differing columns: {', '.join(cols) if cols else 'none by value (dtype / index / metadata only)'}")
        return "; ".join(parts)
    except Exception as e:  # noqa: BLE001  文案生成失败不影响冲突判定
        return f"(diff summary unavailable: {type(e).__name__})"


def write_or_compare(path: Path, df: pd.DataFrame) -> str:
    """不存在 → 写，返回 written；存在且逐位相同 → identical；不同 → 另存 conflict 文件并抛错（两份都保留）。"""
    if not path.exists():
        write_parquet(path, df)
        return "written"
    old = pd.read_parquet(path)
    df = roundtrip(df)
    try:
        pd.testing.assert_frame_equal(old, df, check_exact=True)
        return "identical"
    except AssertionError as e:
        c = path.with_name(path.name.replace(".parquet", f".conflict-{time.strftime('%Y%m%dT%H%M%S')}.parquet"))
        write_parquet(c, df)
        raise RuntimeError(f"{path.name} exists and differs; new result kept as {c.name}; {diff_summary(old, df)}"
                           f" (re-running a past date: usually upstream event-snapshot revisions, see docs/v2/daily_v2.md);"
                           f" first difference: {str(e)[:300]}") from e


# ---------------------------------------------------------------- 步骤
def step_ann(d) -> dict:
    from quantmind.v2.pillars.ann_events import build as ann_build
    from quantmind.v2.pillars.common import load_cfg
    man = ann_build(load_cfg()["ann"]["start"], str(pd.Timestamp(d).date()), log=lambda *a: None)
    return {"days_written": man["days_written"], "tag": man["tag"]}


def step_features(d) -> dict:
    from quantmind.v2.pillars.common import load_cfg
    from quantmind.v2.pillars.features import compute_batch, features_dir, manifest
    from quantmind.v2.pillars.sources import Sources
    cfg = load_cfg()
    d = pd.Timestamp(d)
    src = Sources()
    df, info = compute_batch([d], (), src, cfg)[d]
    p = features_dir(cfg["rule_version"]) / f"{d.date()}.parquet"
    status = write_or_compare(p, df)
    if status == "written":
        write_json(p.with_suffix(".manifest.json"), manifest(d, df, info, src, cfg, p))
    return {"path": str(p), "status": status, "n_rows": int(len(df)), "rule_version": cfg["rule_version"],
            "inputs": {k: file_sig(v) if Path(v).is_file() else {"path": v} for k, v in sorted(src.used.items())}}


def step_scores(d) -> dict:
    from quantmind.v2.pillars.common import cfg_hash, load_cfg
    from quantmind.v2.pillars.features import load_features
    from quantmind.v2.pillars.score import COMPOSITE_LABEL, score_frame, scores_dir
    cfg = load_cfg()
    ds = str(pd.Timestamp(d).date())
    sc, veto = score_frame(load_features(ds, cfg["rule_version"]), cfg)
    od = scores_dir(cfg["rule_version"])
    s1 = write_or_compare(od / f"{ds}.parquet", sc)
    s2 = write_or_compare(od / f"{ds}.veto.parquet", veto)
    if s1 == "written":
        write_json(od / f"{ds}.manifest.json", {"as_of": ds, "rule_version": cfg["rule_version"], "cfg_hash": cfg_hash(cfg),
                                                "git_head": git_head(), "n_rows": int(len(sc)), "n_veto": int(sc["veto"].sum()),
                                                "composite": COMPOSITE_LABEL, "built_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")})
    return {"scores": s1, "veto": s2, "n_veto": int(sc["veto"].sum())}


def step_regime(d) -> dict:
    from quantmind.v2 import regime as rg
    cfg = rg.load_cfg()
    d = pd.Timestamp(d)
    od = rg.out_dir(cfg)
    prev = sorted(p for p in od.glob("regime_2*.parquet") if pd.Timestamp(p.stem[7:]) < d)
    src = rg.MarketSource()
    lab = rg.classify(rg.market_metrics(d, src, cfg), cfg)
    if lab.index[-1] != d:
        raise RuntimeError(f"regime labels end at {lab.index[-1].date()}, not {d.date()} (index data not yet in the lake?)")
    out = {"prev_file": prev[-1].name if prev else None}
    if prev:
        old = pd.read_parquet(prev[-1])
        new_prefix = roundtrip(lab).loc[: old.index[-1]]
        try:
            pd.testing.assert_frame_equal(old, new_prefix, check_exact=True)
        except AssertionError as e:
            raise RuntimeError(f"labels up to {old.index[-1].date()} changed vs {prev[-1].name}: {str(e)[:300]}") from e
        out["prefix_identical_days"] = int(len(old))
    p = od / f"regime_{d.date()}.parquet"
    out["status"] = write_or_compare(p, lab)
    if out["status"] == "written":
        write_json(p.with_name(p.name.replace(".parquet", ".manifest.json")),
                   {"rule_version": cfg["rule_version"], "end": str(d.date()), "git_head": git_head(),
                    "inputs": {k: file_sig(v) for k, v in sorted(src.used.items())},
                    "built_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "pit": "只用当日收盘后可得的数据；两融用前一交易日"})
    out["state"] = str(lab["state"].iloc[-1])
    return out


STEPS = (("ann", step_ann), ("features", step_features), ("scores", step_scores), ("regime", step_regime))


def run_day(d, steps=STEPS, out_root: Path | None = None) -> dict:
    """依次跑各步；每步独立 try，后续步骤若依赖前一步（评分依赖特征）而前一步失败则记为 skipped。返回清单（并写盘）。"""
    d = pd.Timestamp(d)
    res = {"as_of": str(d.date()), "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "git_head": git_head(), "steps": {}}
    try:
        from quantmind.v2.pillars.weights import LOADED_CODE
        res["code_loaded"] = LOADED_CODE
    except Exception:  # noqa: BLE001  清单信息，取不到不影响步骤
        res["code_loaded"] = None
    depends = {"scores": "features"}
    for name, fn in steps:
        need = depends.get(name)
        if need and res["steps"].get(need, {}).get("rc") != 0:
            res["steps"][name] = {"rc": None, "skipped": f"{need} failed"}
            continue
        t0 = time.time()
        try:
            r = fn(d)
            res["steps"][name] = {"rc": 0, "seconds": round(time.time() - t0, 1), **(r or {})}
        except Exception as e:  # noqa: BLE001  软步骤：记录后继续
            res["steps"][name] = {"rc": 1, "seconds": round(time.time() - t0, 1), "error": f"{type(e).__name__}: {e}"[:2000],
                                  "traceback": traceback.format_exc(limit=4)[-2000:]}
    res["rc"] = 0 if all(s.get("rc") == 0 for s in res["steps"].values()) else 1
    res["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    od = (out_root or DAILY_OUT) / str(d.date())
    write_json(od / f"manifest_{time.strftime('%Y%m%dT%H%M%S')}.json", res)
    return res


def trading_days(d1, d2) -> list[pd.Timestamp]:
    return list(Calendar.load().between(d1, d2))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--as-of")
    g.add_argument("--from", dest="d1")
    ap.add_argument("--to", dest="d2")
    ap.add_argument("--wait-minutes", type=float, default=0.0, help="生产日运行没完成时最多等多久（分钟）；0 = 不等，直接退出")
    ap.add_argument("--log-dir", default=str(PROD_LOG))
    a = ap.parse_args(argv)
    days = [pd.Timestamp(a.as_of)] if a.as_of else trading_days(a.d1, a.d2 or a.d1)
    if a.as_of and not Calendar.load().is_open(days[0]):
        print(f"{a.as_of} is not a trading day; nothing to do")
        return 0
    rc = 0
    for d in days:                                           # 按日期顺序；某天的生产运行没完成就停在这一天（后面的也不跑）
        if not wait_for_production(d, a.wait_minutes if d == days[0] else 0, Path(a.log_dir)):
            print(f"production daily run for {d.date()} not done; stop (nothing written)")
            return 3 if rc == 0 else rc
        r = run_day(d)
        print(json.dumps({"as_of": r["as_of"], "rc": r["rc"], "steps": {k: v.get("rc") for k, v in r["steps"].items()}}, ensure_ascii=False))
        rc = rc or r["rc"]
    return rc


if __name__ == "__main__":
    sys.exit(main())
