import { fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { RecordEntry, Records } from '../src/data/recorder'
import { EXAMPLE } from '../src/fixtures'
import { Decisions } from '../src/pages/Decisions'
import { NOW_OK, ONLINE, ZONE, clockOf, findForbidden } from './helpers'

// 设计第二轮 · 批次 3：P3-8（批次 1 遗留；批次 3 预登记第 4 节）。
// 刚在手机上记、还没同步进日志的那条，序号和校验码收在“刚在手机上记的”每条的“详情”弹层里；卡片和列表本身照旧不显示。

const req = (idem: string): RecordEntry['req'] =>
  ({ idem, item_id: `2026-11-25:paper_orders:${idem}:buy`, view_ref: { ref: '0123456789abcdef', kind: 'card' }, did: '照做', client: 'test' }) as unknown as RecordEntry['req']
const sent = (idem: string, seq: number, hash: string): RecordEntry =>
  ({
    state: 'sent',
    req: req(idem),
    receipt: { seq, hash, recorded_at: '2026-11-26T05:12:00+08:00', timing: '结果可见前', seen: true, n: 1, batch_n: 1, items: [] },
  }) as unknown as RecordEntry
const queued = (idem: string): RecordEntry => ({ state: 'queued', req: req(idem) }) as unknown as RecordEntry

const show = (records: Records) =>
  render(<Decisions bundle={EXAMPLE.OK} clock={clockOf(EXAMPLE.OK, NOW_OK)} sync={ONLINE} localZone={ZONE} secure="ok" records={records} />)

describe('P3-8：刚在手机上记的，详情里有序号和校验码', () => {
  it('已记录的那条：卡片上看不到序号、校验码；点“详情”能看到，弹层不是“电脑上的原话”', () => {
    show({ a: [sent('a', 1234, 'abcdef0123456789')] })
    const box = screen.getByTestId('session-records')
    expect(box.textContent).not.toContain('1234')
    expect(box.textContent).not.toContain('abcdef01')
    fireEvent.click(within(box).getByTestId('session-detail'))
    const sheet = screen.getByTestId('session-detail-sheet')
    expect(within(sheet).getByTestId('session-detail-ids').textContent).toBe('序号 1234 · 校验码 abcdef01')
    expect(sheet.textContent).toContain('状态：已记录')
    expect(sheet.textContent).toContain('电脑记下的时间：北京 11-26 05:12')
    expect(sheet.hasAttribute('data-raw')).toBe(false)
    expect(findForbidden(sheet.textContent ?? '')).toEqual([])
  })

  it('还没发到电脑的那条（离线记下）：照实说没有序号和校验码，状态是待提交', () => {
    show({ b: [queued('b')] })
    fireEvent.click(within(screen.getByTestId('session-records')).getByTestId('session-detail'))
    const sheet = screen.getByTestId('session-detail-sheet')
    expect(within(sheet).getByTestId('session-detail-ids').textContent).toBe('还没发到电脑，序号和校验码要等电脑记下以后才有。')
    expect(sheet.textContent).toContain('状态：已保存，待提交')
    expect(sheet.textContent).not.toContain('已记录')
  })

  it('每条一个“详情”；同步下来的日志列表照旧（序号只在日志自己的详情弹层里）', () => {
    show({ a: [sent('a', 1, 'aaaaaaaa11')], b: [queued('b')] })
    expect(within(screen.getByTestId('session-records')).getAllByTestId('session-detail')).toHaveLength(2)
    expect(screen.getAllByTestId('decision-day').length).toBeGreaterThan(0)
  })
})
