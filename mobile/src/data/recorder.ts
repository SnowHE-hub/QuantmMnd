import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { ActionReceipt, ActionRequest, ActualActionRequest, ViewRef } from '../contract/types'
import { IDEM_RE } from '../contract/types'
import type { Draft } from '../components/RecordSheet'
import { APP_VERSION } from '../copy/words'
import { GatewayError, newIdem, type Gateway } from './gateway'
import { ACT_TYPE, ACTUAL_DIDS, DERIVED, type ActualEntry, type ActualRecords } from './holdingsActions'

// 记录和"显示"回执的发件箱。
//
// 规矩（后端 Judge B2 的 BL-2、增补 W13.3 第 4 条、客户端 Judge C3 的 BL-2 和第 5 节）：
// 1. 一条记录一旦由用户确认，就带着它的幂等编号进发件箱，并且落地。之后不管发了几次，都用同一个编号。
// 2. 发送失败不丢记录、不换编号：留在发件箱里，稍后原样重发，直到拿到确认，或者收到明确的拒绝。
//    可重试的失败：连不上、超时、5xx、429、401 clock（手机时间不对）、2xx 但读不懂，
//    以及**没有网关错误代号**的 3xx、4xx（中继或 nginx 回的 302、403、404、408 之类，非 JSON 的错误页，
//    或网关外层里 code 为空的 4xx），提示"连接异常"（主控 C4 裁决）。
//    明确的拒绝：网关自己答复、并且带着错误代号的 4xx（版本对不上 version、退路模式下同一编号内容不同的 409 idem 等）。
// 3. 明确被拒的记录不能无声消失：转进"没记成的记录"区并落地（加密），写明原因，
//    在决策日志页列出来，直到用户自己点掉。重开应用之后还在。
// 4. 重放语义以网关为准：同一个编号、同样的内容，网关返回第一次的结果并标 replay；客户端照常当作已确认。
//    同一个编号、内容不同：退路模式回 409（按明确的拒绝处理）；用户链模式返回第一次的结果并标 replay
//    （按已确认处理，回执上写明"账本里以第一次收到的内容为准"）。客户端自己从不拿旧编号发新内容。
// 5. 对同一张卡，"显示"回执排在动作前面，收到确认之后才发动作（主控裁决）。
//    回执没有得到确认，动作就留在发件箱里等：先补发回执，确认之后再发动作。
//    回执被网关明确拒绝（例如版本对不上）时，它后面那张卡的动作不发，按第 3 条转进"没记成的记录"区。
// 6. 503 且代号是 calendar（服务器定不了截止时刻）：不按间隔反复重发，等下一次同步成功之后再用原编号发一次。
// 7. 队头不能永远堵着：同一条记录连续 STUCK_AFTER 次遇到 calendar、或连续 STUCK_AFTER 次拿到读不懂的 2xx
//    （或网关外层里没有代号的 4xx），
//    就把它移到"需处理"区（同样落地、同样在决策日志页列出），后面的照常发。需处理的记录可以由用户放回发件箱重发（编号不变），或点掉。
// 8. 发成功的回执也落地：导出一天只有一两次，在快照里出现之前，重开应用后卡片上仍然看得出已经记过。
// 9. 落地失败不吞掉：发件箱或上面两个区写盘失败时，界面提示"未能保存，请勿关闭应用"，并隔几秒重试写盘，直到写成。
// 10. 网关回 401 revoked：发件箱和各区清空，不再发任何东西，并通知上层清空本地缓存和密钥。
//
// 发件箱按顺序发：队头没有结果，后面的不发。

// 一张卡上的记录。账本只追加：再记一条时两条都保留。
export type RecordEntry =
  | { state: 'sending'; req: ActionRequest }
  | { state: 'sent'; req: ActionRequest; receipt: ActionReceipt }
  /** 在发件箱里等着发。尚未写入账本。retry 不为空表示已经试过、没发成，写的是原因 */
  | { state: 'queued'; req: ActionRequest; retry?: string }
  /** 被网关明确拒绝。没有记录 */
  | { state: 'rejected'; req: ActionRequest; reason: string }
  /** 试了几次都没有结果，已经移出发件箱，等用户处理。不确定写没写进去 */
  | { state: 'stuck'; req: ActionRequest; reason: string }

export type Records = Record<string, RecordEntry[]>

/** 记录只需要卡片的编号和版本 */
export interface CardRef {
  item_id: string
  view_ref: ViewRef
}

export type QueueItem = { kind: 'seen'; card: CardRef } | { kind: 'act'; req: ActionRequest }

/** 没记成的记录：被拒的（rejected），和试了几次没有结果、需要处理的（stuck） */
export interface Parked {
  kind: 'rejected' | 'stuck'
  req: ActionRequest
  reason: string
  /** 移进来的时刻（手机的钟），只用于显示 */
  at: string
}

/** 发成功、还没有在快照里出现的记录 */
export interface SentRecord {
  req: ActionRequest
  receipt: ActionReceipt
}

export interface ListStore<T> {
  load(): Promise<T[]>
  save(items: T[]): Promise<void>
}

/** 发件箱的落地。真机上是加密存储；不给就只在内存里 */
export type QueuePersist = ListStore<QueueItem>

export interface RecorderOptions {
  /** 网关回 401 且代号是 revoked 时调用：上层要清空本地缓存和密钥 */
  onRevoked?: () => void
  /** 网关拒绝了一次请求（吊销除外）。上层用它显示"手机时间与电脑相差过大"之类的提示 */
  onRejected?: (e: GatewayError) => void
  persist?: QueuePersist
  /** "没记成的记录"区的落地 */
  parkedStore?: ListStore<Parked>
  /** 发成功的回执的落地 */
  sentStore?: ListStore<SentRecord>
  /**
   * 快照的决策日志里已经有的记录，写成"序号:哈希前 8 位"（见 receiptKey）。发成功的回执在这里出现之后就不用再留。
   * 只比序号不够：主链和用户链各有各的序号。
   */
  knownSeqs?: ReadonlySet<string>
  /** 发送失败后隔多久再试，毫秒。依次取用，最后一个一直用下去 */
  retryDelaysMs?: number[]
  /** 写盘失败后隔多久再写，毫秒 */
  saveRetryMs?: number
  /** 每次同步成功后变一次的值（上次同步成功的时刻）。因为 calendar 停下来的发件箱，等它变了才再发 */
  syncKey?: string | null
  now?: () => Date
}

export const CLOCK_REASON = '手机时间与电脑相差过大，电脑拒绝了这次请求，没有记录。把手机时间调准后会自动重发'
export const CALENDAR_REASON = '服务器暂时无法确定截止时间，没有写入。这条记录留在待发队列里，下次同步之后用同一个编号再发'
export const RELAY_REASON = '连接异常：收到的不是家里电脑的答复（可能是中继或网络设备回的）。稍后用同一个编号自动重发'
export const CODELESS_REASON = '连接异常：电脑的答复没有错误代号，不当作拒绝。稍后用同一个编号自动重发'
export const AUTH_REASON = '电脑没有认出这台设备的这次请求，不当作对记录的拒绝。稍后用同一个编号自动重发'
export const DEFAULT_RETRY_MS = [5000, 15000, 60000]
/** 同一条记录连续这么多次没有结果，就移到"需处理"区，不再挡着后面的 */
export const STUCK_AFTER = 3
/** 发成功的回执最多留这么久 */
export const SENT_KEEP_MS = 7 * 24 * 3600 * 1000

/** 一条记录在账本里的标识：序号加哈希前 8 位 */
export function receiptKey(seq: number, hash: string): string {
  return `${seq}:${hash.slice(0, 8)}`
}

/** 503 且代号是 calendar：服务器定不了截止时刻。留在队列里，但不按间隔反复重发，等下一次同步 */
export function isCalendarHold(e: unknown): boolean {
  return e instanceof GatewayError && e.httpStatus === 503 && e.code === 'calendar'
}

/** 2xx 但响应读不懂：不知道写没写进去 */
export function isUnreadable(e: unknown): boolean {
  return e instanceof GatewayError && e.httpStatus >= 200 && e.httpStatus < 300
}

/**
 * 明确的拒绝（主控 C4 的裁决）：只有网关自己答复的 4xx（响应体是网关的 JSON 外层），并且带着网关的错误代号（`code`），才算被拒。
 * 429（太频繁）、401 clock（手机时间不对）不算；401 revoked 另行处理（清空）。
 * 没有代号的 302、403、404、408，以及响应体不是 JSON 的，一律不算：留在队列里重发，提示"连接异常"。
 */
export function isRefusal(e: unknown): boolean {
  if (!(e instanceof GatewayError) || !e.fromGateway) return false
  if (e.httpStatus < 400 || e.httpStatus >= 500 || e.httpStatus === 429) return false
  if (typeof e.code !== 'string' || e.code === '') return false
  // 401 是设备认证层的失败（签名不对、不认识这台设备、请求重放），不是网关对这条记录的判断（主控对 Judge C4 I-1 的裁决）。
  // 只有 revoked 清空（另行处理），clock 按可重试；其余带代号的 401 计次，见 isAuth401
  return e.httpStatus !== 401
}

/**
 * 网关外层、401、带代号、但不是 revoked 也不是 clock（例如 unauthenticated、replay）：不算被拒。
 * 和没有代号的 4xx 一样计次，连续 STUCK_AFTER 次移到"需处理"区，可以用原编号重发。
 */
export function isAuth401(e: unknown): boolean {
  return e instanceof GatewayError && e.fromGateway && e.httpStatus === 401 && typeof e.code === 'string' && e.code !== '' && e.code !== 'clock' && e.code !== 'revoked'
}

/**
 * 网关的 JSON 外层、4xx、但没有代号：按主控的裁决不算被拒，按可重试处理。
 * 它可能是网关自己的判断（后端有几处 422、404 不带代号），重发多少次都一样，所以和读不懂的 2xx 一样计次，
 * 连续 STUCK_AFTER 次就移到"需处理"区，不让它永远挡在队头。中继回的错误网页（不是 JSON 外层）不计次：那是线路的事，一直重发。
 */
export function isCodeless4xx(e: unknown): boolean {
  return e instanceof GatewayError && e.fromGateway && e.httpStatus >= 400 && e.httpStatus < 500 && e.httpStatus !== 429 && (typeof e.code !== 'string' || e.code === '')
}

/** 这个失败值不值得原样重发。不是明确的拒绝，就值得 */
export function isRetryable(e: unknown): boolean {
  return !isRefusal(e)
}

function retryText(e: unknown): string {
  if (e instanceof GatewayError && e.code === 'clock' && e.fromGateway) return CLOCK_REASON
  if (e instanceof GatewayError && e.httpStatus === 429) return '请求太频繁，电脑没有收。稍后自动重发'
  if (e instanceof GatewayError && e.httpStatus >= 500) return '家里的电脑出了错，不确定写没写进去。稍后用同一个编号自动重发'
  if (isUnreadable(e)) return '电脑的答复读不懂，不确定写没写进去。稍后用同一个编号自动重发'
  if (isAuth401(e)) return `${AUTH_REASON}（${(e as GatewayError).code}：${(e as GatewayError).message}）`
  if (isCodeless4xx(e)) return `${CODELESS_REASON}（${(e as GatewayError).httpStatus}：${(e as GatewayError).message}）`
  if (e instanceof GatewayError && e.httpStatus !== 0) return RELAY_REASON
  return '没有发出去。稍后用同一个编号自动重发'
}

function seenKey(card: CardRef): string {
  return `${card.view_ref.ref_kind}|${card.view_ref.ref}|${card.item_id}`
}
const cardOf = (req: ActionRequest): CardRef => ({ item_id: req.item_id, view_ref: req.view_ref })

const isViewRef = (v: unknown): v is ViewRef =>
  typeof v === 'object' && v !== null && typeof (v as ViewRef).ref_kind === 'string' && typeof (v as ViewRef).ref === 'string'
const isReq = (r: unknown): r is ActionRequest => {
  const x = r as ActionRequest
  return typeof r === 'object' && r !== null && typeof x.idem === 'string' && IDEM_RE.test(x.idem) && typeof x.item_id === 'string' && isViewRef(x.view_ref) && typeof x.did === 'string'
}

/** 落地的发件箱里读回来的一项是不是合规。不合规的不发（结构只会在应用升级改了写法之后才对不上） */
export function isQueueItem(x: unknown): x is QueueItem {
  if (typeof x !== 'object' || x === null) return false
  const q = x as { kind?: unknown; card?: unknown; req?: unknown }
  if (q.kind === 'seen') {
    const c = q.card as CardRef | undefined
    return typeof c === 'object' && c !== null && typeof c.item_id === 'string' && isViewRef(c.view_ref)
  }
  return q.kind === 'act' && isReq(q.req)
}
const isParked = (x: unknown): x is Parked => {
  const p = x as Parked
  return typeof x === 'object' && x !== null && (p.kind === 'rejected' || p.kind === 'stuck') && isReq(p.req) && typeof p.reason === 'string' && typeof p.at === 'string'
}
const isSent = (x: unknown): x is SentRecord => {
  const s = x as SentRecord
  return typeof x === 'object' && x !== null && isReq(s.req) && typeof s.receipt === 'object' && s.receipt !== null && typeof s.receipt.seq === 'number' && typeof s.receipt.recorded_at === 'string'
}

type Area = 'queue' | 'parked' | 'sent'

export function useRecorder(gateway: Gateway, online: boolean, opts: RecorderOptions = {}) {
  const [records, setRecords] = useState<Records>({})
  const [queued, setQueued] = useState(0)
  const [parked, setParked] = useState<Parked[]>([])
  const [saveFailed, setSaveFailed] = useState(false)
  const hasStores = opts.persist !== undefined || opts.parkedStore !== undefined || opts.sentStore !== undefined
  const [loaded, setLoaded] = useState(!hasStores)
  const queue = useRef<QueueItem[]>([])
  const parkedRef = useRef<Parked[]>([])
  const sentRef = useRef<SentRecord[]>([])
  /** 这一版的这张卡，回执已经确认过，或者已经在发件箱里 */
  const seenKnown = useRef(new Set<string>())
  const revoked = useRef(false)
  const attempts = useRef(0)
  /** 每条记录（按幂等编号；回执按它的键）连续没有结果的次数 */
  const tries = useRef(new Map<string, number>())
  /** 队头发送失败，正在等定时重试 */
  const waiting = useRef(false)
  /** 队头遇到 503 calendar：停下来，等下一次同步成功 */
  const held = useRef(false)
  const timer = useRef<number | undefined>(undefined)
  const onlineRef = useRef(online)
  onlineRef.current = online
  const gatewayRef = useRef(gateway)
  gatewayRef.current = gateway
  const optsRef = useRef(opts)
  optsRef.current = opts
  const delaysKey = (opts.retryDelaysMs ?? DEFAULT_RETRY_MS).join(',')
  const delays = useMemo(() => delaysKey.split(',').map(Number), [delaysKey])

  const put = useCallback((itemId: string, idem: string, next: RecordEntry) => {
    setRecords((r) => {
      const list = r[itemId] ?? []
      const i = list.findIndex((e) => e.req.idem === idem)
      const copy = i >= 0 ? list.map((e, j) => (j === i ? next : e)) : [...list, next]
      return { ...r, [itemId]: copy }
    })
  }, [])

  // ---- 落地：写不成不吞掉，隔几秒再写，直到写成 ----
  const dirty = useRef(new Set<Area>())
  const saveTimer = useRef<number | undefined>(undefined)
  const alive = useRef(true)
  const writing = useRef(false)
  const writeOut = useCallback(async () => {
    if (writing.current) return
    writing.current = true
    try {
      const o = optsRef.current
      const jobs: [Area, (() => Promise<void>) | undefined][] = [
        ['queue', o.persist ? () => o.persist!.save([...queue.current]) : undefined],
        ['parked', o.parkedStore ? () => o.parkedStore!.save([...parkedRef.current]) : undefined],
        ['sent', o.sentStore ? () => o.sentStore!.save([...sentRef.current]) : undefined],
      ]
      const failed = new Set<Area>()
      // 写的过程中又有变动会重新标上，所以转到没有新标记为止
      for (let round = 0; round < 20; round++) {
        const todo = jobs.filter(([name]) => dirty.current.has(name) && !failed.has(name))
        if (todo.length === 0) break
        for (const [name, job] of todo) {
          dirty.current.delete(name)
          if (!job || revoked.current) continue
          try {
            await job()
          } catch {
            failed.add(name)
          }
        }
      }
      for (const name of failed) dirty.current.add(name)
    } finally {
      writing.current = false
    }
    if (!alive.current) return
    const bad = dirty.current.size > 0
    setSaveFailed(bad)
    window.clearTimeout(saveTimer.current)
    if (bad) saveTimer.current = window.setTimeout(() => void writeOut(), optsRef.current.saveRetryMs ?? 3000)
  }, [])
  const touch = useCallback(
    (name: Area) => {
      dirty.current.add(name)
      void writeOut()
    },
    [writeOut],
  )

  /** 发件箱每次变动之后调用：更新计数并落地 */
  const changed = useCallback(() => {
    setQueued(queue.current.length)
    touch('queue')
  }, [touch])

  /** 把一条记录转进"没记成的记录"区并落地 */
  const park = useCallback(
    (kind: Parked['kind'], req: ActionRequest, reason: string) => {
      const at = (optsRef.current.now ? optsRef.current.now() : new Date()).toISOString().replace(/\.\d{3}Z$/, 'Z')
      parkedRef.current = [...parkedRef.current.filter((x) => x.req.idem !== req.idem), { kind, req, reason, at }]
      setParked(parkedRef.current)
      put(req.item_id, req.idem, kind === 'rejected' ? { state: 'rejected', req, reason } : { state: 'stuck', req, reason })
      touch('parked')
    },
    [put, touch],
  )

  const handleRevoked = useCallback((e: unknown): boolean => {
    // 只有网关自己回的 401 加代号 revoked 才算吊销；别的状态码带这个词、或者不是网关的答复，都不清空
    if (!(e instanceof GatewayError) || e.httpStatus !== 401 || e.code !== 'revoked' || !e.fromGateway) return false
    if (!revoked.current) {
      revoked.current = true
      queue.current = []
      parkedRef.current = []
      sentRef.current = []
      dirty.current.clear()
      window.clearTimeout(saveTimer.current)
      seenKnown.current.clear()
      // 界面上的待发、已记录字样也一起清掉：设备已经不是这台了
      setRecords({})
      setParked([])
      setSaveFailed(false)
      setQueued(0)
      optsRef.current.onRevoked?.()
    }
    return true
  }, [])

  const flushRef = useRef<() => Promise<void>>(async () => undefined)

  /** 按顺序发。队头成功或被明确拒绝才轮到下一条；可重试的失败就停下，稍后从同一条接着发。 */
  const run = useCallback(async () => {
    waiting.current = false
    window.clearTimeout(timer.current)
    let again = false
    /** 连续没有结果的次数加一；到了上限返回 true */
    const strike = (key: string): boolean => {
      const n = (tries.current.get(key) ?? 0) + 1
      tries.current.set(key, n)
      return n >= STUCK_AFTER
    }
    while (onlineRef.current && !revoked.current && !held.current && queue.current.length > 0) {
      const item = queue.current[0]
      const key = item.kind === 'seen' ? seenKey(item.card) : item.req.idem
      /** 队头是回执而它没有结果：这张卡这一版的动作不能在没有回执的情况下发出去，全部转进"没记成"区 */
      const parkActsOf = (card: CardRef, kind: Parked['kind'], reason: string) => {
        const k = seenKey(card)
        seenKnown.current.delete(k)
        queue.current = queue.current.filter((q, i) => {
          if (i === 0 || q.kind !== 'act' || seenKey(cardOf(q.req)) !== k) return true
          park(kind, q.req, reason)
          return false
        })
      }
      try {
        if (item.kind === 'seen') {
          const c = item.card
          await gatewayRef.current.seen({ ref_kind: c.view_ref.ref_kind, ref: c.view_ref.ref, item_id: c.item_id, client: APP_VERSION })
        } else {
          put(item.req.item_id, item.req.idem, { state: 'sending', req: item.req })
          const res = await gatewayRef.current.act(item.req)
          // 2xx 但外层不是 ok 或没有内容：读不懂，不知道写没写进去（按 2xx 计，不当作拒绝）
          if (res.status !== 'ok' || res.data === null) throw new GatewayError(200, res.reason ?? '电脑的答复里没有记录结果')
          put(item.req.item_id, item.req.idem, { state: 'sent', req: item.req, receipt: res.data })
          sentRef.current = [...sentRef.current.filter((s) => s.req.idem !== item.req.idem), { req: item.req, receipt: res.data }]
          touch('sent')
        }
        attempts.current = 0
        tries.current.delete(key)
      } catch (e) {
        if (handleRevoked(e)) break
        if (e instanceof GatewayError) optsRef.current.onRejected?.(e)
        if (isCalendarHold(e) && item.kind === 'act') {
          if (strike(key)) {
            // 这张卡服务器一直定不了截止时刻：移到"需处理"区，后面的照常发
            park('stuck', item.req, `服务器连续 ${STUCK_AFTER} 次无法确定这张卡的截止时间，没有写入。已移出待发队列`)
            tries.current.delete(key)
          } else {
            // 留在队头，编号不变；不排定时重发，等下一次同步成功再发。
            held.current = true
            for (const q of queue.current) if (q.kind === 'act') put(q.req.item_id, q.req.idem, { state: 'queued', req: q.req, retry: CALENDAR_REASON })
            break
          }
        } else if ((isUnreadable(e) || isCodeless4xx(e) || isAuth401(e)) && strike(key)) {
          const why = isUnreadable(e)
            ? `电脑连续 ${STUCK_AFTER} 次的答复都读不懂，不确定写没写进去。已移出待发队列`
            : isAuth401(e)
              ? `电脑连续 ${STUCK_AFTER} 次没有认出这台设备的请求（${(e as GatewayError).code}：${(e as GatewayError).message}），没有写入。先在电脑上看一下这台设备的状态；已移出待发队列，可以用同一个编号重发`
              : `电脑连续 ${STUCK_AFTER} 次回了没有错误代号的答复（${(e as GatewayError).httpStatus}：${(e as GatewayError).message}），不确定是不是电脑的判断，没有写入。已移出待发队列`
          if (item.kind === 'seen') parkActsOf(item.card, 'stuck', `显示回执没有得到确认（${why}），这条记录没有发出`)
          else park('stuck', item.req, why)
          tries.current.delete(key)
        } else if (isRetryable(e)) {
          // 不丢、不换编号：这一条留在队头，稍后原样重发。
          // 队头卡住了，后面的也都在等：给每条待发的动作写上原因。
          const why = retryText(e)
          for (const q of queue.current) if (q.kind === 'act') put(q.req.item_id, q.req.idem, { state: 'queued', req: q.req, retry: why })
          again = true
          break
        } else {
          // 明确的拒绝：如实标出来，并转进"没记成的记录"区留痕。
          const why = e instanceof GatewayError ? e.message : '没有记录'
          if (item.kind === 'seen') parkActsOf(item.card, 'rejected', `显示回执被电脑拒绝（${why}），这条记录没有发出`)
          else park('rejected', item.req, why)
          tries.current.delete(key)
        }
      }
      if (revoked.current) break
      queue.current.shift()
      changed()
    }
    if (again && !revoked.current) {
      waiting.current = true
      const d = delays[Math.min(attempts.current, delays.length - 1)]
      attempts.current += 1
      timer.current = window.setTimeout(() => void flushRef.current(), d)
    }
  }, [changed, delays, handleRevoked, park, put, touch])

  /**
   * 同一时刻只有一轮在发。正在发的时候再叫：记下"还要再看一遍"，等的是同一轮，
   * 它结束前会把后来进队的也发掉。发的过程中出了意料之外的错就停下，不自己打转。
   */
  const running = useRef(false)
  const rerun = useRef(false)
  const current = useRef<Promise<void>>(Promise.resolve())
  const flush = useCallback((): Promise<void> => {
    if (running.current) {
      rerun.current = true
      return current.current
    }
    running.current = true
    current.current = (async () => {
      try {
        do {
          rerun.current = false
          await run()
        } while (rerun.current && !waiting.current && !held.current)
      } catch {
        // 意料之外的错：这一轮到此为止，下次有人叫再发
      } finally {
        running.current = false
      }
    })()
    return current.current
  }, [run])
  flushRef.current = flush

  /** 把这张卡当前这一版的回执放进发件箱（只放一次） */
  const enqueueSeen = useCallback(
    (card: CardRef) => {
      const key = seenKey(card)
      if (seenKnown.current.has(key) || revoked.current) return
      seenKnown.current.add(key)
      queue.current.push({ kind: 'seen', card: { item_id: card.item_id, view_ref: card.view_ref } })
      changed()
    },
    [changed],
  )

  /** 卡片有一半以上在屏幕内并停留满 1 秒后调用。 */
  const markSeen = useCallback(
    (card: CardRef) => {
      enqueueSeen(card)
      void flush()
    },
    [enqueueSeen, flush],
  )

  const enqueueAct = useCallback(
    (req: ActionRequest) => {
      // 先有回执，再有动作：回执没发过就排在这条动作前面。两样一起进发件箱并落地，然后才开始发。
      enqueueSeen(cardOf(req))
      queue.current.push({ kind: 'act', req })
      put(req.item_id, req.idem, held.current ? { state: 'queued', req, retry: CALENDAR_REASON } : { state: 'queued', req })
      changed()
    },
    [changed, enqueueSeen, put],
  )

  const commit = useCallback(
    async (card: CardRef, draft: Draft) => {
      const req: ActionRequest = {
        idem: newIdem(),
        item_id: card.item_id,
        view_ref: card.view_ref,
        did: draft.did,
        ...(draft.fraction !== undefined ? { fraction: draft.fraction } : {}),
        ...(draft.falsify_code ? { falsify_code: draft.falsify_code } : {}),
        ...(draft.confidence ? { confidence: draft.confidence } : {}),
        client: APP_VERSION,
      }
      if (revoked.current) {
        put(card.item_id, req.idem, { state: 'rejected', req, reason: '这台设备已被吊销，没有记录' })
        return
      }
      enqueueAct(req)
      await flush()
    },
    [enqueueAct, flush, put],
  )

  /** 用户看过了，把"没记成的记录"里的一条点掉 */
  const dismissParked = useCallback(
    (idem: string) => {
      parkedRef.current = parkedRef.current.filter((p) => p.req.idem !== idem)
      setParked(parkedRef.current)
      touch('parked')
    },
    [touch],
  )

  /** 把"需处理"的一条放回发件箱重发。编号不变：如果其实已经写进去了，网关按重放处理，不会多记 */
  const retryParked = useCallback(
    (idem: string) => {
      const p = parkedRef.current.find((x) => x.req.idem === idem)
      if (!p || p.kind !== 'stuck' || revoked.current) return
      parkedRef.current = parkedRef.current.filter((x) => x.req.idem !== idem)
      setParked(parkedRef.current)
      touch('parked')
      tries.current.delete(idem)
      enqueueAct(p.req)
      void flush()
    },
    [enqueueAct, flush, touch],
  )

  // 应用重开后把落地的东西读回来：待发的重新显示成"待发"（编号不变）；没记成的、已经发成的也照原样显示。
  useEffect(() => {
    const o = optsRef.current
    if (!o.persist && !o.parkedStore && !o.sentStore) return
    let on = true
    const safe = async <T,>(s: ListStore<T> | undefined, ok: (x: unknown) => x is T): Promise<T[]> => {
      if (!s) return []
      try {
        const x: unknown = await s.load()
        return Array.isArray(x) ? x.filter(ok) : []
      } catch {
        return []
      }
    }
    void Promise.all([safe(o.persist, isQueueItem), safe(o.parkedStore, isParked), safe(o.sentStore, isSent)]).then(([items, parkedItems, sentItems]) => {
      if (!on) return
      queue.current = [...items, ...queue.current]
      for (const it of items) {
        if (it.kind === 'seen') seenKnown.current.add(seenKey(it.card))
        else put(it.req.item_id, it.req.idem, { state: 'queued', req: it.req })
      }
      parkedRef.current = [...parkedItems, ...parkedRef.current]
      for (const p of parkedItems) put(p.req.item_id, p.req.idem, p.kind === 'rejected' ? { state: 'rejected', req: p.req, reason: p.reason } : { state: 'stuck', req: p.req, reason: p.reason })
      setParked(parkedRef.current)
      // 发成的回执：已经在快照的决策日志里出现的、太旧的，不再留
      const nowMs = (optsRef.current.now ? optsRef.current.now() : new Date()).getTime()
      const known = optsRef.current.knownSeqs
      const keep = sentItems.filter((s) => !(known && known.has(receiptKey(s.receipt.seq, s.receipt.hash))) && nowMs - new Date(s.receipt.recorded_at).getTime() < SENT_KEEP_MS)
      sentRef.current = [...keep, ...sentRef.current]
      for (const s of keep) put(s.req.item_id, s.req.idem, { state: 'sent', req: s.req, receipt: s.receipt })
      if (keep.length !== sentItems.length) touch('sent')
      setQueued(queue.current.length)
      setLoaded(true)
    })
    return () => {
      on = false
    }
  }, [put, touch])

  // 快照的决策日志里出现了：落地的那份回执可以不留了（这次运行里卡片上的显示不动）
  const known = opts.knownSeqs
  useEffect(() => {
    if (!known || !loaded) return
    const keep = sentRef.current.filter((s) => !known.has(receiptKey(s.receipt.seq, s.receipt.hash)))
    if (keep.length === sentRef.current.length) return
    sentRef.current = keep
    touch('sent')
  }, [known, loaded, touch])

  useEffect(() => {
    if (online && loaded) void flush()
  }, [online, loaded, flush])

  // 同步成功了一次：因为 calendar 停下来的发件箱再发一次（快照和日历可能已经更新）。
  const syncKey = opts.syncKey
  const lastSyncKey = useRef(syncKey)
  useEffect(() => {
    if (lastSyncKey.current === syncKey) return
    lastSyncKey.current = syncKey
    if (!held.current) return
    held.current = false
    void flush()
  }, [syncKey, flush])

  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
      window.clearTimeout(timer.current)
      window.clearTimeout(saveTimer.current)
    }
  }, [])

  return { records, markSeen, commit, flush, queued, pendingQueue: queue, parked, dismissParked, retryParked, saveFailed }
}

// ---------------------------------------------------------------------------- C18：持仓行为（C13）确认的加密发件箱

export interface ActualQueueItem {
  req: ActualActionRequest
}

export interface ActualSentRecord {
  req: ActualActionRequest
  receipt: ActionReceipt
}

export interface ActualRejectedRecord {
  req: ActualActionRequest
  reason: string
  at: string
}

export interface ActualRecorderOptions {
  /** 网关回 401 且代号是 revoked 时调用：上层要清空本地缓存和密钥 */
  onRevoked?: () => void
  /** 网关拒绝了一次请求（吊销除外）。上层用它显示"手机时间与电脑相差过大"之类的提示 */
  onRejected?: (e: GatewayError) => void
  /** 待发队列的加密落地 */
  persist?: ListStore<ActualQueueItem>
  /** 发成功回执的加密落地 */
  sentStore?: ListStore<ActualSentRecord>
  /** 明确拒绝/连续失败移出队列的记录落地（Judge R5 P3-A2） */
  rejectedStore?: ListStore<ActualRejectedRecord>
  /** 快照决策日志里已经出现的记录（序号:哈希前 8 位） */
  knownSeqs?: ReadonlySet<string>
  /** 每次同步成功后变一次的值：因为 503 calendar 暂停时等同步后再重发 */
  syncKey?: string | null
  retryDelaysMs?: number[]
  saveRetryMs?: number
  now?: () => Date
}

const isActualReq = (r: unknown): r is ActualActionRequest => {
  if (typeof r !== 'object' || r === null) return false
  const x = r as ActualActionRequest
  return (
    typeof x.idem === 'string' &&
    IDEM_RE.test(x.idem) &&
    typeof x.item_id === 'string' &&
    isViewRef(x.view_ref) &&
    typeof x.did === 'string' &&
    (ACTUAL_DIDS as readonly string[]).includes(x.did) &&
    x.act_type === ACT_TYPE &&
    x.derived === DERIVED &&
    (x.note === undefined || typeof x.note === 'string') &&
    typeof x.client === 'string'
  )
}

export function isActualQueueItem(x: unknown): x is ActualQueueItem {
  return typeof x === 'object' && x !== null && isActualReq((x as ActualQueueItem).req)
}

export function isActualSent(x: unknown): x is ActualSentRecord {
  const s = x as ActualSentRecord
  return (
    typeof x === 'object' &&
    x !== null &&
    isActualReq(s.req) &&
    typeof s.receipt === 'object' &&
    s.receipt !== null &&
    typeof s.receipt.seq === 'number' &&
    typeof s.receipt.hash === 'string' &&
    typeof s.receipt.recorded_at === 'string'
  )
}

export function isActualRejected(x: unknown): x is ActualRejectedRecord {
  const r = x as ActualRejectedRecord
  return typeof x === 'object' && x !== null && isActualReq(r.req) && typeof r.reason === 'string' && typeof r.at === 'string'
}

type ActualArea = 'queue' | 'sent' | 'rejected'

/**
 * C18（主控裁定）：C13 持仓行为确认走加密发件箱，不丢记录、不换幂等号；
 * 可重试失败保留原 idem 标 queued 并在联网后自动重发；连续 STUCK_AFTER 次无结果或显式 4xx 拒绝移出队列标 rejected 并持久化，不阻塞后续队列；
 * 401 revoked 立刻清空并通知上层；卸载后不再种下定时器。
 */
export function useActualRecorder(gateway: Gateway, online: boolean, opts: ActualRecorderOptions = {}) {
  const [records, setRecords] = useState<ActualRecords>({})
  const [queued, setQueued] = useState(0)
  const [rejectedCount, setRejectedCount] = useState(0)
  const [saveFailed, setSaveFailed] = useState(false)
  const hasStores = opts.persist !== undefined || opts.sentStore !== undefined || opts.rejectedStore !== undefined
  const [loaded, setLoaded] = useState(!hasStores)
  const queue = useRef<ActualQueueItem[]>([])
  const sentRef = useRef<ActualSentRecord[]>([])
  const rejectedRef = useRef<ActualRejectedRecord[]>([])
  const revoked = useRef(false)
  const attempts = useRef(0)
  const tries = useRef(new Map<string, number>())
  const waiting = useRef(false)
  const held = useRef(false)
  const timer = useRef<number | undefined>(undefined)
  const onlineRef = useRef(online)
  onlineRef.current = online
  const gatewayRef = useRef(gateway)
  gatewayRef.current = gateway
  const optsRef = useRef(opts)
  optsRef.current = opts
  const delaysKey = (opts.retryDelaysMs ?? DEFAULT_RETRY_MS).join(',')
  const delays = useMemo(() => delaysKey.split(',').map(Number), [delaysKey])

  const put = useCallback((itemId: string, idem: string, next: ActualEntry) => {
    setRecords((r) => {
      const list = r[itemId] ?? []
      const i = list.findIndex((e) => e.req.idem === idem)
      const copy = i >= 0 ? list.map((e, j) => (j === i ? next : e)) : [...list, next]
      return { ...r, [itemId]: copy }
    })
  }, [])

  const dirty = useRef(new Set<ActualArea>())
  const saveTimer = useRef<number | undefined>(undefined)
  const alive = useRef(true)
  const writing = useRef(false)
  const writeOut = useCallback(async () => {
    if (writing.current) return
    writing.current = true
    try {
      const o = optsRef.current
      const jobs: [ActualArea, (() => Promise<void>) | undefined][] = [
        ['queue', o.persist ? () => o.persist!.save([...queue.current]) : undefined],
        ['sent', o.sentStore ? () => o.sentStore!.save([...sentRef.current]) : undefined],
        ['rejected', o.rejectedStore ? () => o.rejectedStore!.save([...rejectedRef.current]) : undefined],
      ]
      const failed = new Set<ActualArea>()
      for (let round = 0; round < 20; round++) {
        const todo = jobs.filter(([name]) => dirty.current.has(name) && !failed.has(name))
        if (todo.length === 0) break
        for (const [name, job] of todo) {
          dirty.current.delete(name)
          if (!job || revoked.current) continue
          try {
            await job()
          } catch {
            failed.add(name)
          }
        }
      }
      for (const name of failed) dirty.current.add(name)
    } finally {
      writing.current = false
    }
    if (!alive.current) return
    const bad = dirty.current.size > 0
    setSaveFailed(bad)
    window.clearTimeout(saveTimer.current)
    if (bad) saveTimer.current = window.setTimeout(() => void writeOut(), optsRef.current.saveRetryMs ?? 3000)
  }, [])

  const touch = useCallback(
    (name: ActualArea) => {
      dirty.current.add(name)
      void writeOut()
    },
    [writeOut],
  )

  const changed = useCallback(() => {
    setQueued(queue.current.length)
    touch('queue')
  }, [touch])

  const recordRejected = useCallback(
    (req: ActualActionRequest, reason: string) => {
      const at = (optsRef.current.now ? optsRef.current.now() : new Date()).toISOString().replace(/\.\d{3}Z$/, 'Z')
      rejectedRef.current = [...rejectedRef.current.filter((x) => x.req.item_id !== req.item_id), { req, reason, at }]
      setRejectedCount(rejectedRef.current.length)
      put(req.item_id, req.idem, { state: 'rejected', req, reason })
      touch('rejected')
    },
    [put, touch],
  )

  const clearRejectedFor = useCallback(
    (itemId: string) => {
      const next = rejectedRef.current.filter((x) => x.req.item_id !== itemId)
      if (next.length === rejectedRef.current.length) return
      rejectedRef.current = next
      setRejectedCount(next.length)
      touch('rejected')
    },
    [touch],
  )

  const handleRevoked = useCallback((e: unknown): boolean => {
    if (!(e instanceof GatewayError) || e.httpStatus !== 401 || e.code !== 'revoked' || !e.fromGateway) return false
    if (!revoked.current) {
      revoked.current = true
      queue.current = []
      sentRef.current = []
      rejectedRef.current = []
      dirty.current.clear()
      window.clearTimeout(timer.current)
      window.clearTimeout(saveTimer.current)
      setRecords({})
      setSaveFailed(false)
      setQueued(0)
      setRejectedCount(0)
      optsRef.current.onRevoked?.()
    }
    return true
  }, [])

  const flushRef = useRef<() => Promise<void>>(async () => undefined)

  const run = useCallback(async () => {
    waiting.current = false
    window.clearTimeout(timer.current)
    let again = false
    const strike = (key: string): boolean => {
      const n = (tries.current.get(key) ?? 0) + 1
      tries.current.set(key, n)
      return n >= STUCK_AFTER
    }
    while (onlineRef.current && !revoked.current && !held.current && alive.current && queue.current.length > 0) {
      const item = queue.current[0]
      const key = item.req.idem
      if (!gatewayRef.current.actActual) {
        recordRejected(item.req, '这一版手机还不能把持仓行为记进账本')
        queue.current.shift()
        changed()
        continue
      }
      try {
        put(item.req.item_id, item.req.idem, { state: 'sending', req: item.req })
        const res = await gatewayRef.current.actActual(item.req)
        if (!alive.current || revoked.current) break
        if (res.status !== 'ok' || res.data === null) throw new GatewayError(200, res.reason ?? '电脑的答复里没有记录结果')
        put(item.req.item_id, item.req.idem, { state: 'sent', req: item.req, receipt: res.data })
        sentRef.current = [...sentRef.current.filter((s) => s.req.idem !== item.req.idem), { req: item.req, receipt: res.data }]
        clearRejectedFor(item.req.item_id)
        touch('sent')
        attempts.current = 0
        tries.current.delete(key)
      } catch (e) {
        if (handleRevoked(e)) break
        if (!alive.current) break
        if (e instanceof GatewayError) optsRef.current.onRejected?.(e)
        if (isCalendarHold(e)) {
          if (strike(key)) {
            recordRejected(item.req, `服务器连续 ${STUCK_AFTER} 次无法确定截止时间，没有写入。已移出待发队列，稍后可重提`)
            tries.current.delete(key)
          } else {
            held.current = true
            for (const q of queue.current) put(q.req.item_id, q.req.idem, { state: 'queued', req: q.req, retry: CALENDAR_REASON })
            break
          }
        } else if ((isUnreadable(e) || isCodeless4xx(e) || isAuth401(e)) && strike(key)) {
          const why = isUnreadable(e)
            ? `电脑连续 ${STUCK_AFTER} 次的答复都读不懂，已移出待发队列，请确认后重试`
            : isAuth401(e)
              ? `电脑连续 ${STUCK_AFTER} 次没有认出这台设备的请求（${(e as GatewayError).code}），已移出待发队列`
              : `电脑连续 ${STUCK_AFTER} 次回了没有错误代号的答复（${(e as GatewayError).httpStatus}），已移出待发队列`
          recordRejected(item.req, why)
          tries.current.delete(key)
        } else if (isRetryable(e)) {
          const why = retryText(e)
          for (const q of queue.current) put(q.req.item_id, q.req.idem, { state: 'queued', req: q.req, retry: why })
          again = true
          break
        } else {
          const why = e instanceof GatewayError ? e.message : '没有记录'
          recordRejected(item.req, why)
          tries.current.delete(key)
        }
      }
      if (revoked.current || !alive.current) break
      queue.current.shift()
      changed()
    }
    if (again && !revoked.current && alive.current) {
      waiting.current = true
      const d = delays[Math.min(attempts.current, delays.length - 1)]
      attempts.current += 1
      timer.current = window.setTimeout(() => void flushRef.current(), d)
    }
  }, [changed, clearRejectedFor, delays, handleRevoked, put, recordRejected, touch])

  const running = useRef(false)
  const rerun = useRef(false)
  const current = useRef<Promise<void>>(Promise.resolve())
  const flush = useCallback((): Promise<void> => {
    if (running.current) {
      rerun.current = true
      return current.current
    }
    running.current = true
    current.current = (async () => {
      try {
        do {
          rerun.current = false
          await run()
        } while (rerun.current && !waiting.current && !held.current && alive.current)
      } catch {
        // 意料之外的错：这一轮到此为止，下次有人叫再发
      } finally {
        running.current = false
      }
    })()
    return current.current
  }, [run])
  flushRef.current = flush

  const commit = useCallback(
    async (card: CardRef, did: ActualActionRequest['did'], note: string | null) => {
      const req: ActualActionRequest = {
        idem: newIdem(),
        item_id: card.item_id,
        view_ref: card.view_ref,
        did,
        act_type: ACT_TYPE,
        derived: DERIVED,
        ...(note ? { note } : {}),
        client: APP_VERSION,
      }
      if (revoked.current) {
        put(card.item_id, req.idem, { state: 'rejected', req, reason: '这台设备已被吊销，没有记录' })
        return
      }
      clearRejectedFor(card.item_id)
      queue.current.push({ req })
      put(req.item_id, req.idem, held.current ? { state: 'queued', req, retry: CALENDAR_REASON } : { state: 'queued', req })
      changed()
      await flush()
    },
    [changed, clearRejectedFor, flush, put],
  )

  useEffect(() => {
    const o = optsRef.current
    if (!o.persist && !o.sentStore && !o.rejectedStore) return
    let on = true
    const safe = async <T,>(s: ListStore<T> | undefined, ok: (x: unknown) => x is T): Promise<T[]> => {
      if (!s) return []
      try {
        const x: unknown = await s.load()
        return Array.isArray(x) ? x.filter(ok) : []
      } catch {
        return []
      }
    }
    void Promise.all([safe(o.persist, isActualQueueItem), safe(o.sentStore, isActualSent), safe(o.rejectedStore, isActualRejected)]).then(([items, sentItems, rejectedItems]) => {
      if (!on) return
      queue.current = [...items, ...queue.current]
      for (const it of items) put(it.req.item_id, it.req.idem, { state: 'queued', req: it.req })
      rejectedRef.current = [...rejectedItems, ...rejectedRef.current]
      for (const rj of rejectedItems) put(rj.req.item_id, rj.req.idem, { state: 'rejected', req: rj.req, reason: rj.reason })
      setRejectedCount(rejectedRef.current.length)
      const nowMs = (optsRef.current.now ? optsRef.current.now() : new Date()).getTime()
      const known = optsRef.current.knownSeqs
      const keep = sentItems.filter((s) => !(known && known.has(receiptKey(s.receipt.seq, s.receipt.hash))) && nowMs - new Date(s.receipt.recorded_at).getTime() < SENT_KEEP_MS)
      sentRef.current = [...keep, ...sentRef.current]
      for (const s of keep) put(s.req.item_id, s.req.idem, { state: 'sent', req: s.req, receipt: s.receipt })
      if (keep.length !== sentItems.length) touch('sent')
      setQueued(queue.current.length)
      setLoaded(true)
    })
    return () => {
      on = false
    }
  }, [put, touch])

  const known = opts.knownSeqs
  useEffect(() => {
    if (!known || !loaded) return
    const keep = sentRef.current.filter((s) => !known.has(receiptKey(s.receipt.seq, s.receipt.hash)))
    if (keep.length === sentRef.current.length) return
    sentRef.current = keep
    touch('sent')
  }, [known, loaded, touch])

  useEffect(() => {
    if (online && loaded) void flush()
  }, [online, loaded, flush])

  const syncKey = opts.syncKey
  const lastSyncKey = useRef(syncKey)
  useEffect(() => {
    if (lastSyncKey.current === syncKey) return
    lastSyncKey.current = syncKey
    if (!held.current) return
    held.current = false
    void flush()
  }, [syncKey, flush])

  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
      window.clearTimeout(timer.current)
      window.clearTimeout(saveTimer.current)
    }
  }, [])

  return { records, commit, flush, queued, rejectedCount, saveFailed }
}
