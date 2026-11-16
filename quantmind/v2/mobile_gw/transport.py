"""网关的连接层：接收连接、TLS 握手、读请求的时限、并发连接数的上限。设计见 docs/v2/mobile_gateway_d7.md 第 3 节。

D7 起网关直接监听 tailnet 地址、自己终止 TLS 1.3，前面没有 nginx。以前直连 TLS 时把整个监听套接字包成 TLS，
accept() 里就做握手，而 accept() 在 serve_forever 的主线程里、没有超时：一个握手到一半不动的连接会卡住后面所有新连接
（外部评审 20261115 第 5 节第 6 条）。现在：

- 主线程只 accept 明文 TCP，不读不写；
- 并发连接数到上限时，新连接在主线程里立刻关掉：不建线程、不排队；
- 工作线程里才包 TLS 并握手，握手有总时限；失败或超时静默关闭，不打回溯；
- 每个请求从等请求行到读完请求体有总时限，单次读还有空闲时限：慢速读（slowloris）最多占一个名额这么久；
- 写响应分块发，每块有空闲时限，整个响应还有总时限（涓流地读也不能一直占着名额）；大响应的总时限按字节数放宽。

装法：ConnectionGuard(ctx, limits).attach(srv)。只设服务器实例上的两个钩子、换处理类，不要求特定的服务器子类，
所以能和别的分支给 ThreadingHTTPServer 加的子类（例如只改 handle_error 的）叠在一起。
"""
from __future__ import annotations

import contextlib
import io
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
    response_s: float = 60.0      # 一个响应从第一次写到写完的总时限：客户端涓流地读也不能无限占着名额（Judge GW-D7 P3-4）
    response_bps: float = 32 * 1024   # 大响应按字节数放宽：总时限 = max(response_s, 字节数 ÷ response_bps)。约 1.9 MB 以内都是 60 秒；
    #                                   再大就按“最慢每秒 32 KiB”算（慢速移动网络约 100 KB/s 的三分之一），6 MB 是 188 秒
    response_max_s: float = 600.0     # 按字节数放宽也有上限：再大的响应一个名额最多占这么久（约 18.75 MB 起就是它；Judge 复核 406d6ac 的 P3-a）
    backlog: int = 32             # 监听队列（socketserver 缺省只有 5）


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
    """写响应。按块发，每块最多等“空闲时限”和“到这个响应的截止还剩多久”中较小的那个：读请求的截止时刻不管写。
    截止从这个请求的第一次写开始算，过了截止抛 TimeoutError。允许的总时长是 Limits.response_s 和“这个响应到现在交给 write 的
    字节数 ÷ Limits.response_bps”中较大的那个：小响应就是 response_s；大响应按最低速率放宽，慢但一直在走的手机不会被 60 秒切断
    （Judge GW-D7 复核 R7 第 4 条；测算见 docs/v2/mobile_gateway_d7.md 第 16 节）；放宽到 Limits.response_max_s 为止。
    deadline 置回 None 就是下一个响应重新算。"""

    def __init__(self, sock, idle: float, total: float, bps: float, cap: float):
        self.sock, self.idle, self.total, self.bps, self.cap = sock, idle, total, bps, cap
        self.deadline: float | None = None
        self._start, self._size = 0.0, 0

    def writable(self) -> bool:
        return True

    def write(self, b) -> int:
        with memoryview(b) as view, view.cast("B") as v:
            if self.deadline is None:                    # 这个响应的第一次写：从现在起算，字节数从 0 起算
                self._start, self._size = time.monotonic(), 0
            self._size += len(v)                         # 响应头和响应体是分两次写的：体到了才知道有多大，截止跟着放宽
            self.deadline = self._start + min(self.cap, max(self.total, self._size / self.bps))
            for i in range(0, len(v), WRITE_CHUNK):
                left = self.deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError("response write deadline")
                self.sock.settimeout(min(self.idle, left))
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
        self.wfile = self._writer = _Writer(conn, idle, g.limits.response_s, g.limits.response_bps, g.limits.response_max_s)

    def handle(self):
        if self.alive:
            super().handle()

    def handle_expect_100(self):
        """请求带 Expect: 100-continue 时标准库先写一行 100 Continue。它不是响应：写完把写截止清掉，响应的时限从真正开始写响应时
        起算，否则客户端上传请求体的时间会被算进响应的时限（Judge 复核 406d6ac 的 P3-b）。上传的时间仍然归读请求的总时限管。"""
        ok = super().handle_expect_100()
        self._writer.deadline = None
        return ok

    def handle_one_request(self):
        self._reader.deadline = time.monotonic() + self.guard.limits.request_s     # 每个请求重新计时
        self._writer.deadline = None                                               # 写的截止从这个请求的第一次写开始算
        try:
            super().handle_one_request()
        except (TimeoutError, ConnectionError, ssl.SSLError):     # 读写超时、过了截止、对端断开、坏的 TLS 记录：关连接，不回 408，不打回溯
            self.close_connection = True
        finally:
            self._reader.deadline = None
            self._writer.deadline = None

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
                # 1 就是 socket.SHUT_WR（与 socketserver 关明文连接的做法相同）。不 import socket：网关包里不许导入
                # socket、http.client 这类能往外连的模块（C5 的规则，test_c5_no_forwarding_… 逐个文件查 import 行）
                self._tls.shutdown(1)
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
        srv.socket.listen(self.limits.backlog)        # 已经在监听：再调一次 listen 只改队列长度（Linux），不需要服务器子类
        srv.verify_request = self.admit
        srv.shutdown_request = shutdown_request
        srv.RequestHandlerClass = type(f"Guarded{base.__name__}", (GuardedHandler, base), {"guard": self})
        srv.guard = self
        return srv


__all__ = ["ConnectionGuard", "GuardedHandler", "Limits"]
