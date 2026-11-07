"""quantmind.v2.pillars.weights_fwd — 态势权重的前瞻验证（预登记 docs/work/tasks/V2-A5-fwd.md）：只读评估骨架.

本文件随预登记卡一起提交，**提交时没有运行过**。约束（卡 §1–§4）：
1. 只读冻结的 weights-v1-2026-10-26/weights.json（哈希写死在卡里，这里核对），不重新拟合、不改权重；
2. 只评估 2026-10-23 之后、20 日持有期已结束的周频网格决策日；
3. 逐日记录只追加（每次写新的 ledger_<时间>.parquet，旧文件不动）；追加前核对已有日期的输入没有变化；
4. 确认性判定只在 N >= MIN_N_VERDICT 时做一次（Holm m = 3）；N >= MIN_N_INTERIM 时只出描述性中期报告；
5. 晚建的网格日（特征用的事件快照不是决策日当天的）：主分析排除、敏感性分析纳入（附记 docs/v2/prereg/A5_fwd_released_days_addendum.md），
   见 late_built_days、split_late_built；append 要求 rows 带 late_built 列。
"""
from __future__ import annotations

import hashlib
import json
import re
import time

import pandas as pd

from quantmind.v2.pillars.common import PILLARS_OUT, write_json, write_new

FROZEN_VERSION = "weights-v1-2026-10-26"
FROZEN_SHA256 = "c582151ead5783ccad358b35209bb7384e8620c3373be1371eb96b16fef6e2b9"
EVAL_AFTER = pd.Timestamp("2026-10-23")
MIN_N_INTERIM, MIN_N_VERDICT = 52, 104
HYPOTHESES = {"H1": "d1", "H2": "d2", "H3": "d3"}          # d3 = RankIC(态势权重) − RankIC(不分态势的固定权重)
SCORES_RULE = "pillars-v4-2026-10-25"                      # 卡 §1 冻结的四维评分规则
# 生产每天重新合并的事件表（daily_shadow.sh 的 EV）。fina_audit、index_member_all、namechange_full 不是每天更新，不算
DAILY_EVENT_APIS = ("stk_limit", "suspend_d", "namechange", "forecast", "express", "disclosure_date", "stk_holdernumber", "stk_holdertrade",
                    "repurchase", "share_float", "moneyflow", "top_list", "top_inst", "block_trade", "index_weight", "pledge_stat")


def frozen_dir():
    return PILLARS_OUT / "weights" / FROZEN_VERSION


def out_dir():
    return PILLARS_OUT / "weights_fwd" / FROZEN_VERSION


def load_frozen_weights() -> dict:
    """读冻结权重并核对 sha256；不符就报错（卡 §2 失效条件）。"""
    p = frozen_dir() / "weights.json"
    b = p.read_bytes()
    h = hashlib.sha256(b).hexdigest()
    if h != FROZEN_SHA256:
        raise RuntimeError(f"frozen weights hash mismatch: {h} != {FROZEN_SHA256}")
    return json.loads(b)["weights"]


def eligible_dates(grid: list[pd.Timestamp], exit_of: dict) -> list[pd.Timestamp]:
    """2026-10-23 之后、持有期已经结束的网格决策日。exit_of：决策日 → 出场日（没有出场日 = 持有期未结束）。"""
    return [d for d in grid if d > EVAL_AFTER and exit_of.get(d) is not None]


def late_reason(d: pd.Timestamp, manifest: dict) -> dict | None:
    """特征清单的客观判据：每日事件快照的文件日期不等于 D 就是晚建，当晚建出来的日子只会用到 D 的快照。
    返回晚建的依据（快照日期、built_at）；按时返回 None。读不出快照的算晚建：没有证据就不进主分析。"""
    tags = set()
    for api in DAILY_EVENT_APIS:
        v = (manifest.get("inputs") or {}).get(api)
        m = re.search(r"_(\d{8})\.parquet$", str(v.get("path") if isinstance(v, dict) else ""))
        if m:
            tags.add(m.group(1))
    if tags == {d.strftime("%Y%m%d")}:
        return None
    return {"snapshots": sorted(tags), "built_at": manifest.get("built_at")}


def late_built_days(features=None, after=EVAL_AFTER) -> dict[pd.Timestamp, dict]:
    """after 之后有特征文件、但不是当晚建的日子：{D: 依据}。不看生产状态，放行、事后补算、V2 自身迟到都算；
    特征清单在单元里随特征一起写，运行中途被杀也不会漏（运行清单的 released_by 只是来历记录）。"""
    fdir = features or PILLARS_OUT / "features" / SCORES_RULE
    out = {}
    for f in sorted(fdir.glob("20*.parquet")):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}\.parquet", f.name) or (d := pd.Timestamp(f.stem)) <= after:
            continue
        mf = f.with_suffix(".manifest.json")
        why = late_reason(d, json.loads(mf.read_text(encoding="utf-8"))) if mf.exists() else {"snapshots": [], "built_at": None}
        if why:
            out[d] = why
    return out


def late_built_flags(dates, features=None) -> dict[pd.Timestamp, bool]:
    """逐日取判据，写 ledger 用：决策日的特征清单找不到就报错。late_built_days 把缺清单算晚建，那是总览；这里缺清单说明产物不全，要人看。"""
    fdir = features or PILLARS_OUT / "features" / SCORES_RULE
    out = {}
    for d in dates:
        d = pd.Timestamp(d)
        mf = fdir / f"{d.date()}.manifest.json"
        if not mf.exists():
            raise FileNotFoundError(f"no feature manifest for {d.date()}: {mf}")
        out[d] = late_reason(d, json.loads(mf.read_text(encoding="utf-8"))) is not None
    return out


def split_late_built(dates: list[pd.Timestamp], late) -> tuple[list[pd.Timestamp], list[pd.Timestamp]]:
    """返回 (主分析的决策日, 敏感性分析的决策日)：主分析排除晚建的日子，敏感性分析用全部日子。N 按主分析计。"""
    return [d for d in dates if d not in late], list(dates)


def latest_ledger() -> pd.DataFrame | None:
    fs = sorted(out_dir().glob("ledger_*.parquet"))
    return pd.read_parquet(fs[-1]) if fs else None


def append(rows: pd.DataFrame, input_sigs: dict) -> str:
    """把新决策日的逐日记录追加成一份新的 ledger 文件。rows 至少有 as_of、d1、d2、d3、late_built；已有日期只核对、不改。
    late_built 必须是没有空值的布尔列，否则报错：主分析靠这一列排除晚建日，漏掉或写错时不能静默写进去（附记规则 4）。"""
    col = rows["late_built"] if "late_built" in rows.columns else None
    if col is None or not pd.api.types.is_bool_dtype(col) or col.isna().any():
        raise ValueError("rows need a complete boolean late_built column (late_built_flags; A5_fwd_released_days_addendum.md rule 4)")
    old = latest_ledger()
    prev: dict = {}
    if old is not None:
        dup = rows["as_of"].isin(old["as_of"])
        if dup.any():
            raise RuntimeError("rows for already-recorded dates; history is never recomputed")
        last = sorted(out_dir().glob("ledger_*.sigs.json"))
        prev = json.loads(last[-1].read_text(encoding="utf-8")) if last else {}
        changed = [k for k, v in prev.items() if input_sigs.get(k) not in (None, v)]
        if changed:
            raise RuntimeError(f"inputs of recorded dates changed: {changed[:5]}")
        rows = pd.concat([old, rows], ignore_index=True)
    out = out_dir() / f"ledger_{time.strftime('%Y%m%dT%H%M%S')}.parquet"
    write_new(out, rows.sort_values("as_of").reset_index(drop=True))
    write_json(out.with_suffix(".sigs.json"), {**prev, **input_sigs})
    return str(out)


def stage(n: int) -> str:
    """当前累计 n 个决策日时允许做什么：none / interim（只描述）/ verdict（一次确认性判定）。"""
    if n >= MIN_N_VERDICT:
        return "verdict"
    return "interim" if n >= MIN_N_INTERIM else "none"


def compute_new_rows(dates=(), stats=None, features=None) -> pd.DataFrame:
    """新决策日的逐日记录。先逐日取判据（late_built_flags，清单找不到就报错），再算统计量，每行带 late_built；
    统计量按 split_late_built 分主分析和敏感性分析。
    stats(d) 返回 d1、d2、d3，用 weights.build_panel / eval_daily 的同一套代码计算（加 d3 = ic_reg − ic_glob）。
    预登记时故意不实现这个计算：第一次有 2026-10-23 之后、持有期结束的决策日（约 2026-11 下旬）时再实现并另行提交，
    实现只允许调用已登记的函数，不得改动权重、样本或目标变量的定义。"""
    late = late_built_flags(dates, features)
    if stats is None:
        raise NotImplementedError("forward evaluation is registered but not run yet (V2-A5-fwd §4)")
    return pd.DataFrame([{"as_of": d, **stats(d), "late_built": flag} for d, flag in late.items()])
