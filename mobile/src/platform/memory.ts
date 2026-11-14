import type { Transport } from '../net/client'
import { b64 } from '../net/sign'
import type { DeviceKey, Platform, SecureStore, Stored, Unlocker } from './types'

// 内存实现：给测试、端到端联调和桌面浏览器用。行为与原生实现一致（保留时长、清空），只是不落地。

export function memorySecureStore(clock: () => number = Date.now): SecureStore & { wipeAll(): void; names(): string[] } {
  const m = new Map<string, { data: string; savedAt: number }>()
  return {
    async get(name, maxAgeMs): Promise<Stored> {
      const v = m.get(name)
      if (!v) return { kind: 'absent' }
      const age = clock() - v.savedAt
      if (maxAgeMs !== undefined && (age > maxAgeMs || age < -60_000)) {
        m.delete(name)
        return { kind: 'expired', savedAt: v.savedAt }
      }
      return { kind: 'found', data: v.data, savedAt: v.savedAt }
    },
    async put(name, data) {
      m.set(name, { data, savedAt: clock() })
    },
    async remove(name) {
      m.delete(name)
    },
    wipeAll() {
      m.clear()
    },
    names() {
      return [...m.keys()]
    },
  }
}

const ALG = { name: 'ECDSA', namedCurve: 'P-256' } as const

/** 用 WebCrypto 的设备密钥，私钥不可导出。真机上不用它，用 Keystore 里的 */
export function webCryptoKey(): DeviceKey & { destroy(): void } {
  let priv: CryptoKey | null = null
  return {
    async has() {
      return priv !== null
    },
    async generate() {
      const kp = await crypto.subtle.generateKey(ALG, false, ['sign', 'verify'])
      priv = kp.privateKey
      return b64(new Uint8Array(await crypto.subtle.exportKey('raw', kp.publicKey)))
    },
    async sign(message) {
      if (priv === null) throw new Error('nokey')
      return new Uint8Array(await crypto.subtle.sign({ name: 'ECDSA', hash: 'SHA-256' }, priv, message as BufferSource))
    },
    destroy() {
      priv = null
    },
  }
}

export const alwaysUnlocked: Unlocker = { unlock: async () => ({ ok: true }) }

export function memoryPlatform(transport: Transport, clock: () => number = Date.now, unlocker: Unlocker = alwaysUnlocked): Platform & { store: ReturnType<typeof memorySecureStore>; key: ReturnType<typeof webCryptoKey> } {
  const store = memorySecureStore(clock)
  const key = webCryptoKey()
  return {
    store,
    key,
    unlocker,
    transport,
    async wipe() {
      store.wipeAll()
      key.destroy()
    },
    // 内存实现的密钥在网页的加密接口里，不在任何安全硬件里
    async keyHardware() {
      return (await key.has()) ? false : null
    },
  }
}
