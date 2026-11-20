import { fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { Bundle } from '../src/data/snapshot'
import { EXAMPLE } from '../src/fixtures'
import { patchFile } from '../src/fixtures/build'
import { Decisions } from '../src/pages/Decisions'
import { NOW_OK, ONLINE, P, ZONE, clockOf } from './helpers'

// 设计第二轮 · 批次 3（3.1）：决策日志时间线（规格 4.6；批次 3 预登记第 13 节）。

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type J = any
const show = (b: Bundle = EXAMPLE.OK) => render(<Decisions bundle={b} clock={clockOf(b, NOW_OK)} sync={ONLINE} localZone={ZONE} secure="ok" records={{}} />)

describe('3.1 时间线', () => {
  it('有记录的日子不点就列出条目；没有记录的日子只有一行、没有按钮', () => {
    show()
    const days = screen.getAllByTestId('decision-day')
    const withRec = days.filter((d) => !d.textContent!.includes('没有记录'))
    const without = days.filter((d) => d.textContent!.includes('没有记录'))
    expect(withRec.length).toBeGreaterThan(0)
    for (const d of withRec) expect(within(d).getAllByTestId('decision-item').length).toBeGreaterThan(0)
    for (const d of without) {
      expect(within(d).queryAllByRole('button')).toHaveLength(0)
      expect(within(d).queryByTestId('day-timeline')).toBeNull()
    }
  })

  it('时间线行：整行是按钮，高 ≥ 56，左边 2px 竖线；点开详情弹层，序号只在弹层里、弹层不标 data-raw', () => {
    show()
    const it0 = screen.getAllByTestId('decision-item')[0]
    const row = within(it0).getByTestId('decision-detail')
    expect(row.tagName).toBe('BUTTON')
    expect(row.className).toContain('min-h-14')
    expect(row.className).toContain('border-l-2')
    expect(row.className).toContain('border-line')
    expect(it0.textContent).not.toContain('143')
    fireEvent.click(row)
    const sheet = screen.getByTestId('decision-detail-sheet')
    expect(sheet.textContent).toContain('序号 143')
    expect(sheet.hasAttribute('data-raw')).toBe(false)
  })

  it('信心点：高 3 实、中 2 实 1 空、低 1 实 2 空；读屏读“信心：X”；没填不画', () => {
    const b = patchFile(EXAMPLE.OK, `${P}/me/decisions.json`, (d) => {
      const items = ((d.data as J).days as J[]).flatMap((x) => x.items as J[])
      items[0].confidence = '高'
      items[1].confidence = '低'
    })
    show(b)
    const items = screen.getAllByTestId('decision-item')
    const dots = (k: number) => Array.from(within(items[k]).getByTestId('confidence-dots').querySelectorAll('[data-dot]')).map((x) => x.getAttribute('data-dot'))
    expect(dots(0)).toEqual(['on', 'on', 'on'])
    expect(within(items[0]).getByTestId('confidence-dots').getAttribute('aria-label')).toBe('信心：高')
    expect(dots(1)).toEqual(['on', 'off', 'off'])
    document.body.innerHTML = ''
    show()
    const items2 = screen.getAllByTestId('decision-item')
    expect(Array.from(within(items2[0]).getByTestId('confidence-dots').querySelectorAll('[data-dot]')).map((x) => x.getAttribute('data-dot'))).toEqual(['on', 'on', 'off'])
    expect(within(items2[1]).queryByTestId('confidence-dots')).toBeNull()
    for (const d of Array.from(within(items2[0]).getByTestId('confidence-dots').querySelectorAll('[data-dot]'))) expect(d.className).toMatch(/h-1\.5 w-1\.5/)
  })

  it('卡上没有进度条、没有“结果可见前已记”；头部写“N 条 · 按时”或“N 条 · M 条结果可见后”', () => {
    const b = patchFile(EXAMPLE.OK, `${P}/me/decisions.json`, (d) => {
      const day = ((d.data as J).days as J[]).find((x) => x.recorded > 0)
      day.late = 1
    })
    show(b)
    expect(screen.getByTestId('decisions').textContent).not.toContain('结果可见前已记')
    expect(screen.queryAllByTestId('day-progress')).toHaveLength(0)
    const sums = screen.getAllByTestId('day-summary').map((x) => x.textContent)
    expect(sums).toContain('2 条 · 1 条结果可见后')
  })
})
