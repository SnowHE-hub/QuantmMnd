import type { Transport } from '../net/client'

// 应用和手机系统之间的四个接口。真机上由原生薄层实现（android/app/src/main/java/app/qmm/client/），
// 测试和桌面浏览器里由内存实现顶替。应用代码只认这里的接口。

export type Stored = { kind: 'found'; data: string; savedAt: number } | { kind: 'absent' } | { kind: 'expired'; savedAt: number }

/** 加密存储。真机上用 Android Keystore 里的密钥加密后写进应用私有目录 */
export interface SecureStore {
  /** maxAgeMs 给了并且这份已经超过这个时长：删掉它，返回 expired，不返回内容 */
  get(name: string, maxAgeMs?: number): Promise<Stored>
  put(name: string, data: string): Promise<void>
  remove(name: string): Promise<void>
}

/** 设备签名密钥。真机上在 Android Keystore 里，不可导出；应用只拿得到公钥和签名结果 */
export interface DeviceKey {
  has(): Promise<boolean>
  /** 生成一把新的（旧的作废），返回公钥：65 字节未压缩点的 base64 */
  generate(): Promise<string>
  /** ECDSA-SHA256，返回 r‖s 共 64 字节 */
  sign(message: Uint8Array): Promise<Uint8Array>
}

export type UnlockResult = { ok: true } | { ok: false; reason: 'unsupported' | 'not_set_up' | 'cancelled' | 'failed' }

/** 让系统确认是机主本人：指纹（Class 3）或设备凭据 */
export interface Unlocker {
  unlock(title: string): Promise<UnlockResult>
}

export interface Platform {
  store: SecureStore
  key: DeviceKey
  unlocker: Unlocker
  transport: Transport
  /** 把密钥和全部存储清掉。设备被吊销时调用 */
  wipe(): Promise<void>
  /** 签名密钥在不在安全硬件里。没有密钥、或者查不到时是 null。只用于在设置页里给人核对 */
  keyHardware?: () => Promise<boolean | null>
  /** C11：手机上有没有开着的 VPN（连通自检用）。查不到时是 null */
  vpnActive?: () => Promise<boolean | null>
  /** C11：连通自检，只试第 index 个网关地址（0 局域网，1 Tailscale），不换地址、不带签名 */
  probe?: (index: number) => Promise<import('../net/client').HttpResponse>
  /** C11.1：一次同步开始。原生一侧这一轮重新先试局域网；这一轮里局域网连不上一次，剩下的请求直接走 Tailscale */
  newRound?: () => Promise<void>
}

/** 传输层报的错：连不上，或者证书不被信任 */
export class TransportError extends Error {
  constructor(public readonly kind: 'network' | 'tls' | 'unconfigured') {
    super(kind)
  }
}
