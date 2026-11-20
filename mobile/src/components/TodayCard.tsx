import { useEffect, useRef, useState, type ReactNode } from 'react'
import type { Did } from '../contract/types'
import { shown } from '../copy/display'
import type { RecordEntry } from '../data/recorder'
import type { MergedMember, UiCard } from '../data/today'
import { parseTs } from '../util/time'
import { IconClock, IconCross } from './icons'
import { FALSIFY_OPTIONS } from './RecordSheet'
import { StockName } from './stock'
import { Button, CheckMark, Chevron, Sheet, Tag } from './ui'
import { haptic } from '../app/haptics'

// 今日页的待决定卡（设计第二轮，规格 4.1）。三行：标题和动作标签；一句理由；左边文字按钮、右边主按钮"记录"。
// 记录流程的数据逻辑（显示回执、编号、撤回倒计时、待发队列、late 判定）不在这里，这里只管怎么画。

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

/** 你选的那一项，写成一句：照做 / 部分照做 50% */
export function didText(did: Did, fraction?: number | null): string {
  return did === '部分照做' && fraction !== undefined && fraction !== null ? `部分照做 ${fraction * 100}%` : did
}

/**
 * 记录状态变化时的触感（规格 6.3、6.4）：电脑确认（sent）给成功；离线记下（queued）给轻；被拒（rejected）给警告。
 * 只在这块挂上以后状态真的变了才给，第一次画出来（例如重开应用时已经是“已记录”）不给；提交那一下（sending）不给
 */
function useReceiptHaptic(state: RecordEntry['state']) {
  const prev = useRef(state)
  useEffect(() => {
    if (prev.current === state) return
    prev.current = state
    if (state === 'sent') haptic('success')
    else if (state === 'queued') haptic('light')
    else if (state === 'rejected') haptic('warning')
  }, [state])
}

/**
 * 电脑确认了的一条，是不是真的记完了（决策日志的时间线行也用它，批次 3 预登记第 19 节）：
 * 合并卡只写进了一部分：不能显示成已记录。用同一个编号重发，电脑会从断点补完。
 * 写进去几条：响应里的 batch_n、n、items 里不重复的条目数，三样取最小（不重复的条目数不会多于 items 的条数）。
 * 后端 B4 起动作响应里带着链上第一次写入的 did（mobile_gateway.md 第 12 行）。重放时拿它和这次选的比：
 * 相同是正常重放；不同就是"同一个编号、内容不同"（用户链模式下服务器返回第一次的结果），账本里记的是响应里那个
 */
export function receiptCheck(entry: Extract<RecordEntry, { state: 'sent' }>, expectedN?: number) {
  const r = entry.receipt
  const written = Math.min(r.batch_n ?? r.n, r.n, new Set(r.items.map((x) => x.item_id)).size)
  const need = expectedN !== undefined && expectedN > 1 ? expectedN : 1
  const partial = written < need
  const ledgerDid = r.replay && typeof r.did === 'string' ? r.did : null
  const differs = ledgerDid !== null && ledgerDid !== entry.req.did
  return { written, need, partial, ledgerDid, differs }
}

/**
 * 一条记录现在的状态（规格 6.4、4.14.1）。没被电脑确认之前，不出现"已记录"三个字。
 * 序号、校验码、记在哪条账本不在这里显示（收进决策日志的详情）。
 */
export function ReceiptBlock({ entry, expectedN, trailing }: { entry: RecordEntry; /** 合并卡应有的条数 */ expectedN?: number; /** 已记录条右端的"再记一条" */ trailing?: ReactNode }) {
  const extras = [entry.req.falsify_code ? FALSIFY_OPTIONS.find((o) => o.code === entry.req.falsify_code)?.text : null, entry.req.confidence ? `信心${entry.req.confidence}` : null].filter(Boolean)
  const mine = [didText(entry.req.did, entry.req.fraction), ...extras].join(' · ')
  const bar = 'mt-2.5 flex items-start gap-2 rounded-inner bg-muted px-3 py-2.5 text-t5 text-ink'
  useReceiptHaptic(entry.state)

  if (entry.state === 'sending') {
    return (
      <div data-testid="receipt" data-state="sending" className="mt-2.5 text-t5 text-sub">
        正在提交：{mine}
      </div>
    )
  }
  if (entry.state === 'queued') {
    return (
      <div data-testid="receipt" data-state="queued" className={bar}>
        <span aria-hidden className="mt-px shrink-0 text-warn">
          <IconClock size={16} />
        </span>
        <span className="min-w-0">
          已保存，待提交：{mine}
          <span className="block text-sub">{entry.retry ? `${shown(entry.retry)} ` : ''}联网后自动提交。</span>
        </span>
      </div>
    )
  }
  if (entry.state === 'rejected') {
    return (
      <div data-testid="receipt" data-state="rejected" className="mt-2.5 flex items-start gap-2 text-t5 text-ink">
        <span aria-hidden className="mt-px shrink-0 text-err">
          <IconCross size={16} />
        </span>
        <span className="min-w-0">没记上：{shown(entry.reason)}</span>
      </div>
    )
  }
  if (entry.state === 'stuck') {
    return (
      <div data-testid="receipt" data-state="stuck" className={bar}>
        <span aria-hidden className="mt-px shrink-0 text-warn">
          <IconClock size={16} />
        </span>
        <span className="min-w-0">
          不确定是否记上：{mine}
          <span className="block text-sub">{shown(entry.reason)}。不会自动重发；到"记录"页最上面可以重发或清除。</span>
        </span>
      </div>
    )
  }
  const r = entry.receipt
  const { written, need, partial, ledgerDid, differs } = receiptCheck(entry, expectedN)
  if (partial) {
    return (
      <div data-testid="receipt" data-state="partial" className={`num ${bar}`}>
        <span aria-hidden className="mt-px shrink-0 text-warn">
          <IconClock size={16} />
        </span>
        <span className="min-w-0">
          只记上了 {written} / {need} 项
          <span className="block text-sub">你选的是：{mine}。会自动补完；补完之前这张卡不算记完。</span>
        </span>
      </div>
    )
  }
  const late = r.timing === 'late'
  if (differs) {
    return (
      <div data-testid="receipt" data-state="sent" className={bar}>
        <span aria-hidden className="mt-px shrink-0 text-warn">
          <IconClock size={16} />
        </span>
        <span className="min-w-0" data-testid="replay-differs">
          之前已经记过"{ledgerDid}"，这次选的"{mine}"没有写入。
          <span className="block text-sub">账本以第一次为准。要改成这次选的，请再记一条。</span>
        </span>
      </div>
    )
  }
  return (
    <div data-testid="receipt" data-state="sent" className={`${bar} items-center`}>
      <CheckMark />
      <span className="min-w-0 flex-1">
        已记录：{mine}
        <span className="text-sub"> · {late ? <Tag kind="warn">结果可见后</Tag> : shown(r.timing)}</span>
        {late ? <span className="block text-sub">结果可见后记的，不计入主指标。</span> : null}
        {ledgerDid !== null ? (
          <span className="block text-sub" data-testid="replay-did">
            之前记的也是"{ledgerDid}"，没有重复记。
          </span>
        ) : r.replay ? (
          <span className="block text-sub" data-testid="replay-note">
            这条之前已经收到过，没有重复记；账本以第一次收到的内容为准。
          </span>
        ) : null}
      </span>
      {trailing}
    </div>
  )
}

export type StockFocus = 'why' | 'wrong'
type OpenStock = (ticker: string, focus: StockFocus, personal?: boolean) => void

/** 合并卡的标题和理由（规格 4.14.1）：纸面调仓 · 30 项 / 买 16、卖 14。点一次，对这 30 项记同一个决定。 */
export function mergedHead(card: UiCard): { title: string; reason: string } {
  const s = card.show
  const split = s.kind === 'merged' ? `买 ${s.buy}、卖 ${s.sell}${s.other > 0 ? `、其他 ${s.other}` : ''}。` : ''
  return { title: `纸面调仓 · ${card.n_items} 项`, reason: `${split}点一次，对这 ${card.n_items} 项记同一个决定。` }
}

/** 弹层和读屏用的一句标题：单只票是"名称（代码.后缀） · 动作"，合并卡是"纸面调仓 · N 项" */
export function cardLine(card: UiCard): string {
  return card.merged ? mergedHead(card).title : card.title
}

/**
 * 第一行。单只票：名称为主、带交易所后缀的代码为辅，整个名称是进入个股详情的按钮；右上是动作的浅底标签。
 * 合并卡：纸面调仓 · N 项，右上"合并"。读屏读到的是完整的一句。
 */
function CardTitle({ card, onOpenStock }: { card: UiCard; onOpenStock?: OpenStock }) {
  const s = card.show
  if (s.kind === 'merged') {
    return (
      <div className="flex items-start justify-between gap-2" data-testid="card-title">
        <span className="text-t3 font-medium text-ink">{mergedHead(card).title}</span>
        <Tag kind="fill">合并</Tag>
      </div>
    )
  }
  return (
    <div className="flex items-start justify-between gap-2" data-testid="card-title">
      <span className="sr-only">{card.title}</span>
      {s.ticker !== null && onOpenStock ? (
        <button type="button" data-testid="card-open" onClick={() => onOpenStock(s.ticker!, 'why', card.section === 'personal_diagnosis')} className="-my-2.5 inline-flex min-h-11 min-w-11 items-center text-left">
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
      <Tag kind="fill" className="mt-0.5">
        {s.act}
      </Tag>
    </div>
  )
}

/**
 * "证据 N""反方 N"两个文字按钮（用户原话"每条建议带证据和反方理由"）；合并卡另有"逐只查看"。
 * 有个股详情文件：点了进入个股详情，分别落到"为什么在名单上"和"什么能证明这是错的"。
 * 没有数时写"证据 —"，仍然能点，点开弹层说明为什么没有（不再用灰字冒充禁用）。
 * 反方有一层没给出时写"反方 N+"（读屏念出哪一层没给），不像完整条数。
 */
function ProCon({ card, onOpenStock }: { card: UiCard; onOpenStock?: OpenStock }) {
  const [panel, setPanel] = useState<'evidence' | 'counter' | 'members' | null>(null)
  const ticker = card.show.kind === 'stock' ? card.show.ticker : null
  const personal = card.section === 'personal_diagnosis'
  const c = card.counter
  const partial = c.kind === 'known' && c.missing.length > 0
  const canGo = !card.merged && card.detail && ticker !== null && onOpenStock !== undefined
  const evidenceGoes = canGo && card.evidence_count !== null
  const close = () => setPanel(null)
  return (
    <div data-testid="procon" className="flex min-w-0 flex-wrap items-center">
      <Button
        variant="text"
        data-testid="evidence-link"
        data-evidence={card.evidence_count !== null ? String(card.evidence_count) : 'none'}
        aria-label={card.evidence_count !== null ? `证据 ${card.evidence_count} 条` : '证据：这张卡没有附'}
        onClick={() => (evidenceGoes ? onOpenStock!(ticker!, 'why', personal) : setPanel('evidence'))}
      >
        证据 <span className="num ml-1">{card.evidence_count !== null ? card.evidence_count : '—'}</span>
      </Button>
      <Button
        variant="text"
        data-testid="counter-link"
        data-counter={c.kind === 'known' ? String(c.n) : 'none'}
        data-partial={partial ? '1' : '0'}
        aria-label={c.kind === 'known' ? `反方 ${c.n}${partial ? ` 条以上，${c.missing.join('、')}没有给出，只数了能数的` : ' 条'}` : '反方：这张卡没有附'}
        onClick={() => (canGo ? onOpenStock!(ticker!, 'wrong', personal) : setPanel('counter'))}
      >
        反方 <span className="num ml-1">{c.kind === 'known' ? `${c.n}${partial ? '+' : ''}` : '—'}</span>
      </Button>
      {card.merged && card.show.kind === 'merged' ? (
        <Button variant="text" data-testid="members-link" onClick={() => setPanel('members')}>
          逐只查看
        </Button>
      ) : null}
      {panel === 'evidence' ? (
        <Sheet title="证据" onClose={close} testId="evidence-panel">
          {card.merged ? (
            <p className="m-0">合并卡本身没有附证据。每一只的证据在"逐只查看"里，点进个股详情看"为什么在名单上"。</p>
          ) : card.evidence_count === null ? (
            <p className="m-0">这张卡没有附证据。</p>
          ) : (
            <p className="m-0">
              这张卡附了 <span className="num">{card.evidence_count}</span> 条证据，明细在电脑上，手机上没有。
            </p>
          )}
        </Sheet>
      ) : null}
      {panel === 'counter' ? (
        <Sheet title="反方" onClose={close} testId="counter-panel">
          {c.kind === 'known' ? (
            <>
              {c.items.map((t) => (
                <p key={t} className="m-0">
                  {shown(t)}
                </p>
              ))}
              {partial ? <p className="m-0">{c.missing.join('、')}没有给出，上面只数了能数的。</p> : null}
            </>
          ) : card.merged ? (
            <p className="m-0">合并卡本身没有附反方理由。每一只的反方在"逐只查看"里，点进个股详情看"什么能证明这是错的"。</p>
          ) : (
            <p className="m-0">这张卡没有附反方理由。</p>
          )}
        </Sheet>
      ) : null}
      {panel === 'members' && card.show.kind === 'merged' ? <Members members={card.show.members} onOpenStock={onOpenStock} onClose={close} /> : null}
    </div>
  )
}

/** 合并卡"逐只查看"：弹层里按"买入 N""卖出 N"分组，可收起；每行"名称（代码）"，有详情的行有 ›、能点 */
function Members({ members, onOpenStock, onClose }: { members: MergedMember[]; onOpenStock?: OpenStock; onClose: () => void }) {
  const groups: [string, MergedMember[]][] = (
    [
      ['买入', members.filter((m) => m.side === 'buy')],
      ['卖出', members.filter((m) => m.side === 'sell')],
      ['其他', members.filter((m) => m.side === 'other')],
    ] as [string, MergedMember[]][]
  ).filter(([, g]) => g.length > 0)
  return (
    <Sheet title="逐只查看" onClose={onClose} testId="members-panel" ok="收起">
      {groups.map(([label, g]) => (
        <details key={label} open data-testid="members-group">
          <summary className="flex min-h-11 cursor-pointer items-center text-t4 text-ink">
            {label} <span className="num ml-1">{g.length}</span>
          </summary>
          <ul className="m-0 list-none divide-y divide-line p-0">
            {g.map((m, i) => {
              const can = m.detail && m.ticker !== null && onOpenStock !== undefined
              const row = <StockName name={m.name} ticker={m.ticker} />
              return (
                <li key={`${m.ticker ?? '?'}-${i}`}>
                  {can ? (
                    <button type="button" data-testid="member-open" data-detail="1" onClick={() => onOpenStock!(m.ticker!, 'wrong')} className="flex min-h-11 w-full items-center justify-between gap-2 text-left">
                      {row}
                      <Chevron />
                    </button>
                  ) : (
                    <div data-testid="member-row" data-detail="0" className="flex min-h-11 items-center">
                      {row}
                    </div>
                  )}
                </li>
              )
            })}
          </ul>
        </details>
      ))}
    </Sheet>
  )
}

export function TodayCard({
  card,
  now,
  stale,
  entries,
  onPick,
  onOpenStock,
  onSeen,
}: {
  card: UiCard
  now: Date
  /** 整页陈旧，或这张卡所在的文件陈旧 */
  stale: boolean
  offline?: boolean
  entries: RecordEntry[]
  localZone?: string
  onPick: (card: UiCard, did: Did) => void
  /** 进入个股详情；focus 是落到哪一节（为什么在名单上 / 什么能证明这是错的） */
  onOpenStock?: OpenStock
  onSeen?: (card: UiCard) => void
}) {
  const ref = useSeen(onSeen ? () => onSeen(card) : undefined)
  const [again, setAgain] = useState(false)
  const [lateOverride, setLateOverride] = useState(false)
  // 卡片默认折叠，只显示标题、理由和"记录"；点开才出三个选项（等宽、同样式、没有默认项）
  const [open, setOpen] = useState(false)

  const visibleAt = parseTs(card.result_visible_at)
  const afterVisible = visibleAt !== null && now.getTime() >= visibleAt.getTime()

  // 三种不能直接记的情况（主控对陈旧页的裁决）：
  //   已过截止（can=false）：入口写"补记"，记录前会先对当前这一版发显示回执；
  //   陈旧页上没过截止的卡（can=true）：按钮禁用，写"数据未更新"，没有别的入口；
  //   不陈旧但服务器说不能记：同样走"补记"。
  const blockedReason = !card.recordable.can ? (card.recordable.reason ?? '现在不能记录') : stale ? '数据未更新，等更新后再记' : null
  // "记录"入口要反映能不能记：
  //   record：能记，点开出三个选项；
  //   late：服务器说不能记（多半是已过截止）、个人层有这一项的状态：入口写"补记"，点开就是可用的三个选项；
  //   blocked：陈旧页上没过截止的卡、或个人层没有这一项的状态：按钮禁用并写明原因，点不开（不会出现三个灰按钮的死路）。
  const canOverride = !card.recordable.can && card.noRecord === null && card.stateKnown
  const entry: 'record' | 'late' | 'blocked' | null = card.noRecord ? null : canOverride ? 'late' : blockedReason !== null ? 'blocked' : 'record'
  const disabled = blockedReason !== null && !(canOverride && lateOverride)
  const start = () => {
    if (entry === 'late') setLateOverride(true)
    if (entry !== 'blocked') {
      haptic('light') // 规格 6.3：点“记录”展开
      setOpen(true)
    }
  }
  const hasEntries = entries.length > 0
  // 合并卡只记了一部分：服务器的状态写"部分写入"，或者条数自己就对不上。两种都不显示成照做。
  // 条数对不上的几种：两个数只有一个；已记的比总数少；总数和卡片自己的条数不一样。
  const counts = card.recorded_items !== null || card.total_items !== null
  const countsOff = counts && (card.recorded_items === null || card.total_items === null || card.recorded_items < card.total_items || (card.merged && card.total_items !== card.n_items))
  const partialBefore = card.my_status === '部分写入' || countsOff
  const recordedBefore = card.my_status !== '未记录' && !hasEntries
  const done = hasEntries || recordedBefore
  const showChoices = open && (!done || again)

  // 主按钮：全应用只有这一处（和记录弹层最后的"提交"）是实心的
  const entryButton = (
    <Button variant="primary" data-testid="card-record" data-entry={entry ?? ''} aria-expanded={false} disabled={entry === 'blocked'} onClick={start} className="shrink-0">
      {entry === 'late' ? '补记' : entry === 'blocked' ? (stale ? '数据未更新' : '暂时不能记') : '记录'}
    </Button>
  )
  const againButton = (
    <Button
      variant="text"
      data-testid="card-again"
      disabled={entry === 'blocked'}
      onClick={() => {
        setAgain(true)
        start()
      }}
      className="-my-2.5 -mr-2 shrink-0"
    >
      再记一条
    </Button>
  )
  // 琥珀只给真的需要留意的状态；"陈旧"不做标签（横幅和左边线已经说了，同一件事只说一遍）
  const drift = card.drift ? <Tag kind="warn">定稿后数据有变</Tag> : null

  const pick = (did: Did) => {
    haptic('light') // 规格 6.3：点三个选项之一
    setAgain(false)
    setOpen(false)
    onPick(card, did)
  }
  const reason = card.merged ? mergedHead(card).reason : card.rationale ? shown(card.rationale) : null

  return (
    <div
      ref={ref}
      data-testid="today-card"
      data-item={card.item_id}
      data-merged={card.merged ? '1' : '0'}
      data-stale={stale ? '1' : '0'}
      // 陈旧的卡不调透明度（文字会低于 4.5:1）：用 3px 的琥珀左边线
      className={'mx-gutter mb-3 rounded-card bg-surface p-4 shadow-e1 ' + (stale ? 'border-l-[3px] border-warn-mark pl-[13px]' : '')}
    >
      {card.merged ? <span className="sr-only">{card.title}</span> : null}
      <CardTitle card={card} onOpenStock={onOpenStock} />
      {reason ? (
        <p data-testid="card-reason" className="mb-0 mt-1 line-clamp-2 text-t4 text-sub">
          {reason}
        </p>
      ) : null}
      {drift ? <p className="mb-0 mt-2">{drift}</p> : null}

      {recordedBefore ? (
        partialBefore ? (
          <div className="num mt-2.5 rounded-inner bg-muted px-3 py-2.5 text-t5 text-ink" data-testid="my-status">
            {card.recorded_items !== null && card.total_items !== null ? `只记上了 ${card.recorded_items} / ${card.total_items} 项` : '之前只记上了一部分'}
            <span className="block text-sub">会自动补完；补完之前这张卡不算记完。</span>
          </div>
        ) : (
          <div className="mt-2.5 flex items-center gap-2 rounded-inner bg-muted px-3 py-2.5 text-t5 text-ink" data-testid="my-status">
            <CheckMark />
            <span className="min-w-0 flex-1">已记录：{card.my_status}</span>
            {showChoices ? null : againButton}
          </div>
        )
      ) : null}
      {entries.map((e, i) => (
        <ReceiptBlock key={e.req.idem} entry={e} expectedN={card.merged ? card.n_items : undefined} trailing={i === entries.length - 1 && !showChoices ? againButton : undefined} />
      ))}

      {card.noRecord ? (
        <p className="mb-0 mt-2 text-t5 text-sub" data-testid="no-record">
          {shown(card.noRecord)}
        </p>
      ) : null}
      {entry === 'late' ? (
        // 这句话不许收进弹层（规格 7.3）：现在记了算不算主指标
        <p className="mb-0 mt-2 text-t5 text-warn" data-testid="late-note">
          已过截止，补记不计入主指标
        </p>
      ) : null}
      {entry === 'blocked' && !stale ? (
        <p className="mb-0 mt-2 text-t5 text-sub" data-testid="blocked-reason">
          {shown(blockedReason)}
        </p>
      ) : null}
      {entry === 'record' && afterVisible ? (
        <p className="mb-0 mt-2 text-t5 text-warn" data-testid="after-visible">
          结果已经可见，现在记的不计入主指标
        </p>
      ) : null}

      {showChoices ? (
        <>
          <div className="mt-2 flex items-center justify-between">
            <span className="text-t5 text-sub">你实际做了什么{again ? '（之前那条会保留）' : ''}</span>
            <Button
              variant="text"
              data-testid="card-collapse"
              aria-expanded
              onClick={() => {
                setOpen(false)
                setAgain(false)
              }}
              className="-mr-2"
            >
              收起
            </Button>
          </div>
          {/* 三个选项：同一个组件、同一组类名、三等分、都是次按钮；没有哪个是默认的（规格 7.2） */}
          <div className="grid grid-cols-3 gap-2" role="group" aria-label="你实际做了什么" data-testid="card-choices">
            {(['照做', '不照做', '部分照做'] as Did[]).map((d) => (
              <Button key={d} variant="secondary" disabled={disabled} onClick={() => pick(d)} className="w-full px-1">
                {d}
              </Button>
            ))}
          </div>
        </>
      ) : (
        <div className="-mx-2 -mb-1.5 mt-2 flex items-center justify-between gap-2">
          <ProCon card={card} onOpenStock={onOpenStock} />
          {card.noRecord || done ? null : <span className="mr-2">{entryButton}</span>}
        </div>
      )}
    </div>
  )
}
