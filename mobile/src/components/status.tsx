import type { ReactNode } from 'react'
import type { Status, SyncState } from '../contract/types'
import { statusLabel } from '../contract/viewState'
import { md, mdhm, parseTs } from '../util/time'
import { IconAlert, IconCross, IconInbox, IconInfo, IconOffline } from './icons'

// 通用状态组件。覆盖契约第 3 节的六种 status，加上手机自己的离线状态。
// 小标签只用灰色和琥珀色（产品方案 4.2 节）。提示条（C10）：图标、标题、说明三段，不用红绿。

const AMBER_LABELS = ['待验证', '晚到', '补建', '重算版', '未冻结', '只计数']

function toneOf(text: string): 'grey' | 'amber' {
  if (AMBER_LABELS.includes(text)) return 'amber'
  if (text.startsWith('陈旧') || text.startsWith('缺失') || text === '失败' || text === '未知') return 'amber'
  return 'grey'
}

/** 状态小标签。文字来自响应的 labels，或由 status 得出。 */
export function StatusPill({ text, tone }: { text: string; tone?: 'grey' | 'amber' }) {
  const t = tone ?? toneOf(text)
  return (
    <span
      data-testid="pill"
      data-tone={t}
      className={
        'mr-1 inline-flex items-center whitespace-nowrap rounded-full px-2 py-px align-[1px] text-micro font-medium ' +
        (t === 'amber' ? 'bg-amber-soft text-amber' : 'bg-grey-soft text-sub')
      }
    >
      {text}
    </span>
  )
}

/** 由 status 字段直接得出的标签；ok 不显示。 */
export function StatusTag({ status, asOf, reason }: { status: Status; asOf?: string | null; reason?: string | null }) {
  const text = statusLabel(status, asOf, reason)
  return text ? <StatusPill text={text} /> : null
}

/** fix 是普通说明；amber 是要留意；strong 是出了问题。都不用红绿，strong 用深色块加叉号 */
type BarTone = 'amber' | 'strong' | 'fix'

const BAR_STYLE: Record<BarTone, { box: string; icon: string; title: string }> = {
  fix: { box: 'bg-grey-soft text-sub', icon: 'text-faint', title: 'text-ink' },
  amber: { box: 'bg-amber-soft text-ink', icon: 'text-amber', title: 'text-amber' },
  strong: { box: 'bg-strong text-on-strong', icon: 'text-on-strong', title: 'text-on-strong' },
}

/** 提示条的默认图标：出了问题是叉，要留意是三角，说明是 i */
const BAR_ICON: Record<BarTone, typeof IconInfo> = { strong: IconCross, amber: IconAlert, fix: IconInfo }

/** 提示条：图标、标题（可省）、说明。离线、陈旧、失败、空态都用它 */
export function Bar({ tone, children, testId, title, icon }: { tone: BarTone; children: ReactNode; testId?: string; title?: string; icon?: ReactNode }) {
  const s = BAR_STYLE[tone]
  const Glyph = BAR_ICON[tone]
  const glyph = icon ?? <Glyph size={18} />
  return (
    <div role="status" data-testid={testId} data-tone={tone} className={`mx-gutter my-2 flex gap-2.5 rounded-btn px-3.5 py-3 text-caption ${s.box}`}>
      <span data-icon={icon ? 'custom' : tone === 'strong' ? 'cross' : tone === 'amber' ? 'alert' : 'info'} className={`mt-px shrink-0 ${s.icon}`}>
        {glyph}
      </span>
      <div className="min-w-0 flex-1">
        {title ? <div className={`mb-0.5 text-[13px] font-semibold leading-5 ${s.title}`}>{title}</div> : null}
        <div>{children}</div>
      </div>
    </div>
  )
}

/** 陈旧条：写明这是哪天的内容、今天本该看到哪天。 */
export function StaleBar({ asOf, expected, reason }: { asOf: string | null; expected: string | null; reason?: string | null }) {
  return (
    <Bar tone="amber" testId="stale-bar" title="不是今天的内容">
      以下是 {md(asOf)} 的内容，不是今天的。
      {expected ? `今天应该看到 ${md(expected)}。` : ''}
      {reason ? ` 原因：${reason}。` : ''}
    </Bar>
  )
}

/** 离线条：写明最后联系时刻。 */
export function OfflineBar({ sync, localZone }: { sync: SyncState; localZone?: string }) {
  if (sync.online) return null
  const at = parseTs(sync.last_sync_at)
  return (
    <Bar tone="amber" testId="offline-bar" title="离线" icon={<IconOffline size={18} />}>
      联系不上家里的电脑。{at ? `最后联系：本地 ${mdhm(at, localZone)}。` : '还没有成功联系过。'}
    </Bar>
  )
}

/** 空状态：必须写出为什么没有，以及系统是否正常。 */
export function EmptyState({ title, lead, reasons }: { title: string; lead?: string; reasons: string[] }) {
  return (
    <div data-testid="empty-state" className="mx-gutter my-3 rounded-card bg-surface px-5 py-6 text-center shadow-card">
      <span className="mx-auto mb-3 flex h-12 w-12 items-center justify-center rounded-full bg-accent-soft text-accent">
        <IconInbox size={24} />
      </span>
      <b className="mb-1 block text-section">{title}</b>
      {lead ? <span className="text-caption text-sub">{lead}</span> : null}
      {reasons.length > 0 ? (
        <ul className="mx-auto mt-3 max-w-[290px] space-y-1.5 text-left text-caption text-sub">
          {reasons.map((r) => (
            <li key={r} className="flex gap-2">
              <span aria-hidden className="mt-[7px] h-1 w-1 shrink-0 rounded-full bg-faint" />
              <span>{r}</span>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  )
}

const ERROR_HEAD: Record<'failed' | 'missing' | 'unknown', string> = { failed: '生成失败', missing: '内容缺失', unknown: '状态未知' }

const ERROR_TITLE: Record<'failed' | 'missing' | 'unknown', string> = {
  failed: '失败',
  missing: '缺失',
  unknown: '未知',
}

/**
 * 错误态：失败、缺失、未知。原因原样显示；不显示任何旧内容；没有执行按钮。
 */
export function ErrorState({
  kind,
  reason,
  detail,
  barText,
  children,
}: {
  kind: 'failed' | 'missing' | 'unknown'
  reason: string
  detail?: string | null
  barText?: string
  children?: ReactNode
}) {
  const icon = kind === 'failed' ? <IconCross size={22} /> : kind === 'missing' ? <IconAlert size={22} /> : <IconInfo size={22} />
  return (
    <div data-testid="error-state" data-kind={kind}>
      <Bar tone={kind === 'failed' ? 'strong' : kind === 'missing' ? 'amber' : 'fix'} title={ERROR_HEAD[kind]}>
        {barText ?? '这部分内容没有显示。不拿旧内容顶替。'}
      </Bar>
      <div className="mx-gutter my-2 rounded-card bg-surface px-4 py-3.5 shadow-card">
        <div className="flex items-start gap-2.5">
          <span className={`mt-0.5 shrink-0 ${kind === 'failed' ? 'text-ink' : kind === 'missing' ? 'text-amber' : 'text-faint'}`}>{icon}</span>
          <div className="min-w-0 flex-1 text-body font-semibold">
            <StatusPill text={ERROR_TITLE[kind]} />
            {reason}
          </div>
        </div>
        {detail ? <p className="mb-0 mt-2 break-all text-caption text-sub">{detail}</p> : null}
        {children ? <div className="mt-1.5">{children}</div> : null}
      </div>
    </div>
  )
}

/** 某一段缺失时的一行灰字。不拿旧内容顶替。 */
export function SectionStateRow({
  name,
  status,
  reason,
  unfrozen,
}: {
  name: string
  status: Status
  reason: string | null
  /** 快照里"未冻结"表示为该段缺失加标签 */
  unfrozen?: boolean
}) {
  if (status === 'ok') return null
  return (
    <div data-testid="section-state" className="mx-gutter my-1.5 flex items-start gap-2 rounded-inner bg-muted px-3 py-2.5 text-caption text-sub">
      <span className="mt-px shrink-0 text-amber">
        <IconAlert size={16} />
      </span>
      <span>
        {name}：{unfrozen ? <StatusPill text="未冻结" /> : null}
        {statusLabel(status, null, reason)}
        {(status === 'failed' || status === 'unknown') && reason ? `（${reason}）` : null}
      </span>
    </div>
  )
}

/** 状态小图标：形状和颜色一起区分，不靠红绿。正常是实心圆，留意是三角，出问题是叉，未知是空心圆 */
export function Dot({ tone }: { tone: 'normal' | 'amber' | 'strong' | 'grey' }) {
  const glyph = tone === 'normal' ? '●' : tone === 'amber' ? '▲' : tone === 'strong' ? '✕' : '○'
  const cls = tone === 'normal' ? 'text-accent' : tone === 'amber' ? 'text-amber-mark' : tone === 'strong' ? 'font-bold text-ink' : 'text-faint'
  return (
    <span aria-hidden data-testid="dot" data-tone={tone} className={`mr-1.5 inline-block w-3 text-center text-[10px] ${cls}`}>
      {glyph}
    </span>
  )
}
