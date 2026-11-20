import { useCallback, useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent, type MutableRefObject, type PointerEvent as ReactPointerEvent, type ReactNode, type RefObject } from 'react'
import { scaleLinear, type ScaleLinear } from 'd3-scale'
import { line } from 'd3-shape'
import { md, weekday } from '../util/time'

// 图表基础件（设计第二轮批次 2.1；规格 5.2 的读数、十字线、表格视图，5.6 通用规定，5.7）。
// 只用 d3 的 scaleLinear 和 line 两个纯函数，SVG 由 React 直接画。颜色一律是令牌类名（stroke-s1、fill-faint……），
// 深浅两套跟着 CSS 变量走，JS 里不读颜色。没有入场动画，没有浮动提示框：读数就在图的上方（图例即读数）。
// 2.2 起纸面页接上了后端导出的序列（components/paperchart.tsx）。D24：横轴可以按交易日序号排（positions）。

export type SeriesColor = 's1' | 's2' | 's3' | 's4' | 's-neutral'
/** 实线（账户）、同色虚线（对照）、细线（基准） */
export type LineStyle = 'solid' | 'dash' | 'thin'

export interface ChartSeries {
  key: string
  /** 来自数据的名字，用文本节点插入（5.6 第 7 条） */
  name: string
  color: SeriesColor
  style: LineStyle
  /** 和 dates 等长；null 是空点，线在这里断开 */
  values: (number | null)[]
  /** 线尾圆点（只给账户线） */
  endDot?: boolean
  /** 这个系列在读数和查看数字里的写法；不给用整张图的 valueFormat（例如净值图里的回撤要带 %） */
  format?: (v: number) => string
  /** 从线到参考线（没有参考线时到 0）填一块面积，值是填充不透明度（个股涨跌幅 0.1，规格 5.3）。用 svg 的 fill-opacity 属性 */
  area?: number
}

export const STROKE: Record<SeriesColor, string> = { s1: 'stroke-s1', s2: 'stroke-s2', s3: 'stroke-s3', s4: 'stroke-s4', 's-neutral': 'stroke-s-neutral' }
const FILL: Record<SeriesColor, string> = { s1: 'fill-s1', s2: 'fill-s2', s3: 'fill-s3', s4: 'fill-s4', 's-neutral': 'fill-s-neutral' }
/** 线宽：账户 2、对照 1.5（虚线 5 4）、基准 1 */
export const LINE_WIDTH: Record<LineStyle, number> = { solid: 2, dash: 1.5, thin: 1 }
const DASH: Record<LineStyle, string | undefined> = { solid: undefined, dash: '5 4', thin: undefined }
/** 圆点半径 4（直径 8），外圈 2px surface */
export const DOT_R = 4
/** 手指横向移动超过这么多 px 才开始选日期（区分横向选日期和竖向滚动页面） */
export const SLOP = 6

/** 版式：左边距放 y 刻度（宽 38），下面一条放 x 刻度 */
export const PAD = { left: 38, right: 8, top: 8, xAxis: 18 }
/** 刻度文字：micro、faint（文字只用文字色，5.6 第 3 条） */
const TICK = 'num fill-faint text-micro'
const DEFAULT_WIDTH = 348

const defaultFormat = (v: number) => v.toFixed(4)
const isNum = (v: number | null | undefined): v is number => typeof v === 'number' && Number.isFinite(v)

// ---------------------------------------------------------------------------- 坐标

/**
 * x 轴刻度的下标：首、尾和两个三等分点，去重。
 * 给了横向位置（D24 的交易日序号）时，三等分点按位置算：取位置离三等分点最近的那个点。
 */
export function xTickIndices(n: number, positions?: number[] | null): number[] {
  if (n <= 0) return []
  const last = n - 1
  const pos = usablePositions(positions, n)
  if (!pos) return Array.from(new Set([0, Math.round(last / 3), Math.round((2 * last) / 3), last])).sort((a, b) => a - b)
  const span = pos[last] - pos[0]
  const near = (t: number) => {
    let best = 0
    for (let i = 1; i < n; i++) if (Math.abs(pos[i] - t) < Math.abs(pos[best] - t)) best = i
    return best
  }
  return Array.from(new Set([0, near(pos[0] + span / 3), near(pos[0] + (2 * span) / 3), last])).sort((a, b) => a - b)
}

/**
 * D24：横轴按交易日序号排。返回每个日期在交易日历里的序号（两点间距 = 中间隔了几个交易日，周末节假日不占位）。
 * 日历缺失、或者有日期不在日历里，返回 null：调用方退回按下标等距，不另外提示。
 */
export function tradingOrdinals(dates: readonly string[], days: readonly string[] | null | undefined): number[] | null {
  if (!days || days.length === 0) return null
  const at = new Map<string, number>()
  days.forEach((d, i) => at.set(d, i))
  const out: number[] = []
  for (const d of dates) {
    const i = at.get(d)
    if (i === undefined) return null
    out.push(i)
  }
  return out
}

/** 位置能用：和点数一样多、都是有限数、严格递增；否则按下标等距 */
export function usablePositions(positions: number[] | null | undefined, n: number): number[] | null {
  if (!positions || positions.length !== n || n < 2) return null
  for (let i = 0; i < n; i++) if (!Number.isFinite(positions[i]) || (i > 0 && !(positions[i] > positions[i - 1]))) return null
  return positions
}

/** 一张图的横坐标：第 i 个点在哪里（像素）。positions 不能用时按下标等距 */
export function xOf(n: number, left: number, right: number, positions?: number[] | null): (i: number) => number {
  const pos = usablePositions(positions, n)
  if (!pos) {
    const x = scaleLinear().domain([0, Math.max(1, n - 1)]).range([left, right])
    return (i) => x(i)
  }
  const x = scaleLinear().domain([pos[0], pos[n - 1]]).range([left, right])
  return (i) => x(pos[i])
}

/**
 * 一个 y 轴（D22）：刻度紧贴数据，取整，4 到 5 条，等步长；域就是首尾两个刻度。top 是绘图区上沿（对最大值），bottom 是下沿。
 * include：一定要落在域里的值（例如净值的 1.0、回撤的 0）。
 * decimals：这张图刻度标签的小数位数（默认 2，和默认的标签格式一致）。不会选需要更多小数位的步长，标签格式不因刻度而变。
 * d3 只用来做映射（scaleLinear），刻度不再由 d3 的 nice 决定。
 */
export function yScale(values: (number | null)[], top: number, bottom: number, include: number[] = [], decimals = 2): { y: ScaleLinear; ticks: number[] } {
  const all = [...values.filter(isNum), ...include]
  let lo = all.length ? Math.min(...all) : 0
  let hi = all.length ? Math.max(...all) : 1
  if (lo === hi) {
    const pad = Math.abs(lo) * 0.01 || 0.01
    lo -= pad
    hi += pad
  }
  const t = niceTicks(lo, hi, decimals)
  return { y: scaleLinear().domain([t[0], t[t.length - 1]]).range([bottom, top]), ticks: t }
}

/**
 * 取整刻度（D22、D22a）：刻度紧贴数据，首尾就是按所选步长对数据 floor、ceil 的结果，4–5 条。优先级：
 *   1. 标准尾数 1、2、2.5、5 乘 10 的幂，从细到粗取第一个紧贴时不超过 5 条的步长；够 4 条就用它；
 *   2. 不够 4 条（相邻两档跳得太大，例如两位小数下 0.02 是 6 条、0.05 只有 3 条）：再从细到粗试尾数 4
 *      （0.04、0.4、4、40……），取第一个紧贴时不超过 5 条的；够 4 条就用它；
 *   3. 还不行：用第 1 步的标准步长，上下交替补一格（数据都不小于 0 时不补到 0 以下），直到 4 条，这时允许多出一档。
 * decimals：标签的小数位数；需要更多小数位的步长跳过（两位小数时 0.025 不用；整数标签时 2.5 不用）。不传就不限制。
 * 刻度值按"整数 × 尾数 ÷ 10 的幂"算，免得出现 0.30000000000000004 这种尾巴。
 * mantissas 只给测试用，替换第 1 步的标准尾数（例如 [10, 50]，好让补格一定走到）；应用里不传。
 */
export function niceTicks(lo: number, hi: number, decimals?: number, mantissas: number[] = [10, 20, 25, 50]): number[] {
  const span = hi - lo
  let e0 = Math.floor(Math.log10(span / 5)) - 1
  // 步长至少是 10^(−decimals)：更细的写不出来，不用试
  if (decimals !== undefined) e0 = Math.max(e0, -decimals)
  /** 从细到粗，在给定的尾数里找第一个紧贴时不超过 5 条的步长 */
  const first = (mants: number[]) => {
    for (let guard = 0, e = e0; guard < 60; guard++, e++) {
      for (const m of mants) {
        // 步长 = m × 10^(e − 1)；写出来要的小数位 = max(0, 1 − e)，m 末尾有 0 时少一位
        const places = e - 1 >= 0 ? 0 : 1 - e - (m % 10 === 0 ? 1 : 0)
        if (decimals !== undefined && places > decimals) continue
        const ee = e
        const val = (k: number) => (ee - 1 >= 0 ? k * m * Math.pow(10, ee - 1) : (k * m) / Math.pow(10, 1 - ee))
        const step = val(1)
        const a = Math.floor(lo / step + 1e-9)
        const b = Math.ceil(hi / step - 1e-9)
        if (b - a + 1 <= 5) return { a, b, val }
      }
    }
    return null
  }
  const ticks = (a: number, b: number, val: (k: number) => number) => Array.from({ length: b - a + 1 }, (_, i) => val(a + i))
  const std = first(mantissas)
  if (std && std.b - std.a + 1 >= 4) return ticks(std.a, std.b, std.val)
  // D22a：标准尾数紧贴凑不出 4 条，先试尾数 4
  const four = first([40])
  if (four && four.b - four.a + 1 >= 4) return ticks(four.a, four.b, four.val)
  if (std) {
    let { a, b } = std
    let up = true
    while (b - a + 1 < 4) {
      if (up || (lo >= 0 && std.val(a - 1) < 0)) b++
      else a--
      up = !up
    }
    return ticks(a, b, std.val)
  }
  return [lo, lo + span / 3, lo + (2 * span) / 3, hi]
}

/** 手指的横坐标吸附到最近的日期下标（不需要对准哪条线）；越界取两端 */
export function nearestIndex(px: number, n: number, left: number, right: number): number {
  if (n <= 1 || right <= left) return 0
  const i = Math.round(((px - left) / (right - left)) * (n - 1))
  return Math.max(0, Math.min(n - 1, i))
}

/** 按各点的横坐标吸附到最近的一个（D24 不等距时用）；一样近取右边那个，和等距时的四舍五入一致 */
export function nearestOf(px: number, xs: number[]): number {
  let best = 0
  for (let i = 1; i < xs.length; i++) if (Math.abs(xs[i] - px) <= Math.abs(xs[best] - px)) best = i
  return best
}

/** 格式对、日子也真有（2026-02-30 这种不算；P3-17：不经 Date 滚成别的日子） */
function realDate(date: string): boolean {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(date)
  if (!m) return false
  const d = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3]))
  return d.getUTCFullYear() === +m[1] && d.getUTCMonth() === +m[2] - 1 && d.getUTCDate() === +m[3]
}

/** 读数里的日期：MM-DD，日子真有才配星期（P3-17、P3-34；纸面图和个股卡共用） */
export function dayText(date: string): string {
  const w = realDate(date) ? weekday(date) : ''
  return w ? `${md(date)} ${w}` : md(date)
}

/** 读屏的一句话摘要：各系列最新值，再说一句逐日数字在哪 */
export function chartSummary(series: ChartSeries[], format: (v: number) => string = defaultFormat): string {
  const parts = series.map((s) => {
    const v = [...s.values].reverse().find(isNum)
    return `${s.name}最新 ${v === undefined ? '—' : format(v)}`
  })
  return `${parts.join('，')}。逐日数字见下方查看数字`
}

// ---------------------------------------------------------------------------- 图例的小线段

/** 系列名前的一小段线：和图里那条线同色、同线宽、同虚实（不是色块） */
export function LineSwatch({ s }: { s: ChartSeries }) {
  return (
    <svg aria-hidden data-swatch={s.key} width="16" height="8" className="mr-1.5 inline-block shrink-0 align-middle">
      <line x1="0" y1="4" x2="16" y2="4" className={STROKE[s.color]} strokeWidth={LINE_WIDTH[s.style]} strokeDasharray={DASH[s.style]} />
    </svg>
  )
}

// ---------------------------------------------------------------------------- 刻度标签

/**
 * 刻度怎么写（P3-8）。stepDecimals 是刻度值在**数据单位**下最多几位小数，也就是步长下限 10^(−stepDecimals)；
 * 它不是标签的小数位。例：数据是 0.031、标签乘 100 写成整数百分比时，刻度要落在 0.01 的整数倍上，stepDecimals 是 2。
 * 不给 tickFormat 时，stepDecimals 可选（默认 2），默认标签是 toFixed(stepDecimals)；
 * 给了 tickFormat 就必须同时给 stepDecimals（类型上不给就编译不过），由调用方保证两者一致。
 */
export type TickOptions = { tickFormat?: undefined; stepDecimals?: number } | { tickFormat: (v: number) => string; stepDecimals: number }

/**
 * 把标签拆成"前缀、数字、后缀"（"−4%""+0.25""¥1,500""1.00 元"）。千分位逗号先去掉（P3-11）。
 * 前缀、后缀里都不能有数字（一个标签里有两个数，比如日期 11-24，就拆不开）；
 * 前缀里带正负号的（"- 1" 这种符号和数字之间有空格）也算拆不开。拆不开返回 null。
 */
function labelParts(label: string): { pre: string; num: number; suf: string } | null {
  const s = label.replace(/(\d),(?=\d{3}(?!\d))/g, '$1')
  const m = /^(\D*?)([+\-−]?)(\d+(?:\.\d+)?)(\D*)$/.exec(s)
  if (!m || /[+\-−]/.test(m[1])) return null
  const v = parseFloat(m[3])
  return { pre: m[1], num: m[2] === '-' || m[2] === '−' ? -v : v, suf: m[4] }
}

/**
 * 同一张图的刻度标签检查（P3-8）：标签互不相同；读得出数字的，读出来的数要和刻度值成正比、等间距
 * （反推回刻度值一致；0.975 写成"0.97"或"0.98"这种四舍五入弄错的会被发现）。
 * 读不出数字的标签、各标签前后缀不一致的（"万"混排、日期），只查是否重复（P3-11）。
 * 返回走的是哪条路（P3-14）：'full' 读出了数字并且反推一致；'dup-only' 只查了重复、没有重复；'bad' 有重复或反推对不上。
 */
export type TickPath = 'full' | 'dup-only' | 'bad'
export function checkTickLabels(ticks: number[], labels: string[]): TickPath {
  if (new Set(labels).size !== labels.length) return 'bad'
  const parts = labels.map(labelParts)
  if (ticks.length < 2 || parts.some((x) => x === null)) return 'dup-only'
  // 各标签的前缀、后缀不一致（例如 5000 和 1.0万 混排）：数字的单位不一样，没法反推，只查重复（P3-11）
  const ps = parts as { pre: string; num: number; suf: string }[]
  if (ps.some((x) => x.pre !== ps[0].pre || x.suf !== ps[0].suf)) return 'dup-only'
  const v = ps.map((x) => x.num)
  const last = ticks.length - 1
  const k = (v[last] - v[0]) / (ticks[last] - ticks[0])
  if (!Number.isFinite(k) || k === 0) return 'bad'
  return v.every((n, i) => Math.abs(n - (v[0] + k * (ticks[i] - ticks[0]))) <= 1e-9 * Math.max(1, Math.abs(n))) ? 'full' : 'bad'
}

/** x 刻度：MM-DD，首个左对齐、末个右对齐 */
export function XLabels({ dates, x, ticks, y }: { dates: string[]; x: (i: number) => number; ticks: number[]; y: number }) {
  return (
    <g data-axis="x">
      {ticks.map((i, k) => (
        <text key={i} x={x(i)} y={y} textAnchor={k === 0 ? 'start' : k === ticks.length - 1 ? 'end' : 'middle'} className={TICK}>
          {md(dates[i])}
        </text>
      ))}
    </g>
  )
}

// ---------------------------------------------------------------------------- 宽度和手势（净值图和回撤窄带共用）

/** 量容器的宽；给了 width 就用它 */
export function useChartWidth(width?: number): [RefObject<HTMLDivElement | null>, number] {
  const box = useRef<HTMLDivElement>(null)
  const [measured, setMeasured] = useState(DEFAULT_WIDTH)
  useLayoutEffect(() => {
    if (width !== undefined || !box.current) return
    const el = box.current
    const read = () => setMeasured(el.clientWidth || DEFAULT_WIDTH)
    read()
    if (typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(read)
    ro.observe(el)
    return () => ro.disconnect()
  }, [width])
  return [box, width ?? measured]
}

/** 这一次按下的状态：起点；pending 是手指刚按下、还没判出方向；select 在选日期；scroll 是竖向滚动，不选 */
export type Gesture = { x: number; y: number; mode: 'pending' | 'select' | 'scroll' } | null

/**
 * 选日期的手势。手指、触控笔：按下时先不选（Judge P3-2）。横向移动超过 SLOP 并且横向大于竖向才开始选；先竖向动了就是滚动页面，
 * 这一次不再选。手指不动、直接抬起算点一下，选中那一天。鼠标照旧按下就选。pick 拿事件里的 clientX 去选日期。
 */
export function scrubHandlers(gesture: MutableRefObject<Gesture>, pick: (e: ReactPointerEvent<SVGRectElement>) => void, onActive: (i: number | null) => void, onRelease?: () => void) {
  const capture = (e: ReactPointerEvent<SVGRectElement>) => {
    try {
      e.currentTarget.setPointerCapture?.(e.pointerId)
    } catch {
      // 合成事件或不支持时没有指针捕获，照常工作
    }
  }
  const down = (e: ReactPointerEvent<SVGRectElement>) => {
    const touchLike = e.pointerType === 'touch' || e.pointerType === 'pen'
    gesture.current = { x: e.clientX, y: e.clientY, mode: touchLike ? 'pending' : 'select' }
    if (!touchLike) {
      capture(e)
      pick(e)
    }
  }
  const move = (e: ReactPointerEvent<SVGRectElement>) => {
    const g = gesture.current
    if (!g) return
    if (g.mode === 'pending') {
      const dx = Math.abs(e.clientX - g.x)
      const dy = Math.abs(e.clientY - g.y)
      if (dx > SLOP && dx > dy) {
        g.mode = 'select'
        capture(e)
      } else if (dy > SLOP) g.mode = 'scroll'
    }
    if (g.mode === 'select') pick(e)
  }
  const up = (e: ReactPointerEvent<SVGRectElement>) => {
    const g = gesture.current
    if (!g) return
    gesture.current = null
    if (g.mode === 'pending') pick(e)
    if (g.mode === 'pending' || g.mode === 'select') onRelease?.()
  }
  // 浏览器把这一下判成滚动、或者别的原因中断：立即回到最新，不进 3 秒停留
  const cancel = () => {
    gesture.current = null
    onActive(null)
  }
  return { down, move, up, cancel }
}

// ---------------------------------------------------------------------------- 一张图

export function LineChart({
  dates,
  series,
  active,
  onActive,
  onRelease,
  height = 172,
  width,
  baseline,
  stepDecimals = 2,
  tickFormat,
  label,
  valueFormat = defaultFormat,
  positions,
  xLabels = true,
  overlay,
  testId = 'chart',
}: TickOptions & {
  dates: string[]
  series: ChartSeries[]
  /** D24：各点的横向位置（交易日序号，见 tradingOrdinals）；不给、null 或不能用时按下标等距 */
  positions?: number[] | null
  /** 画不画 x 刻度。下面还有回撤窄带时不画，刻度挪到最后一条窄带下面（规格 5.2 的版式） */
  xLabels?: boolean
  /** 画在线上面、十字线下面的东西（个股图的入选日标记）；拿到这张图的横纵坐标换算 */
  overlay?: (o: { x: (i: number) => number; y: (v: number) => number }) => ReactNode
  /** 十字线所在的下标；null 是没有触摸（不画十字线） */
  active: number | null
  onActive: (i: number | null) => void
  /** 手指离开 */
  onRelease?: () => void
  /** 绘图区的高（不含 x 刻度那一条） */
  height?: number
  /** 不给就量容器的宽 */
  width?: number
  /** 参考线（净值的 1.0、涨跌幅的 0）：axis 色；也一定落在 y 轴的域里 */
  baseline?: number
  /** 读屏的一句话摘要；不给就由各系列最新值拼出 */
  label?: string
  valueFormat?: (v: number) => string
  testId?: string
}) {
  const svgRef = useRef<SVGSVGElement>(null)
  const gesture = useRef<Gesture>(null)
  const [box, W] = useChartWidth(width)
  const n = dates.length
  const left = PAD.left
  const right = W - PAD.right
  const top = PAD.top
  const bottom = PAD.top + height
  const pos = usablePositions(positions, n)
  const x = xOf(n, left, right, pos)
  const { y, ticks } = yScale(
    series.flatMap((s) => s.values),
    top,
    bottom,
    baseline === undefined ? [] : [baseline],
    stepDecimals,
  )
  const fmt = tickFormat ?? ((v: number) => v.toFixed(stepDecimals))
  const labels = ticks.map(fmt)
  const tickPath = checkTickLabels(ticks, labels)
  const tickOk = tickPath !== 'bad'
  useEffect(() => {
    // 开发构建里报出来：标签重复或和刻度值对不上，多半是 tickFormat 和 stepDecimals 不一致（P3-8）
    if (!tickOk && import.meta.env.DEV) console.error(`[LineChart ${testId}] 刻度标签重复或和刻度值对不上：${labels.join(' / ')}。检查 tickFormat 和 stepDecimals（数据单位下的小数位）是否一致`)
  })
  const path = line<number | null>()
    .defined((v) => isNum(v))
    .x((_, i) => x(i))
    .y((v) => y(v as number))
  // 画图顺序：网格 → 参考线 → 虚线、细线 → 实线 → 线尾圆点 → 十字线（规格 5.2）
  const ordered = [...series.filter((s) => s.style !== 'solid'), ...series.filter((s) => s.style === 'solid')]
  const xs = dates.map((_, i) => x(i))

  const pick = (e: ReactPointerEvent<SVGRectElement>) => {
    const r = svgRef.current?.getBoundingClientRect()
    const px = e.clientX - (r?.left ?? 0)
    onActive(pos ? nearestOf(px, xs) : nearestIndex(px, n, left, right))
  }
  const { down, move, up, cancel } = scrubHandlers(gesture, pick, onActive, onRelease)
  const key = (e: KeyboardEvent<SVGSVGElement>) => {
    const base = active ?? n - 1
    if (e.key === 'ArrowLeft') onActive(Math.max(0, base - 1))
    else if (e.key === 'ArrowRight') onActive(Math.min(n - 1, base + 1))
    else if (e.key === 'Escape') onActive(null)
    else return
    e.preventDefault()
  }

  const lastIndex = (s: ChartSeries) => {
    for (let i = s.values.length - 1; i >= 0; i--) if (isNum(s.values[i])) return i
    return -1
  }
  const xt = xTickIndices(n, pos)

  return (
    <div ref={box} className="w-full">
      <svg
        ref={svgRef}
        role="img"
        aria-label={label ?? chartSummary(series, valueFormat)}
        tabIndex={0}
        onKeyDown={key}
        data-testid={`${testId}-svg`}
        data-xs={xs.map((v) => v.toFixed(2)).join(',')}
        data-tick-check={tickOk ? 'ok' : 'bad'}
        data-tick-path={tickPath}
        width={W}
        height={bottom + (xLabels ? PAD.xAxis : 4)}
        className="block touch-pan-y select-none outline-none focus-visible:outline-accent"
      >
        <g data-axis="y">
          {ticks.map((t, i) => (
            <text key={t} x={left - 6} y={y(t)} textAnchor="end" dominantBaseline="middle" className={TICK}>
              {labels[i]}
            </text>
          ))}
        </g>
        {ticks
          .filter((t) => baseline === undefined || Math.abs(t - baseline) > 1e-9)
          .map((t) => (
            <line key={t} data-grid x1={left} x2={right} y1={y(t)} y2={y(t)} className="stroke-line" strokeWidth="1" />
          ))}
        {baseline !== undefined ? <line data-baseline x1={left} x2={right} y1={y(baseline)} y2={y(baseline)} className="stroke-axis" strokeWidth="1" /> : null}
        {series
          .filter((s) => s.area !== undefined)
          .map((s) => {
            // 面积：从线到参考线（没有参考线时到 0）；有空点时按连续的段分别封口
            const y0 = y(baseline ?? 0)
            const segs: number[][] = []
            s.values.forEach((v, i) => {
              if (!isNum(v)) return
              const last = segs[segs.length - 1]
              if (last && last[last.length - 1] === i - 1) last.push(i)
              else segs.push([i])
            })
            const d = segs.map((g) => `M${x(g[0])},${y0}${g.map((i) => `L${x(i)},${y(s.values[i] as number)}`).join('')}L${x(g[g.length - 1])},${y0}Z`).join('')
            return <path key={`area-${s.key}`} data-area={s.key} d={d} className={FILL[s.color]} fillOpacity={s.area} stroke="none" />
          })}
        {ordered.map((s) => (
          <path
            key={s.key}
            data-series={s.key}
            d={path(s.values) ?? ''}
            fill="none"
            className={STROKE[s.color]}
            strokeWidth={LINE_WIDTH[s.style]}
            strokeDasharray={DASH[s.style]}
            strokeLinejoin="round"
            strokeLinecap="round"
          />
        ))}
        {series
          .filter((s) => s.endDot && lastIndex(s) >= 0)
          .map((s) => {
            const i = lastIndex(s)
            return <circle key={s.key} data-dot="end" data-series={s.key} cx={x(i)} cy={y(s.values[i] as number)} r={DOT_R} className={`${FILL[s.color]} stroke-surface`} strokeWidth="2" />
          })}
        {overlay ? overlay({ x, y: (v: number) => y(v) }) : null}
        {active !== null && active >= 0 && active < n ? (
          <>
            <line data-testid={`${testId}-crosshair`} x1={x(active)} x2={x(active)} y1={top} y2={bottom} className="stroke-faint" strokeWidth="1" />
            {series
              .filter((s) => s.endDot && isNum(s.values[active]))
              .map((s) => (
                <circle key={s.key} data-dot="active" data-series={s.key} cx={x(active)} cy={y(s.values[active] as number)} r={DOT_R} className={`${FILL[s.color]} stroke-surface`} strokeWidth="2" />
              ))}
          </>
        ) : null}
        {xLabels ? <XLabels dates={dates} x={x} ticks={xt} y={bottom + PAD.xAxis - 4} /> : null}
        {/* 触摸区域是整个绘图区；竖向滑动仍然滚动页面 */}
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

// ---------------------------------------------------------------------------- 读数（图例即读数）

export interface ReadoutRow {
  key: string
  name: string
  /** 这一行各列是哪个系列的数（例如账户、对照） */
  cells: string[]
}

/**
 * 常驻读数行：日期 + "· 最新"（或选中的那天），每个系列前是一小段线，名字和数值都是 ink，表头 faint。
 * 数字不用系列色。index 为 null 时是最后一天。
 */
export function Readout({
  dates,
  series,
  index,
  head,
  rows,
  format = defaultFormat,
  testId = 'readout',
}: {
  dates: string[]
  series: ChartSeries[]
  index: number | null
  head?: string[]
  rows?: ReadoutRow[]
  format?: (v: number) => string
  testId?: string
}) {
  const i = index ?? dates.length - 1
  const byKey = new Map(series.map((s) => [s.key, s]))
  const list: ReadoutRow[] = rows ?? series.map((s) => ({ key: s.key, name: s.name, cells: [s.key] }))
  const cols = Math.max(1, ...list.map((r) => r.cells.length), head?.length ?? 0)
  const grid = { gridTemplateColumns: `minmax(0, 1fr) repeat(${cols}, auto)` }
  const value = (k: string): ReactNode => {
    const s = byKey.get(k)
    const v = s?.values[i]
    return isNum(v) ? (s?.format ?? format)(v) : '—'
  }
  return (
    <div data-testid={testId} className="num text-t5">
      <div data-testid={`${testId}-date`} className="text-sub">
        {dates.length ? dayText(dates[i]) : '—'}
        {index === null ? ' · 最新' : ''}
      </div>
      {/* 整个读数只用一个 grid：表头和每一行的外层是 display: contents，单元格直接排进这一个 grid，
          所以同一列在每一行都一样宽，表头和数值上下对齐（Judge P2-1）。不用 subgrid：目标 WebView 是 chrome87 */}
      <div data-readout-grid className="mt-1 grid items-center gap-x-4 gap-y-0.5" style={grid}>
        {head ? (
          <div data-testid={`${testId}-head`} className="contents text-faint">
            <span />
            {Array.from({ length: cols }, (_, k) => (
              <span key={k} className="text-right">
                {head[k] ?? ''}
              </span>
            ))}
          </div>
        ) : null}
        {list.map((r) => {
          const first = byKey.get(r.cells[0])
          return (
            <div key={r.key} data-testid={`${testId}-row-${r.key}`} className="contents text-ink">
              <span className="flex min-w-0 items-center">
                {first ? <LineSwatch s={first} /> : null}
                {/* 名字不截断（P3-24）：窄屏上换行，最多两行；数值列宽度不变 */}
                <span data-readout-name className="line-clamp-2 min-w-0 break-words">{r.name}</span>
              </span>
              {Array.from({ length: cols }, (_, k) => {
                const ck = r.cells[k]
                const s = ck ? byKey.get(ck) : undefined
                return (
                  <span key={k} className="flex items-center justify-end">
                    {s && k > 0 ? <LineSwatch s={s} /> : null}
                    {ck ? (
                      <span data-testid={`${testId}-${ck}`} className="text-ink">
                        {value(ck)}
                      </span>
                    ) : null}
                  </span>
                )
              })}
            </div>
          )
        })}
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------- 查看数字

/** 表格视图：默认收起；最新的在上；表头固定；表体最高 240、内部滚动。图上的每个数都能在这里读到 */
export function ChartTable({ dates, series, format = defaultFormat, testId = 'numbers' }: { dates: string[]; series: ChartSeries[]; format?: (v: number) => string; testId?: string }) {
  const order = dates.map((_, i) => i).reverse()
  return (
    <details data-testid={testId} className="mt-2">
      <summary className="inline-flex min-h-11 min-w-11 cursor-pointer select-none items-center text-t4 text-accent">查看数字</summary>
      <div data-scroll className="mt-1 max-h-[240px] overflow-x-auto overflow-y-auto pr-2 [scrollbar-gutter:stable]">
        <table className="num w-full border-collapse text-t5">
          <thead>
            <tr>
              {['日期', ...series.map((s) => s.name)].map((h, k) => (
                <th key={`${k}-${h}`} className={`sticky top-0 whitespace-nowrap bg-surface py-1 pl-2 font-normal text-sub first:pl-0 ${k === 0 ? 'text-left' : 'text-right'}`}>
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {order.map((i) => (
              <tr key={dates[i]} className="border-t border-line">
                <td className="whitespace-nowrap py-1.5 text-left text-sub">{md(dates[i])}</td>
                {series.map((s) => {
                  const v = s.values[i]
                  return (
                    <td key={s.key} className="whitespace-nowrap py-1.5 pl-2 text-right text-ink">
                      {isNum(v) ? (s.format ?? format)(v) : '—'}
                    </td>
                  )
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  )
}

// ---------------------------------------------------------------------------- 组合：读数 + 图 + 查看数字

/** 手指离开后，读数停在那一天这么久，再回到最新 */
export const HOLD_MS = 3000

/**
 * 十字线选中的下标（净值图和个股图共用）：null 是最新。手指离开后停 HOLD_MS 再回到最新；点 wrap 之外的地方立即回到最新
 */
export function useActiveIndex() {
  const [active, setActive] = useState<number | null>(null)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const wrap = useRef<HTMLDivElement>(null)
  const clear = () => {
    if (timer.current !== null) clearTimeout(timer.current)
    timer.current = null
  }
  useEffect(() => clear, [])
  const onActive = useCallback((i: number | null) => {
    clear()
    setActive(i)
  }, [])
  const onRelease = useCallback(() => {
    clear()
    timer.current = setTimeout(() => {
      timer.current = null
      setActive(null)
    }, HOLD_MS)
  }, [])
  // 点图外：回到最新
  useEffect(() => {
    if (active === null) return
    const outside = (e: Event) => {
      if (wrap.current && e.target instanceof Node && !wrap.current.contains(e.target)) onActive(null)
    }
    document.addEventListener('pointerdown', outside)
    return () => document.removeEventListener('pointerdown', outside)
  }, [active, onActive])
  return { active, onActive, onRelease, wrap }
}

export function SeriesChart({
  dates,
  series,
  baseline,
  height,
  width,
  valueFormat = defaultFormat,
  stepDecimals,
  tickFormat,
  label,
  head,
  rows,
  tableKeys,
  extra = [],
  positions,
  below,
  xLabels,
  testId = 'chart',
}: TickOptions & {
  dates: string[]
  series: ChartSeries[]
  /** 只进读数和查看数字、不画在图上的系列（例如净值图读数里的回撤） */
  extra?: ChartSeries[]
  /** D24：各点的横向位置（交易日序号）；不给按下标等距 */
  positions?: number[] | null
  /** 净值图自己画不画 x 刻度（下面有窄带时由窄带画） */
  xLabels?: boolean
  /** 画在图下面、和图共用十字线的东西（回撤窄带）；拿到的是当前选中的下标和改它的两个回调 */
  below?: (o: { active: number | null; onActive: (i: number | null) => void; onRelease: () => void }) => ReactNode
  baseline?: number
  height?: number
  width?: number
  valueFormat?: (v: number) => string
  label?: string
  head?: string[]
  rows?: ReadoutRow[]
  /** "查看数字"里列哪些系列（按给的顺序）；不给就全列。例如纸面"全部"只列三档账户和基准（规格 5.2） */
  tableKeys?: string[]
  testId?: string
}) {
  const all = [...series, ...extra]
  // 原样往下传：给了 tickFormat 就连同 stepDecimals 一起传（类型上已经保证给了）
  const tick: TickOptions = tickFormat ? { tickFormat, stepDecimals: stepDecimals as number } : { stepDecimals }
  const { active, onActive, onRelease, wrap } = useActiveIndex()

  return (
    <div ref={wrap} data-testid={testId}>
      <Readout dates={dates} series={[...series, ...extra]} index={active} head={head} rows={rows} format={valueFormat} testId={`${testId}-readout`} />
      {dates.length >= 2 ? (
        <div className="mt-2">
          <LineChart dates={dates} series={series} active={active} onActive={onActive} onRelease={onRelease} height={height} width={width} baseline={baseline} {...tick} label={label} valueFormat={valueFormat} positions={positions} xLabels={xLabels} testId={testId} />
          {below ? below({ active, onActive, onRelease }) : null}
        </div>
      ) : null}
      <ChartTable dates={dates} series={tableKeys ? tableKeys.map((k) => all.find((s) => s.key === k)).filter((s): s is ChartSeries => s !== undefined) : series} format={valueFormat} testId={`${testId}-numbers`} />
    </div>
  )
}
