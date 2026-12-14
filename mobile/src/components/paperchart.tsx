import { useState } from 'react'
import type { PaperSeries } from '../contract/types'
import { md } from '../util/time'
import { DrawdownBands, ddText, type Band } from './drawdown'
import { SeriesChart, tradingOrdinals, type ChartSeries, type ReadoutRow, type SeriesColor } from './linechart'
import { ExampleTag } from './stock'
import { haptic } from '../app/haptics'

// 纸面净值卡（设计第二轮批次 2.2；规格 5.2、修订 6、修订 7，预登记第 12、13 节）。
// 只画 paperSeriesOf 给的块（已经过 5.8 的校验）。档位只认 paper_a、paper_b、paper_c 三个键（D23），依次是一档、二档、三档，
// 颜色 s1、s2、s3 跟着键走；别的键不画、不进读数、不进查看数字（P3-17）。
// 满仓指数线：各档不是 null 的逐点相等时画一条；不相等时只画默认那一档（一、二、三档里第一个不是 null 的），名字带“（一档口径）”。
// 横轴按交易日序号排（D24），日历读不到或有日期不在日历里时退回等距。

export const TIERS = ['paper_a', 'paper_b', 'paper_c'] as const
export type TierKey = (typeof TIERS)[number]
export const TIER_NAME: Record<TierKey, string> = { paper_a: '一档', paper_b: '二档', paper_c: '三档' }
const COLOR: Record<TierKey, SeriesColor> = { paper_a: 's1', paper_b: 's2', paper_c: 's3' }
type View = 'all' | TierKey

/** 满仓指数的短名：第一个全角“（”之前的部分，去掉首尾空白；没有“（”用全名（修订 7）。没有名字时叫“满仓指数” */
export function shortName(full: string | null | undefined): string {
  const f = (full ?? '').trim()
  if (!f) return '满仓指数'
  const i = f.indexOf('（')
  const s = (i >= 0 ? f.slice(0, i) : f).trim()
  return s || f
}

/** 这份序列里认得的档（按一、二、三档的顺序） */
export function knownTiers(s: PaperSeries): TierKey[] {
  return TIERS.filter((k) => Object.prototype.hasOwnProperty.call(s.tiers, k))
}

/** 满仓指数：默认档（第一个不是 null 的）和各档是否逐点相等 */
export function fullIndexPlan(s: PaperSeries, present: TierKey[]): { def: TierKey | null; equal: boolean; withIndex: TierKey[] } {
  const withIndex = present.filter((k) => s.tiers[k].full_index !== null)
  const def = withIndex[0] ?? null
  if (def === null) return { def, equal: true, withIndex }
  const a = s.tiers[def].full_index as number[]
  const equal = withIndex.every((k) => (s.tiers[k].full_index as number[]).every((v, i) => v === a[i]))
  return { def, equal, withIndex }
}

const nav = (v: number) => v.toFixed(4)

/** 净值卡的标题右侧：没有抽点写区间和起点；抽点写“最多每 N 个交易日一个点” */
export function rangeText(s: PaperSeries): string {
  return s.sampled_every > 1 ? `最多每 ${s.sampled_every} 个交易日一个点` : `${md(s.start)} 至 ${md(s.end)} · 起点 ${s.base.toFixed(2)}`
}

/** 画不了图时页头下那一行（P3-17）：0 或 1 个点、一个认得的档都没有 */
export function unusable(s: PaperSeries): string | null {
  if (s.dates.length < 2) return '净值点不够两个，暂不画图'
  if (knownTiers(s).length === 0) return '这份序列里没有可画的档位，暂不画图'
  return null
}

export function PaperNav({ block, calendar, syncing = false }: { block: PaperSeries; calendar: readonly string[] | null; syncing?: boolean }) {
  const present = knownTiers(block)
  const [view, setView] = useState<View>('all')
  const v: View = view !== 'all' && !present.includes(view) ? 'all' : view
  // 横轴位置（D26 → D24 → 等距）：块里有合规的 td 用它（取块函数已经丢掉不合规的）；否则按快照的交易日历算；再不行由图表件退回下标等距
  const positions = block.td ?? tradingOrdinals(block.dates, calendar)
  const short = shortName(block.full_index_name)
  const fi = fullIndexPlan(block, present)
  const t = block.tiers

  const series: ChartSeries[] = []
  const extra: ChartSeries[] = []
  const rows: ReadoutRow[] = []
  let tableKeys: string[] = []
  const bands: Band[] = []
  const dd = (k: TierKey, name: string): ChartSeries => ({ key: `dd:${k}`, name, color: COLOR[k], style: 'solid', values: t[k].account_dd_pct, format: ddText })
  const fiSeries = (k: TierKey, name: string): ChartSeries => ({ key: `fi:${k}`, name, color: 's-neutral', style: 'thin', values: t[k].full_index as number[] })

  if (v === 'all') {
    for (const k of present) {
      series.push({ key: `acc:${k}`, name: TIER_NAME[k], color: COLOR[k], style: 'solid', values: t[k].account, endDot: true })
      series.push({ key: `ctl:${k}`, name: `${TIER_NAME[k]}对照`, color: COLOR[k], style: 'dash', values: t[k].control })
      extra.push(dd(k, `${TIER_NAME[k]}回撤`))
      rows.push({ key: k, name: TIER_NAME[k], cells: [`acc:${k}`, `ctl:${k}`, `dd:${k}`] })
      bands.push({ key: k, name: TIER_NAME[k], color: COLOR[k], account: t[k].account_dd_pct })
    }
    tableKeys = present.map((k) => `acc:${k}`)
    if (fi.def !== null) {
      if (fi.equal) {
        series.push(fiSeries(fi.def, short))
        rows.push({ key: 'fi', name: short, cells: [`fi:${fi.def}`] })
      } else {
        // 不相等：图上只画默认那一档的，读数逐档列各自的值
        for (const k of fi.withIndex) {
          const s = fiSeries(k, `${short}（${TIER_NAME[k]}口径）`)
          if (k === fi.def) series.push(s)
          else extra.push(s)
          rows.push({ key: `fi-${k}`, name: s.name, cells: [s.key] })
        }
      }
      tableKeys.push(`fi:${fi.def}`)
    }
  } else {
    const k = v
    series.push({ key: `acc:${k}`, name: '账户', color: COLOR[k], style: 'solid', values: t[k].account, endDot: true })
    series.push({ key: `ctl:${k}`, name: '对照', color: COLOR[k], style: 'dash', values: t[k].control })
    extra.push(dd(k, '回撤'))
    rows.push({ key: k, name: TIER_NAME[k], cells: [`acc:${k}`, `ctl:${k}`, `dd:${k}`] })
    tableKeys = [`acc:${k}`, `ctl:${k}`]
    if (t[k].full_index !== null) {
      series.push(fiSeries(k, short))
      rows.push({ key: 'fi', name: short, cells: [`fi:${k}`] })
      tableKeys.push(`fi:${k}`)
    }
    tableKeys.push(`dd:${k}`)
    bands.push({ key: k, name: TIER_NAME[k], color: COLOR[k], account: t[k].account_dd_pct, control: t[k].control_dd_pct })
  }

  const views: View[] = ['all', ...present]
  return (
    <div data-testid="paper-nav" data-view={v} className={`mx-gutter mb-3 rounded-card border border-line bg-surface p-4 shadow-e1${syncing ? ' opacity-50' : ''}`}>
      <div className="flex items-baseline justify-between gap-2">
        <span className="flex items-center text-t3 font-medium text-ink">
          净值
          <ExampleTag />
        </span>
        <span data-testid="paper-nav-range" className="num text-t5 text-sub">
          {rangeText(block)}
        </span>
      </div>
      <div data-testid="paper-nav-seg" className="mt-2.5 flex rounded-seg bg-muted p-0.5">
        {views.map((w) => (
          <button
            key={w}
            type="button"
            aria-pressed={w === v}
            data-view={w}
            onClick={() => {
              if (w !== v) haptic('light') // 规格 6.3：分段控件
              setView(w)
            }}
            className={`seg-cell min-h-11 min-w-11 flex-1 rounded-inner text-t4 transition-colors ${w === v ? 'bg-seg font-medium text-ink shadow-e1' : 'text-sub hover:text-ink'}`}
          >
            {w === 'all' ? '全部' : TIER_NAME[w]}
          </button>
        ))}
      </div>
      <div className="mt-2">
        <SeriesChart
          key={v}
          dates={block.dates}
          series={series}
          extra={extra}
          rows={rows}
          head={['账户', '对照', '回撤']}
          tableKeys={tableKeys}
          baseline={1}
          valueFormat={nav}
          positions={positions}
          xLabels={false}
          testId="paper-chart"
          below={({ active, onActive, onRelease }) => (
            <DrawdownBands dates={block.dates} bands={bands} height={v === 'all' ? 28 : 56} positions={positions} active={active} onActive={onActive} onRelease={onRelease} xLabels testId="paper-dd" />
          )}
        />
      </div>
      {v === 'all' && fi.def === null ? (
        // P3-26：三档的满仓指数都是 null（契约：这一档没有成交时是 null），不画线，也写一句为什么
        <p data-testid="paper-nav-index-note" className="mb-0 mt-2 text-t5 text-sub">
          三档都还没有成交，没有满仓指数线
        </p>
      ) : null}
    </div>
  )
}
