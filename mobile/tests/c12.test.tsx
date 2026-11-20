import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { createHash } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { join, relative } from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

// 今日页的禁止截图钩子换成记录器：看今日页什么时候算个人内容（C12：显示着总市值时算）
const secure = vi.hoisted(() => ({ calls: [] as boolean[] }))
vi.mock('../src/native/privacyScreen', () => ({
  useSecureScreen: (sensitive: boolean) => {
    secure.calls.push(sensitive)
    return 'ok'
  },
}))

import App from '../src/App'
import { NO_AMOUNTS_NOTE, Session } from '../src/app/session'
import { HIDDEN, HIDE_KEY, Money, TODAY_SHOW_KEY } from '../src/components/money'
import { hasAmountsCapability, pairAmounts, paddingProblem, PAD_BASE, PAD_ROW, parseAmounts } from '../src/data/amounts'
import { DEADMAN_TEXT, NOTIFY_TITLE, REMINDER_TEXT } from '../src/copy/words'
import { holdingsView, parseHoldings } from '../src/data/holdings'
import { EXAMPLE } from '../src/fixtures'
import { exampleAmounts, exampleHoldings, padAmounts } from '../src/fixtures/b5'
import type { Transport } from '../src/net/client'
import { COST_BASIS_NOTES, Holdings, type AmountsView } from '../src/pages/Holdings'
import { memoryPlatform } from '../src/platform/memory'
import { display, fromCents, pctOf, signOf, subAmount, sumAmounts, toCents } from '../src/util/fixed'
import { sha256HexSync, sha256OfText } from '../src/util/sha256'
import { fakeGateway, type FakeGateway } from './fakeGateway'
import { NOW_OK, P, phoneAt, pickScenario } from './helpers'
import { APP_TIMEOUT } from './timeouts'

// C12：持仓金额显示（裁决补充 D3'；后端 mobile_gateway.md 6.5 节、10 节第 18b 条，mobile_holdings.md 第 9 节）。

const root = join(__dirname, '..')
const RATIO = exampleHoldings(P, NOW_OK)
const AMOUNTS = exampleAmounts(RATIO, NOW_OK)
const ratioDoc = () => {
  const p = parseHoldings(RATIO)
  if (!p.ok) throw new Error(p.reason)
  return p.doc
}
const amountsDoc = (raw = AMOUNTS) => {
  const p = parseAmounts(raw)
  if (!p.ok) throw new Error(p.reason)
  return p.doc
}
/** 改金额版原文里的 data（或整份），返回新的原文 */
const mut = (f: (x: Record<string, any>) => void, raw = AMOUNTS) => {
  const x = JSON.parse(raw)
  f(x)
  return padAmounts(JSON.stringify(x))
}
const reason = (raw: string) => {
  const r = parseAmounts(raw)
  return r.ok ? '' : r.reason
}
const AMOUNT_TEXTS = ['88,888.88', '66,666.66', '55,555.55', '22,222.22', '33,333.33', '11,111.11', '9,999.99', '88888.88', '66666.66', '55555.55']

beforeEach(() => {
  cleanup()
  secure.calls.length = 0
  try {
    window.localStorage.clear()
  } catch {
    // 没有 localStorage 的环境
  }
})
afterEach(() => vi.restoreAllMocks())

// ============================================================================ 6. 定点小数
describe('C12 金额的定点小数：全部在整数"分"上算，不经过浮点', () => {
  it('分和字符串互换；0 写 0.00，不写 -0.00；写法不对给 null', () => {
    expect(toCents('12345.67')).toBe(BigInt(1234567))
    expect(toCents('-0.50')).toBe(BigInt(-50))
    expect(fromCents(BigInt(-50))).toBe('-0.50')
    expect(fromCents(BigInt(0))).toBe('0.00')
    expect(fromCents(BigInt(5))).toBe('0.05')
    for (const bad of ['1,000.00', '1e3', '12.3', '12.345', '-0.00', '+1.00', '01.00', ' 1.00', '12345678901234.00']) expect([bad, toCents(bad)]).toEqual([bad, null])
  })

  it('浮点会出错的地方，这里不会：0.10 + 0.20 = 0.30；大数相加不丢分', () => {
    expect(sumAmounts(['0.10', '0.20'])).toBe('0.30')
    expect(sumAmounts(['9999999999999.99', '0.01'])).toBe('10000000000000.00')
    expect(subAmount('88888.88', '77777.77')).toBe('11111.11')
    expect(subAmount('12345.67', '23456.78')).toBe('-11111.11')
    expect(subAmount('1.00', '1.00')).toBe('0.00')
  })

  it('百分比在整数上算并四舍五入到两位：11111.11 / 77777.77 = 14.29%；负数对称', () => {
    expect(pctOf('11111.11', '77777.77')).toBe('14.29')
    expect(pctOf('-11111.11', '23456.78')).toBe('-47.37')
    expect(pctOf('1.00', '3.00')).toBe('33.33')
    expect(pctOf('2.00', '3.00')).toBe('66.67')
    expect(pctOf('1.00', '0.00')).toBeNull()
  })

  it('百分比恰好半数时进位（远离零），不到半数不进位；13 位的大数也不丢精度（Judge C12 的 P3-4，变异 A8）', () => {
    // 0.01 / 8.00 = 0.125%：恰好半数，进到 0.13；负数对称
    expect(pctOf('0.01', '8.00')).toBe('0.13')
    expect(pctOf('-0.01', '8.00')).toBe('-0.13')
    expect(pctOf('0.01', '-8.00')).toBe('-0.13')
    expect(pctOf('0.03', '8.00')).toBe('0.38')
    // 0.01 / 200.00 = 0.005%：进到 0.01；差一点不到半数的不进
    expect(pctOf('0.01', '200.00')).toBe('0.01')
    expect(pctOf('-0.01', '200.00')).toBe('-0.01')
    expect(pctOf('0.01', '200.01')).toBe('0.00')
    expect(pctOf('-0.01', '200.01')).toBe('0.00')
    expect(pctOf('0.01', '199.99')).toBe('0.01')
    // 分母 8.00、分子是奇数个分：永远恰好半数。13 位整数部分，商超过了浮点能精确表示的范围
    expect(pctOf('9999999999999.99', '8.00')).toBe('124999999999999.88')
    expect(pctOf('-9999999999999.99', '8.00')).toBe('-124999999999999.88')
  })

  it('显示只加千分位和符号：正 +、负 −、零不带符号', () => {
    expect(display('88888.88')).toBe('88,888.88')
    expect(display('1234567.00')).toBe('1,234,567.00')
    expect(display('11111.11', true)).toBe('+11,111.11')
    expect(display('-11111.11', true)).toBe('−11,111.11')
    expect(display('0.00', true)).toBe('0.00')
    expect([signOf('1.00'), signOf('-1.00'), signOf('0.00')]).toEqual([1, -1, 0])
  })

  it('金额相关的源码里没有 Number()、parseFloat、parseInt、toFixed', () => {
    for (const f of ['src/util/fixed.ts', 'src/data/amounts.ts', 'src/components/money.tsx']) {
      const s = readFileSync(join(root, f), 'utf8').replace(/\/\/.*$/gm, '')
      expect([f, /\bNumber\(|parseFloat|parseInt|\.toFixed\(/.test(s)]).toEqual([f, false])
    }
  })
})

describe('C12 同步的 SHA-256（比例版和金额版配对用）', () => {
  it('和 Node 的 crypto 逐个相同（空串、中文、跨块、长串）', () => {
    for (const s of ['', 'abc', '{"as_of":"2026-11-25"}', '示例甲（605168.SH）', 'x'.repeat(55), 'x'.repeat(56), 'x'.repeat(64), 'y'.repeat(1000), RATIO]) {
      expect(sha256OfText(s)).toBe(createHash('sha256').update(s, 'utf8').digest('hex'))
    }
    expect(sha256HexSync(new Uint8Array([0, 255, 128]))).toBe(createHash('sha256').update(Buffer.from([0, 255, 128])).digest('hex'))
  })
})

// ============================================================================ 1. 能力标记、白名单、配对
describe('C12 能力标记', () => {
  it('有 holdings_amounts=ha-1 才算有金额版；别的写法、别的版本都不算', () => {
    expect(hasAmountsCapability('holdings_amounts=ha-1')).toBe(true)
    expect(hasAmountsCapability('foo=1, holdings_amounts=ha-1')).toBe(true)
    for (const h of [undefined, '', 'holdings_amounts=ha-2', 'holdings_amounts', 'holdings_amounts=ha-10', 'xholdings_amounts=ha-1']) expect([h, hasAmountsCapability(h)]).toEqual([h, false])
  })
})

describe('C12 金额版白名单：多一个键、少一个键、写法不对，整份拒收', () => {
  it('示例金额版过得了；网关的 missing 外层（只有 status、reason、data）也过得了', () => {
    expect(parseAmounts(AMOUNTS).ok).toBe(true)
    expect(parseAmounts(JSON.stringify({ status: 'missing', reason: '还没有生成', data: null })).ok).toBe(true)
  })

  it('外层多一个、少一个键', () => {
    expect(reason(mut((x) => (x.extra = 1)))).toContain('外层字段')
    expect(reason(mut((x) => delete x.source))).toContain('外层字段')
    expect(reason(JSON.stringify({ status: 'ok', reason: null, data: JSON.parse(AMOUNTS).data }))).toContain('缺了外层字段')
  })

  it('data 多一个、少一个键都拒收；cost_basis 也必须出现（Judge C12 的 P3-1）', () => {
    expect(JSON.parse(AMOUNTS).data.cost_basis).toBe('moving_weighted_avg_incl_fees')
    expect(Object.keys(JSON.parse(AMOUNTS).data).sort()).toEqual(['as_of', 'cost_basis', 'currency', 'format', 'holdings', 'ratio_page_sha256', 'scale', 'total_market_value'])
    expect(reason(mut((x) => (x.data.shares = '100.00')))).toContain('字段不是规定的那几个')
    expect(reason(mut((x) => delete x.data.total_market_value))).toContain('字段不是规定的那几个')
    // 少的是 cost_basis 也一样：整份拒收（data 这一层不再有"少一个键也收"的地方）
    expect(reason(mut((x) => delete x.data.cost_basis))).toContain('字段不是规定的那几个')
    // 每个键各删一次，没有一个能过
    for (const k of Object.keys(JSON.parse(AMOUNTS).data)) expect([k, parseAmounts(mut((x) => delete x.data[k])).ok]).toEqual([k, false])
  })

  it('cost_basis 的值必须是 moving_weighted_avg_incl_fees：别的代号、空、不是字符串，整份拒收；原因里没有代号原文', () => {
    expect(reason(mut((x) => (x.data.cost_basis = 'moving_weighted_avg_incl_fees')))).toBe('')
    const bad = ['diluted_cost_v9', 'MOVING_WEIGHTED_AVG_INCL_FEES', ' moving_weighted_avg_incl_fees', 'moving_weighted_avg_incl_fees ', 'moving_weighted_avg', '', null, 5, true, { a: 1 }, ['moving_weighted_avg_incl_fees']]
    for (const v of bad) {
      const r = reason(mut((x) => (x.data.cost_basis = v)))
      expect([v, r.includes('成本口径')]).toEqual([v, true])
      expect([v, r.includes('整份没有保存')]).toEqual([v, true])
      expect(r).not.toMatch(/diluted|moving|MOVING/)
    }
    // 通过了核对的金额版，口径只会是认识的那一种
    const r = pairAmounts(ratioDoc(), amountsDoc())
    if (!r.ok) throw new Error(r.reason)
    expect(r.paired.costBasis).toBe('mwa_incl_fees')
  })

  it('行多一个、少一个键', () => {
    expect(reason(mut((x) => (x.data.holdings[0].shares = '1000.00')))).toContain('行，字段')
    expect(reason(mut((x) => delete x.data.holdings[1].cost))).toContain('行，字段')
  })

  it('版本、币种、精度不对', () => {
    expect(reason(mut((x) => (x.data.format = 'ha-2')))).toContain('ha-1')
    expect(reason(mut((x) => (x.data.currency = 'USD')))).toContain('币种')
    expect(reason(mut((x) => (x.data.scale = '2')))).toContain('币种或精度')
    expect(reason(mut((x) => (x.data.scale = true)))).toContain('币种或精度')
  })

  it('金额写法：不是字符串、千分位、科学计数、一位小数、-0.00、市值为负，都拒收', () => {
    for (const bad of [88888.88, '88,888.88', '8.888888e4', '88888.8', '-0.00', '-88888.88']) {
      expect([bad, reason(mut((x) => (x.data.holdings[0].market_value = bad)))]).not.toEqual([bad, ''])
    }
  })

  it('市值不到 0.005 元写 "0.00"（后端 0b5ef6a 起，不再是空）：收下，三列和总数照样核对', () => {
    const tiny = mut((x) => {
      x.data.holdings[0].market_value = '0.00'
      x.data.holdings[0].unrealized_pnl = '-55555.55'
      x.data.total_market_value = '22222.22'
    })
    expect(reason(tiny)).toBe('')
    const r = pairAmounts(ratioDoc(), amountsDoc(tiny))
    if (!r.ok) throw new Error(r.reason)
    expect(r.paired.rows[0].market_value).toBe('0.00')
    // 全部市值都是 0.00：总数是 0.00，不是空
    const zero = mut((x) => {
      x.data.holdings[0].market_value = '0.00'
      x.data.holdings[0].unrealized_pnl = '-55555.55'
      x.data.holdings[1].market_value = '0.00'
      x.data.holdings[1].unrealized_pnl = '-33333.33'
      x.data.total_market_value = '0.00'
    })
    expect(reason(zero)).toBe('')
    expect(reason(mut((x) => {
      x.data.holdings[0].market_value = '0.00'
      x.data.holdings[0].unrealized_pnl = '-55555.55'
    }))).toContain('总市值')
    expect(reason(mut((x) => (x.data.holdings[0].market_value = '0.00')))).toContain('浮动盈亏')
  })

  it('定长补齐：JSON 之后只能是 ASCII 空格，UTF-8 字节数恰好 1024 + 192 × 行数；网关自己的 missing 不补齐', () => {
    const bytes = (s: string) => new TextEncoder().encode(s).length
    expect(PAD_BASE + PAD_ROW * 3).toBe(1600)
    expect(bytes(AMOUNTS)).toBe(1600)
    expect(AMOUNTS.endsWith(' ')).toBe(true)
    expect(AMOUNTS.trimEnd().endsWith('}')).toBe(true)
    expect(paddingProblem(AMOUNTS, 3)).toBeNull()
    // 少一个、多一个空格；末尾换成换行、制表符；完全没补齐
    expect(reason(AMOUNTS.slice(0, -1))).toContain('定长')
    expect(reason(AMOUNTS + ' ')).toContain('定长')
    expect(reason(AMOUNTS.slice(0, -1) + '\n')).toContain('空格')
    expect(reason(AMOUNTS.slice(0, -1) + '\t')).toContain('空格')
    expect(reason(AMOUNTS.trimEnd())).toContain('定长')
    // 行数按 data.holdings 算：少一行（总数照改）要短 192 字节
    const two = mut((x) => {
      x.data.holdings.pop()
      x.data.total_market_value = '88888.88'
    })
    expect(bytes(two)).toBe(1024 + 192 * 2)
    expect(reason(two)).toBe('')
    expect(reason(two + ' '.repeat(192))).toContain('定长')
    // 中文按 UTF-8 字节算，不按字符数
    expect(bytes(AMOUNTS)).toBeGreaterThan(AMOUNTS.length)
    // 任务写的 missing、failed 文件按 0 行补到 1024
    const file = (status: string) => JSON.stringify({ as_of: null, data: null, generated_at: NOW_OK, reason: '还没有生成', schema_version: 1, source: '站长持仓的一次性任务（金额版，ha-1）', status })
    for (const st of ['missing', 'failed']) {
      expect(bytes(padAmounts(file(st)))).toBe(1024)
      expect(reason(padAmounts(file(st)))).toBe('')
      expect(reason(file(st))).toContain('定长')
    }
    // 网关自己回答的 missing（只有三个键）：不补齐
    expect(reason(JSON.stringify({ status: 'missing', reason: '还没有生成', data: null }))).toBe('')
  })

  it('补齐的空格只许在 JSON 之后：挪到 JSON 前面或中间，总长不变也拒收（Judge C12 的 P3-2）', () => {
    const bytes = (s: string) => new TextEncoder().encode(s).length
    const json = AMOUNTS.trimEnd()
    const pad = AMOUNTS.length - json.length
    expect(pad).toBeGreaterThan(8)
    expect(json.startsWith('{') && json.endsWith('}')).toBe(true)
    // 前面：挪一个、挪几个、全部挪过去
    for (const k of [1, 5, pad - 1, pad]) {
      const moved = ' '.repeat(k) + json + ' '.repeat(pad - k)
      expect(bytes(moved)).toBe(1600)
      expect([k, reason(moved)]).toEqual([k, expect.stringContaining('JSON 之后')])
      expect([k, paddingProblem(moved, 3) !== null]).toEqual([k, true])
    }
    // 中间（字符串之外）：{ 之后、冒号之后、逗号之后、最后一个 } 之前。JSON.parse 都解得开，内容一模一样
    const inside: [string, string][] = [
      ['{ 之后', '{ ' + json.slice(1)],
      ['冒号之后', json.replace('"status":', '"status": ')],
      ['逗号之后', json.replace(',"data":', ', "data":')],
      ['} 之前', json.slice(0, -1) + ' }'],
      ['两处各一个', '{ ' + json.slice(1, -1) + ' }'],
    ]
    for (const [name, body] of inside) {
      const moved = body + ' '.repeat(pad - (body.length - json.length))
      expect([name, body !== json, bytes(moved)]).toEqual([name, true, 1600])
      expect([name, JSON.parse(moved)]).toEqual([name, JSON.parse(AMOUNTS)])
      expect([name, reason(moved)]).toEqual([name, expect.stringContaining('JSON 之后')])
    }
    // 中间单独一个回车、换行、制表符（字符串之外）：JSON.parse 都解得开，也要拒收（Judge 复核客户端 P3 与 D15/D16 的 P3-2：
    // 以前没有"单独一个 \r"的用例，hasStrayWhitespace 不认 \r 的变异 JM1 能存活）
    for (const [name, ws] of [['回车', '\r'], ['换行', '\n'], ['制表符', '\t'], ['回车换行', '\r\n']] as const) {
      for (const [where, body] of [
        ['逗号之后', json.replace(',"data":', ',' + ws + '"data":')],
        ['冒号之后', json.replace('"status":', '"status":' + ws)],
        ['} 之前', json.slice(0, -1) + ws + '}'],
      ] as const) {
        const moved = body + ' '.repeat(pad - ws.length)
        expect([name, where, body !== json, bytes(moved)]).toEqual([name, where, true, 1600])
        expect([name, where, JSON.parse(moved)]).toEqual([name, where, JSON.parse(AMOUNTS)])
        expect([name, where, reason(moved)]).toEqual([name, where, expect.stringContaining('JSON 之后')])
        expect([name, where, paddingProblem(moved, 3) !== null]).toEqual([name, where, true])
      }
    }
    // 前面换成制表符、换行也不行（原来就拒收，这里钉住）
    for (const ws of ['\t', '\n', '\r\n']) expect([ws, reason(ws + json + ' '.repeat(pad - ws.length))]).not.toEqual([ws, ''])
    // 字符串里面的空格不算补齐：文字里带空格、带转义的引号和反斜杠，照收
    for (const src of ['站长持仓 的一次性任务（金额版，ha-1）', '带 "引 号" 的 \\ 来源 ha-1 ', ' ']) {
      const ok = mut((x) => (x.source = src))
      expect(bytes(ok)).toBe(1600)
      expect([src, reason(ok)]).toEqual([src, ''])
    }
    // 任务写的 missing 文件（0 行）同样：前面有空格不收
    const miss = JSON.stringify({ as_of: null, data: null, generated_at: NOW_OK, reason: '还没有生成', schema_version: 1, source: '站长持仓的一次性任务（金额版，ha-1）', status: 'missing' })
    expect(reason(padAmounts(miss))).toBe('')
    expect(reason(' ' + padAmounts(miss).slice(0, -1))).toContain('JSON 之后')
  })

  it('三列不恒等（盈亏 ≠ 市值 − 成本）、总市值不等于各行之和，都拒收', () => {
    expect(reason(mut((x) => (x.data.holdings[0].unrealized_pnl = '11111.12')))).toContain('浮动盈亏')
    expect(reason(mut((x) => (x.data.total_market_value = '88888.89')))).toContain('总市值')
    expect(reason(mut((x) => (x.data.holdings[2].unrealized_pnl = '0.00')))).toContain('浮动盈亏')
  })

  it('重复的键整份拒收（JSON.parse 会悄悄取后一个）', () => {
    const dup = AMOUNTS.replace('"format":"ha-1"', '"format":"ha-1","format":"ha-1"')
    expect(dup).not.toBe(AMOUNTS)
    expect(reason(dup)).toContain('重复的键')
  })

  it('拒收的原因里不带任何金额', () => {
    for (const r of [reason(mut((x) => (x.data.total_market_value = '88888.89'))), reason(mut((x) => (x.data.holdings[0].unrealized_pnl = '11111.12')))]) {
      expect(r).not.toMatch(/\d{3,}/)
    }
  })
})

describe('C12 和比例版配对（mobile_holdings.md 9.4 节）', () => {
  it('哈希、日期、代码逐行都对上才并；示例对得上', () => {
    const r = pairAmounts(ratioDoc(), amountsDoc())
    expect(r.ok).toBe(true)
    if (r.ok) expect(r.paired.total).toBe('88888.88')
  })

  it('哈希对不上、日期不一致、代码不一致、行数不一致：不并，写明原因', () => {
    const cases: [string, (x: Record<string, any>) => void, string][] = [
      ['哈希', (x) => (x.data.ratio_page_sha256 = '0'.repeat(64)), '不是同一版'],
      ['日期', (x) => (x.data.as_of = '2026-11-24'), '日期不一致'],
      ['代码', (x) => {
        x.data.holdings[0].ticker = '605169.SH'
      }, '行对不上'],
    ]
    for (const [name, f, want] of cases) {
      const r = pairAmounts(ratioDoc(), amountsDoc(mut(f)))
      expect([name, r.ok ? '' : r.reason]).toEqual([name, expect.stringContaining(want)])
    }
    const short = mut((x) => {
      x.data.holdings.pop()
      x.data.total_market_value = '88888.88'
    })
    const r = pairAmounts(ratioDoc(), amountsDoc(short))
    expect(r.ok ? '' : r.reason).toContain('行对不上')
  })

  it('金额版不是 ok：照它的原因说；没有比例版：说没有可并的行', () => {
    const missing = amountsDoc(JSON.stringify({ status: 'missing', reason: '还没有生成', data: null }))
    expect(pairAmounts(ratioDoc(), missing)).toEqual({ ok: false, reason: '还没有生成' })
    expect(pairAmounts(null, amountsDoc()).ok).toBe(false)
  })
})

// ============================================================================ 2、3. 持仓页、眼睛、颜色
function showHoldings(view: AmountsView, hidden = false, onToggle = vi.fn()) {
  const doc = ratioDoc()
  render(<Holdings secure="ok" doc={doc} view={holdingsView(doc, phoneAt(NOW_OK))} amounts={view} hidden={hidden} onToggleHidden={onToggle} />)
  return onToggle
}
const paired = (): AmountsView => {
  const r = pairAmounts(ratioDoc(), amountsDoc())
  if (!r.ok) throw new Error(r.reason)
  return { kind: 'ok', paired: r.paired }
}

describe('C12 持仓页的金额', () => {
  it('每行市值、成本、浮动盈亏，加总市值和浮动盈亏合计；和占比并成一张表', () => {
    showHoldings(paired())
    expect(screen.getByTestId('amount-total').textContent).toBe('88,888.88')
    const rows = screen.getAllByTestId('holding-row')
    const cell = (r: HTMLElement, id: string) => within(r).queryByTestId(id)?.textContent ?? null
    expect(rows.map((r) => ['holding-name', 'amount-mv', 'amount-cost', 'amount-pnl', 'amount-pct'].map((id) => cell(r, id)))).toEqual([
      ['示例甲', '66,666.66', '55,555.55', '+11,111.11', '+20.00%'],
      ['示例乙', '22,222.22', '33,333.33', '−11,111.11', '−33.33%'],
      ['示例丙', '—', '9,999.99', '—', null],
    ])
    expect(Array.from(screen.getByTestId('holdings-head').children).map((x) => x.textContent)).toEqual(['名称', '市值 / 占比', '浮动盈亏'])
    // 浮动盈亏合计是客户端在整数"分"上加出来的：+11,111.11 加 −11,111.11 是 0.00；百分比 = 合计 ÷ 这两行的成本合计
    const pnls = ['11111.11', '-11111.11']
    expect(screen.getByTestId('pnl-total-value').textContent).toBe(display(sumAmounts(pnls)!, true))
    expect(screen.getByTestId('pnl-total-pct').textContent).toBe(`${display(pctOf(sumAmounts(pnls)!, sumAmounts(['55555.55', '33333.33'])!)!, true)}%`)
    // 没有市值的那一只没有算进构成，页面上写明
    expect(screen.getByTestId('stack-note').textContent).toContain('1 只暂无行情未计入')
  })

  it('盈亏红涨绿跌，并且一定带 +/− 号（不只靠颜色）', () => {
    showHoldings(paired())
    const pnl = screen.getAllByTestId('amount-pnl')
    expect(pnl[0].className).toContain('text-pnl-up')
    expect(pnl[0].textContent!.startsWith('+')).toBe(true)
    expect(pnl[1].className).toContain('text-pnl-down')
    expect(pnl[1].textContent!.startsWith('−')).toBe(true)
    // 市值、成本不着色
    for (const x of [...screen.getAllByTestId('amount-mv'), ...screen.getAllByTestId('amount-cost')]) expect(x.className).not.toMatch(/pnl/)
  })

  it('成本口径：一行"成本怎么算"，点开弹层按 cost_basis 的代号写说明；页面兜底的通用说明不猜算法，代号原文不上屏', () => {
    showHoldings(paired())
    const mwa = COST_BASIS_NOTES.mwa_incl_fees
    expect(mwa.summary).toBe('成本按移动加权平均（含买入费用，不扣分红），与券商摊薄口径不同')
    expect(screen.getByTestId('cost-basis').textContent).toContain('成本怎么算')
    fireEvent.click(screen.getByTestId('cost-basis'))
    const d = screen.getByTestId('cost-basis-sheet')
    expect(d.textContent).toContain(mwa.summary)
    expect(d.textContent).toContain(mwa.detail)
    // 成本精度（mobile_holdings.md 9.2、9.8 第 5 条；Judge C12 的 P3-5）：写在详细解释里，Judge 报告的原句整句出现
    expect(mwa.detail).toContain('约 1.36% 的行会差 1 分')
    expect(mwa.detail).toContain('仿真数据')
    expect(COST_BASIS_NOTES.unknown.detail).not.toContain('1.36')
    expect(document.body.textContent).not.toContain('moving_weighted_avg_incl_fees')
    // 不认识的口径过不了核对（上面"白名单"一节），到不了页面。页面的兜底说明仍在：直接给它一个 unknown 看文字
    {
      cleanup()
      const r = pairAmounts(ratioDoc(), amountsDoc())
      if (!r.ok) throw new Error(r.reason)
      showHoldings({ kind: 'ok', paired: { ...r.paired, costBasis: 'unknown' } })
      fireEvent.click(screen.getByTestId('cost-basis'))
      const g = screen.getByTestId('cost-basis-sheet')
      expect(g.textContent).toContain(COST_BASIS_NOTES.unknown.summary)
      expect(g.textContent).toContain(COST_BASIS_NOTES.unknown.detail)
      expect(g.textContent).not.toContain('不扣分红')
    }
    // 两种说明都提醒和券商不同
    for (const k of ['mwa_incl_fees', 'unknown'] as const) expect(COST_BASIS_NOTES[k].summary).toContain('券商')
  })

  it('眼睛隐藏：全部变成 ****，页面文字和读屏标签里都没有任何金额', () => {
    showHoldings(paired(), true)
    const page = screen.getByTestId('holdings')
    for (const m of within(page).getAllByTestId(/^amount-(total|mv|cost|pnl)$/)) expect(m.textContent === HIDDEN || m.textContent === '—').toBe(true)
    const labels = Array.from(page.querySelectorAll('[aria-label]')).map((e) => e.getAttribute('aria-label')).join(' ')
    for (const t of AMOUNT_TEXTS) {
      expect([t, page.textContent!.includes(t)]).toEqual([t, false])
      expect([t, labels.includes(t)]).toEqual([t, false])
    }
    expect(screen.queryAllByTestId('amount-pct')).toHaveLength(0)
    expect(screen.getByTestId('amounts-eye').getAttribute('aria-pressed')).toBe('true')
    // 设计第二轮新增的盈亏合计和各行金额一样处理：隐藏时是 ****，百分比不画
    expect(screen.getByTestId('pnl-total-value').textContent).toBe(HIDDEN)
    expect(screen.getByTestId('pnl-total-value').getAttribute('aria-label')).toBe('金额已隐藏')
    expect(screen.queryByTestId('pnl-total-pct')).toBeNull()
    // 不只是文字和读屏标签：整页的 HTML（任何属性）里都没有金额，带千分位、不带千分位都查；也没有任何带符号的百分比
    const html = page.outerHTML
    for (const t of AMOUNT_TEXTS) {
      expect([t, html.includes(t)]).toEqual([t, false])
      expect([t, html.includes(t.replace(/,/g, ''))]).toEqual([t, false])
    }
    expect(html).not.toMatch(/[+−]\d+\.\d{2}%/)
    // 占比和构成条照常（占比不是金额），构成条的读屏标签只有名称和占比
    expect(screen.getByTestId('holdings-stack').getAttribute('aria-label')).toMatch(/^持仓构成：示例甲 46\.2%，示例乙 38\.5%$/)
  })

  it('没有配对上：不显示金额，横幅写明先只显示占比，原因在"电脑上的原话"弹层里；电脑这一版没有金额：没有金额区', () => {
    showHoldings({ kind: 'unpaired', reason: '金额版和手上的比例版不是同一版（哈希对不上），这次不显示金额；下次同步再取' })
    expect(screen.queryByTestId('amounts')).toBeNull()
    expect(screen.queryAllByTestId(/^amount-/)).toHaveLength(0)
    const b = screen.getByTestId('amounts-unpaired')
    expect(b.getAttribute('data-banner')).toBe('warn')
    expect(b.textContent).toBe('金额暂时取不到先只显示占比。')
    expect(screen.getAllByTestId('holding-row')).toHaveLength(3)
    expect(Array.from(screen.getByTestId('holdings-head').children).map((x) => x.textContent)).toEqual(['名称', '占比'])
    // 原因不上页面（开发口吻），点"数据说明"在弹层里原样给出
    expect(screen.getByTestId('holdings').textContent).not.toContain('哈希')
    fireEvent.click(screen.getByTestId('raw-words'))
    expect(screen.getByTestId('raw-words-sheet').textContent).toContain('哈希对不上')
    cleanup()
    showHoldings({ kind: 'none', note: NO_AMOUNTS_NOTE })
    expect(screen.queryByTestId('amounts')).toBeNull()
    expect(screen.queryAllByTestId(/^amount-/)).toHaveLength(0)
    expect(screen.queryByTestId('amounts-unpaired')).toBeNull()
    fireEvent.click(screen.getByTestId('raw-words'))
    expect(screen.getByTestId('raw-words-sheet').textContent).toContain('没有金额')
  })

  it('Money 组件：隐藏时不画数字，读屏读"金额已隐藏"', () => {
    render(<Money value="88888.88" hidden />)
    expect(screen.getByTestId('money').textContent).toBe(HIDDEN)
    expect(screen.getByTestId('money').getAttribute('aria-label')).toBe('金额已隐藏')
  })
})

describe('C12 盈亏的颜色', () => {
  const css = readFileSync(join(root, 'src', 'styles', 'index.css'), 'utf8')
  const tok = (block: string) => Object.fromEntries([...block.matchAll(/--([a-z0-9-]+):\s*(#[0-9a-f]{6})\b/gi)].map((m) => [m[1], m[2].toLowerCase()]))
  const LIGHT = tok(css.slice(css.indexOf(':root {'), css.indexOf('DARK-BEGIN')))
  const DARK = tok(css.slice(css.indexOf('DARK-BEGIN'), css.indexOf('DARK-END')))
  const lin = (c: number) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4)
  const rgb = (h: string) => [1, 3, 5].map((i) => lin(parseInt(h.slice(i, i + 2), 16) / 255))
  const Y = (h: string) => {
    const [r, g, b] = rgb(h)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b
  }
  const contrast = (a: string, b: string) => (Math.max(Y(a), Y(b)) + 0.05) / (Math.min(Y(a), Y(b)) + 0.05)
  const oklab = ([r, g, b]: number[]) => {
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

  it('红涨（偏红）绿跌（偏绿），深浅两套各自设计', () => {
    for (const t of [LIGHT, DARK]) {
      const [r1, g1] = [parseInt(t['pnl-up'].slice(1, 3), 16), parseInt(t['pnl-up'].slice(3, 5), 16)]
      const [r2, g2] = [parseInt(t['pnl-down'].slice(1, 3), 16), parseInt(t['pnl-down'].slice(3, 5), 16)]
      expect([r1 > g1, g2 > r2]).toEqual([true, true])
    }
    expect(LIGHT['pnl-up']).not.toBe(DARK['pnl-up'])
  })

  it('两色对卡片底、页面底的对比度不小于 4.5:1；在三种色盲模拟下两色的 OKLab 距离（乘 100）不小于 8', () => {
    for (const [name, t] of [['浅色', LIGHT], ['深色', DARK]] as const) {
      for (const fg of ['pnl-up', 'pnl-down']) for (const bg of ['surface', 'bg']) expect([name, fg, bg, contrast(t[fg], t[bg]) >= 4.5]).toEqual([name, fg, bg, true])
      for (const k of ['none', 'protan', 'deutan', 'tritan']) expect([name, k, dE(t['pnl-up'], t['pnl-down'], k) >= 8]).toEqual([name, k, true])
    }
  })

  // 主控 D25 第 3 条：扫两遍 src 下的源码文件，两份克隆并发时最长 4.9 秒（tests/timeouts.ts）
  it('红绿只在盈亏数字上：只有 money.tsx 用 pnl 颜色', { timeout: APP_TIMEOUT }, () => {
    const walk = (d: string, out: string[] = []): string[] => {
      for (const n of require('node:fs').readdirSync(d)) {
        const p = join(d, n)
        if (require('node:fs').statSync(p).isDirectory()) walk(p, out)
        else if (/\.tsx?$/.test(n)) out.push(p)
      }
      return out
    }
    // 路径相对 src 目录取（不按 '/src/' 切：克隆目录名里带 src 时会切错，Judge C12 的 P3-6）
    const rel = (f: string) => relative(join(root, 'src'), f).replace(/\\/g, '/')
    const users = walk(join(root, 'src')).filter((f) => /\b(text|bg|border|fill)-pnl-/.test(readFileSync(f, 'utf8')))
    expect(users.map(rel)).toEqual(['components/money.tsx'])
    // 给 Money 传 pnl（也就是会画出盈亏色）的页面只有持仓页。多出别的文件时，把那一页也加进下面"底色"那条测试
    const pnlPages = walk(join(root, 'src')).filter((f) => /<Money\b[^>]*\spnl\b/.test(readFileSync(f, 'utf8')))
    expect(pnlPages.map(rel)).toEqual(['pages/Holdings.tsx'])
  })

  it('盈亏色画在哪一层底色上，对那层底色的对比度都不小于 4.5（深浅两套）；跌色不许画在 raised 底上（Judge C12 的 P3-3）', () => {
    showHoldings(paired())
    /** 往上找最近的一层 bg-* 底色（带前缀的变体不算）；一层都没有就是页面底 */
    const nearestBg = (el: Element): string => {
      for (let e: Element | null = el; e; e = e.parentElement) {
        const m = /(?:^|\s)bg-([a-z0-9-]+)/.exec(e.getAttribute('class') ?? '')
        if (m) return m[1]
      }
      return 'bg'
    }
    const els = Array.from(document.querySelectorAll('[class*="text-pnl-"]'))
    // 示例里一行涨、一行跌，各有金额和百分比
    expect(els.map((e) => /text-(pnl-(?:up|down))/.exec(e.getAttribute('class')!)![1]).sort()).toEqual(['pnl-down', 'pnl-down', 'pnl-up', 'pnl-up'])
    const used = new Set<string>()
    for (const el of els) {
      const fg = /text-(pnl-(?:up|down))/.exec(el.getAttribute('class')!)![1]
      const bg = nearestBg(el)
      used.add(bg)
      for (const [name, t] of [['浅色', LIGHT], ['深色', DARK]] as const) {
        // 底色得是令牌（查得到值），并且对比度够
        expect([name, fg, bg, typeof t[bg]]).toEqual([name, fg, bg, 'string'])
        expect([name, fg, bg, contrast(t[fg], t[bg]) >= 4.5]).toEqual([name, fg, bg, true])
      }
      // 哪一套里某个盈亏色对 raised 不到 4.5（现值：浅色跌色 4.40），它就不许出现在任何一层 raised 底里
      const weakOnRaised = [LIGHT, DARK].some((t) => t.raised !== undefined && contrast(t[fg], t.raised) < 4.5)
      if (weakOnRaised) expect([fg, el.closest('[class~="bg-raised"]')]).toEqual([fg, null])
    }
    // 现在盈亏色只画在卡片底上
    expect([...used]).toEqual(['surface'])
  })
})

// ============================================================================ 3. 眼睛在应用里：今日页一处、两页共用、记在本机
const tab = (name: string) => fireEvent.click(Array.from(screen.getByRole('navigation').querySelectorAll('button')).find((b) => b.textContent === name)!)
const scenario = (label: string) => {
  // 批次 3（3.3）起示例场景在 我 › 设置 › 版本 里，走共用的 pickScenario
  pickScenario(label)
}

describe('C12 应用里的金额（示例场景"含持仓金额"）', () => {
  it('今日页只有一处金额（持仓总市值），带"示例"；D16 起默认是 ****，点眼睛显示之后今日页才算个人内容（禁止截图）', async () => {
    render(<App />)
    scenario('含持仓金额')
    tab('今日')
    const row = await screen.findByTestId('today-amount')
    expect(screen.getAllByTestId(/^today-amount$/)).toHaveLength(1)
    expect(row.textContent).toContain('示例')
    // 默认隐藏：不画金额，不算个人内容
    expect(screen.getByTestId('today-amount-value').textContent).toBe(HIDDEN)
    for (const t of AMOUNT_TEXTS) expect([t, row.textContent!.includes(t)]).toEqual([t, false])
    expect(secure.calls[secure.calls.length - 1]).toBe(false)
    // 点眼睛：显示，算个人内容
    fireEvent.click(within(row).getByTestId('amounts-eye'))
    await waitFor(() => expect(screen.getByTestId('today-amount-value').textContent).toBe('88,888.88'))
    expect(secure.calls[secure.calls.length - 1]).toBe(true)
  })

  it('持仓页的眼睛：持仓页变成 ****，选择记在本机，重开应用仍隐藏；本机只存标记（两页各一个），没有金额', async () => {
    const first = render(<App />)
    scenario('含持仓金额')
    tab('持仓')
    fireEvent.click(screen.getByTestId('sub-holdings'))
    expect((await screen.findByTestId('amount-total')).textContent).toBe('88,888.88')
    fireEvent.click(within(screen.getByTestId('amounts')).getByTestId('amounts-eye'))
    expect(screen.getByTestId('amount-total').textContent).toBe(HIDDEN)
    // 眼睛隐藏不解除持仓页的禁截图：页面仍是个人页（规格 7.1、D19）
    expect(secure.calls[secure.calls.length - 1]).toBe(true)
    expect(screen.getByTestId('pnl-total-value').textContent).toBe(HIDDEN)
    expect(window.localStorage.getItem(HIDE_KEY)).toBe('1')
    expect(Object.keys(window.localStorage)).toEqual([HIDE_KEY])
    // 今日页的眼睛另记一个标记
    tab('今日')
    fireEvent.click(within(await screen.findByTestId('today-amount')).getByTestId('amounts-eye'))
    await waitFor(() => expect(screen.getByTestId('today-amount-value').textContent).toBe('88,888.88'))
    expect(Object.keys(window.localStorage).sort()).toEqual([HIDE_KEY, TODAY_SHOW_KEY])
    const all = Object.keys(window.localStorage).map((k) => `${k}=${window.localStorage.getItem(k)}`).join('\n')
    for (const t of AMOUNT_TEXTS) expect(all.includes(t.replace(/,/g, ''))).toBe(false)
    first.unmount()
    render(<App />)
    scenario('含持仓金额')
    tab('持仓')
    fireEvent.click(screen.getByTestId('sub-holdings'))
    expect((await screen.findByTestId('amount-total')).textContent).toBe(HIDDEN)
  })

  it('别的示例场景没有金额：今日页没有金额行，仍可截图', () => {
    render(<App />)
    expect(screen.queryByTestId('today-amount')).toBeNull()
    expect(secure.calls[secure.calls.length - 1]).toBe(false)
  })
})

// ============================================================================ 1、4. 会话：取、核对、加密缓存、回落
describe('C12 会话：金额版另取、严格核对、只进加密缓存、24 小时', () => {
  let now: Date
  let gw: FakeGateway
  let plat: ReturnType<typeof memoryPlatform>
  const clock = () => now
  beforeEach(async () => {
    now = new Date(NOW_OK)
    gw = await fakeGateway(EXAMPLE.OK, clock)
    const t: Transport = (r) => gw.transport(r)
    plat = memoryPlatform(t, () => now.getTime())
  })
  async function paired() {
    const s = new Session(plat, { base: '', clock })
    await s.boot()
    expect((await s.pairWith(gw.code, '测试机')).ok).toBe(true)
    await s.syncNow()
    return s
  }

  it('旧网关（没有能力标记）：不去取金额版，写一句"没有金额"，只显示比例', async () => {
    const s = await paired()
    expect(gw.amountsRequests).toBe(0)
    expect(s.state.holdings).not.toBeNull()
    expect(s.state.amounts).toBeNull()
    expect(s.state.amountsNote).toBe(NO_AMOUNTS_NOTE)
    expect(plat.store.names()).not.toContain('amounts')
  })

  it('有能力标记：取金额版，原文原样放进加密缓存（不进别处）', async () => {
    gw.amounts.capable = true
    const log = vi.spyOn(console, 'log')
    const warn = vi.spyOn(console, 'warn')
    const err = vi.spyOn(console, 'error')
    const s = await paired()
    expect(gw.amountsRequests).toBe(1)
    expect(s.state.amounts!.raw).toBe(gw.amounts.raw)
    expect(plat.store.names()).toContain('amounts')
    const stored = await plat.store.get('amounts')
    expect(stored.kind === 'found' && JSON.parse(stored.data).raw).toBe(gw.amounts.raw)
    // 金额不进日志、不进 localStorage
    const printed = [...log.mock.calls, ...warn.mock.calls, ...err.mock.calls].flat().map(String).join('\n')
    for (const t of ['88888.88', '66666.66', '55555.55']) expect(printed.includes(t)).toBe(false)
    expect(Object.keys(window.localStorage)).toEqual([])
  })

  it('能力标记写的是别的版本：当作没有金额', async () => {
    gw.amounts.capable = true
    gw.amounts.capabilityHeader = 'holdings_amounts=ha-2'
    const s = await paired()
    expect(gw.amountsRequests).toBe(0)
    expect(s.state.amounts).toBeNull()
  })

  it('白名单不过：整份拒收，手上原来那份也清掉，写明原因', async () => {
    gw.amounts.capable = true
    const s = await paired()
    expect(plat.store.names()).toContain('amounts')
    gw.amounts.raw = mut((x) => (x.data.holdings[0].shares = '1000.00'))
    await s.syncNow()
    expect(s.state.amounts).toBeNull()
    expect(plat.store.names()).not.toContain('amounts')
    expect(s.state.amountsNote).toContain('只显示占比')
  })

  it('网关发来的金额版缺 cost_basis、或口径是别的代号：整份拒收，手上原来那份也清掉，不落地', async () => {
    for (const f of [(x: Record<string, any>) => delete x.data.cost_basis, (x: Record<string, any>) => (x.data.cost_basis = 'diluted_cost_v9')]) {
      gw = await fakeGateway(EXAMPLE.OK, clock)
      const t: Transport = (r) => gw.transport(r)
      plat = memoryPlatform(t, () => now.getTime())
      gw.amounts.capable = true
      const s = await paired()
      expect(plat.store.names()).toContain('amounts')
      gw.amounts.raw = mut(f, gw.amounts.raw!)
      await s.syncNow()
      expect(s.state.amounts).toBeNull()
      expect(plat.store.names()).not.toContain('amounts')
      expect(s.state.amountsNote).toContain('只显示占比')
      expect(s.state.amountsNote).not.toMatch(/diluted|moving/)
    }
  })

  it('哈希算在补齐后的完整字节上：网关只对去掉补齐的 JSON 算哈希，不保存', async () => {
    gw.amounts.capable = true
    gw.amounts.hashUnpadded = true
    const s = await paired()
    expect(gw.amountsRequests).toBe(1)
    expect(s.state.amounts).toBeNull()
    expect(s.state.amountsNote).toContain('哈希')
    gw.amounts.hashUnpadded = false
    await s.syncNow()
    expect(s.state.amounts!.raw).toBe(gw.amounts.raw)
    expect(s.state.amounts!.raw.endsWith(' ')).toBe(true)
  })

  it('哈希头对不上、缺了哈希头：不保存', async () => {
    gw.amounts.capable = true
    gw.amounts.badHash = true
    const s = await paired()
    expect(s.state.amounts).toBeNull()
    expect(s.state.amountsNote).toContain('哈希')
    gw.amounts.badHash = false
    gw.amounts.noHash = true
    await s.syncNow()
    expect(s.state.amounts).toBeNull()
    expect(s.state.amountsNote).toContain('哈希头')
  })

  it('能力标记说有、路由却回 no_route（例如网关回滚了）：清掉，按没有金额处理', async () => {
    gw.amounts.capable = true
    const s = await paired()
    expect(s.state.amounts).not.toBeNull()
    // 能力标记还在，金额版路由却回 404 no_route
    gw.amounts.noRoute = true
    await s.syncNow()
    expect(gw.amountsRequests).toBe(2)
    expect(s.state.amounts).toBeNull()
    expect(s.state.amountsNote).toBe(NO_AMOUNTS_NOTE)
    expect(plat.store.names()).not.toContain('amounts')
  })

  it('过了 24 小时：金额版的缓存清掉', async () => {
    gw.amounts.capable = true
    const s = await paired()
    expect(s.amountsOverAge()).toBe(false)
    now = new Date(now.getTime() + 25 * 3600 * 1000)
    expect(s.amountsOverAge()).toBe(true)
    await s.checkCache()
    expect(s.state.amounts).toBeNull()
    expect(plat.store.names()).not.toContain('amounts')
  })

  it('冷启动读回加密缓存；被吊销后清空', async () => {
    gw.amounts.capable = true
    await paired()
    const s2 = new Session(plat, { base: '', clock })
    await s2.boot()
    expect(s2.state.amounts!.raw).toBe(gw.amounts.raw)
    await s2.revoke()
    expect(s2.state.amounts).toBeNull()
    expect(plat.store.names()).not.toContain('amounts')
  })
})

// ============================================================================ 4. 金额进不了的地方
describe('C12 金额进不了的地方', () => {
  it('提醒文案里没有金额的位置；会话、提醒、日志相关的源码不碰金额', () => {
    // 提醒的三句文案：只有条数，没有金额的位置
    for (const t of [NOTIFY_TITLE, REMINDER_TEXT, DEADMAN_TEXT]) expect(t).not.toMatch(/市值|成本|盈亏|金额|元/)
    for (const f of ['src/native/reminders.ts', 'src/app/reminders.ts', 'src/app/usage.ts']) expect([f, /amounts|Amount/.test(readFileSync(join(root, f), 'utf8'))]).toEqual([f, false])
    const sess = readFileSync(join(root, 'src', 'app', 'session.ts'), 'utf8')
    expect(sess).not.toMatch(/console\.|localStorage/)
  })

  it('持仓页仍是个人层（禁止截图、要解锁）；今日页显示总市值时也算个人层', () => {
    // 行尾按 LF 比（Windows 上检出时可能是 CRLF）
    const app = readFileSync(join(root, 'src', 'App.tsx'), 'utf8').replace(/\r\n/g, '\n')
    expect(app).toContain("case 'ledger':\n      return ledgerSub === 'holdings'")
    expect(app).toMatch(/isSensitive\(tab, ledgerSub, \(model\.hasPersonal \|\| todayAmountShown\)/)
  })

  it('示例金额一看就是假的：每一个数连同总市值都是同一个数字重复（Judge C12 的 P3-8）；页面上金额旁边标"示例"', async () => {
    const d = amountsDoc().data!
    const vals = [d.total_market_value, ...d.holdings.flatMap((r) => [r.market_value, r.cost, r.unrealized_pnl])].filter((x): x is string => x !== null)
    expect(vals).toHaveLength(8)
    // 同一个数字重复：88888.88、-11111.11、9999.99 这一类。连号（12345.67）、两个假数相加出来的数（101234.55）都不算
    for (const v of vals) expect([v, /^-?(\d)\1{3,}\.\1\1$/.test(v)]).toEqual([v, true])
    expect(d.total_market_value).toBe('88888.88')
    expect(JSON.parse(AMOUNTS).source).toContain('ha-1')
    // 示例场景里，持仓页的金额块和今日页的总市值旁边都有"示例"
    render(<App />)
    scenario('含持仓金额')
    tab('今日')
    // 今日页的总市值默认是 ****（D16），旁边照样有"示例"
    expect(within(await screen.findByTestId('today-amount')).getAllByTestId('example-tag')).toHaveLength(1)
    tab('持仓')
    fireEvent.click(screen.getByTestId('sub-holdings'))
    const block = await screen.findByTestId('amounts')
    expect(block.textContent).toContain('88,888.88')
    // 行名本身就叫"示例甲"，所以要找的是那枚标签：金额块（设计第二轮的总览卡）里只有标题"总市值（元）"旁边那一枚
    const tags = within(block).getAllByTestId('example-tag')
    expect(tags).toHaveLength(1)
    expect(tags[0].parentElement!.textContent).toMatch(/^总市值/)
  })
})

