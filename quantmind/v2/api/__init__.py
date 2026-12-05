"""V2 接口挂载点：quantmind/v2/api/ 下每个模块文件暴露一个 FastAPI `router`，这里统一挂到 api_server 的 app 上.

每个子代理只写自己的 <模块>.py，不改这个文件和 api_server.py（避免并行修改冲突）。
某个模块导入失败时只记录错误、不影响其他接口（/api/v2/health 可以看到哪些模块挂上了）。

写请求的集中防护（Judge P0.1 S3，所有 V2 router 统一注入，模块自己不用管）：
1. 非 GET / HEAD / OPTIONS 的请求必须带请求头 `X-QM-Local: 1`。浏览器里别的网站发不出带自定义头的跨站请求
   （会先预检，而 CORS 只允许本机前端），所以表单 / 简单请求式的 CSRF 被挡住；前端的写请求要带上这个头。
2. 有 Origin 时必须是本机前端（localhost / 127.0.0.1 的 5173 或 5180–5189 开发端口）。
3. 客户端地址必须是本机（127.0.0.1 / ::1；测试客户端 testclient）。
4. Host 头由 api_server 的 TrustedHostMiddleware 限制为 127.0.0.1 / localhost（防 DNS 重绑定）。
5. 模块的路由必须以 /api/v2/ 开头，否则拒绝挂载；mount 可重复调用（只挂一次）。
6. 进程仍可转储（没能关掉内存转储，或者根本没有经入口启动）时，个人持仓的路由和助手提问回 503，其他路由照常（quantmind/v2/nodump_gate.py）。
"""
from __future__ import annotations

import importlib
import pkgutil
import re
import traceback

# Request 必须在模块顶层导入：本文件用了 `from __future__ import annotations`，注解是字符串，
# FastAPI 按模块全局变量解析；放在函数里导入会被当成必填查询参数，所有挂载的路由都返回 422（Beta 10-25 发现）。
from fastapi import Depends, Request

from quantmind.v2 import nodump_gate

MOUNTED: dict[str, str] = {}
_DONE = False
LOCAL_CLIENTS = {"127.0.0.1", "::1", "testclient"}
ORIGIN_OK = re.compile(r"^http://(localhost|127\.0\.0\.1):(5173|518\d)$")


def local_write_guard(request) -> None:
    from fastapi import HTTPException
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    if request.headers.get("x-qm-local") != "1":
        raise HTTPException(403, "write requests must carry X-QM-Local: 1")
    origin = request.headers.get("origin")
    if origin and not ORIGIN_OK.match(origin):
        raise HTTPException(403, "origin not allowed")
    host = request.client.host if request.client else ""
    if host not in LOCAL_CLIENTS:
        raise HTTPException(403, "local requests only")


def _guard(request: Request) -> None:
    local_write_guard(request)


async def _nodump_gate(request: Request) -> None:
    """进程仍可转储时，个人持仓的路由和助手提问回 503；其他路由照常（docs/v2/nodump_desktop_api.md 第 4、9 节）。"""
    await nodump_gate.gate(request)


def include(app, router) -> None:
    """把一个 V2 router 挂到 app 上并注入写请求防护（mount 和测试共用同一条路径）."""
    app.include_router(router, dependencies=[Depends(_guard), Depends(_nodump_gate)])


def mount(app) -> dict[str, str]:
    global _DONE
    if _DONE:
        return MOUNTED
    from fastapi import APIRouter

    for m in pkgutil.iter_modules(__path__):
        if m.name.startswith("_"):
            continue
        try:
            mod = importlib.import_module(f"{__name__}.{m.name}")
            router = getattr(mod, "router", None)
            if router is None:
                MOUNTED[m.name] = "no router"
                continue
            bad = [r.path for r in router.routes if not str(getattr(r, "path", "")).startswith("/api/v2/")]
            if bad:
                MOUNTED[m.name] = f"rejected: routes outside /api/v2/: {bad[:3]}"
                continue
            include(app, router)
            MOUNTED[m.name] = "ok"
        except Exception:  # noqa: BLE001
            MOUNTED[m.name] = "error: " + traceback.format_exc(limit=2)[-400:]
    health = APIRouter()

    @health.get("/api/v2/health")
    def v2_health() -> dict:
        return {"mounted": MOUNTED}
    app.include_router(health)
    _DONE = True
    return MOUNTED
