import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Card, Envelope, SyncState, TodayData } from '../src/contract/types'
import type { Draft } from '../src/components/RecordSheet'
import { loadToday } from '../src/data/snapshot'
import { SCENARIOS } from '../src/fixtures'
import { Today } from '../src/pages/Today'
import { FIXTURE_NAMES, OFFLINE, ONLINE, ZONE, findForbidden, fixture } from './helpers'

function show(
  envelope: Envelope<TodayData> | null,
  opts: { sync?: SyncState; now?: string; onCommit?: (c: Card, d: Draft) => void } = {},
) {
  return render(
    <Today
      envelope={envelope}
      sync={opts.sync ?? ONLINE}
      now={new Date(opts.now ?? '2026-11-26T06:13:00+08:00')}
      localZone={ZONE}
      records={{}}
      onCommit={opts.onCommit ?? (() => undefined)}
    />,
  )
}

const text = () => screen.getByTestId('today').textContent ?? ''

describe('今日页：正常', () => {
  it('顶栏：决策日、下一交易日、倒计时、两个时区的时刻、系统状态', () => {
    show(fixture('ok'))
    const top = screen.getByTestId('today-top').textContent!
    expect(top).toContain('决策日 11-25（周三）')
    expect(top).toContain('下一交易日 11-26')
    expect(top).toContain('距结果可见 3 小时 12 分')
    expect(top).toContain('北京 09:25 / 本地 12:25')
    expect(top).toContain('产物 05:12 到齐')
    expect(top).toContain('冻结 5/5 段 · 实时冻结')
  })

  it('两张卡，各有三个同样的按钮，没有哪个是默认', () => {
    show(fixture('ok'))
    const cards = screen.getAllByTestId('today-card')
    expect(cards).toHaveLength(2)
    expect(text()).toContain('需要你决定（2）')
    for (const c of cards) {
      const btns = within(c).getAllByRole('button')
      expect(btns.map((b) => b.textContent)).toEqual(['照做', '不照做', '部分照做'])
      expect(new Set(btns.map((b) => b.className)).size).toBe(1)
      expect(btns.every((b) => !(b as HTMLButtonElement).disabled)).toBe(true)
      expect(c.textContent).toContain('你实际做了什么')
    }
    expect(cards[0].textContent).toContain('纸面调仓')
    expect(cards[0].textContent).toContain('三档合并 30 条：买 16、卖 14')
    expect(cards[1].textContent).toContain('600xxx 示例甲 · 建议卖出 50%')
    expect(cards[1].textContent).toContain('证据 3')
    expect(cards[1].textContent).toContain('反方 2')
  })

  it('不需要你做的、态势、复盘入口都在', () => {
    show(fixture('ok'))
    expect(text()).toContain('持仓 6 只：坚定持有 5')
    expect(text()).toContain('否决 216 只')
    expect(text()).toContain('态势：震荡轮动 · 第 7 天')
    expect(text()).toContain('昨日复盘：3 条建议到期')
    expect(screen.queryByTestId('stale-bar')).toBeNull()
    expect(screen.queryByTestId('offline-bar')).toBeNull()
    expect(screen.queryByTestId('error-state')).toBeNull()
  })

  it('最多先显示 5 张卡，其余进更多', () => {
    const e = fixture('ok')
    const base = e.data!.cards[1]
    e.data!.cards = Array.from({ length: 7 }, (_, i) => ({ ...base, item_id: `pv:x:r${i}` }))
    show(e)
    expect(screen.getAllByTestId('today-card')).toHaveLength(5)
    fireEvent.click(screen.getByText('更多 2 项 ›'))
    expect(screen.getAllByTestId('today-card')).toHaveLength(7)
  })

  it('过了结果可见时刻，按钮旁写明会标为结果可见后', () => {
    show(fixture('ok'), { now: '2026-11-26T09:40:00+08:00' })
    expect(screen.getByTestId('today-top').textContent).toContain('结果已经可见')
    for (const c of screen.getAllByTestId('today-card')) {
      expect(c.textContent).toContain('现在记录会标为结果可见后')
    }
  })
})

describe('今日页：空', () => {
  it('写出没有的原因，以及缺失的那一段', () => {
    show(fixture('empty'), { now: '2026-11-20T04:45:00+08:00' })
    const empty = screen.getByTestId('empty-state').textContent!
    expect(empty).toContain('今天没有需要你做的事')
    expect(empty).toContain('不是调仓日，下次调仓 11-25')
    expect(empty).toContain('持仓 6 只都是坚定持有')
    expect(screen.getByTestId('section-state').textContent).toBe('大脑标记：缺失（当天没有生成备忘）')
    expect(screen.getByTestId('today-top').textContent).toContain('冻结 4/5 段')
    expect(screen.queryAllByTestId('today-card')).toHaveLength(0)
  })
})

describe('今日页：产物晚到', () => {
  it('顶栏写几点才到、离结果可见还有几分钟，并原样显示服务器的说明', () => {
    show(fixture('late'), { now: '2026-11-26T09:22:00+08:00' })
    const top = screen.getByTestId('today-top').textContent!
    expect(top).toContain('产物 12:19 才到（到齐时距结果可见 6 分钟）')
    expect(top).toContain('距结果可见 3 分钟')
    expect(text()).toContain('产物晚到。结果可见时刻之后的记录会标为结果可见后，1 日结果要打折。')
    expect(screen.getAllByTestId('today-card')).toHaveLength(1)
  })
})

describe('今日页：陈旧', () => {
  it('陈旧条在最上面；卡片置灰不可记录并写明原因；不出现今天的说法', () => {
    show(fixture('stale'), { now: '2026-11-24T05:30:00+08:00', sync: { online: true, last_sync_at: '2026-11-23T02:12:00+08:00' } })
    const root = screen.getByTestId('today')
    expect(root.dataset.view).toBe('stale')
    expect(root.firstElementChild).toBe(screen.getByTestId('stale-bar'))
    expect(screen.getByTestId('stale-bar').textContent).toContain('以下是 11-20 的内容，不是今天的。今天应该看到 11-23。')
    expect(screen.getByTestId('today-top').textContent).toContain('机器最后联系：11-23 05:12')
    const card = screen.getByTestId('today-card')
    const btns = within(card).getAllByRole('button').filter((b) => ['照做', '不照做', '部分照做'].includes(b.textContent!))
    expect(btns).toHaveLength(3)
    expect(btns.every((b) => (b as HTMLButtonElement).disabled)).toBe(true)
    expect(card.textContent).toContain('已过记录截止')
    expect(text()).toContain('11-20 的待决定项（不是今天的）')
    expect(text()).not.toContain('需要你决定')
    expect(text()).not.toContain('今天的内容到此为止')
  })

  it('status 写着 ok 但日期不对，同样当陈旧显示', () => {
    const e = fixture('ok')
    e.expected_as_of = '2026-11-26'
    show(e)
    expect(screen.getByTestId('today').dataset.view).toBe('stale')
    expect(screen.getByTestId('stale-bar')).toBeTruthy()
    for (const c of screen.getAllByTestId('today-card')) {
      const btns = within(c).getAllByRole('button')
      expect(btns.every((b) => (b as HTMLButtonElement).disabled)).toBe(true)
    }
  })

  it('已过截止的卡可以点仍要记为 late', () => {
    show(fixture('stale'), { now: '2026-11-24T05:30:00+08:00' })
    fireEvent.click(screen.getByText('仍要记为 late ›'))
    const btns = within(screen.getByTestId('today-card')).getAllByRole('button')
    expect(btns.some((b) => !(b as HTMLButtonElement).disabled)).toBe(true)
  })
})

describe('今日页：失败、缺失、未知', () => {
  it('失败：显示原因和原文，不显示响应里夹带的旧卡，没有可执行的按钮', () => {
    show(fixture('failed'), { now: '2026-11-24T05:30:00+08:00' })
    expect(screen.getByTestId('today').dataset.view).toBe('failed')
    expect(text()).toContain('昨晚的生产没有完成')
    expect(text()).toContain('今天没有可记录项。不显示旧内容。')
    expect(text()).toContain('FAILED step=download_events rc=2')
    expect(text()).toContain('这里没有执行按钮。补跑要在电脑上做。')
    expect(text()).toContain('上一次成功')
    expect(screen.queryAllByTestId('today-card')).toHaveLength(0)
    expect(text()).not.toContain('不该出现的旧卡')
    expect(screen.queryAllByRole('button')).toHaveLength(0)
  })

  it('缺失：写出原因，没有空白页', () => {
    show(fixture('missing'), { now: '2026-11-24T05:30:00+08:00' })
    expect(screen.getByTestId('today').dataset.view).toBe('missing')
    expect(screen.getByTestId('error-state').dataset.kind).toBe('missing')
    expect(text()).toContain('当日产物不存在')
    expect(text()).toContain('11-23（周一）')
  })

  it('未知：原样显示服务器的话', () => {
    show(fixture('unknown'), { now: '2026-11-24T02:41:00+08:00' })
    expect(screen.getByTestId('error-state').dataset.kind).toBe('unknown')
    expect(text()).toContain('系统正在跑每日任务，稍后再看')
  })

  it('手机上什么都没有：也是缺失，写明原因', () => {
    show(null, { sync: { online: false, last_sync_at: null } })
    expect(screen.getByTestId('today').dataset.view).toBe('missing')
    expect(text()).toContain('手机上还没有同步到任何内容')
    expect(screen.getByTestId('offline-bar').textContent).toContain('还没有成功联系过')
  })

  it('不合契约的响应：按失败显示，不显示里面的内容', () => {
    const snap = loadToday('{"status":"fine","data":{"cards":[{"action":"混进来的内容"}]}}')
    show(snap!.env)
    expect(screen.getByTestId('today').dataset.view).toBe('failed')
    expect(text()).not.toContain('混进来的内容')
  })
})

describe('今日页：机器离线', () => {
  it('离线条写最后联系时刻；内容照常显示并写明同步时刻；可以先点，写明可能成为 late', () => {
    show(fixture('ok'), { sync: OFFLINE })
    expect(screen.getByTestId('offline-bar').textContent).toContain('联系不上家里的电脑。最后联系：11-26 05:12')
    expect(text()).toContain('以下是 11-26 05:12 同步的内容')
    const cards = screen.getAllByTestId('today-card')
    expect(cards).toHaveLength(2)
    for (const c of cards) {
      expect(c.textContent).toContain('可以先点。联网后才提交，时刻以电脑收到为准，可能成为 late。')
      expect(within(c).getAllByRole('button').every((b) => !(b as HTMLButtonElement).disabled)).toBe(true)
    }
  })

  it('离线又陈旧：两条都显示', () => {
    show(fixture('stale'), { sync: OFFLINE, now: '2026-11-24T05:30:00+08:00' })
    expect(screen.getByTestId('stale-bar')).toBeTruthy()
    expect(screen.getByTestId('offline-bar')).toBeTruthy()
  })
})

describe('今日页：某一段的状态', () => {
  it('证据不足的响应带着标签显示', () => {
    const e = fixture('ok')
    e.status = 'insufficient'
    e.reason = '样本不够'
    show(e)
    expect(screen.getByTestId('today').dataset.view).toBe('insufficient')
    expect(text()).toContain('证据不足')
    expect(text()).toContain('样本不够')
  })

  it('态势那一行陈旧时带标签', () => {
    show(fixture('stale'), { now: '2026-11-24T05:30:00+08:00' })
    expect(text()).toContain('陈旧（截至 11-20）')
  })
})

describe('今日页：首页没有任何金额和盈亏数字', () => {
  it.each(SCENARIOS.map((s) => [s.id, s] as const))('%s', (_id, s) => {
    const snap = loadToday(s.raw)
    show(snap ? snap.env : null, { sync: s.sync, now: s.now })
    expect(text()).not.toMatch(/[¥￥$]/)
    expect(text()).not.toMatch(/股数|市值|本金|到手|盈亏|收益率/)
  })
})

describe('今日页：禁用词', () => {
  it.each(SCENARIOS.map((s) => [s.id, s] as const))('%s 的界面文字里没有禁用词', (_id, s) => {
    const snap = loadToday(s.raw)
    show(snap ? snap.env : null, { sync: s.sync, now: s.now })
    expect(findForbidden(document.body.textContent ?? '')).toEqual([])
  })

  it.each(FIXTURE_NAMES)('示例快照 %s 本身没有禁用词', (name) => {
    expect(findForbidden(JSON.stringify(fixture(name)))).toEqual([])
  })
})

describe('记录弹层', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.useRealTimers())

  it('点了之后 5 秒内没有发出；5 秒到了才发出', () => {
    const onCommit = vi.fn()
    show(fixture('ok'), { onCommit })
    fireEvent.click(within(screen.getAllByTestId('today-card')[1]).getByText('不照做'))
    expect(screen.getByRole('dialog').textContent).toContain('不照做')
    expect(screen.getByRole('dialog').textContent).toContain('600xxx 示例甲 · 你实际做了什么？')
    act(() => void vi.advanceTimersByTime(4800))
    expect(onCommit).not.toHaveBeenCalled()
    act(() => void vi.advanceTimersByTime(400))
    expect(onCommit).toHaveBeenCalledTimes(1)
    expect(onCommit.mock.calls[0][0].item_id).toBe('pv:3fa9c1d2e4b5a6f7:r01')
    expect(onCommit.mock.calls[0][1]).toEqual({ did: '不照做', fraction: undefined, falsify_code: undefined, confidence: undefined })
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('撤回：什么都不发出', () => {
    const onCommit = vi.fn()
    show(fixture('ok'), { onCommit })
    fireEvent.click(within(screen.getAllByTestId('today-card')[0]).getByText('照做'))
    act(() => void vi.advanceTimersByTime(2000))
    fireEvent.click(screen.getByText('撤回'))
    act(() => void vi.advanceTimersByTime(10000))
    expect(onCommit).not.toHaveBeenCalled()
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('现在提交：立刻发出，只发一次；可选项带上', () => {
    const onCommit = vi.fn()
    show(fixture('ok'), { onCommit })
    fireEvent.click(within(screen.getAllByTestId('today-card')[1]).getByText('不照做'))
    fireEvent.click(screen.getByText('跌破 MA20'))
    fireEvent.click(screen.getByText('中'))
    fireEvent.click(screen.getByText('现在提交'))
    act(() => void vi.advanceTimersByTime(10000))
    expect(onCommit).toHaveBeenCalledTimes(1)
    expect(onCommit.mock.calls[0][1]).toEqual({ did: '不照做', fraction: undefined, falsify_code: 'below_ma20', confidence: '中' })
  })

  it('改动选项会让撤回窗口重新开始', () => {
    const onCommit = vi.fn()
    show(fixture('ok'), { onCommit })
    fireEvent.click(within(screen.getAllByTestId('today-card')[1]).getByText('照做'))
    act(() => void vi.advanceTimersByTime(4000))
    fireEvent.click(screen.getByText('高'))
    act(() => void vi.advanceTimersByTime(4000))
    expect(onCommit).not.toHaveBeenCalled()
    act(() => void vi.advanceTimersByTime(1200))
    expect(onCommit).toHaveBeenCalledTimes(1)
  })

  it('部分照做：没选比例之前不计时也不能提交；选了才开始', () => {
    const onCommit = vi.fn()
    show(fixture('ok'), { onCommit })
    fireEvent.click(within(screen.getAllByTestId('today-card')[1]).getByText('部分照做'))
    expect((screen.getByText('现在提交') as HTMLButtonElement).disabled).toBe(true)
    act(() => void vi.advanceTimersByTime(8000))
    expect(onCommit).not.toHaveBeenCalled()
    fireEvent.click(screen.getByText('一半'))
    act(() => void vi.advanceTimersByTime(5200))
    expect(onCommit).toHaveBeenCalledTimes(1)
    expect(onCommit.mock.calls[0][1]).toMatchObject({ did: '部分照做', fraction: 0.5 })
  })

  it('离线时弹层写明先进待发队列、尚未写入账本', () => {
    show(fixture('ok'), { sync: OFFLINE })
    fireEvent.click(within(screen.getAllByTestId('today-card')[0]).getByText('照做'))
    expect(screen.getByRole('dialog').textContent).toContain('尚未写入账本')
    expect(screen.getByRole('dialog').textContent).toContain('可能成为 late')
  })

  it('弹层里只有预制短语，没有文字输入框', () => {
    show(fixture('ok'))
    fireEvent.click(within(screen.getAllByTestId('today-card')[0]).getByText('照做'))
    expect(screen.getByRole('dialog').querySelectorAll('input, textarea')).toHaveLength(0)
    expect(findForbidden(screen.getByRole('dialog').textContent ?? '')).toEqual([])
  })
})
