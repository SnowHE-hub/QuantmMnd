import { act, fireEvent, render, renderHook, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { ActionRequest } from '../src/contract/types'
import { TodayCard } from '../src/components/TodayCard'
import { GatewayError, MockGateway, newIdem, type Gateway, type KnownItem } from '../src/data/gateway'
import { useRecorder } from '../src/data/recorder'
import type { UiCard } from '../src/data/today'
import { EXAMPLE } from '../src/fixtures'
import { NOW_OK, findForbidden, modelOf } from './helpers'

const cards = (): UiCard[] => modelOf(EXAMPLE.OK, NOW_OK).cards
const merged = (): UiCard => cards()[0]
const personal = (): UiCard => cards()[1]
const known = (): KnownItem[] => cards().map((c) => ({ item_id: c.item_id, view_ref: c.view_ref, result_visible_at: c.result_visible_at, act_deadline: c.act_deadline, n_items: c.n_items }))

function gw(now: string) {
  return new MockGateway(known, () => new Date(now))
}

function req(over: Partial<ActionRequest> = {}): ActionRequest {
  const c = personal()
  return { idem: newIdem(), item_id: c.item_id, view_ref: c.view_ref, did: '不照做', client: '0.1.0', ...over }
}

const T = '2026-11-26T08:41:00+08:00'

describe('模拟网关（契约 4.6、增补 W3、W4、W13.2）', () => {
  it('回执带序号、哈希前 8 位、时刻、时机、是否有显示回执', async () => {
    const r = (await gw(T).act(req())).data!
    expect(r.seq).toBe(143)
    expect(r.hash).toMatch(/^[0-9a-f]{8}$/)
    expect(r.recorded_at).toBe(T)
    expect(r.timing).toBe('结果可见前')
    expect(r.seen).toBe(false)
    expect(r.batch_n).toBeUndefined()
  })

  it('时机只由服务器时钟决定：结果可见前、结果可见后、late（截止是下一交易日北京 15:00）', async () => {
    expect((await gw('2026-11-26T09:24:59+08:00').act(req())).data!.timing).toBe('结果可见前')
    expect((await gw('2026-11-26T09:25:00+08:00').act(req())).data!.timing).toBe('结果可见后')
    expect((await gw('2026-11-26T15:00:00+08:00').act(req())).data!.timing).toBe('late')
  })

  it('请求体带任何时间字段或契约之外的字段都被拒，包括自由文字', async () => {
    const g = gw(T)
    for (const k of ['recorded_at', 'ts', 'time', 'timestamp', 'client_time', 'note', 'falsify', 'dwell_ms']) {
      await expect(g.act({ ...req(), [k]: 'x' } as ActionRequest)).rejects.toBeInstanceOf(GatewayError)
    }
    expect(g.log.filter((l) => l.kind === 'act')).toHaveLength(0)
  })

  it('幂等编号不是 32 位小写十六进制的被拒', async () => {
    const g = gw(T)
    for (const idem of ['abc', 'ABCDEF0123456789ABCDEF0123456789', '0123456789abcdef0123456789abcdeg', '']) {
      await expect(g.act(req({ idem }))).rejects.toBeInstanceOf(GatewayError)
    }
  })

  it('同一个 idem 并发提交 5 次，只记 1 条，返回同一个结果', async () => {
    const g = gw(T)
    const r = req()
    const all = await Promise.all([1, 2, 3, 4, 5].map(() => g.act(r)))
    expect(new Set(all.map((x) => x.data!.seq)).size).toBe(1)
    expect(g.log.filter((l) => l.kind === 'act')).toHaveLength(1)
  })

  it('不存在的 item_id、对不上的 view_ref 都被拒', async () => {
    const g = gw(T)
    await expect(g.act(req({ item_id: 'pv:nope:r01' }))).rejects.toBeInstanceOf(GatewayError)
    await expect(g.act(req({ view_ref: { ref_kind: 'view', ref: 'ffff' } }))).rejects.toBeInstanceOf(GatewayError)
    await expect(g.seen({ ref_kind: 'view', ref: 'ffff', item_id: personal().item_id, client: 'x' })).rejects.toBeInstanceOf(GatewayError)
  })

  it('证伪代码只收增补 W4 的四个；旧的取值被拒', async () => {
    const g = gw(T)
    for (const c of ['below_ma20', 'underperform_pool_20d', 'downgrade_event', 'earnings_miss'] as const) {
      expect((await g.act(req({ falsify_code: c }))).status).toBe('ok')
    }
    await expect(g.act(req({ falsify_code: 'lag_pool_20d' as never }))).rejects.toBeInstanceOf(GatewayError)
  })

  it('部分照做必须带 0 到 1 之间的比例；别的动作不能带比例', async () => {
    const g = gw(T)
    await expect(g.act(req({ did: '部分照做' }))).rejects.toBeInstanceOf(GatewayError)
    await expect(g.act(req({ did: '部分照做', fraction: 1 }))).rejects.toBeInstanceOf(GatewayError)
    await expect(g.act(req({ did: '照做', fraction: 0.5 }))).rejects.toBeInstanceOf(GatewayError)
    expect((await g.act(req({ did: '部分照做', fraction: 0.5 }))).status).toBe('ok')
  })

  it('合并卡：用卡片编号提交一次，由服务器展开成 30 条，序号连续；重放不新增', async () => {
    const g = gw(T)
    const m = merged()
    const r = req({ item_id: m.item_id, view_ref: m.view_ref, did: '照做' })
    const first = (await g.act(r)).data!
    expect(first.batch_n).toBe(30)
    expect(first.seq).toBe(143)
    const again = (await g.act(r)).data!
    expect(again).toEqual(first)
    const next = (await g.act(req())).data!
    expect(next.seq).toBe(173)
    expect(next.batch_n).toBeUndefined()
  })

  it('合并卡的显示回执用卡片编号，一张卡一条', async () => {
    const g = gw(T)
    const m = merged()
    await g.seen({ ref_kind: m.view_ref.ref_kind, ref: m.view_ref.ref, item_id: m.item_id, client: 'x' })
    expect((g.log[0].body as { item_id: string }).item_id).toBe('card:2026-11-25:paper_orders')
    expect((await g.act(req({ item_id: m.item_id, view_ref: m.view_ref }))).data!.seen).toBe(true)
  })

  it('拒绝时的说明是固定文字，不回显请求内容，也没有禁用词', async () => {
    const err = await gw(T)
      .act(req({ item_id: 'SECRET-ITEM' }))
      .catch((e: GatewayError) => e)
    expect((err as GatewayError).message).not.toContain('SECRET-ITEM')
    expect(findForbidden((err as GatewayError).message)).toEqual([])
  })
})

/** 回执慢一拍才确认的网关，用来看先后顺序 */
function slowGateway(inner: MockGateway, order: string[]): Gateway {
  return {
    seen: (r) =>
      new Promise((resolve, reject) =>
        setTimeout(() => {
          order.push(`seen-confirmed:${r.item_id}`)
          inner.seen(r).then(resolve, reject)
        }, 20),
      ),
    act: (r) => {
      order.push(`act-sent:${r.item_id}`)
      return inner.act(r)
    },
  }
}

describe('记录器', () => {
  it('请求体只有契约里的字段，没有任何时间字段，没有自由文字', async () => {
    const g = gw(T)
    const { result } = renderHook(() => useRecorder(g, true))
    await act(async () => {
      await result.current.commit(personal(), { did: '不照做', falsify_code: 'below_ma20', confidence: '中' })
    })
    const body = g.log.find((l) => l.kind === 'act')!.body as Record<string, unknown>
    expect(Object.keys(body).sort()).toEqual(['client', 'confidence', 'did', 'falsify_code', 'idem', 'item_id', 'view_ref'])
    expect(body.view_ref).toEqual(personal().view_ref)
    expect(String(body.idem)).toMatch(/^[0-9a-f]{32}$/)
  })

  it('显示回执先于动作发出并等到确认；回执里不带停留时长', async () => {
    const inner = gw(T)
    const order: string[] = []
    const { result } = renderHook(() => useRecorder(slowGateway(inner, order), true))
    await act(async () => {
      result.current.markSeen(personal())
      result.current.markSeen(personal())
      await result.current.commit(personal(), { did: '照做' })
    })
    expect(order).toEqual([`seen-confirmed:${personal().item_id}`, `act-sent:${personal().item_id}`])
    expect(inner.log.map((l) => l.kind)).toEqual(['seen', 'act'])
    expect(Object.keys(inner.log[0].body as object).sort()).toEqual(['client', 'item_id', 'ref', 'ref_kind'])
    const entry = result.current.records[personal().item_id][0]
    expect(entry.state === 'sent' && entry.receipt.seen).toBe(true)
  })

  it('主控裁决：之前没有发过回执的卡（陈旧页上记 late 就是这种），提交时先对当前这一版补发回执，确认后才发动作', async () => {
    const inner = gw('2026-11-27T10:00:00+08:00')
    const order: string[] = []
    const { result } = renderHook(() => useRecorder(slowGateway(inner, order), true))
    await act(async () => {
      await result.current.commit(personal(), { did: '照做' })
    })
    expect(order).toEqual([`seen-confirmed:${personal().item_id}`, `act-sent:${personal().item_id}`])
    const seenBody = inner.log[0].body as { ref: string; item_id: string }
    expect(seenBody.ref).toBe(personal().view_ref.ref)
    const entry = result.current.records[personal().item_id][0]
    expect(entry.state === 'sent' && entry.receipt.timing).toBe('late')
    expect(entry.state === 'sent' && entry.receipt.seen).toBe(true)
  })

  it('回执没发成不挡记录：动作照样发出，回执如实标没有看到', async () => {
    const inner = gw(T)
    const failing: Gateway = { seen: () => Promise.reject(new Error('x')), act: (r) => inner.act(r) }
    const { result } = renderHook(() => useRecorder(failing, true))
    await act(async () => {
      await result.current.commit(personal(), { did: '照做' })
    })
    const entry = result.current.records[personal().item_id][0]
    expect(entry.state === 'sent' && entry.receipt.seen).toBe(false)
  })

  it('再记一条：两条都保留', async () => {
    const g = gw(T)
    const { result } = renderHook(() => useRecorder(g, true))
    await act(async () => {
      await result.current.commit(personal(), { did: '照做' })
      await result.current.commit(personal(), { did: '不照做' })
    })
    const list = result.current.records[personal().item_id]
    expect(list.map((e) => e.req.did)).toEqual(['照做', '不照做'])
    expect(list.map((e) => e.state === 'sent' && e.receipt.seq)).toEqual([143, 144])
    expect(g.log.filter((l) => l.kind === 'seen')).toHaveLength(1)
  })

  it('离线：进待发队列，回执排在动作前面，什么都没有发出', async () => {
    const g = gw(T)
    const { result } = renderHook(() => useRecorder(g, false))
    await act(async () => {
      await result.current.commit(personal(), { did: '照做' })
      await result.current.commit(merged(), { did: '不照做' })
    })
    expect(g.log).toHaveLength(0)
    expect(result.current.records[personal().item_id][0].state).toBe('queued')
    expect(result.current.pendingQueue.current.map((q) => q.kind)).toEqual(['seen', 'act', 'seen', 'act'])
    expect(result.current.queued).toBe(4)
  })

  it('恢复联网后自动补发：按入队顺序，回执确认之后才发它后面的动作；待发变成已记录', async () => {
    const inner = gw(T)
    const order: string[] = []
    const slow = slowGateway(inner, order)
    const { result, rerender } = renderHook(({ online }) => useRecorder(slow, online), { initialProps: { online: false } })
    await act(async () => {
      await result.current.commit(personal(), { did: '照做' })
      await result.current.commit(merged(), { did: '不照做' })
    })
    expect(order).toEqual([])
    act(() => rerender({ online: true }))
    await act(async () => {
      await new Promise((r) => setTimeout(r, 120))
    })
    expect(order).toEqual([
      `seen-confirmed:${personal().item_id}`,
      `act-sent:${personal().item_id}`,
      `seen-confirmed:${merged().item_id}`,
      `act-sent:${merged().item_id}`,
    ])
    expect(result.current.queued).toBe(0)
    const p = result.current.records[personal().item_id][0]
    const m = result.current.records[merged().item_id][0]
    expect(p.state === 'sent' && p.receipt.seen).toBe(true)
    expect(m.state === 'sent' && m.receipt.batch_n).toBe(30)
  })

  it('补发途中又断网：停在原地，剩下的留在队列里，不丢不重', async () => {
    const inner = gw(T)
    const { result, rerender } = renderHook(({ online }) => useRecorder(inner, online), { initialProps: { online: false } })
    await act(async () => {
      await result.current.commit(personal(), { did: '照做' })
    })
    act(() => rerender({ online: true }))
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20))
    })
    act(() => rerender({ online: false }))
    await act(async () => {
      await result.current.commit(personal(), { did: '不照做' })
    })
    expect(inner.log.filter((l) => l.kind === 'act')).toHaveLength(1)
    expect(result.current.queued).toBe(1)
    act(() => rerender({ online: true }))
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20))
    })
    expect(inner.log.filter((l) => l.kind === 'act')).toHaveLength(2)
    expect(inner.log.filter((l) => l.kind === 'seen')).toHaveLength(1)
    expect(result.current.queued).toBe(0)
  })

  it('被网关拒绝：显示固定原因，不算已记录', async () => {
    const g = gw(T)
    const { result } = renderHook(() => useRecorder(g, true))
    const ghost = { ...personal(), item_id: 'pv:gone:r01' }
    await act(async () => {
      await result.current.commit(ghost, { did: '照做' })
    })
    expect(result.current.records['pv:gone:r01'][0].state).toBe('rejected')
  })
})

describe('卡片上的回执', () => {
  const now = new Date(T)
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
            receipt: { seq: 143, hash: '7f2a91c0', recorded_at: T, timing: '结果可见前', seen: true },
          },
        ]}
      />,
    )
    const r = screen.getByTestId('receipt').textContent!
    expect(r).toContain('已记录 · 第 143 条 · 7f2a91c0')
    expect(r).toContain('北京 08:41 · 结果可见前 · 已有显示回执')
    expect(r).toContain('你的记录：不照做 · 跌破 MA20 · 信心中')
    expect(screen.getByTestId('today-card').textContent).toContain('账本只追加。再记一条时两条都保留。')
    expect(within(screen.getByTestId('today-card')).queryByText('照做')).toBeNull()
    fireEvent.click(screen.getByText('改主意了？再记一条 ›'))
    expect(within(screen.getByTestId('today-card')).getByText('照做')).toBeTruthy()
  })

  it('合并卡的回执写明一次记了几条', () => {
    const c = merged()
    render(
      <TodayCard
        {...base}
        card={c}
        entries={[
          {
            state: 'sent',
            req: { idem: 'a', item_id: c.item_id, view_ref: c.view_ref, did: '照做', client: 'x' },
            receipt: { seq: 143, hash: '7f2a91c0', recorded_at: T, timing: '结果可见前', seen: true, batch_n: 30 },
          },
        ]}
      />,
    )
    expect(screen.getByTestId('receipt').textContent).toContain('已记录 · 第 143 到 172 条（共 30 条） · 7f2a91c0')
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

  it('待发：写明尚未写入账本，关掉应用就没了', () => {
    const c = personal()
    render(<TodayCard {...base} offline card={c} entries={[{ state: 'queued', req: { idem: 'a', item_id: c.item_id, view_ref: c.view_ref, did: '照做', client: 'x' } }]} />)
    const r = screen.getByTestId('receipt')
    expect(r.dataset.state).toBe('queued')
    expect(r.textContent).toContain('尚未写入账本')
    expect(r.textContent).toContain('关掉应用，待发的记录就没了')
  })

  it('被拒：写明没有记录', () => {
    const c = personal()
    render(<TodayCard {...base} card={c} entries={[{ state: 'rejected', reason: '这一项的版本对不上，没有记录', req: { idem: 'a', item_id: c.item_id, view_ref: c.view_ref, did: '照做', client: 'x' } }]} />)
    expect(screen.getByTestId('receipt').textContent).toBe('没有记录：这一项的版本对不上，没有记录')
  })
})
