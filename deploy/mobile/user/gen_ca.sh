#!/usr/bin/env bash
# 生成手机网关用的私有 CA 和网关服务器证书（装机清单 A2）。由站长本人在 WSL 里运行，产物放在仓库外。
#
# 用法（只在 WSL 里跑；Git Bash、MSYS、Cygwin 直接拒绝）：
#   bash gen_ca.sh <输出目录> <主机名或 IP，逗号分隔> [服务器证书有效天数，默认 825] [CA 有效天数，默认 3650]
# 例子：
#   bash gen_ca.sh ~/.config/qmm/tls qm-gw.lan,192.168.1.20 825
#
# 口令：CA 私钥用 AES-256 加密，口令由 openssl 自己在终端里问，一共四次：生成时两遍，CA 自签一遍，签发服务器证书再一遍。
# 本脚本不接收、不打印、不保存口令。服务器私钥不加口令（网关、nginx 启动时直接读）。
#
# 产物（输出目录 700，私钥 600）：
#   ca.crt      CA 证书（公钥）。构建时 -PqmGwCa= 指向它；装机清单 B2 的第 ③ 处指纹就是它
#   ca.key      CA 私钥（加密）。按 D14 不备份：网关和手机都走通后用 shred 销毁（SSD、vhdx 上只能尽力而为，见 README 和
#               docs/v2/sensitive_crypt_backup.md 第 12.1 节）。到期或地址变了：重新生成 CA，用新的 ca.crt 重新构建 App，每台手机重装
#   server.crt  网关服务器证书（叶子证书，由 ca.key 签发，SAN 是给的主机名和 IP）
#   server.key  网关服务器私钥（不加密）。nginx 的 ssl_certificate_key，或网关自己的 --tls-key
#
# 和网关对齐（quantmind/v2/mobile_gw/__main__.py、docs/v2/mobile_gateway.md 第 9 节）：
#   - 网关和 nginx 都只开 TLS 1.3。TLS 1.3 不限制证书的密钥类型，这里用 ECDSA P-256 + SHA-256：
#     Python ssl（网关 --tls-cert/--tls-key）、nginx、Android 都支持，签名短、握手快。
#   - 证书都是 PEM。ca.crt 里只有证书，没有私钥（客户端构建会拒绝含 PRIVATE KEY 的文件）。
#   - SAN 只收 IPv4 地址和主机名 [A-Za-z0-9.-]（与客户端构建对 -PqmGwHost 的要求一致），不收通配符。
#
# 在生成任何私钥之前，先在输出目录里用一个空的探测文件试 chmod 600：设不成（例如 /mnt/c 这类 Windows 盘）就停下，
# 私钥一个字节都不落盘。中途任何一步失败，这一次生成的文件全部删掉（这些文件在运行前都不存在）。
# 这个脚本不读、不打印任何私钥内容；只打印 CA 证书和服务器证书的 SHA-256 指纹、SAN 和到期时间。
set -euo pipefail
umask 077

die() { echo "gen_ca.sh：$*" >&2; exit 2; }

case "$(uname -s)" in MINGW*|MSYS*|CYGWIN*) die "只支持在 WSL 里运行（这里是 $(uname -s)）。Git Bash、MSYS、Cygwin 下私钥的权限由 Windows 决定，设不成 600。请在 WSL 里运行。" ;; esac
[ -z "${MSYSTEM:-}" ] || die "只支持在 WSL 里运行（检测到 MSYSTEM=$MSYSTEM）。请在 WSL 里运行。"

[ $# -ge 2 ] && [ $# -le 4 ] || die "用法：bash gen_ca.sh <输出目录> <主机名或 IP，逗号分隔> [服务器证书天数，默认 825] [CA 天数，默认 3650]"
OUT=$1
HOSTS=$2
DAYS=${3:-825}
CA_DAYS=${4:-3650}

command -v openssl > /dev/null || die "找不到 openssl。在 WSL 里装：sudo apt install openssl"
ver=$(openssl version | awk '{print $2}')
case $ver in
  0.*|1.0.*|1.1.0*) die "openssl 版本太旧（$ver），至少要 1.1.1。" ;;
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
d=$(cd "$mkdir_parent" && pwd -P)
while :; do                                                     # 解析符号链接之后往上找 .git（目录或文件，工作树的 .git 是文件）；不依赖 git 命令
  [ -e "$d/.git" ] && die "输出目录在 git 仓库里（$d）。私钥和证书只能放在任何仓库之外。"
  [ "$d" = / ] && break
  d=$(dirname "$d")
done
for f in ca.key ca.crt server.key server.crt; do
  [ ! -e "$OUT/$f" ] || die "$OUT/$f 已经存在。不覆盖：换一个空目录，或先把旧的自己挪走（旧的 ca.key 按 D14 不备份，用 shred 销毁）。"
done
created_dir=0
[ -d "$OUT" ] || created_dir=1
mkdir -p "$OUT"
chmod 700 "$OUT"
OUT=$(cd "$OUT" && pwd -P)

# ---- 失败时清理：这一次生成的文件全部删掉（运行前都不存在）；目录是这次建的、又空了，也删掉
done_ok=0
TMP=""
cleanup() {
  [ -z "$TMP" ] || rm -rf "$TMP"
  if [ $done_ok != 1 ]; then
    rm -f "$OUT/ca.key" "$OUT/ca.crt" "$OUT/server.key" "$OUT/server.crt" "$OUT/.perm_probe"
    [ $created_dir != 1 ] || rmdir "$OUT" 2> /dev/null || true
  fi
}
trap cleanup EXIT

mode_of() { stat -c %a "$1" 2> /dev/null || echo "?"; }

# ---- 探测：先确认这个目录里的文件能设成 600，再生成私钥
: > "$OUT/.perm_probe"
chmod 600 "$OUT/.perm_probe"
m=$(mode_of "$OUT/.perm_probe")
rm -f "$OUT/.perm_probe"
[ "$m" = 600 ] || die "$OUT 里的文件设不成 600（探测文件是 $m），可能是在 /mnt/c 这类 Windows 盘上。没有生成任何私钥；换到 WSL 自己的目录（例如 ~/.config/qmm/tls）再跑。"

check_600() {
  local f=$1 m
  chmod 600 "$f"
  m=$(mode_of "$f")
  [ "$m" = 600 ] || die "$f 的权限设不成 600（现在是 $m）。这一次生成的文件已全部删掉；换到 WSL 自己的目录再跑。"
}

TMP=$(mktemp -d "$OUT/.gen.XXXXXX")

# ---- CA：私钥加密，口令由 openssl 在终端里问（两遍）
echo "接下来 openssl 会问 CA 私钥的口令：生成时两遍，CA 自签一遍，签发服务器证书再一遍。口令只有你知道，和 keystore 口令一样另外保管。" >&2
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -aes256 -out "$OUT/ca.key"
check_600 "$OUT/ca.key"
head -n 1 "$OUT/ca.key" | grep -qx -- '-----BEGIN ENCRYPTED PRIVATE KEY-----' || die "CA 私钥没有加密（不应发生）"
# 扩展全部写在自己的配置文件里，不用系统 openssl.cnf 的缺省段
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
openssl req -x509 -new -key "$OUT/ca.key" -sha256 -days "$CA_DAYS" -config "$TMP/ca.cnf" -out "$OUT/ca.crt" || die "CA 自签失败（口令不对？）。这一次生成的文件已全部删掉，重新运行即可"
chmod 644 "$OUT/ca.crt"

# ---- 服务器证书：私钥不加密
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$OUT/server.key"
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
  -days "$DAYS" -sha256 -extfile "$TMP/ext.cnf" -out "$OUT/server.crt" || die "签发服务器证书失败（CA 口令不对？）。这一次生成的文件已全部删掉，重新运行即可"
chmod 644 "$OUT/server.crt"

# ---- 自查：链能验过；私钥和证书配对；证书文件里没有私钥
openssl verify -CAfile "$OUT/ca.crt" "$OUT/server.crt" > /dev/null || die "服务器证书没有通过 CA 校验（不应发生）"
[ "$(openssl x509 -in "$OUT/server.crt" -noout -pubkey | openssl sha256)" = "$(openssl pkey -in "$OUT/server.key" -pubout | openssl sha256)" ] \
  || die "服务器私钥和证书对不上（不应发生）"
! grep -q 'PRIVATE KEY' "$OUT/ca.crt" "$OUT/server.crt" || die "证书文件里出现了私钥（不应发生）"
done_ok=1

echo "生成好了：$OUT"
echo "  ca.crt      CA 证书（公钥）。构建时用 -PqmGwCa=$OUT/ca.crt"
echo "  ca.key      CA 私钥（加密，600）。不备份（D14）：网关和手机都走通后用 shred -u 销毁（SSD、vhdx 上只能尽力而为，见 README 第 2 步）"
echo "  server.crt  网关服务器证书，SAN：$SAN，有效 $DAYS 天"
echo "  server.key  网关服务器私钥（600，不加密，网关或 nginx 启动时读）"
echo
echo "CA 证书的 SHA-256 指纹（装机清单 A2 要记下的值；B2 的三处都要等于它）："
openssl x509 -in "$OUT/ca.crt" -noout -fingerprint -sha256
echo
echo "服务器证书："
openssl x509 -in "$OUT/server.crt" -noout -fingerprint -sha256
openssl x509 -in "$OUT/server.crt" -noout -enddate
