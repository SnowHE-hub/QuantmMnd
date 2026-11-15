import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'
import { amountHit, bigNumbers, findViolation, normalizeBase, normalizeForCheck } from '../src/contract/privacy'

// 客户端的金额检查和后端隐私闸（integration 3fce5a1）逐条一致。
// 样例和后端的判定在 tests/vectors/privacy_gate_3fce5a1.json，由 scripts/e2e/make_privacy_vector.py 用后端的 amount_hit、find_violation 生成：
// 对照表 docs/v2/privacy_gate.md 第 2 到 3.2 节的全部写法（主表每一行的例子和反例另有标签）、后端测试里全部的字符串列表、客户端补充的边界写法，
// 另有一组对象样例核对标识符按位置和形状豁免。

interface Case {
  text: string
  hit: boolean
  tag: string
}
const V = JSON.parse(readFileSync(join(__dirname, 'vectors', 'privacy_gate_3fce5a1.json'), 'utf8')) as { source: string; cases: Case[]; objects: { obj: unknown; violation: boolean }[] }

describe('隐私闸：客户端和后端逐条一致', () => {
  it('样例来自 integration 3fce5a1 的 amount_hit 和 find_violation', () => {
    expect(V.source).toContain('3fce5a1')
    expect(V.cases.length).toBeGreaterThan(700)
    expect(V.objects.length).toBeGreaterThan(30)
  })

  it('对象样例：find_violation 的判定逐个相同（标识符按位置和形状豁免）', () => {
    const diff = V.objects.filter((o) => (findViolation(o.obj) !== null) !== o.violation).map((o) => `${JSON.stringify(o.obj).slice(0, 80)} 后端 ${o.violation}`)
    expect(diff).toEqual([])
  })

  it('每一条的判定都和后端相同（拦的都拦，不拦的都不拦）', () => {
    const diff = V.cases.filter((c) => amountHit(c.text) !== c.hit).map((c) => `${c.tag}：${JSON.stringify(c.text)} 后端 ${c.hit}`)
    expect(diff).toEqual([])
  })

  it('对照表第 3 节的例子都拦、反例都不拦（文档写的和两边的判定一致）', () => {
    const table = V.cases.filter((c) => c.tag.startsWith('对照表第'))
    expect(table.length).toBeGreaterThan(50)
    for (const c of table) expect([c.tag, c.text, amountHit(c.text)]).toEqual([c.tag, c.text, c.tag.endsWith('例子')])
  })

  it('后端测试里的样例表都在（MUST_BLOCK、MUST_PASS 等）', () => {
    const tags = new Set(V.cases.map((c) => c.tag))
    for (const t of ['B7_MUST_BLOCK', 'B7_MUST_PASS', 'B8_MUST_BLOCK', 'B8_MUST_PASS', 'B9_UNIT_BLOCK', 'B9_UNIT_PASS', 'HF_CODES', 'JUDGE_B10_LONG'])
      expect([t, [...tags].some((x) => x === `后端测试·${t}`)]).toEqual([t, true])
  })
})

describe('归一化', () => {
  it('NFKC 之后去掉 Cf、Mn：不可见字符和组合记号去掉，中文和合成的 é 不变', () => {
    const c = (...x: number[]) => String.fromCharCode(...x)
    expect(normalizeBase(`8${c(0x301, 0xad, 0x2062, 0x180e)}5万`)).toBe('85万')
    expect(normalizeBase(`Cafe${c(0x301)}`)).toBe('Café')
    expect(normalizeBase('ＡＢＣ１２３')).toBe('ABC123')
    for (const n of ['中芯国际', '宁德时代', '浦发银行', '*ST 某某', '華潤', '長江電力']) expect(normalizeBase(n)).toBe(n.normalize('NFKC'))
    // 方向控制符、软连字符也去掉
    for (const x of [0x200e, 0x200f, 0x202a, 0x202e, 0x2066, 0x2069, 0xad]) expect(normalizeBase(`8${c(x)}5万`)).toBe('85万')
    expect(normalizeForCheck('٨٥٣')).toBe('853')
  })

  it('裸大数字的例外：代码、日期、时刻、以 0 开头、百分比、编号、小数部分', () => {
    const hit = (s: string) => bigNumbers(normalizeBase(s)).length > 0
    expect(hit('市值853492')).toBe(true)
    for (const s of ['600519', '688981', '430047', '00700', '20261106', '20261107043104', '12345 %', 'pillars-v4-12345', '0.12345', 'a:12345', '/12345/', 'x12345'])
      expect([s, hit(s)]).toEqual([s, false])
    // 不是 A 股号段的 6 位数、不合法的日期、中文后面的连字符：照算
    for (const s of ['850000', '20261332', '中-12345', '12345.67']) expect([s, hit(s)]).toEqual([s, true])
  })

  it('总检查用的就是 amountHit：键名、文字都按它判', () => {
    expect(findViolation({ x: 'EUR 5000' })).toBe('$.x（金额样式）')
    expect(findViolation({ x: 'USD 计价' })).toBeNull()
    expect(findViolation({ ['市值853492']: 1 })).toContain('键名')
    expect(findViolation({ x: ['ok', '600000.SH 浦发银行', '20261106'] })).toBeNull()
  })
})
