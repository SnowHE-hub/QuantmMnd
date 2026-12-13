"""手机网关命令行. 说明见 docs/v2/mobile_gateway.md。

  python -m quantmind.v2.mobile_gw serve [--host 127.0.0.1] [--port 8791] [--tls-cert F --tls-key F] [--allow-lan]
  python -m quantmind.v2.mobile_gw pair [--uid u01]          生成一次性配对码（10 分钟有效）。只由站长本人在自己的终端里运行
  python -m quantmind.v2.mobile_gw devices                   列出设备（不打印公钥）
  python -m quantmind.v2.mobile_gw revoke --device d…        吊销一台设备，立即生效

环境变量：QM_MOBILE_EXPORT_ROOT（快照目录）、QM_DECISION_LEDGER_DIR（账本目录）、QM_MOBILE_GW_STATE（网关状态目录）：
三个都必须显式设，没有缺省值。账本目录指向生产数据目录时，serve 还要加 --production-ledger 才肯起来、QM_MOBILE_GW_GATE_FILE（门禁头的值所在的文件，可选）、
QM_MOBILE_GW_READ_PER_MIN / QM_MOBILE_GW_WRITE_PER_MIN（每设备限速，缺省 120 和 10）、
QM_DECISION_USER_CHAIN=1（增补 W15.1：回执和动作写进按用户的链；缺省不设，走退路）。
缺省只许监听本机和 tailnet（100.64.0.0/10）；局域网地址要加 --allow-lan；0.0.0.0 和公网地址什么开关都不放行。
不是本机就必须带 TLS，网关自己终止（D7，不经 nginx）。TLS 证书和私钥放在仓库外。连接层（握手、时限、连接数上限）见 transport.py。
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import ssl
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from quantmind.v2 import nodump
from quantmind.v2.decision_ledger import users as us
from quantmind.v2.decision_ledger.timing import utcnow
from quantmind.v2.mobile_gw.app import (
    MAX_BODY,
    READ_PER_MIN,
    WRITE_PER_MIN,
    Config,
    ConfigError,
    Gateway,
    Request,
    check_config,
    check_dir,
)
from quantmind.v2.mobile_gw import ask as gwask
from quantmind.v2.mobile_gw.state import State, StateError
from quantmind.v2.mobile_gw.transport import ConnectionGuard, Limits

REQUIRED = ("QM_MOBILE_EXPORT_ROOT", "QM_DECISION_LEDGER_DIR", "QM_MOBILE_GW_STATE")
harden = nodump.disable          # 关掉本进程的内存转储（W23.1 第 1 条）。测试里换成假的，免得把测试进程本身改成不可转储


def state_from_env() -> State:
    """配对、列设备、吊销只用状态目录。它也必须显式给。"""
    p = os.environ.get("QM_MOBILE_GW_STATE")
    if not p:
        raise ConfigError("没有设 QM_MOBILE_GW_STATE。网关的目录一律显式配置，没有缺省值")
    check_dir("状态目录", Path(p))                      # 与 serve 同一道检查，在 State 建任何目录之前（Judge B5 的 C4）
    return State(Path(p))


def config_from_env(*, production_ledger: bool = False) -> Config:
    """三个目录都必须显式给，没有任何缺省值（Judge B2 的 BL-3）：以前账本目录缺省是生产主链，照着说明敲一行就会写进去。"""
    env = os.environ.get
    missing = [k for k in REQUIRED if not env(k)]
    if missing:
        raise ConfigError("没有设 " + "、".join(missing) + "。网关的目录一律显式配置，没有缺省值；联调和测试用临时目录")
    gate = None
    if env("QM_MOBILE_GW_GATE_FILE"):
        gate = Path(env("QM_MOBILE_GW_GATE_FILE")).read_text(encoding="utf-8").strip() or None
    cfg = Config(snapshots=Path(env("QM_MOBILE_EXPORT_ROOT")), ledger_dir=Path(env("QM_DECISION_LEDGER_DIR")), state=state_from_env(), gate=gate,
                 read_per_min=int(env("QM_MOBILE_GW_READ_PER_MIN") or READ_PER_MIN), write_per_min=int(env("QM_MOBILE_GW_WRITE_PER_MIN") or WRITE_PER_MIN),
                 user_chain=us.enabled(), production_ledger=production_ledger,
                 holdings_dir=Path(env("QM_MOBILE_HOLDINGS_DIR")) if env("QM_MOBILE_HOLDINGS_DIR") else None,
                 assistant=gwask.from_env())          # C17：QM_MOBILE_ASSISTANT=1 才接上助手引擎（D1 事后改动 34）
    check_config(cfg)
    return cfg


def tune_malloc() -> None:
    """让大块内存用完就还给系统。只影响常驻内存的峰值，不影响任何行为；不是 glibc 就什么都不做。

    读一条很长的账本行要几十 MB 的临时缓冲。glibc 缺省会把“多大算大块”的门槛自动调高，
    调高之后这些缓冲就留在每个线程自己的内存池里不还，并发几个请求峰值就叠起来（实测 8 路并发从 74 MB 叠到 108 MB）。
    """
    try:
        import ctypes
        libc = ctypes.CDLL("libc.so.6")
        libc.mallopt(-3, 1 << 20)         # M_MMAP_THRESHOLD：1 MB 以上一律单独映射，释放即归还
        libc.mallopt(-8, 2)               # M_ARENA_MAX：线程内存池最多两个
    except Exception:  # noqa: BLE001
        pass


TAILNET = ipaddress.ip_network("100.64.0.0/10")      # Tailscale 给节点的 IPv4 地址都在这一段（CGNAT）。Python 不把它算作 is_private
LOOPBACK = ipaddress.ip_network("127.0.0.0/8")
LAN = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))     # --allow-lan 只放行这三段（RFC 1918）


def check_host(host: str, allow_lan: bool = False) -> None:
    """只支持 IPv4（监听套接字是 IPv4 的）。缺省只许回环 127.0.0.0/8 和 tailnet 100.64.0.0/10；allow_lan 另外放行 RFC 1918 三段。

    0.0.0.0、广播、链路本地、文档段、基准测试段、公网地址，什么开关都不放行（D7；Judge GW-D7 P3-5）。
    """
    ip = ipaddress.ip_address(host)
    if ip.version != 4:
        raise ValueError("只支持 IPv4 地址：网关的监听套接字是 IPv4 的。只能监听本机或 tailnet 地址")
    if ip.is_unspecified:
        raise ValueError("不能监听 0.0.0.0。只能监听本机或 tailnet 地址")
    if ip in LOOPBACK or ip in TAILNET:
        return
    if any(ip in n for n in LAN):
        if allow_lan:
            return
        raise ValueError("这是局域网地址。D7 只走 Tailscale，缺省只能监听本机或 tailnet（100.64.0.0/10）地址；确实要监听局域网地址，加 --allow-lan")
    raise ValueError("只能监听本机或 tailnet 地址（局域网地址要加 --allow-lan）；公网地址一律拒绝")


def make_handler(gw: Gateway):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "qmm"
        sys_version = ""
        timeout = 15

        def _do(self):
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if n < 0 or n > MAX_BODY:
                self.close_connection = True                      # 请求体没有读，连接不能再用
                self._send(gw.reject(413, "请求体太大或长度不对", "too_large"))
                return
            body = self.rfile.read(n) if n else b""
            self._send(gw.handle(Request(self.command, self.path, {k.lower(): v for k, v in self.headers.items()}, body, self.client_address[0])))

        def send_error(self, code, message=None, explain=None):
            """标准库在请求行坏了、地址太长、请求头太多时自己回错误页：换成和网关一样的 JSON，带 code（客户端只认带 code 的 4xx）。"""
            self.close_connection = True
            if self.request_version not in ("HTTP/1.0", "HTTP/1.1"):     # 请求行坏了时还停在缺省的 HTTP/0.9：那样连状态行都不写
                self.request_version = "HTTP/1.1"
            self._send(gw.reject(int(code), "请求的格式不对", f"http_{int(code)}"))

        def _send(self, resp):
            self.send_response(resp.status)
            self.send_header("Content-Type", resp.content_type)
            self.send_header("Content-Length", str(len(resp.body)))
            for k, v in resp.headers.items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(resp.body)


        def log_message(self, *a):                # 不用标准库的访问日志：它会记下完整的请求行
            pass
    for verb in ("GET", "POST", "PUT", "DELETE", "PATCH", "HEAD"):      # 不认识的方法也走同一条路，在路由那里变成 404
        setattr(Handler, f"do_{verb}", Handler._do)
    return Handler


def error_line(e: BaseException) -> dict:
    """排障用的一行：异常类型、errno、最后 3 帧的“文件名:行号:函数名”。不带异常消息、不带局部变量、不带对端地址（W23.1 第 5 条）。"""
    frames = traceback.extract_tb(e.__traceback__)[-3:]
    return {"gateway_error": type(e).__name__, "errno": getattr(e, "errno", None) if isinstance(getattr(e, "errno", None), int) else None,
            "where": [f"{os.path.basename(f.filename)}:{f.lineno}:{f.name}" for f in frames]}


class Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        """标准库缺省把整段回溯（带异常消息）打到标准错误，进系统日志。消息里可能有响应的内容（C12：金额），只留类型、errno 和位置。"""
        print(json.dumps(error_line(sys.exc_info()[1])), file=sys.stderr, flush=True)


def serve(gw: Gateway, host: str, port: int, cert: str | None = None, key: str | None = None, *, allow_lan: bool = False,
          limits: Limits | None = None) -> ThreadingHTTPServer:
    check_host(host, allow_lan)
    if not ipaddress.ip_address(host).is_loopback and not (cert and key):
        raise ValueError("不是本机地址就必须带 TLS（--tls-cert 和 --tls-key），网关自己终止 TLS（D7，不经 nginx）。不带 TLS 只能监听本机")
    ctx = None
    if cert and key:                             # 先读证书再绑定端口：证书读不了时根本不绑定（Judge GW-D7 P3-11）
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.load_cert_chain(cert, key)
    srv = Server((host, port), make_handler(gw))
    srv.daemon_threads = True
    # 监听套接字不包 TLS：主线程只 accept，握手在工作线程里、有总时限；连接数有上限（transport.py，评审第 5 节第 6 条）
    return ConnectionGuard(ctx, limits).attach(srv)


def main(argv=None) -> int:
    core_off = harden()             # 最先做：这个进程会把金额版读进内存，崩溃时不能留下转储。失败时金额路由回答 missing（app.h_amounts）
    ap = argparse.ArgumentParser(prog="mobile_gw", description="手机网关")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8791)
    s.add_argument("--tls-cert")
    s.add_argument("--tls-key")
    s.add_argument("--production-ledger", action="store_true", help="账本目录指向生产数据目录时必须显式给。联调和测试不要给")
    s.add_argument("--allow-lan", action="store_true", help="允许监听局域网地址（只限 10/8、172.16/12、192.168/16；D7 只走 Tailscale，缺省不许）。0.0.0.0、IPv6 和公网地址仍然拒绝")
    p = sub.add_parser("pair")
    p.add_argument("--uid", default="u01")
    sub.add_parser("devices")
    r = sub.add_parser("revoke")
    r.add_argument("--device", required=True)
    a = ap.parse_args(argv)
    try:
        state = state_from_env() if a.cmd != "serve" else None
        cfg = config_from_env(production_ledger=a.production_ledger) if a.cmd == "serve" else None
    except (ConfigError, StateError, OSError) as e:
        print(f"起不来：{e}", file=sys.stderr)
        return 2
    if a.cmd == "pair":
        try:
            code = state.new_pairing_code(a.uid, utcnow())
        except StateError as e:
            print(e, file=sys.stderr)
            return 2
        print(json.dumps({"uid": a.uid, "code": code, "valid_seconds": 600}, ensure_ascii=False))       # 码只在这里出现一次，磁盘上只有它的哈希
        return 0
    if a.cmd == "devices":
        ds = state.devices()
        print(json.dumps([{"device": k, **{x: v.get(x) for x in ("uid", "role", "name", "created_at", "revoked_at")}} for k, v in ds.items()],
                         ensure_ascii=False))
        return 0
    if a.cmd == "revoke":
        ok = state.revoke(a.device, utcnow())
        print(json.dumps({"device": a.device, "revoked": ok}, ensure_ascii=False))
        return 0 if ok else 2
    tune_malloc()
    try:
        srv = serve(Gateway(cfg), a.host, a.port, a.tls_cert, a.tls_key, allow_lan=a.allow_lan)
    except (ValueError, OSError) as e:
        print(f"起不来：{e}", file=sys.stderr)
        return 2
    print(json.dumps({"listening": f"{a.host}:{srv.server_address[1]}", "tls": bool(a.tls_cert), "core_dumps": "off" if core_off else "on"}), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
