"""网关的连接层和 D7 部署（GW-D7）：握手在工作线程里且有总时限、请求有读取总时限、连接数有上限、监听地址、等待脚本、服务文件.

设计和测试计划见 docs/v2/mobile_gateway_d7.md 第 7 节（T1 到 T10）。
全部监听 127.0.0.1 的随机端口；证书在临时目录里现造；用一个只回 200 的假网关，不需要合成账本。
不监听 tailnet 地址，不启动真的网关服务，不读 ~/.config/qmm/ 下的任何文件。
"""
from __future__ import annotations

import dataclasses
import gc
import http.client
import ipaddress
import os
import re
import select
import socket
import socketserver
import ssl
import subprocess
import threading
import time
import warnings
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from quantmind.v2.mobile_gw import __main__ as gwmain
from quantmind.v2.mobile_gw.app import Response
from quantmind.v2.mobile_gw.transport import Limits

REPO = Path(__file__).resolve().parents[2]
DEPLOY = REPO / "deploy/mobile"
WAIT = DEPLOY / "wait_tailnet.sh"
TAILNET_ADDR = "100.76.31.31"


class FakeGW:
    """只回 200 的网关：测的是连接层，不是路由。记下被调用了几次。"""

    def __init__(self, body: bytes = b'{"ok": true}'):
        self.calls, self.body = 0, body

    def handle(self, req):
        self.calls += 1
        return Response(200, self.body)

    def reject(self, status, reason, code):
        return Response(status, b'{"code": "%s"}' % code.encode())


@pytest.fixture(scope="module")
def certs(tmp_path_factory) -> tuple[str, str]:
    d = tmp_path_factory.mktemp("tls")
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "qmm-test")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(datetime.now(UTC) - timedelta(minutes=5)).not_valid_after(datetime.now(UTC) + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True).sign(key, hashes.SHA256()))
    c, k = d / "cert.pem", d / "key.pem"
    c.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    k.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    os.chmod(k, 0o600)
    return str(c), str(k)


class Running:
    def __init__(self, srv, gw):
        self.srv, self.gw = srv, gw
        self.port = srv.server_address[1]
        self.socks: list[socket.socket] = []
        self.th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.th.start()

    def raw(self) -> socket.socket:
        s = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        self.socks.append(s)
        return s

    def stop(self):
        for s in self.socks:
            s.close()
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def start(certs):
    made: list[Running] = []

    def go(tls: bool = True, body: bytes | None = None, **limits) -> Running:
        gw = FakeGW() if body is None else FakeGW(body)
        cert, key = certs if tls else (None, None)
        r = Running(gwmain.serve(gw, "127.0.0.1", 0, cert, key, limits=Limits(**limits)), gw)
        made.append(r)
        return r
    yield go
    for r in made:
        r.stop()


def client_ctx(certs) -> ssl.SSLContext:
    ctx = ssl.create_default_context(cafile=certs[0])          # 验证证书，不关校验
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    return ctx


def get(r: Running, certs, tls: bool = True, timeout: float = 5) -> tuple[int, float]:
    t0 = time.monotonic()
    c = (http.client.HTTPSConnection("127.0.0.1", r.port, context=client_ctx(certs), timeout=timeout) if tls
         else http.client.HTTPConnection("127.0.0.1", r.port, timeout=timeout))
    try:
        c.request("GET", "/m/v1/sync/latest")
        resp = c.getresponse()
        resp.read()
        return resp.status, time.monotonic() - t0
    finally:
        c.close()


def client_hello() -> bytes:
    """一个真的 TLS 1.3 ClientHello 的字节（内存里的客户端握手的第一步）。"""
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    inc, out = ssl.MemoryBIO(), ssl.MemoryBIO()
    obj = ctx.wrap_bio(inc, out, server_hostname="x")
    with pytest.raises(ssl.SSLWantReadError):
        obj.do_handshake()
    data = out.read()
    assert len(data) > 100 and data[0] == 0x16
    return data


def closed_within(s: socket.socket, limit: float, drip: bytes = b"", every: float = 0.15) -> float | None:
    """等服务端关掉这个连接，最多 limit 秒；drip 不为空时每隔 every 秒发一个字节。返回用了多久，没关就返回 None。"""
    t0 = time.monotonic()
    i = 0
    while time.monotonic() - t0 < limit:
        r, _, _ = select.select([s], [], [], every)
        if r:
            try:
                if s.recv(4096) == b"":
                    return time.monotonic() - t0
            except (ConnectionResetError, OSError):
                return time.monotonic() - t0
            continue
        if drip and i < len(drip):
            try:
                s.sendall(drip[i:i + 1])
            except (BrokenPipeError, ConnectionResetError):
                return time.monotonic() - t0
            i += 1
    return None


def still_open(s: socket.socket) -> bool:
    r, _, _ = select.select([s], [], [], 0.05)
    return not r


def wait_until(cond, limit: float = 3.0) -> bool:
    t0 = time.monotonic()
    while time.monotonic() - t0 < limit:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


# ---------------------------------------------------------------------------- T1：握手卡住的连接不挡新连接（评审第 5 节第 6 条）
def test_t1_a_stalled_handshake_does_not_block_a_concurrent_normal_connection(start, certs):
    r = start(handshake_s=30, max_conns=8)
    silent = r.raw()                                       # 连上就不发
    half = r.raw()
    half.sendall(client_hello()[:40])                      # 只发半个 ClientHello，然后不动
    time.sleep(0.3)                                        # 让服务器先接下这两个连接
    status, took = get(r, certs, timeout=5)
    assert status == 200 and took < 2, took
    assert still_open(silent) and still_open(half)         # 那两个还挂着：服务端确实还在等它们，不是先把它们断了
    assert wait_until(lambda: r.srv.guard.active == 2)


# ---------------------------------------------------------------------------- T2：握手有总时限，失败不打回溯
def test_t2_handshake_has_a_total_deadline_and_fails_quietly(start, certs, capsys):
    r = start(handshake_s=1.0)
    took = closed_within(r.raw(), 4)
    assert took is not None and 0.7 < took < 3, took                     # 连上不发：1 秒左右被关
    took = closed_within(r.raw(), 6, drip=client_hello())
    assert took is not None and took < 3, took                          # 每 0.15 秒发一个字节：单次读不超时，总时限照样到点
    g = r.raw()
    g.sendall(b"GET / HTTP/1.1\r\n\r\n")                                 # 不是 TLS
    assert closed_within(g, 3) is not None
    assert wait_until(lambda: r.srv.guard.active == 0)
    assert get(r, certs)[0] == 200
    err = capsys.readouterr().err
    assert "Traceback" not in err and "SSLError" not in err and "TimeoutError" not in err, err


# ---------------------------------------------------------------------------- T3：慢速读（slowloris）有总时限
@pytest.mark.parametrize("tls", [False, True])
@pytest.mark.parametrize("part", ["headers", "body"])
def test_t3_slow_requests_are_cut_at_the_request_deadline(start, certs, tls, part):
    r = start(tls=tls, request_s=1.0)
    s = r.raw()
    if tls:
        s = client_ctx(certs).wrap_socket(s, server_hostname="127.0.0.1")
        r.socks.append(s)
    if part == "headers":
        s.sendall(b"GET /m/v1/sync/latest HTTP/1.1\r\nHost: x\r\n")
        drip = b"".join(b"X-%d: y\r\n" % i for i in range(60))
    else:
        s.sendall(b"POST /m/v1/me/seen HTTP/1.1\r\nHost: x\r\nContent-Length: 60\r\n\r\n")
        drip = b"{" * 60
    t0 = time.monotonic()
    got = b""
    while time.monotonic() - t0 < 6:                       # 每 0.2 秒发一点：单次读永远不会等满 15 秒
        rd, _, _ = select.select([s], [], [], 0.2)
        if rd:
            try:
                c = s.recv(4096)
            except (ConnectionResetError, ssl.SSLError, OSError):
                c = b""
            if not c:
                break
            got += c
            continue
        i = int((time.monotonic() - t0) / 0.2)
        try:
            s.sendall(drip[i % len(drip):i % len(drip) + 1])
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
            break
    took = time.monotonic() - t0
    assert took < 3, took                                  # 请求时限 1 秒：到点就断
    assert b"200" not in got and r.gw.calls == 0           # 没有交给网关处理


# ---------------------------------------------------------------------------- T4：保持连接时每个请求重新计时
def test_t4_keep_alive_requests_each_get_a_fresh_deadline(start, certs):
    r = start(request_s=1.0)
    c = http.client.HTTPSConnection("127.0.0.1", r.port, context=client_ctx(certs), timeout=5)
    try:
        for i in range(3):
            if i:
                time.sleep(0.6)                            # 三个请求加起来超过 1 秒，单个都在 1 秒内
            c.request("GET", "/m/v1/sync/latest")
            resp = c.getresponse()
            assert resp.status == 200 and resp.read() == b'{"ok": true}'
        assert r.gw.calls == 3 and r.srv.guard.active == 1   # 一直是同一个连接
    finally:
        c.close()


# ---------------------------------------------------------------------------- T5：连接数满了以后新连接被快速拒绝
def test_t5_connection_cap_refuses_new_connections_at_once(start, certs):
    r = start(handshake_s=30, max_conns=3)
    hold = [r.raw(), r.raw()]
    assert wait_until(lambda: r.srv.guard.active == 2)
    assert get(r, certs)[0] == 200                         # 2 个挂着，再来 1 个正好用满 3 个：还能进
    assert wait_until(lambda: r.srv.guard.active == 2)     # 客户端关了之后，服务端那一头的名额是异步归还的：等它还回来
    hold.append(r.raw())
    assert wait_until(lambda: r.srv.guard.active == 3)
    took = closed_within(r.raw(), 2)
    assert took is not None and took < 1, took             # 第 4 个：立刻关，不排队
    t0 = time.monotonic()
    with pytest.raises((ssl.SSLError, ConnectionError, OSError)):
        get(r, certs, timeout=5)
    assert time.monotonic() - t0 < 1                       # HTTPS 请求快速失败，不是挂到超时
    threads = threading.active_count()
    extra = [r.raw() for _ in range(20)]
    assert all(closed_within(s, 2) is not None for s in extra)
    assert threading.active_count() <= threads             # 被拒的连接不建工作线程
    assert r.srv.guard.refused == 22 and r.srv.guard.active == 3
    assert all(still_open(s) for s in hold)


# ---------------------------------------------------------------------------- T6：名额会归还
def test_t6_slots_come_back_when_connections_end(start, certs):
    r = start(handshake_s=30, max_conns=2)
    hold = [r.raw(), r.raw()]
    assert wait_until(lambda: r.srv.guard.active == 2)
    for s in hold:
        s.close()
    assert wait_until(lambda: r.srv.guard.active == 0)     # 对端断开：握手失败，名额归还
    for _ in range(5):                                     # 握手失败的连接（发的不是 TLS）也归还名额
        g = r.raw()
        g.sendall(b"\x00" * 64)
        assert closed_within(g, 3) is not None
    assert wait_until(lambda: r.srv.guard.active == 0)
    for _ in range(4):                                     # 正常请求一个接一个：上限是 2，也不会被拒
        assert get(r, certs)[0] == 200
    assert wait_until(lambda: r.srv.guard.active == 0) and r.srv.guard.refused == 0


def test_t6_plain_connections_are_capped_and_released_too(start, certs):
    r = start(tls=False, max_conns=1, request_s=1.0)
    s = r.raw()
    assert wait_until(lambda: r.srv.guard.active == 1)
    assert closed_within(r.raw(), 2) is not None           # 不带 TLS 时同样有上限
    assert closed_within(s, 3) is not None                 # 不发请求行：1 秒请求时限到点就断
    assert wait_until(lambda: r.srv.guard.active == 0)
    assert get(r, certs, tls=False)[0] == 200


# ---------------------------------------------------------------------------- Judge GW-D7：存活变异 J4、J9、J10 和写的总时限
def test_gw_d7_j4_a_response_after_a_late_request_gets_the_full_write_time(start, certs):
    """请求在读取截止前一刻才读完，接着回一个比套接字缓冲大得多的响应，客户端停 3 秒才读：要完整送达。
    写的时限是空闲时限（15 秒）和响应总时限，不是读请求剩下的那一点（变异 J4）。"""
    size = 24 * 1024 * 1024
    r = start(body=b"z" * size, request_s=2.0)
    t = client_ctx(certs).wrap_socket(r.raw(), server_hostname="127.0.0.1")
    r.socks.append(t)
    t.sendall(b"GET /m/v1/sync/latest HTTP/1.1\r\nHost: x\r\n")
    time.sleep(1.8)
    t.sendall(b"\r\n")
    time.sleep(3)
    t.settimeout(10)
    got = 0
    while got < size:
        try:
            d = t.recv(1 << 20)
        except (TimeoutError, OSError):
            break
        if not d:
            break
        got += len(d)
    assert got >= size, got


def test_gw_d7_j9_a_bad_tls_record_mid_request_closes_quietly(start, certs, capsys):
    """握手之后，在底层套接字上直接写一个坏的 TLS 记录：服务端静默关闭、不打回溯、名额归还（变异 J9）。"""
    r = start()
    for _ in range(3):
        t = client_ctx(certs).wrap_socket(r.raw(), server_hostname="127.0.0.1")
        r.socks.append(t)
        t.sendall(b"GET /m/v1/sync/latest HTTP/1.1\r\nHost: x\r\n")
        os.write(t.fileno(), b"\x17\x03\x03\x00\x05garbage-not-a-record")          # 绕过 TLS 层
        assert closed_within(t, 3) is not None
    assert wait_until(lambda: r.srv.guard.active == 0)
    assert get(r, certs)[0] == 200 and r.gw.calls == 1
    err = capsys.readouterr().err
    assert "Traceback" not in err and "SSLError" not in err, err


def test_gw_d7_j10_tls_sockets_are_closed_explicitly(start, certs):
    """TLS 连接结束后由 finish 显式关掉：几次请求之后没有 unclosed SSLSocket 的 ResourceWarning（变异 J10）。"""
    r = start()
    with warnings.catch_warnings(record=True) as w:
        warnings.simplefilter("always", ResourceWarning)
        for _ in range(5):
            assert get(r, certs)[0] == 200
        assert wait_until(lambda: r.srv.guard.active == 0)
        gc.collect()
        time.sleep(0.2)
        leaked = [x for x in w if issubclass(x.category, ResourceWarning) and "SSLSocket" in str(x.message)]
    assert leaked == [], [str(x.message) for x in leaked]


def test_gw_d7_a_trickling_reader_is_cut_at_the_response_deadline(start, certs):
    """响应有总时限（Judge GW-D7 P3-4）：客户端每 0.2 秒只读 16 KB，32 MB 的响应读不完；
    响应时限 1.5 秒，服务端到点断开、归还名额。没有总时限时，每块都在 15 秒内有进展，名额会一直占着。
    最低速率给到每秒 64 MiB：32 MB 按字节数算只有 0.5 秒，比 1.5 秒短，所以这里起作用的就是 1.5 秒（按字节数放宽另有两条测试）。"""
    size = 32 * 1024 * 1024
    r = start(body=b"z" * size, response_s=1.5, response_bps=64 * 1024 * 1024)
    t = client_ctx(certs).wrap_socket(r.raw(), server_hostname="127.0.0.1")
    r.socks.append(t)
    t.sendall(b"GET /m/v1/sync/latest HTTP/1.1\r\nHost: x\r\n\r\n")
    stop = threading.Event()

    def trickle():
        t.settimeout(1)
        while not stop.is_set():
            try:
                if not t.recv(16 * 1024):
                    return
            except TimeoutError:
                continue
            except OSError:
                return
            time.sleep(0.2)
    th = threading.Thread(target=trickle, daemon=True)
    th.start()
    try:
        assert wait_until(lambda: r.srv.guard.active == 1, 1)
        t0 = time.monotonic()
        assert wait_until(lambda: r.srv.guard.active == 0, 5), "响应写了 5 秒还占着名额"
        assert time.monotonic() - t0 < 4
    finally:
        stop.set()
        th.join(3)
    assert get(r, certs)[0] == 200


# ---------------------------------------------------------------------------- Judge GW-D7 复核（6fe8785）：存活变异 K1、K2、K9、K10
def test_gw_d7_k1_keep_alive_responses_each_get_a_fresh_write_deadline(start, certs):
    """响应总时限 1 秒；同一个保持连接上三个请求，中间各停 1.2 秒：第二、第三个响应开始写的时候，第一个响应的截止早就过了。
    写的截止是每个请求重新算的，三个都要送达（变异 K1：截止只在第一个响应时设一次，第二个响应一写就超时、连接被断）。"""
    r = start(response_s=1.0)
    c = http.client.HTTPSConnection("127.0.0.1", r.port, context=client_ctx(certs), timeout=5)
    try:
        for i in range(3):
            if i:
                time.sleep(1.2)
            c.request("GET", "/m/v1/sync/latest")
            resp = c.getresponse()
            assert resp.status == 200 and resp.read() == b'{"ok": true}', i
        assert r.gw.calls == 3 and r.srv.guard.active == 1   # 一直是同一个连接
    finally:
        c.close()


def test_gw_d7_k2_a_reader_that_stops_is_cut_at_the_idle_limit_not_at_the_response_deadline(start, certs):
    """客户端发完请求就不读：每块最多等“空闲时限”，不是一直等到响应的总截止（变异 K2：只看总截止）。
    生产上空闲时限是处理类的 timeout = 15 秒、总截止 60 秒。这里先确认 15 这个值，再把这一个服务器的空闲时限改成 1 秒、总截止 30 秒，
    测的是同一条逻辑，不用真等 15 秒：名额要在几秒内归还，不是 30 秒。"""
    r = start(body=b"z" * (32 * 1024 * 1024), response_s=30)
    assert r.srv.RequestHandlerClass.timeout == 15         # 生产值：网关处理类给的单次读写空闲时限
    r.srv.RequestHandlerClass.timeout = 1.0                # 只改这个测试里的这一个服务器（attach 建的子类），不动网关的处理类
    t = client_ctx(certs).wrap_socket(r.raw(), server_hostname="127.0.0.1")
    r.socks.append(t)
    t.sendall(b"GET /m/v1/sync/latest HTTP/1.1\r\nHost: x\r\n\r\n")
    assert wait_until(lambda: r.srv.guard.active == 1, 2) and wait_until(lambda: r.gw.calls == 1, 2)
    t0 = time.monotonic()
    assert wait_until(lambda: r.srv.guard.active == 0, 6), "不读响应的客户端 6 秒后还占着名额"
    assert 0.5 < time.monotonic() - t0 < 6
    assert get(r, certs, timeout=20)[0] == 200             # 服务器照常：正常读的客户端拿得到完整的 32 MB 响应


def read_response(t: ssl.SSLSocket) -> int:
    """在一个保持连接上读完一个响应（按 Content-Length），返回响应体的字节数。"""
    buf = b""
    while b"\r\n\r\n" not in buf:
        d = t.recv(65536)
        assert d, "连接在响应头读完之前断了"
        buf += d
    head, rest = buf.split(b"\r\n\r\n", 1)
    assert head.startswith(b"HTTP/1.1 200")
    n = int(re.search(rb"(?i)content-length: (\d+)", head).group(1))
    got = len(rest)
    while got < n:
        d = t.recv(1 << 20)
        assert d, f"连接在响应体读完之前断了（{got}/{n}）"
        got += len(d)
    return got


def test_gw_d7_a_large_response_gets_more_time_by_its_size(start, certs):
    """响应的总时限按字节数放宽（Judge GW-D7 复核 R7 第 4 条）：max(response_s, 字节数 ÷ response_bps)。
    这里 response_s 只有 1 秒，16 MB 按每秒 2 MiB 算是 8 秒。客户端先停 2.5 秒再读：已经过了 1 秒，还在 8 秒之内，响应要完整送达。
    变异“不按字节数放宽”：1 秒到点就断，读不全。"""
    size = 16 * 1024 * 1024
    r = start(body=b"z" * size, response_s=1.0, response_bps=2 * 1024 * 1024)
    t = client_ctx(certs).wrap_socket(r.raw(), server_hostname="127.0.0.1")
    r.socks.append(t)
    t.sendall(b"GET /m/v1/sync/latest HTTP/1.1\r\nHost: x\r\n\r\n")
    time.sleep(2.5)
    t.settimeout(10)
    assert read_response(t) == size


def test_gw_d7_the_size_based_deadline_is_per_response_and_still_cuts_a_trickling_reader(start, certs):
    """按字节数放宽之后仍然有截止，而且每个响应各算各的。response_s 0.5 秒，32 MB 按每秒 16 MiB 算是 2 秒。
    同一个保持连接上先正常读完三个响应，第四个每 0.2 秒只读 16 KB：服务端要在 2 秒左右断开、归还名额。
    早于 1.2 秒：没有按字节数放宽（取了较小的那个）。晚于 5 秒：字节数是几个响应累加的（第四个会变成 8 秒），或者根本没有截止。"""
    size = 32 * 1024 * 1024
    r = start(body=b"z" * size, response_s=0.5, response_bps=16 * 1024 * 1024)
    t = client_ctx(certs).wrap_socket(r.raw(), server_hostname="127.0.0.1")
    r.socks.append(t)
    t.settimeout(10)
    for _ in range(3):
        t.sendall(b"GET /m/v1/sync/latest HTTP/1.1\r\nHost: x\r\n\r\n")
        assert read_response(t) == size
    assert r.srv.guard.active == 1 and r.gw.calls == 3
    t.sendall(b"GET /m/v1/sync/latest HTTP/1.1\r\nHost: x\r\n\r\n")
    assert wait_until(lambda: r.gw.calls == 4, 2)
    t0 = time.monotonic()
    stop = threading.Event()

    def trickle():
        t.settimeout(1)
        while not stop.is_set():
            try:
                if not t.recv(16 * 1024):
                    return
            except TimeoutError:
                continue
            except OSError:
                return
            time.sleep(0.2)
    th = threading.Thread(target=trickle, daemon=True)
    th.start()
    try:
        assert wait_until(lambda: r.srv.guard.active == 0, 8), "涓流地读 8 秒后还占着名额"
        took = time.monotonic() - t0
        assert 1.2 < took < 5, took
    finally:
        stop.set()
        th.join(3)
    assert get(r, certs, timeout=20)[0] == 200


def test_gw_d7_the_size_based_deadline_is_capped(start, certs):
    """按字节数放宽有上限（Judge 复核 406d6ac 的 P3-a）：min(response_max_s, max(response_s, 字节数 ÷ response_bps))。
    response_s 0.5 秒，32 MB 按每秒 1 MiB 算是 32 秒，上限 2 秒：涓流地读的客户端要在 2 秒左右被断开、名额归还。
    早于 1.2 秒：没有按字节数放宽。晚于 5 秒：没有上限（变异 C1 会等到 32 秒）。"""
    r = start(body=b"z" * (32 * 1024 * 1024), response_s=0.5, response_bps=1024 * 1024, response_max_s=2.0)
    t = client_ctx(certs).wrap_socket(r.raw(), server_hostname="127.0.0.1")
    r.socks.append(t)
    t.sendall(b"GET /m/v1/sync/latest HTTP/1.1\r\nHost: x\r\n\r\n")
    assert wait_until(lambda: r.gw.calls == 1, 2)
    t0 = time.monotonic()
    stop = threading.Event()

    def trickle():
        t.settimeout(1)
        while not stop.is_set():
            try:
                if not t.recv(16 * 1024):
                    return
            except TimeoutError:
                continue
            except OSError:
                return
            time.sleep(0.2)
    th = threading.Thread(target=trickle, daemon=True)
    th.start()
    try:
        assert wait_until(lambda: r.srv.guard.active == 0, 8), "涓流地读 8 秒后还占着名额"
        took = time.monotonic() - t0
        assert 1.2 < took < 5, took
    finally:
        stop.set()
        th.join(3)
    assert get(r, certs, timeout=20)[0] == 200


def test_gw_d7_the_response_deadline_starts_after_100_continue(start, certs):
    """请求带 Expect: 100-continue：服务端先写一行 100 Continue，客户端再上传请求体。上传用掉的时间不算进响应的时限
    （Judge 复核 406d6ac 的 P3-b，探针 probe_r5.py 的场景）：响应时限 1 秒、请求时限 5 秒，上传停了 1.5 秒，仍然要拿到 200。
    改之前写截止从 100 Continue 那一次写起算，1 秒到点，响应一写就超时，连接被关、没有响应。"""
    r = start(response_s=1.0, request_s=5.0)
    t = client_ctx(certs).wrap_socket(r.raw(), server_hostname="127.0.0.1")
    r.socks.append(t)
    t.settimeout(5)
    t.sendall(b"POST /m/v1/me/seen HTTP/1.1\r\nHost: x\r\nExpect: 100-continue\r\nContent-Length: 10\r\n\r\n")
    first = t.recv(4096)
    assert first.startswith(b"HTTP/1.1 100 Continue\r\n"), first
    time.sleep(1.5)
    t.sendall(b"0123456789")
    got = first.split(b"\r\n\r\n", 1)[1]
    while b"\r\n\r\n" not in got:
        d = t.recv(65536)
        assert d, "连接被关了，没有响应：上传的时间被算进了响应的时限"
        got += d
    assert got.startswith(b"HTTP/1.1 200 "), got[:80]
    assert r.gw.calls == 1 and r.srv.guard.active == 1     # 网关处理了这个请求，连接还在（保持连接）


def test_gw_d7_k9_k10_default_limits_are_pinned():
    """缺省值逐个钉住（变异 K9：响应总时限 6000 秒；K10：连接上限 1600）。serve() 不给 limits 时装上的就是这一组。"""
    want = {"max_conns": 16, "handshake_s": 10.0, "request_s": 20.0, "response_s": 60.0, "response_bps": 32768, "response_max_s": 600.0,
            "backlog": 32}
    assert dataclasses.asdict(Limits()) == want
    srv = gwmain.serve(FakeGW(), "127.0.0.1", 0)
    try:
        assert dataclasses.asdict(srv.guard.limits) == want
        assert srv.RequestHandlerClass.timeout == 15       # 单次读写的空闲时限
    finally:
        srv.server_close()


# ---------------------------------------------------------------------------- T7：监听地址
def test_t7_listen_address_rules():
    for ok in ("127.0.0.1", "127.0.0.2", TAILNET_ADDR, "100.64.0.1", "100.127.255.254"):
        gwmain.check_host(ok)
        gwmain.check_host(ok, True)
    for lan in ("192.168.1.20", "10.0.0.5", "172.16.0.1", "172.31.255.254"):          # --allow-lan 只放行 RFC 1918 三段
        with pytest.raises(ValueError, match="--allow-lan"):
            gwmain.check_host(lan)                         # 缺省拒绝局域网
        gwmain.check_host(lan, True)                       # 显式放行
    for bad in ("0.0.0.0", "8.8.8.8", "1.1.1.1", "100.63.255.255", "100.128.0.1", "100.0.0.1", "172.32.0.1",
                "255.255.255.255", "198.18.0.1", "192.0.2.1", "169.254.1.1", "224.0.0.1"):    # 广播、基准测试段、文档段、链路本地、组播（Judge GW-D7 P3-5）
        for allow in (False, True):
            with pytest.raises(ValueError):
                gwmain.check_host(bad, allow)              # 什么开关都不放行
    for v6 in ("::1", "::", "::ffff:127.0.0.1", "::ffff:100.76.31.31", "::ffff:192.168.1.20", "fd7a:115c:a1e0::1", "fe80::1", "2001:4860::8888"):
        for allow in (False, True):
            with pytest.raises(ValueError, match="只支持 IPv4"):
                gwmain.check_host(v6, allow)               # 监听套接字是 IPv4 的：任何 IPv6 写法都拒绝
    for junk in ("example.com", " 100.76.31.31", "100.76.31.31/32", "100.76.31.031", ""):
        with pytest.raises(ValueError):
            gwmain.check_host(junk, True)


def test_t7_non_loopback_needs_tls_and_lan_needs_the_switch_before_any_bind(certs, monkeypatch):
    def no_bind(*a, **k):
        raise AssertionError("不该走到绑定端口")
    monkeypatch.setattr(socketserver.TCPServer, "server_bind", no_bind)       # 不管 serve 用哪个服务器子类，都拦得住
    gw = FakeGW()
    for host in ("100.64.0.1", "192.168.1.20"):            # 不用 100.76.31.31：检查失效时也绑不上本机真的 tailnet 地址
        with pytest.raises(ValueError, match="TLS"):
            gwmain.serve(gw, host, 0, allow_lan=True)
        with pytest.raises(ValueError, match="TLS"):
            gwmain.serve(gw, host, 0, cert=certs[0], allow_lan=True)          # 只给一半也不行
    with pytest.raises(ValueError, match="--allow-lan"):
        gwmain.serve(gw, "192.168.1.20", 0, *certs)
    with pytest.raises(ValueError):
        gwmain.serve(gw, "0.0.0.0", 0, *certs, allow_lan=True)


def test_t7_cli_passes_allow_lan_to_serve(monkeypatch, capsys):
    seen = []

    def fake_serve(gw, host, port, cert=None, key=None, **kw):
        seen.append((host, port, cert, key, kw))
        raise ValueError("测试停在这里")
    monkeypatch.setattr(gwmain, "config_from_env", lambda **k: None)
    monkeypatch.setattr(gwmain, "Gateway", lambda cfg: FakeGW())
    monkeypatch.setattr(gwmain, "harden", lambda: True)          # D1 29.12：不让 pytest 进程本身变成不可转储
    monkeypatch.setattr(gwmain, "tune_malloc", lambda: None)
    monkeypatch.setattr(gwmain, "serve", fake_serve)
    assert gwmain.main(["serve", "--host", "192.168.1.20", "--tls-cert", "c", "--tls-key", "k"]) == 2
    assert gwmain.main(["serve", "--host", "192.168.1.20", "--tls-cert", "c", "--tls-key", "k", "--allow-lan"]) == 2
    assert [x[4] for x in seen] == [{"allow_lan": False}, {"allow_lan": True}]
    assert "起不来" in capsys.readouterr().err


def test_t7_bad_certificate_leaves_no_bound_port(tmp_path, monkeypatch):
    (tmp_path / "c.pem").write_text("not a cert")
    (tmp_path / "k.pem").write_text("not a key")
    made = []
    orig = socketserver.TCPServer.server_activate

    def rec(self):
        made.append(self)
        orig(self)
    monkeypatch.setattr(socketserver.TCPServer, "server_activate", rec)
    with pytest.raises(ssl.SSLError):
        gwmain.serve(FakeGW(), "127.0.0.1", 0, str(tmp_path / "c.pem"), str(tmp_path / "k.pem"))
    with pytest.raises(FileNotFoundError):
        gwmain.serve(FakeGW(), "127.0.0.1", 0, str(tmp_path / "none.pem"), str(tmp_path / "k.pem"))
    assert made == []                                      # 先读证书再绑定：证书读不了时根本没有绑定端口（Judge GW-D7 P3-11）


def test_gw_d7_listen_backlog_is_raised(start):
    """socketserver 缺省的监听队列只有 5；attach 把它调到 Limits.backlog（Judge GW-D7 P3-11）。从 ss 的 Send-Q 读。"""
    r = start(tls=False, backlog=29)
    out = subprocess.run(["ss", "-ltnH", f"sport = :{r.port}"], capture_output=True, text=True, check=True).stdout.split()
    assert out[0] == "LISTEN" and out[2] == "29", out
    assert Limits().backlog == 32


# ---------------------------------------------------------------------------- T8：等待 tailnet 地址的脚本
def fake_ip(tmp: Path, outputs: list[str]) -> dict:
    """PATH 里放一个假的 ip：第 n 次被调用时打印 outputs[n]（超出就用最后一个），并记下被调用的次数和参数。"""
    b = tmp / "bin"
    b.mkdir(exist_ok=True)
    for i, o in enumerate(outputs):
        (tmp / f"out{i}").write_text(o)
    (b / "ip").write_text(f"""#!/bin/bash
echo "$@" >> {tmp}/calls
n=$(wc -l < {tmp}/calls)
i=$((n - 1)); [ $i -ge {len(outputs)} ] && i={len(outputs) - 1}
cat {tmp}/out$i
""")
    (b / "ip").chmod(0o755)
    return {"PATH": f"{b}:/usr/bin:/bin", "HOME": str(tmp)}


def run_wait(tmp: Path, outputs: list[str], *args: str) -> tuple[subprocess.CompletedProcess, float, list[str]]:
    env = fake_ip(tmp, outputs)
    t0 = time.monotonic()
    p = subprocess.run(["bash", str(WAIT), *args], capture_output=True, text=True, env=env, timeout=30, check=False)
    calls = (tmp / "calls").read_text().splitlines() if (tmp / "calls").exists() else []
    return p, time.monotonic() - t0, calls


UP = "3: tailscale0    inet 100.76.31.31/32 scope global tailscale0\\       valid_lft forever preferred_lft forever\n"


def test_t8_wait_script_returns_at_once_when_the_address_is_there(tmp_path):
    assert subprocess.run(["bash", "-n", str(WAIT)], check=False).returncode == 0
    p, took, calls = run_wait(tmp_path, [UP], TAILNET_ADDR, "tailscale0", "5")
    assert p.returncode == 0 and took < 2 and calls == ["-o -4 addr show dev tailscale0"], (p.stdout, p.stderr)


def test_t8_wait_script_gives_up_after_its_limit(tmp_path):
    p, took, calls = run_wait(tmp_path, [""], TAILNET_ADDR, "tailscale0", "2")
    assert p.returncode == 1 and 0.8 < took < 6, took      # bash 的 SECONDS 按整秒跳，实际在 1 到 3 秒之间
    assert "tailscale0" in p.stderr and TAILNET_ADDR in p.stderr and 2 <= len(calls) <= 4


def test_t8_wait_script_matches_the_whole_address_not_a_prefix(tmp_path):
    other = UP.replace("100.76.31.31/32", "100.76.31.3/32")
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    p, _, _ = run_wait(tmp_path / "a", [other], TAILNET_ADDR, "tailscale0", "1")
    assert p.returncode == 1                               # 接口上是目标地址的前缀：不算
    p, _, _ = run_wait(tmp_path / "b", [UP], "100.76.31.3", "tailscale0", "1")
    assert p.returncode == 1                               # 要等的是接口上地址的前缀：也不算


def test_t8_wait_script_waits_until_the_address_appears(tmp_path):
    p, took, calls = run_wait(tmp_path, ["", "", UP], TAILNET_ADDR, "tailscale0", "10")
    assert p.returncode == 0 and len(calls) == 3 and 1.5 < took < 6, (took, calls)


def test_gw_d7_wait_script_does_not_hang_on_a_stuck_ip(tmp_path):
    """Judge GW-D7 P3-9：ip 卡住时，单次调用最多 5 秒，脚本照样按上限退出 1，不跟着卡住（以前只能靠 TimeoutStartSec 兜底）。"""
    b = tmp_path / "bin"
    b.mkdir()
    (b / "ip").write_text(f"#!/bin/bash\necho x >> {tmp_path}/calls\nexec sleep 60\n")
    (b / "ip").chmod(0o755)
    t0 = time.monotonic()
    p = subprocess.run(["bash", str(WAIT), TAILNET_ADDR, "tailscale0", "1"], capture_output=True, text=True,
                       env={"PATH": f"{b}:/usr/bin:/bin", "HOME": str(tmp_path)}, timeout=20, check=False)
    took = time.monotonic() - t0
    assert p.returncode == 1 and 4 < took < 9, (p.returncode, took)
    assert (tmp_path / "calls").read_text().split() == ["x"]


@pytest.mark.parametrize("args", [["100.76.31", "tailscale0", "5"], ["100.76.31.256", "tailscale0", "5"], [TAILNET_ADDR, "bad iface", "5"],
                                  [TAILNET_ADDR, "tailscale0", "0"], [TAILNET_ADDR, "tailscale0", "x"], [TAILNET_ADDR, "tailscale0"],
                                  ["100.76.31.31; true", "tailscale0", "5"]])
def test_t8_wait_script_refuses_bad_arguments_without_calling_ip(tmp_path, args):
    p, took, calls = run_wait(tmp_path, [UP], *args)
    assert p.returncode == 2 and calls == [] and took < 2


# ---------------------------------------------------------------------------- T9：服务文件
def unit_lines(name: str) -> list[str]:
    return [x for x in (DEPLOY / name).read_text(encoding="utf-8").splitlines() if x and not x.startswith("#")]


def test_t9_gateway_unit_listens_on_the_tailnet_address_with_its_own_tls_and_waits_for_tailscale():
    lines = unit_lines("qmm-gateway.service")
    kv = {}
    for x in lines:
        if "=" in x:
            k, v = x.split("=", 1)
            kv.setdefault(k, []).append(v)
    (start,) = kv["ExecStart"]
    args = start.split()
    assert args[args.index("--host") + 1] == TAILNET_ADDR and args[args.index("--port") + 1] == "8791"
    assert args[args.index("--tls-cert") + 1] == "/home/lenovo/.config/qmm/tls/server.crt"
    assert args[args.index("--tls-key") + 1] == "/home/lenovo/.config/qmm/tls/server.key"
    assert "--production-ledger" in args and "--allow-lan" not in args
    assert "tailscaled.service" in kv["After"][0].split() and kv["Wants"] == ["tailscaled.service"]
    (pre,) = kv["ExecStartPre"]
    p = pre.split()
    assert p[:2] == ["/bin/bash", "/home/lenovo/projects/qmv2-integration/deploy/mobile/wait_tailnet.sh"]
    assert p[2] == args[args.index("--host") + 1] and p[3] == "tailscale0"                # 等的地址就是要监听的地址
    assert int(kv["TimeoutStartSec"][0]) > int(p[4]) + 10                                  # 启动时限要比等待上限长
    assert kv["Restart"] == ["on-failure"] and 1 <= int(kv["RestartSec"][0]) <= 60       # 等不到地址时“过一会儿再来”全靠它（Judge GW-D7 P3-3）
    code = "\n".join(lines)
    for bad in ("nginx", "0.0.0.0", "127.0.0.1", "--allow-lan"):
        assert bad not in code, bad
    gwmain.check_host(args[args.index("--host") + 1])                                    # 缺省就允许，不需要 --allow-lan


def test_t9_wait_script_is_read_only():
    code = "\n".join(x for x in WAIT.read_text(encoding="utf-8").splitlines() if not x.lstrip().startswith("#"))
    assert ([x.strip() for x in code.splitlines() if x.strip().startswith(("ip ", "timeout "))]
            == ['timeout 5 ip -o -4 addr show dev "$IFACE" 2>/dev/null | awk -v a="$ADDR" \''])
    cmds = "\n".join(x for x in code.splitlines() if "echo " not in x)               # 提示文字里可以写给人看的命令
    for bad in ("tailscale", "sudo", "systemctl", "ip addr add", "ip link", "sysctl", " rm ", ">"):
        assert bad not in cmds.replace("2>/dev/null", "").replace(">&2", ""), bad


def test_gw_d7_wait_script_keeps_its_executable_bit():
    """可执行位在 1fa5f4d 里丢过一次（100755 变成 100644，Judge 复核 R7 第 3 条）。服务文件用 /bin/bash 调它，丢了也能跑；
    但它是给人直接运行的脚本，这里守住：工作树里的文件有可执行位，git 索引里记的也是 100755。"""
    assert os.stat(WAIT).st_mode & 0o100
    r = subprocess.run(["git", "-C", str(REPO), "ls-files", "-s", "--", "deploy/mobile/wait_tailnet.sh"], capture_output=True, text=True, check=False)
    if r.returncode == 0 and r.stdout.strip():             # 不在 git 检出里（比如解包出来的源码）就只看文件本身
        assert r.stdout.split()[0] == "100755", r.stdout


# ---------------------------------------------------------------------------- T10：安装脚本看证书，只看不读
def test_t10_install_checks_the_certificate_files_by_stat_only(tmp_path):
    text = (DEPLOY / "install.sh").read_text(encoding="utf-8")
    uses = [x for x in text.splitlines() if "server.key" in x or "server.crt" in x or "TLS_DIR" in x]
    assert uses and all(not re.search(r"\b(cat|openssl|head|tail|less|grep|cp|sed|awk)\b", x) for x in uses), uses
