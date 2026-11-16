import { beforeEach, describe, expect, it, vi } from 'vitest'

// src/platform/native.ts 和 src/native/reminders.ts 的单元测试：原生插件换成替身，看网页一侧交过去的参数和读回来的结果。
// （Judge C3：这个文件原来只靠模拟器脚本兜底，N1 到 N4 四个变异单元测试都抓不到。）

const h = vi.hoisted(() => {
  const calls: { plugin: string; method: string; arg: unknown }[] = []
  const impl: Record<string, Record<string, (arg: unknown) => unknown>> = { QmVault: {}, QmNet: {}, QmAlarm: {} }
  const state = { native: true, available: new Set(['QmVault', 'QmNet', 'QmAlarm']) }
  const plugin = (name: string) =>
    new Proxy(
      {},
      {
        get: (_t, method: string) => async (arg: unknown) => {
          calls.push({ plugin: name, method, arg })
          const f = impl[name][method]
          if (!f) throw new Error(`没有给 ${name}.${method} 安排答复`)
          return f(arg)
        },
      },
    )
  return { calls, impl, state, plugin }
})

vi.mock('@capacitor/core', () => ({
  Capacitor: { isNativePlatform: () => h.state.native, isPluginAvailable: (n: string) => h.state.available.has(n) },
  registerPlugin: (name: string) => h.plugin(name),
}))

import { nativeReminders } from '../src/native/reminders'
import { b64 } from '../src/net/sign'
import { gatewayBase, gatewayBases, liveConfigured, nativePlatform } from '../src/platform/native'
import { TransportError } from '../src/platform/types'

const last = () => h.calls[h.calls.length - 1]
const ENC = new TextEncoder()

beforeEach(() => {
  h.calls.length = 0
  for (const k of Object.keys(h.impl)) h.impl[k] = {}
  h.state.native = true
  h.state.available = new Set(['QmVault', 'QmNet', 'QmAlarm'])
})

describe('原生加密存储', () => {
  it('读的时候把保留时长交给原生一侧（24 小时的期限靠它生效）', async () => {
    h.impl.QmVault.get = () => ({ found: true, expired: false, savedAt: 5, data: 'x' })
    expect(await nativePlatform.store.get('snapshot', 86_400_000)).toEqual({ kind: 'found', data: 'x', savedAt: 5 })
    expect(last()).toEqual({ plugin: 'QmVault', method: 'get', arg: { name: 'snapshot', maxAgeMs: 86_400_000 } })
  })

  it('不给保留时长就不传这个参数', async () => {
    h.impl.QmVault.get = () => ({ found: false, expired: false })
    expect(await nativePlatform.store.get('device')).toEqual({ kind: 'absent' })
    expect(last().arg).toEqual({ name: 'device' })
  })

  it('原生一侧说过期了：返回 expired（上层据此提示"缓存已清掉"），不返回内容', async () => {
    h.impl.QmVault.get = () => ({ found: false, expired: true, savedAt: 7 })
    expect(await nativePlatform.store.get('snapshot', 1)).toEqual({ kind: 'expired', savedAt: 7 })
    h.impl.QmVault.get = () => ({ found: true, expired: true, data: '旧内容' })
    expect(await nativePlatform.store.get('snapshot', 1)).toEqual({ kind: 'expired', savedAt: 0 })
  })

  it('found 但没有内容：当作没有', async () => {
    h.impl.QmVault.get = () => ({ found: true, expired: false })
    expect(await nativePlatform.store.get('x')).toEqual({ kind: 'absent' })
  })

  it('写和删：名字和内容原样交过去', async () => {
    h.impl.QmVault.put = () => ({ savedAt: 1 })
    h.impl.QmVault.remove = () => undefined
    await nativePlatform.store.put('queue', '[1]')
    expect(last()).toEqual({ plugin: 'QmVault', method: 'put', arg: { name: 'queue', data: '[1]' } })
    await nativePlatform.store.remove('queue')
    expect(last()).toEqual({ plugin: 'QmVault', method: 'remove', arg: { name: 'queue' } })
  })

  it('清空：真的调了原生一侧的 wipe', async () => {
    h.impl.QmVault.wipe = () => ({ ok: true })
    await nativePlatform.wipe()
    expect(h.calls.map((c) => `${c.plugin}.${c.method}`)).toEqual(['QmVault.wipe'])
  })

  it('清空失败要让上层知道', async () => {
    h.impl.QmVault.wipe = () => {
      throw new Error('x')
    }
    await expect(nativePlatform.wipe()).rejects.toThrow()
  })
})

describe('原生设备密钥和解锁', () => {
  it('有没有密钥、生成、签名：消息和签名都按 base64 过桥', async () => {
    h.impl.QmVault.hasSigningKey = () => ({ present: true })
    expect(await nativePlatform.key.has()).toBe(true)
    h.impl.QmVault.generateSigningKey = () => ({ publicKey: 'PUB', hardwareBacked: true })
    expect(await nativePlatform.key.generate()).toBe('PUB')
    const sig = new Uint8Array(64).map((_, i) => i)
    h.impl.QmVault.sign = () => ({ signature: b64(sig) })
    const msg = ENC.encode('QM1\nGET\n/m/v1/sync/latest')
    expect(Array.from(await nativePlatform.key.sign(msg))).toEqual(Array.from(sig))
    expect(last().arg).toEqual({ message: b64(msg) })
  })

  it('解锁：通过、各种不通过的原因、原生一侧抛错', async () => {
    h.impl.QmVault.unlock = () => ({ ok: true })
    expect(await nativePlatform.unlocker.unlock('确认是你本人')).toEqual({ ok: true })
    expect(last().arg).toEqual({ title: '确认是你本人' })
    for (const reason of ['unsupported', 'not_set_up', 'cancelled'] as const) {
      h.impl.QmVault.unlock = () => ({ ok: false, reason })
      expect(await nativePlatform.unlocker.unlock('x')).toEqual({ ok: false, reason })
    }
    h.impl.QmVault.unlock = () => ({ ok: false, reason: '别的' })
    expect(await nativePlatform.unlocker.unlock('x')).toEqual({ ok: false, reason: 'failed' })
    h.impl.QmVault.unlock = () => {
      throw new Error('boom')
    }
    expect(await nativePlatform.unlocker.unlock('x')).toEqual({ ok: false, reason: 'failed' })
  })
})

describe('原生传输层', () => {
  const req = { method: 'POST' as const, url: '/m/v1/me/actions', headers: { 'X-QM-Device': 'd1' }, body: ENC.encode('{"a":1}') }

  it('只把路径、方法、请求头、base64 的请求体交过去；响应体解回字节', async () => {
    h.impl.QmNet.request = () => ({ status: 200, headers: { 'x-qm-sha256': 'h' }, body: b64(ENC.encode('好')) })
    const r = await nativePlatform.transport(req)
    expect(last().arg).toEqual({ method: 'POST', path: '/m/v1/me/actions', headers: { 'X-QM-Device': 'd1' }, body: b64(req.body) })
    expect(r.status).toBe(200)
    expect(r.headers).toEqual({ 'x-qm-sha256': 'h' })
    expect(new TextDecoder().decode(r.body)).toBe('好')
  })

  it('没有请求体就不传 body', async () => {
    h.impl.QmNet.request = () => ({ status: 200, headers: {}, body: '' })
    await nativePlatform.transport({ method: 'GET', url: '/m/v1/sync/latest', headers: {} })
    expect(last().arg).toEqual({ method: 'GET', path: '/m/v1/sync/latest', headers: {} })
  })

  it('证书错误和连不上是两种错，不混在一起；没配网关地址是第三种', async () => {
    const kindOf = async (msg: string) => {
      h.impl.QmNet.request = () => {
        throw new Error(msg)
      }
      const e = await nativePlatform.transport(req).catch((x) => x)
      expect(e).toBeInstanceOf(TransportError)
      return (e as TransportError).kind
    }
    expect(await kindOf('tls')).toBe('tls')
    expect(await kindOf('tls: certificate not trusted')).toBe('tls')
    expect(await kindOf('network')).toBe('network')
    expect(await kindOf('timeout')).toBe('network')
    expect(await kindOf('unconfigured')).toBe('unconfigured')
  })
})

describe('是不是联网模式、网关地址', () => {
  it('装在手机里、两个插件都在、构建时配了地址：联网模式', async () => {
    h.impl.QmNet.info = () => ({ configured: true, base: 'https://gw.example:8443' })
    expect(await liveConfigured()).toBe(true)
    expect(await gatewayBase()).toBe('https://gw.example:8443')
  })

  it('没配地址、不在手机里、缺插件、原生一侧抛错：都不是', async () => {
    h.impl.QmNet.info = () => ({ configured: false, base: '' })
    expect(await liveConfigured()).toBe(false)
    expect(await gatewayBase()).toBeNull()
    h.impl.QmNet.info = () => ({ configured: true, base: 'https://x' })
    h.state.native = false
    expect(await liveConfigured()).toBe(false)
    h.state.native = true
    h.state.available = new Set(['QmNet'])
    expect(await liveConfigured()).toBe(false)
    h.state.available = new Set(['QmVault'])
    expect(await liveConfigured()).toBe(false)
    h.state.available = new Set(['QmVault', 'QmNet'])
    h.impl.QmNet.info = () => {
      throw new Error('x')
    }
    expect(await liveConfigured()).toBe(false)
    expect(await gatewayBase()).toBeNull()
  })
})

describe('C11：两个网关地址、连通自检、VPN 状态', () => {
  it('原生一侧报两个地址时按次序照收（先局域网，再 Tailscale）；旧的只报一个 base 时就用它', async () => {
    h.impl.QmNet.info = () => ({ configured: true, base: 'https://192.168.1.20:8443', bases: ['https://192.168.1.20:8443', 'https://100.101.102.103:8443'] })
    expect(await gatewayBases()).toEqual(['https://192.168.1.20:8443', 'https://100.101.102.103:8443'])
    h.impl.QmNet.info = () => ({ configured: true, base: 'https://192.168.1.20:8443' })
    expect(await gatewayBases()).toEqual(['https://192.168.1.20:8443'])
    h.impl.QmNet.info = () => ({ configured: false, base: '' })
    expect(await gatewayBases()).toEqual([])
  })

  it('probe 只交地址的序号；证书错、连不上、没配置各自换成传输层的错误', async () => {
    h.impl.QmNet.probe = () => ({ status: 401, headers: {}, body: '' })
    expect((await nativePlatform.probe!(1)).status).toBe(401)
    expect(last()).toEqual({ plugin: 'QmNet', method: 'probe', arg: { index: 1 } })
    for (const [msg, kind] of [['tls', 'tls'], ['network', 'network'], ['unconfigured', 'unconfigured']] as const) {
      h.impl.QmNet.probe = () => {
        throw new Error(msg)
      }
      await expect(nativePlatform.probe!(0)).rejects.toMatchObject({ kind })
      await expect(nativePlatform.probe!(0)).rejects.toBeInstanceOf(TransportError)
    }
  })

  it('VPN 状态：照原生一侧说的给；查不到或调用失败是 null', async () => {
    h.impl.QmNet.vpnStatus = () => ({ vpn: true })
    expect(await nativePlatform.vpnActive!()).toBe(true)
    h.impl.QmNet.vpnStatus = () => ({ vpn: false })
    expect(await nativePlatform.vpnActive!()).toBe(false)
    h.impl.QmNet.vpnStatus = () => ({ vpn: null })
    expect(await nativePlatform.vpnActive!()).toBeNull()
    h.impl.QmNet.vpnStatus = () => {
      throw new Error('x')
    }
    expect(await nativePlatform.vpnActive!()).toBeNull()
  })
})

describe('本地提醒的原生薄层', () => {
  const raw = { enabled: true, reminderMinute: 460, deadmanMinute: 540, notificationsAllowed: true, lastFreshMs: 99 }

  it('保存：开关、两个钟点、日期名单交过去；状态里的分钟数读回成钟点', async () => {
    h.impl.QmAlarm.configure = () => raw
    const s = await nativeReminders.configure({ enabled: true, reminder: '07:40', deadman: '09:00' }, ['2026-11-26'])
    expect(last()).toEqual({ plugin: 'QmAlarm', method: 'configure', arg: { enabled: true, reminder: '07:40', deadman: '09:00', dates: ['2026-11-26'] } })
    expect(s).toEqual({ enabled: true, reminder: '07:40', deadman: '09:00', notificationsAllowed: true, lastFreshMs: 99 })
  })

  it('D15：补提醒的日子一起交过去；不给就不带这个键（原生一侧保留原来的）', async () => {
    h.impl.QmAlarm.configure = () => raw
    await nativeReminders.configure({ enabled: true, reminder: '07:40', deadman: '09:00' }, ['2026-11-28'], ['2026-11-30:2026-11-28'])
    expect(last()).toEqual({ plugin: 'QmAlarm', method: 'configure', arg: { enabled: true, reminder: '07:40', deadman: '09:00', dates: ['2026-11-28'], followups: ['2026-11-30:2026-11-28'] } })
    await nativeReminders.configure({ enabled: true, reminder: '07:40', deadman: '09:00' }, ['2026-11-28'])
    expect(Object.keys((last() as { arg: object }).arg)).not.toContain('followups')
  })

  it('不给日期名单就不传（原生一侧保留已有的）', async () => {
    h.impl.QmAlarm.configure = () => raw
    await nativeReminders.configure({ enabled: false, reminder: null, deadman: null })
    expect(last().arg).toEqual({ enabled: false, reminder: null, deadman: null })
  })

  it('没设过的钟点（-1）读回来是空；通知没被允许如实读回', async () => {
    h.impl.QmAlarm.status = () => ({ enabled: false, reminderMinute: -1, deadmanMinute: -1, notificationsAllowed: false, lastFreshMs: 0 })
    expect(await nativeReminders.status()).toEqual({ enabled: false, reminder: null, deadman: null, notificationsAllowed: false, lastFreshMs: 0 })
  })

  it('报告数据到了、问通知权限、清空：各调各的', async () => {
    h.impl.QmAlarm.noteFresh = () => undefined
    h.impl.QmAlarm.requestPermission = () => raw
    h.impl.QmAlarm.clear = () => undefined
    await nativeReminders.noteFresh()
    await nativeReminders.requestPermission()
    await nativeReminders.clear()
    expect(h.calls.map((c) => c.method)).toEqual(['noteFresh', 'requestPermission', 'clear'])
  })

  it('C11：今天的待决定条数交过去，只交一个整数', async () => {
    h.impl.QmAlarm.notePending = () => undefined
    await nativeReminders.notePending(4)
    expect(last()).toEqual({ plugin: 'QmAlarm', method: 'notePending', arg: { n: 4 } })
  })
})

describe('签名密钥在不在安全硬件里（装机前清单 D4）', () => {
  it('有密钥时照原生一侧说的给；没有密钥、没有这一项或调用失败时给 null', async () => {
    h.impl.QmVault.hasSigningKey = () => ({ present: true, hardwareBacked: true })
    expect(await nativePlatform.keyHardware!()).toBe(true)
    h.impl.QmVault.hasSigningKey = () => ({ present: true, hardwareBacked: false })
    expect(await nativePlatform.keyHardware!()).toBe(false)
    h.impl.QmVault.hasSigningKey = () => ({ present: false })
    expect(await nativePlatform.keyHardware!()).toBeNull()
    h.impl.QmVault.hasSigningKey = () => ({ present: true })
    expect(await nativePlatform.keyHardware!()).toBeNull()
    h.impl.QmVault.hasSigningKey = () => {
      throw new Error('keystore')
    }
    expect(await nativePlatform.keyHardware!()).toBeNull()
  })
})
