import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { SecureState } from '../src/native/privacyScreen'

// 主控裁决补充四 D19：眼睛隐藏和禁截图。
// - 今日页：禁截图只跟着"屏幕上有没有个人内容"走（isSensitive）。总市值隐藏、又没有个人持仓卡时可以截图（D16 的测试已经钉住）；
//   有个人持仓卡时，总市值藏着也照样禁截图、要确认本人。
// - 持仓页（个人页）：眼睛把金额藏起来，不解除禁截图（规格 7.1 原文不变）。
// 禁止截图的原生调用换成替身：记下每次被问的是不是"个人内容"。
const secure = vi.hoisted(() => ({ asked: [] as boolean[] }))
vi.mock('../src/native/privacyScreen', () => ({
  useSecureScreen: (s: boolean): SecureState => {
    secure.asked.push(s)
    return 'ok'
  },
}))

import { LiveApp } from '../src/App'
import { HIDDEN, HIDE_KEY, TODAY_SHOW_KEY } from '../src/components/money'
import { EXAMPLE } from '../src/fixtures'
import type { Bundle } from '../src/data/snapshot'
import { memoryPlatform } from '../src/platform/memory'
import type { Unlocker } from '../src/platform/types'
import { fakeGateway, type FakeGateway } from './fakeGateway'
import { NOW_OK, ZONE } from './helpers'
import { APP_TIMEOUT } from './timeouts'

let now: Date
const clock = () => now
let gw: FakeGateway
let unlockCalls: number
const unlocker: Unlocker = {
  unlock: async () => {
    unlockCalls += 1
    return { ok: true }
  },
}

const settle = (ms = 30) => act(async () => void (await new Promise((r) => setTimeout(r, ms))))
const tab = (name: string) => fireEvent.click(Array.from(screen.getByRole('navigation').querySelectorAll('button')).find((b) => b.textContent === name)!)
const lastAsked = () => secure.asked[secure.asked.length - 1]
async function until(cond: () => boolean, ms = 3000) {
  for (let t = 0; t < ms && !cond(); t += 20) await settle(20)
  await settle(30)
}

/** 配对、同步，停在今日页，等总市值那一行出来 */
async function opened(bundle: Bundle) {
  gw = await fakeGateway(bundle, clock)
  gw.amounts.capable = true
  const plat = memoryPlatform(gw.transport, () => now.getTime(), unlocker)
  render(<LiveApp platform={plat} clock={clock} localZone={ZONE} />)
  await settle()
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
  await until(() => screen.queryByTestId('today-amount') !== null)
}
const todayValue = () => screen.getByTestId('today-amount-value').textContent
const todayEye = () => within(screen.getByTestId('today-amount')).getByTestId('amounts-eye')

beforeEach(() => {
  cleanup()
  window.localStorage.clear()
  now = new Date(NOW_OK)
  secure.asked.length = 0
  unlockCalls = 0
})

describe('D19 今日页：禁截图只看屏幕上有没有个人内容', () => {
  it('有个人持仓卡：总市值默认藏着（****），页面照样算个人内容（禁止截图、确认本人）；点开再藏回去，仍然算', { timeout: APP_TIMEOUT }, async () => {
    await opened(EXAMPLE.PERSONAL)
    expect(gw.amountsRequests).toBeGreaterThan(0)
    // 个人持仓卡（示例甲）在屏幕上
    expect(screen.getAllByTestId('today-card').some((c) => c.textContent!.includes('示例甲'))).toBe(true)
    // D16：总市值缺省藏着；D19：有个人卡，所以禁截图、要确认本人
    expect(todayValue()).toBe(HIDDEN)
    expect(lastAsked()).toBe(true)
    expect(unlockCalls).toBe(1)
    fireEvent.click(todayEye())
    await until(() => todayValue() !== HIDDEN)
    expect(todayValue()).toBe('88,888.88')
    expect(lastAsked()).toBe(true)
    fireEvent.click(todayEye())
    await settle()
    expect(todayValue()).toBe(HIDDEN)
    expect(window.localStorage.getItem(TODAY_SHOW_KEY)).toBe('0')
    // 总市值藏回去了，但个人卡还在：仍然禁截图
    expect(lastAsked()).toBe(true)
    expect(secure.asked.slice(-5).every((x) => x)).toBe(true)
  })

  it('没有个人持仓卡、总市值藏着：不算个人内容（可以截图），打开不用确认本人', { timeout: APP_TIMEOUT }, async () => {
    await opened(EXAMPLE.OK)
    expect(screen.getAllByTestId('today-card').some((c) => c.textContent!.includes('示例甲'))).toBe(false)
    expect(todayValue()).toBe(HIDDEN)
    expect(lastAsked()).toBe(false)
    expect(unlockCalls).toBe(0)
  })
})

describe('D19 持仓页：眼睛藏起金额，不解除禁截图', () => {
  it('持仓页点眼睛藏起来：金额全是 ****，窗口仍要求 SECURE；离开再回来仍然是', { timeout: APP_TIMEOUT }, async () => {
    await opened(EXAMPLE.OK)
    tab('持仓')
    fireEvent.click(screen.getByTestId('sub-holdings'))
    await until(() => screen.queryByTestId('amount-total') !== null)
    expect(screen.getByTestId('amount-total').textContent).toBe('88,888.88')
    expect(lastAsked()).toBe(true)
    fireEvent.click(within(screen.getByTestId('amounts')).getByTestId('amounts-eye'))
    await settle()
    expect(screen.getByTestId('amount-total').textContent).toBe(HIDDEN)
    expect(window.localStorage.getItem(HIDE_KEY)).toBe('1')
    // 藏起来之后每一次渲染问的都还是"个人内容"
    const since = secure.asked.length
    await settle(60)
    expect(lastAsked()).toBe(true)
    expect(secure.asked.slice(since).every((x) => x)).toBe(true)
    // 去纸面（不是个人内容）再回来：回来时仍要求 SECURE
    fireEvent.click(screen.getByTestId('sub-paper'))
    await settle()
    expect(lastAsked()).toBe(false)
    fireEvent.click(screen.getByTestId('sub-holdings'))
    await until(() => screen.queryByTestId('amount-total') !== null)
    expect(screen.getByTestId('amount-total').textContent).toBe(HIDDEN)
    expect(lastAsked()).toBe(true)
  })
})
