// 本地示例快照。全部是编的：代码、名称、条数、时刻都不是任何人的持仓，也不是系统的真实输出。
// 以 ?raw 读入，保留原始字节；解析只用于显示，不重新序列化再存（契约第 3 节）。
import okRaw from './today.ok.json?raw'
import emptyRaw from './today.empty.json?raw'
import lateRaw from './today.late.json?raw'
import staleRaw from './today.stale.json?raw'
import failedRaw from './today.failed.json?raw'
import missingRaw from './today.missing.json?raw'
import unknownRaw from './today.unknown.json?raw'
import type { SyncState } from '../contract/types'

export interface Scenario {
  id: string
  label: string
  /** 快照原文；null 表示手机上什么都没有 */
  raw: string | null
  /** 示例时钟。示例数据的日期是编的，所以配一个固定的"现在" */
  now: string
  sync: SyncState
}

const ONLINE = (at: string): SyncState => ({ online: true, last_sync_at: at })

export const SCENARIOS: Scenario[] = [
  { id: 'ok', label: '正常', raw: okRaw, now: '2026-11-26T06:13:00+08:00', sync: ONLINE('2026-11-26T04:12:00+08:00') },
  { id: 'empty', label: '空', raw: emptyRaw, now: '2026-11-20T04:45:00+08:00', sync: ONLINE('2026-11-20T04:12:00+08:00') },
  { id: 'late', label: '产物晚到', raw: lateRaw, now: '2026-11-26T09:22:00+08:00', sync: ONLINE('2026-11-26T09:21:40+08:00') },
  { id: 'after', label: '已过结果可见', raw: okRaw, now: '2026-11-26T09:40:00+08:00', sync: ONLINE('2026-11-26T04:12:00+08:00') },
  { id: 'stale', label: '陈旧', raw: staleRaw, now: '2026-11-24T05:30:00+08:00', sync: ONLINE('2026-11-24T05:29:00+08:00') },
  { id: 'failed', label: '失败', raw: failedRaw, now: '2026-11-24T05:30:00+08:00', sync: ONLINE('2026-11-24T05:29:00+08:00') },
  { id: 'missing', label: '缺失', raw: missingRaw, now: '2026-11-24T05:30:00+08:00', sync: ONLINE('2026-11-24T05:29:00+08:00') },
  { id: 'unknown', label: '未知', raw: unknownRaw, now: '2026-11-24T02:41:00+08:00', sync: ONLINE('2026-11-24T02:40:30+08:00') },
  {
    id: 'offline',
    label: '机器离线',
    raw: okRaw,
    now: '2026-11-26T06:13:00+08:00',
    sync: { online: false, last_sync_at: '2026-11-26T02:12:00+08:00' },
  },
  { id: 'never', label: '从未同步', raw: null, now: '2026-11-24T05:30:00+08:00', sync: { online: false, last_sync_at: null } },
  { id: 'broken', label: '坏响应', raw: '{"status":"fine","data":{}}', now: '2026-11-24T05:30:00+08:00', sync: ONLINE('2026-11-24T05:29:00+08:00') },
]

export function scenarioById(id: string): Scenario {
  return SCENARIOS.find((s) => s.id === id) ?? SCENARIOS[0]
}
