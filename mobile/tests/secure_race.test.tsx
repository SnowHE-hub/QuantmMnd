import { act, cleanup, fireEvent, render, renderHook, screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

// Judge 复核（客户端 P3 与 D15/D16）P2-1：要求在 true→false→true 之间来回切、而 false 的回话还没到时，
// useSecureScreen 不能沿用第一次 true 拿到的旧确认。用真的钩子，原生替身记下窗口上 FLAG_SECURE 的真实状态
// （按请求被原生"执行"的先后改）；manual 时请求排队，由测试逐个放行，模拟"原生还没回话"的那一段。
// 不变量：原生标志是 false 的任何时刻，DOM 里都没有个人内容。
const native = vi.hoisted(() => {
  const s = {
    flag: true, // MainActivity.onCreate 一开始就带 SECURE
    manual: false,
    calls: [] as boolean[],
    queue: [] as { enabled: boolean; resolve: (v: { enabled: boolean }) => void }[],
    release() {
      const q = s.queue.shift()
      if (!q) return false
      s.flag = q.enabled
      q.resolve({ enabled: s.flag })
      return true
    },
  }
  return s
})
vi.mock('@capacitor/core', () => ({
  Capacitor: { isNativePlatform: () => true, isPluginAvailable: () => false },
  CapacitorHttp: {},
  registerPlugin: (name: string) => {
    if (name === 'PrivacyScreen')
      return {
        setSecure: (o: { enabled: boolean }) => {
          native.calls.push(o.enabled)
          if (!native.manual) {
            native.flag = o.enabled
            return Promise.resolve({ enabled: native.flag })
          }
          return new Promise((resolve) => native.queue.push({ enabled: o.enabled, resolve }))
        },
      }
    // 别的原生插件（提醒等）一律失败，应用自己兜住
    return new Proxy({}, { get: () => () => Promise.reject(new Error('no native in test')) })
  },
}))

import { useSecureScreen } from '../src/native/privacyScreen'
import { LiveApp } from '../src/App'
import { HIDDEN } from '../src/components/money'
import { EXAMPLE } from '../src/fixtures'
import type { Bundle } from '../src/data/snapshot'
import { memoryPlatform } from '../src/platform/memory'
import type { Unlocker } from '../src/platform/types'
import { fakeGateway, type FakeGateway } from './fakeGateway'
import { NOW_OK, ZONE } from './helpers'
import { APP_TIMEOUT } from './timeouts'

const settle = (ms = 30) => act(async () => void (await new Promise((r) => setTimeout(r, ms))))

beforeEach(async () => {
  cleanup()
  // 上一条用例留在原生那边没放行的请求全部放掉：请求是一条链，不放掉的话后面的请求永远交不到原生
  native.manual = false
  for (let i = 0; i < 20; i++) {
    while (native.release()) {
      // 一个接一个放
    }
    await new Promise((r) => setTimeout(r, 2))
  }
  window.localStorage.clear()
  native.flag = true
  native.calls.length = 0
})

/** 屏幕上的个人内容：持仓行、金额行、没藏起来的总市值、今日页的个人持仓卡（示例甲） */
function personalOnScreen(): string[] {
  const out: string[] = []
  if (screen.queryAllByTestId('holding-row').length > 0) out.push('holding-row')
  if (screen.queryAllByTestId('amount-row').length > 0) out.push('amount-row')
  for (const id of ['amount-total', 'today-amount-value']) {
    const el = screen.queryByTestId(id)
    if (el && el.textContent !== HIDDEN && /[0-9]/.test(el.textContent ?? '')) out.push(id)
  }
  if (screen.queryAllByTestId('today-card').some((c) => c.textContent!.includes('示例甲'))) out.push('personal-card')
  return out
}
/** 不变量：原生标志是 false 时，屏幕上没有个人内容 */
const leakNow = () => (native.flag === false ? personalOnScreen() : [])

/** 逐个放行排着的原生请求；每放行一个都核对不变量。返回放行过程中见到的泄露 */
async function releaseAll(): Promise<string[]> {
  const seen: string[] = []
  for (let i = 0; i < 10; i++) {
    await settle(5)
    let did = false
    await act(async () => void (did = native.release()))
    await settle(5)
    seen.push(...leakNow())
    if (!did && native.queue.length === 0) {
      await settle(10)
      if (native.queue.length === 0) break
    }
  }
  return seen
}

describe('P2-1 钩子层：要求 true→false→true，false 的回话还没到', () => {
  it('重新要求 true 的那一次渲染是 pending；放行 false 之后仍是 pending；放行 true 之后才 ok', async () => {
    const { result, rerender } = renderHook(({ s }) => useSecureScreen(s), { initialProps: { s: true } })
    await settle(5)
    expect(result.current).toBe('ok')
    native.manual = true
    rerender({ s: false })
    expect(result.current).toBe('ok') // 不要求保护
    rerender({ s: true }) // false 的请求还在原生那边
    expect(result.current).toBe('pending')
    await settle(2)
    expect(native.queue.map((q) => q.enabled)).toEqual([false])
    // 原生执行 false：标志清掉。钩子不能报 ok
    await act(async () => void native.release())
    expect(native.flag).toBe(false)
    expect(result.current).toBe('pending')
    // 排在后面的 true 交给原生、回话之后才 ok
    await settle(5)
    expect(native.queue.map((q) => q.enabled)).toEqual([true])
    expect(result.current).toBe('pending')
    await act(async () => void native.release())
    await settle(2)
    expect(native.flag).toBe(true)
    expect(result.current).toBe('ok')
  })

  it('来回切很多次：只有最后一次请求是 true 并且回话了才 ok；中间任何时刻标志为 false 时都不是 ok', async () => {
    const { result, rerender } = renderHook(({ s }) => useSecureScreen(s), { initialProps: { s: true } })
    await settle(5)
    native.manual = true
    for (const s of [false, true, false, true, false, true]) rerender({ s })
    for (let i = 0; i < 10; i++) {
      await settle(3)
      await act(async () => void native.release())
      if (native.flag === false) expect(result.current).not.toBe('ok')
    }
    await settle(5)
    expect(native.flag).toBe(true)
    expect(result.current).toBe('ok')
  })

  it('false→true→false→true：要求 false 时是 ok（不要求保护）；中间那次 true 的回话不算，只有最近一次请求的回话才算', async () => {
    const { result, rerender } = renderHook(({ s }) => useSecureScreen(s), { initialProps: { s: false } })
    await settle(5)
    native.manual = true
    rerender({ s: true })
    expect(result.current).toBe('pending')
    rerender({ s: false })
    expect(result.current).toBe('ok')
    rerender({ s: true })
    expect(result.current).toBe('pending')
    await settle(2)
    expect(native.queue.map((q) => q.enabled)).toEqual([true])
    await act(async () => void native.release()) // 第一个 true
    expect(native.flag).toBe(true)
    expect(result.current).toBe('pending') // 那是更早的一次请求的回话：后面还排着 false
    await settle(5)
    expect(native.queue.map((q) => q.enabled)).toEqual([false])
    await act(async () => void native.release()) // false
    expect(native.flag).toBe(false)
    expect(result.current).toBe('pending')
    await settle(5)
    expect(native.queue.map((q) => q.enabled)).toEqual([true])
    await act(async () => void native.release()) // 最后一个 true
    await settle(2)
    expect(result.current).toBe('ok')
  })
})

// ============================================================================ 外壳层
let now: Date
const clock = () => now
let gw: FakeGateway
const unlocker: Unlocker = { unlock: async () => ({ ok: true }) }
const tab = (name: string) => fireEvent.click(Array.from(screen.getByRole('navigation').querySelectorAll('button')).find((b) => b.textContent === name)!)

async function opened(bundle: Bundle) {
  now = new Date(NOW_OK)
  gw = await fakeGateway(bundle, clock)
  gw.amounts.capable = true
  const plat = memoryPlatform(gw.transport, () => now.getTime(), unlocker)
  render(<LiveApp platform={plat} clock={clock} localZone={ZONE} />)
  await settle()
  fireEvent.change(screen.getByTestId('pair-code'), { target: { value: gw.code } })
  fireEvent.change(screen.getByTestId('pair-name'), { target: { value: '测试机' } })
  fireEvent.click(screen.getByTestId('pair-submit'))
  await settle(80)
  for (let i = 0; i < 150 && screen.queryByTestId('today-amount') === null; i++) await settle(20)
  await settle(200)
}

describe('P2-1 外壳层：原生标志为 false 的任何时刻，屏幕上都没有个人内容', () => {
  it('今日页 显示→藏起→显示，第二次点在 false 回话之前：金额不画在没有 SECURE 的窗口上', { timeout: APP_TIMEOUT }, async () => {
    await opened(EXAMPLE.OK)
    const value = () => screen.getByTestId('today-amount-value').textContent
    const eye = () => within(screen.getByTestId('today-amount')).getByTestId('amounts-eye')
    expect(value()).toBe(HIDDEN)
    expect(native.flag).toBe(false) // 没有个人内容：SECURE 关着
    fireEvent.click(eye())
    for (let i = 0; i < 50 && value() === HIDDEN; i++) await settle(10)
    expect(value()).toBe('88,888.88')
    expect(native.flag).toBe(true)
    native.manual = true
    fireEvent.click(eye()) // 藏起：发出 setSecure(false)
    expect(value()).toBe(HIDDEN)
    fireEvent.click(eye()) // 马上又点开：false 的回话还没到
    expect(value()).toBe(HIDDEN)
    expect(await releaseAll()).toEqual([])
    // 全部回话之后：SECURE 开着，金额才画出来
    await settle(30)
    expect(native.flag).toBe(true)
    expect(value()).toBe('88,888.88')
  })

  it('我的持仓 → 纸面 → 我的持仓，回到持仓时纸面的 false 还没回话：持仓内容不画在没有 SECURE 的窗口上', { timeout: APP_TIMEOUT }, async () => {
    await opened(EXAMPLE.OK)
    tab('持仓')
    fireEvent.click(screen.getByTestId('sub-holdings'))
    for (let i = 0; i < 100 && screen.queryAllByTestId('holding-row').length === 0; i++) await settle(20)
    expect(screen.queryAllByTestId('holding-row').length).toBeGreaterThan(0)
    expect(native.flag).toBe(true)
    native.manual = true
    fireEvent.click(screen.getByTestId('sub-paper'))
    fireEvent.click(screen.getByTestId('sub-holdings'))
    expect(personalOnScreen()).toEqual([])
    expect(await releaseAll()).toEqual([])
    await settle(30)
    expect(native.flag).toBe(true)
    expect(screen.queryAllByTestId('holding-row').length).toBeGreaterThan(0)
  })

  it('有个人持仓卡的今日页 → 裁判 → 今日，回到今日时裁判的 false 还没回话：个人卡不画在没有 SECURE 的窗口上', async () => {
    await opened(EXAMPLE.PERSONAL)
    for (let i = 0; i < 50 && !personalOnScreen().includes('personal-card'); i++) await settle(20)
    expect(personalOnScreen()).toContain('personal-card')
    expect(native.flag).toBe(true)
    native.manual = true
    tab('记分')
    tab('今日')
    expect(personalOnScreen()).toEqual([])
    expect(await releaseAll()).toEqual([])
    await settle(30)
    expect(native.flag).toBe(true)
    expect(personalOnScreen()).toContain('personal-card')
  })
})
