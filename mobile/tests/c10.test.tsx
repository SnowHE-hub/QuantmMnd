import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join } from 'node:path'
import type { ReactElement } from 'react'
import { beforeEach, describe, expect, it } from 'vitest'
import App from '../src/App'
import { barPct, stackParts } from '../src/components/charts'
import { amountHit } from '../src/contract/privacy'
import type { PaperSummary, StockDoc, UsersDecisions } from '../src/contract/types'
import { holdingsView, parseHoldings } from '../src/data/holdings'
import type { Bundle } from '../src/data/snapshot'
import { EXAMPLE } from '../src/fixtures'
import { exampleHoldings } from '../src/fixtures/b5'
import { patchFile } from '../src/fixtures/build'
import { exCode } from '../src/fixtures/codes'
import { Candidates } from '../src/pages/Candidates'
import { Decisions } from '../src/pages/Decisions'
import { Holdings } from '../src/pages/Holdings'
import { Paper, pct } from '../src/pages/Paper'
import { segLabel, segWidths, SEG_PAD } from '../src/components/charts'
import { StockDetail } from '../src/pages/StockDetail'
import { NOW_OK, ONLINE, P, ZONE, clockOf, modelOf, phoneAt } from './helpers'

// C10：整体视觉改版。只改呈现层；这里守住改版带进来的几条规矩：
//   一、颜色：令牌里没有红、绿；分类色板在色盲模拟下相邻可分；组件里不写死颜色；深浅两套分开设计。
//   二、图形和数字一致：条形的长度、读屏标签、"查看数字"表、旁边写的数，来自同一个值。
//   三、股票一律"名称 + 带交易所后缀的代码"，名称在前。
//   四、底部导航五项各有图标，选中态明显；今日概览卡的数字和下面的卡片对得上。

const root = join(__dirname, '..')
const props = (b: Bundle, now = NOW_OK) => ({ bundle: b, clock: clockOf(b, now), sync: ONLINE, localZone: ZONE })
const data = <T,>(b: Bundle, tree: string, name: string) => (JSON.parse(b.files[`${P}/${tree}/${name}`]) as { data: T }).data
/**
 * 批次 2.2 起示例的纸面文件换成合成导出（src/fixtures/paper_s1.json），三档的“账户减对照”都是负数。
 * 这里要查正负两种写法，由合成样例改出一个正数：三档的账户减对照改成 +0.0012（只在这条测试里）
 */
const SIGNED = patchFile(EXAMPLE.OK, `${P}/judge/paper_summary.json`, (d) => {
  ;(d.data as { tiers: Record<string, Record<string, unknown>> }).tiers.paper_c.account_minus_control = 0.0012
})
// 图形是内联 SVG：长度是 rect 的 width（百分比），位置是 x
const widthOf = (el: Element) => parseFloat(el.getAttribute('width') ?? 'NaN')
const near = (a: number, b: number) => Math.abs(a - b) < 1e-6
// 设计第二轮：分数条（ScoreBar）和构成条（SegBar）是 span/div，长度写在 style 上
const styleW = (el: Element) => parseFloat((el as HTMLElement).style.width)

beforeEach(() => cleanup())

// ============================================================================ 一、颜色
// OKLab（Björn Ottosson）和色盲模拟矩阵（Machado 2009，严重度 1.0），在线性 sRGB 上算
const lin = (c: number) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4)
const rgb = (h: string) => [1, 3, 5].map((i) => lin(parseInt(h.slice(i, i + 2), 16) / 255))
function oklab([r, g, b]: number[]): number[] {
  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b)
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b)
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b)
  return [0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s, 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s, 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s]
}
const CVD: Record<string, number[][]> = {
  protan: [[0.152286, 1.052583, -0.204868], [0.114503, 0.786281, 0.099216], [-0.003882, -0.048116, 1.051998]],
  deutan: [[0.367322, 0.860646, -0.227968], [0.280085, 0.672501, 0.047413], [-0.01182, 0.04294, 0.968881]],
  tritan: [[1.255528, -0.076749, -0.178779], [-0.078411, 0.930809, 0.147602], [0.004733, 0.691367, 0.3039]],
}
const sim = (c: number[], k: string) => (k === 'none' ? c : CVD[k].map((row) => Math.min(1, Math.max(0, row[0] * c[0] + row[1] * c[1] + row[2] * c[2]))))
const dE = (a: string, b: string, k: string) => Math.hypot(...oklab(sim(rgb(a), k)).map((x, i) => x - oklab(sim(rgb(b), k))[i])) * 100
function hueChroma(h: string): [number, number] {
  const [, a, b] = oklab(rgb(h))
  return [((Math.atan2(b, a) * 180) / Math.PI + 360) % 360, Math.hypot(a, b)]
}

const css = readFileSync(join(root, 'src', 'styles', 'index.css'), 'utf8')
function tokens(block: string): Record<string, string> {
  return Object.fromEntries([...block.matchAll(/--([a-z0-9-]+):\s*(#[0-9a-f]{6})\b/gi)].map((m) => [m[1], m[2].toLowerCase()]))
}
const LIGHT = tokens(css.slice(css.indexOf(':root {'), css.indexOf('DARK-BEGIN')))
const DARK = tokens(css.slice(css.indexOf('DARK-BEGIN'), css.indexOf('DARK-END')))

describe('C10 颜色令牌', () => {
  it('深浅两套都定义了同一组令牌，并且是分开设计的（不是同一套，也不是简单反色）', () => {
    expect(Object.keys(LIGHT).length).toBeGreaterThan(20)
    expect(Object.keys(DARK).sort()).toEqual(Object.keys(LIGHT).sort())
    const inv = (h: string) => '#' + [1, 3, 5].map((i) => (255 - parseInt(h.slice(i, i + 2), 16)).toString(16).padStart(2, '0')).join('')
    let same = 0
    let inverted = 0
    for (const k of Object.keys(LIGHT)) {
      // 设计第二轮（规格 2.5）：条内文字色 on-s1…on-s4 两套主题规定同值（白或深），不算“同一套”
      if (/^on-s[1-4]$/.test(k)) continue
      if (LIGHT[k] === DARK[k]) same += 1
      if (inv(LIGHT[k]) === DARK[k]) inverted += 1
    }
    expect([same, inverted]).toEqual([0, 0])
    // 三层背景：页面底色、卡片、卡片里的浅底，各不相同（设计第二轮删掉了蓝底强调块 raised）
    for (const t of [LIGHT, DARK]) expect(new Set([t.bg, t.surface, t.muted]).size).toBe(3)
  })

  it('不用红绿：深浅两套的每个颜色，OKLab 色相都不在红区或绿区（有彩度时）', () => {
    for (const [name, t] of [['浅色', LIGHT], ['深色', DARK]] as const) {
      for (const [k, h] of Object.entries(t)) {
        // C12（裁决补充 D3'）：浮动盈亏照 A 股习惯红涨绿跌，是唯一的例外；只许 money.tsx 用，并且带 +/− 号（tests/c12.test.tsx）
        if (k === 'pnl-up' || k === 'pnl-down') continue
        const [hue, c] = hueChroma(h)
        // 设计第二轮（规格 2.8）：红区改成 0° 到 60° 和 350° 以上（分类色板的品红 s3 在 335°/348°，不算红）；绿区不变
        const red = c > 0.05 && (hue < 60 || hue > 350)
        const green = c > 0.05 && hue > 110 && hue < 180
        expect([name, k, h, red, green]).toEqual([name, k, h, false, false])
      }
    }
  })

  it('分类色板：深浅两套各 5 色，任意两色（不只相邻）在正常和三种色盲模拟下 OKLab 距离（乘 100）都不小于 8', () => {
    for (const [name, t] of [['浅色', LIGHT], ['深色', DARK]] as const) {
      const keys = ['s1', 's2', 's3', 's4', 's-neutral']
      expect(keys.every((k) => Boolean(t[k]))).toBe(true)
      expect(t.s5).toBeUndefined()
      for (const k of ['none', 'protan', 'deutan', 'tritan']) {
        for (let i = 0; i < keys.length; i++) {
          for (let j = i + 1; j < keys.length; j++) {
            const d = dE(t[keys[i]], t[keys[j]], k)
            expect([name, k, `${keys[i]}-${keys[j]}`, d >= 8]).toEqual([name, k, `${keys[i]}-${keys[j]}`, true])
          }
        }
      }
    }
  })

  it('tailwind 的颜色只引用 CSS 变量，默认色板整个换掉', () => {
    const cfg = readFileSync(join(root, 'tailwind.config.js'), 'utf8')
    const colors = cfg.slice(cfg.indexOf('colors: {'), cfg.indexOf('extend: {'))
    expect(colors).not.toMatch(/#[0-9a-f]{3,8}\b|rgba?\(|hsla?\(/i)
    expect(colors).toContain("bg: v('bg')")
    // 默认色板没有 extend 进来：colors 写在 theme 下，不在 extend 里
    expect(cfg.indexOf('colors: {')).toBeLessThan(cfg.indexOf('extend: {'))
  })

  it('组件里不写死颜色：没有十六进制、rgb()、默认色板的类名', () => {
    const walk = (dir: string, out: string[] = []): string[] => {
      for (const n of readdirSync(dir)) {
        const p = join(dir, n)
        if (statSync(p).isDirectory()) walk(p, out)
        else if (/\.tsx$/.test(n)) out.push(p)
      }
      return out
    }
    const bad = /#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(|\b(bg|text|border|fill|stroke|from|to|ring)-(white|black|gray|slate|zinc|neutral|stone|red|orange|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose|amber-\d)/
    const files = walk(join(root, 'src'))
    expect(files.length).toBeGreaterThan(20)
    for (const f of files) {
      const hit = readFileSync(f, 'utf8').match(bad)
      expect([f, hit ? hit[0] : null]).toEqual([f, null])
    }
  })
})

// ============================================================================ 二、图形和数字一致
describe('C10 图形和数字一致', () => {
  it('barPct：按 max 算百分比，夹在 0 到 100', () => {
    expect([barPct(25, 100), barPct(3, 4), barPct(150, 100), barPct(-5, 100), barPct(5, 0)]).toEqual([25, 75, 100, 0, 0])
  })

  it('纸面：三档合成一张对比表，六行每一格都等于文件里的数；全部同一字号、全部 ink 色，不用红绿、不用 ▲▼（设计第二轮，规格 4.4）', () => {
    const d = data<PaperSummary>(SIGNED, 'judge', 'paper_summary.json')
    render(<Paper {...props(SIGNED)} />)
    const names = Object.keys(d.tiers).sort()
    const table = screen.getByTestId('paper-table')
    const want: [string, (k: string) => string][] = [
      ['账户收益', (k) => pct(d.tiers[k].account_ret)],
      ['对照收益', (k) => pct(d.tiers[k].control_ret)],
      // 主控 D25：满仓沪深 300（示例文件带这个键）
      ['满仓沪深 300', (k) => pct(d.tiers[k].full_hs300_ret ?? null)],
      ['账户减对照', (k) => pct(d.tiers[k].account_minus_control)],
      ['账户最大回撤', (k) => pct(d.tiers[k].account_max_dd)],
      ['对照最大回撤', (k) => pct(d.tiers[k].control_max_dd)],
      ['平均仓位', (k) => (d.tiers[k].avg_exposure === null ? '—' : `${(d.tiers[k].avg_exposure! * 100).toFixed(0)}%`)],
    ]
    const rows = within(table).getAllByRole('row').slice(1)
    expect(rows).toHaveLength(want.length)
    rows.forEach((r, i) => {
      expect(r.getAttribute('data-row')).toBe(want[i][0])
      const cells = Array.from(r.querySelectorAll('td[data-tier]'))
      expect(cells.map((c) => c.getAttribute('data-tier'))).toEqual(names)
      expect(cells.map((c) => c.textContent)).toEqual(names.map((k) => want[i][1](k)))
    })
    // 账户减对照这一行的数就是原来条形画的那个值，有正有负，正负看符号
    const vals = names.map((k) => d.tiers[k].account_minus_control as number)
    expect([vals.some((v) => v > 0), vals.some((v) => v < 0)]).toEqual([true, true])
    for (const v of vals) expect(pct(v).startsWith(v > 0 ? '+' : '−')).toBe(true)
    const cells = Array.from(table.querySelectorAll('td[data-tier]'))
    expect(new Set(cells.map((c) => c.className)).size).toBe(1)
    expect(cells[0].className).toContain('text-ink')
    expect(table.className).toContain('text-t4')
    const html = screen.getByTestId('paper').outerHTML
    expect(html).not.toMatch(/[▲▼]|pnl-/)
  })

  it('个股详情：四维的分数条长度 = 分数 / 100；不给分的一维只画虚线轨道；查看数字表的分数相同', () => {
    const t = exCode(50)
    const file = `${P}/research/stock_${t.toLowerCase().replace('.', '_')}.json`
    const doc = (JSON.parse(EXAMPLE.OK.files[file]) as { data: StockDoc }).data
    render(<StockDetail {...props(EXAMPLE.OK)} ticker={t} onBack={() => undefined} />)
    const dims = Object.values(doc.pillars!.dims)
    const scored = dims.filter((x) => x.score !== null)
    const bars = screen.getAllByTestId('pillar-bar')
    expect(bars).toHaveLength(scored.length)
    for (const b of bars) {
      const v = Number(b.getAttribute('data-value'))
      expect(scored.map((x) => x.score)).toContain(v)
      expect(Number(b.getAttribute('data-max'))).toBe(100)
      expect(near(styleW(b.querySelector('[data-bar]')!), v)).toBe(true)
      expect(b.getAttribute('aria-label')).toContain(`${v.toFixed(1)} 分`)
      // 旁边写出来的数和条形是同一个值
      expect(b.parentElement!.lastElementChild!.textContent).toBe(v.toFixed(1))
    }
    expect(screen.getAllByTestId('pillar-bar-empty')).toHaveLength(dims.length - scored.length)
    const rows = within(screen.getByTestId('pillar-numbers')).getAllByRole('row').slice(1)
    expect(rows.map((r) => r.children[1].textContent)).toEqual(
      ['fundamental', 'price', 'flow', 'events'].filter((k) => k in doc.pillars!.dims).map((k) => (doc.pillars!.dims[k].score === null ? '不给分' : doc.pillars!.dims[k].score!.toFixed(1))),
    )
    // 子项贡献：整页同一把尺 = 所有维度里贡献绝对值的最大值；从零开始的单向条，长度 = 贡献 / 刻度
    const all = dims.flatMap((x) => x.drivers.map((y) => y.contribution))
    expect(all.every((v) => v >= 0)).toBe(true)
    const m = Math.max(...all.map(Math.abs))
    const ds = screen.getAllByTestId('driver-bar')
    expect(ds).toHaveLength(all.length)
    for (const x of ds) {
      const v = Number(x.getAttribute('data-value'))
      expect(Number(x.getAttribute('data-max'))).toBe(m)
      expect(near(styleW(x.querySelector('[data-bar]')!), (v / m) * 100)).toBe(true)
      expect(x.parentElement!.lastElementChild!.textContent).toBe(v.toFixed(1))
    }
  })

  it('我的持仓：构成条各段的值和宽度 = 占比，段间留缝，合计不到 100% 时右端留空；只画占比，没有金额', () => {
    const p = parseHoldings(exampleHoldings(P, NOW_OK))
    const doc = p.ok ? p.doc : null
    // 测试环境不做布局：注入条的宽度和量字宽的函数（每个字按 13px 算）
    const W = 300
    const measure = (t: string) => t.length * 13
    render(<Holdings secure="ok" doc={doc} view={holdingsView(doc, phoneAt(NOW_OK))} barWidth={W} measure={measure} />)
    const rows = doc!.data!.page.holdings.filter((r) => r.weight_pct !== null).sort((a, b) => (b.weight_pct as number) - (a.weight_pct as number))
    const sum = rows.reduce((a, r) => a + (r.weight_pct as number), 0)
    const bar = screen.getByTestId('holdings-stack')
    expect(bar.getAttribute('role')).toBe('img')
    // 段与段之间 2px 的缝
    expect(bar.className).toContain('gap-0.5')
    const segs = Array.from(bar.querySelectorAll('[data-seg]')) as HTMLElement[]
    expect(segs.map((s) => s.getAttribute('data-key'))).toEqual(rows.map((r) => r.ticker))
    const total = Math.max(100, sum)
    const widths = segWidths(rows.map((r) => r.weight_pct as number), total, W)
    segs.forEach((s, i) => {
      const v = rows[i].weight_pct as number
      expect(Number(s.getAttribute('data-value'))).toBe(v)
      // 宽度按占比分（flex-grow = 占比）；注入宽度后算出来的像素宽 = 可用宽度 × 占比 / 总数
      expect(Number(s.style.flexGrow)).toBe(v)
      expect(near(Number(s.getAttribute('data-width')), Math.round(widths[i] * 100) / 100)).toBe(true)
      expect(Math.abs(widths[i] / (W - 4) - v / total)).toBeLessThan(0.005)
      // 段内文字：先量再写，文字宽 + 16 不超过段宽；不裁切、不用省略号
      const want = segLabel(rows[i].name, `${v.toFixed(1)}%`, widths[i], measure)
      expect(s.textContent).toBe(want ?? '')
      if (want) expect(measure(want) + SEG_PAD).toBeLessThanOrEqual(widths[i])
      expect(s.className).not.toMatch(/truncate|text-ellipsis/)
    })
    // 示例里第一段放得下"名称 占比"，第二段只放得下名称
    expect(segs.map((s) => s.textContent)).toEqual(['示例甲 46.2%', '示例乙'])
    // 合计不到 100%：右端留空（muted 轨道），不拉伸
    const rest = bar.querySelector('[data-seg-rest]') as HTMLElement
    expect(near(Number(rest.getAttribute('data-value')), Math.round((100 - sum) * 10) / 10)).toBe(true)
    expect(rest.className).toContain('bg-muted')
    const label = bar.getAttribute('aria-label')!
    for (const r of rows) expect(label).toContain(`${r.name} ${(r.weight_pct as number).toFixed(1)}%`)
    expect(amountHit(screen.getByTestId('holdings').textContent!)).toBe(false)
    expect(amountHit(label)).toBe(false)
  })

  it('堆叠条超过四段：前四段各一色，其余并成一段（c5），值是合计', () => {
    const items = Array.from({ length: 8 }, (_, i) => ({ key: `k${i}`, label: `示例${i}`, value: 10 + i }))
    const parts = stackParts(items)
    expect(parts.map((p) => p.cls)).toEqual(['bg-s1', 'bg-s2', 'bg-s3', 'bg-s4', 'bg-s-neutral'])
    expect(parts.map((p) => p.fill)).toEqual(['fill-s1', 'fill-s2', 'fill-s3', 'fill-s4', 'fill-s-neutral'])
    expect(parts[4]).toMatchObject({ key: '__rest', label: '其余 4 只', value: 14 + 15 + 16 + 17 })
  })

  it('决策日志：每天的进度条 = 结果可见前已记 / 已记录，旁边写的分数相同', () => {
    const d = data<UsersDecisions>(EXAMPLE.OK, 'me', 'decisions.json')
    render(<Decisions {...props(EXAMPLE.OK)} secure="ok" records={{}} />)
    const days = screen.getAllByTestId('decision-day')
    expect(days).toHaveLength(d.days.length)
    days.forEach((el, i) => {
      const x = d.days[i]
      expect(within(el).getByTestId('day-progress-text').textContent).toBe(`${x.before_visible}/${x.recorded}`)
      if (x.recorded > 0) {
        const bar = within(el).getByTestId('day-progress')
        expect(bar.tagName.toLowerCase()).toBe('svg')
        expect([Number(bar.getAttribute('data-value')), Number(bar.getAttribute('data-max'))]).toEqual([x.before_visible, x.recorded])
        expect(near(widthOf(bar.querySelector('[data-bar]')!), (x.before_visible / x.recorded) * 100)).toBe(true)
        expect(bar.getAttribute('aria-label')).toBe(`结果可见前已记 ${x.before_visible}/${x.recorded}`)
      }
    })
  })

  it('每个图形都有读屏标签', () => {
    const p = parseHoldings(exampleHoldings(P, NOW_OK))
    const doc = p.ok ? p.doc : null
    const uis: [ReactElement, number][] = [
      [<StockDetail key="s" {...props(EXAMPLE.OK)} ticker={exCode(50)} onBack={() => undefined} />, 3],
      [<Holdings key="h" secure="ok" doc={doc} view={holdingsView(doc, phoneAt(NOW_OK))} />, 1],
      [<Candidates key="c" {...props(EXAMPLE.OK)} onOpen={() => undefined} />, 3],
    ]
    for (const [ui, min] of uis) {
      cleanup()
      render(ui)
      const imgs = screen.getAllByRole('img')
      expect(imgs.length).toBeGreaterThanOrEqual(min)
      for (const x of imgs) expect((x.getAttribute('aria-label') ?? '').length).toBeGreaterThan(2)
    }
    // 纸面页：批次 2.2 起有净值图和三条回撤窄带，每个都有读屏标签；对比表照旧，表头有档名
    cleanup()
    render(<Paper {...props(EXAMPLE.OK)} />)
    const imgs = screen.getAllByRole('img')
    expect(imgs).toHaveLength(4)
    for (const x of imgs) expect((x.getAttribute('aria-label') ?? '').length).toBeGreaterThan(2)
    expect(within(screen.getByTestId('paper-table')).getAllByRole('columnheader').length).toBe(4)
  })
})

// ============================================================================ 三、股票的写法
describe('C10 股票：名称 + 带交易所后缀的代码，名称在前', () => {
  const SHAPE = /\d{6}\.(SH|SZ|BJ)/
  it('候选：每只的名称在代码前面，代码带后缀', () => {
    render(<Candidates {...props(EXAMPLE.OK)} onOpen={() => undefined} />)
    for (const c of screen.getAllByTestId('candidate')) {
      const s = within(c).getByTestId('stock-name').textContent!
      const m = s.match(SHAPE)
      expect(m).not.toBeNull()
      expect(s.indexOf('示例')).toBeLessThan(s.indexOf(m![0]))
    }
  })

  it('今日卡片：单只票的标题和读屏句子都是名称在前', () => {
    render(<App />)
    const names = screen.getAllByTestId('stock-name')
    expect(names.length).toBeGreaterThan(0)
    // 示例模式下代码后面跟一枚"示例"标签（C10.1）
    for (const n of names) expect(n.textContent).toMatch(/^示例\S*（\d{6}\.(SH|SZ|BJ)）示例$/)
    for (const c of modelOf(EXAMPLE.OK, NOW_OK).cards.filter((x) => x.show.kind === 'stock')) expect(c.title).toMatch(/^示例\S*（\d{6}\.(SH|SZ|BJ)） · /)
  })

  it('个股详情的标题：固定顶栏里名称为主（第一行），带后缀的代码为辅（第二行）', () => {
    render(<StockDetail {...props(EXAMPLE.OK)} ticker={exCode(52)} onBack={() => undefined} />)
    const title = screen.getByTestId('topbar-title')
    const name = within(title).getByTestId('stock-title')
    const code = within(title).getByTestId('stock-code')
    expect(name.textContent).toBe('示例52')
    expect(code.textContent).toBe(exCode(52))
    expect(code.textContent).toMatch(SHAPE)
    // 名称在代码前面
    expect(name.compareDocumentPosition(code) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(name.parentElement!.className).toContain('text-t3')
    expect(code.className).toContain('text-t5')
    expect(screen.getAllByTestId('topbar')).toHaveLength(1)
  })

  it('我的持仓：每行名称在前（第一行），带后缀的代码在后（第二行）', () => {
    const p = parseHoldings(exampleHoldings(P, NOW_OK))
    const doc = p.ok ? p.doc : null
    render(<Holdings secure="ok" doc={doc} view={holdingsView(doc, phoneAt(NOW_OK))} />)
    const r = screen.getAllByTestId('holding-row')[0]
    const get = (id: string) => within(r).getByTestId(id)
    expect(['holding-name', 'holding-code', 'holding-weight', 'holding-days', 'holding-action'].map((id) => get(id).textContent)).toEqual(['示例甲', '605168.SH', '46.2%', '持有 31 天', '坚定持有'])
    expect(get('holding-code').textContent).toMatch(SHAPE)
    expect(get('holding-name').compareDocumentPosition(get('holding-code')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(Array.from(screen.getByTestId('holdings-head').children).map((x) => x.textContent)).toEqual(['名称', '占比'])
  })
})

// ============================================================================ 四、导航和今日概览
describe('C10 底部导航和今日概览卡', () => {
  it('底部导航五项，各有一个图标，选中的那一项有 aria-current 和强调色', () => {
    render(<App />)
    const tabs = Array.from(screen.getByRole('navigation').querySelectorAll('button'))
    // 设计第二轮（规格 4.0）：只改显示的名字，标签的内部编号不变
    expect(tabs.map((b) => b.textContent)).toEqual(['今日', '持仓', '记录', '记分', '我'])
    expect(tabs.map((b) => b.getAttribute('data-tab'))).toEqual(['today', 'ledger', 'decisions', 'judge', 'me'])
    for (const b of tabs) expect(b.querySelectorAll('svg')).toHaveLength(1)
    const on = () => tabs.filter((b) => b.getAttribute('aria-current') === 'page')
    expect(on().map((b) => b.textContent)).toEqual(['今日'])
    expect(on()[0].className).toContain('text-accent')
    fireEvent.click(tabs[2])
    expect(on().map((b) => b.textContent)).toEqual(['记录'])
    expect(tabs[0].className).not.toContain('text-accent')
  })

  it('概览卡：待决定的条数等于下面的卡片数，倒计时放大显示', () => {
    render(<App />)
    const n = screen.getAllByTestId('today-card').length
    expect(within(screen.getByTestId('today-pending')).getByText(String(n))).toBeTruthy()
    const cd = screen.getByTestId('today-countdown')
    expect(cd.textContent).toContain('后结果可见 · 北京 09:25')
    // 倒计时是这一页的关键数字（t1）
    expect(cd.querySelector('.text-t1')!.textContent).toBe('3 小时 12 分')
    expect(screen.getByTestId('today-pending-n').className).toContain('text-t1')
  })

  it('合并卡：标题写项数，买和卖写在同一句理由里，条数和文件里的一致', () => {
    render(<App />)
    const m = modelOf(EXAMPLE.OK, NOW_OK).cards.find((c) => c.merged)!
    expect(m.show).toMatchObject({ kind: 'merged', buy: 16, sell: 14 })
    const card = screen.getAllByTestId('today-card').find((c) => c.dataset.merged === '1')!
    expect(within(card).getByTestId('card-title').textContent).toBe('纸面调仓 · 30 项合并')
    expect(within(card).getByTestId('card-reason').textContent).toBe('买 16、卖 14。点一次，对这 30 项记同一个决定。')
  })
})
