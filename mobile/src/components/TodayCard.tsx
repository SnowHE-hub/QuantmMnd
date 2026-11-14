import { useEffect, useRef, useState } from 'react'
import type { Did } from '../contract/types'
import type { RecordEntry } from '../data/recorder'
import { SECTION_NAME, type UiCard } from '../data/today'
import { beijingHm, hm, parseTs } from '../util/time'
import { FALSIFY_OPTIONS } from './RecordSheet'
import { StatusPill } from './status'

// "显示"回执的门槛：卡片一半以上在屏幕内并停留满 1 秒。门槛值是口径的一部分（增补 W13.3），
// 改它要升应用版本号。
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

export function ReceiptBlock({ entry, expectedN }: { entry: RecordEntry; /** 合并卡应有的条数 */ expectedN?: number }) {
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
        <span aria-hidden>▲ </span>
        待发：{mine}
        <br />
        {entry.retry ? (
          <>
            {entry.retry}
            <br />
          </>
        ) : null}
        尚未写入账本。这条记录留在待发队列里，会用同一个编号自动重发，直到电脑确认收到；写入时刻以电脑收到为准，可能成为 late。
      </div>
    )
  }
  if (entry.state === 'rejected') {
    return (
      <div data-testid="receipt" data-state="rejected" className="mt-2 rounded-[10px] border border-line bg-grey-soft px-3 py-[9px] text-[12.5px] text-ink">
        <span aria-hidden>✕ </span>
        没有记录：{entry.reason}
      </div>
    )
  }
  if (entry.state === 'stuck') {
    return (
      <div data-testid="receipt" data-state="stuck" className="mt-2 rounded-[10px] bg-amber-soft px-3 py-[9px] text-[12.5px] text-amber">
        <span aria-hidden>▲ </span>
        需处理：{mine}
        <br />
        {entry.reason}
        <br />
        这条记录不在待发队列里了，不会自动重发。到决策日志页的"没记成的记录"里，可以用同一个编号重发，或者清除。
      </div>
    )
  }
  const r = entry.receipt
  const at = parseTs(r.recorded_at)
  const timing = r.timing === 'late' ? '已记为 late，不进主指标' : r.timing
  // 合并卡由服务器展开成 n 条。序号连续时写成一个范围，不连续就只写第一条和条数。
  const last = r.items.length > 0 ? r.items[r.items.length - 1].seq : r.seq
  // 合并卡只写进了一部分：不能显示成已记录。用同一个编号重发，电脑会从断点补完。
  // 写进去几条：响应里的 batch_n、n、items 里不重复的条目数，三样取最小（不重复的条目数不会多于 items 的条数）。
  const written = Math.min(r.batch_n ?? r.n, r.n, new Set(r.items.map((x) => x.item_id)).size)
  const need = expectedN !== undefined && expectedN > 1 ? expectedN : 1
  const partial = written < need
  // 后端 B4 起动作响应里带着链上第一次写入的 did（mobile_gateway.md 第 12 行）。重放时拿它和这次选的比：
  // 相同是正常重放；不同就是"同一个编号、内容不同"（用户链模式下服务器返回第一次的结果），账本里记的是响应里那个
  const ledgerDid = r.replay && typeof r.did === 'string' ? r.did : null
  const differs = ledgerDid !== null && ledgerDid !== entry.req.did
  if (partial) {
    return (
      <div data-testid="receipt" data-state="partial" className="num mt-2 rounded-[10px] bg-amber-soft px-3 py-[9px] text-[12.5px] text-amber">
        <span aria-hidden>▲ </span>
        部分写入：已记 {written}/{need} 条
        <br />
        你选的是：{mine}。这张卡还不算记完。
      </div>
    )
  }
  const seqText = r.n > 1 ? (last - r.seq === r.n - 1 ? `第 ${r.seq} 到 ${last} 条（共 ${r.n} 条）` : `第 ${r.seq} 条起，共 ${r.n} 条`) : `第 ${r.seq} 条`
  return (
    <div data-testid="receipt" data-state="sent" className="num mt-2 rounded-[10px] bg-accent-soft px-3 py-[9px] text-[12.5px] text-ink">
      <span aria-hidden>{differs ? '▲ ' : '✓ '}</span>
      {differs ? '账本里已有一条（这次选的没有写入）' : '已记录'} · {seqText} · {r.hash}
      <br />
      {at ? `北京 ${beijingHm(at)}` : r.recorded_at} · {timing} · {r.seen ? '已有显示回执' : '没有看到显示回执'}
      <br />
      {differs ? `你这次选的：${mine}` : `你的记录：${mine}`}
      <br />
      回执记在：{r.receipt_where}
      {r.replay ? '（这是重放，没有新增；账本里以第一次收到的内容为准）' : ''}
      {ledgerDid !== null && !differs ? (
        <>
          <br />
          <span data-testid="replay-did">账本里记的是"{ledgerDid}"，与这次相同。</span>
        </>
      ) : null}
      {differs ? (
        <>
          <br />
          <span data-testid="replay-differs">
            <span aria-hidden>▲ </span>
            账本里第一次记的是"{ledgerDid}"，和这次选的不一样。账本以第一次为准，这次选的没有写入。要改成这次选的，请重新记一次（会用新的编号）。
          </span>
        </>
      ) : null}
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
  card: UiCard
  now: Date
  /** 整页陈旧，或这张卡所在的文件陈旧 */
  stale: boolean
  offline: boolean
  entries: RecordEntry[]
  localZone?: string
  onPick: (card: UiCard, did: Did) => void
  onSeen?: (card: UiCard) => void
}) {
  const ref = useSeen(onSeen ? () => onSeen(card) : undefined)
  const [again, setAgain] = useState(false)
  const [lateOverride, setLateOverride] = useState(false)

  const visibleAt = parseTs(card.result_visible_at)
  const afterVisible = visibleAt !== null && now.getTime() >= visibleAt.getTime()
  const frozenAt = parseTs(card.frozen_at)

  // 三种不能直接记的情况（主控对陈旧页的裁决）：
  //   已过截止（can=false）：可以点"仍要记为 late"，记录前会先对当前这一版发显示回执；
  //   陈旧页上还没过截止的卡（can=true）：置灰，等数据更新后再记，没有别的入口；
  //   不陈旧但服务器说不能记：置灰并写原因，同样可以走"仍要记为 late"。
  const blockedReason = !card.recordable.can
    ? (card.recordable.reason ?? '现在不能记录')
    : stale
      ? '数据未更新，等更新后再记'
      : null
  const canOverride = !card.recordable.can && card.noRecord === null
  const disabled = blockedReason !== null && !(canOverride && lateOverride)
  const hasEntries = entries.length > 0
  // 合并卡只记了一部分：服务器的状态写"部分写入"，或者条数自己就对不上。两种都不显示成照做。
  // 条数对不上的几种：两个数只有一个；已记的比总数少；总数和卡片自己的条数不一样。
  const counts = card.recorded_items !== null || card.total_items !== null
  const countsOff =
    counts &&
    (card.recorded_items === null || card.total_items === null || card.recorded_items < card.total_items || (card.merged && card.total_items !== card.n_items))
  const partialBefore = card.my_status === '部分写入' || countsOff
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
      data-merged={card.merged ? '1' : '0'}
      className={'mx-3 my-1.5 rounded-xl border border-line bg-paper px-3 py-2.5 ' + (stale ? 'opacity-70' : '')}
    >
      <div className="flex justify-between gap-2 text-xs text-sub">
        <span>{SECTION_NAME[card.section]}</span>
        <span>{right}</span>
      </div>
      <div className="mb-0.5 mt-[3px] font-semibold">{card.title}</div>
      {card.rationale ? <p className="my-0.5 text-[13px] text-sub">{card.rationale}</p> : null}
      {card.merged ? (
        <p className="my-0.5 text-[13px] text-sub">合并卡：点一次，对这 {card.n_items} 条各记一条同样的决定。</p>
      ) : null}
      <p className="my-0.5 text-[13px]">
        {card.labels.map((l) => (
          <StatusPill key={l} text={l} />
        ))}
        {card.drift ? <StatusPill text="冻结后来源变过" tone="amber" /> : null}
        {card.evidence_count !== null ? <span className="mr-2.5 text-[12.5px] text-accent">证据 {card.evidence_count} ›</span> : null}
      </p>
      {card.my_status !== '未记录' && !hasEntries ? (
        <p className="my-0.5 text-[13px] text-sub" data-testid="my-status">
          {partialBefore
            ? card.recorded_items !== null && card.total_items !== null
              ? `部分写入：已记 ${card.recorded_items}/${card.total_items} 条，这张卡还不算记完`
              : '之前的记录只写进了一部分（部分写入），这张卡还不算记完'
            : `之前已记录：${card.my_status}`}
        </p>
      ) : null}

      {entries.map((e) => (
        <ReceiptBlock key={e.req.idem} entry={e} expectedN={card.merged ? card.n_items : undefined} />
      ))}

      {card.noRecord ? (
        <p className="my-1 text-[13px] text-sub" data-testid="no-record">
          {card.noRecord}
        </p>
      ) : null}
      {blockedReason && !card.noRecord ? (
        <p className="my-1 text-[13px] text-sub" data-testid="blocked-reason">
          {blockedReason}
        </p>
      ) : null}
      {!blockedReason && afterVisible ? (
        <p className="my-1 text-[13px] text-amber">现在记录会标为结果可见后。</p>
      ) : null}
      {!blockedReason && offline ? (
        <p className="my-1 text-[13px] text-sub">可以先点。联网后自动提交，时刻以电脑收到为准，可能成为 late。</p>
      ) : null}

      {card.noRecord ? null : showButtons ? (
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
      {canOverride && !lateOverride && showButtons ? (
        <button type="button" onClick={() => setLateOverride(true)} className="mt-1 text-[12.5px] text-accent">
          仍要记为 late ›
        </button>
      ) : null}
      {canOverride && lateOverride ? (
        <p className="mt-1 text-xs text-sub">记录前会先对你现在看到的这一版发一条显示回执。</p>
      ) : null}
    </div>
  )
}
