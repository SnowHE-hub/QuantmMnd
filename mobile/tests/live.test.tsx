import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { SecureState } from '../src/native/privacyScreen'

// 禁止截图的原生调用换成替身（这里一律当作已确认打开；它自己的测试在 secure.test.tsx 和 app.test.tsx）。
const secure = vi.hoisted(() => ({ state: 'ok' as SecureState, asked: [] as boolean[] }))
vi.mock('../src/native/privacyScreen', () => ({
  useSecureScreen: (s: boolean): SecureState => {
    secure.asked.push(s)
    return s ? secure.state : 'ok'
  },
}))

import { LiveApp } from '../src/App'
import { UNLOCK_VALID_MS, useUnlock } from '../src/app/unlock'
import { useRecorder } from '../src/data/recorder'
import { EXAMPLE } from '../src/fixtures'
import { patchFile, withFile } from '../src/fixtures/build'
import { followUpLocalDates } from '../src/app/reminders'
import { parseUsage } from '../src/app/usage'
import { memoryReminders } from '../src/native/reminders'
import { memoryPlatform } from '../src/platform/memory'
import type { Unlocker, UnlockResult } from '../src/platform/types'
import { fakeGateway, type FakeGateway } from './fakeGateway'
import { NOW_OK, P, ZONE, findForbidden, openCard } from './helpers'
import { APP_TIMEOUT } from './timeouts'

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
const tab = (name: string) => fireEvent.click(within(screen.getByRole('navigation')).getByText(name))
/**
 * 设计第二轮：一页只画最重的一条横幅（错误 > 陈旧 > 离线 > 其他）。被挤掉的外壳级提示列在「系统状态」弹层里（点顶栏右边的状态按钮）。
 * 这里把弹层打开、读出那几条提示、再关上。
 */
const statusNotes = (): string => {
  fireEvent.click(screen.getByTestId('status-btn'))
  const t = screen.queryAllByTestId('status-note').map((x) => x.textContent).join('\n')
  fireEvent.click(within(screen.getByTestId('status-sheet')).getByTestId('sheet-ok'))
  return t
}
const mount = () => render(<LiveApp platform={plat} clock={clock} localZone={ZONE} />)

async function pairThroughUi() {
  fireEvent.change(screen.getByTestId('pair-code'), { target: { value: gw.code } })
  fireEvent.change(screen.getByTestId('pair-name'), { target: { value: '测试机' } })
  fireEvent.click(screen.getByTestId('pair-submit'))
  await settle(80)
  // 整套测试一起跑、机器忙的时候 80 毫秒不一定够走完同步（C12 起同步末尾多一步金额）：
  // 等到假网关连续 3 次查看都没有新请求，再往下。
  // P3-15（合入客户端后在两个克隆同时跑全量时复现过）：只看"没有新请求"不够，同步途中手机自己在算的时候也没有请求，
  // 机器忙时这段空档会超过 60 毫秒。所以还要等快照落了地（同步成功的标志），最多仍是 3 秒
  const synced = () => plat.store.names().includes('snapshot')
  let last = -1
  let still = 0
  for (let i = 0; i < 150 && (still < 3 || !synced()); i++) {
    const n = gw.requests.length
    still = n === last ? still + 1 : 0
    last = n
    await settle(20)
  }
}

/** 冷启动要先读几份加密缓存；机器忙的时候慢一些：等到条件成立（最多 3 秒）再往下断言 */
async function settleUntil(cond: () => boolean, ms = 3000) {
  for (let t = 0; t < ms && !cond(); t += 20) await settle(20)
  await settle(30)
}

beforeEach(async () => {
  now = new Date(NOW_OK)
  secure.state = 'ok'
  secure.asked.length = 0
  unlockResult = { ok: true }
  unlockCalls = 0
  gw = await fakeGateway(EXAMPLE.OK, clock)
  plat = memoryPlatform(gw.transport, () => now.getTime(), unlocker)
})

describe('联网模式：配对页', () => {
  it('第一次打开停在配对页，没有任何内容', async () => {
    mount()
    await settle()
    expect(screen.getByTestId('pairing')).toBeTruthy()
    expect(screen.queryByTestId('today')).toBeNull()
    expect(findForbidden(document.body.textContent ?? '')).toEqual([])
  })

  it('配对码写法不对：说明原因，输入框清空，不发请求', async () => {
    mount()
    await settle()
    fireEvent.change(screen.getByTestId('pair-code'), { target: { value: 'not-a-code' } })
    fireEvent.click(screen.getByTestId('pair-submit'))
    await settle()
    expect(screen.getByTestId('pair-error').textContent).toContain('没有配对成功')
    expect((screen.getByTestId('pair-code') as HTMLInputElement).value).toBe('')
    expect(gw.requests).toHaveLength(0)
  })

  it('配对成功之后直接同步并进入今日页；配对码不留在页面上', { timeout: APP_TIMEOUT }, async () => {
    mount()
    await settle()
    await pairThroughUi()
    expect(screen.queryByTestId('pairing')).toBeNull()
    expect(screen.getByTestId('today').textContent).toContain('合并 30 条')
    expect(document.body.textContent).not.toContain(gw.code)
    tab('我')
    expect(screen.getByTestId('me').textContent).toContain('d000000000001')
    expect(screen.getByTestId('me').textContent).toContain('上次同步11-26 09:13')
  })
})

describe('联网模式：持久化之后的冷启动', () => {
  it('关掉再开：不用重新配对，断网也直接看到缓存，并标出离线和上次同步时刻', async () => {
    const first = mount()
    await settle()
    await pairThroughUi()
    first.unmount()
    gw.flags.down = true
    const n = gw.requests.length
    mount()
    await settleUntil(() => screen.queryByTestId('today') !== null)
    expect(screen.queryByTestId('pairing')).toBeNull()
    expect(screen.getByTestId('today').textContent).toContain('合并 30 条')
    expect(screen.getByTestId('offline-bar').textContent).toContain('最后同步 11-26 09:13')
    expect(gw.requests.length).toBe(n)
  })

  it('缓存超过 24 小时：不再显示，提示已经清掉', { timeout: APP_TIMEOUT }, async () => {
    const first = mount()
    await settle()
    await pairThroughUi()
    first.unmount()
    gw.flags.down = true
    now = new Date(now.getTime() + 24 * 3600 * 1000 + 1000)
    mount()
    await settleUntil(() => screen.queryByTestId('today') !== null)
    // 「内容已过期并清除」说明了为什么各页都是空的，排在今日页自己的「暂时没有」前面；系统状态弹层里也列着
    expect(screen.getByTestId('notice-expired').textContent).toContain('超过 24 小时')
    expect(screen.queryByTestId('error-bar')).toBeNull()
    expect(statusNotes()).toContain('内容已过期并清除')
    expect(statusNotes()).toContain('超过 24 小时')
    expect(screen.getByTestId('today').dataset.view).toBe('missing')
    expect(screen.queryAllByTestId('today-card')).toHaveLength(0)
    expect(document.body.textContent).not.toContain('合并 30 条')
  })

  it('离线时记下的待发记录：关掉再开还在，恢复联网后自动发出', { timeout: APP_TIMEOUT }, async () => {
    const first = mount()
    await settle()
    await pairThroughUi()
    gw.flags.down = true
    tab('我')
    fireEvent.click(screen.getByTestId('sync-now'))
    tab('今日')
    // 等条件成立，不靠固定的 60 毫秒（两份克隆并发时这里等过了头，见预登记 20.1）
    await waitFor(() => expect(screen.getByTestId('offline-bar')).toBeTruthy(), { timeout: 10_000 })
    openCard(screen.getAllByTestId('today-card')[0])
    fireEvent.click(within(screen.getAllByTestId('today-card')[0]).getByText('照做'))
    fireEvent.click(screen.getByText('提交'))
    await waitFor(() => expect(within(screen.getAllByTestId('today-card')[0]).getByTestId('receipt').dataset.state).toBe('queued'), { timeout: 10_000 })
    await waitFor(() => expect(plat.store.names()).toContain('queue'), { timeout: 10_000 })
    first.unmount()

    mount()
    await waitFor(() => expect(within(screen.getAllByTestId('today-card')[0]).getByTestId('receipt').dataset.state).toBe('queued'), { timeout: 10_000 })
    tab('我')
    expect(screen.getByTestId('queue-count').textContent).toBe('2 条')
    gw.flags.down = false
    fireEvent.click(screen.getByTestId('sync-now'))
    await waitFor(() => expect(screen.getByTestId('queue-count').textContent).toBe('0 条'), { timeout: 5000 })
    expect(gw.mock.log.map((l) => l.kind)).toEqual(['seen', 'act'])
    expect(plat.store.names()).not.toContain('queue')
    tab('今日')
    const r = within(screen.getAllByTestId('today-card')[0]).getByTestId('receipt')
    expect(r.dataset.state).toBe('sent')
    // 设计第二轮：卡片上只写「已记录：照做」，条数和序号不上卡片
    expect(r.textContent).toContain('已记录：照做')
  })
})

describe('联网模式：时钟偏差和吊销', () => {
  it('手机时间与电脑相差过大：页面顶上给出提示', async () => {
    const first = mount()
    await settle()
    await pairThroughUi()
    first.unmount()
    const skewed = () => new Date(now.getTime() + 20 * 60 * 1000)
    render(<LiveApp platform={plat} clock={skewed} localZone={ZONE} />)
    await settle(80)
    expect(screen.getByTestId('notice-clock').textContent).toContain('手机时间与电脑相差过大')
    expect(screen.queryByTestId('pairing')).toBeNull()
  })

  it('写接口被以 clock 拒绝：卡片上写明原因，顶上也有提示', async () => {
    // 只在写接口上让网关的时钟比手机快 40 分钟
    const orig = plat.transport
    plat.transport = async (req) => {
      if (req.method !== 'POST' || !req.url.startsWith('/m/v1/me/')) return orig(req)
      const keep = now
      now = new Date(keep.getTime() + 40 * 60 * 1000)
      try {
        return await orig(req)
      } finally {
        now = keep
      }
    }
    mount()
    await settle()
    await pairThroughUi()
    expect(screen.queryByTestId('notice-clock')).toBeNull()
    openCard(screen.getAllByTestId('today-card')[0])
    fireEvent.click(within(screen.getAllByTestId('today-card')[0]).getByText('照做'))
    fireEvent.click(screen.getByText('提交'))
    // P3-15：等到卡片上真的出现了电脑拒绝的原因，不固定等 80 毫秒
    await waitFor(() => expect(within(screen.getAllByTestId('today-card')[0]).getByTestId('receipt').textContent).toContain('手机时间与电脑相差过大'), { timeout: 5000 })
    const r = within(screen.getAllByTestId('today-card')[0]).getByTestId('receipt')
    // 时间不对是可以重试的失败：记录留在待发队列里，不丢
    expect(r.dataset.state).toBe('queued')
    expect(r.textContent).toContain('手机时间与电脑相差过大，电脑拒绝了这次请求，没有记录')
    expect(plat.store.names()).toContain('queue')
    expect(screen.getByTestId('notice-clock').textContent).toContain('手机时间与电脑相差过大')
  })

  it('后端 B3：写接口回 503 calendar，卡片上提示服务器暂时无法确定截止时间，记录留在加密队列里；下次同步成功之后用原编号发出', async () => {
    mount()
    await settle()
    await pairThroughUi()
    gw.mock.calendarDown = true
    openCard(screen.getAllByTestId('today-card')[0])
    fireEvent.click(within(screen.getAllByTestId('today-card')[0]).getByText('照做'))
    fireEvent.click(screen.getByText('提交'))
    await settle(120)
    const card = () => within(screen.getAllByTestId('today-card')[0]).getByTestId('receipt')
    expect(card().dataset.state).toBe('queued')
    expect(card().textContent).toContain('服务器暂时无法确定截止时间')
    expect(plat.store.names()).toContain('queue')
    const posts = () => gw.requests.filter((r) => r.path === '/m/v1/me/actions').length
    expect(posts()).toBe(1)
    // 不反复重发：等一会儿，请求数不变
    await settle(150)
    expect(posts()).toBe(1)
    // 同步失败不算"下次同步"：内容没通过核对被拒收（这时仍然在线）
    gw.flags.tamper = 'regime.json'
    tab('我')
    fireEvent.click(screen.getByTestId('sync-now'))
    await waitFor(() => expect(screen.getByTestId('notice-rejected')).toBeTruthy(), { timeout: 5000 })
    await settle(100)
    gw.flags.tamper = null
    expect(posts()).toBe(1)
    // 连不上也不算
    gw.flags.down = true
    tab('我')
    fireEvent.click(screen.getByTestId('sync-now'))
    await settle(300)
    gw.flags.down = false
    expect(posts()).toBe(1)
    // 同步成功一次（服务器这时能定截止时刻了）
    gw.mock.calendarDown = false
    fireEvent.click(screen.getByTestId('sync-now'))
    await waitFor(() => expect(posts()).toBe(2), { timeout: 5000 })
    await waitFor(() => expect(screen.getByTestId('queue-count').textContent).toBe('0 条'), { timeout: 5000 })
    expect(posts()).toBe(2)
    expect(screen.getByTestId('queue-count').textContent).toBe('0 条')
    tab('今日')
    expect(card().dataset.state).toBe('sent')
    expect(gw.mock.log.filter((l) => l.kind === 'act')).toHaveLength(1)
  })

  it('吊销：下一次请求之后回到配对页并写明已清空；存储和密钥都没了', async () => {
    mount()
    await settle()
    await pairThroughUi()
    gw.revoke('d000000000001')
    tab('我')
    fireEvent.click(screen.getByTestId('sync-now'))
    await settle(80)
    expect(screen.getByTestId('pairing')).toBeTruthy()
    expect(screen.getByTestId('revoked-bar').textContent).toContain('这台设备已被吊销')
    expect(document.body.textContent).not.toContain('合并 30 条')
    expect(plat.store.names()).toEqual([])
    expect(await plat.key.has()).toBe(false)
  })
})

describe('联网模式：决策日志读同步下来的 me/decisions.json', () => {
  it('后端 B3：不再标示例数据，显示的就是快照里那一份', async () => {
    mount()
    await settle()
    await pairThroughUi()
    tab('记录')
    await settle()
    expect(screen.queryByTestId('decisions-example')).toBeNull()
    expect(screen.getByTestId('decisions').textContent).not.toContain('示例数据')
    expect(screen.getByTestId('decisions').dataset.view).toBe('ok')
    expect(screen.getByTestId('decisions-window').textContent).toContain('最近 30 个交易日')
    // 设计第二轮：没实现的「过程乘结果」不占位；来源和那句说明在「电脑上的原话」弹层里
    expect(screen.getByTestId('decisions').textContent).not.toContain('过程乘结果')
    fireEvent.click(within(screen.getByTestId('decisions')).getByTestId('raw-words'))
    expect(screen.getByTestId('raw-words-sheet').textContent).toContain('来源：主链加网关日志')
    expect(screen.getByTestId('raw-words-sheet').textContent).toContain('不给 0')
    expect(screen.getAllByTestId('decision-day').length).toBeGreaterThan(0)
  })
})

describe('联网模式：本地提醒、使用计数、设置页（C4）', () => {
  let rem: ReturnType<typeof memoryReminders>
  const mountC4 = () => render(<LiveApp platform={plat} clock={clock} localZone={ZONE} reminders={rem} gatewayLabel="https://gw.test:8443" />)
  const openSettings = () => {
    tab('我')
    fireEvent.click(screen.getByTestId('me-settings'))
  }
  const ops = () => rem.calls.map((c) => c.op)
  beforeEach(() => {
    rem = memoryReminders(() => now.getTime(), true)
  })

  it('同步成功之后：把应有数据的日子交给原生薄层；拿到的是当天应有的数据，告诉它今天不用再提醒', async () => {
    mountC4()
    await settle()
    expect(rem.calls).toEqual([])
    await pairThroughUi()
    await waitFor(() => expect(ops()).toContain('noteFresh'), { timeout: 5000 })
    expect(rem.dates()).toEqual(expect.arrayContaining(['2026-11-26', '2026-11-27']))
    expect(rem.dates()).not.toContain('2026-11-29')
    expect((await rem.status()).lastFreshMs).toBe(now.getTime())
    // 用户没有打开过提醒：同步不会替他打开
    expect((await rem.status()).enabled).toBe(false)
  })

  it('同步下来的数据落后于应到日：不告诉原生薄层"到了"，死人开关到点照常响', async () => {
    now = new Date('2026-11-27T06:00:00+08:00')
    mountC4()
    await settle()
    await pairThroughUi()
    await waitFor(() => expect(ops()).toContain('configure'), { timeout: 5000 })
    await settle(80)
    expect(ops()).not.toContain('noteFresh')
    expect((await rem.status()).lastFreshMs).toBe(0)
  })

  it('同步时保留用户已有的提醒设置，只更新日期名单', async () => {
    await rem.configure({ enabled: true, reminder: '06:50', deadman: '08:10' }, ['2020-01-01'])
    mountC4()
    await settle()
    await pairThroughUi()
    await waitFor(() => expect(ops()).toContain('noteFresh'), { timeout: 5000 })
    expect(await rem.status()).toMatchObject({ enabled: true, reminder: '06:50', deadman: '08:10' })
    expect(rem.dates()).not.toContain('2020-01-01')
  })

  it('断网冷启动只读到缓存、没有同步成功：不动提醒', async () => {
    const first = mountC4()
    await settle()
    await pairThroughUi()
    await waitFor(() => expect(ops()).toContain('noteFresh'), { timeout: 5000 })
    first.unmount()
    rem.calls.length = 0
    gw.flags.down = true
    mountC4()
    await settle(200)
    expect(screen.getByTestId('offline-bar')).toBeTruthy()
    expect(rem.calls).toEqual([])
  })

  it('C11：同步到今天的数据之后，把本地数出的待决定条数交给原生一侧；在手机上记下一条之后条数跟着减', async () => {
    mountC4()
    await settle()
    await pairThroughUi()
    await waitFor(() => expect(rem.calls.filter((c) => c.op === 'notePending').length).toBeGreaterThan(0), { timeout: 5000 })
    const last = () => rem.calls.filter((c) => c.op === 'notePending').pop()!.arg
    const n0 = screen.getAllByTestId('today-card').length
    expect(n0).toBe(3)
    expect(last()).toBe(3)
    tab('今日')
    const card = screen.getAllByTestId('today-card')[0]
    openCard(card)
    fireEvent.click(within(card).getByText('照做'))
    fireEvent.click(screen.getByText('提交'))
    await waitFor(() => expect(last()).toBe(2), { timeout: 5000 })
  })

  it('D15：同步之后把补提醒的日子也交给原生薄层（"日子:应到日"），和应有数据的日子不重', async () => {
    mountC4()
    await settle()
    await pairThroughUi()
    await waitFor(() => expect(ops()).toContain('configure'), { timeout: 5000 })
    const arg = rem.calls.filter((c) => c.op === 'configure').pop()!.arg as { dates: string[]; followups: string[] }
    expect(arg.followups).toEqual(followUpLocalDates(EXAMPLE.OK, now))
    expect(rem.followups()).toEqual(expect.arrayContaining(['2026-11-30:2026-11-28']))
    for (const x of rem.followups()) expect(rem.dates()).not.toContain(x.slice(0, 10))
  })

  it('D15：节前最后一个交易日的待决定项，到下一个交易日早上还没决定：条数照样交给原生一侧（大于 0，会再提醒）；都记完了交的是 0（不提醒）', async () => {
    // 11-26、11-27 休市：11-25 的数据 11-26 早上到，下一个交易日是周一 11-30。现在是 11-30 早上（北京 05:00，悉尼 08:00），还没开盘
    // 这批卡片的截止时间跟着日历走：下一个交易日 11-30 收盘（示例数据里原来写的是 11-26 收盘）
    const OLD = '2026-11-26T15:00:00+08:00'
    expect(Object.values(EXAMPLE.OK.files).some((v) => v.includes(OLD))).toBe(true)
    const moved = { latestRaw: EXAMPLE.OK.latestRaw, files: Object.fromEntries(Object.entries(EXAMPLE.OK.files).map(([k, v]) => [k, v.split(OLD).join('2026-11-30T15:00:00+08:00')])) }
    const holiday = patchFile(moved, `${P}/judge/calendar.json`, (doc) => {
      const data = doc.data as { days: string[] }
      data.days = data.days.filter((x) => x !== '2026-11-26' && x !== '2026-11-27')
    })
    now = new Date('2026-11-30T05:00:00+08:00')
    gw = await fakeGateway(holiday, clock)
    plat = memoryPlatform(gw.transport, () => now.getTime(), unlocker)
    mountC4()
    await settle()
    await pairThroughUi()
    await waitFor(() => expect(rem.calls.filter((c) => c.op === 'notePending').length).toBeGreaterThan(0), { timeout: 5000 })
    const last = () => rem.calls.filter((c) => c.op === 'notePending').pop()!.arg
    // 今天（11-30）是补提醒的日子，不是应有数据的日子
    expect(rem.followups()).toContain('2026-11-30:2026-11-26')
    expect(rem.dates()).not.toContain('2026-11-30')
    // 应到日 11-26 已经不在"应有数据的日子"名单里了（名单只给前两天起的）：所以补提醒的每一项自己带着应到日
    expect(rem.dates()).not.toContain('2026-11-26')
    // 三条都还没决定：交的是 3
    expect(last()).toBe(3)
    // 一条一条记下来：3 → 2 → 1 → 0
    for (const want of [2, 1, 0]) {
      tab('今日')
      // 还没有回执的第一张卡
      const card = screen.getAllByTestId('today-card').find((c) => within(c).queryByTestId('receipt') === null)!
      openCard(card)
      fireEvent.click(within(card).getByText('照做'))
      fireEvent.click(screen.getByText('提交'))
      await waitFor(() => expect(last()).toBe(want), { timeout: 5000 })
    }
  })

  it('C11：数据落后于应到日：不告诉原生一侧条数（不知道今天有几条，提醒不发）', async () => {
    now = new Date('2026-11-27T06:00:00+08:00')
    mountC4()
    await settle()
    await pairThroughUi()
    await waitFor(() => expect(ops()).toContain('configure'), { timeout: 5000 })
    await settle(80)
    expect(ops()).not.toContain('notePending')
  })

  it('同步失败：不动提醒', async () => {
    mountC4()
    await settle()
    await pairThroughUi()
    await waitFor(() => expect(ops()).toContain('noteFresh'), { timeout: 5000 })
    const n = rem.calls.length
    gw.flags.down = true
    tab('我')
    fireEvent.click(screen.getByTestId('sync-now'))
    await settle(200)
    expect(rem.calls.length).toBe(n)
  })

  it('使用计数：打开一次记一次，加密落地在 usage 里；设置页的使用镜显示出来', async () => {
    mountC4()
    await settle()
    await pairThroughUi()
    await waitFor(() => expect(plat.store.names()).toContain('usage'), { timeout: 5000 })
    const got = await plat.store.get('usage')
    const log = parseUsage(got.kind === 'found' ? got.data : null)
    // 北京 11-26 06:13，不在交易时段
    expect(log['2026-11-26']).toMatchObject({ opens: 1, opensTrading: 0 })
    openSettings()
    // 批次 3（3.3）：使用情况是二级页
    fireEvent.click(screen.getByTestId('settings-row-usage'))
    expect(screen.getByTestId('usage').textContent).toContain('最近 7 天打开1 次')
    expect(screen.getByTestId('usage').textContent).toContain('0 次，占 0%')
  })

  it('设置页：设备编号、网关地址、固定声明；在这里保存提醒会带上日期名单', async () => {
    mountC4()
    await settle()
    await pairThroughUi()
    await waitFor(() => expect(ops()).toContain('noteFresh'), { timeout: 5000 })
    openSettings()
    await settle()
    // 批次 3（3.3）：设备编号、网关地址、密钥在 版本 二级页；固定声明在 关于与隐私；上次同步在首页
    expect(screen.getByTestId('settings-last-sync').textContent).not.toContain('没有同步成功过')
    fireEvent.click(screen.getByTestId('settings-row-version'))
    expect(screen.getByTestId('build-info').textContent).toContain('d000000000001')
    expect(screen.getByTestId('build-info').textContent).toContain('https://gw.test:8443')
    // 装机前清单 D4：签名密钥在不在安全硬件里，在这里给人核对（内存实现不在任何硬件里）
    await waitFor(() => expect(screen.getByTestId('key-hardware').textContent).toBe('没有硬件保护（只在系统软件里）'), { timeout: 5000 })
    fireEvent.click(screen.getByTestId('settings-back'))
    fireEvent.click(screen.getByTestId('settings-row-about'))
    expect(screen.getByTestId('fixed-statement').textContent).toContain('没有任何前瞻证据')
    fireEvent.click(screen.getByTestId('settings-back'))
    // 开关即时保存
    fireEvent.click(screen.getByTestId('reminders-enabled'))
    await settle()
    const last = rem.calls.filter((c) => c.op === 'configure').pop()!.arg as { enabled: boolean; dates: string[] }
    expect(last.enabled).toBe(true)
    expect(last.dates).toContain('2026-11-26')
    // 设置页没有个人层内容：不问指纹
    expect(unlockCalls).toBe(0)
  })

  it('P3-1：同步之后名单是满的；钟往回拨、快照按过期清掉之后在设置页保存：原生的名单不变（不写空名单）', async () => {
    const first = mountC4()
    await settle()
    await pairThroughUi()
    await waitFor(() => expect(ops()).toContain('noteFresh'), { timeout: 5000 })
    const dates = [...rem.dates()]
    const followups = [...rem.followups()]
    expect(dates.length).toBeGreaterThan(0)
    expect(followups.length).toBeGreaterThan(0)
    first.unmount()
    // 断网，钟往回拨两小时：缓存按过期处理、快照清掉，手上没有日历
    gw.flags.down = true
    now = new Date(now.getTime() - 2 * 3600 * 1000)
    mountC4()
    await settleUntil(() => screen.queryByTestId('today') !== null)
    expect(screen.queryAllByTestId('today-card')).toHaveLength(0)
    rem.calls.length = 0
    openSettings()
    await settle()
    fireEvent.click(screen.getByTestId('reminders-enabled'))
    await settle()
    const arg = rem.calls.filter((c) => c.op === 'configure').pop()!.arg as { dates?: string[]; followups?: string[] }
    expect(arg.dates).toBeUndefined()
    expect(arg.followups).toBeUndefined()
    expect(rem.dates()).toEqual(dates)
    expect(rem.followups()).toEqual(followups)
  })

  it('P3-1：同步成功了但这一份没有交易日历（日历文件缺了）：同步之后也不把空名单交给原生，原来的名单还在', async () => {
    await rem.configure({ enabled: true, reminder: '07:40', deadman: '09:00' }, ['2026-11-28'], ['2026-11-30:2026-11-28'])
    gw = await fakeGateway(withFile(EXAMPLE.OK, `${P}/judge/calendar.json`, null), clock)
    plat = memoryPlatform(gw.transport, () => now.getTime(), unlocker)
    rem.calls.length = 0
    mountC4()
    await settle()
    await pairThroughUi()
    await waitFor(() => expect(ops()).toContain('configure'), { timeout: 5000 })
    await settle(80)
    const arg = rem.calls.filter((c) => c.op === 'configure').pop()!.arg as { dates?: string[]; followups?: string[] }
    expect(arg.dates).toBeUndefined()
    expect(arg.followups).toBeUndefined()
    expect(rem.dates()).toEqual(['2026-11-28'])
    expect(rem.followups()).toEqual(['2026-11-30:2026-11-28'])
    expect(await rem.status()).toMatchObject({ enabled: true, reminder: '07:40', deadman: '09:00' })
  })

  it.each(['repair', 'wipe'] as const)('%s：确认之后密钥、缓存、待发、使用计数、提醒设置全部清掉，回到配对页并写明电脑那边还要吊销', async (which) => {
    await rem.configure({ enabled: true, reminder: '07:40', deadman: '09:00' })
    mountC4()
    await settle()
    await pairThroughUi()
    await waitFor(() => expect(plat.store.names()).toContain('usage'), { timeout: 5000 })
    expect(await plat.key.has()).toBe(true)
    openSettings()
    fireEvent.click(screen.getByTestId(which))
    // 只点一下不清
    expect(plat.store.names()).toContain('device')
    fireEvent.click(screen.getByTestId('forget-go'))
    await settle(120)
    expect(screen.getByTestId('pairing')).toBeTruthy()
    const bar = screen.getByTestId('wiped-bar').textContent!
    expect(bar).toContain('已经清空')
    expect(bar).toContain('请在电脑上吊销它')
    expect(bar.includes('重新配对')).toBe(which === 'repair')
    expect(screen.queryByTestId('revoked-bar')).toBeNull()
    expect(plat.store.names()).toEqual([])
    expect(await plat.key.has()).toBe(false)
    expect(ops()).toContain('clear')
    expect((await rem.status()).enabled).toBe(false)
    expect(document.body.textContent).not.toContain('合并 30 条')
    // 清空之后没有任何东西被写回去（使用计数、待发队列都不回写）
    await settle(120)
    expect(plat.store.names()).toEqual([])
  })

  it('本机清空之后重开应用：仍是未配对，没有旧内容', async () => {
    const first = mountC4()
    await settle()
    await pairThroughUi()
    await waitFor(() => expect(plat.store.names()).toContain('usage'), { timeout: 5000 })
    openSettings()
    fireEvent.click(screen.getByTestId('wipe'))
    fireEvent.click(screen.getByTestId('forget-go'))
    await settle(120)
    first.unmount()
    mountC4()
    await settle(80)
    expect(screen.getByTestId('pairing')).toBeTruthy()
    expect(screen.queryByTestId('today')).toBeNull()
  })

  it('被吊销：提醒的闹钟和设置也清掉', async () => {
    await rem.configure({ enabled: true, reminder: '07:40', deadman: '09:00' })
    mountC4()
    await settle()
    await pairThroughUi()
    await waitFor(() => expect(ops()).toContain('noteFresh'), { timeout: 5000 })
    gw.revoke('d000000000001')
    tab('我')
    fireEvent.click(screen.getByTestId('sync-now'))
    await waitFor(() => expect(screen.getByTestId('revoked-bar')).toBeTruthy(), { timeout: 5000 })
    await settle(50)
    expect(ops()).toContain('clear')
    expect((await rem.status()).enabled).toBe(false)
    expect(plat.store.names()).toEqual([])
  })
})

describe('Judge C3 的修复：在应用里', () => {
  const ENC8 = new TextEncoder()
  const visible = () => {
    Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true })
    act(() => void document.dispatchEvent(new Event('visibilitychange')))
  }
  const syncs = () => gw.requests.filter((r) => r.path === '/m/v1/sync/latest').length
  const mountWith = (extra: Record<string, unknown> = {}) => render(<LiveApp platform={plat} clock={clock} localZone={ZONE} syncRetryMs={[]} {...extra} />)
  async function ready(extra: Record<string, unknown> = {}) {
    const m = mountWith(extra)
    await settle()
    await pairThroughUi()
    await waitFor(() => expect(document.body.textContent).toContain('合并 30 条'), { timeout: 5000 })
    return m
  }
  const record = async () => {
    openCard(screen.getAllByTestId('today-card')[0])
    fireEvent.click(within(screen.getAllByTestId('today-card')[0]).getByText('照做'))
    fireEvent.click(screen.getByText('提交'))
    await settle(150)
  }
  const firstReceipt = () => within(screen.getAllByTestId('today-card')[0]).getByTestId('receipt')

  it('BL-1：进程一直活着，过了 24 小时回到前台：内容消失，提示缓存已清掉，落地的快照删掉', async () => {
    await ready()
    now = new Date(now.getTime() + 25 * 3600 * 1000)
    gw.flags.down = true
    visible()
    await waitFor(() => expect(statusNotes()).toContain('超过 24 小时'), { timeout: 5000 })
    expect(document.body.textContent).not.toContain('合并 30 条')
    expect(document.body.textContent).not.toContain('纸面调仓 · 30 项')
    expect(screen.getByTestId('notice-expired').textContent).toContain('超过 24 小时')
    expect(plat.store.names()).not.toContain('snapshot')
    expect(plat.store.names()).toContain('device')
    expect(screen.queryByTestId('pairing')).toBeNull()
  })

  it('BL-1：每次显示之前也查：定时器没到点、也没回到前台，点一下标签（重新显示）时过了 24 小时的内容就不画', async () => {
    await ready({ tickMs: 3_600_000 })
    gw.flags.down = true
    tab('我')
    now = new Date(now.getTime() + 25 * 3600 * 1000)
    const n = syncs()
    tab('今日')
    // 这一次显示就已经没有内容（不等定时器、不靠同步）
    expect(document.body.textContent).not.toContain('合并 30 条')
    await waitFor(() => expect(statusNotes()).toContain('超过 24 小时'), { timeout: 5000 })
    await waitFor(() => expect(plat.store.names()).not.toContain('snapshot'), { timeout: 5000 })
    expect(plat.store.names()).toContain('device')
    expect(syncs()).toBe(n)
  })

  it('BL-1：不回到前台也不点任何东西，定时器到点也会查：内容消失', async () => {
    gw.flags.down = false
    await ready({ tickMs: 40 })
    gw.flags.down = true
    now = new Date(now.getTime() + 24 * 3600 * 1000 + 60 * 1000)
    await waitFor(() => expect(statusNotes()).toContain('超过 24 小时'), { timeout: 5000 })
    expect(document.body.textContent).not.toContain('合并 30 条')
    expect(plat.store.names()).not.toContain('snapshot')
  })

  it('BL-1：差一点不到 24 小时，定时器查了也不清', async () => {
    await ready({ tickMs: 40 })
    gw.flags.down = true
    now = new Date(now.getTime() + 24 * 3600 * 1000 - 60 * 1000)
    await settle(200)
    expect(document.body.textContent).toContain('合并 30 条')
    expect(screen.queryByTestId('notice-expired')).toBeNull()
  })

  it('回到前台时同步一次（Judge 的变异 A2）', async () => {
    await ready()
    const n = syncs()
    visible()
    await waitFor(() => expect(syncs()).toBe(n + 1), { timeout: 5000 })
  })

  it('问题 7：应用开着时同步失败，网络恢复后不用人点，自己同步上', async () => {
    await ready({ syncRetryMs: [60] })
    gw.flags.down = true
    tab('我')
    fireEvent.click(screen.getByTestId('sync-now'))
    await settle(30)
    tab('今日')
    await waitFor(() => expect(screen.getByTestId('offline-bar')).toBeTruthy(), { timeout: 5000 })
    gw.flags.down = false
    await waitFor(() => expect(screen.queryByTestId('offline-bar')).toBeNull(), { timeout: 5000 })
  })

  it('问题 9：配对页也要求禁止截图（冷启动进来的、被吊销回来的都一样）', async () => {
    mountWith()
    await settle()
    expect(screen.getByTestId('pairing')).toBeTruthy()
    expect(secure.asked).toContain(true)
    await pairThroughUi()
    await waitFor(() => expect(document.body.textContent).toContain('合并 30 条'), { timeout: 5000 })
    // 进了内容页（今日页没有个人持仓卡）：不再要求
    secure.asked.length = 0
    tab('我')
    expect(secure.asked.every((x) => x === false)).toBe(true)
    gw.revoke('d000000000001')
    fireEvent.click(screen.getByTestId('sync-now'))
    await waitFor(() => expect(screen.getByTestId('revoked-bar')).toBeTruthy(), { timeout: 5000 })
    expect(secure.asked[secure.asked.length - 1]).toBe(true)
  })

  it('BL-2：动作被网关明确拒绝：每一页顶上提示有没记成的记录；决策页列出原因；重开应用后还在；点掉才没', async () => {
    const orig = plat.transport
    let reject = true
    plat.transport = async (req) => {
      if (reject && req.method === 'POST' && req.url === '/m/v1/me/actions') {
        reject = false
        return { status: 422, headers: {}, body: ENC8.encode(JSON.stringify({ status: 'failed', reason: '账本里没有这张卡的这个版本。先同步，再记录。', code: 'version', data: null })) }
      }
      return orig(req)
    }
    const first = await ready()
    await record()
    expect(firstReceipt().dataset.state).toBe('rejected')
    expect(screen.getByTestId('parked-bar').textContent).toContain('有 1 条没记上')
    expect(screen.getByTestId('parked-bar').textContent).toContain('账本里没有它们')
    expect(plat.store.names()).toContain('parked')
    first.unmount()

    mountWith()
    await waitFor(() => expect(screen.getByTestId('parked-bar')).toBeTruthy(), { timeout: 5000 })
    expect(firstReceipt().dataset.state).toBe('rejected')
    tab('记录')
    await settle()
    const item = screen.getByTestId('parked-item')
    expect(item.textContent).toContain('被拒绝')
    expect(item.textContent).toContain('你选的是：照做')
    expect(item.textContent).toContain('原因：账本里没有这张卡的这个版本')
    expect(screen.queryByTestId('parked-retry')).toBeNull()
    fireEvent.click(screen.getByTestId('parked-dismiss'))
    await settle(50)
    expect(screen.queryByTestId('parked')).toBeNull()
    expect(screen.queryByTestId('parked-bar')).toBeNull()
    expect(plat.store.names()).not.toContain('parked')
    // 被拒的没有写进账本
    expect(gw.mock.log.filter((l) => l.kind === 'act')).toHaveLength(0)
  })

  it('BL-2：中继回的 404 网页不算被拒：记录留在加密队列里，卡片上提示连接异常；之后发成', async () => {
    const orig = plat.transport
    let relay = true
    plat.transport = async (req) => {
      if (relay && req.method === 'POST' && req.url === '/m/v1/me/actions') return { status: 404, headers: {}, body: ENC8.encode('<html><h1>404 Not Found</h1></html>') }
      return orig(req)
    }
    await ready()
    await record()
    expect(firstReceipt().dataset.state).toBe('queued')
    expect(firstReceipt().textContent).toContain('连接异常')
    expect(screen.queryByTestId('parked-bar')).toBeNull()
    expect(plat.store.names()).toContain('queue')
    expect(plat.store.names()).not.toContain('parked')
    relay = false
    await waitFor(() => expect(firstReceipt().dataset.state).toBe('sent'), { timeout: 8000 })
    expect(gw.mock.log.filter((l) => l.kind === 'act')).toHaveLength(1)
  }, 12000)

  it('问题 10：合并卡的回执只写进 12/30：今日页和决策页两处都显示"已记 12/30 条"，都不显示成已记录', async () => {
    const orig = plat.transport
    plat.transport = async (req) => {
      const r = await orig(req)
      if (req.method !== 'POST' || req.url !== '/m/v1/me/actions' || r.status !== 200) return r
      const j = JSON.parse(new TextDecoder().decode(r.body)) as { data: { n: number; batch_n: number; items: unknown[] } }
      j.data.n = 12
      j.data.batch_n = 12
      j.data.items = j.data.items.slice(0, 12)
      return { ...r, body: ENC8.encode(JSON.stringify(j)) }
    }
    await ready()
    await record()
    expect(firstReceipt().dataset.state).toBe('partial')
    expect(firstReceipt().textContent).toContain('只记上了 12 / 30 项')
    expect(firstReceipt().textContent).not.toContain('已记录')
    tab('记录')
    await settle()
    const r = within(screen.getByTestId('decisions')).getAllByTestId('receipt')[0]
    expect(r.dataset.state).toBe('partial')
    expect(r.textContent).toContain('只记上了 12 / 30 项')
    expect(r.textContent).not.toContain('已记录')
  })

  it('问题 5：待发队列写盘失败：每一页顶上提示未能保存、请勿关闭应用；写成之后提示消失', async () => {
    await ready()
    gw.flags.down = true
    tab('我')
    fireEvent.click(screen.getByTestId('sync-now'))
    await settle(60)
    tab('今日')
    const put = plat.store.put.bind(plat.store)
    let failing = true
    plat.store.put = async (name, data) => {
      if (failing && name === 'queue') throw new Error('disk full')
      return put(name, data)
    }
    await record()
    expect(firstReceipt().dataset.state).toBe('queued')
    const bar = screen.getByTestId('save-failed')
    expect(bar.textContent).toContain('未能保存到手机上，请勿关闭应用')
    // 设计第二轮：错误横幅是 err 描边加叉形图标（data-banner=err），不再有整块反白的 strong
    expect(bar.dataset.banner).toBe('err')
    expect(bar.querySelector('[data-icon="cross"]')).not.toBeNull()
    expect(plat.store.names()).not.toContain('queue')
    tab('持仓')
    expect(screen.getByTestId('save-failed')).toBeTruthy()
    failing = false
    await waitFor(() => expect(screen.queryByTestId('save-failed')).toBeNull(), { timeout: 8000 })
    expect(plat.store.names()).toContain('queue')
  }, 12000)

  it('问题 6：发成功之后关掉再开：卡片上仍显示已记录，回执加密落地在 receipts 里', async () => {
    const first = await ready()
    await record()
    expect(firstReceipt().dataset.state).toBe('sent')
    expect(plat.store.names()).toContain('receipts')
    first.unmount()
    gw.flags.down = true
    mountWith()
    await settle(100)
    const r = firstReceipt()
    expect(r.dataset.state).toBe('sent')
    expect(r.textContent).toContain('已记录：照做')
    // 已经记过的卡不直接给三个按钮
    expect(within(screen.getAllByTestId('today-card')[0]).queryByText('不照做')).toBeNull()
  })

  it('问题 11：证书错误和连不上的提示不同', async () => {
    mountWith()
    await settle()
    gw.flags.tls = true
    fireEvent.change(screen.getByTestId('pair-code'), { target: { value: gw.code } })
    fireEvent.click(screen.getByTestId('pair-submit'))
    await settle(80)
    expect(screen.getByTestId('pair-error').textContent).toContain('证书没有通过校验')
    gw.flags.tls = false
    gw.flags.down = true
    fireEvent.change(screen.getByTestId('pair-code'), { target: { value: gw.code } })
    fireEvent.click(screen.getByTestId('pair-submit'))
    await settle(80)
    expect(screen.getByTestId('pair-error').textContent).toContain('联系不上家里的电脑')
    expect(screen.getByTestId('pair-error').textContent).not.toContain('证书')
    gw.flags.down = false
    await pairThroughUi()
    await waitFor(() => expect(document.body.textContent).toContain('合并 30 条'), { timeout: 5000 })
    gw.flags.tls = true
    tab('我')
    fireEvent.click(screen.getByTestId('sync-now'))
    await waitFor(() => expect(screen.getByTestId('notice-tls')).toBeTruthy(), { timeout: 5000 })
    expect(screen.getByTestId('notice-tls').textContent).toContain('证书没有通过校验')
    expect(screen.getByTestId('notice-tls').dataset.banner).toBe('err')
  })
})

describe('个人层页面的解锁门', () => {
  async function ready() {
    mount()
    await settle()
    await pairThroughUi()
  }

  it('进个人层页面要先过指纹或锁屏密码确认；通过才显示', async () => {
    await ready()
    expect(unlockCalls).toBe(0)
    tab('持仓')
    fireEvent.click(screen.getByTestId('sub-holdings'))
    expect(screen.getByTestId('holdings').dataset.view).toBe('hidden')
    await settle()
    expect(unlockCalls).toBe(1)
    expect(screen.getByTestId('holdings').dataset.view).toBe('shown')
  })

  it.each([
    ['not_set_up', '没有设置锁屏密码或指纹'],
    ['cancelled', '你取消了确认'],
    ['failed', '确认没有通过'],
    ['unsupported', '系统版本太旧'],
  ] as const)('确认不了（%s）：个人内容不显示，写明原因', async (reason, text) => {
    unlockResult = { ok: false, reason }
    await ready()
    tab('记录')
    await settle()
    expect(screen.getByTestId('decisions').dataset.view).toBe('hidden')
    expect(screen.getByTestId('gate-bar').textContent).toContain(text)
    expect(document.body.textContent).not.toContain('示例乙')
  })

  it('可以再试一次；成功之后 5 分钟内不再问', async () => {
    unlockResult = { ok: false, reason: 'cancelled' }
    await ready()
    tab('记录')
    await settle()
    expect(unlockCalls).toBe(1)
    unlockResult = { ok: true }
    fireEvent.click(screen.getByTestId('unlock-retry'))
    await settle()
    expect(screen.getByTestId('decisions').dataset.view).not.toBe('hidden')
    tab('持仓')
    fireEvent.click(screen.getByTestId('sub-holdings'))
    await settle()
    expect(unlockCalls).toBe(2)
    expect(screen.getByTestId('holdings').dataset.view).toBe('shown')
  })

  it('不涉及个人层的页面不问', async () => {
    await ready()
    for (const t of ['持仓', '记分', '我', '今日']) tab(t)
    await settle()
    expect(unlockCalls).toBe(0)
  })

  it('一次确认管 5 分钟，过了要重新确认；从后台回来时立刻重新判断', async () => {
    let t = 1_000_000
    const u: Unlocker = { unlock: async () => ((unlockCalls += 1), { ok: true }) }
    const { result, rerender } = renderHook(({ req }) => useUnlock(req, u, () => t), { initialProps: { req: true } })
    expect(result.current.unlock.state).toBe('pending')
    await settle(5)
    expect(result.current.unlock.state).toBe('ok')
    expect(unlockCalls).toBe(1)
    t += UNLOCK_VALID_MS - 1
    rerender({ req: true })
    expect(result.current.unlock.state).toBe('ok')
    t += 2
    rerender({ req: true })
    expect(result.current.unlock.state).toBe('pending')
    await settle(5)
    expect(unlockCalls).toBe(2)
    expect(result.current.unlock.state).toBe('ok')
    // 切到后台 6 分钟
    Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true })
    act(() => void document.dispatchEvent(new Event('visibilitychange')))
    t += 6 * 60 * 1000
    Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true })
    act(() => void document.dispatchEvent(new Event('visibilitychange')))
    await settle(5)
    expect(unlockCalls).toBe(3)
  })
})

describe('待发队列的落地（记录器）', () => {
  it('每次变动都存一遍；重开后读回来，回执仍排在动作前面', async () => {
    const saved: unknown[][] = []
    const persistA = { load: async () => [], save: async (items: unknown[]) => void saved.push(items) }
    const g = gw.mock
    const { result, unmount } = renderHook(() => useRecorder(g, false, { persist: persistA }))
    await settle(5)
    const card = { item_id: 'card:2026-11-25:paper_orders', view_ref: { ref_kind: 'freeze', ref: 'a1b2c3d4e5f60718' } }
    await act(async () => {
      await result.current.commit(card, { did: '照做' })
    })
    const last = saved[saved.length - 1] as { kind: string }[]
    expect(last.map((x) => x.kind)).toEqual(['seen', 'act'])
    unmount()

    const persistB = { load: async () => last as never, save: async (items: unknown[]) => void saved.push(items) }
    const { result: r2, rerender } = renderHook(({ online }) => useRecorder(g, online, { persist: persistB }), { initialProps: { online: false } })
    await settle(5)
    expect(r2.current.queued).toBe(2)
    expect(r2.current.records[card.item_id][0].state).toBe('queued')
    act(() => rerender({ online: true }))
    await settle(30)
    expect(g.log.map((l) => l.kind)).toEqual(['seen', 'act'])
    expect(r2.current.records[card.item_id][0].state).toBe('sent')
    expect(saved[saved.length - 1]).toEqual([])
  })
})

describe('颜色：不用红绿表示好坏', () => {
  const root = join(__dirname, '..')
  function walk(dir: string, out: string[] = []): string[] {
    for (const n of readdirSync(dir)) {
      const p = join(dir, n)
      if (statSync(p).isDirectory()) walk(p, out)
      else if (/\.(tsx?|css)$/.test(n)) out.push(p)
    }
    return out
  }
  const files = [...walk(join(root, 'src')), join(root, 'tailwind.config.js')]

  it('样式变量和类名里没有红、绿、涨跌色', () => {
    for (const f of files) {
      const s = readFileSync(f, 'utf8')
      expect([f, /--(ok|bad|up|down)\b|\b(bg|text|border)-(ok|bad|red|green|emerald|rose|lime)(-|\b)|accent-(emerald|rose)/.test(s)]).toEqual([f, false])
    }
  })

  it('颜色值里没有偏红或偏绿的颜色', () => {
    // C12（裁决补充 D3'）：浮动盈亏的红涨绿跌是唯一的例外（--pnl-up、--pnl-down），只许 money.tsx 用、并且一定带 +/− 号，见 tests/c12.test.tsx
    const css = readFileSync(join(root, 'src', 'styles', 'index.css'), 'utf8').replace(/--pnl-(up|down):\s*#[0-9a-f]{6};/gi, '')
    const hexes = [...css.matchAll(/#([0-9a-f]{6})\b/gi)].map((m) => m[1])
    expect(hexes.length).toBeGreaterThan(10)
    for (const h of hexes) {
      const [r, g, b] = [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16))
      const max = Math.max(r, g, b)
      const min = Math.min(r, g, b)
      const sat = max === 0 ? 0 : (max - min) / max
      // 饱和度明显、并且红或绿是唯一的主色：算红色或绿色。琥珀（红绿都高、蓝低）和蓝灰不算。
      const reddish = sat > 0.35 && r === max && r - g > 60 && r - b > 40
      const greenish = sat > 0.35 && g === max && g - r > 40 && g - b > 20
      expect([h, reddish || greenish]).toEqual([h, false])
    }
  })
})

describe('C5：联网模式下的新页面', () => {
  async function ready() {
    mount()
    await settle()
    await pairThroughUi()
    await waitFor(() => expect(document.body.textContent).toContain('合并 30 条'), { timeout: 5000 })
  }

  it('我的持仓：过了解锁门才画，五列，内容来自网关的比例版；页面要求禁止截图', async () => {
    await ready()
    secure.asked.length = 0
    tab('持仓')
    fireEvent.click(screen.getByTestId('sub-holdings'))
    await settle()
    expect(secure.asked).toContain(true)
    expect(unlockCalls).toBe(1)
    expect(screen.getByTestId('holdings').dataset.view).toBe('shown')
    expect(screen.getAllByTestId('holding-row')).toHaveLength(3)
    expect(screen.getByTestId('holdings').textContent).toContain('示例甲')
  })

  it('我的持仓：不重启应用，过了 24 小时再显示时内容消失、落地的那份删掉', async () => {
    await ready()
    gw.flags.down = true
    tab('持仓')
    fireEvent.click(screen.getByTestId('sub-holdings'))
    await settle()
    expect(screen.getAllByTestId('holding-row')).toHaveLength(3)
    now = new Date(now.getTime() + 25 * 3600 * 1000)
    // 换到纸面再换回来：重新显示
    fireEvent.click(screen.getByText('纸面'))
    fireEvent.click(screen.getByTestId('sub-holdings'))
    expect(screen.queryAllByTestId('holding-row')).toHaveLength(0)
    await waitFor(() => expect(plat.store.names()).not.toContain('holdings'), { timeout: 5000 })
  })

  it('今日 › 候选 › 点一只进个股详情，返回；点标签也回到标签本身', async () => {
    await ready()
    fireEvent.click(screen.getByTestId('sub-candidates'))
    fireEvent.click(screen.getAllByTestId('candidate')[0])
    expect(screen.getByTestId('stock-detail').textContent).toContain('001950.SZ')
    expect(screen.getByTestId('fixed-statement')).toBeTruthy()
    fireEvent.click(screen.getByTestId('stock-back'))
    expect(screen.queryByTestId('stock-detail')).toBeNull()
    fireEvent.click(screen.getAllByTestId('candidate')[1])
    tab('记分')
    expect(screen.queryByTestId('stock-detail')).toBeNull()
    expect(screen.getByTestId('scoreboard')).toBeTruthy()
  })

  it('决策 › 对账：对账不问指纹（只有系统自己的运行情况）；复盘写缺失原因', async () => {
    await ready()
    tab('记录')
    await settle()
    fireEvent.click(screen.getByTestId('sub-reconcile'))
    expect(screen.getAllByTestId('cell')).toHaveLength(20)
    tab('今日')
    // C14：今日页的「复盘」子页加回。联网模式下第四块（站长的归因）不画：取它要经网关新路由，列进 C18
    fireEvent.click(screen.getByTestId('sub-review'))
    expect(screen.getByTestId('review')).toBeTruthy()
    expect(screen.queryByTestId('rv-attr')).toBeNull()
  })
})

describe('Judge C4 I-3：清空的确认里报出没记成的记录', () => {
  it('一条被电脑拒绝（版本对不上）、一条待发：确认里分别写出条数', async () => {
    mount()
    await settle()
    await pairThroughUi()
    await waitFor(() => expect(document.body.textContent).toContain('合并 30 条'), { timeout: 5000 })
    // 网关换了一份快照：手上这张卡的版本它不认了，记录会被以 version 拒绝
    await gw.setBundle(EXAMPLE.STALE)
    openCard(screen.getAllByTestId('today-card')[0])
    fireEvent.click(within(screen.getAllByTestId('today-card')[0]).getByText('照做'))
    fireEvent.click(screen.getByText('提交'))
    await settle(150)
    await waitFor(() => expect(screen.getByTestId('parked-bar')).toBeTruthy(), { timeout: 5000 })
    // 再断网记一条：留在待发队列里
    gw.flags.down = true
    tab('我')
    fireEvent.click(screen.getByTestId('sync-now'))
    await settle(60)
    tab('今日')
    openCard(screen.getAllByTestId('today-card')[1])
    fireEvent.click(within(screen.getAllByTestId('today-card')[1]).getByText('照做'))
    fireEvent.click(screen.getByText('提交'))
    await settle(60)
    tab('我')
    fireEvent.click(screen.getByTestId('me-settings'))
    fireEvent.click(screen.getByTestId('wipe'))
    const t = screen.getByTestId('forget-queued').textContent!
    expect(t).toContain('待发 1 条')
    expect(t).toContain('被电脑拒绝 1 条')
    expect(t).toContain('需处理 0 条')
  })
})

describe('Judge C4 I-3：需处理的记录也报出来', () => {
  it('服务器连续 3 次定不了截止时间：移到需处理；清空的确认里写"需处理 1 条"', async () => {
    mount()
    await settle()
    await pairThroughUi()
    await waitFor(() => expect(document.body.textContent).toContain('合并 30 条'), { timeout: 5000 })
    gw.mock.calendarDown = true
    openCard(screen.getAllByTestId('today-card')[0])
    fireEvent.click(within(screen.getAllByTestId('today-card')[0]).getByText('照做'))
    fireEvent.click(screen.getByText('提交'))
    // P3-15：不再固定等 100、150 毫秒，等到动作真的又发了一次再点下一次（机器忙时同步慢，固定等待会让三次点击挤在一次同步里）
    const acts = () => gw.requests.filter((r) => r.method === 'POST' && r.path === '/m/v1/me/actions').length
    await waitFor(() => expect(acts()).toBeGreaterThanOrEqual(1), { timeout: 5000 })
    for (let i = 0; i < 3; i++) {
      const before = acts()
      tab('我')
      fireEvent.click(screen.getByTestId('sync-now'))
      if (i < 2) await waitFor(() => expect(acts()).toBeGreaterThan(before), { timeout: 5000 })
      else await settle(150)
    }
    tab('今日')
    await waitFor(() => expect(screen.getByTestId('parked-bar')).toBeTruthy(), { timeout: 5000 })
    tab('我')
    fireEvent.click(screen.getByTestId('me-settings'))
    fireEvent.click(screen.getByTestId('repair'))
    const t = screen.getByTestId('forget-queued').textContent!
    expect(t).toContain('需处理 1 条')
    expect(t).toContain('被电脑拒绝 0 条')
  })
})
