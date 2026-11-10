#!/usr/bin/env bash
# 生成装机验证用的测试证书。全部放在仓库之外的目录里，私钥不进仓库，也不进安装包。
#
# 用法：bash scripts/probe/make_test_ca.sh <输出目录> [额外的主机名或 IP ...]
#   输出目录必须在仓库之外。默认已包含 10.0.2.2（模拟器看到的本机）、127.0.0.1、localhost。
#   真机验证时把电脑的局域网 IP 作为额外参数给出。
#
# 产出：
#   trusted_ca.pem      测试 CA 的公钥证书。只有这一个文件会被打进测试应用。
#   trusted_ca.key      测试 CA 的私钥。留在本目录。
#   server.pem/.key     由测试 CA 签发的服务端证书，测试端点的"该通过"端口使用。
#   other_ca.pem/.key   另一张 CA，应用不信任它。
#   other_server.pem/.key  由另一张 CA 签发的服务端证书，"该被拒"端口使用。
# 证书有效期 30 天，只用于验证。
set -euo pipefail

out="${1:?要给出输出目录（必须在仓库之外）}"
shift || true
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here" && git rev-parse --show-toplevel || true)"
mkdir -p "$out"
out="$(cd "$out" && pwd)"
# Git Bash 下两种路径写法（/d/x 和 D:/x）要先统一再比较
norm() { if command -v cygpath >/dev/null 2>&1; then cygpath -m "$1"; else printf %s "$1"; fi; }
out_n="$(norm "$out")"
if [ -n "$repo" ]; then
  repo="$(norm "$repo")"
  case "$out_n/" in
    "$repo"/*) echo "输出目录在仓库里，拒绝生成：$out" >&2; exit 2 ;;
  esac
fi

export MSYS_NO_PATHCONV=1
san="DNS:localhost,IP:127.0.0.1,IP:10.0.2.2"
for h in "$@"; do
  if [[ "$h" =~ ^[0-9.]+$ ]]; then san="$san,IP:$h"; else san="$san,DNS:$h"; fi
done

cd "$out"
umask 077

# 不依赖系统的 openssl 配置（有的机器上环境变量指向一个不存在的文件）
printf '[req]
distinguished_name=dn
[dn]
' > openssl_min.cnf
export OPENSSL_CONF="$out_n/openssl_min.cnf"

mk_ca() { # 名称 主题
  openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -sha256 -days 30 \
    -keyout "$1.key" -out "$1.pem" -subj "$2" \
    -addext "basicConstraints=critical,CA:TRUE,pathlen:0" -addext "keyUsage=critical,keyCertSign,cRLSign"
}
mk_leaf() { # 名称 CA名称
  openssl req -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -sha256 \
    -keyout "$1.key" -out "$1.csr" -subj "/CN=qm-probe-endpoint"
  printf 'subjectAltName=%s\nbasicConstraints=CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\n' "$san" > "$1.ext"
  openssl x509 -req -in "$1.csr" -CA "$2.pem" -CAkey "$2.key" -CAcreateserial -sha256 -days 30 \
    -extfile "$1.ext" -out "$1.pem"
  rm -f "$1.csr" "$1.ext"
}

mk_ca trusted_ca "/CN=QM Probe Test CA (trusted)"
mk_ca other_ca "/CN=QM Probe Test CA (other)"
mk_leaf server trusted_ca
mk_leaf other_server other_ca
rm -f ./*.srl openssl_min.cnf

echo "已生成到：$out"
echo "主机名和 IP：$san"
echo "打进测试应用的只有：$out/trusted_ca.pem"
