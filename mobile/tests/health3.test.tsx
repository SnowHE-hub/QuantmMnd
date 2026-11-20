import { fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { Bundle } from '../src/data/snapshot'
import { EXAMPLE } from '../src/fixtures'
import { patchFile } from '../src/fixtures/build'
import { Health } from '../src/pages/Health'
import { Reconcile } from '../src/pages/Reconcile'
import { NOW_OK, ONLINE, P, ZONE, clockOf } from './helpers'

// 设计第二轮 · 批次 3（3.2）：系统健康、对账（规格 4.9、4.7；批次 3 预登记第 14 节）。

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type J = any
const props = (b: Bundle) => ({ bundle: b, clock: clockOf(b, NOW_OK), sync: ONLINE, localZone: ZONE })
const withSteps = (edit: (steps: J[]) => void) =>
  patchFile(EXAMPLE.OK, `${P}/ops/health.json`, (d) => {
    edit((d.data as J).steps)
  })

describe('3.2 系统健康', () => {
  it('结论卡图标：全正常是对勾（accent），有晚到是三角（warn），有失败是圆叉（err）', () => {
    const icon = () => screen.getByTestId('health-overall').querySelector('[aria-hidden]')!
    render(<Health {...props(EXAMPLE.OK)} />)
    expect(screen.getByTestId('health-overall').dataset.tone).toBe('normal')
    expect(icon().className).toContain('text-accent')
    document.body.innerHTML = ''
    render(<Health {...props(withSteps((s) => (s[2].status = 'stale')))} />)
    expect(screen.getByTestId('health-overall').dataset.tone).toBe('amber')
    expect(icon().className).toContain('text-warn')
    document.body.innerHTML = ''
    render(<Health {...props(withSteps((s) => (s[2].status = 'failed')))} />)
    expect(screen.getByTestId('health-overall').dataset.tone).toBe('strong')
    expect(icon().className).toContain('text-err')
  })

  it('异常的环节整行可点，弹层是电脑上的原话（data-raw），写状态和原因；正常的环节不是按钮', () => {
    render(
      <Health
        {...props(
          withSteps((s) => {
            s[2].status = 'failed'
            s[2].reason = '个股研究这一步退出码 1'
          }),
        )}
      />,
    )
    const bad = within(screen.getByTestId('health-bad')).getAllByTestId('health-step')
    expect(bad).toHaveLength(1)
    expect(bad[0].tagName).toBe('BUTTON')
    fireEvent.click(bad[0])
    const sheet = screen.getByTestId('health-step-sheet')
    expect(sheet.getAttribute('data-raw')).toBe('1')
    expect(sheet.textContent).toContain('状态：失败')
    expect(sheet.textContent).toContain('个股研究这一步退出码 1')
    for (const s of within(screen.getByTestId('health-steps')).getAllByTestId('health-step')) expect(s.tagName).not.toBe('BUTTON')
  })

  it('账本校验一行可点：条数、最新校验码前 8 位、来源变动次数、你的记录条数', () => {
    render(<Health {...props(EXAMPLE.OK)} />)
    fireEvent.click(screen.getByTestId('ledger-row'))
    const t = screen.getByTestId('ledger-row-sheet').textContent!
    for (const w of ['记录条数', '最新校验码', '来源变动次数', '你的记录条数']) expect(t).toContain(w)
  })
})

describe('3.2 对账', () => {
  it('每格是按钮，读屏标签“月-日，状态”；点开是那一天的明细（到齐、定稿、补建、原因）', () => {
    render(<Reconcile {...props(EXAMPLE.OK)} />)
    const cells = screen.getAllByTestId('cell')
    expect(cells.length).toBe(20)
    for (const c of cells) expect(c.tagName).toBe('BUTTON')
    const ontime = cells.find((c) => c.dataset.cell === '按时')!
    expect(ontime.getAttribute('aria-label')).toMatch(/^\d{2}-\d{2}，按时$/)
    fireEvent.click(ontime)
    const sheet = screen.getByTestId('cell-sheet')
    expect(screen.getByTestId('cell-sheet-arrived').textContent).toMatch(/^到齐：北京 \d{2}:\d{2}$/)
    expect(screen.getByTestId('cell-sheet-frozen').textContent).toBe('定稿 4 / 4 项，没有补建')
    expect(sheet.hasAttribute('data-raw')).toBe(false)
    fireEvent.click(within(sheet).getByTestId('sheet-ok'))
    const unknown = cells.find((c) => c.dataset.cell === '未知')!
    fireEvent.click(unknown)
    expect(screen.getByTestId('cell-sheet-arrived').textContent).toBe('没有到齐')
    expect(screen.getByTestId('cell-sheet').textContent).toContain('运行记录够不着这一天')
  })

  it('补建了的日子写“其中 N 项是补建的”', () => {
    const b = patchFile(EXAMPLE.OK, `${P}/judge/reconcile_system.json`, (d) => {
      const day = ((d.data as J).days as J[]).find((x) => x.cell === '按时')
      day.frozen_backfilled = 1
    })
    render(<Reconcile {...props(b)} />)
    fireEvent.click(screen.getAllByTestId('cell').find((c) => c.dataset.cell === '按时')!)
    expect(screen.getByTestId('cell-sheet-frozen').textContent).toBe('定稿 4 / 4 项，其中 1 项是补建的')
  })
})
