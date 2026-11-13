import { useState, type ReactNode } from 'react'
import type { Did, SyncState } from '../contract/types'
import type { Draft } from '../components/RecordSheet'
import { RecordSheet } from '../components/RecordSheet'
import { TodayCard } from '../components/TodayCard'
import { Bar, Dot, EmptyState, ErrorState, OfflineBar, SectionStateRow, StaleBar, StatusPill, StatusTag } from '../components/status'
import type { Records } from '../data/recorder'
import type { TodayModel, UiCard } from '../data/today'
import type { SecureState } from '../native/privacyScreen'
import { dualHm, hm, md, mdhm, parseTs, remainText, weekday } from '../util/time'

const MAX_CARDS = 5

function Row({ children }: { children: ReactNode }) {
  return <div className="flex justify-between gap-2.5 border-b border-line px-[14px] py-[9px] text-[13px]">{children}</div>
}

function SecTitle({ children }: { children: ReactNode }) {
  return <div className="px-[14px] pb-1 pt-3 text-xs tracking-wider text-sub">{children}</div>
}

function lastContact(sync: SyncState, localZone?: string): string {
  const at = parseTs(sync.last_sync_at)
  return at ? `本地 ${mdhm(at, localZone)}` : '没有记录'
}

function Top({ model, now, sync, stale, localZone }: { model: TodayModel; now: Date; sync: SyncState; stale: boolean; localZone?: string }) {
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

  return (
    <div className="border-b border-line px-[14px] pb-2.5 pt-[14px]" data-testid="today-top">
      <h3 className="m-0 text-base font-semibold">
        决策日 {md(f.decision_date)}（{weekday(f.decision_date)}）
      </h3>
      {stale ? (
        <div className="mt-0.5 text-[12.5px] text-sub">
          <Dot tone="amber" />
          机器最后联系：{lastContact(sync, localZone)}
        </div>
      ) : (
        <>
          <div className="mt-0.5 text-[12.5px] text-sub">
            下一交易日 {md(f.next_session)}
            {visibleAt ? (remain ? ` · 距结果可见 ${remain}` : ' · 结果已经可见') : ''}
            {visibleAt ? (
              <>
                <br />
                {dualHm(visibleAt, localZone)}
              </>
            ) : null}
          </div>
          <div className="mt-0.5 text-[12.5px] text-sub">
            <Dot tone={late || readyAt === null ? 'amber' : 'normal'} />
            {readyAt === null
              ? '产物到齐的时刻读不出来'
              : `产物 ${hm(readyAt, localZone)} 到齐${!readyGap ? '（到齐时结果已经可见）' : tight ? `（到齐时距结果可见 ${readyGap}）` : ''}`}
            {fz ? ` · 冻结 ${fz.frozen}/${fz.total} 段 · ${fz.state}` : ''}
          </div>
        </>
      )}
    </div>
  )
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
        <div className="border-b border-line px-[14px] pb-2.5 pt-[14px]">
          <h3 className="m-0 text-base font-semibold">{model.headDate ? `${md(model.headDate)}（${weekday(model.headDate)}）` : '今日'}</h3>
          <div className="mt-0.5 text-[12.5px] text-sub">
            <Dot tone={kind === 'failed' ? 'strong' : kind === 'missing' ? 'amber' : 'grey'} />
            {reason}
          </div>
        </div>
        <ErrorState kind={kind} reason={reason} barText="今天没有可记录项。不显示旧内容。" detail={failure?.raw ? `机器上的原话：${failure.raw}` : null}>
          {failure?.expectedDay ? <p className="my-0.5 text-xs text-sub">应到的那一天 {failure.expectedDay}</p> : null}
          {failure?.lastSuccess ? <p className="my-0.5 text-xs text-sub">上一次完成的数据日：{md(failure.lastSuccess)}</p> : null}
          <p className="my-0.5 text-xs text-sub">这里没有执行按钮。补跑要在电脑上做。</p>
        </ErrorState>
        <Row>
          <span>手机上次同步</span>
          <span className="shrink-0 text-right text-sub">{lastContact(sync, localZone)}</span>
        </Row>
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
      <Top model={model} now={now} sync={sync} stale={stale} localZone={localZone} />
      {offline && !stale ? <div className="px-[14px] pt-1 text-[12.5px] text-sub">以下是 {lastContact(sync, localZone)} 同步的内容</div> : null}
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
      {model.late ? <Bar tone="amber">产物在结果可见之后才到。现在的记录都会标为结果可见后，1 日结果要打折。</Bar> : null}
      {model.notes.map((n) => (
        <Bar key={n} tone="fix">
          {n}
        </Bar>
      ))}
      {hidden > 0 ? (
        <Bar tone="amber" testId="secure-hidden">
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
            />
          ))}
          {cards.length > MAX_CARDS && !showMore ? (
            <button type="button" className="mx-[14px] my-1 text-[12.5px] text-accent" onClick={() => setShowMore(true)}>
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
          {model.noAction.map((r) => (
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

      {model.regime ? (
        <>
          <SecTitle>其他</SecTitle>
          <Row>
            <span>
              态势：{model.regime.text}{' '}
              {model.regime.labels.map((l) => (
                <StatusPill key={l} text={l} />
              ))}
              <StatusTag status={model.regime.status} asOf={model.regime.asOf ? md(model.regime.asOf) : null} reason={model.regime.reason} />
            </span>
            <span className="shrink-0 text-sub">›</span>
          </Row>
        </>
      ) : null}

      <Bar tone="fix">
        {stale ? '这是旧内容。等家里的电脑完成下一次生产后才会更新。' : '今天的内容到此为止。下次更新在下一个交易日早上。'}
        <span className="block text-[11px]">
          数据日 {md(model.asOf)} · 来源：{model.source ?? '没有写明'}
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
