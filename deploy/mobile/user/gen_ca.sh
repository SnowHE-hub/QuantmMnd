#!/usr/bin/env bash
# 生成手机网关用的私有 CA 和网关服务器证书（装机清单 A2）。由站长本人运行，产物放在仓库外。
#
# 用法：
#   bash gen_ca.sh <输出目录> <主机名或 IP，逗号分隔> [服务器证书有效天数，默认 825] [CA 有效天数，默认 3650]
# 例子：
#   bash gen_ca.sh ~/.config/qmm/tls qm-gw.lan,192.168.1.20 825
#
# 产物（输出目录 700，私钥 600）：
#   ca.crt      CA 证书（公钥）。构建时 -PqmGwCa= 指向它；装机清单 B2 的第 ③ 处指纹就是它
#   ca.key      CA 私钥。只在重新签发服务器证书时用；生成后离线备份，并从这台电脑上挪走（见 README）
#   server.crt  网关服务器证书（叶子证书，由 ca.key 签发，SAN 是给的主机名和 IP）
#   server.key  网关服务器私钥。nginx 的 ssl_certificate_key，或网关自己的 --tls-key
#
# 和网关对齐（quantmind/v2/mobile_gw/__main__.py、docs/v2/mobile_gateway.md 第 9 节）：
#   - 网关和 nginx 都只开 TLS 1.3。TLS 1.3 不限制证书的密钥类型，这里用 ECDSA P-256 + SHA-256：
#     Python ssl（网关 --tls-cert/--tls-key）、nginx、Android 都支持，签名短、握手快。
#   - 服务器私钥不加口令：网关和 nginx 启动时直接读，不会问口令。保护靠 600 权限和放在仓库外。
#   - 证书都是 PEM。ca.crt 里只有证书，没有私钥（客户端构建会拒绝含 PRIVATE KEY 的文件）。
#   - SAN 只收 IPv4 地址和主机名 [A-Za-z0-9.-]（与客户端构建对 -PqmGwHost 的要求一致），不收通配符。
#
# 这个脚本不读、不打印任何私钥内容；只打印 CA 证书和服务器证书的 SHA-256 指纹、SAN 和到期时间。
set -euo pipefail
umask 077

die() { echo "gen_ca.sh：$*" >&2; exit 2; }

[ $# -ge 2 ] && [ $# -le 4 ] || die "用法：bash gen_ca.sh <输出目录> <主机名或 IP，逗号分隔> [服务器证书天数，默认 825] [CA 天数，默认 3650]"
OUT=$1
HOSTS=$2
DAYS=${3:-825}
CA_DAYS=${4:-3650}

command -v openssl > /dev/null || die "找不到 openssl。WSL 里装 openssl；Git Bash 自带。"
ver=$(openssl version | awk '{print $2}')
case $ver in
  0.*|1.0.*|1.1.0*) die "openssl 版本太旧（$ver），至少要 1.1.1（要用 -addext）。" ;;
esac

case $DAYS in ''|*[!0-9]*) die "服务器证书天数要是正整数：$DAYS" ;; esac
case $CA_DAYS in ''|*[!0-9]*) die "CA 天数要是正整数：$CA_DAYS" ;; esac
[ "$DAYS" -ge 1 ] && [ "$DAYS" -le 3650 ] || die "服务器证书天数要在 1 到 3650 之间：$DAYS"
[ "$CA_DAYS" -ge "$DAYS" ] && [ "$CA_DAYS" -le 7300 ] || die "CA 天数要不少于服务器证书天数、不超过 7300：$CA_DAYS"

# ---- SAN：主机名写成 DNS:，IPv4 写成 IP:
SAN=""
CN=""
IFS=',' read -r -a items <<< "$HOSTS"
[ ${#items[@]} -ge 1 ] || die "至少要给一个主机名或 IP"
for h in "${items[@]}"; do
  h=${h//[[:space:]]/}
  [ -n "$h" ] || die "主机名或 IP 列表里有空项：$HOSTS"
  if [[ $h =~ ^([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})$ ]]; then
    for o in "${BASH_REMATCH[@]:1}"; do [ "$o" -le 255 ] || die "不是合法的 IPv4 地址：$h"; done
    entry="IP:$h"
  elif [[ $h =~ ^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$ ]] && [ ${#h} -le 253 ]; then
    entry="DNS:$h"
  else
    die "只收 IPv4 地址和主机名（字母、数字、点、连字符；不收通配符和 IPv6）：$h"
  fi
  case ",$SAN," in *",$entry,"*) die "重复的主机名或 IP：$h" ;; esac
  SAN=${SAN:+$SAN,}$entry
  [ -n "$CN" ] || CN=$h
done

# ---- 输出目录：必须在任何 git 仓库之外；已有产物不覆盖
mkdir_parent=$OUT
while [ ! -e "$mkdir_parent" ]; do mkdir_parent=$(dirname "$mkdir_parent"); done
[ -d "$mkdir_parent" ] || die "输出目录的上级不是目录：$mkdir_parent"
if command -v git > /dev/null && git -C "$mkdir_parent" rev-parse --is-inside-work-tree > /dev/null 2>&1; then
  die "输出目录在 git 仓库里（$(git -C "$mkdir_parent" rev-parse --show-toplevel)）。私钥和证书只能放在任何仓库之外。"
fi
d=$(cd "$mkdir_parent" && pwd -P)
while :; do                                                     # 没有 git 命令时也查：往上找 .git
  [ -e "$d/.git" ] && die "输出目录在 git 仓库里（$d）。私钥和证书只能放在任何仓库之外。"
  [ "$d" = / ] && break
  d=$(dirname "$d")
done
for f in ca.key ca.crt server.key server.crt; do
  [ ! -e "$OUT/$f" ] || die "$OUT/$f 已经存在。不覆盖：换一个空目录，或先把旧的离线备份后自己挪走。"
done
mkdir -p "$OUT"
chmod 700 "$OUT"
OUT=$(cd "$OUT" && pwd -P)

windows=0
case $(uname -s) in MINGW*|MSYS*|CYGWIN*) windows=1 ;; esac

check_600() {
  local f=$1 m
  chmod 600 "$f"
  m=$(stat -c %a "$f" 2> /dev/null || echo "?")
  if [ "$m" != 600 ]; then
    if [ $windows = 1 ]; then
      echo "注意：Windows 文件系统上 chmod 不起作用（$f 现在是 $m）。用 icacls 只给自己读写：" >&2
      echo "  icacls \"$(cygpath -w "$f" 2> /dev/null || echo "$f")\" /inheritance:r /grant:r \"%USERNAME%:F\"" >&2
    else
      rm -f "$OUT/ca.key" "$OUT/server.key"
      die "$f 的权限设不成 600（现在是 $m），可能是在 /mnt/c 这类 Windows 盘上。已删掉生成的私钥；换到 WSL 自己的目录（例如 ~/.config/qmm/tls）再跑。"
    fi
  fi
}

TMP=$(mktemp -d "$OUT/.gen.XXXXXX")
trap 'rm -rf "$TMP"' EXIT

# ---- CA
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$OUT/ca.key" 2> /dev/null
check_600 "$OUT/ca.key"
# 扩展全部写在自己的配置文件里，不用系统 openssl.cnf 的缺省段（各版本、Git Bash 自带的那份都不一样）
cat > "$TMP/ca.cnf" << EOF
[req]
distinguished_name = dn
prompt = no
x509_extensions = v3_ca
[dn]
CN = QuantMind mobile private CA
[v3_ca]
basicConstraints = critical,CA:TRUE,pathlen:0
keyUsage = critical,keyCertSign,cRLSign
subjectKeyIdentifier = hash
EOF
openssl req -x509 -new -key "$OUT/ca.key" -sha256 -days "$CA_DAYS" -config "$TMP/ca.cnf" -out "$OUT/ca.crt"
chmod 644 "$OUT/ca.crt"

# ---- 服务器证书
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$OUT/server.key" 2> /dev/null
check_600 "$OUT/server.key"
cat > "$TMP/csr.cnf" << EOF
[req]
distinguished_name = dn
prompt = no
[dn]
CN = $CN
EOF
openssl req -new -key "$OUT/server.key" -sha256 -config "$TMP/csr.cnf" -out "$TMP/server.csr"
cat > "$TMP/ext.cnf" << EOF
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=serverAuth
subjectAltName=$SAN
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid
EOF
openssl x509 -req -in "$TMP/server.csr" -CA "$OUT/ca.crt" -CAkey "$OUT/ca.key" -set_serial "0x$(openssl rand -hex 16)" \
  -days "$DAYS" -sha256 -extfile "$TMP/ext.cnf" -out "$OUT/server.crt" 2> "$TMP/x509.log" || { cat "$TMP/x509.log" >&2; die "签发服务器证书失败"; }
chmod 644 "$OUT/server.crt"

# ---- 自查：链能验过；私钥和证书配对；ca.crt 里没有私钥
openssl verify -CAfile "$OUT/ca.crt" "$OUT/server.crt" > /dev/null || die "服务器证书没有通过 CA 校验（不应发生）"
[ "$(openssl x509 -in "$OUT/server.crt" -noout -pubkey | openssl sha256)" = "$(openssl pkey -in "$OUT/server.key" -pubout | openssl sha256)" ] \
  || die "服务器私钥和证书对不上（不应发生）"
! grep -q 'PRIVATE KEY' "$OUT/ca.crt" "$OUT/server.crt" || die "证书文件里出现了私钥（不应发生）"

echo "生成好了：$OUT"
echo "  ca.crt      CA 证书（公钥）。构建时用 -PqmGwCa=$OUT/ca.crt"
echo "  ca.key      CA 私钥（600）。现在就离线备份，然后从这台电脑上挪走"
echo "  server.crt  网关服务器证书，SAN：$SAN，有效 $DAYS 天"
echo "  server.key  网关服务器私钥（600）"
echo
echo "CA 证书的 SHA-256 指纹（装机清单 A2 要记下的值；B2 的三处都要等于它）："
openssl x509 -in "$OUT/ca.crt" -noout -fingerprint -sha256
echo
echo "服务器证书："
openssl x509 -in "$OUT/server.crt" -noout -fingerprint -sha256
openssl x509 -in "$OUT/server.crt" -noout -enddate
