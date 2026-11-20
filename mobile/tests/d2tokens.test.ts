import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'

// 设计第二轮 · 批次 1 · 令牌和颜色（规格 8.1 的 T1–T8、8.2 的 C1–C12）。
// 这里的数是规格 2.1–2.7 的表，逐值抄下来的；令牌文件改了而规格没改，这里就会红。

const root = join(__dirname, '..')
const css = readFileSync(join(root, 'src', 'styles', 'index.css'), 'utf8')
const cfg = readFileSync(join(root, 'tailwind.config.js'), 'utf8')
function tokens(block: string): Record<string, string> {
  return Object.fromEntries([...block.matchAll(/--([a-z0-9-]+):\s*(#[0-9a-f]{6})\b/gi)].map((m) => [m[1], m[2].toLowerCase()]))
}
const LIGHT_CSS = css.slice(css.indexOf(':root {'), css.indexOf('DARK-BEGIN'))
const DARK_CSS = css.slice(css.indexOf('DARK-BEGIN'), css.indexOf('DARK-END'))
const LIGHT = tokens(LIGHT_CSS)
const DARK = tokens(DARK_CSS)
const THEMES = [
  ['浅色', LIGHT],
  ['深色', DARK],
] as const

/** 规格 2.5 的表：令牌 → [浅色, 深色] */
const SPEC: Record<string, [string, string]> = {
  bg: ['#f2f3f7', '#0d0f13'],
  surface: ['#ffffff', '#171a20'],
  muted: ['#f3f4f7', '#20242c'],
  seg: ['#ffffff', '#2c313b'],
  ink: ['#12151b', '#eceef2'],
  sub: ['#555c6a', '#b4bac4'],
  faint: ['#606672', '#959ca8'],
  line: ['#e4e7ed', '#2a2f38'],
  axis: ['#c5cad3', '#3d4450'],
  accent: ['#2f5bd3', '#85a7ff'],
  'accent-press': ['#1f46b3', '#a9c1ff'],
  'accent-soft': ['#e6edfc', '#1d2945'],
  'on-accent': ['#ffffff', '#0d0f13'],
  warn: ['#8a5600', '#f0bb5c'],
  'warn-mark': ['#a9740f', '#e3ab45'],
  'warn-soft': ['#fcf1da', '#352a14'],
  err: ['#1d2128', '#eceef2'],
  'err-soft': ['#eceef3', '#252a33'],
  'pnl-up': ['#d41101', '#fc4734'],
  'pnl-down': ['#0b7643', '#3cda52'],
  s1: ['#2f5bd3', '#2661d6'],
  s2: ['#109da9', '#25a6b3'],
  s3: ['#a50092', '#964f75'],
  s4: ['#a179fd', '#9e75fa'],
  's-neutral': ['#43484e', '#ccd1d9'],
  // 条内文字色
  'on-s1': ['#ffffff', '#ffffff'],
  'on-s2': ['#12151b', '#12151b'],
  'on-s3': ['#ffffff', '#ffffff'],
  'on-s4': ['#12151b', '#12151b'],
  'on-s-neutral': ['#ffffff', '#12151b'],
}

// ---- 颜色的算法：WCAG 对比度；OKLab（Björn Ottosson）；色盲模拟（Machado 2009，严重度 1.0），都在线性 sRGB 上算
const lin = (c: number) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4)
const rgb = (h: string) => [1, 3, 5].map((i) => lin(parseInt(h.slice(i, i + 2), 16) / 255))
const Y = (h: string) => {
  const [r, g, b] = rgb(h)
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}
const contrast = (a: string, b: string) => (Math.max(Y(a), Y(b)) + 0.05) / (Math.min(Y(a), Y(b)) + 0.05)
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
const pairsOf = (keys: string[]) => keys.flatMap((a, i) => keys.slice(i + 1).map((b) => [a, b] as const))

function walk(dir: string, out: string[] = []): string[] {
  for (const n of readdirSync(dir)) {
    const p = join(dir, n)
    if (statSync(p).isDirectory()) walk(p, out)
    else if (/\.tsx$/.test(n)) out.push(p)
  }
  return out
}
const TSX = walk(join(root, 'src')).map((f) => ({ rel: f.replace(/\\/g, '/').split('/src/')[1], text: readFileSync(f, 'utf8') }))
/** 去掉注释之后的源码 */
const code = (t: string) => t.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|\s)\/\/.*$/gm, '')

describe('规格 8.1 令牌', () => {
  it('T1：深浅两套 CSS 变量的值与规格 2.5 的表逐值相同', () => {
    expect(TSX.length).toBeGreaterThan(20)
    for (const [k, [l, d]] of Object.entries(SPEC)) {
      expect([k, LIGHT[k], DARK[k]]).toEqual([k, l, d])
    }
    // 表以外没有多出来的颜色令牌
    expect(Object.keys(LIGHT).sort()).toEqual(Object.keys(SPEC).sort())
    expect(Object.keys(DARK).sort()).toEqual(Object.keys(SPEC).sort())
    // 遮罩和两层阴影（规格 2.4、2.5）
    expect(LIGHT_CSS).toContain('--scrim: rgba(12, 15, 20, 0.36)')
    expect(DARK_CSS).toContain('--scrim: rgba(0, 0, 0, 0.55)')
    expect(LIGHT_CSS).toContain('--e1: 0 1px 2px rgba(16, 24, 40, 0.04), 0 4px 14px rgba(16, 24, 40, 0.05)')
    expect(LIGHT_CSS).toContain('--e2: 0 -1px 0 rgba(16, 24, 40, 0.04), 0 -8px 24px rgba(16, 24, 40, 0.10)')
    expect(DARK_CSS).toContain('--e1: 0 0 0 1px rgba(255, 255, 255, 0.05)')
    expect(DARK_CSS).toContain('--e2: 0 -1px 0 rgba(255, 255, 255, 0.06), 0 -8px 24px rgba(0, 0, 0, 0.45)')
  })

  it('T2：已删除的令牌不在两份文件里', () => {
    for (const src of [css, cfg]) {
      // 注释里可以提到旧名字（迁移说明），只查定义和引用
      const body = src.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '')
      for (const name of ['raised', 'strong', 'on-strong', 'grey-soft', 'c1', 'c2', 'c3', 'c4', 'c5', 'bar-neutral', 'amber', 'amber-mark', 'amber-soft', 'accent-strong', 'shadow-card', 'shadow-float']) {
        expect([name, new RegExp(`--${name}\\b|v\\('${name}'\\)`).test(body)]).toEqual([name, false])
      }
      expect(body).not.toMatch(/\b(amber|grey|raised|strong)\s*:/)
    }
  })

  it('T3：字号恰好六项，值同规格 2.1；fontSize 是整个换掉（不在 extend 里）', () => {
    const block = cfg.slice(cfg.indexOf('fontSize: {'), cfg.indexOf('extend: {'))
    expect(cfg.indexOf('fontSize: {')).toBeLessThan(cfg.indexOf('extend: {'))
    const items = [...block.matchAll(/^\s*([a-z0-9]+): \['(\d+)px', \{ lineHeight: '(\d+)px'(.*)\}\],$/gm)].map((m) => [m[1], m[2], m[3], m[4].trim()])
    expect(items).toEqual([
      ['t1', '28', '34', ", letterSpacing: '-0.01em', fontWeight: '600'"],
      ['t2', '20', '28', ", fontWeight: '600'"],
      ['t3', '17', '24', ''],
      ['t4', '15', '22', ''],
      ['t5', '13', '18', ''],
      ['micro', '11', '14', ''],
    ])
  })

  it('T4：组件源码里没有写死的字号、十六进制颜色、rgb()', () => {
    for (const f of TSX) {
      const hit = code(f.text).match(/text-\[\d+(\.\d+)?px\]|#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(/)
      expect([f.rel, hit ? hit[0] : null]).toEqual([f.rel, null])
    }
  })

  it('T5：不再有 700 字重；600 只来自 t1、t2 自带，类名一概不写', () => {
    for (const f of TSX) {
      const hit = code(f.text).match(/\bfont-(bold|extrabold|black|semibold)\b|<b[\s>]|<strong[\s>]/)
      expect([f.rel, hit ? hit[0] : null]).toEqual([f.rel, null])
    }
    expect(css).not.toMatch(/font-weight:\s*(700|800|900|bold)/)
  })

  it('T7：圆角和阴影', () => {
    for (const s of ["sheet: '20px'", "card: '16px'", "btn: '12px'", "inner: '8px'", "tag: '6px'"]) expect(cfg).toContain(s)
    const shadow = cfg.slice(cfg.indexOf('boxShadow: {'), cfg.indexOf('}', cfg.indexOf('boxShadow: {')))
    expect([...shadow.matchAll(/^\s*([a-z0-9]+):/gm)].map((m) => m[1])).toEqual(['e1', 'e2'])
    for (const f of TSX) {
      // 只用 e1、e2 两层，不叠加别的阴影类
      const hit = code(f.text).match(/\bshadow-(?!e1\b|e2\b)[a-z0-9[]+/)
      expect([f.rel, hit ? hit[0] : null]).toEqual([f.rel, null])
    }
  })

  it('T8：不用透明度把卡片或文字调淡（白名单：批次 2.2 起只有纸面净值卡同步时的 0.5）', () => {
    // 遮罩用 scrim 令牌（自带透明度），不靠 opacity 类。规格 8.1 的 T8 列了三处例外：
    //   图表的填充不透明度：回撤窄带用 svg 的 fillOpacity 属性（components/drawdown.tsx 的 BAND_FILL_OPACITY），不是 opacity 类，这里本来就抓不到；
    //   加载时的 0.5：纸面净值卡在手机同步时整体 opacity-50（预登记 12.1），只许这一处；
    //   遮罩：用 scrim 令牌。
    const ALLOWED: Record<string, string[]> = { 'components/paperchart.tsx': ['opacity-50'] }
    for (const f of TSX) {
      const hits = Array.from(code(f.text).matchAll(/\b(disabled:|active:|group-open:)?opacity-\d+\b|opacity:\s*0?\.\d/g)).map((m) => m[0])
      expect([f.rel, hits]).toEqual([f.rel, ALLOWED[f.rel] ?? []])
    }
    expect(TSX.some((f) => f.rel === 'components/paperchart.tsx')).toBe(true)
  })
})

describe('规格 8.2 颜色和对比度', () => {
  it('C1：文字色对各种底不小于 4.5:1（规格 2.6 的表里有数的每一格）', () => {
    for (const [name, t] of THEMES) {
      for (const fg of ['ink', 'sub', 'faint', 'warn']) {
        for (const bg of ['surface', 'bg', 'muted', 'warn-soft']) expect([name, fg, bg, contrast(t[fg], t[bg]) >= 4.5]).toEqual([name, fg, bg, true])
      }
      // accent 不放在警告底上（表里是"—"）
      for (const bg of ['surface', 'bg', 'muted']) expect([name, 'accent', bg, contrast(t.accent, t[bg]) >= 4.5]).toEqual([name, 'accent', bg, true])
    }
  })

  it('C1：实测值与规格 2.6 的表相差不到 0.01（抽查四格）', () => {
    const near = (x: number, y: number) => Math.abs(x - y) < 0.011
    expect(near(contrast(LIGHT.ink, LIGHT.surface), 18.28)).toBe(true)
    expect(near(contrast(LIGHT.faint, LIGHT['warn-soft']), 5.15)).toBe(true)
    expect(near(contrast(DARK.sub, DARK.surface), 8.93)).toBe(true)
    expect(near(contrast(DARK['pnl-up'], DARK.muted), 4.51)).toBe(true)
  })

  it('C2：盈亏红绿对三种底不小于 4.5:1', () => {
    for (const [name, t] of THEMES) for (const fg of ['pnl-up', 'pnl-down']) for (const bg of ['surface', 'bg', 'muted']) expect([name, fg, bg, contrast(t[fg], t[bg]) >= 4.5]).toEqual([name, fg, bg, true])
  })

  it('C3：实心按钮上的字、条内文字对各自的填充色不小于 4.5:1', () => {
    for (const [name, t] of THEMES) {
      expect([name, contrast(t['on-accent'], t.accent) >= 4.5]).toEqual([name, true])
      for (const s of ['s1', 's2', 's3', 's4', 's-neutral']) expect([name, s, contrast(t[`on-${s}`], t[s]) >= 4.5]).toEqual([name, s, true])
    }
  })

  it('C4：图形色对卡片底不小于 3:1', () => {
    for (const [name, t] of THEMES) for (const fg of ['s1', 's2', 's3', 's4', 's-neutral', 'warn-mark', 'accent', 'err', 'faint']) expect([name, fg, contrast(t[fg], t.surface) >= 3]).toEqual([name, fg, true])
  })

  it('C5、C6：分类色板任意两色（含中性灰）在三种色盲模拟下的距离不小于 8', () => {
    for (const [name, t] of THEMES) {
      for (const k of ['protan', 'deutan', 'tritan']) {
        for (const [a, b] of pairsOf(['s1', 's2', 's3', 's4', 's-neutral'])) expect([name, k, a, b, dE(t[a], t[b], k) >= 8]).toEqual([name, k, a, b, true])
      }
    }
    // 实测的最差值与规格 2.7 相符：四色，红绿色盲下 11.7（浅）/ 10.1（深）
    const worst = (t: Record<string, string>) => Math.min(...['protan', 'deutan'].flatMap((k) => pairsOf(['s1', 's2', 's3', 's4']).map(([a, b]) => dE(t[a], t[b], k))))
    expect(Math.abs(worst(LIGHT) - 11.7)).toBeLessThan(0.1)
    expect(Math.abs(worst(DARK) - 10.1)).toBeLessThan(0.1)
  })

  it('C7：分类色板任意两色在正常视觉下的距离不小于 15', () => {
    for (const [name, t] of THEMES) for (const [a, b] of pairsOf(['s1', 's2', 's3', 's4'])) expect([name, a, b, dE(t[a], t[b], 'none') >= 15]).toEqual([name, a, b, true])
  })

  it('C8：盈亏红绿一对，在红、绿色盲模拟下的距离不小于 8', () => {
    for (const [name, t] of THEMES) for (const k of ['protan', 'deutan']) expect([name, k, dE(t['pnl-up'], t['pnl-down'], k) >= 8]).toEqual([name, k, true])
  })

  it('C9：品红不像红、青不像绿：s3 对 pnl-up、s2 对 pnl-down 的正常视觉距离不小于 15', () => {
    for (const [name, t] of THEMES) {
      expect([name, 's3', dE(t.s3, t['pnl-up'], 'none') >= 15]).toEqual([name, 's3', true])
      expect([name, 's2', dE(t.s2, t['pnl-down'], 'none') >= 15]).toEqual([name, 's2', true])
    }
  })

  it('C10：除盈亏色外，没有颜色落在红区（0°–60°、350° 以上）或绿区（110°–180°）', () => {
    for (const [name, t] of THEMES) {
      for (const [k, h] of Object.entries(t)) {
        if (k === 'pnl-up' || k === 'pnl-down') continue
        const [, a, b] = oklab(rgb(h))
        const hue = ((Math.atan2(b, a) * 180) / Math.PI + 360) % 360
        const c = Math.hypot(a, b)
        const bad = c > 0.05 && (hue < 60 || hue > 350 || (hue > 110 && hue < 180))
        expect([name, k, h, bad]).toEqual([name, k, h, false])
      }
    }
  })

  it('C11：盈亏色的类名只出现在 components/money.tsx', () => {
    const users = TSX.filter((f) => /\b(text|bg|border|fill|stroke)-pnl-/.test(f.text)).map((f) => f.rel)
    expect(users).toEqual(['components/money.tsx'])
  })

  it('tailwind 只把颜色接到 CSS 变量上；默认色板和默认字号都整个换掉', () => {
    const colors = cfg.slice(cfg.indexOf('colors: {'), cfg.indexOf('fontSize: {'))
    expect(colors).not.toMatch(/#[0-9a-f]{3,8}\b|rgba?\(|hsla?\(/i)
    for (const k of Object.keys(SPEC)) expect([k, colors.includes(`v('${k}')`)]).toEqual([k, true])
  })
})
