"""scripts/v2/run_arena.py — 赛马竞技场的运行入口（只写 data/line_a_v2/v2/arena/，不覆盖已有结果）.

用法（工作树根目录，PYTHONPATH=.，只用 CPU）：
  python scripts/v2/run_arena.py --list        # 登记的矩阵规模、窗口、确认性比较（不跑）
  python scripts/v2/run_arena.py --smoke       # 冒烟：W3 窗口 15 次运行（4 档 ENS 不退出 + 4 种风格 + 7 种退出），
                                               # 3 档与 T-052 存档净值逐日核对，结果写 smoke/<批次>/；只打印耗时与核对，不打印收益
  python scripts/v2/run_arena.py --timing      # 计时：L / LE 窗口上 3 个有代表性的组合各跑一次，只记耗时、内存与会计核对，
                                               # 不算指标、不存结果（用来估计全矩阵的耗时）
  python scripts/v2/run_arena.py --matrix [--shard 1/2] [--workers 1] [--blocks A,B,C,K] [--resume <批次>]
                                               # G3：全矩阵。要求预登记 docs/work/tasks/V2-G2.md 已提交且没有未提交的改动。
                                               # 单进程加载的内存峰值约 3.7 GB（建 Market 时），所以不在一个 4 GB 单元里 fork：
                                               # 用两个单元各跑一半（--shard 1/2、2/2，同一个 --resume 批次号），每个 1 个进程
  python scripts/v2/run_arena.py --analyze <批次>  # G3：确认性比较 C1–C4、描述性报告、近 20 日排行榜（arena/report.py）
"""
from __future__ import annotations

import argparse
import json
import os
import resource
import subprocess
import sys
import time
import traceback
from multiprocessing import get_context
from pathlib import Path

import pandas as pd

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from quantmind.v2.arena import store  # noqa: E402
from quantmind.v2.arena.data import SOURCES, load  # noqa: E402
from quantmind.v2.arena.engine import run_config, t052_windows, window_start  # noqa: E402
from quantmind.v2.arena.matrix import (  # noqa: E402
    MATRIX_EXITS,
    TIERS,
    ArenaConfig,
    config_of,
    registered,
    summary,
)
from quantmind.v2.arena.metrics import run_metrics  # noqa: E402
from quantmind.v2.arena.phases import market_phases  # noqa: E402

PREREG = "docs/work/tasks/V2-G2.md"
T052_RUNS = store.ROOT / "data/line_a_v2/t052_sim/runs"
G: dict = {}


def smoke_configs() -> list[ArenaConfig]:
    out = [ArenaConfig("W3", "ENS", "X0", aum, t["primary_n"], 4, 0, t["boards"]) for aum, t in TIERS.items()]
    out += [ArenaConfig("W3", s, "X0", 1_000_000, 30, 4, 0, "all") for s in ("DEF", "BAL", "AGG", "CON")]
    out += [ArenaConfig("W3", "ENS", x, 1_000_000, 30, 4, 0, "all") for x in MATRIX_EXITS if x != "X0"]
    return out


def _t052_ref(c: ArenaConfig) -> Path | None:
    """T-052 存档里同一主配置的净值（只有 10 万 / 100 万 / 1000 万三档、ENS、不退出、相位 0）。"""
    if c.style != "ENS" or c.exit != "X0" or c.phase or c.step != 4 or c.window not in ("W6", "W3"):
        return None
    p = T052_RUNS / f"{c.window}_ENS20_n{c.n}_s4_b2.0_open_{c.aum:d}_{c.boards}" / "nav.parquet"
    return p if p.exists() else None


def _one(row: dict) -> dict:
    c = config_of(row)
    t0 = time.time()
    try:
        out = run_config(c, G["data"])
        m = run_metrics(out, G["data"].index, G["labels"])
        extra = {"data_info": G["info"], "code_commit": G["commit"]}
        ref = _t052_ref(c)
        if ref is not None:
            s = pd.read_parquet(ref)["equity"]
            s.index = pd.to_datetime(s.index)
            e = out["result"]["nav"]["equity"]
            same = list(e.index) == list(s.index)
            extra["t052_check"] = {"reference": str(ref), "same_dates": same,
                                   "max_abs_diff": float((e - s).abs().max()) if same else None}
        store.save(G["set"], G["batch"], out, m, extra)
        return {"key": c.key, "ok": True, "secs_sim": out["secs_sim"], "secs_audit": out.get("secs_audit"),
                "checks_passed": out["checks"]["passed"], "n_trades": m["n_trades"],
                "n_exit_signals": m["exits"]["n_signals"], "n_skipped_decisions": m["n_skipped_decisions"],
                "t052_check": extra.get("t052_check"), "secs": round(time.time() - t0, 1)}
    except Exception as e:  # noqa: BLE001  一次失败不拖垮整批，如实记下
        return {"key": c.key, "ok": False, "error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()[-1500:],
                "secs": round(time.time() - t0, 1)}


CODE_PATHS = ("quantmind/v2/arena", "scripts/v2/run_arena.py", "quantmind/line_a/sim_account.py", "quantmind/line_a/ledger.py",
              "docs/work/evidence/T-052/sim_data.py", "docs/work/evidence/T-039/build_fnd_pit.py")   # 一次运行用到的全部代码


def _commit() -> str:
    """用到的代码最后一次提交的哈希（不是 HEAD：之后只提交文档 / 进度文件，不会让两个分片记出不同的代码提交号）。"""
    r = subprocess.run(["git", "log", "-1", "--format=%h", "--", *CODE_PATHS], cwd=REPO, capture_output=True, text=True)
    dirty = subprocess.run(["git", "status", "--porcelain", "--", *CODE_PATHS],
                           cwd=REPO, capture_output=True, text=True).stdout.strip()
    return r.stdout.strip() + ("-dirty" if dirty else "")


def prereg_commit() -> str | None:
    """预登记卡最后一次提交的哈希；卡不存在、没提交或有未提交的改动 → None。"""
    if not (REPO / PREREG).exists():
        return None
    log = subprocess.run(["git", "log", "-1", "--format=%H", "--", PREREG], cwd=REPO, capture_output=True, text=True)
    dirty = subprocess.run(["git", "status", "--porcelain", "--", PREREG], cwd=REPO, capture_output=True, text=True)
    h = log.stdout.strip()
    return h if h and not dirty.stdout.strip() else None


def _setup(set_: str, batch: str, start=None, end=None) -> None:
    t0 = time.time()
    data = load(start, end, sources=SOURCES, features=True)
    G.update(data=data, labels=market_phases(data.index), set=set_, batch=batch, commit=_commit())
    win = {}
    for w in ("L", "LE"):
        try:
            win[w] = str(window_start(w, data).date())
        except ValueError as e:
            win[w] = f"unavailable: {e}"
    G["info"] = data.info | {"window_starts": win}
    print(f"loaded in {time.time() - t0:.0f}s; market {data.cal[0].date()}..{data.cal[-1].date()}, "
          f"{len(data.cols)} tickers; windows {json.dumps(win)}", flush=True)
    print("load stages [secs, peak RSS GB]:", json.dumps(data.info.get("load_secs"), ensure_ascii=False), flush=True)


def _rss_gb() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024 / 1024


def smoke() -> int:
    batch = store.new_batch()
    s, e = t052_windows()["W3"]
    _setup("smoke", batch, s, e)
    rows = []
    for c in smoke_configs():
        r = _one(c.to_json())
        rows.append(r)
        print(json.dumps({k: v for k, v in r.items() if k != "trace"}, ensure_ascii=False), flush=True)
    def t052_bad(r):
        t = r.get("t052_check")
        return t is not None and not (t["same_dates"] and t["max_abs_diff"] < 0.01)
    bad = [r for r in rows if not r["ok"] or not r.get("checks_passed") or t052_bad(r)]
    n_ref = sum(r.get("t052_check") is not None for r in rows)
    rep = {"batch": batch, "n_runs": len(rows), "n_failed": len(bad), "n_t052_reference_checks": n_ref,
           "secs_per_run": [r["secs"] for r in rows], "max_rss_gb": round(_rss_gb(), 2), "code_commit": G["commit"],
           "runs": rows}
    (store.OUT / "smoke" / batch).mkdir(parents=True, exist_ok=True)
    (store.OUT / "smoke" / batch / "smoke_report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1, default=str),
                                                                   encoding="utf-8")
    print(f"SMOKE {batch}: {len(rows)} runs, {len(bad)} failed, {n_ref} T-052 reference checks, "
          f"max RSS {rep['max_rss_gb']} GB", flush=True)
    return 1 if bad else 0


def timing() -> int:
    """L / LE 窗口上 3 个组合各跑一次：只看耗时、内存、会计核对。不算指标、不存、不打印任何收益数字。"""
    _setup("smoke", store.new_batch())
    cs = [ArenaConfig("LE", "ENS", "X1", 10_000_000, 100, 4, 0, "all"),
          ArenaConfig("L", "DEF", "X0", 1_000_000, 30, 4, 0, "all"),
          ArenaConfig("L", "AGG", "X7", 100_000, 10, 4, 0, "main+chinext")]
    out = []
    for c in cs:
        o = run_config(c, G["data"])
        out.append({"key": c.key, "days": int(len(o["result"]["nav"])), "secs_sim": o["secs_sim"],
                    "secs_audit": o["secs_audit"], "checks_passed": o["checks"]["passed"]})
        del o
        print(json.dumps(out[-1]), flush=True)
    n = summary()["n_configs"]
    per = sum(x["secs_sim"] + x["secs_audit"] for x in out) / len(out)
    print(json.dumps({"timing_mean_secs": round(per, 1), "max_rss_gb": round(_rss_gb(), 2), "matrix_configs": n,
                      "est_cpu_hours": round(per * n / 3600, 1)}), flush=True)
    return 0 if all(x["checks_passed"] for x in out) else 1


def shard_rows(blocks: set[str], shard: tuple[int, int]) -> list[dict]:
    """登记顺序里属于这个分片的组合（分片只按登记顺序切，与已完成多少无关，续跑时不变）。"""
    k, n = shard
    return [r for i, r in enumerate(r for r in registered() if set(r["blocks"]) & blocks) if i % n == k - 1]


def matrix(workers: int, blocks: set[str], resume: str | None, shard: tuple[int, int] = (1, 1)) -> int:
    h = prereg_commit()
    if h is None:
        print(f"refuse: {PREREG} must be committed (and clean) before any matrix run", flush=True)
        return 2
    code = _commit()
    if code.endswith("-dirty"):                            # run_info.json 必须记一个干净的提交号（Judge P3.1 S7）
        print(f"refuse: uncommitted changes in {', '.join(CODE_PATHS)} ({code})", flush=True)
        return 2
    batch = resume or store.new_batch()
    k, n = shard
    rows = shard_rows(blocks, shard)
    done = {p.parent.name for p in (store.OUT / "matrix" / batch).glob("*/summary.json")}
    todo = [r for r in rows if r["key"] not in done]
    print(f"matrix batch {batch} shard {k}/{n}: {len(rows)} configs in blocks {sorted(blocks)}, "
          f"{len(rows) - len(todo)} done, {len(todo)} to run; prereg {h[:10]}", flush=True)
    if not todo:
        return 0
    _setup("matrix", batch)
    G["info"]["prereg_commit"] = h
    bd = store.OUT / "matrix" / batch
    bd.mkdir(parents=True, exist_ok=True)
    info = bd / "run_info.json"
    if not info.exists():
        info.write_text(json.dumps({"batch": batch, "prereg_commit": h, "code_commit": G["commit"], "data_info": G["info"],
                                    "started": time.strftime("%Y-%m-%dT%H:%M:%S"), "n_registered": len(rows)},
                                   ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    t0 = time.time()
    log = bd / f"progress_s{k}of{n}_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"

    def report(i, r, fh):
        fh.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")
        fh.flush()
        if i % 20 == 0 or not r["ok"]:
            print(i + 1, len(todo), r["key"], r["ok"], r.get("error"), r["secs"], f"{time.time() - t0:.0f}s", flush=True)
    with log.open("w", encoding="utf-8") as fh:
        if workers <= 1:                                   # 单进程：不 fork，内存就是加载后的那一份
            for i, row in enumerate(todo):
                report(i, _one(row), fh)
        else:
            with get_context("fork").Pool(workers) as pool:
                for i, r in enumerate(pool.imap_unordered(_one, todo, chunksize=1)):
                    report(i, r, fh)
    have = {p.parent.name for p in bd.glob("*/summary.json")}
    missing = [r["key"] for r in rows if r["key"] not in have]
    runs = store.list_runs("matrix", batch)                 # 整个批次（各分片）已有运行的索引；每个分片每次结束各写一份新文件
    pd.DataFrame([{"key": x["key"], "checks_passed": x["checks_passed"]} for x in runs]).to_parquet(
        bd / f"index_s{k}of{n}_{time.strftime('%Y%m%dT%H%M%S')}.parquet")       # 带分片与时间：不覆盖（Judge P3.1 S4）
    print(f"DONE shard {k}/{n}: {len(rows) - len(missing)} of {len(rows)} runs present ({len(missing)} missing / failed); "
          f"batch {batch} has {len(runs)} runs; {time.time() - t0:.0f}s", flush=True)
    return 0 if not missing else 1


def robust(batch: str) -> int:
    """K 块 32 次运行在 5 种执行情形下另跑（V2-G2 登记后改动 5.8），写 robust/<批次>/<情形>__<key>/；已有的 key 跳过。"""
    from quantmind.v2.arena.kblock import ROBUST
    h, code = prereg_commit(), _commit()
    if h is None or code.endswith("-dirty"):
        print(f"refuse: prereg committed={h is not None}, code={code}", flush=True)
        return 2
    rows = [r for r in registered() if r["blocks"] == ["K"]]
    done = {p.parent.name for p in (store.OUT / "robust" / batch).glob("*/summary.json")}
    todo = [(s, r) for s in ROBUST for r in rows if f"{s}__{r['key']}" not in done]
    print(f"robust batch {batch}: {len(ROBUST)} scenarios x {len(rows)} K configs, {len(todo)} to run; code {code}", flush=True)
    if not todo:
        return 0
    _setup("robust", batch)
    # 代码核对：稳健性运行用的代码晚于矩阵；先用缺省设定重跑两个 K 块的 X1 组合，净值必须与矩阵里的逐日相同
    chk = {}
    for row in [r for r in rows if r["exit"] == "X1" and r["phase"] == 0][:: max(1, len(TIERS) - 1)]:
        c = config_of(row)
        e = run_config(c, G["data"], check=False)["result"]["nav"]["equity"]
        m = pd.read_parquet(store.OUT / "matrix" / batch / c.key / "nav.parquet")["equity"]
        m.index = pd.to_datetime(m.index)
        same = list(e.index) == list(m.index)
        chk[c.key] = {"same_dates": same, "max_abs_diff": float((e - m).abs().max()) if same else None}
    d = store.OUT / "robust" / batch
    d.mkdir(parents=True, exist_ok=True)
    (d / f"code_check_{time.strftime('%Y%m%dT%H%M%S')}.json").write_text(
        json.dumps({"code_commit": code, "checks": chk}, indent=1), encoding="utf-8")
    print("code check vs matrix:", json.dumps(chk), flush=True)
    if not all(v["same_dates"] and v["max_abs_diff"] < 0.01 for v in chk.values()):
        print("refuse: default-option rerun does not reproduce the matrix runs", flush=True)
        return 2
    t0, bad = time.time(), 0
    for i, (s, row) in enumerate(todo):
        c = config_of(row)
        try:
            out = run_config(c, G["data"], exec_opts=ROBUST[s].get("exec_opts"), sim_overrides=ROBUST[s].get("sim_overrides"))
            m = run_metrics(out, G["data"].index, G["labels"])
            out["config"] = c.to_json() | {"key": f"{s}__{c.key}", "registered_key": c.key, "scenario": s,
                                           "scenario_spec": {k: v for k, v in ROBUST[s].items() if k != "label"}}
            store.save("robust", batch, out, m, {"data_info": G["info"], "code_commit": G["commit"], "prereg_commit": h})
            ok = out["checks"]["passed"]
        except Exception as e:  # noqa: BLE001
            ok = False
            print("ERROR", s, c.key, f"{type(e).__name__}: {e}", flush=True)
        bad += not ok
        if i % 10 == 0 or not ok:
            print(i + 1, len(todo), s, c.key, ok, f"{time.time() - t0:.0f}s", flush=True)
    print(f"DONE robust: {len(todo) - bad} ok, {bad} failed / not passing checks, {time.time() - t0:.0f}s", flush=True)
    return 0 if not bad else 1


def analyze(batch: str) -> int:
    """按预登记出报告（确认性按登记后改动 5）。只打印 K 块各档的结论、θ、单侧 p、Holm 阈值和报告路径。"""
    from quantmind.v2.arena.report import build_report
    d = build_report(batch)
    for r in json.loads((d / "confirmatory.json").read_text(encoding="utf-8"))["tiers"]:
        m = r.get("main") or {}
        print(r["id"], r["tier"], r["status"], "|", r["conclusion"], "| theta", m.get("theta"), "p", m.get("p_one_sided"),
              "holm_threshold", (r.get("holm") or {}).get("threshold"), flush=True)
    print(f"report: {d}", flush=True)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--list", action="store_true")
    g.add_argument("--smoke", action="store_true")
    g.add_argument("--timing", action="store_true")
    g.add_argument("--matrix", action="store_true")
    g.add_argument("--analyze", metavar="BATCH", default=None, help="G3：确认性比较 + 描述性报告 + 近 20 日排行榜，写 <批次>/report_<时间>/")
    g.add_argument("--robust", metavar="BATCH", default=None, help="G3：K 块 32 次运行的 5 种执行稳健性情形（改动 5.8）")
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--shard", default="1/1", help="k/n：只跑登记顺序里第 i 个满足 i %% n == k − 1 的组合")
    ap.add_argument("--blocks", default="A,B,C,K")
    ap.add_argument("--resume", default=None, help="批次号（YYYYMMDDTHHMMSS）：不存在就新建；已有的 key 跳过")
    a = ap.parse_args()
    os.environ.setdefault("CUDA_VISIBLE_DEVICES", "")
    if a.list:
        s = summary()
        print(json.dumps({k: s[k] for k in ("n_configs", "blocks", "windows", "phases_by_step")}, ensure_ascii=False, indent=1))
        print(json.dumps(s["confirmatory"], ensure_ascii=False, indent=1))
        return 0
    if a.smoke:
        return smoke()
    if a.timing:
        return timing()
    if a.analyze is not None:
        if not store.BATCH_RE.match(a.analyze):
            ap.error("bad batch id")
        return analyze(a.analyze)
    if a.robust is not None:
        if not store.BATCH_RE.match(a.robust):
            ap.error("bad batch id")
        return robust(a.robust)
    if a.resume is not None and not store.BATCH_RE.match(a.resume):
        ap.error("bad --resume batch id")
    try:
        k, n = (int(x) for x in a.shard.split("/"))
    except ValueError:
        ap.error("--shard must be k/n")
    if not 1 <= k <= n:
        ap.error("--shard needs 1 <= k <= n")
    return matrix(a.workers, set(a.blocks.split(",")), a.resume, (k, n))


if __name__ == "__main__":
    sys.exit(main())
