"""quantmind.v2.pillars.weights_fwd — 态势权重的前瞻验证（预登记 docs/work/tasks/V2-A5-fwd.md）：只读评估骨架.

本文件随预登记卡一起提交，**提交时没有运行过**。约束（卡 §1–§4）：
1. 只读冻结的 weights-v1-2026-10-26/weights.json（哈希写死在卡里，这里核对），不重新拟合、不改权重；
2. 只评估 2026-10-23 之后、20 日持有期已结束的周频网格决策日；
3. 逐日记录只追加（每次写新的 ledger_<时间>.parquet，旧文件不动）；追加前核对已有日期的输入没有变化；
4. 确认性判定只在 N >= MIN_N_VERDICT 时做一次（Holm m = 3）；N >= MIN_N_INTERIM 时只出描述性中期报告；
5. 生产事后放行的网格日：主分析排除、敏感性分析纳入（附记 docs/v2/prereg/A5_fwd_released_days_addendum.md），见 split_released。
"""
from __future__ import annotations

import hashlib
import json
import time

import pandas as pd

from quantmind.v2.pillars.common import OUT, PILLARS_OUT, write_json, write_new

FROZEN_VERSION = "weights-v1-2026-10-26"
FROZEN_SHA256 = "c582151ead5783ccad358b35209bb7384e8620c3373be1371eb96b16fef6e2b9"
EVAL_AFTER = pd.Timestamp("2026-10-23")
MIN_N_INTERIM, MIN_N_VERDICT = 52, 104
HYPOTHESES = {"H1": "d1", "H2": "d2", "H3": "d3"}          # d3 = RankIC(态势权重) − RankIC(不分态势的固定权重)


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


def released_days(daily_root=None) -> dict[pd.Timestamp, str]:
    """daily_v2.sh 留下的持久标记：daily/<D>/production_status_*.json 里的 released_by。返回 {D: 放行它的 END}。"""
    out = {}
    for f in sorted((daily_root or OUT / "daily").glob("20*/production_status_*.json")):
        rb = json.loads(f.read_text(encoding="utf-8")).get("released_by")
        if rb:
            out[pd.Timestamp(f.parent.name)] = rb
    return out


def split_released(dates: list[pd.Timestamp], released) -> tuple[list[pd.Timestamp], list[pd.Timestamp]]:
    """返回 (主分析的决策日, 敏感性分析的决策日)：主分析排除放行的日子，敏感性分析用全部日子。N 按主分析计。"""
    return [d for d in dates if d not in released], list(dates)


def latest_ledger() -> pd.DataFrame | None:
    fs = sorted(out_dir().glob("ledger_*.parquet"))
    return pd.read_parquet(fs[-1]) if fs else None


def append(rows: pd.DataFrame, input_sigs: dict) -> str:
    """把新决策日的逐日记录追加成一份新的 ledger 文件。rows 至少有 as_of、d1、d2、d3；已有日期只核对、不改。"""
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


def compute_new_rows(*_args, **_kwargs):
    """骨架：新决策日的 d1、d2、d3 用 weights.build_panel / eval_daily 的同一套代码计算（加 d3 = ic_reg − ic_glob）。
    预登记时故意不实现运行入口：第一次有 2026-10-23 之后、持有期结束的决策日（约 2026-11 下旬）时再实现并另行提交，
    实现只允许调用已登记的函数，不得改动权重、样本或目标变量的定义。"""
    raise NotImplementedError("forward evaluation is registered but not run yet (V2-A5-fwd §4)")
