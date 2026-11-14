import type { ActionReceipt, ActionRequest, GwResponse, SectionDoc, SeenReceipt, SeenRequest, Timing, ViewRef } from '../contract/types'
import { FALSIFY_CODES, IDEM_RE } from '../contract/types'
import { vSectionDoc } from '../contract/validate'
import { readDoc, type Bundle } from './snapshot'

// 写接口的客户端一侧。两种实现：
//   MockGateway   本地模拟，规则照后端网关（docs/v2/mobile_gateway.md 第 4 节）写；
//   HttpGateway   真网关，见 src/net/httpGateway.ts。

export interface Gateway {
  seen(req: SeenRequest): Promise<GwResponse<SeenReceipt>>
  act(req: ActionRequest): Promise<GwResponse<ActionReceipt>>
}

export class GatewayError extends Error {
  constructor(
    public readonly httpStatus: number,
    message: string,
    /** 网关给的代号，例如 revoked、version、not_yet */
    public readonly code: string | null = null,
    /**
     * 这个答复是不是网关自己给的（响应体是网关的 JSON 外层，带 status 和 reason）。
     * 中继或 nginx 自己回的 302、403、404、408 之类不是：那些不算网关的判断，记录不能因此算作被拒。
     */
    public readonly fromGateway: boolean = true,
  ) {
    super(message)
  }
}

/** 模拟网关认得的一条冻结事件里的一项：条目，或合并卡 */
export interface KnownItem {
  item_id: string
  view_ref: ViewRef
  result_visible_at: string
  act_deadline: string
  /** 展开后的条目编号。普通条目是它自己；合并卡是那一段的全部条目 */
  members: string[]
}

/** 从快照的研究层取出模拟网关认得的条目和合并卡 */
export function knownFromBundle(bundle: Bundle): KnownItem[] {
  const out: KnownItem[] = []
  for (const file of ['paper_orders.json', 'brain.json']) {
    const d = readDoc<SectionDoc>(bundle, 'research', file, vSectionDoc)?.env.data
    if (!d) continue
    for (const c of d.cards) out.push({ item_id: c.item_id, view_ref: d.view_ref, result_visible_at: d.result_visible_at, act_deadline: d.act_deadline, members: [c.item_id] })
    if (d.card_id) out.push({ item_id: d.card_id, view_ref: d.view_ref, result_visible_at: d.result_visible_at, act_deadline: d.act_deadline, members: d.cards.map((c) => c.item_id) })
  }
  return out
}

const ACTION_KEYS = ['idem', 'item_id', 'view_ref', 'did', 'fraction', 'falsify_code', 'falsify', 'confidence', 'note', 'client']
const SEEN_KEYS = ['ref_kind', 'ref', 'item_id', 'client']
const REF_RE = /^[0-9a-f]{16}$/
const CLIENT_RE = /^[A-Za-z0-9._-]{1,20}$/
const WHERE = '网关日志'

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

function ok<T>(data: T, now: Date): GwResponse<T> {
  return { status: 'ok', reason: null, generated_at: isoBeijing(now), data }
}

/**
 * 本地模拟网关。规则照后端网关：
 * - 时刻只由"服务器"时钟决定；请求体里出现表外的任何字段（包括任何时间字段）拒绝；
 * - 幂等编号必须是 32 位小写十六进制；同一个编号再次提交返回第一次的结果并标 replay，内容不同则 409；
 * - 版本（view_ref）必须是 16 位十六进制并且对得上；条目不属于那个版本拒绝；
 * - 合并卡编号由服务器展开，逐条写；条目数为 0 的合并卡不可记录；
 * - pv: 开头的个人持仓行本阶段不能记；
 * - 晚记的照样收下，timing 标成 late；
 * - 设备被吊销后一律 401，代号 revoked；
 * - 定不了截止时刻（calendarDown）回 503，代号 calendar，不写；
 * - 同一个编号内容不同：退路模式回 409；用户链模式（userChain）返回第一次的结果并标 replay。
 * 序号和哈希是编的，不是账本里的值。
 */
export class MockGateway implements Gateway {
  private seq: number
  private readonly byIdem = new Map<string, { fp: string; data: ActionReceipt }>()
  private readonly receipts = new Map<string, SeenReceipt>()
  readonly log: { kind: 'seen' | 'act'; body: unknown }[] = []
  /** 置为 true 模拟这台设备被吊销 */
  revoked = false
  /** 置为 true 模拟服务器定不了截止时刻 */
  calendarDown = false
  /** 置为 true 模拟用户链模式：同一个编号内容不同时返回第一次的结果，回执记在用户链 */
  userChain = false

  constructor(
    private readonly items: () => KnownItem[],
    private readonly clock: () => Date,
    startSeq = 142,
  ) {
    this.seq = startSeq
  }

  private guard(body: object, allowed: string[]): void {
    if (this.revoked) throw new GatewayError(401, '这台设备已被吊销', 'revoked')
    for (const k of Object.keys(body)) {
      if (!allowed.includes(k)) throw new GatewayError(422, '请求体里有不认识的字段。时刻由服务器写，是谁由设备决定，这两样都不接受传入。', 'fields')
    }
  }

  private target(itemId: unknown, viewRef: unknown): KnownItem {
    const v = viewRef as { ref_kind?: unknown; ref?: unknown } | null
    if (typeof itemId !== 'string' || typeof v !== 'object' || v === null || Object.keys(v).sort().join() !== 'ref,ref_kind') {
      throw new GatewayError(422, '卡片编号或所见版本的格式不对')
    }
    if (typeof v.ref !== 'string' || !REF_RE.test(v.ref)) throw new GatewayError(422, '卡片编号或所见版本的格式不对')
    if (itemId.startsWith('pv:') || v.ref_kind === 'view') throw new GatewayError(422, '个人持仓的行本阶段还不能在手机上记录', 'not_yet')
    if (v.ref_kind !== 'freeze') throw new GatewayError(422, '卡片编号或所见版本的格式不对')
    const it = this.items().find((c) => c.item_id === itemId && c.view_ref.ref === v.ref)
    if (!it) throw new GatewayError(422, '账本里没有这张卡的这个版本。先同步，再记录。', 'version')
    if (it.members.length === 0) throw new GatewayError(422, '这张卡没有条目，不可记录', 'empty_card')
    return it
  }

  async seen(req: SeenRequest): Promise<GwResponse<SeenReceipt>> {
    this.guard(req, SEEN_KEYS)
    if (typeof req.client !== 'string' || !CLIENT_RE.test(req.client)) throw new GatewayError(422, 'client 的格式不对')
    this.target(req.item_id, { ref_kind: req.ref_kind, ref: req.ref })
    const key = `${req.ref}|${req.item_id}`
    const now = this.clock()
    const old = this.receipts.get(key)
    if (old) return ok({ ...old, first: false }, now)
    const rec: SeenReceipt = { rid: this.receipts.size + 1, recorded_at: isoBeijing(now), first: true, where: this.userChain ? '用户链' : WHERE }
    this.receipts.set(key, rec)
    this.log.push({ kind: 'seen', body: req })
    return ok(rec, now)
  }

  async act(req: ActionRequest): Promise<GwResponse<ActionReceipt>> {
    this.guard(req, ACTION_KEYS)
    const b = req as ActionRequest & { falsify?: unknown; note?: unknown }
    if (typeof b.idem !== 'string' || !IDEM_RE.test(b.idem)) throw new GatewayError(422, '幂等编号要是 32 位小写十六进制')
    if (!['照做', '不照做', '部分照做'].includes(b.did)) throw new GatewayError(422, 'did 只能是照做、不照做、部分照做')
    if (b.fraction !== undefined && b.fraction !== null && (b.did !== '部分照做' || typeof b.fraction !== 'number' || !(b.fraction > 0 && b.fraction < 1))) {
      throw new GatewayError(422, 'fraction 只用于部分照做，取值在 0 和 1 之间')
    }
    if (b.falsify_code !== undefined && !(FALSIFY_CODES as readonly string[]).includes(b.falsify_code)) throw new GatewayError(422, 'falsify_code 不在预登记的四个取值里')
    if (b.confidence !== undefined && !['低', '中', '高'].includes(b.confidence)) throw new GatewayError(422, 'confidence 只能是低、中、高')
    if (typeof b.client !== 'string' || !CLIENT_RE.test(b.client)) throw new GatewayError(422, 'client 的格式不对')
    const it = this.target(b.item_id, b.view_ref)
    const fp = JSON.stringify([b.item_id, b.view_ref, b.did, b.fraction ?? null, b.falsify_code ?? null, b.falsify ?? null, b.confidence ?? null, b.note ?? null])
    const prior = this.byIdem.get(b.idem)
    const now = this.clock()
    if (prior) {
      if (prior.fp !== fp && !this.userChain) throw new GatewayError(409, '同一个幂等编号对应了不同的内容', 'idem')
      return ok({ ...prior.data, replay: true }, now)
    }
    if (this.calendarDown) throw new GatewayError(503, '日历不够长，定不了这个决策日的截止时刻，没有写入', 'calendar')
    // 晚记的照样收下，只是标成 late。
    let timing: Timing = '结果可见前'
    if (now.getTime() >= new Date(it.act_deadline).getTime()) timing = 'late'
    else if (now.getTime() >= new Date(it.result_visible_at).getTime()) timing = '结果可见后'
    const rows = it.members.map((id) => {
      this.seq += 1
      return { item_id: id, seq: this.seq, hash: fnv8(`${this.seq}|${b.idem}|${id}|${b.did}`) }
    })
    const whole = this.items().find((c) => c.members.length > 1 && c.view_ref.ref === it.view_ref.ref && c.members.includes(it.members[0]))
    const seen = this.receipts.has(`${b.view_ref.ref}|${b.item_id}`) || (whole !== undefined && this.receipts.has(`${b.view_ref.ref}|${whole.item_id}`))
    const data: ActionReceipt = { seq: rows[0].seq, hash: rows[0].hash, recorded_at: isoBeijing(now), timing, seen, n: rows.length, batch_n: rows.length, items: rows, replay: false, receipt_where: this.userChain ? '用户链' : WHERE }
    this.byIdem.set(b.idem, { fp, data })
    this.log.push({ kind: 'act', body: req })
    return ok(data, now)
  }
}

export function newIdem(): string {
  const a = new Uint8Array(16)
  crypto.getRandomValues(a)
  return Array.from(a, (b) => b.toString(16).padStart(2, '0')).join('')
}
