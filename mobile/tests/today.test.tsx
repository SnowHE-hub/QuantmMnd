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
// 设计第二轮：电脑写的原因不上页面，收在"查看电脑上的原话"的弹层里。点开，取弹层里的文字
const rawWords = () => {
  fireEvent.click(screen.getByTestId('error-raw'))
  return screen.getByTestId('error-raw-sheet').textContent ?? ''
}
/** 一页最多一条横幅 */
const banners = () => Array.from(document.querySelectorAll('[data-banner]'))
// 记录入口的样子（record 记录、late 补记、blocked 禁用并写原因）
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
    // 设计第二轮（规格 4.1、4.14.1）：日期写成"11-25 周三"；"下一交易日"、本地时刻、到齐和定稿那一行从概览卡删掉
    expect(top).toContain('决策日 11-25 周三')
    expect(top).not.toContain('下一交易日')
    expect(screen.getByTestId('today-countdown').textContent).toBe('3 小时 12 分后结果可见 · 北京 09:25')
    expect(top).not.toMatch(/本地|到齐|冻结|定稿/)
    // 到齐时刻、定稿几项收进"系统状态"弹层（在外壳里）；数据仍在模型里
    const m = modelOf(EXAMPLE.OK, NOW_OK)
    expect(m.frame!.updated_at).toBe('2026-11-26T02:12:00+08:00')
    expect(m.freeze).toEqual({ frozen: 5, total: 5, state: '实时冻结' })
    expect(screen.queryByTestId('pending-bar')).toBeNull()
    expect(banners()).toHaveLength(0)
  })

  it('待决定项：一张合并卡加两条大脑标记；各有三个同样的按钮，没有哪个是默认', () => {
    show(EXAMPLE.OK)
    expect(cards()).toHaveLength(3)
    expect(text()).toContain('需要你决定')
    expect(screen.getByTestId('today-pending').textContent).toBe('3项待决定')
    for (const c of cards()) {
      const btns = actionButtons(c)
      expect(btns.map((b) => b.textContent)).toEqual(['照做', '不照做', '部分照做'])
      expect(new Set(btns.map((b) => b.className)).size).toBe(1)
      expect(btns.every((b) => !b.disabled)).toBe(true)
      expect(c.textContent).toContain('你实际做了什么')
    }
    // 段名"大脑标记"从卡上删掉（规格 4.14.1）：动作标签已经说明
    expect(cards()[1].textContent).not.toContain('大脑标记')
    expect(cards()[1].querySelector('[data-tag="fill"]')!.textContent).toBe('留意风险')
    expect(cards()[1].textContent).toContain('示例41（001941.SZ） · 留意风险')
  })

  it('合并卡用后端给的 card_id，不当普通条目：写明点一次记几条，不逐条列出', () => {
    show(EXAMPLE.OK)
    const merged = cards()[0]
    expect(merged.dataset.item).toBe('card:2026-11-25:paper_orders')
    expect(merged.dataset.merged).toBe('1')
    expect(merged.textContent).toContain('纸面调仓')
    expect(merged.textContent).toContain('合并 30 条：买 16、卖 14')
    expect(within(merged).getByTestId('card-title').textContent).toBe('纸面调仓 · 30 项合并')
    expect(within(merged).getByTestId('card-reason').textContent).toBe('买 16、卖 14。点一次，对这 30 项记同一个决定。')
    expect(merged.textContent).not.toContain('605801.SH')
    expect(cards()[1].dataset.merged).toBe('0')
  })

  it('盘前候选不成卡；不需要你做的事按规格 4.14.1 写成短句（条数来自服务器写的句子）', () => {
    show(EXAMPLE.OK)
    // 服务器写的原句没有变
    expect(modelOf(EXAMPLE.OK, NOW_OK).noAction.map((x) => x.text)).toEqual(['盘前候选 10 只，不需要逐条决定', '否决命中 216 条，已排除在候选之外'])
    const rows = Array.from(screen.getByTestId('no-action').children).map((x) => x.textContent)
    expect(rows).toEqual(['盘前候选 10 只', '已排除 216 项', '市场态势：震荡轮动 第 7 天'])
    expect(text()).not.toContain('在研究页查看')
    expect(text()).not.toContain('001950.SZ')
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
    fireEvent.click(screen.getByText('更多 2 项'))
    expect(cards()).toHaveLength(7)
  })

  it('过了结果可见时刻，按钮旁写明会标为结果可见后', () => {
    show(EXAMPLE.OK, { now: '2026-11-26T09:40:00+08:00' })
    expect(screen.getByTestId('today-top').textContent).toContain('结果已经可见')
    expect(screen.getByTestId('today-top').textContent).toContain('现在记录不计入主指标')
    for (const c of cards()) expect(within(c).getByTestId('after-visible').textContent).toBe('结果已经可见，现在记的不计入主指标')
  })

  it('快照里显示上一次的记录状态', () => {
    show(makeBundle({ D: P, ...GEN, paperStatus: '照做' }))
    expect(within(cards()[0]).getByTestId('my-status').textContent).toContain('已记录：照做')
    // 已经记过的卡没有实心的"记录"按钮，只有"再记一条"
    expect(within(cards()[0]).queryByTestId('card-record')).toBeNull()
    expect(within(cards()[0]).getByTestId('card-again').textContent).toBe('再记一条')
  })

  it('用户树还没有同步时，合并卡显示但不能记，写明原因；大脑标记只给条数', () => {
    show(withFile(EXAMPLE.OK, `${P}/me/today.json`, null))
    expect(cards()).toHaveLength(1)
    // 个人层没有这一项的状态：按钮禁用并写原因，点不开，也不给"补记"
    expect(entryOf(cards()[0])).toEqual({ kind: 'blocked', text: '暂时不能记', disabled: true })
    fireEvent.click(within(cards()[0]).getByTestId('card-record'))
    expect(actionButtons(cards()[0])).toHaveLength(0)
    expect(within(cards()[0]).queryByText('补记')).toBeNull()
    expect(modelOf(withFile(EXAMPLE.OK, `${P}/me/today.json`, null), NOW_OK).cards[0].recordable.reason).toBe('个人层还没有这一项的记录状态，暂时不能记录')
    expect(within(cards()[0]).getByTestId('blocked-reason').textContent).toBe('个人层暂时没有这一项的记录状态，暂时不能记录')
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
    expect(within(c).queryByText(/补记|记为 late/)).toBeNull()
    expect(c.querySelector('[data-btn="primary"]')).toBeNull()
    expect(modelOf(EXAMPLE.PERSONAL, NOW_OK).hasPersonal).toBe(true)
  })

  it.each(['pending', 'failed'] as const)('禁止截图是 %s 时不画个人卡，写明有几张没显示；公开卡照常', (secure) => {
    show(EXAMPLE.PERSONAL, { secure })
    expect(text()).not.toContain('示例甲')
    expect(text()).not.toContain('605168.SH')
    expect(cards()).toHaveLength(3)
    expect(screen.getByTestId('secure-hidden').textContent).toContain('有 1 项个人内容没显示')
    expect(screen.getByTestId('secure-hidden').textContent).toContain(secure === 'pending' ? '正在确认可以显示个人内容' : '解锁后可见')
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
    expect(empty).toContain('有一部分内容不完整')
    // 设计第二轮（规格 3.10）：空状态不列原因清单；服务器写的原因原样收在"查看原因"的弹层里
    fireEvent.click(screen.getByTestId('empty-reasons'))
    const why = screen.getByTestId('empty-reasons-sheet')
    expect(why.dataset.raw).toBe('1')
    expect(why.textContent).toContain('大脑标记：这一段还没有冻结')
    expect(why.textContent).toContain('产物 11-20 01:47 到齐（北京时间）')
    expect(why.textContent).toContain('账本冻结 4/5 段')
    fireEvent.click(screen.getByTestId('sheet-ok'))
    expect(text()).toContain('今天不是调仓日，纸面账户没有委托，下一个调仓日 2026-11-25')
    const row = screen.getByTestId('section-state').textContent!
    expect(row).toContain('大脑标记')
    expect(row).toContain('当天没有定稿')
    expect(modelOf(EXAMPLE.EMPTY, '2026-11-20T04:45:00+08:00').freeze).toEqual({ frozen: 4, total: 5, state: '未冻结' })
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
    // 到齐时刻那一行从概览卡删掉了（进"系统状态"弹层）；间隔仍能从模型里算出来：到齐 09:19，结果可见 09:25
    const m = modelOf(EXAMPLE.LATE, '2026-11-26T09:22:00+08:00')
    expect(new Date(m.frame!.result_visible_at).getTime() - new Date(m.frame!.updated_at).getTime()).toBe(6 * 60000)
    expect(screen.getByTestId('today-countdown').textContent).toBe('3 分钟后结果可见 · 北京 09:25')
    expect(m.late).toBe(false)
    expect(screen.queryByTestId('late-bar')).toBeNull()
  })
  it('服务器判定晚于结果可见：琥珀条写明记录都会标为结果可见后', () => {
    show(EXAMPLE.LATE_AFTER, { now: '2026-11-26T09:45:00+08:00' })
    expect(modelOf(EXAMPLE.LATE_AFTER, '2026-11-26T09:45:00+08:00').late).toBe(true)
    const bar = screen.getByTestId('late-bar')
    expect(bar.dataset.banner).toBe('warn')
    expect(bar.textContent).toBe('今天的数据到得晚结果已经可见，现在记的不计入主指标。')
    expect(screen.getByTestId('today-top').textContent).toContain('结果已经可见')
    expect(banners()).toHaveLength(1)
  })
})

describe('今日页：收盘之后、应到时刻之前', () => {
  const EVENING = '2026-11-26T19:00:00+08:00'

  it('不显示陈旧，只提示今天的数据还没到、应在几点前到齐', () => {
    show(EXAMPLE.OK, { now: EVENING })
    expect(view()).toBe('ok')
    expect(screen.queryByTestId('stale-bar')).toBeNull()
    // 不再有灰色说明条：这句话在页脚里，跟在数据日后面
    expect(screen.getByTestId('page-foot').textContent).toBe('数据日 11-25 · 11-26 的数据预计 11-27 07:30 前到')
    expect(screen.getByTestId('pending-bar').textContent).toContain('11-26 的数据预计 11-27 07:30 前到')
    expect(banners()).toHaveLength(0)
  })

  it('快照里写着可以记，但卡片上的截止时刻已过：手机再比一次，按已过截止处理，可以仍要记为 late', () => {
    show(EXAMPLE.OK, { now: EVENING })
    const c = cards()[0]
    expect(JSON.parse(EXAMPLE.OK.files[`${P}/me/today.json`]).data.items['card:2026-11-25:paper_orders'].recordable.can).toBe(true)
    // 手机改写后的原因（数据逻辑不变）
    expect(modelOf(EXAMPLE.OK, EVENING).cards[0].recordable).toEqual({ can: false, reason: '已过记录截止（11-26 北京 15:00）。现在记录会标为 late，不进主指标。' })
    // 卡上写固定的一句（规格 4.1、7.3：现在记了算不算主指标，不许收起来）
    expect(within(c).getByTestId('late-note').textContent).toBe('已过截止，补记不计入主指标')
    // 入口直接写"补记"；点开就是三个能用的按钮
    expect(entryOf(c)).toEqual({ kind: 'late', text: '补记', disabled: false })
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
    expect(s).toBe('只记上了 12 / 30 项会自动补完；补完之前这张卡不算记完。')
    expect(text()).not.toContain('已记录：')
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
    expect(within(cards()[0]).getByTestId('my-status').textContent).toContain('只记上了 12 / 30 项')
  })

  it('截止前一分钟还可以直接记', () => {
    show(EXAMPLE.OK, { now: '2026-11-26T14:59:00+08:00' })
    expect(actionButtons(cards()[0]).every((b) => !b.disabled)).toBe(true)
    expect(within(cards()[0]).queryByTestId('blocked-reason')).toBeNull()
    expect(within(cards()[0]).queryByTestId('late-note')).toBeNull()
  })

  it('过了应到时刻（悉尼次日 07:30）数据还没到：这时才算陈旧', () => {
    show(EXAMPLE.OK, { now: '2026-11-27T04:29:00+08:00' })
    expect(view()).toBe('ok')
    document.body.innerHTML = ''
    show(EXAMPLE.OK, { now: '2026-11-27T04:30:00+08:00' })
    expect(view()).toBe('stale')
    expect(screen.getByTestId('stale-bar').textContent).toBe('这是 11-25 的内容，不是今天的今天应该看到 11-26。现在记录会标为补记。')
  })
})

describe('今日页：陈旧', () => {
  it('电脑标的陈旧：陈旧条在最上面，不出现今天的说法', () => {
    show(EXAMPLE.STALE, { now: '2026-11-24T05:30:00+08:00', sync: { online: true, last_sync_at: '2026-11-23T02:12:00+08:00' } })
    const root = screen.getByTestId('today')
    expect(root.dataset.view).toBe('stale')
    expect(root.firstElementChild).toBe(screen.getByTestId('stale-bar'))
    expect(screen.getByTestId('stale-bar').textContent).toBe('这是 11-20 的内容，不是今天的今天应该看到 11-23。现在记录会标为补记。')
    expect(screen.getByTestId('today-countdown').textContent).toBe('等待今天的数据最后同步 11-23 05:12')
    // 陈旧时概览卡左边不是 t1 的大数字
    expect(screen.getByTestId('today-countdown').querySelector('.text-t1')).toBeNull()
    expect(text()).toContain('11-20 的待决定（不是今天的）')
    expect(banners()).toHaveLength(1)
    expect(text()).not.toContain('需要你决定')
    expect(text()).not.toContain('今天的内容到此为止')
  })

  it('Judge C2 K-1：整份快照被电脑标了陈旧，应到时刻之前打开也显示陈旧，不显示成数据还没到', () => {
    // 数据日 11-20，应到 11-23；悉尼 11-24 07:00 是北京 04:00，还没到 11-23 那份数据的应到时刻
    show(EXAMPLE.STALE, { now: '2026-11-24T04:00:00+08:00' })
    expect(view()).toBe('stale')
    expect(screen.getByTestId('stale-bar').textContent).toContain('这是 11-20 的内容，不是今天的')
    expect(screen.queryByTestId('pending-bar')).toBeNull()
  })

  it('Judge C-1：电脑关机几天，快照自己两个日期相等，手机照样判陈旧，按钮置灰', () => {
    show(EXAMPLE.OK, { now: '2026-12-01T10:00:00+08:00' })
    expect(view()).toBe('stale')
    expect(screen.getByTestId('stale-bar').textContent).toBe('这是 11-25 的内容，不是今天的今天应该看到 11-30。现在记录会标为补记。')
    // 卡片都已过截止：入口写"补记"，不是普通的"记录"
    for (const c of cards()) {
      expect(entryOf(c)).toEqual({ kind: 'late', text: '补记', disabled: false })
      expect(within(c).getByTestId('late-note').textContent).toBe('已过截止，补记不计入主指标')
    }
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
    // 禁用的按钮上直接写原因"数据未更新"（规格 4.11）；横幅写"更新后才能记录"；同一句话不在卡上再说一遍
    expect(entryOf(c)).toEqual({ kind: 'blocked', text: '数据未更新', disabled: true })
    expect(screen.getByTestId('stale-bar').textContent).toContain('更新后才能记录')
    expect(within(c).queryByTestId('blocked-reason')).toBeNull()
    fireEvent.click(within(c).getByTestId('card-record'))
    expect(actionButtons(c)).toHaveLength(0)
    expect(within(c).queryByText(/补记|记为 late/)).toBeNull()
    expect(within(c).queryByTestId('late-note')).toBeNull()
  })

  it('主控裁决：已过截止的卡（can=false）可以点仍要记为 late，点了之后按钮才能用', () => {
    show(EXAMPLE.STALE, { now: '2026-11-24T05:30:00+08:00' })
    const c = cards()[0]
    expect(modelOf(EXAMPLE.STALE, '2026-11-24T05:30:00+08:00').cards[0].recordable.reason).toContain('已经不是最新的决策日。现在记录会标为 late，不进主指标。')
    expect(within(c).getByTestId('late-note').textContent).toBe('已过截止，补记不计入主指标')
    expect(entryOf(c)).toEqual({ kind: 'late', text: '补记', disabled: false })
    expect(within(c).queryAllByRole('button').filter((b) => ['照做', '不照做', '部分照做'].includes(b.textContent ?? ''))).toHaveLength(0)
    fireEvent.click(within(c).getByText('补记'))
    const b = within(c)
      .queryAllByRole('button')
      .filter((x) => ['照做', '不照做', '部分照做'].includes(x.textContent ?? '')) as HTMLButtonElement[]
    expect(b).toHaveLength(3)
    expect(b.every((x) => !x.disabled)).toBe(true)
    // "记录前会先……发一条显示回执"这句按规格 4.14.1 从页面删掉（发回执的逻辑在 recorder 里，没有动）
    expect(c.textContent).not.toContain('回执')
    // 展开之后这句话仍在卡上
    expect(within(c).getByTestId('late-note').textContent).toBe('已过截止，补记不计入主指标')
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
    // 横幅：错误样式（描边加叉），只说人话
    const bar = screen.getByTestId('error-bar')
    expect(bar.dataset.banner).toBe('err')
    expect(bar.textContent).toBe('11-23 的数据没有生成今天没有可记录的内容，也不显示旧内容。需要在电脑上重新运行。')
    expect(banners()).toHaveLength(1)
    expect(screen.getByTestId('last-success').textContent).toBe('上一次完成11-20 周五')
    expect(screen.queryAllByTestId('today-card')).toHaveLength(0)
    expect(text()).not.toContain('合并 30 条')
    expect(text()).not.toContain('纸面调仓')
    // 没有可执行的按钮：页面上唯一的按钮是"查看电脑上的原话"（只打开一个说明弹层）；没有记录入口，没有实心按钮
    expect(screen.queryAllByRole('button').map((b) => b.getAttribute('data-testid'))).toEqual(['error-raw'])
    expect(document.querySelector('[data-btn="primary"]')).toBeNull()
    expect(screen.queryByTestId('card-record')).toBeNull()
    // 电脑写的原因和原话不上页面，原样收在弹层里
    expect(text()).not.toContain('FAILED')
    const raw = rawWords()
    expect(raw).toContain('这一天的数据更新没有完成')
    expect(raw).toContain('电脑上的原话：夜间生产失败（原话：FAILED），之后没有见到完成标记')
  })

  it('缺失：写出原因，没有空白页', () => {
    show(withFile(EXAMPLE.OK, `${P}/judge/status.json`, null))
    expect(view()).toBe('missing')
    expect(screen.getByTestId('error-state').dataset.kind).toBe('missing')
    expect(screen.getByTestId('error-bar').textContent).toContain('也不显示旧内容')
    expect(rawWords()).toContain('手机上还没有同步到这部分内容')
  })

  it('未知：原样显示服务器的话', () => {
    show(EXAMPLE.UNKNOWN, { now: '2026-11-24T02:41:00+08:00' })
    expect(screen.getByTestId('error-state').dataset.kind).toBe('unknown')
    expect(screen.getByTestId('error-bar').textContent).toContain('11-23 的数据状态不明')
    expect(rawWords()).toContain('查不到这一天数据更新的状态')
  })

  it('手机上什么都没有：也是缺失，写明原因', () => {
    show({ latestRaw: null, files: {} }, { sync: { online: false, last_sync_at: null } })
    expect(view()).toBe('missing')
    // 一页最多一条横幅：错误比离线重，画的是"暂时没有"；"从来没有同步成功过"写在下面那一行里
    expect(banners().map((b) => b.getAttribute('data-testid'))).toEqual(['error-bar'])
    expect(screen.getByTestId('error-state').textContent).toContain('手机上次同步没有同步成功过')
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
      // 唯一的按钮是"查看电脑上的原话"；没有记录入口，没有实心按钮
      expect(screen.queryAllByRole('button').map((b) => b.getAttribute('data-testid'))).toEqual(['error-raw'])
      expect(document.querySelector('[data-btn="primary"]')).toBeNull()
      expect(screen.queryByTestId('card-record')).toBeNull()
      expect(rawWords()).toContain('没有写明是哪天的')
    }
  })

  it('没有交易日历：判断不了是不是过期，按未知显示', () => {
    show(withFile(EXAMPLE.OK, `${P}/judge/calendar.json`, null))
    expect(view()).toBe('unknown')
    expect(rawWords()).toContain('手机上没有交易日历')
    expect(screen.queryAllByTestId('today-card')).toHaveLength(0)
  })

  it('Judge C-3：data 是空对象，按失败显示，不白屏、不抛错', () => {
    show(
      patchFile(EXAMPLE.OK, `${P}/judge/status.json`, (d) => {
        d.data = {}
      }),
    )
    expect(view()).toBe('failed')
    expect(rawWords()).toContain('收到的内容结构不对，没有显示')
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
    expect(entryOf(cards()[0])).toEqual({ kind: 'blocked', text: '暂时不能记', disabled: true })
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
  it('离线横幅写最后同步时刻和"可以先记，联网后自动提交"；内容照常显示；三个选项都能点', () => {
    show(EXAMPLE.OK, { sync: OFFLINE })
    const bar = screen.getByTestId('offline-bar')
    expect(bar.dataset.banner).toBe('warn')
    expect(bar.querySelector('[data-icon]')!.getAttribute('data-icon')).toBe('offline')
    // 这两句不许收进弹层（规格 7.3）：最后同步是什么时候；现在能不能记
    expect(bar.textContent).toBe('离线最后同步 11-26 05:12。现在可以先记，联网后自动提交。')
    expect(banners()).toHaveLength(1)
    expect(cards()).toHaveLength(3)
    for (const c of cards()) {
      // 同一句话只说一遍：卡上不再重复"可以先点……"
      expect(c.textContent).not.toContain('联网后自动提交')
      expect(entryOf(c)).toEqual({ kind: 'record', text: '记录', disabled: false })
      expect(actionButtons(c).every((b) => !b.disabled)).toBe(true)
    }
  })

  it('离线又陈旧：一页只画最重的一条横幅（陈旧）；最后同步的时刻仍写在概览卡上', () => {
    show(EXAMPLE.STALE, { sync: OFFLINE, now: '2026-11-24T05:30:00+08:00' })
    expect(banners().map((b) => b.getAttribute('data-testid'))).toEqual(['stale-bar'])
    expect(screen.queryByTestId('offline-bar')).toBeNull()
    expect(screen.getByTestId('today-countdown').textContent).toBe('等待今天的数据最后同步 11-26 05:12')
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
      actions: 'ok',
      review: 'ok',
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
    expect(screen.getByRole('dialog').textContent).toContain('纸面调仓 · 30 项 · 你实际做了什么？')
    expect(screen.getByRole('dialog').textContent).toContain('这是合并卡：点一次，对其中 30 项记同一个决定。')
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

  it('提交：立刻发出，只发一次；可选项带上，代码用增补 W4 的取值', () => {
    const onCommit = vi.fn()
    show(EXAMPLE.OK, { onCommit })
    openCard(cards()[1])
    fireEvent.click(within(cards()[1]).getByText('不照做'))
    // 显示文字换了（规格 4.14.1），选项的 code 不变
    fireEvent.click(screen.getByText('20 日内落后于同池平均'))
    fireEvent.click(screen.getByText('中'))
    fireEvent.click(screen.getByTestId('sheet-commit'))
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
    expect((screen.getByTestId('sheet-commit') as HTMLButtonElement).disabled).toBe(true)
    expect(screen.getByTestId('sheet-commit').textContent).toBe('提交')
    expect(screen.getByTestId('undo-left').textContent).toBe('先选比例')
    act(() => void vi.advanceTimersByTime(8000))
    expect(onCommit).not.toHaveBeenCalled()
    fireEvent.click(screen.getByText('一半'))
    act(() => void vi.advanceTimersByTime(5200))
    expect(onCommit).toHaveBeenCalledTimes(1)
    expect(onCommit.mock.calls[0][1]).toMatchObject({ did: '部分照做', fraction: 0.5 })
  })

  it('离线时弹层写明：先保存在手机上（没有提交）、联网后自动提交、可能不计入主指标', () => {
    show(EXAMPLE.OK, { sync: OFFLINE })
    openCard(cards()[0])
    fireEvent.click(within(cards()[0]).getByText('照做'))
    const t = screen.getByTestId('sheet-offline').textContent!
    expect(t).toContain('现在离线')
    expect(t).toContain('提交后先保存在手机上')
    expect(t).toContain('联网后自动提交')
    expect(t).toContain('电脑收到的时刻如果在结果可见之后，这条不计入主指标')
    // 弹层里不说"已记录"
    expect(screen.getByRole('dialog').textContent).not.toContain('已记录')
  })

  it('v1 有意不做自由文字：弹层里只有预制短语，没有文字输入框', () => {
    show(EXAMPLE.OK)
    openCard(cards()[0])
    fireEvent.click(within(cards()[0]).getByText('照做'))
    expect(screen.getByRole('dialog').querySelectorAll('input, textarea')).toHaveLength(0)
    expect(findForbidden(screen.getByRole('dialog').textContent ?? '')).toEqual([])
  })
})
