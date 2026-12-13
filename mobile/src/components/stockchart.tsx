import type { ReactNode } from 'react'
import type { StockPrices } from '../contract/types'
import { md } from '../util/time'
import { LineChart, dayText, tradingOrdinals, useActiveIndex, type ChartSeries } from './linechart'
import { ExampleTag } from './stock'

// 个股涨跌幅卡（设计第二轮批次 2.3；规格 5.3、4.3，修订 7、9，预登记第 18 节）。
// 只画 stockPricesOf 给的块（已经过 5.8 的校验，不合规的 td 已经去掉）。一个系列，s1；面积到 0 线 10%；y 轴整数百分比带符号。
// 横轴：td → 快照的交易日历（D24）→ 下标等距；停牌的交易日照样占位，线不断开。
// 入选日标记：日期在 dates 里的才画，形状按“大脑 > 纸面委托 > 盘前候选”；段名先去重（P3-17）。

export const SECTION_NAME: Record<string, string> = { premarket: '盘前候选', paper_orders: '纸面委托', brain: '大脑标记' }
const SECTION_ORDER = ['premarket', 'paper_orders', 'brain']
type Shape = 'circle' | 'square' | 'diamond'
const SHAPE_GLYPH: Record<Shape, string> = { circle: '●', square: '■', diamond: '◆' }
const SHAPE_SECTION: Record<Shape, string> = { circle: 'premarket', square: 'paper_orders', diamond: 'brain' }

/** 带符号的百分比，两位小数；负号用 −（U+2212） */
export function pctText(v: number): string {
  const a = Math.abs(v).toFixed(2)
  return `${v > 0 && a !== '0.00' ? '+' : v < 0 && a !== '0.00' ? '−' : ''}${a}%`
}
/** y 刻度：带符号的整数百分比（stepDecimals = 0 与之一致） */
export const tickPct = (v: number) => `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(Math.round(v))}%`

/** 某一天在哪些名单上：按固定顺序、去重（P3-17） */
export function sectionsOn(p: StockPrices): Map<string, string[]> {
  const out = new Map<string, string[]>()
  for (const m of p.marks) {
    const have = new Set([...(out.get(m.date) ?? []), ...m.sections])
    out.set(
      m.date,
      SECTION_ORDER.filter((s) => have.has(s)),
    )
  }
  return out
}

/** 一天的标记形状：大脑 > 纸面委托 > 盘前候选 */
export function shapeOf(sections: string[]): Shape | null {
  if (sections.includes('brain')) return 'diamond'
  if (sections.includes('paper_orders')) return 'square'
  if (sections.includes('premarket')) return 'circle'
  return null
}

function Mark({ shape, cx, cy, date }: { shape: Shape; cx: number; cy: number; date: string }): ReactNode {
  const common = { 'data-mark': shape, 'data-date': date, className: 'fill-ink stroke-surface', strokeWidth: 2 }
  if (shape === 'circle') return <circle {...common} cx={cx} cy={cy} r={4.5} />
  if (shape === 'square') return <rect {...common} x={cx - 4.5} y={cy - 4.5} width={9} height={9} />
  return <path {...common} d={`M${cx},${cy - 6}L${cx + 6},${cy}L${cx},${cy + 6}L${cx - 6},${cy}Z`} />
}

export function StockPricesCard({ block, calendar, width }: { block: StockPrices; calendar: readonly string[] | null; width?: number }) {
  const { active, onActive, onRelease, wrap } = useActiveIndex()
  const n = block.dates.length
  const i = active ?? n - 1
  const on = sectionsOn(block)
  const inSeries = new Set(block.dates)
  const drawn = [...on.entries()].filter(([d, s]) => inSeries.has(d) && shapeOf(s) !== null)
  const shapes = new Set(drawn.map(([, s]) => shapeOf(s) as Shape))
  const legend = (['circle', 'square', 'diamond'] as Shape[]).filter((s) => shapes.has(s))
  const positions = block.td ?? tradingOrdinals(block.dates, calendar)
  const series: ChartSeries[] = [{ key: 'pct', name: '涨跌幅', color: 's1', style: 'solid', values: block.pct, endDot: true, area: 0.1, format: pctText }]
  const hi = Math.max(...block.pct)
  const lo = Math.min(...block.pct)
  const label = `涨跌幅最新 ${pctText(block.pct[n - 1])}，期间最高 ${pctText(hi)}，最低 ${pctText(lo)}，${drawn.length} 天在名单上。逐日数字见下方查看数字`
  const today = on.get(block.dates[i]) ?? []
  const last = block.dates[n - 1]
  // 查看数字：每个点一行，再加上不在 dates 里的标记日期（涨跌幅写“—”）；最新的在上
  const extraDays = [...on.keys()].filter((d) => !inSeries.has(d))
  const rows = [...block.dates.map((d, k) => ({ d, v: pctText(block.pct[k]) })), ...extraDays.map((d) => ({ d, v: '—' }))].sort((a, b) => (a.d < b.d ? 1 : a.d > b.d ? -1 : 0))
  const idx = new Map(block.dates.map((d, k) => [d, k]))
  return (
    <div ref={wrap} data-testid="stock-prices" className="mx-gutter mb-3 rounded-card border border-line bg-surface p-4 shadow-e1">
      <div className="flex items-center justify-between gap-2 text-t3 font-medium text-ink">
        <span className="flex min-w-0 items-center">
          <span data-testid="stock-prices-title" className="truncate">
            涨跌幅（相对 {n} 个交易日前）
          </span>
          <ExampleTag />
        </span>
      </div>
      <div data-testid="stock-prices-readout" className="num mt-2 flex items-center justify-between gap-3 rounded-inner bg-muted px-3 py-2">
        <div className="min-w-0">
          <div data-testid="stock-prices-date" className="text-t5 text-sub">
            {dayText(block.dates[i])}
            {active === null ? (block.complete ? ' · 最新' : ` · 截至 ${md(last)}`) : ''}
          </div>
          <div data-testid="stock-prices-on" className="min-h-[1.25em] text-t5 text-sub">
            {today.length ? `当天在名单上：${today.map((s) => SECTION_NAME[s]).join('、')}` : ' '}
          </div>
        </div>
        <span data-testid="stock-prices-value" className="shrink-0 text-t2 text-ink">
          {pctText(block.pct[i])}
        </span>
      </div>
      {block.through !== last ? (
        <p data-testid="stock-prices-through" className="mb-0 mt-1.5 text-t5 text-sub">
          行情截至 {md(block.through)}
        </p>
      ) : null}
      <div className="mt-3">
        <LineChart
          dates={block.dates}
          series={series}
          active={active}
          onActive={onActive}
          onRelease={onRelease}
          baseline={0}
          stepDecimals={0}
          tickFormat={tickPct}
          positions={positions}
          width={width}
          label={label}
          valueFormat={pctText}
          testId="stock-chart"
          overlay={({ x, y }) => (
            <g data-marks>
              {drawn.map(([d, s]) => {
                const k = idx.get(d) as number
                return <Mark key={d} shape={shapeOf(s) as Shape} cx={x(k)} cy={y(block.pct[k])} date={d} />
              })}
            </g>
          )}
        />
      </div>
      <div data-testid="stock-prices-summary" className="num mt-3 grid grid-cols-3 gap-2">
        <div className="rounded-inner bg-muted px-2.5 py-2">
          <div className="text-t5 text-faint">期间最高</div>
          <div className="mt-0.5 text-t4 font-medium text-ink">{pctText(hi)}</div>
        </div>
        <div className="rounded-inner bg-muted px-2.5 py-2">
          <div className="text-t5 text-faint">期间最低</div>
          <div className="mt-0.5 text-t4 font-medium text-ink">{pctText(lo)}</div>
        </div>
        <div className="rounded-inner bg-muted px-2.5 py-2">
          <div className="text-t5 text-faint">入选天数</div>
          <div className="mt-0.5 text-t4 font-medium text-ink">{drawn.length} 天</div>
        </div>
      </div>
      {legend.length ? (
        <p data-testid="stock-prices-legend" className="mb-0 mt-2.5 rounded-inner bg-muted px-2.5 py-1.5 text-t5 text-sub">
          {legend.map((s) => `${SHAPE_GLYPH[s]} ${SECTION_NAME[SHAPE_SECTION[s]]}`).join(' ')}
        </p>
      ) : null}
      <details data-testid="stock-prices-numbers" className="mt-2 border-t border-line pt-1">
        <summary className="inline-flex min-h-11 min-w-11 cursor-pointer select-none items-center text-t4 text-accent">查看数字</summary>
        <div data-scroll className="mt-1 max-h-[240px] overflow-x-auto overflow-y-auto pr-2 [scrollbar-gutter:stable]">
          <table className="num w-full border-collapse text-t5">
            <thead>
              <tr>
                {['日期', '涨跌幅', '当天在名单'].map((h, k) => (
                  <th key={h} className={`sticky top-0 whitespace-nowrap bg-surface py-1 pl-2 font-normal text-sub first:pl-0 ${k === 0 ? 'text-left' : 'text-right'}`}>
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.d} className="border-t border-line">
                  <td className="whitespace-nowrap py-1.5 text-left text-sub">{md(r.d)}</td>
                  <td className="whitespace-nowrap py-1.5 pl-2 text-right text-ink">{r.v}</td>
                  <td className="py-1.5 pl-2 text-right text-ink">{(on.get(r.d) ?? []).map((s) => SECTION_NAME[s]).join('、') || '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </div>
  )
}

