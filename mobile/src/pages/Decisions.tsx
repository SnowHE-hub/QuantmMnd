import { useState, type ReactNode } from 'react'
import type { DecisionDay, DecisionItem, SyncState, UsersDecisions } from '../contract/types'
import { vUsersDecisions } from '../contract/validate'
import { IconChevronRight, IconCross } from '../components/icons'
import { Card, DocView, SecTitle } from '../components/layout'
import { FALSIFY_OPTIONS } from '../components/RecordSheet'
import { ReceiptBlock, didText, receiptCheck } from '../components/TodayCard'
import { Bar, offlineSpec } from '../components/status'
import { Button, Empty, PageBanner, Sheet, Tag } from '../components/ui'
import { shown } from '../copy/display'
import type { Parked, RecordEntry, Records } from '../data/recorder'
import { load, type Bundle, type Clock } from '../data/snapshot'
import type { SecureState } from '../native/privacyScreen'
import { WithExample } from '../components/stock'
import { decisionTitle } from '../data/action'
import { stockIndex } from '../data/stocks'
import { beijingMdhm, md, parseTs, weekday } from '../util/time'

// 记录 · 决策日志（产品方案 5.7）。读用户树的 decisions.json。
// 批次 3（3.1）：时间线版式（规格 4.6）。有记录的日子直接列出，没有记录的日子一行；每条整行可点，详情弹层里才有序号和哈希。
// 序号、校验码、记在哪条账本只在每条记录的"详情"弹层里。没实现的"过程乘结果"不占位。
// 这一页有个人的决定：禁止截图没有确认打开时不显示内容。

/** 记在哪本账本，换成用户的话（D21：详情弹层不是"电脑上的原话"，纳入禁词扫描）。认不出的过一遍显示替换 */
export function ledgerName(chain: string): string {
  if (chain === '主链') return '系统账本'
  if (chain === '用户链') return '你的个人账本'
  return shown(chain)
}

/** 信心点（规格 4.6）：直径 6、间距 4；低 1、中 2、高 3 个实心 ink，其余空心 1px faint；没填不画 */
export function ConfidenceDots({ c }: { c: DecisionItem['confidence'] }) {
  if (!c) return null
  const n = c === '高' ? 3 : c === '中' ? 2 : 1
  return (
    <span role="img" aria-label={`信心：${c}`} data-testid="confidence-dots" data-n={n} className="inline-flex shrink-0 items-center gap-1">
      {[0, 1, 2].map((k) => (
        <span key={k} data-dot={k < n ? 'on' : 'off'} className={`inline-block h-1.5 w-1.5 rounded-full ${k < n ? 'bg-ink' : 'border border-faint'}`} />
      ))}
    </span>
  )
}

/** 时间线的一行（规格 4.6）：整行是按钮，左边 2px 竖线；点开“详情”弹层（序号和哈希只在这里） */
function Item({ it, nameOf }: { it: DecisionItem; nameOf: (ticker: string) => string | null }) {
  const [open, setOpen] = useState(false)
  const falsify = it.falsify_code ? (FALSIFY_OPTIONS.find((o) => o.code === it.falsify_code)?.text ?? null) : null
  const late = it.timing === 'late'
  return (
    <div data-testid="decision-item">
      <button
        type="button"
        data-testid="decision-detail"
        aria-label={`详情：${didText(it.did, it.fraction)} ${decisionTitle(it, nameOf)}`}
        onClick={() => setOpen(true)}
        className="flex min-h-14 w-full items-center gap-2 rounded-r-inner border-l-2 border-line py-2 pl-3 pr-2 text-left transition-colors hover:bg-muted active:bg-muted"
      >
        <span className="min-w-0 flex-1">
          <span className="flex items-center gap-2">
            <span className="min-w-0 flex-1 text-t4 text-ink">
              <Tag kind="fill" className="mr-1.5">
                {didText(it.did, it.fraction)}
              </Tag>
              {/* 按结构化字段自己拼"名称（代码.后缀） · 动作"，拿不到才回退到后端的标题 */}
              <WithExample text={decisionTitle(it, nameOf)} />
            </span>
            <ConfidenceDots c={it.confidence} />
          </span>
          <span className="mt-0.5 block text-t5 text-sub">
            {falsify ? `${falsify}就算我错` : '没写什么情况算错'}
            {late ? (
              <>
                {' '}
                <Tag kind="warn">结果可见后</Tag>
              </>
            ) : null}
          </span>
        </span>
        <span aria-hidden className="shrink-0 text-faint">
          <IconChevronRight size={18} />
        </span>
      </button>
      {open ? (
        <Sheet title="详情" onClose={() => setOpen(false)} testId="decision-detail-sheet">
          <p className="m-0">{late ? '结果可见后记的，不计入主指标。' : `记录的时点：${shown(it.timing)}。`}</p>
          <p className="m-0">{shown(it.seen)}</p>
          {!it.scorable ? <p className="m-0">这类记录不参与打分。</p> : null}
          <p className="num m-0">
            序号 {it.seq} · 校验码 {it.hash.slice(0, 8)} · 记在{ledgerName(it.chain)}
          </p>
        </Sheet>
      ) : null}
    </div>
  )
}

/**
 * 这次在手机上记的一条，并进当天的时间线（规格 4.6；主控 11-21；预登记第 19 节）。
 * 行和时间线行一样；右端状态标签：还没发到电脑的写“待提交”（警告），电脑确认了的写“已记录”。
 * 点开是 P3-8 的详情弹层：序号和校验码只在这里（D21：用户的话，不标 data-raw）；还没发到电脑的照实说。
 */
/**
 * 一条会话记录的状态字（P2-8：部分写入、内容不同时，任何地方都不出现“已记录”）
 * 还没发到电脑：待提交 / 正在提交；电脑确认了：没记完 / 内容不同 / 已记录
 */
export function sessionStatus(e: RecordEntry, expectedN?: number): '已保存，待提交' | '正在提交' | '没记完' | '内容不同' | '已记录' {
  if (e.state === 'queued') return '已保存，待提交'
  if (e.state !== 'sent') return '正在提交'
  const c = receiptCheck(e, expectedN)
  return c.partial ? '没记完' : c.differs ? '内容不同' : '已记录'
}

/** 结果可见后才记的（P3-45）：回执的 timing 是“结果可见后”或 late */
const isLate = (e: RecordEntry) => e.state === 'sent' && (e.receipt.timing === 'late' || e.receipt.timing === '结果可见后')

function SessionRow({ e, nameOf, expectedN }: { e: RecordEntry; nameOf: (ticker: string) => string | null; expectedN?: number }) {
  const [open, setOpen] = useState(false)
  const r = e.state === 'sent' ? e.receipt : null
  const at = r ? parseTs(r.recorded_at) : null
  const status = sessionStatus(e, expectedN)
  const title = decisionTitle({ item_id: e.req.item_id, title: '' }, nameOf)
  // 电脑确认了、但合并卡只写进一部分，或者同一个编号内容不同：不能标“已记录”，下面照旧画回执块写明（Judge S6a、问题 10）
  const odd = status === '没记完' || status === '内容不同'
  const late = isLate(e)
  return (
    <div data-testid="session-record" data-state={e.state}>
      <button
        type="button"
        data-testid="session-detail"
        aria-label={`详情：${didText(e.req.did, e.req.fraction)} ${title}`}
        onClick={() => setOpen(true)}
        className="flex min-h-14 w-full items-center gap-2 rounded-r-inner border-l-2 border-accent py-2 pl-3 pr-2 text-left transition-colors hover:bg-muted active:bg-muted"
      >
        <span className="min-w-0 flex-1 text-t4 text-ink">
          <Tag kind="fill" className="mr-1.5">
            {didText(e.req.did, e.req.fraction)}
          </Tag>
          {title ? <WithExample text={title} /> : null}
          {late ? (
            <span className="mt-0.5 block">
              <Tag kind="warn" testId="session-late">
                结果可见后
              </Tag>
            </span>
          ) : null}
        </span>
        <span data-testid="session-tag" className="shrink-0">
          {status === '已记录' ? <Tag>已记录</Tag> : <Tag kind="warn">{odd ? status : '待提交'}</Tag>}
        </span>
        <span aria-hidden className="shrink-0 text-faint">
          <IconChevronRight size={18} />
        </span>
      </button>
      {odd ? (
        <div className="pl-3">
          <ReceiptBlock entry={e} expectedN={expectedN} />
        </div>
      ) : null}
      {open ? (
        <Sheet title="详情" onClose={() => setOpen(false)} testId="session-detail-sheet">
          <p className="m-0" data-testid="session-detail-status">
            你记的：{didText(e.req.did, e.req.fraction)}。状态：{status}。
          </p>
          {late ? <p className="m-0">结果可见后记的，不计入主指标。</p> : null}
          {r ? (
            <>
              <p className="num m-0" data-testid="session-detail-ids">
                序号 {r.seq} · 校验码 {r.hash.slice(0, 8)}
              </p>
              {at ? <p className="num m-0">电脑记下的时间：北京 {beijingMdhm(at)}</p> : null}
              <p className="m-0">同步之后，这条会出现在日志里，序号和校验码相同。</p>
            </>
          ) : (
            <p className="m-0" data-testid="session-detail-ids">
              还没发到电脑，序号和校验码要等电脑记下以后才有。
            </p>
          )}
        </Sheet>
      ) : null}
    </div>
  )
}

/** 按天分组，新的日子在前 */
function groupSession(entries: RecordEntry[], newest: string | null): [string | null, RecordEntry[]][] {
  const m = new Map<string | null, RecordEntry[]>()
  for (const e of entries) {
    const k = sessionDate(e.req.item_id, newest)
    m.set(k, [...(m.get(k) ?? []), e])
  }
  return [...m.entries()].sort((a, b) => ((a[0] ?? '9999') < (b[0] ?? '9999') ? 1 : -1))
}

/** 这次在手机上记的，分到哪一天：编号以日期开头就是那天；否则分到日志里最新的那一天（没有就是 null，写“今天”） */
export function sessionDate(itemId: string, newest: string | null): string | null {
  const m = /^(\d{4}-\d{2}-\d{2}):/.exec(itemId)
  return m ? m[1] : newest
}

/** 只有这次在手机上记的、日志里还没有那一天：另起一张卡 */
function SessionDay({ date, entries, nameOf, expected }: { date: string | null; entries: RecordEntry[]; nameOf: (ticker: string) => string | null; expected: Record<string, number> }) {
  // P2-8：头部也按每条的真实状态写：有待提交写待提交；否则有没记完 / 内容不同就写它；都正常才写已记录
  const st = entries.map((e) => sessionStatus(e, expected[e.req.item_id]))
  const head = st.some((x) => x === '已保存，待提交' || x === '正在提交') ? '待提交' : st.includes('没记完') ? '没记完' : st.includes('内容不同') ? '内容不同' : '已记录'
  return (
    <Card testId="decision-day" data-session-only="1">
      <div className="flex items-center justify-between gap-2" data-testid="day-head">
        <span className="num text-t3 font-medium text-ink">{date ? `${md(date)} ${weekday(date)}` : '今天'}</span>
        <span data-testid="day-summary" className="text-t5 text-sub">
          {entries.length} 条 · {head}
        </span>
      </div>
      <div className="mt-2" data-testid="day-timeline">
        {entries.map((e) => (
          <SessionRow key={e.req.idem} e={e} nameOf={nameOf} expectedN={expected[e.req.item_id]} />
        ))}
      </div>
    </Card>
  )
}

/** 一天一张卡（规格 4.6）：有记录直接列出时间线；没有记录的日子只有一行 */
function DayRow({ day, nameOf, session = [], expected = {} }: { day: DecisionDay; nameOf: (ticker: string) => string | null; session?: RecordEntry[]; expected?: Record<string, number> }) {
  const date = `${md(day.decision_date)} ${weekday(day.decision_date)}`
  const line = `${date} · 待决定 ${day.pending} · 已记录 ${day.recorded} · 结果可见前 ${day.before_visible} · 结果可见后 ${day.late}`
  return (
    <Card testId="decision-day">
      <div className="flex items-center justify-between gap-2" data-testid="day-head">
        <span className="sr-only">{line}</span>
        <span aria-hidden className="num text-t3 font-medium text-ink">
          {date}
        </span>
        <span aria-hidden data-testid="day-summary" className="flex items-center gap-1 text-t5 text-sub">
          {day.recorded === 0 ? '没有记录' : `${day.recorded} 条 · `}
          {day.recorded === 0 ? null : day.late > 0 ? <Tag kind="warn">{day.late} 条结果可见后</Tag> : '按时'}
        </span>
      </div>
      {session.length > 0 || (day.recorded > 0 && day.items.length > 0) ? (
        <div className="mt-2" data-testid="day-timeline">
          {/* 这次在手机上记的排在当天最上面（预登记第 19 节） */}
          {session.map((e) => (
            <SessionRow key={e.req.idem} e={e} nameOf={nameOf} expectedN={expected[e.req.item_id]} />
          ))}
          {day.recorded > 0
            ? day.items.map((it) => <Item key={`${it.seq}-${it.item_id}`} it={it} nameOf={nameOf} />)
            : null}
        </div>
      ) : null}
    </Card>
  )
}

/**
 * 没记上的记录（Judge C3 的 BL-2）：被电脑明确拒绝的，和试了几次没有结果、已经不会自动重发的。
 * 它们加密落地在手机上，重开应用之后还在，直到用户自己点掉。用户确认过的决定不能无声消失。
 */
function ParkedList({ parked, onDismiss, onRetry }: { parked: Parked[]; onDismiss?: (idem: string) => void; onRetry?: (idem: string) => void }) {
  if (parked.length === 0) return null
  return (
    <div data-testid="parked">
      <SecTitle>有 {parked.length} 条没记上</SecTitle>
      {parked.map((p) => {
        const at = parseTs(p.at)
        return (
          <div key={p.req.idem} data-testid="parked-item" data-kind={p.kind} className="mx-gutter mb-3 rounded-card border-1.5 border-err bg-surface p-4 text-t5 text-ink">
            <div className="flex items-center gap-2 text-t4 font-medium text-ink">
              <span aria-hidden className="shrink-0 text-err">
                <IconCross size={18} />
              </span>
              {p.kind === 'rejected' ? '被拒绝' : '不确定是否记上'}
            </div>
            <div className="num mt-1 break-all text-sub">
              <WithExample text={`卡片 ${p.req.item_id}`} />
            </div>
            <div className="mt-0.5">你选的是：{didText(p.req.did, p.req.fraction)}</div>
            <div className="mt-0.5">原因：{shown(p.reason)}</div>
            <div className="num mt-0.5 text-sub">{at ? `北京 ${beijingMdhm(at)}` : p.at}</div>
            <div className="mt-3 flex gap-2">
              {p.kind === 'stuck' && onRetry ? (
                <Button variant="secondary" data-testid="parked-retry" onClick={() => onRetry(p.req.idem)}>
                  重发
                </Button>
              ) : null}
              {onDismiss ? (
                <Button variant="secondary" data-testid="parked-dismiss" onClick={() => onDismiss(p.req.idem)}>
                  清除
                </Button>
              ) : null}
            </div>
          </div>
        )
      })}
      <p className="mx-gutter mb-3 mt-0 px-1 text-t5 text-sub">
        这些记录没有写进账本。要补记，回到今日页重新记一条（时刻以电脑收到为准）。{parked.some((p) => p.kind === 'stuck') ? '"不确定是否记上"的可以先重发：如果其实已经记上了，电脑不会多记。' : ''}
      </p>
    </div>
  )
}

export function Decisions({
  bundle,
  clock,
  sync,
  localZone,
  secure,
  gate,
  records,
  parked = [],
  expected = {},
  onDismissParked,
  onRetryParked,
}: {
  bundle: Bundle
  clock: Clock
  sync: SyncState
  localZone?: string
  secure: SecureState
  /** 门没过时的"需要解锁"块（带"再试一次"），由外壳给 */
  gate?: ReactNode
  /** 这次打开应用之后记下的，暂时不在同步下来的内容里 */
  records: Records
  /** 没记上的记录：被拒的和不确定的。落地在手机上，用户点掉才没 */
  parked?: Parked[]
  /** 合并卡应有的条数，按卡片编号。用来判断是不是只记上了一部分（只记上一部分的不标“已记录”） */
  expected?: Record<string, number>
  onDismissParked?: (idem: string) => void
  onRetryParked?: (idem: string) => void
}) {
  const [dayFilter, setDayFilter] = useState<'all' | 'recorded' | 'late'>('all')
  const doc = load<UsersDecisions>(bundle, clock, 'me', 'decisions.json', vUsersDecisions)
  const names = stockIndex(bundle)
  const nameOf = (t: string) => names.get(t)?.name ?? null
  // 被拒的和不确定的在上面那一块单列，这里不重复
  const session = Object.values(records)
    .flat()
    .filter((e) => e.state !== 'rejected' && e.state !== 'stuck')

  if (secure !== 'ok') {
    return (
      <div data-testid="decisions" data-view="hidden">
        <PageBanner own={[offlineSpec(sync, localZone)]} />
        <div data-testid="secure-hidden">
          {gate ?? (
            <Card>
              <div className="text-t3 font-medium text-ink">需要解锁</div>
              <p className="mb-0 mt-1 text-t4 text-sub">{secure === 'pending' ? '正在确认可以显示个人内容。' : '用指纹或锁屏密码确认后显示。'}</p>
            </Card>
          )}
        </div>
      </div>
    )
  }

  return (
    <div data-testid="decisions" data-view={doc.view.kind}>
      <DocView
        doc={doc}
        sync={sync}
        localZone={localZone}
        foot=" · 这一页不能截图"
        raw={(d) => [d.summary_note, d.mode ? `来源：${d.mode}` : null].filter((x): x is string => Boolean(x))}
        head={
          <>
            <ParkedList parked={parked} onDismiss={onDismissParked} onRetry={onRetryParked} />
            {/* 日志读不出来时，这次在手机上记的照样列出（预登记第 19 节） */}
            {doc.data === null ? groupSession(session, null).map(([date, es]) => <SessionDay key={date ?? 'today'} date={date} entries={es} nameOf={nameOf} expected={expected} />) : null}
          </>
        }
      >
        {(d) => (
          <>
            {d.incomplete_batches > 0 ? (
              <Bar tone="amber" testId="decisions-incomplete">
                有 {d.incomplete_batches} 批记录只记上了一部分，会自动补完。已经记上的各算一条，列在下面。
              </Bar>
            ) : null}
            {d.voided_batches.n > 0 ? (
              <Bar tone="fix" testId="decisions-voided">
                已作废 {d.voided_batches.n} 批，共 {d.voided_batches.n_actions} 条。作废的不算数，不列在下面。
              </Bar>
            ) : null}
            {(() => {
              // P3-46：已经同步进日志的（回执序号等于日志条目的序号）以日志为准，会话那条不再画
              const logged = new Set(d.days.flatMap((x) => x.items.map((it) => it.seq)))
              // 只记上一部分、或内容不同的那条照样画：日志里看不出“没记完”，这句提醒不能跟着去掉（Judge S6a、问题 10）
              const fresh = session.filter((e) => !(e.state === 'sent' && logged.has(e.receipt.seq) && sessionStatus(e, expected[e.req.item_id]) === '已记录'))
              const groups = groupSession(fresh, d.days[0]?.decision_date ?? null)
              const known = new Set(d.days.map((x) => x.decision_date))
              const extra = groups.filter(([date]) => date === null || !known.has(date))
              const byDate = new Map(groups.filter(([date]) => date !== null && known.has(date)) as [string, RecordEntry[]][])
              const recordedDays = d.days.filter((day) => day.recorded > 0 || (byDate.get(day.decision_date)?.length ?? 0) > 0)
              const lateDays = d.days.filter((day) => day.late > 0 || (byDate.get(day.decision_date)?.some(isLate) ?? false))
              const lateExtra = extra.filter(([, es]) => es.some(isLate))
              const shownDays = dayFilter === 'recorded' ? recordedDays : dayFilter === 'late' ? lateDays : d.days
              const shownExtra = dayFilter === 'late' ? lateExtra : extra
              const totalCount = d.days.length + extra.length
              const showFilters = totalCount > 0
              const filterChips: { id: 'all' | 'recorded' | 'late'; text: string }[] = [
                { id: 'all', text: `全部 ${totalCount}` },
                { id: 'recorded', text: `有记录 ${recordedDays.length + extra.length}` },
                { id: 'late', text: `结果可见后 ${lateDays.length + lateExtra.length}` },
              ]
              return (
                <>
                  {showFilters ? (
                    <div data-testid="dec-filter" className="mx-gutter mb-2.5 flex flex-wrap gap-1.5">
                      {filterChips.map((c) => (
                        <button
                          key={c.id}
                          type="button"
                          aria-pressed={c.id === dayFilter}
                          data-filter={c.id}
                          onClick={() => setDayFilter(c.id)}
                          className={`press min-h-11 rounded-seg border px-3 text-t5 transition-colors ${c.id === dayFilter ? 'border-accent bg-accent-soft font-medium text-accent' : 'border-line bg-surface text-sub hover:bg-muted'}`}
                        >
                          {c.text}
                        </button>
                      ))}
                    </div>
                  ) : null}
                  {shownExtra.map(([date, es]) => (
                    <SessionDay key={date ?? 'today'} date={date} entries={es} nameOf={nameOf} expected={expected} />
                  ))}
                  {d.days.length === 0 && extra.length === 0 ? (
                    <Empty title="这段时间没有记录" />
                  ) : shownDays.length === 0 && shownExtra.length === 0 ? (
                    <Empty title={dayFilter === 'late' ? '没有结果可见后记的记录' : '没有有记录的日子'} testId="dec-filter-empty">
                      <button
                        type="button"
                        data-testid="dec-filter-reset"
                        onClick={() => setDayFilter('all')}
                        className="press mt-3 min-h-11 min-w-11 rounded-btn border border-axis bg-surface px-4 text-t5 text-ink"
                      >
                        显示全部
                      </button>
                    </Empty>
                  ) : (
                    shownDays.map((day) => <DayRow key={day.decision_date} day={day} nameOf={nameOf} session={byDate.get(day.decision_date)} expected={expected} />)
                  )}
                </>
              )
            })()}
            <SecTitle>
              <span data-testid="decisions-window">最近 {d.window.trading_days} 个交易日</span>
            </SecTitle>
          </>
        )}
      </DocView>
    </div>
  )
}
