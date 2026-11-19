import { act, cleanup, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { ActionRequest } from '../src/contract/types'
import { TodayCard } from '../src/components/TodayCard'
import { GatewayError, MockGateway, knownFromBundle, newIdem, type Gateway } from '../src/data/gateway'
import { CALENDAR_REASON, isCalendarHold, isRetryable, useRecorder } from '../src/data/recorder'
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
    expect(r.batch_n).toBe(1)
  })

  it('用户链模式：同一个 idem 内容不同，返回第一次的结果并标 replay，不多记；回执写明记在用户链', async () => {
    const g = gw(T)
    g.userChain = true
    const r = req()
    const first = (await g.act(r)).data!
    const again = (await g.act({ ...r, did: '照做' })).data!
    expect(again.replay).toBe(true)
    expect(again.seq).toBe(first.seq)
    expect(again.receipt_where).toBe('用户链')
    expect(g.log.filter((l) => l.kind === 'act')).toHaveLength(1)
  })

  it('定不了截止时刻：503，代号 calendar，什么都不写', async () => {
    const g = gw(T)
    g.calendarDown = true
    await rejects(g.act(req()), 503, 'calendar')
    expect(g.log.filter((l) => l.kind === 'act')).toHaveLength(0)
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
    expect(r.items[0]).toMatchObject({ item_id: '2026-11-25:paper_orders:605801.SH:buy', seq: 143 })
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
    const member = '2026-11-25:paper_orders:605801.SH:buy'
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

/**
 * 等到条件成立再断言（P3-15）：不靠固定的毫秒数，机器忙、重发链走得慢时也不会提前断言。最长等 timeout 毫秒。
 * 成立以后再等 settleMs、把同样的断言再查一遍，防止"多发、多试"在等待结束之后才冒出来；settleMs 为 0 时不复查（用于转瞬即逝的中间状态）。
 */
async function until(check: () => void, settleMs = 30, timeout = 5000) {
  await waitFor(check, { timeout, interval: 5 })
  if (settleMs > 0) {
    await tick(settleMs)
    check()
  }
}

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

  it('主控裁决：回执没有得到确认，动作就不发；回执补发成功之后才发，不会出现没有看到显示回执的动作', async () => {
    const inner = gw('2026-11-27T10:00:00+08:00')
    const order: string[] = []
    let failSeen = 2
    // 第二次回执失败之前先停在这道闸上，由测试放行：这样"重发窗口已经过去、动作仍然没发"能在确定的时刻检查，
    // 不靠机器快慢（P3-15：两个克隆同时跑全量时，原来那句"提交之后只有一次失败"曾因为第二次重发已经发生而失败）
    let release!: () => void
    const gate = new Promise<void>((r) => (release = r))
    const g: Gateway = {
      seen: async (r) => {
        if (failSeen > 0) {
          failSeen -= 1
          order.push('seen-failed')
          if (failSeen === 0) await gate
          throw new GatewayError(503, '网关内部出错')
        }
        order.push('seen-confirmed')
        return inner.seen(r)
      },
      act: async (r) => {
        order.push('act-sent')
        return inner.act(r)
      },
    }
    const saved: unknown[][] = []
    const persist = { load: async () => [], save: async (items: unknown[]) => void saved.push(items) }
    const { result } = renderHook(() => useRecorder(g, true, { persist, retryDelaysMs: [15] }))
    await tick(5)
    await act(async () => {
      await result.current.commit(merged(), { did: '照做' })
    })
    // 回执失败：动作没有发出
    expect(order[0]).toBe('seen-failed')
    expect(order).not.toContain('act-sent')
    // 等到第二次回执也已经发出（第一个重发窗口确实过去了），它停在闸上；再过 30 毫秒复查：仍然只有两次失败，动作没发
    await until(() => expect(order).toEqual(['seen-failed', 'seen-failed']))
    const waiting = result.current.records[merged().item_id][0]
    expect(waiting.state).toBe('queued')
    expect((saved[saved.length - 1] as { kind: string }[]).map((x) => x.kind)).toEqual(['seen', 'act'])
    expect(inner.log).toHaveLength(0)

    // 放行：第二次失败，再过一个窗口回执确认，之后动作才发。动作必须排在回执确认之后
    release()
    await until(() => expect(order).toEqual(['seen-failed', 'seen-failed', 'seen-confirmed', 'act-sent']))
    const done = result.current.records[merged().item_id][0]
    expect(done.state === 'sent' && done.receipt.timing).toBe('late')
    expect(done.state === 'sent' && done.receipt.seen).toBe(true)
    expect(done.req.idem).toBe(waiting.req.idem)
  })

  it('回执连不上时同样等着，不抢先发动作', async () => {
    const inner = gw(T)
    let down = true
    const sent: string[] = []
    const g: Gateway = {
      seen: async (r) => {
        if (down) throw new Error('network')
        return inner.seen(r)
      },
      act: async (r) => {
        sent.push(r.item_id)
        return inner.act(r)
      },
    }
    const { result } = renderHook(() => useRecorder(g, true, { retryDelaysMs: [15] }))
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    await tick(60)
    expect(sent).toEqual([])
    expect(result.current.records[single().item_id][0].state).toBe('queued')
    down = false
    await until(() => expect(sent).toEqual([single().item_id]))
    const e = result.current.records[single().item_id][0]
    expect(sent).toEqual([single().item_id])
    expect(e.state === 'sent' && e.receipt.seen).toBe(true)
  })

  it('回执被网关明确拒绝：这张卡的动作不发，标为没有记录并写明原因；别的卡不受影响', async () => {
    const inner = gw(T)
    const sent: string[] = []
    const g: Gateway = {
      seen: async (r) => {
        if (r.item_id === single().item_id) throw new GatewayError(422, '账本里没有这张卡的这个版本。先同步，再记录。', 'version')
        return inner.seen(r)
      },
      act: async (r) => {
        sent.push(r.item_id)
        return inner.act(r)
      },
    }
    const { result } = renderHook(() => useRecorder(g, true))
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
      await result.current.commit(merged(), { did: '不照做' })
    })
    const e = result.current.records[single().item_id][0]
    expect(e.state === 'rejected' && e.reason).toContain('显示回执被电脑拒绝')
    expect(sent).toEqual([merged().item_id])
    expect(result.current.queued).toBe(0)
    const m = result.current.records[merged().item_id][0]
    expect(m.state === 'sent' && m.receipt.seen).toBe(true)
  })

  it('经记录器发出去的动作，没有一条是没有看到显示回执的', async () => {
    const inner = gw(T)
    const results: boolean[] = []
    let n = 0
    const g: Gateway = {
      seen: async (r) => {
        n += 1
        if (n % 2 === 1) throw new GatewayError(500, '网关内部出错')
        return inner.seen(r)
      },
      act: async (r) => {
        const res = await inner.act(r)
        results.push(res.data!.seen)
        return res
      },
    }
    const { result } = renderHook(() => useRecorder(g, true, { retryDelaysMs: [5] }))
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
      await result.current.commit(merged(), { did: '照做' })
      await result.current.commit(cards()[2], { did: '不照做' })
    })
    await until(() => expect(results).toEqual([true, true, true]))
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
    await until(() => expect(order).toEqual([`seen-confirmed:${single().item_id}`, `act-sent:${single().item_id}`, `seen-confirmed:${merged().item_id}`, `act-sent:${merged().item_id}`]))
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
    // 等第一条发出去再断网（中间状态，不复查）
    await until(() => expect(inner.log.filter((l) => l.kind === 'act')).toHaveLength(1), 0)
    act(() => rerender({ online: false }))
    await act(async () => {
      await result.current.commit(single(), { did: '不照做' })
    })
    expect(inner.log.filter((l) => l.kind === 'act')).toHaveLength(1)
    expect(result.current.queued).toBe(1)
    act(() => rerender({ online: true }))
    await until(() => expect(inner.log.filter((l) => l.kind === 'act')).toHaveLength(2))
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
    // 这张卡的这个版本网关不认：回执先被拒，动作就不发了
    expect(e.state === 'rejected' && e.reason).toBe('显示回执被电脑拒绝（账本里没有这张卡的这个版本。先同步，再记录。），这条记录没有发出')
    expect(g.log).toHaveLength(0)
  })

  it('收到 401 revoked：通知上层清空本地，待发队列清掉，之后的记录不再发出', async () => {
    const g = gw(T)
    let told = 0
    const { result, rerender } = renderHook(({ online }) => useRecorder(g, online, { onRevoked: () => (told += 1) }), { initialProps: { online: false } })
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
      await result.current.commit(merged(), { did: '照做' })
    })
    expect(result.current.queued).toBe(4)
    g.revoked = true
    act(() => rerender({ online: true }))
    await until(() => expect(told).toBe(1))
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
    const { result } = renderHook(() => useRecorder(g, true, { onRevoked: () => (told += 1) }))
    await act(async () => {
      await result.current.commit({ ...single(), item_id: '2026-11-25:brain:GONE:提示' }, { did: '照做' })
    })
    expect(told).toBe(0)
  })
})

/** 可以按次数安排失败的网关：fail(n, 造错) 让接下来 n 次 act 失败。lost=true 表示服务器其实已经记下了，只是答复没回来 */
function flakyGateway(inner: MockGateway) {
  const plan: { make: () => unknown; lost: boolean }[] = []
  const sent: ActionRequest[] = []
  let seenPlan: (() => unknown)[] = []
  const g: Gateway = {
    seen: async (r) => {
      const f = seenPlan.shift()
      if (f) throw f()
      return inner.seen(r)
    },
    act: async (r) => {
      sent.push(r)
      const p = plan.shift()
      if (p) {
        if (p.lost) await inner.act(r)
        throw p.make()
      }
      return inner.act(r)
    },
  }
  return {
    g,
    sent,
    fail: (n: number, make: () => unknown, lost = false) => {
      for (let i = 0; i < n; i++) plan.push({ make, lost })
    },
    failSeen: (n: number, make: () => unknown) => {
      seenPlan = Array.from({ length: n }, () => make)
    },
  }
}

const netDown = () => new Error('network')

describe('发送失败：不丢记录，不换幂等编号（后端 Judge B2 的 BL-2）', () => {
  it('连不上：记录留在待发队列并落地，稍后用同一个编号重发，服务器上只有一条', async () => {
    const inner = gw(T)
    const f = flakyGateway(inner)
    const saved: unknown[][] = []
    const persist = { load: async () => [], save: async (items: unknown[]) => void saved.push(items) }
    f.fail(2, netDown)
    // P3-15：提交之后要立刻检查"还在待发"这个中间状态，重发间隔放到 200 毫秒，机器再忙，提交那一下也不会慢到重发已经发生
    const { result } = renderHook(() => useRecorder(f.g, true, { persist, retryDelaysMs: [200] }))
    await tick(5)
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    const e1 = result.current.records[single().item_id][0]
    expect(e1.state).toBe('queued')
    expect(e1.state === 'queued' && e1.retry).toContain('用同一个编号自动重发')
    expect(result.current.queued).toBe(1)
    const last = saved[saved.length - 1] as { kind: string; req?: ActionRequest }[]
    expect(last.map((x) => x.kind)).toEqual(['act'])
    expect(last[0].req!.idem).toBe(e1.req.idem)
    expect(inner.log.filter((l) => l.kind === 'act')).toHaveLength(0)

    await until(() => expect(result.current.records[single().item_id][0].state).toBe('sent'))
    const e2 = result.current.records[single().item_id][0]
    expect(e2.state).toBe('sent')
    expect(result.current.records[single().item_id]).toHaveLength(1)
    expect(result.current.queued).toBe(0)
    expect(f.sent).toHaveLength(3)
    expect(new Set(f.sent.map((r) => r.idem)).size).toBe(1)
    expect(f.sent[2]).toEqual(f.sent[0])
    expect(inner.log.filter((l) => l.kind === 'act')).toHaveLength(1)
    expect(saved[saved.length - 1]).toEqual([])
  })

  it('服务器其实记下了、只是答复丢了：用同一个编号重发，网关按重放处理，不会多记一条', async () => {
    const inner = gw(T)
    const f = flakyGateway(inner)
    f.fail(1, netDown, true)
    // P3-15：提交之后要立刻检查"还在待发"这个中间状态，重发间隔放到 200 毫秒，机器再忙，提交那一下也不会慢到重发已经发生
    const { result } = renderHook(() => useRecorder(f.g, true, { retryDelaysMs: [200] }))
    await act(async () => {
      await result.current.commit(merged(), { did: '照做' })
    })
    expect(result.current.records[merged().item_id][0].state).toBe('queued')
    await until(() => expect(result.current.records[merged().item_id][0].state).toBe('sent'))
    const e = result.current.records[merged().item_id][0]
    expect(e.state === 'sent' && e.receipt.replay).toBe(true)
    expect(e.state === 'sent' && e.receipt.n).toBe(30)
    expect(inner.log.filter((l) => l.kind === 'act')).toHaveLength(1)
    expect(new Set(f.sent.map((r) => r.idem)).size).toBe(1)
  })

  it.each([
    ['5xx', () => new GatewayError(503, '账本链读不了或校验没有通过，现在不接受记录', 'ledger')],
    ['429', () => new GatewayError(429, '请求太频繁，稍后再试', 'rate')],
    ['401 clock', () => new GatewayError(401, '请求时刻与服务器相差太多', 'clock')],
    ['响应读不懂', () => new GatewayError(200, '网关的响应不是合法的 JSON')],
  ] as const)('可重试的失败（%s）：留着重发，编号不变', async (_name, make) => {
    const inner = gw(T)
    const f = flakyGateway(inner)
    f.fail(1, make)
    // P3-15：提交之后要立刻检查"还在待发"这个中间状态，重发间隔放到 200 毫秒，机器再忙，提交那一下也不会慢到重发已经发生
    const { result } = renderHook(() => useRecorder(f.g, true, { retryDelaysMs: [200] }))
    await act(async () => {
      await result.current.commit(single(), { did: '不照做' })
    })
    expect(result.current.records[single().item_id][0].state).toBe('queued')
    expect(result.current.queued).toBe(1)
    await until(() => expect(result.current.records[single().item_id][0].state).toBe('sent'))
    expect(new Set(f.sent.map((r) => r.idem)).size).toBe(1)
    expect(inner.log.filter((l) => l.kind === 'act')).toHaveLength(1)
  })

  it.each([
    ['422 版本对不上', () => new GatewayError(422, '账本里没有这张卡的这个版本。先同步，再记录。', 'version')],
    ['409 同一编号内容不同', () => new GatewayError(409, '同一个幂等编号对应了不同的内容', 'idem')],
    ['403', () => new GatewayError(403, '没有权限', 'forbidden')],
  ] as const)('明确的拒绝（%s）：标为没有记录并写明原因，不再重发', async (_name, make) => {
    const inner = gw(T)
    const f = flakyGateway(inner)
    f.fail(1, make)
    const { result } = renderHook(() => useRecorder(f.g, true, { retryDelaysMs: [15] }))
    await act(async () => {
      await result.current.commit(single(), { did: '不照做' })
    })
    const e = result.current.records[single().item_id][0]
    expect(e.state).toBe('rejected')
    expect(e.state === 'rejected' && e.reason).toBe((make() as GatewayError).message)
    expect(result.current.queued).toBe(0)
    await tick(60)
    expect(f.sent).toHaveLength(1)
  })

  it('队头卡住时后面的不抢先发；顺序不变', async () => {
    const inner = gw(T)
    const f = flakyGateway(inner)
    f.fail(2, netDown)
    // P3-15：提交之后要立刻检查"还在待发"这个中间状态，重发间隔放到 200 毫秒，机器再忙，提交那一下也不会慢到重发已经发生
    const { result } = renderHook(() => useRecorder(f.g, true, { retryDelaysMs: [200] }))
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
      await result.current.commit(merged(), { did: '不照做' })
    })
    // 第二条进队时会顺带再试一次队头，但轮不到它自己
    expect(f.sent.map((r) => r.item_id)).toEqual([single().item_id, single().item_id])
    expect(result.current.records[merged().item_id][0].state).toBe('queued')
    await until(() => expect(f.sent.map((r) => r.item_id)).toEqual([single().item_id, single().item_id, single().item_id, merged().item_id]))
    expect(inner.log.filter((l) => l.kind === 'act').map((l) => (l.body as ActionRequest).item_id)).toEqual([single().item_id, merged().item_id])
  })

  it('失败后的重发间隔依次拉长，不会打转', async () => {
    const inner = gw(T)
    const f = flakyGateway(inner)
    f.fail(50, netDown)
    const { result } = renderHook(() => useRecorder(f.g, true, { retryDelaysMs: [10, 1000] }))
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    // 第二次在 10 毫秒后；第三次要等 1 秒：等到第二次，再过 100 毫秒复查仍是 2 次（P3-15）
    await until(() => expect(f.sent.length).toBe(2), 100)
  })

  it('重开应用后读回来的待发记录，编号和内容都不变', async () => {
    const inner = gw(T)
    const f = flakyGateway(inner)
    f.fail(1, netDown)
    let stored: unknown[] = []
    const persist = { load: async () => stored as never, save: async (items: unknown[]) => void (stored = items) }
    const first = renderHook(() => useRecorder(f.g, true, { persist, retryDelaysMs: [100000] }))
    await tick(5)
    await act(async () => {
      await first.result.current.commit(single(), { did: '部分照做', fraction: 0.5, confidence: '高' })
    })
    const original = first.result.current.records[single().item_id][0].req
    first.unmount()
    const second = renderHook(() => useRecorder(f.g, true, { persist }))
    await until(() => expect(second.result.current.records[single().item_id][0].state).toBe('sent'))
    const e = second.result.current.records[single().item_id][0]
    expect(e.state).toBe('sent')
    expect(e.req).toEqual(original)
    expect(f.sent[1]).toEqual(original)
    expect(inner.log.filter((l) => l.kind === 'act')).toHaveLength(1)
  })

  it('只有 401 revoked 才算吊销；别的 401 不触发清空', async () => {
    const inner = gw(T)
    const f = flakyGateway(inner)
    let told = 0
    f.fail(1, () => new GatewayError(401, '签名不对', 'unauthenticated'))
    const { result } = renderHook(() => useRecorder(f.g, true, { onRevoked: () => (told += 1) }))
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    expect(told).toBe(0)
    // 主控对 Judge C4 I-1 的裁决：401 unauthenticated 不算被拒，留在队列里重试
    expect(result.current.records[single().item_id][0].state).toBe('queued')
  })

  it('吊销之后界面上的待发和已记录字样一起清掉', async () => {
    const g = gw(T)
    const { result, rerender } = renderHook(({ online }) => useRecorder(g, online, {}), { initialProps: { online: false } })
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    expect(result.current.records[single().item_id][0].state).toBe('queued')
    g.revoked = true
    act(() => rerender({ online: true }))
    await until(() => expect(result.current.records).toEqual({}))
    expect(result.current.queued).toBe(0)
  })
})

describe('后端 B3 的重发规则（mobile_gateway.md 4.2、4.4）', () => {
  const E = (s: number, code: string | null = null) => new GatewayError(s, 'x', code)

  it('网络错误、5xx、429 留在队列里重发；其余 4xx 才算被拒', () => {
    expect(isRetryable(new Error('network'))).toBe(true)
    for (const s of [500, 502, 503, 504, 429]) expect(isRetryable(E(s))).toBe(true)
    // 主控 C4：只有带网关代号的 4xx 才算被拒
    for (const s of [400, 403, 404, 409, 413, 422]) expect(isRetryable(E(s, 'version'))).toBe(false)
    for (const s of [400, 403, 404, 409, 413, 422]) expect(isRetryable(E(s))).toBe(true)
    // 401：revoked 另行处理（清空），其余都不算被拒（Judge C4 I-1）
    expect(isRetryable(E(401, 'unauthenticated'))).toBe(true)
    expect(isRetryable(E(401, 'replay'))).toBe(true)
    expect(isRetryable(E(401, 'clock'))).toBe(true)
  })

  it('只有 503 加代号 calendar 才是"等下次同步"；别的 503 照常按间隔重发', () => {
    expect(isCalendarHold(E(503, 'calendar'))).toBe(true)
    expect(isCalendarHold(E(503, 'ledger'))).toBe(false)
    expect(isCalendarHold(E(503))).toBe(false)
    expect(isCalendarHold(E(422, 'calendar'))).toBe(false)
    expect(isCalendarHold(new Error('network'))).toBe(false)
  })

  it('503 calendar：不反复重发，记录留在队列里并写明原因，编号不变；下次同步之后用原编号再发', async () => {
    const inner = gw(T)
    const f = flakyGateway(inner)
    const saved: unknown[][] = []
    const persist = { load: async () => [], save: async (items: unknown[]) => void saved.push(items) }
    inner.calendarDown = true
    const { result, rerender } = renderHook(({ k }: { k: string }) => useRecorder(f.g, true, { persist, retryDelaysMs: [5], syncKey: k }), { initialProps: { k: 's1' } })
    await tick(5)
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    await tick(120)
    // 重发间隔只有 5 毫秒，等了 120 毫秒：如果按间隔重发，这里早就发了十几次
    expect(f.sent).toHaveLength(1)
    const e1 = result.current.records[single().item_id][0]
    expect(e1.state).toBe('queued')
    expect(e1.state === 'queued' ? e1.retry : '').toBe(CALENDAR_REASON)
    expect(CALENDAR_REASON).toContain('服务器暂时无法确定截止时间')
    expect(result.current.queued).toBe(1)
    const last = saved[saved.length - 1] as { kind: string; req?: ActionRequest }[]
    expect(last.map((x) => x.kind)).toEqual(['act'])
    expect(last[0].req!.idem).toBe(e1.req.idem)

    // 同步成功了一次，服务器这时已经能定截止时刻
    inner.calendarDown = false
    rerender({ k: 's2' })
    await until(() => expect(result.current.records[single().item_id][0].state).toBe('sent'))
    const e2 = result.current.records[single().item_id][0]
    expect(e2.state).toBe('sent')
    expect(f.sent).toHaveLength(2)
    expect(f.sent[1]).toEqual(f.sent[0])
    expect(inner.log.filter((l) => l.kind === 'act')).toHaveLength(1)
    expect(result.current.queued).toBe(0)
  })

  it('503 calendar 之后同步了、服务器仍然定不了：只再试一次，又停下', async () => {
    const inner = gw(T)
    const f = flakyGateway(inner)
    inner.calendarDown = true
    const { result, rerender } = renderHook(({ k }: { k: string }) => useRecorder(f.g, true, { retryDelaysMs: [5], syncKey: k }), { initialProps: { k: 's1' } })
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    rerender({ k: 's2' })
    // 同步后只再试一次：等到第二次，再过 80 毫秒复查仍是 2 次（重发间隔 5 毫秒，要是又按间隔重发，早就多了）
    await until(() => expect(f.sent).toHaveLength(2), 80)
    expect(new Set(f.sent.map((r) => r.idem)).size).toBe(1)
    expect(result.current.records[single().item_id][0].state).toBe('queued')
  })

  it('因为 calendar 停着的时候再记一条：进队列、写明原因，不抢先发', async () => {
    const inner = gw(T)
    const f = flakyGateway(inner)
    inner.calendarDown = true
    const { result } = renderHook(() => useRecorder(f.g, true, { retryDelaysMs: [5], syncKey: 's1' }))
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    await act(async () => {
      await result.current.commit(merged(), { did: '不照做' })
    })
    await tick(60)
    expect(f.sent.map((r) => r.item_id)).toEqual([single().item_id])
    const e = result.current.records[merged().item_id][0]
    expect(e.state === 'queued' ? e.retry : '').toBe(CALENDAR_REASON)
    expect(result.current.queued).toBeGreaterThanOrEqual(2)
  })

  it('别的 503（账本读不了）照常按间隔用原编号重发', async () => {
    const inner = gw(T)
    const f = flakyGateway(inner)
    f.fail(2, () => new GatewayError(503, '账本链读不了', 'ledger'))
    const { result } = renderHook(() => useRecorder(f.g, true, { retryDelaysMs: [10] }))
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    await until(() => {
      expect(result.current.records[single().item_id][0].state).toBe('sent')
      expect(f.sent).toHaveLength(3)
    })
    expect(new Set(f.sent.map((r) => r.idem)).size).toBe(1)
  })

  it('同一个编号内容不同，退路模式回 409：标为没有记录，不重发', async () => {
    const inner = gw(T)
    const f = flakyGateway(inner)
    f.fail(1, () => new GatewayError(409, '同一个幂等编号对应了不同的内容', 'idem'))
    const { result } = renderHook(() => useRecorder(f.g, true, { retryDelaysMs: [5] }))
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    await tick(60)
    const e = result.current.records[single().item_id][0]
    expect(e.state).toBe('rejected')
    expect(e.state === 'rejected' ? e.reason : '').toContain('同一个幂等编号')
    expect(f.sent).toHaveLength(1)
    expect(result.current.queued).toBe(0)
  })

  it('同一个编号内容不同，用户链模式返回第一次的结果：按已确认处理，回执上写明以第一次收到的为准', async () => {
    const inner = gw(T)
    inner.userChain = true
    // 服务器上这个编号已经对应着另一份内容
    let stolen: ActionRequest | null = null
    const g: Gateway = {
      seen: (r) => inner.seen(r),
      act: async (r) => {
        if (stolen === null) {
          stolen = r
          await inner.act({ ...r, did: '不照做' })
        }
        return inner.act(r)
      },
    }
    const { result } = renderHook(() => useRecorder(g, true, { retryDelaysMs: [5] }))
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    await tick(30)
    const e = result.current.records[single().item_id][0]
    expect(e.state).toBe('sent')
    expect(e.state === 'sent' ? e.receipt.replay : false).toBe(true)
    expect(inner.log.filter((l) => l.kind === 'act')).toHaveLength(1)
    cleanup()
    render(<TodayCard now={new Date(T)} stale={false} offline={false} onPick={() => undefined} card={single()} entries={[e]} />)
    // 设计第二轮：回执记在哪条账本不上卡片（规格 4.14.1）；"没有重复记，以第一次为准"这句仍在卡片上
    const t = screen.getByTestId('receipt').textContent!
    expect(within(screen.getByTestId('receipt')).getByTestId('replay-note').textContent).toBe('这条之前已经收到过，没有重复记；账本以第一次收到的内容为准。')
    expect(t).not.toContain('用户链')
  })
})

describe('卡片上的回执', () => {
  const now = new Date(T)
  const base = { now, stale: false, offline: false, onPick: () => undefined }

  it('已记录：记了什么、时机；序号、校验码、记在哪条账本不上卡片（设计第二轮，规格 4.1、4.14.1）', () => {
    const c = single()
    render(
      <TodayCard
        {...base}
        card={c}
        entries={[{ state: 'sent', req: { idem: 'a', item_id: c.item_id, view_ref: c.view_ref, did: '不照做', confidence: '中', falsify_code: 'below_ma20', client: 'x' }, receipt: receipt() }]}
      />,
    )
    const r = screen.getByTestId('receipt').textContent!
    expect(r).toContain('已记录：不照做 · 跌破 20 日均线 · 信心中')
    expect(r).toContain('结果可见前')
    // 序号、校验码、记在哪条账本收进决策日志的"详情"，卡片上没有
    for (const x of ['143', '7f2a91c0', '网关日志', '回执']) expect(r).not.toContain(x)
    expect(screen.getByTestId('receipt').dataset.state).toBe('sent')
    expect(within(screen.getByTestId('receipt')).queryByTestId('replay-note')).toBeNull()
    expect(within(screen.getByTestId('receipt')).queryByTestId('replay-did')).toBeNull()
    // 已经记过的卡没有三个选项，也没有实心的"记录"；点"再记一条"才出来，并写明之前那条会保留
    const card = screen.getByTestId('today-card')
    expect(within(card).queryByText('照做')).toBeNull()
    expect(within(card).queryByTestId('card-record')).toBeNull()
    fireEvent.click(within(card).getByTestId('card-again'))
    expect(within(card).getByText('照做')).toBeTruthy()
    expect(card.textContent).toContain('之前那条会保留')
  })

  it('合并卡的回执：全部记上才显示已记录；序号不上卡片', () => {
    const c = merged()
    const items = Array.from({ length: 30 }, (_, i) => ({ item_id: `i${i}`, seq: 143 + i, hash: 'x' }))
    const { unmount } = render(
      <TodayCard {...base} card={c} entries={[{ state: 'sent', req: { idem: 'a', item_id: c.item_id, view_ref: c.view_ref, did: '照做', client: 'x' }, receipt: receipt({ n: 30, items }) }]} />,
    )
    expect(screen.getByTestId('receipt').dataset.state).toBe('sent')
    expect(screen.getByTestId('receipt').textContent).toContain('已记录：照做')
    expect(screen.getByTestId('receipt').textContent).not.toMatch(/143|172|7f2a91c0/)
    unmount()
    const gappy = [
      { item_id: 'a', seq: 143, hash: 'x' },
      { item_id: 'b', seq: 150, hash: 'x' },
    ]
    const two = { ...c, n_items: 2 }
    render(<TodayCard {...base} card={two} entries={[{ state: 'sent', req: { idem: 'a', item_id: c.item_id, view_ref: c.view_ref, did: '照做', client: 'x' }, receipt: receipt({ n: 2, items: gappy }) }]} />)
    expect(screen.getByTestId('receipt').dataset.state).toBe('sent')
    expect(screen.getByTestId('receipt').textContent).toContain('已记录：照做')
  })

  it('合并卡只写进了一部分：显示部分写入，不显示成已记录', () => {
    const c = merged()
    const items = Array.from({ length: 12 }, (_, i) => ({ item_id: `i${i}`, seq: 143 + i, hash: 'x' }))
    render(<TodayCard {...base} card={c} entries={[{ state: 'sent', req: { idem: 'a', item_id: c.item_id, view_ref: c.view_ref, did: '照做', client: 'x' }, receipt: receipt({ n: 12, items }) }]} />)
    const r = screen.getByTestId('receipt')
    expect(r.dataset.state).toBe('partial')
    expect(r.textContent).toContain('只记上了 12 / 30 项')
    expect(r.textContent).toContain('这张卡不算记完')
    expect(r.textContent).not.toContain('已记录')
  })

  it('动作响应的 batch_n 比应有的条数少：同样是部分写入', () => {
    const c = merged()
    const items = Array.from({ length: 30 }, (_, i) => ({ item_id: `i${i}`, seq: 143 + i, hash: 'x' }))
    render(<TodayCard {...base} card={c} entries={[{ state: 'sent', req: { idem: 'a', item_id: c.item_id, view_ref: c.view_ref, did: '照做', client: 'x' }, receipt: receipt({ n: 30, batch_n: 7, items }) }]} />)
    const r = screen.getByTestId('receipt')
    expect(r.dataset.state).toBe('partial')
    expect(r.textContent).toContain('只记上了 7 / 30 项')
    expect(r.textContent).not.toContain('已记录')
  })

  it('后端 B3：快照里的合并卡带 recorded_items 和 total_items，显示成已记 x/y 条，不显示成照做', () => {
    const c = { ...merged(), my_status: '部分写入', recorded_items: 12, total_items: 30 }
    render(<TodayCard {...base} card={c} entries={[]} />)
    const t = screen.getByTestId('my-status').textContent!
    expect(t).toContain('只记上了 12 / 30 项')
    expect(t).toContain('这张卡不算记完')
    expect(t).not.toContain('已记录')
  })

  it('条数对不上而状态写的是照做：仍按部分写入显示，不显示成照做', () => {
    const c = { ...merged(), my_status: '照做', recorded_items: 12, total_items: 30 }
    render(<TodayCard {...base} card={c} entries={[]} />)
    const t = screen.getByTestId('my-status').textContent!
    expect(t).toContain('只记上了 12 / 30 项')
    expect(t).not.toContain('已记录')
    expect(t).not.toContain('照做')
  })

  it('全部记完的合并卡（条数相等）：照常显示之前的记录', () => {
    const c = { ...merged(), my_status: '照做', recorded_items: 30, total_items: 30 }
    render(<TodayCard {...base} card={c} entries={[]} />)
    expect(screen.getByTestId('my-status').textContent).toBe('已记录：照做再记一条')
  })

  it('快照里标着部分写入的卡：照样显示成部分写入，不显示成照做', () => {
    const c = { ...merged(), my_status: '部分写入', recorded_items: null, total_items: null }
    render(<TodayCard {...base} card={c} entries={[]} />)
    const t = screen.getByTestId('my-status').textContent!
    expect(t).toContain('之前只记上了一部分')
    expect(t).toContain('这张卡不算记完')
    expect(t).not.toContain('已记录')
  })

  it('服务器给出不认识的记录状态：原样显示，不猜', () => {
    const c = { ...merged(), my_status: '以后才有的状态', recorded_items: 30, total_items: 30 }
    render(<TodayCard {...base} card={c} entries={[]} />)
    expect(screen.getByTestId('my-status').textContent).toBe('已记录：以后才有的状态再记一条')
  })

  it('重放、结果可见后记的都如实写出（界面上不出现 late 这个词）', () => {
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
    expect(r).toContain('结果可见后记的，不计入主指标')
    expect(within(screen.getByTestId('receipt')).getByText('结果可见后').getAttribute('data-tag')).toBe('warn')
    expect(r).not.toMatch(/late/)
    expect(r).toContain('部分照做 25%')
    expect(within(screen.getByTestId('receipt')).getByTestId('replay-note').textContent).toContain('没有重复记')
  })

  it('待发：写明已保存、待提交、联网后自动提交，不出现“已记录”；试过没发成时写出原因', () => {
    const c = single()
    render(<TodayCard {...base} offline card={c} entries={[{ state: 'queued', req: { idem: 'a', item_id: c.item_id, view_ref: c.view_ref, did: '照做', client: 'x' } }]} />)
    const r = screen.getByTestId('receipt')
    expect(r.dataset.state).toBe('queued')
    expect(r.textContent).toContain('已保存，待提交：照做')
    expect(r.textContent).toContain('联网后自动提交')
    // 没被电脑确认之前，不出现"已记录"三个字（规格 6.4）
    expect(r.textContent).not.toContain('已记录')
    cleanup()
    render(<TodayCard {...base} card={c} entries={[{ state: 'queued', retry: '没有发出去。稍后用同一个编号自动重发', req: { idem: 'a', item_id: c.item_id, view_ref: c.view_ref, did: '照做', client: 'x' } }]} />)
    expect(screen.getByTestId('receipt').textContent).toContain('没有发出去。稍后用同一个编号自动重发')
  })

  it('被拒：写明没记上和原因', () => {
    const c = single()
    render(<TodayCard {...base} card={c} entries={[{ state: 'rejected', reason: '账本里没有这张卡的这个版本。先同步，再记录。', req: { idem: 'a', item_id: c.item_id, view_ref: c.view_ref, did: '照做', client: 'x' } }]} />)
    expect(screen.getByTestId('receipt').dataset.state).toBe('rejected')
    expect(screen.getByTestId('receipt').textContent).toBe('没记上：账本里没有这张卡的这个版本。先同步，再记录。')
    expect(screen.getByTestId('receipt').textContent).not.toContain('已记录')
  })
})
