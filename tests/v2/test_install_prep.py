"""装机准备脚本（deploy/mobile/user/）的测试。

gen_ca.sh：在仓库外的临时目录里真的跑一遍（openssl），CA 私钥的口令由 openssl 在终端里问：测试开一个伪终端（pty），
像人一样在提示出现时输入，脚本本身拿不到口令。生成的证书由网关自己的 serve() 加载，只信任这张 CA 的客户端
（Python ssl 和 openssl s_client）能完成 TLS 1.3 握手；SAN 不匹配、换一张 CA、只会 TLS 1.2 都握不上。
临时目录里有私钥，测试结束当场删掉（不留给 pytest 的 tmp 保留）。

gen_keystore.ps1：只做静态检查（不运行，不生成任何密钥）：拒绝仓库路径的检查在调用 keytool 之前；脚本里没有任何口令变量、
不把口令传给 keytool、不读口令；生成之后用 icacls 收紧权限。
"""
from __future__ import annotations

import hashlib
import os
import pty
import re
import secrets
import select
import shutil
import socket
import ssl
import subprocess
import tempfile
import termios
import threading
import time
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
PHRASE = "qm-test-ca-phrase-" + secrets.token_hex(4)                       # 只在这次测试里用；生成的 CA 当场删掉
needs_openssl = pytest.mark.skipif(shutil.which("openssl") is None or shutil.which("bash") is None, reason="没有 openssl 或 bash")


def _gen(out: Path, hosts: str, *days: str, env: dict | None = None) -> subprocess.CompletedProcess:
    """没有终端：走不到问口令那一步的情形（参数、路径被拒）。新会话、没有控制终端：万一走到了问口令，openssl 读不到口令马上失败，不会卡住。"""
    return subprocess.run(["bash", str(GEN_CA), str(out), hosts, *days], capture_output=True, text=True, timeout=50,
                          env=env, stdin=subprocess.DEVNULL, start_new_session=True)


ECHO_STEADY_S = 0.5               # 回显要连续关着这么久才写口令（和网关分支 GW-D7 的 test_install_prep 相同）


def _wait_echo_off(fd: int, limit: float = 5.0, steady: float = ECHO_STEADY_S) -> bool:
    """像人一样，等 openssl 关掉回显再输入口令（D8 第 14.2 节）。openssl 先打印提示、再关回显；一看到提示就写，偶尔会抢在关回显
    之前，伪终端把口令回显出来，“口令不出现在输出里”就偶发失败（Judge 复核 fb90cb9 的 N2：钉在一个核上 20 次失败 15 次）。
    Linux 上伪终端主端和从端共用一份 termios，从主端就能读到 ECHO 位。
    回显要**连续关着 steady 秒**才算数：只看到“关了一下”就写，会放过“关掉之后、读之前又打开”的程序。中途又打开就重新等。
    最多等 limit 秒。返回 True = 等到了；False = 没等到（调用方判失败），或者终端已经关了。"""
    end = time.time() + limit
    off_since = None
    while time.time() < end:
        try:
            off = not termios.tcgetattr(fd)[3] & termios.ECHO
        except termios.error:                                                   # 子进程已经退出、终端关了
            return False
        now = time.time()
        if not off:
            off_since = None
        elif off_since is None:
            off_since = now
        if off_since is not None and now - off_since >= steady:
            return True
        time.sleep(0.01)
    return False


def _gen_tty(out: Path, hosts: str, *days: str, answers=(PHRASE,) * 4, env: dict | None = None, timeout: float = 40,
             echo_wait: float = 5.0) -> tuple[int, str, int]:
    """在伪终端里运行，openssl 每问一次口令就按顺序输入 answers 里的一项。返回 (退出码, 终端上的全部输出, 被问了几次)。
    每次输入之前先等回显稳定地关掉（最多 echo_wait 秒）；**等不到就杀掉子进程、判失败**，不写口令。网关分支 GW-D7 的驱动等不到
    也照样写、靠回显让后面的断言失败；这里更严，直接失败（D8 第 14.2 节）。"""
    pid, fd = pty.fork()
    if pid == 0:                                                                # 子进程：伪终端就是它的控制终端，openssl 从 /dev/tty 读口令
        try:
            os.execvpe("bash", ["bash", str(GEN_CA), str(out), hosts, *days], env or dict(os.environ))
        finally:
            os._exit(127)
    buf, asked, deadline = b"", 0, time.time() + timeout
    try:
        while time.time() < deadline:
            r, _, _ = select.select([fd], [], [], 0.5)
            if fd in r:
                try:
                    chunk = os.read(fd, 4096)
                except OSError:                                                 # 子进程退出、终端关闭
                    break
                if not chunk:
                    break
                buf += chunk
            tail = buf.split(b"pass phrase")
            if len(tail) - 1 > asked and b":" in tail[-1]:                     # 出现了一个新的口令提示
                if not _wait_echo_off(fd, echo_wait):
                    os.kill(pid, 9)
                    os.waitpid(pid, 0)
                    raise AssertionError(f"第 {asked + 1} 次问口令时，{echo_wait} 秒内回显没有稳定关掉：不写口令，判失败。输出：\n"
                                         + buf.decode("utf-8", "replace"))
                os.write(fd, (answers[asked] if asked < len(answers) else "").encode() + b"\n")
                asked += 1
        else:
            os.kill(pid, 9)
    finally:
        os.close(fd)
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status), buf.decode("utf-8", "replace"), asked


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
def test_gen_ca_outputs_formats_permissions_and_encrypted_ca_key(scratch):
    rc, out_text, asked = _gen_tty(scratch / "tls", f"{HOST},127.0.0.1", "30")
    assert rc == 0, out_text
    assert asked == 4                                                           # 生成两遍、CA 自签一遍、签发服务器证书一遍
    assert PHRASE not in out_text                                               # 口令不回显、不打印
    out = scratch / "tls"
    assert sorted(p.name for p in out.iterdir()) == ["ca.crt", "ca.key", "server.crt", "server.key"]        # 临时文件、探测文件已删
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
    ca_pem = (out / "ca.key").read_bytes()                                      # CA 私钥加密，没有口令打不开
    assert ca_pem.startswith(b"-----BEGIN ENCRYPTED PRIVATE KEY-----")
    with pytest.raises(TypeError):
        load_pem_private_key(ca_pem, password=None)
    with pytest.raises(ValueError):
        load_pem_private_key(ca_pem, password=b"wrong")
    for pem, pw in ((ca_pem, PHRASE.encode()), ((out / "server.key").read_bytes(), None)):   # 服务器私钥不加密（网关、nginx 启动时直接读）
        key = load_pem_private_key(pem, password=pw)
        assert isinstance(key, ec.EllipticCurvePrivateKey) and key.curve.name == "secp256r1"
    assert key.public_key().public_numbers() == srv.public_key().public_numbers()
    fp = hashlib.sha256(ca.public_bytes(Encoding.DER))
    want = ":".join(f"{b:02X}" for b in fp.digest())
    assert f"sha256 Fingerprint={want}" in out_text                             # 和构建写出的 gw_ca_sha256.txt、openssl x509 -fingerprint 同一格式
    assert "PRIVATE KEY-----" not in out_text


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
    assert _gen_tty(scratch / "tls", f"{HOST},127.0.0.1", "30")[0] == 0
    assert _gen_tty(scratch / "other", HOST, "30")[0] == 0                                  # 另一张 CA，同样的主机名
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
def test_gen_ca_wrong_ca_phrase_at_signing_leaves_nothing_behind(scratch):
    """签发服务器证书时 CA 口令输错：这一次生成的文件全部删掉，这次建的目录也删掉，可以直接重跑。"""
    rc, text, asked = _gen_tty(scratch / "a/tls", HOST, "30", answers=(PHRASE, PHRASE, PHRASE, "wrong-" + PHRASE))
    assert rc == 2 and asked == 4 and "签发服务器证书失败" in text
    assert not (scratch / "a/tls").exists()
    pre = scratch / "pre"                                                       # 目录原来就有（里面有别的文件）：只删这次生成的
    pre.mkdir()
    (pre / "notes.txt").write_text("x")
    rc, text, _ = _gen_tty(pre, HOST, "30", answers=(PHRASE, PHRASE, "wrong-" + PHRASE))
    assert rc == 2 and "CA 自签失败" in text
    assert sorted(p.name for p in pre.iterdir()) == ["notes.txt"]
    assert _gen_tty(scratch / "a/tls", HOST, "30")[0] == 0                    # 重跑成功


def _fake_bin(d: Path, name: str, body: str) -> dict:
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text("#!/bin/bash\n" + body)
    (d / name).chmod(0o755)
    return {**os.environ, "PATH": f"{d}:{os.environ['PATH']}"}


# 假 openssl（只在下面这条测试的临时目录里；照网关分支 GW-D7 的同名测试写）：凡是要问 CA 口令的调用，自己在 /dev/tty 上问，
# 再把口令用 -pass/-passin 交给真的 openssl。口令因此短暂出现在命令行参数里：它是只在这次测试里用的随机串，生成的 CA 当场删掉。
# FAKE_ECHO=off：先关回显再读（真 openssl 的做法）；on：一直不关回显；flicker：关回显 0.2 秒后又打开，然后才读。
FAKE_OPENSSL = r"""REAL=__REAL__
ask() {
  printf '%s' "$1" > /dev/tty
  case "$FAKE_ECHO" in
    off) stty -echo < /dev/tty;;
    flicker) stty -echo < /dev/tty; sleep 0.2; stty echo < /dev/tty;;
  esac
  IFS= read -r p < /dev/tty
  if [ "$FAKE_ECHO" = off ]; then stty echo < /dev/tty; printf '\n' > /dev/tty; fi
}
has() { local x; for x in "${@:2}"; do [ "$x" = "$1" ] && return 0; done; return 1; }
case "$1" in
  genpkey)
    if has -aes256 "$@"; then ask "Enter PEM pass phrase:"; a=$p; ask "Verifying - Enter PEM pass phrase:"
      [ "$a" = "$p" ] || { echo "Verify failure" >&2; exit 1; }; exec "$REAL" "$@" -pass "pass:$a"; fi ;;
  req)
    if printf '%s\n' "$@" | grep -q 'ca\.key$'; then ask "Enter pass phrase for ca.key:"; exec "$REAL" "$@" -passin "pass:$p"; fi ;;
  x509)
    if has -CAkey "$@"; then ask "Enter pass phrase for ca.key:"; exec "$REAL" "$@" -passin "pass:$p"; fi ;;
esac
exec "$REAL" "$@"
"""


@needs_openssl
@pytest.mark.parametrize("mode", ["off", "on", "flicker"])
def test_pty_driver_fails_whenever_the_program_does_not_keep_echo_off(scratch, mode):
    """测的是测试自己的伪终端驱动（_gen_tty，D8 第 14.2 节）：问口令的程序没有把回显稳定地关掉，驱动就判失败，不写口令。
    off：正常，四次都等到回显关掉再写，口令不出现在输出里。on：一直不关回显。flicker：关 0.2 秒又打开再读（只等“关了一下”
    的驱动会放过它）。后两种必须失败。网关分支 GW-D7 的驱动等不到也照样写口令，这里更严：直接失败。"""
    real = shutil.which("openssl")
    env = _fake_bin(scratch / "bin", "openssl", FAKE_OPENSSL.replace("__REAL__", real)) | {"FAKE_ECHO": mode}
    if mode == "off":
        rc, text, asked = _gen_tty(scratch / "tls", HOST, "30", env=env, echo_wait=1.5)
        assert rc == 0 and asked == 4, text
        assert PHRASE not in text
    else:
        with pytest.raises(AssertionError, match="回显"):
            _gen_tty(scratch / "tls", HOST, "30", env=env, echo_wait=1.5)


@needs_openssl
def test_gen_ca_stops_before_any_key_when_the_directory_cannot_hold_600(scratch):
    """探测文件设不成 600（模拟 /mnt/c）：一个私钥都不生成，这次建的目录也删掉。"""
    env = _fake_bin(scratch / "bin", "stat", 'if [[ "$*" == *.perm_probe* ]]; then echo 777; else exec /usr/bin/stat "$@"; fi\n')
    r = _gen(scratch / "x/tls", HOST, "30", env=env)
    assert r.returncode == 2 and "没有生成任何私钥" in r.stderr
    assert not (scratch / "x").exists() or not any((scratch / "x").rglob("*"))


@needs_openssl
def test_gen_ca_deletes_generated_keys_when_a_key_cannot_be_set_to_600(scratch):
    """Judge 的变异 I06：探测之后私钥本身设不成 600 时，刚生成的私钥要删掉，不留在盘上。"""
    env = _fake_bin(scratch / "bin", "stat", 'if [[ "$*" == *ca.key* ]]; then echo 777; else exec /usr/bin/stat "$@"; fi\n')
    rc, text, asked = _gen_tty(scratch / "y/tls", HOST, "30", env=env)
    assert rc == 2 and asked == 2 and "设不成 600" in text
    assert not (scratch / "y/tls").exists()
    env = _fake_bin(scratch / "bin2", "stat", 'if [[ "$*" == *server.key* ]]; then echo 777; else exec /usr/bin/stat "$@"; fi\n')
    rc, text, asked = _gen_tty(scratch / "z/tls", HOST, "30", env=env)
    assert rc == 2 and asked == 3
    assert not (scratch / "z/tls").exists()


@needs_openssl
@pytest.mark.skipif(not Path("/mnt/c/Windows").is_dir(), reason="不在 WSL 里，或者没有挂 C 盘")
def test_gen_ca_on_a_windows_drive_writes_no_key_at_all():
    base = Path(os.environ.get("TEMP_WIN", "/mnt/c/Windows/Temp"))
    if not os.access(base, os.W_OK):
        pytest.skip("Windows 临时目录不可写")
    d = base / f"qm_genca_{secrets.token_hex(4)}"
    try:
        r = _gen(d / "tls", HOST, "30")
        assert r.returncode == 2 and "没有生成任何私钥" in r.stderr
        assert not list(d.rglob("*.key")) and not (d / "tls").exists()
    finally:
        shutil.rmtree(d, ignore_errors=True)


@needs_openssl
@pytest.mark.parametrize("fake", ["uname", "msystem"])
def test_gen_ca_only_runs_in_wsl(scratch, fake):
    """主控裁决 S1：Git Bash、MSYS、Cygwin 下直接拒绝（在那里私钥的权限由 Windows 决定）。"""
    if fake == "uname":
        env = _fake_bin(scratch / "bin", "uname", 'echo MINGW64_NT-10.0-26200\n')
    else:
        env = {**os.environ, "MSYSTEM": "MINGW64"}
    r = _gen(scratch / "tls", HOST, "30", env=env)
    assert r.returncode == 2 and "只支持在 WSL 里运行" in r.stderr and not (scratch / "tls").exists()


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
    assert _gen_tty(scratch / "tls", HOST, "30")[0] == 0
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


def test_gen_ca_never_takes_prints_or_copies_secrets():
    s = GEN_CA.read_text(encoding="utf-8")
    assert not re.search(r"\b(cat|less|more|tail|cp|scp|curl)\b[^\n]*\.key", s)
    assert not re.search(r"-pass(in|out)?\b", s) and "-nodes" not in s and "-noenc" not in s   # 口令只由 openssl 自己在终端里问
    assert "-aes256 -out \"$OUT/ca.key\"" in s                                               # CA 私钥加密
    assert re.search(r"genpkey[^\n]*-out \"\$OUT/server\.key\"", s) and "-aes256 -out \"$OUT/server.key\"" not in s


def test_gen_keystore_ps1_static_checks():
    raw = PS1.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")                                                  # Windows PowerShell 5.1 按 BOM 认 UTF-8，否则中文会乱
    s = raw.decode("utf-8-sig")
    code = "\n".join(line for line in s.splitlines() if not line.lstrip().startswith("#"))
    code = re.sub(r"<#.*?#>", "", code, flags=re.S)
    assert not re.search(r"\$[\w:]*pass", code, re.I), "脚本里不许有口令变量"
    for bad in ("-storepass", "-keypass", "-srcstorepass", "-deststorepass", "Read-Host", "SecureString", "QM_KEYSTORE_PASS", "Get-Credential",
                "Out-File", "Set-Content", "Add-Content"):
        assert bad.lower() not in code.lower(), bad
    assert not re.search(r"^\s*Start-Transcript", code, re.M | re.I)
    gen = code.index("-genkeypair")
    for guard in ("Get-GitRepoRoot $parent", "Test-Path -LiteralPath $full", "if ($repo) { Stop-WithError", "if ($CheckOnly)",
                  "[Console]::IsOutputRedirected -or [Console]::IsInputRedirected", "$Host.Name -ne 'ConsoleHost'"):
        assert guard in code and code.index(guard) < gen, guard                              # 拒绝仓库路径、不覆盖、-CheckOnly 都在生成之前
    assert "-storetype PKCS12" in code and "-alias $Alias" in code and "[string]$Alias = 'qmm'" in code
    assert "(\\d+)" in code and "-lt 17" in code                                             # 要 JDK 17
    keytool_calls = [ln for ln in code.splitlines() if "& $keytool" in ln]
    assert len(keytool_calls) == 2 and all("pass" not in ln.lower() for ln in keytool_calls)
    acl = [ln for ln in code.splitlines() if re.match(r"\s*& icacls \$full ", ln)]          # Judge 的变异 I11：生成之后收紧 keystore 的权限
    assert len(acl) == 1 and "/inheritance:r" in acl[0] and "/grant:r" in acl[0] and ":(F)" in acl[0]
    assert gen < code.index(acl[0]) < code.index("-exportcert")
    # Judge K11：检测到重定向或非控制台宿主之后要真的停下（Stop-WithError，或者非 0 的 exit），只打警告不算
    guard = re.search(r"^if \(\[Console\]::IsOutputRedirected[^\n]*\{\n(.*?)\n\}", code, re.M | re.S)
    assert guard and guard.start() < gen
    stmts = [ln.strip() for ln in guard.group(1).splitlines() if ln.strip()]
    assert stmts and all(re.match(r"(Stop-WithError\b|exit\s+[1-9]\d*\b)", x) for x in stmts), stmts
    stop = re.search(r"^function Stop-WithError\([^)]*\) \{\n(.*?)\n\}", code, re.M | re.S)       # 而 Stop-WithError 本身以非 0 退出
    assert stop and re.search(r"^\s*exit\s+[1-9]\d*\s*$", stop.group(1), re.M)
