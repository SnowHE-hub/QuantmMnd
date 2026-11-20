import { useEffect, useRef, useState, type ReactNode } from 'react'
import { selfCheckText, type SelfCheckResult } from '../app/selfCheck'
import { DEFAULT_REMINDERS, alarmLists, settingsError, type ReminderSettings } from '../app/reminders'
import { beijingDate, summarize, type UsageLog } from '../app/usage'
import { FixedStatement } from '../components/FixedStatement'
import { Group, Lead, Row, RowButton, SecTitle } from '../components/layout'
import { IconChevronLeft } from '../components/icons'
import { useBackLayer } from '../app/backstack'
import { haptic } from '../app/haptics'
import { Bar } from '../components/status'
import { Button, InfoButton, PageBanner, Sheet } from '../components/ui'
import { shown } from '../copy/display'
import { ABOUT_LINES, APP_VERSION, DEADMAN_TEXT, NOTIFY_TITLE, PUBLIC_TEXT, reminderText } from '../copy/words'
import type { ReminderStatus, Reminders } from '../native/reminders'

// 设置页（"我"标签下；规格 4.10，批次 3 的 3.3）。标准设置列表三组：提醒、这台手机、关于；
// 提醒的工作方式、连接自检、使用情况、关于与隐私、版本（诊断信息）各是二级页。开关和时间即时保存，没有“保存”按钮。
// 这一页没有个人层内容：提醒的钟点、使用次数、版本号。

export interface BuildInfo {
  commit: string
  builtAt: string
}

/** 交易时段打开占比的两条线：观察期门槛 20%（执行计划 5.3），连续一周超过 40% 是停止条件（5.4） */
export const SHARE_TARGET = 0.2
export const SHARE_STOP = 0.4

const pct = (x: number) => `${Math.round(x * 100)}%`
const minutes = (ms: number) => `${Math.round(ms / 60000)} 分钟`

function RemindersBlock({ reminders, dates, followups, how }: { reminders: Reminders; dates: () => string[]; followups?: () => string[]; /** “提醒是怎么工作的 ›”那一行 */ how: ReactNode }) {
  const [st, setSt] = useState<ReminderStatus | null>(null)
  const [draft, setDraft] = useState<ReminderSettings>(DEFAULT_REMINDERS)
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null)
  // 连着改几下时一次一次按顺序交给原生薄层，免得先发的晚回来、把后改的盖掉
  const chain = useRef<Promise<void>>(Promise.resolve())
  // P3-52：最新的一份（已经交给保存链的）。每次改动只带改了的那一项，合并到这里，不靠这一次渲染时的 draft
  const latest = useRef<ReminderSettings>(DEFAULT_REMINDERS)
  // P3-54：系统里的设置读回来没有；读回来之前用户改的项先暂存在这里（只记改了的那几项），读回后合并到读回的值上再交出去
  const loaded = useRef(false)
  const early = useRef<Partial<ReminderSettings>>({})
  // 交给保存链（save 在下面定义；这里用 ref 转一手，读回时也能交）
  const enqueue = useRef<(next: ReminderSettings) => void>(() => undefined)

  useEffect(() => {
    if (!reminders.available) return
    let alive = true
    loaded.current = false
    early.current = {}
    const apply = (read: ReminderSettings) => {
      if (!alive) return
      loaded.current = true
      const patch = early.current
      early.current = {}
      // 没改的项用读回的值，改了的用用户的
      const merged = { ...read, ...patch }
      latest.current = merged
      setDraft(merged)
      if (Object.keys(patch).length > 0) enqueue.current(merged)
    }
    void reminders.status().then(
      (s) => {
        if (!alive) return
        setSt(s)
        // 从没设过：钟点先填缺省值，开关是关的，要用户自己打开
        apply({ enabled: s.enabled, reminder: s.reminder ?? DEFAULT_REMINDERS.reminder, deadman: s.deadman ?? DEFAULT_REMINDERS.deadman })
      },
      // 读不回来：原生一侧本身坏了。没改的项只能用缺省值
      () => apply(DEFAULT_REMINDERS),
    )
    return () => {
      alive = false
    }
  }, [reminders])

  if (!reminders.available) {
    return (
      <div data-testid="reminders-unavailable">
        <Group>{how}</Group>
      </div>
    )
  }

  // 即时保存（规格 4.10）：开关一拨、时间一改就存；时间不合规时不存，写明原因。保存成功给一次轻触感，不出轻提示
  const save = async (next: ReminderSettings) => {
    const err = settingsError(next)
    if (err) {
      setMsg({ ok: false, text: shown(err) })
      return
    }
    try {
      // 手上没有日历时不交名单（P3-1）：原生保留原来的，不会把空名单当成"每天都提醒"
      const l = alarmLists(dates(), followups?.())
      let s = await reminders.configure(next, l.dates, l.followups)
      // 打开提醒而系统还不让发通知：这时才问一次
      if (next.enabled && !s.notificationsAllowed) s = await reminders.requestPermission()
      setSt(s)
      setMsg(null)
      haptic('light') // 规格 4.10、6.3：开关行保存成功
    } catch {
      setMsg({ ok: false, text: '没有保存成功' })
    }
  }
  enqueue.current = (next: ReminderSettings) => {
    chain.current = chain.current.then(() => save(next))
  }
  const change = (patch: Partial<ReminderSettings>) => {
    setMsg(null)
    if (!loaded.current) {
      // 还没读回系统里的设置：先暂存，页面照样显示用户改的值，不交给原生
      early.current = { ...early.current, ...patch }
      setDraft({ ...latest.current, ...early.current })
      return
    }
    const next = { ...latest.current, ...patch }
    latest.current = next
    setDraft(next)
    enqueue.current(next)
  }

  const time = (key: 'reminder' | 'deadman', label: string, testId: string, sub?: string) => (
    <label className="flex min-h-14 items-center justify-between gap-3 border-b border-line px-4 py-2 text-t3 text-ink last:border-b-0">
      <span>
        {label}
        {sub ? <span className="block text-t5 text-sub">{sub}</span> : null}
      </span>
      <input
        type="time"
        data-testid={testId}
        value={draft[key] ?? ''}
        onChange={(e) => change({ [key]: e.target.value === '' ? null : e.target.value })}
        className="num min-h-11 rounded-inner border border-axis bg-surface px-2 text-t4 text-ink"
      />
    </label>
  )

  return (
    <div data-testid="reminders">
      <Group>
        <label className="flex min-h-14 items-center justify-between gap-3 border-b border-line px-4 py-2 text-t3 text-ink last:border-b-0">
          <span>
            待决定提醒
            <span className="block text-t5 text-sub">今天有待决定的事才提醒</span>
          </span>
          <input type="checkbox" role="switch" data-testid="reminders-enabled" checked={draft.enabled} onChange={(e) => change({ enabled: e.target.checked })} className="h-6 w-6 accent-accent" />
        </label>
        {time('reminder', '提醒时间', 'reminder-time')}
        {time('deadman', '没收到数据时提醒我', 'deadman-time', '到这个时间还没同步到今天的数据就提醒')}
        {how}
      </Group>
      {msg ? (
        <Bar tone={msg.ok ? 'fix' : 'amber'} testId="reminders-msg">
          {msg.text}
        </Bar>
      ) : null}
      {st && st.enabled && !st.notificationsAllowed ? (
        <Bar tone="amber" testId="reminders-blocked">
          系统没有允许通知，提醒到点也不会出现。
          <Button variant="secondary" data-testid="reminders-allow" onClick={() => void reminders.requestPermission().then(setSt)} className="mt-2">
            去允许
          </Button>
        </Bar>
      ) : null}
    </div>
  )
}

/** C11：提醒的规则（有没有原生薄层都写出来，让人看得懂什么时候会收到通知） */
function ReminderRules() {
  // C11.1（Judge C11 审美 5）：拆成"什么时候提醒 / 什么时候不提醒 / 已知限制"三个小列表
  const li = 'relative pl-3 before:absolute before:left-0 before:content-["·"]'
  return (
    <div className="mx-gutter mb-3 px-1 text-t5 text-sub" data-testid="reminders-explain">
      <div data-testid="reminders-when" className="font-medium text-ink">什么时候提醒</div>
      <ul className="m-0 mt-0.5 list-none space-y-0.5 p-0">
        <li className={li}>手机同步到今天的数据之后，在本地数出还要你决定几条（已经在手机上记下的不算），有待决定才发，通知里写条数，例如"{NOTIFY_TITLE}：{reminderText(3)}"。</li>
        <li className={li}>锁屏上只显示"{NOTIFY_TITLE}：{PUBLIC_TEXT}"，不带条数；解锁之后才看得到条数。</li>
        <li className={li}>到"没收到数据时提醒我"的时间，今天的数据仍然没有同步到，发"{NOTIFY_TITLE}：{DEADMAN_TEXT}"。</li>
        <li className={li} data-testid="reminders-followup">
          周五（或节前最后一个交易日）的待决定项，到下一个交易日早上还有没决定的，再提醒一次，还是上面那一句。条数按手机上一次数出来的算：周末在手机上记完了，就不再提醒。
        </li>
      </ul>
      <div data-testid="reminders-when-not" className="mt-2 font-medium text-ink">什么时候不提醒</div>
      <ul className="m-0 mt-0.5 list-none space-y-0.5 p-0">
        <li className={li}>0 条待决定：到点就不提醒。</li>
        <li className={li}>到提醒时间还没同步到今天的数据：不知道有几条，这一条不发，由"没收到数据"那一条管；同步到了，那一条就不发。</li>
        <li className={li}>周末和节假日当天的早上没有新数据，两条都不发；节后第一个交易日的早上，没有待决定的也不发，"没收到数据"那一条也不发。</li>
      </ul>
      <div data-testid="reminders-limits" className="mt-2 font-medium text-ink">可能收不到的情况</div>
      <ul className="m-0 mt-0.5 list-none space-y-0.5 p-0">
        <li className={li}>条数只在这台手机上数，本地通知不经过任何服务器，里面没有代码、价格、金额。实际情况以打开之后今日页和系统健康页显示的为准。</li>
        <li className={li}>用的是不精确闹钟，系统省电时可能晚到几分钟到十几分钟。</li>
        <li className={li}>有的手机系统还要在系统设置里允许这个应用自启动和后台运行，否则可能收不到。</li>
      </ul>
    </div>
  )
}

function UsageBlock({ usage, now }: { usage: UsageLog; now: Date }) {
  const s = summarize(usage, beijingDate(now), 7)
  return (
    <div data-testid="usage">
      <Group>
      <Row left="最近 7 天打开" right={<span className="num">{s.opens} 次</span>} />
      <Row
        left="其中在北京交易时段"
        right={<span className="num">{s.share === null ? '没有记录' : `${s.opensTrading} 次，占 ${pct(s.share)}`}</span>}
      />
      <Row left="停留" right={<span className="num">{s.opens === 0 ? '没有记录' : `${minutes(s.ms)}，其中交易时段 ${minutes(s.msTrading)}`}</span>} />
      </Group>
      {s.share !== null && s.share > SHARE_STOP ? (
        <Bar tone="amber" testId="usage-warn">
          最近 7 天有 {pct(s.share)} 的打开发生在交易时段，超过了 {pct(SHARE_STOP)}。这个应用是给盘前看的；盘中反复打开说明它可能在把你往盯盘的方向带。
        </Bar>
      ) : s.share !== null && s.share > SHARE_TARGET ? (
        <Bar tone="fix" testId="usage-note">
          最近 7 天交易时段的打开占 {pct(s.share)}，高于观察期的目标 {pct(SHARE_TARGET)}。
        </Bar>
      ) : null}
      <p className="mx-gutter mb-3 mt-0 px-1 text-t5 text-sub">
        只记打开次数和停留时间，按北京日期分天，只留最近 60 天。只记在这台手机上，不上传；不记你看了哪一页、哪张卡。交易时段指交易日的北京 09:30 到 11:30、13:00 到 15:00。
      </p>
    </div>
  )
}

type Pending = 'repair' | 'wipe' | null

/** 发件箱和"没记成的记录"区里各有几条：清空之前要告诉用户（Judge C4 I-3） */
export interface Unfinished {
  /** 待发队列里的动作（不含显示回执） */
  queued: number
  /** 需处理 */
  stuck: number
  /** 被电脑拒绝 */
  rejected: number
}

/**
 * C11：连通自检。点一下，告诉用户是网关不在线、证书不对，还是 VPN（Tailscale）没开。
 * 只发一个不带签名、不带内容的请求，不算同步，也不改任何东西。
 */
function SelfCheckBlock({ run }: { run?: () => Promise<SelfCheckResult[]> }) {
  const [busy, setBusy] = useState(false)
  const [res, setRes] = useState<SelfCheckResult[] | null>(null)
  if (!run) {
    return (
      <p className="mx-gutter mb-3 mt-0 px-1 text-t5 text-sub" data-testid="selfcheck-none">
        {/* S12：联网包里总有自检，这句不进包 */}
        {__QM_EXAMPLE__ ? '示例模式没有连接家里的电脑，没有可以自检的连接。' : '没有可以自检的连接。'}
      </p>
    )
  }
  const go = async () => {
    setBusy(true)
    setRes(null)
    try {
      setRes(await run())
    } finally {
      setBusy(false)
    }
  }
  return (
    <div data-testid="selfcheck">
      <div className="mx-gutter mb-3">
        <Button variant="secondary" data-testid="selfcheck-run" disabled={busy} onClick={() => void go()} className="w-full">
          {busy ? '正在自检' : '开始自检'}
        </Button>
      </div>
      {res
        ? res.map((r, i) => {
            const t = selfCheckText(r)
            const ok = r.kind === 'ok'
            // P3-51：标题只用用户的话写“在哪里：能不能连上”；连上了不写第二行；地址只在 版本 页
            return ok ? (
              <Bar key={i} tone="fix" testId="selfcheck-result">
                <span data-kind={r.kind}>{whereLabel(r.label)}：能连上</span>
              </Bar>
            ) : (
              <Bar key={i} tone={t.tone} testId="selfcheck-result" title={`${whereLabel(r.label)}：暂时连不上`}>
                <span data-kind={r.kind}>{t.text}</span>
              </Bar>
            )
          })
        : null}
    </div>
  )
}

/** P3-51：自检结果是哪个地址，用用户的话说 */
function whereLabel(label: string | undefined): string {
  if (label === '局域网') return '在家里的网络'
  if (label === 'Tailscale') return '在外面'
  return '家里的电脑'
}

/** 重新配对、清空这台手机（规格 4.10）：两行，点开是底部弹层，写清后果；两个次按钮，不用红色 */
function DeviceRows({ unfinished, onForget }: { unfinished: Unfinished; onForget: (why: 'repair' | 'wipe') => Promise<void> }) {
  const [pending, setPending] = useState<Pending>(null)
  const [busy, setBusy] = useState(false)
  const go = async (why: 'repair' | 'wipe') => {
    setBusy(true)
    await onForget(why)
  }
  return (
    <>
      <RowButton left="重新配对" onClick={() => setPending('repair')} testId="repair" />
      <RowButton left="清空这台手机" onClick={() => setPending('wipe')} testId="wipe" />
      {pending ? (
        <Sheet title={pending === 'repair' ? '重新配对' : '清空这台手机'} onClose={() => (busy ? undefined : setPending(null))} testId="forget-sheet" ok={null}>
          <div data-testid="forget-confirm" className="space-y-1 text-t5 text-ink">
            <p className="m-0">
              {pending === 'repair' ? '重新配对' : '清空这台手机'}会把这台手机上的设备密钥、缓存、待发的记录、使用计数和提醒设置全部清掉，不能撤销。
              {pending === 'repair' ? '清掉之后回到配对页，要用电脑上新生成的一次性配对码重新配对。' : '清掉之后这台手机上什么都不剩。'}
            </p>
            {unfinished.queued + unfinished.stuck + unfinished.rejected > 0 ? (
              <p className="m-0 text-warn" data-testid="forget-queued">
                <span aria-hidden>▲ </span>
                另有 {unfinished.queued + unfinished.stuck + unfinished.rejected} 条没有记进账本的记录：待发 {unfinished.queued} 条、需处理 {unfinished.stuck} 条、被电脑拒绝 {unfinished.rejected} 条。清掉之后这些都会丢失，账本里不会有它们，手机上也看不到了。
              </p>
            ) : (
              <p className="m-0 text-sub" data-testid="forget-none">没有待发、需处理或被拒的记录。</p>
            )}
            <p className="m-0 text-sub">这只清这台手机，电脑那边仍然认这台设备的旧密钥。手机丢了或不再用，要在电脑上吊销这台设备。</p>
          </div>
          <div className="mt-4 flex gap-1.5">
            <Button variant="secondary" data-testid="forget-cancel" disabled={busy} onClick={() => setPending(null)} className="flex-1 px-2">
              不清了
            </Button>
            {/* 危险操作不用红色，也不用实心：两个次按钮，后果写在上面 */}
            <Button variant="secondary" data-testid="forget-go" disabled={busy} onClick={() => void go(pending)} className="flex-1 px-2">
              {pending === 'repair' ? '清空并重新配对' : '清空这台手机'}
            </Button>
          </div>
        </Sheet>
      ) : null}
    </>
  )
}

type Sub = 'how' | 'connection' | 'usage' | 'about' | 'version'
const SUB_TITLE: Record<Sub, string> = { how: '提醒是怎么工作的', connection: '连接', usage: '使用情况', about: '关于与隐私', version: '版本' }

/** 设置的二级页：顶部返回（图标加标题），系统返回键也能退回来（useBackLayer） */
function SubPage({ sub, onBack, children }: { sub: Sub; onBack: () => void; children: ReactNode }) {
  useBackLayer(onBack)
  return (
    <div data-testid={`settings-sub-${sub}`} className="slide-in">
      {/* 预登记 15.1：返回按钮是图标加“设置”两个字（可点 44×44），下面一行是二级页的标题 */}
      <div className="mx-gutter mb-2">
        <button type="button" aria-label="返回设置" data-testid="settings-back" onClick={onBack} className="press -ml-2 inline-flex min-h-11 min-w-11 items-center gap-0.5 rounded-full pr-2 text-t4 text-ink">
          <IconChevronLeft size={22} />
          <span>设置</span>
        </button>
        <h2 data-testid="settings-sub-title" className="m-0 mt-1 px-1 text-t2 font-medium text-ink">
          {SUB_TITLE[sub]}
        </h2>
      </div>
      {children}
    </div>
  )
}

export function Settings({
  reminders,
  dates,
  followups,
  usage,
  now,
  live,
  deviceId,
  queued,
  unfinished,
  onForget,
  build,
  gatewayBase,
  keyHardware,
  selfCheck,
  gatewayBases,
  lastSync = null,
  debug,
}: {
  reminders: Reminders
  /** 给原生薄层的"应有数据的日子"，保存设置时一并带上 */
  dates: () => string[]
  /** 补提醒的日子（D15）。不给就保留原生一侧已有的 */
  followups?: () => string[]
  usage: UsageLog
  now: Date
  /** 联网模式（已配对）。示例模式下没有设备，也没有可清空的东西 */
  live: boolean
  deviceId: string | null
  queued: number
  /** 待发、需处理、被拒各几条；不给就只按 queued 算待发 */
  unfinished?: Unfinished
  onForget?: (why: 'repair' | 'wipe') => Promise<void>
  build: BuildInfo
  gatewayBase: string | null
  /** 签名密钥在不在安全硬件里（装机前清单 D4）。示例模式不给 */
  keyHardware?: () => Promise<boolean | null>
  /** C11：连通自检，每个网关地址一条结果。示例模式不给 */
  selfCheck?: () => Promise<SelfCheckResult[]>
  /** C11：全部网关地址（先局域网，再 Tailscale）。不给就只显示 gatewayBase */
  gatewayBases?: string[]
  /** 上次同步成功的时刻（文字，外壳算好）；示例模式不给 */
  lastSync?: string | null
  /** 示例模式的调试区（示例场景）：放在“版本”二级页最下面；正式模式不给（规格 4.9、7.7） */
  debug?: ReactNode
}) {
  const [hw, setHw] = useState<boolean | null | 'checking'>('checking')
  const [sub, setSub] = useState<Sub | null>(null)
  useEffect(() => {
    if (!keyHardware) return
    let on = true
    void keyHardware()
      .catch(() => null)
      .then((x) => {
        if (on) setHw(x)
      })
    return () => {
      on = false
    }
  }, [keyHardware])
  const back = () => setSub(null)
  const opens = summarize(usage, beijingDate(now), 7).opens

  if (sub !== null) {
    return (
      <div data-testid="settings">
        <SubPage sub={sub} onBack={back}>
          {sub === 'how' ? <ReminderRules /> : null}
          {sub === 'connection' ? (
            <>
              {/* P3-51（规格 4.14.1）：先试哪个地址的说明收进 ⓘ；具体地址只在 版本 页的诊断区 */}
              <Lead
                testId="connection-lead"
                info={
                  <InfoButton label="连接说明" title="连接是怎么检查的" testId="connection-info">
                    <p className="m-0 text-t4 text-ink">有两个地址时先试局域网、再试 Tailscale，各报一条。只发一个不带内容的请求，不算同步。</p>
                  </InfoButton>
                }
              >
                看这台手机能不能连上家里的电脑。
              </Lead>
              <SelfCheckBlock run={selfCheck} />
            </>
          ) : null}
          {sub === 'usage' ? <UsageBlock usage={usage} now={now} /> : null}
          {sub === 'about' ? (
            <>
              <FixedStatement />
              <div className="mx-gutter mb-3 px-1 text-t5 text-sub" data-testid="about">
                {ABOUT_LINES.map((l) => (
                  <p key={l} className="m-0 mb-1">
                    {l}
                  </p>
                ))}
              </div>
            </>
          ) : null}
          {sub === 'version' ? (
            <>
              {/* 诊断信息：技术词只允许出现在这一页（规格 4.10、4.14.2 的例外） */}
              <div data-testid="build-info" data-diagnostic className="mx-gutter mb-3 overflow-hidden rounded-card bg-surface shadow-e1">
                <Row left="版本" right={<span className="num">{APP_VERSION}</span>} />
                <Row left="构建" right={<span className="num">{build.commit} · {build.builtAt}</span>} />
                <Row left="模式" right={live ? '联网（连家里的电脑）' : __QM_EXAMPLE__ ? '示例数据' : '没有连接'} />
                {gatewayBases && gatewayBases.length > 1 ? (
                  gatewayBases.map((b, i) => <Row key={b} left={i === 0 ? '网关地址（先试）' : '网关地址（再试）'} right={<span className="num">{b}</span>} />)
                ) : (
                  <Row left="网关地址" right={<span className="num">{gatewayBase ?? '这个安装包里没有'}</span>} />
                )}
                {live ? <Row left="设备编号" right={<span className="num">{deviceId ?? '—'}</span>} /> : null}
                {live && keyHardware ? (
                  <Row
                    left="设备密钥"
                    right={<span data-testid="key-hardware">{hw === 'checking' ? '正在查' : hw === true ? '受硬件保护' : hw === false ? '没有硬件保护（只在系统软件里）' : '查不到'}</span>}
                  />
                ) : null}
              </div>
              {debug ?? null}
            </>
          ) : null}
        </SubPage>
      </div>
    )
  }

  return (
    <div data-testid="settings">
      <PageBanner />
      <SecTitle>提醒</SecTitle>
      <RemindersBlock reminders={reminders} dates={dates} followups={followups} how={<RowButton left="提醒是怎么工作的" onClick={() => setSub('how')} testId="settings-row-how" />} />

      <SecTitle>这台手机</SecTitle>
      <Group testId="settings-device">
        <RowButton left="连接" onClick={() => setSub('connection')} testId="settings-row-connection" />
        {live ? <Row left="上次同步" right={<span className="num">{lastSync ?? '没有同步成功过'}</span>} testId="settings-last-sync" /> : null}
        <Row left="待提交的记录" right={<span className="num">{queued} 条</span>} testId="settings-queued" />
        <RowButton left="使用情况" right={`近 7 天 ${opens} 次`} onClick={() => setSub('usage')} testId="settings-row-usage" />
        {live && onForget ? <DeviceRows unfinished={unfinished ?? { queued, stuck: 0, rejected: 0 }} onForget={onForget} /> : <Row left={__QM_EXAMPLE__ ? '示例模式没有配对设备' : '没有配对设备'} testId="device-none" />}
      </Group>

      <SecTitle>关于</SecTitle>
      <Group testId="settings-about">
        <RowButton left="关于与隐私" onClick={() => setSub('about')} testId="settings-row-about" />
        <RowButton left="版本" right={APP_VERSION} onClick={() => setSub('version')} testId="settings-row-version" />
      </Group>
    </div>
  )
}
