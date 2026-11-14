import type { SyncState } from '../contract/types'
import { GatewayError, type Gateway } from '../data/gateway'
import type { QueueItem, QueuePersist } from '../data/recorder'
import { EMPTY_BUNDLE, readLatest, type Bundle } from '../data/snapshot'
import { GwClient, HttpGateway, memoryDeviceStore, pair, type DeviceStore } from '../net/client'
import { IDEM_RE } from '../contract/types'
import { SyncError, syncSnapshot } from '../net/sync'
import { TransportError, type Platform } from '../platform/types'
import { parseUsage, type UsageStore } from './usage'

// 联网模式下的一次会话：配对、读回加密缓存、同步、吊销。不依赖界面框架，便于单独测试。
//
// 落在手机上的三样东西（都经平台的加密存储，真机上是 Android Keystore 里的密钥加密）：
//   device    设备编号。私钥不在这里，在 Keystore 里，应用拿不到。
//   snapshot  上一次同步下来的整份快照。只留 24 小时：超过就删掉，不再显示。
//   queue     离线时待发的回执和动作。
//   usage     使用计数（打开次数和停留时间，按北京日期分天）。只在本机，不上传。
// 设备被吊销或本机清空时四样连同两把密钥一起清掉。

export const CACHE_TTL_MS = 24 * 3600 * 1000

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
}

interface CacheFile {
  v: 1
  synced_at: string
  bundle: Bundle
}

export class Session {
  state: SessionState = { phase: 'boot', deviceId: null, bundle: EMPTY_BUNDLE, sync: { online: false, last_sync_at: null }, syncing: false, notice: null }
  private readonly devices: DeviceStore = memoryDeviceStore()
  private readonly client: GwClient
  readonly gateway: Gateway
  readonly queue: QueuePersist
  readonly usage: UsageStore

  constructor(
    private readonly p: Platform,
    private readonly o: { base: string; clock?: () => Date; onChange?: (s: SessionState) => void },
  ) {
    this.client = new GwClient({ base: o.base, transport: p.transport, store: this.devices, clock: o.clock, onRevoked: () => void this.revoke() })
    this.gateway = new HttpGateway(this.client)
    this.queue = {
      load: async () => {
        const r = await p.store.get('queue')
        if (r.kind !== 'found') return []
        try {
          const x: unknown = JSON.parse(r.data)
          return Array.isArray(x) ? (x as QueueItem[]) : []
        } catch {
          return []
        }
      },
      save: async (items) => {
        if (this.state.phase !== 'ready') return
        if (items.length === 0) await p.store.remove('queue')
        else await p.store.put('queue', JSON.stringify(items))
      },
    }
    this.usage = this.initUsage()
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

  /** 同步一次。成功才换上新的一份并落地；失败时手机上原来那份不动。 */
  async syncNow(): Promise<void> {
    if (this.state.phase !== 'ready' || this.state.syncing) return
    this.set({ syncing: true })
    try {
      const cur = readLatest(this.state.bundle)
      const r = await syncSnapshot(this.client, cur ? { data_date: cur.data_date, generation: cur.generation } : null)
      const at = this.now().toISOString().replace(/\.\d{3}Z$/, 'Z')
      const cache: CacheFile = { v: 1, synced_at: at, bundle: r.bundle }
      await this.p.store.put('snapshot', JSON.stringify(cache))
      this.nSynced += 1
      this.set({ bundle: r.bundle, sync: { online: true, last_sync_at: at, n_synced: this.nSynced }, notice: null, syncing: false })
    } catch (e) {
      if ((this.state.phase as string) !== 'ready') {
        // 同步途中被吊销：已经清空，不再改状态
        this.set({ syncing: false })
        return
      }
      const last = this.state.sync.last_sync_at
      if (e instanceof TransportError) {
        this.set({ sync: { online: false, last_sync_at: last, n_synced: this.nSynced }, notice: e.kind === 'tls' ? { kind: 'tls' } : this.state.notice, syncing: false })
      } else if (e instanceof GatewayError && e.code === 'clock') {
        this.set({ sync: { online: true, last_sync_at: last, n_synced: this.nSynced }, notice: { kind: 'clock' }, syncing: false })
      } else if (e instanceof SyncError) {
        this.set({ sync: { online: true, last_sync_at: last, n_synced: this.nSynced }, notice: { kind: 'rejected', message: e.message }, syncing: false })
      } else if (e instanceof GatewayError) {
        this.set({ sync: { online: e.httpStatus !== 0, last_sync_at: last, n_synced: this.nSynced }, notice: { kind: 'refused', message: e.message }, syncing: false })
      } else {
        this.set({ sync: { online: false, last_sync_at: last, n_synced: this.nSynced }, syncing: false })
      }
    }
  }

  /** 写接口被网关拒绝时由记录器转告 */
  noteRejected(e: GatewayError): void {
    if (e.code === 'clock') this.set({ notice: { kind: 'clock' } })
  }

  /**
   * 用户自己在设置页里清空这台手机（重新配对，或本机清空）：和吊销清的是同样的东西，清完回到未配对。
   * 这只动本机；电脑那边仍然认旧密钥，要在电脑上吊销才算数。
   */
  async forget(): Promise<void> {
    this.devices.clear()
    this.set({ phase: 'unpaired', deviceId: null, bundle: EMPTY_BUNDLE, sync: { online: false, last_sync_at: null }, notice: null, syncing: false })
    try {
      await this.p.wipe()
    } catch {
      // 清不掉也不继续用：状态已经是未配对
    }
  }

  /** 设备被吊销：密钥、设备编号、缓存、待发队列全部清掉。 */
  async revoke(): Promise<void> {
    this.devices.clear()
    this.set({ phase: 'revoked', deviceId: null, bundle: EMPTY_BUNDLE, sync: { online: false, last_sync_at: null }, notice: null, syncing: false })
    try {
      await this.p.wipe()
    } catch {
      // 清不掉也不能继续用：状态已经是 revoked，界面不再显示任何内容
    }
  }
}
