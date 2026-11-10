import { useEffect, useRef, useState } from 'react'
import type { Card, Did, Section } from '../contract/types'
import type { RecordEntry } from '../data/recorder'
import { beijingHm, hm, parseTs } from '../util/time'
import { FALSIFY_OPTIONS } from './RecordSheet'
import { StatusPill } from './status'

export const SECTION_NAME: Record<Section, string> = {
  paper_orders: '纸面调仓',
  brain: '大脑标记',
  premarket: '公开候选',
  personal_diagnosis: '我的持仓',
  falsify_hit: '证伪条件',
}

// "显示"回执的门槛：卡片一半以上在屏幕内并停留满 1 秒。门槛值随应用版本记录。
export const SEEN_RATIO = 0.5
export const SEEN_DWELL_MS = 1000

function useSeen(onSeen: (() => void) | undefined) {
  const ref = useRef<HTMLDivElement | null>(null)
  const cb = useRef(onSeen)
  cb.current = onSeen
  useEffect(() => {
    const el = ref.current
    if (!el || typeof IntersectionObserver === 'undefined') return
    let timer: number | undefined
    const io = new IntersectionObserver(
      (entries) => {
        for (const e of entries) {
          if (e.isIntersecting && e.intersectionRatio >= SEEN_RATIO) {
            if (timer === undefined) {
              timer = window.setTimeout(() => {
                cb.current?.()
              }, SEEN_DWELL_MS)
            }
          } else if (timer !== undefined) {
            window.clearTimeout(timer)
            timer = undefined
          }
        }
      },
      { threshold: [0, SEEN_RATIO, 1] },
    )
    io.observe(el)
    return () => {
      io.disconnect()
      if (timer !== undefined) window.clearTimeout(timer)
    }
  }, [])
  return ref
}

function ReceiptBlock({ entry }: { entry: RecordEntry }) {
  const did =
    entry.req.did === '部分照做' && entry.req.fraction !== undefined
      ? `部分照做（${entry.req.fraction * 100}%）`
      : entry.req.did
  const extras = [
    entry.req.falsify_code ? FALSIFY_OPTIONS.find((o) => o.code === entry.req.falsify_code)?.text : null,
    entry.req.confidence ? `信心${entry.req.confidence}` : null,
  ].filter(Boolean)
  const mine = [did, ...extras].join(' · ')

  if (entry.state === 'sending') {
    return (
      <div data-testid="receipt" data-state="sending" className="mt-2 rounded-[10px] bg-grey-soft px-3 py-[9px] text-[12.5px] text-sub">
        正在提交：{mine}
      </div>
    )
  }
  if (entry.state === 'queued') {
    return (
      <div data-testid="receipt" data-state="queued" className="mt-2 rounded-[10px] bg-amber-soft px-3 py-[9px] text-[12.5px] text-amber">
        待发：{mine}
        <br />
        尚未写入账本。联网后才提交，写入时刻以电脑收到为准，可能成为 late。
      </div>
    )
  }
  if (entry.state === 'rejected') {
    return (
      <div data-testid="receipt" data-state="rejected" className="mt-2 rounded-[10px] bg-bad-soft px-3 py-[9px] text-[12.5px] text-bad">
        没有记录：{entry.reason}
      </div>
    )
  }
  const r = entry.receipt
  const at = parseTs(r.recorded_at)
  const timing = r.timing === 'late' ? '已记为 late，不进主指标' : r.timing
  return (
    <div data-testid="receipt" data-state="sent" className="num mt-2 rounded-[10px] bg-ok-soft px-3 py-[9px] text-[12.5px] text-ok">
      已记录 · 第 {r.seq} 条 · {r.hash}
      <br />
      {at ? `北京 ${beijingHm(at)}` : r.recorded_at} · {timing} · {r.seen ? '已有显示回执' : '没有看到显示回执'}
      <br />
      你的记录：{mine}
    </div>
  )
}

export function TodayCard({
  card,
  now,
  stale,
  offline,
  entries,
  localZone,
  onPick,
  onSeen,
}: {
  card: Card
  now: Date
  /** 整页陈旧：卡片置灰，不可记录 */
  stale: boolean
  offline: boolean
  entries: RecordEntry[]
  localZone?: string
  onPick: (card: Card, did: Did) => void
  onSeen?: (card: Card) => void
}) {
  const ref = useSeen(onSeen ? () => onSeen(card) : undefined)
  const [again, setAgain] = useState(false)
  const [lateOverride, setLateOverride] = useState(false)

  const visibleAt = parseTs(card.result_visible_at)
  const afterVisible = visibleAt !== null && now.getTime() >= visibleAt.getTime()
  const frozenAt = parseTs(card.frozen_at)

  const blockedReason = !card.recordable.can
    ? (card.recordable.reason ?? '现在不能记录')
    : stale
      ? '这是旧日期的内容，不能当作今天的来记录'
      : null
  const disabled = blockedReason !== null && !lateOverride
  const hasEntries = entries.length > 0
  const showButtons = !hasEntries || again

  const right =
    card.section === 'personal_diagnosis'
      ? `版本 ${card.view_ref.ref.slice(0, 4)}…`
      : `${card.freeze_state}${frozenAt ? ` ${hm(frozenAt, localZone)}` : ''}`

  const pick = (did: Did) => {
    setAgain(false)
    onPick(card, did)
  }

  return (
    <div
      ref={ref}
      data-testid="today-card"
      data-item={card.item_id}
      className={'mx-3 my-1.5 rounded-xl border border-line bg-paper px-3 py-2.5 ' + (stale ? 'opacity-70' : '')}
    >
      <div className="flex justify-between gap-2 text-xs text-sub">
        <span>{SECTION_NAME[card.section]}</span>
        <span>{right}</span>
      </div>
      <div className="mb-0.5 mt-[3px] font-semibold">
        {card.ticker ? `${card.ticker} ${card.name ?? ''} · ${card.action}` : card.action}
      </div>
      <p className="my-0.5 text-[13px] text-sub">{card.rationale}</p>
      <p className="my-0.5 text-[13px]">
        {card.labels.map((l) => (
          <StatusPill key={l} text={l} />
        ))}
        {card.drift ? <StatusPill text="冻结后源文件变过" tone="amber" /> : null}
        {card.evidence_count !== null ? <span className="mr-2.5 text-[12.5px] text-accent">证据 {card.evidence_count} ›</span> : null}
        {card.counter_count !== null ? <span className="mr-2.5 text-[12.5px] text-accent">反方 {card.counter_count} ›</span> : null}
      </p>

      {entries.map((e) => (
        <ReceiptBlock key={e.req.idem} entry={e} />
      ))}

      {blockedReason ? <p className="my-1 text-[13px] text-sub">{blockedReason}</p> : null}
      {!blockedReason && afterVisible ? (
        <p className="my-1 text-[13px] text-amber">现在记录会标为结果可见后。</p>
      ) : null}
      {!blockedReason && offline ? (
        <p className="my-1 text-[13px] text-sub">可以先点。联网后才提交，时刻以电脑收到为准，可能成为 late。</p>
      ) : null}

      {showButtons ? (
        <>
          <div className="mt-2 text-xs text-sub">你实际做了什么</div>
          <div className="mt-1 flex gap-1.5">
            {(['照做', '不照做', '部分照做'] as Did[]).map((d) => (
              <button
                key={d}
                type="button"
                disabled={disabled}
                onClick={() => pick(d)}
                className="flex-1 rounded-lg border border-line bg-soft py-2 text-center text-[13px] disabled:opacity-45"
              >
                {d}
              </button>
            ))}
          </div>
        </>
      ) : (
        <button type="button" onClick={() => setAgain(true)} className="mt-2 text-[12.5px] text-accent">
          改主意了？再记一条 ›
        </button>
      )}
      {hasEntries ? <p className="mt-1 text-xs text-sub">账本只追加。再记一条时两条都保留。</p> : null}
      {blockedReason && !lateOverride && !card.recordable.can ? (
        <button type="button" onClick={() => setLateOverride(true)} className="mt-1 text-[12.5px] text-accent">
          仍要记为 late ›
        </button>
      ) : null}
    </div>
  )
}
