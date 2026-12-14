import type { ActionReceipt, ActionRequest, ActualActionRequest, GwResponse, SeenReceipt, SeenRequest } from '../contract/types'
import { vActionReceipt, vGwResponse, vSeenReceipt, type Check } from '../contract/validate'
import { REFUSE_CODES, vAsk, type AskData, type AskView, type RefuseCode } from '../data/assistant'
import { GatewayError, type AskRequest, type Gateway } from '../data/gateway'
import type { DeviceKey } from '../platform/types'
import { signedHeaders, type DeviceIdentity } from './sign'

// 网关的客户端：给每个请求签名，统一处理拒绝和吊销。
// 传输层是注入的：测试和联调用 fetch；装进手机后换成原生通道（CapacitorHttp），本阶段还没有接。

export interface HttpRequest {
  method: 'GET' | 'POST'
  url: string
  headers: Record<string, string>
  body?: Uint8Array
}

export interface HttpResponse {
  status: number
  /** 键一律小写 */
  headers: Record<string, string>
  body: Uint8Array
}

export type Transport = (req: HttpRequest) => Promise<HttpResponse>

/** 当前这次运行里的设备身份（设备编号加签名函数）。设备编号另外加密落地，见 src/app/session.ts */
export interface DeviceStore {
  get(): DeviceIdentity | null
  set(id: DeviceIdentity): void
  /** 清掉密钥。设备被吊销时调用 */
  clear(): void
}

export function memoryDeviceStore(): DeviceStore {
  let id: DeviceIdentity | null = null
  return {
    get: () => id,
    set: (x) => {
      id = x
    },
    clear: () => {
      id = null
    },
  }
}

const ENC = new TextEncoder()
const DEC = new TextDecoder('utf-8', { fatal: true })

export interface GwReply {
  status: number
  headers: Record<string, string>
  bytes: Uint8Array
}

export class GwClient {
  constructor(
    private readonly o: {
      /** 例如 https://example.invalid；不带结尾的斜杠 */
      base: string
      transport: Transport
      store: DeviceStore
      clock?: () => Date
      /** 网关回 401 且代号是 revoked 时调用：上层要清空本地缓存 */
      onRevoked?: () => void
    },
  ) {}

  private now(): Date {
    return this.o.clock ? this.o.clock() : new Date()
  }

  /** 发一个带签名的请求。非 2xx 抛 GatewayError；吊销时先清密钥、通知上层，再抛 */
  async request(method: 'GET' | 'POST', path: string, body?: unknown): Promise<GwReply> {
    if (path.includes('?') || path.includes('#')) throw new GatewayError(0, '路径里不能带查询参数')
    const id = this.o.store.get()
    // 手机自己发现没有设备身份：不是网关的答复（fromGateway 为假），不能算作网关的拒绝（Judge C4 I-4）
    if (id === null) throw new GatewayError(401, '这台手机还没有配对', 'unpaired', false)
    const bytes = body === undefined ? new Uint8Array(0) : ENC.encode(JSON.stringify(body))
    const headers = await signedHeaders(id, method, path, bytes, this.now())
    if (body !== undefined) headers['Content-Type'] = 'application/json'
    const res = await this.o.transport({ method, url: this.o.base + path, headers, ...(body !== undefined ? { body: bytes } : {}) })
    if (res.status >= 200 && res.status < 300) return { status: res.status, headers: res.headers, bytes: res.body }
    let reason = `网关拒绝了这个请求（${res.status}）`
    let code: string | null = null
    // 只有响应体是网关自己的 JSON 外层（带 status 和 reason）才算网关的答复。
    // 中继或 nginx 自己回的错误页不是：原因和代号都不采信。
    let fromGateway = false
    try {
      const j = JSON.parse(DEC.decode(res.body)) as { status?: unknown; reason?: unknown; code?: unknown } | null
      if (typeof j === 'object' && j !== null && typeof j.status === 'string' && typeof j.reason === 'string') {
        fromGateway = true
        reason = j.reason
        if (typeof j.code === 'string') code = j.code
      }
    } catch {
      // 响应体不是 JSON：只留状态码
    }
    if (!fromGateway) reason = `连接异常：收到的不是家里电脑的答复（${res.status}）`
    if (res.status === 401 && code === 'revoked' && fromGateway) {
      this.o.store.clear()
      this.o.onRevoked?.()
    }
    throw new GatewayError(res.status, reason, code, fromGateway)
  }

  /** 发请求并把响应当作网关的 JSON 外层来读；data 过一遍结构校验 */
  async json<T>(method: 'GET' | 'POST', path: string, body: unknown, check: Check): Promise<GwResponse<T>> {
    const r = await this.request(method, path, body)
    let parsed: unknown
    try {
      parsed = JSON.parse(DEC.decode(r.bytes))
    } catch {
      throw new GatewayError(r.status, '网关的响应不是合法的 JSON')
    }
    const e1 = vGwResponse(parsed, 'response')
    if (e1) throw new GatewayError(r.status, `网关的响应结构不对（${e1}）`)
    const res = parsed as GwResponse<T>
    if (res.data !== null) {
      const e2 = check(res.data, 'data')
      if (e2) throw new GatewayError(r.status, `网关的响应结构不对（${e2}）`)
    }
    return res
  }
}

/** 真网关上的写接口与助手接口（C18 接通 C13/C17） */
export class HttpGateway implements Gateway {
  constructor(
    private readonly client: GwClient,
    private readonly onRejected?: (e: GatewayError) => void,
  ) {}

  seen(req: SeenRequest): Promise<GwResponse<SeenReceipt>> {
    return this.client.json<SeenReceipt>('POST', '/m/v1/me/seen', req, vSeenReceipt)
  }

  act(req: ActionRequest): Promise<GwResponse<ActionReceipt>> {
    return this.client.json<ActionReceipt>('POST', '/m/v1/me/actions', req, vActionReceipt)
  }

  actActual(req: ActualActionRequest): Promise<GwResponse<ActionReceipt>> {
    return this.client.json<ActionReceipt>('POST', '/m/v1/me/actions', req, vActionReceipt)
  }

  async ask(req: AskRequest): Promise<AskView> {
    // 严格四键白名单：只发问题、代码、日期、客户端版本，绝不附带任何持仓
    const payload = { question: req.question, code: req.code, date: req.date, client: req.client }
    try {
      const res = await this.client.json<AskData>('POST', '/m/v1/assistant/ask', payload, (x) => vAsk(x))
      if (res.status !== 'ok' || res.data === null) return { kind: 'refused', code: 'unreachable', reason: res.reason ?? '网关没有返回回答内容' }
      return { kind: 'answer', d: res.data }
    } catch (e) {
      if (e instanceof GatewayError) {
        // 401 revoked 向上抛出：由调用方停止渲染与写历史（Session.revoke 已触发清空）
        if (e.httpStatus === 401 && e.code === 'revoked' && e.fromGateway) throw e
        if (e.fromGateway) this.onRejected?.(e)
        const code: RefuseCode = e.fromGateway && e.code && (REFUSE_CODES as readonly string[]).includes(e.code) ? (e.code as RefuseCode) : 'unreachable'
        return { kind: 'refused', code, reason: e.message }
      }
      return { kind: 'refused', code: 'unreachable', reason: '联系不上家里的电脑，没有拿到回答' }
    }
  }
}

/**
 * 配对：用一次性配对码换设备编号。密钥在手机上生成（真机上在 Android Keystore 里），私钥不可导出，只把公钥交给网关。
 * 配对码由站长在自己的终端里生成，手动输入；不写进任何文件，也不落地。
 */
export async function pair(o: { base: string; transport: Transport; key: DeviceKey; store: DeviceStore; code: string; name: string }): Promise<string> {
  const pub = await o.key.generate()
  const body = ENC.encode(JSON.stringify({ code: o.code, pub, name: o.name }))
  const res = await o.transport({ method: 'POST', url: `${o.base}/m/v1/pair`, headers: { 'Content-Type': 'application/json' }, body })
  let j: { reason?: unknown; code?: unknown; data?: { device_id?: unknown } | null }
  try {
    j = JSON.parse(DEC.decode(res.body))
  } catch {
    throw new GatewayError(res.status, '网关的响应不是合法的 JSON')
  }
  if (res.status !== 200 || typeof j.data?.device_id !== 'string') {
    throw new GatewayError(res.status, typeof j.reason === 'string' ? j.reason : '配对没有成功', typeof j.code === 'string' ? j.code : null)
  }
  o.store.set({ deviceId: j.data.device_id, sign: (m) => o.key.sign(m) })
  return j.data.device_id
}

/** 用 fetch 的传输层：测试和本机联调用 */
export const fetchTransport: Transport = async (req) => {
  const r = await fetch(req.url, { method: req.method, headers: req.headers, ...(req.body ? { body: req.body as BodyInit } : {}), cache: 'no-store' })
  const headers: Record<string, string> = {}
  r.headers.forEach((v, k) => {
    headers[k.toLowerCase()] = v
  })
  return { status: r.status, headers, body: new Uint8Array(await r.arrayBuffer()) }
}
