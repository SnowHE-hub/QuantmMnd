"""进程仍可转储时，个人持仓的路由不提供服务（docs/v2/nodump_desktop_api.md 第 4、9 节）.

桌面接口 8780 的进程里有个人持仓库的全部内容。入口 main() 第一行调用 nodump.harden() 关掉内存转储；
关不掉（prctl 失败，或者设了 QM_NODUMP=0）时，公开数据的路由照常，个人持仓的路由回 503：与手机网关“关不掉转储就不发金额”一致。

这道闸由 quantmind/v2/api/__init__.py 的 include() 统一注入到每个 V2 路由，各模块不用管。判断每次请求现查，不用启动时记下的值。

默认关闭（第 9.2 节）：进程可转储就拦，不管它是不是经入口启动的——uvicorn 模块:app、python -c 导入 app 这类没有经过 main() 的进程同样拦。
唯一的例外是进程内显式放行，而且只对没有任何入口调用过 harden 的进程有效；放行只有两处：tests/conftest.py 的夹具（pytest 进程自己不能变成不可转储）
和 frontend/scripts/assistant_mock_backend.py（先检查：只接受合成库——库文件在临时目录 tempfile.gettempdir() 之下，并且带
quantmind/v2/holdings/synthetic.py 写入的合成库标记；两条有一条不满足就退出、不放行、不建 sqlite 连接（位置不对时文件完全不碰，标记只读 100 字节的库头），见 docs/v2/nodump_desktop_api.md 第 11 节）。开关只是本模块的一个变量：没有环境变量、命令行参数、配置项能动它，
生产代码里不许出现它的名字（tests/v2/test_nodump_gate.py 扫整个工作树）。
"""
from __future__ import annotations

from quantmind.common import nodump

HOLDINGS = "/api/v2/holdings"
META = HOLDINGS + "/meta"                              # 不打开账本，前端靠它知道接口在不在：不拦
ASK = "/api/v2/assistant/ask"                          # engine.ask 对每一次提问都先打开持仓库做隐私检查：一律算个人请求，不看请求体
CAPITAL_HEADER = "x-qm-capital"
REFUSED = ("这个进程没能关掉内存转储，个人持仓的接口暂不提供；公开数据的接口照常。"
           "请用 python -m quantmind.line_a.api_server 重新启动，/api/health 里 core_dumps 是 off 才算好")
REFUSED_NO_ENTRY = ("这个进程不是经入口启动的，内存转储没有关掉，个人持仓的接口不提供；公开数据的接口照常。"
                    "请用 python -m quantmind.line_a.api_server 启动，/api/health 里 core_dumps 是 off 才算好")
_ALLOW_DUMPABLE = False


def allow_dumpable() -> None:
    """只给测试夹具和替身后端用：这个进程可转储也提供个人持仓路由（它们用的是假库）。入口调用过 harden 之后不起作用。"""
    global _ALLOW_DUMPABLE
    _ALLOW_DUMPABLE = True


def blocked() -> bool:
    """这个进程现在可转储，而且没有被放行。入口调用过 harden 的进程（生产启动路径）不看放行开关：可转储就拦。"""
    if nodump.is_off():
        return False
    return nodump.attempted() is not None or not _ALLOW_DUMPABLE


def refusal() -> str:
    """拒绝时的正文：固定的两句话之一，不带任何数据。"""
    return REFUSED_NO_ENTRY if nodump.attempted() is None else REFUSED


def is_personal(path: str, query_keys=(), header_keys=()) -> bool:
    """这个请求会不会读个人持仓或本金。

    1. /api/v2/holdings 之下的全部请求（/meta 除外）；
    2. 助手提问（/api/v2/assistant/ask），不管请求体里写了什么；
    3. 查询参数里有 account，或者请求头里有 X-QM-Capital（盘前、盘后带账户或本金的那种，与 AccountNoStoreRoute 的判断相同）。
    """
    if path == HOLDINGS or path.startswith(HOLDINGS + "/"):
        return path != META
    if path == ASK or path.startswith(ASK + "/"):
        return True
    return "account" in query_keys or CAPITAL_HEADER in header_keys


async def gate(request) -> None:
    """FastAPI 依赖：进程仍可转储而请求要读个人持仓时回 503（no-store，正文是固定的一句话）。先于处理函数和它自己的依赖执行。"""
    from fastapi import HTTPException
    if blocked() and is_personal(request.url.path, request.query_params.keys(), request.headers.keys()):
        raise HTTPException(503, refusal(), headers={"Cache-Control": "no-store"})
