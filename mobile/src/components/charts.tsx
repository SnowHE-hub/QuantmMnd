import type { ReactNode } from 'react'

// 手写的小图形（C10）：横向条形、正负条形、堆叠条、进度条。都是内联 SVG，不引图表库。
// 长度用百分比写在 rect 的 x、width 上（SVG 没有 viewBox 时百分比按图形宽度算，圆角不会被拉变形）。
// 规矩：只有一个数轴，不做双轴；图形的颜色只用设计令牌里的强调色和分类色板（fill-* 类名），文字一律用文字色；
// 每个图形都有读屏标签（role="img" 加 aria-label），条形的长度和旁边写出来的数字来自同一个值（data-value 可核对）。
// C10.1：分类色板减到 4 色加"其余"，任意两色在三种色盲模拟下可分；负数和子项贡献用实心的中性色（bar-neutral），
// 对卡片底和轨道的对比度都不小于 3:1；空轨道的虚线用弱文字色，看得清。

/** 值在 [0, max] 里占多少，按百分比，夹在 0 到 100 之间。max 不是正数时是 0 */
export function barPct(value: number, max: number): number {
  if (!(max > 0) || !Number.isFinite(value)) return 0
  return Math.max(0, Math.min(100, (value / max) * 100))
}

/** 分类色板：只给图形用。前 4 段各用一色；更多的并成"其余"，用 c5。
 *  cls 给色块（bg-*），fill 给 SVG（fill-*），两者是同一个令牌 */
export const SERIES = ['bg-s1', 'bg-s2', 'bg-s3', 'bg-s4'] as const
export const SERIES_REST = 'bg-s-neutral'
const FILL: Record<string, string> = { 'bg-s1': 'fill-s1', 'bg-s2': 'fill-s2', 'bg-s3': 'fill-s3', 'bg-s4': 'fill-s4', 'bg-s-neutral': 'fill-s-neutral' }

const f = (x: number) => `${x}%`

/** 横向条形：长度 = value / max。一条轨道（muted）加一条实心（accent） */
export function HBar({ value, max, label, testId = 'hbar', thin = false, tone = 'accent' }: { value: number; max: number; label: string; testId?: string; thin?: boolean; tone?: 'accent' | 'neutral' }) {
  const h = thin ? 6 : 8
  const pct = barPct(value, max)
  return (
    <svg role="img" aria-label={label} data-testid={testId} data-value={value} data-max={max} width="100%" height={h} className="block">
      <rect x="0" y="0" width="100%" height={h} rx={h / 2} className="fill-muted" />
      <rect data-bar x="0" y="0" width={f(pct)} height={h} rx={h / 2} className={tone === 'neutral' ? 'fill-s-neutral' : 'fill-accent'} />
    </svg>
  )
}

/** 没有值的条形：只画虚线轨道，旁边的文字写明为什么没有 */
export function EmptyTrack({ label }: { label: string }) {
  return (
    <svg role="img" aria-label={label} data-testid="hbar-empty" width="100%" height="8" className="block overflow-visible">
      <rect x="0" y="0.5" width="100%" height="7" rx="3.5" className="fill-transparent stroke-faint" strokeDasharray="3 3" />
    </svg>
  )
}

/**
 * 正负条形：零在中间，正的往右，负的往左。
 * accent：正的用实心强调色，负的用实心中性色（明暗不同，旁边另有 ▲▼ 符号）；
 * neutral：正负都用实心中性色，只靠方向区分（子项贡献用它，免得和分数条混淆）。不用红绿。
 */
export function negFill(tone: 'accent' | 'neutral', pos: boolean): string {
  return tone === 'accent' && pos ? 'fill-accent' : 'fill-s-neutral'
}

export function DivergingBar({ value, maxAbs, label, testId = 'dbar', tone = 'accent' }: { value: number; maxAbs: number; label: string; testId?: string; tone?: 'accent' | 'neutral' }) {
  const pct = barPct(Math.abs(value), maxAbs) / 2
  const pos = value >= 0
  return (
    <svg role="img" aria-label={label} data-testid={testId} data-value={value} data-max={maxAbs} width="100%" height="16" className="block overflow-visible">
      <rect x="0" y="2" width="100%" height="12" rx="6" className="fill-muted" />
      <rect
        data-bar
        data-dir={pos ? 'right' : 'left'}
        x={pos ? '50%' : f(50 - pct)}
        y="2"
        width={f(pct)}
        height="12"
        rx="3"
        className={negFill(tone, pos)}
      />
      <line x1="50%" x2="50%" y1="0" y2="16" className="stroke-faint" strokeWidth="1" />
    </svg>
  )
}

export interface StackPart {
  key: string
  label: string
  value: number
  cls: string
  fill: string
}

/** 把若干分段整理成堆叠条：前 n 个各一色，其余并成一段 */
export function stackParts(items: { key: string; label: string; value: number }[], n = SERIES.length): StackPart[] {
  const head = items.slice(0, n).map((x, i) => ({ ...x, cls: SERIES[i] as string, fill: FILL[SERIES[i]] }))
  const rest = items.slice(n)
  if (rest.length === 0) return head
  const sum = rest.reduce((a, x) => a + x.value, 0)
  return [...head, { key: '__rest', label: `其余 ${rest.length} 只`, value: Math.round(sum * 10) / 10, cls: SERIES_REST, fill: FILL[SERIES_REST] }]
}

/** 水平堆叠条：各段长度按占比，从左往右接着画；段和段之间用卡片底色描一道缝 */
export function StackBar({ parts, total, label, testId = 'stackbar' }: { parts: StackPart[]; total: number; label: string; testId?: string }) {
  let at = 0
  return (
    <svg role="img" aria-label={label} data-testid={testId} width="100%" height="12" className="block">
      <clipPath id={`${testId}-clip`}>
        <rect x="0" y="0" width="100%" height="12" rx="6" />
      </clipPath>
      <g clipPath={`url(#${testId}-clip)`}>
        <rect x="0" y="0" width="100%" height="12" className="fill-muted" />
        {parts.map((p) => {
          const w = barPct(p.value, total)
          const x = at
          at += w
          return <rect key={p.key} data-bar data-key={p.key} data-value={p.value} x={f(x)} y="0" width={f(w)} height="12" className={`${p.fill} stroke-surface`} strokeWidth="2" />
        })}
      </g>
    </svg>
  )
}

/** 进度条：已完成 / 总数。总数是 0 时只画空轨道 */
export function Progress({ done, total, label, testId = 'progress' }: { done: number; total: number; label: string; testId?: string }) {
  return (
    <svg role="img" aria-label={label} data-testid={testId} data-value={done} data-max={total} width="100%" height="6" className="block">
      <rect x="0" y="0" width="100%" height="6" rx="3" className="fill-muted" />
      <rect data-bar x="0" y="0" width={f(barPct(done, total))} height="6" rx="3" className="fill-accent" />
    </svg>
  )
}

/** 色块：图例里用，和图形同色；旁边一定有文字。data-cls 给测试核对色块和条里那一段是同一色 */
export function Swatch({ cls }: { cls: string }) {
  return <span aria-hidden data-testid="swatch" data-cls={cls} className={`inline-block h-2.5 w-2.5 shrink-0 rounded-[3px] ${cls}`} />
}

/** "查看数字"：图形的文字等价物，一张表 */
export function NumbersTable({ head, rows, testId = 'numbers' }: { head: string[]; rows: ReactNode[][]; testId?: string }) {
  return (
    <details data-testid={testId} className="group mt-2">
      <summary className="inline-flex min-h-11 cursor-pointer select-none list-none items-center text-t5 font-medium text-accent">查看数字</summary>
      <table className="num mt-2 w-full border-collapse text-t5">
        <thead>
          <tr className="text-sub">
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
