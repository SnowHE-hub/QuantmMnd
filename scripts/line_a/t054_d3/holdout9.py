"""scripts/line_a/t054_d3/holdout9.py — T-054 D3：构造留出集 9（只写键清单与重叠核查，不调用任何模型，不读任何结果）.

规则（T-054.md “D3 预登记”，先于本脚本的任何运行提交）：
- 种子 20261204（没有被任何评测集或蒸馏数据用过：已用 20261021–20261107、20261115–20261144、20261116、
  20261030–20261090、20261031、20261033）；
- 12 个时点 × 每个时点 10 个案例（主板 6 / 创业板 2 / 科创板 2，与 evalset.sample_cases 的配比相同）= 120 个；
  - 早段 8 个：2023-01-03 ～ 2026-09-28 的交易日；晚段 4 个：2026-10-09 ～ 2026-11-20 的交易日
    （晚于全部蒸馏时点、全部已有评测集时点和留出集 8；上界取 11-20，是因为数据湖的三张报表最近一次更新在 11-25）；
  - 每个时点离任何已有评测集时点（开发集、留出集 1–8、蒸馏开发集）和任何蒸馏数据时点 ≥ 7 天，彼此也 ≥ 7 天；
- 每个时点抽样前，先从股票池里去掉“在训练数据（train.jsonl + dev.jsonl）里出现过、且时点相差 ≤ 120 天”的股票；
  其余与 evalset.sample_cases 相同（上市满 3 年、未退市、三个板块，rng = default_rng(seed + 时点序号)）；
- 产物只有键：cases.json（as_of、ticker、board、case_id）和 plan.json（规则、时点、重叠核查）。

读了什么：数据湖的交易日历与股票名单；训练数据的 case_id / as_of / ticker 三个键；
已有评测集目录里的 cases.json（键清单；没有 cases.json 的目录只从 results.jsonl 取 case_id / as_of / ticker 三个键）；
留出集 8 的 holdout8/cases.json（键清单）。不读任何输出、打分、摘要、账本、日志。

用法：PYTHONPATH=. python scripts/line_a/t054_d3/holdout9.py [--out <目录>] [--repo-copy <目录>]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

DATA = Path("/home/lenovo/projects/quantmind/data")
LAKE = DATA / "lake"
EVAL = DATA / "line_a_v2/eval"
H8 = DATA / "line_a_v2/v2/u16_t054/holdout8/cases.json"
TRAIN = DATA / "line_a_v2/p4/t054_d2"
OUT = EVAL / "t054_holdout9"

SET_NAME, SEED, PER_DATE = "holdout9", 20261204, 10
EARLY = ("20230103", "20260928", 8)
LATE = ("20261009", "20261120", 4)
MIN_GAP_DAYS, NEAR_DAYS = 7, 120
SHARE = {"MAIN": 0.6, "CHINEXT": 0.25, "STAR": 0.15}
# 已有评测集的时点（与 qmv2 scripts/v2/t054_ext.py 的 KNOWN_SET_DATES 相同；另加扫描 eval/ 目录和留出集 8，取并集）
KNOWN_SET_DATES = [
    "2023-05-10", "2023-09-10", "2023-11-10", "2024-04-10",                 # A1 v1 开发集
    "2024-05-10", "2024-09-10", "2024-11-11", "2025-05-12",                 # 留出集 1
    "2025-09-10", "2025-11-10", "2026-05-11", "2026-09-10",                 # 留出集 2
    "2023-03-10", "2025-01-10", "2025-04-10", "2026-03-10",                 # 留出集 3
    "2023-07-10", "2024-07-10", "2025-03-10", "2026-01-12",                 # 留出集 4
    "2022-09-09", "2023-12-11", "2025-06-10",                               # T-054 蒸馏开发集
    "2023-10-18", "2024-12-16", "2025-07-15", "2026-09-21",                 # 留出集 5
    "2023-11-16", "2024-10-17", "2025-08-14", "2026-08-18",                 # 留出集 6
    "2024-02-22", "2024-06-19", "2025-11-19", "2026-05-21"]                 # 留出集 7


def ymd(x) -> str:
    import pandas as pd
    return pd.Timestamp(str(x)).strftime("%Y%m%d")


def _d(s: str) -> datetime:
    return datetime.strptime(s, "%Y%m%d")


def _keys(rec: dict) -> tuple[str, str, str]:
    return rec["case_id"], rec["ticker"], ymd(rec["as_of"])


def prior_keys() -> dict[str, set[tuple[str, str, str]]]:
    """已有评测集的键 {集合名: {(case_id, ticker, as_of)}}。只取三个键。"""
    out: dict[str, set] = {}
    for d in sorted(EVAL.iterdir()) if EVAL.exists() else []:
        if not d.is_dir() or d.name == OUT.name or d.name.endswith("_holdout9"):
            continue
        ks: set = set()
        if (d / "cases.json").exists():
            ks = {_keys(c) for c in json.loads((d / "cases.json").read_text(encoding="utf-8"))
                  if isinstance(c, dict) and c.get("case_id") and c.get("ticker") and c.get("as_of")}
        elif (d / "results.jsonl").exists():
            for x in (d / "results.jsonl").read_text(encoding="utf-8").splitlines():
                if x.strip():
                    j = json.loads(x)
                    if j.get("case_id") and j.get("ticker") and j.get("as_of"):
                        ks.add(_keys({k: j[k] for k in ("case_id", "ticker", "as_of")}))
        if ks:
            out[d.name] = ks
    out["holdout8"] = {_keys(c) for c in json.loads(H8.read_text(encoding="utf-8"))}
    return out


def train_keys() -> list[tuple[str, str, str]]:
    ks = []
    for n in ("train.jsonl", "dev.jsonl"):
        for x in (TRAIN / n).read_text(encoding="utf-8").splitlines():
            if x.strip():
                j = json.loads(x)
                ks.append(_keys({k: j[k] for k in ("case_id", "ticker", "as_of")}))
    return ks


def choose_dates(days: list[str], ref: set[str], lo: str, hi: str, n: int, seed: int, picked0: list[str]) -> list[str]:
    """[lo, hi] 的交易日里按种子抽 n 个：离 ref 里任何时点 ≥ MIN_GAP_DAYS 天，离已抽到的也 ≥ MIN_GAP_DAYS 天。"""
    import numpy as np
    refd = [_d(r) for r in sorted(ref)]
    cand = [d for d in sorted(days) if lo <= d <= hi and all(abs((_d(d) - r).days) >= MIN_GAP_DAYS for r in refd)]
    picked: list[str] = []
    for i in np.random.default_rng(seed).permutation(len(cand)):
        if all(abs((_d(cand[i]) - _d(p)).days) >= MIN_GAP_DAYS for p in picked + picked0):
            picked.append(cand[i])
        if len(picked) == n:
            return sorted(picked)
    raise RuntimeError(f"可选交易日不够：[{lo}, {hi}] 要 {n} 个，只有 {len(picked)} 个（候选 {len(cand)}）")


def sample_cases_excl(as_ofs: list[str], near: dict[str, list[datetime]]):
    """evalset.sample_cases 的抽样，外加：每个时点先去掉 120 天内在训练数据里出现过的股票。返回 (cases, 每个时点去掉的股票数)。"""
    import numpy as np
    import pandas as pd

    from quantmind.line_a.harness.evalset import _ymd, board_of
    sbf = sorted(LAKE.glob("stock_basic_full_merged_2*.parquet"))[-1]
    sb = pd.read_parquet(sbf, columns=["ts_code", "list_date", "delist_date"])
    rows, dropped = [], {}
    for k, d in enumerate(as_ofs):
        lim = _ymd(pd.Timestamp(d) - pd.Timedelta(days=3 * 365))
        live = sb[(sb["list_date"].astype(str) <= lim) & (sb["delist_date"].isna() | (sb["delist_date"].astype(str) > _ymd(d)))]
        live = live.assign(board=live["ts_code"].map(board_of))
        live = live[live["board"].isin(list(SHARE))]
        t = _d(_ymd(d))
        bad = {tk for tk, ds in near.items() if any(abs((t - x).days) <= NEAR_DAYS for x in ds)}
        dropped[_ymd(d)] = int(live["ts_code"].isin(bad).sum())
        live = live[~live["ts_code"].isin(bad)]
        rng = np.random.default_rng(SEED + k)
        for b, g in live.groupby("board"):
            n = max(1, round(PER_DATE * SHARE[b]))
            for tk in rng.choice(g["ts_code"].to_numpy(), size=min(n, len(g)), replace=False):
                rows.append({"as_of": _ymd(d), "ticker": tk, "board": b})
    out = pd.DataFrame(rows)
    out["case_id"] = [hashlib.sha256(f"{r.as_of}:{r.ticker}".encode()).hexdigest()[:10] for r in out.itertuples()]
    return out, dropped, sbf.name


def build(out: Path, repo_copy: Path | None) -> dict:
    import pandas as pd
    cal = pd.read_parquet(LAKE / "trade_cal_sse.parquet")
    days = sorted({ymd(x) for x in (cal[cal["is_open"].astype(int) == 1] if "is_open" in cal.columns else cal)["cal_date"]})
    prior, tr = prior_keys(), train_keys()
    set_dates = {ymd(d) for d in KNOWN_SET_DATES} | {k[2] for ks in prior.values() for k in ks}
    distill_dates = {k[2] for k in tr}
    ref = set_dates | distill_dates
    early = choose_dates(days, ref, *EARLY[:2], EARLY[2], SEED, [])
    late = choose_dates(days, ref, *LATE[:2], LATE[2], SEED + 100, early)
    dates = sorted(early + late)
    as_ofs = [f"{d[:4]}-{d[4:6]}-{d[6:]}" for d in dates]
    near: dict[str, list[datetime]] = {}
    for _, tk, a in tr:
        near.setdefault(tk, []).append(_d(a))
    cases, dropped, sb_name = sample_cases_excl(as_ofs, near)
    ids = set(cases["case_id"])
    pairs = {(r.ticker, r.as_of) for r in cases.itertuples()}
    assert len(ids) == len(cases) == len(dates) * PER_DATE, (len(ids), len(cases))

    def near_count(keys) -> int:
        by: dict[str, list[datetime]] = {}
        for _, tk, a in keys:
            by.setdefault(tk, []).append(_d(a))
        return sum(any(abs((_d(r.as_of) - x).days) <= NEAR_DAYS for x in by.get(r.ticker, [])) for r in cases.itertuples())

    ov = {"train+dev": {"n_keys": len(tr), "case_id": len(ids & {k[0] for k in tr}),
                        "ticker_as_of": len(pairs & {(k[1], k[2]) for k in tr}), "as_of": len(set(dates) & distill_dates),
                        "same_ticker_within_120d": near_count(tr),
                        "min_days_to_date": min(abs((_d(d) - _d(e)).days) for d in dates for e in distill_dates)}}
    for name, ks in sorted(prior.items()):
        hd = {k[2] for k in ks}
        ov[name] = {"n_keys": len(ks), "case_id": len(ids & {k[0] for k in ks}),
                    "ticker_as_of": len(pairs & {(k[1], k[2]) for k in ks}), "as_of": len(set(dates) & hd),
                    "same_ticker_within_120d": near_count(ks),
                    "min_days_to_date": min(abs((_d(d) - _d(e)).days) for d in dates for e in hd)}
    hard = sum(v["case_id"] + v["ticker_as_of"] + v["as_of"] for v in ov.values()) + ov["train+dev"]["same_ticker_within_120d"]
    if hard:
        raise SystemExit("重叠核查不为 0，不写产物：" + json.dumps(ov, ensure_ascii=False))
    cases_txt = cases.to_json(orient="records", force_ascii=False)
    plan = {"set": SET_NAME, "seed": SEED, "per_date": PER_DATE, "n_cases": int(len(cases)), "as_ofs": as_ofs,
            "early": {"window": EARLY[:2], "n": EARLY[2], "dates": early}, "late": {"window": LATE[:2], "n": LATE[2], "dates": late},
            "min_gap_days": MIN_GAP_DAYS, "near_days": NEAR_DAYS,
            "boards": {k: int(v) for k, v in cases["board"].value_counts().items()},
            "tickers_unique": int(cases["ticker"].nunique()),
            "stock_basic": sb_name, "trade_cal": "trade_cal_sse.parquet", "trade_cal_last_day": days[-1],
            "n_prior_set_dates": len(set_dates), "n_distill_dates": len(distill_dates),
            "pool_tickers_dropped_near_train_by_date": dropped, "overlap": ov,
            "cases_sha256": hashlib.sha256(cases_txt.encode("utf-8")).hexdigest(),
            "built_utc": datetime.now(UTC).isoformat(timespec="seconds")}
    for d in [out] + ([repo_copy] if repo_copy else []):
        d.mkdir(parents=True, exist_ok=True)
        (d / ("cases.json" if d == out else "holdout9_cases.json")).write_text(cases_txt, encoding="utf-8")
        (d / ("plan.json" if d == out else "holdout9_plan.json")).write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    return plan


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--repo-copy", type=Path, default=REPO / "docs/work/evidence/T-054/d3")
    a = ap.parse_args()
    if (a.out / "cases.json").exists():
        raise SystemExit(f"{a.out}/cases.json 已存在：留出集 9 只构造一次，不覆盖")
    print(json.dumps(build(a.out, a.repo_copy), ensure_ascii=False, indent=1))
