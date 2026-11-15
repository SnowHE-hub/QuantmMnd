import { useEffect, useRef, useState } from 'react'
import type { Did } from '../contract/types'
import type { RecordEntry } from '../data/recorder'
import { SECTION_NAME, type UiCard } from '../data/today'
import { beijingHm, hm, parseTs } from '../util/time'
import { FALSIFY_OPTIONS } from './RecordSheet'
import { StatusPill } from './status'
import { StockName } from './stock'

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
      <div data-testid="receipt" data-state="sending" className="mt-3 rounded-inner bg-grey-soft px-3 py-2.5 text-caption text-sub">
        正在提交：{mine}
      </div>
    )
  }
  if (entry.state === 'queued') {
    return (
      <div data-testid="receipt" data-state="queued" className="mt-3 rounded-inner bg-amber-soft px-3 py-2.5 text-caption text-ink">
        <span aria-hidden className="text-amber">▲ </span>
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
      <div data-testid="receipt" data-state="rejected" className="mt-3 rounded-inner border border-line bg-grey-soft px-3 py-2.5 text-caption text-ink">
        <span aria-hidden>✕ </span>
        没有记录：{entry.reason}
      </div>
    )
  }
  if (entry.state === 'stuck') {
    return (
      <div data-testid="receipt" data-state="stuck" className="mt-3 rounded-inner bg-amber-soft px-3 py-2.5 text-caption text-ink">
        <span aria-hidden className="text-amber">▲ </span>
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
      <div data-testid="receipt" data-state="partial" className="num mt-3 rounded-inner bg-amber-soft px-3 py-2.5 text-caption text-ink">
        <span aria-hidden className="text-amber">▲ </span>
        部分写入：已记 {written}/{need} 条
        <br />
        你选的是：{mine}。这张卡还不算记完。
      </div>
    )
  }
  const seqText = r.n > 1 ? (last - r.seq === r.n - 1 ? `第 ${r.seq} 到 ${last} 条（共 ${r.n} 条）` : `第 ${r.seq} 条起，共 ${r.n} 条`) : `第 ${r.seq} 条`
  return (
    <div data-testid="receipt" data-state="sent" className="num mt-3 rounded-inner bg-accent-soft px-3 py-2.5 text-caption text-ink">
      <span aria-hidden className={differs ? 'text-amber' : 'text-accent'}>{differs ? '▲ ' : '✓ '}</span>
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
            <span aria-hidden className="text-amber">▲ </span>
            账本里第一次记的是"{ledgerDid}"，和这次选的不一样。账本以第一次为准，这次选的没有写入。要改成这次选的，请重新记一次（会用新的编号）。
          </span>
        </>
      ) : null}
    </div>
  )
}

/**
 * 卡片标题。单只票：名称为主、带交易所后缀的代码为辅，动作单独一枚标签；
 * 合并卡：总条数放大，买、卖分成两组。读屏读到的是完整的一句（card.title）。
 */
function CardTitle({ card, onOpenStock }: { card: UiCard; onOpenStock?: (ticker: string, focus: StockFocus) => void }) {
  const s = card.show
  if (s.kind === 'merged') {
    return (
      <div className="mt-1.5" data-testid="card-title">
        <span className="sr-only">{card.title}</span>
        <div aria-hidden className="text-section text-ink">
          合并 <span className="num">{card.n_items}</span> 条
        </div>
        <div aria-hidden className="num mt-2 flex items-stretch gap-2" data-testid="merged-split">
          {/* C10.1 建议 9：买、卖两块用同一种中性底，只靠文字区分，不暗示哪边更重要 */}
          <span className="flex-1 rounded-inner bg-muted px-3 py-2">
            <span className="block text-micro text-sub">买</span>
            <span className="text-[20px] font-bold leading-7 text-ink">{s.buy}</span>
          </span>
          <span className="flex-1 rounded-inner bg-muted px-3 py-2">
            <span className="block text-micro text-sub">卖</span>
            <span className="text-[20px] font-bold leading-7 text-ink">{s.sell}</span>
          </span>
          {s.other > 0 ? (
            <span className="flex-1 rounded-inner bg-muted px-3 py-2">
              <span className="block text-micro text-sub">其他</span>
              <span className="text-[20px] font-bold leading-7 text-ink">{s.other}</span>
            </span>
          ) : null}
        </div>
      </div>
    )
  }
  return (
    <div className="mt-1.5 flex items-start justify-between gap-2" data-testid="card-title">
      <span className="sr-only">{card.title}</span>
      {s.ticker !== null && onOpenStock ? (
        // C11：点名称进入个股详情（没有详情文件也能进，进去之后写明缺失）
        <button type="button" data-testid="card-open" onClick={() => onOpenStock(s.ticker!, 'why')} className="min-h-11 min-w-0 text-left">
          <span aria-hidden>
            <StockName name={s.name} ticker={s.ticker} />
          </span>
          <span className="sr-only"> 进入个股详情</span>
        </button>
      ) : (
        <span aria-hidden className="min-w-0">
          <StockName name={s.name} ticker={s.ticker} />
        </span>
      )}
      <span aria-hidden className="shrink-0 rounded-full bg-accent-soft px-2.5 py-0.5 text-caption font-medium text-accent">
        {s.act}
      </span>
    </div>
  )
}

export type StockFocus = 'why' | 'wrong'

/**
 * C11："证据 N"和"反方 N"两个入口（用户原话"每条建议带证据和反方理由"）。
 * 有个股详情文件：点了进入个股详情，分别落到"为什么在名单上"和"什么能证明这是错的"。
 * 没有：就地展开一段说明，写明哪些"未提供"，不编造。
 * 合并卡：反方是系统层的汇总（后端还没有导出，写未提供），另有"逐只查看"，每一只都能进个股详情。
 */
function ProCon({ card, onOpenStock }: { card: UiCard; onOpenStock?: (ticker: string, focus: StockFocus) => void }) {
  const [panel, setPanel] = useState<'evidence' | 'counter' | 'members' | null>(null)
  const ticker = card.show.kind === 'stock' ? card.show.ticker : null
  const c = card.counter
  const counterText = c.kind === 'known' ? `反方 ${c.n}` : '反方 未提供'
  const go = (focus: StockFocus) => {
    if (ticker !== null && card.detail && onOpenStock) onOpenStock(ticker, focus)
    else setPanel(panel === (focus === 'why' ? 'evidence' : 'counter') ? null : focus === 'why' ? 'evidence' : 'counter')
  }
  const chip = 'inline-flex min-h-11 items-center gap-0.5 rounded-full px-1 text-caption font-medium'
  return (
    <div data-testid="procon" className="mt-1">
      <div className="flex flex-wrap items-center gap-x-3">
        {card.evidence_count !== null ? (
          <button type="button" data-testid="evidence-link" onClick={() => go('why')} aria-expanded={card.detail ? undefined : panel === 'evidence'} className={`${chip} text-accent`}>
            证据 {card.evidence_count} ›
          </button>
        ) : null}
        <button
          type="button"
          data-testid="counter-link"
          data-counter={c.kind === 'known' ? String(c.n) : 'none'}
          onClick={() => (card.merged ? setPanel(panel === 'counter' ? null : 'counter') : go('wrong'))}
          aria-expanded={card.merged || !card.detail ? panel === 'counter' : undefined}
          className={`${chip} ${c.kind === 'known' ? 'text-accent' : 'text-sub'}`}
        >
          {counterText} ›
        </button>
        {card.merged && card.show.kind === 'merged' ? (
          <button type="button" data-testid="members-link" onClick={() => setPanel(panel === 'members' ? null : 'members')} aria-expanded={panel === 'members'} className={`${chip} text-accent`}>
            逐只查看 {card.show.members.length} 只 ›
          </button>
        ) : null}
      </div>
      {panel === 'evidence' ? (
        <p data-testid="evidence-panel" className="mb-0 mt-1 rounded-inner bg-muted px-3 py-2 text-caption text-sub">
          证据明细未提供：电脑只导出了条数（{card.evidence_count} 条），{card.detail ? '' : '这只票也没有个股详情文件。'}
        </p>
      ) : null}
      {panel === 'counter' ? (
        <div data-testid="counter-panel" className="mt-1 rounded-inner bg-muted px-3 py-2 text-caption text-sub">
          {c.kind === 'known' ? (
            <ul className="m-0 list-none space-y-0.5 p-0">
              {c.items.map((t) => (
                <li key={t}>{t}</li>
              ))}
            </ul>
          ) : (
            <p className="m-0">{c.reason}。</p>
          )}
          {card.merged ? <p className="m-0 mt-1">每一只的反方，在"逐只查看"里进个股详情看"什么能证明这是错的"。</p> : null}
        </div>
      ) : null}
      {panel === 'members' && card.show.kind === 'merged' ? (
        <ul data-testid="members-panel" className="m-0 mt-1 list-none divide-y divide-line rounded-inner bg-muted p-0">
          {card.show.members.map((m, i) => (
            <li key={`${m.ticker ?? '?'}-${i}`}>
              <button
                type="button"
                data-testid="member-open"
                disabled={m.ticker === null || !onOpenStock}
                onClick={() => m.ticker !== null && onOpenStock?.(m.ticker, 'wrong')}
                className="flex min-h-11 w-full items-center justify-between gap-2 px-3 text-left text-caption disabled:opacity-45"
              >
                <StockName name={m.name} ticker={m.ticker} />
                <span className="shrink-0 text-sub">
                  {m.action ?? '没有写明动作'}
                  {m.detail ? '' : ' · 无详情文件'} ›
                </span>
              </button>
            </li>
          ))}
        </ul>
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
  onOpenStock,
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
  /** C11：进入个股详情；focus 是落到哪一节（为什么在名单上 / 什么能证明这是错的） */
  onOpenStock?: (ticker: string, focus: StockFocus) => void
  onSeen?: (card: UiCard) => void
}) {
  const ref = useSeen(onSeen ? () => onSeen(card) : undefined)
  const [again, setAgain] = useState(false)
  const [lateOverride, setLateOverride] = useState(false)
  // C10.1 建议 8：卡片默认折叠，只显示标题、关键数字和"记录"入口；点开才出三个按钮（仍然等宽、没有默认项）
  const [open, setOpen] = useState(false)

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
  // C11（Judge C10.1 第 11 节 2）："记录"入口要反映能不能记。
  //   record：能记，点开出三个按钮；
  //   late：服务器说不能记（多半是已过截止）、个人层有这一项的状态：入口直接写"记为 late ›"，点开就是可用的三个按钮；
  //   blocked：陈旧页上还没过截止的卡、或个人层还没有这一项的状态：入口置灰，写明原因，点不开（不会再出现三个灰按钮走不下去）。
  const canOverride = !card.recordable.can && card.noRecord === null && card.stateKnown
  const entry: 'record' | 'late' | 'blocked' | null = card.noRecord ? null : canOverride ? 'late' : blockedReason !== null ? 'blocked' : 'record'
  const disabled = blockedReason !== null && !(canOverride && lateOverride)
  const start = () => {
    if (entry === 'late') setLateOverride(true)
    if (entry !== 'blocked') setOpen(true)
  }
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
    setOpen(false)
    onPick(card, did)
  }

  return (
    <div
      ref={ref}
      data-testid="today-card"
      data-item={card.item_id}
      data-merged={card.merged ? '1' : '0'}
      data-stale={stale ? '1' : '0'}
      // C11：陈旧的卡不再整体变淡（文字会低于 4.5:1），改用琥珀色左边线加"陈旧"标签
      className={'mx-gutter my-3 rounded-card bg-surface p-4 shadow-card ' + (stale ? 'border-l-4 border-amber-mark' : '')}
    >
      {stale ? (
        <span data-testid="stale-tag" className="mb-1.5 inline-flex items-center rounded-full bg-amber-soft px-2 py-px text-micro font-semibold text-amber">
          陈旧 · 不是今天的
        </span>
      ) : null}
      <div className="flex items-center justify-between gap-2 text-caption">
        <span className="inline-flex items-center gap-1.5 font-medium text-sub">
          <span aria-hidden className={`h-1.5 w-1.5 rounded-full ${card.section === 'personal_diagnosis' ? 'bg-amber-mark' : 'bg-accent'}`} />
          {SECTION_NAME[card.section]}
        </span>
        <span className="num text-faint">{right}</span>
      </div>
      <CardTitle card={card} onOpenStock={onOpenStock} />
      {card.rationale ? <p className="mb-0 mt-1 text-body text-sub">{card.rationale}</p> : null}
      {card.merged ? (
        <p className="mb-0 mt-1 text-caption text-sub">合并卡：点一次，对这 {card.n_items} 条各记一条同样的决定。</p>
      ) : null}
      {card.labels.length > 0 || card.drift ? (
        <p className="mb-0 mt-2 flex flex-wrap items-center gap-y-1 text-caption">
          {card.labels.map((l) => (
            <StatusPill key={l} text={l} />
          ))}
          {card.drift ? <StatusPill text="冻结后来源变过" tone="amber" /> : null}
        </p>
      ) : null}
      <ProCon card={card} onOpenStock={onOpenStock} />
      {card.my_status !== '未记录' && !hasEntries ? (
        <p className="mb-0 mt-2 text-body text-sub" data-testid="my-status">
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
        <p className="mb-0 mt-2 rounded-inner bg-muted px-3 py-2 text-caption text-sub" data-testid="no-record">
          {card.noRecord}
        </p>
      ) : null}
      {blockedReason && !card.noRecord ? (
        <p className="mb-0 mt-2 rounded-inner bg-muted px-3 py-2 text-caption text-sub" data-testid="blocked-reason">
          {blockedReason}
        </p>
      ) : null}
      {!blockedReason && afterVisible ? (
        <p className="mb-0 mt-2 text-caption text-amber">现在记录会标为结果可见后。</p>
      ) : null}
      {!blockedReason && offline ? (
        <p className="mb-0 mt-2 text-caption text-sub">可以先点。联网后自动提交，时刻以电脑收到为准，可能成为 late。</p>
      ) : null}

      {card.noRecord ? null : showButtons && !open ? (
        // C11（Judge C10.1 第 11 节 3）：次级按钮，不压过顶上的倒计时；高度仍不小于 44px
        <div className="mt-3 flex justify-end">
          <button
            type="button"
            data-testid="card-record"
            data-entry={entry ?? ''}
            aria-expanded={false}
            disabled={entry === 'blocked'}
            onClick={start}
            className="inline-flex min-h-11 items-center gap-1 rounded-full border border-line bg-surface px-5 text-body font-medium text-accent disabled:border-dashed disabled:text-sub"
          >
            {entry === 'late' ? '记为 late ›' : entry === 'blocked' ? '暂时不能记录' : '记录 ›'}
          </button>
        </div>
      ) : showButtons ? (
        <>
          <div className="mt-3.5 flex items-center justify-between">
            <span className="text-caption font-medium text-sub">你实际做了什么</span>
            <button type="button" data-testid="card-collapse" aria-expanded onClick={() => setOpen(false)} className="inline-flex min-h-11 min-w-11 items-center justify-center px-1 text-caption font-medium text-accent">
              收起
            </button>
          </div>
          {/* 三个按钮等宽、同样式，没有哪个是默认的 */}
          <div className="mt-1.5 grid grid-cols-3 gap-2" role="group" aria-label="你实际做了什么">
            {(['照做', '不照做', '部分照做'] as Did[]).map((d) => (
              <button
                key={d}
                type="button"
                disabled={disabled}
                onClick={() => pick(d)}
                className="min-h-11 rounded-full border border-line bg-muted py-2.5 text-center text-body font-medium text-ink active:bg-accent-soft disabled:opacity-45"
              >
                {d}
              </button>
            ))}
          </div>
        </>
      ) : (
        <button
          type="button"
          disabled={entry === 'blocked'}
          onClick={() => {
            setAgain(true)
            start()
          }}
          className="mt-2 inline-flex min-h-11 items-center text-caption font-medium text-accent disabled:text-sub"
        >
          改主意了？再记一条 ›
        </button>
      )}
      {hasEntries ? <p className="mb-0 mt-1.5 text-micro text-faint">账本只追加。再记一条时两条都保留。</p> : null}
      {canOverride && lateOverride ? (
        <p className="mb-0 mt-1.5 text-caption text-sub">记录前会先对你现在看到的这一版发一条显示回执。</p>
      ) : null}
    </div>
  )
}
