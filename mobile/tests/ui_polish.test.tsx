import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { pctText } from '../src/components/stockchart'
import { stockFileOf } from '../src/data/stocks'
import { EXAMPLE } from '../src/fixtures'
import { patchFile } from '../src/fixtures/build'
import { exCode } from '../src/fixtures/codes'
import { Candidates } from '../src/pages/Candidates'
import { Decisions } from '../src/pages/Decisions'
import { Health } from '../src/pages/Health'
import { Reconcile } from '../src/pages/Reconcile'
import { Review } from '../src/pages/Review'
import { Scoreboard } from '../src/pages/Scoreboard'
import { StockDetail } from '../src/pages/StockDetail'
import { NOW_OK, ONLINE, P, ZONE, clockOf } from './helpers'

afterEach(() => cleanup())

function baseProps(bundle = EXAMPLE.OK) {
  return { bundle, clock: clockOf(bundle, NOW_OK), sync: ONLINE, localZone: ZONE }
}

describe('候选列表搜索与原位次保留', () => {
  it('支持按名称与代码实时筛选、清空和重置，且保留原定稿次序编号', () => {
    const onOpen = vi.fn()
    render(<Candidates {...baseProps()} onOpen={onOpen} />)
    const all = screen.getAllByTestId('candidate')
    expect(all.length).toBeGreaterThan(2)

    const targetCode = exCode(53)
    const input = screen.getByTestId('candidates-search') as HTMLInputElement
    fireEvent.change(input, { target: { value: targetCode } })
    const filtered = screen.getAllByTestId('candidate')
    expect(filtered).toHaveLength(1)
    expect(filtered[0].textContent).toContain(targetCode)
    // 原位次（示例53是第4只）不被筛选重编号成 1
    expect(filtered[0].firstElementChild?.textContent).toBe('4')

    fireEvent.click(screen.getByTestId('candidates-search-clear'))
    expect(input.value).toBe('')
    expect(screen.getAllByTestId('candidate')).toHaveLength(all.length)

    fireEvent.change(input, { target: { value: '不存在的股票XYZ' } })
    expect(screen.queryAllByTestId('candidate')).toHaveLength(0)
    fireEvent.click(screen.getByTestId('candidates-search-reset'))
    expect(screen.getAllByTestId('candidate')).toHaveLength(all.length)
  })

  it('当卡片未提供 detail.rank 时，筛选后仍保留原数组位次', () => {
    const bundle = patchFile(EXAMPLE.OK, `${P}/research/candidates.json`, (doc) => {
      const d = doc as { data: { cards: Array<{ detail?: Record<string, unknown> }> } }
      for (const c of d.data.cards) {
        if (c.detail) delete c.detail.rank
      }
      return d
    })
    render(<Candidates {...baseProps(bundle)} onOpen={() => undefined} />)
    fireEvent.change(screen.getByTestId('candidates-search'), { target: { value: exCode(53) } })
    const filtered = screen.getAllByTestId('candidate')
    expect(filtered).toHaveLength(1)
    expect(filtered[0].firstElementChild?.textContent).toBe('4')
  })
})

describe('个股详情快捷跳转与区间摘要卡', () => {
  it('渲染顶部快捷跳转栏与准确的三格区间摘要（期间最高/期间最低/入选天数）', () => {
    const scrollSpy = vi.fn()
    const orig = Element.prototype.scrollIntoView
    Element.prototype.scrollIntoView = scrollSpy
    try {
      const ticker = exCode(50)
      const doc = JSON.parse(EXAMPLE.OK.files[`${P}/research/${stockFileOf(ticker)}`]) as {
        data: { prices: { pct: number[]; marks: unknown[] } }
      }
      const hi = Math.max(...doc.data.prices.pct)
      const lo = Math.min(...doc.data.prices.pct)
      expect(hi).toBeGreaterThan(lo)

      render(<StockDetail {...baseProps()} ticker={ticker} onBack={() => undefined} onAsk={() => undefined} />)
      const jumps = screen.getByTestId('stock-jumps')
      const btns = within(jumps).getAllByRole('button')
      expect(btns.map((b) => b.textContent)).toEqual(['涨跌幅', '名单', '评分', '反方', '问证据'])
      fireEvent.click(btns[2])
      expect(scrollSpy).toHaveBeenCalled()

      const summary = screen.getByTestId('stock-prices-summary')
      const tiles = Array.from(summary.children)
      expect(tiles).toHaveLength(3)
      expect(tiles[0].textContent).toContain('期间最高')
      expect(tiles[0].textContent).toContain(pctText(hi))
      expect(tiles[1].textContent).toContain('期间最低')
      expect(tiles[1].textContent).toContain(pctText(lo))
      expect(tiles[2].textContent).toContain('入选天数')
      expect(tiles[2].textContent).toContain(`${doc.data.prices.marks.length} 天`)
    } finally {
      Element.prototype.scrollIntoView = orig
    }
  })

  it('缺少 prices 或未传入 onAsk 时不渲染对应的无效快捷跳转按钮', () => {
    const ticker = exCode(50)
    const noPrices = patchFile(EXAMPLE.OK, `${P}/research/${stockFileOf(ticker)}`, (doc) => {
      const d = doc as { data: Record<string, unknown> }
      d.data.prices = null
      return d
    })
    render(<StockDetail {...baseProps(noPrices)} ticker={ticker} onBack={() => undefined} />)
    const btns = within(screen.getByTestId('stock-jumps')).getAllByRole('button').map((b) => b.textContent)
    expect(btns).not.toContain('涨跌幅')
    expect(btns).not.toContain('问证据')
    expect(btns).toEqual(['名单', '评分', '反方'])
  })
})

describe('复盘页市场回顾看板', () => {
  it('显示市场回顾指数卡片网格、奇数末尾通栏、市场广度进度条与态势标签', () => {
    render(<Review {...baseProps()} />)
    const market = screen.getByTestId('rv-market')
    expect(market.textContent).toContain('广度')
    expect(market.textContent).toContain('上涨')
    expect(market.textContent).toContain('涨跌停')
    expect(market.textContent).toContain('态势')
    const thirdIdx = within(market).getByText('示例指数丙').closest('div.rounded-inner')
    expect(thirdIdx?.className).toContain('col-span-2')
    expect(screen.getByTestId('rv-breadth').className).toContain('border-t')
  })

  it('无指数数据时，广度区块不出现多余顶部边框', () => {
    const noIdx = patchFile(EXAMPLE.OK, `${P}/research/review.json`, (doc) => {
      const d = doc as { data: { market: { indices: unknown[] } } }
      d.data.market.indices = []
      return d
    })
    render(<Review {...baseProps(noIdx)} />)
    expect(screen.getByTestId('rv-breadth').className).not.toContain('border-t')
  })
})

describe('决策日志筛选、对账与健康度进度条、记分牌摘要', () => {
  it('决策日志：支持按全部/有记录/结果可见后筛选，空态一键重置', () => {
    render(<Decisions {...baseProps()} secure="ok" records={{}} />)
    const allCount = screen.getAllByTestId('decision-day').length
    const filter = screen.getByTestId('dec-filter')
    expect(within(filter).getByText(`全部 ${allCount}`)).toBeTruthy()

    const recBtn = filter.querySelector('[data-filter="recorded"]') as HTMLElement
    fireEvent.click(recBtn)
    const recShown = screen.getAllByTestId('decision-day').length
    expect(recShown).toBeGreaterThan(0)
    expect(recShown).toBeLessThanOrEqual(allCount)

    // 把全部天数改成无 late，验证“结果可见后”空态与重置按钮
    cleanup()
    const noLate = patchFile(EXAMPLE.OK, `${P}/me/decisions.json`, (doc) => {
      const d = doc as { data: { days: Array<{ late: number }> } }
      for (const day of d.data.days) day.late = 0
      return d
    })
    render(<Decisions {...baseProps(noLate)} secure="ok" records={{}} />)
    fireEvent.click(screen.getByTestId('dec-filter').querySelector('[data-filter="late"]') as HTMLElement)
    expect(screen.getByTestId('dec-filter-empty').textContent).toContain('没有结果可见后记的记录')
    fireEvent.click(screen.getByTestId('dec-filter-reset'))
    expect(screen.getAllByTestId('decision-day')).toHaveLength(allCount)
  })

  it('对账页按时率进度条宽度与 on_time/n_days 一致，n_days 为 0 时不渲染', () => {
    const doc = JSON.parse(EXAMPLE.OK.files[`${P}/judge/reconcile_system.json`]) as { data: { on_time: number; n_days: number } }
    render(<Reconcile {...baseProps()} />)
    const expected = `${Math.max(0, Math.min(100, Math.round((doc.data.on_time / doc.data.n_days) * 100)))}%`
    expect((screen.getByTestId('reconcile-bar') as HTMLElement).style.width).toBe(expected)

    cleanup()
    const zeroDays = patchFile(EXAMPLE.OK, `${P}/judge/reconcile_system.json`, (raw) => {
      const d = raw as { data: { on_time: number; n_days: number; days: unknown[] } }
      d.data.on_time = 0
      d.data.n_days = 0
      d.data.days = []
      return d
    })
    render(<Reconcile {...baseProps(zeroDays)} />)
    expect(screen.queryByTestId('reconcile-bar')).toBeNull()
  })

  it('系统健康页健康度进度条宽度与正常环节比例一致，无计入环节时不渲染', () => {
    const doc = JSON.parse(EXAMPLE.OK.files[`${P}/ops/health.json`]) as {
      data: { exempt_not_ok: string[]; steps: Array<{ id: string; status: string }> }
    }
    const counted = doc.data.steps.filter((s) => !doc.data.exempt_not_ok.includes(s.id))
    const nOk = counted.filter((s) => s.status === 'ok').length
    render(<Health {...baseProps()} />)
    expect((screen.getByTestId('health-bar') as HTMLElement).style.width).toBe(`${Math.round((nOk / counted.length) * 100)}%`)

    cleanup()
    const zeroCounted = patchFile(EXAMPLE.OK, `${P}/ops/health.json`, (raw) => {
      const d = raw as { data: { exempt_not_ok: string[]; steps: Array<{ id: string }> } }
      d.data.exempt_not_ok = d.data.steps.map((s) => s.id)
      return d
    })
    render(<Health {...baseProps(zeroCounted)} />)
    expect(screen.queryByTestId('health-bar')).toBeNull()
  })

  it('记分牌有前瞻数值时按三格卡片展示档位、前瞻数与试验次数', () => {
    const withVals = patchFile(EXAMPLE.OK, `${P}/judge/scoreboard.json`, (raw) => {
      const d = raw as { data: { rows: Array<{ tier: string | null; forward: number | null; trials: number | null }> } }
      d.data.rows[0].tier = 'A'
      d.data.rows[0].forward = 0.042
      d.data.rows[0].trials = 12
      return d
    })
    render(<Scoreboard {...baseProps(withVals)} />)
    const vals = screen.getByTestId('score-values')
    expect(vals.textContent).toContain('档位')
    expect(vals.textContent).toContain('A')
    expect(vals.textContent).toContain('前瞻数')
    expect(vals.textContent).toContain('0.042')
    expect(vals.textContent).toContain('试验次数')
    expect(vals.textContent).toContain('12')
  })
})
