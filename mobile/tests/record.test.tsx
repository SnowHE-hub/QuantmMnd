import { act, fireEvent, render, renderHook, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { ActionRequest } from '../src/contract/types'
import { TodayCard } from '../src/components/TodayCard'
import { GatewayError, MockGateway, knownFromBundle, newIdem, type Gateway } from '../src/data/gateway'
import { useRecorder } from '../src/data/recorder'
import type { UiCard } from '../src/data/today'
import { EXAMPLE } from '../src/fixtures'
import { NOW_OK, findForbidden, modelOf, receipt } from './helpers'

const cards = (): UiCard[] => modelOf(EXAMPLE.OK, NOW_OK).cards
const merged = (): UiCard => cards()[0]
const single = (): UiCard => cards()[1]
const KNOWN = knownFromBundle(EXAMPLE.OK)

function gw(now: string) {
  return new MockGateway(() => KNOWN, () => new Date(now))
}

function req(over: Partial<ActionRequest> = {}): ActionRequest {
  const c = single()
  return { idem: newIdem(), item_id: c.item_id, view_ref: c.view_ref, did: '不照做', client: '0.1.0', ...over }
}

const T = '2026-11-26T08:41:00+08:00'
const rejects = (p: Promise<unknown>, status: number, code?: string) => expect(p).rejects.toMatchObject(code ? { httpStatus: status, code } : { httpStatus: status })

describe('模拟网关：规则照后端网关（mobile_gateway.md 第 4 节）', () => {
  it('响应带序号、哈希前 8 位、时刻、时机、有没有回执、n、items、replay、receipt_where', async () => {
    const r = (await gw(T).act(req())).data!
    expect(r.seq).toBe(143)
    expect(r.hash).toMatch(/^[0-9a-f]{8}$/)
    expect(r.recorded_at).toBe(T)
    expect(r.timing).toBe('结果可见前')
    expect(r.seen).toBe(false)
    expect(r.n).toBe(1)
    expect(r.items).toEqual([{ item_id: single().item_id, seq: 143, hash: r.hash }])
    expect(r.replay).toBe(false)
    expect(r.receipt_where).toBe('网关日志')
  })

  it('时机只由服务器时钟决定；晚记的照样收下，标成 late', async () => {
    expect((await gw('2026-11-26T09:24:59+08:00').act(req())).data!.timing).toBe('结果可见前')
    expect((await gw('2026-11-26T09:25:00+08:00').act(req())).data!.timing).toBe('结果可见后')
    const late = await gw('2026-11-26T15:00:00+08:00').act(req())
    expect(late.status).toBe('ok')
    expect(late.data!.timing).toBe('late')
  })

  it('请求体带时间字段、uid 之类表外字段：422', async () => {
    const g = gw(T)
    for (const k of ['recorded_at', 'ts', 'time', 'timestamp', 'client_time', 'uid', 'dwell_ms', 'items']) {
      await rejects(g.act({ ...req(), [k]: 'x' } as ActionRequest), 422, 'fields')
    }
    await rejects(g.seen({ ref_kind: 'freeze', ref: single().view_ref.ref, item_id: single().item_id, client: 'x', dwell_ms: 1200 } as never), 422, 'fields')
    expect(g.log).toHaveLength(0)
  })

  it('幂等编号不是 32 位小写十六进制：422', async () => {
    const g = gw(T)
    for (const idem of ['abc', 'ABCDEF0123456789ABCDEF0123456789', '0123456789abcdef0123456789abcdeg', '']) await rejects(g.act(req({ idem })), 422)
  })

  it('同一个 idem 并发提交 5 次，只记 1 条；重放返回第一次的结果并标 replay', async () => {
    const g = gw(T)
    const r = req()
    const all = await Promise.all([1, 2, 3, 4, 5].map(() => g.act(r)))
    expect(new Set(all.map((x) => x.data!.seq)).size).toBe(1)
    expect(all.filter((x) => x.data!.replay)).toHaveLength(4)
    expect(g.log.filter((l) => l.kind === 'act')).toHaveLength(1)
  })

  it('同一个 idem 内容不同：409', async () => {
    const g = gw(T)
    const r = req()
    await g.act(r)
    await rejects(g.act({ ...r, did: '照做' }), 409, 'idem')
  })

  it('版本对不上、条目不存在、版本写法不对：422', async () => {
    const g = gw(T)
    await rejects(g.act(req({ item_id: '2026-11-25:brain:NOPE:提示' })), 422, 'version')
    await rejects(g.act(req({ view_ref: { ref_kind: 'freeze', ref: '0000000000000000' } })), 422, 'version')
    await rejects(g.act(req({ view_ref: { ref_kind: 'freeze', ref: 'ffff' } })), 422)
    await rejects(g.seen({ ref_kind: 'freeze', ref: '0000000000000000', item_id: single().item_id, client: 'x' }), 422, 'version')
  })

  it('pv: 开头的个人持仓行本阶段不能记：422', async () => {
    const g = gw(T)
    await rejects(g.act(req({ item_id: 'pv:3fa9c1d2e4b5a6f7:r01', view_ref: { ref_kind: 'view', ref: '3fa9c1d2e4b5a6f7' } })), 422, 'not_yet')
    await rejects(g.seen({ ref_kind: 'view', ref: '3fa9c1d2e4b5a6f7', item_id: 'pv:3fa9c1d2e4b5a6f7:r01', client: 'x' }), 422, 'not_yet')
  })

  it('空的合并卡不可记录：422', async () => {
    const empty = new MockGateway(
      () => [{ item_id: 'card:2026-11-19:paper_orders', view_ref: { ref_kind: 'freeze', ref: 'a1b2c3d4e5f60718' }, result_visible_at: T, act_deadline: T, members: [] }],
      () => new Date(T),
    )
    await rejects(empty.act(req({ item_id: 'card:2026-11-19:paper_orders', view_ref: { ref_kind: 'freeze', ref: 'a1b2c3d4e5f60718' } })), 422, 'empty_card')
  })

  it('证伪代码只收增补 W4 的四个', async () => {
    const g = gw(T)
    for (const c of ['below_ma20', 'underperform_pool_20d', 'downgrade_event', 'earnings_miss'] as const) expect((await g.act(req({ falsify_code: c }))).status).toBe('ok')
    await rejects(g.act(req({ falsify_code: 'lag_pool_20d' as never })), 422)
  })

  it('部分照做必须带 0 到 1 之间的比例；别的动作不能带比例', async () => {
    const g = gw(T)
    await rejects(g.act(req({ did: '部分照做', fraction: 1 })), 422)
    await rejects(g.act(req({ did: '照做', fraction: 0.5 })), 422)
    expect((await g.act(req({ did: '部分照做', fraction: 0.5 }))).status).toBe('ok')
  })

  it('合并卡：用卡片编号提交一次，服务器展开成 30 条，items 逐条列出', async () => {
    const g = gw(T)
    const m = merged()
    const r = (await g.act(req({ item_id: m.item_id, view_ref: m.view_ref, did: '照做' }))).data!
    expect(r.n).toBe(30)
    expect(r.items).toHaveLength(30)
    expect(r.items[0]).toMatchObject({ item_id: '2026-11-25:paper_orders:EX01:买入', seq: 143 })
    expect(r.items[29].seq).toBe(172)
    expect((await g.act(req())).data!.seq).toBe(173)
  })

  it('回执：一张卡一条；同一版本只记第一次，重复回传返回第一次的时刻；合并卡的回执也算条目的', async () => {
    const g = gw(T)
    const m = merged()
    const first = (await g.seen({ ref_kind: 'freeze', ref: m.view_ref.ref, item_id: m.item_id, client: '0.1.0' })).data!
    expect(first).toMatchObject({ rid: 1, first: true, where: '网关日志' })
    const again = (await g.seen({ ref_kind: 'freeze', ref: m.view_ref.ref, item_id: m.item_id, client: '0.1.0' })).data!
    expect(again).toMatchObject({ rid: 1, first: false, recorded_at: first.recorded_at })
    expect((await g.act(req({ item_id: m.item_id, view_ref: m.view_ref }))).data!.seen).toBe(true)
    // 条目级的动作没有条目级回执时，认卡片级的
    const member = '2026-11-25:paper_orders:EX01:买入'
    expect((await g.act(req({ item_id: member, view_ref: m.view_ref }))).data!.seen).toBe(true)
  })

  it('设备被吊销后一律 401，代号 revoked', async () => {
    const g = gw(T)
    g.revoked = true
    await rejects(g.act(req()), 401, 'revoked')
    await rejects(g.seen({ ref_kind: 'freeze', ref: single().view_ref.ref, item_id: single().item_id, client: 'x' }), 401, 'revoked')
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

const tick = (ms: number) => act(async () => void (await new Promise((r) => setTimeout(r, ms))))

describe('记录器', () => {
  it('请求体只有契约里的字段，没有任何时间字段，没有自由文字', async () => {
    const g = gw(T)
    const { result } = renderHook(() => useRecorder(g, true))
    await act(async () => {
      await result.current.commit(single(), { did: '不照做', falsify_code: 'below_ma20', confidence: '中' })
    })
    const body = g.log.find((l) => l.kind === 'act')!.body as Record<string, unknown>
    expect(Object.keys(body).sort()).toEqual(['client', 'confidence', 'did', 'falsify_code', 'idem', 'item_id', 'view_ref'])
    expect(body.view_ref).toEqual(single().view_ref)
    expect(String(body.idem)).toMatch(/^[0-9a-f]{32}$/)
  })

  it('显示回执先于动作发出并等到确认；回执里不带停留时长', async () => {
    const inner = gw(T)
    const order: string[] = []
    const { result } = renderHook(() => useRecorder(slowGateway(inner, order), true))
    await act(async () => {
      result.current.markSeen(single())
      result.current.markSeen(single())
      await result.current.commit(single(), { did: '照做' })
    })
    expect(order).toEqual([`seen-confirmed:${single().item_id}`, `act-sent:${single().item_id}`])
    expect(inner.log.map((l) => l.kind)).toEqual(['seen', 'act'])
    expect(Object.keys(inner.log[0].body as object).sort()).toEqual(['client', 'item_id', 'ref', 'ref_kind'])
    const entry = result.current.records[single().item_id][0]
    expect(entry.state === 'sent' && entry.receipt.seen).toBe(true)
  })

  it('主控裁决：之前没有发过回执的卡（陈旧页上记 late 就是这种），提交时先对当前这一版补发回执，确认后才发动作；服务器照样收下，标 late', async () => {
    const inner = gw('2026-11-27T10:00:00+08:00')
    const order: string[] = []
    const { result } = renderHook(() => useRecorder(slowGateway(inner, order), true))
    await act(async () => {
      await result.current.commit(merged(), { did: '照做' })
    })
    expect(order).toEqual([`seen-confirmed:${merged().item_id}`, `act-sent:${merged().item_id}`])
    const seenBody = inner.log[0].body as { ref: string; item_id: string }
    expect(seenBody.ref).toBe(merged().view_ref.ref)
    expect(seenBody.item_id).toBe('card:2026-11-25:paper_orders')
    const entry = result.current.records[merged().item_id][0]
    expect(entry.state === 'sent' && entry.receipt.timing).toBe('late')
    expect(entry.state === 'sent' && entry.receipt.seen).toBe(true)
    expect(entry.state === 'sent' && entry.receipt.n).toBe(30)
  })

  it('回执没发成不挡记录：动作照样发出，回执如实标没有看到', async () => {
    const inner = gw(T)
    const failing: Gateway = { seen: () => Promise.reject(new Error('x')), act: (r) => inner.act(r) }
    const { result } = renderHook(() => useRecorder(failing, true))
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    const entry = result.current.records[single().item_id][0]
    expect(entry.state === 'sent' && entry.receipt.seen).toBe(false)
  })

  it('再记一条：两条都保留', async () => {
    const g = gw(T)
    const { result } = renderHook(() => useRecorder(g, true))
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
      await result.current.commit(single(), { did: '不照做' })
    })
    const list = result.current.records[single().item_id]
    expect(list.map((e) => e.req.did)).toEqual(['照做', '不照做'])
    expect(list.map((e) => e.state === 'sent' && e.receipt.seq)).toEqual([143, 144])
    expect(g.log.filter((l) => l.kind === 'seen')).toHaveLength(1)
  })

  it('离线：进待发队列，回执排在动作前面，什么都没有发出', async () => {
    const g = gw(T)
    const { result } = renderHook(() => useRecorder(g, false))
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
      await result.current.commit(merged(), { did: '不照做' })
    })
    expect(g.log).toHaveLength(0)
    expect(result.current.records[single().item_id][0].state).toBe('queued')
    expect(result.current.pendingQueue.current.map((q) => q.kind)).toEqual(['seen', 'act', 'seen', 'act'])
    expect(result.current.queued).toBe(4)
  })

  it('恢复联网后自动补发：按入队顺序，回执确认之后才发它后面的动作；待发变成已记录', async () => {
    const inner = gw(T)
    const order: string[] = []
    const slow = slowGateway(inner, order)
    const { result, rerender } = renderHook(({ online }) => useRecorder(slow, online), { initialProps: { online: false } })
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
      await result.current.commit(merged(), { did: '不照做' })
    })
    expect(order).toEqual([])
    act(() => rerender({ online: true }))
    await tick(120)
    expect(order).toEqual([`seen-confirmed:${single().item_id}`, `act-sent:${single().item_id}`, `seen-confirmed:${merged().item_id}`, `act-sent:${merged().item_id}`])
    expect(result.current.queued).toBe(0)
    const p = result.current.records[single().item_id][0]
    const m = result.current.records[merged().item_id][0]
    expect(p.state === 'sent' && p.receipt.seen).toBe(true)
    expect(m.state === 'sent' && m.receipt.n).toBe(30)
  })

  it('补发途中又断网：停在原地，剩下的留在队列里，不丢不重', async () => {
    const inner = gw(T)
    const { result, rerender } = renderHook(({ online }) => useRecorder(inner, online), { initialProps: { online: false } })
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    act(() => rerender({ online: true }))
    await tick(20)
    act(() => rerender({ online: false }))
    await act(async () => {
      await result.current.commit(single(), { did: '不照做' })
    })
    expect(inner.log.filter((l) => l.kind === 'act')).toHaveLength(1)
    expect(result.current.queued).toBe(1)
    act(() => rerender({ online: true }))
    await tick(20)
    expect(inner.log.filter((l) => l.kind === 'act')).toHaveLength(2)
    expect(inner.log.filter((l) => l.kind === 'seen')).toHaveLength(1)
    expect(result.current.queued).toBe(0)
  })

  it('被网关拒绝：显示固定原因，不算已记录', async () => {
    const g = gw(T)
    const { result } = renderHook(() => useRecorder(g, true))
    const ghost = { ...single(), item_id: '2026-11-25:brain:GONE:提示' }
    await act(async () => {
      await result.current.commit(ghost, { did: '照做' })
    })
    const e = result.current.records[ghost.item_id][0]
    expect(e.state).toBe('rejected')
    expect(e.state === 'rejected' && e.reason).toBe('账本里没有这张卡的这个版本。先同步，再记录。')
  })

  it('收到 401 revoked：通知上层清空本地，待发队列清掉，之后的记录不再发出', async () => {
    const g = gw(T)
    let told = 0
    const { result, rerender } = renderHook(({ online }) => useRecorder(g, online, () => (told += 1)), { initialProps: { online: false } })
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
      await result.current.commit(merged(), { did: '照做' })
    })
    expect(result.current.queued).toBe(4)
    g.revoked = true
    act(() => rerender({ online: true }))
    await tick(30)
    expect(told).toBe(1)
    expect(result.current.queued).toBe(0)
    expect(g.log).toHaveLength(0)
    await act(async () => {
      await result.current.commit(single(), { did: '不照做' })
    })
    expect(g.log).toHaveLength(0)
    expect(told).toBe(1)
    const last = result.current.records[single().item_id].slice(-1)[0]
    expect(last.state === 'rejected' && last.reason).toContain('已被吊销')
  })

  it('别的拒绝（比如版本对不上）不触发清空', async () => {
    const g = gw(T)
    let told = 0
    const { result } = renderHook(() => useRecorder(g, true, () => (told += 1)))
    await act(async () => {
      await result.current.commit({ ...single(), item_id: '2026-11-25:brain:GONE:提示' }, { did: '照做' })
    })
    expect(told).toBe(0)
  })
})

describe('卡片上的回执', () => {
  const now = new Date(T)
  const base = { now, stale: false, offline: false, onPick: () => undefined }

  it('已记录：序号、哈希、北京时刻、时机、有没有显示回执、记了什么、回执记在哪里', () => {
    const c = single()
    render(
      <TodayCard
        {...base}
        card={c}
        entries={[{ state: 'sent', req: { idem: 'a', item_id: c.item_id, view_ref: c.view_ref, did: '不照做', confidence: '中', falsify_code: 'below_ma20', client: 'x' }, receipt: receipt() }]}
      />,
    )
    const r = screen.getByTestId('receipt').textContent!
    expect(r).toContain('已记录 · 第 143 条 · 7f2a91c0')
    expect(r).toContain('北京 08:41 · 结果可见前 · 已有显示回执')
    expect(r).toContain('你的记录：不照做 · 跌破 MA20 · 信心中')
    expect(r).toContain('回执记在：网关日志')
    expect(r).not.toContain('重放')
    expect(screen.getByTestId('today-card').textContent).toContain('账本只追加。再记一条时两条都保留。')
    expect(within(screen.getByTestId('today-card')).queryByText('照做')).toBeNull()
    fireEvent.click(screen.getByText('改主意了？再记一条 ›'))
    expect(within(screen.getByTestId('today-card')).getByText('照做')).toBeTruthy()
  })

  it('合并卡的回执：序号连续时写成范围；不连续时写第一条和条数', () => {
    const c = merged()
    const items = Array.from({ length: 30 }, (_, i) => ({ item_id: `i${i}`, seq: 143 + i, hash: 'x' }))
    const { unmount } = render(
      <TodayCard {...base} card={c} entries={[{ state: 'sent', req: { idem: 'a', item_id: c.item_id, view_ref: c.view_ref, did: '照做', client: 'x' }, receipt: receipt({ n: 30, items }) }]} />,
    )
    expect(screen.getByTestId('receipt').textContent).toContain('已记录 · 第 143 到 172 条（共 30 条） · 7f2a91c0')
    unmount()
    const gappy = [
      { item_id: 'a', seq: 143, hash: 'x' },
      { item_id: 'b', seq: 150, hash: 'x' },
    ]
    render(<TodayCard {...base} card={c} entries={[{ state: 'sent', req: { idem: 'a', item_id: c.item_id, view_ref: c.view_ref, did: '照做', client: 'x' }, receipt: receipt({ n: 2, items: gappy }) }]} />)
    expect(screen.getByTestId('receipt').textContent).toContain('第 143 条起，共 2 条')
  })

  it('重放、late、没有显示回执都如实写出', () => {
    const c = single()
    render(
      <TodayCard
        {...base}
        card={c}
        entries={[
          {
            state: 'sent',
            req: { idem: 'a', item_id: c.item_id, view_ref: c.view_ref, did: '部分照做', fraction: 0.25, client: 'x' },
            receipt: receipt({ seq: 150, hash: '00ab12cd', recorded_at: '2026-11-27T15:10:00+08:00', timing: 'late', seen: false, replay: true }),
          },
        ]}
      />,
    )
    const r = screen.getByTestId('receipt').textContent!
    expect(r).toContain('已记为 late，不进主指标')
    expect(r).toContain('没有看到显示回执')
    expect(r).toContain('部分照做（25%）')
    expect(r).toContain('这是重放，没有新增')
  })

  it('待发：写明尚未写入账本，关掉应用就没了', () => {
    const c = single()
    render(<TodayCard {...base} offline card={c} entries={[{ state: 'queued', req: { idem: 'a', item_id: c.item_id, view_ref: c.view_ref, did: '照做', client: 'x' } }]} />)
    const r = screen.getByTestId('receipt')
    expect(r.dataset.state).toBe('queued')
    expect(r.textContent).toContain('尚未写入账本')
    expect(r.textContent).toContain('关掉应用，待发的记录就没了')
  })

  it('被拒：写明没有记录', () => {
    const c = single()
    render(<TodayCard {...base} card={c} entries={[{ state: 'rejected', reason: '账本里没有这张卡的这个版本。先同步，再记录。', req: { idem: 'a', item_id: c.item_id, view_ref: c.view_ref, did: '照做', client: 'x' } }]} />)
    expect(screen.getByTestId('receipt').textContent).toBe('没有记录：账本里没有这张卡的这个版本。先同步，再记录。')
  })
})
