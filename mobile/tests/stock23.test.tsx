import { act, fireEvent, render, screen } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { HOLD_MS } from '../src/components/linechart'
import { pctText, shapeOf, tickPct } from '../src/components/stockchart'
import type { Bundle } from '../src/data/snapshot'
import { stockFileOf } from '../src/data/stocks'
import { EXAMPLE } from '../src/fixtures'
import { exampleDays, patchFile } from '../src/fixtures/build'
import { exCode } from '../src/fixtures/codes'
import { StockDetail } from '../src/pages/StockDetail'
import { ExampleMode } from '../src/components/stock'
import { NOW_OK, ONLINE, P, ZONE, clockOf } from './helpers'

// 设计第二轮 · 批次 2.3：个股涨跌幅图（规格 5.3；预登记第 18 节）。
// 样例是 S1 导出代码在合成世界里导出的三只票（tests/data/s1_synth），改出来的样例在用例里写明怎么改的。不是任何真实行情。

const root = join(__dirname, '..')
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type J = any
const S1 = JSON.parse(readFileSync(join(root, 'tests', 'data', 's1_synth', 's1_blocks.json'), 'utf8')) as { stocks: Record<string, { prices: J; prices_note: string }> }
const clone = <T,>(x: T): T => JSON.parse(JSON.stringify(x)) as T
const T = exCode(50)
const FILE = `${P}/research/${stockFileOf(T)}`
const CAL = `${P}/judge/calendar.json`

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

const sample = (code: string) => clone(S1.stocks[code].prices)
/** 个股详情文件的 prices 换成这一块（prices_note 换成导出的原话） */
function withPrices(prices: J, b: Bundle = EXAMPLE.OK): Bundle {
  return patchFile(b, FILE, (d) => {
    ;(d.data as J).prices = prices
    ;(d.data as J).prices_note = S1.stocks['688000.SH'].prices_note
  })
}
const show = (b: Bundle) => render(<StockDetail bundle={b} clock={clockOf(b, NOW_OK)} sync={ONLINE} localZone={ZONE} ticker={T} onBack={() => undefined} />)
const svg = () => screen.getByTestId('stock-chart-svg')
const yLabels = () => Array.from(svg().querySelectorAll('[data-axis="y"] text')).map((t) => t.textContent)
const xs = () => svg().getAttribute('data-xs')!.split(',').map(Number)
const scaled = (p: J, f: (v: number) => number) => ({ ...p, pct: p.pct.map((v: number) => Math.round(f(v) * 100) / 100) })

describe('18.2：逐图验收数', () => {
  const ROWS: [string, () => J, string[], number, number][] = [
    ['688000.SH', () => sample('688000.SH'), ['0%', '+5%', '+10%', '+15%', '+20%'], 18.97, 0.9],
    ['300000.SZ（3 天停牌）', () => sample('300000.SZ'), ['0%', '+5%', '+10%', '+15%', '+20%'], 18.97, 0.9],
    ['000000.SZ（complete 为假）', () => sample('000000.SZ'), ['0%', '+5%', '+10%', '+15%', '+20%'], 18.97, 0.9],
    ['改出：688000 每点减 10', () => scaled(sample('688000.SH'), (v) => v - 10), ['−10%', '−5%', '0%', '+5%', '+10%'], 18.97, 0.9],
    ['改出：688000 每点取负', () => scaled(sample('688000.SH'), (v) => -v), ['−20%', '−15%', '−10%', '−5%', '0%'], 18.97, 0.9],
    ['改出：688000 每点乘 0.08', () => scaled(sample('688000.SH'), (v) => v * 0.08), ['0%', '+1%', '+2%', '+3%'], 1.52, 0.5],
  ]
  it.each(ROWS)('%s', (_, make, labels, span, bound) => {
    const p = make()
    show(withPrices(p))
    expect(yLabels()).toEqual(labels)
    expect(svg().getAttribute('data-tick-check')).toBe('ok')
    expect(svg().getAttribute('data-tick-path')).toBe('full')
    const v = [...p.pct, 0]
    const dataSpan = Math.max(...v) - Math.min(...v)
    expect(dataSpan).toBeCloseTo(span, 2)
    const n = (s: string) => Number(s.replace('−', '-').replace('+', '').replace('%', ''))
    expect(dataSpan / (n(labels[labels.length - 1]) - n(labels[0]))).toBeGreaterThanOrEqual(bound)
  })
})

describe('18.3：其他验收', () => {
  it('S1 标题：60 个点“相对 60 个交易日前”，57 个点“相对 57 个交易日前”；卡里没有“价格”“收盘价”“走势”', () => {
    show(withPrices(sample('688000.SH')))
    expect(screen.getByTestId('stock-prices-title').textContent).toBe('涨跌幅（相对 60 个交易日前）')
    expect(screen.getByTestId('stock-prices').textContent).not.toMatch(/价格|收盘价|走势/)
    document.body.innerHTML = ''
    show(withPrices(sample('300000.SZ')))
    expect(screen.getByTestId('stock-prices-title').textContent).toBe('涨跌幅（相对 57 个交易日前）')
  })

  it('S2 读数：最新一天、带符号的涨跌幅、当天在名单上；complete 为假时写“截至”', () => {
    show(withPrices(sample('688000.SH')))
    expect(screen.getByTestId('stock-prices-date').textContent).toBe('11-06 周五 · 最新')
    expect(screen.getByTestId('stock-prices-value').textContent).toBe('+15.19%')
    expect(screen.getByTestId('stock-prices-value').className).toContain('text-ink')
    expect(screen.getByTestId('stock-prices-on').textContent).toBe('当天在名单上：盘前候选')
    document.body.innerHTML = ''
    show(withPrices(sample('000000.SZ')))
    expect(screen.getByTestId('stock-prices-date').textContent).toBe('11-05 周四 · 截至 11-05')
    expect(screen.getByTestId('stock-prices-date').textContent).not.toContain('最新')
    // 这天不在任何名单上：第二行留空（占住高度）
    expect(screen.getByTestId('stock-prices-on').textContent!.trim()).toBe('')
    expect(screen.getByTestId('stock-prices-on').className).toContain('min-h-')
  })

  it('S3 标记：688000 三个（菱形、方形、圆），图例三项；000000 的标记日期不在 dates 里：不画、没有图例，查看数字里有那一天', () => {
    show(withPrices(sample('688000.SH')))
    const marks = Array.from(svg().querySelectorAll('[data-mark]')).map((m) => [m.getAttribute('data-date'), m.getAttribute('data-mark')])
    expect(marks).toEqual([
      ['2026-08-17', 'diamond'],
      ['2026-11-05', 'square'],
      ['2026-11-06', 'circle'],
    ])
    for (const m of Array.from(svg().querySelectorAll('[data-mark]'))) {
      expect(m.getAttribute('class')).toContain('fill-ink')
      expect(m.getAttribute('class')).toContain('stroke-surface')
      expect(m.getAttribute('stroke-width')).toBe('2')
    }
    expect(screen.getByTestId('stock-prices-legend').textContent).toBe('● 盘前候选 ■ 纸面委托 ◆ 大脑标记')
    document.body.innerHTML = ''
    show(withPrices(sample('000000.SZ')))
    expect(svg().querySelectorAll('[data-mark]')).toHaveLength(0)
    expect(screen.queryByTestId('stock-prices-legend')).toBeNull()
    const rows = Array.from(screen.getByTestId('stock-prices-numbers').querySelectorAll('tbody tr')).map((r) => Array.from(r.children).map((c) => c.textContent))
    expect(rows[0]).toEqual(['11-06', '—', '纸面委托'])
    expect(rows[1][0]).toBe('11-05')
  })

  it('S4 sections 有重复（改出：08-17 的段写成 brain、brain）：照大脑画，读数只写一次', () => {
    const p = sample('688000.SH')
    p.marks[0].sections = ['brain', 'brain']
    show(withPrices(p))
    expect(svg().querySelector('[data-date="2026-08-17"]')!.getAttribute('data-mark')).toBe('diamond')
    const x0 = xs()[0]
    fireEvent.pointerDown(screen.getByTestId('stock-chart-plot'), { clientX: x0 })
    expect(screen.getByTestId('stock-prices-on').textContent).toBe('当天在名单上：大脑标记')
    expect(shapeOf(['premarket'])).toBe('circle')
    expect(shapeOf(['premarket', 'paper_orders', 'brain'])).toBe('diamond')
  })

  it('S5 through 和最后一天不一致（改出：through 改成 11-09）：多一行“行情截至 11-09”；一致时没有', () => {
    const p = sample('688000.SH')
    p.through = '2026-11-09'
    show(withPrices(p))
    expect(screen.getByTestId('stock-prices-through').textContent).toBe('行情截至 11-09')
    expect(screen.getByTestId('stock-prices-through').className).toContain('text-t5')
    document.body.innerHTML = ''
    show(withPrices(sample('688000.SH')))
    expect(screen.queryByTestId('stock-prices-through')).toBeNull()
  })

  it('S6 横轴：300000 在示例日历上按交易日序号排，停牌那几天占位；折线只有一段', () => {
    const p = sample('300000.SZ')
    show(withPrices(p))
    const days = exampleDays()
    const ord = p.dates.map((d: string) => days.indexOf(d))
    expect(ord.every((o: number) => o >= 0)).toBe(true)
    const gaps = ord.slice(1).map((o: number, i: number) => o - ord[i])
    expect(Math.max(...gaps)).toBeGreaterThan(1) // 有停牌
    const x = xs()
    const unit = (x[x.length - 1] - x[0]) / (ord[ord.length - 1] - ord[0])
    for (let i = 1; i < x.length; i++) expect(x[i] - x[i - 1]).toBeCloseTo(unit * gaps[i - 1], 1)
    const d = svg().querySelector('path[data-series="pct"]')!.getAttribute('d')!
    expect(d.match(/M/g)).toHaveLength(1)
  })

  it('S6 横轴：带合规 td 时按 td 排；td 不合规退回日历；日历盖不住时退回等距', () => {
    const p = sample('688000.SH')
    const n = p.dates.length
    p.td = Array.from({ length: n }, (_, i) => (i < n - 1 ? i : i + 9)) // 手工加的合成 td：最后一点隔 10 个交易日
    show(withPrices(p))
    let x = xs()
    expect(x[n - 1] - x[n - 2]).toBeCloseTo((x[1] - x[0]) * 10, 0)
    document.body.innerHTML = ''
    p.td = p.td.map((v: number) => v + 1) // 不从 0 起：丢掉，退回日历（示例日历里这 60 天连续，等距）
    show(withPrices(p))
    x = xs()
    const eq = (a: number[]) => a.every((v, i) => i === 0 || Math.abs(v - a[i - 1] - (a[1] - a[0])) < 0.02)
    expect(eq(x)).toBe(true)
    document.body.innerHTML = ''
    // 日历盖不住（去掉这只票的日期）、td 也不合规：退回下标等距
    const q = sample('300000.SZ')
    delete q.td // 预登记 28：样例换成 S1 定稿导出后自带合规 td；这里测的是没有可用 td 的退回
    const b = patchFile(withPrices(q), CAL, (c) => {
      const drop = new Set<string>(q.dates)
      ;(c.data as J).days = ((c.data as J).days as string[]).filter((s) => !drop.has(s))
    })
    show(b)
    expect(eq(xs())).toBe(true)
  })

  it('S7 面积和 0 线：面积 fill-opacity 是字面量 0.1、fill-s1；0 线 stroke-axis；折线 s1 2px', () => {
    show(withPrices(sample('688000.SH')))
    const area = svg().querySelector('[data-area="pct"]')!
    expect(area.getAttribute('fill-opacity')).toBe('0.1')
    expect(area.getAttribute('class')).toContain('fill-s1')
    expect(svg().querySelector('[data-baseline]')!.getAttribute('class')).toContain('stroke-axis')
    const line = svg().querySelector('path[data-series="pct"]')!
    expect(line.getAttribute('class')).toContain('stroke-s1')
    expect(line.getAttribute('stroke-width')).toBe('2')
  })

  it('S8 触摸：按第 10 个点，读数换成那一天、十字线在那里；手指离开 3 秒后回到最新', () => {
    const p = sample('688000.SH')
    show(withPrices(p))
    vi.useFakeTimers()
    const x = xs()
    fireEvent.pointerDown(screen.getByTestId('stock-chart-plot'), { clientX: x[9] })
    fireEvent.pointerUp(screen.getByTestId('stock-chart-plot'), { clientX: x[9] })
    expect(screen.getByTestId('stock-prices-value').textContent).toBe(pctText(p.pct[9]))
    expect(screen.getByTestId('stock-prices-date').textContent).not.toContain('最新')
    expect(Number(screen.getByTestId('stock-chart-crosshair').getAttribute('x1'))).toBeCloseTo(x[9], 1)
    act(() => {
      vi.advanceTimersByTime(HOLD_MS + 10)
    })
    expect(screen.getByTestId('stock-prices-date').textContent).toContain('最新')
    expect(screen.queryByTestId('stock-chart-crosshair')).toBeNull()
  })

  it('S9 查看数字：688000 有 60 行，最新的在上；000000 有 59 + 1 行', () => {
    show(withPrices(sample('688000.SH')))
    const rows = screen.getByTestId('stock-prices-numbers').querySelectorAll('tbody tr')
    expect(rows).toHaveLength(60)
    expect(rows[0].children[0].textContent).toBe('11-06')
    expect(Array.from(screen.getByTestId('stock-prices-numbers').querySelectorAll('thead th')).map((t) => t.textContent)).toEqual(['日期', '涨跌幅', '当天在名单'])
    document.body.innerHTML = ''
    show(withPrices(sample('000000.SZ')))
    expect(screen.getByTestId('stock-prices-numbers').querySelectorAll('tbody tr')).toHaveLength(60)
  })

  it('S10 没有块：prices 为 null、或块校验不过（长度不等），都没有这张卡，页面其余照常', () => {
    show(withPrices(null))
    expect(screen.queryByTestId('stock-prices')).toBeNull()
    expect(screen.getByTestId('sec-why')).toBeTruthy()
    document.body.innerHTML = ''
    const p = sample('688000.SH')
    p.pct.pop()
    show(withPrices(p))
    expect(screen.queryByTestId('stock-prices')).toBeNull()
    expect(screen.getByTestId('sec-why')).toBeTruthy()
  })

  it('S11 读屏：最新、期间最高、最低、几天在名单上', () => {
    show(withPrices(sample('688000.SH')))
    expect(svg().getAttribute('aria-label')).toBe('涨跌幅最新 +15.19%，期间最高 +18.97%，最低 0.00%，3 天在名单上。逐日数字见下方查看数字')
  })

  it('刻度写法：带符号的整数百分比；读数两位小数、负号 U+2212', () => {
    expect([tickPct(-10), tickPct(0), tickPct(5)]).toEqual(['−10%', '0%', '+5%'])
    expect([pctText(-1.5), pctText(0), pctText(15.19)]).toEqual(['−1.50%', '0.00%', '+15.19%'])
  })
})

describe('示例模式（预登记 18.3）', () => {
  const docOf = (t: string) => (JSON.parse(EXAMPLE.OK.files[`${P}/research/${stockFileOf(t)}`]) as { data: J }).data
  it('示例个股文件的 prices、prices_note 是三只样例票的块，按名单顺序轮流用；标记的段名改成这只票所在名单的段（P3-35，日期不动）', () => {
    const order = ['688000.SH', '300000.SZ', '000000.SZ']
    const tickers = [...Array.from({ length: 10 }, (_, k) => exCode(50 + k)), exCode(41), exCode(42)]
    tickers.forEach((t, k) => {
      const d = docOf(t)
      const src = S1.stocks[order[k % 3]].prices
      const section = k < 10 ? 'premarket' : 'brain'
      expect([t, { ...d.prices, marks: undefined }]).toEqual([t, { ...src, marks: undefined }])
      expect([t, d.prices.marks]).toEqual([t, src.marks.map((m: J) => ({ date: m.date, sections: [section] }))])
      expect(d.prices_note).toBe(S1.stocks[order[k % 3]].prices_note)
    })
  })

  it('P3-35：示例 41（大脑标记）图上的标记全是菱形、读数只写“大脑标记”；示例 50（盘前候选）全是圆', () => {
    const shown = (t: string) =>
      render(
        <ExampleMode.Provider value={true}>
          <StockDetail bundle={EXAMPLE.OK} clock={clockOf(EXAMPLE.OK, NOW_OK)} sync={ONLINE} localZone={ZONE} ticker={t} onBack={() => undefined} />
        </ExampleMode.Provider>,
      )
    shown(exCode(41))
    const m41 = Array.from(svg().querySelectorAll('[data-mark]')).map((m) => m.getAttribute('data-mark'))
    expect(m41.length).toBeGreaterThan(0)
    expect(new Set(m41)).toEqual(new Set(['diamond']))
    expect(screen.getByTestId('stock-prices-legend').textContent).toBe('◆ 大脑标记')
    const rowsOn = Array.from(screen.getByTestId('stock-prices-numbers').querySelectorAll('tbody tr')).map((r) => r.children[2].textContent)
    expect(new Set(rowsOn.filter((x) => x !== '—'))).toEqual(new Set(['大脑标记']))
    document.body.innerHTML = ''
    shown(exCode(50))
    const m50 = Array.from(svg().querySelectorAll('[data-mark]')).map((m) => m.getAttribute('data-mark'))
    expect(new Set(m50)).toEqual(new Set(['circle']))
  })
  it('示例模式下涨跌幅卡标题旁有“示例”标签，图照常画；页面上不再有“走势没有导出”', () => {
    render(
      <ExampleMode.Provider value={true}>
        <StockDetail bundle={EXAMPLE.OK} clock={clockOf(EXAMPLE.OK, NOW_OK)} sync={ONLINE} localZone={ZONE} ticker={T} onBack={() => undefined} />
      </ExampleMode.Provider>,
    )
    const card = screen.getByTestId('stock-prices')
    expect(card.querySelector('[data-testid="example-tag"]')!.textContent).toBe('示例')
    expect(svg()).toBeTruthy()
    expect(document.body.textContent).not.toContain('走势没有导出')
  })
})

describe('复核 1d2bbed 的 P3-33、P3-34、P3-37', () => {
  it('P3-33：点图外回到最新（共用钩子 useActiveIndex）', () => {
    show(withPrices(sample('688000.SH')))
    const x = xs()
    fireEvent.pointerDown(screen.getByTestId('stock-chart-plot'), { clientX: x[9] })
    expect(screen.getByTestId('stock-prices-date').textContent).not.toContain('最新')
    fireEvent.pointerDown(screen.getByTestId('sec-why'))
    expect(screen.getByTestId('stock-prices-date').textContent).toContain('最新')
    expect(screen.queryByTestId('stock-chart-crosshair')).toBeNull()
  })

  it('P3-33：再次触摸清掉上一次的定时：按下、松开，2 秒后再按下并保持，再过 2 秒仍是第二次按的那天', () => {
    const p = sample('688000.SH')
    show(withPrices(p))
    vi.useFakeTimers()
    const x = xs()
    const plot = () => screen.getByTestId('stock-chart-plot')
    fireEvent.pointerDown(plot(), { clientX: x[9] })
    fireEvent.pointerUp(plot(), { clientX: x[9] })
    act(() => {
      vi.advanceTimersByTime(2000)
    })
    fireEvent.pointerDown(plot(), { clientX: x[20] })
    act(() => {
      vi.advanceTimersByTime(2000)
    })
    expect(screen.getByTestId('stock-prices-value').textContent).toBe(pctText(p.pct[20]))
    expect(screen.getByTestId('stock-prices-date').textContent).not.toContain('最新')
  })

  it('P3-34：格式对但不存在的日期（改出：最后一天写成 2026-11-31）不配星期，和纸面图一样', () => {
    const p = sample('688000.SH')
    p.dates[p.dates.length - 1] = '2026-11-31'
    p.through = '2026-11-31'
    show(withPrices(p))
    expect(screen.getByTestId('stock-prices-date').textContent).toBe('11-31 · 最新')
  })

  it('P3-37：标记尺寸：菱形 12×12、方形 9×9、圆直径 9', () => {
    show(withPrices(sample('688000.SH')))
    const diamond = svg().querySelector('[data-mark="diamond"]')!
    const nums = (diamond.getAttribute('d')!.match(/-?[\d.]+/g) ?? []).map(Number)
    const xsD = nums.filter((_, i) => i % 2 === 0)
    const ysD = nums.filter((_, i) => i % 2 === 1)
    expect(Math.max(...xsD) - Math.min(...xsD)).toBeCloseTo(12, 6)
    expect(Math.max(...ysD) - Math.min(...ysD)).toBeCloseTo(12, 6)
    const square = svg().querySelector('[data-mark="square"]')!
    expect([square.getAttribute('width'), square.getAttribute('height')]).toEqual(['9', '9'])
    expect(svg().querySelector('[data-mark="circle"]')!.getAttribute('r')).toBe('4.5')
  })
})
