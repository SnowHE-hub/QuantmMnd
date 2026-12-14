import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { SecureState } from '../src/native/privacyScreen'

// C14 复盘页（后端预登记 C14_review_page.md 第 5 节；D1 事后改动 31）。全部是合成的示例数据（指数名"示例指数甲"、组名"示例××"）
// 和后端测试世界生成的合成契约向量（tests/vectors/c14_*.json）。
const secure = vi.hoisted(() => ({ calls: [] as boolean[], state: 'ok' as SecureState }))
vi.mock('../src/native/privacyScreen', () => ({
  useSecureScreen: (sensitive: boolean): SecureState => {
    secure.calls.push(sensitive)
    return sensitive ? secure.state : 'ok'
  },
}))

import App from '../src/App'
import { ExampleMode } from '../src/components/stock'
import { R_FORMAL_EMPTY, REVIEW_NOTE, nonTradingHead, parseAttribution, signedPct, vReview, type AttrDoc } from '../src/data/review'
import type { Bundle } from '../src/data/snapshot'
import { EXAMPLE } from '../src/fixtures'
import { exampleAttribution, exampleReview } from '../src/fixtures/b5'
import { env, withFile, type J } from '../src/fixtures/build'
import { Review } from '../src/pages/Review'
import { NOW_OK, ONLINE, P, ZONE, clockOf, findAmounts, findForbidden, pickScenario } from './helpers'
import { APP_TIMEOUT } from './timeouts'

const root = join(__dirname, '..')
const OK = EXAMPLE.OK
const GEN = '2026-11-26T03:31:40+08:00'
const settle = () => act(async () => undefined)
const props = (b: Bundle, now = NOW_OK) => ({ bundle: b, clock: clockOf(b, now), sync: ONLINE, localZone: ZONE })
/** 示例快照，把复盘的 data 换成 f 改过的那一份 */
const withReview = (f: (d: any) => void, status = 'ok'): Bundle => {
  const d = JSON.parse(JSON.stringify(exampleReview(P)))
  f(d)
  return withFile(OK, `${P}/research/review.json`, JSON.stringify(env(status, P, P, GEN, d as J, null, ['重算版'])))
}
const attrDoc = (raw = exampleAttribution(P, GEN)): AttrDoc => {
  const r = parseAttribution(raw)
  if (!r.ok) throw new Error(r.reason)
  return r.doc
}
const text = () => document.body.textContent ?? ''

beforeEach(() => {
  cleanup()
  secure.calls.length = 0
  secure.state = 'ok'
  localStorage.clear()
})

describe('公开部分（rv-1）：按方案 5.4 的顺序画', () => {
  it('五块的顺序；块头固定写"重算版"；到门槛给命中率、不到只给计数', () => {
    render(<Review {...props(OK)} />)
    expect(screen.getByTestId('review').dataset.view).toBe('ok')
    const t = text()
    const at = ['一、昨日建议的事后对错', '二、信号命中', '三、市场回顾', '五、明日观察'].map((s) => t.indexOf(s))
    expect(at.every((i) => i >= 0)).toBe(true)
    expect([...at].sort((a, b) => a - b)).toEqual(at)
    expect(screen.getByTestId('rv-note').textContent).toBe('重算版，不是当时展示的那一版')
    const h1 = screen.getByTestId('rv-h1')
    expect(within(h1).getByTestId('rv-block-premarket').textContent).toContain('算对 15 / 24 · 62.5%')
    const formal = within(h1).getByTestId('rv-block-formal').textContent
    expect(formal).toContain('算对 2 / 3 · —')
    expect(formal).toContain('样本 3，门槛 20，只给计数')
    expect(within(h1).getByTestId('rv-block-diagnosis').textContent).toContain('持仓诊断按你本人的持仓算，不进共享的研究层')
    // 状态表"委托评价为空"
    expect(within(screen.getByTestId('rv-h5')).getByTestId('rv-block-formal').textContent).toContain(R_FORMAL_EMPTY)
    expect(within(screen.getByTestId('rv-h5')).getByTestId('rv-block-premarket').textContent).toContain('那天的盘前候选重算不出来')
    // 第二块：综合（等权）样本 8 不到门槛 30："—"，写样本和门槛；研究池基准 40 只到了门槛
    const p0 = screen.getByTestId('rv-pillar-0').textContent
    expect(p0).toContain('综合（等权）')
    expect(p0).toContain('算对 4 / 8 · —')
    expect(p0).toContain('样本 8，门槛 30，只给计数')
    expect(p0).toContain('研究池基准 50.0%（40 只）')
    expect(screen.getByTestId('rv-rule-1').textContent).toContain('算对 22 / 40 · 55.0%')
    // 第三块：指数涨跌带正负号；广度、涨跌停、态势
    expect(screen.getByTestId('rv-market').textContent).toContain('示例指数乙')
    expect(screen.getByTestId('rv-market').textContent).toContain('近 20 日 −0.42%')
    expect(screen.getByTestId('rv-breadth').textContent).toContain('上涨 60.0%')
    expect(screen.getByTestId('rv-limits').textContent).toContain('涨停 42 · 跌停 7 · 停牌 3')
    expect(screen.getByTestId('rv-regime').textContent).toContain('震荡轮动（第 3 天）')
    expect(screen.getByTestId('rv-watch').textContent).toContain('下一交易日')
    // 示例快照里没有归因：第四块不画
    expect(screen.queryByTestId('rv-attr')).toBeNull()
  })

  it('没有金额、没有禁用词、不用红绿色', () => {
    const { container } = render(<Review {...props(OK)} />)
    expect(findAmounts(text())).toEqual([])
    expect(findForbidden(text())).toEqual([])
    expect(container.innerHTML).not.toMatch(/text-(red|green|up|down)|bg-(red|green)/)
  })
})

describe('状态表（方案 5.4，每一行）', () => {
  it('那天没有评分文件：写"缺失：<日期> 没有评分文件"，另起一句最近一份只供参考；没有最近一份就不写', () => {
    const miss = (near: string | null) =>
      withReview((d) => {
        d.signals.pillars = { state: 'missing', reason: `缺失：${d.signals.decided} 没有评分文件`, nearest_score_date: near, rows: [] }
      })
    render(<Review {...props(miss('2026-11-14'))} />)
    const row = screen.getByTestId('rv-pillars-missing').textContent
    expect(row).toContain(`缺失：${exampleReview(P) && (exampleReview(P) as any).signals.decided} 没有评分文件`)
    expect(row).toContain('最近一份是 2026-11-14，只供参考，不拿它顶替')
    cleanup()
    render(<Review {...props(miss(null))} />)
    expect(screen.getByTestId('rv-pillars-missing').textContent).not.toContain('最近一份')
  })

  it('样本不足："—"，写明样本 n 和门槛 m', () => {
    render(<Review {...props(OK)} />)
    expect(screen.getByTestId('rv-role-1').textContent).toContain('算对 2 / 3 · —')
    expect(screen.getByTestId('rv-role-1').textContent).toContain('样本 3，门槛 30，只给计数')
  })

  it('非交易日：页头写明下面是之前最近的交易日的复盘；交易日不写', () => {
    render(<Review {...props(OK, '2026-11-28T10:00:00+08:00')} />)                  // 周六（北京）
    expect(screen.getByTestId('rv-nontrading').textContent).toBe(`今天不是交易日，下面是之前最近的交易日 ${P} 的复盘`)
    cleanup()
    render(<Review {...props(OK)} />)
    expect(screen.queryByTestId('rv-nontrading')).toBeNull()
    const cal = ['2026-11-27', '2026-11-30']
    expect(nonTradingHead(cal, new Date('2026-11-28T02:00:00Z'), P)).not.toBeNull()
    expect(nonTradingHead(cal, new Date('2026-11-27T02:00:00Z'), P)).toBeNull()
    expect(nonTradingHead(['2026-11-27'], new Date('2026-11-28T02:00:00Z'), P)).toBeNull()       // 日历没覆盖到今天：判断不了，不写
    expect(nonTradingHead(cal, new Date('2026-11-20T02:00:00Z'), P)).toBeNull()                  // 早于日历首日：判断不了，不写（Judge P3-5）
    expect(nonTradingHead(null, new Date('2026-11-28T02:00:00Z'), P)).toBeNull()
  })

  it('委托评价为空：纸面委托那一行写固定的一句', () => {
    render(<Review {...props(OK)} />)
    expect(screen.getAllByText(R_FORMAL_EMPTY).length).toBe(1)
  })

  it('整份缺失、失败、陈旧沿用 DocView', () => {
    const missing = withFile(OK, `${P}/research/review.json`, JSON.stringify(env('missing', null, P, GEN, null, `没有 ${P} 的复盘产物：盘后复盘的公开部分这一天没有生成`)))
    render(<Review {...props(missing)} />)
    expect(screen.getByTestId('review').dataset.view).toBe('missing')
    expect(screen.queryByTestId('rv-h1')).toBeNull()
    cleanup()
    const failed = withFile(OK, `${P}/research/review.json`, JSON.stringify(env('failed', P, P, GEN, null, '复盘产物的格式不对，这一页暂时不显示，详情见电脑上的导出日志')))
    render(<Review {...props(failed)} />)
    expect(screen.getByTestId('review').dataset.view).toBe('failed')
    expect(screen.queryByTestId('rv-h1')).toBeNull()
  })
})

describe('rv-1 严格核对：任何一处不对整份不画', () => {
  const bad: [string, (d: any) => void][] = [
    ['多一个键', (d) => (d.suggestions.horizons[0].blocks[1].shares = 31400)],
    ['少一个键', (d) => delete d.market.limits.suspended],
    ['版本不对', (d) => (d.format = 'rv-0')],
    ['块头不是原文', (d) => (d.suggestions.note = '重算版')],
    ['比率和计数对不上', (d) => (d.suggestions.horizons[0].blocks[1].rate = 0.9)],
    ['不到门槛却给了比率', (d) => (d.suggestions.horizons[0].blocks[2].rate = 2 / 3)],
    ['算对比样本多', (d) => (d.suggestions.horizons[0].blocks[1].hits = 25)],
    ['持仓诊断带了计数', (d) => Object.assign(d.suggestions.horizons[0].blocks[0], { state: 'ok', hits: 1, n: 1, rate: null, reason: null })],
    ['金额样式的名字', (d) => (d.market.indices[0].name = '市值 30万元')],
    ['委托为空的原因改了', (d) => (d.suggestions.horizons[1].blocks[2].reason = '没有委托')],
    ['基准不到门槛却给了', (d) => (d.signals.pillars.rows[0].base_n = 10)],
    ['指数代码不对', (d) => (d.market.indices[0].code = '/home/x')],
  ]
  for (const [name, f] of bad) {
    it(name, () => {
      const d = JSON.parse(JSON.stringify(exampleReview(P)))
      expect(vReview(d, '$.data')).toBeNull()
      f(d)
      expect(vReview(d, '$.data')).not.toBeNull()
      render(<Review {...props(withReview(f))} />)
      expect(screen.getByTestId('review').dataset.view).not.toBe('ok')
      expect(screen.queryByTestId('rv-h1')).toBeNull()
    })
  }

  it('后端合成世界生成的 rv-1 能过手机的核对（契约向量）', () => {
    const v = JSON.parse(readFileSync(join(root, 'tests', 'vectors', 'c14_review_rv1.json'), 'utf8'))
    expect(vReview(v.data, '$.data')).toBeNull()
    expect(v.data.suggestions.note).toBe(REVIEW_NOTE)
  })
})

describe('第四块：持仓盈亏归因（ra-1）', () => {
  it('解析：示例和后端向量都过；多键、越界、金额样式、依据改写整份拒收', () => {
    expect(parseAttribution(exampleAttribution(P, GEN)).ok).toBe(true)
    const vec = JSON.parse(readFileSync(join(root, 'tests', 'vectors', 'c14_attr_ra1.json'), 'utf8'))
    expect(parseAttribution(vec.raw)).toMatchObject({ ok: true })
    const mut = (f: (x: any) => void) => {
      const x = JSON.parse(exampleAttribution(P, GEN))
      f(x)
      return parseAttribution(JSON.stringify(x)).ok
    }
    expect(mut((x) => (x.data.page.groups.by_ticker[0].day_pnl = 300))).toBe(false)
    expect(mut((x) => (x.data.page.total = 1))).toBe(false)
    expect(mut((x) => (x.data.page.groups.by_ticker[0].contrib = 1.5))).toBe(false)
    expect(mut((x) => (x.data.page.groups.by_board[0].group = '市值 30万元'))).toBe(false)
    expect(mut((x) => (x.data.page.basis = '按金额'))).toBe(false)
    expect(mut((x) => (x.data.page.identity = '差 0.5 元'))).toBe(false)
    expect(mut((x) => (x.data.page.groups.by_amount = []))).toBe(false)
    expect(mut((x) => (x.capital = 1))).toBe(false)
    expect(mut((x) => (x.data.page.prev_date = x.data.page.as_of))).toBe(false)
    expect(parseAttribution(JSON.stringify({ status: 'failed', reason: '持仓盈亏归因没有算出来，这一版不发；比例版照常', as_of: P, data: null })).ok).toBe(true)
  })

  it('默认折叠；展开是四种分组的占比（带正负号）和恒等式核对；没有金额', () => {
    render(
      <ExampleMode.Provider value={true}>
        <Review {...props(OK)} attr={attrDoc()} />
      </ExampleMode.Provider>,
    )
    const box = screen.getByTestId('rv-attr') as HTMLDetailsElement
    expect(box.tagName).toBe('DETAILS')
    expect(box.open).toBe(false)
    expect(box.hasAttribute('open')).toBe(false)
    expect(within(box).getByTestId('rv-attr-identity').textContent).toContain('恒等式核对：通过')
    expect(within(box).getByTestId('rv-attr-by_ticker').textContent).toContain('示例乙（301297.SZ）−50.0%')
    expect(within(box).getByTestId('rv-attr-by_ticker').textContent).toContain('示例甲（605168.SH）+25.0%')
    expect(within(box).getByTestId('rv-attr-by_style').textContent).toContain('低波动+50.0%')
    const bars = within(box).getAllByTestId('rv-attr-bar')
    expect(bars.length).toBeGreaterThan(0)
    expect(bars[0].className).toContain('bg-s-neutral')
    expect(bars[0].parentElement?.className).toContain('bg-muted')
    expect(findAmounts(text())).toEqual([])
    expect(findForbidden(text())).toEqual([])
    // 顺序：三 → 四 → 五
    const t = text()
    expect(t.indexOf('三、市场回顾') < t.indexOf('四、持仓盈亏归因') && t.indexOf('四、持仓盈亏归因') < t.indexOf('五、明日观察')).toBe(true)
    expect(signedPct(0)).toBe('0.00%')
  })

  it('C18 联网模式门过了才画第四块；门没过、没有文件：都不画第四块（门没过时展示解锁块）', () => {
    render(<Review {...props(OK)} attr={attrDoc()} secure="ok" />)
    expect(screen.getByTestId('rv-attr')).toBeTruthy()
    cleanup()
    render(<Review {...props(OK)} attr={attrDoc()} secure="failed" gate={<div data-testid="rv-gate">需要解锁</div>} />)
    expect(screen.queryByTestId('rv-attr')).toBeNull()
    expect(screen.getByTestId('rv-gate')).toBeTruthy()
    cleanup()
    render(<Review {...props(OK)} attr={attrDoc()} secure="pending" gate={<div data-testid="rv-gate">确认中</div>} />)
    expect(screen.queryByTestId('rv-attr')).toBeNull()
    expect(screen.getByTestId('rv-gate')).toBeTruthy()
    cleanup()
    render(
      <ExampleMode.Provider value={true}>
        <Review {...props(OK)} attr={null} />
      </ExampleMode.Provider>,
    )
    expect(screen.queryByTestId('rv-attr')).toBeNull()
  })

  it('失败的归因文件：只写原因，不画占比', () => {
    const doc = attrDoc(JSON.stringify({ schema_version: 1, status: 'failed', reason: '持仓盈亏归因没有算出来，这一版不发；比例版照常', as_of: P, generated_at: GEN, source: '站长持仓的一次性任务（复盘归因，ra-1）', data: null }))
    render(
      <ExampleMode.Provider value={true}>
        <Review {...props(OK)} attr={doc} />
      </ExampleMode.Provider>,
    )
    expect(screen.getByTestId('rv-attr-reason').textContent).toContain('比例版照常')
    expect(screen.queryByTestId('rv-attr-body')).toBeNull()
  })
})

describe('示例模式：今日页加回"复盘"入口', () => {
  it('"复盘（含归因示例）"场景：第四块折叠着；不碰禁截图和解锁门的冻结那一行', { timeout: APP_TIMEOUT }, async () => {
    render(<App />)
    pickScenario('复盘（含归因示例）')
    fireEvent.click(within(screen.getByRole('navigation')).getByText('今日'))
    await settle()
    expect(screen.getByTestId('topbar').textContent).toBe('待办候选复盘')
    fireEvent.click(screen.getByTestId('sub-review'))
    await settle()
    expect(screen.getByTestId('review').dataset.view).toBe('ok')
    const box = screen.getByTestId('rv-attr') as HTMLDetailsElement
    expect(box.open).toBe(false)
    expect(within(box).getAllByText(/示例/).length).toBeGreaterThan(0)
    expect(findAmounts(text())).toEqual([])
  })

  it('别的场景：复盘页没有第四块', { timeout: APP_TIMEOUT }, async () => {
    render(<App />)
    await settle()
    fireEvent.click(screen.getByTestId('sub-review'))
    await settle()
    expect(screen.getByTestId('review').dataset.view).toBe('ok')
    expect(screen.queryByTestId('rv-attr')).toBeNull()
  })
})

describe('源码约束', () => {
  it('复盘页和数据模块不碰联网（session.ts、src/net 不改；联网取归因列进 C18）', () => {
    for (const f of ['src/pages/Review.tsx', 'src/data/review.ts']) {
      const src = readFileSync(join(root, f), 'utf8')
      expect([f, /from '\.\.\/net\/|from '\.\.\/app\/session'|fetch\(/.test(src)]).toEqual([f, false])
    }
  })
})
