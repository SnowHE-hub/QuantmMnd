import { act, renderHook, render, screen, within, fireEvent } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { ActionRequest, Card } from '../src/contract/types'
import { GatewayError, MockGateway, newIdem } from '../src/data/gateway'
import { useRecorder } from '../src/data/recorder'
import { TodayCard } from '../src/components/TodayCard'
import { findForbidden, fixture } from './helpers'

const cards = (): Card[] => fixture('ok').data!.cards
const personal = (): Card => cards()[1]

function gw(now: string) {
  return new MockGateway(cards, () => new Date(now))
}

function req(over: Partial<ActionRequest> = {}): ActionRequest {
  const c = personal()
  return { idem: newIdem(), item_id: c.item_id, view_ref: c.view_ref, did: '不照做', client: '0.1.0', ...over }
}

describe('模拟网关（按契约 4.6 节和验收测试 6、7、8 的口径）', () => {
  it('回执带序号、哈希前 8 位、时刻、时机、是否有显示回执', async () => {
    const g = gw('2026-11-26T08:41:00+08:00')
    const r = (await g.act(req())).data!
    expect(r.seq).toBe(143)
    expect(r.hash).toMatch(/^[0-9a-f]{8}$/)
    expect(r.recorded_at).toBe('2026-11-26T08:41:00+08:00')
    expect(r.timing).toBe('结果可见前')
    expect(r.seen).toBe(false)
  })

  it('时机只由服务器时钟决定：结果可见前、结果可见后、late', async () => {
    expect((await gw('2026-11-26T09:24:59+08:00').act(req())).data!.timing).toBe('结果可见前')
    expect((await gw('2026-11-26T09:25:00+08:00').act(req())).data!.timing).toBe('结果可见后')
    expect((await gw('2026-11-27T15:00:00+08:00').act(req())).data!.timing).toBe('late')
  })

  it('请求体带任何时间字段都被拒', async () => {
    const g = gw('2026-11-26T08:41:00+08:00')
    for (const k of ['recorded_at', 'ts', 'time', 'timestamp', 'client_time']) {
      await expect(g.act({ ...req(), [k]: '2026-11-26T08:00:00+08:00' } as ActionRequest)).rejects.toBeInstanceOf(GatewayError)
    }
    expect(g.log.filter((l) => l.kind === 'act')).toHaveLength(0)
  })

  it('同一个 idem 并发提交 5 次，只记 1 条，返回同一个结果', async () => {
    const g = gw('2026-11-26T08:41:00+08:00')
    const r = req()
    const all = await Promise.all([1, 2, 3, 4, 5].map(() => g.act(r)))
    expect(new Set(all.map((x) => x.data!.seq)).size).toBe(1)
    expect(g.log.filter((l) => l.kind === 'act')).toHaveLength(1)
  })

  it('不存在的 item_id、对不上的 view_ref 都被拒', async () => {
    const g = gw('2026-11-26T08:41:00+08:00')
    await expect(g.act(req({ item_id: 'pv:nope:r01' }))).rejects.toBeInstanceOf(GatewayError)
    await expect(g.act(req({ view_ref: { ref_kind: 'view', ref: 'ffff' } }))).rejects.toBeInstanceOf(GatewayError)
    await expect(g.seen({ ref_kind: 'view', ref: 'ffff', item_id: personal().item_id, client: 'x' })).rejects.toBeInstanceOf(GatewayError)
  })

  it('部分照做必须带 0 到 1 之间的比例', async () => {
    const g = gw('2026-11-26T08:41:00+08:00')
    await expect(g.act(req({ did: '部分照做' }))).rejects.toBeInstanceOf(GatewayError)
    await expect(g.act(req({ did: '部分照做', fraction: 1 }))).rejects.toBeInstanceOf(GatewayError)
    expect((await g.act(req({ did: '部分照做', fraction: 0.5 }))).status).toBe('ok')
  })

  it('拒绝时的说明是固定文字，不回显请求内容，也没有禁用词', async () => {
    const g = gw('2026-11-26T08:41:00+08:00')
    const err = await g.act(req({ item_id: 'SECRET-ITEM' })).catch((e: GatewayError) => e)
    expect((err as GatewayError).message).not.toContain('SECRET-ITEM')
    expect(findForbidden((err as GatewayError).message)).toEqual([])
  })
})

describe('记录器', () => {
  it('请求体只有契约里的字段，没有任何时间字段', async () => {
    const g = gw('2026-11-26T08:41:00+08:00')
    const { result } = renderHook(() => useRecorder(g, true))
    await act(async () => {
      await result.current.commit(personal(), { did: '不照做', falsify_code: 'below_ma20', confidence: '中' })
    })
    const body = g.log.find((l) => l.kind === 'act')!.body as Record<string, unknown>
    expect(Object.keys(body).sort()).toEqual(['client', 'confidence', 'did', 'falsify_code', 'idem', 'item_id', 'view_ref'])
    expect(body.view_ref).toEqual(personal().view_ref)
    expect(String(body.idem)).toMatch(/^[0-9a-f]{32}$/)
  })

  it('显示回执先于动作发出，回执里不带停留时长', async () => {
    const g = gw('2026-11-26T08:41:00+08:00')
    const { result } = renderHook(() => useRecorder(g, true))
    await act(async () => {
      result.current.markSeen(personal())
      result.current.markSeen(personal())
      await result.current.commit(personal(), { did: '照做' })
    })
    expect(g.log.map((l) => l.kind)).toEqual(['seen', 'act'])
    expect(Object.keys(g.log[0].body as object).sort()).toEqual(['client', 'item_id', 'ref', 'ref_kind'])
    const entry = result.current.records[personal().item_id][0]
    expect(entry.state).toBe('sent')
    expect(entry.state === 'sent' && entry.receipt.seen).toBe(true)
  })

  it('显示回执在路上还没确认时，动作要等它确认之后才发', async () => {
    const inner = gw('2026-11-26T08:41:00+08:00')
    const order: string[] = []
    const slow = {
      seen: (r: Parameters<typeof inner.seen>[0]) =>
        new Promise<Awaited<ReturnType<typeof inner.seen>>>((resolve) =>
          setTimeout(() => {
            order.push('seen-confirmed')
            resolve(inner.seen(r))
          }, 30),
        ),
      act: (r: ActionRequest) => {
        order.push('act-sent')
        return inner.act(r)
      },
    }
    const { result } = renderHook(() => useRecorder(slow, true))
    await act(async () => {
      result.current.markSeen(personal())
      await result.current.commit(personal(), { did: '照做' })
    })
    expect(order).toEqual(['seen-confirmed', 'act-sent'])
    const entry = result.current.records[personal().item_id][0]
    expect(entry.state === 'sent' && entry.receipt.seen).toBe(true)
  })

  it('没有显示回执的动作照样记，回执如实标出', async () => {
    const g = gw('2026-11-26T08:41:00+08:00')
    const { result } = renderHook(() => useRecorder(g, true))
    await act(async () => {
      await result.current.commit(personal(), { did: '照做' })
    })
    const entry = result.current.records[personal().item_id][0]
    expect(entry.state === 'sent' && entry.receipt.seen).toBe(false)
  })

  it('再记一条：两条都保留', async () => {
    const g = gw('2026-11-26T08:41:00+08:00')
    const { result } = renderHook(() => useRecorder(g, true))
    await act(async () => {
      await result.current.commit(personal(), { did: '照做' })
      await result.current.commit(personal(), { did: '不照做' })
    })
    const list = result.current.records[personal().item_id]
    expect(list.map((e) => e.req.did)).toEqual(['照做', '不照做'])
    expect(list.map((e) => e.state === 'sent' && e.receipt.seq)).toEqual([143, 144])
  })

  it('离线：进待发队列，回执排在动作前面，什么都没有发出', async () => {
    const g = gw('2026-11-26T08:41:00+08:00')
    const { result } = renderHook(() => useRecorder(g, false))
    await act(async () => {
      result.current.markSeen(personal())
      await result.current.commit(personal(), { did: '照做' })
    })
    expect(g.log).toHaveLength(0)
    expect(result.current.records[personal().item_id][0].state).toBe('queued')
    expect(result.current.pendingQueue.current.map((q) => q.kind)).toEqual(['seen', 'act'])
  })

  it('被网关拒绝：显示固定原因，不算已记录', async () => {
    const g = gw('2026-11-26T08:41:00+08:00')
    const { result } = renderHook(() => useRecorder(g, true))
    const ghost = { ...personal(), item_id: 'pv:gone:r01' }
    await act(async () => {
      await result.current.commit(ghost, { did: '照做' })
    })
    const e = result.current.records['pv:gone:r01'][0]
    expect(e.state).toBe('rejected')
  })
})

describe('卡片上的回执', () => {
  const now = new Date('2026-11-26T08:41:00+08:00')
  const base = { now, stale: false, offline: false, onPick: () => undefined }

  it('已记录：序号、哈希、北京时刻、时机、有没有显示回执、记了什么', () => {
    const c = personal()
    render(
      <TodayCard
        {...base}
        card={c}
        entries={[
          {
            state: 'sent',
            req: { idem: 'a', item_id: c.item_id, view_ref: c.view_ref, did: '不照做', confidence: '中', falsify_code: 'below_ma20', client: 'x' },
            receipt: { seq: 143, hash: '7f2a91c0', recorded_at: '2026-11-26T08:41:00+08:00', timing: '结果可见前', seen: true },
          },
        ]}
      />,
    )
    const r = screen.getByTestId('receipt').textContent!
    expect(r).toContain('已记录 · 第 143 条 · 7f2a91c0')
    expect(r).toContain('北京 08:41 · 结果可见前 · 已有显示回执')
    expect(r).toContain('你的记录：不照做 · 跌破 MA20 · 信心中')
    expect(screen.getByTestId('today-card').textContent).toContain('账本只追加。再记一条时两条都保留。')
    // 记过之后按钮收起，要再记得先点"再记一条"
    expect(within(screen.getByTestId('today-card')).queryByText('照做')).toBeNull()
    fireEvent.click(screen.getByText('改主意了？再记一条 ›'))
    expect(within(screen.getByTestId('today-card')).getByText('照做')).toBeTruthy()
  })

  it('late 和没有显示回执都如实写出', () => {
    const c = personal()
    render(
      <TodayCard
        {...base}
        card={c}
        entries={[
          {
            state: 'sent',
            req: { idem: 'a', item_id: c.item_id, view_ref: c.view_ref, did: '部分照做', fraction: 0.25, client: 'x' },
            receipt: { seq: 150, hash: '00ab12cd', recorded_at: '2026-11-27T15:10:00+08:00', timing: 'late', seen: false },
          },
        ]}
      />,
    )
    const r = screen.getByTestId('receipt').textContent!
    expect(r).toContain('已记为 late，不进主指标')
    expect(r).toContain('没有看到显示回执')
    expect(r).toContain('部分照做（25%）')
  })

  it('待发：写明尚未写入账本', () => {
    const c = personal()
    render(<TodayCard {...base} offline card={c} entries={[{ state: 'queued', req: { idem: 'a', item_id: c.item_id, view_ref: c.view_ref, did: '照做', client: 'x' } }]} />)
    const r = screen.getByTestId('receipt')
    expect(r.dataset.state).toBe('queued')
    expect(r.textContent).toContain('尚未写入账本')
  })

  it('被拒：写明没有记录', () => {
    const c = personal()
    render(<TodayCard {...base} card={c} entries={[{ state: 'rejected', reason: '这一项的版本对不上，没有记录', req: { idem: 'a', item_id: c.item_id, view_ref: c.view_ref, did: '照做', client: 'x' } }]} />)
    expect(screen.getByTestId('receipt').textContent).toBe('没有记录：这一项的版本对不上，没有记录')
  })
})
