import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { ActionReceipt, ActionRequest, ViewRef } from '../contract/types'
import type { Draft } from '../components/RecordSheet'
import { APP_VERSION } from '../copy/words'
import { GatewayError, newIdem, type Gateway } from './gateway'

// 记录和"显示"回执的发件箱。
//
// 规矩（后端 Judge B2 的 BL-2、增补 W13.3 第 4 条）：
// 1. 一条记录一旦由用户确认，就带着它的幂等编号进发件箱，并且落地。之后不管发了几次，都用同一个编号。
// 2. 发送失败不丢记录、不换编号：留在发件箱里，稍后原样重发，直到拿到确认，或者收到明确的拒绝。
//    可重试的失败：连不上、超时、5xx、429、401 clock（手机时间不对）。
//    明确的拒绝：其余 4xx（格式不对、版本对不上、退路模式下同一编号内容不同的 409 等）。这时这条记录标为"没有记录"并写明原因。
// 3. 重放语义以网关为准：同一个编号、同样的内容，网关返回第一次的结果并标 replay；客户端照常当作已确认。
//    同一个编号、内容不同：退路模式回 409（按明确的拒绝处理）；用户链模式返回第一次的结果并标 replay
//    （按已确认处理，回执上写明"账本里以第一次收到的内容为准"）。客户端自己从不拿旧编号发新内容。
// 4. 对同一张卡，"显示"回执排在动作前面，收到确认之后才发动作（主控裁决）。
//    回执没有得到确认，动作就留在发件箱里等：先补发回执，确认之后再发动作。
//    回执被网关明确拒绝（例如版本对不上）时，它后面那张卡的动作不发，标为"没有记录"并写明原因。
//    所以从这里发出去的动作，不会是"没有看到显示回执"的。
//    例外：503 且代号是 calendar（服务器定不了截止时刻，mobile_gateway.md 4.2）。这不是等几秒就会好的事，
//    不按上面的间隔反复重发：记录留在发件箱里，写明"服务器暂时无法确定截止时间"，等下一次同步成功之后再用原编号发。
// 5. 网关回 401 revoked：发件箱清空，不再发任何东西，并通知上层清空本地缓存和密钥。
//
// 发件箱按顺序发：队头没有结果，后面的不发。

// 一张卡上的记录。账本只追加：再记一条时两条都保留。
export type RecordEntry =
  | { state: 'sending'; req: ActionRequest }
  | { state: 'sent'; req: ActionRequest; receipt: ActionReceipt }
  /** 在发件箱里等着发。尚未写入账本。retry 不为空表示已经试过、没发成，写的是原因 */
  | { state: 'queued'; req: ActionRequest; retry?: string }
  | { state: 'rejected'; req: ActionRequest; reason: string }

export type Records = Record<string, RecordEntry[]>

/** 记录只需要卡片的编号和版本 */
export interface CardRef {
  item_id: string
  view_ref: ViewRef
}

export type QueueItem = { kind: 'seen'; card: CardRef } | { kind: 'act'; req: ActionRequest }

/** 发件箱的落地。真机上是加密存储；不给就只在内存里 */
export interface QueuePersist {
  load(): Promise<QueueItem[]>
  save(items: QueueItem[]): Promise<void>
}

export interface RecorderOptions {
  /** 网关回 401 且代号是 revoked 时调用：上层要清空本地缓存和密钥 */
  onRevoked?: () => void
  /** 网关拒绝了一次请求（吊销除外）。上层用它显示"手机时间与电脑相差过大"之类的提示 */
  onRejected?: (e: GatewayError) => void
  persist?: QueuePersist
  /** 发送失败后隔多久再试，毫秒。依次取用，最后一个一直用下去 */
  retryDelaysMs?: number[]
  /** 每次同步成功后变一次的值（上次同步成功的时刻）。因为 calendar 停下来的发件箱，等它变了才再发 */
  syncKey?: string | null
}

export const CLOCK_REASON = '手机时间与电脑相差过大，电脑拒绝了这次请求，没有记录。把手机时间调准后会自动重发'
export const CALENDAR_REASON = '服务器暂时无法确定截止时间，没有写入。这条记录留在待发队列里，下次同步之后用同一个编号再发'
export const DEFAULT_RETRY_MS = [5000, 15000, 60000]

/** 503 且代号是 calendar：服务器定不了截止时刻。留在队列里，但不按间隔反复重发，等下一次同步 */
export function isCalendarHold(e: unknown): boolean {
  return e instanceof GatewayError && e.httpStatus === 503 && e.code === 'calendar'
}

/** 这个失败值不值得原样重发 */
export function isRetryable(e: unknown): boolean {
  if (!(e instanceof GatewayError)) return true // 连不上、超时、证书问题：没有拿到网关的任何答复
  if (e.httpStatus === 401) return e.code === 'clock'
  if (e.httpStatus === 429 || e.httpStatus >= 500 || e.httpStatus === 0) return true
  // 2xx 但响应读不懂：不知道写没写进去，用同一个编号重发，由网关按重放处理
  if (e.httpStatus >= 200 && e.httpStatus < 300) return true
  return false
}

function retryText(e: unknown): string {
  if (e instanceof GatewayError && e.code === 'clock') return CLOCK_REASON
  if (e instanceof GatewayError && e.httpStatus === 429) return '请求太频繁，电脑没有收。稍后自动重发'
  if (e instanceof GatewayError && e.httpStatus >= 500) return '家里的电脑出了错，不确定写没写进去。稍后用同一个编号自动重发'
  return '没有发出去。稍后用同一个编号自动重发'
}

function seenKey(card: CardRef): string {
  return `${card.view_ref.ref_kind}|${card.view_ref.ref}|${card.item_id}`
}

export function useRecorder(gateway: Gateway, online: boolean, opts: RecorderOptions = {}) {
  const [records, setRecords] = useState<Records>({})
  const [queued, setQueued] = useState(0)
  const [loaded, setLoaded] = useState(opts.persist === undefined)
  const queue = useRef<QueueItem[]>([])
  /** 这一版的这张卡，回执已经确认过，或者已经在发件箱里 */
  const seenKnown = useRef(new Set<string>())
  const flushing = useRef(false)
  const revoked = useRef(false)
  const attempts = useRef(0)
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

  /** 发件箱每次变动之后调用：更新计数并落地 */
  const changed = useCallback(() => {
    setQueued(queue.current.length)
    void optsRef.current.persist?.save([...queue.current]).catch(() => undefined)
  }, [])

  const handleRevoked = useCallback(
    (e: unknown): boolean => {
      if (!(e instanceof GatewayError) || e.httpStatus !== 401 || e.code !== 'revoked') return false
      if (!revoked.current) {
        revoked.current = true
        queue.current = []
        seenKnown.current.clear()
        // 界面上的待发、已记录字样也一起清掉：设备已经不是这台了
        setRecords({})
        changed()
        optsRef.current.onRevoked?.()
      }
      return true
    },
    [changed],
  )

  const flushRef = useRef<() => Promise<void>>(async () => undefined)

  /** 按顺序发。队头成功或被明确拒绝才轮到下一条；可重试的失败就停下，稍后从同一条接着发。 */
  const run = useCallback(async () => {
    flushing.current = true
    waiting.current = false
    window.clearTimeout(timer.current)
    let again = false
    try {
      while (onlineRef.current && !revoked.current && !held.current && queue.current.length > 0) {
        const item = queue.current[0]
        try {
          if (item.kind === 'seen') {
            const c = item.card
            await gatewayRef.current.seen({ ref_kind: c.view_ref.ref_kind, ref: c.view_ref.ref, item_id: c.item_id, client: APP_VERSION })
          } else {
            put(item.req.item_id, item.req.idem, { state: 'sending', req: item.req })
            const res = await gatewayRef.current.act(item.req)
            if (res.status !== 'ok' || res.data === null) throw new GatewayError(422, res.reason ?? '没有记录成功')
            put(item.req.item_id, item.req.idem, { state: 'sent', req: item.req, receipt: res.data })
          }
          attempts.current = 0
        } catch (e) {
          if (handleRevoked(e)) break
          if (e instanceof GatewayError) optsRef.current.onRejected?.(e)
          if (isCalendarHold(e)) {
            // 留在队头，编号不变；不排定时重发，等下一次同步成功再发。
            held.current = true
            for (const q of queue.current) if (q.kind === 'act') put(q.req.item_id, q.req.idem, { state: 'queued', req: q.req, retry: CALENDAR_REASON })
            break
          }
          if (isRetryable(e)) {
            // 不丢、不换编号：这一条留在队头，稍后原样重发。
            // 队头卡住了，后面的也都在等：给每条待发的动作写上原因。
            const why = retryText(e)
            for (const q of queue.current) if (q.kind === 'act') put(q.req.item_id, q.req.idem, { state: 'queued', req: q.req, retry: why })
            again = true
            break
          }
          // 明确的拒绝。动作被拒就如实标出来。
          // 回执被拒：这张卡这一版的动作不能在没有回执的情况下发出去，一并标为没有记录，从发件箱里拿掉。
          const why = e instanceof GatewayError ? e.message : '没有记录'
          if (item.kind === 'seen') {
            const key = seenKey(item.card)
            seenKnown.current.delete(key)
            queue.current = queue.current.filter((q, i) => {
              if (i === 0 || q.kind !== 'act' || seenKey({ item_id: q.req.item_id, view_ref: q.req.view_ref }) !== key) return true
              put(q.req.item_id, q.req.idem, { state: 'rejected', req: q.req, reason: `显示回执被电脑拒绝（${why}），这条记录没有发出` })
              return false
            })
          } else {
            put(item.req.item_id, item.req.idem, { state: 'rejected', req: item.req, reason: why })
          }
        }
        if (revoked.current) break
        queue.current.shift()
        changed()
      }
    } finally {
      flushing.current = false
    }
    if (again && !revoked.current) {
      waiting.current = true
      const d = delays[Math.min(attempts.current, delays.length - 1)]
      attempts.current += 1
      timer.current = window.setTimeout(() => void flushRef.current(), d)
    }
  }, [changed, delays, handleRevoked, put])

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
      // 先有回执，再有动作：回执没发过就排在这条动作前面。两样一起进发件箱并落地，然后才开始发。
      enqueueSeen(card)
      queue.current.push({ kind: 'act', req })
      put(card.item_id, req.idem, held.current ? { state: 'queued', req, retry: CALENDAR_REASON } : { state: 'queued', req })
      changed()
      await flush()
    },
    [changed, enqueueSeen, flush, put],
  )

  // 应用重开后把落地的发件箱读回来：待发的动作重新显示成"待发"，编号不变。
  useEffect(() => {
    const p = optsRef.current.persist
    if (!p) return
    let alive = true
    p.load().then(
      (items) => {
        if (!alive) return
        queue.current = [...items, ...queue.current]
        for (const it of items) {
          if (it.kind === 'seen') seenKnown.current.add(seenKey(it.card))
          else put(it.req.item_id, it.req.idem, { state: 'queued', req: it.req })
        }
        setQueued(queue.current.length)
        setLoaded(true)
      },
      () => {
        if (alive) setLoaded(true)
      },
    )
    return () => {
      alive = false
    }
  }, [put])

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

  useEffect(() => () => window.clearTimeout(timer.current), [])

  return { records, markSeen, commit, flush, queued, pendingQueue: queue }
}
