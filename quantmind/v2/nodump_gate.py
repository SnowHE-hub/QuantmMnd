"""进程仍可转储时，个人持仓的路由不提供服务（docs/v2/nodump_desktop_api.md 第 4 节）.

桌面接口 8780 的进程里有个人持仓库的全部内容。入口 main() 第一行调用 nodump.harden() 关掉内存转储；
关不掉（prctl 失败，或者设了 QM_NODUMP=0）时，公开数据的路由照常，个人持仓的路由回 503：与手机网关“关不掉转储就不发金额”一致。

这道闸由 quantmind/v2/api/__init__.py 的 include() 统一注入到每个 V2 路由，各模块不用管。判断每次请求现查，不用启动时记下的值。
没有经过入口的进程（测试里直接用 app）attempted() 是 None，这道闸不起作用。
"""
from __future__ import annotations

from quantmind.common import nodump

HOLDINGS = "/api/v2/holdings"
META = HOLDINGS + "/meta"                              # 不打开账本，前端靠它知道接口在不在：不拦
ASK = "/api/v2/assistant/ask"
CAPITAL_HEADER = "x-qm-capital"
REFUSED = ("这个进程没能关掉内存转储，个人持仓的接口暂不提供；公开数据的接口照常。"
           "请用 python -m quantmind.line_a.api_server 重新启动，/api/health 里 core_dumps 是 off 才算好")


def blocked() -> bool:
    """这个进程经入口启动（调用过 harden），而现在仍可转储。"""
    return nodump.attempted() is not None and not nodump.is_off()


def asks_for_holdings(body) -> bool:
    """助手提问的请求体要不要读个人持仓。"""
    b = body if isinstance(body, dict) else {}
    return b.get("include_holdings") is True or b.get("account") is not None


def is_personal(path: str, query_keys=(), header_keys=(), body_flags: bool = False) -> bool:
    """这个请求会不会读个人持仓或本金。

    1. /api/v2/holdings 之下的全部请求（/meta 除外）；
    2. 查询参数里有 account，或者请求头里有 X-QM-Capital（盘前、盘后带账户或本金的那种，与 AccountNoStoreRoute 的判断相同）；
    3. 助手提问，请求体要读持仓。
    """
    if path == HOLDINGS or path.startswith(HOLDINGS + "/"):
        return path != META
    if "account" in query_keys or CAPITAL_HEADER in header_keys:
        return True
    return path == ASK and bool(body_flags)


async def gate(request) -> None:
    """FastAPI 依赖：进程仍可转储而请求要读个人持仓时回 503（no-store，正文是固定的一句话）。"""
    from fastapi import HTTPException
    path = request.url.path
    flags = False
    if blocked() and path == ASK and request.method == "POST":
        try:
            flags = asks_for_holdings(await request.json())
        except Exception:  # noqa: BLE001  请求体读不出来：按要读持仓算
            flags = True
    if blocked() and is_personal(path, request.query_params.keys(), request.headers.keys(), flags):
        raise HTTPException(503, REFUSED, headers={"Cache-Control": "no-store"})
