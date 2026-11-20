import { beforeEach, describe, expect, it } from 'vitest'
import { CACHE_TTL_MS, Session, type SessionState } from '../src/app/session'
import { GatewayError } from '../src/data/gateway'
import type { QueueItem } from '../src/data/recorder'
import { EXAMPLE } from '../src/fixtures'
import { memoryPlatform } from '../src/platform/memory'
import { fakeGateway, type FakeGateway } from './fakeGateway'
import { NOW_OK, P } from './helpers'
import { APP_TIMEOUT } from './timeouts'

// 联网模式的会话：配对、加密缓存、同步、时钟偏差、吊销。
// 平台用内存实现（行为与原生一致：有效期、清空），网关用进程里的假网关（验签、时钟窗口、吊销）。

let now: Date
let gw: FakeGateway
let plat: ReturnType<typeof memoryPlatform>
let states: SessionState[]

const clock = () => now
const advance = (ms: number) => {
  now = new Date(now.getTime() + ms)
}

function session() {
  return new Session(plat, { base: '', clock, onChange: (s) => states.push(s) })
}

async function paired() {
  const s = session()
  await s.boot()
  expect((await s.pairWith(gw.code, '测试机')).ok).toBe(true)
  await s.syncNow()
  return s
}

beforeEach(async () => {
  now = new Date(NOW_OK)
  states = []
  gw = await fakeGateway(EXAMPLE.OK, clock)
  plat = memoryPlatform(gw.transport, () => now.getTime())
})

describe('配对', () => {
  it('第一次打开：没有设备，停在未配对，不发任何请求', async () => {
    const s = session()
    await s.boot()
    expect(s.state.phase).toBe('unpaired')
    expect(gw.requests).toHaveLength(0)
  })

  it('配对码写法不对：不发请求，说明原因', async () => {
    const s = session()
    await s.boot()
    const r = await s.pairWith('12345', 'x')
    expect(r.ok).toBe(false)
    expect(gw.requests).toHaveLength(0)
    expect(await plat.key.has()).toBe(false)
  })

  it('配对成功：密钥生成在平台里，只把公钥交给网关；落地的只有设备编号', async () => {
    const s = session()
    await s.boot()
    const r = await s.pairWith(`  ${gw.code.toUpperCase()}  `, '测试机')
    expect(r).toEqual({ ok: true })
    expect(s.state.phase).toBe('ready')
    expect(s.state.deviceId).toMatch(/^d\d{12}$/)
    expect(gw.devices.size).toBe(1)
    const dev = await plat.store.get('device')
    expect(dev.kind === 'found' && JSON.parse(dev.data)).toEqual({ deviceId: s.state.deviceId })
    expect(await plat.key.has()).toBe(true)
  })

  it('配对码不落地：存储里搜不到它', { timeout: APP_TIMEOUT }, async () => {
    const s = await paired()
    expect(s.state.phase).toBe('ready')
    for (const name of plat.store.names()) {
      const v = await plat.store.get(name)
      expect(v.kind === 'found' && v.data.includes(gw.code)).toBe(false)
    }
  })

  it('配对码用过一次就不能再用', async () => {
    await paired()
    const other = memoryPlatform(gw.transport, () => now.getTime())
    const s2 = new Session(other, { base: '', clock })
    await s2.boot()
    const r = await s2.pairWith(gw.code, 'again')
    expect(r.ok).toBe(false)
    expect(s2.state.phase).toBe('unpaired')
  })
})

describe('同步和加密缓存', () => {
  it('同步成功：内容换上，并整份落地；文件原文逐字节不变', { timeout: APP_TIMEOUT }, async () => {
    const s = await paired()
    expect(s.state.sync).toEqual({ online: true, last_sync_at: '2026-11-25T22:13:00Z', n_synced: 1 })
    expect(Object.keys(s.state.bundle.files).sort()).toEqual(Object.keys(EXAMPLE.OK.files).sort())
    for (const [k, v] of Object.entries(EXAMPLE.OK.files)) expect(s.state.bundle.files[k]).toBe(v)
    expect(plat.store.names().sort()).toEqual(['device', 'holdings', 'snapshot']) // 持仓比例版（后端 B5）另存一份
  })

  it('冷启动：不用重新配对，不联网也能直接看到缓存', { timeout: APP_TIMEOUT }, async () => {
    await paired()
    const before = gw.requests.length
    gw.flags.down = true
    advance(3600 * 1000)
    const s2 = session()
    await s2.boot()
    expect(s2.state.phase).toBe('ready')
    expect(s2.state.deviceId).toMatch(/^d\d{12}$/)
    expect(s2.state.bundle.files[`${P}/judge/status.json`]).toBe(EXAMPLE.OK.files[`${P}/judge/status.json`])
    expect(s2.state.sync).toEqual({ online: false, last_sync_at: '2026-11-25T22:13:00Z' })
    expect(gw.requests.length).toBe(before)
    await s2.syncNow()
    expect(s2.state.sync.online).toBe(false)
    expect(s2.state.bundle.files[`${P}/judge/status.json`]).toBeTruthy()
  })

  it('冷启动之后仍然能用同一把密钥签名：网关认得', { timeout: APP_TIMEOUT }, async () => {
    await paired()
    const s2 = session()
    await s2.boot()
    await s2.syncNow()
    expect(s2.state.sync.online).toBe(true)
    expect(s2.state.notice).toBeNull()
    expect(gw.devices.size).toBe(1)
  })

  it('缓存有效期 24 小时：差一点不到还在，过了就删掉、不再显示，并提示', async () => {
    expect(CACHE_TTL_MS).toBe(24 * 3600 * 1000)
    await paired()
    gw.flags.down = true
    advance(CACHE_TTL_MS - 1000)
    const a = session()
    await a.boot()
    expect(Object.keys(a.state.bundle.files).length).toBeGreaterThan(0)
    advance(2000)
    const b = session()
    await b.boot()
    expect(b.state.phase).toBe('ready')
    expect(b.state.bundle.files).toEqual({})
    expect(b.state.notice).toEqual({ kind: 'cache_expired' })
    expect(plat.store.names()).toEqual(['device'])
  })

  it('手机时间被往回拨过：缓存按过期处理', { timeout: APP_TIMEOUT }, async () => {
    await paired()
    advance(-2 * 3600 * 1000)
    const s2 = session()
    await s2.boot()
    expect(s2.state.bundle.files).toEqual({})
  })

  it('只有设备编号、密钥不在了：算没配对', async () => {
    await paired()
    plat.key.destroy()
    const s2 = session()
    await s2.boot()
    expect(s2.state.phase).toBe('unpaired')
  })

  it('同步下来的内容没通过核对：整份拒收，手机上原来那份和缓存都不动', { timeout: APP_TIMEOUT }, async () => {
    const s = await paired()
    const cached = await plat.store.get('snapshot')
    gw.flags.tamper = 'regime.json'
    await s.syncNow()
    expect(s.state.notice?.kind).toBe('rejected')
    expect(s.state.bundle.files[`${P}/judge/regime.json`]).toBe(EXAMPLE.OK.files[`${P}/judge/regime.json`])
    expect(await plat.store.get('snapshot')).toEqual(cached)
  })

  it('响应头里没有哈希：同样整份拒收，手机上原来那份不动', async () => {
    const s = await paired()
    gw.flags.noHashHeader = true
    await s.syncNow()
    expect(s.state.notice?.kind).toBe('rejected')
    expect(s.state.bundle.files[`${P}/judge/paper_summary.json`]).toBe(EXAMPLE.OK.files[`${P}/judge/paper_summary.json`])
  })

  it('电脑交出比手机上现有的更旧的一份（回滚）：拒收，原来那份不动', async () => {
    const s = await paired()
    await gw.setBundle(EXAMPLE.EMPTY)
    await s.syncNow()
    expect(s.state.notice).toMatchObject({ kind: 'rejected' })
    expect(s.state.notice?.kind === 'rejected' && s.state.notice.message).toContain('还旧')
    expect(s.state.bundle.files[`${P}/judge/status.json`]).toBe(EXAMPLE.OK.files[`${P}/judge/status.json`])
  })

  it('证书不被信任：提示，不算联网，内容不动', async () => {
    const s = await paired()
    gw.flags.tls = true
    await s.syncNow()
    expect(s.state.notice).toEqual({ kind: 'tls' })
    expect(s.state.sync.online).toBe(false)
    expect(Object.keys(s.state.bundle.files).length).toBeGreaterThan(0)
  })

  it('连不上：离线，保留上次同步的时刻', async () => {
    const s = await paired()
    gw.flags.down = true
    await s.syncNow()
    expect(s.state.sync).toEqual({ online: false, last_sync_at: '2026-11-25T22:13:00Z', n_synced: 1 })
  })
})

describe('时钟偏差', () => {
  it('手机时间与电脑相差超过 5 分钟：被网关以 clock 拒绝，会话给出提示，不清任何东西', async () => {
    const s = await paired()
    const phone = new Session(plat, { base: '', clock: () => new Date(now.getTime() + 6 * 60 * 1000) })
    await phone.boot()
    await phone.syncNow()
    expect(phone.state.notice).toEqual({ kind: 'clock' })
    expect(phone.state.phase).toBe('ready')
    expect(await plat.key.has()).toBe(true)
    expect(plat.store.names().sort()).toEqual(['device', 'holdings', 'snapshot'])
    expect(s.state.notice).toBeNull()
  })

  it('相差 4 分钟不受影响', async () => {
    await paired()
    const phone = new Session(plat, { base: '', clock: () => new Date(now.getTime() + 4 * 60 * 1000) })
    await phone.boot()
    await phone.syncNow()
    expect(phone.state.notice).toBeNull()
  })

  it('写接口被以 clock 拒绝时也给出同一个提示', async () => {
    const s = await paired()
    s.noteRejected(new GatewayError(401, '请求时刻与服务器相差太多', 'clock'))
    expect(s.state.notice).toEqual({ kind: 'clock' })
    s.noteRejected(new GatewayError(422, 'x', 'version'))
    expect(s.state.notice).toEqual({ kind: 'clock' })
  })
})

describe('吊销', () => {
  it('网关回 401 revoked：密钥、设备编号、缓存、待发队列全部清掉，停在已吊销，不再发请求', async () => {
    const s = await paired()
    const item: QueueItem = { kind: 'seen', card: { item_id: 'x', view_ref: { ref_kind: 'freeze', ref: 'a1b2c3d4e5f60718' } } }
    await s.queue.save([item])
    expect(plat.store.names().sort()).toEqual(['device', 'holdings', 'queue', 'snapshot'])
    gw.revoke(s.state.deviceId!)
    await s.syncNow()
    expect(s.state.phase).toBe('revoked')
    expect(s.state.deviceId).toBeNull()
    expect(s.state.bundle.files).toEqual({})
    expect(plat.store.names()).toEqual([])
    expect(await plat.key.has()).toBe(false)
    const n = gw.requests.length
    await s.syncNow()
    expect(gw.requests.length).toBe(n)
  })

  it('吊销之后冷启动：什么都没有，回到未配对', async () => {
    const s = await paired()
    gw.revoke(s.state.deviceId!)
    await s.syncNow()
    const s2 = session()
    await s2.boot()
    expect(s2.state.phase).toBe('unpaired')
    expect(s2.state.bundle.files).toEqual({})
    expect(await s2.queue.load()).toEqual([])
  })

  it('别的拒绝不清东西', async () => {
    const s = await paired()
    advance(10 * 60 * 1000)
    const stale = new Session(plat, { base: '', clock: () => new Date(NOW_OK) })
    await stale.boot()
    await stale.syncNow()
    expect(stale.state.phase).toBe('ready')
    expect(plat.store.names().sort()).toEqual(['device', 'holdings', 'snapshot'])
    expect(s.state.phase).toBe('ready')
  })
})

describe('待发队列的落地', () => {
  const items: QueueItem[] = [
    { kind: 'seen', card: { item_id: 'card:2026-11-25:paper_orders', view_ref: { ref_kind: 'freeze', ref: 'a1b2c3d4e5f60718' } } },
    { kind: 'act', req: { idem: '00112233445566778899aabbccddeeff', item_id: 'card:2026-11-25:paper_orders', view_ref: { ref_kind: 'freeze', ref: 'a1b2c3d4e5f60718' }, did: '照做', client: '0.1.0' } },
  ]

  it('存下去，应用重开后原样读回来，顺序不变', async () => {
    const s = await paired()
    await s.queue.save(items)
    const s2 = session()
    await s2.boot()
    expect(await s2.queue.load()).toEqual(items)
  })

  it('队列空了就把那份文件删掉', async () => {
    const s = await paired()
    await s.queue.save(items)
    await s.queue.save([])
    expect(plat.store.names().sort()).toEqual(['device', 'holdings', 'snapshot'])
  })

  it('没有配对或已吊销时不落地任何东西', async () => {
    const s = session()
    await s.boot()
    await s.queue.save(items)
    expect(plat.store.names()).toEqual([])
  })
})
