"""quantmind.v2.api.assistant — 个人 Agent 助手接口（S1，Beta）.

- POST /api/v2/assistant/ask     body {"question": str, "tickers": [str]?, "as_of": "YYYY-MM-DD"?, "include_holdings": bool?,
                                       "account": str?}
- GET  /api/v2/assistant/budget  当天（北京时间）已用的估算费用、日上限、单次上限
写请求的防护由 quantmind/v2/api/__init__.py 统一注入（mount → include：X-QM-Local: 1、本机前端 Origin、本机客户端）；
本模块另要求 JSON、拒绝未知字段，并且读写都只接受本机客户端（与持仓接口同一个检查）。
错误如实返回：输入 / 隐私检查不通过 422，预算用完 429，模型服务出错或网络（含证书校验失败）502，没有密钥 503；
本次提问中途超预算或超时会返回 200 且 status = budget，附已花费用。
响应一律 Cache-Control: no-store（holdings.NoStoreRoute，U14；未捕获异常的 500 除外，见 holdings 模块说明）。
"""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException

from quantmind.v2.api.holdings import NoStoreRoute, _only, require_json, require_local
from quantmind.v2.holdings.store import parse_date

# 响应（200 / 4xx / 本模块抛的 5xx）Cache-Control: no-store（U14，Judge P5.1-S2 §7.1）：/ask 勾选本机持仓诊断时带股数与成本
router = APIRouter(prefix="/api/v2/assistant", tags=["v2-assistant"], dependencies=[Depends(require_local)], route_class=NoStoreRoute)
ASK_F = ("question", "tickers", "as_of", "include_holdings", "account")


def get_deps():
    """真实依赖：代码表 / 日历、公开数据工具、本机持仓库（只读打开）；测试里用 dependency_overrides 替换。"""
    from quantmind.v2.assistant.engine import AskDeps, load_cfg
    from quantmind.v2.holdings.refdata import load_refdata
    from quantmind.v2.holdings.store import HoldingsStore
    return AskDeps(cfg=load_cfg(), ref=load_refdata(), store_fn=HoldingsStore.open_existing)


@router.post("/ask", dependencies=[Depends(require_json)])
def ask(body: dict = Body(...), deps=Depends(get_deps)) -> dict:
    from quantmind.v2.assistant.engine import AskRefusedError
    from quantmind.v2.assistant.engine import ask as run
    b = _only(body, ASK_F)
    errs = []
    q = b.get("question")
    if not isinstance(q, str):
        errs.append({"field": "question", "msg": "应为字符串"})
    tk = b.get("tickers")
    if tk is not None and (not isinstance(tk, list) or not all(isinstance(x, str) for x in tk)):
        errs.append({"field": "tickers", "msg": "应为股票代码字符串列表"})
    if b.get("as_of") is not None and parse_date(b["as_of"]) is None:
        errs.append({"field": "as_of", "msg": "日期应为合法的 YYYY-MM-DD"})
    if not isinstance(b.get("include_holdings", False), bool):
        errs.append({"field": "include_holdings", "msg": "应为 true / false"})
    if b.get("account") is not None and not isinstance(b["account"], str):
        errs.append({"field": "account", "msg": "应为字符串"})
    if errs:
        raise HTTPException(422, {"errors": errs})
    try:
        res = run(q, deps, tickers=tk, as_of=b.get("as_of"), include_holdings=bool(b.get("include_holdings", False)),
                  account=b.get("account"))
    except AskRefusedError as e:
        raise HTTPException(e.code, {"errors": [{"field": "question" if e.code == 422 else "budget", "msg": m}
                                                for m in e.reasons]}) from None
    except RuntimeError as e:
        msg = str(e)
        if "is not set" in msg:
            raise HTTPException(503, "没有配置模型密钥（DEEPSEEK_API_KEY），助手不可用") from None
        raise HTTPException(502, f"模型服务出错：{msg[:300]}") from None
    except Exception as e:                            # 网络错误（httpx 的连接 / 读超时等，重试后仍失败）
        if type(e).__module__.split(".")[0] in ("httpx", "httpcore") or isinstance(e, OSError):
            raise HTTPException(502, f"网络错误：{type(e).__name__}: {str(e)[:200]}") from None
        raise
    if res["status"] == "network_error":              # 证书校验失败（密钥没有发出）
        raise HTTPException(502, res["error"])
    return res


@router.get("/budget")
def budget() -> dict:
    from quantmind.v2.assistant.engine import budget_status, load_cfg
    return budget_status(load_cfg())
