// @vitest-environment node
import { existsSync, readFileSync } from 'node:fs'
import { beforeAll, describe, expect, it } from 'vitest'
import type { ActionRequest, SyncLatest } from '../src/contract/types'
import { vSyncLatest } from '../src/contract/validate'
import { GatewayError, newIdem } from '../src/data/gateway'
import { makeClock, type Bundle } from '../src/data/snapshot'
import { buildToday } from '../src/data/today'
import { GwClient, HttpGateway, fetchTransport, memoryDeviceStore, pair, type DeviceStore, type Transport } from '../src/net/client'
import { sha256Hex } from '../src/net/sign'
import { webCryptoKey } from '../src/platform/memory'
import { SyncError, syncSnapshot } from '../src/net/sync'

// 端到端联调：客户端的签名、同步、读法、回执和动作，对着真的后端网关跑一遍。
//
// 网关要先在本机起好：后端 b2 分支的代码、临时目录里的合成数据和临时账本、只监听 127.0.0.1。
// 起法见 mobile/README.md。这个测试平时跳过；设了环境变量 QM_E2E_INFO（网关启动时写下的
// 信息文件的路径）才跑：
//   QM_E2E_INFO=//wsl.localhost/Ubuntu/tmp/qm_e2e_info.json npx vitest run tests/e2e.gateway.test.ts
//
// 它不连任何生产地址：信息文件里写的端口只在 127.0.0.1 上。

const INFO_PATH = process.env.QM_E2E_INFO
const enabled = !!INFO_PATH && existsSync(INFO_PATH)
const d = enabled ? describe : describe.skip

interface Info {
  data_date: string
  now: string
  later: string
  pairing_code: string
  port_a: number
  port_b: number
}

d('对着本机的后端网关端到端联调', () => {
  let info: Info
  let store: DeviceStore
  let revokedCalls = 0
  let a: GwClient
  let b: GwClient
  let bundle: Bundle
  let deviceId: string
  const baseA = () => `http://127.0.0.1:${info.port_a}`
  const baseB = () => `http://127.0.0.1:${info.port_b}`

  beforeAll(async () => {
    info = JSON.parse(readFileSync(INFO_PATH!, 'utf8')) as Info
    store = memoryDeviceStore()
    deviceId = await pair({ base: baseA(), transport: fetchTransport, key: webCryptoKey(), store, code: info.pairing_code, name: 'e2e' })
    const onRevoked = () => {
      revokedCalls += 1
    }
    a = new GwClient({ base: baseA(), transport: fetchTransport, store, clock: () => new Date(info.now), onRevoked })
    b = new GwClient({ base: baseB(), transport: fetchTransport, store, clock: () => new Date(info.later), onRevoked })
  })

  it('配对：一次性配对码换到设备编号；同一个码不能再用', async () => {
    expect(deviceId).toMatch(/^d[0-9a-f]{12}$/)
    await expect(pair({ base: baseA(), transport: fetchTransport, key: webCryptoKey(), store: memoryDeviceStore(), code: info.pairing_code, name: 'again' })).rejects.toBeInstanceOf(GatewayError)
  })

  it('签名被网关接受；不带签名、改了路径的请求被拒', async () => {
    const r = await a.request('GET', '/m/v1/sync/latest')
    expect(r.status).toBe(200)
    const bare = await fetchTransport({ method: 'GET', url: `${baseA()}/m/v1/sync/latest`, headers: {} })
    expect(bare.status).toBe(401)
    await expect(a.request('GET', '/m/v1/sync/latest?x=1')).rejects.toBeInstanceOf(GatewayError)
  })

  it('同步：先 sync/latest，再按 /sync/g/<数据日>/<代>/<树>/<文件> 逐个取；用户树写 me；哈希链逐级核对', async () => {
    const res = await syncSnapshot(a)
    bundle = res.bundle
    expect(res.latest.data_date).toBe(info.data_date)
    expect(res.skipped).toEqual([])
    const keys = Object.keys(bundle.files)
    for (const f of ['judge/status.json', 'judge/calendar.json', 'judge/regime.json', 'judge/paper_summary.json', 'research/paper_orders.json', 'research/veto_summary.json', 'ops/health.json', 'ops/ledger.json', 'me/today.json']) {
      expect(keys).toContain(`${info.data_date}/${f}`)
    }
    expect(res.nFiles).toBe(keys.length)
    expect(keys.some((k) => k.includes('users/'))).toBe(false)
  })

  it('原始字节原样保存：再取一次，逐字节相同，哈希和响应头一致', async () => {
    const latest = JSON.parse(bundle.latestRaw!) as { data_date: string; generation: string }
    const r = await a.request('GET', `/m/v1/sync/g/${latest.data_date}/${latest.generation}/me/today.json`)
    const text = new TextDecoder().decode(r.bytes)
    expect(bundle.files[`${latest.data_date}/me/today.json`]).toBe(text)
    expect(await sha256Hex(new TextEncoder().encode(bundle.files[`${latest.data_date}/me/today.json`]))).toBe(r.headers['x-qm-sha256'])
  })

  it('中途被改过一个字节的文件：整份拒收', async () => {
    const flip: Transport = async (req) => {
      const r = await fetchTransport(req)
      if (req.url.endsWith('/judge/regime.json') && r.status === 200) {
        const body = r.body.slice()
        body[body.length - 3] ^= 1
        return { ...r, body }
      }
      return r
    }
    const bad = new GwClient({ base: baseA(), transport: flip, store, clock: () => new Date(info.now) })
    await expect(syncSnapshot(bad)).rejects.toMatchObject({ kind: 'hash' })
    await expect(syncSnapshot(bad)).rejects.toBeInstanceOf(SyncError)
  })

  it('真快照能被客户端读出来：每个文件都过结构校验，今日页拼得出合并卡', () => {
    const clock = makeClock(bundle, new Date(info.now))
    expect(clock.phone.ok).toBe(true)
    const m = buildToday(bundle, clock)
    expect(m.view.kind).toBe('ok')
    expect(m.sectionRows.filter((r) => r.status === 'failed')).toEqual([])
    const merged = m.cards.find((c) => c.merged)
    expect(merged?.item_id).toBe(`card:${info.data_date}:paper_orders`)
    expect(merged?.recordable.can).toBe(true)
    expect(m.hasPersonal).toBe(false)
    expect(m.freeze).not.toBeNull()
    expect(m.noAction.length).toBeGreaterThan(0)
  })

  it('回执和动作：合并卡用卡片编号，服务器展开；回执先于动作；响应带 n、items、replay、receipt_where', async () => {
    const gw = new HttpGateway(a)
    const card = buildToday(bundle, makeClock(bundle, new Date(info.now))).cards.find((c) => c.merged)!
    const seen = await gw.seen({ ref_kind: card.view_ref.ref_kind, ref: card.view_ref.ref, item_id: card.item_id, client: '0.1.0' })
    expect(seen.data).toMatchObject({ first: true, where: '网关日志' })
    const again = await gw.seen({ ref_kind: card.view_ref.ref_kind, ref: card.view_ref.ref, item_id: card.item_id, client: '0.1.0' })
    expect(again.data).toMatchObject({ first: false, recorded_at: seen.data!.recorded_at })

    const req: ActionRequest = { idem: newIdem(), item_id: card.item_id, view_ref: card.view_ref, did: '照做', falsify_code: 'underperform_pool_20d', confidence: '中', client: '0.1.0' }
    const r = (await gw.act(req)).data!
    expect(r.n).toBe(card.n_items)
    expect(r.items).toHaveLength(card.n_items)
    expect(r.items.every((x) => x.item_id.startsWith(`${info.data_date}:paper_orders:`))).toBe(true)
    expect(r.seen).toBe(true)
    expect(r.timing).toBe('结果可见前')
    expect(r.replay).toBe(false)
    expect(r.receipt_where).toBe('网关日志')
    expect(r.hash).toMatch(/^[0-9a-f]{8}$/)

    const replay = (await gw.act(req)).data!
    expect(replay.replay).toBe(true)
    expect(replay.seq).toBe(r.seq)
    expect(replay.items).toEqual(r.items)

    await expect(gw.act({ ...req, did: '不照做' })).rejects.toMatchObject({ httpStatus: 409, code: 'idem' })
  })

  it('网关的拒绝：时间字段、个人持仓行、不存在的版本、写法不对的幂等编号', async () => {
    const gw = new HttpGateway(a)
    const card = buildToday(bundle, makeClock(bundle, new Date(info.now))).cards.find((c) => c.merged)!
    const base: ActionRequest = { idem: newIdem(), item_id: card.item_id, view_ref: card.view_ref, did: '照做', client: '0.1.0' }
    await expect(gw.act({ ...base, recorded_at: info.now } as ActionRequest)).rejects.toMatchObject({ httpStatus: 422, code: 'fields' })
    await expect(gw.act({ ...base, item_id: 'pv:3fa9c1d2e4b5a6f7:r01' })).rejects.toMatchObject({ httpStatus: 422, code: 'not_yet' })
    await expect(gw.act({ ...base, view_ref: { ref_kind: 'freeze', ref: '0000000000000000' } })).rejects.toMatchObject({ httpStatus: 422, code: 'version' })
    await expect(gw.act({ ...base, idem: 'ABC' })).rejects.toMatchObject({ httpStatus: 422 })
  })

  it('过期口径：几天之后，网关的 sync/latest 说 overdue，手机自己按日历和应到时刻也判陈旧', async () => {
    const head = await b.json<SyncLatest>('GET', '/m/v1/sync/latest', undefined, vSyncLatest)
    expect(head.status).toBe('stale')
    expect(head.data?.now).toMatchObject({ behind: true, overdue: true })
    const later = buildToday(bundle, makeClock(bundle, new Date(info.later)))
    expect(later.view.kind).toBe('stale')
    if (later.view.kind === 'stale') expect(later.view.expected).toBe(head.data!.now!.expected_as_of)
    // 同一份快照在当时不算陈旧
    expect(buildToday(bundle, makeClock(bundle, new Date(info.now))).view.kind).toBe('ok')
  })

  it('晚记的照样收下，标成 late（recordable.can 为假不等于服务器拒绝）', async () => {
    const gw = new HttpGateway(b)
    const card = buildToday(bundle, makeClock(bundle, new Date(info.later))).cards.find((c) => c.merged)!
    expect(card.recordable.can).toBe(false)
    const r = (await gw.act({ idem: newIdem(), item_id: card.item_id, view_ref: card.view_ref, did: '不照做', client: '0.1.0' })).data!
    expect(r.timing).toBe('late')
    expect(r.n).toBe(card.n_items)
  })

  it('吊销：下一个请求收到 401 revoked，密钥被清掉，上层被通知，之后不再发请求', async () => {
    const r = await a.request('POST', `/m/v1/owner/devices/${deviceId}/revoke`)
    expect(r.status).toBe(200)
    expect(revokedCalls).toBe(0)
    await expect(a.request('GET', '/m/v1/sync/latest')).rejects.toMatchObject({ httpStatus: 401, code: 'revoked' })
    expect(store.get()).toBeNull()
    expect(revokedCalls).toBe(1)
    await expect(syncSnapshot(a)).rejects.toMatchObject({ code: 'unpaired' })
  })
})
