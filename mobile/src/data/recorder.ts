import { useCallback, useRef, useState } from 'react'
import type { ActionReceipt, ActionRequest, Card } from '../contract/types'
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

function seenKey(card: Card): string {
  return `${card.view_ref.ref_kind}|${card.view_ref.ref}|${card.item_id}`
}

/**
 * 记录和"显示"回执。
 * 顺序规则（审查 I11）：同一张卡的"显示"回执先于动作发出，动作要等回执的确认。
 * 离线时两者都进待发队列，回执排在动作前面。本阶段队列只在内存里，不写入手机存储。
 */
export function useRecorder(gateway: Gateway, online: boolean) {
  const [records, setRecords] = useState<Records>({})
  const seenInFlight = useRef(new Map<string, Promise<void>>())
  const queue = useRef<({ kind: 'seen'; card: Card } | { kind: 'act'; req: ActionRequest })[]>([])
  const onlineRef = useRef(online)
  onlineRef.current = online

  const put = useCallback((itemId: string, idem: string, next: RecordEntry) => {
    setRecords((r) => {
      const list = r[itemId] ?? []
      const i = list.findIndex((e) => e.req.idem === idem)
      const copy = i >= 0 ? list.map((e, j) => (j === i ? next : e)) : [...list, next]
      return { ...r, [itemId]: copy }
    })
  }, [])

  /** 卡片有一半以上在屏幕内并停留满 1 秒后调用。同一版本的同一张卡只发一次。 */
  const markSeen = useCallback(
    (card: Card) => {
      const key = seenKey(card)
      if (seenInFlight.current.has(key)) return
      if (!onlineRef.current) {
        seenInFlight.current.set(key, Promise.resolve())
        queue.current.push({ kind: 'seen', card })
        return
      }
      const p = gateway
        .seen({ ref_kind: card.view_ref.ref_kind, ref: card.view_ref.ref, item_id: card.item_id, client: APP_VERSION })
        .then(
          () => undefined,
          () => {
            // 回执没发成：下次显示时再试。动作照样可以记，服务器会标"没有看到回执"。
            seenInFlight.current.delete(key)
          },
        )
      seenInFlight.current.set(key, p)
    },
    [gateway],
  )

  const commit = useCallback(
    async (card: Card, draft: Draft) => {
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
      if (!onlineRef.current) {
        queue.current.push({ kind: 'act', req })
        put(card.item_id, req.idem, { state: 'queued', req })
        return
      }
      put(card.item_id, req.idem, { state: 'sending', req })
      try {
        await seenInFlight.current.get(seenKey(card))
        const res = await gateway.act(req)
        if (res.status !== 'ok' || res.data === null) {
          put(card.item_id, req.idem, { state: 'rejected', req, reason: res.reason ?? '没有记录成功' })
          return
        }
        put(card.item_id, req.idem, { state: 'sent', req, receipt: res.data })
      } catch (e) {
        const reason = e instanceof GatewayError ? e.message : '没有发出去，没有记录'
        put(card.item_id, req.idem, { state: 'rejected', req, reason })
      }
    },
    [gateway, put],
  )

  return { records, markSeen, commit, pendingQueue: queue }
}
