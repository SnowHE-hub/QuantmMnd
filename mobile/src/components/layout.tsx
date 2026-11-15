import type { ReactNode } from 'react'
import type { SyncState } from '../contract/types'
import type { Loaded } from '../data/snapshot'
import { md, mdhm } from '../util/time'
import { IconClock, IconInfo } from './icons'
import { Bar, ErrorState, OfflineBar, StaleBar, StatusTag } from './status'

// 页面骨架（C10）：大标题、区块标题、卡片、成组的行。颜色、字号、圆角都来自设计令牌。

export function PageHead({ title, sub, eyebrow }: { title: ReactNode; sub?: ReactNode; eyebrow?: ReactNode }) {
  return (
    <div className="px-gutter pb-2 pt-4">
      {eyebrow ? <div className="mb-0.5 text-caption font-medium text-sub">{eyebrow}</div> : null}
      <h3 className="m-0 text-title text-ink">{title}</h3>
      {sub ? <div className="mt-1 text-caption text-sub">{sub}</div> : null}
    </div>
  )
}

/** 卡片：圆角 16，柔和阴影 */
export function Card({ children, className = '', testId, ...rest }: { children: ReactNode; className?: string; testId?: string } & Record<`data-${string}`, string | undefined>) {
  return (
    <div data-testid={testId} {...rest} className={`mx-gutter my-2.5 rounded-card bg-surface p-4 shadow-card ${className}`}>
      {children}
    </div>
  )
}

/** 成组的行：一张卡片里几行，行间细线 */
export function Group({ children, testId }: { children: ReactNode; testId?: string }) {
  return (
    <div data-testid={testId} className="mx-gutter my-2 overflow-hidden rounded-card bg-surface shadow-card">
      {children}
    </div>
  )
}

export function Row({ left, right }: { left: ReactNode; right?: ReactNode }) {
  return (
    <div className="flex items-start justify-between gap-3 border-b border-line px-4 py-3 text-body last:border-b-0">
      <span className="min-w-0">{left}</span>
      {right !== undefined ? <span className="shrink-0 text-right text-sub">{right}</span> : null}
    </div>
  )
}

export function SecTitle({ children }: { children: ReactNode }) {
  return <div className="px-gutter pb-1 pt-5 text-section text-ink">{children}</div>
}

/** 卡片外的一段辅助说明 */
export function Note({ children, testId }: { children: ReactNode; testId?: string }) {
  return (
    <p data-testid={testId} className="mx-0 my-1 px-gutter text-caption text-sub">
      {children}
    </p>
  )
}

/** 页脚：数据日和来源 */
export function SourceFoot({ children }: { children: ReactNode }) {
  return (
    <div className="mx-gutter mb-2 mt-4 flex items-start gap-1.5 border-t border-line pt-3 text-micro text-faint">
      <IconInfo size={14} className="mt-px shrink-0" />
      <span>{children}</span>
    </div>
  )
}

/**
 * 一份文件的通用外壳：离线条、陈旧条、错误态。
 * 失败、缺失、未知时只显示原因，不渲染内容；陈旧时带着陈旧条渲染。
 */
export function DocView<T>({
  doc,
  sync,
  localZone,
  children,
  skipNote,
}: {
  doc: Loaded<T>
  sync: SyncState
  localZone?: string
  children: (data: T) => ReactNode
  /** 页面上已经用别的方式说过的那句服务器说明：不再重复显示（C10.1 建议 7） */
  skipNote?: (note: string) => boolean
}) {
  const v = doc.view
  return (
    <>
      <OfflineBar sync={sync} localZone={localZone} />
      {v.kind === 'stale' ? <StaleBar asOf={v.asOf} expected={v.expected} reason={v.reason} /> : null}
      {'pending' in v && v.pending ? (
        <Bar tone="fix" testId="pending-bar" icon={<IconClock size={18} />}>
          {md(v.pending.expected)} 的数据还没到，应在 本地 {mdhm(v.pending.dueAt, localZone)} 前到齐。以下是 {md(doc.env?.as_of)} 的内容。
        </Bar>
      ) : null}
      {v.kind === 'insufficient' ? (
        <Bar tone="fix">
          <StatusTag status="insufficient" /> {v.reason}
        </Bar>
      ) : null}
      {doc.data !== null ? (
        <>
          {children(doc.data)}
          {doc.env?.notes.filter((n) => !skipNote?.(n)).map((n) => (
            <Bar key={n} tone="fix">
              {n}
            </Bar>
          ))}
          <SourceFoot>
            数据日 {md(doc.env?.as_of)} · 来源：{doc.env?.source ?? '没有写明'}
          </SourceFoot>
        </>
      ) : (
        <ErrorState kind={v.kind === 'failed' || v.kind === 'unknown' ? v.kind : 'missing'} reason={'reason' in v && v.reason ? v.reason : '没有内容'} />
      )}
    </>
  )
}
