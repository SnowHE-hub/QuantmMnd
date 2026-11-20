import { beforeEach, describe, expect, it } from 'vitest'
import { GatewayError } from '../src/data/gateway'
import { GwClient, memoryDeviceStore, type DeviceStore, type HttpResponse } from '../src/net/client'
import { sha256Hex } from '../src/net/sign'
import { SyncError, syncSnapshot } from '../src/net/sync'
import { EXAMPLE } from '../src/fixtures'
import { P } from './helpers'
import { APP_TIMEOUT } from './timeouts'

// 同步层的单元测试（Judge C2 的 K-3、K-4）。
// 这里的假服务器不验签，只管按路径交出字节；每一级的内容和哈希都可以单独改，
// 用来确认哈希链的每一环各自管用：拆掉任何一环，下面都有用例会失败。

const ENC = new TextEncoder()
const DEC = new TextDecoder()
const GEN = '20261125T181200Z'
const BASE = `/m/v1/sync/g/${P}/${GEN}`

interface ManFile {
  path: string
  sha256: string
  bytes: number
  status: string
}

interface World {
  latest: { schema: number; data_date: string; generation: string; path: string; index_sha256: string; generated_at: string } | null
  index: { data_date: string; trees: Record<string, { manifest: string; manifest_sha256: string; tree_sha256: string; n_files: number }> }
  manifests: Record<string, { tree: string; files: ManFile[]; tree_sha256: string }>
  /** 路径 → 响应。测试可以直接改 */
  routes: Map<string, { status: number; body: Uint8Array; headers: Record<string, string>; code?: string }>
  requests: string[]
  /** 从清单往上把哈希重新算一遍，让链自洽（用来造"内容坏了但哈希都对"的情形） */
  reseal(): Promise<void>
}

async function makeWorld(): Promise<World> {
  const w: World = {
    latest: null,
    index: { data_date: P, trees: {} },
    manifests: {},
    routes: new Map(),
    requests: [],
    async reseal() {
      for (const [tree, man] of Object.entries(w.manifests)) {
        const mb = ENC.encode(JSON.stringify(man))
        w.routes.set(`${BASE}/${tree}/manifest.json`, { status: 200, body: mb, headers: {} })
        const key = tree === 'me' ? 'users/u01' : tree
        if (w.index.trees[key]) w.index.trees[key].manifest_sha256 = await sha256Hex(mb)
      }
      const ib = ENC.encode(JSON.stringify(w.index))
      w.routes.set(`${BASE}/index.json`, { status: 200, body: ib, headers: {} })
      w.latest = { schema: 1, data_date: P, generation: GEN, path: P, index_sha256: await sha256Hex(ib), generated_at: '2026-11-26T03:31:40+08:00' }
    },
  }
  for (const [key, text] of Object.entries(EXAMPLE.OK.files)) {
    const [, tree, file] = key.split('/')
    const body = ENC.encode(text)
    const sha = await sha256Hex(body)
    w.routes.set(`${BASE}/${tree}/${file}`, { status: 200, body, headers: { 'x-qm-sha256': sha } })
    ;(w.manifests[tree] ??= { tree, files: [], tree_sha256: 'x' }).files.push({ path: file, sha256: sha, bytes: body.length, status: 'ok' })
  }
  for (const tree of Object.keys(w.manifests)) {
    w.index.trees[tree === 'me' ? 'users/u01' : tree] = { manifest: `${tree}/manifest.json`, manifest_sha256: '', tree_sha256: 'x', n_files: w.manifests[tree].files.length }
  }
  await w.reseal()
  return w
}

function reply(status: number, obj: unknown): HttpResponse {
  return { status, headers: {}, body: ENC.encode(JSON.stringify(obj)) }
}

let w: World
let store: DeviceStore
let client: GwClient

beforeEach(async () => {
  w = await makeWorld()
  store = memoryDeviceStore()
  store.set({ deviceId: 'd0123456789ab', sign: async () => new Uint8Array(64) })
  client = new GwClient({
    base: '',
    store,
    clock: () => new Date('2026-11-26T06:13:00+08:00'),
    transport: async (req) => {
      w.requests.push(req.url)
      if (req.url === '/m/v1/sync/latest') {
        return reply(200, { status: w.latest ? 'ok' : 'missing', reason: w.latest ? null : '还没有任何快照', generated_at: 'x', data: { latest: w.latest, now: null } })
      }
      const r = w.routes.get(req.url)
      if (!r) return reply(404, { status: 'failed', reason: '没有这个文件', code: 'gone', data: null })
      if (r.status !== 200) return reply(r.status, { status: 'failed', reason: '拒绝', code: r.code ?? null, data: null })
      return { status: 200, headers: r.headers, body: r.body }
    },
  })
})

const flip = (path: string, at: 'first' | 'middle' | 'last' = 'middle') => {
  const r = w.routes.get(path)!
  const body = r.body.slice()
  const i = at === 'first' ? 0 : at === 'last' ? body.length - 2 : Math.floor(body.length / 2)
  body[i] ^= 1
  w.routes.set(path, { ...r, body })
}
const rejects = (kind: string) => expect(syncSnapshot(client)).rejects.toMatchObject({ kind })
const file = (tree: string, name: string) => `${BASE}/${tree}/${name}`
const manFile = (tree: string, name: string) => w.manifests[tree].files.find((f) => f.path === name)!

describe('同步：正常路径', () => {
  it('入口、索引、四份清单、全部文件，都取自同一代；内容逐字节相同', async () => {
    const r = await syncSnapshot(client)
    expect(r.skipped).toEqual([])
    expect(r.nFiles).toBe(Object.keys(EXAMPLE.OK.files).length)
    for (const [k, v] of Object.entries(EXAMPLE.OK.files)) expect(r.bundle.files[k]).toBe(v)
    expect(w.requests[0]).toBe('/m/v1/sync/latest')
    expect(w.requests[1]).toBe(`${BASE}/index.json`)
    expect(w.requests.slice(1).every((p) => p.startsWith(BASE + '/'))).toBe(true)
    expect(w.requests).toContain(`${BASE}/me/manifest.json`)
    expect(w.requests.some((p) => p.includes('users/') || p.includes('?'))).toBe(false)
    expect(JSON.parse(r.bundle.latestRaw!)).toMatchObject({ data_date: P, generation: GEN })
  })

  it('还没有任何快照', async () => {
    w.latest = null
    await rejects('missing')
    expect(w.requests).toEqual(['/m/v1/sync/latest'])
  })
})

describe('同步：哈希链的每一环', () => {
  it.each(['first', 'middle', 'last'] as const)('索引被改了一个字节（%s）：拒收', async (at) => {
    flip(`${BASE}/index.json`, at)
    await rejects('hash')
  })

  it.each(['judge', 'research', 'ops', 'me'])('%s 的清单被改了一个字节：拒收', async (tree) => {
    flip(`${BASE}/${tree}/manifest.json`)
    await rejects('hash')
  })

  it('文件内容被改、响应头却照抄清单里的哈希：靠文件自己的哈希拒收', async () => {
    const p = file('judge', 'regime.json')
    flip(p)
    expect(w.routes.get(p)!.headers['x-qm-sha256']).toBe(manFile('judge', 'regime.json').sha256)
    await expect(syncSnapshot(client)).rejects.toMatchObject({ kind: 'hash', message: expect.stringContaining('哈希和清单对不上') })
  })

  it('文件内容没问题、响应头的哈希不对：拒收', async () => {
    const p = file('research', 'paper_orders.json')
    const r = w.routes.get(p)!
    w.routes.set(p, { ...r, headers: { 'x-qm-sha256': '0'.repeat(64) } })
    await expect(syncSnapshot(client)).rejects.toMatchObject({ kind: 'hash', message: expect.stringContaining('响应头哈希') })
  })

  it('响应头里没有哈希：拒收', async () => {
    const p = file('ops', 'health.json')
    w.routes.set(p, { ...w.routes.get(p)!, headers: {} })
    await expect(syncSnapshot(client)).rejects.toMatchObject({ kind: 'hash', message: expect.stringContaining('缺失') })
  })

  it('清单里写的字节数不对（哈希是对的，链也自洽）：拒收', async () => {
    manFile('judge', 'status.json').bytes += 1
    await w.reseal()
    await expect(syncSnapshot(client)).rejects.toMatchObject({ kind: 'hash', message: expect.stringContaining('字节数') })
  })

  it('文件被截短（清单没变）：拒收', async () => {
    const p = file('me', 'today.json')
    const r = w.routes.get(p)!
    w.routes.set(p, { ...r, body: r.body.slice(0, r.body.length - 5) })
    await rejects('hash')
  })

  it.each(['../ops/health.json', 'Status.json', 'a/b.json', 'status.json?x=1', 'status', 'x'.repeat(41) + '.json'])('清单里有不认识的文件名 %s（链自洽）：拒收，并且不去取它', async (bad) => {
    w.manifests.judge.files.push({ path: bad, sha256: 'a'.repeat(64), bytes: 1, status: 'ok' })
    await w.reseal()
    await rejects('shape')
    expect(w.requests).not.toContain(file('judge', bad))
  })

  it('索引或清单的结构不对（哈希都对）：拒收', async () => {
    ;(w.manifests.judge as unknown as { files: unknown }).files = 'x'
    await w.reseal()
    await rejects('shape')
    w = await makeWorld()
    ;(w.index as unknown as { trees: unknown }).trees = []
    await w.reseal()
    await rejects('shape')
  })

  it('清单里的条目缺哈希和字节数（文件名是对的，链自洽）：按结构不对拒收，不去取文件', async () => {
    w.manifests.judge.files = [{ path: 'status.json' } as never]
    await w.reseal()
    await rejects('shape')
    expect(w.requests).not.toContain(file('judge', 'status.json'))
  })

  it('文件不是合法的 UTF-8（哈希都对）：拒收', async () => {
    const body = new Uint8Array([0x7b, 0xff, 0xfe, 0x7d])
    const sha = await sha256Hex(body)
    w.routes.set(file('judge', 'regime.json'), { status: 200, body, headers: { 'x-qm-sha256': sha } })
    Object.assign(manFile('judge', 'regime.json'), { sha256: sha, bytes: body.length })
    await w.reseal()
    await rejects('shape')
  })
})

describe('同步：索引里列着的树必须取到（K-4）', () => {
  it.each([
    ['judge', 404],
    ['research', 404],
    ['research', 403],
    ['ops', 403],
    ['me', 404],
  ] as const)('%s 的清单返回 %s：整份拒收，不交出缺树的快照', async (tree, status) => {
    w.routes.set(`${BASE}/${tree}/manifest.json`, { status, body: new Uint8Array(0), headers: {}, code: status === 403 ? 'forbidden' : 'gone' })
    const e = await syncSnapshot(client).catch((x: unknown) => x)
    expect(e).toBeInstanceOf(SyncError)
    expect((e as SyncError).kind).toBe('missing')
    expect((e as SyncError).message).toContain(tree)
  })

  it('清单里列着的文件取不到：整份拒收', async () => {
    w.routes.delete(file('research', 'brain.json'))
    await rejects('missing')
  })

  it('索引里本来就没有的树：不去取，其余照常', async () => {
    delete w.index.trees['users/u01']
    await w.reseal()
    const r = await syncSnapshot(client)
    expect(r.skipped).toEqual(['me'])
    expect(w.requests.some((p) => p.includes('/me/'))).toBe(false)
    expect(Object.keys(r.bundle.files).some((k) => k.includes('/me/'))).toBe(false)
    expect(Object.keys(r.bundle.files).some((k) => k.includes('/judge/'))).toBe(true)
  })
})

describe('同步：回滚保护', () => {
  it('电脑交出数据日更早的一份：拒收', async () => {
    await expect(syncSnapshot(client, { data_date: '2026-11-26', generation: '20261126T181200Z' })).rejects.toMatchObject({ kind: 'rollback' })
    expect(w.requests).toEqual(['/m/v1/sync/latest'])
  })
  it('同一天里更早的一代：拒收', async () => {
    await expect(syncSnapshot(client, { data_date: P, generation: '20261125T190000Z' })).rejects.toMatchObject({ kind: 'rollback' })
  })
  it('同一代、更新的一代、更新的数据日：接受', { timeout: APP_TIMEOUT }, async () => {
    expect((await syncSnapshot(client, { data_date: P, generation: GEN })).nFiles).toBeGreaterThan(0)
    expect((await syncSnapshot(client, { data_date: P, generation: '20261125T170000Z' })).nFiles).toBeGreaterThan(0)
    expect((await syncSnapshot(client, { data_date: '2026-11-24', generation: '20261124T230000Z' })).nFiles).toBeGreaterThan(0)
    expect((await syncSnapshot(client, null)).nFiles).toBeGreaterThan(0)
  })
})

describe('同步：途中被吊销或被拒', () => {
  it('取文件时收到 401 revoked：不是普通的拒收，密钥被清掉', async () => {
    w.routes.set(file('ops', 'ledger.json'), { status: 401, body: new Uint8Array(0), headers: {}, code: 'revoked' })
    const e = await syncSnapshot(client).catch((x: unknown) => x)
    expect(e).toBeInstanceOf(GatewayError)
    expect((e as GatewayError).code).toBe('revoked')
    expect(store.get()).toBeNull()
  })

  it('取清单时收到 401 clock：原样抛出，由上层提示时间不对', async () => {
    w.routes.set(`${BASE}/judge/manifest.json`, { status: 401, body: new Uint8Array(0), headers: {}, code: 'clock' })
    await expect(syncSnapshot(client)).rejects.toMatchObject({ httpStatus: 401, code: 'clock' })
    expect(store.get()).not.toBeNull()
  })

  it('任何一种拒收都不交出半份内容', async () => {
    flip(file('ops', 'ledger.json'))
    const r = await syncSnapshot(client).then(
      (x) => x,
      () => null,
    )
    expect(r).toBeNull()
    expect(DEC.decode(w.routes.get(file('judge', 'status.json'))!.body)).toBe(EXAMPLE.OK.files[`${P}/judge/status.json`])
  })
})
