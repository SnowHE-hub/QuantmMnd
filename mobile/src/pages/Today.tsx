import { useState, type ReactNode } from 'react'
import type { Did, SyncState } from '../contract/types'
import type { Draft } from '../components/RecordSheet'
import { RecordSheet } from '../components/RecordSheet'
import { TodayCard, type StockFocus } from '../components/TodayCard'
import { Bar, Dot, EmptyState, ErrorState, OfflineBar, SectionStateRow, StaleBar, StatusPill, StatusTag } from '../components/status'
import { Group, SourceFoot } from '../components/layout'
import { EyeButton, Money } from '../components/money'
import { ExampleTag } from '../components/stock'
import { IconAlert, IconCheck, IconChevronRight, IconClock } from '../components/icons'
import type { Records } from '../data/recorder'
import type { TodayModel, UiCard } from '../data/today'
import type { SecureState } from '../native/privacyScreen'
import { dualHm, hm, md, mdhm, parseTs, remainText, weekday } from '../util/time'

const MAX_CARDS = 5

function Row({ children }: { children: ReactNode }) {
  return <div className="flex items-center justify-between gap-3 border-b border-line px-4 py-3 text-body last:border-b-0">{children}</div>
}

function SecTitle({ children }: { children: ReactNode }) {
  return <div className="px-gutter pb-1 pt-5 text-section text-ink">{children}</div>
}

function lastContact(sync: SyncState, localZone?: string): string {
  const at = parseTs(sync.last_sync_at)
  return at ? `本地 ${mdhm(at, localZone)}` : '没有记录'
}

/**
 * 顶部"今天"概览卡（C10）：决策日、距结果可见的倒计时、产物是否到齐、待决定几条。
 * 关键数字放大；文字和 C9 以前的顶栏逐字相同（测试按原句查）。
 */
function Top({ model, now, sync, stale, localZone, pending, amount }: { model: TodayModel; now: Date; sync: SyncState; stale: boolean; localZone?: string; pending: number; amount?: TodayAmount }) {
  const f = model.frame!
  const visibleAt = parseTs(f.result_visible_at)
  const readyAt = parseTs(f.updated_at)
  const remain = visibleAt ? remainText(visibleAt, now) : null
  // 晚到时写的是产物到齐那一刻离结果可见还有多久，不随现在的时刻变化
  const readyGap = visibleAt && readyAt ? remainText(visibleAt, readyAt) : null
  const late = model.late
  // 到齐时离结果可见不到一小时才把这个间隔写出来，免得平时顶栏太长。这只是显示上的取舍，不是"晚到"的判定。
  const tight = visibleAt !== null && readyAt !== null && visibleAt.getTime() - readyAt.getTime() < 3600000
  const fz = model.freeze

  const arrivedOk = !late && readyAt !== null
  return (
    <div className="mx-gutter mt-3 rounded-card bg-surface p-4 shadow-card" data-testid="today-top">
      <div className="text-caption font-medium text-sub">今天</div>
      <h3 className="m-0 mt-0.5 text-title text-ink">
        决策日 {md(f.decision_date)}（{weekday(f.decision_date)}）
      </h3>
      {stale ? (
        <div className="mt-2 flex items-center rounded-inner bg-amber-soft px-3 py-2 text-caption text-ink">
          <Dot tone="amber" />
          机器最后联系：{lastContact(sync, localZone)}
        </div>
      ) : (
        <>
          <div className="mt-1 text-caption text-sub">
            下一交易日 {md(f.next_session)}
            {visibleAt && !remain ? ' · 结果已经可见' : ''}
          </div>
          <div className="mt-3 grid grid-cols-[1fr_auto] gap-2.5">
            <div className="rounded-inner bg-raised px-3.5 py-3" data-testid="today-countdown">
              <div className="flex items-center gap-1 text-caption text-sub">
                <IconClock size={14} />
                {visibleAt && remain ? <span>{'距结果可见 '}</span> : <span>结果可见</span>}
              </div>
              <div className="num mt-0.5 text-[24px] font-bold leading-8 text-ink">{visibleAt ? (remain ?? '已经可见') : '—'}</div>
              {visibleAt ? <div className="num mt-0.5 text-micro text-sub">{dualHm(visibleAt, localZone)}</div> : null}
            </div>
            <div className="min-w-[88px] rounded-inner bg-muted px-3.5 py-3 text-center" data-testid="today-pending">
              <div className="text-caption text-sub">待决定</div>
              <div className="num mt-0.5 text-[24px] font-bold leading-8 text-ink">{pending}</div>
              <div className="text-micro text-sub">条</div>
            </div>
          </div>
          <div className="mt-3 flex items-start gap-1.5 text-caption text-sub">
            <span className={`mt-px shrink-0 ${arrivedOk ? 'text-accent' : 'text-amber-mark'}`}>{arrivedOk ? <IconCheck size={15} strokeWidth={2.4} /> : <IconAlert size={15} />}</span>
            <span>
              {readyAt === null
                ? '产物到齐的时刻读不出来'
                : `产物 ${hm(readyAt, localZone)} 到齐${!readyGap ? '（到齐时结果已经可见）' : tight ? `（到齐时距结果可见 ${readyGap}）` : ''}`}
              {fz ? ` · 冻结 ${fz.frozen}/${fz.total} 段 · ${fz.state}` : ''}
            </span>
          </div>
        </>
      )}
      {amount ? (
        // C12（裁决补充 D3'）：今日页只放一处金额：持仓总市值，一行小字，旁边是"眼睛"。D16：缺省是 ****
        <div data-testid="today-amount" className="mt-2 flex items-center justify-between gap-2 border-t border-line pt-2 text-caption text-sub">
          <span>
            持仓总市值 <Money value={amount.total} hidden={amount.hidden || amount.masked === true} testId="today-amount-value" /> 元
            <ExampleTag />
          </span>
          <EyeButton hidden={amount.hidden} onToggle={amount.onToggle} />
        </div>
      ) : null}
    </div>
  )
}

/** C12：今日页那一处总市值。只在金额已经和比例版对上时给；D16 起缺省隐藏。显示着而个人内容的两道门还没过时，Today 自己把它盖成 ****（masked） */
export interface TodayAmount {
  total: string | null
  /** 眼睛的状态。D16：今日页缺省是隐藏 */
  hidden: boolean
  onToggle: () => void
  /** 个人内容的两道门还没过：金额位置画 ****，眼睛照常可点（点了就藏回去） */
  masked?: boolean
}

export function Today({
  model,
  sync,
  now,
  localZone,
  records,
  secure,
  onCommit,
  onSeen,
  undoWindowMs,
  onOpenStock,
  amount,
}: {
  model: TodayModel
  sync: SyncState
  now: Date
  localZone?: string
  records: Records
  /** 个人内容的两道门（禁止截图已确认打开、已通过指纹或锁屏密码确认）是否都过了。没过时个人持仓卡不画出来 */
  secure: SecureState
  onCommit: (card: UiCard, draft: Draft) => void
  onSeen?: (card: UiCard) => void
  undoWindowMs?: number
  /** C11：从卡片进入个股详情 */
  /** personal：从个人持仓卡进来（个股详情保持禁止截图） */
  onOpenStock?: (ticker: string, focus: StockFocus, personal?: boolean) => void
  /** C12：持仓总市值（没有就不画） */
  amount?: TodayAmount
}) {
  const [picking, setPicking] = useState<{ card: UiCard; did: Did } | null>(null)
  const [showMore, setShowMore] = useState(false)
  const view = model.view

  // 失败、缺失、未知：不显示任何旧内容。
  if (view.kind === 'failed' || view.kind === 'missing' || view.kind === 'unknown' || model.frame === null) {
    const kind = view.kind === 'failed' || view.kind === 'missing' || view.kind === 'unknown' ? view.kind : 'missing'
    const reason = 'reason' in view && view.reason ? view.reason : '没有内容'
    const failure = model.failure
    return (
      <div data-testid="today" data-view={kind}>
        <OfflineBar sync={sync} localZone={localZone} />
        <div className="px-gutter pb-1 pt-4">
          <div className="text-caption font-medium text-sub">今天</div>
          <h3 className="m-0 mt-0.5 text-title text-ink">{model.headDate ? `${md(model.headDate)}（${weekday(model.headDate)}）` : '今日'}</h3>
          <div className="mt-1 flex items-center text-caption text-sub">
            <Dot tone={kind === 'failed' ? 'strong' : kind === 'missing' ? 'amber' : 'grey'} />
            {reason}
          </div>
        </div>
        <ErrorState kind={kind} reason={reason} barText="今天没有可记录项。不显示旧内容。" detail={failure?.raw ? `机器上的原话：${failure.raw}` : null}>
          {failure?.expectedDay ? <p className="my-0.5 text-caption text-sub">应到的那一天 {failure.expectedDay}</p> : null}
          {failure?.lastSuccess ? <p className="my-0.5 text-caption text-sub">上一次完成的数据日：{md(failure.lastSuccess)}</p> : null}
          <p className="my-0.5 text-caption text-sub">这里没有执行按钮。补跑要在电脑上做。</p>
        </ErrorState>
        <Group>
          <Row>
            <span>手机上次同步</span>
            <span className="shrink-0 text-right text-sub">{lastContact(sync, localZone)}</span>
          </Row>
        </Group>
        {model.notes.map((n) => (
          <Bar key={n} tone="fix">
            {n}
          </Bar>
        ))}
      </div>
    )
  }

  const stale = view.kind === 'stale'
  const offline = !sync.online
  // 禁止截图没有确认打开时，个人持仓卡不画出来。
  const hidden = secure === 'ok' ? 0 : model.cards.filter((c) => c.section === 'personal_diagnosis').length
  const cards = secure === 'ok' ? model.cards : model.cards.filter((c) => c.section !== 'personal_diagnosis')
  const shown = showMore ? cards : cards.slice(0, MAX_CARDS)
  const f = model.frame
  const incomplete = model.sectionRows.length > 0

  return (
    <div data-testid="today" data-view={view.kind}>
      {stale ? <StaleBar asOf={view.asOf} expected={view.expected} reason={view.reason} /> : null}
      <OfflineBar sync={sync} localZone={localZone} />
      <Top model={model} now={now} sync={sync} stale={stale} localZone={localZone} pending={cards.length} amount={amount === undefined || secure === 'ok' ? amount : { ...amount, masked: true }} />
      {offline && !stale ? <div className="px-gutter pt-2 text-caption text-sub">以下是 {lastContact(sync, localZone)} 同步的内容</div> : null}
      {view.kind === 'insufficient' ? (
        <Bar tone="fix">
          <StatusTag status="insufficient" /> {view.reason}
        </Bar>
      ) : null}
      {'pending' in view && view.pending ? (
        <Bar tone="fix" testId="pending-bar">
          {md(view.pending.expected)} 的数据还没到，应在 本地 {mdhm(view.pending.dueAt, localZone)} 前到齐。以下是 {md(model.asOf)} 的内容。
        </Bar>
      ) : null}
      {model.late ? <Bar tone="amber" title="产物晚到">产物在结果可见之后才到。现在的记录都会标为结果可见后，1 日结果要打折。</Bar> : null}
      {model.notes.map((n) => (
        <Bar key={n} tone="fix">
          {n}
        </Bar>
      ))}
      {hidden > 0 ? (
        <Bar tone="amber" testId="secure-hidden" title="个人内容已隐藏">
          {secure === 'pending' ? '正在确认可以显示个人内容，' : ''}
          {hidden} 张个人持仓卡没有显示。
        </Bar>
      ) : null}

      {cards.length === 0 ? (
        <EmptyState
          title={stale ? `${md(f.decision_date)} 没有待决定项` : '今天没有需要你做的事'}
          lead={stale ? '这是旧日期的内容。今天的情况还不知道。' : incomplete ? '以下是原因。有一部分内容不完整，见下方。' : '系统正常，以下是原因：'}
          reasons={model.emptyReasons}
        />
      ) : (
        <>
          <SecTitle>{stale ? `${md(f.decision_date)} 的待决定项（不是今天的）` : `需要你决定（${cards.length}）`}</SecTitle>
          {shown.map((c) => (
            <TodayCard
              key={c.item_id}
              card={c}
              now={now}
              stale={stale || c.docStale}
              offline={offline}
              localZone={localZone}
              entries={records[c.item_id] ?? []}
              onPick={(card, did) => setPicking({ card, did })}
              onSeen={stale || c.docStale ? undefined : onSeen}
              onOpenStock={onOpenStock}
            />
          ))}
          {cards.length > MAX_CARDS && !showMore ? (
            <button type="button" className="mx-gutter my-1 min-h-11 w-[calc(100%-32px)] rounded-btn bg-surface py-2.5 text-body font-medium text-accent shadow-card" onClick={() => setShowMore(true)}>
              更多 {cards.length - MAX_CARDS} 项 ›
            </button>
          ) : null}
        </>
      )}

      {model.sectionRows.map((s) => (
        <SectionStateRow key={s.name} name={s.name} status={s.status} reason={s.reason} unfrozen={s.unfrozen} />
      ))}

      {model.noAction.length > 0 ? (
        <>
          <SecTitle>不需要你做的</SecTitle>
          <Group>
            {model.noAction.map((r) => (
              <Row key={r.text}>
                <span>
                  {r.text}
                  {r.hint ? <span className="text-caption text-sub">（{r.hint}）</span> : null}
                </span>
                <span className="shrink-0 text-faint" aria-hidden>
                  <IconChevronRight size={16} />
                </span>
              </Row>
            ))}
          </Group>
        </>
      ) : null}

      {model.regime ? (
        <>
          <SecTitle>其他</SecTitle>
          <Group>
            <Row>
              <span>
                态势：{model.regime.text}{' '}
                {model.regime.labels.map((l) => (
                  <StatusPill key={l} text={l} />
                ))}
                <StatusTag status={model.regime.status} asOf={model.regime.asOf ? md(model.regime.asOf) : null} reason={model.regime.reason} />
              </span>
              <span className="shrink-0 text-faint" aria-hidden>
                <IconChevronRight size={16} />
              </span>
            </Row>
          </Group>
        </>
      ) : null}

      <SourceFoot>
        {stale ? '这是旧内容。等家里的电脑完成下一次生产后才会更新。' : '今天的内容到此为止。下次更新在下一个交易日早上。'}
        <span className="block">
          数据日 {md(model.asOf)} · 来源：{model.source ?? '没有写明'}
        </span>
      </SourceFoot>

      {picking ? (
        <RecordSheet
          card={picking.card}
          did={picking.did}
          offline={offline}
          windowMs={undoWindowMs}
          onCancel={() => setPicking(null)}
          onCommit={(draft) => {
            const card = picking.card
            setPicking(null)
            onCommit(card, draft)
          }}
        />
      ) : null}
    </div>
  )
}
