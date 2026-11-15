import { Capacitor, registerPlugin } from '@capacitor/core'
import type { Transport } from '../net/client'
import { b64, b64decode } from '../net/sign'
import { TransportError, type DeviceKey, type Platform, type SecureStore, type Stored, type Unlocker, type UnlockResult } from './types'

// 原生实现：全部走仓库里自己写的两个插件（QmVault、QmNet），不依赖任何第三方插件。

interface QmVaultPlugin {
  hasSigningKey(): Promise<{ present: boolean; hardwareBacked?: boolean }>
  generateSigningKey(): Promise<{ publicKey: string; hardwareBacked: boolean }>
  sign(o: { message: string }): Promise<{ signature: string }>
  put(o: { name: string; data: string }): Promise<{ savedAt: number }>
  get(o: { name: string; maxAgeMs?: number }): Promise<{ found: boolean; expired: boolean; savedAt?: number; data?: string }>
  remove(o: { name: string }): Promise<void>
  wipe(): Promise<{ ok: boolean }>
  unlock(o: { title: string; subtitle?: string }): Promise<{ ok: boolean; reason?: string }>
}

interface QmNetPlugin {
  info(): Promise<{ configured: boolean; base: string; bases?: string[] }>
  probe(o: { index: number }): Promise<{ status: number; headers: Record<string, string>; body: string }>
  vpnStatus(): Promise<{ vpn: boolean | null }>
  newRound(): Promise<void>
  request(o: { method: string; path: string; headers: Record<string, string>; body?: string }): Promise<{ status: number; headers: Record<string, string>; body: string }>
}

const QmVault = registerPlugin<QmVaultPlugin>('QmVault')
const QmNet = registerPlugin<QmNetPlugin>('QmNet')

const store: SecureStore = {
  async get(name, maxAgeMs): Promise<Stored> {
    const r = await QmVault.get({ name, ...(maxAgeMs !== undefined ? { maxAgeMs } : {}) })
    if (r.expired) return { kind: 'expired', savedAt: r.savedAt ?? 0 }
    if (!r.found || typeof r.data !== 'string') return { kind: 'absent' }
    return { kind: 'found', data: r.data, savedAt: r.savedAt ?? 0 }
  },
  async put(name, data) {
    await QmVault.put({ name, data })
  },
  async remove(name) {
    await QmVault.remove({ name })
  },
}

const key: DeviceKey = {
  async has() {
    return (await QmVault.hasSigningKey()).present
  },
  async generate() {
    return (await QmVault.generateSigningKey()).publicKey
  },
  async sign(message) {
    return b64decode((await QmVault.sign({ message: b64(message) })).signature)
  },
}

const unlocker: Unlocker = {
  async unlock(title): Promise<UnlockResult> {
    try {
      const r = await QmVault.unlock({ title })
      if (r.ok) return { ok: true }
      const reason = r.reason === 'unsupported' || r.reason === 'not_set_up' || r.reason === 'cancelled' ? r.reason : 'failed'
      return { ok: false, reason }
    } catch {
      return { ok: false, reason: 'failed' }
    }
  },
}

/**
 * 原生传输层。主机是构建时定死的，这里只把路径交过去：
 * 传进来的 url 就是 /m/v1/ 开头的路径（GwClient 的 base 给空串）。
 */
const transport: Transport = async (req) => {
  let r: { status: number; headers: Record<string, string>; body: string }
  try {
    r = await QmNet.request({ method: req.method, path: req.url, headers: req.headers, ...(req.body ? { body: b64(req.body) } : {}) })
  } catch (e) {
    const msg = e instanceof Error ? e.message : String(e)
    throw new TransportError(msg.includes('tls') ? 'tls' : msg.includes('unconfigured') ? 'unconfigured' : 'network')
  }
  return { status: r.status, headers: r.headers, body: b64decode(r.body) }
}

export const nativePlatform: Platform = {
  store,
  key,
  unlocker,
  transport,
  async probe(index: number) {
    let r: { status: number; headers: Record<string, string>; body: string }
    try {
      r = await QmNet.probe({ index })
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e)
      throw new TransportError(msg.includes('tls') ? 'tls' : msg.includes('unconfigured') ? 'unconfigured' : 'network')
    }
    return { status: r.status, headers: r.headers, body: b64decode(r.body) }
  },
  async newRound() {
    try {
      await QmNet.newRound()
    } catch {
      // 旧的原生层没有这个方法：照旧每个请求都先试局域网
    }
  },
  async vpnActive() {
    try {
      const r = await QmNet.vpnStatus()
      return typeof r.vpn === 'boolean' ? r.vpn : null
    } catch {
      return null
    }
  },
  async wipe() {
    await QmVault.wipe()
  },
  async keyHardware() {
    try {
      const r = await QmVault.hasSigningKey()
      return r.present && typeof r.hardwareBacked === 'boolean' ? r.hardwareBacked : null
    } catch {
      return null
    }
  },
}

/** 构建时写进安装包的网关地址；没有配就是空 */
export async function gatewayBase(): Promise<string | null> {
  try {
    const i = await QmNet.info()
    return i.configured && i.base ? i.base : null
  } catch {
    return null
  }
}

/** C11：按次序排好的全部网关地址（先局域网，再 Tailscale）；没有配是空 */
export async function gatewayBases(): Promise<string[]> {
  try {
    const i = await QmNet.info()
    if (!i.configured || !i.base) return []
    return Array.isArray(i.bases) && i.bases.length > 0 ? i.bases.filter((b) => typeof b === 'string') : [i.base]
  } catch {
    return []
  }
}

/** 是不是装在手机里、并且构建时配了网关地址。两样都成立才进入联网模式，否则只看示例数据 */
export async function liveConfigured(): Promise<boolean> {
  if (!Capacitor.isNativePlatform() || !Capacitor.isPluginAvailable('QmNet') || !Capacitor.isPluginAvailable('QmVault')) return false
  try {
    return (await QmNet.info()).configured
  } catch {
    return false
  }
}
