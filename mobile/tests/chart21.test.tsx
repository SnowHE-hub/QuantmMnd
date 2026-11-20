import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { ChartTable, LineChart, PAD, Readout, SeriesChart, checkTickLabels, nearestIndex, niceTicks, xTickIndices, yScale, type ChartSeries } from '../src/components/linechart'
import { APP_TIMEOUT } from './timeouts'

// 设计第二轮 · 批次 2.1：图表基础件（规格 5.2 的读数、十字线、表格视图，5.6 通用规定，5.7）。
// 预登记见 docs/design_r2_batch2_1_prereg.md 第 5 节。数据全部是这里合成的，不是任何真实账户。

const root = join(__dirname, '..')

// jsdom 没有 PointerEvent：用 MouseEvent 补一个，好让 clientX 传得进去
beforeAll(() => {
  if (!('PointerEvent' in window)) {
    class PE extends MouseEvent {
      pointerType: string
      pointerId: number
      constructor(type: string, init?: MouseEventInit & { pointerType?: string; pointerId?: number }) {
        super(type, init)
        this.pointerType = init?.pointerType ?? ''
        this.pointerId = init?.pointerId ?? 1
      }
    }
    Object.defineProperty(window, 'PointerEvent', { value: PE, configurable: true })
  }
})
afterEach(() => vi.useRealTimers())

/** 合成的交易日：从 2026-08-26 起，跳过周末 */
function days(n: number): string[] {
  const out: string[] = []
  const d = new Date(Date.UTC(2026, 7, 26))
  while (out.length < n) {
    const w = d.getUTCDay()
    if (w !== 0 && w !== 6) out.push(d.toISOString().slice(0, 10))
    d.setUTCDate(d.getUTCDate() + 1)
  }
  return out
}
/** 合成的归一化净值：起点 1，按固定步长起伏（确定的，不用随机数） */
function walk(n: number, drift: number, wave: number, phase: number): number[] {
  return Array.from({ length: n }, (_, i) => Math.round((1 + drift * i + wave * Math.sin(i / 5 + phase)) * 10000) / 10000)
}
const N = 12
const DATES = days(N)
const SERIES: ChartSeries[] = [
  { key: 'a1', name: '一档', color: 's1', style: 'solid', values: walk(N, 0.002, 0.004, 0), endDot: true },
  { key: 'c1', name: '一档对照', color: 's1', style: 'dash', values: walk(N, -0.0005, 0.003, 1) },
  { key: 'a2', name: '二档', color: 's2', style: 'solid', values: walk(N, 0.0015, 0.005, 2), endDot: true },
  { key: 'bm', name: '基准', color: 's-neutral', style: 'thin', values: walk(N, -0.001, 0.002, 3) },
]
const fmt = (v: number) => v.toFixed(4)
const last = (s: ChartSeries) => s.values[s.values.length - 1] as number

function chart(props: Partial<Omit<Parameters<typeof SeriesChart>[0], 'tickFormat' | 'stepDecimals'>> = {}) {
  return render(<SeriesChart dates={DATES} series={SERIES} baseline={1} valueFormat={fmt} width={348} testId="demo" {...props} />)
}
const svg = () => screen.getByTestId('demo-svg') as unknown as SVGSVGElement
const plot = () => screen.getByTestId('demo-plot')
const readoutDate = () => screen.getByTestId('demo-readout-date').textContent
const readoutValue = (key: string) => screen.getByTestId(`demo-readout-${key}`).textContent

describe('A1：坐标', () => {
  it('x 刻度：首、尾和两个三等分点，去重', () => {
    expect(xTickIndices(60)).toEqual([0, 20, 39, 59])
    expect(xTickIndices(12)).toEqual([0, 4, 7, 11])
    expect(xTickIndices(3)).toEqual([0, 1, 2])
    expect(xTickIndices(2)).toEqual([0, 1])
    expect(xTickIndices(1)).toEqual([0])
  })
  it('y 刻度：4 到 5 条，等步长，取整，覆盖全部数据；可以强制包含 1.0', () => {
    for (const vals of [[0.9871, 1.0431], [1.012, 1.019], [0.95, 1.31], [-2.66, 0]]) {
      const { y, ticks } = yScale(vals, 8, 180)
      expect(ticks.length).toBeGreaterThanOrEqual(4)
      expect(ticks.length).toBeLessThanOrEqual(5)
      const steps = ticks.slice(1).map((t, i) => +(t - ticks[i]).toFixed(10))
      expect(new Set(steps).size).toBe(1)
      const [d0, d1] = y.domain()
      expect(d0).toBeLessThanOrEqual(Math.min(...vals))
      expect(d1).toBeGreaterThanOrEqual(Math.max(...vals))
      // 刻度落在域的两端（nice 过）
      expect(ticks[0]).toBeCloseTo(d0, 10)
      expect(ticks[ticks.length - 1]).toBeCloseTo(d1, 10)
      // 往下是数值变小：上沿对最大值
      expect(y(d1)).toBe(8)
      expect(y(d0)).toBe(180)
    }
    const { y } = yScale([1.012, 1.03], 8, 180, [1])
    expect(y.domain()[0]).toBeLessThanOrEqual(1)
  })
  it('手指吸附到最近的下标，越界时取两端', () => {
    // 绘图区左 38、右 340，12 个点
    expect(nearestIndex(38, 12, 38, 340)).toBe(0)
    expect(nearestIndex(340, 12, 38, 340)).toBe(11)
    expect(nearestIndex(38 + (302 / 11) * 4.4, 12, 38, 340)).toBe(4)
    expect(nearestIndex(38 + (302 / 11) * 4.6, 12, 38, 340)).toBe(5)
    expect(nearestIndex(-50, 12, 38, 340)).toBe(0)
    expect(nearestIndex(999, 12, 38, 340)).toBe(11)
  })
})

describe('A2–A5：一张图', () => {
  it('A2：恰好一组 y 刻度，在左边；x 刻度 4 个，首个左对齐、末个右对齐', () => {
    chart()
    const axes = svg().querySelectorAll('[data-axis="y"]')
    expect(axes).toHaveLength(1)
    const labels = Array.from(axes[0].querySelectorAll('text'))
    expect(labels.length).toBeGreaterThanOrEqual(4)
    for (const t of labels) {
      expect(t.getAttribute('text-anchor')).toBe('end')
      expect(+t.getAttribute('x')!).toBeLessThan(38)
    }
    // 不管有没有标 data-axis：svg 里的每个文字要么是 x 刻度，要么在左边距（宽 38）里，右边不许有第二组刻度（Judge P2-2，变异 B6）
    for (const t of Array.from(svg().querySelectorAll('text'))) {
      const inX = t.closest('[data-axis="x"]') !== null
      expect([t.textContent, inX || +t.getAttribute('x')! < PAD.left]).toEqual([t.textContent, true])
    }
    const x = Array.from(svg().querySelectorAll('[data-axis="x"] text'))
    expect(x.map((t) => t.textContent)).toEqual(['08-26', '09-01', '09-04', '09-10'])
    expect(x.map((t) => t.getAttribute('text-anchor'))).toEqual(['start', 'middle', 'middle', 'end'])
    // 网格是 line 色 1px 实线，参考线 1.0 是 axis 色
    for (const g of Array.from(svg().querySelectorAll('[data-grid]'))) {
      expect(g.getAttribute('class')).toContain('stroke-line')
      expect(g.getAttribute('stroke-width')).toBe('1')
      expect(g.getAttribute('stroke-dasharray')).toBeNull()
    }
    const base = svg().querySelector('[data-baseline]')!
    expect(base.getAttribute('class')).toContain('stroke-axis')
  })

  it('A3：线宽和颜色：实线 2、虚线 1.5 加 5 4、细线 1；虚线和同一档的实线同色；画图顺序是细线和虚线在实线下面', () => {
    chart()
    const paths = Array.from(svg().querySelectorAll('path[data-series]'))
    expect(paths.map((p) => p.getAttribute('data-series'))).toEqual(['c1', 'bm', 'a1', 'a2'])
    const by = (k: string) => paths.find((p) => p.getAttribute('data-series') === k)!
    expect([by('a1').getAttribute('stroke-width'), by('a1').getAttribute('stroke-dasharray')]).toEqual(['2', null])
    expect([by('c1').getAttribute('stroke-width'), by('c1').getAttribute('stroke-dasharray')]).toEqual(['1.5', '5 4'])
    expect([by('bm').getAttribute('stroke-width'), by('bm').getAttribute('stroke-dasharray')]).toEqual(['1', null])
    expect(by('a1').getAttribute('class')).toContain('stroke-s1')
    expect(by('c1').getAttribute('class')).toContain('stroke-s1')
    expect(by('a2').getAttribute('class')).toContain('stroke-s2')
    expect(by('bm').getAttribute('class')).toContain('stroke-s-neutral')
    for (const p of paths) expect(p.getAttribute('fill')).toBe('none')
  })

  it('A4：线尾圆点只给标了的系列；半径不小于 4（直径 8），外圈 2px surface', () => {
    chart()
    const dots = Array.from(svg().querySelectorAll('circle[data-dot="end"]'))
    expect(dots.map((d) => d.getAttribute('data-series'))).toEqual(['a1', 'a2'])
    for (const d of dots) {
      expect(+d.getAttribute('r')!).toBeGreaterThanOrEqual(4)
      expect(d.getAttribute('class')).toContain('stroke-surface')
      expect(d.getAttribute('stroke-width')).toBe('2')
    }
    expect(dots[0].getAttribute('class')).toContain('fill-s1')
  })

  it('A5（G11）：图里的文字和读数行的文字，颜色类只来自 ink、sub、faint；系列色只画线和点', () => {
    const { container } = chart()
    const TEXT_COLOR = /\b(?:text|fill)-(ink|sub|faint)\b/
    for (const t of Array.from(container.querySelectorAll('svg text'))) {
      const c = t.getAttribute('class') ?? ''
      expect([t.textContent, TEXT_COLOR.test(c), /\b(?:text|fill)-s(\d|-neutral)\b/.test(c)]).toEqual([t.textContent, true, false])
    }
    const readout = screen.getByTestId('demo-readout')
    for (const el of Array.from(readout.querySelectorAll('*'))) {
      if (el.closest('svg')) continue
      expect([el.tagName, /\btext-s(\d|-neutral)\b/.test(el.getAttribute('class') ?? '')]).toEqual([el.tagName, false])
    }
    // 读数里的数值是 ink
    expect(screen.getByTestId('demo-readout-a1').className).toContain('text-ink')
    expect(container.innerHTML).not.toMatch(/\b(text|fill)-s[1-4]\b[^"]*"[^>]*>[^<]*\d/)
  })
})

describe('A6、A7、A8：读数和十字线', () => {
  it('A6：没有触摸时读数是最后一天，写"· 最新"；数值等于各系列最后一个数；系列前的线段和图里那条同色同样式', () => {
    chart()
    expect(readoutDate()).toBe('09-10 周四 · 最新')
    for (const s of SERIES) expect(readoutValue(s.key)).toBe(fmt(last(s)))
    for (const s of SERIES) {
      const sw = screen.getByTestId('demo-readout').querySelector(`[data-swatch="${s.key}"] line`)!
      const path = svg().querySelector(`path[data-series="${s.key}"]`)!
      expect([s.key, sw.getAttribute('class'), sw.getAttribute('stroke-width'), sw.getAttribute('stroke-dasharray')]).toEqual([
        s.key,
        path.getAttribute('class'),
        path.getAttribute('stroke-width'),
        path.getAttribute('stroke-dasharray'),
      ])
    }
    expect(svg().querySelector('[data-testid="demo-crosshair"]')).toBeNull()
  })

  it('A7：按下、滑动时十字线吸附到最近的日期，读数跟着变；松手后停在那一天，3 秒后回到最新', () => {
    vi.useFakeTimers()
    chart()
    const xs = svg().getAttribute('data-xs')!.split(',').map((v) => +v)
    expect(xs).toHaveLength(N)
    fireEvent.pointerDown(plot(), { clientX: xs[3] + 2 })
    expect(readoutDate()).toBe(`${DATES[3].slice(5)} 周一`)
    for (const s of SERIES) expect(readoutValue(s.key)).toBe(fmt(s.values[3] as number))
    const ch = screen.getByTestId('demo-crosshair')
    expect(+ch.getAttribute('x1')!).toBeCloseTo(xs[3], 1)
    expect(ch.getAttribute('class')).toContain('stroke-faint')
    expect(ch.getAttribute('stroke-width')).toBe('1')
    // 带环的圆点：标了线尾圆点的系列各一个
    const rings = Array.from(svg().querySelectorAll('circle[data-dot="active"]'))
    expect(rings.map((r) => r.getAttribute('data-series'))).toEqual(['a1', 'a2'])
    for (const r of rings) expect(+r.getAttribute('r')!).toBeGreaterThanOrEqual(4)
    fireEvent.pointerMove(plot(), { clientX: xs[8] - 3 })
    expect(readoutDate()).toBe(`${DATES[8].slice(5)} 周一`)
    fireEvent.pointerUp(plot(), { clientX: xs[8] - 3 })
    act(() => vi.advanceTimersByTime(2900))
    expect(readoutDate()).toBe(`${DATES[8].slice(5)} 周一`)
    act(() => vi.advanceTimersByTime(200))
    expect(readoutDate()).toBe('09-10 周四 · 最新')
    expect(svg().querySelector('[data-testid="demo-crosshair"]')).toBeNull()
  })

  it('A8：svg 可以聚焦；左右方向键一格一格移动，到头停住；Esc 回到最新', () => {
    chart()
    expect(svg().getAttribute('tabindex')).toBe('0')
    fireEvent.keyDown(svg(), { key: 'ArrowLeft' })
    expect(readoutDate()).toBe(`${DATES[N - 2].slice(5)} 周三`)
    for (let i = 0; i < 20; i++) fireEvent.keyDown(svg(), { key: 'ArrowLeft' })
    expect(readoutDate()).toBe(`${DATES[0].slice(5)} 周三`)
    fireEvent.keyDown(svg(), { key: 'ArrowRight' })
    expect(readoutDate()).toBe(`${DATES[1].slice(5)} 周四`)
    fireEvent.keyDown(svg(), { key: 'Escape' })
    expect(readoutDate()).toBe('09-10 周四 · 最新')
    for (let i = 0; i < 3; i++) fireEvent.keyDown(svg(), { key: 'ArrowRight' })
    expect(readoutDate()).toBe('09-10 周四')
  })

  it('读数可以把一组系列并成一行（账户 + 对照），表头是 faint', () => {
    render(
      <Readout
        dates={DATES}
        series={SERIES}
        index={null}
        head={['账户', '对照']}
        rows={[
          { key: 'r1', name: '一档', cells: ['a1', 'c1'] },
          { key: 'r2', name: '基准', cells: ['bm'] },
        ]}
        format={fmt}
        testId="ro"
      />,
    )
    const ro = screen.getByTestId('ro')
    expect(within(ro).getByTestId('ro-head').className).toContain('text-faint')
    expect(within(ro).getAllByTestId(/^ro-row-/).map((r) => r.textContent)).toEqual([`一档${fmt(last(SERIES[0]))}${fmt(last(SERIES[1]))}`, `基准${fmt(last(SERIES[3]))}`])
    // 对照那一格前面是虚线段
    expect(ro.querySelector('[data-swatch="c1"] line')!.getAttribute('stroke-dasharray')).toBe('5 4')
  })
})

describe('A9：查看数字', () => {
  it('默认收起；行数 = 数据点数；最新的在第一行；表头固定；表体最高 240、内部滚动；每一格等于数据', () => {
    chart()
    const t = screen.getByTestId('demo-numbers') as HTMLDetailsElement
    expect(t.tagName).toBe('DETAILS')
    expect(t.open).toBe(false)
    const summary = t.querySelector('summary')!
    expect(summary.textContent).toBe('查看数字')
    expect(summary.className).toMatch(/min-h-11/)
    expect(summary.className).toMatch(/min-w-11/)
    const box = t.querySelector('[data-scroll]')!
    expect(box.className).toContain('max-h-[240px]')
    expect(box.className).toContain('overflow-y-auto')
    for (const th of Array.from(t.querySelectorAll('thead th'))) expect(th.className).toContain('sticky')
    expect(Array.from(t.querySelectorAll('thead th')).map((h) => h.textContent)).toEqual(['日期', ...SERIES.map((s) => s.name)])
    const rows = Array.from(t.querySelectorAll('tbody tr'))
    expect(rows).toHaveLength(N)
    expect(rows[0].querySelector('td')!.textContent).toBe(DATES[N - 1].slice(5))
    expect(rows[N - 1].querySelector('td')!.textContent).toBe(DATES[0].slice(5))
    rows.forEach((r, i) => {
      const k = N - 1 - i
      expect(Array.from(r.querySelectorAll('td')).slice(1).map((c) => c.textContent)).toEqual(SERIES.map((s) => fmt(s.values[k] as number)))
    })
  })
  it('只列指定的系列（按给的顺序）；日期和数字不折行', () => {
    chart({ tableKeys: ['a2', 'bm', 'nope'] })
    const t = screen.getByTestId('demo-numbers')
    expect(Array.from(t.querySelectorAll('thead th')).map((h) => h.textContent)).toEqual(['日期', '二档', '基准'])
    expect(Array.from(t.querySelectorAll('tbody tr')[0].querySelectorAll('td')).map((c) => c.textContent)).toEqual([DATES[N - 1].slice(5), fmt(last(SERIES[2])), fmt(last(SERIES[3]))])
    for (const c of Array.from(t.querySelectorAll('th, td'))) expect(c.className).toContain('whitespace-nowrap')
    expect(t.querySelector('[data-scroll]')!.className).toContain('overflow-x-auto')
  })
  it('空值写"—"', () => {
    render(<ChartTable dates={['2026-11-24', '2026-11-25']} series={[{ key: 'x', name: '甲', color: 's1', style: 'solid', values: [null, 1.01] }]} format={fmt} testId="t" />)
    expect(Array.from(screen.getByTestId('t').querySelectorAll('tbody td')).map((c) => c.textContent)).toEqual(['11-25', '1.0100', '11-24', '—'])
  })
})

describe('A10、A11：无障碍、交互约束和边界', () => {
  it('A10：role=img，aria-label 是一句摘要；绘图区 touch-pan-y；没有浮动提示框；没有动画类', () => {
    const { container } = chart()
    expect(svg().getAttribute('role')).toBe('img')
    const label = svg().getAttribute('aria-label')!
    expect(label).toContain(`一档最新 ${fmt(last(SERIES[0]))}`)
    expect(label).toContain('逐日数字见下方查看数字')
    cleanupAndRender()
    expect(screen.getByTestId('demo-svg').getAttribute('aria-label')).toBe('自定义摘要')
    expect(screen.getByTestId('demo-plot').getAttribute('class')).toContain('touch-pan-y')
    expect(container.querySelector('[role="tooltip"]')).toBeNull()
    expect(document.body.innerHTML).not.toMatch(/\banimate-|\btransition\b|\btransition-/)
  })
  function cleanupAndRender() {
    document.body.innerHTML = ''
    chart({ label: '自定义摘要' })
  }

  it('A11：空值断线（路径分成两段）；只有 1 个点时不画图，只有读数和表', () => {
    render(<LineChart dates={DATES.slice(0, 5)} series={[{ key: 'g', name: '甲', color: 's1', style: 'solid', values: [1, 1.01, null, 1.02, 1.03] }]} active={null} onActive={() => undefined} width={348} testId="gap" />)
    const d = screen.getByTestId('gap-svg').querySelector('path[data-series="g"]')!.getAttribute('d')!
    expect(d.match(/M/g)).toHaveLength(2)
    document.body.innerHTML = ''
    render(<SeriesChart dates={['2026-11-25']} series={[{ key: 'g', name: '甲', color: 's1', style: 'solid', values: [1.0123], endDot: true }]} valueFormat={fmt} width={348} testId="one" />)
    expect(screen.queryByTestId('one-svg')).toBeNull()
    expect(screen.getByTestId('one-readout-date').textContent).toBe('11-25 周三 · 最新')
    expect(screen.getByTestId('one-readout-g').textContent).toBe('1.0123')
  })
})

describe('A12（G13）：依赖', () => {
  const pkg = JSON.parse(readFileSync(join(root, 'package.json'), 'utf8')) as { dependencies: Record<string, string>; devDependencies: Record<string, string> }
  const lock = JSON.parse(readFileSync(join(root, 'package-lock.json'), 'utf8')) as { packages: Record<string, { version?: string; integrity?: string; license?: string }> }
  it('两个版本写死，不带 ^ ~；没有整个 d3 或别的图表库', () => {
    expect(pkg.dependencies['d3-scale']).toBe('4.0.3')
    expect(pkg.dependencies['d3-shape']).toBe('3.2.1')
    const all = { ...pkg.dependencies, ...pkg.devDependencies }
    for (const v of Object.values(all)) expect(v).not.toMatch(/^[\^~]/)
    // 批次 3 起加了 @capacitor/haptics 8.0.2（主控已批，G13 在 haptics3.test.tsx 里核对），不再列在这里
    for (const bad of ['d3', 'recharts', 'echarts', 'chart.js', 'uplot', 'd3-selection', 'd3-transition', 'd3-axis']) expect([bad, bad in all]).toEqual([bad, false])
  })
  it('lock 里两个包和规格 5.7 列的传递依赖都有版本和 integrity，许可都是 ISC', () => {
    expect(lock.packages['node_modules/d3-scale'].version).toBe('4.0.3')
    expect(lock.packages['node_modules/d3-shape'].version).toBe('3.2.1')
    for (const n of ['d3-scale', 'd3-shape', 'd3-array', 'd3-path', 'd3-interpolate', 'd3-format', 'd3-time', 'd3-time-format', 'd3-color', 'internmap']) {
      const p = lock.packages[`node_modules/${n}`]
      expect([n, Boolean(p?.version), /^sha512-/.test(p?.integrity ?? ''), p?.license]).toEqual([n, true, true, 'ISC'])
    }
  })
  it('应用代码只从这两个包里拿 scaleLinear 和 line；不引用 d3 的其他包', () => {
    const walk = (dir: string, out: string[] = []): string[] => {
      for (const n of readdirSync(dir)) {
        const p = join(dir, n)
        if (statSync(p).isDirectory()) walk(p, out)
        else if (/\.tsx?$/.test(n) && !/\.d\.ts$/.test(n)) out.push(p)
      }
      return out
    }
    const imports = walk(join(root, 'src')).flatMap((f) => Array.from(readFileSync(f, 'utf8').matchAll(/import\s+\{([^}]*)\}\s+from\s+'(d3[^']*)'/g)).map((m) => `${m[2]}:${m[1].split(',').map((x) => x.trim()).filter((x) => x && !x.startsWith('type ')).join(',')}`))
    // 2.2 起回撤窄带（components/drawdown.tsx）也从这两个包拿同样两个函数：按"包:函数"去重后比
    expect([...new Set(imports)].sort()).toEqual(["d3-scale:scaleLinear", "d3-shape:line"])
    expect(imports.length).toBeGreaterThan(0)
  })
})

describe('A13、A14：深浅两套；演示页不进正式包', () => {
  it('A13：图用到的颜色令牌在浅色块和深色块里都有定义', () => {
    const css = readFileSync(join(root, 'src', 'styles', 'index.css'), 'utf8')
    const src = readFileSync(join(root, 'src', 'components', 'linechart.tsx'), 'utf8')
    const used = new Set(Array.from(src.matchAll(/\b(?:stroke|fill|text|bg)-(s[1-4]|s-neutral|line|axis|faint|surface|ink|sub)\b/g)).map((m) => m[1]))
    for (const t of ['s1', 's2', 's3', 's4', 's-neutral', 'line', 'axis', 'faint', 'surface', 'ink']) expect([t, used.has(t)]).toEqual([t, true])
    const dark = css.slice(css.indexOf('prefers-color-scheme: dark'))
    const light = css.slice(0, css.indexOf('prefers-color-scheme: dark'))
    for (const t of used) expect([t, light.includes(`--${t}:`), dark.includes(`--${t}:`)]).toEqual([t, true, true])
  })
  it('A14：src 下除了 demo/ 自己，没有文件引用 demo/', () => {
    const hits: string[] = []
    const walk = (dir: string) => {
      for (const n of readdirSync(dir)) {
        const p = join(dir, n)
        if (statSync(p).isDirectory()) {
          if (n !== 'demo') walk(p)
        } else if (/demo\//.test(readFileSync(p, 'utf8').replace(/\/\/.*$/gm, ''))) hits.push(p)
      }
    }
    walk(join(root, 'src'))
    expect(hits).toEqual([])
  })
})

describe('Judge P2-1：读数的列对齐（整个读数共用一套列宽）', () => {
  it('表头和每一行都直接放进同一个 grid（行外层是 display: contents），每行的格数相同；基准那一行的数在"账户"列', () => {
    render(
      <Readout
        dates={DATES}
        series={SERIES}
        index={null}
        head={['账户', '对照']}
        rows={[
          { key: 'r1', name: '一档', cells: ['a1', 'c1'] },
          { key: 'r2', name: '二档', cells: ['a2'] },
          { key: 'r3', name: '基准', cells: ['bm'] },
        ]}
        format={fmt}
        testId="ro"
      />,
    )
    const ro = screen.getByTestId('ro')
    const grids = ro.querySelectorAll('[data-readout-grid]')
    expect(grids).toHaveLength(1)
    const grid = grids[0] as HTMLElement
    expect(grid.className).toMatch(/(^|\s)grid(\s|$)/)
    expect(grid.style.gridTemplateColumns).toBe('minmax(0, 1fr) repeat(2, auto)')
    const wrappers = [within(ro).getByTestId('ro-head'), ...within(ro).getAllByTestId(/^ro-row-/)]
    expect(Array.from(grid.children)).toEqual(wrappers)
    for (const w of wrappers) {
      expect(w.className).toMatch(/(^|\s)contents(\s|$)/)
      // 名字一格 + 两列数
      expect([w.getAttribute('data-testid'), w.children.length]).toEqual([w.getAttribute('data-testid'), 3])
      // 不再各行自己一个 grid
      expect(w.className).not.toMatch(/(^|\s)grid(\s|$)/)
      expect(w.getAttribute('style')).toBeNull()
    }
    // 每个数值格最近的 grid 祖先就是这一个
    for (const k of ['a1', 'c1', 'a2', 'bm']) expect(within(ro).getByTestId(`ro-${k}`).closest('[data-readout-grid]')).toBe(grid)
    // 基准的数落在第 2 格（账户列），第 3 格是空的
    const bm = within(ro).getByTestId('ro-row-r3')
    expect(bm.children[1].textContent).toBe(fmt(last(SERIES[3])))
    expect(bm.children[2].textContent).toBe('')
  })
  it('不给表头时也一样：一个 grid，各行格数相同', () => {
    chart()
    const ro = screen.getByTestId('demo-readout')
    const grid = ro.querySelector('[data-readout-grid]') as HTMLElement
    const rows = within(ro).getAllByTestId(/^demo-readout-row-/)
    expect(Array.from(grid.children)).toEqual(rows)
    for (const r of rows) expect([r.className.includes('contents'), r.children.length]).toEqual([true, 2])
  })
})

describe('Judge P3-1：表格纵向滚动时滚动条不盖住最右边的表头', () => {
  it('滚动容器留出滚动条的位置（scrollbar-gutter: stable）并有右内边距', () => {
    chart()
    const box = screen.getByTestId('demo-numbers').querySelector('[data-scroll]')!
    expect(box.className).toContain('[scrollbar-gutter:stable]')
    expect(box.className).toMatch(/(^|\s)pr-2(\s|$)/)
  })
})

describe('Judge P3-2：竖向滑动不会选中某天；pointercancel 立即回到最新', () => {
  const xsOf = () => svg().getAttribute('data-xs')!.split(',').map((v) => +v)
  it('手指按下不选中；竖向移动不选中；横向移动超过 6px 才选中', () => {
    chart()
    const xs = xsOf()
    fireEvent.pointerDown(plot(), { clientX: xs[3], clientY: 50, pointerType: 'touch' })
    expect(readoutDate()).toBe('09-10 周四 · 最新')
    expect(svg().querySelector('[data-testid="demo-crosshair"]')).toBeNull()
    fireEvent.pointerMove(plot(), { clientX: xs[3] + 2, clientY: 70, pointerType: 'touch' })
    expect(readoutDate()).toBe('09-10 周四 · 最新')
    // 已经判成竖向滚动：之后再横着动也不选
    fireEvent.pointerMove(plot(), { clientX: xs[3] + 30, clientY: 72, pointerType: 'touch' })
    expect(readoutDate()).toBe('09-10 周四 · 最新')
    fireEvent.pointerCancel(plot(), { pointerType: 'touch' })
    // 新的一次：横向移动 10px
    fireEvent.pointerDown(plot(), { clientX: xs[5], clientY: 50, pointerType: 'touch' })
    expect(readoutDate()).toBe('09-10 周四 · 最新')
    fireEvent.pointerMove(plot(), { clientX: xs[5] + 10, clientY: 52, pointerType: 'touch' })
    expect(readoutDate()).toBe(`${DATES[5].slice(5)} 周三`)
    fireEvent.pointerMove(plot(), { clientX: xs[8], clientY: 60, pointerType: 'touch' })
    expect(readoutDate()).toBe(`${DATES[8].slice(5)} 周一`)
  })
  it('斜着滑（横 8px、竖 20px）：横移超过了阈值，但竖向更大，判成滚动，不选；之后再横着动也不选', () => {
    chart()
    const xs = xsOf()
    fireEvent.pointerDown(plot(), { clientX: xs[5], clientY: 50, pointerType: 'touch' })
    fireEvent.pointerMove(plot(), { clientX: xs[5] + 8, clientY: 70, pointerType: 'touch' })
    expect(readoutDate()).toBe('09-10 周四 · 最新')
    expect(svg().querySelector('[data-testid="demo-crosshair"]')).toBeNull()
    fireEvent.pointerMove(plot(), { clientX: xs[5] + 40, clientY: 71, pointerType: 'touch' })
    expect(readoutDate()).toBe('09-10 周四 · 最新')
  })
  it('横移 4px（在 6px 阈值以内）不选；再横移到超过阈值才选', () => {
    chart()
    const xs = xsOf()
    fireEvent.pointerDown(plot(), { clientX: xs[5], clientY: 50, pointerType: 'touch' })
    fireEvent.pointerMove(plot(), { clientX: xs[5] + 4, clientY: 50, pointerType: 'touch' })
    expect(readoutDate()).toBe('09-10 周四 · 最新')
    fireEvent.pointerMove(plot(), { clientX: xs[5] + 6, clientY: 51, pointerType: 'touch' })
    expect(readoutDate()).toBe('09-10 周四 · 最新')
    fireEvent.pointerMove(plot(), { clientX: xs[5] + 7, clientY: 51, pointerType: 'touch' })
    expect(readoutDate()).toBe(`${DATES[5].slice(5)} 周三`)
  })
  it('选中之后浏览器发 pointercancel：立即回到最新，不等 3 秒', () => {
    vi.useFakeTimers()
    chart()
    const xs = xsOf()
    fireEvent.pointerDown(plot(), { clientX: xs[2], clientY: 50, pointerType: 'touch' })
    fireEvent.pointerMove(plot(), { clientX: xs[2] + 12, clientY: 50, pointerType: 'touch' })
    expect(readoutDate()).toBe(`${DATES[2].slice(5)} 周五`)
    fireEvent.pointerCancel(plot(), { pointerType: 'touch' })
    expect(readoutDate()).toBe('09-10 周四 · 最新')
    expect(svg().querySelector('[data-testid="demo-crosshair"]')).toBeNull()
  })
  it('手指点一下（不移动）照样选中那一天，松手后停 3 秒', () => {
    vi.useFakeTimers()
    chart()
    const xs = xsOf()
    fireEvent.pointerDown(plot(), { clientX: xs[4], clientY: 50, pointerType: 'touch' })
    fireEvent.pointerUp(plot(), { clientX: xs[4] + 1, clientY: 51, pointerType: 'touch' })
    expect(readoutDate()).toBe(`${DATES[4].slice(5)} 周二`)
    act(() => vi.advanceTimersByTime(3100))
    expect(readoutDate()).toBe('09-10 周四 · 最新')
  })
  it('鼠标照旧按下就选中', () => {
    chart()
    const xs = xsOf()
    fireEvent.pointerDown(plot(), { clientX: xs[6], clientY: 50, pointerType: 'mouse' })
    expect(readoutDate()).toBe(`${DATES[6].slice(5)} 周四`)
  })
})

describe('Judge P3-3：y 刻度在极端区间也是 4–5 条', () => {
  /** 一组值的刻度是否合格：4–5 条、等步长、取整（步长是 1、2、2.5、5 乘 10 的幂）、覆盖数据、刻度落在域的两端 */
  function problems(vals: number[], include: number[] = []): string | null {
    const { y, ticks } = yScale(vals, 8, 180, include)
    const [d0, d1] = y.domain()
    const all = [...vals, ...include]
    const lo = Math.min(...all)
    const hi = Math.max(...all)
    if (ticks.length < 4 || ticks.length > 5) return `条数 ${ticks.length}`
    const step = ticks[1] - ticks[0]
    if (!(step > 0)) return '步长不是正数'
    // 容差：步长的百万分之一，加上数值本身的浮点误差（1000 附近、步长 1e-9 这种区间，浮点就只有这么准）
    const tol = (v: number) => step * 1e-6 + Math.abs(v) * 1e-14
    for (let i = 2; i < ticks.length; i++) if (Math.abs(ticks[i] - ticks[i - 1] - step) > tol(ticks[i])) return '步长不等'
    const p = Math.pow(10, Math.floor(Math.log10(step) + 1e-9))
    const m = step / p
    // D22a 起尾数 4（0.04、0.4、4……）也是合规步长
    if (![1, 2, 2.5, 4, 5, 10].some((k) => Math.abs(m - k) < 1e-3)) return `步长不取整 ${step}`
    if (d0 > lo + tol(lo) || d1 < hi - tol(hi)) return '没覆盖数据'
    if (Math.abs(ticks[0] - d0) > tol(d0) || Math.abs(ticks[ticks.length - 1] - d1) > tol(d1)) return '刻度不在两端'
    if (y(d1) !== 8 || y(d0) !== 180) return '范围不对'
    return null
  }
  it('很窄、跨零、全相等、全是 0、很宽、很小的负区间', () => {
    const cases: [number[], number[]?][] = [
      [[1.00001, 1.00002]],
      [[1.00001, 1.00002], [1]],
      [[-0.3, 0.7]],
      [[-0.0004, 0.0009]],
      [[1, 1, 1]],
      [[1, 1, 1], [1]],
      [[0, 0]],
      [[0, 0], [0]],
      [[-5, -5]],
      [[0, 1e6]],
      [[-1e6, 3e5]],
      [[-0.0001, 0]],
      [[-2.66, 0], [0]],
      [[0.9871, 1.0431], [1]],
      [[99.99, 100.01]],
    ]
    for (const [vals, inc] of cases) expect([vals, inc, problems(vals, inc)]).toEqual([vals, inc, null])
  })
  it('按起点和宽度扫过几千组区间，每组都合格', () => {
    const bad: string[] = []
    const starts = [-1000, -3.7, -1, -0.013, 0, 0.0004, 0.98, 1, 7, 123.4, 9999]
    const mults = [1, 1.1, 1.3, 1.5, 1.7, 2, 2.2, 2.5, 3, 3.3, 3.7, 4, 4.5, 5, 6, 7, 8, 9]
    for (const lo of starts)
      for (let e = -6; e <= 6; e++)
        for (const k of mults)
          for (const inc of [[], [0], [1]]) {
            const vals = [lo, lo + k * Math.pow(10, e)]
            const p = problems(vals, inc)
            if (p) bad.push(`${vals.join('~')} 含 ${inc.join(',') || '无'}：${p}`)
          }
    expect(bad.slice(0, 10)).toEqual([])
  })
})

describe('Judge P3-4：演示页的类名不进正式 CSS', () => {
  it('Tailwind 的 content 排除 src/demo/', () => {
    const cfg = readFileSync(join(root, 'tailwind.config.js'), 'utf8')
    const content = /^\s*content:\s*\[([^\]]*)\]/m.exec(cfg)![1]
    const globs = Array.from(content.matchAll(/'([^']+)'/g)).map((m) => m[1])
    expect(globs).toEqual(['./index.html', './src/**/*.{ts,tsx}', '!./src/demo/**'])
  })
  it('演示页只用应用里已经有的类名（tailwind 不扫 src/demo/，自己独有的类名在开发服务器上也不会生成样式）', () => {
    const demo = readFileSync(join(root, 'src', 'demo', 'ChartDemo.tsx'), 'utf8')
    const used = new Set(Array.from(demo.matchAll(/className="([^"]+)"/g)).flatMap((m) => m[1].split(/\s+/)))
    let app = readFileSync(join(root, 'index.html'), 'utf8')
    const walk = (dir: string) => {
      for (const n of readdirSync(dir)) {
        const f = join(dir, n)
        if (statSync(f).isDirectory()) {
          if (n !== 'demo') walk(f)
        } else if (/\.tsx?$/.test(n)) app += readFileSync(f, 'utf8')
      }
    }
    walk(join(root, 'src'))
    const esc = (c: string) => c.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
    const missing = Array.from(used).filter((c) => !new RegExp(`(?<![\\w-])${esc(c)}(?![\\w-])`).test(app))
    expect(missing).toEqual([])
  })
})

describe('Judge P3-6：niceTicks 的补格（直接调用）', () => {
  it('第一档合适的步长只出 2 条时补到 4 条：非负数据只往上补，不补出负刻度', () => {
    // 尾数只给 10、50（相邻差 5 倍）：0–4.2 用步长 1 是 6 条，太多；步长 5 只有 0、5 两条，要补
    expect(niceTicks(0, 4.2, undefined, [10, 50])).toEqual([0, 5, 10, 15])
    // 往下补会到 −5：数据都不小于 0，改成往上补
    expect(niceTicks(0.1, 4.2, undefined, [10, 50])).toEqual([0, 5, 10, 15])
    // 往下补到 0 可以（不是负数）
    expect(niceTicks(5.1, 9.8, undefined, [10, 50])).toEqual([0, 5, 10, 15])
  })
  it('有负数时上下交替补：先往上一格，再往下一格', () => {
    expect(niceTicks(-4.9, -0.2, undefined, [10, 50])).toEqual([-10, -5, 0, 5])
    // 只差一格的时候只往上补
    expect(niceTicks(-2.1, 2.1, undefined, [10, 50])).toEqual([-5, 0, 5, 10])
  })
  it('默认尾数（10、20、25、50）下补格走不到：结果总是紧贴数据的那一档（首尾就是 floor、ceil 出来的刻度）', () => {
    const loose: string[] = []
    for (const lo of [-1000, -3.7, -1, -0.013, 0, 0.0004, 0.98, 1, 7, 123.4]) {
      for (let e = -5; e <= 5; e++) {
        for (const k of [1, 1.1, 1.5, 2, 2.5, 3, 3.3, 4, 4.5, 5, 6, 7, 8, 9]) {
          const hi = lo + k * Math.pow(10, e)
          // 起点比跨度大十万倍以上时，浮点本身已经分不清刻度（例如 1000 附近、步长 1e-6），这种区间只在上面那条扫描里查条数
          if (Math.abs(lo) / (hi - lo) > 1e5) continue
          const t = niceTicks(lo, hi)
          // 步长按 1、2、2.5、5 × 10 的幂取最近的那个，去掉相减带来的浮点误差
          const d = t[1] - t[0]
          const p10 = Math.pow(10, Math.floor(Math.log10(d)))
          const step = [1, 2, 2.5, 5, 10].map((m) => m * p10).reduce((a, b) => (Math.abs(b - d) < Math.abs(a - d) ? b : a))
          const tol = step * 1e-6 + Math.max(Math.abs(lo), Math.abs(hi)) * 1e-13
          const tightLo = Math.floor(lo / step + 1e-9) * step
          const tightHi = Math.ceil(hi / step - 1e-9) * step
          if (t.length < 4 || t.length > 5 || Math.abs(t[0] - tightLo) > tol || Math.abs(t[t.length - 1] - tightHi) > tol) loose.push(`${lo}~${hi}: ${t.join(',')}`)
        }
      }
    }
    expect(loose.slice(0, 5)).toEqual([])
  })
})

describe('D22：y 刻度紧贴数据；步长不超过标签的小数位；d3 的 nice 不再决定刻度', () => {
  const STD = [1, 2, 2.5, 5]
  /** 步长取最近的 {1, 2, 2.5, 4, 5} × 10^k，返回尾数、步长和偏差 */
  function snap(d: number): { m: number; step: number; off: number } {
    let best = { m: 1, step: 1, off: Infinity }
    for (let e = -14; e <= 14; e++)
      for (const m of [...STD, 4]) {
        const step = m * Math.pow(10, e)
        const off = Math.abs(step - d) / step
        if (off < best.off) best = { m, step, off }
      }
    return best
  }
  /** 这个步长写出来要几位小数 */
  const need = (m: number, step: number) => Math.max(0, -Math.floor(Math.log10(step) + 1e-9) + (m === 2.5 ? 1 : 0))
  const tightCount = (a: number, b: number, step: number) => Math.ceil(b / step - 1e-9) - Math.floor(a / step + 1e-9) + 1
  /** 在给定尾数里、小数位允许的步长中，从细到粗第一个紧贴时不超过 5 条的；返回步长和条数 */
  function finest(mants: number[], a: number, b: number, dec: number): { step: number; count: number } | null {
    for (let e = -14; e <= 14; e++)
      for (const m of mants) {
        const step = m * Math.pow(10, e)
        if (need(m, step) > dec) continue
        const count = tightCount(a, b, step)
        if (count <= 5) return { step, count }
      }
    return null
  }
  /** 按 D22、D22a 的优先级，应该选哪个步长、要不要补格 */
  function expected(a: number, b: number, dec: number): { step: number; pad: boolean; by: '标准' | '尾数4' | '补格' } {
    const std = finest(STD, a, b, dec)!
    if (std.count >= 4) return { step: std.step, pad: false, by: '标准' }
    const four = finest([4], a, b, dec)
    if (four && four.count >= 4) return { step: four.step, pad: false, by: '尾数4' }
    return { step: std.step, pad: true, by: '补格' }
  }
  /** 一组的问题；没有就是 null。by 记下这一组是靠哪一步得出的 */
  function problems(vals: number[], include: number[], dec: number, by?: Record<string, number>): string | null {
    const { y, ticks } = yScale(vals, 8, 180, include, dec)
    const all = [...vals, ...include]
    let a = Math.min(...all)
    let b = Math.max(...all)
    if (a === b) {
      const pad = Math.abs(a) * 0.01 || 0.01
      a -= pad
      b += pad
    }
    if (ticks.length < 4 || ticks.length > 5) return `条数 ${ticks.length}`
    const { m, step, off } = snap(ticks[1] - ticks[0])
    const tol = step * 1e-6 + Math.max(Math.abs(a), Math.abs(b)) * 1e-13
    if (off > 1e-6) return `步长不取整 ${ticks[1] - ticks[0]}`
    for (let i = 2; i < ticks.length; i++) if (Math.abs(ticks[i] - ticks[i - 1] - step) > tol) return '步长不等'
    if (need(m, step) > dec) return `步长 ${step} 要的小数位比标签多`
    const [d0, d1] = y.domain()
    if (Math.abs(d0 - ticks[0]) > tol || Math.abs(d1 - ticks[ticks.length - 1]) > tol) return '域不是首尾刻度'
    const want = expected(a, b, dec)
    if (by) by[want.by] = (by[want.by] ?? 0) + 1
    // 选的步长必须是按优先级该选的那个：有标准尾数紧贴解时一定是它（绝不是 4）；没有时才轮到尾数 4；都没有才补格
    if (Math.abs(step - want.step) > want.step * 1e-6) return `步长 ${step}，按优先级应是 ${want.step}（${want.by}）`
    const lo = Math.floor(a / step + 1e-9) * step
    const hi = Math.ceil(b / step - 1e-9) * step
    if (!want.pad) {
      if (Math.abs(ticks[0] - lo) > tol || Math.abs(ticks[ticks.length - 1] - hi) > tol) return `没紧贴 ${ticks.join(',')}`
    } else {
      if (ticks.length !== 4) return '补格不是正好补到 4 条'
      if (ticks[0] > a + tol || ticks[3] < b - tol) return '没包住数据'
      if (a >= 0 && ticks[0] < -tol) return '非负数据补出了负刻度'
    }
    return null
  }

  it('D1：具体例子（按 D22a）', () => {
    // 净值 0.9604–1.0402 含 1.0，两位小数：标准尾数 0.02 紧贴 6 条、0.025 不能用、0.05 只有 3 条；
    // 尾数 4：0.04 → floor(0.9604/0.04)=24 → 0.96，ceil(1.0402/0.04)=27 → 1.08，4 条（1.0402 比 1.04 略高，所以到 1.08）
    expect(yScale([0.9604, 1.0402], 8, 180, [1], 2).ticks).toEqual([0.96, 1, 1.04, 1.08])
    expect(yScale([0.9604, 1.0402], 8, 180, [1]).ticks).toEqual([0.96, 1, 1.04, 1.08])
    // 三位小数时 0.025 能用，标准尾数就紧贴出 5 条，不轮到 4
    expect(yScale([0.9604, 1.0402], 8, 180, [1], 3).ticks).toEqual([0.95, 0.975, 1, 1.025, 1.05])
    // −3.7–4.3：一位、两位小数用 2.5 紧贴 5 条
    expect(yScale([-3.7, 4.3], 8, 180, [], 2).ticks).toEqual([-5, -2.5, 0, 2.5, 5])
    expect(yScale([-3.7, 4.3], 8, 180, [], 1).ticks).toEqual([-5, -2.5, 0, 2.5, 5])
    // 整数标签：2.5 不能用，2 紧贴 7 条，5 只有 3 条；尾数 4：floor(−0.925)=−1、ceil(1.075)=2 → −4、0、4、8
    expect(yScale([-3.7, 4.3], 8, 180, [], 0).ticks).toEqual([-4, 0, 4, 8])
    // 尾数 4 紧贴出 5 条：−5–4.3 整数标签 → −8、−4、0、4、8
    expect(yScale([-5, 4.3], 8, 180, [], 0).ticks).toEqual([-8, -4, 0, 4, 8])
    // 尾数 4 也凑不出：1.0001–1.0003 两位小数，0.01 只有 2 条、0.04 也只有 2 条 → 用 0.01 补格（先上后下）
    expect(yScale([1.0001, 1.0003], 8, 180, [], 2).ticks).toEqual([0.99, 1, 1.01, 1.02])
    expect(yScale([-1000, 0], 8, 180).ticks).toEqual([-1000, -750, -500, -250, 0])
    expect(yScale([-1000, -999.999999], 8, 180, [0]).ticks).toEqual([-1000, -750, -500, -250, 0])
  })

  it('D2：扫描几千组区间，标签 0–3 位小数，每组的步长都是按优先级（标准尾数紧贴 → 尾数 4 紧贴 → 补格）该选的那个', { timeout: APP_TIMEOUT }, () => {
    const bad: string[] = []
    const by: Record<string, number> = {}
    let n = 0
    for (const lo of [-1000, -3.7, -1, -0.013, 0, 0.0004, 0.98, 1, 7, 123.4, 0.9604])
      for (let e = -5; e <= 6; e++)
        for (const k of [1, 1.1, 1.5, 2, 2.5, 3, 3.3, 4, 4.5, 5, 6, 7, 8, 9])
          for (const inc of [[], [0], [1]])
            for (const dec of [0, 1, 2, 3]) {
              const vals = [lo, lo + k * Math.pow(10, e)]
              const all = [...vals, ...inc]
              if (Math.abs(Math.min(...all)) / (Math.max(...all) - Math.min(...all)) > 1e7) continue
              n++
              const p = problems(vals, inc, dec, by)
              if (p) bad.push(`${vals.join('~')} 含 ${inc.join(',') || '无'}，${dec} 位：${p}`)
            }
    expect(n).toBeGreaterThan(5000)
    expect(bad.slice(0, 8)).toEqual([])
    // 三条路都真的走到了，这条扫描才有意义
    expect([by['标准'] > 1000, by['尾数4'] > 20, by['补格'] > 20]).toEqual([true, true, true])
  })

  it('D3：原有的极端区间在 0–3 位小数下都合格', () => {
    const cases: [number[], number[]][] = [
      [[1.00001, 1.00002], []],
      [[1.00001, 1.00002], [1]],
      [[-0.3, 0.7], []],
      [[-0.0004, 0.0009], []],
      [[1, 1, 1], []],
      [[1, 1, 1], [1]],
      [[0, 0], []],
      [[0, 0], [0]],
      [[-5, -5], []],
      [[0, 1e6], []],
      [[-1e6, 3e5], []],
      [[-0.0001, 0], []],
      [[-2.66, 0], [0]],
      [[0.9871, 1.0431], [1]],
      [[99.99, 100.01], []],
    ]
    for (const [vals, inc] of cases) for (const dec of [0, 1, 2, 3]) expect([vals, inc, dec, problems(vals, inc, dec)]).toEqual([vals, inc, dec, null])
  })

  it('D4：图上的刻度标签：默认两位小数、互不相同；stepDecimals=0 时是整数', () => {
    render(<LineChart dates={DATES.slice(0, 4)} series={[{ key: 'n', name: '甲', color: 's1', style: 'solid', values: [0.9604, 1.0, 1.0402, 1.01] }]} active={null} onActive={() => undefined} width={348} baseline={1} testId="d4" />)
    const labels = Array.from(screen.getByTestId('d4-svg').querySelectorAll('[data-axis="y"] text')).map((t) => t.textContent)
    expect(labels).toEqual(['0.96', '1.00', '1.04', '1.08'])
    document.body.innerHTML = ''
    render(
      <LineChart
        dates={DATES.slice(0, 4)}
        series={[{ key: 'p', name: '乙', color: 's1', style: 'solid', values: [-3.7, 1, 4.3, 2] }]}
        active={null}
        onActive={() => undefined}
        width={348}
        baseline={0}
        stepDecimals={0}
        tickFormat={(v) => `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v).toFixed(0)}%`}
        testId="d4"
      />,
    )
    const pct = Array.from(screen.getByTestId('d4-svg').querySelectorAll('[data-axis="y"] text')).map((t) => t.textContent)
    expect(pct).toEqual(['−4%', '0%', '+4%', '+8%'])
    // 两位小数的默认格式下，标签互不相同、都是两位小数
    document.body.innerHTML = ''
    chart()
    const def = Array.from(svg().querySelectorAll('[data-axis="y"] text')).map((t) => t.textContent!)
    expect(new Set(def).size).toBe(def.length)
    for (const l of def) expect(l).toMatch(/^-?\d+\.\d{2}$/)
  })

  it('D5：源码里 d3 只用来映射：没有 .nice(、.ticks(；niceTicks 只在 yScale 里调用一次，不带第四个参数（测试用的尾数）', () => {
    const src = readFileSync(join(root, 'src', 'components', 'linechart.tsx'), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|\s)\/\/.*$/gm, '')
    expect(src).not.toMatch(/\.nice\(/)
    expect(src).not.toMatch(/\.ticks\(/)
    const calls = Array.from(src.matchAll(/\bniceTicks\(([^)]*)\)/g))
      .map((m) => m[1].trim())
      .filter((c) => !c.includes(':'))
    expect(calls).toEqual(['lo, hi, decimals'])
  })
})

describe('Judge P3-8：stepDecimals 是数据单位下的小数位；给了 tickFormat 就必须给它；刻度标签互不相同、能反推回刻度值', () => {
  const yLabels = (id: string) => Array.from(screen.getByTestId(`${id}-svg`).querySelectorAll('[data-axis="y"] text')).map((t) => t.textContent)
  const pctInt = (v: number) => `${Math.round(v)}%`

  it('checkTickLabels：重复、或读出来的数和刻度值不成比例（四舍五入弄错）都算不通过；读不出数的只查是否重复', () => {
    expect(checkTickLabels([0.95, 0.975, 1], ['0.95', '0.97', '1.00'])).toBe('bad')
    expect(checkTickLabels([0.95, 0.975, 1], ['0.95', '0.98', '1.00'])).toBe('bad')
    expect(checkTickLabels([0, 0.5, 1], ['0%', '1%', '1%'])).toBe('bad')
    expect(checkTickLabels([0.96, 1, 1.04, 1.08], ['0.96', '1.00', '1.04', '1.08'])).toBe('full')
    // 乘 100 显示的百分比、带符号（U+2212 负号）也能反推
    expect(checkTickLabels([-0.04, 0, 0.04, 0.08], ['−4%', '0%', '+4%', '+8%'])).toBe('full')
    expect(checkTickLabels([1, 2, 3], ['低', '中', '高'])).toBe('dup-only')
    expect(checkTickLabels([1, 2, 3], ['低', '低', '高'])).toBe('bad')
  })

  it('反例一：整数百分比格式但忘了给 stepDecimals —— 类型上编译不过；强行绕过时标签重复，图上标成 bad 并在开发态报错', () => {
    const err = vi.spyOn(console, 'error').mockImplementation(() => undefined)
    const series: ChartSeries[] = [{ key: 'p', name: '甲', color: 's1', style: 'solid', values: [-0.3, 0.1, 0.6, 0.2] }]
    render(
      // @ts-expect-error 给了 tickFormat 就必须同时给 stepDecimals（P3-8 的类型绑定）
      <LineChart dates={DATES.slice(0, 4)} series={series} active={null} onActive={() => undefined} width={348} baseline={0} tickFormat={pctInt} testId="r1" />,
    )
    // 默认 stepDecimals 是 2：选到 0.5 的步长，−0.5、0、0.5、1 按整数百分比都写成 0% 或 1%
    expect(yLabels('r1')).toEqual(['0%', '0%', '1%', '1%'])
    expect(new Set(yLabels('r1')).size).toBeLessThan(yLabels('r1').length)
    expect(screen.getByTestId('r1-svg').getAttribute('data-tick-check')).toBe('bad')
    expect(err).toHaveBeenCalled()
    err.mockClear()
    document.body.innerHTML = ''
    // 正确：标签是整数百分比、数据单位也是百分比 → stepDecimals 0
    render(<LineChart dates={DATES.slice(0, 4)} series={series} active={null} onActive={() => undefined} width={348} baseline={0} tickFormat={pctInt} stepDecimals={0} testId="r1" />)
    expect(yLabels('r1')).toEqual(['-1%', '0%', '1%', '2%'])
    expect(screen.getByTestId('r1-svg').getAttribute('data-tick-check')).toBe('ok')
    expect(err).not.toHaveBeenCalled()
    err.mockRestore()
  })

  it('反例二：数据是 0.031 这样的小数、标签乘 100 显示整数百分比 —— stepDecimals 按数据单位是 2；误给 0 会把刻度拉到 0–300%', () => {
    const series: ChartSeries[] = [{ key: 'q', name: '乙', color: 's1', style: 'solid', values: [0, 0.012, 0.031, 0.02] }]
    const fmt = (v: number) => `${Math.round(v * 100)}%`
    render(<LineChart dates={DATES.slice(0, 4)} series={series} active={null} onActive={() => undefined} width={348} baseline={0} tickFormat={fmt} stepDecimals={2} testId="r2" />)
    expect(yLabels('r2')).toEqual(['0%', '1%', '2%', '3%', '4%'])
    expect(screen.getByTestId('r2-svg').getAttribute('data-tick-check')).toBe('ok')
    document.body.innerHTML = ''
    // 照"标签的小数位"去理解、误给 0：步长至少是 1（数据单位），也就是 100%
    render(<LineChart dates={DATES.slice(0, 4)} series={series} active={null} onActive={() => undefined} width={348} baseline={0} tickFormat={fmt} stepDecimals={0} testId="r2" />)
    expect(yLabels('r2')).toEqual(['0%', '100%', '200%', '300%'])
  })

  it('SeriesChart 同样：给了 tickFormat 就必须给 stepDecimals（类型）', () => {
    render(
      // @ts-expect-error 给了 tickFormat 就必须同时给 stepDecimals
      <SeriesChart dates={DATES} series={SERIES} tickFormat={(v: number) => v.toFixed(1)} width={348} testId="r3" />,
    )
    expect(screen.getByTestId('r3-svg')).toBeTruthy()
  })

  it('默认格式下每张图都检查过：演示数据是 ok', () => {
    chart()
    expect(svg().getAttribute('data-tick-check')).toBe('ok')
  })
})

describe('Judge P3-9：stepDecimals 的默认格式和往下传', () => {
  const yLabels = (id: string) => Array.from(screen.getByTestId(`${id}-svg`).querySelectorAll('[data-axis="y"] text')).map((t) => t.textContent)
  const series: ChartSeries[] = [{ key: 'z', name: '丙', color: 's1', style: 'solid', values: [-3.7, 1, 4.3, 2] }]
  it('G9：LineChart 只给 stepDecimals={0}、不给 tickFormat：默认标签跟着是整数，不是写死两位小数', () => {
    render(<LineChart dates={DATES.slice(0, 4)} series={series} active={null} onActive={() => undefined} width={348} stepDecimals={0} testId="g9" />)
    expect(yLabels('g9')).toEqual(['-4', '0', '4', '8'])
  })
  it('G10：SeriesChart 给 stepDecimals={0}：往下传到图上，刻度是整数步长、标签是整数', () => {
    render(<SeriesChart dates={DATES.slice(0, 4)} series={series} stepDecimals={0} width={348} testId="g10" />)
    expect(yLabels('g10')).toEqual(['-4', '0', '4', '8'])
  })
})

describe('Judge P3-10：SeriesChart 带 tickFormat 和 stepDecimals 往下传', () => {
  it('整数百分比格式 + stepDecimals={0}：刻度标签正好是 −4%、0%、+4%、+8%', () => {
    const pct = (v: number) => `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v).toFixed(0)}%`
    render(<SeriesChart dates={DATES.slice(0, 4)} series={[{ key: 'w', name: '丁', color: 's1', style: 'solid', values: [-3.7, 1, 4.3, 2] }]} tickFormat={pct} stepDecimals={0} width={348} testId="p10" />)
    const labels = Array.from(screen.getByTestId('p10-svg').querySelectorAll('[data-axis="y"] text')).map((t) => t.textContent)
    expect(labels).toEqual(['−4%', '0%', '+4%', '+8%'])
    expect(screen.getByTestId('p10-svg').getAttribute('data-tick-check')).toBe('ok')
  })
})

describe('Judge P3-11：checkTickLabels 不误报千分位、"万"单位、日期', () => {
  it('千分位和不带千分位混排：去掉逗号再反推，0、500、1,000、1,500 通过；去掉逗号后对不上的仍不通过', () => {
    expect(checkTickLabels([0, 500, 1000, 1500], ['0', '500', '1,000', '1,500'])).toBe('full')
    expect(checkTickLabels([0, 500, 1000, 1500], ['¥0', '¥500', '¥1,000', '¥1,500'])).toBe('full')
    expect(checkTickLabels([0, 500, 1000, 1500], ['0', '500', '1,000', '1,600'])).toBe('bad')
  })
  it('后缀不一致（"万"混排）、日期：只查是否重复，不做反推', () => {
    expect(checkTickLabels([0, 5000, 10000, 15000], ['0', '5000', '1.0万', '1.5万'])).toBe('dup-only')
    expect(checkTickLabels([1, 2, 3, 4], ['11-24', '11-25', '11-26', '11-27'])).toBe('dup-only')
    expect(checkTickLabels([1, 2, 3, 4], ['11-24', '11-24', '11-26', '11-27'])).toBe('bad')
    expect(checkTickLabels([0, 5000, 10000], ['0', '1.0万', '1.0万'])).toBe('bad')
  })
  it('符号和数字之间有空格的读不出数字，只查重复', () => {
    expect(checkTickLabels([-1, 0, 1], ['- 1', '0', '1'])).toBe('dup-only')
  })
  it('前后缀里有数字的（一个标签里不止一个数）拆不开，只查重复，即使各标签的后缀一样', () => {
    // 后缀都是"（2024）"：要是把它当成后缀、只读前面的 10、20、40，会和刻度 10、20、30 对不上而误报
    expect(checkTickLabels([10, 20, 30], ['10（2024）', '20（2024）', '40（2024）'])).toBe('dup-only')
  })
})

describe('Judge P3-14：checkTickLabels 返回走的是哪条路，写在 data-tick-path 上', () => {
  const svgOf = (id: string) => screen.getByTestId(`${id}-svg`)
  it('两位小数的净值、带正负号的整数百分比走 full；"0"和"4%"混排走 dup-only；长度不足 2 也只查重复', () => {
    expect(checkTickLabels([0.96, 0.98, 1, 1.02, 1.04], ['0.96', '0.98', '1.00', '1.02', '1.04'])).toBe('full')
    expect(checkTickLabels([-4, 0, 4, 8], ['−4%', '0%', '+4%', '+8%'])).toBe('full')
    expect(checkTickLabels([-4, 0, 4, 8], ['-4%', '0%', '4%', '8%'])).toBe('full')
    expect(checkTickLabels([0, 4, 8], ['0', '4%', '8%'])).toBe('dup-only')
    expect(checkTickLabels([1], ['1.00'])).toBe('dup-only')
  })
  it('图上：默认净值格式和整数百分比格式的图，data-tick-check 是 ok、data-tick-path 是 full', () => {
    chart()
    expect([svg().getAttribute('data-tick-check'), svg().getAttribute('data-tick-path')]).toEqual(['ok', 'full'])
    document.body.innerHTML = ''
    const pct = (v: number) => `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v).toFixed(0)}%`
    render(<SeriesChart dates={DATES.slice(0, 4)} series={[{ key: 'w', name: '丁', color: 's1', style: 'solid', values: [-3.7, 1, 4.3, 2] }]} tickFormat={pct} stepDecimals={0} width={348} testId="p14" />)
    expect([svgOf('p14').getAttribute('data-tick-check'), svgOf('p14').getAttribute('data-tick-path')]).toEqual(['ok', 'full'])
  })
  it('图上：格式不一致（0 写成"0"、其余带"%"）走 dup-only，检查仍是 ok；有重复时两个属性都是 bad', () => {
    const mixed = (v: number) => (v === 0 ? '0' : `${v.toFixed(0)}%`)
    const series: ChartSeries[] = [{ key: 'm', name: '戊', color: 's1', style: 'solid', values: [0, 3, 7.5, 2] }]
    render(<LineChart dates={DATES.slice(0, 4)} series={series} active={null} onActive={() => undefined} width={348} tickFormat={mixed} stepDecimals={0} testId="p14b" />)
    expect([svgOf('p14b').getAttribute('data-tick-check'), svgOf('p14b').getAttribute('data-tick-path')]).toEqual(['ok', 'dup-only'])
    document.body.innerHTML = ''
    const err = vi.spyOn(console, 'error').mockImplementation(() => undefined)
    render(<LineChart dates={DATES.slice(0, 4)} series={series} active={null} onActive={() => undefined} width={348} tickFormat={() => '同一个'} stepDecimals={0} testId="p14c" />)
    expect([svgOf('p14c').getAttribute('data-tick-check'), svgOf('p14c').getAttribute('data-tick-path')]).toEqual(['bad', 'bad'])
    err.mockRestore()
  })
})
