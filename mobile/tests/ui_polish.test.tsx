import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { pctText } from '../src/components/stockchart'
import { stockFileOf } from '../src/data/stocks'
import { EXAMPLE } from '../src/fixtures'
import { patchFile } from '../src/fixtures/build'
import { exCode } from '../src/fixtures/codes'
import type { RecordEntry, Records } from '../src/data/recorder'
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
  it('决策日志：精确过滤有记录/结果可见后（含会话补记与仅会话日），空态可一键重置', () => {
    const doc = JSON.parse(EXAMPLE.OK.files[`${P}/me/decisions.json`]) as {
      data: { days: Array<{ decision_date: string; recorded: number; late: number }> }
    }
    const emptyDay = doc.data.days.find((d) => d.recorded === 0)
    expect(emptyDay).toBeTruthy()
    const recordedExpected = doc.data.days.filter((d) => d.recorded > 0).length
    expect(recordedExpected).toBeGreaterThan(0)
    expect(recordedExpected).toBeLessThan(doc.data.days.length)

    render(<Decisions {...baseProps()} secure="ok" records={{}} />)
    const allCount = screen.getAllByTestId('decision-day').length
    const filter = screen.getByTestId('dec-filter')
    expect(within(filter).getByText(`全部 ${allCount}`)).toBeTruthy()
    expect(within(filter).getByText(`有记录 ${recordedExpected}`)).toBeTruthy()

    // 1) 精确验证“有记录”过滤数量（杀死 M-R5-3）
    fireEvent.click(filter.querySelector('[data-filter="recorded"]') as HTMLElement)
    expect(screen.getAllByTestId('decision-day')).toHaveLength(recordedExpected)

    // 2) 给原本无记录的日子补入会话记录（byDate）+ 新增一个非 late 的仅会话日（extra），
    // 验证 byDate 纳入有记录（杀死 M-R5-1）且非 late 的 extra 在“结果可见后”被滤掉（杀死 M-R5-2）
    cleanup()
    const makeEntry = (itemId: string, idem: string, timing: '结果可见前' | 'late'): RecordEntry => ({
      state: 'sent',
      req: { item_id: itemId, did: '照做', idem, view_ref: { ref_kind: 'sha256', ref: 'a'.repeat(64) }, client: 'test' },
      receipt: {
        seq: 9999,
        hash: 'b'.repeat(64),
        recorded_at: NOW_OK,
        timing,
        seen: true,
        replay: false,
        n: 1,
        items: [{ item_id: itemId, seq: 9999, hash: 'b'.repeat(64) }],
        receipt_where: '主链',
      },
    })
    const extraId = '2026-11-26:premarket:001950.SZ'
    const byDateId = `${emptyDay!.decision_date}:premarket:001951.SZ`
    const recs: Records = {
      [byDateId]: [makeEntry(byDateId, '1'.repeat(32), '结果可见前')],
      [extraId]: [makeEntry(extraId, '2'.repeat(32), '结果可见前')],
    }
    const noLate = patchFile(EXAMPLE.OK, `${P}/me/decisions.json`, (raw) => {
      const d = raw as { data: { days: Array<{ late: number }> } }
      for (const day of d.data.days) day.late = 0
      return d
    })
    render(<Decisions {...baseProps(noLate)} secure="ok" records={recs} />)
    const f2 = screen.getByTestId('dec-filter')
    expect(within(f2).getByText(`全部 ${allCount + 1}`)).toBeTruthy()
    expect(within(f2).getByText(`有记录 ${recordedExpected + 2}`)).toBeTruthy()
    expect(within(f2).getByText('结果可见后 0')).toBeTruthy()

    fireEvent.click(f2.querySelector('[data-filter="recorded"]') as HTMLElement)
    expect(screen.getAllByTestId('decision-day')).toHaveLength(recordedExpected + 2)

    fireEvent.click(f2.querySelector('[data-filter="late"]') as HTMLElement)
    expect(screen.queryAllByTestId('decision-day')).toHaveLength(0)
    expect(screen.getByTestId('dec-filter-empty').textContent).toContain('没有结果可见后记的记录')
    fireEvent.click(screen.getByTestId('dec-filter-reset'))
    expect(screen.getAllByTestId('decision-day')).toHaveLength(allCount + 1)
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

  it('系统健康页健康度进度条宽度与颜色随正常/异常状态切换，无计入环节时不渲染', () => {
    const doc = JSON.parse(EXAMPLE.OK.files[`${P}/ops/health.json`]) as {
      data: { exempt_not_ok: string[]; steps: Array<{ id: string; status: string }> }
    }
    const counted = doc.data.steps.filter((s) => !doc.data.exempt_not_ok.includes(s.id))
    const nOk = counted.filter((s) => s.status === 'ok').length
    render(<Health {...baseProps()} />)
    const barOk = screen.getByTestId('health-bar') as HTMLElement
    expect(barOk.style.width).toBe(`${Math.round((nOk / counted.length) * 100)}%`)
    expect(barOk.className).toContain('bg-accent')

    // 存在异常环节时改用中性色 bg-s-neutral（杀死 M-R5-5）
    cleanup()
    const withBad = patchFile(EXAMPLE.OK, `${P}/ops/health.json`, (raw) => {
      const d = raw as { data: { exempt_not_ok: string[]; steps: Array<{ id: string; status: string }> } }
      const firstCounted = d.data.steps.find((s) => !d.data.exempt_not_ok.includes(s.id))
      if (firstCounted) firstCounted.status = 'failed'
      return d
    })
    render(<Health {...baseProps(withBad)} />)
    const barBad = screen.getByTestId('health-bar') as HTMLElement
    expect(barBad.className).toContain('bg-s-neutral')
    expect(barBad.className).not.toContain('bg-accent')

    cleanup()
    const zeroCounted = patchFile(EXAMPLE.OK, `${P}/ops/health.json`, (raw) => {
      const d = raw as { data: { exempt_not_ok: string[]; steps: Array<{ id: string }> } }
      d.data.exempt_not_ok = d.data.steps.map((s) => s.id)
      return d
    })
    render(<Health {...baseProps(zeroCounted)} />)
    expect(screen.queryByTestId('health-bar')).toBeNull()
  })

  it('记分牌有前瞻数值时按非空项数动态切换 1/2/3 列网格展示', () => {
    const mk = (tier: string | null, forward: number | null, trials: number | null) =>
      patchFile(EXAMPLE.OK, `${P}/judge/scoreboard.json`, (raw) => {
        const d = raw as { data: { rows: Array<{ tier: string | null; forward: number | null; trials: number | null }> } }
        d.data.rows[0].tier = tier
        d.data.rows[0].forward = forward
        d.data.rows[0].trials = trials
        return d
      })

    render(<Scoreboard {...baseProps(mk('A', null, null))} />)
    expect(screen.getByTestId('score-values').className).toContain('grid-cols-1')
    cleanup()

    render(<Scoreboard {...baseProps(mk('A', 0.042, null))} />)
    expect(screen.getByTestId('score-values').className).toContain('grid-cols-2')
    cleanup()

    render(<Scoreboard {...baseProps(mk('A', 0.042, 12))} />)
    const vals = screen.getByTestId('score-values')
    expect(vals.className).toContain('grid-cols-3')
    expect(vals.textContent).toContain('档位')
    expect(vals.textContent).toContain('A')
    expect(vals.textContent).toContain('前瞻数')
    expect(vals.textContent).toContain('0.042')
    expect(vals.textContent).toContain('试验次数')
    expect(vals.textContent).toContain('12')
  })
})
