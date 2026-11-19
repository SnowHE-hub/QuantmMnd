import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it } from 'vitest'
import { CACHE_TTL_MS, Session, type SessionState } from '../src/app/session'
import { TodayCard } from '../src/components/TodayCard'
import type { ActionRequest } from '../src/contract/types'
import { GatewayError, MockGateway, knownFromBundle, type Gateway } from '../src/data/gateway'
import { STUCK_AFTER, isAuth401, isCodeless4xx, isQueueItem, isRefusal, isRetryable, useRecorder, type ListStore, type Parked, type QueueItem, type SentRecord } from '../src/data/recorder'
import type { UiCard } from '../src/data/today'
import { EXAMPLE } from '../src/fixtures'
import { GwClient, memoryDeviceStore, type HttpResponse, type Transport } from '../src/net/client'
import { Decisions } from '../src/pages/Decisions'
import { memoryPlatform } from '../src/platform/memory'
import { TransportError } from '../src/platform/types'
import { fakeGateway, type FakeGateway } from './fakeGateway'
import { NOW_OK, ONLINE, ZONE, clockOf, findForbidden, modelOf, receipt } from './helpers'

// 客户端 Judge C3 提出的问题，每条一组测试。编号照 Judge 报告。

const T = '2026-11-26T08:41:00+08:00'
const cards = (): UiCard[] => modelOf(EXAMPLE.OK, NOW_OK).cards
const merged = (): UiCard => cards()[0]
const single = (): UiCard => cards()[1]
const KNOWN = knownFromBundle(EXAMPLE.OK)
const mock = () => new MockGateway(() => KNOWN, () => new Date(T))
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
const ENC = new TextEncoder()

/** 一个可以按次数安排失败的网关 */
function flaky(inner: MockGateway) {
  const actPlan: (() => unknown)[] = []
  const seenPlan: (() => unknown)[] = []
  const sent: ActionRequest[] = []
  const g: Gateway = {
    seen: async (r) => {
      const f = seenPlan.shift()
      if (f) throw f()
      return inner.seen(r)
    },
    act: async (r) => {
      sent.push(r)
      const f = actPlan.shift()
      if (f) throw f()
      return inner.act(r)
    },
  }
  return { g, sent, failAct: (n: number, make: () => unknown) => void actPlan.push(...Array.from({ length: n }, () => make)), failSeen: (n: number, make: () => unknown) => void seenPlan.push(...Array.from({ length: n }, () => make)) }
}

function memList<T>(initial: T[] = []) {
  let cur = initial
  const saves: T[][] = []
  let failing = 0
  const s: ListStore<T> & { saves: T[][]; cur: () => T[]; failNext: (n: number) => void } = {
    saves,
    cur: () => cur,
    failNext: (n) => {
      failing = n
    },
    load: async () => cur,
    save: async (items) => {
      if (failing > 0) {
        failing -= 1
        throw new Error('disk')
      }
      cur = items
      saves.push(items)
    },
  }
  return s
}

// ============================================================================ BL-2
describe('BL-2：被拒的记录要留痕', () => {
  it('动作被网关明确拒绝：转进"没记成的记录"区并落地，写明原因；卡片上标没有记录', async () => {
    const f = flaky(mock())
    const parkedStore = memList<Parked>()
    f.failAct(1, () => new GatewayError(422, '账本里没有这张卡的这个版本。先同步，再记录。', 'version'))
    const { result } = renderHook(() => useRecorder(f.g, true, { parkedStore, retryDelaysMs: [5], now: () => new Date(T) }))
    await tick(5)
    await act(async () => {
      await result.current.commit(single(), { did: '照做', confidence: '中' })
    })
    await tick(20)
    expect(result.current.parked).toHaveLength(1)
    const p = result.current.parked[0]
    expect(p).toMatchObject({ kind: 'rejected', reason: '账本里没有这张卡的这个版本。先同步，再记录。', at: '2026-11-26T00:41:00Z' })
    expect(p.req).toMatchObject({ item_id: single().item_id, did: '照做', confidence: '中' })
    expect(parkedStore.cur()).toEqual(result.current.parked)
    expect(result.current.records[single().item_id][0].state).toBe('rejected')
    expect(result.current.queued).toBe(0)
    expect(f.sent).toHaveLength(1)
  })

  it('回执被明确拒绝：它后面那张卡的动作也转进去，写明是回执被拒', async () => {
    const f = flaky(mock())
    const parkedStore = memList<Parked>()
    f.failSeen(1, () => new GatewayError(422, '账本里没有这张卡的这个版本。先同步，再记录。', 'version'))
    const { result } = renderHook(() => useRecorder(f.g, true, { parkedStore, retryDelaysMs: [5] }))
    await tick(5)
    await act(async () => {
      await result.current.commit(single(), { did: '不照做' })
    })
    await tick(20)
    expect(f.sent).toHaveLength(0)
    expect(parkedStore.cur()).toHaveLength(1)
    expect(parkedStore.cur()[0].kind).toBe('rejected')
    expect(parkedStore.cur()[0].reason).toContain('显示回执被电脑拒绝')
  })

  it('重开应用：被拒的记录还在，卡片上仍标没有记录（Judge 的 O3）', async () => {
    const req: ActionRequest = { idem: 'a'.repeat(32), item_id: single().item_id, view_ref: single().view_ref, did: '照做', client: '0.1.0' }
    const parkedStore = memList<Parked>([{ kind: 'rejected', req, reason: '版本对不上', at: '2026-11-26T00:41:00Z' }])
    const inner = mock()
    const { result } = renderHook(() => useRecorder(inner, true, { parkedStore, persist: memList<QueueItem>() }))
    await tick(10)
    expect(result.current.parked).toHaveLength(1)
    const e = result.current.records[single().item_id][0]
    expect(e.state).toBe('rejected')
    expect(e.state === 'rejected' ? e.reason : '').toBe('版本对不上')
    // 留痕的记录不会被再发出去
    expect(inner.log).toHaveLength(0)
  })

  it('用户点掉之后才没；落地的那份同时删掉', async () => {
    const req: ActionRequest = { idem: 'a'.repeat(32), item_id: single().item_id, view_ref: single().view_ref, did: '照做', client: '0.1.0' }
    const parkedStore = memList<Parked>([{ kind: 'rejected', req, reason: 'x', at: '2026-11-26T00:41:00Z' }])
    const { result } = renderHook(() => useRecorder(mock(), true, { parkedStore }))
    await tick(10)
    act(() => result.current.dismissParked(req.idem))
    await tick(10)
    expect(result.current.parked).toEqual([])
    expect(parkedStore.cur()).toEqual([])
  })

  it('读回来的"没记成"区里有不合规的项：跳过，不抛错', async () => {
    const req: ActionRequest = { idem: 'a'.repeat(32), item_id: 'x', view_ref: { ref_kind: 'freeze', ref: 'a1b2c3d4e5f60718' }, did: '照做', client: '0.1.0' }
    const parkedStore = memList<Parked>([{ kind: 'rejected', req, reason: 'x', at: 'y' }, { kind: 'other' } as unknown as Parked, null as unknown as Parked])
    const { result } = renderHook(() => useRecorder(mock(), true, { parkedStore }))
    await tick(10)
    expect(result.current.parked).toHaveLength(1)
  })
})

describe('BL-2：不是网关自己答复的 3xx、4xx 不算被拒', () => {
  const relay = (s: number) => new GatewayError(s, `连接异常（${s}）`, null, false)

  it('分类（主控 C4）：只有网关外层里带代号的 4xx 才算被拒；没有代号的、中继回的、非 JSON 的都可重试', () => {
    for (const s of [301, 302, 400, 401, 403, 404, 408, 409, 422]) expect([s, isRetryable(relay(s))]).toEqual([s, true])
    // 网关的外层、但 code 为空：不算被拒
    for (const s of [302, 400, 403, 404, 408, 409, 413, 422]) expect([s, isRetryable(new GatewayError(s, 'x', null, true))]).toEqual([s, true])
    for (const s of [400, 403, 404, 409, 422]) expect([s, isRetryable(new GatewayError(s, 'x', '', true))]).toEqual([s, true])
    expect(isRetryable(new GatewayError(422, 'x'))).toBe(true)
    // 带代号的 4xx 才算被拒
    for (const s of [400, 403, 404, 409, 413, 422]) expect([s, isRetryable(new GatewayError(s, 'x', 'version', true))]).toEqual([s, false])
    expect(isRefusal(new GatewayError(422, 'x', 'version'))).toBe(true)
    // 3xx 带代号也不算
    expect(isRetryable(new GatewayError(302, 'x', 'version', true))).toBe(true)
    // 中继回的 401 里带 revoked 这个词也不算数；带 clock 也不当成时钟问题
    expect(isRetryable(new GatewayError(401, 'x', 'revoked', false))).toBe(true)
    expect(isRetryable(new GatewayError(422, 'x', 'version', false))).toBe(true)
    // 没有代号的网关 4xx 要计次（防止永远挡在队头）；中继的不计
    expect(isCodeless4xx(new GatewayError(422, 'x'))).toBe(true)
    expect(isCodeless4xx(new GatewayError(404, 'x', null, false))).toBe(false)
    expect(isCodeless4xx(new GatewayError(422, 'x', 'version'))).toBe(false)
    expect(isCodeless4xx(new GatewayError(429, 'x'))).toBe(false)
  })

  it('中继回 404：记录留在队列里重发，提示连接异常，不进"没记成"区（Judge 的 O4）', async () => {
    const inner = mock()
    const f = flaky(inner)
    const parkedStore = memList<Parked>()
    f.failAct(2, () => relay(404))
    // P3-15：提交之后要立刻检查"还在待发"这个中间状态，重发间隔放到 200 毫秒，机器再忙，提交那一下也不会慢到重发已经发生
    const { result } = renderHook(() => useRecorder(f.g, true, { parkedStore, retryDelaysMs: [200] }))
    await tick(5)
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    const e1 = result.current.records[single().item_id][0]
    expect(e1.state).toBe('queued')
    expect(e1.state === 'queued' ? e1.retry : '').toContain('连接异常')
    expect(result.current.parked).toEqual([])
    await until(() => expect(result.current.records[single().item_id][0].state).toBe('sent'))
    expect(new Set(f.sent.map((r) => r.idem)).size).toBe(1)
    expect(inner.log.filter((l) => l.kind === 'act')).toHaveLength(1)
    expect(parkedStore.cur()).toEqual([])
  })

  it('网关外层的 422 但没有代号：不算被拒，提示连接异常、用同一编号重发；连续几次之后移到"需处理"，不永远挡着后面的', async () => {
    const inner = mock()
    const f = flaky(inner)
    const parkedStore = memList<Parked>()
    f.failAct(STUCK_AFTER, () => new GatewayError(422, '卡片编号或所见版本的格式不对', null, true))
    // P3-15：提交之后要立刻检查"还在待发"这个中间状态，重发间隔放到 200 毫秒，机器再忙，提交那一下也不会慢到重发已经发生
    const { result } = renderHook(() => useRecorder(f.g, true, { parkedStore, retryDelaysMs: [200] }))
    await tick(5)
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    const e1 = result.current.records[single().item_id][0]
    expect(e1.state).toBe('queued')
    expect(e1.state === 'queued' ? e1.retry : '').toContain('连接异常')
    expect(result.current.parked).toEqual([])
    await until(() => expect(result.current.records[single().item_id][0].state).toBe('stuck'))
    const e2 = result.current.records[single().item_id][0]
    expect(e2.state).toBe('stuck')
    expect(result.current.parked.map((p) => p.kind)).toEqual(['stuck'])
    expect(parkedStore.cur().map((p) => p.kind)).toEqual(['stuck'])
    // 发了 STUCK_AFTER 次，编号始终是同一个
    expect(f.sent).toHaveLength(STUCK_AFTER)
    expect(new Set(f.sent.map((r) => r.idem)).size).toBe(1)
    // 放回去重发：这次成功
    await act(async () => {
      result.current.retryParked(e2.req.idem)
    })
    await until(() => expect(result.current.records[single().item_id][0].state).toBe('sent'))
    expect(result.current.parked).toEqual([])
  })

  it('网关外层的 422 带代号：当场算被拒，进"没记成"区（rejected）', async () => {
    const f = flaky(mock())
    const parkedStore = memList<Parked>()
    f.failAct(1, () => new GatewayError(422, '账本里没有这张卡的这个版本。先同步，再记录。', 'version', true))
    const { result } = renderHook(() => useRecorder(f.g, true, { parkedStore, retryDelaysMs: [10] }))
    await tick(5)
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    await tick(30)
    expect(result.current.records[single().item_id][0].state).toBe('rejected')
    expect(parkedStore.cur().map((p) => p.kind)).toEqual(['rejected'])
    expect(f.sent).toHaveLength(1)
  })

  it('中继回的 401 带 revoked：不清空', async () => {
    const f = flaky(mock())
    let revoked = 0
    f.failAct(1, () => new GatewayError(401, 'x', 'revoked', false))
    const { result } = renderHook(() => useRecorder(f.g, true, { retryDelaysMs: [500], onRevoked: () => void (revoked += 1) }))
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    expect(revoked).toBe(0)
    expect(result.current.queued).toBe(1)
  })

  it('网关回 403 带 revoked（不是 401）：不清空（Judge 的变异 C1）', async () => {
    const f = flaky(mock())
    let revoked = 0
    f.failAct(1, () => new GatewayError(403, '这部分没有向你开放', 'revoked'))
    const { result } = renderHook(() => useRecorder(f.g, true, { retryDelaysMs: [500], onRevoked: () => void (revoked += 1) }))
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    expect(revoked).toBe(0)
    expect(result.current.records[single().item_id][0].state).toBe('rejected')
  })
})

describe('客户端：什么算网关自己的答复', () => {
  const key = { deviceId: 'd000000000001', sign: async () => new Uint8Array(64) }
  function client(res: HttpResponse) {
    const store = memoryDeviceStore()
    store.set(key)
    let revoked = 0
    const transport: Transport = async () => res
    const c = new GwClient({ base: '', transport, store, clock: () => new Date(T), onRevoked: () => void (revoked += 1) })
    return { c, store, revoked: () => revoked }
  }
  const body = (x: unknown) => ENC.encode(typeof x === 'string' ? x : JSON.stringify(x))
  const err = async (res: HttpResponse) => {
    const k = client(res)
    const e = (await k.c.request('GET', '/m/v1/sync/latest').catch((x) => x)) as GatewayError
    return { e, ...k }
  }

  it('响应体是网关的 JSON 外层（带 status 和 reason）：算网关的答复，原因和代号照录', async () => {
    const { e } = await err({ status: 422, headers: {}, body: body({ status: 'failed', reason: '卡片编号或所见版本的格式不对', code: null, data: null }) })
    expect(e).toMatchObject({ httpStatus: 422, fromGateway: true, code: null, message: '卡片编号或所见版本的格式不对' })
  })

  it('nginx 的 404 网页、空的 302、别的 JSON：都不算，原因写连接异常，代号不采信', async () => {
    const cases: HttpResponse[] = [
      { status: 404, headers: {}, body: body('<html><h1>404 Not Found</h1></html>') },
      { status: 302, headers: { location: 'https://x/' }, body: new Uint8Array(0) },
      { status: 403, headers: {}, body: body({ error: 'forbidden', code: 'revoked' }) },
      { status: 408, headers: {}, body: body('null') },
      { status: 401, headers: {}, body: body({ code: 'revoked' }) },
    ]
    for (const res of cases) {
      const { e, store, revoked } = await err(res)
      expect([res.status, e.fromGateway, e.code]).toEqual([res.status, false, null])
      expect(e.message).toContain('连接异常')
      expect(store.get()).not.toBeNull()
      expect(revoked()).toBe(0)
    }
  })

  it('只有网关自己回的 401 加 revoked 才清设备身份；403 加 revoked 不清', async () => {
    const a = await err({ status: 403, headers: {}, body: body({ status: 'failed', reason: 'x', code: 'revoked', data: null }) })
    expect(a.store.get()).not.toBeNull()
    expect(a.revoked()).toBe(0)
    const b = await err({ status: 401, headers: {}, body: body({ status: 'failed', reason: '这台设备已被吊销', code: 'revoked', data: null }) })
    expect(b.store.get()).toBeNull()
    expect(b.revoked()).toBe(1)
  })
})

// ============================================================================ 4 队头永久堵塞
describe('问题 4：队头不能永远堵着', () => {
  it(`同一条连续 ${STUCK_AFTER} 次 503 calendar：移到"需处理"区，后面别的卡照常发出（Judge 的 O11）`, async () => {
    const inner = mock()
    const f = flaky(inner)
    const parkedStore = memList<Parked>()
    f.failAct(STUCK_AFTER, () => new GatewayError(503, '日历不够长', 'calendar'))
    const { result, rerender } = renderHook(({ k }: { k: string }) => useRecorder(f.g, true, { parkedStore, retryDelaysMs: [5], syncKey: k }), { initialProps: { k: 's0' } })
    await tick(5)
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    await act(async () => {
      await result.current.commit(merged(), { did: '不照做' })
    })
    // 第一次：停下，两条都在队列里
    expect(result.current.parked).toEqual([])
    expect(f.sent).toHaveLength(1)
    for (let i = 1; i < STUCK_AFTER; i++) {
      rerender({ k: `s${i}` })
      await tick(20)
    }
    expect(f.sent.filter((r) => r.item_id === single().item_id)).toHaveLength(STUCK_AFTER)
    expect(result.current.parked).toHaveLength(1)
    expect(result.current.parked[0]).toMatchObject({ kind: 'stuck' })
    expect(result.current.parked[0].reason).toContain('无法确定这张卡的截止时间')
    expect(parkedStore.cur()).toHaveLength(1)
    expect(result.current.records[single().item_id][0].state).toBe('stuck')
    // 后面那张卡发出去了
    expect(result.current.records[merged().item_id][0].state).toBe('sent')
    expect(inner.log.filter((l) => l.kind === 'act').map((l) => (l.body as ActionRequest).item_id)).toEqual([merged().item_id])
    expect(result.current.queued).toBe(0)
  })

  it('不到上限时仍然是停发等同步，不移走', async () => {
    const f = flaky(mock())
    f.failAct(STUCK_AFTER - 1, () => new GatewayError(503, 'x', 'calendar'))
    const { result, rerender } = renderHook(({ k }: { k: string }) => useRecorder(f.g, true, { retryDelaysMs: [5], syncKey: k }), { initialProps: { k: 's0' } })
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    for (let i = 1; i < STUCK_AFTER; i++) {
      rerender({ k: `s${i}` })
      await tick(20)
    }
    expect(result.current.parked).toEqual([])
    expect(result.current.records[single().item_id][0].state).toBe('sent')
  })

  it(`动作连续 ${STUCK_AFTER} 次拿到读不懂的 200：移到"需处理"区，不再重发，后面的照常发（Judge 的 O5）`, async () => {
    const inner = mock()
    const f = flaky(inner)
    f.failAct(50, () => new GatewayError(200, '网关的响应不是合法的 JSON'))
    const { result } = renderHook(() => useRecorder(f.g, true, { retryDelaysMs: [5] }))
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    await until(() => expect(result.current.parked).toHaveLength(1))
    expect(f.sent).toHaveLength(STUCK_AFTER)
    expect(result.current.parked).toHaveLength(1)
    expect(result.current.parked[0].kind).toBe('stuck')
    expect(result.current.parked[0].reason).toContain('读不懂')
    expect(result.current.queued).toBe(0)
  })

  it('回执连续读不懂：它后面的动作移到"需处理"区，不在没有回执的情况下发出', async () => {
    const f = flaky(mock())
    f.failSeen(50, () => new GatewayError(200, '网关的响应不是合法的 JSON'))
    const { result } = renderHook(() => useRecorder(f.g, true, { retryDelaysMs: [5] }))
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    await until(() => expect(result.current.parked).toHaveLength(1))
    expect(f.sent).toHaveLength(0)
    expect(result.current.parked).toHaveLength(1)
    expect(result.current.parked[0].kind).toBe('stuck')
    expect(result.current.queued).toBe(0)
  })

  it('发成之后重发间隔从头算：下一条失败时等的是第一档，不是上一条攒下来的最后一档（Judge 的变异 R9）', async () => {
    const inner = mock()
    const f = flaky(inner)
    const { result } = renderHook(() => useRecorder(f.g, true, { retryDelaysMs: [10, 3000] }))
    // 第一条：连不上一次，10 毫秒后重发成功
    f.failAct(1, () => new Error('network'))
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    await until(() => expect(result.current.records[single().item_id][0].state).toBe('sent'))
    // 第二条：又连不上一次。间隔如果没有从头算，要等 3 秒
    f.failAct(1, () => new Error('network'))
    await act(async () => {
      await result.current.commit(merged(), { did: '照做' })
    })
    // 最多等 1.5 秒：间隔没从头算时要 3 秒才重发，等不到（P3-15）
    await until(() => expect(result.current.records[merged().item_id][0].state).toBe('sent'), 30, 1500)
    expect(result.current.parked).toEqual([])
  })

  it('需处理的记录可以放回去用同一个编号重发；其实已经写进去的，网关按重放处理，不多记', async () => {
    const inner = mock()
    // 服务器其实每次都记下了，只是答复读不懂
    let broken = true
    const sent: ActionRequest[] = []
    const g: Gateway = {
      seen: (r) => inner.seen(r),
      act: async (r) => {
        sent.push(r)
        const res = await inner.act(r)
        if (broken) throw new GatewayError(200, '网关的响应不是合法的 JSON')
        return res
      },
    }
    const parkedStore = memList<Parked>()
    const { result } = renderHook(() => useRecorder(g, true, { parkedStore, retryDelaysMs: [5] }))
    await tick(5)
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    await until(() => expect(result.current.parked).toHaveLength(1))
    const idem = result.current.parked[0].req.idem
    broken = false
    act(() => result.current.retryParked(idem))
    await until(() => {
      expect(result.current.parked).toEqual([])
      expect(result.current.records[single().item_id][0].state).toBe('sent')
    })
    expect(parkedStore.cur()).toEqual([])
    const e = result.current.records[single().item_id][0]
    expect(e.state).toBe('sent')
    expect(e.state === 'sent' ? e.receipt.replay : false).toBe(true)
    expect(new Set(sent.map((r) => r.idem))).toEqual(new Set([idem]))
    expect(inner.log.filter((l) => l.kind === 'act')).toHaveLength(1)
  })

  it('被拒的不能放回去重发', async () => {
    const req: ActionRequest = { idem: 'a'.repeat(32), item_id: single().item_id, view_ref: single().view_ref, did: '照做', client: '0.1.0' }
    const f = flaky(mock())
    const { result } = renderHook(() => useRecorder(f.g, true, { parkedStore: memList<Parked>([{ kind: 'rejected', req, reason: 'x', at: 'y' }]) }))
    await tick(10)
    act(() => result.current.retryParked(req.idem))
    await tick(20)
    expect(f.sent).toHaveLength(0)
    expect(result.current.parked).toHaveLength(1)
  })

  it('落地的队列里有结构不对的项：跳过它，其余照常发（Judge 的 O10）', async () => {
    const inner = mock()
    const good: QueueItem = { kind: 'act', req: { idem: 'b'.repeat(32), item_id: single().item_id, view_ref: single().view_ref, did: '照做', client: '0.1.0' } }
    const persist = memList<QueueItem>([{ kind: 'act' } as unknown as QueueItem, { kind: 'seen', card: null } as unknown as QueueItem, 7 as unknown as QueueItem, { kind: 'seen', card: { item_id: single().item_id, view_ref: single().view_ref } }, good])
    const { result } = renderHook(() => useRecorder(inner, true, { persist, retryDelaysMs: [5] }))
    await tick(40)
    expect(result.current.records[single().item_id][0].state).toBe('sent')
    expect(inner.log.map((l) => l.kind)).toEqual(['seen', 'act'])
    expect(isQueueItem({ kind: 'act', req: { ...good.kind === 'act' ? good.req : {}, idem: 'ABC' } })).toBe(false)
  })

  it('重开后读回队列里已有的回执：再看到同一张卡不重复发回执（Judge 的变异 R4）', async () => {
    const inner = mock()
    const persist = memList<QueueItem>([{ kind: 'seen', card: { item_id: single().item_id, view_ref: single().view_ref } }])
    const { result } = renderHook(() => useRecorder(inner, false, { persist }))
    await tick(10)
    act(() => result.current.markSeen(single()))
    await tick(10)
    expect(result.current.queued).toBe(1)
  })
})

// ============================================================================ 5 写盘失败
describe('问题 5：写盘失败不能吞掉', () => {
  it('队列落地失败：saveFailed 为真，隔一阵重试写盘，写成之后恢复（Judge 的 O6）', async () => {
    const persist = memList<QueueItem>()
    persist.failNext(3)
    const { result } = renderHook(() => useRecorder(mock(), false, { persist, saveRetryMs: 15 }))
    await tick(5)
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    expect(result.current.saveFailed).toBe(true)
    expect(persist.cur()).toEqual([])
    await until(() => expect(result.current.saveFailed).toBe(false))
    expect(persist.cur().map((x) => x.kind)).toEqual(['seen', 'act'])
  })

  it('写得成的时候不提示', async () => {
    const persist = memList<QueueItem>()
    const { result } = renderHook(() => useRecorder(mock(), false, { persist, saveRetryMs: 15 }))
    await tick(5)
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    await tick(30)
    expect(result.current.saveFailed).toBe(false)
  })

  it('"没记成"区落地失败也一样提示并重试', async () => {
    const f = flaky(mock())
    const parkedStore = memList<Parked>()
    parkedStore.failNext(2)
    f.failAct(1, () => new GatewayError(422, 'x', 'version'))
    const { result } = renderHook(() => useRecorder(f.g, true, { parkedStore, saveRetryMs: 15 }))
    await tick(5)
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    // 写盘失败是中间状态，隔 15 毫秒就会重试写成：等到它出现即可，不复查
    await until(() => expect(result.current.saveFailed).toBe(true), 0)
    await until(() => expect(result.current.saveFailed).toBe(false))
    expect(parkedStore.cur()).toHaveLength(1)
  })
})

// ============================================================================ 6 发成的回执落地
describe('问题 6：发成功的回执要落地', () => {
  it('发成之后回执落地；重开应用后卡片上看得出已经记过（Judge 的 O7）', async () => {
    const sentStore = memList<SentRecord>()
    const inner = mock()
    const first = renderHook(() => useRecorder(inner, true, { sentStore, now: () => new Date(T) }))
    await tick(5)
    await act(async () => {
      await first.result.current.commit(merged(), { did: '照做' })
    })
    await tick(20)
    expect(sentStore.cur()).toHaveLength(1)
    expect(sentStore.cur()[0].receipt.n).toBe(30)
    first.unmount()

    const second = renderHook(() => useRecorder(inner, true, { sentStore, now: () => new Date(T) }))
    await tick(10)
    const e = second.result.current.records[merged().item_id][0]
    expect(e.state).toBe('sent')
    cleanup()
    render(<TodayCard now={new Date(T)} stale={false} offline={false} onPick={() => undefined} card={merged()} entries={[e]} />)
    // 设计第二轮：卡片上只写「已记录：照做 · 结果可见前」，序号和校验码不上卡片（规格 4.14.1）
    expect(screen.getByTestId('receipt').dataset.state).toBe('sent')
    expect(screen.getByTestId('receipt').textContent).toContain('已记录：照做 · 结果可见前')
    expect(screen.getByTestId('receipt').textContent).not.toMatch(/第 \d+ 条|7f2a91c0/)
    // 已经记过：不直接给三个按钮，要点"再记一条"
    expect(screen.queryByText('照做')).toBeNull()
  })

  it('快照的决策日志里出现之后，落地的那份不再留', async () => {
    const req: ActionRequest = { idem: 'c'.repeat(32), item_id: single().item_id, view_ref: single().view_ref, did: '照做', client: '0.1.0' }
    const sentStore = memList<SentRecord>([{ req, receipt: receipt({ seq: 143 }) }, { req: { ...req, idem: 'd'.repeat(32) }, receipt: receipt({ seq: 150 }) }])
    const { rerender } = renderHook(({ known }: { known: Set<string> }) => useRecorder(mock(), true, { sentStore, knownSeqs: known, now: () => new Date(T) }), { initialProps: { known: new Set<string>() } })
    await tick(10)
    expect(sentStore.cur()).toHaveLength(2)
    // 序号相同、哈希不同的不算同一条（主链和用户链各有各的序号）
    rerender({ known: new Set(['143:ffffffff', '150:00000000']) })
    await tick(10)
    expect(sentStore.cur()).toHaveLength(2)
    rerender({ known: new Set(['143:7f2a91c0']) })
    await tick(10)
    expect(sentStore.cur().map((s) => s.receipt.seq)).toEqual([150])
  })

  it('重开时：已经在快照里的、超过 7 天的不再显示', async () => {
    const req: ActionRequest = { idem: 'c'.repeat(32), item_id: single().item_id, view_ref: single().view_ref, did: '照做', client: '0.1.0' }
    const sentStore = memList<SentRecord>([
      { req, receipt: receipt({ seq: 143 }) },
      { req: { ...req, idem: 'd'.repeat(32) }, receipt: receipt({ seq: 150, recorded_at: '2026-11-10T08:41:00+08:00' }) },
      { req: { ...req, idem: 'e'.repeat(32) }, receipt: receipt({ seq: 160 }) },
    ])
    const { result } = renderHook(() => useRecorder(mock(), true, { sentStore, knownSeqs: new Set(['143:7f2a91c0', '160:ffffffff']), now: () => new Date(T) }))
    await tick(10)
    expect(result.current.records[single().item_id].map((e) => (e.state === 'sent' ? e.receipt.seq : 0))).toEqual([160])
    expect(sentStore.cur().map((s) => s.receipt.seq)).toEqual([160])
  })

  it('吊销：落地的回执和"没记成"区也不再写', async () => {
    const sentStore = memList<SentRecord>()
    const inner = mock()
    const { result } = renderHook(() => useRecorder(inner, true, { sentStore, parkedStore: memList<Parked>() }))
    await tick(5)
    inner.revoked = true
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    await tick(20)
    expect(result.current.records).toEqual({})
    expect(result.current.parked).toEqual([])
    expect(sentStore.saves).toEqual([])
  })
})

// ============================================================================ BL-1、3、7：会话
describe('会话：缓存期限、吊销竞态、同步失败自动重试', () => {
  let now: Date
  let gw: FakeGateway
  let plat: ReturnType<typeof memoryPlatform>
  let states: SessionState[]
  /** 会话建好之后还能换的传输层 */
  let hook: Transport
  const clock = () => now
  const advance = (ms: number) => {
    now = new Date(now.getTime() + ms)
  }
  const session = (syncRetryMs?: number[]) => new Session(plat, { base: '', clock, onChange: (s) => states.push(s), syncRetryMs })
  async function paired(syncRetryMs?: number[]) {
    const s = session(syncRetryMs)
    await s.boot()
    expect((await s.pairWith(gw.code, '测试机')).ok).toBe(true)
    await s.syncNow()
    expect(s.state.bundle.latestRaw).not.toBeNull()
    return s
  }
  beforeEach(async () => {
    now = new Date(NOW_OK)
    states = []
    gw = await fakeGateway(EXAMPLE.OK, clock)
    hook = gw.transport
    plat = memoryPlatform((req) => hook(req), () => now.getTime())
  })

  it('BL-1：进程一直活着，过了 24 小时：checkCache 清掉内存里的快照、删掉落地的文件，并提示', async () => {
    const s = await paired()
    advance(CACHE_TTL_MS - 1000)
    expect(await s.checkCache()).toBe(false)
    expect(s.state.bundle.latestRaw).not.toBeNull()
    advance(2000)
    expect(await s.checkCache()).toBe(true)
    expect(s.state.bundle.latestRaw).toBeNull()
    expect(s.state.bundle.files).toEqual({})
    expect(s.state.notice).toEqual({ kind: 'cache_expired' })
    expect(plat.store.names()).not.toContain('snapshot')
    expect(plat.store.names()).toContain('device')
    // 再查一次没有东西可清
    expect(await s.checkCache()).toBe(false)
  })

  it('BL-1：手机时间被往回拨超过一分钟，同样按过期处理', async () => {
    const s = await paired()
    advance(-30 * 1000)
    expect(await s.checkCache()).toBe(false)
    advance(-45 * 1000)
    expect(await s.checkCache()).toBe(true)
    expect(s.state.bundle.latestRaw).toBeNull()
  })

  it('BL-1：过了 24 小时后同步失败：内容当场清掉，不等冷启动（Judge 的 O2）', async () => {
    const s = await paired()
    advance(49 * 3600 * 1000)
    gw.flags.down = true
    await s.syncNow()
    expect(s.state.bundle.latestRaw).toBeNull()
    expect(s.state.notice).toEqual({ kind: 'cache_expired' })
    expect(plat.store.names()).not.toContain('snapshot')
  })

  it('BL-1：过期后同步被别的原因拒绝：仍然提示缓存已清掉，不被别的提示盖住；证书不对除外', async () => {
    const s = await paired()
    advance(25 * 3600 * 1000)
    gw.flags.tamper = 'regime.json'
    await s.syncNow()
    expect(s.state.bundle.latestRaw).toBeNull()
    expect(s.state.notice).toEqual({ kind: 'cache_expired' })
    const s2 = await (async () => {
      now = new Date(NOW_OK)
      gw = await fakeGateway(EXAMPLE.OK, clock)
      hook = gw.transport
      plat = memoryPlatform((req) => hook(req), () => now.getTime())
      return paired()
    })()
    advance(25 * 3600 * 1000)
    gw.flags.tls = true
    await s2.syncNow()
    expect(s2.state.bundle.latestRaw).toBeNull()
    expect(s2.state.notice).toEqual({ kind: 'tls' })
  })

  it('BL-1：没过期时同步失败不清内容', async () => {
    const s = await paired()
    advance(3600 * 1000)
    gw.flags.down = true
    await s.syncNow()
    expect(s.state.bundle.latestRaw).not.toBeNull()
    expect(plat.store.names()).toContain('snapshot')
  })

  it('BL-1：过期后同步成功：换上新的一份，不留过期提示', async () => {
    const s = await paired()
    advance(25 * 3600 * 1000)
    await s.syncNow()
    expect(s.state.bundle.latestRaw).not.toBeNull()
    expect(s.state.notice).toBeNull()
    expect(await s.checkCache()).toBe(false)
  })

  it('问题 3：同步的最后一步之前被吊销：快照不写回存储，状态里也不留（Judge 的 O1）', async () => {
    const s = await paired()
    // 让下一次同步在取最后一个文件时"发现"吊销：模拟另一条请求触发了 revoke
    const orig = hook
    let fired = false
    hook = async (req) => {
      const r = await orig(req)
      if (!fired && req.url.endsWith('/me/decisions.json')) {
        fired = true
        await s.revoke()
      }
      return r
    }
    // 吊销之后连"先写下去再删掉"都不应该有：一次也不往存储里写快照（变异 S5）
    const put = plat.store.put.bind(plat.store)
    let putsAfter = 0
    plat.store.put = async (name, data) => {
      if (fired && name === 'snapshot') putsAfter += 1
      await put(name, data)
    }
    advance(60 * 1000)
    await s.syncNow()
    expect(fired).toBe(true)
    expect(s.state.phase).toBe('revoked')
    expect(s.state.bundle.latestRaw).toBeNull()
    expect(plat.store.names()).toEqual([])
    expect(s.state.syncing).toBe(false)
    expect(putsAfter).toBe(0)
  })

  it('待发队列、没记成区写盘的那一下被吊销：刚写下去的再删掉（变异 B3a）', async () => {
    const s = await paired()
    const put = plat.store.put.bind(plat.store)
    plat.store.put = async (name, data) => {
      if (name === 'queue' || name === 'parked') await s.revoke()
      await put(name, data)
    }
    const c = single()
    const req: ActionRequest = { idem: 'c'.repeat(32), item_id: c.item_id, view_ref: c.view_ref, did: '照做', client: '0.1.0' }
    await s.queue.save([{ kind: 'act', req }])
    expect(s.state.phase).toBe('revoked')
    expect(plat.store.names()).toEqual([])
  })

  it('Judge C4 G-2（变异 E3）：写盘的那一下被本机清空，刚写下去的再删掉；清空之后快照也不再写回', async () => {
    const s = await paired()
    const put = plat.store.put.bind(plat.store)
    plat.store.put = async (name, data) => {
      if (name === 'queue') await s.forget()
      await put(name, data)
    }
    const c = single()
    const req: ActionRequest = { idem: 'd'.repeat(32), item_id: c.item_id, view_ref: c.view_ref, did: '照做', client: '0.1.0' }
    await s.queue.save([{ kind: 'act', req }])
    expect(s.state.phase).toBe('unpaired')
    expect(plat.store.names()).toEqual([])
  })

  it('Judge C4 G-2（变异 E3）：同步途中被本机清空，回来的快照不落地、不换上', async () => {
    const s = await paired()
    const orig = hook
    let fired = false
    hook = async (req) => {
      const r = await orig(req)
      if (!fired && req.url.endsWith('/me/decisions.json')) {
        fired = true
        await s.forget()
      }
      return r
    }
    advance(60 * 1000)
    await s.syncNow()
    expect(fired).toBe(true)
    expect(s.state.phase).toBe('unpaired')
    expect(s.state.bundle.latestRaw).toBeNull()
    expect(plat.store.names()).toEqual([])
  })

  it('吊销之后会话不再发任何带签名的请求：设备身份已经清掉（变异 S4）', async () => {
    const s = await paired()
    let calls = 0
    const orig = hook
    hook = async (req) => {
      calls += 1
      return orig(req)
    }
    await s.revoke()
    const c = single()
    await expect(s.gateway.seen({ ref_kind: c.view_ref.ref_kind, ref: c.view_ref.ref, item_id: c.item_id, client: '0.1.0' })).rejects.toMatchObject({ httpStatus: 401, code: 'unpaired' })
    expect(calls).toBe(0)
  })

  it('问题 3：写盘那一下被吊销：刚写下去的快照再删掉', async () => {
    const s = await paired()
    const put = plat.store.put.bind(plat.store)
    // 吊销（连同清空）发生在写盘的那一下之前，写盘随后落下去：不删的话，清空之后存储里又有了快照
    plat.store.put = async (name, data) => {
      if (name === 'snapshot') await s.revoke()
      await put(name, data)
    }
    advance(60 * 1000)
    await s.syncNow()
    expect(s.state.phase).toBe('revoked')
    expect(plat.store.names()).toEqual([])
    expect(s.state.bundle.latestRaw).toBeNull()
  })

  it('问题 3：同步失败的那一下之前被吊销：不再改状态、不提示、不排重试（Judge 的变异 S5）', async () => {
    const s = await paired([20])
    const orig = hook
    hook = async (req) => {
      if (req.url.endsWith('/sync/latest')) {
        await s.revoke()
        throw new TransportError('tls')
      }
      return orig(req)
    }
    const n0 = gw.requests.length
    await s.syncNow()
    expect(s.state.phase).toBe('revoked')
    expect(s.state.notice).toBeNull()
    expect(s.state.syncing).toBe(false)
    hook = orig
    await new Promise((r) => setTimeout(r, 80))
    expect(gw.requests.length).toBe(n0)
  })

  it('问题 3：本机清空也一样，之后各个落地区都不再写', async () => {
    const s = await paired()
    await s.forget()
    await s.queue.save([{ kind: 'seen', card: { item_id: 'x', view_ref: { ref_kind: 'freeze', ref: 'a1b2c3d4e5f60718' } } }])
    await s.parked.save([{ kind: 'rejected', req: { idem: 'a'.repeat(32), item_id: 'x', view_ref: { ref_kind: 'freeze', ref: 'a1b2c3d4e5f60718' }, did: '照做', client: 'x' }, reason: 'r', at: 't' }])
    await s.receipts.save([{ req: { idem: 'a'.repeat(32), item_id: 'x', view_ref: { ref_kind: 'freeze', ref: 'a1b2c3d4e5f60718' }, did: '照做', client: 'x' }, receipt: receipt() }])
    expect(plat.store.names()).toEqual([])
  })

  it('"没记成"区和发成的回执落在加密存储的 parked、receipts 里，重开后读回来；空了就删文件', async () => {
    const s = await paired()
    const req: ActionRequest = { idem: 'a'.repeat(32), item_id: 'x', view_ref: { ref_kind: 'freeze', ref: 'a1b2c3d4e5f60718' }, did: '照做', client: 'x' }
    await s.parked.save([{ kind: 'rejected', req, reason: 'r', at: 't' }])
    await s.receipts.save([{ req, receipt: receipt() }])
    expect(plat.store.names()).toEqual(expect.arrayContaining(['parked', 'receipts']))
    const again = session()
    await again.boot()
    expect(await again.parked.load()).toEqual([{ kind: 'rejected', req, reason: 'r', at: 't' }])
    expect((await again.receipts.load())[0].receipt.seq).toBe(143)
    await again.parked.save([])
    expect(plat.store.names()).not.toContain('parked')
  })

  it('读不懂的缓存：当作没有，并把那份文件删掉（Judge 的变异 S6）', async () => {
    await paired()
    await plat.store.put('snapshot', '{"v":1,"bundle":null}')
    const s = session()
    await s.boot()
    expect(s.state.phase).toBe('ready')
    expect(s.state.bundle.latestRaw).toBeNull()
    expect(plat.store.names()).not.toContain('snapshot')
    await plat.store.put('snapshot', 'not json')
    const s2 = session()
    await s2.boot()
    expect(plat.store.names()).not.toContain('snapshot')
  })

  it('问题 7：应用开着时同步失败，隔一阵自动再试；网络恢复后不用人点就同步上（Judge 的 O8）', async () => {
    const s = await paired([20, 40])
    const n0 = gw.requests.length
    gw.flags.down = true
    await s.syncNow()
    expect(s.state.sync.online).toBe(false)
    gw.flags.down = false
    await until(() => expect(s.state.sync.online).toBe(true))
    expect(s.state.sync.n_synced).toBe(2)
    expect(gw.requests.length).toBeGreaterThan(n0)
    s.dispose()
  })

  it('问题 7：一直连不上时间隔逐次拉长，不打转；dispose 之后不再试', async () => {
    const s = await paired([30, 120])
    let tries = 0
    const at: number[] = []
    const orig = hook
    hook = async (req) => {
      if (req.url.endsWith('/sync/latest')) {
        tries += 1
        at.push(performance.now())
      }
      return orig(req)
    }
    gw.flags.down = true
    await s.syncNow()
    // 第一次手动；30 毫秒后自动再试一次；再下一次要等 120 毫秒（间隔拉长了，不是每 30 毫秒一次）。
    // P3-15：不再"固定等 90 毫秒数次数"，改成等到第三次，量两次自动重试前的间隔。计时器只会晚到、不会早到，
    // 机器越忙间隔只会越长；间隔没拉长时第二段一定不到 120 毫秒
    await until(() => expect(tries).toBeGreaterThanOrEqual(3), 0)
    expect(at[1] - at[0]).toBeGreaterThanOrEqual(25)
    expect(at[2] - at[1]).toBeGreaterThanOrEqual(110)
    s.dispose()
    const n = tries
    await new Promise((r) => setTimeout(r, 250))
    expect(tries).toBe(n)
  })

  it('问题 7：同步成功一次之后退避从头算：下一次失败仍按最短的间隔再试（变异 B7c）', async () => {
    const s = await paired([30, 5000])
    let tries = 0
    const at: number[] = []
    const orig = hook
    hook = async (req) => {
      if (req.url.endsWith('/sync/latest')) {
        tries += 1
        at.push(performance.now())
      }
      return orig(req)
    }
    // 先失败一次，30 毫秒后自动再试并成功
    gw.flags.down = true
    await s.syncNow()
    gw.flags.down = false
    await until(() => {
      expect(tries).toBe(2)
      expect(s.state.sync.online).toBe(true)
    })
    // 再失败：成功之后失败次数清零，所以还是 30 毫秒后再试，不是 5 秒。
    // P3-15：等到第四次（最多 2 秒），并量第三次到第四次的间隔：没清零时这一段是 5 秒，等不到
    gw.flags.down = true
    await s.syncNow()
    await until(() => expect(tries).toBe(4), 30, 2000)
    expect(at[3] - at[2]).toBeLessThan(1000)
    s.dispose()
  })

  it('问题 7：没有给重试间隔就不自动重试；吊销之后不再重试', async () => {
    const s = await paired()
    gw.flags.down = true
    await s.syncNow()
    const n = gw.requests.length
    await new Promise((r) => setTimeout(r, 80))
    expect(gw.requests.length).toBe(n)
    const s2 = await (async () => {
      gw = await fakeGateway(EXAMPLE.OK, clock)
      hook = gw.transport
      plat = memoryPlatform((req) => hook(req), () => now.getTime())
      return paired([20])
    })()
    gw.flags.down = true
    await s2.syncNow()
    await s2.revoke()
    gw.flags.down = false
    const n2 = gw.requests.length
    await new Promise((r) => setTimeout(r, 100))
    expect(gw.requests.length).toBe(n2)
  })
})

// ============================================================================ 10、12：部分写入的各种组合
describe('部分写入：回执（Judge 的 T1、T2、S6b、S6e）', () => {
  const base = { now: new Date(T), stale: false, offline: false, onPick: () => undefined }
  const entry = (r: ReturnType<typeof receipt>, c: UiCard) => ({ state: 'sent' as const, req: { idem: 'a', item_id: c.item_id, view_ref: c.view_ref, did: '照做' as const, client: 'x' }, receipt: r })
  const items = (n: number) => Array.from({ length: n }, (_, i) => ({ item_id: `i${i}`, seq: 143 + i, hash: 'x' }))
  const show = (r: ReturnType<typeof receipt>, c: UiCard = merged()) => {
    cleanup()
    render(<TodayCard {...base} card={c} entries={[entry(r, c)]} />)
    return screen.getByTestId('receipt')
  }

  it('n 说 30、items 只有 12 条：部分写入（不看 items 就抓不到）', () => {
    const r = show(receipt({ n: 30, batch_n: 30, items: items(12) }))
    expect(r.dataset.state).toBe('partial')
    expect(r.textContent).toContain('只记上了 12 / 30 项')
    expect(r.textContent).not.toContain('已记录')
  })

  it('items 有 30 条、n 说 12：部分写入（不看 n 就抓不到）', () => {
    const r = show(receipt({ n: 12, batch_n: 30, items: items(30) }))
    expect(r.dataset.state).toBe('partial')
    expect(r.textContent).toContain('只记上了 12 / 30 项')
    expect(r.textContent).not.toContain('已记录')
  })

  it('items 里同一条重复 30 次：只算 1 条', () => {
    const dup = Array.from({ length: 30 }, () => ({ item_id: 'same', seq: 143, hash: 'x' }))
    const r = show(receipt({ n: 30, batch_n: 30, items: dup }))
    expect(r.dataset.state).toBe('partial')
    expect(r.textContent).toContain('只记上了 1 / 30 项')
    expect(r.textContent).not.toContain('已记录')
  })

  it('n 为 0、items 为空：单条的卡也不显示成已记录', () => {
    const r = show(receipt({ n: 0, items: [] }), single())
    expect(r.dataset.state).toBe('partial')
    expect(r.textContent).not.toContain('已记录')
    expect(r.textContent).toContain('只记上了 0 / 1 项')
  })

  it('正常的单条和 30 条照常显示已记录', () => {
    expect(show(receipt(), single()).dataset.state).toBe('sent')
    expect(show(receipt({ n: 30, batch_n: 30, items: items(30) })).dataset.state).toBe('sent')
  })

  it('需处理的记录：卡片上写明不在待发队列里了、到哪里处理', () => {
    cleanup()
    const c = single()
    render(<TodayCard {...base} card={c} entries={[{ state: 'stuck', req: { idem: 'a', item_id: c.item_id, view_ref: c.view_ref, did: '照做', client: 'x' }, reason: '电脑连续 3 次的答复都读不懂' }]} />)
    const r = screen.getByTestId('receipt')
    expect(r.dataset.state).toBe('stuck')
    // 设计第二轮：「需处理」改叫「不确定是否记上」
    expect(r.textContent).toContain('不确定是否记上：照做')
    expect(r.textContent).toContain('可以重发或清除')
    expect(r.textContent).toContain('电脑连续 3 次的答复都读不懂')
    expect(r.textContent).toContain('不会自动重发')
    expect(r.textContent).not.toContain('已记录')
  })

  it('重放的响应里带着第一次的 did（后端 B4）：相同时显示账本里记的是什么；不同时写明，并且不显示成已记录', () => {
    const r = show(receipt({ replay: true, did: '不照做' }), single())
    expect(screen.getByTestId('replay-differs').textContent).toContain('之前已经记过"不照做"')
    expect(screen.getByTestId('replay-differs').textContent).toContain('账本以第一次为准')
    expect(r.dataset.state).toBe('sent')
    expect(r.textContent).not.toContain('已记录')
    expect(r.textContent).toContain('这次选的"照做"没有写入')
    expect(screen.queryByTestId('replay-did')).toBeNull()
    const r2 = show(receipt({ replay: true, did: '照做' }), single())
    expect(screen.queryByTestId('replay-differs')).toBeNull()
    // 主控 C4：重放时读取并显示响应里第一次写入的 did
    expect(screen.getByTestId('replay-did').textContent).toContain('之前记的也是"照做"')
    expect(r2.textContent).toContain('已记录')
    show(receipt({ replay: true }), single())
    expect(screen.queryByTestId('replay-differs')).toBeNull()
    expect(screen.queryByTestId('replay-did')).toBeNull()
    show(receipt({ replay: false, did: '不照做' }), single())
    expect(screen.queryByTestId('replay-differs')).toBeNull()
    expect(screen.queryByTestId('replay-did')).toBeNull()
  })
})

describe('部分写入：快照里的条数（Judge 的 S6d）', () => {
  const base = { now: new Date(T), stale: false, offline: false, onPick: () => undefined, entries: [] }
  const status = (over: Partial<UiCard>) => {
    cleanup()
    render(<TodayCard {...base} card={{ ...merged(), ...over }} />)
    return screen.getByTestId('my-status').textContent!
  }

  it('状态写照做而已记 0/30：按部分写入显示', () => {
    const t = status({ my_status: '照做', recorded_items: 0, total_items: 30 })
    expect(t).toContain('只记上了 0 / 30 项')
    expect(t).not.toContain('已记录')
  })

  it('两个数只有一个：按部分写入显示', () => {
    expect(status({ my_status: '照做', recorded_items: 12, total_items: null })).not.toContain('已记录')
    expect(status({ my_status: '照做', recorded_items: null, total_items: 30 })).not.toContain('已记录')
  })

  it('30/30 但卡片自己是 32 条：按部分写入显示', () => {
    expect(status({ my_status: '照做', recorded_items: 30, total_items: 30, n_items: 32 })).not.toContain('已记录')
  })

  it('30/30、卡片也是 30 条：照常显示之前已记录', () => {
    // 设计第二轮：已记录条的右端带「再记一条」
    expect(status({ my_status: '照做', recorded_items: 30, total_items: 30 })).toBe('已记录：照做再记一条')
  })

  it('两个数都没有（单条的卡）：照常显示', () => {
    cleanup()
    render(<TodayCard {...base} card={{ ...single(), my_status: '不照做' }} />)
    expect(screen.getByTestId('my-status').textContent).toBe('已记录：不照做再记一条')
  })
})

describe('决策日志页：没记成的记录、部分写入（问题 10）', () => {
  const p = { bundle: EXAMPLE.OK, clock: clockOf(EXAMPLE.OK, NOW_OK), sync: ONLINE, localZone: ZONE, secure: 'ok' as const }
  const c = merged()
  const req: ActionRequest = { idem: 'a'.repeat(32), item_id: c.item_id, view_ref: c.view_ref, did: '部分照做', fraction: 0.5, client: 'x' }
  const items12 = Array.from({ length: 12 }, (_, i) => ({ item_id: `i${i}`, seq: 143 + i, hash: 'x' }))

  it('合并卡只写进 12/30：这一页也显示"已记 12/30 条"，不显示成已记录（Judge 的 S6a）', () => {
    render(<Decisions {...p} records={{ [c.item_id]: [{ state: 'sent', req, receipt: receipt({ n: 12, items: items12 }) }] }} expected={{ [c.item_id]: 30 }} />)
    const r = screen.getByTestId('receipt')
    expect(r.dataset.state).toBe('partial')
    expect(r.textContent).toContain('只记上了 12 / 30 项')
    expect(r.textContent).not.toContain('已记录')
  })

  it('没有没记成的记录：不出现这一块', () => {
    render(<Decisions {...p} records={{}} />)
    expect(screen.queryByTestId('parked')).toBeNull()
  })

  it('被拒的和需处理的各列一条：卡片、选的是什么、原因、时刻；被拒的只能清除，需处理的还可以重发', () => {
    const dismissed: string[] = []
    const retried: string[] = []
    const parked: Parked[] = [
      { kind: 'rejected', req, reason: '账本里没有这张卡的这个版本。先同步，再记录。', at: '2026-11-26T00:41:00Z' },
      { kind: 'stuck', req: { ...req, idem: 'b'.repeat(32), did: '照做', fraction: undefined }, reason: '电脑连续 3 次的答复都读不懂', at: '2026-11-26T00:42:00Z' },
    ]
    render(<Decisions {...p} records={{}} parked={parked} onDismissParked={(i) => void dismissed.push(i)} onRetryParked={(i) => void retried.push(i)} />)
    const box = screen.getByTestId('parked')
    expect(box.textContent).toContain('有 2 条没记上')
    expect(box.textContent).toContain('这些记录没有写进账本')
    const rows = screen.getAllByTestId('parked-item')
    expect(rows.map((x) => x.dataset.kind)).toEqual(['rejected', 'stuck'])
    expect(rows[0].textContent).toContain('被拒绝')
    expect(rows[0].textContent).toContain(`卡片 ${c.item_id}`)
    expect(rows[0].textContent).toContain('你选的是：部分照做 50%')
    expect(rows[0].textContent).toContain('原因：账本里没有这张卡的这个版本')
    expect(rows[0].textContent).toContain('北京 11-26 08:41')
    expect(rows[1].textContent).toContain('不确定是否记上')
    expect(screen.getAllByTestId('parked-retry')).toHaveLength(1)
    expect(screen.getAllByTestId('parked-dismiss')).toHaveLength(2)
    fireEvent.click(screen.getByTestId('parked-retry'))
    fireEvent.click(screen.getAllByTestId('parked-dismiss')[0])
    expect(retried).toEqual(['b'.repeat(32)])
    expect(dismissed).toEqual(['a'.repeat(32)])
    expect(findForbidden(box.textContent ?? '')).toEqual([])
  })

  it('被拒的、需处理的不在"还没有进快照的"那一栏里重复出现', () => {
    render(
      <Decisions
        {...p}
        records={{ [c.item_id]: [{ state: 'rejected', req, reason: 'x' }, { state: 'stuck', req: { ...req, idem: 'b'.repeat(32) }, reason: 'y' }] }}
        parked={[{ kind: 'rejected', req, reason: 'x', at: 't' }]}
      />,
    )
    expect(screen.queryAllByTestId('receipt')).toHaveLength(0)
    expect(screen.getAllByTestId('parked-item')).toHaveLength(1)
  })

  it('禁止截图没确认时，没记成的记录也不显示', () => {
    render(<Decisions {...p} secure="pending" records={{}} parked={[{ kind: 'rejected', req, reason: 'x', at: 't' }]} />)
    expect(screen.queryByTestId('parked')).toBeNull()
  })
})

// ============================================================================ C4 变异检查补的用例
describe('C4 变异检查：发件箱', () => {
  it('吊销之后内存里的发件箱也清空，不只是界面上的计数（变异 R1）', async () => {
    const f = flaky(mock())
    let revoked = 0
    f.failAct(1, () => new GatewayError(401, '这台设备已被吊销', 'revoked'))
    const { result } = renderHook(() => useRecorder(f.g, true, { retryDelaysMs: [500], onRevoked: () => void (revoked += 1) }))
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    expect(revoked).toBe(1)
    expect(result.current.queued).toBe(0)
    expect(result.current.pendingQueue.current).toEqual([])
  })

  it('重开时落地的旧队列排在这次新记的前面，按原来的顺序发（变异 R5）', async () => {
    const f = flaky(mock())
    const c = single()
    const old: QueueItem = { kind: 'act', req: { idem: 'b'.repeat(32), item_id: c.item_id, view_ref: c.view_ref, did: '照做', client: '0.1.0' } }
    let release: () => void = () => undefined
    const gate = new Promise<void>((r) => {
      release = r
    })
    const persist: ListStore<QueueItem> = {
      load: async () => {
        await gate
        return [old]
      },
      save: async () => undefined,
    }
    const { result, rerender } = renderHook(({ on }: { on: boolean }) => useRecorder(f.g, on, { persist, retryDelaysMs: [10] }), { initialProps: { on: false } })
    // 读回还没完成、又离线的时候记了一条新的
    await act(async () => {
      await result.current.commit(merged(), { did: '不照做' })
    })
    release()
    await tick(10)
    rerender({ on: true })
    await until(() => expect(f.sent).toHaveLength(2))
    expect(f.sent.map((r) => r.idem)[0]).toBe(old.req.idem)
  })
})

// ============================================================================ Judge C4 的条件（主控 11-15）
describe('Judge C4 I-1：带代号的 401（unauthenticated、replay）不算被拒，计次进需处理，可用原编号重发', () => {
  it.each(['unauthenticated', 'replay'])('401 %s：留在队列里重发；连续 3 次移到"需处理"；放回去用同一个编号重发成功', async (code) => {
    const f = flaky(mock())
    const parkedStore = memList<Parked>()
    let revoked = 0
    f.failAct(STUCK_AFTER, () => new GatewayError(401, code === 'replay' ? '这个请求已经用过了' : '签名不对', code, true))
    // P3-15：提交之后要立刻检查"还在待发"这个中间状态，重发间隔放到 200 毫秒，机器再忙，提交那一下也不会慢到重发已经发生
    const { result } = renderHook(() => useRecorder(f.g, true, { parkedStore, retryDelaysMs: [200], onRevoked: () => void (revoked += 1) }))
    await tick(5)
    await act(async () => {
      await result.current.commit(single(), { did: '照做' })
    })
    const e1 = result.current.records[single().item_id][0]
    expect(e1.state).toBe('queued')
    expect(e1.state === 'queued' ? e1.retry : '').toContain('不当作对记录的拒绝')
    await until(() => expect(result.current.records[single().item_id][0].state).toBe('stuck'))
    const e2 = result.current.records[single().item_id][0]
    expect(e2.state).toBe('stuck')
    expect(parkedStore.cur().map((p) => p.kind)).toEqual(['stuck'])
    expect(parkedStore.cur()[0].reason).toContain(code)
    expect(revoked).toBe(0)
    expect(new Set(f.sent.map((r) => r.idem)).size).toBe(1)
    await act(async () => {
      result.current.retryParked(e2.req.idem)
    })
    await until(() => expect(result.current.records[single().item_id][0].state).toBe('sent'))
    expect(new Set(f.sent.map((r) => r.idem)).size).toBe(1)
  })

  it('分类：401 只有 revoked 清空、clock 可重试；别的带代号的 401 计次；不是网关外层的 401 不计次', () => {
    expect(isRefusal(new GatewayError(401, 'x', 'unauthenticated'))).toBe(false)
    expect(isRefusal(new GatewayError(401, 'x', 'replay'))).toBe(false)
    expect(isAuth401(new GatewayError(401, 'x', 'unauthenticated'))).toBe(true)
    expect(isAuth401(new GatewayError(401, 'x', 'clock'))).toBe(false)
    expect(isAuth401(new GatewayError(401, 'x', 'revoked'))).toBe(false)
    expect(isAuth401(new GatewayError(401, 'x', 'unauthenticated', false))).toBe(false)
    expect(isAuth401(new GatewayError(403, 'x', 'forbidden'))).toBe(false)
    // 别的带代号的 4xx 仍是被拒
    expect(isRefusal(new GatewayError(403, 'x', 'forbidden'))).toBe(true)
  })
})

describe('Judge C4 I-4：手机自己发现没有配对，不是网关的答复', () => {
  it('没有设备身份时抛的错 fromGateway 为假，不算被拒、不算吊销', async () => {
    const c = new GwClient({ base: '', transport: async () => ({ status: 200, headers: {}, body: new Uint8Array(0) }), store: memoryDeviceStore(), clock: () => new Date(T) })
    const e = (await c.request('GET', '/m/v1/sync/latest').catch((x) => x)) as GatewayError
    expect(e).toMatchObject({ httpStatus: 401, code: 'unpaired', fromGateway: false })
    expect(isRefusal(e)).toBe(false)
  })
})

describe('Judge C4 G-4（变异 G1）：网关外层要有 status 和 reason', () => {
  it('只有 status、没有 reason 的 JSON：不算网关的答复，代号不采信', async () => {
    const store = memoryDeviceStore()
    store.set({ deviceId: 'd000000000001', sign: async () => new Uint8Array(64) })
    const c = new GwClient({ base: '', transport: async () => ({ status: 422, headers: {}, body: ENC.encode(JSON.stringify({ status: 'failed', code: 'version', data: null })) }), store, clock: () => new Date(T) })
    const e = (await c.request('GET', '/m/v1/sync/latest').catch((x) => x)) as GatewayError
    expect(e.fromGateway).toBe(false)
    expect(e.code).toBeNull()
    expect(isRefusal(e)).toBe(false)
  })
})
