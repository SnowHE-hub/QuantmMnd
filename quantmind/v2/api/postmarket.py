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
带 account 的响应（含日期非法等错误）Cache-Control: no-store（holdings.AccountNoStoreRoute，与 premarket 同一个路由类，U14）：
浏览器 / 代理不缓存个人持仓的结果。
整页按 (交易日, 账户, 输入文件指纹) 在进程内缓存（quantmind/v2/postmarket/cache.py，U14）；响应头 X-QM-Page-Cache 写 hit / miss。
"""
from __future__ import annotations

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query, Response

from quantmind.v2.api.holdings import AccountNoStoreRoute, require_local
from quantmind.v2.decision_ledger.views import stamp
from quantmind.v2.exits.schema import clean
from quantmind.v2.holdings.store import parse_date

router = APIRouter(prefix="/api/v2/postmarket", tags=["v2-postmarket"], dependencies=[Depends(require_local)],
                   route_class=AccountNoStoreRoute)
ACC = Query(None, max_length=64)
_PAGE = None                                         # cache.PageCache，第一次用时按 cache.yaml 建


def page_cache():
    global _PAGE
    if _PAGE is None:
        from quantmind.v2.postmarket.cache import PageCache, load_cache_cfg
        c = load_cache_cfg()
        _PAGE = PageCache(c["max_entries"], c["ttl_s"])
    return _PAGE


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
def full(date: str, response: Response, account: str | None = ACC, deps=Depends(get_deps)) -> dict:
    from quantmind.v2.postmarket.review import full_review
    d = _date(deps, date)
    if deps.fingerprint_fn is None:                  # 注入数据源（测试）：不缓存
        res = full_review(deps, d, account)
    else:
        res, hit = page_cache().get_or_compute(str(d.date()), account, deps.fingerprint_fn(), lambda: full_review(deps, d, account))
        response.headers["X-QM-Page-Cache"] = "hit" if hit else "miss"
    return stamp("postmarket", str(d.date()), res) if account and _held(res) else res


def _held(res: dict) -> bool:
    """账户有持仓才记，与盘前、诊断一致。为 0、缺失或判断不了都不记，宁可少记。"""
    h = (res.get("watch") or {}).get("holdings")
    n = h.get("n_holdings") if isinstance(h, dict) else None
    return isinstance(n, int) and not isinstance(n, bool) and n > 0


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
