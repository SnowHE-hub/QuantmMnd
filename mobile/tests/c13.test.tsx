import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { SecureState } from '../src/native/privacyScreen'

// C13 持仓行为确认（后端预登记 C13_holdings_actions.md；mobile_gateway.md 6.6）。全部是合成的示例数据（名称"示例××"）。
const secure = vi.hoisted(() => ({ calls: [] as boolean[], state: 'ok' as SecureState }))
vi.mock('../src/native/privacyScreen', () => ({
  useSecureScreen: (sensitive: boolean): SecureState => {
    secure.calls.push(sensitive)
    return sensitive ? secure.state : 'ok'
  },
}))

import App from '../src/App'
import { YesterdayActions, noteProblem } from '../src/components/YesterdayActions'
import type { ActualActionRequest } from '../src/contract/types'
import { MockGateway } from '../src/data/gateway'
import { NO_ACTIONS_DOC, NO_PREV_TEXT, actionsView, actualLine, parseActions, type ActualRecords, type YesterdayView } from '../src/data/holdingsActions'
import { EXAMPLE_ACTIONS_DIGEST, exampleActions, exampleActualKnown } from '../src/fixtures/b5'
import { findAmounts, findForbidden, NOW_OK, P, pickScenario } from './helpers'
import { APP_TIMEOUT } from './timeouts'

const RAW = exampleActions(P, NOW_OK)
const last = () => secure.calls[secure.calls.length - 1]
const settle = () => act(async () => undefined)
/** 改原文里的一处，返回新的原文；pageToo 为真时连 page_raw 一起改（只测页面本身的规矩） */
const mut = (f: (x: Record<string, any>) => void, pageToo = true) => {
  const x = JSON.parse(RAW)
  f(x)
  if (pageToo && x.data && x.data.page) x.data.page_raw = JSON.stringify(x.data.page)
  return JSON.stringify(x)
}
const why = (raw: string) => {
  const r = parseActions(raw)
  return r.ok ? '' : r.reason
}
const doc = () => {
  const r = parseActions(RAW)
  if (!r.ok) throw new Error(r.reason)
  return r.doc
}

beforeEach(() => {
  cleanup()
  secure.calls.length = 0
  secure.state = 'ok'
})

describe('解析：白名单逐键，多一个、少一个、写法不对都整份拒收', () => {
  it('示例原文能收下：两条（买入、卖出），未动 1 只', () => {
    const d = doc()
    expect(d.status).toBe('ok')
    expect(d.data!.page.actions.map((r) => [r.ticker, r.action])).toEqual([
      ['301297.SZ', '买入'],
      ['688593.SH', '卖出'],
    ])
    expect(d.data!.page.unchanged).toBe(1)
  })

  it.each([
    ['外层多一个键', mut((x) => (x.extra = 1))],
    ['页面多一个 shares', mut((x) => (x.data.page.shares = 100))],
    ['条目多一个 shares', mut((x) => (x.data.page.actions[0].shares = 4100))],
    ['条目多一个 amount', mut((x) => (x.data.page.actions[1].amount = '12345.67'))],
    ['条目少 basis', mut((x) => delete x.data.page.actions[0].basis)],
    ['动作写成未动', mut((x) => (x.data.page.actions[0].action = '未动'))],
    ['动作写成加仓', mut((x) => (x.data.page.actions[0].action = '加仓'))],
    ['依据不是那一句', mut((x) => (x.data.page.actions[0].basis = '持仓库变了'))],
    ['决策日对不上', mut((x) => (x.data.page.actions[0].decision_date = '2026-11-24'))],
    ['未动的只数是小数', mut((x) => (x.data.page.unchanged = 1.5))],
    ['版本不认识', mut((x) => (x.data.page.format = 'act-2'))],
    ['没有按代码排序', mut((x) => x.data.page.actions.reverse())],
    ['名称里有金额', mut((x) => (x.data.page.actions[0].name = '成本 30万元'))],
    ['page_raw 和 page 对不上', mut((x) => (x.data.page.actions[0].action = '卖出'), false)],
    ['编号和摘要对不上', mut((x) => (x.data.items[0].decision_item_id = 'pv:0123456789abcdef:0123456789abcdef'))],
    ['可记录标记和版本对不上', mut((x) => (x.data.recordable = false))],
    ['ok 却没有内容', mut((x) => (x.data = null))],
    ['不是 ok 却带着内容', mut((x) => (x.status = 'no_prev'))],
    ['data 多一个键', mut((x) => (x.data.extra = []))],
  ])('%s', (_name, raw) => {
    expect(why(raw)).not.toBe('')
  })

  it('原因里不带内容原文', () => {
    expect(why(mut((x) => (x.data.page.actions[0].name = '成本 30万元')))).not.toContain('30万')
  })

  it('no_prev、missing 没有内容；网关自己回的 missing 只有三个键', () => {
    const np = parseActions(JSON.stringify({ schema_version: 1, status: 'no_prev', reason: NO_PREV_TEXT, as_of: P, generated_at: NOW_OK, source: 'x', data: null }))
    expect(np.ok && np.doc.status).toBe('no_prev')
    const gw = parseActions(JSON.stringify({ status: 'missing', reason: '持仓行为还没有生成', data: null }))
    expect(gw.ok && gw.doc.status).toBe('missing')
  })
})

describe('三种状态和卡上的那一句', () => {
  it('ok → 卡片；一句话是"你卖出了 名称（代码）"', () => {
    const v = actionsView(doc())
    expect(v.kind).toBe('cards')
    if (v.kind !== 'cards') return
    expect(v.cards.map(actualLine)).toEqual(['你买入了 示例乙（301297.SZ）', '你卖出了 示例丙（688593.SH）'])
    expect(v.cards.every((c) => c.view_ref.ref_kind === 'view' && c.view_ref.ref === EXAMPLE_ACTIONS_DIGEST.slice(0, 16) && c.item_id.startsWith(`pv:${c.view_ref.ref}:`))).toBe(true)
  })

  it('no_prev → 固定的一句；没取到、持仓库不可用 → 持仓服务的原因', () => {
    expect(actionsView({ status: 'no_prev', reason: null, as_of: P, generated_at: null, source: null, data: null })).toEqual({ kind: 'no_prev' })
    expect(actionsView(null)).toEqual({ kind: 'unavailable', reason: NO_ACTIONS_DOC })
    expect(actionsView({ status: 'missing', reason: '持仓库还没有建', as_of: null, generated_at: null, source: null, data: null })).toEqual({ kind: 'unavailable', reason: '持仓库还没有建' })
  })

  const show = (view: YesterdayView, records: ActualRecords = {}, onConfirm = vi.fn()) => {
    render(<YesterdayActions view={view} records={records} offline={false} onConfirm={onConfirm} />)
    return onConfirm
  }

  it('持仓库没有 d-1：写"还没有前一天的持仓，明天开始自动推出"，没有按钮', () => {
    show({ kind: 'no_prev' })
    expect(screen.getByTestId('yesterday-noprev').textContent).toBe('还没有前一天的持仓，明天开始自动推出')
    expect(screen.queryAllByRole('button')).toEqual([])
  })

  it('持仓库不可用：沿用持仓服务的原因', () => {
    show({ kind: 'unavailable', reason: '持仓库还没有建' })
    expect(screen.getByTestId('yesterday-unavailable').textContent).toBe('持仓库还没有建')
  })

  it('每张卡一句话、两个按钮、一个理由框；没有股数和金额', () => {
    show(actionsView(doc()))
    const cards = screen.getAllByTestId('actual-card')
    expect(cards.map((c) => within(c).getByTestId('actual-line').textContent)).toEqual(['你买入了 示例乙（301297.SZ）', '你卖出了 示例丙（688593.SH）'])
    for (const c of cards) {
      expect(within(c).getAllByRole('button').map((b) => b.textContent)).toEqual(['确认', '不是我做的'])
      expect(within(c).getByTestId('actual-note')).toBeTruthy()
    }
    const t = screen.getByTestId('yesterday').textContent ?? ''
    expect(findAmounts(t)).toEqual([])
    expect(findForbidden(t)).toEqual([])
    expect(t).not.toMatch(/股数变化了|加仓|减仓|清仓|新建|成本|金额/)
    expect(screen.getByTestId('yesterday-unchanged').textContent).toContain('另有 1 只没有变化')
  })

  it('理由里有金额：不发，提示；改掉之后发出，带着理由', () => {
    const on = show(actionsView(doc()))
    const card = screen.getAllByTestId('actual-card')[1]
    fireEvent.change(within(card).getByTestId('actual-note'), { target: { value: '成本 30万元，卖了' } })
    fireEvent.click(within(card).getByText('确认'))
    expect(on).not.toHaveBeenCalled()
    expect(within(card).getByTestId('actual-note-warn').textContent).toContain('不要写金额')
    fireEvent.change(within(card).getByTestId('actual-note'), { target: { value: '换成别的了' } })
    fireEvent.click(within(card).getByText('不是我做的'))
    expect(on).toHaveBeenCalledTimes(1)
    expect(on.mock.calls[0][1]).toBe('不是我做的')
    expect(on.mock.calls[0][2]).toBe('换成别的了')
    expect(on.mock.calls[0][0].ticker).toBe('688593.SH')
  })

  it('理由的检查：空的不算；股数、金额、资金规模样式的都拦', () => {
    expect(noteProblem('')).toBeNull()
    expect(noteProblem('调仓')).toBeNull()
    for (const t of ['成本 30万元', '卖了 4100 股', '仓位 50 万']) expect(noteProblem(t)).not.toBeNull()
  })

  it('当天全部记过：收起成一行"已记 n 条"', () => {
    const v = actionsView(doc())
    if (v.kind !== 'cards') throw new Error('kind')
    const req = (id: string): ActualActionRequest => ({ idem: '0'.repeat(32), item_id: id, view_ref: v.cards[0].view_ref, did: '确认', act_type: '实际执行', derived: '由持仓变化推出', client: 'a' })
    const recs: ActualRecords = Object.fromEntries(v.cards.map((c) => [c.item_id, [{ state: 'sending' as const, req: req(c.item_id) }]]))
    show(v, recs)
    expect(screen.getByTestId('yesterday-done').textContent).toBe('已记 2 条')
    expect(screen.queryAllByTestId('actual-card')).toEqual([])
    cleanup()
    show(v, { [v.cards[0].item_id]: [{ state: 'rejected', req: req(v.cards[0].item_id), reason: '电脑没有收' }] })
    expect(screen.getAllByTestId('actual-card')).toHaveLength(2)                 // 没记上的不算记过
    expect(screen.getByTestId('actual-refused').textContent).toContain('电脑没有收')
  })

  it('离线时禁用按钮并拦截提交，理由框带字数计数', () => {
    const on = vi.fn()
    render(<YesterdayActions view={actionsView(doc())} records={{}} offline={true} onConfirm={on} />)
    const card = screen.getAllByTestId('actual-card')[0]
    expect((within(card).getByTestId('actual-yes') as HTMLButtonElement).disabled).toBe(true)
    expect((within(card).getByTestId('actual-no') as HTMLButtonElement).disabled).toBe(true)
    fireEvent.click(within(card).getByTestId('actual-yes'))
    expect(on).not.toHaveBeenCalled()
    expect(within(card).getByTestId('actual-note-count').textContent).toBe('0/200')
    fireEvent.change(within(card).getByTestId('actual-note'), { target: { value: '调仓理由' } })
    expect(within(card).getByTestId('actual-note-count').textContent).toBe('4/200')
  })

  it('没有买卖：写"昨天没有买卖"；这一版不能记录：没有按钮', () => {
    const v = actionsView(doc())
    if (v.kind !== 'cards') throw new Error('kind')
    show({ ...v, cards: [] })
    expect(screen.getByTestId('yesterday-none').textContent).toContain('昨天没有买卖')
    cleanup()
    show({ ...v, recordable: false })
    expect(screen.getAllByTestId('actual-not-recordable')).toHaveLength(2)
    expect(screen.queryAllByRole('button')).toEqual([])
  })
})

describe('模拟网关：照后端的规矩收"实际执行"', () => {
  const gw = () => {
    const g = new MockGateway(() => [], () => new Date(NOW_OK))
    g.actual = exampleActualKnown(P)
    return g
  }
  const v = actionsView(doc())
  if (v.kind !== 'cards') throw new Error('kind')
  const base = (): ActualActionRequest => ({ idem: 'a'.repeat(32), item_id: v.cards[0].item_id, view_ref: v.cards[0].view_ref, did: '确认', act_type: '实际执行', derived: '由持仓变化推出', note: '调仓', client: 'a1.0.0' })

  it('合规的请求收下', async () => {
    const r = await gw().actActual(base())
    expect(r.data!.n).toBe(1)
  })

  it.each([
    ['did 写成照做', { did: '照做' }, 'actual'],
    ['缺 act_type', { act_type: undefined }, 'actual'],
    ['act_type 写错', { act_type: '建议执行' }, 'actual'],
    ['多一个 fraction', { fraction: 0.5 }, 'fields'],
    ['多一个 confidence', { confidence: '高' }, 'fields'],
    ['不认得的条目', { item_id: 'pv:0123456789abcdef:0123456789abcdef' }, 'not_yet'],
  ])('%s → 拒绝', async (_n, over, code) => {
    await expect(gw().actActual({ ...base(), ...(over as object) } as ActualActionRequest)).rejects.toMatchObject({ code })
  })

  it('普通的 act 照旧不收 pv: 行', async () => {
    const g = gw()
    await expect(g.act({ idem: 'b'.repeat(32), item_id: v.cards[0].item_id, view_ref: v.cards[0].view_ref, did: '照做', client: 'a1.0.0' })).rejects.toMatchObject({ code: 'not_yet' })
  })
})

describe('示例模式：今日页"昨天你做了什么"', () => {
  it('场景里有两张卡；算个人内容（禁止截图）；记完收起', { timeout: APP_TIMEOUT }, async () => {
    render(<App />)
    pickScenario('昨天的持仓行为')
    fireEvent.click(within(screen.getByRole('navigation')).getByText('今日'))
    await settle()
    const sec = screen.getByTestId('yesterday')
    expect(within(sec).getByText('昨天你做了什么')).toBeTruthy()
    expect(within(sec).getAllByTestId('actual-card')).toHaveLength(2)
    expect(within(sec).getAllByTestId('example-tag').length).toBeGreaterThanOrEqual(2)
    expect(last()).toBe(true)
    for (const c of within(sec).getAllByTestId('actual-card')) {
      fireEvent.click(within(c).getByText('确认'))
      await settle()
    }
    await settle()
    expect(screen.getByTestId('yesterday-done').textContent).toBe('已记 2 条')
    expect(last()).toBe(true)                                                     // 收起后的一行也是个人内容
  })

  it('禁止截图确认不了：卡片不画，算进"有 n 项个人内容没显示"', { timeout: APP_TIMEOUT }, async () => {
    secure.state = 'failed'
    render(<App />)
    pickScenario('昨天的持仓行为')
    fireEvent.click(within(screen.getByRole('navigation')).getByText('今日'))
    await settle()
    expect(screen.queryByTestId('yesterday')).toBeNull()
    expect(screen.queryAllByTestId('actual-card')).toEqual([])
    expect(document.body.textContent).toContain('有 2 项个人内容没显示')
    expect(document.body.textContent).not.toContain('示例丙（688593.SH）')
  })

  it('别的场景没有这一节，今日页仍可截图', { timeout: APP_TIMEOUT }, async () => {
    render(<App />)
    await settle()
    expect(screen.queryByTestId('yesterday')).toBeNull()
    expect(last()).toBe(false)
  })
})
