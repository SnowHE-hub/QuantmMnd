import { GatewayError, MockGateway, knownFromBundle } from '../src/data/gateway'
import type { Bundle } from '../src/data/snapshot'
import type { HttpRequest, HttpResponse, Transport } from '../src/net/client'
import { canonical, sha256Hex, verifySignature } from '../src/net/sign'
import { TransportError } from '../src/platform/types'
import { exampleAmounts, exampleHoldings } from '../src/fixtures/b5'

// 测试用的假网关：在进程里扮演后端网关的角色（配对、验签、防重放、时钟窗口、吊销、
// 同步的四级路径、回执和动作）。规则照 docs/v2/mobile_gateway.md。真网关的联调见 e2e.gateway.test.ts。

const ENC = new TextEncoder()
const DEC = new TextDecoder()

export interface FakeGateway {
  transport: Transport
  /** 一次性配对码 */
  code: string
  mock: MockGateway
  requests: { method: string; path: string }[]
  devices: Map<string, string>
  /** 可以随时改的开关 */
  flags: { down: boolean; tls: boolean; tamper: string | null; noHashHeader: boolean }
  revoke(deviceId: string): void
  setBundle(b: Bundle): Promise<void>
  /**
   * 持仓比例版（GET /m/v1/me/holdings_ratio.json）。raw 是文件原文；null 时照真网关回 200 加 missing。
   * status 不是 200 时回网关的错误外层（例如 403 forbidden）。badHash 为真时响应头的哈希故意写错
   */
  holdings: { raw: string | null; status: number; badHash: boolean; noHash: boolean }
  /**
   * C12：持仓金额版（GET /m/v1/me/holdings_amounts.json）。capable 为假时照旧网关：签名响应不带能力标记，这条路由回 404 no_route。
   * capable 为真时持仓响应带 X-QM-Capabilities: holdings_amounts=ha-1；raw 为 null 时回 200 加 missing
   */
  amounts: { raw: string | null; status: number; badHash: boolean; noHash: boolean; hashUnpadded: boolean; capable: boolean; capabilityHeader: string; noRoute: boolean }  /** C12：金额版路由被请求过几次 */
  readonly amountsRequests: number
}

function reply(status: number, obj: unknown, headers: Record<string, string> = {}): HttpResponse {
  return { status, headers, body: ENC.encode(JSON.stringify(obj)) }
}

const fail = (status: number, reason: string, code: string | null = null) => reply(status, { status: 'failed', reason, code, data: null, generated_at: 'x' })

export async function fakeGateway(bundle: Bundle, clock: () => Date, generation = '20261125T181200Z'): Promise<FakeGateway> {
  let files = new Map<string, Uint8Array>()
  let latest: Record<string, unknown> | null = null
  let mock = new MockGateway(() => [], clock)

  const build = async (b: Bundle) => {
    files = new Map()
    latest = null
    mock = new MockGateway(
      (() => {
        const k = knownFromBundle(b)
        return () => k
      })(),
      clock,
    )
    if (b.latestRaw === null) return
    const l = JSON.parse(b.latestRaw) as { data_date: string; path: string }
    const base = `/m/v1/sync/g/${l.data_date}/${generation}`
    const trees: Record<string, { path: string; sha256: string; bytes: number; status: string }[]> = {}
    for (const [key, text] of Object.entries(b.files)) {
      const [, tree, file] = key.split('/')
      const bytes = ENC.encode(text)
      files.set(`${base}/${tree}/${file}`, bytes)
      ;(trees[tree] ??= []).push({ path: file, sha256: await sha256Hex(bytes), bytes: bytes.length, status: (JSON.parse(text) as { status?: string }).status ?? 'ok' })
    }
    const index: { data_date: string; trees: Record<string, unknown> } = { data_date: l.data_date, trees: {} }
    for (const [tree, list] of Object.entries(trees)) {
      const man = ENC.encode(JSON.stringify({ tree, files: list, tree_sha256: 'x' }))
      files.set(`${base}/${tree}/manifest.json`, man)
      index.trees[tree === 'me' ? 'users/u01' : tree] = { manifest: `${tree}/manifest.json`, manifest_sha256: await sha256Hex(man), tree_sha256: 'x', n_files: list.length }
    }
    const idx = ENC.encode(JSON.stringify(index))
    files.set(`${base}/index.json`, idx)
    latest = { schema: 1, data_date: l.data_date, generation, path: l.path, index_sha256: await sha256Hex(idx), generated_at: '2026-11-26T03:31:40+08:00' }
  }
  await build(bundle)

  const devices = new Map<string, string>()
  const revoked = new Set<string>()
  const nonces = new Set<string>()
  const requests: { method: string; path: string }[] = []
  const flags = { down: false, tls: false, tamper: null as string | null, noHashHeader: false }
  const code = '0123456789abcdef0123456789abcdef'
  let amountsRequests = 0
  const holdings = { raw: bundle.latestRaw ? exampleHoldings((JSON.parse(bundle.latestRaw) as { data_date: string }).data_date, '2026-11-26T03:31:40+08:00') : null, status: 200, badHash: false, noHash: false }
  const amounts = { raw: holdings.raw ? exampleAmounts(holdings.raw, '2026-11-26T03:31:40+08:00') : null, status: 200, badHash: false, noHash: false, hashUnpadded: false, capable: false, capabilityHeader: 'holdings_amounts=ha-1', noRoute: false }
  let codeUsed = false

  const transport: Transport = async (req: HttpRequest) => {
    if (flags.down) throw new TransportError('network')
    if (flags.tls) throw new TransportError('tls')
    const path = req.url
    requests.push({ method: req.method, path })
    const body = req.body ?? new Uint8Array(0)
    if (path === '/m/v1/pair' && req.method === 'POST') {
      const b = JSON.parse(DEC.decode(body)) as { code: string; pub: string }
      if (b.code !== code || codeUsed) return fail(403, '配对码不对、已用过或已过期', 'pair')
      codeUsed = true
      const id = 'd' + String(devices.size + 1).padStart(12, '0')
      devices.set(id, b.pub)
      return reply(200, { status: 'ok', reason: null, generated_at: 'x', data: { device_id: id } })
    }
    const h = req.headers
    const dev = h['X-QM-Device']
    const ts = h['X-QM-Ts']
    const nonce = h['X-QM-Nonce']
    const sig = h['X-QM-Sig']
    const pub = dev ? devices.get(dev) : undefined
    if (!dev || !ts || !nonce || !sig || !pub) return fail(401, '需要设备签名', 'unauthenticated')
    if (revoked.has(dev)) return fail(401, '这台设备已被吊销', 'revoked')
    if (Math.abs(clock().getTime() / 1000 - Number(ts)) > 300) return fail(401, '请求时刻与服务器相差太多', 'clock')
    if (!(await verifySignature(pub, sig, canonical(req.method, path, ts, nonce, await sha256Hex(body))))) return fail(401, '签名不对', 'unauthenticated')
    if (nonces.has(`${dev}|${nonce}`)) return fail(401, '这个请求已经用过了', 'replay')
    nonces.add(`${dev}|${nonce}`)

    if (req.method === 'GET' && path === '/m/v1/sync/latest') {
      if (latest === null) return reply(200, { status: 'missing', reason: '还没有任何快照', generated_at: 'x', data: { latest: null, now: null } })
      return reply(200, { status: 'ok', reason: null, generated_at: 'x', data: { latest, now: null } })
    }
    if (req.method === 'GET' && files.has(path)) {
      let bytes = files.get(path)!
      const real = await sha256Hex(bytes)
      if (flags.tamper !== null && path.endsWith(flags.tamper)) {
        bytes = bytes.slice()
        bytes[bytes.length - 3] ^= 1
      }
      return { status: 200, headers: flags.noHashHeader ? {} : { 'x-qm-sha256': real }, body: bytes }
    }
    if (req.method === 'GET' && path === '/m/v1/me/holdings_ratio.json') {
      if (holdings.status !== 200) return fail(holdings.status, '没有权限', 'forbidden')
      if (holdings.raw === null) return reply(200, { generated_at: 'x', status: 'missing', reason: '持仓比例版还没有生成：任务没有跑成，或电脑重启后还没有重新生成', data: null })
      const bytes = ENC.encode(holdings.raw)
      const h = await sha256Hex(bytes)
      const cap: Record<string, string> = amounts.capable ? { 'x-qm-capabilities': amounts.capabilityHeader } : {}
      return { status: 200, headers: holdings.noHash ? { 'cache-control': 'no-store', ...cap } : { 'x-qm-sha256': holdings.badHash ? '0'.repeat(64) : h, 'cache-control': 'no-store', ...cap }, body: bytes }
    }
    if (req.method === 'GET' && path === '/m/v1/me/holdings_amounts.json') {
      amountsRequests += 1
      if (!amounts.capable || amounts.noRoute) return fail(404, '没有这个路由', 'no_route')
      if (amounts.status !== 200) return fail(amounts.status, '没有权限', 'forbidden')
      if (amounts.raw === null) return reply(200, { status: 'missing', reason: '持仓金额版还没有生成：金额版的开关没开、任务没有跑成，或电脑重启后还没有重新生成', data: null })
      const bytes = ENC.encode(amounts.raw)
      // hashUnpadded：错的网关只对去掉补齐的 JSON 算哈希（对的做法是对补齐后的完整字节算）
      const h = await sha256Hex(amounts.hashUnpadded ? ENC.encode(amounts.raw.replace(/ +$/, '')) : bytes)
      return { status: 200, headers: amounts.noHash ? { 'cache-control': 'no-store' } : { 'x-qm-sha256': amounts.badHash ? '0'.repeat(64) : h, 'cache-control': 'no-store' }, body: bytes }
    }
    if (req.method === 'POST' && (path === '/m/v1/me/seen' || path === '/m/v1/me/actions')) {
      try {
        const b = JSON.parse(DEC.decode(body))
        const r = path.endsWith('seen') ? await mock.seen(b) : await mock.act(b)
        return reply(200, r)
      } catch (e) {
        if (e instanceof GatewayError) return fail(e.httpStatus, e.message, e.code)
        throw e
      }
    }
    return fail(404, '没有这个接口')
  }

  return {
    transport,
    code,
    get mock() {
      return mock
    },
    requests,
    devices,
    flags,
    revoke: (id) => void revoked.add(id),
    setBundle: build,
    holdings,
    amounts,
    get amountsRequests() {
      return amountsRequests
    },
  }
}
