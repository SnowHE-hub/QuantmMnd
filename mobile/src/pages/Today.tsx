import { useState, type ReactNode } from 'react'
import type { Did, SyncState } from '../contract/types'
import type { Draft } from '../components/RecordSheet'
import { RecordSheet } from '../components/RecordSheet'
import { TodayCard, cardLine, type StockFocus } from '../components/TodayCard'
import { ErrorState, SectionStateRow, errorSpec, offlineSpec, staleSpec } from '../components/status'
import { Card, Foot, Group, Note, RawWords, Row, RowButton, RowSheet, SecTitle } from '../components/layout'
import { EyeButton, Money } from '../components/money'
import { ExampleTag } from '../components/stock'
import { Button, Empty, PageBanner, RANK, Tag, type BannerSpec } from '../components/ui'
import { shown, shownLabels } from '../copy/display'
import type { Records } from '../data/recorder'
import type { ActualCard, ActualRecords, YesterdayView } from '../data/holdingsActions'
import type { ActualDid } from '../contract/types'
import { YesterdayActions } from '../components/YesterdayActions'
import type { TodayModel, UiCard } from '../data/today'
import type { SecureState } from '../native/privacyScreen'
import { beijingHm, md, mdhm, parseTs, remainText, weekday } from '../util/time'

// 今日 · 待办（设计第二轮，规格 4.1、4.11–4.13）。这一页回答：今天还要我做几件事，还剩多少时间。
// 首屏：概览卡（倒计时和待决定条数，一屏只有这两处 t1）、总市值一行、待决定卡。实心按钮只有卡上的"记录"。

const MAX_CARDS = 5

function lastSyncText(sync: SyncState, localZone?: string): string {
  const at = parseTs(sync.last_sync_at)
  return at ? mdhm(at, localZone) : '没有同步成功过'
}

/** 日期写成"11-25 周三"，不用全角括号 */
export function dayText(date: string | null | undefined): string {
  return `${md(date)} ${weekday(date)}`.trim()
}

/**
 * 概览卡：决策日；左边倒计时，右边待决定条数。没有蓝底块。
 * 倒计时已过：左边换成"结果已经可见"，下面写明现在记的不计入主指标（这句话不许收起来，规格 7.3）。
 * 陈旧：左边是"等待今天的数据"（t3，不是 t1）和最后同步的时刻。
 */
function Top({ model, now, sync, stale, localZone, pending }: { model: TodayModel; now: Date; sync: SyncState; stale: boolean; localZone?: string; pending: number }) {
  const f = model.frame!
  const visibleAt = parseTs(f.result_visible_at)
  const remain = visibleAt ? remainText(visibleAt, now) : null
  return (
    <Card testId="today-top">
      <div className="border-b border-line pb-2 text-t5 text-sub">决策日 {dayText(f.decision_date)}</div>
      <div className="mt-2.5 flex items-center justify-between gap-3">
        <div className="min-w-0" data-testid="today-countdown">
          {stale ? (
            <>
              <div className="text-t3 text-ink">等待今天的数据</div>
              <div className="num mt-0.5 text-t5 text-sub">最后同步 {lastSyncText(sync, localZone)}</div>
            </>
          ) : visibleAt === null ? (
            <>
              <div className="text-t3 text-ink">结果可见的时刻不明</div>
              <div className="mt-0.5 text-t5 text-sub">同步之后再看</div>
            </>
          ) : remain ? (
            <>
              <div className="text-t1 text-ink">{remain}</div>
              <div className="num mt-0.5 text-t5 text-sub">后结果可见 · 北京 {beijingHm(visibleAt)}</div>
            </>
          ) : (
            <>
              <div className="text-t3 text-ink">结果已经可见</div>
              <div className="mt-0.5 text-t5 text-warn">现在记录不计入主指标</div>
            </>
          )}
        </div>
        <div className="shrink-0 rounded-inner bg-muted px-3.5 py-2 text-center" data-testid="today-pending">
          <div className="num text-t1 text-ink" data-testid="today-pending-n">
            {pending}
          </div>
          <div className="mt-0.5 text-t5 text-sub">项待决定</div>
        </div>
      </div>
    </Card>
  )
}

/** 今日页那一处总市值。只在金额已经和比例版对上、并且个人内容的两道门都过了时给 */
/** C12：今日页那一处总市值。只在金额已经和比例版对上时给；D16 起缺省隐藏。显示着而个人内容的两道门还没过时，Today 自己把它盖成 ****（masked） */
export interface TodayAmount {
  total: string | null
  /** 眼睛的状态。D16：今日页缺省是隐藏 */
  hidden: boolean
  onToggle: () => void
  /** 个人内容的两道门还没过：金额位置画 ****，眼睛照常可点（点了就藏回去） */
  masked?: boolean
}

/** 总市值一行（主控对 Q1 的裁定：保留，行高 52，不放大）。没有金额数据时整行不出现 */
function AmountRow({ amount }: { amount: TodayAmount }) {
  return (
    <div data-testid="today-amount" className="mx-gutter mb-3 flex min-h-[52px] items-center justify-between gap-2 rounded-card border border-line bg-surface pl-4 pr-1 shadow-e1">
      <span className="text-t4 text-ink">
        持仓总市值
        <ExampleTag />
      </span>
      <span className="flex items-center gap-1 text-t4">
        {/* D16：缺省是 ****；两道门没过时（masked）也画 **** */}
        <Money value={amount.total} hidden={amount.hidden || amount.masked === true} testId="today-amount-value" />
        {amount.hidden || amount.masked === true ? null : <span className="text-sub">元</span>}
        <EyeButton hidden={amount.hidden} onToggle={amount.onToggle} />
      </span>
    </div>
  )
}

/** "不需要你做"里电脑写好的句子，换成短的说法（规格 4.14.1）；认不出的句子过一遍显示替换，原样显示 */
export function noActionText(text: string, hint?: string | null): { text: string; to: 'candidates' | null; /** 没有目的页时，点开的弹层里写什么 */ sheet: string[] } {
  let m = /^盘前候选 (\d+) 只/.exec(text)
  if (m) return { text: `盘前候选 ${m[1]} 只`, to: 'candidates', sheet: [`今天的候选名单上有 ${m[1]} 只，只读，不需要逐条决定。`] }
  m = /^否决命中 (\d+) 条/.exec(text)
  if (m) return { text: `已排除 ${m[1]} 项`, to: null, sheet: [`今天有 ${m[1]} 项被否决规则排除，没有进入候选名单。`, '不需要你做什么。'] }
  const line = shown(text)
  return { text: line, to: null, sheet: [hint ? `${line}（${shown(hint)}）` : line, '不需要你做什么。'] }
}

export type GoTo = 'candidates' | 'health' | 'holdings' | 'paper'

/** C13：今日页"昨天你做了什么"小节要的东西。不给就不画这一节（示例里没有持仓行为的场景） */
export interface TodayActual {
  view: YesterdayView
  /** 这次打开之后对这些条目记过什么 */
  records: ActualRecords
  /** C18：是否接入了加密发件箱，支持离线点击先保存后补发 */
  queueOffline?: boolean
  onConfirm: (card: ActualCard, did: ActualDid, note: string | null) => void
}

/** C13：这一节有没有个人内容（卡片，或收起后的"已记 n 条"）。有就算个人页：禁止截图、要解锁 */
export function actualHasPersonal(actual: TodayActual | undefined): boolean {
  return actual !== undefined && actual.view.kind === 'cards' && actual.view.cards.length > 0
}

export function Today({
  model,
  sync,
  now,
  localZone,
  records,
  secure,
  gate,
  onCommit,
  onSeen,
  undoWindowMs,
  onOpenStock,
  onGo,
  amount,
  actual,
}: {
  model: TodayModel
  sync: SyncState
  now: Date
  localZone?: string
  records: Records
  /** 个人内容的两道门（禁止截图已确认打开、已通过指纹或锁屏密码确认）是否都过了。没过时个人持仓卡不画出来 */
  secure: SecureState
  /** 门没过时的"需要解锁"块（带"再试一次"），由外壳给 */
  gate?: ReactNode
  onCommit: (card: UiCard, draft: Draft) => void
  onSeen?: (card: UiCard) => void
  undoWindowMs?: number
  /** 从卡片进入个股详情。personal：从个人持仓卡进来（个股详情保持禁止截图） */
  onOpenStock?: (ticker: string, focus: StockFocus, personal?: boolean) => void
  /** 去别的页面（"不需要你做"里的入口、失败时下半屏的入口） */
  onGo?: (to: GoTo) => void
  /** 持仓总市值（没有就不画） */
  amount?: TodayAmount
  /** C13：昨天你做了什么（没有就不画） */
  actual?: TodayActual
}) {
  const [picking, setPicking] = useState<{ card: UiCard; did: Did } | null>(null)
  const [showMore, setShowMore] = useState(false)
  const view = model.view

  // 失败、缺失、未知：不显示任何旧内容，没有执行按钮（规格 4.12、7.3）。
  if (view.kind === 'failed' || view.kind === 'missing' || view.kind === 'unknown' || model.frame === null) {
    const kind = view.kind === 'failed' || view.kind === 'missing' || view.kind === 'unknown' ? view.kind : 'missing'
    const reason = 'reason' in view && view.reason ? view.reason : '没有内容'
    const failure = model.failure
    const day = model.headDate ? md(model.headDate) : '今天'
    const spec =
      kind === 'failed'
        ? errorSpec('failed', `${day} 的数据没有生成`, '今天没有可记录的内容，也不显示旧内容。需要在电脑上重新运行。')
        : kind === 'missing'
          ? errorSpec('missing', `${day} 的数据暂时没有`, '今天没有可记录的内容，也不显示旧内容。同步之后再看。')
          : errorSpec('unknown', `${day} 的数据状态不明`, '今天没有可记录的内容，也不显示旧内容。同步之后再看。')
    const raw = [failure?.raw ? `电脑上的原话：${failure.raw}` : null, failure?.expectedDay ? `应到的那一天 ${failure.expectedDay}` : null, ...model.notes].filter((x): x is string => Boolean(x)).join('\n')
    return (
      <div data-testid="today" data-view={kind}>
        <PageBanner own={[spec, offlineSpec(sync, localZone)]} />
        <ErrorState
          kind={kind}
          reason={reason}
          detail={raw || null}
          rows={
            <>
              {failure?.lastSuccess ? <Row left="上一次完成" right={dayText(failure.lastSuccess)} testId="last-success" /> : null}
              <Row left="手机上次同步" right={lastSyncText(sync, localZone)} />
            </>
          }
        />
        {/* 下半屏不留空：接一组不依赖今天数据的入口 */}
        {onGo ? (
          <Group testId="today-links">
            <RowButton left="系统健康" onClick={() => onGo('health')} />
            <RowButton left="我的持仓" onClick={() => onGo('holdings')} />
            <RowButton left="纸面" onClick={() => onGo('paper')} />
          </Group>
        ) : null}
      </div>
    )
  }

  const stale = view.kind === 'stale'
  const offline = !sync.online
  // 禁止截图没有确认打开时，个人持仓卡不画出来。
  // C13：昨天的持仓行为卡同样是个人内容，门没过时不画，算进没显示的条数
  const actualHidden = secure !== 'ok' && actualHasPersonal(actual)
  const hidden = secure === 'ok' ? 0 : model.cards.filter((c) => c.section === 'personal_diagnosis').length + (actualHidden && actual?.view.kind === 'cards' ? actual.view.cards.length : 0)
  const cards = secure === 'ok' ? model.cards : model.cards.filter((c) => c.section !== 'personal_diagnosis')
  const shownCards = showMore ? cards : cards.slice(0, MAX_CARDS)
  const f = model.frame
  const incomplete = model.sectionRows.length > 0
  // D16（客户端 c78aa62）：两道门没过时不再整行拿掉，而是盖成 ****（masked），眼睛照常可点
  const amt = amount === undefined || secure === 'ok' ? amount : { ...amount, masked: true }

  // 陈旧横幅的后半句跟着卡上的入口走（D21）：有"补记"的写补记，有禁用的"数据未更新"的写更新后才能记
  const lateCards = cards.some((c) => c.noRecord === null && !c.recordable.can && c.stateKnown)
  const waitCards = cards.some((c) => c.noRecord === null && c.recordable.can)
  const staleNote = lateCards && waitCards ? 'both' : lateCards ? 'late' : 'wait'
  // 一页最多一条横幅：陈旧 > 离线 > 其他（晚到、个人内容没显示）。同一件事只说一遍，卡片上不再重复
  const banners: (BannerSpec | null)[] = [
    stale ? staleSpec(view.asOf, view.expected, staleNote) : null,
    offlineSpec(sync, localZone, !stale),
    model.late ? { id: 'late-bar', kind: 'warn', rank: RANK.other, title: '今天的数据到得晚', text: '结果已经可见，现在记的不计入主指标。' } : null,
    hidden > 0 ? { id: 'secure-hidden', kind: 'warn', rank: RANK.other, title: `有 ${hidden} 项个人内容没显示`, text: secure === 'pending' ? '正在确认可以显示个人内容。' : '解锁后可见。' } : null,
  ]
  const pendingView = 'pending' in view && view.pending ? view.pending : null
  const regimeName = model.regime ? model.regime.text.split(' · ')[0] : ''
  const regimeDays = model.regime ? model.regime.text.split(' · ')[1] : undefined
  const regimeLabels = model.regime ? shownLabels(model.regime.labels) : []
  const rs = model.regime?.status
  const regimeBad = rs && rs !== 'ok' && rs !== 'stale' ? (rs === 'missing' ? '缺失' : rs === 'failed' ? '失败' : rs === 'unknown' ? '未知' : '证据不足') : null

  return (
    <div data-testid="today" data-view={view.kind}>
      <PageBanner own={banners} />
      {gate}
      <Top model={model} now={now} sync={sync} stale={stale} localZone={localZone} pending={cards.length} />
      {amt ? <AmountRow amount={amt} /> : null}
      {view.kind === 'insufficient' ? (
        <Note testId="insufficient-note">
          <Tag kind="warn">证据不足</Tag> {shown(view.reason)}
        </Note>
      ) : null}

      {cards.length === 0 ? (
        <Empty
          title={stale ? `${md(f.decision_date)} 没有待决定的事` : '今天没有需要你做的事'}
          text={stale ? '这是旧日期的内容，今天的情况不明。' : incomplete ? '有一部分内容不完整，见下方。' : '系统正常，下一次更新在明早。'}
        >
          <RawWords lines={model.emptyReasons} label="查看原因" testId="empty-reasons" />
        </Empty>
      ) : (
        <>
          <SecTitle>{stale ? `${md(f.decision_date)} 的待决定（不是今天的）` : '需要你决定'}</SecTitle>
          {shownCards.map((c) => (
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
            <div className="mb-3 flex justify-center">
              <Button variant="text" data-testid="more-cards" onClick={() => setShowMore(true)}>
                更多 {cards.length - MAX_CARDS} 项
              </Button>
            </div>
          ) : null}
        </>
      )}

      {actual && !actualHidden ? <YesterdayActions view={actual.view} records={actual.records} offline={offline} canQueueOffline={actual.queueOffline} onConfirm={actual.onConfirm} /> : null}

      {model.sectionRows.map((s) => (
        <SectionStateRow key={s.name} name={s.name} status={s.status} reason={s.reason} unfrozen={s.unfrozen} />
      ))}

      {model.noAction.length > 0 || model.regime ? (
        <>
          <SecTitle>不需要你做</SecTitle>
          <Group testId="no-action">
            {model.noAction.map((r) => {
              // D21：每一行都能点。有目的页的去那一页；没有的点开底部弹层，显示已有数据的简短说明
              const t = noActionText(r.text, r.hint)
              if (t.to && onGo) return <RowButton key={r.text} left={t.text} onClick={() => onGo(t.to!)} />
              return (
                <RowSheet key={r.text} left={t.text} title={t.text} testId="no-action-row">
                  {t.sheet.map((line) => (
                    <p key={line} className="m-0">
                      {line}
                    </p>
                  ))}
                </RowSheet>
              )
            })}
            {model.regime ? (
              <RowSheet
                testId="regime-row"
                title="市场态势"
                left={
                  <>
                    市场态势：{regimeName}{' '}
                    {regimeLabels.map((l) => (
                      <Tag key={l} className="ml-1">
                        {l}
                      </Tag>
                    ))}
                    {regimeBad ? <Tag kind="warn">{regimeBad}</Tag> : null}
                  </>
                }
                right={regimeDays}
              >
                <p className="m-0">
                  现在是"{regimeName}"{regimeDays ? `，${regimeDays}` : ''}。
                </p>
                {regimeLabels.length > 0 ? <p className="m-0">标注：{regimeLabels.join('、')}。</p> : null}
                {regimeBad ? <p className="m-0">这一项现在的状态：{regimeBad}。</p> : null}
                <p className="m-0">这是系统对整体行情的分类，只读，不需要你做什么。</p>
              </RowSheet>
            ) : null}
          </Group>
        </>
      ) : null}

      <Foot raw={model.notes}>
        数据日 {md(model.asOf)}
        {pendingView ? (
          <span data-testid="pending-bar">
            {' '}
            · {md(pendingView.expected)} 的数据预计 {mdhm(pendingView.dueAt, localZone)} 前到
          </span>
        ) : null}
      </Foot>

      {picking ? (
        <RecordSheet
          card={picking.card}
          title={cardLine(picking.card)}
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
