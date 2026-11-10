import type { ActionReceipt, ActionRequest, Envelope, SeenRequest, Timing, ViewRef } from '../contract/types'
import { FALSIFY_CODES, IDEM_RE, isMergedCardId } from '../contract/types'

// 写接口的客户端一侧。本阶段只有本地模拟实现；真网关由后端提供，接上时只换实现。

export interface Gateway {
  seen(req: SeenRequest): Promise<Envelope<{ ok: true }>>
  act(req: ActionRequest): Promise<Envelope<ActionReceipt>>
}

export class GatewayError extends Error {
  constructor(
    public readonly httpStatus: number,
    message: string,
  ) {
    super(message)
  }
}

/** 模拟网关认得的一项：条目，或合并卡 */
export interface KnownItem {
  item_id: string
  view_ref: ViewRef
  result_visible_at: string
  act_deadline: string
  /** 合并卡展开后的条数；普通条目是 1 */
  n_items: number
}

const ALLOWED_KEYS = ['idem', 'item_id', 'view_ref', 'did', 'fraction', 'falsify_code', 'confidence', 'client']

function fnv8(s: string): string {
  let h = 0x811c9dc5
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i)
    h = Math.imul(h, 0x01000193) >>> 0
  }
  return h.toString(16).padStart(8, '0')
}

function isoBeijing(d: Date): string {
  const t = new Date(d.getTime() + 8 * 3600 * 1000)
  return t.toISOString().replace(/\.\d{3}Z$/, '+08:00')
}

function wrap<T>(data: T, now: Date): Envelope<T> {
  return {
    status: 'ok',
    reason: null,
    as_of: null,
    expected_as_of: null,
    generated_at: isoBeijing(now),
    source: '本地模拟网关（示例）',
    labels: [],
    notes: [],
    data,
  }
}

/**
 * 本地模拟网关。按契约 4.6 节、增补 W3、W4、W13.2 和验收测试 6、7、8 的口径行事：
 * - 时刻只由"服务器"时钟决定；请求体里出现契约之外的任何字段（包括任何时间字段）就拒绝；
 * - 幂等编号必须是 32 位小写十六进制；同一个编号再次提交返回第一次的结果；
 * - item_id 不存在、或与 view_ref 不匹配，拒绝；
 * - 合并卡编号（card:<D>:<段>）由服务器展开：一次点击写 n 条，序号连续，要么全写要么不写。
 * 序号和哈希是编的，不是账本里的值。
 */
export class MockGateway implements Gateway {
  private seq: number
  private readonly byIdem = new Map<string, Envelope<ActionReceipt>>()
  private readonly seenRefs = new Set<string>()
  readonly log: { kind: 'seen' | 'act'; body: unknown }[] = []

  constructor(
    private readonly items: () => KnownItem[],
    private readonly clock: () => Date,
    startSeq = 142,
  ) {
    this.seq = startSeq
  }

  private find(itemId: string, refKind: string, ref: string): KnownItem {
    const it = this.items().find((c) => c.item_id === itemId)
    if (!it) throw new GatewayError(409, '这一项不在当前版本里，没有记录')
    if (it.view_ref.ref_kind !== refKind || it.view_ref.ref !== ref) {
      throw new GatewayError(409, '这一项的版本对不上，没有记录')
    }
    return it
  }

  async seen(req: SeenRequest): Promise<Envelope<{ ok: true }>> {
    this.find(req.item_id, req.ref_kind, req.ref)
    this.seenRefs.add(`${req.ref_kind}|${req.ref}|${req.item_id}`)
    this.log.push({ kind: 'seen', body: req })
    return wrap({ ok: true as const }, this.clock())
  }

  async act(req: ActionRequest): Promise<Envelope<ActionReceipt>> {
    for (const k of Object.keys(req as unknown as Record<string, unknown>)) {
      if (!ALLOWED_KEYS.includes(k)) throw new GatewayError(400, '请求里有不认识的字段（时间之类的不收），没有记录')
    }
    if (typeof req.idem !== 'string' || !IDEM_RE.test(req.idem)) throw new GatewayError(400, '幂等编号的写法不对，没有记录')
    const prior = this.byIdem.get(req.idem)
    if (prior) return prior
    const it = this.find(req.item_id, req.view_ref.ref_kind, req.view_ref.ref)
    if (!['照做', '不照做', '部分照做'].includes(req.did)) throw new GatewayError(400, '动作的取值不对，没有记录')
    if (req.did === '部分照做') {
      if (typeof req.fraction !== 'number' || !(req.fraction > 0 && req.fraction < 1)) {
        throw new GatewayError(400, '部分照做要给出比例，没有记录')
      }
    } else if (req.fraction !== undefined) {
      throw new GatewayError(400, '只有部分照做才带比例，没有记录')
    }
    if (req.falsify_code !== undefined && !(FALSIFY_CODES as readonly string[]).includes(req.falsify_code)) {
      throw new GatewayError(400, '证伪条件的代码不在约定的四个里，没有记录')
    }
    if (req.confidence !== undefined && !['低', '中', '高'].includes(req.confidence)) {
      throw new GatewayError(400, '信心的取值不对，没有记录')
    }
    const now = this.clock()
    let timing: Timing = '结果可见前'
    if (now.getTime() >= new Date(it.act_deadline).getTime()) timing = 'late'
    else if (now.getTime() >= new Date(it.result_visible_at).getTime()) timing = '结果可见后'
    const merged = isMergedCardId(req.item_id)
    const n = merged ? it.n_items : 1
    const first = this.seq + 1
    this.seq += n
    const res = wrap<ActionReceipt>(
      {
        seq: first,
        hash: fnv8(`${first}|${req.idem}|${req.item_id}|${req.did}`),
        recorded_at: isoBeijing(now),
        timing,
        seen: this.seenRefs.has(`${req.view_ref.ref_kind}|${req.view_ref.ref}|${req.item_id}`),
        ...(merged ? { batch_n: n } : {}),
      },
      now,
    )
    this.byIdem.set(req.idem, res)
    this.log.push({ kind: 'act', body: req })
    return res
  }
}

export function newIdem(): string {
  const a = new Uint8Array(16)
  crypto.getRandomValues(a)
  return Array.from(a, (b) => b.toString(16).padStart(2, '0')).join('')
}
