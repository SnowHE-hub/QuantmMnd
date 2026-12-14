import { Capacitor } from '@capacitor/core'
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { DEFAULT_SYNC_RETRY_MS, Session, type Notice, type SessionState } from './app/session'
import { alarmLists, dueLocalDates, followUpLocalDates, hasTodaysData } from './app/reminders'
import { UNLOCK_REASON, useUnlock } from './app/unlock'
import { useUsage, type UsageStore } from './app/usage'
import { runSelfCheckAll } from './app/selfCheck'
import { usePullRefresh } from './app/pullrefresh'
import { PullIndicator } from './components/PullIndicator'
import { Skeleton } from './components/Skeleton'
import { ErrorBoundary } from './components/ErrorBoundary'
import { Card, Group, PageHead, Row, SecTitle } from './components/layout'
import { BannerReport, Button, RANK, STATUS_LABEL, Sheet, ShellBanners, TopBar, keepDates, type BannerSpec, type SysStatus, type TopTitle } from './components/ui'
import { offlineSpec } from './components/status'
import { ExampleMode } from './components/stock'
import { IconDecisions, IconJudge, IconLedger, IconMe, IconProbe, IconToday } from './components/icons'
import type { HoldingsRatioDoc, SyncState } from './contract/types'
import { MockGateway, knownFromBundle, type Gateway } from './data/gateway'
import { holdingsView, parseHoldings } from './data/holdings'
import { pairAmounts, parseAmounts, type AmountsDoc } from './data/amounts'
import { readHidden, readTodayShown, writeHidden, writeTodayShown } from './components/money'
import type { AmountsView } from './pages/Holdings'
import { actualHasPersonal, type GoTo, type TodayActual, type TodayAmount } from './pages/Today'
import { actionsView, parseActions, type ActionsDoc } from './data/holdingsActions'
import { APP_VERSION } from './copy/words'
import { receiptKey, useActualRecorder, useRecorder, type ActualRecorderOptions, type RecorderOptions } from './data/recorder'
import { EMPTY_BUNDLE, makeClock, readDoc, readLatest, type Bundle } from './data/snapshot'
import type { UsersDecisions } from './contract/types'
import { vUsersDecisions } from './contract/validate'
import { buildToday, pendingCount } from './data/today'
import { SCENARIOS, scenarioById } from './fixtures'
import { exampleActions, exampleActualKnown, exampleAmounts, exampleAttribution, exampleHoldings } from './fixtures/b5'
import { demoAsk } from './fixtures/ask'
import { parseAttribution, type AttrDoc } from './data/review'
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
import { Experiments } from './pages/Experiments'
import { Arena } from './pages/Arena'
import { StockDetail } from './pages/StockDetail'
import { AskEvidence, AskHistory, type Asker } from './pages/AskEvidence'
import { Settings, type Unfinished } from './pages/Settings'
import { Probe, probeAvailable } from './pages/Probe'
import { Today } from './pages/Today'
import type { StockFocus } from './components/TodayCard'
import { alwaysUnlocked } from './platform/memory'
import { gatewayBase, gatewayBases, liveConfigured, nativePlatform } from './platform/native'
import type { Platform, Unlocker } from './platform/types'
import { hm, md, mdhm, parseTs, beijingMdhm } from './util/time'

type Tab = 'today' | 'ledger' | 'decisions' | 'judge' | 'me' | 'probe'
type TodaySub = 'todo' | 'candidates' | 'review'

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
  { id: 'ledger', text: '持仓' },
  { id: 'decisions', text: '记录' },
  { id: 'judge', text: '记分' },
  { id: 'me', text: '我' },
]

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
  /** C13/C18：持仓行为（已经过白名单核对）。不给（undefined）就不画"昨天你做了什么"这一节 */
  actions?: ActionsDoc | null
  /** C18：持仓行为是不是已经过了 24 小时 */
  actionsOverAge?: boolean
  /** C14/C18：站长的持仓盈亏归因比例版（已经过白名单核对）。不给（undefined）或 null 就不画复盘页的第四块 */
  review?: AttrDoc | null
  /** C18：持仓盈亏归因是不是已经过了 24 小时 */
  reviewOverAge?: boolean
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

const NO_NOTICES: BannerSpec[] = []

const BUILD = typeof __QM_BUILD__ === 'undefined' ? { commit: '未知', builtAt: '未知' } : __QM_BUILD__

export function Shell({
  bundle: bundleIn,
  cacheGuard,
  sync,
  now,
  gateway,
  recorder,
  actualRecorder,
  ask: askHandler,
  unlocker,
  notices = NO_NOTICES,
  mePanel,
  settings,
  usageStore = null,
  usageClock,
  hasProbe = false,
  initialTab = 'today',
  localZone,
  holdings,
  onPending,
  syncing = false,
  loading = false,
  onRefresh,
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
  /** C18：C13 持仓行为确认的加密发件箱选项 */
  actualRecorder?: ActualRecorderOptions
  /** C18：C17 问证据的提问函数（示例模式传 demoAsk；联网模式走 gateway.ask） */
  ask?: Asker
  unlocker: Unlocker
  /** 外面给的横幅候选（同步的提示、设备被吊销）。和页面自己的并在一起，一页只画最重的一条 */
  notices?: BannerSpec[]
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
  /** 批次 2.2：手机正在同步（只传给纸面页，净值卡变淡）。示例模式不给，恒为否 */
  syncing?: boolean
  /** 批次 3（3.4）：联网模式手上没有快照、第一次同步还没结束。几页的正文换成骨架。示例模式不给 */
  loading?: boolean
  /** 批次 3（3.4）：下拉刷新松手后调的同步函数（就是“现在同步”那个）。示例模式不给：下拉只走一遍指示 */
  onRefresh?: () => unknown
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
  // C18：C13 持仓行为与 C14 复盘归因同样每次显示前查 24 小时期限
  const actionsDoc = hold.actionsOverAge ? undefined : hold.actions
  const reviewAttr = hold.reviewOverAge ? null : (hold.review ?? null)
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
    if (overAge || hold.overAge || hold.amountsOverAge || hold.actionsOverAge || hold.reviewOverAge) onOverAge?.()
  })
  const [todaySub, setTodaySub] = useState<TodaySub>('todo')
  const [decSub, setDecSub] = useState<'log' | 'reconcile'>('log')
  /** C15：记分标签下的子页：记分牌、实验；C16 加擂台 */
  const [judgeSub, setJudgeSub] = useState<'board' | 'experiments' | 'arena'>('board')
  /** 打开着的个股详情（代码）；从候选进入 */
  const [stock, setStock] = useState<string | null>(null)
  // C11：从今日卡片的"证据""反方"进来时落到哪一节
  const [stockFocus, setStockFocus] = useState<StockFocus | undefined>(undefined)
  // C11.1（主控对 Judge C11 S-8 的裁定）：从持仓行进来的个股详情，"这只票在我的持仓里"本身是个人内容：禁止截图保持开着
  const [stockPersonal, setStockPersonal] = useState(false)
  // C17：从个股详情底部进来的问证据页（代码、日期、名称）；关掉回到个股详情
  const [ask, setAsk] = useState<{ date: string; name: string | null } | null>(null)
  const openStock = (t: string, f?: StockFocus, personal = false) => {
    setStockFocus(f)
    setStockPersonal(personal)
    setAsk(null)
    setStock(t)
  }
  const [ledgerSub, setLedgerSub] = useState<'paper' | 'holdings'>('paper')
  const [meSub, setMeSub] = useState<'health' | 'settings'>('health')
  const clock = useMemo(() => makeClock(bundle, now), [bundle, now])
  // C13/C18：昨天你做了什么。有推断出的买卖卡时，今日页就算显示着个人持仓的内容（model.hasPersonal 的本义），禁止截图、要解锁
  const actualView = useMemo(() => (actionsDoc === undefined ? undefined : actionsView(actionsDoc)), [actionsDoc])
  const model = useMemo(() => {
    const m = buildToday(bundle, clock)
    return actualView !== undefined && actualHasPersonal({ view: actualView, records: {}, onConfirm: () => undefined }) ? { ...m, hasPersonal: true } : m
  }, [bundle, clock, actualView])
  // 快照的决策日志里已经有的记录（序号加哈希）：发成功的回执在那里出现之后，手机上那份就不用再留
  const knownSeqs = useMemo(() => {
    const d = readDoc<UsersDecisions>(bundle, 'me', 'decisions.json', vUsersDecisions)?.env.data
    return new Set((d?.days ?? []).flatMap((day) => day.items.map((it) => receiptKey(it.seq, it.hash))))
  }, [bundle])
  const recorderOpts = useMemo<RecorderOptions>(() => ({ ...recorder, syncKey: syncKeyOf(sync), knownSeqs, now: usageClock }), [recorder, sync, knownSeqs, usageClock])
  const { records, markSeen, commit, queued, parked, dismissParked, retryParked, saveFailed, pendingQueue } = useRecorder(gateway, sync.online, recorderOpts)
  // C18：C13 持仓行为确认经加密发件箱持久化、重试与吊销清理
  const actualRecorderOpts = useMemo<ActualRecorderOptions>(() => ({ ...actualRecorder, syncKey: syncKeyOf(sync), knownSeqs, now: usageClock }), [actualRecorder, sync, knownSeqs, usageClock])
  const { records: actualRecs, commit: commitActual, queued: actualQueued, rejectedCount: actualRejectedCount, saveFailed: actualSaveFailed } = useActualRecorder(gateway, sync.online, actualRecorderOpts)
  const actual: TodayActual | undefined = actualView === undefined ? undefined : { view: actualView, records: actualRecs, queueOffline: true, onConfirm: (c, did, note) => void commitActual(c, did, note) }
  // C18：C17 问证据的联网提问函数（四键白名单在 HttpGateway.ask 内强制）
  const liveAsk = useMemo<Asker | undefined>(
    () => (gateway.ask ? (question, code, date) => gateway.ask!({ question, code, date, client: APP_VERSION }) : undefined),
    [gateway],
  )
  const totalQueued = queued + actualQueued
  // 待发队列里的动作条数（显示回执不算一条记录）
  const pendingActs = pendingQueue.current.filter((q) => q.kind === 'act').length + actualQueued
  // 合并卡应有的条数：决策日志页判断回执是不是只写进了一部分时要用
  const expected = useMemo(() => Object.fromEntries(model.cards.filter((c) => c.merged).map((c) => [c.item_id, c.n_items])), [model])
  // 外壳一级的横幅候选：写盘失败、没记上的记录，加上外面给的（同步的提示、设备被吊销）。这些事不能只藏在某一页里；
  // 一页只画最重的一条，其余在"系统状态"弹层里列出。
  const anySaveFailed = saveFailed || actualSaveFailed
  const shellBanners = useMemo<BannerSpec[]>(() => {
    const list: BannerSpec[] = []
    if (anySaveFailed) list.push({ id: 'save-failed', kind: 'err', rank: RANK.error, title: '记录没能保存到手机上', text: '待发的记录未能保存到手机上，请勿关闭应用。正在重试保存；这时关掉应用，没发出去的记录会丢。' })
    list.push(...notices)
    if (parked.length > 0) list.push({ id: 'parked-bar', kind: 'err', rank: RANK.error, title: `有 ${parked.length} 条没记上`, text: '账本里没有它们。到"记录"页最上面看原因。' })
    return list
  }, [anySaveFailed, parked.length, notices])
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
  // C18：复盘子页存在未过期的站长归因明细（data !== null）时同样进入个人层（禁止截图 + 解锁门）；isSensitive 函数体本身保持不变
  const reviewHasPersonal = reviewAttr !== null && reviewAttr.data !== null
  const sensitive = stock !== null ? stockPersonal : isSensitive(tab, ledgerSub, (model.hasPersonal || todayAmountShown) && todaySub === 'todo' || (todaySub === 'review' && reviewHasPersonal), decSub)
  const secure = useSecureScreen(sensitive)
  const { unlock, retry } = useUnlock(sensitive, unlocker)
  const gate: SecureState = secure !== 'ok' ? secure : unlock.state
  // P3-56：“验证”标签只在带验证页的包里（联网包里是死代码，Probe 不进包）
  const tabs = __QM_PROBE__ && hasProbe ? [...TABS, { id: 'probe' as Tab, text: '验证' }] : TABS

  // 解锁门不做成横幅："再试一次"是一个操作，不能被更重的横幅挤掉。放在页面里的"需要解锁"块（规格 4.14.1）
  const gateBar =
    sensitive && gate !== 'ok' ? (
      <Card testId="gate-bar">
        <div className="text-t3 font-medium text-ink">{secure === 'failed' ? '个人内容没有显示' : '需要解锁'}</div>
        <p className="mb-0 mt-1 text-t4 text-sub">
          {secure === 'failed'
            ? '禁止截图没有打开，个人内容不显示。'
            : secure === 'pending'
              ? '正在确认禁止截图已经打开。'
              : unlock.state === 'failed'
                ? `${UNLOCK_REASON[unlock.reason]}，个人内容不显示。`
                : '正在等你用指纹或锁屏密码确认。'}
        </p>
        {secure === 'ok' && unlock.state === 'failed' ? (
          <Button variant="secondary" onClick={retry} className="mt-3" data-testid="unlock-retry">
            再试一次
          </Button>
        ) : null}
      </Card>
    ) : null

  // 个股详情不是标签，是叠在当前标签上的一页；点任何标签都回到标签本身
  const shown: Tab | 'stock' = stock !== null ? 'stock' : tab
  // 顶栏右边的状态按钮：失败 > 陈旧 > 离线 > 其他要留意的 > 正常。图标形状各不相同，同时有横幅
  const vk = model.view.kind
  const sys: SysStatus = vk === 'failed' ? 'failed' : vk === 'stale' ? 'stale' : !sync.online ? 'offline' : vk === 'missing' || vk === 'unknown' || shellBanners.length > 0 ? 'attention' : 'ok'
  const [statusOpen, setStatusOpen] = useState(false)
  // 当前这一页自己的横幅候选（陈旧、离线、失败……）。一页只画最重的一条，落选的在"系统状态"弹层里列出（规格 3.9）
  const [pageBanners, setPageBanners] = useState<BannerSpec[]>([])
  // 弹层里的清单：外壳级的、这一页的，再加"离线"（有的页没有自己的数据横幅，离线也要有去处）。同一个编号只列一次
  const offlineNote = offlineSpec(sync, localZone)
  const statusNotes = [...shellBanners, ...pageBanners, ...(offlineNote ? [offlineNote] : [])].filter((b, i, all) => all.findIndex((x) => x.id === b.id) === i)
  const titles: Record<Tab, TopTitle[]> = {
    today: [
      { id: 'todo', text: '待办', testId: 'sub-todo' },
      { id: 'candidates', text: '候选', testId: 'sub-candidates' },
      { id: 'review', text: '复盘', testId: 'sub-review' },
    ],
    ledger: [
      { id: 'paper', text: '纸面', testId: 'sub-paper' },
      { id: 'holdings', text: '我的持仓', testId: 'sub-holdings' },
    ],
    decisions: [
      { id: 'log', text: '决策日志', testId: 'sub-log' },
      { id: 'reconcile', text: '对账', testId: 'sub-reconcile' },
    ],
    judge: [
      { id: 'board', text: '记分牌', testId: 'sub-board' },
      { id: 'experiments', text: '实验', testId: 'sub-experiments' },
      { id: 'arena', text: '擂台', testId: 'sub-arena' },
    ],
    me: [
      { id: 'health', text: '系统健康', testId: 'me-health' },
      { id: 'settings', text: '设置', testId: 'me-settings' },
    ],
    probe: [{ id: 'probe', text: '验证' }],
  }
  const currentSub: Record<Tab, string> = { today: todaySub, ledger: ledgerSub, decisions: decSub, judge: judgeSub, me: meSub, probe: 'probe' }
  const selectSub = (id: string) => {
    if (tab === 'today') setTodaySub(id as TodaySub)
    else if (tab === 'ledger') setLedgerSub(id as 'paper' | 'holdings')
    else if (tab === 'decisions') setDecSub(id as 'log' | 'reconcile')
    else if (tab === 'judge') setJudgeSub(id as 'board' | 'experiments' | 'arena')
    else if (tab === 'me') setMeSub(id as 'health' | 'settings')
  }
  const openStatus = () => setStatusOpen(true)
  // 今日页里的入口：去候选、系统健康、我的持仓、纸面。只是换页，和点标签一样
  const go = (to: GoTo) => {
    if (to === 'candidates') setTodaySub('candidates')
    else if (to === 'health') {
      setMeSub('health')
      setTab('me')
    } else {
      setLedgerSub(to)
      setTab('ledger')
    }
  }
  const readyAt = parseTs(model.frame?.updated_at)
  const lastSync = parseTs(sync.last_sync_at)
  // 批次 3（3.4，规格 6.1）：切标签、切子页、打开个股详情时滚回顶部；从个股详情返回不动
  const mainRef = useRef<HTMLElement | null>(null)
  useEffect(() => {
    if (mainRef.current) mainRef.current.scrollTop = 0
  }, [tab, todaySub, ledgerSub, decSub, meSub, judgeSub])
  useEffect(() => {
    if (stock !== null && mainRef.current) mainRef.current.scrollTop = 0
  }, [stock])
  useEffect(() => {
    if (ask !== null && mainRef.current) mainRef.current.scrollTop = 0
  }, [ask])
  // 下拉刷新（规格 6.2）：只在今日、持仓、记录、记分、健康这几页；设置、个股详情、验证页没有
  const pullOn = stock === null && (tab === 'today' || tab === 'ledger' || tab === 'decisions' || tab === 'judge' || (tab === 'me' && meSub === 'health'))
  const pull = usePullRefresh({ enabled: pullOn, onRefresh })
  // 骨架屏（规格 3.11）：几页的正文换成骨架，顶栏、底部导航、设置页照旧
  const skel = loading ? <Skeleton /> : null
  return (
    <ShellBanners.Provider value={shellBanners}>
    <BannerReport.Provider value={setPageBanners}>
    <div className="qm-shell mx-auto flex h-full max-w-[480px] flex-col bg-bg">
      {stock === null ? <TopBar titles={titles[tab]} current={currentSub[tab]} onSelect={selectSub} status={sys} onStatus={openStatus} /> : null}
      <PullIndicator state={pull.state} />
      <main ref={mainRef} data-testid="shell-main" className="flex-1 overflow-y-auto overscroll-contain pb-4" {...pull.handlers}>
        {stock !== null && ask === null ? (
          <ErrorBoundary name="个股详情">
            <StockDetail bundle={bundle} clock={clock} sync={sync} localZone={localZone} ticker={stock} focus={stockFocus} onBack={() => setStock(null)} status={sys} onStatus={openStatus} onAsk={(date, name) => setAsk({ date, name })} />
          </ErrorBoundary>
        ) : null}
        {stock !== null && ask !== null ? (
          <ErrorBoundary name="问证据">
            <AskEvidence code={stock} name={ask.name} date={ask.date} onBack={() => setAsk(null)} status={sys} onStatus={openStatus} ask={askHandler ?? liveAsk} />
          </ErrorBoundary>
        ) : null}
        {shown === 'today' ? (
          <ErrorBoundary name="今日">
            <div key={todaySub} className="page-in">
            {skel ?? (todaySub === 'todo' ? (
              <Today model={model} sync={sync} now={now} localZone={localZone} records={records} secure={gate} gate={gateBar} onCommit={(card, draft) => void commit(card, draft)} onSeen={markSeen} onOpenStock={openStock} onGo={go} amount={todayAmount} actual={actual} />
            ) : todaySub === 'review' ? (
              <Review bundle={bundle} clock={clock} sync={sync} localZone={localZone} attr={reviewAttr} secure={gate} gate={gateBar} />
            ) : (
              <Candidates bundle={bundle} clock={clock} sync={sync} localZone={localZone} onOpen={(t) => openStock(t)} />
            ))}
            </div>
          </ErrorBoundary>
        ) : null}
        {shown === 'ledger' ? (
          <ErrorBoundary name="持仓">
            <div key={ledgerSub} className="page-in">
            {skel ?? (ledgerSub === 'paper' ? (
              <Paper bundle={bundle} clock={clock} sync={sync} localZone={localZone} syncing={syncing} />
            ) : (
              <Holdings
                secure={gate}
                gate={gateBar}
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
            ))}
            </div>
          </ErrorBoundary>
        ) : null}
        {shown === 'decisions' ? (
          <ErrorBoundary name="记录">
            <div key={decSub} className="page-in">
            {skel}
            {!skel && decSub === 'reconcile' ? <Reconcile bundle={bundle} clock={clock} sync={sync} localZone={localZone} /> : null}
            {!skel && decSub === 'log' ? (
            <Decisions
              bundle={bundle}
              clock={clock}
              sync={sync}
              localZone={localZone}
              secure={gate}
              gate={gateBar}
              records={records}
              parked={parked}
              expected={expected}
              onDismissParked={dismissParked}
              onRetryParked={retryParked}
            />
            ) : null}
            </div>
          </ErrorBoundary>
        ) : null}
        {shown === 'judge' ? (
          <ErrorBoundary name="记分">
            <div key={judgeSub} className="page-in">
            {skel ??
              (judgeSub === 'experiments' ? (
                <Experiments bundle={bundle} clock={clock} sync={sync} localZone={localZone} />
              ) : judgeSub === 'arena' ? (
                <Arena bundle={bundle} clock={clock} sync={sync} localZone={localZone} />
              ) : (
                <Scoreboard bundle={bundle} clock={clock} sync={sync} localZone={localZone} />
              ))}
            </div>
          </ErrorBoundary>
        ) : null}
        {__QM_PROBE__ && shown === 'probe' ? <Probe autoRun /> : null}
        {shown === 'me' ? (
          <ErrorBoundary name="我">
            <div key={meSub} className="page-in">
            {meSub === 'health' ? (
              <>
                {skel ?? <Health bundle={bundle} clock={clock} sync={sync} localZone={localZone} />}
                <div data-testid="me">{mePanel({ queued: totalQueued })}</div>
                <AskHistory />
              </>
            ) : (
              settings({
                queued: totalQueued,
                usage,
                dates: () => dueLocalDates(bundle, now),
                followups: () => followUpLocalDates(bundle, now),
                unfinished: { queued: pendingActs, stuck: parked.filter((p) => p.kind === 'stuck').length, rejected: parked.filter((p) => p.kind === 'rejected').length + actualRejectedCount },
              })
            )}
            </div>
          </ErrorBoundary>
        ) : null}
      </main>
      <nav className="flex h-16 shrink-0 border-t border-line bg-surface pb-[env(safe-area-inset-bottom)] shadow-e2" style={{ boxSizing: 'content-box' }}>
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
                setAsk(null)
                setStockPersonal(false)
                setTab(t.id)
              }}
              className={'flex min-h-12 flex-1 flex-col items-center justify-center gap-0.5 text-micro transition-colors ' + (on ? 'font-medium text-accent' : 'text-faint hover:text-sub')}
            >
              <span className={'inline-flex items-center justify-center rounded-full px-3.5 py-0.5 transition-colors ' + (on ? 'bg-accent-soft' : '')}>
                <Icon size={22} strokeWidth={on ? 2.1 : 1.8} />
              </span>
              {t.text}
            </button>
          )
        })}
      </nav>
      {statusOpen ? (
        <Sheet title="系统状态" onClose={() => setStatusOpen(false)} testId="status-sheet">
          <dl className="m-0 grid grid-cols-[auto_1fr] gap-x-4 gap-y-2" data-testid="status-rows">
            <dt>现在</dt>
            <dd className="m-0 text-right text-ink">{STATUS_LABEL[sys].replace('系统状态：', '')}</dd>
            <dt>数据日</dt>
            <dd className="num m-0 text-right text-ink">{md(model.asOf)}</dd>
            {readyAt ? (
              <>
                <dt>数据到齐</dt>
                <dd className="num m-0 text-right text-ink">{hm(readyAt, localZone)}</dd>
              </>
            ) : null}
            {model.freeze ? (
              <>
                <dt>当天定稿</dt>
                <dd className="num m-0 text-right text-ink">
                  {model.freeze.frozen} / {model.freeze.total} 项
                </dd>
              </>
            ) : null}
            <dt>上次同步</dt>
            <dd className="num m-0 text-right text-ink" data-testid="status-last-sync">
              {keepDates(lastSync ? `北京 ${beijingMdhm(lastSync)} · 本地 ${hm(lastSync, localZone)}` : '没有同步成功过')}
            </dd>
          </dl>
          {statusNotes.map((b) => (
            <p key={b.id} className="m-0" data-testid="status-note" data-note={b.id}>
              <span className="text-ink">{keepDates(b.title)}</span>
              {b.text ? <>：{keepDates(b.text)}</> : null}
            </p>
          ))}
        </Sheet>
      ) : null}
    </div>
    </BannerReport.Provider>
    </ShellBanners.Provider>
  )
}

// ---------------------------------------------------------------------------- 示例模式

/** C13：带持仓行为示例的场景 */
const ACTIONS_SCENARIO = 'actions'
/** C14：带持仓盈亏归因示例的场景 */
const REVIEW_SCENARIO = 'review'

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

  // 设备被吊销后，本地的快照整份清掉。
  const [revoked, setRevoked] = useState(false)
  const bundle = revoked ? EMPTY_BUNDLE : sc.bundle

  const gateway = useMemo(() => {
    const base = new Date(sc.now).getTime()
    const started = Date.now()
    const items = knownFromBundle(sc.bundle)
    const gw = new MockGateway(() => items, () => new Date(base + (Date.now() - started)))
    // C13：示例的持仓行为条目，模拟网关认得
    const day = readLatest(sc.bundle)?.data_date
    if (sc.id === ACTIONS_SCENARIO && day) gw.actual = exampleActualKnown(day)
    return gw
  }, [sc])
  const recorder = useMemo<RecorderOptions>(() => ({ onRevoked: () => setRevoked(true) }), [])
  const actualRecorder = useMemo<ActualRecorderOptions>(() => ({ onRevoked: () => setRevoked(true) }), [])
  // 示例的持仓比例版：编的三行，只有白名单的五个字段
  const holdings = useMemo(() => {
    const d = readLatest(sc.bundle)?.data_date
    const ratioRaw = d ? exampleHoldings(d, sc.now) : null
    const p = ratioRaw ? parseHoldings(ratioRaw) : null
    const doc = p && p.ok ? p.doc : null
    // C12：只有"含持仓金额"这个场景带金额（合成的，标"示例"）；别的场景没有金额，今日页仍可截图
    const a = sc.id === 'amounts' && ratioRaw ? parseAmounts(exampleAmounts(ratioRaw, sc.now)) : null
    const amounts = a && a.ok ? a.doc : null
    // C13：只有"昨天的持仓行为"这个场景带持仓行为（合成的，名称是"示例××"）；别的场景不画这一节
    const x = sc.id === ACTIONS_SCENARIO && d ? parseActions(exampleActions(d, sc.now)) : null
    const acts = x && x.ok ? x.doc : undefined
    // C14：只有"复盘（含归因示例）"这个场景带归因（合成的，组名是"示例××"）；别的场景复盘页不画第四块
    const r = sc.id === REVIEW_SCENARIO && d ? parseAttribution(exampleAttribution(d, sc.now)) : null
    const attr = r && r.ok ? r.doc : undefined
    return (): HoldingsInput => ({
      doc: revoked ? null : doc,
      note: null,
      overAge: false,
      amounts: revoked ? null : amounts,
      amountsNote: null,
      amountsOverAge: false,
      ...(acts !== undefined ? { actions: revoked ? null : acts } : {}),
      ...(attr !== undefined ? { review: revoked ? null : attr } : {}),
    })
  }, [sc, revoked])

  // 设计第二轮（规格 3.1、7.7）：顶栏不为"示例"留位置。示例模式的标识是每个代码旁的"示例"标签和页脚的"示例数据"
  const notices = useMemo<BannerSpec[]>(
    () => (revoked ? [{ id: 'revoked-bar', kind: 'err', rank: RANK.error, title: '设备已被吊销', text: '手机上的内容和待发的记录已经清空，要在电脑上重新配对之后才能再用。' }] : []),
    [revoked],
  )

  return (
    <ExampleMode.Provider value={true}>
    <Shell
      bundle={bundle}
      sync={sync}
      now={now}
      gateway={gateway}
      recorder={recorder}
      actualRecorder={actualRecorder}
      ask={demoAsk}
      unlocker={alwaysUnlocked}
      notices={notices}
      hasProbe={hasProbe}
      initialTab={initialTab}
      holdings={holdings}
      settings={({ queued, usage, dates }) => (
        <Settings
          reminders={noReminders}
          dates={dates}
          usage={usage}
          now={now}
          live={false}
          deviceId={null}
          queued={queued}
          build={BUILD}
          gatewayBase={null}
          debug={
            // 批次 3（3.3，规格 4.9、4.10）：示例场景的调试区挪到 设置 › 版本 的最下面，只在示例模式有
            <>
          <SecTitle>示例场景（只用于开发时看各种状态）</SecTitle>
          <div className="mx-gutter mb-3 flex flex-wrap gap-2" data-testid="scenarios" data-diagnostic>
            {SCENARIOS.map((s) => (
              <button
                key={s.id}
                type="button"
                aria-pressed={s.id === scenarioId}
                onClick={() => onScenario(s.id)}
                className={'min-h-11 min-w-11 rounded-btn border px-3 text-t5 ' + (s.id === scenarioId ? 'border-accent bg-accent-soft text-ink' : 'border-axis bg-surface text-ink')}
              >
                {s.label}
              </button>
            ))}
          </div>
          <div className="mx-gutter mb-3 flex flex-wrap items-center gap-2 text-t5 text-sub">
            <button type="button" onClick={() => setOnlineOverride(!sync.online)} className="min-h-11 min-w-11 rounded-btn border border-axis bg-surface px-3 text-ink" data-testid="toggle-online">
              {sync.online ? '示例：断开联网' : '示例：恢复联网'}
            </button>
            <button
              type="button"
              onClick={() => {
                gateway.revoked = true
              }}
              className="min-h-11 min-w-11 rounded-btn border border-axis bg-surface px-3 text-ink"
              data-testid="simulate-revoke"
            >
              示例：吊销这台设备
            </button>
            <span data-testid="queue-count">待提交 {queued} 条</span>
          </div>
            </>
          }
        />
      )}
      mePanel={() => null}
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

/** 同步的五种提示 → 横幅候选。电脑给的原因不上页面，写在"系统状态"弹层的那一行里 */
export function noticeSpecs(notice: Notice | null): BannerSpec[] {
  if (notice === null) return []
  switch (notice.kind) {
    case 'clock':
      // 时间不准时同步不上，这一条顶替"离线"横幅：它说了该怎么办。
      // D30：也排在"数据不是今天的"前面，两条同时成立时顶部显示这一条，"数据不是今天的"进系统状态弹层
      return [{ id: 'notice-clock', kind: 'warn', rank: RANK.clock, icon: 'clock', title: '手机时间不准', text: '手机时间与电脑相差过大，电脑拒绝了请求。打开"自动设置时间"后再同步。' }]
    case 'tls':
      return [{ id: 'notice-tls', kind: 'err', rank: RANK.error, title: '连接不安全，已断开', text: '家里电脑的证书没有通过校验，没有连接。换一个网络再试；如果你不在家，可以先关掉 Wi-Fi。' }]
    case 'rejected':
      return [{ id: 'notice-rejected', kind: 'err', rank: RANK.error, title: '这次同步的内容有问题，没有采用', text: '手机上还是上一次的内容。', raw: notice.message }]
    case 'cache_expired':
      // 内容被清掉之后各页都是空的；这一条说明了原因，排在各页自己的"暂时没有"前面
      return [{ id: 'notice-expired', kind: 'warn', rank: RANK.error, title: '内容已过期并清除', text: '手机上的内容超过 24 小时，已经清掉。联网同步后重新显示。' }]
    case 'refused':
      return [{ id: 'notice-refused', kind: 'warn', rank: RANK.other, title: '电脑拒绝了请求', text: '稍后再同步一次。', raw: notice.message }]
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
  // 批次 3（3.4）：同步完一次（成功或失败）的设备。一次同步正在进行时再调 syncNow 会直接返回，所以要看返回后会话是不是还在同步
  const [syncedFor, setSyncedFor] = useState<string | null>(null)
  const syncNow = useCallback(
    () =>
      session.syncNow().finally(() => {
        if (!session.state.syncing && session.state.phase === 'ready') setSyncedFor(session.state.deviceId)
      }),
    [session],
  )
  const [now, setNow] = useState(() => (clock ? clock() : new Date()))

  useEffect(() => {
    let alive = true
    void session.boot().then(() => {
      if (alive) void syncNow()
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
      void session.checkCache().then(() => syncNow())
    }
    document.addEventListener('visibilitychange', onVis)
    return () => {
      alive = false
      window.clearInterval(t)
      document.removeEventListener('visibilitychange', onVis)
      session.dispose()
    }
  }, [session, clock, tickMs, syncNow])

  const recorder = useMemo<RecorderOptions>(
    () => ({ onRevoked: () => void session.revoke(), onRejected: (e) => session.noteRejected(e), persist: session.queue, parkedStore: session.parked, sentStore: session.receipts }),
    [session],
  )
  const actualRecorder = useMemo<ActualRecorderOptions>(
    () => ({ onRevoked: () => void session.revoke(), onRejected: (e) => session.noteRejected(e), persist: session.actualQueue, sentStore: session.actualReceipts, rejectedStore: session.actualRejected }),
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
  // C18：持仓行为（C13）与复盘归因（C14）同样落地前已过白名单校验；期限每次显示前查
  const actionsRaw = state?.actions?.raw ?? null
  const actionsDoc = useMemo(() => {
    if (actionsRaw === null) return null
    const p = parseActions(actionsRaw)
    return p.ok ? p.doc : null
  }, [actionsRaw])
  const reviewRaw = state?.reviewAttr?.raw ?? null
  const reviewDoc = useMemo(() => {
    if (reviewRaw === null) return null
    const p = parseAttribution(reviewRaw)
    if (!p.ok) return null
    if (p.doc.status === 'missing' && p.doc.data === null) return null
    return p.doc
  }, [reviewRaw])
  const holdings = useCallback(
    (): HoldingsInput => ({
      doc: holdDoc,
      note: holdNote,
      overAge: session.holdingsOverAge(),
      amounts: amountsDoc,
      amountsNote,
      amountsOverAge: session.amountsOverAge(),
      ...(actionsDoc !== null ? { actions: actionsDoc, actionsOverAge: session.actionsOverAge() } : {}),
      ...(reviewDoc !== null ? { review: reviewDoc, reviewOverAge: session.reviewAttrOverAge() } : {}),
    }),
    [holdDoc, holdNote, session, amountsDoc, amountsNote, actionsDoc, reviewDoc],
  )

  const notice = state?.notice ?? null
  const liveNotices = useMemo(() => noticeSpecs(notice), [notice])

  // 批次 3（3.4，规格 3.11）：骨架只在手上没有快照、这台设备这次打开后的第一次同步还没结束时出现。
  // 记下哪台设备已经同步完一次（成功或失败）；重新配对之后按新设备重新算
  const loading = state !== null && state.phase === 'ready' && state.bundle.latestRaw === null && syncedFor !== state.deviceId

  if (state === null || state.phase === 'boot') {
    return (
      <div className="mx-auto max-w-[480px] pt-[env(safe-area-inset-top)]" data-testid="boot">
        <PageHead title="QM" sub="正在读取手机上的缓存" />
        <Skeleton />
      </div>
    )
  }
  if (state.phase === 'unpaired' || state.phase === 'revoked') {
    return (
      <div className="mx-auto max-w-[480px] pt-[env(safe-area-inset-top)]">
        {state.phase === 'unpaired' && wiped ? (
          <p data-testid="wiped-bar" className="mx-gutter mb-3 mt-4 px-1 text-t5 text-sub">
            这台手机上的设备密钥、缓存、待发的记录、使用计数和提醒设置已经清空。电脑那边仍然认旧密钥；这台设备不再用的话，请在电脑上吊销它。
            {wiped === 'repair' ? '要继续用，在电脑上生成新的配对码，在下面重新配对。' : ''}
          </p>
        ) : null}
        <SecurePairing>
        <Pairing
          revoked={state.phase === 'revoked'}
          onPair={async (code, name) => {
            const r = await session.pairWith(code, name)
            if (r.ok) {
              setWiped(null)
              void syncNow()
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
      syncing={state.syncing}
      loading={loading}
      onRefresh={syncNow}
      now={now}
      gateway={session.gateway}
      recorder={recorder}
      actualRecorder={actualRecorder}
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
          lastSync={last ? mdhm(last, localZone) : null}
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
      notices={liveNotices}
      mePanel={({ queued }) => (
        <>
          <SecTitle>这台手机</SecTitle>
          <Group>
            <Row left="设备编号" right={<span className="num">{state.deviceId}</span>} />
            <Row left="上次同步" right={last ? mdhm(last, localZone) : '没有同步成功过'} />
            <Row left="待提交的记录" right={<span data-testid="queue-count">{queued} 条</span>} />
          </Group>
          <div className="mx-gutter mb-3">
            <Button variant="secondary" data-testid="sync-now" disabled={state.syncing} onClick={() => void syncNow()} className="w-full">
              {state.syncing ? '正在同步' : '现在同步'}
            </Button>
          </div>
        </>
      )}
    />
  )
}

/**
 * S12（D20；批次 3 预登记第 22 节）：打开时进哪种模式。装在手机里并且打包时配了网关地址：联网模式（两种包都一样）。
 * 否则示例包进示例模式；联网包（`npm run build`）没有示例模式，只说明打不开。
 */
export type EntryMode = 'live' | 'fixture' | 'noconfig'
export function entryMode(exampleBuild: boolean, native: boolean, configured: boolean): EntryMode {
  if (native && configured) return 'live'
  return exampleBuild ? 'fixture' : 'noconfig'
}

export default function App() {
  // 测试应用多一个验证标签，并且一打开就停在它上面。正式应用里没有这个标签。
  // P3-56：联网包里不带验证页，这里恒为假
  const [hasProbe] = useState(() => __QM_PROBE__ && probeAvailable())
  const [mode, setMode] = useState<'checking' | EntryMode>(() => (Capacitor.isNativePlatform() ? 'checking' : entryMode(__QM_EXAMPLE__, false, false)))
  useEffect(() => {
    let alive = true
    void liveConfigured().then((live) => {
      if (alive) setMode(entryMode(__QM_EXAMPLE__, Capacitor.isNativePlatform(), live))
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
  if (mode === 'live') return <LiveApp platform={nativePlatform} reminders={nativeReminders} gatewayLabel={gwLabel} gatewayList={gwList} />
  // 联网包里这一支是死代码：示例外壳和 fixtures 都不进包
  if (__QM_EXAMPLE__ && mode === 'fixture') return <FixtureApp hasProbe={hasProbe} />
  // P3-56：验证包（不带示例）装在测试应用里：直接是验证页
  if (__QM_PROBE__ && hasProbe) {
    return (
      <div className="mx-auto max-w-[480px] pt-[env(safe-area-inset-top)]" data-testid="probe-app">
        <Probe autoRun />
      </div>
    )
  }
  return (
    <div className="mx-auto max-w-[480px] pt-[env(safe-area-inset-top)]" data-testid="no-gateway">
      <PageHead title="QM" sub="这个安装包里没有家里电脑的地址，打不开。" />
    </div>
  )
}
