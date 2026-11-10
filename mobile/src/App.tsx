import { useEffect, useMemo, useState } from 'react'
import { Bar, EmptyState } from './components/status'
import { deriveViewState, showsContent } from './contract/viewState'
import { MockGateway } from './data/gateway'
import { useRecorder } from './data/recorder'
import { loadToday } from './data/snapshot'
import { SCENARIOS, scenarioById } from './fixtures'
import { beijingMdhm } from './util/time'
import { useSecureScreen } from './native/privacyScreen'
import { Holdings } from './pages/Holdings'
import { Probe, probeAvailable } from './pages/Probe'
import { Today } from './pages/Today'
import { APP_VERSION } from './copy/words'

type Tab = 'today' | 'ledger' | 'decisions' | 'judge' | 'me' | 'probe'

const TABS: { id: Tab; text: string }[] = [
  { id: 'today', text: '今日' },
  { id: 'ledger', text: '账本' },
  { id: 'decisions', text: '决策' },
  { id: 'judge', text: '裁判' },
  { id: 'me', text: '我' },
]

function TodayHost({ scenarioId }: { scenarioId: string }) {
  const sc = scenarioById(scenarioId)
  const snap = useMemo(() => loadToday(sc.raw), [sc])
  // 示例时钟：从示例的"现在"起，按真实流逝往前走。
  const [now, setNow] = useState(() => new Date(sc.now))
  useEffect(() => {
    const base = new Date(sc.now).getTime()
    const started = Date.now()
    setNow(new Date(base))
    const t = window.setInterval(() => setNow(new Date(base + (Date.now() - started))), 15000)
    return () => window.clearInterval(t)
  }, [sc])

  const gateway = useMemo(() => {
    const base = new Date(sc.now).getTime()
    const started = Date.now()
    return new MockGateway(
      () => snap?.env.data?.cards ?? [],
      () => new Date(base + (Date.now() - started)),
    )
  }, [sc, snap])
  const { records, markSeen, commit } = useRecorder(gateway, sc.sync.online)

  // 今日页上显示着个人持仓卡时，同样禁止截图。失败、缺失、未知时不显示卡片，也就不需要。
  const shown = snap && showsContent(deriveViewState(snap.env)) ? (snap.env.data?.cards ?? []) : []
  const hasPersonal = shown.some((c) => c.section === 'personal_diagnosis')
  useSecureScreen(hasPersonal)

  return (
    <>
      <Bar tone="fix" testId="fixture-bar">
        示例数据，不是系统输出，也不是任何人的持仓。场景：{sc.label} · 示例时钟 北京 {beijingMdhm(now)}
      </Bar>
      <Today
        envelope={snap ? snap.env : null}
        sync={sc.sync}
        now={now}
        records={records}
        onCommit={(card, draft) => void commit(card, draft)}
        onSeen={markSeen}
      />
    </>
  )
}

function NotBuilt({ title }: { title: string }) {
  return (
    <div>
      <div className="border-b border-line px-[14px] pb-2.5 pt-[14px]">
        <h3 className="m-0 text-base font-semibold">{title}</h3>
      </div>
      <EmptyState title="这一页还没有做" lead="不是系统出了问题。" reasons={['这个版本只做了今日页和记录', '其余页面排在后面的阶段']} />
    </div>
  )
}

function Me({ scenarioId, onScenario }: { scenarioId: string; onScenario: (id: string) => void }) {
  return (
    <div data-testid="me">
      <div className="border-b border-line px-[14px] pb-2.5 pt-[14px]">
        <h3 className="m-0 text-base font-semibold">我</h3>
        <div className="mt-0.5 text-[12.5px] text-sub">版本 {APP_VERSION} · 本版本不联网，只读示例数据</div>
      </div>
      <div className="px-[14px] pb-1 pt-3 text-xs tracking-wider text-sub">示例场景（只用于开发时看各种状态）</div>
      <div className="flex flex-wrap gap-1.5 px-[14px] py-1">
        {SCENARIOS.map((s) => (
          <button
            key={s.id}
            type="button"
            aria-pressed={s.id === scenarioId}
            onClick={() => onScenario(s.id)}
            className={
              'rounded-md border px-[9px] py-1 text-xs ' +
              (s.id === scenarioId ? 'border-accent bg-accent text-white' : 'border-line bg-paper')
            }
          >
            {s.label}
          </button>
        ))}
      </div>
      <p className="px-[14px] py-2 text-xs text-sub">
        选好之后回到今日页看。系统健康、通知、使用镜、设置还没有做。
      </p>
    </div>
  )
}

export default function App() {
  // 测试应用多一个验证标签，并且一打开就停在它上面。正式应用里没有这个标签。
  const [hasProbe] = useState(() => probeAvailable())
  const [tab, setTab] = useState<Tab>(hasProbe ? 'probe' : 'today')
  const tabs = hasProbe ? [...TABS, { id: 'probe' as Tab, text: '验证' }] : TABS
  const [scenarioId, setScenarioId] = useState('ok')

  return (
    <div className="mx-auto flex h-full max-w-[480px] flex-col bg-paper">
      <main className="flex-1 overflow-y-auto pb-2.5 pt-[env(safe-area-inset-top)]">
        {tab === 'today' ? <TodayHost key={scenarioId} scenarioId={scenarioId} /> : null}
        {tab === 'ledger' ? <Holdings /> : null}
        {tab === 'decisions' ? <NotBuilt title="决策" /> : null}
        {tab === 'judge' ? <NotBuilt title="裁判" /> : null}
        {tab === 'probe' ? <Probe autoRun /> : null}
        {tab === 'me' ? <Me scenarioId={scenarioId} onScenario={setScenarioId} /> : null}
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
