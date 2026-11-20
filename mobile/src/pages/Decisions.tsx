import { useState, type ReactNode } from 'react'
import type { DecisionDay, DecisionItem, SyncState, UsersDecisions } from '../contract/types'
import { vUsersDecisions } from '../contract/validate'
import { IconChevronRight, IconCross } from '../components/icons'
import { Card, DocView, SecTitle } from '../components/layout'
import { FALSIFY_OPTIONS } from '../components/RecordSheet'
import { ReceiptBlock, didText } from '../components/TodayCard'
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
        className="flex min-h-14 w-full items-center gap-2 border-l-2 border-line py-2 pl-3 text-left"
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
 * 刚在手机上记的一条（P3-8）：卡片照旧只写状态（规格 4.14.1），序号和校验码收进“详情”弹层，
 * 好和电脑那边对上。弹层是用户的话（D21），不标 data-raw。还没发到电脑的，没有序号和校验码，照实说。
 */
function SessionRecord({ e, expectedN }: { e: RecordEntry; expectedN?: number }) {
  const [open, setOpen] = useState(false)
  const r = e.state === 'sent' ? e.receipt : null
  const at = r ? parseTs(r.recorded_at) : null
  const status = e.state === 'sent' ? '已记录' : e.state === 'queued' ? '已保存，待提交' : '正在提交'
  return (
    <div data-testid="session-record" className="relative">
      <ReceiptBlock entry={e} expectedN={expectedN} />
      <div className="flex justify-end">
        <Button variant="text" data-testid="session-detail" aria-label="详情" onClick={() => setOpen(true)} className="-mb-2 -mr-2">
          详情
        </Button>
      </div>
      {open ? (
        <Sheet title="详情" onClose={() => setOpen(false)} testId="session-detail-sheet">
          <p className="m-0">你记的：{didText(e.req.did, e.req.fraction)}。状态：{status}。</p>
          {r ? (
            <>
              <p className="num m-0" data-testid="session-detail-ids">
                序号 {r.seq} · 校验码 {r.hash.slice(0, 8)}
              </p>
              {at ? <p className="num m-0">电脑记下的时间：北京 {beijingMdhm(at)}</p> : null}
              <p className="m-0">同步之后，这条会出现在下面的日志里，序号和校验码相同。</p>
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

/** 一天一张卡（规格 4.6）：有记录直接列出时间线；没有记录的日子只有一行 */
function DayRow({ day, nameOf }: { day: DecisionDay; nameOf: (ticker: string) => string | null }) {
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
      {day.recorded > 0 && day.items.length > 0 ? (
        <div className="mt-2" data-testid="day-timeline">
          {day.items.map((it) => (
            <Item key={`${it.seq}-${it.item_id}`} it={it} nameOf={nameOf} />
          ))}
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
  /** 合并卡应有的条数，按卡片编号。用来判断是不是只记上了一部分 */
  expected?: Record<string, number>
  onDismissParked?: (idem: string) => void
  onRetryParked?: (idem: string) => void
}) {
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
            {session.length > 0 ? (
              <>
                <SecTitle>刚在手机上记的</SecTitle>
                <Card testId="session-records">
                  <div className="-mt-2.5">
                    {session.map((e) => (
                      <SessionRecord key={e.req.idem} e={e} expectedN={expected[e.req.item_id]} />
                    ))}
                  </div>
                </Card>
              </>
            ) : null}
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
            {d.days.length === 0 ? <Empty title="这段时间没有记录" /> : d.days.map((day) => <DayRow key={day.decision_date} day={day} nameOf={nameOf} />)}
            <SecTitle>
              <span data-testid="decisions-window">最近 {d.window.trading_days} 个交易日</span>
            </SecTitle>
          </>
        )}
      </DocView>
    </div>
  )
}
