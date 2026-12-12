import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { SecureState } from '../src/native/privacyScreen'

vi.mock('../src/native/privacyScreen', () => ({ useSecureScreen: (): SecureState => 'ok' }))

import { LiveApp } from '../src/App'
import { Session } from '../src/app/session'
import { AMOUNT_RE, findViolation } from '../src/contract/privacy'
import { findDuplicateKey } from '../src/contract/strictJson'
import { parseHoldings } from '../src/data/holdings'
import { parseDoc } from '../src/data/snapshot'
import { anyValue } from '../src/contract/validate'
import { EXAMPLE } from '../src/fixtures'
import { exampleHoldings } from '../src/fixtures/b5'
import { patchFile } from '../src/fixtures/build'
import { Reconcile } from '../src/pages/Reconcile'
import { memoryPlatform } from '../src/platform/memory'
import { fakeGateway, type FakeGateway } from './fakeGateway'
import { NOW_OK, ONLINE, P, ZONE, clockOf, openCard } from './helpers'
import { APP_TIMEOUT } from './timeouts'

// 客户端 C6：Judge C5 的 I-5、I-6、I-7、G-1、G-2。

beforeEach(() => cleanup())

/** 照后端的写法造一份持仓比例版：page_raw 和 page 同步，只改想改的那一处 */
function holdingsWith(mut: (page: any, doc: any) => void): string {
  const doc = JSON.parse(exampleHoldings(P, '2026-11-26T03:31:40+08:00'))
  mut(doc.data.page, doc)
  const sortKeys = (x: any): any =>
    Array.isArray(x) ? x.map(sortKeys) : x && typeof x === 'object' ? Object.fromEntries(Object.keys(x).sort().map((k) => [k, sortKeys(x[k])])) : x
  doc.data.page_raw = JSON.stringify(sortKeys(doc.data.page))
  doc.as_of = doc.data.page.as_of
  return JSON.stringify(doc)
}
const reason = (raw: string) => {
  const r = parseHoldings(raw)
  return r.ok ? '' : r.reason
}

// ============================================================================ I-7：值也要守规矩
describe('Judge C5 I-7：持仓比例版的值（照后端 ratio.check_page 和账本隐私闸）', () => {
  it('合规的那一份照收；名称里有后端遮掉金额留下的〔已隐去〕也照收', () => {
    expect(parseHoldings(holdingsWith(() => undefined)).ok).toBe(true)
    expect(parseHoldings(holdingsWith((p) => (p.holdings[0].name = '示例甲〔已隐去〕'))).ok).toBe(true)
  })

  it('动作不在六个诊断动作里：拒收', () => {
    expect(reason(holdingsWith((p) => (p.holdings[0].action = '卖出')))).toContain('动作不在诊断动作里')
    expect(reason(holdingsWith((p) => (p.holdings[1].action = '换股调仓')))).toBe('')
  })

  it('名称超过 40 字、代码重复、占比不是一位小数、占比超出 0 到 100：拒收（各自单独造，page_raw 同步）', () => {
    expect(reason(holdingsWith((p) => (p.holdings[0].name = '甲'.repeat(41))))).toContain('超过 40 字')
    expect(reason(holdingsWith((p) => (p.holdings[0].name = '甲'.repeat(40))))).toBe('')
    expect(reason(holdingsWith((p) => (p.holdings[1].ticker = p.holdings[0].ticker)))).toContain('代码重复')
    expect(reason(holdingsWith((p) => (p.holdings[0].weight_pct = 46.25)))).toContain('一位小数')
    expect(reason(holdingsWith((p) => (p.holdings[0].weight_pct = 853492.0)))).not.toBe('')
    expect(reason(holdingsWith((p) => (p.holdings[0].ticker = 'EX01')))).not.toBe('')
  })

  it('名称、动作、说明、原因、来源里有金额样式：整份拒收', () => {
    expect(reason(holdingsWith((p) => (p.holdings[0].name = '示例甲 市值853,492')))).toContain('金额样式')
    expect(reason(holdingsWith((p) => (p.holdings[0].name = '示例甲5000元')))).toContain('金额样式')
    expect(reason(holdingsWith((_p, d) => (d.data.notes = ['本金 ¥100000'])))).toContain('金额样式')
    expect(reason(holdingsWith((_p, d) => (d.source = '一次性任务 3万股')))).toContain('金额样式')
    expect(reason(holdingsWith((_p, d) => (d.data.notes = ['现在没有持仓'])))).toBe('')
  })

  it('金额样式的正则和后端的口径一致：该中的中，不该中的不中', () => {
    for (const s of ['853,492', '5000元', '3万股', '¥12.5', '1e6', 'aum 30m', '200股', '十万元', '3.5w', 'RMB 100'])
      expect([s, AMOUNT_RE.test(s)]).toEqual([s, true])
    for (const s of ['浦发银行', '持有 31 天', '46.2%', 'hr-1', '2026-11-06', '坚定持有', '600000.SH', '股东大会', '手续费'])
      expect([s, AMOUNT_RE.test(s)]).toEqual([s, false])
    expect(findViolation({ market_value: 1 })).toContain('禁用键名')
    expect(findViolation({ a: ['ok', { b: '持仓 5000元' }] })).toBe('$.a[1].b（金额样式）')
  })
})

// ============================================================================ G-1：重复键
describe('Judge C5 G-1：JSON 里的重复键整份拒收', () => {
  it('找得到任何一层的重复键；键按解码后的值比；字符串里的括号和引号不干扰', () => {
    expect(findDuplicateKey('{"a":1,"b":2}')).toBeNull()
    expect(findDuplicateKey('{"a":1,"a":2}')).toBe('$.a')
    expect(findDuplicateKey('{"x":{"y":[{"k":1},{"k":2,"k":3}]}}')).toBe('$.x.y[1].k')
    expect(findDuplicateKey('{"a":1,"\\u0061":2}')).toBe('$.a')
    expect(findDuplicateKey('{"s":"}{\\"a\\":1,","a":[1,2,{"t":"\\""}]}')).toBeNull()
    expect(findDuplicateKey('[1, 2, {"z": null, "z": true}]')).toBe('$[2].z')
  })

  it('持仓比例版：外层或 page_raw 里有重复键，整份拒收', () => {
    const ok = holdingsWith(() => undefined)
    // 前一份 data 带金额、后一份干净
    const dupData = ok.replace('"data":', '"data":{"page":{"x":"市值853492元"}},"data":')
    expect(reason(dupData)).toContain('重复的键')
    const doc = JSON.parse(ok)
    doc.data.page_raw = doc.data.page_raw.replace('"as_of":', '"whitelist":"x","as_of":')
    expect(reason(JSON.stringify(doc))).toContain('重复的键')
  })

  it('快照文件里有重复键：按失败显示，写明', () => {
    const d = parseDoc<unknown>('{"status":"ok","status":"failed","reason":null,"as_of":null,"expected_as_of":null,"generated_at":"x","source":"x","labels":[],"notes":[],"data":null}', anyValue)!
    expect(d.env.status).toBe('failed')
    expect(d.env.reason).toContain('重复的键')
  })
})

// ============================================================================ G-2：对账的格子计数
describe('Judge C5 G-2：对账页缺某个格子的计数时写"没有给出"，不补 0', () => {
  it('by_cell 少了"失败"和"未运行"', () => {
    const b = patchFile(EXAMPLE.OK, `${P}/judge/reconcile_system.json`, (d) => {
      const x = d.data as { by_cell: Record<string, number> }
      delete x.by_cell['失败']
      delete x.by_cell['未运行']
    })
    render(<Reconcile bundle={b} clock={clockOf(b, NOW_OK)} sync={ONLINE} localZone={ZONE} />)
    const t = screen.getByTestId('cell-counts').textContent!
    // 设计第二轮：没有给出的计数写成一条短横（仍然不补 0）
    expect(t).toContain('失败 —')
    expect(t).toContain('未运行 —')
    expect(t).not.toContain('未运行 0')
    expect(t).not.toContain('失败 0')
    expect(t).toContain('按时 13')
  })
})

// ============================================================================ I-5：哈希头
describe('Judge C5 I-5：持仓响应是 ok 时必须带哈希头', () => {
  let now: Date
  let gw: FakeGateway
  let plat: ReturnType<typeof memoryPlatform>
  const clock = () => now
  beforeEach(async () => {
    now = new Date(NOW_OK)
    gw = await fakeGateway(EXAMPLE.OK, clock)
    plat = memoryPlatform(gw.transport, () => now.getTime())
  })
  async function paired() {
    const s = new Session(plat, { base: '', clock })
    await s.boot()
    expect((await s.pairWith(gw.code, '测试机')).ok).toBe(true)
    await s.syncNow()
    return s
  }

  it('ok、内容合规、但没有哈希头：不落地、不换上，写明原因', { timeout: APP_TIMEOUT }, async () => {
    gw.holdings.noHash = true
    const s = await paired()
    expect(plat.store.names()).not.toContain('holdings')
    expect(s.state.holdings).toBeNull()
    expect(s.state.holdingsNote).toContain('没有带哈希头')
  })

  it('网关的 missing 答复没有哈希头：照收（没有内容）', { timeout: APP_TIMEOUT }, async () => {
    gw.holdings.raw = null
    const s = await paired()
    const r = parseHoldings(s.state.holdings!.raw)
    expect(r.ok && r.doc.status).toBe('missing')
  })
})

// ============================================================================ I-6：每一页顶上都有两条提示
describe('Judge C5 I-6：每一页顶上都有"没记成的记录"提示（个股详情、裁判也有）', () => {
  it('有一条被拒的记录：今日（待办、候选、复盘）、个股详情、账本（纸面、持仓）、决策（日志、对账）、裁判、我（健康、设置）都显示', { timeout: APP_TIMEOUT }, async () => {
    const now = new Date(NOW_OK)
    const gw = await fakeGateway(EXAMPLE.OK, () => now)
    const plat = memoryPlatform(gw.transport, () => now.getTime())
    render(<LiveApp platform={plat} clock={() => now} localZone={ZONE} />)
    await waitFor(() => expect(screen.getByTestId('pair-code')).toBeTruthy(), { timeout: 5000 })
    fireEvent.change(screen.getByTestId('pair-code'), { target: { value: gw.code } })
    fireEvent.change(screen.getByTestId('pair-name'), { target: { value: '测试机' } })
    fireEvent.click(screen.getByTestId('pair-submit'))
    // P3-23：两份克隆并发时，配对加首次同步在这里等过 5 秒以上（v25 那轮的唯一失败）。用例本身给了 15 秒，里面的等待放到 10 秒
    await waitFor(() => expect(document.body.textContent).toContain('合并 30 条'), { timeout: 10_000 })
    await gw.setBundle(EXAMPLE.STALE)
    openCard(screen.getAllByTestId('today-card')[0])
    fireEvent.click(within(screen.getAllByTestId('today-card')[0]).getByText('照做'))
    fireEvent.click(screen.getByText('提交'))
    await waitFor(() => expect(screen.getByTestId('parked-bar')).toBeTruthy(), { timeout: 10_000 })
    const tab = (n: string) => fireEvent.click(within(screen.getByRole('navigation')).getByText(n))
    const seen: Record<string, boolean> = {}
    const look = (name: string) => (seen[name] = screen.queryByTestId('parked-bar') !== null)
    look('今日·待办')
    fireEvent.click(screen.getByTestId('sub-candidates'))
    look('今日·候选')
    fireEvent.click(screen.getAllByTestId('candidate')[0])
    look('个股详情')
    fireEvent.click(screen.getByTestId('stock-back'))
    // C14：今日页的"复盘"子页做出来了，加回来看这一页
    fireEvent.click(screen.getByTestId('sub-review'))
    look('今日·复盘')
    tab('持仓')
    look('账本·纸面')
    fireEvent.click(screen.getByTestId('sub-holdings'))
    look('账本·持仓')
    tab('记录')
    look('决策·日志')
    fireEvent.click(screen.getByTestId('sub-reconcile'))
    look('决策·对账')
    tab('记分')
    look('裁判')
    tab('我')
    look('我·健康')
    fireEvent.click(screen.getByTestId('me-settings'))
    look('我·设置')
    expect(Object.entries(seen).filter(([, v]) => !v)).toEqual([])
    expect(Object.keys(seen)).toHaveLength(11)
  })
})
