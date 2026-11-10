import { useEffect, useMemo, useState } from 'react'
import { ErrorBoundary } from './components/ErrorBoundary'
import { PageHead } from './components/layout'
import { Bar, EmptyState } from './components/status'
import type { SyncState } from './contract/types'
import { APP_VERSION } from './copy/words'
import { MockGateway, type KnownItem } from './data/gateway'
import { useRecorder } from './data/recorder'
import { makeClock } from './data/snapshot'
import { buildToday } from './data/today'
import { SCENARIOS, scenarioById } from './fixtures'
import { useSecureScreen } from './native/privacyScreen'
import { Decisions } from './pages/Decisions'
import { Health } from './pages/Health'
import { Holdings } from './pages/Holdings'
import { Paper } from './pages/Paper'
import { Probe, probeAvailable } from './pages/Probe'
import { Today } from './pages/Today'
import { beijingMdhm } from './util/time'

type Tab = 'today' | 'ledger' | 'decisions' | 'judge' | 'me' | 'probe'

const TABS: { id: Tab; text: string }[] = [
  { id: 'today', text: '今日' },
  { id: 'ledger', text: '账本' },
  { id: 'decisions', text: '决策' },
  { id: 'judge', text: '裁判' },
  { id: 'me', text: '我' },
]

function NotBuilt({ title }: { title: string }) {
  return (
    <div>
      <PageHead title={title} />
      <EmptyState title="这一页还没有做" lead="不是系统出了问题。" reasons={['记分牌和实验记录排在后面的阶段']} />
    </div>
  )
}

/**
 * 哪些页面需要禁止截图。原生一侧默认是开的，这里只列出"明确没有个人层内容"的情形，
 * 其余一律要求保护：
 *   今日页：只有在没有任何个人持仓卡时才算安全；
 *   账本：纸面账本安全，我的持仓不安全；
 *   决策日志：不安全；裁判、我、验证：安全。
 */
export function isSensitive(tab: Tab, ledgerSub: 'paper' | 'holdings', todayHasPersonal: boolean): boolean {
  switch (tab) {
    case 'today':
      return todayHasPersonal
    case 'ledger':
      return ledgerSub === 'holdings'
    case 'judge':
    case 'me':
    case 'probe':
      return false
    default:
      return true
  }
}

function Shell({
  scenarioId,
  onScenario,
  hasProbe,
  initialTab,
}: {
  scenarioId: string
  onScenario: (id: string) => void
  hasProbe: boolean
  initialTab: Tab
}) {
  const sc = scenarioById(scenarioId)
  const [tab, setTab] = useState<Tab>(initialTab)
  const [ledgerSub, setLedgerSub] = useState<'paper' | 'holdings'>('paper')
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

  const clock = useMemo(() => makeClock(sc.bundle, now), [sc, now])
  const model = useMemo(() => buildToday(sc.bundle, clock), [sc, clock])

  const gateway = useMemo(() => {
    const base = new Date(sc.now).getTime()
    const started = Date.now()
    const items = (): KnownItem[] =>
      buildToday(sc.bundle, makeClock(sc.bundle, new Date(sc.now))).cards.map((c) => ({
        item_id: c.item_id,
        view_ref: c.view_ref,
        result_visible_at: c.result_visible_at,
        act_deadline: c.act_deadline,
        n_items: c.n_items,
      }))
    return new MockGateway(items, () => new Date(base + (Date.now() - started)))
  }, [sc])
  const { records, markSeen, commit, queued } = useRecorder(gateway, sync.online)

  const secure = useSecureScreen(isSensitive(tab, ledgerSub, model.hasPersonal))
  const tabs = hasProbe ? [...TABS, { id: 'probe' as Tab, text: '验证' }] : TABS

  const fixtureBar = (
    <Bar tone="fix" testId="fixture-bar">
      示例数据，不是系统输出，也不是任何人的持仓。场景：{sc.label} · 示例时钟 北京 {beijingMdhm(now)}
    </Bar>
  )

  return (
    <div className="mx-auto flex h-full max-w-[480px] flex-col bg-paper">
      <main className="flex-1 overflow-y-auto pb-2.5 pt-[env(safe-area-inset-top)]">
        {tab === 'today' ? (
          <ErrorBoundary name="今日">
            {fixtureBar}
            <Today model={model} sync={sync} now={now} records={records} secure={secure} onCommit={(card, draft) => void commit(card, draft)} onSeen={markSeen} />
          </ErrorBoundary>
        ) : null}
        {tab === 'ledger' ? (
          <ErrorBoundary name="账本">
            {fixtureBar}
            <div className="mx-3 mt-2.5 flex overflow-hidden rounded-lg border border-line">
              {(
                [
                  ['paper', '纸面'],
                  ['holdings', '我的持仓'],
                ] as ['paper' | 'holdings', string][]
              ).map(([id, text]) => (
                <button
                  key={id}
                  type="button"
                  aria-pressed={ledgerSub === id}
                  onClick={() => setLedgerSub(id)}
                  className={'flex-1 py-1.5 text-center text-[12.5px] ' + (ledgerSub === id ? 'bg-accent-soft font-semibold text-accent' : 'text-sub')}
                >
                  {text}
                </button>
              ))}
            </div>
            {ledgerSub === 'paper' ? <Paper bundle={sc.bundle} clock={clock} sync={sync} /> : <Holdings secure={secure} />}
          </ErrorBoundary>
        ) : null}
        {tab === 'decisions' ? (
          <ErrorBoundary name="决策日志">
            {fixtureBar}
            <Decisions bundle={sc.bundle} clock={clock} sync={sync} secure={secure} records={records} />
          </ErrorBoundary>
        ) : null}
        {tab === 'judge' ? <NotBuilt title="裁判" /> : null}
        {tab === 'probe' ? <Probe autoRun /> : null}
        {tab === 'me' ? (
          <ErrorBoundary name="我">
            {fixtureBar}
            <Health bundle={sc.bundle} clock={clock} sync={sync} />
            <div data-testid="me">
              <div className="px-[14px] pb-1 pt-4 text-xs tracking-wider text-sub">示例场景（只用于开发时看各种状态）</div>
              <div className="flex flex-wrap gap-1.5 px-[14px] py-1">
                {SCENARIOS.map((s) => (
                  <button
                    key={s.id}
                    type="button"
                    aria-pressed={s.id === scenarioId}
                    onClick={() => onScenario(s.id)}
                    className={'rounded-md border px-[9px] py-1 text-xs ' + (s.id === scenarioId ? 'border-accent bg-accent text-white' : 'border-line bg-paper')}
                  >
                    {s.label}
                  </button>
                ))}
              </div>
              <div className="flex items-center gap-2 px-[14px] py-2 text-xs text-sub">
                <button type="button" onClick={() => setOnlineOverride(!sync.online)} className="rounded-md border border-line px-[9px] py-1" data-testid="toggle-online">
                  {sync.online ? '示例：断开联网' : '示例：恢复联网'}
                </button>
                <span data-testid="queue-count">待发 {queued} 条（只在内存里，关掉应用就没了）</span>
              </div>
              <p className="px-[14px] py-2 text-xs text-sub">版本 {APP_VERSION} · 本版本不联网，只读示例数据。通知、使用镜、设置还没有做。</p>
            </div>
          </ErrorBoundary>
        ) : null}
      </main>
      <nav className="flex border-t border-line bg-paper pb-[env(safe-area-inset-bottom)]">
        {tabs.map((t) => (
          <button
            key={t.id}
            type="button"
            aria-current={t.id === tab ? 'page' : undefined}
            onClick={() => setTab(t.id)}
            className={'flex-1 pb-2.5 pt-[9px] text-center text-xs ' + (t.id === tab ? 'font-semibold text-accent' : 'text-sub')}
          >
            {t.text}
          </button>
        ))}
      </nav>
    </div>
  )
}

export default function App() {
  // 测试应用多一个验证标签，并且一打开就停在它上面。正式应用里没有这个标签。
  const [hasProbe] = useState(() => probeAvailable())
  const [scenarioId, setScenarioId] = useState('ok')
  // 换场景等于换了一份快照：整棵树重建，记录和队列清空。
  return <Shell key={scenarioId} scenarioId={scenarioId} onScenario={setScenarioId} hasProbe={hasProbe} initialTab={hasProbe ? 'probe' : 'today'} />
}
