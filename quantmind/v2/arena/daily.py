"""quantmind.v2.arena.daily — 竞技场每日增量（软步骤）：让"近 20 日排行榜"每天更新到 D.

做什么：
1. 前置：V2 每日增量（scripts/v2/daily_v2.sh）在 D 成功——data/line_a_v2/v2/daily/<D>/ 下最新一份 manifest_*.json 的 rc = 0。
   没有或不为 0：退出（rc 3），什么也不写。
2. 输入：D 当天的价格面板 data/raw/alpha_prices_panel_v6_<D>.parquet、前瞻根目录 ~/qm_fwd_root/<D>/main（只读，取 Amihud
   滑点分位）、延长到 D 的决策网格（lake/trade_cal_sse 要覆盖 D）与每日 F3 打分；其余同 G3（data.load）。
3. 引擎不支持从上一日状态续跑，所以把排行榜涉及的组合（A 块：4 档 × 40 个"风格 × 退出" × 4 个相位 = 640 次）
   从窗口 L 的起点重跑到 D，再与已有区间逐日比对：
   - 参照 = 最近一个更早的日增量输出（daily/<D'>/navs.parquet，D' < D 且那天的清单 rc = 0）；没有就用 G3 矩阵批次的 nav；
   - 参照的日期必须是新序列的前缀，总资产逐日最大差 < 0.01 元，否则报错：新结果另存为 navs.conflict-<时间>.parquet，参照不动。
4. 输出（只追加，不覆盖 G3 存档）：data/line_a_v2/v2/arena/daily/<D>/
   - navs.parquet（640 次运行的逐日总资产 / 现金）、leaderboard.json（同 G3 的口径：每档主 N、A 块 40 个组合、4 相位近 20 日平均）、
   - manifest_<时间>.json（前置、输入 sha256、代码提交、每步 rc 与耗时、比对结果）。
   - 同一个 D 再跑：重新计算后与已有文件逐位比较，相同记 identical 跳过；不同另存 .conflict-<时间>，该步失败。
5. 软步骤：每步单独 try，失败只写进清单、整体非 0 退出；不读写生产目录（qm-t035），不碰 K 块的确认性结论（不重算、不改）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
import traceback
from pathlib import Path

import numpy as np
import pandas as pd

from quantmind.v2.arena import store
from quantmind.v2.arena.data import FWD_ROOT, LAKE, ROOT, SOURCES, load
from quantmind.v2.arena.engine import run_config
from quantmind.v2.arena.matrix import ArenaConfig, config_of, registered
from quantmind.v2.arena.report import leaderboard_from

MATRIX_BATCH = "20261025T222720"                       # G3 的矩阵批次（参照的起点，只读）
DAILY_V2 = ROOT / "data/line_a_v2/v2/daily"            # V2 每日增量的当日清单（前置）
TOL = 0.01
REPO = Path(__file__).resolve().parents[3]


def out_root() -> Path:
    return store.OUT / "daily"


def leaderboard_configs() -> list[ArenaConfig]:
    """排行榜涉及的组合：A 块（窗口 L、每 4 期、各档主 N），4 档 × 5 风格 × 8 退出 × 4 相位 = 640。"""
    return [config_of(r) for r in registered() if r["blocks"] == ["A"]]


def precondition(d: pd.Timestamp, daily_root: Path | None = None) -> dict:
    root = (daily_root or DAILY_V2) / str(d.date())
    ms = sorted(root.glob("manifest_*.json")) if root.exists() else []
    if not ms:
        return {"ok": False, "reason": f"no daily_v2 manifest for {d.date()}", "manifest": None}
    m = json.loads(ms[-1].read_text(encoding="utf-8"))
    ok = m.get("rc") == 0
    return {"ok": ok, "manifest": str(ms[-1]), "daily_v2_rc": m.get("rc"), "daily_v2_git_head": m.get("git_head"),
            "reason": None if ok else f"daily_v2 rc = {m.get('rc')}"}


def _sha(p: Path) -> dict:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for blk in iter(lambda: f.read(1 << 20), b""):
            h.update(blk)
    st = p.stat()
    return {"path": str(p), "sha256": h.hexdigest(), "size": st.st_size, "mtime": st.st_mtime}


def default_loader(d: pd.Timestamp):
    """D 当天的输入；缺任何一项就报错（由 run_day 记进清单）。返回 (ArenaData, 输入信息)。"""
    tag = d.strftime("%Y%m%d")
    panel = ROOT / f"data/raw/alpha_prices_panel_v6_{tag}.parquet"
    fwd = FWD_ROOT / tag / "main"
    month = fwd / f"data/gpu_v1/panel/base/{d.strftime('%Y-%m')}.parquet"
    for p in (panel, month):
        if not p.exists():
            raise FileNotFoundError(f"input missing: {p}")
    lake = [LAKE / f for f in ("trade_cal_sse.parquet", "daily_basic.parquet", "index_daily.parquet", "index_daily_extra.parquet")]
    lake += sorted((LAKE / "events").glob("dividend_2*.parquet"))[-1:] + [ROOT / "data/lake_pit/manifest.json"]
    inputs = {"price_panel": _sha(panel), "amihud_month": _sha(month), "lake": [_sha(p) for p in lake if p.exists()],
              "fwd_root": str(fwd)}
    data = load(None, d, sources=SOURCES, features=True, prices_path=panel, fwd_root=fwd, grid_end=d)
    inputs["score_sources"] = {k: data.info.get(k) for k in SOURCES}
    return data, inputs


def _ref_navs(d: pd.Timestamp, keys: list[str], root: Path, matrix_dir: Path) -> tuple[dict, str]:
    """参照：最近一个更早的、清单 rc = 0 的日增量输出；没有就用 G3 矩阵批次。"""
    for p in sorted((q for q in root.glob("20*-*-*") if q.is_dir() and pd.Timestamp(q.name) < d), reverse=True):
        ms = sorted(p.glob("manifest_*.json"))
        if (p / "navs.parquet").exists() and ms and json.loads(ms[-1].read_text(encoding="utf-8")).get("rc") == 0:
            f = pd.read_parquet(p / "navs.parquet")
            return {k: g.set_index("date")["equity"] for k, g in f.groupby("key") if k in keys}, f"daily/{p.name}"
    out = {}
    for k in keys:
        f = matrix_dir / k / "nav.parquet"
        if f.exists():
            s = pd.read_parquet(f)["equity"]
            s.index = pd.to_datetime(s.index)
            out[k] = s
    return out, f"matrix/{matrix_dir.name}"


def compare(new: dict, ref: dict, tol: float = TOL) -> dict:
    """参照日期必须是新序列的前缀；总资产逐日最大差 < tol。"""
    bad, worst = [], 0.0
    for k, r in ref.items():
        n = new.get(k)
        if n is None or len(n) < len(r) or not (n.index[: len(r)] == r.index).all():
            bad.append({"key": k, "why": "dates are not a prefix"})
            continue
        diff = float(np.abs(n.iloc[: len(r)].to_numpy() - r.to_numpy()).max()) if len(r) else 0.0
        worst = max(worst, diff)
        if diff >= tol:
            bad.append({"key": k, "why": f"max abs diff {diff}"})
    missing = sorted(set(new) - set(ref))
    return {"ok": not bad, "n_compared": len(ref), "max_abs_diff": worst, "mismatches": bad[:20], "n_mismatches": len(bad),
            "keys_without_reference": missing[:20], "n_without_reference": len(missing)}


def _git() -> str:
    r = subprocess.run(["git", "log", "-1", "--format=%h", "--", "quantmind/v2/arena", "quantmind/v2/pit_fundamentals.py",
                        "quantmind/line_a/sim_account.py", "quantmind/line_a/ledger.py"], cwd=REPO, capture_output=True, text=True)
    dirty = subprocess.run(["git", "status", "--porcelain", "--", "quantmind/v2/arena"], cwd=REPO, capture_output=True, text=True)
    return r.stdout.strip() + ("-dirty" if dirty.stdout.strip() else "")


def _unique(p: Path) -> Path:
    """同名文件已存在（同一秒内再跑）→ 加 _2、_3…，从不覆盖。用 "_" 是为了按文件名排序时排在原名之后（"最新一份" = 最后一个）。"""
    q, j = p, 1
    while q.exists():
        j += 1
        q = p.with_name(f"{p.stem}_{j}{p.suffix}")
    return q


def _write_or_check(path: Path, df: pd.DataFrame | None = None, obj: dict | None = None, stamp: str = "") -> str:
    """不存在 → 写；存在且相同 → identical；不同 → 另存 .conflict-<时间>，返回 conflict。"""
    if df is not None:
        if path.exists():
            old = pd.read_parquet(path)
            same = old.shape == df.shape and old.reset_index(drop=True).equals(df.reset_index(drop=True))
            if same:
                return "identical"
            df.to_parquet(_unique(path.with_name(f"{path.stem}.conflict-{stamp}.parquet")))
            return "conflict"
        df.to_parquet(path)
        return "written"
    txt = json.dumps(obj, ensure_ascii=False, indent=1, default=str)
    if path.exists():
        if json.loads(path.read_text(encoding="utf-8")) == json.loads(txt):
            return "identical"
        _unique(path.with_name(f"{path.stem}.conflict-{stamp}.json")).write_text(txt, encoding="utf-8")
        return "conflict"
    path.write_text(txt, encoding="utf-8")
    return "written"


def run_day(d, *, loader=default_loader, configs: list[ArenaConfig] | None = None, root: Path | None = None,
            daily_root: Path | None = None, matrix_dir: Path | None = None, tol: float = TOL, log=print) -> int:
    d = pd.Timestamp(d).normalize()
    pre = precondition(d, daily_root)
    if not pre["ok"]:
        log(f"precondition not met for {d.date()}: {pre['reason']}; nothing written")
        return 3
    root = root or out_root()
    matrix_dir = matrix_dir or store._dir("matrix", MATRIX_BATCH)
    configs = configs if configs is not None else leaderboard_configs()
    stamp = time.strftime("%Y%m%dT%H%M%S")
    od = root / str(d.date())
    od.mkdir(parents=True, exist_ok=True)
    man = {"as_of": str(d.date()), "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "code_commit": _git(),
           "precondition": pre, "matrix_batch": matrix_dir.name, "n_configs": len(configs), "steps": {},
           "note": "软步骤；只更新近 20 日排行榜（描述性、只作展示），不重算、不改 K 块的确认性结论"}
    S = man["steps"]

    def step(name, fn):
        t0 = time.time()
        try:
            out = fn()
            S[name] = {"rc": 0, "seconds": round(time.time() - t0, 1)} | (out or {})
            return True
        except Exception as e:  # noqa: BLE001  软步骤：失败只记录
            S[name] = {"rc": 1, "seconds": round(time.time() - t0, 1), "error": f"{type(e).__name__}: {e}",
                       "traceback": traceback.format_exc()[-2000:]}
            return False

    st: dict = {}

    def s_load():
        st["data"], inputs = loader(d)
        end = st["data"].cal[-1]
        if pd.Timestamp(end) != d:
            raise ValueError(f"price data ends {pd.Timestamp(end).date()}, not {d.date()}")
        return {"inputs": inputs, "market_first": str(st["data"].cal[0].date())}

    def s_runs():
        navs, cash, rows, failed = {}, {}, [], []
        for c in configs:
            try:
                o = run_config(c, st["data"])
                nav = o["result"]["nav"]
                navs[c.key], cash[c.key] = nav["equity"].astype(float), nav["cash"].astype(float)
                rows.append(c.to_json() | {"block": "A", "checks_passed": bool(o["checks"]["passed"])})
            except Exception as e:  # noqa: BLE001
                failed.append({"key": c.key, "error": f"{type(e).__name__}: {e}"})
        st.update(navs=navs, cash=cash, rows=rows)
        if failed:
            raise RuntimeError(f"{len(failed)} runs failed: {failed[:5]}")
        return {"n_runs": len(navs), "n_accounting_failed": sum(not r["checks_passed"] for r in rows)}

    def s_overlap():
        ref, src = _ref_navs(d, list(st["navs"]), root, matrix_dir)
        res = compare(st["navs"], ref, tol) | {"reference": src}
        st["overlap"] = res
        if not res["ok"]:
            raise ValueError(f"overlap mismatch vs {src}: {res['n_mismatches']} keys, max abs diff {res['max_abs_diff']}")
        return res

    def s_write():
        long = pd.concat([pd.DataFrame({"key": k, "date": s.index, "equity": s.to_numpy(), "cash": st["cash"][k].to_numpy()})
                          for k, s in sorted(st["navs"].items())], ignore_index=True)
        runs = pd.DataFrame(st["rows"]).set_index("key")
        lb = leaderboard_from(runs, st["navs"].get) | {"as_of": str(d.date()), "source": "arena daily increment",
                                                        "k_block": "确认性结论见 G3 报告，不在每日增量里重算"}
        ok_overlap = st.get("overlap", {}).get("ok", False)
        if not ok_overlap:                                   # 与参照不一致：新结果只存冲突副本，参照不动
            long.to_parquet(_unique(od / f"navs.conflict-{stamp}.parquet"))
            _unique(od / f"leaderboard.conflict-{stamp}.json").write_text(json.dumps(lb, ensure_ascii=False, indent=1, default=str),
                                                                     encoding="utf-8")
            raise ValueError("overlap check failed: wrote conflict copies only")
        a = _write_or_check(od / "navs.parquet", df=long, stamp=stamp)
        b = _write_or_check(od / "leaderboard.json", obj=lb, stamp=stamp)
        if "conflict" in (a, b):
            raise ValueError(f"existing outputs for {d.date()} differ (navs {a}, leaderboard {b}); conflict copies kept")
        return {"navs": a, "leaderboard": b}

    if step("load", s_load) and step("runs", s_runs):
        step("overlap", s_overlap)
        step("write", s_write)
    rc = 0 if S and all(v["rc"] == 0 for v in S.values()) and set(S) == {"load", "runs", "overlap", "write"} else 1
    man |= {"rc": rc, "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    _unique(od / f"manifest_{stamp}.json").write_text(json.dumps(man, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    log(f"arena daily {d.date()}: rc {rc}; steps " + json.dumps({k: v["rc"] for k, v in S.items()}))
    return rc


def latest_daily_v2_ok(daily_root: Path | None = None) -> pd.Timestamp | None:
    root = daily_root or DAILY_V2
    for p in sorted((q for q in root.glob("20*-*-*") if q.is_dir()), reverse=True):
        if precondition(pd.Timestamp(p.name), root)["ok"]:
            return pd.Timestamp(p.name)
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="arena daily increment (soft step)")
    ap.add_argument("--as-of", default=None, help="YYYY-MM-DD；缺省 = daily_v2 最近一次 rc 0 的日期")
    a = ap.parse_args(argv)
    d = pd.Timestamp(a.as_of) if a.as_of else latest_daily_v2_ok()
    if d is None:
        print("no successful daily_v2 run found; nothing to do")
        return 3
    return run_day(d)


if __name__ == "__main__":
    sys.exit(main())
