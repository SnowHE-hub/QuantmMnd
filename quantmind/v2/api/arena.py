"""quantmind.v2.api.arena — 赛马竞技场的只读接口（由 quantmind/v2/api/__init__.py 挂到 api_server）.

- GET /api/v2/arena/configs：登记的矩阵（风格、退出规则、资金档、窗口、相位、确认性比较、市场阶段规则），可按条件筛选组合；
- GET /api/v2/arena/runs：某个结果集（matrix / smoke）某个批次的运行列表与指标；全矩阵（G3）跑之前 matrix 是空的；
- GET /api/v2/arena/run/{key}：单次运行的摘要、净值、退出记录、未成交统计（可选成交明细，含各项费用与原因）；
- GET /api/v2/arena/confirmatory：矩阵批次最新一份报告里的确认性比较 C1–C4（结论、θ、95% / 98.75% 区间、失效核对）；
- GET /api/v2/arena/leaderboard：近 20 日排行榜（每档主 N、A 块，4 个相位平均；只作展示）；
- GET /api/v2/arena/report：描述性报告的表（agg / style_effect / exit_effect / n_effect / step_effect / segments），带多重比较提醒。
全部只读：只读 data/line_a_v2/v2/arena/ 下的文件，不触发任何计算（报告由 run_arena.py --analyze 生成）。参数都校验。
赛马结果是历史回放的研究结果，不是交易指令；近期排名只作展示，不自动切换任何正式规则。
"""
from __future__ import annotations

import json
import re

import pandas as pd
from fastapi import APIRouter, HTTPException, Query

from quantmind.v2.arena import store
from quantmind.v2.arena.matrix import parse_key, registered, summary
from quantmind.v2.arena.phases import RULES

router = APIRouter(prefix="/api/v2/arena", tags=["v2-arena"])
SET_Q = Query("matrix", pattern="^(matrix|smoke)$")
BATCH_Q = Query("latest", pattern=r"^(latest|\d{8}T\d{6})$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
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


# ------------------------------------------------------------------ G3 报告（run_arena.py --analyze 生成；这里只读）
TABLES = ("agg", "style_effect", "exit_effect", "n_effect", "step_effect", "segments", "segment_conditions", "k_segments")


def _report(batch: str):
    """矩阵批次的最新一份报告目录；没有批次 / 没有报告 → (批次, None, 原因)。"""
    from quantmind.v2.arena.report import latest_report
    b = store.resolve_batch("matrix", batch)
    if batch != "latest" and b is None:
        raise HTTPException(404, f"no matrix batch {batch}")
    if b is None:
        return None, None, "还没有矩阵结果（G3 运行中或未开始）"
    d = latest_report(b)
    return b, d, None if d is not None else "这个批次还没有生成报告（run_arena.py --analyze）"


@router.get("/confirmatory")
def confirmatory(batch: str = BATCH_Q) -> dict:
    b, d, why = _report(batch)
    if d is None:
        return {"batch": b, "report": None, "results": [], "empty_reason": why, "note": NOTE}
    meta = json.loads((d / "report_meta.json").read_text(encoding="utf-8"))
    conf = json.loads((d / "confirmatory.json").read_text(encoding="utf-8"))
    return {"batch": b, "report": d.name, "meta": meta, "results": conf["tiers"],
            "joint": {k: conf.get(k) for k in ("holm", "holm_by_block", "romano_wolf", "robustness")},
            "rules": conf.get("rules"), "positioning": conf.get("positioning"),
            "note": "唯一下结论的部分（V2-G2 登记后改动 5）：单侧检验 + Holm（4 档 FWER ≤ 5%）；双侧区间只作展示"}


def _latest_daily_leaderboard():
    """竞技场每日增量的最新一份排行榜（daily/<D>/leaderboard.json，且那天最新清单 rc = 0）；没有 → None。"""
    root = store.OUT / "daily"
    if not root.exists():
        return None
    for p in sorted((q for q in root.iterdir() if q.is_dir() and DATE_RE.match(q.name)), reverse=True):
        ms = sorted(p.glob("manifest_*.json"))
        if (p / "leaderboard.json").exists() and ms and json.loads(ms[-1].read_text(encoding="utf-8")).get("rc") == 0:
            return p
    return None


@router.get("/leaderboard")
def leaderboard(batch: str = BATCH_Q, aum: int | None = Query(None, ge=1),
                source: str = Query("auto", pattern="^(auto|report|daily)$")) -> dict:
    """source：auto = 有每日增量就用最新一天的，否则用 G3 报告；report = 只用矩阵批次的报告；daily = 只用每日增量。"""
    dd = _latest_daily_leaderboard() if source in ("auto", "daily") else None
    if dd is not None:
        lb = json.loads((dd / "leaderboard.json").read_text(encoding="utf-8"))
        head = {"batch": None, "report": None, "source": "daily", "as_of": dd.name}
    elif source == "daily":
        return {"batch": None, "report": None, "source": "daily", "tiers": {}, "empty_reason": "还没有成功的每日增量"}
    else:
        b, d, why = _report(batch)
        if d is None:
            return {"batch": b, "report": None, "source": "report", "tiers": {}, "empty_reason": why}
        lb = json.loads((d / "leaderboard.json").read_text(encoding="utf-8"))
        head = {"batch": b, "report": d.name, "source": "report", "as_of": None}
    if aum is not None:
        if str(aum) not in lb["tiers"]:
            raise HTTPException(404, f"no tier {aum}")
        lb["tiers"] = {str(aum): lb["tiers"][str(aum)]}
    return lb | head                                  # 接口自己的 source / as_of 优先（文件里的 source 是生成方的说明）


@router.get("/report")
def report(batch: str = BATCH_Q, table: str = Query("style_effect", pattern="^(" + "|".join(TABLES) + ")$"),
           aum: int | None = Query(None, ge=1), style: str | None = Query(None, pattern="^[A-Z]{2,8}$"),
           exit: str | None = Query(None, pattern=r"^X\d{1,2}$"), limit: int = Query(2000, ge=1, le=20_000)) -> dict:  # noqa: A002
    b, d, why = _report(batch)
    if d is None:
        return {"batch": b, "report": None, "table": table, "rows": [], "empty_reason": why}
    meta = json.loads((d / "report_meta.json").read_text(encoding="utf-8"))
    df = pd.read_parquet(d / f"{table}.parquet")
    for col, v in (("aum", aum), ("style", style), ("exit", exit)):
        if v is not None and col in df:
            df = df[df[col] == v]
    return {"batch": b, "report": d.name, "table": table, "n": int(len(df)), "rows": _records(df.head(limit)),
            "warning": meta.get("warning"), "flags": meta.get("flags"), "note": NOTE}
