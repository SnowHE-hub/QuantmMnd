import { existsSync, readFileSync, readdirSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'
import { exCode } from '../src/fixtures/codes'

// S12（D20；批次 3 预登记第 5 节、第 22 节）：联网包（dist/）里搜不到任何示例内容；示例包（dist-example/）里每一类都搜得到。
// 依赖构建产物：只由 `npm run check:s12` 带 QM_S12=1 调起（它先构建两个包）。全量 vitest 里整个跳过。

const root = join(__dirname, '..')
const LIVE = join(root, 'dist')
const EXAMPLE = join(root, 'dist-example')

/** 包里所有会被加载的文本：assets 下的 js、css，加 index.html */
function bundleText(dir: string): string {
  const assets = join(dir, 'assets')
  const files = readdirSync(assets)
    .filter((f) => f.endsWith('.js') || f.endsWith('.css'))
    .map((f) => join(assets, f))
  return [join(dir, 'index.html'), ...files].map((f) => readFileSync(f, 'utf8')).join('\n')
}

/** 样例块里小数点后 10 位以上的数字：取小数点后的数字串（压缩时前面的 0 可能被省掉，小数部分不变） */
function longDecimals(file: string): string[] {
  const out = new Set<string>()
  const raw = readFileSync(join(root, 'src', 'fixtures', file), 'utf8')
  for (const m of raw.matchAll(/-?\d+\.(\d{10,})/g)) out.add(m[1])
  return [...out]
}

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
    strings: [
      (JSON.parse(readFileSync(join(root, 'src', 'fixtures', 'paper_s1.json'), 'utf8')) as { full_index_name: string }).full_index_name,
      ...longDecimals('paper_s1.json'),
      ...longDecimals('stock_s1.json'),
      ...longDecimals('progress_s1.json'),
    ],
  },
}

function hits(text: string): Record<string, string[]> {
  const out: Record<string, string[]> = {}
  for (const [name, c] of Object.entries(CATEGORIES)) {
    out[name] = [...c.strings.filter((s) => text.includes(s)), ...(c.patterns ?? []).filter((p) => p.test(text)).map((p) => String(p))]
  }
  return out
}

describe.skipIf(!process.env.QM_S12)('S12：正式构建不含示例数据', () => {
  it('两个包都在，联网包比示例包新（check:s12 先构建示例包、再构建联网包）', () => {
    expect(existsSync(join(LIVE, 'index.html'))).toBe(true)
    expect(existsSync(join(EXAMPLE, 'index.html'))).toBe(true)
    expect(statSync(join(LIVE, 'index.html')).mtimeMs).toBeGreaterThanOrEqual(statSync(join(EXAMPLE, 'index.html')).mtimeMs)
    // 新构建：30 分钟以内
    expect(Date.now() - statSync(join(LIVE, 'index.html')).mtimeMs).toBeLessThan(30 * 60 * 1000)
    // 名单本身不是空的
    for (const [name, c] of Object.entries(CATEGORIES)) expect([name, c.strings.length > 0]).toEqual([name, true])
  })

  it('联网包（dist/）：每一类都一处没有', () => {
    const h = hits(bundleText(LIVE))
    expect(h).toEqual(Object.fromEntries(Object.keys(CATEGORIES).map((k) => [k, []])))
  })

  it('示例包（dist-example/）：每一类至少找到一处（证明扫描抓得到）', () => {
    const h = hits(bundleText(EXAMPLE))
    for (const [name, found] of Object.entries(h)) expect([name, found.length > 0]).toEqual([name, true])
    // 给实施补记用：示例包里实际搜到了哪些（场景名里搜不到的要从名单拿掉并写明）
    console.log(JSON.stringify(Object.fromEntries(Object.entries(h).map(([k, v]) => [k, v.length > 12 ? [...v.slice(0, 12), `……共 ${v.length} 个`] : v])), null, 1))
    const missing = CATEGORIES['调试区和示例场景'].strings.filter((s) => !h['调试区和示例场景'].includes(s))
    expect(missing).toEqual([])
  })
})
