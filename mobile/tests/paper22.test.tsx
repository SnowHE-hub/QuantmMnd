import { fireEvent, render, screen, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { beforeAll, describe, expect, it } from 'vitest'
import { shortName } from '../src/components/paperchart'
import { PAD } from '../src/components/linechart'
import type { Bundle } from '../src/data/snapshot'
import { EXAMPLE } from '../src/fixtures'
import { exampleDays, patchFile } from '../src/fixtures/build'
import { Paper } from '../src/pages/Paper'
import { NOW_OK, ONLINE, P, ZONE, clockOf } from './helpers'

// 设计第二轮 · 批次 2.2：纸面净值卡和回撤窄带（规格 5.2、修订 6、修订 7；预登记第 12、13 节）。
// 样例是 S1 导出代码在合成世界里导出的（tests/data/s1_synth，见第 11.4、13.2 节），不是任何真实账户。

const root = join(__dirname, '..')

// jsdom 没有 PointerEvent：用 MouseEvent 补一个，好让 clientX 传得进去（和 chart21、chart22 一样）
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
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type J = any
const S1 = JSON.parse(readFileSync(join(root, 'tests', 'data', 's1_synth', 's1_blocks.json'), 'utf8')) as Record<string, J>
const clone = <T,>(x: T): T => JSON.parse(JSON.stringify(x)) as T
const PAPER = `${P}/judge/paper_summary.json`
const CAL = `${P}/judge/calendar.json`
const TIERS = ['paper_a', 'paper_b', 'paper_c'] as const
const NAME: Record<string, string> = { all: '全部', paper_a: '一档', paper_b: '二档', paper_c: '三档' }

/** 纸面文件的 data 换成合成导出（tiers、tier_note、series、series_note 一起换） */
function withPaper(data: J, b: Bundle = EXAMPLE.OK): Bundle {
  return patchFile(b, PAPER, (d) => {
    d.data = data
  })
}
/** 日历换成从 2025 年起的工作日，覆盖长样例（合成世界的日历也是工作日） */
function longCalendar(b: Bundle): Bundle {
  const days = exampleDays('2025-01-01', '2027-12-31')
  return patchFile(b, CAL, (d) => {
    ;(d.data as J).days = days
    ;(d.data as J).through = days[days.length - 1]
  })
}
const show = (b: Bundle, extra: { syncing?: boolean } = {}) => render(<Paper bundle={b} clock={clockOf(b, NOW_OK)} sync={ONLINE} localZone={ZONE} {...extra} />)
const sample = (name: 'short' | 'long') => clone(S1[name === 'short' ? 'paper_short' : 'paper_long'])
const pick = (view: string) => fireEvent.click(within(screen.getByTestId('paper-nav-seg')).getByText(NAME[view]))
const navSvg = () => screen.getByTestId('paper-chart-svg')
const yLabels = (svg: Element) => Array.from(svg.querySelectorAll('[data-axis="y"] text')).map((t) => t.textContent)
const xs = (svg: Element) => svg.getAttribute('data-xs')!.split(',').map(Number)
const visible = (s: J, view: string): number[] => {
  const ks = view === 'all' ? TIERS : [view]
  return ks.flatMap((k) => [...s.tiers[k].account, ...s.tiers[k].control, ...(s.tiers[k].full_index ?? [])])
}

describe('12.2：逐图验收数（刻度标签、刻度检查走完整反推、跨度比不低于下限）', () => {
  const NAV: [string, string, string[], number, number][] = [
    ['short', 'all', ['0.90', '0.95', '1.00', '1.05'], 0.12, 0.75],
    ['short', 'paper_a', ['0.94', '0.96', '0.98', '1.00', '1.02'], 0.0624, 0.75],
    ['short', 'paper_b', ['0.90', '0.95', '1.00', '1.05'], 0.12, 0.75],
    ['short', 'paper_c', ['0.99', '1.00', '1.01', '1.02'], 0.007, 0.2],
    ['long', 'all', ['0.80', '1.00', '1.20', '1.40', '1.60'], 0.6024, 0.7],
    ['long', 'paper_a', ['0.80', '1.00', '1.20', '1.40', '1.60'], 0.5193, 0.6],
    ['long', 'paper_b', ['0.80', '1.00', '1.20', '1.40', '1.60'], 0.6024, 0.7],
    ['long', 'paper_c', ['0.98', '1.00', '1.02', '1.04'], 0.0393, 0.6],
  ]
  it.each(NAV)('净值图 %s · %s', (name, view, labels, span, bound) => {
    const d = sample(name as 'short')
    show(withPaper(d))
    if (view !== 'all') pick(view)
    const svg = navSvg()
    expect(yLabels(svg)).toEqual(labels)
    expect(svg.getAttribute('data-tick-check')).toBe('ok')
    expect(svg.getAttribute('data-tick-path')).toBe('full')
    const v = [...visible(d.series, view), 1]
    const dataSpan = Math.max(...v) - Math.min(...v)
    expect(dataSpan).toBeCloseTo(span, 4)
    const tickSpan = Number(labels[labels.length - 1]) - Number(labels[0])
    expect(dataSpan / tickSpan).toBeGreaterThanOrEqual(bound)
  })

  const BANDS: [string, string, string, number, number | null][] = [
    ['short', 'all', '−12%', 11.76, 0.9],
    ['short', 'paper_a', '−7%', 6.16, 0.8],
    ['short', 'paper_b', '−12%', 11.76, 0.9],
    ['short', 'paper_c', '−1%', 0, null],
    ['long', 'all', '−10%', 9.35, 0.9],
    ['long', 'paper_a', '−5%', 4.07, 0.8],
    ['long', 'paper_b', '−10%', 9.35, 0.9],
    ['long', 'paper_c', '−2%', 1.39, 0.65],
  ]
  it.each(BANDS)('回撤窄带 %s · %s', (name, view, floor, deepest, bound) => {
    const d = sample(name as 'short')
    show(withPaper(d))
    if (view !== 'all') pick(view)
    const ks = view === 'all' ? [...TIERS] : [view]
    // 窄带数等于可见档数；全部时每条高 28，单档时一条高 56
    expect(screen.getByTestId('paper-dd').querySelectorAll('[data-dd-area]')).toHaveLength(ks.length)
    for (const k of ks) {
      const svg = screen.getByTestId(`paper-dd-${k}-svg`)
      expect(yLabels(svg)).toEqual(['0%', floor])
      expect(svg.getAttribute('data-tick-check')).toBe('ok')
      expect(svg.getAttribute('data-tick-path')).toBe('full')
      // P2-3：绘图区上下各留 10（BAND_PAD），svg 高 = 绘图区高 + 20
      expect(Number(svg.getAttribute('height'))).toBe((view === 'all' ? 28 : 56) + 20)
      // 刻度标签的整个文字框落在 svg 里：浏览器里 micro 的文字框上沿比中线高 9.3（360 宽实测），按 9.5 算；不被裁掉，也不伸到上面的标题里
      const h = Number(svg.getAttribute('height'))
      for (const t of Array.from(svg.querySelectorAll('[data-axis="y"] text'))) {
        const y = Number(t.getAttribute('y'))
        expect(y - 9.5).toBeGreaterThanOrEqual(0)
        expect(y + 9.5).toBeLessThanOrEqual(h)
      }
      // 标题在 svg 外面、排在 svg 前面
      const title = screen.getByTestId(`paper-dd-${k}-title`)
      expect(title.contains(svg)).toBe(false)
      expect(title.compareDocumentPosition(svg) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
      // 单档时窄带里再画对照回撤的同色虚线；全部时没有
      expect(svg.querySelectorAll(`[data-dd-control="${k}"]`)).toHaveLength(view === 'all' ? 0 : 1)
    }
    const vals = ks.flatMap((k) => [...d.series.tiers[k].account_dd_pct, ...(view === 'all' ? [] : d.series.tiers[k].control_dd_pct)])
    expect(-Math.min(...vals)).toBeCloseTo(deepest, 2)
    if (bound === null) {
      // 没有回撤：一条平线，贴着 0
      const path = screen.getByTestId(`paper-dd-${view}-svg`).querySelector('[data-dd-line]')!.getAttribute('d')!
      const ys = Array.from(path.matchAll(/[ML][\d.]+,([\d.]+)/g)).map((m) => Number(m[1]))
      expect(new Set(ys).size).toBe(1)
    } else expect(deepest / Math.abs(Number(floor.replace('−', '-').replace('%', '')))).toBeGreaterThanOrEqual(bound)
  })
})

describe('12.3：其他验收', () => {
  it('G1：全部时账户线 3 条、对照线 3 条（虚线）、满仓指数线 1 条；对照线的颜色类和同档账户线相同', () => {
    show(withPaper(sample('short')))
    const svg = navSvg()
    const paths = Array.from(svg.querySelectorAll('path[data-series]'))
    const of = (pre: string) => paths.filter((p) => p.getAttribute('data-series')!.startsWith(pre))
    expect(of('acc:')).toHaveLength(3)
    expect(of('ctl:')).toHaveLength(3)
    expect(of('fi:')).toHaveLength(1)
    for (const c of of('ctl:')) expect(c.getAttribute('stroke-dasharray')).toBe('5 4')
    for (const k of TIERS) {
      const a = svg.querySelector(`[data-series="acc:${k}"]`)!.getAttribute('class')
      expect(svg.querySelector(`[data-series="ctl:${k}"]`)!.getAttribute('class')).toBe(a)
      expect(svg.querySelector(`[data-series="acc:${k}"]`)!.getAttribute('stroke-width')).toBe('2')
    }
    expect(of('fi:')[0].getAttribute('class')).toContain('stroke-s-neutral')
    // P3-36：面积只对声明了 area 的系列画；净值图一条也没有声明，所以没有面积元素
    expect(svg.querySelectorAll('[data-area]')).toHaveLength(0)
    expect(of('fi:')[0].getAttribute('stroke-width')).toBe('1')
  })

  it('G2：净值区只有一组 y 刻度；窄带数等于可见档数，每条只有两个刻度、在左边距里；x 刻度只在最后一条窄带下面', () => {
    show(withPaper(sample('short')))
    expect(navSvg().querySelectorAll('[data-axis="y"]')).toHaveLength(1)
    expect(navSvg().querySelectorAll('[data-axis="x"]')).toHaveLength(0)
    for (const k of TIERS) {
      const t = Array.from(screen.getByTestId(`paper-dd-${k}-svg`).querySelectorAll('[data-axis="y"] text'))
      expect(t).toHaveLength(2)
      for (const e of t) expect(Number(e.getAttribute('x'))).toBeLessThan(PAD.left)
    }
    expect(Array.from(screen.getByTestId('paper-dd-x').querySelectorAll('text')).map((t) => t.textContent)).toEqual(['10-28', '10-30', '11-04', '11-06'])
    pick('paper_b')
    expect(screen.getByTestId('paper-dd').querySelectorAll('[data-dd-area]')).toHaveLength(1)
  })

  it('G3：1.0 基准线存在，y 坐标等于刻度 1.00 的位置，类名和网格线不同', () => {
    show(withPaper(sample('short')))
    const svg = navSvg()
    const base = svg.querySelector('[data-baseline]')!
    const one = Array.from(svg.querySelectorAll('[data-axis="y"] text')).find((t) => t.textContent === '1.00')!
    expect(Number(base.getAttribute('y1'))).toBeCloseTo(Number(one.getAttribute('y')), 6)
    const grid = svg.querySelector('[data-grid]')!
    expect(base.getAttribute('class')).toContain('stroke-axis')
    expect(base.getAttribute('class')).not.toBe(grid.getAttribute('class'))
  })

  it.each(['short', 'long'])('G4（%s）：读数里各档账户的最新值减 1，和对比表“账户收益”相差小于 0.01 个百分点', (name) => {
    const d = sample(name as 'short')
    show(withPaper(d))
    for (const k of TIERS) {
      const latest = Number(screen.getByTestId(`paper-chart-readout-acc:${k}`).textContent)
      expect(Math.abs(latest - 1 - d.tiers[k].account_ret)).toBeLessThan(0.0001)
      const cell = screen.getByTestId('paper-table').querySelector(`[data-row="账户收益"] [data-tier="${k}"]`)!.textContent!
      const pct = Number(cell.replace('−', '-').replace('+', '').replace('%', '')) / 100
      expect(Math.abs(latest - 1 - pct)).toBeLessThan(0.0001)
    }
  })

  it('G5：切到一档后一档的线仍是 s1；切回全部，各档颜色不变', () => {
    show(withPaper(sample('short')))
    const color = (k: string) => navSvg().querySelector(`[data-series="acc:${k}"]`)!.getAttribute('class')
    pick('paper_a')
    expect(screen.getByTestId('paper-nav').dataset.view).toBe('paper_a')
    expect(color('paper_a')).toContain('stroke-s1')
    expect(navSvg().querySelector('[data-series="acc:paper_b"]')).toBeNull()
    pick('all')
    expect([color('paper_a'), color('paper_b'), color('paper_c')].map((c) => c!.match(/stroke-s\d/)![0])).toEqual(['stroke-s1', 'stroke-s2', 'stroke-s3'])
    const seg = within(screen.getByTestId('paper-nav-seg')).getAllByRole('button')
    expect(seg.map((b) => [b.textContent, b.getAttribute('aria-pressed')])).toEqual([
      ['全部', 'true'],
      ['一档', 'false'],
      ['二档', 'false'],
      ['三档', 'false'],
    ])
    for (const b of seg) expect(b.className).toContain('min-h-11')
  })

  it('G10：查看数字的行数等于点数；全部列日期、三档账户和满仓指数，单档列日期、账户、对照、满仓指数、回撤；最新的在上', () => {
    const d = sample('long')
    show(withPaper(d))
    const table = () => screen.getByTestId('paper-chart-numbers')
    const head = () => Array.from(table().querySelectorAll('thead th')).map((t) => t.textContent)
    expect(table().querySelectorAll('tbody tr')).toHaveLength(d.series.dates.length)
    expect(head()).toEqual(['日期', '一档', '二档', '三档', '满仓沪深 300'])
    expect(table().querySelector('tbody tr td')!.textContent).toBe('11-06')
    pick('paper_b')
    expect(head()).toEqual(['日期', '账户', '对照', '满仓沪深 300', '回撤'])
    expect(table().querySelectorAll('tbody tr')).toHaveLength(256)
    pick('paper_c')
    // 三档没有满仓指数（没有成交）：这一列不出现
    expect(head()).toEqual(['日期', '账户', '对照', '回撤'])
  })

  it('读数：表头账户、对照、回撤；每档一行，回撤带 %；满仓指数一行用短名；读数是序列里的数，四位小数', () => {
    const d = sample('short')
    show(withPaper(d))
    expect(Array.from(screen.getByTestId('paper-chart-readout-head').children).map((c) => c.textContent)).toEqual(['', '账户', '对照', '回撤'])
    expect(screen.getByTestId('paper-chart-readout-acc:paper_b').textContent).toBe('0.9000')
    expect(screen.getByTestId('paper-chart-readout-ctl:paper_b').textContent).toBe('1.0083')
    expect(screen.getByTestId('paper-chart-readout-dd:paper_b').textContent).toBe('−11.76%')
    expect(screen.getByTestId('paper-chart-readout-row-fi').textContent).toBe('满仓沪深 3001.0104')
    // 三档没有满仓指数：读数里只有一行满仓指数（一档、二档相等）
    expect(screen.queryByTestId('paper-chart-readout-row-fi-paper_c')).toBeNull()
  })

  it('G12：喂一份长度不一致的 series：不画图，显示说明，页面不进失败态，对比表照常', () => {
    const d = sample('short')
    d.series.tiers.paper_a.account.pop()
    show(withPaper(d))
    expect(screen.getByTestId('paper').dataset.view).toBe('ok')
    expect(screen.queryByTestId('paper-nav')).toBeNull()
    expect(screen.getByTestId('paper-series-note').textContent).toBe(d.series_note)
    expect(screen.getByTestId('paper-compare')).toBeTruthy()
  })

  it('没有 series 键的旧文件：没有净值卡，也没有说明那一行，对比表照常', () => {
    const d = sample('short')
    delete d.series
    delete d.series_note
    show(withPaper(d))
    expect(screen.queryByTestId('paper-nav')).toBeNull()
    expect(screen.queryByTestId('paper-series-note')).toBeNull()
    expect(screen.getByTestId('paper-compare')).toBeTruthy()
  })

  it('满仓指数不相等（由合成样例改出：二档第 4 点加 0.001）：全部只画默认那档的一条、名字带“（一档口径）”，读数逐档列值', () => {
    const d = sample('short')
    d.series.tiers.paper_b.full_index[3] = Math.round((d.series.tiers.paper_b.full_index[3] + 0.001) * 10000) / 10000
    show(withPaper(d))
    const fi = Array.from(navSvg().querySelectorAll('path[data-series^="fi:"]'))
    expect(fi.map((p) => p.getAttribute('data-series'))).toEqual(['fi:paper_a'])
    expect(screen.getByTestId('paper-chart-readout-row-fi-paper_a').textContent).toContain('满仓沪深 300（一档口径）')
    expect(screen.getByTestId('paper-chart-readout-row-fi-paper_b').textContent).toContain('满仓沪深 300（二档口径）')
    expect(screen.getByTestId('paper-chart-readout-fi:paper_a').textContent).toBe('1.0104')
    expect(screen.queryByTestId('paper-chart-readout-row-fi')).toBeNull()
    // 单档：画这一档自己的，名字是短名
    pick('paper_b')
    expect(Array.from(navSvg().querySelectorAll('path[data-series^="fi:"]')).map((p) => p.getAttribute('data-series'))).toEqual(['fi:paper_b'])
    expect(screen.getByTestId('paper-chart-readout-row-fi').textContent).toContain('满仓沪深 300')
  })

  it('标题右侧：没有抽点写区间和起点；抽点写“最多每 N 个交易日一个点”；完整名字在页头 ⓘ 里', () => {
    show(withPaper(sample('short')))
    expect(screen.getByTestId('paper-nav-range').textContent).toBe('10-28 至 11-06 · 起点 1.00')
    fireEvent.click(screen.getByTestId('paper-info'))
    expect(within(screen.getByRole('dialog')).getByTestId('paper-info-index').textContent).toBe('满仓指数是满仓沪深 300（首笔成交日开盘买入，扣佣金和滑点；价格指数，不含分红）。')
    // 一个弹层不超过 4 段（规格 3.6）：完整名字并进最后一段
    expect(screen.getByRole('dialog').querySelectorAll('p')).toHaveLength(4)
    document.body.innerHTML = ''
    show(withPaper(sample('long')))
    expect(screen.getByTestId('paper-nav-range').textContent).toBe('最多每 2 个交易日一个点')
  })

  it('同步时：净值卡整体 opacity-50，数据不变；不同步时没有', () => {
    const b = withPaper(sample('short'))
    const { unmount } = show(b, { syncing: true })
    expect(screen.getByTestId('paper-nav').className).toContain('opacity-50')
    const during = screen.getByTestId('paper-chart-readout').textContent
    unmount()
    show(b, { syncing: false })
    expect(screen.getByTestId('paper-nav').className).not.toContain('opacity-50')
    expect(screen.getByTestId('paper-chart-readout').textContent).toBe(during)
  })
})

describe('D24：纸面页的横轴按交易日序号排', () => {
  it('长样例在覆盖它的日历上：相邻两点的横向距离和相隔的交易日数成正比；extra_points 那两天间距更小；周末不占位；窄带同样', () => {
    const d = sample('long')
    show(longCalendar(withPaper(d)))
    const days = exampleDays('2025-01-01', '2027-12-31')
    const ord = (s: string) => days.indexOf(s)
    const dates: string[] = d.series.dates
    const x = xs(navSvg())
    const unit = (x[x.length - 1] - x[0]) / (ord(dates[dates.length - 1]) - ord(dates[0]))
    for (let i = 1; i < dates.length; i++) expect(x[i] - x[i - 1]).toBeCloseTo(unit * (ord(dates[i]) - ord(dates[i - 1])), 1)
    // 抽点：前面每隔 2 个交易日一个点，末尾多留的两天各隔 1 个
    const gaps = dates.slice(1).map((s, i) => ord(s) - ord(dates[i]))
    expect(gaps.slice(-2)).toEqual([1, 1])
    expect(x[x.length - 1] - x[x.length - 2]).toBeLessThan(x[1] - x[0])
    // 10-30（周五）到 11-02（周一）只隔 1 个交易日：周末不占位
    const i = dates.indexOf('2026-11-02')
    expect(dates[i - 1]).toBe('2026-10-30')
    expect(ord(dates[i]) - ord(dates[i - 1])).toBe(1)
    expect(x[i] - x[i - 1]).toBeCloseTo(unit, 1)
    expect(xs(screen.getByTestId('paper-dd-paper_a-svg'))).toEqual(x)
  })

  // 日历文件整个缺失时页面本身是"状态不明"（原有行为，不显示内容），图画不出来；那条退回路径由 chart22 的 tradingOrdinals(null) 测
  it('有日期不在日历里时退回等距：示例日历从 2026-08-17 起盖不住长样例；或者日历里正好少了序列里的一天', () => {
    const equal = (x: number[]) => {
      const step = (x[x.length - 1] - x[0]) / (x.length - 1)
      return x.every((v, i) => Math.abs(v - (x[0] + step * i)) < 0.02)
    }
    // 预登记 28：样例换成 S1 定稿导出后自带 td；这条测的是没有 td 时的退回，先去掉
    const noTd = () => { const s = sample('long'); delete s.series.td; return s }
    show(withPaper(noTd()))
    expect(equal(xs(navSvg()))).toBe(true)
    document.body.innerHTML = ''
    const d = noTd()
    const gone = d.series.dates[100]
    show(patchFile(longCalendar(withPaper(d)), CAL, (c) => {
      ;(c.data as J).days = (c.data as J).days.filter((x: string) => x !== gone)
    }))
    expect(equal(xs(navSvg()))).toBe(true)
    expect(equal(xs(screen.getByTestId('paper-dd-paper_a-svg')))).toBe(true)
  })
})

describe('P3-17：校验放行、页面自己兜住的形状（纸面图）', () => {
  const empty = (d: J, n: number) => {
    d.series.dates = d.series.dates.slice(0, n)
    d.series.n_points = n
    for (const k of TIERS) for (const f of ['account', 'control', 'account_dd_pct', 'control_dd_pct', 'full_index']) if (d.series.tiers[k][f]) d.series.tiers[k][f] = d.series.tiers[k][f].slice(0, n)
    return d
  }
  it.each([0, 1])('P3-17：%i 个点：不画净值卡，显示说明；没有说明时显示“净值点不够两个，暂不画图”；对比表照常', (n) => {
    show(withPaper(empty(sample('short'), n)))
    expect(screen.queryByTestId('paper-nav')).toBeNull()
    expect(document.querySelector('svg[role="img"]')).toBeNull()
    expect(screen.getByTestId('paper-series-note').textContent).toBe(S1.paper_short.series_note)
    expect(screen.getByTestId('paper-compare')).toBeTruthy()
    document.body.innerHTML = ''
    const d = empty(sample('short'), n)
    d.series_note = null
    show(withPaper(d))
    expect(screen.getByTestId('paper-series-note').textContent).toBe('净值点不够两个，暂不画图')
  })

  it('P3-17：tiers 是空对象：不画，显示说明；没有说明时显示“暂不画图”', () => {
    const d = sample('short')
    d.series.tiers = {}
    d.series_note = null
    show(withPaper(d))
    expect(screen.queryByTestId('paper-nav')).toBeNull()
    expect(screen.getByTestId('paper-series-note').textContent).toBe('这份序列里没有可画的档位，暂不画图')
  })

  it('P3-17：档名不是 paper_a/b/c：多出来的 paper_x 不画、不进读数和查看数字，三档照常', () => {
    const d = sample('short')
    d.series.tiers.paper_x = clone(d.series.tiers.paper_a)
    show(withPaper(d))
    expect(navSvg().querySelector('[data-series$="paper_x"]')).toBeNull()
    expect(screen.queryByTestId('paper-chart-readout-row-paper_x')).toBeNull()
    expect(screen.queryByTestId('paper-dd-paper_x')).toBeNull()
    expect(within(screen.getByTestId('paper-nav-seg')).getAllByRole('button').map((b) => b.textContent)).toEqual(['全部', '一档', '二档', '三档'])
    expect(navSvg().querySelectorAll('path[data-series^="acc:"]')).toHaveLength(3)
  })

  it('P3-17：只有 paper_b：分段只有“全部”和“二档”，满仓指数的默认档是二档', () => {
    const d = sample('short')
    d.series.tiers = { paper_b: d.series.tiers.paper_b, paper_q: d.series.tiers.paper_a }
    show(withPaper(d))
    expect(within(screen.getByTestId('paper-nav-seg')).getAllByRole('button').map((b) => b.textContent)).toEqual(['全部', '二档'])
    expect(Array.from(navSvg().querySelectorAll('path[data-series^="fi:"]')).map((p) => p.getAttribute('data-series'))).toEqual(['fi:paper_b'])
    expect(screen.getByTestId('paper-dd').querySelectorAll('[data-dd-area]')).toHaveLength(1)
  })

  it('P3-17：格式对但不存在的日期（2026-11-31）：标签按原字符串写“11-31”，不在日历里，退回等距', () => {
    const d = sample('short')
    d.series.dates[7] = '2026-11-31'
    d.series.end = '2026-11-31'
    show(withPaper(d))
    expect(Array.from(screen.getByTestId('paper-dd-x').querySelectorAll('text')).map((t) => t.textContent).pop()).toBe('11-31')
    expect(screen.getByTestId('paper-chart-readout-date').textContent).toBe('11-31 · 最新')
    expect(screen.getByTestId('paper-nav-range').textContent).toBe('10-28 至 11-31 · 起点 1.00')
    const x = xs(navSvg())
    const step = (x[7] - x[0]) / 7
    expect(x.every((v, i) => Math.abs(v - (x[0] + step * i)) < 0.02)).toBe(true)
  })
})

describe('P3-22：满仓指数的短名', () => {
  it('第一个全角“（”之前的部分，去掉首尾空白；没有“（”用全名；没有名字叫“满仓指数”', () => {
    expect(shortName('满仓沪深 300（首笔成交日开盘买入，扣佣金和滑点；价格指数，不含分红）')).toBe('满仓沪深 300')
    expect(shortName('满仓中证 500')).toBe('满仓中证 500')
    expect(shortName('  满仓沪深 300 （说明）')).toBe('满仓沪深 300')
    expect(shortName('（只有括号）')).toBe('（只有括号）')
    expect(shortName(null)).toBe('满仓指数')
  })
  it('没有括号的名字：读数里就用全名', () => {
    const d = sample('short')
    d.series.full_index_name = '满仓中证 500'
    show(withPaper(d))
    expect(screen.getByTestId('paper-chart-readout-row-fi').textContent).toBe('满仓中证 5001.0104')
  })
})

describe('主控 D25：对比表的“满仓沪深 300”一行', () => {
  const rowCells = () => {
    const tr = screen.getByTestId('paper-table').querySelector('[data-row="满仓沪深 300"]')
    return tr ? Array.from(tr.querySelectorAll('td[data-tier]')).map((c) => c.textContent) : null
  }
  const rows = () => Array.from(screen.getByTestId('paper-table').querySelectorAll('tbody tr')).map((r) => r.getAttribute('data-row'))
  it('短样例：一档、二档 +1.04%，三档“—”；行在“对照收益”下面', () => {
    show(withPaper(sample('short')))
    expect(rowCells()).toEqual(['+1.04%', '+1.04%', '—'])
    expect(rows().slice(0, 3)).toEqual(['账户收益', '对照收益', '满仓沪深 300'])
    expect(rows()).toHaveLength(7)
  })
  it('旧文件（没有这个键）：没有这一行，表是 6 行；三档都是 null：同样没有', () => {
    const d = sample('short')
    for (const k of TIERS) delete d.tiers[k].full_hs300_ret
    show(withPaper(d))
    expect(rowCells()).toBeNull()
    expect(rows()).toHaveLength(6)
    document.body.innerHTML = ''
    const n = sample('short')
    for (const k of TIERS) n.tiers[k].full_hs300_ret = null
    show(withPaper(n))
    expect(rowCells()).toBeNull()
  })
  it('值不合规（大于 99）：整份纸面文件校验失败，页面进失败态，不显示表', () => {
    const d = sample('short')
    d.tiers.paper_a.full_hs300_ret = 100
    show(withPaper(d))
    expect(screen.getByTestId('paper').dataset.view).not.toBe('ok')
    expect(screen.queryByTestId('paper-table')).toBeNull()
  })
})

describe('主控 D26：横轴先用序列块自带的 td，再用日历，再退回等距', () => {
  /** 日历盖不住序列：从示例日历里去掉样例的 8 个日期（日历本身仍可用，页面照常显示） */
  const emptyCalendar = (b: Bundle) =>
    patchFile(b, CAL, (d) => {
      const drop = new Set<string>(S1.paper_short.series.dates)
      ;(d.data as J).days = ((d.data as J).days as string[]).filter((x) => !drop.has(x))
    })
  const gaps = () => {
    const x = xs(navSvg())
    return x.slice(1).map((v, i) => v - x[i])
  }
  it('日历盖不住，但 td 合规：间距按 td 排，回撤窄带同样', () => {
    const d = sample('short')
    d.series.td = [0, 1, 2, 3, 4, 5, 6, 10] // 手工加的合成 td：最后一点隔 4 个交易日
    show(emptyCalendar(withPaper(d)))
    const g = gaps()
    const unit = g[0]
    expect(g.slice(0, 6).every((v) => Math.abs(v - unit) < 0.02)).toBe(true)
    expect(g[6]).toBeCloseTo(unit * 4, 1)
    expect(xs(screen.getByTestId('paper-dd-paper_a-svg'))).toEqual(xs(navSvg()))
  })
  it('td 和日历给的间距不同：以 td 为准', () => {
    const d = sample('short')
    d.series.td = [0, 2, 4, 6, 8, 10, 12, 14]
    show(withPaper(d)) // 示例日历里这 8 天是连续的交易日（间距都一样）
    const g = gaps()
    expect(g.every((v) => Math.abs(v - g[0]) < 0.02)).toBe(true)
    // 再给一个不等距的 td，确认确实在用 td 而不是日历
    document.body.innerHTML = ''
    d.series.td = [0, 1, 2, 3, 4, 5, 6, 20]
    show(withPaper(d))
    const h = gaps()
    expect(h[6]).toBeCloseTo(h[0] * 14, 0)
  })
  it('td 不合规：丢掉 td，退回日历（这里日历给的是等距）；日历也盖不住时退回下标等距', () => {
    const d = sample('short')
    d.series.td = [1, 2, 3, 4, 5, 6, 7, 30]
    show(withPaper(d))
    let g = gaps()
    expect(g.every((v) => Math.abs(v - g[0]) < 0.02)).toBe(true)
    document.body.innerHTML = ''
    show(emptyCalendar(withPaper(d)))
    g = gaps()
    expect(g.every((v) => Math.abs(v - g[0]) < 0.02)).toBe(true)
  })
})

describe('复核 480c82f 的 P3-24、P3-25、P3-26', () => {
  it('P3-24：读数里的名字不截断（窄屏换行，最多两行）', () => {
    show(withPaper(sample('short')))
    const names = Array.from(screen.getByTestId('paper-chart-readout').querySelectorAll('[data-readout-name]'))
    expect(names.length).toBeGreaterThanOrEqual(4)
    for (const n of names) {
      expect(n.className).not.toContain('truncate')
      expect(n.className).toContain('break-words')
      expect(n.className).toContain('line-clamp-2')
    }
    expect(names.map((n) => n.textContent)).toContain('满仓沪深 300')
  })

  it('P3-25：画了图就不再显示说明那一行（样例本身有 series_note）', () => {
    const d = sample('short')
    expect(typeof d.series_note).toBe('string')
    show(withPaper(d))
    expect(screen.getByTestId('paper-nav')).toBeTruthy()
    expect(screen.queryByTestId('paper-series-note')).toBeNull()
  })

  it('P3-25：页面上窄带跟着净值图的十字线（同一个下标、同一个横坐标）', () => {
    show(withPaper(sample('short')))
    const x = xs(navSvg())
    for (const k of TIERS) expect(screen.queryByTestId(`paper-dd-${k}-crosshair`)).toBeNull()
    fireEvent.pointerDown(screen.getByTestId('paper-chart-plot'), { clientX: x[2] })
    expect(Number(screen.getByTestId('paper-chart-crosshair').getAttribute('x1'))).toBeCloseTo(x[2], 1)
    for (const k of TIERS) expect(Number(screen.getByTestId(`paper-dd-${k}-crosshair`).getAttribute('x1'))).toBeCloseTo(x[2], 1)
    // 反过来：在窄带上按，净值图的十字线和读数跟着走
    fireEvent.pointerDown(screen.getByTestId('paper-dd-paper_b-plot'), { clientX: x[5] })
    expect(Number(screen.getByTestId('paper-chart-crosshair').getAttribute('x1'))).toBeCloseTo(x[5], 1)
    expect(screen.getByTestId('paper-chart-readout-date').textContent).toContain('11-04')
  })

  it('P3-25：页面上每块窄带面积的填充不透明度是 0.14（字面量，不拿常量比）', () => {
    show(withPaper(sample('short')))
    const areas = Array.from(screen.getByTestId('paper-dd').querySelectorAll('[data-dd-area]'))
    expect(areas).toHaveLength(3)
    for (const a of areas) expect(a.getAttribute('fill-opacity')).toBe('0.14')
  })

  it('P3-26：三档的满仓指数都是 null：全部视图写一句为什么，没有满仓指数线；有一档不是 null 时没有这句', () => {
    const d = sample('short')
    for (const k of TIERS) d.series.tiers[k].full_index = null
    show(withPaper(d))
    expect(screen.getByTestId('paper-nav-index-note').textContent).toBe('三档都还没有成交，没有满仓指数线')
    expect(navSvg().querySelector('path[data-series^="fi:"]')).toBeNull()
    pick('paper_a')
    expect(screen.queryByTestId('paper-nav-index-note')).toBeNull()
    document.body.innerHTML = ''
    show(withPaper(sample('short')))
    expect(screen.queryByTestId('paper-nav-index-note')).toBeNull()
  })
})
