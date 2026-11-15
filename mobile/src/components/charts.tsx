import type { ReactNode } from 'react'

// 手写的小图形（C10）：横向条形、正负条形、堆叠条、进度条。不引图表库。
// 规矩：只有一个数轴，不做双轴；图形的颜色只用设计令牌里的强调色和分类色板，文字一律用文字色；
// 每个图形都有读屏标签（role="img" 加 aria-label），条形的长度和旁边写出来的数字来自同一个值（data-value 可核对）。

/** 值在 [0, max] 里占多少，按百分比，夹在 0 到 100 之间。max 不是正数时是 0 */
export function barPct(value: number, max: number): number {
  if (!(max > 0) || !Number.isFinite(value)) return 0
  return Math.max(0, Math.min(100, (value / max) * 100))
}

/** 分类色板：只给图形用。少于这个数的分段各用一色；更多的并成"其余"，用最后一色 */
export const SERIES = ['bg-c1', 'bg-c2', 'bg-c3', 'bg-c4', 'bg-c5'] as const
export const SERIES_REST = 'bg-c6'

/** 横向条形：长度 = value / max */
export function HBar({ value, max, label, testId = 'hbar', thin = false }: { value: number; max: number; label: string; testId?: string; thin?: boolean }) {
  const pct = barPct(value, max)
  return (
    <div role="img" aria-label={label} data-testid={testId} data-value={value} data-max={max} className={`w-full overflow-hidden rounded-full bg-muted ${thin ? 'h-1.5' : 'h-2'}`}>
      <div data-bar className="h-full rounded-full bg-accent" style={{ width: `${pct}%` }} />
    </div>
  )
}

/** 没有值的条形：只画虚线轨道，旁边的文字写明为什么没有 */
export function EmptyTrack({ label }: { label: string }) {
  return <div role="img" aria-label={label} data-testid="hbar-empty" className="h-2 w-full rounded-full border border-dashed border-line" />
}

/**
 * 正负条形：零在中间，正的往右（实心强调色），负的往左（浅色加描边）。
 * 正负靠方向、明暗和旁边的 ▲▼ 符号区分，不用红绿。
 */
export function DivergingBar({ value, maxAbs, label, testId = 'dbar' }: { value: number; maxAbs: number; label: string; testId?: string }) {
  const pct = barPct(Math.abs(value), maxAbs) / 2
  const pos = value >= 0
  return (
    <div role="img" aria-label={label} data-testid={testId} data-value={value} data-max={maxAbs} className="relative h-3 w-full rounded-full bg-muted">
      <div aria-hidden className="absolute bottom-[-3px] left-1/2 top-[-3px] w-px bg-faint" />
      <div
        data-bar
        className={`absolute top-0 h-full ${pos ? 'rounded-r-full bg-accent' : 'rounded-l-full border border-accent bg-accent-soft'}`}
        style={pos ? { left: '50%', width: `${pct}%` } : { right: '50%', width: `${pct}%` }}
      />
    </div>
  )
}

export interface StackPart {
  key: string
  label: string
  value: number
  cls: string
}

/** 把若干分段整理成堆叠条：前 n 个各一色，其余并成一段 */
export function stackParts(items: { key: string; label: string; value: number }[], n = SERIES.length): StackPart[] {
  const head = items.slice(0, n).map((x, i) => ({ ...x, cls: SERIES[i] }))
  const rest = items.slice(n)
  if (rest.length === 0) return head
  const sum = rest.reduce((a, x) => a + x.value, 0)
  return [...head, { key: '__rest', label: `其余 ${rest.length} 只`, value: Math.round(sum * 10) / 10, cls: SERIES_REST }]
}

/** 水平堆叠条：各段长度按占比，段间留缝 */
export function StackBar({ parts, total, label, testId = 'stackbar' }: { parts: StackPart[]; total: number; label: string; testId?: string }) {
  return (
    <div role="img" aria-label={label} data-testid={testId} className="flex h-3 w-full gap-[2px] overflow-hidden rounded-full bg-muted">
      {parts.map((p) => (
        <div key={p.key} data-bar data-key={p.key} data-value={p.value} className={`h-full first:rounded-l-full last:rounded-r-full ${p.cls}`} style={{ width: `${barPct(p.value, total)}%` }} />
      ))}
    </div>
  )
}

/** 进度条：已完成 / 总数。总数是 0 时只画空轨道 */
export function Progress({ done, total, label, testId = 'progress' }: { done: number; total: number; label: string; testId?: string }) {
  return (
    <div role="img" aria-label={label} data-testid={testId} data-value={done} data-max={total} className="h-1.5 w-full overflow-hidden rounded-full bg-muted">
      <div data-bar className="h-full rounded-full bg-accent" style={{ width: `${barPct(done, total)}%` }} />
    </div>
  )
}

/** 色块：图例里用，和图形同色；旁边一定有文字 */
export function Swatch({ cls }: { cls: string }) {
  return <span aria-hidden className={`inline-block h-2.5 w-2.5 shrink-0 rounded-[3px] ${cls}`} />
}

/** "查看数字"：图形的文字等价物，一张表 */
export function NumbersTable({ head, rows, testId = 'numbers' }: { head: string[]; rows: ReactNode[][]; testId?: string }) {
  return (
    <details data-testid={testId} className="group mt-2">
      <summary className="cursor-pointer select-none list-none text-caption font-medium text-accent">查看数字</summary>
      <table className="num mt-2 w-full border-collapse text-caption">
        <thead>
          <tr className="text-faint">
            {head.map((h, i) => (
              <th key={h} className={`py-1 font-normal ${i === 0 ? 'text-left' : 'text-right'}`}>
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i} className="border-t border-line">
              {r.map((c, j) => (
                <td key={j} className={`py-1.5 ${j === 0 ? 'text-left text-sub' : 'text-right text-ink'}`}>
                  {c}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </details>
  )
}
