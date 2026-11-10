import { useState, type ReactNode } from 'react'
import type { Card, Did, Envelope, SyncState, TodayData } from '../contract/types'
import { deriveViewState, showsContent } from '../contract/viewState'
import type { Draft } from '../components/RecordSheet'
import { RecordSheet } from '../components/RecordSheet'
import { SECTION_NAME, TodayCard } from '../components/TodayCard'
import { Bar, Dot, EmptyState, ErrorState, OfflineBar, SectionStateRow, StaleBar, StatusPill, StatusTag } from '../components/status'
import type { Records } from '../data/recorder'
import { dualHm, hm, md, mdhm, parseTs, remainText, weekday } from '../util/time'

const MAX_CARDS = 5

function Top({
  data,
  now,
  sync,
  stale,
  localZone,
}: {
  data: TodayData
  now: Date
  sync: SyncState
  stale: boolean
  localZone?: string
}) {
  const visibleAt = parseTs(data.result_visible_at)
  const readyAt = parseTs(data.system.artifacts_ready_at)
  const remain = visibleAt ? remainText(visibleAt, now) : null
  // 晚到时写的是产物到齐那一刻离结果可见还有多久，不随现在的时刻变化
  const readyGap = visibleAt && readyAt ? remainText(visibleAt, readyAt) : null
  const lastSync = parseTs(sync.last_sync_at)
  const sys = data.system

  return (
    <div className="border-b border-line px-[14px] pb-2.5 pt-[14px]" data-testid="today-top">
      <h3 className="m-0 text-base font-semibold">
        决策日 {md(data.decision_date)}（{weekday(data.decision_date)}）
      </h3>
      {stale ? (
        <div className="mt-0.5 text-[12.5px] text-sub">
          <Dot tone="amber" />
          机器最后联系：{lastSync ? mdhm(lastSync, localZone) : '没有记录'}
        </div>
      ) : (
        <>
          <div className="mt-0.5 text-[12.5px] text-sub">
            {data.next_trade_date ? `下一交易日 ${md(data.next_trade_date)}` : '下一交易日未知'}
            {visibleAt ? (remain ? ` · 距结果可见 ${remain}` : ' · 结果已经可见') : ''}
            {visibleAt ? (
              <>
                <br />
                {dualHm(visibleAt, localZone)}
              </>
            ) : null}
          </div>
          <div className="mt-0.5 text-[12.5px] text-sub">
            <Dot tone={sys.late || readyAt === null ? 'amber' : 'ok'} />
            {readyAt === null
              ? '产物还没有到齐'
              : sys.late
                ? `产物 ${hm(readyAt, localZone)} 才到${readyGap ? `（到齐时距结果可见 ${readyGap}）` : '（到齐时结果已经可见）'}`
                : `产物 ${hm(readyAt, localZone)} 到齐`}
            {' · '}冻结 {sys.frozen_sections}/{sys.total_sections} 段 · {sys.freeze_state}
          </div>
        </>
      )}
    </div>
  )
}

function Row({ children }: { children: ReactNode }) {
  return <div className="flex justify-between gap-2.5 border-b border-line px-[14px] py-[9px] text-[13px]">{children}</div>
}

function SecTitle({ children }: { children: ReactNode }) {
  return <div className="px-[14px] pb-1 pt-3 text-xs tracking-wider text-sub">{children}</div>
}

export function Today({
  envelope,
  sync,
  now,
  localZone,
  records,
  onCommit,
  onSeen,
  undoWindowMs,
}: {
  /** null 表示手机上还没有同步到任何内容 */
  envelope: Envelope<TodayData> | null
  sync: SyncState
  now: Date
  localZone?: string
  records: Records
  onCommit: (card: Card, draft: Draft) => void
  onSeen?: (card: Card) => void
  undoWindowMs?: number
}) {
  const [picking, setPicking] = useState<{ card: Card; did: Did } | null>(null)
  const [showMore, setShowMore] = useState(false)
  const view = deriveViewState(envelope)
  const data = envelope && showsContent(view) ? envelope.data : null

  // 失败、缺失、未知：不显示任何旧内容。
  if (view.kind === 'failed' || view.kind === 'missing' || view.kind === 'unknown' || data === null) {
    const kind = view.kind === 'failed' || view.kind === 'missing' || view.kind === 'unknown' ? view.kind : 'missing'
    const reason = 'reason' in view && view.reason ? view.reason : '没有内容'
    const failure = view.kind === 'failed' ? (envelope?.data?.failure ?? null) : null
    const lastSync = parseTs(sync.last_sync_at)
    return (
      <div data-testid="today" data-view={kind}>
        <OfflineBar sync={sync} localZone={localZone} />
        <div className="border-b border-line px-[14px] pb-2.5 pt-[14px]">
          <h3 className="m-0 text-base font-semibold">
            {envelope?.expected_as_of ? `${md(envelope.expected_as_of)}（${weekday(envelope.expected_as_of)}）` : '今日'}
          </h3>
          <div className="mt-0.5 text-[12.5px] text-sub">
            <Dot tone={kind === 'failed' ? 'bad' : kind === 'missing' ? 'amber' : 'grey'} />
            {reason}
          </div>
        </div>
        <ErrorState kind={kind} reason={reason} detail={failure ? `原文：${failure.raw}` : null}>
          {failure?.runbook ? <p className="my-0.5 text-[12.5px] text-accent">{failure.runbook} ›</p> : null}
          <p className="my-0.5 text-xs text-sub">这里没有执行按钮。补跑要在电脑上做。</p>
        </ErrorState>
        {failure?.last_success ? (
          <Row>
            <span>上一次成功</span>
            <span className="shrink-0 text-right text-sub">{failure.last_success}</span>
          </Row>
        ) : null}
        <Row>
          <span>手机上次同步</span>
          <span className="shrink-0 text-right text-sub">{lastSync ? mdhm(lastSync, localZone) : '没有记录'}</span>
        </Row>
        {envelope?.notes.map((n) => (
          <Bar key={n} tone="fix">
            {n}
          </Bar>
        ))}
      </div>
    )
  }

  const stale = view.kind === 'stale'
  const offline = !sync.online
  const cards = data.cards
  const shown = showMore ? cards : cards.slice(0, MAX_CARDS)
  const badSections = data.sections.filter((s) => s.status !== 'ok')

  return (
    <div data-testid="today" data-view={view.kind}>
      {stale ? <StaleBar asOf={view.asOf} expected={view.expected} reason={view.reason} /> : null}
      <OfflineBar sync={sync} localZone={localZone} />
      <Top data={data} now={now} sync={sync} stale={stale} localZone={localZone} />
      {offline && !stale ? (
        <div className="px-[14px] pt-1 text-[12.5px] text-sub">
          以下是 {parseTs(sync.last_sync_at) ? mdhm(parseTs(sync.last_sync_at)!, localZone) : '更早'} 同步的内容
        </div>
      ) : null}
      {view.kind === 'insufficient' ? (
        <Bar tone="fix">
          <StatusTag status="insufficient" /> {view.reason}
        </Bar>
      ) : null}
      {envelope!.notes.map((n) => (
        <Bar key={n} tone={data.system.late ? 'amber' : 'fix'}>
          {n}
        </Bar>
      ))}

      {cards.length === 0 ? (
        <EmptyState
          title={stale ? `${md(data.decision_date)} 没有待决定项` : '今天没有需要你做的事'}
          lead={
            stale
              ? '这是旧日期的内容。今天的情况还不知道。'
              : badSections.length === 0 && !data.system.late
                ? '系统正常，以下是原因：'
                : '以下是原因。有一部分内容不完整，见下方。'
          }
          reasons={data.empty_reasons}
        />
      ) : (
        <>
          <SecTitle>
            {stale ? `${md(data.decision_date)} 的待决定项（不是今天的）` : `需要你决定（${cards.length}）`}
          </SecTitle>
          {shown.map((c) => (
            <TodayCard
              key={c.item_id}
              card={c}
              now={now}
              stale={stale}
              offline={offline}
              localZone={localZone}
              entries={records[c.item_id] ?? []}
              onPick={(card, did) => setPicking({ card, did })}
              onSeen={stale ? undefined : onSeen}
            />
          ))}
          {cards.length > MAX_CARDS && !showMore ? (
            <button type="button" className="mx-[14px] my-1 text-[12.5px] text-accent" onClick={() => setShowMore(true)}>
              更多 {cards.length - MAX_CARDS} 项 ›
            </button>
          ) : null}
        </>
      )}

      {badSections.map((s) => (
        <SectionStateRow key={s.section} name={SECTION_NAME[s.section]} status={s.status} reason={s.reason} />
      ))}

      {data.no_action.length > 0 ? (
        <>
          <SecTitle>不需要你做的</SecTitle>
          {data.no_action.map((r) => (
            <Row key={r.text}>
              <span>
                {r.text}
                {r.hint ? <span className="text-xs text-sub">（{r.hint}）</span> : null}
              </span>
              <span className="shrink-0 text-sub">›</span>
            </Row>
          ))}
        </>
      ) : null}

      {data.regime || data.review ? <SecTitle>其他</SecTitle> : null}
      {data.regime ? (
        <Row>
          <span>
            态势：{data.regime.text ?? '没有内容'}{' '}
            {data.regime.labels.map((l) => (
              <StatusPill key={l} text={l} />
            ))}
            <StatusTag status={data.regime.status} asOf={data.regime.status === 'stale' ? md(envelope!.as_of) : null} reason={data.regime.reason} />
          </span>
          <span className="shrink-0 text-sub">›</span>
        </Row>
      ) : null}
      {data.review ? (
        <Row>
          <span>{data.review.text}</span>
          <span className="shrink-0 text-sub">›</span>
        </Row>
      ) : null}

      <Bar tone="fix">
        {stale ? '这是旧内容。等家里的电脑完成下一次生产后才会更新。' : '今天的内容到此为止。下次更新在下一个交易日早上。'}
        <span className="block text-[11px]">
          数据日 {md(envelope!.as_of)} · 来源：{envelope!.source}
        </span>
      </Bar>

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
