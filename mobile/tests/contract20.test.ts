import { execFileSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'
import { findViolation } from '../src/contract/privacy'
import type { PaperSummary, ScoreRow, StockDoc } from '../src/contract/types'
import { paperSeriesOf, rowProgressOf, stockPricesOf, tdOf, vPaperSeries, vPaperSummary, vScoreProgress, vScoreboard, vStockDoc, vStockPrices } from '../src/contract/validate'
import { parseDoc } from '../src/data/snapshot'
import { APP_TIMEOUT } from './timeouts'

// 设计第二轮 · 批次 2.2 · 2.0：契约校验三处（规格 5.8；主控裁定 D23）。预登记见 docs/design_r2_batch2_2_prereg.md 第 11 节。
// 样例是合成数据：导出分支 112cdb1 的测试自带合成世界导出的图表三块（tests/data/s1_synth/s1_blocks.json 的 _source 写明来源）。

const root = join(__dirname, '..')
const S1 = JSON.parse(readFileSync(join(root, 'tests', 'data', 's1_synth', 's1_blocks.json'), 'utf8'))
const clone = <T>(x: T): T => JSON.parse(JSON.stringify(x)) as T

/** 一份合法的纸面汇总（宿主），可以挂上任意的 series */
function paperHost(series: unknown, note: unknown = S1.paper_short.series_note): Record<string, unknown> {
  const tier = { account_ret: -0.05, control_ret: 0.0027, account_minus_control: -0.0527, account_max_dd: -0.0616, control_max_dd: -0.0012, avg_exposure: 0.5, n_days: 8, n: 8, start: '2026-10-28', end: '2026-11-06' }
  return { tiers: { paper_a: tier, paper_b: tier, paper_c: tier }, tier_note: null, series, series_note: note }
}
function stockHost(prices: unknown, note: unknown = '相对窗口第一天的涨跌幅'): Record<string, unknown> {
  return {
    ticker: '688000.SH',
    name: '示例甲',
    decision_date: '2026-11-06',
    on_lists: [],
    on_lists_note: null,
    evidence_note: null,
    pillars: null,
    pillars_reason: null,
    pillars_source: null,
    wrong_if: { system: [], stock: { veto: null, veto_note: null, thin_pillars: [], risk_flags: [], brain: [] }, price: null, price_note: null, mine_note: null },
    prices,
    prices_note: note,
  }
}
function scoreRow(progress: unknown, note: unknown = S1.scoreboard_rows[0].progress_note): Record<string, unknown> {
  return {
    object: 'ENS20',
    horizon: '20d',
    forward_since: '2026-10-12',
    segment_weeks: 4,
    looks_at_segments: [4, 8, 12, 16],
    look_boundaries: null,
    research_ic: null,
    breakeven_ic: null,
    min_weeks_to_decide: 26,
    tier: null,
    tier_note: null,
    forward: null,
    forward_note: null,
    trials: null,
    trials_note: null,
    progress,
    progress_note: note,
  }
}
const scoreHost = (rows: unknown[]) => ({ prereg: 'x', alpha_one_sided: null, z_downgrade: null, rows, not_available: [], order_note: null })

describe('2.0：合成样例的三块都能通过', () => {
  it('纸面序列（8 天和 300 天抽点的两份）', () => {
    for (const k of ['paper_short', 'paper_long']) {
      expect([k, vPaperSeries(S1[k].series, 'series')]).toEqual([k, null])
      const host = paperHost(S1[k].series)
      expect(vPaperSummary(host, 'data')).toBeNull()
      const got = paperSeriesOf(host as unknown as PaperSummary)
      expect(got.problem).toBeNull()
      expect(got.block).toEqual(S1[k].series)
      expect(got.note).toBe(S1[k].series_note)
    }
    expect(S1.paper_long.series.sampled_every).toBe(2)
    expect(S1.paper_long.series.extra_points).toBe(2)
  })
  it('三只票的涨跌幅（含停牌少点、截至前一天）', () => {
    for (const [t, v] of Object.entries(S1.stocks) as [string, { prices: unknown; prices_note: string }][]) {
      expect([t, vStockPrices(v.prices, 'prices')]).toEqual([t, null])
      const host = stockHost(v.prices, v.prices_note)
      expect(vStockDoc(host, 'data')).toBeNull()
      const got = stockPricesOf(host as unknown as StockDoc)
      expect([t, got.problem, got.block === v.prices, got.note]).toEqual([t, null, true, v.prices_note])
    }
  })
  it('两个对象的记分牌进度', () => {
    for (const r of S1.scoreboard_rows) {
      expect([r.object, vScoreProgress(r.progress, 'progress')]).toEqual([r.object, null])
      const row = scoreRow(r.progress, r.progress_note)
      expect(vScoreboard(scoreHost([row]), 'data')).toBeNull()
      const got = rowProgressOf(row as unknown as ScoreRow)
      expect([got.problem, got.block === r.progress, got.note]).toEqual([null, true, r.progress_note])
    }
  })
})

/** 改坏一处，断言块不收（problem 非空、block 为 null）而宿主照样通过 */
function badSeries(label: string, edit: (s: Record<string, any>) => void) {
  const s = clone(S1.paper_short.series)
  edit(s)
  const host = paperHost(s)
  expect([label, vPaperSummary(host, 'data')]).toEqual([label, null])
  const got = paperSeriesOf(host as unknown as PaperSummary)
  expect([label, got.block, typeof got.problem]).toEqual([label, null, 'string'])
  // 说明照常拿得到：页面显示它
  expect(got.note).toBe(S1.paper_short.series_note)
}
function badPrices(label: string, edit: (p: Record<string, any>) => void) {
  const p = clone((S1.stocks as Record<string, { prices: unknown }>)['688000.SH'].prices) as Record<string, any>
  edit(p)
  const host = stockHost(p)
  expect([label, vStockDoc(host, 'data')]).toEqual([label, null])
  const got = stockPricesOf(host as unknown as StockDoc)
  expect([label, got.block, typeof got.problem]).toEqual([label, null, 'string'])
}
function badProgress(label: string, edit: (p: Record<string, any>) => void) {
  const p = clone(S1.scoreboard_rows[0].progress) as Record<string, any>
  edit(p)
  const row = scoreRow(p)
  expect([label, vScoreboard(scoreHost([row]), 'data')]).toEqual([label, null])
  const got = rowProgressOf(row as unknown as ScoreRow)
  expect([label, got.block, typeof got.problem]).toEqual([label, null, 'string'])
}

describe('2.0：每一条规则各造一个坏样例：块不收，宿主照常', () => {
  it('纸面序列', () => {
    badSeries('dates 不是日期', (s) => (s.dates[2] = '2026/10/30'))
    badSeries('dates 不升序', (s) => ([s.dates[2], s.dates[3]] = [s.dates[3], s.dates[2]]))
    badSeries('dates 有重复', (s) => (s.dates[3] = s.dates[2]))
    badSeries('account 短一个', (s) => s.tiers.paper_a.account.pop())
    badSeries('control 长一个', (s) => s.tiers.paper_b.control.push(1))
    badSeries('回撤长度不等', (s) => s.tiers.paper_a.account_dd_pct.pop())
    badSeries('control_dd_pct 长度不等', (s) => s.tiers.paper_c.control_dd_pct.pop())
    badSeries('full_index 长度不等', (s) => s.tiers.paper_a.full_index.pop())
    badSeries('净值低于 0.01', (s) => (s.tiers.paper_a.account[3] = 0.001))
    badSeries('净值高于 100', (s) => (s.tiers.paper_b.control[3] = 100.5))
    badSeries('满仓指数出界', (s) => (s.tiers.paper_a.full_index[2] = 0))
    badSeries('净值是 NaN', (s) => (s.tiers.paper_a.account[1] = Number.NaN))
    badSeries('净值是文字', (s) => (s.tiers.paper_a.account[1] = '1.01'))
    badSeries('回撤大于 0', (s) => (s.tiers.paper_a.account_dd_pct[1] = 0.5))
    badSeries('回撤低于 −100', (s) => (s.tiers.paper_b.account_dd_pct[1] = -100.5))
    badSeries('n_points 和长度不符', (s) => (s.n_points = 9))
    badSeries('超过 260 个点', (s) => {
      const n = 261
      s.dates = Array.from({ length: n }, (_, i) => new Date(Date.UTC(2025, 0, 1) + i * 86400000).toISOString().slice(0, 10))
      for (const t of Object.values(s.tiers) as Record<string, any>[]) for (const k of Object.keys(t)) if (t[k] !== null) t[k] = Array.from({ length: n }, () => (k.endsWith('dd_pct') ? 0 : 1))
      s.n_points = n
      s.max_points = 1000
    })
    badSeries('多于 max_points', (s) => (s.max_points = 7))
    badSeries('sampled_every 不是整数', (s) => (s.sampled_every = 1.5))
    badSeries('sampled_every 是 0', (s) => (s.sampled_every = 0))
    badSeries('n_days 是负数', (s) => (s.n_days = -1))
    badSeries('tiers 不是对象', (s) => (s.tiers = []))
    badSeries('full_index_name 不是文字', (s) => (s.full_index_name = 3))
    // Judge 2.0 的 P2-2：首尾日期契约里恒为日期，类型写的是 string，校验也要查
    badSeries('start 不是日期', (s) => (s.start = 20261028))
    badSeries('end 是对象', (s) => (s.end = {}))
    badSeries('start 是不像日期的文字', (s) => (s.start = '10-28'))
    badSeries('整块是空对象', (s) => Object.keys(s).forEach((k) => delete s[k]))
  })
  it('个股涨跌幅', () => {
    badPrices('kind 不对', (p) => (p.kind = 'close'))
    badPrices('长度不等', (p) => p.pct.pop())
    badPrices('只有 1 个点', (p) => {
      p.dates = p.dates.slice(0, 1)
      p.pct = p.pct.slice(0, 1)
      p.n_points = 1
    })
    badPrices('多于 60 个点', (p) => {
      p.dates = Array.from({ length: 61 }, (_, i) => new Date(Date.UTC(2026, 0, 1) + i * 86400000).toISOString().slice(0, 10))
      p.pct = Array.from({ length: 61 }, () => 0)
      p.n_points = 61
    })
    badPrices('日期不升序', (p) => ([p.dates[5], p.dates[6]] = [p.dates[6], p.dates[5]]))
    badPrices('涨跌幅低于 −99.99', (p) => (p.pct[3] = -100))
    badPrices('涨跌幅高于 5000', (p) => (p.pct[3] = 5000.01))
    badPrices('涨跌幅是 NaN', (p) => (p.pct[3] = Number.NaN))
    badPrices('n_points 不符', (p) => (p.n_points = 59))
    badPrices('through 不是日期', (p) => (p.through = 'today'))
    badPrices('complete 不是是非值', (p) => (p.complete = 'yes'))
    badPrices('标记段名不认识', (p) => (p.marks[0].sections = ['veto']))
    badPrices('标记段名为空', (p) => (p.marks[0].sections = []))
    badPrices('标记日期不对', (p) => (p.marks[0].date = 'x'))
    badPrices('标记多于 60 个', (p) => (p.marks = Array.from({ length: 61 }, () => ({ date: '2026-11-06', sections: ['premarket'] }))))
    badPrices('window_days 不是整数', (p) => (p.window_days = 60.5))
  })
  it('记分牌进度', () => {
    badProgress('elapsed 不是整数', (p) => (p.elapsed = 4.5))
    badProgress('total 超过 100000', (p) => (p.total = 100001))
    // Judge 2.0 的 P3-18：上面那个其实是被"最后看点不等于 total"拒的；这个只违反期数上限
    badProgress('elapsed 超过 100000（只违反上限）', (p) => (p.elapsed = 100001))
    badProgress('min_periods 是负数', (p) => (p.min_periods = -1))
    badProgress('matured 大于 elapsed', (p) => (p.matured = p.elapsed + 1))
    badProgress('looks 不递增', (p) => ([p.looks[0].at, p.looks[1].at] = [p.looks[1].at, p.looks[0].at]))
    badProgress('looks 最后一个不等于 total', (p) => (p.looks[p.looks.length - 1].at = p.total - 1))
    badProgress('looks 为空', (p) => (p.looks = []))
    badProgress('due 不是日期', (p) => (p.looks[0].due = 'soon'))
    badProgress('k 不是整数', (p) => (p.looks[0].k = 'four'))
    badProgress('next_look 形状不对', (p) => (p.next_look = { k: 4 }))
    badProgress('unit 不是文字', (p) => (p.unit = 5))
  })
})

describe('2.0：null、缺键、说明的处理', () => {
  it('块是 null：不算出错，没有块，说明照常', () => {
    const host = paperHost(null, '还没有纸面对照的结果，净值图暂时不画')
    expect(vPaperSummary(host, 'data')).toBeNull()
    expect(paperSeriesOf(host as unknown as PaperSummary)).toEqual({ block: null, note: '还没有纸面对照的结果，净值图暂时不画', problem: null })
    const sh = stockHost(null, '这只票最近 60 个交易日里有行情的日子不足两天，走势图暂时不画')
    expect(stockPricesOf(sh as unknown as StockDoc)).toEqual({ block: null, note: '这只票最近 60 个交易日里有行情的日子不足两天，走势图暂时不画', problem: null })
    const row = scoreRow(null, '没有读到这个对象的预登记常数，进度条暂时不画')
    expect(rowProgressOf(row as unknown as ScoreRow)).toEqual({ block: null, note: '没有读到这个对象的预登记常数，进度条暂时不画', problem: null })
  })
  it('旧格式（没有这几个键）：宿主照常通过，没有块、没有说明', () => {
    const host = paperHost(undefined, undefined)
    delete host.series
    delete host.series_note
    expect(vPaperSummary(host, 'data')).toBeNull()
    expect(paperSeriesOf(host as unknown as PaperSummary)).toEqual({ block: null, note: null, problem: null })
    const row = scoreRow(undefined, undefined)
    delete row.progress
    delete row.progress_note
    expect(vScoreboard(scoreHost([row]), 'data')).toBeNull()
    expect(rowProgressOf(row as unknown as ScoreRow)).toEqual({ block: null, note: null, problem: null })
  })
  it('说明不是文字：当 null，宿主照常', () => {
    const host = paperHost(S1.paper_short.series, 42)
    expect(vPaperSummary(host, 'data')).toBeNull()
    const got = paperSeriesOf(host as unknown as PaperSummary)
    expect([got.note, got.problem]).toEqual([null, null])
    const row = scoreRow(S1.scoreboard_rows[0].progress, { x: 1 })
    expect(vScoreboard(scoreHost([row]), 'data')).toBeNull()
    expect(rowProgressOf(row as unknown as ScoreRow).note).toBeNull()
  })
  it('块坏了也不拖垮宿主：走读快照的正常路径（parseDoc），data 照常', () => {
    const s = clone(S1.paper_short.series)
    s.tiers.paper_a.account.pop()
    const env = { as_of: '2026-11-06', expected_as_of: '2026-11-06', generated_at: '2026-11-06T18:00:00Z', status: 'ok', reason: null, source: 'file', labels: [], notes: [], data: paperHost(s) }
    const doc = parseDoc<PaperSummary>(JSON.stringify(env), vPaperSummary)!
    expect(doc.env.status).toBe('ok')
    expect(doc.env.data).not.toBeNull()
    expect(paperSeriesOf(doc.env.data!).block).toBeNull()
  })
})

describe('2.0：隐私闸和改动范围', () => {
  it('合成样例的三块直接过客户端的金额样式检查（findViolation）；客户端读快照的路径（parseDoc）本身不过这道检查，这里只是对样例数据的核对', () => {
    expect(findViolation(S1.paper_short)).toBeNull()
    expect(findViolation(S1.paper_long)).toBeNull()
    expect(findViolation(S1.stocks)).toBeNull()
    expect(findViolation(S1.scoreboard_rows)).toBeNull()
  })

  /** git 调不起来就让测试失败，不算通过（Judge 2.0 的 P3-19） */
  const git = (args: string[]) => execFileSync('git', args, { cwd: root, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] })
  // 基准提交写死：2540a70 是 2.0 开工前设计分支的最后一个提交，c78aa62 是合入的客户端版本。先断言它们都在当前历史里
  const BASE = '2540a70'
  const CLIENT = 'c78aa62'

  it('contract/ 下相对基准只有 types.ts、validate.ts 动过；已提交的、工作区改动、没 git add 的新文件都算', { timeout: APP_TIMEOUT }, () => {
    git(['merge-base', '--is-ancestor', BASE, 'HEAD'])
    git(['merge-base', '--is-ancestor', CLIENT, 'HEAD'])
    const ALLOWED = ['mobile/src/contract/types.ts', 'mobile/src/contract/validate.ts']
    const committed = git(['diff', '--name-only', BASE, '--', 'src/contract']).split('\n').filter(Boolean)
    expect(committed.filter((f) => !ALLOWED.includes(f))).toEqual([])
    // 工作区：没 git add 的新文件（??）一个都不许有；改动只许落在这两个文件上
    const status = git(['status', '--porcelain', '--', 'src/contract']).split('\n').filter(Boolean)
    expect(status.filter((l) => l.startsWith('??'))).toEqual([])
    expect(status.map((l) => l.slice(3)).filter((f) => !ALLOWED.includes(f))).toEqual([])
  })

  it('两个文件里原有的部分和客户端 c78aa62 一字不差（Judge 2.0 的 P2-1）：validate.ts 去掉已知新增的几处就是原文；types.ts 相对原文只有新增、没有删除', () => {
    const lf = (t: string) => t.replace(/\r\n/g, '\n')
    const orig = lf(git(['show', `${CLIENT}:./src/contract/validate.ts`]))
    let now = lf(readFileSync(join(root, 'src', 'contract', 'validate.ts'), 'utf8'))
    // 1. 开头新加的类型引用
    const head = "import type { PaperSeries, PaperSummary, ScoreProgress, ScoreRow, StockDoc, StockPrices } from './types'\n\n"
    expect(now.startsWith(head)).toBe(true)
    now = now.slice(head.length)
    // 2. 纸面宿主那一行：换回原来的一行
    const paperNew =
      '// 图表序列 series、series_note（导出 S1；批次 2.2 的 2.0、主控 D23）：宿主这里任何值都收，块自己的校验在下面的 vPaperSeries。\n' +
      '// 块坏了只当没有数据（paperSeriesOf 返回 null），宿主文件照常显示\n' +
      'export const vPaperSummary = obj({ tiers: dict(paperTier), tier_note: nullable(str), series: optional(anyValue), series_note: optional(anyValue) })\n'
    expect(now.split(paperNew).length).toBe(2)
    now = now.replace(paperNew, 'export const vPaperSummary = obj({ tiers: dict(paperTier), tier_note: nullable(str) })\n')
    // 3. 记分牌一行里新加的两个键和注释
    const rowNew =
      '      // 前瞻进度（导出 S1；2.0、D23）：宿主任何值都收，块校验在 vScoreProgress，坏了只当没有数据\n' +
      '      progress: optional(anyValue),\n' +
      '      progress_note: optional(anyValue),\n'
    expect(now.split(rowNew).length).toBe(2)
    now = now.replace(rowNew, '')
    // 3b. 纸面档位里的 full_hs300_ret（主控 D25 批准的已知新增）
    const tierNew =
      '  // 满仓沪深 300 的区间收益（主控 D25）：可以没有、可以是 null；是数时 −0.99 到 99（和序列块里满仓指数净值 0.01 到 100 对应）。between 定义在后面，这里内联\n' +
      "  full_hs300_ret: optional(nullable((x, p) => (typeof x === 'number' && Number.isFinite(x) && x >= -0.99 && x <= 99 ? null : `${p} 不是 −0.99 到 99 之间的数`))),\n"
    expect(now.split(tierNew).length).toBe(2)
    now = now.replace(tierNew, '')
    // 4. 末尾"图表三块"一整段
    const cut = now.indexOf('\n// ============================================================================ 图表三块')
    expect(cut).toBeGreaterThan(0)
    now = now.slice(0, cut)
    expect(now).toBe(orig)
    // types.ts：只有新增，没有删除
    const [added, deleted] = git(['diff', '--numstat', CLIENT, '--', 'src/contract/types.ts']).trim().split('\t')
    expect(Number(added)).toBeGreaterThan(0)
    expect(deleted).toBe('0')
  })
})

describe('主控 D25：纸面档位的 full_hs300_ret（宿主校验）', () => {
  const tiers = () => clone(S1.paper_short.tiers) as Record<string, Record<string, unknown>>
  const check = (t: Record<string, Record<string, unknown>>) => vPaperSummary({ tiers: t, tier_note: null }, 'data')
  it('合成导出的 tiers 原样通过；没有这个键（旧文件）、是 null 都通过', () => {
    expect(check(tiers())).toBeNull()
    const old = tiers()
    for (const k of Object.keys(old)) delete old[k].full_hs300_ret
    expect(check(old)).toBeNull()
    const nul = tiers()
    nul.paper_a.full_hs300_ret = null
    expect(check(nul)).toBeNull()
    const edge = tiers()
    edge.paper_a.full_hs300_ret = -0.99
    edge.paper_b.full_hs300_ret = 99
    expect(check(edge)).toBeNull()
  })
  it.each([
    ['是文字', '1%'],
    ['是 NaN', Number.NaN],
    ['是 Infinity', Number.POSITIVE_INFINITY],
    ['小于 −0.99', -1],
    ['大于 99', 100],
  ] as [string, unknown][])('坏样例：%s，整份文件不收', (_, v) => {
    const t = tiers()
    t.paper_b.full_hs300_ret = v
    expect(check(t)).toMatch(/full_hs300_ret/)
  })
})

describe('主控 D26：序列块自带的交易日序号 td（不合规只丢 td，块照收）', () => {
  // 预登记 28：样例换成 S1 定稿导出后自带 td；这一组要从“没有 td”出发，先去掉
  const series = () => { const s = clone(S1.paper_short.series) as Record<string, unknown> & { dates: string[] }; delete s.td; return s }
  const prices = () => { const p = clone((S1.stocks as Record<string, { prices: Record<string, unknown> & { dates: string[] } }>)['688000.SH'].prices); delete p.td; return p }
  // 合成样例里本来没有 td（导出还没出新版），这里手工加：短样例 8 个交易日连续，td 就是 0..7
  const goodTd = (n: number) => Array.from({ length: n }, (_, i) => i)
  it('合规的 td 原样保留（纸面、个股都是）；tdOf 认得合规的', () => {
    const s = series()
    s.td = [0, 1, 2, 3, 4, 5, 6, 8]
    const got = paperSeriesOf(paperHost(s) as unknown as PaperSummary)
    expect(got.problem).toBeNull()
    expect(got.block!.td).toEqual([0, 1, 2, 3, 4, 5, 6, 8])
    const p = prices()
    p.td = goodTd(p.dates.length)
    expect(stockPricesOf(stockHost(p) as unknown as StockDoc).block!.td).toEqual(goodTd(p.dates.length))
    expect(tdOf([0, 2, 5], 3)).toEqual([0, 2, 5])
    expect(tdOf([0, 2, 100000], 3)).toEqual([0, 2, 100000])
  })
  it('没有 td：块里也没有', () => {
    expect(paperSeriesOf(paperHost(series()) as unknown as PaperSummary).block!.td).toBeUndefined()
  })
  const BAD: [string, (n: number) => unknown][] = [
    ['长度不等（少一个）', (n) => goodTd(n - 1)],
    // P3-32：多一个。去掉长度检查后，少一个的样例仍会因为读到 undefined 被拒，多一个的才会被误收
    ['长度不等（多一个）', (n) => goodTd(n + 1)],
    // P3-31：最后一项超过 100000
    ['最后一项超过 100000', (n) => [...goodTd(n - 1), 100001]],
    ['不从 0 开始', (n) => goodTd(n).map((v) => v + 1)],
    ['不严格递增（有相等的）', (n) => goodTd(n).map((v, i) => (i === 2 ? 1 : v))],
    ['有小数', (n) => goodTd(n).map((v, i) => (i === 3 ? 2.5 : v))],
    ['有负数', (n) => goodTd(n).map((v, i) => (i === 1 ? -1 : v))],
    ['不是数组', () => '0,1,2'],
  ]
  it.each(BAD)('坏样例：%s，只丢 td，块照收、没有 problem（纸面和个股）', (_, make) => {
    const s = series()
    s.td = make(s.dates.length)
    const got = paperSeriesOf(paperHost(s) as unknown as PaperSummary)
    expect(got.problem).toBeNull()
    expect(got.block).not.toBeNull()
    expect('td' in got.block!).toBe(false)
    expect(got.block!.dates).toEqual(s.dates)
    const p = prices()
    p.td = make(p.dates.length)
    const gp = stockPricesOf(stockHost(p) as unknown as StockDoc)
    expect(gp.problem).toBeNull()
    expect('td' in gp.block!).toBe(false)
  })
})
