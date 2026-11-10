import { useCallback, useEffect, useRef, useState } from 'react'
import type { ActionReceipt, ActionRequest, ViewRef } from '../contract/types'
import type { Draft } from '../components/RecordSheet'
import { APP_VERSION } from '../copy/words'
import { GatewayError, newIdem, type Gateway } from './gateway'

// 一张卡上的记录。账本只追加：再记一条时两条都保留。
export type RecordEntry =
  | { state: 'sending'; req: ActionRequest }
  | { state: 'sent'; req: ActionRequest; receipt: ActionReceipt }
  /** 离线时先放着。尚未写入账本。 */
  | { state: 'queued'; req: ActionRequest }
  | { state: 'rejected'; req: ActionRequest; reason: string }

export type Records = Record<string, RecordEntry[]>

/** 记录只需要卡片的编号和版本 */
export interface CardRef {
  item_id: string
  view_ref: ViewRef
}

type QueueItem = { kind: 'seen'; card: CardRef } | { kind: 'act'; req: ActionRequest }

function seenKey(card: CardRef): string {
  return `${card.view_ref.ref_kind}|${card.view_ref.ref}|${card.item_id}`
}

/**
 * 记录和"显示"回执。
 *
 * 顺序规则（增补 W13.3 第 4 条）：对同一张卡，"显示"回执先发，收到确认之后才发动作。
 * 提交动作时如果这张卡当前这一版还没有发过回执，就先补发一条再发动作，
 * 所以"仍要记为 late"这类从陈旧页发起的记录，也一定先有对当前所见版本的回执。
 * 回执没发成不挡记录，服务器会如实记"没有看到回执"。
 *
 * 离线时两者都进待发队列，回执排在动作前面；恢复联网后按入队顺序自动补发。
 * 队列只在内存里，不写入手机存储：应用被关掉，待发的记录就没了。界面上要写明这一点。
 *
 * 网关回 401 且代号是 revoked（这台设备被吊销）时：清空待发队列，不再发任何东西，
 * 并通知上层清空本地缓存和密钥。
 */
export function useRecorder(gateway: Gateway, online: boolean, onRevoked?: () => void) {
  const [records, setRecords] = useState<Records>({})
  const [queued, setQueued] = useState(0)
  const seenDone = useRef(new Map<string, Promise<void>>())
  const queue = useRef<QueueItem[]>([])
  const flushing = useRef(false)
  const onlineRef = useRef(online)
  onlineRef.current = online
  const revoked = useRef(false)
  const onRevokedRef = useRef(onRevoked)
  onRevokedRef.current = onRevoked

  const handleRevoked = useCallback((e: unknown): boolean => {
    if (!(e instanceof GatewayError) || e.httpStatus !== 401 || e.code !== 'revoked') return false
    if (!revoked.current) {
      revoked.current = true
      queue.current = []
      setQueued(0)
      seenDone.current.clear()
      onRevokedRef.current?.()
    }
    return true
  }, [])

  const put = useCallback((itemId: string, idem: string, next: RecordEntry) => {
    setRecords((r) => {
      const list = r[itemId] ?? []
      const i = list.findIndex((e) => e.req.idem === idem)
      const copy = i >= 0 ? list.map((e, j) => (j === i ? next : e)) : [...list, next]
      return { ...r, [itemId]: copy }
    })
  }, [])

  const sendSeen = useCallback(
    (card: CardRef): Promise<void> => {
      const key = seenKey(card)
      const p = gateway
        .seen({ ref_kind: card.view_ref.ref_kind, ref: card.view_ref.ref, item_id: card.item_id, client: APP_VERSION })
        .then(
          () => undefined,
          (e) => {
            // 回执没发成：下次再试。
            seenDone.current.delete(key)
            handleRevoked(e)
          },
        )
      seenDone.current.set(key, p)
      return p
    },
    [gateway, handleRevoked],
  )

  const sendAct = useCallback(
    async (req: ActionRequest) => {
      put(req.item_id, req.idem, { state: 'sending', req })
      try {
        const res = await gateway.act(req)
        if (res.status !== 'ok' || res.data === null) {
          put(req.item_id, req.idem, { state: 'rejected', req, reason: res.reason ?? '没有记录成功' })
          return
        }
        put(req.item_id, req.idem, { state: 'sent', req, receipt: res.data })
      } catch (e) {
        handleRevoked(e)
        const reason = e instanceof GatewayError ? e.message : '没有发出去，没有记录'
        put(req.item_id, req.idem, { state: 'rejected', req, reason })
      }
    },
    [gateway, put, handleRevoked],
  )

  /** 回执：这张卡的这一版只发一次。离线时入队。 */
  const ensureSeen = useCallback(
    (card: CardRef): Promise<void> => {
      const key = seenKey(card)
      const had = seenDone.current.get(key)
      if (had) return had
      if (!onlineRef.current) {
        const p = Promise.resolve()
        seenDone.current.set(key, p)
        queue.current.push({ kind: 'seen', card })
        setQueued(queue.current.length)
        return p
      }
      return sendSeen(card)
    },
    [sendSeen],
  )

  /** 卡片有一半以上在屏幕内并停留满 1 秒后调用。 */
  const markSeen = useCallback(
    (card: CardRef) => {
      void ensureSeen(card)
    },
    [ensureSeen],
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
      // 先有回执（已发过就等它的确认，没发过就现在发），再有动作。
      await ensureSeen(card)
      if (revoked.current) {
        put(card.item_id, req.idem, { state: 'rejected', req, reason: '这台设备已被吊销，没有记录' })
        return
      }
      if (!onlineRef.current) {
        queue.current.push({ kind: 'act', req })
        setQueued(queue.current.length)
        put(card.item_id, req.idem, { state: 'queued', req })
        return
      }
      await sendAct(req)
    },
    [ensureSeen, put, sendAct],
  )

  /** 按入队顺序补发。一条发完再发下一条，所以回执一定先于它后面的动作得到确认。 */
  const flush = useCallback(async () => {
    if (flushing.current) return
    flushing.current = true
    try {
      while (onlineRef.current && !revoked.current && queue.current.length > 0) {
        const item = queue.current[0]
        if (item.kind === 'seen') await sendSeen(item.card)
        else await sendAct(item.req)
        if (revoked.current) break
        queue.current.shift()
        setQueued(queue.current.length)
      }
    } finally {
      flushing.current = false
    }
  }, [sendAct, sendSeen])

  useEffect(() => {
    if (online) void flush()
  }, [online, flush])

  return { records, markSeen, commit, flush, queued, pendingQueue: queue }
}
