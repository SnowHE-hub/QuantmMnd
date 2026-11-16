import { useLayoutEffect, useRef, useState, type ReactNode } from 'react'

// 手写的小图形：横向条形、正负条形、进度条、持仓构成的分段条。不引图表库（折线图留给批次 2）。
// 规矩（规格 5.6）：一张图一个数轴；图形的颜色只用设计令牌里的强调色和分类色板，文字一律用文字色（条内文字除外，用配好的 on-s* 色）；
// 每个图形都有读屏标签（role="img" 加 aria-label），图上的数都能在旁边或表里读到（data-value 可核对）。

/** 值在 [0, max] 里占多少，按百分比，夹在 0 到 100 之间。max 不是正数时是 0 */
export function barPct(value: number, max: number): number {
  if (!(max > 0) || !Number.isFinite(value)) return 0
  return Math.max(0, Math.min(100, (value / max) * 100))
}

/** 分类色板：只给图形用，按固定顺序分配，不循环。前 4 段各用一色；更多的并成"其余"，用中性灰。
 *  cls 给色块和分段（bg-*），fill 给 SVG（fill-*），on 是段内文字色；三者是同一个令牌 */
export const SERIES = ['bg-s1', 'bg-s2', 'bg-s3', 'bg-s4'] as const
export const SERIES_REST = 'bg-s-neutral'
const FILL: Record<string, string> = { 'bg-s1': 'fill-s1', 'bg-s2': 'fill-s2', 'bg-s3': 'fill-s3', 'bg-s4': 'fill-s4', 'bg-s-neutral': 'fill-s-neutral' }
const ON: Record<string, string> = { 'bg-s1': 'text-on-s1', 'bg-s2': 'text-on-s2', 'bg-s3': 'text-on-s3', 'bg-s4': 'text-on-s4', 'bg-s-neutral': 'text-on-s-neutral' }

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
 * accent：正的用实心强调色，负的用实心中性色；neutral：正负都用实心中性色，只靠方向区分。不用红绿。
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
      <rect data-bar data-dir={pos ? 'right' : 'left'} x={pos ? '50%' : f(50 - pct)} y="2" width={f(pct)} height="12" rx="3" className={negFill(tone, pos)} />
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
  /** 段内文字色 */
  on: string
}

/** 把若干分段整理成构成条：前 n 个各一色，其余并成一段"其余 N 只" */
export function stackParts(items: { key: string; label: string; value: number }[], n = SERIES.length): StackPart[] {
  const head = items.slice(0, n).map((x, i) => ({ ...x, cls: SERIES[i] as string, fill: FILL[SERIES[i]], on: ON[SERIES[i]] }))
  const rest = items.slice(n)
  if (rest.length === 0) return head
  const sum = rest.reduce((a, x) => a + x.value, 0)
  return [...head, { key: '__rest', label: `其余 ${rest.length} 只`, value: Math.round(sum * 10) / 10, cls: SERIES_REST, fill: FILL[SERIES_REST], on: ON[SERIES_REST] }]
}

/** 段和段之间的缝（露出卡片底色） */
export const SEG_GAP = 2
/** 段内文字左右各留 8 */
export const SEG_PAD = 16

/**
 * 段内写什么：先量再写（规格 5.4）。段宽 ≥ 文字宽 + 16 时写"名称 45.0%"；不够但放得下名称时只写名称；还不够就不写。
 * 不裁切、不用省略号。
 */
export function segLabel(name: string, pct: string, segWidth: number, measure: (text: string) => number): string | null {
  const full = `${name} ${pct}`
  if (measure(full) + SEG_PAD <= segWidth) return full
  if (measure(name) + SEG_PAD <= segWidth) return name
  return null
}

/** 各段的像素宽：整条宽度先扣掉缝（含右端留空那一段前面的缝），再按占比分 */
export function segWidths(values: number[], total: number, width: number): number[] {
  const sum = values.reduce((a, x) => a + x, 0)
  const slots = values.length + (total - sum > 0.05 ? 1 : 0)
  const usable = Math.max(0, width - SEG_GAP * Math.max(0, slots - 1))
  return values.map((v) => (total > 0 ? (usable * v) / total : 0))
}

let ctx: CanvasRenderingContext2D | null | undefined
/** 用 canvas 量 t5（13px）文字的宽度。量不了（测试环境没有 canvas）时返回无穷大：宁可不写，也不裁切 */
export function measureT5(text: string): number {
  try {
    if (ctx === undefined) ctx = typeof document === 'undefined' ? null : document.createElement('canvas').getContext('2d')
    if (!ctx) return Infinity
    ctx.font = `13px ${typeof window !== 'undefined' ? window.getComputedStyle(document.body).fontFamily || 'sans-serif' : 'sans-serif'}`
    return ctx.measureText(text).width
  } catch {
    return Infinity
  }
}

/**
 * 持仓构成的高分段条（规格 5.4）：高 28，每段宽度按占比，每段圆角 4，段与段之间留 2px 的缝；合计不到 total 时右端留空（muted 轨道），不拉伸。
 * 名称直接写在段里（放得下才写）；没写上的由下面表里每行开头的同色色块承担。读屏只读占比。
 * width、measure 可以注入（测试环境不做布局，量不到真实宽度）。
 */
export function SegBar({ parts, total, label, testId = 'segbar', onPick, width, measure = measureT5 }: { parts: StackPart[]; total: number; label: string; testId?: string; onPick?: (key: string) => void; width?: number; measure?: (text: string) => number }) {
  const ref = useRef<HTMLDivElement | null>(null)
  const [w, setW] = useState(0)
  useLayoutEffect(() => {
    if (width !== undefined) return
    const read = () => setW(ref.current?.clientWidth ?? 0)
    read()
    window.addEventListener('resize', read)
    return () => window.removeEventListener('resize', read)
  }, [width])
  const W = width ?? w
  const sum = parts.reduce((a, p) => a + p.value, 0)
  const widths = segWidths(parts.map((p) => p.value), total, W)
  // 留空的那一段也取一位小数（占比本来就是一位小数），免得浮点尾数写进样式里
  const rest = Math.round((total - sum) * 10) / 10
  return (
    <div ref={ref} role="img" aria-label={label} data-testid={testId} data-total={total} className="flex h-7 w-full gap-0.5">
      {parts.map((p, i) => {
        const text = W > 0 ? segLabel(p.label, `${p.value.toFixed(1)}%`, widths[i], measure) : null
        return (
          <span
            key={p.key}
            aria-hidden
            data-seg
            data-key={p.key}
            data-value={p.value}
            data-cls={p.cls}
            data-width={W > 0 ? widths[i].toFixed(2) : undefined}
            onClick={onPick ? () => onPick(p.key) : undefined}
            style={{ flex: `${p.value} 1 0` }}
            className={`flex h-full min-w-0 items-center overflow-hidden whitespace-nowrap rounded-[4px] text-t5 ${text ? 'px-2' : ''} ${p.cls} ${p.on}`}
          >
            {text}
          </span>
        )
      })}
      {rest > 0.05 ? <span aria-hidden data-seg-rest data-value={rest} style={{ flex: `${rest} 1 0` }} className="h-full rounded-[4px] bg-muted" /> : null}
    </div>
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

/** 色块：10×10，和构成条里那一段同色；旁边一定有文字。data-cls 给测试核对色块和条里那一段是同一色 */
export function Swatch({ cls }: { cls: string }) {
  return <span aria-hidden data-testid="swatch" data-cls={cls} className={`inline-block h-2.5 w-2.5 shrink-0 rounded-[3px] ${cls}`} />
}

/** "查看数字"：图形的文字等价物，一张表 */
export function NumbersTable({ head, rows, testId = 'numbers' }: { head: string[]; rows: ReactNode[][]; testId?: string }) {
  return (
    <details data-testid={testId} className="group mt-2">
      <summary className="inline-flex min-h-11 min-w-11 cursor-pointer select-none items-center text-t4 text-accent">查看数字</summary>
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
