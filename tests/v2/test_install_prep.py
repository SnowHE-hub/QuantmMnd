"""装机准备脚本（deploy/mobile/user/）的测试。

gen_ca.sh：在仓库外的临时目录里真的跑一遍（openssl），生成的证书由网关自己的 serve() 加载，
只信任这张 CA 的客户端（Python ssl 和 openssl s_client）能完成 TLS 1.3 握手；SAN 不匹配、换一张 CA、只会 TLS 1.2 都握不上。
临时目录里有私钥，测试结束当场删掉（不留给 pytest 的 tmp 保留）。

gen_keystore.ps1：只做静态检查（不运行，不生成任何密钥）：拒绝仓库路径的检查在调用 keytool 之前；脚本里没有任何口令变量、
不把口令传给 keytool、不读口令。
"""
from __future__ import annotations

import hashlib
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, load_pem_private_key
from test_mobile_gateway import Env

from quantmind.v2.mobile_gw import __main__ as gwmain

REPO = Path(__file__).resolve().parents[2]
USER_DIR = REPO / "deploy/mobile/user"
GEN_CA = USER_DIR / "gen_ca.sh"
PS1 = USER_DIR / "gen_keystore.ps1"
HOST = "qm-gw.test"
needs_openssl = pytest.mark.skipif(shutil.which("openssl") is None or shutil.which("bash") is None, reason="没有 openssl 或 bash")


def _gen(out: Path, hosts: str, *days: str) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(GEN_CA), str(out), hosts, *days], capture_output=True, text=True, timeout=120)


@pytest.fixture
def scratch():
    """仓库外的临时目录；测试结束删掉（里面有私钥）。"""
    d = Path(tempfile.mkdtemp(prefix="qm_genca_test_"))
    assert not str(d).startswith(str(REPO))
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)
        assert not d.exists()


@needs_openssl
def test_gen_ca_outputs_formats_and_permissions(scratch):
    r = _gen(scratch / "tls", f"{HOST},127.0.0.1", "30")
    assert r.returncode == 0, r.stderr
    out = scratch / "tls"
    assert sorted(p.name for p in out.iterdir()) == ["ca.crt", "ca.key", "server.crt", "server.key"]        # 临时文件（CSR、扩展配置）已删
    assert out.stat().st_mode & 0o777 == 0o700
    assert (out / "ca.key").stat().st_mode & 0o777 == 0o600 and (out / "server.key").stat().st_mode & 0o777 == 0o600
    for f in ("ca.crt", "server.crt"):
        assert "PRIVATE KEY" not in (out / f).read_text() and (out / f).read_text().count("BEGIN CERTIFICATE") == 1
    ca = x509.load_pem_x509_certificate((out / "ca.crt").read_bytes())
    srv = x509.load_pem_x509_certificate((out / "server.crt").read_bytes())
    bc = ca.extensions.get_extension_for_class(x509.BasicConstraints)
    assert bc.critical and bc.value.ca and bc.value.path_length == 0
    assert ca.extensions.get_extension_for_class(x509.KeyUsage).value.key_cert_sign
    assert not srv.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    assert srv.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value == x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH])
    san = srv.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.DNSName) == [HOST] and [str(i) for i in san.get_values_for_type(x509.IPAddress)] == ["127.0.0.1"]
    assert srv.issuer == ca.subject
    for k in ("ca.key", "server.key"):                                                      # ECDSA P-256，不加口令（网关和 nginx 启动时直接读）
        key = load_pem_private_key((out / k).read_bytes(), password=None)
        assert isinstance(key, ec.EllipticCurvePrivateKey) and key.curve.name == "secp256r1"
    fp = hashlib.sha256(ca.public_bytes(Encoding.DER))
    want = ":".join(f"{b:02X}" for b in fp.digest())
    assert f"sha256 Fingerprint={want}" in r.stdout                                         # 和构建写出的 gw_ca_sha256.txt、openssl x509 -fingerprint 同一格式
    assert "PRIVATE KEY" not in r.stdout + r.stderr


def _serve(cert: Path, key: Path, tmp: Path):
    env = Env(tmp)
    srv = gwmain.serve(env.gw, "127.0.0.1", 0, str(cert), str(key))                        # 网关自己的加载路径（只收 TLS 1.3）
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    return srv


def _handshake(port: int, ctx: ssl.SSLContext, name: str) -> tuple[str, int]:
    with socket.create_connection(("127.0.0.1", port), timeout=10) as raw, ctx.wrap_socket(raw, server_hostname=name) as s:
        s.sendall(f"GET /m/v1/sync/latest HTTP/1.1\r\nHost: {name}\r\nConnection: close\r\n\r\n".encode())
        head = s.recv(4096).split(b"\r\n", 1)[0]
        return s.version(), int(head.split()[1])


@needs_openssl
def test_gen_ca_certs_load_in_the_gateway_and_only_this_ca_with_matching_san_completes_tls13(scratch):
    assert _gen(scratch / "tls", f"{HOST},127.0.0.1", "30").returncode == 0
    assert _gen(scratch / "other", HOST, "30").returncode == 0                              # 另一张 CA，同样的主机名
    out = scratch / "tls"
    srv = _serve(out / "server.crt", out / "server.key", scratch / "gw")
    port = srv.server_address[1]
    try:
        ctx = ssl.create_default_context(cafile=str(out / "ca.crt"))                        # 只信任这张 CA（给了 cafile 就不加载系统根证书）
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        assert _handshake(port, ctx, HOST) == ("TLSv1.3", 401)                            # 握手成功，到了网关：没签名的请求 401
        assert _handshake(port, ctx, "127.0.0.1") == ("TLSv1.3", 401)                     # SAN 里的 IP 也行
        with pytest.raises(ssl.SSLCertVerificationError):                                 # SAN 不匹配
            _handshake(port, ctx, "evil.test")
        other = ssl.create_default_context(cafile=str(scratch / "other/ca.crt"))
        with pytest.raises(ssl.SSLCertVerificationError):                                 # 只信任另一张 CA
            _handshake(port, other, HOST)
        with pytest.raises(ssl.SSLCertVerificationError):                                 # 系统根证书不认这张私有 CA
            _handshake(port, ssl.create_default_context(), HOST)
        old = ssl.create_default_context(cafile=str(out / "ca.crt"))
        old.maximum_version = ssl.TLSVersion.TLSv1_2
        with pytest.raises((ssl.SSLError, ConnectionError)):                              # 网关只收 TLS 1.3
            _handshake(port, old, HOST)

        def s_client(name: str, *extra: str) -> subprocess.CompletedProcess:
            return subprocess.run(["openssl", "s_client", "-connect", f"127.0.0.1:{port}", "-servername", name, "-verify_hostname", name,
                                   "-CAfile", str(out / "ca.crt"), "-verify_return_error", "-brief", *extra],
                                  input="", capture_output=True, text=True, timeout=30)
        ok = s_client(HOST, "-tls1_3")
        assert ok.returncode == 0 and "Protocol version: TLSv1.3" in ok.stderr + ok.stdout and "Verification: OK" in ok.stderr + ok.stdout, ok.stderr
        bad = s_client("evil.test", "-tls1_3")
        assert bad.returncode != 0
        tls12 = s_client(HOST, "-tls1_2")
        assert tls12.returncode != 0
    finally:
        srv.shutdown()
        srv.server_close()


@needs_openssl
def test_gen_ca_refuses_repo_paths_existing_files_and_bad_names(scratch):
    inside = REPO / f"x_genca_should_not_exist_{secrets.token_hex(4)}"                    # 名字随机：清理时不会碰到已有的东西
    assert not inside.exists()
    try:
        r = _gen(inside, HOST)
        assert r.returncode == 2 and "git 仓库" in r.stderr and not inside.exists()
        link = scratch / "link"                                                             # 符号链接指进仓库也拦
        link.symlink_to(REPO)
        r = _gen(link / inside.name, HOST)
        assert r.returncode == 2 and not inside.exists()
    finally:
        shutil.rmtree(inside, ignore_errors=True)                                           # 脚本被改坏时也不在仓库里留下私钥
    other_repo = scratch / "repo"
    other_repo.mkdir()
    subprocess.run(["git", "init", "-q", str(other_repo)], check=True)
    r = _gen(other_repo / "deep/tls", HOST)
    assert r.returncode == 2 and not (other_repo / "deep").exists()
    wt = scratch / "wt"                                                                     # 工作树：.git 是文件
    wt.mkdir()
    (wt / ".git").write_text("gitdir: /nowhere\n")
    r = _gen(wt / "tls", HOST)
    assert r.returncode == 2 and not (wt / "tls").exists()
    assert _gen(scratch / "tls", HOST, "30").returncode == 0
    before = {p.name: p.read_bytes() for p in (scratch / "tls").iterdir()}
    r = _gen(scratch / "tls", HOST, "30")
    assert r.returncode == 2 and "不覆盖" in r.stderr
    assert {p.name: p.read_bytes() for p in (scratch / "tls").iterdir()} == before
    for hosts in ("*.lan", "a.lan,,b.lan", "fe80::1", "300.1.1.1", "a_b.lan", "a.lan,a.lan", "-a.lan"):
        r = _gen(scratch / "bad", hosts, "30")
        assert r.returncode == 2 and not (scratch / "bad").exists(), hosts
    for days in (("0",), ("abc",), ("4000",), ("30", "10")):
        r = _gen(scratch / "bad", HOST, *days)
        assert r.returncode == 2 and not (scratch / "bad").exists(), days


def test_gen_ca_never_prints_or_copies_private_keys():
    s = GEN_CA.read_text(encoding="utf-8")
    assert not re.search(r"\b(cat|less|more|head|tail|cp|scp|curl)\b[^\n]*\.key", s)
    assert "-passout" not in s and "-passin" not in s and "-nodes" not in s


def test_gen_keystore_ps1_static_checks():
    raw = PS1.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")                                                  # Windows PowerShell 5.1 按 BOM 认 UTF-8，否则中文会乱
    s = raw.decode("utf-8-sig")
    code = "\n".join(line for line in s.splitlines() if not line.lstrip().startswith("#"))
    code = re.sub(r"<#.*?#>", "", code, flags=re.S)
    assert not re.search(r"\$[\w:]*pass", code, re.I), "脚本里不许有口令变量"
    for bad in ("-storepass", "-keypass", "-srcstorepass", "-deststorepass", "Read-Host", "SecureString", "QM_KEYSTORE_PASS", "Get-Credential",
                "Out-File", "Set-Content", "Add-Content", "Start-Transcript"):
        assert bad.lower() not in code.lower(), bad
    gen = code.index("-genkeypair")
    for guard in ("Get-GitRepoRoot $parent", "Test-Path -LiteralPath $full", "if ($repo) { Stop-WithError", "if ($CheckOnly)"):
        assert guard in code and code.index(guard) < gen, guard                              # 拒绝仓库路径、不覆盖、-CheckOnly 都在生成之前
    assert "-storetype PKCS12" in code and "-alias $Alias" in code and "[string]$Alias = 'qmm'" in code
    assert "(\\d+)" in code and "-lt 17" in code                                             # 要 JDK 17
    keytool_calls = [ln for ln in code.splitlines() if "& $keytool" in ln]
    assert len(keytool_calls) == 2 and all("pass" not in ln.lower() for ln in keytool_calls)
