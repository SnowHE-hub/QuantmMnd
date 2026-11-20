import type { HttpResponse } from '../net/client'
import { classifyHost, hostOf, isTailscale } from '../net/gwHost'
import { TransportError } from '../platform/types'

// 设置页的"连通自检"（C11）：告诉用户连不上是哪一种原因。
// 只发一个不带签名、不带任何内容的 GET（/m/v1/ping）。网关回什么状态码都说明"连上了、证书也对"
// （它多半回 401 或 404，这一步只看能不能握手），不看内容，也不算作同步。
//
// 判断次序：
//   1. 安装包里没有网关地址：unconfigured；
//   2. 发请求：有任何 HTTP 答复：ok；证书不被信任：tls（不重试、不降级）；
//   3. 连不上：地址走 Tailscale，并且手机上没有开着的 VPN：vpn_off；
//      否则：gateway_down（电脑关机、网关没运行、电脑不在 Tailscale 里或局域网不通）。
//   VPN 查不到（null）时不猜，按 gateway_down 报，并在说明里提一句"也可能是 VPN 没开"。

export type SelfCheckKind = 'unconfigured' | 'ok' | 'tls' | 'vpn_off' | 'gateway_down'

export interface SelfCheckResult {
  kind: SelfCheckKind
  /** 哪一个地址（C11 主控裁决 D7：先局域网，再 Tailscale） */
  label?: string
  base?: string | null
  /** 网关地址走不走 Tailscale */
  tailscale: boolean
  /** 手机上有没有开着的 VPN；查不到是 null */
  vpn: boolean | null
  /** 有 HTTP 答复时的状态码 */
  status?: number
}

export async function runSelfCheck(o: { base: string | null; send: () => Promise<HttpResponse>; vpnActive: () => Promise<boolean | null> }): Promise<SelfCheckResult> {
  const host = hostOf(o.base)
  const c = host ? classifyHost(host) : null
  const tailscale = c !== null && c.ok && isTailscale(c.kind)
  let vpn: boolean | null = null
  try {
    vpn = await o.vpnActive()
  } catch {
    vpn = null
  }
  if (host === null) return { kind: 'unconfigured', tailscale, vpn }
  try {
    const r = await o.send()
    return { kind: 'ok', tailscale, vpn, status: r.status }
  } catch (e) {
    if (e instanceof TransportError && e.kind === 'tls') return { kind: 'tls', tailscale, vpn }
    if (e instanceof TransportError && e.kind === 'unconfigured') return { kind: 'unconfigured', tailscale, vpn }
    if (tailscale && vpn === false) return { kind: 'vpn_off', tailscale, vpn }
    return { kind: 'gateway_down', tailscale, vpn }
  }
}

/** 地址是局域网还是 Tailscale（给用户看的名字） */
export function baseLabel(base: string): string {
  const h = hostOf(base)
  const c = h ? classifyHost(h) : null
  return c && c.ok && isTailscale(c.kind) ? 'Tailscale' : '局域网'
}

/**
 * C11：对每一个网关地址各查一遍（先局域网，再 Tailscale），各自报结果。
 * probe(i) 只试第 i 个地址、不换地址。没有地址时报一条 unconfigured。
 */
export async function runSelfCheckAll(o: { bases: string[]; probe: (i: number) => Promise<HttpResponse>; vpnActive: () => Promise<boolean | null> }): Promise<SelfCheckResult[]> {
  if (o.bases.length === 0) return [{ ...(await runSelfCheck({ base: null, send: () => o.probe(0), vpnActive: o.vpnActive })), label: '电脑' }]
  const out: SelfCheckResult[] = []
  for (let i = 0; i < o.bases.length; i++) {
    const r = await runSelfCheck({ base: o.bases[i], send: () => o.probe(i), vpnActive: o.vpnActive })
    out.push({ ...r, label: baseLabel(o.bases[i]), base: o.bases[i] })
  }
  return out
}

/** 给用户看的一句话 */
export function selfCheckText(r: SelfCheckResult): { title: string; text: string; tone: 'fix' | 'amber' | 'strong' } {
  switch (r.kind) {
    case 'ok':
      return { title: '连得上', text: `家里的电脑有答复，证书也通过了校验${r.tailscale ? '（走 Tailscale）' : ''}。`, tone: 'fix' }
    case 'tls':
      return {
        title: '证书不对',
        text: '连上了，但对方的证书没有通过校验，没有继续。证书不对时手机不会改走 Tailscale：换个地址就放过，等于给冒充的人开门。如果你不在家，可能是这个网络里别的设备用了同一个地址，关掉 Wi-Fi 再试；在家的话，检查电脑上的证书是不是这个安装包认的那一张。',
        tone: 'strong',
      }
    case 'vpn_off':
      return { title: 'VPN 没开', text: '这个地址走 Tailscale，但手机上没有开着的 VPN。打开 Tailscale 之后再试。', tone: 'amber' }
    case 'gateway_down':
      return {
        title: '电脑不在线',
        text: `联系不上家里的电脑：电脑可能关机、服务没有运行${r.tailscale ? '，或者电脑没有连上 Tailscale' : '，或者手机和电脑不在同一个网络'}。${r.tailscale && r.vpn === null ? '手机上的 VPN 状态查不到，也可能是 Tailscale 没开。' : ''}`,
        tone: 'amber',
      }
    case 'unconfigured':
      // S12：联网包里没有示例模式，不提“示例数据”
      return { title: '没有配置地址', text: __QM_EXAMPLE__ ? '这个安装包里没有家里电脑的地址，只能看示例数据。' : '这个安装包里没有家里电脑的地址。', tone: 'fix' }
  }
}
