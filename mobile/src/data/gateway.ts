import type { ActionReceipt, ActionRequest, Card, Envelope, SeenRequest, Timing } from '../contract/types'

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

const TIME_KEYS = ['recorded_at', 'ts', 'time', 'timestamp', 'client_time', 'at', 'date']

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
 * 本地模拟网关。按契约 4.6 节和验收测试 6、7、8 的口径行事：
 * - 时刻只由"服务器"时钟决定，请求体里带任何时间字段就拒绝；
 * - 同一个 idem 再次提交返回第一次的结果；
 * - item_id 不存在、或与 view_ref 不匹配，拒绝。
 * 序号和哈希是编的，不是账本里的值。
 */
export class MockGateway implements Gateway {
  private seq: number
  private readonly byIdem = new Map<string, Envelope<ActionReceipt>>()
  private readonly seenRefs = new Set<string>()
  readonly log: { kind: 'seen' | 'act'; body: unknown }[] = []

  constructor(
    private readonly cards: () => Card[],
    private readonly clock: () => Date,
    startSeq = 142,
  ) {
    this.seq = startSeq
  }

  private findCard(itemId: string, refKind: string, ref: string): Card {
    const card = this.cards().find((c) => c.item_id === itemId)
    if (!card) throw new GatewayError(409, '这一项不在当前版本里，没有记录')
    if (card.view_ref.ref_kind !== refKind || card.view_ref.ref !== ref) {
      throw new GatewayError(409, '这一项的版本对不上，没有记录')
    }
    return card
  }

  async seen(req: SeenRequest): Promise<Envelope<{ ok: true }>> {
    this.findCard(req.item_id, req.ref_kind, req.ref)
    this.seenRefs.add(`${req.ref_kind}|${req.ref}|${req.item_id}`)
    this.log.push({ kind: 'seen', body: req })
    return wrap({ ok: true as const }, this.clock())
  }

  async act(req: ActionRequest): Promise<Envelope<ActionReceipt>> {
    for (const k of Object.keys(req as unknown as Record<string, unknown>)) {
      if (TIME_KEYS.includes(k)) throw new GatewayError(400, '请求里不能带时间，没有记录')
    }
    const prior = this.byIdem.get(req.idem)
    if (prior) return prior
    const card = this.findCard(req.item_id, req.view_ref.ref_kind, req.view_ref.ref)
    if (req.did === '部分照做') {
      if (typeof req.fraction !== 'number' || !(req.fraction > 0 && req.fraction < 1)) {
        throw new GatewayError(400, '部分照做要给出比例，没有记录')
      }
    }
    const now = this.clock()
    let timing: Timing = '结果可见前'
    if (now.getTime() >= new Date(card.act_deadline).getTime()) timing = 'late'
    else if (now.getTime() >= new Date(card.result_visible_at).getTime()) timing = '结果可见后'
    this.seq += 1
    const res = wrap<ActionReceipt>(
      {
        seq: this.seq,
        hash: fnv8(`${this.seq}|${req.idem}|${req.item_id}|${req.did}`),
        recorded_at: isoBeijing(now),
        timing,
        seen: this.seenRefs.has(`${req.view_ref.ref_kind}|${req.view_ref.ref}|${req.item_id}`),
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
