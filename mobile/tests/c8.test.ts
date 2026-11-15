import { describe, expect, it } from 'vitest'
import { parseHoldings } from '../src/data/holdings'
import { exampleHoldings } from '../src/fixtures/b5'
import { P } from './helpers'

// 客户端 C8：后端 B7 把持仓比例版的白名单升到 hr-2，多一个 rules（触发的规则编号，只有编号；预登记 W21、W22）。
// 客户端两种版本都认；hr-2 的 rules 照后端 ratio.RULE_RE 和 MAX_RULES 校验。页面仍只显示五列。

const sortKeys = (x: any): any =>
  Array.isArray(x) ? x.map(sortKeys) : x && typeof x === 'object' ? Object.fromEntries(Object.keys(x).sort().map((k) => [k, sortKeys(x[k])])) : x

function hr2(mut: (rows: any[], page: any) => void = () => undefined): string {
  const doc = JSON.parse(exampleHoldings(P, '2026-11-26T03:31:40+08:00'))
  doc.data.page.whitelist = 'hr-2'
  doc.source = '站长持仓的一次性任务（比例版，字段白名单 hr-2）'
  const rules = [['R1_atr_stop', 'R2_ma_break'], [], ['R3b_tp_ladder']]
  doc.data.page.holdings.forEach((r: any, i: number) => (r.rules = rules[i]))
  mut(doc.data.page.holdings, doc.data.page)
  doc.data.page_raw = JSON.stringify(sortKeys(doc.data.page))
  return JSON.stringify(doc)
}
const reason = (raw: string) => {
  const r = parseHoldings(raw)
  return r.ok ? '' : r.reason
}

describe('持仓比例版的白名单 hr-2（后端 B7）', () => {
  it('hr-2 的六个字段照收；hr-1 的五个字段也照收', () => {
    const r = parseHoldings(hr2())
    expect(r.ok).toBe(true)
    if (r.ok) expect(r.doc.data!.page.holdings[0].rules).toEqual(['R1_atr_stop', 'R2_ma_break'])
    expect(parseHoldings(exampleHoldings(P, '2026-11-26T03:31:40+08:00')).ok).toBe(true)
  })

  it('版本号和字段要对得上：hr-2 少了 rules、hr-1 多了 rules、别的版本号，都拒收', () => {
    expect(reason(hr2((rows) => delete rows[0].rules))).toContain('白名单')
    expect(reason(hr2((_r, page) => (page.whitelist = 'hr-1')))).toContain('白名单')
    expect(reason(hr2((_r, page) => (page.whitelist = 'hr-3')))).not.toBe('')
  })

  it('规则编号：R 后面只有一位数字（可再跟 b），后面只许小写字母和下划线；不超过 20 个；不重复', () => {
    for (const bad of ['R12_x', 'R1_atr2', 'R1_止损', 'R1_atr stop', 'r1_atr', 'R1_', 'R1-atr', 'R1_成本27.18元', 'R1c_x']) {
      expect([bad, reason(hr2((rows) => (rows[0].rules = [bad])))]).toEqual([bad, expect.stringContaining('规则编号')])
    }
    for (const ok of ['R1_atr_stop', 'R3b_tp_ladder', 'R9_x']) expect([ok, reason(hr2((rows) => (rows[0].rules = [ok])))]).toEqual([ok, ''])
    expect(reason(hr2((rows) => (rows[0].rules = Array.from({ length: 21 }, (_, i) => `R1_${'abcdefghijklmnopqrstu'[i]}`))))).toContain('超过 20 个')
    expect(reason(hr2((rows) => (rows[0].rules = ['R1_atr_stop', 'R1_atr_stop'])))).toContain('重复')
    expect(reason(hr2((rows) => (rows[0].rules = 'R1_atr_stop')))).toContain('不是列表')
  })
})

describe('持仓比例版外层的来源字段（Judge G-9）', () => {
  const withSource = (v: unknown, drop = false) => {
    const doc = JSON.parse(hr2())
    if (drop) delete doc.source
    else doc.source = v
    return JSON.stringify(doc)
  }
  it('只许字符串或 null（或者不给）；数字、布尔、列表、对象都整份拒收', () => {
    expect(parseHoldings(withSource('站长持仓的一次性任务')).ok).toBe(true)
    expect(parseHoldings(withSource(null)).ok).toBe(true)
    expect(parseHoldings(withSource(undefined, true)).ok).toBe(true)
    for (const v of [5, 0, true, false, ['站长持仓'], { name: '站长持仓' }, []]) expect(reason(withSource(v))).toContain('来源字段不对')
  })
})
