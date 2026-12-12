import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { beforeEach, describe, expect, it } from 'vitest'
import { isSensitive } from '../src/App'
import { CACHE_TTL_MS, Session } from '../src/app/session'
import { vReconcile, vScoreboard, vSectionDoc, vStockDoc, vStockIndex } from '../src/contract/validate'
import { holdingsView, parseHoldings } from '../src/data/holdings'
import type { Bundle } from '../src/data/snapshot'
import { stockFileOf, stockIndex } from '../src/data/stocks'
import { EXAMPLE } from '../src/fixtures'
import { exampleHoldings } from '../src/fixtures/b5'
import { env, makeBundle, patchFile, withFile } from '../src/fixtures/build'
import { Candidates } from '../src/pages/Candidates'
import { Holdings } from '../src/pages/Holdings'
import { Reconcile } from '../src/pages/Reconcile'
import { Review } from '../src/pages/Review'
import { Scoreboard } from '../src/pages/Scoreboard'
import { StockDetail } from '../src/pages/StockDetail'
import { memoryPlatform } from '../src/platform/memory'
import type { Transport } from '../src/net/client'
import { fakeGateway, type FakeGateway } from './fakeGateway'
import { NOW_OK, OFFLINE, ONLINE, P, ZONE, clockOf, findAmounts, findForbidden, phoneAt } from './helpers'

// 客户端 C5：后端 B5 的个股详情、候选、记分牌、系统承诺对账、复盘，和站长持仓的比例版。

const OK = EXAMPLE.OK
const props = (b: Bundle, now = NOW_OK, sync = ONLINE) => ({ bundle: b, clock: clockOf(b, now), sync, localZone: ZONE })
const file = (b: Bundle, tree: string, name: string) => b.files[`${P}/${tree}/${name}`]
const parse = (b: Bundle, tree: string, name: string) => JSON.parse(file(b, tree, name)) as { data: unknown }
const before = (a: Element, b: Element) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0
const RED_GREEN = /\b(bg|text|border)-(ok|bad|red|green|emerald|rose|lime)(-|\b)|#(f00|0f0|ff0000|00ff00)/i

beforeEach(() => cleanup())

// ============================================================================ 结构校验
describe('结构校验：后端 B5 的文件', () => {
  it('示例快照里的 B5 文件都过得了各自的校验', () => {
    expect(vStockIndex(parse(OK, 'research', 'stocks.json').data, 'data')).toBeNull()
    expect(vScoreboard(parse(OK, 'judge', 'scoreboard.json').data, 'data')).toBeNull()
    expect(vReconcile(parse(OK, 'judge', 'reconcile_system.json').data, 'data')).toBeNull()
    expect(vSectionDoc(parse(OK, 'research', 'candidates.json').data, 'data')).toBeNull()
    const idx = stockIndex(OK)
    expect(idx.size).toBe(12)
    for (const s of idx.values()) expect([s.file, vStockDoc(parse(OK, 'research', s.file).data, 'data')]).toEqual([s.file, null])
  })

  it('个股文件：子项分、方向、合成分越界，缺"什么能证明这是错的"，都不过', () => {
    const d = parse(OK, 'research', 'stock_001950_sz.json').data as Record<string, any>
    const bad = (f: (x: any) => void) => {
      const c = JSON.parse(JSON.stringify(d))
      f(c)
      return vStockDoc(c, 'data')
    }
    expect(bad((c) => (c.pillars.dims.price.drivers[0].subscore = 2))).toContain('subscore')
    expect(bad((c) => (c.pillars.dims.price.drivers[0].direction = 5))).toContain('direction')
    expect(bad((c) => (c.pillars.composite_eqw = 500))).toContain('composite_eqw')
    expect(bad((c) => delete c.wrong_if)).toContain('wrong_if')
  })

  it('对账：格子只认六种取值（"关机"不认）；记分牌少了 rows 不过', () => {
    const r = JSON.parse(JSON.stringify(parse(OK, 'judge', 'reconcile_system.json').data)) as { days: { cell: string }[] }
    r.days[0].cell = '关机'
    expect(vReconcile(r, 'data')).toContain('cell')
    const s = JSON.parse(JSON.stringify(parse(OK, 'judge', 'scoreboard.json').data)) as Record<string, unknown>
    delete s.rows
    expect(vScoreboard(s, 'data')).toContain('rows')
  })

  it('个股文件名照后端的规则；拼不出合规文件名的给空串', () => {
    expect(stockFileOf('600109.SH')).toBe('stock_600109_sh.json')
    expect(stockFileOf('001950.SZ')).toBe('stock_001950_sz.json')
    expect(stockFileOf('../x')).toBe('')
  })
})

// ============================================================================ 持仓比例版的白名单
describe('持仓比例版：只收白名单 hr-1 的五个字段（裁决 D3）', () => {
  const RAW = exampleHoldings(P, '2026-11-26T03:31:40+08:00')
  const mut = (f: (x: any) => void) => {
    const x = JSON.parse(RAW)
    f(x)
    return parseHoldings(JSON.stringify(x))
  }
  const refused = (r: ReturnType<typeof parseHoldings>) => (r.ok ? '' : r.reason)

  it('示例那一份通过，五个字段原样', () => {
    const r = parseHoldings(RAW)
    expect(r.ok).toBe(true)
    if (r.ok) expect(Object.keys(r.doc.data!.page.holdings[0]).sort()).toEqual(['action', 'holding_days', 'name', 'ticker', 'weight_pct'])
  })

  it('外层、data、page、行里多一个键（例如金额），整份拒收', () => {
    expect(refused(mut((x) => (x.amount = 1)))).toContain('白名单')
    expect(refused(mut((x) => (x.data.total_mv = 1)))).toContain('白名单')
    expect(refused(mut((x) => (x.data.page.capital = 1)))).toContain('白名单')
    expect(refused(mut((x) => (x.data.page.holdings[0].market_value = 853492.57)))).toContain('白名单')
    expect(refused(mut((x) => (x.data.view = { page: 'diagnosis_ratio', decision_date: P, digest: 'x', extra: 1 })))).toContain('白名单')
  })

  it('page_raw 和 page 对不上、外层日期和页面日期不一致、代码或占比不合规：拒收', () => {
    expect(refused(mut((x) => (x.data.page_raw = x.data.page_raw.replace('46.2', '46.3'))))).toContain('page_raw')
    expect(refused(mut((x) => (x.as_of = '2026-11-24')))).toContain('日期')
    expect(refused(mut((x) => (x.data.page.holdings[0].ticker = 'EX01')))).not.toBe('')
    expect(refused(mut((x) => (x.data.page.holdings[0].weight_pct = 120)))).not.toBe('')
    expect(refused(mut((x) => (x.data.page.whitelist = 'hr-2')))).not.toBe('')
  })

  it('ok 却没有内容拒收；网关的 missing（只有 status、reason、data）收下并带原因', () => {
    expect(refused(mut((x) => (x.data = null)))).toContain('没有内容')
    const m = parseHoldings(JSON.stringify({ generated_at: 'x', status: 'missing', reason: '持仓比例版还没有生成', data: null }))
    expect(m.ok && m.doc.status).toBe('missing')
    expect(m.ok && m.doc.reason).toBe('持仓比例版还没有生成')
  })

  it('显示状态：没有、缺失、当天、陈旧、日期在未来、手机没有日历', () => {
    const ok = parseHoldings(RAW)
    const doc = ok.ok ? ok.doc : null
    expect(holdingsView(null, phoneAt(NOW_OK)).kind).toBe('missing')
    expect(holdingsView({ status: 'missing', reason: '电脑重启后还没有重新生成', as_of: null, generated_at: null, source: null, data: null }, phoneAt(NOW_OK))).toEqual({ kind: 'missing', reason: '电脑重启后还没有重新生成' })
    expect(holdingsView(doc, phoneAt(NOW_OK)).kind).toBe('ok')
    expect(holdingsView(doc, phoneAt('2026-11-30T10:00:00+08:00')).kind).toBe('stale')
    expect(holdingsView(doc, phoneAt('2026-11-20T10:00:00+08:00')).kind).toBe('unknown')
    expect(holdingsView(doc, { ok: false, reason: '手机上没有交易日历' }).kind).toBe('unknown')
  })
})

// ============================================================================ 页面
describe('候选页', () => {
  it('顶部是固定声明；每只按冻结次序列出，合成分旁标"等权占位，未经验证"；点开进个股详情', () => {
    const opened: string[] = []
    render(<Candidates {...props(OK)} onOpen={(t) => opened.push(t)} />)
    const cands = screen.getAllByTestId('candidate')
    expect(cands).toHaveLength(10)
    expect(before(screen.getByTestId('fixed-statement'), cands[0])).toBe(true)
    // 设计第二轮：紧凑列表，一行是名次、名称、代码、合成分；"未经验证"只在页头的 ⓘ 弹层里说一次；理由在个股详情里
    expect(cands[0].textContent).toContain('1示例50')
    expect(cands[0].textContent).toContain('001950.SZ')
    expect(cands[0].textContent).toContain('合成分 72.5')
    expect(screen.getByTestId('candidates').textContent).not.toContain('未经验证')
    fireEvent.click(screen.getByTestId('candidates-info'))
    expect(screen.getByTestId('candidates-info-sheet').textContent).toContain('未经验证')
    fireEvent.click(screen.getByTestId('sheet-ok'))
    fireEvent.click(cands[2])
    expect(opened).toEqual(['605852.SH'])
  })

  it('目录里没有这只的详情文件：不能点，写明没有', () => {
    const b = patchFile(OK, `${P}/research/stocks.json`, (d) => {
      const x = d.data as { stocks: { ticker: string }[] }
      x.stocks = x.stocks.filter((s) => s.ticker !== '001953.SZ')
    })
    render(<Candidates {...props(b)} onOpen={() => undefined} />)
    const c = screen.getAllByTestId('candidate')[3]
    expect(c.tagName).not.toBe('BUTTON')
    // 设计第二轮：没有详情文件的行不能点、没有 ›，也不画四维小条（不再写一句"没有个股详情文件"）
    expect(c.dataset.detail).toBe('0')
    expect(c.querySelector('[data-icon-name="chevron-right"]')).toBeNull()
    expect(c.querySelector('[data-testid="mini-bars"]')).toBeNull()
    const other = screen.getAllByTestId('candidate')[2]
    expect([other.tagName, other.dataset.detail, other.querySelector('[data-icon-name="chevron-right"]') !== null]).toEqual(['BUTTON', '1', true])
  })

  it('文件缺失写原因；快照陈旧时带陈旧条', () => {
    render(<Candidates {...props(withFile(OK, `${P}/research/candidates.json`, null))} onOpen={() => undefined} />)
    expect(screen.getByTestId('candidates').dataset.view).toBe('missing')
    cleanup()
    render(<Candidates {...props(EXAMPLE.STALE, '2026-11-24T10:00:00+08:00')} onOpen={() => undefined} />)
    expect(screen.getByTestId('stale-bar')).toBeTruthy()
  })
})

describe('个股详情', () => {
  const show = (b: Bundle, t: string) => render(<StockDetail {...props(b)} ticker={t} onBack={() => undefined} />)

  it('顺序：固定声明 → 为什么在名单上 → 四维拆解 → 什么能证明这是错的；合成分标"等权占位，未经验证"', () => {
    show(OK, '001950.SZ')
    const text = screen.getByTestId('stock-detail').textContent!
    expect(before(screen.getByTestId('fixed-statement'), screen.getByTestId('on-list'))).toBe(true)
    // 设计第二轮：三节的标题不带编号，"四维拆解"改叫"评分拆解"
    expect(text.indexOf('为什么在名单上')).toBeGreaterThan(-1)
    expect(text.indexOf('为什么在名单上')).toBeLessThan(text.indexOf('评分拆解'))
    expect(text.indexOf('评分拆解')).toBeLessThan(text.indexOf('什么能证明这是错的'))
    expect(text).not.toMatch(/[一二三]、/)
    // "未经验证"在个股详情只出现一次（合成分旁的标签）；后端原话"等权占位"不上屏；名单卡上不再重复写合成分
    expect(screen.getByTestId('eqw-tag').textContent).toBe('未经验证')
    expect(text.split('未经验证').length - 1).toBe(1)
    expect(text).not.toContain('等权占位')
    expect(screen.queryByTestId('list-composite')).toBeNull()
    // 名单卡上的理由过了显示替换（规格 4.14.3）
    expect(screen.getByTestId('on-list').textContent).toContain('四项评分合起来排在前面')
    expect(screen.getByTestId('on-list').textContent).not.toContain('由字段拼出')
    expect(screen.getAllByTestId('pillar')).toHaveLength(4)
  })

  it('覆盖率不足的一维不给分并写原因；否决"无法核查"单列，不算未命中', () => {
    show(OK, '001950.SZ')
    const thin = screen.getAllByTestId('pillar').find((x) => x.textContent!.includes('消息事件'))!
    expect(thin.textContent).toContain('不给分')
    expect(thin.textContent).toContain('可用的子项不到一半')
    expect(screen.getByTestId('veto-unknown').textContent).toContain('大股东减持')
    expect(screen.getByTestId('layer-stock').textContent).toContain('数据不足的维度：消息事件')
  })

  it('三层都有字：系统层两句、个股层逐项写"无"或内容、价位层为空时写原因', () => {
    show(OK, '605852.SH')
    expect(screen.getByTestId('layer-system').textContent).toContain('选出这份名单的模型尚未通过前瞻检验')
    const stock = screen.getByTestId('layer-stock').textContent!
    expect(stock).toContain('否决规则命中：无')
    expect(stock).toContain('风险标记：无')
    expect(stock).toContain('大脑标记：无')
    // 设计第二轮：价位层没有内容时不出现；电脑写的原因在页脚的"电脑上的原话"弹层里
    expect(screen.queryByTestId('layer-price')).toBeNull()
    fireEvent.click(screen.getByTestId('stock-raw'))
    expect(screen.getByTestId('stock-raw-sheet').textContent).toContain('价位层只在持仓诊断里有')
  })

  it('不在研究池：没有四维，写原因；个股层的否决写"给不出"', () => {
    show(OK, '301851.SZ')
    // 设计第二轮：页面上写人话，电脑写的原因在"电脑上的原话"弹层里
    expect(screen.getByTestId('pillars-missing').textContent).toContain('这只票今天没有评分拆解')
    expect(screen.queryByTestId('pillars')).toBeNull()
    expect(screen.getByTestId('layer-stock').textContent).toContain('否决规则：这一版给不出')
    expect(screen.getByTestId('layer-stock').textContent).toContain('没有评分拆解，给不出')
    fireEvent.click(screen.getByTestId('stock-raw'))
    const raw = screen.getByTestId('stock-raw-sheet').textContent!
    expect(raw).toContain('这只票不在今天的研究池，四维评分不计算')
    expect(raw).toContain('没有当日评分，否决命中和无法核查项给不出')
  })

  it('那天没有评分文件：写明最近一份是哪天、不拿它顶替', () => {
    const b = makeBundle({ D: P, gen: '2026-11-26T03:31:40+08:00', updatedAt: '2026-11-26T02:12:00+08:00', pillarsFile: false })
    show(b, '001950.SZ')
    expect(screen.getByTestId('pillars-missing').textContent).toContain('这只票今天没有评分拆解')
    expect(screen.queryByTestId('pillars')).toBeNull()
    fireEvent.click(screen.getByTestId('stock-raw'))
    expect(screen.getByTestId('stock-raw-sheet').textContent).toContain('没有四维评分文件。最近一份是 2026-11-20，不拿它顶替')
  })

  it('大脑标记的票：个股层列出大脑的备注', () => {
    show(OK, '001941.SZ')
    expect(screen.getByTestId('layer-stock').textContent).toContain('大脑标记：留意风险：示例大脑备注')
  })

  it('文件不在、结构不对：按缺失、失败显示，不白屏', () => {
    show(OK, 'EX99')
    expect(screen.getByTestId('stock-detail').dataset.view).toBe('missing')
    cleanup()
    const b = patchFile(OK, `${P}/research/stock_605852_sh.json`, (d) => {
      ;(d.data as any).pillars.dims.price.drivers[0].subscore = 7
    })
    show(b, '605852.SH')
    expect(screen.getByTestId('stock-detail').dataset.view).toBe('failed')
    // 设计第二轮：电脑写的原因收进弹层
    fireEvent.click(screen.getByTestId('error-raw'))
    expect(screen.getByTestId('error-raw-sheet').textContent).toContain('subscore')
  })

  it('没有禁用词，没有金额', () => {
    for (const t of ['001950.SZ', '301851.SZ', '001941.SZ']) {
      cleanup()
      show(OK, t)
      const text = screen.getByTestId('stock-detail').textContent!
      expect([t, findForbidden(text), findAmounts(text)]).toEqual([t, [], []])
    }
  })
})

describe('记分牌', () => {
  it('顶部固定声明；只有常数；档位、前瞻数、试验次数空着并写原因，不写 0', () => {
    render(<Scoreboard {...props(OK)} />)
    const rows = screen.getAllByTestId('score-row')
    expect(rows.map((r) => r.textContent!.slice(0, 5))).toEqual(['ENS20', 'ENS63'])
    expect(before(screen.getByTestId('fixed-statement'), rows[0])).toBe(true)
    // 设计第二轮：三个空字段合成一句；电脑写的三条原因在"还有 N 个对象……"那一行点开的弹层里
    expect(screen.getAllByTestId('score-empty')).toHaveLength(2)
    expect(screen.getAllByTestId('score-empty')[0].textContent).toBe('首个看点之前没有前瞻数。')
    expect(screen.queryByTestId('score-values')).toBeNull()
    fireEvent.click(screen.getByTestId('not-available-row'))
    const raw = screen.getByTestId('not-available-row-sheet').textContent!
    expect(raw).toContain('档位由判定报告给出')
    expect(raw).toContain('前瞻数不显示')
    expect(raw).toContain('未计算')
    expect(rows[0].textContent).toContain('0.114')
    expect(rows[0].textContent).not.toMatch(/档位\s*0|前瞻数\s*0|试验次数\s*0/)
  })

  it('没有机器可读来源的对象逐个列出原因', () => {
    render(<Scoreboard {...props(OK)} />)
    expect(screen.getByTestId('not-available').textContent).toContain('还有 4 个对象没有可读的结论')
    fireEvent.click(screen.getByTestId('not-available-row'))
    const na = screen.getByTestId('not-available-row-sheet').textContent!
    for (const o of ['相对 Ridge 的增益', '退出规则 X1 对 X0', '四维合成', '态势 v4']) expect(na).toContain(o)
    expect(na).toContain('没有机器可读的来源')
  })

  it('没有禁用词；文件缺失按缺失显示；手机算出过期时标陈旧', () => {
    render(<Scoreboard {...props(OK)} />)
    expect(findForbidden(screen.getByTestId('scoreboard').textContent!)).toEqual([])
    cleanup()
    render(<Scoreboard {...props(withFile(OK, `${P}/judge/scoreboard.json`, null))} />)
    expect(screen.getByTestId('scoreboard').dataset.view).toBe('missing')
    cleanup()
    render(<Scoreboard {...props(OK, '2026-12-03T10:00:00+08:00', OFFLINE)} />)
    expect(screen.getByTestId('scoreboard').dataset.view).toBe('stale')
  })
})

describe('系统承诺对账', () => {
  it('最近 20 个交易日每天一格；六种格子都用图标加文字；汇总按时 N / 20', () => {
    render(<Reconcile {...props(OK)} />)
    const cells = screen.getAllByTestId('cell')
    expect(cells).toHaveLength(20)
    const kinds = new Set(cells.map((c) => c.dataset.cell))
    expect([...kinds].sort()).toEqual(['补跑', '按时', '晚到', '失败', '未知', '未运行'].sort())
    for (const c of cells) {
      const glyph = c.querySelector('[aria-hidden]')!.textContent!.trim()
      // 设计第二轮：状态名不写在格子里，在读屏标签和图例里
      expect([c.dataset.cell, glyph.length > 0, c.getAttribute('aria-label')!.endsWith(`，${c.dataset.cell}`)]).toEqual([c.dataset.cell, true, true])
    }
    // 六种格子的图形互不相同：不靠颜色区分
    const glyphs = new Map(cells.map((c) => [c.dataset.cell, c.querySelector('[aria-hidden]')!.textContent!.trim()]))
    expect(new Set(glyphs.values()).size).toBe(6)
    expect(screen.getByTestId('on-time').textContent).toBe('13 / 20天按时')
    for (const k of kinds) expect(screen.getByTestId('cell-counts').textContent).toContain(k)
    expect(screen.getByTestId('cell-counts').textContent).toContain('未运行 1')
  })

  it('不用红绿：页面上任何元素的类名里都没有红绿色', () => {
    render(<Reconcile {...props(OK)} />)
    for (const el of Array.from(screen.getByTestId('reconcile').querySelectorAll('*'))) expect(RED_GREEN.test(el.getAttribute('class') ?? '')).toBe(false)
    // 格子和计数里没有"关机"：运行记录里没有这一天，说明不了是不是关机
    expect(screen.getByTestId('cells').textContent).not.toContain('关机')
    expect(screen.getByTestId('cell-counts').textContent).not.toContain('关机')
  })

  it('账本链不可信时冻结情况为空：写"没有给出"，不写 0', () => {
    const b = patchFile(OK, `${P}/judge/reconcile_system.json`, (d) => {
      const x = d.data as { days: Record<string, unknown>[]; frozen_note: string | null }
      for (const day of x.days) day.frozen_ok = day.frozen_sections = day.frozen_backfilled = null
      x.frozen_note = '账本链读不了或校验没有通过，冻结情况没有给出'
    })
    render(<Reconcile {...props(b)} />)
    const rows = screen.getByTestId('cell-rows').textContent!
    // 设计第二轮：定稿情况没有给出时这半句不出现（不写 0）；电脑写的说明在"电脑上的原话"弹层里
    expect(rows).not.toMatch(/(冻结|定稿) 0/)
    expect(rows).not.toContain('定稿')
    fireEvent.click(screen.getByTestId('raw-words'))
    expect(screen.getByTestId('raw-words-sheet').textContent).toContain('账本链读不了或校验没有通过，冻结情况没有给出')
  })
})

describe('复盘', () => {
  it('缺失：如实写原因，不编内容（C14 起用缺失的快照核对；示例快照里是合成的 rv-1）', () => {
    const why = `没有 ${P} 的复盘产物：盘后复盘的公开部分这一天没有生成`
    const b = withFile(OK, `${P}/research/review.json`, JSON.stringify(env('missing', null, P, '2026-11-26T03:31:40+08:00', null, why)))
    render(<Review {...props(b)} />)
    expect(screen.getByTestId('review').dataset.view).toBe('missing')
    expect(screen.queryByTestId('rv-h1')).toBeNull()
    // 设计第二轮：电脑写的原因收进弹层；页面上不编内容
    fireEvent.click(screen.getByTestId('error-raw'))
    expect(screen.getByTestId('error-raw-sheet').textContent).toContain(why)
  })
})

describe('我的持仓（比例版）页', () => {
  const RAW = exampleHoldings(P, '2026-11-26T03:31:40+08:00')
  const doc = (() => {
    const r = parseHoldings(RAW)
    return r.ok ? r.doc : null
  })()

  it('只有五列：名称、代码、占比、持有天数、诊断动作；没有任何金额，也没有给金额留的位置', () => {
    render(<Holdings secure="ok" doc={doc} view={holdingsView(doc, phoneAt(NOW_OK))} />)
    // 设计第二轮：五样合成一张表，表头只有"名称、占比"两栏，代码、持有天数、诊断动作在每行的第二、三行里。
    // 仍然只有这五样：每行恰好这五个有编号的内容，没有任何金额的位置
    const heads = Array.from(screen.getByTestId('holdings-head').children).map((x) => x.textContent)
    expect(heads).toEqual(['名称', '占比'])
    for (const row of screen.getAllByTestId('holding-row')) {
      const ids = Array.from(row.querySelectorAll('[data-testid]')).map((x) => x.getAttribute('data-testid')).filter((x) => x !== 'swatch' && x !== 'swatch-none' && x !== 'example-tag')
      expect(ids.sort()).toEqual(['holding-action', 'holding-code', 'holding-days', 'holding-name', 'holding-weight'])
    }
    expect(screen.getByTestId('holdings').querySelector('[data-testid^="amount"], [data-testid="amounts-eye"], [data-testid^="pnl-total"]')).toBeNull()
    expect(screen.getAllByTestId('holding-row')).toHaveLength(3)
    const t = screen.getByTestId('holdings').textContent!
    expect(findAmounts(t)).toEqual([])
    expect(t).not.toMatch(/金额|盈亏|股数|成本|市值|本金/)
    expect(t).toContain('46.2%')
    expect(t).toContain('31 天')
  })

  it('没有过解锁门：什么都不画', () => {
    render(<Holdings secure="pending" doc={doc} view={holdingsView(doc, phoneAt(NOW_OK))} />)
    expect(screen.queryByTestId('holdings-table')).toBeNull()
    expect(screen.getByTestId('holdings').textContent).not.toContain('示例甲')
  })

  it('电脑上没有（重启后还没生成）：按缺失写原因；陈旧时带陈旧条；取不到新一份时写说明', () => {
    const missing = { status: 'missing' as const, reason: '持仓比例版还没有生成：任务没有跑成，或电脑重启后还没有重新生成', as_of: null, generated_at: null, source: null, data: null }
    render(<Holdings secure="ok" doc={missing} view={holdingsView(missing, phoneAt(NOW_OK))} />)
    expect(screen.getByTestId('holdings').dataset.view).toBe('missing')
    fireEvent.click(screen.getByTestId('error-raw'))
    expect(screen.getByTestId('error-raw-sheet').textContent).toContain('电脑重启后还没有重新生成')
    cleanup()
    // 设计第二轮：一页只画最重的一条横幅。陈旧比"这次没取到新的"重，所以画陈旧；那句说明在"电脑上的原话"弹层里
    render(<Holdings secure="ok" doc={doc} view={holdingsView(doc, phoneAt('2026-11-30T10:00:00+08:00'))} note="这次没有取到持仓比例版" />)
    expect(screen.getByTestId('stale-bar')).toBeTruthy()
    expect(screen.queryByTestId('holdings-note')).toBeNull()
    fireEvent.click(screen.getByTestId('raw-words'))
    expect(screen.getByTestId('raw-words-sheet').textContent).toContain('这次没有取到持仓比例版')
    cleanup()
    // 不陈旧时，这一条自己就是横幅
    render(<Holdings secure="ok" doc={doc} view={holdingsView(doc, phoneAt(NOW_OK))} note="这次没有取到持仓比例版" />)
    expect(screen.getByTestId('holdings-note').textContent).toContain('这次没有取到')
  })
})

describe('新页面的源文件：不用红绿；个人层的划分', () => {
  it('类名里没有红、绿、涨跌色', () => {
    const root = join(__dirname, '..', 'src')
    for (const f of ['Candidates.tsx', 'StockDetail.tsx', 'Scoreboard.tsx', 'Reconcile.tsx', 'Review.tsx', 'Holdings.tsx']) {
      expect([f, RED_GREEN.test(readFileSync(join(root, 'pages', f), 'utf8'))]).toEqual([f, false])
    }
  })

  it('我的持仓是个人层；对账不是；决策日志是', () => {
    expect(isSensitive('ledger', 'holdings', false)).toBe(true)
    expect(isSensitive('decisions', 'paper', false, 'reconcile')).toBe(false)
    expect(isSensitive('decisions', 'paper', false, 'log')).toBe(true)
    expect(isSensitive('judge', 'paper', false)).toBe(false)
  })
})

// ============================================================================ 会话：持仓比例版的同步和缓存
describe('会话：持仓比例版另取、另存、同样 24 小时', () => {
  let now: Date
  let gw: FakeGateway
  let plat: ReturnType<typeof memoryPlatform>
  let hook: Transport
  const clock = () => now
  beforeEach(async () => {
    now = new Date(NOW_OK)
    gw = await fakeGateway(OK, clock)
    hook = gw.transport
    plat = memoryPlatform((r) => hook(r), () => now.getTime())
  })
  async function paired() {
    const s = new Session(plat, { base: '', clock })
    await s.boot()
    expect((await s.pairWith(gw.code, '测试机')).ok).toBe(true)
    await s.syncNow()
    return s
  }

  it('同步成功之后取一次，原文原样加密落地', async () => {
    const s = await paired()
    expect(gw.requests.some((r) => r.path === '/m/v1/me/holdings_ratio.json')).toBe(true)
    expect(plat.store.names()).toContain('holdings')
    expect(s.state.holdings!.raw).toBe(gw.holdings.raw)
    const stored = await plat.store.get('holdings')
    expect(stored.kind === 'found' && JSON.parse(stored.data).raw).toBe(gw.holdings.raw)
  })

  it('响应头的哈希对不上：不落地、不换上，写明原因', async () => {
    gw.holdings.badHash = true
    const s = await paired()
    expect(plat.store.names()).not.toContain('holdings')
    expect(s.state.holdings).toBeNull()
    expect(s.state.holdingsNote).toContain('哈希')
  })

  it('多了白名单之外的字段：不落地（金额进不了手机存储）', async () => {
    const x = JSON.parse(gw.holdings.raw!)
    x.data.page.holdings[0].market_value = 853492.57
    gw.holdings.raw = JSON.stringify(x)
    const s = await paired()
    expect(plat.store.names()).not.toContain('holdings')
    expect(s.state.holdingsNote).toContain('白名单')
  })

  it('成员（403）：写明只给站长，不算出错；快照照常', async () => {
    gw.holdings.status = 403
    const s = await paired()
    expect(s.state.holdingsNote).toContain('只给站长')
    expect(s.state.bundle.latestRaw).not.toBeNull()
  })

  it('电脑上没有：收下 missing（没有个人内容），页面写原因', async () => {
    gw.holdings.raw = null
    const s = await paired()
    const r = parseHoldings(s.state.holdings!.raw)
    expect(r.ok && r.doc.status).toBe('missing')
  })

  it('过了 24 小时：checkCache 清掉内存里的和落地的；冷启动时读回没过期的那份', async () => {
    let s = await paired()
    // 冷启动读回
    s = new Session(plat, { base: '', clock })
    await s.boot()
    expect(s.state.holdings).not.toBeNull()
    now = new Date(now.getTime() + CACHE_TTL_MS + 60_000)
    expect(s.holdingsOverAge()).toBe(true)
    await s.checkCache()
    expect(s.state.holdings).toBeNull()
    expect(plat.store.names()).not.toContain('holdings')
  })

  it('落地的那份读不懂或核对不过：冷启动时删掉', async () => {
    await paired()
    await plat.store.put('holdings', JSON.stringify({ v: 1, fetched_at: '2026-11-25T19:00:00Z', raw: '{"status":"ok","data":{"page":{"x":1}}}' }))
    const s = new Session(plat, { base: '', clock })
    await s.boot()
    expect(s.state.holdings).toBeNull()
    expect(plat.store.names()).not.toContain('holdings')
  })

  it('取的过程中被吊销：不落地、不换上；吊销之后存储全空', async () => {
    const s = await paired()
    await plat.store.remove('holdings')
    const orig = hook
    hook = async (r) => {
      const res = await orig(r)
      if (r.url === '/m/v1/me/holdings_ratio.json') await s.revoke()
      return res
    }
    // 吊销之后连"先写下去再删掉"都不该有：一次也不往存储里写
    const put = plat.store.put.bind(plat.store)
    let putsAfter = 0
    plat.store.put = async (name, data) => {
      if (name === 'holdings') putsAfter += 1
      await put(name, data)
    }
    await s.syncHoldings()
    expect(s.state.holdings).toBeNull()
    expect(plat.store.names()).toEqual([])
    expect(putsAfter).toBe(0)
  })

  it('写盘的那一下被吊销：刚写下去的再删掉，不换上', async () => {
    const s = await paired()
    const put = plat.store.put.bind(plat.store)
    plat.store.put = async (name, data) => {
      if (name === 'holdings') await s.revoke()
      await put(name, data)
    }
    await s.syncHoldings()
    expect(s.state.holdings).toBeNull()
    expect(plat.store.names()).toEqual([])
  })
})
