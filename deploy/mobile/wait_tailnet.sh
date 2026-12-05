#!/bin/bash
# 网关启动前等 tailnet 地址出现在接口上。qmm-gateway.service 的 ExecStartPre 用它（D7，docs/v2/mobile_gateway_d7.md 第 6 节）。
# 用法：wait_tailnet.sh <IPv4 地址> <接口名> <最多等几秒>
#   例：wait_tailnet.sh 100.76.31.31 tailscale0 120
# 为什么要它：tailscaled 是系统级单元，网关是用户级单元。用户的 systemd 看不到系统单元，After=/Wants=tailscaled.service 管不到它；
# tailscaled 还没起来、没登录时 tailscale0 上没有这个地址，网关绑定会失败（EADDRNOTAVAIL）。
# 退出码：0 = 地址已在接口上；1 = 等满了还没有（systemd 记这次启动失败，按 Restart=on-failure 过一会儿再来）；2 = 参数不对。
# 只读：只运行 ip 看地址，不改任何网络设置，不碰 tailscale。地址逐字相等才算，不按前缀匹配（100.76.31.3 不等于 100.76.31.31）。
set -u
ADDR=${1:-}; IFACE=${2:-}; MAX=${3:-}
if ! [[ "$ADDR" =~ ^([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})$ ]]; then
  echo "wait_tailnet：地址不是 IPv4：$ADDR" >&2; exit 2
fi
for o in "${BASH_REMATCH[@]:1}"; do
  [ "$((10#$o))" -le 255 ] || { echo "wait_tailnet：地址不是 IPv4：$ADDR" >&2; exit 2; }
done
[[ "$IFACE" =~ ^[A-Za-z0-9._-]{1,15}$ ]] || { echo "wait_tailnet：接口名不对：$IFACE" >&2; exit 2; }
[[ "$MAX" =~ ^[0-9]{1,4}$ ]] && [ "$((10#$MAX))" -ge 1 ] || { echo "wait_tailnet：等待秒数要是 1 到 9999 的整数：$MAX" >&2; exit 2; }
MAX=$((10#$MAX))

has_addr() {   # 单次 ip 最多 5 秒：ip 卡住时脚本不跟着卡住，照样按上限退出（Judge GW-D7 P3-9）
  timeout 5 ip -o -4 addr show dev "$IFACE" 2>/dev/null | awk -v a="$ADDR" '
    { for (i = 1; i < NF; i++) if ($i == "inet") { split($(i + 1), p, "/"); if (p[1] == a) found = 1 } }
    END { exit found ? 0 : 1 }'
}

start=$SECONDS
while :; do
  if has_addr; then
    echo "wait_tailnet：$ADDR 已在 $IFACE 上（等了 $((SECONDS - start)) 秒）"
    exit 0
  fi
  [ $((SECONDS - start)) -ge "$MAX" ] && break
  sleep 1
done
echo "wait_tailnet：等了 $MAX 秒，$IFACE 上还没有 $ADDR。看 tailscaled 起来没有、登录没有：systemctl status tailscaled；tailscale status；ip -4 addr show dev $IFACE" >&2
exit 1
