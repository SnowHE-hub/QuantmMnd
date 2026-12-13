import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { HOLD_MS } from '../src/components/linechart'

// C16 擂台页（后端预登记 C16_arena_page.md 第 4 节；D1 事后改动 33）。全部是合成的示例数据（结论原文带“示例”，净值是编的序列）。
import App from '../src/App'
import { ExampleMode } from '../src/components/stock'
import { FIXED_NOTE, plot, vArena } from '../src/data/arena'
import type { Bundle } from '../src/data/snapshot'
import { EXAMPLE } from '../src/fixtures'
import { exampleArena } from '../src/fixtures/b5'
import { env, withFile, type J } from '../src/fixtures/build'
import { Arena } from '../src/pages/Arena'
import { NOW_OK, ONLINE, P, ZONE, clockOf, findAmounts, findForbidden } from './helpers'
import { APP_TIMEOUT } from './timeouts'

const root = join(__dirname, '..')
const OK = EXAMPLE.OK
const GEN = '2026-11-26T03:31:40+08:00'
const settle = () => act(async () => undefined)
const text = () => document.body.textContent ?? ''
const props = (b: Bundle, now = NOW_OK) => ({ bundle: b, clock: clockOf(b, now), sync: ONLINE, localZone: ZONE })
const data = (): any => JSON.parse(JSON.stringify(exampleArena(P)))
const withAr = (f: (d: any) => void, asOf?: string): Bundle => {
  const d = data()
  f(d)
  return withFile(OK, `${P}/judge/arena.json`, JSON.stringify(env('ok', asOf ?? d.data_through, P, GEN, d as J)))
}
const view = () => screen.getByTestId('arena').dataset.view
const before = (a: Element, b: Element) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0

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

beforeEach(() => cleanup())

describe('解析：ar-1 严格', () => {
  it('示例数据过检查', () => {
    expect(vArena(data(), 'data')).toBeNull()
  })
  const bad: [string, (d: any) => void][] = [
    ['多一个键（排行榜）', (d) => (d.leaderboard = [])],
    ['结论少一条', (d) => d.conclusions.pop()],
    ['结论编号乱序', (d) => d.conclusions.reverse()],
    ['档位写回资金档', (d) => (d.conclusions[0].tier = '10 万')],
    ['结论词不在表里', (d) => (d.conclusions[0].status = '第一名')],
    ['原文和说明都空', (d) => ((d.conclusions[0].text = null), (d.conclusions[0].text_note = null))],
    ['原文带金额', (d) => (d.conclusions[0].text = '未检测到正向差异（10 万元）')],
    ['确认性检验条数不是 4', (d) => (d.trials.confirmatory = 3)],
    ['风格按收益重排', (d) => d.curves.reverse()],
    ['曲线带名次', (d) => (d.curves[0].rank = 1)],
    ['首点不是 1', (d) => (d.curves[0].points[0][1] = 1.02)],
    ['日期不递增', (d) => d.curves[0].points.reverse()],
    ['点是原值（不是比值）', (d) => (d.curves[0].points[1][1] = 100523.5)],
    ['不画却没有原因', (d) => (d.curves[3].note = null)],
    ['截止日写法不对', (d) => (d.data_through = '2026/10/14')],
  ]
  for (const [label, f] of bad) {
    it(`拒收：${label}`, () => {
      const d = data()
      f(d)
      expect(vArena(d, 'data')).not.toBeNull()
    })
  }
})

describe('页面', () => {
  it('首屏顺序：结论、试验次数、固定说明，然后才是曲线', () => {
    render(<Arena {...props(OK)} />)
    expect(view()).toBe('stale')
    const [c, t, f, ch] = ['ar-conclusions', 'ar-trials', 'ar-fixed', 'ar-chart'].map((id) => screen.getByTestId(id))
    expect(before(c, t) && before(t, f) && before(f, ch)).toBe(true)
    expect(f.textContent).toBe(FIXED_NOTE)
    expect(screen.getAllByTestId('ar-conclusion').map((r) => r.textContent?.slice(0, 2))).toEqual(['C1', 'C2', 'C3', 'C4'])
    expect(screen.getAllByTestId('ar-status').map((r) => r.textContent)).toEqual(['未检测到正向差异', '未检测到正向差异', '无法进行可靠确认性推断', '检测到正向差异（暂不作最终结论）'])
    expect(t.textContent).toContain('1272')
    expect(t.textContent).toContain('Holm')
  })

  it('曲线同一种中性色、同样粗细，按后端固定顺序，不按收益排，不标名次', () => {
    render(<Arena {...props(OK)} />)
    const lines = screen.getAllByTestId('ar-line')
    expect(lines.map((l) => l.dataset.style)).toEqual(['ENS', 'DEF', 'BAL', 'CON'])          // CON 编得最高，照样最后
    expect(new Set(lines.map((l) => `${l.getAttribute('stroke')}|${l.getAttribute('stroke-width')}|${l.getAttribute('class')}`)).size).toBe(1)
    expect(lines[0].getAttribute('stroke')).toBe('currentColor')
    expect(screen.getByTestId('ar-chart').querySelector('svg')!.getAttribute('class')).toContain('text-sub')
    expect(text()).not.toMatch(/第一名|冠军|排名|名次第|榜/)
    const base = screen.getByTestId('ar-baseline')
    expect(base.getAttribute('class')).toContain('stroke-axis')
    expect(base.getAttribute('opacity')).toBeNull()
    expect(screen.getByTestId('ar-range').textContent).toContain('起点 1.00')
    expect(screen.getByTestId('ar-numbers').textContent).toContain('查看数字')
    expect(screen.getAllByTestId('ar-num-row').map((r) => r.textContent?.slice(0, 3))).toEqual(['ENS', 'DEF', 'BAL', 'CON'])
    expect(screen.getByTestId('ar-undrawn').textContent).toBe('AGG：会计核对不通过，不画')
  })

  it('画法不依赖收益：最高的那条换到最前面，线的顺序跟着数据顺序走', () => {
    const d = data()
    const p = plot(d.curves, 320, 160)
    expect(p.map((l) => l.style)).toEqual(['ENS', 'DEF', 'BAL', 'CON'])
  })

  it('截止日陈旧：琥珀色日期', () => {
    render(<Arena {...props(OK)} />)
    const th = screen.getByTestId('ar-through')
    expect(th.dataset.stale).toBe('yes')
    expect(th.className).toContain('text-warn')
    expect(th.textContent).toContain('陈旧')
  })

  it('截止日就是应到日：普通颜色', () => {
    render(<Arena {...props(withAr((d) => (d.data_through = P), P))} />)
    expect(view()).toBe('ok')
    const th = screen.getByTestId('ar-through')
    expect(th.dataset.stale).toBe('no')
    expect(th.className).not.toContain('text-warn')
  })

  it('示例模式有"示例"标签；没有金额、没有禁用词', () => {
    render(
      <ExampleMode.Provider value={true}>
        <Arena {...props(OK)} />
      </ExampleMode.Provider>,
    )
    expect(screen.getByTestId('example-tag').textContent).toBe('示例')
    expect(findAmounts(text())).toEqual([])
    expect(findForbidden(text())).toEqual([])
  })

  it('交互式周频十字线：方向键、指针滑动、点图外取消、3秒停留复位，且读数严格固定五风格顺序', () => {
    render(<Arena {...props(OK)} />)
    const svg = screen.getByTestId('ar-chart').querySelector('svg')!
    const readout = screen.getByTestId('ar-readout')
    expect(Array.from(readout.children).map((el) => el.getAttribute('data-testid'))).toEqual([
      'ar-readout-ENS',
      'ar-readout-DEF',
      'ar-readout-BAL',
      'ar-readout-AGG',
      'ar-readout-CON',
    ])
    expect(screen.getByTestId('ar-readout-date').textContent).toContain('最新')
    expect(screen.queryByTestId('ar-crosshair')).toBeNull()

    // 键盘选点 + 点图外取消
    fireEvent.keyDown(svg, { key: 'ArrowLeft' })
    expect(screen.getByTestId('ar-crosshair')).toBeTruthy()
    expect(screen.getByTestId('ar-readout-date').textContent).not.toContain('最新')
    expect(screen.getByTestId('ar-readout-AGG').textContent).toContain('—')
    fireEvent.pointerDown(screen.getByTestId('ar-fixed'))
    expect(screen.queryByTestId('ar-crosshair')).toBeNull()
    expect(screen.getByTestId('ar-readout-date').textContent).toContain('最新')

    // 指针选点 + 抬起后 3 秒停留再复位
    vi.useFakeTimers()
    try {
      const plotEl = screen.getByTestId('ar-plot')
      fireEvent.pointerDown(plotEl, { clientX: 60, clientY: 50, pointerType: 'mouse' })
      expect(screen.getByTestId('ar-crosshair')).toBeTruthy()
      expect(screen.getByTestId('ar-readout-date').textContent).not.toContain('最新')
      fireEvent.pointerUp(plotEl, { clientX: 60, clientY: 50, pointerType: 'mouse' })
      // 刚松手时仍在停留期内
      expect(screen.getByTestId('ar-crosshair')).toBeTruthy()
      act(() => {
        vi.advanceTimersByTime(HOLD_MS)
      })
      expect(screen.queryByTestId('ar-crosshair')).toBeNull()
      expect(screen.getByTestId('ar-readout-date').textContent).toContain('最新')
    } finally {
      vi.useRealTimers()
    }
  })

  it('全部五条曲线均无数据时，不画伪纵轴刻度和网格线', () => {
    render(
      <Arena
        {...props(
          withAr((d) => {
            for (const c of d.curves) {
              c.points = null
              c.note = '无数据'
            }
          }),
        )}
      />,
    )
    expect(view()).toBe('stale')
    const svg = screen.getByTestId('ar-chart').querySelector('svg')!
    expect(svg.querySelectorAll('text')).toHaveLength(0)
    expect(svg.querySelectorAll('line')).toHaveLength(0)
    expect(screen.queryByTestId('ar-plot')).toBeNull()
  })

  it('读不出：整份不画', () => {
    render(<Arena {...props(withAr((d) => (d.curves[0].points[0][1] = 2)))} />)
    expect(view()).toBe('failed')
    expect(screen.queryAllByTestId('ar-line')).toHaveLength(0)
  })

  it('快照里没有这份文件：缺失', () => {
    render(<Arena {...props(withFile(OK, `${P}/judge/arena.json`, null))} />)
    expect(view()).toBe('missing')
  })
})

describe('入口', () => {
  it('"记分"标签下有"擂台"子页', { timeout: APP_TIMEOUT }, async () => {
    render(<App />)
    await settle()
    fireEvent.click(within(screen.getByRole('navigation')).getByText('记分'))
    await settle()
    fireEvent.click(screen.getByTestId('sub-arena'))
    await settle()
    expect(view()).toBe('stale')
    expect(screen.getAllByTestId('ar-line').length).toBe(4)
  })
})

describe('源码约束', () => {
  it('擂台页和数据模块不碰联网（session.ts、src/net 不改）', () => {
    for (const f of ['src/pages/Arena.tsx', 'src/data/arena.ts']) {
      const src = readFileSync(join(root, f), 'utf8')
      expect([f, /from '\.\.\/net\/|from '\.\.\/app\/session'|fetch\(/.test(src)]).toEqual([f, false])
    }
  })
})
