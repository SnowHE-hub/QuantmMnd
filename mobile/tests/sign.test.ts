// @vitest-environment node
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'
import { GatewayError } from '../src/data/gateway'
import { GwClient, memoryDeviceStore, type HttpRequest, type Transport } from '../src/net/client'
import { b64decode, canonical, hex, sha256Hex, signedHeaders, verifySignature } from '../src/net/sign'
import { webCryptoKey } from '../src/platform/memory'

async function newKey() {
  const key = webCryptoKey()
  const publicKeyB64 = await key.generate()
  return { key, publicKeyB64, id: { deviceId: 'd0123456789ab', sign: (m: Uint8Array) => key.sign(m) } }
}

// 固定向量由后端 b2 分支的 canonical() 和 sign() 产出（tests/vectors/gateway_signature.json）。
// 里面只有公钥和签名，没有私钥。它证明两件事：
//   客户端拼出来的被签名串和后端逐字节相同；
//   后端的签名格式（r‖s 各 32 字节、base64，公钥是 65 字节未压缩点）客户端认得。
const V = JSON.parse(readFileSync(join(__dirname, 'vectors', 'gateway_signature.json'), 'utf8')) as {
  public_key: string
  cases: { method: string; target: string; ts: string; nonce: string; body: string; canonical: string; canonical_hex: string; sig: string }[]
}
const ENC = new TextEncoder()

describe('被签名的串：与后端逐字节一致', () => {
  it('六行，用换行连起来，结尾没有换行', () => {
    const c = canonical('GET', '/m/v1/sync/latest', '1794000000', 'ab'.repeat(12), 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855')
    expect(c.split('\n')).toEqual(['QM1', 'GET', '/m/v1/sync/latest', '1794000000', 'abababababababababababab', 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'])
    expect(c.endsWith('\n')).toBe(false)
  })

  it.each(V.cases.map((c) => [`${c.method} ${c.target}`, c] as const))('%s', async (_name, c) => {
    const mine = canonical(c.method, c.target, c.ts, c.nonce, await sha256Hex(ENC.encode(c.body)))
    expect(mine).toBe(c.canonical)
    expect(hex(ENC.encode(mine))).toBe(c.canonical_hex)
  })

  it('方法一律大写；请求体的哈希按 UTF-8 字节算（含中文）', async () => {
    const lower = V.cases.find((c) => c.method === 'get')!
    expect(lower.canonical.split('\n')[1]).toBe('GET')
    const post = V.cases.find((c) => c.method === 'POST')!
    expect(post.body).toContain('照做')
    expect(post.canonical.split('\n')[5]).toBe(await sha256Hex(ENC.encode(post.body)))
  })

  it('没有请求体时用空串的 sha256', async () => {
    expect(await sha256Hex(new Uint8Array(0))).toBe('e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855')
  })
})

describe('签名格式：后端签的，客户端这边验得过', () => {
  it.each(V.cases.map((c) => [`${c.method} ${c.target}`, c] as const))('%s', async (_name, c) => {
    expect(b64decode(c.sig)).toHaveLength(64)
    expect(b64decode(V.public_key)).toHaveLength(65)
    expect(b64decode(V.public_key)[0]).toBe(4)
    const mine = canonical(c.method, c.target, c.ts, c.nonce, await sha256Hex(ENC.encode(c.body)))
    expect(await verifySignature(V.public_key, c.sig, mine)).toBe(true)
  })

  it('串里任何一处不同，签名就验不过', async () => {
    const c = V.cases[0]
    const h = await sha256Hex(ENC.encode(c.body))
    expect(await verifySignature(V.public_key, c.sig, canonical(c.method, c.target + '/', c.ts, c.nonce, h))).toBe(false)
    expect(await verifySignature(V.public_key, c.sig, canonical(c.method, c.target, String(Number(c.ts) + 1), c.nonce, h))).toBe(false)
    expect(await verifySignature(V.public_key, c.sig, canonical(c.method, c.target, c.ts, c.nonce, h) + '\n')).toBe(false)
  })
})

describe('客户端自己签的请求', () => {
  it('四个头齐全；签名 64 字节；随机数是十六进制；时间戳是秒', async () => {
    const kp = await newKey()
    const now = new Date('2026-11-26T06:13:00+08:00')
    const body = ENC.encode('{"a":1}')
    const h = await signedHeaders(kp.id, 'post', '/m/v1/me/seen', body, now)
    expect(Object.keys(h).sort()).toEqual(['X-QM-Device', 'X-QM-Nonce', 'X-QM-Sig', 'X-QM-Ts'])
    expect(h['X-QM-Device']).toBe('d0123456789ab')
    expect(h['X-QM-Ts']).toBe(String(Math.floor(now.getTime() / 1000)))
    expect(h['X-QM-Nonce']).toMatch(/^[0-9a-f]{16,64}$/)
    expect(b64decode(h['X-QM-Sig'])).toHaveLength(64)
    expect(b64decode(kp.publicKeyB64)).toHaveLength(65)
    const msg = canonical('POST', '/m/v1/me/seen', h['X-QM-Ts'], h['X-QM-Nonce'], await sha256Hex(body))
    expect(await verifySignature(kp.publicKeyB64, h['X-QM-Sig'], msg)).toBe(true)
  })

  it('每次请求的随机数都不同', async () => {
    const { id } = await newKey()
    const seen = new Set<string>()
    for (let i = 0; i < 20; i++) seen.add((await signedHeaders(id, 'GET', '/m/v1/sync/latest', new Uint8Array(0), new Date()))['X-QM-Nonce'])
    expect(seen.size).toBe(20)
  })

  it('签名函数给出的长度不对时不发请求', async () => {
    await expect(signedHeaders({ deviceId: 'd0123456789ab', sign: async () => new Uint8Array(70) }, 'GET', '/m/v1/sync/latest', new Uint8Array(0), new Date())).rejects.toBeTruthy()
  })
})

describe('网关客户端', () => {
  const reply = (status: number, obj: unknown) => ({ status, headers: {}, body: ENC.encode(JSON.stringify(obj)) })

  async function client(transport: Transport, onRevoked?: () => void) {
    const kp = await newKey()
    const store = memoryDeviceStore()
    store.set(kp.id)
    return { store, c: new GwClient({ base: 'http://gw.invalid', transport, store, clock: () => new Date('2026-11-26T06:13:00+08:00'), onRevoked }) }
  }

  it('签的是实际发出去的字节；路径原样；没有查询参数', async () => {
    const sent: HttpRequest[] = []
    const { c } = await client(async (r) => {
      sent.push(r)
      return reply(200, { status: 'ok', reason: null, generated_at: 'x', data: null })
    })
    await c.request('POST', '/m/v1/me/seen', { ref_kind: 'freeze', ref: 'a1b2c3d4e5f60718', item_id: 'card:2026-11-25:paper_orders', client: '0.1.0' })
    expect(sent[0].url).toBe('http://gw.invalid/m/v1/me/seen')
    expect(new TextDecoder().decode(sent[0].body)).toBe('{"ref_kind":"freeze","ref":"a1b2c3d4e5f60718","item_id":"card:2026-11-25:paper_orders","client":"0.1.0"}')
    await expect(c.request('GET', '/m/v1/sync/latest?uid=u01')).rejects.toBeInstanceOf(GatewayError)
    expect(sent).toHaveLength(1)
  })

  it('没有配对时不发请求', async () => {
    const sent: HttpRequest[] = []
    const c = new GwClient({ base: 'http://gw.invalid', transport: async (r) => (sent.push(r), reply(200, {})), store: memoryDeviceStore() })
    await expect(c.request('GET', '/m/v1/sync/latest')).rejects.toMatchObject({ code: 'unpaired' })
    expect(sent).toHaveLength(0)
  })

  it('收到 401 且代号是 revoked：清掉密钥，通知上层，之后不再发请求', async () => {
    let n = 0
    let told = 0
    const { c, store } = await client(
      async () => {
        n += 1
        return reply(401, { status: 'failed', reason: '这台设备已被吊销', code: 'revoked', data: null })
      },
      () => {
        told += 1
      },
    )
    await expect(c.request('GET', '/m/v1/sync/latest')).rejects.toMatchObject({ httpStatus: 401, code: 'revoked' })
    expect(store.get()).toBeNull()
    expect(told).toBe(1)
    await expect(c.request('GET', '/m/v1/sync/latest')).rejects.toMatchObject({ code: 'unpaired' })
    expect(n).toBe(1)
  })

  it('别的 401（签名不对、时钟不对）不清密钥', async () => {
    let told = 0
    const { c, store } = await client(
      async () => reply(401, { status: 'failed', reason: '请求时刻与服务器相差太多', code: 'clock', data: null }),
      () => {
        told += 1
      },
    )
    await expect(c.request('GET', '/m/v1/sync/latest')).rejects.toMatchObject({ httpStatus: 401, code: 'clock' })
    expect(store.get()).not.toBeNull()
    expect(told).toBe(0)
  })

  it('响应的结构不对时报错，不当作成功', async () => {
    const { c } = await client(async () => reply(200, { hello: 1 }))
    await expect(c.json('GET', '/m/v1/sync/latest', undefined, () => null)).rejects.toBeInstanceOf(GatewayError)
  })
})
