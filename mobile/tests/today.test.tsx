import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { SyncState } from '../src/contract/types'
import type { Draft } from '../src/components/RecordSheet'
import type { Bundle } from '../src/data/snapshot'
import type { UiCard } from '../src/data/today'
import { EXAMPLE, SCENARIOS } from '../src/fixtures'
import { makeBundle, patchFile, withFile } from '../src/fixtures/build'
import type { SecureState } from '../src/native/privacyScreen'
import { Today } from '../src/pages/Today'
import { NOW_OK, OFFLINE, ONLINE, P, ZONE, findAmounts, findForbidden, modelOf, openCard } from './helpers'

function show(
  bundle: Bundle,
  opts: { sync?: SyncState; now?: string; onCommit?: (c: UiCard, d: Draft) => void; onSeen?: (c: UiCard) => void; secure?: SecureState } = {},
) {
  const now = opts.now ?? NOW_OK
  return render(
    <Today
      model={modelOf(bundle, now)}
      sync={opts.sync ?? ONLINE}
      now={new Date(now)}
      localZone={ZONE}
      records={{}}
      secure={opts.secure ?? 'ok'}
      onCommit={opts.onCommit ?? (() => undefined)}
      onSeen={opts.onSeen}
    />,
  )
}

const text = () => screen.getByTestId('today').textContent ?? ''
const view = () => screen.getByTestId('today').dataset.view
const cards = () => screen.getAllByTestId('today-card')
// C11：记录入口的样子（record 记录 ›、late 记为 late ›、blocked 暂时不能记录，置灰）
const entryOf = (card: HTMLElement) => {
  const r = within(card).getByTestId('card-record') as HTMLButtonElement
  return { kind: r.dataset.entry, text: r.textContent, disabled: r.disabled }
}
// C10.1：卡片默认折叠，先点开（openCard 点开后会核对三个按钮都在），再取三个按钮
const actionButtons = (card: HTMLElement) => {
  openCard(card)
  return within(card)
    .queryAllByRole('button')
    .filter((b) => ['照做', '不照做', '部分照做'].includes(b.textContent ?? '')) as HTMLButtonElement[]
}
const GEN = { gen: '2026-11-26T03:31:40+08:00', updatedAt: '2026-11-26T02:12:00+08:00' }

describe('今日页：正常', () => {
  it('顶栏：决策日、下一交易日、倒计时、两个时区的时刻、系统状态', () => {
    show(EXAMPLE.OK)
    const top = screen.getByTestId('today-top').textContent!
    expect(top).toContain('决策日 11-25（周三）')
    expect(top).toContain('下一交易日 11-26')
    expect(top).toContain('距结果可见 3 小时 12 分')
    expect(top).toContain('北京 09:25 / 本地 12:25')
    expect(top).toContain('产物 05:12 到齐')
    expect(top).toContain('冻结 5/5 段 · 实时冻结')
    expect(screen.queryByTestId('pending-bar')).toBeNull()
  })

  it('待决定项：一张合并卡加两条大脑标记；各有三个同样的按钮，没有哪个是默认', () => {
    show(EXAMPLE.OK)
    expect(cards()).toHaveLength(3)
    expect(text()).toContain('需要你决定（3）')
    for (const c of cards()) {
      const btns = actionButtons(c)
      expect(btns.map((b) => b.textContent)).toEqual(['照做', '不照做', '部分照做'])
      expect(new Set(btns.map((b) => b.className)).size).toBe(1)
      expect(btns.every((b) => !b.disabled)).toBe(true)
      expect(c.textContent).toContain('你实际做了什么')
    }
    expect(cards()[1].textContent).toContain('大脑标记')
    expect(cards()[1].textContent).toContain('示例41（001941.SZ） · 留意风险')
  })

  it('合并卡用后端给的 card_id，不当普通条目：写明点一次记几条，不逐条列出', () => {
    show(EXAMPLE.OK)
    const merged = cards()[0]
    expect(merged.dataset.item).toBe('card:2026-11-25:paper_orders')
    expect(merged.dataset.merged).toBe('1')
    expect(merged.textContent).toContain('纸面调仓')
    expect(merged.textContent).toContain('合并 30 条：买 16、卖 14')
    expect(merged.textContent).toContain('点一次，对这 30 条各记一条同样的决定')
    expect(merged.textContent).not.toContain('605801.SH')
    expect(cards()[1].dataset.merged).toBe('0')
  })

  it('盘前候选不成卡；不需要你做的事原样显示服务器写的句子', () => {
    show(EXAMPLE.OK)
    expect(text()).toContain('盘前候选 10 只，不需要逐条决定')
    expect(text()).toContain('在研究页查看')
    expect(text()).toContain('否决命中 216 条，已排除在候选之外')
    expect(text()).not.toContain('001950.SZ')
    expect(text()).toContain('态势：震荡轮动 · 第 7 天')
    expect(screen.queryByTestId('stale-bar')).toBeNull()
    expect(screen.queryByTestId('offline-bar')).toBeNull()
    expect(screen.queryByTestId('error-state')).toBeNull()
  })

  it('v1 的快照里没有个人持仓卡', () => {
    expect(modelOf(EXAMPLE.OK, NOW_OK).hasPersonal).toBe(false)
    expect(JSON.parse(EXAMPLE.OK.files[`${P}/me/today.json`]).data.personal_cards).toEqual([])
  })

  it('rationale 和 action 为空的卡照常显示，不出现 null 字样', () => {
    show(makeBundle({ D: P, ...GEN, paper: 'none', brain: 'unfrozen', personal: [EXAMPLE.BING] }))
    const c = screen.getByTestId('today-card')
    expect(c.textContent).toContain('示例丙（688593.SH） · 没有写明动作')
    expect(c.textContent).not.toContain('null')
  })

  it('最多先显示 5 张卡，其余进更多', () => {
    const many = Array.from({ length: 7 }, (_, i) => ({ ...EXAMPLE.JIA, item_id: `pv:3fa9c1d2e4b5a6f7:r1${i}` }))
    show(makeBundle({ D: P, ...GEN, paper: 'none', brain: 'unfrozen', personal: many }))
    expect(cards()).toHaveLength(5)
    fireEvent.click(screen.getByText('更多 2 项 ›'))
    expect(cards()).toHaveLength(7)
  })

  it('过了结果可见时刻，按钮旁写明会标为结果可见后', () => {
    show(EXAMPLE.OK, { now: '2026-11-26T09:40:00+08:00' })
    expect(screen.getByTestId('today-top').textContent).toContain('结果已经可见')
    for (const c of cards()) expect(c.textContent).toContain('现在记录会标为结果可见后')
  })

  it('快照里显示上一次的记录状态', () => {
    show(makeBundle({ D: P, ...GEN, paperStatus: '照做' }))
    expect(cards()[0].textContent).toContain('之前已记录：照做')
  })

  it('用户树还没有同步时，合并卡显示但不能记，写明原因；大脑标记只给条数', () => {
    show(withFile(EXAMPLE.OK, `${P}/me/today.json`, null))
    expect(cards()).toHaveLength(1)
    // C11：个人层没有这一项的状态：入口置灰写原因，点不开，也不给"记为 late"
    expect(entryOf(cards()[0])).toEqual({ kind: 'blocked', text: '暂时不能记录', disabled: true })
    expect(actionButtons(cards()[0])).toHaveLength(0)
    expect(cards()[0].textContent).toContain('个人层还没有这一项的记录状态')
    expect(text()).toContain('个人层：缺失')
    expect(text()).toContain('大脑标记 2 条')
  })
})

describe('今日页：个人持仓卡（后端本阶段没有，代码路径留着）', () => {
  it('显示出来，但没有任何记录入口：网关现在不收个人持仓行', () => {
    show(EXAMPLE.PERSONAL)
    const c = cards().find((x) => x.textContent!.includes('示例甲'))!
    expect(c.textContent).toContain('示例甲（605168.SH） · 建议卖出 50%')
    expect(c.textContent).toContain('证据 3')
    expect(within(c).getByTestId('no-record').textContent).toBe('个人持仓的行本阶段还不能在手机上记录')
    expect(actionButtons(c)).toHaveLength(0)
    expect(within(c).queryByTestId('card-record')).toBeNull()
    expect(within(c).queryByText(/记为 late/)).toBeNull()
    expect(modelOf(EXAMPLE.PERSONAL, NOW_OK).hasPersonal).toBe(true)
  })

  it.each(['pending', 'failed'] as const)('禁止截图是 %s 时不画个人卡，写明有几张没显示；公开卡照常', (secure) => {
    show(EXAMPLE.PERSONAL, { secure })
    expect(text()).not.toContain('示例甲')
    expect(text()).not.toContain('605168.SH')
    expect(cards()).toHaveLength(3)
    expect(screen.getByTestId('secure-hidden').textContent).toContain('1 张个人持仓卡没有显示')
  })

  it('确认打开之后才画', () => {
    show(EXAMPLE.PERSONAL, { secure: 'ok' })
    expect(text()).toContain('示例甲（605168.SH）')
    expect(screen.queryByTestId('secure-hidden')).toBeNull()
  })
})

describe('今日页：空', () => {
  it('空状态的原因原样显示服务器写的；没冻结的那一段单列', () => {
    show(EXAMPLE.EMPTY, { now: '2026-11-20T04:45:00+08:00' })
    const empty = screen.getByTestId('empty-state').textContent!
    expect(empty).toContain('今天没有需要你做的事')
    expect(empty).toContain('大脑标记：这一段还没有冻结')
    expect(empty).toContain('产物 11-20 01:47 到齐（北京时间）')
    expect(empty).toContain('账本冻结 4/5 段')
    expect(empty).toContain('有一部分内容不完整')
    expect(text()).toContain('今天不是调仓日，纸面账户没有委托，下一个调仓日 2026-11-25')
    const row = screen.getByTestId('section-state').textContent!
    expect(row).toContain('大脑标记')
    expect(row).toContain('未冻结')
    expect(screen.getByTestId('today-top').textContent).toContain('冻结 4/5 段 · 未冻结')
    expect(screen.queryAllByTestId('today-card')).toHaveLength(0)
  })

  it('空的合并卡不成卡，也不在用户树的 items 里', () => {
    const items = JSON.parse(EXAMPLE.EMPTY.files['2026-11-19/me/today.json']).data.items
    expect(Object.keys(items)).toEqual([])
    expect(modelOf(EXAMPLE.EMPTY, '2026-11-20T04:45:00+08:00').cards).toEqual([])
  })
})

describe('今日页：产物晚到', () => {
  it('到齐时离结果可见不到一小时：顶栏把这个间隔写出来', () => {
    show(EXAMPLE.LATE, { now: '2026-11-26T09:22:00+08:00' })
    const top = screen.getByTestId('today-top').textContent!
    expect(top).toContain('产物 12:19 到齐（到齐时距结果可见 6 分钟）')
    expect(top).toContain('距结果可见 3 分钟')
    expect(modelOf(EXAMPLE.LATE, '2026-11-26T09:22:00+08:00').late).toBe(false)
  })
  it('服务器判定晚于结果可见：琥珀条写明记录都会标为结果可见后', () => {
    show(EXAMPLE.LATE_AFTER, { now: '2026-11-26T09:45:00+08:00' })
    expect(modelOf(EXAMPLE.LATE_AFTER, '2026-11-26T09:45:00+08:00').late).toBe(true)
    expect(text()).toContain('产物在结果可见之后才到')
    expect(screen.getByTestId('today-top').textContent).toContain('到齐时结果已经可见')
  })
})

describe('今日页：收盘之后、应到时刻之前', () => {
  const EVENING = '2026-11-26T19:00:00+08:00'

  it('不显示陈旧，只提示今天的数据还没到、应在几点前到齐', () => {
    show(EXAMPLE.OK, { now: EVENING })
    expect(view()).toBe('ok')
    expect(screen.queryByTestId('stale-bar')).toBeNull()
    expect(screen.getByTestId('pending-bar').textContent).toBe('11-26 的数据还没到，应在 本地 11-27 07:30 前到齐。以下是 11-25 的内容。')
  })

  it('快照里写着可以记，但卡片上的截止时刻已过：手机再比一次，按已过截止处理，可以仍要记为 late', () => {
    show(EXAMPLE.OK, { now: EVENING })
    const c = cards()[0]
    expect(JSON.parse(EXAMPLE.OK.files[`${P}/me/today.json`]).data.items['card:2026-11-25:paper_orders'].recordable.can).toBe(true)
    expect(within(c).getByTestId('blocked-reason').textContent).toBe('已过记录截止（11-26 北京 15:00）。现在记录会标为 late，不进主指标。')
    // C11：入口直接写"记为 late ›"；点开就是三个能用的按钮
    expect(entryOf(c)).toEqual({ kind: 'late', text: '记为 late ›', disabled: false })
    const b = actionButtons(c)
    expect(b).toHaveLength(3)
    expect(b.every((x) => !x.disabled)).toBe(true)
  })

  it('后端 B3：快照里合并卡的 recorded_items、total_items 带到卡片上，显示成部分写入：已记 x/y 条', () => {
    const b = patchFile(EXAMPLE.OK, `${P}/me/today.json`, (d) => {
      const it = (d.data as { items: Record<string, Record<string, unknown>> }).items['card:2026-11-25:paper_orders']
      it.my_status = '部分写入'
      it.recorded_items = 12
      it.total_items = 30
    })
    const m = modelOf(b, NOW_OK).cards[0]
    expect([m.my_status, m.recorded_items, m.total_items]).toEqual(['部分写入', 12, 30])
    show(b)
    const s = within(cards()[0]).getByTestId('my-status').textContent!
    expect(s).toBe('部分写入：已记 12/30 条，这张卡还不算记完')
    expect(text()).not.toContain('之前已记录：照做')
    // 单条的卡没有这两个数
    expect(modelOf(b, NOW_OK).cards[1].recorded_items).toBeNull()
  })

  it('后端 B3：过了截止之后手机改写 recordable，条数不能跟着丢', () => {
    const b = patchFile(EXAMPLE.OK, `${P}/me/today.json`, (d) => {
      const it = (d.data as { items: Record<string, Record<string, unknown>> }).items['card:2026-11-25:paper_orders']
      it.my_status = '部分写入'
      it.recorded_items = 12
      it.total_items = 30
    })
    const m = modelOf(b, EVENING).cards[0]
    expect(m.recordable.can).toBe(false)
    expect([m.recorded_items, m.total_items]).toEqual([12, 30])
    show(b, { now: EVENING })
    expect(within(cards()[0]).getByTestId('my-status').textContent).toContain('已记 12/30 条')
  })

  it('截止前一分钟还可以直接记', () => {
    show(EXAMPLE.OK, { now: '2026-11-26T14:59:00+08:00' })
    expect(actionButtons(cards()[0]).every((b) => !b.disabled)).toBe(true)
    expect(within(cards()[0]).queryByTestId('blocked-reason')).toBeNull()
  })

  it('过了应到时刻（悉尼次日 07:30）数据还没到：这时才算陈旧', () => {
    show(EXAMPLE.OK, { now: '2026-11-27T04:29:00+08:00' })
    expect(view()).toBe('ok')
    document.body.innerHTML = ''
    show(EXAMPLE.OK, { now: '2026-11-27T04:30:00+08:00' })
    expect(view()).toBe('stale')
    expect(screen.getByTestId('stale-bar').textContent).toContain('以下是 11-25 的内容，不是今天的。今天应该看到 11-26。')
  })
})

describe('今日页：陈旧', () => {
  it('电脑标的陈旧：陈旧条在最上面，不出现今天的说法', () => {
    show(EXAMPLE.STALE, { now: '2026-11-24T05:30:00+08:00', sync: { online: true, last_sync_at: '2026-11-23T02:12:00+08:00' } })
    const root = screen.getByTestId('today')
    expect(root.dataset.view).toBe('stale')
    expect(root.firstElementChild).toBe(screen.getByTestId('stale-bar'))
    expect(screen.getByTestId('stale-bar').textContent).toContain('以下是 11-20 的内容，不是今天的。今天应该看到 11-23。')
    expect(screen.getByTestId('today-top').textContent).toContain('机器最后联系：本地 11-23 05:12')
    expect(text()).toContain('11-20 的待决定项（不是今天的）')
    expect(text()).not.toContain('需要你决定')
    expect(text()).not.toContain('今天的内容到此为止')
  })

  it('Judge C2 K-1：整份快照被电脑标了陈旧，应到时刻之前打开也显示陈旧，不显示成数据还没到', () => {
    // 数据日 11-20，应到 11-23；悉尼 11-24 07:00 是北京 04:00，还没到 11-23 那份数据的应到时刻
    show(EXAMPLE.STALE, { now: '2026-11-24T04:00:00+08:00' })
    expect(view()).toBe('stale')
    expect(screen.getByTestId('stale-bar').textContent).toContain('以下是 11-20 的内容，不是今天的')
    expect(screen.queryByTestId('pending-bar')).toBeNull()
  })

  it('Judge C-1：电脑关机几天，快照自己两个日期相等，手机照样判陈旧，按钮置灰', () => {
    show(EXAMPLE.OK, { now: '2026-12-01T10:00:00+08:00' })
    expect(view()).toBe('stale')
    expect(screen.getByTestId('stale-bar').textContent).toContain('以下是 11-25 的内容，不是今天的。今天应该看到 11-30。')
    // 卡片都已过截止：入口写"记为 late ›"，不是普通的"记录 ›"
    for (const c of cards()) expect(entryOf(c)).toEqual({ kind: 'late', text: '记为 late ›', disabled: false })
  })

  it('同一份快照在当天早上是正常的：差别只来自手机时钟', () => {
    show(EXAMPLE.OK, { now: NOW_OK })
    expect(view()).toBe('ok')
  })

  it('主控裁决：陈旧页上没过截止的卡（can=true）置灰，提示等更新后再记，没有别的入口', () => {
    // 造一份陈旧但卡片还没过截止的快照：导出时就落后两天，截止在后天
    const b = makeBundle({ D: '2026-11-25', E: '2026-11-27', gen: '2026-11-28T03:00:00+08:00', updatedAt: '2026-11-26T02:12:00+08:00', paperCan: true })
    const patched = patchFile(b, `${P}/research/paper_orders.json`, (d) => {
      ;(d.data as { act_deadline: string }).act_deadline = '2026-12-31T15:00:00+08:00'
    })
    show(patched, { now: '2026-11-28T10:00:00+08:00' })
    expect(view()).toBe('stale')
    const c = cards()[0]
    expect(within(c).getByTestId('blocked-reason').textContent).toBe('数据未更新，等更新后再记')
    // C11：入口置灰写"暂时不能记录"，点不开（原来点开是三个灰按钮，走不下去）
    expect(entryOf(c)).toEqual({ kind: 'blocked', text: '暂时不能记录', disabled: true })
    fireEvent.click(within(c).getByTestId('card-record'))
    expect(actionButtons(c)).toHaveLength(0)
    expect(within(c).queryByText(/记为 late/)).toBeNull()
  })

  it('主控裁决：已过截止的卡（can=false）可以点仍要记为 late，点了之后按钮才能用', () => {
    show(EXAMPLE.STALE, { now: '2026-11-24T05:30:00+08:00' })
    const c = cards()[0]
    expect(c.textContent).toContain('已经不是最新的决策日。现在记录会标为 late，不进主指标。')
    expect(entryOf(c)).toEqual({ kind: 'late', text: '记为 late ›', disabled: false })
    expect(within(c).queryAllByRole('button').filter((b) => ['照做', '不照做', '部分照做'].includes(b.textContent ?? ''))).toHaveLength(0)
    fireEvent.click(within(c).getByText('记为 late ›'))
    const b = within(c)
      .queryAllByRole('button')
      .filter((x) => ['照做', '不照做', '部分照做'].includes(x.textContent ?? '')) as HTMLButtonElement[]
    expect(b).toHaveLength(3)
    expect(b.every((x) => !x.disabled)).toBe(true)
    expect(c.textContent).toContain('记录前会先对你现在看到的这一版发一条显示回执')
  })

  it('陈旧页上卡片只是被看到时不发显示回执；正常页上停留满 1 秒才发', () => {
    const onSeen = vi.fn()
    const seen: (() => void)[] = []
    vi.stubGlobal(
      'IntersectionObserver',
      class {
        constructor(cb: (e: unknown[]) => void) {
          seen.push(() => cb([{ isIntersecting: true, intersectionRatio: 1 }]))
        }
        observe() {}
        disconnect() {}
      },
    )
    vi.useFakeTimers()
    show(EXAMPLE.OK, { now: '2026-12-01T10:00:00+08:00', onSeen })
    act(() => {
      seen.forEach((f) => f())
      vi.advanceTimersByTime(1500)
    })
    expect(onSeen).not.toHaveBeenCalled()
    document.body.innerHTML = ''
    seen.length = 0
    show(EXAMPLE.OK, { now: NOW_OK, onSeen })
    act(() => {
      seen.forEach((f) => f())
      vi.advanceTimersByTime(900)
    })
    expect(onSeen).not.toHaveBeenCalled()
    act(() => void vi.advanceTimersByTime(200))
    expect(onSeen).toHaveBeenCalledTimes(3)
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })
})

describe('今日页：失败、缺失、未知', () => {
  it('失败：显示原因、服务器写的失败原话和上一次完成的数据日；不显示快照里其他文件的卡；没有可执行的按钮', () => {
    show(EXAMPLE.FAILED, { now: '2026-11-24T05:30:00+08:00' })
    expect(view()).toBe('failed')
    expect(text()).toContain('这一天的数据更新没有完成')
    expect(text()).toContain('今天没有可记录项。不显示旧内容。')
    expect(text()).toContain('机器上的原话：夜间生产失败（原话：FAILED），之后没有见到完成标记')
    expect(text()).toContain('上一次完成的数据日：11-20')
    expect(text()).toContain('这里没有执行按钮。补跑要在电脑上做。')
    expect(screen.queryAllByTestId('today-card')).toHaveLength(0)
    expect(text()).not.toContain('合并 30 条')
    expect(screen.queryAllByRole('button')).toHaveLength(0)
  })

  it('缺失：写出原因，没有空白页', () => {
    show(withFile(EXAMPLE.OK, `${P}/judge/status.json`, null))
    expect(view()).toBe('missing')
    expect(screen.getByTestId('error-state').dataset.kind).toBe('missing')
    expect(text()).toContain('手机上还没有同步到这部分内容')
  })

  it('未知：原样显示服务器的话', () => {
    show(EXAMPLE.UNKNOWN, { now: '2026-11-24T02:41:00+08:00' })
    expect(screen.getByTestId('error-state').dataset.kind).toBe('unknown')
    expect(text()).toContain('查不到这一天数据更新的状态')
    expect(text()).toContain('11-23（周一）')
  })

  it('手机上什么都没有：也是缺失，写明原因', () => {
    show({ latestRaw: null, files: {} }, { sync: { online: false, last_sync_at: null } })
    expect(view()).toBe('missing')
    expect(screen.getByTestId('offline-bar').textContent).toContain('还没有成功联系过')
  })

  it('Judge C-2：status 是 ok 但日期为空，按未知显示，没有可记录的卡', () => {
    for (const field of ['as_of', 'expected_as_of']) {
      document.body.innerHTML = ''
      show(
        patchFile(EXAMPLE.OK, `${P}/judge/status.json`, (d) => {
          d[field] = null
        }),
      )
      expect(view()).toBe('unknown')
      expect(screen.queryAllByTestId('today-card')).toHaveLength(0)
      expect(screen.queryAllByRole('button')).toHaveLength(0)
      expect(text()).toContain('没有写明是哪天的')
    }
  })

  it('没有交易日历：判断不了是不是过期，按未知显示', () => {
    show(withFile(EXAMPLE.OK, `${P}/judge/calendar.json`, null))
    expect(view()).toBe('unknown')
    expect(text()).toContain('手机上没有交易日历')
    expect(screen.queryAllByTestId('today-card')).toHaveLength(0)
  })

  it('Judge C-3：data 是空对象，按失败显示，不白屏、不抛错', () => {
    show(
      patchFile(EXAMPLE.OK, `${P}/judge/status.json`, (d) => {
        d.data = {}
      }),
    )
    expect(view()).toBe('failed')
    expect(text()).toContain('收到的内容结构不对，没有显示')
    expect(screen.queryAllByTestId('today-card')).toHaveLength(0)
  })

  it('Judge C-3：用户树里的项缺 recordable，用户树按失败处理，其余照常，不抛错', () => {
    const b = patchFile(EXAMPLE.OK, `${P}/me/today.json`, (d) => {
      const items = (d.data as { items: Record<string, Record<string, unknown>> }).items
      for (const k of Object.keys(items)) delete items[k].recordable
    })
    show(b)
    expect(view()).toBe('ok')
    expect(cards()).toHaveLength(1)
    expect(entryOf(cards()[0])).toEqual({ kind: 'blocked', text: '暂时不能记录', disabled: true })
    expect(actionButtons(cards()[0])).toHaveLength(0)
    expect(text()).toContain('个人层：失败')
  })

  it('Judge C-3：用户树缺后端 B2 新加的字段（system、no_action 等），同样按失败处理', () => {
    const b = patchFile(EXAMPLE.OK, `${P}/me/today.json`, (d) => {
      delete (d.data as Record<string, unknown>).system
    })
    show(b)
    expect(text()).toContain('个人层：失败')
    expect(text()).toContain('system 缺失')
  })

  it('Judge C-3：研究层的卡缺字段，那一段按失败显示，不抛错', () => {
    const b = patchFile(EXAMPLE.OK, `${P}/research/paper_orders.json`, (d) => {
      delete (d.data as { cards: Record<string, unknown>[] }).cards[0].view_ref
    })
    show(b)
    expect(view()).toBe('ok')
    expect(text()).toContain('纸面调仓：失败')
    expect(text()).not.toContain('合并 30 条')
  })

  it('外层不合契约的响应：按失败显示，不显示里面的内容', () => {
    show(withFile(EXAMPLE.OK, `${P}/judge/status.json`, '{"status":"fine","data":{"cards":[{"action":"混进来的内容"}]}}'))
    expect(view()).toBe('failed')
    expect(text()).not.toContain('混进来的内容')
  })

  it('别的日子的研究层文件不拿来顶替', () => {
    const b = patchFile(EXAMPLE.OK, `${P}/research/paper_orders.json`, (d) => {
      ;(d.data as { decision_date: string }).decision_date = '2026-11-24'
    })
    show(b)
    expect(text()).not.toContain('合并 30 条')
    expect(text()).toContain('手机上这一段是 11-24 的，不是 11-25 的')
  })
})

describe('今日页：机器离线', () => {
  it('离线条写最后联系时刻；内容照常显示并写明同步时刻；可以先点，写明可能成为 late', () => {
    show(EXAMPLE.OK, { sync: OFFLINE })
    expect(screen.getByTestId('offline-bar').textContent).toContain('联系不上家里的电脑。最后联系：本地 11-26 05:12')
    expect(text()).toContain('以下是 本地 11-26 05:12 同步的内容')
    expect(cards()).toHaveLength(3)
    for (const c of cards()) {
      expect(c.textContent).toContain('可以先点。联网后自动提交，时刻以电脑收到为准，可能成为 late。')
      expect(actionButtons(c).every((b) => !b.disabled)).toBe(true)
    }
  })

  it('离线又陈旧：两条都显示', () => {
    show(EXAMPLE.STALE, { sync: OFFLINE, now: '2026-11-24T05:30:00+08:00' })
    expect(screen.getByTestId('stale-bar')).toBeTruthy()
    expect(screen.getByTestId('offline-bar')).toBeTruthy()
  })
})

describe('今日页：各场景都不白屏，首页没有金额和盈亏数字，没有禁用词', () => {
  it.each(SCENARIOS.map((s) => [s.id, s] as const))('%s', (_id, s) => {
    show(s.bundle, { sync: s.sync, now: s.now })
    expect(text().length).toBeGreaterThan(10)
    expect(findAmounts(text())).toEqual([])
    expect(text()).not.toMatch(/盈亏|收益率/)
    expect(findForbidden(document.body.textContent ?? '')).toEqual([])
  })

  it('场景的预期状态', () => {
    const got = Object.fromEntries(SCENARIOS.map((s) => [s.id, modelOf(s.bundle, s.now).view.kind]))
    expect(got).toEqual({
      ok: 'ok',
      personal: 'ok',
      amounts: 'ok',
      empty: 'ok',
      late: 'ok',
      after: 'ok',
      evening: 'ok',
      stale: 'stale',
      expired: 'stale',
      failed: 'failed',
      missing: 'missing',
      unknown: 'unknown',
      offline: 'ok',
      never: 'missing',
      nodate: 'unknown',
      nocal: 'unknown',
      inner: 'failed',
      usersbad: 'ok',
      broken: 'failed',
    })
  })
})

describe('记录弹层', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.useRealTimers())

  it('点了之后 5 秒内没有发出；5 秒到了才发出', () => {
    const onCommit = vi.fn()
    show(EXAMPLE.OK, { onCommit })
    openCard(cards()[1])
    fireEvent.click(within(cards()[1]).getByText('不照做'))
    expect(screen.getByRole('dialog').textContent).toContain('不照做')
    expect(screen.getByRole('dialog').textContent).toContain('示例41（001941.SZ） · 留意风险 · 你实际做了什么？')
    act(() => void vi.advanceTimersByTime(4800))
    expect(onCommit).not.toHaveBeenCalled()
    act(() => void vi.advanceTimersByTime(400))
    expect(onCommit).toHaveBeenCalledTimes(1)
    expect(onCommit.mock.calls[0][0].item_id).toBe('2026-11-25:brain:001941.SZ:caution')
    expect(onCommit.mock.calls[0][1]).toEqual({ did: '不照做', fraction: undefined, falsify_code: undefined, confidence: undefined })
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('合并卡的弹层写明点一次记几条', () => {
    show(EXAMPLE.OK)
    openCard(cards()[0])
    fireEvent.click(within(cards()[0]).getByText('照做'))
    expect(screen.getByRole('dialog').textContent).toContain('对其中 30 条各记一条同样的决定')
  })

  it('撤回：什么都不发出', () => {
    const onCommit = vi.fn()
    show(EXAMPLE.OK, { onCommit })
    openCard(cards()[0])
    fireEvent.click(within(cards()[0]).getByText('照做'))
    act(() => void vi.advanceTimersByTime(2000))
    fireEvent.click(screen.getByText('撤回'))
    act(() => void vi.advanceTimersByTime(10000))
    expect(onCommit).not.toHaveBeenCalled()
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('现在提交：立刻发出，只发一次；可选项带上，代码用增补 W4 的取值', () => {
    const onCommit = vi.fn()
    show(EXAMPLE.OK, { onCommit })
    openCard(cards()[1])
    fireEvent.click(within(cards()[1]).getByText('不照做'))
    fireEvent.click(screen.getByText('20 日内跑输等权池'))
    fireEvent.click(screen.getByText('中'))
    fireEvent.click(screen.getByText('现在提交'))
    act(() => void vi.advanceTimersByTime(10000))
    expect(onCommit).toHaveBeenCalledTimes(1)
    expect(onCommit.mock.calls[0][1]).toEqual({ did: '不照做', fraction: undefined, falsify_code: 'underperform_pool_20d', confidence: '中' })
  })

  it('改动选项会让撤回窗口重新开始', () => {
    const onCommit = vi.fn()
    show(EXAMPLE.OK, { onCommit })
    openCard(cards()[1])
    fireEvent.click(within(cards()[1]).getByText('照做'))
    act(() => void vi.advanceTimersByTime(4000))
    fireEvent.click(screen.getByText('高'))
    act(() => void vi.advanceTimersByTime(4000))
    expect(onCommit).not.toHaveBeenCalled()
    act(() => void vi.advanceTimersByTime(1200))
    expect(onCommit).toHaveBeenCalledTimes(1)
  })

  it('部分照做：没选比例之前不计时也不能提交；选了才开始', () => {
    const onCommit = vi.fn()
    show(EXAMPLE.OK, { onCommit })
    openCard(cards()[1])
    fireEvent.click(within(cards()[1]).getByText('部分照做'))
    expect((screen.getByText('现在提交') as HTMLButtonElement).disabled).toBe(true)
    act(() => void vi.advanceTimersByTime(8000))
    expect(onCommit).not.toHaveBeenCalled()
    fireEvent.click(screen.getByText('一半'))
    act(() => void vi.advanceTimersByTime(5200))
    expect(onCommit).toHaveBeenCalledTimes(1)
    expect(onCommit.mock.calls[0][1]).toMatchObject({ did: '部分照做', fraction: 0.5 })
  })

  it('离线时弹层写明先进待发队列、尚未写入账本、会自动重发', () => {
    show(EXAMPLE.OK, { sync: OFFLINE })
    openCard(cards()[0])
    fireEvent.click(within(cards()[0]).getByText('照做'))
    const t = screen.getByRole('dialog').textContent!
    expect(t).toContain('尚未写入账本')
    expect(t).toContain('可能成为 late')
    expect(t).toContain('会用同一个编号自动重发')
  })

  it('v1 有意不做自由文字：弹层里只有预制短语，没有文字输入框', () => {
    show(EXAMPLE.OK)
    openCard(cards()[0])
    fireEvent.click(within(cards()[0]).getByText('照做'))
    expect(screen.getByRole('dialog').querySelectorAll('input, textarea')).toHaveLength(0)
    expect(findForbidden(screen.getByRole('dialog').textContent ?? '')).toEqual([])
  })
})
