import type { ReactNode } from 'react'
import type { SyncState } from '../contract/types'
import type { Loaded } from '../data/snapshot'
import { md, mdhm } from '../util/time'
import { Bar, ErrorState, OfflineBar, StaleBar, StatusTag } from './status'

export function PageHead({ title, sub }: { title: string; sub?: ReactNode }) {
  return (
    <div className="border-b border-line px-[14px] pb-2.5 pt-[14px]">
      <h3 className="m-0 text-base font-semibold">{title}</h3>
      {sub ? <div className="mt-0.5 text-[12.5px] text-sub">{sub}</div> : null}
    </div>
  )
}

export function Row({ left, right }: { left: ReactNode; right?: ReactNode }) {
  return (
    <div className="flex justify-between gap-2.5 border-b border-line px-[14px] py-[9px] text-[13px]">
      <span>{left}</span>
      {right !== undefined ? <span className="shrink-0 text-right text-sub">{right}</span> : null}
    </div>
  )
}

export function SecTitle({ children }: { children: ReactNode }) {
  return <div className="px-[14px] pb-1 pt-3 text-xs tracking-wider text-sub">{children}</div>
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
}: {
  doc: Loaded<T>
  sync: SyncState
  localZone?: string
  children: (data: T) => ReactNode
}) {
  const v = doc.view
  return (
    <>
      <OfflineBar sync={sync} localZone={localZone} />
      {v.kind === 'stale' ? <StaleBar asOf={v.asOf} expected={v.expected} reason={v.reason} /> : null}
      {'pending' in v && v.pending ? (
        <Bar tone="fix" testId="pending-bar">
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
          {doc.env?.notes.map((n) => (
            <Bar key={n} tone="fix">
              {n}
            </Bar>
          ))}
          <Bar tone="fix">
            <span className="text-[11px]">
              数据日 {md(doc.env?.as_of)} · 来源：{doc.env?.source ?? '没有写明'}
            </span>
          </Bar>
        </>
      ) : (
        <ErrorState kind={v.kind === 'failed' || v.kind === 'unknown' ? v.kind : 'missing'} reason={'reason' in v && v.reason ? v.reason : '没有内容'} />
      )}
    </>
  )
}
