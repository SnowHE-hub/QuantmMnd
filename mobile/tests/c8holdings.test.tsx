import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { holdingsView, parseHoldings } from '../src/data/holdings'
import { exampleHoldings } from '../src/fixtures/b5'
import { Holdings } from '../src/pages/Holdings'
import { NOW_OK, P, phoneAt } from './helpers'

// 主控 11-15：hr-2 的规则编号 v1 不显示，持仓页保持五列（装机前清单 E13）。

describe('hr-2 的持仓页仍只有五列，不显示规则编号', () => {
  it('表头五列；页面上没有任何规则编号', () => {
    const doc = JSON.parse(exampleHoldings(P, '2026-11-26T03:31:40+08:00'))
    doc.data.page.whitelist = 'hr-2'
    doc.data.page.holdings.forEach((r: any, i: number) => (r.rules = [['R1_atr_stop', 'R2_ma_break'], [], ['R3b_tp_ladder']][i]))
    const sortKeys = (x: any): any =>
      Array.isArray(x) ? x.map(sortKeys) : x && typeof x === 'object' ? Object.fromEntries(Object.keys(x).sort().map((k) => [k, sortKeys(x[k])])) : x
    doc.data.page_raw = JSON.stringify(sortKeys(doc.data.page))
    const p = parseHoldings(JSON.stringify(doc))
    expect(p.ok).toBe(true)
    const d = p.ok ? p.doc : null
    render(<Holdings secure="ok" doc={d} view={holdingsView(d, phoneAt(NOW_OK))} />)
    // 设计第二轮：五样合成一张表，表头只有"名称、占比"两栏，代码、持有天数、诊断动作在每行的第二、三行里。
    // 仍然只有这五样：每行恰好这五个有编号的内容，没有任何金额的位置
    const heads = Array.from(screen.getByTestId('holdings-head').children).map((x) => x.textContent)
    expect(heads).toEqual(['名称', '占比'])
    for (const row of screen.getAllByTestId('holding-row')) {
      const ids = Array.from(row.querySelectorAll('[data-testid]')).map((x) => x.getAttribute('data-testid')).filter((x) => x !== 'swatch' && x !== 'swatch-none' && x !== 'example-tag')
      expect(ids.sort()).toEqual(['holding-action', 'holding-code', 'holding-days', 'holding-name', 'holding-weight'])
    }
    expect(screen.getByTestId('holdings').querySelector('[data-testid^="amount"], [data-testid="amounts-eye"], [data-testid^="pnl-total"]')).toBeNull()
    const t = screen.getByTestId('holdings').textContent!
    expect(t).not.toMatch(/R\d/)
    for (const id of ['R1_atr_stop', 'R2_ma_break', 'R3b_tp_ladder', 'atr', 'ladder']) expect(t).not.toContain(id)
  })
})
