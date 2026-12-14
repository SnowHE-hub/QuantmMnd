import type { SyncState } from '../contract/types'
import { GatewayError, type Gateway } from '../data/gateway'
import { parseHoldings, type HoldingsCache } from '../data/holdings'
import { hasAmountsCapability, parseAmounts, type AmountsCache } from '../data/amounts'
import { parseActions, type ActionsCache } from '../data/holdingsActions'
import { parseAttribution, type AttrCache } from '../data/review'
import { clearHistory } from '../data/assistant'
import type { ActualQueueItem, ActualRejectedRecord, ActualSentRecord, ListStore, Parked, QueueItem, QueuePersist, SentRecord } from '../data/recorder'
import { EMPTY_BUNDLE, readLatest, type Bundle } from '../data/snapshot'
import { GwClient, HttpGateway, memoryDeviceStore, pair, type DeviceStore } from '../net/client'
import { sha256Hex } from '../net/sign'
import { IDEM_RE } from '../contract/types'
import { SyncError, syncSnapshot } from '../net/sync'
import { TransportError, type Platform } from '../platform/types'
import { parseTs } from '../util/time'
import { parseUsage, type UsageStore } from './usage'

// 联网模式下的一次会话：配对、读回加密缓存、同步、吊销。不依赖界面框架，便于单独测试。
//
// 落在手机上的三样东西（都经平台的加密存储，真机上是 Android Keystore 里的密钥加密）：
//   device    设备编号。私钥不在这里，在 Keystore 里，应用拿不到。
//   snapshot  上一次同步下来的整份快照。只留 24 小时：超过就删掉，不再显示。
//   queue     离线时待发的回执和动作。
//   parked    没记成的记录：被电脑明确拒绝的，和试了几次没有结果、等用户处理的。用户点掉才删。
//   receipts  发成功、还没有在快照里出现的回执：重开应用后卡片上仍看得出已经记过。
//   usage     使用计数（打开次数和停留时间，按北京日期分天）。只在本机，不上传。
//   holdings  站长持仓的比例版（后端 B5）。和快照分开取、分开缓存，同样只留 24 小时。只有白名单 hr-1 的五个字段。
// 设备被吊销或本机清空时四样连同两把密钥一起清掉。

export const CACHE_TTL_MS = 24 * 3600 * 1000
/** 手机时间比缓存的保存时刻还早这么多：时间被往回拨了，缓存同样按过期处理（与原生存储的口径相同） */
export const CLOCK_BACK_MS = 60 * 1000
/** 应用开着时同步失败，隔多久自动再试。依次取用，最后一个一直用下去 */
export const DEFAULT_SYNC_RETRY_MS = [15000, 30000, 60000, 120000, 300000]

export type Notice =
  /** 被网关以 clock 拒绝：手机时间与电脑相差过大 */
  | { kind: 'clock' }
  /** 证书不被信任，或主机名不符 */
  | { kind: 'tls' }
  /** 同步下来的内容没通过核对，整份拒收；手机上原来那份没动 */
  | { kind: 'rejected'; message: string }
  /** 缓存超过 24 小时，已经删掉 */
  | { kind: 'cache_expired' }
  /** 网关拒绝了这次请求（别的原因） */
  | { kind: 'refused'; message: string }

export interface SessionState {
  phase: 'boot' | 'unpaired' | 'ready' | 'revoked'
  deviceId: string | null
  bundle: Bundle
  sync: SyncState
  syncing: boolean
  notice: Notice | null
  /** 持仓比例版的缓存；没有取到、或已过 24 小时被清掉是 null */
  holdings?: HoldingsCache | null
  /** 最近一次取持仓比例版没有换上新的一份时的说明（连不上、被拒收、不是站长）；成功后清掉 */
  holdingsNote?: string | null
  /** C12：持仓金额版的缓存（加密落地，24 小时）。网关没有金额版、没取到、被拒收、过期都是 null */
  amounts?: AmountsCache | null
  /** C12：金额版没有换上的说明。网关没有金额版这条路由时也写一句 */
  amountsNote?: string | null
  /** C18：C13 持仓行为的缓存（加密落地，24 小时）；没有取到、拒收、过期都是 null */
  actions?: ActionsCache | null
  /** C18：持仓行为没有换上的说明 */
  actionsNote?: string | null
  /** C18：C14 持仓盈亏归因比例版的缓存（加密落地，24 小时）；没有取到、拒收、过期都是 null */
  reviewAttr?: AttrCache | null
  /** C18：持仓盈亏归因没有换上的说明 */
  reviewAttrNote?: string | null
}

const HOLDINGS_PATH = '/m/v1/me/holdings_ratio.json'
const AMOUNTS_PATH = '/m/v1/me/holdings_amounts.json'
const ACTIONS_PATH = '/m/v1/me/holdings_actions.json'
const REVIEW_ATTR_PATH = '/m/v1/me/review_attribution.json'
/** C12：网关没有金额版时写的那一句 */
export const NO_AMOUNTS_NOTE = '家里电脑的网关这一版没有金额，只显示占比'
const DEC = new TextDecoder('utf-8', { fatal: true })

interface CacheFile {
  v: 1
  synced_at: string
  bundle: Bundle
}

export class Session {
  state: SessionState = { phase: 'boot', deviceId: null, bundle: EMPTY_BUNDLE, sync: { online: false, last_sync_at: null }, syncing: false, notice: null, holdings: null, holdingsNote: null, amounts: null, amountsNote: null, actions: null, actionsNote: null, reviewAttr: null, reviewAttrNote: null }
  /** C12：最近一次通过签名的持仓响应里，能力标记有没有金额版 ha-1 */
  private amountsCapable = false
  private readonly devices: DeviceStore = memoryDeviceStore()
  private readonly client: GwClient
  readonly gateway: Gateway
  readonly queue: QueuePersist
  readonly parked: ListStore<Parked>
  readonly receipts: ListStore<SentRecord>
  readonly actualQueue: ListStore<ActualQueueItem>
  readonly actualReceipts: ListStore<ActualSentRecord>
  readonly actualRejected: ListStore<ActualRejectedRecord>
  readonly usage: UsageStore
  /** 每次吊销或本机清空加一。跨过 await 的操作回来时发现它变了，就不能再往存储里写东西 */
  private epoch = 0
  private failures = 0
  private retryTimer: ReturnType<typeof setTimeout> | undefined

  constructor(
    private readonly p: Platform,
    private readonly o: {
      base: string
      clock?: () => Date
      onChange?: (s: SessionState) => void
      /** 应用开着时同步失败后的自动重试间隔；不给就不自动重试 */
      syncRetryMs?: number[]
    },
  ) {
    this.client = new GwClient({ base: o.base, transport: p.transport, store: this.devices, clock: o.clock, onRevoked: () => void this.revoke() })
    this.gateway = new HttpGateway(this.client, (e) => this.noteRejected(e))
    this.queue = this.listStore<QueueItem>('queue')
    this.parked = this.listStore<Parked>('parked')
    this.receipts = this.listStore<SentRecord>('receipts')
    this.actualQueue = this.listStore<ActualQueueItem>('actual_queue')
    this.actualReceipts = this.listStore<ActualSentRecord>('actual_receipts')
    this.actualRejected = this.listStore<ActualRejectedRecord>('actual_rejected')
    this.usage = this.initUsage()
  }

  /** 一份加密落地的列表。空了就删文件。吊销或清空之后不再写回去 */
  private listStore<T>(name: string): ListStore<T> {
    return {
      load: async () => {
        const r = await this.p.store.get(name)
        if (r.kind !== 'found') return []
        try {
          const x: unknown = JSON.parse(r.data)
          return Array.isArray(x) ? (x as T[]) : []
        } catch {
          return []
        }
      },
      save: async (items) => {
        if (this.state.phase !== 'ready') return
        const ep = this.epoch
        if (items.length === 0) await this.p.store.remove(name)
        else await this.p.store.put(name, JSON.stringify(items))
        // 写的过程中被吊销或清空了：刚写下去的要再删掉
        if (ep !== this.epoch) await this.p.store.remove(name).catch(() => undefined)
      },
    }
  }

  private initUsage(): UsageStore {
    return {
      load: async () => {
        const r = await this.p.store.get('usage')
        return r.kind === 'found' ? parseUsage(r.data) : {}
      },
      save: async (log) => {
        // 清空或吊销之后不再写回去
        if (this.state.phase !== 'ready') return
        await this.p.store.put('usage', JSON.stringify(log))
      },
    }
  }

  private now(): Date {
    return this.o.clock ? this.o.clock() : new Date()
  }

  private set(patch: Partial<SessionState>): void {
    this.state = { ...this.state, ...patch }
    this.o.onChange?.(this.state)
  }

  /** 启动：读回设备编号和缓存。不联网。 */
  async boot(): Promise<void> {
    const dev = await this.p.store.get('device')
    let deviceId: string | null = null
    if (dev.kind === 'found') {
      try {
        const j = JSON.parse(dev.data) as { deviceId?: unknown }
        if (typeof j.deviceId === 'string') deviceId = j.deviceId
      } catch {
        deviceId = null
      }
    }
    // 设备编号和 Keystore 里的密钥要同时在，缺一样都算没配对。
    if (deviceId === null || !(await this.p.key.has())) {
      this.set({ phase: 'unpaired', deviceId: null })
      return
    }
    this.devices.set({ deviceId, sign: (m) => this.p.key.sign(m) })
    const holdings = await this.loadHoldings()
    if (holdings !== null) this.set({ holdings })
    const amounts = await this.loadAmounts()
    if (amounts !== null) this.set({ amounts })
    const actions = await this.loadActions()
    if (actions !== null) this.set({ actions })
    const reviewAttr = await this.loadReviewAttr()
    if (reviewAttr !== null) this.set({ reviewAttr })
    const snap = await this.p.store.get('snapshot', CACHE_TTL_MS)
    if (snap.kind === 'found') {
      try {
        const c = JSON.parse(snap.data) as CacheFile
        if (c.v === 1 && c.bundle && typeof c.bundle.files === 'object') {
          this.set({ phase: 'ready', deviceId, bundle: c.bundle, sync: { online: false, last_sync_at: c.synced_at } })
          return
        }
      } catch {
        // 缓存读不懂：当作没有
      }
      await this.p.store.remove('snapshot')
    }
    this.set({ phase: 'ready', deviceId, notice: snap.kind === 'expired' ? { kind: 'cache_expired' } : null })
  }

  /** 用一次性配对码配对。配对码不落地。 */
  async pairWith(code: string, name: string): Promise<{ ok: true } | { ok: false; reason: string }> {
    const c = code.trim().toLowerCase()
    if (!IDEM_RE.test(c)) return { ok: false, reason: '配对码是 32 位的十六进制字符（0 到 9、a 到 f），请照电脑上显示的输入' }
    try {
      const deviceId = await pair({ base: this.o.base, transport: this.p.transport, key: this.p.key, store: this.devices, code: c, name: name.trim().slice(0, 40) || '手机' })
      await this.p.store.put('device', JSON.stringify({ deviceId }))
      this.set({ phase: 'ready', deviceId, notice: null, bundle: EMPTY_BUNDLE, sync: { online: true, last_sync_at: null } })
      return { ok: true }
    } catch (e) {
      return { ok: false, reason: this.describe(e) }
    }
  }

  private describe(e: unknown): string {
    if (e instanceof TransportError) {
      if (e.kind === 'tls') return '家里电脑的证书没有通过校验，没有连接'
      if (e.kind === 'unconfigured') return '这个安装包里没有网关地址'
      return '联系不上家里的电脑'
    }
    if (e instanceof GatewayError) return e.message
    if (e instanceof SyncError) return e.message
    return '没有成功'
  }

  private nSynced = 0

  /**
   * 缓存只留 24 小时。不只在冷启动时查：应用开着的时候，每次回到前台、每次同步失败、定时器每到点都要查一次
   * （Judge C3 的 BL-1：进程可以活好几天）。过期了就把内存里的快照清掉、删掉落地的文件，并提示。
   * 返回这一次有没有清掉。
   */
  /** 手上这份快照此刻是不是已经过了 24 小时（或手机时间被往回拨了）。纯判断，不改状态；界面每次显示之前也用它 */
  cacheOverAge(): boolean {
    if (this.state.phase !== 'ready' || this.state.bundle.latestRaw === null) return false
    const at = parseTs(this.state.sync.last_sync_at)
    const age = at === null ? Number.POSITIVE_INFINITY : this.now().getTime() - at.getTime()
    return !(age < CACHE_TTL_MS && age > -CLOCK_BACK_MS)
  }

  /** 持仓比例版的缓存此刻是不是已经过了 24 小时（或手机时间被往回拨了） */
  holdingsOverAge(): boolean {
    const h = this.state.holdings
    if (this.state.phase !== 'ready' || !h) return false
    const at = parseTs(h.fetched_at)
    const age = at === null ? Number.POSITIVE_INFINITY : this.now().getTime() - at.getTime()
    return !(age < CACHE_TTL_MS && age > -CLOCK_BACK_MS)
  }

  /** C12：金额版的缓存此刻是不是已经过了 24 小时（或手机时间被往回拨了） */
  amountsOverAge(): boolean {
    const a = this.state.amounts
    if (this.state.phase !== 'ready' || !a) return false
    const at = parseTs(a.fetched_at)
    const age = at === null ? Number.POSITIVE_INFINITY : this.now().getTime() - at.getTime()
    return !(age < CACHE_TTL_MS && age > -CLOCK_BACK_MS)
  }

  /** C18：持仓行为的缓存此刻是不是已经过了 24 小时（或手机时间被往回拨了） */
  actionsOverAge(): boolean {
    const a = this.state.actions
    if (this.state.phase !== 'ready' || !a) return false
    const at = parseTs(a.fetched_at)
    const age = at === null ? Number.POSITIVE_INFINITY : this.now().getTime() - at.getTime()
    return !(age < CACHE_TTL_MS && age > -CLOCK_BACK_MS)
  }

  /** C18：持仓盈亏归因的缓存此刻是不是已经过了 24 小时（或手机时间被往回拨了） */
  reviewAttrOverAge(): boolean {
    const r = this.state.reviewAttr
    if (this.state.phase !== 'ready' || !r) return false
    const at = parseTs(r.fetched_at)
    const age = at === null ? Number.POSITIVE_INFINITY : this.now().getTime() - at.getTime()
    return !(age < CACHE_TTL_MS && age > -CLOCK_BACK_MS)
  }

  async checkCache(): Promise<boolean> {
    if (this.actionsOverAge()) {
      this.set({ actions: null })
      try {
        await this.p.store.remove('actions')
      } catch {
        // 删不掉：内存里已经清了，下次冷启动时原生存储会按期限再删一次
      }
    }
    if (this.reviewAttrOverAge()) {
      this.set({ reviewAttr: null })
      try {
        await this.p.store.remove('review_attr')
      } catch {
        // 删不掉：内存里已经清了，下次冷启动时原生存储会按期限再删一次
      }
    }
    if (this.amountsOverAge()) {
      this.set({ amounts: null })
      try {
        await this.p.store.remove('amounts')
      } catch {
        // 删不掉：内存里已经清了，下次冷启动时原生存储会按期限再删一次
      }
    }
    if (this.holdingsOverAge()) {
      this.set({ holdings: null })
      try {
        await this.p.store.remove('holdings')
      } catch {
        // 删不掉：内存里已经清了，下次冷启动时原生存储会按期限再删一次
      }
    }
    if (!this.cacheOverAge()) return false
    this.set({ bundle: EMPTY_BUNDLE, notice: { kind: 'cache_expired' } })
    try {
      await this.p.store.remove('snapshot')
    } catch {
      // 删不掉：内存里已经清了，下次冷启动时原生存储会按期限再删一次
    }
    return true
  }

  private clearRetry(): void {
    if (this.retryTimer !== undefined) clearTimeout(this.retryTimer)
    this.retryTimer = undefined
  }

  /** 应用开着时同步失败：隔一阵自动再试，间隔逐次拉长。成功、吊销、清空、关掉应用时取消 */
  private scheduleRetry(): void {
    const delays = this.o.syncRetryMs
    if (!delays || delays.length === 0) return
    this.clearRetry()
    const d = delays[Math.min(this.failures, delays.length - 1)]
    this.failures += 1
    this.retryTimer = setTimeout(() => {
      this.retryTimer = undefined
      void this.syncNow()
    }, d)
  }

  /** 应用关掉（界面卸载）时调用 */
  dispose(): void {
    this.clearRetry()
  }

  /** 同步一次。成功才换上新的一份并落地；失败时手机上原来那份不动。 */
  async syncNow(): Promise<void> {
    if (this.state.phase !== 'ready' || this.state.syncing) return
    this.clearRetry()
    const ep = this.epoch
    this.set({ syncing: true })
    // C11.1（Judge C11 的 B-3）：一次同步只探一次局域网。告诉原生一侧新的一轮开始了（在家先走局域网）
    if (this.p.newRound) await this.p.newRound().catch(() => undefined)
    try {
      const cur = readLatest(this.state.bundle)
      const r = await syncSnapshot(this.client, cur ? { data_date: cur.data_date, generation: cur.generation } : null)
      // 同步途中被吊销或清空了：不换上，不落地
      if (ep !== this.epoch || (this.state.phase as string) !== 'ready') {
        this.set({ syncing: false })
        return
      }
      const at = this.now().toISOString().replace(/\.\d{3}Z$/, 'Z')
      const cache: CacheFile = { v: 1, synced_at: at, bundle: r.bundle }
      await this.p.store.put('snapshot', JSON.stringify(cache))
      // 写盘的那一下被吊销或清空了：刚写下去的快照要再删掉，也不换上
      if (ep !== this.epoch || (this.state.phase as string) !== 'ready') {
        await this.p.store.remove('snapshot').catch(() => undefined)
        this.set({ syncing: false })
        return
      }
      this.nSynced += 1
      this.failures = 0
      this.set({ bundle: r.bundle, sync: { online: true, last_sync_at: at, n_synced: this.nSynced }, notice: null, syncing: false })
      // 持仓比例版另走一条路由、另存一份。它取不到、或者处理时出了意料之外的错，都不影响快照（Judge C5 复核的 F-3：两条路隔开）
      try {
        await this.syncHoldings(ep)
      } catch {
        if (ep === this.epoch && this.state.phase === 'ready') this.set({ holdingsNote: '处理持仓比例版时出了错，没有保存；快照不受影响' })
      }
      // C12：金额版再另走一条路由、另存一份；它出了任何错都不影响快照和比例版
      try {
        await this.syncAmounts(ep)
      } catch {
        if (ep === this.epoch && this.state.phase === 'ready') this.set({ amountsNote: '处理持仓金额版时出了错，没有保存；比例版不受影响' })
      }
      // C18：C13 持仓行为另走一条路由、另存一份；它出了任何错都不影响快照、比例版和金额版
      try {
        await this.syncActions(ep)
      } catch {
        if (ep === this.epoch && this.state.phase === 'ready') this.set({ actionsNote: '处理持仓行为时出了错，没有保存；快照不受影响' })
      }
      // C18：C14 持仓盈亏归因另走一条路由、另存一份；它出了任何错都不影响快照和其他数据
      try {
        await this.syncReviewAttr(ep)
      } catch {
        if (ep === this.epoch && this.state.phase === 'ready') this.set({ reviewAttrNote: '处理持仓盈亏归因时出了错，没有保存；复盘其他部分不受影响' })
      }
    } catch (e) {
      if (ep !== this.epoch || (this.state.phase as string) !== 'ready') {
        // 同步途中被吊销：已经清空，不再改状态
        this.set({ syncing: false })
        return
      }
      // 没同步成：手上那份如果已经过了 24 小时，现在就清掉，不等下次冷启动
      const expired = await this.checkCache()
      this.scheduleRetry()
      const last = this.state.sync.last_sync_at
      if (e instanceof TransportError) {
        this.set({ sync: { online: false, last_sync_at: last, n_synced: this.nSynced }, notice: e.kind === 'tls' ? { kind: 'tls' } : this.state.notice, syncing: false })
      } else if (e instanceof GatewayError && e.code === 'clock' && e.fromGateway) {
        this.set({ sync: { online: true, last_sync_at: last, n_synced: this.nSynced }, notice: { kind: 'clock' }, syncing: false })
      } else if (e instanceof SyncError) {
        this.set({ sync: { online: true, last_sync_at: last, n_synced: this.nSynced }, notice: { kind: 'rejected', message: e.message }, syncing: false })
      } else if (e instanceof GatewayError) {
        this.set({ sync: { online: e.httpStatus !== 0, last_sync_at: last, n_synced: this.nSynced }, notice: { kind: 'refused', message: e.message }, syncing: false })
      } else {
        this.set({ sync: { online: false, last_sync_at: last, n_synced: this.nSynced }, syncing: false })
      }
      // 内容刚因为过期被清掉：这件事要说，不让别的失败提示把它盖掉（证书不对除外，那一条更要紧）
      if (expired && this.state.notice?.kind !== 'tls') this.set({ notice: { kind: 'cache_expired' } })
    }
  }

  /** 冷启动时读回持仓比例版的缓存（原生存储按 24 小时的期限删）。读不懂、核对不过的直接删掉 */
  private async loadHoldings(): Promise<HoldingsCache | null> {
    const r = await this.p.store.get('holdings', CACHE_TTL_MS)
    if (r.kind !== 'found') return null
    try {
      const c = JSON.parse(r.data) as HoldingsCache
      if (c.v === 1 && typeof c.fetched_at === 'string' && typeof c.raw === 'string' && parseHoldings(c.raw).ok) return c
    } catch {
      // 读不懂：当作没有
    }
    await this.p.store.remove('holdings').catch(() => undefined)
    return null
  }

  /**
   * 取一次持仓比例版（mobile_gateway.md 6.4）。响应头的 X-QM-Sha256 要和字节对上；内容要过白名单。
   * 过了才加密落地并换上；没过的不落地，手上原来那份不动（它仍受 24 小时的期限管）。
   * 只有站长能取：成员会被 403 拒绝，这时写明原因，不算出错。
   */
  async syncHoldings(ep = this.epoch): Promise<void> {
    if (this.state.phase !== 'ready') return
    let raw: string
    let want: string | undefined
    try {
      const r = await this.client.request('GET', HOLDINGS_PATH)
      // C12：通过了签名的响应带能力标记；有 holdings_amounts=ha-1 才去取金额版
      this.amountsCapable = hasAmountsCapability(r.headers['x-qm-capabilities'])
      want = r.headers['x-qm-sha256']
      if (want !== undefined && want !== (await sha256Hex(r.bytes))) throw new Error('hash')
      raw = DEC.decode(r.bytes)
    } catch (e) {
      if (ep !== this.epoch || this.state.phase !== 'ready') return
      let note = '这次没有取到持仓比例版，手机上原来那份（如果有）没有动'
      if (e instanceof Error && e.message === 'hash') note = '持仓比例版的哈希和响应头对不上，没有保存'
      else if (e instanceof GatewayError && e.httpStatus === 403 && e.fromGateway) note = '持仓比例版只给站长，这台设备取不到'
      this.set({ holdingsNote: note })
      return
    }
    const parsed = parseHoldings(raw)
    if (!parsed.ok) {
      if (ep === this.epoch && this.state.phase === 'ready') this.set({ holdingsNote: parsed.reason })
      return
    }
    // 哈希头：和快照同一个口径，缺了就拒收。只有网关的 missing、failed 答复（没有内容）可以不带（Judge C5 I-5）
    if (want === undefined && !(parsed.doc.data === null && (parsed.doc.status === 'missing' || parsed.doc.status === 'failed'))) {
      if (ep === this.epoch && this.state.phase === 'ready') this.set({ holdingsNote: '持仓比例版的响应没有带哈希头，没有保存' })
      return
    }
    if (ep !== this.epoch || this.state.phase !== 'ready') return
    const cache: HoldingsCache = { v: 1, fetched_at: this.now().toISOString().replace(/\.\d{3}Z$/, 'Z'), raw }
    let note: string | null = null
    try {
      await this.p.store.put('holdings', JSON.stringify(cache))
    } catch {
      note = '持仓比例版没能保存到手机上；这次运行里照样显示'
    }
    // 写盘的那一下被吊销或清空了：刚写下去的再删掉，不换上
    if (ep !== this.epoch || (this.state.phase as string) !== 'ready') {
      await this.p.store.remove('holdings').catch(() => undefined)
      return
    }
    this.set({ holdings: cache, holdingsNote: note })
  }

  /** C12：冷启动时读回金额版的缓存（原生存储按 24 小时的期限删）。读不懂、核对不过的直接删掉 */
  private async loadAmounts(): Promise<AmountsCache | null> {
    const r = await this.p.store.get('amounts', CACHE_TTL_MS)
    if (r.kind !== 'found') return null
    try {
      const c = JSON.parse(r.data) as AmountsCache
      if (c.v === 1 && typeof c.fetched_at === 'string' && typeof c.raw === 'string' && parseAmounts(c.raw).ok) return c
    } catch {
      // 读不懂：当作没有
    }
    await this.p.store.remove('amounts').catch(() => undefined)
    return null
  }

  /** C12：不再有金额（网关没有这条路由、拒收、不是站长）：手上那份也清掉，只显示比例 */
  private async dropAmounts(note: string | null): Promise<void> {
    this.set({ amounts: null, amountsNote: note })
    await this.p.store.remove('amounts').catch(() => undefined)
  }

  /**
   * C12：取一次持仓金额版（mobile_gateway.md 6.5 节、10 节第 18b 条）。
   * 只在最近一次持仓响应的能力标记里有 holdings_amounts=ha-1 时才取；没有就当这个网关没有金额，只显示比例。
   * 响应头的 X-QM-Sha256 要和字节对上；内容严格按白名单核对，多一个键、少一个键、写法不对，整份拒收（手上原来那份也清掉）。
   * 过了才加密落地（'amounts'，和快照一样 24 小时）。金额只在这里和加密存储里，不写日志、不进提醒。
   */
  async syncAmounts(ep = this.epoch): Promise<void> {
    if (this.state.phase !== 'ready') return
    if (!this.amountsCapable) {
      await this.dropAmounts(NO_AMOUNTS_NOTE)
      return
    }
    let raw: string
    let want: string | undefined
    try {
      const r = await this.client.request('GET', AMOUNTS_PATH)
      want = r.headers['x-qm-sha256']
      if (want !== undefined && want !== (await sha256Hex(r.bytes))) throw new Error('hash')
      raw = DEC.decode(r.bytes)
    } catch (e) {
      if (ep !== this.epoch || this.state.phase !== 'ready') return
      if (e instanceof GatewayError && e.httpStatus === 404 && e.fromGateway) {
        // 能力标记说有、路由却回 no_route：按"这个网关没有金额"处理
        await this.dropAmounts(NO_AMOUNTS_NOTE)
        return
      }
      if (e instanceof Error && e.message === 'hash') {
        await this.dropAmounts('持仓金额版的哈希和响应头对不上，没有保存；只显示占比')
        return
      }
      if (e instanceof GatewayError && e.httpStatus === 403 && e.fromGateway) {
        await this.dropAmounts('持仓金额版只给站长，这台设备取不到')
        return
      }
      this.set({ amountsNote: '这次没有取到持仓金额版，手机上原来那份（如果有）没有动' })
      return
    }
    const parsed = parseAmounts(raw)
    if (!parsed.ok) {
      if (ep === this.epoch && this.state.phase === 'ready') await this.dropAmounts(`${parsed.reason}；只显示占比`)
      return
    }
    if (want === undefined && !(parsed.doc.data === null && (parsed.doc.status === 'missing' || parsed.doc.status === 'failed'))) {
      if (ep === this.epoch && this.state.phase === 'ready') await this.dropAmounts('持仓金额版的响应没有带哈希头，没有保存；只显示占比')
      return
    }
    if (ep !== this.epoch || this.state.phase !== 'ready') return
    const cache: AmountsCache = { v: 1, fetched_at: this.now().toISOString().replace(/\.\d{3}Z$/, 'Z'), raw }
    let note: string | null = null
    try {
      await this.p.store.put('amounts', JSON.stringify(cache))
    } catch {
      note = '持仓金额版没能保存到手机上；这次运行里照样显示'
    }
    if (ep !== this.epoch || (this.state.phase as string) !== 'ready') {
      await this.p.store.remove('amounts').catch(() => undefined)
      return
    }
    this.set({ amounts: cache, amountsNote: note })
  }

  /** C18：冷启动时读回持仓行为的缓存（原生存储按 24 小时的期限删）。读不懂、核对不过的直接删掉 */
  private async loadActions(): Promise<ActionsCache | null> {
    const r = await this.p.store.get('actions', CACHE_TTL_MS)
    if (r.kind !== 'found') return null
    try {
      const c = JSON.parse(r.data) as ActionsCache
      if (c.v === 1 && typeof c.fetched_at === 'string' && typeof c.raw === 'string' && parseActions(c.raw).ok) return c
    } catch {
      // 读不懂：当作没有
    }
    await this.p.store.remove('actions').catch(() => undefined)
    return null
  }

  private async dropActions(note: string | null): Promise<void> {
    this.set({ actions: null, actionsNote: note })
    await this.p.store.remove('actions').catch(() => undefined)
  }

  /** C18：取一次 C13 持仓行为（mobile_gateway.md 6.6）。校验哈希与严格白名单；仅站长可取；加密落地 24 小时 */
  async syncActions(ep = this.epoch): Promise<void> {
    if (this.state.phase !== 'ready') return
    let raw: string
    let want: string | undefined
    try {
      const r = await this.client.request('GET', ACTIONS_PATH)
      want = r.headers['x-qm-sha256']
      if (want !== undefined && want !== (await sha256Hex(r.bytes))) throw new Error('hash')
      raw = DEC.decode(r.bytes)
    } catch (e) {
      if (ep !== this.epoch || this.state.phase !== 'ready') return
      if (e instanceof GatewayError && e.httpStatus === 404 && e.fromGateway) {
        await this.dropActions(null)
        return
      }
      if (e instanceof Error && e.message === 'hash') {
        await this.dropActions('持仓行为的哈希和响应头对不上，没有保存')
        return
      }
      if (e instanceof GatewayError && e.httpStatus === 403 && e.fromGateway) {
        await this.dropActions('持仓行为只给站长，这台设备取不到')
        return
      }
      this.set({ actionsNote: '这次没有取到持仓行为，手机上原来那份（如果有）没有动' })
      return
    }
    const parsed = parseActions(raw)
    if (!parsed.ok) {
      if (ep === this.epoch && this.state.phase === 'ready') await this.dropActions(parsed.reason)
      return
    }
    if (want === undefined && !(parsed.doc.data === null && (parsed.doc.status === 'missing' || parsed.doc.status === 'failed'))) {
      if (ep === this.epoch && this.state.phase === 'ready') await this.dropActions('持仓行为的响应没有带哈希头，没有保存')
      return
    }
    if (ep !== this.epoch || this.state.phase !== 'ready') return
    const cache: ActionsCache = { v: 1, fetched_at: this.now().toISOString().replace(/\.\d{3}Z$/, 'Z'), raw }
    let note: string | null = null
    try {
      await this.p.store.put('actions', JSON.stringify(cache))
    } catch {
      note = '持仓行为没能保存到手机上；这次运行里照样显示'
    }
    if (ep !== this.epoch || (this.state.phase as string) !== 'ready') {
      await this.p.store.remove('actions').catch(() => undefined)
      return
    }
    this.set({ actions: cache, actionsNote: note })
  }

  /** C18：冷启动时读回持仓盈亏归因的缓存（原生存储按 24 小时的期限删）。读不懂、核对不过的直接删掉 */
  private async loadReviewAttr(): Promise<AttrCache | null> {
    const r = await this.p.store.get('review_attr', CACHE_TTL_MS)
    if (r.kind !== 'found') return null
    try {
      const c = JSON.parse(r.data) as AttrCache
      if (c.v === 1 && typeof c.fetched_at === 'string' && typeof c.raw === 'string' && parseAttribution(c.raw).ok) return c
    } catch {
      // 读不懂：当作没有
    }
    await this.p.store.remove('review_attr').catch(() => undefined)
    return null
  }

  private async dropReviewAttr(note: string | null): Promise<void> {
    this.set({ reviewAttr: null, reviewAttrNote: note })
    await this.p.store.remove('review_attr').catch(() => undefined)
  }

  /** C18：取一次 C14 持仓盈亏归因比例版（mobile_gateway.md 6.7）。校验哈希与严格白名单；仅站长可取；加密落地 24 小时 */
  async syncReviewAttr(ep = this.epoch): Promise<void> {
    if (this.state.phase !== 'ready') return
    let raw: string
    let want: string | undefined
    try {
      const r = await this.client.request('GET', REVIEW_ATTR_PATH)
      want = r.headers['x-qm-sha256']
      if (want !== undefined && want !== (await sha256Hex(r.bytes))) throw new Error('hash')
      raw = DEC.decode(r.bytes)
    } catch (e) {
      if (ep !== this.epoch || this.state.phase !== 'ready') return
      if (e instanceof GatewayError && e.httpStatus === 404 && e.fromGateway) {
        await this.dropReviewAttr(null)
        return
      }
      if (e instanceof Error && e.message === 'hash') {
        await this.dropReviewAttr('持仓盈亏归因的哈希和响应头对不上，没有保存')
        return
      }
      if (e instanceof GatewayError && e.httpStatus === 403 && e.fromGateway) {
        await this.dropReviewAttr('持仓盈亏归因只给站长，这台设备取不到')
        return
      }
      this.set({ reviewAttrNote: '这次没有取到持仓盈亏归因，手机上原来那份（如果有）没有动' })
      return
    }
    const parsed = parseAttribution(raw)
    if (!parsed.ok) {
      if (ep === this.epoch && this.state.phase === 'ready') await this.dropReviewAttr(parsed.reason)
      return
    }
    if (want === undefined && !(parsed.doc.data === null && (parsed.doc.status === 'missing' || parsed.doc.status === 'failed'))) {
      if (ep === this.epoch && this.state.phase === 'ready') await this.dropReviewAttr('持仓盈亏归因的响应没有带哈希头，没有保存')
      return
    }
    if (ep !== this.epoch || this.state.phase !== 'ready') return
    const cache: AttrCache = { v: 1, fetched_at: this.now().toISOString().replace(/\.\d{3}Z$/, 'Z'), raw }
    let note: string | null = null
    try {
      await this.p.store.put('review_attr', JSON.stringify(cache))
    } catch {
      note = '持仓盈亏归因没能保存到手机上；这次运行里照样显示'
    }
    if (ep !== this.epoch || (this.state.phase as string) !== 'ready') {
      await this.p.store.remove('review_attr').catch(() => undefined)
      return
    }
    this.set({ reviewAttr: cache, reviewAttrNote: note })
  }

  /** 写接口被网关拒绝时由记录器转告 */
  noteRejected(e: GatewayError): void {
    if (e.code === 'clock' && e.fromGateway) this.set({ notice: { kind: 'clock' } })
  }

  /**
   * 用户自己在设置页里清空这台手机（重新配对，或本机清空）：和吊销清的是同样的东西，清完回到未配对。
   * 这只动本机；电脑那边仍然认旧密钥，要在电脑上吊销才算数。
   */
  async forget(): Promise<void> {
    this.epoch += 1
    this.clearRetry()
    this.devices.clear()
    clearHistory()
    this.set({ phase: 'unpaired', deviceId: null, bundle: EMPTY_BUNDLE, sync: { online: false, last_sync_at: null }, notice: null, syncing: false, holdings: null, holdingsNote: null, amounts: null, amountsNote: null, actions: null, actionsNote: null, reviewAttr: null, reviewAttrNote: null })
    try {
      await this.p.wipe()
    } catch {
      // 清不掉也不继续用：状态已经是未配对
    }
  }

  /** 设备被吊销：密钥、设备编号、缓存、待发队列全部清掉。 */
  async revoke(): Promise<void> {
    this.epoch += 1
    this.clearRetry()
    this.devices.clear()
    clearHistory()
    this.set({ phase: 'revoked', deviceId: null, bundle: EMPTY_BUNDLE, sync: { online: false, last_sync_at: null }, notice: null, syncing: false, holdings: null, holdingsNote: null, amounts: null, amountsNote: null, actions: null, actionsNote: null, reviewAttr: null, reviewAttrNote: null })
    try {
      await this.p.wipe()
    } catch {
      // 清不掉也不能继续用：状态已经是 revoked，界面不再显示任何内容
    }
  }
}
