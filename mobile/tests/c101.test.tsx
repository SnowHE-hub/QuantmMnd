import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { beforeEach, describe, expect, it } from 'vitest'
import App from '../src/App'
import { ExampleTag, StockName } from '../src/components/stock'
import { Button } from '../src/components/ui'
import type { PaperSummary } from '../src/contract/types'
import { pct } from '../src/pages/Paper'
import { holdingsView, parseHoldings } from '../src/data/holdings'
import type { Bundle } from '../src/data/snapshot'
import { EXAMPLE } from '../src/fixtures'
import { exampleHoldings } from '../src/fixtures/b5'
import { exCode } from '../src/fixtures/codes'
import { patchFile } from '../src/fixtures/build'
import { FAMOUS_CODES } from '../src/fixtures/famous'
import { Holdings } from '../src/pages/Holdings'
import { Paper } from '../src/pages/Paper'
import { StockDetail } from '../src/pages/StockDetail'
import { NOW_OK, ONLINE, P, ZONE, clockOf, phoneAt } from './helpers'
import { APP_TIMEOUT } from './timeouts'

// C10.1：Judge C10 的条件（C-1 到 C-5）、审美建议 1 到 10、G-1 和 G-2。
// 每一条都有会失败的测试；变异清单在设计说明里。

const root = join(__dirname, '..')
const props = (b: Bundle, now = NOW_OK) => ({ bundle: b, clock: clockOf(b, now), sync: ONLINE, localZone: ZONE })
/**
 * 批次 2.2 起示例的纸面文件换成合成导出（src/fixtures/paper_s1.json），三档的“账户减对照”都是负数。
 * 这里要查正负两种写法，由合成样例改出一个正数：三档的账户减对照改成 +0.0012（只在这条测试里）
 */
const SIGNED = patchFile(EXAMPLE.OK, `${P}/judge/paper_summary.json`, (d) => {
  ;(d.data as { tiers: Record<string, Record<string, unknown>> }).tiers.paper_c.account_minus_control = 0.0012
})

beforeEach(() => cleanup())

// ---------------------------------------------------------------------------- 颜色和对比度
const lin = (c: number) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4)
const rgb = (h: string) => [1, 3, 5].map((i) => lin(parseInt(h.slice(i, i + 2), 16) / 255))
const Y = (h: string) => {
  const [r, g, b] = rgb(h)
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}
/** WCAG 2.x 对比度 */
const contrast = (a: string, b: string) => {
  const x = Y(a)
  const y = Y(b)
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05)
}
const css = readFileSync(join(root, 'src', 'styles', 'index.css'), 'utf8')
function tokens(block: string): Record<string, string> {
  return Object.fromEntries([...block.matchAll(/--([a-z0-9-]+):\s*(#[0-9a-f]{6})\b/gi)].map((m) => [m[1], m[2].toLowerCase()]))
}
const LIGHT = tokens(css.slice(css.indexOf(':root {'), css.indexOf('DARK-BEGIN')))
const DARK = tokens(css.slice(css.indexOf('DARK-BEGIN'), css.indexOf('DARK-END')))
const THEMES = [
  ['浅色', LIGHT],
  ['深色', DARK],
] as const
// 设计第二轮：raised、grey-soft 两个底色已删；amber-soft 改名 warn-soft；新增 err-soft
const BACKS = ['bg', 'surface', 'muted', 'seg', 'accent-soft', 'warn-soft', 'err-soft']

describe('C10.1 对比度（Judge C-3、第 4 节）', () => {
  it('文字色 ink、sub、faint 在所有背景上都不小于 4.5:1（深浅两套）', () => {
    for (const [name, t] of THEMES) {
      for (const fg of ['ink', 'sub', 'faint']) {
        for (const bg of BACKS) expect([name, fg, bg, contrast(t[fg], t[bg]) >= 4.5]).toEqual([name, fg, bg, true])
      }
    }
  })

  it('强调色、琥珀文字在它们会出现的背景上不小于 4.5:1；强调色块、深色块上的文字也是', () => {
    const pairs: [string, string][] = [
      ['accent', 'surface'],
      ['accent', 'bg'],
      ['accent', 'muted'],
      ['accent', 'accent-soft'],
      ['warn', 'warn-soft'],
      ['warn', 'surface'],
      ['warn', 'bg'],
      ['warn', 'muted'],
      ['on-accent', 'accent'],
      // 深色块（strong）已删：错误改成 err 色描边，块里的字是 ink 对 surface（上一条用例已查）
    ]
    for (const [name, t] of THEMES) for (const [fg, bg] of pairs) expect([name, fg, bg, contrast(t[fg], t[bg]) >= 4.5]).toEqual([name, fg, bg, true])
  })

  it('图形色（分类色、强调色、中性条形、琥珀图形）对卡片底、页面底和条形轨道都不小于 3:1', () => {
    for (const [name, t] of THEMES) {
      // 设计第二轮（规格 2.5）：系列色只画在卡片底（surface）上；强调色、中性条形、琥珀图形还会画在页面底和轨道上
      for (const fg of ['s1', 's2', 's3', 's4']) expect([name, fg, contrast(t[fg], t.surface) >= 3]).toEqual([name, fg, true])
      for (const fg of ['accent', 's-neutral', 'warn-mark', 'err']) {
        for (const bg of ['surface', 'bg', 'muted']) expect([name, fg, bg, contrast(t[fg], t[bg]) >= 3]).toEqual([name, fg, bg, true])
      }
    }
  })
})

// ---------------------------------------------------------------------------- 图形
describe('C10.1 图形（Judge C-1、C-2、C-5，建议 4、5、6）', () => {
  it('子项贡献用中性色，条旁不标 ↑↓；常规方向只在"查看数字"表里；页面写明整页同一刻度', () => {
    render(<StockDetail {...props(EXAMPLE.OK)} ticker={exCode(50)} onBack={() => undefined} />)
    const bars = screen.getAllByTestId('driver-bar')
    expect(bars.length).toBeGreaterThan(3)
    for (const x of bars) expect(x.querySelector('[data-bar]')!.getAttribute('class')!.split(' ')).toContain('bg-s-neutral')
    for (const x of bars) expect(x.querySelector('[data-bar]')!.getAttribute('class')).not.toMatch(/accent|pnl/)
    for (const p of screen.getAllByTestId('pillar')) {
      const outside = Array.from(p.querySelectorAll('*'))
        .filter((e) => !e.closest('details') && e.children.length === 0)
        .map((e) => e.textContent)
        .join('')
      expect(outside).not.toMatch(/[↑↓]/)
    }
    expect(screen.getByTestId('driver-note').textContent).toContain('整页用同一把尺')
    const head = within(screen.getAllByTestId('driver-numbers')[0]).getAllByRole('columnheader').map((x) => x.textContent)
    expect(head).toEqual(['子项', '子项分', '常规方向', '贡献'])
  })

  it('子项贡献整页同一刻度（Judge C-1）：一维的贡献小、另一维的大时，小的那维的条也按全页最大值画，不各自满格', () => {
    const t = exCode(50)
    const path = `${P}/research/stock_${t.toLowerCase().replace('.', '_')}.json`
    const b = patchFile(EXAMPLE.OK, path, (d) => {
      const dims = (d.data as { pillars: { dims: Record<string, { drivers: { contribution: number }[] }> } }).pillars.dims
      dims.price.drivers.forEach((x, i) => (x.contribution = [2, -1, 0.5][i]))
    })
    render(<StockDetail {...props(b)} ticker={t} onBack={() => undefined} />)
    const bars = screen.getAllByTestId('driver-bar')
    for (const x of bars) expect(Number(x.getAttribute('data-max'))).toBe(12.5)
    const price = screen.getAllByTestId('pillar').find((p) => p.textContent!.includes('量价波动'))!
    const w = within(price)
      .getAllByTestId('driver-bar')
      .map((x) => parseFloat((x.querySelector('[data-bar]') as HTMLElement).style.width))
    // 设计第二轮：条形只留一种，从左边起画（不再是零在中间的半幅），所以长度 = |贡献| / 全页最大值
    expect(w.map((v) => Math.round(v * 1000) / 1000)).toEqual([16, 8, 4])
    // 负贡献：数值带 −（U+2212），读屏标签里也带
    const neg = within(price).getAllByTestId('driver-bar')[1]
    expect(neg.getAttribute('data-value')).toBe('-1')
    expect(neg.getAttribute('aria-label')).toContain('−1.0')
    expect(neg.parentElement!.lastElementChild!.textContent).toBe('−1.0')
  })

  it('纸面的正负不再画条：对比表里看符号，正数带 +、负数带 −，全部 ink 色；中性色和轨道的对比度不小于 3:1', () => {
    render(<Paper {...props(SIGNED)} />)
    const d = (JSON.parse(SIGNED.files[`${P}/judge/paper_summary.json`]) as { data: PaperSummary }).data
    const names = Object.keys(d.tiers).sort()
    const cells = Array.from(screen.getByTestId('paper-table').querySelectorAll('tr[data-row="账户减对照"] td[data-tier]'))
    const vals = names.map((k) => d.tiers[k].account_minus_control as number)
    expect([vals.some((v) => v < 0), vals.some((v) => v > 0)]).toEqual([true, true])
    cells.forEach((c, i) => {
      expect(c.textContent).toBe(pct(vals[i]))
      expect(c.textContent!.startsWith(vals[i] > 0 ? '+' : '−')).toBe(true)
      expect(c.className).toContain('text-ink')
      expect(c.className).not.toMatch(/pnl|accent|warn/)
    })
    for (const [, t] of THEMES) expect(contrast(t['s-neutral'], t.muted)).toBeGreaterThanOrEqual(3)
  })

  it('不给分的一维：虚线空轨道用弱文字色（看得清），不用细线色', () => {
    render(<StockDetail {...props(EXAMPLE.OK)} ticker={exCode(50)} onBack={() => undefined} />)
    const empty = screen.getAllByTestId('pillar-bar-empty')
    expect(empty.length).toBeGreaterThan(0)
    for (const e of empty) {
      expect(e.className).toContain('border-dashed')
      expect(e.className).toContain('border-faint')
      expect(e.className).not.toContain('border-line')
      expect(e.getAttribute('aria-label')).toContain('不给分')
    }
  })

  it('持仓表格每行的色块 = 条里同一行那一段的颜色；并进"其余"的几行用"其余"那一段的颜色（Judge 变异 Y6）', () => {
    const p = parseHoldings(exampleHoldings(P, NOW_OK))
    const base = p.ok ? p.doc : null
    const rows = Array.from({ length: 6 }, (_, i) => ({ action: '坚定持有', holding_days: 10 + i, name: `示例${i}`, ticker: exCode(60 + i), weight_pct: 20 - i }))
    const doc = { ...base!, data: { ...base!.data!, page: { ...base!.data!.page, holdings: rows } } }
    render(<Holdings secure="ok" doc={doc} view={holdingsView(base, phoneAt(NOW_OK))} />)
    const segCls = new Map(
      Array.from(screen.getByTestId('holdings-stack').querySelectorAll('[data-seg]')).map((s) => {
        // 段上写的 data-cls 就是它实际用的底色类
        expect((s.getAttribute('class') ?? '').split(' ')).toContain(s.getAttribute('data-cls'))
        return [s.getAttribute('data-key'), s.getAttribute('data-cls')]
      }),
    )
    expect(segCls.size).toBe(5)
    expect(new Set(segCls.values()).size).toBe(5)
    screen.getAllByTestId('holding-row').forEach((r, i) => {
      const sw = within(r).getByTestId('swatch').getAttribute('data-cls')
      const want = i < 4 ? segCls.get(rows[i].ticker) : segCls.get('__rest')
      expect([i, sw]).toEqual([i, want])
    })
  })
})

// ---------------------------------------------------------------------------- 示例代码
describe('C10.1 示例代码（Judge C-4）', () => {
  const CODE = /\d{6}\.(SH|SZ|BJ)/
  /** 页面上含股票代码、但父元素和祖父元素里都没有"示例"标签的文字 */
  function untagged(): string[] {
    const out: string[] = []
    const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT)
    for (let n = w.nextNode(); n; n = w.nextNode()) {
      const t = n.textContent ?? ''
      if (!CODE.test(t)) continue
      const p = n.parentElement!
      if (![p, p.parentElement].some((e) => e && e.querySelector('[data-testid="example-tag"]'))) out.push(t)
    }
    return out
  }
  const tab = (name: string) => fireEvent.click(Array.from(screen.getByRole('navigation').querySelectorAll('button')).find((b) => b.textContent === name)!)

  it('示例模式下，页面上每个股票代码旁边都有"示例"标签（今日、记录弹层、候选、个股详情、持仓、决策日志）', { timeout: APP_TIMEOUT }, async () => {
    render(<App />)
    let seen = 0
    const check = (where: string) => {
      seen += ((document.body.textContent ?? '').match(new RegExp(CODE.source, 'g')) ?? []).length
      expect([where, untagged()]).toEqual([where, []])
    }
    check('今日')
    const card = screen.getAllByTestId('today-card')[1]
    fireEvent.click(within(card).getByTestId('card-record'))
    fireEvent.click(within(card).getByText('不照做'))
    check('记录弹层')
    fireEvent.click(within(screen.getByRole('dialog')).getAllByRole('button').find((b) => b.textContent === '撤回')!)
    fireEvent.click(screen.getByTestId('sub-candidates'))
    check('候选')
    fireEvent.click(screen.getAllByTestId('candidate')[0])
    expect(screen.getByTestId('stock-detail').dataset.view).toBe('ok')
    check('个股详情')
    tab('持仓')
    fireEvent.click(screen.getByTestId('sub-holdings'))
    // 个人层的页面要等禁止截图和解锁确认之后才画
    expect((await screen.findAllByTestId('holding-row')).length).toBe(3)
    check('持仓')
    tab('记录')
    // 批次 3（3.1）：有记录的日子直接列出时间线，不用再点开
    await screen.findAllByTestId('decision-day')
    expect(screen.getAllByTestId('decision-item').length).toBeGreaterThan(1)
    check('决策日志')
    expect(seen).toBeGreaterThan(15)
  })

  it('联网模式（外壳没有声明示例模式）不出现"示例"标签', () => {
    render(
      <>
        <StockName name="示例甲" ticker="605168.SH" />
        <ExampleTag />
      </>,
    )
    expect(screen.queryAllByTestId('example-tag')).toHaveLength(0)
  })

  it('示例快照、示例持仓、exCode 生成的代码里没有一个知名代码；示例持仓的代码过得了隐私闸', () => {
    expect(FAMOUS_CODES.length).toBeGreaterThan(100)
    expect(FAMOUS_CODES).toEqual(expect.arrayContaining(['600000', '300750', '688981', '600519', '000001']))
    const famous = new Set(FAMOUS_CODES)
    for (let n = 1; n < 100; n++) expect([n, famous.has(exCode(n).slice(0, 6))]).toEqual([n, false])
    const files = Object.values(EXAMPLE).flatMap((b) => (b && typeof b === 'object' && 'files' in b ? Object.values((b as Bundle).files) : []))
    expect(files.length).toBeGreaterThan(50)
    const raw = [...files, exampleHoldings(P, NOW_OK)].join('\n')
    for (const c of FAMOUS_CODES) expect([c, new RegExp(`(?<![0-9])${c}(?![0-9])`).test(raw)]).toEqual([c, false])
    expect(parseHoldings(exampleHoldings(P, NOW_OK)).ok).toBe(true)
  })
})

// ---------------------------------------------------------------------------- 审美建议
describe('C10.1 审美建议（Judge 第 8 节）', () => {
  it('1. 触控目标不小于 44px：返回、分段控件、"记录"入口和三个按钮、弹层里的胶囊、"查看数字"、"再试一次"、"允许通知"', () => {
    render(<App />)
    const card = screen.getAllByTestId('today-card')[1]
    const rec = within(card).getByTestId('card-record')
    expect(rec.className).toContain('min-h-11')
    fireEvent.click(rec)
    const three = within(card)
      .getAllByRole('button')
      .filter((b) => ['照做', '不照做', '部分照做'].includes(b.textContent ?? ''))
    expect(three).toHaveLength(3)
    for (const b of three) expect(b.className).toContain('min-h-11')
    // 设计第二轮：页面切换由顶栏标题承担（不再有分段控件，"复盘"子页按规格 4.0 取消）；每个标题的可点区域不小于 44×44
    for (const b of ['sub-todo', 'sub-candidates']) {
      expect(screen.getByTestId(b).className).toContain('min-h-11')
      expect(screen.getByTestId(b).className).toContain('min-w-11')
    }
    expect(screen.queryByTestId('sub-review')).toBeNull()
    expect(screen.getByTestId('status-btn').className).toMatch(/min-h-11.*min-w-11/)
    expect(within(card).getByTestId('card-collapse').className).toMatch(/min-h-11.*min-w-11/)
    fireEvent.click(three[2])
    const chips = within(screen.getByRole('dialog'))
      .getAllByRole('button')
      .filter((x) => x.hasAttribute('aria-pressed'))
    expect(chips.length).toBeGreaterThan(5)
    for (const b of chips) expect(b.className).toContain('min-h-11')
    cleanup()
    render(<StockDetail {...props(EXAMPLE.OK)} ticker={exCode(50)} onBack={() => undefined} />)
    expect(screen.getByTestId('stock-back').className).toMatch(/min-h-11.*min-w-11/)
    for (const d of screen.getAllByTestId('pillar-numbers')) expect(d.querySelector('summary')!.className).toContain('min-h-11')
    // 解锁门的"再试一次"、通知的"去允许"要构造失败的解锁或被禁的通知才画得出来：在源码里核对它们用的是次按钮组件，
    // 再核对次按钮组件本身的可点区域不小于 44×44
    expect(readFileSync(join(root, 'src', 'App.tsx'), 'utf8')).toMatch(/<Button variant="secondary" onClick=\{retry\}[^>]*data-testid="unlock-retry"/)
    expect(readFileSync(join(root, 'src', 'pages', 'Settings.tsx'), 'utf8')).toMatch(/<Button variant="secondary" data-testid="reminders-allow"/)
    cleanup()
    render(<Button variant="secondary">再试一次</Button>)
    expect(screen.getByRole('button').className).toMatch(/min-h-11.*min-w-11/)
  })

  it('3. 纸面：短窗口的数不放大（表里全部同一字号，卡片里没有 t1、t2）；"只作描述"全页只说一次', () => {
    render(<Paper {...props(EXAMPLE.OK)} />)
    const card = screen.getByTestId('paper-compare')
    expect(card.querySelector('.text-t1, .text-t2')).toBeNull()
    const cells = Array.from(card.querySelectorAll('td[data-tier]'))
    // 主控 D25：示例文件（合成导出）带 full_hs300_ret，多一行“满仓沪深 300”：7 行 × 3 档
    expect(cells).toHaveLength(21)
    expect(new Set(cells.map((c) => c.className)).size).toBe(1)
    expect(within(card).getByTestId('paper-table').className).toContain('text-t4')
    const page = screen.getByTestId('paper').textContent!
    expect(page.split('只作描述').length - 1).toBe(1)
    expect(within(card).getByTestId('paper-note').textContent).toBe('时间还短，这些数只作描述，不用来下结论。')
  })

  it('7. "未经验证"在个股详情只出现一次（合成分旁的描边标签）；后端的原话"等权占位"不上屏', () => {
    render(<StockDetail {...props(EXAMPLE.OK)} ticker={exCode(50)} onBack={() => undefined} />)
    const text = screen.getByTestId('stock-detail').textContent!
    expect(text.split('未经验证').length - 1).toBe(1)
    expect(text).not.toContain('等权占位')
    const tags = screen.getAllByTestId('eqw-tag')
    expect(tags).toHaveLength(1)
    expect(tags[0].textContent).toBe('未经验证')
    expect(tags[0].getAttribute('data-tag')).toBe('outline')
  })

  it('8. 今日卡片默认折叠：先只有"记录"入口，点开才有三个按钮；三个按钮样式完全相同、没有默认项；能再收起', () => {
    render(<App />)
    const cards = screen.getAllByTestId('today-card')
    expect(cards.length).toBe(3)
    for (const c of cards) {
      const btns = () =>
        within(c)
          .queryAllByRole('button')
          .filter((b) => ['照做', '不照做', '部分照做'].includes(b.textContent ?? ''))
      expect(btns()).toHaveLength(0)
      fireEvent.click(within(c).getByTestId('card-record'))
      const b = btns()
      expect(b).toHaveLength(3)
      expect(new Set(b.map((x) => x.className)).size).toBe(1)
      for (const x of b) expect([x.hasAttribute('aria-pressed'), x.hasAttribute('autofocus'), document.activeElement === x]).toEqual([false, false, false])
      fireEvent.click(within(c).getByTestId('card-collapse'))
      expect(btns()).toHaveLength(0)
    }
  })

  it('9. 合并卡的买、卖写在同一句里、同一种样式（不暗示哪边更重要）', () => {
    render(<App />)
    const merged = screen.getAllByTestId('today-card').find((c) => c.dataset.merged === '1')!
    const reason = within(merged).getByTestId('card-reason')
    expect(reason.textContent).toContain('买 16、卖 14。')
    // 一句纯文字，里面没有再分样式的子元素
    expect(reason.children).toHaveLength(0)
  })

  it('10. 顶栏不为"示例"留位置：没有示例条和胶囊；示例模式的标识是代码旁的"示例"标签和页脚的"示例数据"（设计第二轮，规格 3.1、7.7）', () => {
    render(<App />)
    for (const id of ['fixture-bar', 'example-chip', 'fixture-text']) expect(screen.queryByTestId(id)).toBeNull()
    expect(screen.getByTestId('topbar').textContent).not.toContain('示例')
    expect(screen.getByTestId('page-foot').textContent).toContain('示例数据')
    const tags = screen.getAllByTestId('example-tag')
    expect(tags.length).toBeGreaterThan(1)
    // "示例"是灰描边标签，不是警告色
    for (const t of tags) {
      expect(t.getAttribute('data-tag')).toBe('outline')
      expect(t.className).not.toMatch(/warn/)
    }
  })
})

// ---------------------------------------------------------------------------- 设备脚本（G-1）
describe('C10.1 设备脚本跟上改版（Judge G-1）', () => {
  it('check_c5 不再找"‹ 返回"，比文字时去掉首尾空白；check_live 先点卡上的入口展开卡片', () => {
    const s = readFileSync(join(root, 'scripts', 'device', 'check_c5.mjs'), 'utf8')
    expect(s).not.toContain('‹ 返回')
    // 批次 3（D28、预登记 24.1）：顶栏返回按钮只有图标，从个股详情返回改用系统返回键
    expect(s).toContain("sh('input keyevent 4')")
    expect(s).toContain('n.text.trim() === text')
    // 第二轮起已过截止的卡入口写“补记”（原来是"记为 late ›"），check_live 点它展开
    const l = readFileSync(join(root, 'scripts', 'device', 'check_live.mjs'), 'utf8')
    expect(l.indexOf("await tap('补记', 'first')")).toBeGreaterThan(-1)
    expect(l.indexOf("await tap('补记', 'first')")).toBeLessThan(l.indexOf("await tap('照做', 'first')"))
    expect(l).not.toContain("tap('记为 late ›'")
    expect(l).not.toContain('仍要记为 late')
  })
})
