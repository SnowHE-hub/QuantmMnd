// 网关主机名的规则（C11）。构建时 -PqmGwHost 的检查（android/app/build.gradle 的 qmGwHostKind）和这里是同一套，
// 设置页的"连通自检"用这里判断这个地址走不走 Tailscale。
//
// 接受：
//   - IPv4 字面地址，只许家里能用的几段：10.0.0.0/8、172.16.0.0/12、192.168.0.0/16（局域网），
//     100.64.0.0/10（Tailscale 给每台设备的地址，CGNAT 段）；公网地址和别的写法一律不收；
//   - 主机名：每段 1 到 63 个字母、数字或连字符，不以连字符开头结尾，总长不超过 253；并且只收三种（C11.1，主控对 Judge C11 S-1 的裁定）：
//     *.ts.net（Tailscale 的 MagicDNS 名字）、*.local（局域网的 mDNS 名字）、没有点的局域网主机名（例如 qm-home）。
//     别的名字（gw.example.com、203.0.113.5.nip.io 这一类）都可能解析到公网，不收。
// 不接受：IPv6 字面地址、带端口、带下划线、带别的字符。

export type HostKind = 'tailscale-ip' | 'tailscale-name' | 'lan-ip' | 'lan-name'

export function classifyHost(host: string): { ok: true; kind: HostKind } | { ok: false; reason: string } {
  const h = host.toLowerCase()
  if (/^\d{1,3}(\.\d{1,3}){3}$/.test(h)) {
    const o = h.split('.').map(Number)
    if (o.some((x, i) => x > 255 || (h.split('.')[i].length > 1 && h.split('.')[i].startsWith('0')))) return { ok: false, reason: 'IPv4 地址写法不对' }
    if (o[0] === 100 && o[1] >= 64 && o[1] <= 127) return { ok: true, kind: 'tailscale-ip' }
    if (o[0] === 10 || (o[0] === 172 && o[1] >= 16 && o[1] <= 31) || (o[0] === 192 && o[1] === 168)) return { ok: true, kind: 'lan-ip' }
    return { ok: false, reason: '只接受局域网地址（10/8、172.16/12、192.168/16）或 Tailscale 地址（100.64.0.0/10）' }
  }
  if (h.length === 0 || h.length > 253) return { ok: false, reason: '主机名长度不对' }
  const labels = h.split('.')
  if (labels.some((l) => !/^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$/.test(l))) return { ok: false, reason: '主机名只能有字母、数字、连字符和点' }
  if (labels.every((l) => /^\d+$/.test(l))) return { ok: false, reason: '主机名不能全是数字' }
  if (h.endsWith('.ts.net') && labels.length >= 3) return { ok: true, kind: 'tailscale-name' }
  if ((h.endsWith('.local') && labels.length >= 2) || labels.length === 1) return { ok: true, kind: 'lan-name' }
  return { ok: false, reason: '主机名只收 *.ts.net、*.local 或没有点的局域网主机名；别的名字可能解析到公网' }
}

/** 网关地址（https://主机[:端口]）里的主机名；写法不对是 null */
export function hostOf(base: string | null): string | null {
  if (!base) return null
  const m = /^https:\/\/([^/:]+)(:\d{1,5})?\/?$/.exec(base)
  return m ? m[1] : null
}

export const isTailscale = (k: HostKind) => k === 'tailscale-ip' || k === 'tailscale-name'
