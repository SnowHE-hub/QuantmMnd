import type { ReactNode } from 'react'
import type { Status, SyncState } from '../contract/types'
import { statusLabel } from '../contract/viewState'
import { md, mdhm, parseTs } from '../util/time'

// 通用状态组件。覆盖契约第 3 节的六种 status，加上手机自己的离线状态。
// 小标签只用灰色和琥珀色（产品方案 4.2 节）。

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
        'mr-1 inline-block whitespace-nowrap rounded-full px-[7px] py-px text-[11px] ' +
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

/** fix 是普通说明；amber 是要留意；strong 是出了问题。都不用红绿，strong 用深色底加叉号 */
type BarTone = 'amber' | 'strong' | 'fix'

const BAR_ICON: Record<BarTone, string | null> = { fix: null, amber: '▲', strong: '✕' }

export function Bar({ tone, children, testId }: { tone: BarTone; children: ReactNode; testId?: string }) {
  const cls =
    tone === 'amber' ? 'bg-amber-soft text-amber' : tone === 'strong' ? 'bg-ink text-paper' : 'bg-grey-soft text-sub'
  return (
    <div role="status" data-testid={testId} data-tone={tone} className={`px-[14px] py-2 text-[12.5px] ${cls}`}>
      {BAR_ICON[tone] ? (
        <span aria-hidden className="mr-1.5">
          {BAR_ICON[tone]}
        </span>
      ) : null}
      {children}
    </div>
  )
}

/** 陈旧条：写明这是哪天的内容、今天本该看到哪天。 */
export function StaleBar({ asOf, expected, reason }: { asOf: string | null; expected: string | null; reason?: string | null }) {
  return (
    <Bar tone="amber" testId="stale-bar">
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
    <Bar tone="amber" testId="offline-bar">
      联系不上家里的电脑。{at ? `最后联系：本地 ${mdhm(at, localZone)}。` : '还没有成功联系过。'}
    </Bar>
  )
}

/** 空状态：必须写出为什么没有，以及系统是否正常。 */
export function EmptyState({ title, lead, reasons }: { title: string; lead?: string; reasons: string[] }) {
  return (
    <div data-testid="empty-state" className="px-[18px] py-[26px] text-center">
      <b className="mb-1.5 block text-[15px]">{title}</b>
      {lead ? <span className="text-sub">{lead}</span> : null}
      {reasons.length > 0 ? (
        <ul className="mx-auto mt-2 max-w-[270px] list-disc pl-[18px] text-left text-[12.5px] text-sub">
          {reasons.map((r) => (
            <li key={r}>{r}</li>
          ))}
        </ul>
      ) : null}
    </div>
  )
}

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
  return (
    <div data-testid="error-state" data-kind={kind}>
      <Bar tone={kind === 'failed' ? 'strong' : kind === 'missing' ? 'amber' : 'fix'}>
        {barText ?? '这部分内容没有显示。不拿旧内容顶替。'}
      </Bar>
      <div className="mx-3 my-1.5 rounded-xl border border-line bg-paper px-3 py-2.5">
        <div className="my-0.5 font-semibold">
          <StatusPill text={ERROR_TITLE[kind]} />
          {reason}
        </div>
        {detail ? <p className="my-0.5 break-all text-xs text-sub">{detail}</p> : null}
        {children}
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
    <div data-testid="section-state" className="border-b border-line px-[14px] py-[9px] text-[13px] text-sub">
      {name}：{unfrozen ? <StatusPill text="未冻结" /> : null}
      {statusLabel(status, null, reason)}
      {(status === 'failed' || status === 'unknown') && reason ? `（${reason}）` : null}
    </div>
  )
}

/** 状态小图标：形状和颜色一起区分，不靠红绿。正常是实心圆，留意是三角，出问题是叉，未知是空心圆 */
export function Dot({ tone }: { tone: 'normal' | 'amber' | 'strong' | 'grey' }) {
  const glyph = tone === 'normal' ? '●' : tone === 'amber' ? '▲' : tone === 'strong' ? '✕' : '○'
  const cls = tone === 'normal' ? 'text-accent' : tone === 'amber' ? 'text-amber' : tone === 'strong' ? 'font-bold text-ink' : 'text-sub'
  return (
    <span aria-hidden data-testid="dot" data-tone={tone} className={`mr-[5px] text-[10px] ${cls}`}>
      {glyph}
    </span>
  )
}
