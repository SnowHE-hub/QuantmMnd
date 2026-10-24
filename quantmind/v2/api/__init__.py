"""V2 接口挂载点：quantmind/v2/api/ 下每个模块文件暴露一个 FastAPI `router`，这里统一挂到 api_server 的 app 上.

每个子代理只写自己的 <模块>.py，不改这个文件和 api_server.py（避免并行修改冲突）。
某个模块导入失败时只记录错误、不影响其他接口（/api/v2/health 可以看到哪些模块挂上了）。
"""
from __future__ import annotations

import importlib
import pkgutil
import traceback

MOUNTED: dict[str, str] = {}


def mount(app) -> dict[str, str]:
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
            app.include_router(router)
            MOUNTED[m.name] = "ok"
        except Exception:  # noqa: BLE001
            MOUNTED[m.name] = "error: " + traceback.format_exc(limit=2)[-400:]
    health = APIRouter()

    @health.get("/api/v2/health")
    def v2_health() -> dict:
        return {"mounted": MOUNTED}
    app.include_router(health)
    return MOUNTED
