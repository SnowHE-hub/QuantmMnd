import { existsSync, readFileSync, readdirSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'
import { exCode } from '../src/fixtures/codes'

// S12（D20；批次 3 预登记第 5 节、第 22 节、第 25 节）：
//   联网包（dist/）里搜不到任何示例内容，也没有装机验证页；
//   示例包（dist-example/）里每一类都搜得到（证明扫描有效）；
//   验证包（dist-probe/）里有验证页，没有任何示例内容。
// 扫描依赖构建产物：只由 `npm run check:s12` 带 QM_S12=1 调起（它先构建三个包）。全量 vitest 里只跑“名单本身”那一组。

const root = join(__dirname, '..')
const LIVE = join(root, 'dist')
const EXAMPLE = join(root, 'dist-example')
const PROBE = join(root, 'dist-probe')

/** 包里所有会被加载的文本：assets 下的 js、css，加 index.html */
function bundleText(dir: string): string {
  const assets = join(dir, 'assets')
  const files = readdirSync(assets)
    .filter((f) => f.endsWith('.js') || f.endsWith('.css'))
    .map((f) => join(assets, f))
  return [join(dir, 'index.html'), ...files].map((f) => readFileSync(f, 'utf8')).join('\n')
}

const fixture = (file: string) => readFileSync(join(root, 'src', 'fixtures', file), 'utf8')

/** 样例块里小数点后 10 位以上的数字：取小数点后的数字串（压缩时前面的 0 可能被省掉，小数部分不变） */
function longDecimals(file: string): string[] {
  const out = new Set<string>()
  for (const m of fixture(file).matchAll(/-?\d+\.(\d{10,})/g)) out.add(m[1])
  return [...out]
}

/** P2-10：full_index_name 在示例纸面文件的 series 里（不在最外层） */
function fullIndexName(): string {
  const doc = JSON.parse(fixture('paper_s1.json')) as { series?: { full_index_name?: unknown } }
  const name = doc.series?.full_index_name
  if (typeof name !== 'string' || name.length === 0) throw new Error('paper_s1.json 里找不到 series.full_index_name')
  return name
}

const EXAMPLE_KINDS = ['“示例”两个字', '合成代码', '示例金额', '调试区和示例场景', '样例块特征串'] as const
const PROBE_KIND = '装机验证页'

const CATEGORIES: Record<string, { strings: string[]; patterns?: RegExp[] }> = {
  '“示例”两个字': { strings: ['示例'] },
  合成代码: {
    strings: [
      ...Array.from({ length: 300 }, (_, i) => exCode(i)),
      '688000.SH',
      '300000.SZ',
      '000000.SZ',
      '605168.SH',
      '301297.SZ',
      '688593.SH',
    ],
    // exCode 在包里是模板：6058${…}.SH 这类片段
    patterns: [/(6058|0019|3018)\$\{/],
  },
  示例金额: { strings: ['55555.55', '66666.66', '11111.11', '33333.33', '22222.22', '9999.99', '88888.88'] },
  调试区和示例场景: {
    strings: [
      '示例场景',
      '示例：断开联网',
      '示例：吊销这台设备',
      'toggle-online',
      'simulate-revoke',
      '含个人持仓卡',
      '含持仓金额',
      '产物晚到',
      '已过结果可见',
      '收盘后数据未到',
      '陈旧（电脑标的）',
      '陈旧（电脑关机）',
      '从未同步',
      '内层缺字段',
      '用户树缺字段',
      '坏响应',
    ],
  },
  样例块特征串: {
    strings: [fullIndexName(), ...longDecimals('paper_s1.json'), ...longDecimals('stock_s1.json'), ...longDecimals('progress_s1.json')],
  },
  // P3-56：装机验证页（pages/Probe.tsx）的特征串
  [PROBE_KIND]: { strings: ['装机验证', 'QmProbe', '运行三项验证', '第四项：后台任务能否过夜', 'overnightStart', 'BIOMETRIC_STRONG'] },
}

function hits(text: string): Record<string, string[]> {
  const out: Record<string, string[]> = {}
  for (const [name, c] of Object.entries(CATEGORIES)) {
    out[name] = [...c.strings.filter((s) => text.includes(s)), ...(c.patterns ?? []).filter((p) => p.test(text)).map((p) => String(p))]
  }
  return out
}

// 名单本身（不依赖构建产物，全量里也跑）：P2-10 之前样例块那一类搜的是字符串 “undefined”，这类错要在这里抓住
describe('S12 扫描名单本身', () => {
  it('六类都在，每一类都不是空的', () => {
    expect(Object.keys(CATEGORIES)).toEqual([...EXAMPLE_KINDS, PROBE_KIND])
    for (const [name, c] of Object.entries(CATEGORIES)) expect([name, c.strings.length > 0]).toEqual([name, true])
  })

  it('每个串都不是空的、不是 undefined / null，长度在 2 到 200 之间', () => {
    const bad: string[] = []
    for (const [name, c] of Object.entries(CATEGORIES)) {
      for (const s of c.strings) {
        if (typeof s !== 'string' || s.length < 2 || s.length > 200 || s === 'undefined' || s === 'null' || s.includes('undefined')) bad.push(`${name}: ${String(s)}`)
      }
    }
    expect(bad).toEqual([])
  })

  it('样例块那一类：有 series.full_index_name 原文，至少 3 个长小数', () => {
    const s = CATEGORIES['样例块特征串'].strings
    expect(s[0]).toBe(fullIndexName())
    expect(s[0]).toContain('满仓')
    expect(s.slice(1).length).toBeGreaterThanOrEqual(3)
    for (const d of s.slice(1)) expect(d).toMatch(/^\d{10,}$/)
  })

  it('合成代码：300 个 exCode 加 6 个样例代码，写法都是 6 位数字加后缀', () => {
    const s = CATEGORIES['合成代码'].strings
    expect(s.length).toBe(306)
    for (const c of s) expect(c).toMatch(/^\d{6}\.(SH|SZ)$/)
  })
})

describe.skipIf(!process.env.QM_S12)('S12：正式构建不含示例数据（要先构建）', () => {
  it('三个包都在，联网包最新（check:s12 依次构建示例包、验证包、联网包）', () => {
    for (const d of [LIVE, EXAMPLE, PROBE]) expect([d, existsSync(join(d, 'index.html'))]).toEqual([d, true])
    const t = (d: string) => statSync(join(d, 'index.html')).mtimeMs
    expect(t(LIVE)).toBeGreaterThanOrEqual(t(PROBE))
    expect(t(PROBE)).toBeGreaterThanOrEqual(t(EXAMPLE))
    // 新构建：30 分钟以内
    expect(Date.now() - t(LIVE)).toBeLessThan(30 * 60 * 1000)
  })

  it('联网包（dist/）：六类都一处没有', () => {
    const h = hits(bundleText(LIVE))
    expect(h).toEqual(Object.fromEntries(Object.keys(CATEGORIES).map((k) => [k, []])))
  })

  it('示例包（dist-example/）：每一类至少找到一处（证明扫描抓得到）；场景名一个不缺', () => {
    const h = hits(bundleText(EXAMPLE))
    for (const [name, found] of Object.entries(h)) expect([name, found.length > 0]).toEqual([name, true])
    console.log(JSON.stringify(Object.fromEntries(Object.entries(h).map(([k, v]) => [k, v.length > 12 ? [...v.slice(0, 12), `……共 ${v.length} 个`] : v])), null, 1))
    const missing = CATEGORIES['调试区和示例场景'].strings.filter((s) => !h['调试区和示例场景'].includes(s))
    expect(missing).toEqual([])
  })

  it('验证包（dist-probe/）：有验证页，五类示例内容一处都没有', () => {
    const h = hits(bundleText(PROBE))
    expect(h[PROBE_KIND].length).toBeGreaterThan(0)
    expect(Object.fromEntries(EXAMPLE_KINDS.map((k) => [k, h[k]]))).toEqual(Object.fromEntries(EXAMPLE_KINDS.map((k) => [k, []])))
  })
})
