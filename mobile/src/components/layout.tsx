import { useContext, useState, type ReactNode } from 'react'
import type { SyncState } from '../contract/types'
import type { Loaded } from '../data/snapshot'
import { shown } from '../copy/display'
import { md, mdhm } from '../util/time'
import { ErrorState, errorSpec, offlineSpec, staleSpec } from './status'
import { ExampleMode } from './stock'
import { IconInfo } from './icons'
import { Button, Chevron, PageBanner, Sheet, Tag } from './ui'

// 页面骨架（设计第二轮，规格 3.2、3.3）：卡片、成组的行、区块标题、页脚、一份文件的通用外壳。
// 卡片与卡片之间 12，页面左右边距 16，卡片内边距 16。卡片不嵌套卡片。

/** 不在标签页里的几页（启动、配对、验证）用的标题 */
export function PageHead({ title, sub }: { title: ReactNode; sub?: ReactNode; eyebrow?: ReactNode }) {
  return (
    <div className="px-gutter pb-3 pt-4">
      <h1 className="m-0 text-t2 text-ink">{title}</h1>
      {sub ? <div className="mt-1 text-t5 text-sub">{sub}</div> : null}
    </div>
  )
}

/** 每页常驻的那一句说明（最多一句、不超过 30 个汉字），右端可以带一个 ⓘ */
export function Lead({ children, info, testId = 'page-lead' }: { children: ReactNode; info?: ReactNode; testId?: string }) {
  return (
    <div className="mx-gutter mb-2 flex items-center justify-between gap-2 px-1">
      <p data-testid={testId} className="m-0 text-t4 text-sub">
        {children}
      </p>
      {info}
    </div>
  )
}

/** 卡片：surface 底，细边线，圆角 16，e1，内边距 16 */
export function Card({ children, className = '', testId, ...rest }: { children: ReactNode; className?: string; testId?: string } & Record<`data-${string}`, string | undefined>) {
  return (
    <div data-testid={testId} {...rest} className={`mx-gutter mb-3 rounded-card border border-line bg-surface p-4 shadow-e1 ${className}`}>
      {children}
    </div>
  )
}

/** 成组的行：内边距为 0 的卡片，细边线，行间 1px 细线 */
export function Group({ children, testId }: { children: ReactNode; testId?: string }) {
  return (
    <div data-testid={testId} className="mx-gutter mb-3 overflow-hidden rounded-card border border-line bg-surface shadow-e1">
      {children}
    </div>
  )
}

const ROW = 'flex min-h-14 w-full items-center justify-between gap-3 border-b border-line px-4 py-2.5 text-left text-t4 text-ink last:border-b-0'

/** 列表行：主文字、右侧值、可省的一句灰字说明。不能点的行没有 › */
export function Row({ left, right, sub, testId }: { left: ReactNode; right?: ReactNode; sub?: ReactNode; testId?: string }) {
  return (
    <div data-testid={testId} className={ROW}>
      <span className="min-w-0">
        {left}
        {sub ? <span className="block text-t5 text-sub">{sub}</span> : null}
      </span>
      {right !== undefined ? <span className="num shrink-0 text-right text-sub">{right}</span> : null}
    </div>
  )
}

/** 能点的列表行：整行是按钮，带触控反馈，右端有 › */
export function RowButton({ left, right, sub, onClick, testId }: { left: ReactNode; right?: ReactNode; sub?: ReactNode; onClick: () => void; testId?: string }) {
  return (
    <button type="button" data-testid={testId} onClick={onClick} className={`${ROW} press transition-colors hover:bg-muted active:bg-muted`}>
      <span className="min-w-0 flex-1">
        {left}
        {sub ? <span className="block text-t5 text-sub">{sub}</span> : null}
      </span>
      {right !== undefined ? <span className="num shrink-0 text-right text-sub">{right}</span> : null}
      <Chevron />
    </button>
  )
}

/** 一行，点开是底部弹层（"成本怎么算""查看电脑上的原话"） */
export function RowSheet({ left, right, title, children, testId, raw }: { left: ReactNode; right?: ReactNode; title: string; children: ReactNode; testId?: string; raw?: boolean }) {
  const [open, setOpen] = useState(false)
  return (
    <>
      <RowButton left={left} right={right} onClick={() => setOpen(true)} testId={testId} />
      {open ? (
        <Sheet title={title} onClose={() => setOpen(false)} testId={testId ? `${testId}-sheet` : 'sheet'} raw={raw}>
          {children}
        </Sheet>
      ) : null}
    </>
  )
}

/** 区块标题：t5 中等字重辅助色，带细竖线层次 */
export function SecTitle({ children }: { children: ReactNode }) {
  return (
    <div className="mx-gutter mb-2 mt-3 flex items-center gap-2 px-1 pt-0.5 text-t5 font-medium text-sub">
      <span aria-hidden className="h-3 w-1 shrink-0 rounded-full bg-axis" />
      <span className="min-w-0 flex flex-wrap items-center gap-1.5">{children}</span>
    </div>
  )
}

/** 卡片外的一段辅助说明 */
export function Note({ children, testId }: { children: ReactNode; testId?: string }) {
  return (
    <p data-testid={testId} className="mx-gutter mb-3 mt-0 px-1 text-t5 text-sub">
      {children}
    </p>
  )
}

/** "电脑上的原话"：电脑传来、需要原样给用户看的文字只出现在这个弹层里（规格 4.14.2 的例外） */
export function RawWords({ lines, label = '数据说明', testId = 'raw-words' }: { lines: string[]; label?: string; testId?: string }) {
  const [open, setOpen] = useState(false)
  if (lines.length === 0) return null
  return (
    <>
      <Button variant="text" data-testid={testId} onClick={() => setOpen(true)} className="-ml-2">
        {label}
      </Button>
      {open ? (
        <Sheet title="电脑上的原话" onClose={() => setOpen(false)} testId={`${testId}-sheet`} raw>
          {lines.map((l) => (
            <p key={l} className="m-0 break-all">
              {l}
            </p>
          ))}
        </Sheet>
      ) : null}
    </>
  )
}

/**
 * 页脚：t5 弱文字。示例模式在后面加"示例数据"。
 * raw：电脑写的说明（"电脑上的原话"）。收在行尾的 ⓘ 里，不在页脚下面单独挂一个文字按钮（Judge P3-14）。
 */
export function Foot({ children, testId = 'page-foot', raw = [] }: { children: ReactNode; testId?: string; raw?: string[] }) {
  const example = useContext(ExampleMode)
  const [open, setOpen] = useState(false)
  return (
    <div data-testid={testId} className="mx-gutter mb-2 flex items-center justify-between gap-2 px-1 pt-1 text-t5 text-faint">
      <span className="min-w-0">
        {children}
        {/* S12：联网包里这半句不进包 */}
        {__QM_EXAMPLE__ && example ? ' · 示例数据' : null}
      </span>
      {raw.length > 0 ? (
        <button type="button" aria-label="数据说明" data-testid="raw-words" data-btn="icon" onClick={() => setOpen(true)} className="-my-3 -mr-3 inline-flex min-h-11 min-w-11 shrink-0 items-center justify-center text-faint">
          <IconInfo size={18} />
        </button>
      ) : null}
      {open ? (
        <Sheet title="电脑上的原话" onClose={() => setOpen(false)} testId="raw-words-sheet" raw>
          {raw.map((l) => (
            <p key={l} className="m-0 break-all">
              {l}
            </p>
          ))}
        </Sheet>
      ) : null}
    </div>
  )
}

/**
 * 一份文件的通用外壳：顶上至多一条横幅（陈旧、离线、失败），下面是内容和页脚。
 * 失败、缺失、未知时不渲染内容，也不拿旧内容顶替；电脑写的原因收进弹层"电脑上的原话"。陈旧时带着横幅渲染旧数据。
 */
export function DocView<T>({
  doc,
  sync,
  localZone,
  children,
  skipNote,
  foot,
  head,
  raw,
}: {
  doc: Loaded<T>
  sync: SyncState
  localZone?: string
  children: (data: T) => ReactNode
  /** 页面上已经用别的方式说过的那句说明：不再重复 */
  skipNote?: (note: string) => boolean
  /** 页脚里跟在数据日后面的话 */
  foot?: ReactNode
  /** 横幅下面、内容上面的东西（页头的一句话）。出错时也照常显示 */
  head?: ReactNode
  /** 这一页另外要收进页脚 ⓘ 的电脑原话 */
  raw?: (data: T) => string[]
}) {
  const v = doc.view
  const bad = doc.data === null
  const kind = v.kind === 'failed' || v.kind === 'unknown' ? v.kind : 'missing'
  // 陈旧时电脑写的原因不上页面（横幅只说人话），和说明一起收进"电脑上的原话"
  const notes = [...(v.kind === 'stale' && v.reason ? [v.reason] : []), ...(doc.env?.notes ?? []).filter((n) => !skipNote?.(n))]
  return (
    <>
      <PageBanner own={[bad ? errorSpec(kind) : null, v.kind === 'stale' ? staleSpec(v.asOf, v.expected) : null, offlineSpec(sync, localZone)]} />
      {head}
      {v.kind === 'insufficient' ? (
        <Note testId="insufficient-note">
          <Tag kind="warn">证据不足</Tag> {shown(v.reason)}
        </Note>
      ) : null}
      {doc.data !== null ? (
        <>
          {children(doc.data)}
          <Foot raw={[...notes, ...(raw ? raw(doc.data) : [])]}>
            数据日 {md(doc.env?.as_of)}
            {'pending' in v && v.pending ? (
              <span data-testid="pending-bar">
                {' '}
                · {md(v.pending.expected)} 的数据预计 {mdhm(v.pending.dueAt, localZone)} 前到
              </span>
            ) : null}
            {foot}
          </Foot>
        </>
      ) : (
        <ErrorState kind={kind} reason={'reason' in v && v.reason ? v.reason : '没有内容'} />
      )}
    </>
  )
}
