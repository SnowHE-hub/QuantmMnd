import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { SecureState } from '../src/native/privacyScreen'

// 设计第二轮 · 批次 1 修订（Judge 报告 2026-11-17 的 P2-1、P2-2 和 P3 各条；主控裁定 D19–D21）。
// 预登记见 docs/design_r2_batch1_fix_prereg.md。除 P3-13（只缺测试）外，每条都先在 ce58305 的实现上跑出过失败。

const secure = vi.hoisted(() => ({ calls: [] as boolean[], state: 'ok' as SecureState }))
vi.mock('../src/native/privacyScreen', () => ({
  useSecureScreen: (sensitive: boolean): SecureState => {
    secure.calls.push(sensitive)
    return sensitive ? secure.state : 'ok'
  },
}))

import App, { noticeSpecs } from '../src/App'
import { HIDE_KEY } from '../src/components/money'
import { Banner } from '../src/components/ui'
import { Candidates } from '../src/pages/Candidates'
import { pnlTotal } from '../src/pages/Holdings'
import { Pairing } from '../src/pages/Pairing'
import { EXAMPLE } from '../src/fixtures'
import { NOW_OK, ONLINE, ZONE, clockOf, pickScenario } from './helpers'
import { APP_TIMEOUT } from './timeouts'

const root = join(__dirname, '..')
const settle = () => act(async () => undefined)
const nav = () => screen.getByRole('navigation')
const tab = (name: string) => fireEvent.click(within(nav()).getByText(name))
const scenario = (label: string) => {
  // 批次 3（3.3）起示例场景在 我 › 设置 › 版本 里，走共用的 pickScenario
  pickScenario(label)
}
async function go(tabName: string, sub: string | null) {
  tab(tabName)
  if (sub) {
    const el = screen.getByTestId(sub)
    if (el.tagName === 'BUTTON') fireEvent.click(el)
  }
  await settle()
}
/** 规格 4.14.2 的界面禁词 */
const BANNED = [
  '由字段拼出', '字段', '白名单', 'hr-1', 'hr-2', 'ha-1', '旁路', '开关没有打开', '等权占位', '占位',
  '导出', '后端', 'fixture', '快照', '网关', '哈希', '链头', '主链', '回执', '冻结', 'late',
  '原话照录', '比例版', '死人开关', '使用镜', '空着：', '还没有实现', '没有导出', '电脑没有写原因',
  '机器可读', '一次性任务', '产物',
]
const bannedIn = (text: string) => BANNED.filter((w) => text.includes(w))

beforeEach(() => {
  cleanup()
  secure.calls.length = 0
  secure.state = 'ok'
  window.localStorage.removeItem(HIDE_KEY)
})

describe('P2-1：被挤掉的横幅进"系统状态"弹层（规格 3.9）', () => {
  it('陈旧又离线：页面上只画陈旧一条；"离线"和最后同步的时刻在系统状态弹层里读得到', { timeout: APP_TIMEOUT }, async () => {
    render(<App />)
    scenario('陈旧（电脑关机）')
    for (const [t, sub] of [
      ['今日', 'sub-todo'],
      ['今日', 'sub-candidates'],
      ['持仓', 'sub-paper'],
      ['记分', null],
    ] as const) {
      await go(t, sub)
      expect(Array.from(document.body.querySelectorAll('[data-banner]')).map((b) => b.getAttribute('data-testid'))).toEqual(['stale-bar'])
      fireEvent.click(screen.getByTestId('status-btn'))
      const notes = screen.getAllByTestId('status-note').map((x) => x.textContent ?? '')
      // 落选的那条（离线）一定列着，带着它的说明
      const offline = notes.find((n) => n.startsWith('离线'))
      expect([t, sub, offline !== undefined]).toEqual([t, sub, true])
      expect(offline).toContain('最后同步 11-26')
      // 画在页面上的那条也列着：弹层是全部提示的清单
      expect(notes.some((n) => n.includes('不是今天的'))).toBe(true)
      fireEvent.click(screen.getByTestId('sheet-ok'))
    }
  })

  it('换页之后，上一页落选的提示不留在弹层里；正常场景弹层里没有任何提示', async () => {
    render(<App />)
    fireEvent.click(screen.getByTestId('status-btn'))
    expect(screen.queryAllByTestId('status-note')).toHaveLength(0)
    fireEvent.click(screen.getByTestId('sheet-ok'))
    scenario('机器离线')
    await go('今日', 'sub-todo')
    fireEvent.click(screen.getByTestId('status-btn'))
    expect(screen.getAllByTestId('status-note').map((x) => x.textContent).join('\n')).toContain('离线')
    fireEvent.click(screen.getByTestId('sheet-ok'))
    // 设置页没有自己的数据横幅：只剩离线一条，不带今日页的"可以先记"那一句
    await go('我', 'me-settings')
    fireEvent.click(screen.getByTestId('status-btn'))
    const notes = screen.getAllByTestId('status-note').map((x) => x.textContent ?? '')
    expect(notes.filter((n) => n.startsWith('离线'))).toHaveLength(1)
  })
})

describe('P2-2：S2 守卫测试不受换行影响', () => {
  it('源码是 CRLF 时，截出来的 isSensitive 函数体仍与基线逐字相同', async () => {
    const { cutFn, IS_SENSITIVE_BASE } = await import('./s2guard')
    const src = readFileSync(join(root, 'src', 'App.tsx'), 'utf8')
    const lf = src.replace(/\r\n/g, '\n')
    const crlf = lf.replace(/\n/g, '\r\n')
    expect(crlf).toContain('\r\n')
    expect(cutFn(lf, 'export function isSensitive(')).toBe(IS_SENSITIVE_BASE)
    expect(cutFn(crlf, 'export function isSensitive(')).toBe(IS_SENSITIVE_BASE)
  })
})

describe('P3-1、P3-14b：持仓表的名称', () => {
  it('"示例"标签不和名称挤在同一行（360 宽时名称不被截成"示…"），而是和代码在一行；名称字重 500', async () => {
    render(<App />)
    scenario('含持仓金额')
    await go('持仓', 'sub-holdings')
    const rows = screen.getAllByTestId('holding-row')
    expect(rows.length).toBeGreaterThan(0)
    for (const row of rows) {
      const name = within(row).getByTestId('holding-name')
      expect(name.parentElement!.querySelector('[data-testid="example-tag"]')).toBeNull()
      const code = within(row).getByTestId('holding-code')
      expect(code.parentElement!.querySelector('[data-testid="example-tag"]')).not.toBeNull()
      expect(within(row).getAllByTestId('example-tag')).toHaveLength(1)
      // 名称在代码前面
      expect(name.compareDocumentPosition(code) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
      expect(name.className).toContain('font-medium')
      expect(name.className).toContain('text-t3')
    }
  })
})

describe('P3-2：候选页十行一屏', () => {
  it('页头两句的间距压紧，行高 58、上下内边距 6：56 + 22 + 8 + 36 + 8 + 8 + 10 × 58 = 718，小于底部导航上沿 726（412×790）', () => {
    render(<Candidates bundle={EXAMPLE.OK} clock={clockOf(EXAMPLE.OK, NOW_OK)} sync={ONLINE} localZone={ZONE} onOpen={() => undefined} />)
    const rows = screen.getAllByTestId('candidate')
    expect(rows).toHaveLength(10)
    for (const r of rows) {
      expect(r.className).toContain('min-h-[58px]')
      // 内边距 8 时，名称 24 + 代码 18 + 16 + 1 的边线把行撑到 59，min-h 管不住；6 时是 55，行高才由 58 决定
      expect(r.className).toContain('py-1.5')
      expect(r.className).not.toMatch(/(^|\s)py-2(\s|$)/)
    }
    const lead = screen.getByTestId('page-lead').parentElement!
    expect(lead.className).toContain('mb-2')
    expect(lead.className).not.toContain('mb-3')
    const st = screen.getByTestId('fixed-statement')
    expect(st.className).toContain('mb-2')
    // 固定声明的字号和原文不变
    expect(st.className).toContain('text-t5')
  })
})

describe('P3-4（D21）："不需要你做"里每一行都能点', () => {
  it('已排除、市场态势点开是底部弹层，里面是已有数据的简短说明；盘前候选仍然去候选页', async () => {
    render(<App />)
    const group = screen.getByTestId('no-action')
    const rows = Array.from(group.children) as HTMLElement[]
    expect(rows.length).toBeGreaterThanOrEqual(3)
    for (const r of rows) expect([r.textContent, r.tagName]).toEqual([r.textContent, 'BUTTON'])

    const veto = rows.find((r) => r.textContent!.startsWith('已排除'))!
    fireEvent.click(veto)
    let sheet = screen.getByRole('dialog')
    expect(sheet.getAttribute('data-raw')).toBeNull()
    expect(sheet.textContent).toContain('216')
    expect(sheet.textContent).toContain('没有进入候选')
    expect(bannedIn(sheet.textContent ?? '')).toEqual([])
    fireEvent.click(screen.getByTestId('sheet-ok'))
    expect(screen.queryByRole('dialog')).toBeNull()

    const regime = rows.find((r) => r.textContent!.startsWith('市场态势'))!
    fireEvent.click(regime)
    sheet = screen.getByRole('dialog')
    expect(sheet.getAttribute('data-raw')).toBeNull()
    expect(sheet.textContent).toContain('震荡轮动')
    expect(sheet.textContent).toContain('第 7 天')
    expect(bannedIn(sheet.textContent ?? '')).toEqual([])
    fireEvent.click(screen.getByTestId('sheet-ok'))

    fireEvent.click(rows.find((r) => r.textContent!.startsWith('盘前候选'))!)
    await settle()
    expect(screen.getByTestId('candidates')).toBeTruthy()
  })

  it('电脑写的别的句子（认不出的）也能点开，原样在弹层里', async () => {
    render(<App />)
    scenario('空')
    await go('今日', 'sub-todo')
    const rows = Array.from(screen.getByTestId('no-action').children) as HTMLElement[]
    for (const r of rows) expect(r.tagName).toBe('BUTTON')
    const other = rows.find((r) => r.textContent!.includes('不是调仓日'))!
    fireEvent.click(other)
    expect(screen.getByRole('dialog').textContent).toContain('今天不是调仓日')
  })
})

describe('P3-9（D21）：决策日志的"详情"弹层是用户的话，纳入禁词扫描', () => {
  it('没有 data-raw；没有禁词；序号和校验码前 8 位仍在；写明记在哪本账本', async () => {
    render(<App />)
    await go('记录', 'sub-log')
    const day = screen.getAllByTestId('decision-day').find((d) => !d.textContent!.includes('没有记录'))!
    fireEvent.click(within(day).getAllByRole('button')[0])
    const items = within(day).getAllByTestId('decision-item')
    expect(items.length).toBeGreaterThan(0)
    for (const it of items) {
      fireEvent.click(within(it).getByTestId('decision-detail'))
      const sheet = screen.getByTestId('decision-detail-sheet')
      expect(sheet.getAttribute('data-raw')).toBeNull()
      const text = sheet.textContent ?? ''
      expect(bannedIn(text)).toEqual([])
      expect(text).toMatch(/序号 \d+/)
      expect(text).toMatch(/校验码 [0-9a-f]{8}/)
      expect(text).toMatch(/记在(系统账本|你的个人账本)/)
      fireEvent.click(screen.getByTestId('sheet-ok'))
    }
  })
})

describe('P3-10：同步被拒的原因不丢，收在"电脑上的原话"弹层里', () => {
  it.each([
    ['rejected', 'notice-rejected'],
    ['refused', 'notice-refused'],
  ] as const)('%s', (kind, id) => {
    const reason = '第 3 份文件的摘要对不上（示例原因）'
    const specs = noticeSpecs({ kind, message: reason })
    expect(specs).toHaveLength(1)
    render(<Banner spec={specs[0]} />)
    const b = screen.getByTestId(id)
    // 页面上只有人话，没有电脑的原因
    expect(b.textContent).not.toContain(reason)
    fireEvent.click(within(b).getByTestId('banner-raw'))
    const sheet = screen.getByRole('dialog')
    expect(sheet.getAttribute('data-raw')).toBe('1')
    expect(sheet.textContent).toContain(reason)
  })

  it('没有原因的提示（时间不准、证书、过期）没有"查看原因"', () => {
    for (const n of [{ kind: 'clock' }, { kind: 'tls' }, { kind: 'cache_expired' }] as const) {
      cleanup()
      render(<Banner spec={noticeSpecs(n)[0]} />)
      expect(screen.queryByTestId('banner-raw')).toBeNull()
    }
  })
})

describe('P3-12：配对页的按钮是次按钮，高度不小于 44', () => {
  it('没有实心按钮；"配对"有 min-h-11', () => {
    render(<Pairing revoked={false} onPair={async () => ({ ok: true })} />)
    const b = screen.getByTestId('pair-submit')
    expect(b.getAttribute('data-btn')).toBe('secondary')
    expect(b.className).toContain('min-h-11')
    expect(b.className).not.toMatch(/(^|\s)bg-accent(\s|$)/)
    expect(document.body.querySelectorAll('[data-btn="primary"]')).toHaveLength(0)
    for (const el of Array.from(document.body.querySelectorAll('button'))) expect(el.className).toMatch(/min-h-(11|12|14)/)
  })
})

describe('P3-13：盈亏合计，浮点相加会算错的一组数', () => {
  it('八行 13 位整数的金额：用 Number 相加再取两位小数差一分；pnlTotal 与整数"分"上的手算一致', () => {
    const vals = ['9597056055440.29', '9542291998862.98', '9672185420989.52', '9869893550871.91', '9074559688568.99', '9209633827209.19', '9992760121821.05', '9384064465760.03']
    // 手算：把每个数拆成"分"，用 BigInt 相加
    const cents = vals.reduce((a, s) => a + BigInt(s.replace('.', '')), BigInt(0)).toString()
    const exact = `${cents.slice(0, -2)}.${cents.slice(-2)}`
    expect(exact).toBe('76342445129523.96')
    // 这组数的意义所在：浮点相加的结果确实不同（否则这条用例抓不住浮点变异）
    const float = vals.reduce((a, s) => a + Number(s), 0).toFixed(2)
    expect(float).not.toBe(exact)
    const t = pnlTotal(vals.map((v, i) => ({ ticker: `t${i}`, market_value: v, cost: v, unrealized_pnl: v })))!
    expect(t.pnl).toBe(exact)
    // 不取两位小数、直接把浮点和转成字符串的写法，在小数上就会错：0.10 + 0.20
    expect(String(0.1 + 0.2)).not.toBe('0.3')
    expect(pnlTotal([{ ticker: 'a', market_value: '1.10', cost: '1.00', unrealized_pnl: '0.10' }, { ticker: 'b', market_value: '1.20', cost: '1.00', unrealized_pnl: '0.20' }])).toEqual({ pnl: '0.30', pct: '15.00' })
    // 有正有负
    const mixed = pnlTotal([
      { ticker: 'a', market_value: '1.00', cost: '9597056055440.29', unrealized_pnl: '-9597056055440.29' },
      { ticker: 'b', market_value: '1.00', cost: '9597056055440.30', unrealized_pnl: '9597056055440.30' },
    ])!
    expect(mixed.pnl).toBe('0.01')
  })
})

describe('P3-14a：页脚下不再单独挂着"数据说明"', () => {
  it('批次 1 的四页："数据说明"收进页脚行尾的 ⓘ 图标按钮；纸面的档位说明也并进去', async () => {
    render(<App />)
    scenario('含持仓金额')
    for (const [t, sub, page] of [
      ['今日', 'sub-todo', 'today'],
      ['今日', 'sub-candidates', 'candidates'],
      ['持仓', 'sub-paper', 'paper'],
      ['持仓', 'sub-holdings', 'holdings'],
    ] as const) {
      await go(t, sub)
      const el = screen.getByTestId(page)
      expect([page, (el.textContent ?? '').includes('数据说明'), (el.textContent ?? '').includes('档位说明')]).toEqual([page, false, false])
      for (const raw of within(el).queryAllByTestId('raw-words')) {
        expect(raw.closest('[data-testid="page-foot"]')).not.toBeNull()
        expect(raw.getAttribute('data-btn')).toBe('icon')
        expect(raw.getAttribute('aria-label')).toBe('数据说明')
        expect(raw.className).toContain('min-h-11')
        expect(raw.className).toContain('min-w-11')
      }
    }
    // 纸面：页脚的 ⓘ 点开是"电脑上的原话"，档位说明在里面
    await go('持仓', 'sub-paper')
    expect(screen.queryByTestId('tier-note')).toBeNull()
    fireEvent.click(within(screen.getByTestId('paper')).getByTestId('raw-words'))
    const sheet = screen.getByRole('dialog')
    expect(sheet.getAttribute('data-raw')).toBe('1')
    expect(sheet.textContent).toContain('三档纸面账户用化名')
  })
})

describe('P3-14c（D21）：陈旧横幅和"补记"不再矛盾', () => {
  it('今日页陈旧：横幅写"现在记录会标为补记"，不写"更新后才能记录"', async () => {
    render(<App />)
    scenario('陈旧（电脑标的）')
    await go('今日', 'sub-todo')
    const b = screen.getByTestId('stale-bar')
    expect(b.textContent).toContain('这是 11-20 的内容，不是今天的')
    expect(b.textContent).toContain('今天应该看到 11-23。现在记录会标为补记。')
    expect(document.body.textContent).not.toContain('更新后才能记录')
    // 卡上的入口和横幅说的是同一件事
    for (const r of screen.getAllByTestId('card-record')) expect(r.textContent).toBe('补记')
  })
})

describe('R1（复核后）：系统状态弹层和横幅里的日期不在中间折行', () => {
  const DATE = /(\d{4}-)?\d{2}-\d{2}( \d{2}:\d{2})?/g
  /** el 里的每个日期，都整个落在一个 whitespace-nowrap 的元素里 */
  function datesKeptWhole(el: HTMLElement): [string, boolean][] {
    const text = el.textContent ?? ''
    const dates = text.match(DATE) ?? []
    const whole = Array.from(el.querySelectorAll('.whitespace-nowrap')).map((x) => x.textContent ?? '')
    return dates.map((d) => [d, whole.some((w) => w.includes(d))])
  }
  it('陈旧又离线：弹层每条提示、"上次同步"和页面横幅里的日期都不折行；文字不变', async () => {
    render(<App />)
    scenario('陈旧（电脑关机）')
    await go('今日', 'sub-todo')
    const banner = screen.getByTestId('stale-bar')
    expect(banner.textContent).toBe('这是 11-25 的内容，不是今天的今天应该看到 11-30。现在记录会标为补记。')
    const bannerDates = datesKeptWhole(banner)
    expect(bannerDates.length).toBe(2)
    expect(bannerDates).toEqual(bannerDates.map(([d]) => [d, true]))
    fireEvent.click(screen.getByTestId('status-btn'))
    const notes = screen.getAllByTestId('status-note')
    expect(notes.map((n) => n.textContent)).toEqual(['这是 11-25 的内容，不是今天的：今天应该看到 11-30。现在记录会标为补记。', '离线：最后同步 11-26 07:12。'])
    let n = 0
    for (const note of notes) {
      const ds = datesKeptWhole(note)
      n += ds.length
      expect(ds).toEqual(ds.map(([d]) => [d, true]))
    }
    expect(n).toBe(3)
    const last = screen.getByTestId('status-last-sync')
    const ls = datesKeptWhole(last)
    expect(ls.length).toBeGreaterThan(0)
    expect(ls).toEqual(ls.map(([d]) => [d, true]))
  })
})
