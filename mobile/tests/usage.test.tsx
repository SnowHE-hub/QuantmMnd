import { act, renderHook } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import {
  MAX_VISIT_MS,
  addDwell,
  addOpen,
  beijingDate,
  inSession,
  parseUsage,
  prune,
  sessionOverlapMs,
  summarize,
  useUsage,
  type UsageLog,
  type UsageStore,
} from '../src/app/usage'

// 2026-11-25 是周三，11-28 周六，11-29 周日
const D = (s: string) => new Date(s)
const DAYS = ['2026-11-23', '2026-11-24', '2026-11-25', '2026-11-26', '2026-11-27', '2026-11-30']

describe('使用计数：北京交易时段', () => {
  it('北京日期按 UTC+8 取', () => {
    expect(beijingDate(D('2026-11-25T23:59:59+08:00'))).toBe('2026-11-25')
    expect(beijingDate(D('2026-11-25T16:00:00Z'))).toBe('2026-11-26')
  })

  it('交易日的 09:30 到 11:30、13:00 到 15:00，左闭右开', () => {
    const at = (hm: string) => inSession(D(`2026-11-25T${hm}:00+08:00`), DAYS)
    expect([at('09:29'), at('09:30'), at('11:29'), at('11:30')]).toEqual([false, true, true, false])
    expect([at('12:59'), at('13:00'), at('14:59'), at('15:00')]).toEqual([false, true, true, false])
    expect(at('06:13')).toBe(false)
  })

  it('周末不算；日历里没有的工作日（节假日）不算', () => {
    expect(inSession(D('2026-11-28T10:00:00+08:00'), DAYS)).toBe(false)
    const noThu = DAYS.filter((x) => x !== '2026-11-26')
    expect(inSession(D('2026-11-26T10:00:00+08:00'), noThu)).toBe(false)
    expect(inSession(D('2026-11-26T10:00:00+08:00'), DAYS)).toBe(true)
  })

  it('没有日历，或这一天超出日历范围：按周一到周五算', () => {
    expect(inSession(D('2026-11-25T10:00:00+08:00'), null)).toBe(true)
    expect(inSession(D('2026-11-28T10:00:00+08:00'), null)).toBe(false)
    expect(inSession(D('2026-12-02T10:00:00+08:00'), DAYS)).toBe(true)
    expect(inSession(D('2026-12-05T10:00:00+08:00'), DAYS)).toBe(false)
    expect(inSession(D('2026-11-25T10:00:00+08:00'), [])).toBe(true)
  })

  it('按悉尼的钟看也一样：悉尼 13:00 是北京 10:00', () => {
    expect(inSession(D('2026-11-25T13:00:00+11:00'), DAYS)).toBe(true)
    expect(inSession(D('2026-11-25T07:40:00+11:00'), DAYS)).toBe(false)
  })

  it('一段时间里落在交易时段的毫秒数', () => {
    const m = 60000
    expect(sessionOverlapMs(D('2026-11-25T09:00:00+08:00'), D('2026-11-25T10:00:00+08:00'), DAYS)).toBe(30 * m)
    expect(sessionOverlapMs(D('2026-11-25T11:00:00+08:00'), D('2026-11-25T13:30:00+08:00'), DAYS)).toBe(60 * m)
    expect(sessionOverlapMs(D('2026-11-25T06:00:00+08:00'), D('2026-11-25T06:20:00+08:00'), DAYS)).toBe(0)
    expect(sessionOverlapMs(D('2026-11-28T09:00:00+08:00'), D('2026-11-28T16:00:00+08:00'), DAYS)).toBe(0)
    // 跨北京午夜：前一天 14:50 到后一天 09:40
    expect(sessionOverlapMs(D('2026-11-25T14:50:00+08:00'), D('2026-11-26T09:40:00+08:00'), DAYS)).toBe(20 * m)
  })
})

describe('使用计数：记一次打开、一段停留', () => {
  it('打开记在北京日期上；打开那一刻在交易时段才算交易时段的打开', () => {
    let log: UsageLog = {}
    log = addOpen(log, D('2026-11-25T06:13:00+08:00'), DAYS)
    log = addOpen(log, D('2026-11-25T10:00:00+08:00'), DAYS)
    log = addOpen(log, D('2026-11-26T00:10:00+08:00'), DAYS)
    expect(log['2026-11-25']).toEqual({ opens: 2, opensTrading: 1, ms: 0, msTrading: 0 })
    expect(log['2026-11-26']).toEqual({ opens: 1, opensTrading: 0, ms: 0, msTrading: 0 })
  })

  it('停留记在开始那天；交易时段的部分单列', () => {
    const log = addDwell({}, D('2026-11-25T09:20:00+08:00'), D('2026-11-25T09:40:00+08:00'), DAYS)
    expect(log['2026-11-25']).toEqual({ opens: 0, opensTrading: 0, ms: 20 * 60000, msTrading: 10 * 60000 })
  })

  it('时钟倒走或时长为零：不记；超长的截到上限', () => {
    const a = D('2026-11-25T06:00:00+08:00')
    expect(addDwell({}, a, a, DAYS)).toEqual({})
    expect(addDwell({}, a, new Date(a.getTime() - 5000), DAYS)).toEqual({})
    const long = addDwell({}, a, new Date(a.getTime() + 10 * 3600 * 1000), DAYS)
    expect(long['2026-11-25'].ms).toBe(MAX_VISIT_MS)
    // 截到 08:00 为止，还没到开盘
    expect(long['2026-11-25'].msTrading).toBe(0)
  })

  it('不改传进来的那一份', () => {
    const log: UsageLog = { '2026-11-25': { opens: 1, opensTrading: 0, ms: 0, msTrading: 0 } }
    const next = addOpen(log, D('2026-11-25T10:00:00+08:00'), DAYS)
    expect(log['2026-11-25'].opens).toBe(1)
    expect(next['2026-11-25'].opens).toBe(2)
  })

  it('只留最近 60 天；记打开时顺手清掉更早的', () => {
    const old: UsageLog = { '2026-09-26': { opens: 9, opensTrading: 9, ms: 1, msTrading: 1 }, '2026-09-27': { opens: 1, opensTrading: 0, ms: 0, msTrading: 0 } }
    expect(Object.keys(prune(old, '2026-11-25'))).toEqual(['2026-09-27'])
    const next = addOpen(old, D('2026-11-25T06:00:00+08:00'), DAYS)
    expect(Object.keys(next).sort()).toEqual(['2026-09-27', '2026-11-25'])
    // 手机日期被拨到过未来留下的桶也不留
    expect(prune({ '2027-01-01': { opens: 1, opensTrading: 1, ms: 0, msTrading: 0 } }, '2026-11-25')).toEqual({})
  })
})

describe('使用计数：最近 7 天的合计', () => {
  const log: UsageLog = {
    '2026-11-18': { opens: 50, opensTrading: 50, ms: 1, msTrading: 1 },
    '2026-11-19': { opens: 3, opensTrading: 1, ms: 600000, msTrading: 60000 },
    '2026-11-25': { opens: 2, opensTrading: 1, ms: 300000, msTrading: 0 },
    '2026-11-26': { opens: 9, opensTrading: 9, ms: 1, msTrading: 1 },
  }

  it('只算今天往前 7 天（含今天）；更早的和未来的不算', () => {
    expect(summarize(log, '2026-11-25')).toEqual({ opens: 5, opensTrading: 2, ms: 900000, msTrading: 60000, days: 7, share: 0.4 })
  })

  it('一次都没打开过：占比是空，不是 0', () => {
    expect(summarize({}, '2026-11-25').share).toBeNull()
    expect(summarize(log, '2026-10-01').share).toBeNull()
  })
})

describe('使用计数：读回来的东西', () => {
  it('不合规的整份当作没有；个别字段不对的按 0', () => {
    for (const bad of [null, '', 'x', '[]', '3', 'null']) expect(parseUsage(bad)).toEqual({})
    expect(parseUsage(JSON.stringify({ '2026-11-25': { opens: 2, opensTrading: 'x', ms: -5, msTrading: 7 }, bad: { opens: 1 }, '2026-11-26': 3 }))).toEqual({
      '2026-11-25': { opens: 2, opensTrading: 0, ms: 0, msTrading: 7 },
    })
  })
})

describe('使用计数：挂在应用外壳上', () => {
  const setVisible = (v: boolean) => {
    Object.defineProperty(document, 'visibilityState', { value: v ? 'visible' : 'hidden', configurable: true })
    act(() => void document.dispatchEvent(new Event('visibilitychange')))
  }
  afterEach(() => Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true }))
  const settle = () => act(async () => void (await new Promise((r) => setTimeout(r, 5))))

  function fakeStore(initial: UsageLog = {}) {
    const saved: UsageLog[] = []
    const store: UsageStore = { load: async () => initial, save: async (l) => void saved.push(l) }
    return { store, saved }
  }

  it('打开时记一次并立刻落地；切到后台时补上停留；回到前台再记一次', async () => {
    let now = D('2026-11-25T06:13:00+08:00')
    const { store, saved } = fakeStore()
    const { result } = renderHook(() => useUsage(store, DAYS, () => now))
    await settle()
    expect(saved).toHaveLength(1)
    expect(saved[0]['2026-11-25']).toEqual({ opens: 1, opensTrading: 0, ms: 0, msTrading: 0 })

    now = D('2026-11-25T06:15:00+08:00')
    setVisible(false)
    expect(saved[saved.length - 1]['2026-11-25']).toEqual({ opens: 1, opensTrading: 0, ms: 120000, msTrading: 0 })

    now = D('2026-11-25T10:00:00+08:00')
    setVisible(true)
    now = D('2026-11-25T10:01:00+08:00')
    setVisible(false)
    expect(result.current['2026-11-25']).toEqual({ opens: 2, opensTrading: 1, ms: 180000, msTrading: 60000 })
    expect(saved[saved.length - 1]).toEqual(result.current)
  })

  it('接着已有的计数往上加', async () => {
    const { store, saved } = fakeStore({ '2026-11-25': { opens: 4, opensTrading: 1, ms: 1000, msTrading: 0 } })
    renderHook(() => useUsage(store, DAYS, () => D('2026-11-25T06:13:00+08:00')))
    await settle()
    expect(saved[0]['2026-11-25'].opens).toBe(5)
  })

  it('卸载时补上最后一段停留', async () => {
    let now = D('2026-11-25T06:13:00+08:00')
    const { store, saved } = fakeStore()
    const { unmount } = renderHook(() => useUsage(store, DAYS, () => now))
    await settle()
    now = D('2026-11-25T06:14:00+08:00')
    unmount()
    expect(saved[saved.length - 1]['2026-11-25'].ms).toBe(60000)
  })

  it('一开始就在后台：不记打开', async () => {
    Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true })
    const { store, saved } = fakeStore()
    renderHook(() => useUsage(store, DAYS, () => D('2026-11-25T06:13:00+08:00')))
    await settle()
    expect(saved).toHaveLength(0)
  })

  it('没有给落地的地方：不记', async () => {
    const { result } = renderHook(() => useUsage(null, DAYS))
    await settle()
    expect(result.current).toEqual({})
  })

  it('读不回来也照常记', async () => {
    const saved: UsageLog[] = []
    const store: UsageStore = { load: async () => Promise.reject(new Error('x')), save: async (l) => void saved.push(l) }
    renderHook(() => useUsage(store, DAYS, () => D('2026-11-25T06:13:00+08:00')))
    await settle()
    expect(saved[0]['2026-11-25'].opens).toBe(1)
  })
})
