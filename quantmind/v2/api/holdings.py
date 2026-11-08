"""quantmind.v2.api.holdings — 个人持仓账本与诊断接口（/api/v2/holdings/*，Beta）.

隐私与安全（两层）：
- 写请求的集中防护由 quantmind/v2/api/__init__.py 的 local_write_guard 统一注入（主控维护，Judge P0.1 S3）：
  非 GET 必须带 X-QM-Local: 1、Origin 只允许本机前端端口、客户端必须是本机；Host 由 api_server 的 TrustedHostMiddleware 限制。
- 本模块另加（个人数据的读也要保护，集中防护只管写）：全部接口（含 GET）只接受本机客户端（127.0.0.1 / ::1，测试客户端
  testclient），带 X-Forwarded-For / X-Real-IP / Forwarded 头的，转发链里也必须全是本机；写接口只收 application/json
  （CSV 导入放在 JSON 的 csv 字段里）。注意：经本机反向代理转发、且代理不加转发头的请求会被视为本机。
- 输入校验在 holdings.store（代码格式与代码表、申报单位、交易日、价格、T+1 与超卖），错误一次全部返回（422）；
- 不写日志、不把请求体或持仓内容打进日志；持仓数据不发给任何外部模型（tests/v2/test_holdings_privacy.py）。
  uvicorn 的访问日志（api_server 的 log_level=info）会记请求行：本模块给 uvicorn.access 加一个过滤器，把
  /api/v2/holdings 下的查询参数（account= 等）和路径里的账户名 / 股票代码换成 ***（不改 api_server.py）。
数据库：环境变量 QM_V2_HOLDINGS_DB，默认 ~/.local/share/quantmind/personal/holdings.sqlite（在所有 git 仓库之外）。
只有 POST（新建）会在库不存在时建库；GET / PUT / DELETE 用只读打开：库不存在时列表返回空（响应头
X-QM-Holdings-DB: absent），针对具体账户 / 记录的返回 404 并说明"本机持仓库尚未创建"；/meta 不打开账本。
行情用进程内缓存的 holdings.prices.market_prices()（价格面板变了才重建）。
响应一律 Cache-Control: no-store（NoStoreRoute，U14）：成功、HTTPException、校验失败的 422 都算；助手接口 api/assistant.py 用同一个路由类。
未捕获异常的 500 由外层中间件生成，不经过路由类，不带这个头（响应体只有 Internal Server Error，不含私密数据）。
"""
from __future__ import annotations

import ipaddress
import logging
import re
import sqlite3

import pandas as pd
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.routing import APIRoute

from quantmind.v2.decision_ledger.views import stamp
from quantmind.v2.exits.schema import clean
from quantmind.v2.holdings.store import (
    CSV_KINDS,
    SCHEMA_VERSION,
    STYLES,
    NotFoundError,
    ValidationError,
    db_path,
    parse_date,
)

DATE = r"^\d{4}-\d{2}-\d{2}$"
LOCAL_NAMES = {"localhost", "testclient", "testserver"}
NO_DB = "本机持仓库尚未创建（还没有新建过账户）"
_PRIVATE_SEG = re.compile(r"^(/api/v2/holdings/(?:accounts|diagnosis))/[^/?]+")


PRIVATE_PREFIXES = ("/api/v2/holdings", "/api/v2/postmarket", "/api/v2/assistant")    # 查询参数可能带账户名


def redact_path(p: str) -> str:
    """访问日志里的请求路径脱敏：去掉查询参数（account= 等），路径里的账户名 / 股票代码换成 ***。其他路径原样返回。"""
    if not p.startswith(PRIVATE_PREFIXES):
        return p
    base, sep, _ = p.partition("?")
    return _PRIVATE_SEG.sub(r"\1/***", base) + ("?***" if sep else "")


class _RedactAccessLog(logging.Filter):
    """uvicorn.access 的记录格式是 '%s - "%s %s HTTP/%s" %d'，第 3 个参数是带查询串的路径。只改写，不额外记录任何东西。"""

    def filter(self, record: logging.LogRecord) -> bool:
        a = record.args
        if isinstance(a, tuple) and len(a) >= 3 and isinstance(a[2], str):
            record.args = (*a[:2], redact_path(a[2]), *a[3:])
        return True


_ACCESS = logging.getLogger("uvicorn.access")
if not any(isinstance(f, _RedactAccessLog) for f in _ACCESS.filters):
    _ACCESS.addFilter(_RedactAccessLog())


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
    """读写都要求本机客户端（个人数据）；X-QM-Local / Origin / Host 由集中防护与 TrustedHost 负责。"""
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


def require_json(request: Request) -> None:
    ct = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    if ct != "application/json":
        raise HTTPException(415, "写接口只接受 application/json")


NO_STORE = {"Cache-Control": "no-store"}


class NoStoreRoute(APIRoute):
    """路由的每一个响应都带 Cache-Control: no-store（U14，Judge P5.1-S2 §7.1 / P4.3-F4 §8.1）：成功的、HTTPException 的
    （含依赖里抛的 403 / 415）、请求体校验失败的 422 都算——个人持仓、本金、助手的持仓诊断不进浏览器或代理的缓存。
    放在路由层，错误响应也不漏。未捕获异常的 500 不经过这里（见模块说明）。"""

    def private(self, request: Request) -> bool:
        """这个请求的响应是否要 no-store；本类全部都要。"""
        return True

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def no_store(request: Request):
            if not self.private(request):
                return await handler(request)
            try:
                resp = await handler(request)
            except HTTPException as e:
                e.headers = {**(e.headers or {}), **NO_STORE}
                raise
            except RequestValidationError as e:
                return JSONResponse(status_code=422, content={"detail": jsonable_encoder(e.errors())}, headers=NO_STORE)
            resp.headers.update(NO_STORE)
            return resp
        return no_store


class AccountNoStoreRoute(NoStoreRoute):
    """公开与个人共用的接口（盘后、盘前）：请求带 account 或本金头 X-QM-Capital 时，响应（含错误）no-store；不带时是公开数据，响应头不变。"""

    def private(self, request: Request) -> bool:
        return "account" in request.query_params or "x-qm-capital" in request.headers


router = APIRouter(prefix="/api/v2/holdings", tags=["v2-holdings"], dependencies=[Depends(require_local)], route_class=NoStoreRoute)
W = [Depends(require_json)]


# ---------------------------------------------------------------------------- 依赖（测试里用 dependency_overrides 替换）
def get_store():
    """新建用（POST）：库不存在就建。带行情：录入的买卖价格不在当天最低～最高价之间时给出提示。"""
    from quantmind.v2.holdings.store import HoldingsStore
    return HoldingsStore(prices=get_prices())


def get_store_ro():
    """查询 / 修改 / 删除用：只打开已有的库，库不存在返回 None（不在默认路径建空库）。"""
    from quantmind.v2.holdings.store import HoldingsStore
    if not db_path().exists():                     # 先查文件：库不存在时也不加载行情
        return None
    return HoldingsStore(prices=get_prices())


def get_prices():
    from quantmind.v2.holdings.prices import market_prices
    return market_prices()


def get_deps_factory():
    from quantmind.v2.exits.context import Deps
    return Deps.default


def _call(fn, *a, **k):
    try:
        return clean(fn(*a, **k))
    except ValidationError as e:
        raise HTTPException(422, {"errors": e.errors}) from None
    except NotFoundError as e:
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
    d = parse_date(date) if date else ref.today
    if d is None:
        raise HTTPException(422, {"errors": [{"field": "date", "msg": f"{date} 不是合法日期（YYYY-MM-DD）"}]})
    if d > ref.today:
        raise HTTPException(422, {"errors": [{"field": "date", "msg": f"{d.date()} 晚于今天"}]})
    return ref.prev_trading_day(d) if not ref.is_trading_day(d) else d


def _exists(store):
    """针对具体账户 / 记录的只读与修改接口：库不存在就 404 并说明。"""
    if store is None:
        raise HTTPException(404, NO_DB)
    return store


def _empty(response: Response) -> list:
    response.headers["X-QM-Holdings-DB"] = "absent"
    return []


ACCOUNT_F = ("name", "style_preference", "capital", "boards", "note")
LOT_F = ("ticker", "buy_date", "shares", "price", "fees", "origin", "rationale", "tags", "note")
LOT_U = ("buy_date", "shares", "price", "fees", "rationale", "tags", "note")
TXN_F = ("type", "ticker", "trade_date", "shares", "price", "fees", "note", "rationale", "tags")
TXN_U = ("trade_date", "price", "shares", "fees", "note")
WATCH_F = ("ticker", "kind", "sim_shares", "sim_price", "sim_date", "rationale", "tags")
WATCH_U = ("sim_shares", "sim_price", "sim_date", "rationale", "tags")


# ---------------------------------------------------------------------------- 元信息与账户
@router.get("/meta")
def meta() -> dict:
    """不打开账本（不建库）：库存在时只读 PRAGMA user_version。"""
    from quantmind.v2.exits.config import load_config
    p = db_path()
    ver = None
    if p.exists():
        con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        try:
            ver = con.execute("PRAGMA user_version").fetchone()[0]
        finally:
            con.close()
    return {"schema_version": SCHEMA_VERSION, "db_exists": p.exists(), "db_version": ver,
            "note": None if p.exists() else NO_DB + "；第一次新建账户时创建", "styles": list(STYLES),
            "csv_kinds": list(CSV_KINDS), "rules_version": load_config().get("version"),
            "privacy": "数据只存本机 SQLite，不进 git、不发给任何外部模型；接口只接受本机请求"}


@router.get("/accounts")
def accounts(response: Response, store=Depends(get_store_ro)) -> list[dict]:
    return _empty(response) if store is None else _call(store.list_accounts)


@router.post("/accounts", dependencies=W, status_code=201)
def create_account(body: dict = Body(...), store=Depends(get_store)) -> dict:
    # 必填字段缺失时按 None 传给 store：与其他字段的错误一起以 422 一次返回（不是缺参数的 TypeError → 500）
    return _call(store.create_account, **({"name": None, "style_preference": None} | _only(body, ACCOUNT_F)))


@router.get("/accounts/{account}")
def get_account(account: str, store=Depends(get_store_ro)) -> dict:
    return _call(_exists(store).get_account, account)


@router.put("/accounts/{account}", dependencies=W)
def update_account(account: str, body: dict = Body(...), store=Depends(get_store_ro)) -> dict:
    return _call(_exists(store).update_account, account, **_only(body, ACCOUNT_F))


@router.delete("/accounts/{account}")
def delete_account(account: str, confirm: bool = Query(False), store=Depends(get_store_ro)) -> dict:
    if not confirm:
        raise HTTPException(422, {"errors": [{"field": "confirm", "msg": "删除账户会连带删除它的全部批次、流水和关注，需 confirm=true"}]})
    return _call(_exists(store).delete_account, account)


# ---------------------------------------------------------------------------- 持仓批次
@router.get("/lots")
def lots(account: str = Query(...), store=Depends(get_store_ro)) -> list[dict]:
    return _call(_exists(store).list_lots, account)


@router.post("/lots", dependencies=W, status_code=201)
def add_lot(account: str = Query(...), body: dict = Body(...), store=Depends(get_store)) -> dict:
    return _call(store.add_lot, account, **_only(body, LOT_F))


@router.get("/lots/{lot_id}")
def get_lot(lot_id: int, store=Depends(get_store_ro)) -> dict:
    return _call(_exists(store).get_lot, lot_id)


@router.put("/lots/{lot_id}", dependencies=W)
def update_lot(lot_id: int, body: dict = Body(...), store=Depends(get_store_ro)) -> dict:
    return _call(_exists(store).update_lot, lot_id, **_only(body, LOT_U))


@router.delete("/lots/{lot_id}")
def delete_lot(lot_id: int, store=Depends(get_store_ro)) -> dict:
    return _call(_exists(store).delete_lot, lot_id)


# ---------------------------------------------------------------------------- 交易流水
@router.get("/transactions")
def transactions(account: str = Query(...), ticker: str | None = Query(None), store=Depends(get_store_ro)) -> list[dict]:
    return _call(_exists(store).list_transactions, account, ticker)


@router.post("/transactions", dependencies=W, status_code=201)
def add_transaction(account: str = Query(...), body: dict = Body(...), store=Depends(get_store)) -> dict:
    return _call(store.add_transaction, account, **_only(body, TXN_F))


@router.put("/transactions/{txn_id}", dependencies=W)
def update_transaction(txn_id: int, body: dict = Body(...), store=Depends(get_store_ro)) -> dict:
    return _call(_exists(store).update_transaction, txn_id, **_only(body, TXN_U))


@router.delete("/transactions/{txn_id}")
def delete_transaction(txn_id: int, store=Depends(get_store_ro)) -> dict:
    return _call(_exists(store).delete_transaction, txn_id)


# ---------------------------------------------------------------------------- 关注 / 模拟持仓
@router.get("/watchlist")
def watchlist(account: str = Query(...), store=Depends(get_store_ro)) -> list[dict]:
    return _call(_exists(store).list_watch, account)


@router.post("/watchlist", dependencies=W, status_code=201)
def add_watch(account: str = Query(...), body: dict = Body(...), store=Depends(get_store)) -> dict:
    return _call(store.add_watch, account, **_only(body, WATCH_F))


@router.put("/watchlist/{watch_id}", dependencies=W)
def update_watch(watch_id: int, body: dict = Body(...), store=Depends(get_store_ro)) -> dict:
    return _call(_exists(store).update_watch, watch_id, **_only(body, WATCH_U))


@router.delete("/watchlist/{watch_id}")
def delete_watch(watch_id: int, store=Depends(get_store_ro)) -> dict:
    return _call(_exists(store).delete_watch, watch_id)


# ---------------------------------------------------------------------------- 估值、CSV
@router.get("/valuation")
def valuation(account: str = Query(...), date: str | None = Query(None, pattern=DATE), store=Depends(get_store_ro),
              prices=Depends(get_prices)) -> dict:
    s = _exists(store)
    return _call(s.valuation, account, _as_of(s, date), prices)


@router.get("/export", response_class=PlainTextResponse)
def export_csv(account: str = Query(...), kind: str = Query("lots"), store=Depends(get_store_ro)):
    txt = _call(_exists(store).export_csv, account, kind)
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
    s = _exists(store)
    acct = _call(s.get_account, account)
    cfg = load_config(style=acct["style_preference"])
    return _call(diagnose_account, s, account, _as_of(s, date), deps=factory(cfg, ref=s.ref), cfg=cfg)


@router.get("/diagnosis")
def diagnosis(account: str = Query(...), date: str | None = Query(None, pattern=DATE), store=Depends(get_store_ro),
              factory=Depends(get_deps_factory)) -> dict:
    res = _diagnose(store, account, date, factory)
    for r in res["holdings"]:                       # 列表页不带逐条规则的全部数值，明细见 /diagnosis/{ticker}
        r["rules"] = [{k: x[k] for k in ("rule_id", "name", "status", "severity", "suggested_action", "explanation")}
                      for x in r["rules"]]
    return stamp("diagnosis", res["as_of"], res, res["holdings"]) if res["holdings"] else res     # 无持仓不记，三个页面一致


@router.get("/diagnosis/{ticker}")
def diagnosis_ticker(ticker: str, account: str = Query(...), date: str | None = Query(None, pattern=DATE),
                     store=Depends(get_store_ro), factory=Depends(get_deps_factory)) -> dict:
    res = _diagnose(store, account, date, factory)
    row = next((r for r in res["holdings"] if r["ticker"] == ticker.upper()), None)
    if row is None:
        raise HTTPException(404, f"账户 {account} 在 {res['as_of']} 没有持有 {ticker}")
    return stamp("diagnosis_ticker", res["as_of"], {k: v for k, v in res.items() if k != "holdings"} | {"holding": row}, [row])
