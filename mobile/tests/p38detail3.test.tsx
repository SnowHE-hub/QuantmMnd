import { fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { RecordEntry, Records } from '../src/data/recorder'
import type { Bundle } from '../src/data/snapshot'
import { EXAMPLE } from '../src/fixtures'
import { withFile } from '../src/fixtures/build'
import { Decisions, sessionDate } from '../src/pages/Decisions'
import { NOW_OK, ONLINE, P, ZONE, clockOf, findForbidden } from './helpers'

// 设计第二轮 · 批次 3：P3-8（批次 1 遗留；预登记第 4 节），和“刚在手机上记的”并进当天时间线（主控 11-21；预登记第 19 节）。
// 这次在手机上记的每条，分到当天的时间线里；右端标“待提交”或“已记录”；点开详情弹层才有序号和校验码。
// 示例日志里有 11-24（2 条）和 11-23（没有记录）两天。

const req = (idem: string, itemId: string): RecordEntry['req'] =>
  ({ idem, item_id: itemId, view_ref: { ref: '0123456789abcdef', kind: 'card' }, did: '照做', client: 'test' }) as unknown as RecordEntry['req']
const sent = (idem: string, itemId: string, seq: number, hash: string): RecordEntry =>
  ({
    state: 'sent',
    req: req(idem, itemId),
    receipt: { seq, hash, recorded_at: '2026-11-26T05:12:00+08:00', timing: '结果可见前', seen: true, n: 1, batch_n: 1, items: [{ item_id: itemId }] },
  }) as unknown as RecordEntry
const queued = (idem: string, itemId: string): RecordEntry => ({ state: 'queued', req: req(idem, itemId) }) as unknown as RecordEntry

const show = (records: Records, b: Bundle = EXAMPLE.OK) =>
  render(<Decisions bundle={b} clock={clockOf(b, NOW_OK)} sync={ONLINE} localZone={ZONE} secure="ok" records={records} />)
const dayOf = (label: string) => screen.getAllByTestId('decision-day').find((d) => d.textContent!.includes(label))!

describe('P3-8：详情里有序号和校验码', () => {
  it('已记录的那条：行上看不到序号、校验码；点开能看到，弹层不是“电脑上的原话”', () => {
    show({ a: [sent('a', '2026-11-24:paper_orders:600000.SH:buy', 1234, 'abcdef0123456789')] })
    const row = screen.getByTestId('session-record')
    expect(row.textContent).not.toContain('1234')
    expect(row.textContent).not.toContain('abcdef01')
    fireEvent.click(within(row).getByTestId('session-detail'))
    const sheet = screen.getByTestId('session-detail-sheet')
    expect(within(sheet).getByTestId('session-detail-ids').textContent).toBe('序号 1234 · 校验码 abcdef01')
    expect(sheet.textContent).toContain('状态：已记录')
    expect(sheet.textContent).toContain('电脑记下的时间：北京 11-26 05:12')
    expect(sheet.hasAttribute('data-raw')).toBe(false)
    expect(findForbidden(sheet.textContent ?? '')).toEqual([])
  })

  it('还没发到电脑的那条：照实说没有序号和校验码，状态是待提交', () => {
    show({ b: [queued('b', '2026-11-24:paper_orders:600000.SH:buy')] })
    fireEvent.click(within(screen.getByTestId('session-record')).getByTestId('session-detail'))
    const sheet = screen.getByTestId('session-detail-sheet')
    expect(within(sheet).getByTestId('session-detail-ids').textContent).toBe('还没发到电脑，序号和校验码要等电脑记下以后才有。')
    expect(sheet.textContent).toContain('状态：已保存，待提交')
  })
})

describe('预登记第 19 节：并进当天时间线', () => {
  it('已记录、待提交两条都在 11-24 的时间线最上面；标签分别是“已记录”“待提交”（后者是警告标签）；页面上没有“刚在手机上记的”', () => {
    show({
      a: [sent('a', '2026-11-24:paper_orders:600000.SH:buy', 9, 'aaaaaaaa11')],
      b: [queued('b', '2026-11-24:paper_orders:000001.SZ:sell')],
    })
    const day = dayOf('11-24')
    const rows = Array.from(within(day).getByTestId('day-timeline').children)
    expect(rows.map((r) => r.getAttribute('data-testid'))).toEqual(['session-record', 'session-record', 'decision-item', 'decision-item'])
    const tags = within(day).getAllByTestId('session-tag')
    expect(tags.map((t) => t.textContent)).toEqual(['已记录', '待提交'])
    expect(tags[1].firstElementChild!.getAttribute('class')).toMatch(/warn/)
    expect(tags[0].firstElementChild!.getAttribute('class')).not.toMatch(/warn/)
    for (const r of within(day).getAllByTestId('session-detail')) {
      expect(r.className).toContain('min-h-14')
      expect(r.className).toContain('border-l-2')
    }
    expect(screen.getByTestId('decisions').textContent).not.toContain('刚在手机上记的')
    expect(screen.queryByTestId('session-records')).toBeNull()
  })

  it('日期不在日志里的那条（11-25）：另起一张卡，排在最前面，头部写“1 条 · 待提交”', () => {
    show({ c: [queued('c', '2026-11-25:paper_orders:600000.SH:buy')] })
    const days = screen.getAllByTestId('decision-day')
    expect(days[0].getAttribute('data-session-only')).toBe('1')
    expect(days[0].textContent).toContain('11-25')
    expect(within(days[0]).getByTestId('day-summary').textContent).toBe('1 条 · 待提交')
    expect(within(days[0]).getAllByTestId('session-record')).toHaveLength(1)
  })

  it('编号不以日期开头（pv:…）的那条：分到日志里最新的那一天（11-24）', () => {
    expect(sessionDate('pv:3fa9c1d2e4b5a6f7:r01', '2026-11-24')).toBe('2026-11-24')
    expect(sessionDate('2026-11-20:brain:x:y', '2026-11-24')).toBe('2026-11-20')
    expect(sessionDate('pv:x', null)).toBeNull()
    show({ d: [sent('d', 'pv:3fa9c1d2e4b5a6f7:r01', 3, 'bbbbbbbb')] })
    expect(within(dayOf('11-24')).getAllByTestId('session-record')).toHaveLength(1)
  })

  it('日志文件缺失时，这次在手机上记的照样列出', () => {
    const b = withFile(EXAMPLE.OK, `${P}/me/decisions.json`, null)
    show({ e: [queued('e', '2026-11-25:paper_orders:600000.SH:buy')] }, b)
    expect(screen.getAllByTestId('session-record')).toHaveLength(1)
    expect(screen.getByTestId('day-summary').textContent).toBe('1 条 · 待提交')
  })

  it('合并卡只写进一部分（应有 30 条，只写进 1 条）：不标“已记录”，标“没记完”，下面照旧写“只记上了 1 / 30 项”', () => {
    const id = '2026-11-24:paper_orders:600000.SH:buy'
    render(
      <Decisions bundle={EXAMPLE.OK} clock={clockOf(EXAMPLE.OK, NOW_OK)} sync={ONLINE} localZone={ZONE} secure="ok" records={{ a: [sent('a', id, 5, 'cccccccc')] }} expected={{ [id]: 30 }} />,
    )
    const row = screen.getByTestId('session-record')
    expect(within(row).getByTestId('session-tag').textContent).toBe('没记完')
    expect(row.textContent).not.toContain('已记录')
    expect(within(row).getByTestId('receipt').dataset.state).toBe('partial')
    expect(within(row).getByTestId('receipt').textContent).toContain('只记上了 1 / 30 项')
  })
})
