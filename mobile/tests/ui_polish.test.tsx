import { fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { EXAMPLE } from '../src/fixtures'
import { patchFile } from '../src/fixtures/build'
import { exCode } from '../src/fixtures/codes'
import { Candidates } from '../src/pages/Candidates'
import { StockDetail } from '../src/pages/StockDetail'
import { Review } from '../src/pages/Review'
import { NOW_OK, ONLINE, P, ZONE, clockOf } from './helpers'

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
  it('渲染顶部快捷跳转栏与三格区间摘要（期间最高/期间最低/入选天数）', () => {
    const scrollSpy = vi.fn()
    const orig = Element.prototype.scrollIntoView
    Element.prototype.scrollIntoView = scrollSpy
    try {
      render(<StockDetail {...baseProps()} ticker={exCode(50)} onBack={() => undefined} onAsk={() => undefined} />)
      const jumps = screen.getByTestId('stock-jumps')
      const btns = within(jumps).getAllByRole('button')
      expect(btns.map((b) => b.textContent)).toEqual(['涨跌幅', '名单', '评分', '反方', '问证据'])
      fireEvent.click(btns[2])
      expect(scrollSpy).toHaveBeenCalled()

      const summary = screen.getByTestId('stock-prices-summary')
      expect(summary.textContent).toContain('期间最高')
      expect(summary.textContent).toContain('期间最低')
      expect(summary.textContent).toContain('入选天数')
    } finally {
      Element.prototype.scrollIntoView = orig
    }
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
  })
})
