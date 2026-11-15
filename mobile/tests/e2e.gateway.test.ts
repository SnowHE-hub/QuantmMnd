// @vitest-environment node
import { existsSync, readFileSync, writeFileSync } from 'node:fs'
import { beforeAll, describe, expect, it } from 'vitest'
import type { ActionRequest, SyncLatest, UsersDecisions, UsersToday } from '../src/contract/types'
import { vSyncLatest, vUsersDecisions, vUsersToday } from '../src/contract/validate'
import { GatewayError, newIdem } from '../src/data/gateway'
import { isCodeless4xx, isRefusal } from '../src/data/recorder'
import { holdingsView, parseHoldings } from '../src/data/holdings'
import { hasAmountsCapability, pairAmounts, parseAmounts } from '../src/data/amounts'
import { decisionTitle } from '../src/data/action'
import { findViolation } from '../src/contract/privacy'
import { stockIndex } from '../src/data/stocks'
import { vReconcile, vScoreboard, vStockDoc, vStockIndex } from '../src/contract/validate'
import { renderToStaticMarkup } from 'react-dom/server'
import { createElement } from 'react'
import { StockDetail } from '../src/pages/StockDetail'
import { Scoreboard } from '../src/pages/Scoreboard'
import { Reconcile } from '../src/pages/Reconcile'
import { Review } from '../src/pages/Review'
import { phoneExpected } from '../src/contract/calendar'
import type { TradingCalendar } from '../src/contract/types'
import { vCalendar as vCal } from '../src/contract/validate'
import { readFileSync as rf } from 'node:fs'
import { join } from 'node:path'
import { makeClock, readDoc, type Bundle } from '../src/data/snapshot'
import { buildToday } from '../src/data/today'
import { GwClient, HttpGateway, fetchTransport, memoryDeviceStore, pair, type DeviceStore, type Transport } from '../src/net/client'
import { sha256Hex } from '../src/net/sign'
import { webCryptoKey } from '../src/platform/memory'
import { SyncError, syncSnapshot } from '../src/net/sync'

// 端到端联调：客户端的签名、同步、读法、回执和动作，对着真的后端网关跑一遍。
//
// 网关要先在本机起好：后端 b3 分支（89ccde2）的代码、临时目录里的合成数据和临时账本、只监听 127.0.0.1。
// 起法见 mobile/README.md。这个测试平时跳过；设了环境变量 QM_E2E_INFO（网关启动时写下的
// 信息文件的路径）才跑：
//   QM_E2E_INFO=//wsl.localhost/Ubuntu/tmp/qm_e2e_info.json npx vitest run tests/e2e.gateway.test.ts
// 再设 QM_E2E_CTL（网关的控制文件）时，多跑"记录之后重新导出，决策日志里有刚记的那几条"；
// 网关起的时候给了 QM_E2E_UC_PORT 时，多跑用户链模式的那一条。
//
// 它不连任何生产地址：信息文件里写的端口只在 127.0.0.1 上。

const INFO_PATH = process.env.QM_E2E_INFO
const enabled = !!INFO_PATH && existsSync(INFO_PATH)
const d = enabled ? describe : describe.skip
const CTL_PATH = process.env.QM_E2E_CTL
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))

interface Info {
  data_date: string
  now: string
  later: string
  pairing_code: string
  port_a: number
  port_b: number
  port_uc?: number
  exports?: number
  export_error?: string
  holdings_dir?: string | null
}

d('对着本机的后端网关端到端联调', () => {
  let info: Info
  let store: DeviceStore
  let revokedCalls = 0
  let a: GwClient
  let b: GwClient
  let bundle: Bundle
  let deviceId: string
  const baseA = () => `http://127.0.0.1:${info.port_a}`
  const baseB = () => `http://127.0.0.1:${info.port_b}`

  beforeAll(async () => {
    info = JSON.parse(readFileSync(INFO_PATH!, 'utf8')) as Info
    store = memoryDeviceStore()
    deviceId = await pair({ base: baseA(), transport: fetchTransport, key: webCryptoKey(), store, code: info.pairing_code, name: 'e2e' })
    const onRevoked = () => {
      revokedCalls += 1
    }
    a = new GwClient({ base: baseA(), transport: fetchTransport, store, clock: () => new Date(info.now), onRevoked })
    b = new GwClient({ base: baseB(), transport: fetchTransport, store, clock: () => new Date(info.later), onRevoked })
  })

  it('配对：一次性配对码换到设备编号；同一个码不能再用', async () => {
    expect(deviceId).toMatch(/^d[0-9a-f]{12}$/)
    await expect(pair({ base: baseA(), transport: fetchTransport, key: webCryptoKey(), store: memoryDeviceStore(), code: info.pairing_code, name: 'again' })).rejects.toBeInstanceOf(GatewayError)
  })

  it('签名被网关接受；不带签名、改了路径的请求被拒', async () => {
    const r = await a.request('GET', '/m/v1/sync/latest')
    expect(r.status).toBe(200)
    const bare = await fetchTransport({ method: 'GET', url: `${baseA()}/m/v1/sync/latest`, headers: {} })
    expect(bare.status).toBe(401)
    await expect(a.request('GET', '/m/v1/sync/latest?x=1')).rejects.toBeInstanceOf(GatewayError)
  })

  it('同步：先 sync/latest，再按 /sync/g/<数据日>/<代>/<树>/<文件> 逐个取；用户树写 me；哈希链逐级核对', async () => {
    const res = await syncSnapshot(a)
    bundle = res.bundle
    expect(res.latest.data_date).toBe(info.data_date)
    expect(res.skipped).toEqual([])
    const keys = Object.keys(bundle.files)
    for (const f of ['judge/status.json', 'judge/calendar.json', 'judge/regime.json', 'judge/paper_summary.json', 'research/paper_orders.json', 'research/veto_summary.json', 'ops/health.json', 'ops/ledger.json', 'me/today.json', 'me/decisions.json']) {
      expect(keys).toContain(`${info.data_date}/${f}`)
    }
    expect(res.nFiles).toBe(keys.length)
    expect(keys.some((k) => k.includes('users/'))).toBe(false)
  })

  it('原始字节原样保存：再取一次，逐字节相同，哈希和响应头一致', async () => {
    const latest = JSON.parse(bundle.latestRaw!) as { data_date: string; generation: string }
    const r = await a.request('GET', `/m/v1/sync/g/${latest.data_date}/${latest.generation}/me/today.json`)
    const text = new TextDecoder().decode(r.bytes)
    expect(bundle.files[`${latest.data_date}/me/today.json`]).toBe(text)
    expect(await sha256Hex(new TextEncoder().encode(bundle.files[`${latest.data_date}/me/today.json`]))).toBe(r.headers['x-qm-sha256'])
  })

  it('中途被改过一个字节的文件：整份拒收', async () => {
    const flip: Transport = async (req) => {
      const r = await fetchTransport(req)
      if (req.url.endsWith('/judge/regime.json') && r.status === 200) {
        const body = r.body.slice()
        body[body.length - 3] ^= 1
        return { ...r, body }
      }
      return r
    }
    const bad = new GwClient({ base: baseA(), transport: flip, store, clock: () => new Date(info.now) })
    await expect(syncSnapshot(bad)).rejects.toMatchObject({ kind: 'hash' })
    await expect(syncSnapshot(bad)).rejects.toBeInstanceOf(SyncError)
  })

  it('真快照能被客户端读出来：每个文件都过结构校验，今日页拼得出合并卡', () => {
    const clock = makeClock(bundle, new Date(info.now))
    expect(clock.phone.ok).toBe(true)
    const m = buildToday(bundle, clock)
    expect(m.view.kind).toBe('ok')
    expect(m.sectionRows.filter((r) => r.status === 'failed')).toEqual([])
    const merged = m.cards.find((c) => c.merged)
    expect(merged?.item_id).toBe(`card:${info.data_date}:paper_orders`)
    expect(merged?.recordable.can).toBe(true)
    expect(m.hasPersonal).toBe(false)
    expect(m.freeze).not.toBeNull()
    expect(m.noAction.length).toBeGreaterThan(0)
  })

  it('后端 B3：真的 me/decisions.json 过结构校验；二乘二表为空并带说明；还没有任何记录', () => {
    const doc = readDoc<UsersDecisions>(bundle, 'me', 'decisions.json', vUsersDecisions)
    expect(doc).not.toBeNull()
    expect(doc!.env.status).toBe('ok')
    const x = doc!.env.data!
    expect(x.summary).toBeNull()
    expect(x.summary_note).toContain('不给 0')
    expect(x.mode).toBe('主链加网关日志')
    expect(x.incomplete_batches).toBe(0)
    expect(x.voided_batches).toEqual({ n: 0, n_actions: 0 })
    expect(x.window.to).toBe(info.data_date)
    expect(x.days.length).toBeGreaterThan(0)
    expect(x.days[0].decision_date).toBe(info.data_date)
    expect(x.days[0].recorded).toBe(0)
    expect(x.days[0].pending).toBeGreaterThan(0)
    expect(x.days[0].items).toEqual([])
  })

  it('后端 B3：真的 me/today.json 里合并卡带 recorded_items 和 total_items', () => {
    const doc = readDoc<UsersToday>(bundle, 'me', 'today.json', vUsersToday)
    const card = doc!.env.data!.items[`card:${info.data_date}:paper_orders`]
    expect(card.my_status).toBe('未记录')
    expect(card.recorded_items).toBe(0)
    expect(card.total_items).toBeGreaterThan(1)
    const m = buildToday(bundle, makeClock(bundle, new Date(info.now))).cards.find((c) => c.merged)!
    expect(m.total_items).toBe(card.total_items)
    expect(m.n_items).toBe(card.total_items)
  })

  it('回执和动作：合并卡用卡片编号，服务器展开；回执先于动作；响应带 n、batch_n、items、replay、receipt_where', async () => {
    const gw = new HttpGateway(a)
    const card = buildToday(bundle, makeClock(bundle, new Date(info.now))).cards.find((c) => c.merged)!
    const seen = await gw.seen({ ref_kind: card.view_ref.ref_kind, ref: card.view_ref.ref, item_id: card.item_id, client: '0.1.0' })
    expect(seen.data).toMatchObject({ first: true, where: '网关日志' })
    const again = await gw.seen({ ref_kind: card.view_ref.ref_kind, ref: card.view_ref.ref, item_id: card.item_id, client: '0.1.0' })
    expect(again.data).toMatchObject({ first: false, recorded_at: seen.data!.recorded_at })

    const req: ActionRequest = { idem: newIdem(), item_id: card.item_id, view_ref: card.view_ref, did: '照做', falsify_code: 'underperform_pool_20d', confidence: '中', client: '0.1.0' }
    const r = (await gw.act(req)).data!
    expect(r.n).toBe(card.n_items)
    expect(r.batch_n).toBe(card.n_items)
    expect(r.items).toHaveLength(card.n_items)
    expect(r.items.every((x) => x.item_id.startsWith(`${info.data_date}:paper_orders:`))).toBe(true)
    expect(r.seen).toBe(true)
    expect(r.timing).toBe('结果可见前')
    expect(r.replay).toBe(false)
    expect(r.receipt_where).toBe('网关日志')
    expect(r.hash).toMatch(/^[0-9a-f]{8}$/)

    const replay = (await gw.act(req)).data!
    expect(replay.replay).toBe(true)
    expect(replay.seq).toBe(r.seq)
    expect(replay.items).toEqual(r.items)
    // 后端 B4（771e1e6）：动作响应带着链上第一次写入的 did，两种模式都给
    expect(r.did).toBe('照做')
    expect(replay.did).toBe('照做')

    await expect(gw.act({ ...req, did: '不照做' })).rejects.toMatchObject({ httpStatus: 409, code: 'idem' })
  })

  it('后端 B3：记录之后重新导出再同步，决策日志里有刚记的那几条（逐条、主链、有回执、信心和证伪代码对得上），今日的合并卡全部记完', async () => {
    if (!CTL_PATH) return
    writeFileSync(CTL_PATH, 'export')
    let after: Info = info
    for (let i = 0; i < 40; i++) {
      await sleep(500)
      after = JSON.parse(readFileSync(INFO_PATH!, 'utf8')) as Info
      if ((after.exports ?? 0) > 0 || after.export_error) break
    }
    expect(after.export_error).toBeUndefined()
    expect(after.exports).toBe(1)
    // 重新导出用的是"几天之后"的时刻，所以从那个网关同步
    const res = await syncSnapshot(b, { data_date: info.data_date, generation: (JSON.parse(bundle.latestRaw!) as { generation: string }).generation })
    const x = readDoc<UsersDecisions>(res.bundle, 'me', 'decisions.json', vUsersDecisions)!.env.data!
    const day = x.days.find((y) => y.decision_date === info.data_date)!
    const n = buildToday(bundle, makeClock(bundle, new Date(info.now))).cards.find((c) => c.merged)!.n_items
    expect(day.recorded).toBe(n)
    expect(day.items).toHaveLength(n)
    for (const it of day.items) {
      expect(it).toMatchObject({ section: 'paper_orders', did: '照做', timing: '结果可见前', seen: '看到了当前冻结版', falsify_code: 'underperform_pool_20d', confidence: '中', chain: '主链', scorable: true })
      expect(it.hash).toMatch(/^[0-9a-f]{10}$/)
      // C11.1（B-2）：手机按结构化字段拼成"名称（代码.后缀） · 动作"，不原样显示后端的标题
      const names = stockIndex(res.bundle)
      const shown = decisionTitle(it, (tk) => names.get(tk)?.name ?? null)
      expect([it.title, shown]).toEqual([it.title, expect.stringMatching(/^\S+（[0-9]{6}\.(SH|SZ|BJ)） · (买入|卖出)$/)])
    }
    expect(x.mode).toBe('主链加网关日志')
    expect(x.incomplete_batches).toBe(0)
    expect(x.summary).toBeNull()
    const t = readDoc<UsersToday>(res.bundle, 'me', 'today.json', vUsersToday)!.env.data!
    const card = t.items[`card:${info.data_date}:paper_orders`]
    expect(card.my_status).toBe('照做')
    expect(card.recorded_items).toBe(card.total_items)
  })

  it('后端 B3：用户链模式下同一个编号内容不同，返回第一次的结果并标重放（不再 409）；回执和动作记在用户链', async () => {
    if (!info.port_uc) return
    const uc = new GwClient({ base: `http://127.0.0.1:${info.port_uc}`, transport: fetchTransport, store, clock: () => new Date(info.now) })
    const gw = new HttpGateway(uc)
    const card = buildToday(bundle, makeClock(bundle, new Date(info.now))).cards.find((c) => c.merged)!
    const seen = await gw.seen({ ref_kind: card.view_ref.ref_kind, ref: card.view_ref.ref, item_id: card.item_id, client: '0.1.0' })
    expect(seen.data!.where).toBe('用户链')
    const req: ActionRequest = { idem: newIdem(), item_id: card.item_id, view_ref: card.view_ref, did: '不照做', confidence: '低', client: '0.1.0' }
    const first = (await gw.act(req)).data!
    expect(first.replay).toBe(false)
    expect(first.receipt_where).toBe('用户链')
    expect(first.batch_n).toBe(card.n_items)
    expect(first.seen).toBe(true)
    const other = (await gw.act({ ...req, did: '照做' })).data!
    expect(other.replay).toBe(true)
    expect(other.seq).toBe(first.seq)
    expect(other.items).toEqual(first.items)
    // 后端 B4：重放响应里是第一次写入的 did，客户端据此分出"同一个编号、内容不同"
    expect(first.did).toBe('不照做')
    expect(other.did).toBe('不照做')
  })

  it('网关的拒绝：时间字段、个人持仓行、不存在的版本、写法不对的幂等编号', async () => {
    const gw = new HttpGateway(a)
    const card = buildToday(bundle, makeClock(bundle, new Date(info.now))).cards.find((c) => c.merged)!
    const base: ActionRequest = { idem: newIdem(), item_id: card.item_id, view_ref: card.view_ref, did: '照做', client: '0.1.0' }
    await expect(gw.act({ ...base, recorded_at: info.now } as ActionRequest)).rejects.toMatchObject({ httpStatus: 422, code: 'fields' })
    await expect(gw.act({ ...base, item_id: 'pv:3fa9c1d2e4b5a6f7:r01' })).rejects.toMatchObject({ httpStatus: 422, code: 'not_yet' })
    const ver = await gw.act({ ...base, view_ref: { ref_kind: 'freeze', ref: '0000000000000000' } }).catch((x: unknown) => x)
    expect(ver).toMatchObject({ httpStatus: 422, code: 'version', fromGateway: true })
    // 主控 C4：带网关代号的 4xx 才算被拒
    expect(isRefusal(ver)).toBe(true)
    // 后端 B6 起每个 4xx 都带代号（cfbda49）：这一条 422 现在也有代号，按被拒处理；没有代号的计次兜底仍然保留
    const bad = await gw.act({ ...base, idem: 'ABC' }).catch((x: unknown) => x)
    expect(bad).toMatchObject({ httpStatus: 422, fromGateway: true })
    expect(typeof (bad as { code: unknown }).code === 'string' && (bad as { code: string }).code !== '').toBe(true)
    expect(isRefusal(bad)).toBe(true)
    expect(isCodeless4xx(bad)).toBe(false)
  })

  it('过期口径：几天之后，网关的 sync/latest 说 overdue，手机自己按日历和应到时刻也判陈旧', async () => {
    const head = await b.json<SyncLatest>('GET', '/m/v1/sync/latest', undefined, vSyncLatest)
    expect(head.status).toBe('stale')
    expect(head.data?.now).toMatchObject({ behind: true, overdue: true })
    const later = buildToday(bundle, makeClock(bundle, new Date(info.later)))
    expect(later.view.kind).toBe('stale')
    if (later.view.kind === 'stale') expect(later.view.expected).toBe(head.data!.now!.expected_as_of)
    // 同一份快照在当时不算陈旧
    expect(buildToday(bundle, makeClock(bundle, new Date(info.now))).view.kind).toBe('ok')
  })

  it('晚记的照样收下，标成 late（recordable.can 为假不等于服务器拒绝）', async () => {
    const gw = new HttpGateway(b)
    const card = buildToday(bundle, makeClock(bundle, new Date(info.later))).cards.find((c) => c.merged)!
    expect(card.recordable.can).toBe(false)
    const r = (await gw.act({ idem: newIdem(), item_id: card.item_id, view_ref: card.view_ref, did: '不照做', client: '0.1.0' })).data!
    expect(r.timing).toBe('late')
    expect(r.n).toBe(card.n_items)
  })

  it('后端 B5：个股目录和个股文件、记分牌、对账都过得了结构校验，复盘是 missing；页面用真数据画得出来，没有禁用词，没有红绿', async () => {
    const at = (t: string, f: string) => readDoc<unknown>(bundle, t as 'judge', f, (() => null) as never)
    const idx = readDoc<unknown>(bundle, 'research', 'stocks.json', vStockIndex)!
    expect(idx.env.status).toBe('ok')
    const stocks = stockIndex(bundle)
    expect(stocks.size).toBeGreaterThan(0)
    for (const st of stocks.values()) {
      const doc = readDoc<unknown>(bundle, 'research', st.file, vStockDoc)!
      expect([st.file, doc.env.status, doc.env.reason]).toEqual([st.file, 'ok', null])
    }
    expect(readDoc<unknown>(bundle, 'judge', 'scoreboard.json', vScoreboard)!.env.status).toBe('ok')
    expect(readDoc<unknown>(bundle, 'judge', 'reconcile_system.json', vReconcile)!.env.status).toBe('ok')
    expect(at('research', 'review.json')!.env.status).toBe('missing')
    // 用合成世界的"现在"画页面
    const clock = makeClock(bundle, new Date(info.now))
    const sync = { online: true, last_sync_at: info.now }
    const words: string[] = JSON.parse(rf(join(__dirname, '..', 'scripts', 'forbidden_words.json'), 'utf8')).words
    const RED_GREEN = /\b(bg|text|border)-(ok|bad|red|green|emerald|rose|lime)(-|\b)/
    const pages = [
      ...[...stocks.keys()].map((t) => createElement(StockDetail, { bundle, clock, sync, ticker: t, onBack: () => undefined })),
      createElement(Scoreboard, { bundle, clock, sync }),
      createElement(Reconcile, { bundle, clock, sync }),
      createElement(Review, { bundle, clock, sync }),
    ]
    // 这个文件跑在 node 环境里：页面用服务端渲染成 HTML 再查
    for (const el of pages) {
      const html = renderToStaticMarkup(el)
      const text = html.replace(/<[^>]+>/g, '')
      expect(words.filter((w) => text.includes(w))).toEqual([])
      expect(RED_GREEN.test(html)).toBe(false)
    }
    const rec = renderToStaticMarkup(createElement(Reconcile, { bundle, clock, sync }))
    expect(rec.match(/data-testid="cell"/g)).toHaveLength(20)
  })

  it('后端 B7：同步下来的每一个快照文件、持仓比例版，过客户端的金额检查都不命中（照抄后端隐私闸之后不误拦真实形状）', async () => {
    const hits: string[] = []
    for (const [k, raw] of Object.entries(bundle.files)) {
      const v = findViolation(JSON.parse(raw))
      if (v) hits.push(`${k}：${v}`)
    }
    expect(hits).toEqual([])
    expect(Object.keys(bundle.files).length).toBeGreaterThan(10)
    if (info.holdings_dir) {
      const r = await a.request('GET', '/m/v1/me/holdings_ratio.json')
      const p = parseHoldings(new TextDecoder().decode(r.bytes))
      expect(p.ok ? '' : p.reason).toBe('')
      expect(findViolation(JSON.parse(new TextDecoder().decode(r.bytes)).data.page)).toBeNull()
    }
  })

  it('后端 B5：持仓比例版单独一条路由；哈希对得上，只有白名单的五个字段；电脑上没有时 200 加 missing', async () => {
    if (!info.holdings_dir || !CTL_PATH) return
    const r = await a.request('GET', '/m/v1/me/holdings_ratio.json')
    expect(r.headers['x-qm-sha256']).toBe(await sha256Hex(r.bytes))
    const p = parseHoldings(new TextDecoder().decode(r.bytes))
    expect(p.ok).toBe(true)
    if (!p.ok) return
    expect(p.doc.status).toBe('ok')
    expect(p.doc.data!.page.holdings.length).toBe(3)
    // 白名单 hr-1 是五个字段；后端 B7 起是 hr-2，多一个 rules（触发的规则编号）
    const want = p.doc.data!.page.whitelist === 'hr-2' ? ['action', 'holding_days', 'name', 'rules', 'ticker', 'weight_pct'] : ['action', 'holding_days', 'name', 'ticker', 'weight_pct']
    for (const row of p.doc.data!.page.holdings) expect(Object.keys(row).sort()).toEqual(want)
    const cal = readDoc<TradingCalendar>(bundle, 'judge', 'calendar.json', vCal)!.env.data!
    expect(holdingsView(p.doc, phoneExpected(cal, new Date(info.now))).kind).toBe('ok')
    // 电脑重启后还没重新生成
    writeFileSync(CTL_PATH, 'holdings_gone')
    await sleep(1500)
    const m = await a.request('GET', '/m/v1/me/holdings_ratio.json')
    const pm = parseHoldings(new TextDecoder().decode(m.bytes))
    expect(pm.ok && pm.doc.status).toBe('missing')
    expect(pm.ok && pm.doc.reason).toContain('还没有生成')
    writeFileSync(CTL_PATH, 'holdings')
    await sleep(2500)
    const back = parseHoldings(new TextDecoder().decode((await a.request('GET', '/m/v1/me/holdings_ratio.json')).bytes))
    expect(back.ok && back.doc.status).toBe('ok')
  })

  it('C12：金额版。旧网关（没有能力标记）回 404 no_route；新网关带能力标记，金额版过得了严格白名单，和比例版配得上，三列恒等', async () => {
    if (!info.holdings_dir) return
    const r = await a.request('GET', '/m/v1/me/holdings_ratio.json')
    const capable = hasAmountsCapability(r.headers['x-qm-capabilities'])
    // QM_E2E_AMOUNTS=on：联调的是打开了金额版开关的新网关，必须有能力标记、必须是 ok（不许悄悄走早退的分支）；off：必须是旧网关
    const expectAmounts = process.env.QM_E2E_AMOUNTS
    if (expectAmounts === 'on' || expectAmounts === 'off') expect(capable).toBe(expectAmounts === 'on')
    if (!capable) {
      // 旧网关：这条路由没有
      await expect(a.request('GET', '/m/v1/me/holdings_amounts.json')).rejects.toMatchObject({ httpStatus: 404 })
      return
    }
    expect(r.headers['x-qm-capabilities']).toBe('holdings_amounts=ha-1')
    const m = await a.request('GET', '/m/v1/me/holdings_amounts.json')
    const text = new TextDecoder().decode(m.bytes)
    const pa = parseAmounts(text)
    expect(pa.ok ? '' : pa.reason).toBe('')
    if (!pa.ok) return
    // 开关没开时是 missing；打开时 ok，并且和比例版配得上
    if (expectAmounts === 'on') expect(pa.doc.status).toBe('ok')
    if (pa.doc.status !== 'ok') {
      expect(pa.doc.data).toBeNull()
      return
    }
    expect(m.headers['x-qm-sha256']).toBe(await sha256Hex(m.bytes))
    const pr = parseHoldings(new TextDecoder().decode(r.bytes))
    expect(pr.ok).toBe(true)
    if (!pr.ok) return
    const pair = pairAmounts(pr.doc, pa.doc)
    expect(pair.ok ? '' : pair.reason).toBe('')
    expect(pa.doc.data!.holdings.length).toBe(pr.doc.data!.page.holdings.length)
    // 后端 0b5ef6a：定长补齐（1024 + 192 × 行数，补的是空格，哈希算在补齐后的字节上）；成本口径是认识的代号；比例版有占比的行市值不为空
    expect(m.bytes.length).toBe(1024 + 192 * pa.doc.data!.holdings.length)
    expect(text.endsWith(' ')).toBe(true)
    expect(pa.doc.data!.cost_basis).toBe('moving_weighted_avg_incl_fees')
    expect(pair.ok && pair.paired.costBasis).toBe('mwa_incl_fees')
    pr.doc.data!.page.holdings.forEach((h, i) => {
      if (h.weight_pct !== null) expect([h.ticker, pa.doc.data!.holdings[i].market_value === null]).toEqual([h.ticker, false])
    })
  })

  it('吊销：下一个请求收到 401 revoked，密钥被清掉，上层被通知，之后不再发请求', async () => {
    const r = await a.request('POST', `/m/v1/owner/devices/${deviceId}/revoke`)
    expect(r.status).toBe(200)
    expect(revokedCalls).toBe(0)
    await expect(a.request('GET', '/m/v1/sync/latest')).rejects.toMatchObject({ httpStatus: 401, code: 'revoked' })
    expect(store.get()).toBeNull()
    expect(revokedCalls).toBe(1)
    await expect(syncSnapshot(a)).rejects.toMatchObject({ code: 'unpaired' })
  })
})
