"""网关的连接层：接收连接、TLS 握手、读请求的时限、并发连接数的上限。设计见 docs/v2/mobile_gateway_d7.md 第 3 节。

D7 起网关直接监听 tailnet 地址、自己终止 TLS 1.3，前面没有 nginx。以前直连 TLS 时把整个监听套接字包成 TLS，
accept() 里就做握手，而 accept() 在 serve_forever 的主线程里、没有超时：一个握手到一半不动的连接会卡住后面所有新连接
（外部评审 20261115 第 5 节第 6 条）。现在：

- 主线程只 accept 明文 TCP，不读不写；
- 并发连接数到上限时，新连接在主线程里立刻关掉：不建线程、不排队；
- 工作线程里才包 TLS 并握手，握手有总时限；失败或超时静默关闭，不打回溯；
- 每个请求从等请求行到读完请求体有总时限，单次读还有空闲时限：慢速读（slowloris）最多占一个名额这么久；
- 写之前把超时恢复成空闲时限，分块发。

装法：ConnectionGuard(ctx, limits).attach(srv)。只设服务器实例上的两个钩子、换处理类，不要求特定的服务器子类，
所以能和别的分支给 ThreadingHTTPServer 加的子类（例如只改 handle_error 的）叠在一起。
"""
from __future__ import annotations

import contextlib
import io
import socket
import ssl
import threading
import time
from dataclasses import dataclass

IDLE_S = 15.0                     # 处理类没有给 timeout 时的单次读写空闲时限（网关的处理类给的是 15）
WRITE_CHUNK = 64 * 1024


@dataclass(frozen=True)
class Limits:
    max_conns: int = 16           # 同时在处理的连接数，含正在握手的。个人用的手机网关，16 足够；满了新连接立刻关
    handshake_s: float = 10.0     # TLS 握手的总时限（CPython 的 do_handshake 按截止时刻计时，不是每读一次重新计）
    request_s: float = 20.0       # 一个请求从等请求行到读完请求体的总时限；保持连接时每个请求重新计时


class _DeadlineReader(io.RawIOBase):
    """读请求用的底层流。每次 recv 最多等“空闲时限”和“到截止还剩多久”中较小的那个；过了截止直接抛 TimeoutError。"""

    def __init__(self, sock, idle: float):
        self.sock, self.idle = sock, idle
        self.deadline: float | None = None

    def readable(self) -> bool:
        return True

    def readinto(self, b) -> int:
        t = self.idle
        if self.deadline is not None:
            left = self.deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("request read deadline")
            t = min(t, left)
        self.sock.settimeout(t)
        return self.sock.recv_into(b)


class _Writer(io.BufferedIOBase):
    """写响应：先把超时恢复成空闲时限（读的截止时刻不管写），再按块发，每块最多等一个空闲时限。"""

    def __init__(self, sock, idle: float):
        self.sock, self.idle = sock, idle

    def writable(self) -> bool:
        return True

    def write(self, b) -> int:
        self.sock.settimeout(self.idle)
        with memoryview(b) as view, view.cast("B") as v:
            for i in range(0, len(v), WRITE_CHUNK):
                self.sock.sendall(v[i:i + WRITE_CHUNK])
            return len(v)


class GuardedHandler:
    """放在网关处理类前面的混入类：握手、读写时限都在工作线程里做。guard 由 ConnectionGuard.attach 设。"""

    guard: ConnectionGuard

    def setup(self):
        g = self.guard
        idle = getattr(self, "timeout", None) or IDLE_S
        self.alive = False
        self._tls = None
        conn = self.request
        conn.settimeout(g.limits.handshake_s)            # 包 TLS 之后的套接字沿用这个超时
        try:
            if g.ctx is not None:
                conn = self._tls = g.ctx.wrap_socket(conn, server_side=True, do_handshake_on_connect=False)
                conn.do_handshake()
            self.alive = True
        except (OSError, ValueError):                   # 握手超时、对端乱发、对端先断了：静默关闭（finish 里关），不打回溯
            pass
        except BaseException:
            self._close_tls()
            raise
        self.connection = conn
        self._reader = _DeadlineReader(conn, idle)
        self.rfile = io.BufferedReader(self._reader)
        self.wfile = _Writer(conn, idle)

    def handle(self):
        if self.alive:
            super().handle()

    def handle_one_request(self):
        self._reader.deadline = time.monotonic() + self.guard.limits.request_s     # 每个请求重新计时
        try:
            super().handle_one_request()
        except (TimeoutError, ConnectionError, ssl.SSLError):     # 读超时、过了截止、对端断开：关连接，不回 408，不打回溯
            self.close_connection = True
        finally:
            self._reader.deadline = None

    def finish(self):
        try:
            if self.alive:
                super().finish()
        finally:
            self._close_tls()

    def _close_tls(self):
        """包过 TLS 的套接字由这里关：包的时候原来的套接字已经交出了文件描述符，服务器的 shutdown_request 关不到它。"""
        if self._tls is not None:
            with contextlib.suppress(OSError):
                self._tls.shutdown(socket.SHUT_WR)          # 与 socketserver 关明文连接的做法相同
            self._tls.close()


class ConnectionGuard:
    """并发连接数的上限和名额的归还。admit 在主线程里、建工作线程之前调用；shutdown_request 时归还。"""

    def __init__(self, ctx: ssl.SSLContext | None, limits: Limits | None = None):
        self.ctx, self.limits = ctx, limits or Limits()
        self._lock = threading.Lock()
        self._live: set = set()
        self.refused = 0

    @property
    def active(self) -> int:
        with self._lock:
            return len(self._live)

    def admit(self, request, client_address) -> bool:
        """满了返回 False：socketserver 随即在主线程里关掉这个连接（shutdown_request），不建线程、不排队。"""
        with self._lock:
            if len(self._live) >= self.limits.max_conns:
                self.refused += 1
                return False
            self._live.add(request)
            return True

    def release(self, request) -> None:
        with self._lock:
            self._live.discard(request)               # 只归还放进来过的；被拒的连接本来就不在里面

    def attach(self, srv):
        """装到一个 ThreadingHTTPServer（或它的子类）的实例上，返回同一个实例。"""
        base_shutdown = srv.shutdown_request

        def shutdown_request(request):
            try:
                base_shutdown(request)
            finally:
                self.release(request)

        base = srv.RequestHandlerClass
        srv.verify_request = self.admit
        srv.shutdown_request = shutdown_request
        srv.RequestHandlerClass = type(f"Guarded{base.__name__}", (GuardedHandler, base), {"guard": self})
        srv.guard = self
        return srv


__all__ = ["ConnectionGuard", "GuardedHandler", "Limits"]
