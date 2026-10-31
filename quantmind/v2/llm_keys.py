"""quantmind.v2.llm_keys — 外部模型密钥的运行时读取（U9）.

规则（用户 10-31）：
- 只允许读 `GLM_API_KEY` 与 `CLAUDE_API_KEY`；**不读 `ANTHROPIC_API_KEY`**（它会影响 Claude Code 自身的计费），读其他名字一律拒绝；
- 只从 **Windows 系统（Machine）级环境变量** 读：WSL 进程看不到它们，运行时经 interop 调 powershell.exe 取。
  powershell 的命令行里只有变量名（`ps` 能看到命令行），值只经子进程的标准输出管道回到本进程；
- 取到的值只留在本进程内存（模块内缓存），不打印、不写任何文件 / 日志 / 缓存 / 账本；
- 失败时的错误信息只写变量名，不带任何输出内容。
- U12（Judge P6.4-U9 N6）：`read_machine_env` 与 `get_key` 都先校验名字——只能由 `[A-Z0-9_]` 组成且在白名单里，
  否则 ValueError，名字不会被拼进 PowerShell 命令；字符不合格的名字不回显（防止误把密钥当名字传进来时被打印）。
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
from collections.abc import Callable

ALLOWED = ("GLM_API_KEY", "CLAUDE_API_KEY")
_NAME_RE = re.compile(r"[A-Z0-9_]+")
POWERSHELL_WSL = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"


class KeyUnavailableError(RuntimeError):
    """读不到密钥（未设置、interop 不可用、超时）。信息里只有变量名。"""


_cache: dict[str, str] = {}
_lock = threading.Lock()


def _powershell() -> str:
    return "powershell.exe" if os.name == "nt" else POWERSHELL_WSL


def check_name(name: str) -> None:
    """名字只能由 A-Z、0-9、_ 组成，且必须在 ALLOWED 里；否则 ValueError。"""
    if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
        raise ValueError("环境变量名只能由 A-Z、0-9、_ 组成，拒绝读取（名字不回显）")
    if name not in ALLOWED:
        raise ValueError(f"不允许读取环境变量 {name}（只允许 {', '.join(ALLOWED)}）")


def read_machine_env(name: str) -> str:
    """Windows 系统级环境变量（经 interop）。名字不合格时 ValueError（不调用 powershell）；
    读取失败返回空串，不把输出写进异常。"""
    check_name(name)
    cmd = [_powershell(), "-NoProfile", "-NonInteractive", "-Command",
           f"[Environment]::GetEnvironmentVariable('{name}','Machine')"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return (r.stdout or "").strip() if r.returncode == 0 else ""


def get_key(name: str, *, reader: Callable[[str], str] | None = None) -> str:
    """返回密钥（只在内存里）。reader：测试注入用（默认读 Windows 系统环境变量）。"""
    check_name(name)
    with _lock:
        if name in _cache:
            return _cache[name]
        v = (reader or read_machine_env)(name)
        if not v:
            raise KeyUnavailableError(f"{name} 读不到：需要在 Windows 系统（Machine）环境变量里设置，并能从 WSL 调用 powershell.exe")
        _cache[name] = v
        return v


def forget(name: str | None = None) -> None:
    """清掉内存缓存（测试用）。"""
    with _lock:
        if name is None:
            _cache.clear()
        else:
            _cache.pop(name, None)


def key_fn(name: str, *, reader: Callable[[str], str] | None = None) -> Callable[[], str]:
    """给 harness.llm.ExternalLLM 的 key_fn：调用时才读（不调用就不读）。"""
    return lambda: get_key(name, reader=reader)
