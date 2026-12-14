import { useState } from 'react'
import type { ActualDid } from '../contract/types'
import { findViolation } from '../contract/privacy'
import { NO_PREV_TEXT, actualLine, type ActualCard, type ActualEntry, type ActualRecords, type YesterdayView } from '../data/holdingsActions'
import { Card, Note, SecTitle } from './layout'
import { ExampleTag } from './stock'
import { Button, Tag } from './ui'

// C13（后端预登记 C13_holdings_actions.md）：今日页"需要你决定"区里的小节"昨天你做了什么"。
// 家里的电脑拿持仓库前一交易日和决策日的股数比方向，推出买入、卖出；每条一张卡、一句话，两个按钮（确认 / 不是我做的），一个理由框（可不填）。
// 三种状态：没有前一天的持仓；持仓服务不可用（沿用持仓页的原因）；这一天全部记过，收起成一行"已记 n 条"。
// 卡片是个人内容：禁止截图跟着走（D19），两道门没过时不画，由今日页算进"有 n 项个人内容没显示"。
// 卡上只有一句话：文件里的依据（"持仓库 d-1 → d 的股数变化方向"）不上屏，屏幕上不出现"股数"这类词。

/** 这一条正在发、待提交或已经记上：卡片上展示对应状态，不再显示重复提交按钮 */
export function actualRecorded(entries: ActualEntry[] | undefined): ActualEntry | null {
  const e = [...(entries ?? [])].reverse().find((x) => x.state === 'sending' || x.state === 'queued' || x.state === 'sent')
  return e ?? null
}

/** 只有发送中或电脑已确认（不含 queued 待重试）的条目，才能参与收起成“已记 n 条”（Judge R5 P2-A2） */
function actualConfirmed(entries: ActualEntry[] | undefined): ActualEntry | null {
  const e = [...(entries ?? [])].reverse().find((x) => x.state === 'sending' || x.state === 'sent')
  return e ?? null
}

/** 理由框里的字过一遍金额样式的检查。有就不发，返回提示 */
export function noteProblem(note: string): string | null {
  const t = note.trim()
  if (t === '') return null
  return findViolation({ note: t }) ? '理由里不要写金额、股数或资金规模，改一下再记' : null
}

const STATE_TEXT: Record<'sending' | 'queued' | 'sent', string> = { sending: '正在记', queued: '已保存，待提交', sent: '已记录' }

function ActualItem({ card, entries, recordable, offline, canQueueOffline, onConfirm }: { card: ActualCard; entries: ActualEntry[]; recordable: boolean; offline: boolean; canQueueOffline: boolean; onConfirm: (card: ActualCard, did: ActualDid, note: string | null) => void }) {
  const [note, setNote] = useState('')
  const [warn, setWarn] = useState<string | null>(null)
  const done = actualRecorded(entries)
  const last = entries.length > 0 ? entries[entries.length - 1] : null
  const refused = last && last.state === 'rejected' ? last.reason : null
  const blockedOffline = offline && !canQueueOffline
  const send = (did: ActualDid) => {
    if (blockedOffline) return
    const p = noteProblem(note)
    setWarn(p)
    if (p) return
    onConfirm(card, did, note.trim() === '' ? null : note.trim())
  }
  return (
    <Card testId="actual-card" data-ticker={card.ticker}>
      <div className="text-t3 text-ink" data-testid="actual-line">
        {actualLine(card)}
        <ExampleTag />
      </div>
      {done ? (
        <div className="mt-2 text-t5 text-sub" data-testid="actual-done-one">
          你记的：{done.req.did}。{STATE_TEXT[done.state as 'sending' | 'queued' | 'sent']}
          {done.state === 'queued' && done.retry ? `（${done.retry}）` : ''}
        </div>
      ) : recordable ? (
        <>
          {refused ? (
            <div className="mt-2 text-t5 text-sub" data-testid="actual-refused">
              <Tag kind="warn">没有记上</Tag> {refused}
            </div>
          ) : null}
          <div className="mt-2 flex items-center justify-between text-t5 text-sub">
            <label htmlFor={`actual-note-${card.ticker}`}>理由（可不填）</label>
            <span className="num" data-testid="actual-note-count">
              {note.length}/200
            </span>
          </div>
          <input
            id={`actual-note-${card.ticker}`}
            data-testid="actual-note"
            value={note}
            maxLength={200}
            onChange={(e) => {
              setNote(e.target.value)
              setWarn(null)
            }}
            className="mt-1 w-full rounded-btn border border-line bg-surface px-2.5 py-2 text-t5 text-ink"
          />
          {warn ? (
            <div className="mt-1 text-t5 text-sub" data-testid="actual-note-warn">
              <Tag kind="warn">没有发</Tag> {warn}
            </div>
          ) : null}
          <div className="mt-3 flex gap-2">
            <Button variant="secondary" data-testid="actual-yes" disabled={blockedOffline} onClick={() => send('确认')}>
              确认
            </Button>
            <Button variant="secondary" data-testid="actual-no" disabled={blockedOffline} onClick={() => send('不是我做的')}>
              不是我做的
            </Button>
          </div>
          {offline ? (
            <div className="mt-1 text-t5 text-sub">
              {canQueueOffline ? '现在离线：会先加密保存在手机上，联网后自动提交。' : '现在离线：联网之后再记。'}
            </div>
          ) : null}
        </>
      ) : (
        <div className="mt-2 text-t5 text-sub" data-testid="actual-not-recordable">
          这一版不能记录：电脑那边没有留下这一版的记录编号。
        </div>
      )}
    </Card>
  )
}

export function YesterdayActions({
  view,
  records,
  offline,
  canQueueOffline = false,
  onConfirm,
}: {
  view: YesterdayView
  records: ActualRecords
  offline: boolean
  /** C18：接入加密发件箱时允许离线点确认入队，联网后自动提交 */
  canQueueOffline?: boolean
  onConfirm: (card: ActualCard, did: ActualDid, note: string | null) => void
}) {
  return (
    <div data-testid="yesterday" data-state={view.kind === 'cards' ? 'cards' : view.kind}>
      <SecTitle>昨天你做了什么</SecTitle>
      {view.kind === 'no_prev' ? <Note testId="yesterday-noprev">{NO_PREV_TEXT}</Note> : null}
      {view.kind === 'unavailable' ? <Note testId="yesterday-unavailable">{view.reason}</Note> : null}
      {view.kind === 'cards' ? <Cards view={view} records={records} offline={offline} canQueueOffline={canQueueOffline} onConfirm={onConfirm} /> : null}
    </div>
  )
}

function Cards({ view, records, offline, canQueueOffline, onConfirm }: { view: Extract<YesterdayView, { kind: 'cards' }>; records: ActualRecords; offline: boolean; canQueueOffline: boolean; onConfirm: (card: ActualCard, did: ActualDid, note: string | null) => void }) {
  const unchanged = view.unchanged > 0 ? `另有 ${view.unchanged} 只没有变化。` : ''
  if (view.cards.length === 0) return <Note testId="yesterday-none">昨天没有买卖。{unchanged}</Note>
  const n = view.cards.filter((c) => actualConfirmed(records[c.item_id]) !== null).length
  if (n === view.cards.length) {
    return (
      <Card testId="yesterday-done">
        <div className="text-t4 text-ink">已记 {n} 条</div>
      </Card>
    )
  }
  return (
    <>
      {view.cards.map((c) => (
        <ActualItem key={c.item_id} card={c} entries={records[c.item_id] ?? []} recordable={view.recordable} offline={offline} canQueueOffline={canQueueOffline} onConfirm={onConfirm} />
      ))}
      {unchanged ? <Note testId="yesterday-unchanged">{unchanged}</Note> : null}
    </>
  )
}
