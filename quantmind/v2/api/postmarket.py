"""quantmind.v2.api.postmarket — 盘后复盘接口（D2，Beta；只 GET）.

- GET /api/v2/postmarket/{date}?account=           整页（没有 account 时只给公开部分）
- GET /api/v2/postmarket/{date}/market             市场回顾
- GET /api/v2/postmarket/{date}/attribution?account=   持仓当日盈亏归因（本机）
- GET /api/v2/postmarket/{date}/suggestions?account=   昨日建议对错（持仓部分需要 account）
- GET /api/v2/postmarket/{date}/hitrates           各维 / 各 Agent 命中率
- GET /api/v2/postmarket/{date}/watch?account=     明日观察
- GET /api/v2/postmarket/arena                     赛马近期排名（G3，只展示）
经 quantmind.v2.api.include 挂载；本模块另要求本机客户端（含个人持仓）。date = YYYY-MM-DD 或 latest（最近一个交易日）。
不调用任何外部模型；访问日志里的查询参数由 holdings 模块的过滤器脱敏。
"""
from __future__ import annotations

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query

from quantmind.v2.api.holdings import require_local
from quantmind.v2.exits.schema import clean
from quantmind.v2.holdings.store import parse_date

router = APIRouter(prefix="/api/v2/postmarket", tags=["v2-postmarket"], dependencies=[Depends(require_local)])
ACC = Query(None, max_length=64)


def get_deps():
    from quantmind.v2.postmarket.review import default_deps
    return default_deps()


def _date(deps, date: str) -> pd.Timestamp:
    ref = deps.ref
    d = ref.today if date == "latest" else parse_date(date)
    if d is None:
        raise HTTPException(422, {"errors": [{"field": "date", "msg": "应为合法的 YYYY-MM-DD 或 latest"}]})
    if d > ref.today:
        raise HTTPException(422, {"errors": [{"field": "date", "msg": f"{d.date()} 晚于今天"}]})
    return ref.prev_trading_day(d) if not ref.is_trading_day(d) else d


@router.get("/arena")
def arena(deps=Depends(get_deps)) -> dict:
    from quantmind.v2.postmarket.review import arena_section
    return clean(arena_section(deps))


@router.get("/{date}")
def full(date: str, account: str | None = ACC, deps=Depends(get_deps)) -> dict:
    from quantmind.v2.postmarket.review import full_review
    return full_review(deps, _date(deps, date), account)


@router.get("/{date}/market")
def market(date: str, deps=Depends(get_deps)) -> dict:
    from quantmind.v2.postmarket.review import market_section
    return clean(market_section(deps, _date(deps, date)))


@router.get("/{date}/attribution")
def attribution(date: str, account: str = Query(..., max_length=64), deps=Depends(get_deps)) -> dict:
    from quantmind.v2.postmarket.review import attribution_section
    return clean(attribution_section(deps, account, _date(deps, date)))


@router.get("/{date}/suggestions")
def suggestions(date: str, account: str | None = ACC, deps=Depends(get_deps)) -> dict:
    from quantmind.v2.postmarket.review import suggestions_section
    return clean(suggestions_section(deps, account, _date(deps, date)))


@router.get("/{date}/hitrates")
def hitrates(date: str, deps=Depends(get_deps)) -> dict:
    from quantmind.v2.postmarket.review import hitrates_section
    return clean(hitrates_section(deps, _date(deps, date)))


@router.get("/{date}/watch")
def watch(date: str, account: str | None = ACC, deps=Depends(get_deps)) -> dict:
    from quantmind.v2.postmarket.review import watch_section
    return clean(watch_section(deps, account, _date(deps, date)))
