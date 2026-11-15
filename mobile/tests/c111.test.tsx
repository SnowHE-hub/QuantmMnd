import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { beforeEach, describe, expect, it, vi } from 'vitest'

// 禁止截图的钩子换成记录器：看从持仓行进个股详情之后还算不算个人内容（C11.1，主控对 S-8 的裁定）
const secure = vi.hoisted(() => ({ calls: [] as boolean[] }))
vi.mock('../src/native/privacyScreen', () => ({
  useSecureScreen: (sensitive: boolean) => {
    secure.calls.push(sensitive)
    return 'ok'
  },
}))

import App from '../src/App'
import { Session } from '../src/app/session'
import { selfCheckText } from '../src/app/selfCheck'
import { staleTagText } from '../src/components/TodayCard'
import type { StockDoc, UsersDecisions } from '../src/contract/types'
import { vStockIndex, vUsersDecisions } from '../src/contract/validate'
import { ACTION_CN, actionText, decisionTitle } from '../src/data/action'
import { pendingCount } from '../src/data/today'
import type { Bundle } from '../src/data/snapshot'
import { EXAMPLE } from '../src/fixtures'
import { patchFile, withFile } from '../src/fixtures/build'
import { exCode } from '../src/fixtures/codes'
import { Decisions } from '../src/pages/Decisions'
import { Today } from '../src/pages/Today'
import { memoryPlatform } from '../src/platform/memory'
import { fakeGateway } from './fakeGateway'
import { clockOf, modelOf, NOW_OK, ONLINE, P, ZONE } from './helpers'

// C11.1：Judge C11 的三个阻塞项（B-1 合并卡的证据入口、B-2 股票写法按结构化字段拼、B-3 在外面的同步耗时），
// 主控对 P3 的裁定（反方 N+、锁屏公开版本、主机名、持仓进详情保持禁截图……），测试缺口（C14、C25），审美 5 条。
// 原生一侧（换地址、超时、探几次局域网、请求方法和请求体的设置时机）的行为测试在 JVM 里：QmNetSendTest、QmNetRouteTest。

const root = join(__dirname, '..')
const real = (name: string) => readFileSync(join(root, 'tests', 'data', `df2ff1b_${name}.json`), 'utf8')
const tab = (name: string) => fireEvent.click(Array.from(screen.getByRole('navigation').querySelectorAll('button')).find((b) => b.textContent === name)!)
const stockPath = (t: string) => `${P}/research/stock_${t.toLowerCase().replace('.', '_')}.json`

beforeEach(() => {
  cleanup()
  secure.calls.length = 0
  window.localStorage.clear()
})

function showToday(b: Bundle, onOpenStock = vi.fn()) {
  render(<Today model={modelOf(b, NOW_OK)} sync={ONLINE} now={new Date(NOW_OK)} localZone={ZONE} records={{}} secure="ok" onCommit={() => undefined} onOpenStock={onOpenStock} />)
  return onOpenStock
}

// ============================================================================ B-1 每张卡都有证据入口
describe('C11.1 B-1：每张卡都有"证据"入口；合并卡写"证据 未提供 ›"，点开就地写原因', () => {
  it('今日页每张卡都有证据和反方两个入口（Judge 的 J1a）', () => {
    showToday(EXAMPLE.OK)
    for (const c of screen.getAllByTestId('today-card')) {
      expect([c.dataset.item, within(c).queryAllByTestId('evidence-link').length]).toEqual([c.dataset.item, 1])
      expect([c.dataset.item, within(c).queryAllByTestId('counter-link').length]).toEqual([c.dataset.item, 1])
    }
  })

  it('合并卡：证据写"未提供"，点开说明是系统层汇总、每一只的证据去哪里看，不跳走（Judge 的 J1b）', () => {
    const open = showToday(EXAMPLE.OK)
    const card = screen.getAllByTestId('today-card').find((c) => c.dataset.merged === '1')!
    const ev = within(card).getByTestId('evidence-link')
    expect(ev.textContent).toBe('证据 未提供 ›')
    expect(ev.dataset.evidence).toBe('none')
    expect(ev.getAttribute('aria-expanded')).toBe('false')
    fireEvent.click(ev)
    const panel = within(card).getByTestId('evidence-panel').textContent!
    expect(panel).toContain('合并卡的证据未提供')
    expect(panel).toContain('逐只查看')
    expect(panel).toMatch(/30 只里 \d+ 只各有证据，共 \d+ 条/)
    expect(open).not.toHaveBeenCalled()
  })

  it('单只票的卡电脑没给条数时，也写"证据 未提供 ›"，点开就地说明，不进详情', () => {
    const t = exCode(41)
    const b = patchFile(EXAMPLE.OK, `${P}/research/brain.json`, (d) => {
      for (const c of (d.data as { cards: { ticker: string; evidence_count: unknown }[] }).cards) if (c.ticker === t) c.evidence_count = null
    })
    // 白名单要求条数是数字：给不出时整份读不了。所以这里直接改卡片模型
    const m = modelOf(EXAMPLE.OK, NOW_OK)
    const card = m.cards.find((c) => c.show.kind === 'stock' && c.show.ticker === t)!
    card.evidence_count = null
    const open = vi.fn()
    render(<Today model={m} sync={ONLINE} now={new Date(NOW_OK)} localZone={ZONE} records={{}} secure="ok" onCommit={() => undefined} onOpenStock={open} />)
    const el = screen.getAllByTestId('today-card').find((c) => c.dataset.item === card.item_id)!
    fireEvent.click(within(el).getByTestId('evidence-link'))
    expect(within(el).getByTestId('evidence-panel').textContent).toContain('证据未提供：电脑没有给这张卡的证据条数')
    expect(open).not.toHaveBeenCalled()
    expect(b).toBeTruthy()
  })
})

// ============================================================================ S-2 反方 N+
describe('C11.1 反方有一层没给出时写"反方 N+"', () => {
  it('否决规则给不出：卡上写"反方 N+"，读屏念出哪一层没给，点开写明只数了能数的（Judge 的 J2b）', () => {
    const t = exCode(41)
    const b = patchFile(EXAMPLE.OK, stockPath(t), (d) => {
      ;(d.data as StockDoc).wrong_if.stock.veto = null
    })
    showToday(b)
    const card = screen.getAllByTestId('today-card').find((c) => c.textContent!.includes(`（${t}）`))!
    const link = within(card).getByTestId('counter-link')
    expect(link.dataset.partial).toBe('1')
    expect(link.textContent).toMatch(new RegExp(`^反方 ${link.dataset.counter}\\+（否决规则没有给出，只数了能数的） ›$`))
    // 完整的那张卡不带 +
    const other = screen.getAllByTestId('today-card').find((c) => c.textContent!.includes(`（${exCode(42)}）`))!
    expect(within(other).getByTestId('counter-link').dataset.partial).toBe('0')
    expect(within(other).getByTestId('counter-link').textContent).not.toContain('+')
  })
})

// ============================================================================ B-2 股票写法按结构化字段拼
describe('C11.1 B-2：决策日志按结构化字段拼"名称（代码.后缀） · 动作"，不原样显示后端的标题', () => {
  const realDoc = JSON.parse(real('decisions')) as { data: UsersDecisions }
  const realStocks = JSON.parse(real('stocks')) as { data: { stocks: { ticker: string; name: string }[] } }
  const names = new Map(realStocks.data.stocks.map((s) => [s.ticker, s.name]))

  it('df2ff1b 联调网关真实导出的决策日志：后端标题是"代码 名称 · 动作"，手机写成"名称（代码） · 动作"', () => {
    expect(vUsersDecisions(realDoc.data, 'data')).toBeNull()
    expect(vStockIndex(realStocks.data, 'data')).toBeNull()
    const items = realDoc.data.days.flatMap((d) => d.items)
    expect(items.map((it) => it.title)).toEqual(['600000.SH 浦发银行 · 买入', '000001.SZ 平安银行 · 卖出'])
    expect(items.map((it) => decisionTitle(it, (t) => names.get(t) ?? null))).toEqual(['浦发银行（600000.SH） · 买入', '平安银行（000001.SZ） · 卖出'])
  })

  it('在决策日志页上：真实导出的那两条按 D9 写，后端的写法不出现', () => {
    let b = withFile(EXAMPLE.OK, `${P}/me/decisions.json`, real('decisions'))
    b = withFile(b, `${P}/research/stocks.json`, real('stocks'))
    render(<Decisions bundle={b} clock={clockOf(b, NOW_OK)} sync={ONLINE} localZone={ZONE} secure="ok" records={{}} />)
    for (const d of screen.getAllByTestId('decision-day')) fireEvent.click(within(d).getAllByRole('button')[0])
    const text = screen.getAllByTestId('decision-item').map((x) => x.textContent!).join('\n')
    expect(text).toContain('浦发银行（600000.SH） · 买入')
    expect(text).toContain('平安银行（000001.SZ） · 卖出')
    expect(text).not.toContain('600000.SH 浦发银行')
  })

  it('依次取：记录自己带的结构化字段 → 条目编号和个股目录 → 后端标题补缺 → 原样', () => {
    const it0 = { item_id: '2026-11-06:paper_orders:600000.SH:buy', title: '600000.SH 浦发银行 · 买入' }
    // 记录自己带的字段优先
    expect(decisionTitle({ ...it0, ticker: '600000.SH', name: '结构化名称', action: 'sell' })).toBe('结构化名称（600000.SH） · 卖出')
    // 个股目录里的名称优先于标题里的
    expect(decisionTitle(it0, () => '目录里的名称')).toBe('目录里的名称（600000.SH） · 买入')
    // 目录里没有：从后端标题补名称
    expect(decisionTitle(it0)).toBe('浦发银行（600000.SH） · 买入')
    // 条目编号里没有代码、标题也不是后端写法：原样
    expect(decisionTitle({ item_id: 'card:2026-11-06:paper_orders', title: '合并 30 条' })).toBe('合并 30 条')
    // 条目编号里有代码、标题不是后端写法：名称缺时只写代码，动作从编号来
    expect(decisionTitle({ item_id: '2026-11-06:brain:300750.SZ:caution', title: '别的写法' })).toBe('300750.SZ · 留意风险')
    // 不认识的动作代号原样
    expect(decisionTitle({ item_id: '2026-11-06:brain:300750.SZ:new_code', title: '' }, () => '示例')).toBe('示例（300750.SZ） · new_code')
  })

  it('示例数据和真实后端同一个格式：决策日志的标题、条目编号；研究卡片的动作是英文代号', () => {
    const realItems = realDoc.data.days.flatMap((d) => d.items)
    const mine = (JSON.parse(EXAMPLE.OK.files[`${P}/me/decisions.json`]) as { data: UsersDecisions }).data.days.flatMap((d) => d.items)
    const TITLE = /^[0-9]{6}\.(SH|SZ|BJ) \S+ · \S+$/
    const ID = /^[0-9]{4}-[0-9]{2}-[0-9]{2}:[a-z_]+:[0-9]{6}\.(SH|SZ|BJ):[a-z_]+$/
    for (const it of [...realItems, ...mine]) {
      expect([it.title, TITLE.test(it.title)]).toEqual([it.title, true])
      expect([it.item_id, ID.test(it.item_id)]).toEqual([it.item_id, true])
    }
    const realPaper = (JSON.parse(real('paper_orders')) as { data: { cards: { action: string }[] } }).data.cards
    for (const name of ['paper_orders.json', 'brain.json', 'candidates.json']) {
      const f = EXAMPLE.OK.files[`${P}/research/${name}`]
      if (!f) continue
      for (const c of (JSON.parse(f) as { data: { cards: { action: string | null }[] } }).data.cards) {
        expect([name, c.action, c.action !== null && c.action in ACTION_CN]).toEqual([name, c.action, true])
      }
    }
    for (const c of realPaper) expect(c.action in ACTION_CN).toBe(true)
  })

  it('动作代号写成中文，和后端同一张表；没有代号是空，不认识的原样', () => {
    expect(ACTION_CN).toEqual({ buy: '买入', sell: '卖出', avoid_new_buy: '回避新买入', review_holding: '复核持仓', caution: '留意风险', candidate: '候选' })
    expect([actionText('buy'), actionText('caution'), actionText(null), actionText(''), actionText('x_y')]).toEqual(['买入', '留意风险', null, null, 'x_y'])
    expect(actionText('toString')).toBe('toString')
  })

  it('今日卡片、合并卡逐只列表、个股详情：动作写中文，不出现英文代号', () => {
    render(<App />)
    const page = screen.getByTestId('today').textContent!
    expect(page).not.toMatch(/\b(buy|sell|caution|candidate)\b/)
    const merged = screen.getAllByTestId('today-card').find((c) => c.dataset.merged === '1')!
    fireEvent.click(within(merged).getByTestId('members-link'))
    const rows = within(merged).getAllByTestId('member-open').map((b) => b.textContent!)
    expect(rows.some((r) => r.includes('买入'))).toBe(true)
    expect(rows.join('')).not.toMatch(/\b(buy|sell)\b/)
  })
})

// ============================================================================ B-3 一次同步只探一次局域网（网页一侧）
describe('C11.1 B-3：每次同步开始告诉原生一侧"新的一轮"（在家先走局域网，这一轮只探一次局域网）', () => {
  it('syncNow 在发第一个请求之前调一次 newRound；每次同步一次', async () => {
    let now = new Date(NOW_OK)
    const gw = await fakeGateway(EXAMPLE.OK, () => now)
    const plat = memoryPlatform(gw.transport, () => now.getTime())
    const seen: number[] = []
    const p = { ...plat, newRound: vi.fn(async () => void seen.push(gw.requests.length)) }
    const s = new Session(p, { base: '', clock: () => now })
    await s.boot()
    expect((await s.pairWith(gw.code, '测试机')).ok).toBe(true)
    const before = p.newRound.mock.calls.length
    const n0 = gw.requests.length
    await s.syncNow()
    expect(p.newRound.mock.calls.length).toBe(before + 1)
    expect(seen[seen.length - 1]).toBe(n0)
    now = new Date(now.getTime() + 60000)
    await s.syncNow()
    expect(p.newRound.mock.calls.length).toBe(before + 2)
  })

  it('原生一侧没有这个方法（旧安装包）或调用失败：照样同步', async () => {
    const now = new Date(NOW_OK)
    const gw = await fakeGateway(EXAMPLE.OK, () => now)
    const plat = memoryPlatform(gw.transport, () => now.getTime())
    const s = new Session({ ...plat, newRound: async () => Promise.reject(new Error('not implemented')) }, { base: '', clock: () => now })
    await s.boot()
    expect((await s.pairWith(gw.code, '测试机')).ok).toBe(true)
    await s.syncNow()
    expect(s.state.sync.online).toBe(true)
  })

  it('原生插件和网页一侧接上了：native.ts 调 QmNet.newRound', () => {
    const src = readFileSync(join(root, 'src', 'platform', 'native.ts'), 'utf8')
    expect(src).toContain('await QmNet.newRound()')
    expect(readFileSync(join(root, 'android', 'app', 'src', 'main', 'java', 'app', 'qmm', 'client', 'QmNetPlugin.java'), 'utf8')).toMatch(/public void newRound\(PluginCall call\) \{\s*STATE\.newRound\(\);/)
  })
})

// ============================================================================ 测试缺口：C14、C25
describe('C11.1 测试缺口', () => {
  it('C14：所在文件陈旧的卡不算待决定', () => {
    const fresh = modelOf(EXAMPLE.OK, NOW_OK)
    expect(pendingCount(fresh)).toBe(3)
    const b = patchFile(EXAMPLE.OK, `${P}/research/paper_orders.json`, (d) => {
      d.status = 'stale'
      d.reason = '应为 2026-11-25，现为 2026-11-24'
      d.labels = ['陈旧（截至 2026-11-24）']
    })
    const m = modelOf(b, NOW_OK)
    const merged = m.cards.find((c) => c.merged)!
    expect(merged.docStale).toBe(true)
    expect(merged.recordable.can).toBe(true)
    expect(pendingCount(m)).toBe(2)
  })

  it('C25：从"反方"进个股详情，滚到"什么能证明这是错的"那一节；从"证据"进，滚到"为什么在名单上"', () => {
    const calls: string[] = []
    const orig = Element.prototype.scrollIntoView
    Element.prototype.scrollIntoView = function (this: Element) {
      calls.push(this.getAttribute('data-testid') ?? '?')
    }
    try {
      render(<App />)
      const card = screen.getAllByTestId('today-card').find((c) => c.dataset.merged === '0')!
      fireEvent.click(within(card).getByTestId('counter-link'))
      expect(calls).toEqual(['sec-wrong'])
      fireEvent.click(screen.getByTestId('stock-back'))
      const again = screen.getAllByTestId('today-card').find((c) => c.dataset.merged === '0')!
      fireEvent.click(within(again).getByTestId('evidence-link'))
      expect(calls).toEqual(['sec-wrong', 'sec-why'])
    } finally {
      Element.prototype.scrollIntoView = orig
    }
  })
})

// ============================================================================ S-8 持仓进详情保持禁截图；S-9 代码列带后缀
describe('C11.1 持仓页', () => {
  it('从持仓行进入个股详情：禁止截图保持开着；从候选进入的不算个人内容', async () => {
    render(<App />)
    tab('账本')
    fireEvent.click(screen.getByTestId('sub-holdings'))
    const rows = await screen.findAllByTestId('holding-row')
    expect(secure.calls[secure.calls.length - 1]).toBe(true)
    fireEvent.click(within(rows[0]).getByTestId('holding-open'))
    expect(screen.getByTestId('stock-detail')).toBeTruthy()
    expect(secure.calls[secure.calls.length - 1]).toBe(true)
    // 回到今日的候选，从那里进个股详情：不是个人内容
    tab('今日')
    fireEvent.click(screen.getByText('候选'))
    fireEvent.click(screen.getAllByTestId('candidate').find((c) => c.tagName === 'BUTTON')!)
    expect(screen.getByTestId('stock-detail')).toBeTruthy()
    expect(secure.calls[secure.calls.length - 1]).toBe(false)
  })

  it('个股详情叠在页面上时只看从哪里进来：个人持仓卡进来算个人内容；公开卡片进来不算（底下的今日页虽然有个人卡）', async () => {
    render(<App />)
    tab('我')
    fireEvent.click(screen.getByText('含个人持仓卡'))
    tab('今日')
    expect(secure.calls[secure.calls.length - 1]).toBe(true)
    await screen.findAllByText(/示例甲/)
    const personal = screen.getAllByTestId('today-card').find((c) => c.textContent!.includes('示例甲'))!
    fireEvent.click(within(personal).getByTestId('card-open'))
    expect(screen.getByTestId('stock-detail')).toBeTruthy()
    expect(secure.calls[secure.calls.length - 1]).toBe(true)
    fireEvent.click(screen.getByTestId('stock-back'))
    const pub = screen.getAllByTestId('today-card').find((c) => c.dataset.merged === '0' && !c.textContent!.includes('示例甲'))!
    fireEvent.click(within(pub).getByTestId('card-open'))
    expect(screen.getByTestId('stock-detail')).toBeTruthy()
    expect(secure.calls[secure.calls.length - 1]).toBe(false)
  })

  it('外部评审第二轮：盈亏百分比的"%"和数字同一个颜色（在同一个着色的元素里）；副标题不再写"比例版"', async () => {
    render(<App />)
    tab('我')
    fireEvent.click(screen.getByText('含持仓金额'))
    tab('账本')
    fireEvent.click(screen.getByTestId('sub-holdings'))
    await screen.findAllByTestId('holding-row')
    for (const el of screen.getAllByTestId('amount-pct')) {
      expect(el.textContent!.endsWith('%')).toBe(true)
      expect(el.className).toMatch(/text-pnl-(up|down)/)
    }
    expect(screen.getByRole('heading', { name: '我的持仓' }).parentElement!.textContent).not.toContain('比例版')
  })

  it('持仓表保留名称、代码两列，代码列一律带交易所后缀', async () => {
    render(<App />)
    tab('账本')
    fireEvent.click(screen.getByTestId('sub-holdings'))
    const rows = await screen.findAllByTestId('holding-row')
    for (const r of rows) {
      const code = r.children[1].textContent!.replace('示例', '')
      expect([code, /^[0-9]{6}\.(SH|SZ|BJ)$/.test(code)]).toEqual([code, true])
    }
  })
})

// ============================================================================ 自检文案
describe('C11.1 自检："证书不对"写明不会改走 Tailscale 和原因', () => {
  it('文案', () => {
    const t = selfCheckText({ kind: 'tls', tailscale: false, vpn: null })
    expect(t.text).toContain('证书不对时手机不会改走 Tailscale')
    expect(t.text).toContain('等于给冒充的人开门')
    expect(t.text).toContain('关掉 Wi-Fi 再试')
  })
})

// ============================================================================ 审美 5 条
describe('C11.1 审美（Judge C11 第 7 节）', () => {
  it('1. 单只票的卡："记录"入口和证据、反方在同一行；合并卡入口多，"记录"单独一行', () => {
    showToday(EXAMPLE.OK)
    for (const c of screen.getAllByTestId('today-card')) {
      const rec = within(c).getByTestId('card-record')
      const inRow = within(c).getByTestId('procon').contains(rec)
      expect([c.dataset.item, inRow]).toEqual([c.dataset.item, c.dataset.merged === '0'])
    }
  })

  it('2. 所有入口同一个强调色；"未提供"是胶囊里小一号的弱文字', () => {
    showToday(EXAMPLE.OK)
    for (const id of ['evidence-link', 'counter-link', 'members-link']) {
      for (const el of screen.queryAllByTestId(id)) {
        expect(el.className).toContain('text-accent')
        expect(el.className).not.toMatch(/(^| )text-sub( |$)/)
      }
    }
    const merged = screen.getAllByTestId('today-card').find((c) => c.dataset.merged === '1')!
    const small = Array.from(within(merged).getByTestId('counter-link').querySelectorAll('span')).find((s) => s.textContent === '未提供')!
    expect(small.className).toContain('text-micro')
    expect(small.className).toContain('text-sub')
  })

  it('3. 合并卡逐只展开：列表头一句汇总，按买、卖分组标条数，每行不再写"无详情文件"，底部可以收起', () => {
    showToday(EXAMPLE.OK)
    const merged = screen.getAllByTestId('today-card').find((c) => c.dataset.merged === '1')!
    fireEvent.click(within(merged).getByTestId('members-link'))
    expect(within(merged).getByTestId('members-summary').textContent).toMatch(/^30 只里 \d+ 只有详情文件/)
    const groups = within(merged).getAllByTestId('members-group').map((g) => g.firstElementChild!.textContent)
    expect(groups).toEqual(['买 16 只', '卖 14 只'])
    expect(within(merged).getByTestId('members-panel').textContent).not.toContain('无详情文件 ›')
    expect(within(merged).getByTestId('members-panel').textContent!.match(/无详情文件/g) ?? []).toHaveLength(0)
    fireEvent.click(within(merged).getByTestId('members-close'))
    expect(within(merged).queryByTestId('members-panel')).toBeNull()
  })

  it('4. 陈旧卡只留一个陈旧标签："陈旧 · 截至 MM-DD"；卡片自带的"陈旧（截至……）"不再重复', () => {
    expect(staleTagText(['陈旧（截至 2026-11-20）', '待验证'])).toBe('陈旧 · 截至 11-20')
    expect(staleTagText(['待验证'])).toBe('陈旧 · 不是今天的')
    const b = patchFile(EXAMPLE.OK, `${P}/research/paper_orders.json`, (d) => {
      d.status = 'stale'
      d.reason = '应为 2026-11-25，现为 2026-11-20'
      d.labels = ['陈旧（截至 2026-11-20）']
    })
    showToday(b)
    const card = screen.getAllByTestId('today-card').find((c) => c.dataset.merged === '1')!
    expect(card.dataset.stale).toBe('1')
    expect(within(card).getByTestId('stale-tag').textContent).toBe('陈旧 · 截至 11-20')
    expect(card.textContent!.match(/陈旧/g)).toHaveLength(1)
  })

  it('5. 个股详情的页头吸顶，带名称和代码；各节留出吸顶的高度', () => {
    render(<App />)
    const card = screen.getAllByTestId('today-card').find((c) => c.dataset.merged === '0')!
    fireEvent.click(within(card).getByTestId('counter-link'))
    const sticky = screen.getByTestId('stock-sticky')
    expect(sticky.className).toMatch(/(^| )sticky( |$)/)
    expect(sticky.className).toContain('top-0')
    expect(sticky.className).toContain('bg-bg')
    expect(within(sticky).getByTestId('stock-back')).toBeTruthy()
    expect(within(sticky).getByTestId('stock-name').textContent).toMatch(/（[0-9]{6}\.(SH|SZ|BJ)）/)
    for (const id of ['sec-why', 'sec-wrong']) expect(screen.getByTestId(id).className).toContain('scroll-mt-16')
  })
})

// 渲染之后没有挂着的异步更新
afterAllSettled()
function afterAllSettled() {
  it('（收尾）', async () => {
    await act(async () => undefined)
  })
}
