import { useRef, type PointerEvent as ReactPointerEvent } from 'react'
import { scaleLinear } from 'd3-scale'
import { line } from 'd3-shape'
import { PAD, STROKE, XLabels, checkTickLabels, nearestIndex, nearestOf, scrubHandlers, usablePositions, useChartWidth, xOf, xTickIndices, type Gesture, type SeriesColor } from './linechart'

// 回撤窄带（设计第二轮批次 2.2；规格 5.2，预登记第 12.1 节）。
// 在净值图下面，和净值图共用横轴位置（D24）和十字线：选中的下标由 SeriesChart 管，这里只读、只报。
// 几条窄带共用一个刻度：从 0 到可见序列里最深的回撤，向下取整到整数百分比（全是 0 时取 −1%）；左边只标"0%"和最深刻度。
// 面积从 0 往下：系列色、填充不透明度 14%（T8 白名单里的"图表的填充不透明度"），下沿描 1.5px 系列色线。
// 系统开了高对比度（forced-colors）时面积改用 45° 斜线纹理（index.css 里切换，纹理定义在这里，整页一份）。

export interface Band {
  key: string
  /** 窄带标题里的名字（一档、二档、三档） */
  name: string
  color: SeriesColor
  /** 账户回撤（%），和 dates 等长，都 ≤ 0 */
  account: number[]
  /** 对照回撤（%）；给了就画同色虚线（单档时） */
  control?: number[]
}

/** 填充不透明度：14% */
export const BAND_FILL_OPACITY = 0.14
export const HATCH_ID = 'qm-dd-hatch'
const FILL: Record<SeriesColor, string> = { s1: 'fill-s1', s2: 'fill-s2', s3: 'fill-s3', s4: 'fill-s4', 's-neutral': 'fill-s-neutral' }
const TICK = 'num fill-faint text-micro'
/**
 * 绘图区上下各留的空（P2-3）：刻度标签垂直居中画在 0 线和最深线上。浏览器里 micro 11px 的文字框高约 18.6（实测上沿比中线高 9.3），
 * 留 10 才能让整个文字框都在 svg 里，不被裁掉，也不伸进上面的标题行
 */
export const BAND_PAD = 10

/** 共用刻度的下沿：可见序列里最深的回撤向下取整到整数百分比；全是 0（或没有数）时取 −1 */
export function bandFloor(values: number[]): number {
  const min = values.length ? Math.min(...values) : 0
  if (!(min < 0)) return -1
  return Math.floor(min + 1e-9)
}

/** 百分比，两位小数，负号用 U+2212 */
export function ddText(v: number): string {
  const a = Math.abs(v).toFixed(2)
  return v < 0 && a !== '0.00' ? `−${a}%` : `${a}%`
}

/** 刻度标签："0%" 和最深刻度（"−12%"） */
export function bandLabels(lo: number): [string, string] {
  return ['0%', `−${Math.abs(lo)}%`]
}

export function DrawdownBands({
  dates,
  bands,
  height,
  positions,
  active,
  onActive,
  onRelease,
  width,
  xLabels = false,
  testId = 'dd',
}: {
  dates: string[]
  bands: Band[]
  /** 在最后一条窄带下面画 x 刻度（净值图自己不画时） */
  xLabels?: boolean
  /** 每条窄带绘图区的高 */
  height: number
  positions?: number[] | null
  active: number | null
  onActive: (i: number | null) => void
  onRelease?: () => void
  width?: number
  testId?: string
}) {
  const lo = bandFloor(bands.flatMap((b) => [...b.account, ...(b.control ?? [])]))
  return (
    <div data-testid={testId} data-floor={lo} className="mt-2">
      {/* 斜线纹理整页一份，所有窄带引用它（高对比度时用） */}
      <svg aria-hidden width="0" height="0" className="absolute" data-testid={`${testId}-defs`}>
        <defs>
          <pattern id={HATCH_ID} patternUnits="userSpaceOnUse" width="6" height="6" patternTransform="rotate(45)">
            <line x1="0" y1="0" x2="0" y2="6" stroke="currentColor" strokeWidth="2" />
          </pattern>
        </defs>
      </svg>
      {bands.map((b) => (
        <OneBand key={b.key} band={b} dates={dates} lo={lo} height={height} positions={positions} active={active} onActive={onActive} onRelease={onRelease} width={width} testId={`${testId}-${b.key}`} />
      ))}
      {xLabels ? <BandAxis dates={dates} positions={positions} width={width} testId={`${testId}-x`} /> : null}
    </div>
  )
}

function OneBand({
  band,
  dates,
  lo,
  height,
  positions,
  active,
  onActive,
  onRelease,
  width,
  testId,
}: {
  band: Band
  dates: string[]
  lo: number
  height: number
  positions?: number[] | null
  active: number | null
  onActive: (i: number | null) => void
  onRelease?: () => void
  width?: number
  testId: string
}) {
  const svgRef = useRef<SVGSVGElement>(null)
  const gesture = useRef<Gesture>(null)
  const [box, W] = useChartWidth(width)
  const n = dates.length
  const left = PAD.left
  const right = W - PAD.right
  const top = BAND_PAD
  const bottom = top + height
  const pos = usablePositions(positions, n)
  const x = xOf(n, left, right, pos)
  const xs = dates.map((_, i) => x(i))
  const y = scaleLinear().domain([lo, 0]).range([bottom, top])
  const ticks = [0, lo]
  const labels = bandLabels(lo)
  const tickPath = checkTickLabels(ticks, labels)
  const deepest = Math.min(0, ...band.account)
  const stroke = line<number>()
    .x((_, i) => xs[i])
    .y((v) => y(v))
  const area = n ? `M${xs[0]},${y(0)}${band.account.map((v, i) => `L${xs[i]},${y(v)}`).join('')}L${xs[n - 1]},${y(0)}Z` : ''
  // 和净值图同一套吸附：等距时按下标四舍五入，按交易日序号排时取横坐标最近的点
  const pick = (e: ReactPointerEvent<SVGRectElement>) => {
    const r = svgRef.current?.getBoundingClientRect()
    const px = e.clientX - (r?.left ?? 0)
    onActive(pos ? nearestOf(px, xs) : nearestIndex(px, n, left, right))
  }
  const { down, move, up, cancel } = scrubHandlers(gesture, pick, onActive, onRelease)
  const title = `${band.name} 回撤 · 最深 ${ddText(deepest)}`
  return (
    <div ref={box} className="mt-1 w-full" data-testid={testId}>
      <div data-testid={`${testId}-title`} className="num text-micro text-sub">
        {title}
      </div>
      <svg
        ref={svgRef}
        role="img"
        aria-label={title}
        data-testid={`${testId}-svg`}
        data-xs={xs.map((v) => v.toFixed(2)).join(',')}
        data-tick-check={tickPath === 'bad' ? 'bad' : 'ok'}
        data-tick-path={tickPath}
        width={W}
        height={bottom + BAND_PAD}
        className="block touch-pan-y select-none"
      >
        <g data-axis="y">
          {ticks.map((t, i) => (
            <text key={t} x={left - 6} y={y(t)} textAnchor="end" dominantBaseline="middle" className={TICK}>
              {labels[i]}
            </text>
          ))}
        </g>
        <line data-baseline x1={left} x2={right} y1={y(0)} y2={y(0)} className="stroke-axis" strokeWidth="1" />
        <path data-dd-area={band.key} d={area} className={FILL[band.color]} fillOpacity={BAND_FILL_OPACITY} stroke="none" />
        {band.control ? (
          <path data-dd-control={band.key} d={stroke(band.control) ?? ''} fill="none" className={STROKE[band.color]} strokeWidth="1.5" strokeDasharray="5 4" strokeLinejoin="round" />
        ) : null}
        <path data-dd-line={band.key} d={stroke(band.account) ?? ''} fill="none" className={STROKE[band.color]} strokeWidth="1.5" strokeLinejoin="round" />
        {active !== null && active >= 0 && active < n ? <line data-testid={`${testId}-crosshair`} x1={xs[active]} x2={xs[active]} y1={top} y2={bottom} className="stroke-faint" strokeWidth="1" /> : null}
        <rect
          data-testid={`${testId}-plot`}
          x={left}
          y={top}
          width={Math.max(0, right - left)}
          height={height}
          fill="transparent"
          className="touch-pan-y"
          onPointerDown={down}
          onPointerMove={move}
          onPointerUp={up}
          onPointerCancel={cancel}
          onLostPointerCapture={up}
        />
      </svg>
    </div>
  )
}

/** 最后一条窄带下面的 x 刻度，和净值图、窄带同一套横坐标 */
function BandAxis({ dates, positions, width, testId }: { dates: string[]; positions?: number[] | null; width?: number; testId: string }) {
  const [box, W] = useChartWidth(width)
  const n = dates.length
  const pos = usablePositions(positions, n)
  const x = xOf(n, PAD.left, W - PAD.right, pos)
  return (
    <div ref={box} className="w-full">
      <svg aria-hidden data-testid={testId} width={W} height={PAD.xAxis} className="block">
        <XLabels dates={dates} x={x} ticks={xTickIndices(n, pos)} y={PAD.xAxis - 4} />
      </svg>
    </div>
  )
}
