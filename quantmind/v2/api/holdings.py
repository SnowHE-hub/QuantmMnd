"""quantmind.v2.api.holdings — 个人持仓账本与诊断接口（/api/v2/holdings/*，Beta）.

隐私与安全：
- 全部接口（读和写）只接受本机请求：客户端地址是 127.0.0.1 / ::1（测试客户端 testclient）；带 X-Forwarded-For / X-Real-IP /
  Forwarded 头的，转发链里也必须全是本机；Origin（如有）和 Host 必须是本机名（防 DNS 重绑定与跨站请求）。
  注意：经本机反向代理（如 Vite 开发服务器）转发、且代理不加转发头的请求会被视为本机。
- 写接口只收 JSON（Content-Type: application/json），CSV 导入也放在 JSON 的 csv 字段里（跨站页面发不了这种请求而不经预检）；
- 输入校验在 holdings.store（代码格式与代码表、申报单位、交易日、价格、T+1 与超卖），错误一次全部返回（422）；
- 不写日志、不把请求体或持仓内容打进日志；持仓数据不发给任何外部模型（tests/v2/test_holdings_privacy.py）。
数据库：环境变量 QM_V2_HOLDINGS_DB，默认 ~/.local/share/quantmind/personal/holdings.sqlite（在所有 git 仓库之外）。
另有 quantmind/v2/api/__init__.py 统一注入的写请求防护（主控维护）：非 GET 请求必须带 X-QM-Local: 1、Origin 只允许本机前端端口。
"""
from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

import pandas as pd
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from quantmind.v2.exits.schema import clean
from quantmind.v2.holdings.store import CSV_KINDS, SCHEMA_VERSION, STYLES, NotFound, ValidationError

DATE = r"^\d{4}-\d{2}-\d{2}$"
LOCAL_NAMES = {"localhost", "testclient", "testserver"}


def _is_local(h: str | None) -> bool:
    if not h:
        return False
    h = h.strip().strip('"').strip("[]")
    if h.lower() in LOCAL_NAMES:
        return True
    try:
        ip = ipaddress.ip_address(h.split("%")[0])
    except ValueError:
        return False
    return ip.is_loopback or (ip.version == 6 and ip.ipv4_mapped is not None and ip.ipv4_mapped.is_loopback)


def _host_of(v: str) -> str:
    v = v.strip()
    if v.startswith("["):
        return v[1:].split("]")[0]
    return v.rsplit(":", 1)[0] if v.count(":") == 1 else v


def require_local(request: Request) -> None:
    if not _is_local(request.client.host if request.client else None):
        raise HTTPException(403, "个人持仓接口只接受本机请求")
    for k in ("x-forwarded-for", "x-real-ip"):
        v = request.headers.get(k)
        if v and not all(_is_local(_host_of(x)) for x in v.split(",") if x.strip()):
            raise HTTPException(403, "转发链里有非本机地址")
    fw = request.headers.get("forwarded")
    if fw:
        hops = [p.split("=", 1)[1] for part in fw.split(",") for p in part.split(";") if p.strip().lower().startswith("for=")]
        if not all(_is_local(_host_of(h)) for h in hops):
            raise HTTPException(403, "转发链里有非本机地址")
    origin = request.headers.get("origin")
    if origin and origin != "null" and not _is_local(urlsplit(origin).hostname):
        raise HTTPException(403, "跨站请求被拒绝")
    host = request.headers.get("host")
    if host and not _is_local(_host_of(host)):
        raise HTTPException(403, "Host 不是本机")


def require_json(request: Request) -> None:
    ct = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    if ct != "application/json":
        raise HTTPException(415, "写接口只接受 application/json")


router = APIRouter(prefix="/api/v2/holdings", tags=["v2-holdings"], dependencies=[Depends(require_local)])
W = [Depends(require_json)]


# ---------------------------------------------------------------------------- 依赖（测试里用 dependency_overrides 替换）
def get_store():
    from quantmind.v2.holdings.store import HoldingsStore
    return HoldingsStore()


def get_prices():
    from quantmind.v2.holdings.prices import WidePrices
    return WidePrices.from_market()


def get_deps_factory():
    from quantmind.v2.exits.context import Deps
    return Deps.default


def _call(fn, *a, **k):
    try:
        return clean(fn(*a, **k))
    except ValidationError as e:
        raise HTTPException(422, {"errors": e.errors}) from None
    except NotFound as e:
        raise HTTPException(404, str(e.args[0] if e.args else e)) from None


def _only(body: dict, allowed: tuple[str, ...]) -> dict:
    if not isinstance(body, dict):
        raise HTTPException(422, {"errors": [{"field": "body", "msg": "应为 JSON 对象"}]})
    bad = [k for k in body if k not in allowed]
    if bad:
        raise HTTPException(422, {"errors": [{"field": k, "msg": "不认识的字段"} for k in bad]})
    return body


def _as_of(store, date: str | None) -> pd.Timestamp:
    ref = store.ref
    d = pd.Timestamp(date) if date else ref.today
    if d > ref.today:
        raise HTTPException(422, {"errors": [{"field": "date", "msg": f"{d.date()} 晚于今天"}]})
    return ref.prev_trading_day(d) if not ref.is_trading_day(d) else d


ACCOUNT_F = ("name", "style_preference", "capital", "boards", "note")
LOT_F = ("ticker", "buy_date", "shares", "price", "fees", "origin", "rationale", "tags", "note")
LOT_U = ("buy_date", "shares", "price", "fees", "rationale", "tags", "note")
TXN_F = ("type", "ticker", "trade_date", "shares", "price", "fees", "note", "rationale", "tags")
TXN_U = ("trade_date", "price", "shares", "fees", "note")
WATCH_F = ("ticker", "kind", "sim_shares", "sim_price", "sim_date", "rationale", "tags")
WATCH_U = ("sim_shares", "sim_price", "sim_date", "rationale", "tags")


# ---------------------------------------------------------------------------- 元信息与账户
@router.get("/meta")
def meta(store=Depends(get_store)) -> dict:
    from quantmind.v2.exits.config import load_config
    return {"schema_version": SCHEMA_VERSION, "db_version": store.version, "styles": list(STYLES),
            "csv_kinds": list(CSV_KINDS), "rules_version": load_config().get("version"),
            "privacy": "数据只存本机 SQLite，不进 git、不发给任何外部模型；接口只接受本机请求"}


@router.get("/accounts")
def accounts(store=Depends(get_store)) -> list[dict]:
    return _call(store.list_accounts)


@router.post("/accounts", dependencies=W, status_code=201)
def create_account(body: dict = Body(...), store=Depends(get_store)) -> dict:
    return _call(store.create_account, **_only(body, ACCOUNT_F))


@router.get("/accounts/{account}")
def get_account(account: str, store=Depends(get_store)) -> dict:
    return _call(store.get_account, account)


@router.put("/accounts/{account}", dependencies=W)
def update_account(account: str, body: dict = Body(...), store=Depends(get_store)) -> dict:
    return _call(store.update_account, account, **_only(body, ACCOUNT_F))


@router.delete("/accounts/{account}")
def delete_account(account: str, confirm: bool = Query(False), store=Depends(get_store)) -> dict:
    if not confirm:
        raise HTTPException(422, {"errors": [{"field": "confirm", "msg": "删除账户会连带删除它的全部批次、流水和关注，需 confirm=true"}]})
    return _call(store.delete_account, account)


# ---------------------------------------------------------------------------- 持仓批次
@router.get("/lots")
def lots(account: str = Query(...), store=Depends(get_store)) -> list[dict]:
    return _call(store.list_lots, account)


@router.post("/lots", dependencies=W, status_code=201)
def add_lot(account: str = Query(...), body: dict = Body(...), store=Depends(get_store)) -> dict:
    return _call(store.add_lot, account, **_only(body, LOT_F))


@router.get("/lots/{lot_id}")
def get_lot(lot_id: int, store=Depends(get_store)) -> dict:
    return _call(store.get_lot, lot_id)


@router.put("/lots/{lot_id}", dependencies=W)
def update_lot(lot_id: int, body: dict = Body(...), store=Depends(get_store)) -> dict:
    return _call(store.update_lot, lot_id, **_only(body, LOT_U))


@router.delete("/lots/{lot_id}")
def delete_lot(lot_id: int, store=Depends(get_store)) -> dict:
    return _call(store.delete_lot, lot_id)


# ---------------------------------------------------------------------------- 交易流水
@router.get("/transactions")
def transactions(account: str = Query(...), ticker: str | None = Query(None), store=Depends(get_store)) -> list[dict]:
    return _call(store.list_transactions, account, ticker)


@router.post("/transactions", dependencies=W, status_code=201)
def add_transaction(account: str = Query(...), body: dict = Body(...), store=Depends(get_store)) -> dict:
    return _call(store.add_transaction, account, **_only(body, TXN_F))


@router.put("/transactions/{txn_id}", dependencies=W)
def update_transaction(txn_id: int, body: dict = Body(...), store=Depends(get_store)) -> dict:
    return _call(store.update_transaction, txn_id, **_only(body, TXN_U))


@router.delete("/transactions/{txn_id}")
def delete_transaction(txn_id: int, store=Depends(get_store)) -> dict:
    return _call(store.delete_transaction, txn_id)


# ---------------------------------------------------------------------------- 关注 / 模拟持仓
@router.get("/watchlist")
def watchlist(account: str = Query(...), store=Depends(get_store)) -> list[dict]:
    return _call(store.list_watch, account)


@router.post("/watchlist", dependencies=W, status_code=201)
def add_watch(account: str = Query(...), body: dict = Body(...), store=Depends(get_store)) -> dict:
    return _call(store.add_watch, account, **_only(body, WATCH_F))


@router.put("/watchlist/{watch_id}", dependencies=W)
def update_watch(watch_id: int, body: dict = Body(...), store=Depends(get_store)) -> dict:
    return _call(store.update_watch, watch_id, **_only(body, WATCH_U))


@router.delete("/watchlist/{watch_id}")
def delete_watch(watch_id: int, store=Depends(get_store)) -> dict:
    return _call(store.delete_watch, watch_id)


# ---------------------------------------------------------------------------- 估值、CSV
@router.get("/valuation")
def valuation(account: str = Query(...), date: str | None = Query(None, pattern=DATE), store=Depends(get_store),
              prices=Depends(get_prices)) -> dict:
    return _call(store.valuation, account, _as_of(store, date), prices)


@router.get("/export", response_class=PlainTextResponse)
def export_csv(account: str = Query(...), kind: str = Query("lots"), store=Depends(get_store)):
    txt = _call(store.export_csv, account, kind)
    return PlainTextResponse(txt, media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="holdings_{kind}.csv"'})


@router.post("/import", dependencies=W)
def import_csv(account: str = Query(...), kind: str = Query(...), dry_run: bool = Query(False), body: dict = Body(...),
               store=Depends(get_store)):
    b = _only(body, ("csv",))
    if not isinstance(b.get("csv"), str):
        raise HTTPException(422, {"errors": [{"field": "csv", "msg": "应为 CSV 文本"}]})
    res = _call(store.import_csv, account, kind, b["csv"], dry_run=dry_run)
    return JSONResponse(res, status_code=200 if (res["committed"] or dry_run) and not res["errors"] else 422)


# ---------------------------------------------------------------------------- 诊断
def _diagnose(store, account: str, date: str | None, factory):
    from quantmind.v2.exits.config import load_config
    from quantmind.v2.exits.diagnose import diagnose_account
    acct = _call(store.get_account, account)
    cfg = load_config(style=acct["style_preference"])
    return _call(diagnose_account, store, account, _as_of(store, date), deps=factory(cfg, ref=store.ref), cfg=cfg)


@router.get("/diagnosis")
def diagnosis(account: str = Query(...), date: str | None = Query(None, pattern=DATE), store=Depends(get_store),
              factory=Depends(get_deps_factory)) -> dict:
    res = _diagnose(store, account, date, factory)
    for r in res["holdings"]:                       # 列表页不带逐条规则的全部数值，明细见 /diagnosis/{ticker}
        r["rules"] = [{k: x[k] for k in ("rule_id", "name", "status", "severity", "suggested_action", "explanation")}
                      for x in r["rules"]]
    return res


@router.get("/diagnosis/{ticker}")
def diagnosis_ticker(ticker: str, account: str = Query(...), date: str | None = Query(None, pattern=DATE),
                     store=Depends(get_store), factory=Depends(get_deps_factory)) -> dict:
    res = _diagnose(store, account, date, factory)
    row = next((r for r in res["holdings"] if r["ticker"] == ticker.upper()), None)
    if row is None:
        raise HTTPException(404, f"账户 {account} 在 {res['as_of']} 没有持有 {ticker}")
    return {k: v for k, v in res.items() if k != "holdings"} | {"holding": row}
