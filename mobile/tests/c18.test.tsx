import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

// 跟踪禁截图钩子的调用，并允许测试控制 secure 状态（测试 C14 复盘归因联网门控）
const secureMock = vi.hoisted(() => ({ state: 'ok' as 'ok' | 'pending' | 'failed', calls: [] as boolean[] }))
vi.mock('../src/native/privacyScreen', () => ({
  useSecureScreen: (sensitive: boolean) => {
    secureMock.calls.push(sensitive)
    return secureMock.state
  },
}))

import { LiveApp } from '../src/App'
import { CACHE_TTL_MS, CLOCK_BACK_MS, Session } from '../src/app/session'
import type { ActualActionRequest } from '../src/contract/types'
import { HISTORY_KEY, PRIVACY_HISTORY_REDACTED, addHistory, readHistory, type AskView } from '../src/data/assistant'
import { GatewayError, type AskRequest, type Gateway } from '../src/data/gateway'
import { actionsView, parseActions, type ActualRecords } from '../src/data/holdingsActions'
import { STUCK_AFTER, isActualQueueItem, isActualRejected, isActualSent, useActualRecorder, type ActualQueueItem, type ActualRejectedRecord, type ActualSentRecord, type ListStore } from '../src/data/recorder'
import { EXAMPLE } from '../src/fixtures'
import { exampleAnswer } from '../src/fixtures/ask'
import { exampleActions, exampleActualKnown, exampleAttribution } from '../src/fixtures/b5'
import { GwClient, HttpGateway, memoryDeviceStore, type HttpRequest, type HttpResponse, type Transport } from '../src/net/client'
import { sha256Hex } from '../src/net/sign'
import { YesterdayActions } from '../src/components/YesterdayActions'
import { AskEvidence } from '../src/pages/AskEvidence'
import { memoryPlatform } from '../src/platform/memory'
import type { UnlockResult, Unlocker } from '../src/platform/types'
import { fakeGateway, type FakeGateway } from './fakeGateway'
import { NOW_OK, P, findAmounts, findForbidden } from './helpers'
import { APP_TIMEOUT } from './timeouts'

const ENC = new TextEncoder()
const DEC = new TextDecoder()

function replyJson(status: number, obj: unknown, headers: Record<string, string> = {}): HttpResponse {
  return { status, headers, body: ENC.encode(JSON.stringify(obj)) }
}

function failJson(status: number, reason: string, code: string | null = null): HttpResponse {
  return replyJson(status, { status: 'failed', reason, code, data: null, generated_at: 'x' })
}

interface C18Config {
  actionsRaw?: string | null
  actionsStatus?: number
  actionsBadHash?: boolean
  actionsNoHash?: boolean
  reviewRaw?: string | null
  reviewStatus?: number
  reviewBadHash?: boolean
  reviewNoHash?: boolean
  askHandler?: (body: Record<string, unknown>, req: HttpRequest) => Promise<HttpResponse> | HttpResponse
  actualActionHandler?: (body: Record<string, unknown>, req: HttpRequest) => Promise<HttpResponse> | HttpResponse
}

/** 在假网关外包一层 C18 路由（不改动原有 fakeGateway.ts，保持已有测试完全零影响） */
async function c18Gateway(clock: () => Date, cfg: C18Config = {}) {
  const gw: FakeGateway = await fakeGateway(EXAMPLE.OK, clock)
  gw.mock.actual = exampleActualKnown(P)
  const askPayloads: Record<string, unknown>[] = []
  const actualPayloads: Record<string, unknown>[] = []
  const state: C18Config = {
    actionsRaw: exampleActions(P, NOW_OK),
    actionsStatus: 200,
    reviewRaw: exampleAttribution(P, NOW_OK),
    reviewStatus: 200,
    ...cfg,
  }

  const transport: Transport = async (req: HttpRequest) => {
    const path = req.url
    if (req.method === 'GET' && path === '/m/v1/me/holdings_actions.json') {
      // 先让底层的签名/吊销校验执行一遍（经一条已存在的签名检查路径？这里直接复用设备表核验）
      const dev = req.headers['X-QM-Device']
      if (!dev || !gw.devices.has(dev)) return failJson(401, '需要设备签名', 'unauthenticated')
      if ((state.actionsStatus ?? 200) !== 200) return failJson(state.actionsStatus!, '持仓行为不可取', state.actionsStatus === 403 ? 'forbidden' : state.actionsStatus === 404 ? 'no_route' : 'err')
      if (state.actionsRaw === null || state.actionsRaw === undefined) {
        return replyJson(200, { schema_version: 1, status: 'missing', reason: '持仓行为还没有生成', as_of: null, generated_at: 'x', source: 'holdings', data: null })
      }
      const bytes = ENC.encode(state.actionsRaw)
      const h = await sha256Hex(bytes)
      return {
        status: 200,
        headers: state.actionsNoHash ? { 'cache-control': 'no-store' } : { 'x-qm-sha256': state.actionsBadHash ? '0'.repeat(64) : h, 'cache-control': 'no-store' },
        body: bytes,
      }
    }
    if (req.method === 'GET' && path === '/m/v1/me/review_attribution.json') {
      const dev = req.headers['X-QM-Device']
      if (!dev || !gw.devices.has(dev)) return failJson(401, '需要设备签名', 'unauthenticated')
      if ((state.reviewStatus ?? 200) !== 200) return failJson(state.reviewStatus!, '归因不可取', state.reviewStatus === 403 ? 'forbidden' : state.reviewStatus === 404 ? 'no_route' : 'err')
      if (state.reviewRaw === null || state.reviewRaw === undefined) {
        return replyJson(200, { schema_version: 1, status: 'missing', reason: '持仓盈亏归因还没有生成', as_of: null, generated_at: 'x', source: 'holdings', data: null })
      }
      const bytes = ENC.encode(state.reviewRaw)
      const h = await sha256Hex(bytes)
      return {
        status: 200,
        headers: state.reviewNoHash ? { 'cache-control': 'no-store' } : { 'x-qm-sha256': state.reviewBadHash ? '0'.repeat(64) : h, 'cache-control': 'no-store' },
        body: bytes,
      }
    }
    if (req.method === 'POST' && path === '/m/v1/me/actions') {
      const body = JSON.parse(DEC.decode(req.body ?? new Uint8Array(0))) as Record<string, unknown>
      if (body.act_type === '实际执行') {
        actualPayloads.push(body)
        if (state.actualActionHandler) return state.actualActionHandler(body, req)
        try {
          const r = await gw.mock.actActual(body as unknown as ActualActionRequest)
          return replyJson(200, r)
        } catch (e) {
          if (e instanceof GatewayError) return failJson(e.httpStatus, e.message, e.code)
          throw e
        }
      }
    }
    if (req.method === 'POST' && path === '/m/v1/assistant/ask') {
      const dev = req.headers['X-QM-Device']
      if (!dev || !gw.devices.has(dev)) return failJson(401, '需要设备签名', 'unauthenticated')
      const body = JSON.parse(DEC.decode(req.body ?? new Uint8Array(0))) as Record<string, unknown>
      askPayloads.push(body)
      if (state.askHandler) return state.askHandler(body, req)
      const q = String(body.question ?? '')
      const code = String(body.code ?? '001950.SZ')
      const date = String(body.date ?? P)
      if (/成本|股|万|元/.test(q)) {
        return failJson(422, '问题里不能带金额、股数或个人持仓，已拦下。', 'privacy')
      }
      return replyJson(200, { status: 'ok', reason: null, generated_at: NOW_OK, data: exampleAnswer(q, code, date) })
    }
    return gw.transport(req)
  }

  return { gw, transport, state, askPayloads, actualPayloads }
}

function memListStore<T>(seed: T[] = []): ListStore<T> & { items: T[]; failSave: boolean } {
  let data = [...seed]
  const s = {
    get items() {
      return data
    },
    set items(v: T[]) {
      data = v
    },
    failSave: false,
    async load() {
      return [...data]
    },
    async save(items: T[]) {
      if (s.failSave) throw new Error('disk full')
      data = [...items]
    },
  }
  return s
}

function makeUnlocker(result: UnlockResult): Unlocker & { calls: number } {
  const u = {
    calls: 0,
    async unlock() {
      u.calls += 1
      return result
    },
  }
  return u
}

beforeEach(() => {
  cleanup()
  secureMock.state = 'ok'
  secureMock.calls.length = 0
  try {
    window.localStorage.clear()
  } catch {
    // ignore
  }
})

afterEach(() => {
  vi.restoreAllMocks()
})

// ============================================================================ 1. Session：C13 & C14 加密缓存、白名单、哈希、24h TTL 与吊销清空
describe('C18 Session：C13 持仓行为与 C14 复盘归因拉取、校验、24h 期限与清空', () => {
  it('同步成功后加密落地 actions 与 review_attr，冷启动读回；超 24h 或时钟回拨自动清零', async () => {
    let now = new Date(NOW_OK)
    const clock = () => now
    const c18 = await c18Gateway(clock)
    const plat = memoryPlatform(c18.transport, () => clock().getTime())
    const s = new Session(plat, { base: '', clock })
    await s.boot()
    const paired = await s.pairWith(c18.gw.code, '测试机')
    expect(paired.ok).toBe(true)
    await s.syncNow()

    expect(s.state.actions).not.toBeNull()
    expect(s.state.reviewAttr).not.toBeNull()
    expect(await plat.store.get('actions')).toMatchObject({ kind: 'found' })
    expect(await plat.store.get('review_attr')).toMatchObject({ kind: 'found' })

    // 冷启动新 Session：从加密存储读回
    const s2 = new Session(plat, { base: '', clock })
    await s2.boot()
    expect(s2.state.actions?.raw).toBe(s.state.actions?.raw)
    expect(s2.state.reviewAttr?.raw).toBe(s.state.reviewAttr?.raw)
    expect(s2.actionsOverAge()).toBe(false)
    expect(s2.reviewAttrOverAge()).toBe(false)

    // 时钟回拨超过 CLOCK_BACK_MS：判过期并清理
    now = new Date(new Date(NOW_OK).getTime() - CLOCK_BACK_MS - 5000)
    expect(s2.actionsOverAge()).toBe(true)
    expect(s2.reviewAttrOverAge()).toBe(true)
    await s2.checkCache()
    expect(s2.state.actions).toBeNull()
    expect(s2.state.reviewAttr).toBeNull()
    expect(await plat.store.get('actions')).toEqual({ kind: 'absent' })
    expect(await plat.store.get('review_attr')).toEqual({ kind: 'absent' })

    // 重新同步后，超过 CACHE_TTL_MS（24h）同样清零
    now = new Date(NOW_OK)
    await s2.syncNow()
    expect(s2.state.actions).not.toBeNull()
    expect(s2.state.reviewAttr).not.toBeNull()
    now = new Date(new Date(NOW_OK).getTime() + CACHE_TTL_MS + 1000)
    expect(s2.actionsOverAge()).toBe(true)
    expect(s2.reviewAttrOverAge()).toBe(true)
    await s2.checkCache()
    expect(s2.state.actions).toBeNull()
    expect(s2.state.reviewAttr).toBeNull()
  })

  it('哈希不符、缺哈希头、白名单外多字段、403 非站长：整份拒收并清旧缓存，且不影响快照', async () => {
    const clock = () => new Date(NOW_OK)
    const c18 = await c18Gateway(clock)
    const plat = memoryPlatform(c18.transport, () => clock().getTime())
    const s = new Session(plat, { base: '', clock })
    await s.boot()
    await s.pairWith(c18.gw.code, '站长')
    await s.syncNow()
    expect(s.state.actions).not.toBeNull()
    expect(s.state.reviewAttr).not.toBeNull()

    // 1) 哈希篡改 → 拒收并清掉旧缓存，快照完好
    c18.state.actionsBadHash = true
    c18.state.reviewBadHash = true
    await s.syncNow()
    expect(s.state.actions).toBeNull()
    expect(s.state.actionsNote).toContain('哈希')
    expect(s.state.reviewAttr).toBeNull()
    expect(s.state.reviewAttrNote).toContain('哈希')
    expect(s.state.bundle.latestRaw).not.toBeNull()

    // 2) 缺哈希头 → 拒收
    c18.state.actionsBadHash = false
    c18.state.reviewBadHash = false
    c18.state.actionsNoHash = true
    c18.state.reviewNoHash = true
    await s.syncNow()
    expect(s.state.actions).toBeNull()
    expect(s.state.actionsNote).toContain('哈希头')
    expect(s.state.reviewAttr).toBeNull()
    expect(s.state.reviewAttrNote).toContain('哈希头')

    // 3) 归因塞入金额字段（违反白名单）→ 整份拒收
    c18.state.actionsNoHash = false
    c18.state.reviewNoHash = false
    const badAttr = JSON.parse(exampleAttribution(P, NOW_OK))
    badAttr.data.page.pnl_rmb = 12345.67
    c18.state.reviewRaw = JSON.stringify(badAttr)
    await s.syncNow()
    expect(s.state.reviewAttr).toBeNull()
    expect(s.state.reviewAttrNote).toBeTruthy()
    expect(s.state.actions).not.toBeNull()

    // 4) 403 成员权限 → 清空并写明仅给站长
    c18.state.actionsStatus = 403
    c18.state.reviewStatus = 403
    await s.syncNow()
    expect(s.state.actions).toBeNull()
    expect(s.state.actionsNote).toContain('站长')
    expect(s.state.reviewAttr).toBeNull()
    expect(s.state.reviewAttrNote).toContain('站长')
  })

  it('forget() 和 revoke() 清空 actions、reviewAttr 以及加密存储里的全部键', async () => {
    const clock = () => new Date(NOW_OK)
    const c18 = await c18Gateway(clock)
    const plat = memoryPlatform(c18.transport, () => clock().getTime())
    const s = new Session(plat, { base: '', clock })
    await s.boot()
    await s.pairWith(c18.gw.code, '站长')
    await s.syncNow()
    await s.actualQueue.save([
      {
        req: {
          idem: 'a'.repeat(32),
          item_id: 'pv:0123456789abcdef:0123456789abcdef',
          view_ref: { ref_kind: 'view', ref: '0123456789abcdef' },
          did: '确认',
          act_type: '实际执行',
          derived: '由持仓变化推出',
          client: 'a1.0.0',
        },
      },
    ])
    expect(await s.actualQueue.load()).toHaveLength(1)

    await s.revoke()
    expect(s.state.phase).toBe('revoked')
    expect(s.state.actions).toBeNull()
    expect(s.state.reviewAttr).toBeNull()
    expect(await s.actualQueue.load()).toEqual([])
    expect(await plat.store.get('actions')).toEqual({ kind: 'absent' })
    expect(await plat.store.get('review_attr')).toEqual({ kind: 'absent' })
  })
})

// ============================================================================ 2. C13 加密发件箱（useActualRecorder）
describe('C18 C13 持仓行为加密发件箱（持久化、原编号重试、拒绝与吊销）', () => {
  const sampleCard = () => {
    const p = parseActions(exampleActions(P, NOW_OK))
    if (!p.ok) throw new Error(p.reason)
    const v = actionsView(p.doc)
    if (v.kind !== 'cards') throw new Error('kind')
    return v.cards[0]
  }

  function RecorderHarness({
    gateway,
    online,
    persist,
    sentStore,
    onRevoked,
    knownSeqs,
  }: {
    gateway: Gateway
    online: boolean
    persist?: ListStore<ActualQueueItem>
    sentStore?: ListStore<ActualSentRecord>
    onRevoked?: () => void
    knownSeqs?: ReadonlySet<string>
  }) {
    const rec = useActualRecorder(gateway, online, { persist, sentStore, onRevoked, knownSeqs, retryDelaysMs: [20, 40], saveRetryMs: 20, now: () => new Date(NOW_OK) })
    const card = sampleCard()
    const entries = rec.records[card.item_id] ?? []
    const last = entries[entries.length - 1]
    return (
      <div>
        <button type="button" data-testid="commit-btn" onClick={() => void rec.commit(card, '确认', '按计划减仓')}>
          确认
        </button>
        <div data-testid="rec-queued">{rec.queued}</div>
        <div data-testid="rec-save-failed">{String(rec.saveFailed)}</div>
        <div data-testid="rec-state">{last ? last.state : 'none'}</div>
        <div data-testid="rec-idem">{last ? last.req.idem : ''}</div>
        <div data-testid="rec-reason">{last && last.state === 'rejected' ? last.reason : ''}</div>
      </div>
    )
  }

  it('可重试失败（500）保留同一个 idem 落地在加密发件箱，恢复后原编号自动重发成功并落回执', async () => {
    const persist = memListStore<ActualQueueItem>()
    const sentStore = memListStore<ActualSentRecord>()
    const seenIdems: string[] = []
    let failOnce = true
    const gw: Gateway = {
      seen: vi.fn(),
      act: vi.fn(),
      actActual: vi.fn(async (req) => {
        seenIdems.push(req.idem)
        if (failOnce) {
          failOnce = false
          throw new GatewayError(500, '服务器出错', null, true)
        }
        return {
          status: 'ok' as const,
          reason: null,
          generated_at: NOW_OK,
          data: {
            seq: 11,
            recorded_at: NOW_OK,
            hash: 'deadbeef12345678',
            timing: '结果可见前' as const,
            seen: true,
            n: 1,
            items: [{ item_id: req.item_id, seq: 11, hash: 'deadbeef12345678' }],
            replay: false,
            receipt_where: 'user_chain',
          },
        }
      }),
    }

    render(<RecorderHarness gateway={gw} online={true} persist={persist} sentStore={sentStore} />)
    await waitFor(() => expect(screen.getByTestId('rec-state').textContent).toBe('none'))

    fireEvent.click(screen.getByTestId('commit-btn'))
    await waitFor(() => expect(screen.getByTestId('rec-state').textContent).toBe('sent'))
    expect(seenIdems).toHaveLength(2)
    expect(seenIdems[0]).toBe(seenIdems[1]) // 重试不换幂等号
    expect(persist.items).toEqual([])
    expect(sentStore.items).toHaveLength(1)
    expect(isActualSent(sentStore.items[0])).toBe(true)

    // 重开应用后从 sentStore 读回 sent 状态；快照已包含该 seq:hash 后自动清理 sentStore
    cleanup()
    const { rerender } = render(<RecorderHarness gateway={gw} online={true} persist={persist} sentStore={sentStore} />)
    await waitFor(() => expect(screen.getByTestId('rec-state').textContent).toBe('sent'))
    rerender(<RecorderHarness gateway={gw} online={true} persist={persist} sentStore={sentStore} knownSeqs={new Set(['11:deadbeef'])} />)
    await waitFor(() => expect(sentStore.items).toEqual([]))
  })

  it('明确 4xx 拒绝移出队列标 rejected；401 revoked 立刻清空并调用 onRevoked；写盘失败标 saveFailed', async () => {
    const persist = memListStore<ActualQueueItem>()
    const sentStore = memListStore<ActualSentRecord>()
    const onRevoked = vi.fn()
    let mode: 'refuse' | 'revoke' = 'refuse'
    const gw: Gateway = {
      seen: vi.fn(),
      act: vi.fn(),
      actActual: vi.fn(async () => {
        if (mode === 'refuse') throw new GatewayError(422, '理由里有金额样式的内容', 'privacy', true)
        throw new GatewayError(401, '这台设备已被吊销', 'revoked', true)
      }),
    }

    // 1) 写盘失败提示 saveFailed
    persist.failSave = true
    render(<RecorderHarness gateway={gw} online={false} persist={persist} sentStore={sentStore} onRevoked={onRevoked} />)
    await waitFor(() => expect(screen.getByTestId('rec-queued').textContent).toBe('0'))
    fireEvent.click(screen.getByTestId('commit-btn'))
    await waitFor(() => expect(screen.getByTestId('rec-save-failed').textContent).toBe('true'))
    persist.failSave = false
    await waitFor(() => expect(screen.getByTestId('rec-save-failed').textContent).toBe('false'))
    expect(persist.items).toHaveLength(1)
    expect(isActualQueueItem(persist.items[0])).toBe(true)

    // 2) 联网后收到网关明确 422 拒绝 → 标 rejected 并移出队列
    cleanup()
    render(<RecorderHarness gateway={gw} online={true} persist={persist} sentStore={sentStore} onRevoked={onRevoked} />)
    await waitFor(() => expect(screen.getByTestId('rec-state').textContent).toBe('rejected'))
    expect(screen.getByTestId('rec-reason').textContent).toContain('金额样式')
    expect(persist.items).toEqual([])

    // 3) 401 revoked → 清空所有状态并调用 onRevoked
    mode = 'revoke'
    fireEvent.click(screen.getByTestId('commit-btn'))
    await waitFor(() => expect(onRevoked).toHaveBeenCalledTimes(1))
    expect(screen.getByTestId('rec-state').textContent).toBe('none')
    expect(screen.getByTestId('rec-queued').textContent).toBe('0')
  })
})

// ============================================================================ 3. C17 异步问证据竞态与加载态（AskEvidence）
describe('C18 AskEvidence 异步提问、防重提交、切换股票丢弃过期响应', () => {
  it('异步进行中禁用按钮显示“提问中…”；切换股票后旧响应被丢弃不污染界面和历史', async () => {
    let resolveFirst!: (v: AskView) => void
    const firstPromise = new Promise<AskView>((r) => {
      resolveFirst = r
    })
    const ask = vi.fn().mockReturnValueOnce(firstPromise)

    const { rerender } = render(<AskEvidence code="001950.SZ" name="示例甲" date={P} onBack={() => undefined} ask={ask} />)
    fireEvent.change(screen.getByTestId('ask-input'), { target: { value: '最近一期财报变化？' } })
    fireEvent.click(screen.getByTestId('ask-submit'))

    expect((screen.getByTestId('ask-submit') as HTMLButtonElement).disabled).toBe(true)
    expect(screen.getByTestId('ask-submit').textContent).toBe('提问中…')
    // 再次点击不会重复发请求
    fireEvent.click(screen.getByTestId('ask-submit'))
    expect(ask).toHaveBeenCalledTimes(1)

    // 在返回前切到另一只股票
    rerender(<AskEvidence code="605168.SH" name="示例乙" date={P} onBack={() => undefined} ask={ask} />)
    expect(screen.getByTestId('ask-submit').textContent).toBe('问')

    // 旧请求此刻返回：必须被丢弃
    await act(async () => {
      resolveFirst({ kind: 'answer', d: exampleAnswer('最近一期财报变化？', '001950.SZ', P) })
      await Promise.resolve()
    })
    expect(screen.queryByTestId('ask-result')).toBeNull()
    expect(readHistory()).toEqual([])
  })
})

// ============================================================================ 4. LiveApp 全链路端到端（C13 + C14 + C15 + C16 + C17）
describe('C18 LiveApp 端到端联网接通（C13/C14/C15/C16/C17）', () => {
  it('C13 确认走真路由落账本；C14 复盘第四块过禁截图与解锁门；C15/C16 正常渲染；C17 严格四键白名单且隐私拦截不落历史', { timeout: APP_TIMEOUT }, async () => {
    const clock = () => new Date(NOW_OK)
    const c18 = await c18Gateway(clock)
    const plat = memoryPlatform(c18.transport, () => clock().getTime())
    const unlocker = makeUnlocker({ ok: true })
    plat.unlocker = unlocker

    render(<LiveApp platform={plat} base="" clock={clock} syncRetryMs={[]} tickMs={600000} />)

    // 配对并自动同步
    await waitFor(() => expect(screen.getByTestId('pair-code')).toBeTruthy())
    fireEvent.change(screen.getByTestId('pair-code'), { target: { value: c18.gw.code } })
    fireEvent.click(screen.getByTestId('pair-submit'))

    // 1) C13：今日页显示“昨天你做了什么”两张卡，触发禁截图，点确认直通 POST /m/v1/me/actions 并收起
    await waitFor(() => expect(screen.getByTestId('yesterday')).toBeTruthy())
    expect(secureMock.calls[secureMock.calls.length - 1]).toBe(true)
    const cards = within(screen.getByTestId('yesterday')).getAllByTestId('actual-card')
    expect(cards).toHaveLength(2)
    for (const c of cards) {
      fireEvent.click(within(c).getByTestId('actual-yes'))
    }
    await waitFor(() => expect(screen.getByTestId('yesterday-done').textContent).toBe('已记 2 条'))
    await waitFor(() => expect(c18.actualPayloads).toHaveLength(2))
    expect(c18.actualPayloads[0]).toMatchObject({ act_type: '实际执行', derived: '由持仓变化推出', did: '确认' })

    // 2) C14：切到复盘子页，站长归因存在 → 触发禁截图 + 解锁门通过后显示折叠第四块，零金额
    fireEvent.click(screen.getByTestId('sub-review'))
    await waitFor(() => expect(screen.getByTestId('rv-attr')).toBeTruthy())
    expect(secureMock.calls[secureMock.calls.length - 1]).toBe(true)
    expect((screen.getByTestId('rv-attr') as HTMLDetailsElement).open).toBe(false)
    expect(findAmounts(document.body.textContent ?? '')).toEqual([])
    expect(findForbidden(document.body.textContent ?? '')).toEqual([])

    // 3) C15 实验页 & C16 擂台页：联网同步的 judge 树正常渲染，无金额/禁用词
    fireEvent.click(within(screen.getByRole('navigation')).getByText('记分'))
    fireEvent.click(screen.getByTestId('sub-experiments'))
    await waitFor(() => expect(screen.getByTestId('experiments')).toBeTruthy())
    fireEvent.click(screen.getByTestId('sub-arena'))
    await waitFor(() => expect(screen.getByTestId('arena')).toBeTruthy())
    expect(findAmounts(document.body.textContent ?? '')).toEqual([])
    expect(findForbidden(document.body.textContent ?? '')).toEqual([])

    // 4) C17 问证据：从候选进个股详情 → 问证据 → 严格四键 POST /m/v1/assistant/ask
    fireEvent.click(within(screen.getByRole('navigation')).getByText('今日'))
    fireEvent.click(screen.getByTestId('sub-candidates'))
    await waitFor(() => expect(screen.getAllByTestId('candidate').length).toBeGreaterThan(0))
    fireEvent.click(screen.getAllByTestId('candidate')[0])
    await waitFor(() => expect(screen.getByTestId('ask-open')).toBeTruthy())
    fireEvent.click(screen.getByTestId('ask-open'))
    await waitFor(() => expect(screen.getByTestId('ask-page')).toBeTruthy())

    // 4a) 正常公开问题 → 严格四键 {client, code, date, question}，无持仓字段
    fireEvent.change(screen.getByTestId('ask-input'), { target: { value: '有哪些支持的公开证据？' } })
    fireEvent.click(screen.getByTestId('ask-submit'))
    await waitFor(() => expect(screen.getByTestId('ask-result').dataset.state).toBe('answered'))
    expect(c18.askPayloads).toHaveLength(1)
    expect(Object.keys(c18.askPayloads[0]).sort()).toEqual(['client', 'code', 'date', 'question'])
    expect(c18.askPayloads[0].question).toBe('有哪些支持的公开证据？')

    // 4b) 含个人持仓/金额的问题 → 网关 422 privacy → 不画答案，原文绝不进 localStorage
    fireEvent.change(screen.getByTestId('ask-input'), { target: { value: '我成本 50 元买了 2000 股怎么办' } })
    fireEvent.click(screen.getByTestId('ask-submit'))
    await waitFor(() => expect(screen.getByTestId('ask-result').dataset.state).toBe('privacy'))
    expect(screen.queryByTestId('ask-answer')).toBeNull()
    const rawHist = window.localStorage.getItem(HISTORY_KEY) ?? ''
    expect(rawHist).not.toContain('2000 股')
    expect(rawHist).not.toContain('成本 50')
    expect(readHistory()[0].question).toBe(PRIVACY_HISTORY_REDACTED)
  })

  it('C14 复盘归因门控：解锁失败时不画第四块且展示 gate-bar；无归因时不触发禁截图和解锁门', { timeout: APP_TIMEOUT }, async () => {
    const clock = () => new Date(NOW_OK)
    const c18 = await c18Gateway(clock)
    const plat = memoryPlatform(c18.transport, () => clock().getTime())
    plat.unlocker = makeUnlocker({ ok: false, reason: 'cancelled' })

    render(<LiveApp platform={plat} base="" clock={clock} syncRetryMs={[]} tickMs={600000} />)
    await waitFor(() => expect(screen.getByTestId('pair-code')).toBeTruthy())
    fireEvent.change(screen.getByTestId('pair-code'), { target: { value: c18.gw.code } })
    fireEvent.click(screen.getByTestId('pair-submit'))
    await waitFor(() => expect(screen.getByTestId('sub-review')).toBeTruthy())

    // 有站长归因但解锁失败 → 不画 rv-attr，画 gate-bar，公开内容（三、市场回顾）照常可见
    fireEvent.click(screen.getByTestId('sub-review'))
    await waitFor(() => expect(screen.getByTestId('review')).toBeTruthy())
    await waitFor(() => expect(screen.getByTestId('gate-bar')).toBeTruthy())
    expect(screen.queryByTestId('rv-attr')).toBeNull()
    expect(screen.getByTestId('rv-market')).toBeTruthy()
    expect(secureMock.calls[secureMock.calls.length - 1]).toBe(true)

    // 无归因文件（missing）→ 复盘页不触发禁截图，不弹 gate-bar
    cleanup()
    secureMock.calls.length = 0
    const c18NoAttr = await c18Gateway(clock, { actionsRaw: null, reviewRaw: null })
    const plat2 = memoryPlatform(c18NoAttr.transport, () => clock().getTime())
    const u2 = makeUnlocker({ ok: false, reason: 'cancelled' })
    plat2.unlocker = u2
    render(<LiveApp platform={plat2} base="" clock={clock} syncRetryMs={[]} tickMs={600000} />)
    await waitFor(() => expect(screen.getByTestId('pair-code')).toBeTruthy())
    fireEvent.change(screen.getByTestId('pair-code'), { target: { value: c18NoAttr.gw.code } })
    fireEvent.click(screen.getByTestId('pair-submit'))
    await waitFor(() => expect(screen.getByTestId('sub-review')).toBeTruthy())
    fireEvent.click(screen.getByTestId('sub-review'))
    await waitFor(() => expect(screen.getByTestId('review')).toBeTruthy())
    expect(screen.queryByTestId('rv-attr')).toBeNull()
    expect(screen.queryByTestId('gate-bar')).toBeNull()
    expect(secureMock.calls[secureMock.calls.length - 1]).toBe(false)
    expect(u2.calls).toBe(0)
  })

  it('C17 问证据遇到 401 revoked：触发设备吊销清空并退回配对页，且绝不把私密提问写入 localStorage（Judge R5 P2-A1）', { timeout: APP_TIMEOUT }, async () => {
    addHistory({ at: NOW_OK, code: '001950.SZ', date: P, question: '历史公开问题', outcome: '已回答' })
    expect(readHistory()).toHaveLength(1)
    const clock = () => new Date(NOW_OK)
    const c18 = await c18Gateway(clock, {
      actionsRaw: null,
      reviewRaw: null,
      askHandler: () => failJson(401, '这台设备已被吊销', 'revoked'),
    })
    const plat = memoryPlatform(c18.transport, () => clock().getTime())
    render(<LiveApp platform={plat} base="" clock={clock} syncRetryMs={[]} tickMs={600000} />)
    await waitFor(() => expect(screen.getByTestId('pair-code')).toBeTruthy())
    fireEvent.change(screen.getByTestId('pair-code'), { target: { value: c18.gw.code } })
    fireEvent.click(screen.getByTestId('pair-submit'))
    await waitFor(() => expect(screen.getByTestId('sub-candidates')).toBeTruthy())
    fireEvent.click(screen.getByTestId('sub-candidates'))
    await waitFor(() => expect(screen.getAllByTestId('candidate').length).toBeGreaterThan(0))
    fireEvent.click(screen.getAllByTestId('candidate')[0])
    await waitFor(() => expect(screen.getByTestId('ask-open')).toBeTruthy())
    fireEvent.click(screen.getByTestId('ask-open'))
    fireEvent.change(screen.getByTestId('ask-input'), { target: { value: '我成本 50 元买了 2000 股怎么办' } })
    fireEvent.click(screen.getByTestId('ask-submit'))
    await waitFor(() => expect(screen.getByTestId('pair-code')).toBeTruthy())
    expect(document.body.textContent).toContain('吊销')
    // 吊销后既有历史已清，且本次敏感提问绝不回写到 localStorage
    expect(readHistory()).toEqual([])
    expect(window.localStorage.getItem(HISTORY_KEY)).toBeNull()
  })
})

// ============================================================================ 5. Judge R5 专项回归（P2-A1/A2、P3-A1..A5）
describe('C18 Judge R5 专项回归：杀死 M1a、防私密落盘、queued 不折叠、发件箱逃生与卸载安全、401 clock 与归因 failed 门控', () => {
  it('P3-A1（杀 M1a）：直接调用 HttpGateway.ask 传入多余持仓/金额字段，发出的 JSON 严格仅含 4 个白名单键', async () => {
    const sent: Record<string, unknown>[] = []
    const store = memoryDeviceStore()
    store.set({ deviceId: 'd000000000001', sign: async () => new Uint8Array(64) })
    const transport: Transport = async (req) => {
      sent.push(JSON.parse(DEC.decode(req.body ?? new Uint8Array(0))) as Record<string, unknown>)
      return replyJson(200, { status: 'ok', reason: null, generated_at: NOW_OK, data: exampleAnswer('公开证据？', '001950.SZ', P) })
    }
    const gw = new HttpGateway(new GwClient({ base: '', transport, store, clock: () => new Date(NOW_OK) }))
    const dirtyReq = {
      question: '公开证据？',
      code: '001950.SZ',
      date: P,
      client: 'a1.0.0',
      holdings: [{ ticker: '001950.SZ', shares: 3000 }],
      total_market_value: '88888.88',
    } as unknown as AskRequest
    const res = await gw.ask(dirtyReq)
    expect(res.kind).toBe('answer')
    expect(sent).toHaveLength(1)
    expect(Object.keys(sent[0]).sort()).toEqual(['client', 'code', 'date', 'question'])
    expect(sent[0]).not.toHaveProperty('holdings')
    expect(sent[0]).not.toHaveProperty('total_market_value')
  })

  it('P2-A1：forget() 清空本机历史；addHistory 本地隐私检查拦截非 privacy 失败路径的私密原文', async () => {
    const clock = () => new Date(NOW_OK)
    const c18 = await c18Gateway(clock)
    const plat = memoryPlatform(c18.transport, () => clock().getTime())
    const s = new Session(plat, { base: '', clock })
    await s.boot()
    await s.pairWith(c18.gw.code, '站长')
    addHistory({ at: NOW_OK, code: '001950.SZ', date: P, question: '我成本 50 元买了 2000 股', outcome: '模型不可达' })
    expect(readHistory()[0].question).toBe(PRIVACY_HISTORY_REDACTED)
    expect(window.localStorage.getItem(HISTORY_KEY)).not.toContain('2000 股')
    await s.forget()
    expect(readHistory()).toEqual([])
  })

  it('P2-A2 + P3-A3：全部卡片处于 queued 时绝不折叠成“已记 N 条”且展示重试原因；接入发件箱时离线可点击排队', () => {
    const p = parseActions(exampleActions(P, NOW_OK))
    if (!p.ok) throw new Error(p.reason)
    const v = actionsView(p.doc)
    if (v.kind !== 'cards') throw new Error('kind')
    const queuedRecs: ActualRecords = Object.fromEntries(
      v.cards.map((c, i) => [
        c.item_id,
        [
          {
            state: 'queued' as const,
            req: {
              idem: String(i + 1).repeat(32),
              item_id: c.item_id,
              view_ref: c.view_ref,
              did: '确认' as const,
              act_type: '实际执行' as const,
              derived: '由持仓变化推出' as const,
              client: 'a1.0.0',
            },
            retry: '家里的电脑出了错，稍后重发',
          },
        ],
      ]),
    )
    render(<YesterdayActions view={v} records={queuedRecs} offline={false} canQueueOffline={true} onConfirm={() => undefined} />)
    expect(screen.queryByTestId('yesterday-done')).toBeNull()
    expect(document.body.textContent).not.toContain('已记 2 条')
    const dones = screen.getAllByTestId('actual-done-one')
    expect(dones).toHaveLength(2)
    expect(dones[0].textContent).toContain('已保存，待提交')
    expect(dones[0].textContent).toContain('家里的电脑出了错')

    // P3-A3：canQueueOffline=true 时离线仍可点击提交进入加密发件箱
    cleanup()
    const onConfirm = vi.fn()
    render(<YesterdayActions view={v} records={{}} offline={true} canQueueOffline={true} onConfirm={onConfirm} />)
    const card = screen.getAllByTestId('actual-card')[0]
    expect((within(card).getByTestId('actual-yes') as HTMLButtonElement).disabled).toBe(false)
    fireEvent.click(within(card).getByTestId('actual-yes'))
    expect(onConfirm).toHaveBeenCalledTimes(1)
  })

  it('P3-A2：useActualRecorder 卸载后不种下定时器、队头连续无代号 4xx 逃生不阻塞后一条、rejected 持久化', async () => {
    const p = parseActions(exampleActions(P, NOW_OK))
    if (!p.ok) throw new Error(p.reason)
    const v = actionsView(p.doc)
    if (v.kind !== 'cards') throw new Error('kind')
    const [card1, card2] = v.cards

    // 1) 卸载安全：请求在途时 unmount，随后请求失败，绝不触发重试定时器
    let rejectPending!: (e: unknown) => void
    const gwPending: Gateway = {
      seen: vi.fn(),
      act: vi.fn(),
      actActual: vi.fn<NonNullable<Gateway['actActual']>>(() => new Promise((_, rej) => { rejectPending = rej })),
    }
    const setTimeoutSpy = vi.spyOn(window, 'setTimeout')
    function UnmountHarness() {
      const rec = useActualRecorder(gwPending, true, { retryDelaysMs: [10], now: () => new Date(NOW_OK) })
      return <button type="button" data-testid="go" onClick={() => void rec.commit(card1, '确认', null)}>go</button>
    }
    const { unmount } = render(<UnmountHarness />)
    fireEvent.click(screen.getByTestId('go'))
    await waitFor(() => expect(gwPending.actActual).toHaveBeenCalledTimes(1))
    const callsBeforeUnmount = setTimeoutSpy.mock.calls.length
    unmount()
    await act(async () => {
      rejectPending(new GatewayError(500, 'err', null, true))
      await Promise.resolve()
    })
    expect(setTimeoutSpy.mock.calls.length).toBe(callsBeforeUnmount)
    setTimeoutSpy.mockRestore()

    // 2) 队头连续 STUCK_AFTER 次无代号 422 → 移出队列并落 rejectedStore，后续 card2 正常发送成功
    const persist = memListStore<ActualQueueItem>()
    const rejectedStore = memListStore<ActualRejectedRecord>()
    const sentStore = memListStore<ActualSentRecord>()
    const gwEscape: Gateway = {
      seen: vi.fn(),
      act: vi.fn(),
      actActual: vi.fn(async (req) => {
        if (req.item_id === card1.item_id) throw new GatewayError(422, '无代号错误', null, true)
        return {
          status: 'ok' as const,
          reason: null,
          generated_at: NOW_OK,
          data: { seq: 12, recorded_at: NOW_OK, hash: 'cafebabe12345678', timing: '结果可见前' as const, seen: true, n: 1, items: [{ item_id: req.item_id, seq: 12, hash: 'cafebabe12345678' }], replay: false, receipt_where: 'user_chain' },
        }
      }),
    }
    function EscapeHarness() {
      const rec = useActualRecorder(gwEscape, true, { persist, sentStore, rejectedStore, retryDelaysMs: [10], now: () => new Date(NOW_OK) })
      return (
        <div>
          <button
            type="button"
            data-testid="enqueue-two"
            onClick={() => {
              void rec.commit(card1, '确认', null)
              void rec.commit(card2, '确认', null)
            }}
          >
            two
          </button>
          <div data-testid="c1-state">{rec.records[card1.item_id]?.slice(-1)[0]?.state ?? 'none'}</div>
          <div data-testid="c2-state">{rec.records[card2.item_id]?.slice(-1)[0]?.state ?? 'none'}</div>
          <div data-testid="rej-cnt">{rec.rejectedCount}</div>
        </div>
      )
    }
    render(<EscapeHarness />)
    fireEvent.click(screen.getByTestId('enqueue-two'))
    await waitFor(() => expect(screen.getByTestId('c2-state').textContent).toBe('sent'))
    expect(screen.getByTestId('c1-state').textContent).toBe('rejected')
    expect(screen.getByTestId('rej-cnt').textContent).toBe('1')
    expect(gwEscape.actActual).toHaveBeenCalledTimes(STUCK_AFTER + 1)
    expect(rejectedStore.items).toHaveLength(1)
    expect(isActualRejected(rejectedStore.items[0])).toBe(true)

    // 重开后从 rejectedStore 读回 rejected 记录
    cleanup()
    render(<EscapeHarness />)
    await waitFor(() => expect(screen.getByTestId('c1-state').textContent).toBe('rejected'))
  })

  it('P3-A4 + P3-A5：问证据遇 401 clock 显“手机时间不准”并通知全局；归因 failed(data=null) 不触发解锁门', { timeout: APP_TIMEOUT }, async () => {
    const clock = () => new Date(NOW_OK)
    const failedAttr = JSON.stringify({
      schema_version: 1,
      status: 'failed',
      reason: '持仓盈亏归因没有算出来，这一版不发；比例版照常',
      as_of: P,
      generated_at: NOW_OK,
      source: '站长持仓的一次性任务（复盘归因，ra-1）',
      data: null,
    })
    const c18 = await c18Gateway(clock, {
      actionsRaw: null,
      reviewRaw: failedAttr,
      askHandler: () => failJson(401, '请求时刻与服务器相差太多', 'clock'),
    })
    const plat = memoryPlatform(c18.transport, () => clock().getTime())
    const unlocker = makeUnlocker({ ok: false, reason: 'cancelled' })
    plat.unlocker = unlocker

    render(<LiveApp platform={plat} base="" clock={clock} syncRetryMs={[]} tickMs={600000} />)
    await waitFor(() => expect(screen.getByTestId('pair-code')).toBeTruthy())
    fireEvent.change(screen.getByTestId('pair-code'), { target: { value: c18.gw.code } })
    fireEvent.click(screen.getByTestId('pair-submit'))
    await waitFor(() => expect(screen.getByTestId('sub-review')).toBeTruthy())

    // P3-A5：归因 status=failed 且 data=null → 不弹 gate-bar、不触发禁截图，直接可读失败说明
    fireEvent.click(screen.getByTestId('sub-review'))
    await waitFor(() => expect(screen.getByTestId('rv-attr-reason')).toBeTruthy())
    expect(screen.queryByTestId('gate-bar')).toBeNull()
    expect(secureMock.calls[secureMock.calls.length - 1]).toBe(false)
    expect(unlocker.calls).toBe(0)

    // P3-A4：问证据遇 401 clock → 显示 ask-state-clock（“手机时间不准”）而非“模型不可达”
    fireEvent.click(screen.getByTestId('sub-candidates'))
    await waitFor(() => expect(screen.getAllByTestId('candidate').length).toBeGreaterThan(0))
    fireEvent.click(screen.getAllByTestId('candidate')[0])
    await waitFor(() => expect(screen.getByTestId('ask-open')).toBeTruthy())
    fireEvent.click(screen.getByTestId('ask-open'))
    fireEvent.change(screen.getByTestId('ask-input'), { target: { value: '有哪些公开证据？' } })
    fireEvent.click(screen.getByTestId('ask-submit'))
    await waitFor(() => expect(screen.getByTestId('ask-state-clock')).toBeTruthy())
    expect(screen.queryByTestId('ask-state-unreachable')).toBeNull()
    // 退回主壳层验证 Session.noteRejected 已触发全局 notice-clock 横幅（杀 M-P3A4）
    fireEvent.click(within(screen.getByRole('navigation')).getByText('今日'))
    await waitFor(() => expect(document.body.textContent).toContain('打开"自动设置时间"后再同步'))
  })
})
