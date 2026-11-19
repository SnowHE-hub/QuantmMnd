import { Capacitor } from '@capacitor/core'
import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import { DEFAULT_SYNC_RETRY_MS, Session, type Notice, type SessionState } from './app/session'
import { alarmLists, dueLocalDates, followUpLocalDates, hasTodaysData } from './app/reminders'
import { UNLOCK_REASON, useUnlock } from './app/unlock'
import { useUsage, type UsageStore } from './app/usage'
import { runSelfCheckAll } from './app/selfCheck'
import { ErrorBoundary } from './components/ErrorBoundary'
import { Group, PageHead, Row, SecTitle } from './components/layout'
import { ExampleMode } from './components/stock'
import { IconDecisions, IconJudge, IconLedger, IconMe, IconProbe, IconToday } from './components/icons'
import { Bar } from './components/status'
import type { HoldingsRatioDoc, SyncState } from './contract/types'
import { APP_VERSION } from './copy/words'
import { MockGateway, knownFromBundle, type Gateway } from './data/gateway'
import { holdingsView, parseHoldings } from './data/holdings'
import { pairAmounts, parseAmounts, type AmountsDoc } from './data/amounts'
import { readHidden, readTodayShown, writeHidden, writeTodayShown } from './components/money'
import type { AmountsView } from './pages/Holdings'
import type { TodayAmount } from './pages/Today'
import { receiptKey, useRecorder, type RecorderOptions } from './data/recorder'
import { EMPTY_BUNDLE, makeClock, readDoc, readLatest, type Bundle } from './data/snapshot'
import type { UsersDecisions } from './contract/types'
import { vUsersDecisions } from './contract/validate'
import { buildToday, pendingCount } from './data/today'
import { SCENARIOS, scenarioById } from './fixtures'
import { exampleAmounts, exampleHoldings } from './fixtures/b5'
import { useSecureScreen, type SecureState } from './native/privacyScreen'
import { nativeReminders, noReminders, type Reminders } from './native/reminders'
import { Candidates } from './pages/Candidates'
import { Decisions } from './pages/Decisions'
import { Health } from './pages/Health'
import { Holdings } from './pages/Holdings'
import { Pairing } from './pages/Pairing'
import { Paper } from './pages/Paper'
import { Reconcile } from './pages/Reconcile'
import { Review } from './pages/Review'
import { Scoreboard } from './pages/Scoreboard'
import { StockDetail } from './pages/StockDetail'
import { Settings, type Unfinished } from './pages/Settings'
import { Probe, probeAvailable } from './pages/Probe'
import { Today } from './pages/Today'
import type { StockFocus } from './components/TodayCard'
import { alwaysUnlocked } from './platform/memory'
import { gatewayBase, gatewayBases, liveConfigured, nativePlatform } from './platform/native'
import type { Platform, Unlocker } from './platform/types'
import { beijingMdhm, mdhm, parseTs } from './util/time'

type Tab = 'today' | 'ledger' | 'decisions' | 'judge' | 'me' | 'probe'

const TAB_ICON: Record<Tab, (p: { size?: number; strokeWidth?: number }) => ReactNode> = {
  today: IconToday,
  ledger: IconLedger,
  decisions: IconDecisions,
  judge: IconJudge,
  me: IconMe,
  probe: IconProbe,
}

const TABS: { id: Tab; text: string }[] = [
  { id: 'today', text: '今日' },
  { id: 'ledger', text: '账本' },
  { id: 'decisions', text: '决策' },
  { id: 'judge', text: '裁判' },
  { id: 'me', text: '我' },
]

/** 一个标签里的几页之间切换的那一排按钮 */
function SubTabs<T extends string>({ items, value, onChange, prefix = 'sub' }: { items: [T, string][]; value: T; onChange: (v: T) => void; prefix?: string }) {
  return (
    <div className="mx-gutter mt-3 flex gap-1 rounded-btn bg-grey-soft p-1">
      {items.map(([id, text]) => (
        <button
          key={id}
          type="button"
          aria-pressed={value === id}
          data-testid={`${prefix}-${id}`}
          onClick={() => onChange(id)}
          className={'min-h-11 flex-1 rounded-[9px] py-1.5 text-center text-[13px] transition-colors ' + (value === id ? 'bg-seg font-semibold text-ink shadow-card' : 'text-sub')}
        >
          {text}
        </button>
      ))}
    </div>
  )
}

/** 手上的持仓比例版：已经过白名单核对的文件、没取到新一份时的说明、是不是已经过了 24 小时 */
export interface HoldingsInput {
  doc: HoldingsRatioDoc | null
  note: string | null
  overAge: boolean
  /** C12：金额版（已经过白名单核对）；没有是 null */
  amounts?: AmountsDoc | null
  amountsNote?: string | null
  /** C12：金额版是不是已经过了 24 小时 */
  amountsOverAge?: boolean
}

/**
 * 哪些页面属于个人层。原生一侧禁止截图默认是开的，这里只列出"明确没有个人层内容"的情形，
 * 其余一律按个人层对待：禁止截图，并且要先过指纹或锁屏密码确认。
 *   今日页：只有在没有任何个人持仓卡时才算安全；
 *   账本：纸面账本安全，我的持仓不安全；
 *   决策日志：不安全；对账（系统承诺）安全；裁判、我、验证：安全。
 */
export function isSensitive(tab: Tab, ledgerSub: 'paper' | 'holdings', todayHasPersonal: boolean, decSub: 'log' | 'reconcile' = 'log'): boolean {
  switch (tab) {
    case 'today':
      return todayHasPersonal
    case 'ledger':
      return ledgerSub === 'holdings'
    case 'decisions':
      // 系统承诺对账只有系统自己的运行情况，没有个人内容；决策日志是个人的
      return decSub !== 'reconcile'
    case 'judge':
    case 'me':
    case 'probe':
      return false
    default:
      return true
  }
}

/** 应用的外壳：五个标签和它们的页面。数据从哪来（示例还是家里的电脑）由外面给。 */
/** 每同步成功一次就变一次的值：因为 calendar 停下来的待发记录靠它知道"可以再试了" */
export function syncKeyOf(sync: SyncState): string {
  return `${sync.last_sync_at ?? ''}#${sync.n_synced ?? 0}`
}

type UsageLogView = ReturnType<typeof useUsage>

const BUILD = typeof __QM_BUILD__ === 'undefined' ? { commit: '未知', builtAt: '未知' } : __QM_BUILD__

export function Shell({
  bundle: bundleIn,
  cacheGuard,
  sync,
  now,
  gateway,
  recorder,
  unlocker,
  banner,
  mePanel,
  settings,
  usageStore = null,
  usageClock,
  hasProbe = false,
  initialTab = 'today',
  localZone,
  holdings,
  onPending,
}: {
  bundle: Bundle
  /**
   * 缓存期限（BL-1）：每次显示之前问一次手上这份是不是已经过了 24 小时。过了就这一次不画内容，并叫 onOverAge 清掉。
   * 示例模式不给。
   */
  cacheGuard?: { overAge: () => boolean; onOverAge: () => void }
  sync: SyncState
  now: Date
  gateway: Gateway
  recorder?: RecorderOptions
  unlocker: Unlocker
  /** 每一页顶上都显示的横条 */
  banner: ReactNode
  /** "我"页下半部分 */
  mePanel: (o: { queued: number }) => ReactNode
  /** "我"标签下的设置页 */
  settings: (o: { queued: number; usage: UsageLogView; dates: () => string[]; followups: () => string[]; unfinished: Unfinished }) => ReactNode
  /** 使用计数落在哪里；不给就不记 */
  usageStore?: UsageStore | null
  /** 使用计数用的钟；不给就是手机的钟 */
  usageClock?: () => Date
  hasProbe?: boolean
  initialTab?: Tab
  localZone?: string
  /** 持仓比例版（每次显示时取一次，期限照样查）。不给就是没有 */
  holdings?: () => HoldingsInput
  /** C11：今天还要决定几条（不知道是 null）。条数变了就告诉外面，联网模式拿它去设本地提醒 */
  onPending?: (n: number | null) => void
}) {
  const [tab, setTab] = useState<Tab>(initialTab)
  // 每次显示（任何一次重新渲染：换标签、点按钮、定时刷新）之前查缓存期限
  const overAge = cacheGuard ? cacheGuard.overAge() : false
  const bundle = overAge ? EMPTY_BUNDLE : bundleIn
  const onOverAge = cacheGuard?.onOverAge
  // 持仓比例版同样在每次显示之前查期限：过了 24 小时这一次就不画，并清掉
  const hold: HoldingsInput = holdings ? holdings() : { doc: null, note: null, overAge: false }
  const holdDoc = hold.overAge ? null : hold.doc
  // C12：金额版。过了 24 小时这一次不画（外面会清掉）；和比例版对不上就不显示金额，写明原因
  const amountsDoc = hold.amountsOverAge ? null : (hold.amounts ?? null)
  const amountsView: AmountsView = useMemo(() => {
    if (amountsDoc === null) return { kind: 'none', note: hold.amountsNote ?? null }
    const p = pairAmounts(holdDoc, amountsDoc)
    return p.ok ? { kind: 'ok', paired: p.paired } : { kind: 'unpaired', reason: p.reason }
  }, [amountsDoc, holdDoc, hold.amountsNote])
  // C12："眼睛"：持仓页默认显示，选择记在本机，重启后保持
  const [amountsHidden, setAmountsHidden] = useState(() => readHidden())
  const toggleHidden = useCallback(() => {
    setAmountsHidden((h) => {
      writeHidden(!h)
      return !h
    })
  }, [])
  // D16：今日页那一处总市值另记一个标记，默认隐藏（****），点眼睛才显示；它不跟持仓页的眼睛走
  const [todayShown, setTodayShown] = useState(() => readTodayShown())
  const toggleToday = useCallback(() => {
    setTodayShown((v) => {
      writeTodayShown(!v)
      return !v
    })
  }, [])
  // 今日页那一处总市值：只在金额已经和比例版对上时有；显示着（点开了眼睛）就算个人内容，隐藏着不算
  const todayAmount: TodayAmount | undefined = amountsView.kind === 'ok' ? { total: amountsView.paired.total, hidden: !todayShown, onToggle: toggleToday } : undefined
  const todayAmountShown = todayAmount !== undefined && todayShown
  useEffect(() => {
    if (overAge || hold.overAge || hold.amountsOverAge) onOverAge?.()
  })
  const [todaySub, setTodaySub] = useState<'todo' | 'candidates' | 'review'>('todo')
  const [decSub, setDecSub] = useState<'log' | 'reconcile'>('log')
  /** 打开着的个股详情（代码）；从候选进入 */
  const [stock, setStock] = useState<string | null>(null)
  // C11：从今日卡片的"证据""反方"进来时落到哪一节
  const [stockFocus, setStockFocus] = useState<StockFocus | undefined>(undefined)
  // C11.1（主控对 Judge C11 S-8 的裁定）：从持仓行进来的个股详情，"这只票在我的持仓里"本身是个人内容：禁止截图保持开着
  const [stockPersonal, setStockPersonal] = useState(false)
  const openStock = (t: string, f?: StockFocus, personal = false) => {
    setStockFocus(f)
    setStockPersonal(personal)
    setStock(t)
  }
  const [ledgerSub, setLedgerSub] = useState<'paper' | 'holdings'>('paper')
  const [meSub, setMeSub] = useState<'health' | 'settings'>('health')
  const clock = useMemo(() => makeClock(bundle, now), [bundle, now])
  const model = useMemo(() => buildToday(bundle, clock), [bundle, clock])
  // 快照的决策日志里已经有的记录（序号加哈希）：发成功的回执在那里出现之后，手机上那份就不用再留
  const knownSeqs = useMemo(() => {
    const d = readDoc<UsersDecisions>(bundle, 'me', 'decisions.json', vUsersDecisions)?.env.data
    return new Set((d?.days ?? []).flatMap((day) => day.items.map((it) => receiptKey(it.seq, it.hash))))
  }, [bundle])
  const recorderOpts = useMemo<RecorderOptions>(() => ({ ...recorder, syncKey: syncKeyOf(sync), knownSeqs, now: usageClock }), [recorder, sync, knownSeqs, usageClock])
  const { records, markSeen, commit, queued, parked, dismissParked, retryParked, saveFailed, pendingQueue } = useRecorder(gateway, sync.online, recorderOpts)
  // 待发队列里的动作条数（显示回执不算一条记录）
  const pendingActs = pendingQueue.current.filter((q) => q.kind === 'act').length
  // 合并卡应有的条数：决策日志页判断回执是不是只写进了一部分时要用
  const expected = useMemo(() => Object.fromEntries(model.cards.filter((c) => c.merged).map((c) => [c.item_id, c.n_items])), [model])
  // 每一页顶上：写盘失败、有没记成的记录。这两件事不能只藏在某一页里。
  const recordBars = (
    <>
      {saveFailed ? (
        <Bar tone="strong" testId="save-failed">
          待发的记录未能保存到手机上，请勿关闭应用。正在重试保存；这时关掉应用，还没发出去的记录会丢。
        </Bar>
      ) : null}
      {parked.length > 0 ? (
        <Bar tone="amber" testId="parked-bar">
          有 {parked.length} 条记录没有记成，账本里没有它们。到"决策"页最上面查看原因。
        </Bar>
      ) : null}
    </>
  )
  // C11：今天还要决定几条。这次打开之后在手机上记下的（正在发、待发、已记录）不算；被拒、需处理的仍算
  const pending = useMemo(
    () => pendingCount(model, (id) => (records[id] ?? []).some((e) => e.state === 'sending' || e.state === 'queued' || e.state === 'sent')),
    [model, records],
  )
  useEffect(() => {
    onPending?.(pending)
  }, [pending, onPending])
  // 使用计数：只记打开次数和停留时间，只在本机
  const usage = useUsage(usageStore, clock.phone.ok ? clock.phone.days : null, usageClock)

  // 个人层的页面要过两道：禁止截图确认已经打开；指纹或锁屏密码确认是本人。任何一道没过，个人内容都不画。
  // C12：今日页显示着总市值时也是个人内容（禁止截图、要解锁）；藏着就不是。D16 起缺省是藏着，所以打开今日页不用先确认本人
  // D19：今日页只看屏幕上有没有个人内容（个人持仓卡、显示着的总市值）；我的持仓始终是个人内容，那里的眼睛不进这里的任何输入
  // 个股详情叠在标签上时，算不算个人内容只看从哪里进来的（持仓行、个人持仓卡：算；候选、公开卡片：不算），不看底下被盖住的那一页
  const sensitive = stock !== null ? stockPersonal : isSensitive(tab, ledgerSub, (model.hasPersonal || todayAmountShown) && todaySub === 'todo', decSub)
  const secure = useSecureScreen(sensitive)
  const { unlock, retry } = useUnlock(sensitive, unlocker)
  const gate: SecureState = secure !== 'ok' ? secure : unlock.state
  const tabs = hasProbe ? [...TABS, { id: 'probe' as Tab, text: '验证' }] : TABS

  const gateBar =
    sensitive && gate !== 'ok' ? (
      <Bar tone="amber" testId="gate-bar">
        {secure === 'failed'
          ? '禁止截图没有打开，个人内容不显示。'
          : secure === 'pending'
            ? '正在确认禁止截图已经打开。'
            : unlock.state === 'failed'
              ? `${UNLOCK_REASON[unlock.reason]}，个人内容不显示。`
              : '正在等你用指纹或锁屏密码确认。'}
        {secure === 'ok' && unlock.state === 'failed' ? (
          <button type="button" onClick={retry} className="ml-2 inline-flex min-h-11 items-center font-medium underline" data-testid="unlock-retry">
            再试一次
          </button>
        ) : null}
      </Bar>
    ) : null

  // 个股详情不是标签，是叠在当前标签上的一页；点任何标签都回到标签本身
  const shown: Tab | 'stock' = stock !== null ? 'stock' : tab
  return (
    <div className="mx-auto flex h-full max-w-[480px] flex-col bg-bg">
      <main className="flex-1 overflow-y-auto pb-4 pt-[env(safe-area-inset-top)]">
        {stock !== null ? (
          <ErrorBoundary name="个股详情">
            {banner}
            {recordBars}
            <StockDetail bundle={bundle} clock={clock} sync={sync} localZone={localZone} ticker={stock} focus={stockFocus} onBack={() => setStock(null)} />
          </ErrorBoundary>
        ) : null}
        {shown === 'today' ? (
          <ErrorBoundary name="今日">
            {banner}
            {recordBars}
            <SubTabs
              items={[
                ['todo', '待办'],
                ['candidates', '候选'],
                ['review', '复盘'],
              ]}
              value={todaySub}
              onChange={setTodaySub}
            />
            {todaySub === 'todo' ? (
              <>
                {gateBar}
                <Today model={model} sync={sync} now={now} localZone={localZone} records={records} secure={gate} onCommit={(card, draft) => void commit(card, draft)} onSeen={markSeen} onOpenStock={openStock} amount={todayAmount} />
              </>
            ) : null}
            {todaySub === 'candidates' ? <Candidates bundle={bundle} clock={clock} sync={sync} localZone={localZone} onOpen={(t) => openStock(t)} /> : null}
            {todaySub === 'review' ? <Review bundle={bundle} clock={clock} sync={sync} localZone={localZone} /> : null}
          </ErrorBoundary>
        ) : null}
        {shown === 'ledger' ? (
          <ErrorBoundary name="账本">
            {banner}
            {recordBars}
            <SubTabs
              items={[
                ['paper', '纸面'],
                ['holdings', '我的持仓'],
              ]}
              value={ledgerSub}
              onChange={setLedgerSub}
            />
            {gateBar}
            {ledgerSub === 'paper' ? (
              <Paper bundle={bundle} clock={clock} sync={sync} localZone={localZone} />
            ) : (
              <Holdings
                secure={gate}
                doc={holdDoc}
                view={holdingsView(holdDoc, clock.phone)}
                note={hold.note}
                sync={sync}
                localZone={localZone}
                onOpenStock={(t) => openStock(t, undefined, true)}
                amounts={amountsView}
                hidden={amountsHidden}
                onToggleHidden={toggleHidden}
              />
            )}
          </ErrorBoundary>
        ) : null}
        {shown === 'decisions' ? (
          <ErrorBoundary name="决策日志">
            {banner}
            {recordBars}
            <SubTabs
              items={[
                ['log', '决策日志'],
                ['reconcile', '对账'],
              ]}
              value={decSub}
              onChange={setDecSub}
            />
            {decSub === 'reconcile' ? <Reconcile bundle={bundle} clock={clock} sync={sync} localZone={localZone} /> : null}
            {decSub === 'log' ? gateBar : null}
            {decSub === 'log' ? (
            <Decisions
              bundle={bundle}
              clock={clock}
              sync={sync}
              localZone={localZone}
              secure={gate}
              records={records}
              parked={parked}
              expected={expected}
              onDismissParked={dismissParked}
              onRetryParked={retryParked}
            />
            ) : null}
          </ErrorBoundary>
        ) : null}
        {shown === 'judge' ? (
          <ErrorBoundary name="裁判">
            {banner}
            {recordBars}
            <Scoreboard bundle={bundle} clock={clock} sync={sync} localZone={localZone} />
          </ErrorBoundary>
        ) : null}
        {shown === 'probe' ? <Probe autoRun /> : null}
        {shown === 'me' ? (
          <ErrorBoundary name="我">
            {banner}
            {recordBars}
            <SubTabs
              prefix="me"
              items={[
                ['health', '系统健康'],
                ['settings', '设置'],
              ]}
              value={meSub}
              onChange={setMeSub}
            />
            {meSub === 'health' ? (
              <>
                <Health bundle={bundle} clock={clock} sync={sync} localZone={localZone} />
                <div data-testid="me">{mePanel({ queued })}</div>
              </>
            ) : (
              settings({
                queued,
                usage,
                dates: () => dueLocalDates(bundle, now),
                followups: () => followUpLocalDates(bundle, now),
                unfinished: { queued: pendingActs, stuck: parked.filter((p) => p.kind === 'stuck').length, rejected: parked.filter((p) => p.kind === 'rejected').length },
              })
            )}
          </ErrorBoundary>
        ) : null}
      </main>
      <nav className="flex border-t border-line bg-surface px-1 pb-[env(safe-area-inset-bottom)] shadow-float">
        {tabs.map((t) => {
          const on = t.id === tab
          const Icon = TAB_ICON[t.id]
          return (
            <button
              key={t.id}
              type="button"
              aria-current={on ? 'page' : undefined}
              data-tab={t.id}
              onClick={() => {
                setStock(null)
                setTab(t.id)
              }}
              className={'flex flex-1 flex-col items-center gap-0.5 pb-2 pt-1.5 text-micro ' + (on ? 'font-semibold text-accent' : 'text-faint')}
            >
              <span aria-hidden className={'flex h-7 w-12 items-center justify-center rounded-full transition-colors ' + (on ? 'bg-accent-soft' : '')}>
                <Icon size={21} strokeWidth={on ? 2.1 : 1.7} />
              </span>
              {t.text}
            </button>
          )
        })}
      </nav>
    </div>
  )
}

// ---------------------------------------------------------------------------- 示例模式

function FixtureShell({ scenarioId, onScenario, hasProbe, initialTab }: { scenarioId: string; onScenario: (id: string) => void; hasProbe: boolean; initialTab: Tab }) {
  const sc = scenarioById(scenarioId)
  // 示例里的联网开关：用来看离线待发队列在恢复联网后自动补发。
  const [onlineOverride, setOnlineOverride] = useState<boolean | null>(null)
  const sync: SyncState = { ...sc.sync, online: onlineOverride ?? sc.sync.online }

  // 示例时钟：从示例的"现在"起，按真实流逝往前走。
  const [now, setNow] = useState(() => new Date(sc.now))
  useEffect(() => {
    const base = new Date(sc.now).getTime()
    const started = Date.now()
    const t = window.setInterval(() => setNow(new Date(base + (Date.now() - started))), 15000)
    return () => window.clearInterval(t)
  }, [sc])

  const [showExample, setShowExample] = useState(false)
  // 设备被吊销后，本地的快照整份清掉。
  const [revoked, setRevoked] = useState(false)
  const bundle = revoked ? EMPTY_BUNDLE : sc.bundle

  const gateway = useMemo(() => {
    const base = new Date(sc.now).getTime()
    const started = Date.now()
    const items = knownFromBundle(sc.bundle)
    return new MockGateway(() => items, () => new Date(base + (Date.now() - started)))
  }, [sc])
  const recorder = useMemo<RecorderOptions>(() => ({ onRevoked: () => setRevoked(true) }), [])
  // 示例的持仓比例版：编的三行，只有白名单的五个字段
  const holdings = useMemo(() => {
    const d = readLatest(sc.bundle)?.data_date
    const ratioRaw = d ? exampleHoldings(d, sc.now) : null
    const p = ratioRaw ? parseHoldings(ratioRaw) : null
    const doc = p && p.ok ? p.doc : null
    // C12：只有"含持仓金额"这个场景带金额（合成的，标"示例"）；别的场景没有金额，今日页仍可截图
    const a = sc.id === 'amounts' && ratioRaw ? parseAmounts(exampleAmounts(ratioRaw, sc.now)) : null
    const amounts = a && a.ok ? a.doc : null
    return (): HoldingsInput => ({ doc: revoked ? null : doc, note: null, overAge: false, amounts: revoked ? null : amounts, amountsNote: null, amountsOverAge: false })
  }, [sc, revoked])

  // C10.1 建议 10：示例条压成页头的一枚"示例"胶囊，点开再看全文；读屏一直读得到全文
  const exampleText = `示例数据，不是系统输出，也不是任何人的持仓。场景：${sc.label} · 示例时钟 北京 ${beijingMdhm(now)}`
  const banner = (
    <>
      <div className="flex items-center justify-between px-gutter pt-1">
        <button
          type="button"
          data-testid="example-chip"
          aria-expanded={showExample}
          onClick={() => setShowExample(!showExample)}
          className="inline-flex min-h-11 items-center gap-2 text-micro text-sub"
        >
          <span className="rounded-full bg-amber-soft px-2.5 py-0.5 font-semibold text-amber">示例</span>
          <span>
            {sc.label} · 北京 {beijingMdhm(now)}
          </span>
        </button>
      </div>
      {showExample ? (
        <Bar tone="fix" testId="fixture-bar" title="示例数据">
          {exampleText}
        </Bar>
      ) : (
        <span className="sr-only" data-testid="fixture-text">
          {exampleText}
        </span>
      )}
      {revoked ? (
        <Bar tone="strong" testId="revoked-bar" title="设备已被吊销">
          这台设备已被吊销。手机上的内容和待发的记录已经清空，要在电脑上重新配对之后才能再用。
        </Bar>
      ) : null}
    </>
  )

  return (
    <ExampleMode.Provider value={true}>
    <Shell
      bundle={bundle}
      sync={sync}
      now={now}
      gateway={gateway}
      recorder={recorder}
      unlocker={alwaysUnlocked}
      banner={banner}
      hasProbe={hasProbe}
      initialTab={initialTab}
      holdings={holdings}
      settings={({ queued, usage, dates }) => (
        <Settings reminders={noReminders} dates={dates} usage={usage} now={now} live={false} deviceId={null} queued={queued} build={BUILD} gatewayBase={null} />
      )}
      mePanel={({ queued }) => (
        <>
          <SecTitle>示例场景（只用于开发时看各种状态）</SecTitle>
          <div className="flex flex-wrap gap-1.5 px-gutter py-1">
            {SCENARIOS.map((s) => (
              <button
                key={s.id}
                type="button"
                aria-pressed={s.id === scenarioId}
                onClick={() => onScenario(s.id)}
                className={'min-h-11 rounded-full border px-3 py-1 text-caption ' + (s.id === scenarioId ? 'border-accent bg-accent text-on-accent' : 'border-line bg-surface text-ink')}
              >
                {s.label}
              </button>
            ))}
          </div>
          <div className="flex flex-wrap items-center gap-2 px-gutter py-2 text-caption text-sub">
            <button type="button" onClick={() => setOnlineOverride(!sync.online)} className="rounded-full border border-line bg-surface px-3 py-1 text-ink" data-testid="toggle-online">
              {sync.online ? '示例：断开联网' : '示例：恢复联网'}
            </button>
            <button
              type="button"
              onClick={() => {
                gateway.revoked = true
              }}
              className="rounded-full border border-line bg-surface px-3 py-1 text-ink"
              data-testid="simulate-revoke"
            >
              示例：吊销这台设备
            </button>
            <span data-testid="queue-count">待发 {queued} 条</span>
          </div>
          <p className="px-gutter py-2 text-caption text-sub">版本 {APP_VERSION} · 这个安装包里没有网关地址，只读示例数据。</p>
        </>
      )}
    />
    </ExampleMode.Provider>
  )
}

function FixtureApp({ hasProbe }: { hasProbe: boolean }) {
  const [scenarioId, setScenarioId] = useState('ok')
  // 换场景等于换了一份快照：整棵树重建，记录和队列清空。
  return <FixtureShell key={scenarioId} scenarioId={scenarioId} onScenario={setScenarioId} hasProbe={hasProbe} initialTab={hasProbe ? 'probe' : 'today'} />
}

// ---------------------------------------------------------------------------- 联网模式

function NoticeBar({ notice }: { notice: Notice | null }) {
  if (notice === null) return null
  switch (notice.kind) {
    case 'clock':
      return (
        <Bar tone="amber" testId="notice-clock">
          手机时间与电脑相差过大，电脑拒绝了请求。把手机的日期和时间调准（打开自动设置时间）之后再同步。
        </Bar>
      )
    case 'tls':
      return (
        <Bar tone="strong" testId="notice-tls">
          家里电脑的证书没有通过校验，没有连接。不要继续使用这个网络；回到家里的网络后再试。
        </Bar>
      )
    case 'rejected':
      return (
        <Bar tone="strong" testId="notice-rejected">
          刚才同步下来的内容没有通过核对，已经整份拒收：{notice.message}。手机上原来那份没有动。
        </Bar>
      )
    case 'cache_expired':
      return (
        <Bar tone="amber" testId="notice-expired">
          手机上的缓存超过 24 小时，已经清掉。联网同步之后才有内容。
        </Bar>
      )
    case 'refused':
      return (
        <Bar tone="amber" testId="notice-refused">
          电脑拒绝了请求：{notice.message}
        </Bar>
      )
  }
}

/** 联网模式。platform 和 base 可以注入，测试里用内存实现和假的网关。 */
/** 配对页也禁止截图：上面要输入配对码。不管是冷启动进来的，还是被吊销、本机清空之后回来的 */
function SecurePairing({ children }: { children: ReactNode }) {
  useSecureScreen(true)
  return <>{children}</>
}

export function LiveApp({
  platform,
  base = '',
  clock,
  localZone,
  syncRetryMs = DEFAULT_SYNC_RETRY_MS,
  tickMs = 15000,
  reminders = noReminders,
  gatewayLabel = null,
  gatewayList = [],
}: {
  platform: Platform
  base?: string
  clock?: () => Date
  localZone?: string
  /** 应用开着时同步失败后的自动重试间隔 */
  syncRetryMs?: number[]
  /** 定时器的间隔：刷新"现在"，查缓存期限 */
  tickMs?: number
  /** 本地提醒的原生薄层；测试里给内存实现 */
  reminders?: Reminders
  /** 设置页里显示的网关地址 */
  gatewayLabel?: string | null
  /** C11：全部网关地址（先局域网，再 Tailscale） */
  gatewayList?: string[]
}) {
  const [state, setState] = useState<SessionState | null>(null)
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const session = useMemo(() => new Session(platform, { base, clock, onChange: setState, syncRetryMs }), [platform, base, clock, syncRetryMs.join(',')])
  const [now, setNow] = useState(() => (clock ? clock() : new Date()))

  useEffect(() => {
    let alive = true
    void session.boot().then(() => {
      if (alive) void session.syncNow()
    })
    // 定时：刷新"现在"，并查一次缓存有没有过 24 小时（进程可以活好几天，不能只在冷启动时查）
    const t = window.setInterval(() => {
      setNow(clock ? clock() : new Date())
      void session.checkCache()
    }, tickMs)
    // 回到前台：先查缓存期限，再同步一次
    const onVis = () => {
      if (document.visibilityState !== 'visible') return
      setNow(clock ? clock() : new Date())
      void session.checkCache().then(() => session.syncNow())
    }
    document.addEventListener('visibilitychange', onVis)
    return () => {
      alive = false
      window.clearInterval(t)
      document.removeEventListener('visibilitychange', onVis)
      session.dispose()
    }
  }, [session, clock, tickMs])

  const recorder = useMemo<RecorderOptions>(
    () => ({ onRevoked: () => void session.revoke(), onRejected: (e) => session.noteRejected(e), persist: session.queue, parkedStore: session.parked, sentStore: session.receipts }),
    [session],
  )

  // 本地提醒：每同步成功一次，把"应有数据的日子"交给原生薄层；拿到的是当天应有的数据，就告诉它今天不用再提醒。
  const nSynced = state?.sync.n_synced ?? 0
  const phase = state?.phase ?? 'boot'
  useEffect(() => {
    if (!reminders.available || state === null || phase !== 'ready' || nSynced === 0) return
    const at = clock ? clock() : new Date()
    const b = state.bundle
    void (async () => {
      try {
        const st = await reminders.status()
        const l = alarmLists(dueLocalDates(b, at), followUpLocalDates(b, at))
        await reminders.configure({ enabled: st.enabled, reminder: st.reminder, deadman: st.deadman }, l.dates, l.followups)
        if (hasTodaysData(b, at)) await reminders.noteFresh()
      } catch {
        // 提醒设置失败不影响看内容
      }
    })()
    // 只在同步成功的次数变了的时候做
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [nSynced, phase, reminders])

  // C11：今天的待决定条数。只有手上是今天应到的数据时才告诉原生一侧；0 条到点就不提醒
  const [pending, setPending] = useState<number | null>(null)
  useEffect(() => {
    // 和 noteFresh 同一个口径：这次打开之后至少同步成功过一次，手上是今天应到的数据
    if (!reminders.available || state === null || phase !== 'ready' || pending === null || nSynced === 0) return
    if (!hasTodaysData(state.bundle, clock ? clock() : new Date())) return
    void reminders.notePending(pending).catch(() => undefined)
    // 条数变了、或者又同步成功一次时告诉原生一侧
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pending, nSynced, phase, reminders])

  // 被吊销或本机清空之后：闹钟取消，提醒设置清掉。
  const [wiped, setWiped] = useState<'repair' | 'wipe' | null>(null)
  useEffect(() => {
    if (reminders.available && phase === 'revoked') void reminders.clear().catch(() => undefined)
  }, [phase, reminders])
  const forget = async (why: 'repair' | 'wipe') => {
    await session.forget()
    await reminders.clear().catch(() => undefined)
    setWiped(why)
  }

  // 每次显示之前也查一次期限（BL-1）：过了 24 小时的内容这一次就不画，并马上清掉、删文件、给出提示
  const cacheGuard = useMemo(() => ({ overAge: () => session.cacheOverAge(), onOverAge: () => void session.checkCache() }), [session])
  // 持仓比例版：落地之前已经核对过，这里再解析一次拿到结构（同一份原文只解析一次）；期限每次显示时查
  const holdRaw = state?.holdings?.raw ?? null
  const holdDoc = useMemo(() => {
    if (holdRaw === null) return null
    const p = parseHoldings(holdRaw)
    return p.ok ? p.doc : null
  }, [holdRaw])
  const holdNote = state?.holdingsNote ?? null
  // C12：金额版同样落地之前核对过，这里再解析一次拿到结构；期限每次显示时查
  const amountsRaw = state?.amounts?.raw ?? null
  const amountsDoc = useMemo(() => {
    if (amountsRaw === null) return null
    const p = parseAmounts(amountsRaw)
    return p.ok ? p.doc : null
  }, [amountsRaw])
  const amountsNote = state?.amountsNote ?? null
  const holdings = useCallback(
    (): HoldingsInput => ({ doc: holdDoc, note: holdNote, overAge: session.holdingsOverAge(), amounts: amountsDoc, amountsNote, amountsOverAge: session.amountsOverAge() }),
    [holdDoc, holdNote, session, amountsDoc, amountsNote],
  )

  if (state === null || state.phase === 'boot') {
    return (
      <div className="mx-auto max-w-[480px] pt-[env(safe-area-inset-top)]" data-testid="boot">
        <PageHead title="QM" sub="正在读取手机上的缓存" />
      </div>
    )
  }
  if (state.phase === 'unpaired' || state.phase === 'revoked') {
    return (
      <div className="mx-auto max-w-[480px] pt-[env(safe-area-inset-top)]">
        {state.phase === 'unpaired' && wiped ? (
          <Bar tone="fix" testId="wiped-bar">
            这台手机上的设备密钥、缓存、待发的记录、使用计数和提醒设置已经清空。电脑那边仍然认旧密钥；这台设备不再用的话，请在电脑上吊销它。
            {wiped === 'repair' ? '要继续用，在电脑上生成新的配对码，在下面重新配对。' : ''}
          </Bar>
        ) : null}
        <SecurePairing>
        <Pairing
          revoked={state.phase === 'revoked'}
          onPair={async (code, name) => {
            const r = await session.pairWith(code, name)
            if (r.ok) {
              setWiped(null)
              void session.syncNow()
            }
            return r
          }}
        />
        </SecurePairing>
      </div>
    )
  }

  const last = parseTs(state.sync.last_sync_at)
  return (
    <Shell
      key={state.deviceId}
      onPending={setPending}
      bundle={state.bundle}
      cacheGuard={cacheGuard}
      holdings={holdings}
      sync={state.sync}
      now={now}
      gateway={session.gateway}
      recorder={recorder}
      unlocker={platform.unlocker}
      localZone={localZone}
      usageStore={session.usage}
      usageClock={clock}
      settings={({ queued, usage, dates, followups, unfinished }) => (
        <Settings
          reminders={reminders}
          dates={dates}
          followups={followups}
          usage={usage}
          now={now}
          live
          deviceId={state.deviceId}
          queued={queued}
          unfinished={unfinished}
          onForget={forget}
          build={BUILD}
          gatewayBase={gatewayLabel}
          keyHardware={platform.keyHardware}
          gatewayBases={gatewayList}
          selfCheck={() =>
            runSelfCheckAll({
              bases: gatewayList.length > 0 ? gatewayList : gatewayLabel ? [gatewayLabel] : [],
              // 原生一侧有 probe（只试那一个地址）；测试里的传输层只有一个地址，直接发
              probe: (i) => (platform.probe ? platform.probe(i) : platform.transport({ method: 'GET', url: `${base}/m/v1/ping`, headers: {} })),
              vpnActive: platform.vpnActive ?? (async () => null),
            })
          }
        />
      )}
      banner={<NoticeBar notice={state.notice} />}
      mePanel={({ queued }) => (
        <>
          <SecTitle>这台手机</SecTitle>
          <Group>
            <Row left="设备编号" right={<span className="num">{state.deviceId}</span>} />
            <Row left="上次同步" right={last ? `本地 ${mdhm(last, localZone)}` : '还没有同步成功过'} />
            <Row left="待发的记录" right={<span data-testid="queue-count">{queued} 条</span>} />
          </Group>
          <div className="px-gutter py-2">
            <button
              type="button"
              data-testid="sync-now"
              disabled={state.syncing}
              onClick={() => void session.syncNow()}
              className="w-full rounded-btn bg-accent py-2.5 text-body font-semibold text-on-accent disabled:opacity-45"
            >
              {state.syncing ? '正在同步' : '现在同步'}
            </button>
          </div>
          <p className="px-gutter py-2 text-caption text-sub">
            版本 {APP_VERSION}。缓存和待发的记录加密后保存在这台手机上，缓存 24 小时后自动清掉。手机丢了，在电脑上吊销这台设备。提醒、使用镜、重新配对在"设置"里。
          </p>
        </>
      )}
    />
  )
}

export default function App() {
  // 测试应用多一个验证标签，并且一打开就停在它上面。正式应用里没有这个标签。
  const [hasProbe] = useState(() => probeAvailable())
  // 装在手机里并且打包时配了网关地址：联网模式。否则只看示例数据。
  const [mode, setMode] = useState<'checking' | 'live' | 'fixture'>(() => (Capacitor.isNativePlatform() ? 'checking' : 'fixture'))
  useEffect(() => {
    let alive = true
    void liveConfigured().then((live) => {
      if (alive) setMode(live ? 'live' : 'fixture')
    })
    return () => {
      alive = false
    }
  }, [])
  const [gwLabel, setGwLabel] = useState<string | null>(null)
  const [gwList, setGwList] = useState<string[]>([])
  useEffect(() => {
    if (mode !== 'live') return
    let alive = true
    void gatewayBase().then((b) => {
      if (alive) setGwLabel(b)
    })
    void gatewayBases().then((l) => {
      if (alive) setGwList(l)
    })
    return () => {
      alive = false
    }
  }, [mode])
  if (mode === 'checking') return <div data-testid="boot" />
  return mode === 'live' ? <LiveApp platform={nativePlatform} reminders={nativeReminders} gatewayLabel={gwLabel} gatewayList={gwList} /> : <FixtureApp hasProbe={hasProbe} />
}
