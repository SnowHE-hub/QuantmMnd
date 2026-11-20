import { fireEvent, render, screen } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { beforeAll, describe, expect, it } from 'vitest'
import { LineChart, PAD, Readout, SeriesChart, nearestOf, tradingOrdinals, xOf, xTickIndices, type ChartSeries } from '../src/components/linechart'
import { BAND_FILL_OPACITY, DrawdownBands, HATCH_ID, bandFloor, bandLabels, ddText } from '../src/components/drawdown'
import { exampleDays } from '../src/fixtures/build'

// 设计第二轮 · 批次 2.2：图表件补的几样（预登记第 12、13 节）。
// D24：横轴按交易日序号排；回撤窄带；读数里只读不画的系列；不存在的日期（P3-17）。数据全部是这里合成的。

const root = join(__dirname, '..')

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

/** 合成日历：工作日 */
const CAL = exampleDays('2026-10-01', '2026-12-31')
const xsOf = (id: string) => screen.getByTestId(id).getAttribute('data-xs')!.split(',').map(Number)
const s1 = (values: number[]): ChartSeries => ({ key: 'a', name: '一档', color: 's1', style: 'solid', values, endDot: true })

describe('D24：横轴按交易日序号排', () => {
  it('tradingOrdinals：日期在日历里的序号；日历缺失、或有日期不在日历里返回 null', () => {
    const d = ['2026-10-29', '2026-10-30', '2026-11-02', '2026-11-04']
    const o = tradingOrdinals(d, CAL)!
    // 10-30（周五）到 11-02（周一）隔 1 个交易日；11-02 到 11-04 隔 2 个
    expect([o[1] - o[0], o[2] - o[1], o[3] - o[2]]).toEqual([1, 1, 2])
    expect(tradingOrdinals(d, null)).toBeNull()
    expect(tradingOrdinals(d, [])).toBeNull()
    expect(tradingOrdinals([...d, '2026-11-07'], CAL)).toBeNull() // 周六不在日历里
    expect(tradingOrdinals(['2026-02-30'], exampleDays('2026-02-01', '2026-03-31'))).toBeNull()
  })

  it('xOf：给了位置，横坐标和位置成正比；位置不能用（长度不对、不递增）时退回下标等距', () => {
    const x = xOf(4, 0, 300, [0, 1, 2, 4])
    expect([0, 1, 2, 3].map(x)).toEqual([0, 75, 150, 300])
    const eq = [0, 100, 200, 300]
    expect([0, 1, 2, 3].map(xOf(4, 0, 300, null))).toEqual(eq)
    expect([0, 1, 2, 3].map(xOf(4, 0, 300, [0, 1, 2]))).toEqual(eq)
    expect([0, 1, 2, 3].map(xOf(4, 0, 300, [0, 2, 2, 4]))).toEqual(eq)
  })

  it('LineChart 带 positions：两点的横向距离和相隔的交易日数成正比；周末不占位；抽点末尾多留的点间距更小', () => {
    // 每 2 个交易日一个点，末尾多留两天
    const dates = ['2026-10-26', '2026-10-28', '2026-10-30', '2026-11-03', '2026-11-05', '2026-11-06']
    const pos = tradingOrdinals(dates, CAL)!
    expect(pos.slice(1).map((p, i) => p - pos[i])).toEqual([2, 2, 2, 2, 1])
    render(<LineChart dates={dates} series={[s1([1, 1.01, 1.02, 1.0, 0.99, 1.0])]} active={null} onActive={() => {}} width={348} positions={pos} testId="p" />)
    const xs = xsOf('p-svg')
    const unit = (xs[5] - xs[0]) / (pos[5] - pos[0])
    for (let i = 1; i < 6; i++) expect(xs[i] - xs[i - 1]).toBeCloseTo(unit * (pos[i] - pos[i - 1]), 1)
    expect(xs[5] - xs[4]).toBeCloseTo((xs[1] - xs[0]) / 2, 1)
    expect(xs[0]).toBeCloseTo(PAD.left, 6)
    expect(xs[5]).toBeCloseTo(348 - PAD.right, 6)
  })

  it('不给 positions 时和原来一样按下标等距', () => {
    const dates = ['2026-10-26', '2026-10-28', '2026-10-30', '2026-11-03']
    render(<LineChart dates={dates} series={[s1([1, 1.01, 1.02, 1.0])]} active={null} onActive={() => {}} width={348} testId="q" />)
    const xs = xsOf('q-svg')
    expect(xs[1] - xs[0]).toBeCloseTo(xs[3] - xs[2], 6)
  })

  it('选日期按横坐标吸附到最近的点；x 刻度的三等分点按位置取', () => {
    expect(nearestOf(10, [0, 50, 60, 300])).toBe(0)
    expect(nearestOf(56, [0, 50, 60, 300])).toBe(2)
    expect(nearestOf(55, [0, 50, 60, 300])).toBe(2) // 一样近取右边，和等距时的四舍五入一致
    expect(nearestOf(999, [0, 50, 60, 300])).toBe(3)
    // 位置 0,1,2,3,10,20,30：三等分点 10、20
    expect(xTickIndices(7, [0, 1, 2, 3, 10, 20, 30])).toEqual([0, 4, 5, 6])
    expect(xTickIndices(7)).toEqual([0, 2, 4, 6])
    let got: number | null = null
    const dates = ['2026-10-26', '2026-10-27', '2026-11-05', '2026-11-06']
    const pos = tradingOrdinals(dates, CAL)!
    render(<LineChart dates={dates} series={[s1([1, 1.01, 1.02, 1.0])]} active={null} onActive={(i) => (got = i)} width={348} positions={pos} testId="r" />)
    const xs = xsOf('r-svg')
    fireEvent.pointerDown(screen.getByTestId('r-plot'), { clientX: xs[1] + 5 })
    expect(got).toBe(1)
    fireEvent.pointerDown(screen.getByTestId('r-plot'), { clientX: xs[2] - 5 })
    expect(got).toBe(2)
  })
})

describe('P3-17：格式对但不存在的日期', () => {
  it('读数和刻度按原字符串写 MM-DD，不经 Date 滚成别的日子，也不配星期', () => {
    const dates = ['2026-02-27', '2026-02-30']
    const series = [s1([1, 1.01])]
    render(<Readout dates={dates} series={series} index={null} />)
    expect(screen.getByTestId('readout-date').textContent).toBe('02-30 · 最新')
    render(<LineChart dates={dates} series={series} active={null} onActive={() => {}} width={348} testId="bad" />)
    const xt = Array.from(screen.getByTestId('bad-svg').querySelectorAll('[data-axis="x"] text')).map((t) => t.textContent)
    expect(xt).toEqual(['02-27', '02-30'])
    // 真实存在的日期照旧配星期
    render(<Readout dates={['2026-02-27']} series={[s1([1])]} index={null} testId="ok" />)
    expect(screen.getByTestId('ok-date').textContent).toBe('02-27 周五 · 最新')
  })
})

describe('SeriesChart 补的三样：只读不画的系列、各系列自己的写法、图下面的东西', () => {
  it('extra 只进读数和查看数字，不画在图上；format 按系列', () => {
    const dates = ['2026-11-02', '2026-11-03']
    const dd: ChartSeries = { key: 'dd', name: '回撤', color: 's1', style: 'solid', values: [0, -6.16], format: ddText }
    let seen: number | null | undefined
    render(
      <SeriesChart
        dates={dates}
        series={[s1([1, 0.95])]}
        extra={[dd]}
        rows={[{ key: 'a', name: '一档', cells: ['a', 'dd'] }]}
        tableKeys={['a', 'dd']}
        width={348}
        testId="x"
        below={({ active }) => {
          seen = active
          return <div data-testid="x-below" />
        }}
      />,
    )
    expect(screen.getByTestId('x-readout-dd').textContent).toBe('−6.16%')
    expect(screen.getByTestId('x-readout-a').textContent).toBe('0.9500')
    expect(screen.getByTestId('x-svg').querySelector('[data-series="dd"]')).toBeNull()
    expect(screen.getByTestId('x-numbers').querySelector('tbody tr')!.textContent).toBe('11-030.9500−6.16%')
    expect(screen.getByTestId('x-below')).toBeTruthy()
    expect(seen).toBeNull()
    const xs = xsOf('x-svg')
    fireEvent.pointerDown(screen.getByTestId('x-plot'), { clientX: xs[0] })
    expect(seen).toBe(0)
  })
})

describe('回撤窄带', () => {
  it('共用刻度：最深回撤向下取整到整数百分比；全是 0 时取 −1%；标签"0%"和最深刻度', () => {
    expect(bandFloor([0, -11.76])).toBe(-12)
    expect(bandFloor([0, -6.16, -0.12])).toBe(-7)
    expect(bandFloor([0, -12])).toBe(-12)
    expect(bandFloor([0, 0])).toBe(-1)
    expect(bandFloor([])).toBe(-1)
    expect(bandLabels(-12)).toEqual(['0%', '−12%'])
    expect(ddText(-6.16)).toBe('−6.16%')
    expect(ddText(0)).toBe('0.00%')
  })

  it('几条窄带一个刻度；面积 14% 不透明度、下沿 1.5px 系列色线；单档时多一条对照虚线；刻度检查走完整反推', () => {
    const dates = ['2026-11-02', '2026-11-03', '2026-11-04']
    render(
      <DrawdownBands
        dates={dates}
        height={28}
        active={null}
        onActive={() => {}}
        width={348}
        bands={[
          { key: 'paper_a', name: '一档', color: 's1', account: [0, -3, -6.16] },
          { key: 'paper_b', name: '二档', color: 's2', account: [0, -11.76, -2] },
        ]}
      />,
    )
    expect(screen.getByTestId('dd').dataset.floor).toBe('-12')
    for (const k of ['paper_a', 'paper_b']) {
      const svg = screen.getByTestId(`dd-${k}-svg`)
      expect(Array.from(svg.querySelectorAll('[data-axis="y"] text')).map((t) => t.textContent)).toEqual(['0%', '−12%'])
      expect(svg.dataset.tickCheck).toBe('ok')
      expect(svg.dataset.tickPath).toBe('full')
      const area = svg.querySelector(`[data-dd-area="${k}"]`)!
      expect(area.getAttribute('fill-opacity')).toBe(String(BAND_FILL_OPACITY))
      expect(svg.querySelector(`[data-dd-line="${k}"]`)!.getAttribute('stroke-width')).toBe('1.5')
      expect(svg.querySelector('[data-dd-control]')).toBeNull()
    }
    expect(screen.getByTestId('dd-paper_a-title').textContent).toBe('一档 回撤 · 最深 −6.16%')
    expect(screen.getByTestId('dd-paper_a-svg').querySelector('[data-dd-line]')!.getAttribute('class')).toContain('stroke-s1')
    expect(screen.getByTestId('dd-paper_b-svg').querySelector('[data-dd-area]')!.getAttribute('class')).toContain('fill-s2')
  })

  it('十字线跟着 active 走；在窄带上按也能选日期；位置和净值图一样按交易日序号', () => {
    const dates = ['2026-10-26', '2026-10-28', '2026-11-06']
    const pos = tradingOrdinals(dates, CAL)!
    let got: number | null = null
    const { rerender } = render(
      <DrawdownBands dates={dates} height={56} positions={pos} active={null} onActive={(i) => (got = i)} width={348} bands={[{ key: 'paper_a', name: '一档', color: 's1', account: [0, -1, -2], control: [0, 0, -0.1] }]} />,
    )
    expect(screen.queryByTestId('dd-paper_a-crosshair')).toBeNull()
    expect(screen.getByTestId('dd-paper_a-svg').querySelector('[data-dd-control="paper_a"]')!.getAttribute('stroke-dasharray')).toBe('5 4')
    const xs = xsOf('dd-paper_a-svg')
    expect((xs[1] - xs[0]) / (xs[2] - xs[1])).toBeCloseTo((pos[1] - pos[0]) / (pos[2] - pos[1]), 3)
    fireEvent.pointerDown(screen.getByTestId('dd-paper_a-plot'), { clientX: xs[1] + 3 })
    expect(got).toBe(1)
    rerender(<DrawdownBands dates={dates} height={56} positions={pos} active={1} onActive={() => {}} width={348} bands={[{ key: 'paper_a', name: '一档', color: 's1', account: [0, -1, -2] }]} />)
    expect(Number(screen.getByTestId('dd-paper_a-crosshair').getAttribute('x1'))).toBeCloseTo(xs[1], 2)
  })

  it('高对比度：页面里有斜线纹理的定义，index.css 在 forced-colors 下让面积引用它（jsdom 不执行媒体查询，只查这两处）', () => {
    render(<DrawdownBands dates={['2026-11-02', '2026-11-03']} height={28} active={null} onActive={() => {}} width={348} bands={[{ key: 'paper_a', name: '一档', color: 's1', account: [0, -1] }]} />)
    expect(document.getElementById(HATCH_ID)!.tagName.toLowerCase()).toBe('pattern')
    const css = readFileSync(join(root, 'src', 'styles', 'index.css'), 'utf8')
    const block = css.slice(css.indexOf('@media (forced-colors: active)'))
    expect(block).toMatch(new RegExp(`\\[data-dd-area\\]\\s*\\{\\s*fill:\\s*url\\(#${HATCH_ID}\\)`))
  })
})
