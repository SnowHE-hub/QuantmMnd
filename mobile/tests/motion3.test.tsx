import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useEffect, useRef } from 'react'
import type { SecureState } from '../src/native/privacyScreen'

// 批次 3 · 3.4 动效、骨架屏、下拉刷新（规格 6.1、6.2、6.3、3.11；预登记 docs/design_r2_batch3_prereg.md 第 16 节、16.1）

const secure = vi.hoisted(() => ({ state: 'ok' as SecureState }))
vi.mock('../src/native/privacyScreen', () => ({
  useSecureScreen: (sensitive: boolean): SecureState => (sensitive ? secure.state : 'ok'),
}))

import App, { LiveApp } from '../src/App'
import { resetBackStack, useBackLayer } from '../src/app/backstack'
import { setHapticImpl, type HapticKind } from '../src/app/haptics'
import { PULL_ARM_PX, PULL_DEMO_MS, PULL_GAP_MS, usePullRefresh } from '../src/app/pullrefresh'
import { SKELETON_DELAY_MS, Skeleton } from '../src/components/Skeleton'
import { PullIndicator } from '../src/components/PullIndicator'
import { EXAMPLE } from '../src/fixtures'
import { memoryPlatform } from '../src/platform/memory'
import { fakeGateway, type FakeGateway } from './fakeGateway'
import { NOW_OK, ZONE } from './helpers'
import { APP_TIMEOUT } from './timeouts'

const CSS = readFileSync(join(__dirname, '..', 'src', 'styles', 'index.css'), 'utf8')
const settle = (ms = 5) => act(async () => void (await new Promise((r) => setTimeout(r, ms))))
const tab = (name: string) => fireEvent.click(within(screen.getByRole('navigation')).getByText(name))

let hits: HapticKind[] = []
beforeEach(() => {
  resetBackStack()
  hits = []
  setHapticImpl((k) => void hits.push(k))
})
afterEach(() => {
  cleanup()
  setHapticImpl(null)
  resetBackStack()
  vi.useRealTimers()
})

/** 在 el 上模拟一次下拉：从 y=100 落下，经过一半，到 100+dy 松手 */
function drag(el: Element, dy: number, end: 'end' | 'cancel' | 'none' = 'end') {
  fireEvent.touchStart(el, { touches: [{ clientY: 100 }] })
  fireEvent.touchMove(el, { touches: [{ clientY: 100 + dy / 2 }] })
  fireEvent.touchMove(el, { touches: [{ clientY: 100 + dy }] })
  if (end === 'end') fireEvent.touchEnd(el, { touches: [] })
  if (end === 'cancel') fireEvent.touchCancel(el, { touches: [] })
}
const setScrollTop = (el: Element, v: number) => Object.defineProperty(el, 'scrollTop', { value: v, writable: true, configurable: true })

// ---------------------------------------------------------------------------- 动效：样式表的源码断言

/** 取出一段 @media 或 @keyframes 的整块（花括号配平） */
function blocks(css: string, head: RegExp): string[] {
  const out: string[] = []
  const re = new RegExp(head.source, 'g')
  let m: RegExpExecArray | null
  while ((m = re.exec(css))) {
    let i = css.indexOf('{', m.index)
    const start = i
    let depth = 0
    for (; i < css.length; i++) {
      if (css[i] === '{') depth++
      else if (css[i] === '}' && --depth === 0) break
    }
    out.push(css.slice(start + 1, i))
  }
  return out
}
const toMs = (v: string) => (v.endsWith('ms') ? parseFloat(v) : parseFloat(v) * 1000)
const TOKENS: Record<string, number> = Object.fromEntries(Array.from(CSS.matchAll(/--(dur-[a-z-]+):\s*([\d.]+m?s)/g)).map((m) => [m[1], toMs(m[2])]))
/** 一条 animation / transition 声明里的时长（变量换成值） */
const durations = (decl: string) => [
  ...Array.from(decl.matchAll(/(?<![\w-])([\d.]+m?s)\b/g)).map((m) => toMs(m[1])),
  ...Array.from(decl.matchAll(/var\(--(dur-[a-z-]+)\)/g)).map((m) => TOKENS[m[1]]),
]
const decls = (css: string, prop: 'animation' | 'transition') => Array.from(css.matchAll(new RegExp(`(?<![\\w-])${prop}:\\s*([^;}]+)`, 'g'))).map((m) => m[1].trim())

describe('动效：样式表（规格 6.1）', () => {
  it('五个时长令牌和两条曲线照规格；令牌都不超过 300ms', () => {
    expect(TOKENS).toEqual({ 'dur-press': 100, 'dur-fast': 160, 'dur-base': 220, 'dur-sheet-in': 280, 'dur-sheet-out': 200 })
    expect(CSS).toContain('--ease-std: cubic-bezier(0.2, 0, 0, 1)')
    expect(CSS).toContain('--ease-exit: cubic-bezier(0.4, 0, 1, 1)')
  })

  it('关键帧里只动 transform 和 opacity', () => {
    const kf = blocks(CSS, /@keyframes\s+[\w-]+/)
    expect(kf.length).toBeGreaterThanOrEqual(6)
    const props = new Set(kf.flatMap((b) => Array.from(b.matchAll(/([a-z-]+)\s*:/g)).map((m) => m[1])))
    expect([...props].sort()).toEqual(['opacity', 'transform'])
  })

  it('单次动效不超过 300ms；循环的只有骨架微光（1.2 秒一个来回）和同步时指示的转动', () => {
    const all = [...decls(CSS, 'animation'), ...decls(CSS, 'transition')]
    const loops = all.filter((d) => d.includes('infinite'))
    expect(loops.map((d) => d.split(/\s+/)[0]).sort()).toEqual(['qm-shimmer', 'qm-spin'])
    expect(loops.find((d) => d.startsWith('qm-shimmer'))).toMatch(/^qm-shimmer 1\.2s /)
    for (const d of all.filter((x) => !x.includes('infinite') && x !== 'none')) {
      const ms = durations(d)
      expect([d, ms.length > 0]).toEqual([d, true])
      expect([d, Math.max(...ms) <= 300]).toEqual([d, true])
    }
  })

  it('减少动态效果：位移和缩放全部取消，只留 100ms 以内的透明度；骨架、转动、弹层不动', () => {
    const rm = blocks(CSS, /@media\s*\(prefers-reduced-motion:\s*reduce\)/).join('\n')
    // 正常时会动的每个类，在这里都有着落
    for (const sel of ['.page-in', '.slide-in', '.sheet-in', '.scrim-in', '.ptr-spin', '.skel::after', '.ptr', 'details > summary::after', '.press', '.seg-cell', '.press:active:not(:disabled)']) {
      expect([sel, rm.includes(sel)]).toEqual([sel, true])
    }
    // 这里的动画只能是 none 或者只有透明度的淡入、不超过 100ms
    for (const d of decls(rm, 'animation')) {
      if (d === 'none') continue
      expect(d.split(/\s+/)[0]).toBe('qm-fade-in')
      expect(Math.max(...durations(d))).toBeLessThanOrEqual(100)
    }
    // 过渡只能是 none 或只有透明度、不超过 100ms
    for (const d of decls(rm, 'transition')) {
      if (d === 'none') continue
      expect(d.split(/\s+/)[0]).toBe('opacity')
      expect(Math.max(...durations(d))).toBeLessThanOrEqual(100)
    }
    expect(rm).toMatch(/\.page-in, \.slide-in \{ animation: qm-fade-in 100ms linear; \}/)
    expect(rm).toMatch(/\.press:active:not\(:disabled\) \{ transform: none; \}/)
    const fade = blocks(CSS, /@keyframes\s+qm-fade-in/)[0]
    expect(fade).not.toContain('transform')
  })

  it('二级页从右 24px 滑入并淡入，用 dur-sheet-in、ease-std；折叠箭头 200ms', () => {
    expect(blocks(CSS, /@keyframes\s+qm-slide-in/)[0]).toMatch(/from \{ opacity: 0; transform: translateX\(24px\); \}/)
    expect(CSS).toContain('.slide-in { animation: qm-slide-in var(--dur-sheet-in) var(--ease-std); }')
    expect(CSS).toMatch(/details > summary::after \{[^}]*transition: transform 200ms var\(--ease-std\)/)
    expect(CSS).toMatch(/details\[open\] > summary::after \{ transform: [^}]*rotate\(225deg\)/)
  })
})

// ---------------------------------------------------------------------------- 动效：外壳

describe('动效：切页、二级页（示例应用）', () => {
  it('切标签、切子页：新内容有 page-in，滚动回到顶部', { timeout: APP_TIMEOUT }, async () => {
    render(<App />)
    await settle()
    const main = screen.getByTestId('shell-main')
    setScrollTop(main, 300)
    tab('持仓')
    await settle()
    expect(main.scrollTop).toBe(0)
    expect(main.querySelector('.page-in')).toBeTruthy()
    setScrollTop(main, 240)
    fireEvent.click(screen.getByTestId('sub-holdings'))
    await settle()
    expect(main.scrollTop).toBe(0)
    expect(main.querySelector('.page-in')).toBeTruthy()
    setScrollTop(main, 180)
    tab('记录')
    await settle()
    expect(main.scrollTop).toBe(0)
  })

  it('个股详情：滑入（slide-in），打开时滚回顶部；返回时不动滚动位置', { timeout: APP_TIMEOUT }, async () => {
    render(<App />)
    await settle()
    const main = screen.getByTestId('shell-main')
    fireEvent.click(screen.getByTestId('sub-candidates'))
    await settle()
    const first = screen.queryAllByTestId('candidate').find((c) => c.tagName === 'BUTTON')!
    expect(first).toBeTruthy()
    setScrollTop(main, 400)
    fireEvent.click(first)
    await settle()
    expect(screen.getByTestId('stock-detail').classList.contains('slide-in')).toBe(true)
    expect(main.scrollTop).toBe(0)
    setScrollTop(main, 150)
    fireEvent.click(screen.getByTestId('stock-back'))
    await settle()
    expect(screen.queryByTestId('stock-detail')).toBeNull()
    expect(main.scrollTop).toBe(150)
  })

  it('设置的二级页滑入', { timeout: APP_TIMEOUT }, async () => {
    render(<App />)
    await settle()
    tab('我')
    fireEvent.click(screen.getByTestId('me-settings'))
    fireEvent.click(screen.getByTestId('settings-row-about'))
    expect(screen.getByTestId('settings-sub-about').classList.contains('slide-in')).toBe(true)
  })
})

// ---------------------------------------------------------------------------- 骨架屏

describe('骨架屏（规格 3.11）', () => {
  it('不到 150ms 不画块；之后画概览卡三条加三张待办卡；整块 aria-busy，读屏念“正在读取”', () => {
    vi.useFakeTimers()
    render(<Skeleton />)
    const s = screen.getByTestId('skeleton')
    expect(s.getAttribute('aria-busy')).toBe('true')
    expect(s.getAttribute('aria-label')).toBe('正在读取')
    expect(s.textContent).toBe('正在读取')
    expect(s.querySelectorAll('[data-skel]')).toHaveLength(0)
    act(() => void vi.advanceTimersByTime(SKELETON_DELAY_MS - 1))
    expect(s.querySelectorAll('[data-skel]')).toHaveLength(0)
    act(() => void vi.advanceTimersByTime(1))
    expect(s.getAttribute('data-shown')).toBe('1')
    expect(s.querySelectorAll('[data-skel-card]')).toHaveLength(3)
    // 概览卡 3 条 + 每张待办卡 3 条加 1 个按钮块
    expect(s.querySelectorAll('[data-skel]')).toHaveLength(3 + 3 * 4)
    const bars = Array.from(s.querySelectorAll<HTMLElement>('[data-skel]')).slice(0, 3).map((b) => [b.style.width, b.style.height])
    expect(bars).toEqual([['40%', '16px'], ['62%', '34px'], ['48%', '14px']])
    const btn = s.querySelectorAll<HTMLElement>('[data-skel-card] [data-skel]')[3]
    expect([btn.style.width, btn.style.height]).toEqual(['84px', '44px'])
    for (const b of Array.from(s.querySelectorAll('[data-skel]'))) expect(b.classList.contains('skel')).toBe(true)
  })

  it('示例模式没有骨架', { timeout: APP_TIMEOUT }, async () => {
    render(<App />)
    await settle(SKELETON_DELAY_MS + 20)
    for (const t of ['今日', '持仓', '记录', '记分', '我']) {
      tab(t)
      await settle()
      expect([t, screen.queryByTestId('skeleton')]).toEqual([t, null])
    }
  })
})

describe('骨架屏：联网模式第一次同步', () => {
  let now: Date
  let gw: FakeGateway
  let plat: ReturnType<typeof memoryPlatform>
  const clock = () => now
  beforeEach(async () => {
    now = new Date(NOW_OK)
    secure.state = 'ok'
    gw = await fakeGateway(EXAMPLE.OK, clock)
    plat = memoryPlatform(gw.transport, () => now.getTime())
  })
  const until = async (cond: () => boolean, ms = 3000) => {
    for (let t = 0; t < ms && !cond(); t += 20) await settle(20)
  }
  async function pair() {
    render(<LiveApp platform={plat} clock={clock} localZone={ZONE} />)
    await until(() => screen.queryByTestId('pair-code') !== null)
    fireEvent.change(screen.getByTestId('pair-code'), { target: { value: gw.code } })
    fireEvent.change(screen.getByTestId('pair-name'), { target: { value: '测试机' } })
    fireEvent.click(screen.getByTestId('pair-submit'))
  }

  it('第一次同步还没回来：今日页是骨架，不写“暂时没有”；设置页照旧；同步回来后骨架消失、内容出来', { timeout: APP_TIMEOUT }, async () => {
    let open!: () => void
    const gate = new Promise<void>((r) => (open = r))
    const orig = plat.transport
    plat.transport = async (req) => {
      if (req.url.startsWith('/m/v1/sync/latest')) await gate
      return orig(req)
    }
    await pair()
    await until(() => screen.queryByTestId('skeleton')?.getAttribute('data-shown') === '1')
    const sk = screen.getByTestId('skeleton')
    expect(sk.getAttribute('data-shown')).toBe('1')
    expect(sk.getAttribute('aria-busy')).toBe('true')
    expect(screen.queryByTestId('today')).toBeNull()
    expect(document.body.textContent).not.toContain('暂时没有')
    // 顶栏和底部导航照旧
    expect(screen.getByTestId('topbar')).toBeTruthy()
    expect(screen.getByRole('navigation')).toBeTruthy()
    // 记分、健康也是骨架；设置页不是
    tab('记分')
    await settle()
    expect(screen.getByTestId('skeleton')).toBeTruthy()
    tab('我')
    await settle()
    expect(screen.getByTestId('skeleton')).toBeTruthy()
    fireEvent.click(screen.getByTestId('me-settings'))
    await settle()
    expect(screen.queryByTestId('skeleton')).toBeNull()
    expect(screen.getByTestId('settings')).toBeTruthy()
    tab('今日')
    open()
    await until(() => screen.queryByTestId('skeleton') === null && screen.queryByTestId('today') !== null)
    expect(screen.queryByTestId('skeleton')).toBeNull()
    expect(screen.getByTestId('today')).toBeTruthy()
  })

  it('第一次同步失败：不再出骨架，照旧给出说明', { timeout: APP_TIMEOUT }, async () => {
    const orig = plat.transport
    plat.transport = async (req) => {
      if (req.url.startsWith('/m/v1/sync/latest')) throw new Error('连不上')
      return orig(req)
    }
    await pair()
    await until(() => screen.queryByTestId('today') !== null)
    await settle(SKELETON_DELAY_MS + 20)
    expect(screen.queryByTestId('skeleton')).toBeNull()
    expect(screen.getByTestId('today')).toBeTruthy()
  })

  it('P3-53：第一次同步还没回来时再下拉一次（同步函数直接返回）：不算同步完，骨架还在；放行后才消失', { timeout: APP_TIMEOUT }, async () => {
    let open!: () => void
    const gate = new Promise<void>((r) => (open = r))
    const orig = plat.transport
    plat.transport = async (req) => {
      if (req.url.startsWith('/m/v1/sync/latest')) await gate
      return orig(req)
    }
    await pair()
    await until(() => screen.queryByTestId('skeleton') !== null && screen.queryByTestId('shell-main') !== null)
    drag(screen.getByTestId('shell-main'), 70)
    await until(() => screen.getByTestId('ptr').getAttribute('data-phase') === 'idle')
    await settle(100)
    expect(screen.getByTestId('skeleton')).toBeTruthy()
    expect(screen.queryByTestId('today')).toBeNull()
    open()
    await until(() => screen.queryByTestId('skeleton') === null && screen.queryByTestId('today') !== null)
    expect(screen.queryByTestId('skeleton')).toBeNull()
  })

  it('P3-53：手上已有快照（有缓存的冷启动）：第一次同步还在进行也不出骨架，直接是缓存内容', { timeout: APP_TIMEOUT }, async () => {
    await pair()
    await until(() => plat.store.names().includes('snapshot') && screen.queryByTestId('today') !== null)
    await settle(50)
    cleanup()
    let open!: () => void
    const gate = new Promise<void>((r) => (open = r))
    const orig = plat.transport
    let asked = 0
    plat.transport = async (req) => {
      if (req.url.startsWith('/m/v1/sync/latest')) {
        asked += 1
        await gate
      }
      return orig(req)
    }
    render(<LiveApp platform={plat} clock={clock} localZone={ZONE} />)
    await until(() => screen.queryByTestId('today') !== null && asked > 0)
    await settle(SKELETON_DELAY_MS + 30)
    // 同步被挡着（还在进行），手上是缓存：没有骨架
    expect(asked).toBe(1)
    expect(screen.queryByTestId('skeleton')).toBeNull()
    expect(screen.getByTestId('today')).toBeTruthy()
    open()
    await settle(50)
  })

  it('下拉一次：网关多收到一轮同步；3 秒内再拉不发', { timeout: APP_TIMEOUT }, async () => {
    await pair()
    const synced = () => plat.store.names().includes('snapshot')
    await until(() => synced() && screen.queryByTestId('today') !== null)
    await settle(50)
    const rounds = () => gw.requests.filter((r) => r.path === '/m/v1/sync/latest').length
    const before = rounds()
    hits = []
    drag(screen.getByTestId('shell-main'), 70)
    await until(() => rounds() === before + 1 && screen.getByTestId('ptr').getAttribute('data-phase') === 'idle')
    expect(rounds()).toBe(before + 1)
    expect(hits).toEqual(['light'])
    await settle(50)
    drag(screen.getByTestId('shell-main'), 70)
    await settle(150)
    expect(rounds()).toBe(before + 1)
    expect(hits).toEqual(['light', 'light'])
  })
})

// ---------------------------------------------------------------------------- 下拉刷新：钩子

function Layer() {
  useBackLayer(() => undefined)
  return null
}
function Harness({ enabled = true, onRefresh, now, top = 0, layer = false }: { enabled?: boolean; onRefresh?: () => unknown; now?: () => number; top?: number; layer?: boolean }) {
  const p = usePullRefresh({ enabled, onRefresh, now })
  const box = useRef<HTMLDivElement | null>(null)
  // 只在挂上和 top 变了时设一次，免得每次重画都把测试中途改的滚动位置盖回去
  useEffect(() => {
    if (box.current) setScrollTop(box.current, top)
  }, [top])
  return (
    <>
      <div data-testid="box" ref={box} {...p.handlers}>
        <div role="dialog" data-testid="in-dialog">
          弹层
        </div>
        <p data-testid="plain">正文</p>
      </div>
      <span data-testid="phase">{p.state.phase}</span>
      <span data-testid="armed">{String(p.state.armed)}</span>
      {layer ? <Layer /> : null}
    </>
  )
}
const phase = () => screen.getByTestId('phase').textContent

describe('下拉刷新：阈值、间隔、哪里不响应（规格 6.2、6.3）', () => {
  it(`拉 70px 松手：同步函数调一次，轻触感一次（过了 ${PULL_ARM_PX}px 之后再往下拉不再给）`, async () => {
    const fn = vi.fn(async () => undefined)
    render(<Harness onRefresh={fn} />)
    const box = screen.getByTestId('plain')
    fireEvent.touchStart(box, { touches: [{ clientY: 100 }] })
    fireEvent.touchMove(box, { touches: [{ clientY: 150 }] })
    expect(hits).toEqual([])
    expect(phase()).toBe('drag')
    fireEvent.touchMove(box, { touches: [{ clientY: 165 }] })
    fireEvent.touchMove(box, { touches: [{ clientY: 170 }] })
    expect(hits).toEqual(['light'])
    expect(screen.getByTestId('armed').textContent).toBe('true')
    fireEvent.touchEnd(box, { touches: [] })
    expect(phase()).toBe('busy')
    await settle()
    expect(fn).toHaveBeenCalledTimes(1)
    expect(phase()).toBe('idle')
  })

  it('拉 50px 松手：不同步，没有触感', async () => {
    const fn = vi.fn()
    render(<Harness onRefresh={fn} />)
    drag(screen.getByTestId('plain'), 50)
    await settle()
    expect(fn).not.toHaveBeenCalled()
    expect(hits).toEqual([])
    expect(phase()).toBe('idle')
  })

  it('刚好 64px 算过了阈值，63px 不算', async () => {
    const fn = vi.fn()
    render(<Harness onRefresh={fn} />)
    drag(screen.getByTestId('plain'), 63)
    await settle()
    expect(fn).not.toHaveBeenCalled()
    drag(screen.getByTestId('plain'), 64)
    await settle()
    expect(fn).toHaveBeenCalledTimes(1)
  })

  it(`两次之间至少隔 ${PULL_GAP_MS}ms：之内再拉只给触感、不调；到了再拉才调`, async () => {
    let t = 10_000
    const fn = vi.fn(async () => undefined)
    render(<Harness onRefresh={fn} now={() => t} />)
    drag(screen.getByTestId('plain'), 70)
    await settle()
    t += PULL_GAP_MS - 1
    drag(screen.getByTestId('plain'), 70)
    await settle()
    expect(fn).toHaveBeenCalledTimes(1)
    expect(phase()).toBe('idle')
    t += 1
    drag(screen.getByTestId('plain'), 70)
    await settle()
    expect(fn).toHaveBeenCalledTimes(2)
    expect(hits).toEqual(['light', 'light', 'light'])
  })

  it('同步还没结束时再拉：不响应；结束后收起', async () => {
    let done!: () => void
    const fn = vi.fn(() => new Promise<void>((r) => (done = r)))
    let t = 0
    render(<Harness onRefresh={fn} now={() => t} />)
    drag(screen.getByTestId('plain'), 70)
    await settle()
    expect(phase()).toBe('busy')
    t += 10_000
    drag(screen.getByTestId('plain'), 70)
    await settle()
    expect(fn).toHaveBeenCalledTimes(1)
    expect(hits).toEqual(['light'])
    await act(async () => done())
    await settle()
    expect(phase()).toBe('idle')
  })

  it('同步失败也收起，不往外抛', async () => {
    const fn = vi.fn(async () => Promise.reject(new Error('x')))
    render(<Harness onRefresh={fn} />)
    drag(screen.getByTestId('plain'), 70)
    await settle()
    expect(fn).toHaveBeenCalledTimes(1)
    expect(phase()).toBe('idle')
  })

  it('没有同步函数（示例模式）：指示转一下就收起', async () => {
    vi.useFakeTimers()
    render(<Harness />)
    drag(screen.getByTestId('plain'), 70)
    expect(phase()).toBe('busy')
    expect(hits).toEqual(['light'])
    act(() => void vi.advanceTimersByTime(PULL_DEMO_MS - 1))
    expect(phase()).toBe('busy')
    act(() => void vi.advanceTimersByTime(1))
    expect(phase()).toBe('idle')
  })

  it('不响应的情况：关着、容器不在顶端、手指落在弹层里、返回层开着、往上推、系统收走这次触摸', async () => {
    const fn = vi.fn()
    const cases: [string, () => void][] = [
      ['关着', () => render(<Harness enabled={false} onRefresh={fn} />)],
      ['不在顶端', () => render(<Harness top={20} onRefresh={fn} />)],
      ['弹层里', () => render(<Harness onRefresh={fn} />)],
      ['返回层', () => render(<Harness layer onRefresh={fn} />)],
    ]
    for (const [name, mount] of cases) {
      mount()
      drag(screen.getByTestId(name === '弹层里' ? 'in-dialog' : 'plain'), 80)
      await settle()
      expect([name, fn.mock.calls.length, hits.length, phase()]).toEqual([name, 0, 0, 'idle'])
      cleanup()
      resetBackStack()
    }
    // 落指时内容还没滚到顶，拉的途中才到顶：这一次也不算（只有在最顶端落指才是下拉）
    render(<Harness top={20} onRefresh={fn} />)
    const box = screen.getByTestId('box')
    fireEvent.touchStart(screen.getByTestId('plain'), { touches: [{ clientY: 100 }] })
    setScrollTop(box, 0)
    fireEvent.touchMove(screen.getByTestId('plain'), { touches: [{ clientY: 140 }] })
    fireEvent.touchMove(screen.getByTestId('plain'), { touches: [{ clientY: 190 }] })
    fireEvent.touchEnd(screen.getByTestId('plain'), { touches: [] })
    await settle()
    expect([fn.mock.calls.length, hits.length, phase()]).toEqual([0, 0, 'idle'])
    cleanup()
    // 往上推
    render(<Harness onRefresh={fn} />)
    drag(screen.getByTestId('plain'), -80)
    await settle()
    expect([fn.mock.calls.length, hits.length, phase()]).toEqual([0, 0, 'idle'])
    // 过了阈值但被系统收走：不调用，收起
    drag(screen.getByTestId('plain'), 80, 'cancel')
    await settle()
    expect([fn.mock.calls.length, hits.length, phase()]).toEqual([0, 1, 'idle'])
  })
})

// ---------------------------------------------------------------------------- 下拉刷新：外壳

describe('下拉刷新：哪几页有（示例应用）', () => {
  const pullOnce = async () => {
    hits = []
    drag(screen.getByTestId('shell-main'), 70)
    await settle()
    return { hits: [...hits], phase: screen.getByTestId('ptr').getAttribute('data-phase') }
  }

  it('今日、持仓、记录、记分、健康：有指示、有触感，示例模式不发请求', { timeout: APP_TIMEOUT }, async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch')
    render(<App />)
    await settle()
    for (const [t, sub] of [['今日', null], ['今日', 'sub-candidates'], ['持仓', null], ['持仓', 'sub-holdings'], ['记录', null], ['记录', 'sub-reconcile'], ['记分', null], ['我', 'me-health']] as const) {
      tab(t)
      if (sub) fireEvent.click(screen.getByTestId(sub))
      await settle()
      const r = await pullOnce()
      expect([t, sub, r]).toEqual([t, sub, { hits: ['light'], phase: 'busy' }])
      await settle(PULL_DEMO_MS + 30)
      expect(screen.getByTestId('ptr').getAttribute('data-phase')).toBe('idle')
    }
    expect(fetchSpy).not.toHaveBeenCalled()
    fetchSpy.mockRestore()
  })

  it('设置页、个股详情、弹层开着：没有', { timeout: APP_TIMEOUT }, async () => {
    render(<App />)
    await settle()
    tab('我')
    fireEvent.click(screen.getByTestId('me-settings'))
    await settle()
    expect(await pullOnce()).toEqual({ hits: [], phase: 'idle' })
    tab('今日')
    fireEvent.click(screen.getByTestId('sub-candidates'))
    await settle()
    fireEvent.click(screen.queryAllByTestId('candidate').find((c) => c.tagName === 'BUTTON')!)
    await settle()
    expect(screen.getByTestId('stock-detail')).toBeTruthy()
    expect(await pullOnce()).toEqual({ hits: [], phase: 'idle' })
    fireEvent.click(screen.getByTestId('stock-back'))
    await settle()
    fireEvent.click(screen.getByTestId('status-btn'))
    await settle()
    expect(screen.getByTestId('status-sheet')).toBeTruthy()
    expect(await pullOnce()).toEqual({ hits: [], phase: 'idle' })
  })

  it('滚动容器保持 overscroll-behavior: contain', { timeout: APP_TIMEOUT }, () => {
    render(<App />)
    expect(screen.getByTestId('shell-main').className).toContain('overscroll-contain')
  })
})

// ---------------------------------------------------------------------------- P3-55：减少动态效果时的同步指示

describe('P3-55：减少动态效果时，同步中的指示是静态的“正在同步”', () => {
  function stubMedia(initial: boolean) {
    let matches = initial
    const ls = new Set<() => void>()
    const mql = {
      get matches() {
        return matches
      },
      media: '(prefers-reduced-motion: reduce)',
      addEventListener: (_: string, f: () => void) => void ls.add(f),
      removeEventListener: (_: string, f: () => void) => void ls.delete(f),
    }
    const w = window as unknown as { matchMedia?: (q: string) => unknown }
    const had = w.matchMedia
    w.matchMedia = (q: string) => {
      expect(q).toBe('(prefers-reduced-motion: reduce)')
      return mql
    }
    return {
      set(v: boolean) {
        matches = v
        ls.forEach((f) => f())
      },
      restore() {
        w.matchMedia = had
        if (had === undefined) delete w.matchMedia
      },
    }
  }
  const busy = { phase: 'busy' as const, dist: PULL_ARM_PX, armed: true }

  it('打开时：同步中出“正在同步”，没有转动的类；拖动中仍是圆环', () => {
    const m = stubMedia(true)
    try {
      const { rerender } = render(<PullIndicator state={busy} />)
      expect(screen.getByTestId('ptr-label').textContent).toBe('正在同步')
      expect(screen.getByTestId('ptr').querySelector('.ptr-spin')).toBeNull()
      rerender(<PullIndicator state={{ phase: 'drag', dist: 40, armed: false }} />)
      expect(screen.queryByTestId('ptr-label')).toBeNull()
      expect(screen.getByTestId('ptr').querySelector('circle')).toBeTruthy()
    } finally {
      m.restore()
    }
  })

  it('没打开时：同步中是转动的圆环，没有文字；系统设置中途改了，跟着换', () => {
    const m = stubMedia(false)
    try {
      render(<PullIndicator state={busy} />)
      expect(screen.queryByTestId('ptr-label')).toBeNull()
      expect(screen.getByTestId('ptr').querySelector('.ptr-spin')).toBeTruthy()
      act(() => m.set(true))
      expect(screen.getByTestId('ptr-label').textContent).toBe('正在同步')
      expect(screen.getByTestId('ptr').querySelector('.ptr-spin')).toBeNull()
      act(() => m.set(false))
      expect(screen.queryByTestId('ptr-label')).toBeNull()
      expect(screen.getByTestId('ptr').querySelector('.ptr-spin')).toBeTruthy()
    } finally {
      m.restore()
    }
  })

  it('没有 matchMedia 的环境按没打开算', () => {
    expect((window as unknown as { matchMedia?: unknown }).matchMedia).toBeUndefined()
    render(<PullIndicator state={busy} />)
    expect(screen.queryByTestId('ptr-label')).toBeNull()
    expect(screen.getByTestId('ptr').querySelector('.ptr-spin')).toBeTruthy()
  })
})
