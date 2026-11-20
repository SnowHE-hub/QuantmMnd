import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { SecureState } from '../src/native/privacyScreen'

// 主控裁决补充三 D16：今日页的"持仓总市值"默认隐藏（****），点眼睛并确认本人之后才显示；持仓页照旧默认显示。
// 今日页隐藏着的时候不算个人内容：打开不用先确认本人（不触发 useUnlock），窗口不带 SECURE；这时 DOM 里没有任何金额。
// 禁止截图的原生调用换成替身：记下每次被问的是不是"个人内容"，返回可以调的状态。
const secure = vi.hoisted(() => ({ state: 'ok' as SecureState, asked: [] as boolean[] }))
vi.mock('../src/native/privacyScreen', () => ({
  useSecureScreen: (s: boolean): SecureState => {
    secure.asked.push(s)
    return s ? secure.state : 'ok'
  },
}))

import App, { isSensitive, LiveApp } from '../src/App'
import { HIDDEN, HIDE_KEY, TODAY_SHOW_KEY, readHidden, readTodayShown } from '../src/components/money'
import { EXAMPLE } from '../src/fixtures'
import { memoryPlatform } from '../src/platform/memory'
import type { Unlocker, UnlockResult } from '../src/platform/types'
import { fakeGateway, type FakeGateway } from './fakeGateway'
import { NOW_OK, ZONE, pickScenario } from './helpers'
import { APP_TIMEOUT } from './timeouts'

// 示例金额版里的每一个数（带千分位和不带的）
const AMOUNT_TEXTS = ['88,888.88', '66,666.66', '55,555.55', '22,222.22', '33,333.33', '11,111.11', '9,999.99', '88888.88', '66666.66', '55555.55', '22222.22', '33333.33', '11111.11']

let now: Date
const clock = () => now
let gw: FakeGateway
let plat: ReturnType<typeof memoryPlatform>
let unlockResult: UnlockResult
let unlockCalls: number
const unlocker: Unlocker = {
  unlock: async () => {
    unlockCalls += 1
    return unlockResult
  },
}

const settle = (ms = 30) => act(async () => void (await new Promise((r) => setTimeout(r, ms))))
const tab = (name: string) => fireEvent.click(Array.from(screen.getByRole('navigation').querySelectorAll('button')).find((b) => b.textContent === name)!)
const lastAsked = () => secure.asked[secure.asked.length - 1]
const keys = () => Object.keys(window.localStorage).sort()
/** 整页所有元素的文字和属性里有没有任何金额 */
function amountAnywhere(): string | null {
  const parts: string[] = [document.body.textContent ?? '']
  for (const el of Array.from(document.body.querySelectorAll('*'))) for (const a of Array.from(el.attributes)) parts.push(a.value)
  const all = parts.join('\n')
  return AMOUNT_TEXTS.find((t) => all.includes(t)) ?? null
}

beforeEach(async () => {
  cleanup()
  window.localStorage.clear()
  now = new Date(NOW_OK)
  secure.state = 'ok'
  secure.asked.length = 0
  unlockResult = { ok: true }
  unlockCalls = 0
  gw = await fakeGateway(EXAMPLE.OK, clock)
  gw.amounts.capable = true
  plat = memoryPlatform(gw.transport, () => now.getTime(), unlocker)
})

// ============================================================================ 示例场景
describe('D16 示例场景"含持仓金额"：今日页默认隐藏，持仓页默认显示', () => {
  const scenario = (label: string) => {
    // 批次 3（3.3）起示例场景在 我 › 设置 › 版本 里，走共用的 pickScenario
    pickScenario(label)
  }
  const openToday = async () => {
    render(<App />)
    scenario('含持仓金额')
    tab('今日')
    return screen.findByTestId('today-amount')
  }

  it('今日页默认是 ****：整页的文字和属性里没有任何金额，不算个人内容（可以截图），本机什么都没写', { timeout: APP_TIMEOUT }, async () => {
    const row = await openToday()
    expect(screen.getAllByTestId('today-amount')).toHaveLength(1)
    const v = within(row).getByTestId('today-amount-value')
    expect(v.textContent).toBe(HIDDEN)
    expect(v.getAttribute('aria-label')).toBe('金额已隐藏')
    // P3-16：显示 **** 时这一行不写"元"
    expect(row.textContent).not.toContain('元')
    expect(within(row).getAllByTestId('example-tag')).toHaveLength(1)
    const eye = within(row).getByTestId('amounts-eye')
    expect(eye.getAttribute('aria-pressed')).toBe('true')
    expect(eye.getAttribute('aria-label')).toBe('显示金额')
    expect(amountAnywhere()).toBeNull()
    expect(lastAsked()).toBe(false)
    expect(screen.queryByTestId('gate-bar')).toBeNull()
    expect(keys()).toEqual([])
    expect([readTodayShown(), readHidden()]).toEqual([false, false])
  })

  it('点眼睛：显示总市值，今日页这时算个人内容（禁止截图）；再点藏回去，又不算了', async () => {
    const row = await openToday()
    fireEvent.click(within(row).getByTestId('amounts-eye'))
    // 点下去的这一刻就算个人内容；确认本人回来之后才画金额
    expect(lastAsked()).toBe(true)
    await settle()
    expect(screen.getByTestId('today-amount-value').textContent).toBe('88,888.88')
    // P3-16 的对照：显示着金额时写"元"；藏回去以后不写
    expect(screen.getByTestId('today-amount').textContent).toContain('88,888.88元')
    expect(window.localStorage.getItem(TODAY_SHOW_KEY)).toBe('1')
    fireEvent.click(within(screen.getByTestId('today-amount')).getByTestId('amounts-eye'))
    expect(screen.getByTestId('today-amount').textContent).not.toContain('元')
    expect(screen.getByTestId('today-amount-value').textContent).toBe(HIDDEN)
    expect(amountAnywhere()).toBeNull()
    expect(lastAsked()).toBe(false)
    expect(window.localStorage.getItem(TODAY_SHOW_KEY)).toBe('0')
  })

  it('持仓页照旧默认显示金额；两页的眼睛各管各的，各记各的', async () => {
    await openToday()
    tab('持仓')
    fireEvent.click(screen.getByTestId('sub-holdings'))
    // 今日页藏着，持仓页照样显示
    expect((await screen.findByTestId('amount-total')).textContent).toBe('88,888.88')
    expect(within(screen.getByTestId('amounts')).getByTestId('amounts-eye').getAttribute('aria-pressed')).toBe('false')
    // 持仓页点眼睛：只藏持仓页，只写持仓页的标记
    fireEvent.click(within(screen.getByTestId('amounts')).getByTestId('amounts-eye'))
    expect(screen.getByTestId('amount-total').textContent).toBe(HIDDEN)
    expect(keys()).toEqual([HIDE_KEY])
    expect(window.localStorage.getItem(HIDE_KEY)).toBe('1')
    // 回今日页点开：今日页显示，持仓页的标记没有被改
    tab('今日')
    fireEvent.click(within(await screen.findByTestId('today-amount')).getByTestId('amounts-eye'))
    await settle()
    expect(screen.getByTestId('today-amount-value').textContent).toBe('88,888.88')
    expect(keys()).toEqual([HIDE_KEY, TODAY_SHOW_KEY])
    expect([window.localStorage.getItem(HIDE_KEY), window.localStorage.getItem(TODAY_SHOW_KEY)]).toEqual(['1', '1'])
    tab('持仓')
    fireEvent.click(screen.getByTestId('sub-holdings'))
    expect((await screen.findByTestId('amount-total')).textContent).toBe(HIDDEN)
    // 持仓页再点开：今日页的标记没有被改
    fireEvent.click(within(screen.getByTestId('amounts')).getByTestId('amounts-eye'))
    expect(screen.getByTestId('amount-total').textContent).toBe('88,888.88')
    expect([window.localStorage.getItem(HIDE_KEY), window.localStorage.getItem(TODAY_SHOW_KEY)]).toEqual(['0', '1'])
    // 本机只有这两个标记，值里没有金额
    const all = keys().map((k) => `${k}=${window.localStorage.getItem(k)}`).join('\n')
    for (const t of AMOUNT_TEXTS) expect([t, all.includes(t)]).toEqual([t, false])
  })

  it('选择记在本机：今日页点开之后重开应用仍显示；藏回去之后重开仍隐藏', async () => {
    const row = await openToday()
    fireEvent.click(within(row).getByTestId('amounts-eye'))
    await settle()
    cleanup()
    await openToday()
    await settle()
    expect(screen.getByTestId('today-amount').textContent).toContain('88,888.88')
    expect(lastAsked()).toBe(true)
    fireEvent.click(within(screen.getByTestId('today-amount')).getByTestId('amounts-eye'))
    cleanup()
    expect(within(await openToday()).getByTestId('today-amount-value').textContent).toBe(HIDDEN)
    expect(lastAsked()).toBe(false)
  })

  it('本机存的值不是 1（被改坏、别的值）一律按隐藏', async () => {
    for (const v of ['0', 'true', '', '88888.88', ' 1']) {
      cleanup()
      window.localStorage.setItem(TODAY_SHOW_KEY, v)
      expect([v, within(await openToday()).getByTestId('today-amount-value').textContent]).toEqual([v, HIDDEN])
    }
  })
})

// ============================================================================ 联网外壳：解锁门
describe('D16 联网：今日页隐藏着不用确认本人；点眼睛之后要确认，过了才显示', () => {
  const mount = () => render(<LiveApp platform={plat} clock={clock} localZone={ZONE} />)
  async function pairThroughUi() {
    fireEvent.change(screen.getByTestId('pair-code'), { target: { value: gw.code } })
    fireEvent.change(screen.getByTestId('pair-name'), { target: { value: '测试机' } })
    fireEvent.click(screen.getByTestId('pair-submit'))
    await settle(80)
    let last = -1
    let still = 0
    for (let i = 0; i < 150 && still < 3; i++) {
      const n = gw.requests.length
      still = n === last ? still + 1 : 0
      last = n
      await settle(20)
    }
  }
  async function until(cond: () => boolean, ms = 3000) {
    for (let t = 0; t < ms && !cond(); t += 20) await settle(20)
    await settle(30)
  }
  const value = () => screen.getByTestId('today-amount-value').textContent
  const eye = () => within(screen.getByTestId('today-amount')).getByTestId('amounts-eye')
  async function opened() {
    mount()
    await settle()
    await pairThroughUi()
    await until(() => screen.queryByTestId('today-amount') !== null)
  }

  it('打开今日页（总市值隐藏着）：解锁器一次都没有被调用，窗口不要求 SECURE，页面上没有金额', async () => {
    await opened()
    expect(gw.amountsRequests).toBeGreaterThan(0)
    expect(value()).toBe(HIDDEN)
    expect(unlockCalls).toBe(0)
    // 配对页本身是要 SECURE 的；到了今日页就不要求了
    expect(lastAsked()).toBe(false)
    expect(screen.queryByTestId('gate-bar')).toBeNull()
    expect(amountAnywhere()).toBeNull()
    expect(keys()).toEqual([])
  })

  it('点眼睛：要求确认本人（一次），通过之后才显示；这时今日页算个人内容', async () => {
    await opened()
    fireEvent.click(eye())
    // 刚点下去的这一刻：已经算个人内容，确认还没回来，金额还没有画
    expect(lastAsked()).toBe(true)
    expect(value()).toBe(HIDDEN)
    expect(amountAnywhere()).toBeNull()
    await until(() => value() !== HIDDEN)
    expect(unlockCalls).toBe(1)
    expect(value()).toBe('88,888.88')
    expect(window.localStorage.getItem(TODAY_SHOW_KEY)).toBe('1')
  })

  it('确认被取消：金额不出现，这一行还在、是 ****；再点眼睛藏回去之后不再要求确认', async () => {
    await opened()
    unlockResult = { ok: false, reason: 'cancelled' }
    fireEvent.click(eye())
    await until(() => screen.queryByTestId('gate-bar') !== null)
    expect(unlockCalls).toBe(1)
    expect(value()).toBe(HIDDEN)
    expect(amountAnywhere()).toBeNull()
    expect(screen.getByTestId('gate-bar').textContent).toContain('你取消了确认')
    // 眼睛还在，状态是"显示中"（等确认）：点它就是藏回去
    expect(eye().getAttribute('aria-pressed')).toBe('false')
    // P3-16：眼睛是"显示"、但两道门没过，盖成 **** 的这一行也不写"元"
    expect(screen.getByTestId('today-amount').textContent).not.toContain('元')
    fireEvent.click(eye())
    await settle(60)
    expect(window.localStorage.getItem(TODAY_SHOW_KEY)).toBe('0')
    expect(screen.queryByTestId('gate-bar')).toBeNull()
    expect(lastAsked()).toBe(false)
    expect(unlockCalls).toBe(1)
    expect(value()).toBe(HIDDEN)
  })

  it('禁止截图还没有确认打开：点了眼睛，确认本人也过了，金额仍然不画', async () => {
    await opened()
    secure.state = 'pending'
    fireEvent.click(eye())
    await settle(200)
    expect(lastAsked()).toBe(true)
    expect(value()).toBe(HIDDEN)
    // P3-16：禁止截图还没确认打开（masked），这一行也不写"元"
    expect(screen.getByTestId('today-amount').textContent).not.toContain('元')
    expect(amountAnywhere()).toBeNull()
    // 禁止截图确认打开之后才画
    secure.state = 'ok'
    fireEvent.click(eye())
    fireEvent.click(eye())
    await until(() => value() !== HIDDEN)
    expect(value()).toBe('88,888.88')
  })

  it('今日页点开过：重开应用仍是"显示"，所以一打开就要确认本人，过了才画', async () => {
    await opened()
    fireEvent.click(eye())
    await until(() => value() !== HIDDEN)
    expect(unlockCalls).toBe(1)
    cleanup()
    unlockCalls = 0
    secure.asked.length = 0
    mount()
    await until(() => screen.queryByTestId('today-amount') !== null && value() !== HIDDEN)
    expect(unlockCalls).toBe(1)
    expect(lastAsked()).toBe(true)
    expect(value()).toBe('88,888.88')
  })

  it('持仓页不变：仍是个人层（要确认、禁止截图），默认显示金额', async () => {
    await opened()
    expect(unlockCalls).toBe(0)
    tab('持仓')
    fireEvent.click(screen.getByTestId('sub-holdings'))
    await until(() => screen.queryByTestId('amount-total') !== null)
    expect(unlockCalls).toBe(1)
    expect(lastAsked()).toBe(true)
    expect(screen.getByTestId('amount-total').textContent).toBe('88,888.88')
  })
})

// ============================================================================ isSensitive 本身没有变
describe('D16 isSensitive 的口径不变：今日页只看传进来的"有没有个人内容"', () => {
  it('今日页：有个人内容算，没有不算；我的持仓始终算', () => {
    expect(isSensitive('today', 'paper', false)).toBe(false)
    expect(isSensitive('today', 'paper', true)).toBe(true)
    expect(isSensitive('ledger', 'holdings', false)).toBe(true)
    expect(isSensitive('ledger', 'paper', false)).toBe(false)
  })
})
