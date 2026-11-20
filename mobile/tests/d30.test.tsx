import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { SecureState } from '../src/native/privacyScreen'

// 主控裁定 D30（批次 3 预登记第 27 节）：手机时间不准和数据不是今天的同时成立时，顶部只显示“手机时间不准”（附怎么改），
// “数据不是今天的”收进系统状态弹层。其余次序不变。

const secure = vi.hoisted(() => ({ state: 'ok' as SecureState }))
vi.mock('../src/native/privacyScreen', () => ({
  useSecureScreen: (sensitive: boolean): SecureState => (sensitive ? secure.state : 'ok'),
}))

import { LiveApp } from '../src/App'
import { resetBackStack } from '../src/app/backstack'
import { RANK, pickBanner, type BannerSpec } from '../src/components/ui'
import { EXAMPLE } from '../src/fixtures'
import { memoryPlatform } from '../src/platform/memory'
import { fakeGateway, type FakeGateway } from './fakeGateway'
import { NOW_OK, ZONE } from './helpers'
import { APP_TIMEOUT } from './timeouts'

const settle = (ms = 20) => act(async () => void (await new Promise((r) => setTimeout(r, ms))))
const until = async (cond: () => boolean, ms = 4000) => {
  for (let t = 0; t < ms && !cond(); t += 20) await settle(20)
}

/** 示例快照的数据日是 11-25；拨到 11-30（周一）早上，应到的是 11-27，手上这份就不是今天的 */
const NOW_STALE = '2026-11-30T06:13:00+08:00'

let now: Date
let gw: FakeGateway
let plat: ReturnType<typeof memoryPlatform>
const clock = () => now

beforeEach(() => {
  resetBackStack()
  secure.state = 'ok'
})
afterEach(() => {
  cleanup()
  resetBackStack()
})

async function setup(at: string) {
  now = new Date(at)
  gw = await fakeGateway(EXAMPLE.OK, clock)
  plat = memoryPlatform(gw.transport, () => now.getTime())
  // 先用对的钟配对、同步一次，手上有一份快照
  render(<LiveApp platform={plat} clock={clock} localZone={ZONE} />)
  await until(() => screen.queryByTestId('pair-code') !== null)
  fireEvent.change(screen.getByTestId('pair-code'), { target: { value: gw.code } })
  fireEvent.change(screen.getByTestId('pair-name'), { target: { value: '测试机' } })
  fireEvent.click(screen.getByTestId('pair-submit'))
  await until(() => plat.store.names().includes('snapshot') && screen.queryByTestId('today') !== null)
  await settle(50)
  cleanup()
}

/** 用拨快 20 分钟的钟重开（网关以时钟不对拒绝同步） */
async function reopen(skewMin: number) {
  const skewed = () => new Date(now.getTime() + skewMin * 60 * 1000)
  render(<LiveApp platform={plat} clock={skewed} localZone={ZONE} />)
  await until(() => screen.queryByTestId('today') !== null)
  await settle(120)
}

/** 打开系统状态弹层，读出列着的几条（编号），再关上 */
function statusNoteIds(): string[] {
  fireEvent.click(screen.getByTestId('status-btn'))
  const ids = screen.queryAllByTestId('status-note').map((x) => x.getAttribute('data-note') ?? '')
  fireEvent.click(within(screen.getByTestId('status-sheet')).getByTestId('sheet-ok'))
  return ids
}

describe('D30：手机时间不准排在数据不是今天的前面', () => {
  it('次序：错误 < 手机时间不准 < 数据不是今天的 < 离线 < 其他；两条同时在时挑手机时间不准', () => {
    expect(RANK.error < RANK.clock && RANK.clock < RANK.stale && RANK.stale < RANK.offline && RANK.offline < RANK.other).toBe(true)
    const stale: BannerSpec = { id: 'stale-bar', kind: 'warn', rank: RANK.stale, title: '这是 11-25 的内容，不是今天的' }
    const clockBar: BannerSpec = { id: 'notice-clock', kind: 'warn', rank: RANK.clock, title: '手机时间不准' }
    const err: BannerSpec = { id: 'error-bar', kind: 'err', rank: RANK.error, title: '失败' }
    expect(pickBanner([stale, clockBar])?.id).toBe('notice-clock')
    expect(pickBanner([clockBar, stale])?.id).toBe('notice-clock')
    expect(pickBanner([stale, clockBar, err])?.id).toBe('error-bar')
  })

  it('数据不是今天的、手机时间又不准：顶部是“手机时间不准”（附怎么改），“数据不是今天的”在系统状态弹层里', { timeout: APP_TIMEOUT }, async () => {
    await setup(NOW_STALE)
    await reopen(20)
    await until(() => screen.queryByTestId('notice-clock') !== null)
    const top = screen.getByTestId('notice-clock')
    expect(top.textContent).toContain('手机时间不准')
    expect(top.textContent).toContain('打开"自动设置时间"后再同步')
    expect(screen.queryByTestId('stale-bar')).toBeNull()
    expect(statusNoteIds()).toContain('stale-bar')
  })

  it('只有数据不是今天的：顶部仍是它', { timeout: APP_TIMEOUT }, async () => {
    await setup(NOW_STALE)
    await reopen(0)
    await until(() => screen.queryByTestId('stale-bar') !== null)
    expect(screen.getByTestId('stale-bar').textContent).toContain('不是今天的')
    expect(screen.queryByTestId('notice-clock')).toBeNull()
  })

  it('只有手机时间不准（数据是今天应到的）：顶部是它', { timeout: APP_TIMEOUT }, async () => {
    await setup(NOW_OK)
    await reopen(20)
    await until(() => screen.queryByTestId('notice-clock') !== null)
    expect(screen.getByTestId('notice-clock').textContent).toContain('手机时间不准')
    expect(screen.queryByTestId('stale-bar')).toBeNull()
    expect(statusNoteIds()).not.toContain('stale-bar')
  })
})
