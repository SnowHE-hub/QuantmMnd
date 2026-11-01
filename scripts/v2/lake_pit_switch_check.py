"""scripts/v2/lake_pit_switch_check.py — "只换快照路径、数据相同"时四维 / v4 / 助手的输出逐字节不变（V2 U15）.

在一个固定的沙盒路径 S 下两次运行同样的计算，只改 S/data/lake_pit 指向哪里：
  A（现状）：S/data/lake_pit → 真实的 data/lake_pit（10-22 那次拉取的真实目录）；
  B（切换后）：S/data/lake_pit → S/data/lake_pit_snapshots/20261022/（真实 10-22 文件的 copy2 副本：字节、大小、mtime 相同，inode 不同），
  与 scripts/v2/lake_pit_pointer.py 第一次 switch 之后的布局相同。
S/data/ 下其余条目都链接到真实 data/（只读）；产物写到 S/out（QM_V2_OUT），公告分类缓存只读真实目录（QM_V2_ANN_DIR）。
两次的路径字符串完全相同，所以任何差异都只能来自"指针指向哪里"。比对：
  - 四维：pillars 的 features、scores、veto（as_of 当天，pillars.daily 的 step_features / step_scores）parquet 逐字节；清单去掉时间戳后逐字节；
  - pit_fundamentals（四维与竞技场共用的 T-039 v1a 财务指标）：结果的 parquet 字节与 info；
  - v4：regime_v4.build.run_day(as_of)（预先把真实的 v4 产物里 as_of 之前的文件复制进 S/out），产物 parquet 逐字节；
    另外检查这个进程没有 import 读 lake_pit 的模块（pillars.sources / pit_fundamentals / pit_versions / assistant.versions）；
  - 助手与 Line A DataTools：version_financials / version_forecasts / DataTools(pit_versions=True) 的 JSON 逐字节（若干股票与 as_of）。
只读真实数据，只写 S；不调用任何外部接口。≥ 2 GB，经 heavy_run.sh 运行。
用法：python scripts/v2/lake_pit_switch_check.py --sandbox /home/lenovo/t030_scratch/beta2_u15_switch --as-of 2026-10-30 --out report.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

REAL_ROOT = Path("/home/lenovo/projects/quantmind")
REAL = REAL_ROOT / "data"
REPO = Path(__file__).resolve().parents[2]
VOLATILE = ("built_at", "started_at", "finished_at", "git_head", "seconds")
ASSIST_CASES = (("000928.SZ", "20260506"), ("000637.SZ", "20250830"), ("688981.SH", "20261030"), ("002089.SZ", "20190430"),
                ("600519.SH", "20261030"), ("603398.SH", "20250715"), ("688669.SH", "20240222"))


def sha_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def strip(o):
    if isinstance(o, dict):
        return {k: strip(v) for k, v in o.items() if k not in VOLATILE}
    if isinstance(o, list):
        return [strip(v) for v in o]
    return o


def build(S: Path, layout: str, as_of: str) -> None:
    data = S / "data"
    if data.exists():
        shutil.rmtree(data)
    data.mkdir(parents=True)
    for e in REAL.iterdir():
        if e.name in ("lake_pit", "lake_pit_snapshots"):
            continue
        os.symlink(e, data / e.name)
    if layout == "A":
        os.symlink(REAL / "lake_pit", data / "lake_pit")
    else:
        snap = data / "lake_pit_snapshots/20261022"
        snap.mkdir(parents=True)
        for f in (REAL / "lake_pit").iterdir():
            if f.is_file():
                shutil.copy2(f, snap / f.name)
            else:
                os.symlink(f, snap / f.name)                # raw/：读取方不读，链接即可
        os.symlink("lake_pit_snapshots/20261022", data / "lake_pit")
    out = S / "out"
    if out.exists():
        shutil.rmtree(out)
    # v4 的每日增量要上一份文件：把真实 v4 产物里 as_of 之前的文件复制进沙盒产物目录
    ext = REAL / "line_a_v2/v2/market_ext"                  # v4 的外盘序列（只读副本）
    if ext.exists():
        shutil.copytree(ext, out / "market_ext", copy_function=shutil.copy2)
    for d in (REAL / "line_a_v2/v2/regime").glob("regime-v4-*"):
        dst = out / "regime" / d.name
        dst.mkdir(parents=True, exist_ok=True)
        for f in d.iterdir():
            if f.is_file() and as_of not in f.name:
                shutil.copy2(f, dst / f.name)


def probe(S: Path, as_of: str, part: str) -> dict:
    """在子进程里跑：先把 pillars 的根路径改到沙盒，再导入其余模块。"""
    os.environ["QM_V2_OUT"] = str(S / "out")
    os.environ["QM_V2_ANN_DIR"] = str(REAL / "line_a_v2/v2/pillars/ann_events")
    sys.path.insert(0, str(REPO))
    import pandas as pd

    import quantmind.v2.pillars.common as c
    c.ROOT, c.DATA, c.LAKE = S, S / "data", S / "data/lake"
    res: dict = {}
    if part == "fourdim":
        import io

        from quantmind.v2.pillars import sources
        sources.LAKE_PIT = S / "data/lake_pit"
        sources.LAKE = c.LAKE
        sources.CNINFO_PARTS = c.LAKE / "text/cninfo/_parts"
        from quantmind.v2.pit_fundamentals import pit_fundamentals
        fi, info = pit_fundamentals(S, ("roe_yearly", "netprofit_margin", "debt_to_assets"))
        buf = io.BytesIO()
        fi.to_parquet(buf, index=False)
        res["pit_fundamentals"] = {"parquet_sha256": hashlib.sha256(buf.getvalue()).hexdigest(), "info": info, "rows": len(fi)}
        from quantmind.v2.pillars import daily
        r1 = daily.step_features(pd.Timestamp(as_of))
        r2 = daily.step_scores(pd.Timestamp(as_of))
        res["step_features"], res["step_scores"] = strip(r1), strip(r2)
    elif part == "v4":
        from quantmind.v2.regime_v4 import build as b4
        r = b4.run_day(pd.Timestamp(as_of))
        res["run_day"] = strip(json.loads(json.dumps(r, default=str)))
        res["modules_reading_lake_pit_imported"] = sorted(m for m in sys.modules if m in (
            "quantmind.v2.pillars.sources", "quantmind.v2.pit_fundamentals", "quantmind.v2.pit_versions", "quantmind.v2.assistant.versions"))
    elif part == "assistant":
        from quantmind.line_a.harness.tools_data import DataTools
        from quantmind.v2.assistant.versions import Versions, version_financials, version_forecasts
        h = {}
        for tk, d in ASSIST_CASES:
            data = S / "data"
            vs = Versions(lake=data / "lake", lake_pit=data / "lake_pit", frozen_fina=data / "lake/_backup_20261019/fina_indicator_full.parquet")
            dt = DataTools(lake=data / "lake", as_of=d)
            iso = f"{d[:4]}-{d[4:6]}-{d[6:]}"
            blob = json.dumps([version_financials(dt.financial_snapshot(tk, periods=8), tk, iso, vs),
                               version_forecasts(dt.forecasts_and_express(tk), tk, iso, vs),
                               DataTools(lake=data / "lake", as_of=d, pit_versions=True).financial_snapshot(tk, periods=8)],
                              ensure_ascii=False, default=str)
            h[f"{tk}@{d}"] = hashlib.sha256(blob.encode()).hexdigest()
        res["assistant_and_datatools"] = h
    return res


def files_digest(S: Path) -> dict:
    out = S / "out"
    d = {}
    for p in sorted(out.rglob("*")):
        if p.is_file():
            rel = str(p.relative_to(out))
            if p.suffix == ".json":
                d[rel] = hashlib.sha256(json.dumps(strip(json.loads(p.read_text(encoding="utf-8"))), sort_keys=True,
                                                   ensure_ascii=False).encode()).hexdigest()
            else:
                d[rel] = sha_file(p)
    return d


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sandbox", type=Path, required=True)
    ap.add_argument("--as-of", required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--probe", choices=["fourdim", "v4", "assistant"])
    a = ap.parse_args(argv)
    if a.probe:
        print("PROBE_JSON " + json.dumps(probe(a.sandbox, a.as_of, a.probe), ensure_ascii=False, default=str), flush=True)
        return 0
    S = a.sandbox
    report = {"as_of": a.as_of, "sandbox": str(S), "layouts": {}}
    for layout in ("A", "B"):
        build(S, layout, a.as_of)
        lay = {"lake_pit_resolves_to": str((S / "data/lake_pit").resolve()), "parts": {}}
        for part in ("fourdim", "v4", "assistant"):
            r = subprocess.run([sys.executable, __file__, "--sandbox", str(S), "--as-of", a.as_of, "--out", str(a.out), "--probe", part],
                               capture_output=True, text=True, cwd=str(REPO), env={**os.environ, "PYTHONPATH": str(REPO)})
            line = next((x for x in r.stdout.splitlines() if x.startswith("PROBE_JSON ")), None)
            lay["parts"][part] = json.loads(line[len("PROBE_JSON "):]) if line else {"error": (r.stderr or r.stdout)[-3000:], "rc": r.returncode}
        lay["out_files"] = files_digest(S)
        report["layouts"][layout] = lay
        print(f"[switch_check] layout {layout} done: {sorted(lay['parts'])}", flush=True)
    A, B = report["layouts"]["A"], report["layouts"]["B"]
    comp = {"resolves_differ": A["lake_pit_resolves_to"] != B["lake_pit_resolves_to"]}
    for part in ("fourdim", "v4", "assistant"):
        comp[part] = {"identical": json.dumps(A["parts"][part], sort_keys=True, default=str) == json.dumps(B["parts"][part], sort_keys=True, default=str),
                      "error": any("error" in x["parts"][part] for x in (A, B))}
    comp["out_files_identical"] = A["out_files"] == B["out_files"]
    comp["out_files"] = sorted(A["out_files"])
    # 参考：与真实生产产物比（lake 之后可能更新过，不同不算失败）
    ref = {}
    for rel, h in A["out_files"].items():
        real = REAL / "line_a_v2/v2" / rel
        if real.exists() and real.suffix == ".parquet":
            ref[rel] = sha_file(real) == h
    comp["vs_production_parquet_same"] = ref
    report["comparison"] = comp
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(report, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(json.dumps(comp, ensure_ascii=False, indent=1))
    ok = comp["resolves_differ"] and comp["out_files_identical"] and all(comp[p]["identical"] and not comp[p]["error"]
                                                                         for p in ("fourdim", "v4", "assistant"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
