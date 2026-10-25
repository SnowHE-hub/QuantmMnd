"""quantmind.v2.pit_fundamentals — 时点正确的财务指标（T-039「PIT 规则 v1a」），供 pillars 与 arena 共用.

逻辑原样搬自 quantmind/v2/arena/data.py 的 `t039()` / `pit_fundamentals()`（Gamma，G1）：函数签名与输出相同
（测试 tests/v2/test_pit_fundamentals.py 逐位比较两者）。arena 切到这里由 Gamma 做，这个文件之外的 arena 代码不动。
为什么需要：数据湖 lake/fina_indicator_full 拉取时没要 f_ann_date、按 (ts_code, end_date, ann_date) 去重，
同一期的更正 / 追溯调整版挂在原始 ann_date 下（前视）。这里用 data/lake_pit/ 的带版本表：
1. 输入：data/lake_pit/fina_indicator.parquet（接口返回的全部行）+ 冻结 lake（_backup_20261019）里
   (ts_code, end_date, ann_date) 在新表找不到的行（6 月还在、之后被 Tushare 换成带新 ann_date 的行）；
2. 每行可用日 avail_date = build_fnd_pit.fina_avail：与同期 income / balancesheet 对账（debt_to_assets、netprofit_margin，
   容差 0.01）对上的报表行里最早的 f_ann_date（不早于本行 ann_date），对不上用 ann_date；
3. 按 (ts_code, end_date, ann_date, 整行内容) 排好序返回；"同一期取第一行"由使用方做。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

ROOT = Path("/home/lenovo/projects/quantmind")
REPO = Path(__file__).resolve().parents[2]
T039_DIR = REPO / "docs/work/evidence/T-039"
FUND_COLS = ("roe_yearly",)


def t039():
    """T-039 的时点版构建模块（docs/work/evidence/T-039/build_fnd_pit.py）：只借用它的 content_key / fina_avail。"""
    for p in (str(REPO), str(T039_DIR)):
        if p not in sys.path:
            sys.path.insert(0, p)
    import build_fnd_pit as b  # noqa: E402
    return b


def pit_fundamentals(root: Path = ROOT, cols=FUND_COLS) -> tuple[pd.DataFrame, dict]:
    """T-039「PIT 规则 v1a」的 fina_indicator（与 build_fnd_pit.setup 的 pit / v1a 分支同一套取法）：
    - 输入：data/lake_pit/fina_indicator.parquet（接口返回的全部行）+ 冻结 lake（_backup_20261019）里
      (ts_code, end_date, ann_date) 在新表找不到的行（6 月还在、之后被 Tushare 换成带新 ann_date 的行）；
    - 每行可用日 avail_date = fina_avail：与同期 income / balancesheet 对账（debt_to_assets、netprofit_margin，容差 0.01）
      对上的报表行里最早的 f_ann_date（不早于本行 ann_date），对不上用 ann_date；
    - 按 (ts_code, end_date, ann_date, 整行内容) 排好序返回；"同一期取第一行"在使用方做。"""
    b = t039()
    st = {}
    for name, c in (("income", ["n_income", "revenue"]), ("balancesheet", ["total_liab", "total_assets"])):
        d = pd.read_parquet(root / "data/lake_pit" / f"{name}.parquet",
                            columns=["ts_code", "end_date", "ann_date", "f_ann_date", *c])
        d["f_ann_date"] = d["f_ann_date"].where(d["f_ann_date"].notna(), d["ann_date"])
        st[name] = d
    fi = pd.read_parquet(root / "data/lake_pit/fina_indicator.parquet")
    lk = pd.read_parquet(root / b.FROZEN_FIN / "fina_indicator_full.parquet")
    lk = lk[lk["ann_date"].notna()]
    have = set(zip(fi.ts_code, fi.end_date, fi.ann_date, strict=True))
    add = lk[[k not in have for k in zip(lk.ts_code, lk.end_date, lk.ann_date, strict=True)]].copy()
    add["update_flag"], add["_row"], add["_fetched_at"] = None, -1, "lake_backup_20261019"
    fi = pd.concat([fi, add[fi.columns]], ignore_index=True)
    fi = fi[fi["ann_date"].notna()].reset_index(drop=True)
    fi["_key"] = b.content_key(fi, b._fields(fi))
    fi["avail_date"] = b.fina_avail(fi, st["income"], st["balancesheet"])
    fi = fi.sort_values(["ts_code", "end_date", "ann_date", "_key"], kind="mergesort").reset_index(drop=True)
    later = fi["avail_date"] > fi["ann_date"]
    info = {"source": "data/lake_pit + T-039 PIT 规则 v1a（build_fnd_pit.fina_avail）", "rows": int(len(fi)),
            "v1a_supplement_rows": int(len(add)), "rows_available_after_ann_date": int(later.sum())}
    man = root / "data/lake_pit/manifest.json"
    if man.exists():
        import hashlib
        info["lake_pit_manifest_sha256"] = hashlib.sha256(man.read_bytes()).hexdigest()
    return fi[["ts_code", "ann_date", "end_date", "avail_date", *cols]], info
