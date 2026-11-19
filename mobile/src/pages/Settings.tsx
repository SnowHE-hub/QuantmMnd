import { useEffect, useState } from 'react'
import { selfCheckText, type SelfCheckResult } from '../app/selfCheck'
import { DEFAULT_REMINDERS, alarmLists, settingsError, type ReminderSettings } from '../app/reminders'
import { beijingDate, summarize, type UsageLog } from '../app/usage'
import { FixedStatement } from '../components/FixedStatement'
import { PageHead, Row, SecTitle } from '../components/layout'
import { Bar } from '../components/status'
import { ABOUT_LINES, APP_VERSION, DEADMAN_TEXT, NOTIFY_TITLE, PUBLIC_TEXT, reminderText } from '../copy/words'
import type { ReminderStatus, Reminders } from '../native/reminders'

// 设置页（"我"标签下）。五块：本地提醒和死人开关、使用镜、这台手机（重新配对、本机清空）、版本和构建、关于和声明。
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

function RemindersBlock({ reminders, dates, followups }: { reminders: Reminders; dates: () => string[]; followups?: () => string[] }) {
  const [st, setSt] = useState<ReminderStatus | null>(null)
  const [draft, setDraft] = useState<ReminderSettings>(DEFAULT_REMINDERS)
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null)

  useEffect(() => {
    if (!reminders.available) return
    let alive = true
    void reminders.status().then((s) => {
      if (!alive) return
      setSt(s)
      // 从没设过：钟点先填缺省值，开关是关的，要用户自己打开
      setDraft({ enabled: s.enabled, reminder: s.reminder ?? DEFAULT_REMINDERS.reminder, deadman: s.deadman ?? DEFAULT_REMINDERS.deadman })
    })
    return () => {
      alive = false
    }
  }, [reminders])

  if (!reminders.available) {
    return (
      <>
        <p className="px-gutter py-2 text-caption text-sub" data-testid="reminders-unavailable">
          这个环境里没有本地提醒（只有装在手机里的应用才有）。
        </p>
        <ReminderRules />
      </>
    )
  }

  const save = async () => {
    const err = settingsError(draft)
    if (err) {
      setMsg({ ok: false, text: err })
      return
    }
    try {
      // 手上没有日历时不交名单（P3-1）：原生保留原来的，不会把空名单当成"每天都提醒"
      const l = alarmLists(dates(), followups?.())
      let s = await reminders.configure(draft, l.dates, l.followups)
      // 打开提醒而系统还不让发通知：这时才问一次
      if (draft.enabled && !s.notificationsAllowed) s = await reminders.requestPermission()
      setSt(s)
      setMsg({ ok: true, text: draft.enabled ? '已保存。到点会发一条固定文案的通知。' : '已保存。提醒是关的，不会发通知。' })
    } catch {
      setMsg({ ok: false, text: '没有保存成功' })
    }
  }

  const time = (key: 'reminder' | 'deadman', label: string, testId: string) => (
    <label className="flex items-center justify-between gap-3 border-b border-line px-4 py-3 text-body last:border-b-0">
      <span>{label}</span>
      <input
        type="time"
        data-testid={testId}
        value={draft[key] ?? ''}
        onChange={(e) => {
          setDraft({ ...draft, [key]: e.target.value === '' ? null : e.target.value })
          setMsg(null)
        }}
        className="num rounded-[8px] border border-line bg-muted px-2 py-1 text-body text-ink"
      />
    </label>
  )

  return (
    <div data-testid="reminders">
      <div className="mx-gutter my-2 overflow-hidden rounded-card bg-surface shadow-card">
      <label className="flex items-center justify-between gap-3 border-b border-line px-4 py-3 text-body last:border-b-0">
        <span>打开本地提醒</span>
        <input
          type="checkbox"
          data-testid="reminders-enabled"
          checked={draft.enabled}
          onChange={(e) => {
            setDraft({ ...draft, enabled: e.target.checked })
            setMsg(null)
          }}
        />
      </label>
      {time('reminder', '提醒时刻（手机本地时间）', 'reminder-time')}
      {time('deadman', '死人开关时刻（手机本地时间）', 'deadman-time')}
      </div>
      <div className="px-gutter py-2">
        <button type="button" data-testid="reminders-save" onClick={() => void save()} className="min-h-11 w-full rounded-btn bg-accent py-2.5 text-body font-semibold text-on-accent">
          保存
        </button>
      </div>
      {msg ? (
        <Bar tone={msg.ok ? 'fix' : 'amber'} testId="reminders-msg">
          {msg.text}
        </Bar>
      ) : null}
      {st && st.enabled && !st.notificationsAllowed ? (
        <Bar tone="amber" testId="reminders-blocked">
          系统现在不允许这个应用发通知，提醒到点也不会出现。
          <button type="button" data-testid="reminders-allow" onClick={() => void reminders.requestPermission().then(setSt)} className="ml-2 inline-flex min-h-11 items-center font-medium underline">
            允许通知
          </button>
        </Bar>
      ) : null}
      <ReminderRules />
    </div>
  )
}

/** C11：提醒的规则（有没有原生薄层都写出来，让人看得懂什么时候会收到通知） */
function ReminderRules() {
  // C11.1（Judge C11 审美 5）：拆成"什么时候提醒 / 什么时候不提醒 / 已知限制"三个小列表
  const li = 'relative pl-3 before:absolute before:left-0 before:content-["·"]'
  return (
    <div className="px-gutter py-2 text-caption text-sub" data-testid="reminders-explain">
      <p className="m-0 font-semibold text-ink">提醒只在今天有待决定的项时才发。</p>
      <div data-testid="reminders-when" className="mt-2 font-medium text-ink">什么时候提醒</div>
      <ul className="m-0 mt-0.5 list-none space-y-0.5 p-0">
        <li className={li}>手机同步到今天的数据之后，在本地数出还要你决定几条（已经在手机上记下的不算），有待决定才发，通知里写条数，例如"{NOTIFY_TITLE}：{reminderText(3)}"。</li>
        <li className={li}>锁屏上只显示"{NOTIFY_TITLE}：{PUBLIC_TEXT}"，不带条数；解锁之后才看得到条数。</li>
        <li className={li}>到死人开关时刻今天还没有同步到当天的数据，发"{NOTIFY_TITLE}：{DEADMAN_TEXT}"。</li>
        <li className={li} data-testid="reminders-followup">
          周五（或节前最后一个交易日）的待决定项，到下一个交易日早上还有没决定的，再提醒一次，还是上面那一句。条数按手机上次数的算：周末在手机上记完了，就不再提醒。
        </li>
      </ul>
      <div data-testid="reminders-when-not" className="mt-2 font-medium text-ink">什么时候不提醒</div>
      <ul className="m-0 mt-0.5 list-none space-y-0.5 p-0">
        <li className={li}>0 条待决定：到点就不提醒。</li>
        <li className={li}>到提醒时刻还没同步到今天的数据：不知道有几条，提醒不发，由死人开关管；同步到了，死人开关就不发。</li>
        <li className={li}>周末和节假日当天的早上没有新数据，两条都不发；节后第一个交易日的早上，没有待决定的也不发，死人开关不发。</li>
      </ul>
      <div data-testid="reminders-limits" className="mt-2 font-medium text-ink">已知限制</div>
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
      <div className="mx-gutter my-2 overflow-hidden rounded-card bg-surface shadow-card">
      <Row left="最近 7 天打开" right={<span className="num">{s.opens} 次</span>} />
      <Row
        left="其中在北京交易时段"
        right={<span className="num">{s.share === null ? '还没有记录' : `${s.opensTrading} 次，占 ${pct(s.share)}`}</span>}
      />
      <Row left="停留" right={<span className="num">{s.opens === 0 ? '还没有记录' : `${minutes(s.ms)}，其中交易时段 ${minutes(s.msTrading)}`}</span>} />
      </div>
      {s.share !== null && s.share > SHARE_STOP ? (
        <Bar tone="amber" testId="usage-warn">
          最近 7 天有 {pct(s.share)} 的打开发生在交易时段，超过了 {pct(SHARE_STOP)}。这个应用是给盘前看的；盘中反复打开说明它可能在把你往盯盘的方向带。
        </Bar>
      ) : s.share !== null && s.share > SHARE_TARGET ? (
        <Bar tone="fix" testId="usage-note">
          最近 7 天交易时段的打开占 {pct(s.share)}，高于观察期的目标 {pct(SHARE_TARGET)}。
        </Bar>
      ) : null}
      <p className="px-gutter py-2 text-caption text-sub">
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
      <p className="px-gutter py-2 text-caption text-sub" data-testid="selfcheck-none">
        示例模式没有网关地址，没有可以自检的连接。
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
      <div className="px-gutter py-2">
        <button type="button" data-testid="selfcheck-run" disabled={busy} onClick={() => void go()} className="min-h-11 w-full rounded-btn border border-line bg-surface py-2.5 text-body font-medium text-ink disabled:opacity-45">
          {busy ? '正在自检' : '开始自检'}
        </button>
      </div>
      {res
        ? res.map((r, i) => {
            const t = selfCheckText(r)
            return (
              <Bar key={i} tone={t.tone} testId="selfcheck-result" title={`${r.label ?? '网关'}：${t.title}`}>
                <span data-kind={r.kind}>{t.text}</span>
                {r.base ? <span className="num mt-0.5 block text-micro">{r.base}</span> : null}
              </Bar>
            )
          })
        : null}
      <p className="m-0 px-gutter py-1 text-caption text-sub">
        有两个地址时先试局域网、再试 Tailscale，各报一条。分三种情况：网关不在线（电脑关机或网关没运行）、证书不对（连上了但证书没有通过校验）、VPN 没开（地址走 Tailscale 而手机上没开 VPN）。只发一个不带内容的请求，不算同步。
      </p>
    </div>
  )
}

function DeviceBlock({ deviceId, unfinished, onForget }: { deviceId: string | null; unfinished: Unfinished; onForget: (why: 'repair' | 'wipe') => Promise<void> }) {
  const [pending, setPending] = useState<Pending>(null)
  const [busy, setBusy] = useState(false)
  const go = async (why: 'repair' | 'wipe') => {
    setBusy(true)
    await onForget(why)
  }
  return (
    <div data-testid="device-block">
      <div className="mx-gutter my-2 overflow-hidden rounded-card bg-surface shadow-card">
        <Row left="设备编号" right={<span className="num">{deviceId ?? '—'}</span>} />
      </div>
      <div className="grid grid-cols-2 gap-2 px-gutter py-2">
        <button type="button" data-testid="repair" onClick={() => setPending('repair')} className="min-h-11 rounded-btn border border-line bg-surface py-2.5 text-body font-medium text-ink">
          重新配对
        </button>
        <button type="button" data-testid="wipe" onClick={() => setPending('wipe')} className="min-h-11 rounded-btn border border-line bg-surface py-2.5 text-body font-medium text-ink">
          本机清空
        </button>
      </div>
      {pending ? (
        <div className="mx-gutter my-2 rounded-card bg-surface p-4 text-caption text-ink shadow-card" data-testid="forget-confirm">
          <p className="m-0">
            {pending === 'repair' ? '重新配对' : '本机清空'}会把这台手机上的设备密钥、缓存、待发的记录、使用计数和提醒设置全部清掉，不能撤销。
            {pending === 'repair' ? '清掉之后回到配对页，要用电脑上新生成的一次性配对码重新配对。' : '清掉之后这台手机上什么都不剩。'}
          </p>
          {unfinished.queued + unfinished.stuck + unfinished.rejected > 0 ? (
            <p className="m-0 mt-1 text-amber" data-testid="forget-queued">
              <span aria-hidden>▲ </span>
              还有 {unfinished.queued + unfinished.stuck + unfinished.rejected} 条没有记进账本的记录：待发 {unfinished.queued} 条、需处理 {unfinished.stuck} 条、被电脑拒绝 {unfinished.rejected} 条。清掉之后这些都会丢失，账本里不会有它们，手机上也看不到了。
            </p>
          ) : (
            <p className="m-0 mt-1 text-sub" data-testid="forget-none">没有待发、需处理或被拒的记录。</p>
          )}
          <p className="m-0 mt-1 text-sub">
            这只清这台手机，电脑那边仍然认这台设备的旧密钥。手机丢了或不再用，要在电脑上吊销这台设备。
          </p>
          <div className="mt-2 flex gap-1.5">
            <button type="button" data-testid="forget-cancel" disabled={busy} onClick={() => setPending(null)} className="flex-1 rounded-btn border border-line bg-surface py-2.5 text-body font-medium text-ink">
              不清了
            </button>
            <button type="button" data-testid="forget-go" disabled={busy} onClick={() => void go(pending)} className="flex-1 rounded-btn bg-strong py-2.5 text-body font-semibold text-on-strong disabled:opacity-45">
              {pending === 'repair' ? '清掉并重新配对' : '清空这台手机'}
            </button>
          </div>
        </div>
      ) : null}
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
}) {
  const [hw, setHw] = useState<boolean | null | 'checking'>('checking')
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
  return (
    <div data-testid="settings">
      <PageHead title="设置" sub="提醒、使用镜、这台手机、版本、声明" />

      <SecTitle>本地提醒和死人开关</SecTitle>
      <RemindersBlock reminders={reminders} dates={dates} followups={followups} />

      <SecTitle>使用镜（只给你自己看）</SecTitle>
      <UsageBlock usage={usage} now={now} />

      <SecTitle>这台手机</SecTitle>
      {live && onForget ? (
        <DeviceBlock deviceId={deviceId} unfinished={unfinished ?? { queued, stuck: 0, rejected: 0 }} onForget={onForget} />
      ) : (
        <p className="px-gutter py-2 text-caption text-sub" data-testid="device-none">
          现在是示例模式，没有配对任何设备，也没有可以清空的东西。
        </p>
      )}

      <SecTitle>连通自检</SecTitle>
      <SelfCheckBlock run={selfCheck} />

      <SecTitle>版本和构建</SecTitle>
      <div data-testid="build-info" className="mx-gutter my-2 overflow-hidden rounded-card bg-surface shadow-card">
        <Row left="版本" right={<span className="num">{APP_VERSION}</span>} />
        <Row left="构建" right={<span className="num">{build.commit} · {build.builtAt}</span>} />
        <Row left="模式" right={live ? '联网（连家里的电脑）' : '示例数据'} />
        {gatewayBases && gatewayBases.length > 1 ? (
          gatewayBases.map((b, i) => <Row key={b} left={i === 0 ? '网关地址（先试）' : '网关地址（再试）'} right={<span className="num">{b}</span>} />)
        ) : (
          <Row left="网关地址" right={<span className="num">{gatewayBase ?? '这个安装包里没有'}</span>} />
        )}
        {live && keyHardware ? (
          <Row
            left="签名密钥"
            right={<span data-testid="key-hardware">{hw === 'checking' ? '正在查' : hw === true ? '在安全硬件里' : hw === false ? '不在安全硬件里（只在系统软件里）' : '查不到'}</span>}
          />
        ) : null}
      </div>

      <SecTitle>关于和声明</SecTitle>
      <FixedStatement />
      <div className="px-gutter py-2 text-caption text-sub" data-testid="about">
        {ABOUT_LINES.map((l) => (
          <p key={l} className="m-0 mb-1">
            {l}
          </p>
        ))}
      </div>
    </div>
  )
}
