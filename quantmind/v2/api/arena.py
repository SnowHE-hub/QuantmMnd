"""quantmind.v2.api.arena — 赛马竞技场的只读接口（由 quantmind/v2/api/__init__.py 挂到 api_server）.

- GET /api/v2/arena/configs：登记的矩阵（风格、退出规则、资金档、窗口、相位、确认性比较、市场阶段规则），可按条件筛选组合；
- GET /api/v2/arena/runs：某个结果集（matrix / smoke）某个批次的运行列表与指标；全矩阵（G3）跑之前 matrix 是空的；
- GET /api/v2/arena/run/{key}：单次运行的摘要、净值、退出记录、未成交统计（可选成交明细，含各项费用与原因）。
全部只读：只读 data/line_a_v2/v2/arena/ 下的文件，不触发任何计算。参数都校验（结果集、批次号、组合 key 的格式）。
赛马结果是历史回放的研究结果，不是交易指令；近期排名只作展示，不自动切换任何正式规则。
"""
from __future__ import annotations

import json

import pandas as pd
from fastapi import APIRouter, HTTPException, Query

from quantmind.v2.arena import store
from quantmind.v2.arena.matrix import parse_key, registered, summary
from quantmind.v2.arena.phases import RULES

router = APIRouter(prefix="/api/v2/arena", tags=["v2-arena"])
SET_Q = Query("matrix", pattern="^(matrix|smoke)$")
BATCH_Q = Query("latest", pattern=r"^(latest|\d{8}T\d{6})$")
NOTE = "历史回放的研究结果，不是交易指令；除预登记的确认性比较外都是描述性结果（多重比较，最好的组合很可能有运气成分）。"


def _records(df: pd.DataFrame) -> list[dict]:
    if df is None or not len(df):
        return []
    return json.loads(df.to_json(orient="records", force_ascii=False, date_format="iso"))


@router.get("/configs")
def configs(style: str | None = Query(None, pattern="^[A-Z]{2,8}$"), exit: str | None = Query(None, pattern=r"^X\d{1,2}$"),
            aum: int | None = Query(None, ge=1), block: str | None = Query(None, pattern="^[A-Z]$"),
            window: str | None = Query(None, pattern="^(L|LE)$")) -> dict:
    rows = registered()
    sel = [r for r in rows if (style is None or r["style"] == style) and (exit is None or r["exit"] == exit)
           and (aum is None or r["aum"] == aum) and (block is None or block in r["blocks"])
           and (window is None or r["window"] == window)]
    return summary() | {"market_phase_rules": RULES, "n_selected": len(sel), "configs": sel, "note": NOTE}


@router.get("/runs")
def runs(set: str = SET_Q, batch: str = BATCH_Q, style: str | None = Query(None, pattern="^[A-Z]{2,8}$"),  # noqa: A002
         exit: str | None = Query(None, pattern=r"^X\d{1,2}$"), aum: int | None = Query(None, ge=1),
         n: int | None = Query(None, ge=1, le=1000)) -> dict:
    bs = store.batches(set)
    b = store.resolve_batch(set, batch)
    if batch != "latest" and b is None:
        raise HTTPException(404, f"no batch {batch} in {set}")
    rows = store.list_runs(set, b) if b is not None else []
    c = lambda r, k: r["config"].get(k)  # noqa: E731
    rows = [r for r in rows if (style is None or c(r, "style") == style) and (exit is None or c(r, "exit") == exit)
            and (aum is None or c(r, "aum") == aum) and (n is None or c(r, "n") == n)]
    why = None if rows else ("还没有运行结果（全矩阵在 G3 运行，预登记见 docs/work/tasks/V2-G2.md）" if not bs
                             else "没有符合条件的运行")
    return {"set": set, "batch": b, "batches": bs, "n": len(rows), "runs": rows, "empty_reason": why, "note": NOTE}


@router.get("/run/{key}")
def run(key: str, set: str = SET_Q, batch: str = BATCH_Q, trades: bool = False,  # noqa: A002
        trades_limit: int = Query(2000, ge=1, le=50_000)) -> dict:
    if not store.KEY_RE.match(key) or parse_key(key) is None:
        raise HTTPException(400, "bad key")
    r = store.read_run(set, batch, key)
    if r is None:
        raise HTTPException(404, f"{key} not in {set}/{batch}")
    nav = r["nav"].reset_index().rename(columns={"index": "date"})
    rej = r["rejects"]
    out = {"set": set, "batch": r["batch"], "key": key, "summary": r["summary"], "nav": _records(nav),
           "exits": _records(r["exits"]), "skipped_decisions": _records(r["skipped"]),
           "rejects_by_reason": rej["reason"].value_counts().to_dict() if len(rej) else {}, "note": NOTE}
    if trades:
        t = r["trades"]
        out["n_trades_total"] = int(len(t))
        out["trades"] = _records(t.head(trades_limit))
    return out
